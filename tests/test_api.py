"""Тесты HTTP-слоя дашборда: доступ к /api/*, контракт ответов и защита от туннеля.

Приложение поднимается через httpx.ASGITransport — без реального сокета и uvicorn.
В httpx 0.28 сокращение AsyncClient(app=...) убрано, поэтому транспорт задаётся явно.
Host, по которому api/tg_auth.py отличает локальный запрос от внешнего, приходит
из base_url клиента, а для «внешних» запросов подменяется заголовком.
"""

from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from api.main import app
from core import repo, runtime_state
from core.config_loader import get_config
from core.settings import get_settings

# Host из base_url: "localhost" входит в LOCAL_HOSTS, порт отбрасывается.
LOCAL_BASE_URL = "http://localhost:8000"
# Домен временного туннеля cloudflared — заведомо внешний Host.
TUNNEL_HOST = "abc.trycloudflare.com"
# Заголовок, который проставляет Cloudflare: признак прохода через прокси.
PROXY_HEADERS = {"CF-Connecting-IP": "203.0.113.7"}

STATS_TOP_LEVEL_KEYS = {
    "generated_at",
    "funnel",
    "phone_source",
    "phone_errors",
    "today",
    "avg_seconds_to_phone",
    "pending_jobs",
}


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """HTTP-клиент поверх ASGI-приложения: запросы идут в app напрямую."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=LOCAL_BASE_URL) as http_client:
        yield http_client


def allow_insecure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Включить ALLOW_INSECURE_WEBAPP.

    Вызывается из тела теста, а не фикстурой: фикстура db_session тоже правит
    окружение и сбрасывает кэш настроек, и порядок фикстур мог бы всё перебить.
    """
    monkeypatch.setenv("ALLOW_INSECURE_WEBAPP", "true")
    get_settings.cache_clear()


async def seed_funnel(session: AsyncSession) -> None:
    """Минимальные данные воронки: один пользователь дошёл до конца."""
    await repo.upsert_user(session, 1, "Иван", None, "ivan", "ru")
    await repo.log_event(session, 1, "start")
    await repo.save_phone(session, 1, "+79991234567", "manual")
    await repo.log_event(session, 1, "phone_shared", {"source": "manual"})
    for msg in get_config().messages:
        await repo.create_scheduled_message(session, 1, msg.id, datetime.now(timezone.utc))
        await repo.mark_message_sent(session, 1, msg.id)
        await repo.log_event(session, 1, "message_sent", {"message_id": msg.id})
    await session.commit()


# ---------------------------------------------------------------- /healthz


async def test_healthz_is_open_without_auth(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """/healthz отвечает без авторизации; без туннеля webapp_url равен null."""
    # Подменяем путь к runtime.json: реально поднятый туннель не должен влиять на тест.
    monkeypatch.setattr(runtime_state, "RUNTIME_PATH", tmp_path / "runtime.json")

    response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "webapp_url": None}


# ---------------------------------------------------------------- /api/stats


async def test_stats_returns_all_top_level_keys(
    db_session: AsyncSession, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """С локальным Host и послаблением /api/stats отдаёт 200 и полный контракт."""
    allow_insecure(monkeypatch)
    await seed_funnel(db_session)

    response = await client.get("/api/stats")

    assert response.status_code == 200
    assert set(response.json()) == STATS_TOP_LEVEL_KEYS


async def test_stats_counts_reflect_seeded_data(
    db_session: AsyncSession, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Цифры в ответе — из БД, а не из заглушки."""
    allow_insecure(monkeypatch)
    await seed_funnel(db_session)

    body = (await client.get("/api/stats")).json()

    assert body["funnel"]["started"] == 1
    assert body["funnel"]["phone_shared"] == 1
    assert body["phone_source"] == {"contact": 0, "manual": 1, "manual_share": 100.0}
    assert body["today"] == {"started": 1, "phone_shared": 1}
    assert body["pending_jobs"] == 0


async def test_funnel_steps_follow_yaml(
    db_session: AsyncSession, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Главная проверка файла: шаги воронки строятся по messages[] из YAML.

    Если тест зелёный, добавление нового сообщения в config/funnel.yaml
    не требует правок ни в API, ни в repo — шаг появится сам.
    """
    allow_insecure(monkeypatch)
    await seed_funnel(db_session)
    messages = get_config().messages

    steps = (await client.get("/api/stats")).json()["funnel"]["steps"]
    step_ids = [step["id"] for step in steps]

    assert len(steps) == 2 + len(messages)
    assert step_ids[:2] == ["start", "phone_shared"]
    assert step_ids[2:] == [msg.id for msg in messages]
    assert all({"id", "title", "count", "of_prev"} <= set(step) for step in steps)


async def test_stats_forbidden_without_insecure_flag(
    db_session: AsyncSession, client: httpx.AsyncClient
) -> None:
    """Без ALLOW_INSECURE_WEBAPP и без initData даже локальный запрос получает 403."""
    response = await client.get("/api/stats")

    assert response.status_code == 403


# ---------------------------------------------------------------- /api/timeline и /api/messages


async def test_timeline_returns_requested_number_of_days(
    db_session: AsyncSession, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """days=7 — ровно 7 точек, у каждой три ключа графика."""
    allow_insecure(monkeypatch)
    await seed_funnel(db_session)

    rows = (await client.get("/api/timeline?days=7")).json()

    assert len(rows) == 7
    assert all(set(row) == {"date", "started", "phone_shared"} for row in rows)
    assert rows[-1]["date"] == datetime.now(timezone.utc).date().isoformat()


async def test_messages_row_per_yaml_message(
    db_session: AsyncSession, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """По одной строке на каждое сообщение из YAML, порядок совпадает с конфигом."""
    allow_insecure(monkeypatch)
    await seed_funnel(db_session)
    messages = get_config().messages

    rows = (await client.get("/api/messages")).json()

    assert len(rows) == len(messages)
    assert [row["message_id"] for row in rows] == [msg.id for msg in messages]
    assert rows[0]["sent"] == 1


# ---------------------------------------------------------------- защита от внешнего Host


async def test_stats_forbidden_through_tunnel_host(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ключевая проверка: снаружи 403 даже при ALLOW_INSECURE_WEBAPP=true."""
    allow_insecure(monkeypatch)

    response = await client.get("/api/stats", headers={"Host": TUNNEL_HOST})

    assert response.status_code == 403


async def test_stats_forbidden_with_proxy_header(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Локальный Host плюс CF-Connecting-IP — тоже внешний запрос, 403."""
    allow_insecure(monkeypatch)

    response = await client.get("/api/stats", headers=PROXY_HEADERS)

    assert response.status_code == 403


async def test_docs_hidden_from_outside(client: httpx.AsyncClient) -> None:
    """Автодоки наружу прикидываются несуществующими: 404, а не 403."""
    response = await client.get("/docs", headers={"Host": TUNNEL_HOST})

    assert response.status_code == 404


async def test_docs_available_locally(client: httpx.AsyncClient) -> None:
    """С локального Host автодоки открываются."""
    response = await client.get("/docs")

    assert response.status_code == 200

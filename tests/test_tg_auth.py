"""Тесты проверки initData Telegram Mini Apps и правил доступа к дашборду."""

import hashlib
import hmac
import json
import sys
import types
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from api import tg_auth
from api.tg_auth import is_local_request, require_admin, require_local_host, verify_init_data
from core.settings import get_settings

BOT_TOKEN = "123456:AA-test-token"
ADMIN_ID = 111111111
STRANGER_ID = 999999999


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Самодостаточное окружение: тесты не зависят от наличия tests/conftest.py."""
    monkeypatch.setenv("BOT_TOKEN", BOT_TOKEN)
    monkeypatch.setenv("ADMIN_IDS", str(ADMIN_ID))
    monkeypatch.setenv("ALLOW_INSECURE_WEBAPP", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _allow_insecure(monkeypatch: pytest.MonkeyPatch, value: bool) -> None:
    """Переставить ALLOW_INSECURE_WEBAPP и сбросить кэш настроек."""
    monkeypatch.setenv("ALLOW_INSECURE_WEBAPP", "true" if value else "false")
    get_settings.cache_clear()


def make_init_data(
    bot_token: str,
    user_id: int,
    auth_date: int | None = None,
    extra: dict[str, str] | None = None,
) -> str:
    """Собрать валидную initData с корректной подписью (тот же алгоритм наоборот)."""
    if auth_date is None:
        auth_date = int(datetime.now(timezone.utc).timestamp())
    user_payload = {"id": user_id, "first_name": "Тест", "username": "tester"}
    fields: dict[str, str] = {
        "query_id": "AAHtest-query-id",
        "auth_date": str(auth_date),
        "user": json.dumps(user_payload, separators=(",", ":"), ensure_ascii=False),
    }
    if extra:
        fields.update(extra)
    data_check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def _as_dict(init_data: str) -> dict[str, str]:
    return dict(parse_qsl(init_data, keep_blank_values=True))


def make_request(headers: dict[str, str]) -> Request:
    """Заглушка запроса: для проверок нужны только заголовки."""
    raw = [(key.lower().encode(), value.encode()) for key, value in headers.items()]
    return Request({"type": "http", "headers": raw})


async def _forbidden_logger(tg_id: int, auth_date: int) -> None:
    """Заглушка: в тестах отказа запись события вообще не должна вызываться."""
    raise AssertionError("событие webapp_opened не должно писаться при отказе")


# ---------- verify_init_data ----------


def test_valid_init_data_passes() -> None:
    """Корректно подписанная initData проходит и отдаёт user.id."""
    auth_date = int(datetime.now(timezone.utc).timestamp())
    data = verify_init_data(make_init_data(BOT_TOKEN, ADMIN_ID, auth_date), BOT_TOKEN)
    assert data["user"]["id"] == ADMIN_ID
    assert data["auth_date"] == auth_date
    assert isinstance(data["auth_date"], int)


def test_corrupted_hash_rejected() -> None:
    """Подмена одного символа в hash ломает подпись."""
    fields = _as_dict(make_init_data(BOT_TOKEN, ADMIN_ID))
    original = fields["hash"]
    fields["hash"] = ("0" if original[0] != "0" else "1") + original[1:]
    with pytest.raises(ValueError, match="подпись не совпадает"):
        verify_init_data(urlencode(fields), BOT_TOKEN)


def test_tampered_user_rejected() -> None:
    """Изменённое поле user при старом hash не проходит."""
    fields = _as_dict(make_init_data(BOT_TOKEN, STRANGER_ID))
    fields["user"] = json.dumps({"id": ADMIN_ID, "first_name": "Взлом"}, separators=(",", ":"))
    with pytest.raises(ValueError, match="подпись не совпадает"):
        verify_init_data(urlencode(fields), BOT_TOKEN)


def test_expired_auth_date_rejected() -> None:
    """initData 25-часовой давности считается устаревшей."""
    stale = int(datetime.now(timezone.utc).timestamp()) - 25 * 3600
    with pytest.raises(ValueError, match="данные устарели"):
        verify_init_data(make_init_data(BOT_TOKEN, ADMIN_ID, stale), BOT_TOKEN)


def test_auth_date_from_future_rejected() -> None:
    """auth_date заметно из будущего тоже отвергаем."""
    future = int(datetime.now(timezone.utc).timestamp()) + 3600
    with pytest.raises(ValueError, match="из будущего"):
        verify_init_data(make_init_data(BOT_TOKEN, ADMIN_ID, future), BOT_TOKEN)


def test_missing_hash_rejected() -> None:
    """Без поля hash проверять нечего."""
    pairs = [
        (key, value)
        for key, value in parse_qsl(make_init_data(BOT_TOKEN, ADMIN_ID), keep_blank_values=True)
        if key != "hash"
    ]
    with pytest.raises(ValueError, match="нет поля hash"):
        verify_init_data(urlencode(pairs), BOT_TOKEN)


def test_empty_init_data_rejected() -> None:
    """Пустая строка — это не initData."""
    with pytest.raises(ValueError, match="пустая initData"):
        verify_init_data("", BOT_TOKEN)


def test_garbage_init_data_rejected() -> None:
    """Мусор без пар k=v тоже отвергается."""
    with pytest.raises(ValueError):
        verify_init_data("не-query-string", BOT_TOKEN)


def test_non_ascii_hash_rejected() -> None:
    """Не-ASCII в hash даёт ValueError, а не TypeError из compare_digest.

    Иначе подсунутая в hash кириллица превратилась бы в 500 вместо 403.
    """
    fields = _as_dict(make_init_data(BOT_TOKEN, ADMIN_ID))
    fields["hash"] = "подпись-не-hex"
    with pytest.raises(ValueError, match="подпись не совпадает"):
        verify_init_data(urlencode(fields), BOT_TOKEN)


def test_wrong_bot_token_rejected() -> None:
    """Подпись чужим токеном не принимается."""
    with pytest.raises(ValueError, match="подпись не совпадает"):
        verify_init_data(make_init_data("000000:BB-other", ADMIN_ID), BOT_TOKEN)


# ---------- is_local_request ----------


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"host": "localhost:8000"}, True),
        ({"host": "127.0.0.1:8000"}, True),
        ({"host": "localhost"}, True),
        ({"host": "xxx.trycloudflare.com"}, False),
        ({"host": "localhost:8000", "cf-connecting-ip": "203.0.113.7"}, False),
        ({"host": "localhost:8000", "x-forwarded-for": "203.0.113.7"}, False),
        ({}, False),
    ],
)
def test_is_local_request(headers: dict[str, str], expected: bool) -> None:
    """Локальным считается только запрос без прокси-заголовков и с локальным Host."""
    assert is_local_request(make_request(headers)) is expected


# ---------- require_admin ----------


async def test_require_admin_rejects_non_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    """Валидная подпись, но tg_id вне ADMIN_IDS -> 403."""
    monkeypatch.setattr(tg_auth, "_log_webapp_opened", _forbidden_logger)
    request = make_request(
        {"host": "localhost:8000", "x-telegram-init-data": make_init_data(BOT_TOKEN, STRANGER_ID)}
    )
    with pytest.raises(HTTPException) as exc:
        await require_admin(request)
    assert exc.value.status_code == 403


async def test_require_admin_rejects_bad_signature(monkeypatch: pytest.MonkeyPatch) -> None:
    """Испорченная подпись -> 403, а не 500."""
    monkeypatch.setattr(tg_auth, "_log_webapp_opened", _forbidden_logger)
    fields = _as_dict(make_init_data(BOT_TOKEN, ADMIN_ID))
    fields["hash"] = "0" * 64
    request = make_request({"host": "localhost:8000", "x-telegram-init-data": urlencode(fields)})
    with pytest.raises(HTTPException) as exc:
        await require_admin(request)
    assert exc.value.status_code == 403


@pytest.mark.parametrize("bad_hash", ["подпись-не-hex", "", "0" * 63, "z" * 64])
async def test_require_admin_always_403_on_malformed_hash(
    monkeypatch: pytest.MonkeyPatch, bad_hash: str
) -> None:
    """Любой мусор в hash -> ровно 403. Фронт разводит экраны по коду ответа,
    поэтому 500 вместо 403 показал бы пользователю «ошибку сети»."""
    monkeypatch.setattr(tg_auth, "_log_webapp_opened", _forbidden_logger)
    fields = _as_dict(make_init_data(BOT_TOKEN, ADMIN_ID))
    fields["hash"] = bad_hash
    request = make_request(
        {"host": "xxx.trycloudflare.com", "x-telegram-init-data": urlencode(fields)}
    )
    with pytest.raises(HTTPException) as exc:
        await require_admin(request)
    assert exc.value.status_code == 403


async def test_require_admin_accepts_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    """Админ проходит даже через туннель и попадает в метрику webapp_opened."""
    calls: list[tuple[int, int]] = []

    async def fake_log(tg_id: int, auth_date: int) -> None:
        calls.append((tg_id, auth_date))

    monkeypatch.setattr(tg_auth, "_log_webapp_opened", fake_log)
    auth_date = int(datetime.now(timezone.utc).timestamp())
    request = make_request(
        {
            "host": "xxx.trycloudflare.com",
            "x-telegram-init-data": make_init_data(BOT_TOKEN, ADMIN_ID, auth_date),
        }
    )
    user = await require_admin(request)
    assert user is not None
    assert user.id == ADMIN_ID
    assert user.auth_date == auth_date
    assert calls == [(ADMIN_ID, auth_date)]


@pytest.mark.parametrize(
    "headers",
    [
        {"host": "localhost:8000"},
        # Вне Telegram фронт шлёт заголовок с пустым значением, а не опускает его.
        {"host": "localhost:8000", "x-telegram-init-data": ""},
        {"host": "127.0.0.1:8000", "x-telegram-init-data": ""},
    ],
)
async def test_require_admin_local_relief(
    monkeypatch: pytest.MonkeyPatch, headers: dict[str, str]
) -> None:
    """Пустая initData, локальный Host и ALLOW_INSECURE_WEBAPP=true -> None."""
    _allow_insecure(monkeypatch, True)
    assert await require_admin(make_request(headers)) is None


async def test_require_admin_local_without_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Локальный Host без ALLOW_INSECURE_WEBAPP -> 403."""
    _allow_insecure(monkeypatch, False)
    with pytest.raises(HTTPException) as exc:
        await require_admin(make_request({"host": "localhost:8000"}))
    assert exc.value.status_code == 403


@pytest.mark.parametrize(
    "headers",
    [
        {"host": "xxx.trycloudflare.com"},
        {"host": "xxx.trycloudflare.com", "x-telegram-init-data": ""},
        {"host": "localhost:8000", "cf-connecting-ip": "203.0.113.7"},
        {"host": "localhost:8000", "x-forwarded-for": "203.0.113.7"},
        {"host": "localhost:8000", "x-telegram-init-data": "", "cf-connecting-ip": "203.0.113.7"},
    ],
)
async def test_relief_never_works_through_tunnel(
    monkeypatch: pytest.MonkeyPatch, headers: dict[str, str]
) -> None:
    """Ключевая проверка приёмки: снаружи 403 даже при ALLOW_INSECURE_WEBAPP=true."""
    _allow_insecure(monkeypatch, True)
    with pytest.raises(HTTPException) as exc:
        await require_admin(make_request(headers))
    assert exc.value.status_code == 403


# ---------- require_local_host ----------


async def test_require_local_host_allows_local() -> None:
    """Локальный запрос к автодокам проходит."""
    assert await require_local_host(make_request({"host": "127.0.0.1:8000"})) is None


async def test_require_local_host_hides_docs_outside() -> None:
    """Снаружи автодоки прикидываются несуществующими."""
    with pytest.raises(HTTPException) as exc:
        await require_local_host(make_request({"host": "xxx.trycloudflare.com"}))
    assert exc.value.status_code == 404


# ---------- дедупликация webapp_opened ----------


async def test_webapp_opened_dedup_by_auth_date(monkeypatch: pytest.MonkeyPatch) -> None:
    """Повторный вызов с тем же auth_date не создаёт второе событие."""
    logged: list[tuple[int, str, dict[str, str]]] = []
    existing: set[tuple[int, str]] = set()

    @asynccontextmanager
    async def fake_session_scope() -> AsyncIterator[object]:
        yield object()

    async def fake_has_event(session: object, tg_id: int, type_: str, key: str, value: str) -> bool:
        return (tg_id, value) in existing

    async def fake_log_event(
        session: object, tg_id: int, type_: str, payload: dict[str, Any] | None = None
    ) -> None:
        assert payload is not None
        existing.add((tg_id, payload["auth_date"]))
        logged.append((tg_id, type_, payload))

    db_stub = types.ModuleType("core.db")
    db_stub.session_scope = fake_session_scope
    repo_stub = types.ModuleType("core.repo")
    repo_stub.has_event_with_payload_value = fake_has_event
    repo_stub.log_event = fake_log_event
    monkeypatch.setitem(sys.modules, "core.db", db_stub)
    monkeypatch.setitem(sys.modules, "core.repo", repo_stub)

    await tg_auth._log_webapp_opened(ADMIN_ID, 1700000000)
    await tg_auth._log_webapp_opened(ADMIN_ID, 1700000000)
    await tg_auth._log_webapp_opened(ADMIN_ID, 1700000001)

    assert [item[1] for item in logged] == ["webapp_opened", "webapp_opened"]
    assert [item[2]["auth_date"] for item in logged] == ["1700000000", "1700000001"]


async def test_webapp_opened_failure_does_not_break_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Падение записи метрики не должно ронять запрос."""
    db_stub = types.ModuleType("core.db")

    @asynccontextmanager
    async def broken_session_scope() -> AsyncIterator[object]:
        raise RuntimeError("БД недоступна")
        yield object()  # pragma: no cover

    db_stub.session_scope = broken_session_scope
    repo_stub = types.ModuleType("core.repo")
    repo_stub.has_event_with_payload_value = None
    repo_stub.log_event = None
    monkeypatch.setitem(sys.modules, "core.db", db_stub)
    monkeypatch.setitem(sys.modules, "core.repo", repo_stub)

    await tg_auth._log_webapp_opened(ADMIN_ID, 1700000000)

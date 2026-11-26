"""Проверка initData Telegram Mini Apps и контроль доступа к дашборду.

Дашборд смотрит наружу через HTTPS-туннель, поэтому каждый запрос к /api/*
обязан доказать, что пришёл из Telegram и именно от администратора бота.
"""

import hashlib
import hmac
import json
import logging
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl

from fastapi import HTTPException, Request
from pydantic import BaseModel

from core.settings import get_settings

logger = logging.getLogger(__name__)

# Заголовок, в котором фронт присылает initData.
INIT_DATA_HEADER = "x-telegram-init-data"
# Заголовки, однозначно выдающие проход запроса через прокси/туннель.
PROXY_HEADERS: tuple[str, ...] = ("cf-connecting-ip", "x-forwarded-for")
# Хосты, для которых допустимо послабление ALLOW_INSECURE_WEBAPP.
LOCAL_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1"})
# Запас на рассинхрон часов клиента и сервера, секунды.
CLOCK_SKEW_SECONDS = 60
# Тип события «открыли мини-апп».
WEBAPP_OPENED_EVENT = "webapp_opened"
# Ключ payload, по которому дедуплицируются открытия мини-аппа.
AUTH_DATE_KEY = "auth_date"
# Текст отказа: фронт по нему рисует экран «Доступ только для администраторов».
FORBIDDEN_DETAIL = "Доступ только для администраторов"


class TgUser(BaseModel):
    """Администратор, подтверждённый валидной initData."""

    id: int
    first_name: str = ""
    username: str | None = None
    auth_date: int = 0


def verify_init_data(
    init_data: str, bot_token: str, max_age_seconds: int = 86400
) -> dict[str, Any]:
    """Проверить подпись initData по документации Telegram Mini Apps.

    Возвращает все разобранные поля: 'user' — распарсенный из JSON dict,
    'auth_date' — int. При любой проблеме кидает ValueError с понятным текстом.
    """
    if not init_data or not init_data.strip():
        raise ValueError("пустая initData")

    pairs = parse_qsl(init_data, keep_blank_values=True)
    if not pairs:
        raise ValueError("initData не разбирается как query-string")

    fields: dict[str, str] = dict(pairs)
    received_hash = fields.pop("hash", "")
    if not received_hash:
        raise ValueError("нет поля hash")

    # Оставшиеся пары сортируем по ключу и склеиваем как "k=v" через перевод строки.
    data_check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    # compare_digest — защита от timing-атак. Сравниваем в байтах: на str
    # с не-ASCII символами compare_digest кидает TypeError, а нам нужен
    # ValueError -> 403, а не 500 от подсунутого в hash кириллического мусора.
    if not hmac.compare_digest(expected_hash.encode(), received_hash.encode()):
        raise ValueError("подпись не совпадает")

    raw_auth_date = fields.get(AUTH_DATE_KEY)
    if raw_auth_date is None:
        raise ValueError("нет поля auth_date")
    try:
        auth_date = int(raw_auth_date)
    except ValueError as exc:
        raise ValueError("auth_date не является целым числом") from exc

    now = int(datetime.now(timezone.utc).timestamp())
    age_seconds = now - auth_date
    if age_seconds > max_age_seconds:
        raise ValueError("данные устарели")
    if age_seconds < -CLOCK_SKEW_SECONDS:
        raise ValueError("auth_date из будущего")

    result: dict[str, Any] = dict(fields)
    result["hash"] = received_hash
    result[AUTH_DATE_KEY] = auth_date

    raw_user = fields.get("user")
    if raw_user is not None:
        try:
            parsed_user = json.loads(raw_user)
        except json.JSONDecodeError as exc:
            raise ValueError("поле user не разбирается как JSON") from exc
        if not isinstance(parsed_user, dict):
            raise ValueError("поле user не является объектом")
        result["user"] = parsed_user

    return result


def _strip_port(host: str) -> str:
    """Убрать порт из значения заголовка Host (с простой поддержкой IPv6 в скобках)."""
    if host.startswith("["):
        closing = host.find("]")
        return host[1:closing] if closing != -1 else host
    # Голый IPv6 без скобок содержит несколько двоеточий — порт там не отделяем.
    if host.count(":") == 1:
        return host.rsplit(":", 1)[0]
    return host


def is_local_request(request: Request) -> bool:
    """True, только если запрос заведомо не мог прийти снаружи.

    Проверка по IP не годится: cloudflared проксирует трафик на 127.0.0.1,
    поэтому запросы из интернета приходят в uvicorn с локального адреса.
    Смотрим на Host — он сохраняет исходный домен. Дополнительная страховка:
    наличие CF-Connecting-IP / X-Forwarded-For означает проход через прокси,
    и тогда запрос внешний независимо от Host.
    """
    headers = request.headers
    for name in PROXY_HEADERS:
        if name in headers:
            return False
    host = headers.get("host", "").strip().lower()
    return _strip_port(host) in LOCAL_HOSTS


async def _log_webapp_opened(tg_id: int, auth_date: int) -> None:
    """Записать событие webapp_opened с дедупликацией по auth_date.

    Фронт дёргает /api/stats каждые 15 секунд, а auth_date постоянен в пределах
    одного открытия Mini App. Без дедупликации метрика «сколько раз открывали
    дашборд» превратилась бы в мусор. Ошибка записи метрики не должна ронять
    сам запрос — поэтому всё обёрнуто в try/except с логированием.
    """
    try:
        from core.db import session_scope
        from core.repo import has_event_with_payload_value, log_event

        value = str(auth_date)
        async with session_scope() as session:
            already_logged = await has_event_with_payload_value(
                session, tg_id, WEBAPP_OPENED_EVENT, AUTH_DATE_KEY, value
            )
            if already_logged:
                return
            await log_event(session, tg_id, WEBAPP_OPENED_EVENT, {AUTH_DATE_KEY: value})
    except Exception:
        logger.exception("Не удалось записать событие %s", WEBAPP_OPENED_EVENT)


async def require_admin(request: Request) -> TgUser | None:
    """FastAPI-зависимость: пускает только администратора или локальную отладку.

    1. Есть X-Telegram-Init-Data -> проверка подписи -> whitelist ADMIN_IDS ->
       событие webapp_opened (с дедупом) -> TgUser.
    2. Заголовка нет, ALLOW_INSECURE_WEBAPP и запрос локальный -> None.
    3. Иначе 403.
    """
    settings = get_settings()
    init_data = request.headers.get(INIT_DATA_HEADER, "")

    if init_data:
        try:
            data = verify_init_data(init_data, settings.BOT_TOKEN)
        except ValueError as exc:
            logger.warning("initData отклонена: %s", exc)
            raise HTTPException(status_code=403, detail=FORBIDDEN_DETAIL) from exc

        user: dict[str, Any] = data.get("user") or {}
        tg_id = user.get("id")
        if not isinstance(tg_id, int) or tg_id not in settings.ADMIN_IDS:
            logger.warning("tg_id %s отсутствует в ADMIN_IDS", tg_id)
            raise HTTPException(status_code=403, detail=FORBIDDEN_DETAIL)

        auth_date = int(data[AUTH_DATE_KEY])
        await _log_webapp_opened(tg_id, auth_date)

        username = user.get("username")
        return TgUser(
            id=tg_id,
            first_name=str(user.get("first_name") or ""),
            username=str(username) if username is not None else None,
            auth_date=auth_date,
        )

    # Послабление возможно только тогда, когда запрос точно не мог прийти снаружи.
    if settings.ALLOW_INSECURE_WEBAPP and is_local_request(request):
        return None

    raise HTTPException(status_code=403, detail=FORBIDDEN_DETAIL)


async def require_local_host(request: Request) -> None:
    """Гард для /docs и /openapi.json.

    Отдаём 404, а не 403, чтобы наружу не светить сам факт наличия автодоков.
    """
    if not is_local_request(request):
        raise HTTPException(status_code=404)

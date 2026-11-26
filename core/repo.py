"""Слой доступа к данным: пользователи, события, расписание и агрегаты дашборда.

Важное про время: SQLite хранит DATETIME строкой без смещения, поэтому при чтении
SQLAlchemy отдаёт naive datetime. Любую прочитанную из БД дату прогоняем через
`_as_utc()`, иначе сравнение с `datetime.now(timezone.utc)` упадёт с
TypeError: can't compare offset-naive and offset-aware datetimes.
"""

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import String, cast, delete, distinct, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core.config_loader import get_config
from core.models import Event, ScheduledMessage, User
from core.phone import mask_phone

# ---------------------------------------------------------------- вспомогательное


def _as_utc(dt: datetime) -> datetime:
    """Привести дату к aware UTC. Naive-значения из SQLite считаем UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    """ISO-8601 в UTC или None."""
    return None if dt is None else _as_utc(dt).isoformat()


def _percent(part: int, whole: int) -> float:
    """Процент с округлением до 1 знака; при нулевом знаменателе — 0.0."""
    if whole <= 0:
        return 0.0
    return round(part * 100 / whole, 1)


def _payload_text(key: str) -> Any:
    """Текстовое значение поля JSON-payload события.

    CAST нужен, потому что json_extract возвращает число для числовых полей,
    а сравнивать мы всегда хотим как строки (ключи приходят только из кода).
    """
    return cast(func.json_extract(Event.payload, f"$.{key}"), String)


async def _scalar_int(session: AsyncSession, stmt: Any) -> int:
    """Выполнить агрегатный запрос и вернуть int (None -> 0)."""
    result = await session.execute(stmt)
    return int(result.scalar() or 0)


async def _count_event_users(
    session: AsyncSession, type_: str, since: datetime | None = None
) -> int:
    """Число уникальных пользователей с событием указанного типа."""
    stmt = select(func.count(distinct(Event.tg_id))).where(Event.type == type_)
    if since is not None:
        stmt = stmt.where(Event.created_at >= since)
    return await _scalar_int(session, stmt)


async def _sent_users_by_message(session: AsyncSession) -> dict[str, int]:
    """{message_id: число уникальных tg_id с событием message_sent}."""
    message_id = _payload_text("message_id")
    result = await session.execute(
        select(message_id, func.count(distinct(Event.tg_id)))
        .where(Event.type == "message_sent")
        .group_by(message_id)
    )
    return {row[0]: int(row[1]) for row in result.all() if row[0] is not None}


# ---------------------------------------------------------------- пользователи


async def upsert_user(
    session: AsyncSession,
    tg_id: int,
    first_name: str,
    last_name: str | None,
    username: str | None,
    language_code: str | None,
) -> User:
    """Создать пользователя или обновить его профиль. Поля phone* не трогаем."""
    user = await get_user(session, tg_id)
    if user is None:
        user = User(
            tg_id=tg_id,
            first_name=first_name,
            last_name=last_name,
            username=username,
            language_code=language_code,
        )
        session.add(user)
    else:
        user.first_name = first_name
        user.last_name = last_name
        user.username = username
        user.language_code = language_code
    await session.flush()
    return user


async def get_user(session: AsyncSession, tg_id: int) -> User | None:
    """Пользователь по tg_id или None."""
    # populate_existing: «сырые» UPDATE ниже не синхронизируют identity map,
    # поэтому объект всегда перечитываем из БД.
    stmt = select(User).where(User.tg_id == tg_id).execution_options(populate_existing=True)
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def save_phone(session: AsyncSession, tg_id: int, e164: str, source: str) -> bool:
    """Записать телефон один раз. True — если записали именно этим вызовом.

    Один атомарный UPDATE вместо «прочитать — проверить — записать»:
    два одновременных сообщения не смогут перезаписать номер друг друга.
    """
    stmt = (
        update(User)
        .where(User.tg_id == tg_id, User.phone_at.is_(None))
        .values(phone=e164, phone_source=source, phone_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    result = await session.execute(stmt)
    return result.rowcount == 1


async def bump_phone_attempts(session: AsyncSession, tg_id: int) -> int:
    """Увеличить счётчик неудачных попыток и вернуть новое значение."""
    stmt = (
        update(User)
        .where(User.tg_id == tg_id)
        .values(phone_attempts=User.phone_attempts + 1)
        .execution_options(synchronize_session=False)
    )
    await session.execute(stmt)
    return await _scalar_int(session, select(User.phone_attempts).where(User.tg_id == tg_id))


async def reset_user(session: AsyncSession, tg_id: int) -> bool:
    """Сбросить телефон и снять расписание. True, если пользователь найден."""
    stmt = (
        update(User)
        .where(User.tg_id == tg_id)
        .values(phone=None, phone_source=None, phone_at=None, phone_attempts=0)
        .execution_options(synchronize_session=False)
    )
    result = await session.execute(stmt)
    await session.execute(
        delete(ScheduledMessage)
        .where(ScheduledMessage.tg_id == tg_id)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


# ---------------------------------------------------------------- события


async def log_event(
    session: AsyncSession, tg_id: int, type_: str, payload: dict | None = None
) -> Event:
    """Записать событие. payload сериализуется в JSON-строку."""
    event = Event(
        tg_id=tg_id,
        type=type_,
        payload=None if payload is None else json.dumps(payload, ensure_ascii=False),
    )
    session.add(event)
    await session.flush()
    return event


async def has_event_with_payload_value(
    session: AsyncSession, tg_id: int, type_: str, key: str, value: str
) -> bool:
    """Есть ли событие, у которого в payload поле `key` равно `value`.

    Используется для дедупликации webapp_opened по auth_date.
    """
    stmt = (
        select(func.count())
        .select_from(Event)
        .where(Event.tg_id == tg_id, Event.type == type_, _payload_text(key) == str(value))
    )
    return await _scalar_int(session, stmt) > 0


# ---------------------------------------------------------------- расписание


async def create_scheduled_message(
    session: AsyncSession, tg_id: int, message_id: str, scheduled_at: datetime
) -> ScheduledMessage:
    """Идемпотентно поставить сообщение в очередь.

    Пара (tg_id, message_id) уникальна: повторный вызов только сдвигает время
    у ещё не отправленной записи и никогда не трогает уже отправленную.
    """
    row = await get_scheduled_message(session, tg_id, message_id)
    if row is None:
        row = ScheduledMessage(
            tg_id=tg_id,
            message_id=message_id,
            scheduled_at=scheduled_at,
            status="pending",
        )
        session.add(row)
        await session.flush()
    elif row.status == "pending":
        row.scheduled_at = scheduled_at
        await session.flush()
    return row


async def get_scheduled_message(
    session: AsyncSession, tg_id: int, message_id: str
) -> ScheduledMessage | None:
    """Запись расписания по паре (tg_id, message_id) или None."""
    stmt = (
        select(ScheduledMessage)
        .where(ScheduledMessage.tg_id == tg_id, ScheduledMessage.message_id == message_id)
        .execution_options(populate_existing=True)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def _set_message_status(
    session: AsyncSession, tg_id: int, message_id: str, **values: Any
) -> None:
    """Обновить статус конкретной запланированной отправки."""
    stmt = (
        update(ScheduledMessage)
        .where(ScheduledMessage.tg_id == tg_id, ScheduledMessage.message_id == message_id)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    await session.execute(stmt)


async def mark_message_sent(session: AsyncSession, tg_id: int, message_id: str) -> None:
    """Отметить сообщение отправленным."""
    await _set_message_status(
        session,
        tg_id,
        message_id,
        status="sent",
        sent_at=datetime.now(timezone.utc),
        error=None,
    )


async def mark_message_failed(
    session: AsyncSession, tg_id: int, message_id: str, error: str
) -> None:
    """Отметить сообщение упавшим с ошибкой."""
    await _set_message_status(session, tg_id, message_id, status="failed", error=error)


async def mark_message_blocked(session: AsyncSession, tg_id: int, message_id: str) -> None:
    """Отметить, что пользователь заблокировал бота."""
    await _set_message_status(session, tg_id, message_id, status="blocked")


# ---------------------------------------------------------------- агрегаты дашборда


async def get_stats(session: AsyncSession) -> dict[str, Any]:
    """Сводка для GET /api/stats. Структура — строго по контракту проекта."""
    messages = get_config().messages
    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    started = await _count_event_users(session, "start")
    phone_shared = await _count_event_users(session, "phone_shared")
    sent_by_message = await _sent_users_by_message(session)

    # Шаги воронки: start, phone_shared и по одному на каждое сообщение из YAML.
    raw_steps: list[tuple[str, str, int]] = [
        ("start", "Нажали /start", started),
        ("phone_shared", "Оставили телефон", phone_shared),
    ]
    for index, msg in enumerate(messages, start=1):
        raw_steps.append((msg.id, f"Сообщение {index}", sent_by_message.get(msg.id, 0)))

    steps: list[dict[str, Any]] = []
    prev: int | None = None
    for step_id, title, count in raw_steps:
        of_prev = 100.0 if prev is None else _percent(count, prev)
        steps.append({"id": step_id, "title": title, "count": count, "of_prev": of_prev})
        prev = count

    source_rows = await session.execute(
        select(User.phone_source, func.count())
        .where(User.phone.is_not(None))
        .group_by(User.phone_source)
    )
    by_source = {row[0]: int(row[1]) for row in source_rows.all()}
    contact = by_source.get("contact", 0)
    manual = by_source.get("manual", 0)

    status_rows = await session.execute(
        select(ScheduledMessage.status, func.count()).group_by(ScheduledMessage.status)
    )
    by_status = {row[0]: int(row[1]) for row in status_rows.all()}

    invalid_attempts = await _scalar_int(
        session, select(func.count()).select_from(Event).where(Event.type == "phone_invalid")
    )
    gave_up = await _scalar_int(
        session,
        select(func.count()).select_from(User).where(User.phone_attempts > 0, User.phone.is_(None)),
    )

    # Среднее время до телефона считаем в Python: даты из SQLite приходят naive.
    phone_rows = await session.execute(
        select(User.started_at, User.phone_at).where(User.phone_at.is_not(None))
    )
    deltas = [
        (_as_utc(phone_at) - _as_utc(started_at)).total_seconds()
        for started_at, phone_at in phone_rows.all()
    ]
    avg_seconds = round(sum(deltas) / len(deltas), 1) if deltas else None

    return {
        "generated_at": now.isoformat(),
        "funnel": {
            "started": started,
            "phone_shared": phone_shared,
            "blocked": by_status.get("blocked", 0),
            "steps": steps,
            "start_to_finish": _percent(steps[-1]["count"], started),
        },
        "phone_source": {
            "contact": contact,
            "manual": manual,
            "manual_share": _percent(manual, contact + manual),
        },
        "phone_errors": {
            "invalid_attempts": invalid_attempts,
            "users_with_errors": await _count_event_users(session, "phone_invalid"),
            "gave_up_after_error": gave_up,
        },
        "today": {
            "started": await _count_event_users(session, "start", today_start),
            "phone_shared": await _count_event_users(session, "phone_shared", today_start),
        },
        "avg_seconds_to_phone": avg_seconds,
        "pending_jobs": by_status.get("pending", 0),
    }


async def get_timeline(session: AsyncSession, days: int = 7) -> list[dict[str, Any]]:
    """Ровно `days` точек по суткам UTC, включая сегодня. Нулевые дни присутствуют."""
    days = max(1, days)
    today = datetime.now(timezone.utc).date()
    first_day = today - timedelta(days=days - 1)
    since = datetime(first_day.year, first_day.month, first_day.day, tzinfo=timezone.utc)

    day = func.date(Event.created_at)
    result = await session.execute(
        select(day, Event.type, func.count(distinct(Event.tg_id)))
        .where(Event.type.in_(("start", "phone_shared")), Event.created_at >= since)
        .group_by(day, Event.type)
    )
    buckets = {(row[0], row[1]): int(row[2]) for row in result.all()}

    timeline: list[dict[str, Any]] = []
    for offset in range(days):
        key = (first_day + timedelta(days=offset)).isoformat()
        timeline.append(
            {
                "date": key,
                "started": buckets.get((key, "start"), 0),
                "phone_shared": buckets.get((key, "phone_shared"), 0),
            }
        )
    return timeline


async def get_recent_users(session: AsyncSession, limit: int = 20) -> list[dict[str, Any]]:
    """Последние пользователи с маскированным телефоном и признаком «дошёл до конца»."""
    stmt = (
        select(User)
        .order_by(User.started_at.desc(), User.id.desc())
        .limit(limit)
        .execution_options(populate_existing=True)
    )
    users = list((await session.execute(stmt)).scalars().all())
    if not users:
        return []

    message_ids = [msg.id for msg in get_config().messages]
    sent_rows = await session.execute(
        select(ScheduledMessage.tg_id, ScheduledMessage.message_id).where(
            ScheduledMessage.tg_id.in_([user.tg_id for user in users]),
            ScheduledMessage.message_id.in_(message_ids),
            ScheduledMessage.status == "sent",
        )
    )
    sent_map: dict[int, set[str]] = {}
    for tg_id, message_id in sent_rows.all():
        sent_map.setdefault(tg_id, set()).add(message_id)

    return [
        {
            "tg_id": user.tg_id,
            "first_name": user.first_name,
            "username": user.username,
            "phone": mask_phone(user.phone) if user.phone else None,
            "phone_source": user.phone_source,
            "started_at": _iso(user.started_at),
            "finished": bool(message_ids)
            and sent_map.get(user.tg_id, set()).issuperset(message_ids),
        }
        for user in users
    ]


async def get_message_stats(session: AsyncSession) -> list[dict[str, Any]]:
    """Статусы отправок по каждому сообщению из YAML. Порядок — как в конфиге."""
    result = await session.execute(
        select(ScheduledMessage.message_id, ScheduledMessage.status, func.count()).group_by(
            ScheduledMessage.message_id, ScheduledMessage.status
        )
    )
    counts = {(row[0], row[1]): int(row[2]) for row in result.all()}

    return [
        {
            "message_id": msg.id,
            "title": f"Сообщение {index}",
            "pending": counts.get((msg.id, "pending"), 0),
            "sent": counts.get((msg.id, "sent"), 0),
            "failed": counts.get((msg.id, "failed"), 0),
            "blocked": counts.get((msg.id, "blocked"), 0),
        }
        for index, msg in enumerate(get_config().messages, start=1)
    ]

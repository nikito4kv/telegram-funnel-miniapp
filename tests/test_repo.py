"""Тесты слоя доступа к данным: core/repo.py."""

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core import repo
from core.config_loader import get_config
from core.models import ScheduledMessage, User


async def test_upsert_user_does_not_duplicate(db_session: AsyncSession) -> None:
    """Повторный upsert обновляет профиль, но не создаёт второго пользователя."""
    await repo.upsert_user(db_session, 1, "Иван", "Петров", "ivan", "ru")
    user = await repo.upsert_user(db_session, 1, "Иван", "Петров", "ivan_new", "ru")

    total = await db_session.scalar(select(func.count()).select_from(User))
    assert total == 1
    assert user.username == "ivan_new"


async def test_save_phone_writes_only_once(db_session: AsyncSession) -> None:
    """Второй телефон не перезаписывает первый — защита от гонки."""
    await repo.upsert_user(db_session, 1, "Иван", None, None, "ru")

    assert await repo.save_phone(db_session, 1, "+79991234567", "manual") is True
    assert await repo.save_phone(db_session, 1, "+79990000000", "contact") is False

    user = await repo.get_user(db_session, 1)
    assert user is not None
    assert user.phone == "+79991234567"
    assert user.phone_source == "manual"
    assert user.phone_at is not None


async def test_bump_phone_attempts_returns_new_value(db_session: AsyncSession) -> None:
    """Счётчик неудачных попыток растёт и возвращает актуальное значение."""
    await repo.upsert_user(db_session, 1, "Иван", None, None, None)

    assert await repo.bump_phone_attempts(db_session, 1) == 1
    assert await repo.bump_phone_attempts(db_session, 1) == 2

    user = await repo.get_user(db_session, 1)
    assert user is not None
    assert user.phone_attempts == 2


async def test_get_stats_builds_steps_from_config(db_session: AsyncSession) -> None:
    """Шаги воронки строятся по YAML: start + phone_shared + по одному на сообщение."""
    messages = get_config().messages
    await repo.upsert_user(db_session, 1, "Иван", None, "ivan", "ru")
    await repo.log_event(db_session, 1, "start")
    await repo.save_phone(db_session, 1, "+79991234567", "manual")
    await repo.log_event(db_session, 1, "phone_shared", {"source": "manual"})
    for msg in messages:
        await repo.log_event(db_session, 1, "message_sent", {"message_id": msg.id})

    stats = await repo.get_stats(db_session)
    steps = stats["funnel"]["steps"]

    assert stats["funnel"]["started"] == 1
    assert stats["funnel"]["phone_shared"] == 1
    assert len(steps) == 2 + len(messages)
    assert [step["id"] for step in steps] == ["start", "phone_shared", *[m.id for m in messages]]
    assert steps[0]["of_prev"] == 100.0
    assert steps[-1]["count"] == 1
    assert stats["phone_source"] == {"contact": 0, "manual": 1, "manual_share": 100.0}
    assert stats["today"]["started"] == 1
    # Даты из SQLite приходят naive — вычитание не должно падать.
    assert stats["avg_seconds_to_phone"] is not None


async def test_log_event_payload_roundtrip(db_session: AsyncSession) -> None:
    """payload пишется JSON-строкой и находится поиском по значению поля."""
    event = await repo.log_event(db_session, 1, "webapp_opened", {"auth_date": "1737373737"})
    assert event.payload is not None
    assert json.loads(event.payload) == {"auth_date": "1737373737"}

    assert await repo.has_event_with_payload_value(
        db_session, 1, "webapp_opened", "auth_date", "1737373737"
    )
    assert not await repo.has_event_with_payload_value(
        db_session, 1, "webapp_opened", "auth_date", "1700000000"
    )

    # Числовой auth_date в payload тоже должен находиться.
    await repo.log_event(db_session, 2, "webapp_opened", {"auth_date": 1737373737})
    assert await repo.has_event_with_payload_value(
        db_session, 2, "webapp_opened", "auth_date", "1737373737"
    )


async def test_create_scheduled_message_is_idempotent(db_session: AsyncSession) -> None:
    """Повтор не плодит записи и не трогает уже отправленное сообщение."""
    message_id = get_config().messages[0].id
    now = datetime.now(timezone.utc)

    first = await repo.create_scheduled_message(db_session, 1, message_id, now)
    again = await repo.create_scheduled_message(
        db_session, 1, message_id, now + timedelta(minutes=5)
    )
    assert first.id == again.id

    await repo.mark_message_sent(db_session, 1, message_id)
    await repo.create_scheduled_message(db_session, 1, message_id, now + timedelta(minutes=10))

    row = await repo.get_scheduled_message(db_session, 1, message_id)
    assert row is not None
    assert row.status == "sent"
    assert row.sent_at is not None

    total = await db_session.scalar(select(func.count()).select_from(ScheduledMessage))
    assert total == 1


async def test_reset_user_clears_phone_and_schedule(db_session: AsyncSession) -> None:
    """/reset обнуляет телефон, сносит расписание и позволяет начать заново."""
    message_id = get_config().messages[0].id
    await repo.upsert_user(db_session, 1, "Иван", None, None, None)
    await repo.save_phone(db_session, 1, "+79991234567", "contact")
    await repo.bump_phone_attempts(db_session, 1)
    await repo.create_scheduled_message(db_session, 1, message_id, datetime.now(timezone.utc))

    assert await repo.reset_user(db_session, 1) is True

    user = await repo.get_user(db_session, 1)
    assert user is not None
    assert user.phone is None
    assert user.phone_source is None
    assert user.phone_at is None
    assert user.phone_attempts == 0

    left = await db_session.scalar(select(func.count()).select_from(ScheduledMessage))
    assert left == 0
    assert await repo.save_phone(db_session, 1, "+79991112233", "manual") is True


async def test_reset_user_returns_false_for_unknown(db_session: AsyncSession) -> None:
    """Неизвестный пользователь — False, без исключений."""
    assert await repo.reset_user(db_session, 999) is False


async def test_get_timeline_returns_exact_number_of_days(db_session: AsyncSession) -> None:
    """Ровно `days` точек, включая сегодня; пустые дни не пропускаются."""
    await repo.log_event(db_session, 1, "start")

    rows = await repo.get_timeline(db_session, 7)

    assert len(rows) == 7
    today = datetime.now(timezone.utc).date()
    assert rows[-1]["date"] == today.isoformat()
    assert rows[0]["date"] == (today - timedelta(days=6)).isoformat()
    assert rows[-1]["started"] == 1
    assert rows[0]["phone_shared"] == 0


async def test_get_recent_users_masks_phone(db_session: AsyncSession) -> None:
    """Телефон отдаётся только в маскированном виде."""
    await repo.upsert_user(db_session, 1, "Иван", None, "ivan", "ru")
    await repo.save_phone(db_session, 1, "+79991234567", "manual")

    rows = await repo.get_recent_users(db_session, limit=10)

    assert len(rows) == 1
    assert rows[0]["tg_id"] == 1
    assert rows[0]["phone"] is not None
    assert "*" in rows[0]["phone"]
    assert "1234567" not in rows[0]["phone"]
    assert rows[0]["finished"] is False


async def test_get_recent_users_finished_flag(db_session: AsyncSession) -> None:
    """finished=True, когда отправлены все сообщения из YAML."""
    messages = get_config().messages
    await repo.upsert_user(db_session, 1, "Иван", None, None, None)
    for msg in messages:
        await repo.create_scheduled_message(db_session, 1, msg.id, datetime.now(timezone.utc))
        await repo.mark_message_sent(db_session, 1, msg.id)

    rows = await repo.get_recent_users(db_session)

    assert rows[0]["finished"] is True


async def test_get_message_stats_row_per_message(db_session: AsyncSession) -> None:
    """По строке на каждое сообщение конфига, порядок — как в YAML."""
    messages = get_config().messages
    first = messages[0]
    await repo.create_scheduled_message(db_session, 1, first.id, datetime.now(timezone.utc))
    await repo.mark_message_sent(db_session, 1, first.id)
    await repo.create_scheduled_message(db_session, 2, first.id, datetime.now(timezone.utc))

    rows = await repo.get_message_stats(db_session)

    assert len(rows) == len(messages)
    assert [row["message_id"] for row in rows] == [msg.id for msg in messages]
    assert rows[0]["title"] == "Сообщение 1"
    assert rows[0]["sent"] == 1
    assert rows[0]["pending"] == 1
    assert rows[0]["failed"] == 0
    assert rows[0]["blocked"] == 0

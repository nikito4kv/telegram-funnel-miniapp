"""ORM-модели проекта: пользователи, события, запланированные сообщения.

Все временные метки хранятся в aware UTC. `datetime.utcnow()` в проекте запрещён,
дефолты задаются на стороне Python (`func.now()` в SQLite вернул бы naive-строку
в локальной зоне и сломал бы правило «везде aware UTC»).
"""

from datetime import datetime, timezone

from sqlalchemy import BigInteger, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    """Текущее время в aware UTC — единая точка получения «сейчас» для моделей."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Базовый класс декларативных моделей."""


class User(Base):
    """Пользователь бота. Телефон хранится строго в E.164 (+79991234567)."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(64))
    first_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    last_name: Mapped[str | None] = mapped_column(String(128))
    language_code: Mapped[str | None] = mapped_column(String(16))
    phone: Mapped[str | None] = mapped_column(String(32))
    # "contact" — номер получен кнопкой Telegram, "manual" — введён текстом.
    phone_source: Mapped[str | None] = mapped_column(String(16))
    phone_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    phone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Event(Base):
    """Журнал действий — источник правды для дашборда."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, index=True, nullable=False)
    # start | phone_shared | phone_invalid | message_sent | message_failed | webapp_opened
    type: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    # JSON-строка, например {"message_id": "msg_1_bonuses"}
    payload: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), index=True, nullable=False, default=utcnow
    )


class ScheduledMessage(Base):
    """Запланированная отправка сообщения воронки конкретному пользователю."""

    __tablename__ = "scheduled_messages"
    __table_args__ = (UniqueConstraint("tg_id", "message_id", name="uq_scheduled_tg_message"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, index=True, nullable=False)
    message_id: Mapped[str] = mapped_column(String(64), nullable=False)
    scheduled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # pending | sent | failed | blocked
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    error: Mapped[str | None] = mapped_column(Text)

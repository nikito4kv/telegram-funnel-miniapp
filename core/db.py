"""Асинхронный движок SQLite, фабрика сессий и создание схемы.

Движок и sessionmaker — модульные синглтоны: бот, API и скрипты работают
с одним файлом БД. `reset_engine()` нужен тестам, чтобы переключаться
на временную базу между тестами.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.models import Base
from core.settings import get_settings

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    """Вернуть (и при первом обращении создать) асинхронный движок."""
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_async_engine(f"sqlite+aiosqlite:///{settings.DB_PATH}", echo=False)

        @event.listens_for(_engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_conn: Any, _record: Any) -> None:
            """WAL и внешние ключи. Только через курсор: адаптер aiosqlite
            не гарантирует наличие execute у самого соединения."""
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """Вернуть (и при первом обращении создать) фабрику асинхронных сессий."""
    global _sessionmaker
    if _sessionmaker is None:
        # expire_on_commit=False: иначе обращение к атрибутам после commit
        # вызовет ленивую подгрузку вне await и упадёт с MissingGreenlet.
        _sessionmaker = async_sessionmaker(
            bind=get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
        )
    return _sessionmaker


async def init_models() -> None:
    """Создать таблицы, которых ещё нет. Миграции проекту не нужны."""
    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


def reset_engine() -> None:
    """Сбросить синглтоны и закрыть пул. Нужно тестам между кейсами."""
    global _engine, _sessionmaker
    engine = _engine
    _engine = None
    _sessionmaker = None
    if engine is not None:
        # Файловая SQLite через aiosqlite работает на NullPool — открытых
        # соединений в пуле нет, поэтому dispose безопасен из синхронного кода.
        engine.sync_engine.dispose()


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Сессия с автоматическим commit/rollback и гарантированным закрытием."""
    session = get_sessionmaker()()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()

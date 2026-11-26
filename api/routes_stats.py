"""Эндпоинты дашборда `/api/*`: агрегаты воронки для мини-аппа.

Весь роутер закрыт зависимостью `require_admin` — это внутренние данные.
Структуры ответов заданы «API-контрактом»: здесь только прокидываем результат
из `core.repo`, никакой логики подсчёта в роутере нет.
"""

from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from api.tg_auth import require_admin
from core import repo
from core.db import session_scope


async def get_session() -> AsyncIterator[AsyncSession]:
    """Сессия БД на время одного запроса; commit/rollback берёт на себя session_scope."""
    async with session_scope() as session:
        yield session


# Depends/Query кладём в Annotated, а не в значение по умолчанию: так не срабатывает
# ruff B008 («вызов функции в дефолтном аргументе»), поведение FastAPI при этом то же.
SessionDep = Annotated[AsyncSession, Depends(get_session)]

# dependencies на уровне роутера — чтобы ни один будущий /api/* не остался без проверки.
router = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])


@router.get("/stats")
async def read_stats(session: SessionDep) -> dict[str, Any]:
    """Сводка по воронке. Список шагов repo собирает динамически по messages[] из YAML."""
    # generated_at приходит уже из repo: единственная точка, где берётся «сейчас».
    return await repo.get_stats(session)


@router.get("/timeline")
async def read_timeline(
    session: SessionDep,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
) -> list[dict[str, Any]]:
    """Точки графика по дням (UTC): ровно `days` штук, включая сегодня, без пропусков."""
    return await repo.get_timeline(session, days)


@router.get("/users")
async def read_users(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
) -> list[dict[str, Any]]:
    """Последние пользователи; телефон приходит из repo уже маскированным."""
    return await repo.get_recent_users(session, limit)


@router.get("/messages")
async def read_messages(session: SessionDep) -> list[dict[str, Any]]:
    """Статусы отправок по каждому message_id, порядок — как в YAML."""
    return await repo.get_message_stats(session)

"""Middleware, подкладывающая запись пользователя из БД в data хендлеров."""

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

from core import repo
from core.db import session_scope


class UserMiddleware(BaseMiddleware):
    """Внешняя (outer) middleware: кладёт в data["user"] запись User или None.

    Состояние воронки берём из базы, а не из FSM: MemoryStorage живёт в памяти
    процесса и после перезапуска бота пропадает вместе с ожиданием телефона.
    Один запрос на апдейт — результатом пользуются и фильтры, и хендлеры.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        """Прочитать пользователя по event.from_user.id и передать управление дальше."""
        data["user"] = None
        tg_id: int | None = None
        if isinstance(event, Message) and event.from_user is not None:
            tg_id = event.from_user.id
        if tg_id is not None:
            async with session_scope() as session:
                db_user = await repo.get_user(session, tg_id)
                if db_user is not None:
                    # Отцепляем объект от сессии: после commit/close атрибуты
                    # привязанной записи протухают и читать их было бы нельзя.
                    session.expunge(db_user)
                data["user"] = db_user
        return await handler(event, data)

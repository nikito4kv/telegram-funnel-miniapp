"""Хендлер команды /start — вход в воронку."""

import logging

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from bot.keyboards import phone_request_kb
from bot.texts import render
from core import repo
from core.config_loader import get_config
from core.db import session_scope

logger = logging.getLogger(__name__)

router = Router(name="start")


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    """Создать или обновить пользователя и предложить оставить телефон.

    Повторный /start не создаёт дубль (upsert по tg_id) и не запускает воронку
    заново, если телефон уже получен.
    """
    from_user = message.from_user
    if from_user is None:
        return
    config = get_config()
    async with session_scope() as session:
        db_user = await repo.upsert_user(
            session,
            tg_id=from_user.id,
            first_name=from_user.first_name or "",
            last_name=from_user.last_name,
            username=from_user.username,
            language_code=from_user.language_code,
        )
        await repo.log_event(session, from_user.id, "start")
        # Значения читаем внутри сессии: после commit атрибуты записи протухают.
        # data["user"] здесь — состояние ДО upsert, поэтому опираемся на его результат.
        has_phone = db_user.phone is not None
    logger.info("start от %s, телефон уже есть: %s", from_user.id, has_phone)
    if has_phone:
        await message.answer(config.misc.fallback)
        return
    await message.answer(
        render(
            config.welcome.text,
            None,
            first_name=from_user.first_name or "",
            last_name=from_user.last_name or "",
            username=from_user.username or "",
        ),
        reply_markup=phone_request_kb(config.welcome.button_phone),
    )

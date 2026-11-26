"""Хендлер команды /reset — сброс профиля для повторного прохода воронки."""

import logging

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from bot.filters import IsAdmin
from bot.scheduler import cancel_funnel
from core import repo
from core.config_loader import get_config
from core.db import session_scope

logger = logging.getLogger(__name__)

router = Router(name="reset")


@router.message(Command("reset"), IsAdmin())
async def cmd_reset(message: Message) -> None:
    """Обнулить телефон и попытки, снять запланированные сообщения.

    У не-админа фильтр не пройдёт и сообщение уедет в fallback — это ожидаемое
    поведение, отдельного ответа «нет прав» не даём.
    """
    from_user = message.from_user
    if from_user is None:
        return
    async with session_scope() as session:
        await repo.reset_user(session, from_user.id)
    await cancel_funnel(from_user.id)
    logger.info("профиль %s сброшен админом", from_user.id)
    await message.answer(get_config().misc.reset_done)

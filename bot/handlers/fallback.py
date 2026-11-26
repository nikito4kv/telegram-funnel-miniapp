"""Страховочный хендлер: ловит всё, что не разобрали роутеры выше."""

from aiogram import Router
from aiogram.types import Message

from core.config_loader import get_config

router = Router(name="fallback")


@router.message()
async def catch_all(message: Message) -> None:
    """Ответ на любое сообщение вне сценария. Роутер подключается последним."""
    await message.answer(get_config().misc.fallback)

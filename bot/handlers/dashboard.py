"""Хендлер команды /dashboard — вход в мини-апп со статистикой. Только для админов."""

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from bot.filters import IsAdmin
from bot.keyboards import dashboard_kb
from core.config_loader import get_config
from core.runtime_state import read_webapp_url

router = Router(name="dashboard")


@router.message(Command("dashboard"), IsAdmin())
async def cmd_dashboard(message: Message) -> None:
    """Прислать кнопку открытия дашборда.

    URL берём из runtime.json в момент вызова: туннель могли поднять уже после
    старта бота. Если URL нет — отвечаем текстом-заглушкой, бот не падает.

    У не-админа фильтр не пройдёт и сообщение уедет в fallback — как и /reset:
    дашборд показывает телефоны пользователей, знать о нём обычному человеку
    незачем, а отдельный ответ «нет прав» только подсказал бы, что команда есть.
    """
    config = get_config()
    url = read_webapp_url()
    if url is None:
        await message.answer(config.webapp.no_tunnel_text)
        return
    await message.answer(
        config.webapp.inline_button_text,
        reply_markup=dashboard_kb(config.webapp.inline_button_text, url),
    )

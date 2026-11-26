"""Кнопка меню бота, открывающая мини-апп дашборда. Ставится только админам."""

import logging

from aiogram import Bot
from aiogram.types import MenuButtonDefault, MenuButtonWebApp, WebAppInfo

from core.config_loader import get_config
from core.runtime_state import read_webapp_url
from core.settings import get_settings

logger = logging.getLogger(__name__)


async def setup_menu_button(bot: Bot) -> None:
    """Сбросить общую кнопку меню и поставить кнопку дашборда каждому админу.

    Дашборд админский: обычному пользователю кнопка не нужна, а по нажатию он
    получил бы 403. Вызов без chat_id меняет кнопку сразу всем — поэтому общую
    сбрасываем в стандартную, а WebApp-кнопку ставим адресно, чат за чатом.
    Сброс делаем всегда: в прошлых запусках кнопка могла уехать всем подряд.
    """
    try:
        await bot.set_chat_menu_button(menu_button=MenuButtonDefault())
    except Exception:
        logger.warning("не удалось сбросить общую кнопку меню", exc_info=True)

    url = read_webapp_url()
    if url is None:
        logger.info("runtime.json пуст, кнопку дашборда не ставим")
        return
    config = get_config()
    button = MenuButtonWebApp(
        text=config.webapp.menu_button_text,
        web_app=WebAppInfo(url=url),
    )
    for admin_id in get_settings().ADMIN_IDS:
        # Ошибку Bot API гасим логом: админ мог ещё не открыть чат с ботом,
        # и это не повод не запускать воронку.
        try:
            await bot.set_chat_menu_button(chat_id=admin_id, menu_button=button)
        except Exception:
            logger.warning("не удалось поставить кнопку меню админу %s", admin_id, exc_info=True)
        else:
            logger.info("кнопка меню админа %s указывает на %s", admin_id, url)

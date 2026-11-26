"""Точка входа бота: python -m bot."""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties

from bot import scheduler
from bot.handlers import dashboard, fallback, phone, reset, start
from bot.menu_button import setup_menu_button
from bot.middlewares import UserMiddleware
from core.config_loader import get_config
from core.db import init_models
from core.settings import get_settings

logger = logging.getLogger(__name__)


def setup_logging(level: str) -> None:
    """Настроить корневой логгер по LOG_LEVEL из .env."""
    logging.basicConfig(
        level=level.upper(),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )


def build_dispatcher() -> Dispatcher:
    """Собрать диспетчер. Без storage: состояние воронки живёт в БД, а не в FSM."""
    dp = Dispatcher()
    # Outer middleware: отрабатывает до фильтров, поэтому PhoneMissing уже видит data["user"].
    dp.message.outer_middleware(UserMiddleware())
    # Порядок роутеров важен: start -> phone -> dashboard -> reset -> fallback.
    dp.include_router(start.router)
    dp.include_router(phone.router)
    dp.include_router(dashboard.router)
    dp.include_router(reset.router)
    dp.include_router(fallback.router)
    return dp


async def main() -> None:
    """Поднять бота: база, шедулер, кнопка меню, long polling."""
    settings = get_settings()
    config = get_config()
    setup_logging(settings.LOG_LEVEL)
    logger.info("запускаем воронку %s", config.meta.funnel_name)

    await init_models()

    bot = Bot(
        token=settings.BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=config.meta.parse_mode),
    )
    dp = build_dispatcher()
    scheduler.setup(bot)
    await setup_menu_button(bot)
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)
    finally:
        await scheduler.shutdown()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        # Ctrl+C — штатная остановка, трейсбек не нужен.
        logging.getLogger(__name__).info("остановлено пользователем")

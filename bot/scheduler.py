"""Планировщик отложенных сообщений воронки (APScheduler 3.x + persistent jobstore).

Задачи переживают перезапуск процесса: они лежат в отдельном SQLite-файле jobs.db.
Персистентность накладывает два ограничения, вокруг которых построен весь модуль:

1. Задача пиклится целиком — и ссылка на функцию, и её аргументы. Поэтому
   `send_funnel_message` — модульная функция (APScheduler сохраняет её как ссылку
   `bot.scheduler:send_funnel_message`), а в args уходят только примитивы.
   Объект `Bot` не пиклится, поэтому он живёт в модульном синглтоне `_bot`.
2. Задача удаляется из jobs.db уже ПОСЛЕ успешного выполнения. Если процесс убить
   в окне между «сообщение ушло» и «задача удалена», при следующем старте
   misfire_grace_time заставит задачу отработать снова. От этого дубля защищает
   проверка статуса в БД в самом начале `send_funnel_message`.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from apscheduler.jobstores.base import JobLookupError
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from bot.keyboards import build_message_keyboard
from bot.texts import render
from core import repo
from core.config_loader import MessageConfig, get_config
from core.db import session_scope

logger = logging.getLogger(__name__)

# Задачи храним в ОТДЕЛЬНОМ файле, не в funnel.db. Причина: SQLAlchemyJobStore из
# APScheduler 3.x синхронный, URL "sqlite+aiosqlite:///..." он не примет, а два разных
# движка (sync + async) на одном файле регулярно дают "database is locked".
# Путь считаем от корня проекта, а не от cwd: бота можно запустить из любой директории.
JOBS_DB_PATH = Path(__file__).resolve().parent.parent / "jobs.db"
JOBS_DB_URL = f"sqlite:///{JOBS_DB_PATH.as_posix()}"

# ВАЖНО (плата за простоту): синхронный jobstore пишет в SQLite блокирующе, прямо
# из event loop — каждый add_job/remove_job на доли миллисекунды тормозит цикл.
# На двух-трёх задачах на пользователя это незаметно, но тащить такую схему
# в высоконагруженный прод нельзя: там нужен отдельный процесс-планировщик
# или брокер (Redis/RabbitMQ) вместо файловой БД.

_bot: Bot | None = None
_scheduler: AsyncIOScheduler | None = None


def setup(bot: Bot) -> AsyncIOScheduler:
    """Создать и запустить планировщик, запомнив Bot в модульном синглтоне."""
    global _bot, _scheduler

    _bot = bot
    if _scheduler is None:
        # timezone=UTC обязателен: весь проект работает на aware UTC, локальная зона
        # машины не должна влиять на время срабатывания задач.
        _scheduler = AsyncIOScheduler(
            jobstores={"default": SQLAlchemyJobStore(url=JOBS_DB_URL)},
            timezone=timezone.utc,
        )
    if not _scheduler.running:
        _scheduler.start()
        logger.info("Планировщик запущен, хранилище задач: %s", JOBS_DB_PATH)
    return _scheduler


def get_scheduler() -> AsyncIOScheduler:
    """Вернуть запущенный планировщик. Без setup() — это ошибка порядка инициализации."""
    if _scheduler is None:
        raise RuntimeError("Планировщик не инициализирован: сначала вызовите setup(bot)")
    return _scheduler


async def schedule_funnel(tg_id: int) -> None:
    """Поставить в очередь все сообщения воронки для пользователя."""
    scheduler = get_scheduler()
    now = datetime.now(timezone.utc)
    plan: list[tuple[MessageConfig, datetime]] = [
        (msg, now + timedelta(seconds=msg.delay_seconds)) for msg in get_config().messages
    ]

    # Сначала фиксируем план в БД (статус pending), потом ставим задачи: если задача
    # сработает, строка для отметки "sent" уже будет на месте.
    async with session_scope() as session:
        for msg, run_at in plan:
            await repo.create_scheduled_message(session, tg_id, msg.id, run_at)

    for msg, run_at in plan:
        scheduler.add_job(
            send_funnel_message,
            trigger="date",
            run_date=run_at,
            args=[tg_id, msg.id],
            # Идемпотентный id — вторая линия защиты от задвоения воронки:
            # повторный /start просто перезапишет уже стоящую задачу.
            id=f"{tg_id}:{msg.id}",
            replace_existing=True,
            # Бот лежал в момент срабатывания — отправим при подъёме, а не потеряем.
            misfire_grace_time=3600,
        )

    logger.info("Запланировано сообщений: %s для tg_id=%s", len(plan), tg_id)


async def send_funnel_message(tg_id: int, message_id: str) -> None:
    """Отправить одно сообщение воронки. Наружу не выпускает ни одного исключения."""
    async with session_scope() as session:
        # Защита от дубля: задача могла отработать до падения процесса, но не успеть
        # удалиться из jobs.db. Статус в БД — единственный надёжный признак отправки.
        row = await repo.get_scheduled_message(session, tg_id, message_id)
        if row is not None and row.status == "sent":
            logger.info("Сообщение %s для tg_id=%s уже отправлено, пропускаем", message_id, tg_id)
            return

        msg = next((item for item in get_config().messages if item.id == message_id), None)
        if msg is None:
            # Сообщение убрали из YAML, пока задача ждала своего часа — это не ошибка.
            logger.warning("Сообщение %s отсутствует в конфиге, задача пропущена", message_id)
            return

        user = await repo.get_user(session, tg_id)
        text = render(msg.text, user)

    bot = _bot
    if bot is None:
        logger.error("Bot не задан: setup(bot) не вызывался, сообщение %s не ушло", message_id)
        return

    # Клавиатуру собираем в момент отправки: для type=webapp URL берётся из runtime.json
    # именно сейчас, а не в момент планирования (туннель мог подняться позже).
    keyboard = build_message_keyboard(msg)

    try:
        try:
            await bot.send_message(chat_id=tg_id, text=text, reply_markup=keyboard)
        except TelegramRetryAfter as exc:
            # Flood control: ждём столько, сколько просит Telegram, и пробуем ОДИН раз.
            logger.warning(
                "Flood control для tg_id=%s, ждём %s c перед повтором", tg_id, exc.retry_after
            )
            await asyncio.sleep(exc.retry_after + 1)
            await bot.send_message(chat_id=tg_id, text=text, reply_markup=keyboard)
    except TelegramForbiddenError:
        # Пользователь заблокировал бота — штатный исход воронки, а не ошибка кода,
        # поэтому WARNING без трейсбека.
        logger.warning("tg_id=%s заблокировал бота, сообщение %s не доставлено", tg_id, message_id)
        async with session_scope() as session:
            await repo.mark_message_blocked(session, tg_id, message_id)
        return
    except Exception as exc:  # TelegramBadRequest, сетевые сбои и всё остальное
        logger.exception("Не удалось отправить сообщение %s для tg_id=%s", message_id, tg_id)
        async with session_scope() as session:
            await repo.mark_message_failed(session, tg_id, message_id, str(exc))
            await repo.log_event(
                session,
                tg_id,
                "message_failed",
                {"message_id": message_id, "error": str(exc)},
            )
        return

    async with session_scope() as session:
        await repo.mark_message_sent(session, tg_id, message_id)
        await repo.log_event(session, tg_id, "message_sent", {"message_id": message_id})


async def cancel_funnel(tg_id: int) -> None:
    """Снять все задачи воронки пользователя (нужно админской команде /reset)."""
    scheduler = get_scheduler()
    for msg in get_config().messages:
        try:
            scheduler.remove_job(f"{tg_id}:{msg.id}")
        except JobLookupError:
            # Задача уже отработала или её не было — это нормально.
            continue
    logger.info("Задачи воронки для tg_id=%s сняты", tg_id)


async def shutdown() -> None:
    """Остановить планировщик и обнулить синглтоны (вызывается при выключении бота)."""
    global _bot, _scheduler

    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=False)
        logger.info("Планировщик остановлен")
    _scheduler = None
    _bot = None

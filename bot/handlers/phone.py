"""Хендлеры шага «оставьте телефон»: кнопка контакта, ручной ввод и страховка.

Состояние определяет фильтр PhoneMissing (данные из БД), а не FSM: после
перезапуска процесса бот всё так же ждёт номер от тех, кто его ещё не оставил.
"""

import logging

from aiogram import F, Router
from aiogram.types import Message, ReplyKeyboardRemove

from bot.filters import NotCommand, PhoneMissing
from bot.scheduler import schedule_funnel
from bot.texts import render
from core import repo
from core.config_loader import get_config
from core.db import session_scope
from core.phone import format_for_display, looks_like_number, normalize_contact, parse_phone

logger = logging.getLogger(__name__)

router = Router(name="phone")


async def accept_phone(message: Message, tg_id: int, e164: str, source: str) -> None:
    """Единая ветка приёма номера: сохранить, подтвердить, запланировать воронку.

    save_phone атомарен, поэтому гонка двух быстрых сообщений подряд не задвоит
    расписание: второй вызов получит False и просто ответит дежурным текстом.
    """
    config = get_config()
    async with session_scope() as session:
        saved = await repo.save_phone(session, tg_id, e164, source)
        if saved:
            await repo.log_event(session, tg_id, "phone_shared", {"source": source})
    if not saved:
        logger.info("телефон %s уже был принят ранее, воронку не планируем", tg_id)
        await message.answer(config.misc.fallback)
        return
    from_user = message.from_user
    text = render(
        config.phone_received.text,
        None,
        first_name=from_user.first_name if from_user else "",
        last_name=(from_user.last_name or "") if from_user else "",
        username=(from_user.username or "") if from_user else "",
        phone=format_for_display(e164, config.phone_input.display_format),
    )
    markup = ReplyKeyboardRemove() if config.phone_received.remove_keyboard else None
    await message.answer(text, reply_markup=markup)
    await schedule_funnel(tg_id)


async def _reject_phone(message: Message, tg_id: int, raw: str) -> None:
    """Номер не разобрался: засчитать попытку и подсказать формат.

    В событие пишем только причину — присланный текст не сохраняем и не логируем,
    иначе в БД и логах осядут обрывки чужих персональных данных.
    """
    config = get_config()
    reason = (
        "not_a_real_number"
        if looks_like_number(raw, config.phone_input.default_region)
        else "not_parsed"
    )
    async with session_scope() as session:
        attempts = await repo.bump_phone_attempts(session, tg_id)
        await repo.log_event(session, tg_id, "phone_invalid", {"reason": reason})
    logger.info("не разобрали номер у %s, причина %s, попытка %s", tg_id, reason, attempts)
    if attempts >= config.phone_input.too_many_attempts.threshold:
        text = config.phone_input.too_many_attempts.text
    elif reason == "not_a_real_number":
        text = config.phone_input.not_a_real_number
    else:
        text = config.phone_input.invalid
    # Клавиатуру не трогаем: кнопка контакта должна остаться на месте.
    await message.answer(text)


@router.message(PhoneMissing(), F.contact)
async def handle_contact(message: Message) -> None:
    """Номер из кнопки Telegram. Чужой контакт не принимаем и попытку не засчитываем."""
    from_user = message.from_user
    contact = message.contact
    if from_user is None or contact is None:
        return
    config = get_config()
    if contact.user_id != from_user.id:
        await message.answer(config.phone_input.foreign_contact)
        return
    raw = normalize_contact(contact.phone_number)
    e164 = parse_phone(raw)
    if e164 is None:
        await _reject_phone(message, from_user.id, raw)
        return
    await accept_phone(message, from_user.id, e164, "contact")


@router.message(PhoneMissing(), NotCommand(), F.text)
async def handle_text(message: Message) -> None:
    """Номер, написанный руками."""
    from_user = message.from_user
    if from_user is None or message.text is None:
        return
    config = get_config()
    e164 = parse_phone(message.text, config.phone_input.default_region)
    if e164 is None:
        await _reject_phone(message, from_user.id, message.text)
        return
    await accept_phone(message, from_user.id, e164, "manual")


@router.message(PhoneMissing(), NotCommand())
async def handle_other(message: Message) -> None:
    """Стикер, фото, голосовое, гео: подсказываем, попытку не засчитываем."""
    await message.answer(get_config().phone_input.not_text)

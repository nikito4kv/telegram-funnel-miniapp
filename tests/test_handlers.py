"""Тесты хендлеров бота: /start, приём телефона, фильтры и подстановка текстов.

Настоящий Dispatcher здесь не поднимается: он тянет за собой сеть, сессию aiohttp
и жизненный цикл приложения. Вместо этого хендлеры вызываются напрямую с подставным
Message, а порядок фильтров роутера повторяет мини-диспетчер `dispatch_text`.
"""

import json
from dataclasses import dataclass, field
from typing import Any

import pytest
from aiogram.types import (
    MenuButtonDefault,
    MenuButtonWebApp,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.filters import IsAdmin, NotCommand, PhoneMissing
from bot.handlers.phone import handle_contact, handle_text
from bot.handlers.start import cmd_start
from bot.menu_button import setup_menu_button
from bot.texts import render
from core import repo
from core.config_loader import get_config
from core.models import Event, User

TG_ID = 555000111
OTHER_TG_ID = 555000222
VALID_PHONE_TEXT = "+7 999 123-45-67"
VALID_PHONE_E164 = "+79991234567"


# ---------------------------------------------------------------- подставные объекты


class FakeBot:
    """Мок Bot: вместо запроса в Telegram складывает отправленное в список."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_message(
        self, chat_id: int, text: str, reply_markup: Any = None, **kwargs: Any
    ) -> None:
        """Запомнить вызов вместо обращения к Bot API."""
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})


@dataclass
class FakeUser:
    """Минимальный from_user: хендлеры читают только эти поля."""

    id: int = TG_ID
    first_name: str = "Иван"
    last_name: str | None = None
    username: str | None = None
    language_code: str | None = "ru"


@dataclass
class FakeContact:
    """Контакт из кнопки Telegram. user_id чужого контакта не совпадает с from_user.id."""

    phone_number: str
    user_id: int | None = None


@dataclass
class FakeMessage:
    """Подставной Message: answer() уходит в мок Bot, а не в Telegram."""

    text: str | None = None
    contact: FakeContact | None = None
    from_user: FakeUser = field(default_factory=FakeUser)
    bot: FakeBot = field(default_factory=FakeBot)

    async def answer(self, text: str, reply_markup: Any = None, **kwargs: Any) -> None:
        """Тот же контракт, что у aiogram: текст плюс необязательная клавиатура."""
        await self.bot.send_message(chat_id=self.from_user.id, text=text, reply_markup=reply_markup)

    @property
    def answers(self) -> list[dict[str, Any]]:
        """Все ответы хендлера по порядку."""
        return self.bot.sent

    @property
    def last_answer(self) -> dict[str, Any]:
        """Последний ответ хендлера. Отсутствие ответа — сразу понятная ошибка теста."""
        assert self.bot.sent, "хендлер не ответил ни одним сообщением"
        return self.bot.sent[-1]


async def dispatch_text(message: FakeMessage, user: User | None) -> bool:
    """Мини-диспетчер роутера phone для текстового сообщения.

    Повторяет цепочку `PhoneMissing() -> NotCommand() -> handle_text` из
    bot/handlers/phone.py. True — хендлер вызван, False — отсеян фильтром.
    """
    if not await PhoneMissing()(message, user):
        return False
    if not await NotCommand()(message):
        return False
    await handle_text(message)
    return True


# ---------------------------------------------------------------- вспомогательное


async def seed_user(session: AsyncSession, tg_id: int = TG_ID) -> User:
    """Создать пользователя так, как это делает /start, и зафиксировать транзакцию.

    Commit обязателен: хендлеры открывают собственную сессию через session_scope,
    и без фиксации они не увидели бы пользователя.
    """
    await repo.upsert_user(session, tg_id, "Иван", None, None, "ru")
    await session.commit()
    user = await repo.get_user(session, tg_id)
    assert user is not None
    return user


async def read_user(session: AsyncSession, tg_id: int = TG_ID) -> User:
    """Перечитать пользователя после работы хендлера."""
    user = await repo.get_user(session, tg_id)
    assert user is not None
    return user


async def read_events(session: AsyncSession, type_: str) -> list[Event]:
    """Все события указанного типа в порядке добавления."""
    result = await session.execute(select(Event).where(Event.type == type_).order_by(Event.id))
    return list(result.scalars().all())


@pytest.fixture
def schedule_calls(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Подменить планировщик воронки: реальный APScheduler в тестах не нужен.

    Возвращает список tg_id, для которых воронка была запланирована.
    """
    calls: list[int] = []

    async def fake_schedule_funnel(tg_id: int) -> None:
        calls.append(tg_id)

    monkeypatch.setattr("bot.handlers.phone.schedule_funnel", fake_schedule_funnel)
    return calls


# ---------------------------------------------------------------- /start


async def test_start_greets_new_user_with_phone_button(db_session: AsyncSession) -> None:
    """/start новому пользователю: приветствие из YAML и кнопка запроса телефона."""
    config = get_config()
    message = FakeMessage(text="/start")

    await cmd_start(message)

    answer = message.last_answer
    assert "Привет" in answer["text"]
    assert "Иван" in answer["text"]
    markup = answer["reply_markup"]
    assert isinstance(markup, ReplyKeyboardMarkup)
    assert markup.keyboard[0][0].text == config.welcome.button_phone
    assert markup.keyboard[0][0].request_contact is True


async def test_start_creates_user_and_logs_event(db_session: AsyncSession) -> None:
    """После /start в БД есть пользователь и ровно одно событие start."""
    message = FakeMessage(text="/start")

    await cmd_start(message)

    user = await read_user(db_session)
    assert user.tg_id == TG_ID
    assert user.phone is None
    assert len(await read_events(db_session, "start")) == 1


async def test_repeat_start_with_phone_answers_fallback(db_session: AsyncSession) -> None:
    """Повторный /start у пользователя с телефоном: fallback без клавиатуры."""
    await seed_user(db_session)
    await repo.save_phone(db_session, TG_ID, VALID_PHONE_E164, "manual")
    await db_session.commit()
    message = FakeMessage(text="/start")

    await cmd_start(message)

    assert message.last_answer["text"] == get_config().misc.fallback
    assert message.last_answer["reply_markup"] is None


async def test_repeat_start_does_not_create_second_user(db_session: AsyncSession) -> None:
    """Повторный /start не плодит пользователей — upsert идёт по tg_id."""
    await seed_user(db_session)
    await repo.save_phone(db_session, TG_ID, VALID_PHONE_E164, "manual")
    await db_session.commit()

    await cmd_start(FakeMessage(text="/start"))

    assert await db_session.scalar(select(func.count()).select_from(User)) == 1


# ---------------------------------------------------------------- приём номера


async def test_manual_phone_saved_as_e164(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """Номер, написанный текстом, сохраняется в E.164 с источником manual."""
    user = await seed_user(db_session)
    message = FakeMessage(text=VALID_PHONE_TEXT)

    assert await dispatch_text(message, user) is True

    saved = await read_user(db_session)
    assert saved.phone == VALID_PHONE_E164
    assert saved.phone_source == "manual"
    assert saved.phone_at is not None


async def test_manual_phone_schedules_funnel_once(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """Воронка планируется ровно один раз на принятый номер."""
    user = await seed_user(db_session)

    await dispatch_text(FakeMessage(text=VALID_PHONE_TEXT), user)

    assert schedule_calls == [TG_ID]


async def test_second_phone_message_does_not_reschedule_funnel(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """Повтор того же номера не задваивает воронку: save_phone возвращает False."""
    user = await seed_user(db_session)

    await dispatch_text(FakeMessage(text=VALID_PHONE_TEXT), user)
    second = FakeMessage(text=VALID_PHONE_TEXT)
    await handle_text(second)

    assert schedule_calls == [TG_ID]
    assert second.last_answer["text"] == get_config().misc.fallback


async def test_manual_phone_removes_keyboard_and_logs_event(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """После приёма номера клавиатура убирается и пишется событие phone_shared."""
    user = await seed_user(db_session)

    await dispatch_text(FakeMessage(text=VALID_PHONE_TEXT), user)

    events = await read_events(db_session, "phone_shared")
    assert len(events) == 1
    assert events[0].payload is not None
    assert json.loads(events[0].payload) == {"source": "manual"}


async def test_manual_phone_answer_uses_remove_keyboard(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """remove_keyboard: true в YAML означает ReplyKeyboardRemove в ответе."""
    user = await seed_user(db_session)
    message = FakeMessage(text=VALID_PHONE_TEXT)

    await dispatch_text(message, user)

    assert isinstance(message.last_answer["reply_markup"], ReplyKeyboardRemove)


async def test_contact_phone_source_is_contact(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """Номер из кнопки контакта сохраняется с источником contact."""
    await seed_user(db_session)
    # Telegram отдаёт номер без '+', normalize_contact дописывает его сам.
    message = FakeMessage(contact=FakeContact("79991234567", user_id=TG_ID))

    await handle_contact(message)

    saved = await read_user(db_session)
    assert saved.phone == VALID_PHONE_E164
    assert saved.phone_source == "contact"
    assert schedule_calls == [TG_ID]


async def test_foreign_contact_is_rejected(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """Чужой контакт не принимаем: свой текст, телефон не сохранён, воронки нет."""
    await seed_user(db_session)
    message = FakeMessage(contact=FakeContact("79990000000", user_id=OTHER_TG_ID))

    await handle_contact(message)

    assert message.last_answer["text"] == get_config().phone_input.foreign_contact
    saved = await read_user(db_session)
    assert saved.phone is None
    assert schedule_calls == []


async def test_foreign_contact_does_not_count_as_attempt(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """Чужой контакт — не ошибка ввода: счётчик попыток остаётся нулевым."""
    await seed_user(db_session)

    await handle_contact(FakeMessage(contact=FakeContact("79990000000", user_id=OTHER_TG_ID)))

    assert (await read_user(db_session)).phone_attempts == 0
    assert await read_events(db_session, "phone_invalid") == []


# ---------------------------------------------------------------- неудачный ввод


async def test_garbage_text_answers_invalid_and_counts_attempt(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """Текст без номера: подсказка invalid и одна засчитанная попытка."""
    user = await seed_user(db_session)
    message = FakeMessage(text="привет")

    assert await dispatch_text(message, user) is True

    assert message.last_answer["text"] == get_config().phone_input.invalid
    assert (await read_user(db_session)).phone_attempts == 1


async def test_garbage_text_event_holds_only_reason(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """В событии phone_invalid лежит только причина: присланный текст не сохраняем."""
    user = await seed_user(db_session)

    await dispatch_text(FakeMessage(text="мой телефон дома"), user)

    events = await read_events(db_session, "phone_invalid")
    assert len(events) == 1
    assert events[0].payload is not None
    assert json.loads(events[0].payload) == {"reason": "not_parsed"}
    assert "телефон" not in events[0].payload


async def test_short_digits_are_treated_as_garbage(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """«12345» — мусор, а не опечатка: отвечаем invalid со списком форматов.

    parse() разбирает даже пять цифр, поэтому граница проведена по количеству
    цифр (_MIN_TYPO_DIGITS): подсказка «проверьте опечатку» тут бесполезна.
    """
    user = await seed_user(db_session)
    message = FakeMessage(text="12345")

    await dispatch_text(message, user)

    assert message.last_answer["text"] == get_config().phone_input.invalid
    events = await read_events(db_session, "phone_invalid")
    assert events[0].payload is not None
    assert json.loads(events[0].payload) == {"reason": "not_parsed"}
    assert "12345" not in events[0].payload


async def test_typo_in_number_uses_own_text(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """«+7 999 123-45-6» — номер с опечаткой: отвечаем not_a_real_number."""
    user = await seed_user(db_session)
    message = FakeMessage(text="+7 999 123-45-6")

    await dispatch_text(message, user)

    assert message.last_answer["text"] == get_config().phone_input.not_a_real_number
    events = await read_events(db_session, "phone_invalid")
    assert events[0].payload is not None
    assert json.loads(events[0].payload) == {"reason": "not_a_real_number"}


async def test_too_many_attempts_switches_text(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """На попытке номер threshold из YAML приходит текст too_many_attempts."""
    config = get_config()
    threshold = config.phone_input.too_many_attempts.threshold
    user = await seed_user(db_session)

    message = FakeMessage(text="привет")
    for _ in range(threshold):
        message = FakeMessage(text="привет")
        await dispatch_text(message, user)

    assert message.last_answer["text"] == config.phone_input.too_many_attempts.text
    assert (await read_user(db_session)).phone_attempts == threshold


async def test_attempt_before_threshold_keeps_normal_text(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """До порога отвечаем обычной подсказкой, а не текстом «что-то не выходит»."""
    config = get_config()
    user = await seed_user(db_session)

    message = FakeMessage(text="привет")
    for _ in range(config.phone_input.too_many_attempts.threshold - 1):
        message = FakeMessage(text="привет")
        await dispatch_text(message, user)

    assert message.last_answer["text"] == config.phone_input.invalid


# ---------------------------------------------------------------- фильтры


async def test_not_command_filter_skips_dashboard(
    db_session: AsyncSession, schedule_calls: list[int]
) -> None:
    """/dashboard от пользователя без телефона не засчитывается как попытка ввода."""
    user = await seed_user(db_session)
    message = FakeMessage(text="/dashboard")

    assert await dispatch_text(message, user) is False

    assert message.answers == []
    assert (await read_user(db_session)).phone_attempts == 0
    assert await read_events(db_session, "phone_invalid") == []


async def test_is_admin_filter_blocks_regular_user(admin_id: int) -> None:
    """/dashboard проходит только от админа: обычного пользователя фильтр отсекает."""
    assert await IsAdmin()(FakeMessage(text="/dashboard")) is False
    assert await IsAdmin()(FakeMessage(text="/dashboard", from_user=FakeUser(id=admin_id))) is True


async def test_not_command_filter_passes_plain_text() -> None:
    """Обычный текст фильтр NotCommand пропускает."""
    assert await NotCommand()(FakeMessage(text="9991234567")) is True


async def test_phone_missing_filter_blocks_user_with_phone(db_session: AsyncSession) -> None:
    """PhoneMissing отсекает того, у кого телефон уже есть."""
    await seed_user(db_session)
    await repo.save_phone(db_session, TG_ID, VALID_PHONE_E164, "manual")
    await db_session.commit()
    user = await read_user(db_session)

    assert await PhoneMissing()(FakeMessage(text="ещё раз"), user) is False
    assert await PhoneMissing()(FakeMessage(text="ещё раз"), None) is True


# ---------------------------------------------------------------- подстановка текстов


def test_render_substitutes_first_name() -> None:
    """{first_name} заменяется переданным значением."""
    assert render("Привет, {first_name}!", None, first_name="Иван") == "Привет, Иван!"


def test_render_replaces_unknown_placeholder_with_empty_string() -> None:
    """Неизвестный плейсхолдер превращается в пустую строку, а не роняет отправку."""
    assert render("{first_name}|{unknown}|", None, first_name="Иван") == "Иван||"


def test_render_without_values_gives_empty_placeholders() -> None:
    """Без пользователя и без extra все плейсхолдеры пустые."""
    assert render("[{first_name}][{phone}]") == "[][]"


def test_render_takes_fields_from_user() -> None:
    """Поля пользователя подставляются, если extra не переопределяет их."""
    user = User(tg_id=TG_ID, first_name="Иван", username="ivan", phone=VALID_PHONE_E164)
    assert render("{first_name} {username} {phone}", user) == f"Иван ivan {VALID_PHONE_E164}"


def test_render_extra_wins_over_user_fields() -> None:
    """extra важнее полей пользователя: в {phone} попадает формат для показа."""
    user = User(tg_id=TG_ID, first_name="Иван", phone=VALID_PHONE_E164)
    assert render("{phone}", user, phone=VALID_PHONE_TEXT) == VALID_PHONE_TEXT


# ---------------------------------------------------------------- кнопка меню


class FakeMenuBot:
    """Мок Bot для setup_menu_button: складывает вызовы вместо запроса в Telegram."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def set_chat_menu_button(self, menu_button: Any, chat_id: int | None = None) -> None:
        """Запомнить, какая кнопка и в какой чат уехала. chat_id=None — общая кнопка."""
        self.calls.append({"chat_id": chat_id, "menu_button": menu_button})


async def test_menu_button_only_for_admins(monkeypatch: pytest.MonkeyPatch, admin_id: int) -> None:
    """Кнопка дашборда уходит адресно админам, а общая кнопка сбрасывается."""
    monkeypatch.setattr("bot.menu_button.read_webapp_url", lambda: "https://example.test")
    bot = FakeMenuBot()

    await setup_menu_button(bot)  # type: ignore[arg-type]

    assert bot.calls[0]["chat_id"] is None
    assert isinstance(bot.calls[0]["menu_button"], MenuButtonDefault)
    webapp_calls = [c for c in bot.calls if isinstance(c["menu_button"], MenuButtonWebApp)]
    assert [call["chat_id"] for call in webapp_calls] == [admin_id]


async def test_menu_button_reset_even_without_tunnel(monkeypatch: pytest.MonkeyPatch) -> None:
    """Без URL туннеля WebApp-кнопку не ставим, но общую всё равно сбрасываем."""
    monkeypatch.setattr("bot.menu_button.read_webapp_url", lambda: None)
    bot = FakeMenuBot()

    await setup_menu_button(bot)  # type: ignore[arg-type]

    assert len(bot.calls) == 1
    assert isinstance(bot.calls[0]["menu_button"], MenuButtonDefault)

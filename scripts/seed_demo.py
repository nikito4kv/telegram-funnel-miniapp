"""Наполняет БД демо-данными, чтобы дашборд не был пустым.

Создаёт фиксированный набор из 50 демонстрационных пользователей с разбросом
по датам за последние 7 дней: часть оставила телефон (кнопкой или вручную),
часть ошибалась при ручном вводе номера. Для оставивших телефон создаётся
расписание сообщений воронки (msg-и берутся из config/funnel.yaml).

Запуск: python scripts/seed_demo.py
Идемпотентен: перед вставкой удаляет свои же демо-записи по диапазону tg_id,
поэтому повторный запуск не задваивает данные.
"""

import asyncio
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import delete  # noqa: E402

from core.config_loader import MessageConfig, get_config  # noqa: E402
from core.db import init_models, session_scope  # noqa: E402
from core.models import Event, ScheduledMessage, User  # noqa: E402

# Диапазон tg_id для демо-пользователей — заведомо не пересекается с реальными.
DEMO_TG_ID_START = 900_000_001
DEMO_TG_ID_END = 900_000_050
DEMO_USER_COUNT = DEMO_TG_ID_END - DEMO_TG_ID_START + 1

# Фиксированный seed — повторный прогон даёт тот же набор данных.
RNG = random.Random(42)

# Правдоподобные, но вымышленные имена и фамилии для демо-данных. Это НЕ пользовательский
# текст воронки (он весь в config/funnel.yaml), поэтому хардкод здесь допустим.
MALE_FIRST_NAMES = [
    "Иван",
    "Пётр",
    "Сергей",
    "Алексей",
    "Дмитрий",
    "Николай",
    "Максим",
    "Андрей",
    "Михаил",
    "Владимир",
    "Артём",
    "Егор",
    "Роман",
    "Кирилл",
    "Денис",
    "Олег",
    "Игорь",
    "Виктор",
    "Павел",
    "Антон",
]
MALE_LAST_NAMES = [
    "Иванов",
    "Петров",
    "Сидоров",
    "Смирнов",
    "Кузнецов",
    "Попов",
    "Соколов",
    "Лебедев",
    "Новиков",
    "Морозов",
    "Волков",
    "Алексеев",
    "Егоров",
    "Павлов",
    "Козлов",
    "Степанов",
    "Николаев",
    "Орлов",
    "Андреев",
    "Макаров",
]
FEMALE_FIRST_NAMES = [
    "Анна",
    "Мария",
    "Елена",
    "Ольга",
    "Наталья",
    "Татьяна",
    "Ирина",
    "Светлана",
    "Екатерина",
    "Юлия",
    "Виктория",
    "Дарья",
    "Анастасия",
    "Полина",
    "Ксения",
    "Марина",
    "Алина",
    "Вероника",
    "Софья",
    "Кристина",
]
FEMALE_LAST_NAMES = [
    "Иванова",
    "Петрова",
    "Сидорова",
    "Смирнова",
    "Кузнецова",
    "Попова",
    "Соколова",
    "Лебедева",
    "Новикова",
    "Морозова",
    "Волкова",
    "Алексеева",
    "Егорова",
    "Павлова",
    "Козлова",
    "Степанова",
    "Николаева",
    "Орлова",
    "Андреева",
    "Макарова",
]

# Простая транслитерация — только для генерации правдоподобных username.
TRANSLIT = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "h",
    "ц": "c",
    "ч": "ch",
    "ш": "sh",
    "щ": "sch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}

# Текст ошибки при неудачной отправке — внутренний лог, не текст воронки.
FAILED_ERRORS = [
    "TelegramRetryAfter: превышен лимит запросов",
    "TelegramNetworkError: таймаут соединения",
]


def transliterate(text: str) -> str:
    """Кириллица -> латиница, для генерации username."""
    return "".join(TRANSLIT.get(ch, ch) for ch in text.lower())


def make_phone(used: set[str]) -> str:
    """Вымышленный номер в E.164: +7999000XXXX. Блок 999-000 не принадлежит реальным людям."""
    while True:
        phone = f"+7999000{RNG.randint(0, 9999):04d}"
        if phone not in used:
            used.add(phone)
            return phone


async def clear_demo_data() -> None:
    """Удалить ранее вставленные демо-записи по диапазону tg_id (идемпотентность)."""
    async with session_scope() as session:
        await session.execute(
            delete(ScheduledMessage).where(
                ScheduledMessage.tg_id.between(DEMO_TG_ID_START, DEMO_TG_ID_END)
            )
        )
        await session.execute(
            delete(Event).where(Event.tg_id.between(DEMO_TG_ID_START, DEMO_TG_ID_END))
        )
        await session.execute(
            delete(User).where(User.tg_id.between(DEMO_TG_ID_START, DEMO_TG_ID_END))
        )


def build_users() -> list[User]:
    """Сгенерировать 50 демо-пользователей с разбросом по датам за последние 7 дней."""
    now = datetime.now(timezone.utc)
    used_phones: set[str] = set()
    users: list[User] = []

    for i in range(DEMO_USER_COUNT):
        tg_id = DEMO_TG_ID_START + i
        is_male = RNG.random() < 0.5
        first_name = RNG.choice(MALE_FIRST_NAMES if is_male else FEMALE_FIRST_NAMES)
        last_name = RNG.choice(MALE_LAST_NAMES if is_male else FEMALE_LAST_NAMES)

        username = None
        if RNG.random() < 0.8:
            translit_first = transliterate(first_name)
            translit_last = transliterate(last_name)
            username = f"{translit_first}_{translit_last}{RNG.randint(1, 999)}"

        # Дата старта — случайный момент за последние 7 дней, aware UTC.
        # Сначала выбираем сутки, потом момент внутри них: при равномерном разбросе
        # по всему интервалу «сегодня» — это неполные сутки, и на графике легко
        # получить нулевую точку за текущий день. Дашборд из-за этого выглядит мёртвым.
        day_offset = RNG.randint(0, 6)  # 0 — сегодня
        if day_offset == 0:
            day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            # Оставляем запас, чтобы phone_at (до 300 сек позже) не уехал в будущее.
            span = max(int((now - day_start).total_seconds()) - 400, 60)
            started_at = day_start + timedelta(seconds=RNG.randint(0, span))
        else:
            day_start = (now - timedelta(days=day_offset)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            started_at = day_start + timedelta(seconds=RNG.randint(0, 86_399))

        has_phone = RNG.random() < 0.75  # ~75% оставили телефон
        phone: str | None = None
        phone_source: str | None = None
        phone_at: datetime | None = None
        phone_attempts = 0

        if has_phone:
            phone = make_phone(used_phones)
            phone_source = "contact" if RNG.random() < 0.7 else "manual"  # ~70/30
            # phone_at позже started_at на 5..300 секунд — для avg_seconds_to_phone.
            phone_at = started_at + timedelta(seconds=RNG.randint(5, 300))
        elif RNG.random() < 0.6:
            # Часть не оставивших телефон — до этого ошибались при вводе.
            phone_attempts = RNG.randint(1, 4)

        users.append(
            User(
                tg_id=tg_id,
                username=username,
                first_name=first_name,
                last_name=last_name,
                language_code="ru",
                phone=phone,
                phone_source=phone_source,
                phone_attempts=phone_attempts,
                started_at=started_at,
                phone_at=phone_at,
            )
        )

    return users


def build_events(users: list[User]) -> list[Event]:
    """События start / phone_shared / phone_invalid для каждого пользователя."""
    events: list[Event] = []

    for user in users:
        events.append(
            Event(tg_id=user.tg_id, type="start", payload=None, created_at=user.started_at)
        )

        if user.phone is not None:
            payload = json.dumps({"source": user.phone_source})
            events.append(
                Event(
                    tg_id=user.tg_id,
                    type="phone_shared",
                    payload=payload,
                    created_at=user.phone_at,
                )
            )
        elif user.phone_attempts > 0:
            # Причину храним обезличенно — присланный текст в БД не пишем.
            payload = json.dumps({"reason": "not_parsed"})
            for attempt in range(user.phone_attempts):
                created_at = user.started_at + timedelta(seconds=(attempt + 1) * 15)
                events.append(
                    Event(
                        tg_id=user.tg_id,
                        type="phone_invalid",
                        payload=payload,
                        created_at=created_at,
                    )
                )

    return events


def build_scheduled_messages(users: list[User]) -> list[ScheduledMessage]:
    """Расписание сообщений воронки для пользователей, оставивших телефон.

    Итерируется по messages из config/funnel.yaml — без хардкода конкретных id.
    """
    messages: list[MessageConfig] = get_config().messages
    phone_users = [user for user in users if user.phone is not None]
    steps = len(messages)

    # Статусы раздаём не случайно по всем парам, а по шагам внутри пользователя.
    # Иначе получается воронка, где второе сообщение отправлено чаще первого,
    # и конверсия шага выходит больше 100% — на дашборде это выглядит как баг.
    # Модель простая: у пользователя ломается ровно один шаг, всё после него
    # остаётся в pending.
    pool = list(phone_users)
    RNG.shuffle(pool)
    broken: dict[int, tuple[int, str]] = {}
    for status, count in (("blocked", 1), ("failed", 2), ("pending", 3)):
        for _ in range(count):
            if not pool:
                break
            broken[pool.pop().tg_id] = (RNG.randrange(steps), status)

    scheduled: list[ScheduledMessage] = []
    for user in phone_users:
        assert user.phone_at is not None
        stop_at, stop_status = broken.get(user.tg_id, (steps, "sent"))
        for step, msg in enumerate(messages):
            scheduled_at = user.phone_at + timedelta(seconds=msg.delay_seconds)
            if step < stop_at:
                status = "sent"
                sent_at: datetime | None = scheduled_at + timedelta(seconds=RNG.randint(1, 5))
                error: str | None = None
            elif step == stop_at:
                status, sent_at = stop_status, None
                error = RNG.choice(FAILED_ERRORS) if status == "failed" else None
            else:
                status, sent_at, error = "pending", None, None

            scheduled.append(
                ScheduledMessage(
                    tg_id=user.tg_id,
                    message_id=msg.id,
                    scheduled_at=scheduled_at,
                    sent_at=sent_at,
                    status=status,
                    error=error,
                )
            )

    return scheduled


def build_message_events(scheduled: list[ScheduledMessage]) -> list[Event]:
    """События message_sent / message_failed по факту отправки.

    Ровно то же, что делает bot/scheduler.py: статус в scheduled_messages и событие
    в events пишутся парой. Без этих событий шаги воронки на дашборде считались бы
    по пустому множеству и показывали ноль при непустой таблице рассылок.
    """
    events: list[Event] = []
    for row in scheduled:
        if row.status == "sent":
            events.append(
                Event(
                    tg_id=row.tg_id,
                    type="message_sent",
                    payload=json.dumps({"message_id": row.message_id}),
                    created_at=row.sent_at,
                )
            )
        elif row.status == "failed":
            events.append(
                Event(
                    tg_id=row.tg_id,
                    type="message_failed",
                    payload=json.dumps({"message_id": row.message_id, "error": row.error}),
                    created_at=row.scheduled_at,
                )
            )
    return events


async def seed() -> None:
    """Основной сценарий: очистить старые демо-данные и вставить новые."""
    await init_models()
    await clear_demo_data()

    users = build_users()
    events = build_events(users)
    scheduled = build_scheduled_messages(users)
    events.extend(build_message_events(scheduled))

    async with session_scope() as session:
        session.add_all(users)
        session.add_all(events)
        session.add_all(scheduled)

    phone_count = sum(1 for user in users if user.phone is not None)
    print("Демо-данные созданы:")
    print(f"  пользователей:      {len(users)}")
    print(f"  с телефоном:        {phone_count}")
    print(f"  событий:            {len(events)}")
    print(f"  scheduled_messages: {len(scheduled)}")


if __name__ == "__main__":
    asyncio.run(seed())

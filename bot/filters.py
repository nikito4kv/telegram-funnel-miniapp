"""Фильтры хендлеров. Состояние берётся из БД (data["user"]), а не из FSM."""

from aiogram.filters import Filter
from aiogram.types import Message

from core.models import User
from core.settings import get_settings


class PhoneMissing(Filter):
    """Пропускает апдейт, только если телефон ещё не сохранён.

    Аргумент user aiogram подставляет из data, куда его кладёт UserMiddleware.
    """

    async def __call__(self, message: Message, user: User | None = None) -> bool:
        """True, если пользователя ещё нет в базе или у него пустой phone."""
        return user is None or user.phone is None


class NotCommand(Filter):
    """Отсекает команды на шаге ввода телефона.

    Роутер phone подключён раньше dashboard и reset, поэтому без этого фильтра
    /dashboard от пользователя без телефона был бы разобран как неудачная попытка
    ввести номер и засчитан в phone_attempts.
    """

    async def __call__(self, message: Message) -> bool:
        """True для любого сообщения, которое не начинается с команды."""
        return not (message.text or "").startswith("/")


class IsAdmin(Filter):
    """Пропускает апдейт только от админов из ADMIN_IDS."""

    async def __call__(self, message: Message) -> bool:
        """True, если отправитель есть в белом списке настроек."""
        if message.from_user is None:
            return False
        return message.from_user.id in get_settings().ADMIN_IDS

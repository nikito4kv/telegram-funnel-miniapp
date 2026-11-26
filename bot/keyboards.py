"""Клавиатуры бота. Все подписи кнопок приходят из config/funnel.yaml."""

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)

from core.config_loader import MessageConfig
from core.runtime_state import read_webapp_url


def phone_request_kb(button_text: str) -> ReplyKeyboardMarkup:
    """Reply-клавиатура с единственной кнопкой запроса контакта.

    one_time_keyboard=False: клавиатура остаётся видимой всё время ввода,
    в том числе после неудачной попытки. Убираем её только после сохранения номера.
    """
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=button_text, request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def build_message_keyboard(msg: MessageConfig) -> InlineKeyboardMarkup | None:
    """Собрать inline-клавиатуру отложенного сообщения по описанию из YAML.

    URL мини-аппа читается в момент отправки: туннель мог подняться уже после
    старта процесса. Если URL всё ещё нет — кнопку webapp пропускаем, а не падаем.
    """
    rows: list[list[InlineKeyboardButton]] = []
    for button in msg.buttons:
        if button.type == "url" and button.url:
            rows.append([InlineKeyboardButton(text=button.text, url=button.url)])
        elif button.type == "webapp":
            url = read_webapp_url()
            if url is None:
                continue
            rows.append([InlineKeyboardButton(text=button.text, web_app=WebAppInfo(url=url))])
    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=rows)


def dashboard_kb(text: str, url: str) -> InlineKeyboardMarkup:
    """Inline-клавиатура с одной кнопкой открытия мини-аппа дашборда."""
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=text, web_app=WebAppInfo(url=url))]]
    )

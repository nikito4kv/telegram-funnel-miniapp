"""Чтение и валидация config/funnel.yaml через Pydantic.

Опечатка в ключе или неверное значение (например, отрицательный delay_seconds)
должны ронять приложение на старте с понятной ошибкой — поэтому у всех моделей
extra="forbid".
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, field_validator, model_validator


class ButtonConfig(BaseModel):
    """Кнопка под отложенным сообщением."""

    model_config = ConfigDict(extra="forbid")

    text: str
    type: Literal["webapp", "url", "none"]
    url: str | None = None

    @model_validator(mode="after")
    def check_url_required(self) -> "ButtonConfig":
        """При type == "url" поле url обязательно."""
        if self.type == "url" and not self.url:
            raise ValueError("url обязателен, когда type == 'url'")
        return self


class MessageConfig(BaseModel):
    """Одно отложенное сообщение воронки."""

    model_config = ConfigDict(extra="forbid")

    id: str
    delay_seconds: int
    text: str
    buttons: list[ButtonConfig] = []

    @field_validator("delay_seconds")
    @classmethod
    def check_delay_positive(cls, value: int) -> int:
        """delay_seconds должен быть положительным."""
        if value <= 0:
            raise ValueError("delay_seconds должен быть > 0")
        return value


class TooManyAttemptsConfig(BaseModel):
    """Текст и порог для случая, когда номер вводят неправильно много раз подряд."""

    model_config = ConfigDict(extra="forbid")

    threshold: int
    text: str

    @field_validator("threshold")
    @classmethod
    def check_threshold(cls, value: int) -> int:
        """threshold должен быть >= 1."""
        if value < 1:
            raise ValueError("threshold должен быть >= 1")
        return value


class PhoneInputConfig(BaseModel):
    """Тексты и настройки шага ручного ввода телефона."""

    model_config = ConfigDict(extra="forbid")

    default_region: str = "RU"
    display_format: Literal["E164", "INTERNATIONAL", "NATIONAL"] = "INTERNATIONAL"
    invalid: str
    not_a_real_number: str
    foreign_contact: str
    too_many_attempts: TooManyAttemptsConfig
    not_text: str


class WelcomeConfig(BaseModel):
    """Текст приветствия на /start."""

    model_config = ConfigDict(extra="forbid")

    text: str
    button_phone: str


class PhoneReceivedConfig(BaseModel):
    """Текст подтверждения после получения телефона."""

    model_config = ConfigDict(extra="forbid")

    text: str
    remove_keyboard: bool = True


class MiscConfig(BaseModel):
    """Прочие тексты вне основного сценария."""

    model_config = ConfigDict(extra="forbid")

    fallback: str
    reset_done: str


class WebappConfig(BaseModel):
    """Тексты, связанные с мини-аппом дашборда."""

    model_config = ConfigDict(extra="forbid")

    menu_button_text: str
    inline_button_text: str
    no_tunnel_text: str


class ProductConfig(BaseModel):
    """Описание продукта (курса) для текстов воронки."""

    model_config = ConfigDict(extra="forbid")

    title: str
    start_date: str
    duration: str
    speaker: str
    site: str


class MetaConfig(BaseModel):
    """Метаданные воронки."""

    model_config = ConfigDict(extra="forbid")

    funnel_name: str
    parse_mode: str = "HTML"
    product: ProductConfig


class FunnelConfig(BaseModel):
    """Корневая модель конфига воронки."""

    model_config = ConfigDict(extra="forbid")

    meta: MetaConfig
    welcome: WelcomeConfig
    phone_input: PhoneInputConfig
    phone_received: PhoneReceivedConfig
    messages: list[MessageConfig]
    misc: MiscConfig
    webapp: WebappConfig

    @field_validator("messages")
    @classmethod
    def check_messages(cls, value: list[MessageConfig]) -> list[MessageConfig]:
        """messages: список не пуст, id сообщений уникальны."""
        if not value:
            raise ValueError("messages: список не должен быть пустым")
        ids = [msg.id for msg in value]
        if len(ids) != len(set(ids)):
            raise ValueError("messages: значения id должны быть уникальны")
        return value


CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "funnel.yaml"


def load_config(path: Path | str | None = None) -> FunnelConfig:
    """Прочитать и провалидировать YAML-конфиг воронки. Без кэша — используется в тестах."""
    real_path = Path(path) if path is not None else CONFIG_PATH
    with open(real_path, encoding="utf-8") as file:
        raw = yaml.safe_load(file)
    return FunnelConfig.model_validate(raw)


@lru_cache
def get_config() -> FunnelConfig:
    """Кэшированный конфиг воронки — источник истины для бота и API в рантайме."""
    return load_config()

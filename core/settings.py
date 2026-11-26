"""Настройки приложения из переменных окружения (.env)."""

from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Секреты и параметры окружения. Читаются один раз через get_settings()."""

    BOT_TOKEN: str
    ADMIN_IDS: list[int]
    DB_PATH: str = "funnel.db"
    API_HOST: str = "127.0.0.1"
    API_PORT: int = 8000
    TUNNEL_PROVIDER: str = "cloudflared"
    ALLOW_INSECURE_WEBAPP: bool = False
    LOG_LEVEL: str = "INFO"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @field_validator("ADMIN_IDS", mode="before")
    @classmethod
    def parse_admin_ids(cls, value: object) -> object:
        """Строку "1,2,3" из .env превращаем в список int.

        Для полей составного типа pydantic-settings сначала пробует разобрать
        значение переменной окружения как JSON. Поэтому ADMIN_IDS=111111111
        доезжает сюда уже как int, а ADMIN_IDS=1,2,3 — как строка: обрабатываем
        оба случая, иначе один админ в .env роняет запуск.
        """
        if isinstance(value, str):
            return [int(part.strip()) for part in value.split(",") if part.strip()]
        if isinstance(value, int):
            return [value]
        return value


@lru_cache
def get_settings() -> Settings:
    """Синглтон настроек. Объект Settings не создаётся на уровне модуля,
    иначе импорт падает в тестах без .env."""
    return Settings()

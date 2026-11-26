"""Общие фикстуры для всех тестов проекта.

Главное здесь — окружение. `core/settings.py` требует BOT_TOKEN и ADMIN_IDS,
поэтому переменные проставляются на уровне модуля: pytest импортирует conftest
раньше тестовых модулей, значит любой `import core.settings` увидит уже готовое
окружение и не подхватит реальный `.env` разработчика.
"""

import os
import sys
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

ADMIN_ID = 111111111

# Переменные окружения имеют приоритет над .env в pydantic-settings,
# поэтому реальный .env разработчика на тесты не влияет.
_TEST_ENV = {
    "BOT_TOKEN": "123456:AA-test-token",
    "ADMIN_IDS": str(ADMIN_ID),
    "ALLOW_INSECURE_WEBAPP": "false",
    "API_HOST": "127.0.0.1",
    "API_PORT": "8000",
    "TUNNEL_PROVIDER": "cloudflared",
    "LOG_LEVEL": "INFO",
}
_FALLBACK_DB = str(Path(tempfile.gettempdir()) / "funnel_tests.db")


def _apply_test_env(db_path: str | None = None) -> None:
    """Проставить тестовое окружение (и, при необходимости, путь к БД)."""
    os.environ.update(_TEST_ENV)
    os.environ["DB_PATH"] = db_path or _FALLBACK_DB


_apply_test_env()

# Импорт core только после подготовки окружения.
from core.db import get_sessionmaker, init_models, reset_engine  # noqa: E402
from core.settings import get_settings  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def test_env() -> Iterator[None]:
    """Единое окружение на всю сессию тестов."""
    _apply_test_env()
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
async def db_session(tmp_path: Path) -> AsyncIterator[AsyncSession]:
    """Чистая временная БД и открытая сессия на каждый тест."""
    _apply_test_env(str(tmp_path / "test.db"))
    get_settings.cache_clear()
    reset_engine()
    await init_models()

    session = get_sessionmaker()()
    try:
        yield session
    finally:
        await session.close()
        reset_engine()
        get_settings.cache_clear()


@pytest.fixture
def admin_id() -> int:
    """Telegram id администратора из тестового окружения."""
    return ADMIN_ID

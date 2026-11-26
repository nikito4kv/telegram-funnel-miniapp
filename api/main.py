"""FastAPI-приложение: API дашборда, /healthz, автодоки и статика мини-аппа.

Запуск: `uvicorn api.main:app --host 127.0.0.1 --port 8000`.
Фронт и API живут на одном origin, поэтому CORS-мидлварь не нужна.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from api.routes_stats import router as stats_router
from api.tg_auth import require_local_host
from core.db import init_models
from core.runtime_state import read_webapp_url

# Путь к статике считаем от корня проекта, а не от текущей рабочей директории:
# uvicorn могут запустить из любой папки, а index.html должен найтись всегда.
WEBAPP_DIR = Path(__file__).resolve().parent.parent / "webapp"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Старт приложения: создаём таблицы, если их ещё нет."""
    await init_models()
    yield


# docs_url / redoc_url / openapi_url = None — штатные автодоки выключены.
# Автодоки нужно прятать при внешнем Host (через туннель), но эти параметры фиксируются
# в конструкторе и per-request не меняются. Поэтому свои маршруты /docs и /openapi.json
# объявлены ниже — под гардом require_local_host.
app = FastAPI(
    title="Funnel dashboard API",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

app.include_router(stats_router)


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    """Открытый эндпоинт: только статус и адрес туннеля.

    Осознанное решение: персональных данных здесь нет,
    а `webapp_url` и так известен тому, кто стучится по этому адресу.
    """
    return {"status": "ok", "webapp_url": read_webapp_url()}


@app.get("/openapi.json", include_in_schema=False, dependencies=[Depends(require_local_host)])
async def openapi_schema() -> dict[str, Any]:
    """Схема OpenAPI. Наружу (через туннель) не отдаётся: гард вернёт 404."""
    return app.openapi()


@app.get("/docs", include_in_schema=False, dependencies=[Depends(require_local_host)])
async def swagger_ui() -> HTMLResponse:
    """Swagger UI. Доступен только с локального Host — карта эндпоинтов наружу не нужна."""
    return get_swagger_ui_html(openapi_url="/openapi.json", title=f"{app.title} — docs")


# ВНИМАНИЕ: это последняя строка модуля, и так должно остаться.
# mount("/") — catch-all: Starlette идёт по списку маршрутов сверху вниз и берёт первый
# подошедший. Всё, что зарегистрировано ПОСЛЕ этой строки, до своего обработчика уже
# не доедет — /api/*, /healthz и /docs начали бы отдавать 404 от StaticFiles.
# html=True отдаёт index.html на запрос корня.
app.mount("/", StaticFiles(directory=WEBAPP_DIR, html=True), name="webapp")

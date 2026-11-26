"""Чтение и атомарная запись состояния HTTPS-туннеля (runtime.json).

Файл runtime.json — точка обмена между scripts/tunnel.py и ботом/API:
туннель пишет туда актуальный публичный URL, остальные части проекта его читают.
"""

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

RUNTIME_PATH = Path(__file__).resolve().parent.parent / "runtime.json"


def read_webapp_url() -> str | None:
    """Вернуть URL мини-аппа из runtime.json.

    None возвращается при любой проблеме (файла нет, JSON битый, нет ключа
    или значение не начинается с "https://") — падать здесь нельзя, бот
    должен продолжать работать даже без поднятого туннеля.
    """
    try:
        raw = RUNTIME_PATH.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    url = data.get("webapp_url")
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    return url


def write_webapp_url(url: str) -> None:
    """Атомарно записать текущий URL туннеля в runtime.json.

    Пишем во временный файл рядом с runtime.json и заменяем его через
    os.replace — иначе бот может успеть прочитать наполовину записанный JSON.
    """
    payload = {
        "webapp_url": url,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    fd, tmp_name = tempfile.mkstemp(
        dir=RUNTIME_PATH.parent, prefix=f"{RUNTIME_PATH.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            json.dump(payload, tmp_file, ensure_ascii=False, indent=2)
        os.replace(tmp_name, RUNTIME_PATH)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def clear_runtime_state() -> None:
    """Удалить runtime.json, если он существует."""
    RUNTIME_PATH.unlink(missing_ok=True)

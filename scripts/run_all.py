"""Поднимает весь проект одной командой: API, туннель, бот (в этом порядке).

Порядок запуска:
  1. uvicorn api.main:app        — API на API_HOST:API_PORT
  2. ждём готовности /healthz    — поллинг, таймаут 30 сек
  3. scripts/tunnel.py           — поднимает HTTPS-туннель, пишет runtime.json
  4. ждём webapp_url в runtime.json — таймаут 60 сек; если не дождались,
     печатаем предупреждение и всё равно запускаем бота
  5. python -m bot                — бот читает runtime.json

Запуск: python scripts/run_all.py
Остановка: Ctrl+C — процессы гасятся в обратном порядке (бот -> туннель -> api).
"""

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.runtime_state import read_webapp_url  # noqa: E402
from core.settings import get_settings  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# На Windows дочерние процессы нужно запускать в отдельной группе процессов,
# иначе им нельзя будет корректно послать CTRL_BREAK_EVENT по отдельности,
# и cloudflared переживёт Ctrl+C, продолжая держать порт.
_CREATIONFLAGS = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0


def stream_output(proc: subprocess.Popen[str], prefix: str) -> None:
    """Читает вывод дочернего процесса построчно и печатает с меткой [prefix]."""
    assert proc.stdout is not None
    for line in proc.stdout:
        print(f"[{prefix}] {line.rstrip()}", flush=True)


def start_process(args: list[str], prefix: str) -> subprocess.Popen[str]:
    """Запустить дочерний процесс, читать его вывод в отдельном потоке."""
    proc = subprocess.Popen(
        args,
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        creationflags=_CREATIONFLAGS,
    )
    threading.Thread(target=stream_output, args=(proc, prefix), daemon=True).start()
    return proc


def stop_process(proc: subprocess.Popen[str], prefix: str) -> None:
    """Корректно остановить процесс: CTRL_BREAK на Windows, иначе terminate."""
    if proc.poll() is not None:
        return
    print(f"[run_all] останавливаю {prefix}...")
    if sys.platform == "win32":
        os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def wait_for_healthz(host: str, port: int, timeout: float = 30.0) -> None:
    """Опрашивать /healthz до готовности API. Бросает TimeoutError по истечении."""
    url = f"http://{host}:{port}/healthz"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urlopen(url, timeout=2) as response:
                if response.status == 200:
                    print(f"[run_all] API готов: {url}")
                    return
        except (URLError, OSError):
            pass
        time.sleep(1)
    raise TimeoutError(f"API не ответил на {url} за {timeout:.0f} сек")


def wait_for_webapp_url(timeout: float = 60.0) -> str | None:
    """Дождаться появления webapp_url в runtime.json. None, если не дождались."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        url = read_webapp_url()
        if url is not None:
            return url
        time.sleep(1)
    return None


def print_banner(url: str) -> None:
    """Напечатать публичный URL крупно — удобно для скринкаста."""
    line = "=" * (len(url) + 8)
    print(line)
    print(f"    {url}")
    print(line)


def main() -> None:
    """Поднять api -> tunnel -> bot по порядку, корректно погасить по Ctrl+C."""
    settings = get_settings()
    started: list[tuple[subprocess.Popen[str], str]] = []

    try:
        print("[run_all] запускаю API...")
        api_proc = start_process(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "api.main:app",
                "--host",
                settings.API_HOST,
                "--port",
                str(settings.API_PORT),
            ],
            "api",
        )
        started.append((api_proc, "api"))

        wait_for_healthz(settings.API_HOST, settings.API_PORT, timeout=30.0)

        print("[run_all] запускаю туннель...")
        tunnel_proc = start_process(
            [sys.executable, str(PROJECT_ROOT / "scripts" / "tunnel.py")], "tunnel"
        )
        started.append((tunnel_proc, "tunnel"))

        webapp_url = wait_for_webapp_url(timeout=60.0)
        if webapp_url is None:
            print(
                "[run_all] ВНИМАНИЕ: не дождались webapp_url за 60 сек, "
                "Mini App будет недоступен. Бот всё равно запускается."
            )
        else:
            print(f"[run_all] туннель поднят: {webapp_url}")

        print("[run_all] запускаю бота...")
        bot_proc = start_process([sys.executable, "-m", "bot"], "bot")
        started.append((bot_proc, "bot"))

        if webapp_url is not None:
            print_banner(webapp_url)

        # Держим главный процесс живым, пока жив бот, либо до Ctrl+C.
        while bot_proc.poll() is None:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[run_all] получен Ctrl+C, останавливаю процессы...")
    except TimeoutError as exc:
        print(f"[run_all] ошибка запуска: {exc}")
    finally:
        for proc, prefix in reversed(started):
            stop_process(proc, prefix)


if __name__ == "__main__":
    main()

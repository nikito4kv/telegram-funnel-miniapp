"""Запуск HTTPS-туннеля (cloudflared/ngrok), перехват публичного URL.

Запускается как `python scripts/tunnel.py` из корня проекта. Поднимает
процесс туннеля, ловит в его выводе публичный HTTPS-адрес, пишет его
в runtime.json и держит туннель живым, пока его не остановят (Ctrl+C).
"""

import os
import re
import signal
import subprocess
import sys
from pathlib import Path

# Корень проекта нужен в sys.path, чтобы работал импорт "from core...".
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.runtime_state import clear_runtime_state, write_webapp_url  # noqa: E402
from core.settings import get_settings  # noqa: E402

# Регулярки для поиска публичного URL в потоке вывода туннеля.
_URL_PATTERNS = [
    re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com"),
    re.compile(r"https://[a-zA-Z0-9-]+\.ngrok[-a-z.]*\.(?:io|app|dev)"),
]


def _build_command(provider: str, host: str, port: int) -> list[str]:
    """Собрать команду запуска туннеля по значению TUNNEL_PROVIDER."""
    if provider == "cloudflared":
        return ["cloudflared", "tunnel", "--url", f"http://{host}:{port}"]
    if provider == "ngrok":
        return ["ngrok", "http", str(port), "--log", "stdout"]
    print(
        f"Неизвестный TUNNEL_PROVIDER={provider!r}. Поддерживаются: cloudflared, ngrok.",
        flush=True,
    )
    sys.exit(2)


def _find_url(line: str) -> str | None:
    """Найти в строке вывода первый подходящий публичный URL, иначе None."""
    for pattern in _URL_PATTERNS:
        match = pattern.search(line)
        if match:
            return match.group(0)
    return None


def _print_url_banner(url: str) -> None:
    """Напечатать URL крупно в рамке — чтобы было видно на видеозаписи."""
    border = "=" * (len(url) + 4)
    print(border, flush=True)
    print(f"  {url}", flush=True)
    print(border, flush=True)


def _spawn(cmd: list[str], creationflags: int) -> subprocess.Popen[str]:
    """Запустить процесс туннеля.

    Если бинарник не найден в PATH — понятное сообщение и выход с кодом 2.
    """
    try:
        return subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )
    except FileNotFoundError:
        print(f"{cmd[0]} не найден в PATH, см. README.", flush=True)
        sys.exit(2)


def _terminate(proc: subprocess.Popen[str]) -> None:
    """Корректно остановить дочерний процесс туннеля на любой ОС.

    На Windows процесс запущен в своей группе (CREATE_NEW_PROCESS_GROUP),
    поэтому сначала мягко посылаем CTRL_BREAK_EVENT, затем terminate/kill.
    На остальных ОС — обычные terminate/kill.
    """
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def main() -> None:
    """Точка входа: поднять туннель, поймать URL, стримить вывод, погасить процесс."""
    settings = get_settings()
    cmd = _build_command(settings.TUNNEL_PROVIDER, settings.API_HOST, settings.API_PORT)
    # На Windows своя группа процессов нужна, чтобы потом послать CTRL_BREAK_EVENT.
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0

    print(f"Запускаю туннель: {' '.join(cmd)}", flush=True)
    proc: subprocess.Popen[str] | None = None
    try:
        proc = _spawn(cmd, creationflags)
        url_found = False
        assert proc.stdout is not None
        for line in proc.stdout:
            print(line, end="", flush=True)
            if not url_found:
                url = _find_url(line)
                if url is not None:
                    write_webapp_url(url)
                    _print_url_banner(url)
                    url_found = True
        proc.wait()
    except KeyboardInterrupt:
        print("Останавливаю туннель (Ctrl+C)...", flush=True)
        if proc is not None:
            _terminate(proc)
    finally:
        # Без этого бот после падения туннеля подставлял бы мёртвый URL.
        clear_runtime_state()


if __name__ == "__main__":
    main()

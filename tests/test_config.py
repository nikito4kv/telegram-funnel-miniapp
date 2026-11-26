"""Тесты загрузки и валидации config/funnel.yaml."""

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from core.config_loader import CONFIG_PATH, load_config


def _valid_config_dict() -> dict[str, Any]:
    """Минимальный валидный конфиг воронки — база для тестов на поломку."""
    return {
        "meta": {
            "funnel_name": "test-funnel",
            "parse_mode": "HTML",
            "product": {
                "title": "Тестовый курс",
                "start_date": "1 января",
                "duration": "1 неделя",
                "speaker": "Тест Тестов",
                "site": "https://example.test/",
            },
        },
        "welcome": {
            "text": "Привет, {first_name}!",
            "button_phone": "Отправить телефон",
        },
        "phone_input": {
            "default_region": "RU",
            "display_format": "INTERNATIONAL",
            "invalid": "Не удалось распознать номер.",
            "not_a_real_number": "Такого номера не существует.",
            "foreign_contact": "Это контакт другого человека.",
            "too_many_attempts": {"threshold": 3, "text": "Нажмите кнопку."},
            "not_text": "Нужен номер телефона.",
        },
        "phone_received": {
            "text": "Спасибо, {first_name}! Номер {phone} записан.",
            "remove_keyboard": True,
        },
        "messages": [
            {"id": "msg_1", "delay_seconds": 10, "text": "Сообщение 1", "buttons": []},
            {"id": "msg_2", "delay_seconds": 60, "text": "Сообщение 2", "buttons": []},
        ],
        "misc": {
            "fallback": "Ваша заявка принята.",
            "reset_done": "Профиль сброшен.",
        },
        "webapp": {
            "menu_button_text": "Дашборд",
            "inline_button_text": "Статистика воронки",
            "no_tunnel_text": "Дашборд доступен на localhost.",
        },
    }


def _write_yaml(tmp_path: Path, data: dict[str, Any]) -> Path:
    """Записать словарь как YAML во временный файл и вернуть путь к нему."""
    path = tmp_path / "funnel.yaml"
    with open(path, "w", encoding="utf-8") as file:
        yaml.safe_dump(data, file, allow_unicode=True)
    return path


def test_real_config_loads() -> None:
    """Реальный config/funnel.yaml грузится и валидируется без ошибок."""
    cfg = load_config(CONFIG_PATH)

    assert len(cfg.messages) > 0
    assert cfg.messages[0].delay_seconds == 10
    assert cfg.messages[1].delay_seconds == 60
    assert "{first_name}" in cfg.welcome.text


def test_user_texts_do_not_mention_admin_commands() -> None:
    """В текстах для обычного пользователя нет админских команд.

    /dashboard и /reset проходят только для ADMIN_IDS. Упомянуть их в воронке —
    значит позвать человека туда, где его встретит «Доступ запрещён».
    """
    cfg = load_config(CONFIG_PATH)

    user_texts = [cfg.welcome.text, cfg.phone_received.text, cfg.misc.fallback]
    user_texts += [msg.text for msg in cfg.messages]
    for text in user_texts:
        assert "/dashboard" not in text
        assert "/reset" not in text


def test_invalid_delay_seconds_raises(tmp_path: Path) -> None:
    """delay_seconds: -5 должен ронять ValidationError."""
    data = _valid_config_dict()
    data["messages"][0]["delay_seconds"] = -5
    path = _write_yaml(tmp_path, data)

    with pytest.raises(ValidationError):
        load_config(path)


def test_duplicate_message_id_raises(tmp_path: Path) -> None:
    """Повтор message.id должен ронять ValidationError."""
    data = _valid_config_dict()
    data["messages"][1]["id"] = data["messages"][0]["id"]
    path = _write_yaml(tmp_path, data)

    with pytest.raises(ValidationError):
        load_config(path)


def test_button_url_without_url_raises(tmp_path: Path) -> None:
    """Кнопка type == "url" без поля url должна ронять ValidationError."""
    data = _valid_config_dict()
    data["messages"][0]["buttons"] = [{"text": "Подробнее", "type": "url"}]
    path = _write_yaml(tmp_path, data)

    with pytest.raises(ValidationError):
        load_config(path)


def test_unknown_key_raises(tmp_path: Path) -> None:
    """Неизвестный ключ в YAML должен ронять ValidationError (extra="forbid")."""
    data = _valid_config_dict()
    data["misc"]["unknown_field"] = "опечатка в ключе"
    path = _write_yaml(tmp_path, data)

    with pytest.raises(ValidationError):
        load_config(path)

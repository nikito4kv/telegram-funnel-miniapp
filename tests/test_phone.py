"""Тесты разбора, нормализации и маскирования телефонных номеров."""

import re

import pytest

from core.phone import (
    format_for_display,
    looks_like_number,
    mask_phone,
    normalize_contact,
    parse_phone,
)

# Таблица форматов ввода: ввод пользователя -> ожидаемый результат.
PARSE_CASES = [
    ("+7 999 123-45-67", "+79991234567"),
    ("8 999 123 45 67", "+79991234567"),
    ("79991234567", "+79991234567"),
    ("9991234567", "+79991234567"),
    ("+380 67 123 45 67", "+380671234567"),
    ("+7 (999) 123-45-67", "+79991234567"),
    ("мой номер 89991234567", "+79991234567"),
    ("12345", None),
    ("+7 999 123-45-6", None),
    ("привет", None),
]


@pytest.mark.parametrize("raw, expected", PARSE_CASES)
def test_parse_phone_table(raw: str, expected: str | None) -> None:
    """Все 10 строк таблицы форматов разбираются как описано."""
    assert parse_phone(raw) == expected


def test_parse_phone_empty_string() -> None:
    """Пустая строка — не номер."""
    assert parse_phone("") is None


def test_parse_phone_single_plus() -> None:
    """Одинокий '+' без цифр — не номер."""
    assert parse_phone("+") is None


def test_parse_phone_long_garbage_does_not_hang() -> None:
    """Длинная строка из букв без цифр — не номер и разбирается быстро, без зависания."""
    garbage = "a" * 500
    assert parse_phone(garbage) is None


def test_parse_phone_already_e164_foreign() -> None:
    """Номер, уже поданный в E.164 для другой страны, не ломается region='RU'."""
    assert parse_phone("+380671234567") == "+380671234567"


def test_normalize_contact_adds_plus() -> None:
    """Номер от кнопки Telegram без '+' получает ведущий '+'."""
    assert normalize_contact("380671234567") == "+380671234567"


def test_normalize_contact_then_parse_is_ukrainian_not_russian() -> None:
    """После normalize_contact номер разбирается как украинский, а не российский."""
    normalized = normalize_contact("380671234567")
    assert parse_phone(normalized) == "+380671234567"


def test_normalize_contact_keeps_existing_plus() -> None:
    """Номер, уже начинающийся с '+', не меняется."""
    assert normalize_contact("+79991234567") == "+79991234567"


def test_looks_like_number_true_for_typo() -> None:
    """Номер с опечаткой (не хватает цифры) структурно похож на номер."""
    assert looks_like_number("+7 999 123-45-6") is True


def test_looks_like_number_typo_is_not_valid_e164() -> None:
    """При этом сам parse_phone для такого номера возвращает None (not_a_real_number)."""
    assert parse_phone("+7 999 123-45-6") is None


def test_looks_like_number_false_for_garbage() -> None:
    """Произвольный текст без цифр структурно не похож на номер."""
    assert looks_like_number("привет") is False


def test_mask_phone_russian_number() -> None:
    """Контрольный пример из ТЗ: маскирование российского номера."""
    assert mask_phone("+79991234567") == "+7 999 ***-**-67"


def test_mask_phone_ukrainian_number() -> None:
    """Маскирование не завязано на РФ: последние 2 цифры видны, есть звёздочки."""
    masked = mask_phone("+380671234567")
    assert masked.endswith("67")
    assert "*" in masked


def test_format_for_display_e164() -> None:
    """Формат E164 — тот же вид, что хранится в БД."""
    assert format_for_display("+79991234567", "E164") == "+79991234567"


def test_format_for_display_international() -> None:
    """Формат INTERNATIONAL — с кодом страны и разделителями через пробел/дефис."""
    assert format_for_display("+79991234567", "INTERNATIONAL") == "+7 999 123-45-67"


def test_format_for_display_national() -> None:
    """Формат NATIONAL — с национальным префиксом, без кода страны."""
    national = format_for_display("+79991234567", "NATIONAL")
    digits_only = re.sub(r"\D", "", national)
    assert digits_only == "89991234567"

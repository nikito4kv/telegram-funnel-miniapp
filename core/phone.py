"""Разбор, нормализация и маскирование телефонных номеров.

Вся логика построена на библиотеке ``phonenumbers`` (порт Google libphonenumber).
Собственная регулярка здесь была бы плохой идеей: она либо пропустит мусор,
либо отвергнет валидный номер другой страны.
"""

import re

import phonenumbers
from phonenumbers import PhoneNumberFormat, PhoneNumberMatcher

# Соответствие текстовых имён форматов (из YAML) конкретным форматам phonenumbers.
_DISPLAY_FORMATS: dict[str, int] = {
    "E164": PhoneNumberFormat.E164,
    "INTERNATIONAL": PhoneNumberFormat.INTERNATIONAL,
    "NATIONAL": PhoneNumberFormat.NATIONAL,
}


def parse_phone(raw: str, region: str = "RU") -> str | None:
    """Разобрать номер из произвольного текста в E.164 (+79991234567) или вернуть None.

    Сначала штатный PhoneNumberMatcher (Leniency.VALID) — он находит номер даже внутри
    произвольной фразы («мой номер 89991234567»), но пропускает структурно похожий,
    однако невалидный номер (например, с опечаткой в количестве цифр). Если матч не
    найден, идёт fallback на parse(): он разбирает текст структурно, и тогда
    is_valid_number() ниже отличает по-настоящему валидный номер от «похож на номер,
    но не тот» — это и есть граница между текстами invalid и not_a_real_number.
    """
    match = next(iter(PhoneNumberMatcher(raw, region)), None)
    if match is not None:
        num = match.number
    else:
        try:
            num = phonenumbers.parse(raw, region)
        except phonenumbers.NumberParseException:
            return None
    if not phonenumbers.is_valid_number(num):
        return None
    return phonenumbers.format_number(num, PhoneNumberFormat.E164)


def normalize_contact(raw: str) -> str:
    """Привести номер из контакта Telegram к виду с ведущим '+'.

    Telegram отдаёт contact.phone_number без служебных символов и часто без '+'
    (например «79991234567»). Без нормализации номер страны, отличной от
    default_region (например украинский «380...»), был бы разобран неверно.
    """
    stripped = raw.strip()
    if stripped.startswith("+"):
        return stripped
    return "+" + stripped


# Ниже этого числа цифр строка считается мусором, а не номером с опечаткой.
# parse() разбирает даже "12345" (минимальная длина NSN в libphonenumber — 2),
# поэтому одного успешного разбора мало: человеку, приславшему "12345", полезен
# полный список форматов (invalid), а не подсказка «проверьте опечатку».
_MIN_TYPO_DIGITS = 7


def looks_like_number(raw: str, region: str = "RU") -> bool:
    """True, если raw похож на номер с опечаткой, а не на произвольный мусор.

    Используется, чтобы выбрать текст not_a_real_number вместо invalid: если
    parse() отработал без исключения и цифр набралось достаточно, значит это
    опечатка в структурно похожем номере.
    """
    try:
        num = phonenumbers.parse(raw, region)
    except phonenumbers.NumberParseException:
        return False
    return len(str(num.national_number)) >= _MIN_TYPO_DIGITS


def format_for_display(e164: str, fmt: str = "INTERNATIONAL") -> str:
    """Отформатировать E.164-номер для показа пользователю (плейсхолдер {phone}).

    fmt: 'E164' | 'INTERNATIONAL' | 'NATIONAL'. Если разбор упал — вернуть e164
    как есть, чтобы бот не падал из-за неожиданного формата номера в БД.
    """
    try:
        num = phonenumbers.parse(e164, "RU")
    except phonenumbers.NumberParseException:
        return e164
    number_format = _DISPLAY_FORMATS.get(fmt, PhoneNumberFormat.INTERNATIONAL)
    return phonenumbers.format_number(num, number_format)


def mask_phone(e164: str) -> str:
    """Замаскировать номер для дашборда: '+79991234567' -> '+7 999 ***-**-67'.

    Общий алгоритм, не завязанный на РФ: берём INTERNATIONAL-формат и оставляем
    видимыми код страны, первую группу цифр национального номера и последние
    две цифры всего номера; все прочие цифры заменяются на '*'. Разделители
    формата (пробелы, дефисы, скобки) сохраняются как есть.
    Для пустой или неразбираемой строки возвращаем вход как есть, не падаем.
    """
    if not e164:
        return e164
    try:
        num = phonenumbers.parse(e164, "RU")
    except phonenumbers.NumberParseException:
        return e164
    formatted = phonenumbers.format_number(num, PhoneNumberFormat.INTERNATIONAL)
    runs = list(re.finditer(r"\d+", formatted))
    if len(runs) < 2:
        return formatted
    total_digits = sum(len(run.group()) for run in runs)
    # Видимый префикс = код страны (runs[0]) + первая группа нац. номера (runs[1]).
    visible_prefix = len(runs[0].group()) + len(runs[1].group())
    # Видимый суффикс — последние 2 цифры номера (не меньше границы префикса).
    visible_from = max(visible_prefix, total_digits - 2)
    chars = list(formatted)
    digit_index = 0
    for run in runs:
        for pos in range(run.start(), run.end()):
            if visible_prefix <= digit_index < visible_from:
                chars[pos] = "*"
            digit_index += 1
    return "".join(chars)

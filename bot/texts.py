"""Подстановка плейсхолдеров в тексты из config/funnel.yaml."""

from core.models import User


class _DefaultDict(dict[str, str]):
    """Словарь, отдающий пустую строку вместо KeyError на неизвестном ключе."""

    def __missing__(self, key: str) -> str:
        """Неизвестный плейсхолдер не должен ронять отправку сообщения."""
        return ""


def render(template: str, user: User | None = None, **extra: str) -> str:
    """Подставить {first_name} {last_name} {username} {phone} в шаблон из YAML.

    Значения None и неизвестные плейсхолдеры превращаются в пустую строку.
    Значения из extra важнее полей пользователя: так в {phone} попадает уже
    отформатированный для показа номер, а не сырой E.164 из базы.
    """
    values = _DefaultDict()
    if user is not None:
        values["first_name"] = user.first_name or ""
        values["last_name"] = user.last_name or ""
        values["username"] = user.username or ""
        values["phone"] = user.phone or ""
    for key, value in extra.items():
        values[key] = value or ""
    return template.format_map(values)

from __future__ import annotations

from .docker_ops import ValidationError

OS_LABELS = {
    "artix": "Artix",
    "fedora": "Fedora",
    "ubuntu": "Ubuntu",
    "debian": "Debian",
}
DEFAULT_OS = "fedora"


def validate_os(value: str) -> str:
    value = value.strip().lower()
    if not value:
        return DEFAULT_OS
    if value not in OS_LABELS:
        raise ValidationError(
            f"Unknown OS '{value[:32]}'. Pick one of: {', '.join(OS_LABELS)}."
        )
    return value

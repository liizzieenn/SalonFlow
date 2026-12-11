"""Helpers for salon-entered content that can have an English version."""

from __future__ import annotations

from typing import Any

from django.utils.translation import get_language


def english_active() -> bool:
    """True when the active request/override language is English."""
    return (get_language() or "").split("-")[0] == "en"


class Localized:
    """Read-only attribute returning ``<field>_en`` on English pages when it is set.

    Salons type their content (service names, address, ...) in Georgian; the
    optional ``*_en`` columns hold an English version. Anything left blank falls
    back to the Georgian value, so partially translated salons still render.

        class Service(models.Model):
            name = models.CharField(...)
            name_en = models.CharField(..., blank=True)
            display_name = Localized("name")
    """

    def __init__(self, field: str) -> None:
        self.field = field

    def __get__(self, obj: Any, objtype: type | None = None) -> Any:
        if obj is None:
            return self
        if english_active():
            value = getattr(obj, f"{self.field}_en", "")
            if value:
                return value
        return getattr(obj, self.field)

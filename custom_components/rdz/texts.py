"""Texts Home Assistant has no place for: lists in an attribute, reports, names.

They live under "common" in the translation files like everything else, so
translating the integration never means touching the code.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import async_get_translations

from .const import DOMAIN

_PREFIX = f"component.{DOMAIN}.common."


class Texts:
    """The texts in the language of Home Assistant, English where missing."""

    def __init__(self, translations: dict[str, str]) -> None:
        """Keep the translations of this integration."""
        self._translations = translations

    def __call__(self, key: str, **placeholders: object) -> str:
        """Return one text, filled in."""
        text = self._translations.get(_PREFIX + key, key)
        return text.format(**placeholders) if placeholders else text

    def number(self, value: float, decimals: int = 1) -> str:
        """Write a number the way it is read out loud."""
        return f"{value:.{decimals}f}".replace(".", self("decimal_separator"))


async def async_get_texts(hass: HomeAssistant) -> Texts:
    """Load the texts."""
    return Texts(
        await async_get_translations(hass, hass.config.language, "common", {DOMAIN})
    )

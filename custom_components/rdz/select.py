"""The season of the control unit."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import RdzConfigEntry, RdzCoordinator
from .entity import RdzEntity

PARALLEL_UPDATES = 0

WINTER = "winter"
SUMMER = "summer"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RdzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the season."""
    async_add_entities([RdzSeason(entry.runtime_data)])


class RdzSeason(RdzEntity, SelectEntity):
    """The season, always as the control unit has it."""

    _attr_translation_key = "season"
    _attr_options = [WINTER, SUMMER]

    def __init__(self, coordinator: RdzCoordinator) -> None:
        """Set up the season."""
        super().__init__(coordinator, "season")

    @property
    def current_option(self) -> str | None:
        """The season the control unit is in."""
        if (summer := self.snapshot.summer) is None:
            return None
        return SUMMER if summer else WINTER

    async def async_select_option(self, option: str) -> None:
        """Change season."""
        await self.coordinator.async_set_summer(option == SUMMER)

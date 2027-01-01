"""Send everything again without waiting for the next check."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import RdzConfigEntry, RdzCoordinator
from .entity import RdzEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RdzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the button."""
    async_add_entities([RdzRealign(entry.runtime_data)])


class RdzRealign(RdzEntity, ButtonEntity):
    """Bring the control unit back to the values of Home Assistant now."""

    _attr_translation_key = "realign"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: RdzCoordinator) -> None:
        """Set up the button."""
        super().__init__(coordinator, "realign")

    async def async_press(self) -> None:
        """Send everything."""
        await self.coordinator.async_realign()

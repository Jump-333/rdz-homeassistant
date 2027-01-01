"""Summer dehumidification of every zone."""

from __future__ import annotations

from typing import Any

from homeassistant.components.humidifier import (
    DOMAIN,
    HumidifierAction,
    HumidifierDeviceClass,
    HumidifierEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import registers as reg
from .const import FEATURE_DEHUMIDIFICATION, MAX_HUMIDITY, MIN_HUMIDITY
from .coordinator import RdzConfigEntry, RdzCoordinator
from .entity import RdzZoneEntity
from .model import Zone, ZoneState

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RdzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the dehumidifiers."""
    coordinator = entry.runtime_data
    for zone in coordinator.plant.zones:
        if FEATURE_DEHUMIDIFICATION in zone.features:
            async_add_entities(
                [RdzDehumidifier(coordinator, zone)],
                config_subentry_id=zone.subentry_id,
            )


class RdzDehumidifier(RdzZoneEntity, HumidifierEntity):
    """The dehumidification of a zone. The control unit only does it in summer."""

    _attr_translation_key = "dehumidification"
    _attr_device_class = HumidifierDeviceClass.DEHUMIDIFIER
    _attr_min_humidity = MIN_HUMIDITY
    _attr_max_humidity = MAX_HUMIDITY

    def __init__(self, coordinator: RdzCoordinator, zone: Zone) -> None:
        """Set up the dehumidifier."""
        super().__init__(coordinator, zone, DOMAIN, FEATURE_DEHUMIDIFICATION)

    @property
    def is_on(self) -> bool:
        """Whether the zone may be dehumidified."""
        return self.wanted.dehumidify

    @property
    def current_humidity(self) -> float | None:
        """The humidity of the zone."""
        return reg.decode_humidity(
            self.snapshot.registers.get(reg.HUMIDITY + self.zone.index)
        )

    @property
    def target_humidity(self) -> int | None:
        """The humidity wanted."""
        return self.wanted.humidity

    @property
    def action(self) -> HumidifierAction | None:
        """What the zone is doing."""
        if not self.is_on:
            return HumidifierAction.OFF
        calling = self.snapshot.bit(reg.HUMIDITY_CALL, self.zone.index)
        if calling is None or self.snapshot.summer is None:
            return None
        # In winter the same bit asks for humidification
        if calling and self.snapshot.summer:
            return HumidifierAction.DRYING
        return HumidifierAction.IDLE

    async def async_set_humidity(self, humidity: int) -> None:
        """Set the humidity wanted."""

        def change(state: ZoneState) -> None:
            state.humidity = int(humidity)

        await self.coordinator.async_change_zone(self.zone.index, change)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Follow the programs."""
        await self._async_set_on(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Never dehumidify this zone."""
        await self._async_set_on(False)

    async def _async_set_on(self, on: bool) -> None:
        def change(state: ZoneState) -> None:
            state.dehumidify = on

        await self.coordinator.async_change_zone(self.zone.index, change)

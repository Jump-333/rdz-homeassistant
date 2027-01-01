"""Base entities for the RDZ integration."""

from __future__ import annotations

from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import DOMAIN, MANUFACTURER
from .controller import Snapshot
from .coordinator import RdzCoordinator
from .model import Zone, ZoneState


class RdzEntity(CoordinatorEntity[RdzCoordinator]):
    """An entity of the control unit."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: RdzCoordinator, key: str) -> None:
        """Place the entity on the control unit."""
        super().__init__(coordinator)
        self._set_unique_id(key)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.config_entry.entry_id)}
        )

    def _set_unique_id(self, key: str) -> None:
        unique_id = f"{self.coordinator.config_entry.entry_id}_{key}"
        self.coordinator.unique_ids.add(unique_id)
        self._attr_unique_id = unique_id

    @property
    def snapshot(self) -> Snapshot:
        """What was last read from the control unit."""
        return self.coordinator.snapshot


class RdzZoneEntity(RdzEntity):
    """An entity of a zone."""

    def __init__(
        self, coordinator: RdzCoordinator, zone: Zone, domain: str, key: str
    ) -> None:
        """Place the entity on the zone."""
        super().__init__(coordinator, f"zone_{zone.index + 1}_{key}")
        self.zone = zone
        # By default the ID starts with the area and then the device. A zone is
        # mostly named after its area, and would be there twice: this suggests
        # climate.heating_kitchen over climate.kitchen_kitchen_heating
        name = coordinator.texts(f"object_{key}")
        self.entity_id = f"{domain}.{slugify(f'{name} {zone.name}')}"
        # Only an area that is already there: naming a zone must not create one
        area = ar.async_get(coordinator.hass).async_get_area_by_name(zone.name)
        self._attr_device_info = DeviceInfo(
            identifiers={
                (DOMAIN, f"{coordinator.config_entry.entry_id}_zone_{zone.index + 1}")
            },
            manufacturer=MANUFACTURER,
            model="Wi",
            name=zone.name,
            suggested_area=area.name if area else None,
            via_device_id=coordinator.hub_device_id,
        )

    @property
    def wanted(self) -> ZoneState:
        """What is wanted for this zone."""
        return self.coordinator.state.zones[self.zone.index]

"""What the control unit is running, and what is wrong with it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import registers as reg
from .coordinator import RdzConfigEntry, RdzCoordinator
from .entity import RdzEntity
from .journal import active_alarms

PARALLEL_UPDATES = 0

ATTR_ALARMS = "alarms"
ATTR_VALUES = "values"


@dataclass(frozen=True, kw_only=True)
class RdzBinarySensorDescription(BinarySensorEntityDescription):
    """How to read one state."""

    is_on: Callable[[RdzCoordinator], bool | None]
    air: bool = False
    """Only where something handles the air."""
    local: bool = False
    """Says something also when the control unit does not answer."""
    attributes: Callable[[RdzCoordinator], dict[str, Any]] | None = None


def _any_bit(register: int) -> Callable[[RdzCoordinator], bool | None]:
    """Whether the state is on for at least one unit or system."""

    def is_on(coordinator: RdzCoordinator) -> bool | None:
        value = coordinator.snapshot.registers.get(register)
        # Only the first 8 bits mean something
        return None if value is None else bool(value & 0xFF)

    return is_on


BINARY_SENSORS = (
    RdzBinarySensorDescription(
        key="communication",
        translation_key="communication",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on=lambda coordinator: coordinator.last_update_success,
        local=True,
    ),
    RdzBinarySensorDescription(
        key="misaligned",
        translation_key="misaligned",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on=lambda coordinator: bool(coordinator.misaligned),
        attributes=lambda coordinator: {ATTR_VALUES: coordinator.misaligned},
    ),
    RdzBinarySensorDescription(
        key="pump",
        translation_key="pump",
        device_class=BinarySensorDeviceClass.RUNNING,
        is_on=_any_bit(reg.PUMP),
    ),
    RdzBinarySensorDescription(
        key="renewal_running",
        translation_key="renewal_running",
        device_class=BinarySensorDeviceClass.RUNNING,
        is_on=_any_bit(reg.RENEWAL_STATUS),
        air=True,
    ),
    RdzBinarySensorDescription(
        key="ventilation_running",
        translation_key="ventilation_running",
        device_class=BinarySensorDeviceClass.RUNNING,
        is_on=_any_bit(reg.VENTILATION_STATUS),
        air=True,
    ),
    RdzBinarySensorDescription(
        key="dehumidification_running",
        translation_key="dehumidification_running",
        device_class=BinarySensorDeviceClass.RUNNING,
        is_on=_any_bit(reg.DEHUMIDIFICATION_STATUS),
        air=True,
    ),
    RdzBinarySensorDescription(
        key="integration_running",
        translation_key="integration_running",
        device_class=BinarySensorDeviceClass.RUNNING,
        is_on=_any_bit(reg.INTEGRATION_STATUS),
        air=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RdzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            RdzAlarm(coordinator),
            *(
                RdzBinarySensor(coordinator, description)
                for description in BINARY_SENSORS
                if coordinator.plant.schedules or not description.air
            ),
        ]
    )


class RdzBinarySensor(RdzEntity, BinarySensorEntity):
    """A state of the control unit."""

    entity_description: RdzBinarySensorDescription

    def __init__(
        self, coordinator: RdzCoordinator, description: RdzBinarySensorDescription
    ) -> None:
        """Set up the binary sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        """Whether the state is known."""
        return self.entity_description.local or super().available

    @property
    def is_on(self) -> bool | None:
        """Whether the state is on."""
        return self.entity_description.is_on(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The details, for the states that have some."""
        if self.entity_description.attributes is None:
            return None
        return self.entity_description.attributes(self.coordinator)


class RdzAlarm(RdzEntity, BinarySensorEntity):
    """All the alarms in one, with the list of the ones that are on."""

    _attr_translation_key = "alarm"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: RdzCoordinator) -> None:
        """Set up the alarm."""
        super().__init__(coordinator, "alarm")

    @property
    def is_on(self) -> bool:
        """Whether there is any alarm."""
        return bool(self._alarms)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The alarms, ready to be read out in a notification."""
        return {ATTR_ALARMS: self._alarms}

    @property
    def _alarms(self) -> list[str]:
        return active_alarms(
            self.snapshot, self.coordinator.plant, self.coordinator.texts
        )

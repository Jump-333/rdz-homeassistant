"""Temperatures, humidity and the mixing valve."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    DOMAIN,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import registers as reg
from .coordinator import RdzConfigEntry, RdzCoordinator
from .entity import RdzEntity, RdzZoneEntity
from .model import Zone

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class RdzSensorDescription(SensorEntityDescription):
    """Where a value is, and how it is written there."""

    register: int
    decode: Callable[[int | None], float | None]


ZONE_TEMPERATURE = RdzSensorDescription(
    key="temperature",
    device_class=SensorDeviceClass.TEMPERATURE,
    state_class=SensorStateClass.MEASUREMENT,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    suggested_display_precision=1,
    register=reg.TEMPERATURE,
    decode=reg.decode_temperature,
)
ZONE_HUMIDITY = RdzSensorDescription(
    key="humidity",
    device_class=SensorDeviceClass.HUMIDITY,
    state_class=SensorStateClass.MEASUREMENT,
    native_unit_of_measurement=PERCENTAGE,
    suggested_display_precision=0,
    register=reg.HUMIDITY,
    decode=reg.decode_humidity,
)
SYSTEM_SENSORS = (
    RdzSensorDescription(
        key="supply_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        register=reg.SUPPLY_TEMPERATURE,
        decode=reg.decode_temperature,
    ),
    RdzSensorDescription(
        key="supply_target",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        register=reg.SUPPLY_TARGET,
        decode=reg.decode_temperature,
    ),
    RdzSensorDescription(
        key="mixer",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        register=reg.MIXER,
        decode=reg.decode_percentage,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RdzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        RdzSystemSensor(coordinator, description, system)
        for system in range(coordinator.plant.systems)
        for description in SYSTEM_SENSORS
    )
    for zone in coordinator.plant.zones:
        sensors = [RdzZoneSensor(coordinator, zone, ZONE_TEMPERATURE)]
        if zone.has_humidity:
            sensors.append(RdzZoneSensor(coordinator, zone, ZONE_HUMIDITY))
        async_add_entities(sensors, config_subentry_id=zone.subentry_id)


class RdzSystemSensor(RdzEntity, SensorEntity):
    """A value of a system: the circuit fed by one pump and one mixing valve."""

    entity_description: RdzSensorDescription

    def __init__(
        self,
        coordinator: RdzCoordinator,
        description: RdzSensorDescription,
        system: int,
    ) -> None:
        """Set up the sensor. Systems are numbered only if there is a choice."""
        super().__init__(coordinator, f"system_{system + 1}_{description.key}")
        self.entity_description = description
        self._system = system
        if coordinator.plant.systems == 1:
            self._attr_translation_key = description.key
        else:
            self._attr_translation_key = f"{description.key}_numbered"
            self._attr_translation_placeholders = {"system": str(system + 1)}

    @property
    def native_value(self) -> float | None:
        """The value, if there is one."""
        return self.entity_description.decode(
            self.snapshot.registers.get(self.entity_description.register + self._system)
        )


class RdzZoneSensor(RdzZoneEntity, SensorEntity):
    """A value of a zone."""

    entity_description: RdzSensorDescription

    def __init__(
        self, coordinator: RdzCoordinator, zone: Zone, description: RdzSensorDescription
    ) -> None:
        """Set up the sensor. The device class gives it its name."""
        super().__init__(coordinator, zone, DOMAIN, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | None:
        """The value, if there is one."""
        return self.entity_description.decode(
            self.snapshot.registers.get(
                self.entity_description.register + self.zone.index
            )
        )

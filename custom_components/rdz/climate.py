"""Heating and cooling, a thermostat each, for every zone."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    DOMAIN,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import registers as reg
from .const import (
    FEATURE_COOLING,
    FEATURE_HEATING,
    MAX_TEMPERATURE,
    MIN_COOLING,
    MIN_HEATING,
)
from .coordinator import RdzConfigEntry, RdzCoordinator
from .entity import RdzZoneEntity
from .model import Zone, ZoneState

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RdzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the thermostats."""
    coordinator = entry.runtime_data
    for zone in coordinator.plant.zones:
        async_add_entities(
            [
                RdzClimate(coordinator, zone, feature)
                for feature in (FEATURE_HEATING, FEATURE_COOLING)
                if feature in zone.features
            ],
            config_subentry_id=zone.subentry_id,
        )


class RdzClimate(RdzZoneEntity, ClimateEntity):
    """The thermostat of a zone for one season.

    Both are there all year, so the next season can be prepared in advance. The
    control unit follows only the one of the season it is in.
    """

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_precision = 0.1
    _attr_max_temp = MAX_TEMPERATURE
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: RdzCoordinator, zone: Zone, season: str) -> None:
        """Set up the thermostat for heating or for cooling."""
        super().__init__(coordinator, zone, DOMAIN, season)
        self._cooling = season == FEATURE_COOLING
        self._mode = HVACMode.COOL if self._cooling else HVACMode.HEAT
        self._attr_translation_key = season
        self._attr_hvac_modes = [HVACMode.OFF, self._mode]
        self._attr_min_temp = MIN_COOLING if self._cooling else MIN_HEATING
        self._attr_target_temperature_step = coordinator.settings.temperature_step

    @property
    def native_current_temperature(self) -> float | None:
        """The temperature of the zone."""
        return reg.decode_temperature(
            self.snapshot.registers.get(reg.TEMPERATURE + self.zone.index)
        )

    @property
    def current_humidity(self) -> float | None:
        """The humidity of the zone, if it has a probe."""
        if not self.zone.has_humidity:
            return None
        return reg.decode_humidity(
            self.snapshot.registers.get(reg.HUMIDITY + self.zone.index)
        )

    @property
    def native_target_temperature(self) -> float | None:
        """The temperature wanted in this season."""
        return self.wanted.cooling if self._cooling else self.wanted.heating

    @property
    def hvac_mode(self) -> HVACMode:
        """Whether the zone is on in this season."""
        on = self.wanted.cooling_on if self._cooling else self.wanted.heating_on
        return self._mode if on else HVACMode.OFF

    @property
    def hvac_action(self) -> HVACAction | None:
        """What the zone is doing. The control unit decides, not a comparison."""
        if self.hvac_mode is HVACMode.OFF:
            return HVACAction.OFF
        calling = self.snapshot.bit(reg.TEMPERATURE_CALL, self.zone.index)
        if calling is None or self.snapshot.summer is None:
            return None
        # The bit is one for both seasons, and belongs to the running one
        if not calling or self.snapshot.summer != self._cooling:
            return HVACAction.IDLE
        return HVACAction.COOLING if self._cooling else HVACAction.HEATING

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the temperature, and the mode if it comes along."""
        temperature: float | None = kwargs.get(ATTR_TEMPERATURE)
        mode: HVACMode | None = kwargs.get(ATTR_HVAC_MODE)

        def change(state: ZoneState) -> None:
            if temperature is not None:
                self._set_temperature(state, round(temperature, 1))
            if mode is not None:
                self._set_on(state, mode is not HVACMode.OFF)

        await self.coordinator.async_change_zone(self.zone.index, change)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Switch the zone on or off in this season."""
        await self.coordinator.async_change_zone(
            self.zone.index,
            lambda state: self._set_on(state, hvac_mode is not HVACMode.OFF),
        )

    async def async_turn_on(self) -> None:
        """Switch the zone on in this season."""
        await self.async_set_hvac_mode(self._mode)

    async def async_turn_off(self) -> None:
        """Switch the zone off in this season."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    def _set_temperature(self, state: ZoneState, temperature: float) -> None:
        if self._cooling:
            state.cooling = temperature
        else:
            state.heating = temperature

    def _set_on(self, state: ZoneState, on: bool) -> None:
        if self._cooling:
            state.cooling_on = on
        else:
            state.heating_on = on

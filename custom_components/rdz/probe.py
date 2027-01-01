"""Find out what is behind an address."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import logging
from typing import Any

from modbus_connection import (
    GatewayPathUnavailableError,
    GatewayTargetError,
    ModbusConnectionError,
    ModbusError,
    ModbusProtocolError,
    ModbusTimeoutError,
    ModbusUnit,
)

from homeassistant.components.modbus import async_get_temporary_unit
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import registers as reg
from .const import CONF_UNIT_ID
from .controller import RdzController
from .helpers import modbus_params

_LOGGER = logging.getLogger(__name__)

# What a zone with a temperature probe only tends to report as its humidity
NO_HUMIDITY_PROBE = 90.0


class NotRdzError(Exception):
    """Something answers, but not the way an RDZ control unit does."""


@dataclass(frozen=True)
class ProbedZone:
    """A zone as the control unit has it, counted from 0."""

    index: int
    temperature: float | None
    humidity: float | None

    @property
    def found(self) -> bool:
        """Whether a probe seems to be there."""
        return self.temperature is not None and 3 <= self.temperature <= 50


@dataclass(frozen=True)
class Probe:
    """What the config flow proposes."""

    block_size: int
    zones: list[ProbedZone]
    systems: int
    air_units: int


async def async_scan_zones(controller: RdzController) -> list[ProbedZone]:
    """Read temperature and humidity of all 64 zones."""
    registers = await controller.async_read_registers(
        [(reg.TEMPERATURE, reg.MAX_ZONES), (reg.HUMIDITY, reg.MAX_ZONES)]
    )
    zones = []
    for index in range(reg.MAX_ZONES):
        humidity = reg.decode_humidity(registers[reg.HUMIDITY + index])
        zones.append(
            ProbedZone(
                index=index,
                temperature=reg.decode_temperature(registers[reg.TEMPERATURE + index]),
                humidity=None if humidity == NO_HUMIDITY_PROBE else humidity,
            )
        )
    return zones


async def async_probe(unit: ModbusUnit) -> Probe:
    """Make sure this is a control unit, and see what it runs. Writes nothing."""
    controller = RdzController(unit)
    # One at a time until it is known how many it takes at once
    coils = await controller.async_read_coils([(reg.COIL_SEASON, 1)])
    if coils[reg.COIL_SEASON] is None:
        raise NotRdzError
    await controller.async_probe_block_size()

    zones = await async_scan_zones(controller)
    registers = await controller.async_read_registers(
        [(reg.ZONE_MODE, 1), (reg.HEATING_SETPOINT, 1)]
    )
    mode = registers[reg.ZONE_MODE]
    if mode is None or mode > reg.ZONE_MODE_ON or not any(z.found for z in zones):
        raise NotRdzError

    registers |= await controller.async_read_registers(
        [
            (reg.SYSTEM_PROBES, reg.MAX_SYSTEMS),
            *((base, 1) for base in reg.RENEWAL_DAYS),
            (reg.UNIT_STATUS, 4),
        ]
    )
    return Probe(
        block_size=controller.block_size,
        zones=zones,
        systems=_count_systems(registers),
        air_units=int(
            any(registers[base] for base in reg.RENEWAL_DAYS)
            or any(registers[reg.UNIT_STATUS + i] for i in range(4))
            or any(zone.found and zone.humidity is not None for zone in zones)
        ),
    )


def _count_systems(registers: dict[int, int | None]) -> int:
    """How many systems have probes, one at least."""
    return max(
        (
            system + 1
            for system in range(reg.MAX_SYSTEMS)
            if 0 < (registers[reg.SYSTEM_PROBES + system] or 0) <= reg.MAX_ZONES
        ),
        default=1,
    )


async def async_try(
    hass: HomeAssistant, data: Mapping[str, Any]
) -> tuple[str, Probe | None]:
    """Look for the control unit, and tell what went wrong if it is not there."""
    try:
        async with async_get_temporary_unit(
            hass, modbus_params(data), data[CONF_UNIT_ID]
        ) as unit:
            try:
                return "", await async_probe(unit)
            except (
                ModbusTimeoutError,
                ModbusProtocolError,
                GatewayPathUnavailableError,
                GatewayTargetError,
            ):
                # The link is up and nobody is there, or it never came up
                return "no_answer" if unit.connected else "cannot_connect", None
    except ModbusConnectionError as err:
        _LOGGER.debug("Connecting to RDZ failed: %s", err)
        return "cannot_connect", None
    except (NotRdzError, ModbusError) as err:
        _LOGGER.debug("This does not look like RDZ: %r", err)
        return "not_rdz", None
    except HomeAssistantError as err:
        _LOGGER.debug("The link is taken: %s", err)
        return "device_in_use", None

"""The RDZ Wi register map, from the manufacturer's Kit WI-MB manual.

Every address is the one that goes on the wire. Arrays are contiguous: zone 1 is
at the base address, zone 2 right after it. Zones, systems and units are counted
from 0 here and from 1 everywhere the user sees them.
"""

from collections.abc import Iterable
from typing import Final

MAX_ZONES: Final = 64
MAX_SYSTEMS: Final = 8
MAX_AIR_UNITS: Final = 8

# Coils
COIL_SEASON: Final = 2  # 0 winter, 1 summer
COIL_POWER: Final = 3  # Control unit activation, the one to write
COIL_SYSTEM: Final = 100  # 8 systems, what the control unit is really running
COIL_ALARMS: Final = 401  # Chiller, boiler, outdoor probe, bus
COIL_ALARM_KEYS: Final = ("chiller", "boiler", "outdoor_probe", "bus")

# Zones, 64 registers each
HEATING_SETPOINT: Final = 300  # x10
COOLING_SETPOINT: Final = 364  # x10
HUMIDITY_SETPOINT: Final = 428  # %
TEMPERATURE: Final = 2700  # x10
ZONE_MODE: Final = 5301  # 0 off, 1 manual, 2 program, 3 program and manual
HUMIDITY: Final = 7701  # x10
ZONE_MODE_OFF: Final = 0
ZONE_MODE_ON: Final = 3

# Zones, one bit each over 4 registers
TEMPERATURE_CALL: Final = 2892
HUMIDITY_CALL: Final = 2896
ZONE_ALARMS: Final = {
    "zone": 2916,
    "temperature_probe": 2920,
    "humidity_probe": 2924,
    "dehumidifier": 2948,
}
WORDS_PER_BITMASK: Final = 4

# Systems, 8 registers each
SUPPLY_TEMPERATURE: Final = 2650  # x10
SUPPLY_TARGET: Final = 2658  # x10
MIXER: Final = 7651  # %
SYSTEM_PROBES: Final = 7659  # How many probes each system has

# Systems, one bit each
SYSTEM_ALARMS: Final = 7602  # Delivery temperature, frost, dew point, thermal
SYSTEM_ALARM_KEYS: Final = ("supply", "frost", "dew_point", "thermal")
PUMP: Final = 7615

# Air handling units, one bit each
UNIT_STATUS: Final = 8201  # Dehumidification, ventilation, renewal, integration
DEHUMIDIFICATION_STATUS: Final = 8201
VENTILATION_STATUS: Final = 8202
RENEWAL_STATUS: Final = 8203
INTEGRATION_STATUS: Final = 8204

# Which program runs on each day, Monday first. Air renewal is per unit,
# dehumidification per zone.
RENEWAL_DAYS: Final = (7373, 7381, 7389, 7397, 7405, 7413, 7365)
DEHUMIDIFICATION_DAYS: Final = (6101, 6165, 6229, 6293, 6357, 6421, 6037)

# The programs: 8 registers each, in quarters of an hour since midnight. A
# program has 3 slots and a slot has a start and an end.
PROGRAMS: Final = 8
RENEWAL_SLOTS_SUMMER: Final = ((1508, 1604), (1540, 1636), (1572, 1668))
RENEWAL_SLOTS_WINTER: Final = ((6509, 6605), (6541, 6637), (6573, 6669))
DEHUMIDIFICATION_SLOTS: Final = ((1492, 1588), (1524, 1620), (1556, 1652))

PROGRAM_STANDARD: Final = 0
PROGRAM_BOOST: Final = 7
PROGRAM_MANUAL: Final = 8  # Always running
PROGRAM_OFF: Final = 9

# What a missing probe or an unused register reads as
_NO_VALUE: Final = frozenset({0x7FFF, 0x8000, 0xFFFF})


def decode_temperature(raw: int | None) -> float | None:
    """Degrees from a x10 register, or nothing if no probe is behind it."""
    if raw is None or raw == 0 or raw in _NO_VALUE:
        return None
    value = (raw - 0x10000 if raw > 0x7FFF else raw) / 10
    return value if -40 <= value <= 120 else None


def decode_humidity(raw: int | None) -> float | None:
    """Relative humidity.

    The manual says whole percentages, but control units answering x10 exist.
    Nobody lives at 10%, so anything above 100 is taken as x10.
    """
    if raw is None or raw == 0 or raw in _NO_VALUE:
        return None
    value = raw / 10 if raw > 100 else float(raw)
    return value if value <= 100 else None


def decode_percentage(raw: int | None) -> float | None:
    """A 0-100 register. The manual gives it both as is and x10."""
    if raw is None or raw in _NO_VALUE:
        return None
    value = raw / 10 if raw > 100 else float(raw)
    return value if value <= 100 else None


def spans(offsets: Iterable[int], base: int = 0, gap: int = 8) -> list[tuple[int, int]]:
    """Group offsets into (address, count) reads, bridging small gaps."""
    result: list[tuple[int, int]] = []
    for offset in sorted(set(offsets)):
        address = base + offset
        if result and address - (result[-1][0] + result[-1][1]) < gap:
            start = result[-1][0]
            result[-1] = (start, address - start + 1)
        else:
            result.append((address, 1))
    return result

"""Make sense of a config entry."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from modbus_connection import ModbusSerialParams, ModbusTcpParams

from homeassistant.components.modbus.const import DATA_MODBUS_HUBS
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback

from .const import (
    CONF_AIR_UNITS,
    CONF_BAUDRATE,
    CONF_FEATURES,
    CONF_PROTOCOL,
    CONF_RESYNC_MINUTES,
    CONF_SCAN_INTERVAL,
    CONF_SYSTEMS,
    CONF_TEMPERATURE_STEP,
    CONF_UNIT_ID,
    CONF_ZONE,
    DEFAULT_RESYNC_MINUTES,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TEMPERATURE_STEP,
    PROTOCOL_RTU_TCP,
    PROTOCOL_SERIAL,
    SUBENTRY_ZONE,
)
from .coordinator import Settings
from .model import Plant, Zone


def modbus_params(data: Mapping[str, Any]) -> ModbusTcpParams | ModbusSerialParams:
    """Describe the link. The control unit is always 8 data bits, no parity, 1 stop."""
    if data[CONF_PROTOCOL] == PROTOCOL_SERIAL:
        return ModbusSerialParams(
            device=data[CONF_DEVICE], baudrate=data[CONF_BAUDRATE]
        )
    host, port = data[CONF_HOST], data[CONF_PORT]
    if data[CONF_PROTOCOL] == PROTOCOL_RTU_TCP:
        # Serial frames carried as they are by a transparent converter. The speed
        # only sets the pause between frames here
        address = f"[{host}]" if ":" in host else host
        return ModbusSerialParams(device=f"socket://{address}:{port}", baudrate=115200)
    return ModbusTcpParams(host=host, port=port)


def plant_from_entry(entry: ConfigEntry) -> Plant:
    """Describe what the user said is installed."""
    options = entry.options
    return Plant(
        zones=tuple(
            sorted(
                (
                    Zone(
                        index=subentry.data[CONF_ZONE] - 1,
                        name=subentry.title,
                        features=frozenset(subentry.data[CONF_FEATURES]),
                        subentry_id=subentry.subentry_id,
                    )
                    for subentry in entry.subentries.values()
                    if subentry.subentry_type == SUBENTRY_ZONE
                ),
                key=lambda zone: zone.index,
            )
        ),
        systems=options.get(CONF_SYSTEMS, 1),
        air_units=options.get(CONF_AIR_UNITS, 0),
    )


def settings_from_entry(entry: ConfigEntry) -> Settings:
    """Read the options."""
    options = entry.options
    return Settings(
        resync=options.get(CONF_RESYNC_MINUTES, DEFAULT_RESYNC_MINUTES) * 60,
        scan_interval=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        temperature_step=float(
            options.get(CONF_TEMPERATURE_STEP, DEFAULT_TEMPERATURE_STEP)
        ),
    )


@callback
def yaml_hub(hass: HomeAssistant, data: Mapping[str, Any]) -> str | None:
    """The Modbus connection in YAML that talks to this control unit, if any.

    Two of them would undo each other's changes, and many converters take a
    single connection anyway.
    """
    if data[CONF_PROTOCOL] == PROTOCOL_SERIAL:
        endpoint: tuple[Any, ...] = ("serial", data[CONF_DEVICE])
    else:
        endpoint = ("tcp", data[CONF_HOST].lower(), data[CONF_PORT])
    for name, hub in hass.data.get(DATA_MODBUS_HUBS, {}).items():
        if getattr(hub, "endpoint", None) == endpoint and data[CONF_UNIT_ID] in getattr(
            hub, "units", ()
        ):
            return name
    return None

"""Helpers shared by the tests."""

from __future__ import annotations

from types import MappingProxyType
from typing import Any

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.rdz.const import DOMAIN
from homeassistant.config_entries import ConfigSubentryDataWithId
from homeassistant.core import HomeAssistant

from .simulator import HOUSE, FakeRdz

ROOMS = {
    0: "Kitchen",
    1: "Living room",
    2: "Bedroom",
    3: "Study",
    4: "Bathroom",
    5: "Hall",
    6: "Kids room",
    7: "Attic",
    9: "Laundry",
}


async def setup_entry(
    hass: HomeAssistant,
    rdz: FakeRdz,
    zones: list[int] | None = None,
    **options: Any,
) -> MockConfigEntry:
    """Set up the house of the simulator."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="RDZ",
        data={
            "host": "127.0.0.1",
            "port": rdz.port,
            "unit_id": 1,
            "protocol": "tcp",
            "block_size": 16,
        },
        options={"systems": 1, "air_units": 1} | options,
        subentries_data=[
            ConfigSubentryDataWithId(
                data=MappingProxyType(
                    {
                        "zone": zone + 1,
                        "features": ["heating", "cooling"]
                        + (
                            ["dehumidification", "humidity"]
                            if HOUSE[zone][1] != 900
                            else []
                        ),
                    }
                ),
                subentry_id=f"sub{zone}",
                subentry_type="zone",
                title=ROOMS[zone],
                unique_id=f"zone_{zone + 1}",
            )
            for zone in (zones if zones is not None else HOUSE)
        ],
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def poll(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Read the control unit now, and let what follows finish."""
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)

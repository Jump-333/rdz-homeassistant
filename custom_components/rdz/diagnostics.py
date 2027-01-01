"""Diagnostics: everything needed to look into a problem from far away."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .const import CONF_FEATURES, CONF_ZONE
from .coordinator import RdzConfigEntry
from .helpers import yaml_hub
from .probe import async_try


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: RdzConfigEntry
) -> dict[str, Any]:
    """Return what is known, or why nothing is."""
    diagnostics: dict[str, Any] = {
        "entry": async_redact_data(dict(entry.data), {CONF_HOST}),
        "options": dict(entry.options),
        "zones": [
            {
                "zone": subentry.data[CONF_ZONE],
                "features": list(subentry.data[CONF_FEATURES]),
            }
            for subentry in entry.subentries.values()
        ],
        "state": entry.state.value,
        "also_in_yaml": yaml_hub(hass, entry.data) is not None,
    }
    if entry.state is ConfigEntryState.LOADED:
        return diagnostics | entry.runtime_data.as_diagnostics()
    error, probe = await async_try(hass, entry.data)
    return diagnostics | {"error": error or None, "found": probe is not None}

"""The RDZ integration: radiant systems run by an RDZ Wi control unit."""

from __future__ import annotations

import logging

from homeassistant.components.modbus import async_get_unit
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)

from . import helper_schedules
from .const import CONF_BLOCK_SIZE, CONF_UNIT_ID, DOMAIN, MANUFACTURER
from .controller import RdzController
from .coordinator import RdzConfigEntry, RdzCoordinator, state_store
from .helpers import modbus_params, plant_from_entry, settings_from_entry, yaml_hub
from .model import State
from .texts import async_get_texts

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.HUMIDIFIER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: RdzConfigEntry) -> bool:
    """Set up a control unit."""
    # Closed by Home Assistant when the last one using it is unloaded
    unit = async_get_unit(
        hass, entry, modbus_params(entry.data), entry.data[CONF_UNIT_ID]
    )
    coordinator = RdzCoordinator(
        hass,
        entry,
        RdzController(unit, entry.data[CONF_BLOCK_SIZE]),
        plant_from_entry(entry),
        settings_from_entry(entry),
        await async_get_texts(hass),
    )
    _async_check_yaml(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    # Registered up front: the zones hang from it, and want its registry id
    hub = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        manufacturer=MANUFACTURER,
        model="Wi",
        name=entry.title,
    )
    coordinator.hub_device_id = hub.id
    coordinator.async_link_schedules()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_remove_stale_entities(hass, entry)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: RdzConfigEntry) -> bool:
    """Unload a control unit."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: RdzConfigEntry) -> None:
    """Leave nothing behind, schedules included."""
    store = state_store(hass, entry.entry_id)
    if (stored := await store.async_load()) is not None:
        for item_id in State.from_dict(stored).schedule_ids.values():
            try:
                await helper_schedules.async_delete(hass, item_id)
            except helper_schedules.ScheduleError as err:
                _LOGGER.warning("The schedule %s was not deleted: %s", item_id, err)
    await store.async_remove()
    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue_id.endswith(entry.entry_id):
            ir.async_delete_issue(hass, domain, issue_id)


async def _async_reload(hass: HomeAssistant, entry: RdzConfigEntry) -> None:
    """Start again with new options, or with a zone more or less."""
    await hass.config_entries.async_reload(entry.entry_id)


@callback
def _async_remove_stale_entities(hass: HomeAssistant, entry: RdzConfigEntry) -> None:
    """Remove the entities of a feature the user switched off."""
    registry = er.async_get(hass)
    for item in er.async_entries_for_config_entry(registry, entry.entry_id):
        if item.unique_id not in entry.runtime_data.unique_ids:
            registry.async_remove(item.entity_id)


@callback
def _async_check_yaml(hass: HomeAssistant, entry: RdzConfigEntry) -> None:
    """Tell if a Modbus connection in YAML writes to the same control unit."""
    issue_id = f"yaml_conflict_{entry.entry_id}"
    if (hub := yaml_hub(hass, entry.data)) is None:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="yaml_conflict",
        translation_placeholders={"hub": hub},
    )

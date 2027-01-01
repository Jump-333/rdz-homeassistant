"""Create and read the schedule helpers that hold the hours.

They are ordinary helpers, so the hours are edited in the weekly editor of Home
Assistant and work in automations, dashboards and voice assistants.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.schedule import DOMAIN as SCHEDULE_DOMAIN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.collection import DictStorageCollection, ItemNotFound

from .schedules import Week, format_week, parse_week


class ScheduleError(Exception):
    """The helpers cannot be reached."""


@callback
def _collection(hass: HomeAssistant) -> DictStorageCollection:
    """Where Home Assistant keeps the schedules made in the UI.

    It has no public way in from Python. The websocket command the frontend
    lists them with is bound to it, so this is where it is reached from, and the
    only place to change if that moves.
    """
    try:
        handler = hass.data["websocket_api"][f"{SCHEDULE_DOMAIN}/list"][0]
        collection = handler.__self__.storage_collection
    except (KeyError, IndexError, AttributeError) as err:
        raise ScheduleError(repr(err)) from err
    if not isinstance(collection, DictStorageCollection):
        raise ScheduleError(f"unexpected {type(collection).__name__}")
    return collection


@callback
def async_find(hass: HomeAssistant, item_id: str | None) -> str | None:
    """The entity ID of a schedule, whatever it was renamed to."""
    if item_id is None:
        return None
    return er.async_get(hass).async_get_entity_id(
        SCHEDULE_DOMAIN, SCHEDULE_DOMAIN, item_id
    )


async def async_create(hass: HomeAssistant, name: str, icon: str, week: Week) -> str:
    """Create a schedule, and return what to find it by."""
    collection = _collection(hass)
    try:
        item: dict[str, Any] = await collection.async_create_item(
            {"name": name, "icon": icon, **format_week(week)}
        )
    except Exception as err:
        # It is not ours: whatever goes wrong there must not stop the heating
        raise ScheduleError(repr(err)) from err
    return item["id"]


async def async_delete(hass: HomeAssistant, item_id: str) -> None:
    """Delete a schedule, if it is still there."""
    try:
        await _collection(hass).async_delete_item(item_id)
    except ItemNotFound:
        return


async def async_read(hass: HomeAssistant, entity_id: str) -> Week | None:
    """Read the hours, or nothing if the schedule is disabled."""
    if hass.states.get(entity_id) is None:
        return None
    try:
        answer = await hass.services.async_call(
            SCHEDULE_DOMAIN,
            "get_schedule",
            {"entity_id": entity_id},
            blocking=True,
            return_response=True,
        )
    except HomeAssistantError:
        return None
    schedule: Any = (answer or {}).get(entity_id)
    return parse_week(schedule) if isinstance(schedule, dict) else None


@callback
def async_link(hass: HomeAssistant, item_id: str, device_id: str) -> None:
    """Show a schedule on the page of the control unit.

    Home Assistant forgets the link at every start, so it is made every time.
    """
    registry = er.async_get(hass)
    if (entity_id := async_find(hass, item_id)) is not None:
        registry.async_update_entity(entity_id, device_id=device_id)

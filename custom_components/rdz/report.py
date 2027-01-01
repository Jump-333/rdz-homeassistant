"""The diagnosis page: a check made now, in plain words."""

from __future__ import annotations

from time import monotonic

from modbus_connection import ModbusError

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import registers as reg
from .coordinator import RdzConfigEntry, RdzCoordinator
from .helpers import yaml_hub
from .journal import active_alarms, describe_all
from .probe import async_try
from .texts import async_get_texts

SAMPLES = 10
SLOW_SECONDS = 1.0
MAX_EVENTS = 12


async def async_build_report(hass: HomeAssistant, entry: RdzConfigEntry) -> str:
    """Check everything that can go wrong, and say what to do about it."""
    texts = await async_get_texts(hass)
    problems: list[str] = []
    if (hub := yaml_hub(hass, entry.data)) is not None:
        problems.append(texts("report_yaml", hub=hub))
    if entry.state is not ConfigEntryState.LOADED:
        error, _ = await async_try(hass, entry.data)
        problems.append(texts(f"report_{error or 'waiting'}"))
        return _section(texts("report_problems"), problems)

    coordinator = entry.runtime_data
    facts = await _async_check_link(coordinator, problems)
    if not coordinator.state.connection:
        problems.append(texts("report_connection_off"))
    if facts:
        facts += _check_values(coordinator, problems)
    facts += _look_back(coordinator)
    parts = [
        _section(texts("report_problems"), problems)
        if problems
        else f"**{texts('report_all_good')}**",
        _section(texts("report_facts"), facts),
    ]
    if events := coordinator.journal.as_text(texts, MAX_EVENTS):
        parts.append(_section(texts("report_events"), events))
    return "\n\n".join(parts)


def _section(title: str, lines: list[str]) -> str:
    return f"**{title}**\n" + "\n".join(f"- {line}" for line in lines)


async def _async_check_link(
    coordinator: RdzCoordinator, problems: list[str]
) -> list[str]:
    """Ask for something small a few times. No facts means no answer."""
    texts = coordinator.texts
    times: list[float] = []
    for _ in range(SAMPLES):
        try:
            async with coordinator.line:
                started = monotonic()
                await coordinator.controller.async_read_coils([(reg.COIL_SEASON, 1)])
                times.append(monotonic() - started)
        except ModbusError:
            break
    if not times:
        linked = coordinator.controller.linked
        key = "report_no_answer" if linked else "report_cannot_connect"
        problems.append(texts(key))
        return []
    average = sum(times) / len(times)
    if average > SLOW_SECONDS or len(times) < SAMPLES:
        problems.append(texts("report_unsteady"))
    return [
        texts(
            "report_speed",
            ms=round(average * 1000),
            slowest=round(max(times) * 1000),
        )
    ]


def _look_back(coordinator: RdzCoordinator) -> list[str]:
    """How the conversation went since the start."""
    texts = coordinator.texts
    stats = coordinator.controller.stats
    facts = [
        texts(
            "report_requests",
            sent=stats.requests,
            repeated=stats.repeated,
            failed=stats.failed,
        )
    ]
    if stats.last_error_at is not None:
        when = dt_util.as_local(stats.last_error_at).strftime("%d/%m %H:%M")
        facts.append(texts("report_last_error", when=when, error=stats.last_error))
    return facts


def _check_values(coordinator: RdzCoordinator, problems: list[str]) -> list[str]:
    """Look at the values, the probes, the alarms and the schedules."""
    texts = coordinator.texts
    facts: list[str] = []
    if coordinator.snapshot.power(coordinator.plant.systems) is False:
        problems.append(texts("report_power_off"))

    if stuck := coordinator.misaligned:
        problems.append(texts("report_stuck", values="; ".join(stuck)))
    elif different := describe_all(texts, coordinator.differences.values()):
        facts.append(texts("report_different", values="; ".join(different)))
    else:
        facts.append(texts("report_same", count=len(coordinator.targets.values)))

    blind = [
        zone.name
        for zone in coordinator.plant.zones
        if reg.decode_temperature(
            coordinator.snapshot.registers.get(reg.TEMPERATURE + zone.index)
        )
        is None
    ]
    if blind:
        problems.append(texts("report_no_probe", zones=", ".join(blind)))
    if alarms := active_alarms(coordinator.snapshot, coordinator.plant, texts):
        problems.append(texts("report_alarms", alarms=", ".join(alarms)))
    if set(coordinator.plant.schedules) - coordinator.state.schedule_ids.keys():
        problems.append(texts("report_no_schedule"))
    return facts

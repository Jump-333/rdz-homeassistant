"""Remember what happened, and put it into words."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from homeassistant.util import dt as dt_util

from . import registers as reg
from .controller import Snapshot
from .model import Label, Plant
from .texts import Texts

MAX_ENTRIES = 100
MAX_LISTED = 5

SEASON = Label("season")
POWER = Label("power")


@dataclass(frozen=True)
class Difference:
    """A value the control unit has, and should not."""

    label: Label
    read: int
    wanted: int


@dataclass(frozen=True)
class Event:
    """Something that happened."""

    when: datetime
    key: str
    placeholders: Mapping[str, str] = field(default_factory=dict)
    differences: tuple[Difference, ...] = ()


class Journal:
    """The last things that happened. It starts empty at every start."""

    def __init__(self) -> None:
        """Start empty."""
        self.events: deque[Event] = deque(maxlen=MAX_ENTRIES)

    def add(
        self, key: str, differences: Iterable[Difference] = (), **placeholders: str
    ) -> None:
        """Remember something."""
        self.events.append(
            Event(dt_util.utcnow(), key, placeholders, tuple(differences))
        )

    def as_text(self, texts: Texts, limit: int) -> list[str]:
        """The latest events, last one first."""
        lines = []
        for event in list(self.events)[::-1][:limit]:
            when = dt_util.as_local(event.when).strftime("%d/%m %H:%M")
            text = texts(f"event_{event.key}", **event.placeholders)
            if event.differences:
                text += f" {'; '.join(describe_all(texts, event.differences))}"
            lines.append(f"{when} {text}")
        return lines

    def as_list(self) -> list[dict[str, Any]]:
        """Everything, for the diagnostics."""
        return [
            {
                "when": event.when.isoformat(),
                "event": event.key,
                **event.placeholders,
                "differences": [
                    {
                        "what": item.label.key,
                        "day": item.label.day,
                        "read": item.read,
                        "wanted": item.wanted,
                    }
                    for item in event.differences
                ],
            }
            for event in self.events
        ]


def describe(texts: Texts, label: Label) -> str:
    """Say what a register is."""
    text = texts(f"what_{label.key}")
    if label.day is not None:
        text += f", {texts(f'day_{label.day}')}"
    return f"{label.zone}: {text}" if label.zone else text


def describe_all(texts: Texts, differences: Iterable[Difference]) -> list[str]:
    """Say what differs. Hours and days are many registers each: once is enough."""
    lines: dict[str, None] = {}
    for item in differences:
        line = describe(texts, item.label)
        if (read := _value(texts, item.label, item.read)) is not None:
            wanted = _value(texts, item.label, item.wanted)
            line = texts("difference", what=line, read=read, wanted=wanted)
        lines[line] = None
    result = list(lines)
    if len(result) > MAX_LISTED:
        more = texts("and_more", count=len(result) - MAX_LISTED)
        result = [*result[:MAX_LISTED], more]
    return result


def _value(texts: Texts, label: Label, value: int) -> str | None:
    match label.key:
        case "heating" | "cooling":
            return f"{texts.number(value / 10)} °C"
        case "humidity":
            return f"{value}%"
        case "zone_mode" | "power":
            return texts("on" if value else "off")
        case "season":
            return texts("summer" if value else "winter")
    return None


def active_alarms(snapshot: Snapshot, plant: Plant, texts: Texts) -> list[str]:
    """The alarms that are on, with the system or zone they are about."""
    alarms = [
        texts(f"alarm_{key}")
        for i, key in enumerate(reg.COIL_ALARM_KEYS)
        if snapshot.coils.get(reg.COIL_ALARMS + i)
    ]
    for i, key in enumerate(reg.SYSTEM_ALARM_KEYS):
        for system in range(plant.systems):
            if snapshot.bit(reg.SYSTEM_ALARMS + i, system):
                number = f" {system + 1}" if plant.systems > 1 else ""
                alarms.append(f"{texts(f'alarm_{key}')}{number}")
    for key, base in reg.ZONE_ALARMS.items():
        alarms += [
            f"{zone.name}: {texts(f'alarm_{key}')}"
            for zone in plant.zones
            if snapshot.bit(base, zone.index)
        ]
    return alarms

"""Turn RDZ time programs into weekly schedules, and back."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import time
from typing import Any

DAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
SLOTS = 3
LAST_QUARTER = 95  # 23:45, the latest time the control unit can hold
MIDNIGHT = 96

type Slot = tuple[int, int]
type Week = list[list[Slot]]
"""For each day, Monday first, the start and end of each block in quarters."""

ALL_DAY: Sequence[Slot] = ((0, MIDNIGHT),)


def _quarter(value: time | str) -> int:
    """The nearest quarter of an hour, 96 for the end of the day."""
    if isinstance(value, str):
        if value.startswith("24:"):
            return MIDNIGHT
        value = time.fromisoformat(value)
    if value == time.max:
        return MIDNIGHT
    return round((value.hour * 60 + value.minute + value.second / 60) / 15)


def clock(quarter: int) -> str:
    """The time of a quarter, 24:00 for the end of the day."""
    return f"{quarter // 4:02}:{quarter % 4 * 15:02}"


def _merge(blocks: Iterable[Slot]) -> list[Slot]:
    """Sort the blocks, joining the ones that touch and dropping empty ones."""
    merged: list[Slot] = []
    for start, end in sorted(blocks):
        if start >= end:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def parse_week(schedule: Mapping[str, Sequence[Mapping[str, Any]]]) -> Week:
    """Read the blocks of a schedule helper."""
    return [
        _merge(
            (_quarter(block["from"]), _quarter(block["to"]))
            for block in schedule.get(day, ())
        )
        for day in DAYS
    ]


def format_week(week: Week) -> dict[str, list[dict[str, str]]]:
    """Write the blocks the way a schedule helper wants them."""
    return {
        day: [{"from": f"{clock(a)}:00", "to": f"{clock(b)}:00"} for a, b in blocks]
        for day, blocks in zip(DAYS, week, strict=True)
    }


def program_slots(blocks: Sequence[Slot]) -> list[Slot]:
    """Fit the blocks of a day in the 3 slots of a program.

    A slot cannot end at midnight, only at 23:45. If a slot is left, the last
    quarter of an hour goes there, as a slot from 23:45 to 00:00.
    """
    slots = list(blocks[:SLOTS])
    if slots and slots[-1][1] == MIDNIGHT:
        start = slots.pop()[0]
        if start < LAST_QUARTER:
            slots.append((start, LAST_QUARTER))
        if len(slots) < SLOTS:
            slots.append((LAST_QUARTER, 0))
    return slots + [(0, 0)] * (SLOTS - len(slots))


def program_blocks(slots: Iterable[Slot]) -> list[Slot]:
    """Read the slots of a program. One that ends before it starts ends at midnight."""
    return _merge(
        (start, end if end >= start else MIDNIGHT)
        for start, end in slots
        if start < MIDNIGHT and end < MIDNIGHT
    )


def crowded_days(week: Week) -> list[int]:
    """The days with more blocks than a program can hold, Monday is 0."""
    return [day for day, blocks in enumerate(week) if len(blocks) > SLOTS]

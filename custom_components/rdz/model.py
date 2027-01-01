"""What Home Assistant wants from the control unit, and the registers that say it."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from . import registers as reg
from .const import (
    FEATURE_COOLING,
    FEATURE_DEHUMIDIFICATION,
    FEATURE_HEATING,
    FEATURE_HUMIDITY,
    SCHEDULE_DEHUMIDIFICATION,
    SCHEDULE_RENEWAL,
)
from .controller import Snapshot, Span
from .schedules import ALL_DAY, Week, program_blocks, program_slots

_WEEK = range(7)


@dataclass(frozen=True)
class Zone:
    """A zone the user added."""

    index: int
    """Counted from 0, the way registers are."""
    name: str
    features: frozenset[str]
    subentry_id: str

    @property
    def has_humidity(self) -> bool:
        """Whether a humidity probe is there to be read."""
        return bool(self.features & {FEATURE_HUMIDITY, FEATURE_DEHUMIDIFICATION})


@dataclass
class ZoneState:
    """What is wanted for a zone."""

    heating: float | None = None
    cooling: float | None = None
    heating_on: bool = True
    cooling_on: bool = True
    on_mode: int = reg.ZONE_MODE_ON
    """What "on" is written as: whatever the control unit already used."""
    humidity: int | None = None
    dehumidify: bool = True


@dataclass
class State:
    """Everything that is wanted. Saved to disk at every change."""

    connection: bool = True
    summer: bool | None = None
    power: bool | None = None
    renewal: bool = True
    boost: bool = False
    zones: dict[int, ZoneState] = field(default_factory=dict)
    weeks: dict[str, Week] = field(default_factory=dict)
    """The hours of each schedule, as last read."""
    schedule_ids: dict[str, str] = field(default_factory=dict)
    """The helper that holds each schedule."""

    def as_dict(self) -> dict[str, Any]:
        """Return something JSON can hold."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> State:
        """Read what `as_dict` gave, after a trip through JSON."""
        return cls(
            connection=data["connection"],
            summer=data["summer"],
            power=data["power"],
            renewal=data["renewal"],
            boost=data["boost"],
            zones={int(k): ZoneState(**v) for k, v in data["zones"].items()},
            weeks={
                key: [[(start, end) for start, end in day] for day in week]
                for key, week in data["weeks"].items()
            },
            schedule_ids=dict(data["schedule_ids"]),
        )


@dataclass(frozen=True)
class Plant:
    """What is installed."""

    zones: tuple[Zone, ...]
    systems: int = 1
    air_units: int = 1

    @property
    def zone_indexes(self) -> list[int]:
        """Every zone, counted from 0."""
        return [zone.index for zone in self.zones]

    def with_feature(self, *features: str) -> list[int]:
        """The zones that have at least one of these."""
        return [z.index for z in self.zones if z.features & set(features)]

    @property
    def schedules(self) -> list[str]:
        """The schedules there is something to run with."""
        schedules = []
        if self.air_units:
            schedules.append(SCHEDULE_RENEWAL)
        if self.with_feature(FEATURE_DEHUMIDIFICATION):
            schedules.append(SCHEDULE_DEHUMIDIFICATION)
        return schedules

    def coil_spans(self) -> list[Span]:
        """The coils read at every poll."""
        return [
            (reg.COIL_SEASON, 2),
            (reg.COIL_SYSTEM, self.systems),
            (reg.COIL_ALARMS, len(reg.COIL_ALARM_KEYS)),
        ]

    def register_spans(self) -> list[Span]:
        """The registers read at every poll."""
        every = self.zone_indexes
        dehumidified = self.with_feature(FEATURE_DEHUMIDIFICATION)
        climate = self.with_feature(FEATURE_HEATING, FEATURE_COOLING)
        words = [index // 16 for index in every]
        result: list[Span] = [
            (reg.SUPPLY_TEMPERATURE, self.systems),
            (reg.SUPPLY_TARGET, self.systems),
            (reg.MIXER, self.systems),
            (reg.SYSTEM_ALARMS, len(reg.SYSTEM_ALARM_KEYS)),
            (reg.PUMP, 1),
            *reg.spans(every, reg.TEMPERATURE),
            *reg.spans((z.index for z in self.zones if z.has_humidity), reg.HUMIDITY),
            *reg.spans(climate, reg.ZONE_MODE),
            *reg.spans(self.with_feature(FEATURE_HEATING), reg.HEATING_SETPOINT),
            *reg.spans(self.with_feature(FEATURE_COOLING), reg.COOLING_SETPOINT),
            *reg.spans(dehumidified, reg.HUMIDITY_SETPOINT),
            *reg.spans(words, reg.TEMPERATURE_CALL),
            *reg.spans(words, reg.HUMIDITY_CALL),
        ]
        for base in reg.ZONE_ALARMS.values():
            result += reg.spans(words, base)
        if self.schedules:
            result.append((reg.UNIT_STATUS, 4))
        return result

    def program_spans(self) -> list[Span]:
        """The registers with the programs, read only before a check."""
        result: list[Span] = []
        if self.air_units:
            result += [(base, self.air_units) for base in sorted(reg.RENEWAL_DAYS)]
            result += [
                (address, reg.PROGRAMS)
                for slots in (reg.RENEWAL_SLOTS_SUMMER, reg.RENEWAL_SLOTS_WINTER)
                for slot in slots
                for address in slot
            ]
        if zones := self.with_feature(FEATURE_DEHUMIDIFICATION):
            for base in sorted(reg.DEHUMIDIFICATION_DAYS):
                result += reg.spans(zones, base)
            result += [
                (address, reg.PROGRAMS)
                for slot in reg.DEHUMIDIFICATION_SLOTS
                for address in slot
            ]
        return result


@dataclass(frozen=True)
class Label:
    """What a register is, for people."""

    key: str
    zone: str | None = None
    day: int | None = None


@dataclass
class Targets:
    """The registers Home Assistant wants, in the order they are written."""

    values: dict[int, int] = field(default_factory=dict)
    labels: dict[int, Label] = field(default_factory=dict)
    days: set[int] = field(default_factory=set)
    """The ones saying which program runs on which day."""

    def add(self, address: int, value: int, label: Label) -> None:
        """Want a value."""
        self.values[address] = value
        self.labels[address] = label


def build_targets(state: State, plant: Plant) -> Targets:
    """Work out every register from what is wanted.

    Each day has its own program, from Std on Monday to Pg4 on Sunday, and Pg5
    lasts all day for the boost. Switching something off or boosting it only
    moves the days to another program: the hours never change.
    """
    targets = Targets()
    renewal = state.weeks.get(SCHEDULE_RENEWAL) if plant.air_units else None
    dry = state.weeks.get(SCHEDULE_DEHUMIDIFICATION)

    # Hours come first, so no day ever points to a program that is not there yet
    if renewal is not None:
        programs = {**dict(enumerate(renewal)), reg.PROGRAM_BOOST: ALL_DAY}
        # The same hours all year: both seasons are written, always
        for slots in (reg.RENEWAL_SLOTS_SUMMER, reg.RENEWAL_SLOTS_WINTER):
            _add_hours(targets, "renewal_hours", programs, slots)
    if dry is not None and plant.with_feature(FEATURE_DEHUMIDIFICATION):
        _add_hours(
            targets,
            "dehumidification_hours",
            dict(enumerate(dry)),
            reg.DEHUMIDIFICATION_SLOTS,
        )

    for zone in plant.zones:
        if (wanted := state.zones.get(zone.index)) is not None:
            _add_zone(targets, zone, wanted, state.summer)
        if (
            wanted is not None
            and dry is not None
            and FEATURE_DEHUMIDIFICATION in zone.features
        ):
            for day in _WEEK:
                address = reg.DEHUMIDIFICATION_DAYS[day] + zone.index
                program = day if wanted.dehumidify else reg.PROGRAM_OFF
                label = Label("dehumidification_day", zone.name, day)
                targets.add(address, program, label)
                targets.days.add(address)

    if renewal is not None:
        for unit in range(plant.air_units):
            for day in _WEEK:
                address = reg.RENEWAL_DAYS[day] + unit
                if not state.renewal:
                    program = reg.PROGRAM_OFF
                else:
                    program = reg.PROGRAM_BOOST if state.boost else day
                targets.add(address, program, Label("renewal_day", day=day))
                targets.days.add(address)
    return targets


def _add_zone(
    targets: Targets, zone: Zone, wanted: ZoneState, summer: bool | None
) -> None:
    i = zone.index
    if FEATURE_HEATING in zone.features and wanted.heating is not None:
        value = round(wanted.heating * 10)
        targets.add(reg.HEATING_SETPOINT + i, value, Label("heating", zone.name))
    if FEATURE_COOLING in zone.features and wanted.cooling is not None:
        value = round(wanted.cooling * 10)
        targets.add(reg.COOLING_SETPOINT + i, value, Label("cooling", zone.name))
    # One register for both seasons: only the running one has a say
    running = FEATURE_COOLING if summer else FEATURE_HEATING
    if summer is not None and running in zone.features:
        on = wanted.cooling_on if summer else wanted.heating_on
        value = wanted.on_mode if on else reg.ZONE_MODE_OFF
        targets.add(reg.ZONE_MODE + i, value, Label("zone_mode", zone.name))
    if FEATURE_DEHUMIDIFICATION in zone.features and wanted.humidity is not None:
        address = reg.HUMIDITY_SETPOINT + i
        targets.add(address, wanted.humidity, Label("humidity", zone.name))


def _add_hours(
    targets: Targets,
    key: str,
    programs: Mapping[int, Sequence[tuple[int, int]]],
    slots: Sequence[tuple[int, int]],
) -> None:
    for program, blocks in programs.items():
        # The boost program belongs to no day
        label = Label(key, day=program if program in _WEEK else None)
        for (start, end), (start_base, end_base) in zip(
            program_slots(blocks), slots, strict=True
        ):
            targets.add(start_base + program, start, label)
            targets.add(end_base + program, end, label)


def adopt_zone(zone: Zone, snapshot: Snapshot) -> ZoneState:
    """Take a zone as the control unit has it.

    Both seasons start from what the zone is doing now: the control unit has a
    single on and off for the two.
    """
    state = ZoneState()
    i = zone.index
    read = snapshot.registers.get
    # An unused register reads as 0 or as something no room is ever set to
    if (raw := read(reg.HEATING_SETPOINT + i)) is not None and 50 <= raw <= 500:
        state.heating = raw / 10
    if (raw := read(reg.COOLING_SETPOINT + i)) is not None and 50 <= raw <= 500:
        state.cooling = raw / 10
    if (raw := read(reg.HUMIDITY_SETPOINT + i)) is not None and 1 <= raw <= 99:
        state.humidity = raw
    if (mode := read(reg.ZONE_MODE + i)) is not None:
        state.heating_on = state.cooling_on = mode != reg.ZONE_MODE_OFF
        if mode != reg.ZONE_MODE_OFF:
            state.on_mode = mode
    days = [read(base + i) for base in reg.DEHUMIDIFICATION_DAYS]
    state.dehumidify = any(day != reg.PROGRAM_OFF for day in days)
    return state


def fill_zone(zone: Zone, snapshot: Snapshot, state: ZoneState) -> bool:
    """Take the values that were not there yet, and tell if there were any.

    A control unit that is starting may answer before it knows its settings.
    """
    found = adopt_zone(zone, snapshot)
    changed = False
    for key in ("heating", "cooling", "humidity"):
        if getattr(state, key) is None and getattr(found, key) is not None:
            setattr(state, key, getattr(found, key))
            changed = True
    return changed


def adopt_renewal(state: State, snapshot: Snapshot) -> None:
    """Take the air renewal hours the first unit follows in this season."""
    days = _days(snapshot, reg.RENEWAL_DAYS, 0)
    if days is None:
        return
    state.renewal = any(day != reg.PROGRAM_OFF for day in days)
    slots = reg.RENEWAL_SLOTS_SUMMER if snapshot.summer else reg.RENEWAL_SLOTS_WINTER
    state.weeks[SCHEDULE_RENEWAL] = _week(snapshot, days, slots)


def adopt_dehumidification(state: State, plant: Plant, snapshot: Snapshot) -> None:
    """Take the dehumidification hours most zones follow.

    The control unit can have different days for each zone, a schedule is one for
    all: zones that are off do not count, they stay off.
    """
    found = [
        tuple(days)
        for index in plant.with_feature(FEATURE_DEHUMIDIFICATION)
        if (days := _days(snapshot, reg.DEHUMIDIFICATION_DAYS, index)) is not None
    ]
    if not found:
        return
    running = [each for each in found if set(each) != {reg.PROGRAM_OFF}]
    followed = Counter(running or found).most_common(1)[0][0]
    state.weeks[SCHEDULE_DEHUMIDIFICATION] = _week(
        snapshot, followed, reg.DEHUMIDIFICATION_SLOTS
    )


def _days(snapshot: Snapshot, bases: Sequence[int], index: int) -> list[int] | None:
    """The program of each day, or nothing if one is unknown."""
    days = [snapshot.registers.get(base + index) for base in bases]
    return None if None in days else [day for day in days if day is not None]


def _week(
    snapshot: Snapshot, days: Sequence[int], slots: Sequence[tuple[int, int]]
) -> Week:
    """The hours of each day, following its program.

    With everything off there are no hours to follow. The standard program is
    where they are, for when it is switched on again.
    """
    if set(days) == {reg.PROGRAM_OFF}:
        days = [reg.PROGRAM_STANDARD] * 7
    week: Week = []
    for program in days:
        if program == reg.PROGRAM_MANUAL:
            week.append(list(ALL_DAY))
        elif program >= reg.PROGRAMS:
            week.append([])
        else:
            week.append(
                program_blocks(
                    (
                        snapshot.registers.get(start + program) or 0,
                        snapshot.registers.get(end + program) or 0,
                    )
                    for start, end in slots
                )
            )
    return week

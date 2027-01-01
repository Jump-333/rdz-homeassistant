"""Tests for the parts that do not need Home Assistant."""

from datetime import time
import json

import pytest

from custom_components.rdz import registers as reg
from custom_components.rdz.const import (
    FEATURES,
    SCHEDULE_DEHUMIDIFICATION,
    SCHEDULE_RENEWAL,
)
from custom_components.rdz.controller import Snapshot
from custom_components.rdz.journal import Difference, active_alarms, describe_all
from custom_components.rdz.model import (
    Label,
    Plant,
    State,
    Zone,
    adopt_dehumidification,
    adopt_renewal,
    adopt_zone,
    build_targets,
)
from custom_components.rdz.schedules import (
    crowded_days,
    format_week,
    parse_week,
    program_blocks,
    program_slots,
)
from custom_components.rdz.texts import Texts

from .simulator import DEHUMIDIFICATION_DAYS, HOUSE, RENEWAL_DAYS, FakeRdz

KITCHEN = Zone(0, "Kitchen", frozenset(FEATURES), "a")
STUDY = Zone(3, "Study", frozenset(FEATURES), "c")
LAUNDRY = Zone(9, "Laundry", frozenset({"heating", "cooling"}), "b")
PLANT = Plant((KITCHEN, STUDY, LAUNDRY))


@pytest.fixture
def expected_lingering_timers() -> bool:
    """Nothing here runs in Home Assistant."""
    return False


def _texts(language: str) -> Texts:
    with open(f"custom_components/rdz/translations/{language}.json") as file:
        common = json.load(file)["common"]
    return Texts({f"component.rdz.common.{key}": text for key, text in common.items()})


def _block(start: str, end: str) -> dict[str, time]:
    return {
        "from": time.fromisoformat(start),
        "to": time.max if end == "24:00" else time.fromisoformat(end),
    }


def _snapshot(summer: bool = False) -> Snapshot:
    device = FakeRdz()
    return Snapshot({**device.coils, reg.COIL_SEASON: summer}, dict(device.registers))


def _state(snapshot: Snapshot, plant: Plant = PLANT) -> State:
    state = State(summer=snapshot.summer)
    for zone in plant.zones:
        state.zones[zone.index] = adopt_zone(zone, snapshot)
    adopt_renewal(state, snapshot)
    adopt_dehumidification(state, plant, snapshot)
    return state


def test_register_map_matches_the_manual() -> None:
    """Spot checks against the tables printed in the manual."""
    assert reg.RENEWAL_SLOTS_WINTER == ((6509, 6605), (6541, 6637), (6573, 6669))
    assert reg.RENEWAL_SLOTS_SUMMER == ((1508, 1604), (1540, 1636), (1572, 1668))
    assert reg.DEHUMIDIFICATION_SLOTS == ((1492, 1588), (1524, 1620), (1556, 1652))
    assert reg.RENEWAL_DAYS == RENEWAL_DAYS
    assert reg.DEHUMIDIFICATION_DAYS == DEHUMIDIFICATION_DAYS


@pytest.mark.parametrize(
    ("raw", "value"),
    [
        (198, 19.8),
        (0, None),
        (None, None),
        (0xFFFF, None),
        (0xFFCE, -5.0),
        (5000, None),
    ],
)
def test_temperature(raw: int | None, value: float | None) -> None:
    """Missing probes are not a temperature."""
    assert reg.decode_temperature(raw) == value


@pytest.mark.parametrize(
    ("raw", "value"), [(492, 49.2), (49, 49.0), (0, None), (0x7FFF, None), (1200, None)]
)
def test_humidity(raw: int, value: float | None) -> None:
    """Both ways of writing it are understood."""
    assert reg.decode_humidity(raw) == value


def test_spans() -> None:
    """Close zones share a read, far ones do not."""
    assert reg.spans([0, 1, 9], 300) == [(300, 10)]
    assert reg.spans([0, 40], 300) == [(300, 1), (340, 1)]


def test_schedule_to_program() -> None:
    """Blocks become quarters of an hour, Monday first."""
    week = parse_week(
        {
            "monday": [_block("18:00", "22:00"), _block("08:30", "11:00")],
            "tuesday": [_block("08:00", "09:58"), _block("10:00", "11:00")],
            "wednesday": [_block("00:00", "24:00")],
            "thursday": [_block("20:00", "24:00")],
            "friday": [_block("10:00", "10:05")],
        }
    )
    assert week[0] == [(34, 44), (72, 88)]
    assert program_slots(week[0]) == [(34, 44), (72, 88), (0, 0)]
    # They touch once rounded
    assert week[1] == [(32, 44)]
    # The way the last quarter of an hour of the day is covered
    assert program_slots(week[2]) == [(0, 95), (95, 0), (0, 0)]
    assert program_slots(week[3]) == [(80, 95), (95, 0), (0, 0)]
    assert week[4] == []
    assert program_slots(week[6]) == [(0, 0)] * 3
    assert crowded_days(week) == []


@pytest.mark.parametrize(
    "blocks", [[(34, 44), (72, 88)], [(0, 96)], [(80, 96)], [(95, 96)], []]
)
def test_program_there_and_back(blocks: list[tuple[int, int]]) -> None:
    """What is written is what would be read."""
    assert program_blocks(program_slots(blocks)) == blocks
    assert parse_week(format_week([blocks] * 7)) == [blocks] * 7


def test_schedule_with_too_many_blocks() -> None:
    """The first three are kept, and the day is reported."""
    week = parse_week(
        {
            "sunday": [
                _block(f"{hour:02}:00", f"{hour + 1:02}:00") for hour in (1, 4, 7, 10)
            ]
        }
    )
    assert crowded_days(week) == [6]
    assert program_slots(week[6]) == [(4, 8), (16, 20), (28, 32)]


@pytest.mark.parametrize("summer", [False, True])
def test_adopting_changes_nothing(summer: bool) -> None:
    """Zones are wanted as they are, and every day keeps its hours."""
    snapshot = _snapshot(summer)
    state = _state(snapshot)
    targets = build_targets(state, PLANT)
    zones = {
        address: value
        for address, value in targets.values.items()
        if targets.labels[address].zone and address not in targets.days
    }
    assert len(zones) == 3 * 3 + 2
    for address, value in zones.items():
        assert snapshot.registers[address] == value, address

    renewal = state.weeks[SCHEDULE_RENEWAL]
    if summer:
        assert renewal == [[(24, 32)]] * 7
    else:
        assert renewal == [[(28, 36), (72, 84)]] * 5 + [[(36, 48), (64, 96)]] * 2
    assert state.weeks[SCHEDULE_DEHUMIDIFICATION] == [[(40, 56)]] * 5 + [[(36, 80)]] * 2


def test_adopting_zones_that_differ() -> None:
    """Most zones decide the hours, and the ones that are off stay off."""
    plant = Plant(tuple(Zone(i, str(i), frozenset(FEATURES), "x") for i in range(4)))
    snapshot = _snapshot()
    for base in DEHUMIDIFICATION_DAYS:
        snapshot.registers[base] = snapshot.registers[base + 1] = reg.PROGRAM_OFF
        snapshot.registers[base + 2] = snapshot.registers[base + 3] = 2
    state = _state(snapshot, plant)
    assert [state.zones[i].dehumidify for i in range(4)] == [False, False, True, True]
    assert state.weeks[SCHEDULE_DEHUMIDIFICATION] == [[(36, 80)]] * 7


def test_adopting_what_is_off_or_always_on() -> None:
    """Off keeps the standard hours for later, manual is all day."""
    snapshot = _snapshot()
    snapshot.registers[6509], snapshot.registers[6605] = 40, 48
    for base in RENEWAL_DAYS:
        snapshot.registers[base] = reg.PROGRAM_OFF
    state = _state(snapshot)
    assert state.renewal is False
    assert state.weeks[SCHEDULE_RENEWAL] == [[(40, 48)]] * 7
    for base in RENEWAL_DAYS:
        snapshot.registers[base] = reg.PROGRAM_MANUAL
    snapshot.registers[RENEWAL_DAYS[0]] = reg.PROGRAM_OFF
    state = _state(snapshot)
    assert state.renewal is True
    assert state.weeks[SCHEDULE_RENEWAL] == [[]] + [[(0, 96)]] * 6


def test_adopting_keeps_the_mode_the_zone_had() -> None:
    """A zone that only follows its program is not turned into another mode."""
    snapshot = _snapshot()
    snapshot.registers[5301] = 2
    state = _state(snapshot)
    assert build_targets(state, PLANT).values[5301] == 2
    state.zones[0].heating_on = False
    assert build_targets(state, PLANT).values[5301] == 0


def test_mode_follows_the_season() -> None:
    """The register is one: the thermostat of the running season decides."""
    state = _state(_snapshot())
    state.zones[0].heating_on = False
    state.zones[0].cooling_on = True
    assert build_targets(state, PLANT).values[5301] == 0
    state.summer = True
    assert build_targets(state, PLANT).values[5301] == 3
    state.summer = None
    assert 5301 not in build_targets(state, PLANT).values


def test_renewal_programs() -> None:
    """The boost and the switch only move the days between programs."""
    state = _state(_snapshot())
    state.weeks[SCHEDULE_RENEWAL] = [[(34, 44), (72, 88)]] * 7

    def days() -> list[int]:
        values = build_targets(state, PLANT).values
        return [values[address] for address in RENEWAL_DAYS]

    values = build_targets(state, PLANT).values
    assert days() == [0, 1, 2, 3, 4, 5, 6]
    # The same hours in both seasons
    assert values[1508] == values[6509] == 34
    assert values[1604 + 6] == values[6605 + 6] == 44
    # The boost program lasts all day
    assert [values[a + 7] for a in (6509, 6605, 6541, 6637)] == [0, 95, 95, 0]
    state.boost = True
    assert days() == [7] * 7
    state.renewal = False
    assert days() == [9] * 7


def test_dehumidification() -> None:
    """Off means the off program, for that zone only."""
    state = _state(_snapshot())
    state.weeks[SCHEDULE_DEHUMIDIFICATION] = [[(34, 48)]] * 7
    state.zones[3].dehumidify = False
    values = build_targets(state, PLANT).values
    assert [values[a] for a in DEHUMIDIFICATION_DAYS] == [0, 1, 2, 3, 4, 5, 6]
    assert [values[a + 3] for a in DEHUMIDIFICATION_DAYS] == [9] * 7
    assert DEHUMIDIFICATION_DAYS[0] + 9 not in values
    assert values[1492] == 34
    assert values[1588 + 6] == 48


def test_state_survives_json() -> None:
    """What is saved is what is read back."""
    state = _state(_snapshot())
    state.schedule_ids = {SCHEDULE_RENEWAL: "something"}
    assert State.from_dict(json.loads(json.dumps(state.as_dict()))) == state


def test_alarms() -> None:
    """Every alarm says which zone it is about."""
    snapshot = _snapshot()
    texts = _texts("en")
    assert active_alarms(snapshot, PLANT, texts) == []
    snapshot.coils[404] = True
    snapshot.registers[7604] = 1
    snapshot.registers[2920] = 1 << 9
    # A zone nobody added
    snapshot.registers[2916] = 1 << 12
    assert active_alarms(snapshot, PLANT, texts) == [
        "bus",
        "dew point",
        "Laundry: temperature probe",
    ]


def test_words() -> None:
    """Differences read like a sentence, in the language of the house."""
    differences = [
        Difference(Label("heating", "Cucina"), 185, 200),
        Difference(Label("season"), 1, 0),
        Difference(Label("zone_mode", "Sala"), 0, 3),
        Difference(Label("renewal_hours", day=0), 20, 34),
        Difference(Label("renewal_hours", day=0), 30, 44),
    ]
    assert describe_all(_texts("it"), differences) == [
        "Cucina: temperatura invernale 18,5 °C invece di 20,0 °C",
        "stagione estate invece di inverno",
        "Sala: stato spento invece di acceso",
        "orari del rinnovo, lunedì",
    ]
    many = [
        Difference(Label("humidity", ROOM), 40, 50)
        for ROOM in map(str, range(len(HOUSE)))
    ]
    assert describe_all(_texts("en"), many)[-2:] == [
        "4: wanted humidity 40% instead of 50%",
        "and 4 more",
    ]


def test_translations_match() -> None:
    """Every language has every text, with the same placeholders."""

    def flatten(data: dict, prefix: str = "") -> dict[str, str]:
        result = {}
        for key, value in data.items():
            if isinstance(value, dict):
                result |= flatten(value, f"{prefix}{key}.")
            else:
                result[prefix + key] = value
        return result

    texts = {}
    for language in ("en", "it"):
        with open(f"custom_components/rdz/translations/{language}.json") as file:
            texts[language] = flatten(json.load(file))
    assert texts["en"].keys() == texts["it"].keys()
    for key, text in texts["en"].items():
        for name in ("{", "}"):
            assert text.count(name) == texts["it"][key].count(name), key

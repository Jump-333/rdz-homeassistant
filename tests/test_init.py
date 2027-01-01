"""Tests for entities, and for what reaches the control unit."""

import asyncio
from unittest.mock import patch

import pytest

from custom_components.rdz import registers as reg
from custom_components.rdz.const import DOMAIN
from custom_components.rdz.coordinator import SETTLE_SECONDS, SILENCE_SECONDS
from custom_components.rdz.diagnostics import async_get_config_entry_diagnostics
from custom_components.rdz.helper_schedules import ScheduleError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from .common import poll, setup_entry
from .simulator import DEHUMIDIFICATION_DAYS, HOUSE, RENEWAL_DAYS, FakeRdz

HOUR = 3601
PROBED = [zone for zone, values in HOUSE.items() if values[1] != 900]
PROGRAMS = {*range(1484, 1676), *range(6485, 6677), *range(6037, 6485)}
PROGRAMS |= set(range(7365, 7421))


async def call(hass: HomeAssistant, domain: str, service: str, entity: str, **data):
    """Call an action, and let what follows finish."""
    await hass.services.async_call(
        domain, service, {"entity_id": entity, **data}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def edit(hass: HomeAssistant, schedule: str, **days) -> None:
    """Edit a schedule the way the frontend does."""
    collection = hass.data["websocket_api"]["schedule/list"][0].__self__
    items = collection.storage_collection
    item = next(i for i in items.async_items() if i["name"] == schedule)
    changed = {key: value for key, value in item.items() if key != "id"} | days
    await items.async_update_item(item["id"], changed)


def issue(hass: HomeAssistant, key: str) -> ir.IssueEntry | None:
    """An active repair issue."""
    return next(
        (
            found
            for (domain, issue_id), found in ir.async_get(hass).issues.items()
            if domain == DOMAIN and issue_id.startswith(key) and found.active
        ),
        None,
    )


async def test_entities(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Everything is there, and nothing more."""
    entry = await setup_entry(hass, rdz)
    states = {s.entity_id: s for s in hass.states.async_all()}

    kitchen = states["climate.heating_kitchen"]
    assert kitchen.state == "heat"
    assert kitchen.attributes["temperature"] == 20.0
    assert kitchen.attributes["current_temperature"] == 19.4
    assert kitchen.attributes["current_humidity"] == 47.1
    assert kitchen.attributes["hvac_action"] == "heating"
    assert (kitchen.attributes["min_temp"], kitchen.attributes["max_temp"]) == (12, 30)
    # The other season: ready, but it is not what is running
    cooling = states["climate.cooling_kitchen"]
    assert cooling.state == "cool"
    assert cooling.attributes["temperature"] == 26.0
    assert cooling.attributes["hvac_action"] == "idle"
    assert (cooling.attributes["min_temp"], cooling.attributes["max_temp"]) == (14, 30)
    assert states["climate.heating_bedroom"].state == "off"
    assert states["climate.heating_bedroom"].attributes["hvac_action"] == "off"
    assert states["climate.heating_study"].attributes["hvac_action"] == "idle"
    assert states["climate.heating_laundry"].attributes["hvac_action"] == "heating"

    dehumidifier = states["humidifier.dehumidification_kitchen"]
    assert dehumidifier.state == "on"
    assert dehumidifier.attributes["humidity"] == 55
    assert dehumidifier.attributes["current_humidity"] == 47.1
    assert dehumidifier.attributes["action"] == "idle"
    assert "humidifier.dehumidification_bathroom" not in states
    assert "sensor.humidity_bathroom" not in states

    assert states["sensor.temperature_kitchen"].state == "19.4"
    assert states["sensor.humidity_kitchen"].state == "47.1"
    assert states["sensor.rdz_supply_temperature"].state == "31.2"
    assert states["sensor.rdz_calculated_supply_temperature"].state == "34.0"
    assert states["sensor.rdz_mixing_valve"].state == "65.0"
    assert states["select.rdz_season"].state == "winter"
    assert states["switch.rdz_system"].state == "on"
    assert states["switch.rdz_connection"].state == "on"
    assert states["switch.rdz_air_renewal"].state == "on"
    assert states["switch.rdz_boost"].state == "off"
    assert states["binary_sensor.rdz_air_renewal_running"].state == "on"
    assert states["binary_sensor.rdz_ventilation_running"].state == "off"
    assert states["binary_sensor.rdz_pump"].state == "on"
    assert states["binary_sensor.rdz_communication"].state == "on"
    assert states["binary_sensor.rdz_alarm"].state == "off"
    assert states["binary_sensor.rdz_values_out_of_sync"].state == "off"
    assert "button.rdz_realign_now" in states
    assert "schedule.air_renewal_schedule" in states
    assert "schedule.dehumidification_schedule" in states
    # 17 for the control unit, 2 schedules, 3 for a zone, 2 more with humidity
    assert len(states) == 17 + 2 + 9 * 3 + 6 * 2

    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert len(devices) == 10


async def test_adding_changes_nothing_in_the_house(
    hass: HomeAssistant, rdz: FakeRdz
) -> None:
    """Only programs are written, and they say the same hours as before."""
    await setup_entry(hass, rdz)
    assert rdz.writes
    assert {address for address, _ in rdz.writes} <= PROGRAMS
    assert [rdz.registers[a] for a in RENEWAL_DAYS] == list(range(7))
    # Monday and Sunday, in winter and in summer
    for start, end in ((6509, 6605), (1508, 1604)):
        assert (rdz.registers[start], rdz.registers[end]) == (28, 36)
        assert (rdz.registers[start + 6], rdz.registers[end + 6]) == (36, 48)
    # The laundry has no dehumidification: it is left alone
    assert [rdz.registers[a + 6] for a in DEHUMIDIFICATION_DAYS] == list(range(7))
    assert [rdz.registers[a + 9] for a in DEHUMIDIFICATION_DAYS] == [1] * 5 + [2] * 2
    assert issue(hass, "") is None


async def test_italian_names(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Entity IDs are in the language of the house, and never say a room twice."""
    hass.config.language = "it"
    areas = ar.async_get(hass)
    bedroom = areas.async_create("Bedroom")
    await setup_entry(hass, rdz)
    assert set(hass.states.async_entity_ids()) >= {
        "climate.riscaldamento_bedroom",
        "climate.raffreddamento_bedroom",
        "humidifier.deumidificazione_bedroom",
        "sensor.temperatura_bedroom",
        "sensor.umidita_bedroom",
        "schedule.orario_rinnovo_aria",
        "schedule.orario_deumidificazione",
        "switch.rdz_connessione",
        "switch.rdz_impianto",
        "switch.rdz_rinnovo",
        "switch.rdz_boost",
        "select.rdz_stagione",
        "sensor.rdz_temperatura_di_mandata",
        "sensor.rdz_temperatura_di_mandata_calcolata",
        "sensor.rdz_miscelatrice",
        "binary_sensor.rdz_allarme",
        "binary_sensor.rdz_comunicazione",
        "binary_sensor.rdz_valori_non_allineati",
        "binary_sensor.rdz_rinnovo_in_funzione",
        "binary_sensor.rdz_ventilazione_in_funzione",
        "binary_sensor.rdz_deumidificazione_in_funzione",
        "binary_sensor.rdz_integrazione_in_funzione",
        "binary_sensor.rdz_pompa",
        "button.rdz_riallinea_ora",
    }
    entity = er.async_get(hass).async_get("climate.riscaldamento_bedroom")
    device = dr.async_get(hass).async_get(entity.device_id)
    assert device.area_id == bedroom.id
    assert [area.name for area in areas.async_list_areas()] == ["Bedroom"]


async def test_thermostat(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Only the register that changes is written."""
    await setup_entry(hass, rdz)
    rdz.writes.clear()
    entity = "climate.heating_living_room"
    await call(hass, "climate", "set_temperature", entity, temperature=20.5)
    assert rdz.writes == [(301, 205)]
    assert hass.states.get(entity).attributes["temperature"] == 20.5
    await call(hass, "climate", "turn_off", entity)
    assert rdz.writes[1:] == [(5302, 0)]
    assert hass.states.get(entity).state == "off"
    await call(hass, "climate", "set_hvac_mode", entity, hvac_mode="heat")
    assert rdz.writes[2:] == [(5302, 3)]
    # The thermostat of the other season waits for its turn
    entity = "climate.cooling_living_room"
    await call(hass, "climate", "turn_off", entity)
    assert rdz.writes[3:] == []
    await call(hass, "climate", "set_temperature", entity, temperature=25)
    assert rdz.writes[3:] == [(365, 250)]
    with pytest.raises(ServiceValidationError):
        await call(hass, "climate", "set_temperature", entity, temperature=13)


async def test_dehumidifier(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Switching it off really switches it off, and back as it was."""
    await setup_entry(hass, rdz)
    rdz.writes.clear()
    entity = "humidifier.dehumidification_living_room"
    await call(hass, "humidifier", "set_humidity", entity, humidity=60)
    assert rdz.writes == [(429, 60)]
    await call(hass, "humidifier", "turn_off", entity)
    assert [rdz.registers[a + 1] for a in DEHUMIDIFICATION_DAYS] == [9] * 7
    assert [rdz.registers[a] for a in DEHUMIDIFICATION_DAYS] == list(range(7))
    assert hass.states.get(entity).attributes["action"] == "off"
    await call(hass, "humidifier", "turn_on", entity)
    assert [rdz.registers[a + 1] for a in DEHUMIDIFICATION_DAYS] == list(range(7))


async def test_renewal_and_boost(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """The boost is a plain switch: it stays on until switched off."""
    await setup_entry(hass, rdz)

    def days() -> list[int]:
        return [rdz.registers[address] for address in RENEWAL_DAYS]

    assert [rdz.registers[a + 7] for a in (6509, 6605, 6541, 6637)] == [0, 95, 95, 0]
    assert [rdz.registers[a + 7] for a in (1508, 1604, 1540, 1636)] == [0, 95, 95, 0]
    await call(hass, "switch", "turn_on", "switch.rdz_boost")
    assert days() == [7] * 7
    await call(hass, "switch", "turn_off", "switch.rdz_air_renewal")
    assert days() == [9] * 7
    await call(hass, "switch", "turn_on", "switch.rdz_air_renewal")
    assert days() == [7] * 7
    await call(hass, "switch", "turn_off", "switch.rdz_boost")
    assert days() == list(range(7))


async def test_schedules_are_made_and_followed(
    hass: HomeAssistant, rdz: FakeRdz
) -> None:
    """The hours found become helpers, and editing one reaches the control unit."""
    entry = await setup_entry(hass, rdz)
    answer = await hass.services.async_call(
        "schedule",
        "get_schedule",
        {"entity_id": "schedule.air_renewal_schedule"},
        blocking=True,
        return_response=True,
    )
    week = answer["schedule.air_renewal_schedule"]
    assert [str(block["from"]) for block in week["monday"]] == ["07:00:00", "18:00:00"]
    assert str(week["sunday"][1]["from"]) == "16:00:00"
    # On the page of the control unit
    registry = er.async_get(hass)
    hub_id = registry.async_get("switch.rdz_connection").device_id
    for entity_id in (
        "schedule.air_renewal_schedule",
        "schedule.dehumidification_schedule",
    ):
        assert registry.async_get(entity_id).device_id == hub_id

    rdz.writes.clear()
    await edit(
        hass,
        "Air renewal schedule",
        monday=[{"from": "09:00:00", "to": "24:00:00"}],
    )
    await poll(hass, entry)
    assert sorted(rdz.writes) == sorted(
        [(6509, 36), (6605, 95), (6541, 95), (6637, 0)]
        + [(1508, 36), (1604, 95), (1540, 95), (1636, 0)]
    )
    # Renamed, it is still the same schedule
    registry.async_update_entity(
        "schedule.air_renewal_schedule", new_entity_id="schedule.fresh_air"
    )
    await edit(hass, "Air renewal schedule", monday=[])
    await poll(hass, entry)
    assert rdz.registers[6509] == rdz.registers[6605] == 0


async def test_deleted_schedule_comes_back(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """The control unit needs hours: the last ones are kept."""
    entry = await setup_entry(hass, rdz)
    rdz.writes.clear()
    collection = hass.data["websocket_api"]["schedule/list"][0].__self__
    items = collection.storage_collection
    await items.async_delete_item(entry.runtime_data.state.schedule_ids["renewal"])
    assert hass.states.get("schedule.air_renewal_schedule") is None
    await poll(hass, entry)
    assert hass.states.get("schedule.air_renewal_schedule")
    assert len(items.async_items()) == 2
    assert rdz.writes == []


async def test_crowded_schedule(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """More blocks than a program holds are reported, and then not any more."""
    entry = await setup_entry(hass, rdz)
    blocks = [{"from": f"0{h}:00:00", "to": f"0{h}:30:00"} for h in range(5)]
    await edit(hass, "Dehumidification schedule", friday=blocks)
    await poll(hass, entry)
    assert issue(hass, "schedule_crowded_dehumidification")
    await edit(hass, "Dehumidification schedule", friday=blocks[:3])
    await poll(hass, entry)
    assert issue(hass, "schedule_crowded") is None


async def test_schedules_out_of_reach(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """If Home Assistant changes inside, the rest keeps working."""
    with patch(
        "custom_components.rdz.helper_schedules._collection", side_effect=ScheduleError
    ):
        entry = await setup_entry(hass, rdz)
        assert entry.state is ConfigEntryState.LOADED
        assert issue(hass, "schedule_failed_renewal")
        assert hass.states.get("climate.heating_kitchen").state == "heat"
        assert [rdz.registers[a] for a in RENEWAL_DAYS] == list(range(7))
    await poll(hass, entry)
    assert issue(hass, "schedule_failed") is None
    assert hass.states.get("schedule.air_renewal_schedule")


async def test_connection_off_writes_nothing(
    hass: HomeAssistant, rdz: FakeRdz, clock: list[float]
) -> None:
    """The one rule: with the connection off, not a single write."""
    entry = await setup_entry(hass, rdz)
    await call(hass, "switch", "turn_off", "switch.rdz_connection")
    rdz.writes.clear()
    room = "climate.heating_living_room"
    dry = "humidifier.dehumidification_living_room"
    await call(hass, "climate", "set_temperature", room, temperature=22)
    await call(hass, "climate", "turn_off", "climate.heating_kitchen")
    await call(hass, "humidifier", "set_humidity", dry, humidity=60)
    await call(hass, "switch", "turn_on", "switch.rdz_boost")
    await edit(hass, "Air renewal schedule", monday=[])
    for entity, domain, service, data in (
        ("switch.rdz_system", "switch", "turn_off", {}),
        ("select.rdz_season", "select", "select_option", {"option": "summer"}),
        ("button.rdz_realign_now", "button", "press", {}),
    ):
        with pytest.raises(HomeAssistantError):
            await call(hass, domain, service, entity, **data)
    rdz.coils[reg.COIL_SEASON] = True
    rdz.registers[300] = 180
    for _ in range(4):
        clock[0] += HOUR
        await poll(hass, entry)
    assert rdz.writes == []
    assert issue(hass, "values_rejected") is None
    rdz.coils[reg.COIL_SEASON] = False
    # Reading goes on, and what was asked is remembered
    rdz.registers[2701] = 213
    await poll(hass, entry)
    state = hass.states.get(room)
    assert state.attributes["current_temperature"] == 21.3
    assert state.attributes["temperature"] == 22

    # Still nothing after a restart
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("switch.rdz_connection").state == "off"
    assert rdz.writes == []

    await call(hass, "switch", "turn_on", "switch.rdz_connection")
    assert rdz.registers[300] == 200
    assert rdz.registers[301] == 220
    assert rdz.registers[5301] == 0
    assert rdz.registers[429] == 60
    assert rdz.registers[7373] == 7
    assert rdz.registers[6509] == 0


async def _start_resend(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Get a long resend going, on a slow line."""
    await call(hass, "switch", "turn_off", "switch.rdz_connection")
    rdz.writes.clear()
    rdz.delay = 0.01
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.rdz_connection"}, blocking=True
    )
    while len(rdz.writes) < 5:
        await asyncio.sleep(0.01)


async def test_connection_off_stops_halfway(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Switching the connection off stops what is being sent."""
    await setup_entry(hass, rdz)
    await _start_resend(hass, rdz)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.rdz_connection"}, blocking=True
    )
    written = len(rdz.writes)
    await hass.async_block_till_done(wait_background_tasks=True)
    # The one on the line can still get there
    assert len(rdz.writes) <= written + 1


async def test_user_goes_first(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """A change does not wait for the end of a full resend."""
    await setup_entry(hass, rdz)
    await _start_resend(hass, rdz)
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.heating_laundry", "temperature": 23},
        blocking=True,
    )
    position = len(rdz.writes)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (309, 230) in rdz.writes[: position + 3]
    assert len(rdz.writes) > position + 20
    assert rdz.registers[309] == 230


async def test_power_and_season(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Both wait for the control unit to say it did it."""
    entry = await setup_entry(hass, rdz)
    rdz.writes.clear()
    await call(hass, "switch", "turn_off", "switch.rdz_system")
    assert rdz.writes == [(3, 0)]
    assert hass.states.get("switch.rdz_system").state == "off"
    await call(hass, "switch", "turn_on", "switch.rdz_system")
    assert hass.states.get("switch.rdz_system").state == "on"

    await call(hass, "climate", "turn_off", "climate.cooling_living_room")
    rdz.writes.clear()
    season = "select.rdz_season"
    await call(hass, "select", "select_option", season, option="summer")
    assert hass.states.get(season).state == "summer"
    assert rdz.writes[0] == (2, 1)
    # Everything is sent again, and the thermostats for cooling take over
    assert len(rdz.writes) > 50
    assert rdz.registers[5302] == 0
    cooling = hass.states.get("climate.cooling_kitchen")
    assert cooling.attributes["hvac_action"] == "cooling"
    heating = hass.states.get("climate.heating_kitchen")
    assert heating.attributes["hvac_action"] == "idle"
    rdz.registers[2896] = 1
    await poll(hass, entry)
    state = hass.states.get("humidifier.dehumidification_kitchen")
    assert state.attributes["action"] == "drying"


async def test_command_not_confirmed(
    hass: HomeAssistant, rdz: FakeRdz, clock: list[float]
) -> None:
    """It is told, and tried again at the next check."""
    entry = await setup_entry(hass, rdz)
    rdz.ignored_coils = {2}
    season = "select.rdz_season"
    with pytest.raises(HomeAssistantError):
        await call(hass, "select", "select_option", season, option="summer")
    assert hass.states.get(season).state == "winter"
    rdz.ignored_coils = set()
    clock[0] += HOUR
    await poll(hass, entry)
    await poll(hass, entry)
    assert hass.states.get(season).state == "summer"


async def test_changes_on_the_panel_are_undone(
    hass: HomeAssistant, rdz: FakeRdz, clock: list[float]
) -> None:
    """Home Assistant is in charge, without hurry."""
    entry = await setup_entry(hass, rdz)
    rdz.writes.clear()
    rdz.registers[300] = 180
    rdz.registers[7373] = 5
    rdz.registers[6509] = 0
    rdz.coils[2] = True
    rdz.coils[3] = rdz.coils[100] = False
    await poll(hass, entry)
    clock[0] += 1800
    await poll(hass, entry)
    assert rdz.writes == []
    # The thermostat shows what is wanted, the season what is really on
    kitchen = hass.states.get("climate.heating_kitchen")
    assert kitchen.attributes["temperature"] == 20
    assert hass.states.get("select.rdz_season").state == "summer"
    assert hass.states.get("switch.rdz_system").state == "off"

    clock[0] += 1801
    await poll(hass, entry)
    assert rdz.writes[:2] == [(2, 0), (3, 1)]
    assert rdz.registers[300] == 200
    assert rdz.registers[7373] == 0
    assert rdz.registers[6509] == 28
    # The differences, and the program of every day
    days = {*RENEWAL_DAYS}
    days |= {base + zone for base in DEHUMIDIFICATION_DAYS for zone in PROBED}
    assert {address for address, _ in rdz.writes} == days | {2, 3, 300, 6509}
    await poll(hass, entry)
    assert hass.states.get("select.rdz_season").state == "winter"
    assert hass.states.get("switch.rdz_system").state == "on"
    # Once is no reason to worry
    assert hass.states.get("binary_sensor.rdz_values_out_of_sync").state == "off"


@pytest.mark.parametrize("silent", [False, True])
async def test_value_that_does_not_stick(
    hass: HomeAssistant, rdz: FakeRdz, clock: list[float], silent: bool
) -> None:
    """A value is reported if it is refused, or forgotten again and again."""
    if silent:
        rdz.forgotten = {301}
    else:
        rdz.refused_values = {120}
    entry = await setup_entry(hass, rdz)
    room = "climate.heating_living_room"
    await call(hass, "climate", "set_temperature", room, temperature=12)
    for _ in range(2 if silent else 0):
        assert issue(hass, "values_rejected") is None
        clock[0] += HOUR
        await poll(hass, entry)
        await poll(hass, entry)
    found = issue(hass, "values_rejected")
    words = "Living room: winter temperature 21.0 °C instead of 12.0 °C"
    assert found.translation_placeholders["values"] == f"- {words}"
    state = hass.states.get("binary_sensor.rdz_values_out_of_sync")
    assert state.state == "on"
    assert state.attributes["values"] == [words]
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["differences"]["301"] == {
        "what": "heating",
        "read": 210,
        "wanted": 120,
        "checks_in_a_row": 2,
    }

    # A value it likes ends it
    rdz.forgotten = set()
    await call(hass, "climate", "set_temperature", room, temperature=19)
    assert issue(hass, "values_rejected") is None
    state = hass.states.get("binary_sensor.rdz_values_out_of_sync")
    assert state.state == "off"


async def test_lost_and_back(
    hass: HomeAssistant, rdz: FakeRdz, clock: list[float]
) -> None:
    """After a restart of the control unit everything is sent again."""
    entry = await setup_entry(hass, rdz)
    rdz.writes.clear()
    rdz.silent = True
    await poll(hass, entry)
    assert hass.states.get("climate.heating_kitchen").state == "unavailable"
    assert hass.states.get("binary_sensor.rdz_communication").state == "off"
    assert hass.states.get("switch.rdz_connection").state == "on"
    assert issue(hass, "not_answering") is None
    clock[0] += SILENCE_SECONDS
    await poll(hass, entry)
    assert issue(hass, "not_answering")

    # It restarts, and forgets
    rdz.silent = False
    for zone in HOUSE:
        rdz.registers[300 + zone] = 150
    await poll(hass, entry)
    assert hass.states.get("binary_sensor.rdz_communication").state == "on"
    assert issue(hass, "not_answering") is None
    assert rdz.writes == []
    clock[0] += SETTLE_SECONDS
    await poll(hass, entry)
    assert [rdz.registers[300 + zone] for zone in HOUSE] == [
        values[2] for values in HOUSE.values()
    ]
    assert len(rdz.writes) > 150

    # Losing them again and again when it restarts is not refusing them
    for _ in range(3):
        rdz.silent = True
        await poll(hass, entry)
        rdz.silent = False
        rdz.registers[300] = 150
        await poll(hass, entry)
        clock[0] += SETTLE_SECONDS
        await poll(hass, entry)
        await poll(hass, entry)
        assert rdz.registers[300] == 200
    assert issue(hass, "values_rejected") is None


async def test_restart_of_home_assistant(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """What was wanted is remembered, whatever happened meanwhile."""
    entry = await setup_entry(hass, rdz)
    entity = "climate.cooling_living_room"
    await call(hass, "climate", "set_temperature", entity, temperature=24)
    await call(hass, "switch", "turn_on", "switch.rdz_boost")
    await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    rdz.registers[365] = 270
    rdz.coils[2] = True
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("switch.rdz_boost").state == "on"
    assert rdz.registers[365] == 240
    assert rdz.coils[2] is False
    assert len([e for e in hass.states.async_entity_ids("schedule")]) == 2


async def test_realign_button(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """No need to wait for the next check."""
    await setup_entry(hass, rdz)
    rdz.registers[300] = 180
    rdz.writes.clear()
    await call(hass, "button", "press", "button.rdz_realign_now")
    assert rdz.registers[300] == 200
    assert len(rdz.writes) > 150


async def test_alarm(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """One entity, with the list of what is wrong."""
    entry = await setup_entry(hass, rdz)
    rdz.coils[404] = True
    rdz.registers[2920] = 0b10
    await poll(hass, entry)
    state = hass.states.get("binary_sensor.rdz_alarm")
    assert state.state == "on"
    assert state.attributes["alarms"] == ["bus", "Living room: temperature probe"]


async def test_other_firmwares(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Only the functions of the manual, and a register that is not there."""
    rdz.single_writes = False
    del rdz.registers[2658]
    del rdz.registers[7704]
    entry = await setup_entry(hass, rdz)
    state = hass.states.get("sensor.rdz_calculated_supply_temperature")
    assert state.state == "unknown"
    assert hass.states.get("sensor.humidity_study").state == "unknown"
    assert hass.states.get("sensor.humidity_kitchen").state == "47.1"
    rdz.writes.clear()
    room = "climate.heating_living_room"
    await call(hass, "climate", "set_temperature", room, temperature=20.5)
    await call(hass, "switch", "turn_off", "switch.rdz_system")
    assert rdz.writes == [(301, 205), (3, 0)]
    # What is refused is not asked again and again
    rdz.requests.clear()
    await poll(hass, entry)
    assert (3, 7701, 7) not in rdz.requests


async def test_several_systems(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Systems get a number, units share the switches."""
    rdz.registers[2651] = 350
    rdz.registers[7603] = 0b10
    await setup_entry(hass, rdz, systems=2, air_units=2)
    assert hass.states.get("sensor.rdz_supply_temperature_2").state == "35.0"
    assert hass.states.get("binary_sensor.rdz_alarm").attributes["alarms"] == [
        "frost protection 2"
    ]
    await call(hass, "switch", "turn_on", "switch.rdz_boost")
    assert [rdz.registers[a + 1] for a in RENEWAL_DAYS] == [7] * 7


async def test_heating_only(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """A house without air handling gets nothing for it, and nothing is written."""
    entry = await setup_entry(hass, rdz, zones=[4], air_units=0)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("switch.rdz_boost") is None
    assert hass.states.get("binary_sensor.rdz_air_renewal_running") is None
    assert not hass.states.async_entity_ids("schedule")
    assert not any(address in PROGRAMS for _, address, _ in rdz.requests)
    assert rdz.writes == []


async def test_not_there_at_startup(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Home Assistant keeps trying, and the diagnostics say why."""
    rdz.silent = True
    entry = await setup_entry(hass, rdz)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["error"] == "no_answer"
    assert diagnostics["entry"]["host"] == "**REDACTED**"


async def test_also_in_yaml(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Two connections to the same control unit are reported."""
    assert await async_setup_component(
        hass,
        "modbus",
        {
            "modbus": {
                "name": "old",
                "type": "tcp",
                "host": "127.0.0.1",
                "port": rdz.port,
                "sensors": [{"name": "Old", "address": 2700, "slave": 1}],
            }
        },
    )
    entry = await setup_entry(hass, rdz)
    assert issue(hass, "yaml_conflict").translation_placeholders == {"hub": "old"}
    assert (await async_get_config_entry_diagnostics(hass, entry))["also_in_yaml"]


async def test_removal(hass: HomeAssistant, rdz: FakeRdz, hass_storage) -> None:
    """Nothing is left behind."""
    entry = await setup_entry(hass, rdz)
    key = f"{DOMAIN}.{entry.entry_id}"
    assert key in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage
    assert not er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert not hass.states.async_entity_ids("schedule")


async def test_added_while_starting(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Settings that come later are taken then, and never written as they are not."""
    rdz.registers[300] = 0
    del rdz.registers[5302]
    entry = await setup_entry(hass, rdz)
    entity = "climate.heating_kitchen"
    assert hass.states.get(entity).attributes["temperature"] is None
    rdz.registers[300] = 210
    await poll(hass, entry)
    assert hass.states.get(entity).attributes["temperature"] == 21
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert rdz.registers[300] == 210
    assert 5302 not in {address for address, _ in rdz.writes}

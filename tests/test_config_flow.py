"""Tests for the config, options, reconfigure and zone flows."""

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.rdz.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar
from homeassistant.setup import async_setup_component

from .common import ROOMS, poll, setup_entry
from .simulator import HOUSE, FakeRdz

SETTINGS = {
    "systems": 1,
    "air_units": 1,
    "advanced": {
        "resync_minutes": 60,
        "scan_interval": 30,
        "temperature_step": "0.5",
    },
}


def defaults(result) -> dict:
    """What the form is filled with."""
    return {
        str(key): key.default()
        for key in result["data_schema"].schema
        if callable(key.default)
    }


async def start(hass: HomeAssistant, step: str):
    """Open the flow and choose how to connect."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def connect(hass: HomeAssistant, port: int, **extra):
    """Fill the network form."""
    result = await start(hass, "network")
    assert result["type"] is FlowResultType.FORM
    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "127.0.0.1", "port": port, "unit_id": 1, "protocol": "auto", **extra},
    )


@pytest.mark.parametrize("rtu", [False, True])
@pytest.mark.parametrize("max_count", [125, 1])
async def test_whole_flow(
    hass: HomeAssistant, rdz: FakeRdz, rtu: bool, max_count: int
) -> None:
    """The framing is found alone, the zones come from the control unit."""
    rdz.rtu = rtu
    rdz.max_count = max_count
    hass.config.language = "it"
    ar.async_get(hass).async_create("Kitchen")
    result = await connect(hass, rdz.port)
    assert result["step_id"] == "zones", result
    assert defaults(result)["zones"] == [str(zone + 1) for zone in HOUSE]
    options = next(iter(result["data_schema"].schema.values())).config["options"]
    assert options[0]["label"] == "Zona 1 (19,4 °C, 47%)"
    assert options[4]["label"] == "Zona 5 (21,9 °C)"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"zones": []}
    )
    assert result["errors"] == {"zones": "no_zones"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"zones": ["1", "5", "10"]}
    )
    assert result["step_id"] == "names"
    assert "**Zona 1**: 19,4 °C, 47%" in result["description_placeholders"]["zones"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"zone_1": "Kitchen", "zone_5": "kitchen"}
    )
    assert result["errors"] == {"zone_5": "duplicate_name"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"zone_1": "Kitchen", "zone_5": "Bathroom"}
    )
    assert result["step_id"] == "functions"
    assert defaults(result) == {
        "heating": ["1", "5", "10"],
        "cooling": ["1", "5", "10"],
        "dehumidification": ["1"],
        "humidity": ["1"],
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "heating": ["1", "5", "10"],
            "cooling": ["1"],
            "dehumidification": ["1"],
            "humidity": [],
        },
    )
    assert result["step_id"] == "settings"
    assert defaults(result)["systems"] == 1
    assert defaults(result)["air_units"] == 1
    assert rdz.writes == []

    result = await hass.config_entries.flow.async_configure(result["flow_id"], SETTINGS)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.title == "RDZ"
    assert entry.data == {
        "host": "127.0.0.1",
        "port": rdz.port,
        "unit_id": 1,
        "protocol": "rtu_tcp" if rtu else "tcp",
        "block_size": 1 if max_count == 1 else 16,
    }
    assert entry.options["resync_minutes"] == 60
    assert "advanced" not in entry.options
    zones = {s.title: dict(s.data) for s in entry.subentries.values()}
    assert zones == {
        "Kitchen": {
            "zone": 1,
            "features": ["heating", "cooling", "dehumidification"],
        },
        "Bathroom": {"zone": 5, "features": ["heating"]},
        "Zona 10": {"zone": 10, "features": ["heating"]},
    }
    assert entry.state is ConfigEntryState.LOADED
    # Adding it only writes the hours it already had
    assert not any(address < 1484 or address > 7420 for address, _ in rdz.writes)
    await hass.config_entries.async_unload(entry.entry_id)


async def test_nobody_listens(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """A wrong address is told, and can be corrected."""
    port = rdz.port
    await rdz.stop()
    result = await connect(hass, port)
    assert result["errors"] == {"base": "cannot_connect"}
    await rdz.start(port)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "127.0.0.1", "port": port, "unit_id": 1, "protocol": "tcp"},
    )
    assert result["step_id"] == "zones"


async def test_wrong_unit(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """The converter is there, the control unit does not answer to that ID."""
    result = await connect(hass, rdz.port, unit_id=7)
    assert result["errors"] == {"base": "no_answer"}


async def test_not_rdz(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Another Modbus device is not taken for a control unit."""
    rdz.coils.clear()
    result = await connect(hass, rdz.port)
    assert result["errors"] == {"base": "not_rdz"}


async def test_already_configured(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """The same control unit cannot be added twice."""
    await setup_entry(hass, rdz)
    result = await connect(hass, rdz.port)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """The entry moves, also with a converter that takes one connection."""
    rdz.single_client = True
    entry = await setup_entry(hass, rdz)
    zones = dict(entry.subentries)

    async def reconfigure(port: int):
        result = await entry.start_reconfigure_flow(hass)
        assert result["type"] is FlowResultType.MENU
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "network"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"host": "127.0.0.1", "port": port, "unit_id": 1, "protocol": "auto"},
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        return result

    # A mistake leaves everything as it was
    other = FakeRdz(rtu=True)
    port = await other.start()
    await other.stop()
    result = await reconfigure(port)
    assert result["errors"] == {"base": "cannot_connect"}
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data["port"] == rdz.port

    # The same address again
    result = await reconfigure(rdz.port)
    assert result["reason"] == "reconfigure_successful"

    await other.start(port)
    result = await reconfigure(port)
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["port"] == port
    assert entry.data["protocol"] == "rtu_tcp"
    assert entry.subentries == zones
    assert entry.state is ConfigEntryState.LOADED
    await hass.config_entries.async_unload(entry.entry_id)
    await other.stop()


async def _open_options(hass: HomeAssistant, entry, step: str):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def test_options(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """The settings can change."""
    entry = await setup_entry(hass, rdz)
    result = await _open_options(hass, entry, "settings")
    assert result["type"] is FlowResultType.FORM
    changed = SETTINGS | {"air_units": 0}
    changed["advanced"] = SETTINGS["advanced"] | {"resync_minutes": 30}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], changed
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.runtime_data.settings.resync == 1800
    assert hass.states.get("switch.rdz_boost") is None


async def _report(hass: HomeAssistant, entry) -> str:
    result = await _open_options(hass, entry, "diagnosis")
    report = result["description_placeholders"]["report"]
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.MENU
    return report


async def test_diagnosis(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """The page tells what works, what does not and what happened."""
    entry = await setup_entry(hass, rdz)
    report = await _report(hass, entry)
    assert report.startswith("**No problems found**")
    assert "values checked match" in report
    assert 'Created the schedule "Air renewal schedule"' in report

    rdz.registers[300] = 180
    rdz.registers[2703] = 0
    rdz.coils[404] = True
    await poll(hass, entry)
    report = await _report(hass, entry)
    assert "Zones without a temperature: Study" in report
    assert "Alarms of the control unit: bus" in report
    assert "Kitchen: winter temperature 18.0 °C instead of 20.0 °C" in report

    rdz.silent = True
    report = await _report(hass, entry)
    assert "but RDZ does not answer" in report
    # What was read before says nothing about now
    assert "instead of" not in report
    assert "values checked match" not in report

    await rdz.stop()
    assert "does not accept the connection" in await _report(hass, entry)


async def test_diagnosis_without_a_connection(
    hass: HomeAssistant, rdz: FakeRdz
) -> None:
    """It is needed most when the integration did not even start."""
    port = rdz.port
    await rdz.stop()
    entry = await setup_entry(hass, rdz)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "does not accept the connection" in await _report(hass, entry)
    await rdz.start(port)
    assert "RDZ answers now" in await _report(hass, entry)


async def test_already_in_yaml(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """The connection in YAML has to go first, and the form says which."""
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
    result = await connect(hass, rdz.port)
    assert result["errors"] == {"base": "yaml_conflict"}
    assert result["description_placeholders"] == {"hub": "old"}


async def test_add_and_change_a_zone(hass: HomeAssistant, rdz: FakeRdz) -> None:
    """Zones come and go without setting everything up again."""
    entry: MockConfigEntry = await setup_entry(hass, rdz, zones=[0, 1])
    key = (entry.entry_id, "zone")
    result = await hass.config_entries.subentries.async_init(
        key, context={"source": SOURCE_USER}
    )
    options = next(iter(result["data_schema"].schema.values())).config["options"]
    assert len(options) == 62
    assert options[0]["value"] == "3"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"zone": "3"}
    )
    assert result["step_id"] == "details"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": ROOMS[0], "features": ["heating"]}
    )
    assert result["errors"] == {"name": "duplicate_name"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Guest room", "features": ["heating", "cooling"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("climate.heating_guest_room").state == "off"
    assert hass.states.get("climate.cooling_guest_room").attributes["temperature"] == 25

    subentry = next(s for s in entry.subentries.values() if s.title == "Guest room")
    result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Guest room", "features": ["heating"]}
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("climate.heating_guest_room")
    assert hass.states.get("climate.cooling_guest_room") is None

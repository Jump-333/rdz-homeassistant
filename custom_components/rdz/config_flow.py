"""Config flow: find the control unit, name its zones, say what they do."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from modbus_connection import (
    ModbusError,
)
import probatio

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryData,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_DEVICE, CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    SerialPortSelector,
    TextSelector,
)

from .const import (
    CONF_ADVANCED,
    CONF_AIR_UNITS,
    CONF_BAUDRATE,
    CONF_BLOCK_SIZE,
    CONF_FEATURES,
    CONF_PROTOCOL,
    CONF_RESYNC_MINUTES,
    CONF_SCAN_INTERVAL,
    CONF_SYSTEMS,
    CONF_TEMPERATURE_STEP,
    CONF_UNIT_ID,
    CONF_ZONE,
    CONF_ZONES,
    DEFAULT_BAUDRATE,
    DEFAULT_PORT,
    DEFAULT_RESYNC_MINUTES,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TEMPERATURE_STEP,
    DEFAULT_UNIT_ID,
    DOMAIN,
    FEATURE_COOLING,
    FEATURE_DEHUMIDIFICATION,
    FEATURE_HEATING,
    FEATURE_HUMIDITY,
    FEATURES,
    PROTOCOL_AUTO,
    PROTOCOL_RTU_TCP,
    PROTOCOL_SERIAL,
    PROTOCOL_TCP,
    SUBENTRY_ZONE,
)
from .helpers import yaml_hub
from .probe import Probe, ProbedZone, async_scan_zones, async_try
from .registers import MAX_AIR_UNITS, MAX_SYSTEMS
from .report import async_build_report
from .texts import Texts, async_get_texts

# A converter that takes one connection needs a moment to notice it was closed
PAUSE_BETWEEN_ATTEMPTS = 1.0


def _number(minimum: int, maximum: int, unit: str | None = None) -> probatio.All:
    config = NumberSelectorConfig(min=minimum, max=maximum, mode=NumberSelectorMode.BOX)
    if unit:
        config["unit_of_measurement"] = unit
    return probatio.All(NumberSelector(config), probatio.Coerce(int))


NETWORK_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): TextSelector(),
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): _number(1, 65535),
        probatio.Required(CONF_UNIT_ID, default=DEFAULT_UNIT_ID): _number(1, 247),
        probatio.Required(CONF_PROTOCOL, default=PROTOCOL_AUTO): SelectSelector(
            SelectSelectorConfig(
                options=[PROTOCOL_AUTO, PROTOCOL_TCP, PROTOCOL_RTU_TCP],
                translation_key=CONF_PROTOCOL,
                mode=SelectSelectorMode.DROPDOWN,
            )
        ),
    }
)

SERIAL_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_DEVICE): SerialPortSelector(),
        probatio.Required(CONF_BAUDRATE, default=DEFAULT_BAUDRATE): _number(
            1200, 115200
        ),
        probatio.Required(CONF_UNIT_ID, default=DEFAULT_UNIT_ID): _number(1, 247),
    }
)

_FEATURES = SelectSelector(
    SelectSelectorConfig(
        options=list(FEATURES),
        multiple=True,
        translation_key=CONF_FEATURES,
        mode=SelectSelectorMode.LIST,
    )
)


def settings_schema(options: Mapping[str, Any]) -> probatio.Schema:
    """The settings, for the config flow and to change them later."""
    return probatio.Schema(
        {
            probatio.Required(
                CONF_SYSTEMS, default=options.get(CONF_SYSTEMS, 1)
            ): _number(1, MAX_SYSTEMS),
            probatio.Required(
                CONF_AIR_UNITS, default=options.get(CONF_AIR_UNITS, 0)
            ): _number(0, MAX_AIR_UNITS),
            probatio.Required(CONF_ADVANCED): section(
                probatio.Schema(
                    {
                        probatio.Required(
                            CONF_RESYNC_MINUTES,
                            default=options.get(
                                CONF_RESYNC_MINUTES, DEFAULT_RESYNC_MINUTES
                            ),
                        ): _number(5, 1440, "min"),
                        probatio.Required(
                            CONF_SCAN_INTERVAL,
                            default=options.get(
                                CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                            ),
                        ): _number(10, 600, "s"),
                        probatio.Required(
                            CONF_TEMPERATURE_STEP,
                            default=options.get(
                                CONF_TEMPERATURE_STEP, DEFAULT_TEMPERATURE_STEP
                            ),
                        ): SelectSelector(
                            SelectSelectorConfig(
                                options=[
                                    SelectOptionDict(value="0.5", label="0.5 °C"),
                                    SelectOptionDict(value="0.1", label="0.1 °C"),
                                ],
                                mode=SelectSelectorMode.DROPDOWN,
                            )
                        ),
                    }
                ),
                {"collapsed": True},
            ),
        }
    )


def settings_from_input(user_input: Mapping[str, Any]) -> dict[str, Any]:
    """Bring the advanced section on the same level as the rest."""
    options = dict(user_input)
    return options | options.pop(CONF_ADVANCED, {})


def _zone_number(texts: Texts, zone: ProbedZone) -> str:
    return texts("zone_number", number=zone.index + 1)


def _zone_values(texts: Texts, zone: ProbedZone) -> str:
    """What is measured now, to tell one zone from another."""
    if zone.temperature is None or not zone.found:
        return "-"
    values = f"{texts.number(zone.temperature)} °C"
    if zone.humidity is not None:
        values += f", {texts.number(zone.humidity, 0)}%"
    return values


def _zone_options(texts: Texts, zones: list[ProbedZone]) -> list[SelectOptionDict]:
    return [
        SelectOptionDict(
            value=str(zone.index + 1),
            label=f"{_zone_number(texts, zone)} ({_zone_values(texts, zone)})",
        )
        for zone in zones
    ]


def _name_selector(hass: HomeAssistant) -> SelectSelector:
    """The areas of the house, or any other name."""
    return SelectSelector(
        SelectSelectorConfig(
            options=sorted(area.name for area in ar.async_get(hass).async_list_areas()),
            custom_value=True,
            mode=SelectSelectorMode.DROPDOWN,
        )
    )


class RdzConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a control unit, or point an existing one to a new address."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._data: dict[str, Any] = {}
        self._hub = ""
        self._probe: Probe | None = None
        self._names: dict[int, str] = {}
        self._features: dict[int, list[str]] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Change the settings."""
        return RdzOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Add zones, or change them."""
        return {SUBENTRY_ZONE: RdzZoneFlow}

    # Connection

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose how the control unit is reached."""
        return self.async_show_menu(step_id="user", menu_options=["network", "serial"])

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose again how the control unit is reached."""
        return self.async_show_menu(
            step_id="reconfigure", menu_options=["network", "serial"]
        )

    async def async_step_network(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reach the control unit through a network converter."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_HOST] = user_input[CONF_HOST].strip()
            self._async_abort_entries_match(
                {key: user_input[key] for key in (CONF_HOST, CONF_PORT, CONF_UNIT_ID)}
            )
            chosen = user_input[CONF_PROTOCOL]
            protocols = (
                [PROTOCOL_TCP, PROTOCOL_RTU_TCP]
                if chosen == PROTOCOL_AUTO
                else [chosen]
            )
            if (
                result := await self._async_connect(user_input, protocols, errors)
            ) is not None:
                return result
        return self._show_connection_form("network", NETWORK_SCHEMA, user_input, errors)

    async def async_step_serial(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reach the control unit through a serial port."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._async_abort_entries_match(
                {key: user_input[key] for key in (CONF_DEVICE, CONF_UNIT_ID)}
            )
            if (
                result := await self._async_connect(
                    user_input, [PROTOCOL_SERIAL], errors
                )
            ) is not None:
                return result
        return self._show_connection_form("serial", SERIAL_SCHEMA, user_input, errors)

    def _show_connection_form(
        self,
        step_id: str,
        schema: probatio.Schema,
        user_input: dict[str, Any] | None,
        errors: dict[str, str],
    ) -> ConfigFlowResult:
        suggested = user_input
        if suggested is None and self.source == SOURCE_RECONFIGURE:
            suggested = dict(self._get_reconfigure_entry().data)
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
            description_placeholders={"hub": self._hub},
        )

    async def _async_connect(
        self, user_input: dict[str, Any], protocols: list[str], errors: dict[str, str]
    ) -> ConfigFlowResult | None:
        """Look for the control unit, and go on if it is there."""
        if self.source != SOURCE_RECONFIGURE:
            if not await self._async_try_protocols(user_input, protocols, errors):
                return None
            return await self.async_step_zones()

        # Many converters take one connection only, and it is the entry that has
        # it: it lets go of it while the new address is tried
        entry = self._get_reconfigure_entry()
        done = False
        if entry.state in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_RETRY):
            await self.hass.config_entries.async_unload(entry.entry_id)
        try:
            done = await self._async_try_protocols(user_input, protocols, errors)
        finally:
            if not done:
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
        if not done:
            return None
        return self.async_update_reload_and_abort(entry, data=self._data)

    async def _async_try_protocols(
        self, user_input: dict[str, Any], protocols: list[str], errors: dict[str, str]
    ) -> bool:
        """Try one framing after the other, and keep the one that gets an answer."""
        data = {**user_input, CONF_PROTOCOL: protocols[0]}
        if (hub := yaml_hub(self.hass, data)) is not None:
            errors["base"] = "yaml_conflict"
            self._hub = hub
            return False
        for attempt, protocol in enumerate(protocols):
            if attempt:
                await asyncio.sleep(PAUSE_BETWEEN_ATTEMPTS)
            data = {**user_input, CONF_PROTOCOL: protocol}
            error, probe = await async_try(self.hass, data)
            if probe is not None:
                errors.clear()
                self._probe = probe
                self._data = {**data, CONF_BLOCK_SIZE: probe.block_size}
                return True
            errors["base"] = error
            if error != "no_answer":
                break
        return False

    # Zones

    @property
    def _found(self) -> Probe:
        assert self._probe is not None
        return self._probe

    async def async_step_zones(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the zones. The ones with a probe are already picked."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._names = dict.fromkeys(
                sorted(int(number) - 1 for number in user_input[CONF_ZONES]), ""
            )
            if self._names:
                return await self.async_step_names()
            errors[CONF_ZONES] = "no_zones"
        texts = await async_get_texts(self.hass)
        zones = self._found.zones
        found = [str(zone.index + 1) for zone in zones if zone.found]
        return self.async_show_form(
            step_id="zones",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_ZONES, default=found): SelectSelector(
                        SelectSelectorConfig(
                            options=_zone_options(texts, zones),
                            multiple=True,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={"count": str(len(found))},
        )

    async def async_step_names(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Give each zone the name of its room."""
        errors: dict[str, str] = {}
        texts = await async_get_texts(self.hass)
        zones = [self._found.zones[index] for index in self._names]
        if user_input is not None:
            for zone in zones:
                name = user_input.get(f"zone_{zone.index + 1}", "").strip()
                self._names[zone.index] = name or _zone_number(texts, zone)
            seen: set[str] = set()
            for index, name in self._names.items():
                if name.casefold() in seen:
                    errors[f"zone_{index + 1}"] = "duplicate_name"
                seen.add(name.casefold())
            if not errors:
                return await self.async_step_functions()
        selector = _name_selector(self.hass)
        return self.async_show_form(
            step_id="names",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Optional(f"zone_{zone.index + 1}"): selector
                        for zone in zones
                    }
                ),
                user_input,
            ),
            errors=errors,
            description_placeholders={
                "zones": "\n".join(
                    f"- **{_zone_number(texts, zone)}**: {_zone_values(texts, zone)}"
                    for zone in zones
                )
            },
        )

    async def async_step_functions(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Say what each zone can do."""
        if user_input is not None:
            self._features = {
                index: [
                    feature
                    for feature in FEATURES
                    if str(index + 1) in user_input.get(feature, ())
                ]
                for index in self._names
            }
            return await self.async_step_settings()
        every = [str(index + 1) for index in self._names]
        humid = [
            str(index + 1)
            for index in self._names
            if self._found.zones[index].humidity is not None
        ]
        selector = SelectSelector(
            SelectSelectorConfig(
                options=[
                    SelectOptionDict(value=str(index + 1), label=name)
                    for index, name in self._names.items()
                ],
                multiple=True,
                mode=SelectSelectorMode.LIST,
            )
        )
        return self.async_show_form(
            step_id="functions",
            data_schema=probatio.Schema(
                {
                    probatio.Optional(FEATURE_HEATING, default=every): selector,
                    probatio.Optional(FEATURE_COOLING, default=every): selector,
                    probatio.Optional(
                        FEATURE_DEHUMIDIFICATION, default=humid
                    ): selector,
                    probatio.Optional(FEATURE_HUMIDITY, default=humid): selector,
                }
            ),
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Say how many machines there are. The rest has good defaults."""
        if user_input is not None:
            title = "RDZ"
            if self._async_current_entries():
                title += f" ({self._data.get(CONF_HOST, self._data.get(CONF_DEVICE))})"
            return self.async_create_entry(
                title=title,
                data=self._data,
                options=settings_from_input(user_input),
                subentries=[
                    ConfigSubentryData(
                        data={
                            CONF_ZONE: index + 1,
                            CONF_FEATURES: self._features[index],
                        },
                        subentry_type=SUBENTRY_ZONE,
                        title=name,
                        unique_id=f"zone_{index + 1}",
                    )
                    for index, name in self._names.items()
                ],
            )
        return self.async_show_form(
            step_id="settings",
            data_schema=settings_schema(
                {
                    CONF_SYSTEMS: self._found.systems,
                    CONF_AIR_UNITS: self._found.air_units,
                }
            ),
            last_step=True,
        )


class RdzOptionsFlow(OptionsFlow):
    """Change the settings, or look into a problem."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose what to do."""
        return self.async_show_menu(
            step_id="init", menu_options=["diagnosis", "settings"]
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the settings as they are."""
        if user_input is not None:
            return self.async_create_entry(data=settings_from_input(user_input))
        return self.async_show_form(
            step_id="settings",
            data_schema=settings_schema(self.config_entry.options),
            last_step=True,
        )

    async def async_step_diagnosis(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Check everything now, and go back to the menu."""
        if user_input is not None:
            return await self.async_step_init()
        return self.async_show_form(
            step_id="diagnosis",
            data_schema=probatio.Schema({}),
            description_placeholders={
                "report": await async_build_report(self.hass, self.config_entry)
            },
            last_step=False,
        )


class RdzZoneFlow(ConfigSubentryFlow):
    """Add a zone, or change one."""

    def __init__(self) -> None:
        """Initialize the flow."""
        self._zones: list[ProbedZone] = []
        self._zone: ProbedZone | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Choose one of the zones that are not there yet."""
        entry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")
        if user_input is not None:
            number = int(user_input[CONF_ZONE])
            self._zone = next(z for z in self._zones if z.index + 1 == number)
            return await self.async_step_details()
        try:
            async with entry.runtime_data.line:
                zones = await async_scan_zones(entry.runtime_data.controller)
        except ModbusError:
            return self.async_abort(reason="cannot_connect")
        taken = {subentry.unique_id for subentry in entry.subentries.values()}
        # The ones with a probe first
        self._zones = sorted(
            (zone for zone in zones if f"zone_{zone.index + 1}" not in taken),
            key=lambda zone: (not zone.found, zone.index),
        )
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_ZONE): SelectSelector(
                        SelectSelectorConfig(
                            options=_zone_options(
                                await async_get_texts(self.hass), self._zones
                            ),
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )

    async def async_step_details(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Name the new zone, and say what it can do."""
        zone = self._zone
        assert zone is not None
        errors: dict[str, str] = {}
        if user_input and (name := self._valid_name(user_input, errors)):
            return self.async_create_entry(
                title=name,
                data={
                    CONF_ZONE: zone.index + 1,
                    CONF_FEATURES: user_input[CONF_FEATURES],
                },
                unique_id=f"zone_{zone.index + 1}",
            )
        features = [FEATURE_HEATING, FEATURE_COOLING]
        if zone.humidity is not None:
            features += [FEATURE_DEHUMIDIFICATION, FEATURE_HUMIDITY]
        return self._show_details(
            "details", user_input or {CONF_FEATURES: features}, errors, zone.index + 1
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change the name of a zone, or what it can do."""
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input and (
            name := self._valid_name(user_input, errors, subentry.subentry_id)
        ):
            # The entry listens for changes, and reloads by itself
            return self.async_update_and_abort(
                self._get_entry(),
                subentry,
                title=name,
                data_updates={CONF_FEATURES: user_input[CONF_FEATURES]},
            )
        return self._show_details(
            "reconfigure",
            user_input
            or {
                CONF_NAME: subentry.title,
                CONF_FEATURES: subentry.data[CONF_FEATURES],
            },
            errors,
            subentry.data[CONF_ZONE],
        )

    def _valid_name(
        self,
        user_input: dict[str, Any],
        errors: dict[str, str],
        subentry_id: str | None = None,
    ) -> str | None:
        name: str = user_input[CONF_NAME].strip()
        others = {
            subentry.title.casefold()
            for subentry in self._get_entry().subentries.values()
            if subentry.subentry_id != subentry_id
        }
        if not name or name.casefold() in others:
            errors[CONF_NAME] = "duplicate_name" if name else "empty_name"
            return None
        return name

    def _show_details(
        self,
        step_id: str,
        suggested: Mapping[str, Any],
        errors: dict[str, str],
        number: int,
    ) -> SubentryFlowResult:
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(CONF_NAME): _name_selector(self.hass),
                        probatio.Required(CONF_FEATURES, default=[]): _FEATURES,
                    }
                ),
                suggested,
            ),
            errors=errors,
            description_placeholders={"zone": str(number)},
        )

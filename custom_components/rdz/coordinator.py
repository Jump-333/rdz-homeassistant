"""Poll the control unit, and keep it set the way Home Assistant wants."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from enum import IntEnum
import logging
from time import monotonic
from typing import Any

from modbus_connection import ModbusError, ModbusExceptionError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import helper_schedules, registers as reg
from .const import DOMAIN, SCHEDULE_DEHUMIDIFICATION, SCHEDULE_RENEWAL
from .controller import NOT_NOW, RdzController, Snapshot
from .journal import POWER, SEASON, Difference, Journal, describe_all
from .model import (
    Plant,
    State,
    Targets,
    ZoneState,
    adopt_dehumidification,
    adopt_renewal,
    adopt_zone,
    build_targets,
    fill_zone,
)
from .schedules import crowded_days
from .texts import Texts

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1

# How long the control unit has to be back before everything is sent again
SETTLE_SECONDS = 30.0
# How long to wait for it to confirm a season change or an on and off
CONFIRM_ATTEMPTS = 15
CONFIRM_DELAY = 2.0
# How long it may not answer before it is worth a repair issue
SILENCE_SECONDS = 900.0
# In how many checks in a row a value has to be wrong to say it does not stick
STRIKES = 2

SCHEDULE_ICONS = {
    SCHEDULE_RENEWAL: "mdi:air-filter",
    SCHEDULE_DEHUMIDIFICATION: "mdi:water-minus",
}

type RdzConfigEntry = ConfigEntry[RdzCoordinator]


class Sync(IntEnum):
    """How much is sent. A higher one includes the lower ones."""

    WAITING = 1
    """What was changed in Home Assistant and did not go through yet."""
    FIRST = 2
    """What differs, the first time."""
    PERIODIC = 3
    """What differs, and the program of each day."""
    EVERYTHING = 4
    """Every value, also the ones that read back right."""


@dataclass(frozen=True)
class Settings:
    """How the user wants the integration to behave."""

    resync: float
    scan_interval: float
    temperature_step: float


def state_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Where what is wanted is kept."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")


class RdzCoordinator(DataUpdateCoordinator[Snapshot]):
    """The one place that reads from and writes to the control unit.

    Home Assistant is in charge. Entities change `state`, never a register. The
    registers follow from it, and whatever else is found on the control unit is
    put back at the next check. A single loop writes them one at a time, making
    sure before each one that the connection was not switched off meanwhile.
    """

    config_entry: RdzConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: RdzConfigEntry,
        controller: RdzController,
        plant: Plant,
        settings: Settings,
        texts: Texts,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=timedelta(seconds=settings.scan_interval),
        )
        self.controller = controller
        self.plant = plant
        self.settings = settings
        self.texts = texts
        self.journal = Journal()
        self.state = State()
        self.snapshot = Snapshot()
        self.targets = Targets()
        self.hub_device_id: str | None = None
        self.unique_ids: set[str] = set()
        # One request at a time on the line, polls included
        self.line = asyncio.Lock()

        self._store = state_store(hass, entry.entry_id)
        self._first_install = False
        self._started = False
        self._lost_at: float | None = None
        self._settled_at: float | None = None
        self._next_sync = 0.0
        self._strikes: dict[int | str, int] = {}

        self._writing = False
        # Registers waiting to be written. The ones the user just touched go first
        self._urgent: set[int] = set()
        self._pending: set[int] = set()
        self._requested: Sync | None = None
        self._syncing = False

    # Reading

    async def _async_setup(self) -> None:
        if (stored := await self._store.async_load()) is None:
            self._first_install = True
            return
        self.state = State.from_dict(stored)

    async def _async_update_data(self) -> Snapshot:
        try:
            async with self.line:
                await self._async_read()
        except ModbusError as err:
            self._on_silence(err)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
        self._on_answer()
        await self._async_follow_schedules()
        self._rebuild()
        self._report_misaligned()
        self._plan_sync()
        return self.snapshot

    @callback
    def _on_silence(self, err: ModbusError) -> None:
        """Take note that the control unit does not answer."""
        now = monotonic()
        self._settled_at = None
        if self._lost_at is None:
            self._lost_at = now
            self.journal.add("lost", error=str(err))
        elif now - self._lost_at >= SILENCE_SECONDS:
            self._set_issue("not_answering", True, severity=ir.IssueSeverity.ERROR)

    @callback
    def _on_answer(self) -> None:
        """Give a control unit that is back the time to settle."""
        self._set_issue("not_answering", False)
        if self._lost_at is not None:
            self._lost_at = None
            self._settled_at = monotonic() + SETTLE_SECONDS
            self.journal.add("back")

    async def _async_read(self) -> None:
        """Read what changes often, and the programs too the first time."""
        coils = await self.controller.async_read_coils(self.plant.coil_spans())
        registers = await self.controller.async_read_registers(
            self.plant.register_spans()
        )
        if not self._started:
            registers |= await self.controller.async_read_registers(
                self.plant.program_spans()
            )
        self.snapshot = Snapshot(coils, self.snapshot.registers | registers)
        if self._adopt():
            await self._async_save()

    @callback
    def _adopt(self) -> bool:
        """Take from the control unit whatever Home Assistant has no value for.

        This is everything when it is added, so adding it changes nothing in the
        house, and what is new when zones or units are added later.
        """
        state, snapshot = self.state, self.snapshot
        changed = False
        if state.summer is None and snapshot.summer is not None:
            state.summer = snapshot.summer
            changed = True
        power = snapshot.power(self.plant.systems)
        if state.power is None and power is not None:
            state.power = power
            changed = True
        for zone in self.plant.zones:
            if (current := state.zones.get(zone.index)) is None:
                state.zones[zone.index] = adopt_zone(zone, snapshot)
                changed = True
            elif fill_zone(zone, snapshot, current):
                changed = True
        if not self._started:
            missing = set(self.plant.schedules) - state.weeks.keys()
            if SCHEDULE_RENEWAL in missing:
                adopt_renewal(state, snapshot)
            if SCHEDULE_DEHUMIDIFICATION in missing:
                adopt_dehumidification(state, self.plant, snapshot)
            changed = changed or bool(missing & state.weeks.keys())
        return changed

    async def _async_follow_schedules(self) -> None:
        """Read the hours again: editing a schedule does not announce itself."""
        for key in self.plant.schedules:
            if (week := self.state.weeks.get(key)) is None:
                continue
            item_id = self.state.schedule_ids.get(key)
            if (entity_id := helper_schedules.async_find(self.hass, item_id)) is None:
                # Never made, or deleted: the hours are still known
                await self._async_create_schedule(key)
                continue
            found = await helper_schedules.async_read(self.hass, entity_id)
            if found is not None and found != week:
                before = self.targets.values
                self.state.weeks[key] = week = found
                self._rebuild()
                self._pending |= self._changed_since(before)
                self.journal.add("schedule_changed", schedule=self._schedule_name(key))
                await self._async_save()
            self._set_issue(
                "schedule_crowded", bool(crowded_days(week)), key, schedule=entity_id
            )

    async def _async_create_schedule(self, key: str) -> None:
        name = self._schedule_name(key)
        try:
            item_id = await helper_schedules.async_create(
                self.hass, name, SCHEDULE_ICONS[key], self.state.weeks[key]
            )
        except helper_schedules.ScheduleError as err:
            _LOGGER.debug("Creating the schedule %s failed: %s", name, err)
            self._set_issue("schedule_failed", True, key, schedule=name)
            return
        self._set_issue("schedule_failed", False, key)
        self.state.schedule_ids[key] = item_id
        self.journal.add("schedule_created", schedule=name)
        await self._async_save()
        self.async_link_schedules()

    @callback
    def async_link_schedules(self) -> None:
        """Show the schedules on the page of the control unit."""
        if self.hub_device_id is None:
            return
        for item_id in self.state.schedule_ids.values():
            helper_schedules.async_link(self.hass, item_id, self.hub_device_id)

    def _schedule_name(self, key: str) -> str:
        return self.texts(f"schedule_{key}")

    @callback
    def _rebuild(self) -> None:
        """Work the registers out again."""
        self.targets = build_targets(self.state, self.plant)

    def _changed_since(self, before: dict[int, int]) -> set[int]:
        """The registers that are wanted differently from before.

        A new value deserves a new chance, whatever happened to the old one.
        """
        changed = {
            address
            for address, value in self.targets.values.items()
            if before.get(address) != value
        }
        for address in changed:
            self._strikes.pop(address, None)
        return changed

    @callback
    def _set_issue(
        self,
        key: str,
        active: bool,
        detail: str | None = None,
        *,
        severity: ir.IssueSeverity = ir.IssueSeverity.WARNING,
        **placeholders: str,
    ) -> None:
        """Raise a repair issue, or take it back."""
        parts = [key, *([detail] if detail else []), self.config_entry.entry_id]
        issue_id = "_".join(parts)
        if not active:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=severity,
            translation_key=key,
            translation_placeholders={"name": self.config_entry.title, **placeholders},
        )

    # What does not match

    def _coil_differences(self) -> dict[int | str, Difference]:
        """Season and power, if the control unit has them otherwise."""
        found: dict[int | str, Difference] = {}
        for label, read, wanted in (
            (SEASON, self.snapshot.summer, self.state.summer),
            (POWER, self.snapshot.power(self.plant.systems), self.state.power),
        ):
            if read is not None and wanted is not None and read != wanted:
                found[label.key] = Difference(label, int(read), int(wanted))
        return found

    def _register_differences(self) -> dict[int | str, Difference]:
        """The registers the control unit has otherwise.

        One that cannot be read is not there, and one still waiting to be written
        is supposed to be different.
        """
        waiting = self._urgent | self._pending
        found: dict[int | str, Difference] = {}
        for address, value in self.targets.values.items():
            read = self.snapshot.registers.get(address)
            if read is not None and read != value and address not in waiting:
                label = self.targets.labels[address]
                found[address] = Difference(label, read, value)
        return found

    @property
    def differences(self) -> dict[int | str, Difference]:
        """Everything the control unit has otherwise right now."""
        return self._coil_differences() | self._register_differences()

    @property
    def misaligned(self) -> list[str]:
        """What does not stick although it is sent at every check, in words."""
        if not self.state.connection:
            return []
        stuck = {key for key, count in self._strikes.items() if count >= STRIKES}
        return describe_all(
            self.texts,
            (item for key, item in self.differences.items() if key in stuck),
        )

    # Deciding when to send

    @callback
    def _plan_sync(self) -> None:
        """After a good poll, see whether something has to be sent."""
        now = monotonic()
        if not self._started:
            self._started = True
            self._settled_at = None
            self.journal.add("started")
            # Adding a control unit must not touch one that already works
            self._request_sync(Sync.FIRST if self._first_install else Sync.EVERYTHING)
            self._first_install = False
        elif self._settled_at is not None:
            if now >= self._settled_at:
                self._settled_at = None
                self._request_sync(Sync.EVERYTHING)
        elif now >= self._next_sync:
            self._request_sync(Sync.PERIODIC)
        elif self.state.connection and (self._urgent or self._pending):
            self._request_sync(Sync.WAITING)

    @callback
    def _request_sync(self, sync: Sync) -> None:
        """Ask for a check. It runs on its own, one at a time."""
        self._requested = max(self._requested or sync, sync)
        if not self._syncing:
            self._syncing = True
            self.config_entry.async_create_background_task(
                self.hass, self._async_run_syncs(), f"{DOMAIN} sync", eager_start=False
            )

    async def _async_run_syncs(self) -> None:
        try:
            while (sync := self._requested) is not None:
                self._requested = None
                await self._async_sync(sync)
        finally:
            self._syncing = False

    async def _async_sync(self, sync: Sync) -> None:
        """Compare the control unit with what is wanted, and send what is due."""
        if sync > Sync.WAITING:
            self._next_sync = monotonic() + self.settings.resync
            if not self.state.connection:
                return
            try:
                async with self.line:
                    programs = await self.controller.async_read_registers(
                        self.plant.program_spans()
                    )
                    self.snapshot.registers |= programs
            except ModbusError as err:
                # The next poll finds out, and sends everything once it is back
                _LOGGER.debug("Reading the RDZ programs failed: %s", err)
                return
            self._rebuild()
            wrong = self.differences
            if sync > Sync.FIRST:
                # A control unit that just restarted lost its values, which is not
                # the same as not keeping them: that shows from one check to the next
                before = self._strikes
                self._strikes = {}
                if sync is Sync.PERIODIC:
                    self._strikes = {key: before.get(key, 0) + 1 for key in wrong}
                if wrong:
                    self.journal.add("restored", wrong.values())
                await self._async_restore_coils()
            self._pending |= {key for key in wrong if isinstance(key, int)}
            if sync is Sync.EVERYTHING:
                due = set(self.targets.values)
            elif sync is Sync.PERIODIC:
                due = self.targets.days
            else:
                due = set()
            self._pending |= {
                address
                for address in due
                if self.snapshot.registers.get(address) is not None
            }
        await self._async_write_pending()

    async def _async_restore_coils(self) -> None:
        """Put season and power back, season first: the rest depends on it."""
        for key, address in (("season", reg.COIL_SEASON), ("power", reg.COIL_POWER)):
            if (item := self._coil_differences().get(key)) is None:
                continue
            try:
                async with self.line:
                    if not self.state.connection:
                        return
                    await self.controller.async_write_coil(address, bool(item.wanted))
            except ModbusError as err:
                _LOGGER.debug("Restoring the RDZ %s failed: %s", key, err)
                return

    @callback
    def _report_misaligned(self) -> None:
        """Tell when a value does not stick."""
        values = self.misaligned
        self._set_issue(
            "values_rejected",
            bool(values),
            values="\n".join(f"- {value}" for value in values),
        )

    # Writing registers

    async def _async_write_pending(self) -> None:
        """Write what is waiting. A single loop at a time, others feed it."""
        if self._writing:
            return
        self._writing = True
        try:
            while (address := self._next_address()) is not None:
                async with self.line:
                    # It may have taken a while to get here
                    if not self.state.connection:
                        return
                    if (value := self.targets.values.get(address)) is None:
                        self._done(address)
                        continue
                    try:
                        await self.controller.async_write_register(address, value)
                    except NOT_NOW as err:
                        _LOGGER.debug("RDZ is busy, trying later: %s", err)
                        return
                    except ModbusExceptionError as err:
                        self._on_refusal(address, value, err)
                        continue
                    except ModbusError as err:
                        _LOGGER.debug("Writing to RDZ failed, trying later: %s", err)
                        return
                    # One that did not stick so far has to be read to be believed
                    if self._strikes.get(address, 0) < STRIKES:
                        self.snapshot.registers[address] = value
                    # Changed again while it was being written: write it again
                    if self.targets.values.get(address) == value:
                        self._done(address)
        finally:
            self._writing = False
            self._report_misaligned()
            self.async_update_listeners()

    @callback
    def _next_address(self) -> int | None:
        if not self.state.connection:
            return None
        for waiting in (self._urgent, self._pending):
            waiting.intersection_update(self.targets.values)
            for address in self.targets.values:
                if address in waiting:
                    return address
        return None

    @callback
    def _done(self, address: int) -> None:
        self._urgent.discard(address)
        self._pending.discard(address)

    @callback
    def _on_refusal(self, address: int, value: int, err: ModbusError) -> None:
        """Take note of a value the control unit does not want."""
        _LOGGER.debug("RDZ refused %s for register %s: %s", value, address, err)
        self._done(address)
        read = self.snapshot.registers.get(address)
        if address not in self._strikes or self._strikes[address] < STRIKES:
            item = Difference(self.targets.labels[address], read or 0, value)
            self.journal.add("refused", [item])
        # No need to wait for the next checks, the answer was clear
        self._strikes[address] = STRIKES

    # What entities call

    async def async_change(self, change: Callable[[State], None]) -> None:
        """Change what is wanted, and write only the registers that follow."""
        before = self.targets.values
        change(self.state)
        self._rebuild()
        self._urgent |= self._changed_since(before)
        self.async_update_listeners()
        await self._async_save()
        await self._async_write_pending()

    async def async_change_zone(
        self, index: int, change: Callable[[ZoneState], None]
    ) -> None:
        """Change what is wanted for a zone."""
        await self.async_change(lambda state: change(state.zones[index]))

    async def async_set_connection(self, on: bool) -> None:
        """Allow writing, or stop it before the next register."""
        if self.state.connection == on:
            return
        self.state.connection = on
        self.journal.add("connection_on" if on else "connection_off")
        self._strikes.clear()
        self._report_misaligned()
        self.async_update_listeners()
        await self._async_save()
        if on:
            self._request_sync(Sync.EVERYTHING)

    async def async_realign(self) -> None:
        """Send everything now, without waiting for the next check."""
        self._require_connection()
        self._request_sync(Sync.EVERYTHING)

    async def async_set_power(self, on: bool) -> None:
        """Switch the control unit on or off, and wait for it to confirm."""
        self._require_connection()
        self.state.power = on
        await self._async_command(
            reg.COIL_POWER, on, lambda snapshot: snapshot.power(self.plant.systems)
        )

    async def async_set_summer(self, summer: bool) -> None:
        """Change season, wait for the control unit to confirm, send everything."""
        self._require_connection()
        self.state.summer = summer
        self._rebuild()
        await self._async_command(
            reg.COIL_SEASON, summer, lambda snapshot: snapshot.summer
        )
        self._request_sync(Sync.EVERYTHING)

    def _require_connection(self) -> None:
        if not self.state.connection:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="connection_off"
            )

    async def _async_command(
        self, address: int, value: bool, read: Callable[[Snapshot], bool | None]
    ) -> None:
        """Write a coil, and see that it does what it says.

        Whatever happens this is what is wanted from now on: a control unit that
        takes longer is not undone, and one that did not hear is told again at the
        next check.
        """
        await self._async_save()
        try:
            async with self.line:
                await self.controller.async_write_coil(address, value)
            for _ in range(CONFIRM_ATTEMPTS):
                await asyncio.sleep(CONFIRM_DELAY)
                async with self.line:
                    coils = await self.controller.async_read_coils(
                        self.plant.coil_spans()
                    )
                if read(Snapshot(coils)) == value:
                    break
            else:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="not_confirmed"
                )
        except ModbusError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
        finally:
            await self.async_refresh()

    async def _async_save(self) -> None:
        await self._store.async_save(self.state.as_dict())

    def as_diagnostics(self) -> dict[str, Any]:
        """Everything there is to know, without names of rooms."""
        stats = self.controller.stats
        registers = self.snapshot.registers
        return {
            "answering": self.last_update_success,
            "connection_switch": self.state.connection,
            "schedule_helpers": sorted(self.state.schedule_ids),
            "requests": {
                "sent": stats.requests,
                "repeated": stats.repeated,
                "failed": stats.failed,
                "average_ms": round((stats.average or 0) * 1000),
                "slowest_ms": round(stats.slowest * 1000),
                "last_error": stats.last_error,
                "last_error_at": stats.last_error_at
                and stats.last_error_at.isoformat(),
            },
            "wanted": {
                "season": self.state.summer,
                "power": self.state.power,
                "renewal": self.state.renewal,
                "boost": self.state.boost,
                "hours": self.state.weeks,
            },
            "differences": {
                str(key): {
                    "what": item.label.key,
                    "read": item.read,
                    "wanted": item.wanted,
                    "checks_in_a_row": self._strikes.get(key, 0),
                }
                for key, item in self.differences.items()
            },
            "waiting": sorted(self._urgent | self._pending),
            "events": self.journal.as_list(),
            "coils": self.snapshot.coils,
            "registers": dict(sorted(registers.items())),
        }

"""Talk to an RDZ control unit over a Modbus unit handed out by Home Assistant."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
import logging
from time import monotonic

from modbus_connection import (
    GatewayPathUnavailableError,
    GatewayTargetError,
    IllegalDataAddressError,
    IllegalDataValueError,
    IllegalFunctionError,
    ModbusConnectionError,
    ModbusError,
    ModbusExceptionError,
    ModbusProtocolError,
    ModbusTimeoutError,
    ModbusUnit,
    ServerDeviceBusyError,
    ServerDeviceFailureError,
)

from . import registers as reg

_LOGGER = logging.getLogger(__name__)

# The control unit sits on a 19200 baud line, usually behind a network converter
REQUEST_TIMEOUT = 3.0
MESSAGE_SPACING = 0.03
RETRY_DELAY = 0.5
BLOCK_SIZES = (16, 8, 1)

# Not a no to what was asked: the control unit is busy, or the converter cannot
# reach it. Asking later makes sense
NOT_NOW = (GatewayPathUnavailableError, GatewayTargetError, ServerDeviceBusyError)

type Span = tuple[int, int]


@dataclass
class Stats:
    """How the conversation is going, since the start."""

    requests: int = 0
    repeated: int = 0
    """Answered only the second time."""
    failed: int = 0
    seconds: float = 0.0
    slowest: float = 0.0
    last_error: str | None = None
    last_error_at: datetime | None = None

    @property
    def average(self) -> float | None:
        """Seconds an answer takes."""
        answered = self.requests - self.failed
        return self.seconds / answered if answered else None


@dataclass
class Snapshot:
    """The last value read from every coil and register."""

    coils: dict[int, bool | None] = field(default_factory=dict)
    registers: dict[int, int | None] = field(default_factory=dict)

    @property
    def summer(self) -> bool | None:
        """Whether the control unit is in summer, or nothing if unknown."""
        return self.coils.get(reg.COIL_SEASON)

    def power(self, systems: int) -> bool | None:
        """Whether the control unit is running at least one system."""
        states = [self.coils.get(reg.COIL_SYSTEM + i) for i in range(systems)]
        known = [state for state in states if state is not None]
        return any(known) if known else self.coils.get(reg.COIL_POWER)

    def bit(self, base: int, index: int) -> bool | None:
        """One bit of a bitmask that may run over several registers."""
        word = self.registers.get(base + index // 16)
        return None if word is None else bool(word >> (index % 16) & 1)


class RdzController:
    """Read blocks of registers and write single ones."""

    def __init__(self, unit: ModbusUnit, block_size: int = BLOCK_SIZES[0]) -> None:
        """Set the pace a control unit behind a serial line can follow."""
        self._unit = unit
        self._block_size = block_size
        self._refused: set[tuple[str, int, int]] = set()
        self.stats = Stats()
        unit.require_timeout(REQUEST_TIMEOUT)
        unit.set_message_spacing(MESSAGE_SPACING)

    @property
    def block_size(self) -> int:
        """How many registers are asked for at once."""
        return self._block_size

    @property
    def linked(self) -> bool:
        """Whether the converter took the connection, answers or not."""
        return self._unit.connected

    async def async_probe_block_size(self) -> None:
        """Find the longest read the control unit answers to."""
        last: ModbusError | None = None
        for size in BLOCK_SIZES:
            try:
                await self._retry(
                    partial(self._unit.read_holding_registers, reg.TEMPERATURE, size)
                )
            except (
                ModbusTimeoutError,
                ModbusProtocolError,
                ModbusExceptionError,
            ) as err:
                last = err
                continue
            self._block_size = size
            return
        assert last is not None
        raise last

    async def async_read_coils(self, wanted: Iterable[Span]) -> dict[int, bool | None]:
        """Read coils. One the control unit does not have reads as nothing."""
        return await self._read_all("coil", self._unit.read_coils, wanted)

    async def async_read_registers(
        self, wanted: Iterable[Span]
    ) -> dict[int, int | None]:
        """Read registers. One the control unit does not have reads as nothing."""
        return await self._read_all(
            "register", self._unit.read_holding_registers, wanted
        )

    async def _read_all[T](
        self,
        kind: str,
        read: Callable[[int, int], Awaitable[list[T]]],
        wanted: Iterable[Span],
    ) -> dict[int, T | None]:
        result: dict[int, T | None] = {}
        for address, count in wanted:
            for start in range(address, address + count, self._block_size):
                size = min(self._block_size, address + count - start)
                await self._read_block(kind, read, start, size, result)
        return result

    async def _read_block[T](
        self,
        kind: str,
        read: Callable[[int, int], Awaitable[list[T]]],
        address: int,
        count: int,
        result: dict[int, T | None],
    ) -> None:
        """Read one block, halving it around the addresses that are refused."""
        if (kind, address, count) not in self._refused:
            try:
                values = await self._retry(partial(read, address, count))
            except IllegalDataAddressError, IllegalDataValueError:
                _LOGGER.debug("RDZ refuses %s %s, count %s", kind, address, count)
                self._refused.add((kind, address, count))
            except ServerDeviceFailureError:
                # Some firmwares answer this for an address they do not have. It
                # is also how a real failure looks, so it is asked again next time.
                if count == 1:
                    result[address] = None
                    return
            else:
                result.update(
                    zip(range(address, address + count), values, strict=False)
                )
                return
        if count == 1:
            result[address] = None
            return
        half = count // 2
        await self._read_block(kind, read, address, half, result)
        await self._read_block(kind, read, address + half, count - half, result)

    async def async_write_register(self, address: int, value: int) -> None:
        """Write one register, with the function the control unit supports."""
        try:
            await self._retry(partial(self._unit.write_register, address, value))
        except IllegalFunctionError:
            await self._retry(partial(self._unit.write_registers, address, [value]))

    async def async_write_coil(self, address: int, value: bool) -> None:
        """Write one coil, with the function the control unit supports."""
        try:
            await self._retry(partial(self._unit.write_coil, address, value))
        except IllegalFunctionError:
            await self._retry(partial(self._unit.write_coils, address, [value]))

    async def _retry[T](self, request: Callable[[], Awaitable[T]]) -> T:
        """Ask twice, over a new link the second time.

        Writing the same value twice is harmless, so writes get this too. A
        converter keeps the socket open while the control unit restarts, and
        only a new link gets it to answer again.
        """
        self.stats.requests += 1
        try:
            return await self._timed(request)
        except (ModbusTimeoutError, ModbusProtocolError, ModbusConnectionError) as err:
            _LOGGER.debug("RDZ did not answer, asking again: %s", err)
            self._remember(err)
        try:
            await self._unit.disconnect()
        except ModbusError as err:
            _LOGGER.debug("Closing the link failed: %s", err)
        await asyncio.sleep(RETRY_DELAY)
        try:
            result = await self._timed(request)
        except (ModbusTimeoutError, ModbusProtocolError, ModbusConnectionError) as err:
            self.stats.failed += 1
            self._remember(err)
            raise
        self.stats.repeated += 1
        return result

    async def _timed[T](self, request: Callable[[], Awaitable[T]]) -> T:
        started = monotonic()
        try:
            result = await request()
        except ModbusExceptionError:
            # A refusal is an answer too
            self._took(monotonic() - started)
            raise
        self._took(monotonic() - started)
        return result

    def _took(self, seconds: float) -> None:
        self.stats.seconds += seconds
        self.stats.slowest = max(self.stats.slowest, seconds)

    def _remember(self, err: ModbusError) -> None:
        self.stats.last_error = str(err)
        self.stats.last_error_at = datetime.now(UTC)

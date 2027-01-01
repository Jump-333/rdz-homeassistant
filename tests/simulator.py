"""A make-believe RDZ control unit, answering over Modbus TCP or RTU over TCP.

It holds the registers of the manual and refuses the others, like a real one may.
Run it on its own to try the integration by hand:

    python tests/simulator.py --port 8000
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, field
import struct

ILLEGAL_FUNCTION, ILLEGAL_ADDRESS, ILLEGAL_VALUE = 1, 2, 3

ZONES = 64
# Temperature, humidity, heating, cooling, dehumidification and mode of the zones
# of a made-up house. Zone 9 is not there: houses have gaps
HOUSE = {
    0: (194, 471, 200, 260, 55, 3),
    1: (213, 446, 210, 260, 55, 3),
    2: (187, 512, 185, 250, 50, 0),
    3: (201, 480, 195, 250, 50, 3),
    4: (219, 900, 225, 270, 60, 3),
    5: (196, 433, 190, 265, 55, 3),
    6: (202, 468, 205, 255, 50, 3),
    7: (176, 900, 180, 280, 60, 3),
    9: (186, 900, 190, 270, 60, 3),
}
CALLING = 0b10_1101_0001
RENEWAL_DAYS = (7373, 7381, 7389, 7397, 7405, 7413, 7365)
DEHUMIDIFICATION_DAYS = (6101, 6165, 6229, 6293, 6357, 6421, 6037)
# First register of the start and of the end of each slot
RENEWAL_WINTER = ((6509, 6605), (6541, 6637), (6573, 6669))
RENEWAL_SUMMER = ((1508, 1604), (1540, 1636), (1572, 1668))
DEHUMIDIFICATION = ((1492, 1588), (1524, 1620), (1556, 1652))
# What the installer left: a program for working days and one for the weekend
WORKDAYS, WEEKEND = 1, 2
HOURS = {
    RENEWAL_WINTER: {
        WORKDAYS: ((28, 36), (72, 84), (0, 0)),
        WEEKEND: ((36, 48), (64, 95), (95, 0)),
    },
    RENEWAL_SUMMER: {WORKDAYS: ((24, 32),), WEEKEND: ((24, 32),)},
    DEHUMIDIFICATION: {WORKDAYS: ((40, 56),), WEEKEND: ((36, 80),)},
}


def crc16(data: bytes) -> bytes:
    """The checksum at the end of an RTU frame."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return struct.pack("<H", crc)


@dataclass
class FakeRdz:
    """The control unit, and the ways it can misbehave."""

    unit_id: int = 1
    rtu: bool = False
    max_count: int = 125
    single_writes: bool = True
    multiple_writes: bool = True
    silent: bool = False
    single_client: bool = False
    refused_values: set[int] = field(default_factory=set)
    forgotten: set[int] = field(default_factory=set)
    """Registers it says it wrote, and did not."""
    ignored_coils: set[int] = field(default_factory=set)
    delay: float = 0.0

    def __post_init__(self) -> None:
        """Fill the registers."""
        self.registers: dict[int, int] = {}
        self.coils = dict.fromkeys(
            [2, 3, 12, *range(100, 108), *range(401, 405)], False
        )
        self.coils[3] = self.coils[100] = True
        self.writes: list[tuple[int, int]] = []
        self.reads = 0
        self.requests: list[tuple[int, int, int]] = []
        self.clients = 0
        self.server: asyncio.Server | None = None
        self._connections: set[asyncio.StreamWriter] = set()
        for base in (300, 364, 428, 2700, 2764, 2828, 5301, 7701, 7765, 1228):
            self._fill(base, ZONES)
        for base in DEHUMIDIFICATION_DAYS:
            self._fill(base, ZONES)
        self._fill(2650, 16)
        self._fill(2892, 60)
        self._fill(1484, 192)
        self._fill(6485, 192)
        self._fill(7365, 56)
        self._fill(7602, 4)
        self._fill(7614, 3)
        self._fill(7651, 16)
        self._fill(8201, 4)
        for zone, (temperature, humidity, heat, cool, dry, mode) in HOUSE.items():
            self.registers |= {
                2700 + zone: temperature,
                7701 + zone: humidity,
                300 + zone: heat,
                364 + zone: cool,
                428 + zone: dry,
                5301 + zone: mode,
            }
        self.registers |= {2650: 312, 2658: 340, 7651: 65, 7659: 9, 7615: 1, 8203: 1}
        self.registers[2892] = CALLING
        for day in range(7):
            program = WORKDAYS if day < 5 else WEEKEND
            self.registers[RENEWAL_DAYS[day]] = program
            for zone in HOUSE:
                self.registers[DEHUMIDIFICATION_DAYS[day] + zone] = program
        for slots, programs in HOURS.items():
            for program, hours in programs.items():
                for (start, end), (start_base, end_base) in zip(
                    hours, slots, strict=False
                ):
                    self.registers[start_base + program] = start
                    self.registers[end_base + program] = end

    def _fill(self, base: int, count: int) -> None:
        self.registers |= dict.fromkeys(range(base, base + count), 0)

    async def start(self, port: int = 0, host: str = "127.0.0.1") -> int:
        """Listen, and tell on which port."""
        self.server = await asyncio.start_server(self._serve, host, port)
        return self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        """Go away, dropping whoever is connected."""
        if self.server is None:
            return
        self.server.close()
        for writer in list(self._connections):
            writer.close()
        self.server = None

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if self.single_client and self._connections:
            writer.close()
            return
        self.clients += 1
        self._connections.add(writer)
        try:
            await (self._serve_rtu if self.rtu else self._serve_tcp)(reader, writer)
        except asyncio.IncompleteReadError, ConnectionError:
            pass
        finally:
            self._connections.discard(writer)
            writer.close()

    async def _serve_tcp(self, reader, writer) -> None:
        while True:
            transaction, protocol, length, unit = struct.unpack(
                ">HHHB", await reader.readexactly(7)
            )
            pdu = await reader.readexactly(length - 1)
            if (answer := await self._answer(unit, pdu)) is not None:
                writer.write(
                    struct.pack(">HHHB", transaction, protocol, len(answer) + 1, unit)
                    + answer
                )
                await writer.drain()

    async def _serve_rtu(self, reader, writer) -> None:
        while True:
            # A frame is what arrives in one go, junk is thrown away in silence
            frame = await reader.read(256)
            if not frame:
                return
            if len(frame) < 4 or crc16(frame[:-2]) != frame[-2:]:
                continue
            if (answer := await self._answer(frame[0], frame[1:-2])) is not None:
                body = bytes([frame[0]]) + answer
                writer.write(body + crc16(body))
                await writer.drain()

    async def _answer(self, unit: int, pdu: bytes) -> bytes | None:
        if self.silent or unit != self.unit_id:
            return None
        if self.delay:
            await asyncio.sleep(self.delay)
        try:
            return self._execute(pdu)
        except ValueError as err:
            return bytes([pdu[0] | 0x80, err.args[0]])

    def _execute(self, pdu: bytes) -> bytes:
        function = pdu[0]
        address, value = struct.unpack(">HH", pdu[1:5])
        self.requests.append((function, address, value))
        if function in (1, 3):
            self.reads += 1
            store = self.coils if function == 1 else self.registers
            if not 1 <= value <= self.max_count:
                raise ValueError(ILLEGAL_VALUE)
            wanted = range(address, address + value)
            if any(item not in store for item in wanted):
                raise ValueError(ILLEGAL_ADDRESS)
            if function == 3:
                return bytes([3, value * 2]) + struct.pack(
                    f">{value}H", *(store[item] for item in wanted)
                )
            bits = bytearray((value + 7) // 8)
            for i, item in enumerate(wanted):
                bits[i // 8] |= store[item] << (i % 8)
            return bytes([1, len(bits)]) + bits
        if function in (5, 6) and self.single_writes:
            if function == 5:
                self._write_coil(address, value == 0xFF00)
            else:
                self._write_register(address, value)
            return pdu
        if function == 16 and self.multiple_writes:
            for i in range(value):
                self._write_register(
                    address + i, struct.unpack(">H", pdu[6 + i * 2 : 8 + i * 2])[0]
                )
            return pdu[:5]
        if function == 15 and self.multiple_writes:
            for i in range(value):
                self._write_coil(address + i, bool(pdu[6 + i // 8] >> (i % 8) & 1))
            return pdu[:5]
        raise ValueError(ILLEGAL_FUNCTION)

    def _write_register(self, address: int, value: int) -> None:
        if address not in self.registers:
            raise ValueError(ILLEGAL_ADDRESS)
        if value in self.refused_values:
            raise ValueError(ILLEGAL_VALUE)
        self.writes.append((address, value))
        if address not in self.forgotten:
            self.registers[address] = value

    def _write_coil(self, address: int, value: bool) -> None:
        if address not in self.coils:
            raise ValueError(ILLEGAL_ADDRESS)
        self.writes.append((address, int(value)))
        if address in self.ignored_coils:
            return
        self.coils[address] = value
        if address == 3:
            self.coils[100] = value


async def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--rtu", action="store_true", help="RTU over TCP framing")
    args = parser.parse_args()
    rdz = FakeRdz(rtu=args.rtu)
    port = await rdz.start(args.port)
    print(f"RDZ simulator on 127.0.0.1:{port}", flush=True)
    seen = 0
    while True:
        await asyncio.sleep(1)
        for address, value in rdz.writes[seen:]:
            print(f"write {address} = {value}", flush=True)
        seen = len(rdz.writes)


if __name__ == "__main__":
    asyncio.run(_main())

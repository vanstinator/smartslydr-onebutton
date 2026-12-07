"""Linux HCI sender with explicit data, identity address, and command status checks.

BlueZ handles app pairing. These commands run only after our BlueZ advertisement
has been removed and no other BlueZ advertising instances remain. No adapter
reset, power cycle, or Bluetooth-daemon replacement is performed.
"""

import asyncio
import socket
import struct
import sys
import time


class RadioError(RuntimeError):
    pass


class HCI:
    def __init__(self, index, timeout=3):
        self.index, self.timeout = index, timeout
        self.sock = None

    def open(self):
        if sys.platform != "linux":
            raise RadioError("The Bluetooth sender requires Linux.")
        self.sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
        try:
            self.sock.bind((self.index,))
            # HCI_EVENT_PKT, Command Complete and Command Status, any opcode.
            self.sock.setsockopt(0, 2, struct.pack("<IIIH2x", 1 << 4, (1 << 14) | (1 << 15), 0, 0))
            self.sock.setblocking(False)
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    async def command(self, opcode, parameters=b""):
        if self.sock is None:
            raise RadioError("Bluetooth command socket is closed.")
        loop = asyncio.get_running_loop()
        await loop.sock_sendall(self.sock, struct.pack("<BHB", 1, opcode, len(parameters)) + parameters)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                packet = await asyncio.wait_for(loop.sock_recv(self.sock, 260),
                                                max(0, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                raise RadioError(f"Controller timed out for HCI command 0x{opcode:04x}.") from None
            if not packet:
                raise RadioError("Bluetooth command socket disconnected.")
            if len(packet) < 7 or packet[0] != 4 or packet[2] != len(packet) - 3:
                continue
            if packet[1] == 0x0e and int.from_bytes(packet[4:6], "little") == opcode:
                status, result = packet[6], packet[7:]
            elif packet[1] == 0x0f and int.from_bytes(packet[5:7], "little") == opcode:
                status, result = packet[3], None
            else:
                continue
            if status:
                raise RadioError(f"Controller rejected HCI command 0x{opcode:04x} (status 0x{status:02x}).")
            if result is not None:
                return result


class Radio:
    def __init__(self, hci, serial, address_type, seconds):
        self.hci, self.serial = hci, serial
        self.address_type, self.seconds = address_type, seconds
        self.extended = False
        self.active = False
        self.configured = False
        # BlueZ's kernel advertising instances start at handle 1. Use handle 0
        # after checking no other BlueZ advertisements are registered.
        self.handle = 0

    async def initialize(self):
        features = await self.hci.command(0x2003)
        if len(features) != 8:
            raise RadioError("Invalid LE feature response from the controller.")
        self.extended = bool(int.from_bytes(features, "little") & (1 << 12))

    async def start(self, data):
        if not 1 <= len(data) <= 31:
            raise RadioError("The button advertisement must fit in 31 bytes.")
        if self.active or self.configured:
            raise RadioError("A button advertisement is already active.")
        own_type = 1 if self.address_type == "random" else 0
        if self.extended:
            # Legacy ADV_NONCONN_IND on the primary 1M PHY, 100 ms interval.
            parameters = struct.pack("<BH", self.handle, 0x10)
            parameters += (160).to_bytes(3, "little") * 2
            parameters += bytes((7, own_type, 0)) + bytes(6)
            parameters += bytes((0, 0x7f, 1, 0, 1, 0, 0))
            await self.hci.command(0x2036, parameters)
            self.configured = True
            if own_type:
                await self.hci.command(0x2035, bytes((self.handle,)) + self.serial[::-1])
            await self.hci.command(0x2037, bytes((self.handle, 3, 1, len(data))) + data)
            duration = max(1, round(self.seconds * 100))
            # Controller-side timeout also bounds the burst if the process exits.
            await self.hci.command(0x2039, struct.pack("<BBBHB", 1, 1, self.handle, duration, 0))
        else:
            await self.hci.command(0x200a, b"\x00")
            self.configured = True
            if own_type:
                await self.hci.command(0x2005, self.serial[::-1])
            await self.hci.command(0x2006, struct.pack("<HHBBB6sBB", 160, 160, 3,
                                                      own_type, 0, bytes(6), 7, 0))
            await self.hci.command(0x2008, bytes((len(data),)) + data.ljust(31, b"\x00"))
            await self.hci.command(0x2009, bytes(32))
            await self.hci.command(0x200a, b"\x01")
        self.active = True

    async def stop(self):
        if not self.configured:
            return
        if self.extended:
            await self.hci.command(0x2039, struct.pack("<BBBHB", 0, 1, self.handle, 0, 0))
            await self.hci.command(0x203c, bytes((self.handle,)))
        else:
            await self.hci.command(0x200a, b"\x00")
        self.active = self.configured = False

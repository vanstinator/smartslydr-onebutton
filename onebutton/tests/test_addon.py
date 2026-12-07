"""Packet, persistence, command-response and lifecycle tests without Bluetooth hardware."""

import asyncio
import json
import hashlib
from pathlib import Path
import socket
import sqlite3
import struct
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

from commands import StdinCommands
from controller import Controller
from protocol import advertising_data, button_name, enrollment_nonce, manufacturer_data, pairing_command
from radio import HCI, Radio, RadioError
from state import StateError, Store

SERIAL = bytes.fromhex("c123456789ab")
MODE = bytes.fromhex("030106")
SECRET = b"\x02\x0a" + bytes(range(10))
SEED = b"\x01\x04" + struct.pack("<I", 0x6553f100)
OPTIONS = {"battery_percent": 100, "press_seconds": 0.001}


def pair(store, seed=SEED):
    for command in (MODE, SECRET, seed):
        store.write_pairing(command)


class ProtocolTests(unittest.TestCase):
    def test_independent_openssl_vector_and_full_advertisement(self):
        # OpenSSL HMAC-SHA1: fbb094702629bf7ba92bddfa04054d94c91f6ace.
        data = manufacturer_data(bytes(range(10)), 0x6553f100, 6, 0xab, 7)
        self.assertEqual(len(data), 27)
        self.assertEqual(data[:8], bytes.fromhex("1aff590002150664"))
        self.assertEqual(int.from_bytes(data[8:12], "little"), 596447)
        self.assertEqual(data[12:22], bytes.fromhex("070600f153650600efab"))
        packet = advertising_data(bytes(range(10)), 0x6553f100, 6, 0xab, 7)
        self.assertEqual(packet, b"\x02\x01\x06" + data)
        self.assertEqual(len(packet), 30)
        self.assertEqual(button_name(SERIAL), "OB789-07")

    def test_invalid_pairing_commands(self):
        for command in (b"", b"\x04\x00", b"\x03\x02\x06", b"\x02\x0a\x01", b"\x01\x04"):
            with self.subTest(command_length=len(command)), self.assertRaises(ValueError):
                pairing_command(command)

    def test_complete_advertisements_match_original_arm_firmware_execution(self):
        # Captured by executing OB_7's HMAC and full advertising encoder in Unicorn.
        # Only the final sd_ble_gap_adv_set_configure call was intercepted.
        vectors = [
            (1, 5, 17, 0, "0201061aff590002150564e50b0f000006010000000500ef1133020304c3"),
            (42, 5, 17, 7, "0201061aff59000215056430e4090007062a0000000500ef1133020304c3"),
            (1700000000, 6, 171, 7,
             "0201061aff590002150664df190900070600f153650600efab33020304c3"),
        ]
        for counter, mode, nonce, sequence, expected in vectors:
            with self.subTest(counter=counter, mode=mode):
                actual = advertising_data(bytes(range(10)), counter, mode, nonce, sequence)
                self.assertEqual(actual.hex(), expected)

    def test_firmware_reset_nonce_including_fallback_and_wrap(self):
        self.assertEqual(enrollment_nonce(35), 17)
        self.assertEqual(enrollment_nonce(0), 0xba)
        self.assertEqual(enrollment_nonce(0xf10), 15)

    def test_split_and_concatenated_supervisor_json(self):
        commands = StdinCommands()
        self.assertEqual(commands.feed('{"comm'), [])
        self.assertEqual(commands.feed('and":"press"}"status"\n{"command":"pair"}'),
                         ["press", "status", "pair"])
        with self.assertRaises(ValueError):
            commands.feed('{"command":"unsupported"}')


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.store = Store(self.directory.name, SERIAL)

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def test_credentials_and_counter_survive_restart(self):
        pair(self.store)
        first, counter = self.store.reserve_press(100)
        self.assertEqual(counter, 1)
        self.store.close()
        self.store = Store(self.directory.name, SERIAL)
        second, next_counter = self.store.reserve_press(100)
        self.assertEqual(next_counter, counter + 1)
        self.assertNotEqual(first, second)
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)

    def test_partial_pairing_never_uses_an_old_secret(self):
        pair(self.store)
        self.store.write_pairing(bytes.fromhex("030107"))
        self.store.write_pairing(SEED)
        with self.assertRaises(StateError):
            self.store.reserve_press(100)
        self.store.write_pairing(SECRET)
        self.assertFalse(self.store.pending)
        self.assertEqual(self.store.get("active")["mode"], 7)

    def test_retry_and_identical_pairing_do_not_rewind_counter(self):
        pair(self.store)
        self.store.reserve_press(100)
        self.assertTrue(self.store.write_pairing(SEED))
        pair(self.store)
        self.assertEqual(self.store.reserve_press(100)[1], 2)
        pair(self.store, b"\x01\x04" + struct.pack("<I", 0x6653f100))
        self.assertEqual(self.store.reserve_press(100)[1], 1)

    def test_disk_failure_returns_no_packet_and_rolls_back(self):
        pair(self.store)
        with patch.object(self.store, "put", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(sqlite3.OperationalError):
                self.store.reserve_press(100)
        self.assertEqual(self.store.reserve_press(100)[1], 1)

    def test_different_adapter_is_rejected(self):
        with self.assertRaises(StateError):
            Store(self.directory.name, bytes.fromhex("cabcdef12345"))

    def test_unpaired_cannot_press(self):
        with self.assertRaises(StateError):
            self.store.reserve_press(100)

    def test_realistic_pairing_value_is_not_the_initial_press_counter(self):
        pair(self.store, b"\x01\x04" + (35).to_bytes(4, "little"))
        packet, counter = self.store.reserve_press(100)
        self.assertEqual(counter, 1)
        self.assertEqual(packet[:3], bytes.fromhex("020106"))
        self.assertEqual(int.from_bytes(packet[17:21], "little"), 1)
        self.assertEqual(packet[24], 17)
        # OpenSSL: f386b9e207d70492ff770befa52c821e7caaeb48 -> 508271.
        self.assertEqual(int.from_bytes(packet[11:15], "little"), 508271)

    def test_upgrade_keeps_pairing_and_advances_old_counter_without_rewinding(self):
        pair(self.store, b"\x01\x04" + (35).to_bytes(4, "little"))
        old = self.store.get("active")
        old.pop("packet_version")
        old.pop("nonce")
        old["counter"] = 38
        self.store.put("active", old)
        packet, counter = self.store.reserve_press(100)
        self.assertEqual(counter, 38)
        self.assertEqual(packet[24], 17)
        saved = self.store.get("active")
        self.assertEqual(saved["counter"], 39)
        self.assertEqual(saved["secret"], old["secret"])
        self.assertEqual(saved["fingerprint"], old["fingerprint"])
        self.assertEqual(saved["packet_version"], 2)


class RadioTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_commands_include_full_data_and_identity_address_type(self):
        hci = SimpleNamespace(command=AsyncMock(return_value=bytes(8)))
        radio = Radio(hci, SERIAL, "public", 1.5)
        await radio.initialize()
        data = advertising_data(bytes(range(10)), 1, 6, 0xab, 0)
        await radio.start(data)
        calls = hci.command.call_args_list
        self.assertEqual(calls[1].args, (0x200a, b"\x00"))
        self.assertEqual(len(calls[2].args[1]), 15)
        self.assertEqual(calls[2].args[1][4:7], b"\x03\x00\x00")
        self.assertEqual(calls[3].args, (0x2008, b"\x1e" + data + b"\x00"))
        self.assertEqual(calls[4].args, (0x2009, bytes(32)))
        self.assertEqual(calls[5].args, (0x200a, b"\x01"))
        await radio.stop()
        self.assertEqual(hci.command.call_args.args, (0x200a, b"\x00"))

    async def test_extended_api_uses_legacy_pdu_and_controller_timeout(self):
        hci = SimpleNamespace(command=AsyncMock(return_value=(1 << 12).to_bytes(8, "little")))
        radio = Radio(hci, SERIAL, "random", 1.5)
        await radio.initialize()
        data = bytes(range(30))
        await radio.start(data)
        calls = hci.command.call_args_list
        self.assertEqual(calls[1].args[0], 0x2036)
        self.assertEqual(len(calls[1].args[1]), 25)
        self.assertEqual(calls[1].args[1][:3], b"\x00\x10\x00")
        self.assertEqual(calls[1].args[1][10], 1)
        self.assertEqual(calls[2].args, (0x2035, b"\x00" + SERIAL[::-1]))
        self.assertEqual(calls[3].args, (0x2037, b"\x00\x03\x01\x1e" + data))
        self.assertEqual(calls[4].args, (0x2039, bytes.fromhex("010100960000")))
        await radio.stop()
        self.assertEqual(hci.command.call_args.args, (0x203c, b"\x00"))

    async def test_rejected_enable_leaves_cleanup_state(self):
        async def command(opcode, data=b""):
            if opcode == 0x200a and data == b"\x01":
                raise RadioError("Controller rejected enable.")
            return b""
        hci = SimpleNamespace(command=AsyncMock(side_effect=command))
        radio = Radio(hci, SERIAL, "public", 1.5)
        with self.assertRaises(RadioError):
            await radio.start(bytes(30))
        self.assertFalse(radio.active)
        self.assertTrue(radio.configured)
        await radio.stop()
        self.assertFalse(radio.configured)

    async def test_actual_hci_response_parser_rejects_status_and_ignores_other_opcodes(self):
        client, server = socket.socketpair(type=socket.SOCK_DGRAM)
        client.setblocking(False)
        server.setblocking(False)
        hci = HCI(0, timeout=0.2)
        hci.sock = client
        loop = asyncio.get_running_loop()
        async def respond():
            self.assertEqual(await loop.sock_recv(server, 260), bytes.fromhex("01082001ff"))
            await loop.sock_sendall(server, bytes.fromhex("040e0401092000"))
            await loop.sock_sendall(server, bytes.fromhex("040e040108200c"))
        task = asyncio.create_task(respond())
        try:
            with self.assertRaisesRegex(RadioError, "0x2008.*0x0c"):
                await hci.command(0x2008, b"\xff")
            await task
        finally:
            hci.close()
            server.close()

    async def test_hci_timeout_is_an_error(self):
        client, server = socket.socketpair(type=socket.SOCK_DGRAM)
        client.setblocking(False)
        hci = HCI(0, timeout=0.005)
        hci.sock = client
        try:
            with self.assertRaisesRegex(RadioError, "timed out"):
                await hci.command(0x2003)
        finally:
            hci.close()
            server.close()


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = TemporaryDirectory()
        self.store = Store(self.directory.name, SERIAL)
        self.bluez = SimpleNamespace(adapter="hci0", address="C1:23:45:67:89:AB", advertising=True,
                                     start_discovery=AsyncMock(), stop_discovery=AsyncMock(),
                                     require_idle_radio=AsyncMock())
        async def start():
            self.bluez.advertising = True
        async def stop():
            self.bluez.advertising = False
        self.bluez.start_discovery.side_effect = start
        self.bluez.stop_discovery.side_effect = stop
        self.radio = SimpleNamespace(extended=False, start=AsyncMock(), stop=AsyncMock())
        self.controller = Controller(self.bluez, self.store, self.radio, OPTIONS)
        self.controller.emit = Mock()

    async def asyncTearDown(self):
        self.store.close()
        self.directory.cleanup()

    async def test_app_pairing_press_then_quiet_idle(self):
        peer = {"device": SimpleNamespace(value="/org/bluez/hci0/dev_PHONE")}
        for value in (MODE, SECRET, SEED):
            self.controller.write("Temp", value, peer)
        result = await self.controller.command("press")
        self.radio.start.assert_awaited_once()
        self.assertEqual(len(self.radio.start.call_args.args[0]), 30)
        self.radio.stop.assert_awaited_once()
        self.bluez.start_discovery.assert_not_awaited()
        self.assertFalse(self.bluez.advertising)
        self.assertTrue(result["last_press"]["controller_accepted"])
        self.assertEqual(result["last_press"]["door_response"], "unknown")
        actual_body = self.radio.start.call_args.args[0][7:]
        self.assertEqual(result["last_press"]["manufacturer_sha256"],
                         hashlib.sha256(actual_body).hexdigest())
        self.assertNotIn(SECRET.hex(), str(self.controller.emit.call_args_list))

    async def test_busy_adapter_is_not_interrupted_or_counter_reserved(self):
        pair(self.store)
        self.bluez.require_idle_radio.side_effect = RuntimeError("Another service is advertising.")
        with self.assertRaises(RuntimeError):
            await self.controller.command("press")
        self.radio.start.assert_not_awaited()
        self.bluez.start_discovery.assert_awaited_once()
        self.assertEqual(self.store.get("active")["counter"], 1)

    async def test_radio_failure_consumes_counter_and_returns_to_quiet_idle(self):
        pair(self.store)
        self.radio.start.side_effect = RadioError("Rejected.")
        with self.assertRaisesRegex(RuntimeError, "Rejected"):
            await self.controller.command("press")
        self.assertIsNone(self.controller.last_press)
        self.assertEqual(self.store.get("active")["counter"], 2)
        self.bluez.start_discovery.assert_not_awaited()

    async def test_disk_failure_prevents_radio_submission(self):
        pair(self.store)
        with patch.object(self.store, "reserve_press", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(RuntimeError):
                await self.controller.command("press")
        self.radio.start.assert_not_awaited()
        self.bluez.start_discovery.assert_awaited_once()

    async def test_concurrent_press_is_rejected(self):
        async with self.controller.lock:
            with self.assertRaisesRegex(RuntimeError, "already in progress"):
                await self.controller.command("press")
        self.radio.start.assert_not_awaited()

    async def test_cancelled_press_cleans_up(self):
        pair(self.store)
        self.controller.options = OPTIONS | {"press_seconds": 30}
        task = asyncio.create_task(self.controller.command("press"))
        while not self.radio.start.await_count:
            await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.radio.stop.assert_awaited_once()
        self.bluez.start_discovery.assert_not_awaited()

    async def test_pairing_window_phone_ownership_and_secret_not_readable(self):
        a = {"device": SimpleNamespace(value="phone_a")}
        b = {"device": SimpleNamespace(value="phone_b")}
        self.controller.write("Temp", MODE, a)
        with self.assertRaises(PermissionError):
            self.controller.write("Temp", SECRET, b)
        self.controller.pairing_until = 0
        with self.assertRaises(PermissionError):
            self.controller.write("Temp", SECRET, a)
        await self.controller.command("pair")
        for value in (MODE, SECRET, SEED):
            self.controller.write("Temp", value, b)
        self.assertEqual(self.controller.read("Temp"), b"\x00")

    async def test_cleanup_failure_blocks_another_press_and_discovery_restart(self):
        pair(self.store)
        self.radio.stop.side_effect = RadioError("Controller unresponsive.")
        with self.assertRaisesRegex(RuntimeError, "cleanup failed"):
            await self.controller.command("press")
        self.bluez.start_discovery.assert_not_awaited()
        self.assertFalse(self.controller.status()["radio_ready"])
        with self.assertRaisesRegex(RuntimeError, "Restart"):
            await self.controller.command("press")
        self.radio.start.assert_awaited_once()

    async def test_paired_restart_stays_quiet_until_pairing_explicitly_opened(self):
        pair(self.store)
        self.bluez.advertising = False
        controller = Controller(self.bluez, self.store, self.radio, OPTIONS)
        controller.emit = Mock()
        await controller.reconcile_discovery()
        self.bluez.start_discovery.assert_not_awaited()
        await controller.command("pair")
        self.bluez.start_discovery.assert_awaited_once()
        self.assertTrue(controller.pairing_open)

    async def test_pairing_timeout_stops_setup_advertisement_once(self):
        self.controller.pairing_until = 0
        await self.controller.reconcile_discovery()
        self.assertFalse(self.bluez.advertising)
        await self.controller.reconcile_discovery()
        self.bluez.stop_discovery.assert_awaited_once()

    async def test_final_pairing_write_schedules_setup_advertisement_to_stop(self):
        peer = {"device": SimpleNamespace(value="phone")}
        for value in (MODE, SECRET, SEED):
            self.controller.write("Temp", value, peer)
        self.assertLessEqual(self.controller.status()["pairing_seconds"], 2)
        self.controller.pairing_until = 0
        await self.controller.reconcile_discovery()
        self.assertFalse(self.bluez.advertising)


if __name__ == "__main__":
    unittest.main()

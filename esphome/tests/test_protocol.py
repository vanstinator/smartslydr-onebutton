"""Compare compiled ESPHome C++ protocol code to Python and original ARM fixtures."""

from pathlib import Path
import os
import random
import shlex
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "onebutton/rootfs/app"))
from protocol import advertising_data


class ComponentProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.runner = str(Path(cls.directory.name) / "protocol_runner")
        openssl = shlex.split(subprocess.check_output(
            ["pkg-config", "--cflags", "--libs", "openssl"], text=True))
        command = [os.environ.get("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
                   "-I", str(ROOT / "esphome/components/smartslydr_button"),
                   str(Path(__file__).with_name("protocol_runner.cpp")), "-o", cls.runner, *openssl]
        subprocess.run(command, check=True)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def packet(self, key, counter, slot, nonce, sequence, battery=100, kind="press"):
        return subprocess.check_output([self.runner, key.hex(), str(counter), str(slot),
                                        str(nonce), str(sequence), str(battery), kind], text=True).strip()

    def test_provisioning_retries_incomplete_transactions_and_durable_state(self):
        subprocess.run([self.runner], check=True, capture_output=True)

    def test_original_firmware_vectors(self):
        vectors = [
            (1, 5, 17, 0, "0201061aff590002150564e50b0f000006010000000500ef1133020304c3"),
            (42, 5, 17, 7, "0201061aff59000215056430e4090007062a0000000500ef1133020304c3"),
            (1700000000, 6, 171, 7,
             "0201061aff590002150664df190900070600f153650600efab33020304c3"),
        ]
        for counter, slot, nonce, sequence, expected in vectors:
            with self.subTest(counter=counter, slot=slot):
                self.assertEqual(self.packet(bytes(range(10)), counter, slot, nonce, sequence), expected)

    def test_varied_keys_counters_slots_nonce_sequence_and_battery_match_python(self):
        rng = random.Random(0x0b07)
        for _ in range(80):
            key = rng.randbytes(10)
            counter = rng.randrange(1, 0xffffffff)
            slot, nonce, sequence = [rng.randrange(256) for _ in range(3)]
            battery = rng.randrange(101)
            expected = advertising_data(key, counter, slot, nonce, sequence, battery).hex()
            self.assertEqual(self.packet(key, counter, slot, nonce, sequence, battery), expected)

    def test_original_firmware_startup_template(self):
        self.assertEqual(self.packet(bytes(10), 1, 5, 17, 0, kind="boot"),
                         "0201061aff590002150564233445566778899aabbccd00eff033020304c3")


if __name__ == "__main__":
    unittest.main(verbosity=2)

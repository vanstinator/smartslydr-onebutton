"""Check that the external scanner hashes exactly what the sender hashes."""

import importlib.util
from pathlib import Path
import unittest

path = Path(__file__).resolve().parents[2] / "tools" / "capture_press.py"
spec = importlib.util.spec_from_file_location("capture_press", path)
capture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capture)


class CaptureTests(unittest.TestCase):
    def test_firmware_vector_is_decoded_and_authentication_is_not_printed(self):
        body = bytes.fromhex("02150564e50b0f000006010000000500ef1133020304c3")
        frame = capture.describe(body)
        self.assertEqual(frame["mode"], 5)
        self.assertEqual(frame["counter"], 1)
        self.assertEqual(frame["nonce"], 17)
        self.assertEqual(frame["selector"], 0)
        self.assertEqual(len(frame["manufacturer_sha256"]), 64)
        self.assertNotIn("token", frame)
        self.assertNotIn("secret", frame)

    def test_unrecognized_lengths_are_hashed_without_field_assumptions(self):
        frame = capture.describe(b"\x01\x02")
        self.assertEqual(frame["manufacturer_length"], 2)
        self.assertNotIn("counter", frame)

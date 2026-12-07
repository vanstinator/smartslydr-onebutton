"""Check the actual D-Bus property declaration with the production dependency."""

import importlib.util
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))
HAVE_DBUS = importlib.util.find_spec("dbus_next") is not None


@unittest.skipUnless(HAVE_DBUS, "Install requirements.txt for D-Bus property tests")
class AdvertisementTests(unittest.TestCase):
    def test_bluez_can_read_signed_tx_power_property(self):
        from bluez import Advertisement

        advertisement = Advertisement(bytes.fromhex("c123456789ab"))
        self.assertEqual(advertisement.TxPower, 0)
        advertisement.TxPower = -6
        self.assertEqual(advertisement.TxPower, -6)
        properties = {p.name: p.signature for p in advertisement.introspect().properties}
        self.assertEqual(properties["TxPower"], "n")

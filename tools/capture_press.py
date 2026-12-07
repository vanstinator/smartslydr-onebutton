# /// script
# requires-python = ">=3.10"
# dependencies = ["bleak>=0.22,<3"]
# ///
"""Observe OneButton advertisements from a second Bluetooth radio, without connecting."""

import argparse
import asyncio
import hashlib
import json
import time

VENDOR = 0x0059
SERVICE = "a5c1c000-cc20-ba91-0c1a-ef3f9e643d79"


def describe(body):
    result = {"manufacturer_length": len(body),
              "manufacturer_sha256": hashlib.sha256(body).hexdigest()}
    if len(body) == 23:
        result.update(frame_type=body[:2].hex(), mode=body[2], battery=body[3],
                      sequence=body[8], marker=body[9],
                      counter=int.from_bytes(body[10:14], "little"),
                      repeated_mode=body[14], selector=body[15],
                      reserved=body[16], nonce=body[17], tail=body[18:].hex())
    return result


async def capture(seconds):
    from bleak import BleakScanner

    seen = set()
    def detected(device, advertisement):
        body = advertisement.manufacturer_data.get(VENDOR)
        name = advertisement.local_name or device.name or ""
        if body is None:
            if not (name.startswith("OB") or SERVICE in advertisement.service_uuids):
                return
            identity = (device.address, "setup", name)
            details = {"event": "setup_advertisement"}
        else:
            body = bytes(body)
            identity = (device.address, body)
            details = {"event": "manufacturer_advertisement", **describe(body)}
        if identity in seen:
            return
        seen.add(identity)
        print(json.dumps({"ts": time.time(), "id": device.address, "name": name,
                          "rssi": advertisement.rssi, **details}), flush=True)

    print("Listening only. No Bluetooth connections or writes will be made.", flush=True)
    print("Press the add-on once, then the original OneButton once. Ctrl-C stops capture.", flush=True)
    async with BleakScanner(detection_callback=detected, scanning_mode="active"):
        await asyncio.sleep(seconds)
    print(json.dumps({"event": "capture_finished", "unique_frames": len(seen)}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=120)
    args = parser.parse_args()
    if not 1 <= args.seconds <= 600:
        parser.error("seconds must be between 1 and 600")
    try:
        asyncio.run(capture(args.seconds))
    except KeyboardInterrupt:
        pass

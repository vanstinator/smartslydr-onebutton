"""Pairing and press lifecycle shared by the ingress UI and Home Assistant actions."""

import asyncio
import hashlib
import json
import time

from protocol import button_name, pairing_command


def emit(event, **details):
    print(json.dumps({"ts": time.time(), "event": event, **details}), flush=True)


class Controller:
    def __init__(self, bluez, store, radio, options):
        self.bluez, self.store, self.radio = bluez, store, radio
        self.options = options
        self.lock = asyncio.Lock()
        self.pairing_until = time.monotonic() + 600 if not store.paired else 0
        self.pairing_peer = None
        self.last_press = None
        self.last_error = None
        self.discovery_error = None
        self.radio_error = None
        self.emit = emit

    @property
    def pairing_open(self):
        return time.monotonic() < self.pairing_until

    def status(self):
        return {"adapter": self.bluez.adapter, "address": self.bluez.address,
                "serial": self.store.serial.hex().upper(), "name": button_name(self.store.serial),
                "paired": self.store.paired, "pairing_incomplete": self.store.pending,
                "pairing_seconds": max(0, round(self.pairing_until - time.monotonic())),
                "busy": self.lock.locked(), "discovery": self.bluez.advertising,
                "radio_api": "extended" if self.radio.extended else "legacy",
                "last_press": self.last_press, "last_error": self.last_error,
                "discovery_error": self.discovery_error, "radio_ready": self.radio_error is None,
                "addon_version": "0.1.3"}

    def read(self, field):
        if field == "SERIAL":
            return self.store.serial
        if field == "LED":
            return bytes((self.store.get("led", 0),))
        # The app doesn't need a secret readback to finish provisioning.
        return b"\x00"

    def write(self, field, value, options):
        if self.lock.locked():
            raise PermissionError("A button press is in progress.")
        if not self.pairing_open:
            raise PermissionError("Open pairing from the add-on's web page first.")
        complete = False
        if field == "LED":
            if len(value) != 1:
                raise ValueError("Expected a single LED byte.")
            self.store.put("led", value[0])
        elif field == "Temp":
            pairing_command(value)
            peer = options["device"].value if "device" in options else None
            if peer is None:
                raise PermissionError("A provisioning peer is required.")
            if self.pairing_peer not in (None, peer):
                raise PermissionError("Another phone is already pairing.")
            complete = self.store.write_pairing(value)
            self.pairing_peer = peer
            if complete:
                # Leave time for the final ATT reply before stopping setup advertising.
                self.pairing_until = min(self.pairing_until, time.monotonic() + 2)
        else:
            raise PermissionError("Read-only characteristic.")
        self.emit("write", field=field, length=len(value), result="saved", pairing_complete=complete)

    async def reconcile_discovery(self):
        if self.lock.locked() or self.radio_error:
            return
        async with self.lock:
            if self.pairing_open:
                await self.bluez.start_discovery()
            elif self.bluez.advertising:
                await self.bluez.stop_discovery()
                self.emit("pairing_advertising_stopped", paired=self.store.paired)
            self.discovery_error = None

    async def command(self, name):
        if name == "status":
            return self.status()
        if name not in ("pair", "press"):
            raise ValueError("Use press, pair, or status.")
        if self.radio_error:
            raise RuntimeError(self.radio_error)
        if self.lock.locked():
            raise RuntimeError("A button press is already in progress.")
        async with self.lock:
            if name == "pair":
                await self.bluez.start_discovery()
                self.pairing_peer = None
                self.pairing_until = time.monotonic() + 600
                self.emit("pairing_opened", seconds=600, name=button_name(self.store.serial))
                return self.status()
            error = None
            try:
                await self.bluez.stop_discovery()
                await self.bluez.require_idle_radio()
                data, counter = self.store.reserve_press(self.options["battery_percent"])
                self.pairing_until = 0
                await self.radio.start(data)
                fingerprint = hashlib.sha256(data[7:]).hexdigest()
                self.last_press = {"ts": time.time(), "counter": counter,
                                   "controller_accepted": True, "door_response": "unknown",
                                   "manufacturer_sha256": fingerprint}
                self.last_error = None
                self.emit("button_press", counter=counter, length=len(data),
                          address=self.bluez.address, controller_accepted=True, door_response="unknown",
                          packet_version=self.store.get("active")["packet_version"],
                          nonce=data[24], mode=data[9], sequence=data[15],
                          manufacturer_sha256=fingerprint)
                await asyncio.sleep(self.options["press_seconds"])
            except Exception as exc:
                self.last_error = safe_error(exc)
                self.emit("press_failed", error=self.last_error)
                error = self.last_error
            finally:
                # A failed data/enable command can leave a configured advertising set.
                try:
                    await self.radio.stop()
                except Exception as exc:
                    self.emit("radio_cleanup_failed", error=safe_error(exc))
                    self.radio_error = "Radio cleanup failed. Restart the add-on before pressing again."
                    self.last_error = error = self.radio_error
                if self.radio_error is None and self.pairing_open:
                    try:
                        await self.bluez.start_discovery()
                        self.discovery_error = None
                    except Exception as exc:
                        self.discovery_error = safe_error(exc)
                        self.emit("discovery_restore_failed", error=self.discovery_error)
            if error:
                raise RuntimeError(error)
            return self.status()


def safe_error(exc):
    # Pairing secrets and provisioning command contents never belong in logs.
    if isinstance(exc, (RuntimeError, ValueError, PermissionError)):
        return str(exc)
    return f"{type(exc).__name__}: operation failed; check adapter access and persistent storage."

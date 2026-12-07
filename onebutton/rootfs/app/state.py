"""Durable provisioning and counter reservations in the add-on's private /data."""

import json
import os
from pathlib import Path
import sqlite3

from protocol import PACKET_VERSION, advertising_data, enrollment_nonce, pairing_command, pairing_fingerprint


class StateError(RuntimeError):
    pass


class Store:
    def __init__(self, directory, serial):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(directory, 0o700)
        self.path = directory / "onebutton.sqlite3"
        self.db = sqlite3.connect(self.path, isolation_level=None)
        os.chmod(self.path, 0o600)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.serial = serial
        saved = self.get("serial")
        if saved is not None and saved != serial.hex():
            self.db.close()
            raise StateError("This pairing belongs to a different adapter. Select the original adapter.")
        self.put("serial", serial.hex())

    def close(self):
        self.db.close()

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return default if row is None else json.loads(row[0])

    def put(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value)))

    @property
    def paired(self):
        return self.get("active") is not None

    @property
    def pending(self):
        return self.get("pending") is not None

    def write_pairing(self, value):
        op, payload = pairing_command(value)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            pending = self.get("pending")
            if op == 3:
                pending = {"3": payload.hex()}
            elif pending is None:
                active = self.get("active")
                if active is not None and (
                    (op == 1 and int.from_bytes(payload, "little") == active["seed"])
                    or (op == 2 and payload.hex() == active["secret"])
                ):
                    # A lost ATT response can cause the app to repeat the final write.
                    self.db.execute("COMMIT")
                    return True
                raise StateError("Start pairing with the mode command first.")
            else:
                pending[str(op)] = payload.hex()
            complete = all(str(i) in pending for i in (1, 2, 3))
            if complete:
                secret = bytes.fromhex(pending["2"])
                seed = int.from_bytes(bytes.fromhex(pending["1"]), "little")
                mode = bytes.fromhex(pending["3"])[0]
                fingerprint = pairing_fingerprint(secret, seed, mode)
                active = self.get("active", {})
                if active.get("fingerprint") != fingerprint:
                    self.put("active", {
                        "secret": secret.hex(), "seed": seed, "mode": mode,
                        # OB_7 initializes the press counter separately from command 1.
                        "counter": 1, "sequence": 0, "fingerprint": fingerprint,
                        "nonce": enrollment_nonce(seed), "packet_version": PACKET_VERSION,
                    })
                self.db.execute("DELETE FROM settings WHERE key='pending'")
            else:
                self.put("pending", pending)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return complete

    def reserve_press(self, battery):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            active = self.get("active")
            if active is None or self.pending:
                raise StateError("Complete pairing in the LycheeThings app before pressing.")
            counter, sequence = active["counter"], active["sequence"]
            if not 0 <= counter < 0xffffffff or not 0 <= sequence <= 255:
                raise StateError("Counter exhausted or invalid. Pair again.")
            if active.get("packet_version") != PACKET_VERSION:
                # Correct old pairing state without reusing a previously reserved counter.
                active.update(nonce=enrollment_nonce(active["seed"]), packet_version=PACKET_VERSION)
            salt = active["nonce"]
            data = advertising_data(bytes.fromhex(active["secret"]), counter,
                                    active["mode"], salt, sequence, battery)
            active.update(counter=counter + 1, sequence=(sequence + 1) & 255)
            self.put("active", active)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return data, counter

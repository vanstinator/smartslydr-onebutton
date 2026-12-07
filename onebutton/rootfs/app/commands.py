"""Decode commands sent through Home Assistant add-on stdin."""

import json


class StdinCommands:
    """Decode both newline-separated terminal input and Supervisor's unframed JSON."""
    def __init__(self):
        self.buffer = ""
        self.decoder = json.JSONDecoder()

    def feed(self, chunk):
        self.buffer += chunk
        if len(self.buffer) > 4096:
            self.buffer = ""
            raise ValueError("Command too long.")
        commands = []
        while self.buffer.strip():
            self.buffer = self.buffer.lstrip()
            try:
                value, end = self.decoder.raw_decode(self.buffer)
            except json.JSONDecodeError:
                break
            self.buffer = self.buffer[end:]
            if isinstance(value, dict):
                value = value.get("command")
            if value not in ("press", "pair", "status"):
                raise ValueError("Use press, pair, or status.")
            commands.append(value)
        return commands

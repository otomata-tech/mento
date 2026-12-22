"""The recording session shared by the CLI, the tray and the recorder process.

The recorder process is the only writer of state.json, which it refreshes
several times a second (heartbeat). The CLI sends it orders through the
control file. A stale heartbeat means the recorder died: the session is
"interrupted" and `stop` finalizes what was captured.
"""

import json
import time
from pathlib import Path

from . import atomic

HEARTBEAT_TIMEOUT = 5  # seconds


class Session:
    def __init__(self, state_dir):
        self.dir = Path(state_dir)
        self.state_file = self.dir / "state.json"
        self.control_file = self.dir / "control"

    # ── Read side (CLI, tray) ────────────────────────────────────────────────

    def read(self):
        try:
            return json.loads(atomic.read(self.state_file))
        except (FileNotFoundError, json.JSONDecodeError):
            return None

    def status(self):
        """idle | starting | recording | paused | stopping | failed | interrupted"""
        st = self.read()
        if st is None:
            return "idle"
        if st["status"] == "failed":
            return "failed"
        if time.time() - st["heartbeat"] > HEARTBEAT_TIMEOUT:
            return "interrupted"
        return st["status"]

    def elapsed(self, st=None):
        """Seconds recorded so far, pauses excluded."""
        st = st or self.read()
        if not st:
            return 0
        seconds = st.get("recorded_s", 0)
        if st["status"] == "recording" and st.get("segment_start"):
            seconds += st["heartbeat"] - st["segment_start"]
        return int(seconds)

    def send(self, command):
        atomic.write(self.control_file, command)

    def wait_for(self, predicate, timeout):
        """Polls the state until predicate(status) holds; returns the last status."""
        deadline = time.time() + timeout
        while True:
            status = self.status()
            if predicate(status) or time.time() > deadline:
                return status
            time.sleep(0.1)

    def clear(self):
        for path in (self.state_file, self.control_file):
            atomic.remove(path)

    # ── Write side (recorder process) ────────────────────────────────────────

    def write(self, **state):
        state["heartbeat"] = time.time()
        atomic.write(self.state_file, json.dumps(state))

    def take_command(self):
        try:
            command = atomic.read(self.control_file).strip()
        except FileNotFoundError:
            return None
        atomic.remove(self.control_file)
        return command or None

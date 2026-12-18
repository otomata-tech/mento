"""What every panel icon shares: it runs the CLI and shows `status --json`.

No third-party import here: on Linux this module is loaded by the system
Python running tray_appindicator.py, outside the package's environment.
"""

import json
import subprocess
import sys
import time

RECENT = 5
LABELS = {"idle": "Idle", "starting": "Starting…", "recording": "Recording", "paused": "Paused",
          "stopping": "Encoding…", "interrupted": "Interrupted — click Stop to recover",
          "failed": "Failed — click Stop to recover", "error": "Error"}
ICONS = {"idle": "idle", "starting": "recording", "recording": "recording", "paused": "paused",
         "stopping": "paused", "interrupted": "interrupted", "failed": "interrupted",
         "error": "interrupted"}
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
# Transcription choices of the menu: "here" is the engine mento picks on this computer
# (TRANSCRIBE_ENGINE cleared: whisperx with an NVIDIA GPU, else local)
TRANSCRIPTION = (("here", "On this computer"), ("voxtral", "Mistral (audio sent to Mistral)"))
NO_MISTRAL = "Mistral — set MISTRAL_API_KEY with 'mento setup'"
ENGINE_TTL = 30  # seconds between two reads of the engine setting
# The full transcription of the last recording, diarized: it replaces the live transcript
REFINE, REFINING = "Refine transcript", "Refining transcript…"
# Meetings recorded in the browser for this computer (`mento pull --auto`): fetched every
# PULL_EVERY seconds while idle, the first time PULL_FIRST seconds after the icon starts
PULL_EVERY, PULL_FIRST = 300, 60


def fmt(seconds):
    h, rest = divmod(int(seconds), 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class Model:
    def __init__(self, cli):
        self.cli = list(cli)
        self.state = {"state": "idle"}
        self.last_warning = None
        self.engine = {"engine": "local", "mistral": False}
        self.engine_at = None
        self.refining = False
        self.pulling = False
        self.pull_at = time.monotonic() + PULL_FIRST

    def call(self, *args):
        """The CLI's result. A CLI that cannot start (gone while `uv tool install` replaces it) is
        a failed call like another, shown as an error: an exception here would stop the icon's
        refresh for good (GLib drops a timer whose callback raises)."""
        try:
            return subprocess.run([*self.cli, *args], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        except OSError as e:
            return subprocess.CompletedProcess([*self.cli, *args], 127, "", f"{self.cli[0]}: {e.strerror}")

    def refresh(self):
        res = self.call("status", "--json")
        if res.returncode != 0:
            self.state = {"state": "error", "error": res.stderr.strip()[:80]}
        else:
            self.state = json.loads(res.stdout)
        return self.state

    @property
    def status(self):
        return self.state["state"]

    def icon_name(self):
        return f"mento-{ICONS[self.status]}"

    def elapsed(self):
        return fmt(self.state.get("elapsed_s", 0)) if self.status in ("recording", "paused") else ""

    def summary(self):
        text = LABELS[self.status]
        if self.status == "error":
            return f"Error: {self.state.get('error', '')}"
        if "id" in self.state:
            text += f" · {fmt(self.state.get('elapsed_s', 0))} · {self.state['id']}"
        return text

    def new_warning(self):
        """The recorder's warning, once each time it changes."""
        warning = self.state.get("warning")
        if warning and warning != self.last_warning:
            self.last_warning = warning
            return warning
        if not warning:
            self.last_warning = None
        return None

    def visible(self, action):
        st = self.status
        return {"start": st == "idle", "pause": st == "recording", "resume": st == "paused",
                "stop": st in ("recording", "paused", "interrupted", "failed"),
                "refine": st == "idle"}[action]

    def run(self, *args):
        """(ok, message) of a CLI action: the last line it printed, its error on failure."""
        res = self.call(*args)
        ok = res.returncode == 0
        msg = (res.stdout if ok else res.stderr or res.stdout).strip().splitlines()
        return ok, (msg[-1] if msg else args[0])

    # ── Refine ───────────────────────────────────────────────────────────────

    def refine_label(self):
        return REFINING if self.refining else REFINE

    def refine(self):
        """`mento refine last`, minutes long: (ok, message). Run apart from the other actions,
        which stay available meanwhile."""
        if self.refining:
            return False, "the transcript is already being refined"
        self.refining = True
        try:
            return self.run("refine", "last")
        finally:
            self.refining = False

    # ── Web recordings ───────────────────────────────────────────────────────

    def pull_due(self):
        """True once it is time to fetch the web recordings: idle (no recording, nothing being
        refined, no fetch running) and PULL_EVERY seconds since the last one. The fetch is then
        marked as running, so the next ticks wait for it: call pull() next."""
        if self.status != "idle" or self.pulling or self.refining or time.monotonic() < self.pull_at:
            return False
        self.pulling = True
        return True

    def pull(self):
        """`mento pull --auto`, minutes long when there is something to transcribe: (ok,
        message), message None when there was nothing to do (no token, nothing waiting)."""
        self.pulling = True
        try:
            res = self.call("pull", "--auto")
        finally:
            self.pulling = False
            self.pull_at = time.monotonic() + PULL_EVERY
        lines = (res.stdout if res.returncode == 0 else res.stderr or res.stdout).strip().splitlines()
        return res.returncode == 0, (lines[-1] if lines else None)

    # ── Transcription engine ─────────────────────────────────────────────────

    def refresh_engine(self, force=False):
        """`mento engine --json`, read again every ENGINE_TTL seconds."""
        if force or self.engine_at is None or time.monotonic() - self.engine_at > ENGINE_TTL:
            res = self.call("engine", "--json")
            if res.returncode == 0:
                self.engine = json.loads(res.stdout)
            self.engine_at = time.monotonic()
        return self.engine

    def transcription(self):
        """The checked choice of TRANSCRIPTION."""
        return "voxtral" if self.engine["engine"] == "voxtral" else "here"

    def transcription_label(self, choice):
        if choice == "voxtral" and not self.engine["mistral"]:
            return NO_MISTRAL
        return dict(TRANSCRIPTION)[choice]

    def can_choose(self, choice):
        return choice == "here" or self.engine["mistral"]

    def set_transcription(self, choice):
        """(ok, message); nothing is written when the choice is already the current one."""
        if choice == self.transcription():
            return True, ""
        ok, msg = self.run("engine", "auto" if choice == "here" else choice)
        self.refresh_engine(force=True)
        return ok, msg

    def recent(self):
        res = self.call("list", "--json", "--limit", str(RECENT))
        return json.loads(res.stdout) if res.returncode == 0 else []

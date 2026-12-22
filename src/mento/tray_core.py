"""What every panel icon shares: it runs the CLI and shows `status --json`.

No third-party import here: on Linux this module is loaded by the system
Python running tray_appindicator.py, outside the package's environment.
"""

import json
import subprocess
import sys
import threading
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
# Recent recordings: read again when the recording state changes, after an action, and every
# RECENT_TTL seconds (a transcript finished meanwhile); pystray rebuilds its menu every second
RECENT_TTL = 300
WATCH_RETRY = 5  # seconds between two starts of `mento status --watch`, when it keeps ending
# The full transcription of the last recording, diarized: it replaces the live transcript
REFINE, REFINING = "Refine transcript", "Refining transcript…"
DICTATING = "Dictating"
# Meetings recorded in the browser for this computer (`mento pull --auto`): fetched every
# PULL_EVERY seconds while idle, the first time PULL_FIRST seconds after the icon starts
PULL_EVERY, PULL_FIRST = 300, 60
# Finished meetings, once this computer is connected to mento.cc (`mento auto-push`)
SENDING = ((True, "Send to mento.cc (transcript and audio)"), (False, "Keep on this computer"))
ASK_SENDING = ("Send your finished meetings (transcript and audio) to your mento.cc account by themselves? "
               "Choose in this icon's menu: Finished meetings.")
PUSH_EVERY = 300  # seconds between two tries to send the meetings mento.cc lacks (`to_send`)


def not_started(cli, e):
    """Why the CLI did not start, the cause first: the menu cuts the text at 80 characters, and a
    long path (macOS temporary folders) would push the cause out."""
    return f"mento: {e.strerror} ({cli[0]})"


def fmt(seconds):
    h, rest = divmod(int(seconds), 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class Model:
    def __init__(self, cli):
        self.cli = list(cli)
        self.state = {"state": "idle"}
        self.watcher = None  # `mento status --json --watch`, kept open
        self.request = None  # a recording asked for from a Claude session, waiting
        self.watcher_at = None
        self.recent_rows, self.recent_at = [], None
        self.last_warning = None
        self.engine = {"engine": "local", "mistral": False}
        self.refining = False
        self.pulling = False
        self.pull_at = time.monotonic() + PULL_FIRST
        self.auto_push = {"connected": False, "on": False, "asked": False}
        self.sending_asked = False
        self.pushing = False
        self.push_at = time.monotonic() + PULL_FIRST
        self.requested = None  # the last recording asked for remotely that was started

    def call(self, *args):
        """The CLI's result. A CLI that cannot start (gone while `uv tool install` replaces it) is
        a failed call like another, shown as an error: an exception here would stop the icon's
        refresh for good (GLib drops a timer whose callback raises)."""
        try:
            return subprocess.run([*self.cli, *args], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        except OSError as e:
            return subprocess.CompletedProcess([*self.cli, *args], 127, "", not_started(self.cli, e))

    def refresh(self):
        """The latest line of `mento status --json --watch`: one process kept open, read by a
        thread (a `mento status` started every second cost a tenth of a core). Started again
        when it ended (mento reinstalled, killed), an error state meanwhile."""
        if self.watcher is None or self.watcher.poll() is not None:
            if self.watcher_at is None or time.monotonic() - self.watcher_at >= WATCH_RETRY:
                self.watcher_at = time.monotonic()
                self.start_watcher()
        return self.state

    def start_watcher(self):
        try:
            proc = subprocess.Popen([*self.cli, "status", "--json", "--watch"], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                    errors="replace", creationflags=NO_WINDOW)
        except OSError as e:
            self.watcher = None
            self.state = {"state": "error", "error": not_started(self.cli, e)[:80]}
            return
        self.watcher = proc
        first = threading.Event()
        threading.Thread(target=self.follow, args=(proc, first), daemon=True).start()
        first.wait(10)  # the first line, or the end of a CLI that failed

    def follow(self, proc, first):
        for line in proc.stdout:
            state = json.loads(line)
            self.engine = state.pop("engine", self.engine)
            self.auto_push = state.pop("auto_push", self.auto_push)
            self.request = state.pop("start_requested", None)
            if (state["state"], state.get("id")) != (self.state["state"], self.state.get("id")):
                self.recent_at = None
            self.state = state
            first.set()
        proc.wait()
        error = proc.stderr.read().strip() or f"'mento status' ended ({proc.returncode})"
        self.state = {"state": "error", "error": error[:80]}
        first.set()

    def stop(self):
        """Closes the status process with the icon."""
        if self.watcher is not None and self.watcher.poll() is None:
            self.watcher.terminate()

    @property
    def status(self):
        return self.state["state"]

    def dictating(self):
        """A dictation records (`mento dictate --listening`), no meeting being recorded."""
        return self.status == "idle" and self.state.get("dictating", False)

    def icon_name(self):
        return "mento-dictating" if self.dictating() else f"mento-{ICONS[self.status]}"

    def elapsed(self):
        return fmt(self.state.get("elapsed_s", 0)) if self.status in ("recording", "paused") else ""

    def summary(self):
        text = LABELS[self.status]
        if self.status == "error":
            return f"Error: {self.state.get('error', '')}"
        if self.dictating():
            return DICTATING
        if "id" in self.state:
            text += f" · {fmt(self.state.get('elapsed_s', 0))} · {self.state['id']}"
        late = len(self.state.get("to_send", ()))
        if self.status == "idle" and late:
            text += f" · {late} meeting{'s' if late > 1 else ''} to send to mento.cc"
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
        self.recent_at = None  # a recording started, stopped or changed: the list is read again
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
        """True once it is time to fetch the web recordings: idle (no recording or dictation,
        nothing being refined, no fetch running) and PULL_EVERY seconds since the last one. The
        fetch is then marked as running, so the next ticks wait for it: call pull() next."""
        if (self.status != "idle" or self.dictating() or self.pulling or self.refining
                or time.monotonic() < self.pull_at):
            return False
        self.pulling = True
        return True

    def pull(self):
        """`mento pull --auto`, minutes long when there is something to transcribe: (ok,
        message), message None when there was nothing to do (no token, nothing waiting)."""
        self.pulling = True
        try:
            res = self.call("pull", "--auto")
            self.recent_at = None
        finally:
            self.pulling = False
            self.pull_at = time.monotonic() + PULL_EVERY
        lines = (res.stdout if res.returncode == 0 else res.stderr or res.stdout).strip().splitlines()
        return res.returncode == 0, (lines[-1] if lines else None)

    # ── Meetings mento.cc lacks ──────────────────────────────────────────────

    def sending(self):
        """The checked choice of SENDING."""
        return self.auto_push["on"]

    def set_sending(self, on):
        """(ok, message). "Keep" is written too when nothing was sent yet: it answers the question."""
        if self.auto_push["asked"] and on == self.sending():
            return True, ""
        ok, msg = self.run("auto-push", "on" if on else "off")
        if ok:
            self.auto_push = {**self.auto_push, "on": on, "asked": True}
        return ok, msg

    def ask_sending(self):
        """The question to notify, once per icon, while this connected computer has not answered."""
        if self.sending_asked or not self.auto_push["connected"] or self.auto_push["asked"]:
            return None
        self.sending_asked = True
        return ASK_SENDING

    def push_due(self):
        """True when finished meetings wait to be sent, nothing records and the last try is
        PUSH_EVERY seconds old. Marked as running: call push() next."""
        if (self.status != "idle" or not self.state.get("to_send") or self.pushing
                or time.monotonic() < self.push_at):
            return False
        self.pushing = True
        return True

    def push(self):
        """`mento push --pending`: (ok, message), message None unless a meeting was sent. A failure
        stays in the status line, not a notification every few minutes."""
        try:
            res = self.call("push", "--pending")
        finally:
            self.pushing = False
            self.push_at = time.monotonic() + PUSH_EVERY
        sent = [line for line in res.stdout.splitlines() if line.startswith("✓")]
        return res.returncode == 0, (sent[-1] if sent else None)

    # ── Recording asked for from a Claude session ─────────────────────────────

    def requested_due(self):
        """The id of a recording to start with start_requested(), once per request; None without
        any. Given whatever the state is: with a recording in progress, the start fails and
        the session that asked is told why."""
        if self.request is None or self.request == self.requested:
            return None
        self.requested = self.request
        return self.request

    def start_requested(self, request):
        """(ok, message), always to be shown: a recording never starts unnoticed. Message None
        when another computer took the request."""
        res = self.call("start", "--requested", request)
        self.recent_at = None
        ok = res.returncode == 0
        lines = (res.stdout if ok else res.stderr or res.stdout).strip().splitlines()
        return ok, (lines[-1] if lines else None)

    # ── Transcription engine ─────────────────────────────────────────────────

    def read_engine(self):
        """`mento engine --json` at once, after a choice in the menu (the status lines bring it
        otherwise)."""
        res = self.call("engine", "--json")
        if res.returncode == 0:
            self.engine = json.loads(res.stdout)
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
        self.read_engine()
        return ok, msg

    def recent_due(self):
        return self.recent_at is None or time.monotonic() - self.recent_at > RECENT_TTL

    def recent(self):
        """`mento list`, read again only when due (recent_due)."""
        if self.recent_due():
            res = self.call("list", "--json", "--limit", str(RECENT))
            self.recent_rows = json.loads(res.stdout) if res.returncode == 0 else []
            self.recent_at = time.monotonic()
        return self.recent_rows

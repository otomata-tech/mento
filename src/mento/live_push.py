"""The live transcript's page on mento.cc, kept up to date in a thread of its own.

mento.cc may not answer (hotel Wi-Fi, VPN): each call then lasts until its timeout, and the
transcription must not wait for it. The thread sends the lines of live.txt that mento.cc lacks as
soon as there are some, else a heartbeat every PUSH_EVERY_S; what failed is sent again. The page's
context and participants come back with each send and are written into the recording's folder,
where the transcription reads them before each piece.
"""

import threading
import time
from pathlib import Path

from . import context

POLL_S = 1.0
PUSH_EVERY_S = 5  # heartbeat to mento.cc, which also brings back the page's context


def live_file(folder):
    return Path(folder) / "live.txt"


class Sender:
    def __init__(self, folder, pusher, pushed=0):
        self.folder, self.pusher = Path(folder), pusher  # pusher: push.LivePush
        self.pushed = pushed  # lines of live.txt mento.cc has
        self.error = None
        self.pushed_at = 0.0
        self.page_context = None  # last context seen on the recording's page
        self.page_participants = None  # last participants seen on the recording's page
        self.wake, self.closing, self.done = threading.Event(), threading.Event(), False
        self.thread = threading.Thread(target=self.run, daemon=True)

    # ── Thread ───────────────────────────────────────────────────────────────

    def start(self):
        self.thread.start()

    def run(self):
        while not self.closing.is_set():
            self.push()
            self.wake.wait(POLL_S)
            self.wake.clear()
        if self.done:
            self.push("done", force=True)

    def notify(self):
        """There are new lines: they are sent now rather than at the next turn."""
        self.wake.set()

    def close(self, done):
        """Ends the thread, without waiting (see join); done: it tells the page that the live
        transcript is over."""
        self.done = done
        self.closing.set()
        self.wake.set()

    def join(self, timeout=None):
        self.thread.join(timeout)

    # ── One send ─────────────────────────────────────────────────────────────

    def lines(self):
        """The lines of live.txt, without the end of one being written."""
        path = live_file(self.folder)
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        return text[:text.rfind("\n") + 1].splitlines()

    def push(self, status="running", force=False):
        """Sends the lines mento.cc lacks; a failure is kept in `error` and they are sent again."""
        lines = self.lines()
        if not force and len(lines) == self.pushed and time.time() - self.pushed_at < PUSH_EVERY_S:
            return
        try:
            self.pushed = self.pusher.send(lines[self.pushed:], self.pushed, status)
            self.sync_context()
            self.sync_participants()
            self.error = None
        except Exception as e:  # noqa: BLE001 — shown in live.json, the lines are sent again
            self.error = f"{type(e).__name__}: {e}"
        self.pushed_at = time.time()

    def sync_context(self):
        """The page's context field and `mento context` are one injected context: a change made
        on the page is written here; at the first send, one injected here goes to the page."""
        page, local = self.pusher.context, context.injected(self.folder)
        if self.page_context is None and not page and local:
            self.pusher.set_context(local)
        elif page != self.page_context and page != local:
            context.inject(self.folder, page)
        self.page_context = self.pusher.context

    def sync_participants(self):
        """The same for the page's participants field and the participants declared here.
        None: the server does not know participants yet."""
        page, local = self.pusher.participants, context.declared(self.folder)
        if page is None:
            return
        if self.page_participants is None and not page and local:
            self.pusher.set_participants(local)
        elif page != self.page_participants and page != local:
            context.declare(self.folder, page)
        self.page_participants = self.pusher.participants

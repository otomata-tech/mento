"""A recording asked for from a Claude session (mento.cc's MCP tool `remote_start`).

The request waits on mento.cc, 2 minutes at most. API (Bearer MENTO_API_TOKEN):
1. GET /start-requests?poste=NAME  {items}: those naming this computer or none, oldest first
2. POST /start-requests/{id}/claim {poste}  409 when taken, expired or cancelled meanwhile
3. PUT /start-requests/{id}/result {external_ref} once it records, or {error}

`mento status --json --watch`, the process the panel icon keeps open, looks for them (Lookout, in
a thread) and shows the oldest one as "start_requested"; the icon then runs `mento start
--requested ID` (serve) and tells the person: nothing records without the icon and a notification.
"""

import threading

from .account import Account, poste_name
from .config import Config
from .push import PushError

LOOK_EVERY = 20  # seconds; what mento.cc announces to the session that asks


def account(cfg):
    return Account(cfg.get("MENTO_API_URL"), cfg.get("MENTO_API_TOKEN"))


def waiting(cfg):
    """The id of the oldest request for this computer, None without any."""
    items = account(cfg).call("GET", "/start-requests", "start requests",
                              params={"poste": poste_name()})["items"]
    return items[0]["id"] if items else None


class Lookout:
    """Looks for a request every LOOK_EVERY seconds, in a thread: mento.cc may be slow to answer."""

    def __init__(self, load=Config.load):
        self.load = load  # read each time: 'mento login' may come later
        self.request = None
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            self.look()
            threading.Event().wait(LOOK_EVERY)

    def look(self):
        self.request = None
        try:
            cfg = self.load()
            if cfg.get("MENTO_API_TOKEN"):
                self.request = waiting(cfg)
        except (PushError, OSError, ValueError):
            pass  # offline: looked for again; the session that asked sees its request expire


def serve(cfg, request_id, start):
    """Claims a request, runs start(request), which returns the recording's folder, and reports
    what happened. The folder, None when the request is no longer to be taken."""
    acc, path = account(cfg), f"/start-requests/{request_id}"
    try:
        request = acc.call("POST", f"{path}/claim", "start request", json={"poste": poste_name()})
    except PushError as e:
        if e.status == 409:
            return None
        raise
    try:
        folder = start(request)
    except Exception as e:
        acc.call("PUT", f"{path}/result", "start request", json={"error": (str(e) or type(e).__name__)[:1000]})
        raise
    try:
        acc.call("PUT", f"{path}/result", "start request", json={"external_ref": folder.name})
    except PushError as e:
        raise PushError(f"recording started ({folder.name}), but mento.cc was not told: {e}") from e
    return folder

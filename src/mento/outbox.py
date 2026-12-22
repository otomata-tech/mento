"""Finished meetings still to be sent to mento.cc.

A meeting is marked in its meta.json ("to_send") before it is sent, and the mark goes once
mento.cc has it all: a failed send, or a computer switched off in the middle, leaves it. The panel
icon sends what is marked again (`mento push --pending`), and `mento status` shows it. Only what
mento had to send by itself is marked (AUTO_PUSH): older meetings are never swept up.

No network import here: `mento status --watch` reads the marks (see push.py for the sending).
"""

import datetime as dt

from .library import drop_meta, read_meta, set_meta

KEY = "to_send"
SENDING_S = 30 * 60  # a mark without an error is a send in progress, given up for dead after this


def now():
    return dt.datetime.now().astimezone()


def deliver(folder, send):
    """send(), which gives the meeting's id on mento.cc (None: deleted there, not sent), the meeting
    being marked until it is done."""
    set_meta(folder, {KEY: {"since": now().isoformat(timespec="seconds"), "error": None}})
    try:
        rid = send()
    except Exception as e:
        set_meta(folder, {KEY: {"error": str(e) or type(e).__name__}})
        raise
    drop_meta(folder, KEY)
    return rid


def waiting(root):
    """[(folder, error)] of the meetings to send again, the oldest first."""
    found = []
    for path in sorted(root.glob("*/meta.json")):
        mark = read_meta(path.parent).get(KEY)
        if not mark:
            continue
        if mark["error"] is None:
            if (now() - dt.datetime.fromisoformat(mark["since"])).total_seconds() < SENDING_S:
                continue
        found.append((path.parent, mark["error"] or "interrupted"))
    return found

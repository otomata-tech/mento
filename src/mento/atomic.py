"""Small files that one process writes while others read them: state.json, live.json, control.

Written apart then swapped in, so a reader never sees half of one. On Windows, a file open in
another process can be neither replaced nor deleted, and one being replaced cannot be opened:
PermissionError, for the instant the other needs. It is tried again until WAIT_S, then raised.
"""

import os
import sys
import time

WAIT_S = 2


def patiently(call):
    deadline = time.monotonic() + WAIT_S
    while True:
        try:
            return call()
        except PermissionError:
            if sys.platform != "win32" or time.monotonic() > deadline:
                raise
            time.sleep(0.002)


def replace(tmp, path):
    patiently(lambda: os.replace(tmp, path))


def write(path, text):
    tmp = path.with_suffix(".tmp")
    patiently(lambda: tmp.write_text(text, encoding="utf-8"))
    replace(tmp, path)


def read(path):
    return patiently(lambda: path.read_text(encoding="utf-8"))


def remove(path):
    patiently(lambda: path.unlink(missing_ok=True))

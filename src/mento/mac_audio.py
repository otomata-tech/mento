"""The system audio on macOS 14.2 and later, without a virtual device.

mento-system-audio (packaging/macos/system_audio.swift), a program shipped in Mento.app, captures
it and writes 16-bit mono samples on its standard output, in real time. `SystemAudio` presents it
as a soundcard device to the recorder. mento installed as a Python package has no such program: it
uses the one of an installed Mento.app.

The recording never stops for it: a program that dies is started again and silence takes its
place. `problem` says what is wrong, for the recorder to tell the person.
"""

import json
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path

PROGRAM = "mento-system-audio"
MIN_MACOS = (14, 2)
RESTART_S = 2
SETTINGS = "System Settings → Privacy & Security → Screen & System Audio Recording"
NOT_HEARD = ("The other participants are not recorded: no system audio reaches mento. "
             f"Allow Mento (or your terminal) in {SETTINGS}")


def supported():
    if sys.platform != "darwin":
        return False
    version = tuple(int(n) for n in platform.mac_ver()[0].split(".")[:2])
    return version >= MIN_MACOS


def find():
    """The capture program, None when there is none here."""
    if not supported():
        return None
    apps = [Path(sys.executable).parent] if getattr(sys, "frozen", False) else []
    apps += [root / "Applications/Mento.app/Contents/MacOS" for root in (Path("/"), Path.home())]
    return next((a / PROGRAM for a in apps if (a / PROGRAM).is_file()), None)


class SystemAudio:
    """A soundcard-like device: recorder() gives a context manager with record()."""

    name = "system audio"

    def __init__(self, command):
        self.command = [str(c) for c in command]
        self.problem = None  # told to the person while it lasts

    def recorder(self, samplerate, channels, blocksize=None):
        if (samplerate, channels) != (48000, 1):
            raise ValueError(f"{PROGRAM} gives 48 kHz mono, not {samplerate} Hz × {channels}")
        return Capture(self, samplerate)


class Capture:
    def __init__(self, device, rate):
        self.device, self.rate = device, rate
        self.process = None

    def __enter__(self):
        self._start()
        return self

    def __exit__(self, *exc):
        self._stop()
        return False

    def _start(self):
        self.process = subprocess.Popen(self.device.command, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        threading.Thread(target=self._follow, args=(self.process,), daemon=True).start()

    def _stop(self):
        self.process.terminate()
        self.process.stdout.close()
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def _follow(self, process):
        """The events of the program (see system_audio.swift); its log goes to recorder.log."""
        with process.stderr:
            for line in process.stderr:
                text = line.decode(errors="replace").rstrip()
                print(f"{PROGRAM}: {text}", file=sys.stderr, flush=True)
                try:
                    event = json.loads(text)
                    kind = event["event"]
                except (ValueError, TypeError, KeyError):
                    continue  # a message of the system
                if process is not self.process:
                    return
                if kind == "heard":
                    self.device.problem = None
                elif kind == "silent":
                    self.device.problem = NOT_HEARD
                elif kind == "error":
                    self.device.problem = ("The other participants may not be recorded: the capture of "
                                           f"the system audio failed ({event.get('text')})")

    def record(self, numframes):
        """The next samples, as floats; silence for the time a dead program was missing."""
        import numpy as np  # not at the top: the CLI loads this module, and has to stay light

        data = self.process.stdout.read(numframes * 2)
        if len(data) < numframes * 2:
            since = time.monotonic()
            self._stop()
            self.device.problem = ("The other participants may not be recorded: the capture of the "
                                   f"system audio stopped (code {self.process.returncode})")
            print(self.device.problem, file=sys.stderr, flush=True)
            time.sleep(RESTART_S)
            self._start()
            data = data[:len(data) // 2 * 2] + bytes(2 * int((time.monotonic() - since) * self.rate))
        return (np.frombuffer(data, "<i2").astype(np.float32) / 32767).reshape(-1, 1)

"""Dictation typed into the active field (`mento dictate --type`), to bind to a keyboard shortcut.

The first call starts this process (detached, `python -m mento.dictate_type <state dir>`), the next
one stops it (SIGINT). It records the microphone, transcribes all of it again and again with the
dictation server (dictate.py, on this computer only) and keeps the typed text up to date: it erases
from the first character that changed and types the rest. Once stopped, the transcription of the
whole recording replaces the text typed so far.

The keys go to the window that has the focus: changing windows, typing or sending the message
before the end makes the corrections land in the wrong place. Nothing is ever sent: no Enter.

Linux only (keyboard.py). A lock held for the life of the process (dictate-type.lock, its pid
inside) tells whether a dictation runs. The sound is in the private state dir, removed at the end.
"""

import argparse
import os
import signal
import sys
import threading
import time
import traceback
import wave
from pathlib import Path

from . import config, control, dictate, keyboard, media

RATE = 16000
PASS_EVERY_S = 1.0  # at most one transcription per second
MIN_S = 1.0  # of sound before the first transcription
MAX_S = 5 * 60  # a dictation left on stops by itself
LOCK = "dictate-type.lock"
LOG = "dictate-type.log"
TITLE = "mento: dictation"


# ── Lock ─────────────────────────────────────────────────────────────────────

def take(folder):
    """The lock file, held and naming this process; None when a dictation already runs."""
    import fcntl
    f = open(Path(folder) / LOCK, "a+", encoding="utf-8")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return None
    f.truncate(0)
    f.write(str(os.getpid()))
    f.flush()
    return f


def running(folder):
    """The pid of the dictation in progress, None without any."""
    import fcntl
    try:
        f = open(Path(folder) / LOCK, encoding="utf-8")
    except FileNotFoundError:
        return None
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return None
        except BlockingIOError:
            pid = f.read()
    if not pid.isdigit():
        raise dictate.DictateError("the dictation is starting, try again")
    return int(pid)


# ── Command ──────────────────────────────────────────────────────────────────

def toggle(cfg, *, prompt=None, language=None, engine=None, model=None, spawn=control.spawn_detached):
    """Starts a dictation, or stops the one in progress; True when it starts. An error is also a
    notification: a shortcut has no terminal."""
    folder = config.state_dir()
    try:
        keyboard.check()
        pid = running(folder)
        if pid is not None:
            os.kill(pid, signal.SIGINT)
            return False
        if dictate.listening(folder):
            raise dictate.DictateError("another dictation is recording")
        dictate.runner_for(cfg, engine, model)  # an engine that cannot run is said now
        keyboard.Keyboard(keyboard.current_layout(cfg.get("DICTATE_KEYBOARD")))
        options = {"--prompt": prompt, "--language": language, "--engine": engine, "--model": model}
        args = [f"{name}={value}" for name, value in options.items() if value is not None]
        spawn("mento.dictate_type", folder, *args, log_name=LOG)
        return True
    except Exception as e:
        media.notify(TITLE, str(e))
        raise


# ── Dictation ────────────────────────────────────────────────────────────────

class Field:
    """The text typed so far in the active field."""

    def __init__(self, keys):
        self.keys = keys
        self.text = ""

    def update(self, text):
        text = self.keys.typable(text)
        same = next((i for i, (a, b) in enumerate(zip(self.text, text)) if a != b),
                    min(len(self.text), len(text)))
        if same < max(len(self.text), len(text)):
            self.keys.replace(len(self.text) - same, text[same:])
        self.text = text


def clip(pcm, wav):
    """Writes the sound recorded so far as a WAV; its duration in seconds."""
    sound = pcm.read_bytes() if pcm.exists() else b""
    sound = sound[:len(sound) - len(sound) % 2]
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(sound)
    return len(sound) / 2 / RATE


def run(folder, track, stop, transcribe, field, warm=lambda: None):
    """Types the dictation until `stop` is set, then its final text, which it returns."""
    pcm, wav = track.path, Path(folder) / "dictate-type.wav"
    pcm.unlink(missing_ok=True)
    started = time.monotonic()
    try:
        track.start()
        dictate.set_listening(folder, os.getpid())
        warm()  # the model loads while the person speaks
        while not stop.is_set():
            begun = time.monotonic()
            if track.error:
                raise dictate.DictateError(track.error)
            if begun - started > MAX_S:
                media.notify(TITLE, f"stopped after {MAX_S // 60} minutes")
                break
            if clip(pcm, wav) >= MIN_S:
                text = transcribe(wav)
                if not stop.is_set():  # stopped meanwhile: the final text is on its way
                    field.update(text)
            stop.wait(max(0.2, PASS_EVERY_S - (time.monotonic() - begun)))
        close(track)
        dictate.set_listening(folder, None)
        if track.error:
            raise dictate.DictateError(track.error)
        field.update(transcribe(wav) if clip(pcm, wav) else "")
        return field.text
    finally:
        close(track)
        dictate.set_listening(folder, None)
        pcm.unlink(missing_ok=True)
        wav.unlink(missing_ok=True)


def close(track):
    track.stopped.set()
    if track.is_alive():
        track.join(5)


def main():
    parser = argparse.ArgumentParser(prog="mento.dictate_type")
    parser.add_argument("folder", type=Path)  # the state dir, where control.spawn_detached logs
    for name in ("--prompt", "--language", "--engine", "--model"):
        parser.add_argument(name)
    args = parser.parse_args()
    stop = threading.Event()
    # Before the lock says who to stop. From a thread: the handler may interrupt stop.wait(), whose
    # lock stop.set() needs
    signal.signal(signal.SIGINT, lambda *_: threading.Thread(target=stop.set).start())
    lock = take(args.folder)
    if lock is None:
        return 0
    with lock:
        try:
            from . import devices
            from .recorder import Track
            cfg = config.Config.load()
            keys = keyboard.Keyboard(keyboard.current_layout(cfg.get("DICTATE_KEYBOARD")))
            if keyboard.caps_lock():
                raise keyboard.KeyboardError("Caps Lock is on: turn it off to dictate")
            recording = threading.Event()
            recording.set()
            mic, _ = devices.pick()
            track = Track("dictate-type", mic, args.folder, recording, threading.Event(), rate=RATE)

            def transcribe(wav):
                return dictate.dictate(cfg, wav, prompt=args.prompt, language=args.language,
                                       engine=args.engine, model=args.model)

            text = run(args.folder, track, stop, transcribe, Field(keys),
                       warm=lambda: dictate.warm(cfg, args.engine, args.model))
            if not text:
                media.notify(TITLE, "no speech recognized")
        except Exception as e:  # noqa: BLE001 — there is no terminal: told by a notification
            traceback.print_exc()
            media.notify(TITLE, str(e) or type(e).__name__)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

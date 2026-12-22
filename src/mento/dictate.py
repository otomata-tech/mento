"""Dictation: a short WAV transcribed on this computer, its text on stdout (`mento dictate`).

Loading Whisper takes seconds (8 s for large-v3-turbo on the GPU), transcribing a clip of a
few seconds well under one: a server keeps the model loaded and the command asks it. The
first call starts it (detached, `python -m mento.dictate`), and waits while it loads; it
exits after IDLE_S without a request, or on `mento dictate --stop`. `--type` is the whole dictation,
typed into the active field (dictate_type.py). `--warm` starts it
without a file: a dictation tool calls it when recording starts, so the model loads while
the person speaks.

`--listening PID` tells mento that a dictation records, PID being its recorder: `mento status`
reports it (`dictating`) while that process lives, and the panel icon shows it with a microphone.
`--listening off` when it stops; a file left by a recorder that died is ignored.

Local engines only (whisperx: whisper_worker.py on the GPU; local: in this process), the
audio never leaves the computer. Server and client talk through multiprocessing.connection
(a socket in the private state dir, a named pipe on Windows) with a key in that dir.

  → {"op": "transcribe", "wav": "/abs/clip.wav", "language": "fr", "vocab": "Acme, DSN"}
  ← {"text": "…"}  or  {"error": "…"}
  → {"op": "stop"}  ← {"stopped": true}
"""

import argparse
import getpass
import os
import secrets
import sys
import threading
import time
import traceback
import wave
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener
from pathlib import Path

from . import config, control, live, transcribe
from .transcript import clean

IDLE_S = 30 * 60  # the server exits after this long without a request
START_TIMEOUT_S = 30  # for the server to listen once started
REPLY_TIMEOUT_S = 300  # first request: the model loads (downloaded on first use) before it is answered
LOG = "dictate.log"


class DictateError(Exception):
    pass


def address():
    if sys.platform == "win32":
        return rf"\\.\pipe\mento-dictate-{getpass.getuser()}"
    return str(config.state_dir() / "dictate.sock")


def key_file():
    return config.state_dir() / "dictate.key"


def runner_for(cfg, engine=None, model=None):
    """(engine, model, runner) of the local engine configured: dictation never sends audio away."""
    engine, model = live.engine_and_model(cfg, engine, model)
    if engine == "voxtral":
        raise DictateError("dictation runs on this computer only: set the engine to whisperx or "
                           "local ('mento engine') or pass --engine")
    live.check_ready(cfg, engine)
    runner = live.InProcessWhisper(model) if engine == "local" else live.LocalWhisper(cfg, model)
    return engine, model, runner


def text_of(segments):
    kept, _ = clean(segments)
    return " ".join(" ".join(s["text"] for s in kept).split())


def silence(path):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * 8000)


# ── Server ───────────────────────────────────────────────────────────────────

LOCK = None  # held for the life of the server


def lock():
    """True if this process is the only dictation server. On Windows the named pipe itself
    refuses a second server (first instance flag of multiprocessing)."""
    global LOCK
    if sys.platform == "win32":
        return True
    import fcntl
    f = open(config.state_dir() / "dictate.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return False
    LOCK = f
    return True

class Server:
    def __init__(self, cfg, engine=None, model=None):
        self.cfg = cfg
        self.engine, self.model, self.runner = runner_for(cfg, engine, model)
        self.last = time.monotonic()
        self.busy = False

    def load(self):
        """Loads the model by transcribing half a second of silence."""
        wav = config.state_dir() / "dictate-warm.wav"
        silence(wav)
        try:
            self.runner(wav, self.cfg, language=self.cfg.get("WHISPER_LANGUAGE") or None, vocab="")
        finally:
            wav.unlink(missing_ok=True)

    def handle(self, req):
        if req.get("op") == "stop":
            return {"stopped": True}
        if req.get("op") == "warm":
            return {"engine": self.engine, "model": self.model}
        segments = self.runner(Path(req["wav"]), self.cfg, language=req.get("language") or None,
                               vocab=req.get("vocab", ""))
        return {"text": text_of(segments)}

    def watch_idle(self, listener):
        while True:
            time.sleep(10)
            if not self.busy and time.monotonic() - self.last > IDLE_S:
                print("idle, exiting", flush=True)
                listener.close()
                os._exit(0)

    def serve(self):
        if not lock():
            print("a dictation server already runs", flush=True)
            return 0
        key = secrets.token_bytes(32)
        if sys.platform != "win32":
            Path(address()).unlink(missing_ok=True)  # left by a server that died: the lock is ours
        with Listener(address(), authkey=key) as listener:
            path = key_file()
            path.write_bytes(key)  # the private state dir (0700) holds it
            path.chmod(0o600)
            print(f"listening, {self.engine} {self.model}", flush=True)
            self.load()
            print("model loaded", flush=True)
            threading.Thread(target=self.watch_idle, args=(listener,), daemon=True).start()
            while True:
                try:
                    conn = listener.accept()
                except Exception:  # noqa: BLE001 — a client that failed the key exchange
                    traceback.print_exc()
                    continue
                req = {}
                with conn:
                    self.busy = True
                    try:
                        req = conn.recv()
                        try:
                            reply = self.handle(req)
                        except Exception as e:  # noqa: BLE001 — reported to the client
                            traceback.print_exc()
                            reply = {"error": f"{type(e).__name__}: {e}"}
                        conn.send(reply)
                    except EOFError:
                        pass  # a client that only checked the server runs
                    except OSError:
                        traceback.print_exc()
                    finally:
                        self.busy, self.last = False, time.monotonic()
                if req.get("op") == "stop":
                    self.runner.close()
                    return 0


# ── Listening (shown by `mento status` and the panel icon) ─────────────────────

LISTENING = "dictate-listening.pid"


def set_listening(folder, pid):
    """Marks a dictation as recording, by its recorder's pid; None: it stopped."""
    path = Path(folder) / LISTENING
    if pid is None:
        path.unlink(missing_ok=True)
    else:
        path.write_text(str(pid), encoding="utf-8")


def listening(folder):
    """True while the recorder of a dictation marked by set_listening lives."""
    try:
        pid = int((Path(folder) / LISTENING).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return False
    return alive(pid)


def alive(pid):
    if sys.platform == "win32":  # os.kill(pid, 0) would end the process there
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT: still running
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # another user's process
        return True
    return True


# ── Client ───────────────────────────────────────────────────────────────────

def connect():
    """A connection to the running server, or None."""
    try:
        return Client(address(), authkey=key_file().read_bytes())
    except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, EOFError, AuthenticationError):
        return None


def start(cfg, engine=None, model=None):
    """Starts the server unless it runs, and returns a connection to it."""
    conn = connect()
    if conn is not None:
        return conn
    runner_for(cfg, engine, model)  # fails here, in the terminal, when the engine cannot run
    key_file().unlink(missing_ok=True)
    args = [*(["--engine", engine] if engine else []), *(["--model", model] if model else [])]
    control.spawn_detached("mento.dictate", config.state_dir(), *args, log_name=LOG)
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        time.sleep(0.2)
        conn = connect()
        if conn is not None:
            return conn
    raise DictateError(f"the dictation server did not start, see {config.state_dir() / LOG}")


def ask(conn, req):
    with conn:
        conn.send(req)
        if not conn.poll(REPLY_TIMEOUT_S):
            raise DictateError(f"no answer from the dictation server, see {config.state_dir() / LOG}")
        reply = conn.recv()
    if "error" in reply:
        raise DictateError(f"dictation: {reply['error']} (see {config.state_dir() / LOG})")
    return reply


def dictate(cfg, wav, *, prompt="", language=None, engine=None, model=None):
    """The text of a 16 kHz mono 16-bit WAV, with the vocabulary of the MENTO.md files and the prompt."""
    from . import context
    wav = Path(wav).resolve()
    if not wav.is_file():
        raise DictateError(f"{wav}: no such file")
    with wave.open(str(wav), "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            raise DictateError(f"{wav}: expected a 16 kHz mono 16-bit WAV")
    req = {"op": "transcribe", "wav": str(wav),
           "language": cfg.get("WHISPER_LANGUAGE") if language is None else language,
           "vocab": context.vocabulary(prompt=prompt or "")}
    return ask(start(cfg, engine, model), req)["text"]


def warm(cfg, engine=None, model=None):
    return ask(start(cfg, engine, model), {"op": "warm"})


def stop():
    conn = connect()
    if conn is None:
        return False
    ask(conn, {"op": "stop"})
    return True


def main():
    parser = argparse.ArgumentParser(prog="mento.dictate")
    parser.add_argument("folder", type=Path)  # the state dir, where control.spawn_detached logs
    parser.add_argument("--engine")
    parser.add_argument("--model")
    args = parser.parse_args()
    return Server(config.Config.load(), args.engine, args.model).serve()


if __name__ == "__main__":
    sys.exit(main())

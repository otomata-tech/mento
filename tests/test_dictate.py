import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from mento import cli, config, dictate


class FakeRunner:
    def __init__(self):
        self.calls = []

    def __call__(self, wav, cfg, *, language, vocab, previous="", **_):
        self.calls.append((Path(wav).name, language, vocab))
        if Path(wav).name == "dictate-warm.wav":
            return []
        return [{"start": 0, "end": 1, "text": " Bonjour  Oto,"}, {"start": 1, "end": 2, "text": " ça marche."}]

    def close(self):
        pass


@pytest.fixture
def state(monkeypatch):
    # a short path: a Unix socket path is limited to about 100 characters
    d = Path(tempfile.mkdtemp(prefix="md"))
    monkeypatch.setattr(config, "state_dir", lambda: d)
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def server(cfg, state, monkeypatch):
    runner = FakeRunner()
    monkeypatch.setattr(dictate, "runner_for", lambda cfg, engine=None, model=None: ("local", "tiny", runner))
    srv = dictate.Server(cfg)
    thread = threading.Thread(target=srv.serve, daemon=True)
    thread.start()
    for _ in range(50):
        if dictate.connect() is not None:
            break
        time.sleep(0.05)
    monkeypatch.setattr(dictate.control, "spawn_detached", lambda *a, **k: pytest.fail("server spawned twice"))
    yield runner
    dictate.stop()
    thread.join(5)


def clip(path):
    dictate.silence(path)
    return path


@pytest.mark.skipif(sys.platform == "win32", reason="the test server listens on a Unix socket")
def test_dictate_through_the_server(cfg, server, tmp_path):
    cfg.values["WHISPER_LANGUAGE"] = "fr"
    text = dictate.dictate(cfg, clip(tmp_path / "c.wav"), prompt="Acme, DSN")
    assert text == "Bonjour Oto, ça marche."
    assert server.calls[0][0] == "dictate-warm.wav"  # the model loads before the first request
    assert server.calls[1] == ("c.wav", "fr", "Claude, Oto, Acme, DSN")  # MENTO.md, then the prompt
    assert dictate.warm(cfg) == {"engine": "local", "model": "tiny"}


@pytest.mark.skipif(sys.platform == "win32", reason="the test server listens on a Unix socket")
def test_a_second_server_steps_aside(cfg, server):
    assert dictate.lock() is False


@pytest.mark.skipif(sys.platform == "win32", reason="the test server listens on a Unix socket")
def test_cli_prints_no_newline_when_piped(cfg, server, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli.Config, "load", lambda: cfg)
    assert cli.main(["dictate", str(clip(tmp_path / "c.wav"))]) == 0
    assert capsys.readouterr().out == "Bonjour Oto, ça marche."


def test_voxtral_is_refused(cfg):
    with pytest.raises(dictate.DictateError, match="this computer only"):
        dictate.runner_for(cfg, "voxtral")


def test_only_a_16k_mono_wav(cfg, state, tmp_path):
    import wave
    path = tmp_path / "s.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(b"\0" * 400)
    with pytest.raises(dictate.DictateError, match="16 kHz mono"):
        dictate.dictate(cfg, path)
    with pytest.raises(dictate.DictateError, match="no such file"):
        dictate.dictate(cfg, tmp_path / "none.wav")


def test_loops_are_cut():
    seg = {"start": 0, "end": 1, "text": "on y va " * 12}
    assert dictate.text_of([seg]) == "on y va"


def test_listening_lasts_while_the_recorder_lives(state, monkeypatch, capsys):
    monkeypatch.setattr(cli, "state_dir", lambda: state)
    recorder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert cli.main(["dictate", "--listening", str(recorder.pid)]) == 0
        assert dictate.listening(state)
        assert cli.main(["status", "--json"]) == 0
        assert json.loads(capsys.readouterr().out) == {"state": "idle", "dictating": True}
        recorder.kill()
        recorder.wait()
        assert not dictate.listening(state)  # a file left by a recorder that died
    finally:
        recorder.kill()
    assert cli.main(["dictate", "--listening", str(os.getpid())]) == 0 and dictate.listening(state)
    assert cli.main(["dictate", "--listening", "off"]) == 0 and not dictate.listening(state)
    assert cli.main(["dictate", "--listening", "off"]) == 0  # already off


def test_listening_wants_a_pid_or_off(state, monkeypatch):
    monkeypatch.setattr(cli, "state_dir", lambda: state)
    for bad in ("on", "0", "-3"):
        with pytest.raises(SystemExit):
            cli.main(["dictate", "--listening", bad])

import signal
import sys
import threading

import pytest

from mento import cli, config, dictate, dictate_type
from mento.dictate_type import Field
from mento.keyboard import KeyboardError
from mento.recorder import Track

linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")


class Screen:
    """A keyboard typing into a text."""

    def __init__(self):
        self.text = ""
        self.typed = []

    def typable(self, text):
        return text.strip()

    def replace(self, count, text):
        self.text = self.text[:len(self.text) - count] + text
        self.typed.append((count, text))


@pytest.fixture
def told(monkeypatch):
    messages = []
    monkeypatch.setattr(dictate_type.media, "notify", lambda title, message: messages.append(message))
    return messages


def track(device, folder):
    recording = threading.Event()
    recording.set()
    return Track("dictate-type", device, folder, recording, threading.Event(), rate=dictate_type.RATE)


def test_only_what_changed_is_typed_again():
    screen = Screen()
    field = Field(screen)
    for text in ("Bonjour tout", "Bonjour à tous", "Bonjour à tous", ""):
        field.update(text)
    assert screen.typed == [(0, "Bonjour tout"), (4, "à tous"), (14, "")]
    assert screen.text == ""


def test_text_typed_while_speaking_then_the_final_one(fake_devices, tmp_path, monkeypatch, told):
    monkeypatch.setattr(dictate_type, "MIN_S", 0.2)
    monkeypatch.setattr(dictate_type, "PASS_EVERY_S", 0.2)
    stop, screen, seen = threading.Event(), Screen(), []

    def transcribe(wav):
        assert wav.exists()
        seen.append(dictate.listening(tmp_path))
        if len(seen) == 3:
            stop.set()  # while it transcribes: this text is not typed
            return "never typed"
        return {1: "un", 2: "un deux"}.get(len(seen), "Un, deux, trois.")

    text = dictate_type.run(tmp_path, track(fake_devices[0], tmp_path), stop, transcribe, Field(screen))
    assert text == screen.text == "Un, deux, trois."
    assert seen == [True, True, True, False]  # the icon shows it while the microphone is open
    assert "never typed" not in [t for _, t in screen.typed]
    assert list(tmp_path.glob("dictate-type.*")) == []  # no sound left behind


def test_a_dead_microphone_is_an_error(tmp_path, fake_devices, told):
    fake_devices[0].fail = True
    with pytest.raises(dictate.DictateError, match="unplugged"):
        dictate_type.run(tmp_path, track(fake_devices[0], tmp_path), threading.Event(), None, Field(Screen()))
    assert not dictate.listening(tmp_path)


@pytest.fixture
def ready(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(dictate_type.keyboard, "check", lambda: None)
    monkeypatch.setattr(dictate_type.keyboard, "current_layout", lambda configured: "us")
    monkeypatch.setattr(dictate_type.keyboard, "Keyboard", lambda layout: None)
    monkeypatch.setattr(dictate, "runner_for", lambda *a: None)
    return tmp_path


@linux
def test_the_same_command_starts_then_stops(cfg, ready, monkeypatch, told):
    spawned, killed = [], []
    monkeypatch.setattr(dictate_type.os, "kill", lambda pid, sig: killed.append((pid, sig)))

    def spawn(module, folder, *args, log_name):
        spawned.append((module, folder, args))
    assert dictate_type.toggle(cfg, prompt="Acme, DSN", spawn=spawn) is True
    assert spawned == [("mento.dictate_type", ready, ("--prompt=Acme, DSN",))]
    with dictate_type.take(ready):
        assert dictate_type.take(ready) is None  # one at a time
        assert dictate_type.toggle(cfg, spawn=spawn) is False
    assert killed == [(dictate_type.os.getpid(), signal.SIGINT)]
    assert dictate_type.running(ready) is None
    assert len(spawned) == 1 and told == []


@linux
def test_not_with_another_dictation(cfg, ready, told):
    dictate.set_listening(ready, dictate_type.os.getpid())
    with pytest.raises(dictate.DictateError, match="another dictation"):
        dictate_type.toggle(cfg, spawn=None)
    assert told == ["another dictation is recording"]


def test_an_error_is_printed_and_notified(monkeypatch, capsys, told):
    def check():
        raise KeyboardError("only supported on Linux for now")
    monkeypatch.setattr(dictate_type.keyboard, "check", check)
    assert cli.main(["dictate", "--type"]) == 1
    assert "only supported on Linux" in capsys.readouterr().err
    assert told == ["only supported on Linux for now"]

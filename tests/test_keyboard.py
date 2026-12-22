import subprocess
import sys

import pytest

from mento import keyboard
from mento.keyboard import ALTGR, BACKSPACE, SHIFT, Keyboard, KeyboardError

linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
A_FR, E = 16, 18  # evdev: the key right of Tab, and E


@pytest.fixture
def pressed(monkeypatch):
    """The key events given to ydotool."""
    calls = []

    def run(command, **_):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")
    monkeypatch.setattr(keyboard.subprocess, "run", run)
    return calls


@linux
def test_keys_follow_the_layout():
    fr, us = Keyboard("fr+latin9"), Keyboard("us")
    assert fr.events("a") == [f"{A_FR}:1", f"{A_FR}:0"]
    assert us.events("q") == [f"{A_FR}:1", f"{A_FR}:0"]
    assert fr.events("A") == [f"{SHIFT}:1", f"{A_FR}:1", f"{A_FR}:0", f"{SHIFT}:0"]
    assert fr.events("@")[0] == f"{ALTGR}:1"


@linux
def test_an_accent_without_a_key_goes_through_its_dead_key():
    events = Keyboard("fr").events("ê")
    assert len(events) == 4 and events[2:] == [f"{E}:1", f"{E}:0"]


@linux
def test_text_is_made_typable_or_refused():
    us = Keyboard("us")
    assert us.typable(" It’s\n“fine”…\r ") == "It's \"fine\"..."
    with pytest.raises(KeyboardError, match="no key for é"):
        us.typable("café")
    assert Keyboard("fr").typable("Été à Noël, ça coûte 3 €") == "Été à Noël, ça coûte 3 €"


@linux
def test_replace_erases_then_types(pressed):
    Keyboard("us").replace(2, "e")
    assert pressed == [["ydotool", "key", "-d", "4", *[f"{BACKSPACE}:1", f"{BACKSPACE}:0"] * 2, f"{E}:1", f"{E}:0"]]


@linux
def test_unknown_layout():
    with pytest.raises(KeyboardError, match="unknown keyboard layout"):
        Keyboard("nowhere")


def test_layout_in_use(monkeypatch):
    answers = {"sources": "[('xkb', 'us'), ('xkb', 'fr+latin9')]", "mru-sources": "[('xkb', 'fr+latin9'), ('xkb', 'us')]"}
    monkeypatch.setattr(keyboard, "output", lambda *command: answers.get(command[-1], ""))
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "ubuntu:GNOME")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    assert keyboard.current_layout() == "fr+latin9"
    answers["mru-sources"] = "@a(ss) []"
    assert keyboard.current_layout() == "us"
    assert keyboard.current_layout("de") == "de"
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "sway")
    with pytest.raises(KeyboardError, match="DICTATE_KEYBOARD"):
        keyboard.current_layout()
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    answers["-query"] = "rules: evdev\nlayout:     fr,us\nvariant:    latin9,"
    assert keyboard.current_layout() == "fr+latin9"


def test_check_says_what_is_missing(monkeypatch):
    monkeypatch.setattr(keyboard.sys, "platform", "darwin")
    with pytest.raises(KeyboardError, match="only supported on Linux"):
        keyboard.check()
    monkeypatch.setattr(keyboard.sys, "platform", "linux")
    monkeypatch.setattr(keyboard.shutil, "which", lambda name: None)
    with pytest.raises(KeyboardError, match="ydotool is missing"):
        keyboard.check()


@linux
def test_check_without_the_service(monkeypatch, tmp_path):
    monkeypatch.setattr(keyboard.shutil, "which", lambda name: "/usr/bin/ydotool")
    monkeypatch.setenv("YDOTOOL_SOCKET", str(tmp_path / "none"))
    with pytest.raises(KeyboardError, match="ydotoold service"):
        keyboard.check()

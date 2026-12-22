import json
import subprocess
import sys

import pytest

from mento import tray_core


class FakeModel(tray_core.Model):
    """A Model whose CLI answers `engine` from a dict."""

    def __init__(self, engine, mistral):
        super().__init__(["mento"])
        self.answer = {"engine": engine, "setting": "auto", "mistral": mistral}
        self.calls = []

    def call(self, *args):
        self.calls.append(args)
        if args[:2] == ("engine", "--json"):
            return subprocess.CompletedProcess(args, 0, json.dumps(self.answer), "")
        self.answer["engine"] = {"auto": "whisperx"}.get(args[1], args[1])
        return subprocess.CompletedProcess(args, 0, "", "")


def test_transcription_choice_follows_the_engine():
    model = FakeModel("whisperx", mistral=True)
    model.read_engine()
    assert model.transcription() == "here"  # whisperx and local both run on this computer
    assert model.set_transcription("here") == (True, "") and model.calls == [("engine", "--json")]

    assert model.set_transcription("voxtral")[0]
    assert model.calls[1] == ("engine", "voxtral") and model.transcription() == "voxtral"
    model.set_transcription("here")
    assert model.calls[3] == ("engine", "auto")  # the engine mento picks here, not forced to local
    assert model.transcription() == "here"


def test_mistral_is_greyed_out_without_a_key():
    model = FakeModel("local", mistral=False)
    model.read_engine()
    assert not model.can_choose("voxtral") and model.can_choose("here")
    assert model.transcription_label("voxtral") == tray_core.NO_MISTRAL


class CliModel(tray_core.Model):
    """A Model whose CLI answers every call with the same result."""

    def __init__(self, returncode, out="", err=""):
        super().__init__(["mento"])
        self.result = (returncode, out, err)
        self.calls = []

    def call(self, *args):
        self.calls.append(args)
        assert not args[0] == "refine" or self.refining
        return subprocess.CompletedProcess(args, *self.result)


def test_refine_runs_on_the_last_recording_and_says_how_it_went():
    model = CliModel(0, "✓ Transcript: /r/transcript.txt\n✓ Sent to mento.cc: recording rec_1\n",
                     "warning: model downloaded\n")
    assert model.refine() == (True, "✓ Sent to mento.cc: recording rec_1")  # stdout, not the warnings
    assert model.calls == [("refine", "last")] and not model.refining
    assert model.refine_label() == tray_core.REFINE
    model.refining = True
    assert model.refine_label() == tray_core.REFINING and not model.refine()[0]

    model = CliModel(1, "", "✗ no audio file\n")
    assert model.refine() == (False, "✗ no audio file")


def test_refine_is_offered_when_idle():
    model = CliModel(0)
    for state, shown in (("idle", True), ("recording", False), ("paused", False)):
        model.state = {"state": state}
        assert model.visible("refine") is shown


def test_web_recordings_are_fetched_when_idle_every_few_minutes(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(tray_core.time, "monotonic", lambda: now[0])
    model = CliModel(0, "✓ Transcribed here and sent to mento.cc: Point Acme\n")
    model.state = {"state": "idle"}
    assert not model.pull_due()  # not right at start
    now[0] += tray_core.PULL_FIRST
    assert model.pull_due() and not model.pull_due()  # once: the fetch now runs
    assert model.pull() == (True, "✓ Transcribed here and sent to mento.cc: Point Acme")
    assert model.calls == [("pull", "--auto")] and not model.pulling
    assert not model.pull_due()
    now[0] += tray_core.PULL_EVERY
    model.state = {"state": "recording"}
    assert not model.pull_due()  # never during a recording
    model.state = {"state": "idle"}
    model.refining = True
    assert not model.pull_due()
    model.refining = False
    model.state = {"state": "idle", "dictating": True}
    assert not model.pull_due()  # nor during a dictation: both want the GPU
    model.state = {"state": "idle"}
    assert model.pull_due()


def test_a_dictation_shows_like_a_recording():
    model = CliModel(0)
    model.state = {"state": "idle", "dictating": True}
    assert model.icon_name() == "mento-dictating" and model.summary() == "Dictating"
    assert model.visible("start")  # a meeting can still start
    model.state = {"state": "recording", "id": "point", "elapsed_s": 5, "dictating": True}
    assert model.summary().startswith("Recording")  # the meeting first


def test_fetch_with_nothing_to_do_says_nothing():
    model = CliModel(0, "")
    assert model.pull() == (True, None)
    model = CliModel(1, "", "✗ Not transcribed: Point Acme: transcription failed\n")
    assert model.pull() == (False, "✗ Not transcribed: Point Acme: transcription failed")


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in CLI is a shell script")
def test_a_missing_cli_is_an_error_not_a_crash(tmp_path, monkeypatch):
    """While `uv tool install` replaces mento, the command is gone for a moment: the icon shows
    an error and its next refresh finds it again (an exception would stop the refresh for good)."""
    model = tray_core.Model([str(tmp_path / "mento")])
    assert model.refresh()["state"] == "error"
    assert "mento" in model.summary()
    assert model.recent() == []
    cli = tmp_path / "mento"
    cli.write_text('#!/bin/sh\necho \'{"state": "recording", "id": "r", "elapsed_s": 75}\'\nsleep 60\n')
    cli.chmod(0o755)
    monkeypatch.setattr(tray_core, "WATCH_RETRY", 0)
    assert model.refresh()["state"] == "recording" and model.elapsed() == "01:15"
    model.stop()


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands for the CLI")
def test_the_status_is_one_process_kept_open(tmp_path, monkeypatch):
    """`mento status --json --watch` runs once, its lines are read as they come, the engine
    setting with them; when it ends, the icon shows an error, and a refresh starts it again
    after WATCH_RETRY seconds."""
    starts = tmp_path / "starts"
    cli = tmp_path / "mento"
    cli.write_text(f'#!/bin/sh\necho "$@" >> {starts}\n'
                   'for s in 1 2 3; do echo "{\\"state\\": \\"recording\\", \\"id\\": \\"r\\", \\"elapsed_s\\": $s, \\"engine\\": {\\"engine\\": \\"voxtral\\", \\"mistral\\": true}}"; sleep 0.2; done\n'
                   'echo boom >&2\n')
    cli.chmod(0o755)
    model = tray_core.Model([str(cli)])
    assert model.refresh()["elapsed_s"] == 1
    assert model.transcription() == "voxtral" and "engine" not in model.state
    model.watcher.wait(5)
    import time
    time.sleep(0.2)  # the thread reads the end
    assert model.state == {"state": "error", "error": "boom"}
    assert model.refresh()["state"] == "error"  # not started again at once
    monkeypatch.setattr(tray_core, "WATCH_RETRY", 0)
    assert model.refresh()["state"] == "recording"
    assert starts.read_text().splitlines() == ["status --json --watch"] * 2
    model.stop()


def test_recent_recordings_are_read_again_only_after_a_while_or_a_change(monkeypatch):
    model = FakeModel("local", False)
    model.call = lambda *args: (model.calls.append(args), subprocess.CompletedProcess(args, 0, "[]", ""))[1]
    model.recent()
    model.recent()
    assert len(model.calls) == 1
    model.run("stop")
    model.recent()
    assert len(model.calls) == 3


def test_a_cli_that_cannot_start_says_why_before_its_path():
    """The menu cuts the error at 80 characters: a long path (macOS temporary folders) must
    not push the cause out."""
    model = tray_core.Model(["/" + "x" * 100 + "/mento"])
    model.refresh()
    summary = model.summary()
    assert summary.startswith("Error: mento: ")
    assert summary.index("(") > len("Error: mento: ")  # the cause, then the path


def test_meetings_waiting_are_sent_when_idle(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(tray_core.time, "monotonic", lambda: now[0])
    model = CliModel(0, "Uploading audio (3 MB)…\n✓ Sent to mento.cc: point_acme\n")
    now[0] += tray_core.PULL_FIRST
    model.state = {"state": "idle"}
    assert not model.push_due()  # nothing waits
    waiting = [{"id": "point_acme", "error": "mento.cc unreachable"}]
    model.state = {"state": "recording", "id": "x", "to_send": waiting}
    assert not model.push_due()  # never during a recording
    model.state = {"state": "idle", "to_send": waiting}
    assert model.summary() == "Idle · 1 meeting to send to mento.cc"
    assert model.push_due() and not model.push_due()
    assert model.push() == (True, "✓ Sent to mento.cc: point_acme")
    assert model.calls == [("push", "--pending")] and not model.push_due()
    now[0] += tray_core.PUSH_EVERY
    assert model.push_due()

    model = CliModel(1, "", "✗ point_acme: mento.cc unreachable\n")
    assert model.push() == (False, None)  # in the status line, no notification


def test_a_connected_computer_is_asked_once_then_follows_the_menu():
    model = CliModel(0, "")
    assert model.ask_sending() is None  # not connected: nothing to ask
    model.auto_push = {"connected": True, "on": True, "asked": False}
    assert "Finished meetings" in model.ask_sending() and model.ask_sending() is None
    assert model.set_sending(True)[0]  # the choice already shown answers too
    assert model.set_sending(True) == (True, "") and model.set_sending(False)[0]
    assert model.calls == [("auto-push", "on"), ("auto-push", "off")] and not model.sending()

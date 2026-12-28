import sys
import time

import numpy as np
import pytest

from mento import control, devices, mac_audio

from .conftest import FakeDevice
from .test_recorder import run_in_thread, wait  # noqa: F401 — a fixture

# Stands for mento-system-audio: an event, then `blocks` blocks of 0.1 s of a constant sound
PROGRAM = """
import sys, time
event, blocks = sys.argv[1], int(sys.argv[2])
print("a message of the system", file=sys.stderr)
print(event, file=sys.stderr, flush=True)
for _ in range(blocks):
    time.sleep(0.1)
    sys.stdout.buffer.write((8000).to_bytes(2, "little") * 4800)
    sys.stdout.buffer.flush()
"""


def device(event, blocks=1000):
    return mac_audio.SystemAudio([sys.executable, "-c", PROGRAM, event, blocks])


def test_samples_are_floats():
    with device('{"event": "heard"}').recorder(48000, 1) as rec:
        block = rec.record(4800)
    assert block.shape == (4800, 1)
    assert np.allclose(block, 8000 / 32767)


def test_a_dead_program_is_replaced_and_its_absence_is_silence(monkeypatch):
    monkeypatch.setattr(mac_audio, "RESTART_S", 0.3)
    system = device("{}", blocks=1)
    with system.recorder(48000, 1) as rec:
        rec.record(4800)
        gap = rec.record(4800)
        assert "stopped (code 0)" in system.problem
        assert len(gap) >= 0.25 * 48000 and not gap.any()  # a coarse clock on Windows
        assert rec.record(4800).any()  # started again


def test_a_refusal_is_told_and_the_recording_goes_on(cfg, session, run_in_thread, monkeypatch):  # noqa: F811
    told = []
    monkeypatch.setattr("mento.media.notify", lambda title, text: told.append(text))
    control.start(session, cfg.recordings_dir,
                  spawn=run_in_thread((FakeDevice(440), device('{"event": "silent"}'))))
    wait(lambda: session.read().get("warning"))
    assert session.read()["warning"] == mac_audio.NOT_HEARD
    time.sleep(0.6)
    assert session.status() == "recording" and told == [mac_audio.NOT_HEARD]  # once
    control.stop(session, out=lambda _: None)


def test_the_warning_goes_once_heard():
    system = device('{"event": "heard"}')
    system.problem = mac_audio.NOT_HEARD
    with system.recorder(48000, 1):
        wait(lambda: system.problem is None)


@pytest.mark.parametrize("version, expected", [("14.1", False), ("14.2.1", True), ("26.0", True)])
def test_supported_versions(monkeypatch, version, expected):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(mac_audio.platform, "mac_ver", lambda: (version, ("", "", ""), ""))
    assert mac_audio.supported() is expected
    assert ("Mento.app" in devices.no_system_audio()) is expected

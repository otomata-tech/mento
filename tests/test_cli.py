import json

import pytest

from mento import cli, config
from mento.trim import find_cut

COMMANDS = ["start", "pause", "resume", "stop", "status", "tray", "transcribe", "trim", "list", "show",
            "cat", "search", "path", "rename", "open", "push", "setup", "install", "live", "context", "engine",
            "refine", "pull", "login"]


@pytest.mark.parametrize("command", COMMANDS)
def test_every_command_has_help(command, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([command, "--help"])
    assert exc.value.code == 0
    assert f"mento {'transcribe' if command == 'refine' else command}" in capsys.readouterr().out


def test_status_idle_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "state_dir", lambda: tmp_path)
    monkeypatch.setenv("RECORDINGS_DIR", str(tmp_path / "rec"))
    assert cli.main(["status", "--json"]) == 0
    assert capsys.readouterr().out.strip() == '{"state": "idle"}'


def test_errors_exit_1(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "state_dir", lambda: tmp_path)
    monkeypatch.setenv("RECORDINGS_DIR", str(tmp_path / "rec"))
    assert cli.main(["pause"]) == 1
    assert "not recording" in capsys.readouterr().err


def test_config_roundtrip_keeps_quotes():
    values = {"LOCAL_SPEAKER": 'Alexis "l\'IA"', "MENTO_API_URL": 'https://x/"a"'}
    assert config.parse(config.dump(values)) == values


def test_config_refuses_a_line_break():
    with pytest.raises(ValueError, match="LOCAL_SPEAKER"):
        config.dump({"LOCAL_SPEAKER": 'A"\nMENTO_API_URL="https://ailleurs.example'})


def test_config_reads_the_shell_format():
    assert config.parse('HF_TOKEN="hf_x"\n# comment\nLOCAL_SPEAKER=Alexis\n') == {
        "HF_TOKEN": "hf_x", "LOCAL_SPEAKER": "Alexis"}


def test_trim_cut_points():
    # first long silence after 5 min, silences denser after it
    silences = [(100, 4), (400, 12), (450, 5), (500, 5)]
    assert find_cut(silences, 900) == 400
    # long silences only in the first 5 min: nothing to cut
    assert find_cut([(60, 20)], 900) is None


def test_start_runs_live_by_default_and_records_without_it(cfg, session, monkeypatch, capsys):
    from mento import cli
    started, lives = [], []
    folder = cfg.recordings_dir / "x"
    folder.mkdir()
    monkeypatch.setattr(cli.control, "start",
                        lambda s, d, name: (started.append(name), (folder, {"system_audio": True}))[1])
    monkeypatch.setattr(cli.control, "start_live", lambda *a: lives.append(a))
    monkeypatch.setattr(cli, "live_engine", lambda c, a: ("whisperx", "large-v3-turbo"))
    args = cli.build_parser().parse_args(["start"])
    cli.cmd_start(cfg, session, args)
    assert len(lives) == 1

    def not_ready(c, a):
        raise cli.LiveError("WhisperX not installed")
    monkeypatch.setattr(cli, "live_engine", not_ready)
    cli.cmd_start(cfg, session, args)
    assert len(started) == 2 and len(lives) == 1
    assert "No live transcript: WhisperX not installed" in capsys.readouterr().out
    with pytest.raises(cli.LiveError):
        cli.cmd_start(cfg, session, cli.build_parser().parse_args(["start", "--live"]))
    cli.cmd_start(cfg, session, cli.build_parser().parse_args(["start", "--no-live"]))
    assert started == [None, None, None]


def test_start_with_participants_names_the_folder(cfg, session, monkeypatch, tmp_path, capsys):
    from mento import cli, context
    monkeypatch.chdir(tmp_path)
    names = []
    folder = cfg.recordings_dir / "x"
    folder.mkdir(parents=True)
    monkeypatch.setattr(cli.control, "start",
                        lambda s, d, name: (names.append(name), (folder, {"system_audio": True}))[1])
    cli.cmd_start(cfg, session, cli.build_parser().parse_args(
        ["start", "--no-live", "--with", "Alexis, Camille Roux", "--prompt", "Participants : Jean Martin"]))
    assert names == ["camille_roux_jean_martin"]  # the local speaker left out
    assert context.declared(folder) == ["Alexis", "Camille Roux"]
    assert "Participants  Alexis, Camille Roux, Jean Martin" in capsys.readouterr().out


def test_named_folder_takes_a_number_when_it_exists(cfg, session):
    from mento import control

    def spawn(folder):
        session.write(status="recording", folder=str(folder))

    first, _ = control.start(session, cfg.recordings_dir, name="camille_roux", spawn=spawn)
    session.clear()
    second, _ = control.start(session, cfg.recordings_dir, name="camille_roux", spawn=spawn)
    assert first.name.endswith("_camille_roux") and second.name == first.name + "_2"


def test_engine_is_stored_without_the_environment(tmp_path, monkeypatch, capsys):
    file = tmp_path / "mento.conf"
    monkeypatch.setattr(config, "config_file", lambda: file)
    monkeypatch.delenv("TRANSCRIBE_ENGINE", raising=False)
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    assert cli.main(["engine", "voxtral"]) == 1  # no key, nothing written
    assert "MISTRAL_API_KEY" in capsys.readouterr().err and not file.exists()

    monkeypatch.setenv("MISTRAL_API_KEY", "mk")
    assert cli.main(["engine", "voxtral", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"engine": "voxtral", "setting": "voxtral",
                                                   "mistral": True}
    assert config.parse(file.read_text(encoding="utf-8")) == {"TRANSCRIBE_ENGINE": "voxtral"}

    assert cli.main(["engine", "auto"]) == 0
    assert "TRANSCRIBE_ENGINE: auto" in capsys.readouterr().out
    assert config.parse(file.read_text(encoding="utf-8")) == {}


@pytest.fixture
def stopped(cfg, session, monkeypatch):
    """`mento stop` of a recording whose live transcript ends as the test says."""
    from mento import live
    folder = cfg.recordings_dir / "recording_20261215_100000"
    folder.mkdir(parents=True)
    monkeypatch.setattr(cli.control, "stop", lambda s: (folder, 60))
    monkeypatch.setattr(live, "POLL_S", 0.01)

    def stop(**state):
        if state:
            live.write_state(folder, **state)
        return cli.main(["stop"])
    monkeypatch.setattr(cli, "Session", lambda d: session)
    monkeypatch.setattr(cli, "state_dir", lambda: session.dir)
    monkeypatch.setattr(cli.Config, "load", lambda: cfg)
    return stop


def test_stop_without_live_only_encodes(stopped, capsys):
    assert stopped() == 0
    out = capsys.readouterr().out
    assert "■ Stopped (1m00)" in out and "Transcript" not in out


def test_stop_waits_for_the_live_transcript(stopped, capsys):
    assert stopped(status="done", transcript="written", sent="rec_1") == 0
    out = capsys.readouterr().out
    assert "✓ Transcript (live):" in out and "mento refine" in out
    assert "✓ Sent to mento.cc: recording rec_1" in out


def test_stop_reports_a_failed_send_but_keeps_the_transcript(stopped, capsys):
    assert stopped(status="done", transcript="written", send_error="HTTP 502") == 1
    captured = capsys.readouterr()
    assert "✓ Transcript (live):" in captured.out
    assert "not sent to mento.cc: HTTP 502 — the panel icon sends it again" in captured.err


def test_stop_reports_a_failed_live_transcript(stopped, capsys):
    assert stopped(status="failed", error="LiveError: empty") == 1
    assert "live transcript failed: LiveError: empty" in capsys.readouterr().err


def test_refine_sends_the_transcript_with_live_push(cfg, session, monkeypatch, capsys):
    from mento import push, transcribe
    folder = cfg.recordings_dir / "recording_20261215_100000"
    folder.mkdir(parents=True)
    (folder / "audio.mp3").write_bytes(b"")
    monkeypatch.setattr(cli.Config, "load", lambda: cfg)
    monkeypatch.setattr(cli, "Session", lambda d: session)
    monkeypatch.setattr(cli, "state_dir", lambda: session.dir)
    monkeypatch.setattr(transcribe, "transcribe", lambda c, **kw: kw["folder"] / "transcript.txt")
    sent = []
    monkeypatch.setattr(push, "push", lambda f, token, base_url, by_itself: sent.append(f) or "rec_1")
    assert cli.main(["refine", "last"]) == 0
    assert sent == [] and "Sent" not in capsys.readouterr().out  # LIVE_PUSH=0

    cfg.values.update(LIVE_PUSH="1", MENTO_API_TOKEN="mento_pat_x")
    assert cli.main(["refine", "last"]) == 0
    assert sent == [folder] and "✓ Sent to mento.cc: recording rec_1" in capsys.readouterr().out

    def turned_off_meanwhile(c, **kw):
        cfg.values["AUTO_PUSH"] = "0"
        return kw["folder"] / "transcript.txt"
    with monkeypatch.context() as m:
        m.setattr(cli.Config, "load", lambda: type(cfg)(dict(cfg.values)))
        m.setattr(transcribe, "transcribe", turned_off_meanwhile)
        assert cli.main(["refine", "last"]) == 0 and sent == [folder]
    cfg.values["AUTO_PUSH"] = "1"

    def down(*a, **kw):
        raise push.PushError("mento.cc unreachable: ConnectError")
    monkeypatch.setattr(push, "push", down)
    assert cli.main(["refine", "last"]) == 1
    assert "not sent to mento.cc: mento.cc unreachable" in capsys.readouterr().err


@pytest.mark.parametrize("auto_push, sent", [("1", True), ("0", False)])
def test_stop_sends_the_audio_when_the_live_transcript_failed(cfg, stopped, monkeypatch, capsys,
                                                               auto_push, sent):
    from mento import push
    cfg.values.update(AUTO_PUSH=auto_push, MENTO_API_TOKEN="t")
    pushed = []
    monkeypatch.setattr(push, "push", lambda f, *a, **k: pushed.append(f.name) or "rec_1")
    assert stopped(status="failed", error="no GPU") == 1
    err = capsys.readouterr().err
    assert "no GPU" in err and ("The audio is on mento.cc" in err) is sent
    assert pushed == (["recording_20261215_100000"] if sent else [])


def test_status_warns_of_a_live_transcript_that_fails(session, tmp_path):
    from mento import live
    session.write(status="recording", folder=str(tmp_path), recorded_s=0.0, segment_start=None)
    assert "warning" not in cli.status_data(session)  # recorded without a live transcript
    live.write_state(tmp_path, status="running")
    assert "warning" not in cli.status_data(session)
    live.write_state(tmp_path, status="running", error="no GPU")
    assert "no GPU" in cli.status_data(session)["warning"]
    live.write_state(tmp_path, status="running")
    assert "warning" not in cli.status_data(session)  # it works again


def test_the_cli_loads_without_numpy():
    """The panel icon runs `mento status` every second: numpy (and the BLAS threads it starts,
    over 2 s of CPU per call) is loaded only where audio is processed."""
    import subprocess
    import sys
    code = "import sys, mento.cli, mento.control, mento.live, mento.transcribe; sys.exit('numpy' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def test_status_watch_writes_a_line_per_second_until_stdout_is_closed(tmp_path):
    import subprocess
    import sys
    proc = subprocess.Popen([sys.executable, "-m", "mento", "status", "--json", "--watch"],
                            stdout=subprocess.PIPE, text=True)
    lines = [json.loads(proc.stdout.readline()) for _ in range(2)]
    assert all(line["state"] for line in lines)
    proc.stdout.close()
    assert proc.wait(5) == 0

import json

import pytest

from mento import cli, config
from mento.trim import find_cut

COMMANDS = ["start", "pause", "resume", "stop", "status", "tray", "transcribe", "trim", "list", "show",
            "cat", "search", "path", "rename", "open", "push", "setup", "install", "live", "context", "engine"]


@pytest.mark.parametrize("command", COMMANDS)
def test_every_command_has_help(command, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([command, "--help"])
    assert exc.value.code == 0
    assert f"mento {command}" in capsys.readouterr().out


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
    monkeypatch.setattr(cli.control, "start", lambda s, d: (started.append(1), (folder, {"system_audio": True}))[1])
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
    assert len(started) == 3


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

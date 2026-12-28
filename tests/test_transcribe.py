import sys
import types

import httpx
import numpy as np
import pytest

from mento import context

from mento import transcribe as tr
from mento.library import read_meta, set_meta
from mento.media import ffmpeg


def test_parse_speakers():
    assert tr.parse_speakers("") is None
    assert tr.parse_speakers("3") == (3, 3)
    assert tr.parse_speakers("2-4") == (2, 4)
    for bad in ("x", "4-2", "2-"):
        with pytest.raises(tr.TranscribeError):
            tr.parse_speakers(bad)


def test_old_config_key_must_move_to_mento_md(cfg):
    cfg.values["WHISPER_INITIAL_PROMPT"] = "Claude"
    with pytest.raises(context.ContextError, match="MENTO.md"):
        tr.transcribe(cfg, file="x.mp3", out=lambda _: None)


def test_voxtral_request_and_speaker_names(cfg, tmp_path):
    wav = tmp_path / "input.wav"
    ffmpeg("-f", "lavfi", "-i", "sine=d=1", str(wav))
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        seen["body"] = request.read()
        return httpx.Response(200, json={"segments": [
            {"start": 0.0, "end": 1.0, "text": "Bonjour", "speaker_id": "speaker_2"},
            {"start": 1.0, "end": 2.0, "text": "Salut", "speaker_id": "speaker_1"},
            {"start": 2.0, "end": 3.0, "text": "Re", "speaker_id": "speaker_2"},
        ]})

    segments = tr.run_voxtral(wav, cfg, model="voxtral-mini-2602", language="fr",
                              vocab="Claude Code, DSN", speakers=None, log_path=tmp_path / "v.log",
                              client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert seen["auth"] == "Bearer mk"
    body = seen["body"]
    for field in (b'name="diarize"\r\n\r\ntrue', b'name="timestamp_granularities"\r\n\r\nsegment',
                  b'name="context_bias"\r\n\r\nClaude\r\n',
                  b'name="context_bias"\r\n\r\nCode\r\n', b'name="context_bias"\r\n\r\nDSN',
                  b'name="language"\r\n\r\nfr', b'filename="audio.mp3"'):
        assert field in body
    assert [s["speaker"] for s in segments] == ["SPEAKER_00", "SPEAKER_01", "SPEAKER_00"]


def test_voxtral_error_is_reported(cfg, tmp_path):
    wav = tmp_path / "input.wav"
    ffmpeg("-f", "lavfi", "-i", "sine=d=1", str(wav))
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401, text="bad key")))
    with pytest.raises(tr.TranscribeError, match="401"):
        tr.run_voxtral(wav, cfg, model="voxtral-mini-2602", language="", vocab="", speakers=None,
                       log_path=tmp_path / "v.log", client=client)


@pytest.mark.parametrize("model", ["voxtral-mini-transcribe-3", "voxtral-mini-latest", "voxtral-small-latest", ""])
def test_voxtral_sends_nothing_with_another_model(cfg, tmp_path, model):
    sent = []
    client = httpx.Client(transport=httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(200, json={})))
    with pytest.raises(tr.TranscribeError, match="not accepted.*voxtral-mini-2602"):
        tr.run_voxtral(tmp_path / "input.wav", cfg, model=model, language="", vocab="", speakers=None,
                       log_path=tmp_path / "v.log", client=client)
    assert not sent


def test_context_bias_gives_single_words():
    assert tr.context_bias("Claude Code, RGPD., claude, à, Jean-Marc d'Acme,\nR&D ; mento.cc") == [
        "Claude", "Code", "RGPD", "Jean-Marc", "d'Acme", "R&D", "mento.cc"]
    assert tr.context_bias(" , . ") == []
    assert len(tr.context_bias(" ".join(f"mot{i}" for i in range(150)))) == tr.MAX_TERMS


def test_pipeline_writes_transcript_and_meta(cfg, monkeypatch):
    folder = cfg.recordings_dir / "20261119_test"
    folder.mkdir()
    ffmpeg("-f", "lavfi", "-i", "sine=d=2", "-ac", "2", str(folder / "audio.mp3"))
    calls = {}

    def fake(wav, cfg_, **kw):
        calls.update(kw)
        assert wav.exists()
        return [{"start": 0.5, "end": 1.5, "speaker": "SPEAKER_00",
                 "text": " Bonjour l'équipe, on y va, on y va, on y va, on y va"}]

    monkeypatch.setitem(tr.RUNNERS, "whisperx", fake)
    path = tr.transcribe(cfg, folder=folder, engine="whisperx", prompt="DSN", speakers="2-4",
                         names=["Camille Roux", "Jean Martin"], out=lambda _: None)
    assert path.read_text(encoding="utf-8") == "[00:00] SPEAKER_00: Bonjour l'équipe, on y va\n"  # loop cut
    assert calls["speakers"] == (2, 4) and calls["vocab"] == "Claude, Oto, Camille Roux, Jean Martin, DSN"
    meta = read_meta(folder)["transcription"]
    assert meta["engine"] == "whisperx" and meta["speakers"] == "2-4" and meta["dual_track"] is False
    assert meta["participants"] == ["Camille Roux", "Jean Martin"]  # for the agent to attribute


def test_unknown_engine(cfg):
    with pytest.raises(tr.TranscribeError, match="unknown engine"):
        tr.transcribe(cfg, folder=cfg.recordings_dir, engine="nope")


@pytest.mark.parametrize("setting, which, expected", [
    ("", {"whisperx", "nvidia-smi"}, "whisperx"),  # WhisperX can use an NVIDIA GPU
    ("", {"whisperx"}, "local"),                   # no GPU: WhisperX would crawl
    ("", {"nvidia-smi"}, "local"),
    ("voxtral", {"whisperx", "nvidia-smi"}, "voxtral"),
    ("whisperx", set(), "whisperx"),  # asked for: its own error if it is missing
])
def test_engine_resolution(cfg, monkeypatch, setting, which, expected):
    cfg.values["TRANSCRIBE_ENGINE"] = setting
    monkeypatch.setattr(tr.shutil, "which", lambda name: f"/bin/{name}" if name in which else None)
    assert tr.resolve_engine(cfg) == expected
    assert tr.resolve_engine(cfg, "local") == "local"


def test_local_engine_pins_the_local_speaker_and_others(cfg, monkeypatch):
    """No diarization: the mic track gives LOCAL_SPEAKER, the rest is the remote side."""
    folder = cfg.recordings_dir / "20261119_local"
    folder.mkdir()
    ffmpeg("-f", "lavfi", "-i", "sine=f=300:d=6", "-filter_complex",
           "[0:a]volume='if(lt(t,3),1,0)':eval=frame[l];[0:a]volume='if(lt(t,3),0,1)':eval=frame[r];"
           "[l][r]join=inputs=2:channel_layout=stereo[out]", "-map", "[out]",
           "-metadata", f"comment={tr.config.DUAL_TRACK_TAG}", str(folder / "audio.mp3"))
    seen = {}

    class Whisper:
        def segments(self, audio, *, language=None, vocab="", previous=""):
            seen.update(samples=len(audio), language=language, vocab=vocab, previous=previous)
            yield {"start": 0.2, "end": 2.5, "text": " Bonjour."}
            yield {"start": 3.5, "end": 5.5, "text": " Salut."}

    monkeypatch.setattr(tr.local_whisper, "load", lambda model: seen.update(model=model) or Whisper())
    printed = []
    path = tr.transcribe(cfg, folder=folder, engine="local", language="fr", out=printed.append)
    assert path.read_text(encoding="utf-8") == "[00:00] Alexis: Bonjour.\n[00:03] Interlocuteurs: Salut.\n"
    assert seen["model"] == "large-v3-turbo" and seen["language"] == "fr"
    assert seen["vocab"] == "Claude, Oto" and seen["previous"] == ""
    assert 5.5 * 16000 < seen["samples"] < 6.5 * 16000
    assert "Bonjour." in printed
    meta = read_meta(folder)["transcription"]
    assert meta["engine"] == "local" and meta["dual_track"] is True and meta["participants"] == []
    # A single remote participant, declared at start: the remote side carries their name
    set_meta(folder, {"participants": ["Camille Roux"]})
    path = tr.transcribe(cfg, folder=folder, engine="local", language="fr", out=printed.append)
    assert path.read_text(encoding="utf-8") == "[00:00] Alexis: Bonjour.\n[00:03] Camille Roux: Salut.\n"
    assert read_meta(folder)["transcription"]["participants"] == ["Camille Roux"]


def test_local_engine_errors(monkeypatch):
    monkeypatch.setattr(tr.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(tr.TranscribeError, match="not installed"):
        tr.load_local("small")
    monkeypatch.setattr(tr, "check_local", lambda: None)
    monkeypatch.setattr(tr.local_whisper, "uses_mlx", lambda: True)
    with pytest.raises(tr.TranscribeError, match="unknown model for mlx-whisper"):
        tr.load_local("nope")


def test_local_whisper_reads_the_prepared_wav(tmp_path):
    from mento import local_whisper
    wav = tr.prepare_input(make_tone(tmp_path), False, tmp_path)
    samples = local_whisper.load_wav(wav)
    assert samples.dtype == "float32" and len(samples) == 16000 and 0.1 < abs(samples).max() <= 1
    with pytest.raises(ValueError, match="16 kHz"):
        local_whisper.load_wav(make_tone(tmp_path))


def make_tone(tmp_path):
    path = tmp_path / "tone.wav"
    ffmpeg("-f", "lavfi", "-i", "sine=d=1", "-ar", "48000", str(path))
    return path


class FakeModel:
    """faster_whisper.WhisperModel, keeping what transcribe was given."""
    def __init__(self, *args, **kw):
        self.kw = None

    def transcribe(self, audio, **kw):
        self.kw = kw
        return iter([types.SimpleNamespace(start=0, end=1, text=" Bonjour")]), None


def test_faster_whisper_takes_the_vocabulary_as_hotwords(monkeypatch):
    from mento import local_whisper
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeModel))
    whisper = local_whisper.FasterWhisper("small")
    segments = list(whisper.segments(np.zeros(16000, np.float32), language="fr",
                                     vocab="Acme, DSN", previous="la suite"))
    assert segments == [{"start": 0.0, "end": 1.0, "text": " Bonjour"}]
    kw = whisper.model.kw
    assert kw["hotwords"] == "Acme, DSN." and kw["initial_prompt"] == "la suite"
    assert kw["condition_on_previous_text"] is False and kw["compression_ratio_threshold"] == 2.4
    assert kw["log_prob_threshold"] == -1.0 and kw["no_speech_threshold"] == 0.6
    assert kw["no_repeat_ngram_size"] == 10
    list(whisper.segments(np.zeros(16000, np.float32)))
    assert whisper.model.kw["hotwords"] is None and whisper.model.kw["initial_prompt"] is None


def test_mlx_whisper_puts_the_vocabulary_in_the_prompt(monkeypatch):
    from mento import local_whisper
    seen = []

    def transcribe(audio, **kw):
        seen.append(kw)
        return {"segments": [{"start": 0, "end": 1, "text": " Bonjour"}]}

    monkeypatch.setitem(sys.modules, "mlx_whisper", types.SimpleNamespace(transcribe=transcribe))
    whisper = local_whisper.MlxWhisper("small")
    list(whisper.segments(np.zeros(16000, np.float32), vocab="Acme, DSN", previous="la suite"))
    assert seen[-1]["initial_prompt"] == "Acme, DSN.\nla suite"  # no hotwords in mlx-whisper
    assert seen[-1]["condition_on_previous_text"] is False and seen[-1]["logprob_threshold"] == -1.0
    assert "hotwords" not in seen[-1] and "no_repeat_ngram_size" not in seen[-1]

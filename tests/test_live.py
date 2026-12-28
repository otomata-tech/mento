import sys
import threading
import time

import numpy as np
import pytest

from mento import config, control, library, live, outbox, push
from mento.media import ffmpeg
from mento.push import PushError
from mento.recorder import SAMPLE_RATE, finalize


@pytest.fixture(autouse=True)
def config_file(cfg, monkeypatch):
    """What the live process reads again at the end of the meeting."""
    monkeypatch.setattr(config.Config, "load", lambda: cfg)


def tone(seconds, freq, amplitude=0.3):
    idx = np.arange(int(seconds * SAMPLE_RATE))
    return (amplitude * 32767 * np.sin(2 * np.pi * freq * idx / SAMPLE_RATE)).astype("<i2")


def silence(seconds):
    return np.zeros(int(seconds * SAMPLE_RATE), "<i2")


@pytest.fixture
def recording(cfg, session):
    """A recording in progress: 45 s where the remote side speaks, then the mic."""
    folder = cfg.recordings_dir / "recording_20261119_100000"
    folder.mkdir()
    # remote 2-14 s, silence 14-15 s, mic 15-30 s, remote 30-45 s
    mic = np.concatenate([silence(15), tone(15, 440), silence(15)])
    system = np.concatenate([silence(2), tone(12, 880), silence(16), tone(15, 660)])
    (folder / "mic.pcm").write_bytes(mic.tobytes())
    (folder / "system.pcm").write_bytes(system.tobytes())
    (folder / "MENTO.md").write_text("Claude, Oto\n", encoding="utf-8")  # frozen at start
    session.write(status="recording", folder=str(folder))
    return folder


def fake_runner(calls):
    def run(wav, cfg, **kw):
        calls.append(kw)
        assert wav.exists()
        return [{"start": 1.0, "end": 9.0, "speaker": "SPEAKER_00", "text": f" piece {len(calls)}"}]
    return run


def test_cut_point_picks_the_quietest_frame():
    levels = [-20.0] * 300
    levels[150] = -90.0
    assert live.cut_point(levels, 10, 20) == 151
    levels[50] = -100.0  # before the minimum length: ignored
    assert live.cut_point(levels, 10, 20) == 151


def test_pieces_cut_at_silence_with_local_speaker(cfg, session, recording):
    calls = []
    live.context.inject(recording, "DSN")
    lv = live.Live(recording, cfg, engine="voxtral", language="fr",
                   runner=fake_runner(calls), session=session)
    paths, end = lv.next_piece()
    assert 14 * SAMPLE_RATE < end <= 15 * SAMPLE_RATE  # within the silence at 14-15 s
    lv.transcribe_piece(paths, end)
    paths, end = lv.next_piece()
    lv.transcribe_piece(paths, end)

    assert calls[0]["vocab"] == "Claude, Oto, DSN" and calls[0]["language"] == "fr"
    lines = live.live_file(recording).read_text(encoding="utf-8").splitlines()
    assert lines == ["[00:01] Interlocuteurs: piece 1", "[00:15] Alexis: piece 2"]


def test_silent_piece_is_not_sent(cfg, session, recording):
    for name in ("mic.pcm", "system.pcm"):
        (recording / name).write_bytes(silence(25).tobytes())
    calls = []
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner(calls), session=session)
    lv.transcribe_piece(*lv.next_piece())
    assert calls == [] and not live.live_file(recording).exists() and lv.offset > 0


def test_failed_piece_is_retried_and_reported(cfg, session, recording, monkeypatch):
    monkeypatch.setattr(live, "POLL_S", 0.05)
    monkeypatch.setattr(live, "RETRY_S", 0.1)
    attempts = []

    def flaky(wav, cfg_, **kw):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("HTTP 503")
        return [{"start": 0, "end": 1, "text": "ok"}]

    lv = live.Live(recording, cfg, engine="voxtral", runner=flaky, session=session)
    t = threading.Thread(target=lv.run, daemon=True)
    t.start()
    deadline = time.time() + 10
    while len(attempts) < 2 and time.time() < deadline:
        time.sleep(0.05)
    stop(session, recording)
    t.join(timeout=20)
    state = live.read_state(recording)
    assert state["status"] == "done" and "error" not in state
    assert state["transcribed_s"] == 45 and state["transcript"] == "written"
    assert len(attempts) >= 2


def stop(session, folder):
    """What the recorder does at stop, once the live process left the tracks alone."""
    session.write(status="stopping", folder=str(folder))
    deadline = time.time() + 10
    while (live.read_state(folder) or {}).get("status") != "finishing" and time.time() < deadline:
        time.sleep(0.05)
    finalize(folder)
    session.clear()


def test_stop_transcribes_the_rest_and_writes_the_transcript(cfg, session, recording):
    calls = []
    lv = live.Live(recording, cfg, engine="voxtral", language="fr", runner=fake_runner(calls),
                   session=session)
    lv.transcribe_piece(*lv.next_piece())  # 0-15 s during the meeting
    finalize(recording)  # stop: audio.mp3, tracks deleted
    session.clear()
    live.context.declare(recording, ["Camille Roux"])  # known by the end only
    lv.run()

    state = live.read_state(recording)
    assert state["status"] == "done" and state["transcript"] == "written"
    assert state["offset"] == 45 * SAMPLE_RATE and len(calls) == 3  # the 30 s left: two pieces
    lines = live.live_file(recording).read_text(encoding="utf-8").splitlines()
    assert lines[0] == "[00:01] Interlocuteurs: piece 1" and lines[1] == "[00:15] Alexis: piece 2"
    transcript = (recording / "transcript.txt").read_text(encoding="utf-8").splitlines()
    assert transcript[:2] == ["[00:01] Camille Roux: piece 1", "[00:15] Alexis: piece 2"]
    assert transcript[2].endswith("Camille Roux: piece 3")
    meta = library.read_meta(recording)["transcription"]
    assert meta["source"] == "live" and meta["engine"] == "voxtral" and meta["language"] == "fr"
    assert meta["model"] == "voxtral-mini-2602" and meta["dual_track"] is True
    assert meta["participants"] == ["Camille Roux"] and "Camille Roux" in meta["prompt"]
    # read as any transcript
    assert [x["speaker"] for x in library.read_lines(recording)] == ["Camille Roux", "Alexis",
                                                                      "Camille Roux"]


def test_stop_keeps_a_transcript_made_meanwhile(cfg, session, recording):
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner([]), session=session)
    finalize(recording)
    session.clear()
    (recording / "transcript.txt").write_text("[00:01] SPEAKER_00: refined\n", encoding="utf-8")
    lv.run()
    assert live.read_state(recording)["transcript"] == "kept"
    assert (recording / "transcript.txt").read_text(encoding="utf-8") == "[00:01] SPEAKER_00: refined\n"


def test_silent_meeting_fails_the_live_transcript(cfg, session, recording):
    for name in ("mic.pcm", "system.pcm"):
        (recording / name).write_bytes(silence(25).tobytes())
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner([]), session=session)
    finalize(recording)
    session.clear()
    with pytest.raises(live.LiveError, match="empty"):
        lv.run()
    assert not (recording / "transcript.txt").exists()


def test_a_piece_failing_after_the_stop_fails_the_live_transcript(cfg, session, recording, monkeypatch):
    monkeypatch.setattr(live, "RETRY_S", 0)

    def broken(wav, cfg_, **kw):
        raise RuntimeError("HTTP 503")

    lv = live.Live(recording, cfg, engine="voxtral", runner=broken, session=session)
    finalize(recording)
    session.clear()
    with pytest.raises(RuntimeError, match="503"):
        lv.run()
    assert live.read_state(recording)["status"] == "finishing"  # main() writes failed


def test_transcript_is_sent_to_mento_cc(cfg, session, recording):
    cfg.values["LIVE_PUSH"] = "1"  # AUTO_PUSH, empty, follows it
    pusher = FakePusher()
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner([]), session=session,
                   pusher=pusher)
    finalize(recording)
    session.clear()
    lv.run()
    state = live.read_state(recording)
    assert state["sent"] == "rec_1" and pusher.transcripts == 1
    assert pusher.sent[-1][2] == "done"  # the live lines first

    pusher.fail_transcript = True
    (recording / "transcript.txt").unlink()
    live.Live(recording, cfg, engine="voxtral", runner=fake_runner([]), session=session,
              pusher=pusher).run()
    state = live.read_state(recording)
    assert state["transcript"] == "written" and "sent" not in state
    assert "HTTP 502" in state["send_error"]
    assert [f for f, _ in outbox.waiting(recording.parent)] == [recording]  # sent again by the icon


@pytest.mark.parametrize("before, after", [("1", "0"), ("0", "1"), ("", "0")])
def test_the_choice_made_during_the_meeting_holds_for_it(cfg, session, recording, before, after):
    cfg.values.update(LIVE_PUSH="1", AUTO_PUSH=before)
    pusher = FakePusher()
    lv = live.Live(recording, config.Config(dict(cfg.values)), engine="voxtral", runner=fake_runner([]),
                   session=session, pusher=pusher)
    cfg.values["AUTO_PUSH"] = after  # the config file, changed by the icon meanwhile
    finalize(recording)
    session.clear()
    lv.run()
    assert pusher.transcripts == int(after)
    assert live.read_state(recording)["status"] == "done"


@pytest.mark.parametrize("live_push, auto_push", [("1", "0"), ("0", "1")])
def test_the_live_lines_and_the_finished_meeting_are_two_settings(cfg, session, recording, monkeypatch,
                                                                  live_push, auto_push):
    cfg.values.update(LIVE_PUSH=live_push, AUTO_PUSH=auto_push, MENTO_API_TOKEN="t")
    whole, pusher = [], FakePusher()
    monkeypatch.setattr(push, "push", lambda folder, *a, **kw: whole.append(folder) or "rec_1")
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner([]), session=session,
                   pusher=pusher if live_push == "1" else None)
    finalize(recording)
    session.clear()
    lv.run()
    assert bool(pusher.sent) is (live_push == "1") and pusher.transcripts == 0
    assert whole == ([recording] if auto_push == "1" else [])
    assert live.read_state(recording).get("sent") == ("rec_1" if auto_push == "1" else None)


def test_the_heartbeat_goes_on_while_the_transcript_is_sent(cfg, session, recording, monkeypatch):
    monkeypatch.setattr(live, "POLL_S", 0.05)
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner([]), session=session,
                   pusher=FakePusher())
    fresh = []

    def slow_send():  # a long mp3 on a slow line
        start = time.time()
        time.sleep(0.3)
        fresh.append(live.read_state(recording)["heartbeat"] > start)
        return "rec_1"

    assert lv.beating(slow_send) == "rec_1" and fresh == [True]


def finished(folder, **state):
    live.write_state(folder, **state)


def test_wait_finished_reports_how_the_live_transcript_ended(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "POLL_S", 0.01)
    finished(tmp_path, status="done", transcript="written", sent="rec_1")
    assert live.wait_finished(tmp_path, out=lambda _: None)["sent"] == "rec_1"
    finished(tmp_path, status="done", pushed=3)  # a live started by an older mento
    with pytest.raises(live.LiveError, match="without writing transcript.txt"):
        live.wait_finished(tmp_path)
    finished(tmp_path, status="failed", error="LiveError: empty")
    with pytest.raises(live.LiveError, match="failed: LiveError: empty"):
        live.wait_finished(tmp_path)
    finished(tmp_path, status="finishing", transcribed_s=75)
    told = []
    with pytest.raises(live.LiveError, match=r"not done after 0 min \(01:15 transcribed\)"):
        live.wait_finished(tmp_path, timeout=0.05, out=told.append)
    assert told == ["Finishing the live transcript (01:15 done)…"]
    monkeypatch.setattr(live, "HEARTBEAT_TIMEOUT", 0)
    with pytest.raises(live.LiveError, match="process is gone"):
        live.wait_finished(tmp_path)


def test_new_process_resumes_after_offset(cfg, session, recording):
    calls = []
    first = live.Live(recording, cfg, engine="voxtral", runner=fake_runner(calls), session=session)
    first.transcribe_piece(*first.next_piece())
    first.write_state("done")

    second = live.Live(recording, cfg, engine="voxtral", runner=fake_runner(calls), session=session)
    assert second.offset == first.offset
    second.transcribe_piece(*second.next_piece())
    lines = live.live_file(recording).read_text(encoding="utf-8").splitlines()
    assert [line.split("]")[0] for line in lines] == ["[00:01", "[00:15"]
    assert lines[1].endswith("Alexis: piece 2")  # levels of the first piece were reloaded


def test_start_live_spawns_once(session, recording):
    spawned = []
    folder, started = control.start_live(session, "whisperx", None, "fr",
                                         spawn=lambda *a, **kw: spawned.append(a))
    assert started and folder == recording
    assert spawned == [("mento.live", recording, "--engine", "whisperx", "--language", "fr")]
    _, started = control.start_live(session, "voxtral", spawn=lambda *a, **kw: spawned.append(a))
    assert not started and len(spawned) == 1


def test_start_live_needs_a_recording(session):
    with pytest.raises(control.ControlError, match="no recording"):
        control.start_live(session, "voxtral", spawn=lambda *a, **kw: None)


def test_check_ready_needs_the_mistral_key(cfg):
    cfg.values["MISTRAL_API_KEY"] = ""
    with pytest.raises(live.LiveError, match="MISTRAL_API_KEY"):
        live.check_ready(cfg, "voxtral")


def test_engine_follows_the_config(cfg):
    cfg.values.update(TRANSCRIBE_ENGINE="whisperx", LIVE_MODEL="large-v3", LOCAL_MODEL="small")
    assert live.engine_and_model(cfg) == ("whisperx", "large-v3")  # LIVE_MODEL
    assert live.engine_and_model(cfg, "voxtral") == ("voxtral", "voxtral-mini-2602")
    with pytest.raises(live.transcribe.TranscribeError, match="not accepted"):
        live.engine_and_model(cfg, "voxtral", "voxtral-mini-latest")
    assert live.engine_and_model(cfg, "whisperx", "medium") == ("whisperx", "medium")
    assert live.engine_and_model(cfg, "local") == ("local", "small")  # LOCAL_MODEL
    with pytest.raises(live.transcribe.TranscribeError, match="unknown engine"):
        live.engine_and_model(cfg, "nope")


def test_check_ready_needs_the_local_library(cfg, monkeypatch):
    monkeypatch.setattr(live.transcribe.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(live.transcribe.TranscribeError, match="not installed"):
        live.check_ready(cfg, "local")


class FakeWhisper:
    loads = 0

    def __init__(self, model):
        FakeWhisper.loads += 1
        self.prompts = []

    def segments(self, audio, *, language=None, vocab="", previous=""):
        self.prompts.append((vocab, previous))
        yield {"start": 0.0, "end": 1.0, "text": f" {len(audio)} samples"}


def test_local_runner_loads_the_model_once(cfg, tmp_path, monkeypatch):
    FakeWhisper.loads = 0
    monkeypatch.setattr(live.transcribe, "load_local", FakeWhisper)
    wav = tmp_path / "piece.wav"
    ffmpeg("-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "1", "-c:a", "pcm_s16le", str(wav))
    runner = live.InProcessWhisper("small")
    runner.start()
    assert runner(wav, cfg, language="fr", vocab="DSN")[0]["text"] == " 16000 samples"
    runner(wav, cfg, language="fr", vocab="DSN", previous="la suite")
    assert FakeWhisper.loads == 1
    assert runner.whisper.prompts == [("DSN", ""), ("DSN", "la suite")]


def test_local_pieces_are_long(cfg, session, recording):
    lv = live.Live(recording, cfg, engine="local", runner=fake_runner([]), session=session)
    _paths, end = lv.next_piece()
    assert 10 * SAMPLE_RATE <= end <= 15 * SAMPLE_RATE  # cut in the silence at 14-15 s


FAKE_WORKER = """
import json, sys
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    if req["wav"] == "boom":
        print(json.dumps({"error": "bad wav"}), flush=True)
    elif req["wav"] == "die":
        sys.exit(1)
    else:
        text = req["vocab"] + "|" + req["previous"]
        print(json.dumps({"segments": [{"start": 0, "end": 1, "text": text}]}), flush=True)
"""


def test_local_whisper_keeps_one_worker(cfg, tmp_path, monkeypatch):
    script = tmp_path / "worker.py"
    script.write_text(FAKE_WORKER, encoding="utf-8")
    monkeypatch.setattr(live.transcribe, "whisperx_python", lambda: sys.executable)
    runner = live.LocalWhisper(cfg, "small")
    runner.cmd = [sys.executable, str(script)]
    try:
        assert runner("a.wav", cfg, language="fr", vocab="DSN")[0]["text"] == "DSN|"
        proc = runner.proc
        assert runner("b.wav", cfg, language="fr", vocab="Acme", previous="la suite")[0]["text"] == "Acme|la suite"
        assert runner.proc is proc  # model loaded once
        with pytest.raises(live.LiveError, match="bad wav"):
            runner("boom", cfg, language="", vocab="")
        with pytest.raises(live.LiveError, match="died"):
            runner("die", cfg, language="", vocab="")
        assert runner.proc is None
        assert runner("c.wav", cfg, language="", vocab="x")[0]["text"] == "x|"  # restarted
    finally:
        runner.close()


def test_whisperx_pieces_are_short_and_follow_on(cfg, session, recording):
    calls = []
    lv = live.Live(recording, cfg, engine="whisperx", runner=fake_runner(calls), session=session)
    paths, end = lv.next_piece()
    assert 3 * SAMPLE_RATE <= end <= 6 * SAMPLE_RATE
    lv.transcribe_piece(paths, end)
    lv.transcribe_piece(*lv.next_piece())
    assert calls[0]["previous"] == "" and calls[1]["previous"] == "piece 1"


def test_a_loop_is_cut_and_kept_out_of_the_next_prompt(cfg, session, recording):
    calls = []
    texts = [" On avance.", " Et on l'aide, et on l'aide, et on l'aide, et on l'aide.", " Bon.", " Voilà."]

    def looping(wav, cfg_, **kw):
        calls.append(kw)
        return [{"start": 0, "end": 1, "text": texts[len(calls) - 1]}]

    lv = live.Live(recording, cfg, engine="whisperx", runner=looping, session=session)
    for _ in texts:
        lv.transcribe_piece(*lv.next_piece())
    lines = live.live_file(recording).read_text(encoding="utf-8").splitlines()
    assert lines[1].endswith(": Et on l'aide.")
    assert [c["previous"] for c in calls] == ["", "On avance.", "On avance.", "On avance. Bon."]


def test_the_loop_wakes_up_when_the_next_piece_is_complete(cfg, session, recording):
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner([]), session=session)
    pending = lv.available(lv.track_paths()) / live.SAMPLE_RATE
    for missing, slept in ((5, live.POLL_S), (0.4, 0.4), (0, live.POLL_MIN_S)):
        lv.max_s = pending + missing
        assert lv.wait_s() == pytest.approx(slept, abs=0.001)
    for track in lv.track_paths():
        track.unlink()
    assert lv.wait_s() == live.POLL_S


def test_context_is_read_again_before_each_piece(cfg, session, recording):
    calls = []
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner(calls), session=session)
    lv.transcribe_piece(*lv.next_piece())
    live.context.inject(recording, "Acme, Marie Dupont")
    lv.transcribe_piece(*lv.next_piece())
    assert calls[0]["vocab"] == "Claude, Oto"
    assert calls[1]["vocab"] == "Claude, Oto, Acme, Marie Dupont"


class FakePusher:
    def __init__(self, fail=0, participants=None):
        self.sent, self.fail, self.context = [], fail, ""
        self.page_participants, self.participants = participants, None

    def send(self, lines, first_seq, status="running"):
        if self.fail:
            self.fail -= 1
            raise RuntimeError("HTTP 502")
        self.sent.append((first_seq, list(lines), status))
        self.context = self.page
        self.participants = self.page_participants
        return first_seq + len(lines)

    page = "Acme"

    def set_context(self, text):
        self.page = self.context = text

    def set_participants(self, names):
        self.page_participants = self.participants = list(names)

    transcripts, fail_transcript = 0, False

    def push_transcript(self):
        if self.fail_transcript:
            raise PushError("transcript failed (HTTP 502)")
        self.transcripts += 1
        return "rec_1"


def test_lines_are_pushed_once_and_bring_back_the_page_context(cfg, session, recording):
    calls, pusher = [], FakePusher(fail=1)
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner(calls), session=session,
                   pusher=pusher)
    lv.transcribe_piece(*lv.next_piece())
    lv.sender.push(force=True)  # fails: kept for the next send
    assert lv.sender.error and lv.sender.pushed == 0
    lv.sender.push(force=True)
    lv.transcribe_piece(*lv.next_piece())
    lv.sender.push("done", force=True)
    assert pusher.sent == [(0, ["[00:01] Interlocuteurs: piece 1"], "running"),
                           (1, ["[00:15] Alexis: piece 2"], "done")]
    assert lv.sender.error is None and lv.sender.pushed == 2
    assert calls[1]["vocab"] == "Claude, Oto, Acme"  # context set on the page
    assert live.context.injected(recording) == "Acme"


def test_a_silent_server_does_not_stall_the_transcript(cfg, session, recording):
    """mento.cc that does not answer (hotel Wi-Fi): each call lasts until its timeout."""
    cfg.values["LIVE_PUSH"] = "1"
    answers, sent = threading.Event(), []

    class Silent(FakePusher):
        def send(self, lines, first_seq, status="running"):
            answers.wait(20)
            sent.append((list(lines), status))
            return super().send(lines, first_seq, status)

    calls = []
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner(calls), session=session,
                   pusher=Silent())
    thread = threading.Thread(target=lv.run)
    thread.start()
    deadline = time.time() + 10
    while len(calls) < 2 and time.time() < deadline:
        time.sleep(0.05)
    pieces, waiting = len(calls), not sent
    finalize(recording)
    session.clear()
    answers.set()  # the server is back: everything it lacks is sent
    thread.join(20)
    assert pieces >= 2 and waiting
    lines = live.live_file(recording).read_text(encoding="utf-8").splitlines()
    assert [line for batch, _ in sent for line in batch] == lines and sent[-1][1] == "done"
    assert live.read_state(recording)["sent"] == "rec_1"


def test_the_transcript_is_written_before_a_silent_server_answers(cfg, session, recording, monkeypatch):
    monkeypatch.setattr(live, "LAST_SEND_S", 0.1)
    answers = threading.Event()

    class Silent(FakePusher):
        def send(self, *args, **kwargs):
            answers.wait(20)
            raise RuntimeError("timed out")

    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner([]), session=session, pusher=Silent())
    finalize(recording)
    session.clear()
    thread = threading.Thread(target=lv.run)
    thread.start()
    deadline = time.time() + 10
    while not (recording / "transcript.txt").exists() and time.time() < deadline:
        time.sleep(0.05)
    written, state = (recording / "transcript.txt").exists(), live.read_state(recording)
    answers.set()
    thread.join(20)
    assert written and state["status"] == "finishing"
    assert live.read_state(recording)["status"] == "done"


def test_a_line_being_written_is_not_sent(recording):
    sender = live.Sender(recording, FakePusher())
    live.live_file(recording).write_text("[00:01] Alexis: Bonjour\n[00:05] Alexis: Je vou", encoding="utf-8")
    sender.push()
    assert sender.pusher.sent == [(0, ["[00:01] Alexis: Bonjour"], "running")] and sender.pushed == 1


def test_context_injected_before_the_first_send_goes_to_the_page(cfg, session, recording):
    pusher = FakePusher()
    pusher.page = ""
    live.context.inject(recording, "DSN")
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner([]), session=session,
                   pusher=pusher)
    lv.sender.push(force=True)
    assert pusher.page == "DSN" and live.context.injected(recording) == "DSN"


def test_single_participant_names_the_remote_side_live(cfg, session, recording):
    live.context.declare(recording, ["Camille Roux"])
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner([]), session=session)
    lv.transcribe_piece(*lv.next_piece())
    lines = live.live_file(recording).read_text(encoding="utf-8").splitlines()
    assert lines == ["[00:01] Camille Roux: piece 1"]
    live.context.inject(recording, "Participants : Jean Martin")  # a second one: common label
    lv.read_context()
    assert lv.participants == ["Camille Roux", "Jean Martin"] and lv.remote == "Interlocuteurs"


def test_participants_follow_the_page(cfg, session, recording):
    live.context.declare(recording, ["Camille Roux"])
    pusher = FakePusher(participants=[])
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner([]), session=session,
                   pusher=pusher)
    lv.sender.push(force=True)  # declared here, the page is empty: sent to the page
    assert pusher.page_participants == ["Camille Roux"]
    pusher.page_participants = ["Jean Martin"]  # changed on the page
    lv.sender.push(force=True)
    assert live.context.declared(recording) == ["Jean Martin"]


def test_participants_are_left_alone_by_an_older_server(cfg, session, recording):
    live.context.declare(recording, ["Camille Roux"])
    pusher = FakePusher(participants=None)
    lv = live.Live(recording, cfg, engine="voxtral", runner=fake_runner([]), session=session,
                   pusher=pusher)
    lv.sender.push(force=True)
    assert lv.sender.error is None and pusher.page_participants is None
    assert live.context.declared(recording) == ["Camille Roux"]

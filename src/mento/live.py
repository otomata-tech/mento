"""Live transcription: live.txt grows in the recording folder while it records.

A process detached from the recorder follows mic.pcm and system.pcm as they
grow, cuts them at a quiet instant and transcribes each piece, with the engine
of TRANSCRIBE_ENGINE unless told otherwise (transcribe.resolve_engine):
- local: Whisper in this very process (local_whisper.py, LOCAL_MODEL), loaded once
  for the meeting; a piece every ~10-20 s, as each one costs a 30 s window of the
  model on a CPU; the end of the text already transcribed given as prompt;
- whisperx: a faster-whisper model (LIVE_MODEL, large-v3-turbo) loaded once for
  the whole meeting, in a worker run under the WhisperX tool's Python
  (whisper_worker.py) — the whisperx command itself reloads its models on every
  call, far too slow; a piece every ~3-6 s, the end of the text already
  transcribed given as prompt so that short pieces follow on;
- voxtral: the Mistral API, for a machine without WhisperX; a piece every ~10-20 s.
Lines carry the recording's clock, pauses excluded, like the final transcript.

Loops: Whisper sometimes repeats a phrase over and over, and the prompt made of the
last words heard would carry the loop into the next piece. Each piece goes through
transcript.clean, which cuts the loop to one occurrence; a piece that looped is left
out of the prompt of the next ones.

Context (see context.py): the MENTO.md frozen into the recording folder at start,
then what is injected during the meeting (`mento context`, or the field of the
recording's page on mento.cc, which lands in the same context.txt), and the
participants (declared in meta.json, or a `Participants :` line). It is read
again before each piece.

With LIVE_PUSH=1, each line is also sent to mento.cc (push.LivePush), where the
recording's page shows it; a failed send is retried, it never stalls the transcript.
The page's context and participants fields come back with each send.

Speakers: the mic track tells the local speaker apart from the others, using
the levels of the whole recording so far (see transcript.classify). Remote
speakers are not told apart live — diarization labels change from one piece
to the next — so they carry the name of the only remote participant, or a
common label (transcript.REMOTE) when there are several or none; UNKNOWN while
no remote side played.

The live transcript is the recording's transcript: when the recording stops, the
process waits for audio.mp3 (the recorder deletes the tracks once it is encoded),
transcribes what it had not done yet from it, then writes live.txt as transcript.txt
(the remote side named after the participants known at the end) with its settings in
meta.json (`transcription.source` = "live"), and with LIVE_PUSH=1 sends it to mento.cc
as `mento push` does. `mento stop` waits for that (wait_finished). `mento transcribe`
(`mento refine`) makes the full transcription, diarized, which replaces it.

The process keeps its progress in live.json (heartbeat, offset, last error),
so `mento live` can tell it is alive and a new one resumes where it stopped;
status running, then finishing after the stop, then done or failed.
Usage: python -m mento.live <folder> [--engine E] [--model M] [--language L]
"""

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import wave
from pathlib import Path

import httpx

from . import config, context, local_whisper, media, transcribe
from .library import set_meta
from .media import SAMPLE_RATE
from .session import Session
from .transcript import REMOTE, classify, clean, fmt_stamp, label, remote_label

FRAME = SAMPLE_RATE // 10  # 100 ms, the frame of transcript.classify
# (min, max) length of a piece: it is sent once max seconds are pending, cut at the
# quietest frame between the two marks
PIECES = {"local": (10, 20), "whisperx": (3, 6), "voxtral": (10, 20)}
PROMPT_TAIL = 200  # characters of the text already transcribed, given as prompt (Whisper)
PUSH_EVERY_S = 5  # heartbeat to mento.cc, which also brings back the page's context
SILENT_DB = -60.0  # a piece without any frame above this is not sent
POLL_S = 1.0
RETRY_S = 15
HEARTBEAT_TIMEOUT = 120  # longer than one Voxtral call
REQUEST_TIMEOUT = 60
ACTIVE = ("starting", "recording", "paused")
ENCODE_TIMEOUT = 1800  # waiting for audio.mp3 after the stop (control.STOP_TIMEOUT)
FINISH_TRIES = 3  # attempts at a piece after the stop, before giving up
FINISH_TIMEOUT = 600  # how long `mento stop` waits for the live transcript to finish


class LiveError(Exception):
    pass


def check_ready(cfg, engine):
    """Fails before anything starts when the engine cannot run."""
    if engine == "voxtral":
        if not cfg.get("MISTRAL_API_KEY"):
            raise LiveError("live with Voxtral: MISTRAL_API_KEY not set, run 'mento setup'")
    elif engine == "local":
        transcribe.check_local()
    else:
        transcribe.whisperx_python()


def live_file(folder):
    return Path(folder) / "live.txt"


def read_state(folder):
    try:
        return json.loads((Path(folder) / "live.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def write_state(folder, **state):
    state["heartbeat"] = time.time()
    path = Path(folder) / "live.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, path)


def mark_starting(folder):
    """Claims the folder before the process is up, so a second `mento live` does not spawn another."""
    write_state(folder, **{**(read_state(folder) or {}), "status": "starting"})


def is_running(folder):
    st = read_state(folder)
    return bool(st and st.get("status") in ("starting", "running", "finishing")
                and time.time() - st["heartbeat"] < HEARTBEAT_TIMEOUT)


def wait_finished(folder, timeout=FINISH_TIMEOUT, out=print):
    """After the stop: waits for the live transcript to transcribe what it had left and write
    transcript.txt; its final state. LiveError when it failed, died or is not done in time
    (it then goes on, and writes transcript.txt when done)."""
    deadline = time.time() + timeout
    told = False
    while True:
        st = read_state(folder) or {}
        status = st.get("status")
        if status == "done":
            if not st.get("transcript"):
                raise LiveError("the live transcript ended without writing transcript.txt "
                                "(started by an older mento?): run 'mento transcribe'")
            return st
        if status == "failed":
            raise LiveError(f"live transcript failed: {st.get('error')} (see live.log): "
                            "run 'mento transcribe'")
        done = fmt_stamp(st.get("transcribed_s", 0))
        if time.time() - st.get("heartbeat", 0) >= HEARTBEAT_TIMEOUT:
            raise LiveError(f"the live transcript stopped at {done}, its process is gone "
                            "(see live.log): run 'mento transcribe'")
        if time.time() > deadline:
            raise LiveError(f"the live transcript is not done after {int(timeout // 60)} min ({done} "
                            "transcribed): it goes on and writes transcript.txt when done "
                            "('mento live -f' follows it), or run 'mento transcribe'")
        if not told:
            out(f"Finishing the live transcript ({done} done)…")
            told = True
        time.sleep(POLL_S)


def frame_levels(samples):
    """dB of each full 100 ms frame of int16 samples."""
    import numpy as np

    frames = samples[: len(samples) // FRAME * FRAME].astype(np.float64).reshape(-1, FRAME) / 32768
    power = (frames ** 2).mean(axis=1)
    return [float(10 * np.log10(p)) if p else -120.0 for p in power]


def cut_point(levels, min_s, max_s):
    """Frames to send: up to the quietest frame between min_s and max_s."""
    import numpy as np

    lo, hi = min_s * 10, min(len(levels), max_s * 10)
    return lo + int(np.argmin(levels[lo:hi])) + 1


def decode_tail(audio, start, channels):
    """Tracks of audio.mp3 from sample `start`, as the recorder wrote them (48 kHz, mic
    first)."""
    import numpy as np

    raw = media.ffmpeg("-ss", f"{start / SAMPLE_RATE:.6f}", "-i", str(audio), "-f", "s16le",
                       "-ac", str(channels), "-ar", str(SAMPLE_RATE), "-", capture=True)
    data = np.frombuffer(raw, "<i2")
    return [data[c::channels] for c in range(channels)]


def write_wav(path, tracks):
    """48 kHz WAV, one channel per track (mic left, system right)."""
    import numpy as np

    data = np.stack(tracks, axis=1) if len(tracks) > 1 else tracks[0]
    with wave.open(str(path), "wb") as w:
        w.setnchannels(len(tracks))
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(data.astype("<i2").tobytes())


def engine_and_model(cfg, engine=None, model=None):
    engine = transcribe.resolve_engine(cfg, engine)
    return engine, model or transcribe.default_model(cfg, engine, live=True)


class InProcessWhisper:
    """The local engine's runner: the model is loaded once, at start (downloaded on first
    use), and kept for the meeting. Loaded and run in the loop's thread: MLX streams
    belong to the thread that made them."""

    def __init__(self, model):
        self.model = model
        self.whisper = None

    def start(self):
        if self.whisper is None:
            self.whisper = transcribe.load_local(self.model)

    def __call__(self, wav, cfg, *, language, vocab, previous="", **_):
        self.start()
        return list(self.whisper.segments(local_whisper.load_wav(wav), language=language,
                                          vocab=vocab, previous=previous))

    def close(self):
        self.whisper = None


class LocalWhisper:
    """A runner backed by whisper_worker.py, whose model stays loaded for the meeting."""

    def __init__(self, cfg, model):
        self.cmd = [transcribe.whisperx_python(), str(Path(__file__).with_name("whisper_worker.py")),
                    model, cfg.get("WHISPER_DEVICE"), cfg.get("WHISPER_COMPUTE_TYPE")]
        self.proc = None
        self.ready = False

    def start(self):
        """Starts loading the model, while the first piece is still being recorded."""
        if self.proc is None:
            # stderr (model loading, warnings) goes to this process's own log, live.log
            self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         text=True, encoding="utf-8")
            self.ready = False

    def ask(self, request=None):
        if request is not None:
            self.proc.stdin.write(json.dumps(request) + "\n")
            self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            self.close()
            raise LiveError("the whisper worker died, see live.log")
        reply = json.loads(line)
        if "error" in reply:
            raise LiveError(f"whisper worker: {reply['error']}")
        return reply

    def __call__(self, wav, cfg, *, language, vocab, previous="", **_):
        self.start()
        if not self.ready:
            self.ask()  # {"ready": true} once the model is loaded
            self.ready = True
        return self.ask({"wav": str(wav), "language": language, "vocab": vocab,
                         "previous": previous})["segments"]

    def close(self):
        if self.proc is not None:
            self.proc.kill()
            self.proc.wait()
            self.proc = None


MODEL_RUNNERS = (InProcessWhisper, LocalWhisper)  # a model loaded at start, closed at the end


class Live:
    def __init__(self, folder, cfg, *, engine=None, model=None, language=None,
                 runner=None, session=None, pusher=None):
        context.check_config(cfg)
        self.folder = Path(folder)
        self.cfg = cfg
        self.engine, self.model = engine_and_model(cfg, engine, model)
        self.min_s, self.max_s = PIECES[self.engine]
        self.language = cfg.get("WHISPER_LANGUAGE") if language is None else language
        self.runner = runner or self.make_runner()
        self.session = session or Session(config.state_dir())
        self.local_speaker = cfg.get("LOCAL_SPEAKER")
        self.read_context()
        self.mic_db, self.sys_db = [], []
        st = read_state(self.folder) or {}
        self.offset = st.get("offset", 0)  # samples already transcribed
        self.error = None
        self.previous = ""  # end of the text already transcribed
        self.pusher = pusher
        if pusher is None and cfg.get("LIVE_PUSH") == "1":
            from .push import LivePush
            self.pusher = LivePush(self.folder, cfg.get("MENTO_API_TOKEN"), cfg.get("MENTO_API_URL"))
        self.pushed = st.get("pushed", 0)  # lines of live.txt mento.cc has
        self.push_error = None
        self.pushed_at = 0.0
        self.page_context = None  # last context seen on the recording's page
        self.page_participants = None  # last participants seen on the recording's page
        self.result = {}  # at the end: the transcript written, its id on mento.cc

    def make_runner(self):
        if self.engine == "voxtral":
            return self.voxtral
        if self.engine == "local":
            return InProcessWhisper(self.model)
        return LocalWhisper(self.cfg, self.model)

    def voxtral(self, wav, cfg, previous="", **kw):
        # A short timeout: a stuck call would stall the live transcript, the piece is retried
        client = httpx.Client(timeout=REQUEST_TIMEOUT)
        with client:
            return transcribe.run_voxtral(wav, cfg, client=client, **kw)

    # ── Tracks ───────────────────────────────────────────────────────────────

    def track_paths(self):
        paths = [self.folder / "mic.pcm", self.folder / "system.pcm"]
        return [p for p in paths if p.exists()]

    def available(self, paths):
        """Samples present on every track (the system track can lag a block)."""
        return min(p.stat().st_size for p in paths) // 2

    def read(self, paths, start, end):
        import numpy as np

        tracks = []
        for p in paths:
            with open(p, "rb") as f:  # closed at once: the recorder deletes them at stop
                f.seek(start * 2)
                tracks.append(np.frombuffer(f.read((end - start) * 2), "<i2"))
        return tracks

    def catch_up_levels(self, paths):
        """Levels of the audio transcribed by a previous process, for speaker attribution."""
        if self.offset and not self.mic_db:
            tracks = self.read(paths, 0, self.offset)
            self.mic_db = frame_levels(tracks[0])
            self.sys_db = frame_levels(tracks[1]) if len(tracks) > 1 else []

    # ── One piece ────────────────────────────────────────────────────────────

    def next_piece(self):
        """(paths, end sample) of the next piece to send, None while too little is pending."""
        paths = self.track_paths()
        if not paths:
            return None
        self.catch_up_levels(paths)
        pending = self.available(paths) - self.offset
        if pending < self.max_s * SAMPLE_RATE:
            return None
        window = self.read(paths, self.offset, self.offset + self.max_s * SAMPLE_RATE)
        return paths, self.offset + self.piece_length(window)

    def piece_length(self, window):
        """Samples of the next piece in a window of max_s seconds: up to its quietest frame."""
        import numpy as np

        levels = np.maximum.reduce([frame_levels(t) for t in window])
        return cut_point(list(levels), self.min_s, self.max_s) * FRAME

    def read_context(self):
        """Vocabulary and remote label of the next piece: frozen MENTO.md, participants, then
        what was injected."""
        self.vocab = context.vocabulary(self.folder)
        self.participants = context.participants(self.folder)
        self.remote = remote_label(self.participants, self.local_speaker)
        return self.vocab

    def transcribe_piece(self, paths, end):
        self.transcribe_tracks(self.read(paths, self.offset, end), end)

    def transcribe_tracks(self, tracks, end):
        """Transcribes the tracks of a piece, from the offset to sample `end`."""
        mic_db = frame_levels(tracks[0])
        sys_db = frame_levels(tracks[1]) if len(tracks) > 1 else []
        lines, looped = [], False
        if max(mic_db + sys_db, default=-120.0) >= SILENT_DB:
            with tempfile.TemporaryDirectory() as tmp:
                piece = Path(tmp) / "piece.wav"
                write_wav(piece, tracks)
                wav = transcribe.prepare_input(piece, len(tracks) > 1, tmp)
                segments, looped = clean(self.runner(
                    wav, self.cfg, model=self.model, language=self.language,
                    vocab=self.read_context(), previous=self.previous, speakers=None,
                    log_path=self.folder / "voxtral-live.log", out=lambda _: None))
            lines = self.lines(segments, mic_db, sys_db)
        # Levels are kept only once the piece is done: a retry must not count them twice
        self.mic_db += mic_db
        self.sys_db += sys_db
        if lines:
            with open(live_file(self.folder), "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            if not looped:  # a loop must not reach the next piece through its prompt
                text = " ".join(line.split(": ", 1)[1] for line in lines)
                self.previous = (self.previous + " " + text).strip()[-PROMPT_TAIL:]
        self.offset = end

    # ── mento.cc ─────────────────────────────────────────────────────────────

    def push(self, status="running", force=False):
        """Sends the lines mento.cc lacks; a failure is kept in live.json and retried."""
        if self.pusher is None:
            return
        path = live_file(self.folder)
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        if not force and len(lines) == self.pushed and time.time() - self.pushed_at < PUSH_EVERY_S:
            return
        try:
            self.pushed = self.pusher.send(lines[self.pushed:], self.pushed, status)
            self.sync_context()
            self.sync_participants()
            self.push_error = None
        except Exception as e:  # noqa: BLE001 — the transcript goes on, the lines are sent again
            self.push_error = f"{type(e).__name__}: {e}"
        self.pushed_at = time.time()

    def sync_context(self):
        """The page's context field and `mento context` are one injected context: a change made
        on the page is written here; at the first send, one injected here goes to the page."""
        page, local = self.pusher.context, context.injected(self.folder)
        if self.page_context is None and not page and local:
            self.pusher.set_context(local)
        elif page != self.page_context and page != local:
            context.inject(self.folder, page)
        self.page_context = self.pusher.context

    def sync_participants(self):
        """The same for the page's participants field and the participants declared here.
        None: the server does not know participants yet."""
        page, local = self.pusher.participants, context.declared(self.folder)
        if page is None:
            return
        if self.page_participants is None and not page and local:
            self.pusher.set_participants(local)
        elif page != self.page_participants and page != local:
            context.declare(self.folder, page)
        self.page_participants = self.pusher.participants

    def lines(self, segments, mic_db, sys_db):
        start_s = self.offset / SAMPLE_RATE
        frames = classify(self.mic_db + mic_db, self.sys_db + sys_db) if sys_db else None
        lines = []
        for seg in segments:
            text = seg.get("text", "").strip()
            if not text:
                continue
            start, end = start_s + seg.get("start", 0), start_s + seg.get("end", 0)
            speaker = label(frames, start, end, self.local_speaker, remote=self.remote)
            lines.append(f"[{fmt_stamp(start)}] {speaker}: {text}")
        return lines

    # ── Loop ─────────────────────────────────────────────────────────────────

    def recording(self):
        st = self.session.read()
        return bool(st and Path(st["folder"]) == self.folder and self.session.status() in ACTIVE)

    def write_state(self, status):
        state = {"status": status, "pid": os.getpid(), "offset": self.offset,
                 "transcribed_s": round(self.offset / SAMPLE_RATE), "engine": self.engine,
                 "model": self.model, "language": self.language or "", "prompt": self.vocab,
                 "participants": self.participants, "pushed": self.pushed}
        state.update(self.result)
        if self.error:
            state["error"] = self.error
        if self.push_error:
            state["push_error"] = self.push_error
        write_state(self.folder, **state)

    def run(self):
        try:
            self.loop()
        finally:
            if isinstance(self.runner, MODEL_RUNNERS):
                self.runner.close()

    def loop(self):
        check_ready(self.cfg, self.engine)
        if isinstance(self.runner, MODEL_RUNNERS):
            self.runner.start()
        retry_at = 0.0
        while self.recording():
            self.write_state("running")
            self.push()
            piece = self.next_piece() if time.time() >= retry_at else None
            if piece is None:
                time.sleep(POLL_S)
                continue
            try:
                self.transcribe_piece(*piece)
                self.error = None
            except Exception as e:  # noqa: BLE001 — kept in live.json, the piece is retried
                self.error = f"{type(e).__name__}: {e}"
                retry_at = time.time() + RETRY_S
                traceback.print_exc()
        self.finish()

    # ── After the stop ───────────────────────────────────────────────────────

    def finish(self):
        """The recording stopped: transcribes the rest from audio.mp3, writes transcript.txt
        and sends it to mento.cc."""
        audio = self.wait_encoded()
        dual = media.probe(audio)["comment"] == config.DUAL_TRACK_TAG
        tail = decode_tail(audio, self.offset, 2 if dual else 1)
        pos, failures = 0, 0
        while pos < len(tail[0]):
            self.write_state("finishing")
            self.push()
            window = [t[pos:pos + self.max_s * SAMPLE_RATE] for t in tail]
            size = len(window[0])
            if pos + size < len(tail[0]):  # more than one piece left: cut at a quiet instant
                size = self.piece_length(window)
            try:
                self.transcribe_tracks([t[:size] for t in window], self.offset + size)
                self.error = None
            except Exception as e:  # noqa: BLE001 — retried a few times, then the live fails
                failures += 1
                if failures >= FINISH_TRIES:
                    raise
                self.error = f"{type(e).__name__}: {e}"
                traceback.print_exc()
                time.sleep(RETRY_S)
                continue
            failures = 0
            pos += size
        self.push("done", force=True)
        self.result = self.write_transcript(dual)
        self.write_state("done")

    def beating(self, call):
        """call() while a thread keeps live.json's heartbeat fresh: sending the mp3 (64 MB for
        40 minutes) can outlast HEARTBEAT_TIMEOUT, and `mento stop` would take the process for
        dead."""
        done = threading.Event()

        def beat():
            while not done.wait(POLL_S):
                self.write_state("finishing")

        thread = threading.Thread(target=beat, daemon=True)
        thread.start()
        try:
            return call()
        finally:
            done.set()
            thread.join()

    def wait_encoded(self):
        """audio.mp3, once the recorder encoded it and deleted the tracks."""
        audio = self.folder / "audio.mp3"
        deadline = time.time() + ENCODE_TIMEOUT
        while (self.folder / "mic.pcm").exists() or not audio.exists():
            if time.time() > deadline:
                raise LiveError(f"the recording was not encoded in {ENCODE_TIMEOUT // 60} min "
                                "(no audio.mp3): run 'mento stop'")
            self.write_state("finishing")
            time.sleep(POLL_S)
        return audio

    def write_transcript(self, dual):
        """live.txt as transcript.txt, unless one was made meanwhile ('mento transcribe');
        then sent to mento.cc with LIVE_PUSH=1. What was done, for live.json."""
        target = self.folder / "transcript.txt"
        if target.exists():
            return {"transcript": "kept"}
        path = live_file(self.folder)
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        if not lines:
            raise LiveError("the live transcript is empty: the audio may be silent")
        self.read_context()
        # The participants known at the end name the remote side of the earlier lines too
        prefix = f"] {REMOTE}: "
        lines = [line.replace(prefix, f"] {self.remote}: ", 1) for line in lines]
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        set_meta(self.folder, {"transcription": {
            "transcribed_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "source": "live", "engine": self.engine, "model": self.model,
            "language": self.language or "", "speakers": "", "prompt": self.vocab,
            "dual_track": dual, "participants": self.participants,
        }})
        result = {"transcript": "written"}
        if self.pusher is not None:
            try:
                result["sent"] = self.beating(self.pusher.push_transcript)
            except Exception as e:  # noqa: BLE001 — reported by `mento stop`; `mento push` retries
                result["send_error"] = f"{e}"
        return result


def main():
    parser = argparse.ArgumentParser(prog="mento.live")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--engine")
    parser.add_argument("--model")
    parser.add_argument("--language")
    args = parser.parse_args()
    live = Live(args.folder, config.Config.load(), engine=args.engine, model=args.model,
                language=args.language)
    try:
        live.run()
    except Exception as e:  # noqa: BLE001 — reported through live.json
        live.error = f"{type(e).__name__}: {e}"
        live.write_state("failed")
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

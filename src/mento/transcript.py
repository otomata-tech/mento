"""Transcript lines from diarized segments, fixing the local speaker.

Dual-track recordings (see DUAL_TRACK_TAG in config.py) carry the mic on the
left channel and the system audio on the right. For those, segments where
the mic is active — beyond what the speakers leak into it — are attributed
to the local speaker, overriding the diarization, which only guesses from the
mixed voice and often mislabels short replies. Remote speakers keep their
labels; without diarization (the local engine, the live transcript), they are
REMOTE, and every line is UNKNOWN when no remote side played.

Participants (context.participants): when the meeting has a single remote
participant, the remote side carries their name — the undiarized lines, or the
diarized ones when diarization found a single remote voice. With several remote
voices for one participant, or several participants, the labels stay: the agent
attributes them from the list kept in meta.json. Transcripts made before kept
OTHERS for REMOTE: it is read as any other speaker label.

Loops (clean): Whisper sometimes repeats a few words over and over, within a segment
or over consecutive segments. A run of at least MIN_REPEATS repetitions covering at
least LOOP_WORDS words is cut to its first occurrence: "oui, oui, oui" stays, a phrase
said ten times does not. The live and the final transcript share this rule.
"""

import array
import math
import re
import sys
import zlib

from .local_whisper import COMPRESSION_RATIO
from .media import ffmpeg

SAMPLE_RATE = 4000  # energy only: the speech band below 2 kHz is enough
FRAME = SAMPLE_RATE // 10  # 100 ms
ACTIVE_DB = 20.0  # a frame is active this far above its channel's noise floor
BLEED_MARGIN_DB = 10.0  # local speech must beat the speaker leak by this much
MIN_REMOTE_ACTIVITY = 0.05  # below this, nothing plays remotely: in-room meeting
REMOTE = "Interlocuteurs"  # remote speakers, not told apart
UNKNOWN = "UNKNOWN"
MIN_REPEATS = 3  # repetitions of the same words in a row that make a loop…
LOOP_WORDS = 8  # …when they cover this many words
MAX_LOOP_UNIT = 20  # words of the longest phrase looked for


def load_channels(audio):
    raw = ffmpeg("-i", str(audio), "-ac", "2", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-",
                 capture=True)
    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples[0::2], samples[1::2]


def frame_db(channel):
    out = []
    for i in range(0, len(channel) - FRAME + 1, FRAME):
        power = sum(s * s for s in channel[i:i + FRAME]) / FRAME
        out.append(10 * math.log10(power / 32768**2) if power else -120.0)
    return out


def activity(dbs):
    floor = sorted(dbs)[len(dbs) // 10]
    return [d >= floor + ACTIVE_DB for d in dbs]


def local_frames(mic, system):
    """Per frame: (local speech, any speech). None when no remote side played."""
    return classify(frame_db(mic), frame_db(system))


def classify(mic_db, sys_db):
    """local_frames from the per-frame levels of both channels (100 ms frames)."""
    if not mic_db:
        return None
    mic_on, sys_on = activity(mic_db), activity(sys_db)
    if sum(sys_on) < MIN_REMOTE_ACTIVITY * len(sys_on):
        return None
    # Typical mic/system gap while the system plays = how much the speakers
    # leak into the mic (very negative with a headset).
    gaps = sorted(m - s for m, s, on in zip(mic_db, sys_db, sys_on) if on)
    bleed = gaps[len(gaps) // 2]
    local = [on and m - s >= bleed + BLEED_MARGIN_DB
             for m, s, on in zip(mic_db, sys_db, mic_on)]
    active = [a or b for a, b in zip(mic_on, sys_on)]
    return local, active


def is_local(frames, start, end):
    local, active = frames
    span = range(int(start * 10), min(int(end * 10) + 1, len(local)))
    n_active = sum(active[i] for i in span)
    return n_active > 0 and sum(local[i] for i in span) >= n_active / 2


def compression_ratio(text):
    """Whisper's measure of repetition: size of the text over its gzip size."""
    data = text.encode("utf-8")
    return len(data) / len(zlib.compress(data)) if data else 0.0


def tokens(text):
    """Words of a text with their punctuation, a detached one ("Papa ?") kept with its word."""
    found = []
    for token in text.split():
        if found and not re.search(r"\w", token):
            found[-1] += " " + token
        else:
            found.append(token)
    return found


def words(text):
    """tokens as compared for loops: case and surrounding punctuation ignored."""
    return [re.sub(r"^\W+|\W+$", "", t.casefold()) for t in tokens(text)]


def loop_at(items, i):
    """(length, repetitions) of the longest loop starting at items[i], None without one."""
    best = None
    for n in range(1, min(MAX_LOOP_UNIT, len(items) - i) + 1):
        unit, reps = items[i:i + n], 1
        while items[i + reps * n:i + (reps + 1) * n] == unit:
            reps += 1
        if reps >= MIN_REPEATS and n * reps >= LOOP_WORDS and (not best or n * reps > best[0] * best[1]):
            best = n, reps
    return best


def drop_repeats(text):
    """The text with each loop cut to its first occurrence, ended like the last one."""
    found, norm = tokens(text), words(text)
    kept, i = [], 0
    while i < len(found):
        loop = loop_at(norm, i)
        if loop:
            n, reps = loop
            kept += found[i:i + n - 1] + [found[i + n * reps - 1]]
            i += n * reps
        else:
            kept.append(found[i])
            i += 1
    return " ".join(kept)


def clean(segments):
    """(segments without loops, whether there was one). A loop within a segment is cut;
    the same text over MIN_REPEATS consecutive segments of a speaker is kept once, over
    their span. A text that compresses like Whisper's loops counts as one too, left
    as it is."""
    looped = False
    out = []
    for seg in segments:
        text = seg.get("text", "")
        cut = drop_repeats(text)
        if cut != " ".join(text.split()):
            seg, looped = {**seg, "text": cut}, True
        looped |= compression_ratio(text) > COMPRESSION_RATIO
        out.append(seg)
    kept, i = [], 0
    while i < len(out):
        key = (out[i].get("speaker"), words(out[i].get("text", "")))
        j = i + 1
        while j < len(out) and (out[j].get("speaker"), words(out[j].get("text", ""))) == key:
            j += 1
        if j - i >= MIN_REPEATS and (j - i) * len(key[1]) >= LOOP_WORDS:
            last = out[j - 1]
            kept.append({**out[i], **({"end": last["end"]} if "end" in last else {})})
            looped = True
        else:
            kept += out[i:j]
        i = j
    return kept, looped


def remote_participants(participants, local_speaker):
    """Participants but the local speaker."""
    local = (local_speaker or "").casefold()
    return [p for p in participants if p.casefold() != local]


def remote_label(participants, local_speaker):
    """Label of the remote side, voices not told apart: the name of the only remote
    participant, else REMOTE."""
    remote = remote_participants(participants, local_speaker)
    return remote[0] if len(remote) == 1 else REMOTE


def label(frames, start, end, local_speaker, speaker=None, remote=REMOTE):
    """Speaker of a segment: the local one when the mic carries it, else its diarized label."""
    if frames and is_local(frames, start, end):
        return local_speaker
    return speaker or (remote if frames else UNKNOWN)


def name_remote(speakers, local_speaker, remote):
    """A single remote voice, for a single remote participant: their name on every remote line."""
    voices = {s for s in speakers if s != local_speaker} - {REMOTE}
    if remote == REMOTE or len(voices) > 1:
        return speakers
    return [s if s == local_speaker else remote for s in speakers]


def fmt_stamp(seconds):
    h, rest = divmod(int(seconds), 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def format_lines(segments, audio, dual_track, local_speaker, participants=()):
    """[(mm:ss) SPEAKER: text] lines; segments are {start, end, speaker, text}."""
    frames = local_frames(*load_channels(audio)) if dual_track else None
    kept = [(seg.get("start", 0), seg.get("end", seg.get("start", 0)), seg.get("speaker"), text)
            for seg in segments if (text := seg.get("text", "").strip())]
    speakers = [label(frames, start, end, local_speaker, speaker) for start, end, speaker, _ in kept]
    if frames:  # the remote side is known only from the two tracks
        speakers = name_remote(speakers, local_speaker, remote_label(participants, local_speaker))
    return [f"[{fmt_stamp(start)}] {speaker}: {text}"
            for (start, _, _, text), speaker in zip(kept, speakers)]

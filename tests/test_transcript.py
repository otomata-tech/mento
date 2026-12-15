import pytest

from mento.media import ffmpeg
from mento.transcript import REMOTE, fmt_stamp, format_lines, remote_label

SEGMENTS = [
    {"start": 0.2, "end": 1.4, "speaker": "SPEAKER_01", "text": " Bonjour."},
    {"start": 2.2, "end": 5.8, "speaker": "SPEAKER_01", "text": " Salut."},
    {"start": 5.9, "end": 5.95, "speaker": "SPEAKER_00", "text": "  "},
]


def make_audio(path, mic, system):
    """6 s stereo tone: mic (left) and system (right) volume expressions over t."""
    ffmpeg("-f", "lavfi", "-i", "sine=f=300:d=6", "-filter_complex",
           f"[0:a]volume='{mic}':eval=frame[l];[0:a]volume='{system}':eval=frame[r];"
           "[l][r]join=inputs=2:channel_layout=stereo[out]", "-map", "[out]", str(path))
    return path


@pytest.mark.parametrize("mic, system, dual, first", [
    ("if(lt(t,1.5),1,0)", "if(lt(t,1.5),0,1)", False, "SPEAKER_01"),  # mixed: diarization kept
    ("if(lt(t,1.5),1,0)", "if(lt(t,1.5),0,1)", True, "Alexis"),       # mic side pinned
    ("if(lt(t,1.5),0.05,0)", "if(lt(t,5.2),1,0)", True, "Alexis"),    # over loud system audio
    ("1", "0", True, "SPEAKER_01"),                                     # nothing plays remotely
])
def test_local_speaker(tmp_path, mic, system, dual, first):
    audio = make_audio(tmp_path / "a.wav", mic, system)
    lines = format_lines(SEGMENTS, audio, dual, "Alexis")
    assert lines == [f"[00:00] {first}: Bonjour.", "[00:02] SPEAKER_01: Salut."]


def test_stamp_past_one_hour():
    assert fmt_stamp(59 * 60 + 59) == "59:59"
    assert fmt_stamp(3600 + 62) == "1:01:02"


def test_remote_label_needs_a_single_remote_participant():
    assert remote_label(["Camille Roux"], "Alexis") == "Camille Roux"
    assert remote_label(["alexis", "Camille Roux"], "Alexis") == "Camille Roux"  # local left out
    assert remote_label(["Camille Roux", "Jean Martin"], "Alexis") == REMOTE
    assert remote_label([], "Alexis") == REMOTE == "Interlocuteurs"


DUAL = ("if(lt(t,1.5),1,0)", "if(lt(t,1.5),0,1)")  # mic until 1.5 s, then the remote side


@pytest.mark.parametrize("segments, participants, remote", [
    ([None, None], ["Camille Roux"], ["Camille Roux", "Camille Roux"]),           # undiarized
    ([None, None], [], [REMOTE, REMOTE]),
    (["SPEAKER_01", None], ["Camille Roux"], ["Camille Roux", "Camille Roux"]),   # one remote voice
    (["SPEAKER_01", "SPEAKER_02"], ["Camille Roux"], ["SPEAKER_01", "SPEAKER_02"]),  # not guessed
    (["SPEAKER_01", "SPEAKER_01"], ["Camille Roux", "Jean Martin"], ["SPEAKER_01", "SPEAKER_01"]),
])
def test_single_remote_participant_names_the_remote_side(tmp_path, segments, participants, remote):
    audio = make_audio(tmp_path / "a.wav", *DUAL)
    segs = [{"start": 0.2, "end": 1.4, "speaker": "SPEAKER_00", "text": "Bonjour."},
            {"start": 2.2, "end": 3.8, "speaker": segments[0], "text": "Salut."},
            {"start": 4.0, "end": 5.8, "speaker": segments[1], "text": "Ça va."}]
    lines = format_lines(segs, audio, True, "Alexis", participants)
    assert lines == ["[00:00] Alexis: Bonjour.", f"[00:02] {remote[0]}: Salut.", f"[00:04] {remote[1]}: Ça va."]


def test_without_two_tracks_the_remote_side_is_not_named(tmp_path):
    audio = make_audio(tmp_path / "a.wav", *DUAL)
    lines = format_lines(SEGMENTS, audio, False, "Alexis", ["Camille Roux"])
    assert lines == ["[00:00] SPEAKER_01: Bonjour.", "[00:02] SPEAKER_01: Salut."]

"""Whisper run in this process, nothing leaves the machine: the `local` engine.

- Apple Silicon: mlx-whisper, on the GPU through MLX;
- elsewhere: faster-whisper (CTranslate2) on the CPU, int8.
Both ship with the package; the model is downloaded from Hugging Face on first use.
No speaker diarization here: transcript.py tells the local speaker from the others
with the two tracks of the recording.

Vocabulary and prompt: faster-whisper takes the vocabulary as `hotwords`, put back
before the prompt of every 30 s window (initial_prompt only reaches the first one), and
the last words heard as `initial_prompt`; mlx-whisper has no hotwords, both go in its
initial_prompt. Neither carries the text of a window into the next one
(condition_on_previous_text, the main driver of Whisper's loops); a window whose text
compresses too well (a loop) or that the model is unsure of is decoded again at a
higher temperature (GUARDS); faster-whisper also blocks a long run of tokens from
coming twice (NO_REPEAT_NGRAM), mlx-whisper has no such option. The loops left are cut
by transcript.clean.

Standard library only at import (numpy where it is used), no mento import: whisper_worker.py loads
this module too, under the Python of the WhisperX tool.
"""

import platform
import sys
import wave

SAMPLE_RATE = 16000
COMPRESSION_RATIO = 2.4  # gzip ratio above which Whisper takes a text for a loop
# Whisper's guards against hallucinations, the same in both libraries (their names differ
# for the log probability)
GUARDS = {"compression_ratio_threshold": COMPRESSION_RATIO, "no_speech_threshold": 0.6,
          "condition_on_previous_text": False}
LOGPROB_THRESHOLD = -1.0
# faster-whisper only: no sequence of this many tokens twice in a window, which stops a loop
# at its second turn (measured on a real call; repetition_penalty, which penalises every
# repeated token, cost words and names)
NO_REPEAT_NGRAM = 10
# mlx-community repos of the usual Whisper names; a name with a "/" is taken as a repo id
MLX_REPOS = {
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
    "turbo": "mlx-community/whisper-large-v3-turbo",
    "large-v3": "mlx-community/whisper-large-v3-mlx",
    "large-v2": "mlx-community/whisper-large-v2-mlx",
    "medium": "mlx-community/whisper-medium-mlx",
    "small": "mlx-community/whisper-small-mlx",
    "base": "mlx-community/whisper-base-mlx",
    "tiny": "mlx-community/whisper-tiny-mlx",
}


def uses_mlx():
    return sys.platform == "darwin" and platform.machine() == "arm64"


def library():
    """The import name of the library this machine runs Whisper with."""
    return "mlx_whisper" if uses_mlx() else "faster_whisper"


def load_wav(path):
    """Float samples of a 16 kHz mono 16-bit WAV (transcribe.prepare_input)."""
    import numpy as np

    with wave.open(str(path), "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (SAMPLE_RATE, 1, 2):
            raise ValueError(f"{path}: expected 16 kHz mono 16-bit")
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


def segment(start, end, text):
    return {"start": float(start), "end": float(end), "text": text}


def prompt(vocab, previous):
    """Vocabulary and last words in one prompt, for a Whisper without hotwords. Whisper
    drops the start of an over-long prompt: the vocabulary first, then the last words
    heard, which the audio follows on from."""
    return f"{vocab}.\n{previous}" if vocab and previous else vocab or previous


class FasterWhisper:
    def __init__(self, model, device="cpu", compute_type="int8"):
        from faster_whisper import WhisperModel

        self.model = WhisperModel(model, device=device, compute_type=compute_type)

    def segments(self, audio, *, language=None, vocab="", previous=""):
        """Yields {start, end, text} as they are decoded."""
        # hotwords come first in the prompt of each window, then the last words: the period
        # ends the list of terms, as in prompt()
        found, _ = self.model.transcribe(audio, language=language or None,
                                         hotwords=f"{vocab}." if vocab else None,
                                         initial_prompt=previous or None,
                                         log_prob_threshold=LOGPROB_THRESHOLD, **GUARDS,
                                         no_repeat_ngram_size=NO_REPEAT_NGRAM,
                                         vad_filter=True)  # no hallucinated text on silence
        for s in found:
            yield segment(s.start, s.end, s.text)


class MlxWhisper:
    def __init__(self, model):
        if "/" in model:
            self.repo = model
        elif model in MLX_REPOS:
            self.repo = MLX_REPOS[model]
        else:
            raise ValueError(f"unknown model for mlx-whisper: {model} "
                             f"({', '.join(MLX_REPOS)}, or a Hugging Face repo id)")
        import mlx_whisper
        import numpy as np

        self.mlx_whisper = mlx_whisper
        self.segments(np.zeros(SAMPLE_RATE, np.float32))  # loads the model (kept by mlx_whisper)

    def segments(self, audio, *, language=None, vocab="", previous=""):
        result = self.mlx_whisper.transcribe(audio, path_or_hf_repo=self.repo,
                                             language=language or None,
                                             initial_prompt=prompt(vocab, previous) or None,
                                             logprob_threshold=LOGPROB_THRESHOLD, **GUARDS)
        for s in result["segments"]:
            yield segment(s["start"], s["end"], s["text"])


def load(model):
    """The model, loaded (downloaded first if needed), with the library of this machine."""
    return MlxWhisper(model) if uses_mlx() else FasterWhisper(model)

"""Whisper run in this process, nothing leaves the machine: the `local` engine.

- Apple Silicon: mlx-whisper, on the GPU through MLX;
- elsewhere: faster-whisper (CTranslate2) on the CPU, int8.
Both ship with the package; the model is downloaded from Hugging Face on first use.
No speaker diarization here: transcript.py tells the local speaker from the others
with the two tracks of the recording.

Standard library and numpy only at import, no mento import: whisper_worker.py loads
this module too, under the Python of the WhisperX tool.
"""

import platform
import sys
import wave

import numpy as np

SAMPLE_RATE = 16000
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
    with wave.open(str(path), "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (SAMPLE_RATE, 1, 2):
            raise ValueError(f"{path}: expected 16 kHz mono 16-bit")
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


def segment(start, end, text):
    return {"start": float(start), "end": float(end), "text": text}


class FasterWhisper:
    def __init__(self, model, device="cpu", compute_type="int8"):
        from faster_whisper import WhisperModel

        self.model = WhisperModel(model, device=device, compute_type=compute_type)

    def segments(self, audio, *, language=None, prompt=None):
        """Yields {start, end, text} as they are decoded."""
        found, _ = self.model.transcribe(audio, language=language or None,
                                         initial_prompt=prompt or None,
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

        self.mlx_whisper = mlx_whisper
        self.segments(np.zeros(SAMPLE_RATE, np.float32))  # loads the model (kept by mlx_whisper)

    def segments(self, audio, *, language=None, prompt=None):
        result = self.mlx_whisper.transcribe(audio, path_or_hf_repo=self.repo,
                                             language=language or None,
                                             initial_prompt=prompt or None)
        for s in result["segments"]:
            yield segment(s["start"], s["end"], s["text"])


def load(model):
    """The model, loaded (downloaded first if needed), with the library of this machine."""
    return MlxWhisper(model) if uses_mlx() else FasterWhisper(model)

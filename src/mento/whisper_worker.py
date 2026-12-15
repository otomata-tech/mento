"""Keeps a faster-whisper model loaded and transcribes the WAV files it is sent.

Run under the Python of the WhisperX tool, for the GPU: its PyTorch brings the
CUDA libraries that mento's own environment lacks. Standard library only besides
numpy and local_whisper.py, imported from this directory, which loads no other
mento module and reads the WAV itself (16 kHz mono s16, from
transcribe.prepare_input): the PyAV decoder of faster-whisper breaks on the PyAV
version WhisperX pins. Prints {"ready": true} once the model is loaded, then
answers each request line on stdin with one line on stdout:

  → {"wav": "/path/piece.wav", "language": "fr", "vocab": "Acme, DSN", "previous": "…"}
  ← {"segments": [{"start": 0.0, "end": 2.1, "text": "…"}]}  or  {"error": "…"}

Usage: python whisper_worker.py <model> <device> <compute_type>
"""

import json
import sys

from local_whisper import FasterWhisper, load_wav  # next to this script, on sys.path


def main():
    model_name, device, compute_type = sys.argv[1:4]
    if device == "cuda":
        # PyTorch loads the CUDA libraries of its nvidia-* wheels (cuBLAS, cuDNN), which
        # CTranslate2 would not find on its own; WhisperX gets them the same way
        import torch  # noqa: F401

    model = FasterWhisper(model_name, device=device, compute_type=compute_type)
    print(json.dumps({"ready": True}), flush=True)
    for line in sys.stdin:
        try:
            req = json.loads(line)
            reply = {"segments": list(model.segments(load_wav(req["wav"]), language=req.get("language"),
                                                     vocab=req["vocab"], previous=req["previous"]))}
        except Exception as e:  # noqa: BLE001 — reported to the live process
            reply = {"error": f"{type(e).__name__}: {e}"}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()

"""Transcribe on this computer the meetings recorded in the browser on mento.cc.

A meeting recorded on the page /enregistrer with "Sur mon poste" waits on mento.cc
(capture transcribe_with=poste, status queued) until its author's CLI takes it. The server
assembles its audio into one mp3 first. API (https://mento.cc/api/v1, Bearer MENTO_API_TOKEN):
1. GET /captures?transcribe_with=poste&status=queued  the caller's waiting recordings, with
   participants, context and audio_ready
2. POST /recordings/{id}/capture/claims {poste}      claims one for this computer (15 min,
   CLAIM renewed every RENEW_S while transcribing) and answers a signed URL of its mp3
3. PUT  …/capture/claims/{claim}/transcript {text, transcription}  the recording is done
   POST …/capture/claims/{claim}/failure {error}  the page shows the failure
   DELETE …/capture/claims/{claim}  given back untouched (interrupted, download failed)
A claim nobody renews expires and the recording waits again: a computer switched off never
blocks it.

Each recording becomes a folder of the library named after it (external_ref), like any other:
audio.mp3, meta.json (source "web", mento_id, title, started_at, participants), the context
typed on the page as the injected context (context.txt), then transcript.txt by the
configured engine (transcribe.transcribe). A transcript already there (sent last time? the
answer lost) is sent again, not redone.
"""

import hashlib
import socket
import threading
from pathlib import Path

import httpx

from . import context
from .library import read_meta, set_meta
from .media import MediaError
from .push import DEFAULT_URL, PushError, check
from .transcribe import TranscribeError, transcribe

RENEW_S = 300
# Failures of the transcription itself, told to the page; the others (network, mento.cc)
# give the recording back to the queue
TRANSCRIPTION_ERRORS = (TranscribeError, MediaError, context.ContextError)


class Renewal:
    """Renews a claim every RENEW_S seconds in a thread while the block runs."""

    def __init__(self, client, url, auth, every=RENEW_S):
        self.client, self.url, self.auth, self.every = client, url, auth, every
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)

    def loop(self):
        while not self.stop.wait(self.every):
            try:
                self.client.put(self.url, headers=self.auth)
            except httpx.HTTPError:
                pass  # offline for a while: the next renewal, or the claim expires

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join()
        return False


def poste_name():
    return socket.gethostname()[:100] or "poste"


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Puller:
    """Takes, transcribes and sends back the recordings waiting for this computer."""

    def __init__(self, cfg, client=None, out=print, poste=None, transcriber=None):
        token = cfg.get("MENTO_API_TOKEN")
        if not token:
            raise PushError("MENTO_API_TOKEN not set: create a token on https://app.mento.cc/jetons, "
                            "then 'mento setup'")
        self.cfg, self.out = cfg, out
        self.transcriber = transcriber or transcribe
        self.api = (cfg.get("MENTO_API_URL") or DEFAULT_URL).rstrip("/")
        self.auth = {"Authorization": f"Bearer {token}"}
        self.client = client or httpx.Client(timeout=httpx.Timeout(30, read=600))
        self.poste = poste or poste_name()

    def call(self, method, path, what, **kwargs):
        try:
            return check(self.client.request(method, f"{self.api}{path}", headers=self.auth, **kwargs), what)
        except httpx.HTTPError as e:
            raise PushError(f"mento.cc unreachable: {type(e).__name__}: {e}") from e

    def waiting(self):
        return self.call("GET", "/captures", "waiting recordings",
                         params={"transcribe_with": "poste", "status": "queued"}).json()["items"]

    def run(self):
        """Every waiting recording whose audio is ready: {"done": [(title, folder)…], "failed":
        [(title, error)…], "later": how many wait for their audio or were taken elsewhere}."""
        report = {"done": [], "failed": [], "later": 0}
        for item in self.waiting():
            if not item["audio_ready"]:
                report["later"] += 1
                continue
            try:
                folder = self.take(item)
            except PushError as e:
                report["failed"].append((item["title"], str(e)))
                self.out(f"✗ {item['title']}: {e}")
                continue
            if folder is None:
                report["later"] += 1  # taken meanwhile by another computer
                continue
            report["done"].append((item["title"], folder))
            self.out(f"✓ {item['title']}: transcript sent to mento.cc  ({folder})")
        return report

    def take(self, item):
        """Claims, transcribes and sends one recording: its folder; None if another computer
        has it. Raises PushError, after telling mento.cc, when it cannot be done."""
        rid = item["id"]
        try:
            claim = self.call("POST", f"/recordings/{rid}/capture/claims", "claim", json={"poste": self.poste}).json()
        except PushError as e:
            if e.status == 409:
                return None
            raise
        base = f"/recordings/{rid}/capture/claims/{claim['id']}"
        folder = Path(self.cfg.recordings_dir) / item["external_ref"]
        try:
            with Renewal(self.client, f"{self.api}{base}", self.auth):
                try:
                    self.prepare(folder, item, claim["audio"])
                except (httpx.HTTPError, OSError, PushError) as e:
                    self.call("DELETE", base, "claim release")
                    raise PushError(f"audio not downloaded, the recording waits again: {e}") from e
                try:
                    transcript = self.transcript(folder)
                except TRANSCRIPTION_ERRORS as e:
                    self.call("POST", f"{base}/failure", "failure report", json={"error": str(e)})
                    raise PushError(f"transcription failed (told to mento.cc): {e}") from e
            try:
                self.call("PUT", f"{base}/transcript", "transcript",
                          json={"text": transcript.read_text(encoding="utf-8"),
                                "transcription": read_meta(folder).get("transcription") or {}})
            except PushError as e:
                if e.status == 409:  # taken by another computer, or handed to Mistral, meanwhile
                    raise
                raise PushError(f"{e} — the transcript is kept in {folder}, the next 'mento pull' "
                                "sends it") from e
        except KeyboardInterrupt:
            self.call("DELETE", base, "claim release")
            raise
        return folder

    def prepare(self, folder, item, audio):
        """The recording's folder: audio.mp3 (downloaded unless already there), meta.json, context."""
        folder.mkdir(parents=True, exist_ok=True)
        mp3 = folder / "audio.mp3"
        if not (mp3.exists() and mp3.stat().st_size == audio["size_bytes"] and sha256(mp3) == audio["sha256"]):
            self.download(audio, mp3)
        meta = {"source": "web", "mento_id": item["id"], "title": item["title"]}
        if item.get("started_at"):
            meta["started_at"] = item["started_at"]
        if item.get("duration_s") is not None:
            meta["duration_s"] = round(item["duration_s"])
        set_meta(folder, meta)
        context.declare(folder, item.get("participants") or [])
        if (item.get("context") or "").strip():
            context.inject(folder, item["context"])
        if not (folder / context.NAME).exists():
            context.freeze(folder, Path.cwd())

    def download(self, audio, mp3):
        part = mp3.with_suffix(".mp3.part")
        self.out(f"Downloading audio ({audio['size_bytes'] / 1e6:.0f} MB)…")
        with self.client.stream("GET", audio["url"]) as resp:  # the signed URL carries its own auth
            if not resp.is_success:
                resp.read()
                check(resp, "audio download")
            with open(part, "wb") as f:
                for block in resp.iter_bytes(1 << 20):
                    f.write(block)
        if sha256(part) != audio["sha256"]:
            part.unlink()
            raise PushError("audio download: checksum mismatch")
        part.replace(mp3)

    def transcript(self, folder):
        """transcript.txt: kept when a previous run made it, else made by the configured engine."""
        path = folder / "transcript.txt"
        if path.exists():
            self.out(f"Transcript already made, sent again: {path}")
            return path
        return self.transcriber(self.cfg, folder=folder, out=self.out)


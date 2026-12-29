"""Push a recording to mento.cc, the storage and sharing service.

API: https://mento.cc/api/v1, `Authorization: Bearer mento_pat_…` (MENTO_API_TOKEN),
errors as application/problem+json (RFC 9457).
1. PUT /recordings/by-ref/{ref}         meta.json + title — idempotent, returns {id}
2. PUT /recordings/{id}/transcript      transcript.txt as text/plain; left out when there is none
   (a transcription that failed does not keep the audio on this computer)
3. audio (unless audio=False): POST …/audio/upload {size_bytes, sha256} → a signed S3 URL
   (or already_present), PUT the mp3 there, then POST …/audio/complete.
   The mp3 goes straight to S3: Cloudflare caps request bodies at 100 MB.
Summaries are not pushed here: the agent writes them through the MCP or oto.

The ref is the folder's name the first time the recording was sent, kept in meta.json (mento_ref,
with mento_id): a folder renamed since updates the same recording. One sent before mento kept it
is found again by its id (web recordings, live.json) or its start time (known_ref).
"""

import datetime as dt
import hashlib
import json
import re
from pathlib import Path

import httpx

from . import atomic, outbox
from .config import Config
from .library import duration, read_meta, set_meta, started_at

DEFAULT_URL = "https://mento.cc/api/v1"


class PushError(Exception):
    def __init__(self, message, status=None, code=None):
        super().__init__(message)
        self.status = status  # HTTP status of mento.cc's answer, None when it did not answer
        self.code = code  # the `code` of its problem+json, when it gives one


def title_from(folder_name):
    """'20261118_point_client_onboarding' → 'Point client onboarding'."""
    name = re.sub(r"^(recording_)?\d{8}(_\d{6})?_?", "", folder_name).replace("_", " ").strip()
    return name[:1].upper() + name[1:] if name else folder_name


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check(resp, what):
    if resp.is_success:
        return resp
    detail, code = resp.text[:300], None
    if "json" in resp.headers.get("content-type", ""):
        problem = resp.json()
        detail = problem.get("detail") or problem.get("title") or detail
        code = problem.get("code")
    if resp.status_code == 401:
        detail = "invalid token — run 'mento login'"
    raise PushError(f"{what} failed (HTTP {resp.status_code}): {detail}", resp.status_code, code)


def known_ref(client, api, auth, folder):
    """The ref mento.cc knows this recording by; the folder's name for one never sent."""
    folder, meta = Path(folder), read_meta(folder)
    if meta.get("mento_ref"):
        return meta["mento_ref"]
    same_time = refs_started_at(client, api, auth, meta["started_at"]) if "started_at" in meta else []
    if folder.name in same_time:
        return folder.name
    live = folder / "live.json"
    rid = meta.get("mento_id") or (json.loads(atomic.read(live)).get("sent") if live.exists() else None)
    if rid:
        resp = client.get(f"{api}/recordings/{rid}", headers=auth)
        if resp.status_code != 404:  # 404: deleted there since
            return check(resp, "recording").json()["external_ref"]
    if len(same_time) > 1:
        raise PushError(f"{folder.name}: several recordings of mento.cc started at that time "
                        f"({', '.join(same_time)}), delete the wrong ones there first")
    return same_time[0] if same_time else folder.name


def deleted(client, api, auth, folder, ref):
    """True when this recording was sent, and mento.cc no longer has it under that ref."""
    live, meta = folder / "live.json", read_meta(folder)
    rid = meta.get("mento_id") or (json.loads(atomic.read(live)).get("sent") if live.exists() else None)
    if not rid or client.get(f"{api}/recordings/{rid}", headers=auth).status_code != 404:
        return False
    # Two copies of a renamed folder (before 3.18), one deleted: the other is this recording
    return "started_at" not in meta or ref not in refs_started_at(client, api, auth, meta["started_at"])


def refs_started_at(client, api, auth, started):
    """The refs of the account's own recordings started at that second."""
    start, second = dt.datetime.fromisoformat(started).astimezone(), dt.timedelta(seconds=1)
    found = check(client.get(f"{api}/recordings", headers=auth,
                             params={"from": (start - second).isoformat(), "to": (start + 2 * second).isoformat()}),
                  "recordings").json()["items"]
    if not found:
        return []
    me = check(client.get(f"{api}/me", headers=auth), "account").json()["owner_id"]
    # A teammate's recording of the same meeting is not this one
    return [r["external_ref"] for r in found if r["owner_id"] == me and r["started_at"]
            and abs(dt.datetime.fromisoformat(r["started_at"]) - start) < second]


def put_recording(client, api, auth, folder, ref, body):
    """Creates or updates the recording known as `ref`; its id, kept in meta.json with the ref."""
    rid = check(client.put(f"{api}/recordings/by-ref/{ref}", headers=auth, json=body), "recording").json()["id"]
    set_meta(folder, {"mento_id": rid, "mento_ref": ref})
    return rid


def push(folder, token, base_url=DEFAULT_URL, audio=True, client=None, out=print, by_itself=False):
    """Creates or updates the recording on mento.cc, its audio.mp3 too unless audio is False
    (decision of 22/12/2026: the audio is on mento.cc by default); returns its id. `by_itself`:
    nobody asked for this one (AUTO_PUSH), so a recording deleted there stays deleted: None."""
    folder = Path(folder)
    if not token:
        raise PushError("not connected to mento.cc: run 'mento login'")
    transcript = folder / "transcript.txt"
    if not audio and not transcript.exists():
        raise PushError(f"no transcript: {transcript} — run 'mento transcribe' first")
    mp3 = folder / "audio.mp3"
    if audio and not mp3.exists():
        raise PushError(f"no audio: {mp3} — 'mento push --no-audio' sends the transcript alone")

    meta = read_meta(folder)
    # The title typed on the page (mento pull) or given by a Claude session (mento start --requested)
    body = {"title": meta.get("title") or title_from(folder.name),
            "started_at": meta.get("started_at") or started_at(folder).astimezone().isoformat(timespec="seconds"),
            "duration_s": duration(folder)}
    if meta.get("transcription"):
        body["transcription"] = meta["transcription"]

    client = client or httpx.Client(timeout=httpx.Timeout(30, read=600))
    auth = {"Authorization": f"Bearer {token}"}
    api = base_url.rstrip("/")
    try:
        ref = known_ref(client, api, auth, folder)
        if by_itself and deleted(client, api, auth, folder, ref):
            return None
        rid = put_recording(client, api, auth, folder, ref, body)
        if transcript.exists():
            check(client.put(f"{api}/recordings/{rid}/transcript", content=transcript.read_bytes(),
                             headers={**auth, "Content-Type": "text/plain; charset=utf-8"}), "transcript")
        if audio:
            push_audio(client, api, auth, rid, mp3, out)
    except httpx.HTTPError as e:
        raise PushError(f"mento.cc unreachable: {type(e).__name__}: {e}") from e
    return rid


def push_pending(cfg, out=print):
    """Sends again the finished meetings mento.cc lacks (outbox): (sent, failed), the names of the
    first, (name, error) of the others. Stops at an answer that would be the same for all."""
    sent, failed = [], []
    for folder, _ in outbox.waiting(cfg.recordings_dir):
        if not Config.load().auto_push:  # turned off since the previous one
            break
        try:
            if outbox.deliver(folder, lambda f=folder: push(f, cfg.get("MENTO_API_TOKEN"), out=out,
                                                            base_url=cfg.get("MENTO_API_URL"), by_itself=True)):
                sent.append(folder.name)
        except PushError as e:
            failed.append((folder.name, str(e)))
            if e.status == 401 or isinstance(e.__cause__, httpx.HTTPError):
                break
    return sent, failed


def push_audio(client, api, auth, rid, audio, out):
    size = audio.stat().st_size
    ticket = check(client.post(f"{api}/recordings/{rid}/audio/upload", headers=auth,
                               json={"size_bytes": size, "sha256": sha256(audio)}),
                   "audio upload").json()
    if ticket.get("already_present"):
        out("Audio already stored")
        return
    out(f"Uploading audio ({size / 1e6:.0f} MB)…")
    # In memory: a signed S3 PUT needs a Content-Length, not a chunked body
    check(client.request(ticket.get("method", "PUT"), ticket["upload_url"],
                         headers=ticket.get("headers") or {}, content=audio.read_bytes()),
          "audio transfer")
    check(client.post(f"{api}/recordings/{rid}/audio/complete", headers=auth), "audio completion")


class LivePush:
    """Sends the live transcript of a recording in progress to mento.cc, line by line.

    POST /recordings/{id}/live {lines: [{seq, text}], status} is idempotent by seq, and
    answers the context and the participants set on the recording's page, which the live
    transcription reads back before each piece. `participants` is None while the server
    does not answer them (before mento.cc knew participants). Once the recording stopped,
    push_transcript sends the transcript written from the live one.
    """

    def __init__(self, folder, token, base_url=DEFAULT_URL, client=None):
        if not token:
            raise PushError("LIVE_PUSH=1 but not connected to mento.cc: run 'mento login'")
        self.folder = Path(folder)
        self.token, self.base_url = token, base_url
        self.auth = {"Authorization": f"Bearer {token}"}
        self.api = base_url.rstrip("/")
        self.client = client or httpx.Client(timeout=httpx.Timeout(30, connect=10))
        self.rid = None
        self.context = ""
        self.participants = None

    def open(self):
        """Creates the recording on mento.cc (or finds it again): its id."""
        if self.rid is None:
            body = {"title": read_meta(self.folder).get("title") or title_from(self.folder.name),
                    "started_at": started_at(self.folder).astimezone().isoformat(timespec="seconds")}
            ref = read_meta(self.folder).get("mento_ref") or self.folder.name
            self.rid = put_recording(self.client, self.api, self.auth, self.folder, ref, body)
        return self.rid

    def send(self, lines, first_seq, status="running"):
        """Sends lines numbered from first_seq; the next seq the server waits for."""
        body = {"lines": [{"seq": first_seq + i, "text": text} for i, text in enumerate(lines)],
                "status": status}
        reply = check(self.client.post(f"{self.api}/recordings/{self.open()}/live", headers=self.auth,
                                       json=body), "live").json()
        self.context = reply.get("context") or ""
        self.participants = reply.get("participants")
        return reply["next_seq"]

    def set_context(self, text):
        check(self.client.put(f"{self.api}/recordings/{self.open()}/live/context", content=text.encode(),
                              headers={**self.auth, "Content-Type": "text/plain; charset=utf-8"}),
              "live context")
        self.context = text

    def set_participants(self, names):
        reply = check(self.client.put(f"{self.api}/recordings/{self.open()}/live/participants",
                                      headers=self.auth, json={"participants": list(names)}),
                      "live participants").json()
        self.participants = reply["participants"]

    def push_transcript(self):
        """Sends the recording's transcript.txt and audio.mp3, as `mento push`; its id."""
        return push(self.folder, self.token, self.base_url, client=self.client, out=lambda _: None,
                    by_itself=True)

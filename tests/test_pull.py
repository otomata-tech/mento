import hashlib
import json

import httpx
import pytest

from mento import context, pull
from mento.library import read_meta
from mento.pull import Puller, Renewal
from mento.push import PushError
from mento.transcribe import TranscribeError

AUDIO = b"ID3web-mp3"
RID = "6f1c2b9e-0000-4000-8000-000000000001"
REF = "20261215_143205_web-a1b2c3"
API = "https://mento.cc/api/v1"


def waiting(**over):
    return {"id": RID, "external_ref": REF, "title": "Point chantier Acme",
            "started_at": "2026-12-15T14:32:05+01:00", "duration_s": 1501.6,
            "participants": ["Camille Roux", "Jean Martin"], "context": "Acme, pompe à chaleur",
            "audio_ready": True, "capture": {"status": "queued", "transcribe_with": "poste"}, **over}


class Server:
    """mento.cc as the CLI sees it: one waiting recording, its claim, the signed audio URL."""

    def __init__(self, items=None, claim_status=201, deliver_status=200):
        self.items = [waiting()] if items is None else items
        self.claim_status, self.deliver_status = claim_status, deliver_status
        self.calls = []

    def __call__(self, request):
        path, method = request.url.path, request.method
        body = json.loads(request.read() or b"null")
        self.calls.append((method, path, body))
        if request.url.host == "s3.example":
            assert "authorization" not in request.headers
            return httpx.Response(200, content=AUDIO)
        assert request.headers["authorization"] == "Bearer mento_pat_x"
        if path == "/api/v1/captures":
            assert dict(request.url.params) == {"transcribe_with": "poste", "status": "queued"}
            return httpx.Response(200, json={"items": self.items})
        if path.endswith("/capture/claims"):
            if self.claim_status != 201:
                return httpx.Response(self.claim_status, json={"detail": "le poste « bureau » le transcrit déjà"},
                                      headers={"content-type": "application/problem+json"})
            return httpx.Response(201, json={
                "id": "claim-1", "poste": body["poste"], "expires_at": "2026-12-15T15:00:00+00:00",
                "audio": {"url": "https://s3.example/audio.mp3?sig=get", "size_bytes": len(AUDIO),
                          "sha256": hashlib.sha256(AUDIO).hexdigest(), "expires_at": "2026-12-15T16:00:00+00:00"},
                "recording": self.items[0]})
        if path.endswith("/transcript"):
            return httpx.Response(self.deliver_status, json={"status": "done"})
        return httpx.Response(200, json={"status": "failed" if path.endswith("/failure") else "queued"})

    def paths(self):
        return [(m, p.removeprefix("/api/v1")) for m, p, _ in self.calls]


@pytest.fixture
def setup(cfg):
    cfg.values["MENTO_API_TOKEN"] = "mento_pat_x"
    return cfg


def puller(cfg, server, transcriber):
    return Puller(cfg, client=httpx.Client(transport=httpx.MockTransport(server)), out=lambda _: None,
                  poste="portable", transcriber=transcriber)


def fake_transcribe(seen):
    def run(cfg, folder, out):
        seen.append({"vocab": context.vocabulary(folder), "participants": context.participants(folder),
                     "audio": (folder / "audio.mp3").read_bytes()})
        (folder / "transcript.txt").write_text("[00:01] Camille Roux: Bonjour\n", encoding="utf-8")
        from mento.library import set_meta
        set_meta(folder, {"transcription": {"engine": "local", "source": "audio"}})
        return folder / "transcript.txt"
    return run


def test_pull_claims_transcribes_and_sends_back(setup):
    server, seen = Server(), []
    report = puller(setup, server, fake_transcribe(seen)).run()
    folder = setup.recordings_dir / REF
    assert report == {"done": [("Point chantier Acme", folder)], "failed": [], "later": 0}
    assert server.paths() == [
        ("GET", "/captures"),
        ("POST", f"/recordings/{RID}/capture/claims"),
        ("GET", "/audio.mp3"),
        ("PUT", f"/recordings/{RID}/capture/claims/claim-1/transcript"),
    ]
    assert server.calls[1][2] == {"poste": "portable"}
    assert server.calls[3][2] == {"text": "[00:01] Camille Roux: Bonjour\n",
                                  "transcription": {"engine": "local", "source": "audio"}}
    # A library folder like any other, with the page's participants and context
    meta = read_meta(folder)
    assert meta["source"] == "web" and meta["mento_id"] == RID and meta["title"] == "Point chantier Acme"
    assert meta["started_at"] == "2026-12-15T14:32:05+01:00" and meta["duration_s"] == 1502
    assert meta["participants"] == ["Camille Roux", "Jean Martin"]
    assert seen[0]["audio"] == AUDIO and seen[0]["participants"] == ["Camille Roux", "Jean Martin"]
    assert "Acme" in seen[0]["vocab"] and "pompe à chaleur" in seen[0]["vocab"] and "Oto" in seen[0]["vocab"]
    assert (folder / "context.txt").read_text(encoding="utf-8") == "Acme, pompe à chaleur\n"


def test_failed_transcription_is_told_to_the_page(setup):
    server = Server()

    def broken(cfg, folder, out):
        raise TranscribeError("MISTRAL_API_KEY not set: run 'mento setup'")

    report = puller(setup, server, broken).run()
    assert report["done"] == [] and "transcription failed" in report["failed"][0][1]
    assert server.paths()[-1] == ("POST", f"/recordings/{RID}/capture/claims/claim-1/failure")
    assert server.calls[-1][2] == {"error": "MISTRAL_API_KEY not set: run 'mento setup'"}


def test_a_transcript_already_made_is_sent_again_not_redone(setup):
    folder = setup.recordings_dir / REF
    folder.mkdir(parents=True)
    (folder / "audio.mp3").write_bytes(AUDIO)
    (folder / "transcript.txt").write_text("[00:02] Jean Martin: Déjà fait\n", encoding="utf-8")
    server, seen = Server(), []
    assert puller(setup, server, fake_transcribe(seen)).run()["done"]
    assert seen == [] and ("GET", "/audio.mp3") not in server.paths()  # audio already there
    assert server.calls[-1][2]["text"] == "[00:02] Jean Martin: Déjà fait\n"


def test_send_failure_keeps_the_transcript_for_next_time(setup):
    server = Server(deliver_status=503)
    report = puller(setup, server, fake_transcribe([])).run()
    assert "next 'mento pull' sends it" in report["failed"][0][1]
    assert (setup.recordings_dir / REF / "transcript.txt").exists()


def test_skips_audio_not_ready_and_recordings_taken_elsewhere(setup):
    server = Server(items=[waiting(audio_ready=False)])
    assert puller(setup, server, fake_transcribe([])).run() == {"done": [], "failed": [], "later": 1}
    assert server.paths() == [("GET", "/captures")]
    server = Server(claim_status=409)
    assert puller(setup, server, fake_transcribe([])).run()["later"] == 1


def test_interrupted_gives_the_recording_back(setup):
    server = Server()

    def interrupted(cfg, folder, out):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        puller(setup, server, interrupted).run()
    assert server.paths()[-1] == ("DELETE", f"/recordings/{RID}/capture/claims/claim-1")


def test_needs_a_token(cfg):
    with pytest.raises(PushError, match="MENTO_API_TOKEN"):
        Puller(cfg)


def test_renewal_renews_while_the_block_runs():
    puts = []

    def handler(request):
        puts.append(request.url.path)
        return httpx.Response(200, json={})

    import time
    with Renewal(httpx.Client(transport=httpx.MockTransport(handler)), f"{API}/x/claims/c", {}, every=0.01):
        time.sleep(0.1)
    assert puts and set(puts) == {"/api/v1/x/claims/c"}
    count = len(puts)
    time.sleep(0.05)
    assert len(puts) == count  # stopped with the block


def test_pull_command(cfg, session, monkeypatch, capsys):
    from mento import cli
    monkeypatch.setattr(cli.Config, "load", lambda: cfg)
    monkeypatch.setattr(cli, "Session", lambda d: session)
    monkeypatch.setattr(cli, "state_dir", lambda: session.dir)

    assert cli.main(["pull", "--auto"]) == 0 and capsys.readouterr() == ("", "")  # no token: silent
    assert cli.main(["pull"]) == 1 and "MENTO_API_TOKEN" in capsys.readouterr().err

    cfg.values["MENTO_API_TOKEN"] = "mento_pat_x"
    server, seen = Server(), []
    monkeypatch.setattr(pull, "transcribe", fake_transcribe(seen))
    real = httpx.Client
    monkeypatch.setattr(pull.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(server)))
    assert cli.main(["pull", "--auto"]) == 0
    assert capsys.readouterr().out == "✓ Transcribed here and sent to mento.cc: Point chantier Acme\n"

    server.items = []
    assert cli.main(["pull", "--auto"]) == 0 and capsys.readouterr().out == ""
    assert cli.main(["pull"]) == 0 and "No web recording waiting" in capsys.readouterr().out

    monkeypatch.setattr(session, "status", lambda: "recording")
    assert cli.main(["pull", "--auto"]) == 0
    assert cli.main(["pull"]) == 1 and "recording is in progress" in capsys.readouterr().err

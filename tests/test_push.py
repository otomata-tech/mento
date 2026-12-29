import hashlib
import json

import httpx
import pytest

from mento.push import LivePush, PushError, push, title_from


@pytest.fixture
def folder(tmp_path):
    f = tmp_path / "20261118_point_client_onboarding"
    f.mkdir()
    (f / "transcript.txt").write_text("[00:01] Alexis: Bonjour\n", encoding="utf-8")
    (f / "audio.mp3").write_bytes(b"ID3fake-mp3")
    (f / "meta.json").write_text(json.dumps({
        "started_at": "2026-11-18T14:00:00+01:00", "duration_s": 1500,
        "mento_ref": "20261118_point_client_onboarding",  # already sent once (see test_outbox)
        "transcription": {"model": "large-v3", "speakers": "3"}}))
    return f


def test_title_from_folder_name():
    assert title_from("20261118_point_client_onboarding") == "Point client onboarding"
    assert title_from("recording_20261119_093000") == "recording_20261119_093000"


def test_push_with_audio_follows_the_contract(folder):
    calls = []

    def handler(request):
        calls.append((request.method, str(request.url), request.headers, request.read()))
        path = request.url.path
        if path.endswith("/by-ref/20261118_point_client_onboarding"):
            return httpx.Response(200, json={"id": "rec_1"})
        if path.endswith("/audio/upload"):
            return httpx.Response(200, json={"upload_url": "https://s3.example/put?sig=1", "method": "PUT",
                                             "headers": {"Content-Type": "audio/mpeg"}})
        return httpx.Response(200, json={})

    rid = push(folder, "mento_pat_x", out=lambda _: None,  # the audio by default
               client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert rid == "rec_1"
    methods = [(m, u.split("?")[0]) for m, u, _, _ in calls]
    assert methods == [
        ("PUT", "https://mento.cc/api/v1/recordings/by-ref/20261118_point_client_onboarding"),
        ("PUT", "https://mento.cc/api/v1/recordings/rec_1/transcript"),
        ("POST", "https://mento.cc/api/v1/recordings/rec_1/audio/upload"),
        ("PUT", "https://s3.example/put"),
        ("POST", "https://mento.cc/api/v1/recordings/rec_1/audio/complete"),
    ]
    body = json.loads(calls[0][3])
    assert body["title"] == "Point client onboarding" and body["duration_s"] == 1500
    assert body["transcription"]["speakers"] == "3"
    assert calls[1][2]["content-type"] == "text/plain; charset=utf-8"
    assert json.loads(calls[2][3]) == {"size_bytes": 11, "sha256": hashlib.sha256(b"ID3fake-mp3").hexdigest()}
    assert "authorization" not in calls[3][2]  # the signed URL carries its own auth
    assert calls[3][3] == b"ID3fake-mp3"


def test_push_skips_audio_already_present(folder):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path.endswith("/audio/upload"):
            return httpx.Response(200, json={"already_present": True})
        return httpx.Response(200, json={"id": "rec_1"})

    push(folder, "t", out=lambda _: None,
         client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert not any(p.endswith("/complete") for p in paths)


def test_push_without_audio_sends_the_transcript_alone(folder):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={"id": "rec_1"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    push(folder, "t", audio=False, client=client)
    assert not any("/audio/" in p for p in paths)
    (folder / "audio.mp3").unlink()
    with pytest.raises(PushError, match="--no-audio"):
        push(folder, "t", client=client)  # the audio is expected unless left out


def test_push_without_transcript_sends_the_audio(folder):
    (folder / "transcript.txt").unlink()
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={"id": "rec_1", "already_present": True})

    assert push(folder, "t", client=httpx.Client(transport=httpx.MockTransport(handler))) == "rec_1"
    assert any(p.endswith("/audio/upload") for p in paths)
    assert not any(p.endswith("/transcript") for p in paths)


def test_push_reports_problem_details(folder):
    def handler(request):
        return httpx.Response(422, json={"title": "Invalid", "detail": "started_at is required"},
                              headers={"content-type": "application/problem+json"})

    with pytest.raises(PushError, match="started_at is required"):
        push(folder, "t", client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_push_needs_token_and_transcript(folder):
    with pytest.raises(PushError, match="mento login"):
        push(folder, "")
    (folder / "transcript.txt").unlink()
    with pytest.raises(PushError, match="transcribe"):
        push(folder, "t", audio=False)


def test_live_push_follows_the_contract(folder):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path, request.read()))
        if request.url.path.endswith("/by-ref/20261118_point_client_onboarding"):
            return httpx.Response(200, json={"id": "rec_1"})
        if request.url.path.endswith("/live"):
            body = json.loads(calls[-1][2])
            return httpx.Response(200, json={"next_seq": body["lines"][-1]["seq"] + 1 if body["lines"] else 0,
                                             "context": "Acme", "participants": ["Camille Roux"],
                                             "status": body["status"]})
        if request.url.path.endswith("/participants"):
            return httpx.Response(200, json=json.loads(calls[-1][2]))
        return httpx.Response(200, json={"context": "DSN"})

    lp = LivePush(folder, "mento_pat_x", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert lp.send(["[00:01] Alexis: Bonjour", "[00:04] Camille Roux: Salut"], 0) == 2
    assert lp.context == "Acme" and lp.participants == ["Camille Roux"]
    lp.set_context("DSN")
    lp.set_participants(["Jean Martin"])
    assert lp.participants == ["Jean Martin"]
    assert [(m, p) for m, p, _ in calls] == [
        ("PUT", "/api/v1/recordings/by-ref/20261118_point_client_onboarding"),
        ("POST", "/api/v1/recordings/rec_1/live"),
        ("PUT", "/api/v1/recordings/rec_1/live/context"),
        ("PUT", "/api/v1/recordings/rec_1/live/participants")]
    assert json.loads(calls[3][2]) == {"participants": ["Jean Martin"]}
    assert json.loads(calls[1][2]) == {"lines": [{"seq": 0, "text": "[00:01] Alexis: Bonjour"},
                                                 {"seq": 1, "text": "[00:04] Camille Roux: Salut"}],
                                       "status": "running"}
    assert calls[2][2] == b"DSN"


def test_live_push_needs_a_token(folder):
    with pytest.raises(PushError, match="mento login"):
        LivePush(folder, "")


def test_push_reports_an_unreachable_server(folder):
    def handler(request):
        raise httpx.ConnectError("connection refused")

    with pytest.raises(PushError, match="mento.cc unreachable: ConnectError"):
        push(folder, "t", client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_live_push_sends_the_transcript_and_the_audio(folder):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path, request.read()))
        if request.url.path.endswith("/audio/upload"):
            return httpx.Response(200, json={"already_present": True})
        return httpx.Response(200, json={"id": "rec_1"})

    lp = LivePush(folder, "mento_pat_x", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert lp.push_transcript() == "rec_1"
    assert [(m, p) for m, p, _ in calls] == [
        ("PUT", "/api/v1/recordings/by-ref/20261118_point_client_onboarding"),
        ("PUT", "/api/v1/recordings/rec_1/transcript"),
        ("POST", "/api/v1/recordings/rec_1/audio/upload")]
    assert calls[1][2] == (folder / "transcript.txt").read_bytes()


def test_push_keeps_the_title_of_a_web_recording(folder):
    meta = json.loads((folder / "meta.json").read_text())
    (folder / "meta.json").write_text(json.dumps({**meta, "source": "web", "title": "Point chantier Acme"}))
    bodies = []

    def handler(request):
        bodies.append(request.read())
        return httpx.Response(200, json={"id": "rec_1"})

    push(folder, "t", audio=False, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert json.loads(bodies[0])["title"] == "Point chantier Acme"

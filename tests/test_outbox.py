import datetime as dt
import json

import httpx
import pytest

from mento import cli, outbox, push
from mento.library import do_rename, read_meta, set_meta
from mento.push import LivePush, PushError, known_ref

START = "2026-12-18T11:03:14+01:00"


class Server:
    """mento.cc: recordings by ref, as its API creates and finds them."""

    def __init__(self):
        self.recs, self.down, self.calls = [], False, []
        self.client = httpx.Client(transport=httpx.MockTransport(self.handle))

    def add(self, rid, ref, started_at=START, owner="me"):
        self.recs.append({"id": rid, "external_ref": ref, "started_at": started_at, "owner_id": owner})

    def handle(self, request):
        path = request.url.path.removeprefix("/api/v1")
        self.calls.append((request.method, path))
        if self.down:
            raise httpx.ConnectError("no network")
        if path == "/me":
            return httpx.Response(200, json={"owner_id": "me"})
        if path == "/recordings":
            lo, hi = (dt.datetime.fromisoformat(request.url.params[k]) for k in ("from", "to"))
            return httpx.Response(200, json={"items": [
                r for r in self.recs if lo <= dt.datetime.fromisoformat(r["started_at"]) < hi], "next_cursor": None})
        if path.startswith("/recordings/by-ref/"):
            ref = path.rsplit("/", 1)[1]
            if not any(r["external_ref"] == ref and r["owner_id"] == "me" for r in self.recs):
                self.add(f"rec_{len(self.recs) + 1}", ref, json.loads(request.read())["started_at"])
            return httpx.Response(200, json=next(r for r in self.recs if r["external_ref"] == ref))
        if path.endswith("/audio/upload"):
            return httpx.Response(200, json={"already_present": True})
        if request.method == "GET":
            found = [r for r in self.recs if path == f"/recordings/{r['id']}"]
            return httpx.Response(200, json=found[0]) if found else httpx.Response(404, json={})
        return httpx.Response(200, json={})

    def push(self, folder):
        return push.push(folder, "t", client=self.client, out=lambda _: None)


@pytest.fixture
def server():
    return Server()


def meeting(root, name, **meta):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "transcript.txt").write_text("[00:01] Alexis: Bonjour\n", encoding="utf-8")
    (folder / "audio.mp3").write_bytes(b"ID3")
    (folder / "meta.json").write_text(json.dumps({"started_at": START, "duration_s": 60, **meta}))
    return folder


# ── Identity ─────────────────────────────────────────────────────────────────

def test_a_renamed_folder_updates_the_same_recording(server, tmp_path):
    folder = meeting(tmp_path, "recording_20261218_110314")
    assert server.push(folder) == "rec_1"

    class Args:
        ref, slug = "last", "point_acme"
    do_rename(tmp_path, Args)
    folder = tmp_path / "20261218_point_acme"
    assert server.push(folder) == "rec_1" and len(server.recs) == 1
    meta = read_meta(folder)
    assert (meta["mento_id"], meta["mento_ref"]) == ("rec_1", "recording_20261218_110314")


def test_a_recording_sent_live_keeps_its_ref(server, tmp_path):
    folder = meeting(tmp_path, "recording_20261218_110314")
    LivePush(folder, "t", client=server.client).open()
    renamed = folder.rename(tmp_path / "20261218_point_acme")
    assert server.push(renamed) == "rec_1" and len(server.recs) == 1


def test_one_sent_before_mento_kept_the_ref_is_found_again(server, tmp_path):
    server.add("rec_old", "recording_20261218_110314")
    server.add("rec_mate", "recording_20261218_110314x", owner="teammate")  # the same meeting, recorded by both
    by_time = meeting(tmp_path, "20261218_point_acme")
    assert server.push(by_time) == "rec_old"

    by_id = meeting(tmp_path, "20261218_other", started_at="2026-12-18T15:00:00+01:00")
    server.add("rec_live", "recording_x", "2026-12-18T09:00:00+01:00")
    (by_id / "live.json").write_text(json.dumps({"status": "done", "sent": "rec_live"}))
    assert server.push(by_id) == "rec_live"


def test_the_ref_of_a_new_or_ambiguous_recording(server, tmp_path):
    ref = lambda f: known_ref(server.client, "https://mento.cc/api/v1", {}, f)  # noqa: E731
    assert ref(meeting(tmp_path, "20261218_new")) == "20261218_new"
    gone = meeting(tmp_path, "20261218_gone", mento_id="rec_deleted", started_at="2026-12-01T10:00:00+01:00")
    assert ref(gone) == "20261218_gone"
    server.add("a", "recording_1")
    server.add("b", "recording_2")
    with pytest.raises(PushError, match="recording_1, recording_2"):
        ref(tmp_path / "20261218_new")
    server.add("c", "20261218_new")
    assert ref(tmp_path / "20261218_new") == "20261218_new"  # its own name first


# ── Sent again ───────────────────────────────────────────────────────────────

@pytest.fixture
def online(cfg, session, server, monkeypatch):
    cfg.values.update(AUTO_PUSH="1", MENTO_API_TOKEN="t")
    monkeypatch.setattr(push.httpx, "Client", lambda **kw: server.client)
    monkeypatch.setattr(cli.Config, "load", lambda: cfg)
    monkeypatch.setattr(cli, "Session", lambda d: session)
    monkeypatch.setattr(cli, "state_dir", lambda: session.dir)
    return server


def test_a_failed_send_waits_and_is_sent_again(cfg, online, capsys):
    folder, never = meeting(cfg.recordings_dir, "20261218_a"), meeting(cfg.recordings_dir, "20261217_old")
    online.down = True
    with pytest.raises(PushError):
        outbox.deliver(folder, lambda: online.push(folder))
    assert cli.main(["status"]) == 0
    assert "20261218_a: mento.cc unreachable" in capsys.readouterr().out
    assert cli.main(["push", "--pending"]) == 1
    assert "20261218_a" in capsys.readouterr().err

    online.down = False
    assert cli.main(["push", "--pending"]) == 0
    assert "✓ Sent to mento.cc: 20261218_a" in capsys.readouterr().out
    assert [r["external_ref"] for r in online.recs] == ["20261218_a"]  # an older meeting never goes by itself
    assert outbox.KEY not in read_meta(folder) and outbox.KEY not in read_meta(never)
    assert cli.main(["status", "--json"]) == 0
    assert "to_send" not in json.loads(capsys.readouterr().out)


def test_without_network_one_try_is_enough(cfg, online):
    for name in ("20261218_a", "20261218_b"):
        set_meta(meeting(cfg.recordings_dir, name), {outbox.KEY: {"since": START, "error": "x"}})
    online.down = True
    _, failed = push.push_pending(cfg)
    assert [name for name, _ in failed] == ["20261218_a"]


def test_a_send_in_progress_is_left_alone_until_it_is_dead(cfg):
    folder = meeting(cfg.recordings_dir, "20261218_a")
    set_meta(folder, {outbox.KEY: {"since": outbox.now().isoformat(), "error": None}})
    assert outbox.waiting(cfg.recordings_dir) == []
    set_meta(folder, {outbox.KEY: {"since": START}})  # the computer was switched off meanwhile
    assert outbox.waiting(cfg.recordings_dir) == [(folder, "interrupted")]


def test_auto_push_follows_live_push_until_it_is_set(cfg):
    assert not cfg.auto_push
    cfg.values["LIVE_PUSH"] = "1"
    assert cfg.auto_push
    cfg.values["AUTO_PUSH"] = "0"
    assert not cfg.auto_push


def test_of_two_copies_the_one_with_the_current_name_is_updated(server, tmp_path):
    """Renaming made copies before 3.18: the live one, then one under the new name."""
    folder = meeting(tmp_path, "20261217_point_acme")
    (folder / "live.json").write_text(json.dumps({"status": "done", "sent": "live"}))
    server.add("live", "recording_20261218_110314")
    server.add("renamed", "20261217_point_acme")
    assert server.push(folder) == "renamed"


def test_a_meeting_deleted_on_mento_cc_does_not_come_back_by_itself(cfg, online, capsys):
    folder = meeting(cfg.recordings_dir, "20261218_a")
    online.push(folder)
    online.recs.clear()
    set_meta(folder, {outbox.KEY: {"since": START, "error": "x"}})
    assert cli.main(["push", "--pending"]) == 0
    assert not online.recs and outbox.KEY not in read_meta(folder)
    assert online.push(folder) == "rec_1" and len(online.recs) == 1  # asked for


def test_the_copy_left_is_not_a_deleted_meeting(server, tmp_path):
    folder = meeting(tmp_path, "20261217_point_acme")
    (folder / "live.json").write_text(json.dumps({"status": "done", "sent": "deleted_copy"}))
    server.add("kept", "20261217_point_acme")
    assert push.push(folder, "t", client=server.client, out=lambda _: None, by_itself=True) == "kept"


def test_turned_off_nothing_waiting_is_sent(cfg, online, capsys):
    set_meta(meeting(cfg.recordings_dir, "20261218_a"), {outbox.KEY: {"since": START, "error": "x"}})
    cfg.values["AUTO_PUSH"] = "0"
    assert cli.main(["push", "--pending"]) != 0
    assert "mento auto-push on" in capsys.readouterr().err
    assert push.push_pending(cfg) == ([], []) and not online.recs

import json

import httpx
import pytest

from mento import cli, control, library, remote, tray_core
from mento.account import Account
from mento.config import Config
from mento.push import PushError

REQUEST = {"id": "r1", "title": "Point Acme", "participants": ["Camille Roux"], "context": "DSN"}


class Server:
    def __init__(self, items=(REQUEST,), claim=200):
        self.items, self.claim, self.calls = list(items), claim, []

    def __call__(self, request):
        path = request.url.path.split("/start-requests")[1]
        body = json.loads(request.content) if request.content else dict(request.url.params)
        self.calls.append((request.method, path, body))
        if path.endswith("/claim") and self.claim != 200:
            return httpx.Response(self.claim, json={"title": "Conflict"})
        return httpx.Response(200, json={"items": self.items} if path == "" else REQUEST)


@pytest.fixture
def connect(monkeypatch, cfg):
    cfg = Config({**cfg.values, "MENTO_API_TOKEN": "t", "LIVE": "0"}) if hasattr(cfg, "values") else cfg

    def use(server):
        client = httpx.Client(transport=httpx.MockTransport(server))
        monkeypatch.setattr(remote, "account", lambda _: Account("https://mento.test", "t", client=client))
        monkeypatch.setattr(remote, "poste_name", lambda: "portable")
        return cfg
    return use


def start(cfg, session):
    args = cli.build_parser().parse_args(["start", "--no-live", "--requested", "r1"])
    return args.func(cfg, session, args)


def test_the_oldest_request_is_seen(connect):
    server = Server()
    assert remote.waiting(connect(server)) == "r1"
    assert server.calls == [("GET", "", {"poste": "portable"})]
    assert remote.waiting(connect(Server([]))) is None


def test_a_request_starts_the_recording_and_reports_its_folder(connect, session, tmp_path, monkeypatch, capsys):
    folder = tmp_path / "20261222_camille_roux"
    folder.mkdir()
    names = []
    monkeypatch.setattr(control, "start", lambda s, d, name=None: (names.append(name) or folder, {"system_audio": 1}))
    server = Server()
    assert start(connect(server), session) == 0
    meta = library.read_meta(folder)
    assert names == ["camille_roux"] and meta["title"] == "Point Acme" and meta["participants"] == ["Camille Roux"]
    assert "DSN" in (folder / "context.txt").read_text(encoding="utf-8")
    assert server.calls == [("POST", "/r1/claim", {"poste": "portable"}),
                            ("PUT", "/r1/result", {"external_ref": folder.name})]
    assert folder.name in capsys.readouterr().out.splitlines()[-1]


def test_a_recording_in_progress_is_reported(connect, session, monkeypatch):
    def busy(*args, **kwargs):
        raise control.ControlError("already recording: rec")
    monkeypatch.setattr(control, "start", busy)
    server = Server()
    with pytest.raises(control.ControlError):
        start(connect(server), session)
    assert server.calls[-1] == ("PUT", "/r1/result", {"error": "already recording: rec"})


def test_a_request_taken_elsewhere_starts_nothing(connect, session, monkeypatch, capsys):
    monkeypatch.setattr(control, "start", lambda *a, **k: pytest.fail("started"))
    assert start(connect(Server(claim=409)), session) == 0 and capsys.readouterr().out == ""
    with pytest.raises(PushError):
        start(connect(Server(claim=403)), session)


def test_the_icon_starts_each_request_once():
    model = tray_core.Model(["mento"])
    assert model.requested_due() is None
    model.request = "r1"
    assert model.requested_due() == "r1" and model.requested_due() is None  # still in the next lines
    model.request = "r2"
    assert model.requested_due() == "r2"

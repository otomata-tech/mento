import json

import httpx
import pytest

from mento import account, cli, config
from mento.push import PushError


class Server:
    """mento.cc's device links and poste-config: `answers` are the polls' replies, in turn."""

    def __init__(self, answers=(), settings=None, vocabulary="", tokens=("mento_pat_old",), secrets=None):
        self.secrets, self.keyless = dict(secrets or {}), False
        self.answers, self.tokens = list(answers), set(tokens)
        self.settings, self.vocabulary = dict(settings or {}), vocabulary
        self.posted, self.puts, self.polls = [], [], 0
        self.client = httpx.Client(transport=httpx.MockTransport(self.handle))

    def handle(self, request):
        path = request.url.path.removeprefix("/api/v1")
        if path == "/device-links":
            assert "authorization" not in request.headers
            self.posted.append(json.loads(request.content))
            return httpx.Response(201, json={
                "device_code": "secret", "user_code": "ABCD-EFGH", "interval": 3, "expires_in": 600,
                "verification_uri": "https://mento.cc/poste",
                "verification_uri_complete": "https://mento.cc/poste?code=ABCD-EFGH"})
        if path == "/device-links/token":
            assert json.loads(request.content) == {"device_code": "secret"}
            self.polls += 1
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            if isinstance(answer, int):
                return httpx.Response(answer, text="bad gateway")
            if answer != "granted":
                return problem(400, answer)
            self.tokens.add("mento_pat_new")
            return httpx.Response(200, json={"token": "mento_pat_new", "name": "poste bureau", "scope": "write"})
        if request.headers.get("authorization", "").removeprefix("Bearer ") not in self.tokens:
            return problem(401, "unauthorized")
        if path == "/me":
            return httpx.Response(200, json={"owner_id": "u1", "email": "camille@acme.fr"})
        if path.startswith("/me/poste-secrets"):
            if self.keyless:
                return problem(503, None)
            if request.method == "PUT":
                self.secrets[path.rsplit("/", 1)[1]] = json.loads(request.content)["value"]
                return httpx.Response(200, json={"set": True})
            return httpx.Response(200, json={"secrets": {"HF_TOKEN": None, "MISTRAL_API_KEY": None, **self.secrets}})
        if request.method == "PUT":
            self.puts.append(json.loads(request.content))
            self.settings, self.vocabulary = self.puts[-1]["settings"], self.puts[-1]["vocabulary"]
        return httpx.Response(200, json={"settings": self.settings, "vocabulary": self.vocabulary,
                                         "updated_at": None})


def problem(status, code):
    return httpx.Response(status, json={"title": "Refus", "code": code, "detail": code},
                          headers={"content-type": "application/problem+json"})


@pytest.fixture
def clock(monkeypatch):
    """Time that only passes in sleep()."""
    now = [0.0]
    monkeypatch.setattr(account.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(account.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    return now


@pytest.fixture
def poste(tmp_path, monkeypatch, clock):
    """This computer: its config file, no browser, a terminal that answers from `answers`."""
    path = tmp_path / "config" / "config"
    monkeypatch.setattr(config, "config_file", lambda: path)
    monkeypatch.setattr(cli, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(cli, "has_browser", lambda: False)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    for key in (*config.KEYS, *config.EXTRA_KEYS):
        monkeypatch.delenv(key, raising=False)

    def connect(server, *args, answers=(), asks_auto_push=False):
        replies = iter(answers)
        monkeypatch.setattr(cli, "ask_auto_push", ASK_AUTO_PUSH if asks_auto_push else lambda cfg: None)
        monkeypatch.setattr("builtins.input", lambda _="": next(replies))
        monkeypatch.setattr(account, "Account",
                            lambda url, token: REAL(url, token, client=server.client))
        return cli.main([*args])
    return connect


REAL, ASK_AUTO_PUSH = account.Account, cli.ask_auto_push


# ── Connection ───────────────────────────────────────────────────────────────

def test_login_on_a_new_computer_takes_the_account_settings(poste, global_mento_md, capsys):
    global_mento_md.unlink()
    server = Server(["authorization_pending", "authorization_pending", "granted"],
                    {"LOCAL_SPEAKER": "Camille", "LIVE_PUSH": "1"}, "Acme, DSN")
    assert poste(server, "login", "--poste", "bureau") == 0
    out = capsys.readouterr().out
    assert "https://mento.cc/poste?code=ABCD-EFGH" in out and "poste bureau" in out
    assert server.posted == [{"poste": "bureau"}] and server.polls == 3
    assert config.stored() == {"LOCAL_SPEAKER": "Camille", "LIVE_PUSH": "1", "MENTO_API_TOKEN": "mento_pat_new",
                               "AUTO_PUSH": "ask"}
    assert global_mento_md.read_text(encoding="utf-8") == "Acme, DSN\n"
    assert not server.puts and "mento_pat" not in out


def test_the_wait_survives_a_network_blip_and_a_restart_of_the_server(clock):
    server = Server([httpx.ConnectError("down"), 502, "granted"])
    shown = []
    assert REAL(client=server.client).link("bureau", shown.append)["token"] == "mento_pat_new"
    assert shown[0]["user_code"] == "ABCD-EFGH" and clock[0] == 9


@pytest.mark.parametrize("answer, message, polls", [("access_denied", "refused", 1), ("expired_token", "expired", 1),
                                                    ("authorization_pending", "expired", 200)])
def test_a_connection_not_accepted_stores_nothing(poste, capsys, answer, message, polls):
    server = Server([answer] * 300)
    assert poste(server, "login") == 1
    assert message in capsys.readouterr().err and server.polls == polls
    assert config.stored() == {}


def test_another_refusal_is_told_at_once(clock):
    server = Server([429])
    with pytest.raises(PushError, match="429"):
        REAL(client=server.client).link("bureau", lambda _: None)


def test_a_revoked_token_connects_again(poste):
    config.store("MENTO_API_TOKEN", "mento_pat_revoked")
    server = Server(["granted"])
    assert poste(server, "login") == 0
    assert server.posted and config.stored()["MENTO_API_TOKEN"] == "mento_pat_new"


# ── Settings ─────────────────────────────────────────────────────────────────

def test_a_connected_computer_gives_its_settings_to_an_empty_account(poste, capsys):
    config.write({"MENTO_API_TOKEN": "mento_pat_old", "LOCAL_SPEAKER": "Camille", "HF_TOKEN": "hf_x",
                  "TRANSCRIBE_ENGINE": "whisperx", "RECORDINGS_DIR": "/data/rec"})
    server = Server()
    assert poste(server, "login", answers=[""]) == 0
    assert not server.posted and "camille@acme.fr" in capsys.readouterr().out
    # neither a secret nor what depends on the computer
    assert server.puts == [{"settings": {"LOCAL_SPEAKER": "Camille"}, "vocabulary": "# Vocabulaire\nClaude, Oto"}]
    assert server.secrets == {}  # not without a yes

    config.store("HF_TOKEN", "")
    capsys.readouterr()
    assert poste(server, "login") == 0
    assert "Nothing to change" in capsys.readouterr().out and len(server.puts) == 1


@pytest.mark.parametrize("answers, here, there", [
    (("a", "a"), ("Account", "Acme"), ("Account", "Acme")),
    (("c", "c"), ("Here", "# Vocabulaire\nClaude, Oto"), ("Here", "# Vocabulaire\nClaude, Oto")),
    (("", ""), ("Here", "# Vocabulaire\nClaude, Oto"), ("Account", "Acme")),
])
def test_a_difference_is_asked(poste, global_mento_md, capsys, answers, here, there):
    config.write({"MENTO_API_TOKEN": "mento_pat_old", "LOCAL_SPEAKER": "Here"})
    server = Server(settings={"LOCAL_SPEAKER": "Account", "FUTURE": "x"}, vocabulary="Acme")
    assert poste(server, "login", answers=answers) == 0
    assert "only here: Claude, Oto" in capsys.readouterr().out
    assert (config.stored()["LOCAL_SPEAKER"], global_mento_md.read_text(encoding="utf-8").strip()) == here
    assert (server.settings["LOCAL_SPEAKER"], server.vocabulary) == there
    assert server.settings["FUTURE"] == "x"  # a setting this version does not know is kept


def test_force_takes_the_account_without_a_terminal_nothing_is_overwritten(poste, monkeypatch, capsys):
    config.write({"MENTO_API_TOKEN": "mento_pat_old", "LOCAL_SPEAKER": "Here"})
    server = Server(settings={"LOCAL_SPEAKER": "Account"}, vocabulary="Acme")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)
    assert poste(server, "login") == 0
    assert config.stored()["LOCAL_SPEAKER"] == "Here" and "--force" in capsys.readouterr().out
    assert poste(server, "login", "--force") == 0
    assert config.stored()["LOCAL_SPEAKER"] == "Account" and not server.puts


def test_the_account_only_sets_the_shared_settings(poste):
    """An account could otherwise send this computer's recordings elsewhere (MENTO_API_URL)."""
    config.write({"MENTO_API_TOKEN": "mento_pat_old"})
    server = Server(settings={"MENTO_API_URL": "https://ailleurs.example", "RECORDINGS_DIR": "/tmp/x"})
    assert poste(server, "login") == 0
    assert set(config.stored()) == {"MENTO_API_TOKEN"}


def test_a_setting_of_the_account_cannot_slip_another_key_into_the_config(poste):
    for newline in ("\n", "\r", "\u2028", "\x85"):
        config.write({"MENTO_API_TOKEN": "mento_pat_old"})
        value = f'Camille"{newline}MENTO_API_URL="https://ailleurs.example'
        assert poste(Server(settings={"LOCAL_SPEAKER": value}), "login", "--force") == 0
        assert set(config.stored()) == {"MENTO_API_TOKEN", "LOCAL_SPEAKER"}


def test_setup_keeps_on_the_account_what_was_just_set(poste, capsys):
    config.write({"MENTO_API_TOKEN": "mento_pat_old", "LIVE_PUSH": "1"})
    server = Server(settings={"WHISPER_LANGUAGE": "en"}, vocabulary="Acme")
    typed = {"LOCAL_SPEAKER": "Camille", "HF_TOKEN": "hf_x"}
    answers = [typed.get(k, "") for k in config.KEYS]
    assert poste(server, "setup", answers=[*answers, "n"]) == 0
    assert server.puts == [{"settings": {"WHISPER_LANGUAGE": "en", "LOCAL_SPEAKER": "Camille"}, "vocabulary": "Acme"}]
    assert config.stored()["HF_TOKEN"] == "hf_x" and server.secrets == {}  # answered no
    assert poste(server, "setup", answers=[*answers, "y"]) == 0
    assert server.secrets == {"HF_TOKEN": "hf_x"}

    server.tokens.clear()  # the account does not answer: saved here, and said
    assert poste(server, "setup", answers=["", "Camille R", *[""] * len(config.KEYS)]) == 1
    assert "saved here, not on your mento.cc account" in capsys.readouterr().err
    assert config.stored()["LOCAL_SPEAKER"] == "Camille R"


def test_setup_without_an_account_stays_here(poste):
    server = Server()
    assert poste(server, "setup", answers=["", "Camille", *[""] * len(config.KEYS)]) == 0
    assert not server.puts


def test_no_browser_is_opened_through_ssh(monkeypatch):
    monkeypatch.setattr(cli.sys, "platform", "linux")
    for name in ("SSH_CONNECTION", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    assert not cli.has_browser()  # a server
    monkeypatch.setenv("DISPLAY", ":0")
    assert cli.has_browser()
    monkeypatch.setenv("SSH_CONNECTION", "1.2.3.4 5 6.7.8.9 22")
    assert not cli.has_browser()


# ── Keys of other services ───────────────────────────────────────────────────

HF, HF_OLD = "hf_abcdefghijklmnopqrst", "hf_ABCDEFGHIJKLMNOPQRST"


def test_a_new_computer_takes_the_keys_of_the_account(poste, capsys):
    server = Server(["granted"], secrets={"HF_TOKEN": HF})
    assert poste(server, "login") == 0
    assert config.stored()["HF_TOKEN"] == HF and "MISTRAL_API_KEY" not in config.stored()
    out = capsys.readouterr().out
    assert "Taken from your account: HF_TOKEN" in out and HF not in out


def test_a_key_goes_to_the_account_on_a_yes(poste, monkeypatch, capsys):
    config.write({"MENTO_API_TOKEN": "mento_pat_old", "HF_TOKEN": HF})
    server = Server()
    assert poste(server, "login", "--force") == 0 and server.secrets == {}  # nobody said yes
    assert poste(server, "login", answers=["n"]) == 0 and server.secrets == {}
    out = capsys.readouterr().out
    assert out.count("HF_TOKEN stays on this computer only") == 2 and "--force" not in out
    with monkeypatch.context() as m:
        m.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)
        assert poste(server, "login") == 0 and server.secrets == {}
    assert poste(server, "login", answers=["y"]) == 0 and server.secrets == {"HF_TOKEN": HF}
    assert HF not in capsys.readouterr().out


@pytest.mark.parametrize("args, answers, here, there", [
    ((), ["a"], HF, HF), ((), ["c"], HF_OLD, HF_OLD), ((), [""], HF_OLD, HF), (("--force",), [], HF, HF)])
def test_a_different_key_is_asked(poste, capsys, args, answers, here, there):
    config.write({"MENTO_API_TOKEN": "mento_pat_old", "HF_TOKEN": HF_OLD})
    server = Server(secrets={"HF_TOKEN": HF}, vocabulary="# Vocabulaire\nClaude, Oto")
    assert poste(server, "login", *args, answers=answers) == 0
    assert (config.stored()["HF_TOKEN"], server.secrets["HF_TOKEN"]) == (here, there)
    out = capsys.readouterr().out
    assert HF not in out and HF_OLD not in out


def test_a_server_that_keeps_no_key_does_not_stop_the_login(poste, capsys):
    server = Server(["granted"], {"LOCAL_SPEAKER": "Camille"})
    server.keyless = True
    assert poste(server, "login") == 0
    assert "does not keep keys" in capsys.readouterr().out
    assert config.stored() == {"MENTO_API_TOKEN": "mento_pat_new", "LOCAL_SPEAKER": "Camille", "AUTO_PUSH": "ask"}


def test_a_short_key_is_not_shown_by_setup():
    assert cli.masked("hf_x") == "…" and cli.masked("") == "" and cli.masked(HF) == "hf_abc…qrst"


# ── Finished meetings sent by themselves ─────────────────────────────────────

def test_login_asks_before_meetings_go_by_themselves(poste, capsys):
    config.write({"MENTO_API_TOKEN": "mento_pat_old"})
    server = Server()
    assert poste(server, "login", answers=[""], asks_auto_push=True) == 0  # Enter is not a yes
    out = capsys.readouterr().out
    assert "its transcript and its audio go from this computer" in out and "stay on this computer" in out
    assert config.stored()["AUTO_PUSH"] == "0"
    assert poste(server, "login", asks_auto_push=True) == 0  # answered: not asked again
    assert "stay on this computer" in capsys.readouterr().out

    config.write({"MENTO_API_TOKEN": "mento_pat_old"})
    assert poste(server, "login", answers=["y"], asks_auto_push=True) == 0 and config.stored()["AUTO_PUSH"] == "1"
    assert not any("AUTO_PUSH" in p["settings"] for p in server.puts)  # one answer per computer


def test_without_a_terminal_nobody_answered(poste, monkeypatch):
    config.write({"MENTO_API_TOKEN": "mento_pat_old"})
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)
    assert poste(Server(), "login", asks_auto_push=True) == 0 and "AUTO_PUSH" not in config.stored()


def test_auto_push_is_changed_at_any_time(poste, capsys):
    server = Server()
    assert poste(server, "auto-push", "on") == 1 and "AUTO_PUSH" not in config.stored()
    assert "mento login" in capsys.readouterr().err
    config.write({"MENTO_API_TOKEN": "mento_pat_old", "LIVE_PUSH": "1"})
    assert poste(server, "auto-push", "off") == 0 and config.stored()["AUTO_PUSH"] == "0"
    assert "LIVE_PUSH=1" in capsys.readouterr().out
    assert poste(server, "auto-push", "on") == 0 and config.stored()["AUTO_PUSH"] == "1"


def test_setup_asks_it_too_and_enter_keeps_the_answer(poste):
    config.write({"MENTO_API_TOKEN": "mento_pat_old"})
    blank = [""] * len(config.KEYS)
    assert poste(Server(), "setup", answers=[*blank, "y"], asks_auto_push=True) == 0
    assert poste(Server(), "setup", answers=[*blank, ""], asks_auto_push=True) == 0
    assert config.stored()["AUTO_PUSH"] == "1"


def test_a_new_computer_sends_nothing_by_itself_without_an_answer(poste, monkeypatch, capsys):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)
    server = Server(["granted"], {"LIVE_PUSH": "1"})
    assert poste(server, "login", asks_auto_push=True) == 0
    cfg = config.Config.load()
    assert cfg.get("LIVE_PUSH") == "1" and not cfg.auto_push
    assert cli.auto_push_data(cfg) == {"connected": True, "on": False, "asked": False}  # the icon asks

    config.write({"MENTO_API_TOKEN": "mento_pat_old", "LIVE_PUSH": "1"})  # connected before: goes on
    assert poste(server, "login", asks_auto_push=True) == 0 and config.Config.load().auto_push


# ── Retired values ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("old", config.RETIRED["VOXTRAL_MODEL"])
def test_a_retired_model_leaves_the_computer_and_the_account(poste, old):
    config.write({"MENTO_API_TOKEN": "mento_pat_old", "VOXTRAL_MODEL": old})
    assert config.Config.load().get("VOXTRAL_MODEL") == "voxtral-mini-2602"
    server = Server(settings={"VOXTRAL_MODEL": old, "THEME": "dark"})
    acc = account.Account(token="mento_pat_old", client=server.client)
    config.store("LOCAL_SPEAKER", "Camille")
    assert old not in config.config_file().read_text(encoding="utf-8")
    down, up, left = acc.sync(lambda *_: pytest.fail("nothing to choose"))
    assert not down and "LOCAL_SPEAKER" in up and not left
    assert server.settings == {"THEME": "dark", "LOCAL_SPEAKER": "Camille"}

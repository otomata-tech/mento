"""This computer and its mento.cc account: `mento login`, and the settings kept on the account.

Connection, modelled on RFC 8628, so that no token is copied by hand:
1. POST /device-links {poste} without a token → {device_code, user_code, verification_uri,
   verification_uri_complete, expires_in, interval};
2. the person, signed in on that page, sees which computer asks and accepts;
3. POST /device-links/token {device_code} every `interval` seconds → {token, name, scope}, once.
   Until then a 400 whose `code` is authorization_pending; access_denied or expired_token end it.

Settings: GET and PUT /me/poste-config {settings, vocabulary}, so that a new computer takes them
back. What describes the person goes with the account (config.ACCOUNT_KEYS and the global
MENTO.md); what depends on the computer (folder, engine, models, GPU) stays on it. Only those
keys are read back: whatever else the account holds is left as it is, never written to this
computer.

Keys of other services (config.ACCOUNT_SECRETS): GET /me/poste-secrets {secrets: {NAME: value or
null}} and PUT /me/poste-secrets/{NAME} {value}, encrypted by mento.cc. One is sent only when the
person says so, a 503 means that this server keeps none (NoSecrets).
"""

import socket
import time

import httpx

from . import config, context
from .push import DEFAULT_URL, PushError, check

VOCABULARY = context.NAME  # the global MENTO.md, compared like one more setting
SHARED = (*config.ACCOUNT_KEYS, VOCABULARY)


class NoSecrets(PushError):
    """This mento.cc server keeps no key: nothing wrong with the account nor the computer."""


def poste_name():
    """The name of this computer on mento.cc."""
    return socket.gethostname()[:100] or "poste"


def local():
    """The shared settings of this computer: the config file and the global MENTO.md, neither the
    defaults nor the environment."""
    path = context.global_file()
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    return clean({**config.stored(), VOCABULARY: text})


def clean(values):
    """The shared settings that hold something, retired values left out, each on one line but the
    vocabulary: a line break in a setting of the account would write another key in the config file."""
    found = {k: v.strip() if k == VOCABULARY else " ".join(v.split())
             for k in SHARED if (v := values.get(k, ""))}
    return config.without_retired({k: v for k, v in found.items() if v})


def write(values):
    """Writes shared settings on this computer."""
    for key, value in values.items():
        if key == VOCABULARY:
            path = context.global_file()
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text(value + "\n", encoding="utf-8")
        else:
            config.store(key, value)


def compare(names, here, there, choose):
    """What each side takes from the other: ({name: value} for this computer, {name: value} for
    the account, names left with two values). What this computer lacks comes from the account; for
    the rest choose(name, here, there) says which one wins: "here", "account", or None to leave
    both. `there` is None when the account lacks it."""
    down, up, left = {}, {}, []
    for name in names:
        mine, theirs = here.get(name), there.get(name)
        if mine == theirs:
            continue
        winner = "account" if mine is None else choose(name, mine, theirs)
        if winner == "account":
            down[name] = theirs
        elif winner == "here":
            up[name] = mine
        elif theirs is not None:
            left.append(name)
    return down, up, left


class Account:
    def __init__(self, base_url=DEFAULT_URL, token="", client=None):
        self.api = base_url.rstrip("/")
        self.token = token
        self.client = client or httpx.Client(timeout=30)

    def call(self, method, path, what, **kwargs):
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        try:
            return check(self.client.request(method, f"{self.api}{path}", headers=headers, **kwargs),
                         what).json()
        except httpx.HTTPError as e:
            raise PushError(f"mento.cc unreachable: {type(e).__name__}: {e}") from e

    # ── Connection ───────────────────────────────────────────────────────────

    def link(self, poste, show):
        """Asks to connect this computer, shows the request (`show(request)`) and waits for the
        person's answer: {token, name, scope}, the token then used here."""
        self.token = ""
        request = self.call("POST", "/device-links", "connection", json={"poste": poste})
        show(request)
        deadline = time.monotonic() + request["expires_in"]
        while time.monotonic() < deadline:
            time.sleep(request["interval"])
            try:
                granted = self.call("POST", "/device-links/token", "connection",
                                    json={"device_code": request["device_code"]})
            except PushError as e:
                if e.code == "access_denied":
                    raise PushError("the connection was refused on mento.cc", e.status, e.code) from e
                if e.code == "expired_token":
                    break
                # Not accepted yet, or mento.cc does not answer for a moment (network, restart)
                if e.code == "authorization_pending" or e.status is None or e.status >= 500:
                    continue
                raise
            self.token = granted["token"]
            return granted
        raise PushError("the connection request expired before it was accepted: run 'mento login' again")

    def me(self):
        """The account of the token, None without a token that mento.cc accepts."""
        if not self.token:
            return None
        try:
            return self.call("GET", "/me", "account")
        except PushError as e:
            if e.status == 401:  # revoked
                return None
            raise

    # ── Settings ─────────────────────────────────────────────────────────────

    def settings(self):
        """The shared settings the account holds."""
        remote = self.read()
        return clean({**remote["settings"], VOCABULARY: remote["vocabulary"]})

    def read(self):
        return self.call("GET", "/me/poste-config", "account settings")

    def keep(self, values):
        """Keeps shared settings on the account. The PUT replaces everything: what the account
        holds besides is sent back with it, but a retired value."""
        remote = self.read()
        changed = clean(values)
        vocabulary = changed.pop(VOCABULARY, remote["vocabulary"])
        self.call("PUT", "/me/poste-config", "account settings",
                  json={"settings": {**config.without_retired(remote["settings"]), **changed},
                        "vocabulary": vocabulary})

    def sync(self, choose):
        """This computer and the account complete each other's settings; choose (see compare) is
        asked where both hold a different value. Returns the names (taken from the account, sent
        to it, left different)."""
        down, up, left = compare(
            SHARED, local(), self.settings(),
            lambda name, here, there: "here" if there is None else choose(name, here, there))
        write(down)
        if up:
            self.keep(up)
        return list(down), list(up), left

    # ── Keys of other services ───────────────────────────────────────────────

    def secrets(self):
        try:
            found = self.call("GET", "/me/poste-secrets", "account keys")["secrets"]
        except PushError as e:
            if e.status == 503:
                raise NoSecrets("this mento.cc server does not keep keys yet", e.status, e.code) from e
            raise
        return {name: found[name] for name in config.ACCOUNT_SECRETS if found.get(name)}

    def keep_secrets(self, values):
        for name, value in values.items():
            self.call("PUT", f"/me/poste-secrets/{name}", "account keys", json={"value": value})

    def sync_secrets(self, choose):
        """The same for the keys, choose being asked before one is sent to an account that lacks
        it too (its `there` is then None)."""
        stored = config.stored()
        here = {name: stored[name] for name in config.ACCOUNT_SECRETS if stored.get(name)}
        down, up, left = compare(config.ACCOUNT_SECRETS, here, self.secrets(), choose)
        for name, value in down.items():
            config.store(name, value)
        self.keep_secrets(up)
        return list(down), list(up), left

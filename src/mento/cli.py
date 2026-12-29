"""mento command line."""

import argparse
import errno
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, config, context, control, dictate, dictate_type, keyboard, library, live, outbox
from .config import KEYS, SECRET_KEYS, Config, state_dir
from .context import ContextError
from .devices import DeviceError
from .live import LiveError, check_ready, engine_and_model, wait_finished
from .media import MediaError
from .push import PushError
from .session import Session
from .transcribe import ENGINES, TranscribeError, resolve_engine
from .transcript import remote_label, remote_participants
from .trim import TrimError

REC_HELP = "recording: id (folder name), a unique prefix or part of it, or 'last' (default)"
WATCH_S = 1  # seconds between two lines of `status --json --watch`
TO_SEND_S = 20  # and between two readings of every meta.json there
DATES = "Dates: YYYY-MM-DD or Nd (7d = last 7 days). Times: SS, MM:SS or H:MM:SS."

ERRORS = (library.UsageError, control.ControlError, TranscribeError, TrimError, PushError,
          MediaError, DeviceError, LiveError, ContextError, dictate.DictateError, keyboard.KeyboardError)


def fmt(seconds):
    return library.fmt_duration(seconds)


# ── Recording ────────────────────────────────────────────────────────────────

def listening_arg(value):
    if value == "off":
        return value
    if value.isdigit() and int(value) > 0:
        return int(value)
    raise argparse.ArgumentTypeError("a process id, or off")


def cmd_dictate(cfg, session, args):
    """A short WAV transcribed here, its text on stdout (no newline when piped: typed as is)."""
    if args.type:
        if args.file or args.listening is not None:
            raise library.UsageError("--type records the microphone: no file, no --listening")
        started = dictate_type.toggle(cfg, prompt=args.prompt, language=args.language,
                                      engine=args.engine, model=args.model)
        print("● Dictating: same command to stop" if started else "■ Dictation stopped")
        return
    if args.listening is not None:
        dictate.set_listening(session.dir, None if args.listening == "off" else args.listening)
        if not (args.warm or args.stop or args.file):
            return
    if args.stop:
        print("stopped" if dictate.stop() else "not running")
        return
    if args.warm:
        info = dictate.warm(cfg, args.engine, args.model)
        print(f"ready: {info['engine']} {info['model']}", file=sys.stderr)
        return
    if not args.file:
        raise library.UsageError("mento dictate FILE.wav (or --type, --warm, --stop, --listening)")
    text = dictate.dictate(cfg, args.file, prompt=args.prompt, language=args.language,
                           engine=args.engine, model=args.model)
    sys.stdout.write(text + ("\n" if sys.stdout.isatty() else ""))


def live_engine(cfg, args):
    """(engine, model) of the live transcription, checked before anything starts."""
    engine, model = engine_and_model(cfg, args.engine, args.model)
    check_ready(cfg, engine)
    return engine, model


def cmd_start(cfg, session, args):
    if not args.requested:
        start_recording(cfg, session, args)
        return 0
    from .remote import serve

    def start(request):
        args.with_, args.prompt = request["participants"], request["context"]
        return start_recording(cfg, session, args, title=request["title"])

    folder = serve(cfg, args.requested, start)
    if folder:  # the last line, which the panel icon shows
        print(f"● Recording, asked from a Claude session: {folder.name}")
    return 0


def start_recording(cfg, session, args, title=None):
    """Starts the recording and its live transcript; its folder."""
    context.check_config(cfg)
    # Live by default (LIVE=1): when it cannot run, the recording starts all the same and
    # says why; asked with --live, it is an error before anything starts
    live = args.live or (cfg.get("LIVE") == "1" and not args.no_live)
    if live:
        try:
            engine, model = live_engine(cfg, args)
        except LiveError as e:
            if args.live:
                raise
            print(f"! No live transcript: {e}")
            live = False
    names = context.parse_names(args.with_)
    # Named after its remote participants when they are known at start
    who = context.participants(cwd=Path.cwd(), prompt=args.prompt or "", names=names)
    remote = remote_participants(who, cfg.get("LOCAL_SPEAKER"))
    name = library.slug_of(remote or ([title] if title else []))
    folder, state = control.start(session, cfg.recordings_dir, name=name or None)
    if names:
        context.declare(folder, names)
    if title:
        library.set_meta(folder, {"title": title})
    print(f"● Recording  {folder.name}")
    if not state.get("system_audio"):
        print("! No system audio device: only the mic is recorded "
              "(macOS: install BlackHole or Background Music)")
    used = context.freeze(folder, Path.cwd())
    if args.prompt:
        context.inject(folder, args.prompt)
    print("● Context  " + (", ".join(str(p) for p in used) if used else "no MENTO.md")
          + (" + --prompt" if args.prompt else ""))
    if who:
        print(f"● Participants  {', '.join(who)}")
    if live:
        control.start_live(session, engine, model, args.language)
        print(f"● Live transcript  {folder / 'live.txt'}")
    return folder


def cmd_pause(cfg, session, args):
    control.pause(session)
    print(f"❚❚ Paused ({fmt(session.elapsed())} recorded)")


def cmd_resume(cfg, session, args):
    control.resume(session)
    print("● Recording (resumed)")


def cmd_stop(cfg, session, args):
    folder, seconds = control.stop(session)
    print(f"■ Stopped ({fmt(seconds)})  {folder / 'audio.mp3'}")
    if live.read_state(folder) is not None:
        try:
            live_transcript(folder)
        except LiveError as e:
            if live.is_running(folder):  # only late: it sends the meeting itself when done
                raise
            raise LiveError(f"{e}{send_audio(folder)}") from e
    if args.trim:
        from .trim import trim
        trim(folder)


def send_audio(folder):
    """With AUTO_PUSH, sends to mento.cc a meeting whose transcription failed: its audio is not kept
    on this computer alone. What to add to the error."""
    cfg = Config.load()
    if not cfg.auto_push:
        return ""
    from .push import push
    try:
        rid = outbox.deliver(folder, lambda: push(folder, cfg.get("MENTO_API_TOKEN"), out=lambda _: None,
                                                  base_url=cfg.get("MENTO_API_URL"), by_itself=True))
    except PushError as e:
        return f". Audio not sent to mento.cc either: {e} (the panel icon sends it again)"
    return ". The audio is on mento.cc" if rid else ""


def status_data(session):
    st = session.read()
    data = {"state": session.status()}
    if st:
        data.update(id=Path(st["folder"]).name, path=st["folder"], elapsed_s=session.elapsed(st))
        for key in ("warning", "error"):
            if st.get(key):
                data[key] = st[key]
        if data["state"] in ("recording", "paused") and "warning" not in data:
            failure = live.trouble(st["folder"])
            if failure:
                data["warning"] = f"No live transcript, the audio is recorded: {failure}"
    if dictate.listening(session.dir):
        data["dictating"] = True
    return data


def to_send(cfg):
    """The finished meetings waiting to be sent to mento.cc, with why; none without AUTO_PUSH."""
    return [{"id": f.name, "error": e} for f, e in outbox.waiting(cfg.recordings_dir)] if cfg.auto_push else []


def watch_status(session):
    """A JSON line per second until stdout is closed, with the engine setting (`mento engine
    --json`): the panel icon keeps this one process instead of starting `mento status` every
    second (a tenth of a core) and `mento engine` every 30 s. "start_requested": a recording
    asked for from a Claude session, that the icon starts (remote.py)."""
    from .remote import Lookout
    lookout = Lookout()
    late, late_at = [], None
    while True:
        try:
            cfg = Config.load()
            if late_at is None or time.monotonic() - late_at >= TO_SEND_S:
                late, late_at = to_send(cfg), time.monotonic()
            data = {**status_data(session), "engine": engine_data(cfg),
                    "auto_push": auto_push_data(cfg)}
            if late:
                data["to_send"] = late
        except TranscribeError as e:  # TRANSCRIBE_ENGINE unknown: shown, the process goes on
            data = {"state": "error", "error": str(e)}
        if lookout.request:
            data["start_requested"] = lookout.request
        try:
            print(json.dumps(data, ensure_ascii=False), flush=True)
        except OSError as e:  # Windows says EINVAL where POSIX says EPIPE when the reader closes
            if sys.platform == "win32" and e.errno == errno.EINVAL:
                raise BrokenPipeError(errno.EPIPE, "stdout closed") from e
            raise
        time.sleep(WATCH_S)


def cmd_status(cfg, session, args):
    if args.watch:
        if not args.json:
            raise library.UsageError("--watch goes with --json")
        watch_status(session)
    data = status_data(session)
    late = to_send(cfg)
    if late:
        data["to_send"] = late
    status = data["state"]
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
        return
    labels = {"idle": "■ Not recording", "recording": "● Recording", "paused": "❚❚ Paused",
              "stopping": "… Encoding", "starting": "… Starting",
              "interrupted": "✗ Interrupted — the recorder died, run 'mento stop'",
              "failed": "✗ Failed — run 'mento stop'"}
    line = labels[status]
    if "id" in data:
        line += f": {data['id']} ({fmt(data['elapsed_s'])})"
    print(line)
    if data.get("dictating"):
        print("● Dictating")
    for key in ("warning", "error"):
        if key in data:
            print(f"  ! {data[key]}")
    if late:
        print("! Waiting to be sent to mento.cc (the panel icon retries, or 'mento push --pending'):")
        for item in late:
            print(f"  {item['id']}: {item['error']}")


DELETED = "! Deleted from mento.cc: not sent there again ('mento push' puts it back)"


def live_transcript(folder):
    """Waits for the live transcript of a stopped recording, which writes transcript.txt and,
    with AUTO_PUSH, sends it to mento.cc."""
    st = wait_finished(folder)
    if st["transcript"] == "kept":
        print(f"! transcript.txt was made meanwhile, kept: {folder / 'transcript.txt'}")
        return
    print(f"✓ Transcript (live): {folder / 'transcript.txt'}  —  'mento refine' to tell the voices apart")
    if st.get("sent"):
        print(f"✓ Sent to mento.cc: recording {st['sent']}")
    elif "sent" in st:
        print(DELETED)
    elif st.get("send_error"):
        raise PushError(f"transcript not sent to mento.cc: {st['send_error']} — "
                        "the panel icon sends it again, or 'mento push --pending'")


def cmd_live(cfg, session, args):
    engine, model = live_engine(cfg, args)
    if args.prompt:
        set_context(cfg, current_folder(session), args.prompt)
    if args.with_:
        set_participants(cfg, current_folder(session), context.parse_names(args.with_))
    folder, started = control.start_live(session, engine, model, args.language)
    if started:
        print(f"● Live transcription started ({engine}, {model}, a piece every "
              f"~{live.PIECES[engine][1]} s)", file=sys.stderr)
    elif args.language or args.engine or args.model:
        print("! Live transcription already runs: its settings are kept", file=sys.stderr)
    path = live.live_file(folder)
    shown = 0
    while True:
        if path.exists():
            text = path.read_text(encoding="utf-8")
            sys.stdout.write(text[shown:])
            sys.stdout.flush()
            shown = len(text)
        if not args.follow or not live.is_running(folder):
            break
        time.sleep(live.POLL_S)
    st = live.read_state(folder) or {}
    if st.get("error"):
        print(f"! {st['error']}", file=sys.stderr)


def current_folder(session):
    st = session.read()
    if session.status() not in ("recording", "paused") or not st:
        raise control.ControlError(f"no recording in progress ({session.status()})")
    return Path(st["folder"])


def live_page(cfg, folder):
    """The recording's page on mento.cc, with LIVE_PUSH=1; else None."""
    if cfg.get("LIVE_PUSH") != "1":
        return None
    from .push import LivePush
    return LivePush(folder, cfg.get("MENTO_API_TOKEN"), cfg.get("MENTO_API_URL"))


def set_context(cfg, folder, text):
    """Injects a context, on the recording's page too."""
    context.inject(folder, text)
    page = live_page(cfg, folder)
    if page:
        page.set_context(text)


def set_participants(cfg, folder, names):
    """Declares the participants, on the recording's page too."""
    context.declare(folder, names)
    page = live_page(cfg, folder)
    if page:
        page.set_participants(names)
    remote = remote_label(context.participants(folder), cfg.get("LOCAL_SPEAKER"))
    print(f"● Participants: {', '.join(names)} (remote side: {remote})", file=sys.stderr)


def cmd_context(cfg, session, args):
    """Shows the vocabulary of the recording in progress, or injects a context."""
    folder = current_folder(session)
    if not args.text:
        print(context.vocabulary(folder))
        who = context.participants(folder)
        if who:
            print(f"Participants: {', '.join(who)}")
        return
    text = " ".join(args.text).strip()
    set_context(cfg, folder, text)
    print(f"● Live context: {text}" if text else "● Live context cleared")


def cmd_tray(cfg, session, args):
    from .tray import main as tray_main
    return tray_main()


# ── Transcription ────────────────────────────────────────────────────────────

def cmd_transcribe(cfg, session, args):
    from .transcribe import transcribe
    target = args.rec
    kwargs = {}
    if target and Path(target).is_file():
        kwargs["file"] = Path(target)
    else:
        kwargs["folder"] = library.resolve(cfg.recordings_dir, target)
    path = transcribe(cfg, engine=args.engine, prompt=args.prompt or "", speakers=args.speakers or "",
                      language=args.language, model=args.model, names=context.parse_names(args.with_),
                      **kwargs)
    print(f"✓ Transcript: {path}")
    cfg = Config.load()  # the choice may have changed during the transcription
    if "folder" in kwargs and cfg.auto_push:
        from .push import push
        try:
            rid = outbox.deliver(kwargs["folder"], lambda: push(
                kwargs["folder"], cfg.get("MENTO_API_TOKEN"), base_url=cfg.get("MENTO_API_URL"),
                by_itself=True))
        except PushError as e:
            raise PushError(f"transcript not sent to mento.cc: {e} — the panel icon sends it again, "
                            "or 'mento push --pending'") from e
        print(f"✓ Sent to mento.cc: recording {rid}" if rid else DELETED)


def cmd_trim(cfg, session, args):
    from .trim import trim
    folder = library.resolve(cfg.recordings_dir, args.rec)

    def confirm():
        if args.yes:
            return True
        if not sys.stdin.isatty():
            raise TrimError("use --yes to trim non-interactively")
        return not input("Cut here? [Y/n] ").strip().lower().startswith("n")

    cut = trim(folder, confirm=confirm)
    if cut is not None:
        print(f"✓ Trimmed at {fmt(cut)} (original kept as audio_full.mp3)")


# ── Library ──────────────────────────────────────────────────────────────────

def cmd_library(name):
    def run(cfg, session, args):
        if name in ("show", "cat", "rename") and getattr(args, "ref", None) is None:
            args.ref = "last"
        return getattr(library, f"do_{name}")(cfg.recordings_dir, args)
    return run


def cmd_path(cfg, session, args):
    print(library.resolve(cfg.recordings_dir, args.rec))


def cmd_rename(cfg, session, args):
    folder = library.resolve(cfg.recordings_dir, args.ref)
    st = session.read()
    if st and Path(st["folder"]) == folder:
        raise control.ControlError("cannot rename the recording in progress — stop it first")
    if live.is_running(folder):
        raise control.ControlError("its transcript is being written or sent — rename it once done")
    return library.do_rename(cfg.recordings_dir, args)


def cmd_open(cfg, session, args):
    folder = library.resolve(cfg.recordings_dir, args.rec)
    open_path(folder)


def open_path(path):
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


def cmd_push(cfg, session, args):
    from .push import push, push_pending
    if args.pending:
        if args.rec or args.no_audio:
            raise library.UsageError("--pending goes alone")
        if not cfg.auto_push:
            raise library.UsageError("finished meetings are not sent by themselves on this computer "
                                     "('mento auto-push on'); 'mento push <recording>' sends one")
        sent, failed = push_pending(cfg)
        if not (sent or failed):
            print("Nothing waiting to be sent")
        for name, error in failed:
            print(f"✗ {name}: {error}", file=sys.stderr)
        if sent:
            print("✓ Sent to mento.cc: " + ", ".join(sent))
        return 1 if failed else 0
    folder = library.resolve(cfg.recordings_dir, args.rec)
    rid = push(folder, cfg.get("MENTO_API_TOKEN"), base_url=cfg.get("MENTO_API_URL"),
               audio=not args.no_audio)
    if not args.no_audio:
        library.drop_meta(folder, outbox.KEY)
    print(f"✓ Pushed to mento.cc: recording {rid}")


def cmd_pull(cfg, session, args):
    """Transcribes here the meetings recorded in the browser for this computer."""
    from .pull import Puller
    if args.auto and not cfg.get("MENTO_API_TOKEN"):
        return 0  # the panel icon, without mento.cc: nothing to do
    status = session.status()
    if status not in ("idle", "interrupted", "failed"):
        if args.auto:
            return 0
        raise control.ControlError(f"a recording is in progress ({status}): run 'mento pull' after 'mento stop'")
    report = Puller(cfg, out=(lambda _: None) if args.auto else print).run()
    if report["later"] and not args.auto:
        print(f"{report['later']} more: audio still being prepared on mento.cc, or taken by another computer")
    if not (report["done"] or report["failed"] or args.auto):
        print("No web recording waiting for this computer")
    if report["done"]:
        print("✓ Transcribed here and sent to mento.cc: " + ", ".join(title for title, _ in report["done"]))
    if report["failed"]:
        print("✗ Not transcribed: " + "; ".join(f"{title}: {error}" for title, error in report["failed"]),
              file=sys.stderr)
        return 1
    return 0


# ── Setup & install ──────────────────────────────────────────────────────────

def engine_data(cfg):
    return {"engine": resolve_engine(cfg), "setting": cfg.get("TRANSCRIBE_ENGINE") or "auto",
            "mistral": bool(cfg.get("MISTRAL_API_KEY"))}


def cmd_engine(cfg, session, args):
    """Shows or sets the transcription engine (TRANSCRIBE_ENGINE)."""
    if args.name:
        if args.name == "voxtral" and not cfg.get("MISTRAL_API_KEY"):
            raise TranscribeError("MISTRAL_API_KEY not set: run 'mento setup' first")
        config.store("TRANSCRIBE_ENGINE", "" if args.name == "auto" else args.name)
        cfg = Config.load()
    data = engine_data(cfg)
    if args.json:
        print(json.dumps(data))
        return
    print(f"{data['engine']} (TRANSCRIBE_ENGINE: {data['setting']})")
    if args.name and os.environ.get("TRANSCRIBE_ENGINE"):
        print("! TRANSCRIBE_ENGINE is set in the environment, which overrides the config file")


def cmd_login(cfg, session, args):
    """Connects this computer to a mento.cc account, then compares their settings."""
    from .account import Account, NoSecrets, poste_name
    account = Account(cfg.get("MENTO_API_URL"), cfg.get("MENTO_API_TOKEN"))
    me = None if args.poste else account.me()
    if me:
        print(f"✓ Already connected to mento.cc as {me['email'] or me['owner_id']} "
              "(--poste NAME: connect again)")
    else:
        granted = account.link(args.poste or poste_name(), show_link)
        if not (cfg.get("MENTO_API_TOKEN") or cfg.get("AUTO_PUSH")):
            config.store("AUTO_PUSH", "ask")  # new here: nothing goes by itself without an answer
        config.store("MENTO_API_TOKEN", granted["token"])
        print(f"✓ Connected to mento.cc: token “{granted['name']}”, listed on https://me.mento.cc/jetons")
        if os.environ.get("MENTO_API_TOKEN"):
            print("! MENTO_API_TOKEN is set in the environment, which overrides the config file")
    settings = account.sync(lambda *difference: choose_setting(args.force, *difference))
    report(args.force, *settings)
    try:
        keys = account.sync_secrets(lambda *difference: choose_secret(args.force, *difference))
    except NoSecrets as e:
        keys = ()
        print(f"! {', '.join(config.ACCOUNT_SECRETS)}: {e}, they stay on each computer")
    else:
        report(args.force, *keys)
    if not any((*settings, *keys)):
        print("✓ Nothing to change here nor on your account")
    cfg = Config.load()  # with what the account brought
    if cfg.auto_push_answered:
        show_auto_push(cfg)
    else:
        ask_auto_push(cfg)


AUTO_PUSH_QUESTION = """
Send your finished meetings to your mento.cc account by themselves?
  At the end of each recording, its transcript and its audio go from this computer to your account.
  Only you see them there, with your default team if you chose one. The audio holds the voices of
  the people you met: let them know.
  If you answer no, a finished meeting stays on this computer until you run 'mento push'.
  To change it at any time: the panel icon, or 'mento auto-push on' / 'mento auto-push off'.
"""


def ask_auto_push(cfg):
    """Asks whether finished meetings go to the account by themselves; nothing without a terminal
    (the panel icon asks then)."""
    if not sys.stdin.isatty():
        return
    print(AUTO_PUSH_QUESTION)
    on = cfg.auto_push_answered and cfg.auto_push
    answer = input(f"Send them by themselves? [{'Y/n' if on else 'y/N'}]: ").strip().lower()
    set_auto_push(cfg, answer in ("y", "yes", "o", "oui") if answer else on)


def set_auto_push(cfg, on):
    cfg.values["AUTO_PUSH"] = "1" if on else "0"
    config.store("AUTO_PUSH", cfg.values["AUTO_PUSH"])
    show_auto_push(cfg)


def show_auto_push(cfg):
    if cfg.auto_push:
        print("✓ Finished meetings go to mento.cc by themselves, transcript and audio")
    else:
        print("✓ Finished meetings stay on this computer until 'mento push'")
    if cfg.get("LIVE_PUSH") == "1" and not cfg.auto_push:
        print("  The live transcript still goes there during the meeting (LIVE_PUSH=1)")


def auto_push_data(cfg):
    return {"connected": bool(cfg.get("MENTO_API_TOKEN")), "on": cfg.auto_push,
            "asked": cfg.auto_push_answered}


def cmd_auto_push(cfg, session, args):
    """Shows or sets whether finished meetings go to mento.cc by themselves (AUTO_PUSH)."""
    if args.value == "on" and not cfg.get("MENTO_API_TOKEN"):
        raise PushError("not connected to mento.cc: run 'mento login'")
    if args.value:
        set_auto_push(cfg, args.value == "on")
    elif not cfg.get("MENTO_API_TOKEN"):
        print("Not connected to mento.cc: nothing is sent ('mento login')")
    else:
        show_auto_push(cfg)
    if os.environ.get("AUTO_PUSH"):
        print("! AUTO_PUSH is set in the environment, which overrides the config file")


def report(force, taken, sent, left):
    """What a comparison with the account did."""
    for names, what in ((taken, "✓ Taken from your account: "), (sent, "✓ Now on your account: "),
                        (left, "! Different here and on your account, left as they are: ")):
        if names:
            print(what + ", ".join(names))
    if left and not force:
        print("  'mento login' asks again, 'mento login --force' takes what the account has")


def show_link(request):
    print(f"Open {request['verification_uri_complete']}\n"
          f"and accept this computer if the page shows the code {request['user_code']}\n"
          f"Waiting, {request['expires_in'] // 60} minutes at most (Ctrl-C to give up)…", flush=True)
    if has_browser():
        open_path(request["verification_uri_complete"])


def has_browser():
    """A browser opened here would show on the person's screen: a desktop, not reached by SSH."""
    if os.environ.get("SSH_CONNECTION"):
        return False
    return (not sys.platform.startswith("linux")
            or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")))


def choose_setting(force, name, here, there):
    """Which value wins when this computer and the account differ (see account.sync)."""
    if force:
        return "account"
    if name == context.NAME:
        mine, theirs = context.terms(here), context.terms(there)
        here = terms_shown([t for t in mine if t not in theirs])
        there = terms_shown([t for t in theirs if t not in mine])
        print(f"{name} (vocabulary) differs\n  only here: {here}\n  only on your account: {there}")
    else:
        print(f"{name} differs\n  here: {here}\n  on your account: {there}")
    if not sys.stdin.isatty():
        return None
    answer = input("Keep the [a]ccount's, this [c]omputer's, or leave both [Enter]: ").strip().lower()
    return {"a": "account", "c": "here"}.get(answer[:1])


def choose_secret(force, name, here, there):
    """The same for a key, never printed whole; it goes to the account only on a yes."""
    if there is not None:
        return choose_setting(force, name, masked(here), masked(there))
    if (not force and sys.stdin.isatty()
            and yes(f"{name} is on this computer only. Keep it on your account, encrypted, for the others?")):
        return "here"
    print(f"  {name} stays on this computer only")
    return None


def yes(question):
    return input(f"{question} [y/N]: ").strip().lower() in ("y", "yes", "o", "oui")


def masked(secret):
    return f"{secret[:6]}…{secret[-4:]}" if len(secret) > 14 else "…" if secret else ""


def terms_shown(terms, most=12):
    more = f"… ({len(terms) - most} more)" if len(terms) > most else ""
    return ", ".join(terms[:most]) + more if terms else "—"


def cmd_setup(cfg, session, args):
    print("mento setup — Enter keeps the current value\n")
    changed = {}
    for key, label in KEYS.items():
        current = cfg.get(key)
        shown = masked(current) if key in SECRET_KEYS else current
        value = input(f"{label} [{shown}]: ").strip()
        if value:
            cfg.values[key] = changed[key] = value
    print(f"\n✓ Saved to {cfg.save()}")
    if cfg.get("MENTO_API_TOKEN"):
        ask_auto_push(cfg)
        share(cfg, changed)


def share(cfg, changed):
    """Keeps on the account what setup just changed: the settings, and the keys on a yes."""
    from .account import Account
    settings = {k: v for k, v in changed.items() if k in config.ACCOUNT_KEYS}
    secrets = {k: v for k, v in changed.items() if k in config.ACCOUNT_SECRETS}
    if secrets and not yes(f"Keep {', '.join(secrets)} on your mento.cc account too, encrypted?"):
        secrets = {}
    if not (settings or secrets):
        return
    account = Account(cfg.get("MENTO_API_URL"), cfg.get("MENTO_API_TOKEN"))
    try:
        if settings:
            account.keep(settings)
        account.keep_secrets(secrets)
    except PushError as e:
        raise PushError(f"saved here, not on your mento.cc account: {e} — 'mento login' retries") from e
    print("✓ On your mento.cc account too: " + ", ".join([*settings, *secrets]))


def cmd_install(cfg, session, args):
    from .install import install, uninstall
    (uninstall if args.uninstall else install)(print)


# ── Parser ───────────────────────────────────────────────────────────────────

def build_parser():
    parser = argparse.ArgumentParser(
        prog="mento",
        description="Record meetings (mic left, system audio right) and transcribe them.",
        epilog=f"{DATES}\nDetails and examples: mento <command> --help",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    def add(name, func, help, description=None, epilog=None, aliases=()):
        p = sub.add_parser(name, help=help, description=description or help, epilog=epilog,
                           aliases=list(aliases), formatter_class=argparse.RawDescriptionHelpFormatter)
        p.set_defaults(func=func)
        return p

    def rec_arg(p, name="rec"):
        p.add_argument(name, nargs="?", help=REC_HELP)

    def live_args(p):
        group = p.add_mutually_exclusive_group()
        group.add_argument("--live", action="store_true",
                           help="live transcript into live.txt, an error if it cannot run "
                                "(the default with LIVE=1, see 'mento live')")
        group.add_argument("--no-live", action="store_true", help="no live transcript")
        engine_args(p, "live ")

    def engine_args(p, prefix=""):
        p.add_argument("--engine", choices=ENGINES, help=f"{prefix}engine (default: TRANSCRIBE_ENGINE)")
        p.add_argument("--model", help=f"{prefix}model (default: LOCAL_MODEL, LIVE_MODEL or VOXTRAL_MODEL)")
        p.add_argument("--prompt", help="context injected into the meeting (as 'mento context'), "
                                        "after the MENTO.md files")
        p.add_argument("--language", help=f"{prefix}language (default: WHISPER_LANGUAGE)")
        with_arg(p)

    def with_arg(p, what="the meeting's participants (declared in meta.json, see 'mento context')"):
        p.add_argument("--with", dest="with_", action="append", metavar="NAME",
                       help=f"{what}: repeat it, or separate names with commas")

    p = add("start", cmd_start, "start recording",
            "Start recording in the background: mic on the left channel, system audio on the right.\n"
            "With participants known at start (--with, a 'Participants :' line of the context), the\n"
            "folder is named after the remote ones (<date>_<names>, as 'mento rename'), else\n"
            "recording_<date>_<time>.",
            epilog='Example:\n  mento start --with "Camille Roux"')
    live_args(p)
    p.add_argument("--requested", metavar="ID",
                   help="for the panel icon: the recording a Claude session asked for on mento.cc")
    add("pause", cmd_pause, "pause the recording (devices released)")
    add("resume", cmd_resume, "resume a paused recording")
    p = add("stop", cmd_stop, "stop, encode audio.mp3, the live transcript becomes transcript.txt",
            "Stop and encode audio.mp3. With a live transcript, wait for it to transcribe what it\n"
            f"had left (at most {live.FINISH_TIMEOUT // 60} min), then it is written as transcript.txt, and sent to\n"
            "mento.cc with LIVE_PUSH=1. The local speaker is told apart, not the remote voices:\n"
            "'mento refine' makes the full transcription, diarized, which replaces it. Without a\n"
            "live transcript, run 'mento transcribe' with the meeting's vocabulary and participants.")
    p.add_argument("--trim", action="store_true",
                   help="cut the trailing audio after the conversation (original kept)")
    p = add("status", cmd_status, "recording state and duration (pauses excluded)")
    p.add_argument("--json", action="store_true", help='{"state", "id", "path", "elapsed_s", "warning"}')
    p.add_argument("--watch", action="store_true", help="with --json: a line per second until stdout is closed")
    p = add("live", cmd_live, "live transcript of the recording in progress",
            "Transcribe the recording in progress as it goes, into live.txt in its folder:\n"
            "LOCAL_SPEAKER told apart from the remote side by the mic track; the remote side is\n"
            "named after the only remote participant, else 'Interlocuteurs'. local: LOCAL_MODEL loaded\n"
            "once in this process, a piece every ~10-20 s; whisperx: LIVE_MODEL on the GPU,\n"
            "~3-6 s; voxtral: the Mistral API, ~10-20 s. Nothing leaves the machine but with voxtral.\n"
            "Starts with every recording (LIVE=1); otherwise starts it, then prints live.txt.\n"
            "At 'stop', it transcribes what it had left and becomes transcript.txt; remote speakers\n"
            "are told apart only by 'mento refine'. Its quality depends on the context it is given\n"
            "at start (MENTO.md, --prompt, --with).",
            epilog="Example:\n  mento live -f --prompt \"Acme, DSN\" --with \"Camille Roux\" --language fr")
    p.add_argument("-f", "--follow", action="store_true", help="keep printing until the recording stops")
    engine_args(p)
    p = add("context", cmd_context, "show or inject the context of the meeting in progress",
            "Context of a meeting = the words its transcription should know (names, products,\n"
            "acronyms), in three layers: the global MENTO.md (config dir), the local MENTO.md of\n"
            "the directory 'mento start' is run from (both frozen into the recording at start),\n"
            "then the context injected here — or on the recording's page on mento.cc with\n"
            "LIVE_PUSH=1. The live transcript reads it again before each piece, the final\n"
            "transcription uses it too. 'Participants : A, B', up to the end of the line, names\n"
            "the participants (as --with): with a single remote one, the remote side of the\n"
            "transcript carries their name. Without text, prints the vocabulary and participants.",
            epilog="Example:\n  mento context \"Acme, URSSAF, DSN. Participants : Marie Dupont\"")
    p.add_argument("text", nargs="*", help="the context to inject (replaces the previous injection)")
    add("tray", cmd_tray, "panel icon: start, pause, stop, recent recordings")

    p = add("transcribe", cmd_transcribe, "refine the transcript: full transcription, diarized",
            "Refine the transcript: transcribe the whole audio with speaker diarization into\n"
            "transcript.txt ([mm:ss] SPEAKER: text), replacing the one of the live transcript;\n"
            "with LIVE_PUSH=1, it is sent to mento.cc too. A media file can be given instead.\n"
            "Dual-track recordings pin LOCAL_SPEAKER to the mic. Settings are kept in meta.json.\n"
            "local runs Whisper here, no diarization (the mic track still pins LOCAL_SPEAKER,\n"
            "the others are 'Interlocuteurs'); WhisperX runs locally with diarization (minutes of GPU:\n"
            "run it in background); Voxtral uses the Mistral API (the audio leaves the machine).\n"
            "Participants (declared, --with, 'Participants :' in the context): a single remote one names\n"
            "the remote side when diarization finds a single remote voice; they are kept in\n"
            "meta.json for whoever attributes the SPEAKER_xx labels.",
            epilog="Example:\n  mento refine last --prompt \"Acme, DSN, Marie Dupont\" --speakers 3",
            aliases=("refine",))
    p.add_argument("rec", nargs="?", help=f"{REC_HELP}, or a media file path")
    p.add_argument("--engine", choices=ENGINES,
                   help="default: TRANSCRIBE_ENGINE, else whisperx with an NVIDIA GPU, else local")
    p.add_argument("--prompt", help="vocabulary (names, products, acronyms), after the recording's MENTO.md "
                                    "and injected context; 30-50 terms in all")
    p.add_argument("--speakers", help="participants, local speaker included: N or MIN-MAX (WhisperX)")
    p.add_argument("--language", help="force the language (default: WHISPER_LANGUAGE)")
    p.add_argument("--model", help="model (default: LOCAL_MODEL, WHISPER_MODEL or VOXTRAL_MODEL)")
    with_arg(p, "participants, on top of those of the recording")

    p = add("trim", cmd_trim, "cut the trailing audio after the conversation",
            "Find the end of the conversation (first long silence after 5 min) and cut there;\n"
            "the original is kept as audio_full.mp3.", aliases=("cut",))
    rec_arg(p)
    p.add_argument("-y", "--yes", action="store_true", help="no confirmation")

    p = add("list", cmd_library("list"), "list recordings, newest first", aliases=("ls",), epilog=DATES)
    p.add_argument("--since", help="YYYY-MM-DD or Nd")
    p.add_argument("--limit", type=int)
    p.add_argument("--json", action="store_true")

    p = add("show", cmd_library("show"), "details, transcription settings, talk time per speaker")
    rec_arg(p, "ref")
    p.add_argument("--json", action="store_true")

    p = add("cat", cmd_library("cat"), "print a transcript",
            epilog=f"{DATES}\nExample:\n  mento cat last --speaker SPEAKER_01 --from 10:00 --to 25:00")
    rec_arg(p, "ref")
    p.add_argument("--speaker")
    p.add_argument("--from", dest="from_", metavar="T")
    p.add_argument("--to", metavar="T")
    p.add_argument("--json", action="store_true")

    p = add("search", cmd_library("search"), "search every transcript",
            "Search every transcript, case and accents ignored. One hit per line:\n"
            "<id> [mm:ss] SPEAKER: text. Exits 1 when nothing matches.",
            epilog=f"{DATES}\nExample:\n  mento search \"budget\" --since 30d -C 2")
    p.add_argument("query")
    p.add_argument("--since")
    p.add_argument("--speaker")
    p.add_argument("-C", "--context", type=int, default=0, help="lines of context (hits marked >)")
    p.add_argument("--json", action="store_true")

    p = add("path", cmd_path, "print the recording's folder")
    rec_arg(p)
    p = add("rename", cmd_rename, "rename to <date>_NAME (a-z 0-9 _, 50 chars max)",
            epilog="Example:\n  mento rename last point_client_onboarding")
    p.add_argument("ref", help=REC_HELP)
    p.add_argument("slug", metavar="NAME")
    p = add("open", cmd_open, "open the recording's folder in the file manager")
    rec_arg(p)
    p = add("push", cmd_push, "store the recording on mento.cc (sharing, agent access)",
            "Create or update the recording on mento.cc (idempotent): metadata, transcript and\n"
            "mp3 (not sent again when mento.cc has it), the mp3 left out with --no-audio. Summaries\n"
            "are written by the agent (MCP or oto).")
    rec_arg(p)
    p.add_argument("--no-audio", action="store_true", help="leave audio.mp3 out (transcript only)")
    p.add_argument("--pending", action="store_true",
                   help="send again the finished meetings that could not be (the panel icon does it)")

    p = add("pull", cmd_pull, "transcribe here the meetings recorded in the browser",
            "Take the meetings recorded on me.mento.cc/enregistrer with 'Sur mon poste' (the\n"
            "account's MENTO_API_TOKEN), one at a time: claimed for this computer (renewed while it\n"
            "works, given back if it stops), audio downloaded into a library folder named after the\n"
            "recording (meta.json: source web, mento_id, title, participants; the context typed on\n"
            "the page as the injected context), transcribed by the configured engine with that\n"
            "context and those participants, and the transcript sent back: the page shows it. A\n"
            "failed transcription shows on the page, which can hand it to Mistral. Not during a\n"
            "recording. The panel icon runs it every 5 minutes when idle (--auto).",
            epilog="Example:\n  mento pull")
    p.add_argument("--auto", action="store_true",
                   help="for the panel icon: silent when there is nothing to do, no token or a recording "
                        "in progress")

    p = add("dictate", cmd_dictate, "dictate into the active field (--type), or transcribe a short WAV",
            "--type, bound to a keyboard shortcut, dictates into the active field of the desktop\n"
            "(Linux, with ydotool: see Dictation in the README): the first call starts, the text\n"
            "is typed and corrected while you speak; the next call stops and types the final text.\n"
            "Keep the focus in the field meanwhile. Enter is never pressed.\n\n"
            "With a file: transcribe a short 16 kHz mono 16-bit WAV on this computer (engine whisperx or local,\n"
            "never voxtral) and print its text, without a newline when piped. The vocabulary is\n"
            "that of the MENTO.md files (global, then the current dir's) and --prompt. A server\n"
            "keeps the model loaded: the first call starts it and waits for the model, the next\n"
            "ones answer in under a second; it exits after 30 minutes without a request.\n"
            "--warm starts it ahead (when the recording starts), --stop stops it (after\n"
            "changing the engine or model). --listening PID says a dictation records (PID: its\n"
            "recorder), shown by 'mento status' and the panel icon while it lives; --listening\n"
            "off when it stops.",
            epilog="Example:\n  mento dictate --type\n  arecord -f S16_LE -r 16000 -c 1 clip.wav & mento dictate --warm --listening $!\n"
                   "  mento dictate clip.wav --prompt 'Otomata, mento'\n"
                   "  mento dictate --listening off")
    p.add_argument("file", nargs="?", help="16 kHz mono 16-bit WAV")
    p.add_argument("--prompt", help="vocabulary: names, terms, comma-separated")
    p.add_argument("--language", help="language (default: WHISPER_LANGUAGE)")
    p.add_argument("--engine", choices=("whisperx", "local"), help="engine (default: TRANSCRIBE_ENGINE)")
    p.add_argument("--model", help="model (default: LIVE_MODEL or LOCAL_MODEL)")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--type", action="store_true",
                       help="start dictating into the active field, or stop (Linux)")
    group.add_argument("--warm", action="store_true", help="start the server and load the model, no file")
    group.add_argument("--stop", action="store_true", help="stop the server")
    p.add_argument("--listening", type=listening_arg, metavar="PID|off",
                   help="a dictation records, PID being its recorder (off: it stopped)")

    p = add("engine", cmd_engine, "show or set the transcription engine",
            "Show or set the engine of the live and final transcripts (TRANSCRIBE_ENGINE):\n"
            "local runs Whisper on this computer, no diarization; whisperx needs the WhisperX\n"
            "tool and is fast with an NVIDIA GPU; voxtral sends the audio to Mistral\n"
            "(MISTRAL_API_KEY). auto = whisperx with an NVIDIA GPU and WhisperX, else local.",
            epilog="Example:\n  mento engine local")
    p.add_argument("name", nargs="?", choices=("auto", *ENGINES))
    p.add_argument("--json", action="store_true", help='{"engine", "setting", "mistral"}')
    p = add("auto-push", cmd_auto_push, "send finished meetings to mento.cc by themselves, or not",
            "Show or set whether a finished meeting goes to your mento.cc account by itself,\n"
            "transcript and audio, at the end of each recording (AUTO_PUSH). For this computer only;\n"
            "'mento login' asks it. 'mento push' sends one meeting whatever this says.",
            epilog="Example:\n  mento auto-push off")
    p.add_argument("value", nargs="?", choices=("on", "off"))
    p = add("login", cmd_login, "connect this computer to your mento.cc account",
            "Connect this computer to a mento.cc account from the browser: no token to copy. Its\n"
            "settings then follow you from one computer to the next: your name, the language, the\n"
            "live settings and the vocabulary (the global MENTO.md). What this computer lacks comes\n"
            "from the account, what the account lacks is kept there, and a difference is asked.\n"
            "HF_TOKEN and MISTRAL_API_KEY go there too, encrypted, only if you say so.\n"
            "The folder, the engine and its models stay on each computer.\n"
            "Already connected: only the settings are compared.",
            epilog="Example:\n  mento login --poste bureau")
    p.add_argument("--poste", metavar="NAME",
                   help="name of this computer on mento.cc (default: its host name); connects again "
                        "even if a token is there")
    p.add_argument("--force", action="store_true", help="take the account's settings without asking")
    add("setup", cmd_setup, "configure tokens, recordings dir, speaker name, engine",
        "Ask for each setting. Those kept on the mento.cc account (see 'mento login') are\n"
        "updated there too, once this computer is connected.")
    p = add("install", cmd_install, "panel icon at login, app menu entry, Claude Code plugin",
            "Desktop integration (autostart of the panel icon, app menu entry) and the\n"
            "mento plugin in every Claude Code config dir found.")
    p.add_argument("--uninstall", action="store_true", help="remove all of it")
    return parser


def main(argv=None):
    # Windows consoles and pipes default to a legacy code page: transcripts are UTF-8
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    cfg = Config.load()
    session = Session(state_dir())
    try:
        return args.func(cfg, session, args) or 0
    except ERRORS as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:  # stdout closed by the reader (`head`, the icon): the documented way out
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


if __name__ == "__main__":
    sys.exit(main())

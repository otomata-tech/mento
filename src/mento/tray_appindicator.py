#!/usr/bin/env python3
"""Panel icon on Linux (AppIndicator, GNOME/KDE/XFCE panels).

Runs under the system Python, which has PyGObject and AppIndicator, and
drives the CLI through tray_core. Usage: tray_appindicator.py <cli> [args…]
"""

import fcntl
import os
import subprocess
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import AyatanaAppIndicator3 as AppIndicator  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from tray_core import REFINE, SENDING, TRANSCRIPTION, Model  # noqa: E402

ICONS = HERE / "icons"


class Tray:
    def __init__(self, model):
        self.model = model
        self.busy = False
        self.shown = None  # what the panel shows, pushed again only when it changes

        self.indicator = AppIndicator.Indicator.new(
            "mento", "mento-idle",
            AppIndicator.IndicatorCategory.APPLICATION_STATUS)
        self.indicator.set_icon_theme_path(str(ICONS))
        self.indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)

        menu = Gtk.Menu()
        self.status_item = Gtk.MenuItem(label="…", sensitive=False)
        self.actions = {name: self.item(label, name) for name, label in (
            ("start", "Start recording"), ("pause", "Pause"), ("resume", "Resume"), ("stop", "Stop"))}
        self.refine_item = Gtk.MenuItem(label=REFINE)
        self.refine_item.connect("activate", lambda _: self.refine())
        self.engine_item = Gtk.MenuItem(label="Transcription")
        self.engine_choices = self.transcription_menu()
        self.sending_item = Gtk.MenuItem(label="Finished meetings")
        self.sending_choices = self.sending_menu()
        self.recent_item = Gtk.MenuItem(label="Recent recordings")
        open_last = self.item("Open last recording", "open")
        quit_item = Gtk.MenuItem(label="Quit icon")
        quit_item.connect("activate", lambda _: Gtk.main_quit())
        for it in (self.status_item, Gtk.SeparatorMenuItem(), *self.actions.values(),
                   self.refine_item, Gtk.SeparatorMenuItem(), self.engine_item, self.sending_item,
                   self.recent_item, open_last, Gtk.SeparatorMenuItem(), quit_item):
            menu.append(it)
        menu.show_all()
        self.indicator.set_menu(menu)

        self.tick()
        GLib.timeout_add_seconds(1, self.tick)

    def sending_menu(self):
        sub, group, choices = Gtk.Menu(), None, {}
        for on, label in SENDING:
            it = Gtk.RadioMenuItem.new_with_label_from_widget(group, label)
            group = it
            # "activate", not "toggled": choosing the one already shown answers the question too
            it.connect("activate", self.choose_sending, on)
            sub.append(it)
            choices[on] = it
        sub.show_all()
        self.sending_item.set_submenu(sub)
        return choices

    def sync_sending(self):
        self.syncing = True  # set_active fires "activate"
        self.sending_item.set_visible(self.model.auto_push["connected"])
        self.sending_choices[self.model.sending()].set_active(True)
        self.syncing = False

    def choose_sending(self, item, on):
        if self.syncing or not item.get_active():
            return

        def work():
            ok, msg = self.model.set_sending(on)
            if not ok:
                subprocess.run(["notify-send", "mento", msg])
            once(self.sync_sending)

        threading.Thread(target=work, daemon=True).start()

    def item(self, label, action):
        it = Gtk.MenuItem(label=label)
        it.connect("activate", lambda _: self.run_bg(action))
        return it

    def transcription_menu(self):
        sub, group, choices = Gtk.Menu(), None, {}
        for choice, label in TRANSCRIPTION:
            it = Gtk.RadioMenuItem.new_with_label_from_widget(group, label)
            group = it
            it.connect("toggled", self.choose, choice)
            sub.append(it)
            choices[choice] = it
        sub.show_all()
        self.engine_item.set_submenu(sub)
        self.syncing = False
        return choices

    def sync_transcription(self):
        """The radio items follow the setting, whoever changed it (menu, CLI)."""
        self.syncing = True  # set_active fires "toggled"
        for choice, it in self.engine_choices.items():
            it.set_label(self.model.transcription_label(choice))
            it.set_sensitive(self.model.can_choose(choice))
            it.set_active(self.model.transcription() == choice)
        self.syncing = False

    def choose(self, item, choice):
        if self.syncing or not item.get_active():
            return

        def work():
            ok, msg = self.model.set_transcription(choice)
            if not ok:
                subprocess.run(["notify-send", "mento", msg])
            once(self.sync_transcription)

        threading.Thread(target=work, daemon=True).start()

    def run_bg(self, action):
        self.busy = True
        self.update_menu()

        def work():
            ok, msg = self.model.run(action)
            if not ok:
                subprocess.run(["notify-send", "mento", msg])
            once(self.done)

        threading.Thread(target=work, daemon=True).start()

    def refine(self):
        """Minutes long: apart from the other actions, told when done either way."""
        def work():
            _ok, msg = self.model.refine()
            subprocess.run(["notify-send", "mento", msg])
            once(self.refined)

        threading.Thread(target=work, daemon=True).start()
        self.update_menu()

    def refined(self):
        self.update_menu()
        return False

    def done(self):
        self.busy = False
        self.tick()
        return False

    def tick(self):
        """Every second, but the panel is told only what changed: each set_* is a D-Bus message
        to it, and the list of recordings is read only when due (a `mento list` each time)."""
        model = self.model
        model.refresh()
        view = (model.icon_name(), model.elapsed(), model.summary(), repr(model.engine), repr(model.auto_push),
                self.busy, model.refining)
        if view != self.shown:
            self.shown = view
            self.indicator.set_icon_full(model.icon_name(), model.status)
            self.indicator.set_label(model.elapsed(), "00:00:00")
            self.status_item.set_label(model.summary())
            self.sync_transcription()
            self.sync_sending()
            self.update_menu()
        question = model.ask_sending()
        if question:
            subprocess.run(["notify-send", "mento", question])
        if model.recent_due():
            self.refresh_recent()
        warning = model.new_warning()
        if warning:
            subprocess.run(["notify-send", "mento", warning])
        if model.pull_due():
            self.tell(self.model.pull)
        if model.push_due():
            self.tell(self.model.push)
        request = model.requested_due()
        if request:
            self.tell(lambda: model.start_requested(request))
        return True

    def tell(self, call):
        """call() in the background, its message (if any) as a notification."""
        def work():
            _ok, msg = call()
            if msg:
                subprocess.run(["notify-send", "mento", msg])

        threading.Thread(target=work, daemon=True).start()

    def update_menu(self):
        for name, it in self.actions.items():
            it.set_visible(self.model.visible(name))
            it.set_sensitive(not self.busy)
        self.refine_item.set_visible(self.model.visible("refine"))
        self.refine_item.set_label(self.model.refine_label())
        self.refine_item.set_sensitive(not self.model.refining)

    def refresh_recent(self):
        sub = Gtk.Menu()
        rows = self.model.recent()
        for row in rows:
            it = Gtk.MenuItem(label=f"{row['id']}  ({row['state']})")
            it.connect("activate", lambda _, p=row["path"]: subprocess.Popen(["xdg-open", p]))
            sub.append(it)
        if not rows:
            sub.append(Gtk.MenuItem(label="None", sensitive=False))
        sub.show_all()
        self.recent_item.set_submenu(sub)


def once(callback):
    """Runs `callback` once in the GTK loop, from a worker thread. GLib runs an idle source
    again as long as it returns True: a callback that returns True for a timer (tick) would
    otherwise run in a loop."""
    def run():
        callback()
        return False

    GLib.idle_add(run)


def main():
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        return 1
    # One icon only: a second launch (menu, autostart) exits quietly
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or Path.home() / ".cache")
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(runtime / "mento-tray.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    lock = os.fdopen(fd, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("mento tray is already running", file=sys.stderr)
        return 0
    model = Model(sys.argv[1:])
    Tray(model)
    Gtk.main()
    model.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())

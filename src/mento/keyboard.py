"""Types text into the active field of the desktop, whatever its keyboard layout (Linux).

ydotool presses keys through /dev/uinput, below the display server: any window takes them, on
Wayland as on X11. It knows key codes, and its own `type` command assumes a US keyboard. Which key
and modifiers give each character is read here from the layout of the desktop, compiled by
libxkbcommon; an accented letter without a key goes through its dead key (ê: ^ then e). Text with
a character the keyboard cannot give is refused before any key is pressed.

The layout: DICTATE_KEYBOARD (layout[+variant], such as "fr+latin9"), else the input source of
GNOME, else the X11 keyboard. ydotool 1.0 or later, with its ydotoold service.
"""

import ast
import ctypes
import functools
import os
import re
import shutil
import socket
import subprocess
import sys
import unicodedata
from pathlib import Path

SHIFT, ALTGR, BACKSPACE = 42, 100, 14  # evdev key codes
XKB_OFFSET = 8  # an xkb key code is the evdev one plus 8
# The main block (evdev 1 to 88): the keypad depends on Num Lock, media keys may not exist
MAIN_BLOCK = set(range(1, 89)) - {55, *range(71, 84)}
DEAD = {"\u0302": "dead_circumflex", "\u0308": "dead_diaeresis", "\u0300": "dead_grave",
        "\u0301": "dead_acute", "\u0303": "dead_tilde", "\u0327": "dead_cedilla"}
# What Whisper writes and few keyboards have, typed as such only when there is a key for it
PLAIN = {"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "...",
         "\u00a0": " ", "\u202f": " ", "œ": "oe", "Œ": "Oe", "æ": "ae", "Æ": "Ae"}
BATCH = 400  # key events per ydotool call


class KeyboardError(Exception):
    pass


def ydotool_socket():
    """Where ydotool 1.x looks for its daemon."""
    if os.environ.get("YDOTOOL_SOCKET"):
        return os.environ["YDOTOOL_SOCKET"]
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp", ".ydotool_socket")


def check():
    """Raises KeyboardError, saying what to do, when keys cannot be pressed on this computer."""
    if not sys.platform.startswith("linux"):
        raise KeyboardError("typing the dictation into the active field is only supported on Linux for now")
    if not shutil.which("ydotool"):
        raise KeyboardError("ydotool is missing: install ydotool 1.0 or later (Debian, Ubuntu: "
                            "sudo apt install ydotool) and see Dictation in the README")
    path = ydotool_socket()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(path)
    except OSError as e:
        raise KeyboardError(f"the ydotoold service (ydotool 1.0 or later) does not answer on {path}: it needs "
                            "access to /dev/uinput, then systemctl --user enable --now ydotool "
                            "(see Dictation in the README)") from e


# ── Layout ───────────────────────────────────────────────────────────────────

def output(*command):
    try:
        res = subprocess.run(command, capture_output=True, text=True)
    except FileNotFoundError:
        return ""
    return res.stdout.strip() if res.returncode == 0 else ""


def gnome_source():
    """The input source in use, as GNOME names it ("fr+latin9"); None when it is not a plain layout."""
    def sources(key):
        text = output("gsettings", "get", "org.gnome.desktop.input-sources", key)
        return ast.literal_eval(text.removeprefix("@a(ss) ") or "[]")

    known = sources("sources")
    recent = [s for s in sources("mru-sources") if s in known]  # the one in use first
    kind, name = (recent or known or [("", "")])[0]
    return name if kind == "xkb" else None


def x11_layout():
    found = dict(re.findall(r"^(layout|variant):\s*(\S+)", output("setxkbmap", "-query"), re.M))
    if "layout" not in found:
        return None
    return "+".join(filter(None, (found["layout"].split(",")[0], found.get("variant", "").split(",")[0])))


def current_layout(configured=""):
    """layout[+variant] of the desktop."""
    name = configured
    if not name and "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":"):
        name = gnome_source()
    if not name and os.environ.get("XDG_SESSION_TYPE") == "x11":
        name = x11_layout()
    if not name:
        raise KeyboardError("keyboard layout not found: set DICTATE_KEYBOARD in the mento config, "
                            'such as "us" or "fr+latin9"')
    return name


class RuleNames(ctypes.Structure):
    _fields_ = [(n, ctypes.c_char_p) for n in ("rules", "model", "layout", "variant", "options")]


def load_xkb():
    try:
        xkb = ctypes.CDLL("libxkbcommon.so.0")
    except OSError as e:
        raise KeyboardError("libxkbcommon is missing (Debian, Ubuntu: sudo apt install libxkbcommon0)") from e
    ptr, u32 = ctypes.c_void_p, ctypes.c_uint32
    for name, result, *args in (
            ("xkb_context_new", ptr, ctypes.c_int),
            ("xkb_context_unref", None, ptr),
            ("xkb_keymap_new_from_names", ptr, ptr, ctypes.POINTER(RuleNames), ctypes.c_int),
            ("xkb_keymap_unref", None, ptr),
            ("xkb_keymap_min_keycode", u32, ptr),
            ("xkb_keymap_max_keycode", u32, ptr),
            ("xkb_keymap_mod_get_index", u32, ptr, ctypes.c_char_p),
            ("xkb_keymap_num_levels_for_key", u32, ptr, u32, u32),
            ("xkb_keymap_key_get_syms_by_level", ctypes.c_int, ptr, u32, u32, u32,
             ctypes.POINTER(ctypes.POINTER(u32))),
            ("xkb_keymap_key_get_mods_for_level", ctypes.c_size_t, ptr, u32, u32, u32,
             ctypes.POINTER(u32), ctypes.c_size_t),
            ("xkb_keysym_to_utf32", u32, u32),
            ("xkb_keysym_from_name", u32, ctypes.c_char_p, ctypes.c_int)):
        function = getattr(xkb, name)
        function.restype, function.argtypes = result, args
    return xkb


@functools.cache
def keys_of(name):
    """{character or dead key name: (evdev code, shift, altgr)} of a layout, the simplest key first."""
    xkb = load_xkb()
    layout, _, variant = name.partition("+")
    names = RuleNames(None, None, layout.encode(), variant.encode(), None)
    context = xkb.xkb_context_new(0)
    keymap = xkb.xkb_keymap_new_from_names(context, ctypes.byref(names), 0)
    if not keymap:
        xkb.xkb_context_unref(context)
        raise KeyboardError(f"unknown keyboard layout: {name}")
    shift = 1 << xkb.xkb_keymap_mod_get_index(keymap, b"Shift")
    altgr = 1 << xkb.xkb_keymap_mod_get_index(keymap, b"Mod5")
    dead = {xkb.xkb_keysym_from_name(n.encode(), 0): n for n in DEAD.values()}
    found = {}
    first, last = xkb.xkb_keymap_min_keycode(keymap), xkb.xkb_keymap_max_keycode(keymap)
    for code in range(first, last + 1):
        if code - XKB_OFFSET not in MAIN_BLOCK:
            continue
        for level in range(xkb.xkb_keymap_num_levels_for_key(keymap, code, 0)):
            syms = ctypes.POINTER(ctypes.c_uint32)()
            if xkb.xkb_keymap_key_get_syms_by_level(keymap, code, 0, level, ctypes.byref(syms)) != 1:
                continue
            char = xkb.xkb_keysym_to_utf32(syms[0])
            key = dead.get(syms[0]) or (chr(char) if char >= 0x20 and char != 0x7F else None)
            if key is None:
                continue
            masks = (ctypes.c_uint32 * 8)()
            for mask in masks[:xkb.xkb_keymap_key_get_mods_for_level(keymap, code, 0, level, masks, 8)]:
                if mask & ~(shift | altgr):
                    continue  # Caps Lock or another modifier, never pressed here
                press = (code - XKB_OFFSET, bool(mask & shift), bool(mask & altgr))
                if key not in found or sum(press[1:]) < sum(found[key][1:]):
                    found[key] = press
    xkb.xkb_keymap_unref(keymap)
    xkb.xkb_context_unref(context)
    return found


# ── Typing ───────────────────────────────────────────────────────────────────

def press(code, shift=False, altgr=False):
    held = [SHIFT] * shift + [ALTGR] * altgr
    return [f"{k}:1" for k in held] + [f"{code}:1", f"{code}:0"] + [f"{k}:0" for k in reversed(held)]


def caps_lock():
    return any(p.read_text().strip() != "0" for p in Path("/sys/class/leds").glob("*::capslock/brightness"))


class Keyboard:
    def __init__(self, layout):
        self.layout = layout
        self.keys = keys_of(layout)

    def events(self, char):
        """The key events giving a character, None without any."""
        if char in self.keys:
            return press(*self.keys[char])
        base, *marks = unicodedata.normalize("NFD", char)
        if len(marks) == 1 and base in self.keys and DEAD.get(marks[0]) in self.keys:
            return press(*self.keys[DEAD[marks[0]]]) + press(*self.keys[base])
        return None

    def typable(self, text):
        """The text as this keyboard types it, on one line: no control character (Enter would send
        the message being written), typographic signs without a key replaced by plain ones."""
        text = re.sub(r"[\x00-\x1f\x7f]", " ", unicodedata.normalize("NFC", text))
        text = "".join(c if self.events(c) else PLAIN.get(c, c) for c in text)
        text = re.sub(" +", " ", text).strip()
        missing = sorted({c for c in text if not self.events(c)})
        if missing:
            raise KeyboardError(f"the {self.layout} keyboard has no key for {' '.join(missing)}")
        return text

    def replace(self, count, text):
        """Erases `count` characters before the cursor, then types a typable text."""
        events = press(BACKSPACE) * count + [e for c in text for e in self.events(c)]
        env = {**os.environ, "YDOTOOL_SOCKET": ydotool_socket()}
        for i in range(0, len(events), BATCH):
            res = subprocess.run(["ydotool", "key", "-d", "4", *events[i:i + BATCH]],
                                 capture_output=True, text=True, env=env)
            if res.returncode != 0:
                raise KeyboardError(f"ydotool: {(res.stderr or res.stdout).strip()[-200:] or 'failed'}")

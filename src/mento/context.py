"""Context of a meeting: the words its transcription should know (names, products, acronyms).

Three layers, the most general first (Whisper drops the start of an over-long prompt):
- global: MENTO.md in the config dir (~/.config/mento/MENTO.md on Linux);
- local: MENTO.md of the directory `mento start` is run from, such as a mission's folder;
- injected: `mento context "…"` during the meeting (or `--prompt` at start), and the context
  field of the recording's page on mento.cc, which writes the same place (context.txt).

At start, the global and local MENTO.md are frozen into the recording folder (its MENTO.md):
the live transcript and the final one use the context the meeting started with, whatever
happens to the files afterwards.

MENTO.md holds terms separated by commas or line breaks; # headings, list bullets and
<!-- comments --> are ignored, so it can be written like any markdown note.

Participants of the meeting, apart from the vocabulary: the names declared for the recording
(`mento start --with`, `mento live --with`, the participants field of its page on mento.cc),
kept in its meta.json, then those after `Participants :` (to the end of the line) in any of
the layers above, such as `mento context "Acme, DSN. Participants : Camille Roux"`.
Their names are vocabulary too. With a single remote participant, the remote side of the
transcript carries their name (see transcript.remote_label).
"""

import re
from pathlib import Path

from . import atomic
from .config import config_dir
from .library import read_meta, set_meta

NAME = "MENTO.md"
INJECTED = "context.txt"
PARTICIPANTS = re.compile(r"\bparticipants?\s*:\s*(.*)$", re.I)  # the rest of the line


class ContextError(Exception):
    pass


def global_file():
    return config_dir() / NAME


def check_config(cfg):
    """WHISPER_INITIAL_PROMPT was the global vocabulary before MENTO.md: it must be moved."""
    if cfg.get("WHISPER_INITIAL_PROMPT"):
        raise ContextError(f"WHISPER_INITIAL_PROMPT is replaced by {global_file()}: put its words "
                           "there and remove the key from the config")


def lines(text):
    """Lines of a MENTO.md or of an injected context, without comments, headings nor bullets."""
    text = re.sub(r"<!--.*?-->", "", text or "", flags=re.S)
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            yield re.sub(r"^([-*+]|\d+[.)])\s+", "", line)


def split(line):
    """Comma-separated items of a line, in order, without duplicates."""
    found = []
    for item in line.split(","):
        item = item.strip().rstrip(".").strip()
        if item and item not in found:
            found.append(item)
    return found


def terms(text):
    """Terms of a MENTO.md or of an injected context, in order, without duplicates; the names
    after `Participants :` are terms too."""
    found = []
    for line in lines(text):
        m = PARTICIPANTS.search(line)
        for term in split(line[:m.start()]) + split(m.group(1)) if m else split(line):
            if term not in found:
                found.append(term)
    return found


def participant_lines(text):
    """Names after `Participants :`, up to the end of its line, in a text."""
    return [name for line in lines(text) if (m := PARTICIPANTS.search(line)) for name in split(m.group(1))]


def parse_names(values):
    """Names given on the command line (--with, repeatable, or comma-separated)."""
    return merge(*(split(v) for v in values or ()))


def merge(*lists):
    """Names of several lists, in order, without duplicates (case ignored)."""
    found = []
    for name in (n for names in lists for n in names):
        if name.casefold() not in {f.casefold() for f in found}:
            found.append(name)
    return found


def read(path):
    path = Path(path)
    return atomic.read(path) if path.exists() else ""


def freeze(folder, cwd):
    """Copies the global and local MENTO.md into the recording folder; the files used."""
    folder, cwd = Path(folder), Path(cwd)
    parts, used = [], []
    local = cwd / NAME
    for label, path in (("global", global_file()), ("local", local)):
        if label == "local" and local.resolve() == global_file().resolve():
            continue
        text = read(path).strip()
        if text:
            parts.append(f"<!-- {label}: {path} -->\n{text}")
            used.append(path)
    if parts:
        (folder / NAME).write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    return used


def injected(folder):
    return read(Path(folder) / INJECTED).strip()


def inject(folder, text):
    atomic.write(Path(folder) / INJECTED, text.strip() + "\n")  # read before each live piece


def declared(folder):
    """Participants declared for a recording (meta.json)."""
    return read_meta(Path(folder)).get("participants", [])


def declare(folder, names):
    """Replaces the participants declared for a recording."""
    set_meta(Path(folder), {"participants": merge(names)})


def sources(folder=None, cwd=None):
    """(MENTO.md, injected) texts. A recording: its frozen MENTO.md, then what was injected. A
    recording made before MENTO.md existed, or a media file: the global and local MENTO.md
    as they are now."""
    frozen = Path(folder) / NAME if folder is not None else None
    if frozen is not None and frozen.exists():
        files = read(frozen)
    else:
        local = Path(cwd or Path.cwd()) / NAME
        files = "\n".join([read(global_file()),
                           read(local) if local.resolve() != global_file().resolve() else ""])
    return files, injected(folder) if folder is not None else ""


def vocabulary(folder=None, cwd=None, prompt="", names=()):
    """Vocabulary: the MENTO.md files, the declared participants, the injected context, then
    the names and prompt given."""
    files, inj = sources(folder, cwd)
    found = []
    for term in [*terms(files), *(declared(folder) if folder is not None else ()), *terms(inj),
                 *names, *terms(prompt)]:
        if term not in found:
            found.append(term)
    return ", ".join(found)


def participants(folder=None, cwd=None, prompt="", names=()):
    """Participants: those declared for the recording, the names given, then those of the
    `Participants :` lines of its context (MENTO.md, injected, prompt)."""
    files, inj = sources(folder, cwd)
    return merge(declared(folder) if folder is not None else (), names,
                 participant_lines(files), participant_lines(inj), participant_lines(prompt))

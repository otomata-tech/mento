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
"""

import re
from pathlib import Path

from .config import config_dir

NAME = "MENTO.md"
INJECTED = "context.txt"


class ContextError(Exception):
    pass


def global_file():
    return config_dir() / NAME


def check_config(cfg):
    """WHISPER_INITIAL_PROMPT was the global vocabulary before MENTO.md: it must be moved."""
    if cfg.get("WHISPER_INITIAL_PROMPT"):
        raise ContextError(f"WHISPER_INITIAL_PROMPT is replaced by {global_file()}: put its words "
                           "there and remove the key from the config")


def terms(text):
    """Terms of a MENTO.md or of an injected context, in order, without duplicates."""
    text = re.sub(r"<!--.*?-->", "", text or "", flags=re.S)
    found = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = re.sub(r"^([-*+]|\d+[.)])\s+", "", line)
        for term in line.split(","):
            term = term.strip().rstrip(".").strip()
            if term and term not in found:
                found.append(term)
    return found


def read(path):
    path = Path(path)
    return path.read_text(encoding="utf-8") if path.exists() else ""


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
    (Path(folder) / INJECTED).write_text(text.strip() + "\n", encoding="utf-8")


def vocabulary(folder=None, cwd=None, prompt=""):
    """Vocabulary, prompt last. A recording: its frozen MENTO.md, then what was injected. A
    recording made before MENTO.md existed, or a media file: the global and local MENTO.md
    as they are now."""
    frozen = Path(folder) / NAME if folder is not None else None
    if frozen is not None and frozen.exists():
        sources = [read(frozen)]
    else:
        local = Path(cwd or Path.cwd()) / NAME
        sources = [read(global_file()), read(local) if local.resolve() != global_file().resolve() else ""]
    if folder is not None:
        sources.append(injected(folder))
    found = []
    for term in terms("\n".join([*sources, prompt or ""])):
        if term not in found:
            found.append(term)
    return ", ".join(found)

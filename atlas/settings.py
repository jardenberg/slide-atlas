"""Settings from environment variables, so nothing personal lives in the code.

run.sh and rebuild.sh read them from `local.env` next to the scripts when it
exists (copy `local.env.example`). Every setting is optional.

  SLIDE_ATLAS_DATA     data folder: deck store, renders, database, decisions
                       (default ~/.local/share/slide-atlas/data)
  SLIDE_ATLAS_OWNER    names that mark your own decks when they appear in a
                       deck's author or last-editor field, separated by commas
                       or spaces (default: the words of this Mac account's full name)
  SLIDE_ATLAS_TITLE    name shown in the header (default "Slide Atlas")
  SLIDE_ATLAS_ROOTS    look for decks only in these folders, separated by ":"
                       (default: every deck Spotlight knows of, plus Desktop,
                       Documents and Downloads)
  SLIDE_ATLAS_EXCLUDE  folders to skip, separated by ":"
  SLIDE_ATLAS_LMSTUDIO     LM Studio's local server, for search by meaning
                           (default http://127.0.0.1:1234)
  SLIDE_ATLAS_EMBED_MODEL  the embedding model in LM Studio
                           (default text-embedding-bge-m3)

Relative folder paths are taken from the app folder.
"""
from __future__ import annotations

import os
import pwd
import re
from pathlib import Path


APP = Path(__file__).resolve().parent.parent


def _abs(p: str) -> Path:
    """~ is your home folder; a relative path is taken from the app folder."""
    p = os.path.expanduser(p.strip())
    return Path(os.path.normpath(p if os.path.isabs(p) else APP / p))


def _paths(value: str | None) -> list[Path]:
    return [_abs(p) for p in (value or "").split(os.pathsep) if p.strip()]


DATA = _abs(os.environ.get("SLIDE_ATLAS_DATA") or "~/.local/share/slide-atlas/data")
TITLE = (os.environ.get("SLIDE_ATLAS_TITLE") or "").strip() or "Slide Atlas"
ROOTS = _paths(os.environ.get("SLIDE_ATLAS_ROOTS"))
EXCLUDE = _paths(os.environ.get("SLIDE_ATLAS_EXCLUDE"))
LMSTUDIO = (os.environ.get("SLIDE_ATLAS_LMSTUDIO") or "").strip() or "http://127.0.0.1:1234"
EMBED_MODEL = (os.environ.get("SLIDE_ATLAS_EMBED_MODEL") or "").strip() or "text-embedding-bge-m3"


def owner_names() -> tuple[str, ...]:
    """Lower-case name parts that mark a deck as the owner's (an inference).

    One part as a whole word in a deck's author or last-editor field is enough.
    With two or more parts, all of them inside one word also count, such as an
    account name like "adalovelace". Single letters are ignored."""
    raw = os.environ.get("SLIDE_ATLAS_OWNER")
    if raw is None:
        try:
            raw = pwd.getpwuid(os.getuid()).pw_gecos.replace(" ", ",")
        except (KeyError, OSError):
            raw = ""
    return tuple(w for w in (x.lower() for x in re.split(r"[,\s]+", raw)) if len(w) >= 2)

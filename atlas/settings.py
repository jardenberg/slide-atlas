"""Settings: the settings page first, then local.env, then the defaults.

Every setting is optional. The settings page (/settings) saves its values in
settings.json in the data folder, and they take precedence over environment
variables, which run.sh and rebuild.sh read from `local.env` next to the
scripts (copy `local.env.example`). The data folder itself can only be set in
local.env or the environment, because the app must know where it is before it
can read anything saved there:

  SLIDE_ATLAS_DATA     data folder: deck store, renders, database, decisions
                       (default ~/.local/share/slide-atlas/data)

The others are listed in SETTINGS below with their environment variable,
default, and when a change applies. Relative folder paths are taken from the
app folder.
"""
from __future__ import annotations

import json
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
FILE = DATA / "settings.json"

# (key, environment variable, kind, default, group, label, help, applies)
# kind: text, paths, bool, secret, or choice:a|b|c. applies: now, rebuild, embed.
SETTINGS = [
    ("TITLE", "SLIDE_ATLAS_TITLE", "text", "Slide Atlas", "Display", "Name in the header", "", "now"),
    ("MATCH_DEFAULT", "SLIDE_ATLAS_MATCH", "choice:words|meaning", "words", "Display", "Match by default",
     "What a new search matches: your words, or their meaning.", "now"),
    ("MEANING", "SLIDE_ATLAS_MEANING", "choice:claude|lmstudio|off", "claude", "Search by meaning", "Service",
     "claude: Claude, online. Your search and the candidate slides' titles, descriptions and some of their text "
     "are sent to Anthropic; pictures, file names and notes are not. "
     "lmstudio: a local model in LM Studio, nothing leaves this Mac. off: no meaning search.", "now"),
    ("CLAUDE_MODEL", "SLIDE_ATLAS_CLAUDE_MODEL", "choice:claude-haiku-5-5|claude-sonnet-5-5|claude-opus-5-5",
     "claude-haiku-5-5", "Search by meaning", "Claude model",
     "Haiku 5.5: fastest and cheapest, about a third of a cent a search, 5 to 8 seconds. Sonnet 5.5 costs about "
     "20 times as much and Opus 5.5 about 40 times, and both are slower.", "now"),
    ("ANTHROPIC_KEY", "ANTHROPIC_API_KEY", "secret", "", "Search by meaning", "Anthropic API key",
     "Leave empty to use the sign-in from `ant auth login`. A key saved here is kept in settings.json in the "
     "data folder, readable only by your Mac account, and is never shown in full again.", "now"),
    ("LMSTUDIO", "SLIDE_ATLAS_LMSTUDIO", "text", "http://127.0.0.1:1234", "Search by meaning", "LM Studio server",
     "Used when the service is lmstudio, and when ai.py embeds descriptions for “Close in meaning”.", "now"),
    ("EMBED_MODEL", "SLIDE_ATLAS_EMBED_MODEL", "text", "text-embedding-bge-m3", "Search by meaning",
     "LM Studio embedding model", "A different model means embedding every slide again.", "embed"),
    ("EXPORT_DIR", "SLIDE_ATLAS_EXPORTS", "text", "~/Documents/Slide Atlas exports", "Lightboards", "Export folder",
     "Where export packs are written, one folder per export.", "now"),
    ("TEMPLATE", "SLIDE_ATLAS_TEMPLATE", "text", "", "Lightboards", "Deck template",
     "A .potx or .pptx file. Export packs include a copy and ask the AI to build the new deck in it. "
     "Empty: the pack names no template.", "now"),
    ("FACTCHECK_MODEL", "SLIDE_ATLAS_FACTCHECK_MODEL", "choice:claude-sonnet-5-5|claude-opus-5-5|claude-haiku-5-5",
     "claude-sonnet-5-5", "Lightboards", "Fact-check model",
     "The Claude model that reads a lightboard's slides (picture, text, notes) and lists figures, years and "
     "claims to check before use. Sonnet 5.5: about a cent a slide, 20 cents for a 20-slide board; Haiku 5.5 is about 20 times cheaper but misses more.", "now"),
    ("OWNER", "SLIDE_ATLAS_OWNER", "text", None, "Archive", "Your names",
     "Name parts, separated by commas or spaces, that mark a deck as yours when they appear in its author or "
     "last-editor field. Empty: the words of this Mac account's full name.", "rebuild"),
    ("ROOTS", "SLIDE_ATLAS_ROOTS", "paths", "", "Archive", "Look for decks only in",
     "Folders separated by “:”. Empty: every deck Spotlight knows of, plus Desktop, Documents and Downloads.",
     "rebuild"),
    ("EXCLUDE", "SLIDE_ATLAS_EXCLUDE", "paths", "", "Archive", "Folders to skip", "Folders separated by “:”.",
     "rebuild"),
]
SPEC = {s[0]: s for s in SETTINGS}
APPLIES = {"now": "applies at once", "rebuild": "applies at the next rebuild (./rebuild.sh)",
           "embed": "applies once every slide is embedded again (python3 -I atlas/ai.py)"}

_state: dict = {"stamp": False, "page": {}}


def source(key: str) -> str:
    """Where the value in force comes from."""
    if key in _state["page"]:
        return "settings page"
    if os.environ.get(SPEC[key][1]) not in (None, ""):
        return "local.env" if SPEC[key][1].startswith("SLIDE_ATLAS_") else "environment"
    return "default"


def raw(key: str) -> str | None:
    """The value as text: settings page, else environment, else default."""
    if key in _state["page"]:
        return _state["page"][key]
    v = os.environ.get(SPEC[key][1])
    return v if v not in (None, "") else SPEC[key][3]


def _apply() -> None:
    g = globals()
    for key, env, kind, default, *_ in SETTINGS:
        v = raw(key)
        if kind == "paths":
            g[key] = _paths(v)
        elif kind == "bool":
            g[key] = str(v).strip().lower() in ("1", "on", "true", "yes")
        elif kind.startswith("choice:"):
            g[key] = v if v in kind[7:].split("|") else default
        elif key == "OWNER":
            g[key] = v
        else:
            g[key] = (v or "").strip() or (default or "")


def reload() -> None:
    """Read settings.json again if it changed since the last look."""
    try:
        st = FILE.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    if stamp == _state["stamp"]:
        return
    page = {}
    if stamp:
        try:
            d = json.loads(FILE.read_text(encoding="utf-8"))
            page = {k: str(v) for k, v in d.items() if k in SPEC and v is not None}
        except (OSError, ValueError):
            page = {}
    _state.update(stamp=stamp, page=page)
    _apply()


def check(key: str, value) -> str | None:
    """The value to save (None: back to local.env or the default); ValueError
    with what is wrong."""
    if key not in SPEC:
        raise ValueError(f"unknown setting {key}")
    if value is None:
        return None
    kind, label = SPEC[key][2], SPEC[key][5]
    v = str(value).strip() if kind == "paths" else " ".join(str(value).split())
    if len(v) > 2000:
        raise ValueError(f"{label}: too long")
    if kind.startswith("choice:") and v not in kind[7:].split("|"):
        raise ValueError(f"{label}: choose one of {kind[7:].replace('|', ', ')}")
    if kind == "bool":
        v = "1" if v.lower() in ("1", "on", "true", "yes") else "0"
    if key == "LMSTUDIO" and v and not re.match(r"^https?://[^\s/]+", v):
        raise ValueError("LM Studio server: a web address such as http://127.0.0.1:1234")
    if key == "ANTHROPIC_KEY" and v and not re.match(r"^sk-ant-[A-Za-z0-9_\-]{20,}$", v):
        raise ValueError("Anthropic API key: it starts with sk-ant-")
    return v


def save(changes: dict) -> list[str]:
    """Save values from the settings page; None removes one, so local.env or
    the default applies again. Returns the keys that changed."""
    reload()
    page = dict(_state["page"])
    changed = []
    for k, v in changes.items():
        v = check(k, v)
        if v is None:
            if k in page:
                del page[k]
                changed.append(k)
        elif page.get(k) != v:
            page[k] = v
            changed.append(k)
    if changed:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_name(FILE.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(page, f, ensure_ascii=False, indent=1)
            f.write("\n")
        os.replace(tmp, FILE)
        os.chmod(FILE, 0o600)
        _state["stamp"] = False
        reload()
    return changed


def use_data(data: Path) -> None:
    """Point at another data folder (the server's --data option)."""
    global DATA, FILE
    DATA, FILE = data, data / "settings.json"
    _state.update(stamp=False, page={})
    reload()


def owner_names() -> tuple[str, ...]:
    """Lower-case name parts that mark a deck as the owner's (an inference).

    One part as a whole word in a deck's author or last-editor field is enough.
    With two or more parts, all of them inside one word also count, such as an
    account name like "adalovelace". Single letters are ignored."""
    reload()
    v = raw("OWNER")
    if not (v or "").strip():
        try:
            v = pwd.getpwuid(os.getuid()).pw_gecos.replace(" ", ",")
        except (KeyError, OSError):
            v = ""
    return tuple(w for w in (x.lower() for x in re.split(r"[,\s]+", v)) if len(w) >= 2)


reload()

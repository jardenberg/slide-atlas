"""Lightboards: named, ordered selections of slides for a new deck.

Each board is one JSON file in DATA/boards/<id>.json (format in
docs/LIGHTBOARDS.md). The app writes it whole, atomically, and keeps the
previous version next to it as <id>.json.prev. A deleted board is moved to
DATA/boards/deleted/, never erased. Boards name slides by their content hash,
like decisions, so they survive every rebuild.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import secrets
import shutil
import threading
from pathlib import Path

FORMAT = 1
ID_RE = re.compile(r"^b[0-9a-f]{8}$")
KEY_RE = re.compile(r"^[is][0-9a-f]{6}$")
VID_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_ITEMS = 500
_lock = threading.Lock()


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def folder(data: Path) -> Path:
    return data / "boards"


def path_of(data: Path, bid: str) -> Path:
    return folder(data) / f"{bid}.json"


def load(data: Path, bid: str | None) -> dict | None:
    if not (isinstance(bid, str) and ID_RE.match(bid)):
        return None
    try:
        b = json.loads(path_of(data, bid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(b, dict) or not isinstance(b.get("items"), list):
        return None
    b.setdefault("brief", "")
    b.setdefault("checks", {})
    return b


def save(data: Path, b: dict) -> None:
    b["updated"] = now()
    p = path_of(data, b["id"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(b, ensure_ascii=False, indent=1), encoding="utf-8")
    if p.exists():   # copy, so the board file is never missing for a reader
        shutil.copyfile(p, p.with_suffix(".json.prev"))
    os.replace(tmp, p)


def all_boards(data: Path) -> list[dict]:
    """Every board, most recently changed first."""
    out = []
    for p in folder(data).glob("b*.json"):
        b = load(data, p.stem)
        if b:
            out.append(b)
    return sorted(out, key=lambda b: b.get("updated", ""), reverse=True)


def current(data: Path) -> str | None:
    """The board that “+ Lightboard” adds to: the one chosen last, else the newest."""
    try:
        bid = json.loads((folder(data) / "state.json").read_text(encoding="utf-8")).get("current")
    except (OSError, ValueError, AttributeError):
        bid = None
    if load(data, bid):
        return bid
    boards = all_boards(data)
    return boards[0]["id"] if boards else None


def set_current(data: Path, bid: str) -> None:
    p = folder(data) / "state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"current": bid}), encoding="utf-8")
    os.replace(tmp, p)


def slides(b: dict) -> list[dict]:
    return [x for x in b["items"] if x.get("type") == "slide"]


def vids(b: dict) -> list[str]:
    return [x["vid"] for x in slides(b)]


def _key(b: dict, kind: str) -> str:
    have = {x.get("k") for x in b["items"]}
    while True:
        k = kind + secrets.token_hex(3)
        if k not in have:
            return k


def _find(b: dict, k) -> int:
    for i, x in enumerate(b["items"]):
        if x.get("k") == k:
            return i
    raise ValueError("that item is no longer on the board; reload the page")


def _text(v, limit: int, what: str) -> str:
    if not isinstance(v, str):
        raise ValueError(f"{what} must be text")
    v = v.strip()
    if len(v) > limit:
        raise ValueError(f"{what}: at most {limit} characters")
    return v


def change(data: Path, body: dict, known_vid, same=None) -> tuple[int, dict]:
    """Apply one change from a page. known_vid(vid) says whether a slide is in
    this build; same(vid), when given, lists every version of that slide (its
    family or identical copies), so another look of a slide already on the
    board counts as on it. Returns (HTTP status, answer)."""
    op = body.get("op")
    with _lock:
        try:
            if op == "create":
                name = _text(body.get("name") or "", 120, "The name") or "Untitled lightboard"
                bid = "b" + secrets.token_hex(4)
                while path_of(data, bid).exists():
                    bid = "b" + secrets.token_hex(4)
                b = {"v": FORMAT, "id": bid, "name": name, "brief": "", "created": now(), "items": [], "checks": {}}
                vid = body.get("vid")
                if isinstance(vid, str) and VID_RE.match(vid) and known_vid(vid):
                    b["items"].append({"k": _key(b, "i"), "type": "slide", "vid": vid, "note": "", "added": now()})
                save(data, b)
                set_current(data, bid)
                return 200, {"ok": True, "id": bid, "name": name, "n": len(slides(b))}
            b = load(data, body.get("id"))
            if not b:
                return 404, {"error": "no such lightboard; reload the page"}
            if op == "use":
                set_current(data, b["id"])
                return 200, {"ok": True, "id": b["id"], "name": b["name"], "n": len(slides(b))}
            if op == "delete":
                p = path_of(data, b["id"])
                dest = folder(data) / "deleted" / f"{b['id']}-{dt.datetime.now():%Y%m%d%H%M%S}.json"
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.replace(p, dest)
                return 200, {"ok": True, "kept": str(dest)}
            items = b["items"]
            if op == "rename":
                b["name"] = _text(body.get("name"), 120, "The name") or b["name"]
            elif op == "brief":
                b["brief"] = _text(body.get("brief"), 4000, "The brief")
            elif op == "add":
                vid = body.get("vid")
                if not (isinstance(vid, str) and VID_RE.match(vid) and known_vid(vid)):
                    return 400, {"error": "unknown slide"}
                if vid in vids(b) or (same and set(same(vid)) & set(vids(b))):
                    return 409, {"error": "this slide is already on the lightboard"
                                 + ("" if vid in vids(b) else ", in another look"),
                                 "id": b["id"], "name": b["name"], "n": len(slides(b))}
                if len(items) >= MAX_ITEMS:
                    return 400, {"error": f"a lightboard holds at most {MAX_ITEMS} items"}
                items.append({"k": _key(b, "i"), "type": "slide", "vid": vid, "note": "", "added": now()})
                set_current(data, b["id"])
            elif op == "remove":
                del items[_find(b, body.get("k"))]
            elif op == "section":
                title = _text(body.get("title") or "", 120, "The section title") or "Section"
                at = body.get("at")
                item = {"k": _key(b, "s"), "type": "section", "title": title}
                if isinstance(at, str) and at:
                    items.insert(_find(b, at), item)
                else:
                    items.append(item)
            elif op == "retitle":
                i = _find(b, body.get("k"))
                if items[i].get("type") != "section":
                    return 400, {"error": "only a section has a title"}
                items[i]["title"] = _text(body.get("title"), 120, "The section title") or items[i]["title"]
            elif op == "note":
                i = _find(b, body.get("k"))
                items[i]["note"] = _text(body.get("note"), 2000, "The note")
            elif op == "swap":
                i = _find(b, body.get("k"))
                vid = body.get("vid")
                if not (isinstance(vid, str) and VID_RE.match(vid) and known_vid(vid)):
                    return 400, {"error": "unknown slide"}
                if vid != items[i].get("vid") and vid in vids(b):
                    return 409, {"error": "that look is already on the lightboard"}
                items[i]["vid"] = vid
            elif op == "order":
                keys = body.get("keys")
                if not (isinstance(keys, list) and sorted(keys) == sorted(x["k"] for x in items)):
                    return 409, {"error": "the lightboard changed since the page was opened; reload the page"}
                by = {x["k"]: x for x in items}
                b["items"] = [by[k] for k in keys]
            else:
                return 400, {"error": "unknown lightboard change"}
            save(data, b)
            return 200, {"ok": True, "id": b["id"], "name": b["name"], "n": len(slides(b))}
        except ValueError as e:
            msg = str(e)
            return (409 if "reload" in msg else 400), {"error": msg}


def add_checks(data: Path, bid: str, checks: dict) -> None:
    """Store fact-check answers (by slide) on the board."""
    with _lock:
        b = load(data, bid)
        if b:
            b.setdefault("checks", {}).update({k: v for k, v in checks.items() if VID_RE.match(k)})
            save(data, b)


def add_export(data: Path, bid: str, info: dict) -> None:
    """Remember where the board was exported (newest first, last ten)."""
    with _lock:
        b = load(data, bid)
        if b:
            b["exports"] = ([{"at": now(), **info}] + list(b.get("exports") or []))[:10]
            save(data, b)

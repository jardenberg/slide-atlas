"""Export a lightboard as a pack for building a new deck, and fact-check its
slides with Claude.

A pack is one folder, written fresh each time (never over an earlier one):

  README.md        what the pack is, and a prompt to paste into Claude
  brief.md         the board's brief, then every slide in order: source,
                   your note, AI description, text, notes, images, chart data
                   and what to check before use
  manifest.json    the same, for programs
  slides/NN.jpg    the slide as it looked (preview)
  media/NN-K.ext   the slide's original images, from the stored deck copy
  charts/NN-K.csv  the slide's chart data
  fact-check.md    what the fact check flagged, when it ran
  template/        a copy of the deck template, when one is set

Nothing in the pack is sent anywhere. The fact check sends each slide's
picture, text, speaker notes and AI description to Anthropic.
"""
from __future__ import annotations

import base64
import concurrent.futures
import csv
import datetime as dt
import io
import json
import os
import re
import shutil
import struct
import sys
import urllib.parse
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import online as ONLINE  # noqa: E402
import settings  # noqa: E402
from version import VERSION  # noqa: E402

FORMAT = 1
CHECK_BATCH = 5           # slides per fact-check request; small batches run side by side, for speed
CHECK_WORKERS = 8
MAX_IMAGE_BYTES = 3_500_000
LEVELS = ("check", "verify")


# ---------------------------------------------------------------------------
# Reading a slide
# ---------------------------------------------------------------------------

def board_slides(board: dict) -> list[tuple[int, str | None, dict]]:
    """(number, section title, item) for each slide on the board, in order.
    Numbers count slides only, as the board page does."""
    out, n, section = [], 0, None
    for it in board.get("items") or []:
        if not isinstance(it, dict):
            continue
        if it.get("type") == "section":
            section = str(it.get("title") or "").strip() or None
        elif it.get("type") == "slide" and isinstance(it.get("vid"), str):
            n += 1
            out.append((n, section, it))
    return out


def _rows(c, sql: str, args=()) -> list[dict]:
    return [dict(r) for r in c.execute(sql, args)]


def _caption(c, vid: str) -> dict | None:
    try:
        r = c.execute("SELECT * FROM ai.captions WHERE vid = ?", (vid,)).fetchone()
    except Exception:   # no AI database attached
        return None
    if not r:
        return None
    d = dict(r)
    for k in ("topics", "names"):
        try:
            d[k] = json.loads(d.get(k) or "[]")
        except ValueError:
            d[k] = []
    return d


def slide_facts(c, vid: str) -> dict | None:
    """Everything the pack and the fact check need about one version."""
    r = c.execute(
        "SELECT v.vid, v.first_date, v.last_date, v.n_decks, v.n_instances, s.id AS slide_id, s.deck_sha, s.idx, "
        "s.title, s.body, s.notes, s.alt, s.charts, s.smartart, s.full, s.w, s.h, d.name AS deck_name, "
        "d.best_date, d.best_date_basis FROM versions v JOIN slides s ON s.id = v.rep_slide "
        "JOIN decks d ON d.sha = s.deck_sha WHERE v.vid = ?", (vid,)).fetchone()
    if not r:
        return None
    f = dict(r)
    inst = _rows(c, "SELECT s.deck_sha, s.idx, s.notes, d.name, d.best_date FROM slides s JOIN decks d ON d.sha = s.deck_sha "
                    "WHERE s.content_hash = ? ORDER BY d.best_date DESC, s.idx", (vid,))
    f["appearances"] = [{"deck_sha": i["deck_sha"], "deck_name": i["name"], "slide": i["idx"], "deck_date": i["best_date"]}
                        for i in inst]
    # Notes can differ between decks that share the slide; keep each once.
    notes = []
    for n in [f.get("notes")] + [i["notes"] for i in inst]:
        if n and n.strip() and n not in notes:
            notes.append(n)
    f["all_notes"] = notes
    f["files"] = _rows(c, "SELECT path, location, mtime FROM deck_files WHERE sha = ? ORDER BY location, path",
                       (f["deck_sha"],))
    try:
        f["charts"] = json.loads(f.get("charts") or "[]")
    except ValueError:
        f["charts"] = []
    f["caption"] = _caption(c, vid)
    return f


def slide_text(f: dict) -> str:
    return "\n".join(x for x in (f.get("title") or "", f.get("body") or "") if x).strip()


# ---------------------------------------------------------------------------
# Images from the stored deck copy
# ---------------------------------------------------------------------------

def image_size(b: bytes) -> tuple[int, int] | None:
    """Pixel size of a PNG, GIF or JPEG from its header; None otherwise."""
    try:
        if b[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", b[16:24])
        if b[:6] in (b"GIF87a", b"GIF89a"):
            return struct.unpack("<HH", b[6:10])
        if b[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(b):
                if b[i] != 0xFF:
                    i += 1
                    continue
                m = b[i + 1]
                if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                    i += 2
                    continue
                seg = struct.unpack(">H", b[i + 2:i + 4])[0]
                if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack(">HH", b[i + 5:i + 9])
                    return w, h
                i += 2 + seg
    except (struct.error, IndexError):
        return None
    return None


class _Decks:
    """The extractor's per-slide media lists, and the stored deck copies."""

    def __init__(self, data: Path):
        self.data = data
        self.extract: dict[str, dict] = {}
        self.zips: dict[str, zipfile.ZipFile | None] = {}

    def media(self, sha: str, idx: int) -> list[dict]:
        if sha not in self.extract:
            try:
                d = json.loads((self.data / "extract" / f"{sha}.json").read_text(encoding="utf-8"))
                self.extract[sha] = {s.get("index"): s for s in d.get("slides") or [] if isinstance(s, dict)}
            except (OSError, ValueError):
                self.extract[sha] = {}
        return list((self.extract[sha].get(idx) or {}).get("media") or [])

    def read(self, sha: str, part: str) -> bytes | None:
        if sha not in self.zips:
            p = self.data / "cas" / sha[:2] / f"{sha}.pptx"
            try:
                self.zips[sha] = zipfile.ZipFile(p)
            except (OSError, zipfile.BadZipFile):
                self.zips[sha] = None
        z = self.zips[sha]
        if z is None:
            return None
        for name in (part, part.lstrip("/"), urllib.parse.unquote(part.lstrip("/"))):
            try:
                return z.read(name)
            except KeyError:
                continue
        return None

    def close(self):
        for z in self.zips.values():
            if z is not None:
                z.close()


# ---------------------------------------------------------------------------
# Charts
# ---------------------------------------------------------------------------

def _num(v) -> str:
    """A chart value as shown inline: long decimals shortened."""
    s = str(v)
    try:
        x = float(s)
    except ValueError:
        return s
    if "." in s and len(s.split(".")[1]) > 3:
        return f"{x:.2f}".rstrip("0").rstrip(".")
    return s


_C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"


def _pts(el) -> dict:
    """{point index: text} from a chart data reference or literal (c:pt idx=…)."""
    out = {}
    if el is None:
        return out
    lvls = el.findall(f".//{_C}lvl")
    if lvls:   # multi-level categories: outer level first, "2019 / Q1"
        for lv in reversed(lvls):
            for pt in lv.findall(f"{_C}pt"):
                i, v = int(pt.get("idx", -1)), pt.findtext(f"{_C}v") or ""
                out[i] = f"{out[i]} / {v}" if i in out and v else (v or out.get(i, ""))
        return out
    for pt in el.iter(f"{_C}pt"):
        try:
            out[int(pt.get("idx", -1))] = pt.findtext(f"{_C}v") or ""
        except ValueError:
            pass
    return out


def _count(el) -> int:
    n = el.find(f".//{_C}ptCount") if el is not None else None
    try:
        return int(n.get("val")) if n is not None else 0
    except (TypeError, ValueError):
        return 0


def chart_from_xml(xml: bytes) -> tuple[list[str], list[list[str]]] | None:
    """Header and rows read from the chart part itself, each value on its own
    category by point index, so a series with gaps or a late start stays on the
    right rows. Scatter and bubble charts come as one row per point: series, x, y."""
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    sers = list(root.iter(f"{_C}ser"))
    if not sers:
        return None
    names = []
    for j, se in enumerate(sers):
        tx = se.find(f"{_C}tx")
        nm = " ".join(v.text or "" for v in tx.iter(f"{_C}v")).strip() if tx is not None else ""
        names.append(" ".join(nm.split()) or f"series {j + 1}")
    if any(se.find(f"{_C}xVal") is not None for se in sers):
        rows = []
        for nm, se in zip(names, sers):
            xs, ys = _pts(se.find(f"{_C}xVal")), _pts(se.find(f"{_C}yVal"))
            for i in sorted(set(xs) | set(ys)):
                rows.append([nm, xs.get(i, str(i + 1)), ys.get(i, "")])
        return ["series", "x", "y"], rows
    cats, vals, n = {}, [], 0
    for se in sers:
        cat, val = se.find(f"{_C}cat"), se.find(f"{_C}val")
        for i, v in _pts(cat).items():
            cats.setdefault(i, v)
        p = _pts(val)
        vals.append(p)
        n = max(n, _count(cat), _count(val), max(p, default=-1) + 1, max(cats, default=-1) + 1)
    rows = [[cats.get(i, str(i + 1))] + [p.get(i, "") for p in vals] for i in range(n)]
    return ["category"] + names, rows


def _chart_part(deck_sha: str | None, part: str | None) -> bytes | None:
    """The chart's XML from the stored copy of its deck, if it is there."""
    if not deck_sha or not part or not re.fullmatch(r"[0-9a-f]{64}", deck_sha):
        return None
    path = settings.DATA / "cas" / deck_sha[:2] / f"{deck_sha}.pptx"
    try:
        with zipfile.ZipFile(path) as z:
            return z.read(part)
    except (OSError, KeyError, zipfile.BadZipFile, RuntimeError):
        return None


def chart_table(ch: dict, deck_sha: str | None = None) -> tuple[list[str], list[list[str]]]:
    """Header and rows: one row per category, one column per series. Read from
    the chart part in the stored deck copy when it is there; else from the
    extracted values, lined up by position."""
    xml = _chart_part(deck_sha, ch.get("part"))
    got = chart_from_xml(xml) if xml else None
    if got:
        return got
    # Fallback: the extracted values, lined up by position (a gap shifts them).
    series = [s for s in ch.get("series") or [] if isinstance(s, dict)]
    cats = max((s.get("categories") or [] for s in series), key=len, default=[])
    n = max([len(s.get("values") or []) for s in series] + [len(cats)])
    cats = [str(x) for x in cats] + [str(i + 1) for i in range(len(cats), n)]
    head = ["category"] + [str(s.get("name") or f"series {j + 1}") for j, s in enumerate(series)]
    rows = []
    for i in range(n):
        rows.append([cats[i]] + [str((s.get("values") or [])[i]) if i < len(s.get("values") or []) else ""
                                 for s in series])
    return head, rows


def _md_table(head: list[str], rows: list[list[str]], limit: int = 30) -> str:
    esc = lambda x: str(x).replace("|", "\\|").replace("\n", " ")
    out = ["| " + " | ".join(esc(h) for h in head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(esc(_num(x)) for x in r) + " |" for r in rows[:limit]]
    if len(rows) > limit:
        out.append(f"\n({len(rows) - limit} more rows in the CSV file)")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Fact check
# ---------------------------------------------------------------------------

CHECK_SYSTEM = """You check slides before a speaker reuses them in a new talk. Today is {today}.

For each slide you get its number, the date of the deck it comes from, its title and text, its speaker notes, a description written by an AI model, and a picture of the slide. List what a careful speaker must check before showing the slide to a client today:
- figures, statistics, percentages, prices and amounts, including numbers in the picture and in charts;
- dates and years, and anything described as current, new, latest, first, biggest, only or record;
- product names and versions, people's titles and roles, facts about companies and organisations;
- quotes, numbers and claims that need a source the slide does not give.

Do not list style, spelling, layout or design. Do not list general opinions or advice that cannot go out of date.

For each item:
- claim: the words on the slide (a short quote or close paraphrase, in the slide's own language);
- why: in English, one short sentence: why it may be out of date or need a source (for example "a 2018 figure; newer data exists");
- check: in English, one short sentence: what to look up or confirm;
- level: "check" when it is likely out of date or wrong today, "verify" when it may still hold but needs a source or a quick confirmation.

Give at most 5 items per slide, the most important first. A footer, client name or event name from the talk the slide was made for is worth one item when it would look wrong in front of a new client. Leave a slide's list empty when nothing needs checking. Answer for every slide number you were given."""

CHECK_SCHEMA = {"type": "object", "properties": {"slides": {"type": "array", "items": {
    "type": "object", "properties": {
        "n": {"type": "integer"},
        "items": {"type": "array", "items": {"type": "object", "properties": {
            "claim": {"type": "string"}, "why": {"type": "string"}, "check": {"type": "string"},
            "level": {"type": "string", "enum": list(LEVELS)}},
            "required": ["claim", "why", "check", "level"], "additionalProperties": False}}},
    "required": ["n", "items"], "additionalProperties": False}}},
    "required": ["slides"], "additionalProperties": False}


def _clip(s, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def _check_blocks(n: int, f: dict, data: Path) -> list[dict]:
    lines = [f"Slide {n}", f"Deck date: {f.get('best_date') or 'unknown'}"]
    if f.get("title"):
        lines.append("Title: " + f["title"])
    body = (f.get("body") or "").strip()
    if body:
        lines.append("Text on the slide:\n" + body[:3000])
    for k, x in enumerate(f.get("all_notes") or []):
        lines.append(("Speaker notes:\n" if k == 0 else "Speaker notes in another deck:\n") + x.strip()[:2500])
        if k == 1:
            break
    if f.get("alt"):
        lines.append("Alt text: " + f["alt"][:600])
    for ch in f.get("charts") or []:
        head, rows = chart_table(ch, f.get("deck_sha"))
        if rows:
            lines.append(f"Chart data ({ch.get('title') or 'untitled'}): " + "; ".join(
                ", ".join(_num(x) for x in r) for r in rows[:20]))
    cap = f.get("caption")
    if cap:
        lines.append("AI description: " + " ".join(x for x in (cap.get("caption"), cap.get("message"), cap.get("visual")) if x))
    blocks = [{"type": "text", "text": "\n".join(lines)}]
    p = (data / f["full"]) if f.get("full") else None
    if p and p.is_file() and p.stat().st_size <= MAX_IMAGE_BYTES:
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                   "data": base64.b64encode(p.read_bytes()).decode("ascii")}})
    return blocks


def _check_batch(batch: list[tuple[int, str, dict]], model: str, data: Path) -> tuple[dict, dict]:
    content = []
    for n, vid, f in batch:
        content += _check_blocks(n, f, data)
    content.append({"type": "text", "text": f"Check these {len(batch)} slides: numbers "
                    + ", ".join(str(n) for n, _, _ in batch) + "."})
    system = CHECK_SYSTEM.format(today=dt.date.today().isoformat())
    effort = "low" if model.startswith("claude-haiku") else "medium"
    a, facts = ONLINE.ask_json("factcheck", system, content, CHECK_SCHEMA, 700 + 450 * len(batch), model=model,
                               effort=effort, timeout=300)
    by_n = {n: vid for n, vid, _ in batch}
    at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    out = {}
    for s in a.get("slides") or []:
        vid = by_n.get(s.get("n")) if isinstance(s, dict) else None
        if not vid or vid in out:
            continue
        items = []
        for it in s.get("items") or []:
            if not isinstance(it, dict) or not str(it.get("claim") or "").strip():
                continue
            items.append({"claim": _clip(it.get("claim"), 300), "why": _clip(it.get("why"), 300),
                          "check": _clip(it.get("check"), 300),
                          "level": it.get("level") if it.get("level") in LEVELS else "verify"})
        out[vid] = {"at": at, "model": model, "served_by": facts.get("served_by", model), "items": items[:8]}
    return out, facts


def fact_check(c, board: dict, vids: list[str], model: str | None = None) -> tuple[dict, dict]:
    """Ask Claude which figures, years, names and claims on these slides may be
    out of date or need a source. Returns ({vid: check}, call facts). A slide
    Claude did not answer for is left out (and listed in facts["missing"]), so
    a later check asks again. Raises online.Unavailable with a readable reason."""
    model = model or settings.FACTCHECK_MODEL
    data = settings.DATA
    number = {}
    for n, _, it in board_slides(board):
        number.setdefault(it["vid"], n)
    todo, missing, nxt = [], [], max(number.values(), default=0)
    for vid in dict.fromkeys(v for v in vids if isinstance(v, str)):
        f = slide_facts(c, vid)
        if f is None:
            missing.append(vid)
            continue
        if vid not in number:
            nxt += 1
            number[vid] = nxt
        todo.append((number[vid], vid, f))
    todo.sort(key=lambda x: x[0])
    facts = {"model": model, "served_by": model, "ms": 0, "cost_usd": 0.0, "calls": 0, "missing": missing,
             "slides": len(todo)}
    if not todo:
        return {}, facts
    batches = [todo[i:i + CHECK_BATCH] for i in range(0, len(todo), CHECK_BATCH)]
    checks: dict = {}
    errors = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(CHECK_WORKERS, len(batches))) as ex:
        futs = [ex.submit(_check_batch, b, model, data) for b in batches]
        for fu in futs:
            try:
                got, f = fu.result()
            except ONLINE.Unavailable as e:
                errors.append(str(e))
                continue
            checks.update(got)
            facts["calls"] += 1
            facts["cost_usd"] += f.get("cost_usd") or 0.0
            facts["ms"] = max(facts["ms"], f.get("ms") or 0)
            facts["served_by"] = f.get("served_by", model)
    if errors and not checks:
        raise ONLINE.Unavailable(errors[0])
    if errors:
        facts["errors"] = errors
    facts["missing"] += [vid for _, vid, _ in todo if vid not in checks]
    facts["cost_usd"] = round(facts["cost_usd"], 6)
    return checks, facts


# ---------------------------------------------------------------------------
# The pack
# ---------------------------------------------------------------------------

def safe_name(name: str) -> str:
    s = re.sub(r'[\x00-\x1f/\\:*?"<>|]+', " ", name or "")
    s = " ".join(s.split()).strip(" .")[:80].strip(" .")
    return s or "Lightboard"


def _fence(text: str) -> str:
    fence = "~~~" if "```" in text else "```"
    return f"{fence}text\n{text.rstrip()}\n{fence}"


def _free_dir(root: Path, base: str) -> Path:
    p, k = root / base, 2
    while p.exists():
        p = root / f"{base} ({k})"
        k += 1
    return p


def _label_note() -> str:
    return ("Labels: **observed** = read from the file; **derived** = computed exactly from what was read; "
            "**inferred** = a best guess from a rule, with its basis; **AI** = written by an AI model, which can "
            "misread or miss things.")


def _check_md(chk: dict, heading: str) -> str:
    when = (chk.get("at") or "")[:10]
    head = f"{heading} (AI fact check, inferred; {ONLINE.model_name(chk.get('served_by') or chk.get('model'))}, {when}):"
    if not chk.get("items"):
        return head + " nothing flagged."
    lines = [head]
    for it in chk["items"]:
        lines.append(f"- [{it.get('level')}] “{it.get('claim')}”: {it.get('why')} Check: {it.get('check')}")
    return "\n".join(lines)


def _readme(board: dict, name: str, stats: dict, template_file: str | None, today: str,
            warnings: list | None = None) -> str:
    tpl_line = (f"- `template/{template_file}`: a copy of the deck template to build in." if template_file else "")
    tpl_prompt = (f"Build it in the template in `template/{template_file}`: use its slide masters, layouts, fonts and colours."
                  if template_file else
                  "Build it in my current template (I will attach it or tell you where it is).")
    unchecked = stats["slides"] - stats["checked"]
    check_line = ("- `fact-check.md`: what an AI fact check flagged to check before use."
                  if stats["checked"] else "- No fact check was run for this pack.")
    if stats["checked"] and unchecked:
        check_line += f" {unchecked} of the {stats['slides']} slides were not checked."
    sent = ("The fact check sent each checked slide's picture, text, speaker notes and AI description to Anthropic."
            if stats["checked"] else "Nothing was sent anywhere to make it.")
    return f"""# Export pack: {name}

Made by Slide Atlas {VERSION} on {today} from the lightboard “{name}”: {stats['slides']} slides{f" in {stats['sections']} sections" if stats['sections'] else ""}.
The slides come from your own decks on this Mac. {sent}

## What is here

- `brief.md`: the board's brief, then every slide in order: where it comes from, your note, its AI description, its text, speaker notes, images, chart data and what to check before use. Start here.
- `slides/`: a picture of each slide as it looked, numbered as in the brief. For content and intent, not for design.
- `media/`: each slide's original images, full size, taken from the stored copy of its deck.
- `charts/`: each slide's chart data as CSV.
- `manifest.json`: the same as `brief.md`, for programs.
{check_line}{chr(10) + tpl_line if tpl_line else ""}

{_label_note()}

To reuse a slide exactly as it was, open its original file (listed in the brief) and use PowerPoint's Reuse Slides.

## Build a new deck with Claude

Open this folder with Claude (Claude Code or Cowork, or attach the files) and paste:

> Build a new PowerPoint deck from the export pack in this folder.
>
> - Read `brief.md` first: the brief at the top says what the deck is for. Then go through the slides in order. Keep the order and the sections; make one new slide for each slide in the brief unless my note says otherwise.
> - {tpl_prompt} Rebuild each slide's content in the template: do not copy the old slides' styling. The pictures in `slides/` show what each slide looked like; use them for content and intent, not design.
> - Follow my note on each slide. Keep each slide's language unless the brief says otherwise.
> - Use the original images in `media/`, not crops of the slide pictures. Rebuild charts as native charts from the CSV files in `charts/`.
> - Put each slide's source in its speaker notes: deck name, slide number and date, from the brief. Keep the useful parts of the original speaker notes.
> - Before this deck goes to a client, deal with every “Check before use” item: update it with a current figure and its source, or leave it and mark it as unchecked in that slide's speaker notes.
> - When you are done, list what you changed, what you could not find, and every item still to check.
""" + ("\n## Warnings\n\n" + "\n".join(f"- {w}" for w in warnings) + "\n" if warnings else "")


def export_pack(c, board: dict, data: Path, out_root: Path, template: str | None = None) -> dict:
    """Write one pack folder for the board. Returns {"path", "slides", "images",
    "charts", "checked", "warnings", ...}. Never touches originals; never
    writes over an earlier pack."""
    data = Path(data)
    out_root = Path(os.path.expanduser(str(out_root)))
    template = settings.TEMPLATE if template is None else template
    name = " ".join(str(board.get("name") or "Lightboard").split())
    today = dt.date.today().isoformat()
    warnings: list[str] = []
    out_root.mkdir(parents=True, exist_ok=True)
    base = f"{today} {safe_name(name)}"
    # Build in a hidden folder, then move it into place, so a failed export
    # never leaves a half pack under the real name.
    tmp = out_root / f".{base}.partial-{os.getpid()}-{id(board):x}"
    if tmp.exists():
        shutil.rmtree(tmp)
    for sub in ("slides", "media", "charts"):
        (tmp / sub).mkdir(parents=True)
    decks = _Decks(data)
    checks = board.get("checks") if isinstance(board.get("checks"), dict) else {}
    items_out, brief, check_md = [], [], []
    stats = {"slides": 0, "sections": 0, "images": 0, "charts": 0, "checked": 0}
    try:
        brief += [f"# {name}", "",
                  f"Exported {today} by Slide Atlas {VERSION}. {_label_note()}", "",
                  "## Brief", "", (board.get("brief") or "").strip() or "(No brief written on the lightboard.)", ""]
        slides = {id(it): (n, sec) for n, sec, it in board_slides(board)}
        for it in board.get("items") or []:
            if not isinstance(it, dict):
                continue
            if it.get("type") == "section":
                t = str(it.get("title") or "").strip() or "(untitled section)"
                stats["sections"] += 1
                brief += ["---", "", f"## Section: {t}", ""]
                items_out.append({"type": "section", "title": t})
                continue
            if id(it) not in slides:
                continue
            n, section = slides[id(it)]
            vid = it["vid"]
            nn = f"{n:02d}"
            note = (it.get("note") or "").strip()
            f = slide_facts(c, vid)
            if f is None:
                warnings.append(f"Slide {n} is not in this build of the archive (it may have changed in a rebuild); left out.")
                brief += [f"### {n}. (not in this build)", "", f"- Slide id: `{vid}`" + (f"\n- **My note:** {note}" if note else ""), ""]
                items_out.append({"type": "slide", "n": n, "vid": vid, "section": section, "note": note, "missing": True})
                continue
            stats["slides"] += 1
            title = f.get("title") or (f.get("body") or "").split("\n")[0] or "(no text on the slide)"
            rec = {"type": "slide", "n": n, "section": section, "vid": vid, "note": note, "title": title}
            # Preview
            preview = None
            if f.get("full") and (data / f["full"]).is_file():
                preview = f"slides/{nn}.jpg"
                shutil.copyfile(data / f["full"], tmp / preview)
            else:
                warnings.append(f"Slide {n}: no preview picture.")
            rec["preview"] = preview
            # Source and use
            files = [{"path": x["path"], "location": x["location"]} for x in f["files"]]
            rec["source"] = {"deck_sha": f["deck_sha"], "deck_name": f["deck_name"], "slide": f["idx"],
                             "deck_date": f["best_date"], "deck_date_basis": f["best_date_basis"],
                             "deck_date_label": "inferred", "files": files, "files_label": "observed"}
            rec["use"] = {"first": f["first_date"], "last": f["last_date"], "decks": f["n_decks"],
                          "appearances": f["n_instances"], "label": "derived"}
            rec["appearances"] = f["appearances"]
            rec["text"] = {"title": f.get("title"), "body": f.get("body"), "notes": f["all_notes"], "alt": f.get("alt"),
                           "smartart": f.get("smartart"), "label": "observed"}
            # Images
            media, other = [], []
            seen = set()
            for m in decks.media(f["deck_sha"], f["idx"]):
                if not isinstance(m, dict):
                    continue
                if m.get("kind") != "image":
                    if m.get("kind") in ("video", "audio", "media", "ole"):
                        other.append(m)
                    continue
                if m.get("sha256") in seen:
                    continue
                seen.add(m.get("sha256"))
                b = decks.read(f["deck_sha"], str(m.get("part") or ""))
                if b is None:
                    warnings.append(f"Slide {n}: image {m.get('part')} could not be read from the stored deck copy.")
                    continue
                ext = (os.path.splitext(str(m.get("part")))[1] or ".bin").lower()
                fn = f"media/{nn}-{len(media) + 1}{ext}"
                (tmp / fn).write_bytes(b)
                size = image_size(b)
                media.append({"file": fn, "part": m.get("part"), "sha256": m.get("sha256"), "bytes": len(b),
                              "width": size[0] if size else None, "height": size[1] if size else None,
                              "label": "observed"})
            stats["images"] += len(media)
            rec["media"] = media
            rec["not_exported"] = [{"part": m.get("part"), "kind": m.get("kind"), "bytes": m.get("bytes")} for m in other]
            # Charts
            charts, chart_md = [], []
            for k, ch in enumerate(f["charts"], 1):
                if not isinstance(ch, dict):
                    continue
                head, rows = chart_table(ch, f.get("deck_sha"))
                fn = f"charts/{nn}-{k}.csv"
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(head)
                w.writerows(rows)
                (tmp / fn).write_text(buf.getvalue(), encoding="utf-8")
                charts.append({"file": fn, "title": ch.get("title"), "types": ch.get("types") or [],
                               "series": len(head) - 1, "rows": len(rows), "label": "observed"})
                chart_md.append(f"`{fn}`" + (f": {ch['title']}" if ch.get("title") else "")
                                + (f" ({', '.join(ch.get('types') or [])})" if ch.get("types") else "")
                                + "\n\n" + (_md_table(head, rows) if rows else "(no values)"))
            stats["charts"] += len(charts)
            rec["charts"] = charts
            # AI description
            cap = f.get("caption")
            rec["ai"] = ({k: cap.get(k) for k in ("caption", "message", "visual", "kind", "topics", "names", "language",
                                                  "unclear", "model", "prompt", "at")} | {"label": "inferred-ai"}
                         if cap else None)
            chk = checks.get(vid) if isinstance(checks.get(vid), dict) else None
            rec["check"] = (dict(chk) | {"label": "inferred-ai"}) if chk else None
            if chk:
                stats["checked"] += 1
            items_out.append(rec)
            # brief.md
            b = [f"### {n}. {title}", ""]
            if preview:
                b += [f"![Slide {n}]({preview})", ""]
            src = f"- **Source** (observed): {f['deck_name']}, slide {f['idx']}"
            src += f"; deck date {f['best_date'] or 'unknown'} (inferred: {f['best_date_basis'] or 'no basis'})"
            b.append(src)
            if files:
                b.append("- **Original file** (observed, for Reuse Slides): " + "; ".join(f"`{x['path']}`" for x in files[:3])
                         + (f" (and {len(files) - 3} more copies)" if len(files) > 3 else ""))
            span = f["first_date"] or "?"
            if f["last_date"] and f["last_date"] != f["first_date"]:
                span += f" → {f['last_date']}"
            b.append(f"- **This version used** (derived): {span}, {f['n_instances']} time{'s' if f['n_instances'] != 1 else ''} "
                     f"in {f['n_decks']} deck{'s' if f['n_decks'] != 1 else ''}")
            if note:
                b.append(f"- **My note:** {note}")
            b.append("")
            if cap:
                desc = cap.get("caption") or ""
                if cap.get("message"):
                    desc += f" Point: {cap['message']}"
                if cap.get("visual"):
                    desc += f" Picture: {cap['visual']}"
                b += [f"**AI description** (inferred, {ONLINE.model_name(cap.get('model'))}): {desc.strip()}", ""]
            text = slide_text(f)
            b += ["**Text on the slide** (observed):", "", _fence(text) if text else "(none)", ""]
            if f["all_notes"]:
                b.append("**Speaker notes** (observed):")
                b.append("")
                for k, x in enumerate(f["all_notes"]):
                    if k:
                        b += ["Notes in another deck with this slide:", ""]
                    b += [_fence(x), ""]
            if f.get("alt"):
                b += ["**Alt text** (observed):", "", _fence(f["alt"]), ""]
            if f.get("smartart"):
                b += ["**SmartArt text** (observed):", "", _fence(f["smartart"]), ""]
            if media:
                b.append("**Images** (observed, original files): " + ", ".join(
                    f"`{m['file']}`" + (f" ({m['width']}×{m['height']})" if m["width"] else "") for m in media))
                b.append("")
            if other:
                b += ["**Not exported** (in the original deck): " + ", ".join(
                    f"{m.get('kind')} `{os.path.basename(str(m.get('part')))}`" for m in other), ""]
            for x in chart_md:
                b += ["**Chart data** (observed): " + x, ""]
            if chk:
                b += [_check_md(chk, "**Check before use**"), ""]
                check_md += [f"## {n}. {title}", "", _check_md(chk, "Flagged").split("\n", 1)[-1]
                             if chk.get("items") else "Nothing flagged.", ""]
            brief += b
        if not stats["slides"]:
            warnings.append("The lightboard has no slides.")
        # Template
        template_file = None
        if template:
            tp = Path(os.path.expanduser(template))
            if tp.is_file():
                (tmp / "template").mkdir()
                shutil.copyfile(tp, tmp / "template" / tp.name)
                template_file = tp.name
            else:
                warnings.append(f"The deck template was not found: {template}")
        exported_at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        (tmp / "brief.md").write_text("\n".join(brief).rstrip() + "\n", encoding="utf-8")
        (tmp / "README.md").write_text(_readme(board, name, stats, template_file, today, warnings), encoding="utf-8")
        if stats["checked"]:
            unchecked = [str(r["n"]) for r in items_out if r.get("type") == "slide" and not r.get("missing")
                         and not r.get("check")]
            head = ["# Check before use", "",
                    f"What an AI fact check flagged on the lightboard “{name}”, slide by slide (inferred · AI: it can "
                    "miss things and flag things that are fine). “check”: likely out of date or wrong today. "
                    "“verify”: may still hold, but needs a source or a quick confirmation.", ""]
            used = sorted({(ONLINE.model_name(r["check"].get("served_by") or r["check"].get("model")),
                            (r["check"].get("at") or "")[:10]) for r in items_out if r.get("check")})
            head += ["Checked by " + "; ".join(f"{m} on {d}" for m, d in used) + ".", ""]
            if unchecked:
                head += [f"Not checked: slide{'s' if len(unchecked) > 1 else ''} {', '.join(unchecked)}.", ""]
            (tmp / "fact-check.md").write_text("\n".join(head + check_md).rstrip() + "\n", encoding="utf-8")
        manifest = {"format": FORMAT, "app": f"Slide Atlas {VERSION}", "exported_at": exported_at,
                    "board": {"id": board.get("id"), "name": name, "brief": board.get("brief") or "",
                              "updated": board.get("updated")},
                    "template": f"template/{template_file}" if template_file else None,
                    "labels": {"observed": "read from the file", "derived": "computed exactly from what was read",
                               "inferred": "a best guess from a rule", "inferred-ai": "written by an AI model"},
                    "stats": stats, "warnings": warnings, "items": items_out}
        (tmp / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        final = _free_dir(out_root, base)
        os.rename(tmp, final)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    finally:
        decks.close()
    return {"path": str(final), "name": final.name, **stats, "warnings": warnings}

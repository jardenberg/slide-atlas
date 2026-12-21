"""Build the Slide Atlas SQLite database from an inventory run and extractor output.

The database is fully rebuildable from inputs. The owner's decisions are NOT stored here:
they live in data/decisions.jsonl (append-only) so a rebuild never loses them.

Fact labels used throughout:
  observed  - read verbatim from a file or the filesystem
  derived   - computed exactly from observed data (hashes, counts, min/max)
  inferred  - a heuristic judgement (a rule); always shown with its basis
  confirmed - the owner said so (from decisions.jsonl)
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import glob
import json
import os
import re
import sqlite3
import time
import unicodedata
import zipfile
from pathlib import Path

import settings  # noqa: E402  (atlas/ is on sys.path; see rebuild.sh)

OWNER_NAMES = settings.owner_names()

# Dates in file names, tried in this order; the first pattern that gives a
# real calendar date wins for that name. Every match is shown with its text.
MONTHS = {
    "januari": 1, "january": 1, "jan": 1, "februari": 2, "february": 2, "feb": 2,
    "mars": 3, "march": 3, "mar": 3, "april": 4, "apr": 4, "maj": 5, "may": 5,
    "juni": 6, "june": 6, "jun": 6, "juli": 7, "july": 7, "jul": 7,
    "augusti": 8, "august": 8, "aug": 8, "september": 9, "sept": 9, "sep": 9,
    "oktober": 10, "october": 10, "okt": 10, "oct": 10, "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))
NAME_PATTERNS = [
    ("year-month-day", re.compile(
        r"(?<!\d)(20[0-3]\d|19[89]\d)[-_. ]?(0[1-9]|1[0-2])[-_. ]?(0[1-9]|[12]\d|3[01])(?!\d)"),
     lambda m: (int(m[1]), int(m[2]), int(m[3]))),
    ("day, month name, year", re.compile(
        rf"(?<!\d)(\d{{1,2}})(?:\s*[-\u2013]\s*\d{{1,2}})?(?:st|nd|rd|th)?[\s_.]+({_MON})\.?[\s_.,]+((?:19|20)\d\d)(?!\d)",
        re.IGNORECASE),
     lambda m: (int(m[3]), MONTHS[m[2].lower()], int(m[1]))),
    ("yy-mm-dd", re.compile(r"(?<![\d-])([12]\d)-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?![\d-])"),
     lambda m: (2000 + int(m[1]), int(m[2]), int(m[3]))),
    ("yymmdd", re.compile(r"(?<!\d)([12]\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)"),
     lambda m: (2000 + int(m[1]), int(m[2]), int(m[3]))),
]

# Generator default stamps: docProps values a library writes by itself. They
# say nothing about when the deck was made.
def generator_default(core: dict) -> str | None:
    if core.get("modified") == "2013-01-27T09:15:58Z" or (
            core.get("lastModifiedBy") == "Steve Canny" and str(core.get("revision")) == "1"):
        return "python-pptx"
    return None


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE decks(
  sha TEXT PRIMARY KEY, name TEXT, bytes INTEGER, slide_count INTEGER,
  title TEXT, creator TEXT, last_modified_by TEXT, created TEXT, modified TEXT,
  revision TEXT, application TEXT, company TEXT, template TEXT, total_time_min INTEGER,
  embedded_fonts TEXT, embedded_fonts_skipped TEXT, has_macros INTEGER, description TEXT,
  last_printed TEXT, modified_local_date TEXT, generator_default TEXT, zip_date TEXT,
  name_date TEXT, name_date_text TEXT, name_date_how TEXT, name_date_file TEXT, name_dates TEXT,
  best_date TEXT, best_date_basis TEXT,
  author_is_owner INTEGER, n_files INTEGER, error TEXT);
CREATE TABLE deck_files(
  sha TEXT, path TEXT, name TEXT, location TEXT, size INTEGER, mtime TEXT, birthtime TEXT);
CREATE TABLE slides(
  id INTEGER PRIMARY KEY, deck_sha TEXT, idx INTEGER, part TEXT, hidden INTEGER,
  title TEXT, body TEXT, footer TEXT, notes TEXT, alt TEXT, charts TEXT, smartart TEXT, links TEXT,
  content_hash TEXT, norm_text_hash TEXT, dhash TEXT, flat INTEGER,
  layout_name TEXT, theme_name TEXT, approximate INTEGER, fonts_substituted INTEGER, dropped TEXT,
  thumb TEXT, full TEXT, w INTEGER, h INTEGER, media_count INTEGER);
CREATE TABLE versions(
  vid TEXT PRIMARY KEY, rep_slide INTEGER, title TEXT, n_instances INTEGER, n_decks INTEGER,
  first_date TEXT, last_date TEXT, norm_text_hash TEXT, dhash TEXT, flat INTEGER, n_designs INTEGER,
  has_notes INTEGER, all_hidden INTEGER, others_only INTEGER);
CREATE TABLE skipped_files(path TEXT, name TEXT, location TEXT, size INTEGER, reason TEXT);
CREATE TABLE media(vid TEXT, sha TEXT, bytes INTEGER, PRIMARY KEY(vid, sha));
CREATE INDEX media_sha ON media(sha);
CREATE INDEX slides_deck ON slides(deck_sha, idx);
CREATE INDEX slides_vid ON slides(content_hash);
CREATE INDEX slides_nt ON slides(norm_text_hash);
CREATE INDEX files_sha ON deck_files(sha);
CREATE VIRTUAL TABLE vfts USING fts5(vid UNINDEXED, title, body, notes, extra, decks,
  tokenize='unicode61 remove_diacritics 0');
CREATE VIRTUAL TABLE vtri USING fts5(vid UNINDEXED, title, body, notes, extra, decks, tokenize='trigram');
"""


def nfc(s):
    """macOS file names arrive decomposed (NFD); keyboards type composed (NFC)."""
    return unicodedata.normalize("NFC", s) if isinstance(s, str) else s


def date_in_name(name: str) -> tuple[str, str, str] | None:
    """(ISO date, matched text, pattern) for the first real date in a name."""
    for how, rx, ymd in NAME_PATTERNS:
        for m in rx.finditer(name):
            try:
                return dt.date(*ymd(m)).isoformat(), m[0].strip(" _.-"), how
            except (ValueError, KeyError):
                continue
    return None


def choose_name_date(names: list[str], modified_local: str | None) -> tuple[dict | None, list[dict]]:
    """Each distinct date found in the copies' file names is a candidate. With
    several, the one closest to the last-saved date is used (the earliest when
    there is no usable last save); all are kept so the page can show them."""
    found: dict[str, dict] = {}
    for n in sorted(set(names)):
        r = date_in_name(n)
        if r and r[0] not in found:
            found[r[0]] = {"date": r[0], "text": r[1], "how": r[2], "file": n}
    if not found:
        return None, []
    cands = sorted(found.values(), key=lambda c: c["date"])
    if len(cands) > 1 and modified_local:
        ref = dt.date.fromisoformat(modified_local)
        cands.sort(key=lambda c: (abs((dt.date.fromisoformat(c["date"]) - ref).days), c["date"]))
    return cands[0], sorted(found.values(), key=lambda c: c["date"])


def local_date(stamp: str | None) -> str | None:
    """dcterms:modified is UTC; the day it was saved is the Mac's local day."""
    if not stamp:
        return None
    try:
        t = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return stamp[:10] or None
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t.astimezone().date().isoformat()


def zip_entry_date(cas_path: Path) -> str | None:
    """Most common date stamped on the parts inside the package (local time,
    written by the saving app). Many writers leave 1980-01-01; those are ignored."""
    try:
        with zipfile.ZipFile(cas_path) as z:
            days = collections.Counter(
                dt.date(*i.date_time[:3]).isoformat() for i in z.infolist() if i.date_time[0] > 1980)
    except (OSError, zipfile.BadZipFile, ValueError):
        return None
    return days.most_common(1)[0][0] if days else None


def chart_text(charts: list[dict]) -> str:
    out = []
    for c in charts:
        if c.get("chartex"):
            out.extend(c.get("texts", []))
            continue
        if c.get("title"):
            out.append(c["title"])
        out.extend(c.get("axis_titles", []))
        for s in c.get("series", []):
            if s.get("name"):
                out.append(str(s["name"]))
            out.extend(s.get("categories", [])[:50])
    return "\n".join(out)


def build(data: Path, inventory_run: Path, db_path: Path, version: str) -> dict:
    tmp = db_path.with_suffix(".building")
    if tmp.exists():
        tmp.unlink()
    db = sqlite3.connect(tmp)
    db.executescript(SCHEMA)

    inv = [json.loads(l) for l in open(inventory_run / "inventory.jsonl")]
    files = collections.defaultdict(list)
    for r in inv:
        if r.get("status") == "in_scope":
            files[r["sha256"]].append(r)

    for r in inv:
        if r.get("status") == "skipped" and "online-only" not in (r.get("reason") or ""):
            db.execute("INSERT INTO skipped_files VALUES (?,?,?,?,?)",
                       (r["path"], nfc(r["name"]), r["location"], r.get("size"), r.get("reason")))
    summary = json.loads((inventory_run / "summary.json").read_text())
    online_only = sum(1 for r in inv if "online-only" in (r.get("reason") or ""))

    deck_best: dict[str, str | None] = {}
    deck_own: dict[str, bool] = {}
    deck_names: dict[str, str] = {}
    seen_extract: set[str] = set()
    extract_errors = 0
    for path in glob.glob(str(data / "extract" / "*.json")):
        d = json.loads(nfc(Path(path).read_text()))
        sha = d["file_sha256"]
        if sha not in files:
            continue
        seen_extract.add(sha)
        extract_errors += bool(d.get("error"))
        fl = files[sha]
        names = [nfc(f["name"]) for f in fl]
        stems = [os.path.splitext(n)[0] for n in names]
        disp = collections.Counter(stems).most_common(1)[0][0]
        deck_names[sha] = disp
        deck = d.get("deck") or {}
        core, app = deck.get("core", {}), deck.get("app", {})
        gen = generator_default(core)
        modified_local = None if gen else local_date(core.get("modified"))
        nd, all_nd = choose_name_date(stems, modified_local)
        zdate = zip_entry_date(data / "cas" / sha[:2] / f"{sha}.pptx")
        if nd:
            best = nd["date"]
            basis = f"date in file name ('{nd['text']}', read as {nd['how']})"
            if len(all_nd) > 1:
                basis += ("; copies' names disagree, the one closest to the last save was used" if modified_local
                          else "; copies' names disagree, the earliest was used (no usable last-saved date)")
        elif modified_local:
            best, basis = modified_local, "last saved (file metadata), as a local date"
        elif zdate:
            best = zdate
            basis = "date stamped inside the file package (weak evidence)"
            if gen:
                basis += f"; the last-saved stamp is the {gen} default and was ignored"
        else:
            best, basis = None, "no date evidence"
            if gen:
                basis += f" (the last-saved stamp is the {gen} default and was ignored)"
        deck_best[sha] = best
        who = " ".join(filter(None, [core.get("creator"), core.get("lastModifiedBy")])).lower()
        who_words = set(re.findall(r"[^\W_]+", who))
        squashed = "".join(re.findall(r"[^\W_]+", who))  # account names such as "adalovelace"
        own = (any(n in who_words for n in OWNER_NAMES)
               or (len(OWNER_NAMES) >= 2 and all(n in squashed for n in OWNER_NAMES)))
        deck_own[sha] = own
        tt = app.get("TotalTime")
        skipped_fonts = sorted({f.get("family") for f in deck.get("embedded_fonts_skipped") or [] if f.get("family")})
        db.execute(
            "INSERT INTO decks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sha, disp, deck.get("bytes"), deck.get("slide_count"), core.get("title"), core.get("creator"),
             core.get("lastModifiedBy"), core.get("created"), core.get("modified"), core.get("revision"),
             app.get("Application"), app.get("Company"), app.get("Template"),
             int(tt) if tt and tt.isdigit() else None, json.dumps(deck.get("embedded_fonts", [])),
             json.dumps(skipped_fonts), int(bool(deck.get("has_macros"))), core.get("description"),
             core.get("lastPrinted"), local_date(core.get("modified")), gen, zdate,
             nd and nd["date"], nd and nd["text"], nd and nd["how"], nd and nd["file"], json.dumps(all_nd),
             best, basis, int(own), len(fl), d.get("error")))
        for f in fl:
            db.execute("INSERT INTO deck_files VALUES (?,?,?,?,?,?,?)",
                       (sha, f["path"], nfc(f["name"]), f["location"], f.get("size"), f.get("mtime"), f.get("birthtime")))
        for s in d.get("slides", []):
            r = s.get("render", {})
            texts = s.get("texts") or []
            title = s.get("title")
            body = "\n".join(t for t in texts if t != title)
            dropped = r.get("dropped") or []
            db.execute(
                "INSERT INTO slides(deck_sha,idx,part,hidden,title,body,footer,notes,alt,charts,smartart,links,content_hash,"
                "norm_text_hash,dhash,flat,layout_name,theme_name,approximate,fonts_substituted,dropped,thumb,full,w,h,media_count)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sha, s["index"], s.get("part"), int(bool(s.get("hidden"))), title, body,
                 " | ".join(s.get("footers") or []), s.get("notes"),
                 "\n".join(s.get("alt_texts") or []), json.dumps(s.get("charts") or []),
                 "\n".join(t for sm in s.get("smartart") or [] for t in sm.get("texts", [])),
                 json.dumps(s.get("links") or []), s.get("content_hash") or f"nohash:{sha}:{s['index']}",
                 s.get("norm_text_hash"), r.get("dhash"), int(bool(r.get("uniform"))),
                 (s.get("layout") or {}).get("layout_name"), (s.get("layout") or {}).get("theme_name"),
                 int(any(not x.startswith("embedded font") for x in dropped)),
                 int(any(x.startswith("embedded font") for x in dropped)),
                 json.dumps(dropped), r.get("thumb"), r.get("full"), r.get("width"), r.get("height"),
                 len(s.get("media") or [])))
            for m in s.get("media") or []:
                if m.get("sha256"):
                    db.execute("INSERT OR IGNORE INTO media VALUES (?,?,?)",
                               (s.get("content_hash") or f"nohash:{sha}:{s['index']}", m["sha256"], m.get("bytes")))

    # Versions: identical slide content (derived from the content hash).
    rows = db.execute(
        "SELECT id, deck_sha, content_hash, title, body, notes, alt, charts, smartart, norm_text_hash, dhash, hidden,"
        " flat, footer FROM slides").fetchall()
    by_v = collections.defaultdict(list)
    for row in rows:
        by_v[row[2]].append(row)
    for vid, inst in by_v.items():
        decks = sorted({i[1] for i in inst})
        dates = sorted(x for x in (deck_best.get(s) for s in decks) if x)
        # Representative: the instance in the most recently dated deck.
        rep = max(inst, key=lambda i: (deck_best.get(i[1]) or "", -i[0]))
        notes = sorted({i[5] for i in inst if i[5]})
        db.execute("INSERT INTO versions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (vid, rep[0], rep[3], len(inst), len(decks), dates[0] if dates else None,
                    dates[-1] if dates else None, rep[9], rep[10], rep[12],
                    len({i[10] for i in inst if i[10]}),
                    int(bool(notes)), int(all(i[11] for i in inst)), int(not any(deck_own.get(s) for s in decks))))
        footers = "\n".join(sorted({i[13] for i in inst if i[13]}))
        extra = "\n".join(filter(None, [rep[6], chart_text(json.loads(rep[7])), rep[8], footers]))
        dnames = "\n".join(deck_names.get(s, "") for s in decks)
        db.execute("INSERT INTO vfts VALUES (?,?,?,?,?,?)",
                   (vid, rep[3] or "", rep[4] or "", "\n".join(notes), extra, dnames))
        db.execute("INSERT INTO vtri VALUES (?,?,?,?,?,?)",
                   (vid, rep[3] or "", rep[4] or "", "\n".join(notes), extra, dnames))

    missing_extract = sorted(set(files) - seen_extract)
    stats = {
        "decks": db.execute("SELECT count(*) FROM decks").fetchone()[0],
        "files": db.execute("SELECT count(*) FROM deck_files").fetchone()[0],
        "slide_instances": db.execute("SELECT count(*) FROM slides").fetchone()[0],
        "versions": db.execute("SELECT count(*) FROM versions").fetchone()[0],
        "texts": db.execute("SELECT count(DISTINCT norm_text_hash) FROM slides WHERE norm_text_hash IS NOT NULL").fetchone()[0],
        "inventory_run": inventory_run.name,
        "scope_since": summary.get("since") or "",
        "scope_roots": json.dumps(summary.get("roots") or [], ensure_ascii=False),
        "scope_excluded": json.dumps(summary.get("excluded") or [], ensure_ascii=False),
        "candidates": summary.get("candidates"),
        "online_only_skipped": online_only,
        "out_of_window": summary.get("by_status", {}).get("out_of_window", 0),
        "unreadable": db.execute("SELECT count(*) FROM skipped_files").fetchone()[0],
        "missing_extract": len(missing_extract),
        "extract_errors": extract_errors,
        "os_download_guard": summary.get("os_download_guard", ""),
        "built": time.strftime("%Y-%m-%d %H:%M"),
        "version": version,
    }
    # Language of each slide (inferred), then family suggestions (inferred)
    # and identical-looking copy sets (derived).
    import families
    import lang
    caps = None
    if (data / "captions" / "captions.jsonl").exists():
        try:
            import ai
            caps = ai.choose(data / "captions" / "captions.jsonl")
        except Exception as e:  # never stops the build: languages then rest on the text alone
            print(f"AI descriptions not read for languages: {e}")
    stats.update(lang.build(db, caps))
    stats.update({k: v for k, v in families.build(db).items() if not k.startswith("_")})
    for k, v in stats.items():
        db.execute("INSERT INTO meta VALUES (?,?)", (k, str(v)))
    db.commit()
    # Rollback-journal mode, so read-only opens work on any SQLite (Apple's will not
    # create the shared-memory file a read-only WAL open needs).
    db.execute("PRAGMA journal_mode=DELETE")
    db.close()
    for side in ("-wal", "-shm"):  # leftovers from the build and from readers of an older WAL-mode build
        for base in (tmp, db_path):
            f = Path(str(base) + side)
            if f.exists() and (side == "-shm" or f.stat().st_size == 0):
                f.unlink()
    os.replace(tmp, db_path)
    if missing_extract:
        n = len(missing_extract)
        print(f"WARNING: {n} in-scope {'deck has' if n == 1 else 'decks have'} no extractor output", flush=True)
    return stats


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--run", help="inventory run dir (default: latest)")
    a = ap.parse_args()
    data = Path(a.data).expanduser().absolute()
    run = Path(a.run) if a.run else max((data / "runs").glob("*-inventory"), key=lambda p: (p.stat().st_mtime, p.name))
    from version import VERSION
    (data / "db").mkdir(exist_ok=True)
    print(json.dumps(build(data, run, data / "db" / "atlas.sqlite", VERSION), indent=2))


if __name__ == "__main__":
    main()

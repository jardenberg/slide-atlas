"""AI descriptions and search by meaning (standard library only).

Descriptions are written by an AI model from each slide's picture, text and
speaker notes. A separate tool makes them, captions/caption.py, which sends
slides to the Claude API and appends its answers to captions/captions.jsonl in
the data folder. It runs only when you start it, and it costs money.

This module loads those descriptions into db/ai.sqlite next to the slide
database, so a rebuild of the archive never loses them, and stores one
embedding per described slide for search by meaning. Embeddings come from a
local model served by LM Studio (OpenAI-compatible server, 127.0.0.1:1234 by
default): bge-m3 by default, which reads Swedish and English. Search by meaning
sends nothing off this Mac.

  python3 -I atlas/ai.py             load the descriptions, then embed any that are
                                     new or changed if LM Studio answers
  python3 -I atlas/ai.py --no-embed  load the descriptions only

Which description a slide shows: Claude Sonnet 5.5 with prompt p2n (deck name
withheld) where there is one, otherwise p2.
"""
from __future__ import annotations

import argparse
import array
import hashlib
import json
import math
import operator
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import settings  # noqa: E402

# (model, prompt) in order of preference.
PREFER = [("claude-sonnet-5-5", "p2n"), ("claude-sonnet-5-5", "p2")]
MODEL_NAMES = {"claude-sonnet-5-5": "Claude Sonnet 5.5", "claude-haiku-5-5": "Claude Haiku 5.5"}
PROMPT_NOTES = {"p2": "with the deck's file name", "p2n": "without the deck's file name"}
BODY_CHARS = 400
FIELDS = ("caption", "message", "visual", "kind", "topics", "names", "language", "unclear")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS captions(vid TEXT PRIMARY KEY, model TEXT, prompt TEXT, at TEXT, caption TEXT,
  message TEXT, visual TEXT, kind TEXT, topics TEXT, names TEXT, language TEXT, unclear TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS cfts USING fts5(vid UNINDEXED, caption, visual, topics, names,
  tokenize='unicode61 remove_diacritics 0');
CREATE TABLE IF NOT EXISTS emb(vid TEXT PRIMARY KEY, model TEXT, text_sha TEXT, dim INTEGER, vec BLOB);
"""


def db_path(data: Path | None = None) -> Path:
    return (data or settings.DATA) / "db" / "ai.sqlite"


def model_name(model: str | None) -> str:
    return MODEL_NAMES.get(model or "", model or "an AI model")


# ---------------------------------------------------------------------------
# LM Studio
# ---------------------------------------------------------------------------

class Unavailable(Exception):
    """LM Studio did not answer, or the embedding model is not there."""


def embed(texts: list[str], timeout: float = 120) -> list[array.array]:
    """Unit-length float32 vectors for the texts, from LM Studio."""
    body = json.dumps({"model": settings.EMBED_MODEL, "input": texts}).encode()
    req = urllib.request.Request(settings.LMSTUDIO.rstrip("/") + "/v1/embeddings", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)["data"]
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode("utf-8", "replace")
        raise Unavailable(f"LM Studio answered {e.code}: {detail}") from None
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise Unavailable(f"LM Studio did not answer at {settings.LMSTUDIO} ({getattr(e, 'reason', e)})") from None
    except (ValueError, KeyError) as e:
        raise Unavailable(f"LM Studio sent something unexpected ({e})") from None
    out = []
    for d in sorted(data, key=lambda d: d["index"]):
        v = d["embedding"]
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append(array.array("f", (x / n for x in v)))
    return out


# ---------------------------------------------------------------------------
# Loading descriptions and embeddings
# ---------------------------------------------------------------------------

def choose(jsonl: Path) -> dict[str, dict]:
    """The description to show for each slide, by the preference order."""
    rank = {k: i for i, k in enumerate(PREFER)}
    best: dict[str, tuple] = {}
    with open(jsonl, encoding="utf-8") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            k = (e.get("model"), e.get("prompt"))
            o = e.get("output")
            if k not in rank or not isinstance(o, dict) or not o.get("caption"):
                continue
            # Lower rank wins; within a rank, the latest answer wins.
            cur = best.get(e["vid"])
            if cur is None or rank[k] < cur[0] or (rank[k] == cur[0] and (e.get("at") or "") >= cur[1]):
                best[e["vid"]] = (rank[k], e.get("at") or "", e)
    return {v: t[2] for v, t in best.items()}


def embed_text(c: dict, title: str, body: str) -> str:
    topics = ", ".join(json.loads(c["topics"] or "[]"))
    names = ", ".join(json.loads(c["names"] or "[]"))
    slide = " ".join(f"{title or ''} {(body or '')[:BODY_CHARS]}".split())
    return (f"{c['caption']} {c['message'] or ''} {c['visual'] or ''} Topics: {topics}."
            + (f" Names: {names}." if names else "") + (f" Slide text: {slide}" if slide else ""))


def load(data: Path, embed_now: bool = True, quiet: bool = False) -> dict:
    say = (lambda *a: None) if quiet else (lambda *a: print(*a, flush=True))
    src = data / "captions" / "captions.jsonl"
    atlas = data / "db" / "atlas.sqlite"
    out = {"captions": 0, "embedded": 0, "to_embed": 0, "error": None}
    if not src.exists():
        say(f"No descriptions yet ({src} does not exist).")
        return out
    chosen = choose(src)
    path = db_path(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    try:
        db.executescript(SCHEMA)
        with db:
            db.execute("DELETE FROM captions")
            db.execute("DELETE FROM cfts")
            for vid, e in chosen.items():
                o = e["output"]
                row = [vid, e["model"], e["prompt"], e.get("at")]
                for k in FIELDS:
                    x = o.get(k)
                    row.append(json.dumps(x, ensure_ascii=False) if isinstance(x, list) else (x or ""))
                db.execute("INSERT INTO captions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", row)
                db.execute("INSERT INTO cfts VALUES (?,?,?,?,?)",
                           (vid, f"{o.get('caption', '')} {o.get('message', '')}", o.get("visual", ""),
                            " ; ".join(o.get("topics") or []), " ; ".join(o.get("names") or [])))
            db.execute("DELETE FROM emb WHERE vid NOT IN (SELECT vid FROM captions)")
            db.execute("INSERT OR REPLACE INTO meta VALUES ('loaded', ?)", (time.strftime("%Y-%m-%d %H:%M"),))
        out["captions"] = len(chosen)
        say(f"Descriptions: {len(chosen)} slides.")
        if not embed_now:
            return out
        texts = {}
        if atlas.exists():
            a = sqlite3.connect(atlas.absolute().as_uri() + "?mode=ro", uri=True)
            slide = {r[0]: (r[1], r[2]) for r in a.execute(
                "SELECT v.vid, s.title, s.body FROM versions v JOIN slides s ON s.id = v.rep_slide")}
            a.close()
        else:
            slide = {}
        db.row_factory = sqlite3.Row
        for c in db.execute("SELECT * FROM captions"):
            t = embed_text(dict(c), *slide.get(c["vid"], ("", "")))
            texts[c["vid"]] = (t, hashlib.sha256((settings.EMBED_MODEL + "\n" + t).encode()).hexdigest())
        have = {r[0]: r[1] for r in db.execute("SELECT vid, text_sha FROM emb")}
        todo = [v for v, (_, sha) in texts.items() if have.get(v) != sha]
        out["to_embed"] = len(todo)
        if not todo:
            say("Embeddings: all up to date.")
            return out
        say(f"Embedding {len(todo)} descriptions with {settings.EMBED_MODEL} in LM Studio…")
        t0 = time.time()
        for i in range(0, len(todo), 32):
            part = todo[i:i + 32]
            vecs = embed([texts[v][0] for v in part])
            with db:
                db.executemany("INSERT OR REPLACE INTO emb VALUES (?,?,?,?,?)",
                               [(v, settings.EMBED_MODEL, texts[v][1], len(x), x.tobytes()) for v, x in zip(part, vecs)])
            out["embedded"] += len(part)
            if (i // 32) % 20 == 19:
                say(f"  {out['embedded']} of {len(todo)} ({time.time() - t0:.0f} s)")
        with db:
            db.execute("INSERT OR REPLACE INTO meta VALUES ('embed_model', ?)", (settings.EMBED_MODEL,))
        say(f"Embeddings: {out['embedded']} done in {time.time() - t0:.0f} s.")
    except Unavailable as e:
        out["error"] = str(e)
        say(f"Search by meaning not updated: {e}. Start LM Studio and run this again: python3 -I atlas/ai.py")
    finally:
        db.close()
    return out


# ---------------------------------------------------------------------------
# Search by meaning (used by the web app)
# ---------------------------------------------------------------------------

_LOCK = threading.Lock()
_CACHE: dict = {"key": None, "vids": [], "vecs": [], "model": None}
_dot = getattr(math, "sumprod", None) or (lambda a, b: sum(map(operator.mul, a, b)))


def vectors(data: Path | None = None) -> tuple[list[str], list[array.array], str | None]:
    """All stored embeddings, kept in memory until ai.sqlite changes."""
    p = db_path(data)
    try:
        st = p.stat()
    except OSError:
        return [], [], None
    key = (st.st_mtime_ns, st.st_size)
    with _LOCK:
        if _CACHE["key"] != key:
            db = sqlite3.connect(p.absolute().as_uri() + "?mode=ro", uri=True)
            try:
                rows = db.execute("SELECT vid, model, vec FROM emb ORDER BY vid").fetchall()
            except sqlite3.OperationalError:
                rows = []
            finally:
                db.close()
            vecs = []
            for _, _, b in rows:
                a = array.array("f")
                a.frombytes(b)
                vecs.append(a)
            _CACHE.update(key=key, vids=[r[0] for r in rows], vecs=vecs,
                          model=rows[0][1] if rows else None)
        return _CACHE["vids"], _CACHE["vecs"], _CACHE["model"]


def rank(q, data: Path | None = None) -> list[tuple[float, str]]:
    """Every embedded slide with its closeness to q (cosine), closest first."""
    vids, vecs, _ = vectors(data)
    return sorted(((_dot(q, v), vid) for vid, v in zip(vids, vecs)), reverse=True)


def vector_of(vid: str, data: Path | None = None):
    vids, vecs, _ = vectors(data)
    try:
        return vecs[vids.index(vid)]
    except ValueError:
        return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", help="data folder (default: SLIDE_ATLAS_DATA)")
    ap.add_argument("--no-embed", action="store_true", help="load the descriptions only")
    a = ap.parse_args()
    data = Path(a.data).expanduser().absolute() if a.data else settings.DATA
    load(data, embed_now=not a.no_embed)


if __name__ == "__main__":
    main()

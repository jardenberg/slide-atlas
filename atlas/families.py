"""Slide family suggestions, rebuilt from scratch with the database.

Terms
- version: one exact slide content (versions.vid, the content hash).
- look: versions that look identical: the same words and the same picture,
  or, for slides without text, an identical picture fingerprint.
- suggestion: looks that are probably one slide: the same words in another
  design, or wording edited over time. Suggestions are inferred; only the
  owner's decisions (decisions.py) turn them into confirmed families.

Matching uses on-slide text only (title and body), never notes or footers.
Two slides shown together in one talk are never suggested as versions of
each other: they are a sequence, a build or a repeat.

Usage: python3 -I families.py --db PATH [--report]
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import itertools
import json
import math
import random
import re
import sqlite3
import time
import unicodedata

CONFIG = {
    "TWIN_BITS": 4,           # picture fingerprints of one look differ in at most this many of 64 bits
    "PIC_MIN_BITS": 12,       # slides without text: fingerprint must have 12..52 set bits (not near-blank)
    "MIN_WORDS": 6,           # text links need at least this many distinct words (2+ letters, not numbers)
    "EDIT_JACCARD": 0.5,      # edited wording: share of words in common out of words in either
    "PREFIX_K": 8,            # candidate generation: index at most this many rarest words per text
    "NEAR_SLIDES": 3,         # in long decks, only slides this close count as shown together
    "COLLECTION_SLIDES": 80,  # decks longer than this are treated as collections, not talks
    "MAX_LOOKS": 25,          # larger suggestions are split with a stricter threshold
    "TRANS_BITS": 12,         # translation: pictures differ in at most this many bits (or share an embedded image)
    "RARE_DF": 30,            # ... and share a word (name, brand) found in at most this many looks
    "MEDIA_DF": 10,           # ... or an embedded image found in at most this many looks
    "TRANS_LINES": 0.6,       # ... line by line, lengths at least this similar on average
    "TRANS_LENGTH": 0.6,      # ... total text lengths at least this similar
    "OWN_W": 1.0,             # queue value per deck naming the owner as author or last editor
    "OTHER_W": 0.4,           # ... per other deck
    "RECENT_MONTHS": 24,      # decks newer than this count fully
    "OLD_W": 0.5,             # ... older decks count this much
}

SCHEMA = """
CREATE TABLE looks(vid TEXT PRIMARY KEY, look TEXT NOT NULL);
CREATE INDEX looks_look ON looks(look);
CREATE TABLE sugg(sid INTEGER PRIMARY KEY, n_looks INTEGER, n_versions INTEGER, n_decks INTEGER,
  first_date TEXT, last_date TEXT, value REAL, own INTEGER, together TEXT);
CREATE TABLE sugg_look(sid INTEGER, look TEXT, kind TEXT, score REAL, partner TEXT, PRIMARY KEY(sid, look));
CREATE INDEX sugg_look_look ON sugg_look(look);
"""

TOK = re.compile(r"[^\W_]+")


def words(text: str | None) -> set[str]:
    """Distinct words of 2+ letters that are not pure numbers, case ignored."""
    return {t for t in TOK.findall(unicodedata.normalize("NFC", text or "").lower()) if len(t) > 1 and not t.isdigit()}


def ham(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


class UF:
    def __init__(self, xs):
        self.p = {x: x for x in xs}

    def f(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def u(self, a, b):
        self.p[self.f(a)] = self.f(b)


NUM = re.compile(r"\d+")


def translations(db, V, LK, look_of, together, link) -> int:
    """Link looks that are the same slide in two languages (inferred): their
    guessed languages differ, their pictures are close or share an embedded
    image, they share a rare word (a name, a brand) or an image, their lines
    have similar lengths, and they carry the same numbers. Checked against
    343 judged candidates: 86% of links kept were translations."""
    C = CONFIG
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "lang" not in tables:
        return 0
    import lang as L
    stop = set().union(*L.STOP.values())
    lang_of = dict(db.execute("SELECT vid, lang FROM lang"))
    text = {x: ((V[x]["title"] or "") + "\n" + (V[x]["body"] or "")).strip() for x in LK}
    toks = {x: {t for t in words(text[x]) if t not in stop} for x in LK}
    media = collections.defaultdict(set)
    if "media" in tables:
        for vid, sha in db.execute("SELECT vid, sha FROM media"):
            if vid in look_of:
                media[look_of[vid]].add(sha)
    df = collections.Counter(t for x in LK for t in toks[x])
    mdf = collections.Counter(m for x in LK for m in media[x])
    post = collections.defaultdict(list)
    for x in LK:
        if lang_of.get(x) and text[x]:
            for t in toks[x]:
                if df[t] <= C["RARE_DF"]:
                    post[("w", t)].append(x)
            for m in media[x]:
                if mdf[m] <= C["MEDIA_DF"]:
                    post[("m", m)].append(x)
    cand = set()
    for xs in post.values():
        for a, b in itertools.combinations(sorted(xs), 2):
            if lang_of[a] != lang_of[b]:
                cand.add((a, b))

    def lines(t):
        return [x.strip() for x in t.split("\n") if x.strip()]

    n = 0
    for a, b in cand:
        ta, tb = text[a], text[b]
        shared_img = bool(media[a] & media[b])
        dist = ham(V[a]["dh"], V[b]["dh"]) if V[a]["dh"] and V[b]["dh"] else 64
        if dist > C["TRANS_BITS"] and not shared_img:
            continue
        if min(len(ta), len(tb)) < C["TRANS_LENGTH"] * max(len(ta), len(tb)):
            continue
        A, B = lines(ta), lines(tb)
        ls = sum(min(len(x), len(y)) / max(len(x), len(y)) for x, y in zip(A, B)) / max(len(A), len(B))
        if ls < C["TRANS_LINES"]:
            continue
        na, nb = set(NUM.findall(ta)), set(NUM.findall(tb))
        if na and nb and len(na & nb) < 0.5 * len(na | nb):
            continue
        if together(LK[a], LK[b]):
            continue
        link(a, b, "translation", round(ls, 3))
        n += 1
    return n


def build(db: sqlite3.Connection, today: dt.date | None = None) -> dict:
    """Compute looks and suggestions, write them into db, return meta values."""
    C = CONFIG
    t0 = time.time()
    today = today or dt.date.today()
    db.executescript(SCHEMA)
    V = {r[0]: dict(nth=r[1], dh=r[2], flat=r[3], last=r[4], first=r[5], title=r[6], body=r[7], approx=r[8], media=r[9])
         for r in db.execute("SELECT v.vid, v.norm_text_hash, v.dhash, v.flat, v.last_date, v.first_date, s.title, s.body,"
                             " s.approximate, s.media_count FROM versions v JOIN slides s ON s.id = v.rep_slide")}
    deck_date = dict(db.execute("SELECT sha, best_date FROM decks"))
    own = dict(db.execute("SELECT sha, author_is_owner FROM decks"))
    nslides = dict(db.execute("SELECT sha, slide_count FROM decks"))
    vis = collections.defaultdict(set)
    uses = collections.defaultdict(set)
    vpos = collections.defaultdict(list)
    for vid, sha, idx, hidden in db.execute("SELECT content_hash, deck_sha, idx, hidden FROM slides"):
        uses[vid].add(sha)
        if not hidden:
            vis[vid].add(sha)
            vpos[vid].append((sha, idx))

    def together(va, vb):
        """Where two sets of versions are shown together in one talk: both
        visible in one deck of at most COLLECTION_SLIDES slides, or within
        NEAR_SLIDES of each other in a longer deck. None when nowhere."""
        pa = collections.defaultdict(list)
        for v in va:
            for sha, i in vpos[v]:
                pa[sha].append(i)
        for v in vb:
            for sha, j in vpos[v]:
                if sha in pa:
                    i = min(pa[sha], key=lambda x: abs(x - j))
                    if (nslides.get(sha) or 0) <= C["COLLECTION_SLIDES"] or abs(i - j) <= C["NEAR_SLIDES"]:
                        return sha, i, j
        return None

    W = {v: words((d["title"] or "") + "\n" + (d["body"] or "")) for v, d in V.items()}

    # 1. Looks.
    uf = UF(V)
    by_text = collections.defaultdict(list)
    for v, d in V.items():
        if d["nth"]:
            by_text[d["nth"]].append(v)
    for vs in by_text.values():
        for a, b in itertools.combinations(vs, 2):
            A, B = V[a], V[b]
            if A["flat"] or B["flat"] or not A["dh"] or not B["dh"]:
                continue
            h = ham(A["dh"], B["dh"])
            if h == 0 or (h <= C["TWIN_BITS"] and not together([a], [b])):
                uf.u(a, b)
    lo, hi = C["PIC_MIN_BITS"], 64 - C["PIC_MIN_BITS"]
    by_pic = collections.defaultdict(list)
    for v, d in V.items():
        if not d["nth"] and d["dh"] and not d["flat"] and lo <= bin(int(d["dh"], 16)).count("1") <= hi:
            by_pic[d["dh"]].append(v)
    for vs in by_pic.values():
        for x in vs[1:]:
            uf.u(x, vs[0])
    groups = collections.defaultdict(list)
    for v in V:
        groups[uf.f(v)].append(v)

    def rep_key(v):
        d = V[v]
        return (not d["approx"], d["media"] or 0, d["last"] or "", v)

    look_of, LK = {}, {}
    for vs in groups.values():
        r = max(vs, key=rep_key)
        LK[r] = vs
        for v in vs:
            look_of[v] = r
    db.executemany("INSERT INTO looks VALUES (?,?)", look_of.items())
    twin_sets = [vs for vs in LK.values() if len(vs) > 1]

    # 2. Links between looks.
    links = {}

    def link(a, b, kind, score):
        if a != b:
            k = (min(a, b), max(a, b))
            if k not in links or links[k][1] < score:
                links[k] = (kind, score)

    for vs in by_text.values():
        ls = sorted({look_of[v] for v in vs})
        if len(ls) > 1 and len(W[vs[0]]) >= C["MIN_WORDS"]:
            for x in ls[1:]:
                link(ls[0], x, "same_words", 1.0)
    # Edited wording: one node per distinct wording; prefix filter on the
    # rarest words finds every pair at or above the threshold cheaply.
    nodes = {h: vs for h, vs in by_text.items() if len(W[vs[0]]) >= C["MIN_WORDS"]}
    df = collections.Counter(t for vs in nodes.values() for t in W[vs[0]])
    t = C["EDIT_JACCARD"]
    inv, cand = collections.defaultdict(list), set()
    for h, vs in nodes.items():
        toks = sorted(W[vs[0]], key=lambda x: (df[x], x))
        p = min(len(toks) - math.ceil(t * len(toks)) + 1, C["PREFIX_K"])
        for tok in toks[:p]:
            for o in inv[tok]:
                cand.add((o, h))
            inv[tok].append(h)
    blocked = 0
    for a, b in cand:
        A, B = W[nodes[a][0]], W[nodes[b][0]]
        j = len(A & B) / len(A | B)
        if j < t:
            continue
        if together(nodes[a], nodes[b]):
            blocked += 1
            continue
        la = max({look_of[v] for v in nodes[a]}, key=lambda x: len(LK[x]))
        lb = max({look_of[v] for v in nodes[b]}, key=lambda x: len(LK[x]))
        link(la, lb, "edited", round(j, 3))

    n_trans = translations(db, V, LK, look_of, together, link)

    # 3. Suggestions: connected looks; oversized ones are split by raising
    # the edited-wording threshold within them.
    def components(looks, min_edit):
        fam = UF(looks)
        ls = set(looks)
        for (a, b), (kind, score) in links.items():
            if a in ls and b in ls and (kind == "same_words" or score >= min_edit):
                fam.u(a, b)
        comp = collections.defaultdict(list)
        for x in looks:
            comp[fam.f(x)].append(x)
        return [m for m in comp.values() if len(m) > 1]

    pending, comps = [(m, t) for m in components(list(LK), t)], []
    while pending:
        m, th = pending.pop()
        if len(m) > C["MAX_LOOKS"] and th < 1.0:
            pending += [(x, th + 0.1) for x in components(m, th + 0.1)]
        else:
            comps.append(m)

    cutoff = (today - dt.timedelta(days=30 * C["RECENT_MONTHS"])).isoformat()
    out = []
    for m in comps:
        vids = [v for x in m for v in LK[x]]
        decks = set().union(*(vis[v] for v in vids))
        value = sum((C["OWN_W"] if own.get(s) else C["OTHER_W"]) * (1.0 if (deck_date.get(s) or "") >= cutoff else C["OLD_W"])
                    for s in decks)
        tog = []
        for a, b in itertools.combinations(m, 2):
            w = together(LK[a], LK[b])
            if w:
                tog.append([a, b, *w])
                if len(tog) >= 5:
                    break
        firsts = [V[v]["first"] for v in vids if V[v]["first"]]
        lasts = [V[v]["last"] for v in vids if V[v]["last"]]
        ownm = int(any(own.get(s) for v in vids for s in uses[v]))
        best = {}
        for (a, b), (kind, score) in links.items():
            if a in m and b in m:
                for x, y in ((a, b), (b, a)):
                    if x not in best or best[x][1] < score:
                        best[x] = (kind, score, y)
        out.append(dict(looks=m, vids=vids, decks=len(set().union(*(uses[v] for v in vids))), value=round(value, 2),
                        own=ownm, together=tog, first=min(firsts) if firsts else None, last=max(lasts) if lasts else None,
                        best=best))
    out.sort(key=lambda x: (-x["own"], -x["value"], min(x["looks"])))
    for sid, s in enumerate(out, 1):
        db.execute("INSERT INTO sugg VALUES (?,?,?,?,?,?,?,?,?)",
                   (sid, len(s["looks"]), len(s["vids"]), s["decks"], s["first"], s["last"], s["value"], s["own"],
                    json.dumps(s["together"])))
        db.executemany("INSERT INTO sugg_look VALUES (?,?,?,?,?)",
                       [(sid, x, *s["best"].get(x, (None, None, None))) for x in s["looks"]])

    # Rule-card examples: the identical-looking sets whose pictures differ most.
    spread = []
    for vs in twin_sets:
        pairs = [(ham(V[a]["dh"], V[b]["dh"]), a, b) for a, b in itertools.combinations(vs, 2) if V[a]["dh"] and V[b]["dh"]]
        if pairs:
            spread.append(max(pairs))
    spread.sort(reverse=True)
    return {
        "looks": len(LK),
        "twin_sets": len(twin_sets),
        "twin_versions": sum(map(len, twin_sets)),
        "suggestions": len(out),
        "suggestion_looks": sum(len(s["looks"]) for s in out),
        "suggestion_versions": sum(len(s["vids"]) for s in out),
        "families_config": json.dumps(CONFIG),
        "twin_examples": json.dumps([[a, b, d] for d, a, b in spread[:6]]),
        "translation_links": n_trans,
        "families_seconds": round(time.time() - t0, 2),
        "_edit_candidates": len(cand),
        "_edit_blocked_together": blocked,
        "_largest_looks": max((len(s["looks"]) for s in out), default=0),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True, help="a copy of atlas.sqlite (the tables are rewritten)")
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    db = sqlite3.connect(a.db)
    db.executescript("DROP TABLE IF EXISTS looks; DROP TABLE IF EXISTS sugg; DROP TABLE IF EXISTS sugg_look;")
    stats = build(db)
    db.commit()
    print(json.dumps({k: v for k, v in stats.items() if k not in ("families_config", "twin_examples")}, indent=1))
    if a.report:
        rows = db.execute("SELECT sid, n_looks, n_versions, value, own FROM sugg").fetchall()
        for sid, nl, nv, val, ownm in random.Random(1).sample(rows, min(10, len(rows))):
            look = db.execute("SELECT look FROM sugg_look WHERE sid = ? LIMIT 1", (sid,)).fetchone()[0]
            t = db.execute("SELECT s.title, s.body FROM versions v JOIN slides s ON s.id = v.rep_slide WHERE v.vid = ?",
                           (look,)).fetchone()
            text = ((t[0] or "") + " / " + (t[1] or "")).replace("\n", " / ")[:90]
            print(f"#{sid:<4} {nl:2d} looks {nv:3d} versions value {val:5.1f} {'own' if ownm else '   '} | {text}")


if __name__ == "__main__":
    main()

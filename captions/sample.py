"""Pick a varied sample of slides for a caption pilot (stdlib only).

python3 -I captions/sample.py [N] > sample.json

Mostly your own decks (as the Review answers and estimates say), some of
everyone else's; image slides with little text, text-heavy slides, slides
with long speaker notes; Swedish and English; spread over the years. At most
two slides per deck. The pick is fixed: the same archive gives the same sample.
"""
import collections
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP / "atlas"))
import decisions as D  # noqa: E402

DATA = Path(os.environ.get("SLIDE_ATLAS_DATA", Path.home() / ".local/share/slide-atlas/data")).expanduser()
N = int(sys.argv[1]) if len(sys.argv) > 1 else 50

c = sqlite3.connect(f"file:{DATA / 'db' / 'atlas.sqlite'}?mode=ro", uri=True)
c.row_factory = sqlite3.Row
m = D.Model(D.load(DATA / "decisions.jsonl"), D.Index(c))
lang = dict(c.execute("SELECT vid, lang FROM lang"))

rows = c.execute("""SELECT v.vid, v.first_date, v.last_date, s.deck_sha, s.idx, s.title, s.body, s.notes, s.alt,
                           s.full, s.media_count, s.hidden, d.name AS deck
                    FROM versions v JOIN slides s ON s.id = v.rep_slide JOIN decks d ON d.sha = s.deck_sha""").fetchall()


def size(r):
    return len((r["title"] or "") + (r["body"] or ""))


def key(r):
    return hashlib.sha256(("pilot:" + r["vid"]).encode()).hexdigest()


pool = [r for r in rows if not r["hidden"] and r["full"] and (DATA / r["full"]).exists()]
own = lambda r: m.owner.get(r["deck_sha"], ("unsure", ""))[0] in ("mine", "mixed")
BUCKETS = [  # (name, share of N, test)
    ("own, picture, little text", 0.26, lambda r: own(r) and size(r) < 30),
    ("own, text-heavy", 0.18, lambda r: own(r) and size(r) > 350),
    ("own, long speaker notes", 0.12, lambda r: own(r) and len(r["notes"] or "") > 300),
    ("own, Swedish", 0.14, lambda r: own(r) and lang.get(r["vid"]) == "sv"),
    ("own, other", 0.14, lambda r: own(r)),
    ("someone else's", 0.16, lambda r: not own(r)),
]
picked, per_deck = [], collections.Counter()
for name, share, test in BUCKETS:
    want = round(N * share) if name != BUCKETS[-1][0] else N - len(picked)
    by_year = collections.defaultdict(list)
    for r in sorted((r for r in pool if test(r)), key=key):
        by_year[(r["first_date"] or "????")[:4]].append(r)
    got, years = 0, sorted(by_year)
    while got < want and any(by_year.values()):
        for y in years:  # one per year in turn, so the years spread
            while by_year[y]:
                r = by_year[y].pop(0)
                if r["vid"] not in {p["vid"] for p in picked} and per_deck[r["deck_sha"]] < 2:
                    picked.append({"vid": r["vid"], "bucket": name, "deck_sha": r["deck_sha"], "deck": r["deck"],
                                   "slide": r["idx"], "date": r["first_date"], "last_date": r["last_date"],
                                   "owner": m.owner.get(r["deck_sha"], ("unsure", ""))[0], "lang": lang.get(r["vid"]),
                                   "title": r["title"] or "", "body": r["body"] or "", "notes": r["notes"] or "",
                                   "alt": r["alt"] or "", "image": r["full"], "media": r["media_count"]})
                    per_deck[r["deck_sha"]] += 1
                    got += 1
                    break
            if got >= want:
                break
if N == 0:  # every slide, your own decks first, newest first
    picked = []
    for r in sorted((r for r in rows if r["full"] and (DATA / r["full"]).exists()),
                    key=lambda r: (not own(r), [-ord(ch) for ch in (r["last_date"] or "")])):
        picked.append({"vid": r["vid"], "bucket": "all", "deck_sha": r["deck_sha"], "deck": r["deck"], "slide": r["idx"],
                       "date": r["first_date"], "last_date": r["last_date"], "owner": m.owner.get(r["deck_sha"], ("unsure", ""))[0],
                       "lang": lang.get(r["vid"]), "title": r["title"] or "", "body": r["body"] or "", "notes": r["notes"] or "",
                       "alt": r["alt"] or "", "image": r["full"], "media": r["media_count"]})
    N = len(picked)
json.dump(picked[:N], sys.stdout, ensure_ascii=False, indent=1)
print(file=sys.stderr)
print(len(picked[:N]), "slides:", dict(collections.Counter(p["bucket"] for p in picked[:N])), file=sys.stderr)
print("years:", dict(sorted(collections.Counter((p["date"] or "????")[:4] for p in picked[:N]).items())), file=sys.stderr)
print("languages:", dict(collections.Counter(p["lang"] for p in picked[:N])), file=sys.stderr)

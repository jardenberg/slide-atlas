"""Check a caption run (stdlib only).

python3 -I captions/check.py ITEMS [MODEL] [PROMPT] [LEAKS.json]

Coverage: does every slide have a caption from MODEL with PROMPT? Which failed?
Names: every name in a caption that appears in the deck name but nowhere in the
slide's own title, text, alt text or notes (the error prompt p2 forbids).
Shape: kinds, languages, empty fields, output lengths, cost.
"""
import collections
import json
import os
import re
import sys
from pathlib import Path

DATA = Path(os.environ.get("SLIDE_ATLAS_DATA", Path.home() / ".local/share/slide-atlas/data")).expanduser()
items = {s["vid"]: s for s in json.load(open(sys.argv[1], encoding="utf-8"))}
MODEL = sys.argv[2] if len(sys.argv) > 2 else "claude-sonnet-5-5"
PROMPT = sys.argv[3] if len(sys.argv) > 3 else "p2"

best, fails = {}, collections.defaultdict(list)
for line in (DATA / "captions" / "captions.jsonl").read_text(encoding="utf-8").splitlines():
    try:
        e = json.loads(line)
    except ValueError:
        continue
    if e.get("model") != MODEL or e.get("prompt") != PROMPT or e.get("vid") not in items:
        continue
    if e.get("output"):
        best[e["vid"]] = e
    else:
        fails[e["vid"]].append(e.get("error") or e.get("stop") or "refused")

missing = [v for v in items if v not in best]
print(f"{MODEL} {PROMPT}: {len(best)} of {len(items)} slides captioned; {len(missing)} without "
      f"({sum(1 for v in missing if v in fails)} failed, {sum(1 for v in missing if v not in fails)} not yet sent)")
why = collections.Counter(f[-1].split(":")[0] for v, f in fails.items() if v in missing)
if why:
    print("  why:", dict(why))

fold = lambda t: re.sub(r"[^0-9a-zåäöéü]+", " ", (t or "").lower())
leaks = []
for v, e in best.items():
    s = items[v]
    own = fold(" ".join([s["title"], s["body"], s["alt"], s["notes"]]))
    deck = fold(s["deck"])
    o = e["output"]
    for n in o.get("names", []):
        k = fold(n).strip()
        if len(k) >= 3 and f" {k} " in f" {deck} " and f" {k} " not in f" {own} ":
            seen = f" {k} " in f" {fold(o.get('visual', ''))} "
            leaks.append((s["deck"][:45], n, "logo described" if seen else "no visible source", v))
seen = [l for l in leaks if l[2] == "logo described"]
bare = [l for l in leaks if l[2] != "logo described"]
print(f"names found only in the deck name: {len(leaks)} on {len({l[0] for l in leaks})} decks; "
      f"{len(seen)} where the caption describes it as visible (a logo or wordmark), "
      f"{len(bare)} with no visible source (likely taken from the deck name)")
for d, n, f, v in bare[:20]:
    print(f"  {d} | {n} | {v[:12]}")
if len(sys.argv) > 4:
    json.dump([{"deck": d, "name": n, "why": f, "vid": v} for d, n, f, v in leaks], open(sys.argv[4], "w"), ensure_ascii=False, indent=1)

out = [e["output"] for e in best.values()]
print("kinds:", dict(collections.Counter(o["kind"] for o in out).most_common()))
print("languages:", dict(collections.Counter(o["language"] for o in out).most_common()))
print("empty caption:", sum(1 for o in out if not o["caption"].strip()), "| no topics:", sum(1 for o in out if not o["topics"]),
      "| with 'unclear':", sum(1 for o in out if o["unclear"].strip()))
tok = [e["usage"]["output"] for e in best.values()]
if tok:
    print(f"output tokens: mean {sum(tok) / len(tok):.0f}, max {max(tok)}; hit max_tokens: "
          f"{sum(1 for f in fails.values() if any('max_tokens' in x for x in f))}")
print(f"cost of these captions: ${sum(e.get('cost_usd', 0) for e in best.values()):.2f}")

"""Unblind the A/B/C judge results and tally per model. Usage: python3 -I unblind_tri.py RESULT.json"""
import collections
import json
import os
import statistics
import sys
from pathlib import Path

DATA = Path(os.environ.get("SLIDE_ATLAS_DATA", Path.home() / ".local/share/slide-atlas/data")).expanduser()
key = json.load(open(DATA / "captions/pilot/tri-key.json"))
raw = json.load(open(sys.argv[1]))
res = raw.get("result", raw) if isinstance(raw, dict) else raw
sample = {s["vid"]: s for s in json.load(open(DATA / "captions/pilot/sample.json"))}
short = {"claude-sonnet-5-5": "Sonnet 5.5", "lmstudio:google/gemma-4-26b-a4b": "Gemma 4 26B", "lmstudio:qwen/qwen3.8-27b": "Qwen 3.8 27B"}

err, err_slides, acc, use_j, use_v = (collections.Counter(), collections.Counter(), collections.defaultdict(list),
                                      collections.defaultdict(list), collections.defaultdict(list))
best_v, worst_v, best_j = collections.Counter(), collections.Counter(), collections.Counter()
examples = collections.defaultdict(list)
by_bucket = collections.defaultdict(collections.Counter)
n = 0
for b in res:
    jmap = {j["vid"]: j for j in b["judged"]}
    for v in b["verified"] or []:
        vid = v["vid"]
        if vid not in key:   # a verifier may shorten ids: match by prefix, only if unambiguous
            hits = [k for k in key if k.startswith(vid[:12])]
            vid = hits[0] if len(hits) == 1 else vid
        jmap.setdefault(vid, next((j for j in b["judged"] if j["vid"].startswith(vid[:12])), {}))
        if vid not in key:
            continue
        n += 1
        k = key[vid]
        j = jmap.get(vid, {})
        for L in "abc":
            m = short[k[L.upper()]]
            conf = v[f"{L}_confirmed"]
            err[m] += len(conf)
            err_slides[m] += bool(conf)
            use_v[m].append(v[f"{L}_usefulness"])
            if j:
                acc[m].append(j[f"{L}_accuracy"])
                use_j[m].append(j[f"{L}_usefulness"])
            for e in conf:
                examples[m].append(f"[{sample[vid]['deck'][:40]} #{sample[vid]['slide']}] {e}")
        for cnt, fld in ((best_v, v["best"]), (worst_v, v["worst"])):
            cnt[short[k[fld]] if fld in "ABC" else "tie"] += 1
        if j:
            best_j[short[k[j["best"]]] if j["best"] in "ABC" else "tie"] += 1
        by_bucket[sample[vid]["bucket"]][short[k[v["best"]]] if v["best"] in "ABC" else "tie"] += 1

print(f"{n} slides verified")
print(f"{'':14} {'errors':>7} {'slides w/ err':>14} {'judge acc':>10} {'judge use':>10} {'verif use':>10} {'best':>5} {'worst':>6}")
for m in short.values():
    print(f"{m:14} {err[m]:>7} {err_slides[m]:>14} {statistics.mean(acc[m] or [0]):>10.2f} {statistics.mean(use_j[m] or [0]):>10.2f} "
          f"{statistics.mean(use_v[m] or [0]):>10.2f} {best_v[m]:>5} {worst_v[m]:>6}")
print("verifier best:", dict(best_v), "| worst:", dict(worst_v), "| first judge best:", dict(best_j))
print("best by bucket (verifier):")
for bk, c in sorted(by_bucket.items()):
    print(f"  {bk}: {dict(c)}")
for m in short.values():
    print(f"\n{m}: {len(examples[m])} confirmed errors")
    for e in examples[m][:12]:
        print("  -", e[:230])

"""Test local embedding models for search by meaning (stdlib only; uses LM Studio on 127.0.0.1:1234).

  python3 -I captions/embed_test.py MODEL [MODEL ...]

Each caption (caption + message + visual + topics, in English) is embedded once
per model. Queries are slide titles: a Swedish title should find the English
caption of its own slide. Reported: how often the slide's own caption is the
top hit, in the top 5 and in the top 10, among all captioned slides, for Swedish
and for English titles (the control), plus the time taken.
"""
import json
import math
import operator
import os
import sys
import time
import urllib.request
from pathlib import Path

DATA = Path(os.environ.get("SLIDE_ATLAS_DATA", Path.home() / ".local/share/slide-atlas/data")).expanduser()
URL = "http://127.0.0.1:1234/v1/embeddings"


def embed(model, texts, batch=64):
    out = []
    for i in range(0, len(texts), batch):
        body = json.dumps({"model": model, "input": texts[i:i + batch]}).encode()
        req = urllib.request.Request(URL, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=600) as r:
            out += [d["embedding"] for d in sorted(json.load(r)["data"], key=lambda d: d["index"])]
    return [unit(v) for v in out]


def unit(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def main():
    items = {s["vid"]: s for s in json.load(open(DATA / "captions/all-items.json", encoding="utf-8"))}
    caps = {}
    for line in open(DATA / "captions/captions.jsonl", encoding="utf-8"):
        e = json.loads(line)
        if e.get("model") == "claude-sonnet-5-5" and e.get("prompt") == "p2" and e.get("output") and e["vid"] in items:
            o = e["output"]
            caps[e["vid"]] = f"{o['caption']} {o['message']} {o['visual']} Topics: {', '.join(o['topics'])}"
    vids = sorted(caps)
    queries = []
    for v in vids:
        t = " ".join((items[v]["title"] or "").split())
        lang = items[v].get("lang")
        if len(t.split()) >= 3 and lang in ("sv", "en"):
            queries.append((v, t, lang))
    sv = [q for q in queries if q[2] == "sv"]
    en = [q for q in queries if q[2] == "en"][::7][:300]
    print(f"{len(vids)} captions; queries: {len(sv)} Swedish titles, {len(en)} English titles (control)", flush=True)
    for model in sys.argv[1:]:
        t0 = time.time()
        dp, qp = ("search_document: ", "search_query: ") if "nomic" in model else ("", "")   # Nomic v1.5 expects task prefixes
        docs = embed(model, [dp + caps[v] for v in vids])
        t1 = time.time()
        idx = {v: i for i, v in enumerate(vids)}
        for name, qs in (("Swedish", sv), ("English", en)):
            qv = embed(model, [qp + q[1] for q in qs])
            r1 = r5 = r10 = 0
            for (v, _, _), q in zip(qs, qv):
                scores = [sum(map(operator.mul, q, d)) for d in docs]
                target = scores[idx[v]]
                rank = 1 + sum(1 for x in scores if x > target)
                r1 += rank == 1
                r5 += rank <= 5
                r10 += rank <= 10
            n = len(qs) or 1
            print(f"{model} | {name} titles: top 1 {r1 / n:.0%}, top 5 {r5 / n:.0%}, top 10 {r10 / n:.0%} (n={len(qs)})", flush=True)
        print(f"{model} | embedding {len(vids)} captions took {t1 - t0:.0f}s ({len(docs[0])} dimensions)", flush=True)


if __name__ == "__main__":
    main()

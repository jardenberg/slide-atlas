"""Build blind A/B/C judge batches: Sonnet p2 vs two local models on the 50 pilot slides.

  python3 -I captions/build_tri.py OUTDIR
"""
import hashlib
import json
import os
import sys
from pathlib import Path

DATA = Path(os.environ.get("SLIDE_ATLAS_DATA", Path.home() / ".local/share/slide-atlas/data")).expanduser()
OUTDIR = Path(sys.argv[1])
MODELS = ["claude-sonnet-5-5", "lmstudio:google/gemma-4-26b-a4b", "lmstudio:qwen/qwen3.8-27b"]

sample = json.load(open(DATA / "captions/pilot/sample.json", encoding="utf-8"))
vids = {s["vid"] for s in sample}
cap = {}
for f in ("captions.jsonl", "local-test.jsonl"):
    for line in open(DATA / "captions" / f, encoding="utf-8"):
        e = json.loads(line)
        if e["vid"] in vids and e.get("prompt") == "p2" and e["model"] in MODELS and e.get("output"):
            o = dict(e["output"])
            # format only: map spelled-out languages to the codes the other captioners were held to (keeps the test blind)
            o["language"] = {"english": "en", "swedish": "sv", "svenska": "sv"}.get(str(o.get("language", "")).strip().lower(), o.get("language"))
            cap[(e["vid"], e["model"])] = o
missing = [(v[:10], m) for v in vids for m in MODELS if (v, m) not in cap]
print("missing captions:", missing, file=sys.stderr)

OUTDIR.mkdir(parents=True, exist_ok=True)
key, slides = {}, []
for n, s in enumerate(sample, 1):
    h = int(hashlib.sha256(("tri:" + s["vid"]).encode()).hexdigest(), 16)
    perms = [[0, 1, 2], [0, 2, 1], [1, 0, 2], [1, 2, 0], [2, 0, 1], [2, 1, 0]]
    order = [MODELS[i] for i in perms[h % 6]]
    key[s["vid"]] = dict(zip("ABC", order))
    d = {"n": n, "vid": s["vid"], "image": str(DATA / s["image"]), "deck": s["deck"], "date": s["date"],
         "slide_number": s["slide"], "slide_title": s["title"], "slide_text": s["body"], "alt_text": s["alt"],
         "speaker_notes": s["notes"][:2000]}
    for L, m in zip("ABC", order):
        d["caption_" + L] = cap.get((s["vid"], m), {"caption": "(no caption: this captioner failed on this slide)"})
    slides.append(d)
for k in range(4):
    json.dump(slides[k * 13:(k + 1) * 13], open(OUTDIR / f"batch{k + 1}.json", "w"), ensure_ascii=False, indent=1)
json.dump(key, open(DATA / "captions/pilot/tri-key.json", "w"), indent=1)
print("wrote", len(slides), "slides in 4 batches;", "key in data/captions/pilot/tri-key.json", file=sys.stderr)

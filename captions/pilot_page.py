"""Side-by-side page for a caption pilot (stdlib only).

python3 -I captions/pilot_page.py SAMPLE OUTDIR [JUDGE.json]

Writes OUTDIR/index.html with its own copies of the slide pictures in OUTDIR/img,
so the folder can be opened or moved on its own.

One row per slide: the picture, then each model's caption. Everything in the
captions is inferred by AI; the optional judge column is an AI's opinion too.
"""
import collections
import html
import json
import os
import shutil
import sys
from pathlib import Path

DATA = Path(os.environ.get("SLIDE_ATLAS_DATA", Path.home() / ".local/share/slide-atlas/data")).expanduser()
sample = json.load(open(sys.argv[1], encoding="utf-8"))
OUTDIR = Path(sys.argv[2])
(OUTDIR / "img").mkdir(parents=True, exist_ok=True)
judge = {j["vid"]: j for j in json.load(open(sys.argv[3], encoding="utf-8"))} if len(sys.argv) > 3 else {}
E = lambda s: html.escape(str(s or ""))
want = {s["vid"] for s in sample}
caps = collections.defaultdict(dict)
for line in (DATA / "captions" / "captions.jsonl").read_text(encoding="utf-8").splitlines():
    try:
        e = json.loads(line)
    except ValueError:
        continue
    if e.get("vid") in want and e.get("prompt", "p1") == os.environ.get("CAPTION_PROMPT", "p1"):
        caps[e["vid"]][e["model"]] = e      # the newest line per model wins
models = sorted({mo for d in caps.values() for mo in d})
short = lambda mo: mo.replace("claude-", "").replace("-5-5", " 5.5")
tot = {mo: [0.0, 0, 0, 0] for mo in models}
for d in caps.values():
    for mo, e in d.items():
        t = tot[mo]
        t[0] += e.get("cost_usd", 0) or 0
        t[1] += 1 if e.get("output") else 0
        t[2] += (e.get("usage") or {}).get("output", 0)
        t[3] += 0 if e.get("output") else 1


def card(e):
    if not e:
        return '<div class="cap none">not captioned</div>'
    if not e.get("output"):
        why = e.get("error") or (f"refused ({(e.get('refusal') or {}).get('category')})" if e.get("refusal") else e.get("stop"))
        return f'<div class="cap none">no caption: {E(why)}</div>'
    o = e["output"]
    row = lambda k, v: f"<div><b>{k}</b> {v}</div>" if v else ""
    return ('<div class="cap">' + f'<p class="c">{E(o["caption"])}</p>' + row("Point:", E(o["message"])) + row("Visual:", E(o["visual"]))
            + row("Kind:", E(o["kind"]) + " · " + E(o["language"])) + row("Topics:", E(", ".join(o["topics"])))
            + row("Names:", E(", ".join(o["names"]))) + row("Unclear:", E(o["unclear"]))
            + f'<div class="m">{(e.get("usage") or {}).get("output", 0)} output tokens · ${e.get("cost_usd", 0):.4f}'
            + (f' · answered by {E(e["served_by"])}' if e.get("served_by") and e["served_by"] != e["model"] else "") + "</div></div>")


rows = []
for i, s in enumerate(sample, 1):
    j = judge.get(s["vid"])
    jv = ""
    if j:
        ab = f' (in this note A = {E(short(j["A"]))}, B = {E(short(j["B"]))})' if j.get("A") else ""
        jv = (f'<div class="judge"><b>AI judge</b>{ab} (inferred): prefers <b>{E(short(j.get("better", "")) if j.get("better") not in ("tie", None) else "neither (tie)")}</b>. '
              f'{E(j.get("why", ""))}' + "".join(f'<div class="flag">{E(short(k))}: {E(v)}</div>' for k, v in (j.get("errors") or {}).items() if v) + "</div>")
    text = (s["title"] + " " + s["body"]).strip()
    img = f"img/{i:02d}-{s['vid'][:12]}.jpg"
    shutil.copyfile(DATA / s["image"], OUTDIR / img)
    rows.append(f'''<section><div class="slide"><a href="{img}" target="_blank"><img src="{img}" loading="lazy"></a>
<div class="meta">{i}. <b>{E(s["deck"])}</b> · slide {s["slide"]} · {E(s["date"])} · {E(s["owner"])} · {E(s["bucket"])}<br>
<span>slide text: {E(text[:220]) + ("…" if len(text) > 220 else "") if text else "none"} · notes: {len(s["notes"])} characters</span></div>{jv}</div>
<div class="caps">{"".join(f'<div><h3>{E(short(mo))}</h3>{card(caps[s["vid"]].get(mo))}</div>' for mo in models)}</div></section>''')

head = " · ".join(f'{E(short(mo))}: {t[1]} captions, {t[3]} without, ${t[0]:.3f}, {t[2]} output tokens' for mo, t in tot.items())
(OUTDIR / "index.html").write_text(f'''<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Caption pilot</title><style>
body{{background:#000;color:#ddd;font:15px/1.45 "Aptos Narrow",Helvetica,Arial,sans-serif;margin:24px auto;max-width:1500px;padding:0 20px}}
h1{{font-weight:600;letter-spacing:.06em;text-transform:uppercase;border-bottom:1px solid #c00;padding-bottom:8px}}
section{{display:grid;grid-template-columns:520px 1fr;gap:20px;border-top:1px solid #333;padding:18px 0}}
img{{width:100%;border:1px solid #333}} .meta{{font-size:13px;color:#aaa;margin-top:6px}} .meta span{{color:#888}}
.caps{{display:grid;grid-template-columns:repeat({len(models)},1fr);gap:16px}} h3{{margin:0 0 6px;font-size:13px;text-transform:uppercase;letter-spacing:.08em;color:#e44}}
.cap div{{margin:3px 0}} .c{{margin:0 0 6px;color:#fff}} .m{{font-size:12px;color:#777}} .none{{color:#e88}}
.judge{{margin-top:8px;font-size:13px;border-left:2px solid #c00;padding-left:8px;color:#bbb}} .flag{{color:#e99}}
.lab{{border:1px solid #c80;color:#c80;font-size:11px;padding:0 4px;border-radius:3px}}
</style></head><body><h1>Caption pilot · {len(sample)} slides</h1>
<p>Every caption here is <span class="lab">inferred · AI</span>: written by a model from the slide's picture, text and notes, not checked by a person. {head}.</p>
{"".join(rows)}</body></html>''', encoding="utf-8")
print("wrote", OUTDIR / "index.html", len(rows), "slides")

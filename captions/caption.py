"""AI captions for slides: a pilot tool, run on its own, off by default.

This sends each slide's picture and text off this Mac to Anthropic's API. It
runs in its own Python environment with Anthropic's SDK, so the app itself
stays standard-library only:

  venv-caption/bin/python app-dev/captions/caption.py estimate SAMPLE --models haiku,sonnet
  venv-caption/bin/python app-dev/captions/caption.py run SAMPLE --models haiku,sonnet --cap 1.00

Sign-in: `ant auth login` (or ANTHROPIC_API_KEY). What is sent per slide: the
1600x900 picture, the slide's title, body, alt text and speaker notes (notes cut
at 2,000 characters), the deck name and date. Nothing else.

Results are appended to data/captions/captions.jsonl, one line per slide and
model, never rewritten. A slide already captioned by the same model with the
same prompt version is skipped, so a rerun costs nothing. Every caption is
inferred by AI; the owner decides what to keep.

The cost cap is hard: before each request the worst case (the request's input
plus the most output allowed) is reserved, and a request that could take the
total over the cap is not sent.
"""
import argparse
import base64
import concurrent.futures as cf
import datetime as dt
import json
import os
import sys
import threading
from pathlib import Path

import anthropic

DATA = Path(os.environ.get("SLIDE_ATLAS_DATA", Path.home() / ".local/share/slide-atlas/data")).expanduser()
OUT = DATA / "captions" / "captions.jsonl"
PROMPT_VERSION = "p2"   # p1: pilot of 20 December 2026; p2 adds the deck-name, counting and kind rules
MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5"}
# US dollars per million tokens (input, output), standard API prices.
PRICE = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-sonnet-5": (2.00, 10.00)}
MAX_TOKENS = 1500
IMAGE_TOKENS = 1920          # a 1600x900 picture is about w*h/750 tokens
NOTES_MAX = 2000

SYSTEM = """You describe one slide from the presentation archive of Joakim Jardenberg ("JJ"), a Swedish keynote speaker, facilitator and AI adviser who has given talks since 1993, in Swedish and English. The descriptions make his slides findable by search and help him pick slides when he builds a new deck.

Describe only what the picture and the slide's own text show. Speaker notes are context: use them to understand the slide, but say what the slide itself shows.
The deck name and date are only for your orientation. Never put a client, organisation, person or event into "names", "caption", "message" or "topics" because it appears in the deck name; use it only if it is also written on the slide, in its alt text or notes, or visible as a legible logo.
Count people, rows and items carefully; if a number is uncertain, say "about". Name an object, food, vehicle or brand only when you can see it clearly; otherwise describe it ("a tray of yellow buns", "an electric truck").
"kind" is what most of the slide is: "table" for rows and columns, "list" for bullets or steps, "photo" only when a photo is the main content.
Do not identify people from their faces. Name a person only when the name is written on the slide or in its notes. A photo of a person whose name is not written is "a person" (with what can be seen: on stage, a portrait, a crowd).
If something cannot be told from the slide, say so in "unclear" rather than guess.
Write in English, plainly and briefly. Keep names, quotes and terms in their original language."""

SCHEMA = {
    "type": "object",
    "properties": {
        "caption": {"type": "string", "description": "One or two sentences: what the slide shows and says."},
        "message": {"type": "string", "description": "The point the slide makes, in one sentence; empty for a title, divider or blank slide."},
        "visual": {"type": "string", "description": "The pictures, charts, diagrams or screenshots and what they show; empty if the slide is only text."},
        "kind": {"type": "string", "enum": ["title", "section", "agenda", "text", "list", "quote", "photo", "illustration",
                                            "chart", "diagram", "screenshot", "table", "video", "exercise", "closing", "blank", "other"]},
        "topics": {"type": "array", "items": {"type": "string"}, "description": "3 to 8 short search keywords in English; add the Swedish word too when the slide is in Swedish."},
        "names": {"type": "array", "items": {"type": "string"}, "description": "People, organisations, products and events named in the slide's text, notes or legible logos."},
        "language": {"type": "string", "enum": ["en", "sv", "mixed", "other", "none"]},
        "unclear": {"type": "string", "description": "What cannot be told from the slide; empty if nothing."},
    },
    "required": ["caption", "message", "visual", "kind", "topics", "names", "language", "unclear"],
    "additionalProperties": False,
}


def content(s: dict) -> list:
    img = base64.standard_b64encode((DATA / s["image"]).read_bytes()).decode()
    notes = s["notes"] if len(s["notes"]) <= NOTES_MAX else s["notes"][:NOTES_MAX] + " [cut]"
    text = (f"Deck: {s['deck']}\nDate: {s['date'] or 'unknown'}\nSlide number: {s['slide']}\n"
            f"Slide title: {s['title'] or '(none)'}\nSlide text: {s['body'] or '(none)'}\n"
            f"Alt text: {s['alt'] or '(none)'}\nSpeaker notes: {notes or '(none)'}")
    return [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": img}},
            {"type": "text", "text": text}]


def worst_case(model: str, s: dict) -> float:
    chars = len(SYSTEM) + len(json.dumps(SCHEMA)) + sum(len(s[k]) for k in ("deck", "title", "body", "alt")) + min(len(s["notes"]), NOTES_MAX)
    tin = IMAGE_TOKENS + chars // 2 + 300     # generous: about 2 characters per token
    pi, po = PRICE[model]
    return (tin * pi + MAX_TOKENS * po) / 1e6


def cost(model: str, u) -> float:
    pi, po = PRICE.get(model, max(PRICE.values()))
    tin = (u.input_tokens or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0) * 1.25 + (getattr(u, "cache_read_input_tokens", 0) or 0) * 0.1
    return (tin * pi + (u.output_tokens or 0) * po) / 1e6


def done_keys() -> set:
    keys = set()
    if OUT.exists():
        for line in OUT.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
                if e.get("output"):
                    keys.add((e["vid"], e["model"], e["prompt"]))
            except ValueError:
                pass
    return keys


_write = threading.Lock()


def append(rec: dict):
    with _write:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        with open(OUT, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())


def ask(client, model: str, s: dict):
    kw = dict(model=model, max_tokens=MAX_TOKENS, system=SYSTEM,
              messages=[{"role": "user", "content": content(s)}],
              output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}})
    if model == "claude-sonnet-5-5":
        # On a policy refusal the API retries on a fallback model it picks; the
        # model that answered is recorded.
        return client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kw)
    return client.messages.create(**kw)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["estimate", "run"])
    ap.add_argument("sample")
    ap.add_argument("--models", default="haiku,sonnet")
    ap.add_argument("--cap", type=float, default=1.00, help="hard cost cap in US dollars")
    ap.add_argument("--limit", type=int, default=0, help="only the first N slides")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    sample = json.load(open(a.sample, encoding="utf-8"))
    if a.limit:
        sample = sample[:a.limit]
    models = [MODELS.get(x, x) for x in a.models.split(",")]
    have = done_keys()
    jobs = [(mo, s) for s in sample for mo in models if (s["vid"], mo, PROMPT_VERSION) not in have]
    worst = sum(worst_case(mo, s) for mo, s in jobs)
    print(f"{len(jobs)} requests ({len(sample)} slides x {len(models)} models, {len(sample) * len(models) - len(jobs)} already done); "
          f"worst case ${worst:.2f}, cap ${a.cap:.2f}")
    for mo in models:
        n = sum(1 for m, _ in jobs if m == mo)
        print(f"  {mo}: {n} requests, worst case ${sum(worst_case(m, s) for m, s in jobs if m == mo):.3f}")
    if a.what == "estimate" or not jobs:
        return
    client = anthropic.Anthropic(max_retries=4)
    lock = threading.Lock()
    state = {"spent": 0.0, "reserved": 0.0, "ok": 0, "refused": 0, "failed": 0, "skipped": 0}

    def one(job):
        mo, s = job
        w = worst_case(mo, s)
        with lock:
            if state["spent"] + state["reserved"] + w > a.cap:
                state["skipped"] += 1
                return
            state["reserved"] += w
        rec = {"v": 1, "vid": s["vid"], "model": mo, "prompt": PROMPT_VERSION,
               "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "source": "inferred-ai"}
        try:
            r = ask(client, mo, s)
            c = cost(r.model, r.usage)
            text = next((b.text for b in r.content if b.type == "text"), "")
            rec.update(served_by=r.model, stop=r.stop_reason, request_id=getattr(r, "_request_id", None),
                       usage={"input": r.usage.input_tokens, "output": r.usage.output_tokens}, cost_usd=round(c, 6))
            if r.stop_reason == "end_turn" and text:
                rec["output"] = json.loads(text)
            elif r.stop_reason == "refusal":
                d = getattr(r, "stop_details", None)
                rec["refusal"] = {"category": getattr(d, "category", None), "explanation": getattr(d, "explanation", None)}
            key = "ok" if "output" in rec else ("refused" if r.stop_reason == "refusal" else "failed")
        except anthropic.APIError as e:
            c, key = 0.0, "failed"
            rec["error"] = f"{type(e).__name__}: {getattr(e, 'message', str(e))}"[:500]
        except ValueError as e:
            c, key = 0.0, "failed"
            rec["error"] = f"bad JSON: {e}"[:300]
        append(rec)
        with lock:
            state["reserved"] -= w
            state["spent"] += c
            state[key] += 1
            n = state["ok"] + state["refused"] + state["failed"]
            if key != "ok" or n % 10 == 0:
                print(f"  {n}/{len(jobs)} done, ${state['spent']:.3f} spent" + (f"; {key}: {s['vid'][:10]} {mo} {rec.get('error', '')}" if key != "ok" else ""), flush=True)

    with cf.ThreadPoolExecutor(a.workers) as ex:
        list(ex.map(one, jobs))
    print(f"done: {state['ok']} captions, {state['refused']} refused, {state['failed']} failed, "
          f"{state['skipped']} not sent (cap); spent ${state['spent']:.4f} of ${a.cap:.2f}")
    if state["failed"] and not state["ok"]:
        sys.exit(1)


if __name__ == "__main__":
    main()

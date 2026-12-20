"""Caption slides with a local model in LM Studio: a test, run on its own.

  venv-caption/bin/python app-dev/captions/local.py SAMPLE MODEL [--limit N]

MODEL is an LM Studio model key, loaded beforehand with `lms load`. The same
prompt (p2), output fields and slide content as the Sonnet captions are used, so
the results compare directly. Nothing leaves this Mac: the request goes to LM
Studio's server on 127.0.0.1:1234.

Results go to data/captions/local-test.jsonl (not to captions.jsonl, which the
app will read): one line per slide and model, with the seconds it took. A slide
already captioned by the same model is skipped.
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request

import caption as C   # SYSTEM, SCHEMA, PROMPT_VERSION, content(), DATA, now()

URL = "http://127.0.0.1:1234/v1/chat/completions"
OUT = C.DATA / "captions" / "local-test.jsonl"


def openai_content(s: dict) -> list:
    out = []
    for b in C.content(s):
        if b["type"] == "image":
            out.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b["source"]["data"]}})
        else:
            out.append({"type": "text", "text": b["text"]})
    return out


def ask(model: str, s: dict, max_tokens: int) -> dict:
    body = {"model": model, "max_tokens": max_tokens, "stream": False,
            "messages": [{"role": "system", "content": C.SYSTEM}, {"role": "user", "content": openai_content(s)}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "slide_caption", "strict": True, "schema": C.SCHEMA}}}
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=900) as r:
        return json.load(r)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("sample")
    ap.add_argument("model")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-tokens", type=int, default=4000)
    a = ap.parse_args()
    sample = json.load(open(a.sample, encoding="utf-8"))
    if a.limit:
        sample = sample[:a.limit]
    have = set()
    if OUT.exists():
        for line in OUT.read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            if e.get("output"):
                have.add((e["vid"], e["model"]))
    tag = "lmstudio:" + a.model
    jobs = [s for s in sample if (s["vid"], tag) not in have]
    print(f"{tag}: {len(jobs)} slides to caption ({len(sample) - len(jobs)} already done)", flush=True)
    ok = bad = 0
    t_all = time.time()
    for i, s in enumerate(jobs, 1):
        rec = {"v": 1, "vid": s["vid"], "model": tag, "prompt": C.PROMPT_VERSION, "at": C.now(), "source": "inferred-ai-local"}
        t = time.time()
        try:
            r = ask(a.model, s, a.max_tokens)
            ch = r["choices"][0]
            msg = ch.get("message", {})
            rec.update(finish=ch.get("finish_reason"), usage=r.get("usage"),
                       reasoning_chars=len(msg.get("reasoning_content") or msg.get("reasoning") or ""))
            rec["output"] = json.loads(msg.get("content") or "")
            ok += 1
        except (urllib.error.URLError, ValueError, KeyError, TimeoutError) as e:
            rec["error"] = f"{type(e).__name__}: {e}"[:400]
            bad += 1
        rec["seconds"] = round(time.time() - t, 1)
        with open(OUT, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"  {i}/{len(jobs)} {rec['seconds']}s {'ok' if 'output' in rec else rec['error'][:120]}", flush=True)
    n = ok + bad
    print(f"done: {ok} captions, {bad} failed, {time.time() - t_all:.0f}s in all"
          + (f", {(time.time() - t_all) / n:.1f}s a slide" if n else ""), flush=True)


if __name__ == "__main__":
    sys.exit(main())

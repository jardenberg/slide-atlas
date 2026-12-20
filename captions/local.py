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
import concurrent.futures as cf
import json
import threading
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


FREE = ("\n\nAnswer with one JSON object only, with exactly these keys: " + ", ".join(C.SCHEMA["properties"]) +
        ". \"kind\" and \"language\" take one of the allowed values; \"topics\" and \"names\" are lists of strings.")


def ask(model: str, s: dict, max_tokens: int, forced: bool = True) -> dict:
    body = {"model": model, "max_tokens": max_tokens, "stream": False,
            "messages": [{"role": "system", "content": C.SYSTEM + ("" if forced else FREE)},
                         {"role": "user", "content": openai_content(s)}]}
    if forced:   # constrained JSON; some models (Qwen 3.8) then skip thinking and LM Studio files the answer as reasoning
        body["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": "slide_caption", "strict": True, "schema": C.SCHEMA}}
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=900) as r:
        return json.load(r)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("sample")
    ap.add_argument("model")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-tokens", type=int, default=4000)
    ap.add_argument("--free", action="store_true", help="no forced JSON: the model thinks, then writes JSON, which is parsed")
    ap.add_argument("--workers", type=int, default=1, help="requests at a time (the model's --parallel allows up to 4)")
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
    st = {"ok": 0, "bad": 0, "n": 0, "stop": False}
    lock = threading.Lock()
    t_all = time.time()

    def one(s):
        if st["stop"]:
            return
        rec = {"v": 1, "vid": s["vid"], "model": tag, "prompt": C.PROMPT_VERSION, "at": C.now(), "source": "inferred-ai-local",
               "mode": "free JSON after thinking" if a.free else "forced JSON", "workers": a.workers}
        t = time.time()
        try:
            r = ask(a.model, s, a.max_tokens, forced=not a.free)
            ch = r["choices"][0]
            msg = ch.get("message", {})
            text = (msg.get("content") or "").strip()
            reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
            rec.update(finish=ch.get("finish_reason"), usage=r.get("usage"), reasoning_chars=len(reasoning))
            if not text and '{"caption"' in reasoning:        # the answer filed as reasoning (see ask)
                text, rec["answer_in_reasoning"] = reasoning[reasoning.rindex('{"caption"'):], True
            i, j = text.find("{"), text.rfind("}")
            o = json.loads(text[i:j + 1] if i >= 0 else text)
            miss = [k for k in C.SCHEMA["required"] if k not in o]
            if miss:
                raise ValueError(f"missing keys {miss}")
            rec["output"] = o
        except (urllib.error.URLError, ValueError, KeyError, TimeoutError) as e:
            rec["error"] = f"{type(e).__name__}: {e}"[:400]
            rec["raw"] = (locals().get("text") or "")[:600]
        rec["seconds"] = round(time.time() - t, 1)
        with lock:
            with open(OUT, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            st["ok" if "output" in rec else "bad"] += 1
            st["n"] += 1
            print(f"  {st['n']}/{len(jobs)} {rec['seconds']}s {'ok' if 'output' in rec else rec['error'][:120]}", flush=True)
            if st["n"] >= 3 and st["ok"] == 0 and not st["stop"]:
                st["stop"] = True
                print("stopping: the first answers all failed", flush=True)

    with cf.ThreadPoolExecutor(a.workers) as ex:
        list(ex.map(one, jobs))
    ok, bad = st["ok"], st["bad"]
    n = ok + bad
    print(f"done: {ok} captions, {bad} failed, {time.time() - t_all:.0f}s in all"
          + (f", {(time.time() - t_all) / n:.1f}s a slide" if n else ""), flush=True)


if __name__ == "__main__":
    sys.exit(main())

"""Search by meaning through an online AI service: Claude for now.

A search asks the service two questions:

1. Read the search and list words and short phrases to look for, in Swedish
   and English: its own key words, synonyms, related terms and translations.
2. Word search then collects candidate slides that have any of those words
   (in the slide text or the AI description). The service picks the slides
   that fit the search and puts them in order, with a short reason for each.

What is sent: the search, and for each candidate its title, AI description,
topics, a little of its text, its language and the years it was used. No
pictures, file names or speaker notes.

Claude is called through Anthropic's Python SDK, an optional dependency:
run.sh uses .venv/bin/python when the app folder has one
(python3 -m venv .venv && .venv/bin/pip install anthropic). Sign-in: an API key
saved on the settings page, else ANTHROPIC_API_KEY, else `ant auth login`.

Other services (OpenAI, Google, Mistral) can be added as providers that answer
the same two questions; only ask_json differs.
"""
from __future__ import annotations

import datetime as dt
import json
import threading
import time
from pathlib import Path

import settings

try:
    import anthropic
except ImportError:  # optional: the rest of the app works without it
    anthropic = None

MODELS = {"claude-haiku-5-5": "Claude Haiku 5.5", "claude-sonnet-5-5": "Claude Sonnet 5.5",
          "claude-opus-5-5": "Claude Opus 5.5"}
# US dollars per million tokens (input, output).
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.0, 10.0), "claude-opus-5-5": (4.0, 20.0)}
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_PICKS = 30


class Unavailable(Exception):
    """The service could not answer; the app searches by words instead."""


def sdk_version() -> str | None:
    return getattr(anthropic, "__version__", "installed") if anthropic else None


def model_name(model: str | None) -> str:
    return MODELS.get(model or "", model or "?")


# ---------------------------------------------------------------------------
# Claude
# ---------------------------------------------------------------------------

_LOCK = threading.Lock()
_CLIENT: dict = {"key": None, "client": None}


def _client():
    if anthropic is None:
        raise Unavailable("Anthropic's Python SDK is not installed, so Claude cannot be asked (see Settings)")
    key = settings.ANTHROPIC_KEY or None
    with _LOCK:
        if _CLIENT["client"] is None or _CLIENT["key"] != key:
            try:
                kw = {"timeout": 60.0, "max_retries": 1}
                _CLIENT["client"] = anthropic.Anthropic(api_key=key, **kw) if key else anthropic.Anthropic(**kw)
            except Exception as e:  # no key and no sign-in found
                raise Unavailable("not signed in to Anthropic: run `ant auth login`, or add an API key in Settings "
                                  f"({str(e)[:120]})") from None
            _CLIENT["key"] = key
        return _CLIENT["client"]


def usage_log() -> Path:
    return settings.DATA / "ai-usage.jsonl"


def _log(what: str, model: str, msg, ms: int) -> float:
    u = msg.usage
    pi, po = PRICES.get(getattr(msg, "model", model), PRICES.get(model, (0.0, 0.0)))
    cost = ((u.input_tokens or 0) * pi + (u.output_tokens or 0) * po) / 1e6
    rec = {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "what": what, "model": model,
           "served_by": getattr(msg, "model", model), "input": u.input_tokens, "output": u.output_tokens,
           "cost_usd": round(cost, 6), "ms": ms}
    try:
        with open(usage_log(), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass
    return cost


def ask_json(what: str, system: str, user, schema: dict, max_tokens: int, model: str | None = None,
             effort: str = "low", timeout: float | None = None) -> tuple[dict, dict]:
    """One question to Claude with a JSON answer; returns (answer, call facts).
    user: the question as text, or a list of content blocks (text and images)."""
    model = model or settings.CLAUDE_MODEL
    kw = dict(model=model, max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": user}],
              output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}})
    if timeout:
        kw["timeout"] = timeout
    if model.startswith("claude-haiku"):
        kw["thinking"] = {"type": "disabled"}   # a lookup, not a puzzle: answer at once
    else:
        kw["max_tokens"] = max_tokens + 8000    # thinking cannot be turned off on these; leave it room
    c = _client()
    t0 = time.monotonic()
    try:
        if model in ("claude-sonnet-5-5", "claude-opus-5-5"):
            # On a policy refusal the API answers with a fallback model it picks.
            msg = c.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **kw)
        else:
            msg = c.messages.create(**kw)
    except anthropic.AuthenticationError:
        _CLIENT["client"] = None
        raise Unavailable("Anthropic did not accept the sign-in: run `ant auth login`, or check the API key in Settings") from None
    except anthropic.APIConnectionError:
        raise Unavailable("could not reach Anthropic (is this Mac online?)") from None
    except anthropic.RateLimitError:
        raise Unavailable("Anthropic says too many requests right now; try again in a minute") from None
    except anthropic.APIStatusError as e:
        raise Unavailable(f"Anthropic answered {e.status_code}: {str(e)[:200]}") from None
    except anthropic.AnthropicError as e:
        raise Unavailable(f"Anthropic: {str(e)[:200]}") from None
    except TypeError as e:  # the SDK found no API key and no sign-in
        _CLIENT["client"] = None
        if "authentication" in str(e).lower():
            raise Unavailable("not signed in to Anthropic: run `ant auth login`, or add an API key in Settings") from None
        raise Unavailable(f"Anthropic: {str(e)[:200]}") from None
    ms = int((time.monotonic() - t0) * 1000)
    cost = _log(what, model, msg, ms)
    facts = {"model": model, "served_by": getattr(msg, "model", model), "ms": ms, "cost_usd": cost}
    if msg.stop_reason == "refusal":
        raise Unavailable("Claude declined to answer")
    if msg.stop_reason == "max_tokens":
        raise Unavailable("Claude's answer was cut off")
    text = next((b.text for b in msg.content if b.type == "text"), "")
    try:
        return json.loads(text), facts
    except ValueError:
        raise Unavailable("Claude's answer was not readable") from None


def test() -> dict:
    """A tiny call to check the sign-in; costs a few hundredths of a cent."""
    t0 = time.monotonic()
    try:
        a, f = ask_json("test", "Answer the question.", "Reply with ok set to true.",
                        {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
                         "additionalProperties": False}, 50)
        return {"ok": bool(a.get("ok")), "model": f["served_by"], "ms": f["ms"]}
    except Unavailable as e:
        return {"ok": False, "error": str(e), "ms": int((time.monotonic() - t0) * 1000)}


# ---------------------------------------------------------------------------
# The two questions
# ---------------------------------------------------------------------------

ARCHIVE = ("The archive holds about 6,400 slides from talks, keynotes and workshops by Joakim Jardenberg (JJ), "
           "a Swedish speaker and facilitator, from 1993 on, in Swedish and English: mostly AI, digital change, "
           "leadership, organisations and society. Every slide has its own text and an AI-written description "
           "in English.")

EXPAND_SYSTEM = ARCHIVE + """

You turn a search into words to look for. Return:
- intent: one short line in English saying what the person is looking for.
- terms: 8 to 20 words or short phrases (1 to 3 words) likely to appear in matching slides or in their English descriptions: the search's own key words, synonyms, related terms, and translations into English and Swedish. No stop words. Prefer distinctive words over common ones."""

EXPAND_SCHEMA = {"type": "object", "properties": {"intent": {"type": "string"},
                                                  "terms": {"type": "array", "items": {"type": "string"}}},
                 "required": ["intent", "terms"], "additionalProperties": False}

PICK_SYSTEM = ARCHIVE + f"""

You choose slides for a search. You get the search, what it is looking for, and candidate slides that share words with it. Choose the slides that fit what the person is looking for, by meaning rather than shared words, with Swedish and English counting equally, and put the best first. Leave out slides that only share a word. Return at most {MAX_PICKS}, fewer when fewer fit, none when none fit. Give each a reason of at most 12 words, in English."""

PICK_SCHEMA = {"type": "object", "properties": {"picks": {"type": "array", "items": {
    "type": "object", "properties": {"id": {"type": "string"}, "why": {"type": "string"}},
    "required": ["id", "why"], "additionalProperties": False}}},
    "required": ["picks"], "additionalProperties": False}


def expand(q: str) -> tuple[dict, dict]:
    a, f = ask_json("expand", EXPAND_SYSTEM, f"Search: {q}", EXPAND_SCHEMA, 600)
    terms = []
    for t in a.get("terms") or []:
        t = " ".join(str(t).split())[:60]
        if t and t.lower() not in (x.lower() for x in terms):
            terms.append(t)
    return {"intent": str(a.get("intent") or "")[:300], "terms": terms[:24]}, f


def pick(q: str, intent: str, cands: list[dict]) -> tuple[list[tuple[int, str]], dict]:
    """cands: dicts with title, caption, topics, text, lang, years. Returns
    [(index into cands, reason)], best first."""
    lines = []
    for i, c in enumerate(cands):
        parts = [f"s{i + 1}", c.get("lang") or "?", c.get("years") or "?"]
        if c.get("title"):
            parts.append("Title: " + c["title"])
        if c.get("caption"):
            parts.append("Description: " + c["caption"])
        if c.get("topics"):
            parts.append("Topics: " + ", ".join(c["topics"]))
        if c.get("text"):
            parts.append("Text: " + c["text"])
        lines.append(" | ".join(parts))
    user = f"Search: {q}\nLooking for: {intent}\n\nCandidates:\n" + "\n".join(lines)
    a, f = ask_json("pick", PICK_SYSTEM, user, PICK_SCHEMA, 2000)
    out, seen = [], set()
    for p in a.get("picks") or []:
        i = str(p.get("id", "")).strip().lstrip("sS")
        if i.isdigit() and 0 < int(i) <= len(cands) and int(i) not in seen:
            seen.add(int(i))
            out.append((int(i) - 1, " ".join(str(p.get("why") or "").split())[:160]))
    return out[:MAX_PICKS], f


def month_spend() -> tuple[int, float]:
    """(searches, US dollars) this calendar month, from the usage log. The
    cost covers every call: searches, fact checks and tests."""
    n, usd = 0, 0.0
    month = dt.date.today().isoformat()[:7]
    try:
        with open(usage_log(), encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if str(e.get("at", "")).startswith(month):
                    usd += float(e.get("cost_usd") or 0)
                    n += e.get("what") == "pick"
    except OSError:
        pass
    return n, usd

"""Slide Atlas local web app (stdlib only). Serves on 127.0.0.1 by default.

Every fact on screen carries a label: observed, derived, inferred or confirmed.
"""
from __future__ import annotations

import argparse
import contextlib
import subprocess
import datetime as dt
import html
import json
import re
import sqlite3
import sys
import threading
import time
import unicodedata
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from version import VERSION  # noqa: E402
import ai as AI  # noqa: E402
import online as ONLINE  # noqa: E402
import decisions as D  # noqa: E402
import boards as B  # noqa: E402
import settings  # noqa: E402

APP_DIR = Path(__file__).resolve().parent.parent
DATA = settings.DATA
DB = DATA / "db" / "atlas.sqlite"
RENDERS = (DATA / "renders").resolve()
DECISIONS = DATA / "decisions.jsonl"
RENDER_PATH = re.compile(r"renders/[0-9a-f]{64}/\d+(?:_t)?\.jpg")
E = html.escape
LIMIT = 120
MAX_TOKENS = 24
QUERY_SECONDS = 3.0
# Kept out of f-string expressions so the file also runs on Python 3.9-3.11.
PLANNED = ' <span class="warn small">planned</span>'

LABEL_HELP = {
    "observed": "Read directly from the file or the file system.",
    "derived": "Computed exactly from observed data (fingerprints, counts, earliest/latest).",
    "inferred": "A best guess from a rule. The basis is always shown.",
    "confirmed": "You said so.",
}


PYTHON_PPTX_CREATED = "2013-01-27T09:14:16"


def R(path: str | None) -> str:
    """URL of a render. The database's build time is appended, so a browser
    never shows a cached preview from before the last rebuild."""
    try:
        stamp = DB.stat().st_mtime_ns
    except OSError:
        stamp = 0
    return E(f"/r/{path or ''}?b={stamp}")


def today() -> str:
    return dt.date.today().isoformat()


def future_note(d) -> str:
    if d and d > today():
        return f'<div class="small warn">This date is in the future, so it is probably a planned event, not a past use. {lab("inferred")}</div>'
    return ""


def lab(kind: str) -> str:
    return f'<span class="lab {kind}" title="{E(LABEL_HELP[kind])}">{kind}</span>'


AI_HELP = ("Written by an AI model from the slide's picture, its text and speaker notes. "
           "A best guess: it can misread or miss things. Check it against the slide.")


def ai_lab() -> str:
    return f'<span class="lab inferred" title="{E(AI_HELP)}">inferred · AI</span>'


def conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB.absolute().as_uri() + "?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    a = AI.db_path(DATA)
    if a.exists():
        c.execute("ATTACH DATABASE ? AS ai", (a.absolute().as_uri() + "?mode=ro",))
    return c


def has_ai(c) -> bool:
    """True when the AI descriptions (db/ai.sqlite) are there."""
    try:
        return c.execute("SELECT 1 FROM ai.captions LIMIT 1").fetchone() is not None
    except sqlite3.OperationalError:
        return False


def how_of(qs) -> str:
    # A link that names where to search ("in") is a word search; otherwise the
    # default from the settings applies when the link does not say.
    v = qs.get("how", ["words" if "in" in qs else settings.MATCH_DEFAULT])[0]
    return "meaning" if v == "meaning" and settings.MEANING != "off" else "words"


def meaning_ready(c) -> bool:
    """Whether the meaning switch is offered: Claude is set up as the service,
    or LM Studio is and the slides have embeddings."""
    if settings.MEANING == "claude":
        return True
    return settings.MEANING == "lmstudio" and has_ai(c)


def flag(qs, name: str) -> bool:
    return qs.get(name, [""])[0].lower() in ("1", "on", "true", "yes")


def mine_flag(qs) -> bool:
    """Only your own decks: on unless the request says otherwise (mine=0)."""
    v = qs.get("mine")
    return True if v is None else any(x.lower() in ("1", "on", "true", "yes") for x in v)


CSS = """
:root{--bg:#000;--fg:#f2f2f2;--mut:#9a9a9a;--line:#2a2a2a;--red:#e3000f;--card:#0d0d0d}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--fg);
font-family:"Aptos Narrow","Aptos","Helvetica Neue",Arial,sans-serif;font-size:16px;line-height:1.45}
a{color:var(--fg);text-decoration:none;border-bottom:1px solid #444}a:hover{border-color:var(--red)}
header{display:flex;align-items:center;gap:24px;padding:14px 28px;border-bottom:1px solid var(--line)}
header .brand{font-weight:700;letter-spacing:.04em;border:0}header .brand::before{content:"";display:inline-block;width:10px;height:10px;background:var(--red);margin-right:10px;vertical-align:1px}
header nav a{margin-right:18px;color:var(--mut);border:0}header nav a:hover{color:var(--fg)}
main{padding:24px 28px 60px;max-width:1600px;margin:0 auto}
footer{color:var(--mut);font-size:13px;padding:18px 28px;border-top:1px solid var(--line)}footer a{color:var(--mut)}
.search{width:100%;font:inherit;font-size:28px;padding:14px 18px;background:#0a0a0a;color:var(--fg);border:1px solid var(--line);border-bottom:2px solid var(--red);outline:none}
.opts{color:var(--mut);font-size:14px;margin:10px 2px 18px}.opts label{margin-right:18px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:18px}
.card{background:var(--card);border:1px solid var(--line);display:block;border-bottom:1px solid var(--line)}.card:hover{border-color:var(--red)}
.card img{width:100%;display:block;aspect-ratio:16/9;object-fit:contain;background:#111}
.card .m{padding:8px 10px;font-size:13px;color:var(--mut)}.card .t{color:var(--fg);font-size:14px;margin-bottom:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.card .lab{font-size:9px;margin-left:4px;padding:0 4px}
.muted{color:var(--mut)}.small{font-size:13px}
.lab{display:inline-block;font-size:11px;letter-spacing:.05em;text-transform:uppercase;padding:0 6px;border:1px solid;border-radius:2px;margin-left:6px;vertical-align:1px;cursor:help}
.lab.observed{color:#cfcfcf;border-color:#666}.lab.derived{color:#8ab4ff;border-color:#3d5a8a}
.lab.inferred{color:#ffbf5f;border-color:#8a6420}.lab.confirmed{color:#7ddc8a;border-color:#2f7a3b}
.two{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(320px,1fr);gap:28px}
.big{width:100%;background:#111;border:1px solid var(--line);cursor:zoom-in}
table{border-collapse:collapse;width:100%;font-size:14px}td,th{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}th{color:var(--mut);font-weight:400}
h1{font-size:30px;margin:0 0 6px}h2{font-size:15px;text-transform:uppercase;letter-spacing:.08em;color:var(--mut);margin:26px 0 8px;border-top:1px solid var(--line);padding-top:14px}
.facts div{margin:4px 0}.pre{white-space:pre-wrap;background:#0a0a0a;border:1px solid var(--line);padding:10px 12px;font-size:14px}
.btn{display:inline-block;border:1px solid var(--line);padding:6px 12px;margin-right:8px;background:#111;color:var(--fg);font:inherit;cursor:pointer}.btn:hover{border-color:var(--red)}
.stats{color:var(--mut);margin:0 0 18px}.warn{color:#ffbf5f}
.deckgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px}
.deckgrid .card .m{font-size:12px}.hid{opacity:.45}
.units{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px;margin:16px 0}
.unit{background:var(--card);border:1px solid var(--line);padding:10px}.unit.off{opacity:.3}
.unit img{width:100%;aspect-ratio:16/9;object-fit:contain;background:#111;display:block;margin:8px 0}
.unit .n{font-size:22px;color:var(--red);float:right;line-height:1}
.del{color:#ff8a8a;text-decoration:line-through}.add{color:#7ddc8a}
.toast{border:1px solid var(--line);border-left:3px solid #7ddc8a;padding:8px 12px;margin-bottom:16px}
.keys{color:var(--mut);font-size:13px;margin-top:10px}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:14px 0 4px}.pair img{width:100%;aspect-ratio:16/9;object-fit:contain;background:#111}
.fam{border:1px solid var(--line);border-left:3px solid #7ddc8a;padding:8px 12px;margin:12px 0}.fam .card.cur{border-color:var(--red)}
.btn.mini{font-size:12px;padding:2px 8px;margin:4px 0 0}.ok{color:#7ddc8a}
.card .cap{font-size:12px;color:#d9c49a;margin-top:4px;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.desc{background:#0a0a0a;border:1px solid var(--line);border-left:3px solid #8a6420;padding:10px 12px}.desc .lead{font-size:16px;margin-bottom:6px}
.card .why{font-size:12px;color:#c9d6a0;margin-top:4px}
.set fieldset{border:1px solid var(--line);margin:0 0 18px;padding:10px 14px}.set legend{color:var(--mut);padding:0 6px}
.set .row{display:grid;grid-template-columns:220px 1fr;gap:4px 14px;padding:8px 0;border-top:1px solid #1a1a1a}
.set .row:first-of-type{border-top:0}.set input[type=text],.set input[type=password],.set select{width:100%;max-width:520px;background:#0a0a0a;color:inherit;border:1px solid var(--line);padding:5px 7px;font:inherit}
.set .help{grid-column:2;font-size:12px;color:var(--mut)}.set .src{grid-column:2;font-size:12px}
.set .changed{border-color:#8a6420 !important}
.desc div{margin:3px 0;font-size:14px}.desc .k{color:var(--mut)}.desc a{border-color:#5a4520}
header .chip{margin-left:auto;font-size:13px;color:var(--mut);border:1px solid var(--line);padding:3px 10px}header .chip:hover{color:var(--fg);border-color:var(--red)}
.cw{position:relative}.cw .pin{position:absolute;top:6px;right:6px;width:28px;height:28px;display:none;background:#000c;color:var(--fg);border:1px solid #555;font:inherit;font-size:18px;line-height:24px;cursor:pointer;padding:0}
.cw:hover .pin,.cw .pin:focus{display:block}.cw .pin.on{display:block;background:var(--red);border-color:var(--red);font-size:14px}
.card .sub{font-size:12px;color:var(--mut)}.star{color:#ffd34d}
.bar{display:flex;flex-wrap:wrap;align-items:center;gap:8px 18px;color:var(--mut);font-size:14px;margin:10px 2px 16px}
.seg{display:inline-flex;border:1px solid var(--line)}.seg label{padding:3px 12px;cursor:pointer}.seg input{display:none}
.seg label:has(input:checked){background:#1d1d1d;color:var(--fg);box-shadow:inset 0 -2px 0 var(--red)}
details.filters{position:relative}details.filters summary{cursor:pointer;list-style:none;border:1px solid var(--line);padding:3px 12px}
details.filters summary::-webkit-details-marker{display:none}details.filters[open] summary{color:var(--fg)}
details.filters .panel{position:absolute;z-index:5;top:34px;left:0;min-width:520px;background:#0b0b0b;border:1px solid var(--line);padding:12px 14px}
details.filters .panel div{margin:6px 0}details.filters .panel label{margin-right:14px}
details.filters select{background:#0a0a0a;color:inherit;border:1px solid var(--line);font:inherit;padding:2px 6px}
.rhead{grid-column:1/-1;margin:0;font-size:13px;color:var(--mut)}.rhead details{display:inline}.rhead summary{display:inline;cursor:pointer;color:var(--mut);border-bottom:1px dotted #555}
.rhead .more p{margin:6px 0}
.keyhelp{position:fixed;inset:0;background:#000b;z-index:20;display:flex;align-items:center;justify-content:center}.keyhelp[hidden]{display:none}
.keyhelp>div{background:#0b0b0b;border:1px solid var(--line);border-top:2px solid var(--red);padding:18px 22px;min-width:420px}
.keyhelp td:first-child{color:var(--fg);white-space:nowrap;font-weight:700}
.mark{border:1px solid var(--line);border-left:3px solid #ffd34d;padding:6px 12px;margin:10px 0}.mark.ret{border-left-color:#8a6420}
.brow{display:grid;grid-template-columns:36px 300px minmax(0,1fr) auto;gap:14px;align-items:start;border-top:1px solid var(--line);padding:12px 0}
.brow img{width:100%;aspect-ratio:16/9;object-fit:contain;background:#111;display:block}.brow .n{font-size:22px;color:var(--red);text-align:right}
.brow textarea,.bbrief{width:100%;background:#0a0a0a;color:inherit;border:1px solid var(--line);font:inherit;font-size:14px;padding:6px 8px;resize:vertical}
.brow .acts{display:flex;flex-direction:column;gap:4px}.brow.sec{grid-template-columns:36px minmax(0,1fr) auto;border-top:2px solid var(--red)}
.brow.sec input{background:transparent;border:0;border-bottom:1px solid var(--line);color:var(--fg);font:inherit;font-size:20px;width:100%}
.brow[draggable=true]{cursor:grab}.brow.drag{opacity:.4}.brow.over{box-shadow:0 -3px 0 var(--red)}
.checks{border-left:3px solid #ffbf5f;padding:4px 10px;margin-top:8px;font-size:13px}.checks li{margin:3px 0}
.looks{display:flex;gap:6px;margin-top:6px;flex-wrap:wrap}.looks button{padding:0;border:1px solid var(--line);background:#111;cursor:pointer;width:120px}
.looks button img{width:100%;display:block;aspect-ratio:16/9;object-fit:contain}.looks button.cur{border-color:var(--red)}
.bname{font-size:30px;font-weight:700;background:transparent;border:0;border-bottom:1px solid var(--line);color:var(--fg);width:100%;font-family:inherit}
.show{position:fixed;inset:0;background:#000;display:flex;align-items:center;justify-content:center}.show img{max-width:100vw;max-height:100vh}
.show .no{position:fixed;bottom:10px;right:16px;color:#555;font-size:13px}
"""


KEY_HELP = """<div id="keyhelp" class="keyhelp" hidden><div><b>Keys</b><table>
<tr><td>/</td><td>Search, from any page</td></tr>
<tr><td>Enter</td><td>Ask Claude, when Match is “meaning”</td></tr>
<tr><td>F</td><td>Slide page: the slide full screen</td></tr>
<tr><td>S</td><td>Slide page: star or unstar the slide</td></tr>
<tr><td>B</td><td>Slide page: add the slide to the lightboard</td></tr>
<tr><td>← →</td><td>Lightboard show: previous and next slide</td></tr>
<tr><td>Y N 1–9 S U</td><td>Review: yes, no, tick looks, skip, undo</td></tr>
<tr><td>?</td><td>Show or hide this list (Esc closes it)</td></tr></table>
<p class="small muted">Point at a slide in any grid and press its “+” to add it to the lightboard.</p></div></div>"""

PAGE_JS = """<script>
function post(u,b){return fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)})
.then(r=>r.json().then(j=>r.ok?j:Promise.reject(j.error||('error '+r.status))))}
function markPins(){document.querySelectorAll('[data-pin]').forEach(b=>{const on=ONB.has(b.dataset.pin);b.classList.toggle('on',on);
b.textContent=on?'✓':'+';b.title=on?'On the lightboard: open it':'Add to the lightboard'})}
function pin(vid){if(ONB.has(vid)){location.href='/b/'+BOARD;return Promise.resolve(false)}
let go;if(BOARD)go=post('/api/board',{op:'add',id:BOARD,vid});else{const n=prompt('A name for your first lightboard (for example the client and date):');
if(n===null)return Promise.resolve(false);go=post('/api/board',{op:'create',name:n,vid}).then(j=>{location.reload();return j})}
return go.then(j=>{ONB.add(vid);const c=document.getElementById('chipn');if(c)c.textContent=j.n;markPins();return true})
.catch(e=>{if(String(e).includes('already')){ONB.add(vid);markPins();return true}alert('Not added: '+e);return false})}
document.addEventListener('click',e=>{const b=e.target.closest('[data-pin]');if(b){e.preventDefault();e.stopPropagation();pin(b.dataset.pin)}});
const KH=document.getElementById('keyhelp');
document.addEventListener('keydown',e=>{if(e.metaKey||e.ctrlKey||e.altKey||e.target.isContentEditable)return;
const typing=e.target.matches('textarea,input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit])');
if(typing||(e.target.matches('select')&&e.key!=='/'))return;
if(e.key==='Escape'&&!KH.hidden){KH.hidden=true}else if(e.key==='?'&&!document.getElementById('keys')){KH.hidden=!KH.hidden}
else if(e.key==='/'){const q=document.getElementById('q');e.preventDefault();if(q){q.focus();q.select()}else location.href='/'}});
KH.addEventListener('click',e=>{if(e.target===KH)KH.hidden=true});
document.getElementById('keylink').addEventListener('click',e=>{e.preventDefault();KH.hidden=false});
markPins();
</script>"""


def board_now() -> dict | None:
    """The lightboard that “+” adds to."""
    bid = B.current(DATA)
    return B.load(DATA, bid) if bid else None


def board_family(b: dict | None, m=None) -> list[str]:
    """Every version of every slide on a lightboard, so a slide shows as on it
    whichever of its looks or identical copies a page shows."""
    vs = B.vids(b) if b else []
    if not vs:
        return []
    try:
        if m is None:
            with contextlib.closing(conn()) as c:
                m = model(c)
        return sorted({x for v in vs for x in m.group_vids(m.group_key(v))} | set(vs))
    except (sqlite3.Error, OSError, KeyError):
        return vs


def page(title: str, body: str) -> bytes:
    n = review_count()
    review = f'<a href="/review">Review{f" ({n})" if n else ""}</a>'
    b = board_now()
    chip = (f'<a class="chip" href="/b/{b["id"]}" title="The lightboard that “+” adds to">▣ {E(b["name"][:40])} · '
            f'<span id="chipn">{len(B.slides(b))}</span></a>' if b else "")
    boot = (f"<script>const BOARD={json.dumps(b['id'] if b else None)},"
            f"ONB=new Set({json.dumps(board_family(b))});</script>")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{E(title)} · {E(settings.TITLE)}</title>
<style>{CSS}</style></head><body>
<header><a class="brand" href="/">{E(settings.TITLE.upper())}</a><nav><a href="/">Search</a><a href="/boards">Lightboards</a><a href="/decks">Decks</a>{review}<a href="/settings">Settings</a><a href="/about">About</a></nav>{chip}</header>
<main>{body}</main>
<footer>Slide Atlas v{VERSION} · <a href="/about#changelog">changelog</a> · <a href="#" id="keylink">keys (?)</a> · local only · labels:
{lab('observed')}{lab('derived')}{lab('inferred')}{lab('confirmed')}</footer>
{KEY_HELP}{boot}{ACT_JS}{PAGE_JS}</body></html>""".encode()


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

def tokens(q: str) -> list[str]:
    """Words as the index sees them: letters and digits; '_' separates."""
    out = []
    for t in re.findall(r"[^\W_]+", unicodedata.normalize("NFC", q[:500]).lower()):
        if t not in out:
            out.append(t)
    return out[:MAX_TOKENS]


def capped(q: str) -> bool:
    """True when the search had more words, or more text, than is used."""
    return len(q) > 500 or len(set(re.findall(r"[^\W_]+", unicodedata.normalize("NFC", q).lower()))) > MAX_TOKENS


def fts_query(toks: list[str]) -> str:
    # Words of 3+ letters also match as word beginnings. Shorter words must
    # match whole words: "AI" would otherwise also find aim, air and Airbnb,
    # and a one-letter beginning matches half the archive.
    return " ".join(f'"{t}"*' if len(t) > 2 else f'"{t}"' for t in toks)


# Where to search. Columns of the vfts and vtri indexes: title, body, notes,
# extra (alt text, chart text, SmartArt, footers) and decks (deck names).
SCOPES = {
    "all": ("everything", None),
    "slide": ("on the slide", "{title body extra}"),
    "title": ("titles", "{title}"),
    "notes": ("speaker notes", "{notes}"),
    "ai": ("AI description", None),
}


def scope_of(qs) -> str:
    s = qs.get("in", ["all"])[0]
    return s if s in SCOPES else "all"


def limit_to(cols: str | None, fq: str) -> str:
    return f"{cols} : ({fq})" if cols else fq


def match_cond(toks: list[str], cols: str | None) -> tuple[str, list, str, list]:
    """SQL conditions on v.vid for word matches and for word-part matches
    (letters inside longer words), limited to the given index columns."""
    fq = limit_to(cols, fts_query(toks))
    word = "v.vid IN (SELECT vid FROM vfts WHERE vfts MATCH ?)"
    tri = [t for t in toks if len(t) >= 3]
    short = [t for t in toks if len(t) < 3]
    if not tri:
        return word, [fq], "", []
    part = "v.vid IN (SELECT vid FROM vtri WHERE vtri MATCH ?) AND NOT " + word
    args: list = [limit_to(cols, " ".join(f'"{t}"' for t in tri)), fq]
    if short:
        part += " AND v.vid IN (SELECT vid FROM vfts WHERE vfts MATCH ?)"
        args.append(limit_to(cols, fts_query(short)))
    return word, [fq], part, args


def matching(c, toks: list[str], cols: str, vids: list[str]) -> set[str]:
    """Which of these slides match the search within the given columns."""
    if not vids:
        return set()
    word, wargs, part, pargs = match_cond(toks, cols)
    cond = f"({word})" + (f" OR ({part})" if part else "")
    marks = ",".join("?" * len(vids))
    return {r[0] for r in c.execute(f"SELECT v.vid FROM versions v WHERE v.vid IN ({marks}) AND ({cond})",
                                    (*vids, *wargs, *pargs))}


def lang_of_qs(qs) -> str:
    v = qs.get("lang", [""])[0]
    return v if v in D.LANGS or v in NO_LANG else ""


# Facet values for slides with no language: no typed text (and no AI
# reading of the picture), or text too thin to tell.
NO_LANG = {"notext": "no typed text", "unknown": "not sure"}


def lang_name(code: str | None) -> str:
    return D.LANGS.get(code or "", NO_LANG.get(code or "", "not sure"))


def lang_cond(m, code: str) -> str | None:
    """SQL condition on v.vid for slides in one language: the guess, with
    the owner's corrections applied. Codes and slide ids are checked before
    they are written into the SQL."""
    if code not in D.LANGS and code not in NO_LANG:
        return None
    fixed = {}
    for v in m.s.lang:
        for x in m.i.look_vids.get(m.i.look_of.get(v, v), [v]):
            if D.VID_RE.match(x):
                fixed[x] = m.lang(x)[0]
    to = [v for v, g in fixed.items() if g == code]
    away = [v for v, g in fixed.items() if g != code]
    q = lambda vs: ",".join(f"'{v}'" for v in vs)
    if code == "notext":
        base = "SELECT vid FROM lang WHERE lang IS NULL AND how = 'notext'"
    elif code == "unknown":
        base = "SELECT vid FROM lang WHERE lang IS NULL AND how != 'notext'"
    else:
        base = f"SELECT vid FROM lang WHERE lang = '{code}'"
    cond = f"(v.vid IN ({base})" + (f" AND v.vid NOT IN ({q(away)})" if away else "") + ")"
    return f"({cond} OR v.vid IN ({q(to)}))" if to else cond


AI_RANK = "bm25(cfts, 0, 4, 2, 2, 2)"
AI_MATCH = "v.vid IN (SELECT vid FROM ai.cfts WHERE cfts MATCH ?)"


def search(c, q: str, hidden: bool, mine: bool, scope: str = "all", limit: int = LIMIT, every: bool = False,
           lang: str = "", how: str = "words", star: bool = False, retired: bool = False) -> dict:
    toks = tokens(q)
    ai_ok = has_ai(c)
    if scope == "ai" and not ai_ok:
        scope = "all"
    cols = SCOPES.get(scope, SCOPES["all"])[1]
    where = []
    if not hidden:
        where.append("v.all_hidden = 0")
    marks = model(c).marks()   # ids come from the build, checked hex, safe to inline
    if not retired:
        gone = [v for v, t in marks.items() if t[0] == "retire"]
        if gone:
            where.append("v.vid NOT IN (" + ",".join(f"'{x}'" for x in gone) + ")")
    if star:
        where.append("v.vid IN (" + (",".join(f"'{v}'" for v, t in marks.items() if t[0] == "star") or "''") + ")")
    if mine:
        m = model(c)
        if len(m.own_decks) < len(m.i.decks):   # deck shas are hex, safe to inline
            keep = ",".join(f"'{x}'" for x in sorted(m.own_decks)) or "''"
            where.append(f"v.vid IN (SELECT content_hash FROM slides WHERE deck_sha IN ({keep}))")
    if lang and c.execute("SELECT 1 FROM sqlite_master WHERE name = 'lang'").fetchone():
        cond_l = lang_cond(model(c), lang)
        if cond_l:
            where.append(cond_l)
    w = (" AND " + " AND ".join(where)) if where else ""
    base = ("SELECT v.*, s.thumb, s.body, s.deck_sha, d.name AS deck_name FROM versions v "
            "JOIN slides s ON s.id = v.rep_slide JOIN decks d ON d.sha = s.deck_sha ")
    empty = {"results": [], "total": 0, "words": 0, "partial": 0}
    if not toks:
        if q.strip():
            return {**empty, "note": "There are no letters or digits in that search. Type a word."}
        rows = c.execute(base + "WHERE 1=1" + w + " ORDER BY v.last_date DESC, v.n_decks DESC LIMIT ?", (limit,)).fetchall()
        total = c.execute("SELECT count(*) FROM versions v WHERE 1=1" + w).fetchone()[0]
        out = with_lang(c, [dict(r) for r in rows])
        return {"results": out if every else collapse(c, out, lang), "listed": len(out), "total": total, "words": 0,
                "partial": 0}
    fallback = None
    if how == "meaning" and settings.MEANING != "off":
        if settings.MEANING == "claude":
            res = by_claude(c, q, base, w, limit, every, lang)
        else:
            res = by_meaning(c, q, base, w, limit, every, lang)
        if "fallback" not in res:
            return res
        fallback = res["fallback"]
    deadline = time.monotonic() + QUERY_SECONDS
    c.set_progress_handler(lambda: int(time.monotonic() > deadline), 20000)
    try:
        if scope == "ai":
            fq = fts_query(toks)
            out = [dict(r, found="ai") for r in c.execute(
                base + f"JOIN (SELECT vid, {AI_RANK} AS r FROM ai.cfts WHERE cfts MATCH ?) f ON f.vid = v.vid"
                " WHERE 1=1" + w + " ORDER BY f.r LIMIT ?", (fq, limit))]
            n = c.execute("SELECT count(*) FROM versions v WHERE " + AI_MATCH + w, (fq,)).fetchone()[0]
            listed = len(out)
            out = with_lang(c, out)
            if not every and out:
                out = collapse(c, out, lang)
            return {"results": with_captions(c, out), "listed": listed, "total": n, "words": n, "partial": 0,
                    "capped": capped(q), "fallback": fallback}
        word_match, wargs, cond, args = match_cond(toks, cols)
        fq = wargs[0]
        rows = c.execute(
            base + "JOIN (SELECT vid, bm25(vfts, 0, 6, 3, 1, 1, 0.5) AS r FROM vfts WHERE vfts MATCH ?) f ON f.vid = v.vid"
            " WHERE 1=1" + w + " ORDER BY f.r LIMIT ?", (fq, limit)).fetchall()
        words = c.execute("SELECT count(*) FROM versions v WHERE " + word_match + w, (fq,)).fetchone()[0]
        out = [dict(r) for r in rows]
        # Slides that match only through their AI description (in any
        # language the description is written in, mostly English).
        ai_only = 0
        if scope == "all" and ai_ok:
            fq_ai = fts_query(toks)
            ai_cond = AI_MATCH + " AND NOT " + word_match
            ai_only = c.execute("SELECT count(*) FROM versions v WHERE " + ai_cond + w, (fq_ai, fq)).fetchone()[0]
            room = limit - len(out)
            if ai_only and room > 0:
                for r in c.execute(base + f"JOIN (SELECT vid, {AI_RANK} AS r FROM ai.cfts WHERE cfts MATCH ?) f"
                                   " ON f.vid = v.vid WHERE NOT " + word_match + w + " ORDER BY f.r LIMIT ?",
                                   (fq_ai, fq, room)):
                    out.append(dict(r, found="ai"))
            if cond:
                cond += " AND NOT " + AI_MATCH
                args = [*args, fq_ai]
        # Word-part (substring) matches for words of 3+ letters, e.g. inside
        # Swedish compounds: slides that contain the letters but do not match
        # as words. Shorter words such as "AI" must still match as words.
        partial = 0
        if cond:
            partial = c.execute("SELECT count(*) FROM versions v WHERE " + cond + w, args).fetchone()[0]
            room = limit - len(out)
            if partial and room > 0:
                for r in c.execute(base + "WHERE " + cond + w + " ORDER BY v.last_date DESC LIMIT ?", (*args, room)):
                    d = dict(r)
                    d["partial"] = True
                    out.append(d)
        if scope == "all" and out:
            # Say when a slide was found only through its notes or deck name.
            vids = [r["vid"] for r in out if r.get("found") != "ai"]
            on_slide = matching(c, toks, SCOPES["slide"][1], vids)
            in_notes = matching(c, toks, SCOPES["notes"][1], vids) - on_slide
            for r in out:
                if r.get("found") == "ai":
                    continue
                if r["vid"] in in_notes:
                    r["found"] = "notes"
                elif r["vid"] not in on_slide:
                    r["found"] = "elsewhere"
    except sqlite3.OperationalError as e:
        if "interrupt" in str(e).lower():
            return {**empty, "error": "That search took too long. Use fewer or longer words."}
        raise
    finally:
        c.set_progress_handler(None, 0)
    listed = len(out)
    out = with_lang(c, out)
    if not every and out:
        out = collapse(c, out, lang)
    return {"results": with_captions(c, out), "listed": listed, "total": words + partial + ai_only, "words": words,
            "partial": partial, "ai": ai_only, "capped": capped(q), "fallback": fallback}


def by_meaning(c, q: str, base: str, w: str, limit: int, every: bool, lang: str) -> dict:
    """Slides ranked by closeness in meaning to the search: the search and each
    slide's AI description and text are compared as embeddings (bge-m3 in
    LM Studio, on this Mac). Returns {"fallback": reason} when that is not
    possible, and the caller searches by words instead."""
    if not has_ai(c) or not AI.vectors(DATA)[0]:
        return {"fallback": "no slide has an embedding yet (run python3 -I atlas/ai.py with LM Studio open)"}
    try:
        qv = AI.embed([" ".join(q.split())[:2000]], timeout=30)[0]
    except AI.Unavailable as e:
        return {"fallback": str(e)}
    ranked = AI.rank(qv, DATA)
    top = [(s, v) for s, v in ranked[:max(limit * 10, 1500)] if D.VID_RE.match(v)]
    score = {v: s for s, v in top}
    keep = ",".join(f"'{v}'" for _, v in top) or "''"   # checked hex ids, safe to inline
    rows = [dict(r) for r in c.execute(base + f"WHERE v.vid IN ({keep})" + w)]
    rows.sort(key=lambda r: -score[r["vid"]])
    out = [dict(r, found="meaning", score=round(score[r["vid"]], 3)) for r in rows[:limit]]
    searched = c.execute("SELECT count(*) FROM versions v WHERE v.vid IN (SELECT vid FROM ai.emb)" + w).fetchone()[0]
    everyone = c.execute("SELECT count(*) FROM versions v WHERE 1=1" + w).fetchone()[0]
    listed = len(out)
    out = with_lang(c, out)
    if not every and out:
        out = collapse(c, out, lang)
    return {"results": with_captions(c, out), "listed": listed, "total": listed, "words": 0, "partial": 0,
            "meaning": True, "searched": searched, "unsearched": everyone - searched}


CLAUDE_CANDIDATES = 120
_ASKED: dict = {}
_ASKED_LOCK = threading.Lock()


def remember(key: tuple, fn):
    """A small in-memory cache of Claude's answers, so the same search again
    (a reload, a filter switched back) costs nothing and answers at once."""
    with _ASKED_LOCK:
        if key in _ASKED:
            return _ASKED[key], True
    v = fn()
    with _ASKED_LOCK:
        if len(_ASKED) > 400:
            _ASKED.clear()
        _ASKED[key] = v
    return v, False


def term_query(terms: list[str]) -> str:
    """An FTS5 query for any of the terms: each one a phrase; a last word of
    4+ letters also matches as a word beginning (Swedish compounds)."""
    parts = []
    for t in terms:
        toks = tokens(t)[:4]
        if toks:
            star = "*" if len(toks[-1]) >= 4 else ""
            parts.append('"' + " ".join(toks) + '"' + star)
    return " OR ".join(dict.fromkeys(parts))


def by_claude(c, q: str, base: str, w: str, limit: int, every: bool, lang: str) -> dict:
    """Slides chosen by Claude for the meaning of the search (online.py):
    Claude lists words to look for, word search collects candidates from the
    slide text and the AI descriptions, and Claude picks and orders the ones
    that fit. Returns {"fallback": reason} when Claude cannot be asked."""
    t0 = time.monotonic()
    key_q = " ".join(q.lower().split())[:500]
    try:
        (exp, f1), hit1 = remember(("expand", settings.CLAUDE_MODEL, key_q), lambda: ONLINE.expand(q))
    except ONLINE.Unavailable as e:
        return {"fallback": str(e)}
    terms = exp["terms"]
    fq = term_query([q] + terms)
    if not fq:
        return {"fallback": "Claude suggested no words to look for"}
    m = model(c)
    deadline = time.monotonic() + QUERY_SECONDS
    c.set_progress_handler(lambda: int(time.monotonic() > deadline), 20000)
    try:
        text = [r[0] for r in c.execute(
            "SELECT v.vid FROM versions v JOIN (SELECT vid, bm25(vfts, 0, 6, 3, 1, 1, 0.5) AS r FROM vfts WHERE vfts MATCH ?) f"
            " ON f.vid = v.vid WHERE 1=1" + w + " ORDER BY f.r LIMIT 600", (limit_to(SCOPES["slide"][1], fq),))]
        desc = [r[0] for r in c.execute(
            f"SELECT v.vid FROM versions v JOIN (SELECT vid, {AI_RANK} AS r FROM ai.cfts WHERE cfts MATCH ?) f"
            " ON f.vid = v.vid WHERE 1=1" + w + " ORDER BY f.r LIMIT 600", (fq,))] if has_ai(c) else []
    except sqlite3.OperationalError as e:
        if "interrupt" in str(e).lower():
            return {"fallback": "collecting candidates took too long"}
        raise
    finally:
        c.set_progress_handler(None, 0)
    # Text matches and description matches by turns; one slide per look.
    cands, looks = [], set()
    for i in range(max(len(text), len(desc))):
        for lst in (text, desc):
            if i < len(lst):
                look = m.i.look_of.get(lst[i], lst[i])
                if look not in looks:
                    looks.add(look)
                    cands.append(lst[i])
        if len(cands) >= CLAUDE_CANDIDATES:
            break
    cands = cands[:CLAUDE_CANDIDATES]
    info = {"engine": "claude", "intent": exp["intent"], "terms": terms, "candidates": len(cands),
            "model": f1.get("served_by") or settings.CLAUDE_MODEL, "cost_usd": 0.0 if hit1 else f1["cost_usd"]}
    if not cands:
        info["seconds"] = round(time.monotonic() - t0, 1)
        return {"results": [], "listed": 0, "total": 0, "words": 0, "partial": 0, "claude": info}
    marks = ",".join("?" * len(cands))
    facts = {r["vid"]: r for r in c.execute(
        "SELECT v.vid, v.title, s.body, v.first_date, v.last_date FROM versions v JOIN slides s ON s.id = v.rep_slide"
        f" WHERE v.vid IN ({marks})", cands)}
    caps = {}
    if has_ai(c):
        caps = {r["vid"]: r for r in c.execute(f"SELECT vid, caption, topics FROM ai.captions WHERE vid IN ({marks})", cands)}
    sent = []
    for v in cands:
        f = facts[v]
        cp = caps.get(v)
        a, b = (f["first_date"] or "")[:4], (f["last_date"] or "")[:4]
        lg = m.lang(v)[0]
        sent.append({"title": " ".join((f["title"] or "").split())[:160],
                     "text": " ".join((f["body"] or "").split())[:300],
                     "caption": " ".join((cp["caption"] or "").split())[:400] if cp else "",
                     "topics": json.loads(cp["topics"] or "[]")[:8] if cp else [],
                     "lang": lang_name(lg) if lg else "", "years": a if a == b else f"{a}–{b}"})
    try:
        (picks, f2), hit2 = remember(("pick", settings.CLAUDE_MODEL, key_q, tuple(cands)),
                                     lambda: ONLINE.pick(q, exp["intent"], sent))
    except ONLINE.Unavailable as e:
        return {"fallback": str(e)}
    info["cost_usd"] += 0.0 if hit2 else f2["cost_usd"]
    info["cached"] = hit1 and hit2
    why = {cands[i]: r for i, r in picks}
    order = [cands[i] for i, _ in picks]
    rows = {}
    if order:
        rows = {r["vid"]: dict(r) for r in c.execute(base + f"WHERE v.vid IN ({','.join('?' * len(order))})" + w, order)}
    out = [dict(rows[v], found="claude", why=why[v]) for v in order if v in rows][:limit]
    listed = len(out)
    out = with_lang(c, out)
    if not every and out:
        out = collapse(c, out, lang)
    info["seconds"] = round(time.monotonic() - t0, 1)
    return {"results": with_captions(c, out), "listed": listed, "total": listed, "words": 0, "partial": 0, "claude": info}


def with_captions(c, rows: list[dict]) -> list[dict]:
    """The AI description of each card's slide, where there is one."""
    if not rows or not has_ai(c):
        return rows
    vids = [r["vid"] for r in rows]
    cap = dict(c.execute(f"SELECT vid, caption FROM ai.captions WHERE vid IN ({','.join('?' * len(vids))})", vids))
    for r in rows:
        r["caption"] = cap.get(r["vid"])
    return rows


FACE_SQL = ("SELECT v.*, s.thumb, s.body, s.deck_sha, d.name AS deck_name FROM versions v JOIN slides s ON s.id = v.rep_slide"
            " JOIN decks d ON d.sha = s.deck_sha WHERE v.vid = ?")


def dress(m, r: dict) -> dict:
    """What a card shows besides the slide itself: language and your mark."""
    r["lang"], r["lang_label"], _ = m.lang(r["vid"])
    r["mark"] = (m.mark(r["vid"]) or (None,))[0]
    return r


def with_lang(c, rows: list[dict]) -> list[dict]:
    m = model(c)
    for r in rows:
        dress(m, r)
    return rows


def collapse(c, rows: list[dict], lang: str = "") -> list[dict]:
    """Show a confirmed family, or a set of identical-looking copies when the
    owner has said those count as one slide, once: as its go-to look, with
    the decks and dates of all its versions. With a language filter, the
    look shown is one in that language."""
    m = model(c)
    out, seen = [], {}
    for r in rows:
        k = m.group_key(r["vid"])
        if k in seen:
            seen[k]["folded"] += 1
            continue
        vids = m.group_vids(k)
        if k[0] != "vid" and len(vids) > 1:
            face = m.face(k)
            if lang and m.lang(face)[0] != lang:
                face = r["vid"]
            f = c.execute(FACE_SQL, (face,)).fetchone()
            d = dict(f) if f else dict(r)
            for x in ("partial", "found", "score", "why"):
                if x in r:
                    d[x] = r[x]
            sp = m.i.span(vids)
            dress(m, d)
            d["langs"] = sorted({m.lang(x)[0] for x in vids} - {None})
            d.update(n_decks=len(sp["decks"]), first_date=sp["first"], last_date=sp["last"], group=k[0],
                     n_versions=len(vids), n_looks=len({m.i.look_of[v] for v in vids}), matched=r["vid"])
            r = d
        r["folded"] = 0
        seen[k] = r
        out.append(r)
    return out


def years(r: dict) -> str:
    a, b = (r.get("first_date") or "")[:4], (r.get("last_date") or "")[:4]
    if not a:
        return "date unknown"
    return a if not b or b == a else f"{a}–{b}"


def card(r: dict) -> str:
    """A slide in a grid: picture, title, years and decks, and one line on why
    it is here. The labelled facts are on the slide page."""
    vid = E(r["vid"])
    title = r.get("title") or (r.get("body") or "").split("\n")[0] or "(no text)"
    sub = [years(r)]
    if (r.get("first_date") or "") > today():
        sub.append('<span class="warn">planned</span>')
    elif (r.get("last_date") or "") > today():
        sub.append('<span class="warn">latest use planned</span>')
    sub.append(plural(r["n_decks"], "deck"))
    if r.get("group") == "fam" and r.get("n_looks", 1) > 1:
        sub.append(plural(r["n_looks"], "look"))
    if r.get("mark") == "retire":
        sub.append('<span class="warn">retired</span>')
    star = '<span class="star" title="Starred by you">★</span> ' if r.get("mark") == "star" else ""
    cap = r.get("caption")
    why = ""
    if r.get("why"):
        why = f'<div class="why">{E(r["why"])}</div>'
    elif r.get("found") == "notes":
        why = '<div class="why warn">only in the speaker notes</div>'
    elif r.get("found") == "elsewhere":
        why = '<div class="why warn">not on the slide: in the deck name or notes</div>'
    elif r.get("partial"):
        why = '<div class="why warn">your letters inside a longer word</div>'
    elif r.get("found") == "ai" and cap:
        why = f'<div class="cap">{E(cap)}</div>'
    elif r.get("found") == "meaning":
        why = (f'<div class="why" title="Closeness in meaning, from about 0.3 (unrelated) to 1 (the same)">closeness '
               f'{r["score"]:.2f}</div>' + (f'<div class="cap">{E(cap)}</div>' if cap else ""))
    tip = ((cap + " (AI description, inferred)\n") if cap else "") + \
        "Years: earliest and latest dates of the decks it is in (inferred)."
    img = f'<img loading="lazy" src="{R(r["thumb"])}" alt="">' if r.get("thumb") else '<img alt="">'
    return (f'<div class="cw"><a class="card" href="/v/{vid}" title="{E(tip)}">{img}<div class="m">'
            f'<div class="t">{star}{E(title[:120])}</div><div class="sub">{" · ".join(sub)}</div>{why}</div></a>'
            f'<button class="pin" type="button" data-pin="{vid}">+</button></div>')


def results_html(res: dict) -> str:
    if res.get("error"):
        return f'<p class="warn">{E(res["error"])}</p>'
    if res.get("note"):
        return f'<p class="muted">{E(res["note"])}</p>'
    n, total = res.get("listed", len(res["results"])), res["total"]
    shown = len(res["results"])
    line, more, warn = [], [], ""
    if res.get("fallback"):
        warn = (f'<p class="rhead warn">Search by meaning is not available: {E(res["fallback"])}. '
                f'Showing word matches instead.</p>')
    cl = res.get("claude")
    if cl:
        intent = cl["intent"].rstrip(". ")
        line.append(f'Picked by {E(ONLINE.model_name(cl["model"]))} for <i>{E(intent)}</i>')
        line.append("answered before, no new cost" if cl.get("cached") else f'{cl["seconds"]} s, about ${cl["cost_usd"]:.4f}')
        more.append(f'Best first {ai_lab()}. Claude chose from {plural(cl["candidates"], "candidate slide")} that have '
                    f'any of these words in their text or AI description: {E(", ".join(cl["terms"][:24]))}. Sent to '
                    f'Anthropic: your search, and each candidate’s title, AI description and some of its text.')
    elif res.get("meaning"):
        line.append("Closest in meaning first")
        more.append(f'{ai_lab()} Your words are compared with each slide’s AI description and text by '
                    f'{E(settings.EMBED_MODEL)} in LM Studio, on this Mac. {plural(res["searched"], "slide")} searched'
                    + (f'; {plural(res["unsearched"], "slide")} without an AI description left out' if res["unsearched"] else "")
                    + '. Every slide gets a closeness, so the list never runs out: look at the numbers.')
    if n:
        head = plural(shown, "slide")
        if total > n:
            head = f"Showing {head} · {total} versions match"
        elif n > shown:
            head += f" · {n} versions"
        line.insert(0, head)
    if total > n:
        more.append("Add a word to narrow the list.")
    if res.get("partial"):
        w, pt = res["words"], res["partial"]
        shown_parts = sum(1 for r in res["results"] if r.get("partial"))
        tail = "" if shown_parts == pt else (" Only the first are listed." if shown_parts else " They are not listed; add a word to narrow it.")
        line.append(f'{pt} inside longer words')
        more.append(f'{w} {"slide has" if w == 1 else "slides have"} your words as whole words or word beginnings. '
                    f'{pt} more {"has" if pt == 1 else "have"} your letters inside longer words, listed after them.{tail}')
    if res.get("ai"):
        line.append(f'{res["ai"]} only in the AI description')
        more.append(f'{plural(res["ai"], "slide")} {"matches" if res["ai"] == 1 else "match"} only through '
                    f'{"its" if res["ai"] == 1 else "their"} AI description {ai_lab()}, listed after the slides that have your words.')
    if res.get("capped"):
        more.append(f"Only the first {MAX_TOKENS} words of your search were used.")
    if n > shown:
        more.append(f'{plural(shown, "card")} for {n} matching versions: slides you confirmed as one, and identical copies '
                    f'if you said they count as one, are shown once. Tick “show every copy” under Filters to list them all.')
    more.append(f'Years on the cards are the earliest and latest dates of the decks a slide is in {lab("inferred")}. '
                f'Point at a card for its AI description; press “+” to add it to the lightboard.')
    head = warn
    if line or more:
        how = ('<details><summary>how?</summary><div class="more">' + "".join(f"<p>{x}</p>" for x in more)
               + '</div></details>')
        head += f'<div class="rhead">{" · ".join(line)} {how}</div>'
    if not n and cl:
        return head + ('<p class="muted">Claude found no slide that fits among the candidates. Try other words, '
                       'or Match: words.</p>')
    if not n:
        return head + '<p class="muted">No slides match.</p>'
    return head + "".join(card(r) for r in res["results"])


def mine_note(c) -> str:
    m = model(c)
    out = len(m.i.decks) - len(m.own_decks)
    ask = len(m.owner_cards())
    if not out:
        return ""
    return (f'leaves out {plural(out, "deck")}: someone else’s, or unclear'
            + (f'; <a href="/review">{ask} to review</a>' if ask else '') + ".")


def home(c, qs) -> bytes:
    q = qs.get("q", [""])[0]
    meta = dict(c.execute("SELECT key, value FROM meta").fetchall())
    lg = lang_of_qs(qs)
    hw = how_of(qs)
    ai_ok = has_ai(c)
    res = search(c, q, flag(qs, "hidden"), mine_flag(qs), scope_of(qs), every=flag(qs, "all"), lang=lg, how=hw,
                 star=flag(qs, "star"), retired=flag(qs, "retired"))
    sc = scope_of(qs)
    counts = json.loads(meta.get("lang_counts") or "{}")
    langs = [("", "any language")] + [(k, f"{lang_name(k)} ({n})") for k, n in counts.items() if n]
    lang_sel = "".join(f'<option value="{E(k)}" {"selected" if k == lg else ""}>{E(v)}</option>' for k, v in langs)
    scopes = " ".join(f'<label><input type="radio" name="in" value="{k}" {"checked" if k == sc else ""}> {E(v[0])}</label>'
                      for k, v in SCOPES.items() if k != "ai" or ai_ok)
    tip = ("Meaning asks Claude online to find slides on the same subject in other words or languages: type, then "
           "press Enter, and give it a few seconds." if settings.MEANING == "claude" else
           "Meaning finds slides on the same subject in other words or languages; it needs LM Studio running.")
    seg = (f'<span class="seg" id="how" title="{E(tip)}"><label><input type="radio" name="how" value="words" '
           f'{"checked" if hw == "words" else ""}>Words</label><label><input type="radio" name="how" value="meaning" '
           f'{"checked" if hw == "meaning" else ""}>Meaning</label></span>' if meaning_ready(c) else "")
    active = sum([bool(lg), sc != "all" and hw != "meaning", flag(qs, "star"), flag(qs, "retired"),
                  flag(qs, "hidden"), flag(qs, "all")])
    chk = lambda name, text: (f'<label><input type="checkbox" name="{name}" value="1" id="{name}" '
                              f'{"checked" if flag(qs, name) else ""}> {text}</label>')
    body = f"""
<form action="/" autocomplete="off" id="f"><input class="search" id="q" name="q" value="{E(q)}" placeholder="Find a slide…" autofocus>
<div class="bar">{seg}
<label><input type="hidden" name="mine" value="0"><input type="checkbox" name="mine" value="1" id="mine" {"checked" if mine_flag(qs) else ""}> Only mine</label>
<details class="filters" id="filters"><summary>Filters{f" ({active})" if active else ""}</summary><div class="panel">
<div id="scope" {'style="display:none"' if hw == "meaning" else ""}>Search in: {scopes}</div>
<div>Language {lab('inferred')}: <select name="lang" id="lang">{lang_sel}</select></div>
<div>{chk("star", '<span class="star">★</span> starred only')} {chk("retired", "include retired slides")}</div>
<div>{chk("hidden", "include slides hidden everywhere")} {chk("all", "show every copy")}</div>
<div class="small muted">“Only mine” {mine_note(c) or "leaves out no deck"}</div></div></details>
</div></form>
<div class="grid" id="res">{results_html(res)}</div>
<script>
const q=document.getElementById('q'),res=document.getElementById('res');let t,seq=0;const ASK={json.dumps(settings.MEANING == "claude")};
function meaning(){{const h=document.querySelector('#how input:checked');return !!(h&&h.value==='meaning')}}
function count(){{let n=0;const lg=document.getElementById('lang').value;if(lg)n++;const sc=document.querySelector('#scope input:checked');
if(!meaning()&&sc&&sc.value!=='all')n++;for(const k of['star','retired','hidden','all'])if(document.getElementById(k).checked)n++;
document.querySelector('#filters summary').textContent='Filters'+(n?' ('+n+')':'')}}
function run(){{const p=new URLSearchParams({{q:q.value}});const sc=document.querySelector('#scope input:checked');const m=meaning();
document.getElementById('scope').style.display=m?'none':'';if(document.getElementById('how'))p.set('how',m?'meaning':'words');
if(!m&&sc&&sc.value!=='all')p.set('in',sc.value);p.set('mine',document.getElementById('mine').checked?'1':'0');
const lg=document.getElementById('lang').value;if(lg)p.set('lang',lg);
for(const k of['star','retired','hidden','all'])if(document.getElementById(k).checked)p.set(k,'1');count();history.replaceState(null,'','/?'+p);
const my=++seq;if(m&&ASK&&q.value.trim())res.innerHTML='<p class="muted">Asking Claude…</p>';fetch('/api/search?'+p).then(r=>r.ok?r.text():Promise.reject(r.status))
.then(h=>{{if(my===seq){{res.innerHTML=h;markPins()}}}}).catch(e=>{{if(my===seq)res.innerHTML='<p class="warn">Search failed ('+e+').</p>'}})}}
q.addEventListener('input',()=>{{clearTimeout(t);if(meaning()&&ASK){{seq++;res.innerHTML=q.value.trim()?'<p class="muted">Press Enter to ask Claude.</p>':'';return}}t=setTimeout(run,meaning()?350:120)}});
document.getElementById('f').addEventListener('submit',e=>{{e.preventDefault();clearTimeout(t);run()}});
document.querySelectorAll('#mine,#star,#retired,#hidden,#all,#lang,#scope input,#how input').forEach(e=>e.addEventListener('change',run));
document.addEventListener('click',e=>{{const d=document.getElementById('filters');if(d.open&&!d.contains(e.target))d.open=false}});
</script>"""
    return page("Search", body)


# ---------------------------------------------------------------------------
# Version (slide) page
# ---------------------------------------------------------------------------

def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def basis_lab(b: str | None) -> str:
    b = b or ""
    if b.startswith("date in file name"):
        return f"{E(b)} {lab('observed')}, used as the deck's date {lab('inferred')}"
    if b.startswith("last saved"):
        return f"{E(b)} {lab('observed')}, used as the deck's date {lab('inferred')}"
    if b.startswith("date stamped inside"):
        return f"{E(b)} {lab('observed')}, used as the deck's date {lab('inferred')}"
    return E(b)


def preview_notes(dropped: list[str]) -> str:
    missing = [x for x in dropped if not x.startswith(("embedded font", "blank-looking", "symbol characters"))]
    fonts = sorted({x.split(" skipped")[0].replace("embedded font ", "") for x in dropped if x.startswith("embedded font")})
    out = ""
    if missing:
        out += (f'<div class="warn small">Preview is missing content {lab("derived")}: not drawn: {E(", ".join(missing))}.'
                f' The original slide has it; check the file.</div>')
    if any(x.startswith("blank-looking") for x in dropped):
        out += (f'<div class="warn small">The preview may be missing the slide’s text {lab("inferred")}. '
                f'Basis: the preview is almost one flat colour although the slide has text. The text is listed on the right.</div>')
    if any(x.startswith("symbol characters") for x in dropped):
        out += (f'<div class="warn small">Some symbol characters may be missing from the preview {lab("derived")}: '
                f'the slide uses symbol-font codes the preview cannot translate. Check the original.</div>')
    if fonts:
        out += (f'<div class="small muted">Different font in preview {lab("derived")}: the deck embeds {E(", ".join(fonts))} '
                f'in a format the renderer cannot read, so a similar font is used. Letter shapes and line breaks may differ from the original.</div>')
    return out


def with_same(vid: str, r: dict, m=None) -> str:
    """A result card with a button that records both as one slide."""
    if m is not None:
        dress(m, r)
    return f'<div>{card(r)}<button class="btn mini" {act_attr({"op": "same", "a": vid, "b": r["vid"]})}>+ same slide</button></div>'


def version_page(c, vid: str) -> bytes | None:
    v = c.execute("SELECT * FROM versions WHERE vid = ?", (vid,)).fetchone()
    if not v:
        return None
    rep = c.execute("SELECT * FROM slides WHERE id = ?", (v["rep_slide"],)).fetchone()
    inst = c.execute(
        "SELECT s.*, d.name, d.best_date, d.best_date_basis, d.author_is_owner FROM slides s JOIN decks d ON d.sha = s.deck_sha"
        " WHERE s.content_hash = ? ORDER BY d.best_date DESC, s.idx", (vid,)).fetchall()
    title = rep["title"] or (rep["body"] or "").split("\n")[0] or "(no text on slide)"
    m = model(c)
    look = m.i.look_of.get(vid, vid)
    mates = [x for x in m.i.look_vids.get(look, []) if x != vid]
    lg, lg_label, lg_basis = m.lang(vid)
    opts = "".join(f'<option value="{k}" {"selected" if k == lg else ""}>{E(n)}</option>' for k, n in D.LANGS.items())
    lang_html = (f'<div>Language of the slide text: <b>{E(D.LANGS.get(lg, "not known"))}</b> {lab(lg_label)}'
                 f'<div class="small muted">{E(lg_basis[:200])}</div>'
                 f'<div class="small">Wrong? <select id="setlang"><option value="">correct it…</option>{opts}</select> '
                 f'<span class="muted">applies to this slide and its identical-looking copies</span></div></div>'
                 f'<script>document.getElementById("setlang").addEventListener("change",e=>{{if(e.target.value)'
                 f'actReload({{op:"lang",vid:{json.dumps(vid)},lang:e.target.value}}).catch(()=>{{}})}})</script>')

    def mate_card(x):
        r = dict(c.execute(FACE_SQL, (x,)).fetchone())
        dress(m, r)
        return f'<div>{card(r)}<button class="btn mini" {act_attr({"op": "split", "a": vid, "b": x})}>not the same slide</button></div>'
    split_note = ("<p class=\"small warn\">You said some of these are not the same slide, so they are not counted as one.</p>"
                  if look in m.split else "")

    rows = "".join(
        f'<tr class="{"hid" if i["hidden"] else ""}"><td><a href="/d/{E(i["deck_sha"])}">{E(i["name"])}</a></td>'
        f'<td>slide {i["idx"]}{" · hidden" if i["hidden"] else ""}</td><td>{E(i["best_date"] or "?")}'
        f'{PLANNED if (i["best_date"] or "") > today() else ""}</td>'
        f'<td class="small">{basis_lab(i["best_date_basis"])}</td></tr>' for i in inst)
    notes = sorted({i["notes"] for i in inst if i["notes"]})
    notes_html = "".join(f'<div class="pre">{E(n)}</div>' for n in notes) or '<p class="muted">No speaker notes.</p>'
    footers = sorted({i["footer"] for i in inst if i["footer"]})
    designs = {}
    for i in inst:
        if i["dhash"] and i["thumb"] and i["dhash"] not in designs:
            designs[i["dhash"]] = i
    design_html = ""
    if len(designs) > 1:
        design_html = (f'<h2>Same content, {len(designs)} different looks {lab("derived")}</h2><div class="deckgrid">' +
                       "".join(f'<a class="card" href="/d/{E(i["deck_sha"])}"><img src="{R(i["thumb"])}"><div class="m">{E(i["name"])}</div></a>'
                               for i in designs.values()) + "</div>")
    same_text = []
    if v["norm_text_hash"]:
        same_text = c.execute(
            "SELECT v.*, s.thumb, s.body, d.name AS deck_name FROM versions v JOIN slides s ON s.id=v.rep_slide JOIN decks d ON d.sha=s.deck_sha"
            " WHERE v.norm_text_hash = ? AND v.vid != ? ORDER BY v.last_date DESC LIMIT 24", (v["norm_text_hash"], vid)).fetchall()
        same_text = [r for r in same_text if r["vid"] not in mates]
    similar = []
    if v["dhash"] and not v["flat"]:
        cands = c.execute("SELECT vid, dhash FROM versions WHERE dhash IS NOT NULL AND flat = 0 AND vid != ?", (vid,)).fetchall()
        near = sorted((hamming(v["dhash"], r["dhash"]), r["vid"]) for r in cands)
        near = [(d, x) for d, x in near if d <= 6 and x not in {s["vid"] for s in same_text} and x not in mates][:12]
        for d, x in near:
            r = dict(c.execute("SELECT v.*, s.thumb, s.body FROM versions v JOIN slides s ON s.id=v.rep_slide WHERE v.vid=?", (x,)).fetchone())
            r["dist"] = d
            similar.append(r)
    charts = json.loads(rep["charts"] or "[]")
    chart_html = ""
    for ch in charts:
        ser = "".join(f'<div><b>{E(str(s.get("name") or "series"))}</b>: ' +
                      E(", ".join(f"{a} = {b}" for a, b in zip(s.get("categories", []), s.get("values", [])))[:600]) + "</div>"
                      for s in ch.get("series", []))
        chart_html += f'<div class="pre"><b>{E(ch.get("title") or "Chart")}</b> {E(", ".join(ch.get("types", [])))}{ser}</div>'
    approx = preview_notes(json.loads(rep["dropped"] or "[]"))
    alt = rep["alt"]
    others = not any(i["deck_sha"] in m.own_decks for i in inst)
    body = f"""
<div class="two"><div>
<img class="big" id="big" src="{R(rep['full'])}" alt="">
<div style="margin-top:10px"><button class="btn" onclick="document.getElementById('big').requestFullscreen()">Present (F)</button>
<a class="btn" href="/d/{E(rep['deck_sha'])}#s{rep['idx']}">Open deck</a>{mark_buttons(m, vid)}</div>{approx}
</div><div class="facts">
<h1>{E(title[:200])}</h1>
{mark_note(m, vid)}
<div>Appears <b>{v['n_instances']}</b> time{"s" if v['n_instances'] != 1 else ""} in <b>{v['n_decks']}</b> deck{"s" if v['n_decks'] != 1 else ""} {lab('derived')}</div>
<div>First seen <b>{E(v['first_date'] or '?')}</b>, last seen <b>{E(v['last_date'] or '?')}</b> {lab('inferred')}
<div class="small muted">Earliest and latest of the dates of the decks it appears in. A deck's date comes from its file name, else its last save, else a date stamped inside the file. The basis for each deck is in the table below.</div>{future_note(v['last_date'])}</div>
{lang_html}
{family_box(m, vid)}
{'<div class="warn">Possibly someone else’s material ' + lab('inferred') + '<div class="small muted">None of the decks it appears in is yours, by your answer or the estimate. Each deck page says why.</div></div>' if others else ''}
{describe_ai(c, vid)}
<h2>Text on the slide {lab('observed')}</h2><div class="pre">{E((rep['title'] or '') + (chr(10) if rep['title'] else '') + (rep['body'] or '')) or '(none)'}</div>
{f'<h2>Footer, date and slide number {lab("observed")}</h2><div class="pre small">{E(chr(10).join(footers))}</div>' if footers else ''}
<h2>Speaker notes {lab('observed')}</h2><p class="small muted">As stored in the file. Accuracy not checked: notes may have been copied from other slides or generated.</p>{notes_html}
{f'<h2>Alt text {lab("observed")}</h2><div class="pre">{E(alt)}</div>' if alt else ''}
{f'<h2>Chart data {lab("observed")}</h2>{chart_html}' if chart_html else ''}
{f'<h2>SmartArt text {lab("observed")}</h2><div class="pre">{E(rep["smartart"])}</div>' if rep['smartart'] else ''}
<h2>Fingerprint {lab('derived')}</h2><div class="small muted" style="word-break:break-all">{E(vid)}</div>
</div></div>
<h2>Where it appears {lab('observed')}</h2><table><tr><th>Deck</th><th>Position</th><th>Deck date</th><th>Date basis</th></tr>{rows}</table>
{design_html}
{f'<h2>Identical-looking copies {lab("derived")}</h2><p class="small muted">The same words, and each picture within 4 of 64 fingerprint bits of another copy. They count as one slide if you said so in Review. Use “not the same slide” for an exception, such as a progress slide with a different step marked.</p>' + split_note + '<div class="grid">' + ''.join(mate_card(x) for x in mates[:24]) + '</div>' if mates else ''}
{f'<h2>Same words, different version {lab("derived")}</h2><p class="small muted">Identical text once case and punctuation are ignored (footers, dates and slide numbers left out); the design, images or notes differ.</p><div class="grid">' + ''.join(with_same(vid, dict(r), m) for r in same_text) + '</div>' if same_text else ''}
{close_in_meaning(c, m, vid, set(mates) | {s["vid"] for s in same_text} | {s["vid"] for s in similar})}
{f'<h2>Similar layout (often just the same template) {lab("derived")}</h2><p class="small muted">Rendered slides differ in at most 6 of 64 picture fingerprint bits, whatever their words. Mostly the same template; sometimes the same slide edited or translated. Use “+ same slide” for those. Previews that are almost one flat colour are left out.</p><div class="grid">' + ''.join(with_same(vid, r, m) for r in similar) + '</div>' if similar else ''}
<script>document.addEventListener('keydown',e=>{{if(e.metaKey||e.ctrlKey||e.altKey||e.repeat||e.target.matches('input,select,textarea'))return;
const k=e.key.toLowerCase();if(k==='f')document.getElementById('big').requestFullscreen();
else if(k==='s')document.getElementById('starbtn').click();else if(k==='b')document.getElementById('boardbtn').click()}});
document.getElementById('retirebtn').addEventListener('click',()=>{{const on=document.getElementById('retirebtn').dataset.on==='1';
if(on)return actReload({{op:'mark',vid:{json.dumps(vid)},value:'none'}}).catch(()=>{{}});
const why=prompt('Retire this slide: it is left out of search unless you ask for retired slides. Why? (optional, for example “numbers out of date”)');
if(why!==null)actReload({{op:'mark',vid:{json.dumps(vid)},value:'retire',note:why}}).catch(()=>{{}})}});
document.getElementById('boardbtn').addEventListener('click',()=>{{pin({json.dumps(vid)}).then(ok=>{{if(ok)document.getElementById('boardbtn').textContent='✓ On the lightboard'}})}});
</script>
"""
    return page(title[:60], body)


def mark_buttons(m, vid: str) -> str:
    mk = m.mark(vid)
    v = mk[0] if mk else None
    star = (f'<button class="btn" id="starbtn" {act_attr({"op": "mark", "vid": vid, "value": "none" if v == "star" else "star"})}>'
            + ("★ Starred" if v == "star" else "☆ Star (S)") + "</button>")
    on = vid in board_family(board_now(), m)
    board = f'<button class="btn" id="boardbtn">{"✓ On the lightboard" if on else "+ Lightboard (B)"}</button>'
    retire = (f'<button class="btn" id="retirebtn" data-on="{"1" if v == "retire" else "0"}">'
              + ("Bring back" if v == "retire" else "Retire") + "</button>")
    return star + board + retire


def mark_note(m, vid: str) -> str:
    mk = m.mark(vid)
    if not mk:
        return ""
    v, at, note = mk
    when = nice_date(at)
    if v == "star":
        return f'<div class="mark"><span class="star">★</span> Starred by you on {when} {lab("confirmed")}</div>'
    return (f'<div class="mark ret">Retired by you on {when}{": " + E(note) if note else ""} {lab("confirmed")}'
            f'<div class="small muted">Left out of search unless you tick “include retired slides” under Filters.</div></div>')


def nice_date(at: str | None) -> str:
    try:
        d = dt.date.fromisoformat((at or "")[:10])
        return f"{d.day} {d:%B %Y}"
    except ValueError:
        return "an unknown date"


def describe_ai(c, vid: str) -> str:
    """The slide's AI description, with what it was made from."""
    if not has_ai(c):
        return ""
    r = c.execute("SELECT * FROM ai.captions WHERE vid = ?", (vid,)).fetchone()
    if not r:
        return f'<h2>Description {ai_lab()}</h2><p class="small muted">No AI description for this slide yet.</p>'
    topics = json.loads(r["topics"] or "[]")
    names = json.loads(r["names"] or "[]")
    link = lambda t: f'<a href="/?{E(urllib.parse.urlencode({"q": t, "in": "ai"}))}">{E(t)}</a>'
    rows = []
    if r["message"]:
        rows.append(f'<div><span class="k">Point:</span> {E(r["message"])}</div>')
    if r["visual"]:
        rows.append(f'<div><span class="k">Picture:</span> {E(r["visual"])}</div>')
    kind = " · ".join(x for x in (f'<span class="k">Kind:</span> {E(r["kind"])}' if r["kind"] else "",
                                  f'<span class="k">Language:</span> {E(r["language"])}' if r["language"] else "") if x)
    if kind:
        rows.append(f"<div>{kind}</div>")
    if topics:
        rows.append(f'<div><span class="k">Topics:</span> {", ".join(link(t) for t in topics)}</div>')
    if names:
        rows.append(f'<div><span class="k">Names and logos seen:</span> {", ".join(link(t) for t in names)}</div>')
    if r["unclear"]:
        rows.append(f'<div><span class="k">Unclear:</span> {E(r["unclear"])}</div>')
    made = (f'Written by {E(AI.model_name(r["model"]))} on {nice_date(r["at"])} from the slide picture, its text, alt text '
            f'and speaker notes, and the deck’s date, {E(AI.PROMPT_NOTES.get(r["prompt"], "prompt " + (r["prompt"] or "?")))}. '
            'It can misread or miss things. Topics and names search the AI descriptions.')
    return (f'<h2>Description {ai_lab()}</h2><div class="desc"><div class="lead">{E(r["caption"])}</div>{"".join(rows)}</div>'
            f'<div class="small muted" style="margin-top:6px">{made}</div>')


def close_in_meaning(c, m, vid: str, skip: set) -> str:
    """Slides whose AI descriptions and text are closest to this slide's."""
    if not has_ai(c):
        return ""
    q = AI.vector_of(vid, DATA)
    if q is None:
        return ""
    own = [r[0] for r in c.execute("SELECT DISTINCT deck_sha FROM slides WHERE content_hash = ?", (vid,))]
    same_deck = f"SELECT 1 FROM slides WHERE content_hash = ? AND deck_sha IN ({','.join('?' * len(own))}) LIMIT 1"
    out, seen = [], set()
    for s, x in AI.rank(q, DATA):
        if x == vid or x in skip or not D.VID_RE.match(x):
            continue
        k = m.group_key(x)
        if k in seen or k == m.group_key(vid):
            continue
        seen.add(k)
        if own and c.execute(same_deck, (x, *own)).fetchone():
            continue
        f = c.execute(FACE_SQL, (x,)).fetchone()
        if not f:
            continue
        out.append(dress(m, dict(f, found="meaning", score=round(s, 3))))
        if len(out) == 12:
            break
    if not out:
        return ""
    out = with_captions(c, out)
    return (f'<h2>Close in meaning {ai_lab()}</h2><p class="small muted">Slides whose AI descriptions and text are closest '
            f'to this one’s, by {E(settings.EMBED_MODEL)} on this Mac: often the same subject in another deck, design or '
            f'language. Slides from the same decks, and slides already listed above, are left out.</p><div class="grid">' + "".join(card(r) for r in out) + "</div>")


# ---------------------------------------------------------------------------
# Decisions: which slides are one slide (families)
# ---------------------------------------------------------------------------

DECIDE_LOCK = threading.Lock()
ACT_JS = """<script>
function act(b){return fetch('/api/decide',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)})
.then(r=>r.json().then(j=>{if(!r.ok)throw j.error||('error '+r.status);return j}))
.catch(e=>{alert('Not saved: '+e);throw e})}
function actReload(b){return act(b).then(()=>location.reload())}
document.addEventListener('click',e=>{const b=e.target.closest('[data-act]');if(b){e.preventDefault();actReload(JSON.parse(b.dataset.act)).catch(()=>{})}});
</script>"""


def model(c) -> D.Model:
    return D.Model(D.load(DECISIONS), D.index(c, DB))


def last_event(m) -> dict | None:
    """The newest decision still in force (what U undoes)."""
    return next((e for e in reversed(m.s.events) if e["op"] != "undo" and e["id"] not in m.s.undone), None)


def rule_open(m) -> bool:
    return "twins" not in m.s.rules and m.i.meta.get("twin_sets") not in (None, "0")


def review_count() -> int | None:
    try:
        with contextlib.closing(conn()) as c:
            m = model(c)
            return len(m.open_cards()) + rule_open(m) + len(m.owner_cards())
    except Exception:
        return None


def plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def was(n: int) -> str:
    return "was" if n == 1 else "were"


def span(first: str | None, last: str | None) -> str:
    a, b = first or "?", last or "?"
    return E(a) if a == b else f"{E(a)} → {E(b)}"


def act_attr(body: dict) -> str:
    return f'data-act="{E(json.dumps(body))}"'


def describe(e: dict | None, m) -> str:
    if not e:
        return "an unknown decision"

    def name(vids):
        v = next((x for x in vids or [] if x in m.i.v), None)
        return f"“{m.i.title(v)[:60]}”" if v else "slides not in this build"

    def looks(vids):
        return len({m.i.look_of.get(v, v) for v in vids})

    op = e.get("op")
    if op == "rule":
        return f"Identical-looking copies count as one slide: {'yes' if e.get('value') else 'no'}"
    if op == "family":
        out = []
        if e.get("in"):
            out.append(f"One slide: {plural(looks(e['in']), 'look')} joined a family ({name(e['in'])})")
        if e.get("out"):
            out.append(f"{plural(looks(e['out']), 'look')} kept out of a family ({name(e['out'])})")
        return "; ".join(out)
    if op == "lang":
        return f"Language set to {D.LANGS.get(e.get('lang'), e.get('lang'))} for {name(e.get('in'))}"
    if op == "different" and (e.get("basis") or {}).get("from") == "copies":
        return f"Not the same slide: identical-looking copies {name((e.get('groups') or [[]])[0])} kept apart"
    if op == "different":
        g = e.get("groups") or [[]]
        return f"Different slides: {plural(len(g), 'group')} kept apart ({name(g[0])} and others)"
    if op == "prefer":
        return f"Go-to look set to {name([e.get('vid')])}"
    if op == "owner":
        ds = e.get("decks") or []
        nm = (e.get("names") or {}).get(ds[0]) if ds else None
        nm = nm or (m.i.decks.get(ds[0], {}).get("name") if ds else None) or "a deck"
        more = f" (and {plural(len(ds) - 1, 'more deck')} with the same name)" if len(ds) > 1 else ""
        return f"Deck “{nm[:60]}”{more}: {D.OWNER.get(e.get('value'), e.get('value'))}"
    if op == "mark":
        what = {"star": "Starred", "retire": "Retired", "none": "Star or retirement taken off"}.get(e.get("value"), "Marked")
        return f"{what}: {name(e.get('in'))}" + (f" ({e['note'][:80]})" if e.get("note") else "")
    if op == "undo":
        return "Undo of: " + describe(m.s.by_id.get(e.get("ref")), m)
    return str(op)


def expand(body: dict, m) -> tuple[dict | None, str | None]:
    """Turn a page's request into the decision event to store."""
    op = body.get("op")
    if op == "card":
        card = next((x for x in m.open_cards() if x["sid"] == body.get("sid")), None)
        if not card:
            return None, "this card is already decided; reload the page"
        units = card["units"]
        # The page sends the looks it showed: after a rebuild or another
        # decision the same number can mean other slides, so refuse instead.
        if body.get("units") != [list(u) for u in units]:
            return None, "this card has changed since the page was opened; reload the page"
        keep = body.get("keep")
        if not isinstance(keep, list) or not all(isinstance(i, int) for i in keep):
            return None, "bad 'keep'"
        keep = sorted({i for i in keep if 0 <= i < len(units)})
        basis = {"card": card["kind"], "suggestion": card["sid"],
                 "links": [[p["look"], p["kind"], p["score"]] for p in card["sugg"]["looks"]],
                 "config": json.loads(m.i.meta.get("families_config") or "{}")}
        if body.get("answer") == "no":
            return {"op": "different", "groups": [sorted(m.unit_vids(u)) for u in units], "basis": basis}, None
        if body.get("answer") != "yes":
            return None, "answer must be yes or no"
        kept = [units[i] for i in keep]
        dropped = [u for i, u in enumerate(units) if i not in keep]
        if len(kept) < 2:
            groups = ([sorted(set().union(*(m.unit_vids(u) for u in kept)))] if kept else [])
            groups += [sorted(m.unit_vids(u)) for u in dropped]
            return {"op": "different", "groups": groups, "basis": basis}, None
        fams = [u for u in kept if u[0] == "fam"]
        target = max(fams, key=lambda u: len(m.fam_vids(u[1]))) if fams else None
        ev = {"op": "family", "in": sorted(set().union(*(m.unit_vids(u) for u in kept if u != target))), "basis": basis}
        if target:
            ev["fam"] = target[1]
        if dropped:
            ev["out"] = sorted(set().union(*(m.unit_vids(u) for u in dropped)))
        # The page sends go only when it should be stored: you changed the
        # radio, or leaving it would not give the look shown ticked.
        go = body.get("go")
        if isinstance(go, str) and go in m.i.look_of:
            same_look = m.i.look_vids[m.i.look_of[go]]
            pick = go if go in ev["in"] else next((x for x in same_look if x in ev["in"]), None)
            if not pick and target:
                pick = next((x for x in same_look if m.s.fam_of.get(x) == target[1]), None)
            if pick:
                ev["go"] = pick
                basis["go"] = "chosen"
        return ev, None
    if op == "same":
        a, b = body.get("a"), body.get("b")
        if not (isinstance(a, str) and isinstance(b, str) and a in m.i.v and b in m.i.v):
            return None, "unknown slide"
        fa, fb = m.fam(a), m.fam(b)
        la, lb = m.i.look_vids[m.i.look_of[a]], m.i.look_vids[m.i.look_of[b]]
        basis = {"from": "slide page"}
        if fa and fa == fb:
            return None, "these are already one slide"
        if fa and fb:
            big, small = (fa, fb) if len(m.fam_vids(fa)) >= len(m.fam_vids(fb)) else (fb, fa)
            return {"op": "family", "fam": big, "in": m.fam_vids(small), "basis": basis}, None
        if fa or fb:
            f, other = (fa, lb) if fa else (fb, la)
            return {"op": "family", "fam": f, "in": sorted(other), "basis": basis}, None
        return {"op": "family", "in": sorted(set(la) | set(lb)), "basis": basis}, None
    if op == "remove":
        v = body.get("vid")
        f = m.fam(v) if isinstance(v, str) and v in m.i.v else None
        if not f:
            return None, "that slide is not in a family"
        out = sorted(x for x in m.i.look_vids[m.i.look_of[v]] if m.fam(x) == f)
        return {"op": "family", "fam": f, "out": out, "basis": {"from": "slide page"}}, None
    if op == "prefer":
        f, v = body.get("fam"), body.get("vid")
        if not (isinstance(f, str) and isinstance(v, str) and f in m.fams and v in m.i.v and m.fam(v) == f):
            return None, "that slide is not in that family"
        mine = [x for x in m.i.look_vids[m.i.look_of[v]] if m.s.fam_of.get(x) == f]
        if mine:
            return {"op": "prefer", "fam": f, "vid": mine[0]}, None
        return {"op": "family", "fam": f, "in": [v], "go": v}, None
    if op == "undo":
        ref = body.get("ref")
        if ref == "last":
            last = last_event(m)
            if not last:
                return None, "nothing to undo"
            # The page says which decision was last when it was shown, so a
            # second press (or a stale tab) cannot undo an older one as well.
            if body.get("seen") != last["id"]:
                return None, "your last decision has already changed; reload the page"
            ref = last["id"]
        return {"op": "undo", "ref": ref}, None
    if op == "rule":
        return {k: body[k] for k in ("op", "name", "value") if k in body}, None
    if op == "owner":
        sha, value = body.get("deck"), body.get("value")
        if not (isinstance(sha, str) and sha in m.i.decks):
            return None, "unknown deck"
        frm = body.get("from") or "deck page"
        if frm == "card" and sha in m.s.owner:
            return None, "this deck is already answered; reload the page"
        g = m.i.guess.get(sha, {})
        # "Also" covers only unanswered decks with the same name as this one.
        nm = (m.i.decks[sha]["name"] or "").lower()
        also = body.get("also") if isinstance(body.get("also"), list) else []
        also = [x for x in dict.fromkeys(also) if isinstance(x, str) and x in m.i.decks and x != sha
                and (m.i.decks[x]["name"] or "").lower() == nm and x not in m.s.owner][:50]
        decks = [x for x in [sha] + also if m.s.owner.get(x) != value]
        if not decks:
            return None, "this deck already has that answer; reload the page"
        return {"op": "owner", "decks": decks, "value": value, "names": {x: m.i.decks[x]["name"] for x in decks},
                "basis": {"from": frm, "guess": g.get("guess"), "why": g.get("why"),
                          "guesses": {x: m.i.guess.get(x, {}).get("guess") for x in decks}}}, None
    if op == "lang":
        v, code = body.get("vid"), body.get("lang")
        if not (isinstance(v, str) and v in m.i.v):
            return None, "unknown slide"
        guess = m.i.lang.get(v, (None, "none", ""))
        return {"op": "lang", "in": sorted(m.i.look_vids[m.i.look_of[v]]), "lang": code,
                "basis": {"from": "slide page", "guess": guess[0], "guess_how": guess[1]}}, None
    if op == "mark":
        v, value = body.get("vid"), body.get("value")
        if not (isinstance(v, str) and v in m.i.v):
            return None, "unknown slide"
        ev = {"op": "mark", "in": sorted(m.group_vids(m.group_key(v))), "value": value,
              "basis": {"from": "slide page", "was": (m.mark(v) or (None,))[0]}}
        note = body.get("note")
        if isinstance(note, str) and note.strip():
            ev["note"] = note.strip()[:500]
        return ev, None
    if op == "split":
        a, b = body.get("a"), body.get("b")
        if not (isinstance(a, str) and isinstance(b, str) and a in m.i.v and b in m.i.v and a != b
                and m.i.look_of[a] == m.i.look_of[b]):
            return None, "these are not identical-looking copies"
        return {"op": "different", "groups": [[a], [b]], "basis": {"from": "copies"}}, None
    return None, "unknown decision"


def decide(body) -> tuple[int, dict]:
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    with DECIDE_LOCK, contextlib.closing(conn()) as c:
        m = model(c)
        ev, err = expand(body, m)
        if err:
            return (409 if "reload" in err else 400), {"error": err}
        err = D.validate(ev, m.s, c)
        if err:
            return 400, {"error": err}
        e = D.make_event(ev, m.s, c, VERSION)
        D.append(DECISIONS, e)
        m2 = model(c)
        if e["id"] not in m2.s.by_id:
            return 500, {"error": "written, but the decision file could not be read back; see the About page"}
        return 200, {"ok": True, "id": e["id"], "said": describe(e, m2)}


def slide_text(m, v: str) -> str:
    return ((m.i.v[v]["title"] or "") + "\n" + (m.i.v[v]["body"] or "")).strip()


def toast_for(m, qs) -> str:
    done = qs.get("done", [""])[0]
    e = m.s.by_id.get(done)
    if not e:
        return ""
    if e["op"] == "undo":
        return f'<div class="toast">{E(describe(e, m))}</div>'
    if done in m.s.undone:
        return f'<div class="toast">Undone: {E(describe(e, m))}</div>'
    return f'<div class="toast">Saved: {E(describe(e, m))}. <span class="muted">Press U to undo.</span></div>'


REVIEW_JS = """<script>
const SID=%s,SKIP=%s,UNITS=%s,LAST=%s,GO0=%s;let ready=false;setTimeout(()=>ready=true,400);
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload()});
function to(extra){location.href='/review?'+new URLSearchParams(Object.assign({skip:SKIP.join(',')},extra))}
function send(b){if(!ready)return;ready=false;act(b).then(j=>to({done:j.id})).catch(e=>{if(String(e).includes('reload'))location.reload();else ready=true})}
function answer(a){if(SID==='rule')return send({op:'rule',name:'twins',value:a==='yes'});
const keep=[...document.querySelectorAll('.keep')].filter(x=>x.checked).map(x=>+x.value);
const g=document.querySelector('input[name=go]:checked');send({op:'card',sid:SID,answer:a,keep,units:UNITS,go:g&&g.value!==GO0?g.value:null})}
function skip(){if(!ready)return;ready=false;to({skip:SKIP.filter(s=>s!==String(SID)).concat([String(SID)]).join(',')})}
function undo(){send({op:'undo',ref:'last',seen:LAST})}
document.querySelectorAll('.keep').forEach(x=>x.addEventListener('change',()=>x.closest('.unit').classList.toggle('off',!x.checked)));
for(const[id,f]of[['yes',()=>answer('yes')],['no',()=>answer('no')],['skip',skip],['undo',undo]]){const b=document.getElementById(id);if(b)b.onclick=f}
document.addEventListener('keydown',e=>{if(!ready||e.repeat||e.metaKey||e.ctrlKey||e.altKey||e.target.matches('input[type=text],input[type=search],textarea'))return;
const k=e.key.toLowerCase();if(k==='y')answer('yes');else if(k==='n')answer('no');else if(k==='s')skip();else if(k==='u')undo();
else if(k==='o'){const a=document.querySelector('.unit a');if(a)window.open(a.href)}
else if(k==='?'){document.getElementById('keys').classList.toggle('warn')}
else if(/^[1-9]$/.test(k)){const b=document.querySelectorAll('.keep')[+k-1];if(b){b.checked=!b.checked;b.dispatchEvent(new Event('change'))}}});
</script>"""

REVIEW_BUTTONS = """<div><button class="btn" id="yes">Y · {yes}</button><button class="btn" id="no">N · {no}</button>
<button class="btn" id="skip">S · Skip for now</button><button class="btn" id="undo">U · Undo last</button> <a href="/review/history">History</a></div>
<div class="keys" id="keys">Keys: Y yes · N no · {extra}S skip · U undo your last decision · O open the newest look · ? highlight this line</div>"""


def family_card(m, card: dict, total: int, skip: list[str]) -> str:
    units = []
    for i, u in enumerate(card["units"]):
        vids = m.unit_vids(u)
        units.append({"i": i, "u": u, "vids": vids, "face": m.face(u), "span": m.i.span(vids)})
    units.sort(key=lambda x: (x["span"]["last"] or "", x["face"]), reverse=True)
    ref = units[0]
    # Pre-tick the go-to look you chose for the family, if you chose one;
    # otherwise the newest complete look. Only a changed radio is stored.
    fams = [u[1] for u in card["units"] if u[0] == "fam"]
    target = max(fams, key=lambda f: len(m.fam_vids(f))) if fams else None
    face, chosen = m.go_to(target) if target else (None, False)
    go_default = face if chosen else m.default_face([x["face"] for x in units])
    # Leaving the radio alone stores nothing only when that gives the ticked
    # look anyway; otherwise the ticked look is sent and stored.
    all_looks = sorted({m.i.look_of[v] for x in units for v in x["vids"]})
    go_0 = go_default if chosen or go_default == m.default_face(all_looks) else None
    tiles = []
    for k, x in enumerate(units, 1):
        v, sp = m.i.v[x["face"]], x["span"]
        if x["u"][0] == "fam":
            what = f'One slide you confirmed, {plural(len(m.looks_of_fam(x["u"][1])), "look")} {lab("confirmed")}'
        elif len(x["vids"]) > 1:
            what = f'{plural(len(x["vids"]), "identical-looking copy", "identical-looking copies")} {lab("derived")}'
        else:
            what = "One version"
        xl, xlab, _ = m.lang(x["face"])
        if xl:
            what += f' · {E(D.LANGS.get(xl, xl))} {lab(xlab)}'
        own = bool(sp["decks"] & m.own_decks)
        rl = m.lang(ref["face"])[0]
        if x is ref:
            diff = '<div class="small muted">The newest look.</div>'
        elif xl and rl and xl != rl and "none" not in (xl, rl):
            diff = (f'<div class="small muted">In {E(D.LANGS.get(xl, xl))}, the newest in {E(D.LANGS.get(rl, rl))}: '
                    f'not compared word by word.</div>')
        else:
            spans, more = D.word_diff(slide_text(m, x["face"]), slide_text(m, ref["face"]))
            words = " ".join(f'<span class="{kind}">{E(t)}</span>' if kind in ("del", "add") else E(t) for kind, t in spans)
            diff = (f'<div class="small">{D.share(slide_text(m, x["face"]), slide_text(m, ref["face"]))}% of words shared with the '
                    f'newest {lab("derived")}. Changes to reach the newest: {words or "none in the words (design only)"}'
                    f'{" and " + plural(more, "more change") if more else ""}.</div>')
        tiles.append(f'''<div class="unit"><span class="n">{k if k <= 9 else ""}</span>
<label><input type="checkbox" class="keep" value="{x["i"]}" checked> part of this slide</label>
<label style="margin-left:14px"><input type="radio" name="go" value="{E(x["face"])}" {"checked" if x["face"] == go_default else ""}> go-to look</label>
<a href="/v/{E(x["face"])}" target="_blank" style="border:0"><img loading="lazy" src="{R(v["full"] or v["thumb"])}" alt=""></a>
<div class="small">{what} · {plural(len(sp["decks"]), "deck")} · {span(sp["first"], sp["last"])} {lab("inferred")}{"" if own else ' · <span class="warn">possibly someone else’s</span>'}</div>
{diff}</div>''')
    warn = ""
    if card["sugg"]["together"]:
        items = "; ".join(f'“{E(m.i.title(a)[:40])}” and “{E(m.i.title(b)[:40])}” in {E(m.i.decks.get(sha, {}).get("name", "a deck"))} '
                          f'(slides {i} and {j})' for a, b, sha, i, j in card["sugg"]["together"][:3])
        warn = (f'<div class="warn small" style="margin-top:8px">Some of these are shown together in one talk {lab("observed")}: {items}. '
                f'They may be a sequence or a build rather than versions.</div>')
    kinds = {p["kind"] for p in card["sugg"]["looks"]}
    reasons = []
    if "same_words" in kinds:
        reasons.append("the same words appear in different designs")
    if "edited" in kinds:
        reasons.append("the wording overlaps: at least half of the words are shared")
    if "translation" in kinds:
        reasons.append("the same slide seems to appear in another language: a similar layout or a shared picture, "
                       "shared names, lines of similar length and the same numbers")
    why = "; ".join(reasons) or "the slides are linked"
    q = {"new": "Are these the same slide?", "join": "Do these belong to a slide you already confirmed?",
         "merge": "Are these confirmed slides one and the same?"}[card["kind"]]
    return f"""<h1>{q}</h1>
<p class="muted">{plural(total, "card")} to review · suggestion #{card['sid']} {lab('inferred')}</p>
<div class="facts small"><div><b>Decide:</b> whether these {len(units)} looks are versions of one slide.</div>
<div><b>Why suggested:</b> {why} {lab('inferred' if 'translation' in kinds else 'derived')}. Matching uses the text on the slide, not the notes.</div>
<div><b>Yes:</b> they become one slide {lab('confirmed')}. Search shows the go-to look once, with all their decks and dates. Untick a look, or press its number, to leave it out.</div>
<div><b>No:</b> they stay separate slides, and this card does not come back.</div></div>{warn}
<div class="units">{''.join(tiles)}</div>
{REVIEW_BUTTONS.format(yes="Same slide", no="Different slides", extra="1–9 leave a look out or back in · ")}
{REVIEW_JS % (card['sid'], json.dumps(skip), json.dumps([list(u) for u in card['units']]), json.dumps((last_event(m) or {}).get('id')), json.dumps(go_0))}"""


OWNER_JS = """<script>
const DECK=%s,SKIP=%s,LAST=%s;let ready=false;setTimeout(()=>ready=true,400);
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload()});
function to(extra){location.href='/review?'+new URLSearchParams(Object.assign({skip:SKIP.join(',')},extra))}
function send(b){if(!ready)return;ready=false;act(b).then(j=>to({done:j.id})).catch(e=>{if(String(e).includes('reload'))location.reload();else ready=true})}
function answer(v){send({op:'owner',deck:DECK,value:v,from:'card',also:[...document.querySelectorAll('.also:checked')].map(x=>x.value)})}
function skip(){if(!ready)return;ready=false;to({skip:SKIP.filter(s=>s!=='d'+DECK).concat(['d'+DECK]).join(',')})}
function undo(){send({op:'undo',ref:'last',seen:LAST})}
for(const[id,f]of[['yes',()=>answer('mine')],['no',()=>answer('others')],['mixed',()=>answer('mixed')],['skip',skip],['undo',undo]]){const b=document.getElementById(id);if(b)b.onclick=f}
document.addEventListener('keydown',e=>{if(!ready||e.repeat||e.metaKey||e.ctrlKey||e.altKey||e.target.matches('input[type=text],input[type=search],textarea'))return;
const k=e.key.toLowerCase();if(k==='y')answer('mine');else if(k==='n')answer('others');else if(k==='m')answer('mixed');
else if(k==='s')skip();else if(k==='u')undo();else if(k==='o')window.open('/d/'+DECK);
else if(k==='?'){document.getElementById('keys').classList.toggle('warn')}});
</script>"""


def owner_card(c, m, sha: str, total: int, skip: list[str]) -> str:
    d = c.execute("SELECT * FROM decks WHERE sha = ?", (sha,)).fetchone()
    g = m.i.guess[sha]
    files = [r[0] for r in c.execute("SELECT path FROM deck_files WHERE sha = ? ORDER BY path", (sha,))]
    slides = c.execute("SELECT idx, thumb, hidden FROM slides WHERE deck_sha = ? ORDER BY idx", (sha,)).fetchall()
    step = max(1, len(slides) // 12)
    shown = slides[::step][:12]
    tiles = "".join(f'<a class="card{" hid" if x["hidden"] else ""}" href="/d/{E(sha)}#s{x["idx"]}" target="_blank">'
                    f'<img loading="lazy" src="{R(x["thumb"])}" alt=""><div class="m">{x["idx"]}</div></a>' for x in shown)
    # Other unanswered decks with the same name, each with its own box. A box
    # is ticked only when the two decks share most of their slides.
    looks = lambda x: [m.i.look_of.get(r[0], r[0]) for r in c.execute("SELECT content_hash FROM slides WHERE deck_sha = ?", (x,))]
    mine_l = set(looks(sha))
    same = [x for x in m.owner_cards() if x != sha and "d" + x not in skip
            and (m.i.decks[x]["name"] or "").lower() == (d["name"] or "").lower()][:50]
    rows = []
    for x in same:
        lx = looks(x)
        both = sum(1 for lk in lx if lk in mine_l)
        close = len(mine_l & set(lx)) >= 0.8 * max(len(mine_l), len(set(lx)), 1)
        gx = {"mine": "probably yours", "others": "probably someone else’s", "unsure": "unclear"}[m.i.guess[x]["guess"]]
        rows.append(f'<div><label><input type="checkbox" class="also" value="{E(x)}"{" checked" if close else ""}> '
                    f'{E(m.i.decks[x]["date"] or "no date")} · {both} of its {plural(len(lx), "slide")} also in this deck '
                    f'{lab("derived")} · estimate: {gx}</label> <a href="/d/{E(x)}" target="_blank">open</a></div>')
    also = (f'<div style="margin-top:6px"><b>Other files with the same name:</b> a ticked one gets the same answer. '
            f'Ticked when they share most of their slides.{"".join(rows)}</div>') if rows else ""
    guess = {"mine": "probably yours", "others": "probably someone else’s", "unsure": "unclear"}[g["guess"]]
    paths = "".join(f'<div class="small" style="word-break:break-all">{E(f)}</div>' for f in files[:3])
    more = f'<div class="small muted">and {plural(len(files) - 3, "more copy", "more copies")}</div>' if len(files) > 3 else ""
    return f"""<h1>Is this your deck?</h1>
<p class="muted">{plural(total, "card")} to review · deck {len(m.owner_cards()) and m.owner_cards().index(sha) + 1} of {len(m.owner_cards())} to place</p>
<h2 style="margin-top:0"><a href="/d/{E(sha)}" target="_blank">{E(d["name"])}</a></h2>
<div class="facts small">
<div>{E(d["best_date"] or "no date")} {lab("inferred")} · {plural(d["slide_count"] or 0, "slide")} {lab("observed")}{(" · company field: " + E(d["company"])) if d["company"] else ""}</div>
<div>Author: <b>{E(d["creator"] or "none recorded")}</b> · last saved by: <b>{E(d["last_modified_by"] or "none recorded")}</b> {lab("observed")}</div>
<div><b>Estimate:</b> {guess} {lab("inferred")}, because {E("; ".join(g["why"]))}.</div>
<div><b>Yes:</b> it counts as your deck {lab("confirmed")}; search shows its slides with “only slides from your own decks” ticked.</div>
<div><b>No:</b> someone else’s; with the box ticked, search leaves out slides found only in decks like this. Nothing is deleted.</div>
<div><b>Mixed:</b> yours and someone else’s slides together; it counts as yours in search and is marked mixed.</div>
{paths}{more}{also}</div>
<div class="deckgrid" style="margin:14px 0;grid-template-columns:repeat(auto-fill,minmax(150px,1fr))">{tiles}</div>
<div><button class="btn" id="yes">Y · Mine</button><button class="btn" id="no">N · Someone else’s</button><button class="btn" id="mixed">M · Mixed</button>
<button class="btn" id="skip">S · Skip for now</button><button class="btn" id="undo">U · Undo last</button> <a href="/review/history">History</a></div>
<div class="keys" id="keys">Keys: Y mine · N someone else’s · M mixed · S skip · U undo your last decision · O open the whole deck · ? highlight this line</div>
{OWNER_JS % (json.dumps(sha), json.dumps(skip), json.dumps((last_event(m) or {}).get('id')))}"""


def owner_box(m, sha: str) -> str:
    """Whose deck, with buttons to say so, for the deck page."""
    v, how = m.owner[sha]
    g = m.i.guess.get(sha, {})
    said = {"mine": "Your deck", "others": "Someone else’s deck", "mixed": "Mixed: yours and someone else’s",
            "unsure": "Unclear whose deck this is"}[v]
    why = (f'<div class="small muted">Estimate: {E("; ".join(g.get("why") or []))}.</div>' if how == "inferred"
           else f'<div class="small muted">You said so. The estimate was: {E("; ".join(g.get("why") or []))}.</div>')
    btns = "".join(f'<button class="btn mini" {act_attr({"op": "owner", "deck": sha, "value": k})}>{E(t)}</button> '
                   for k, t in (("mine", "Mine"), ("others", "Someone else’s"), ("mixed", "Mixed")) if not (how == "confirmed" and k == v))
    cls = "" if v in ("mine", "mixed") else ' class="warn"'
    return f'<div{cls}><b>{said}</b> {lab(how)}{why}{btns}</div>'


def rule_card(m, total: int, skip: list[str]) -> str:
    meta = m.i.meta
    pairs = ""
    for a, b, d in json.loads(meta.get("twin_examples") or "[]")[:4]:
        if a in m.i.v and b in m.i.v:
            pairs += (f'<div class="pair"><a href="/v/{E(a)}" target="_blank" style="border:0"><img loading="lazy" src="{R(m.i.v[a]["full"] or m.i.v[a]["thumb"])}" alt=""></a>'
                      f'<a href="/v/{E(b)}" target="_blank" style="border:0"><img loading="lazy" src="{R(m.i.v[b]["full"] or m.i.v[b]["thumb"])}" alt=""></a></div>'
                      f'<div class="small muted">“{E(m.i.title(a)[:80])}”: the pictures differ in {d} of 64 bits {lab("derived")}</div>')
    return f"""<h1>Identical-looking copies: one slide or several?</h1>
<p class="muted">{plural(total, "card")} to review · a rule, asked once</p>
<div class="facts small"><div><b>Decide:</b> whether identical-looking copies count as one slide everywhere.</div>
<div><b>Evidence:</b> {plural(int(meta.get('twin_sets') or 0), 'set')} of copies, covering {plural(int(meta.get('twin_versions') or 0), 'slide version')} {lab('derived')}. Within a set the words are the same
(case, punctuation, footers, dates and slide numbers ignored) and each picture is within 4 of 64 fingerprint bits of another copy in the set,
so the two ends of a set can differ a little more: usually a re-save, a nudged box, a new slide number or an image that did not render. Copies shown together in one talk are never put in a set. Below are the sets whose pictures differ most.</div>
<div><b>Yes:</b> each set counts as one slide. Search shows it once, with all its decks, and a slide you confirm takes its copies along.</div>
<div><b>No:</b> copies stay separate, as now. You can change this on the About page.</div></div>
{pairs}<div style="margin-top:14px">{REVIEW_BUTTONS.format(yes="Yes, one slide", no="No, keep them separate", extra="")}</div>
{REVIEW_JS % ("'rule'", json.dumps(skip), 'null', json.dumps((last_event(m) or {}).get('id')), 'null')}"""


def review_page(c, qs) -> bytes:
    m = model(c)
    skip = [x for x in qs.get("skip", [""])[0].split(",") if re.fullmatch(r"rule|\d{1,6}|d[0-9a-f]{64}", x)][:1000]
    toast = toast_for(m, qs)
    cards = m.open_cards()
    decks = m.owner_cards()
    total = len(cards) + rule_open(m) + len(decks)
    want = qs.get("sid", [""])[0]
    if want:
        card = next((x for x in cards if str(x["sid"]) == want), None)
        if not card:
            return page("Review", toast + '<h1>Review</h1><p>That suggestion is already decided.</p><p><a href="/review">Next card</a></p>')
        return page("Review", toast + family_card(m, card, total, skip))
    # Order: the rule, your decks, then slide cards; skipped cards come back
    # at the end, the one skipped longest ago first.
    if rule_open(m) and "rule" not in skip:
        return page("Review", toast + rule_card(m, total, skip))
    d_open = [x for x in decks if "d" + x not in skip]
    if d_open:
        return page("Review", toast + owner_card(c, m, d_open[0], total, skip))
    f_open = [x for x in cards if str(x["sid"]) not in skip]
    if f_open:
        return page("Review", toast + family_card(m, f_open[0], total, skip))
    left = ([("rule", "rule", None)] if rule_open(m) else []) + [("deck", "d" + x, x) for x in decks] \
        + [("card", str(x["sid"]), x) for x in cards]
    if not left:
        return page("Review", toast + '<h1>Review</h1><p>Nothing left to review in this build. New suggestions appear '
                    'after a rebuild when new decks arrive.</p><p><a href="/review/history">History of your decisions</a></p>')
    kind, key, x = min(left, key=lambda t: skip.index(t[1]) if t[1] in skip else -1)
    if kind == "rule":
        return page("Review", toast + rule_card(m, total, skip))
    if kind == "deck":
        return page("Review", toast + owner_card(c, m, x, total, skip))
    return page("Review", toast + family_card(m, x, total, skip))


def history_page(c) -> bytes:
    m = model(c)
    rows = []
    for e in reversed(m.s.events):
        off = e["id"] in m.s.undone
        btn = "" if (e["op"] == "undo" or off) else f'<button class="btn mini" {act_attr({"op": "undo", "ref": e["id"]})}>Undo</button>'
        rows.append(f'<tr class="{"hid" if off else ""}"><td class="small">{E((e.get("at") or "")[:16].replace("T", " "))}</td>'
                    f'<td>{E(describe(e, m))}{" (undone)" if off else ""}</td><td>{btn}</td></tr>')
    bad = (f'<p class="warn">{plural(m.s.bad_lines, "line")} in the file could not be read and were skipped.</p>' if m.s.bad_lines else "")
    return page("History", f"""<h1>Your decisions</h1><p class="muted">Newest first. Undo adds a new line; nothing is ever erased.
File: {E(str(DECISIONS))}</p>{bad}
<table><tr><th>When</th><th>Decision</th><th></th></tr>{''.join(rows) or '<tr><td colspan="3" class="muted">No decisions yet.</td></tr>'}</table>""")


def family_box(m, vid: str) -> str:
    look = m.i.look_of.get(vid, vid)
    f = m.fam(vid)
    if f:
        looks = m.looks_of_fam(f)
        face, chosen = m.go_to(f)
        vids = m.fam_vids(f)
        sp = m.i.span(vids)
        strip = "".join(
            f'<a class="card{" cur" if x == look else ""}" href="/v/{E(x)}"><img loading="lazy" src="{R(m.i.v[x]["thumb"])}" alt="">'
            f'<div class="m">{"go-to · " if x == face else ""}{E(m.i.span(m.i.look_vids[x])["last"] or "?")}</div></a>' for x in looks)
        btns = ""
        if look != face:
            btns += f'<button class="btn mini" {act_attr({"op": "prefer", "fam": f, "vid": vid})}>Make this the go-to look</button> '
        btns += f'<button class="btn mini" {act_attr({"op": "remove", "vid": vid})}>Not part of this slide</button>'
        return (f'<div class="fam"><b>One slide, {plural(len(looks), "look")}</b> {lab("confirmed")} · together in '
                f'{plural(len(sp["decks"]), "deck")}, {span(sp["first"], sp["last"])} {lab("inferred")}'
                f'<div class="small muted">Go-to look {"chosen by you" if chosen else "is the newest complete preview"}.</div>'
                f'<div class="deckgrid" style="margin:8px 0">{strip}</div>{btns}</div>')
    s = m.i.sugg_of_look.get(look)
    if s and any(x["sid"] == s["sid"] for x in m.open_cards()):
        return (f'<div class="fam small">Possibly other versions of this slide: {plural(len(s["looks"]), "look")} {lab("inferred")}. '
                f'<a href="/review?sid={s["sid"]}">Review them</a></div>')
    return ""


def decisions_section(m) -> str:
    s = m.s
    active = [e for e in s.events if e["op"] != "undo" and e["id"] not in s.undone]
    rule = {None: "not decided yet", True: "yes", False: "no"}[s.rules.get("twins")]
    covered = sum(len(m.fam_vids(f)) for f in m.fams)
    gone = ""
    if m.missing or m.dormant:
        gone = (f"<div>{plural(m.missing, 'decided slide')} and {plural(m.dormant, 'family', 'families')} are not in this build. "
                f"They are kept and come back if those decks return.</div>")
    bad = f'<div class="warn">{plural(s.bad_lines, "line")} in the file could not be read and were skipped.</div>' if s.bad_lines else ""
    return f"""<h2 id="decisions">Your decisions {lab('confirmed')}</h2><div class="facts">
<div>{plural(len(active), 'decision')} in force. {plural(len(m.fams), 'slide')} you confirmed as one, covering {plural(covered, 'slide version')}.</div>
<div>Identical-looking copies count as one slide: <b>{rule}</b>
<button class="btn mini" {act_attr({"op": "rule", "name": "twins", "value": True})}>Yes</button>
<button class="btn mini" {act_attr({"op": "rule", "name": "twins", "value": False})}>No</button></div>
<div>Decks: {plural(sum(1 for v in m.s.owner.values() if v in D.OWNER), 'deck')} placed by you; {plural(len(m.own_decks), 'deck')} count as yours; {len(m.owner_cards())} still to review.</div>
<div>Suggestions in this build: {E(m.i.meta.get('suggestions', '0'))} {lab('inferred')}; {len(m.open_cards())} still open. <a href="/review">Review</a> · <a href="/review/history">History and undo</a></div>
{gone}{bad}
<div class="small muted">Stored in {E(str(DECISIONS))}: one line per decision, never rewritten. Rebuilding the database does not touch it, and rebuild.sh copies it to data/backups first.</div></div>"""


# ---------------------------------------------------------------------------
# Deck pages
# ---------------------------------------------------------------------------

def fact(label: str, value, kind: str, note: str = "") -> str:
    if value in (None, ""):
        return ""
    n = f'<div class="small muted">{E(note)}</div>' if note else ""
    return f"<div>{E(label)}: <b>{E(str(value))}</b> {lab(kind)}{n}</div>"


def stamp(s: str | None) -> str:
    return f"{s[:19].replace('T', ' ')} UTC" if s and s.endswith("Z") else (s or "")[:19].replace("T", " ")


def deck_page(c, sha: str) -> bytes | None:
    d = c.execute("SELECT * FROM decks WHERE sha = ?", (sha,)).fetchone()
    if not d:
        return None
    files = c.execute("SELECT * FROM deck_files WHERE sha = ? ORDER BY location, path", (sha,)).fetchall()
    slides = c.execute(
        "SELECT s.*, v.n_decks FROM slides s JOIN versions v ON v.vid = s.content_hash WHERE s.deck_sha = ? ORDER BY s.idx", (sha,)).fetchall()
    m = model(c)

    def badge(vid):
        f = m.fam(vid)
        if not f:
            return ""
        n = len(m.looks_of_fam(f))
        other = m.go_to(f)[0] != m.i.look_of.get(vid, vid)
        return f' · <span class="ok">✓ {plural(n, "look")}</span>' + (" · another look is the go-to" if other else "")
    tiles = "".join(
        f'<div class="cw" id="s{s["idx"]}"><a class="card {"hid" if s["hidden"] else ""}" href="/v/{E(s["content_hash"])}">'
        f'<img loading="lazy" src="{R(s["thumb"])}"><div class="m">{s["idx"]}{" · hidden" if s["hidden"] else ""}'
        f'{" · in " + str(s["n_decks"]) + " decks" if s["n_decks"] > 1 else ""}{badge(s["content_hash"])}</div></a>'
        f'<button class="pin" type="button" data-pin="{E(s["content_hash"])}">+</button></div>' for s in slides)
    frows = "".join(f'<tr><td>{E(f["location"])}</td><td class="small" style="word-break:break-all">{E(f["path"])}</td>'
                    f'<td class="small">{E((f["mtime"] or "")[:10])}</td></tr>' for f in files)
    fonts = ", ".join(json.loads(d["embedded_fonts"] or "[]"))
    fonts_skipped = ", ".join(json.loads(d["embedded_fonts_skipped"] or "[]"))
    all_nd = json.loads(d["name_dates"] or "[]")

    name_html = ""
    if d["name_date"]:
        name_html = (fact("Date in file name", f"'{d['name_date_text']}' in “{d['name_date_file']}”", "observed") +
                     fact("Read as", d["name_date"], "inferred", f"Pattern: {d['name_date_how']}."))
        if len(all_nd) > 1:
            name_html += ('<div class="warn small">Copies of this file carry different dates in their names '
                          f'{lab("observed")}: ' + "; ".join(f"{E(x['date'])} (“{E(x['file'])}”)" for x in all_nd) + "</div>")
    gen_note = (f'<div class="small warn">The created and last-saved stamps are the {E(d["generator_default"])} default '
                f'values, not real dates, so they are not used {lab("inferred")}</div>' if d["generator_default"] else "")
    if not d["generator_default"] and (d["created"] or "").startswith(PYTHON_PPTX_CREATED):
        gen_note = (f'<div class="small warn">The created stamp is the python-pptx default value, not a real date '
                    f'{lab("inferred")}, so it is not used.</div>')
    body = f"""<h1>{E(d['name'])}</h1>
<div class="facts">
<div>Deck date: <b>{E(d['best_date'] or 'unknown')}</b> {lab('inferred')}<div class="small muted">Basis: {E(d['best_date_basis'] or '')}</div></div>{future_note(d['best_date'])}
{name_html}
{fact('Created (file metadata)', stamp(d['created']), 'observed', 'Often inherited from a template or earlier deck, so it can be older than the deck itself.')}
{fact('Last saved (file metadata)', stamp(d['modified']), 'observed', f"Local date {d['modified_local_date']}." if d['modified_local_date'] else '')}
{gen_note}
{fact('Date stamped inside the file package', d['zip_date'], 'observed', 'Most common date on the parts inside the file, written by the saving app. Weak evidence; many apps leave it blank.')}
{fact('Last printed (file metadata)', stamp(d['last_printed']), 'observed')}
{fact('Created by', d['creator'], 'observed')}{fact('Last saved by', d['last_modified_by'], 'observed')}
{fact('Application', d['application'], 'observed')}{fact('Description (file metadata)', d['description'], 'observed')}
{fact('Total editing time', f"{d['total_time_min']} min" if d['total_time_min'] else None, 'observed')}
{fact('Slides', d['slide_count'], 'observed')}{fact('Embedded fonts used in previews', fonts, 'observed')}
{fact('Embedded fonts the preview could not use', fonts_skipped, 'observed', 'Stored in a format the renderer cannot read; a similar font is used instead.')}
{owner_box(m, sha)}
{fact('Fingerprint (sha256)', d['sha'], 'derived')}
</div>
<h2>Slides</h2><div class="deckgrid">{tiles}</div>
<h2>Copies of this exact file on this Mac {lab('observed')}</h2><p class="small muted">File modification times can be rewritten by cloud sync, so they are shown but not used for dating.</p>
<table><tr><th>Location</th><th>Path</th><th>File modified</th></tr>{frows}</table>"""
    return page(d["name"], body)


def owner_mark(m, sha: str) -> str:
    v, how = m.owner.get(sha, ("unsure", "inferred"))
    if v == "mine":
        return ""
    txt = {"others": "someone else’s", "mixed": "mixed", "unsure": "unclear whose"}[v]
    if how == "inferred" and v == "others":
        txt = "possibly someone else’s"
    return f' <span class="muted small">· {txt}</span>'


def decks_page(c) -> bytes:
    rows = c.execute("SELECT * FROM decks ORDER BY best_date DESC, name").fetchall()
    m = model(c)
    tr = "".join(
        f'<tr><td>{E(d["best_date"] or "?")}{PLANNED if (d["best_date"] or "") > today() else ""}</td>'
        f'<td><a href="/d/{E(d["sha"])}">{E(d["name"])}</a>'
        f'{owner_mark(m, d["sha"])}</td>'
        f'<td>{d["slide_count"]}</td><td>{d["n_files"]}</td><td class="small muted">{E(d["best_date_basis"] or "")}</td></tr>' for d in rows)
    return page("Decks", f"""<h1>Decks</h1><p class="muted">{plural(len(rows), 'unique deck file')}, newest first.
Deck date {lab('inferred')}: the date in the file name, else the last save (as a local date), else a date stamped inside the file.</p>
<table><tr><th>Date</th><th>Deck</th><th>Slides</th><th>Copies</th><th>Date basis</th></tr>{tr}</table>""")


def about_page(c) -> bytes:
    meta = dict(c.execute("SELECT key, value FROM meta").fetchall())
    cl = (APP_DIR / "CHANGELOG.md").read_text() if (APP_DIR / "CHANGELOG.md").exists() else ""
    legend = "".join(f"<div>{lab(k)} {E(v)}</div>" for k, v in LABEL_HELP.items())
    since = meta.get("scope_since")
    roots = json.loads(meta.get("scope_roots") or "[]")
    excluded = json.loads(meta.get("scope_excluded") or "[]")
    where = ("in the chosen folders (" + "; ".join(E(r) for r in roots) + ")") if roots else "already downloaded on this Mac"
    scope = (f"PowerPoint decks (.pptx, .ppsx) {where}, last saved on or after {E(since)}."
             if since else f"All PowerPoint decks (.pptx, .ppsx) {where}, whatever their date.")
    if excluded:
        scope += " Skipped folders: " + "; ".join(E(x) for x in excluded) + "."
    guard = ("macOS was also told to refuse any read that would download a cloud file." if meta.get("os_download_guard") == "True"
             else "")
    oo, ow = int(meta.get("online_only_skipped") or 0), int(meta.get("out_of_window") or 0)
    sk = c.execute("SELECT * FROM skipped_files ORDER BY name").fetchall()
    sk_html = ""
    if sk:
        sk_html = (f'<h2>Found but not usable as decks {lab("observed")}</h2><p class="small muted">These files were read, but they are not PowerPoint decks the atlas can open.</p>'
                   '<table><tr><th>File</th><th>Location</th><th>Why</th></tr>' +
                   "".join(f'<tr><td class="small" style="word-break:break-all">{E(r["path"])}</td><td>{E(r["location"])}</td>'
                           f'<td class="small">{E(r["reason"] or "")}</td></tr>' for r in sk) + "</table>")
    gaps = ""
    if meta.get("missing_extract", "0") != "0" or meta.get("extract_errors", "0") != "0":
        me = int(meta.get("missing_extract") or 0)
        gaps = (f'<div class="warn">{plural(me, "deck has", "decks have")} no extracted content and '
                f'{E(meta.get("extract_errors", "0"))} failed to extract. Run the rebuild again.</div>')
    return page("About", f"""<h1>About Slide Atlas</h1>
<p>A personal archive of every slide, its versions and where it has been used. Version {VERSION}.</p>
<h2>How to read the labels</h2><div class="facts">{legend}</div>
<h2>What is in this build</h2><div class="facts">
<div>{scope}</div>
<div>{plural(int(meta.get('candidates') or 0), 'PowerPoint file')} found by name. {oo} {was(oo)} online-only cloud {'placeholder' if oo == 1 else 'placeholders'} and {was(oo)} never read or downloaded. {guard}{(' ' + str(ow) + ' ' + was(ow) + ' outside the date window.') if ow else ''}</div>
<div>{plural(int(meta.get('decks') or 0), 'unique deck')} from {plural(int(meta.get('files') or 0), 'file')}; {plural(int(meta.get('slide_instances') or 0), 'slide appearance')}; {plural(int(meta.get('versions') or 0), 'unique slide')}.</div>
<div>Inventory run {E(meta.get('inventory_run',''))}; database built {E(meta.get('built',''))}.</div>
<div>{plural(c.execute("SELECT count(*) FROM ai.captions").fetchone()[0] if has_ai(c) else 0, "slide")} with an AI description {ai_lab()}.</div>
{gaps}
<div>Rendering by the vendored slideflow-core v1.1.0 engine (MIT), with small local fixes. Previews are approximate where marked.</div></div>
{ai_section(c)}
{decisions_section(model(c))}
{sk_html}
<h2 id="changelog">Changelog</h2><div class="pre">{E(cl)}</div>""")


def ai_section(c) -> str:
    if not has_ai(c):
        return (f'<h2>AI descriptions {ai_lab()}</h2><p class="small muted">None yet. See “AI descriptions and search by '
                'meaning” in the README.</p>')
    n = c.execute("SELECT count(*) FROM ai.captions").fetchone()[0]
    by = c.execute("SELECT model, prompt, count(*) AS n, min(at) AS a, max(at) AS b FROM ai.captions GROUP BY model, prompt "
                   "ORDER BY n DESC").fetchall()
    emb = c.execute("SELECT count(*) FROM ai.emb").fetchone()[0]
    loaded = (c.execute("SELECT value FROM ai.meta WHERE key = 'loaded'").fetchone() or [""])[0]
    total = c.execute("SELECT count(*) FROM versions").fetchone()[0]
    rows = "".join(f'<div>{r["n"]} by {E(AI.model_name(r["model"]))}, {E(AI.PROMPT_NOTES.get(r["prompt"], r["prompt"] or "?"))} '
                   f'({E((r["a"] or "")[:10])}{" to " + E((r["b"] or "")[:10]) if (r["b"] or "")[:10] != (r["a"] or "")[:10] else ""})</div>'
                   for r in by)
    return f"""<h2>AI descriptions and search by meaning {ai_lab()}</h2><div class="facts">
<div>{n} of {total} unique slides have an AI description. Loaded {E(loaded)}.</div>{rows}
<div class="small muted">Each description was made by sending the slide's picture, text, alt text, speaker notes and deck date to the Claude API
(captions/caption.py, run by hand). Where a description named something found only in the deck's file name, the slide was described
again without the file name, and that version is shown.</div>
<div>Search by meaning: {E(MEANING_NOTE.get(settings.MEANING, ""))} Change it in <a href="/settings">Settings</a>.</div>
<div>{emb} slides have an embedding, made by {E(settings.EMBED_MODEL)} in LM Studio on this Mac ({E(settings.LMSTUDIO)}): it gives
“Close in meaning” on each slide's page, which needs nothing running.</div></div>"""


MEANING_NOTE = {
    "claude": "asks Claude online. Your search, and the title, AI description and some of the text of up to "
              f"{CLAUDE_CANDIDATES} candidate slides, go to Anthropic; pictures, file names and notes do not. "
              "Without a connection it falls back to word search.",
    "lmstudio": "compares embeddings made by LM Studio on this Mac; nothing leaves this Mac. Without LM Studio it "
                "falls back to word search.",
    "off": "switched off.",
}


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def upper_first(s: str) -> str:
    return s[:1].upper() + s[1:]


def masked(v: str) -> str:
    return (v[:7] + "…" + v[-4:]) if len(v) > 14 else "set"


def setting_row(key: str) -> str:
    _, env, kind, default, _, label, help_, applies = settings.SPEC[key]
    src = settings.source(key)
    val = settings.raw(key)
    shown = val if val is not None else ""
    name = f'name="{E(key)}" data-key="{E(key)}"'
    if kind.startswith("choice:"):
        opts = "".join(f'<option value="{E(o)}" {"selected" if o == shown else ""}>{E(ONLINE.MODELS.get(o, o))}</option>'
                       for o in kind[7:].split("|"))
        field = f'<select {name}>{opts}</select>'
    elif kind == "secret":
        ph = f"in use: {masked(shown)}" if shown else "none: the sign-in from ant auth login is used"
        field = f'<input type="password" {name} value="" placeholder="{E(ph)}" autocomplete="off">'
    else:
        field = f'<input type="text" {name} value="{E(shown)}" placeholder="{E(default or "")}">'
    if src == "settings page":
        where = (f'Set on this page. <button type="button" class="reset" data-key="{E(key)}">Use local.env or the default</button>')
    elif src == "default":
        where = f'Default. {E(env)} in local.env would set it.'
    else:
        where = f'From {E(src)} ({E(env)}).'
    return (f'<div class="row"><label for="{E(key)}">{E(label)}</label><div>{field}</div>'
            f'<div class="help">{E(help_)}{" " if help_ else ""}<i>{E(upper_first(settings.APPLIES[applies]))}.</i></div>'
            f'<div class="src muted">{where}</div></div>')


def settings_page(c) -> bytes:
    settings.reload()
    groups: dict[str, list[str]] = {}
    for k, *_rest in settings.SETTINGS:
        groups.setdefault(settings.SPEC[k][4], []).append(k)
    sets = "".join(f'<fieldset><legend>{E(g)}</legend>{"".join(setting_row(k) for k in ks)}</fieldset>'
                   for g, ks in groups.items())
    n_month, usd = ONLINE.month_spend()
    sdk = ONLINE.sdk_version()
    py = f"Python {sys.version.split()[0]} ({sys.executable})"
    if sdk:
        sdk_line = f"Anthropic's Python SDK {E(sdk)} is installed. {E(py)}."
    else:
        sdk_line = (f'<span class="warn">Anthropic’s Python SDK is not installed</span> in the Python this app runs on '
                    f'({E(py)}), so Claude cannot be asked. In the app folder, run '
                    f'<code>python3 -m venv .venv &amp;&amp; .venv/bin/pip install anthropic</code>, then start '
                    f'<code>./run.sh</code> again: it uses .venv when it is there.')
    if settings.ANTHROPIC_KEY:
        signin = f"An API key ({E(masked(settings.ANTHROPIC_KEY))}, {E(settings.source('ANTHROPIC_KEY'))})."
    else:
        signin = "The sign-in from <code>ant auth login</code>, if this Mac has one."
    emb = c.execute("SELECT count(*) FROM ai.emb").fetchone()[0] if c is not None and has_ai(c) else 0
    body = f"""<h1>Settings</h1>
<p class="small muted">Saved in <code>{E(str(settings.FILE))}</code>, and they take precedence over <code>local.env</code>.
The data folder itself is set in local.env (SLIDE_ATLAS_DATA): <code>{E(str(DATA))}</code>.</p>
<div class="facts"><div><b>Search by meaning with Claude</b></div>
<div>{sdk_line}</div><div>Sign-in: {signin} <button type="button" id="test">Test it</button> <span id="testout" class="small"></span></div>
<div class="small muted">A test sends one tiny question, for a few hundredths of a cent.</div>
<div>This month: {plural(n_month, "search", "searches")}, about ${usd:.2f} in all (from <code>ai-usage.jsonl</code> in the data folder).</div>
<div class="small muted">“Close in meaning” on slide pages uses the {emb} embeddings already made, so it needs neither Claude nor LM Studio.</div></div>
<form class="set" id="sf" autocomplete="off">{sets}
<button type="submit">Save</button> <span id="msg" class="small"></span></form>
<script>
const sf=document.getElementById('sf'),msg=document.getElementById('msg');
function post(u,b){{return fetch(u,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(b)}})
.then(r=>r.json().then(j=>r.ok?j:Promise.reject(j.error||r.status)))}}
sf.querySelectorAll('[data-key]').forEach(e=>{{e.dataset.was=e.value;e.addEventListener('input',()=>e.classList.toggle('changed',e.value!==e.dataset.was))}});
sf.addEventListener('submit',e=>{{e.preventDefault();const ch={{}};
sf.querySelectorAll('input[data-key],select[data-key]').forEach(x=>{{if(x.value!==x.dataset.was&&!(x.type==='password'&&!x.value))ch[x.dataset.key]=x.value}});
if(!Object.keys(ch).length){{msg.textContent='Nothing changed.';return}}
post('/api/settings',{{changes:ch}}).then(j=>{{msg.textContent='Saved: '+j.saved.join(', ')+'.';setTimeout(()=>location.reload(),600)}})
.catch(e=>{{msg.innerHTML='<span class="warn">'+String(e).replace(/</g,'&lt;')+'</span>'}})}});
sf.querySelectorAll('button.reset').forEach(b=>b.addEventListener('click',()=>{{const ch={{}};ch[b.dataset.key]=null;
post('/api/settings',{{changes:ch}}).then(()=>location.reload()).catch(e=>{{msg.textContent=String(e)}})}}));
document.getElementById('test').addEventListener('click',()=>{{const o=document.getElementById('testout');o.textContent='Asking…';
post('/api/settings/test',{{}}).then(j=>{{o.innerHTML=j.ok?'<span class="ok">Works</span>: '+j.model+' answered in '+j.ms+' ms.'
:'<span class="warn">'+String(j.error).replace(/</g,'&lt;')+'</span>'}}).catch(e=>{{o.textContent=String(e)}})}});
</script>"""
    return page("Settings", body)


def save_settings(body: dict) -> tuple[int, dict]:
    ch = body.get("changes")
    if not isinstance(ch, dict) or not ch or len(ch) > 50:
        return 400, {"error": "send {changes: {setting: value}}"}
    try:
        saved = settings.save(ch)
    except ValueError as e:
        return 400, {"error": str(e)}
    return 200, {"saved": [settings.SPEC[k][5] for k in saved] or ["nothing changed"]}

# ---------------------------------------------------------------------------
# Lightboards
# ---------------------------------------------------------------------------

def known_vid(c):
    return lambda v: c.execute("SELECT 1 FROM versions WHERE vid = ?", (v,)).fetchone() is not None


def slide_row(c, vid: str):
    return c.execute("SELECT v.*, s.thumb, s.full, s.body, s.idx, s.deck_sha, d.name AS deck_name, d.best_date "
                     "FROM versions v JOIN slides s ON s.id = v.rep_slide JOIN decks d ON d.sha = s.deck_sha "
                     "WHERE v.vid = ?", (vid,)).fetchone()


def boards_page(c) -> bytes:
    cur = B.current(DATA)
    rows = []
    for b in B.all_boards(DATA):
        vs = B.vids(b)
        thumbs = ""
        for v in vs[:8]:
            r = slide_row(c, v)
            if r and r["thumb"]:
                thumbs += f'<img loading="lazy" src="{R(r["thumb"])}" alt="" style="width:110px;aspect-ratio:16/9;object-fit:contain;background:#111">'
        use = ("<span class=\"ok small\">“+” adds here</span>" if b["id"] == cur else
               f'<button class="btn mini" data-use="{b["id"]}">Use for “+”</button>')
        rows.append(f'<tr><td><a href="/b/{b["id"]}"><b>{E(b["name"])}</b></a><div class="small muted">'
                    f'{plural(len(vs), "slide")} · changed {E(nice_date(b.get("updated")))}</div>{use}</td>'
                    f'<td><div class="looks">{thumbs}</div></td></tr>')
    table = ("<table>" + "".join(rows) + "</table>") if rows else '<p class="muted">No lightboards yet.</p>'
    return page("Lightboards", f"""<h1>Lightboards</h1>
<p class="small muted">Collect the slides for a new deck: press “+” on any slide (or B on a slide page). On the lightboard, put them
in order, add sections, choose which look to use, write a note per slide, have Claude check the facts, and export a pack
for an AI to build the deck in your template.</p>
<form id="nb" class="bar"><input id="nbn" class="bbrief" style="max-width:520px" placeholder="New lightboard: client and occasion, for example “Boliden kickoff, March”">
<button class="btn">Create</button></form>
{table}
<script>
document.getElementById('nb').addEventListener('submit',e=>{{e.preventDefault();post('/api/board',{{op:'create',name:document.getElementById('nbn').value}})
.then(j=>location.href='/b/'+j.id).catch(e=>alert('Not created: '+e))}});
document.querySelectorAll('[data-use]').forEach(b=>b.addEventListener('click',()=>post('/api/board',{{op:'use',id:b.dataset.use}}).then(()=>location.reload())));
</script>""")


def check_html(chk: dict | None) -> str:
    if not chk:
        return ""
    items = chk.get("items") or []
    who = f'{E(ONLINE.model_name(chk.get("model")))}, {E(nice_date(chk.get("at")))}'
    if not items:
        return f'<div class="small muted" style="margin-top:6px">Fact check: nothing to check ({who}) {ai_lab()}</div>'
    li = "".join(f'<li><b>{"Check" if x.get("level") == "check" else "Verify"}:</b> {E(x.get("claim", ""))}'
                 f'{" · " + E(x["why"]) if x.get("why") else ""}{" <i>" + E(x["check"]) + "</i>" if x.get("check") else ""}</li>'
                 for x in items)
    return (f'<div class="checks"><b>Check before use</b> {ai_lab()} <span class="muted">({who})</span>'
            f'<ul style="margin:4px 0;padding-left:18px">{li}</ul></div>')


def board_page(c, bid: str) -> bytes | None:
    b = B.load(DATA, bid)
    if not b:
        return None
    m = model(c)
    cur = B.current(DATA) == b["id"]
    rows, n, flags, checked, nsec = [], 0, 0, 0, 0
    for it in b["items"]:
        k = E(it["k"])
        acts = (f'<button class="btn mini" data-mv="{k}|-1" title="Move up">↑</button>'
                f'<button class="btn mini" data-mv="{k}|1" title="Move down">↓</button>')
        if it.get("type") == "section":
            nsec += 1
            rows.append(f'<div class="brow sec" data-k="{k}"><div class="n" draggable="true" title="Drag to move">§</div>'
                        f'<input data-sect="{k}" value="{E(it.get("title", ""))}"><div class="acts">{acts}'
                        f'<button class="btn mini" data-del="{k}">Remove section</button></div></div>')
            continue
        n += 1
        v = it["vid"]
        r = slide_row(c, v)
        if not r:
            rows.append(f'<div class="brow" data-k="{k}"><div class="n" draggable="true">{n}</div><div class="muted">'
                        f'Not in this build</div><div class="warn small">This slide is not in the current archive: its decks '
                        f'are gone or not read yet. It comes back when they return.</div><div class="acts">{acts}'
                        f'<button class="btn mini" data-del="{k}">Remove</button></div></div>')
            continue
        r = dress(m, dict(r))
        chk = b["checks"].get(v)
        if chk:
            checked += 1
            flags += len(chk.get("items") or [])
        title = r["title"] or (r["body"] or "").split("\n")[0] or "(no text)"
        key = m.group_key(v)
        looks = []
        if key[0] == "fam":
            looks = m.looks_of_fam(key[1])
        cur_look = m.i.look_of.get(v, v)
        looks_html = ""
        if len(looks) > 1:
            looks_html = ('<div class="small muted" style="margin-top:6px">Other looks of this slide: click one to use it</div><div class="looks">'
                          + "".join(f'<button type="button" class="{"cur" if x == cur_look else ""}" data-swap="{k}|{E(x)}" '
                                    f'title="{E(m.i.span(m.i.look_vids[x])["last"] or "?")}"><img loading="lazy" '
                                    f'src="{R(m.i.v[x]["thumb"])}" alt=""></button>' for x in looks[:12]) + "</div>")
        star = '<span class="star">★</span> ' if r.get("mark") == "star" else ""
        ret = ' · <span class="warn">retired</span>' if r.get("mark") == "retire" else ""
        rows.append(f'''<div class="brow" data-k="{k}"><div class="n" draggable="true" title="Drag to move">{n}</div>
<div><a href="/v/{E(v)}"><img loading="lazy" src="{R(r["thumb"])}" alt=""></a>{looks_html}</div>
<div><div><a href="/v/{E(v)}">{star}{E(title[:140])}</a></div>
<div class="small muted">{E(r["deck_name"] or "")}, slide {r["idx"]} · {years(r)} · {plural(r["n_decks"], "deck")}{ret}</div>
<textarea data-note="{k}" rows="2" placeholder="Note for the new deck, for example “keep the photo, update the numbers”">{E(it.get("note", ""))}</textarea>
{check_html(chk)}</div>
<div class="acts">{acts}<button class="btn mini" data-sec="{k}">+ Section above</button><button class="btn mini" data-del="{k}">Remove</button></div></div>''')
    model_now = ONLINE.model_name(settings.FACTCHECK_MODEL)
    if n and checked:
        status = (f'Facts checked for {checked} of {plural(n, "slide")} {ai_lab()}: '
                  + (f'<b class="warn">{plural(flags, "thing")} to check before use</b>.' if flags else "nothing flagged."))
    elif n:
        status = (f'Not fact-checked yet. {E(model_now)} reads each slide’s picture, text and notes and lists figures, '
                  f'years and claims to check; roughly a cent a slide.')
    else:
        status = 'Empty. Press “+” on any slide in search, or B on a slide page, to add it here.'
    ex = (b.get("exports") or [None])[0]
    last = (f'<div class="small">Last export, {E(nice_date(ex["at"]))}: <code>{E(ex["path"])}</code> '
            f'<button class="btn mini" id="reveal">Show in Finder</button></div>' if ex else "")
    use = "" if cur else '<button class="btn" id="use">Use for “+”</button>'
    body = f"""<input class="bname" id="bname" value="{E(b["name"])}" aria-label="Name">
<div class="small muted" style="margin:6px 0 10px">{plural(n, "slide")}{f" in {plural(nsec, 'section')}" if nsec else ""}
· created {E(nice_date(b.get("created")))}{" · “+” adds here" if cur else ""}</div>
<textarea class="bbrief" id="brief" rows="3" placeholder="Brief for the new deck: audience, purpose, length, language, anything the AI should know">{E(b.get("brief", ""))}</textarea>
<div class="bar"><a class="btn" href="/b/{b["id"]}/show">Show full screen</a><button class="btn" id="check">Check facts with Claude</button>
<button class="btn" id="export">Export pack</button><button class="btn" id="addsec">+ Section</button>{use}
<button class="btn" id="delb">Delete</button><span id="bmsg" class="small"></span></div>
<div class="small" style="margin-bottom:6px">{status}</div>{last}
<div id="rows">{"".join(rows)}</div>
<script>
const BID={json.dumps(b["id"])};const msg=document.getElementById('bmsg');
function keys(){{return [...document.querySelectorAll('#rows .brow')].map(x=>x.dataset.k)}}
function ch(o){{return post('/api/board',Object.assign({{id:BID}},o))}}
function re(o){{return ch(o).then(()=>location.reload()).catch(e=>alert('Not saved: '+e))}}
function said(t,warn){{msg.innerHTML=warn?'<span class="warn">'+String(t).replace(/</g,'&lt;')+'</span>':t}}
function saved(p){{p.then(()=>said('<span class="ok">Saved</span>')).catch(e=>said('Not saved: '+e,1))}}
document.getElementById('bname').addEventListener('change',e=>saved(ch({{op:'rename',name:e.target.value}})));
document.getElementById('brief').addEventListener('change',e=>saved(ch({{op:'brief',brief:e.target.value}})));
document.querySelectorAll('[data-note]').forEach(t=>t.addEventListener('change',()=>saved(ch({{op:'note',k:t.dataset.note,note:t.value}}))));
document.querySelectorAll('[data-sect]').forEach(t=>t.addEventListener('change',()=>saved(ch({{op:'retitle',k:t.dataset.sect,title:t.value}}))));
document.querySelectorAll('[data-del]').forEach(b=>b.addEventListener('click',()=>re({{op:'remove',k:b.dataset.del}})));
document.querySelectorAll('[data-swap]').forEach(b=>b.addEventListener('click',()=>{{const [k,v]=b.dataset.swap.split('|');re({{op:'swap',k,vid:v}})}}));
document.querySelectorAll('[data-mv]').forEach(b=>b.addEventListener('click',()=>{{const [k,d]=b.dataset.mv.split('|');const ks=keys(),i=ks.indexOf(k),j=i+(+d);
if(j<0||j>=ks.length)return;ks.splice(i,1);ks.splice(j,0,k);re({{op:'order',keys:ks}})}}));
function sec(at){{const t=prompt('Section title:');if(t)re({{op:'section',title:t,at}})}}
document.querySelectorAll('[data-sec]').forEach(b=>b.addEventListener('click',()=>sec(b.dataset.sec)));
document.getElementById('addsec').addEventListener('click',()=>sec(null));
const ub=document.getElementById('use');if(ub)ub.addEventListener('click',()=>re({{op:'use'}}));
document.getElementById('delb').addEventListener('click',()=>{{if(confirm('Delete this lightboard? It is moved to boards/deleted in the data folder, not erased.'))
ch({{op:'delete'}}).then(()=>location.href='/boards').catch(e=>alert(e))}});
document.getElementById('check').addEventListener('click',e=>{{e.target.disabled=true;said('Asking Claude to check the slides… this takes a minute or two.');
check(false,e.target)}});
function check(again,btn){{post('/api/board/check',{{id:BID,again}}).then(j=>{{
if(j.already){{btn.disabled=false;said('All '+j.already+' slides are checked already. <button class="btn" id="again">Check them all again</button>');
document.getElementById('again').addEventListener('click',ev=>{{ev.target.disabled=true;said('Asking Claude to check every slide again… this takes a minute or two.');check(true,btn)}});return}}
said('<span class="ok">Checked '+j.checked+' slides</span> in '+j.seconds+' s for about $'+(j.cost_usd||0).toFixed(3)+'.'
+(j.missing?' <span class="warn">'+j.missing+' not answered: press again to retry.</span>':'')+(j.errors&&j.errors.length?' <span class="warn">'+j.errors.join('; ').replace(/</g,'&lt;')+'</span>':''));
if(!j.missing&&!(j.errors&&j.errors.length))setTimeout(()=>location.reload(),1200)}})
.catch(err=>{{btn.disabled=false;said('Fact check failed: '+err,1)}})}}
document.getElementById('export').addEventListener('click',e=>{{e.target.disabled=true;said('Writing the pack…');
post('/api/board/export',{{id:BID}}).then(j=>{{said('<span class="ok">Exported '+j.slides+' slides</span> to '+String(j.path).replace(/</g,'&lt;')+(j.warnings&&j.warnings.length?'. <span class="warn">'+j.warnings.map(w=>String(w).replace(/</g,'&lt;')).join('; ')+' (also in its README.md)</span>':''));
if(!(j.warnings&&j.warnings.length))setTimeout(()=>location.reload(),1500);else e.target.disabled=false}})
.catch(err=>{{e.target.disabled=false;said('Export failed: '+err,1)}})}});
const rv=document.getElementById('reveal');if(rv)rv.addEventListener('click',()=>post('/api/board/reveal',{{id:BID}}).catch(e=>alert(e)));
let drag=null;
document.querySelectorAll('#rows .n[draggable]').forEach(h=>{{const row=h.closest('.brow');
h.addEventListener('dragstart',e=>{{drag=row;row.classList.add('drag');e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',row.dataset.k)}});
h.addEventListener('dragend',()=>{{drag=null;row.classList.remove('drag');document.querySelectorAll('.over').forEach(x=>x.classList.remove('over'))}})}});
document.querySelectorAll('#rows .brow').forEach(row=>{{row.addEventListener('dragover',e=>{{if(drag&&drag!==row){{e.preventDefault();row.classList.add('over')}}}});
row.addEventListener('dragleave',()=>row.classList.remove('over'));
row.addEventListener('drop',e=>{{e.preventDefault();row.classList.remove('over');if(!drag||drag===row)return;const ks=keys().filter(x=>x!==drag.dataset.k);
ks.splice(ks.indexOf(row.dataset.k),0,drag.dataset.k);re({{op:'order',keys:ks}})}})}});
</script>"""
    return page(b["name"][:60], body)


def board_show(c, bid: str) -> bytes | None:
    """The lightboard as a full-screen slide show: arrows, space, Esc."""
    b = B.load(DATA, bid)
    if not b:
        return None
    sl = []
    for it in b["items"]:
        if it.get("type") == "section":
            sl.append({"t": it.get("title", "")})
        else:
            r = slide_row(c, it["vid"])
            if r and r["full"]:
                sl.append({"i": R(r["full"]).replace("&amp;", "&")})
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{E(b["name"])} · show</title>
<style>{CSS}</style></head><body><div class="show" id="sh"><img id="im" alt=""><h1 id="tt" style="font-size:54px"></h1>
<div class="no" id="no"></div></div>
<script>
const SL={json.dumps(sl)};let i=0;const im=document.getElementById('im'),tt=document.getElementById('tt'),no=document.getElementById('no');
function draw(){{const s=SL[i]||{{}};im.style.display=s.i?'':'none';tt.style.display=s.t!=null?'':'none';if(s.i)im.src=s.i;tt.textContent=s.t||'';
no.textContent=SL.length?(i+1)+' / '+SL.length+' · ← → · Esc back':'Nothing on this lightboard yet · Esc back'}}
function go(d){{i=Math.max(0,Math.min(SL.length-1,i+d));draw()}}
document.addEventListener('keydown',e=>{{if(['ArrowRight','ArrowDown',' ','PageDown','Enter'].includes(e.key)){{e.preventDefault();go(1)}}
else if(['ArrowLeft','ArrowUp','PageUp','Backspace'].includes(e.key)){{e.preventDefault();go(-1)}}
else if(e.key==='Home'){{i=0;draw()}}else if(e.key==='End'){{i=SL.length-1;draw()}}
else if(e.key==='Escape'&&!document.fullscreenElement)location.href='/b/{b["id"]}';
else if(e.key==='f'||e.key==='F')document.documentElement.requestFullscreen()}});
document.getElementById('sh').addEventListener('click',()=>{{if(!document.fullscreenElement)document.documentElement.requestFullscreen().catch(()=>{{}});go(1)}});
SL.forEach(s=>{{if(s.i){{const p=new Image();p.src=s.i}}}});draw();
</script></body></html>""".encode()


def board_check(body: dict) -> tuple[int, dict]:
    """Fact-check the slides on a lightboard that have not been checked yet
    (all of them with again: true)."""
    import export as X
    b = B.load(DATA, body.get("id"))
    if not b:
        return 404, {"error": "no such lightboard; reload the page"}
    todo = [v for v in dict.fromkeys(B.vids(b)) if body.get("again") or v not in b["checks"]]
    if not todo:
        return 200, {"ok": True, "checked": 0, "already": len(set(B.vids(b)))}
    with contextlib.closing(conn()) as c:
        todo = [v for v in todo if known_vid(c)(v)]
        try:
            checks, facts = X.fact_check(c, b, todo)
        except ONLINE.Unavailable as e:
            return 503, {"error": str(e)}
    B.add_checks(DATA, b["id"], checks)
    return 200, {"ok": True, "checked": len(checks), "cost_usd": facts.get("cost_usd"),
                 "seconds": round((facts.get("ms") or 0) / 1000, 1), "missing": len(facts.get("missing") or []),
                 "errors": facts.get("errors") or []}


def export_root() -> Path:
    return Path(settings.EXPORT_DIR or "~/Documents/Slide Atlas exports").expanduser()


def board_export(body: dict) -> tuple[int, dict]:
    import export as X
    b = B.load(DATA, body.get("id"))
    if not b:
        return 404, {"error": "no such lightboard; reload the page"}
    if not B.vids(b):
        return 400, {"error": "the lightboard is empty"}
    with contextlib.closing(conn()) as c:
        info = X.export_pack(c, b, DATA, export_root(), settings.TEMPLATE or None)
    B.add_export(DATA, b["id"], {"path": info["path"], "slides": info.get("slides")})
    return 200, {"ok": True, **info}


def board_reveal(body: dict) -> tuple[int, dict]:
    b = B.load(DATA, body.get("id"))
    ex = (b or {}).get("exports") or []
    if not ex or not Path(ex[0]["path"]).is_dir():
        return 404, {"error": "the last export folder is not there any more"}
    if sys.platform == "darwin":
        subprocess.run(["open", ex[0]["path"]], check=False, timeout=10)
        return 200, {"ok": True}
    return 200, {"ok": True, "path": ex[0]["path"]}


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = f"SlideAtlas/{VERSION}"
    allowed_hosts: set[str] = set()

    def log_message(self, fmt, *args):  # quiet
        pass

    def send(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8", cache: bool = False,
             extra: dict | None = None):
        self.send_response(code)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self'; style-src 'unsafe-inline'; "
                         "script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
        if cache:
            self.send_header("Cache-Control", "max-age=86400")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        # Errors raised by the HTTP machinery (bad request line, unknown
        # method) get the same security headers as every other answer.
        self.close_connection = True
        self.send(code, f"{code} {message or ''}".strip().encode(), "text/plain")

    def not_allowed(self):
        if (self.headers.get("Host") or "").lower() not in self.allowed_hosts:
            return self.send(421, b"misdirected request", "text/plain")
        return self.send(405, b"method not allowed: this app only answers GET, and POST to its own /api/ routes", "text/plain",
                         extra={"Allow": "GET"})

    do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = not_allowed

    def do_POST(self):
        """Decisions and settings: same-origin JSON from the app's own pages."""
        host = (self.headers.get("Host") or "").lower()
        if host not in self.allowed_hosts:
            return self.send(421, b"misdirected request", "text/plain")
        route = urllib.parse.urlparse(self.path).path
        if route not in ("/api/decide", "/api/settings", "/api/settings/test", "/api/board", "/api/board/check",
                         "/api/board/export", "/api/board/reveal"):
            return self.not_allowed()
        origin = self.headers.get("Origin")
        site = self.headers.get("Sec-Fetch-Site")
        if (origin and origin.lower() != f"http://{host}") or (site and site not in ("same-origin", "none")):
            return self.send(403, b"forbidden: only the app's own pages can record decisions or change settings", "text/plain")
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return self.send(415, b"send JSON", "text/plain")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 < n <= 65536:
            self.close_connection = True
            return self.send(413, b"body missing or too large", "text/plain")
        try:
            body = json.loads(self.rfile.read(n))
            if not isinstance(body, dict):
                raise ValueError
            settings.reload()
            if route == "/api/settings":
                code, out = save_settings(body)
            elif route == "/api/settings/test":
                code, out = 200, ONLINE.test()
            elif route == "/api/board":
                with contextlib.closing(conn()) as c:
                    mm = []
                    def same(v):
                        if not mm:
                            mm.append(model(c))
                        return mm[0].group_vids(mm[0].group_key(v))
                    code, out = B.change(DATA, body, known_vid(c), same)
            elif route == "/api/board/check":
                code, out = board_check(body)
            elif route == "/api/board/export":
                code, out = board_export(body)
            elif route == "/api/board/reveal":
                code, out = board_reveal(body)
            else:
                code, out = decide(body)
        except ValueError:
            code, out = 400, {"error": "not valid JSON"}
        except Exception as e:  # show, don't hide, errors in a personal tool
            code, out = 500, {"error": repr(e)}
        return self.send(code, json.dumps(out, ensure_ascii=False).encode(), "application/json")

    def do_GET(self):
        # Only answer requests addressed to this machine by name. A web page
        # that points its own hostname at 127.0.0.1 (DNS rebinding) gets 421.
        if (self.headers.get("Host") or "").lower() not in self.allowed_hosts:
            return self.send(421, b"misdirected request", "text/plain")
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        p = urllib.parse.unquote(u.path)
        site = self.headers.get("Sec-Fetch-Site")
        if site and site not in ("same-origin", "none"):
            qs["how"] = ["words"]   # a page on another site cannot start a paid search by meaning
        settings.reload()
        try:
            if p.startswith("/r/"):
                rel = p[3:]
                if not RENDER_PATH.fullmatch(rel):
                    return self.send(404, b"not found", "text/plain")
                f = (DATA / rel).resolve()
                if not f.is_relative_to(RENDERS) or not f.is_file():
                    return self.send(404, b"not found", "text/plain")
                return self.send(200, f.read_bytes(), "image/jpeg", cache=True)
            if p == "/api/health":
                return self.send(200, json.dumps({"name": "slide-atlas", "version": VERSION}).encode(), "application/json")
            if p == "/settings" and not DB.exists():
                return self.send(200, settings_page(None))
            if not DB.exists():
                return self.send(503, page("No archive yet", f"""<h1>No archive yet</h1>
<p>There is no database in <code>{E(str(DATA))}</code>. Run <code>./rebuild.sh</code> in the app folder to find
your decks and build it, then reload this page.</p>"""))
            with contextlib.closing(conn()) as c:
                if p == "/":
                    return self.send(200, home(c, qs))
                if p == "/api/search":
                    res = search(c, qs.get("q", [""])[0], flag(qs, "hidden"), mine_flag(qs), scope_of(qs),
                                 every=flag(qs, "all"), lang=lang_of_qs(qs), how=how_of(qs),
                                 star=flag(qs, "star"), retired=flag(qs, "retired"))
                    if qs.get("format", [""])[0] == "json":
                        for r in res["results"]:
                            if r.get("mark"):
                                r["mark_label"] = "confirmed"
                            r["date_label"] = "inferred"
                            r["date_basis"] = "earliest and latest deck dates; see /v/<vid> for each deck's basis"
                            if r.get("caption"):
                                r["caption_label"] = "inferred-ai"
                            if r.get("why"):
                                r["why_label"] = "inferred-ai"
                        return self.send(200, json.dumps(res, ensure_ascii=False).encode(), "application/json")
                    return self.send(200, results_html(res).encode())
                if p.startswith("/v/"):
                    b = version_page(c, p[3:])
                elif p.startswith("/d/"):
                    b = deck_page(c, p[3:])
                elif p == "/decks":
                    b = decks_page(c)
                elif p == "/about":
                    b = about_page(c)
                elif p == "/settings":
                    b = settings_page(c)
                elif p == "/review":
                    b = review_page(c, qs)
                elif p == "/review/history":
                    b = history_page(c)
                elif p == "/boards":
                    b = boards_page(c)
                elif p.startswith("/b/") and p.endswith("/show"):
                    b = board_show(c, p[3:-5])
                elif p.startswith("/b/"):
                    b = board_page(c, p[3:])
                else:
                    b = None
            if b is None:
                return self.send(404, page("Not found", "<h1>Not found</h1>"))
            return self.send(200, b)
        except Exception as e:  # show, don't hide, errors in a personal tool
            return self.send(500, page("Error", f"<h1>Error</h1><div class='pre'>{E(repr(e))}</div>"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--data", help="data folder (default: SLIDE_ATLAS_DATA, else ~/.local/share/slide-atlas/data)")
    ap.add_argument("--decisions", help="decision file (default: decisions.jsonl in the data folder)")
    a = ap.parse_args()
    global DATA, DB, RENDERS, DECISIONS
    if a.data:
        DATA = Path(a.data).expanduser().absolute()
        DB = DATA / "db" / "atlas.sqlite"
        RENDERS = (DATA / "renders").resolve()
        settings.use_data(DATA)
    DECISIONS = Path(a.decisions).expanduser() if a.decisions else DATA / "decisions.jsonl"
    Handler.allowed_hosts = {f"{h}:{a.port}" for h in ("127.0.0.1", "localhost", "[::1]", a.host)}
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"Warning: listening on {a.host}. Slide Atlas has no login, so anyone who can reach this "
              "address can see every slide and record decisions.", file=sys.stderr, flush=True)
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"Slide Atlas v{VERSION} on http://{a.host}:{a.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

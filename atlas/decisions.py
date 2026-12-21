"""The owner's decisions about slide families, and what they change.

Decisions live in one append-only JSON Lines file (format v1, see
docs/DECISIONS.md), separate from the database, which is rebuilt from the
decks at any time. Every decision names slide versions by their content
hash, so it re-applies after every rebuild. The app never rewrites a line:
corrections are new events, and an undo event cancels an earlier one.
"""
from __future__ import annotations

import collections
import datetime as dt
import difflib
import json
import os
import re
import secrets
import sqlite3
import threading
import unicodedata
from pathlib import Path

FORMAT = 1
OPS = {"rule", "family", "different", "prefer", "undo", "lang", "owner", "mark"}
MARKS = {"star": "starred", "retire": "retired", "none": "no mark"}
OWNER = {"mine": "yours", "others": "someone else’s", "mixed": "mixed: yours and someone else’s"}
LANGS = {"sv": "Swedish", "en": "English", "da": "Danish", "no": "Norwegian", "de": "German", "fi": "Finnish",
         "fr": "French", "es": "Spanish", "nl": "Dutch", "mixed": "Mixed", "other": "Other", "none": "No words"}
FAM_RE = re.compile(r"^f[0-9a-f]{8}$")
VID_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_VIDS = 5000
_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Decision file: replay
# ---------------------------------------------------------------------------

class State:
    def __init__(self):
        self.events: list[dict] = []        # valid events, file order (undos included)
        self.by_id: dict[str, dict] = {}
        self.undone: set[str] = set()
        self.bad_lines = 0
        self.rules: dict[str, bool] = {}
        self.fam_of: dict[str, str] = {}
        self.members: dict[str, set[str]] = collections.defaultdict(set)
        self.excluded: dict[str, set[str]] = collections.defaultdict(set)
        self.apart: dict[str, set[tuple[str, int]]] = collections.defaultdict(set)
        self.preferred: dict[str, str] = {}
        self.legacy_go: dict[str, list] = {}  # family -> looks on a pre-0.5.1 card whose go-to was pre-ticked
        self.confirmed_at: dict[str, str] = {}
        self.lang: dict[str, str] = {}
        self.owner: dict[str, str] = {}     # deck sha -> mine / others / mixed
        self.mark: dict[str, tuple] = {}    # vid -> (order, star / retire / none, at, note)
        self.stamp = None


_cache: dict[str, State] = {}


def load(path: Path) -> State:
    """Replay the decision file (cached until the file changes)."""
    try:
        st_ = path.stat()
        stamp = (st_.st_mtime_ns, st_.st_size)
    except FileNotFoundError:
        stamp = None
    key = str(path)
    if key in _cache and _cache[key].stamp == stamp:
        return _cache[key]
    s = State()
    s.stamp = stamp
    if stamp:
        # Read bytes, so one damaged line (a bad byte, a wrong type) is skipped
        # and counted instead of stopping the whole replay.
        with open(path, "rb") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    e = json.loads(line.decode("utf-8"))     # UnicodeDecodeError is a ValueError
                    if not well_formed(e):
                        raise ValueError
                except ValueError:
                    s.bad_lines += 1
                    continue
                s.events.append(e)
                s.by_id[e["id"]] = e
    for e in s.events:
        if e["op"] == "undo" and s.by_id.get(e.get("ref"), {}).get("op") not in (None, "undo"):
            s.undone.add(e["ref"])
    for n, e in enumerate(s.events):
        if e["id"] in s.undone or e["op"] == "undo":
            continue
        op = e["op"]
        if op == "rule":
            s.rules[e.get("name")] = bool(e.get("value"))
        elif op == "family":
            fam = e.get("fam")
            for v in e.get("in", []):
                old = s.fam_of.get(v)
                if old:
                    s.members[old].discard(v)
                s.fam_of[v] = fam
                s.members[fam].add(v)
                s.excluded[fam].discard(v)
            for v in e.get("out", []):
                if s.fam_of.get(v) == fam:
                    del s.fam_of[v]
                    s.members[fam].discard(v)
                s.excluded[fam].add(v)
            # A go-to look counts as your choice when you set it. Card answers
            # before 0.5.1 always sent the pre-ticked look; Model.go_to counts
            # such a look as chosen only when it differs from the card's default.
            b = e.get("basis") if isinstance(e.get("basis"), dict) else {}
            if e.get("go") in s.members[fam]:
                s.preferred[fam] = e["go"]
                if "card" in b and b.get("go") != "chosen":
                    s.legacy_go[fam] = e.get("in", [])
                else:
                    s.legacy_go.pop(fam, None)
            s.confirmed_at.setdefault(fam, e.get("at", ""))
        elif op == "different":
            for gi, group in enumerate(e.get("groups", [])):
                for v in group:
                    s.apart[v].add((e["id"], gi))
        elif op == "prefer":
            s.preferred[e.get("fam")] = e.get("vid")
            s.legacy_go.pop(e.get("fam"), None)
        elif op == "lang":
            for v in e.get("in", []):
                s.lang[v] = e.get("lang")
        elif op == "owner":
            for d in e.get("decks", []):
                s.owner[d] = e.get("value")
        elif op == "mark":
            for v in e.get("in", []):
                s.mark[v] = (n, e.get("value"), e.get("at", ""), e.get("note") or "")
    _cache[key] = s
    return s


def well_formed(e) -> bool:
    """A line replay can use: a known op, an id, and fields of the right types."""
    if not (isinstance(e, dict) and e.get("op") in OPS and isinstance(e.get("id"), str) and e["id"]):
        return False
    if not isinstance(e.get("v", 0), int) or e.get("v", 0) > FORMAT:
        return False
    for k in ("in", "out", "decks"):
        if k in e and not (isinstance(e[k], list) and all(isinstance(x, str) for x in e[k])):
            return False
    if "groups" in e and not (isinstance(e["groups"], list)
                              and all(isinstance(g, list) and all(isinstance(x, str) for x in g) for g in e["groups"])):
        return False
    if "names" in e and not (isinstance(e["names"], dict) and all(isinstance(x, str) for x in e["names"].values())):
        return False
    if ("basis" in e and not isinstance(e["basis"], dict)) or ("at" in e and not isinstance(e["at"], str)):
        return False
    return all(e.get(k) is None or isinstance(e[k], str) for k in ("fam", "go", "vid", "ref", "name", "lang", "value", "note")
               if k != "value" or e["op"] in ("owner", "mark"))


def append(path: Path, event: dict) -> None:
    """Add one event to the file, flushed to disk before returning. If the file
    does not end with a newline (a hand edit, a cut-off write), one is added
    first, so the new line never merges with the last one."""
    line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size:
            with open(path, "rb") as f:
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    line = "\n" + line
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())


def new_fam(state: State) -> str:
    while True:
        f = "f" + secrets.token_hex(4)
        if f not in state.members:
            return f


def make_event(body: dict, state: State, conn: sqlite3.Connection, app: str) -> dict:
    """The stored event: the request plus id, time, app version and, for every
    version named, where it was found (deck hash and slide number)."""
    e = {"v": FORMAT, "id": secrets.token_hex(6), "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
         "op": body["op"]}
    for k in ("name", "value", "fam", "in", "out", "go", "groups", "vid", "ref", "src", "basis", "lang", "decks", "names", "note"):
        if k in body:
            e[k] = body[k]
    if e["op"] == "family" and not e.get("fam"):
        e["fam"] = new_fam(state)
    vids = named_vids(body)
    if vids:
        marks = ",".join("?" * len(vids))
        e["loc"] = {v: f"{d}:{i}" for v, d, i in conn.execute(
            f"SELECT content_hash, deck_sha, min(idx) FROM slides WHERE content_hash IN ({marks}) GROUP BY content_hash", vids)}
    e["app"] = app
    return e


def named_vids(body: dict) -> list[str]:
    out = list(body.get("in") or []) + list(body.get("out") or [])
    for g in body.get("groups") or []:
        out += list(g)
    if body.get("vid"):
        out.append(body["vid"])
    return list(dict.fromkeys(out))


def validate(body, state: State, conn: sqlite3.Connection) -> str | None:
    """None when the request is a well-formed decision, else the reason."""
    if not isinstance(body, dict) or body.get("op") not in OPS:
        return "unknown decision"
    op = body["op"]
    for k in ("in", "out"):
        if k in body and not (isinstance(body[k], list) and all(isinstance(v, str) for v in body[k])):
            return f"'{k}' must be a list of slide ids"
    if op == "different" and not (isinstance(body.get("groups"), list) and len(body["groups"]) >= 2
                                  and all(isinstance(g, list) and g and all(isinstance(v, str) for v in g) for g in body["groups"])):
        return "'groups' must hold at least two non-empty lists"
    vids = named_vids(body)
    if len(vids) > MAX_VIDS or not all(VID_RE.match(v) for v in vids):
        return "bad slide ids"
    if vids:
        marks = ",".join("?" * len(vids))
        n = conn.execute(f"SELECT count(*) FROM versions WHERE vid IN ({marks})", vids).fetchone()[0]
        if n != len(vids):
            return "some slides are not in this build"
    fam = body.get("fam")
    if op == "rule":
        if body.get("name") != "twins" or not isinstance(body.get("value"), bool):
            return "unknown rule"
    elif op == "family":
        if fam is not None and not (isinstance(fam, str) and FAM_RE.match(fam) and fam in state.members):
            return "unknown family"
        if not (body.get("in") or body.get("out")):
            return "nothing to change"
        go = body.get("go")
        if go is not None and go not in (body.get("in") or []) and not (fam and go in state.members.get(fam, ())):
            return "the go-to look must be one of the slides in the family"
    elif op == "prefer":
        if not (isinstance(fam, str) and fam in state.members and body.get("vid") in state.members[fam]):
            return "that slide is not in that family"
    elif op == "lang":
        if body.get("lang") not in LANGS or not body.get("in"):
            return "unknown language"
    elif op == "owner":
        decks = body.get("decks")
        if body.get("value") not in OWNER or not (isinstance(decks, list) and decks and all(isinstance(d, str) and VID_RE.match(d) for d in decks)):
            return "unknown deck or answer"
        marks = ",".join("?" * len(decks))
        if conn.execute(f"SELECT count(*) FROM decks WHERE sha IN ({marks})", decks).fetchone()[0] != len(set(decks)):
            return "some decks are not in this build"
    elif op == "mark":
        if body.get("value") not in MARKS or not body.get("in"):
            return "unknown mark"
        if body.get("note") is not None and not (isinstance(body["note"], str) and len(body["note"]) <= 500):
            return "the note must be text, at most 500 characters"
    elif op == "undo":
        ref = state.by_id.get(body.get("ref"))
        if not ref or ref["op"] == "undo" or ref["id"] in state.undone:
            return "nothing to undo"
    if "basis" in body and not isinstance(body["basis"], dict):
        return "bad basis"
    return None


# ---------------------------------------------------------------------------
# The build's looks and suggestions (cached until the database changes)
# ---------------------------------------------------------------------------

TOK = re.compile(r"[^\W_]+")


def text_words(text: str | None) -> set[str]:
    return {t for t in TOK.findall(unicodedata.normalize("NFC", text or "").lower()) if len(t) > 1 and not t.isdigit()}


class Index:
    def __init__(self, conn: sqlite3.Connection):
        q = lambda sql, *a: conn.execute(sql, a).fetchall()
        tables = {r[0] for r in q("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.has_suggestions = "sugg" in tables
        self.decks = {r[0]: {"name": r[1], "date": r[2], "own": r[3]} for r in q("SELECT sha, name, best_date, author_is_owner FROM decks")}
        self.v = {}
        for r in q("SELECT v.vid, v.first_date, v.last_date, v.others_only, v.all_hidden, s.title, s.body, s.thumb,"
                   " s.approximate, s.media_count, s.deck_sha, s.idx, s.full FROM versions v JOIN slides s ON s.id = v.rep_slide"):
            self.v[r[0]] = {"first": r[1], "last": r[2], "others": r[3], "hidden": r[4], "title": r[5], "body": r[6],
                            "thumb": r[7], "approx": r[8], "media": r[9] or 0, "deck": r[10], "idx": r[11], "full": r[12],
                            "decks": set()}
        for vid, sha, idx, hidden in q("SELECT content_hash, deck_sha, idx, hidden FROM slides"):
            self.v[vid]["decks"].add(sha)
        self.look_of = {v: v for v in self.v}
        if "looks" in tables:
            self.look_of.update(dict(q("SELECT vid, look FROM looks")))
        self.look_vids = collections.defaultdict(list)
        for v, l in self.look_of.items():
            self.look_vids[l].append(v)
        self.sugg = []
        if self.has_suggestions:
            parts = collections.defaultdict(list)
            for sid, look, kind, score, partner in q("SELECT sid, look, kind, score, partner FROM sugg_look"):
                parts[sid].append({"look": look, "kind": kind, "score": score, "partner": partner})
            for sid, nl, nv, nd, first, last, value, own, tog in q("SELECT * FROM sugg ORDER BY sid"):
                self.sugg.append({"sid": sid, "looks": parts[sid], "value": value, "own": own,
                                  "together": json.loads(tog or "[]"), "n_decks": nd})
        self.sugg_of_look = {p["look"]: s for s in self.sugg for p in s["looks"]}
        self.lang = {}
        if "lang" in tables:
            self.lang = {r[0]: (r[1], r[2], r[3]) for r in q("SELECT vid, lang, how, basis FROM lang")}
        meta = dict(q("SELECT key, value FROM meta"))
        self.meta = meta
        self.guess = estimate_owners(conn, self.look_of)

    def title(self, vid: str) -> str:
        d = self.v[vid]
        t = (d["title"] or "").strip() or next((x.strip() for x in (d["body"] or "").split("\n") if x.strip()), "")
        return t or "(no text on slide)"

    def span(self, vids) -> dict:
        firsts = [self.v[v]["first"] for v in vids if self.v[v]["first"]]
        lasts = [self.v[v]["last"] for v in vids if self.v[v]["last"]]
        decks = set().union(*(self.v[v]["decks"] for v in vids)) if vids else set()
        return {"first": min(firsts) if firsts else None, "last": max(lasts) if lasts else None, "decks": decks}


_index: dict = {}


def index(conn: sqlite3.Connection, db_path: Path) -> Index:
    stamp = db_path.stat().st_mtime_ns
    if _index.get("stamp") != stamp:
        _index.update(stamp=stamp, idx=Index(conn))
    return _index["idx"]


# ---------------------------------------------------------------------------
# Whose deck is it? (an estimate; the owner decides)
# ---------------------------------------------------------------------------

# Names that tools and templates write into the author fields. "Steve Canny" is
# python-pptx's default; "Walnut Exporter" is an export tool's.
NOT_A_PERSON = {"pptxgenjs", "python-pptx", "microsoft office user", "office user", "user", "admin", "administrator",
                "author", "unknown", "apache poi", "aspose", "powerpoint", "steve canny", "walnut exporter"}
SHARED_MIN = 3      # slides shared with your own decks needed to count as a sign it is yours


def initials(names) -> str:
    """The owner's initials ("jj" for joakim, jardenberg), with two or more names."""
    return "".join(n[0] for n in names) if len(names) >= 2 else ""


def owner_match(text: str | None, names) -> bool:
    """The rule build_db uses: one owner name as a whole word, or (with two or
    more names) all of them inside one word, such as "adalovelace"."""
    t = unicodedata.normalize("NFC", text or "").lower()
    words = set(TOK.findall(t))
    squashed = "".join(TOK.findall(t))
    return bool(names) and (any(n in words for n in names) or (len(names) >= 2 and all(n in squashed for n in names)))


def who(field: str | None, names) -> str:
    """'you', 'other' or '' (blank or an app's placeholder name)."""
    f = (field or "").strip()
    if not f or f.lower() in NOT_A_PERSON:
        return ""
    if owner_match(f, names):
        return "you"
    # Just your initials ("JJ", "J.J.") counts as you.
    ini = initials(names)
    if ini and "".join(TOK.findall(unicodedata.normalize("NFC", f).lower())) == ini:
        return "you"
    return "other"


def estimate_owners(conn: sqlite3.Connection, look_of: dict) -> dict:
    """For every deck: {'guess': mine | others | unsure, 'why': [reasons], 'ask': bool}.

    From the file's author and last-editor fields, the owner's name on the
    slides, slides shared with decks the owner made, and the owner's name or
    initials in the file name. Inferred; review cards ask about unclear decks."""
    import settings
    names = settings.owner_names()
    ini = initials(names)
    decks = conn.execute("SELECT sha, name, creator, last_modified_by, slide_count FROM decks").fetchall()
    meta = {}
    for sha, name, cr, ed, n in decks:
        meta[sha] = (who(cr, names), who(ed, names))
    by_meta = {sha for sha, (c, e) in meta.items() if c == "you" or (c == "" and e == "you")}
    own_looks, slides = set(), collections.defaultdict(list)
    for sha, vid, title, body, footer in conn.execute("SELECT deck_sha, content_hash, title, body, footer FROM slides"):
        text = " ".join(filter(None, (title, body, footer)))
        slides[sha].append((look_of.get(vid, vid), text))
        if sha in by_meta and text_words(title) | text_words(body):
            own_looks.add(look_of.get(vid, vid))
    out = {}
    for sha, name, cr, ed, n in decks:
        c, e = meta[sha]
        ss = slides.get(sha, [])
        named = sum(1 for _, t in ss if owner_match(t, names))
        shared = 0 if sha in by_meta else sum(1 for lk, t in ss if lk in own_looks and t.strip())
        file_words = set(TOK.findall(unicodedata.normalize("NFC", name or "").lower()))
        in_name = (ini and ini in file_words) or owner_match(name, names)
        why, signals, notes = [], [], []
        if named:
            signals.append(f"your name is on {named} of {len(ss)} slides")
        # One or two shared slides are usually a template (a title or a thank-you
        # slide), so they are shown but do not count.
        if shared >= SHARED_MIN:
            signals.append(f"{shared} of {len(ss)} slides also appear in decks you made")
        elif shared:
            notes.append(f"only {shared} of {len(ss)} slides also appear in decks you made, too few to count (often a template)")
            shared = 0
        if in_name:
            signals.append("the file name has your name or initials")
        if c == "you":
            out[sha] = {"guess": "mine", "why": ["you are the author"], "ask": False}
            continue
        if c == "" and e == "you":
            out[sha] = {"guess": "mine", "why": ["you saved it last; no author is recorded"], "ask": False}
            continue
        if c == "other" and e == "you":
            why = [f"{cr.strip()} is the author and you saved it last"] + signals + notes
            out[sha] = {"guess": "mine" if signals else "unsure", "why": why, "ask": True}
        elif c == "" and e == "":
            blank = [x.strip() for x in (cr, ed) if x and x.strip()]
            first = (f"the author fields hold only a tool’s default name ({', '.join(dict.fromkeys(blank))})" if blank
                     else "no author or last editor is recorded")
            why = [first] + (signals or ["nothing else points to you"]) + notes
            out[sha] = {"guess": "mine" if signals else "unsure", "why": why, "ask": True}
        else:
            people = ", ".join(dict.fromkeys(x.strip() for x in (cr, ed) if x and who(x, names) == "other"))
            why = [f"author or last editor: {people}"] + signals + notes
            out[sha] = {"guess": "others", "why": why, "ask": bool(named or shared)}
    return out


# ---------------------------------------------------------------------------
# Decisions applied to the build
# ---------------------------------------------------------------------------

class Model:
    """The decision state applied to one build."""

    def __init__(self, state: State, idx: Index):
        self.s, self.i = state, idx
        self.fams = {f: {v for v in m if v in idx.v} for f, m in state.members.items()}
        self.fams = {f: m for f, m in self.fams.items() if m}            # present families
        self.dormant = sum(1 for f, m in state.members.items() if m and f not in self.fams)
        decided = set(state.fam_of) | {v for m in state.excluded.values() for v in m} | set(state.apart)
        self.missing = sum(1 for v in decided if v not in idx.v)
        self.twins = state.rules.get("twins")
        # Whose deck: your answer (confirmed), else the estimate (inferred).
        self.owner = {}
        for sha in idx.decks:
            if state.owner.get(sha) in OWNER:
                self.owner[sha] = (state.owner[sha], "confirmed")
            else:
                self.owner[sha] = (idx.guess.get(sha, {}).get("guess", "unsure"), "inferred")
        self.own_decks = {sha for sha, (v, _) in self.owner.items() if v in ("mine", "mixed")}
        # Identical-looking copies the owner said are not the same slide: the
        # set no longer counts as one slide, whatever the rule says.
        self.split = set()
        for lk, vs in idx.look_vids.items():
            if len(vs) > 1:
                seen = {}
                for v in vs:
                    for e, g in state.apart.get(v, ()):
                        if seen.setdefault(e, g) != g:
                            self.split.add(lk)
        # With the twin rule on, copies of a confirmed version join its family (derived).
        self.derived_fam = {}
        if self.twins:
            for f, m in self.fams.items():
                for v in list(m):
                    if idx.look_of[v] in self.split:
                        continue
                    for x in idx.look_vids[idx.look_of[v]]:
                        if x not in m and x not in state.fam_of and x not in state.excluded.get(f, ()):
                            self.derived_fam[x] = f

    def fam(self, vid: str) -> str | None:
        f = self.s.fam_of.get(vid)
        if f in self.fams:
            return f
        return self.derived_fam.get(vid)

    def fam_vids(self, f: str) -> list[str]:
        return sorted(self.fams.get(f, set()) | {v for v, g in self.derived_fam.items() if g == f})

    def group_key(self, vid: str) -> tuple[str, str]:
        f = self.fam(vid)
        if f:
            return ("fam", f)
        if self.twins and self.i.look_of.get(vid, vid) not in self.split:
            return ("look", self.i.look_of.get(vid, vid))
        return ("vid", vid)

    def lang(self, vid: str) -> tuple[str | None, str, str]:
        """(language code or None, label, basis): the owner's correction for
        this slide or an identical-looking copy (confirmed), else the guess."""
        if vid in self.s.lang:
            return self.s.lang[vid], "confirmed", "you set it"
        for x in self.i.look_vids.get(self.i.look_of.get(vid, vid), ()):
            if x in self.s.lang:
                return self.s.lang[x], "confirmed", "you set it for an identical-looking copy"
        lg, how, basis = self.i.lang.get(vid, (None, "none", ""))
        return lg, "inferred", basis

    def marks(self) -> dict[str, tuple[str, str, str]]:
        """Starred and retired slides: vid -> (star / retire, at, note). A mark
        on any version of a slide (a confirmed family, or identical copies
        counted as one) covers all its versions; the newest mark wins."""
        if getattr(self, "_marks", None) is not None and self._marks_stamp == self.s.stamp:
            return self._marks
        out = {}
        for key in {self.group_key(v) for v in self.s.mark if v in self.i.v}:
            vids = self.group_vids(key)
            newest = max((self.s.mark[x] for x in vids if x in self.s.mark), key=lambda t: t[0])
            if newest[1] in ("star", "retire"):
                for x in vids:
                    out[x] = newest[1:]
        self._marks, self._marks_stamp = out, self.s.stamp
        return out

    def mark(self, vid: str) -> tuple[str, str, str] | None:
        return self.marks().get(vid)

    def group_vids(self, key: tuple[str, str]) -> list[str]:
        kind, k = key
        if kind == "fam":
            return self.fam_vids(k)
        if kind == "look":
            return list(self.i.look_vids[k])
        return [k]

    def looks_of_fam(self, f: str) -> list[str]:
        """Looks of a family, newest first."""
        looks = {self.i.look_of[v] for v in self.fam_vids(f)}
        return sorted(looks, key=lambda l: (self.i.span(self.i.look_vids[l])["last"] or "", l), reverse=True)

    def default_face(self, looks: list[str]) -> str:
        """The newest look whose preview is complete; ties go to more decks."""
        def key(l):
            vs = self.i.look_vids[l]
            sp = self.i.span(vs)
            d = self.i.v[l]
            return (d["media"] > 0 or not any(self.i.v[x]["media"] for x in looks), not d["approx"], sp["last"] or "", len(sp["decks"]), l)
        return max(looks, key=key)   # the look id breaks exact ties, so the order of looks never matters

    def go_to(self, f: str) -> tuple[str, bool]:
        """(face vid, chosen by the owner)."""
        p = self.s.preferred.get(f)
        if p and p in self.i.v and self.fam(p) == f:
            old = self.s.legacy_go.get(f)
            if old is None or self.i.look_of[p] != self.default_face(sorted({self.i.look_of[v] for v in old if v in self.i.look_of}) or [self.i.look_of[p]]):
                return self.i.look_of[p], True
        return self.default_face(self.looks_of_fam(f)), False

    def face(self, key: tuple[str, str]) -> str:
        kind, k = key
        if kind == "fam":
            return self.go_to(k)[0]
        return k

    # -- apartness -----------------------------------------------------------

    def unit_vids(self, unit) -> set[str]:
        kind, k = unit
        return set(self.fam_vids(k)) if kind == "fam" else set(self.i.look_vids[k])

    def apart(self, a, b) -> bool:
        va, vb = self.unit_vids(a), self.unit_vids(b)
        ea = {x for v in va for x in self.s.apart.get(v, ())}
        eb = {x for v in vb for x in self.s.apart.get(v, ())}
        ia = collections.defaultdict(set)
        for e, g in ea:
            ia[e].add(g)
        for e, g in eb:
            if e in ia and ia[e] - {g}:
                return True
        if a[0] == "fam" and vb & self.s.excluded.get(a[1], set()):
            return True
        if b[0] == "fam" and va & self.s.excluded.get(b[1], set()):
            return True
        return False

    # -- review queue ----------------------------------------------------------

    def owner_cards(self) -> list[str]:
        """Decks to ask about: unclear estimates you have not answered.
        Probably yours first (quick yeses), then unsure, then probably not; newest first."""
        ask = [sha for sha, g in self.i.guess.items() if g["ask"] and sha not in self.s.owner]
        rank = {"mine": 0, "unsure": 1, "others": 2}
        ask.sort(key=lambda sha: (self.i.decks[sha]["date"] or ""), reverse=True)
        return sorted(ask, key=lambda sha: rank[self.i.guess[sha]["guess"]])

    def open_cards(self) -> list[dict]:
        cards = []
        for s in self.i.sugg:
            units = {}
            for p in s["looks"]:
                fams = collections.Counter(self.fam(v) for v in self.i.look_vids[p["look"]] if self.fam(v))
                unit = ("fam", fams.most_common(1)[0][0]) if fams else ("look", p["look"])
                units.setdefault(unit, []).append(p)
            keys = list(units)
            keep = set()
            for a in range(len(keys)):
                for b in range(a + 1, len(keys)):
                    if not self.apart(keys[a], keys[b]):
                        keep |= {keys[a], keys[b]}
            if len(keep) < 2:
                continue
            kept = [u for u in keys if u in keep]
            nfam = sum(1 for u in kept if u[0] == "fam")
            kind = "merge" if nfam >= 2 else "join" if nfam == 1 else "new"
            cards.append({"sid": s["sid"], "kind": kind, "units": kept, "parts": units, "sugg": s})
        rank = {"join": 0, "merge": 0, "new": 1}
        cards.sort(key=lambda c: (rank[c["kind"]], -(c["kind"] == "new" and c["sugg"]["own"]), -c["sugg"]["value"], c["sid"]))
        return cards


# ---------------------------------------------------------------------------
# Word changes between two versions of a slide
# ---------------------------------------------------------------------------

def word_diff(old: str, new: str, spans: int = 3, context: int = 3) -> tuple[list[tuple[str, str]], int]:
    """Changed spans from old to new as [(kind, text)], kind in
    {'same', 'del', 'add', 'gap'}, plus the number of spans not shown."""
    a = TOK.findall(unicodedata.normalize("NFC", old or ""))
    b = TOK.findall(unicodedata.normalize("NFC", new or ""))
    ops = [o for o in difflib.SequenceMatcher(a=[x.lower() for x in a], b=[x.lower() for x in b], autojunk=False).get_opcodes()]
    changes = [o for o in ops if o[0] != "equal"]
    out = []
    for n, (tag, i1, i2, j1, j2) in enumerate(changes[:spans]):
        if n:
            out.append(("gap", "…"))
        out.append(("same", " ".join(a[max(0, i1 - context):i1])))
        if tag in ("delete", "replace"):
            out.append(("del", " ".join(a[i1:i2])))
        if tag in ("insert", "replace"):
            out.append(("add", " ".join(b[j1:j2])))
        out.append(("same", " ".join(a[i2:i2 + context])))
    return [x for x in out if x[1]], max(0, len(changes) - spans)


def share(a: str | None, b: str | None) -> int:
    """Percentage of words in common out of words in either (case and numbers ignored)."""
    A, B = text_words(a), text_words(b)
    return round(100 * len(A & B) / len(A | B)) if A | B else 100

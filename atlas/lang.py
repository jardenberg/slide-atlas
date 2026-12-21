"""Language of each slide's on-slide text (title and body), guessed.

The guess counts common function words ("och", "the", "og" ...) and
language-specific letters (å ä ö æ ø ü ß é ñ). A word shared by several
languages counts for each of them in proportion. Slides with too little
text take the main language of the decks they appear in. When a slide has
no typed text, or too little to tell and no deck to follow, the AI
description's reading of the words in the picture decides, where there is
one: a language, or "none" when the slide has no words at all. Every guess is
inferred; the owner can correct it (decisions.py, op "lang").

Usage: python3 -I lang.py --db PATH [--captions captions.jsonl] [--sample N]
"""
from __future__ import annotations

import argparse
import collections
import json
import random
import re
import sqlite3
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

NAMES = {"sv": "Swedish", "en": "English", "da": "Danish", "no": "Norwegian", "de": "German", "fi": "Finnish",
         "fr": "French", "es": "Spanish", "nl": "Dutch", "mixed": "Mixed", "other": "Other", "none": "No words"}
AI_LANGS = {"en", "sv", "da", "no", "de", "fi", "fr", "es", "nl", "mixed", "other", "none"}

STOP = {
    "en": """the and to of a in is it that for you with on as are be this was have or at by not but from we they an will
             can what how your our if all more when there which about do does has their would should these those than then
             into just so up out who why where my me us its been were being i""",
    "sv": """och att det som en är på för med av inte till den har de om ett vi kan men så jag du var man eller hur vad när
             från alla mer nu sig ska bara också efter under vara blir där här våra vår vårt oss sina sin dem deras hos mot
             utan mycket genom varför vilka vilket inom alltid aldrig ingen inga något några detta dessa denna i får""",
    "da": """og at det som en er på for med af ikke til den har de om et vi kan men så jeg du var man eller hvordan hvad når
             fra alle mere nu sig skal bare også efter under være bliver der her vores os dem deres hos mod uden meget gennem
             hvorfor hvilke inden altid aldrig ingen noget nogle dette disse denne i får dig mig jer blev fik lidt syv uge
             uger ugen""",
    "no": """og at det som en er på for med av ikke til den har de om et vi kan men så jeg du var man eller hvordan hva når
             fra alle mer nå seg skal bare også etter under være blir der her våre vår oss dem deres hos mot uten mye gjennom
             hvorfor hvilke innen alltid aldri ingen noe noen dette disse denne i får å deg meg dere ble fikk litt sju
             uke uker uken veldig ikkje kva""",
    "de": """und der die das ist nicht zu den mit von sie es ein eine auf für im dem sich auch wir ich sind wie werden wird
             oder aber bei nach noch nur kann mehr durch wenn schon über unsere unser haben hat was wo warum""",
    "fr": """le la les des est et un une du en que qui pour pas dans sur au aux avec ce cette il nous vous sont par plus mais
             ou son ses leur être avoir comme tout""",
    "es": """el la los las de que y en un una es por para con no se del al lo como más pero su sus este esta son también muy""",
    "fi": """ja on ei että se ovat oli tämä ne mutta kun niin myös kuin joka jos sen hän me te he mitä miten miksi voi""",
    "nl": """de het een en van is niet op te dat die met voor zijn er aan als ook maar om bij nog naar wat hoe waarom wij ze je""",
}
STOP = {k: set(v.split()) for k, v in STOP.items()}
# Danish and Norwegian share most function words: they compete with other
# languages as one group, then are told apart by the words only one uses.
GROUP = {"da": "dano", "no": "dano"}
GROUP_WORDS = collections.defaultdict(set)
for _lg, _ws in STOP.items():
    GROUP_WORDS[GROUP.get(_lg, _lg)] |= _ws
_k = collections.Counter(w for ws in GROUP_WORDS.values() for w in ws)
WEIGHT = {w: {g: 1 / _k[w] for g, ws in GROUP_WORDS.items() if w in ws} for w in _k}
ONLY = {"da": STOP["da"] - STOP["no"], "no": STOP["no"] - STOP["da"]}
LETTERS = [  # (letters, {language: points per word containing one})
    ("äö", {"sv": 0.6, "de": 0.2, "fi": 0.2}),
    ("å", {"sv": 0.4, "dano": 0.3}),
    ("æø", {"dano": 0.8}),
    ("üß", {"de": 0.8}),
    ("éèçàêë", {"fr": 0.4}),
    ("ñ", {"es": 0.8}),
]
STRONG, WEAK, MARGIN = 2.0, 0.6, 2.0
TOK = re.compile(r"[^\W_]+")


def guess(text: str | None) -> tuple[str | None, float, str]:
    """(language or None, score, basis) for one text."""
    toks = [t for t in TOK.findall(unicodedata.normalize("NFC", text or "").lower()) if not t.isdigit()]
    score = collections.Counter()
    seen = collections.defaultdict(list)
    letters = collections.defaultdict(set)
    for t in toks:
        for lg, w in WEIGHT.get(t, {}).items():
            score[lg] += w
            if t not in seen[lg]:
                seen[lg].append(t)
        for chars, pts in LETTERS:
            hit = [ch for ch in chars if ch in t]
            if hit:
                for lg, p in pts.items():
                    score[lg] += p
                    letters[lg].update(hit)
    if not toks:
        return None, 0.0, "no text on the slide"
    if not score:
        return None, 0.0, "no function words or telling letters"
    (best, s1), *rest = score.most_common(2) + [("", 0.0)]
    s2 = rest[0][1]
    name = lambda g: "Danish or Norwegian" if g == "dano" else NAMES[g]
    if s1 < WEAK or s1 < MARGIN * s2:
        why = f"unclear: {name(best)} {s1:.1f}" + (f", {name(rest[0][0])} {s2:.1f}" if s2 else "")
        return None, s1, why
    parts = []
    lg = best
    if best == "dano":
        da = sum(1 for t in toks if t in ONLY["da"])
        no = sum(1 for t in toks if t in ONLY["no"])
        lg = "no" if no > da else "da"
        if da == no:
            parts.append("Danish or Norwegian: no word only one of them uses, Danish assumed")
    if seen[best]:
        shown = ", ".join(seen[best][:5]) + (f" (+{len(seen[best]) - 5} more)" if len(seen[best]) > 5 else "")
        parts.append(f"{NAMES[lg]} function words: {shown}")
    if letters[best]:
        parts.append("letters " + "/".join(sorted(letters[best])))
    if s1 < STRONG:
        parts.append("little evidence")
    return lg, s1, "; ".join(parts)


SCHEMA = """
CREATE TABLE lang(vid TEXT PRIMARY KEY, lang TEXT, how TEXT, basis TEXT);
CREATE INDEX lang_lang ON lang(lang);
"""


def ai_readings(captions: dict | None) -> dict[str, tuple[str, str]]:
    """{vid: (language, model name)} from AI descriptions (ai.choose)."""
    out = {}
    for vid, e in (captions or {}).items():
        lg = str((e.get("output") or {}).get("language") or "").strip().lower()
        if lg in AI_LANGS:
            out[vid] = (lg, e.get("model") or "")
    return out


def build(db: sqlite3.Connection, captions: dict | None = None) -> dict:
    """Guess every version's language; write table lang; return meta values.
    captions: AI descriptions by version (ai.choose), used where the text
    cannot tell."""
    db.executescript(SCHEMA)
    ai = ai_readings(captions)
    try:
        import ai as AI
        model_name = AI.model_name
    except Exception:
        model_name = lambda m: m or "an AI model"
    own = {}
    for vid, t, b in db.execute("SELECT v.vid, s.title, s.body FROM versions v JOIN slides s ON s.id = v.rep_slide"):
        own[vid] = guess((t or "") + "\n" + (b or ""))
    # Each deck's main language: at least 3 visible slides with a guess, 60% of them one language.
    per_deck = collections.defaultdict(collections.Counter)
    uses = collections.defaultdict(set)
    for vid, sha, hidden in db.execute("SELECT content_hash, deck_sha, hidden FROM slides"):
        uses[vid].add(sha)
        if not hidden and own[vid][0]:
            per_deck[sha][own[vid][0]] += 1
    main = {}
    for sha, c in per_deck.items():
        lg, n = c.most_common(1)[0]
        if n >= 3 and n >= 0.6 * sum(c.values()):
            main[sha] = (lg, n, sum(c.values()))
    # Languages common in this archive (5%+ of confident guesses) may rest on thin
    # evidence (one telling word or letter); rarer ones need more, or the deck's backing.
    strong = collections.Counter(lg for lg, s, _ in own.values() if lg and s >= STRONG)
    common = {lg for lg, n in strong.items() if n >= 0.05 * sum(strong.values())}
    rows, counts = [], collections.Counter()
    for vid, (lg, s, why) in own.items():
        deck_langs = collections.Counter(main[d][0] for d in uses[vid] if d in main)
        if lg and s < STRONG and lg not in common and lg not in deck_langs:
            thin = f"little evidence for {NAMES[lg]}, which is rare in this archive ({why})"
            if deck_langs:
                dl = deck_langs.most_common(1)[0][0]
                lg, how, basis = dl, "deck", f"{thin}; its decks are mostly {NAMES[dl]}"
            else:
                lg, how, basis = None, "none", thin
        elif lg in ("da", "no") and "Danish assumed" in why and deck_langs.keys() & {"da", "no"}:
            # Danish or Norwegian with no word telling them apart: follow the deck.
            dl = max(deck_langs.keys() & {"da", "no"}, key=lambda x: deck_langs[x])
            lg, how, basis = dl, "text", why.replace("Danish assumed", f"{NAMES[dl]} like its deck")
        elif lg:
            how, basis = ("text", why)
        elif why == "no text on the slide":
            how, basis = "notext", why
        else:
            c = collections.Counter(main[d][0] for d in uses[vid] if d in main)
            if c:
                lg = c.most_common(1)[0][0]
                n = sum(1 for d in uses[vid] if d in main and main[d][0] == lg)
                how = "deck"
                basis = (f"too little text to tell ({why}); {plural(n, 'deck')} it appears in "
                         f"{'is' if n == 1 else 'are'} mostly {NAMES[lg]}")
            else:
                how, basis = "none", f"too little text to tell ({why}), and its decks have no clear main language"
        if lg is None and vid in ai:
            alg, model = ai[vid]
            by = f"{model_name(model)}, from the slide picture"
            if alg == "none":
                basis = f"no words on the slide, typed or in the picture (read by {by})"
            else:
                basis = (f"{'no typed text' if how == 'notext' else basis}; "
                         f"the words in the picture read as {NAMES[alg]} (read by {by})")
            lg, how = alg, "ai"
        rows.append((vid, lg, how, basis))
        counts[(lg or ("notext" if how == "notext" else "unknown"), how)] += 1
    db.executemany("INSERT INTO lang VALUES (?,?,?,?)", rows)
    by_lang = collections.Counter()
    for (lg, how), n in counts.items():
        by_lang[lg] += n
    return {"lang_counts": json.dumps(dict(by_lang.most_common())), "lang_common": json.dumps(sorted(common)),
            "lang_by_how": json.dumps({f"{lg}/{how}": n for (lg, how), n in sorted(counts.items())})}


def plural(n: int, word: str) -> str:
    return f"{n} {word if n == 1 else word + 's'}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True, help="atlas.sqlite: table lang and the language counts are rewritten")
    ap.add_argument("--captions", help="captions.jsonl from the description tool, for slides the text cannot tell")
    ap.add_argument("--sample", type=int, default=0)
    a = ap.parse_args()
    db = sqlite3.connect(a.db)
    db.execute("DROP TABLE IF EXISTS lang")
    caps = None
    if a.captions:
        import ai as AI
        caps = AI.choose(Path(a.captions))
    stats = build(db, caps)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'meta'").fetchone():
        db.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", list(stats.items()))
    db.commit()
    print(json.dumps({k: json.loads(v) for k, v in stats.items()}, indent=1))
    if a.sample:
        rows = db.execute("SELECT l.vid, l.lang, l.how, l.basis, s.title, s.body FROM lang l JOIN versions v ON v.vid = l.vid"
                          " JOIN slides s ON s.id = v.rep_slide").fetchall()
        for vid, lg, how, basis, t, b in random.Random(7).sample(rows, a.sample):
            txt = ((t or "") + " / " + (b or "")).replace("\n", " / ")[:80]
            print(f"{lg or '?':5} {how:5} | {txt} || {basis[:70]}")


if __name__ == "__main__":
    main()

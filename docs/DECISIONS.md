# Decisions: which slides are one slide

Slide Atlas suggests which slide versions belong together. You decide. Your decisions live in one file, `data/decisions.jsonl`, kept apart from the database. The database can be rebuilt from the decks at any time; the decision file is never rebuilt, never rewritten, only added to. `rebuild.sh` copies it to `data/backups/` before each database build.

## Terms

- **Version**: one exact slide content, named by its content hash (`vid`, 64 hex characters).
- **Look**: versions that look identical: the same words (case, punctuation, footers, dates and slide numbers ignored) and each picture within 4 of 64 fingerprint bits of another copy in the set (a chain, so the two ends can differ a little more). Slides without text join a look only with an identical picture fingerprint. Copies shown together in one talk are never put in one look. Derived.
- **Language**: the language of a slide's own text (title and body, not notes), guessed from common function words ("och", "the", "og") and telling letters (å ä ö æ ø). Danish and Norwegian are told apart by words only one of them uses, else by the deck. Slides with too little text take the main language of their decks. Inferred; you can correct it on the slide page, which makes it confirmed for the slide and its identical-looking copies. A check of 211 sampled slides against human-style reading found text-based guesses right 97% of the time and deck-based guesses about 80% (most misses were slides mixing Swedish and English).
- **Suggestion**: looks that are probably one slide: the same words in another design, edited wording (at least half of the words shared, with at least 6 words), or a translation. A translation link needs different languages, pictures within 12 of 64 fingerprint bits or a shared embedded image, a shared rare word (a name or brand found on at most 30 looks) or image, lines of similar length (on average at least 60%), total lengths within 60%, and the same numbers. In a check of 343 candidates, 86% of the links kept were real translations. Inferred. Never suggested: two slides shown together in one talk (both visible in a deck of at most 80 slides, or within 3 slides of each other in a longer deck).
- **Family**: versions you confirmed as one slide. Confirmed.

## Review

`/review` shows one card at a time: first the rule card (do identical-looking copies count as one slide?), then "Is this your deck?" cards for decks whose owner is unclear (keys `Y` mine, `N` someone else's, `M` mixed: both; probably-yours decks first), then cards that add looks to a family you confirmed, then new suggestions from your own decks, highest value first (recent decks and your own decks weigh more), then others' material.

Keys: `Y` yes, `N` no, `1`–`9` leave a look out or back in, `S` skip for now, `U` undo your last decision, `O` open the newest look, `?` highlight the key line.

On a slide page, "+ same slide" links two slides by hand, for example a slide and its translation; "Not part of this slide" takes a look out of its family; "Make this the go-to look" chooses the face search shows; "not the same slide" under identical-looking copies keeps that set apart even when the rule says copies count as one; "correct it…" sets the language.

## File format, version 1

One JSON object per line, UTF-8. Every line has:

| Field | Meaning |
|---|---|
| `v` | format version, `1` |
| `id` | random event id (12 hex) |
| `at` | local time with offset, ISO 8601 |
| `op` | `rule`, `family`, `different`, `prefer`, `lang`, `owner`, `mark` or `undo` |
| `loc` | for every slide named: `deck sha256:slide number` where it was found, so a decision can be read without the database |
| `app` | app version that wrote the line |
| `basis` | optional: what the decision was based on (card kind, suggestion links and scores, thresholds) |

Operations:

- `rule`: `name` (`twins`), `value` (true/false). The latest line wins.
- `family`: `fam` (`f` + 8 hex; new when the app creates it), `in` (versions that join it; a version can be in one family only and moves when it joins another), `out` (versions kept out of it), optional `go` (the go-to version). From 0.5.1 a review card writes `go` only when you picked the look, and marks it with `basis.go: "chosen"`; a card answer from before 0.5.1 always carried the pre-ticked look, so it counts as your choice only when it differs from the look the card would have ticked.
- `different`: `groups`, two or more lists of versions that are not one slide. A suggestion that only links them does not come back. With `basis.from` = `copies`, two identical-looking copies that are not the same slide (for example a progress slide with another step marked): their whole set then no longer counts as one slide.
- `prefer`: `fam`, `vid`: the go-to version of a family.
- `lang`: `in` (versions, normally one look), `lang` (`sv`, `en`, `da`, `no`, `de`, `fi`, `fr`, `es`, `nl`, `mixed`, `other` or `none`): the language of their text. The latest line wins. `basis` records the guess it replaced.
- `owner`: `decks` (deck sha256 fingerprints), `value` (`mine`, `others` or `mixed`), `names` (each deck's file name when decided, so the line can be read without the database). Whose deck it is; the latest line for a deck wins. `basis` records the estimate and its reasons. A decision follows the exact file: an edited and re-saved deck is a new file and gets its own estimate and card.
- `mark`: `in` (the versions of one slide: its family, or its identical-looking copies when they count as one), `value` (`star`, `retire` or `none`), optional `note` (why, at most 500 characters). A mark on any version covers every version of that slide; the newest mark wins, and `none` takes a star or retirement off. Retired slides are left out of search unless asked for. From 0.8.0.
- `undo`: `ref`, the id of an earlier line, which then no longer counts. Undoing an undo is not supported; decide again instead.

Lines with a higher `v`, an unknown `op` or broken JSON are skipped and counted on the About page. Decisions about versions that are not in the current build are kept and apply again when those decks return.

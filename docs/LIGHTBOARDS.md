# Lightboards

A lightboard is a named, ordered selection of slides for one new deck. Each one is a JSON file in `boards/` in the data folder, `boards/<id>.json`. The app writes the whole file at once and keeps the version before the last change as `<id>.json.prev`. Deleting a lightboard moves its file to `boards/deleted/`; nothing is erased. `boards/state.json` names the lightboard that "+" adds to.

Like decisions, lightboards name slides by their content fingerprint (`vid`), so they survive every rebuild. A slide whose decks are gone stays on the lightboard and is shown as not in this build until they return.

## File format, version 1

```json
{"v": 1, "id": "b3f9a1c2", "name": "Kickoff, March",
 "brief": "Audience, purpose, length, language: anything the AI should know",
 "created": "2026-12-21T10:00:00+01:00", "updated": "2026-12-21T11:30:00+01:00",
 "items": [
   {"k": "s1a2b3", "type": "section", "title": "Opening"},
   {"k": "i8f3a1", "type": "slide", "vid": "<64 hex>", "note": "keep the photo, update the numbers", "added": "2026-12-21T10:05:00+01:00"}
 ],
 "checks": {"<vid>": {"at": "2026-12-21T11:00:00+01:00", "model": "claude-sonnet-5-5", "served_by": "claude-sonnet-5-5",
                      "items": [{"claim": "…", "why": "…", "check": "…", "level": "check"}]}},
 "exports": [{"at": "2026-12-21T11:30:00+01:00", "path": "/Users/…/Slide Atlas exports/2026-12-21 Kickoff, March", "slides": 18}]}
```

| Field | Meaning |
|---|---|
| `id` | `b` + 8 hex |
| `items` | in deck order; `k` is a stable key (`i` or `s` + 6 hex). A slide's `vid` is the exact version (look) chosen. |
| `checks` | fact-check answers by slide (inferred · AI). `level` is `check` (likely out of date or wrong today) or `verify` (needs a source or a quick confirmation). An empty `items` list means checked, nothing to flag. Kept by `vid`, so a slide is checked once. |
| `exports` | the last ten export packs, newest first |

## Export pack

`export.py` writes one folder per export in the export folder (Settings, `SLIDE_ATLAS_EXPORTS`), named `<date> <lightboard name>`, with ` (2)`, ` (3)` added rather than writing over an earlier pack. Its contents are listed in the README under "Lightboards and export packs"; `manifest.json` (format 1) holds the same as `brief.md` for programs, with a label on each field: `observed` for what was read from the deck, `derived` for computed spans, `inferred` for deck dates and AI fields.

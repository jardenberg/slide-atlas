# Changelog

All notable changes to Slide Atlas. Newest first. Versions follow semantic versioning; 0.x is an early beta: it works, but expect changes.

## 0.8.0 — 2026-12-21

Lightboards and export packs for building new decks, a fact check with Claude, stars and retirement, and a calmer search page.

- Lightboards: point at any slide in search results, on a deck page or on a slide page and press "+" (or `B` on a slide page) to collect it on a lightboard for a new deck. The lightboard in use is shown at the top right; the Lightboards page lists them all and makes new ones. On a lightboard: drag slides into order or use the arrows, add sections, pick which look of a confirmed slide to use, write a note per slide and a brief for the deck, and show the slides full screen with the arrow keys. A deleted lightboard is moved to `boards/deleted/` in the data folder, never erased.
- Export pack: one new folder per export (`~/Documents/Slide Atlas exports` by default, never over an earlier one) with `brief.md` (the brief, then each slide in order: its source deck, slide number, date and original file, your note, its AI description, text, speaker notes, images, chart data and what to check), the slide pictures, the original images at full size from the stored deck copy, chart data as CSV (read from the chart in the stored deck copy, so each value stays on its own category even when a series has gaps), `manifest.json` for programs, `fact-check.md`, a copy of your template when one is set, and a README with a prompt to paste into Claude to build the deck in your template, with each slide's source in its speaker notes.
- Fact check with Claude: "Check facts with Claude" on a lightboard sends each slide's picture, text, speaker notes, AI description and deck date to Claude (Sonnet 5.5 by default), five slides per request, side by side. It lists figures, years, names, quotes and old client footers to check before use, marked "check" or "verify", on the lightboard and in the export. Answers are kept, so only new slides are checked next time. About a cent a slide.
- Stars and retirement: star a slide (`S` on its page) or retire it with a reason. A mark covers every version of the slide. Retired slides are left out of search unless "include retired slides" is ticked; "starred only" finds the starred ones. Both are decisions (`mark` in `decisions.jsonl`), shown on the slide page and in the history, and can be undone.
- A calmer search page: the search box and one row (Words or Meaning, Only mine, Filters). Search in, language, starred, retired, hidden slides and every copy are under Filters, which shows how many are on. The numbers about the archive moved to the About page, and the explanations of a result list behind "how?".
- Calmer cards: picture, title, years, decks and looks, a star, and one line on why the slide is there. The labelled facts are on the slide page. The results line counts the slides shown, and the versions behind them when they differ.
- Keys: `?` lists them on any page, and `/` goes to the search box from any page, also after using a filter. "(press / to focus)" is gone from the search box.
- A page on another website can no longer start a paid search by meaning in the app: such requests search by words.
- New settings: export folder, deck template and fact-check model.
- `online.py`: a question to Claude may include pictures.

Upgrade: pull and restart `./run.sh`. No rebuild is needed.

## 0.7.0 — 2026-12-21

Search by meaning with Claude, a settings page, and no more "unknown" languages.

- Match: meaning now asks Claude by default, so LM Studio no longer has to run. Claude Haiku 5.5 reads the search and lists words to look for, with synonyms and translations into Swedish and English; word search collects up to 120 candidate slides from the slide text and the AI descriptions, one per look; Claude picks the ones that fit, best first, and each card says in a line why. Press Enter to search by meaning. A search takes 5 to 8 seconds and costs about a third of a cent; the same search again costs nothing until the app restarts. Sent to Anthropic: the search, and each candidate's title, AI description, topics, some of its text, language and years; no pictures, file names or notes. When Claude cannot be asked, search falls back to words and says why.
- Search by meaning with LM Studio, on this Mac only, is still there: choose it on the Settings page.
- A settings page (/settings): every setting, with its value, where it comes from (the page, local.env or the default) and when a change applies. Values saved there are kept in settings.json in the data folder and take precedence over local.env. It also shows whether Anthropic's SDK is installed, which sign-in is used, a button to test it, and this month's searches and cost (from ai-usage.jsonl in the data folder). Only the app's own pages can change settings.
- New settings: what a new search matches (words or meaning), the service for search by meaning (claude, lmstudio or off), the Claude model, and an Anthropic API key (else the sign-in from `ant auth login`).
- Languages: a slide with no typed text takes the AI description's reading of the words in its picture (labelled with the model), or shows as "no words" when there are none at all. In the archive it was built on, the 1,323 slides that showed as "unknown" are now 508 with no words, 706 English, 89 Swedish, 15 mixed and 5 other. Without AI descriptions, they show as "no typed text" or "not sure" instead of "unknown".
- `run.sh` uses `.venv` in the app folder when it is there, the Python environment with Anthropic's SDK (`python3 -m venv .venv && .venv/bin/pip install anthropic`); the description tool uses the same one, so `.venv-captions` is now `.venv`.
- The README has a screenshot of search by meaning.

Upgrade: pull, then run `./rebuild.sh` (or `python3 -I atlas/lang.py --db <data>/db/atlas.sqlite --captions <data>/captions/captions.jsonl`) to get the new languages, and restart `./run.sh`.

## 0.6.0 — 2026-12-21

AI descriptions of every slide, and search by meaning.

- Every slide page has a description by AI, labelled inferred · AI: what the slide says and shows, its point, the picture, its kind, topics, and the names and logos seen, plus what was unclear. It says which model wrote it, when, and from what. Topics and names link to a search of the descriptions.
- Search finds words in the descriptions too. Slides that match only there are listed after the slides that have your words, marked "in the AI description" with the description on the card. "Search in" has a new choice: AI description. Every card shows its description when you point at it.
- Match by meaning: a new switch next to the search box. Your words are compared with each slide's description and text by a local embedding model (bge-m3, which reads Swedish and English) in LM Studio, on this Mac, so a Swedish search finds English slides on the same subject and the other way round. Cards show how close each slide is. Without LM Studio, search falls back to words and says why.
- "Close in meaning" on each slide page: the twelve slides nearest in meaning, often the same subject in another deck, design or language.
- The descriptions live in their own database (db/ai.sqlite), so a rebuild never loses them. `rebuild.sh` loads new descriptions and embeds new or changed ones when LM Studio is open; `python3 -I atlas/ai.py` does it on its own.
- The describing tool, `captions/caption.py`, is included: it sends slides to the Claude API and runs only when you start it, with a hard cost cap. In the archive it was built on, 6,405 slides were described by Claude Sonnet 5.5 for about 36 US dollars (Message Batches API). Where a description named something found only in the deck's file name, the slide was described again without it (842 slides), and that version is shown.
- About page: how many slides have a description and an embedding, by which model, and what was sent where.
- New settings: `SLIDE_ATLAS_LMSTUDIO` and `SLIDE_ATLAS_EMBED_MODEL`.

## 0.5.1 — 2026-12-20

Fixes from a review of the decision cards, before the deck cards are answered in earnest.

- Keys: a held key no longer answers the next cards, and a fresh card waits a moment before it takes keys. Clicking a checkbox no longer stops the keys working.
- A double-click or a repeated key records one answer, not two. Undo needs the page to have seen your last decision, so a double U or an old tab cannot undo two.
- "Is this your deck?": other files with the same name each get their own box, with date, how many slides they share with this deck, and their estimate. A box is ticked only when the decks share at least 80% of their slides; skipped decks are left out. History says "and N more decks" when one answer covered several.
- The estimate: your initials alone (such as "JJ") count as you; "Steve Canny" (a code library's default) and "Walnut Exporter" (an export tool) count as no author; one or two template slides shared with your own decks no longer make a deck "probably yours", and the card says so.
- Skipped cards come back at the end, the one skipped longest ago first; "Nothing left" appears only when nothing is open.
- Slide cards: an answer from a tab opened before a rebuild is refused with "reload the page" instead of being applied to other slides. The go-to look is stored only when you pick it, the family's own look can be picked on a join card, and a merge card keeps the look it shows ticked.
- Go-to looks from earlier card answers count as your choice only when they differ from the look the card ticked by default (39 of 273), so a newer look that joins a family can become its face.
- The decision file: a file that does not end in a line break no longer loses the next decision; a damaged or wrongly typed line is skipped and counted on the About page instead of stopping the whole replay; each new decision is read back after it is written.
- Same-day ties between looks are broken the same way everywhere, so the face a card shows is the face search shows.

## 0.5.0 — 2026-12-20

Your own decks, told apart from everyone else's.

- Search shows only slides from your own decks by default. Untick "only slides from your own decks" to include everyone else's; a note says how many decks are left out and how many are still to review.
- Whose deck is it: an estimate for every deck (inferred), from the author and last-editor fields, your name on the slides, slides shared with decks you made, and your name or initials in the file name. Decks with no author recorded no longer count as someone else's by default when the other signs point to you.
- "Is this your deck?" cards in Review for the unclear decks: Y mine, N someone else's, M mixed, with the estimate and its reasons, the author fields, the file path and a strip of slides. One answer can also cover other versions of the file with the same name. Probably-yours decks come first.
- Each deck page says whose deck it is and how that is known, with buttons to set or change it. The deck list, slide pages and slide cards use the same answer.
- Decision file: a new `owner` operation (format still version 1; older app versions skip these lines). See docs/DECISIONS.md.
- README: a status and roadmap section (this is a first MVP; what is next and what is being considered), and a screenshot of a decision card.

## 0.4.0 — 2026-12-20

First public release. Anyone with a Mac can run it on their own decks: nothing personal is built into the code.

### Added

- Settings, read from environment variables or a `local.env` file next to the scripts (see `local.env.example` and the README): data folder, the names that mark your own decks, the header title, folders to search, and folders to skip. With no settings, your own decks are recognised from the Mac account's full name.
- `SLIDE_ATLAS_ROOTS` limits the deck search to chosen folders instead of everything Spotlight knows of.
- A first-run page that says to run `rebuild.sh` when there is no database yet. `rebuild.sh` says what is missing when the extractor is not built, Python is too old or the computer is not a Mac.
- The web app warns when it is started on a network address, because it has no login.
- A licence (MIT) and a README for new users.

### Changed

- Runs on Python 3.9 or newer, including the Python in Apple's command line tools. The database is written in rollback-journal mode so that SQLite builds which cannot open a write-ahead-log database read-only (Apple's) can read it, and paths with `#`, `?` or `%` work.
- `.gitignore` refuses decks, databases, decision files and the data folder's store, extract, render, run and backup folders, so archive content is not committed by accident.
- Decks marked "possibly someone else's" name the owner names that were checked. Owner names match whole words (and all parts written together match inside a word, like an account name), so a name no longer matches inside another name.
- `SLIDE_ATLAS_DATA` may start with `~` or be relative. A missing `SLIDE_ATLAS_ROOTS` folder is reported instead of giving an empty atlas, and folders to skip are skipped also when reached through a link or written in other letter case. The About page names the chosen and skipped folders.
- Only one rebuild runs at a time, and each rebuild builds the database from its own inventory run. An invalid `--since` date gets a plain message.
- README: why Slide Atlas exists, and thanks.
- `run.sh` passes extra options to the web app after the port. The `F` key only goes full screen without Cmd, Ctrl or Alt and outside form fields.
- PowerPoint's bundled fonts are used for previews only when PowerPoint is installed.
- The deck table's owner column is renamed `author_is_owner`. A database rebuild is needed (`rebuild.sh`; no re-extraction).

## 0.3.0 — 2026-12-20

Decision cards and languages. You decide which slide versions are one slide; the atlas suggests, including the same slide in another language.

### Added

- Decision cards: a review queue (`/review`) for family suggestions, a rule card for identical-looking copies, history and undo, and search that shows a confirmed slide once. Decisions live in `data/decisions.jsonl` (format in `docs/DECISIONS.md`); `rebuild.sh` backs it up before each build.
- Language of each slide's text, guessed and labelled inferred, shown on slide pages, search cards and review cards. You can correct it on the slide page. Search has a language filter.
- Translation links: the same slide in another language (for example an English slide and its Swedish translation) is suggested as one slide.
- "not the same slide" under identical-looking copies, for exceptions to the rule that copies count as one.

### Changed

- The header shows the owner's initials (replaced by `SLIDE_ATLAS_TITLE` in 0.4.0).
- A database rebuild is needed (new tables `looks`, `sugg`, `sugg_look`, `lang`, `media`; no re-extraction).

## 0.2.1 — 2026-12-20

### Added

- Search can be limited to one place: everything, on the slide (titles, body text, charts, SmartArt, alt text, footers), titles only, or speaker notes only. When searching everything, cards found only through their speaker notes say "only in speaker notes", and cards found only through a deck name or across fields say so too.
- The web app takes `--data` to serve another data folder.

### Changed

- The word-part index now keeps titles, body text, notes, other slide text and deck names apart, like the word index. A rebuild of the database is needed (`rebuild.sh`; no re-extraction).

## 0.2.0 — 2026-12-20

All locally downloaded decks are now included, whatever their date. An independent audit of the wider archive found the issues fixed below. Extractor `atlas-pptx` 0.2.0 re-read and re-rendered every deck.

### Added

- Scope covers every PowerPoint deck already downloaded on the Mac (in the archive it was built on: 336 decks, 10,019 slide appearances, 6,405 unique slides). The About page shows the real scope, the counts, and the files that were found but could not be used as decks, with the reason for each. `rebuild.sh` now includes every local deck by default; `--since DATE` limits it, and `--force` extracts and renders every deck again.
- Dates in file names are read in more forms: yymmdd (`251024`), yy-mm-dd, and day plus a Swedish or English month and year (`3-4 mars 2026`, `5th May 2025`). The deck page shows the exact text matched and how it was read. When copies of one file carry different dates in their names, all are shown.
- Weak dating evidence for decks with nothing better: the date stamped on the parts inside the file. Last-printed dates are shown too.
- Dates in the future are marked as probably a planned event, on deck pages, slide pages, cards and the deck list.
- Search shows how many slides matched when there are more than it lists, and says when a long search was shortened.
- Footer, date and slide-number text is kept apart and shown separately on the slide page.

### Changed

- Footer, date and slide-number text no longer becomes a slide's title or body, and no longer splits identical slides into different "same words" groups.
- The python-pptx default timestamp (27 January 2013) is no longer read as a real save date.
- Last-saved dates are read as the Mac's local date instead of the UTC date.
- When copies of a file carry different dates in their names, the date closest to the last save is used (the earliest when there is no usable last save), and every candidate is shown.
- Cards and the search API label their dates as inferred.
- Previews that are almost one flat colour are left out of "looks similar", because their picture fingerprints are unreliable.
- Preview notes are labelled by how sure they are. "Preview may be missing the slide's text" is inferred from low contrast, with its basis shown. The font note no longer claims the text is identical; it says letter shapes and line breaks may differ.
- Words of one or two letters (AI, IT, EU) match whole words only, so "AI" no longer finds aim, air or Airbnb. Longer words still match word beginnings.
- A search with no letters or digits says so instead of listing the whole archive.
- Cards mark a slide "planned" only when all its uses are in the future, and "latest use planned" when only the last one is. Future-dated rows in a slide's "Where it appears" table are marked too.
- A python-pptx default "created" stamp is flagged on decks that were later saved by an app.
- Speaker notes no longer include the notes page's own date, number and header text.
- The filter "only decks with you as author" is renamed "only slides from decks you created or last saved", which is what it always did.
- Decks whose extraction failed before are tried again by the next rebuild.

### Fixed

- Search: words with å, ä, ö or é in deck names (stored decomposed by macOS) could not be found by typing them. All indexed text and queries are now normalised.
- Search: word-part matches dropped short words such as "AI", so "AI i vården" listed slides without AI. Short words are now required, and word-part matches are labelled.
- Search: the number of matches is counted exactly. Matches on whole words or word beginnings and matches inside longer words are counted separately and never overlap, and the header says which is which.
- Search: very long queries could run for minutes. Queries are capped at 24 words and 3 seconds.
- Previews: font names with a number in them (such as Univers 57 Condensed) were drawn in Times; emoji turned whole lines into boxes; TIFF images declared as image/tif were not drawn.
- Previews and text: arrows and smileys typed in Wingdings are translated to Unicode (→, ☺), so they show as symbols in previews, slide titles, body text and notes instead of boxes or whole lines of pictures.
- Previews: a browser could keep showing a deck's old preview for a day after a rebuild. Preview addresses now change with every rebuild.
- Previews: when a line's font lacks a character (an arrow, an emoji, a symbol), only that character is borrowed from another font. The line keeps its own font instead of switching wholesale to a different one, and symbol fonts are never used as a stand-in. Invisible emoji style selectors no longer show as boxes.
- Previews: slides with text whose preview is almost one flat colour are flagged as possibly missing their text, with a stricter threshold that no longer catches a single short line on a plain background.
- The deck page lists embedded fonts the preview could not use; it showed none before.
- Videos and audio were counted twice in a slide's media count.
- The web app only answers requests addressed to 127.0.0.1 or localhost, which blocks DNS-rebinding pages, and sends restrictive security headers on every answer, errors included. Other common methods (POST, HEAD and so on) get 405. Bad render paths return 404 instead of 500. Database connections are closed after each request.
- Discovery: reads are also blocked at operating-system level for online-only cloud files, closing the gap between the check and the read. iCloud app folders are labelled as iCloud.

### Known limits

- Discovery uses Spotlight plus a walk of Desktop, Documents and Downloads. A file Spotlight has not indexed yet is picked up by a later rebuild.
- Dates written as dd.mm.yyyy and dates with only a month, quarter or year are not read from file names.
- Previews: SmartArt and charts are not drawn (their text is extracted and searchable); table rows do not grow to fit text; some EMF logos show as grey placeholders; slide text is listed in layer order, not reading order. Symbol fonts other than Wingdings are not translated; slides with such characters are flagged.
- Previews, seen in the 0.2.0 checks: an emoji or arrow on a line that also has "fi", "fl" or "ff" can show as a box (about 15 slides); text in horizontally flipped shapes is drawn mirrored (about 26 slides); some long Courier New lines run off the slide; some plain symbols (↔, ☹) are drawn as colour emoji; emoji joined with a zero-width joiner (🦸‍♀️) are drawn as two symbols. The slide text itself is correct in all of these.
- Wingdings characters inside SmartArt are not translated yet (2 slides).
- `--since` compares with the deck's last-saved stamp, or the file date when there is none. It does not use dates in file names, and decks carrying the python-pptx default stamp count as 2013.
- One unreadable file stops the inventory; the rebuild then stops before touching the database.
- Search treats look-alike letters from other alphabets as different (a Cyrillic ӧ in a name is not found by typing ö).

## 0.1.0 — 2026-12-20

### Added

- Inventory of PowerPoint decks (.pptx, .ppsx) already downloaded on the Mac. Online-only cloud files are detected from the file system and never read or downloaded. Original files are only read, never opened in an editor or changed.
- Content-addressed store: each unique deck file is copied once, named by its SHA-256 fingerprint. Every location of every copy is recorded.
- Extractor `atlas-pptx` 0.1.0 (Rust), built on vendored slideflow-core v1.1.0 (MIT). Per slide: text, speaker notes, hidden flag, layout and theme names, alt text, chart data, SmartArt text, media fingerprints, links, a content fingerprint and a normalised-text fingerprint, plus a 1600 px render, a thumbnail and a picture fingerprint. Office's bundled Aptos fonts are used for rendering.
- SQLite database with Swedish-safe word search (å, ä, ö kept distinct) plus substring search for compound words.
- Local web app on 127.0.0.1:8765: instant search, slide pages, deck pages and a deck list. Every fact is labelled observed, derived, inferred or confirmed. Includes full-screen presenting of a single slide.
- Dating evidence per deck: the date in the file name, or else when it was last saved, with the basis always shown. File modification times are shown but not used, because cloud sync rewrites them.

### Known limits

- Scope: decks last saved or dated from 20 December 2024 that are already on the Mac. Keynote, Google Slides, PDF and older decks are not included yet.
- Previews are approximate where marked: embedded fonts in obfuscated formats fall back to similar fonts, and some charts and SmartArt are not drawn.
- Families of related slides are shown as "same words" and "looks similar" suggestions only. Confirming them with you is the next step.

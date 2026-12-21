# Slide Atlas

A local, searchable archive of every slide you have presented. Slide Atlas finds the PowerPoint decks on your Mac, breaks them into single slides, and shows each slide's versions, the decks it appeared in, and when. Every fact is labelled with how it is known.

It runs on your Mac and your original files are never changed. Two optional features use the Claude API: AI descriptions of the slides, made by a tool you start by hand, and search by meaning, which sends your search and short descriptions of candidate slides when you choose it. Search by meaning can also run on your Mac only, with LM Studio.

**Status: a first MVP (0.7).** Built to explore the idea and get an early version out; it works, but expect rough edges. See [Status and roadmap](#status-and-roadmap).

![A decision card in Slide Atlas: fifteen looks of one slide, with the evidence and what yes and no mean](docs/decision-cards.webp)

*A decision card. Slide Atlas suggests which slides are versions of one slide, labels every fact with how it is known, and you decide with a key press. In the archive it was built on, the cards cover thousands of slides: 1,517 slide versions in 284 suggestions, plus 690 sets of identical-looking copies.*

## What it does

- **Finds your decks.** Every `.pptx` and `.ppsx` file Spotlight knows of, plus your Desktop, Documents and Downloads folders, including local copies in iCloud Drive, Google Drive, OneDrive and Dropbox. Online-only cloud files are skipped, never downloaded. Each unique file is copied once into a local store, named by its fingerprint.
- **Reads every slide.** Text, speaker notes, alt text, chart data, SmartArt text, footers, media, layout and theme, plus a preview image and a picture fingerprint.
- **Search in a blink.** Word and word-part search that keeps å, ä, ö and other letters apart, limited to slide text, titles or speaker notes if you like, with a language filter.
- **Slide and deck pages.** Where a slide appears, first and last seen, identical-looking copies, the same words in another design, and similar layouts. Press `F` to show a slide full screen.
- **Families, decided by you.** Slide Atlas suggests which versions are one slide (the same words, an edited version, or the same slide in another language). You confirm or reject each suggestion on a decision card at `/review`, with the evidence and the effect of each answer shown.
- **Your decks first.** Search shows slides from your own decks by default; one tick adds everyone else's. Whose deck it is comes from an estimate (author fields, your name on the slides, slides shared with your decks), and cards ask you about the unclear ones.
- **Language.** Each slide's language is guessed from its words and can be corrected. A slide with no typed text takes the AI description's reading of the words in its picture, or shows as "no words".
- **AI descriptions (optional).** A description of each slide written by AI from its picture, text and notes: its point, the picture, its kind, topics, and the names and logos seen. Search finds words in them too, so pictures and short slides become findable. Labelled inferred · AI. See [AI descriptions and search by meaning](#ai-descriptions-and-search-by-meaning).
- **Search by meaning (optional).** Claude finds the slides that fit what you mean, in other words or another language, and says in a line why each one fits. Or a local model in LM Studio does it on your Mac only. Each slide page lists the slides closest in meaning.
- **Settings in the app.** A settings page shows every setting, where its value comes from, and when a change applies.

### Labels

| Label | Meaning |
|---|---|
| observed | Read directly from a file or the file system. |
| derived | Computed exactly from observed data (fingerprints, counts, earliest and latest). |
| inferred | A best guess from a rule. The basis is always shown. |
| confirmed | You said so on a decision card or a slide page. |

## Requirements

- macOS (it uses Spotlight and macOS file flags).
- Python 3.9 or newer as `python3`. Apple's command line tools include one: `xcode-select --install`. Only the standard library is used.
- Rust 1.92 or newer to build the extractor once, for example from [rustup.rs](https://rustup.rs) (`rustup update stable` for an older one), plus Apple's command line tools for its C parts.
- Optional: Microsoft PowerPoint. Its bundled fonts make previews closer to the original.
- Optional, for AI descriptions and search by meaning with Claude: an Anthropic API account (Claude Console) and Anthropic's Python SDK in `.venv` in the app folder (see [AI descriptions and search by meaning](#ai-descriptions-and-search-by-meaning)).
- Optional, for search by meaning on your Mac only: [LM Studio](https://lmstudio.ai) with the bge-m3 embedding model.

## Install and run

```bash
git clone https://github.com/jardenberg/slide-atlas.git
cd slide-atlas
cargo build --release -p atlas-pptx
./rebuild.sh
./run.sh
```

Then open http://127.0.0.1:8765. Press `/` to search.

The first `rebuild.sh` copies every deck it finds into the data folder, so it needs disk space for one copy of each unique deck, plus previews. Later runs only process new or changed decks.

```bash
./rebuild.sh --since 2024-01-01   # build the atlas from only the decks last saved (or file-dated) from that date;
                                  # run it again without --since to include everything
./rebuild.sh --force              # extract and render every deck again
./run.sh 8800                     # another port
```

## Settings

All settings are optional. Most can be changed on the Settings page (`/settings`), which shows where each value comes from and when a change applies. Values saved there are kept in `settings.json` in the data folder and take precedence over `local.env`.

`local.env` next to the scripts (copy `local.env.example`) sets the same things as environment variables; `run.sh` and `rebuild.sh` read it, and it is never committed. The data folder can only be set there, because the app must know where the data is before it can read anything saved in it.

| Setting | Default | What it does |
|---|---|---|
| `SLIDE_ATLAS_DATA` | `~/.local/share/slide-atlas/data` | Data folder: deck store, previews, database and your decisions. A relative path is taken from the app folder. |
| `SLIDE_ATLAS_OWNER` | the words of your Mac account's full name | Name parts, separated by commas or spaces, that mark a deck as yours. One part as a whole word in the deck's author or last-editor field is enough (case ignored); with two or more parts, all of them inside one word also count, like the account name `adalovelace`. A common surname therefore also marks colleagues' decks, so list only distinctive parts. Used, with your name on the slides and in file names, to estimate whose deck each one is (inferred); Review asks about unclear decks. |
| `SLIDE_ATLAS_TITLE` | `Slide Atlas` | Name in the header. |
| `SLIDE_ATLAS_ROOTS` | everything Spotlight knows, plus Desktop, Documents, Downloads | Look for decks only in these folders, separated by `:`. |
| `SLIDE_ATLAS_EXCLUDE` | none | Folders to skip, separated by `:`. The data folder and the app folder are always skipped. |
| `SLIDE_ATLAS_LMSTUDIO` | `http://127.0.0.1:1234` | LM Studio's local server, for search by meaning. |
| `SLIDE_ATLAS_EMBED_MODEL` | `text-embedding-bge-m3` | The embedding model in LM Studio. Changing it means embedding every slide again. |
| `SLIDE_ATLAS_MATCH` | `words` | What a new search matches: `words` or `meaning`. |
| `SLIDE_ATLAS_MEANING` | `claude` | Search by meaning with `claude` (online), `lmstudio` (on this Mac only) or `off`. |
| `SLIDE_ATLAS_CLAUDE_MODEL` | `claude-haiku-5-5` | The Claude model for search by meaning: `claude-haiku-5-5`, `claude-sonnet-5-5` or `claude-opus-5-5`. |
| `ANTHROPIC_API_KEY` | none | An Anthropic API key. Without one, the sign-in from `ant auth login` is used. |

Folder paths may start with `~`; a relative path is taken from the app folder.

## Your decisions

Your decisions are kept apart from the database, in `decisions.jsonl` in the data folder. It is append-only: undo adds a line instead of removing one. Decisions are keyed by slide fingerprints, so they survive every rebuild, and `rebuild.sh` keeps a dated copy in `backups/` before each build. The format is in [docs/DECISIONS.md](docs/DECISIONS.md).

## AI descriptions and search by meaning

Both are optional. Without them, Slide Atlas works as before.

Both need Anthropic's Python SDK in a Python environment of its own in the app folder, `.venv`, and a sign-in to the Claude API. `run.sh` uses `.venv` when it is there; without it, everything else works as before.

```bash
python3 -m venv .venv && .venv/bin/pip install anthropic
ant auth login        # or set ANTHROPIC_API_KEY (a key on the Settings page is used by the app only)
```

**Descriptions** are made by `captions/caption.py`, which sends each slide's picture (1600×900), title, text, alt text, speaker notes (cut at 2,000 characters), deck name and date to the Claude API, and appends the answers to `captions/captions.jsonl` in the data folder. It runs only when you start it, and never sends a request that could take the total over the cost cap you give it. A slide already described with the same model and prompt is skipped, so running it again only costs for new slides.

```bash
[ -f local.env ] && { set -a; source local.env; set +a; }
export SLIDE_ATLAS_DATA="${SLIDE_ATLAS_DATA:-$HOME/.local/share/slide-atlas/data}"
mkdir -p "$SLIDE_ATLAS_DATA/captions"
python3 -I captions/sample.py 0 > "$SLIDE_ATLAS_DATA/captions/all-items.json"     # every slide, your own decks first
.venv/bin/python captions/caption.py estimate "$SLIDE_ATLAS_DATA/captions/all-items.json" --models sonnet
.venv/bin/python captions/caption.py batch "$SLIDE_ATLAS_DATA/captions/all-items.json" --models sonnet --cap 40 --run all
python3 -I atlas/ai.py   # load them into the app
```

`batch` uses the Message Batches API: half price, results within hours, and a stopped run picks up where it was with the same `--run` name. In the archive it was built on, 6,405 slides cost about 32 US dollars with Claude Sonnet 5.5, about half a cent a slide. `captions/check.py` lists names a description took from the deck's file name rather than the slide; `--no-deck` describes those slides again without the file name, and the app shows that version.

**Search by meaning** is a switch next to the search box: Match words, or meaning. Press Enter to search by meaning. It works in one of two ways, chosen on the Settings page.

- **With Claude** (the default). Claude Haiku 5.5 reads your search and lists words to look for: its own words, synonyms, and translations into Swedish and English. Word search collects up to 120 candidate slides that have any of them in their text or AI description, one per look. Claude then picks the ones that fit, best first, with a line on why each fits. Sent to Anthropic: your search, and each candidate's title, AI description, topics, some of its text, language and years; never pictures, file names or speaker notes. A search takes 5 to 8 seconds and costs about a third of a cent with Haiku; the Settings page shows this month's total, from `ai-usage.jsonl` in the data folder. The same search again is answered from memory, at no cost, until the app restarts.
- **With LM Studio**, on your Mac only. It needs [LM Studio](https://lmstudio.ai) with its local server on and the bge-m3 embedding model (search for "bge-m3" in LM Studio; about 600 MB). `python3 -I atlas/ai.py` embeds every description, about 3 minutes for 6,400 slides, and `rebuild.sh` embeds new or changed ones when LM Studio is open. A search sends your words to LM Studio on this Mac, never further, and every slide gets a closeness.

Either way, when the service cannot answer, search falls back to words and says why. "Close in meaning" on each slide's page uses the embeddings already made, so it needs neither Claude nor LM Studio running.

![Search by meaning for "getting started": none of the first slides has those words, and a Swedish slide on kickstarting is among them](docs/search-by-meaning.webp)

*Search by meaning for "getting started", with the local model in 0.6: none of the first slides has those words, each card shows how close it is, and a Swedish slide on kickstarting is among them.*

Descriptions and embeddings are kept in `db/ai.sqlite` in the data folder, apart from the slide database, so a rebuild never loses them.

## Privacy and safety

- Everything stays on your Mac, except what the two optional Claude features send (see above): the description tool when you start it, and search by meaning with Claude when you choose Match: meaning. Choose LM Studio on the Settings page and search by meaning never leaves your Mac either.
- An API key saved on the Settings page is kept in `settings.json` in the data folder, readable only by your Mac account, and is not shown in full again.
- The web app listens on 127.0.0.1 and only answers requests addressed to this machine. It has no login, so if you start it on a network address (`./run.sh 8765 --host <address>`), anyone who can reach that address can see every slide and record decisions.
- Original files are only read, never opened in an editor or changed.
- Online-only cloud files are detected from the file system and never read, so they are never downloaded.
- The data folder holds copies of your decks. Treat it like the decks themselves.

## Layout

- `atlas/`: Python (standard library only, except `online.py`, which needs Anthropic's SDK for search by meaning with Claude): `inventory.py` finds and copies decks, `build_db.py` builds the SQLite database, `server.py` is the web app, `lang.py` guesses languages, `families.py` finds identical-looking copies and suggests families, `decisions.py` reads your decisions, `ai.py` loads the AI descriptions and embeddings, `online.py` asks Claude for search by meaning, `settings.py` reads the settings, `version.py` holds the version.
- `captions/`: the optional description tool (`caption.py`, which needs Anthropic's SDK), the slide list it reads (`sample.py`), a check for names taken from file names (`check.py`), and the tools used to compare models.
- `atlas-pptx/`: Rust extractor for text, notes, metadata, charts, SmartArt, media and previews.
- `vendor/slideflow-core/`: the PowerPoint engine, vendored and pinned (see [vendor/VENDORED.md](vendor/VENDORED.md)).
- `docs/DECISIONS.md`: the format of your decisions file.
- `rebuild.sh`, `run.sh`: the two commands you need; `local.env.example`: the settings file to copy.

## Limits

- PowerPoint only for now: no Keynote, Google Slides or PDF.
- Previews are approximate where marked: SmartArt and charts are not drawn (their text is searchable), and embedded fonts in some formats fall back to similar fonts.
- Language guesses cover Swedish, English, Danish, Norwegian, German, French, Spanish, Finnish and Dutch, and are less sure on slides with little text.
- This is an early version (0.x), a first MVP built for one speaker's archive. See [Status and roadmap](#status-and-roadmap) and [CHANGELOG.md](CHANGELOG.md).

## Status and roadmap

**This is a first minimum viable product (MVP).** Slide Atlas was built quickly, to explore the idea on one real archive (mine) and to get an early version out, not to be finished. It works: in the archive it was built on, it reads 336 decks and about 6,400 unique slides. But expect rough edges, and expect changes between 0.x releases. A release may need a rebuild; your decisions are always kept.

The working rule so far: get a version working, use it for real, then fix in batches. Hardening for security and robustness waits until after real use. That is why there is no login and the app answers only on your own Mac.

### How it got here

- **0.1.0** First working slice: recent PowerPoint decks on one Mac, a page per slide and per deck, search that keeps å, ä and ö apart, and every fact labelled with how it is known.
- **0.2.0 and 0.2.1** Every PowerPoint deck already downloaded, whatever its date. Search limited to slide text, titles or speaker notes, after the first real test.
- **0.3.0** Decision cards: the atlas suggests which slides are versions of one slide, and you decide. A language guess for each slide, and links between a slide and its translation.
- **0.4.0** Your names and folders moved into settings, so anyone with a Mac can run it. First public release.
- **0.5.0** Your own decks told apart from everyone else's: search shows yours by default, and cards ask about the unclear ones.
- **0.5.1** Fixes from a review of the decision cards: safer keys and undo, one box per same-name deck, and a decision file that survives damage.
- **0.6.0** AI descriptions of every slide (Claude Sonnet 5.5, chosen after a blind comparison with Claude Haiku 5.5 and two local models), searchable by word, and search by meaning with a local model (bge-m3 in LM Studio).
- **0.7.0** Search by meaning with Claude, so LM Studio is no longer needed. A settings page. "No words" and the AI's reading of the picture instead of "unknown" languages.

Details in [CHANGELOG.md](CHANGELOG.md).

### Next: real use

I am using it for my own work: finding slides, reviewing the decision cards, and starting a client deck from it. What gets in the way is fixed in batches. Questions the use should answer: what "the same slide" really means in practice (the same words in another design, edited wording, or just the layout), how to collect slides while searching, and whether the dates and the found decks match what I remember.

### Candidates for the next releases

Which comes first is decided after real use. Building decks is the main reason Slide Atlas exists, so it weighs most.

- **Build a new deck from chosen slides.** Collect slides while searching, then have AI reflow their content into your own current template, rather than copying old styling. The source of each slide goes into the speaker notes. The content this needs is already stored: text, notes, alt text, images and chart data.
- **Translations and families from meaning.** Use the descriptions and embeddings to suggest translations that share no words, such as "Möjligheter" and "Opportunities", as decision cards.
- **Describe new slides automatically.** Today the description tool is run by hand after a rebuild.
- **Other AI services.** Search by meaning with OpenAI, Google or Mistral as well as Claude: each answers the same two questions, so only the call to the service differs.
- **More formats.** Keynote (through Keynote's own export), decks that exist only as PDF, Google Slides (read-only), and old .ppt files from PowerPoint 97–2003.
- **More places.** Online-only cloud files fetched on request, newest first and within limits, instead of skipped. Later, read-only access to Dropbox, OneDrive, SharePoint and Google Drive, old backup disks and archives.
- **On stage.** Find the slide that answers an audience question in seconds, from a phone on your own private network, with an offline pack of starred slides.
- **Always on, and reachable from AI assistants.** Run as a service on an always-on Mac that restarts by itself, with a backup of your decisions, and an MCP server so assistants such as Claude can search the atlas and fetch slides. The app's JSON API (`/api/search`) is the starting point. This needs the security work first.

### Further out

- **Walk back in time.** Start with today and go backwards, for me to 1993: old backup disks and archives, older formats and old file names.
- **When a slide was actually used.** Today a deck's date comes from its file, labelled inferred. Confirmed use would come from calendars, sent mail, invoices and session transcripts.
- **Slides with what was said.** Match session transcripts to the slides shown, to know what was said with each one.
- **Speaker notes you can trust.** Flag notes copied from another slide or written by AI, and suggest repaired notes for new decks. Originals are never edited.
- **Themes over time.** Follow a recurring idea across the years, even when it was told differently. For me: how big change comes from many small things, from the early internet through mobile and social media to AI.
- **How a slide evolved.** A timeline of each slide with the kind of change: edited, restyled, new data, translated, or a fork.
- **Smaller ideas.** A year filter, a statistics page, thumbnail sizes, arrow keys between slides, copying a slide as an image, previews of charts and SmartArt, an automatic "mixed" language guess, more date formats in file names, automated tests on generated decks, and a tool that carries decisions over if slide fingerprints ever change.

### What stays the same

- Every fact says how it is known: observed, derived, inferred or confirmed.
- Your original files are never opened in an editor or changed, and online-only files are never downloaded without asking.
- You decide. Other people's material is catalogued and flagged, never hidden or blocked.
- It runs on your own Mac. Nothing leaves it unless you choose a feature that says so.

## Why, and thanks

I have been giving talks and running workshops since 1993, and for 33 years I have wanted this: every slide I have ever made, found in seconds, with its versions and the decks it has been part of. Slide Atlas is built for my own archive and shared in case it helps with yours.

I built it together with Claude, Anthropic's AI model, working in Claude Code.

Thank you, Peter Parnes, for giving me the push I needed to finally get it done.

Thank you, Michael Seliger, for [Slideflow](https://github.com/michaelseliger/slideflow). Slide Atlas reads and draws PowerPoint slides with a pinned copy of its `slideflow-core` library, with a few small changes listed in [vendor/VENDORED.md](vendor/VENDORED.md).

And thanks to the open projects it stands on: the Carlito and Caladea fonts that make previews look right, Python, SQLite, and the Rust crates listed in `Cargo.lock`.

Joakim Jardenberg

## Credits and licence

Slide Atlas's own code is released under the MIT License, see [LICENSE](LICENSE). The screenshots `docs/decision-cards.webp` and `docs/search-by-meaning.webp` show slides from the author's own talks and are not covered by the MIT License; the photo of Garry Kasparov in it belongs to its photographer.

Files under `vendor/` keep their upstream licences. PowerPoint parsing and rendering come from [Slideflow](https://github.com/michaelseliger/slideflow)'s `slideflow-core` by Michael Seliger (MIT, `vendor/slideflow-core/LICENSE-slideflow-MIT`), with the local changes listed in [vendor/VENDORED.md](vendor/VENDORED.md). The bundled Carlito and Caladea fonts are under the SIL Open Font License 1.1 (`vendor/slideflow-core/assets/fonts/*/OFL.txt`), and the DejaVu Sans font used only by a unit test is under the DejaVu Fonts License, based on the Bitstream Vera licence (`vendor/slideflow-core/fixtures/fonts/LICENSE.md`).

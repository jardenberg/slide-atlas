# Slide Atlas

A local, searchable archive of every slide you have presented. Slide Atlas finds the PowerPoint decks on your Mac, breaks them into single slides, and shows each slide's versions, the decks it appeared in, and when. Every fact is labelled with how it is known.

It runs only on your Mac. Nothing is uploaded, and your original files are never changed.

## What it does

- **Finds your decks.** Every `.pptx` and `.ppsx` file Spotlight knows of, plus your Desktop, Documents and Downloads folders, including local copies in iCloud Drive, Google Drive, OneDrive and Dropbox. Online-only cloud files are skipped, never downloaded. Each unique file is copied once into a local store, named by its fingerprint.
- **Reads every slide.** Text, speaker notes, alt text, chart data, SmartArt text, footers, media, layout and theme, plus a preview image and a picture fingerprint.
- **Search in a blink.** Word and word-part search that keeps å, ä, ö and other letters apart, limited to slide text, titles or speaker notes if you like, with a language filter.
- **Slide and deck pages.** Where a slide appears, first and last seen, identical-looking copies, the same words in another design, and similar layouts. Press `F` to show a slide full screen.
- **Families, decided by you.** Slide Atlas suggests which versions are one slide (the same words, an edited version, or the same slide in another language). You confirm or reject each suggestion on a decision card at `/review`, with the evidence and the effect of each answer shown.
- **Language.** Each slide's language is guessed from its words and can be corrected.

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

All settings are optional. Put them in `local.env` next to the scripts (copy `local.env.example`); `run.sh` and `rebuild.sh` read it. `local.env` is never committed.

| Setting | Default | What it does |
|---|---|---|
| `SLIDE_ATLAS_DATA` | `~/.local/share/slide-atlas/data` | Data folder: deck store, previews, database and your decisions. A relative path is taken from the app folder. |
| `SLIDE_ATLAS_OWNER` | the words of your Mac account's full name | Name parts, separated by commas or spaces, that mark a deck as yours. One part as a whole word in the deck's author or last-editor field is enough (case ignored); with two or more parts, all of them inside one word also count, like the account name `adalovelace`. A common surname therefore also marks colleagues' decks, so list only distinctive parts. Other decks are labelled "possibly someone else's" (inferred). |
| `SLIDE_ATLAS_TITLE` | `Slide Atlas` | Name in the header. |
| `SLIDE_ATLAS_ROOTS` | everything Spotlight knows, plus Desktop, Documents, Downloads | Look for decks only in these folders, separated by `:`. |
| `SLIDE_ATLAS_EXCLUDE` | none | Folders to skip, separated by `:`. The data folder and the app folder are always skipped. |

Folder paths may start with `~`; a relative path is taken from the app folder.

## Your decisions

Your decisions are kept apart from the database, in `decisions.jsonl` in the data folder. It is append-only: undo adds a line instead of removing one. Decisions are keyed by slide fingerprints, so they survive every rebuild, and `rebuild.sh` keeps a dated copy in `backups/` before each build. The format is in [docs/DECISIONS.md](docs/DECISIONS.md).

## Privacy and safety

- Everything stays on your Mac. The app makes no network requests.
- The web app listens on 127.0.0.1 and only answers requests addressed to this machine. It has no login, so if you start it on a network address (`./run.sh 8765 --host <address>`), anyone who can reach that address can see every slide and record decisions.
- Original files are only read, never opened in an editor or changed.
- Online-only cloud files are detected from the file system and never read, so they are never downloaded.
- The data folder holds copies of your decks. Treat it like the decks themselves.

## Layout

- `atlas/`: Python (standard library only): `inventory.py` finds and copies decks, `build_db.py` builds the SQLite database, `server.py` is the web app, `lang.py` guesses languages, `families.py` finds identical-looking copies and suggests families, `decisions.py` reads your decisions, `settings.py` reads the settings, `version.py` holds the version.
- `atlas-pptx/`: Rust extractor for text, notes, metadata, charts, SmartArt, media and previews.
- `vendor/slideflow-core/`: the PowerPoint engine, vendored and pinned (see [vendor/VENDORED.md](vendor/VENDORED.md)).
- `docs/DECISIONS.md`: the format of your decisions file.
- `rebuild.sh`, `run.sh`: the two commands you need; `local.env.example`: the settings file to copy.

## Limits

- PowerPoint only for now: no Keynote, Google Slides or PDF.
- Previews are approximate where marked: SmartArt and charts are not drawn (their text is searchable), and embedded fonts in some formats fall back to similar fonts.
- Language guesses cover Swedish, English, Danish, Norwegian, German, French, Spanish, Finnish and Dutch, and are less sure on slides with little text.
- This is an early version (0.x), built first for one speaker's archive. See [CHANGELOG.md](CHANGELOG.md).

## Why, and thanks

I have been giving talks and running workshops since 1993, and for 33 years I have wanted this: every slide I have ever made, found in seconds, with its versions and the decks it has been part of. Slide Atlas is built for my own archive and shared in case it helps with yours.

I built it together with Claude, Anthropic's AI model, working in Claude Code.

Thank you, Peter Parnes, for giving me the push I needed to finally get it done.

Thank you, Michael Seliger, for [Slideflow](https://github.com/michaelseliger/slideflow). Slide Atlas reads and draws PowerPoint slides with a pinned copy of its `slideflow-core` library, with a few small changes listed in [vendor/VENDORED.md](vendor/VENDORED.md).

And thanks to the open projects it stands on: the Carlito and Caladea fonts that make previews look right, Python, SQLite, and the Rust crates listed in `Cargo.lock`.

Joakim Jardenberg

## Credits and licence

Slide Atlas's own code is released under the MIT License, see [LICENSE](LICENSE).

Files under `vendor/` keep their upstream licences. PowerPoint parsing and rendering come from [Slideflow](https://github.com/michaelseliger/slideflow)'s `slideflow-core` by Michael Seliger (MIT, `vendor/slideflow-core/LICENSE-slideflow-MIT`), with the local changes listed in [vendor/VENDORED.md](vendor/VENDORED.md). The bundled Carlito and Caladea fonts are under the SIL Open Font License 1.1 (`vendor/slideflow-core/assets/fonts/*/OFL.txt`), and the DejaVu Sans font used only by a unit test is under the DejaVu Fonts License, based on the Bitstream Vera licence (`vendor/slideflow-core/fixtures/fonts/LICENSE.md`).

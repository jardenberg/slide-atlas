#!/bin/zsh
# Rebuild Slide Atlas: inventory -> extract/render -> database.
# Every local deck by default; online-only cloud files are never read.
# --since DATE limits it to decks last saved (or file-dated) from that date.
# --force extracts and renders every deck again, not only new ones.
# Decisions (decisions.jsonl in the data folder) are copied to backups/ first and never changed.
# Settings come from local.env next to this script, if it exists (see local.env.example).
set -e
set -o pipefail
APP="${0:A:h}"
if [[ -f "$APP/local.env" ]]; then set -a; source "$APP/local.env"; set +a; fi
DATA="${SLIDE_ATLAS_DATA:-$HOME/.local/share/slide-atlas/data}"
DATA="${DATA/#\~/$HOME}"; [[ "$DATA" == /* ]] || DATA="$APP/$DATA"  # ~ works; a relative path is from the app folder
DATA="${DATA:a}"; export SLIDE_ATLAS_DATA="$DATA"
EXTRACTOR="$APP/target/release/atlas-pptx"
if [[ "$(uname)" != Darwin ]]; then echo "Slide Atlas runs on macOS only." >&2; exit 1; fi
if ! python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
  echo "Slide Atlas needs Python 3.9 or newer as python3. Apple's command line tools include one: xcode-select --install" >&2; exit 1
fi
if [[ ! -x "$EXTRACTOR" ]]; then
  echo "Build the extractor first: cd \"$APP\" && cargo build --release -p atlas-pptx" >&2; exit 1
fi
mkdir -p "$DATA"
LOCK="$DATA/.rebuild.lock"
if ! mkdir "$LOCK" 2>/dev/null; then
  echo "Another rebuild is already running. If none is, remove $LOCK and try again." >&2; exit 1
fi
trap 'rmdir "$LOCK" 2>/dev/null' EXIT
FORCE=(); INV=()
for a in "$@"; do if [[ "$a" == --force ]]; then FORCE=(--force); else INV+=("$a"); fi; done
# inventory.py prints its run folder as the last line; build from exactly that run.
RUN=$(python3 -I "$APP/atlas/inventory.py" --data "$DATA" "${INV[@]}" | tee /dev/stderr | tail -1)
[[ -d "$RUN" ]] || { echo "The inventory did not finish." >&2; exit 1; }
# Microsoft PowerPoint's bundled fonts (Aptos and others) make previews closer to the original. Optional.
FONTS=(); PPT_FONTS="/Applications/Microsoft PowerPoint.app/Contents/Resources/DFonts"
if [[ -d "$PPT_FONTS" ]]; then FONTS=(--font-dir "$PPT_FONTS"); fi
"$EXTRACTOR" batch "$RUN/manifest.jsonl" --out "$DATA" "${FORCE[@]}" "${FONTS[@]}" > "$RUN/extract-summary.json" 2> "$RUN/extract.log"
cat "$RUN/extract-summary.json"
# Your decisions are never rebuilt; keep a dated copy before each database build.
if [[ -s "$DATA/decisions.jsonl" ]]; then
  mkdir -p "$DATA/backups"; B="$DATA/backups/decisions.$(date +%Y%m%d-%H%M%S)"; F="$B.jsonl"; n=2
  while [[ -e "$F" ]]; do F="$B-$n.jsonl"; n=$((n+1)); done
  cp -p "$DATA/decisions.jsonl" "$F"
fi
cd "$APP/atlas" && python3 -I -c "import sys,runpy; sys.path.insert(0,'.'); sys.argv=['build_db.py','--data',sys.argv[1],'--run',sys.argv[2]]; runpy.run_path('build_db.py', run_name='__main__')" "$DATA" "$RUN"
# AI descriptions and search by meaning: load captions/captions.jsonl (if any) into db/ai.sqlite and embed
# new or changed ones with LM Studio. Never stops the rebuild: without LM Studio, word search still works.
if [[ -s "$DATA/captions/captions.jsonl" ]]; then
  python3 -I "$APP/atlas/ai.py" --data "$DATA" || echo "AI descriptions were not updated; the archive itself is rebuilt." >&2
fi

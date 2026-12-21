#!/bin/zsh
# Start the Slide Atlas web app on http://127.0.0.1:8765 (this Mac only).
# ./run.sh [PORT] [more server options, see python3 atlas/server.py --help]
# Settings come from local.env next to this script, if it exists (see local.env.example).
APP="${0:A:h}"
if [[ -f "$APP/local.env" ]]; then set -a; source "$APP/local.env"; set +a; fi
# Python: .venv in the app folder when it is there (it has Anthropic's SDK, for search
# by meaning with Claude), else python3. Without the SDK everything else works.
PY=python3
if [[ -x "$APP/.venv/bin/python" ]]; then PY="$APP/.venv/bin/python"; fi
cd "$APP" && exec "$PY" -I atlas/server.py --port "${1:-8765}" "${@:2}"

#!/usr/bin/env bash
# The demo site (docs/demo.md): the made-up instance of the README's
# pictures, recorded and written out as a static site.
#
#   bash tests/demo_build.sh [folder]      default tmp/demo
#
# Then tests/demo_check.js opens what was written, from a plain file server,
# and uses it as a visitor would. Not in tests/all.sh: it stands up the
# README's instance, and is run when the demo is to be published.
cd "$(dirname "$0")/.." || exit 1
OUT=${1:-$PWD/tmp/demo}
SHOTS_JS=tests/demo_build.js SHOTS_OUT="$OUT" bash tests/readme_shots.sh || exit 1
PW=$(ls -d "$HOME"/.npm/_npx/*/node_modules/playwright 2>/dev/null | head -1)
PORT=27961
# Under a sub-path, as a project's pages are: a link that assumed the site's
# top would be found out here.
python3 tests/demo_serve.py "$(dirname "$OUT")" "$PORT" &
SRV=$!
sleep 1
PW_PATH="$PW" BASE="http://127.0.0.1:$PORT/$(basename "$OUT")" SHOTS="${SHOTS:-}" node tests/demo_check.js
RC=$?
kill "$SRV" 2>/dev/null
[ $RC = 0 ] && echo "demo site: passed, in $OUT" || echo "demo site: FAILED"
exit $RC

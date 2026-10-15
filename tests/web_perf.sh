#!/usr/bin/env bash
# How fast the web view loads on a phone, on a real-sized transcript.
#
#   bash tests/web_perf.sh [lan|high|airplane] [old [rev]]
#
# A throwaway roost (scratch HOME) is given a copy of a large real Claude
# transcript and a session whose definition points at it; the real ttyd
# serves the terminal frame, running a harmless stand-in (never claude) in
# a scratch dtach session. A simulated phone opens the web view over the
# given network and reports when the first item appeared, when the screen
# was filled at the bottom, when it settled, when the terminal started
# loading, and how many KB each part pulled. `old [rev]` measures an
# earlier server.py the same way, for the before-and-after.
cd "$(dirname "$0")/.." || exit 1
REPO=$PWD
NETP=${1:-high}; shift || true
# `switch`: also open the terminal tab once it has connected behind the web
# view, and require it to be ready at its real size, at once.
if [ "${1:-}" = switch ]; then TERM_SWITCH=${TERM_SWITCH:-5000}; shift; fi
PW=$(ls -d "$HOME"/.npm/_npx/*/node_modules/playwright 2>/dev/null | head -1)
[ -z "$PW" ] && { echo "no local playwright"; exit 2; }
T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}
S=$T/perf
SOCK=$T/perf.sock
PORT=27957
NAME=perfprobe
# Default: a 10-60 MB transcript, the size a working session reaches; set
# PERF_TRANSCRIPT for another (the largest here is 263 MB).
SRC=${PERF_TRANSCRIPT:-$(find "$HOME"/.claude/projects -maxdepth 2 -name '*.jsonl' ! -name 'agent-*' -size +10M -size -60M -printf '%s %p\n' | sort -nr | head -1 | cut -d' ' -f2)}
mkdir -p "$T"; chmod 700 "$T"
rm -rf "$S"; mkdir -p "$S/app" "$S/h/.dtach" "$S/h/src"; chmod 700 "$S" "$S/h/.dtach"
rm -f "$SOCK"
cp -r src/server.py src/ccmsg src/roost-guard src/roost-watch scripts/attach.sh vendor "$S/app/"
[ "${1:-}" = old ] && { { git show "${2:-HEAD}":src/server.py 2>/dev/null || git show "${2:-HEAD}":server.py; } > "$S/app/server.py" || exit 2; }
# The transcript, where claude_files looks, with a cwd the session cd's to.
CWD=$(python3 -c "
import json,sys
for l in open(sys.argv[1]):
    try: o=json.loads(l)
    except ValueError: continue
    if o.get('cwd'): print(o['cwd']); break" "$SRC")
D="$S/h/.claude/projects/perf"
mkdir -p "$D" "$S/h/.claude/sessions"; cp "$SRC" "$D/"
# The session record claude_files lists transcripts from.
SID=$(basename "$SRC" .jsonl)
printf '{"sessionId": "%s", "cwd": "%s"}\n' "$SID" "$CWD" > "$S/h/.claude/sessions/1.json"
printf 'cd %s && claude --continue\n' "$CWD" > "$S/h/.dtach/$NAME.cmd"   # read, never run
cat > "$S/app/config.json" <<JSON
{ "allow_logins": ["t@x"], "folders": [], "src_dir": "$S/h/src",
  "socket": "$SOCK", "ttyd_socket": "$HOME/.dtach/ttyd.sock" }
JSON
chmod 600 "$S/app/config.json"
# What the real ttyd runs for this name: a stand-in that prints, never claude.
printf 'for i in $(seq 1 2000); do echo "perf line $i"; done; exec sleep 600\n' > "$HOME/.dtach/$NAME.cmd"

( cd "$S/app" && HOME="$S/h" nohup python3 server.py > "$S/srv.log" 2>&1 & )
for _ in $(seq 50); do [ -S "$SOCK" ] && break; sleep 0.2; done
NET=$NETP python3 tests/fwd.py "$SOCK" "$PORT" > "$S/fwd.log" 2>&1 &
FWD=$!
sleep 1
echo "transcript: $(basename "$SRC") $(( $(stat -c %s "$SRC") / 1048576 )) MB, net=$NETP${1:+, server.py from ${2:-HEAD}}"
PW_PATH="$PW" BASE="http://127.0.0.1:$PORT" SESSION="$NAME" NET=$NETP MIN_ITEMS=${MIN_ITEMS:-31} \
  TERM_SWITCH=${TERM_SWITCH:-} TERM_READY_MS=${TERM_READY_MS:-300} node tests/web_perf.js
RC=$?
kill "$FWD" 2>/dev/null
for pid in $(pgrep -x -f "python3 server.py"); do
  [ "$(readlink "/proc/$pid/cwd")" = "$S/app" ] && kill "$pid"
done
for pid in $(pgrep -f "dtach.*$NAME"); do kill "$pid"; done
sleep 0.5
rm -f "$HOME/.dtach/$NAME.cmd" "$SOCK"
[ -S "$HOME/.dtach/$NAME" ] || rm -f "$HOME/.dtach/$NAME"
exit $RC

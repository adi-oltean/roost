#!/usr/bin/env bash
# An open web view keeps up with its transcript: a reply written while the
# page is open must appear without a reload, for a Claude session and for a
# codex one. Written the way the real ones grow -- a tool call, its result, a
# reminder, then the reply with system entries in the same second.
#
# Run: bash tests/hist_live.sh   (`old [rev]`: an earlier server.py)
cd "$(dirname "$0")/.." || exit 1
REPO=$PWD
PW=$(ls -d "$HOME"/.npm/_npx/*/node_modules/playwright 2>/dev/null | head -1)
[ -z "$PW" ] && { echo "no local playwright"; exit 2; }
T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}
S=$T/histlive
SOCK=$T/hl.sock
PORT=27966
mkdir -p "$T"; chmod 700 "$T"
rm -rf "$S"; mkdir -p "$S/app" "$S/h/.dtach" "$S/h/.roost" "$S/h/src/cc" "$S/h/src/cx" "$S/h/src/cy"; chmod 700 "$S" "$S/h/.dtach"
cp -r src/server.py src/ccmsg src/roost-guard src/roost-watch scripts/attach.sh vendor "$S/app/"
if [ "${1:-}" = old ]; then
  { git show "${2:-HEAD}":src/server.py 2>/dev/null || git show "${2:-HEAD}":server.py; } > "$S/app/server.py" || exit 2
fi
cat > "$S/app/config.json" <<JSON
{ "allow_logins": ["t@x"], "folders": [], "src_dir": "$S/h/src", "display_suffix": "2",
  "term_replay_bytes": 131072, "socket": "$SOCK", "ttyd_socket": "$S/h/.dtach/t.sock" }
JSON
chmod 600 "$S/app/config.json"
SID=11111111-2222-3333-4444-555555555555
printf 'export ROOST_NAME=cc2; cd %s && claude --continue\n' "$S/h/src/cc" > "$S/h/.dtach/cc2.cmd"
printf 'export ROOST_NAME=cx; cd %s && codex\n' "$S/h/src/cx" > "$S/h/.dtach/cx.cmd"
# cy: a codex with no transcript yet -- one is written while its page is open.
printf 'export ROOST_NAME=cy; cd %s && codex\n' "$S/h/src/cy" > "$S/h/.dtach/cy.cmd"
printf '{"at": 1, "event": "Stop", "session": "%s", "cwd": "%s", "name": "cc2"}\n' "$SID" "$S/h/src/cc" > "$S/h/.roost/events.jsonl"
mkdir -p "$S/h/.claude/projects/cc" "$S/h/.codex/sessions/2026/10/09"
CLAUDE_T="$S/h/.claude/projects/cc/$SID.jsonl"
CODEX_T="$S/h/.codex/sessions/2026/10/09/rollout-2026-10-09T10-00-00-0000-histlive.jsonl"
python3 - "$CLAUDE_T" "$CODEX_T" "$S/h/src/cc" "$S/h/src/cx" <<'PY'
import json, sys
cl, cx, ccwd, xcwd = sys.argv[1:5]
open(cl, "w").write("".join(json.dumps(r) + "\n" for r in [
    {"type": "user", "timestamp": "2026-10-09T10:00:00Z", "cwd": ccwd, "uuid": "u1",
     "message": {"role": "user", "content": "start here"}},
    {"type": "assistant", "timestamp": "2026-10-09T10:00:05Z", "cwd": ccwd, "uuid": "a1",
     "message": {"role": "assistant", "content": [{"type": "text", "text": "first answer"}]}}]))
open(cx, "w").write("".join(json.dumps(r) + "\n" for r in [
    {"type": "session_meta", "timestamp": "2026-10-09T10:00:00Z", "payload": {"cwd": xcwd}},
    {"type": "response_item", "timestamp": "2026-10-09T10:00:01Z", "payload": {"type": "message", "role": "user",
     "content": [{"type": "input_text", "text": "start here"}]}},
    {"type": "response_item", "timestamp": "2026-10-09T10:00:05Z", "payload": {"type": "message", "role": "assistant",
     "content": [{"type": "output_text", "text": "first answer"}]}}]))
PY
( cd "$S/app" && HOME="$S/h" nohup python3 server.py > "$S/srv.log" 2>&1 & )
for _ in $(seq 30); do [ -S "$SOCK" ] && break; sleep 0.2; done
python3 tests/fwd.py "$SOCK" "$PORT" > "$S/fwd.log" 2>&1 &
FWD=$!
sleep 1
PW_PATH="$PW" BASE="http://127.0.0.1:$PORT" CLAUDE_T="$CLAUDE_T" CODEX_T="$CODEX_T" CCWD="$S/h/src/cc" \
  LATE_T="$S/h/.codex/sessions/2026/10/09/rollout-2026-10-09T11-00-00-0000-late.jsonl" YCWD="$S/h/src/cy" \
  node tests/hist_live.js
RC=$?
kill "$FWD" 2>/dev/null
for pid in $(pgrep -x -f "python3 server.py"); do
  [ "$(readlink "/proc/$pid/cwd")" = "$S/app" ] && kill "$pid"
done
rm -f "$SOCK"
[ $RC = 0 ] && echo "live history: passed" || { echo "live history: FAILED"; tail -n 5 "$S/srv.log"; }
exit $RC

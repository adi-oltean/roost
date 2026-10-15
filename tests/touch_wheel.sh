#!/usr/bin/env bash
# Thumb-down on a phone must scroll a program that owns the screen.
#
# A throwaway roost relays to the real ttyd; a throwaway dtach session runs
# tests/touch_probe.py, which takes the alternate screen and mouse reporting
# as Claude Code's fullscreen renderer does and logs what it is sent. A
# Pixel 7 swipes down, then up; the log must show wheel-up reports for the
# first and wheel-down for the second, and nothing crossed.
#
# `bash tests/touch_wheel.sh old` (or OLD=<file>) runs the server.py from
# before the fix. That must FAIL -- the swipe becomes the pull-for-history
# stretch and the program hears nothing.
#
# Run: bash tests/touch_wheel.sh
#
# `bash tests/touch_wheel.sh normal [old [rev]]`: the probe runs as a plain
# program with scrollback; a thumb-down at the top of it must stay on the
# terminal tab rather than switch to the web view.
cd "$(dirname "$0")/.." || exit 1
REPO=$PWD
#
# `bash tests/touch_wheel.sh late [old [rev]]`: the program sets mouse
# reporting but not the alternate screen -- a phone attaching to a Claude
# Code session already running. Thumb-down must still reach it as wheels.
MODE=""
#
# `bash tests/touch_wheel.sh switch [old [rev]]`: open on the web view, let
# the terminal load behind it, open the terminal tab, type -- the keys must
# reach the program and the screen must show its text.
#
# `bash tests/touch_wheel.sh ime [old [rev]]`: the same, typing with a phone
# keyboard's composition ("n", "no", "non", committed) -- the program must
# get "non" once.
#
# `bash tests/touch_wheel.sh scroll [old [rev]]`: a plain program with
# history, codex's case -- a desktop wheel and a phone thumb must both move
# the terminal back through it. Nothing else checked that it scrolls at all.
IME=""
if [ "${1:-}" = ime ]; then IME=1; set -- switch "${@:2}"; fi
#
# `bash tests/touch_wheel.sh codex [old [rev]]`: codex 0.160 -- alternate
# screen and mouse taken at startup, then enough redraws that the replay no
# longer holds them. A second viewer, desktop then phone, must still send
# the program wheel reports: that is how codex scrolls back.
if [ "${1:-}" = normal ] || [ "${1:-}" = late ] || [ "${1:-}" = switch ] \
   || [ "${1:-}" = scroll ] || [ "${1:-}" = codex ] || [ "${1:-}" = realcodex ] \
   || [ "${1:-}" = codexkeys ] || [ "${1:-}" = codexinline ]; then MODE=$1; shift; fi
#
# `bash tests/touch_wheel.sh codexinline [old [rev]]`: the same codex in the
# normal buffer, with older output above it as xterm scrollback -- alpha. The
# wheel must still become Page Up, not scroll those stale lines.
#
# `bash tests/touch_wheel.sh codexkeys [old [rev]]`: a codex running since
# before anyone watched, mouse off -- the live sessions' case. A desktop wheel
# and a phone thumb must send Page Up and nothing else: no wheel reports, no
# arrows, no lone ESC (which interrupted a turn and typed into the composer).
PW=$(ls -d "$HOME"/.npm/_npx/*/node_modules/playwright 2>/dev/null | head -1)
[ -z "$PW" ] && { echo "no local playwright"; exit 2; }
T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}
S=$T/touch
SOCK=$T/tw.sock
# Below the ephemeral range (here 44620-48715): at 47956 an outgoing
# connection from an earlier harness could hold the port, and all five runs
# failed to bind.
PORT=27956
NAME=touchprobe
LOG=$S/probe.log
mkdir -p "$T"; chmod 700 "$T"
rm -rf "$S"; mkdir -p "$S/app" "$S/h"; chmod 700 "$S"
cp -r src/server.py src/ccmsg src/roost-guard src/roost-watch scripts/attach.sh vendor "$S/app/"
[ -n "${OLD:-}" ] && cp "$OLD" "$S/app/server.py"
# `old [rev]`: the server.py from an earlier commit, as the control. The
# default is the one before any touch-to-wheel code.
if [ "${1:-}" = old ]; then
  { git show "${2:-929a77a}":src/server.py 2>/dev/null || git show "${2:-929a77a}":server.py; } > "$S/app/server.py" || exit 2
fi
cat > "$S/app/config.json" <<JSON
{ "allow_logins": ["t@x"], "folders": [], "src_dir": "$S/h",
  "socket": "$SOCK", "ttyd_socket": "$HOME/.dtach/ttyd.sock",
  "term_replay_bytes": 131072, "display_suffix": "2" }
JSON
chmod 600 "$S/app/config.json"
: > "$LOG"
PMODE=$MODE; [ "$MODE" = switch ] && PMODE=late    # a Claude Code a viewer attached to
[ "$MODE" = codexkeys ] && PMODE=codex-keys        # "codex" in the definition, as the live ones
[ "$MODE" = codexinline ] && PMODE=codex-inline
printf 'python3 %s/tests/touch_probe.py %s %s\n' "$REPO" "$LOG" "$PMODE" > "$HOME/.dtach/$NAME.cmd"
# realcodex: the program is codex itself, in a folder it already trusts.
if [ "$MODE" = realcodex ]; then
  mkdir -p "$REPO/tmp/ccprobe"
  printf 'cd %s/tmp/ccprobe && echo started >> %s && exec codex -c tui.whimsy=false\n' "$REPO" "$LOG" > "$HOME/.dtach/$NAME.cmd"
fi
# codexkeys: the session is up before anyone opens it, so its startup -- its
# modes -- goes to nobody, as with a codex started days ago. Its definition
# goes in the server's scratch HOME too: the page learns the session is
# codex from it, as the live server does from the one HOME it has.
if [ "$MODE" = codexkeys ] || [ "$MODE" = codexinline ]; then
  mkdir -p "$S/h/.dtach" && cp "$HOME/.dtach/$NAME.cmd" "$S/h/.dtach/"
  dtach -n "$HOME/.dtach/$NAME" -r winch bash -lc "$(cat "$HOME/.dtach/$NAME.cmd")"
  for _ in $(seq 40); do grep -q started "$LOG" && break; sleep 0.25; done
fi

( cd "$S/app" && HOME="$S/h" nohup python3 server.py > "$S/srv.log" 2>&1 & )
for _ in $(seq 30); do [ -S "$SOCK" ] && break; sleep 0.2; done
python3 tests/fwd.py "$SOCK" "$PORT" > "$S/fwd.log" 2>&1 &
FWD=$!
sleep 1

PW_PATH="$PW" BASE="http://127.0.0.1:$PORT" PROBE="$NAME" PROBE_LOG="$LOG" MODE="$MODE" IME="$IME" node tests/touch_wheel.js
RC=$?

kill "$FWD" 2>/dev/null
for pid in $(pgrep -x -f "python3 server.py"); do
  [ "$(readlink "/proc/$pid/cwd")" = "$S/app" ] && kill "$pid"
done
for pid in $(pgrep -f "touch_probe.py $LOG"); do kill "$pid"; done
for pid in $(pgrep -f "dtach.*$NAME"); do kill "$pid"; done
sleep 0.5
rm -f "$HOME/.dtach/$NAME.cmd" "$SOCK"
[ -S "$HOME/.dtach/$NAME" ] || rm -f "$HOME/.dtach/$NAME"
[ "$RC" = 0 ] && echo "touch reaches the program: passed" || echo "touch reaches the program: FAILED"
exit $RC

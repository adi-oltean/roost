#!/usr/bin/env bash
# Each agent program, the real one, in the web terminal: what is typed in the
# terminal tab reaches it, and what it draws is shown, at the size the page
# gives it -- on a desktop and on a phone.
#
#   bash tests/harness_term.sh                    every harness whose program is installed
#   bash tests/harness_term.sh grok gemini        those
#
# Nothing is asked of a model: the text typed is left in the program's input
# box, never sent, and the session is thrown away. The programs run in
# tmp/ccprobe, a scratch folder; where one asks whether to trust it, the
# answer is yes for that folder only.
#
# Not in tests/all.sh: it needs the programs installed and takes what state
# each is in (signed in or not) as it finds it. Run it after changing the
# terminal page or the relay, and when a harness is added.
cd "$(dirname "$0")/.." || exit 1
REPO=$PWD
PW=$(ls -d "$HOME"/.npm/_npx/*/node_modules/playwright 2>/dev/null | head -1)
[ -z "$PW" ] && { echo "no local playwright"; exit 2; }
T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}
S=$T/hterm; SOCK=$T/ht.sock; PORT=27958
mkdir -p "$T" "$REPO/tmp/ccprobe" "$REPO/tmp/shots"; chmod 700 "$T"
rm -rf "$S"; mkdir -p "$S/app" "$S/h/.dtach"; chmod 700 "$S"
cp -r src/server.py src/ccmsg src/roost-guard src/roost-watch scripts/attach.sh vendor "$S/app/"
cat > "$S/app/config.json" <<JSON
{ "allow_logins": ["t@x"], "folders": [], "src_dir": "$S/h", "socket": "$SOCK",
  "ttyd_socket": "$HOME/.dtach/ttyd.sock", "term_replay_bytes": 131072 }
JSON
chmod 600 "$S/app/config.json"
ALL="claude codex grok gemini pi copilot opencode opencode2"
WANT="${*:-$ALL}"
HAVE=""
for p in $WANT; do
  if bash -lc "command -v $p" > /dev/null 2>&1; then HAVE="$HAVE $p"; else echo "  skip  $p: not installed"; fi
done
( cd "$S/app" && HOME="$S/h" nohup python3 server.py > "$S/srv.log" 2>&1 & )
for _ in $(seq 30); do [ -S "$SOCK" ] && break; sleep 0.2; done
python3 tests/fwd.py "$SOCK" "$PORT" > "$S/fwd.log" 2>&1 &
FWD=$!
sleep 1
RC=0
for p in $HAVE; do
  NAME=htprobe-$p
  # The definition, where the live ttyd reads it and where the throwaway
  # server does: the page learns which harness it is from it.
  printf 'export ROOST_NAME=%s; cd %s/tmp/ccprobe && exec %s\n' "$NAME" "$REPO" "$p" > "$HOME/.dtach/$NAME.cmd"
  cp "$HOME/.dtach/$NAME.cmd" "$S/h/.dtach/"
  # Started here, as the Start button starts one -- from this environment --
  # and not by the first page to open it, which gives it ttyd's: Grok found
  # no key there and went to sign in with a browser.
  dtach -n "$HOME/.dtach/$NAME" -r winch bash -lc "$(cat "$HOME/.dtach/$NAME.cmd")"
  for _ in $(seq 40); do [ -S "$HOME/.dtach/$NAME" ] && break; sleep 0.1; done
  PW_PATH="$PW" BASE="http://127.0.0.1:$PORT" NAME="$NAME" PROG="$p" SHOTS="$REPO/tmp/shots" REPO="$REPO" node tests/harness_term.js || RC=1
  for pid in $(pgrep -f "dtach.*/$NAME( |\$)"); do kill "$pid" 2>/dev/null; done
  sleep 0.5
  # What the program left running under the session's name, and nothing else.
  for d in /proc/[0-9]*; do
    grep -qz "^ROOST_NAME=$NAME\$" "$d/environ" 2>/dev/null && kill "${d#/proc/}" 2>/dev/null
  done
  rm -f "$HOME/.dtach/$NAME.cmd"
  [ -S "$HOME/.dtach/$NAME" ] || rm -f "$HOME/.dtach/$NAME"
done
kill "$FWD" 2>/dev/null
for pid in $(pgrep -x -f "python3 server.py"); do
  [ "$(readlink "/proc/$pid/cwd")" = "$S/app" ] && kill "$pid"
done
rm -f "$SOCK"
[ "$RC" = 0 ] && echo "harnesses in the web terminal: passed" || echo "harnesses in the web terminal: FAILED"
exit $RC

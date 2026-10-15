#!/usr/bin/env bash
# After a reboot, scripts/restart.sh must bring back what was running and
# nothing else -- codex terminals included -- and point at dtach, not tmux.
#
# After the 2026-10-09 reboot it pressed every Claude card (ten had been
# stopped, three on request), started no codex terminal, and told you to
# `tmux attach` to sessions under dtach.
#
# A scratch copy of the tree (src/, scripts/, vendor/) with its own config,
# HOME, sockets and tmux, stub agents, and ROOST_NO_SERVE so the live tailnet
# mapping is never touched. The record says card alpha and codex terminal
# cxa were running; card beta and terminal cxb were stopped.
#
# Run: bash tests/restart_test.sh
cd "$(dirname "$0")/.." || exit 1
REPO=$PWD
T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}
S=$T/rst
SOCK=$T/rst.sock
mkdir -p "$T"; chmod 700 "$T"
rm -rf "$S"; rm -f "$SOCK"
mkdir -p "$S/app/src" "$S/app/scripts" "$S/h/.dtach" "$S/h/.roost" "$S/h/src/alpha" "$S/h/src/beta" \
         "$S/h/src/cx" "$S/bin" "$S/tmux"
chmod 700 "$S" "$S/h/.dtach" "$S/h/.roost" "$S/tmux"
cp src/server.py src/ccmsg src/roost-guard src/roost-watch "$S/app/src/"
cp scripts/*.sh "$S/app/scripts/"
cp -r vendor config.example.json "$S/app/"
# OLD=<rev>: that revision's restart.sh and server.py, as the control.
if [ -n "${OLD:-}" ]; then
  git show "$OLD:scripts/restart.sh" > "$S/app/scripts/restart.sh" || exit 2
  git show "$OLD:src/server.py" > "$S/app/src/server.py" || exit 2
  # An old script knows no ROOST_NO_SERVE: it would point the LIVE mapping at
  # this scratch socket (it tried once, and only lacking root stopped it).
  sed -i -E 's/^(\[ -n "\$\{ROOST_NO_SERVE:-\}" \] \|\| )?serve_one https .*/: # serve step removed for the test/' \
    "$S/app/scripts/restart.sh"
  grep -q '^serve_one https' "$S/app/scripts/restart.sh" && { echo "could not remove the serve step"; exit 2; }
fi
cat > "$S/app/config.json" <<JSON
{ "allow_logins": ["t@x"], "folders": ["alpha", "beta"], "src_dir": "$S/h/src",
  "socket": "$SOCK", "ttyd_socket": "$S/h/.dtach/t.sock", "display_suffix": "2" }
JSON
chmod 600 "$S/app/config.json"
for a in claude codex; do
  printf '#!/bin/sh\necho "stub %s ready"\nexec sleep 3600\n' "$a" > "$S/bin/$a"
  chmod +x "$S/bin/$a"
done
ln -sf "$HOME/.local/bin/dtach" "$S/bin/dtach"
[ -x "$HOME/.local/bin/ttyd" ] && ln -sf "$HOME/.local/bin/ttyd" "$S/bin/ttyd"
for t in cxa cxb; do
  printf 'export ROOST_NAME=%s; cd %s && codex\n' "$t" "$S/h/src/cx" > "$S/h/.dtach/$t.cmd"
done
printf '{"t": 1, "cards": ["alpha"], "terms": ["cxa"]}\n' > "$S/h/.roost/running.json"

OUT=$(cd "$S/app" && HOME="$S/h" PATH="$S/bin:/usr/bin:/bin" TMUX_TMPDIR="$S/tmux" \
      ROOST_NO_SERVE=1 timeout 300 bash scripts/restart.sh 2>&1)

fail=0
check() { if [ "$2" = "$3" ]; then echo "  ok    $1"; else echo "  FAIL  $1 (got '$2', want '$3')"; fail=1; fi; }
up() { [ -S "$S/h/.dtach/$1" ] && echo up || echo down; }
check "the card that was running is back"          "$(up alpha2)" up
check "the codex terminal that was running is back" "$(up cxa)"    up
check "the card that was stopped stays stopped"     "$(up beta2)"  down
check "the terminal that was stopped stays stopped" "$(up cxb)"    down
check "it says where the list came from"  "$(grep -c 'reviving what was running' <<<"$OUT")" 1
check "no tmux in its hints"              "$(grep -c 'tmux attach' <<<"$OUT")" 0
check "the record was set aside first"    "$([ -f "$S/h/.roost/running.json.before" ] && echo yes)" yes
[ $fail = 0 ] || { echo "--- restart.sh said:"; echo "$OUT" | tail -n 30; }

# Down: the scratch tmux (run.sh and its server), ttyd, the dtach sessions.
TMUX_TMPDIR="$S/tmux" tmux kill-server 2>/dev/null
for pid in $(pgrep -f "$S/h/.dtach"); do kill "$pid" 2>/dev/null; done
for pid in $(pgrep -x -f "python3 src/server.py"); do
  [ "$(readlink "/proc/$pid/cwd")" = "$S/app" ] && kill "$pid"
done
sleep 0.5
rm -f "$SOCK"
[ $fail = 0 ] && echo "restart checks passed" || { echo "restart checks FAILED"; exit 1; }

#!/usr/bin/env bash
# The one command for browser checks: disposable roost + a loopback forwarder
# that adds the headers serve would, driven by headless chromium.
# Always run as `bash tests/browser.sh`.
cd "$(dirname "$0")/.." || exit 1
# Simulators as arguments: [desktop|phone] [lan|low|high|airplane] [drop-seconds]
[ -n "${1:-}" ] && export DEVICE="$1"
[ -n "${2:-}" ] && export NET="$2"
[ -n "${3:-}" ] && export NET_DROP="$3"
T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}   # short: unix socket paths are capped
mkdir -p "$T"; chmod 700 "$T"
S=$T/inst
SOCK=$T/rt.sock
PORT=${ROOST_TEST_PORT:-27955}   # its own when several run at once (tests/all.sh)
PW=$(ls -d "$HOME"/.npm/_npx/*/node_modules/playwright 2>/dev/null | head -1)
if [ -z "$PW" ]; then echo "no local playwright — skipping browser checks"; exit 0; fi

rm -rf "$S"
mkdir -p "$S/app" "$S/h/src/demo" "$S/h/.dtach"
chmod 700 "$S" "$S/h/.dtach"
cp -r src/server.py src/ccmsg src/roost-guard src/roost-watch scripts/attach.sh vendor config.example.json "$S/app/"
# OLD=<rev>: that commit's server.py, as the control a new check must fail on.
[ -n "${OLD:-}" ] && { git show "$OLD":src/server.py > "$S/app/server.py" || exit 2; }
cat > "$S/app/config.json" <<JSON
{ "allow_logins": ["t@x"], "folders": [], "src_dir": "$S/h/src",
  "socket": "$SOCK", "ttyd_socket": "$S/h/.dtach/t.sock",
  "repo_sources": [{"org": "acme"}, {"user": "me"}] }
JSON
printf '[user]\n\tname = t\n\temail = t@x\n' > "$S/h/.gitconfig"
bash tests/fakegh.sh "$S"
printf '{\n  "a": [1, 2, {"b": "x"}],\n  "c": true\n}\n' > "$S/h/src/demo/d.json"
printf '# Mission\n\nThe orbit decays because of drag.\n\nWe pick 500 km for margin.\n' > "$S/h/src/demo/n.md"
printf -- '-- a Lean file\n/- block comment -/\ntheorem foo (n : Nat) : n + 0 = n := by\n  simp\n' > "$S/h/src/demo/p.lean"

mkdir -p "$S/bin" "$S/tmux"
chmod 700 "$S/tmux"
ln -sf "$HOME/.local/bin/dtach" "$S/bin/dtach"
# Stub agents: a disposable instance never runs the real ones.
for a in claude codex; do
  printf '#!/bin/sh\n[ "$1" = --version ] && { echo "9.9.9 (stub %s)"; exit 0; }\necho "stub %s ready"\nexec sleep 3600\n' "$a" "$a" > "$S/bin/$a"
  chmod +x "$S/bin/$a"
done
# repositories to find: one at the top, one nested
mkdir -p "$S/h/src/alpha" "$S/h/src/work/beta" "$S/h/src/plain"
git -C "$S/h/src/alpha" init -q
git -C "$S/h/src/work/beta" init -q
# me/dots (public) already cloned, under another folder name
mkdir -p "$S/h/src/work/mydots"
git -C "$S/h/src/work/mydots" init -q
git -C "$S/h/src/work/mydots" remote add origin https://github.com/me/dots.git
( cd "$S/app" && PATH="$S/bin:/usr/bin:/bin" TMUX_TMPDIR="$S/tmux" HOME="$S/h" nohup python3 server.py > "$S/srv.log" 2>&1 & )
sleep 2
python3 tests/fwd.py "$SOCK" "$PORT" > "$S/fwd.log" 2>&1 &
FWD=$!
sleep 1

# BROWSER_JS: another script to drive the same disposable instance with
# (tests/swipe.js), so each need not build one of its own.
PW_PATH="$PW" BASE="http://127.0.0.1:$PORT" DEMO="$S/h/src/demo" node "${BROWSER_JS:-tests/browser.js}"
RC=$?

kill "$FWD" 2>/dev/null
TMUX_TMPDIR="$S/tmux" tmux kill-server 2>/dev/null
for pid in $(pgrep -x -f "python3 server.py"); do
  [ "$(readlink "/proc/$pid/cwd")" = "$S/app" ] && kill "$pid"
done
sleep 1
rm -f "$SOCK"
[ "$RC" = 0 ] && echo "browser checks passed" || { echo "browser checks FAILED"; tail -5 "$S/srv.log"; }
exit $RC

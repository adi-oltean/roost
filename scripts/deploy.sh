#!/usr/bin/env bash
# Restart the live roost onto the current code and check it answers over the
# tailnet. run.sh brings the server back, so stopping it is enough.
# Always run as `bash scripts/deploy.sh`.
cd "$(dirname "$0")/.." || exit 1
REPO=$PWD

OLD=""
for pid in $(pgrep -x -f "python3 (src/)?server\.py"); do
  [ "$(readlink "/proc/$pid/cwd")" = "$REPO" ] && OLD=$pid
done
[ -z "$OLD" ] && echo "no live server running from $REPO" || { echo "stopping $OLD"; kill "$OLD"; }

NEW=""
for _ in $(seq 1 25); do
  sleep 1
  for pid in $(pgrep -x -f "python3 (src/)?server\.py"); do
    [ "$(readlink "/proc/$pid/cwd")" = "$REPO" ] && [ "$pid" != "$OLD" ] && NEW=$pid
  done
  [ -n "$NEW" ] && break
done
[ -z "$NEW" ] && { echo "FAIL: it did not come back"; tmux capture-pane -p -t roost-web | tail -5; exit 1; }
echo "running as $NEW"

HOST=$(tailscale status --json | python3 -c "import json,sys;print(json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))")
U="https://$HOST:8444"
# A few tries: the first request after a restart can beat the serve proxy to
# the new socket and come back 000, which is not the server failing. And a
# long wait on each: the first page builds every card's status cold -- 8s on
# a quiet copy, past 15s on the live machine with every session busy -- and
# a 15s limit called that a failed deploy twice.
for _ in 1 2 3 4 5; do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 45 "$U/")
  [ "$code" = 200 ] && break
  sleep 2
done
echo "dashboard: $code"
cards=$(curl -s --max-time 15 "$U/api/status" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len(d), "cards,", sum(1 for s in d if s["rc"]), "with remote control")')
echo "status: $cards"
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "$U/file?tree=1")
echo "files view: $code"
[ "$code" = 200 ] || exit 1
# The live sessions, checked against what docs/requirements.md asks: the
# harnesses run throwaway copies, and some regressions only the real
# machine had.
python3 tests/live_check.py || { echo "deployed, but the live checks FAILED"; exit 1; }
echo "deployed"

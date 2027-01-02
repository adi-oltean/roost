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
C() { curl -s "$@"; }
for _ in 1 2 3 4 5; do
  code=$(C -o /dev/null -w '%{http_code}' --max-time 45 "$U/")
  [ "$code" = 200 ] && break
  # A machine that is tagged in the tailnet has no login of its own: serve
  # stamps none on what it sends, and the server refuses it -- as it should
  # ("no Tailscale identity"), and as every deploy from here then failed,
  # with the server running perfectly. That refusal still proves serve
  # reaches the new server; the rest is asked over the socket, with the
  # login the config allows, and this says so.
  if [ "$code" = 403 ] && C --max-time 20 "$U/" | grep -q "no Tailscale identity"; then
    LOGIN=$(python3 -c 'import json;print(json.load(open("roost-config/config.json"))["allow_logins"][0])' 2>/dev/null \
            || python3 -c 'import json;print(json.load(open("config.json"))["allow_logins"][0])')
    echo "serve reaches the server, which refuses this machine: it is tagged, and has no login"
    echo "checking over the socket instead (serve's own path is not checked past that refusal)"
    U="http://roost"
    C() { curl -s --unix-socket "$HOME/.roost/roost.sock" -H "Tailscale-User-Login: $LOGIN" \
               -H "X-Forwarded-Host: $HOST:8444" "$@"; }
    # Tried again here too: one try, right after a restart, came back 000
    # with the server still reading its conversations, and the deploy then
    # said "dashboard: 000" over a server that was fine a minute later.
    for _ in 1 2 3 4 5; do
      code=$(C -o /dev/null -w '%{http_code}' --max-time 45 "$U/")
      [ "$code" = 200 ] && break
      sleep 3
    done
    break
  fi
  sleep 2
done
echo "dashboard: $code"
[ "$code" = 200 ] || { echo "FAIL: the dashboard does not answer"; exit 1; }
cards=$(C --max-time 60 "$U/api/status" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len(d), "cards,", sum(1 for s in d if s["rc"]), "with remote control")' 2>/dev/null)
echo "status: ${cards:-no answer}"
[ -n "$cards" ] || { echo "FAIL: the status listing does not answer"; exit 1; }
code=$(C -o /dev/null -w '%{http_code}' --max-time 15 "$U/file?tree=1")
echo "files view: $code"
[ "$code" = 200 ] || exit 1
# The live sessions, checked against what docs/requirements.md asks: the
# harnesses run throwaway copies, and some regressions only the real
# machine had.
python3 tests/live_check.py || { echo "deployed, but the live checks FAILED"; exit 1; }
echo "deployed"

#!/usr/bin/env bash
# Does each NET profile really slow the link? Time a read-only /api/ping
# through fwd.py to the live server, and a 256 KB download for bandwidth.
# lan must be fast and airplane slow, or the simulator is not simulating.
cd "$(dirname "$0")/.." || exit 1
LOGIN=$(python3 -c "import json;print(json.load(open('roost-config/config.json'))['allow_logins'][0])")
HOST=$(tailscale status --json | python3 -c "import json,sys;print(json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))"):8444
PORT=27960
for net in lan low high airplane; do
  NET=$net FWD_LOGIN="$LOGIN" FWD_HOST="$HOST" python3 tests/fwd.py "$HOME/.roost/roost.sock" $PORT > $T/fwd-$net.log 2>&1 &
  F=$!
  sleep 0.5
  t=$(curl -s -o /dev/null -w '%{time_total}' "http://127.0.0.1:$PORT/api/ping")
  big=$(curl -s -o /dev/null -w '%{time_total} %{size_download}' "http://127.0.0.1:$PORT/vendor/katex/katex.min.js?v=x")
  printf '%-9s ping %6ss   download %s bytes in %ss\n' "$net" "$t" "${big#* }" "${big% *}"
  kill $F
  wait $F 2>/dev/null
done

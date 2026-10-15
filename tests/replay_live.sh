#!/usr/bin/env bash
# The replay e2e through the LIVE server, on the throwaway probe session.
# Host and login come from the live config and serve; nothing is hardcoded.
cd "$(dirname "$0")/.." || exit 1
LOGIN=$(python3 -c "import json;print(json.load(open('roost-config/config.json'))['allow_logins'][0])")
HOSTNAME_TS=$(tailscale status --json 2>/dev/null | python3 -c "import json,sys;print(json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))")
REPLAY_LIVE=1 E2E_SOCK="$HOME/.roost/roost.sock" E2E_LOGIN="$LOGIN" E2E_HOST="$HOSTNAME_TS:8444" \
  python3 tests/replay_e2e.py

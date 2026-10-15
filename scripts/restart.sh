#!/usr/bin/env bash
# Bring the whole roost stack back after a reboot (or any time it's all down).
#
#   scripts/restart.sh              dashboard + the sessions that were running
#   scripts/restart.sh --dash-only  just the dashboard
#
# Idempotent: anything already running is left alone, so it's safe to re-run.
# "The sessions that were running" is ~/.roost/running.json, which the server
# keeps; without it, every Claude card, as before there was a record.
# ROOST_NO_SERVE=1 leaves the tailnet mapping alone (the test harness: its
# scratch socket must never become the live mapping).
set -uo pipefail
cd "$(dirname "$0")/.."

# Where the live config is. A roost-config directory at the repo's top wins
# when it exists, which is what lets the config be a private repository of
# its own rather than a gitignored file nothing has a copy of.
# ROOST_CONFIG_DIR overrides it. Exported because the python3 programs below
# are single-quoted, where a shell variable would not expand.
ROOST_CFG=config.json
[ -d roost-config ] && ROOST_CFG=roost-config/config.json
[ -n "${ROOST_CONFIG_DIR:-}" ] && ROOST_CFG="$ROOST_CONFIG_DIR/config.json"
export ROOST_CFG

# The dashboard listens on a Unix socket, not a TCP port (see SECURITY.md).
SOCK=$(python3 -c 'import json,os;print(os.path.expanduser(json.load(open(os.environ["ROOST_CFG"])).get("socket","~/.roost/roost.sock")))')
NAMES=$(python3 -c '
import json, os
for e in json.load(open(os.environ["ROOST_CFG"]))["folders"]:
    print(e["name"] if isinstance(e, dict) else e.rstrip("/").split("/")[-1])')
DASH_ONLY=0
for a in "$@"; do
  case "$a" in
    --dash-only) DASH_ONLY=1 ;;
    *) echo "unknown flag: $a" >&2; exit 2 ;;
  esac
done

# The dashboard checks the caller's Tailscale identity now, and a local curl
# carries none — every call from here would be refused. tailscaled stamps the
# header on anything arriving through serve and overwrites a client's copy, so
# setting it locally is not a way in from the tailnet; it is how a process on
# this machine, which already has the machine, identifies itself.
WHO=$(python3 -c 'import json, os
a = json.load(open(os.environ["ROOST_CFG"])).get("allow_logins") or []
print(a[0] if a else "")')
AUTH=(); [ -n "$WHO" ] && AUTH=(-H "Tailscale-User-Login: $WHO")

up() { curl -fsS --max-time 2 "${AUTH[@]}" --unix-socket "$SOCK" http://localhost/ >/dev/null 2>&1; }
TTYD_SOCK=$(python3 -c 'import json,os;print(os.path.expanduser(json.load(open(os.environ["ROOST_CFG"])).get("ttyd_socket","~/.dtach/ttyd.sock")))')
export ROOST_TTYD_SOCK="$TTYD_SOCK"   # term.sh uses the same one

# 1. This pane. A reboot leaves you in a tmux session named "0"; the roost
#    button targets a session named "roost", so without this you'd get a
#    second claude in this folder (an orange button) instead of adopting
#    the one you're sitting in.
here=$(tmux display-message -p '#{session_name}' 2>/dev/null || echo "")
if [ "$here" = "0" ] && ! tmux has-session -t =roost 2>/dev/null; then
  tmux rename-session -t 0 roost && echo "adopted this pane as the 'roost' session"
fi

# 1b. What was running before, set aside before the server can overwrite it.
#     A server that is already up has a current record; one that is down --
#     a reboot -- has the record from before it, which is the one wanted.
RUNNING="${ROOST_RUNNING:-$HOME/.roost/running.json}"
BEFORE="$RUNNING.before"
if up; then
  [ -f "$RUNNING" ] && cp "$RUNNING" "$BEFORE"
else
  [ -f "$RUNNING" ] && cp "$RUNNING" "$BEFORE" || rm -f "$BEFORE"
fi
export BEFORE

# 2. Dashboard. Lives in its own session so the plain 'roost' name stays free.
if up; then
  echo "dashboard already up on unix:$SOCK"
else
  tmux has-session -t =roost-web 2>/dev/null || tmux new-session -d -s roost-web -c "$PWD"
  tmux send-keys -t roost-web scripts/run.sh Enter
  printf "starting dashboard"
  for _ in $(seq 1 60); do up && break; printf .; sleep 2; done
  up && echo " up on unix:$SOCK" || { echo " FAILED — tmux attach -t roost-web"; exit 1; }
fi

# 3. Tailnet exposure. Survives a reboot in tailscaled's state, so each of
#    these only gets re-added if it actually went missing.
#
#    ONE mapping: https, the dashboard, and nothing else.
#
#    Not two more for /term. A serve mapping to ttyd -- on its own port or on
#    a path -- is a writable shell for anyone the tailnet ACL admits, because
#    roost never sees the request and so never checks allow_logins. /term is
#    relayed through the server instead (term_relay), which puts the terminal
#    behind the same identity check as everything else. These lines used to
#    restore that bypass on every reboot.
#
#    And not one for plain http on :8480 either: same dashboard, second door,
#    and not a secure context, so the browser withholds the clipboard API.
#    The tailnet encrypts either way; https is what the page is built for.
# Checked per port AND per path, because grepping the whole listing for a
# path matched the mapping on another port and quietly skipped a missing one.
serve_have() {  # port  path  target
  tailscale serve status --json 2>/dev/null | PORT="$1" P="$2" T="$3" python3 -c '
import json, os, sys
try: d = json.load(sys.stdin)
except ValueError: sys.exit(1)
port, path, target = ":" + os.environ["PORT"], os.environ["P"], os.environ["T"]
for hostport, v in (d.get("Web") or {}).items():
    h = (v.get("Handlers") or {}).get(path) or {}
    if hostport.endswith(port) and h.get("Proxy") == target:
        sys.exit(0)
sys.exit(1)'
}
serve_one() {  # scheme  port  path  target
  serve_have "$2" "$3" "$4" && return 0
  echo "  (re)setting $2$3 -> $4"
  if [ "$3" = "/" ]; then
    tailscale serve --bg "--$1=$2" "$4" >/dev/null 2>&1
  else
    tailscale serve --bg "--$1=$2" --set-path="$3" "$4" >/dev/null 2>&1
  fi || echo "    (failed — add it once with sudo: sudo tailscale serve --bg --$1=$2 $4)"
  # Not --operator=\$USER: that lets every process you run -- the agents
  # included -- change serve and funnel without sudo, and one funnel command
  # would put this terminal on the internet. The mapping persists anyway.
}
[ -n "${ROOST_NO_SERVE:-}" ] || serve_one https 8444 / "unix:$SOCK"

# 3b. The terminal service. Without it every terminal link is a dead page,
#     and the dtach sessions behind them survive a restart of it untouched.
# With a header: ttyd runs with -H and answers 407 to a request without one.
if curl -fsS --max-time 2 -H "Tailscale-User-Login: probe@localhost" \
     --unix-socket "$TTYD_SOCK" http://localhost/ >/dev/null 2>&1; then
  echo "terminals already up on unix:$TTYD_SOCK"
else
  scripts/term.sh >/dev/null 2>&1 && echo "started ttyd on unix:$TTYD_SOCK" \
    || echo "  (term.sh failed — see ~/.dtach/ttyd.log)"
fi

[ "$DASH_ONLY" = 1 ] && { echo "dash-only: skipping sessions"; exit 0; }

# 4. Sessions: the Claude cards and codex terminals that were running, each
#    started from its own dtach definition -- and nothing that was stopped.
#    No record (a first run, or an old one): every Claude card, as it was.
if [ -f "$BEFORE" ]; then
  CARDS=$(python3 -c 'import json, os
r = json.load(open(os.environ["BEFORE"]))
print("\n".join(r.get("cards") or []))')
  TERMS=$(python3 -c 'import json, os
r = json.load(open(os.environ["BEFORE"]))
print("\n".join("term:" + t for t in r.get("terms") or []))')
  echo "reviving what was running (from $RUNNING):"
else
  CARDS=$NAMES; TERMS=""
  echo "no record of what was running: reviving every Claude card"
fi
while IFS= read -r n; do
  [ -n "$n" ] || continue
  printf "  %-14s " "$n"
  # --get puts the urlencoded name in the query string; -X keeps it a POST.
  timeout 25 curl -s --max-time 20 "${AUTH[@]}" </dev/null \
    --get --data-urlencode "name=$n" -X POST \
    --unix-socket "$SOCK" http://localhost/api/press || printf '(no response)'
  echo
done <<<"$(printf '%s\n%s\n' "$CARDS" "$TERMS")"

# 5. Report, and name anything still waiting on a human. A fresh folder stops
#    on Claude Code's trust prompt, which no script should answer blindly:
#    the option order is NOT stable (one folder showed "No, exit" first), so a
#    canned "1" can exit the session instead of trusting it. Read the pane.
echo "settling..."
# Only a running Claude session can still be waiting for remote control; a
# stopped card or a codex terminal never gets it, and waiting on those was
# two minutes of nothing.
for _ in $(seq 1 24); do
  pending=$(curl -s "${AUTH[@]}" --unix-socket "$SOCK" http://localhost/api/status \
    | python3 -c 'import json,sys; print(" ".join(s["name"] for s in json.load(sys.stdin) if s.get("kind") == "claude" and s["state"] != "dead" and not s["rc"]))' 2>/dev/null)
  [ -z "$pending" ] && break
  sleep 5
done
curl -s "${AUTH[@]}" --unix-socket "$SOCK" http://localhost/api/status | python3 -c '
import json, sys
d = json.load(sys.stdin)
# %-formatting, not f-strings: this lives inside a single-quoted shell
# argument, so quotes nested in {} would need escaping the shell eats.
for s in d:
    state = "green" if s["rc"] else s["state"]
    print("  %-14s %-8s %s" % (s["label"], state, s.get("model") or "-"))
claude = [s for s in d if s.get("kind") == "claude" and s["state"] != "dead"]
green = [s for s in claude if s["rc"]]
print("%d/%d running Claude sessions with remote control" % (len(green), len(claude)))
# A running Claude session without remote control is most likely on its
# trust prompt. Its page, or its dtach socket -- nothing runs under tmux.
stuck = [s for s in claude if not s["rc"]]
if stuck:
    print("check these by hand (likely a trust prompt — read it, do not blind-answer):")
    for s in stuck:
        sock = (s.get("href") or "").split("name=", 1)[-1] or s["label"]
        print("  %-14s %s   or  dtach -a ~/.dtach/%s" % (s["label"], s.get("href") or "", sock))'

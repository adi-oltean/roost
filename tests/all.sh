#!/usr/bin/env bash
# Every harness; a summary line per harness at the end, with how long it
# took, logs in /tmp/claude-1000/at-<name>.log. Run before any deploy that
# touches the pages, the relay or the response path: bash tests/all.sh
#
# Four lanes at once. Run one after another this was 21 minutes, 13 of them
# the same browser suite three times over (desktop, phone, phone on a slow
# link) -- long enough to be skipped. Each browser run gets a scratch folder
# and a port of its own; everything else stays in one lane, in order, since
# those harnesses share the real ttyd and a scratch folder. About 8 minutes.
# SERIAL=1 runs the lanes one after another, for when a failure might be
# two harnesses getting in each other's way.
cd "$(dirname "$0")/.." || exit 1
mkdir -p /tmp/claude-1000
OUT=$(mktemp -d)
BASE_T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}

# Each line says how long its harness took: the run is only worth having if
# it is short enough to make before every deploy, and the harness that has
# grown is then visible without timing them by hand.
#
# And each has a limit. A browser check that waited on a page with no limit
# of its own sat for four and a half hours, and the run with it, saying
# nothing: nobody looks at a run that is "still going". Past its limit a
# harness is stopped with everything it started -- it runs in a process
# group of its own for that -- and is a failure, marked TIME. The limits are
# a little under twice what each takes on this machine; one that has grown
# past that is worth knowing about too.
limit_of() {
  # ROOST_TEST_LIMIT=<seconds> for all of them: how the limit itself is tried.
  [ -n "${ROOST_TEST_LIMIT:-}" ] && { echo "$ROOST_TEST_LIMIT"; return; }
  case "$1" in
    browser-high) echo 1200 ;;
    browser-*)    echo 900 ;;
    swipe-*|perf-*|hist-live|test|restart) echo 400 ;;
    *)            echo 240 ;;
  esac
}
t() {
  local label="$1" t0=$SECONDS; shift
  local st=ok lim pid dog
  lim=$(limit_of "$label")
  local log="/tmp/claude-1000/at-${label}.log"
  rm -f "$OUT/timed.$label"
  setsid "$@" > "$log" 2>&1 &
  pid=$!
  # "&&": the sleep is stopped when the harness ends in time, and a sleep
  # that was stopped must not go on to call that a timeout.
  ( sleep "$lim" && { : > "$OUT/timed.$label"
    kill -TERM -- "-$pid" 2>/dev/null; sleep 5; kill -KILL -- "-$pid" 2>/dev/null; } ) > /dev/null 2>&1 &
  dog=$!
  wait "$pid" || st=FAIL
  # The watchdog and the sleep it is in: not left behind for the limit's length.
  pkill -P "$dog" 2>/dev/null; kill "$dog" 2>/dev/null; wait "$dog" 2>/dev/null
  if [ -e "$OUT/timed.$label" ]; then
    st=TIME
    echo "STOPPED: over its limit of ${lim}s" >> "$log"
    rm -f "$OUT/timed.$label"
  fi
  I=$((I + 1))
  printf '%-5s %-18s %4ds\n' "$st" "$label" $((SECONDS - t0)) > "$OUT/$LANE.$(printf %03d $I)"
}

browser_lane() {            # label, port, then browser.sh's own arguments
  LANE=$1; I=0
  export ROOST_TEST_TMP="$BASE_T-$1" ROOST_TEST_PORT=$3
  local label=$2; shift 3
  t "$label" bash tests/browser.sh "$@"
  # The swipe between sessions is a phone's, on the same link.
  if [ "$1" = phone ]; then t "swipe-${2:-lan}" bash tests/swipe.sh ${2:+"$2"}; fi
}

rest_lane() {
  LANE=4; I=0
  t test           bash tests/test.sh
  t security-e2e   python3 tests/security_e2e.py
  t hooks-e2e      python3 tests/hooks_e2e.py
  t health-unit    python3 tests/health_unit.py
  t convcache-unit python3 tests/convcache_unit.py
  t rootof-unit    python3 tests/rootof_unit.py
  t harness-unit   python3 tests/harness_unit.py
  t touch-full     bash tests/touch_wheel.sh
  t touch-normal   bash tests/touch_wheel.sh normal
  t touch-late     bash tests/touch_wheel.sh late
  t touch-switch   bash tests/touch_wheel.sh switch
  t touch-ime      bash tests/touch_wheel.sh ime
  t touch-scroll   bash tests/touch_wheel.sh scroll
  t touch-codex    bash tests/touch_wheel.sh codex
  t touch-codexkeys bash tests/touch_wheel.sh codexkeys
  t touch-codexinline bash tests/touch_wheel.sh codexinline
  t tilde-unit python3 tests/tilde_unit.py
  t status-unit python3 tests/status_unit.py
  t mdlist-unit python3 tests/mdlist_unit.py
  t render-unit    python3 tests/render_unit.py
  t compact-unit python3 tests/compact_unit.py
  t codexscan-unit python3 tests/codexscan_unit.py
  t modes-unit     python3 tests/modes_unit.py
  t perf-switch    bash tests/web_perf.sh lan switch
  t say-e2e        python3 tests/say_e2e.py
  t hist-live      bash tests/hist_live.sh
  t codex-submit   python3 tests/codex_submit_e2e.py
  t queued-unit    python3 tests/queued_unit.py
  t ask-unit       python3 tests/ask_unit.py
  t turns-unit     python3 tests/turns_unit.py
  t sid-unit       python3 tests/sid_unit.py
  t fork-unit      python3 tests/fork_unit.py
  t side-unit      python3 tests/side_unit.py
  t rename-unit    python3 tests/rename_unit.py
  t manage-unit    python3 tests/manage_unit.py
  t claudecwd-unit python3 tests/claudecwd_unit.py
  t resolve-unit   python3 tests/resolve_unit.py
  t ccmsg-unit     python3 tests/ccmsg_unit.py
  t slots-unit     python3 tests/slots_unit.py
  t decline-unit   python3 tests/decline_unit.py
  t docsess-unit   python3 tests/docsess_unit.py
  t watch-files    src/roost-watch --test
  t guard-unit     python3 tests/guard_unit.py
  t guard-rules    src/roost-guard --test
  t ro-sandbox     src/roost-ro --test
  t waited-unit    python3 tests/waited_unit.py
  t transcript-unit python3 tests/transcript_unit.py
  t replay-unit    python3 tests/replay_unit.py
  t replay-e2e     python3 tests/replay_e2e.py
  t replay-persist python3 tests/replay_persist.py
  t attach-env     bash tests/attach_env.sh
  t restart        bash tests/restart_test.sh
  t running-unit   python3 tests/running_unit.py
}

if [ -n "${SERIAL:-}" ]; then
  ( browser_lane 1 browser-desk 27971 desktop )
  ( browser_lane 2 browser-phone 27972 phone )
  ( browser_lane 3 browser-high 27973 phone high )
  ( rest_lane )
else
  ( browser_lane 1 browser-desk 27971 desktop ) &
  ( browser_lane 2 browser-phone 27972 phone ) &
  ( browser_lane 3 browser-high 27973 phone high ) &
  ( rest_lane ) &
  wait
fi
cat "$OUT"/[0-9]*
printf 'total %ds\n' "$SECONDS"
RC=0
grep -q -E '^(FAIL|TIME)' "$OUT"/[0-9]* && RC=1
rm -rf "$OUT"
exit $RC

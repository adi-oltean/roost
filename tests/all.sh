#!/usr/bin/env bash
# Every harness, one after another; a summary line per harness at the end,
# logs in /tmp/claude-1000/at-<name>.log. Run before any deploy that touches
# the pages, the relay or the response path: bash tests/all.sh
cd "$(dirname "$0")/.." || exit 1
declare -a R
t() {
  local label="$1"; shift
  if "$@" > "/tmp/claude-1000/at-${label}.log" 2>&1; then R+=("ok    $label"); else R+=("FAIL  $label"); fi
}
mkdir -p /tmp/claude-1000
t test           bash tests/test.sh
t browser-desk   bash tests/browser.sh desktop
t browser-phone  bash tests/browser.sh phone
t browser-high   bash tests/browser.sh phone high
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
t guard-unit     python3 tests/guard_unit.py
t guard-rules    src/roost-guard --test
t waited-unit    python3 tests/waited_unit.py
t transcript-unit python3 tests/transcript_unit.py
t replay-unit    python3 tests/replay_unit.py
t replay-e2e     python3 tests/replay_e2e.py
t replay-persist python3 tests/replay_persist.py
t attach-env     bash tests/attach_env.sh
t restart        bash tests/restart_test.sh
t running-unit   python3 tests/running_unit.py
printf '%s\n' "${R[@]}"
for l in "${R[@]}"; do case "$l" in FAIL*) exit 1;; esac; done

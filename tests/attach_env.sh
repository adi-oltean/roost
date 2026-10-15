#!/usr/bin/env bash
# attach.sh must not pass Claude's child-session markers (or TMUX) into a
# session it creates: a session that inherits CLAUDE_CODE_CHILD_SESSION gets
# no session record and so no history. Runs attach.sh under a scratch HOME
# with a fake dtach that records the environment it was started with.
cd "$(dirname "$0")/.." || exit 1
T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}   # short: unix socket paths are capped
mkdir -p "$T"; chmod 700 "$T"
S=$T/attach
rm -rf "$S"
mkdir -p "$S/h/.dtach" "$S/bin"
echo 'echo hi' > "$S/h/.dtach/probe.cmd"
cat > "$S/bin/dtach" <<'SH'
#!/bin/sh
[ "$1" = "-n" ] && env > "$HOME/seen.env"
exit 0
SH
chmod +x "$S/bin/dtach"

HOME="$S/h" PATH="$S/bin:/usr/bin:/bin" \
  CLAUDECODE=1 CLAUDE_CODE_CHILD_SESSION=1 CLAUDE_CODE_ENTRYPOINT=cli \
  TMUX=/tmp/x,1,0 TMUX_PANE=%1 KEEP_ME=yes \
  bash "${ATTACH_SH:-scripts/attach.sh}" probe > /dev/null 2>&1   # ATTACH_SH: test another copy

fail=0
check() { if [ "$2" = "$3" ]; then echo "  ok    $1"; else echo "  FAIL  $1 (got '$2')"; fail=1; fi; }
seen="$S/h/seen.env"
check "a session was created"             "$([ -f "$seen" ] && echo yes)" yes
check "no CLAUDE* variable reaches it"     "$(grep -c '^CLAUDE' "$seen" 2>/dev/null)" 0
check "no TMUX or TMUX_PANE"               "$(grep -cE '^TMUX(_PANE)?=' "$seen" 2>/dev/null)" 0
check "everything else passes through"     "$(grep -c '^KEEP_ME=yes$' "$seen" 2>/dev/null)" 1
rm -rf "$S"
[ $fail = 0 ] && echo "attach env checks passed" || { echo "attach env checks FAILED"; exit 1; }

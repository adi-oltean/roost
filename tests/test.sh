#!/usr/bin/env bash
# The one command for testing: start a disposable roost (its own HOME, its own
# sockets, short paths for AF_UNIX), exercise it, tear it down. Always run as
# `bash tests/test.sh`.
cd "$(dirname "$0")/.." || exit 1
REPO=$PWD
T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}   # short: unix socket paths are capped
mkdir -p "$T"; chmod 700 "$T"
S=$T/inst
SOCK=$T/rt.sock

rm -rf "$S"
mkdir -p "$S/app" "$S/h/src/demo" "$S/h/.dtach" "$S/h/.claude/sessions"
chmod 700 "$S" "$S/h/.dtach"
cp -r src/server.py src/ccmsg src/roost-guard src/roost-watch scripts/attach.sh vendor config.example.json "$S/app/"
cat > "$S/app/config.json" <<JSON
{ "allow_logins": ["t@x"], "folders": [], "src_dir": "$S/h/src",
  "socket": "$SOCK", "ttyd_socket": "$S/h/.dtach/t.sock",
  "claude_md_template": "$S/tmpl" }
JSON

# A CLAUDE.md template: the instruction files are copied, the rest is not --
# notes.md is not one, and .claude/settings.json would widen permissions.
mkdir -p "$S/tmpl/.claude"
for f in CLAUDE.md CLAUDE-plan.md Claude-guide.md notes.md; do echo "# $f" > "$S/tmpl/$f"; done
echo '{"permissions":{"allow":["Bash(python3 *)"]}}' > "$S/tmpl/.claude/settings.json"
git -C "$S/tmpl" init -q
git -C "$S/tmpl" add -A
git -C "$S/tmpl" -c user.name=t -c user.email=t@x commit -q -m tmpl
printf '[user]\n\tname = t\n\temail = t@x\n' > "$S/h/.gitconfig"   # the server's HOME

# fixtures
printf '{\n  "a": [1, 2, {"b": "x"}],\n  "c": true\n}\n' > "$S/h/src/demo/d.json"
printf -- '-- a Lean file\n/- block -/\ntheorem foo (n : Nat) : n + 0 = n := by\n  simp\n' > "$S/h/src/demo/p.lean"
printf '# Title\n\ntext\n' > "$S/h/src/demo/r.md"

mkdir -p "$S/bin" "$S/tmux"
chmod 700 "$S/tmux"
ln -sf "$HOME/.local/bin/dtach" "$S/bin/dtach"
# Stub agents: a disposable instance never runs the real ones.
for a in claude codex; do
  printf '#!/bin/sh\necho "stub %s ready"\nexec sleep 3600\n' "$a" > "$S/bin/$a"
  chmod +x "$S/bin/$a"
done
# repositories to find: one at the top, one nested
mkdir -p "$S/h/src/alpha" "$S/h/src/work/beta" "$S/h/src/plain"
git -C "$S/h/src/alpha" init -q
git -C "$S/h/src/work/beta" init -q
( cd "$S/app" && PATH="$S/bin:/usr/bin:/bin" TMUX_TMPDIR="$S/tmux" HOME="$S/h" nohup python3 server.py > "$S/srv.log" 2>&1 & )
sleep 2
if [ ! -S "$SOCK" ]; then echo "FAIL: server did not start"; cat "$S/srv.log"; exit 1; fi

C() { curl -s --unix-socket "$SOCK" -H "Tailscale-User-Login: t@x" -H "X-Forwarded-Host: box.tail1.ts.net:8444" "$@"; }
pass() { printf '  ok    %s\n' "$1"; }
fail() { printf '  FAIL  %s\n' "$1"; FAILED=1; }
has() { if printf '%s' "$2" | grep -qF -- "$3"; then pass "$1"; else fail "$1"; fi; }
hasnt() { if printf '%s' "$2" | grep -qF -- "$3"; then fail "$1"; else pass "$1"; fi; }

echo "dashboard header"
HOME_PAGE=$(C http://localhost/)
hasnt "no 'tap here to refresh' text" "$HOME_PAGE" "tap here to refresh"
hasnt "no 'logs' link" "$HOME_PAGE" 'href="logs"'
hasnt "no 'files' text link" "$HOME_PAGE" '>files<'
has "roost icon button" "$HOME_PAGE" 'id="home"'
has "files icon links to the tree" "$HOME_PAGE" 'id="files" href="file?tree=1"'
has "icon click refreshes" "$HOME_PAGE" 'getElementById("home").onclick'

has "files icon opens a tab" "$HOME_PAGE" 'id="files" href="file?tree=1" target="_blank"'
has "dashboard icon is the shared glyph" "$HOME_PAGE" 'M12.6 9.2v9.2M12.6 12.4h3.2M12.6 18.4h3.2'
TREEPAGE=$(C "http://localhost/file?path=$S/h/src/demo")
has "file view toggle is the same glyph" "$TREEPAGE" 'M12.6 9.2v9.2M12.6 12.4h3.2M12.6 18.4h3.2'
hasnt "no hamburger left in the file view" "$TREEPAGE" '>☰<'

echo "file viewer"
DOC=$(C "http://localhost/api/doc?path=$S/h/src/demo/d.json")
has "json renders" "$DOC" '"kind": "file"'
has "json raw link" "$DOC" 'file?raw=1&path='
RAW=$(C "http://localhost/api/doc?path=$S/h/src/demo/d.json&raw=1")
has "raw json in page body" "$RAW" 'pre class='
has "raw json highlighted as json" "$RAW" 'language-json'
has "raw view offers the way back" "$RAW" '"rawlabel": "rendered"'
LEAN=$(C "http://localhost/api/doc?path=$S/h/src/demo/p.lean")
has "lean highlighted" "$LEAN" 'language-lean'
PAGE=$(C "http://localhost/file?path=$S/h/src/demo/p.lean")
has "lean grammar shipped to the page" "$PAGE" 'registerLean'
has "raw click handled in page" "$PAGE" 'file?raw=1&path='
has "source view keeps a real address" "$PAGE" 'view=source'
# A PDF is served without the sandbox, which Chrome will not open its PDF
# viewer in ("blocked by Chrome"); everything else raw keeps it.
printf '%%PDF-1.4\n%%%%EOF\n' > "$S/h/src/demo/d.pdf"
PDFH=$(C -D - -o /dev/null "http://localhost/file?path=$S/h/src/demo/d.pdf")
has "a pdf goes out as a pdf" "$PDFH" 'Content-Type: application/pdf'
has "nosniff on it" "$PDFH" 'X-Content-Type-Options: nosniff'
has "framed by this site only" "$PDFH" "Content-Security-Policy: frame-ancestors 'self'"
hasnt "and not sandboxed, or Chrome blocks it" "$PDFH" 'sandbox'
TXTH=$(C -D - -o /dev/null "http://localhost/file?path=$S/h/src/demo/p.lean&raw=1")
has "anything else raw stays sandboxed" "$TXTH" 'Content-Security-Policy: sandbox'

echo "new session"
REPOS=$(C "http://localhost/api/repos")
has "the tree is rooted at the configured folder" "$REPOS" '"root"'
has "a repository at the top" "$REPOS" '"name": "alpha"'
has "marked as a repository" "$REPOS" '"repo": true'
has "a nested one, under its folder" "$REPOS" '"name": "beta"'
has "the folder that leads to it" "$REPOS" '"name": "work"'
has "counts what it found" "$REPOS" '"repos":'
hasnt "no branch without a repository under it" "$REPOS" '"name": "plain"'
OUT=$(C -X POST "http://localhost/api/session?path=$S/h/src/alpha&start=0")
has "adds a card" "$OUT" '"name": "alpha"'
has "the card is in the config" "$(cat "$S/app/config.json")" '"alpha"'
# Its dtach definition at once: without one, its first Start made a tmux
# session, and with it tmux's mouse mode, which took every drag as its own.
ALPHACMD=$(cat "$S/h/.dtach/alpha.cmd" 2>/dev/null)
has "a Claude card gets a dtach definition" "$ALPHACMD" "cd $S/h/src/alpha && claude --resume "
# On a conversation id of its own, not --continue: that took the newest
# conversation in the folder, and a fork came up inside another card's.
has "on a conversation id of its own" "$ALPHACMD" '--session-id '
hasnt "not whichever conversation is newest in the folder" "$ALPHACMD" '--continue'
has "which carries its roost name" "$ALPHACMD" 'ROOST_NAME=alpha'
hasnt "and no tmux in it" "$ALPHACMD" 'tmux'
AGAIN=$(C -X POST "http://localhost/api/session?path=$S/h/src/alpha&start=0")
has "refuses a second card for it" "$AGAIN" 'already a card'
OUTSIDE=$(C -X POST "http://localhost/api/session?path=/etc&start=0")
has "refuses a folder outside the root" "$OUTSIDE" '"error"'
BADNAME=$(C -X POST "http://localhost/api/session?path=$S/h/src/plain&name=../x&start=0")
has "refuses a bad name" "$BADNAME" '"error"'
CODEX=$(C -X POST "http://localhost/api/session?path=$S/h/src/work/beta&name=betacx&agent=codex&start=0")
has "adds a codex terminal" "$CODEX" '"name": "term:betacx"'
has "written as a dtach definition" "$(cat "$S/h/.dtach/betacx.cmd" 2>/dev/null)" '&& codex'
has "which carries its roost name" "$(cat "$S/h/.dtach/betacx.cmd" 2>/dev/null)" 'ROOST_NAME=betacx'
DUPE=$(C -X POST "http://localhost/api/session?path=$S/h/src/work/beta&name=betacx&agent=codex&start=0")
has "refuses a second terminal of that name" "$DUPE" 'already'
BADAGENT=$(C -X POST "http://localhost/api/session?path=$S/h/src/plain&name=zz&agent=emacs&start=0")
has "refuses an agent it does not run" "$BADAGENT" 'unknown agent'
echo "stop"
START=$(C -X POST "http://localhost/api/press?name=term:betacx")
sleep 1.5
if [ -S "$S/h/.dtach/betacx" ]; then pass "a codex terminal starts"; else fail "a codex terminal starts ($START)"; fi
STOP=$(C -X POST "http://localhost/api/stop?name=term:betacx")
has "stop says stopped" "$STOP" '"result": "stopped"'
sleep 0.5
if [ -e "$S/h/.dtach/betacx" ]; then fail "its socket is gone"; else pass "its socket is gone"; fi
LEFT=$(pgrep -f "dtach -n $S/h/.dtach/betacx( |$)" || true)
if [ -z "$LEFT" ]; then pass "nothing of it is left running"; else fail "nothing of it is left running ($LEFT)"; fi
if [ -f "$S/h/.dtach/betacx.cmd" ]; then pass "its definition stays, for Start"; else fail "its definition stays, for Start"; fi
AGAIN=$(C -X POST "http://localhost/api/stop?name=term:betacx")
has "stopping it again is harmless" "$AGAIN" 'not running'
BADSTOP=$(C -X POST "http://localhost/api/stop?name=term:../x")
has "a bad name is refused" "$BADSTOP" '"error"'
UNKSTOP=$(C -X POST "http://localhost/api/stop?name=nosuchcard")
has "an unknown card is refused" "$UNKSTOP" '"error"'
GETSTOP=$(C -s -o /dev/null -w '%{http_code}' "http://localhost/api/stop?name=term:betacx")
if [ "$GETSTOP" != 200 ]; then pass "stop is not a GET"; else fail "stop is not a GET"; fi
has "every card has a stop button" "$(C http://localhost/)" 'function stopButton'

echo "new repository"
NEW=$(C -X POST "http://localhost/api/session?path=$S/h/src&name=fresh&create=1&start=0")
has "creates one at the root, which is not a repository" "$NEW" '"name": "fresh"'
if [ -d "$S/h/src/fresh/.git" ]; then pass "it is a git repository"; else fail "it is a git repository"; fi
for f in CLAUDE.md CLAUDE-plan.md Claude-guide.md; do
  if [ -f "$S/h/src/fresh/$f" ]; then pass "template's $f copied"; else fail "template's $f copied"; fi
done
if [ -e "$S/h/src/fresh/notes.md" ]; then fail "other template files left out"; else pass "other template files left out"; fi
if [ -e "$S/h/src/fresh/.claude" ]; then fail "template permissions not copied"; else pass "template permissions not copied"; fi
has "committed, naming the template" "$(git -C "$S/h/src/fresh" log --format=%s 2>&1)" 'start from claude-md-template'
has "and the reply says so" "$NEW" 'committed'
has "and it has a card" "$(cat "$S/app/config.json")" '"fresh"'
INNER=$(C -X POST "http://localhost/api/session?path=$S/h/src/work&name=inner&create=1&template=0&start=0")
has "creates one inside a plain folder" "$INNER" '"name": "inner"'
if [ -e "$S/h/src/work/inner/CLAUDE.md" ]; then fail "template=0 copies nothing"; else pass "template=0 copies nothing"; fi
mkdir -p "$S/h/src/taken"
TAKEN=$(C -X POST "http://localhost/api/session?path=$S/h/src&name=taken&create=1&start=0")
has "refuses a folder that already exists" "$TAKEN" 'already exists'
CLASH=$(C -X POST "http://localhost/api/session?path=$S/h/src/work&name=fresh&create=1&start=0")
has "refuses a card name already in use" "$CLASH" 'already a card'
if [ -e "$S/h/src/work/fresh" ]; then fail "and leaves no folder behind"; else pass "and leaves no folder behind"; fi
BADNEW=$(C -X POST "http://localhost/api/session?path=$S/h/src&name=../x&create=1&start=0")
has "refuses a name that is a path" "$BADNEW" '"error"'
OUTNEW=$(C -X POST "http://localhost/api/session?path=/tmp&name=zzz&create=1&start=0")
has "refuses a parent outside the root" "$OUTNEW" '"error"'
if [ -e /tmp/zzz ]; then fail "and creates nothing there"; else pass "and creates nothing there"; fi

PICKER=$(C http://localhost/)
has "new-repository button in the picker" "$PICKER" 'id="pnew"'
has "with the template choice" "$PICKER" 'id="ptmpl"'
has "picker button in the toolbar" "$PICKER" 'id="new"'
has "picker panel" "$PICKER" 'id="picker"'
has "the agent choice" "$PICKER" 'id="pclaude"'
has "and codex beside it" "$PICKER" 'id="pcodex"'
has "Claude Code is named in full" "$PICKER" 'Claude Code'

echo "the roost mark"
for page in "/" "/codex" "/logs" "/terminals" "/file?path=$S/h/src/demo" "/t?name=demo"; do
  body=$(C "http://localhost$page")
  want='class="home"'
  [ "$page" = "/" ] && want='id="home"'
  if printf '%s' "$body" | grep -q "$want"; then pass "mark on $page"; else fail "mark on $page"; fi
done
hasnt "no words where the mark now is" "$(C http://localhost/codex)" 'sessions</a>'
hasnt "no back arrow in the session view" "$(C "http://localhost/t?name=demo")" 'href="terminals"'
# The terminal bar's chip and the copy button's removal are not in this
# build: server.py was rolled back past them. Restore these three cases
# together with the feature, not before it.
NOCMD=$(C "http://localhost/t?name=nosuchsession")
hasnt "no chip when the command says neither" "$NOCMD" 'class="kind"'
has "the session view has the width buttons" "$(C "http://localhost/t?name=demo")" 'id="widebtn"'
# The terminal does not intercept presses: it grabbed a phone's taps too.
hasnt "no press interception in the terminal" "$(C "http://localhost/t?name=demo")" 'roostReplay'
hasnt "no home-made right-click menu" "$(C "http://localhost/t?name=demo")" 'showTermMenu'
has "as the document viewer does" "$(C "http://localhost/file?path=$S/h/src/demo")" 'id="widebtn"'

echo "onboarding"
OB=$S/ob
mkdir -p "$OB/h/src"
mkdir -p "$OB/scripts"; cp scripts/onboarding.sh "$OB/scripts/"
( cd "$OB" && HOME="$OB/h" bash scripts/onboarding.sh --root "$OB/h/src" --login me@example.com --yes > "$OB/out.txt" 2>&1 )
CONF=$(cat "$OB/config.json" 2>/dev/null)
has "writes a config" "$CONF" '"src_dir"'
has "with the login it was given" "$CONF" 'me@example.com'
has "and no sessions yet" "$CONF" '"folders": []'
has "points at the sockets" "$CONF" 'roost.sock'
if python3 -c "import json;json.load(open('$OB/config.json'))" 2>/dev/null; then pass "valid json"; else fail "valid json"; fi
MODE=$(stat -c %a "$OB/config.json" 2>/dev/null)
if [ "$MODE" = 600 ]; then pass "private (0600)"; else fail "private (got $MODE)"; fi
if [ -d "$OB/h/.roost" ]; then pass "makes ~/.roost"; else fail "makes ~/.roost"; fi
( cd "$OB" && HOME="$OB/h" bash scripts/onboarding.sh --root "$OB/h/src" --login other@example.com --yes > "$OB/again.txt" 2>&1 )
has "refuses to overwrite" "$(cat "$OB/again.txt")" 'already exists'
has "so the first login stands" "$(cat "$OB/config.json")" 'me@example.com'
( cd "$OB" && HOME="$OB/h" bash scripts/onboarding.sh --root "$OB/h/src" --login "" --yes > "$OB/nologin.txt" 2>&1 )
# a server started on that config must actually run
cp -r src/server.py src/ccmsg src/roost-guard src/roost-watch scripts/attach.sh vendor "$OB/"
sed -i "s#\"src_dir\".*#\"src_dir\": \"$OB/h/src\",#" "$OB/config.json"
sed -i "s#~/.roost/roost.sock#$OB/h/.roost/r.sock#" "$OB/config.json"
sed -i "s#~/.dtach/ttyd.sock#$OB/h/.dtach/t.sock#" "$OB/config.json"
( cd "$OB" && HOME="$OB/h" nohup python3 server.py > "$OB/srv.log" 2>&1 & )
sleep 2
CODE=$(curl -s -o /dev/null -w '%{http_code}' --unix-socket "$OB/h/.roost/r.sock" -H "Tailscale-User-Login: me@example.com" -H "X-Forwarded-Host: box.tail1.ts.net:8444" http://localhost/ 2>/dev/null)
if [ "$CODE" = 200 ]; then pass "a server starts on it"; else fail "a server starts on it (got $CODE)"; fi
for pid in $(pgrep -x -f "python3 server.py"); do
  [ "$(readlink "/proc/$pid/cwd")" = "$OB" ] && kill "$pid"
done

echo "page scripts still run"
for p in "/" "/file?path=$S/h/src/demo/d.json" "/file?path=$S/h/src/demo" "/codex" "/logs" "/t?name=demo"; do
  C "http://localhost$p" -o "$S/page.html"
  out=$(node tests/check-page.js "$S/page.html" 2>&1 | tail -1)
  case "$out" in *"ran clean"*) pass "script: $p" ;; *) fail "script: $p -> $out" ;; esac
done

TMUX_TMPDIR="$S/tmux" tmux kill-server 2>/dev/null
# teardown: only what this script started
for pid in $(pgrep -x -f "python3 server.py"); do
  [ "$(readlink "/proc/$pid/cwd")" = "$S/app" ] && kill "$pid"
done
sleep 1
rm -f "$SOCK"
[ -n "$FAILED" ] && { echo "FAILURES (server log follows)"; tail -20 "$S/srv.log"; exit 1; }
echo "all checks passed"

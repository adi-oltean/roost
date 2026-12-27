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
  "claude_md_template": "$S/tmpl",
  "repo_sources": [{"org": "acme"}, {"user": "me"}] }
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
bash tests/fakegh.sh "$S"

# fixtures
printf '{\n  "a": [1, 2, {"b": "x"}],\n  "c": true\n}\n' > "$S/h/src/demo/d.json"
printf -- '-- a Lean file\n/- block -/\ntheorem foo (n : Nat) : n + 0 = n := by\n  simp\n' > "$S/h/src/demo/p.lean"
printf '# Title\n\ntext\n' > "$S/h/src/demo/r.md"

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
# me/notes, cloned under another folder name: the picker must see it as on
# disk by its origin, not by its name.
mkdir -p "$S/h/src/work/mynotes"
git -C "$S/h/src/work/mynotes" init -q
git -C "$S/h/src/work/mynotes" remote add origin git@github.com:me/notes.git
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
# The goal line's stop for a session in persistent mode: an Escape, so it is
# refused for anything that is not a codex session with an agent in front.
has "a turn is not stopped for a name that is a path" "$(C -X POST "http://localhost/api/interrupt?name=../x")" 'bad name'
has "nor for a session that is not there" "$(C -X POST "http://localhost/api/interrupt?name=nosuchcard")" 'unknown session'
has "nor for one with no agent running" "$(C -X POST "http://localhost/api/interrupt?name=betacx")" 'no agent is running'
has "and only by a POST" "$(C "http://localhost/api/interrupt?name=betacx")" 'not found'
# What the server measures about itself (docs/health.md).
has "the server reports its own health, check by check" "$(C "http://localhost/api/health")" '"checks"'
has "and wrote down that it started" "$(cat "$S/h/.roost/health.jsonl" 2>/dev/null)" '"start"'
UNKSTOP=$(C -X POST "http://localhost/api/stop?name=nosuchcard")
has "an unknown card is refused" "$UNKSTOP" '"error"'
GETSTOP=$(C -s -o /dev/null -w '%{http_code}' "http://localhost/api/stop?name=term:betacx")
if [ "$GETSTOP" != 200 ]; then pass "stop is not a GET"; else fail "stop is not a GET"; fi
has "every card has a stop button" "$(C http://localhost/)" 'function stopButton'

echo "rename"
# alpha is a Claude card that was never started; betacx a codex terminal,
# stopped above. A name is a card's, a definition's and the name the session
# exports -- all three move, and nothing else about the session does.
SID_BEFORE=$(grep -o -- '--resume [0-9a-f-]*' "$S/h/.dtach/alpha.cmd")
REN=$(C -X POST "http://localhost/api/rename?name=alpha&to=alpha-cc")
has "a stopped Claude card is renamed" "$REN" '"name": "alpha-cc"'
has "the config has the new name, on the same folder" "$(python3 -c "
import json; print([e for e in json.load(open('$S/app/config.json'))['folders'] if isinstance(e, dict) and e.get('name') == 'alpha-cc'])")" "'path': 'alpha'"
hasnt "and not the old one" "$(python3 -c "
import json; print([e if isinstance(e, str) else e.get('name') for e in json.load(open('$S/app/config.json'))['folders']])")" "'alpha'"
NEWCMD=$(cat "$S/h/.dtach/alpha-cc.cmd" 2>/dev/null)
has "its definition moved with it" "$NEWCMD" "cd $S/h/src/alpha && claude --resume "
has "exporting the new name" "$NEWCMD" 'ROOST_NAME=alpha-cc;'
has "on the conversation it had" "$NEWCMD" "$SID_BEFORE"
if [ -e "$S/h/.dtach/alpha.cmd" ]; then fail "and the old definition is gone"; else pass "and the old definition is gone"; fi
has "the dashboard shows it under the new name" "$(C http://localhost/api/status)" '"name": "alpha-cc"'
RENT=$(C -X POST "http://localhost/api/rename?name=term:betacx&to=beta-cx")
has "a stopped codex terminal is renamed" "$RENT" '"name": "term:beta-cx"'
has "its definition too, exporting the new name" "$(cat "$S/h/.dtach/beta-cx.cmd" 2>/dev/null)" 'ROOST_NAME=beta-cx;'
if [ -e "$S/h/.dtach/betacx.cmd" ]; then fail "the old terminal definition is gone"; else pass "the old terminal definition is gone"; fi
has "a name another card has is refused" "$(C -X POST "http://localhost/api/rename?name=alpha-cc&to=beta-cx")" 'already a card'
has "a name that is a path is refused" "$(C -X POST "http://localhost/api/rename?name=alpha-cc&to=../x")" 'letters, digits'
has "its own name is refused" "$(C -X POST "http://localhost/api/rename?name=alpha-cc&to=alpha-cc")" 'its name already'
has "a card that does not exist is refused" "$(C -X POST "http://localhost/api/rename?name=nosuch&to=x")" 'unknown session'
has "and a terminal that does not" "$(C -X POST "http://localhost/api/rename?name=term:../x&to=y")" 'unknown session'
START=$(C -X POST "http://localhost/api/press?name=term:beta-cx")
sleep 1.5
has "a running session is not renamed" "$(C -X POST "http://localhost/api/rename?name=term:beta-cx&to=other")" 'stop it first'
if [ -f "$S/h/.dtach/beta-cx.cmd" ] && [ ! -e "$S/h/.dtach/other.cmd" ]; then pass "and nothing of it moved"; else fail "and nothing of it moved"; fi
GETREN=$(C -s -o /dev/null -w '%{http_code}' "http://localhost/api/rename?name=alpha-cc&to=zz")
if [ "$GETREN" != 200 ] && [ -f "$S/h/.dtach/alpha-cc.cmd" ]; then pass "rename is not a GET"; else fail "rename is not a GET"; fi
# stop=1 is the page's second tap, after "it is running": stop it and rename it.
BADSTOP=$(C -X POST "http://localhost/api/rename?name=term:beta-cx&to=alpha-cc&stop=1")
has "asked to stop it for a name that cannot be had, it is refused" "$BADSTOP" 'already a card'
if [ -S "$S/h/.dtach/beta-cx" ]; then pass "and nothing was stopped for it"; else fail "and nothing was stopped for it"; fi
FORCE=$(C -X POST "http://localhost/api/rename?name=term:beta-cx&to=beta-codex&stop=1")
has "asked to, a running codex terminal is stopped and renamed" "$FORCE" '"name": "term:beta-codex"'
has "and not started again: that would begin a new conversation" "$FORCE" 'start it when you want it back'
sleep 0.5
if [ ! -e "$S/h/.dtach/beta-cx" ] && [ ! -e "$S/h/.dtach/beta-codex" ] && [ -f "$S/h/.dtach/beta-codex.cmd" ]; then
  pass "it is down, its definition under the new name"; else fail "it is down, its definition under the new name"; fi
C -X POST "http://localhost/api/press?name=alpha-cc" > /dev/null
sleep 2
if [ -S "$S/h/.dtach/alpha-cc" ]; then pass "(a Claude card, started)"; else fail "(a Claude card, started)"; fi
FC=$(C -X POST "http://localhost/api/rename?name=alpha-cc&to=alpha-two&stop=1")
has "asked to, a running Claude card is stopped, renamed" "$FC" '"name": "alpha-two"'
has "and started again" "$FC" 'started again'
sleep 2
if [ -S "$S/h/.dtach/alpha-two" ] && [ ! -e "$S/h/.dtach/alpha-cc" ]; then pass "it is up under the new name, and only there"; else fail "it is up under the new name, and only there"; fi
has "on the conversation it had" "$(cat "$S/h/.dtach/alpha-two.cmd" 2>/dev/null)" "$SID_BEFORE"
C -X POST "http://localhost/api/stop?name=alpha-two" > /dev/null

echo "management"
# The cog: what is installed, which sessions run, a restart for them.
MG=$(C "http://localhost/api/manage")
has "says which Claude Code is installed" "$(printf '%s' "$MG" | python3 -c 'import json,sys;print(json.load(sys.stdin)["claude"]["installed"])')" '9.9.9'
has "and which codex" "$(printf '%s' "$MG" | python3 -c 'import json,sys;print(json.load(sys.stdin)["codex"]["installed"])')" '9.9.9'
has "lists every Claude card" "$(printf '%s' "$MG" | python3 -c 'import json,sys;print([s["name"] for s in json.load(sys.stdin)["claude"]["sessions"]])')" "'alpha-two'"
has "and every codex terminal, running or not" "$(printf '%s' "$MG" | python3 -c 'import json,sys;print([(s["name"], s["running"]) for s in json.load(sys.stdin)["codex"]["sessions"]])')" "('term:beta-codex', False)"
has "with no restart under way" "$(printf '%s' "$MG" | python3 -c 'import json,sys;print(json.load(sys.stdin)["job"]["running"])')" 'False'
has "an agent it does not run is refused" "$(C -X POST "http://localhost/api/manage/restart?agent=emacs&scope=all")" '"error"'
C "http://localhost/api/manage/restart?agent=codex&scope=all" > /dev/null
has "a GET starts nothing" "$(C "http://localhost/api/manage" | python3 -c 'import json,sys;j=json.load(sys.stdin)["job"];print(j["running"], j["rows"])')" 'False []'
C -X POST "http://localhost/api/press?name=term:beta-codex" > /dev/null
sleep 1.5
GO=$(C -X POST "http://localhost/api/manage/restart?agent=codex&scope=all")
has "a restart of all codex terminals is started" "$GO" '"result": "started"'
for _ in 1 2 3 4 5 6 7 8 9 10; do
  JOB=$(C "http://localhost/api/manage" | python3 -c 'import json,sys;j=json.load(sys.stdin)["job"];print(j["running"], [(r["name"], r["result"]) for r in j["rows"]])')
  case "$JOB" in False*) break;; esac
  sleep 1
done
has "it finishes, and answers for every terminal by name" "$JOB" "('beta-codex', "
# The stand-in is a shell script that becomes `sleep`: there is no codex
# process under its socket, so it is not something to restart -- skipped,
# with the reason, and left as it was. What a real codex is restarted as is
# tests/manage_unit.py's.
has "a terminal with no codex running in it is skipped, and said to be" "$JOB" "('beta-codex', 'skipped: not running')"
if [ -S "$S/h/.dtach/beta-codex" ]; then pass "and is left as it was"; else fail "and is left as it was"; fi
C -X POST "http://localhost/api/stop?name=term:beta-codex" > /dev/null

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

echo "repositories on GitHub"
REMOTE=$(C "http://localhost/api/remote")
has "names the configured sources" "$REMOTE" '"sources": ["acme", "me"]'
has "lists an organization's repositories" "$REMOTE" '"full": "acme/widget"'
has "and a user's private ones" "$REMOTE" '"full": "me/notes"'
has "and their public ones" "$REMOTE" '"full": "me/dots"'
hasnt "but not another owner's" "$REMOTE" 'someoneelse'
has "says which are public" "$(printf '%s' "$REMOTE" | python3 -c 'import json,sys;print(sorted(r["full"] for r in json.load(sys.stdin)["repos"] if r["public"]))')" "['acme/old', 'acme/site.io', 'me/dots']"
has "newest push first" "$(printf '%s' "$REMOTE" | python3 -c 'import json,sys;print([r["name"] for r in json.load(sys.stdin)["repos"]][:2])')" "['site.io', 'widget']"
has "knows a clone by its origin" "$(C "http://localhost/api/repos")" '"gh": "me/notes"'
CL=$(C -X POST "http://localhost/api/session?clone=acme/site.io&start=0")
has "clones one and makes its card" "$CL" '"name": "site-io"'
if [ -d "$S/h/src/site.io/.git" ]; then pass "into the root, under its own name"; else fail "into the root ($CL)"; fi
has "the card points at it" "$(cat "$S/app/config.json")" '"path": "site.io"'
has "from GitHub" "$(git -C "$S/h/src/site.io" remote get-url origin)" "https://github.com/acme/site.io.git"
CL2=$(C -X POST "http://localhost/api/session?clone=acme/site.io&name=again&start=0")
has "refuses to clone over a folder" "$CL2" 'already exists'
CLX=$(C -X POST "http://localhost/api/session?clone=evil/x&start=0")
has "refuses a repository not listed" "$CLX" 'not among the configured'
if [ -e "$S/h/src/x" ]; then fail "and clones nothing"; else pass "and clones nothing"; fi
CLN=$(C -X POST "http://localhost/api/session?clone=acme/widget&name=alpha-two&start=0")
has "refuses a card name in use before cloning" "$CLN" 'already a card'
if [ -e "$S/h/src/widget" ]; then fail "and leaves no clone behind"; else pass "and leaves no clone behind"; fi
CLC=$(C -X POST "http://localhost/api/session?clone=acme/widget&agent=codex&start=0")
has "a codex terminal from a clone" "$CLC" '"name": "term:widget"'
GETCL=$(C -s -o /dev/null -w '%{http_code}' "http://localhost/api/session?clone=me/dots")
if [ "$GETCL" != 200 ] && [ ! -e "$S/h/src/dots" ]; then pass "cloning is not a GET"; else fail "cloning is not a GET"; fi

PICKER=$(C http://localhost/)
has "new-repository button in the picker" "$PICKER" 'id="pnew"'
has "a GitHub tab beside it, for the configured sources" "$PICKER" 'const GH_SOURCES = ["acme", "me"];'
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
OBPAGE=$(curl -s --unix-socket "$OB/h/.roost/r.sock" -H "Tailscale-User-Login: me@example.com" -H "X-Forwarded-Host: box.tail1.ts.net:8444" http://localhost/ 2>/dev/null)
has "with no GitHub sources, the picker has no GitHub tab" "$OBPAGE" 'const GH_SOURCES = [];'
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

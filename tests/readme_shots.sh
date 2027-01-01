#!/usr/bin/env bash
# The README's pictures and animations (docs/screenshots.md): taken from a
# disposable instance with made-up sessions, never from the machine roost
# runs on. Writes docs/img/, replacing what is there, and refuses if a
# picture shows a name it should not, is missing, or is over its size.
#
#   bash tests/readme_shots.sh
#
# Not in tests/all.sh: it writes into the repository.
cd "$(dirname "$0")/.." || exit 1
REPO=$PWD
PW=$(ls -d "$HOME"/.npm/_npx/*/node_modules/playwright 2>/dev/null | head -1)
[ -z "$PW" ] && { echo "no local playwright"; exit 2; }
T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}
S=$T/readme; SOCK=$T/rs.sock; PORT=27959
# What must not be in a picture: this machine's session names, the folders
# under its ~/src, its own name and its owner's home. Gathered before HOME
# is the scratch one. The fixture's own names, and words too short or too
# common to mean anything, are left out.
FORBID=$( (ls "$HOME/.dtach" 2>/dev/null | sed -n 's/\.cmd$//p'; ls "$HOME/src" 2>/dev/null; hostname; hostname -s; echo "$HOME"; id -un) \
  | sort -u | grep -v -x -E 'roost|vendor|tmp|src|test|tests|demo|docs|atlas|orbit|ledger|quill|atlas-cx|orbit-gk|.{0,3}' | tr '\n' '\t')
mkdir -p "$T" docs/img; chmod 700 "$T"
rm -rf "$S"; mkdir -p "$S/app" "$S/h/.dtach" "$S/h/.roost" "$S/bin"; chmod 700 "$S" "$S/h/.dtach"
cp -r src/server.py src/ccmsg src/roost-guard src/roost-watch scripts/attach.sh vendor "$S/app/"
for d in atlas orbit ledger quill; do mkdir -p "$S/h/src/$d/docs"; done
cat > "$S/app/config.json" <<JSON
{ "allow_logins": ["t@x"], "folders": ["atlas", "orbit", "ledger"], "src_dir": "$S/h/src",
  "harnesses": ["grok"], "term_replay_bytes": 131072, "socket": "$SOCK", "ttyd_socket": "$S/h/.dtach/t.sock" }
JSON
chmod 600 "$S/app/config.json"
# Stand-in agent programs: a disposable instance never runs the real ones.
for a in claude codex grok; do
  printf '#!/bin/sh\n[ "$1" = --version ] && { echo "9.9.9 (stand-in %s)"; exit 0; }\nexec sleep 3600\n' "$a" > "$S/bin/$a"
  chmod +x "$S/bin/$a"
done
A=aaaaaaaa-1111-4222-8333-444444444444; O=bbbbbbbb-1111-4222-8333-444444444444
printf 'export ROOST_NAME=atlas; cd %s && claude --resume %s\n' "$S/h/src/atlas" "$A" > "$S/h/.dtach/atlas.cmd"
printf 'export ROOST_NAME=orbit; cd %s && claude --resume %s\n' "$S/h/src/orbit" "$O" > "$S/h/.dtach/orbit.cmd"
printf 'export ROOST_NAME=atlas-cx; cd %s && codex\n' "$S/h/src/atlas" > "$S/h/.dtach/atlas-cx.cmd"
printf 'export ROOST_NAME=quill; cd %s && codex\n' "$S/h/src/quill" > "$S/h/.dtach/quill.cmd"
printf 'export ROOST_NAME=orbit-gk; cd %s && grok\n' "$S/h/src/orbit" > "$S/h/.dtach/orbit-gk.cmd"
mkdir -p "$S/h/src/atlas/client" "$S/h/src/atlas/tests"
cat > "$S/h/src/atlas/docs/design.md" <<'MD'
# Design

## Retries

An upload that fails is tried again on a schedule: half a second, two
seconds, eight, then thirty. After five minutes in all it gives up.

## The queue

The retry queue keeps at most 64 entries. A 65th replaces the oldest
finished one, never one that is still waiting.

When the ceiling is reached the upload is marked failed and stays listed
until someone retries it or clears it.
MD
cat > "$S/h/src/atlas/docs/queue.md" <<'MD'
# The queue

| state | kept | replaced by a newer entry |
|---|---|---|
| waiting | always | never |
| failed | until cleared | never |
| finished | while there is room | oldest first |

The size is `QUEUE_MAX` in `client/upload.py`.
MD
printf 'QUEUE_MAX = 64\n\n\ndef backoff(attempt: int) -> float:\n    """Seconds to wait before the next try."""\n    return min(30.0, 0.5 * 4 ** (attempt - 1))\n' > "$S/h/src/atlas/client/upload.py"
printf 'from client.upload import backoff\n\n\ndef test_schedule():\n    assert [backoff(n) for n in (1, 2, 3, 4)] == [0.5, 2.0, 8.0, 30.0]\n' > "$S/h/src/atlas/tests/test_retry.py"
mkdir -p "$S/h/.claude/projects/atlas" "$S/h/.claude/projects/orbit" "$S/h/.codex/sessions/2026/11/02"
python3 - "$S/h/.claude/projects/atlas/$A.jsonl" "$S/h/.claude/projects/orbit/$O.jsonl" \
          "$S/h/.codex/sessions/2026/11/02/rollout-2026-11-02T09-00-00-0000-quill.jsonl" "$S/h/src" <<'PY'
import json, sys, time
atlas, orbit, quill, src = sys.argv[1:5]
now = time.time()
ts = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - ago))


def claude(path, cwd, turns, goal=None):
    rows, n = [], 0
    for ago, role, text in turns:
        n += 1
        if role == "user":
            rows.append({"type": "user", "timestamp": ts(ago), "cwd": cwd, "uuid": "u%d" % n, "message": {"role": "user", "content": text}})
        else:
            rows.append({"type": "assistant", "timestamp": ts(ago), "cwd": cwd, "uuid": "a%d" % n,
                         "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}})
    if goal:
        rows.append({"type": "attachment", "timestamp": ts(600), "cwd": cwd,
                     "attachment": {"type": "goal_status", "met": False, "sentinel": True, "condition": goal}})
        rows.append({"type": "attachment", "timestamp": ts(120), "cwd": cwd,
                     "attachment": {"type": "goal_status", "met": False, "condition": goal, "reason": "two retry tests still fail on a cold cache"}})
    open(path, "w").write("".join(json.dumps(r) + "\n" for r in rows))


TABLE = ("| attempt | wait | gives up after |\n|---|---|---|\n| 1 | 0.5 s | — |\n| 2 | 2 s | — |\n| 3 | 8 s | — |\n| 4 | 30 s | 5 min in all |")
CODE = ("```python\ndef backoff(attempt: int) -> float:\n    \"\"\"Seconds to wait before the next try.\"\"\"\n"
        "    return min(30.0, 0.5 * 4 ** (attempt - 1))\n```")
claude(atlas, src + "/atlas", [
    (5400, "user", "The upload client retries forever when the server is down. Can you look at how it backs off?"),
    (5350, "assistant", "It does not back off at all: `retry()` in `client/upload.py` sleeps a fixed half second and has no limit, "
                        "so a server that stays down is hit twice a second for as long as the job runs.\n\nI would give it a schedule and a ceiling:\n\n" + TABLE),
    (4800, "user", "Yes. Keep the first retry quick, most failures are a blip."),
    (4700, "assistant", "Done, with the first retry at half a second as before:\n\n" + CODE
                        + "\n\nThe ceiling is in `docs/design.md`, next to the queue's size, so the two limits are in one place."),
    (3000, "user", "What happens to an upload that is still queued when the ceiling is reached?"),
    (2950, "assistant", "It is kept, not dropped. The queue holds 64 entries; a 65th replaces the oldest *finished* one, never one waiting. "
                        "When the ceiling is reached the upload is marked **failed** with the last error and stays listed until someone retries it or clears it."),
    (1500, "user", "Good. Add tests for the schedule and for the queue at its limit."),
    (1400, "assistant", "Added six, in `tests/test_retry.py`:\n\n- the four waits of the schedule\n- the ceiling: no fifth attempt, and the upload marked failed\n"
                        "- a full queue: the oldest finished entry goes, a waiting one never does\n\nFour pass. The two for a cold cache fail: the first request "
                        "there takes longer than the test allows, which is the test's assumption and not the client's fault. I am looking at how to make that case honest."),
    (700, "user", "Keep going until they all pass."),
    (650, "assistant", "Working on the cold-cache case now: the test will warm the cache itself and then measure, so it checks the schedule and not the disk."),
], goal="Keep the test suite green until the release is cut")
claude(orbit, src + "/orbit", [
    (9000, "user", "Summarise what changed in the scheduler since the last release."),
    (8900, "assistant", "Three things:\n\n1. **Jobs are grouped by tenant** before they are ordered, so one tenant's backlog no longer starves the rest.\n"
                        "2. **A job that fails three times is parked**, with its error, and is not retried until someone releases it.\n"
                        "3. The nightly compaction moved from 02:00 to 04:30, after the backups.\n\nThe first is the one users will notice."),
    (4000, "user", "Is the parking visible anywhere?"),
    (3900, "assistant", "On the jobs page, under a **Parked** filter, and in the tenant's weekly report. Nothing notifies the owner when it happens; "
                        "that is worth adding before the release.\n\nMay I add a notification for it? It needs the mail settings, which I should not change without asking."),
])
rows = [{"type": "session_meta", "timestamp": ts(7000), "payload": {"cwd": src + "/quill"}}]
for ago, role, text in [
        (7000, "user", "Port the markdown renderer's table handling to the new parser."),
        (6900, "assistant", "Ported. Alignment rows and escaped pipes are handled; a table inside a list keeps its indent.\n\n"
                            "| case | before | now |\n|---|---|---|\n| escaped pipe in a cell | split the cell | kept |\n| table in a list item | lost | rendered |"),
        (2000, "user", "Run the full comparison against the old renderer."),
        (1900, "assistant", "Running it now over the 2,400 sample documents; it takes about twenty minutes. I will report the differences when it finishes.")]:
    rows.append({"type": "response_item", "timestamp": ts(ago), "payload": {"type": "message", "role": role,
                 "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}]}})
open(quill, "w").write("".join(json.dumps(r) + "\n" for r in rows))
PY
( cd "$S/app" && PATH="$S/bin:/usr/bin:/bin" HOME="$S/h" nohup python3 server.py > "$S/srv.log" 2>&1 & )
for _ in $(seq 30); do [ -S "$SOCK" ] && break; sleep 0.2; done
python3 tests/fwd.py "$SOCK" "$PORT" > "$S/fwd.log" 2>&1 &
FWD=$!
sleep 1
PW_PATH="$PW" BASE="http://127.0.0.1:$PORT" OUT="$REPO/docs/img" FORBID="$FORBID" DESIGN="$S/h/src/atlas/docs/design.md" node tests/readme_shots.js
RC=$?
kill "$FWD" 2>/dev/null
for pid in $(pgrep -x -f "python3 server.py"); do
  [ "$(readlink "/proc/$pid/cwd")" = "$S/app" ] && kill "$pid"
done
rm -f "$SOCK"
[ $RC = 0 ] && echo "readme pictures: written to docs/img" || { echo "readme pictures: FAILED"; tail -n 5 "$S/srv.log"; }
exit $RC

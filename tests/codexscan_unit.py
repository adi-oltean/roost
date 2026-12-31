"""The codex transcript listing reads each file's header once, and a goal is read from
the end of its transcript.

codex_files was asked on almost every request and re-opened the 40 newest transcripts
each time, parsing headers of hundreds of KB: the server sat at 161% CPU and the
dashboard took 19s. And the goal was read through a parse of the whole transcript --
a gigabyte for alpha -- so after a restart the goal button got stale answers.
Run: python3 tests/codexscan_unit.py
"""
import builtins
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
tmp = Path(tempfile.mkdtemp())
os.environ["HOME"] = str(tmp)
spec = importlib.util.spec_from_file_location("roost", REPO / "src" / "server.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
ok = True


def check(label, got, want):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


day = m.CODEX_DIR / "2026" / "10" / "13"
day.mkdir(parents=True)
big = "x" * 200000                       # codex's instructions ride in the header
for i in range(5):
    (day / ("rollout-2026-10-13T00-00-0%d-%04d.jsonl" % (i, i))).write_text(
        json.dumps({"type": "session_meta", "payload": {"cwd": "/w/%d" % i, "instructions": big}}) + "\n")

opened = []
real_open = builtins.open
def counting_open(f, *a, **k):
    if str(f).endswith(".jsonl"):
        opened.append(str(f))
    return real_open(f, *a, **k)
builtins.open = counting_open
first = m.codex_files(40)
n1 = len(opened)
for _ in range(20):
    m.codex_files(40)
builtins.open = real_open
check("the first listing reads each header once (%d files)" % len(first), n1, 5)
check("twenty more open nothing", len(opened), n1)
check("and the folders are right", sorted(x["cwd"] for x in first), ["/w/%d" % i for i in range(5)])
# Fresh at once: a transcript just written is in the very next listing,
# with its mtime -- a listing shared for even two seconds hid one, and a
# codex waiting on approval read as idle.
(day / "rollout-2026-10-13T00-00-09-0009.jsonl").write_text(
    json.dumps({"type": "session_meta", "payload": {"cwd": "/w/new"}}) + "\n")
opened.clear()
builtins.open = counting_open
again = m.codex_files(40)
builtins.open = real_open
check("a file written just now is in the next listing", "/w/new" in [x["cwd"] for x in again], True)
check("and only it is read", len(opened), 1)
f0 = day / "rollout-2026-10-13T00-00-00-0000.jsonl"
os.utime(f0, (time.time() - 600, time.time() - 600))
check("its mtime is the file's now, not a remembered one",
      round(next(x["mt"] for x in m.codex_files(40) if x["cwd"] == "/w/0")), round(time.time() - 600))

# The goal, from the end: the last event wins, found across the 4MB chunks.
g = day / "rollout-2026-10-13T01-00-00-goal.jsonl"
ev = lambda st, obj: json.dumps({"type": "event_msg", "payload": {"type": "thread_goal_updated",
                                 "goal": {"objective": obj, "status": st}}}) + "\n"
pad = json.dumps({"type": "response_item", "payload": {"type": "message", "text": "y" * 1000}}) + "\n"
with open(g, "w") as fh:
    fh.write(ev("active", "FIRST.md"))
    for _ in range(9000):                 # ~9MB: the newest event sits chunks back from the end
        fh.write(pad)
    fh.write(ev("paused", "SECOND.md"))
    for _ in range(4500):
        fh.write(pad)
check("the newest goal, read from the end", m.goal_of_file(g), {"objective": "SECOND.md", "status": "paused"})
# A goal event straddling a chunk boundary is still read whole.
size = g.stat().st_size
with open(g, "w") as fh:
    fh.write(ev("active", "OLD.md"))
    line = ev("complete", "STRADDLE.md")
    target = (4 << 20) + len(line) // 2   # the line crosses the first chunk boundary from the end
    filler = max(0, size)                 # unused; keeps the shape obvious
    body = pad * 6000
    fh.write(body)
    fh.write(line)
    tail = (4 << 20) - len(line) // 2
    fh.write(("z" * (tail - 1)) + "\n")
check("a goal line across a chunk boundary is read whole", m.goal_of_file(g), {"objective": "STRADDLE.md", "status": "complete"})
# codex 0.179 on: no event. "/goal <words>" is a user message, the goal the
# output of a tool call named goal_objective, and a world_state record
# after it names the goal only by hash. A goal set this way ran for 1h40
# with the page saying there was none.
newform = lambda obj: json.dumps({"type": "response_item", "payload": {
    "type": "function_call_output", "name": "goal_objective", "namespace": "agent", "output": obj}}) + "\n"
world = json.dumps({"type": "world_state", "payload": {"full": True, "state": {
    "additional_context": {"goal_objective": ["803737e5", "fco_01"]}}}}) + "\n"
with open(g, "w") as fh:
    fh.write(ev("complete", "AN-OLD-ONE.md"))
    fh.write(json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user",
             "content": [{"type": "input_text", "text": "/goal Finalize the specification"}]}}) + "\n")
    fh.write(newform("Finalize the specification. Follow AGENTS.md."))
    fh.write(pad * 50 + world + pad * 50)
check("a goal recorded the newer way is read, as active -- past the record that names it only by hash",
      m.goal_of_file(g), {"objective": "Finalize the specification. Follow AGENTS.md.", "status": "active"})
c = m.rollout_conv(g)
check("and it is marked in the conversation, once",
      [b for r, b in c["rows"] if r == "goal"], ["goal: AN-OLD-ONE.md · complete", "goal: Finalize the specification. Follow AGENTS.md."])
check("a tool output of another name is no goal", m._goal_of({"type": "response_item", "payload": {
    "type": "function_call_output", "name": "spawn_agent", "output": "x"}}), None)
with open(g, "a") as fh:
    fh.write(ev("paused", "LATER.md"))
check("the newest of the two forms wins", m.goal_of_file(g), {"objective": "LATER.md", "status": "paused"})
check("a /goal message a goal came of is not one asked for in vain", m.goal_state(g)[1], None)

# codex 0.180: "/goal <words>" is a message and nothing more. No goal comes
# of it, and the page must be able to say that it was asked.
umsg = lambda text, ts="2026-12-26T09:21:47Z": json.dumps({"timestamp": ts, "type": "response_item", "payload": {
    "type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}) + "\n"
with open(g, "w") as fh:
    fh.write(umsg("/goal Demonstrate or falsify closed-loop autonomy.\nFreeze the planner."))
    fh.write(pad * 80)
    # The same words again, inside what a compaction keeps: far too long to be a message.
    fh.write(json.dumps({"type": "compacted", "payload": {"replacement_history": [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "/goal SOMETHING ELSE"}]}],
        "filler": "y" * (300 << 10)}}) + "\n")
    fh.write(umsg("Keep going"))
check("a /goal that codex took as a message: no goal, and what was asked",
      m.goal_state(g), (None, {"objective": "Demonstrate or falsify closed-loop autonomy.\nFreeze the planner.",
                               "t": "2026-12-26T09:21:47Z"}))
check("goal_of_file still says none", m.goal_of_file(g), None)
with open(g, "a") as fh:
    fh.write(umsg("/goal pause"))
check("/goal pause is not an asking", m.goal_state(g)[1]["objective"].startswith("Demonstrate"), True)
with open(g, "w") as fh:
    fh.write(ev("active", "STANDING.md"))
    fh.write(umsg("/goal A NEW ONE, ignored"))
check("asked after a goal that stands: both are told",
      m.goal_state(g), ({"objective": "STANDING.md", "status": "active"}, {"objective": "A NEW ONE, ignored", "t": "2026-12-26T09:21:47Z"}))
with open(g, "a") as fh:
    fh.write(newform("A NEW ONE, ignored"))
check("and once the goal is made, nothing is left asked", m.goal_state(g), ({"objective": "A NEW ONE, ignored", "status": "active"}, None))

# codex's own helper threads -- the reviewer that passes on a command, agents
# a session spawns -- are rollouts in the same folder, and the newest one
# while they work. They are never a session's conversation: the web view
# filled with "APPROVAL REQUEST ... Planned action JSON".
hd = Path(tempfile.mkdtemp())
m.CODEX_DIR = hd
m._CODEX_CWD.clear(); m._CODEX_HELPER.clear()
meta = lambda **kw: json.dumps({"type": "session_meta", "payload": dict({"cwd": "/w/proj"}, **kw)}) + "\n"
(hd / "rollout-main.jsonl").write_text(meta(source="vscode", thread_source="user"))
(hd / "rollout-guardian.jsonl").write_text(meta(source={"subagent": {"other": "guardian"}}, thread_source="guardian_review"))
(hd / "rollout-spawned.jsonl").write_text(meta(source={"subagent": {"other": "worker"}}))
(hd / "rollout-side.jsonl").write_text(meta(source="vscode", thread_source="tui_side_chat"))
old = time.time() - 300
os.utime(hd / "rollout-main.jsonl", (old, old))        # the helpers were written since
check("a folder's rollouts leave out codex's reviewer and the agents it spawns",
      sorted(x["file"] for x in m.codex_files(40)), ["rollout-main.jsonl", "rollout-side.jsonl"])
check("so the newest of the folder is the session's own thread, not the reviewer's",
      max((x for x in m.codex_files(40) if x["file"] != "rollout-side.jsonl"), key=lambda x: x["mt"])["file"], "rollout-main.jsonl")
check("asked for, they are listed", len(m.codex_files(40, helpers=True)), 4)
check("and the limit counts what is listed, not what was passed over", len(m.codex_files(2)), 2)
shutil.rmtree(hd)

# codex 0.180's persistent mode -- what its "/goal" switches -- is the effort
# of the thread's last settings record. Nothing else says it is on.
sett = lambda effort: json.dumps({"type": "event_msg", "payload": {"type": "thread_settings_applied",
    "thread_settings": {"model": "m", "reasoning_effort": effort}}}) + "\n"
with open(g, "w") as fh:
    fh.write(umsg("hello"))
check("no settings record: not said", m.codex_persistent(g), None)
with open(g, "a") as fh:
    fh.write(sett("xhigh") + pad * 30)
check("an ordinary effort: persistent mode is off", m.codex_persistent(g), False)
with open(g, "a") as fh:
    fh.write(sett("persistent") + pad * 3000 + umsg("Keep going"))
check("switched on in the terminal, megabytes of work ago: on", m.codex_persistent(g), True)
with open(g, "a") as fh:
    fh.write(sett("high"))
check("and off again once the settings say so", m.codex_persistent(g), False)

# Claude Code's own goal: a goal_status attachment in its transcript at each
# change -- set, judged after a turn, cleared -- as recorded from a real session.
from pathlib import Path
cg = Path(tmp) / "claude.jsonl"
gs = lambda **att: json.dumps({"type": "attachment", "timestamp": "2026-12-30T22:24:00Z", "attachment": dict({"type": "goal_status"}, **att)}) + "\n"
talk = lambda t: json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": t}]}}) + "\n"
cg.write_text(talk("hello"))
check("Claude Code: a transcript with no goal has none", m.claude_goal(cg), None)
with open(cg, "a") as fh:
    fh.write(gs(met=False, sentinel=True, condition="Ship the PLANNER") + talk("on it"))
check("a goal just set is active, with no verdict yet", m.claude_goal(cg),
      {"objective": "Ship the PLANNER", "status": "active", "reason": "", "at": "2026-12-30T22:24:00Z"})
with open(cg, "a") as fh:
    fh.write(gs(met=False, condition="Ship the PLANNER", reason="tests still fail") + pad * 3000 + talk("working"))
check("judged not yet met, megabytes of work ago: still active, with the reason", [m.claude_goal(cg)[k] for k in ("status", "reason")], ["active", "tests still fail"])
with open(cg, "a") as fh:
    # An agent that read about goals: the same words inside what it was shown, which is no record.
    fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content":
             '{"type": "attachment", "attachment": {"type": "goal_status", "met": true, "condition": "A QUOTED ONE"}}'}]}}) + "\n")
check("the words inside something an agent read are not a record", m.claude_goal(cg)["objective"], "Ship the PLANNER")
with open(cg, "a") as fh:
    fh.write(gs(met=True, condition="Ship the PLANNER", reason="all tests pass"))
check("judged met: achieved, with why", [m.claude_goal(cg)[k] for k in ("status", "reason")], ["achieved", "all tests pass"])
with open(cg, "a") as fh:
    fh.write(gs(met=False, sentinel=True, condition="A SECOND goal"))
check("a new goal replaces it", [m.claude_goal(cg)[k] for k in ("objective", "status")], ["A SECOND goal", "active"])
with open(cg, "a") as fh:
    fh.write(gs(met=True, sentinel=True, condition="A SECOND goal") + talk("stopped"))
check("cleared by its owner: no goal", m.claude_goal(cg), None)
opened.clear()
m.claude_goal(cg)
check("a transcript that has not grown is not read again", len(opened), 0)
check("a file that is not there has no goal", m.claude_goal(Path(tmp) / "nosuch.jsonl"), None)
shutil.rmtree(tmp)
print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

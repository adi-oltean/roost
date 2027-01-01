"""A codex approval prompt is recognised from the server's replay buffer.

A session sat for hours on "Yes, proceed?" with its card reading idle, because
only a page with the terminal open could say what it showed.
Run: python3 tests/ask_unit.py
"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("roost", REPO / "src" / "server.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ok = True


def check(label, good, detail=""):
    global ok
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- %s" % detail))


def out(text):
    p = b"0" + text.encode()
    return (bytes([0x82, len(p)]) if len(p) < 126
            else bytes([0x82, 126]) + len(p).to_bytes(2, "big")) + p


PROMPT = ("\x1b[2m$\x1b[0m curl --url http://localhost:8310/x\r\n"
          "\x1b[1m› 1. Yes, proceed (\x1b[1my\x1b[0m)\r\n"
          "  2. Yes, and don't ask again (\x1b[1mp\x1b[0m)\r\n"
          "  3. No, and tell Codex what to do differently (\x1b[1mesc\x1b[0m)\r\n"
          "\x1b[2mPress\x1b[22m \x1b[1menter\x1b[0m to confirm or \x1b[1mesc\x1b[0m to cancel")
m.REPLAY_BYTES = 1 << 20

m._REPLAY.clear()
m._replay_keep("t1", [out("working...\r\n")] * 5 + [out(PROMPT)])
check("a prompt at the end of the output is asking", m.replay_asking("t1"))

m._REPLAY.clear()
m._replay_keep("t2", [out(PROMPT), out("\x1b[2J\x1b[H"), out("Ran curl ... ok\r\n" * 20)])
check("answered and drawn over, it is not", not m.replay_asking("t2"))

m._REPLAY.clear()
m._replay_keep("t3", [out("1. first thing\r\n2. second thing\r\nDone.\r\n")])
check("a numbered list in ordinary output is not a prompt", not m.replay_asking("t3"))

check("a terminal nobody has watched is not asking", not m.replay_asking("nosuch"))

m._REPLAY.clear()
m._replay_keep("t4", [out("output\r\n" * 200), out(PROMPT), out("\x1b[?25h")])
check("a long session ending on the prompt is asking", m.replay_asking("t4"))

# codex's menu of choices, as its safety check drew it on a live session: a
# turn stopped, rewrites of the request offered. Not known as a question,
# every "Keep going" from the page was typed into it and chose the first.
MENU = ("\x1b[1m\u25a0 Couldn\u2019t start a new chat for this rewrite.\x1b[0m\r\n"
        "  You can choose a rewrite to start a new chat\r\n  with your earlier context:\r\n\r\n"
        "\x1b[1m\u203a 1. Review the interval's impact\x1b[0m\r\n  2. Plan a safer conversion\r\n"
        "  3. Prepare a checklist\r\n  4. Give feedback\r\n\r\n"
        "  \x1b[2menter\x1b[22m select \u00b7 \x1b[2mesc\x1b[22m back")
m._REPLAY.clear()
m._replay_keep("t5", [out("working...\r\n")] * 5 + [out(MENU)])
check("a menu of choices at the end of the output is asking", m.replay_asking("t5"))
m._REPLAY.clear()
m._replay_keep("t6", [out(MENU), out("\x1b[2J\x1b[H"), out("Reviewing the interval's impact now.\r\n" * 12)])
check("chosen from and drawn over, it is not", not m.replay_asking("t6"))
m._REPLAY.clear()
m._replay_keep("t7", [out("Use the arrow keys, then enter, to select an entry; esc goes back a page in less.\r\n" * 3)])
check("a sentence about selecting things is not a menu", not m.replay_asking("t7"))

# --- from the transcript: the last thing codex wrote is a command call with
# no output, and the file has gone quiet. Rollout lines in codex's shape.
import json
import os
import tempfile
import time

tmp = Path(tempfile.mkdtemp())
roll = tmp / "rollout.jsonl"


def rollout(*items, age=600):
    with open(roll, "w") as fh:
        for kind, t, extra in items:
            fh.write(json.dumps({"type": kind, "payload": dict({"type": t}, **extra)}) + "\n")
    old = time.time() - age
    os.utime(roll, (old, old))


helper_mt = [0.0]                # when codex's reviewer, in the same folder, last wrote
m.codex_files = lambda limit=40, helpers=False: [{"cwd": str(tmp), "mt": roll.stat().st_mtime, "file": "rollout.jsonl"}] \
    + ([{"cwd": str(tmp), "mt": helper_mt[0], "file": "rollout-guardian.jsonl"}] if helpers and helper_mt[0] else [])
m._codex_path = lambda name: roll
CMD = "cd %s && codex" % tmp

rollout(("response_item", "message", {"role": "user"}),
        ("response_item", "custom_tool_call", {"name": "exec", "input": "curl ..."}),
        ("event_msg", "token_count", {}))
check("a command call left without output, gone quiet: waiting", m.codex_awaiting(CMD))

rollout(("response_item", "custom_tool_call", {"name": "exec"}),
        ("response_item", "custom_tool_call_output", {"output": "ok"}),
        ("response_item", "message", {"role": "assistant"}),
        ("event_msg", "task_complete", {}))
check("a call that ran and a finished turn: not waiting", not m.codex_awaiting(CMD))

rollout(("response_item", "function_call", {"name": "shell"}), age=5)
check("a call written seconds ago is still running, not asking", not m.codex_awaiting(CMD))

rollout(("response_item", "message", {"role": "assistant"}))
check("an answer at the end: not waiting", not m.codex_awaiting(CMD))

# A call that says how long it will wait is waiting, not asking: codex polls
# a running command for two minutes at a time and writes nothing meanwhile.
# The page offered "Yes, run it" for it.
WAIT = ('// @exec: {"yield_time_ms": 128000}\n'
        'text(await tools.write_stdin({session_id:46481,chars:"",yield_time_ms:120000}))')
rollout(("response_item", "custom_tool_call", {"name": "exec", "input": WAIT}), age=100)
check("a call 100 s into a wait of 128 s it announced: not asking", not m.codex_awaiting(CMD))
rollout(("response_item", "custom_tool_call", {"name": "exec", "input": WAIT}), age=140)
check("nor just past it", not m.codex_awaiting(CMD))
rollout(("response_item", "custom_tool_call", {"name": "exec", "input": WAIT}), age=200)
check("well past the wait it announced, with nothing written: asking after all", m.codex_awaiting(CMD))
rollout(("response_item", "custom_tool_call", {"name": "exec", "input": "curl ..."}), age=100)
check("(control) a call that announced no wait, quiet for 100 s: asking", m.codex_awaiting(CMD))

# Working, not idle and not asking, through the two things that made a
# working session's card turn blue.
#
# A turn that began tens of megabytes ago: the marker was looked for in the
# last 512 KB only.
with open(roll, "w") as fh:
    fh.write(json.dumps({"type": "event_msg", "payload": {"type": "task_started"}}) + "\n")
    filler = json.dumps({"type": "response_item", "payload": {"type": "reasoning", "summary": "x" * 4000}}) + "\n"
    for _ in range(2600):                                   # ~10 MB of work since it began
        fh.write(filler)
quiet = time.time() - 120
os.utime(roll, (quiet, quiet))
m._TURN.clear()
check("a turn begun 10 MB ago is still open", m.codex_turn_open(roll))
check("so a session two minutes quiet in the middle of it is working, not idle", not m.codex_quiet_for(CMD))
with open(roll, "a") as fh:
    fh.write(filler * 3)
os.utime(roll, (quiet, quiet))
check("asked again after more was written, it reads only what was added", (m.codex_turn_open(roll), m._TURN[str(roll)][1]), (True, roll.stat().st_size))
with open(roll, "a") as fh:
    fh.write(json.dumps({"type": "event_msg", "payload": {"type": "task_complete"}}) + "\n")
os.utime(roll, (quiet, quiet))
check("and once the turn has ended, it is closed, and the session idle", (m.codex_turn_open(roll), m.codex_quiet_for(CMD)), (False, True))

# codex's reviewer at work: the session's own thread is silent, with a call
# as its last line, for as long as the verdict takes.
rollout(("response_item", "custom_tool_call", {"name": "exec", "input": "rm -rf build"}), age=90)
check("(control) a call with nothing after it, 90 s quiet, nobody else writing: asking", m.codex_awaiting(CMD))
helper_mt[0] = time.time() - 5
check("the same while the reviewer wrote five seconds ago: not asking", not m.codex_awaiting(CMD))
rollout(("event_msg", "task_complete", {}), age=90)
check("and a session whose helper is writing is not idle, though its own thread is quiet", not m.codex_quiet_for(CMD))
helper_mt[0] = 0.0

# In a turn, but only looking in on a job it started: its own colour on the
# card, between working and idle -- and never idle.
def turn(*items, age=5):
    rollout(("event_msg", "task_started", {}), *items, age=age)
    m._TURN.clear()


POLL = '// @exec: {"yield_time_ms": 128000}\ntext(await tools.write_stdin({session_id:46481,chars:"",yield_time_ms:120000}))'
turn(("response_item", "custom_tool_call", {"name": "exec", "input": POLL}))
check("its last call is a look at a running job: watching, and not idle", (m.codex_watching(CMD), m.codex_quiet_for(CMD)), (True, False))
turn(("response_item", "custom_tool_call", {"name": "exec", "input": POLL}),
     ("response_item", "custom_tool_call_output", {"output": "still running"}))
check("still so when the look has come back and the next is not yet made", m.codex_watching(CMD))
turn(("response_item", "custom_tool_call", {"name": "exec", "input": POLL}),
     ("response_item", "custom_tool_call_output", {"output": "done"}),
     ("response_item", "message", {"role": "assistant"}))
check("once it has said something since, it is working", not m.codex_watching(CMD))
turn(("response_item", "custom_tool_call", {"name": "exec", "input": 'text(await tools.exec_command({cmd:"make"}))'}))
check("an ordinary command just issued is working, not watching", not m.codex_watching(CMD))
turn(("response_item", "custom_tool_call", {"name": "exec", "input": 'text(await tools.exec_command({cmd:"make"}))'}), age=300)
check("an open turn with nothing written for five minutes: watching, not idle", (m.codex_watching(CMD), m.codex_quiet_for(CMD)), (True, False))
rollout(("response_item", "custom_tool_call", {"name": "exec", "input": POLL}), ("event_msg", "task_complete", {}), age=5)
m._TURN.clear()
check("a turn that has ended is not watching anything", not m.codex_watching(CMD))

# The dashboard's card for such a session, with no page having reported its
# screen: it must say waiting and show the command -- not crash, which took
# the whole dashboard down.
rollout(("response_item", "custom_tool_call", {"name": "exec",
         "input": 'text(await tools.exec_command({cmd:"curl --url http://localhost:8310/x"}))'}))
dt = tmp / ".dtach"
dt.mkdir(exist_ok=True)
(dt / "waiter.cmd").write_text(CMD)
real_home = m.Path.home
m.Path.home = classmethod(lambda cls: tmp)
m.SCREEN_SAYS.clear()
try:
    cards = m.term_entries()
except Exception as e:
    cards = [{"error": repr(e)}]
finally:
    m.Path.home = real_home
card = next((c for c in cards if c.get("name") == "term:waiter"), cards[0] if cards else {})
check("a codex waiting unwatched: the card does not crash", "error" not in card, card)
check("it reads waiting", card.get("cc"), "waiting")
check("and shows the command it is asking to run",
      "curl --url http://localhost:8310/x" in (card.get("snip") or ""), card.get("snip"))

# A Claude Code session whose turn is over while a job it started still runs:
# its own record says "shell" then (seen on a live session). That is neither
# working nor idle.
status = {"v": "busy"}
m.FOLDERS.clear()
m.FOLDERS["cl"] = tmp
m.claude_infos = lambda name, path: [{"status": status["v"], "statusUpdatedAt": 0}] if status["v"] else []
m.pending_ask = lambda *a, **k: None
m.fold_waits = lambda: None
m.state_of = lambda n: "claude"
m.ensure_claude_term = lambda n: ""
page = "cl" + m.SUFFIX


def claude(s):
    status["v"] = s
    a = m.session_ask(page)
    try:
        card = next(c for c in m.status_all() if c["name"] == "cl").get("cc")
    except Exception as e:
        card = repr(e)
    return a["state"], bool(a.get("watching")), card


check("a Claude Code session in a turn is working", claude("busy"), ("working", False, "busy"))
check("its turn over with a job of its own still running: waiting on that job, on the page and on the card",
      claude("shell"), ("working", True, "watching"))
check("at its prompt with nothing running: idle", claude("idle"), ("idle", False, "idle"))
check("stopped on a question: waiting for its owner", claude("waiting"), ("waiting", False, "waiting"))

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

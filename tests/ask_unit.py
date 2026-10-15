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


m.codex_files = lambda limit=40: [{"cwd": str(tmp), "mt": roll.stat().st_mtime, "file": "rollout.jsonl"}]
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

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

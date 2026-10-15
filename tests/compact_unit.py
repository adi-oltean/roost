"""A codex that has gone quiet in the middle of a turn is working, not idle.

Compacting, codex writes nothing to its transcript for minutes -- 3m 39s on
alpha -- and its card and web view said "idle" the whole time, because idle
was "the transcript has not changed for 40 seconds". The transcript does say
the turn is open: task_started with no task_complete after it.
Run: python3 tests/compact_unit.py
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# A HOME of its own: the server reads ~/.dtach and ~/.codex from it, and a
# definition written into the real one would be a card on the live dashboard.
tmp = Path(tempfile.mkdtemp())
os.environ["HOME"] = str(tmp)
(tmp / ".dtach").mkdir()
spec = importlib.util.spec_from_file_location("roost", REPO / "src" / "server.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
ok = True


def check(label, got, want):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


work = tmp / "work"
work.mkdir()
day = m.CODEX_DIR / "2026" / "10" / "13"
day.mkdir(parents=True)
roll = day / "rollout-2026-10-13T00-00-00-0000-compact.jsonl"
cmd = "export ROOST_NAME=cx; cd %s && codex" % work
(tmp / ".dtach" / "compactprobe.cmd").write_text(cmd)


def write(lines, age):
    roll.write_text("".join(json.dumps(x) + "\n" for x in lines))
    t = time.time() - age
    os.utime(roll, (t, t))


meta = {"type": "session_meta", "payload": {"cwd": str(work.resolve())}}
ev = lambda t: {"type": "event_msg", "payload": {"type": t}}
call_out = {"type": "response_item", "payload": {"type": "custom_tool_call_output", "output": "ok"}}

write([meta, ev("task_started"), call_out, ev("token_count")], 300)
check("quiet 5 minutes mid-turn (compacting): working", m.codex_quiet_for(cmd), False)
m.codex_pending = lambda c: None
m.screen_says = lambda n: None
m.replay_asking = lambda n: False
check("and the web view says working, not idle", m.session_ask("compactprobe")["state"], "working")
write([meta, ev("task_started"), call_out, ev("task_complete")], 300)
check("quiet 5 minutes after the turn ended: idle", m.codex_quiet_for(cmd), True)
check("and the web view says idle", m.session_ask("compactprobe")["state"], "idle")
write([meta, ev("task_started"), call_out, ev("turn_aborted")], 300)
check("quiet after an interrupted turn: idle", m.codex_quiet_for(cmd), True)
write([meta, ev("task_started"), call_out], 2 * 3600)
check("an open turn silent for two hours died with its codex: idle", m.codex_quiet_for(cmd), True)
write([meta, ev("task_started"), call_out], 5)
check("writing just now: working", m.codex_quiet_for(cmd), False)
shutil.rmtree(tmp)
print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

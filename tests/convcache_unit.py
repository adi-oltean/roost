"""The parsed conversation is kept across a restart.

It lived in memory only: every restart threw it away, every open page asked
for its own at once, and 880 MB of transcripts were parsed again on one core
-- a minute of 20-second page loads. Kept on disk, a start reads the copy and
parses only what was appended since.
Run: python3 tests/convcache_unit.py
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("roost", REPO / "src" / "server.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
ok = True


def check(label, got, want=True):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


tmp = Path(tempfile.mkdtemp(prefix="roost-conv-")).resolve()
m.CONV_DIR = tmp / "conv"
m.CODEX_DIR = tmp / "codex"
m.CLAUDE_PROJECTS = tmp / "projects"
(m.CODEX_DIR / "2026").mkdir(parents=True)
(m.CLAUDE_PROJECTS / "p").mkdir(parents=True)

# Count the transcript lines the parser is handed: that is the work.
parsed = [0]
real = m._jobj


def counting(line):
    parsed[0] += 1
    return real(line)


m._jobj = counting
restart = lambda: m._ROLL.clear()          # what a restart does to the memory


def msg(role, text, ts):
    return json.dumps({"timestamp": ts, "type": "response_item", "payload": {
        "type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}}) + "\n"


f = m.CODEX_DIR / "2026" / "rollout-2026-12-26T00-00-00-aaaa.jsonl"
tool = json.dumps({"type": "response_item", "payload": {"type": "function_call", "name": "exec", "arguments": "x" * 2000}}) + "\n"
goal = json.dumps({"type": "event_msg", "payload": {"type": "thread_goal_updated",
                                                    "goal": {"objective": "SHIP.md", "status": "active"}}}) + "\n"
with open(f, "w") as fh:
    fh.write(json.dumps({"type": "session_meta", "payload": {"cwd": str(tmp)}}) + "\n")
    for i in range(300):
        fh.write(msg("user", "question %d" % i, "2026-12-26T00:%02d:00Z" % (i % 60)))
        fh.write(tool * 3)
        fh.write(msg("assistant", "answer %d with **markdown** and a `path/x.py`" % i, "2026-12-26T00:%02d:30Z" % (i % 60)))
    fh.write(goal)

first = m.rollout_conv(f)
want = {k: list(first[k]) for k in ("rows", "ts", "kinds", "ess")}
want["hidden"], lines = first["hidden"], parsed[0]
check("(the transcript is read once: %d lines)" % lines, lines > 1500 and len(want["rows"]) == 601)
m.conv_save_all()
check("the conversation is kept on disk, privately",
      [oct(p.stat().st_mode & 0o777) for p in m.CONV_DIR.glob("*.jsonl")], ["0o600"])

restart()
parsed[0] = 0
again = m.rollout_conv(f)
check("after a restart it is the same conversation: rows, times, kinds, what is essential, what is hidden",
      ({k: list(again[k]) for k in ("rows", "ts", "kinds", "ess")}, again["hidden"]),
      ({k: want[k] for k in ("rows", "ts", "kinds", "ess")}, want["hidden"]))
check("and not one line of the transcript was parsed for it", parsed[0], 0)
check("its goal is still known", again.get("goal"), {"objective": "SHIP.md", "status": "active"})

# What was appended while the server was down is read, and only that.
with open(f, "a") as fh:
    fh.write(msg("user", "one more", "2026-12-26T01:00:00Z") + tool + msg("assistant", "the last word", "2026-12-26T01:00:05Z"))
restart()
parsed[0] = 0
grown = m.rollout_conv(f)
check("what was written while it was down is read", [r[1] for r in grown["rows"][-2:]], ["one more", "the last word"])
check("and only that: three lines", parsed[0], 3)
check("with nothing before it lost or doubled", (len(grown["rows"]), grown["rows"][:601] == want["rows"]), (603, True))

# Kept up by appending, not by writing it all again.
m.conv_save_all()
size0 = sum(p.stat().st_size for p in m.CONV_DIR.glob("*.jsonl"))
with open(f, "a") as fh:
    fh.write(msg("user", "and another", "2026-12-26T01:01:00Z"))
m.rollout_conv(f)
m.conv_save_all()
size1 = sum(p.stat().st_size for p in m.CONV_DIR.glob("*.jsonl"))
check("a save adds what is new to the copy (%d bytes), it does not rewrite it" % (size1 - size0), 0 < size1 - size0 < 400)
check("a save with nothing new writes nothing", (m.conv_save_all(), sum(p.stat().st_size for p in m.CONV_DIR.glob("*.jsonl"))), (None, size1))

# A copy cut short -- the server killed while writing -- is good up to its last mark.
cf = next(m.CONV_DIR.glob("*.jsonl"))
whole = cf.read_bytes()
cf.write_bytes(whole[:-30])
restart()
parsed[0] = 0
cut = m.rollout_conv(f)
check("a copy cut short mid-line is used up to its last whole save, and the rest read from the transcript",
      (len(cut["rows"]), cut["rows"][-1][1], 0 < parsed[0] <= 4), (604, "and another", True))
cf.write_bytes(b"{not json\n" + whole)
restart()
parsed[0] = 0
check("a copy that is not one is ignored: the transcript is read whole",
      (len(m.rollout_conv(f)["rows"]), parsed[0] > 1500), (604, True))

# Not this file, or not this code: read again.
m.conv_save_all()
g = f.with_name("moved.tmp")
shutil.copy(f, g)
os.replace(g, f)                           # the same path, another file
restart()
parsed[0] = 0
m.rollout_conv(f)
check("the same path holding another file is read whole", parsed[0] > 1500)
m.conv_save_all()
m._CONV_V[:] = ["a-different-parser"]
restart()
parsed[0] = 0
m.rollout_conv(f)
check("and so is everything once the code that reads transcripts has changed", parsed[0] > 1500)

# A Claude transcript the same.
SID = "11111111-2222-3333-4444-555555555555"
cl = m.CLAUDE_PROJECTS / "p" / (SID + ".jsonl")
cl.write_text("".join(json.dumps(x) + "\n" for x in (
    [{"type": "user", "timestamp": "2026-12-26T00:00:00Z", "cwd": str(tmp), "message": {"role": "user", "content": "hello %d" % i}}
     for i in range(50)]
    + [{"type": "assistant", "timestamp": "2026-12-26T00:00:01Z", "cwd": str(tmp),
        "message": {"role": "assistant", "content": [{"type": "text", "text": "hi"}, {"type": "tool_use", "name": "Bash", "input": {}}]}}])))
a = m.rollout_conv(cl)
keep = (list(a["rows"]), list(a["ts"]), a["hidden"])
m.conv_save_all()
restart()
parsed[0] = 0
b = m.rollout_conv(cl)
check("a Claude conversation comes back the same, unparsed", ((list(b["rows"]), list(b["ts"]), b["hidden"]), parsed[0]), (keep, 0))

shutil.rmtree(tmp)
print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

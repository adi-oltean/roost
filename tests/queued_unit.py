"""Messages Claude Code took while it was working must show as the user's.

They are recorded as attachments of type queued_command, not as user
records, and the readers used to drop them. Fixture lines in the exact shapes
found in real transcripts, through both readers; plus a check against this
machine's own transcripts when they are there: every message a person typed
while the agent was busy must come out as a user row.

Run: python3 tests/queued_unit.py
"""
import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("roost", REPO / "src" / "server.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ok = True


def check(label, got, want):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label,
                           "" if good else "  -- got %r want %r" % (got, want)))


def att(prompt, mode="prompt", origin=None):
    a = {"type": "queued_command", "prompt": prompt, "commandMode": mode}
    if origin is not None:
        a["origin"] = origin
    return {"type": "attachment", "attachment": a}


HUMAN = {"kind": "human"}
lines = [
    {"type": "user", "message": {"role": "user", "content": "typed while idle"}},
    att("typed while it was busy", origin=HUMAN),
    att([{"type": "image", "source": {}}, {"type": "text", "text": "and this"}], origin=HUMAN),
    att("<task-notification>\n<task-id>x</task-id>", mode="task-notification"),
    att('<cross-session-message from="uds:x">hi</cross-session-message>',
        origin={"kind": "peer", "from": "uds:x"}),
    att("an old one, no origin"),
    att("<agent-message from=\"a1\">done</agent-message>"),
    {"type": "queue-operation", "operation": "enqueue", "content": "typed while it was busy"},
]

rows, hidden = [], 0
for o in lines:
    hidden = m._claude_rows(o, rows, hidden)
check("conversation view: every typed message is a user row",
      [r for r in rows if r[0] == "user"],
      [("user", "typed while idle"), ("user", "typed while it was busy"),
       ("user", "[image]\nand this"), ("user", "an old one, no origin")])
check("notices, peers and hand-backs are not shown as typed", hidden, 3)
check("the queue bookkeeping adds nothing", len(rows), 4)

full = []
for o in lines:
    m._claude_full(o, full)
check("tool-call view: the same user rows",
      [r[1] for r in full if r[0] == "user"],
      ["typed while idle", "typed while it was busy", "[image]\nand this",
       "an old one, no origin"])
check("and the rest as machinery", sum(1 for r in full if r[0] == "env"), 3)

# The real thing, where it exists: every human-typed queued prompt in this
# machine's newest transcripts comes out of the reader as a user row.
proj = Path.home() / ".claude" / "projects"
files = sorted(proj.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime)[-5:] if proj.is_dir() else []
want = got = 0
for f in files:
    rr, h = [], 0
    typed = []
    for line in f.read_text(errors="replace").splitlines():
        try:
            o = json.loads(line)
        except ValueError:
            continue
        q = m._queued(o)
        if q and q[0] == "user":
            typed.append(q[1])
        h = m._claude_rows(o, rr, h)
    users = {r[1] for r in rr if r[0] == "user"}
    want += len(typed)
    got += sum(1 for t in typed if (m.strip_injected(t) or t) in users)
if files:
    check("on this machine's transcripts, every message typed mid-turn is shown (%d)" % want,
          got, want)

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

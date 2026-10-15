"""roost-guard refuses a bad-form command every time, with the note -- it
never turns into a question for a person.

It used to escalate to "ask" after three refusals in ten minutes, so a
session that kept trying the same shape ended up waiting on someone to
answer "no" by hand. Run: python3 tests/guard_unit.py
"""
import importlib.machinery
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_loader("guard", importlib.machinery.SourceFileLoader(
    "guard", str(REPO / "src" / "roost-guard")))
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
g.LOG = Path(tempfile.mkdtemp()) / "guard.jsonl"
ok = True


def check(label, got, want):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


policy = g.load_policy()
policy.update({"off": []})
decisions, reasons = [], []
for i in range(6):
    d, rule, reason = g.decide("grep -n x notes.md", "sess-1", policy)
    g.log({"at": __import__("time").time(), "session": "sess-1", "rule": rule, "decision": d})
    decisions.append(d)
    reasons.append(reason)
check("six bad-form commands in a row: six refusals, no question", decisions, ["deny"] * 6)
check("each carries the note", all("tmp/ro" in r and "Are the instructions not clear?" in r for r in reasons), True)
check("and the count, from the second on", "refusal 2 of this kind" in reasons[1], True)
d, rule, reason = g.decide("git push --force origin main", "sess-1", policy)
check("a destructive command still goes to a person", d, "ask")
policy["escalate_after"] = 3
d, _, _ = g.decide("grep -n x notes.md", "sess-1", policy)
check("the old escalation only where a policy asks for it", d, "ask")
print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

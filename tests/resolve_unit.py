"""A session picked by its name is reached, whatever another is called.

"Forward to…" in the web view lists sessions by name. Choosing alphacc2
answered: 'alphacc2' is ambiguous: claude:alphacc2, claude:omega2. The
second had been given the first one's name as its alias -- an alias was
"the first live Claude record whose cwd is this card's folder", and the
first card's agent had changed directory into that folder.
Run: python3 tests/resolve_unit.py
"""
import importlib.machinery
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_loader("ccmsg", importlib.machinery.SourceFileLoader(
    "ccmsg", str(REPO / "src" / "ccmsg")))
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)
ok = True


def check(label, got, want):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


def resolve(want, targets):
    c.targets = lambda: targets
    hit, err = c.resolve(want)
    return ("%s:%s" % (hit[0], hit[1])) if hit else ("refused: " + err.split(":")[0])


A = ("claude", "alphacc2", "", "dtach")
B = ("claude", "omega2", "alphacc2", "dtach")       # the other one's name, as an alias
check("a name reaches the session of that name, not one that has it as an alias",
      resolve("alphacc2", [A, B]), "claude:alphacc2")
check("an alias still reaches its session when no session has that name",
      resolve("alphacc2", [B]), "claude:omega2")
check("an alias two sessions share is still refused",
      resolve("notes", [("claude", "a2", "notes", "dtach"), ("claude", "b2", "notes", "dtach")]),
      "refused: 'notes' is ambiguous")
check("a name a Claude card and a codex terminal share is still refused",
      resolve("fw", [("claude", "fw", "", "dtach"), ("codex", "fw", "", "dtach")]),
      "refused: 'fw' is ambiguous")
check("and reached with its kind in front",
      resolve("codex:fw", [("claude", "fw", "", "dtach"), ("codex", "fw", "", "dtach")]), "codex:fw")
check("a name nobody has is refused", resolve("nobody", [A, B]), "refused: no session called 'nobody'")

# Where an alias comes from: the record of a process in the session's own
# tree, never another session's record that names the same folder.
# A record counts only for a live process, so the two here are this test and
# its parent: one "in the session", one somebody else's in the same folder.
import os
mine, other = os.getpid(), os.getppid()
recs = Path(tempfile.mkdtemp(prefix="roost-alias-"))
(recs / ("%d.json" % other)).write_text(json.dumps(
    {"pid": other, "name": "alphacc2", "cwd": "/w/omega", "sessionId": "s1"}))
(recs / ("%d.json" % mine)).write_text(json.dumps(
    {"pid": mine, "name": "omega", "cwd": "/w/omega", "sessionId": "s2"}))
alias = getattr(c, "_alias_from", lambda pids, d: "<no _alias_from>")
check("an alias is the name in the record of the session's own process",
      alias({str(mine), "1"}, recs), "omega")
check("a session whose processes have no record has no alias, whatever folder others are in",
      alias({"1"}, recs), "")

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

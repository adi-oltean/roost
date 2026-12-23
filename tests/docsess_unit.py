"""A note on a file is offered to the session that wrote it.

The file viewer has no session of its own, so a note made there needs one to
go to. Its folder says which when one session works there; where two share a
folder only roost-watch's log of who wrote what can tell them apart -- and a
line in that log is believed only from a call that finished, in the folder
its session runs in.
Run: python3 tests/docsess_unit.py
"""
import importlib.util
import json
import os
import tempfile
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
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r" % (got,)))


home = Path(tempfile.mkdtemp(prefix="roost-docsess-")).resolve()
os.environ["HOME"] = str(home)
(home / ".dtach").mkdir()
(home / ".roost").mkdir()
m.FOLDERS = {}
m.EVENTS = home / ".roost" / "events.jsonl"
DIRS = {"alpha": "a", "one": "shared", "two": "shared", "deep": "shared/deep", "gone": "gone"}
for n, d in DIRS.items():
    (home / d).mkdir(parents=True, exist_ok=True)
    (home / ".dtach" / (n + ".cmd")).write_text(
        "export ROOST_NAME=%s; cd %s && codex\n" % (n, home / d))
# Everything but "gone" has an agent in front.
m.ccmsg.targets = lambda: [("codex", n, "", "dtach") for n in DIRS if n != "gone"]


def ev(event, name, cwd, *files):
    with m.EVENTS.open("a") as fh:
        fh.write(json.dumps({"at": 1, "event": event, "tool": "Write", "name": name,
                             "cwd": str(home / cwd),
                             "files": [str(home / f) for f in files]}) + "\n")


def ask(rel):
    r = m.doc_sessions(home / rel)
    return (r["default"], r["why"], r["here"])


m.EVENTS.write_text("")
check("alone in its folder: that session, for its folder",
      ask("a/x.md"), ("alpha", "its folder", ["alpha"]))
check("two in one folder: both offered",
      ask("shared/x.md"), ("one", "its folder", ["one", "two"]))
check("the innermost folder's session, not its parent's",
      ask("shared/deep/x.md"), ("deep", "its folder", ["deep"]))
check("a file in nobody's folder: none", ask("elsewhere.md"), ("", "", []))
check("a stopped session is not offered", ask("gone/x.md"), ("", "", []))

ev("PostToolUse", "two", "shared", "shared/x.md")
check("the one that wrote it wins over the folder's first",
      ask("shared/x.md"), ("two", "wrote this file", ["one", "two"]))
check("(control) another file there still goes by folder",
      ask("shared/other.md"), ("one", "its folder", ["one", "two"]))

ev("PreToolUse", "one", "shared", "shared/x.md")
check("an edit that only started -- refused -- wrote nothing",
      ask("shared/x.md")[0], "two")
ev("PostToolUse", "one", "shared", "shared/x.md")
check("the last writer, not the first", ask("shared/x.md")[0], "one")

# codex's shared app-server: a line under alpha's name from another folder.
ev("PostToolUse", "alpha", "shared", "shared/y.md")
check("a name logged from a folder that is not its own is not believed",
      ask("shared/y.md"), ("one", "its folder", ["one", "two"]))

ev("PostToolUse", "alpha", "a", "shared/z.md")
check("written from outside the folder: the writer, and the folder's as choices",
      ask("shared/z.md"), ("alpha", "wrote this file", ["one", "two"]))

ev("PostToolUse", "gone", "gone", "a/w.md")
check("written by a session since stopped: back to the folder",
      ask("a/w.md"), ("alpha", "its folder", ["alpha"]))

ev("PostToolUse", "two", "shared", "shared/x.md.bak")
check("a longer path that starts the same is another file",
      ask("shared/x.md")[0], "one")

print("PASS" if ok else "FAIL")
raise SystemExit(0 if ok else 1)

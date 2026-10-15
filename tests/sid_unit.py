"""A session's page shows its own conversation, not one logged under its name.

codex runs every session's hooks in one shared app-server, which carries
the ROOST_NAME of whichever session started it: a second session's events
were logged under the first one's name, and the first one's page opened the
second one's conversation.
Run: python3 tests/sid_unit.py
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
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r" % got))


home = Path(tempfile.mkdtemp(prefix="roost-sid-"))
os.environ["HOME"] = str(home)
(home / ".dtach").mkdir()
(home / ".roost").mkdir()
for n in ("first", "second"):
    (home / n).mkdir()
    (home / ".dtach" / (n + ".cmd")).write_text(
        "export ROOST_NAME=%s; cd %s && codex\n" % (n, home / n))
ev = [
    {"at": 1, "event": "SessionStart", "session": "sid-first", "cwd": str(home / "first"), "name": "first"},
    {"at": 2, "event": "SessionStart", "session": "sid-second", "cwd": str(home / "second"), "name": "second"},
    # The shared app-server, started by "first", running "second"'s hooks.
    {"at": 3, "event": "PreToolUse", "session": "sid-second", "cwd": str(home / "second"), "name": "first"},
]
(home / ".roost" / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ev))

check("the session that started the shared server keeps its own", m.session_id_for("first"), "sid-first")
check("the other keeps its own too", m.session_id_for("second"), "sid-second")
check("a name with no session finds none", m.session_id_for("third"), "")
print("PASS" if ok else "FAIL")
raise SystemExit(0 if ok else 1)

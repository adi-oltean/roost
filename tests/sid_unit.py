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
DTACH = str(Path.home() / ".local/bin/dtach")     # before HOME moves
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

# After a reboot: delta's last event was its old conversation's
# SessionEnd, and its page showed that conversation instead of the new one.
for n in ("ended", "rebooted"):
    (home / n).mkdir()
    (home / ".dtach" / (n + ".cmd")).write_text(
        "export ROOST_NAME=%s; cd %s && codex\n" % (n, home / n))
with (home / ".roost" / "events.jsonl").open("a") as fh:
    for e in [
        {"at": 10, "event": "PreToolUse", "session": "sid-old", "cwd": str(home / "ended"), "name": "ended"},
        {"at": 11, "event": "SessionEnd", "session": "sid-old", "cwd": str(home / "ended"), "name": "ended"},
        {"at": 12, "event": "PreToolUse", "session": "sid-before", "cwd": str(home / "rebooted"), "name": "rebooted"},
    ]:
        fh.write(json.dumps(e) + "\n")
check("an ended session is not the current one", m.session_id_for("ended"), "")
check("(control) with no process running, the last event stands", m.session_id_for("rebooted"), "sid-before")

# The same name, now running under a dtach started after that event.
import subprocess
import time
sock = home / ".dtach" / "rebooted"
t0 = time.time()
subprocess.run([DTACH, "-n", str(sock), "sleep", "60"], check=True)
try:
    check("a running dtach's start time is read from its process",
          abs(m._dtach_started("rebooted") - t0) < 3, True)
    check("none for a name with no process", m._dtach_started("ended"), 0)
    check("an event from before the process started is not this session's",
          m.session_id_for("rebooted"), "")
    with (home / ".roost" / "events.jsonl").open("a") as fh:
        fh.write(json.dumps({"at": time.time(), "event": "PreToolUse", "session": "sid-now",
                             "cwd": str(home / "rebooted"), "name": "rebooted"}) + "\n")
    check("one from after it is", m.session_id_for("rebooted"), "sid-now")
finally:
    # Ending the program ends the dtach session and removes its socket.
    subprocess.run([DTACH, "-p", str(sock)], input=b"\x03", check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print("PASS" if ok else "FAIL")
raise SystemExit(0 if ok else 1)

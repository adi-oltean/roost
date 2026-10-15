"""running_save(): the record scripts/restart.sh revives from after a reboot.

Running Claude cards and codex terminals, never a stopped one; and nothing
written in the first minutes after a start, which is the reboot itself --
writing then would replace the record of before with an empty one.
Run: python3 tests/running_unit.py
"""
import importlib.util
import json
import os
import sys
import tempfile
import time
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
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


d = Path(tempfile.mkdtemp(prefix="roost-running-"))
m.RUNNING_FILE = d / "running.json"
m.status_all = lambda: [
    {"name": "alpha", "kind": "claude", "state": "claude"},
    {"name": "beta", "kind": "claude", "state": "dead"},
    {"name": "gamma", "kind": "claude", "state": "shell"},
    {"name": "term:cxa", "kind": "codex", "state": "running"},
    {"name": "term:cxb", "kind": "codex", "state": "stopped"},
]
m._STARTED_AT = time.time()
m.running_save()
check("nothing written just after a start (the reboot itself)", m.RUNNING_FILE.exists(), False)
m._STARTED_AT = time.time() - m.RUNNING_QUIET_S - 1
m.running_save()
rec = json.loads(m.RUNNING_FILE.read_text())
check("running Claude cards, a stopped one left out", rec["cards"], ["alpha", "gamma"])
check("running codex terminals, by their own name", rec["terms"], ["cxa"])
check("private", oct(m.RUNNING_FILE.stat().st_mode & 0o777), "0o600")
print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

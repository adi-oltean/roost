"""The time sessions spend waiting on a person: a wait opens on the first
sample that sees it, closes on the first that does not, is written privately
with what it was waiting on, and adds up.
Run: python3 tests/waited_unit.py   (tests/say_e2e.py drives it on a real server)
"""
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("roost", REPO / "src" / "server.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.WAITED = Path(tempfile.mkdtemp()) / "waited.jsonl"
m._WAITING.clear()
ok = True


def check(label, got, want):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


T0 = 1_000_000.0
# First seen as a description of the screen, then as the command: the
# command is what is kept.
m.wait_tick(T0 - 100, {"gc": ("codex", "codex is asking a question in the terminal", False)})
m.wait_tick(T0 - 90, {"gc": ("codex", "curl --url http://y", True)})
ended = m.wait_tick(T0 - 80, {})
check("the command, once known, replaces the description", ended[0]["what"], "curl --url http://y")
m.WAITED.unlink()
m.wait_tick(T0, {"alpha": ("codex", "curl --url http://x"), "gamma": ("claude", "")})
m.wait_tick(T0 + 15, {"alpha": ("codex", "curl --url http://x"), "gamma": ("claude", "rm -rf build")})
ended = m.wait_tick(T0 + 600, {"gamma": ("claude", "rm -rf build")})
check("a wait closes when its session stops waiting", [(e["name"], e["secs"]) for e in ended], [("alpha", 600.0)])
check("with what it waited on", ended[0]["what"], "curl --url http://x")
ended = m.wait_tick(T0 + 3600, {})
check("the other closes later, with what it learned on the way", (ended[0]["name"], ended[0]["secs"], ended[0]["what"]),
      ("gamma", 3600.0, "rm -rf build"))
check("written to a private file, one line each", (oct(m.WAITED.stat().st_mode & 0o777), len(m.WAITED.read_text().splitlines())),
      ("0o600", 2))
m.wait_tick(T0 + 4000, {"beta": ("codex", "")})
real_time = m.time.time
m.time.time = lambda: T0 + 4300
t = m.waited_totals(T0 - 1)
m.time.time = real_time
check("totals: both ended waits plus the one still open", (t["total"], t["by"]), (600 + 3600 + 300, {"gamma": 3600, "alpha": 600, "beta": 300}))
t = m.waited_totals(T0 + 3000)
check("a wait that began before the window counts from the window", t["by"].get("gamma"), 600)
# A Claude and a codex in one folder: the Claude's pending command is its
# own, not the codex's call open in the same folder.
now = real_time()
m.agent_events = lambda limit=600: [
    {"event": "PreToolUse", "cwd": "/w", "session": "codex-1", "id": "a", "cmd": "*** Begin Patch", "at": now - 30},
    {"event": "PreToolUse", "cwd": "/w", "session": "claude-1", "id": "b", "cmd": "python3 -I -c x", "at": now - 20}]
check("by session, the Claude's own command", (m.pending_ask("/w", session="claude-1") or [""])[0], "python3 -I -c x")
check("by folder alone, the older call wins -- the mislabel", (m.pending_ask("/w") or [""])[0], "*** Begin Patch")
print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

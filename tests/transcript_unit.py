"""transcript_for(): which conversation a session's web view shows.

A Claude session reached through a tmux viewer session --
"tmux new-session -A -s <card>-web -t <card>" -- had no web view at all: the
transcript table had the claude under the viewer's name (-s), and the page
asked only by the group's (-t).
Run: python3 tests/transcript_unit.py
"""
import importlib.util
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
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


# Nothing found by evidence, by id or by folder: only the tmux table answers.
m.session_id_for = lambda name: ""
m.codex_files = lambda limit=40: []
m.claude_files = lambda limit=40: []
VIEWER = "export ROOST_NAME=demo2; tmux new-session -A -s demo-web -t demo \\; set-option mouse on"

m.claude_sid_by_tmux = lambda: {"demo-web": "claude:aaaa"}
check("found under the viewer's name (-s)", m.transcript_for("demo2", VIEWER), "codex?file=claude:aaaa")
m.claude_sid_by_tmux = lambda: {"demo": "claude:bbbb"}
check("found under the group's name (-t)", m.transcript_for("demo2", VIEWER), "codex?file=claude:bbbb")
m.claude_sid_by_tmux = lambda: {"other": "claude:cccc"}
check("another session's is not taken", m.transcript_for("demo2", VIEWER), "")
print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

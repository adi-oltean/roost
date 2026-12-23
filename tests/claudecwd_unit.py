"""A file an answer names is a link in the web view, as it is in the terminal.

A bare name is resolved against the conversation's folder. That folder came
from Claude Code's per-PID session records, and one conversation has several
-- a record for every process it ever ran in -- which disagree: a
conversation resumed in a worktree still had a record naming the folder it
began in. The web view resolved `NOTES.md` there, found nothing, and showed
it as plain code; the terminal tab, which goes by the session's definition,
linked it.
Run: python3 tests/claudecwd_unit.py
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
ok = True


def check(label, got, want):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


tmp = Path(tempfile.mkdtemp(prefix="roost-ccwd-")).resolve()
began, now = tmp / "began", tmp / "worktree"
for d in (began, now):
    d.mkdir()
(now / "NOTES.md").write_text("# notes\n")
m.CLAUDE_PROJECTS = tmp / "projects"
m.CLAUDE_SESSIONS = tmp / "sessions"
(m.CLAUDE_PROJECTS / "p").mkdir(parents=True)
m.CLAUDE_SESSIONS.mkdir()
m.FILE_ROOTS = [(tmp, False)]
SID = "11111111-2222-3333-4444-555555555555"
conv = m.CLAUDE_PROJECTS / "p" / (SID + ".jsonl")
lines = [
    {"type": "user", "timestamp": "2026-10-04T12:00:00Z", "cwd": str(began),
     "message": {"role": "user", "content": "where are the notes?"}},
    # Resumed in the worktree: every line since says so.
    {"type": "assistant", "timestamp": "2026-10-05T09:00:00Z", "cwd": str(now),
     "message": {"role": "assistant", "content": [{"type": "text", "text": "They are in `NOTES.md`, ready to read."}]}},
    # A tool result quoting somebody else's JSON is not this conversation's folder.
    {"type": "user", "timestamp": "2026-10-05T09:00:05Z", "cwd": str(now),
     "message": {"role": "user", "content": [{"type": "tool_result",
                                              "content": json.dumps({"cwd": "/somewhere/else"})}]}},
]
conv.write_text("".join(json.dumps(x) + "\n" for x in lines))
# Two records for the one conversation; the one a listing meets first names
# the folder it began in.
for pid, cwd in (("100", began), ("200", now)):
    (m.CLAUDE_SESSIONS / (pid + ".json")).write_text(json.dumps(
        {"pid": int(pid), "sessionId": SID, "cwd": str(cwd), "status": "idle"}))

check("the conversation's folder is the one its latest lines were written in",
      getattr(m, "claude_cwd", lambda p: "")(conv), str(now))
index = m.claude_files(60)
idx = [x for x in index if x["file"] == "claude:" + SID]
base = getattr(m, "transcript_base", lambda w, f, i: next((x["cwd"] for x in i if x["file"] == w), ""))(
    "claude:" + SID, conv, index)
check("and that is the folder the web view resolves names against, whichever record comes first",
      base, str(now))
# How a card with no id in its definition finds its conversation is by the
# folder it was started in: that must not move when the agent does, or a
# session that has changed directory loses its web view (tests/web_perf.sh
# caught exactly this).
check("the listing still files the conversation under a folder a record names",
      [x["cwd"] in (str(began), str(now)) for x in idx], [True])
(m.CLAUDE_SESSIONS / "200.json").unlink()
check("under the one it began in, when that is the only record",
      [x["cwd"] for x in m.claude_files(60) if x["file"] == "claude:" + SID], [str(began)])
html, _ = m.codex_html(conv, 10, 0, None, True, base, True)
check("so a file the answer names is a link to that file",
      'href="file?path=' in html and "NOTES.md" in html and ("worktree%2FNOTES.md" in html), True)
html, _ = m.codex_html(conv, 10, 0, None, True, str(began), True)
check("(control) against the folder it began in, it is not",
      "worktree%2FNOTES.md" in html, False)

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

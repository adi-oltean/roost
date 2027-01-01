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

# A Claude card never shows a codex conversation: a Claude fork of a codex
# session, before its first message, showed the codex one as its own.
m.claude_sid_by_tmux = lambda: {}
m.codex_files = lambda limit=40: [{"file": "rollout-x-codex.jsonl", "cwd": "/w/sim"}]
FORK = "export ROOST_NAME=simcc2; cd /w/sim && claude --continue --autocompact 1m || claude --model opus --autocompact 1m"
check("a Claude fork of a codex session shows no codex conversation", m.transcript_for("simcc2", FORK), "")
check("the codex session itself still finds its own by folder",
      m.transcript_for("sim", "export ROOST_NAME=sim; cd /w/sim && codex"), "codex?file=rollout-x-codex.jsonl")

# A card on a conversation of its own: exactly that one, or nothing yet --
# not another card's in the same folder.
SID = "0f0e0d0c-1111-2222-3333-444455556666"
PINNED = "export ROOST_NAME=simcc2; cd /w/sim && " + m.claude_launch(SID)
check("a new card's launch resumes its own id, or starts under it",
      "--resume %s" % SID in PINNED and "--session-id %s" % SID in PINNED and "--continue" not in PINNED, True)
m.claude_files = lambda limit=40: [{"file": "claude:other-card", "cwd": "/w/sim"}]
m.claude_path = lambda sid: None
check("before its first message: nothing, not the other card's", m.transcript_for("simcc2", PINNED), "")
m.claude_path = lambda sid: "/x/%s.jsonl" % sid if sid == SID else None
check("then exactly its own", m.transcript_for("simcc2", PINNED), "codex?file=claude:" + SID)

# A card defined long ago: "claude --continue", nothing in its environment
# for a hook to report under, and its conversation no longer found by its
# folder -- the session has worked somewhere under it since. Its own record
# says which conversation it is in. Two such cards had no web view.
OLD = "cd /w/old && claude --continue --autocompact 1m || claude --model opus"
OWN = "7f352699-1111-4222-8333-444444444444"
m.FOLDERS.clear()
m.FOLDERS["old"] = "/w/old"
m.claude_files = lambda limit=40: []
m.claude_path = lambda sid: "/x/%s.jsonl" % sid if sid == OWN else None
record = {"sessionId": OWN, "status": "idle"}
m.claude_infos = lambda name, path: [record] if name == "old" and record else []
m.SUFFIX = "2"
check("a Claude card found by nothing else shows the conversation its own record names",
      m.transcript_for("old2", OLD), "codex?file=claude:" + OWN)
record["sessionId"] = "99999999-1111-4222-8333-444444444444"
check("but not one that is not on disk: nothing, until it has said something", m.transcript_for("old2", OLD), "")
record.clear()
check("and a card with no record has none to go by", m.transcript_for("old2", OLD), "")
m.claude_infos = lambda name, path: [{"sessionId": OWN}]
check("a card that is not this server's is not looked up by another's record", m.transcript_for("stranger2", OLD), "")
check("a codex card is never given a Claude conversation by this road",
      m.transcript_for("old2", "export ROOST_NAME=old2; cd /w/old && codex"), "")
print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

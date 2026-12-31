"""user_turns(): the person's messages a transcript recorded since a time,
in both formats -- what settles a queued message in the web view.
Run: python3 tests/turns_unit.py
"""
import importlib.util
import json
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


tmp = Path(tempfile.mkdtemp())
codex = tmp / "rollout-x.jsonl"
rows = [
    {"type": "session_meta", "timestamp": "2026-10-04T10:00:00Z", "payload": {"cwd": "/x"}},
    {"type": "response_item", "timestamp": "2026-10-04T10:00:01Z",
     "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "old one"}]}},
    {"type": "response_item", "timestamp": "2026-10-04T12:00:00Z",
     "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>x</environment_context>"}]}},
    {"type": "response_item", "timestamp": "2026-10-04T12:00:05Z",
     "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Investigate more l\noop parity"}]}},
    {"type": "response_item", "timestamp": "2026-10-04T12:00:09Z",
     "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "reply"}]}},
]
codex.write_text("".join(json.dumps(r) + "\n" for r in rows))
import datetime
since = datetime.datetime(2026, 10, 4, 11, 0, tzinfo=datetime.timezone.utc).timestamp()
got = [t["text"] for t in m.user_turns(codex, since)]
check("codex: a person's messages since the time, nothing older", got, ["Investigate more l\noop parity"])
check("codex: environment and replies are not a person's", len(got), 1)

claude_dir = tmp / "projects" / "p"
claude_dir.mkdir(parents=True)
cl = claude_dir / "s.jsonl"
m.CLAUDE_PROJECTS = tmp / "projects"
crow = [
    {"type": "user", "timestamp": "2026-10-04T12:00:00Z", "message": {"role": "user", "content": "typed while idle"}},
    {"type": "attachment", "timestamp": "2026-10-04T12:01:00Z",
     "attachment": {"type": "queued_command", "prompt": "typed while busy", "commandMode": "prompt",
                    "origin": {"kind": "human"}}},
    {"type": "user", "timestamp": "2026-10-04T12:02:00Z",
     "message": {"role": "user", "content": [{"type": "tool_result", "content": "output"}]}},
    {"type": "attachment", "timestamp": "2026-10-04T12:03:00Z",
     "attachment": {"type": "queued_command", "prompt": "<task-notification>x", "commandMode": "task-notification"}},
]
cl.write_text("".join(json.dumps(r) + "\n" for r in crow))
got = [t["text"] for t in m.user_turns(cl, since)]
check("claude: typed while idle and while busy, not tool results or notices",
      got, ["typed while idle", "typed while busy"])

# A message the web box pasted, as Claude Code 2.1 records it: wrapped in
# <pasted_content id="...">. It must settle against what the box sent, and
# show as what was said -- the tag left in kept a stale "queued" copy at the
# bottom of the page and showed the tag in the conversation.
SENT = "(from codex) I'll read the latest proposal"
cl.write_text(json.dumps({"type": "user", "timestamp": "2026-10-04T12:05:00Z",
    "message": {"role": "user", "content": '\n\n<pasted_content id="0065">\n' + SENT + "\n</pasted_content>"}}) + "\n")
got = [t["text"] for t in m.user_turns(cl, since)]
check("claude: a pasted message settles as the text that was sent", got, [SENT])
rows = []
m._claude_rows(json.loads(cl.read_text()), rows, 0)
check("and shows without the paste tag", rows, [("user", SENT)])

# A message far back in a big transcript: codex recorded it, but only the
# last 8 MB was read, and alpha's 868 MB rollout left it "queued" for good.
big = tmp / "rollout-big.jsonl"
with big.open("w") as fh:
    fh.write(json.dumps({"type": "session_meta", "timestamp": "2026-10-04T09:00:00Z", "payload": {"cwd": "/x"}}) + "\n")
    for i in range(20000):                   # ~30 MB of work before the message
        fh.write(json.dumps({"type": "response_item", "timestamp": "2026-10-04T10:%02d:%02dZ" % (i // 3600 % 60, i % 60),
                             "payload": {"type": "reasoning", "summary": "x" * 1500}}) + "\n")
    fh.write(json.dumps({"type": "response_item", "timestamp": "2026-10-04T12:00:05Z",
                         "payload": {"type": "message", "role": "user",
                                     "content": [{"type": "input_text", "text": "what's next"}]}}) + "\n")
    for i in range(7000):                    # ~10 MB after it: past an 8 MB tail
        fh.write(json.dumps({"type": "response_item", "timestamp": "2026-10-04T12:%02d:%02dZ" % (1 + i // 60 % 58, i % 60),
                             "payload": {"type": "reasoning", "summary": "y" * 1500}}) + "\n")
got = [t["text"] for t in m.user_turns(big, since)]
check("a message 10 MB from the end of a big transcript is found", got, ["what's next"])

# A long message is recorded whole: what was sent is settled by comparing all
# of it. Cut at 4000 characters, a ten-thousand-character prompt that had
# arrived was shown "not received, send it again".
LONG = "start work on the plan. " + "the parameter limits must match the real deployment. " * 190 + "end."
check("(the message is %d characters, the box allows %d)" % (len(LONG), m.SAY_MAX), 4000 < len(LONG) <= m.SAY_MAX, True)
cl.write_text(json.dumps({"type": "user", "timestamp": "2026-10-04T12:06:00Z",
    "message": {"role": "user", "content": LONG}}) + "\n")
got = [t["text"] for t in m.user_turns(cl, since)]
check("claude: a long message is recorded whole", (len(got), len(got[0]) if got else 0, got == [LONG]), (1, len(LONG), True))
codex.write_text(json.dumps({"type": "response_item", "timestamp": "2026-10-04T12:06:00Z",
    "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": LONG}]}}) + "\n")
got = [t["text"] for t in m.user_turns(codex, since)]
check("codex: and so is one there", (len(got), got == [LONG]), (1, True))
whole = "x" * m.SAY_MAX
cl.write_text(json.dumps({"type": "user", "timestamp": "2026-10-04T12:07:00Z",
    "message": {"role": "user", "content": "/p/a.png /p/b.png " + whole}}) + "\n")
check("the longest message the box sends, with its pictures' paths in front, still ends as it was sent",
      m.user_turns(cl, since)[0]["text"].endswith(whole), True)
print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

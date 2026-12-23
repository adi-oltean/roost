"""A codex conversation that forked is still one conversation.

codex 0.172 starts a new thread -- a new id, a new rollout holding only its
own records, its header naming where it came from -- for a /btw side chat
and each time a safety check stops a turn and it is retried reworded. The
terminal goes on showing one conversation. The web view followed the newest
thread alone: five forks deep, a session's page was 41 KB beginning with a
prompt nobody typed, and messages recorded in the parent or answered in the
side chat were reported as never received.
Run: python3 tests/fork_unit.py
"""
import datetime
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


home = Path(tempfile.mkdtemp(prefix="roost-fork-")).resolve()
os.environ["HOME"] = str(home)
m.CODEX_DIR = home / ".codex" / "sessions"
day = m.CODEX_DIR / "2026" / "10" / "04"
day.mkdir(parents=True)
(home / ".dtach").mkdir()
(home / ".roost").mkdir()
(home / "w").mkdir()
A, S, B, C = ("0000000%d-0000-7000-8000-000000000000" % i for i in (1, 2, 3, 4))


def stamp(hhmmss):
    return "2026-10-04T%s.000Z" % hhmmss


def msg(at, role, text):
    return {"type": "response_item", "timestamp": stamp(at),
            "payload": {"type": "message", "role": role,
                        "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}]}}


def rollout(tid, at, parent, source, *rows):
    meta = {"id": tid, "cwd": str(home / "w"), "timestamp": stamp(at), "thread_source": source}
    if parent:
        meta["forked_from_id"] = parent
    f = day / ("rollout-2026-10-04T%s-%s.jsonl" % (at.replace(":", "-"), tid))
    f.write_text("".join(json.dumps(r) + "\n" for r in
                         ({"type": "session_meta", "timestamp": stamp(at), "payload": meta},) + rows))
    return f


fa = rollout(A, "10:00:00", "", "user",
             msg("10:00:05", "user", "first question"),
             msg("10:00:09", "assistant", "first answer"),
             msg("10:05:00", "user", "the turn a safety check stopped"),
             # The parent went on after the side chat was opened at 10:10...
             msg("10:12:00", "assistant", "said while the side chat was open"),
             # ...and, here, after the fork at 10:20 too: not the fork's history.
             msg("10:30:00", "assistant", "said in the parent after the fork"))
fs = rollout(S, "10:10:00", A, "tui_side_chat",
             msg("10:10:05", "user", "a side question"),
             msg("10:10:20", "assistant", "a side answer"))
fb = rollout(B, "10:20:00", A, "user",
             msg("10:20:01", "user", "the turn, reworded by codex"),
             msg("10:20:30", "assistant", "the fork's answer"))
fc = rollout(C, "10:40:00", B, "user",
             msg("10:40:05", "user", "go"))

texts = lambda c: [b for _, b in c["rows"]]
MARK = getattr(m, "FORK_MARK", "<no fork mark>")
want = ["first question", "first answer", "the turn a safety check stopped",
        "said while the side chat was open", MARK,
        "the turn, reworded by codex", "the fork's answer", MARK, "go"]
c = m.rollout_conv(fc)
check("a fork of a fork reads as one conversation, each fork marked", texts(c), want)
check("with a kind, a weight and a time for every row",
      (len(c["kinds"]), len(c["ess"]), len(c["ts"])), (len(want),) * 3)
html, total = m.codex_html(fc, 50, conv=True)
check("the page is given all of it",
      (total, "first question" in html, MARK in html, "reworded by codex" in html),
      (len(want), True, True, True))
html2, _ = m.codex_html(fc, 2, frm=0, conv=True)
check("counted from the start, the first entries are the first thread's",
      ("first question" in html2, "first answer" in html2, "reworded" in html2), (True, True, False))
check("the first thread alone is unchanged, its later words included",
      texts(m.rollout_conv(fa))[-1], "said in the parent after the fork")
check("a side chat read by itself ends in its own words, after the parent's up to its start",
      texts(m.rollout_conv(fs)), ["first question", "first answer", "the turn a safety check stopped",
                                  MARK, "a side question", "a side answer"])

with fc.open("a") as fh:
    fh.write(json.dumps(msg("10:41:00", "assistant", "started")) + "\n")
os.utime(fc, (os.stat(fc).st_atime, os.stat(fc).st_mtime + 2))
check("what the newest thread says next is added", texts(m.rollout_conv(fc)), want + ["started"])

since = datetime.datetime(2026, 10, 4, 9, 0, tzinfo=datetime.timezone.utc).timestamp()
for f in (fa, fs, fb, fc):                       # written "now", as live ones are
    os.utime(f, None)
got = [t["text"] for t in m.user_turns(fc, since)]
check("a message is looked for in every thread of the conversation, the side chat too",
      got, ["first question", "the turn a safety check stopped", "a side question",
            "the turn, reworded by codex", "go"])

# Which thread the page follows: the side chat's start and end are not the
# session's. Its end read as the session ending, and the page went back to
# the thread the definition names -- the first, not the fork in front.
(home / ".dtach" / "fk.cmd").write_text("export ROOST_NAME=fk; cd %s && codex resume %s\n" % (home / "w", A))
with (home / ".roost" / "events.jsonl").open("w") as fh:
    for at, event, sid in ((1, "SessionStart", A), (2, "SessionStart", B), (3, "PreToolUse", B),
                           (4, "SessionStart", S), (5, "PreToolUse", S), (6, "SessionEnd", S)):
        fh.write(json.dumps({"at": at, "event": event, "session": sid,
                             "cwd": str(home / "w"), "name": "fk"}) + "\n")
check("a side chat's start and end do not move the page off the conversation",
      m.session_id_for("fk"), B)
with (home / ".roost" / "events.jsonl").open("a") as fh:
    fh.write(json.dumps({"at": 7, "event": "SessionStart", "session": C,
                         "cwd": str(home / "w"), "name": "fk"}) + "\n")
check("(control) a fork of the conversation does", m.session_id_for("fk"), C)

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

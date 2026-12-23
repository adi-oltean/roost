"""A codex split screen: a page for the main thread, a page for each side chat.

codex runs a side chat in a second panel of the same terminal, as a thread
of its own, working at the same time as the main one. The web view showed
the main thread only -- 58 turns and 860 tool calls in one side chat were
not to be seen anywhere -- and a message typed from the main thread's page
went to whichever panel had the keyboard: three were answered in the side.

So "<name>" is the main thread and "<name>-side", "<name>-side2" its side
chats; and which panel has the keyboard is read from the status line codex
draws under it, before a message is typed.
Run: python3 tests/side_unit.py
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


def check(label, got, want=True):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


home = Path(tempfile.mkdtemp(prefix="roost-side-")).resolve()
os.environ["HOME"] = str(home)
m.CODEX_DIR = home / ".codex" / "sessions"
day = m.CODEX_DIR / "2026" / "12" / "10"
day.mkdir(parents=True)
for d in (".dtach", ".roost", "w"):
    (home / d).mkdir()
A, B, S1, S2, OTHER, S3 = ("0000000%d-0000-7000-8000-000000000000" % i for i in (1, 2, 3, 4, 5, 6))


def stamp(t):
    return "2026-12-10T%s.000Z" % t


def msg(at, role, text):
    return {"type": "response_item", "timestamp": stamp(at),
            "payload": {"type": "message", "role": role,
                        "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}]}}


def rollout(tid, at, parent, source, *rows):
    meta = {"id": tid, "cwd": str(home / "w"), "timestamp": stamp(at), "thread_source": source,
            "base_instructions": "x" * 20000}          # as large as a real header
    if parent:
        meta = dict({"id": tid, "forked_from_id": parent}, **meta)
    f = day / ("rollout-2026-12-10T%s-%s.jsonl" % (at.replace(":", "-"), tid))
    f.write_text("".join(json.dumps(r) + "\n" for r in
                         ({"type": "session_meta", "timestamp": stamp(at), "payload": meta},) + rows))
    return f


fa = rollout(A, "10:00:00", "", "user", msg("10:00:05", "user", "main question"), msg("10:00:09", "assistant", "main answer"))
fb = rollout(B, "10:20:00", A, "user", msg("10:20:01", "user", "main, after a fork"), msg("10:25:00", "assistant", "main goes on"))
f1 = rollout(S1, "10:10:00", A, "tui_side_chat",
             msg("10:10:00", "user", "Side conversation boundary. Everything before this boundary is inherited history."),
             msg("10:10:05", "user", "a side question"), msg("10:10:20", "assistant", "a side answer"))
f2 = rollout(S2, "10:30:00", B, "tui_side_chat", msg("10:30:05", "user", "second side"), msg("10:30:09", "assistant", "second side answer"))
fo = rollout(OTHER, "09:00:00", "", "user", msg("09:00:05", "user", "another conversation"))
f3 = rollout(S3, "09:30:00", OTHER, "tui_side_chat", msg("09:30:05", "user", "somebody else's side"))
(home / ".dtach" / "wk.cmd").write_text("export ROOST_NAME=wk; cd %s && codex resume %s\n" % (home / "w", A))
(home / ".dtach" / "x-side.cmd").write_text("export ROOST_NAME=x-side; cd %s && codex\n" % (home / "w"))
with (home / ".roost" / "events.jsonl").open("w") as fh:
    for at, event, sid in ((1, "SessionStart", A), (2, "SessionStart", B), (3, "SessionStart", S2), (4, "PreToolUse", S2)):
        fh.write(json.dumps({"at": at, "event": event, "session": sid, "cwd": str(home / "w"), "name": "wk"}) + "\n")

print("a name for each thread")
view = getattr(m, "session_view", lambda n: (n, 0))
check("the session's own name is its main thread", view("wk"), ("wk", 0))
check("-side is its first side chat, -side2 its second", (view("wk-side"), view("wk-side2")), (("wk", 1), ("wk", 2)))
check("a session really called x-side keeps its name", view("x-side"), ("x-side", 0))
check("-side on a name that is no session means nothing", view("nosuch-side"), ("nosuch-side", 0))

print("which conversation each page shows")
vt = getattr(m, "view_transcript", lambda n: "")
check("the main page: the main thread, where it is now", vt("wk"), "codex?file=" + fb.name)
check("the side pages: the side chats of this conversation, oldest first -- whichever thread of it they left from",
      (vt("wk-side"), vt("wk-side2")), ("codex?file=" + f1.name, "codex?file=" + f2.name))
check("not another conversation's side chat in the same folder", f3.name in (vt("wk-side") + vt("wk-side2")), False)
check("a side that does not exist is no conversation, not the main one", vt("wk-side3"), "")
check("the page knows how many sides there are, to link to them", getattr(m, "view_sides", lambda n: -1)("wk"), 2)
(home / "z").mkdir()
(home / ".dtach" / "lone.cmd").write_text("export ROOST_NAME=lone; cd %s && codex\n" % (home / "z"))
check("a session with no conversation yet has none", getattr(m, "view_sides", lambda n: -1)("lone"), 0)

html, total = m.codex_html(f1, 50, conv=True)
check("the side page reads: the main thread up to where the side began, then the side",
      ("main question" in html, "main answer" in html, "a side question" in html, "a side answer" in html,
       "main, after a fork" in html), (True, True, True, True, False))
check("without what codex told the side about its history, which nobody wrote", "Side conversation boundary" in html, False)
check("and the main page shows no side chat", "a side question" in m.codex_html(fb, 50, conv=True)[0], False)

print("which panel has the keyboard")


def drew(*texts):
    frames = []
    for t in texts:
        payload = b"0" + t.encode()
        head = bytes([0x82, len(payload)]) if len(payload) < 126 else bytes([0x82, 126]) + len(payload).to_bytes(2, "big")
        frames.append(head + payload)
    m._REPLAY["wk"] = [frames, sum(len(f) for f in frames)]


E = "\x1b"
SIDE_LINE = (E + "[57;160H" + E + "[1m? for shortcuts" + E + "[22m · " + E + "[38;5;5mSide from main thread" + E
             + "[39m · main closed · ^/ to switch · ^c to archive")
MAIN_LINE = E + "[57;10H? for shortcuts · side chat open · ^/ to switch"
panel = getattr(m, "codex_panel", lambda n: None)
m._REPLAY.pop("wk", None)
check("nothing drawn: not known", panel("wk"), "")
drew("• working on it\r\n", "› a prompt with no split screen")
check("no split-screen status line: not known", panel("wk"), "")
drew("some output", SIDE_LINE)
check("the side's status line, colour codes and all: the side has it", panel("wk"), "side")
drew("some output", SIDE_LINE, "more output", MAIN_LINE)
check("a later status line that does not name the side: the main panel has it", panel("wk"), "main")
drew(MAIN_LINE, "output", SIDE_LINE, "and more text after it" * 3)
check("the newest status line decides, whatever was drawn before", panel("wk"), "side")

print("where a message may be typed")
refuse = getattr(m, "panel_refusal", lambda b, s: None)
drew("out", SIDE_LINE)
check("from the main thread's page, not while the side has the keyboard",
      "side chat" in (refuse("wk", 0) or "") and "ctrl-/" in (refuse("wk", 0) or ""))
check("from the side's page, then, yes", refuse("wk", 1), "")
drew("out", MAIN_LINE)
check("and the other way about", (refuse("wk", 0), "main panel" in (refuse("wk", 1) or "")), ("", True))
m._REPLAY.pop("wk", None)
check("unknown: the main thread's page sends as it always has", refuse("wk", 0), "")
check("but the side's does not -- it would go wherever the keyboard is", "cannot tell which panel" in (refuse("wk", 1) or ""))

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

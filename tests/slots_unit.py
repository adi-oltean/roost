"""Forwarding between sessions: slots, the one automatic route, and drafts.

The rules that keep this from becoming a way for agents to drive each
other: a session can only fill a slot a person pointed somewhere; filling
it sends nothing; a person sends it, once; an answer owes one reply back and
no more; and the only automatic path -- a sticky route -- never sends an
answer to something that was itself forwarded, nor more than once a minute.
Run: python3 tests/slots_unit.py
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


tmp = Path(tempfile.mkdtemp(prefix="roost-slots-"))
m.SLOTS_FILE = tmp / ".roost" / "slots.json"
m.DRAFTS_FILE = tmp / ".roost" / "drafts.json"
TARGETS = [("claude", "app2", "", "dtach"), ("codex", "rev", "", "dtach"), ("claude", "docs2", "", "dtach")]
said = {"app2": "the app answer", "rev": "the review", "docs2": ""}
forwarded_to = set()                       # sessions whose last message was a forward
sent = []
m.ccmsg.targets = lambda: TARGETS
m.ccmsg.last_said = lambda name, kind: said.get(name, "")
m.ccmsg.arrived_by_forward = lambda name, kind: name in forwarded_to
m.ccmsg.send = lambda to, text: (sent.append((to, text)) or (True, "sent to " + to))

print("a slot holds; a person sends")
rec, msg = m.slot_dump("@app2", "for-review")
check("a slot nobody pointed anywhere takes nothing, and says to bind it", (rec, "not pointed anywhere" in msg), (None, True))
rec, msg = m.slot_dump("@app2", "for-review", to="@rev")
check("pointed at a session by a person, it holds the source's last answer",
      (rec["from"], rec["to"], rec["text"], rec["sent"], msg), ("app2", "rev", "the app answer", False, "held for @rev"))
check("and sends nothing by being filled", sent, [])
check("the slot now remembers where it points", m.slot_target("app2", "for-review"), "rev")
rec2, msg = m.slot_dump("@app2", "for-review")
check("so the session can fill it again by its name alone -- never naming the other end", (rec2["to"], msg), ("rev", "held for @rev"))
check("what is held shows for the source, without its text until sent",
      [(x["to"], x["slot"]) for x in m.slots_for("@app2")], [("rev", "for-review"), ("rev", "for-review")])
check("and not for anyone else", m.slots_for("@rev"), [])
okk, detail = m.slot_send(rec["id"])
check("sent, it arrives marked with where it came from", (okk, sent), (True, [("rev", "[forwarded by @app2] the app answer")]))
check("once: a second send of the same slot is refused, and types nothing", (m.slot_send(rec["id"]), len(sent)), ((False, "already sent"), 1))
check("a slot that does not exist is refused", m.slot_send("12345"), (False, "no such slot"))
check("the file it is kept in is private", oct(m.SLOTS_FILE.stat().st_mode & 0o777), "0o600")

print("one answer back, and then the arrangement is over")
check("the target now owes the source one answer", m.reply_target("rev"), "app2")
rec3, msg = m.slot_dump("@rev", "reply")
check("so its next dump, with no slot bound and nobody named, goes back there", (rec3["to"], rec3["text"]), ("app2", "the review"))
check("and the debt is discharged by it", m.reply_target("rev"), "")
rec4, msg = m.slot_dump("@rev", "reply")
check("a second one has nowhere to go", (rec4, "not pointed anywhere" in msg), (None, True))

print("what cannot be forwarded")
check("from a session that does not exist", m.slot_dump("@nobody", "x", to="@rev"), (None, "source: no session called 'nobody'"))
check("to a session that does not exist", m.slot_dump("@app2", "x", to="@nobody")[1], "target: no session called 'nobody'")
check("nothing, when the source has said nothing", m.slot_dump("@docs2", "x", to="@rev"), (None, "@docs2 has not said anything to hand over"))

print("the one automatic route")
check("a route is off until a person switches it on", m.slot_auto("@app2", "@rev", True), True)
n = len(sent)
rec5, msg = m.slot_dump("@app2", "for-review")
check("then a dump along it goes straight out", (msg, len(sent) - n, rec5["to"]), ("auto-sent to @rev", 1, "rev"))
rec6, msg = m.slot_dump("@app2", "for-review")
check("but not twice within a minute: the second is held for a click",
      (msg, len(sent) - n), ("held for @rev (auto-send is limited to once a minute)", 1))
m._AUTO_LAST.clear()
forwarded_to.add("app2")
rec7, msg = m.slot_dump("@app2", "for-review")
check("and never an answer to something that was itself forwarded: two sticky routes cannot loop",
      (msg, len(sent) - n), ("held for @rev (an answer to a forward is not auto-sent)", 1))
forwarded_to.clear()
check("a route applies to its own pair only", m.slot_dump("@app2", "other", to="@docs2")[1], "held for @docs2")
check("switched off, it holds again", (m.slot_auto("@app2", "@rev", False), m.slot_dump("@app2", "for-review")[1]), (False, "held for @rev"))

print("a forward from the web view: into the message box, not the terminal")
n = len(sent)
rec8, _ = m.slot_dump("@app2", "fw", to="@docs2")
check("a draft goes to the target's box and types nothing", (m.slot_draft(rec8["id"]), len(sent) - n), ((True, "in @docs2's message box"), 0))
check("its page is told one is waiting", (m.draft_peek("docs2"), m.draft_peek("rev")), (True, False))
check("the same forward cannot be put in twice", m.slot_draft(rec8["id"]), (False, "already sent"))
said["app2"] = "a second answer"
rec9, _ = m.slot_dump("@app2", "fw")
m.slot_draft(rec9["id"])
got = m.draft_take("docs2")
check("a second forward before the first was taken goes under it",
      got["text"], "[forwarded by @app2] the app answer\n\n[forwarded by @app2] a second answer")
check("the first page to take it has it; the next finds nothing", (m.draft_take("docs2"), m.draft_peek("docs2")), (None, False))
check("the drafts file is private", oct(m.DRAFTS_FILE.stat().st_mode & 0o777), "0o600")
check("a draft for a slot that does not exist", m.slot_draft("nope"), (False, "no such slot"))

print("two dumps in the same millisecond")
real_time = m.time.time
m.time.time = lambda: 1800000000.123
a, _ = m.slot_dump("@app2", "fw", to="@rev")
b, _ = m.slot_dump("@app2", "fw", to="@docs2")
m.time.time = real_time
check("are two slots, each with an id of its own", (a["id"] != b["id"], a["to"], b["to"]), (True, "rev", "docs2"))
m.slot_draft(b["id"])
check("so acting on the second reaches the second's target, not the first's",
      (m.draft_peek("docs2"), (m.draft_take("docs2") or {}).get("from")), (True, "app2"))
m.slot_drop(a["id"])

print("housekeeping")
held = len(m.slots_for("@app2"))
check("a held slot can be dropped", (m.slot_drop(rec2["id"]), len(m.slots_for("@app2"))), (True, held - 1))
check("dropping one that is not there says so", m.slot_drop(rec2["id"]), False)
for i in range(230):
    m.slot_dump("@app2", "fw")
check("it is a clipboard, not an archive: the newest 200 are kept", len(m._slots_read()["slots"]), 200)
for label, text in (("not JSON", "{ not json"), ("a list", "[1, 2]"), ("the wrong shapes inside", json.dumps(
        {"slots": [1, "x", {"id": 5}, {"id": "a", "to": "b", "from": "c", "text": "d"}], "auto": [], "reply": "x"}))):
    m.SLOTS_FILE.write_text(text)
    d = m._slots_read()
    check("a slots file that is %s is read as what can be read, not a crash" % label,
          (isinstance(d["slots"], list), isinstance(d["auto"], dict), all(isinstance(x, dict) for x in d["slots"])),
          (True, True, True))
check("and a well-formed slot among the garbage survives", [x["id"] for x in m._slots_read()["slots"]], ["a"])
m.DRAFTS_FILE.write_text("{ not json")
check("a drafts file that is not JSON is no drafts", (m.draft_peek("docs2"), m.draft_take("docs2")), (False, None))

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

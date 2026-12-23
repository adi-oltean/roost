"""auto_decline: roost answering a permission question, and only ever "no".

The one place roost types into a session on its own initiative. What must
hold: it never approves and never touches a question it does not own (an
allowed command, a destructive one, no command at all); it presses Escape
once per question; it checks that the session moved and, if it did not,
stops touching that session and says so; it types its reason only at a
session back at its prompt -- typed at one sitting on another question, the
text would answer that question; and it gives up past a rate.

The session is a script here: each look at it returns the next status.
Run: python3 tests/decline_unit.py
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


def check(label, got, want=True):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


tmp = Path(tempfile.mkdtemp(prefix="roost-decline-"))
m._DECLINE_LOG = tmp / ".roost" / "guard.jsonl"
m.time.sleep = lambda s: None                 # the waits are the script's steps, not seconds
keys, typed, cleared = [], [], []
m.send_escape = lambda name: keys.append(name)
m.type_into = lambda name, text: typed.append((name, text))
m.clear_composer = lambda name: cleared.append(name)
script = {"looks": [], "pending": None}


def looks(*states):
    """What each successive look at the session finds: (status, since)."""
    script["looks"] = list(states)


def claude_infos(name, path):
    st = script["looks"].pop(0) if len(script["looks"]) > 1 else script["looks"][0]
    return [{"status": st[0], "since": st[1]}]


m.claude_infos = claude_infos
m.waiting_since = lambda infos: infos[0]["since"] if infos else 0
m.pending_ask = lambda path, since: script["pending"]
DENIED, ALLOWED, DESTRUCTIVE = "cd /tmp && ls", "git status", "rm -rf build"


def reset(pending=DENIED):
    keys.clear(); typed.clear(); cleared.clear()
    m._DECLINED.clear(); m._DECLINE_FAILED.clear(); m._ANSWERED.clear()
    script["pending"] = (pending, 100.0, "id1") if pending else None
    m.AUTO_DECLINE = True


def log():
    try:
        return [json.loads(l) for l in m._DECLINE_LOG.read_text().splitlines()]
    except OSError:
        return []


print("what it leaves alone")
reset()
m.AUTO_DECLINE = False
looks(("waiting", 100))
check("switched off (the default), it does nothing at all", (m.try_decline("s", tmp), keys), ("", []))
for label, pending, state in (("a session that is not waiting", DENIED, ("busy", 0)),
                              ("a session waiting on nothing it can read", None, ("waiting", 100)),
                              ("a command the policy allows: it never says yes", ALLOWED, ("waiting", 100)),
                              ("a destructive command: that prompt is for a person", DESTRUCTIVE, ("waiting", 100))):
    reset(pending)
    looks(state)
    check(label, (m.try_decline("s", tmp), keys, typed), ("", [], []))

print("a question it owns")
reset()
looks(("waiting", 100), ("waiting", 100), ("idle", 0), ("busy", 0))
note = m.try_decline("s", tmp)
check("Escape, once", keys, ["s"])
check("the card says what was declined, by rule", note, "declined: compound")
check("back at its prompt, the session is told why", (len(typed), typed[0][0], typed[0][1].startswith("roost declined that automatically. ")), (1, "s", True))
check("and the reason is the guard's own, with what to do instead", "tmp/ro" in typed[0][1] or "script" in typed[0][1])
rec = log()[-1]
check("one line in the log: declined, that it moved, that it was told",
      (rec["decision"], rec["rule"], rec["moved"], rec["told"], rec["cmd"]), ("declined", "compound", "left waiting (idle)", "at its prompt", DENIED))
looks(("waiting", 100))
check("the same question is not answered twice", (m.try_decline("s", tmp), keys), ("", ["s"]))

print("where it must not type")
reset()
looks(("waiting", 100), ("waiting", 100), ("busy", 0))
m.try_decline("s", tmp)
check("a session that went straight back to work is not typed at", (typed, log()[-1]["told"]), ([], "not told: it was busy"))
reset()
looks(("waiting", 100), ("waiting", 100), ("waiting", 105))
m.try_decline("s", tmp)
check("nor one that stopped on its next question -- the text would answer it",
      (typed, log()[-1]["moved"], log()[-1]["told"]), ([], "stopped on the next question", "not told: it was on another question"))
reset()
looks(("waiting", 100), ("waiting", 100), ("idle", 0), ("idle", 0))
m.try_decline("s", tmp)
check("a reason that cannot be confirmed as delivered is taken back out of the composer, and not claimed",
      (cleared, log()[-1]["told"]), (["s"], "not told: it went back to work before the text landed"))

print("when Escape did not do what it believed")
reset()
looks(("waiting", 100))                       # every look: still waiting, same question
n = len(log())
note = m.try_decline("s", tmp)
check("it says so on the card", note, "tried to decline and the session did not move")
check("and in the log", (len(log()) - n, log()[-1]["decision"]), (1, "decline-failed"))
check("having pressed Escape exactly once", keys, ["s"])
script["pending"] = ("ls; pwd", 200.0, "id2")
check("and it does not touch that session again, whatever it asks next", (m.try_decline("s", tmp), keys),
      ("tried to decline and the session did not move", ["s"]))
looks(("idle", 0))
check("until the session has moved on", (m.try_decline("s", tmp), "s" in m._DECLINE_FAILED), ("", False))

print("the rate")
reset()
for i in range(m.DECLINE_MAX_PER_HOUR):
    script["pending"] = ("cd /tmp && echo %d" % i, 100.0, "id%d" % i)
    looks(("waiting", 100), ("waiting", 100), ("busy", 0))
    m.try_decline("s", tmp)
check("it declines up to its limit in an hour", len(keys), m.DECLINE_MAX_PER_HOUR)
script["pending"] = ("cd /tmp && echo one-more", 100.0, "idx")
looks(("waiting", 100))
check("then leaves the session to a person, and says so",
      (m.try_decline("s", tmp), len(keys)), ("declined too often this hour — left for you", m.DECLINE_MAX_PER_HOUR))
script["pending"] = ("cd /tmp && echo other", 100.0, "idy")
looks(("waiting", 100), ("waiting", 100), ("busy", 0))
check("another session has its own count", (m.try_decline("t", tmp), keys[-1]), ("declined: compound", "t"))

print("pinning a card")
m.CONFIG = tmp / "config.json"
m.CONFIG.write_text(json.dumps({"allow_logins": ["t@x"], "folders": ["a", "b", "c"], "card_order": ["a", "b", "c"]}))
check("a pinned card is a favourite", m.set_favorite("c", True), ["c"])
cfg = json.loads(m.CONFIG.read_text())
check("and moves to the front of the saved order, which is what a star means", cfg["card_order"], ["c", "a", "b"])
check("the newest pin comes first", m.set_favorite("b", True), ["b", "c"])
check("pinning twice is pinning once", m.set_favorite("b", True), ["b", "c"])
check("unpinning takes the star", m.set_favorite("b", False), ["c"])
check("and leaves the card where it now sits", json.loads(m.CONFIG.read_text())["card_order"], ["b", "c", "a"])
check("the rest of the config is untouched", json.loads(m.CONFIG.read_text())["folders"], ["a", "b", "c"])
check("and it stays private", oct(m.CONFIG.stat().st_mode & 0o777), "0o600")

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

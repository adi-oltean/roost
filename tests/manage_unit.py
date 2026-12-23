"""The cog's restart: which sessions it restarts, and what each comes back as.

An update changes the program on disk and nothing that is running. Bringing
twenty sessions up to it by hand found the rules this checks: only an idle
session; each back on the conversation it is in -- a card defined as
`claude --continue` takes the newest conversation for its folder, which for
several was another card's, so its definition is pinned first; a card that
is itself in another card's conversation is left for a person; a codex
terminal is pinned to the thread it is on, since a bare `codex` begins a
new one.
Run: python3 tests/manage_unit.py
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


home = Path(tempfile.mkdtemp(prefix="roost-manage-")).resolve()
os.environ["HOME"] = str(home)
src = home / "src"
dt = home / ".dtach"
dt.mkdir()
m.SRC, m.SUFFIX = src, "2"
m.CLAUDE_PROJECTS = home / ".claude" / "projects"
NAMES = ["own", "pinned", "busy", "asking", "current", "owner", "guest", "down", "noconv", "mute"]
m.FOLDERS.clear()
for n in NAMES:
    (src / n).mkdir(parents=True)
    m.FOLDERS[n] = src / n
m.FOLDERS["guest"] = src / "owner" / "sub"          # another folder, in the owner's conversation
(src / "owner" / "sub").mkdir()
SID = {n: "%08d-0000-4000-8000-000000000000" % i for i, n in enumerate(NAMES)}
SID["guest"] = SID["owner"]
for n in NAMES:
    if n in ("noconv",):
        continue
    d = m.CLAUDE_PROJECTS / str(src / ("owner" if n == "guest" else n)).replace("/", "-").replace(".", "-")
    d.mkdir(parents=True, exist_ok=True)
    (d / (SID[n] + ".jsonl")).write_text("{}\n")
OLD = "claude --continue --autocompact 1m || claude --model opus --autocompact 1m"
for n in NAMES:
    launch = ("claude --resume %s --autocompact 1m" % SID[n]) if n == "pinned" else OLD
    (dt / (n + "2.cmd")).write_text("cd %s && %s\n" % (m.FOLDERS[n], launch))
recs = {n: {"pid": 100 + i, "version": "2.1.333", "sessionId": SID[n], "status": "idle", "started": 50.0}
        for i, n in enumerate(NAMES)}
recs["busy"]["status"] = "busy"
recs["asking"]["status"] = "waiting"
recs["current"]["version"] = "2.1.354"
recs["down"] = {}
recs["noconv"]["sessionId"] = "99999999-0000-4000-8000-000000000000"
recs["mute"]["status"] = ""
restarted, stopped, started = [], [], []
answer = {"default": "restarted from its definition"}
m.restart = lambda n: (restarted.append(n) or answer.get(n, answer["default"]))
m.stop_session = lambda n: (stopped.append(n) or (True, "stopped"))
m.start_dtach = lambda n, cmd=None: (started.append(n) or True)
m.time.sleep = lambda s: None
m.claude_proc = lambda n: dict(recs[n], pid=recs[n]["pid"] + 1000, version="2.1.354") if recs.get(n) else {}
card = getattr(m, "_restart_claude_card", lambda *a: "no such function")
cmd_of = lambda n: (dt / (n + "2.cmd")).read_text().strip()

print("a Claude card")
check("idle, behind, on a conversation of its own: restarted, and says the version it is now on",
      (card("own", "2.1.354", 100.0, "behind", recs), restarted), ("restarted, now on 2.1.354", ["own"]))
check("its definition was pinned to that conversation first, and given its name",
      cmd_of("own"), "export ROOST_NAME=own2; cd %s && claude --resume %s --autocompact 1m || "
      "claude --session-id %s --model %s --autocompact 1m" % (src / "own", SID["own"], SID["own"], m.FALLBACK_MODEL))
before = cmd_of("pinned")
check("one already pinned is restarted as it is defined", (card("pinned", "2.1.354", 100.0, "behind", recs), cmd_of("pinned")),
      ("restarted, now on 2.1.354", before))
for n, why in (("busy", "skipped: it is working"), ("asking", "skipped: it is waiting on a question"),
               ("mute", "skipped: what it is doing is not known"), ("down", "skipped: not running"),
               ("current", "skipped: already on 2.1.354"), ("noconv", "skipped: its conversation is not known"),
               ("guest", "skipped: it is in @owner2's conversation, not one of its own")):
    was = cmd_of(n)
    k = len(restarted)
    check("%s: %s" % (n, why), (card(n, "2.1.354", 100.0, "behind", recs), len(restarted) - k, cmd_of(n)), (why, 0, was))
check("the card whose conversation it is, though another sits in it, is pinned to it and restarted",
      (card("owner", "2.1.354", 100.0, "behind", recs), ("--resume " + SID["owner"]) in cmd_of("owner")),
      ("restarted, now on 2.1.354", True))
check("asked for all, one already on the installed version is restarted too",
      card("current", "2.1.354", 100.0, "all", recs), "restarted, now on 2.1.354")
recs["age"] = {"pid": 7, "version": "", "sessionId": SID["own"], "status": "idle", "started": 50.0}
m.FOLDERS["age"] = src / "own"
(dt / "age2.cmd").write_text("cd %s && claude --resume %s\n" % (src / "own", SID["own"]))
check("with no version in its record, a process older than the program on disk is behind",
      card("age", "2.1.354", 100.0, "behind", recs)[:9], "restarted")
check("and one started since is not", card("age", "2.1.354", 10.0, "behind", recs), "skipped: already on 2.1.354")

print("when the restart itself does not go cleanly")
answer["pinned"] = "it is waiting on a question — answer it in the terminal"
k = len(stopped)
check("the server's own refusal is passed on, and nothing is forced",
      (card("pinned", "2.1.354", 100.0, "all", recs), len(stopped) - k),
      ("not restarted: it is waiting on a question — answer it in the terminal", 0))
answer["pinned"] = "Claude Code exited but its session is still up — use Start"
check("a session that exited but left something under its socket is taken down and started from its definition",
      (card("pinned", "2.1.354", 100.0, "all", recs), stopped[-1], started[-1]), ("restarted, now on 2.1.354", "pinned", "pinned"))
answer["pinned"] = answer["default"]
m.claude_proc = lambda n: dict(recs[n], pid=recs[n]["pid"] + 1000, version="2.1.354", sessionId="other")
check("one that came back on another conversation says so",
      card("pinned", "2.1.354", 100.0, "all", recs), "restarted, now on 2.1.354 -- on another conversation: look at it")

print("a codex terminal")
TID = "0a0a0a0a-0000-7000-8000-000000000000"
state = {"pid": 9, "started": 50.0, "waiting": False, "quiet": True, "ref": "codex?file=rollout-x-%s.jsonl" % TID, "tid": TID}
m._agent_proc = lambda sock, comm: (state["pid"], state["started"])
m.say_waiting = lambda kind, t: state["waiting"]
m.codex_quiet_for = lambda cmd: state["quiet"]
m.view_transcript = lambda t: state["ref"]
m._codex_path = lambda name: Path("/nonexistent") if name.startswith("rollout-") else None
m._codex_meta = lambda f: {"id": state["tid"]} if state["tid"] else {}
downs, ups = [], []
m.stop_dtach = lambda sock: (downs.append(Path(sock).name) or True)
m.start_terminal = lambda t: (ups.append(t) or True)
term = getattr(m, "_restart_codex_term", lambda *a: "no such function")
(dt / "cx.cmd").write_text("export ROOST_NAME=cx; cd %s && codex\n" % (src / "own"))
check("idle and older than the program: stopped and started", (term("cx", 100.0, "behind"), downs, ups),
      ("restarted, resuming its conversation", ["cx"], ["cx"]))
check("on the thread it was on: a bare `codex` would have begun a new conversation",
      (dt / "cx.cmd").read_text().strip(), "export ROOST_NAME=cx; cd %s && codex resume %s" % (src / "own", TID))
state["tid"] = "0b0b0b0b-0000-7000-8000-000000000000"
term("cx", 100.0, "all")
check("pinned to an earlier thread, it is moved to the one it is on now (a fork goes on from the fork)",
      (dt / "cx.cmd").read_text().strip().endswith("codex resume " + state["tid"]), True)
for label, change, why in (
        ("not running", {"pid": 0}, "skipped: not running"),
        ("started since the program was installed", {"started": 200.0}, "skipped: started since the installed version was put in place"),
        ("waiting on a question", {"waiting": True}, "skipped: it is waiting on a question"),
        ("working", {"quiet": False}, "skipped: it is working"),
        ("with no thread known", {"tid": ""}, "skipped: its conversation is not known, and a restart would begin a new one")):
    keep = dict(state)
    state.update(change)
    k, was = len(downs), (dt / "cx.cmd").read_text()
    check("%s: left alone" % label, (term("cx", 100.0, "behind"), len(downs) - k, (dt / "cx.cmd").read_text()), (why, 0, was))
    state.clear()
    state.update(keep)
(dt / "odd.cmd").write_text("cd /x && codex --yolo | tee log\n")
check("a definition roost did not write is not rewritten", term("odd", 100.0, "all"), "skipped: its definition is not one roost wrote")

print("the whole run")
check("an agent roost does not run, or a scope it does not know, is refused",
      (m.manage_restart("emacs", "all")[0], m.manage_restart("claude", "some")[0]), (False, False))
m.installed_agent = lambda a: ("2.1.354", 100.0)
m.claude_proc = lambda n: recs.get(n) or {}
m._restart_claude_card = lambda n, ver, at, scope, r: ("restarted, now on %s" % ver) if n == "own" else "skipped: x"
m.status_stale = lambda: None
m._manage_run("claude", "behind")
check("every card is answered for, by the name on its card", [(r["name"], r["result"][:9]) for r in m._JOB["rows"]][:2],
      [("own2", "restarted"), ("pinned2", "skipped: ")])
check("and the run is marked finished", m._JOB["running"], False)
m._JOB["running"] = True
check("a second run is refused while one is under way", m.manage_restart("claude", "all"), (False, "a restart is already under way"))
m._JOB["running"] = False
m._JOB["rows"] = []                       # as manage_restart clears them for a new run
m._restart_claude_card = lambda *a: 1 / 0
m._manage_run("claude", "all")
check("one card's failure is that card's, and the run goes on",
      ({r["result"] for r in m._JOB["rows"]}, len(m._JOB["rows"]), m._JOB["running"]), ({"failed: ZeroDivisionError"}, len(m.FOLDERS), False))

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

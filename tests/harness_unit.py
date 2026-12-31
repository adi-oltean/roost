"""More agent programs than the two roost was written for (docs/harnesses.md):
which are offered, how a session of one is made and named, and that a card of
another harness is not told about a codex session that shares its folder.
Run: python3 tests/harness_unit.py
"""
import importlib.util
import json
import os
import sys
import tempfile
import time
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


home = Path(tempfile.mkdtemp(prefix="roost-harness-")).resolve()
os.environ["HOME"] = str(home)
src = home / "src"
(src / "proj").mkdir(parents=True)
(home / ".dtach").mkdir()
m.SRC, m.SUFFIX = src, ""
m.CONFIG = home / "config.json"
m.CONFIG.write_text(json.dumps({"allow_logins": ["t@x"], "folders": []}))
m.FOLDERS.clear()
m.CODEX_DIR = home / "codex"
(m.CODEX_DIR / "2026").mkdir(parents=True)
m._CODEX_CWD.clear(); m._CODEX_HELPER.clear()
m.harness_installed = lambda name: name != "gemini"          # as if Gemini's program were not there
m.GROK_HOME = home / ".grok"
m.GEMINI_HOME = home / ".gemini"
m._FOUND.clear()
dt = home / ".dtach"

# --- which are offered
check("the two roost was written for are on, and nothing else", m.harnesses_on(), ["claude", "codex"])
check("another is not a harness a session may be made for until it is switched on", m.harness_ok("grok"), False)
check("the two cannot be switched off", m.harness_set("codex", False), (False, "codex is always on"))
check("what is no harness cannot be switched on", m.harness_set("emacs", True)[0], False)
check("Grok Build, switched on", (m.harness_set("grok", True), m.harnesses_on()), ((True, "on"), ["claude", "codex", "grok"]))
check("is kept in the config, with what else it held",
      (json.loads(m.CONFIG.read_text())["harnesses"], json.loads(m.CONFIG.read_text())["allow_logins"]), (["grok"], ["t@x"]))
lst = {h["name"]: h for h in m.harness_list()}
check("the list says what each is: on, installed, fixed, how much of roost works for it",
      [(n, h["on"], h["installed"], h["fixed"], h["level"]) for n, h in lst.items()],
      [("claude", True, True, True, 4), ("codex", True, True, True, 4), ("grok", True, True, False, 3), ("gemini", False, False, False, 2), ("pi", False, True, False, 3), ("copilot", False, True, False, 1), ("opencode", False, True, False, 3), ("opencode2", False, True, False, 1)])
check("a name in the config that is no harness is ignored",
      (m.CONFIG.write_text(json.dumps({"folders": [], "harnesses": ["grok", "emacs", 7]})) and None, m.harnesses_on())[1],
      ["claude", "codex", "grok"])

# --- a session of one: its definition, its name
name, err = m.add_session(str(src / "proj"), "proj-g", "grok")
check("a Grok session is a terminal card whose definition starts grok in the folder",
      (name, err, (dt / "proj-g.cmd").read_text()), ("term:proj-g", "", "export ROOST_NAME=proj-g; cd %s && grok" % (src / "proj")))
check("which the messaging layer knows as grok", m.ccmsg.harness_of_cmd((dt / "proj-g.cmd").read_text()), "grok")
check("one that is not switched on is refused", m.add_session(str(src / "proj"), "proj-m", "gemini"), ("", "unknown agent"))
check("as is something that is no harness", m.add_session(str(src / "proj"), "proj-e", "emacs"), ("", "unknown agent"))
m.add_session(str(src / "proj"), "proj", "codex")
forked, err = m.fork_session("term:proj", "grok")
check("a Grok fork beside a session is named for it, with Grok's letters", (forked, err), ("term:projgk", ""))
check("and a fork of that fork is named after the original, not projgkcx", m.fork_session("term:projgk", "codex")[0], "term:projcx")
check("a fork to a harness that is off is refused", m.fork_session("term:proj", "gemini"), ("", "unknown agent"))

# --- a card of another harness is not told about the codex session beside it
roll = m.CODEX_DIR / "2026" / "rollout-2026-12-28T00-00-00-aaaa.jsonl"
with open(roll, "w") as fh:
    fh.write(json.dumps({"type": "session_meta", "payload": {"cwd": str(src / "proj"), "thread_source": "user"}}) + "\n")
    fh.write(json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "the codex session's own conversation"}]}}) + "\n")
    # codex's last act: asking to run a command, and silent since.
    fh.write(json.dumps({"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "input": "rm -rf build"}}) + "\n")
old = time.time() - 300
os.utime(roll, (old, old))
codex_cmd, grok_cmd = (dt / "proj.cmd").read_text(), (dt / "proj-g.cmd").read_text()
check("(the codex card finds its conversation by its folder)", m.transcript_for("proj", codex_cmd), "codex?file=" + roll.name)
check("the Grok card in the same folder has no conversation to show: not the codex session's", m.transcript_for("proj-g", grok_cmd), "")
check("(the codex card is asking to run a command)", m.session_ask("proj")["state"], "waiting")
a = m.session_ask("proj-g")
check("the Grok card is not: it says which harness it is, and nothing of working, idle or asking",
      (a["kind"], a["state"], a.get("command")), ("grok", "", None))
check("so a message to it is not held back for the codex session's question", m.say_waiting("grok", "proj-g"), False)
check("(while one to the codex session is)", m.say_waiting("codex", "proj"), True)
cards = {c["name"]: c for c in m.term_entries()}
check("on the dashboard the Grok card says what it is, and that what it is doing is not known",
      [cards["term:proj-g"].get(k) for k in ("kind", "harness", "hlabel", "cc")], ["codex", "grok", "Grok Build", "unknown"])
check("and the codex card is as it was", [cards["term:proj"].get(k) for k in ("kind", "harness", "hlabel", "cc")],
      ["codex", "codex", "codex", "waiting"])
check("the cog's list of codex sessions to update leaves the Grok card out",
      sorted(s["label"] for s in m.manage_state()["codex"]["sessions"]), ["proj", "projcx"])

# --- Grok's own conversation (level 2), from files shaped as a real session's are
import subprocess
from urllib.parse import quote
SID, SID2 = "0a1b2c3d-1111-7222-b333-444455556661", "0a1b2c3d-1111-7222-b333-444455556662"
gdir = m.GROK_HOME / "sessions" / quote(str(src / "proj"), safe="")


def session(sid, lines, age=0):
    (gdir / sid).mkdir(parents=True)
    f = gdir / sid / "chat_history.jsonl"
    f.write_text("".join(json.dumps(l) + "\n" for l in lines))
    os.utime(f, (time.time() - age, time.time() - age))
    return f


def user(text, **kw):
    return dict({"type": "user", "content": [{"type": "text", "text": text}]}, **kw)


chat = session(SID, [
    {"type": "system", "content": "You are Grok."},
    user("<user_info>\nOS Version: linux\n</user_info>\n<rules>many</rules>"),
    user("<system-reminder>skills</system-reminder>", synthetic_reason="system_reminder"),
    user("<user_query>\ninvestigate this code\n</user_query>", prompt_index="0"),
    {"type": "assistant", "content": "", "tool_calls": [{"id": "c1", "name": "list_dir", "arguments": "{\"target_directory\":\".\"}"}]},
    {"type": "tool_result", "tool_call_id": "c1", "content": "- a.c\n- b.c"},
    {"type": "assistant", "content": "**Two files**, a.c and b.c.", "model_id": "grok-x"},
    user("<user_query>\nand <b>this</b>?\n</user_query>", prompt_index="1")])
session(SID2, [user("<user_query>\nanother session's\n</user_query>", prompt_index="0")], age=-50)   # newer, and another card's
(gdir / "prompt_history.jsonl").write_text(
    json.dumps({"timestamp": "2026-12-29T06:40:56.510010771Z", "session_id": SID, "prompt": "investigate this code"}) + "\n"
    + json.dumps({"timestamp": "2026-12-29T06:41:10.000000001Z", "session_id": SID2, "prompt": "another session's"}) + "\n"
    + json.dumps({"timestamp": "2026-12-29T07:30:37.575549838Z", "session_id": SID, "prompt": "and <b>this</b>?"}) + "\n")
check("with no process to say which, a Grok card's conversation is the newest session of its folder",
      m.transcript_for("proj-g", grok_cmd), "codex?file=grok:" + SID2)
mine = subprocess.Popen(["sleep", "60"], env=dict(os.environ, ROOST_NAME="proj-g"))
other = subprocess.Popen(["sleep", "60"], env=dict(os.environ, ROOST_NAME="projgk"))
try:
    time.sleep(0.2)
    (m.GROK_HOME / "active_sessions.json").write_text(json.dumps([
        {"session_id": SID2, "pid": other.pid, "cwd": str(src / "proj")}, {"session_id": SID, "pid": mine.pid, "cwd": str(src / "proj")},
        {"session_id": "../../etc", "pid": mine.pid}]))
    check("the session its own process has open, where Grok says which: not a newer one another card holds",
          m.transcript_for("proj-g", grok_cmd), "codex?file=grok:" + SID)
    check("and the other card gets the other", m.transcript_for("projgk", (dt / "projgk.cmd").read_text()), "codex?file=grok:" + SID2)
    other.kill(); other.wait()
    (m.GROK_HOME / "active_sessions.json").write_text(json.dumps([{"session_id": SID2, "pid": other.pid}, {"session_id": SID, "pid": mine.pid}]))
    check("a process that is gone holds nothing", m.transcript_for("projgk", (dt / "projgk.cmd").read_text()), "codex?file=grok:" + SID2)
finally:
    mine.kill(); other.kill()
check("the codex card beside it still has its own", m.transcript_for("proj", codex_cmd), "codex?file=" + roll.name)
check("a session is found by its id, and by nothing else", [m._codex_path("grok:" + SID), m._codex_path("grok:../x"), m._codex_path("grok:" + SID.replace("0", "9"))],
      [chat, None, None])
c = m.rollout_conv(chat)
check("the conversation is what was typed and what Grok said: not its rules, its reminders or its tool calls",
      c["rows"], [("user", "investigate this code"), ("assistant", "**Two files**, a.c and b.c."), ("user", "and <b>this</b>?")])
check("the rest is counted as hidden", c["hidden"], 4)
html, total = m.codex_html(chat, 30, conv=True)
check("rendered as the others are, markup in a message escaped", (total, "<strong>Two files</strong>" in html, "<b>this</b>" in html, "&lt;b&gt;this" in html),
      (3, True, False, True))
html, total = m.codex_html(chat, 30)
check("with tool calls asked for, the call and its output are there too", (total, "list_dir" in html, "- a.c" in html), (5, True, True))
turns = m.user_turns(chat, 0)
check("what was typed, with when, for settling a message sent from the page: this session's only",
      [(int(u["t"]), u["text"]) for u in turns], [(1798526456, "investigate this code"), (1798529437, "and <b>this</b>?")])
check("and only since the time asked", [u["text"] for u in m.user_turns(chat, 1798529000)], ["and <b>this</b>?"])
check("links in it are relative to the folder the session works in", m.transcript_base("grok:" + SID, chat, []), str(src / "proj"))

# --- what Grok is doing (level 3), from its own event log. With no process
# holding a session, proj-g's is the newest of the folder: SID2.
ev = gdir / SID2 / "events.jsonl"


def events(*types):
    ev.write_text("".join(json.dumps(dict({"ts": "2026-12-29T06:35:47.883Z", "type": t if isinstance(t, str) else t[0]},
                                          **({} if isinstance(t, str) else {"tool_name": t[1]}))) + "\n" for t in types))
    return (m.grok_state("proj-g", grok_cmd), m.session_ask("proj-g")["state"],
            {c["name"]: c for c in m.term_entries()}["term:proj-g"]["cc"], m.say_waiting("grok", "proj-g"))


check("a session with no event log is not known: not idle", (m.grok_state("proj-g", grok_cmd), m.session_ask("proj-g")["state"]), (("", ""), ""))
check("a turn started and not ended is work: said on the page, green on the card, and a message may be sent behind it",
      events("turn_started", "turn_ended", "turn_started", "loop_started", "phase_changed"), (("working", ""), "working", "busy", False))
check("a turn ended is idle", events("turn_started", "tool_started", "turn_ended"), (("idle", ""), "idle", "idle", False))
check("a permission asked for and already answered is still work",
      events("turn_started", ("permission_requested", "grep"), ("permission_resolved", "grep"), "tool_completed"), (("working", ""), "working", "busy", False))
check("one not yet answered is a question for the person: the card says so and a message is held back, as an Enter would answer it",
      events("turn_started", ("permission_requested", "grep"), ("permission_resolved", "grep"), ("permission_requested", "run_terminal_command")),
      (("waiting", "run_terminal_command"), "waiting", "waiting", True))
check("and the page says what it is asking about", m.session_ask("proj-g")["text"], "Grok Build is asking to use run_terminal_command, in the terminal")
check("a line that is not JSON, or half written, is passed over",
      (ev.write_text(ev.read_text() + '{"ts": "x", "type": "turn_en') and None, m.grok_state("proj-g", grok_cmd)[0])[1], "waiting")
check("the codex card beside it is still told by codex's own files", m.session_ask("proj")["state"], "waiting")

# --- Gemini's own conversation (level 2), from a file shaped as a real session's is
gem_cmd = "export ROOST_NAME=proj-m; cd %s && gemini" % (src / "proj")
(dt / "proj-m.cmd").write_text(gem_cmd)
check("a Gemini card in a folder Gemini has no session for has no conversation: not codex's, not Grok's", m.transcript_for("proj-m", gem_cmd), "")
gchats = m.GEMINI_HOME / "tmp" / "proj" / "chats"
gchats.mkdir(parents=True)
(m.GEMINI_HOME / "projects.json").write_text(json.dumps({"projects": {str(src / "proj"): "proj", str(src): "top"}}))
(m.GEMINI_HOME / "tmp" / "proj" / ".project_root").write_text(str(src / "proj") + "\n")
CTX = {"id": "d0", "timestamp": "2026-08-28T02:03:51.917Z", "type": "user",
       "content": [{"text": "<session_context>\nThis is the Gemini CLI. We are setting up the context for our chat."}]}
gf = gchats / "session-2026-08-28T02-03-0f0e0d0c.jsonl"
glines = [
    {"sessionId": "0f0e0d0c-2222-4333-a444-555566667777", "projectHash": "9f26", "startTime": "2026-08-28T02:03:51.917Z", "kind": "main"},
    {"$set": {"messages": [CTX], "lastUpdated": "2026-08-28T02:03:51.917Z"}},
    {"id": "ea", "timestamp": "2026-08-28T02:04:43.896Z", "type": "user", "content": [{"text": "Reply with <i>exactly</i> OK"}]},
    {"$set": {"lastUpdated": "2026-08-28T02:04:43.896Z"}},
    {"id": "35", "timestamp": "2026-08-28T02:04:47.164Z", "type": "gemini", "content": "**OK**", "model": "gemini-x",
     "thoughts": [{"subject": "Clarifying", "description": "thinking it over"}], "tokens": {"input": 7311, "output": 1},
     "toolCalls": [{"name": "read_file", "args": {"path": "a.c"}, "result": "int main"}]},
    {"id": "d8", "timestamp": "2026-08-28T02:04:54.532Z", "type": "info", "content": "Update successful!"}]
gf.write_text("".join(json.dumps(l) + "\n" for l in glines))
older = gchats / "session-2026-08-01T00-00-aaaaaaaa.jsonl"
older.write_text(json.dumps(glines[0]) + "\n")
os.utime(older, (time.time() - 9000, time.time() - 9000))
REF = "gemini:proj:" + gf.stem
check("a Gemini card's conversation is the newest session of the project Gemini files its folder under", m.transcript_for("proj-m", gem_cmd), "codex?file=" + REF)
check("found by its two names, and by nothing else",
      [m._codex_path(REF), m._codex_path("gemini:proj:../../x"), m._codex_path("gemini:../proj:" + gf.stem), m._codex_path("gemini:proj:session-nosuch")],
      [gf, None, None, None])
g = m.rollout_conv(gf)
check("the conversation is what was typed and what Gemini said: not its account of where it is, its notices or its tool calls",
      (g["rows"], g["hidden"]), ([("user", "Reply with <i>exactly</i> OK"), ("assistant", "**OK**")], 3))
check("each with the time it was said", g["ts"], ["2026-08-28T02:04:43.896Z", "2026-08-28T02:04:47.164Z"])
html, total = m.codex_html(gf, 30, conv=True)
check("rendered as the others are, markup in a message escaped", (total, "<strong>OK</strong>" in html, "<i>exactly" in html), (2, True, False))
html, total = m.codex_html(gf, 30)
check("with tool calls asked for, the call and its result are there", (total, "read_file" in html, "int main" in html), (4, True, True))
check("what was typed, with when, for settling a message sent from the page",
      [(int(u["t"]), u["text"]) for u in m.user_turns(gf, 0)], [(1787882683, "Reply with <i>exactly</i> OK")])
# Gemini writes the whole list of messages again: what was read is replaced, not added to.
with open(gf, "a") as fh:
    fh.write(json.dumps({"$set": {"messages": [CTX, dict(glines[2], content=[{"text": "a summary of before"}])]}}) + "\n")
    fh.write(json.dumps({"id": "n1", "timestamp": "2026-08-28T03:00:00.000Z", "type": "gemini", "content": "carrying on"}) + "\n")
g = m.rollout_conv(gf)
check("a conversation written again replaces what was read of it", (g["rows"], g["ts"]),
      ([("user", "a summary of before"), ("assistant", "carrying on")], ["2026-08-28T02:04:43.896Z", "2026-08-28T03:00:00.000Z"]))
check("links in it are relative to the folder the session works in", m.transcript_base(REF, gf, []), str(src / "proj"))
check("what Gemini is doing is not known yet: its card says so", {c["name"]: c for c in m.term_entries()}["term:proj-m"]["cc"], "unknown")
# --- what Gemini is doing, where its hooks run roost-watch: lines as roost-watch writes them
m.EVENTS = home / "events.jsonl"
newer = gchats / "session-2026-12-01T00-00-bbbbbbbb.jsonl"       # a newer session in the folder: another card's
newer.write_text(json.dumps(glines[0]) + "\n" + json.dumps(glines[2]) + "\n")


def hooks(*evs):
    with open(m.EVENTS, "a") as fh:
        for i, (who, ev, extra) in enumerate(evs):
            fh.write(json.dumps(dict({"at": time.time() + i, "event": ev, "session": "s", "cwd": str(src / "proj"), "name": who}, **extra)) + "\n")
    os.utime(m.EVENTS, (time.time() + hooks.n, time.time() + hooks.n)); hooks.n += 5      # a later file each time
    return (m.gemini_said("proj-m")[:2], m.session_ask("proj-m")["state"],
            {c["name"]: c for c in m.term_entries()}["term:proj-m"]["cc"], m.say_waiting("gemini", "proj-m"))


hooks.n = 5
check("(without a word from its hooks, the newest session of the folder is taken for the card's)",
      m.transcript_for("proj-m", gem_cmd), "codex?file=gemini:proj:" + newer.stem)
check("a turn begun is work", hooks(("proj-m", "SessionStart", {"transcript_path": str(gf)}), ("proj-m", "BeforeAgent", {})),
      (("working", ""), "working", "busy", False))
check("and the session its hooks named is the card's, not the folder's newest", m.transcript_for("proj-m", gem_cmd), "codex?file=" + REF)
check("a tool about to run, and one that has, are still work",
      hooks(("proj-m", "BeforeTool", {"tool": "read_file"}), ("proj-m", "AfterTool", {"tool": "read_file"})), (("working", ""), "working", "busy", False))
check("its question is waiting: the card and the page say so, naming the tool, and a message is held back",
      hooks(("proj-m", "BeforeTool", {"tool": "run_shell_command"}), ("proj-m", "Notification", {"tool": "run_shell_command", "notification_type": "ToolPermission"})),
      (("waiting", "run_shell_command"), "waiting", "waiting", True))
check("answered, it is work again", hooks(("proj-m", "AfterTool", {"tool": "run_shell_command"})), (("working", ""), "working", "busy", False))
check("another card's events are not this one's", hooks(("other-m", "Notification", {}), ("proj", "Stop", {})), (("working", ""), "working", "busy", False))
check("a turn ended is idle", hooks(("proj-m", "AfterAgent", {})), (("idle", ""), "idle", "idle", False))
m.EVENTS.write_text("")                                                   # the log has moved on past it
os.utime(m.EVENTS, (time.time() + 99, time.time() + 99))
check("what a quiet session last said is remembered when the log no longer holds it", m.gemini_said("proj-m")[0], "idle")
with open(m.EVENTS, "a") as fh:
    fh.write(json.dumps({"event": "SessionStart", "name": "proj-m", "transcript_path": "/etc/passwd"}) + "\n")
os.utime(m.EVENTS, (time.time() + 199, time.time() + 199))
check("a file its hooks name that is no Gemini session is not shown", m.transcript_for("proj-m", gem_cmd), "codex?file=gemini:proj:" + newer.stem)
check("and the Grok and codex cards beside it still show their own", (m.transcript_for("proj", codex_cmd), m.transcript_for("proj-g", grok_cmd)),
      ("codex?file=" + roll.name, "codex?file=grok:" + SID2))

# --- Pi's own conversation and state, from a file shaped as a real session's is
m.PI_HOME = home / ".pi" / "agent"
pi_cmd = "export ROOST_NAME=proj-pi; cd %s && pi" % (src / "proj")
(dt / "proj-pi.cmd").write_text(pi_cmd)
check("with no session of Pi's for its folder, a Pi card has no conversation and its state is not known",
      (m.transcript_for("proj-pi", pi_cmd), m.harness_state("pi", "proj-pi", pi_cmd)), ("", ("", "")))
pdir = m.PI_HOME / "sessions" / ("--" + str(src / "proj").strip("/").replace("/", "-") + "--")
pdir.mkdir(parents=True)
PID = "0a1b2c3d-5555-7666-8777-88889999aaaa"
pf = pdir / ("2026-12-30T17-54-22-348Z_%s.jsonl" % PID)


def pmsg(ts, role, content, **kw):
    return {"type": "message", "id": "x", "parentId": "y", "timestamp": ts, "message": dict({"role": role, "content": content}, **kw)}


plines = [
    {"type": "session", "version": 3, "id": PID, "timestamp": "2026-12-30T17:54:22.348Z", "cwd": str(src / "proj")},
    {"type": "model_change", "id": "d6", "timestamp": "2026-12-30T17:54:22.377Z", "provider": "openai", "modelId": "gpt-x"},
    pmsg("2026-12-30T17:54:36.730Z", "system", "", sections={"preamble": "You are a coding assistant"}),
    pmsg("2026-12-30T17:54:36.731Z", "user", [{"type": "text", "text": "hello <b>there</b>"}])]


def pwrite(*more):
    pf.write_text("".join(json.dumps(l) + "\n" for l in plines + list(more)))
    return m.pi_state(pi_cmd)


check("a message typed and not yet answered is work", pwrite(), "working")
check("a Pi card's conversation is the newest session of its folder", m.transcript_for("proj-pi", pi_cmd), "codex?file=pi:" + PID)
check("found by its id, and by nothing else", [m._codex_path("pi:" + PID), m._codex_path("pi:../x"), m._codex_path("pi:" + PID.replace("0", "9"))], [pf, None, None])
CALL = pmsg("2026-12-30T17:54:37.000Z", "assistant", [{"type": "thinking", "thinking": "hm"}, {"type": "text", "text": "Looking."},
                                                      {"type": "toolCall", "name": "read", "arguments": {"path": "a.c"}}], stopReason="toolUse")
RES = pmsg("2026-12-30T17:54:37.500Z", "toolResult", [{"type": "text", "text": "int main"}], toolName="read")
check("an answer that goes on to use a tool, and the tool's result, are still work", (pwrite(CALL), pwrite(CALL, RES)), ("working", "working"))
DONE = pmsg("2026-12-30T17:54:38.524Z", "assistant", [{"type": "text", "text": "Hi! **What** can I help you with?"}], stopReason="stop")
check("an answer that ends its turn is idle: on the page and on the card",
      (pwrite(CALL, RES, DONE), m.session_ask("proj-pi")["state"], {c["name"]: c for c in m.term_entries()}["term:proj-pi"]["cc"]), ("idle", "idle", "idle"))
c = m.rollout_conv(pf)
check("the conversation is what was typed and what Pi said: not its instructions, its thinking, its tool calls or their results",
      (c["rows"], c["hidden"]), ([("user", "hello <b>there</b>"), ("assistant", "Looking."), ("assistant", "Hi! **What** can I help you with?")], 4))
check("each with the time it was said", c["ts"], ["2026-12-30T17:54:36.731Z", "2026-12-30T17:54:37.000Z", "2026-12-30T17:54:38.524Z"])
html, total = m.codex_html(pf, 30, conv=True)
check("rendered as the others are, markup in a message escaped", (total, "<strong>What</strong>" in html, "<b>there" in html), (3, True, False))
html, total = m.codex_html(pf, 30)
check("with tool calls asked for, the call and its result are there", (total, '"path"' in html or "&quot;path&quot;" in html, "int main" in html), (5, True, True))
FAILED = pmsg("2026-12-30T17:55:00.000Z", "assistant", [], stopReason="error", errorMessage="401 no such key")
check("an answer that failed ends the turn", pwrite(CALL, RES, DONE, pmsg("2026-12-30T17:54:59.000Z", "user", "again"), FAILED), "idle")
check("and is shown as that, with the reason", m.rollout_conv(pf)["rows"][-2:], [("user", "again"), ("assistant", "**The request failed**: 401 no such key")])
check("what was typed, with when, for settling a message sent from the page",
      [(int(u["t"]), u["text"]) for u in m.user_turns(pf, 1798653280)], [(1798653299, "again")])
check("links in it are relative to the folder the session works in", m.transcript_base("pi:" + PID, pf, []), str(src / "proj"))

# --- OpenCode's own conversation and state, from a database shaped as a real one is
import sqlite3
m.OPENCODE_DB = home / "opencode" / "opencode.db"
m.OPENCODE_DB.parent.mkdir()
m._OC_CONV.clear()
oc_cmd = "export ROOST_NAME=proj-oc; cd %s && opencode" % (src / "proj")
(dt / "proj-oc.cmd").write_text(oc_cmd)
check("with no database, an OpenCode card has no conversation, and its state is not known",
      (m.transcript_for("proj-oc", oc_cmd), m.harness_state("opencode", "proj-oc", oc_cmd)), ("", ("", "")))
odb = sqlite3.connect(str(m.OPENCODE_DB))
odb.executescript("""
create table session (id text primary key, directory text, time_updated integer, time_archived integer);
create table message (id text primary key, session_id text, time_created integer, time_updated integer, data text);
create table part (id text primary key, message_id text, session_id text, time_created integer, time_updated integer, data text);
""")
OC, OC2, OC3 = "ses_0123456789abcdefABCDEFghij", "ses_aaaaaaaaaaaaaaaaaaaaaaaaaa", "ses_bbbbbbbbbbbbbbbbbbbbbbbbbb"


def oc_msg(mid, ses, at, data, parts=()):
    odb.execute("insert into message values (?,?,?,?,?)", (mid, ses, at, at, json.dumps(data)))
    for i, p in enumerate(parts):
        odb.execute("insert into part values (?,?,?,?,?,?)", ("%s-p%d" % (mid, i), mid, ses, at + i, at + i, json.dumps(p)))
    odb.commit()
    os.utime(m.OPENCODE_DB, (time.time() + oc_msg.n, time.time() + oc_msg.n)); oc_msg.n += 5      # written to: read again


oc_msg.n = 5
odb.execute("insert into session values (?,?,?,?)", (OC, str(src / "proj"), 2000, None))
odb.execute("insert into session values (?,?,?,?)", (OC2, str(src / "proj"), 9000, 1))        # newer, but archived
odb.execute("insert into session values (?,?,?,?)", (OC3, str(src), 9000, None))               # newer, another folder's
oc_msg("m1", OC, 1798656987235, {"role": "user", "time": {"created": 1798656987235}}, [{"type": "text", "text": "test2"}])
oc_msg("m2", OC, 1798656987243, {"role": "assistant", "time": {"created": 1798656987243, "completed": 1798656987362},
                                 "error": {"name": "APIError", "data": {"message": "invalid-argument: a <video> model is not available here"}}})
check("an OpenCode card's conversation is the newest session of its folder that is not archived", m.transcript_for("proj-oc", oc_cmd), "codex?file=opencode:" + OC)
ocp = m._codex_path("opencode:" + OC)
check("found by its id, and by nothing else: not an id that is not there, not something that is no id",
      [ocp, m._codex_path("opencode:ses_cccccccccccccccccccccccccc"), m._codex_path("opencode:../x"), m._codex_path("opencode:" + OC + "' or 1=1 --")],
      [m.OPENCODE_DB / OC, None, None, None])
c = m.rollout_conv(ocp)
check("an answer that failed is shown as what it is, with the reason: the thing a person needs to see",
      c["rows"], [("user", "test2"), ("assistant", "**The request failed** (APIError): invalid-argument: a <video> model is not available here")])
check("and a turn that failed is over: idle", (c["state"], m.session_ask("proj-oc")["state"], m.harness_state("opencode", "proj-oc", oc_cmd)), ("idle", "idle", ("idle", "")))
oc_msg("m3", OC, 1798657429725, {"role": "user", "time": {"created": 1798657429725}}, [{"type": "text", "text": "ggg"}])
check("a message typed and not yet answered is work", (m.rollout_conv(ocp)["state"], {c["name"]: c for c in m.term_entries()}["term:proj-oc"]["cc"]), ("working", "busy"))
oc_msg("m4", OC, 1798657429736, {"role": "assistant", "time": {"created": 1798657429736}},
       [{"type": "step-start"}, {"type": "reasoning", "text": "thinking about it"}, {"type": "tool", "tool": "read", "state": {"input": {"filePath": "a.c"}, "output": "int main"}}])
check("an answer still being written is work too", m.rollout_conv(ocp)["state"], "working")
odb.execute("update message set data = ? where id = 'm4'", (json.dumps({"role": "assistant", "time": {"created": 1798657429736, "completed": 1798657439251}, "finish": "stop"}),))
oc_msg("m4b", OC, 1798657439300, {"role": "system"}, [{"type": "text", "text": "not a part of the conversation"}])
odb.execute("insert into part values ('m4-p9','m4',?,?,?,?)", (OC, 1798657439012, 1798657439012, json.dumps({"type": "text", "text": "What do you **need**?"})))
odb.commit(); os.utime(m.OPENCODE_DB, (time.time() + 500, time.time() + 500))
c = m.rollout_conv(ocp)
check("the conversation is what was typed and what was answered: not its reasoning, its tool calls or its step marks",
      (c["rows"][2:], c["hidden"], c["state"]), ([("user", "ggg"), ("assistant", "What do you **need**?")], 2, "idle"))
check("each with the time it was said", c["ts"], ["2026-12-30T18:56:27.235Z", "2026-12-30T18:56:27.243Z", "2026-12-30T19:03:49.725Z", "2026-12-30T19:03:49.736Z"])
html, total = m.codex_html(ocp, 30, conv=True)
check("rendered as the others are, markup in a message escaped", (total, "<strong>need</strong>" in html, "<video>" in html, "&lt;video&gt;" in html), (4, True, False, True))
html, total = m.codex_html(ocp, 30)
check("with tool calls asked for, the call and its output are there", (total, "filePath" in html, "int main" in html), (6, True, True))
check("what was typed, with when, for settling a message sent from the page",
      [(int(u["t"]), u["text"]) for u in m.user_turns(ocp, 1798657000)], [(1798657429, "ggg")])
check("links in it are relative to the folder the session works in", m.transcript_base("opencode:" + OC, ocp, []), str(src / "proj"))
check("the codex, Grok and Gemini cards beside it still show their own",
      [m.transcript_for("proj", codex_cmd)[:19], m.transcript_for("proj-g", grok_cmd)[:16], m.transcript_for("proj-m", gem_cmd)[:18]],
      ["codex?file=rollout-", "codex?file=grok:", "codex?file=gemini:"])
odb.close()

# --- variants: a harness started with options of its own, defined in the config (rules 7 and 8)
def config(harnesses):
    cfg = json.loads(m.CONFIG.read_text()); cfg["harnesses"] = harnesses
    m.CONFIG.write_text(json.dumps(cfg))


OSS = {"name": "codex-oss", "harness": "codex", "args": "--oss", "label": "codex (local)"}
config(["grok", OSS, {"name": "grok-fast", "harness": "grok", "args": "-m fast"},
        {"name": "sonnet", "harness": "claude", "args": "--model x"},            # Claude Code's: not yet
        {"name": "gem", "harness": "gemini", "args": "-m y"},                   # of a harness that is off
        {"name": "bad name", "harness": "codex", "args": "--x"}, {"name": "nl", "harness": "codex", "args": "--x\nrm -rf /"},
        {"name": "codex", "harness": "codex", "args": "--y"}, {"name": "empty", "harness": "codex", "args": " "}, "emacs", 7])
check("the config's variants: well formed, of a harness that is on, not named as a harness is, and with no line break in their options",
      [(v["name"], v["harness"], v["args"], v["label"]) for v in m.harness_variants()],
      [("codex-oss", "codex", "--oss", "codex (local)"), ("grok-fast", "grok", "-m fast", "Grok Build -m fast")])
lst = {h["name"]: h for h in m.harness_list()}
check("they are listed beside the harnesses, on and not to be switched here, as what their harness is",
      [(lst[n]["label"], lst[n]["on"], lst[n]["fixed"], lst[n]["variant_of"], lst[n]["level"]) for n in ("codex-oss", "grok-fast")],
      [("codex (local)", True, True, "codex", 4), ("Grok Build -m fast", True, True, "grok", 3)])
name, err = m.add_session(str(src / "proj"), "proj-oss", "codex-oss")
oss_cmd = (dt / "proj-oss.cmd").read_text()
check("everything but Claude Code and codex is marked beta, a variant as its harness is",
      [n for n, h in lst.items() if h["beta"]], ["grok", "gemini", "pi", "copilot", "opencode", "opencode2", "grok-fast"])
check("a session of a variant starts its harness with the variant's options", (name, err, oss_cmd),
      ("term:proj-oss", "", "export ROOST_NAME=proj-oss; cd %s && codex --oss" % (src / "proj")))
check("and is its harness to everything else: recognised, and told by codex's own files", (m.ccmsg.harness_of_cmd(oss_cmd), m.session_ask("proj-oss")["kind"]), ("codex", "codex"))
cards = {c["name"]: c for c in m.term_entries()}
check("its card carries the variant's label; a plain codex card beside it is still codex",
      (cards["term:proj-oss"]["hlabel"], cards["term:proj-oss"]["harness"], cards["term:proj"]["hlabel"]), ("codex (local)", "codex", "codex"))
check("a fork to a variant takes its harness's letters", m.fork_session("term:proj", "codex-oss")[0], "term:projcx2")
check("options are the config's, never a page's: what is not a variant's name starts nothing",
      [m.add_session(str(src / "proj"), "x1", "codex --oss"), m.add_session(str(src / "proj"), "x2", "sonnet"), m.add_session(str(src / "proj"), "x3", "gem")],
      [("", "unknown agent")] * 3)
check("switching a harness at the cog keeps the variants the config defines", (m.harness_set("pi", True), [v["name"] for v in m.harness_variants()], m.harnesses_on()),
      ((True, "on"), ["codex-oss", "grok-fast"], ["claude", "codex", "grok", "pi"]))
config(["grok"])

# --- the script that puts roost's hooks into Gemini's settings: its owner's file
gh_home = Path(tempfile.mkdtemp(prefix="roost-gemhooks-"))
gs = gh_home / ".gemini" / "settings.json"
gs.parent.mkdir()
theirs = {"theme": "dark", "hooks": {"BeforeTool": [{"matcher": "write_file", "hooks": [{"type": "command", "command": "/x/mine.sh"}]}]}}
gs.write_text(json.dumps(theirs))


def gh(mode):
    r = subprocess.run(["bash", str(REPO / "scripts" / "gemini-hooks.sh"), mode], capture_output=True, text=True, env=dict(os.environ, HOME=str(gh_home)))
    cfg = json.loads(gs.read_text())
    cmds = sorted("%s %s %s" % (ev, g.get("matcher", ""), h["command"].rsplit("/", 1)[-1]) for ev, gl in cfg.get("hooks", {}).items() for g in gl for h in g["hooks"])
    return r.returncode, cfg, cmds


rc, cfg, cmds = gh("show")
check("asked to show, it changes nothing", (rc, cfg), (0, theirs))
rc, cfg, cmds = gh("install")
ALL = ["AfterAgent  roost-watch", "AfterTool .* roost-watch", "BeforeAgent  roost-watch", "BeforeTool .* roost-watch",
       "BeforeTool run_shell_command roost-guard --exit2", "BeforeTool write_file mine.sh", "Notification  roost-watch", "SessionStart  roost-watch"]
check("installed: the sensor on a turn, a tool call and its question, the guard before the shell tool -- beside the hook that was there",
      (rc, cmds, cfg["theme"]), (0, ALL, "dark"))
check("the file as it was is kept beside it", [json.loads(p.read_text()) for p in gs.parent.glob("settings.json.before-roost-*")], [theirs])
check("installed twice, nothing is there twice", gh("install")[2], ALL)
check("removed, only roost's are gone", gh("remove")[1], theirs)
gs.write_text("{not json")
r = subprocess.run(["bash", str(REPO / "scripts" / "gemini-hooks.sh"), "install"], capture_output=True, text=True, env=dict(os.environ, HOME=str(gh_home)))
check("a settings file it cannot read is left alone", (r.returncode != 0, gs.read_text()), (True, "{not json"))

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

"""The agents' hooks and the handoff tool, run the way an agent runs them.

roost-guard and roost-watch are programs an agent starts before a tool call,
with the call as JSON on stdin; what they print and how they exit is the
whole interface. Their own --test covers the rules as functions. This runs
the programs: a payload in either agent's shape goes in, and the decision,
the exit code, the log line and the policy files are what is checked. Then
roost-handoff, through its command line.

Each runs with a scratch HOME, so nothing here reads or writes the real
logs. Run: python3 tests/hooks_e2e.py
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GUARD, WATCH, HANDOFF = (str(REPO / "src" / n) for n in ("roost-guard", "roost-watch", "roost-handoff"))
ok = True


def check(label, got, want=True):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


def run(prog, args=(), stdin="", home=None, cwd=None, env=None):
    e = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home)}
    for k in ("ROOST_COV", "PYTHONPATH"):                 # coverage, when asked for
        if os.environ.get(k):
            e[k] = os.environ[k]
    e.update(env or {})
    r = subprocess.run([sys.executable, prog] + list(args), input=stdin, capture_output=True,
                       text=True, cwd=str(cwd or home), env=e, timeout=60)
    return r.returncode, r.stdout, r.stderr


def decision(out):
    try:
        h = json.loads(out)["hookSpecificOutput"]
        return h["permissionDecision"], h["permissionDecisionReason"], h["hookEventName"]
    except (ValueError, KeyError):
        return ("none", out, "")


def claude(cmd, tool="Bash", session="s1"):
    return json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool, "session_id": session,
                       "cwd": "/work", "tool_input": {"command": cmd}})


print("roost-guard, as a PreToolUse hook")
home = Path(tempfile.mkdtemp(prefix="roost-hooks-"))
rc, out, err = run(GUARD, stdin=claude("cd /tmp && ls"), home=home)
d = decision(out)
check("two commands joined are refused, in the hook's own JSON", (rc, d[0], d[2]), (0, "deny", "PreToolUse"))
check("with what to do instead", "tmp/ro" in d[1] and "Are the instructions not clear?" in d[1])
check("and nothing on stderr for an agent that reads the JSON", err, "")
rc, out, err = run(GUARD, stdin=claude("git -C ../x status"), home=home)
check("an allowed command says nothing at all, and exits 0", (rc, out, err), (0, "", ""))
rc, out, err = run(GUARD, stdin=claude("bash tmp/rw/fix.sh arg"), home=home)
check("as does a script under tmp/", (rc, out), (0, ""))
rc, out, err = run(GUARD, stdin=claude("rm -rf build"), home=home)
check("a destructive command is sent to a person, not refused", decision(out)[0], "ask")
rc, out, err = run(GUARD, ["--exit2"], stdin=claude("ls -la"), home=home)
check("with --exit2 a refusal is exit 2 and the reason on stderr (codex)", (rc, "one-off" in err or "script" in err), (2, True))
rc, out, err = run(GUARD, ["--exit2"], stdin=claude("git status"), home=home)
check("and an allowed command is still exit 0", rc, 0)
rc, out, err = run(GUARD, stdin=claude("cat /etc/passwd && rm x", tool="Write"), home=home)
check("a tool that is not the shell is not its business", (rc, out), (0, ""))
rc, out, err = run(GUARD, stdin=json.dumps({"tool": "shell", "session": "c1", "cwd": "/w",
                                            "command": ["bash", "-lc", "ps aux | grep x | wc -l"]}), home=home)
check("codex's shape, the command as argv inside bash -lc, is judged the same", decision(out)[0], "deny")
# Grok Build runs the hooks in Claude Code's settings, with its own name for
# the shell tool: as recorded from a real session.
rc, out, err = run(GUARD, stdin=claude("ls -la", tool="run_terminal_command"), home=home)
check("Grok's shell tool is judged as any agent's: a one-off is refused", decision(out)[0], "deny")
rc, out, err = run(GUARD, stdin=claude("git status", tool="run_terminal_command"), home=home)
check("and an allowed command of its passes", (rc, out), (0, ""))
rc, out, err = run(GUARD, stdin=claude("ls -la", tool="run_shell_command"), home=home)
check("Gemini's shell tool too", decision(out)[0], "deny")
rc, out, err = run(GUARD, stdin=claude("ls -la", tool="read_file"), home=home)
check("another tool of theirs is still not its business", (rc, out), (0, ""))
rc, out, err = run(GUARD, stdin=json.dumps({"tool_name": "Bash", "tool_input": {"command": ["git", "status"]}}), home=home)
check("a command given as a list of words is read as its words", (rc, out), (0, ""))
for label, raw in (("nothing", ""), ("an empty object", "{}"), ("a list", "[1, 2]"), ("a number", "7"),
                   ("a command that is a number", json.dumps({"tool_name": "Bash", "tool_input": {"command": 5}})),
                   ("tool_input that is a string", json.dumps({"tool_name": "Bash", "tool_input": "ls"}))):
    rc, out, err = run(GUARD, stdin=raw, home=home)
    check("given %s it does not crash, and blocks nothing by accident" % label,
          (rc, "Traceback" in err, decision(out)[0] in ("none", "deny")), (0, False, True))
log = home / ".roost" / "guard.jsonl"
lines = [json.loads(l) for l in log.read_text().splitlines()]
check("every refusal is one line in the log: rule, decision, command, session",
      [(l["rule"], l["decision"], l["session"]) for l in lines[:2]], [("compound", "deny", "s1"), ("destructive", "ask", "s1")])
check("an allowed command is not logged", any(l["cmd"].startswith("git") for l in lines), False)
check("the log's folder is private", oct((home / ".roost").stat().st_mode & 0o777), "0o700")
rc, out, err = run(GUARD, stdin=claude("cd /tmp && ls"), home=home)
check("a repeat says how many times it has been said", "refusal" in decision(out)[1] and decision(out)[0] == "deny")

work = home / "proj"
work.mkdir()
(work / ".roost-guard.json").write_text(json.dumps({"off": ["one-off", "read-tools"]}))
rc, out, err = run(GUARD, stdin=claude("ls"), home=home, cwd=work)
check("a project's policy turns a rule off there", (rc, out), (0, ""))
rc, out, err = run(GUARD, stdin=claude("ls"), home=home)
check("and only there", decision(out)[0], "deny")
(work / ".roost-guard.json").write_text(json.dumps({"ro_sandbox": True}))
rc, out, err = run(GUARD, stdin=claude("bash tmp/ro/check.sh"), home=home, cwd=work)
check("with ro_sandbox, a read-only script run bare is refused, naming the launcher",
      (decision(out)[0], "roost-ro tmp/ro/check.sh" in decision(out)[1]), ("deny", True))
rc, out, err = run(GUARD, stdin=claude("src/roost-ro tmp/ro/check.sh"), home=home, cwd=work)
check("and through the launcher it runs", (rc, out), (0, ""))
(home / ".roost" / "guard.json").write_text(json.dumps({"escalate_after": 1}))
rc, out, err = run(GUARD, stdin=claude("cd /tmp && ls"), home=home)
check("a machine's policy can bring back asking a person after repeats", decision(out)[0], "ask")
(home / ".roost" / "guard.json").write_text("{ not json")
rc, out, err = run(GUARD, stdin=claude("cd /tmp && ls"), home=home)
check("a policy file that is not JSON is ignored, not fatal", (rc, decision(out)[0]), (0, "deny"))
rc, out, err = run(GUARD, ["--explain"], stdin="cd /tmp && ls", home=home)
check("--explain says what it would decide, for a person", out.split()[:2], ["deny", "compound"])
rc, out, err = run(GUARD, ["--install"], home=home)
check("--install says where to wire it", "PreToolUse" in out and rc == 0)

print("roost-watch, the sensor")
home = Path(tempfile.mkdtemp(prefix="roost-hooks-"))
ev = home / ".roost" / "events.jsonl"
payload = {"hook_event_name": "PostToolUse", "session_id": "sid-1", "cwd": "/work", "tool_name": "Edit",
           "tool_use_id": "toolu_9", "permission_mode": "auto",
           "tool_input": {"file_path": "docs/a.md", "old_string": "SECRET-OLD", "new_string": "SECRET-NEW"}}
rc, out, err = run(WATCH, stdin=json.dumps(payload), home=home, env={"ROOST_NAME": "alpha2"})
check("it prints nothing and exits 0: it decides nothing", (rc, out, err), (0, "", ""))
rec = json.loads(ev.read_text().splitlines()[-1])
check("one line: the event, the session, the tool, the roost name",
      [rec.get(k) for k in ("event", "session", "tool", "name", "cwd", "id", "permission_mode")],
      ["PostToolUse", "sid-1", "Edit", "alpha2", "/work", "toolu_9", "auto"])
check("and the file the call wrote, as a full path", rec.get("files"), ["/work/docs/a.md"])
check("but none of what was written", "SECRET" in ev.read_text(), False)
check("the log is in a private folder", oct((home / ".roost").stat().st_mode & 0o777), "0o700")
for name, why in (("bad name", "a space"), ("../x", "a path"), ("x" * 65, "65 characters"), ("", "nothing")):
    run(WATCH, stdin=json.dumps(payload), home=home, env={"ROOST_NAME": name})
    check("a ROOST_NAME that is %s is not written down" % why, "name" in json.loads(ev.read_text().splitlines()[-1]), False)
run(WATCH, stdin=json.dumps({"hook_event_name": "PreToolUse", "tool_name": "shell",
                             "tool_input": {"command": ["bash", "-lc", "x" * 900]}}), home=home)
rec = json.loads(ev.read_text().splitlines()[-1])
check("a command given as words is joined, and cut at 400 characters",
      (len(rec["cmd"]), rec["cmd"][:10]), (400, "bash -lc x"))
for label, raw, want in (("not JSON", "this is not json", "unparsed"), ("a list", "[1]", "unparsed"), ("nothing", "", "unparsed")):
    rc, out, err = run(WATCH, stdin=raw, home=home)
    check("given %s it still exits 0 in silence, and says so in the log" % label,
          (rc, out, "Traceback" in err, json.loads(ev.read_text().splitlines()[-1])["event"]), (0, "", False, want))
before = len(ev.read_text().splitlines())
with ev.open("ab") as fh:
    fh.truncate((8 << 20) + 10)                 # past its cap, without writing 8 MB
run(WATCH, stdin=json.dumps(payload), home=home)
check("past its cap the log becomes the one previous file, and a new one starts",
      (ev.with_suffix(".jsonl.old").exists(), len(ev.read_text().splitlines())), (True, 1))
rc, out, err = run(WATCH, ["--tail"], home=home)
check("--tail shows the events for a person", (rc, "PostToolUse" in out, "Edit" in out), (0, True, True))
# The brief (docs/brief.md): the one thing it says, as a session of roost's starts.
(home / ".dtach").mkdir()
(home / ".dtach" / "work-cx.cmd").write_text("export ROOST_NAME=work-cx; cd /work && codex --oss\n")
(home / ".dtach" / "work2.cmd").write_text("export ROOST_NAME=work2; cd /work && claude --resume abc\n")
(home / ".dtach" / "work-gm.cmd").write_text("export ROOST_NAME=work-gm; cd /codex && gemini\n")
start = json.dumps({"hook_event_name": "SessionStart", "session_id": "sid-2", "cwd": "/work", "source": "startup"})


def told(name):
    rc, out, err = run(WATCH, stdin=start, home=home, env={"ROOST_NAME": name} if name is not None else {})
    try:
        o = json.loads(out) if out else {}
    except ValueError:
        o = {"bad": out}
    h = o.get("hookSpecificOutput") or {}
    return rc, err, h.get("hookEventName"), h.get("additionalContext") or "", sorted(o)


rc, err, evname, text, keys = told("work-cx")
check("as a session roost started begins, it is told what roost is: as context, in the hook's own JSON, and nothing else",
      (rc, err, evname, keys), (0, "", "SessionStart", ["hookSpecificOutput"]))
check("who it is there, and that a path is a link", ("@work-cx" in text, "link" in text), (True, True))
check("a codex session is told how to offer a goal: a line of its own beginning /goal", "`/goal `" in text and "Set goal" in text)
check("in a few lines: every session pays for them", len(text) < 1000 and text.count("\n") <= 4)
check("and how to offer a message for another session: a block beginning /tell @name, sent by its owner",
      ("`/tell @<session>`" in text, "Send to" in text, "/tell" in told("work-gm")[3]), (True, True, True))
check("a Claude Code session is told the same: it has a goal of its own, and a goal line", ("@work2" in told("work2")[3], "`/goal `" in told("work2")[3]), (True, True))
check("a harness with no goal line is told the rest without it, though it works in a folder called codex",
      ("@work-gm" in told("work-gm")[3], "/goal" in told("work-gm")[3]), (True, False))
check("the start is still written down", json.loads(ev.read_text().splitlines()[-1])["event"], "SessionStart")
check("a session roost did not start is told nothing", [told(None)[3:], told("no-such-card")[3:], told("../x")[3:]], [("", [])] * 3)
rc, out, err = run(WATCH, stdin=json.dumps(dict(json.loads(start), hook_event_name="PreToolUse")), home=home, env={"ROOST_NAME": "work-cx"})
check("and at no other moment does it say anything", (rc, out), (0, ""))
# A session already running is told with its next tool result, once: it
# reads only its own folder and cannot be pointed at a file of roost's.
post = json.dumps(dict(json.loads(start), hook_event_name="PostToolUse", tool_name="Bash"))


def after(name):
    rc, out, err = run(WATCH, stdin=post, home=home, env={"ROOST_NAME": name})
    h = (json.loads(out) if out else {}).get("hookSpecificOutput") or {}
    return rc, h.get("hookEventName", ""), h.get("additionalContext") or ""


check("a session told at its start is not told again with a tool's result", after("work-cx"), (0, "", ""))
(home / ".roost" / "briefed" / "work-cx").write_text("an older brief's digest\n")
rc, evname, text2 = after("work-cx")
check("one told an older brief -- or never -- is told the present one with its next tool result, as that event's context",
      (rc, evname, text2.endswith(text), "nothing to do about it now" in text2), (0, "PostToolUse", True, True))
check("once: the tool call after that says nothing", after("work-cx"), (0, "", ""))
(home / ".roost" / "briefed" / "work2").unlink()
check("a Claude Code session the same", (after("work2")[1], after("work2")[1]), ("PostToolUse", ""))
(home / ".roost" / "briefed" / "work-gm").unlink()
check("another harness is not known to take context there, and is sent none", after("work-gm"), (0, "", ""))
check("nor a session roost did not start", run(WATCH, stdin=post, home=home)[1], "")
# It cannot be marked as told: then it is not told, rather than with every tool call.
(home / ".roost" / "briefed" / "work-cx").unlink()
os.chmod(home / ".roost" / "briefed", 0o500)
check("where it cannot be written down that it was told, it is not told at all", after("work-cx"), (0, "", ""))
os.chmod(home / ".roost" / "briefed", 0o700)
rc, out, err = run(WATCH, ["--brief", "work-cx"], home=home)
check("--brief shows a person what a session would be told", (rc, "@work-cx" in out), (0, True))
ro = Path(tempfile.mkdtemp(prefix="roost-hooks-"))
(ro / ".roost").write_text("a file where the folder should be")
rc, out, err = run(WATCH, stdin=json.dumps(payload), home=ro)
check("with nowhere to write it is silent and exits 0: a sensor that fails is not fatal", (rc, out), (0, ""))

print("roost-handoff")
rc, out, err = run(HANDOFF, ["--test"], home=home)
check("its own cases pass", (rc, "all checks passed" in out), (0, True))
repo = Path(tempfile.mkdtemp(prefix="roost-hooks-"))
(repo / ".git").mkdir()
(repo / "deep" / "er").mkdir(parents=True)
rc, out, err = run(HANDOFF, ["latest"], home=home, cwd=repo)
check("with no handoffs yet, it says so", (rc, "no handoffs" in err), (1, True))
rc, out, err = run(HANDOFF, ["new", "--to", "codex", "--from", "claude", "--body", "did the thing"], home=home, cwd=repo)
first = Path(out.strip())
check("a first handoff is number 0001, named for who and to whom",
      (rc, first.name[:5], first.name.endswith("-claude-to-codex.md"), first.parent == repo / "handoffs"), (0, "0001-", True, True))
check("and holds the body under its header", "did the thing" in first.read_text() and "The first of this series" in first.read_text())
rc, out, err = run(HANDOFF, ["new", "--to", "claude"], home=home, cwd=repo / "deep" / "er", env={"ROOST_NAME": "codex"})
second = Path(out.strip())
check("the next, from a folder deep inside, joins the same sequence as 0002, from $ROOST_NAME",
      (second.name[:5], second.parent, "-codex-to-claude.md" in second.name), ("0002-", repo / "handoffs", True))
check("and names the one before it", "Previous: 0001 (claude → codex)" in second.read_text())
rc, out, err = run(HANDOFF, ["latest"], home=home, cwd=repo)
check("latest says whose turn it is", (rc, "whose turn: claude" in out, "0002" in out), (0, True, True))
rc, out, err = run(HANDOFF, ["list"], home=home, cwd=repo)
check("list shows the earlier ones too", "0001" in out and "0002" in out)
for args, why in ((["new", "--to", "codex", "--from", "codex"], "to itself"),
                  (["new", "--to", "../etc", "--from", "a"], "to a name that is a path"),
                  (["new", "--to", "b"], "from nobody")):
    rc, out, err = run(HANDOFF, args, home=home, cwd=repo)
    check("a handoff %s is refused" % why, (rc, out), (2, ""))
check("and none of those made a file", len(list((repo / "handoffs").iterdir())), 2)
(repo / "handoffs" / "HANDOFF.md").write_text("the old kind\n")
rc, out, err = run(HANDOFF, ["list"], home=home, cwd=repo)
check("a file that cannot be ordered is reported, not hidden", "HANDOFF.md" in out and "cannot be ordered" in out)
outside = Path(tempfile.mkdtemp(prefix="roost-hooks-"))
(outside / "handoffs").mkdir()
inner = outside / "repo2"
(inner / ".git").mkdir(parents=True)
rc, out, err = run(HANDOFF, ["latest"], home=home, cwd=inner)
check("it does not climb out of the repository to somebody else's handoffs", rc, 1)

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

"""ccmsg: what one agent's message becomes on its way into another.

A message here is keystrokes in somebody else's terminal, and its text is
often another agent's answer, quoting whatever that agent read. So: what is
taken out of it, what frames it, who it may reach, and that a forward says
where it came from and goes one hop only.
Run: python3 tests/ccmsg_unit.py
"""
import importlib.machinery
import importlib.util
import io
import json
import os
import socket
import sys
import tempfile
import threading
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_loader("ccmsg", importlib.machinery.SourceFileLoader(
    "ccmsg", str(REPO / "src" / "ccmsg")))
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)
ok = True


def check(label, got, want=True):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


print("harnesses: what is an agent, and which one a definition starts")
A = c._is_agent
check("an agent's own process is one, by its name", [A("claude", ["claude"]), A("codex", ["codex"]), A("grok", ["/h/.grok/bin/grok"])], [True] * 3)
check("node is one when it is running an agent's script",
      [A("node", ["node", "/h/.local/bin/grok"]), A("node", ["/usr/bin/node", "--max-old-space-size=64", "/h/.local/bin/gemini"]),
       A("node", ["node", "/h/x/node_modules/@anthropic-ai/claude-code/cli.js"])], [True] * 3)
check("and not otherwise: node alone, another script, a name that only starts like one",
      [A("node", ["node"]), A("node", ["node", "server.js"]), A("node", ["node", "/h/grokking.js"]),
       A("node", ["node", "/h/gemini-proxy"]), A("node", ["node", "/h/bin/grok", "--x"])], [False, False, False, False, True])
check("a shell is never one, whatever it was asked to run", [A("bash", ["bash", "-lc", "grok"]), A("sh", ["sh", "-c", "gemini"])], [False, False])
check("a process that only has the name inside its own is not one", [A("grokd", ["grokd"]), A("mygemini", ["mygemini"])], [False, False])
H = c.harness_of_cmd
check("a definition is the harness whose program it starts",
      [H("cd /x && claude --resume a"), H("export ROOST_NAME=n; cd /x && codex"), H("cd /x && grok"), H("cd /x && gemini -m y"),
       H("cd /x && codex --oss")], ["claude", "codex", "grok", "gemini", "codex"])
check("and none when it only mentions one, or starts something else",
      [H("cd /x && echo grok"), H("cd /x && bash"), H("cd /grok && ls"), H("cd /x && grokking"), H("")], [""] * 5)
check("a name may be given with any harness in front of it", sorted(c.HARNESSES),
      ["claude", "codex", "copilot", "gemini", "grok", "opencode", "opencode2", "pi"])
check("OpenCode's process is called opencode, and a definition that starts it is OpenCode's; OpenCode 2 is opencode2, and each is its own",
      [A("opencode", ["opencode"]), A("opencode2", ["opencode2"]), A("opencode3", ["opencode3"]), A("node", ["node", "/h/opencode-helper.js"]),
       H("cd /x && opencode"), H("cd /x && opencode2"), H("cd /x && opencode2 --model y"), H("cd /opencode && ls")],
      [True, True, False, False, "opencode", "opencode2", "opencode2", ""])
check("a program whose name only begins with a harness's is not that harness",
      [H("cd /x && pi-hole status"), H("cd /x && codex.sh"), H("cd /x && codex --oss"), H("cd /x && grok2")], ["", "", "codex", ""])
check("Copilot CLI is node running a script called copilot, and a definition that starts it",
      [A("node", ["node", "/h/.local/bin/copilot"]), A("node", ["node", "/h/copilot-proxy.js"]), A("MainThread", ["/h/x/copilot-linux-x64/copilot"]),
       H("cd /x && copilot"), H("cd /x && gh copilot"), H("cd /copilot && ls")], [True, False, False, "copilot", "", ""])
check("Pi's process is called pi, and is one: as a definition starts it, and not what only begins or ends so",
      [A("pi", ["pi"]), A("node", ["node", "/h/.local/bin/pi"]), A("pip", ["pip", "install"]), A("node", ["node", "/h/bin/pip"]),
       A("node", ["node", "/h/api"]), H("cd /x && pi"), H("cd /x && pip install y"), H("cd /pi && ls"), H("cd /x && pi --model z")],
      [True, True, False, False, False, "pi", "", "", "pi"])

tmp = Path(tempfile.mkdtemp(prefix="roost-ccmsg-"))
TARGETS = [("claude", "alpha2", "alpha-name", "dtach"), ("codex", "beta", "", "dtach"), ("claude", "old2", "", "tmux")]
c.targets = lambda: TARGETS
sent = []
c.send_dtach = lambda name, text: sent.append(("dtach", name, text))
c.send_tmux = lambda name, text: sent.append(("tmux", name, text))

print("send: what reaches the other terminal")
okk, detail = c.send("alpha2", "one\ntwo\x1b[201~ three\x03\x00 four\t five\x7f")
check("every control character becomes a space: no early Enter, no escape, no ^C",
      sent[-1], ("dtach", "alpha2", "one two [201~ three   four  five"))
check("and it says where it went", (okk, detail), (True, "sent to claude:alpha2 (dtach)"))
check("a session is reached by its alias too", c.send("alpha-name", "hi")[0] and sent[-1][1], "alpha2")
check("a tmux session goes the tmux way", c.send("old2", "hi")[0] and sent[-1][0], "tmux")
n = len(sent)
check("a message of nothing but control characters is empty, and refused", c.send("alpha2", "\n\x1b\t "), (False, "empty message"))
check("a name nobody has is refused, with the reason", c.send("nobody", "hi"), (False, "no session called 'nobody'"))
check("and neither typed anything", len(sent), n)


def boom(name, text):
    raise ConnectionRefusedError("socket gone")


keep = c.send_dtach
c.send_dtach = boom
r = c.send("alpha2", "hi")
check("a session whose socket is gone is a refusal, not a crash", (r[0], "socket gone" in r[1]), (False, True))
c.send_dtach = keep

print("the bytes a dtach session gets")
real = importlib.util.module_from_spec(spec)
spec.loader.exec_module(real)                     # an untouched copy, for the real senders
pushed, naps = [], []
real._push = lambda sock, data: pushed.append((Path(sock).name, data))
real.time.sleep = lambda s: naps.append(s)
real.DTACH = tmp
real.send_dtach("beta", "hello there")
check("one bracketed paste, then the Enter on its own",
      pushed, [("beta", b"\x1b[200~hello there\x1b[201~"), ("beta", b"\r")])
check("after the pause codex needs to tell an Enter from more typing", naps, [real.SUBMIT_GAP_S])

sock_path = tmp / "s.sock"
srv = socket.socket(socket.AF_UNIX)
srv.bind(str(sock_path))
srv.listen(1)
got = []


def accept():
    conn, _ = srv.accept()
    while True:
        b = conn.recv(65536)
        if not b:
            break
        got.append(b)
    conn.close()


th = threading.Thread(target=accept)
th.start()
spec.loader.exec_module(real)
payload = b"x" * (real.PUSH_MAX + 3)
real._push(sock_path, payload)
th.join(5)
wire = b"".join(got)
frame = 2 + real.PUSH_MAX
check("dtach's own framing: a push packet per chunk, its length, padded to the packet size",
      (len(wire), wire[0], wire[1], wire[frame], wire[frame + 1], wire[frame + 2:frame + 5], set(wire[frame + 5:])),
      (2 * frame, real.MSG_PUSH, real.PUSH_MAX, real.MSG_PUSH, 3, b"xxx", {0}))

print("whoami")
for k in ("ROOST_NAME", "CCRC_NAME", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID"):
    os.environ.pop(k, None)
os.environ["ROOST_NAME"] = "alpha2"
check("a session knows its name from what it was started with", c.whoami(), "alpha2")
os.environ.pop("ROOST_NAME")
os.environ["CCRC_NAME"] = "old2"
check("or from the name that variable had before the rename", c.whoami(), "old2")
os.environ.pop("CCRC_NAME")
c.cwd_of = lambda name, kind: os.getcwd() if name in ("alpha2", "beta") else "/elsewhere"
check("with neither, a codex session is found by its folder", c.whoami(), "beta")
os.environ["CLAUDECODE"] = "1"
check("and a Claude one sharing that folder is told apart by which agent is asking", c.whoami(), "alpha2")
os.environ.pop("CLAUDECODE")
c.cwd_of = lambda name, kind: "/elsewhere"
check("a session in no known folder does not know", c.whoami(), "")

print("the last thing said, from a transcript")
cl = tmp / "claude.jsonl"
cl.write_text("\n".join([
    json.dumps({"type": "user", "message": {"content": "first question"}}),
    json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "an early answer"}]}}),
    "this line is not json",
    json.dumps(["a", "list"]),
    json.dumps({"type": "assistant", "message": "not a dict"}),
    json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}}),
    json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "  the last answer  "},
                                                              {"type": "tool_use", "name": "Edit"}]}}),
    json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "x"}]}}),
    json.dumps({"type": "user", "message": {"content": [{"type": "text", "text": "[forwarded by @beta] do this"}]}}),
]) + "\n")
check("Claude: the newest text an assistant line holds, past tool calls and broken lines",
      c._last_assistant_claude(cl), "the last answer")
check("Claude: the newest thing a person (or a forward) said", c._last_user_claude(cl), "[forwarded by @beta] do this")
cx = tmp / "codex.jsonl"
cx.write_text("\n".join([
    json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user",
                                                    "content": [{"type": "input_text", "text": "asked"}]}}),
    json.dumps({"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                                    "content": [{"type": "output_text", "text": "part one, "},
                                                                {"type": "output_text", "text": "part two"}]}}),
    json.dumps({"type": "response_item", "payload": "not a dict"}),
    json.dumps({"type": "event_msg", "payload": {"type": "token_count"}}),
    "{broken",
]) + "\n")
check("codex: the parts of its newest answer, joined", c._last_assistant_codex(cx), "part one, part two")
check("codex: the newest thing a person said", c._last_user_codex(cx), "asked")
check("a transcript that is not there says nothing", c._last_assistant_claude(tmp / "nosuch.jsonl"), "")
big = tmp / "big.jsonl"
with big.open("w") as fh:
    fh.write(json.dumps({"type": "assistant", "message": {"content": "from long ago"}}) + "\n")
    fh.write("x" * (c.TAIL + 10) + "\n")
    fh.write(json.dumps({"type": "assistant", "message": {"content": "the recent one"}}) + "\n")
check("only the end of a long transcript is read", c._last_assistant_claude(big), "the recent one")

print("forward")
files = {"alpha2": cl, "beta": cx}
c.transcript_of = lambda name, kind: files.get(name)
os.environ["ROOST_NAME"] = "beta"
okk, detail = c.forward("@alpha2")
check("this session's last answer goes to the target, saying who it is from",
      (okk, sent[-1]), (True, ("dtach", "alpha2", "[forwarded by @beta] part one, part two")))
okk, detail = c.forward("@alpha2", dry=True)
check("--dry-run says what it would send and to whom, and sends nothing",
      (okk, "would send to @alpha2 (claude via dtach)" in detail, "[forwarded by @beta] part one, part two" in detail), (True, True, True))
n = len(sent)
okk, detail = c.forward("@beta", source="@alpha2")
check("a session working on something forwarded to it does not forward on: one hop only",
      (okk, "one hop only" in detail, len(sent)), (False, True, n))
okk, detail = c.forward("@beta", source="@alpha2", force=True)
check("unless forced", (okk, sent[-1][2]), (True, "[forwarded by @alpha2] the last answer"))
cl.write_text(cl.read_text() + json.dumps({"type": "user", "message": {"content": "[handed over by @x] older wording"}}) + "\n")
check("the older marker counts as a forward too", c.arrived_by_forward("alpha2", "claude"), True)
os.environ.pop("ROOST_NAME")
c.cwd_of = lambda name, kind: "/elsewhere"
okk, detail = c.forward("@alpha2")
check("a session that cannot tell who it is forwards nothing, and says how to fix that",
      (okk, "--from @name" in detail), (False, True))
check("a source that is no session is refused", c.forward("@alpha2", source="@nobody"), (False, "source: no session called 'nobody'"))
check("as is a target that is none, on a dry run", c.forward("@nobody", source="@beta", dry=True)[1], "target: no session called 'nobody'")
files["beta"] = tmp / "empty.jsonl"
files["beta"].write_text("")
check("a session that has said nothing has nothing to forward", c.forward("@alpha2", source="@beta"),
      (False, "@beta has not said anything to hand over"))

print("the command line")


def cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = c.main(["ccmsg"] + list(argv))
    return rc, out.getvalue(), err.getvalue()


os.environ["ROOST_NAME"] = "beta"
check("no arguments: the help", cli()[0] == 0 and "ccmsg" in cli()[1])
rc, out, err = cli("--list")
check("--list: every session, marking this one", (rc, "@alpha2" in out, [l for l in out.splitlines() if "<- you" in l][0].split()[0]), (0, True, "@beta"))
check("whoami", cli("whoami")[:2], (0, "@beta\n"))
rc, out, err = cli("alpha2", "two", "words")
check("a message is its words joined, and success goes to stdout", (rc, sent[-1][2], "sent to" in out, err), (0, "two words", True, ""))
rc, out, err = cli("nobody", "hi")
check("a refusal is exit 1, on stderr", (rc, out, "no session called" in err), (1, "", True))
check("a session with no message is a usage error", cli("alpha2")[0], 2)
check("as is forward with no target", cli("forward")[0], 2)
files["beta"] = cx
rc, out, err = cli("forward", "@alpha2", "--from", "@beta", "--dry-run")
check("forward --from --dry-run", (rc, "would send to @alpha2" in out), (0, True))
os.environ.pop("ROOST_NAME")
check("whoami, unknown, is exit 1", cli("whoami")[0], 1)

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

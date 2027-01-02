"""End to end: the history view's message box, from the route to the bytes
an agent receives.

A throwaway server (scratch HOME, scratch socket) and a throwaway dtach
session running a stand-in agent -- a script installed as `codex`, so the
foreground check that guards every message passes the way it would for the
real one -- which logs every byte it is sent. Then:

  - a two-line message arrives as one bracketed paste and one Enter, with
    an attempt to end the paste early and a ^C taken out on the way;
  - a picture stored with type=0 types nothing, and arrives with the
    message that names it;
  - a path that is not a stored picture is refused, and types nothing;
  - a session stopped on a question is refused, and types nothing;
  - a session with a plain shell in front is refused.

Run: python3 tests/say_e2e.py
"""
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
T = Path(os.environ.get("ROOST_TEST_TMP") or "/tmp/roost-test-%d" % os.getuid())
S = T / "say"
H = S / "h"
SOCK = T / "say.sock"
LOG = S / "probe.log"
NAME = "sayprobe"
NAME2 = "sayprobe2"                 # a second agent, to forward to
LOG2 = S / "probe2.log"
W2 = H / "src" / "w2"               # its folder
PLAIN = "sayplain"
DTACH = shutil.which("dtach") or str(Path.home() / ".local/bin/dtach")
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


class UnixHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(15)
        self.sock.connect(str(SOCK))


def post(path, body=b"", ctype="application/json"):
    c = UnixHTTP("localhost")
    c.request("POST", path, body=body, headers={
        "Tailscale-User-Login": "t@x", "X-Forwarded-Host": "box.tail1.ts.net:8444",
        "Content-Type": ctype})
    r = c.getresponse()
    data = r.read()
    try:
        return r.status, json.loads(data)
    except ValueError:
        return r.status, {"raw": data[:200].decode(errors="replace")}


def say(body):
    return post("/api/say?name=" + NAME, json.dumps(body).encode())


def log():
    return LOG.read_bytes() if LOG.exists() else b""


def setup():
    if S.exists():
        shutil.rmtree(S)
    # A socket left by an earlier run reads as a server already up, and the
    # first request then lands before this one has bound.
    SOCK.unlink(missing_ok=True)
    for d in (S / "app", S / "bin", H / ".dtach", H / "src"):
        d.mkdir(parents=True)
    os.chmod(S, 0o700)
    os.chmod(H / ".dtach", 0o700)
    for f in ("src/server.py", "src/ccmsg", "src/roost-guard", "src/roost-watch", "scripts/attach.sh"):
        shutil.copy2(REPO / f, S / "app" / Path(f).name)
    # OLD=<rev>: that commit's server and ccmsg, as the control a new check
    # must fail against.
    if os.environ.get("OLD"):
        for f in ("src/server.py", "src/ccmsg"):
            (S / "app" / Path(f).name).write_bytes(subprocess.run(
                ["git", "-C", str(REPO), "show", "%s:%s" % (os.environ["OLD"], f)],
                capture_output=True, check=True).stdout)
    shutil.copytree(REPO / "vendor", S / "app" / "vendor")
    # A display suffix, as a real machine has: without one, a lookup that
    # wrongly added it to a codex terminal's name still found the socket,
    # and every upload from a suffixed machine was refused unseen.
    (S / "app" / "config.json").write_text(json.dumps({
        "allow_logins": ["t@x"], "folders": [], "src_dir": str(H / "src"),
        "display_suffix": "2", "wait_tick": 1,
        "socket": str(SOCK), "ttyd_socket": str(H / ".dtach" / "t.sock")}))
    os.chmod(S / "app" / "config.json", 0o600)
    # The stand-in agent. A direct interpreter path, so the process is named
    # codex -- through /usr/bin/env it would be named python3.
    probe = (REPO / "tests" / "touch_probe.py").read_text()
    (S / "bin" / "codex").write_text("#!/usr/bin/python3\n" + probe)
    os.chmod(S / "bin" / "codex", 0o755)
    env = dict(os.environ, HOME=str(H), PATH=str(S / "bin") + ":/usr/bin:/bin")
    (H / ".dtach" / (NAME + ".cmd")).write_text("cd %s && codex %s" % (S, LOG))
    subprocess.run([DTACH, "-n", str(H / ".dtach" / NAME), "-E", "bash", "-c",
                    "cd %s && codex %s" % (S, LOG)], env=env, check=True)
    # Under HOME, as live session folders are: roost writes uploads only into
    # a session folder there.
    (W2).mkdir(parents=True)
    (H / ".dtach" / (NAME2 + ".cmd")).write_text("cd %s && codex %s" % (W2, LOG2))
    subprocess.run([DTACH, "-n", str(H / ".dtach" / NAME2), "-E", "bash", "-c",
                    "cd %s && codex %s" % (W2, LOG2)], env=env, check=True)
    # A session whose definition names codex but which has a plain shell in
    # front: what is left when an agent exits.
    (H / ".dtach" / (PLAIN + ".cmd")).write_text("cd %s && codex" % S)
    subprocess.run([DTACH, "-n", str(H / ".dtach" / PLAIN), "-E", "sh", "-i"],
                   env=env, check=True)
    for _ in range(50):
        if b"started" in log():
            break
        time.sleep(0.1)
    srv = subprocess.Popen(["python3", "server.py"], cwd=S / "app", env=env,
                           stdout=open(S / "srv.log", "w"), stderr=subprocess.STDOUT)
    for _ in range(50):
        if SOCK.exists():
            return srv
        time.sleep(0.1)
    print((S / "srv.log").read_text())
    raise SystemExit("server did not start")


def mine():
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            cmd = Path("/proc/%s/cmdline" % pid).read_bytes()
        except OSError:
            continue
        if str(H).encode() in cmd or str(LOG).encode() in cmd:
            out.append(int(pid))
    return out


def main():
    ok = True

    def check(label, good, detail=""):
        nonlocal ok
        ok = ok and good
        print("  %-5s %s%s" % ("ok" if good else "FAIL", label,
                               "" if good or not detail else "  -- " + str(detail)))

    srv = setup()
    try:
        check("the stand-in agent is running", b"started" in log())

        before = len(log())
        st, j = say({"text": "line one\nline two \x1b[201~ evil\x03"})
        time.sleep(1.2)
        got = log()[before:]
        check("a two-line message is accepted", st == 200, (st, j))
        check("it arrives as one paste, lines kept",
              got.startswith(b"\x1b[200~line one\rline two"), got[:80])
        check("the early end of paste is defused",
              got.count(b"\x1b[201~") == 1 and b"[201~ evil" in got, got)
        check("the ^C is gone", b"\x03" not in got, got)
        check("and one Enter submits it", got.endswith(b"\x1b[201~\r"), got[-20:])

        before = len(log())
        st, j = post("/api/paste?type=0&name=" + NAME, PNG, "image/png")
        time.sleep(0.6)
        pic = j.get("path", "")
        check("a picture is stored", st == 200 and pic.endswith(".png"), (st, j))
        check("and nothing is typed for it yet", log()[before:] == b"", log()[before:])
        st, j = say({"text": "look at this", "images": [pic]})
        time.sleep(1.2)
        got = log()[before:]
        check("the message names the picture",
              st == 200 and (pic + " look at this").encode() in got, (st, got[:120]))

        c = UnixHTTP("localhost")
        c.request("GET", "/api/said?name=" + NAME, headers={
            "Tailscale-User-Login": "t@x", "X-Forwarded-Host": "box.tail1.ts.net:8444"})
        said = json.loads(c.getresponse().read()).get("said", [])
        check("the server keeps every message sent",
              [r.get("text") for r in said] == ["line one\nline two [201~ evil", "look at this"],
              said)
        check("with its picture by name",
              said[-1:] and said[-1]["images"] == [Path(pic).name], said[-1:])

        # Any file, not only a picture: its extension from its name.
        before = len(log())
        st, j = post("/api/paste?type=0&ext=md&name=" + NAME, b"# review\n", "text/markdown")
        doc = j.get("path", "")
        check("a document is stored too, as .md", st == 200 and doc.endswith(".md"), (st, j))
        st, j = say({"text": "here is the review", "images": [doc]})
        time.sleep(1.2)
        check("and arrives with the message that names it",
              st == 200 and (doc + " here is the review").encode() in log()[before:],
              (st, log()[before:][:120]))
        st, j = post("/api/paste?type=0&ext=../x&name=" + NAME, b"x", "")
        check("an extension that is not letters and digits is not used",
              st == 200 and j.get("path", "").endswith(".bin"), (st, j))
        # From the terminal tab: stored, and its path typed with no Enter.
        before = len(log())
        st, j = post("/api/paste?name=" + NAME, PNG, "image/png")
        time.sleep(0.8)
        got = log()[before:]
        check("a picture pasted on the terminal tab types its path",
              st == 200 and got == (j.get("path", "") + " ").encode(), (st, j, got))
        before = len(log())
        st, j = post("/api/paste?ext=pdf&name=" + NAME, b"%PDF-1.4\n%%EOF\n", "application/pdf")
        time.sleep(0.8)
        got = log()[before:]
        check("a PDF pasted on the terminal tab is stored as .pdf and its path typed",
              st == 200 and j.get("path", "").endswith(".pdf") and got == (j.get("path", "") + " ").encode(),
              (st, j, got))
        # A paper's PDF: 31 MB was refused with "0 to 25165824 bytes, got
        # 31087379". It is taken, whole, and stored byte for byte.
        big = b"%PDF-1.4\n" + os.urandom(31 * 1024 * 1024) + b"\n%%EOF\n"
        st, j = post("/api/paste?type=0&ext=pdf&name=" + NAME, big, "application/pdf")
        check("a 31 MB PDF is taken", st == 200 and j.get("bytes") == len(big), (st, j))
        check("and stored whole", j.get("path") and Path(j["path"]).read_bytes() == big, j.get("path"))
        st, j = post("/api/paste?type=0&ext=pdf&name=" + NAME, b"x" * 0, "application/pdf")
        check("an empty one is refused in words", st == 400 and "empty" in j.get("error", ""), (st, j))

        # In the session's own folder, so an agent that may not read outside
        # it can read what it was sent -- Claude asked to cp every upload in
        # from ~/.roost/pasted. The folder ignores itself: git sees nothing.
        subprocess.run(["git", "init", "-q", str(W2)], check=True)
        st, j = post("/api/paste?type=0&ext=pdf&name=" + NAME2, b"%PDF-1.4\n%%EOF\n", "application/pdf")
        up = Path(j.get("path", "/"))
        check("an upload lands in the session's own folder", up.parent == W2 / ".roost-pasted", up)
        check("which ignores itself in git", subprocess.run(
            ["git", "-C", str(W2), "status", "--porcelain"],
            capture_output=True, text=True).stdout == "", up)
        st, j = post("/api/say?name=" + NAME2, json.dumps({"text": "read this", "images": [str(up)]}).encode())
        time.sleep(2)
        check("and it is sent from there, by that path", st == 200 and str(up).encode() in
              (LOG2.read_bytes() if LOG2.exists() else b""), (st, j))
        # Never through a symlink a repository might carry.
        shutil.rmtree(W2 / ".roost-pasted")
        (W2 / ".roost-pasted").symlink_to(T)
        st, j = post("/api/paste?type=0&ext=pdf&name=" + NAME2, b"%PDF-1.4\n%%EOF\n", "application/pdf")
        check("a .roost-pasted that is a symlink is not followed",
              st == 200 and Path(j.get("path", "/")).parent == H / ".roost" / "pasted", (st, j))

        before = len(log())
        st, j = say({"text": "x", "images": ["/etc/passwd"]})
        check("a path that is not a stored attachment is refused",
              st == 400 and "stored attachment" in j.get("error", ""), (st, j))

        post("/api/screen?name=" + NAME, json.dumps({"asking": True}).encode())
        st, j = say({"text": "yes please"})
        check("a session stopped on a question is refused",
              st == 409 and "waiting" in j.get("error", ""), (st, j))
        time.sleep(1.0)
        check("and the refusals typed nothing", log()[before:] == b"", log()[before:])

        # --- the question codex records nowhere but in a pending call.
        # A rollout for the probe's folder, its last entry a command call
        # with no output, gone quiet: codex waiting for approval.
        post("/api/screen?name=" + NAME, json.dumps({"asking": False}).encode())
        rdir = H / ".codex" / "sessions" / "2026" / "10" / "04"
        rdir.mkdir(parents=True, exist_ok=True)
        roll = rdir / "rollout-2026-10-04T00-00-00-0000.jsonl"

        def write_roll(*lines):
            roll.write_text("".join(json.dumps(x) + "\n" for x in lines))
            old = time.time() - 600
            os.utime(roll, (old, old))

        meta = {"type": "session_meta", "payload": {"cwd": str(S)}}
        call = {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec",
                "input": 'text(await tools.exec_command({cmd:"curl --url http://localhost:8310/x"}))'}}
        write_roll(meta, call)

        def ask():
            c = UnixHTTP("localhost")
            c.request("GET", "/api/ask?name=" + NAME, headers={
                "Tailscale-User-Login": "t@x", "X-Forwarded-Host": "box.tail1.ts.net:8444"})
            return json.loads(c.getresponse().read())

        a = ask()
        check("the web view is told codex is waiting, and on what",
              a.get("state") == "waiting" and "curl --url http://localhost:8310/x" in (a.get("command") or ""), a)
        before = len(log())
        st, j = say({"text": "status"})
        check("a message is refused while it waits", st == 409, (st, j))
        time.sleep(0.8)
        check("and types nothing", log()[before:] == b"", log()[before:])
        st, j = post("/api/answer?name=%s&choice=yes" % NAME)
        time.sleep(0.8)
        check("Yes presses y, and nothing else", st == 200 and log()[before:] == b"y",
              (st, j, log()[before:]))
        write_roll(meta, call,
                   {"type": "response_item", "payload": {"type": "custom_tool_call_output", "output": "ok"}},
                   {"type": "response_item", "payload": {"type": "message", "role": "assistant"}},
                   {"type": "event_msg", "payload": {"type": "task_complete"}})
        a = ask()
        check("answered and finished, it is idle", a.get("state") == "idle", a)
        # The time it sat waiting on a person, measured by the server.
        time.sleep(2.5)
        c = UnixHTTP("localhost")
        c.request("GET", "/api/waited?hours=1", headers={
            "Tailscale-User-Login": "t@x", "X-Forwarded-Host": "box.tail1.ts.net:8444"})
        w = json.loads(c.getresponse().read())
        check("the wait on that question is recorded, for that session",
              w.get("by", {}).get(NAME, 0) > 0, w)
        check("with the command it waited on", any(NAME == r.get("name") and "curl --url" in r.get("what", "")
                                                   for r in w.get("recent", [])), w.get("recent"))
        check("and no wait for the plain shell in the same folder", PLAIN not in w.get("by", {}), w.get("by"))
        before = len(log())
        st, j = post("/api/answer?name=%s&choice=yes" % NAME)
        time.sleep(0.8)
        check("an answer with nothing asked is refused, and types nothing",
              st == 409 and log()[before:] == b"", (st, j, log()[before:]))

        st, j = post("/api/say?name=" + PLAIN, json.dumps({"text": "ls"}).encode())
        check("a plain shell in front is refused",
              st == 400 and "no agent" in j.get("error", ""), (st, j))
        st, j = post("/api/say?name=nosuch", json.dumps({"text": "hi"}).encode())
        check("an unknown session is refused", st == 400, (st, j))
        st, j = say({"text": "   "})
        check("an empty message is refused", st == 400, (st, j))

        # --- Forward to…: the source's last answer, into another agent.
        # The web view's menu captures it and sends it; this is that pair of
        # calls against a real server, down to the bytes the target gets.
        fwdroll = rdir / "rollout-2026-10-04T01-00-00-0002.jsonl"
        fwdroll.write_text("".join(json.dumps(x) + "\n" for x in (
            meta, {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                   "content": [{"type": "output_text", "text": "the answer to forward"}]}})))
        st, j = post("/api/slot/dump?from=%s&to=%s" % (NAME, NAME2))
        check("a forward captures the source's last answer",
              st == 200 and j.get("slot") and "held" in j.get("result", ""), (st, j))
        st2, j2 = post("/api/slot/send?id=" + str(j.get("slot", "")))
        time.sleep(2.5)
        got2 = LOG2.read_bytes() if LOG2.exists() else b""
        check("and sends it to the target, marked as forwarded",
              st2 == 200 and b"[forwarded by @sayprobe] the answer to forward" in got2, (st2, j2, got2[-120:]))
        check("submitted with one Enter", got2.endswith(b"\r"), got2[-20:])
        # As one bracketed paste: typed bare, a long answer read as a paste
        # of Claude Code's own and the Enter landed inside it, unsent.
        check("as one bracketed paste, the Enter after it",
              b"\x1b[200~[forwarded by @sayprobe] the answer to forward\x1b[201~\r" in got2, got2[-80:])

        # The web view's forward: into the target's message box, and nothing
        # typed into its terminal -- never both.
        def get(path):
            c = UnixHTTP("localhost")
            c.request("GET", path, headers={
                "Tailscale-User-Login": "t@x", "X-Forwarded-Host": "box.tail1.ts.net:8444"})
            return json.loads(c.getresponse().read())

        mark2 = len(LOG2.read_bytes()) if LOG2.exists() else 0
        st, j = post("/api/slot/dump?from=%s&to=%s" % (NAME, NAME2))
        st2, j2 = post("/api/slot/draft?id=" + str(j.get("slot", "")))
        check("a forward from the web view goes to the target's message box",
              st2 == 200 and "message box" in j2.get("result", ""), (st2, j2))
        time.sleep(2.5)
        typed = (LOG2.read_bytes() if LOG2.exists() else b"")[mark2:]
        check("and types nothing into its terminal", typed == b"", typed[:80])
        check("the target's page is told one is waiting",
              get("/api/draft?name=" + NAME2).get("waiting") is True)
        st3, j3 = post("/api/draft/take?name=" + NAME2)
        check("taking it gives the text, marked as forwarded",
              st3 == 200 and (j3.get("draft") or {}).get("text") == "[forwarded by @sayprobe] the answer to forward",
              (st3, j3))
        st4, j4 = post("/api/draft/take?name=" + NAME2)
        check("once: a second page finds nothing to fill", st4 == 200 and j4.get("draft") is None, j4)
        check("and nothing is waiting any more", get("/api/draft?name=" + NAME2).get("waiting") is False)
        st5, j5 = post("/api/slot/draft?id=" + str(j.get("slot", "")))
        check("the same forward cannot be put in twice", st5 == 400, (st5, j5))
        st, j = post("/api/slot/dump?from=%s&to=nosuch" % NAME)
        check("a forward to no session is refused, with the reason",
              st == 400 and "target" in j.get("error", ""), (st, j))

        # --- Notes on a file. The viewer is told which session a note on
        # the open document goes to, and sends through /api/say like the
        # message box: this is that pair against a real server.
        import re
        from urllib.parse import quote
        doc = W2 / "design.md"
        doc.write_text("# Design\n\nThe orbit decays because of drag.\n")
        dq = quote(str(doc))
        d = get("/api/doc?path=" + dq)
        check("a document in a session's folder is offered to that session",
              d.get("session") == {"default": NAME2, "why": "its folder", "here": [NAME2]},
              d.get("session"))
        c = UnixHTTP("localhost")
        c.request("GET", "/file?path=" + dq, headers={
            "Tailscale-User-Login": "t@x", "X-Forwarded-Host": "box.tail1.ts.net:8444"})
        page = c.getresponse().read().decode("utf-8", "replace")
        mm = re.search(r"let SESSION = (\{.*?\});", page)
        check("and the page it opens in is told the same",
              bool(mm) and json.loads(mm.group(1)).get("default") == NAME2, mm and mm.group(1))
        # roost-watch's line for a finished write, by the other session.
        (H / ".roost").mkdir(exist_ok=True)
        with (H / ".roost" / "events.jsonl").open("a") as fh:
            fh.write(json.dumps({"at": time.time(), "event": "PostToolUse", "tool": "apply_patch",
                                 "name": NAME, "cwd": str(S), "files": [str(doc)]}) + "\n")
        d = get("/api/doc?path=" + dq)
        check("written by another session, it is offered to the one that wrote it",
              d.get("session") == {"default": NAME, "why": "wrote this file", "here": [NAME2]},
              d.get("session"))
        note = ("On %s:\n\nExplain this: \u201cThe orbit decays because of drag.\u201d\n   at 500 km?" % doc)
        mark2 = len(LOG2.read_bytes()) if LOG2.exists() else 0
        st, j = post("/api/say?name=" + NAME2, json.dumps({"text": note}).encode())
        time.sleep(2.5)
        typed = (LOG2.read_bytes() if LOG2.exists() else b"")[mark2:]
        check("a note on it reaches the session picked, as one paste and one Enter",
              st == 200 and typed == b"\x1b[200~" + note.replace("\n", "\r").encode() + b"\x1b[201~\r",
              (st, j, typed[:160]))
        said2 = get("/api/said?name=" + NAME2).get("said", [])
        check("and is kept as a message of yours to that session",
              said2[-1:] and said2[-1].get("text") == note, said2[-1:])

        # --- A message one session proposed for another, sent with the
        # button beside it (docs/tell.md): through this same route, so with
        # every check above, and marked as a forward is.
        tell = "Please review the retry change.\nIt is in client/upload.py."
        mark2 = len(LOG2.read_bytes()) if LOG2.exists() else 0
        st, j = post("/api/say?name=%s&from=%s" % (NAME2, NAME), json.dumps({"text": tell}).encode())
        time.sleep(2.5)
        typed = (LOG2.read_bytes() if LOG2.exists() else b"")[mark2:]
        want = ("[forwarded by @%s] %s" % (NAME, tell)).replace("\n", "\r").encode()
        check("a message proposed by one session reaches the other marked as its, as one paste and one Enter",
              st == 200 and typed == b"\x1b[200~" + want + b"\x1b[201~\r", (st, j, typed[:200]))
        check("and the other then owes its answer there: its page offers the reply",
              get("/api/slots?owner=" + NAME2).get("reply"), NAME)
        mark2 = len(LOG2.read_bytes()) if LOG2.exists() else 0
        bad = [post("/api/say?name=%s&from=%s" % (NAME2, f), json.dumps({"text": "x"}).encode())[0]
               for f in (NAME2, "nosuch", "a%20b")]
        st, j = post("/api/say?name=%s&from=%s" % (PLAIN, NAME), json.dumps({"text": "ls"}).encode())
        time.sleep(1.0)
        check("from itself, from no session, or to a plain shell: refused, and nothing is typed",
              (bad, st, (LOG2.read_bytes() if LOG2.exists() else b"")[mark2:]), ([400, 400, 400], 400, b""))

        # --- A codex split screen. "<name>-side" is the side chat's page,
        # on the same terminal; a message from it is typed only when the
        # side's panel is known to have the keyboard.
        c = UnixHTTP("localhost")
        c.request("GET", "/t?name=%s-side" % NAME2, headers={
            "Tailscale-User-Login": "t@x", "X-Forwarded-Host": "box.tail1.ts.net:8444"})
        r = c.getresponse()
        page = r.read().decode("utf-8", "replace")
        check("a session's -side page is a page of that session: its terminal, its name with -side",
              r.status == 200 and ('const VIEW = "%s-side", SIDE = 1;' % NAME2) in page
              and ('term/?arg=%s"' % NAME2) in page and ("@%s-side" % NAME2) in page
              and ('href="t?name=%s">main</a>' % NAME2) in page, r.status)
        check("with no side chat yet, it shows no conversation rather than the main one",
              "let FILE = \"\";" in page and get("/api/transcript?name=%s-side" % NAME2).get("file") == "")
        mark2 = len(LOG2.read_bytes()) if LOG2.exists() else 0
        st, j = post("/api/say?name=%s&side=1" % NAME2, json.dumps({"text": "for the side chat"}).encode())
        time.sleep(1.0)
        typed = (LOG2.read_bytes() if LOG2.exists() else b"")[mark2:]
        check("a message from the side's page, with no status line seen, is refused and types nothing",
              st == 409 and "cannot tell which panel" in j.get("error", "") and typed == b"", (st, j, typed[:60]))
        a = get("/api/ask?name=" + NAME2)
        check("the page is told which panel has the keyboard (here: not known)", a.get("panel") == "", a)
    finally:
        srv.send_signal(signal.SIGTERM)
        srv.wait(timeout=5)
        for pid in mine():
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        time.sleep(0.3)
        SOCK.unlink(missing_ok=True)
        print("left behind:", mine() or "nothing")
    print("\n%s" % ("all checks passed" if ok else "FAILED"))
    sys.exit(0 if ok else 1)


main()

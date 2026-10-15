"""A message from the web view must be SUBMITTED by codex, not left in its
composer.

Every message sent from the web box to codex sat typed but unsent: codex
took the Enter, 0.4 s after the paste, as part of the paste. The other
tests checked the bytes delivered; only a real codex can say whether they
were acted on.

A throwaway roost server (scratch HOME) and a real codex in a scratch
dtach session, in a trusted scratch folder. A passive reader is attached to
that session to see codex's screen. "/status" goes through POST /api/say --
the web box's own path -- and is answered by codex locally, with no model
call: the status panel appearing means it was submitted.

`python3 tests/codex_submit_e2e.py old [rev]` runs an earlier server.py,
which must FAIL.
Run: python3 tests/codex_submit_e2e.py
"""
import fcntl
import http.client
import json
import os
import pty
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
T = Path(os.environ.get("ROOST_TEST_TMP") or "/tmp/roost-test-%d" % os.getuid())
S = T / "csub"
H = S / "h"
SOCK = T / "csub.sock"
NAME = "csubprobe"
WORK = REPO / "tmp" / "ccprobe"          # under a folder codex already trusts
DTACH = shutil.which("dtach") or str(Path.home() / ".local/bin/dtach")


class UnixHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(20)
        self.sock.connect(str(SOCK))


def post(path, body):
    c = UnixHTTP("localhost")
    c.request("POST", path, body=body, headers={
        "Tailscale-User-Login": "t@x", "X-Forwarded-Host": "box.tail1.ts.net:8444",
        "Content-Type": "application/json"})
    r = c.getresponse()
    return r.status, r.read().decode(errors="replace")


def visible(raw):
    t = raw.decode("utf-8", "replace")
    t = re.sub(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]", " ", t)
    t = re.sub(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b.", "", t)
    return " ".join(t.split())


def main():
    old = sys.argv[1:2] == ["old"]
    if S.exists():
        shutil.rmtree(S)
    SOCK.unlink(missing_ok=True)
    for d in (S / "app", H / ".dtach", H / "src"):
        d.mkdir(parents=True)
    os.chmod(S, 0o700)
    os.chmod(H / ".dtach", 0o700)
    WORK.mkdir(parents=True, exist_ok=True)
    for f in ("src/server.py", "src/ccmsg", "src/roost-guard", "src/roost-watch", "scripts/attach.sh"):
        shutil.copy2(REPO / f, S / "app" / Path(f).name)
    if old:
        rev = sys.argv[2] if len(sys.argv) > 2 else "HEAD"
        got = subprocess.run(["git", "-C", str(REPO), "show", rev + ":src/server.py"],
                             capture_output=True)
        if got.returncode:              # a revision from before the move to src/
            got = subprocess.run(["git", "-C", str(REPO), "show", rev + ":server.py"],
                                 capture_output=True, check=True)
        (S / "app" / "server.py").write_bytes(got.stdout)
    shutil.copytree(REPO / "vendor", S / "app" / "vendor")
    (S / "app" / "config.json").write_text(json.dumps({
        "allow_logins": ["t@x"], "folders": [], "src_dir": str(H / "src"),
        "socket": str(SOCK), "ttyd_socket": str(H / ".dtach" / "t.sock")}))
    os.chmod(S / "app" / "config.json", 0o600)
    sockp = H / ".dtach" / NAME
    (H / ".dtach" / (NAME + ".cmd")).write_text("cd %s && codex" % WORK)
    # codex itself runs with the real HOME: its login and config live there.
    subprocess.run([DTACH, "-n", str(sockp), "-E", "bash", "-c",
                    "stty rows 40 cols 120; cd %s && exec codex -c tui.whimsy=false" % WORK],
                   check=True)

    # A passive reader on the session, the same size, so attaching resizes nothing.
    rpid, rfd = pty.fork()
    if rpid == 0:
        os.execvp(DTACH, [DTACH, "-a", str(sockp), "-r", "none", "-E", "-z"])
    fcntl.ioctl(rfd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    seen = bytearray()
    stop = threading.Event()

    def reader():
        while not stop.is_set():
            try:
                b = os.read(rfd, 65536)
                if not b:
                    break
                seen.extend(b)
            except OSError:
                break
    threading.Thread(target=reader, daemon=True).start()

    env = dict(os.environ, HOME=str(H))
    srv = subprocess.Popen(["python3", "server.py"], cwd=S / "app", env=env,
                           stdout=open(S / "srv.log", "w"), stderr=subprocess.STDOUT)
    ok = False
    try:
        for _ in range(50):
            if SOCK.exists():
                break
            time.sleep(0.1)
        time.sleep(10)                        # codex up and drawn
        mark = len(seen)
        st, body = post("/api/say?name=" + NAME, json.dumps({"text": "/status"}).encode())
        time.sleep(5)
        after = visible(bytes(seen[mark:]))
        submitted = bool(re.search(r"(?i)model:|directory:|session id|credits", after))
        print("say -> %s %s" % (st, body[:80]))
        print("after the send, codex drew: ...%s" % after[-200:])
        print("  %-5s codex submitted the message from the web view" % ("ok" if submitted else "FAIL"))
        ok = st == 200 and submitted
    finally:
        stop.set()
        srv.send_signal(signal.SIGTERM)
        srv.wait(timeout=5)
        for pid in (rpid,):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        for line in subprocess.run(["pgrep", "-f", str(sockp)], capture_output=True,
                                   text=True).stdout.split():
            try:
                os.kill(int(line), signal.SIGTERM)
            except OSError:
                pass
        time.sleep(0.5)
        SOCK.unlink(missing_ok=True)
    print("\n%s" % ("all checks passed" if ok else "FAILED"))
    sys.exit(0 if ok else 1)


main()

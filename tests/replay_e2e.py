"""End to end: does the replay give a reconnecting client the history,
without closing it?

A throwaway roost server (scratch HOME, scratch socket, replay on) relays to
the real ttyd. A throwaway dtach session prints a numbered line every 0.2s.
Connect, read, drop; reconnect and check what arrives first:

  - the stripped compression offer: no permessage-deflate in the 101;
  - no close frame within 12 seconds (the loop that cycled every terminal);
  - every frame uncompressed (RSV1 clear);
  - the first output carries line numbers from the FIRST connection.

Positive control for the "history" check: with replay off the same
reconnect must not see first-connection lines.

Cleans up after itself: kills its own server and its own dtach session.
Run: python3 tests/replay_e2e.py
"""
import base64
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
T = Path(os.environ.get("ROOST_TEST_TMP") or "/tmp/roost-test-%d" % os.getuid())
S = T / "replay-e2e"
SOCK = Path(os.environ.get("E2E_SOCK") or S / "r.sock")
LOGIN = os.environ.get("E2E_LOGIN") or "t@x"
TTYD = Path.home() / ".dtach" / "ttyd.sock"
NAME = "replayprobe"
CMDF = Path.home() / ".dtach" / (NAME + ".cmd")
HOST = os.environ.get("E2E_HOST") or "box.tail1.ts.net:8444"


def start_server(replay, keep=False):
    # keep: a restart of the same instance, its HOME (and saved replay) intact.
    if keep:
        env = dict(os.environ, HOME=str(S / "h"))
        p = subprocess.Popen(["python3", "server.py"], cwd=S / "app", env=env,
                             stdout=open(S / "srv2.log", "w"), stderr=subprocess.STDOUT)
        for _ in range(50):
            if SOCK.exists():
                return p
            time.sleep(0.1)
        raise SystemExit("server did not restart")
    if S.exists():
        shutil.rmtree(S)
    (S / "app").mkdir(parents=True)
    (S / "h").mkdir()
    os.chmod(S, 0o700)
    for f in ("src/server.py", "src/ccmsg", "src/roost-guard", "src/roost-watch", "scripts/attach.sh"):
        shutil.copy2(REPO / f, S / "app" / Path(f).name)
    # REPLAY_SERVER=<file>: run an older server.py, to prove this test
    # catches the fault it was written for.
    if os.environ.get("REPLAY_SERVER"):
        shutil.copy2(os.environ["REPLAY_SERVER"], S / "app" / "server.py")
    shutil.copytree(REPO / "vendor", S / "app" / "vendor")
    (S / "app" / "config.json").write_text(json.dumps({
        "allow_logins": ["t@x"], "folders": [], "src_dir": str(S / "h"),
        "socket": str(SOCK), "ttyd_socket": str(TTYD),
        "term_replay_bytes": replay}))
    os.chmod(S / "app" / "config.json", 0o600)
    env = dict(os.environ, HOME=str(S / "h"))
    p = subprocess.Popen(["python3", "server.py"], cwd=S / "app", env=env,
                         stdout=open(S / "srv.log", "w"),
                         stderr=subprocess.STDOUT)
    for _ in range(50):
        if SOCK.exists():
            return p
        time.sleep(0.1)
    print(open(S / "srv.log").read())
    raise SystemExit("server did not start")


def ws_send(s, payload, opcode=1):
    mask = os.urandom(4)
    n = len(payload)
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([0x80 | n])
    else:
        head += bytes([0x80 | 126]) + n.to_bytes(2, "big")
    s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))


def connect(offer=True):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(5)
    s.connect(str(SOCK))
    key = base64.b64encode(os.urandom(16)).decode()
    req = ("GET /term/ws?arg=%s HTTP/1.1\r\nHost: localhost\r\n"
           "X-Forwarded-Host: %s\r\nOrigin: https://%s\r\n"
           "Tailscale-User-Login: %s\r\n"
           "Upgrade: websocket\r\nConnection: Upgrade\r\n"
           "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: %s\r\n"
           "Sec-WebSocket-Protocol: tty\r\n"
           "%s"
           "\r\n" % (NAME, HOST, HOST, LOGIN, key,
                     "Sec-WebSocket-Extensions: permessage-deflate; client_max_window_bits\r\n"
                     if offer else ""))
    s.sendall(req.encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        c = s.recv(65536)
        if not c:
            raise SystemExit("closed during handshake: %r" % buf[:300])
        buf += c
    head, rest = buf.split(b"\r\n\r\n", 1)
    if b" 101 " not in head.split(b"\r\n")[0]:
        raise SystemExit("no upgrade:\n%s\n%r" % (head.decode(errors="replace"), rest[:300]))
    ws_send(s, json.dumps({"AuthToken": "", "columns": 100, "rows": 30}).encode())
    return s, head.decode(errors="replace"), rest


def read_frames(s, rest, seconds):
    """Collect (opcode, rsv1, payload) for a while; stop on close."""
    out, buf, end = [], rest, time.time() + seconds
    s.settimeout(0.3)
    while time.time() < end:
        try:
            c = s.recv(65536)
            if not c:
                out.append(("eof", 0, b""))
                break
            buf += c
        except socket.timeout:
            pass
        while len(buf) >= 2:
            b0, ln = buf[0], buf[1] & 0x7F
            j = 2
            if ln == 126:
                if len(buf) < 4:
                    break
                ln = int.from_bytes(buf[2:4], "big"); j = 4
            elif ln == 127:
                if len(buf) < 10:
                    break
                ln = int.from_bytes(buf[2:10], "big"); j = 10
            if len(buf) < j + ln:
                break
            out.append((b0 & 0x0F, (b0 >> 6) & 1, buf[j:j + ln]))
            buf = buf[j + ln:]
            if out[-1][0] == 9:                    # a browser answers pings
                ws_send(s, out[-1][2], opcode=10)
            if out[-1][0] == 8:
                return out
    return out


def lines_in(frames):
    text = b"".join(p[1:] for op, _, p in frames if op in (1, 2) and p[:1] == b"0")
    return [int(x) for x in re.findall(rb"probe-line (\d+)", text)]


def probe_session_pids():
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            cmd = Path("/proc/%s/cmdline" % pid).read_bytes().replace(b"\0", b" ")
        except OSError:
            continue
        if (b"dtach" in cmd and NAME.encode() in cmd) or b"probe-line" in cmd:
            out.append(int(pid))
    return out


class _Live:
    def send_signal(self, _):
        pass

    def wait(self, timeout=None):
        pass


def run(replay):
    # REPLAY_LIVE=1: go through the live server instead of a throwaway one.
    srv = _Live() if os.environ.get("REPLAY_LIVE") else start_server(replay)
    try:
        # The control cannot read deflated frames, so it does not offer.
        s1, h1, r1 = connect(offer=bool(replay))
        f1 = read_frames(s1, r1, 4)
        # Close the way a browser does, so ttyd answers with a close frame
        # and it passes through the relay -- the frame the old buffer kept.
        ws_send(s1, b"\x03\xe8", opcode=8)
        f1 += read_frames(s1, b"", 1.5)
        s1.close()
        first = lines_in(f1)
        time.sleep(1.5)
        s2, h2, r2 = connect(offer=bool(replay))
        f2 = read_frames(s2, r2, 12)
        s2.close()
        second = lines_in(f2)
        return h2, f1, f2, first, second
    finally:
        srv.send_signal(signal.SIGTERM)
        srv.wait(timeout=5)


def main():
    CMDF.write_text('for i in $(seq 1 100000); do echo "probe-line $i"; sleep 0.2; done')
    ok = True
    try:
        h2, f1, f2, first, second = run(262144)
        closed = [op for op, _, _ in f2 if op == 8 or op == "eof"]
        rsv = [r for _, r, _ in f2 if r]
        print("first connection saw lines %s..%s" % (first[:1], first[-1:]))
        print("second connection saw lines %s..%s (%d frames)"
              % (second[:1], second[-1:], len(f2)))
        print("second connection frame kinds:",
              sorted(set((op, p[:1]) for op, _, p in f2)), "ended:", f2[-1][0], f2[-1][2][:40])
        checks = [
            ("compression offer stripped", "permessage-deflate" not in h2),
            ("no close within 12s", not closed),
            ("every frame uncompressed", not rsv),
            ("history from the first connection replayed",
             bool(first and second and second[0] <= first[-1])),
        ]
        if not os.environ.get("REPLAY_LIVE"):
            # A restart -- what a deploy is -- must not cost the history.
            time.sleep(1)
            srv = start_server(262144)
            s1, _, r1 = connect()
            f1 = read_frames(s1, r1, 4)
            s1.close()
            before_restart = lines_in(f1)
            srv.send_signal(signal.SIGTERM)
            srv.wait(timeout=5)
            SOCK.unlink(missing_ok=True)
            srv = start_server(262144, keep=True)
            try:
                s2, _, r2 = connect()
                f2r = read_frames(s2, r2, 4)
                s2.close()
            finally:
                srv.send_signal(signal.SIGTERM)
                srv.wait(timeout=5)
            after_restart = lines_in(f2r)
            print("restart: before %s..%s, after %s..%s" % (before_restart[:1], before_restart[-1:],
                                                           after_restart[:1], after_restart[-1:]))
            checks.append(("history survives a server restart",
                           bool(before_restart and after_restart
                                and after_restart[0] <= before_restart[-1])))
            time.sleep(1)
            _, _, f2c, first_c, second_c = run(0)
            print("control: first %s..%s, second %s..%s, second kinds %s"
                  % (first_c[:1], first_c[-1:], second_c[:1], second_c[-1:],
                     sorted(set((op, p[:1]) for op, _, p in f2c))))
            checks.append(("control: with replay off, no first-connection history",
                           bool(second_c) and second_c[0] > first_c[-1]))
        for label, good in checks:
            ok = ok and good
            print("  %-5s %s" % ("ok" if good else "FAIL", label))
    finally:
        CMDF.unlink(missing_ok=True)
        for pid in probe_session_pids():
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        sock = Path.home() / ".dtach" / NAME
        time.sleep(0.5)
        if sock.exists() and not sock.is_socket():
            sock.unlink()
        print("left behind:", probe_session_pids() or "nothing")
    print("\n%s" % ("all checks passed" if ok else "FAILED"))
    sys.exit(0 if ok else 1)


main()

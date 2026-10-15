#!/usr/bin/env python3
"""TCP -> unix forwarder that adds the headers tailscale serve would add, so
a browser can drive a disposable roost. Test-only; loopback, short-lived.

It is also the network simulator. The terminal is a websocket, and
Chrome's own throttling cannot be trusted to slow those, so the link is
degraded here, below the browser, where every byte passes:

    NET=lan       no delay (the default)
    NET=low       low latency: 15ms each way
    NET=high      high latency: 300ms each way, 1 Mbit/s
    NET=airplane  700ms each way +-250ms jitter, 256 kbit/s

    NET_DROP=<s>  cut every open connection every <s> seconds -- what a
                  phone does on lock, app switch or a wifi handover, and
                  the thing that kept wiping its scrollback

Delays never reorder bytes: like TCP, a later chunk is never delivered
before an earlier one, so jitter stretches the stream rather than
shuffling it. Bandwidth is charged per chunk as serialisation time.
"""
import os
import random
import socket
import sys
import threading
import time
from collections import deque

UNIX, PORT = sys.argv[1], int(sys.argv[2])
LOGIN = b"Tailscale-User-Login: " + os.environ.get("FWD_LOGIN", "t@x").encode()

PROFILES = {                    # one-way delay ms, jitter ms, kbit/s (0 = unlimited)
    "lan": (0, 0, 0),
    "low": (15, 2, 0),
    "high": (300, 30, 1000),
    "airplane": (700, 250, 256),
}
NET = os.environ.get("NET", "lan")
if NET not in PROFILES:
    sys.exit("NET must be one of %s" % ", ".join(PROFILES))
DELAY, JITTER, KBPS = PROFILES[NET]
DROP = float(os.environ.get("NET_DROP") or 0)
CHUNK = 16384 if KBPS else 65536

_live = set()
_live_lock = threading.Lock()


def _close(*socks):
    for s in socks:
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def pump(a, b):
    """Copy a -> b through a delay line: a reader stamps each chunk with
    when it may leave, a writer releases it then and charges bandwidth."""
    if not (DELAY or JITTER or KBPS):
        try:
            while True:
                d = a.recv(CHUNK)
                if not d:
                    break
                b.sendall(d)
        except OSError:
            pass
        finally:
            _close(a, b)
        return

    q, cv, done = deque(), threading.Condition(), [False]

    def reader():
        last = 0.0
        try:
            while True:
                d = a.recv(CHUNK)
                if not d:
                    break
                due = time.monotonic() + (DELAY + random.uniform(-JITTER, JITTER)) / 1000
                due = max(due, last)                # never overtake
                last = due
                with cv:
                    q.append((due, d))
                    cv.notify()
        except OSError:
            pass
        finally:
            with cv:
                done[0] = True
                cv.notify()

    threading.Thread(target=reader, daemon=True).start()
    try:
        while True:
            with cv:
                while not q and not done[0]:
                    cv.wait()
                if not q:
                    break
                due, d = q.popleft()
            wait = due - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            b.sendall(d)
            if KBPS:
                time.sleep(len(d) * 8 / (KBPS * 1000))
    except OSError:
        pass
    finally:
        _close(a, b)


def handle(c):
    buf = b""
    while b"\r\n\r\n" not in buf:
        d = c.recv(65536)
        if not d:
            c.close()
            return
        buf += d
    head, rest = buf.split(b"\r\n\r\n", 1)
    lines = [ln for ln in head.split(b"\r\n")
             if not ln.lower().startswith((b"tailscale-user-login:",
                                           b"x-forwarded-host:"))]
    host = b"127.0.0.1:%d" % PORT
    for ln in head.split(b"\r\n"):
        if ln.lower().startswith(b"host:"):
            host = ln.split(b":", 1)[1].strip()
    host = os.environ.get("FWD_HOST", "").encode() or host
    out = [lines[0], LOGIN, b"X-Forwarded-Host: " + host] + lines[1:]
    u = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    u.connect(UNIX)
    with _live_lock:
        _live.add((c, u))
    # The request itself goes through the delay line too: a slow link is
    # slow on the way in as well.
    first = b"\r\n".join(out) + b"\r\n\r\n" + rest
    if DELAY:
        time.sleep(DELAY / 1000)
    u.sendall(first)
    threading.Thread(target=pump, args=(u, c), daemon=True).start()
    pump(c, u)
    with _live_lock:
        _live.discard((c, u))


def dropper():
    while True:
        time.sleep(DROP)
        with _live_lock:
            pairs = list(_live)
        for c, u in pairs:
            _close(c, u)
        print("NET_DROP: cut %d connection(s)" % len(pairs), flush=True)


if DROP:
    threading.Thread(target=dropper, daemon=True).start()
print("fwd :%d -> %s  NET=%s%s" % (PORT, UNIX, NET,
                                   " NET_DROP=%ss" % DROP if DROP else ""),
      flush=True)
srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", PORT))
srv.listen(64)
while True:
    conn, _ = srv.accept()
    threading.Thread(target=handle, args=(conn,), daemon=True).start()

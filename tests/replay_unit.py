"""The frame splitter and the ring buffer, against cases.

Handing xterm half a frame kills the connection, so the boundary logic is
the part worth pinning: every length encoding, a split arriving in pieces,
and a trim that must never cut inside a frame.

Run: python3 tests/replay_unit.py
"""
import importlib.util

spec = importlib.util.spec_from_file_location("roost", str(__import__("pathlib").Path(__file__).resolve().parents[1] / "src" / "server.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ok = True


def check(label, got, want):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %-52s %s" % ("ok" if good else "FAIL", label,
                               "" if good else "got %r want %r" % (got, want)))


def frame(payload):
    """A server-to-client binary frame: unmasked, shortest valid length."""
    n = len(payload)
    if n < 126:
        head = bytes([0x82, n])
    elif n < (1 << 16):
        head = bytes([0x82, 126]) + n.to_bytes(2, "big")
    else:
        head = bytes([0x82, 127]) + n.to_bytes(8, "big")
    return head + payload


# -- splitting ------------------------------------------------------------
a, b, c = frame(b"0hello"), frame(b"0" + b"x" * 300), frame(b"0" + b"y" * 70000)
frames, tail = m._ws_frames(a + b + c)
check("three frames, three lengths", frames, [a, b, c])
check("nothing left over", tail, b"")

frames, tail = m._ws_frames(a + b[:5])
check("a partial frame is held back", frames, [a])
check("its bytes are kept", tail, b[:5])

frames2, tail2 = m._ws_frames(tail + b[5:])
check("and complete once the rest arrives", frames2, [b])
check("with nothing left", tail2, b"")

check("empty input", m._ws_frames(b""), ([], b""))
check("one byte", m._ws_frames(b"\\x82"), ([], b"\\x82"))

# A masked frame should never come from a server; stop rather than
# mis-parse, since guessing produces garbage that looks like output.
masked = bytes([0x82, 0x80 | 3]) + b"\\x00\\x00\\x00\\x00" + b"abc"
fr, tl = m._ws_frames(masked)
check("a masked frame is refused, not guessed", (fr, tl), ([], masked))

# -- the ring -------------------------------------------------------------
m.REPLAY_BYTES = len(a) * 3 + 1
m._REPLAY.clear()
for _ in range(10):
    m._replay_keep("s", [a])
kept = m._replay_take("s")
check("the ring stays within its cap", len(kept) <= m.REPLAY_BYTES, True)
check("and holds whole frames only", len(kept) % len(a), 0)
check("replaying it re-splits cleanly", m._ws_frames(kept)[1], b"")

# -- what may be replayed -------------------------------------------------
# The loop that cycled every terminal: the last connection's close frame,
# and compressed frames, were replayed into the next one.
m.REPLAY_BYTES = 1 << 20
m._REPLAY.clear()
close = bytes([0x88, 2]) + b"\x03\xe8"
ping = bytes([0x89, 0])
deflated = bytes([0xC2, 4]) + b"0abc"          # RSV1: permessage-deflate
title = frame(b"1some title")
prefs = frame(b"2{}")
fragment = bytes([0x02, 4]) + b"0abc"          # FIN clear
big = frame(b"0" + b"z" * 300)                 # 16-bit length
m._replay_keep("s", [a, close, ping, deflated, title, prefs, fragment, big])
check("only whole uncompressed output frames are kept",
      m._replay_take("s"), a + big)
m._REPLAY.clear()
m._replay_keep("s", [close])
check("a close frame alone keeps nothing", m._replay_take("s"), b"")

m._REPLAY.clear()
m.REPLAY_BYTES = 0
m._replay_keep("s", [a])
check("off means nothing is kept", m._replay_take("s"), b"")

# -- the session name -----------------------------------------------------
check("name from ttyd's arg", m._term_arg("/term/?arg=alpha"), "alpha")
check("a name that is a path is refused", m._term_arg("/term/?arg=../x"), "")
check("no arg", m._term_arg("/term/"), "")

print("\n%s" % ("all checks passed" if ok else "FAILED"))
raise SystemExit(0 if ok else 1)

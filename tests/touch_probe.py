"""A stand-in for a program that owns the screen, the way Claude Code's
fullscreen renderer does: alternate screen, mouse reporting in SGR form,
and a log of every byte it is sent -- so a test can see whether a finger on
a phone ever reached it as a wheel.

Run by tests/touch_wheel.sh inside a dtach session; not by hand.
"""
import os
import sys
import termios
import tty

log = open(sys.argv[1], "ab", buffering=0)
fd = sys.stdin.fileno()
old = termios.tcgetattr(fd)
tty.setraw(fd)
out = sys.stdout.buffer
# "normal": a plain program with scrollback, the codex case, instead of one
# that owns the screen.
# "late": what a viewer attaching to a running Claude Code sees -- the mouse
# modes it re-sends on the attach's resize, but not the alternate screen,
# which it set once at startup.
# "scroll": the codex case again, with history to scroll back through.
MODE = (sys.argv[2:3] or [""])[0]
# "codex-keys": a codex that has turned its mouse off -- the alternate screen
# only -- and draws by cursor position alone, started before anyone watched.
# "codex-inline": the live alpha -- codex in the normal buffer, mouse off,
# painting by cursor position, with a few screens of older output above it
# that xterm keeps as scrollback. That stale scrollback is not codex's
# history; a wheel that scrolled it showed thirteen old lines and stopped.
if MODE == "late":
    out.write(b"\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1006h\x1b[2J\x1b[H")
elif MODE == "codex-keys":
    out.write(b"\x1b[?1049h\x1b[2J\x1b[H")
    for i in range(30):
        out.write(b"\x1b[%d;1Hprobe row %d" % (i + 1, i))
elif MODE == "codex-inline":
    # On each viewer's resize, so a viewer sees the older lines go by: the
    # session starts before any server is watching.
    import signal

    def older(*_):
        for i in range(150):
            out.write(b"older output %d\r\n" % i)
        for i in range(30):
            out.write(b"\x1b[%d;1Hprobe row %d\x1b[K" % (i + 1, i))
        out.flush()
    signal.signal(signal.SIGWINCH, older)
    older()
elif MODE not in ("normal", "scroll"):
    out.write(b"\x1b[?1049h\x1b[?1000h\x1b[?1002h\x1b[?1006h\x1b[2J\x1b[H")
for i in (range(0) if MODE in ("codex-keys", "codex-inline") else range(400 if MODE == "scroll" else 60)):
    out.write(b"probe row %d\r\n" % i)
# "codex": codex 0.160 -- the alternate screen and the mouse taken once at
# startup (above), then nothing but status-line redraws while it works, by
# cursor position. Enough of them that the startup modes fall out of the
# server's replay, as they do on the live machine within minutes.
if MODE in ("codex", "codex-keys", "codex-inline"):
    # Fewer for the inline case: its older lines must stay in the replay.
    for i in range(500 if MODE == "codex-inline" else 4000):
        out.write(b"\x1b[?2026h\x1b[51;1H\x1b[1m* working %05d\x1b[0m\x1b[55;3H\x1b[?2026l" % i)
out.flush()
log.write(b"started\n")
try:
    while True:
        b = os.read(fd, 1024)
        if not b:
            break
        log.write(b)
finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, old)

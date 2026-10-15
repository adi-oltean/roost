"""The terminal modes a later viewer is told: kept from the output, saved
across a restart, and codex's own for a codex session nobody saw start.

codex 0.160 takes the alternate screen and the mouse once, at startup; a
viewer whose replay no longer held that scrolled its own empty buffer, and
codex never heard the wheel. tests/touch_wheel.sh codex drives it end to end.
Run: python3 tests/modes_unit.py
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


def check(label, got, want):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


def frame(data):
    return m._ws_output_frame(data)


def prefix_text(name):
    p = m._modes_prefix(name)
    return m._frame_output(m._ws_frames(p)[0][0]).decode() if p else ""


home = Path(tempfile.mkdtemp(prefix="roost-modes-"))
os.environ["HOME"] = str(home)
(home / ".dtach").mkdir()
m.REPLAY_BYTES = 4096
m.REPLAY_DIR = home / ".roost" / "replay"
m._REPLAY.clear()
m._MODES.clear()

# Seen at startup, then pushed out of the replay by redraws.
m._replay_keep("cx", [frame(b"\x1b[?1049h\x1b[?1000h\x1b[?1006h\x1b[?2004h hello")])
m._replay_keep("cx", [frame(b"\x1b[51;1H* working %05d" % i) for i in range(400)])
check("the startup frame is gone from the replay", b"1049" in m._replay_take("cx"), False)
check("the modes are not: screen first", prefix_text("cx"), "\x1b[?1049h\x1b[?1000h\x1b[?1006h\x1b[?2004h")
m._replay_keep("cx", [frame(b"\x1b[?1000l\x1b[?1006l")])
check("a later switch-off is the state kept", prefix_text("cx"), "\x1b[?1049h\x1b[?1000l\x1b[?1006l\x1b[?2004h")

m.replay_save()
check("saved beside the replay, private", oct((m.REPLAY_DIR / "cx.modes").stat().st_mode & 0o777), "0o600")
m._REPLAY.clear()
m._MODES.clear()
m.replay_load()
check("and back after a restart", prefix_text("cx"), "\x1b[?1049h\x1b[?1000l\x1b[?1006l\x1b[?2004h")

# A codex session running since before any of this: nothing seen.
(home / ".dtach" / "old.cmd").write_text("export ROOST_NAME=old; cd /x && codex resume abc")
m.say_target = lambda name: ("codex", name, "dtach", "")
# Never assumed: a codex that had turned its mouse off took the wheel's
# reports as an ESC, which interrupted its turn, and text in its composer.
check("a codex session nobody saw start is told nothing", prefix_text("old"), "")
(home / ".dtach" / "cc.cmd").write_text("export ROOST_NAME=cc; cd /x && claude --continue")
m.say_target = lambda name: ("claude", name, "dtach", "")
check("nor a Claude session", prefix_text("cc"), "")
print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

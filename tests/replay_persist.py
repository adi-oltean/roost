"""The replay survives a restart: saved, read back, kept private.

A restart used to empty it, and a deploy is a restart -- after each one a
phone reconnected to no scrollback at all.
Run: python3 tests/replay_persist.py
"""
import importlib.util
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("roost", REPO / "src" / "server.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ok = True


def check(label, good, detail=""):
    global ok
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- %s" % detail))


def out(payload):
    """A ttyd OUTPUT frame: unmasked binary, command byte "0"."""
    p = b"0" + payload
    return bytes([0x82, len(p)]) + p if len(p) < 126 else \
        bytes([0x82, 126]) + len(p).to_bytes(2, "big") + p


tmp = Path(tempfile.mkdtemp())
m.REPLAY_DIR = tmp / "replay"
m.REPLAY_BYTES = 1 << 20
m._REPLAY.clear()
frames = [out(b"line %d\r\n" % i) for i in range(50)]
m._replay_keep("s1", frames)
before = m._replay_take("s1")
m.replay_save()
f = m.REPLAY_DIR / "s1.bin"
check("saved to disk", f.is_file())
check("the file is private (0600)", f.is_file() and stat.S_IMODE(f.stat().st_mode) == 0o600,
      oct(stat.S_IMODE(f.stat().st_mode)) if f.exists() else "missing")
check("in a private directory (0700)", stat.S_IMODE(m.REPLAY_DIR.stat().st_mode) == 0o700,
      oct(stat.S_IMODE(m.REPLAY_DIR.stat().st_mode)))
m._REPLAY.clear()
check("a restart empties memory", m._replay_take("s1") == b"")
m.replay_load()
check("and the replay comes back whole", m._replay_take("s1") == before)

(m.REPLAY_DIR / "old.bin").write_bytes(out(b"from yesterday"))
old = time.time() - m.REPLAY_STALE_S - 60
os.utime(m.REPLAY_DIR / "old.bin", (old, old))
(m.REPLAY_DIR / "bad name.bin").write_bytes(out(b"x"))
m._REPLAY.clear()
m.replay_load()
check("a stale replay is not brought back", m._replay_take("old") == b"")
check("nor a file whose name is not a session name", "bad name" not in m._REPLAY)

m.REPLAY_BYTES = 0
m._REPLAY.clear()
m.replay_load()
check("with replay off nothing is loaded", not m._REPLAY)

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

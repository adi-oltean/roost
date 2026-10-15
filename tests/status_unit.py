"""status_shared(): callers at the same moment share one status build.

Every open dashboard refreshes itself; after a restart they all asked at
once, each built every card's status cold, and the first answer after a
deploy took 35 seconds. Eight callers at once must cost one build, a later
one within the share window none, and a dropped copy (any POST) a new one.
Run: python3 tests/status_unit.py
"""
import importlib.util
import sys
import threading
import time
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


builds = []


def slow_status():
    builds.append(time.time())
    time.sleep(0.5)                       # a cold build, shortened
    return [{"name": "x%d" % len(builds)}]


m.status_all = slow_status
got = []
ts = [threading.Thread(target=lambda: got.append(m.status_shared())) for _ in range(8)]
t0 = time.time()
for t in ts:
    t.start()
for t in ts:
    t.join()
check("eight callers at once: one build", len(builds), 1)
check("and all eight get it", sorted(g[0]["name"] for g in got), ["x1"] * 8)
check("in about one build's time, not eight", time.time() - t0 < 1.5, True)
m.status_shared()
check("a caller within the window builds nothing", len(builds), 1)
m.status_stale()
check("after a POST drops it, the next caller builds", m.status_shared()[0]["name"], "x2")
print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

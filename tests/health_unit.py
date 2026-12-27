"""What roost measures about itself (docs/health.md): the counters, the
minute's line, the report and its thresholds, rotation, crash detection --
and that the measuring costs next to nothing and cannot break a request.
Run: python3 tests/health_unit.py
"""
import importlib.util
import json
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("roost", REPO / "src" / "server.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
ok = True


def check(label, got, want=True):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


tmp = Path(tempfile.mkdtemp(prefix="roost-health-"))
m.HEALTH_FILE = tmp / "health.jsonl"
lines = lambda: [json.loads(l) for l in m.HEALTH_FILE.read_text().splitlines()] if m.HEALTH_FILE.exists() else []

# --- routes: few, and nothing of what was asked for in them
check("a route is the path without what is asked for",
      [m.health_route(p) for p in ("/api/goal?name=some-session", "/t?name=secret-name", "/api/manage/restart?agent=codex",
                                   "/file?path=/home/x/private.md", "/", "/term/ws?arg=x")],
      ["/api/goal", "/t", "/api/manage", "/file", "/", "/term"])
check("a path of odd characters is not kept", m.health_route("/a b<script>"), "/other")

# --- counters and the minute's line
for _ in range(40):
    m.health_req("/api/ask?name=a", 0.01)
m.health_req("/t?name=a", 1.5, 0.25)
m.health_req("/t?name=b", 0.2, 0.05)
m.health_req("/term/ws?arg=a", 3600.0)          # a terminal open for an hour
with m._Bg("wait_watch"):
    sum(i * i for i in range(200000))
line = m.health_line(1000.0, 500.0, 60.0, 0.3, 30.0)
check("requests are counted, and those over a second", (line["req"], line["slow"]), (43, 1))
check("the routes that took most time: count, total, worst -- and how much of it was work, not waiting",
      (line["routes"]["/t"], line["routes"]["/api/ask"][0]), ([2, 1700, 1500, 300], 40))
check("a terminal's relay is counted once, not for how long it was open", line["routes"].get("/term", [1, 0, 0])[1], 0)
check("lag, CPU as a share of a core, memory, threads", (line["lag_ms"], line["cpu"], line["rss_mb"] > 5, line["threads"] >= 1),
      (300, 0.5, True, True))
check("a background loop's CPU is its own number", line["bg"]["wait_watch"] > 0)
again = m.health_line(1060.0, 560.0, 60.0, 0.0, 0.0)
check("and the counters start again each minute", (again["req"], again["routes"], again["bg"]), (0, {}, {}))

# --- a slow request gets a line of its own, a bounded number of them
for _ in range(30):
    m.health_req("/codex?file=x", 6.0)
slow = [l for l in lines() if "slow" in l]
check("a request over 5 s is written down, at most 20 a minute", (len(slow), slow[0]["slow"], slow[0]["ms"]), (20, "/codex", 6000))
m.health_line(1.0, 1.0, 60.0, 0.0, 0.0)

# --- the report: states, a crash, the largest session
m.HEALTH_FILE.unlink()
now = 10_000_000.0
mk = lambda ago, **kw: m.health_write(dict({"t": now - ago}, **kw))
minute = lambda ago, **kw: mk(ago, **dict({"up": 1, "lag_ms": 5, "cpu": 0.05, "rss_mb": 300, "threads": 6, "req": 10,
                                           "slow": 0, "routes": {"/t": [3, 90, 40]}, "bg": {}}, **kw))
mk(3000, start=1)
for a in range(2900, 0, -60):
    minute(a)
r = m.health_report(now)
check("a quiet hour is all within limits", (r["state"], [c["state"] for c in r["checks"]].count("ok") == len(r["checks"])), ("ok", True))
minute(30, lag_ms=400)
check("a wake-up 400 ms late is amber", (m.health_report(now)["state"], m.health_report(now)["worst"]["key"]), ("amber", "lag_ms"))
minute(20, cpu=3.0, lag_ms=1500, rss_mb=3500)
r = m.health_report(now)
by = {c["key"]: c for c in r["checks"]}
check("1.5 s late is red; memory over 3 GB is red", (by["lag_ms"]["state"], by["rss_mb"]["state"], r["state"]), ("red", "red", "red"))
m.HEALTH_FILE.unlink()
mk(1200, start=1); minute(1100); mk(1000, stop=1); mk(999, start=2); minute(900)
check("a stop and a start is a deploy, not a crash", {c["key"]: c["value"] for c in m.health_report(now)["checks"]}["crashes"], 0)
mk(800, start=3); mk(790, start=4); mk(780, start=5)
by = {c["key"]: c for c in m.health_report(now)["checks"]}
check("starts with no stop before them are crashes: three in a row is a crash loop, red",
      (by["crashes"]["value"], by["crashes"]["state"], by["starts"]["value"]), (3, "red", 5))
mk(60, sessions={"big": {"tx_mb": 1153, "rss_mb": 600, "conv_mb": 40}, "small": {"tx_mb": 3, "rss_mb": 7000, "conv_mb": 1}})
r = m.health_report(now)
by = {c["key"]: c for c in r["checks"]}
check("a session with a transcript over 1 GB, and one whose agent holds 7 GB, are red and named first",
      (by["tx_mb"]["state"], by["sess_rss_mb"]["state"], r["sessions"][0]["name"]), ("red", "red", "big"))

# --- bounded, private, and never in the way
m.HEALTH_FILE.unlink()
m.HEALTH_MAX = 2000
for i in range(200):
    m.health_write({"t": i, "pad": "x" * 50})
check("the file is rotated, one old copy kept",
      (m.HEALTH_FILE.stat().st_size <= 2100, Path(str(m.HEALTH_FILE) + ".old").exists()), (True, True))
check("and is private", oct(m.HEALTH_FILE.stat().st_mode & 0o777), "0o600")
m.HEALTH_FILE = tmp / "no" / "such" / "dir" / "health.jsonl"
try:
    m.health_write({"t": 1})
    m.health_req("/x", 9.0)
    m.health_req(None, 0.1)
    m.health_req("/x", "not a number")
    survived = True
except Exception:
    survived = False
check("with nowhere to write, and with nonsense handed to it, nothing is raised", survived)
check("and the report of nothing is a report", m.health_report(now)["state"], "ok")

# --- the cost: this is on every request
m.health_line(1.0, 1.0, 60.0, 0.0, 0.0)
t0 = time.process_time()
for i in range(10000):
    m.health_req("/api/ask?name=s%d" % (i % 40), 0.004)
m.health_line(1.0, 1.0, 60.0, 0.0, 0.0)
cost = time.process_time() - t0
check("ten thousand requests and their minute's line cost under 50 ms of CPU (%.1f ms)" % (cost * 1000), cost < 0.05)

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

"""What the harnesses ran, against what there is to run.

Reads the file tests/cov/sitecustomize.py wrote (ROOST_COV) and reports,
for each of roost's Python files: executable lines run, the functions never
entered, and for server.py the routes whose branch was never taken. The
page templates are strings, so they count as nothing here -- the browser
harnesses are what cover those.
Run: python3 tests/cov_report.py [cov-file] [--all]
"""
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
args = [a for a in sys.argv[1:] if not a.startswith("--")]
COV = Path(args[0] if args else os.environ.get("ROOST_COV") or
           "/tmp/roost-test-%d/cov.log" % os.getuid())
ALL = "--all" in sys.argv
FILES = ["server.py", "ccmsg", "roost-guard", "roost-watch", "roost-handoff"]

ran = defaultdict(set)
try:
    for ln in COV.read_text().splitlines():
        name, _, n = ln.rpartition(":")
        if n.isdigit():
            ran[name].add(int(n))
except OSError:
    sys.exit("no coverage file at %s -- run: bash tests/coverage.sh" % COV)


def code_objects(co):
    yield co
    for c in co.co_consts:
        if hasattr(c, "co_code"):
            yield from code_objects(c)


tot_run = tot_all = 0
for name in FILES:
    path = REPO / "src" / name
    src = path.read_text()
    top = compile(src, str(path), "exec")
    lines_all, funcs = set(), []
    for co in code_objects(top):
        own = {ln for _, _, ln in co.co_lines() if ln}
        # A def's own line runs when the module loads; a function is entered
        # when a line inside its body runs.
        body = own - {co.co_firstlineno}
        lines_all |= own
        if co is not top and co.co_name not in ("<lambda>", "<listcomp>", "<genexpr>", "<dictcomp>", "<setcomp>"):
            funcs.append((co.co_firstlineno, co.co_qualname, body))
    got = ran[name] & lines_all
    tot_run += len(got)
    tot_all += len(lines_all)
    never = sorted((ln, q, len(b)) for ln, q, b in funcs if b and not (b & ran[name]))
    part = sorted(((len(b - ran[name]), ln, q, len(b)) for ln, q, b in funcs
                   if b and (b & ran[name]) and len(b - ran[name]) >= 12), reverse=True)
    print("%-14s %5d of %5d executable lines run (%.0f%%); %d of %d functions never entered"
          % (name, len(got), len(lines_all), 100.0 * len(got) / max(1, len(lines_all)), len(never), len(funcs)))
    if never:
        print("   never entered (line, name, its lines):")
        for ln, q, n in (never if ALL else sorted(never, key=lambda x: -x[2])[:60]):
            print("      %6d  %-34s %d" % (ln, q, n))
    if part:
        print("   entered, with the most lines not run (missed/of, line, name):")
        for miss, ln, q, n in (part if ALL else part[:25]):
            print("      %4d/%-4d %6d  %s" % (miss, n, ln, q))
    if name == "server.py":
        sl = src.split("\n")
        routes = [(i + 1, m.group(1)) for i, l in enumerate(sl)
                  for m in [re.search(r'self\.path(?:\.startswith\(|\s*==\s*|\s+in\s+\()\s*"(/[A-Za-z0-9_/.-]*)"', l)] if m]
        missed = []
        for i, (ln, r) in enumerate(routes):
            end = routes[i + 1][0] if i + 1 < len(routes) else ln + 40
            inside = {x for x in lines_all if ln < x < end}
            if inside and not (inside & ran[name]):
                missed.append(r)
        print("   routes whose branch no harness took (%d of %d): %s"
              % (len(missed), len(routes), " ".join(missed) or "none"))
print("\nall: %d of %d executable lines (%.0f%%)" % (tot_run, tot_all, 100.0 * tot_run / max(1, tot_all)))

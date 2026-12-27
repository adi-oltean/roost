"""Which root a path is under: the file viewer's containment, and what turns
a file name in a conversation into a link.

It asked `root in path.parents`, which builds a path object for every folder
above the path, for every root: 1.6 of the 1.7 seconds a page's first fetch
of a conversation cost. It compares the paths' text now, and must give the
answer the old way gave -- for every kind of path that can be put to it.
Run: python3 tests/rootof_unit.py
"""
import importlib.util
import os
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


def old_root_of(path):                      # as it was
    best, sticky_of = None, False
    for d, sticky in m.FILE_ROOTS:
        if path == d or d in path.parents:
            if best is None or len(str(d)) > len(str(best)):
                best, sticky_of = d, sticky
    return best, sticky_of


tmp = Path(tempfile.mkdtemp(prefix="roost-root-")).resolve()
for d in ("src/proj/sub/deep", "src/project", "src/proj2", "shared", "other"):
    (tmp / d).mkdir(parents=True)
m.FILE_ROOTS = [(tmp / "src", False), (tmp / "src" / "proj", False), (tmp / "shared", True), (Path("/tmp"), True)]
P = Path
cases = [
    tmp / "src", tmp / "src" / "proj", tmp / "src" / "proj" / "sub" / "deep" / "x.md",
    tmp / "src" / "project" / "a",          # a name that begins with a root's name is not under it
    tmp / "src" / "proj2", tmp / "srcx", tmp / "sr", tmp, tmp / "other" / "y", tmp / "shared" / "z",
    P("/"), P("/tmp"), P("/tmp/x/y"), P("/tmpx"), P("/etc/passwd"), P("/home"),
    P("//tmp/x"), P("//" + str(tmp).lstrip("/") + "/src/a"),     # POSIX keeps "//" apart from "/"
    P(str(tmp / "src") + "/proj/../../other/secret"),            # unresolved: as text it is under src
    tmp / "src" / "proj" / "caf\u00e9" / "\u6587", tmp / "src" / " spaced" / "a b",
]
bad = [(str(c), m.root_of(c), old_root_of(c)) for c in cases if m.root_of(c) != old_root_of(c)]
check("for %d paths -- inside, beside, above, look-alikes, '//', odd names -- the answer is the old one" % len(cases), bad, [])
check("the innermost root wins", m.root_of(tmp / "src" / "proj" / "sub" / "x")[0], tmp / "src" / "proj")
check("a folder whose name starts with a root's name is not under it",
      m.root_of(tmp / "src" / "project" / "a")[0], tmp / "src")
check("outside every root is no root", m.root_of(Path("/etc/passwd")), (None, False))
check("a shared root says so", m.root_of(tmp / "shared" / "z"), (tmp / "shared", True))

# Through the door the file viewer uses: a way out by ".." or a link is still refused.
os.symlink("/etc", tmp / "src" / "proj" / "out")
(tmp / "src" / "proj" / "ok.md").write_text("x")
check("a file under a root is served", m.safe_file(str(tmp / "src" / "proj" / "ok.md")), tmp / "src" / "proj" / "ok.md")
check("a path that climbs out with .. is not", m.safe_file(str(tmp / "src" / "proj") + "/../../other/secret"), None)
check("nor one that leaves through a link", m.safe_file(str(tmp / "src" / "proj" / "out" / "passwd")), None)

# And the point of it.
deep = tmp / "src" / "proj" / "sub" / "deep" / "a" / "b" / "c" / "d.py"
m.FILE_ROOTS = m.FILE_ROOTS + [(tmp / ("r%d" % i), False) for i in range(40)]
t = time.process_time()
for _ in range(2000):
    m.root_of(deep)
new = time.process_time() - t
t = time.process_time()
for _ in range(2000):
    old_root_of(deep)
old = time.process_time() - t
check("2000 questions against 44 roots: %.0f ms, where it was %.0f ms" % (new * 1000, old * 1000), new * 8 < old)

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

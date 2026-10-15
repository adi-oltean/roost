"""A message with "~r/2" in it must render.

"~" for "about" before something with a slash -- ~r/2, ~3/n, ~12π/n, all in
one agent's answer -- read as a path in user r's home. expanduser raises
RuntimeError for a user that does not exist, nothing caught it, and the
whole web view of that session was a 500 ("RuntimeError" on the page).
Run: python3 tests/tilde_unit.py
"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("roost", REPO / "src" / "server.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
ok = True

TEXT = "The gap is ~r/2, the spacing ~3/n; at worst ~12π/n. See ~/src for more."
for label, base in (("with a base folder", str(REPO)), ("without one", "")):
    try:
        out = m.md_html(TEXT, base)
        good = "~r/2" in out and "~3/n" in out
        why = "" if good else "  -- text lost: %r" % out[:200]
    except Exception as e:                     # the bug: anything raised here is a 500
        good, why = False, "  -- raised %s: %s" % (type(e).__name__, e)
    ok = ok and good
    print("  %-5s renders %s%s" % ("ok" if good else "FAIL", label, why))
print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

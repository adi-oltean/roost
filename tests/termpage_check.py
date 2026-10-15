"""Render the terminal page the way the server does, and find the exact
token that breaks it.

An earlier check extracted the script from the TEMPLATE and node accepted
it -- so the fault is introduced by the substitutions, not present in the
source. Doing the substitutions here is the only way to see what the
browser sees.

Run: python3 tests/termpage_check.py
"""
import importlib.util
import json
import re
import subprocess
import tempfile
from pathlib import Path

spec = importlib.util.spec_from_file_location("roost", str(__import__("pathlib").Path(__file__).resolve().parents[1] / "src" / "server.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

# The same replacements the handler makes, with plausible values.
page = (m.TERMWRAP_PAGE
        .replace("__BUILD__", m.BUILD)
        .replace("__ROOTDIRS__", m._js([str(d) for d, _ in m.FILE_ROOTS]))
        .replace("__CWD__", m._js("/home/x/src/demo"))
        .replace("__HOME__", m._js("/home/x"))
        .replace("__NAME__", "demo")
        .replace("__KINDCHIP__", '<span class="kind">Claude Code</span>')
        .replace("__FILE__", m._js(""))
        .replace("__KIND__", m._js("codex"))
        .replace("__HIST__", ""))

left = sorted(set(re.findall(r"__[A-Z_]+__", page)))
print("placeholders still unreplaced: %s" % (left or "none"))

blocks = re.findall(r"<script[^>]*>(.*?)</script>", page, re.S)
print("script blocks: %d" % len(blocks))

for i, js in enumerate(blocks):
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(js)
        path = f.name
    r = subprocess.run(["node", "--check", path], capture_output=True,
                       text=True)
    if r.returncode == 0:
        print("  block %d: ok (%d lines)" % (i, js.count("\n") + 1))
        Path(path).unlink()
        continue

    print("  block %d: PARSE ERROR" % i)
    print(r.stderr[:400])
    mm = re.search(r":(\d+)\n", r.stderr)
    if mm:
        n = int(mm.group(1))
        lines = js.splitlines()
        lo, hi = max(0, n - 4), min(len(lines), n + 3)
        print("\n  context:")
        for k in range(lo, hi):
            mark = ">>" if k == n - 1 else "  "
            print("  %s %5d  %s" % (mark, k + 1, lines[k][:96]))
        bad = lines[n - 1] if n - 1 < len(lines) else ""
        print("\n  bytes on that line: %s" % json.dumps(bad[:120]))
    Path(path).unlink()

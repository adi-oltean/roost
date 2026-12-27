"""Can the security harness fail? Take each rule out, one at a time, and see.

A test of a refusal passes as long as something refuses -- including a
harness that never reaches the server, or asserts on the wrong thing. So
for each rule this makes a copy of server.py with that rule removed, runs
tests/security_e2e.py against the copy, and requires it to FAIL, on checks
that name the rule. A mutant that survives is a rule nothing is testing.

Not part of tests/all.sh: it runs the harness once per mutant (about a
minute in all). Run it when the harness or one of these rules changes.
Run: python3 tests/mutants.py
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = (REPO / "src" / "server.py").read_text()

# (what is removed, the text to find, what replaces it, words a failing check must contain)
MUTANTS = [
    ("the login check",
     "    return (not ALLOW_LOGINS) or caller_login(headers) in ALLOW_LOGINS",
     "    return True", ["refused"]),
    ("exactly one login header",
     '    return vals[0].strip().lower() if len(vals) == 1 else ""',
     '    return vals[0].strip().lower() if vals else ""', ["sent twice"]),
    ("the host check",
     "    return (name in (\"127.0.0.1\", \"localhost\", \"[::1]\")\n            or name.endswith(\".ts.net\") or name in ALLOW_HOSTS)",
     "    return True", ["not ours"]),
    ("same-origin on a POST",
     "    if site and site not in (\"same-origin\", \"none\"):\n        return False\n    origin = headers.get(\"Origin\") or \"\"",
     "    origin = headers.get(\"Origin\") or \"\"", ["POST from another site"]),
    ("the Origin comparison",
     "        if urlparse(origin).netloc != req_host(headers):\n            return False",
     "        pass", ["Origin"]),
    ("cross-site GETs",
     "        elif site and site not in (\"same-origin\", \"none\"):",
     "        elif False:", ["Sec-Fetch-Site cross-site"]),
    ("a visit being to a page, not to anything",
     "    return path.split(\"?\", 1)[0] in VISIT_PAGES",
     "    return True", ["but not a visit to"]),
    ("a visit being the document, not a frame",
     "    if (headers.get(\"Sec-Fetch-Dest\") or \"document\").lower() != \"document\":\n        return False",
     "    pass", ["frame"]),
    ("a visit being a navigation",
     "    if (headers.get(\"Sec-Fetch-Mode\") or \"\").lower() != \"navigate\":\n        return False",
     "    pass", ["fetched by another site", "fetched from another site"]),
    ("the credential deny list",
     "    name = path.name\n    if name in _DENY_NAMES or name.endswith(_DENY_SUFFIX) \\",
     "    return False\n    name = path.name\n    if name in _DENY_NAMES or name.endswith(_DENY_SUFFIX) \\", ["refused: "]),
    ("the hardlink test",
     "        if path.is_file() and path.stat().st_nlink > 1:\n            return True",
     "        pass", ["hardlink"]),
    ("resolving through symlinks before deciding",
     "        f = f.resolve()\n    except (OSError, ValueError, RuntimeError):\n        return None\n    root, owner_only = root_of(f)",
     "        f = Path(os.path.abspath(f))\n    except (OSError, ValueError, RuntimeError):\n        return None\n    root, owner_only = root_of(f)",
     ["a link"]),
    ("the fsmonitor pin",
     '    "core.fsmonitor=false", "core.hooksPath=/dev/null", "core.sshCommand=",',
     '    "core.hooksPath=/dev/null", "core.sshCommand=",', ["fsmonitor did not run"]),
    ("blanking the repository's filters",
     "        for k in out.split():\n            args += [\"-c\", k + \"=\"]",
     "        pass", ["clean filter did not run"]),
    ("escaping the refused login",
     "            self._send(403, DENIED.replace(\"__WHO__\", _html.escape(who)),\n                       \"text/html\")\n            return\n        # Another site may link here",
     "            self._send(403, DENIED.replace(\"__WHO__\", who),\n                       \"text/html\")\n            return\n        # Another site may link here",
     ["escaped"]),
    ("the nonce on scripts",
     "    page = (page.replace(\"<script>\", '<script nonce=\"%s\">' % n)",
     "    page = (page.replace(\"<script>\", '<script>')", ["nonce"]),
]

ok = True
tmp = Path(tempfile.mkdtemp(prefix="roost-mutants-"))
for i, (what, find, repl, words) in enumerate(MUTANTS):
    if SRC.count(find) != 1:
        ok = False
        print("  FAIL  %-44s the code it removes was not found exactly once (%d): update this list"
              % (what, SRC.count(find)))
        continue
    mutant = tmp / ("server-%d.py" % i)
    mutant.write_text(SRC.replace(find, repl))
    r = subprocess.run([sys.executable, str(REPO / "tests" / "security_e2e.py")],
                       env=dict(os.environ, ROOST_SERVER_SRC=str(mutant)),
                       capture_output=True, text=True, timeout=300)
    fails = [l.strip() for l in r.stdout.splitlines() if l.strip().startswith("FAIL")]
    named = [l for l in fails if any(w in l for w in words)]
    good = r.returncode != 0 and bool(named)
    ok = ok and good
    print("  %-5s without %-40s %s" % ("ok" if good else "FAIL", what + ":",
          ("caught, %d check(s) fail, e.g. %s" % (len(fails), named[0][6:76])) if good else
          ("SURVIVED -- nothing tests this rule" if not fails else
           "failed, but on no check that names it: " + fails[0][:80])))
print("\n%s" % ("every rule taken out is caught" if ok else "FAILED"))
sys.exit(0 if ok else 1)

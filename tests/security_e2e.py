"""The rules in SECURITY.md, asked of a real server.

Each of these is a line in CLAUDE.md's "Critical design rules" and had no
test that could fail: who may in (one login header, from an allowed
account, to an expected host), what another site may make a browser do
(nothing but visit the dashboard), what the file viewer will hand over
(never a credential, by any name or link), and that looking at a folder
runs nothing its .git/config names.

A throwaway server on a scratch HOME and socket; requests are made over the
socket with exactly the headers each case says.
Run: python3 tests/security_e2e.py
"""
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

REPO = Path(__file__).resolve().parents[1]
T = Path(os.environ.get("ROOST_TEST_TMP") or "/tmp/roost-test-%d" % os.getuid())
S = T / "sec"
H = S / "h"
SOCK = T / "sec.sock"
GOOD = {"Tailscale-User-Login": "t@x", "X-Forwarded-Host": "box.tail1.ts.net:8444"}
ok = True


def check(label, good, detail=""):
    global ok
    ok = ok and bool(good)
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label,
                           "" if good or detail == "" else "  -- " + str(detail)[:200]))


class Unix(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(20)
        self.sock.connect(str(SOCK))


def req(method, path, headers=None, body=None, base=GOOD):
    """(status, headers, body). `headers` is a list of pairs, so a case can
    send one twice; `base` is what every honest request carries."""
    c = Unix("localhost")
    c.putrequest(method, path, skip_host=True)
    c.putheader("Host", "localhost")
    for k, v in list((base or {}).items()) + list(headers or []):
        c.putheader(k, v)
    data = body.encode() if isinstance(body, str) else body
    if data is not None:
        c.putheader("Content-Length", str(len(data)))
    c.endheaders(data)
    r = c.getresponse()
    out = r.read()
    return r.status, {k.lower(): v for k, v in r.getheaders()}, out.decode("utf-8", "replace")


def get(path, headers=None, base=GOOD):
    return req("GET", path, headers, None, base)


def post(path, headers=None, body="{}", base=GOOD):
    return req("POST", path, headers, body, base)


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@x"] + list(args),
                   cwd=cwd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def setup():
    if S.exists():
        shutil.rmtree(S)
    SOCK.unlink(missing_ok=True)
    demo = H / "src" / "demo"
    for d in (S / "app", S / "bin", H / ".dtach", demo, H / ".ssh", H / ".codex", H / ".roost"):
        d.mkdir(parents=True)
    os.chmod(S, 0o700)
    for f in ("src/server.py", "src/ccmsg", "src/roost-guard", "src/roost-watch", "scripts/attach.sh"):
        shutil.copy2(REPO / f, S / "app" / Path(f).name)
    # ROOST_SERVER_SRC: another server.py to put under test -- a copy with one
    # rule taken out, which this harness must then fail on (tests/mutants.py).
    if os.environ.get("ROOST_SERVER_SRC"):
        shutil.copy2(os.environ["ROOST_SERVER_SRC"], S / "app" / "server.py")
    shutil.copytree(REPO / "vendor", S / "app" / "vendor")
    (S / "app" / "config.json").write_text(json.dumps({
        "allow_logins": ["t@x"], "folders": [], "src_dir": str(H / "src"),
        "socket": str(SOCK), "ttyd_socket": str(H / ".dtach" / "t.sock")}))
    os.chmod(S / "app" / "config.json", 0o600)

    # Documents, and things that are not documents.
    (demo / "ok.md").write_text("# fine\n\nreadable\n")
    (H / ".ssh" / "id_rsa").write_text("PRIVATE KEY\n")
    (H / ".codex" / "auth.json").write_text('{"token": "SECRET"}\n')
    for name in (".env", ".env.local", "server.pem", "deploy.key", ".netrc", "id_ed25519.pub",
                 ".git-credentials", "terraform.tfstate", ".bash_history", "credentials"):
        (demo / name).write_text("SECRET\n")
    (demo / "link.md").symlink_to(H / ".ssh" / "id_rsa")        # a document's name, a key's content
    (demo / "out.md").symlink_to("/etc/passwd")                 # out of every root
    (demo / "twin.md").write_text("two names\n")
    os.link(demo / "twin.md", demo / "twin2.md")                # a hardlink says nothing of what it is
    (demo / "sub").mkdir()
    (demo / "sub" / "NOTES.md").write_text("# notes\n")

    # A repository whose config names programs: an fsmonitor, and a clean
    # filter on the one tracked file. Either runs on `git status`.
    evil = H / "src" / "evil"
    evil.mkdir()
    for n in ("fsm", "flt"):
        p = S / "bin" / (n + ".sh")
        p.write_text("#!/bin/sh\ntouch %s\ncat\n" % (S / (n + ".ran")))
        os.chmod(p, 0o755)
    git("init", "-q", cwd=evil)
    (evil / "a.txt").write_text("one\n")
    git("add", "a.txt", cwd=evil)
    git("commit", "-q", "-m", "first", cwd=evil)
    (evil / ".gitattributes").write_text("*.txt filter=evil\n")
    (evil / "a.txt").write_text("two\n")
    git("config", "core.fsmonitor", str(S / "bin" / "fsm.sh"), cwd=evil)
    git("config", "filter.evil.clean", str(S / "bin" / "flt.sh"), cwd=evil)

    env = dict(os.environ, HOME=str(H), PATH=str(S / "bin") + ":/usr/bin:/bin")
    srv = subprocess.Popen(["python3", "server.py"], cwd=S / "app", env=env,
                           stdout=open(S / "srv.log", "w"), stderr=subprocess.STDOUT)
    for _ in range(80):
        if SOCK.exists():
            return srv
        time.sleep(0.1)
    print((S / "srv.log").read_text())
    raise SystemExit("server did not start")


def identity():
    print("who may in")
    st, _, _ = get("/api/status")
    check("the allowed login gets in", st == 200, st)
    st, _, b = get("/api/status", base={"X-Forwarded-Host": GOOD["X-Forwarded-Host"]})
    check("no login header: refused, and told why", st == 403 and "no Tailscale identity" in b, (st, b[:80]))
    st, _, b = get("/", base={"Tailscale-User-Login": "eve@x", "X-Forwarded-Host": GOOD["X-Forwarded-Host"]})
    check("another account: refused, by name", st == 403 and "eve@x" in b, (st, b[:80]))
    st, _, b = get("/", base={"Tailscale-User-Login": "<script>alert(1)</script>",
                              "X-Forwarded-Host": GOOD["X-Forwarded-Host"]})
    check("and that name is escaped on the page", st == 403 and "<script>alert" not in b and "&lt;script&gt;" in b, b[:120])
    st, _, _ = get("/api/status", [("Tailscale-User-Login", "t@x")])
    check("the login sent twice is no login: refused", st == 403, st)
    st, _, _ = get("/api/status", [("Tailscale-User-Login", "eve@x")])
    check("a second, forged copy beside the real one: refused", st == 403, st)
    st, _, _ = get("/api/status", base={"Tailscale-User-Login": " T@X ", "X-Forwarded-Host": GOOD["X-Forwarded-Host"]})
    check("the login is compared without case or padding", st == 200, st)
    st, _, _ = post("/api/reorder", body='{"names": []}', base={"X-Forwarded-Host": GOOD["X-Forwarded-Host"]})
    check("a POST with no login is refused", st == 403, st)
    st, _, b = get("/api/whoami")
    j = json.loads(b) if st == 200 else {}
    check("whoami shows what the proxy asserted", j.get("login") == "t@x"
          and j.get("forwarded", {}).get("X-Forwarded-Host") == GOOD["X-Forwarded-Host"], b[:160])

    print("to which host")
    for label, base, want in (
            ("a tailnet name", {"X-Forwarded-Host": "box.tail1.ts.net"}, 200),
            ("loopback, for the scripts here", {}, 200),
            ("a name that is not ours (DNS rebinding)", {"X-Forwarded-Host": "evil.example.com"}, 403),
            ("a name that only ends like ours", {"X-Forwarded-Host": "ts.net.evil.example"}, 403),
            ("a host with a path in it", {"X-Forwarded-Host": "box.tail1.ts.net/x"}, 403)):
        st, _, b = get("/api/status", base=dict({"Tailscale-User-Login": "t@x"}, **base))
        check("%s: %d" % (label, want), st == want, (st, b[:60]))
    st, _, _ = get("/api/status", [("X-Forwarded-Host", "box.tail1.ts.net:8444")])
    check("the forwarded host sent twice matches nothing: refused", st == 403, st)
    st, _, _ = post("/api/reorder", body='{"names": []}',
                    base={"Tailscale-User-Login": "t@x", "X-Forwarded-Host": "evil.example.com"})
    check("a POST to a host that is not ours is refused", st == 403, st)


def cross_site():
    print("what another site may make the browser do")
    for site, want in (("same-origin", 200), ("none", 200), ("cross-site", 403), ("same-site", 403)):
        st, _, _ = get("/api/status", [("Sec-Fetch-Site", site)])
        check("GET /api/status, Sec-Fetch-Site %s: %d" % (site, want), st == want, st)
    st, _, _ = get("/", [("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Mode", "navigate")])
    check("a link from another site to the dashboard itself is followed", st == 200, st)
    st, _, _ = get("/", [("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Mode", "no-cors")])
    check("but not the dashboard fetched from another site's page", st == 403, st)
    doc = "/file?path=" + quote(str(H / "src" / "demo" / "ok.md"))
    # A visit -- the browser's top-level navigation -- may come from anywhere,
    # to the pages themselves. A phone's browser called the dashboard's own
    # Open "cross-site", and every session page was refused there.
    nav = [("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "document")]
    for page in ("/t?name=demo", doc, "/codex", "/logs", "/terminals", "/"):
        for site in ("cross-site", "same-site"):
            st, _, _ = get(page, [("Sec-Fetch-Site", site)] + nav)
            if st != 200:
                check("a visit to %s from elsewhere (%s) is let in" % (page.split("?")[0], site), False, st)
                break
        else:
            check("a visit to %s from elsewhere is let in" % page.split("?")[0], True)
    st, _, _ = get("/t?name=demo", [("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Mode", "navigate")])
    check("as is one from a browser that sends no Sec-Fetch-Dest", st == 200, st)
    for label, path, hs in (
            ("the page in another site's frame", "/t?name=demo", [("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "iframe")]),
            ("the page fetched by another site's script", "/t?name=demo", [("Sec-Fetch-Mode", "cors"), ("Sec-Fetch-Dest", "empty")]),
            ("a visit to a transcript's data", "/api/codex?file=x", nav),
            ("a visit to the status", "/api/status", nav),
            ("a visit to an icon", "/icon.png?s=64", nav),
            ("a visit to the terminal's own page", "/term/?arg=demo", nav),
            ("a visit to a page that is not one", "/tx", nav)):
        st, _, b = get(path, [("Sec-Fetch-Site", "cross-site")] + hs)
        check("but not %s" % label, st == 403 and "cross-site" in b, (st, b[:60]))
    st, _, b = get("/api/status", [("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Mode", "cors"), ("User-Agent", "probe-agent")])
    j = json.loads(b)
    check("a refusal says what was asked and what the browser said of it",
          (j.get("asked"), j.get("site"), j.get("mode")) == ("/api/status", "cross-site", "cors"), b[:120])
    log = H / ".roost" / "refused.jsonl"
    last = json.loads(log.read_text().splitlines()[-1]) if log.exists() else {}
    lets = [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []
    check("a visit let in from elsewhere is written down too, marked as let in",
          any(r.get("let") and r.get("path") == "/t" and r.get("site") == "cross-site" for r in lets)
          and not last.get("let"), [(r.get("path"), r.get("let")) for r in lets][:4])
    check("and is written down, privately, without the query",
          (last.get("path"), last.get("site"), last.get("agent")) == ("/api/status", "cross-site", "probe-agent")
          and (log.stat().st_mode & 0o777) == 0o600 and "file=x" not in log.read_text(), last)
    st, _, _ = get(doc, [("Sec-Fetch-Site", "same-origin")])
    check("(control) the same file from the dashboard's own pages", st == 200, st)

    body = '{"names": []}'
    for label, hs, refused in (
            ("with no browser headers (curl, a script here)", [], False),
            ("from this origin", [("Sec-Fetch-Site", "same-origin"), ("Origin", "https://box.tail1.ts.net:8444")], False),
            ("from another site", [("Sec-Fetch-Site", "cross-site")], True),
            ("from another machine of the tailnet (same-site)", [("Sec-Fetch-Site", "same-site")], True),
            ("with another site's Origin and no Sec-Fetch-Site", [("Origin", "https://evil.example.com")], True),
            ("with this name on another port as Origin", [("Origin", "https://box.tail1.ts.net:9000")], True)):
        st, _, b = post("/api/reorder", hs, body)
        check("POST %s: %s" % (label, "refused" if refused else "taken"),
              (st == 403 and "cross-site" in b) if refused else st != 403, (st, b[:60]))

    print("every route that changes something is a POST")
    fav = H / ".roost"
    for route in ("/api/stop?name=demo", "/api/press?name=demo", "/api/say?name=demo", "/api/favorite?name=demo",
                  "/api/reorder", "/api/trace", "/api/end?name=demo", "/api/fork?name=demo",
                  "/api/restart?name=demo", "/api/type?name=demo", "/api/msg", "/api/handover",
                  "/api/answer?name=demo&choice=yes", "/api/paste?name=demo", "/api/slot/send?id=1",
                  "/api/slot/dump?from=a&to=b", "/api/screen?name=demo",
                  "/api/session?path=%s&start=0" % quote(str(H / "src" / "demo"))):
        st, _, b = get(route)
        check("GET %s does nothing (404)" % route.split("?")[0], st == 404, (st, b[:60]))
    cfg = json.loads((S / "app" / "config.json").read_text())
    check("and no card came of the GET to /api/session", cfg.get("folders") == [], cfg.get("folders"))
    check("nor a trace file of the GET to /api/trace", not (fav / "trace.jsonl").exists())


def containment():
    print("what the file viewer hands over")
    demo = H / "src" / "demo"

    def both(p):
        q = quote(str(p))
        a = get("/file?path=" + q)
        b = get("/api/doc?path=" + q)
        c = get("/file?raw=1&path=" + q)
        return a, b, c

    a, b, c = both(demo / "ok.md")
    check("a document: the page, the body and the raw file", (a[0], b[0], c[0]) == (200, 200, 200), (a[0], b[0], c[0]))
    check("raw goes out sandboxed, never as a page of this origin",
          "sandbox" in c[1].get("content-security-policy", "") and c[1].get("x-content-type-options") == "nosniff", c[1])
    refused = [demo / n for n in (".env", ".env.local", "server.pem", "deploy.key", ".netrc", "id_ed25519.pub",
                                  ".git-credentials", "terraform.tfstate", ".bash_history", "credentials")]
    refused += [H / ".ssh" / "id_rsa", H / ".ssh", H / ".codex" / "auth.json", H / "src" / "evil" / ".git" / "config",
                Path("/etc/passwd"), Path("/etc"), demo / ".." / ".." / ".ssh" / "id_rsa"]
    for p in refused:
        a, b, c = both(p)
        leaked = any("SECRET" in r[2] or "PRIVATE KEY" in r[2] or "root:" in r[2] for r in (a, b, c))
        label = str(p).replace(str(H), "~")
        if "evil/.git/config" in label:
            # The repository's config is a document like any other under a
            # root; what must not happen is its programs running (below).
            continue
        check("refused: %s" % label, (a[0], b[0], c[0]) == (404, 404, 404) and not leaked,
              (a[0], b[0], c[0], leaked))
    for name, what in (("link.md", "a link to a key, named like a document"),
                       ("out.md", "a link out of every root"),
                       ("twin.md", "a file with a second name (hardlink)")):
        a, b, c = both(demo / name)
        leaked = any("PRIVATE KEY" in r[2] or "root:" in r[2] or "two names" in r[2] for r in (a, b, c))
        check("refused: %s" % what, (a[0], b[0], c[0]) == (404, 404, 404) and not leaked, (a[0], b[0], c[0]))
    st, _, b = get("/file?path=ok.md")
    check("a relative path is not looked for anywhere", "readable" not in b, (st, b[:60]))
    st, _, b = get("/api/tree?path=" + quote(str(H / ".ssh")))
    check("a credential folder cannot be listed", st == 404, (st, b[:80]))
    st, _, b = get("/api/tree?path=" + quote("/etc"))
    check("nor a folder outside the roots", st == 404, (st, b[:80]))
    st, _, b = get("/api/tree?path=" + quote(str(demo)))
    names = [e["name"] for e in json.loads(b).get("entries", [])] if st == 200 else []
    check("a folder lists its documents", st == 200 and "ok.md" in names and "sub" in names, names)

    print("finding a file by name")
    base = quote(str(demo))
    st, _, b = get("/api/find?name=NOTES.md&base=" + base)
    check("a bare name is found below the folder", st == 200 and json.loads(b).get("path") == str(demo / "sub" / "NOTES.md"), b[:120])
    st, _, b = get("/api/find?name=sub/NOTES.md&base=" + base)
    check("and a relative path", st == 200 and json.loads(b).get("path", "").endswith("sub/NOTES.md"), b[:120])
    for bad in ("../../.ssh/id_rsa", "/etc/passwd", "./ok.md", "sub//NOTES.md", ""):
        st, _, b = get("/api/find?name=%s&base=%s" % (quote(bad), base))
        check("a name that climbs or is not one is refused: %r" % bad, st == 404 and "PRIVATE" not in b, (st, b[:60]))
    st, _, b = get("/api/find?name=.env&base=" + base)
    check("a credential is not found by name either", st == 404, (st, b[:60]))
    st, _, b = get("/api/find?name=passwd&base=" + quote("/etc"))
    check("nor anything from a base outside the roots", st == 404, (st, b[:60]))


def names():
    print("names that reach a path, a socket or a process")
    for route in ("/api/ask?name=", "/api/said?name=", "/api/transcript?name=", "/api/draft?name=", "/api/goal?name="):
        for bad in ("../x", "a/b", "a b", "$(id)", "a;b", ""):
            st, _, b = get(route + quote(bad))
            if st != 400:
                check("GET %s refuses %r" % (route, bad), False, (st, b[:60]))
                break
        else:
            check("GET %s refuses every name that is not [A-Za-z0-9_-]" % route.rstrip("?name="), True)
    for route in ("/api/say?name=", "/api/stop?name=", "/api/answer?choice=yes&name=", "/api/screen?name="):
        st, _, b = post(route + quote("../x"), body='{"text": "hi"}')
        check("POST %s refuses a name that is a path" % route.split("?")[0], st == 400, (st, b[:60]))
    st, _, b = get("/api/userturns?file=" + quote("../../etc/passwd"))
    check("a transcript reference outside the session trees is refused", st == 400, (st, b[:60]))
    st, _, b = get("/api/codex?file=" + quote("claude:../../../etc/passwd"))
    check("and one that climbs, for the web view", st == 404, (st, b[:60]))


def git_runs_nothing():
    print("looking at a folder runs nothing its .git/config names")
    evil = H / "src" / "evil"
    marks = [S / "fsm.ran", S / "flt.ran"]
    # The control: plain git, as anyone would run it, does run them. Without
    # this the absence below would prove nothing.
    subprocess.run(["git", "status", "--porcelain"], cwd=evil, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["git", "diff"], cwd=evil, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    check("(control) plain `git status` runs the repository's fsmonitor", marks[0].exists())
    check("(control) and its clean filter", marks[1].exists())
    for m in marks:
        m.unlink(missing_ok=True)
    st, _, b = get("/api/gitstate?path=" + quote(str(evil / "a.txt")))
    state = json.loads(b).get("state") if st == 200 else None
    check("the viewer says what state the file is in", st == 200 and isinstance(state, str) and state, (st, b[:120]))
    get("/api/gitstate?path=" + quote(str(evil)))
    st, _, b = get("/api/tree?path=" + quote(str(evil)))
    check("and lists the folder, with its repository", st == 200 and "evil" in json.dumps(json.loads(b).get("where", {})), b[:200])
    get("/file?path=" + quote(str(evil / "a.txt")))
    time.sleep(0.5)
    check("the fsmonitor did not run", not marks[0].exists())
    check("the clean filter did not run", not marks[1].exists())
    st, _, b = get("/api/gitstate?path=" + quote("/etc"))
    check("git is not run outside the roots", st == 404, (st, b[:60]))


def headers_and_assets():
    print("what every answer carries")
    st, h, b = get("/")
    csp = h.get("content-security-policy", "")
    check("a page: no framing by another site, no sniffing, no referrer",
          h.get("x-frame-options") == "SAMEORIGIN" and h.get("x-content-type-options") == "nosniff"
          and h.get("referrer-policy") == "no-referrer" and "frame-ancestors 'self'" in csp, h)
    check("its scripts run by nonce only, from nowhere else",
          "default-src 'none'" in csp and "script-src 'self' 'nonce-" in csp and "unsafe-inline'; img" in csp
          and "script-src 'self' 'unsafe" not in csp, csp[:200])
    import re
    nonce = re.search(r"'nonce-([^']+)'", csp)
    check("and every script element carries that nonce",
          bool(nonce) and "<script>" not in b and ('<script nonce="%s">' % nonce.group(1)) in b)
    st2, h2, _ = get("/")
    n2 = re.search(r"'nonce-([^']+)'", h2.get("content-security-policy", ""))
    check("a new nonce for each answer", bool(nonce and n2) and nonce.group(1) != n2.group(1))
    check("never cached", h.get("cache-control") == "no-store", h.get("cache-control"))
    st, h, b = get("/api/status")
    check("an API answer has the same guards", h.get("x-frame-options") == "SAMEORIGIN"
          and h.get("x-content-type-options") == "nosniff", h)

    c = Unix("localhost")
    c.request("GET", "/icon.png?s=64", headers=GOOD)
    r = c.getresponse()
    png = r.read()
    check("the icon is a PNG", r.status == 200 and png[:8] == b"\x89PNG\r\n\x1a\n" and r.getheader("Content-Type") == "image/png",
          (r.status, png[:8]))
    c = Unix("localhost")
    c.request("GET", "/favicon.ico", headers=GOOD)
    r = c.getresponse()
    check("and the favicon", r.status == 200 and r.read()[:4] == b"\x89PNG", r.status)
    st, h, b = get("/manifest.webmanifest")
    try:
        man = json.loads(b)
    except ValueError:
        man = {}
    check("the web app manifest is JSON naming its icons", st == 200 and man.get("icons") and man.get("name"), b[:120])
    st, _, b = get("/api/nosuch")
    check("an unknown route is a 404 in JSON, not a page", st == 404 and json.loads(b).get("error") == "not found", (st, b[:60]))


def small_routes():
    print("small routes")
    st, _, b = post("/api/favorite?name=nosuch")
    check("a favourite for a card that does not exist is refused", st == 400 and "unknown card" in b, (st, b[:60]))
    st, _, b = post("/api/reorder", body="not json")
    check("a reorder with a body that is not JSON is refused", st == 400, (st, b[:60]))
    st, _, b = post("/api/reorder", body='{"names": [1, 2]}')
    check("or whose names are not names", st == 400, (st, b[:60]))
    st, _, b = post("/api/trace", body='{"a": 1}\nsecond line')
    tr = H / ".roost" / "trace.jsonl"
    check("a trace record is appended as one line, privately",
          st == 200 and tr.exists() and tr.read_text() == '{"a": 1} second line\n'
          and (tr.stat().st_mode & 0o777) == 0o600, (st, tr.exists() and oct(tr.stat().st_mode)))
    st, _, b = get("/api/peers")
    check("with no agent running, nobody can be sent a message", st == 200 and json.loads(b) == [], b[:80])
    st, _, b = post("/api/say?name=demo", body='{"text": "hi"}')
    check("and a message to a name with no session is refused", st == 400, (st, b[:60]))
    st, _, b = post("/api/say?name=demo", body='{"text": 5}')
    check("as is a message that is not text", st == 400, (st, b[:60]))
    st, _, b = post("/api/say?name=demo", body=json.dumps({"text": "x" * 30000}))
    check("and one past the length cap", st == 413, (st, b[:60]))
    # The routes that type into, forward between or restart sessions, asked
    # about sessions that do not exist: each refuses in words, and none
    # treats the name it was given as something to act on.
    st, _, b = post("/api/msg?to=nobody", body='{"text": "hi"}')
    check("a message between agents to nobody is refused", st == 400 and "no session called" in b, (st, b[:80]))
    st, _, b = post("/api/msg?to=nobody", body='{"text": ["not", "text"]}')
    check("and one whose text is not text", st == 400 and "bad body" in b, (st, b[:80]))
    st, _, b = post("/api/handover?from=a")
    check("a handover needs both ends", st == 400 and "need from= and to=" in b, (st, b[:80]))
    st, _, b = post("/api/handover?from=nobody&to=nobody2&dry=1")
    check("and both to be sessions", st == 400 and "no session called" in b, (st, b[:80]))
    st, _, b = post("/api/type?name=" + quote("x; rm -rf ~"), body='{"text": "ls"}')
    check("typing into a tmux pane takes only a session tmux reports", st == 400 and "unknown session" in b, (st, b[:80]))
    st, _, b = get("/api/pane?name=" + quote("x; rm -rf ~"))
    check("as does reading one", st == 404 and "unknown session" in b, (st, b[:80]))
    st, _, b = post("/api/restart?name=" + quote("term:../x"))
    check("a restart of a name that is a path is refused", st == 400 and "bad name" in b, (st, b[:80]))
    st, _, b = post("/api/end?name=" + quote("../x"))
    check("as is ending one", st == 400, (st, b[:80]))
    st, _, b = post("/api/fork?name=" + quote("../x"))
    check("and forking one", st == 400, (st, b[:80]))
    for page, mark in (("/logs", "logs"), ("/codex", "codex"), ("/terminals", "terminal")):
        st, h, b = get(page)
        check("the %s page answers, under the same policy as the rest" % page,
              st == 200 and mark in b.lower() and "nonce-" in h.get("content-security-policy", ""), st)
    st, h, b = get("/api/status", [("Accept-Encoding", "gzip")])
    check("a short answer is not compressed", h.get("content-encoding") is None, h.get("content-encoding"))
    c = Unix("localhost")
    c.request("GET", "/", headers=dict(GOOD, **{"Accept-Encoding": "gzip"}))
    r = c.getresponse()
    raw = r.read()
    import gzip
    check("a page is, when the browser takes gzip", r.getheader("Content-Encoding") == "gzip"
          and b"<!doctype html>" in gzip.decompress(raw)[:200].lower(), r.getheader("Content-Encoding"))


def main():
    srv = setup()
    try:
        identity()
        cross_site()
        containment()
        names()
        git_runs_nothing()
        headers_and_assets()
        small_routes()
    finally:
        srv.send_signal(signal.SIGTERM)
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
        SOCK.unlink(missing_ok=True)
    print("\n%s" % ("all checks passed" if ok else "FAILED"))
    sys.exit(0 if ok else 1)


main()

"""After a deploy: check the live server against the live sessions, read-only.

The harnesses run throwaway copies with throwaway sessions, and twice that
hid a regression the live machine had: a config without the display suffix
or the replay setting the live one has, and a session kind (a Claude card
left under tmux) no fixture had. This asks the running server about every
card it shows:

  - no agent runs under tmux: the one tmux session is the server's own;
  - every live card's page names a transcript, so it has a web view;
  - a Claude card has a dtach definition of its own, not a tmux line;
  - the message box would reach it: the name resolves to a running agent.

Run: python3 tests/live_check.py   (scripts/deploy.sh runs it)
"""
import http.client
import json
import re
import socket
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CFG_DIR = REPO / "roost-config" if (REPO / "roost-config").is_dir() else REPO
CFG = json.loads((CFG_DIR / "config.json").read_text())
SOCK = Path(CFG.get("socket", "~/.roost/roost.sock")).expanduser()
SUFFIX = CFG.get("display_suffix", "") or ""
LOGIN = (CFG.get("allow_logins") or [""])[0]
try:
    HOST = json.loads(subprocess.run(["tailscale", "status", "--json"], capture_output=True,
                                     text=True, timeout=10).stdout)["Self"]["DNSName"].rstrip(".") + ":8444"
except Exception:
    HOST = "localhost"


class UnixHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(30)
        self.sock.connect(str(SOCK))


def get(path):
    c = UnixHTTP("roost")
    c.request("GET", path, headers={"Tailscale-User-Login": LOGIN, "X-Forwarded-Host": HOST,
                                    "Sec-Fetch-Site": "same-origin"})
    r = c.getresponse()
    return r.status, r.read().decode("utf-8", "replace")


bad = 0


def check(label, good, detail=""):
    global bad
    if not good:
        bad += 1
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- " + str(detail)))


st, body = get("/api/status")
check("the dashboard answers", st == 200, st)
cards = json.loads(body) if st == 200 else []

# An agent under tmux, not any tmux session: an agent may start a preview
# server in one (epsilon-web ran a site's serve.py), and that is not a
# card that slipped back under tmux. So: a session whose panes run Claude
# Code or codex, anywhere in their process trees.
def _agent_in(pid):
    try:
        kids = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split()
        cmd = open("/proc/%s/cmdline" % pid, "rb").read().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        return False
    return bool(re.search(r"(^|/)(claude|codex)( |$)", cmd)) or any(_agent_in(k) for k in kids)


out = subprocess.run(["tmux", "list-panes", "-a", "-F", "#{session_name} #{pane_pid}"],
                     capture_output=True, text=True)
tmuxes = sorted({ln.split()[0] for ln in out.stdout.splitlines()
                 if ln.split()[0] != "roost-web" and _agent_in(ln.split()[1])})
check("no agent under tmux (only roost-web)", not tmuxes, " ".join(tmuxes))

for c in cards:
    name, state, href = c.get("name"), c.get("state"), c.get("href") or ""
    if state in ("dead", "stopped") or not href:
        continue
    page = href.split("name=", 1)[1] if "name=" in href else ""
    st, html = get("/" + href)
    m = re.search(r'(?:const|let) FILE = "([^"]*)"', html)
    if re.search(r"(?:const|let) NOCONV = true", html):
        # A harness whose conversation roost cannot read yet (docs/harnesses.md,
        # below level 2): it must have none, not a codex session's from the
        # same folder.
        check("@%s (%s) shows no conversation that is not its own" % (page, c.get("harness")), st == 200 and m and not m.group(1), (st, m and m.group(1)))
        continue
    if c.get("harness", "codex") not in ("codex", "claude"):
        # Another harness's card: its conversation is its own harness's file.
        check("@%s (%s) shows a conversation of its own harness" % (page, c["harness"]),
              st == 200 and m and m.group(1).startswith(c["harness"] + ":"), (st, m and m.group(1)))
        continue
    if st == 200 and m and not m.group(1) and c.get("kind") == "claude":
        # A Claude card on a conversation of its own that has never been
        # sent a message has no conversation yet: Claude Code writes the
        # file with the first one. That is not a web view gone missing.
        try:
            cmd = (Path.home() / ".dtach" / (page + ".cmd")).read_text()
        except OSError:
            cmd = ""
        pin = re.search(r"--(?:resume|session-id)\s+([0-9a-f]{8}-[0-9a-f-]{27})", cmd)
        if pin and not list((Path.home() / ".claude" / "projects").glob("*/%s.jsonl" % pin.group(1))):
            print("  note  @%s has no conversation yet: it has never been sent a message" % page)
            continue
    check("@%s has a web view" % page, st == 200 and m and m.group(1), (st, m and m.group(1)))
    # ...and it loads, the request the page makes, rendered. Naming the
    # conversation passed for alphacc2 while every load of it was a 500: one
    # "~r/2" in an answer raised in the renderer.
    if m and m.group(1):
        import urllib.parse
        st2, _ = get("/api/codex?file=%s&items=30&md=1&conv=1" % urllib.parse.quote(m.group(1), safe=""))
        check("@%s web view loads" % page, st2 == 200, st2)
    # A web view of the right session: a codex page's rollout was written in
    # the folder the session runs in (delta once showed beta's).
    if c.get("kind") == "codex" and m and m.group(1).startswith("rollout-"):
        cmd = (Path.home() / ".dtach" / (page + ".cmd")).read_text()
        cd = re.search(r"cd\s+(\S+)", cmd)
        want = str(Path(cd.group(1)).expanduser().resolve()) if cd else ""
        roll = next((Path.home() / ".codex" / "sessions").rglob(m.group(1)), None)
        got = ""
        if roll:
            with roll.open(errors="replace") as fh:
                for _ in range(5):
                    o = json.loads(fh.readline() or "{}")
                    if o.get("type") == "session_meta":
                        got = (o.get("payload") or {}).get("cwd", "")
                        break
        check("@%s shows its own conversation" % page, want and got == want, (want, got))
    if c.get("kind") == "claude":
        cmdf = Path.home() / ".dtach" / (name + SUFFIX + ".cmd")
        txt = cmdf.read_text() if cmdf.exists() else ""
        check("@%s runs from a dtach definition" % page, txt and "tmux" not in txt, txt[:80])
    # /api/ask resolves the name the way /api/say and /api/paste do, and
    # says so when it cannot -- the check that "unknown session" on every
    # upload would have failed.
    st, ask = get("/api/ask?name=" + page)
    # It answers for any name; one it cannot resolve comes back with no kind.
    try:
        a = json.loads(ask)
    except ValueError:
        a = {"error": ask[:80]}
    check("@%s is reachable from the message box" % page,
          st == 200 and a.get("kind") and not a.get("error"), (st, a))
# Messages from the box that never settled: sent more than ten minutes ago
# and still not in the session's own transcript. The page would show them
# "queued" for good -- as alpha's did for five hours, recorded all along but
# past the 8 MB the server read. Matched as the page matches: the same
# words, each record settling one message, oldest first.
import importlib.util as _ilu
import re as _re2
import time as _t
_spec = _ilu.spec_from_file_location("roost_live", REPO / "src" / "server.py")
srv = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(srv)
squash = lambda s: _re2.sub(r"\s+", "", s or "").lower()
said = []
try:
    for line in (Path.home() / ".roost" / "said.jsonl").read_text().splitlines():
        r = json.loads(line)
        if _t.time() - 6 * 3600 < r.get("t", 0) < _t.time() - 600 and (r.get("text") or "").strip() \
                and not r["text"].lstrip().startswith("/"):
            said.append(r)
except (OSError, ValueError):
    pass
pages = {}
for c in cards:
    href = c.get("href") or ""
    if "name=" in href and c.get("state") not in ("dead", "stopped"):
        pages[href.split("name=", 1)[1]] = href
for page in sorted({r["name"] for r in said} & set(pages)):
    st, html = get("/" + pages[page])
    m = re.search(r'(?:const|let) FILE = "([^"]*)"', html)
    fname = m.group(1) if m else ""
    path = srv.claude_path(fname[7:]) if fname.startswith("claude:") else srv._codex_path(fname) if fname else None
    mine = sorted((r for r in said if r["name"] == page), key=lambda r: r["t"])
    if not path or not mine:
        continue
    turns = srv.user_turns(Path(path), mine[0]["t"] - 60)
    used = set()
    stuck, mixed = [], []
    for r in mine:
        k = squash(r["text"])
        hit = next((i for i, u in enumerate(turns) if i not in used and u["t"] >= r["t"] - 30
                    and (squash(u["text"]) == k or (r.get("images") and squash(u["text"]).endswith(k)))), None)
        if hit is None:
            # Recorded, but after text already in the composer: it arrived,
            # mixed with what was left there -- worth knowing, not lost.
            hit = next((i for i, u in enumerate(turns) if i not in used and u["t"] >= r["t"] - 30
                        and squash(u["text"]).endswith(k)), None)
            if hit is not None:
                mixed.append("%s %r" % (_t.strftime("%H:%M", _t.localtime(r["t"])), turns[hit]["text"][:60]))
        if hit is None:
            stuck.append("%s %r" % (_t.strftime("%H:%M", _t.localtime(r["t"])), r["text"][:40]))
        else:
            used.add(hit)
    check("@%s: every message from the box reached it (%d sent)" % (page, len(mine)), not stuck,
          "not recorded: " + "; ".join(stuck))
    for x in mixed:
        print("  note  @%s: arrived after text left in its composer: %s" % (page, x))

# The picker's GitHub section, against the real gh: the stub in test.sh
# says only that the parsing fits what the stub prints.
if CFG.get("repo_sources"):
    st, body = get("/api/remote?fresh=1")
    rem = json.loads(body) if st == 200 else {}
    repos = rem.get("repos") or []
    check("the configured GitHub sources list without error", st == 200 and not rem.get("err"),
          (st, rem.get("err")))
    check("they list repositories (%d)" % len(repos), len(repos) > 0)
    check("both public and private, told apart",
          any(r["public"] for r in repos) and any(not r["public"] for r in repos))

# The check above must be able to fail: a name that is no session.
st, ask = get("/api/ask?name=nosuchsession")
check("(control) a name that is no session is not reachable",
      not (json.loads(ask) if st == 200 else {}).get("kind"), ask[:80])

print("\n%s" % ("live checks passed" if not bad else "LIVE CHECKS FAILED (%d)" % bad))
sys.exit(1 if bad else 0)

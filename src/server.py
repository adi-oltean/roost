#!/usr/bin/env python3
"""roost — every agent session on this machine, from a phone.

A roost is where the flock settles and you can see all of it at once. One
card per session, Claude Code and codex alike: what it is doing, whether it
has stopped on a question, a snippet of what it said. Tapping one opens its
terminal; the conversation is a tab in there, read from the transcript the
agent writes rather than from the screen.

Also, because a session is a thing you do work with and not just watch: a
file viewer with markdown, maths and syntax highlighting; paths in the
terminal turned into links; images pasted in from a phone; and messages
routed from one session to another.

  browser  ->  roost (this file)  ->  ttyd  ->  dtach  ->  claude | codex

dtach rather than tmux because it does no terminal emulation and no redraw,
so a full-screen TUI renders natively and still survives a disconnect.

Listens on a Unix socket (~/.roost/roost.sock), never on TCP; reach it over
`tailscale serve`, which stamps the caller's identity on every request —
that header is what the allow-list checks. Standard library only: no dependencies, no build, no daemons.
"""

import json
import math
import os
import signal
import struct
import sys
import subprocess
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The repository's top, where the config, vendor/ and the example config
# are. The code is in src/ below it; a flat copy -- what the test harnesses
# run -- has them beside it.
ROOT = HERE.parent if HERE.name == "src" else HERE

# Everything this process creates -- config, slots, pasted images, session
# definitions -- is the user's alone.
os.umask(0o077)

def write_private(path, text):
    """Replace a file atomically: a reader sees the old or the new, never a
    truncated half, and a crash mid-write leaves the old one in place."""
    path = Path(path)
    tmp = path.with_name(".%s.%d.tmp" % (path.name, os.getpid()))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    os.replace(tmp, path)

def _read_small(path, limit=65536):
    """A regular file's head, or "" -- never blocks on a FIFO or a device,
    which a checkout could plant where git keeps HEAD."""
    import stat as _stat
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return ""
    try:
        if not _stat.S_ISREG(os.fstat(fd).st_mode):
            return ""
        return os.read(fd, limit).decode("utf-8", "replace")
    except OSError:
        return ""
    finally:
        os.close(fd)

def _jobj(text):
    """A JSON object, or None. Files under ~/.claude and ~/.codex are written
    by agents, so a record may be anything: null, a list, a number where a
    string belongs. One bad file must not take the dashboard down."""
    try:
        o = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return o if isinstance(o, dict) else None

_REC_TYPES = {"pid": int, "cwd": str, "tmux": str, "sessionId": str,
              "name": str, "status": str, "bridgeSessionId": str,
              "statusUpdatedAt": (int, float)}

def session_record(path):
    """~/.claude/sessions/<pid>.json with every known field of the right type
    (a wrong-typed field is dropped), or None."""
    try:
        o = _jobj(path.read_text())
    except OSError:
        return None
    if o is None:
        return None
    for k, t in _REC_TYPES.items():
        if k in o and (not isinstance(o[k], t) or isinstance(o[k], bool)):
            del o[k]
    sid = o.get("sessionId", "")
    if sid and not all(c.isalnum() or c in "-_" for c in sid):
        del o["sessionId"]
    return o

import threading as _thr
_CFG_LOCK = _thr.RLock()        # config.json: read-modify-write
_SLOTS_LOCK = _thr.RLock()      # ~/.roost/slots.json: same

def _locked(lock):
    def wrap(fn):
        def inner(*a, **k):
            with lock:
                return fn(*a, **k)
        inner.__name__, inner.__doc__ = fn.__name__, fn.__doc__
        return inner
    return wrap

for _d in (Path.home() / ".roost", Path.home() / ".dtach"):
    try:
        _d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(_d, 0o700)
    except OSError:
        pass

# Where the config lives. A "roost-config" directory beside the code wins
# if it is there, which is the arrangement that lets it be a private
# repository of its own; otherwise the config sits next to the code, which
# is what a fresh clone gets. ROOST_CONFIG_DIR overrides both for anyone who
# wants it somewhere else entirely.
#
# A directory, not a symlinked file: write_private replaces a file by
# rename, so a symlink at config.json would be destroyed the first time a
# card was reordered -- silently, leaving the versioned copy stale.
CONFIG_DIR = Path(os.environ.get("ROOST_CONFIG_DIR")
                  or (ROOT / "roost-config" if (ROOT / "roost-config").is_dir()
                      else ROOT)).expanduser()
CONFIG = CONFIG_DIR / "config.json"

# The live config is not in this repository: the dashboard writes card_order
# and favorites back to it, and one machine's folder list is not another's. A
# fresh clone therefore starts from the template rather than from a traceback.
# This runs before anything else reads the file -- ccmsg, imported below,
# reads it too.
if not CONFIG.exists() and (ROOT / "config.example.json").exists():
    write_private(CONFIG, (ROOT / "config.example.json").read_text())
    print("config.json created from config.example.json -- edit it "
          "(allow_logins and folders at least), then restart")

# The messaging bridge is a script first and a route second, so that an agent
# can reach another agent with or without this server up.
import importlib.machinery as _ilm
import importlib.util as _ilu
_spec = _ilu.spec_from_loader("ccmsg", _ilm.SourceFileLoader(
    "ccmsg", str(Path(__file__).resolve().parent / "ccmsg")))
ccmsg = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(ccmsg)

# The command policy lives in its own file so it can be read and changed
# without reading a web server. It decides; nothing here second-guesses it.
_gspec = _ilu.spec_from_loader("roost_guard", _ilm.SourceFileLoader(
    "roost_guard", str(Path(__file__).resolve().parent / "roost-guard")))
guard = _ilu.module_from_spec(_gspec)
_gspec.loader.exec_module(guard)

def _build_id():
    """Short commit + the file's own mtime: the commit alone would not move
    while a change is uncommitted, which is exactly when it is being tested."""
    sha = ""
    try:
        sha = subprocess.run(["git", "-C", str(Path(__file__).resolve().parent),
                              "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        pass
    stamp = time.strftime("%H:%M", time.localtime(Path(__file__).stat().st_mtime))
    return (sha + "@" + stamp) if sha else stamp

BUILD = _build_id()


def _build_no():
    """The build as a number a person can read off and compare: how many
    commits the code is at. Where there is no repository to count in -- a
    copy laid somewhere -- the day and time the file was written."""
    try:
        n = subprocess.run(["git", "-C", str(Path(__file__).resolve().parent), "rev-list", "--count", "HEAD"],
                           capture_output=True, text=True, timeout=5).stdout.strip()
        if n.isdigit():
            return "#" + n
    except Exception:
        pass
    return "#" + time.strftime("%m%d-%H%M", time.localtime(Path(__file__).stat().st_mtime))


BUILD_NO = _build_no()


def _build_chip():
    """The header's "build #412": a bare "#412" did not say what it counted.
    A link to the commit it is, where the code is a GitHub checkout."""
    if _BUILD_CHIP:
        return _BUILD_CHIP[0]
    _BUILD_CHIP.append(_build_chip_made())
    return _BUILD_CHIP[0]


_BUILD_CHIP = []                       # made once: the commit does not move under a running server


def _build_chip_made():
    label = "build " + _html.escape(BUILD_NO)
    title = _html.escape("roost build %s (%s)" % (BUILD_NO, BUILD), quote=True)
    try:
        here = Path(__file__).resolve()
        slug = git_repo(here)[0]
        sha = subprocess.run(["git", "-C", str(here.parent), "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        if slug and _re.fullmatch(r"[0-9a-f]{40}", sha):
            return ('<a id="build" href="https://github.com/%s/commit/%s" target="_blank" rel="noreferrer" '
                    'title="%s — open the commit">%s</a>' % (_html.escape(slug, quote=True), sha, title, label))
    except Exception:
        pass
    return '<span id="build" title="%s">%s</span>' % (title, label)

# Changes on every start. /term is relayed through this process now, so a
# restart drops every terminal websocket -- something that never happened
# when tailscale serve proxied straight to ttyd. The page watches this and
# reloads the terminal by itself rather than leaving a dead pane.
import uuid as _uuid
SERVER_ID = _uuid.uuid4().hex[:8]
SESS_DIR = Path.home() / ".claude" / "sessions"
CFG = json.loads(CONFIG.read_text())
# Keys beginning with "_" are the template's own notes to the reader.
CFG = {k: v for k, v in CFG.items() if not k.startswith("_")}
# Unix sockets, not loopback TCP. Anything that can open 127.0.0.1 can send
# its own Tailscale-User-Login header, and "anything" is wider than it looks:
# under WSL2 every Windows process shares the loopback interface, other
# accounts on the machine share it, and so does every container with host
# networking. A socket in a 0700 directory is reachable by this account and
# by root (tailscaled) and by nothing else.
SOCK = Path(CFG.get("socket", "~/.roost/roost.sock")).expanduser()
TTYD_SOCK = Path(CFG.get("ttyd_socket", "~/.dtach/ttyd.sock")).expanduser()
SRC = Path(CFG.get("src_dir", "~/src")).expanduser()
SRC.mkdir(parents=True, exist_ok=True)  # brand-new machine: clones land here


def _xpath(s):
    """Path(s) with ~ expanded, never raising. ~name for a user that does not
    exist makes expanduser raise RuntimeError, which no OSError handler
    catches: "~r/2" (about r/2) in an agent's answer read as a path in user
    r's home, and took that session's whole web view down to a 500. It
    stays a plain name instead."""
    try:
        return Path(s).expanduser()
    except RuntimeError:
        return Path(s)


def _folders(entries):
    """name -> absolute path.

    An entry is either a folder directly under src_dir ("blog") or a path
    relative to it ("work/platform/sim") for a repo checked out inside
    another workspace. The basename becomes the button label and the tmux
    session name, so nesting stays invisible everywhere but the path.

    An entry may instead be {"path": ..., "name": ...} to override that name —
    for a directory whose on-disk name isn't what you want to see on a button
    or type after /rc (firmware on disk, "fw" here, so the button reads
    fw2 and remote control answers to fw2)."""
    out = {}
    for entry in entries:
        if isinstance(entry, dict):
            rel, name = entry["path"].strip("/"), entry["name"]
        else:
            rel = entry.strip("/")
            name = Path(rel).name
        if name in out:
            raise SystemExit(f"config.json: two folders both named {name!r}")
        out[name] = SRC / rel
    return out


FOLDERS = _folders(CFG.get("folders") or [])
# Cosmetic postfix on button labels (e.g. "2" -> "roost2") to tell this
# machine's page apart from another machine's; tmux/folder names unchanged.
SUFFIX = CFG.get("display_suffix", "")
# Where to clone a folder from when it's missing on this machine:
# clone_urls[name] if set, else clone_base/<name>.git.
CLONE_BASE = CFG.get("clone_base", "").rstrip("/")
CLONE_URLS = CFG.get("clone_urls", {})

CLAUDE_CMDS = {"claude", "node"}

# Resume the folder's last conversation; if there is none to continue,
# fall back to a fresh session on fallback_model.
#
# --autocompact 1m keeps the resumed conversation whole. The default ("auto")
# lets Claude Code compact on resume, which is the wrong trade here: these
# sessions are long-lived and their value is the accumulated history. 1M is the
# ceiling the flag accepts (values below 100k are rejected, and there is no
# "off"), and it matches the 1M-context model these sessions run on.
AUTOCOMPACT = "--autocompact 1m"
# Model for the fallback leg only — a folder with no conversation to resume.
# Not fable: it is the priciest tier ($10/$50 per MTok vs opus $5/$25, sonnet
# $3/$15), and a brand-new session in an empty folder is the last place that
# premium is worth paying. Resumed sessions are unaffected — they keep whatever
# model they were already on.
FALLBACK_MODEL = CFG.get("fallback_model", "opus")
LAUNCH = (f"claude --continue {AUTOCOMPACT} || "
          f"claude --model {FALLBACK_MODEL} {AUTOCOMPACT}")


def claude_launch(sid):
    """A new Claude card's launch, on a conversation of its own: resumed by
    id once it exists, started under that id the first time. --continue
    takes whichever conversation in the folder is newest -- a fork in the
    folder of a running session resumed that session's conversation (betacc2
    came up inside another card's), and two cards were one conversation."""
    return (f"claude --resume {sid} {AUTOCOMPACT} || "
            f"claude --session-id {sid} --model {FALLBACK_MODEL} {AUTOCOMPACT}")

# name -> {"t": press time, "hash": pane snapshot at press}. If the pane's
# transcript region hasn't changed since a press, the session isn't replying;
# the page shows "no reply since HH:MM". In-memory only — best effort.
PRESSED = {}


def tmux(*args):
    """Run a tmux command; return (exit_code, stdout)."""
    try:
        p = subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=5)
        return p.returncode, p.stdout.strip()
    except (subprocess.TimeoutExpired, OSError):
        return 1, ""



# ------------------------------------------------- tmux or dtach, per session
# A session lives under one or the other. tmux was the original and can be
# read with capture-pane; dtach cannot be read at all, which is why every
# screen-dependent thing above was replaced with a signal that does not need
# one. These four answer "which is it" and route accordingly, so the two
# kinds can coexist while sessions are moved across one at a time.

def dtach_sock(name):
    return Path.home() / ".dtach" / (name + SUFFIX)

def is_dtach(name):
    """True when this session is supervised by dtach rather than tmux."""
    try:
        return dtach_sock(name).is_socket() and _session_cmd(name) and \
            tmux("has-session", "-t", f"={name}")[0] != 0
    except OSError:
        return False

def _dtach_push_path(sock, text, newline=True):
    import socket as _s
    data = (text + ("\r" if newline else "")).encode()
    c = _s.socket(_s.AF_UNIX, _s.SOCK_STREAM)
    try:
        c.connect(str(sock))
        for i in range(0, len(data), 8):
            chunk = data[i:i + 8]
            c.sendall(bytes([0, len(chunk)]) + chunk.ljust(8, b"\0"))
    finally:
        c.close()

def state_of(name):
    """dead | shell | claude, whichever supervisor is holding the session."""
    if is_dtach(name):
        # No pane to inspect: a live claude process for this folder is the
        # only thing that says "claude", and the socket says the wrapper is
        # still there.
        return "claude" if claude_infos(name, FOLDERS.get(name, Path.home())) \
            else "shell"
    rc, _ = tmux("has-session", "-t", f"={name}")
    if rc != 0:
        return "dead"
    _, cmd = tmux("display-message", "-p", "-t", f"{name}:", "#{pane_current_command}")
    return "claude" if cmd in CLAUDE_CMDS else "shell"


def pane_hash(name):
    """Did this session move? Under dtach there is no pane, so the answer
    comes from the transcript growing instead of the screen changing."""
    if is_dtach(name):
        infos = claude_infos(name, FOLDERS.get(name, Path.home()))
        sid = infos[0].get("sessionId") if infos else ""
        f = claude_path(sid) if sid else None
        try:
            return "%d" % f.stat().st_size if f else ""
        except OSError:
            return ""
    return _pane_hash_tmux(name)

def _pane_hash_tmux(name):
    """Hash of the pane's transcript region (input box + status bar excluded,
    so idle repaints don't count as a reply)."""
    _, txt = tmux("capture-pane", "-p", "-t", f"{name}:")
    return hash("\n".join(txt.splitlines()[:-6]))


def _owner(cwd, tmux_sess):
    """Which configured folder a session record belongs to, or None.

    The tmux session name wins when it matches a folder. Otherwise the folder
    whose path is the *longest* prefix of the session's cwd owns it: a repo
    checked out inside another workspace (work/platform/sim) sits under
    the parent's path too, and without the longest-match rule the parent would
    also claim the child's session — reporting the wrong remote-control link
    and a phantom second session on the parent's button."""
    if tmux_sess in FOLDERS:
        return tmux_sess
    best, best_len = None, -1
    for n, p in FOLDERS.items():
        s = str(p)
        if (cwd == s or cwd.startswith(s + "/")) and len(s) > best_len:
            best, best_len = n, len(s)
    return best


def claude_infos(name, path):
    """Live status straight from Claude Code's own ~/.claude/sessions/<pid>.json
    (what /status shows), read-only: nothing is typed into the session.
    Returns every record whose process is alive and belongs to this tmux
    session or folder, freshest first — more than one means parallel sessions."""
    recs = []
    for f in SESS_DIR.glob("*.json"):
        j = session_record(f)
        if not j or "pid" not in j:
            continue
        try:
            comm = Path(f"/proc/{j['pid']}/comm").read_text().strip()
        except OSError:
            continue
        if comm != "claude":
            continue  # stale file from a dead or recycled pid
        if _owner(j.get("cwd", ""), j.get("tmux", "").split(":")[0]) != name:
            continue
        recs.append(j)
    recs.sort(key=lambda j: j.get("statusUpdatedAt", 0), reverse=True)
    return recs


def model_of(j):
    """Model the session is on, e.g. "fable 5". The status file doesn't carry
    it, but the session's transcript jsonl does — read the tail and take the
    newest main-chain assistant message (subagents may run other models)."""
    sid = j.get("sessionId", "")
    f = claude_path(sid) if sid else None
    if not f:
        return ""
    try:
        with open(f, "rb") as fh:
            fh.seek(max(fh.seek(0, 2) - 65536, 0))
            tail = fh.read().decode(errors="replace")
    except OSError:
        return ""
    for line in reversed(tail.splitlines()):
        obj = _jobj(line)
        msg = obj.get("message") if obj else None
        model = msg.get("model") if isinstance(msg, dict) else ""
        if isinstance(model, str) and model and not obj.get("isSidechain"):
            return model.removeprefix("claude-").replace("-", " ")
    return ""


def claude_last_said(name, limit=200):
    """The last thing this session actually said, from its own transcript.

    Better than scraping the pane even where a pane exists: the screen holds
    a spinner and a token counter, and this holds the sentence."""
    infos = claude_infos(name, FOLDERS.get(name, Path.home()))
    sid = infos[0].get("sessionId") if infos else ""
    f = claude_path(sid) if sid else None
    if not f:
        return ""
    c = rollout_conv(f)
    for role, body in reversed(c["rows"][-40:]):
        if role == "assistant" and (body or "").strip():
            return " ".join(body.split())[:limit]
    return ""

def snippet(name):
    """The last two meaningful lines of what the session said, ~200 chars.
    A dtach session is read from its transcript, which is the usual case; a
    tmux session is read from its pane. Either way it costs nothing and
    touches nothing."""
    if is_dtach(name):
        return claude_last_said(name)
    _, txt = tmux("capture-pane", "-p", "-t", f"{name}:")
    lines = [l.strip() for l in txt.splitlines()[:-6]]
    lines = [l for l in lines
             if l and not l.startswith(("❯", "─", "⏵")) and set(l) != {"─"}]
    return " ".join(lines[-2:])[:200]


# What a stopped session is stopped on.
#
# A session's own record says "waiting" and stops there: the command an agent
# has proposed is not written to its transcript until somebody answers, so a
# card could say a session was stuck without saying on what -- which is most
# of why a question can sit for hours. roost-watch, a hook that decides
# nothing, writes one line per tool call to ~/.roost/events.jsonl before the
# question is asked. If it is installed, this reads it; if it is not,
# everything below quietly returns nothing.
EVENTS = Path.home() / ".roost" / "events.jsonl"
_EV = {"mtime": 0.0, "rows": []}


def agent_events(limit=600):
    try:
        st = EVENTS.stat()
    except OSError:
        return []
    if st.st_mtime != _EV["mtime"]:
        rows = []
        try:
            for ln in EVENTS.read_text(errors="replace").splitlines()[-limit:]:
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    rows.append(r)
        except OSError:
            rows = []
        _EV["mtime"], _EV["rows"] = st.st_mtime, rows
    return _EV["rows"]


def pending_ask(cwd, since=0, max_age=7200, session=""):
    """(command, when, how many more) for the call this folder's session is
    stopped on, or None.

    Announced and not yet finished is the test, and each call is paired with
    its own completion: an agent can have several in flight, and a turn
    ending is not an answer to any of them. The oldest open call is the one
    being waited on -- anything newer arrived while it was already stuck."""
    if not cwd:
        return None
    try:
        want = str(_xpath(cwd).resolve())
    except (OSError, ValueError, RuntimeError):
        return None
    now = time.time()
    open_calls = {}                       # key -> the announcement
    for e in agent_events():
        if str(e.get("cwd") or "") != want:
            continue
        # One session's, when asked: another agent in the same folder (a
        # codex beside a Claude) has its own calls open, and lent the
        # Claude's wait its command.
        if session and e.get("session") != session:
            continue
        key = e.get("id") or ("%s\x00%s" % (e.get("tool"), e.get("cmd")))
        ev = e.get("event")
        if ev == "PreToolUse":
            open_calls[key] = e
        elif ev == "PostToolUse":
            open_calls.pop(key, None)
        elif ev == "SessionEnd":
            open_calls.clear()            # the session itself is gone
    live = [e for e in open_calls.values()
            if (e.get("cmd") or "").strip() and now - e.get("at", 0) < max_age
            and e.get("at", 0) >= since - 5       # 5s of slack either way
            and (want, (e.get("cmd") or "").strip()) not in _ANSWERED]
    if not live:
        return None
    live.sort(key=lambda e: e.get("at", 0))
    return (live[0]["cmd"].strip(), live[0].get("at", 0), len(live) - 1)


def note_for(name, st):
    """'no reply since HH:MM' if a press went unanswered, else ''."""
    rec = PRESSED.get(name)
    if not rec:
        return ""
    if st != "claude" or pane_hash(name) != rec["hash"]:
        del PRESSED[name]  # session reacted (or state changed) — clear
        return ""
    return time.strftime("no reply since %H:%M", time.localtime(rec["t"]))


def type_into(name, text):
    """Type text into the session and press Enter (small pause so
    Claude Code's slash-command menu settles before submit)."""
    if is_dtach(name):
        # Text and Enter apart, never in one write: an agent that sees them
        # arrive together takes the Enter as part of the typing.
        _dtach_push_path(dtach_sock(name), text, newline=False)
        time.sleep(0.6)
        _dtach_push_path(dtach_sock(name), "")
        return
    tmux("send-keys", "-t", f"{name}:", "-l", text)
    time.sleep(0.4)
    tmux("send-keys", "-t", f"{name}:", "Enter")

def paste_into(name, card, transport, text):
    """Type text into the session and stop there.

    An image's path is the start of a sentence, not the whole of it: you
    almost always want to say what to do with it before submitting.

    Where it goes is say_target's answer, as for a message. is_dtach() was
    asked here once, and it wants a card's folder name: given the page's
    name it looked for "alpha2" or "roost22", found nothing, and the path
    went to a tmux session that did not exist."""
    if transport == "dtach":
        _dtach_push_path(Path.home() / ".dtach" / name, text, newline=False)
        return
    tmux("send-keys", "-t", f"{card}:", "-l", text)

SAY_MAX = 20000                      # characters in one message from the page
TURN_ROOM = 4000                     # beyond it, for what goes in front: the paths of its pictures


def _clean_say(text):
    """A message typed in the page, made safe to become keystrokes.

    Newlines stay -- the message is pasted as one block, so they are part of
    it rather than an early Enter. Every other control character goes,
    including the C1 range: an ESC or a CSI in it would act on the
    terminal instead of being read, and ESC [201~ would end the paste early
    and turn the rest into keys."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    text = _re.sub(r"[\x00-\x09\x0b-\x1f\x7f\x80-\x9f]", "", text)
    return text.strip()


def say_target(name):
    """(kind, card, transport, error) for the name a terminal page carries.

    A Claude card's page is named card + display suffix; a codex terminal's
    is its own name. Either way the session has to have an agent in front
    right now -- ccmsg's test, which reads the foreground process -- because
    an Enter typed into a plain shell runs whatever came before it."""
    card = name[:-len(SUFFIX)] if SUFFIX and name.endswith(SUFFIX) else name
    if card in FOLDERS:
        kind = "claude"
    elif (Path.home() / ".dtach" / (name + ".cmd")).exists():
        kind, card = "codex", name
    else:
        return "", "", "", "unknown session"
    hit = [t for t in ccmsg.targets() if t[1] == name]
    if not hit:
        return "", "", "", "no agent is running in @%s" % name
    # A terminal card is whichever harness its definition starts: what is
    # codex's alone -- its split screen, its approval prompt -- is not asked
    # of a Grok or a Gemini session.
    if kind != "claude":
        kind = hit[0][0] if hit[0][0] != "claude" else "codex"
    return kind, card, hit[0][3], ""


def say_waiting(kind, card):
    """Stopped on a question: a permission, a trust prompt, a menu. Typed
    text and an Enter would answer it, and the highlighted answer is
    usually yes -- so nothing is sent until a person has answered it."""
    if kind == "claude":
        return waiting_on_question(card)
    said = screen_says(card)
    if bool(said and said.get("asking")) or replay_asking(card):
        return True
    if kind in ("grok", "gemini"):
        try:
            return harness_state(kind, card, (Path.home() / ".dtach" / (card + ".cmd")).read_text())[0] == "waiting"
        except OSError:
            return False
    if kind != "codex":
        return False                 # what its transcript says is codex's way of saying it
    try:
        cmd = (Path.home() / ".dtach" / (card + ".cmd")).read_text()
    except OSError:
        cmd = ""
    return codex_awaiting(cmd)


# How long to wait between a paste and its Enter. codex takes an Enter that
# follows a paste too closely as part of it -- a new line, not a send -- and
# every message from the web view sat unsent in its composer: a throwaway
# codex left "/status" unsubmitted with 0.4 s and ran it with 1.5 s.
SUBMIT_GAP = {"codex": 1.5, "claude": 0.4}


def say_into(name, card, transport, text, kind="claude"):
    """Paste text into the agent's composer as one block, then submit it.

    Bracketed paste is the form both agents already accept from a terminal
    paste: lines arrive as lines, and a block of them is not cut short at
    the first newline. The pause lets the paste settle before the Enter --
    long enough for codex, which drops an Enter that comes too soon."""
    gap = SUBMIT_GAP.get(kind, 1.5)
    if transport == "dtach":
        sock = Path.home() / ".dtach" / name
        body = "\x1b[200~" + text.replace("\n", "\r") + "\x1b[201~"
        _dtach_push_path(sock, body, newline=False)
        time.sleep(gap)
        _dtach_push_path(sock, "")
        return
    tmux("set-buffer", "-b", "roost-say", text)
    tmux("paste-buffer", "-p", "-d", "-b", "roost-say", "-t", f"{card}:")
    time.sleep(0.4)
    tmux("send-keys", "-t", f"{card}:", "Enter")


SAID_LOG = Path.home() / ".roost" / "said.jsonl"
SAID_SHOWN_S = 6 * 3600              # how far back the page looks for them


def said_log(name, text, paths):
    """Every message sent from the page, kept.

    An agent writes a message to its transcript when it takes it, not when
    it arrives: a busy Claude Code holds a queued one for as long as it is
    working. Until then this is the only record that it was sent at all,
    and the page shows it from here -- on any device, across reloads --
    until the transcript has it."""
    try:
        SAID_LOG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if SAID_LOG.exists() and SAID_LOG.stat().st_size > (8 << 20):
            SAID_LOG.replace(SAID_LOG.with_suffix(".jsonl.old"))
        fd = os.open(SAID_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(json.dumps({"t": time.time(), "name": name, "text": text,
                                 "images": [Path(p).name for p in paths]}) + "\n")
    except OSError:
        pass


def _line_time(fh, pos):
    """The timestamp of the first whole line at or after byte pos, or None."""
    import datetime as _dt
    fh.seek(pos)
    if pos:
        fh.readline()                         # the line pos landed inside
    for _ in range(50):                       # a few lines carry no stamp
        line = fh.readline()
        if not line:
            return None
        m = _re.search(rb'"timestamp"\s*:\s*"([^"]+)"', line[:400])
        if m:
            try:
                return _dt.datetime.fromisoformat(
                    m.group(1).decode().replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
    return None


def _offset_at(fh, size, t):
    """A byte offset at or before the first line stamped t or later, by
    bisection; 0 for a file that starts after t. Lines are in time order."""
    lo, hi = 0, size
    while hi - lo > (1 << 20):                # to within a megabyte; then read
        mid = (lo + hi) // 2
        mt = _line_time(fh, mid)
        if mt is None or mt >= t:
            hi = mid
        else:
            lo = mid
    return lo


def user_turns(path, since):
    """The messages a person sent that a conversation recorded at or after
    `since`, oldest first -- the conversation, not the one file.

    codex forks a thread into a new rollout (a side chat, a turn retried
    after a safety check), and a message is recorded in whichever thread was
    in front when it arrived. Asked of the newest file alone, three messages
    answered in a /btw side chat and a "go" taken by an earlier fork were all
    reported as never received."""
    if _is_grok(path):
        return _grok_turns(path, since)[-200:]
    if _is_gemini(path):
        return _gemini_turns(path, since)[-200:]
    if _is_opencode(path):
        return opencode_turns(path.name, since)[-200:]
    if _is_pi(path):
        return _pi_turns(path, since)[-200:]
    out = []
    for f in codex_threads(path, since):
        out += _user_turns_one(f, since)
    out.sort(key=lambda u: u["t"])
    return out[-200:]


def _user_turns_one(path, since):
    """[{t, text}]: the messages a person sent that a transcript recorded at
    or after `since` (epoch seconds), oldest first.

    What the web view needs to settle a queued message: recorded, or passed
    over -- a later message got in and this one never did, as when an
    approval prompt swallowed it. Text alone could not say the second, and
    kept such messages queued forever.

    Read from where `since` falls, found by bisecting the file -- a
    transcript is written in time order. A fixed tail of 8 MB was read
    before: alpha's rollout is 868 MB, a message sent five hours earlier sat
    8.5 MB from the end, and it showed "queued" for good though codex had
    recorded it at once."""
    import datetime as _dt
    out = []
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            start = _offset_at(fh, size, since - 60)
            fh.seek(start)
            lines = fh.read().decode("utf-8", "replace").splitlines()
        if start:
            lines = lines[1:]                 # the half line at the seam
    except OSError:
        return out
    claude = CLAUDE_PROJECTS in path.parents
    for line in lines:
        o = _jobj(line)
        if not isinstance(o, dict):
            continue
        ts = o.get("timestamp")
        if not isinstance(ts, str):
            continue
        try:
            t = _dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if t < since:
            continue
        text = None
        if claude:
            q = _queued(o)
            if q and q[0] == "user":
                text = q[1]
            elif o.get("type") == "user" and not o.get("isMeta"):
                c = (o.get("message") or {}).get("content")
                if isinstance(c, str):
                    text = c
                elif isinstance(c, list) and not any(
                        isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
                    text = " ".join(b.get("text") or "" for b in c if isinstance(b, dict))
            if text:
                text = strip_injected(text) or text     # the paste wrapper, gone
        else:
            pl = o.get("payload") or {}
            if o.get("type") == "response_item" and pl.get("type") == "message" \
               and pl.get("role") == "user":
                text = _text_of(pl.get("content"))
                if text.lstrip().startswith("<"):
                    text = None               # environment, not a person
        if text:
            # All of it, up to the longest message the box sends and room
            # for the paths of its pictures: a sent message is settled by
            # comparing the whole of each. Cut at 4000 characters, a prompt
            # of ten thousand was never found in what the agent recorded --
            # it had arrived, and the page said "not received, send it
            # again".
            out.append({"t": t, "text": text[:SAY_MAX + TURN_ROOM]})
    return out[-200:]


def said_recent(name):
    """This session's messages from the page, newest last, recent ones only."""
    out, cut = [], time.time() - SAID_SHOWN_S
    try:
        with SAID_LOG.open() as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("name") == name and r.get("t", 0) >= cut:
                    out.append(r)
    except OSError:
        pass
    return out[-50:]


def send_enter(name):
    if is_dtach(name):
        _dtach_push_path(dtach_sock(name), "")
        return
    tmux("send-keys", "-t", f"{name}:", "Enter")

def clear_composer(name):
    """Ctrl-U: take back a line that was typed but never went anywhere.

    Text left in a composer is indistinguishable from something the user
    typed, and one of roost's own sentences was found sitting in a prompt
    hours after it was written, waiting for a person to notice it. Roost
    should leave no trace of a message it could not deliver."""
    if is_dtach(name):
        _dtach_push_path(dtach_sock(name), "\x15", newline=False)
        return
    tmux("send-keys", "-t", f"{name}:", "C-u")


def dismiss_rc_dialog(name, tries=8):
    """Clear the modal that /rc leaves on screen.

    /rc answers with a Remote Control panel ("Continue" / "Enter to select")
    that blocks the session until someone presses Enter — until then it accepts
    nothing from the web and looks dead, while the dashboard still shows green
    because the bridge is up. Two sessions were wedged this way, so the button
    that restores remote control was itself taking sessions off the air.

    Not sent blind: an Enter into whatever else happened to be on screen
    could submit a half-typed message or answer a different prompt.

    The cue is the session's own record, not the screen. Claude Code sets
    status to "waiting" the moment the modal goes up and back to "idle" the
    moment it is dismissed -- measured at 0.10s and 0.11s either side, in
    step with the pane. That matters twice over: it is the one signal that
    survives without a terminal to read, which is what /rc needs if these
    sessions ever move off tmux; and it does not depend on matching the
    dialog's wording, which belongs to Claude Code and can change under us.

    The pane is still consulted when there is one, as a second opinion --
    "waiting" on its own can mean any prompt, and this runs right after
    typing /rc, when it should mean this one.
    """
    for _ in range(tries):
        time.sleep(1)
        if not rc_modal_up(name):
            continue
        send_enter(name)
        return True
    return False


def waiting_on_question(name):
    """True when the session is stopped on a prompt of any kind. Nothing is
    typed into such a session: an Enter would answer it, and the highlighted
    answer to a permission or trust question is usually "yes"."""
    infos = claude_infos(name, FOLDERS.get(name, Path.home()))
    return bool(infos) and infos[0].get("status") == "waiting"


def rc_modal_up(name):
    """Is the /rc panel -- and not some other prompt -- up right now?

    Only called after /rc was typed into a session that was not waiting, so
    "waiting" now is the panel's doing. Where a pane can be read, the panel's
    own words must be in its last lines as well; text elsewhere on screen
    (a file name, a command) does not count."""
    infos = claude_infos(name, FOLDERS.get(name, Path.home()))
    if not infos or infos[0].get("status") != "waiting":
        return False
    rc, txt = tmux("capture-pane", "-p", "-t", f"{name}:")
    if rc == 0 and txt.strip():
        tail = "\n".join([x for x in txt.splitlines() if x.strip()][-8:])
        return "Remote Control" in txt and "Enter to select" in tail
    return True                      # no pane: the transition decides



# --- who is reading a terminal ------------------------------------------
# A dtach session has one pty, one size, and the last client to attach sets
# it. Two pages open on the same session therefore fight over the geometry,
# and the one not holding it draws its bottom rows at the wrong height: a
# clipped composer, garbled last lines. Nothing is gained by two live
# readers, so there is one. Opening or refreshing a page claims the
# terminal; a page that held it before stands down and says so.
#
# In memory on purpose. A reader that outlives a restart is a reader nobody
# can find, and after a restart every page reconnects anyway.
TERM_READER = {}                 # session name -> the reader's id

def term_clients(sock):
    """Every attached dtach client for this socket, and never the master.

    A client has no children; the master is the one running the program.
    That is the only distinction needed here, and /proc can answer it --
    which beats matching patterns against command lines, since the cost of
    being wrong is somebody's session.
    """
    out = []
    want = str(sock).encode()
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            argv = (d / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if len(argv) > 2 and argv[0].endswith(b"dtach") and \
           argv[1] in (b"-a", b"-A") and argv[2] == want:
            pid = int(d.name)
            if not _children_of(pid):        # no children: a client, not a master
                out.append(pid)
    return out

def claim_term(name, cid):
    """Hand the terminal to one page and disconnect everyone else.

    Saying who holds it is not enough. A page loaded before this existed
    never asks, and a page whose browser is gone cannot answer -- and both
    keep a connection open, which means both keep imposing a window size on
    the one pty everyone shares. So the claim evicts: the clients go, the
    master stays, and the claiming page connects afterwards.
    """
    TERM_READER[name] = cid
    sock = Path.home() / ".dtach" / name
    if not sock.is_socket():
        return cid
    for pid in term_clients(sock):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    return cid

def dtach_cmd_path(name):
    return Path.home() / ".dtach" / (name + SUFFIX + ".cmd")

def _children_of(pid):
    """Direct children of a pid, from /proc. No ps, no shell, no pattern."""
    out = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            st = (d / "stat").read_text()
        except OSError:
            continue
        # comm can hold spaces and brackets, so the fields after it are read
        # from the last ")" rather than by splitting the whole line.
        tail = st[st.rfind(")") + 1:].split()
        if len(tail) > 1 and tail[1] == str(pid):
            out.append(int(d.name))
    return out

def dtach_tree(sock):
    """The dtach master holding `sock`, and everything it is running.

    Killing the master alone is not enough: dtach's child is its own session
    leader, so it survives the master's death with a deleted pty -- alive,
    unreachable, and still holding whatever locks it held. A codex orphaned
    that way refuses the next resume with "this conversation is open in
    another app", which is a restart that quietly does not restart.
    """
    master = None
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            argv = (d / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        # The socket path as its own argument, next to the mode flag: an
        # exact match on this session, not a pattern over a command line.
        #
        # Any of -n, -A or -a, because what makes a master is running the
        # program, not which flag started it. attach.sh creates them with -n
        # today, but a tab that opened a session back when it used -A is a
        # master too -- and matching only -n meant that session's program
        # never got the clean SIGTERM a restart owes it.
        if len(argv) > 2 and argv[0].endswith(b"dtach") and \
           argv[1] in (b"-n", b"-A", b"-a") and argv[2] == str(sock).encode() \
           and _children_of(int(d.name)):
            master = int(d.name)
            break
    if master is None:
        return [], []
    kids, seen = [], set()
    queue = [master]
    while queue:
        pid = queue.pop()
        for c in _children_of(pid):
            if c not in seen:
                seen.add(c)
                kids.append(c)
                queue.append(c)
    return [master], kids

def start_terminal(term):
    """Start any dtach session from its own .cmd, by terminal name.

    One definition per session, whether it runs codex or claude: the same
    file the browser terminal attaches to. Starting it here rather than by
    opening a terminal means a stopped session can be brought back from the
    card without a browser tab."""
    d = Path.home() / ".dtach"
    sock, cmdf = d / term, d / (term + ".cmd")
    try:
        cmd = cmdf.read_text().strip()
    except OSError:
        return False
    if sock.exists() and not sock.is_socket():
        return False
    if sock.is_socket():
        return True                      # already up; attaching is the browser's job
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("CLAUDE") and k not in ("TMUX", "TMUX_PANE")}
    subprocess.run(["dtach", "-n", str(sock), "-r", "winch", "bash", "-lc", cmd],
                   capture_output=True, text=True, timeout=20, env=env)
    return True

def claude_dtach_cmd(name, launch=None):
    """A Claude card's dtach definition: what every migrated card has."""
    import shlex
    return "export ROOST_NAME=%s%s; cd %s && %s" % (
        name, SUFFIX, shlex.quote(str(FOLDERS[name])), launch or LAUNCH)


def ensure_claude_dtach(name):
    """Give a Claude card a dtach definition of its own, if it has none.

    A card without one -- added from the picker, or one whose file held the
    tmux viewer line ensure_claude_term writes -- was started in a fresh
    tmux session, so tmux came back for it long after every other card had
    left it: and with it tmux's mouse mode, which takes a drag in the
    terminal as tmux's own selection, so nothing could be copied."""
    if not _session_cmd(name):
        write_private(dtach_cmd_path(name), claude_dtach_cmd(name))


def start_dtach(name, cmd=None):
    """Bring up a dtach-supervised Claude session from its own .cmd, or from
    cmd for this one start."""
    sock = dtach_sock(name)
    try:
        cmd = cmd or dtach_cmd_path(name).read_text().strip()
    except OSError:
        return False
    if sock.exists() and not sock.is_socket():
        return False
    # A session started from inside another Claude session inherits markers
    # -- CLAUDE_CODE_CHILD_SESSION and friends -- and Claude Code then treats
    # the new one as a child: it writes no transcript and no session record,
    # so it has no history tab and the dashboard cannot see its status. It
    # says so on screen and is easy to miss. The server's own environment is
    # clean today; this makes it not matter whose it is.
    # TMUX too: the server runs inside a tmux pane, and a child that sees
    # TMUX records itself as living in that pane. The record is what the
    # dashboard reads, so a dtach session was claiming to be in the
    # dashboard's own window.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("CLAUDE") and k not in ("TMUX", "TMUX_PANE")}
    subprocess.run(["dtach", "-n", str(sock), "-r", "winch",
                    "bash", "-lc", cmd],
                   capture_output=True, text=True, timeout=20, env=env)
    return True

def _session_cmd(name):
    """This session's own dtach definition exists -- as opposed to the
    attach-to-tmux terminal that ensure_claude_term writes under the same
    name, which starts a tmux client and never a claude."""
    txt = _read_small(dtach_cmd_path(name))
    return bool(txt.strip()) and "tmux new-session" not in txt


def press(name):
    """The one button action: revive whatever layer is down."""
    st = state_of(name)
    if st == "claude" and waiting_on_question(name):
        return "it is waiting on a question — answer it in the terminal"
    path = FOLDERS[name]
    if st == "dead":
        if not path.exists():
            # Fresh machine: clone inside the pane (non-blocking, progress
            # visible in the button snippet), then launch claude in it.
            url = CLONE_URLS.get(name) or (CLONE_BASE and f"{CLONE_BASE}/{name}.git")
            if not url:
                return f"{path} missing and no clone_base configured"
            # Clone into the entry's own parent, so a nested checkout lands
            # beside its siblings rather than at the top of src_dir.
            parent = path.parent
            parent.mkdir(parents=True, exist_ok=True)
            tmux("new-session", "-d", "-s", name, "-c", str(parent))
            time.sleep(0.3)
            import shlex
            type_into(name, "git clone -- %s %s && cd %s && (%s)"
                      % (shlex.quote(url), shlex.quote(name),
                         shlex.quote(name), LAUNCH))
            return f"cloning {name}, then launching Claude Code"
        ensure_claude_dtach(name)
        start_dtach(name)
        return "dtach session started, Claude Code launched"
    if st == "shell":
        # A dtach session whose claude has exited: restart it from its own
        # definition. Typing the launch line into the socket instead was how
        # three sessions ended up running inside a leftover terminal
        # attachment rather than in a session of their own.
        if _session_cmd(name) and not is_dtach(name):
            start_dtach(name)
            return "dtach session started, Claude Code launched"
        type_into(name, LAUNCH)
        return "Claude Code launched"
    snap = pane_hash(name)
    # Canonical remote-control name: repo name + machine postfix ("roost2" on
    # a machine with suffix "2", bare "roost" on machines with no display_suffix configured).
    type_into(name, f"/rc {name}{SUFFIX}")
    PRESSED[name] = {"t": time.time(), "hash": snap}
    dismissed = dismiss_rc_dialog(name)
    return f"/rc {name}{SUFFIX} sent" + ("" if dismissed else " (no dialog seen)")


def stop_dtach(sock):
    """Take a dtach session down: the program first, while it still has a
    terminal to be told on, then the master, then any leftover -- the order
    restart uses, for the same reason (a program whose master dies first
    survives orphaned, holding its conversation open). SIGTERM is how both
    agents are asked to go: they save and exit. Nothing is typed into the
    session, so a question on screen cannot be answered by stopping it."""
    master, kids = dtach_tree(sock)
    for pid in reversed(kids):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    for _ in range(30):
        if not any(Path("/proc/%d" % p).exists() for p in kids):
            break
        time.sleep(0.1)
    for pid in master:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    time.sleep(0.5)
    master2, kids2 = dtach_tree(sock)
    for pid in kids2 + master2:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        if sock.exists():
            sock.unlink()
    except OSError:
        pass
    return not dtach_tree(sock)[0]


def stop_session(name):
    """(ok, message). A card's Stop: the session goes down, its definition
    stays, and Start brings it back on the same conversation."""
    if name.startswith("term:"):
        t = name[len("term:"):]
        if not t or not all(c.isalnum() or c in "-_" for c in t):
            return False, "bad name"
        sock = Path.home() / ".dtach" / t
        if not sock.exists() and not dtach_tree(sock)[0]:
            return True, "not running"
        return (True, "stopped") if stop_dtach(sock) else (False, "could not stop it")
    if name not in FOLDERS:
        return False, "unknown session"
    if is_dtach(name):
        return (True, "stopped") if stop_dtach(dtach_sock(name)) else (False, "could not stop it")
    if state_of(name) == "dead":
        return True, "not running"
    tmux("kill-session", "-t", "=" + name)
    return True, "stopped"


ENDED_DIR = Path.home() / ".roost" / "ended"


def _ended_keep(src, stem, stamp):
    if src.exists():
        os.replace(src, ENDED_DIR / ("%s.%s" % (stem, stamp)))


def end_session(name):
    """(ok, message). A card's End: the session stops and its card leaves
    the dashboard. Nothing is deleted -- its definition is moved to
    ~/.roost/ended, its conversation stays where the agent wrote it -- so
    an End by mistake costs a copy back, not the work."""
    ok, msg = stop_session(name)
    if not ok:
        return False, msg
    try:
        ENDED_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        return False, "cannot keep its definition"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with _CFG_LOCK:
        cfg = json.loads(CONFIG.read_text())
        if name.startswith("term:"):
            t = name[len("term:"):]
            cmdf = Path.home() / ".dtach" / (t + ".cmd")
            if not cmdf.exists():
                return False, "unknown session"
            _ended_keep(cmdf, t + ".cmd", stamp)
        else:
            keep, gone = [], []
            for e in cfg.get("folders") or []:
                n = e["name"] if isinstance(e, dict) else Path(str(e).strip("/")).name
                (gone if n == name else keep).append(e)
            if not gone:
                return False, "unknown session"
            write_private(ENDED_DIR / ("%s.json.%s" % (name, stamp)), json.dumps(gone[0]) + "\n")
            cfg["folders"] = keep
            dp = dtach_cmd_path(name)
            _ended_keep(dp, dp.name, stamp)
        cfg["card_order"] = [n for n in cfg.get("card_order") or [] if n != name]
        cfg["favorites"] = [n for n in cfg.get("favorites") or [] if n != name]
        write_private(CONFIG, json.dumps(cfg, indent=2) + "\n")
        FOLDERS.clear()
        FOLDERS.update(_folders(cfg["folders"]))
    return True, "ended; its definition is kept in ~/.roost/ended"


def _renamed_state(old, new):
    """What roost keeps under a session's page name, moved to its new one:
    the terminal's saved output, forwards held for or from it, a draft
    waiting in its message box. Best effort -- none of it is the session."""
    with _REPLAY_LOCK:
        if old in _REPLAY:
            _REPLAY[new] = _REPLAY.pop(old)
    try:
        src = REPLAY_DIR / (old + ".bin")
        if src.exists():
            os.replace(src, REPLAY_DIR / (new + ".bin"))
    except OSError:
        pass
    for d in (SCREEN_SAYS, TERM_READER, PRESSED):
        d.pop(old, None)
    sw = lambda x: new if x == old else x
    with _SLOTS_LOCK:
        d = _slots_read()
        for x in d["slots"]:
            x["from"], x["to"] = sw(x["from"]), sw(x["to"])
        for x in d.get("defs") or []:
            if isinstance(x, dict):
                x["owner"], x["to"] = sw(x.get("owner")), sw(x.get("to"))
        d["auto"] = {">".join(sw(p) for p in k.split(">")): v for k, v in d["auto"].items()}
        if isinstance(d.get("reply"), dict):
            d["reply"] = {sw(k): (dict(v, to=sw(v.get("to"))) if isinstance(v, dict) else sw(v))
                          for k, v in d["reply"].items()}
        if SLOTS_FILE.exists():
            _slots_write(d)
    with _DRAFTS_LOCK:
        dr = _drafts_read()
        if old in dr:
            dr[new] = dr.pop(old)
            _drafts_write(dr)


def rename_session(name, to, dry=False):
    """(new card name, error). A card under another name: the same folder,
    the same conversation, the same place on the dashboard. With dry, only
    whether the name could be taken, running or not -- asked before a
    session is stopped for it, so a name that cannot be used stops nothing.

    A fork is named by rule -- a Claude Code session beside the codex one
    called zeta-cx came out as zeta-cxcc -- and the rule cannot know what the
    name should have been. Only a stopped session: a running one was started
    under its old name, which is in its environment and on its socket, and
    renaming around it would leave a card that is half one thing. Start
    brings it back, under the new name, on the conversation it had."""
    to = (to or "").strip()
    if not to or len(to) > 40 or not all(c.isalnum() or c in "-_" for c in to):
        return "", "a name may hold letters, digits, - and _ only"
    term = name.startswith("term:")
    old = name[len("term:"):] if term else name
    home = Path.home() / ".dtach"
    if term:
        if not old or not all(c.isalnum() or c in "-_" for c in old) \
           or not (home / (old + ".cmd")).exists():
            return "", "unknown session"
        oldcmd, newcmd, oldpage, newpage = home / (old + ".cmd"), home / (to + ".cmd"), old, to
        up = (home / old).exists() or bool(dtach_tree(home / old)[0])
    else:
        if name not in FOLDERS:
            return "", "unknown session"
        oldcmd, newcmd, oldpage, newpage = dtach_cmd_path(old), dtach_cmd_path(to), old + SUFFIX, to + SUFFIX
        up = bool(is_dtach(old)) or state_of(old) != "dead"
    if to == old:
        return "", "that is its name already"
    bare = {n[len("term:"):] if n.startswith("term:") else n for n in card_names()}
    if to in bare or any((home / (x + ".cmd")).exists() for x in {to, newpage}):
        return "", "there is already a card called %s" % to
    new_key = ("term:" + to) if term else to
    if dry:
        return new_key, ""
    if up:
        return "", ("@%s is running: stop it first, then rename -- start brings "
                    "it back on the same conversation" % oldpage)
    with _CFG_LOCK:
        cfg = json.loads(CONFIG.read_text())
        if not term:
            folders = cfg.get("folders") or []
            for i, e in enumerate(folders):
                rel = (e["path"] if isinstance(e, dict) else str(e)).strip("/")
                if (e["name"] if isinstance(e, dict) else Path(rel).name) == old:
                    folders[i] = rel if Path(rel).name == to else {"path": rel, "name": to}
            cfg["folders"] = folders
        for k in ("card_order", "favorites"):
            if cfg.get(k):
                cfg[k] = [new_key if n == name else n for n in cfg[k]]
        # The definition under the new name first, with the name it exports
        # changed: that name is what ties the session's events to its card.
        try:
            if oldcmd.exists():
                txt = _re.sub(r"(ROOST_NAME=)%s(?![A-Za-z0-9_-])" % _re.escape(oldpage),
                              lambda m: m.group(1) + newpage, oldcmd.read_text())
                write_private(newcmd, txt)
                oldcmd.unlink()
        except OSError:
            return "", "could not move its definition"
        write_private(CONFIG, json.dumps(cfg, indent=2) + "\n")
        FOLDERS.clear()
        FOLDERS.update(_folders(cfg.get("folders") or []))
    _renamed_state(oldpage, newpage)
    return new_key, ""


# ---------------------------------------------------------------- harnesses
# The agent programs roost drives (docs/harnesses.md). What a message has to
# know of each -- the program, what its process is called -- is ccmsg's
# table; this is what the dashboard adds: the name a person reads, the
# letters a fork of that kind is named with, how much of roost works for it
# yet, and a word on cost where there is one to give.
#
# level 1: a card, start and stop, the terminal tab, messages from the page.
# Its conversation in the web view and what it is doing are levels 2 and 3,
# and until a harness has them they are shown as not there, not guessed at:
# a Grok card in a folder that also has a codex session must not show the
# codex session's conversation, or its state, as its own.
HARNESS_INFO = {
    "claude": {"label": "Claude Code", "suffix": "cc", "level": 4, "billing": ""},
    "codex": {"label": "codex", "suffix": "cx", "level": 4, "billing": ""},
    "grok": {"label": "Grok Build", "suffix": "gk", "level": 3,
             "billing": "Signs in with a Grok subscription. Claude models under it need an Anthropic API key, "
                        "paid per token: a Claude subscription covers Anthropic's own programs only."},
    "gemini": {"label": "Gemini CLI", "suffix": "gm", "level": 2,
               "billing": "Signs in with a Google account, or uses GEMINI_API_KEY where one is set: that is per token."},
    "pi": {"label": "Pi", "suffix": "pi", "level": 3,
           "billing": "Uses whatever it is set up with: an API key it finds in the environment (per token), or its /login "
                      "to a ChatGPT, Grok or Copilot subscription. Claude models under it are per token."},
    "copilot": {"label": "Copilot CLI", "suffix": "cp", "level": 1,
                "billing": "Signs in with a GitHub account that has Copilot (/login) and draws on that plan's requests."},
    "opencode": {"label": "OpenCode", "suffix": "oc", "level": 3,
                 "billing": "Uses whatever it is set up with: an API key it finds in the environment (per token), or a "
                            "provider signed in to with `opencode auth login`. Claude models under it are per token."},
    "opencode2": {"label": "OpenCode 2", "suffix": "o2", "level": 1,
                  "billing": "OpenCode's second line, installed beside the first. Uses whatever it is set up with, as OpenCode does."},
}
HARNESS_ALWAYS = ("claude", "codex")         # the two roost was written for: on, and not switched off
_HARNESS_HAVE = {}                           # name -> (when asked, is its program installed)


def harnesses_on():
    """The harnesses switched on, in the table's order: the two there always
    were, and whatever config.json's "harnesses" names besides."""
    try:
        extra = json.loads(CONFIG.read_text()).get("harnesses") or []
    except (OSError, ValueError, AttributeError):
        extra = []
    extra = {x for x in extra if isinstance(x, str)}
    return [h for h in HARNESS_INFO if h in HARNESS_ALWAYS or h in extra]


def harness_installed(name):
    """Is its program there, for a login shell -- the one a session is started
    in. Asked at most once a minute."""
    hit = _HARNESS_HAVE.get(name)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    prog = (ccmsg.HARNESSES.get(name) or {}).get("program", "")
    have = False
    if prog:
        try:
            have = subprocess.run(["bash", "-lc", "command -v " + prog], capture_output=True, text=True, timeout=20,
                                  stdin=subprocess.DEVNULL, env=_AGENT_ENV()).returncode == 0
        except (OSError, subprocess.SubprocessError):
            have = False
    _HARNESS_HAVE[name] = (time.time(), have)
    return have


def harness_variants():
    """The variants the config defines (docs/harnesses.md, rules 7 and 8): a
    name for a harness started with options of its own -- codex --oss -- each
    {name, harness, args, label}. Only what is well formed, of a harness
    that is on, and not Claude Code's: a Claude card is not a definition
    that starts a program, and has no place yet to put options.

    The options are the config's owner's words and go into a session's
    definition as written; a page can pick a variant by its name and
    nothing more."""
    try:
        extra = json.loads(CONFIG.read_text()).get("harnesses") or []
    except (OSError, ValueError, AttributeError):
        return []
    on, out, seen = harnesses_on(), [], set(HARNESS_INFO)
    for v in extra:
        if not isinstance(v, dict):
            continue
        name, h, args = v.get("name"), v.get("harness"), v.get("args")
        if not (isinstance(name, str) and _re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", name)) or name in seen:
            continue
        if h not in on or h == "claude" or not isinstance(args, str) or not args.strip():
            continue
        if any(ord(c) < 32 or ord(c) == 127 for c in args) or len(args) > 300:
            continue
        seen.add(name)
        label = v.get("label")
        out.append({"name": name, "harness": h, "args": args.strip(),
                    "label": label[:40] if isinstance(label, str) and label.strip() else "%s %s" % (HARNESS_INFO[h]["label"], args.strip())})
    return out


def harness_of_agent(agent):
    """(harness, options) for what a page asked to start -- a harness that
    is on, or a variant by its name -- or ("", "")."""
    if agent in harnesses_on():
        return agent, ""
    for v in harness_variants():
        if v["name"] == agent:
            return v["harness"], v["args"]
    return "", ""


def harness_ok(agent):
    """May a new session be made for it: it is a harness that is switched
    on, or a variant of one."""
    return bool(harness_of_agent(agent)[0])


def harness_label(cmd):
    """What a terminal card's definition is called: its variant's label
    where its options are a variant's, else its harness's."""
    h = ccmsg.harness_of_cmd(cmd) or "codex"
    prog = (ccmsg.HARNESSES.get(h) or {}).get("program", h)
    for v in harness_variants():
        if v["harness"] == h and _re.search(r"(^|&&|;|\|\|)\s*%s\s+%s\s*$" % (_re.escape(prog), _re.escape(v["args"])), cmd.strip()):
            return v["label"]
    return (HARNESS_INFO.get(h) or {}).get("label", h)


def harness_list():
    on = harnesses_on()
    out = [dict(HARNESS_INFO[h], name=h, on=h in on, fixed=h in HARNESS_ALWAYS, installed=harness_installed(h),
                beta=h not in HARNESS_ALWAYS)
           for h in HARNESS_INFO]
    # A variant is on by being in the config, and is taken out there.
    for v in harness_variants():
        out.append(dict(HARNESS_INFO[v["harness"]], name=v["name"], label=v["label"], on=True, fixed=True,
                        installed=harness_installed(v["harness"]), variant_of=v["harness"], args=v["args"], billing="",
                        beta=v["harness"] not in HARNESS_ALWAYS))
    return out


def harness_set(name, on):
    """Switch one on or off for new sessions. (ok, message). A session there
    already is keeps working either way: this is only what is offered."""
    if name not in HARNESS_INFO:
        return False, "no such harness"
    if name in HARNESS_ALWAYS:
        return False, "%s is always on" % HARNESS_INFO[name]["label"]
    with _CFG_LOCK:
        try:
            cfg = json.loads(CONFIG.read_text())
        except (OSError, ValueError):
            return False, "could not read the config"
        # The variants defined there stay: only this name comes or goes.
        cur = [x for x in (cfg.get("harnesses") or []) if x != name]
        if on:
            cur.append(name)
        cfg["harnesses"] = cur
        write_private(CONFIG, json.dumps(cfg, indent=2) + "\n")
    return True, "on" if on else "off"


_FORKING, _FORK_LOCK = set(), _thr.Lock()        # cards a fork is being made of, right now


def fork_session(name, agent):
    """(new card name, error). Another session in the same folder as this
    one, beside it on its row: a Claude Code fork of beta is betacc (shown
    as betacc2), a codex fork betacx, numbered on if those are taken."""
    if not harness_ok(agent):
        return "", "unknown agent"
    if name.startswith("term:"):
        base = name[len("term:"):]
        try:
            d = _codex_cwd((Path.home() / ".dtach" / (base + ".cmd")).read_text())
        except OSError:
            d = ""
    elif name in FOLDERS:
        base, d = name, os.path.realpath(str(FOLDERS[name]))
    else:
        return "", "unknown session"
    if not d:
        return "", "cannot tell which folder it works in"
    bare = {n[len("term:"):] if n.startswith("term:") else n for n in card_names()}
    # A fork of a fork is named after the original, not betacccc.
    m = _re.fullmatch(r"(.+?)(%s)\d*" % "|".join(h["suffix"] for h in HARNESS_INFO.values()), base)
    if m and m.group(1) in bare:
        base = m.group(1)
    stem = base + HARNESS_INFO[harness_of_agent(agent)[0]]["suffix"]      # a variant takes its harness's letters
    cand, i = stem, 2
    while cand in bare or (Path.home() / ".dtach" / (cand + ".cmd")).exists() \
            or dtach_cmd_path(cand).exists():
        cand, i = stem + str(i), i + 1
    return add_session(d, cand, agent)


def restart(name):
    """Exit the session's claude and bring it back on the same conversation.

    Resumes by sessionId rather than --continue: the remote-control bridge
    follows the conversation, so a pinned claude.ai link keeps working. This is
    what makes the button safe to use after a `claude update` — the binary is
    replaced on disk but a running session keeps the old code until it restarts.
    """
    path = FOLDERS[name]
    infos = claude_infos(name, path)
    sid = infos[0].get("sessionId", "") if infos else ""
    if infos and infos[0].get("status") == "waiting":
        return "it is waiting on a question — answer it in the terminal"

    if is_dtach(name):
        # The session is the dtach socket: /exit ends claude, the wrapper
        # ends with it, and the definition starts it again. There is no
        # shell to type a resume line into.
        if state_of(name) == "claude":
            type_into(name, "/exit")
            for _ in range(30):
                time.sleep(1)
                if not is_dtach(name) or state_of(name) != "claude":
                    break
            else:
                return "still running — could not stop it"
        if is_dtach(name):
            return "Claude Code exited but its session is still up — use Start"
        start_dtach(name)
        return "restarted from its definition"

    # Still under tmux: it comes back under dtach, as every other card is,
    # on the same conversation by id -- --continue would take whichever
    # conversation in the folder is newest, and another may be running there.
    if state_of(name) == "claude":
        type_into(name, "/exit")           # not C-c: that only clears the input
        for _ in range(30):                # until claude is gone from the pane
            time.sleep(1)
            _, cmd = tmux("display-message", "-p", "-t", f"{name}:",
                          "#{pane_current_command}")
            if cmd not in CLAUDE_CMDS:
                break
        else:
            return "still running — could not stop it"
    for s in (name, name + "-web"):        # the session and its viewer
        tmux("kill-session", "-t", "=" + s)
    write_private(dtach_cmd_path(name), claude_dtach_cmd(name))
    if sid:
        start_dtach(name, claude_dtach_cmd(name, f"claude --resume {sid} {AUTOCOMPACT}"))
        return f"moved to dtach, on {sid[:8]} (link preserved)"
    start_dtach(name)
    return "moved to dtach (no prior conversation to resume)"


_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv",
              ".mypy_cache", ".pytest_cache", "target", "dist", "build",
              ".next", ".cache", "vendor"}


def _is_repo(d):
    try:
        return (d / ".git").exists()
    except OSError:
        return False


def repo_tree(limit=400, depth=5, budget=8000):
    """Every repository under src_dir, and the folders that lead to one.

    Depth-limited, pruned and capped: src_dir is somebody's whole working
    life and this runs while a picker is opening. A checkout inside a
    checkout is found -- that is how a workspace holding several repos looks
    -- but a repository's own .git is never walked.

    Folders with no repository beneath them are left out: every branch here
    leads somewhere, which is what makes the tree worth scrolling."""
    root = SRC.resolve()
    have = {str(x) for x in FOLDERS.values()}
    found, stack, seen, cut = [], [(root, 0)], 0, False
    while stack:
        d, lvl = stack.pop()
        try:
            kids = sorted(d.iterdir(), key=lambda x: x.name.lower())
        except OSError:
            continue
        for x in kids:
            seen += 1
            if seen > budget or len(found) >= limit:
                cut = True
                break
            if x.name.startswith(".") or not x.is_dir():
                continue
            if _is_repo(x):
                found.append(x)
            if lvl + 1 < depth and x.name not in _SKIP_DIRS:
                stack.append((x, lvl + 1))
        if cut:
            break

    # Fold the paths into a tree. A node exists because a repository is at it
    # or under it, so "children" is never a dead end.
    nodes = {}

    def node(path):
        key = str(path)
        if key not in nodes:
            nodes[key] = {"name": path.name, "path": key, "repo": False,
                          "added": key in have, "kids": []}
            if path != root:
                node(path.parent)["kids"].append(nodes[key])
        return nodes[key]

    node(root)
    nodes[str(root)]["name"] = root.name
    for r in sorted(found, key=lambda x: str(x).lower()):
        node(r)["repo"] = True
        gh = _origin_of(r)
        if gh:
            node(r)["gh"] = gh

    def tidy(n):
        n["kids"].sort(key=lambda k: (not k["repo"], k["name"].lower()))
        for k in n["kids"]:
            tidy(k)
        return n

    return {"root": str(root), "nodes": tidy(nodes[str(root)])["kids"],
            "repos": len(found), "cut": cut}


def _origin_of(d):
    """owner/name of a checkout's GitHub origin, lower-cased, or "".

    Read from .git/config as text rather than asked of git: this runs for
    every repository in the tree while the picker opens, and reading a file
    executes nothing a repository could have configured. It is how the
    picker knows a GitHub repository is already on disk, under whatever
    folder name it was cloned to."""
    try:
        txt = (d / ".git" / "config").read_text(errors="replace")[:65536]
    except OSError:
        return ""
    m = _re.search(r'\[remote "origin"\][^\[]*?^\s*url\s*=\s*(\S+)', txt, _re.M)
    if not m:
        return ""
    m = _re.search(r"github\.com[:/]+([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/*$",
                   m.group(1))
    return ("%s/%s" % m.groups()).lower() if m else ""


# GitHub repositories the picker offers to clone: config.json's
# repo_sources, each {"org": "<org>"} or {"user": "<login>"}. Listed through
# gh, which is already how git authenticates to GitHub here, so roost holds
# no token of its own. Cached: a listing is several paged API calls, and the
# picker opens far more often than repositories are made.
REPO_SOURCES = [s for s in (CFG.get("repo_sources") or []) if isinstance(s, dict)]
REMOTE_TTL_S = 600
_REMOTE = {"t": 0.0, "repos": None, "err": ""}
_REMOTE_LOCK = _thr.Lock()


def _gh_lines(path, timeout=45):
    """One JSON object per repository at an API path, or raise RuntimeError."""
    jq = (".[] | {full: .full_name, vis: .visibility, desc: (.description // \"\"),"
          " pushed: (.pushed_at // \"\"), archived: .archived} | @json")
    try:
        p = subprocess.run(["gh", "api", "--paginate", path, "--jq", jq],
                           cwd=str(Path.home()), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise RuntimeError("gh is not installed")
    except subprocess.TimeoutExpired:
        raise RuntimeError("gh took too long")
    if p.returncode != 0:
        why = (p.stderr.strip().splitlines() or ["gh failed"])[-1]
        raise RuntimeError(why[:200])
    out = []
    for line in p.stdout.splitlines():
        r = _jobj(line)
        if isinstance(r, dict):
            out.append(r)
    return out


_OWNER_RE = r"[A-Za-z0-9][A-Za-z0-9-]{0,38}"
_FULL_RE = r"(%s)/([A-Za-z0-9._-]{1,100})" % _OWNER_RE


def remote_repos(fresh=False):
    """{"repos": [...], "err": "", "sources": [...]}: every repository the
    configured sources hold, newest push first within each source.

    A user's own private repositories are only listed by user/repos (the
    authenticated view); users/<login>/repos shows anyone's public ones. Both
    are asked for and merged, so a source naming someone else still lists
    what can be seen of theirs."""
    names = [s.get("org") or s.get("user") or "" for s in REPO_SOURCES]
    with _REMOTE_LOCK:
        if not fresh and _REMOTE["repos"] is not None \
                and time.time() - _REMOTE["t"] < REMOTE_TTL_S:
            return {"repos": _REMOTE["repos"], "err": _REMOTE["err"], "sources": names}
        repos, errs, seen = [], [], set()
        for s in REPO_SOURCES:
            org, user = s.get("org"), s.get("user")
            who = org or user
            if not isinstance(who, str) or not _re.fullmatch(_OWNER_RE, who):
                errs.append("repo_sources: %r is not a GitHub name" % (who,))
                continue
            paths = (["orgs/%s/repos?per_page=100" % who] if org else
                     ["user/repos?affiliation=owner&per_page=100",
                      "users/%s/repos?type=owner&per_page=100" % who])
            got = []
            for path in paths:
                try:
                    got += _gh_lines(path)
                except RuntimeError as e:
                    errs.append("%s: %s" % (who, e))
            mine = []
            for r in got:
                full = r.get("full") if isinstance(r.get("full"), str) else ""
                m = _re.fullmatch(_FULL_RE, full)
                if not m or m.group(1).lower() != who.lower() or full.lower() in seen:
                    continue
                seen.add(full.lower())
                mine.append({"full": full, "name": m.group(2),
                             "public": r.get("vis") == "public",
                             "desc": str(r.get("desc") or "")[:200],
                             "pushed": str(r.get("pushed") or ""),
                             "archived": bool(r.get("archived"))})
            mine.sort(key=lambda r: r["pushed"], reverse=True)
            repos += mine
        _REMOTE.update(t=time.time(), repos=repos, err="; ".join(errs))
        return {"repos": repos, "err": _REMOTE["err"], "sources": names}


def clone_repo(full, name, agent):
    """Clone a listed GitHub repository into src_dir. Returns (path, error).

    Only a repository the configured sources list may be cloned -- the
    request names one, it does not supply a URL -- and every check
    add_session would make on the card is made first, so a refused card
    never leaves a clone behind. A fresh clone carries no configuration of
    the repository's own (hooks are never fetched), so git runs here with
    the person's own settings, which is where its GitHub credentials are."""
    by = {r["full"].lower(): r for r in (remote_repos()["repos"] or [])}
    r = by.get((full or "").lower())
    if not r:
        return "", "%s is not among the configured repositories" % full
    name = (name or r["name"].replace(".", "-")).strip()
    if not name or not all(c.isalnum() or c in "-_" for c in name):
        return "", "a name may hold letters, digits, - and _ only"
    if name in card_names():
        return "", "there is already a card called %s" % name
    if (Path.home() / ".dtach" / (name + ".cmd")).exists():
        return "", "there is already a terminal called %s" % name
    if not harness_ok(agent):
        return "", "unknown agent"
    d = SRC / r["name"]
    if d.exists():
        return "", "%s already exists -- choose it in the tree" % d
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        p = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "clone", "-q",
                            "--", "https://github.com/%s.git" % r["full"], str(d)],
                           cwd=str(SRC), env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        return "", "the clone took over ten minutes; it may be left half-done in %s" % d
    except OSError as e:
        return "", "could not run git: %s" % e
    if p.returncode != 0:
        why = (p.stderr.strip().splitlines() or ["git clone failed"])[-1]
        return "", "clone failed: %s" % why[:200]
    return str(d), ""


# Where a new repository's CLAUDE.md comes from, when asked for one.
TEMPLATE_DIR = Path(CFG.get("claude_md_template")
                    or "~/src/claude-md-template").expanduser()


def _template_files():
    """The template's instruction files: CLAUDE.md, its CLAUDE-*.md
    companions and the Claude-*.md guides it points at. Top level and
    regular files only.

    Its .claude/settings.json is deliberately not among them: it pre-approves
    python3, git push, cp and mv, and copying it would widen what an agent
    may do unasked in every repository made this way. That is a choice for
    a person, not a side effect of a button."""
    if not TEMPLATE_DIR.is_dir():
        return []
    out = []
    for f in sorted(TEMPLATE_DIR.iterdir()):
        if (f.name == "CLAUDE.md" or f.name.startswith(("CLAUDE-", "Claude-"))) \
                and f.suffix == ".md" and f.is_file() and not f.is_symlink():
            out.append(f)
    return out


def new_repo(parent, name, agent="claude", template=True):
    """Make <parent>/<name> a fresh repository. Returns (path, error, note);
    the note says what became of the template, since a commit can fail on
    its own (no git identity) and should not do so silently.

    The parent need not be a repository -- the root itself is the usual
    one. Every check add_session would make on the card is made first, so a
    refused card never leaves a folder behind."""
    def no(why):
        return "", why, ""
    try:
        p = _xpath(parent).resolve()
    except (OSError, ValueError, RuntimeError):
        return no("not a path")
    if not p.is_dir():
        return no("no such folder")
    if not p.is_relative_to(SRC.resolve()):
        return no("outside %s" % SRC)
    name = (name or "").strip()
    if not name or not all(c.isalnum() or c in "-_" for c in name):
        return no("a name may hold letters, digits, - and _ only")
    if name in card_names():
        return no("there is already a card called %s" % name)
    if (Path.home() / ".dtach" / (name + ".cmd")).exists():
        return no("there is already a terminal called %s" % name)
    if not harness_ok(agent):
        return no("unknown agent")
    d = p / name
    if d.exists():
        return no("%s already exists" % d)
    try:
        d.mkdir()
    except OSError as e:
        return no("could not create %s: %s" % (d, e))
    pinned = []
    for kv in _GIT_PINNED + ["init.templateDir=", "commit.gpgsign=false"]:
        pinned += ["-c", kv]
    rc, _ = _run_git(["git"] + pinned + ["init", "-q"], d, 15)
    if rc != 0:
        return no("created %s but git init failed" % d)
    files = _template_files() if template else []
    note = ""
    if files:
        import shutil
        for f in files:
            shutil.copyfile(f, d / f.name)
        _, sha = _run_git(["git"] + pinned + ["rev-parse", "--short", "HEAD"],
                          TEMPLATE_DIR, 5)
        _run_git(["git"] + pinned + ["add", "--"] + [f.name for f in files], d, 15)
        rc, _ = _run_git(["git"] + pinned + ["commit", "-q", "-m",
                         "start from claude-md-template %s" % (sha or "")], d, 15)
        note = ("CLAUDE.md from the template, committed" if rc == 0 else
                "CLAUDE.md from the template, staged but not committed "
                "(is a git identity set?)")
    elif template:
        note = "no template found at %s" % TEMPLATE_DIR
    return str(d), "", note


def add_session(path, name="", agent="claude"):
    """Make a new session for a folder. Returns (card name, error).

    The two agents are kept where they already live rather than given a
    common form: a Claude Code session is an entry in config.json, pressed
    into a session the way every other card is, and a codex session is a
    definition in ~/.dtach that the terminal service starts. That is what
    each one already was before there was a button for it."""
    try:
        d = _xpath(path).resolve()
    except (OSError, ValueError, RuntimeError):
        return "", "not a path"
    if not d.is_dir():
        return "", "no such folder"
    if not d.is_relative_to(SRC.resolve()):
        return "", "outside %s" % SRC
    name = (name or d.name).strip()
    if not name or not all(c.isalnum() or c in "-_" for c in name):
        return "", "a name may hold letters, digits, - and _ only"
    if name in card_names():
        return "", "there is already a card called %s" % name
    if not harness_ok(agent):
        return "", "unknown agent"
    cmdf = Path.home() / ".dtach" / (name + ".cmd")
    # What was asked for may be a variant: its harness, and the options the
    # config gives it, passed as written.
    agent, options = harness_of_agent(agent)
    if agent != "claude":
        # Every harness but Claude Code is a terminal card: a definition
        # that starts its program in the folder.
        if cmdf.exists():
            return "", "there is already a terminal called %s" % name
        import shlex
        # Exactly what term.sh writes, so a session made here and one made
        # from a shell are the same thing afterwards.
        write_private(cmdf, "export ROOST_NAME=%s; cd %s && %s%s"
                      % (name, shlex.quote(str(d)), ccmsg.HARNESSES[agent]["program"], (" " + options) if options else ""))
        return "term:" + name, ""
    if cmdf.exists():
        return "", "there is already a terminal called %s" % name
    if dtach_cmd_path(name).exists():
        return "", "there is already a definition for %s%s" % (name, SUFFIX)
    rel = str(d.relative_to(SRC.resolve()))
    entry = rel if Path(rel).name == name else {"path": rel, "name": name}
    with _CFG_LOCK:
        cfg = json.loads(CONFIG.read_text())
        folders = cfg.get("folders") or []
        folders.append(entry)
        cfg["folders"] = folders
        write_private(CONFIG, json.dumps(cfg, indent=2) + "\n")
        FOLDERS.clear()
        FOLDERS.update(_folders(folders))
    # Its dtach definition now, so its first Start is under dtach, not tmux --
    # and on a conversation id of its own (claude_launch).
    if not _session_cmd(name):
        import uuid
        write_private(dtach_cmd_path(name), claude_dtach_cmd(name, claude_launch(str(uuid.uuid4()))))
    return name, ""


def card_names():
    """Every card the dashboard shows, by the name the page uses for it."""
    return list(FOLDERS) + [e["name"] for e in term_entries()]

@_locked(_CFG_LOCK)
def reorder(names):
    """Persist a new card order and apply it without a restart.

    The order covers BOTH kinds of card. It used to be stored as the order of
    config.json's "folders", which describes configured Claude sessions and
    nothing else -- so a list containing a codex terminal ("term:t42") never
    matched, every drag was refused, and the card sprang back to where it
    started. That is the whole bug: the dragging worked, the saving did not.

    config.json stays the single source of truth -- restart.sh and
    fork-session.sh read the same file -- so "folders" keeps the relative
    order of the sessions it does describe, and "card_order" records the full
    arrangement. Entries keep whichever form they had (plain string or
    {path, name})."""
    cfg = json.loads(CONFIG.read_text())
    by_name = {}
    for e in cfg.get("folders") or []:
        n = e["name"] if isinstance(e, dict) else Path(str(e).strip("/")).name
        by_name[n] = e
    if set(names) != set(card_names()):
        # A stale page (a fork added elsewhere, a terminal that has since been
        # defined) must not silently drop or duplicate a card -- refuse and
        # let the client reload.
        return False, "order does not match the dashboard; refresh and retry"
    cfg["card_order"] = list(names)
    cfg["folders"] = [by_name[n] for n in names if n in by_name]
    write_private(CONFIG, json.dumps(cfg, indent=2) + "\n")
    fresh = _folders(cfg["folders"])
    FOLDERS.clear()
    FOLDERS.update(fresh)   # dicts keep insertion order, which is button order
    return True, "order saved"


# ---------------------------------------------------------------- management
# The cog on the dashboard: which version of each agent is installed, which
# sessions are still running an older one, and a restart for them all.
#
# An update replaces the program on disk and changes nothing that is
# running: twenty sessions stayed on the version they were started with,
# and bringing them up was a script written for the day. What that script
# learned is kept here as rules. Only an idle session is restarted. Each
# comes back on the conversation it is in: a Claude card defined as
# `claude --continue` would take whichever conversation is newest for its
# folder -- for several cards that was another card's -- so its definition
# is pinned to its own first; a card that is itself sitting in another
# card's conversation is left for a person. A codex terminal is pinned to
# the thread it is on, since a bare `codex` begins a new one.

_VERS = {}                         # agent -> (when asked, version, when installed)
_AGENT_ENV = lambda: {k: v for k, v in os.environ.items()
                      if not k.startswith("CLAUDE") and k not in ("TMUX", "TMUX_PANE")}


def installed_agent(agent):
    """(version, when it was put on disk) for "claude" or "codex", asked of
    a login shell -- the one a session is started in -- and kept a minute."""
    hit = _VERS.get(agent)
    if hit and time.time() - hit[0] < 60:
        return hit[1], hit[2]
    ver, at = "", 0.0
    if agent in ("claude", "codex"):
        try:
            p = subprocess.run(["bash", "-lc", "command -v %s; %s --version" % (agent, agent)],
                               capture_output=True, text=True, timeout=20,
                               stdin=subprocess.DEVNULL, env=_AGENT_ENV())
            lines = p.stdout.strip().splitlines()
            m = _re.search(r"\d+\.\d+\.\d+[\w.+-]*", " ".join(lines[1:]))
            ver = m.group(0) if m else ""
            if lines and lines[0].startswith("/"):
                at = os.stat(os.path.realpath(lines[0])).st_mtime
        except (OSError, subprocess.TimeoutExpired):
            pass
    _VERS[agent] = (time.time(), ver, at)
    return ver, at


def _agent_proc(sock, comm):
    """(pid, when it started) of the agent running under a dtach socket."""
    _, kids = dtach_tree(sock)
    for pid in kids:
        try:
            if Path("/proc/%d/comm" % pid).read_text().strip() == comm:
                return pid, os.stat("/proc/%d" % pid).st_mtime
        except OSError:
            continue
    return 0, 0.0


def claude_proc(name):
    """The record Claude Code keeps for the process under this card: its
    version, its conversation, what it is doing. By process, not by folder
    -- two cards in one folder are two processes."""
    pid, started = _agent_proc(dtach_sock(name), "claude")
    if not pid:
        return {}
    rec = session_record(SESS_DIR / ("%d.json" % pid)) or {}
    return dict(rec, pid=pid, started=started)


def _conversation_home(name, sid):
    """Was conversation sid begun in this card's folder? Claude Code files a
    conversation under its folder's path, the slashes turned to dashes."""
    f = claude_path(sid)
    return bool(f) and f.parent.name == _re.sub(r"[/.]", "-", os.path.realpath(str(FOLDERS[name])))


def manage_state():
    """What the cog shows: for each agent the installed version and every
    session of it -- running or not, and whether it is behind."""
    cver, cat = installed_agent("claude")
    xver, xat = installed_agent("codex")
    claude = []
    for n in FOLDERS:
        rec = claude_proc(n)
        v = rec.get("version", "") if isinstance(rec.get("version", ""), str) else ""
        claude.append({"name": n, "label": n + SUFFIX, "running": bool(rec),
                       "version": v, "doing": rec.get("status", "") if rec else "",
                       # Its own record says which version it runs; without
                       # one, a process older than the program on disk.
                       "behind": bool(rec) and ((v != cver) if (v and cver)
                                                else rec.get("started", 0) < cat)})
    codex = []
    for e in term_entries():
        if e.get("harness", "codex") != "codex":
            continue                  # another harness's card: not codex's to update
        t = e["name"][len("term:"):]
        pid, started = _agent_proc(Path.home() / ".dtach" / t, "codex")
        # codex records its version per thread, and a resumed thread keeps
        # the one it began with: the process's age against the program's is
        # what says whether a restart would change anything.
        codex.append({"name": e["name"], "label": t, "running": bool(pid), "version": "",
                      "doing": "", "behind": bool(pid) and bool(xat) and started < xat})
    with _JOB_LOCK:
        job = dict(_JOB, rows=list(_JOB["rows"]))
    return {"claude": {"installed": cver, "sessions": claude},
            "codex": {"installed": xver, "sessions": codex}, "job": job}


_JOB = {"agent": "", "scope": "", "running": False, "rows": [], "at": 0}
_JOB_LOCK = _thr.Lock()


def manage_restart(agent, scope):
    """(ok, message). Start restarting every session of an agent -- those
    behind the installed version, or all -- one after another, in the
    background: it takes seconds each, and the page asks how it is going."""
    if agent not in ("claude", "codex") or scope not in ("behind", "all"):
        return False, "which agent, and which sessions?"
    with _JOB_LOCK:
        if _JOB["running"]:
            return False, "a restart is already under way"
        _JOB.update(agent=agent, scope=scope, running=True, rows=[], at=time.time())
    _thr.Thread(target=_manage_run, args=(agent, scope), daemon=True).start()
    return True, "started"


def _manage_run(agent, scope):
    try:
        _VERS.pop(agent, None)                     # the version as it is now
        ver, at = installed_agent(agent)
        if agent == "claude":
            recs = {n: claude_proc(n) for n in FOLDERS}
            todo = [(n + SUFFIX, lambda n=n: _restart_claude_card(n, ver, at, scope, recs)) for n in recs]
        else:
            todo = [(e["name"][len("term:"):],
                     lambda t=e["name"][len("term:"):]: _restart_codex_term(t, at, scope))
                    for e in term_entries()]
        for label, run in todo:
            try:
                said = run()
            except Exception as e:                 # one card's trouble is that card's
                said = "failed: %s" % type(e).__name__
            with _JOB_LOCK:
                _JOB["rows"].append({"name": label, "result": said})
    finally:
        with _JOB_LOCK:
            _JOB["running"] = False
        status_stale()


def _restart_claude_card(name, ver, at, scope, recs):
    """One Claude card, by the rules above. Says what it did, or why not."""
    rec = recs.get(name) or {}
    if not rec:
        return "skipped: not running"
    v, sid, doing = rec.get("version", ""), rec.get("sessionId", ""), rec.get("status", "")
    behind = (v != ver) if (v and ver) else rec.get("started", 0) < at
    if scope == "behind" and not behind:
        return "skipped: already on %s" % (ver or "the installed version")
    if doing == "waiting":
        return "skipped: it is waiting on a question"
    if doing != "idle":
        return "skipped: it is working" if doing else "skipped: what it is doing is not known"
    cmd = _read_small(dtach_cmd_path(name))
    if not _re.search(r"--(?:resume|session-id)\s+[0-9a-f-]{36}", cmd):
        if not sid or not claude_path(sid):
            return "skipped: its conversation is not known"
        others = [o + SUFFIX for o, r in recs.items() if o != name and r.get("sessionId") == sid]
        if others and not _conversation_home(name, sid):
            return "skipped: it is in @%s's conversation, not one of its own" % others[0]
        write_private(dtach_cmd_path(name), claude_dtach_cmd(name, claude_launch(sid)))
    said = restart(name)
    if "restarted" not in said:
        if "waiting" in said or "still running" in said:
            return "not restarted: " + said
        # It exited and something is still up under its socket -- the old
        # definition's fallback, a second Claude Code on a new conversation.
        # Down, then up from the definition as it now is.
        stop_session(name)
        start_dtach(name)
    for _ in range(30):
        time.sleep(1)
        now = claude_proc(name)
        if now.get("pid") and now.get("pid") != rec.get("pid") and now.get("version"):
            same = now.get("sessionId") == sid or not sid
            return "restarted, now on %s%s" % (now["version"], "" if same else " -- on another conversation: look at it")
    return "restarted; it has not said which version it is on yet"


def _restart_codex_term(t, at, scope):
    """One codex terminal: pinned to the thread it is on, stopped, started."""
    d = Path.home() / ".dtach"
    sock, cmdf = d / t, d / (t + ".cmd")
    cmd = _read_small(cmdf).strip()
    pid, started = _agent_proc(sock, "codex")
    if not pid:
        return "skipped: not running"
    if scope == "behind" and not (at and started < at):
        return "skipped: started since the installed version was put in place"
    if say_waiting("codex", t):
        return "skipped: it is waiting on a question"
    if not codex_quiet_for(cmd):
        return "skipped: it is working"
    ref = view_transcript(t)
    f = _codex_path(ref.split("file=", 1)[1]) if "file=rollout-" in ref else None
    tid = _codex_meta(f).get("id", "") if f else ""
    if not tid:
        return "skipped: its conversation is not known, and a restart would begin a new one"
    new, n = _re.subn(r"(&&\s*codex)(\s+resume\s+\S+)?\s*$", lambda m: m.group(1) + " resume " + tid, cmd)
    if n != 1:
        return "skipped: its definition is not one roost wrote"
    if new != cmd:
        write_private(cmdf, new)
    if not stop_dtach(sock):
        return "could not stop it"
    time.sleep(0.5)
    return "restarted, resuming its conversation" if start_terminal(t) else "stopped, but could not start it"


# ---------------------------------------------------------------- log viewer
# /rc is Claude-specific: it needs a session that understands the command and
# an Anthropic bridge. Anything else in tmux — codex, a build, a long test —
# has no such channel. But tmux itself can always be read, so a read-only pane
# view covers every session uniformly, with no agent cooperation at all.

import html as _html
import re as _re
import textwrap as _textwrap

def _js(v):
    """A value as a JavaScript literal that is safe inside <script>: no "<"
    at all ("<!--<script>" alone swallows the rest of the page), and none of
    the characters that end a line in JavaScript but not in JSON."""
    return (json.dumps(v).replace("<", "\\u003c").replace(">", "\\u003e")
            .replace("&", "\\u0026").replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029"))

_SGR = _re.compile(r"\x1b\[([0-9;]*)m")
_OTHER_ESC = _re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[()][A-B]")
_BASIC = ["#000000", "#cc4436", "#3fa34a", "#c9a227", "#4a7fd4", "#a45ec4",
          "#3fa0a0", "#c8c8c8"]


def _sgr_to_style(params, cur):
    """Fold one SGR parameter list into the running (fg, bg, bold) state."""
    fg, bg, bold = cur
    codes = [int(c) for c in params.split(";") if c != ""] or [0]
    i = 0
    while i < len(codes):
        c = codes[i]
        if c == 0:
            fg, bg, bold = None, None, False
        elif c == 1:
            bold = True
        elif c == 22:
            bold = False
        elif c in (38, 48) and i + 1 < len(codes) and codes[i + 1] == 2:
            rgb = codes[i + 2:i + 5]
            if len(rgb) == 3:
                col = "#%02x%02x%02x" % tuple(rgb)
                if c == 38:
                    fg = col
                else:
                    bg = col
            i += 4
        elif 30 <= c <= 37:
            fg = _BASIC[c - 30]
        elif 90 <= c <= 97:
            fg = _BASIC[c - 90]
        elif c == 39:
            fg = None
        elif 40 <= c <= 47:
            bg = _BASIC[c - 40]
        elif c == 49:
            bg = None
        i += 1
    return fg, bg, bold


def ansi_to_html(text):
    """Render a pane's escape sequences as spans. Content is HTML-escaped
    first, so terminal output can never inject markup — the same hazard the
    embedded status JSON hit with a literal </script>."""
    out, cur, open_span = [], (None, None, False), False
    for chunk in _re.split(r"(\x1b\[[0-9;]*m)", text):
        m = _SGR.fullmatch(chunk)
        if m:
            cur = _sgr_to_style(m.group(1), cur)
            if open_span:
                out.append("</span>")
                open_span = False
            fg, bg, bold = cur
            style = "".join([f"color:{fg};" if fg else "",
                             f"background:{bg};" if bg else "",
                             "font-weight:600;" if bold else ""])
            if style:
                out.append(f'<span style="{style}">')
                open_span = True
            continue
        out.append(_html.escape(_OTHER_ESC.sub("", chunk)))
    if open_span:
        out.append("</span>")
    return "".join(out)


def tmux_sessions():
    """Every tmux session, not just configured folders — codex and friends
    live outside config.json."""
    _, out = tmux("list-sessions", "-F", "#{session_name}\t#{pane_current_command}")
    rows = []
    for line in out.splitlines():
        name, _, cmd = line.partition("\t")
        if name:
            rows.append({"name": name, "cmd": cmd})
    return rows


def pane_html(name, lines):
    """Coloured HTML for the last <lines> rows of a pane's scrollback."""
    rc, txt = tmux("capture-pane", "-pe", "-S", f"-{lines}", "-t", f"{name}:")
    if rc != 0:
        return "<em>no such tmux session</em>"
    return ansi_to_html(txt)


# ------------------------------------------------------------ codex sessions
# Codex renders badly under tmux, so scraping its pane is the wrong source.
# It already writes the whole session to ~/.codex/sessions/<Y>/<M>/<D>/
# rollout-*.jsonl — structured, complete, and independent of any terminal.
# Reading that gives the entire conversation rather than a scrollback window.

CODEX_DIR = Path.home() / ".codex" / "sessions"


# Asked on almost every request -- a page's goal and state, the dashboard,
# the wait watcher every 15s -- and each time it opened the 40 newest
# transcripts and parsed their first lines, which carry codex's whole
# instructions: hundreds of KB of JSON per file. With a few tabs open the
# server never stopped doing it: 161% CPU twenty minutes after a restart,
# 19s for the dashboard, a goal button stuck on "resuming…". A file's
# folder never changes, so it is read once per file. The listing itself --
# names and mtimes -- stays fresh on every call: it costs a millisecond,
# and shared even for two seconds it missed a transcript just written, so
# a codex waiting on approval read as idle and a message was typed into
# its prompt.
_CODEX_CWD = {}                   # (path, inode) -> cwd from its header


def _codex_cwd_of(f, st):
    key = (str(f), st.st_ino)
    if key in _CODEX_CWD:
        return _CODEX_CWD[key]
    cwd = ""
    try:
        with open(f, "r", errors="replace") as fh:
            for _ in range(5):          # session_meta is at the top
                line = fh.readline()
                if not line:
                    break
                o = _jobj(line)
                if o and o.get("type") == "session_meta":
                    pl = o.get("payload")
                    pl = pl if isinstance(pl, dict) else {}
                    ses = pl.get("session")
                    cwd = pl.get("cwd") or (ses.get("cwd") if isinstance(ses, dict) else "")
                    cwd = cwd if isinstance(cwd, str) else ""
                    if _codex_helper_meta(pl):
                        _CODEX_HELPER.add(key)
                    break
    except OSError:
        return ""                       # not remembered: try again next time
    _CODEX_CWD[key] = cwd
    return cwd


# codex keeps threads of its own beside a session's: the reviewer that
# passes on a command before it runs ("guardian"), agents the session
# spawns. Each is a rollout in the same folder, and each is what was written
# last while it is at work -- so "the newest rollout of this folder", which
# is how a terminal card finds its conversation, became the reviewer's: the
# web view filled with "APPROVAL REQUEST ... Planned action JSON" and the
# verdicts on it, and what the session was doing was read from the wrong
# thread. A thread says what it is in its header; these are never a
# session's conversation.
_CODEX_HELPER = set()             # (path, inode) of threads that are codex's own helpers


def _codex_helper_meta(pl):
    src = pl.get("source")
    return pl.get("thread_source") == "guardian_review" or (isinstance(src, dict) and "subagent" in src)


def codex_files(limit=40, helpers=False):
    """Newest rollout files first, labelled with the cwd from their header.
    codex's own helper threads are left out unless asked for."""
    try:
        stats = []
        for f in CODEX_DIR.rglob("rollout-*.jsonl"):
            try:
                stats.append((f, f.stat()))
            except OSError:
                continue
    except OSError:
        return []
    stats.sort(key=lambda fs: fs[1].st_mtime, reverse=True)
    out = []
    for f, st in stats:
        if len(out) >= limit:
            break
        cwd = _codex_cwd_of(f, st)                 # reads the header once, and learns what it is
        if not helpers and (str(f), st.st_ino) in _CODEX_HELPER:
            continue
        out.append({"file": f.name, "cwd": cwd,
                    "mb": round(st.st_size / 1e6, 1), "mt": st.st_mtime,
                    "when": time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime))})
    return out


def _codex_path(name):
    """Resolve a transcript reference to a real path, refusing anything
    outside the two session trees (the name arrives from a query string)."""
    if name.startswith("claude:"):
        return claude_path(name[len("claude:"):])
    if name.startswith("grok:"):
        return grok_path(name[len("grok:"):])
    if name.startswith("gemini:"):
        return gemini_path(name[len("gemini:"):])
    if name.startswith("opencode:"):
        return opencode_path(name[len("opencode:"):])
    if name.startswith("pi:"):
        return pi_path(name[len("pi:"):])
    if "/" in name or ".." in name or not name.startswith("rollout-"):
        return None
    # Remembered once found (see _found): this walked the whole tree of
    # codex's sessions for every poll of every open page.
    return _found("codex", name, lambda: CODEX_DIR.rglob(name))


# codex forks a thread. A side chat (/btw), and every turn a safety check
# stops and retries reworded, starts a new thread: a new id, a new rollout
# holding only its own records, and a header naming the thread it came from.
# The terminal goes on showing one conversation; read file by file it is a
# few kilobytes that begin with a prompt nobody typed. So a rollout is read
# with its ancestors -- see rollout_conv -- and what its header says of the
# thread is kept here, once per file: that first line carries codex's whole
# instructions, hundreds of KB of JSON.
_CODEX_META = {}                  # (path, inode) -> the header's thread fields
_CODEX_BY_ID = {}                 # thread id -> its rollout
_CODEX_MISS = {}                  # thread id -> when no rollout was found for it
SIDE_CHAT = "tui_side_chat"
_THREAD_ID = _re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _codex_meta(f):
    """{"id", "forked_from_id", "thread_source", "timestamp"} as far as the
    rollout's header gives them; {} for one with no header to read."""
    try:
        st = f.stat()
    except OSError:
        return {}
    key = (str(f), st.st_ino)
    if key in _CODEX_META:
        return _CODEX_META[key]
    meta = {}
    try:
        with open(f, "r", errors="replace") as fh:
            for _ in range(5):          # session_meta is at the top
                line = fh.readline()
                if not line:
                    break
                o = _jobj(line)
                if o and o.get("type") == "session_meta":
                    pl = o.get("payload")
                    pl = pl if isinstance(pl, dict) else {}
                    meta = {k: pl[k] for k in ("id", "forked_from_id", "thread_source", "timestamp")
                            if isinstance(pl.get(k), str)}
                    break
    except OSError:
        return {}                       # not remembered: try again next time
    _CODEX_META[key] = meta
    return meta


def _codex_by_id(tid):
    """The rollout of a thread id, or None. The id is the end of its name."""
    if not isinstance(tid, str) or not _THREAD_ID.fullmatch(tid):
        return None
    p = _CODEX_BY_ID.get(tid)
    if p is not None and p.exists():
        return p
    # Asked for every session's id, Claude's included, on every page: an id
    # with no rollout is not looked for again at once. Only for a while --
    # codex makes the file on a thread's first message, not at its start.
    if time.time() - _CODEX_MISS.get(tid, 0) < 20:
        return None
    try:
        for f in CODEX_DIR.rglob("rollout-*-%s.jsonl" % tid):
            _CODEX_BY_ID[tid] = f
            return f
    except OSError:
        pass
    if len(_CODEX_MISS) > 2000:
        _CODEX_MISS.clear()
    _CODEX_MISS[tid] = time.time()
    return None


def codex_parent(path):
    """The rollout this one was forked from, or None."""
    try:
        if CODEX_DIR not in path.parents:
            return None
    except AttributeError:
        return None
    parent = _codex_by_id(_codex_meta(path).get("forked_from_id") or "")
    return parent if parent is not None and parent != path else None


def codex_chain(path):
    """[the first thread, ..., path]: a rollout and what it was forked from."""
    chain = [path]
    for _ in range(60):                 # bounded: a header can name anything
        parent = codex_parent(chain[0])
        if parent is None or parent in chain:
            break
        chain.insert(0, parent)
    return chain


def is_side_chat(tid):
    """A /btw thread: beside the conversation, not the conversation."""
    f = _codex_by_id(tid)
    return bool(f) and _codex_meta(f).get("thread_source") == SIDE_CHAT


def codex_threads(path, since):
    """Every rollout a message sent to this conversation since `since` may
    have been recorded in: the chain, and the side chats opened from it."""
    chain = codex_chain(path)
    if len(chain) == 1 and CODEX_DIR not in path.parents:
        return chain
    ids = {_codex_meta(f).get("id") for f in chain} - {None}
    out = list(chain)
    try:
        for f in CODEX_DIR.rglob("rollout-*.jsonl"):
            try:
                if f in out or f.stat().st_mtime < since:
                    continue
            except OSError:
                continue
            m = _codex_meta(f)
            if m.get("thread_source") == SIDE_CHAT and m.get("forked_from_id") in ids:
                out.append(f)
    except OSError:
        pass
    return out


def side_threads(path):
    """The side chats opened from this conversation, oldest first.

    A side chat is work in its own right -- one ran 58 turns and 860 tool
    calls beside its main thread -- and it has a view of its own, named for
    its place in this list (see session_view). A fork is told from the first
    few kilobytes of a rollout, so only forks have their header parsed."""
    if path is None:
        return []
    try:
        if CODEX_DIR not in path.parents:
            return []
    except AttributeError:
        return []
    ids = {_codex_meta(f).get("id") for f in codex_chain(path)} - {None}
    out = []
    try:
        for f in CODEX_DIR.rglob("rollout-*.jsonl"):
            try:
                with open(f, "rb") as fh:
                    if b'"forked_from_id"' not in fh.read(8192):
                        continue
            except OSError:
                continue
            m = _codex_meta(f)
            if m.get("thread_source") == SIDE_CHAT and m.get("forked_from_id") in ids:
                out.append((m.get("timestamp") or "", f.name, f))
    except OSError:
        pass
    return [f for _, _, f in sorted(out)]


_SIDE_VIEW = _re.compile(r"(.+)-side(\d*)")


def session_view(n):
    """(session, side) for the name a session page was opened under.

    A codex session with a side chat is two conversations in one terminal,
    and each has a page: "<name>" is the main thread, "<name>-side" the
    first side chat, "<name>-side2" the second. side is 0 for the main
    thread. A session that is itself called "x-side" keeps its name: the
    suffix means a side only where no session has it."""
    def defined(x):
        return (Path.home() / ".dtach" / (x + ".cmd")).exists()
    if not defined(n):
        m = _SIDE_VIEW.fullmatch(n)
        if m and defined(m.group(1)):
            return m.group(1), int(m.group(2) or 1)
    return n, 0


def view_transcript(n):
    """The "codex?file=..." link for the page named n, a side view included,
    or "" when there is no such conversation (yet)."""
    base, side = session_view(n)
    try:
        cmd = (Path.home() / ".dtach" / (base + ".cmd")).read_text()
    except OSError:
        cmd = ""
    ref = transcript_for(base, cmd)
    if not side:
        return ref
    name = ref.split("file=", 1)[1] if "file=" in ref else ""
    sides = side_threads(_codex_path(name)) if name.startswith("rollout-") else []
    return ("codex?file=" + sides[side - 1].name) if side <= len(sides) else ""


def view_sides(n):
    """How many side chats the session behind page n has."""
    base, _ = session_view(n)
    try:
        cmd = (Path.home() / ".dtach" / (base + ".cmd")).read_text()
    except OSError:
        return 0
    ref = transcript_for(base, cmd)
    name = ref.split("file=", 1)[1] if "file=" in ref else ""
    return len(side_threads(_codex_path(name))) if name.startswith("rollout-") else 0


def panel_refusal(base, side):
    """Why a message from this view must not be typed now, or "".

    Both panels read one keyboard. A message from the main thread's page
    goes to the main thread only while its panel has the keyboard, and the
    side's only while the side has it. For the side that has to be known:
    with no status line seen, a message "to the side" would be typed
    wherever the keyboard happens to be."""
    panel = codex_panel(base)
    if side:
        if panel == "side":
            return ""
        if panel == "main":
            return ("the keyboard is on the main panel — press ctrl-/ in the "
                    "terminal to move it to the side chat, then send")
        return ("cannot tell which panel has the keyboard — open the terminal "
                "tab once, so the side chat's status line is seen, then send")
    if panel == "side":
        return ("the keyboard is on the side chat's panel — press ctrl-/ in the "
                "terminal to move it to the main thread, then send")
    return ""


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(c.get("text", "") for c in content if isinstance(c, dict))
    return ""


def _summary(role, body):
    """One line that says enough to decide whether to open it."""
    first = next((l.strip() for l in body.splitlines() if l.strip()), "")
    if len(first) > 110:
        first = first[:110] + "…"
    n = len(body)
    size = f"{n/1000:.1f}k" if n >= 1000 else str(n)
    lines = body.count("\n") + 1
    return first, f"{lines} lines · {size}"


def codex_target(cwd):
    """The tmux session that is the live end of a rollout, or "".

    A rollout is a file: it has no session attached, which is why this viewer
    began read-only. The link back is the working directory — the file's
    session_meta records a cwd, and a pane running codex in that directory is
    that session. Empty when the run has ended, in which case the transcript is
    history and there is nothing to type into."""
    if not cwd:
        return ""
    for sess in tmux_sessions():
        if "codex" not in (sess.get("cmd") or ""):
            continue
        _, path = tmux("display-message", "-p", "-t", f"{sess['name']}:",
                       "#{pane_current_path}")
        if path.strip() == cwd:
            return sess["name"]
    return ""


# Codex injects these as user messages. They are context for the model, not
# anything a person said, and they are long.





# ------------------------------------------------- terminal replay buffer
# How much of each session's recent output to keep for the next client to
# connect. 0 disables it entirely, which is the default: this sits on the
# byte path of every terminal.
REPLAY_BYTES = int(CFG.get("term_replay_bytes") or 0)
_REPLAY = {}                      # session name -> [frames, total bytes]
_REPLAY_LOCK = _thr.Lock()


def _ws_frames(buf):
    """Split a server-to-client websocket byte run into whole frames.

    Returns (frames, leftover). ttyd's frames to the browser carry no mask,
    so the length is the second byte and its extensions -- enough to find
    the boundaries without reading the payload."""
    out, i = [], 0
    n = len(buf)
    while i + 2 <= n:
        ln = buf[i + 1] & 0x7F
        masked = buf[i + 1] & 0x80
        j = i + 2
        if ln == 126:
            if j + 2 > n:
                break
            ln = int.from_bytes(buf[j:j + 2], "big")
            j += 2
        elif ln == 127:
            if j + 8 > n:
                break
            ln = int.from_bytes(buf[j:j + 8], "big")
            j += 8
        if masked:                # not expected from a server; give up
            return out, buf[i:]
        if j + ln > n:
            break
        out.append(bytes(buf[i:j + ln]))
        i = j + ln
    return out, buf[i:]


def _ttyd_output(f):
    """True for a frame worth replaying: whole, uncompressed, data, and
    carrying ttyd's OUTPUT command.

    Everything else must stay out. A close frame from the last connection,
    replayed first thing to the next, closes it -- and the page reconnects
    into the same close, forever. Title and preference messages belong to
    the connection that asked for them; a compressed or fragmented frame
    cannot stand on its own."""
    if len(f) < 3:
        return False
    b0 = f[0]
    if b0 & 0x80 == 0 or b0 & 0x70 or (b0 & 0x0F) not in (1, 2):
        return False
    ln = f[1] & 0x7F
    off = 2 + (2 if ln == 126 else 8 if ln == 127 else 0)
    return len(f) > off and f[off:off + 1] == b"0"


# The modes a program sets once and a later viewer must still be told:
# the alternate screen, mouse reporting, focus, bracketed paste. codex 0.160
# and Claude Code's fullscreen renderer both take the alternate screen and
# the mouse at startup and never say so again -- a resize redraws the screen,
# not the modes. A viewer attaching later, whose replay is the last stretch
# of output, never heard them: its xterm thought it was a plain terminal,
# scrolled its own empty scrollback on a wheel, and the program, which
# scrolls its history itself on a wheel report, never got one. So scroll-back
# in codex did nothing at all. The last state of each is kept here, from all
# the output that passes, and sent ahead of the replay.
_MODE_KEYS = ("1049", "1047", "47", "1000", "1002", "1003", "1005", "1006",
              "1015", "1004", "1007", "2004")
_MODES = {}                       # session name -> {mode: "h" | "l"}
# Only modes actually seen, never assumed. Assuming codex's startup set for
# a session nobody saw start put a viewer in mouse mode for a codex that had
# turned the mouse off: each wheel tick reached it as ESC [ < 65 ; ... M, the
# ESC interrupted its turn and the rest was typed into its composer.


def _frame_output(f):
    """The terminal bytes of a ttyd OUTPUT frame."""
    ln = f[1] & 0x7F
    off = 2 + (2 if ln == 126 else 8 if ln == 127 else 0)
    return f[off + 1:]


def _ws_output_frame(data):
    """One unmasked websocket frame carrying ttyd's OUTPUT command."""
    p = b"0" + data
    n = len(p)
    head = (bytes([0x82, n]) if n < 126 else
            bytes([0x82, 126]) + n.to_bytes(2, "big") if n < 65536 else
            bytes([0x82, 127]) + n.to_bytes(8, "big"))
    return head + p


def _modes_note(name, frames):
    for f in frames:
        for m in _re.finditer(rb"\x1b\[\?([0-9;]+)([hl])", _frame_output(f)):
            for k in m.group(1).decode().split(";"):
                if k in _MODE_KEYS:
                    _MODES.setdefault(name, {})[k] = m.group(2).decode()


def _modes_prefix(name):
    """The mode switches a new viewer of this session needs before anything
    else, or b"": the ones this server saw the program set, and no others."""
    with _REPLAY_LOCK:
        modes = dict(_MODES.get(name) or {})
    if not modes:
        return b""
    # The screen first, so what follows is drawn on the right one.
    order = sorted(modes, key=lambda k: (k not in ("1049", "1047", "47"), _MODE_KEYS.index(k)))
    return _ws_output_frame(b"".join(b"\x1b[?%s%s" % (k.encode(), modes[k].encode())
                                     for k in order))


def _replay_keep(name, frames):
    if not REPLAY_BYTES or not name or not frames:
        return
    frames = [f for f in frames if _ttyd_output(f)]
    if not frames:
        return
    with _REPLAY_LOCK:
        _modes_note(name, frames)
        rec = _REPLAY.setdefault(name, [[], 0])
        for f in frames:
            rec[0].append(f)
            rec[1] += len(f)
        # Drop whole frames from the front until it fits. Never a partial
        # one: half a frame is not a frame.
        while rec[1] > REPLAY_BYTES and len(rec[0]) > 1:
            rec[1] -= len(rec[0].pop(0))


def _replay_take(name):
    if not REPLAY_BYTES or not name:
        return b""
    with _REPLAY_LOCK:
        rec = _REPLAY.get(name)
        return b"".join(rec[0]) if rec else b""


# The replay lives in memory, so every restart emptied it -- and a deploy is
# a restart. After each one a phone reconnected to nothing, with no
# scrollback to drag down into, which read as scrolling broken yet again.
# It is written to disk on the way down (and every minute, for a kill that
# allows no way down) and read back on the way up. Terminal output, so it
# is kept the way the rest of ~/.roost is: 0700 directory, 0600 files.
REPLAY_DIR = Path.home() / ".roost" / "replay"
REPLAY_STALE_S = 24 * 3600


def replay_save():
    if not REPLAY_BYTES:
        return
    with _REPLAY_LOCK:
        snap = {n: b"".join(r[0]) for n, r in _REPLAY.items()}
        modes = {n: dict(m) for n, m in _MODES.items()}
    try:
        REPLAY_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        files = [(n + ".bin", data) for n, data in snap.items()]
        # The modes too: a restart that forgot them is a viewer that never
        # hears them, since the program will not say them again.
        files += [(n + ".modes", json.dumps(m).encode()) for n, m in modes.items()]
        for fname, data in files:
            tmp = REPLAY_DIR / (fname + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, REPLAY_DIR / fname)
    except OSError:
        pass


def replay_load():
    if not REPLAY_BYTES or not REPLAY_DIR.is_dir():
        return
    for p in REPLAY_DIR.glob("*.bin"):
        n = p.stem
        if not all(c.isalnum() or c in "-_" for c in n):
            continue
        try:
            if time.time() - p.stat().st_mtime > REPLAY_STALE_S:
                continue
            frames, _ = _ws_frames(p.read_bytes())
        except OSError:
            continue
        _replay_keep(n, frames)
        mp = REPLAY_DIR / (n + ".modes")
        try:
            saved = json.loads(mp.read_text()) if mp.exists() else {}
        except (OSError, ValueError):
            saved = {}
        if isinstance(saved, dict):
            with _REPLAY_LOCK:
                cur = _MODES.setdefault(n, {})
                for k, v in saved.items():       # the latest state: it wins
                    if k in _MODE_KEYS and v in ("h", "l"):
                        cur[k] = v


def _replay_saver():
    while True:
        time.sleep(60)
        with _Bg("replay_save"):
            replay_save()


# What was running, for scripts/restart.sh to bring back after a reboot --
# and only that. Without it the script pressed every card: after one reboot
# ten stopped Claude sessions came back (three stopped on request), and no
# codex terminal did. Not written in the first minutes after a start: that
# is the reboot itself, nothing running yet, and the record of before would
# be lost to it. restart.sh copies the record aside before it starts this
# server at all.
RUNNING_FILE = Path.home() / ".roost" / "running.json"
_STARTED_AT = time.time()
RUNNING_QUIET_S = 180


def running_save():
    if time.time() - _STARTED_AT < RUNNING_QUIET_S:
        return
    try:
        st = status_all()
    except Exception:
        return
    rec = {"t": time.time(),
           "cards": [s["name"] for s in st
                     if s.get("kind") == "claude" and s.get("state") != "dead"],
           "terms": [s["name"].split(":", 1)[1] for s in st
                     if s.get("kind") == "codex" and s.get("state") == "running"
                     and s["name"].startswith("term:")]}
    try:
        RUNNING_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(RUNNING_FILE, json.dumps(rec) + "\n")
    except OSError:
        pass


def _running_saver():
    while True:
        time.sleep(60)
        with _Bg("running_save"):
            running_save()


def _warm_transcripts():
    """Read the newest transcripts once, at start.

    The conversation cache lives in memory, so every restart -- every
    deploy -- left the first view of a large session to pay for parsing the
    whole file, the better part of a second for 46 MB. Done here, in the
    background, that cost is gone before anyone asks; a request that does
    arrive first waits on the same per-file lock instead of parsing twice."""
    try:
        with _Bg("warm_transcripts"):
            for x in claude_files(8) + codex_files(8):
                p = _codex_path(x["file"])
                if p is not None:
                    rollout_conv(p)
    except Exception:
        pass                          # an optimisation; never a reason to fail


# A codex approval prompt, as it ends: the footer codex draws under every
# "may I run this?" question. Matched only in the last stretch of output, so
# a prompt that was answered and drawn over no longer counts.
# The line under a codex prompt that is waiting for a key. The second is its
# menu of choices -- seen when its safety check stopped a turn and offered
# rewrites of the request ("1. ... 4. Give feedback / enter select · esc
# back"). Not known as a question, the card read as an ordinary session, and
# every "Keep going" sent from the page was typed into the menu: its Enter
# chose the first rewrite, that failed, and the menu came back.
_ASK_FOOTERS = ("press enter to confirm or esc to cancel", "enter select \u00b7 esc back", "enter to select")


def _replay_words(name, frames=60):
    """The words in the latest output of a terminal, in the order drawn,
    every escape sequence taken out. Not a screen: a full-screen program
    paints by position, so this is what was written lately, and a thing
    drawn over is still in it until newer frames push it out."""
    with _REPLAY_LOCK:
        rec = _REPLAY.get(name)
        got = list(rec[0][-frames:]) if rec else []
    out = bytearray()
    for f in got:
        ln = f[1] & 0x7F
        off = 2 + (2 if ln == 126 else 8 if ln == 127 else 0)
        if f[off:off + 1] == b"0":
            out += f[off + 1:]
    text = out.decode("utf-8", "replace")
    text = _re.sub(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)", " ", text)
    text = _re.sub(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b.", " ", text)
    return " ".join(text.split())


# codex's split screen: the main thread in one panel, a side chat in the
# other, one of them holding the keyboard. The panel that has it draws a
# status line under itself, ending "^/ to switch"; the side's says "Side
# from main thread". That line is the only place the focus is written down,
# and it decides which thread a typed message lands in -- three sent from
# the main web view were answered in a side chat nobody was looking at.
_PANEL_SWITCH = "^/ to switch"


def codex_panel(name):
    """Which panel has the keyboard: "side", "main", or "" when the terminal
    has drawn no split-screen status line lately (no side chat open, or no
    tab was connected to see it drawn)."""
    words = _replay_words(name, 200)
    k = words.rfind(_PANEL_SWITCH)
    if k < 0:
        return ""
    status = words[max(0, k - 160):k].lower()
    # The last status line drawn, not an earlier one further back in it.
    cut = status.rfind("for shortcuts")
    if cut >= 0:
        status = status[cut:]
    # Seen with the side in front (codex 0.175): "? for shortcuts · Side
    # from main thread · main closed · ^/ to switch". The main panel's own
    # wording has not been seen; a switch line that does not name the side
    # is taken to be it.
    return "side" if "side from" in status else "main"


def replay_asking(name):
    """Is the latest output of this terminal a codex approval prompt?

    The page can tell the dashboard what a terminal shows only while a tab
    has that terminal open, and nothing else knew: a session sat for hours on
    "Yes, proceed?" with its card reading idle, and a message sent from the
    web view was not held back from it. The replay buffer has the same
    bytes the screen was drawn from, kept server-side, so the question is
    answerable here -- for as long as the prompt was drawn while some tab
    was connected, which is when the relay saw it."""
    norm = _replay_words(name).lower()
    # The footer has to be the last thing drawn, give or take a short line:
    # once the prompt is answered, whatever codex draws next comes after it.
    for f in _ASK_FOOTERS:
        k = norm.rfind(f)
        if k >= 0 and len(norm) - (k + len(f)) < 160:
            return True
    return False


def _term_arg(path):
    """The session a /term request is for, from ttyd's own ?arg=."""
    try:
        from urllib.parse import parse_qs, urlparse
        v = (parse_qs(urlparse(path).query).get("arg") or [""])[0]
    except Exception:
        return ""
    return v if v and all(c.isalnum() or c in "-_" for c in v) else ""


def term_relay(h):
    """Proxy this request to ttyd, websocket and all. True if it was handled.

    Returns False when ttyd is not answering, so the caller can explain
    itself instead of leaving a dead socket."""
    import socket, threading
    try:
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        up.settimeout(5)
        up.connect(str(TTYD_SOCK))
        # Whatever answers must be ours: the relayed request carries the
        # login and, from here on, keystrokes.
        pid, uid, gid = struct.unpack("3i", up.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        if uid != os.getuid():
            up.close()
            return False
    except OSError:
        return False
    try:
        head = ["%s %s HTTP/1.1" % (h.command, h.path[len("/term"):] or "/"),
                # ttyd -O compares Origin with Host, and through a unix:
                # serve target Host is "localhost" -- give it the real one.
                "Host: %s" % req_host(h.headers)]
        for k, v in h.headers.items():
            if k.lower() in ("connection", "keep-alive", "proxy-connection",
                             "host"):
                continue                      # hop-by-hop, or set above
            # ttyd accepts permessage-deflate with server context takeover:
            # each frame decodes only against the ones before it on the same
            # connection. Replayed into a new one they are garbage, the
            # browser fails the socket, reconnects, gets them again -- every
            # terminal cycling. With replay on, frames go uncompressed.
            if REPLAY_BYTES and k.lower() == "sec-websocket-extensions":
                continue
            head.append("%s: %s" % (k, v))
        # Never keep-alive, unless this is the websocket handshake. Relaying
        # hands this socket to ttyd for good: from here on the bytes are
        # pumped, not parsed. Tell the browser it may send another request
        # on it and the next one goes to ttyd -- which answers /api/anything
        # with its own 404. That is not a terminal bug; it is every other
        # part of the page silently talking to the wrong server, and it was
        # found by watching a page fetch its own API and get
        # "server: ttyd/1.7.7" back.
        #
        # An Upgrade must keep its Connection header or there is no
        # websocket; that connection is dedicated by definition.
        upgrade = "upgrade" in (h.headers.get("Connection", "").lower())
        head.append("Connection: %s"
                    % (h.headers.get("Connection") if upgrade else "close"))
        up.sendall(("\r\n".join(head) + "\r\n\r\n").encode("latin-1"))
        n = int(h.headers.get("Content-Length") or 0)
        while n > 0:                          # a body, if there is one
            chunk = h.rfile.read(min(n, 65536))
            if not chunk:
                break
            up.sendall(chunk)
            n -= len(chunk)

        # ttyd's own response carries no framing or caching policy, and its
        # page is a live terminal. Read its head and add ours before the
        # bytes are handed over.
        resp = b""
        while b"\r\n\r\n" not in resp and len(resp) < 65536:
            b = up.recv(65536)
            if not b:
                break
            resp += b
        if b"\r\n\r\n" in resp:
            first, rest = resp.split(b"\r\n", 1)
            extra = (b"X-Frame-Options: SAMEORIGIN\r\n"
                     b"Content-Security-Policy: frame-ancestors 'self'\r\n"
                     b"X-Content-Type-Options: nosniff\r\n"
                     b"Referrer-Policy: no-referrer\r\n")
            if not first.split(b" ")[1:2] == [b"101"]:
                extra += b"Cache-Control: no-store\r\n"
            resp = first + b"\r\n" + extra + rest
        h.connection.sendall(resp)

        down = h.connection
        h.close_connection = True             # this socket is ours now

        # Hand the new client what the last one saw, before anything live.
        # This is what puts scrollback back on a phone, where the tab that
        # held it is long gone.
        name = _term_arg(h.path) if upgrade else ""
        if name:
            old = _modes_prefix(name) + _replay_take(name)
            if old:
                try:
                    down.sendall(old)
                except OSError:
                    pass
        # The 5s was for connecting. Left in place it becomes an IDLE
        # timeout: a terminal sitting quietly for five seconds looked like a
        # dead upstream, the relay tore the connection down, and the page
        # said "disconnected" over a blank screen. A relayed connection has
        # no idle limit — that is the whole point of a terminal.
        up.settimeout(None)
        down.settimeout(None)
        def pump(src, dst, keep=""):
            # keep names the session when this is the direction carrying
            # ttyd's output; the other direction is keystrokes and is not
            # worth remembering.
            tail = b""
            try:
                while True:
                    b = src.recv(65536)
                    if not b:
                        break
                    dst.sendall(b)
                    if keep:
                        frames, tail = _ws_frames(tail + b)
                        _replay_keep(keep, frames)
                        if len(tail) > 1 << 20:
                            tail = b""        # desynchronised; start over
            except OSError:
                pass
            finally:
                for sock in (src, dst):
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
        t = threading.Thread(target=pump, args=(down, up), daemon=True)
        t.start()
        pump(up, down, name)
        t.join(timeout=1)
    finally:
        try:
            up.close()
        except OSError:
            pass
    return True

# ------------------------------------------------------------- who is this
# tailscaled's serve proxy injects the caller's identity and overwrites any
# copy the client sent -- verified here, not assumed: a request carrying
# "Tailscale-User-Login: mallory@example.com" arrives with the real login.
# That makes the header safe to authenticate on, but only because nothing
# else can reach roost: it listens on a private Unix socket, so a request
# either came through serve or came from this account (which already has the
# machine). A TCP port -- even on 127.0.0.1 -- would let any local process,
# or any Windows process under WSL2, set its own header.
#
# allow_logins in config.json lists who may in. Empty refuses to start
# unless "allow_anyone" says otherwise. There is deliberately no exemption for a missing header: a
# tagged device gets no identity from serve, and should be refused rather
# than mistaken for a local process.

ALLOW_LOGINS = [x.strip().lower() for x in CFG.get("allow_logins", []) if x.strip()]
if not ALLOW_LOGINS:
    # Open to every tailnet peer means a shell for every tailnet peer. That
    # has to be asked for in so many words, not reached by leaving a list
    # empty.
    if not CFG.get("allow_anyone"):
        raise SystemExit("config.json: allow_logins is empty. Put your tailnet "
                         "login in it (or set \"allow_anyone\": true to serve "
                         "every tailnet peer a shell).")

def caller_login(headers):
    # Exactly one. serve overwrites a client's copy today; if that ever
    # changed to appending, taking the first would take the forged one.
    vals = headers.get_all("Tailscale-User-Login") or []
    return vals[0].strip().lower() if len(vals) == 1 else ""

def allowed(headers):
    return (not ALLOW_LOGINS) or caller_login(headers) in ALLOW_LOGINS

def req_host(headers):
    """The host the browser addressed. Through a unix: serve target, Host is
    always "localhost"; serve puts the real one in X-Forwarded-Host, replacing
    any copy the client sent. Only serve and this account can reach the
    socket, so the header is as trustworthy as the login next to it."""
    fwd = headers.get_all("X-Forwarded-Host") or []
    if len(fwd) == 1:
        return fwd[0].strip()
    if fwd:
        return ""                         # ambiguous: matches nothing
    return (headers.get("Host") or "").strip()

def same_site(headers):
    """False when another site caused the browser to make this request.

    Identity alone does not settle authorisation here. tailscaled stamps the
    caller's login on every request that reaches serve, including one that
    some page on the internet told the browser to send — so a site you merely
    visit could drive this dashboard as you: restart a session, or type into
    one through /api/type. The login header says who; it cannot say who
    asked.

    Browsers send Sec-Fetch-Site on every request and Origin on any
    cross-origin POST, and neither can be set by page script. Absent both, it
    is not a browser — curl, or something local — and those already have the
    machine."""
    site = (headers.get("Sec-Fetch-Site") or "").lower()
    # "same-site" is not enough: every *.ts.net machine of the tailnet, and
    # every other port on this one, is same-site.
    if site and site not in ("same-origin", "none"):
        return False
    origin = headers.get("Origin") or ""
    if origin:
        from urllib.parse import urlparse
        if urlparse(origin).netloc != req_host(headers):
            return False
    elif (headers.get("Upgrade") or "").lower() == "websocket":
        # A websocket is not covered by CORS, and a handshake carries no
        # Sec-Fetch-Site in every browser; what every browser does send is
        # Origin. One without it is not a browser, and gets no terminal.
        return False
    return True

# The pages a browser may be sent to from somewhere else. Only as a visit --
# a top-level navigation, the browser's own word for the address bar's
# content changing -- and only these: the shells of the pages, which cost
# little and fetch what they show from this origin afterwards. Not a
# transcript, a status, an icon or the terminal's stream: those are what
# another site's page could spend this server on, or open a shell with.
#
# It was the dashboard alone, and that was not enough: a phone's browser
# reported the dashboard's own Open -- window.open on a card -- as coming
# from another site, and every session answered "cross-site request
# refused" on a phone while a laptop went straight in.
VISIT_PAGES = ("/", "/index.html", "/t", "/file", "/codex", "/logs", "/terminals")


def page_visit(headers, path):
    if (headers.get("Sec-Fetch-Mode") or "").lower() != "navigate":
        return False
    # A frame navigates too; a visit is the document itself. Browsers that
    # send no Sec-Fetch-Dest are taken at their word on the mode.
    if (headers.get("Sec-Fetch-Dest") or "document").lower() != "document":
        return False
    return path.split("?", 1)[0] in VISIT_PAGES


REFUSED_LOG = Path.home() / ".roost" / "refused.jsonl"


def refused_log(headers, path, let=False):
    """One line for each request turned away as cross-site, and for each
    visit let in from elsewhere: what was asked for and what the browser
    said of it. Without it "it stopped working on my phone" could not be
    looked into at all -- nothing recorded which request the phone had
    made. The path only, never its query."""
    try:
        REFUSED_LOG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if REFUSED_LOG.exists() and REFUSED_LOG.stat().st_size > (1 << 20):
            REFUSED_LOG.replace(REFUSED_LOG.with_suffix(".jsonl.old"))
        fd = os.open(REFUSED_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(json.dumps({
                "t": round(time.time()), "path": path.split("?", 1)[0][:120],
                "let": bool(let), "user": (headers.get("Sec-Fetch-User") or "")[:6],
                "site": (headers.get("Sec-Fetch-Site") or "")[:20],
                "mode": (headers.get("Sec-Fetch-Mode") or "")[:20],
                "dest": (headers.get("Sec-Fetch-Dest") or "")[:20],
                "agent": (headers.get("User-Agent") or "")[:120]}) + "\n")
    except OSError:
        pass


# Host names a request may be addressed to. Without this, DNS rebinding makes
# a page on some other site same-origin with 127.0.0.1:<port> -- Origin and
# Host then agree on the attacker's name, and a browser on this machine will
# happily add a Tailscale-User-Login header of the page's choosing, since
# nothing but serve stands between it and the loopback port. A page cannot
# make the browser send a Host it does not own, so naming the good ones is
# enough: loopback (for curl and the scripts here), the tailnet's *.ts.net
# names serve forwards, and anything listed under "hosts" in config.json.
ALLOW_HOSTS = {h.strip().lower() for h in CFG.get("hosts", []) if h.strip()}

def good_host(headers):
    host = req_host(headers).lower()
    m = _re.fullmatch(r"(\[::1\]|[a-z0-9.-]+)(?::\d{1,5})?", host)
    if not m:
        return False
    name = m.group(1)
    return (name in ("127.0.0.1", "localhost", "[::1]")
            or name.endswith(".ts.net") or name in ALLOW_HOSTS)

DENIED = """<!doctype html><meta charset="utf-8">
<title>not for this account</title>
<style>body{margin:0;padding:2rem;background:#151515;color:#f0efec;
font:15px/1.6 system-ui,"Segoe UI",Roboto,sans-serif}code{background:
rgba(255,255,255,.08);border-radius:4px;padding:.1rem .35rem}</style>
<p><strong>This dashboard is limited to one Tailscale account.</strong></p>
<p>You are signed in as <code>__WHO__</code>.</p>
<p style="color:#898781">The check is on the Tailscale login of the device
you are connecting from, so it follows the account rather than the machine.
Sign in to Tailscale as the owning account and reload.</p>
"""

# ------------------------------------------------------------ github links
# A path that resolves locally often also exists on GitHub, and the useful
# link is to the exact revision the document is talking about. That is
# derivable rather than guessable: the repo containing the file knows its
# own remote and its own HEAD.
#
# The one thing that cannot be derived is whether that commit was ever
# pushed. An unpushed sha produces a link that looks authoritative and 404s,
# so a commit that is not on a remote branch gets no GitHub link at all.

_GIT_CACHE = {}

# A repository's own .git/config is not ours to trust: it can name commands
# that git runs during ordinary read-only work -- an fsmonitor, a clean
# filter during `git status`, a gpg program during `git log` on a signed
# commit. roost runs git in whatever folder you hover, so a checkout that
# arrived with a hostile .git (an unpacked tarball, say) would run code on a
# mouse-over. Every such key with a fixed name is pinned on the command line,
# which beats repository config, include.path and includeIf alike. Filters
# have names the repository chooses, so those are listed first (reading
# config runs nothing) and each one is blanked -- git treats an empty filter
# as none.
_GIT_PINNED = [
    "core.fsmonitor=false", "core.hooksPath=/dev/null", "core.sshCommand=",
    "core.askPass=", "core.editor=false", "core.pager=cat",
    "core.alternateRefsCommand=", "core.attributesFile=/dev/null",
    "log.showSignature=false", "gpg.program=false", "gpg.ssh.program=false",
    "gpg.x509.program=false", "diff.external=", "credential.helper=",
    "sequence.editor=false", "protocol.allow=never",
    "uploadpack.packObjectsHook=", "status.submoduleSummary=false",
    "mailmap.file=/dev/null", "mailmap.blob=",
]
_GIT_ENV = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
                GIT_ALLOW_PROTOCOL="", GIT_ASKPASS="", SSH_ASKPASS="",
                GIT_EXTERNAL_DIFF="", GIT_PAGER="cat", GIT_ATTR_NOSYSTEM="1",
                GIT_OPTIONAL_LOCKS="0")
_SAFE_CACHE = {}

def _run_git(argv, cwd, timeout):
    """(rc, stdout). git in its own process group, and the whole group
    killed on timeout: a helper git spawned would otherwise outlive it."""
    import signal as _sig
    try:
        p = subprocess.Popen(argv, cwd=str(cwd), env=_GIT_ENV,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True,
                             start_new_session=True)
    except OSError:
        return 1, ""
    try:
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, out.strip()
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, _sig.SIGKILL)
        except OSError:
            pass
        p.communicate()
        return 124, ""

def _git_safe_args(cwd):
    """The -c list for one repository, or None if its config cannot be read
    promptly. Cached: a hover runs a dozen git commands, and a config that
    hangs (an include pointing at a FIFO) must cost one timeout, not twelve."""
    key = str(cwd)
    now = time.time()
    hit = _SAFE_CACHE.get(key)
    if hit and hit[0] > now:
        return hit[1]
    args = []
    for kv in _GIT_PINNED:
        args += ["-c", kv]
    rc, out = _run_git(["git", "-c", "core.fsmonitor=false", "config",
                        "--name-only", "--get-regexp",
                        r"^filter\..*\.(clean|smudge|process)$"], cwd, 2)
    if rc not in (0, 1):                 # 1: no filters defined
        args = None
    else:
        for k in out.split():
            args += ["-c", k + "="]
    if len(_SAFE_CACHE) > 2000:
        _SAFE_CACHE.clear()
    _SAFE_CACHE[key] = (now + 30.0, args)
    return args

def _git(args, cwd, timeout=4):
    safe = _git_safe_args(cwd)
    if safe is None:
        return ""
    rc, out = _run_git(["git"] + safe + args, cwd, timeout)
    return out if rc == 0 else ""

def _gh_slug(remote):
    """github.com owner/repo out of either remote form, or ""."""
    r = remote.strip()
    if r.startswith("git@github.com:"):
        r = r[len("git@github.com:"):]
    elif r.startswith(("https://github.com/", "http://github.com/",
                       "ssh://git@github.com/")):
        r = r.split("github.com/", 1)[1]
    else:
        return ""
    if r.endswith(".git"):
        r = r[:-4]
    return r.strip("/") if r.count("/") == 1 else ""

def _pushed_sha(d, head):
    """A commit GitHub actually has: HEAD if it is on a remote branch, else
    the merge base with the remote's default branch — the newest ancestor
    that was pushed. Returns (sha, exact)."""
    if _git(["branch", "-r", "--contains", head], d, timeout=8):
        return head, True
    ref = _git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], d)
    cands = [ref] if ref else []
    cands += ["origin/main", "origin/master"]
    for c in cands:
        if not c:
            continue
        mb = _git(["merge-base", "HEAD", c], d)
        if mb:
            return mb, False
    return "", False

def git_repo(path):
    """(slug, sha, root, exact) for the repo holding `path`, when it is on
    GitHub. `exact` is False when the local HEAD is unpushed and the link
    points at the last commit the remote has. Cached per directory."""
    d = str(path if path.is_dir() else path.parent)
    if d in _GIT_CACHE:
        return _GIT_CACHE[d]
    out = (None, None, None, False)
    root = _git(["rev-parse", "--show-toplevel"], d)
    if root:
        slug = _gh_slug(_git(["remote", "get-url", "origin"], d))
        head = _git(["rev-parse", "HEAD"], d)
        if slug and head:
            sha, exact = _pushed_sha(d, head)
            if sha:
                out = (slug, sha, Path(root), exact)
    if len(_GIT_CACHE) > 500:
        _GIT_CACHE.clear()
    _GIT_CACHE[d] = out
    return out

def github_url(abspath):
    """(url, exact) for a local file on GitHub, or ("", False)."""
    f = Path(abspath)
    slug, sha, root, exact = git_repo(f)
    if not slug:
        return "", False
    try:
        rel = f.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return "", False
    kind = "tree" if f.is_dir() else "blob"
    tail = "" if rel.as_posix() == "." else "/" + rel.as_posix()
    return "https://github.com/%s/%s/%s%s" % (slug, kind, sha, tail), exact

# ------------------------------------------------------------- local files
# Transcripts are full of paths — receipts, JSON evidence, generated docs —
# and on a phone they are unreachable text. These serve them read-only.
#
# Everything is resolved and then checked to be under $HOME, after symlinks,
# so a path in a transcript cannot walk out of it. Nothing is served as HTML:
# an HTML file from this origin could script the dashboard, so anything that
# is not an image or a PDF goes out as text/plain with nosniff.

FILE_MAX = 25 * 1024 * 1024          # full read; bigger files are previewed

def _size_of(n):
    for unit, div in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= div:
            return "%.1f %s" % (n / div, unit)
    return "%d B" % n
FILE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".pdf": "application/pdf",
}

# Everything served or browsed lives under these roots. Not $HOME: that also
# holds ~/.ssh, ~/.claude and the shell history, and none of that is what a
# transcript link is for. /tmp is here because the agents write their working
# documents there -- a handoff a transcript points at is usually in /tmp.
#
# /tmp is shared ground, though: it has the sticky bit and root's systemd
# private directories sit in it. So under a sticky root a file must also be
# owned by the user running this, which excludes those without a blocklist to
# maintain.
# Secrets are not documents. The viewer refuses these wherever they live, so
# that widening the roots -- home is one of them now -- cannot turn a file
# browser into a way to read a private key over HTTPS. Refused, not hidden
# from listings only: the check is in the containment function every route
# goes through.
_DENY_DIRS = {".ssh", ".gnupg", ".aws", ".config", ".kube", ".docker",
              ".password-store", ".cache", ".npm", ".nv", ".azure",
              ".terraform.d", "keyrings", "pki", ".mozilla", "session-env",
              "shell-snapshots", "shell_snapshots", ".gemini",
              ".grok", ".cursor", ".copilot", ".m2", ".gradle", ".cargo",
              ".vscode-server", ".local"}
_DENY_NAMES = {".credentials.json", ".netrc", ".npmrc", ".git-credentials",
               ".claude.json", ".pypirc", ".dockercfg", ".env", ".pgpass",
               ".vault-token", "credentials", "credentials.toml",
               ".gitconfig", ".envrc", ".boto", ".s3cfg", ".zhistory",
               ".histfile", ".lesshst", ".viminfo", "terraform.tfstate",
               "terraform.tfstate.backup", ".my.cnf",
               ".htpasswd", "kubeconfig"}
_DENY_SUFFIX = (".pem", ".key", ".p12", ".pfx", ".keystore", ".ppk",
                ".tfvars", ".kdbx", ".jks", ".p8", ".age", ".gpg", ".asc")
_DENY_STEMS = ("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")

def denied(path):
    """True for anything that is a credential rather than a document."""
    try:
        # A second name for a file says nothing about what the file is: a
        # hardlink in /tmp to ~/.ssh/id_rsa passes every name test below.
        if path.is_file() and path.stat().st_nlink > 1:
            return True
    except OSError:
        return True
    name = path.name
    if name in _DENY_NAMES or name.endswith(_DENY_SUFFIX) \
       or name.startswith(_DENY_STEMS) or name.endswith("_history") \
       or name.startswith((".env.", ".claude.json")):
        return True
    # codex keeps its login next to its transcripts, so the directory itself
    # stays readable and only the token file is refused.
    if name in ("auth.json", "config.toml") and ".codex" in path.parts:
        return True
    return any(part in _DENY_DIRS for part in path.parts)

def _session_dirs():
    """Every session's own folder, labelled by session.

    A path is easiest to read against the session it belongs to, so each
    session's folder is a place the viewer can start from -- and, because
    the innermost root wins below, the tree stops there rather than at ~/src.
    Terminal-only sessions are not in config.json, so their folder comes from
    the "cd" in the definition that starts them."""
    out = {}
    for name, d in FOLDERS.items():
        try:
            p = _xpath(d).resolve()
            if p.is_dir():
                # Configured sessions are named without the machine postfix
                # the cards carry; a terminal definition's stem already has it.
                out.setdefault(str(p), name + SUFFIX)
        except (OSError, ValueError, RuntimeError):
            pass
    try:
        for f in sorted((Path.home() / ".dtach").glob("*.cmd")):
            # The leading cd only, and only somewhere under home or src_dir:
            # "cd /" would otherwise make the whole filesystem a root --
            # /proc/<pid>/environ included.
            m = _re.match(r"(?:\s*export\s+\S+;)*\s*cd\s+(\S+)", _read_small(f))
            if not m:
                continue
            try:
                p = _xpath(m.group(1)).resolve()
            except (OSError, ValueError, RuntimeError):
                continue
            home = Path.home().resolve()
            if p in (home, Path("/")) or not any(
                    p.is_relative_to(b) for b in (home, SRC.resolve())):
                continue
            if p.is_dir():
                out.setdefault(str(p), f.stem)   # already the card's name
    except OSError:
        pass
    return out

ROOT_LABEL = {}

def _roots():
    want = CFG.get("file_roots") or [str(SRC), "/tmp"]
    # Home last, so it is the fallback rather than the default: everything
    # under it that matters has a nearer root above. And roost's own folder
    # for what you paste in -- a picture you cannot open again is not much
    # of a paste.
    want = list(want) + [str(Path.home() / ".roost" / "pasted"), str(Path.home())]
    sessions = _session_dirs()
    out, seen = [], set()
    # Sessions first in the picker: they are what a path is usually about.
    for r in list(sessions) + want:
        try:
            d = _xpath(r).resolve()
            if not d.is_dir() or str(d) in seen:
                continue
            seen.add(str(d))
            out.append((d, bool(d.stat().st_mode & 0o1000)))   # sticky?
            if r in sessions:
                ROOT_LABEL[str(d)] = "@" + sessions[r]
        except OSError:
            pass
    return out

FILE_ROOTS = _roots()
FILE_ROOT = FILE_ROOTS[0][0] if FILE_ROOTS else Path.home()
_UID = os.getuid()

def root_of(path):
    """(root, owner_only) containing `path`, or (None, False).

    The innermost root wins, not the first one listed: a file inside a
    session's folder belongs to that session, and reading its path against
    ~/src instead would be reading it against the wrong thing."""
    # By the paths' text, not `d in path.parents`: that builds a path object
    # for every folder above `path`, for every root -- a third of a million
    # of them to turn the file names in one screenful of a conversation into
    # links, 1.6 of the 1.7 seconds a page's first fetch cost. Every page
    # makes that fetch after a restart, and those seconds were the minute
    # after one. The same question: equal, or `d` followed by a slash is
    # where `path` begins. Both are resolved, so neither has a "..", a
    # doubled or a trailing slash to make text and meaning differ -- but for
    # a path that starts "//", which POSIX keeps apart from "/" and is under
    # no root here.
    s = str(path)
    if s.startswith("//"):
        return None, False
    best, sticky_of, blen = None, False, -1
    for d, sticky in FILE_ROOTS:
        ds = str(d)
        n = len(ds)
        if s == ds or (s.startswith(ds) and (ds.endswith("/") or s[n:n + 1] == "/")):
            if n > blen:
                best, sticky_of, blen = d, sticky, n
    return best, sticky_of

def _under_root(path):
    """Resolve through symlinks, confirm it is under a root, and on shared
    ground confirm it is ours."""
    try:
        f = _xpath(path)
        if not f.is_absolute():
            return None
        f = f.resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    root, owner_only = root_of(f)
    if root is None or denied(f):
        return None
    # The root itself is exempt from the owner test: /tmp belongs to root and
    # always will, so requiring ours would mean the one folder you can never
    # open is the root you were offered. What is IN it is still checked.
    if owner_only and f != root:
        try:
            if f.stat().st_uid != _UID:
                return None
        except OSError:
            return None
    return f

def safe_file(path):
    """A readable file under the root, or None."""
    f = _under_root(path)
    try:
        return f if (f is not None and f.is_file()) else None
    except OSError:
        return None

def safe_dir(path):
    """A readable directory under the root, or None."""
    f = _under_root(path)
    try:
        return f if (f is not None and f.is_dir()) else None
    except OSError:
        return None

def file_ref(target, base):
    """A transcript path -> the URL that serves it, or "" if it is not one.

    `base` is the session's cwd, which is what the relative paths in a
    transcript are relative to."""
    t = (target or "").strip()
    if not t or t.startswith(("http://", "https://", "#", "mailto:")):
        return ""
    t = t.split("#", 1)[0]
    cand = _xpath(t)
    if not cand.is_absolute():
        if not base:
            return ""
        cand = Path(base) / t
    f = safe_file(cand) or safe_dir(cand)
    return ("file?path=" + _url_q(str(f))) if f else ""

def ref_and_path(target, base):
    """(url, resolved path) for something a transcript names, or (None, None)."""
    t = (target or "").strip()
    if not t or t.startswith(("http://", "https://", "#", "mailto:")):
        return None, None
    t = t.split("#", 1)[0]
    cand = _xpath(t)
    if not cand.is_absolute():
        if not base:
            return None, None
        cand = Path(base) / t
    f = safe_file(cand) or safe_dir(cand)
    if f is None and base and "/" in t and not _xpath(t).is_absolute():
        # A document often names a path relative to the checkout it describes
        # rather than to itself: CURRENT-STATE.md says
        # spec/reviews/handoff/09-…md, which lives under its work/app2. Look a
        # couple of levels down for it. Bounded by directory count, not file
        # count, and the answer is cached.
        f = _find_below(Path(base), t)
    return ("file?path=" + _url_q(str(f)), str(f)) if f else (None, None)

# The descent is the expensive part of resolving a path, and it runs for
# every token that does not resolve directly. On a big transcript that is
# thousands of tokens, each walking the tree again: the notes history took
# 46 seconds to render and the conversation view timed out entirely.
#
# Two things fix it. The directory list per base is computed once instead of
# per token, and a base that keeps missing stops being descended into at all
# -- if forty tokens in a row were not found below it, the forty-first will
# not be either, and a transcript full of prose reads like paths.
_BELOW_DIRS = {}
_BELOW_MISS = {}
_BELOW_GIVE_UP = 40

def _below_dirs(base, levels=2, fanout=60):
    key = str(base)
    if key in _BELOW_DIRS:
        return _BELOW_DIRS[key]
    dirs, frontier = [], [base]
    for _ in range(levels):
        nxt = []
        for d in frontier:
            try:
                kids = [x for x in d.iterdir() if x.is_dir()][:fanout]
            except OSError:
                continue
            dirs.extend(kids)
            nxt.extend(kids)
        frontier = nxt[:fanout]
    if len(_BELOW_DIRS) > 200:
        _BELOW_DIRS.clear()
    _BELOW_DIRS[key] = dirs[:fanout * 2]
    return _BELOW_DIRS[key]

def _find_below(base, rel):
    """The first place `rel` exists below `base`, or None."""
    key = str(base)
    if _BELOW_MISS.get(key, 0) >= _BELOW_GIVE_UP:
        return None
    for k in _below_dirs(base):
        hit = safe_file(k / rel) or safe_dir(k / rel)
        if hit is not None:
            _BELOW_MISS[key] = 0
            return hit
    _BELOW_MISS[key] = _BELOW_MISS.get(key, 0) + 1
    return None

def _url_q(v):
    from urllib.parse import quote
    return quote(v, safe="")

# A framed page fills the pane: it is a whole document, not a block inside
# one, so the reading measure does not apply to it.
_HTML_VIEW_CSS = """
  main { padding: 0; }
  main > iframe.page { display: block; width: 100%; max-width: none;
                       margin: 0; border: 0; height: 100%;
                       min-height: calc(100vh - 3.2rem); background: #fff; }
"""

_MD_VIEW_CSS = """
  /* A page from a paper, not a control panel.
   *
   * Three things were making these documents hard to read: the line ran the
   * whole width of the window, which at 1600px is twice what the eye tracks
   * comfortably; the UI's sans at UI sizes gave every heading and every
   * **bold** run the loudness of a button; and the spacing was set for a
   * dense list, not for prose.
   *
   * So: one column of about 70 characters, centred; Computer Modern for the
   * text, which is the font LaTeX sets papers in and -- because KaTeX ships
   * it and roost now carries KaTeX -- is already on disk here, so the prose
   * and the maths in it are finally the same typeface; and the vertical
   * rhythm opened up. Code, tables and formulas keep their own width,
   * because wrapping those to a reading measure helps nobody.
   */
  main { font: .95rem/1.68 var(--c-read); color: var(--c-read-ink);
         font-weight: 350; letter-spacing: .002em;
         -webkit-font-smoothing: antialiased;
         -moz-osx-font-smoothing: grayscale;
         padding-top: 1.3rem; }
  main > * { max-width: var(--c-measure); margin-inline: auto; }
  /* A wider column: still a measure, but one that suits a document of
     tables and paths rather than of sentences. */
  body.mid main > * { max-width: var(--c-measure-wide); }
  /* Full width: the same typography, no measure at all. For a table that
     does not fit, or a screen you would rather fill than centre. */
  body.wide main > * { max-width: none; margin-inline: 0; }
  /* One ceiling, and the toolbar sets it. Code, tables and formulas used to
     carry a fixed 62rem of their own, so "reader" gave a 37rem column of
     prose beside a 62rem table -- wider, in fact, than the middle setting
     the toolbar offered. Every block obeys the chosen width now, and
     anything that still cannot fit scrolls inside its own box. */
  main > h1, main > h2, main > h3, main > h4 {
      font-weight: 600; line-height: 1.28; margin: 1.6rem auto .45rem;
      color: #f0eeea; }
  main > h1 { font-size: 1.32rem; margin-top: .3rem; }
  main > h2 { font-size: 1.1rem; }
  main > h3 { font-size: 1rem; }
  main > h4 { font-size: 1rem; color: var(--c-muted); }
  main p, main ul, main ol, main blockquote { margin: .7rem auto; }
  main ul, main ol { padding-left: 1.4rem; }
  main li { margin: .3rem 0; }
  main li > ul, main li > ol { margin: .3rem 0; }
  /* One step up from the text, not three. At 700 on a dark screen every
     emphasised phrase became the loudest thing on the page. */
  main strong, main b { font-weight: 600; color: #f0eeea; }
  main em, main i { font-style: italic; }
  main code { background: rgba(255,255,255,.06); border-radius: 3px;
              padding: .04rem .28rem; font: .84em/1.4 var(--c-mono);
              color: #d8d5cf; }
  main pre.code { background: var(--c-deep); border: 1px solid var(--c-line);
                  border-radius: 8px; padding: .6rem .7rem; overflow-x: auto;
                  white-space: pre; font: 12.5px/1.55 var(--c-mono); }
  main pre.code code { background: none; padding: 0; font-size: 1em; }
  main blockquote { border-left: 2px solid var(--c-line-strong);
                    padding-left: .9rem; color: var(--c-muted);
                    font-style: italic; }
  main hr { border: 0; border-top: 1px solid var(--c-line); margin: 1.6rem auto; }
  main table { font-size: .9rem; }
  .math, .imath { font: 13px/1.5 var(--c-mono); }
  span.math { display: block; }
  /* Only as wide as the formula. A full-width band for a six-character
     inequality reads as a section break rather than as one line of maths;
     fit-content sizes the box to what is in it, and the cap plus the scroll
     handle a formula wider than the column. */
  .math { display: block; width: fit-content; max-width: 100%;
          white-space: pre-wrap; overflow-x: auto;
          background: var(--c-deep); border: 1px solid var(--c-line);
          border-radius: 8px; margin: .55rem 0; padding: .5rem .6rem; }
  /* KaTeX centres display maths. In a document of left-aligned prose that
     leaves each formula stranded in the middle of a wide line, disconnected
     from the sentence that introduces it, so it is set flush left like
     everything else. The outer .math box keeps the horizontal scroll for a
     formula wider than the column. */
  .math .katex-display,
  .math .katex-display > .katex { text-align: left; }
  .math .katex-display { margin: 0; }
  /* Source shown because the typesetter never arrived, not because the
     document meant it that way. */
  .noks { border-color: var(--c-clay) !important; opacity: .85; }
  /* A long URL wraps rather than running out of the column. anywhere, not
     break-word: a URL has no spaces to break at, so break-word never fires
     and the line simply overflowed the measure. */
  main, main p, main li { overflow-wrap: anywhere; }
  /* Not in a table cell, though: there anywhere lets the table shrink a
     column below its longest word, and a header came out "stag" over "e".
     So does break-word, in Chrome's table layout. A cell wraps at spaces
     only; a string with none scrolls in the table's own box. */
  main td, main th { overflow-wrap: normal; }
  main a .u { color: var(--c-muted); font-size: .84em; overflow-wrap: anywhere; }
  /* A link whose address is on the hover rather than on the page says so
     with a dotted underline; the button beside it copies the address. */
  a.named { text-decoration: none; border-bottom: 1px dotted currentColor; }
  .linkhost { opacity: .6; font-size: .85em; }

  /* Copy the link, because selecting a URL that wraps over three lines with a
     thumb is not a thing anybody manages. Click copies the address; hold
     shift and it copies the path or URL as written instead. */
  .cp { font: inherit; font-size: .8em; line-height: 1; cursor: pointer;
        vertical-align: baseline; margin-left: .25em; padding: .1em .3em;
        color: var(--c-muted); background: none;
        border: 1px solid var(--c-line); border-radius: 5px;
        -webkit-tap-highlight-color: transparent; }
  .cp:hover { color: var(--c-text); border-color: var(--c-line-strong); }
  .cp.done { color: #89d185; border-color: #89d185; }

  main a.pathref .u { display: block; }
  main a.gh { display: block; color: var(--c-accent); font-size: .84em;
             word-break: break-all; opacity: .85; }
"""


def _crumbs(d):
    """Root-relative breadcrumbs. There is no link above the root because
    there is nothing above it to see."""
    root = root_of(d)[0] or FILE_ROOT
    parts, cur = [], d
    while True:
        parts.append(cur)
        if cur == root:
            break
        cur = cur.parent
        if cur == cur.parent:              # walked out; should not happen
            break
    out = []
    for x in reversed(parts):
        name = str(x) if x == root else x.name
        out.append('<a href="file?path=%s">%s</a>' % (_url_q(str(x)),
                                                      _html.escape(name)))
    return '<span class="sep">/</span>'.join(out)


def _root_name(d):
    """What the picker calls a root: the session it belongs to, if any."""
    lab = ROOT_LABEL.get(str(d))
    short = str(d).replace(str(Path.home()), "~")
    return ("%s · %s" % (lab, short)) if lab else short

def _roots_options(sel):
    """The location picker: the roots this server will serve from."""
    return "".join(
        '<option value="%s"%s>%s</option>'
        % (_html.escape(str(r), quote=True),
           " selected" if str(r) == str(sel) else "",
           _html.escape(_root_name(r)))
        for r, _ in FILE_ROOTS)

def _page_common(page, here, heredir):
    return (page.replace("__ROOTS__", _roots_options(root_of(Path(heredir))[0]))
                .replace("__HOMEDIR__", _js(str(Path.home())))
                .replace("__SESSION__", _js(doc_sessions(here)))
                .replace("__HEREDIR__", _js(str(heredir)))
                .replace("__HERE__", _js(str(here))))

# When a folder is sorted by time, the time that matters is the newest thing
# inside it -- a folder whose name has not changed since it was created is
# still where today's work is. That is a recursive walk, so it is bounded and
# cached: a budget shared across one request, and a short-lived answer per
# folder. Over budget the walk stops and reports the newest it has seen,
# which is an approximation of the sort order and never of the content.
_MT_CACHE = {}
_MT_TTL = 60.0
_MT_REQ_BUDGET = 20000        # scandir entries one request may look at

def newest_mtime(d, budget=None):
    """The newest modification time anywhere under `d`, itself included."""
    key = str(d)
    now = time.time()
    hit = _MT_CACHE.get(key)
    if hit and hit[0] > now:
        return hit[1]
    if budget is None:
        budget = [_MT_REQ_BUDGET]
    try:
        best = d.stat().st_mtime
    except OSError:
        return 0.0
    stack = [key]
    while stack and budget[0] > 0:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    budget[0] -= 1
                    if budget[0] <= 0:
                        break
                    try:
                        # Never follow a symlink: a link back up the tree is
                        # an endless walk, and a link's own time is its own.
                        st = e.stat(follow_symlinks=False)
                        if st.st_mtime > best:
                            best = st.st_mtime
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                    except OSError:
                        continue
        except OSError:
            continue
    if len(_MT_CACHE) > 4000:
        _MT_CACHE.clear()
    _MT_CACHE[key] = (now + _MT_TTL, best)
    return best

def entry_times(entries):
    """(name -> mtime) for a listing, folders reported recursively.

    The budget is shared out rather than spent in order: one enormous folder
    at the top of the list would otherwise consume all of it and leave every
    folder below it reporting only its own timestamp."""
    dirs = 0
    for x in entries:
        try:
            dirs += 1 if x.is_dir() else 0
        except OSError:
            pass
    per, left = max(400, _MT_REQ_BUDGET // max(1, dirs)), _MT_REQ_BUDGET
    out = {}
    # Spend the budget on the folders that changed most recently first. A
    # folder's own timestamp moves whenever a file is added or removed in it,
    # so it is a decent guess at where today's work is -- and the whole point
    # of this sort is to get the top of the list right.
    def own(x):
        try:
            return x.stat().st_mtime
        except OSError:
            return 0.0
    for x in sorted(entries, key=own, reverse=True):
        try:
            if not x.is_dir():
                out[x.name] = x.stat().st_mtime
                continue
            b = [min(per, max(0, left))]
            had = b[0]
            out[x.name] = newest_mtime(x, b)
            left -= had - b[0]              # only a cache miss costs anything
        except OSError:
            out[x.name] = 0.0
    return out

# Which repository a path belongs to, for the hover box. Cached because a
# listing asks the same question about every row, and the answer is a walk
# up the tree.
_GITDIR_CACHE = {}
_GITDIR_TTL = 120.0

def git_root(d):
    """The nearest ancestor holding a .git, or None."""
    key = str(d)
    now = time.time()
    hit = _GITDIR_CACHE.get(key)
    if hit and hit[0] > now:
        return hit[1]
    cur, found = d, None
    while True:
        try:
            # A worktree's .git is a FILE pointing at the real gitdir, so both
            # shapes count -- but an empty .git directory does not. There is
            # one of those sitting in /tmp, left by something, and taking it
            # at face value made every worktree under /tmp report /tmp as its
            # repository.
            marker = cur / ".git"
            if marker.is_file() or (marker.is_dir() and (marker / "HEAD").exists()):
                found = cur
                break
        except OSError:
            break
        if cur.parent == cur:
            break
        cur = cur.parent
    if len(_GITDIR_CACHE) > 4000:
        _GITDIR_CACHE.clear()
    _GITDIR_CACHE[key] = (now + _GITDIR_TTL, found)
    return found

# Which branch is out, and whether this checkout is the repository's own
# working tree or one of its linked worktrees. Read off the files rather
# than by running git: a listing asks about every row, and a subprocess per
# row is a listing that takes seconds.
_GITINFO_CACHE = {}
_GITINFO_TTL = 20.0

def _head_branch(gitdir):
    t = _read_small(gitdir / "HEAD").strip()
    if not t:
        return ""
    if t.startswith("ref:"):
        ref = t[4:].strip()
        return ref.split("refs/heads/", 1)[-1] if "refs/heads/" in ref else ref
    return (t[:12] + " (detached)") if t else ""

def git_info(root):
    """{branch, wt, main} for a checkout, or {} when it cannot be read."""
    key = str(root)
    now = time.time()
    hit = _GITINFO_CACHE.get(key)
    if hit and hit[0] > now:
        return hit[1]
    out = {}
    marker = root / ".git"
    try:
        if marker.is_file():
            # A linked worktree: .git is a file naming the real gitdir, which
            # lives under the main repository as .git/worktrees/<name>.
            txt = _read_small(marker).strip()
            gd = txt.split("gitdir:", 1)[-1].strip() if txt.startswith("gitdir:") else ""
            if gd:
                g = Path(gd)
                if not g.is_absolute():
                    g = (root / g).resolve()
                main = str(g).split("/.git/worktrees/")[0] \
                    if "/.git/worktrees/" in str(g) else ""
                out = {"branch": _head_branch(g), "wt": "linked", "main": main}
        elif marker.is_dir():
            out = {"branch": _head_branch(marker), "wt": "main", "main": ""}
    except OSError:
        out = {}
    if len(_GITINFO_CACHE) > 2000:
        _GITINFO_CACHE.clear()
    _GITINFO_CACHE[key] = (now + _GITINFO_TTL, out)
    return out

# What state a path is in: still only on this disk, committed here, or on
# the remote. Answered on hover for one path at a time, never for a listing:
# it costs a few subprocesses and the answer is worth waiting 100ms for.
_STATE_CACHE = {}
_STATE_TTL = 15.0

def _git_rc(args, cwd, timeout=4):
    safe = _git_safe_args(cwd)
    if safe is None:
        return 124, ""
    return _run_git(["git"] + safe + args, cwd, timeout)

def git_state(path, isdir):
    """One line about where this path's content exists: nowhere but here,
    in a local commit, or on the remote."""
    key = (str(path), isdir)
    now = time.time()
    hit = _STATE_CACHE.get(key)
    if hit and hit[0] > now:
        return hit[1]
    out = _git_state(path, isdir)
    if len(_STATE_CACHE) > 2000:
        _STATE_CACHE.clear()
    _STATE_CACHE[key] = (now + _STATE_TTL, out)
    return out

def _git_state(path, isdir):
    g = git_root(path if isdir else path.parent)
    if not g:
        return "not in a repository"
    rel = _rel(path, g) or "."
    rc, out = _git_rc(["status", "--porcelain", "--ignore-submodules=all",
                       "--", rel], g)
    if rc == 124:
        return "too slow to check"
    if rc:
        return "unknown"
    lines = [x for x in out.splitlines() if x.strip()]
    if lines:
        if all(x.startswith("??") for x in lines):
            return ("untracked — only on this disk" if not isdir
                    else "%d untracked — only on this disk" % len(lines))
        n = len(lines)
        return ("uncommitted changes" if n == 1 and not isdir
                else "%d files changed or untracked" % n)
    # Nothing to commit. Either it is committed, or git is ignoring it --
    # which for a folder full of preserved work is the answer that matters.
    _, sha = _git_rc(["log", "-1", "--format=%H", "--", rel], g)
    if not sha:
        rc2, _ = _git_rc(["check-ignore", "-q", "--", rel], g)
        if rc2 == 0:
            return "ignored by git — only on this disk"
        return "empty, or nothing git tracks here"
    rc3, up = _git_rc(["rev-parse", "--abbrev-ref", "--symbolic-full-name",
                    "@{upstream}"], g)
    if rc3 or not up:
        return "committed · this branch has no upstream"
    rc4, _ = _git_rc(["merge-base", "--is-ancestor", sha, up], g)
    if rc4 == 124:
        return "committed · push state unknown"
    return ("pushed · on " + up) if rc4 == 0 \
        else "committed here · not pushed"

def _rel(path, base):
    try:
        return str(path.relative_to(base))
    except ValueError:
        return ""

def where(path, isdir):
    """Everything the hover box says about one path: which session's folder
    it is in, and which repository, with the path relative to each."""
    root, _ = root_of(path)
    g = git_root(path if isdir else path.parent)
    info = git_info(g) if g else {}
    return {
        "sess": ROOT_LABEL.get(str(root), "") if root else "",
        "sroot": str(root) if root else "",
        "srel": _rel(path, root) if root else "",
        "git": str(g) if g else "",
        "grel": _rel(path, g) if g else "",
        "branch": info.get("branch", ""),
        "wt": info.get("wt", ""),
        "main": info.get("main", ""),
    }

def _mine(x):
    try:
        return x.lstat().st_uid == _UID
    except OSError:
        return False

def listable(d):
    """The entries of `d` this viewer would actually serve.

    On sticky ground -- /tmp, where everyone writes -- that means ours only:
    listing another user's folder to refuse every file in it is worse than
    not listing it."""
    owner_only = root_of(d)[1]
    return [x for x in d.iterdir()
            if not denied(x) and (not owner_only or _mine(x))]

def dir_body(d):
    """The listing itself, without the page around it, so the viewer can
    swap it in without reloading."""
    try:
        entries = sorted(listable(d),
                         key=lambda x: (not x.is_dir(), x.name.lower()))
    except OSError as e:
        entries, err = [], str(e)
    else:
        err = ""
    rows, LIMIT = [], 2000
    if root_of(d)[0] != d:
        rows.append('<tr><td class="ic">↰</td><td><a href="file?path=%s">..</a>'
                    '</td><td></td><td></td></tr>' % _url_q(str(d.parent)))
    shown = entries[:LIMIT]
    times = entry_times(shown)
    for x in shown:
        try:
            st = x.stat()
            isdir = x.is_dir()
        except OSError:
            continue                       # a broken symlink: skip it
        # A folder shows the newest thing inside it, which is what the
        # by-time order sorts on -- the two must agree or the column
        # contradicts the order it is in.
        mt = times.get(x.name, st.st_mtime)
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(mt))
        rows.append(
            '<tr data-mt="%d" data-dir="%d"><td class="ic">%s</td>'
            '<td><a href="file?path=%s">%s</a></td>'
            '<td class="num">%s</td><td class="when">%s</td></tr>'
            % (int(mt), 1 if isdir else 0,
               "▸" if isdir else "·", _url_q(str(x)),
               _html.escape(x.name) + ("/" if isdir else ""),
               "" if isdir else _size_of(st.st_size), when))
    body = ('<table><tbody>%s</tbody></table>' % "".join(rows)) if rows \
        else '<p class="note">empty</p>'
    if err:
        body = '<p class="note">%s</p>' % _html.escape(err)
    if len(entries) > LIMIT:
        body += '<p class="note">%d more not shown</p>' % (len(entries) - LIMIT)
    return body, len(entries)

def dir_page(d):
    body, n = dir_body(d)
    return (_page_common(FILE_PAGE, d, d)
            .replace("__EXTRA__", _DIR_CSS)
            .replace("__BODY__", body)
            .replace("__NAME__", _html.escape(d.name or str(d)))
            .replace("__SIZE__", "%d items" % n)
            .replace("__PATH__", _crumbs(d))
            .replace("__RAWLABEL__", "browse")
            .replace("__RAW__", "file?path=" + _url_q(str(FILE_ROOT))))

_DIR_CSS = """
  table { width: 100%; }
  td { border: 0; border-bottom: 1px solid var(--c-line); padding: .4rem .5rem;
       white-space: nowrap; }
  td:nth-child(2) { width: 100%; white-space: normal; word-break: break-all; }
  .ic { color: var(--c-muted); width: 1rem; }
  .when { color: var(--c-muted); font-size: .8rem; }
  .num { color: var(--c-muted); font-size: .8rem; }
  header .p a { color: var(--c-muted); }
  header .p .sep { color: var(--c-muted); opacity: .5; margin: 0 .15rem; }
"""

# ------------------------------------------------------------------ markdown
# A small CommonMark subset, rendered here rather than in the browser: the
# transcript is already megabytes of HTML, and shipping a parser plus the raw
# text to a phone to do the same work is the wrong end. Blocks are handled by
# a single line walk, inline spans by one pass of regexes over already-escaped
# text, so nothing here backtracks over the whole document.
#
# Deliberately not supported: reference links, HTML passthrough, nested
# blockquotes, setext headings. Transcripts do not use them, and each one
# costs a pass.

_MD_CODE = _re.compile(r"`([^`]+)`")
_MD_BOLD = _re.compile(r"\*\*(.+?)\*\*|__(.+?)__", _re.S)
_MD_ITAL = _re.compile(r"(?<![\*\w])\*([^\*\n]+)\*(?!\*)|(?<![_\w])_([^_\n]+)_(?!_)")
_MD_STRIKE = _re.compile(r"~~(.+?)~~", _re.S)
# No brackets inside either part: with them, "[a](b" repeated makes every
# opening bracket scan to the end of the line, which is quadratic, and a
# regex holds the GIL -- one crafted README froze every request.
_MD_LINK = _re.compile(r"\[([^\]\[]*)\]\(([^)\s\[]+)(?:\s+\"[^\"]*\")?\)")
# Pictures, as they read once the line is escaped: "![alt](path)", with a
# title allowed after the path, and the <img> tag a README uses to set a width.
_MD_IMG = _re.compile(r"!\[([^\]\[]*)\]\(([^)\s\[]+)(?:\s+&quot;[^)]{0,300}?&quot;)?\)")
_MD_HTMLIMG = _re.compile(r"&lt;img\s+([^<>]{1,2000}?)\s*/?&gt;")
_MD_ATTR = _re.compile(r"([A-Za-z]+)\s*=\s*&quot;(.*?)&quot;")
_MD_PTAG = _re.compile(r"&lt;/?p(?:\s+align=&quot;\w+&quot;)?&gt;")
# Reference links: "[text][label]" or the collapsed "[label][]", against
# definitions gathered from lines like "[label]: https://…". A document that
# cites thirty commits keeps them at the bottom rather than inline, and until
# now every one of those rendered as literal brackets.
_MD_REF = _re.compile(r"\[([^\]\[]+)\]\[([^\]\[]*)\]")
_MD_REFDEF = _re.compile(
    r"^ {0,3}\[([^\]\[]+)\]:\s*<?([^>\s]+)>?(?:\s+[\"'(].*)?\s*$")
_MD_HEAD = _re.compile(r"^(#{1,6})\s+(.*)$")
_MD_ULI = _re.compile(r"^[ \t]*[-*+]\s+(.*)$")
_MD_OLI = _re.compile(r"^[ \t]*(\d+)[.)]\s+(.*)$")
_MD_HR = _re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_MD_ROW = _re.compile(r"^\s*\|?(.+\|.+?)\|?\s*$")
# \( \), $$ $$, and single $ $ -- the last is what everything from pandoc to
# GitHub emits, and roost did not read it, so a document that had gone to the
# trouble of writing real TeX rendered as literal dollars. It is the risky
# delimiter (prose has money in it), so it must look like TeX: a backslash or
# one of _ ^ { } inside, no blank line, no space just inside either dollar.
# Bounded: an unbounded lazy span rescans to the end of the text from every
# unclosed "\(" or "$$", which is quadratic and stalls the whole server.
_MD_IMATH = _re.compile(
    r"\\\[[\s\S]{1,2000}?\\\]"
    r"|\\\([\s\S]{1,2000}?\\\)"
    r"|\$\$[\s\S]{1,2000}?\$\$"
    r"|(?<![\w$])\$(?!\s)((?:[^$\n]|\n(?!\n)){1,300}?)(?<!\s)\$(?![\w$])")
# Escaped text, so a <https://…> autolink arrives as &lt;…&gt;.
_MD_AUTO = _re.compile(r'(?<![">=\w])(&lt;)?(https?://[^\s<>"\']+)')
_MD_SEP = _re.compile(r"^\s*\|?[\s:|-]+\|[\s:|-]*$")

class _RefMatch:
    """Just enough of a match object for link() to read: it wants group(1)
    for the text and group(2) for the target, and a reference link has both
    -- from two different places."""
    def __init__(self, text, target):
        self._g = (None, text, target)
    def group(self, i):
        return self._g[i]

def _md_inline(s, base="", refs=None):
    """Escape, then mark up. Code spans and finished anchors are held out of
    the way in a stash: code so its contents are not read as emphasis, and
    anchors so the bare-URL pass at the end cannot re-link what is already
    a link."""
    # NUL is the stash delimiter; a literal one in the text would name a
    # stash entry that does not exist.
    s = s.replace("\x00", "")
    # Past this size the inline patterns cost more than the markup is worth,
    # and some of them are not linear. Plain escaped text is still readable.
    if len(s) > 50000:
        return _html.escape(s)
    spans = []
    def hold(html):
        spans.append(html)
        return "\x00%d\x00" % (len(spans) - 1)

    def code(m):
        raw = m.group(1)
        if raw.startswith(("http://", "https://")) and " " not in raw:
            return hold(_anchor(raw, "", _html.escape(raw)))
        out = "<code>%s</code>" % _html.escape(raw)
        # Backticks are the usual way a document names a file. Same resolver
        # as bare prose, so a path written relative to the checkout it
        # describes is found there too, and the resolved path goes underneath.
        if base and len(raw) < 400 and " " not in raw and ("/" in raw or "." in raw):
            url, full = _ref_cached(raw, base)
            if url:
                out = _anchor(url, out, _html.escape(full), "pathref") + _gh_link(full)
        return hold(out)
    s = _MD_CODE.sub(code, s)
    # Inline math, for the same reason: nothing inside it is markdown.
    def _imath(m):
        # A single-dollar span only counts as maths if it looks like maths.
        if m.group(1) is not None and not _re.search(r"[\\\\_^{}]", m.group(1)):
            return m.group(0)
        # Display maths written in the middle of a sentence, "... satisfies
        # \[ ... \] So ...": typeset as display, on a line of its own. It was
        # left as raw TeX, since only a \[ opening a line was looked for.
        if m.group(0).startswith("\\["):
            return hold('<span class="math">%s</span>' % _html.escape(m.group(0)))
        return hold('<span class="imath">%s</span>' % _html.escape(m.group(0)))
    s = _MD_IMATH.sub(_imath, s)
    s = _html.escape(s)

    def link(m):
        # The line was escaped before this ran, so what the pattern caught is
        # escaped already. Taken back to what was written, then escaped once
        # on the way out: escaped again as it stood, "[a & b](x?p=1&q=2)"
        # showed "a &amp; b" and went to x?p=1&amp;q=2 -- a query with a
        # parameter called "amp;q".
        target = _html.unescape(m.group(2))
        said = _html.unescape(m.group(1) or "")
        text = _html.escape(said)
        if target.startswith(("http://", "https://")):
            # Link text can say anything -- a local path, another site. When
            # it is not the address itself, the address's host goes next to it.
            from urllib.parse import urlsplit
            host = urlsplit(target).hostname or "?"
            if said.strip() not in (target, ""):
                text += ' <span class="linkhost">(%s)</span>' % _html.escape(host)
            return hold(_anchor(target, text, _html.escape(target)))
        ref = file_ref(target, base)
        if ref:                          # a real file, served in its own tab
            return hold(_anchor(ref, text, _html.escape(target), "fileref"))
        # Not something we can reach: keep the target visible as text.
        return "%s (%s)" % (text, _html.escape(target))

    # A picture the document embeds is shown, animation and all, when it is a
    # file here: a README's pictures were its alt text with a "!" in front,
    # and its <img> tags were printed as source. Only a local raster image,
    # through the same route and checks as any file -- a picture somewhere
    # else would tell that somewhere the page was opened, and stays a link.
    def picture(target, alt, width=""):
        url, full = ref_and_path(_html.unescape(target), base)
        if not url or not FILE_TYPES.get(Path(full).suffix.lower(), "").startswith("image/"):
            return None
        return hold('<a class="mdimg" href="%s"><img src="file?raw=1&amp;path=%s" alt="%s" loading="lazy"%s '
                    'style="max-width:100%%;height:auto;vertical-align:top;border-radius:6px"></a>'
                    % (_html.escape(url, quote=True), _url_q(full), _html.escape(_html.unescape(alt), quote=True),
                       ' width="%s"' % width if width.isdigit() else ""))
    def md_img(m):
        return picture(m.group(2), m.group(1)) or link(m)
    def html_img(m):
        at = dict((k.lower(), v) for k, v in _MD_ATTR.findall(m.group(1)))
        return picture(at.get("src", ""), at.get("alt", ""), at.get("width", "")) or m.group(0)
    if "&lt;img" in s:
        had = len(spans)
        s = _MD_HTMLIMG.sub(html_img, s)
        if len(spans) > had and _MD_PTAG.search(s):
            # The <p> a README wraps a row of pictures in: the row stays a
            # row, its source's line ends not breaks between the pictures.
            s = _MD_PTAG.sub("", s).replace("&lt;br&gt;", " ").strip()
    s = _MD_IMG.sub(md_img, s)
    s = _MD_LINK.sub(link, s)

    if refs:
        def ref_link(m):
            text = m.group(1)
            label = (m.group(2) or text).strip().lower()
            target = refs.get(label)
            if not target:
                return m.group(0)        # no such definition: leave it alone
            return link(_RefMatch(text, _html.escape(target)))   # as link() expects it
        s = _MD_REF.sub(ref_link, s)

    s = _MD_BOLD.sub(lambda m: "<strong>%s</strong>" % (m.group(1) or m.group(2)), s)
    s = _MD_ITAL.sub(lambda m: "<em>%s</em>" % (m.group(1) or m.group(2)), s)
    s = _MD_STRIKE.sub(lambda m: "<del>%s</del>" % m.group(1), s)

    s = _link_pass(s, base, hold)
    return _re.sub(r"\x00(\d+)\x00", lambda m: spans[int(m.group(1))], s)


def _auto_sub(m, hold):
    lead, cand = m.group(1) or "", m.group(2)
    # The text is escaped and paragraphs are joined with <br>, so a URL run
    # can contain &lt; / &gt;. Stop at the first of those.
    stop = len(cand)
    for cut in ("&lt;", "&gt;"):
        j = cand.find(cut)
        if j != -1:
            stop = min(stop, j)
    url = cand[:stop]
    while url and url[-1] in ".,;:!?":
        url = url[:-1]
    if url.endswith(")") and url.count("(") < url.count(")"):
        url = url[:-1]
    if not url:
        return m.group(0)
    rest = cand[len(url):]
    if lead and rest.startswith("&gt;"):
        lead, rest = "", rest[4:]            # the <…> wrapper, consumed
    return lead + hold(_anchor(_html.unescape(url), "", url)) + rest


# Three shapes worth testing: a multi-segment path, a bare filename with an
# extension, and a single name with a trailing slash. Deliberately narrow —
# every candidate costs a stat — and nothing becomes a link unless it
# resolves, which is what keeps "and/or", "km/h" and "3/4" out of it.
_PATH_TOK = _re.compile(
    r'(?<![\w/@.:-])('
    r'(?:~|\.\.?)?/?[\w.+-]+(?:/[\w.+-]+)+/?'      # a/b, ~/a/b, ./a/b/
    r'|[\w][\w.+-]*\.[A-Za-z0-9]{1,6}'              # README.md
    r'|[\w][\w.+-]*/'                                # reference/
    r')')

_REF_CACHE = {}

def _ref_cached(tok, base):
    k = (base, tok)
    if k not in _REF_CACHE:
        if len(_REF_CACHE) > 20000:
            _REF_CACHE.clear()
        _REF_CACHE[k] = ref_and_path(tok, base)
    return _REF_CACHE[k]

def _path_sub(m, base, hold):
    tok = m.group(1)
    if len(tok) < 4 or tok.count("/") > 24:
        return tok
    url, full = _ref_cached(tok, base)
    if not url:
        return tok
    return hold(_anchor(url, tok, _html.escape(full), "pathref") + _gh_link(full))

def _gh_link(full):
    gh, exact = github_url(full)
    if not gh:
        return ""
    # An inexact link is the last pushed revision, not what is on disk. Say
    # so rather than presenting it as the same thing.
    note = "" if exact else '<span class="ghn"> · last pushed</span>'
    return ('<a class="gh" href="%s" target="_blank" rel="noreferrer" '
            'title="%s">%s%s</a>'
            % (_html.escape(gh, quote=True),
               "this revision on GitHub" if exact
               else "the newest revision GitHub has; local HEAD is not pushed",
               _html.escape(gh), note))

def _link_pass(esc, base, hold):
    """Bare URLs, then bare paths. Order matters: a URL contains slashes and
    would otherwise be picked apart by the path pass."""
    esc = _MD_AUTO.sub(lambda m: _auto_sub(m, hold), esc)
    if base:
        esc = _PATH_TOK.sub(lambda m: _path_sub(m, base, hold), esc)
    return esc

def link_urls(esc, base=""):
    """Standalone version, for text that is not going through _md_inline —
    a code fence, where a list of artefact paths or URLs is often the whole
    point of the block."""
    spans = []
    def hold(html):
        spans.append(html)
        return "\x00%d\x00" % (len(spans) - 1)
    esc = esc.replace("\x00", "")      # NUL delimits the stash
    out = _link_pass(esc, base, hold)
    return _re.sub(r"\x00(\d+)\x00", lambda m: spans[int(m.group(1))], out)

def _anchor(href, text, shown, cls=""):
    """One link.

    A URL is evidence, so it is never hidden -- but printing all 120
    characters of it after every citation turned a paragraph of prose into a
    paragraph of URLs. When a link has text of its own, the text is what
    shows and the address is on the hover and on the copy button beside it.
    When it has none -- a bare URL in the text, or a path found in prose --
    the address is all there is, and it stays visible."""
    url = '<span class="u">%s</span>' % shown
    # A path written in prose usually resolves to exactly itself with the
    # folder in front -- "work/app2-refactor" becoming
    # "/home/you/src/.../work/app2-refactor" -- and printing both is the
    # same string twice. The resolution earns its place only when it is not
    # what the text already says: a bare filename found somewhere else, a
    # partial path that turned out to live under a different branch.
    # The text may carry markup of its own -- a path in backticks arrives as
    # <code>…</code> -- so compare on the words, not the markup.
    tail = _html.unescape(_re.sub(r"<[^>]+>", "", text or ""))
    obvious = bool(tail) and (shown == tail or shown.endswith("/" + tail))
    named = bool(text) and not obvious and cls != "pathref"
    if named or (obvious and cls == "pathref"):
        inner = text                     # the words are enough; URL on hover
        named = True
    elif text and text != shown:
        inner = "%s %s" % (text, url)    # a resolution worth printing
    else:
        inner = url                      # the address is all there is
    # An external URL opens elsewhere; a file on this machine opens here,
    # because following a trail of them is the point and a tab per step is
    # not.
    local = cls in ("fileref", "pathref")
    a = ('<a href="%s"%s rel="noreferrer"%s%s>%s</a>'
         % (_html.escape(href, quote=True),
            "" if local else ' target="_blank"',
            ' class="%s"' % " ".join(x for x in (cls, "named" if named else "")
                                     if x) if (cls or named) else "",
            ' title="%s"' % shown if named else "",
            inner))
    # A long link is one you want to send someone, and selecting a wrapped
    # URL across three lines with a thumb is not a thing anybody manages. The
    # button carries the link itself, so the page needs no bookkeeping: one
    # delegated handler copies what is on it. Short links do without.
    if named or len(shown) > 48:
        a += ('<button class="cp" type="button" title="copy this link" '
              'data-u="%s" data-p="%s">\u29c9</button>'
              # `shown` is markup already; the button carries the words, so
              # shift-click copies "a?b=1&c=2" and not "a?b=1&amp;c=2".
              % (_html.escape(href, quote=True),
                 _html.escape(_html.unescape(shown), quote=True)))
    return a

# Borrowed from an earlier blockify, which feeds the same KaTeX: a document
# written for LaTeX proper carries \begin{equation} … \label{…}, none of
# which KaTeX knows. Unwrap the environment, map the multi-line ones to the
# inner forms KaTeX does support, and drop the labels.
_MATH_ENV = _re.compile(r"^\\begin\{(equation\*?|align\*?|aligned|gather\*?|"
                        r"gathered|multline\*?|eqnarray\*?)\}")
_MATH_LABEL = _re.compile(r"\\label\{[^}]*\}")

def katex_ready(tex):
    """Display maths as KaTeX can take it."""
    inner = _MATH_LABEL.sub("", tex).strip()
    m = _MATH_ENV.match(inner)
    if not m:
        return inner
    env = m.group(1)
    body = inner[m.end():]
    end = "\\end{%s}" % env
    if end in body:
        body = body.rsplit(end, 1)[0]
    body = body.strip()
    if env.startswith(("align", "eqnarray")):
        return "\\begin{aligned}%s\\end{aligned}" % body
    if env.startswith(("gather", "multline")):
        return "\\begin{gathered}%s\\end{gathered}" % body
    return body

# Markdown has no way to colour a table cell, and letting a document write
# raw <td style=…> would undo the reason file content is safe to render at
# all. So: a cell may open with a colour in braces -- "{green} passed",
# "{#1f6feb} 12" -- which is stripped from the text and turned into a
# background. Only a name from this palette or a plain hex triple is
# accepted; anything else stays as literal text, so a document that happens
# to start a cell with a brace is unharmed.
#
# The named tints are translucent, so they sit on either theme and leave the
# text legible; a hex colour is the author's own business.
_CELL_BG = {
    "red":    "rgba(217,87,87,.22)",   "green":  "rgba(137,209,133,.20)",
    "amber":  "rgba(226,192,141,.22)", "yellow": "rgba(226,192,141,.22)",
    "orange": "rgba(217,119,87,.22)",  "blue":   "rgba(99,168,238,.20)",
    "purple": "rgba(197,134,192,.20)", "grey":   "rgba(255,255,255,.08)",
    "gray":   "rgba(255,255,255,.08)", "none":   "",
}
_CELL_MARK = _re.compile(r"^\{([#A-Za-z0-9]{2,9})\}\s*")
_HEXCOL = _re.compile(r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})$")

def cell_colour(text):
    """(style attribute, remaining text) for a cell that opens with {colour}."""
    m = _CELL_MARK.match(text or "")
    if not m:
        return "", text
    want = m.group(1)
    if _HEXCOL.match(want):
        bg = want
    elif want.lower() in _CELL_BG:
        bg = _CELL_BG[want.lower()]
    else:
        return "", text                  # not a colour: leave it alone
    rest = text[m.end():]
    return (' style="background:%s"' % bg if bg else ""), rest

def _md_cells(line):
    line = line.strip()
    if line.startswith("|"): line = line[1:]
    if line.endswith("|"): line = line[:-1]
    return [c.strip() for c in line.split("|")]

# A newline inside a paragraph is a soft break in markdown: the same as a
# space. Rendering every one as <br> shredded hard-wrapped documents -- a
# file filled to 72 columns came out with a line break every 72 characters
# regardless of how wide the window was, which is the "too many newlines in
# the wrong places" this fixes.
#
# But not every newline in a paragraph came from a fill. Transcripts and
# covers are full of stanzas broken by meaning -- "Branch: x" over "Status:
# y" -- and joining those loses the shape the author gave them. The tell is
# the right margin: a filled paragraph's lines all end near the same column,
# a deliberate one's do not. So the lines are joined only when every line
# but the last runs close to the paragraph's own widest line.
_WRAP_MIN = 55       # narrower than this is not a fill, it is a stanza
# How much room a line must have left for the next word before the break
# counts as deliberate. Nobody fills to the exact column every time: a line
# ending one short of the margin is still a fill, and calling it a choice
# put a break in the middle of a sentence.
_WRAP_GAP = 4

def _para_join(buf):
    """One paragraph's lines, joined as spaces if they were wrapped by fill
    and kept as breaks if they were not."""
    if len(buf) < 2:
        return buf[0] if buf else ""
    body = [ln.rstrip() for ln in buf]
    # Two trailing spaces is markdown for "break here", and settles it.
    if any(ln.endswith("  ") for ln in buf[:-1]):
        return "<br>".join(buf)
    # The fill column, estimated from the middle of the distribution rather
    # than from the longest line: one line carrying a URL or a long flag
    # runs past the margin, and taking the maximum let that single line
    # declare a whole filled paragraph "deliberate".
    lens = sorted(len(ln) for ln in body)
    margin = lens[len(lens) // 2]
    if margin < _WRAP_MIN:
        return "<br>".join(buf)
    # The test is what a filling program would have done: it never leaves a
    # line with room for the next word. So a line that could have held the
    # word below it was ended on purpose, and the paragraph keeps its
    # breaks. A line that is short only because the next word did not fit is
    # a fill, and joins. This is stricter than "all the lines are long",
    # which called a paragraph deliberate whenever one line happened to be
    # followed by a long URL or identifier.
    # Per paragraph, by majority -- not "any break that looks deliberate".
    # A filled paragraph can contain one line the author ended early, and
    # treating that single break as intent kept every break in the paragraph:
    # six lines of prose stayed shredded because one of them was 21 columns
    # instead of 79. A stanza is a paragraph where MOST of the breaks are
    # deliberate; one odd line is an anomaly, not a shape.
    breaks = deliberate = 0
    for a, b in zip(body, body[1:]):
        breaks += 1
        nxt = b.strip().split(" ", 1)[0]
        if len(a) + 1 + len(nxt) <= margin - _WRAP_GAP:
            deliberate += 1
    if deliberate * 2 > breaks:
        return "<br>".join(buf)
    return " ".join(ln.strip() for ln in body)

def md_html(text, base=""):
    lines = (text or "").split("\n")
    # Link definitions first: they can sit anywhere, they are not content,
    # and a use may appear pages before the line that defines it.
    refs = {}
    kept = []
    fence = False
    for ln in lines:
        if ln.lstrip().startswith("```"):
            fence = not fence
        m = None if fence else _MD_REFDEF.match(ln)
        if m:
            refs[m.group(1).strip().lower()] = m.group(2)
        else:
            kept.append(ln)
    lines = kept
    out, i, n = [], 0, len(lines)
    while i < n:
        ln = lines[i]
        # Display math, taken whole. Markdown has no idea what a formula is:
        # "+" at the start of a line became a bullet, and the "_" pairs of
        # \underbrace{...}_{...} were eaten as italics across the joined
        # lines, which is how U-f^\star}_{\text{...}} arrived with its
        # subscript missing.
        lstr = ln.strip()
        if lstr.startswith("\\[") or lstr == "$$":
            close = "\\]" if lstr.startswith("\\[") else "$$"
            buf, i = [ln], i + 1
            while i < n and close not in lines[i]:
                buf.append(lines[i]); i += 1
            if i < n:
                buf.append(lines[i]); i += 1
            out.append('<div class="math">%s</div>'
                       % _html.escape("\n".join(buf)))
            continue
        if ln.lstrip().startswith("```"):                      # fenced code
            fence = ln.lstrip()[:3]
            info = ln.lstrip()[3:].strip().lower()
            i += 1
            buf = []
            while i < n and not lines[i].lstrip().startswith(fence):
                buf.append(lines[i]); i += 1
            i += 1
            # ```math is how pandoc and GitHub write display maths. Rendered
            # as a code block it came out as monospace TeX source.
            if info in ("math", "latex", "tex"):
                out.append('<div class="math">%s</div>'
                           % _html.escape(katex_ready("\n".join(buf))))
            else:
                out.append("<pre class=\"code\">%s</pre>"
                           % link_urls(_html.escape("\n".join(buf)), base))
            continue
        if not ln.strip():
            i += 1; continue
        if _MD_HR.match(ln):
            out.append("<hr>"); i += 1; continue
        m = _MD_HEAD.match(ln)
        if m:
            lvl = len(m.group(1))
            out.append("<h%d>%s</h%d>" % (lvl, _md_inline(m.group(2), base, refs), lvl))
            i += 1; continue
        # table: a row of pipes followed by a --- separator row
        if i + 1 < n and "|" in ln and len(lines[i + 1]) < 2000 \
           and _MD_SEP.match(lines[i + 1]) \
                and _MD_ROW.match(ln):
            head = _md_cells(ln)
            i += 2
            body = []
            while i < n and "|" in lines[i] and lines[i].strip():
                body.append(_md_cells(lines[i])); i += 1
            out.append("<table><thead><tr>%s</tr></thead><tbody>%s</tbody></table>" % (
                "".join("<th%s>%s</th>" % (lambda sc: (sc[0], _md_inline(sc[1], base, refs)))(cell_colour(c))
                        for c in head),
                "".join("<tr>%s</tr>" % "".join(
                    "<td%s>%s</td>" % (lambda sc: (sc[0], _md_inline(sc[1], base, refs)))(cell_colour(c))
                    for c in r) for r in body)))
            continue
        if _MD_ULI.match(ln) or _MD_OLI.match(ln):
            ordered = bool(_MD_OLI.match(ln))
            same = _MD_OLI if ordered else _MD_ULI
            # Its own first number: a list cut in two by a code block goes on
            # "4." after it, and was drawn starting again at 1.
            start = int(_MD_OLI.match(ln).group(1)) if ordered else 1
            items = []
            while i < n:
                mm = same.match(lines[i])
                if not mm: break
                first = mm.group(2) if ordered else mm.group(1)
                cont = []
                i += 1
                # An item does not end at the end of its first line. A list
                # filled to 80 columns continues on indented lines below, and
                # taking only the first line left every item cut off with the
                # rest of it dumped after the list as loose prose -- which is
                # what the stray line breaks in these documents were.
                while i < n:
                    if lines[i].strip() and lines[i][:1] in (" ", "\t") \
                            and not _MD_ULI.match(lines[i]) \
                            and not _MD_OLI.match(lines[i]):
                        cont.append(lines[i])
                        i += 1
                        continue
                    # Past blank lines: an indented block is more of this
                    # item; another item of the list is the list going on.
                    j = i
                    while j < n and not lines[j].strip():
                        j += 1
                    if j > i and j < n and lines[j][:1] in (" ", "\t") \
                            and not _MD_ULI.match(lines[j]) and not _MD_OLI.match(lines[j]):
                        cont.extend([""] * (j - i) + [lines[j]])
                        i = j + 1
                        continue
                    break
                # An item with blocks of its own -- a table, a formula, code,
                # a second paragraph -- is rendered as blocks. Joined into one
                # line of text, an indented table inside an item came out as
                # a run of "| Stage | ... |---|" and its formula as raw TeX.
                blocky = "" in cont or any(
                    c.lstrip().startswith(("|", "\\[", "$$", "```", ">")) for c in cont)
                if blocky:
                    items.append(md_html(first + "\n" + _textwrap.dedent("\n".join(cont)), base))
                else:
                    items.append(_md_inline(_para_join([first] + [c.strip() for c in cont]), base, refs))
                # A blank line between items is a loose list, still one list.
                # Ending it there drew every item of a spaced-out numbered
                # list as a list of its own -- "1." "1." "1." down the page.
                j = i
                while j < n and not lines[j].strip():
                    j += 1
                if j > i and j < n and same.match(lines[j]):
                    i = j
            tag = "ol" if ordered else "ul"
            attr = ' start="%d"' % start if ordered and start != 1 else ""
            out.append("<%s%s>%s</%s>" % (tag, attr, "".join("<li>%s</li>" % x for x in items), tag))
            continue
        if ln.lstrip().startswith(">"):
            buf = []
            while i < n and lines[i].lstrip().startswith(">"):
                buf.append(lines[i].lstrip()[1:].lstrip()); i += 1
            out.append("<blockquote>%s</blockquote>" % _md_inline(" ".join(buf), base, refs))
            continue
        buf = []                                               # paragraph
        while i < n and lines[i].strip() and not (
                lines[i].lstrip().startswith(("```", ">", "#"))
                or _MD_ULI.match(lines[i]) or _MD_OLI.match(lines[i])
                or _MD_HR.match(lines[i])):
            buf.append(lines[i]); i += 1
        if not buf:
            # Nothing above claimed this line and nothing below will: a "#"
            # with no space after it is not a heading, and the loop skips
            # lines starting with "#". So "#include <stdio.h>" consumed
            # nothing, the index never moved, and this walker appended empty
            # paragraphs until the process ran out of memory -- 9GB of them,
            # which is what took the server down. Always consume a line.
            buf.append(lines[i]); i += 1
        out.append("<p>%s</p>"
                   % _md_inline(_para_join(buf), base, refs)
                     .replace("&lt;br&gt;", "<br>"))
    return "".join(out)

# Entries never change once written, so the render is worth keeping. Keyed on
# the text itself: the same entry is re-rendered on every poll otherwise.
_MD_CACHE = {}

def md_cached(text, base=""):
    # The cwd is part of the key: the same text under a different session
    # resolves its relative paths to different files.
    k = hash((text, base))
    v = _MD_CACHE.get(k)
    if v is None:
        if len(_MD_CACHE) > 8000:
            _MD_CACHE.clear()
        v = _MD_CACHE[k] = md_html(text, base)
    return v

# A file opened from a transcript is usually evidence: a JSON receipt, a CSV
# of measurements, a generated .md. Served as text/plain those are a wall of
# characters on a phone, so these render them. The page carries no script of
# its own and says so in its CSP, which is what makes it safe to build HTML
# out of file content at all.

# Parsing costs memory, so there is a ceiling on what gets rendered; past it
# the file is previewed instead. Evidence files run to hundreds of megabytes
# — one linked from a real transcript is 950MB — and neither reading nor
# parsing that belongs in a page request.
# Where a pasted image lands. Under $HOME, not /tmp: systemd-tmpfiles is set
# to empty /tmp at boot and to sweep anything untouched for 30 days, and a
# screenshot you pasted into a conversation is part of that conversation. The
# folder is added to the roots below so the viewer can still open it.
# One-time move from the name this had before. A dot-directory that stays
# behind is worse than one that moves: the slots file holds messages in
# flight between sessions and the pasted images are part of conversations.
# Both are found by path, and nothing else knows where they went.
_OLD_STATE = Path.home() / ".ccrc"
_STATE = Path.home() / ".roost"
if _OLD_STATE.is_dir() and not _STATE.exists():
    try:
        _OLD_STATE.rename(_STATE)
    except OSError:
        pass                          # keep the old one; paths below just miss

PASTE_DIR = Path.home() / ".roost" / "pasted"
SESSION_PASTE = ".roost-pasted"


def paste_dir_for(kind, card):
    """Where an upload for this session goes: a .roost-pasted folder inside
    the folder the session runs in, which ignores itself in git; else
    PASTE_DIR.

    In ~/.roost/pasted a file was outside every session's folder, and Claude
    Code -- set here to refuse reads outside its working directory -- could
    not open what it was sent: it asked to cp it in first, every time. In
    the session's own folder it just reads it. Never through a symlink: a
    repository could carry one, and roost would write wherever it pointed."""
    try:
        cwd = None
        if kind == "claude" and card in FOLDERS:
            cwd = Path(FOLDERS[card])
        elif kind != "claude":           # any terminal card: codex, and the harnesses added since
            cwd = Path(_codex_cwd((Path.home() / ".dtach" / (card + ".cmd")).read_text()) or "/nonexistent")
        if cwd is not None:
            cwd = cwd.resolve()
            if cwd.is_dir() and cwd.is_relative_to(Path.home()):
                d = cwd / SESSION_PASTE
                if d.is_symlink():
                    return PASTE_DIR
                d.mkdir(mode=0o700, exist_ok=True)
                if d.is_symlink() or d.resolve().parent != cwd or not d.is_dir():
                    return PASTE_DIR
                gi = d / ".gitignore"
                if not gi.exists():
                    write_private(gi, "*\n")
                return d
    except (OSError, ValueError, RuntimeError):
        pass
    return PASTE_DIR
# A phone photo was the case this was sized for, at 24 MB; a paper's PDF is
# routinely bigger, and a 31 MB one was refused with nothing but its byte
# count for a reason. Written to disk as it arrives, so the size costs no
# memory.
PASTE_MAX = 256 * 1024 * 1024

FILE_VIEW_MAX = 24 * 1024 * 1024     # parse-and-render ceiling
FILE_HEAD = 512 * 1024               # how much of a bigger file to preview

# KaTeX and highlight.js, served from here rather than from a CDN.
#
# The CDN was a silent single point of failure: a browser that cannot reach
# cdnjs -- a phone on a network that blocks it, a tailnet with no route out,
# a content blocker -- got the page, the markup and the LaTeX source, and
# nothing to turn it into type. The failure looks exactly like "maths does
# not work": \[ ... \] sitting in the prose. Both libraries are small and
# neither changes, so roost carries them -- and a page that loads nothing
# from anywhere else is also a page that tells nobody else it was opened.
VENDOR = ROOT / "vendor"
_VENDOR_TYPES = {".js": "application/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8",
                 ".woff2": "font/woff2", ".woff": "font/woff",
                 ".ttf": "font/ttf", ".map": "application/json"}
KATEX_V, HLJS_V = "0.16.11", "11.9.0"

def _lib(rel, cdn, ver):
    """A URL for one library file under vendor/. Never a CDN: without the
    file the page renders without it (maths stays source)."""
    return "vendor/%s?v=%s" % (rel, ver)     # versioned: it is cached hard

# Inter, self-hosted and variable: one file covers every weight, so 350 for
# text and 600 for bold are both real cuts rather than the browser smearing
# a regular. Latin only -- anything else falls through to the system stack.
# Pieces the reading pages share, written once. Each was three copies -- the
# file viewer, the standalone transcript and the session page -- and a fix
# made in one of them was a fix the other two did not get. A page includes
# one by its placeholder, as it does the fonts and the KaTeX tags.
SCROLL_CSS = """  /* Scrollbars the way an editor does them: a thin translucent thumb over
     the content, no track, no arrows, and a little more contrast while the
     pointer is on it. Firefox takes the two-property form; WebKit and
     Blink need the pseudo-elements, and the transparent border plus
     background-clip is what insets the thumb rather than letting it touch
     the edge. */
  * { scrollbar-width: thin; scrollbar-color: rgba(255,255,255,.16) transparent; }
  ::-webkit-scrollbar { width: 11px; height: 11px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-corner { background: transparent; }
  ::-webkit-scrollbar-thumb { background: rgba(255,255,255,.16);
      border-radius: 8px; border: 3px solid transparent;
      background-clip: content-box; }
  ::-webkit-scrollbar-thumb:hover { background: rgba(255,255,255,.30);
      border: 2px solid transparent; background-clip: content-box; }
  ::-webkit-scrollbar-thumb:active { background: rgba(255,255,255,.42);
      border: 2px solid transparent; background-clip: content-box; }"""

COPY_JS = """// One handler for every copy button on the page, wherever the markup came
// from: the button carries the link, so nothing has to be looked up. Plain
// click copies the address you would send someone; shift-click copies the
// path or URL as it is written, which is what you want for a local file.
document.addEventListener("click", async (e) => {
  const b = e.target.closest && e.target.closest("button.cp");
  if (!b) return;
  e.preventDefault();
  e.stopPropagation();
  let text = b.dataset.p || "";
  if (!e.shiftKey) {
    try { text = new URL(b.dataset.u, document.baseURI).href; }
    catch (err) { text = b.dataset.u || text; }
  }
  let ok = false;
  try { await navigator.clipboard.writeText(text); ok = true; }
  catch (err) {
    // No clipboard permission, or an insecure context: the old way.
    const ta = document.createElement("textarea");
    ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    try { ok = document.execCommand("copy"); } catch (e2) {}
    ta.remove();
  }
  b.classList.toggle("done", ok);
  b.textContent = ok ? "\u2713" : "\u2717";
  setTimeout(() => { b.classList.remove("done"); b.textContent = "\u29c9"; }, 1200);
}, true);

// Typeset the maths the renderer set aside. Deliberately after the fact and
// deliberately optional: the server sends the LaTeX source, KaTeX turns it
// into type if it loaded, and if the CDN is unreachable — no internet on the
// tailnet, say — the source stays on screen exactly as it was, readable.
function typeset(root) {
  if (!window.katex) {
    // Say so rather than leaving raw LaTeX in the prose looking like a
    // rendering bug: this used to fail silently whenever the library did
    // not arrive, and "maths does not work" was indistinguishable from
    // "maths was never attempted".
    for (const el of (root || document).querySelectorAll(".math, .imath")) {
      el.classList.add("noks");
      el.title = "KaTeX did not load — showing the LaTeX source";
    }
    return;
  }
  const els = (root || document).querySelectorAll(
    ".math:not([data-tex]), .imath:not([data-tex])");
  for (const el of els) {
    el.dataset.tex = "1";
    let tex = el.textContent.trim();
    const display = el.classList.contains("math");
    // B is one backslash, written as an escape on purpose. These templates
    // are Python strings: a backslash-bracket pair written literally here
    // loses a level on the way out, and JavaScript then reads what is left
    // as a plain bracket. So the delimiter test never matched, nothing was
    // stripped, and KaTeX was handed the delimiters as part of the formula.
    // It rendered that as a parse error -- in red, which on screen looks
    // exactly like maths that was never typeset at all.
    const B = "\\u005c";
    for (const [open, close] of [[B + "[", B + "]"], ["$$", "$$"],
                                 [B + "(", B + ")"]]) {
      if (tex.startsWith(open) && tex.endsWith(close)) {
        tex = tex.slice(open.length, -close.length).trim();
        break;
      }
    }
    try {
      katex.render(tex, el, { displayMode: display, throwOnError: false,
                              output: "html" });
    } catch (e) {
      el.dataset.tex = "err";        // leave the source visible, untouched
    }
  }
}"""

INTER_CSS = """
  @font-face { font-family: Inter; font-style: normal; font-weight: 100 900;
               font-display: swap; src: url(%s) format("woff2"); }
  @font-face { font-family: Inter; font-style: italic; font-weight: 100 900;
               font-display: swap; src: url(%s) format("woff2"); }
""" % (_lib("inter/inter-latin.woff2", "", "1"),
       _lib("inter/inter-latin-italic.woff2", "", "1"))
if not (VENDOR / "inter" / "inter-latin.woff2").exists():
    INTER_CSS = ""          # no copy on disk: the system stack is the answer

def roost_icon(px):
    """roost's own mark: the remote control from the app icon, at one size."""
    return ('<svg viewBox="0 0 24 24" width="{0}" height="{0}" aria-hidden="true"'
            ' style="display:block">'
            '<g fill="none" stroke="currentColor" stroke-width="1.6"'
            ' stroke-linecap="round">'
            '<path d="M14.4 3.6a5.2 5.2 0 0 1 3.7 3.7"/>'
            '<path d="M15.2 0.9a8 8 0 0 1 5.9 5.9"/></g>'
            '<rect x="4.6" y="7.4" width="8.2" height="15.2" rx="2.2"'
            ' fill="currentColor"/>'
            '<circle cx="8.7" cy="10.8" r="1.35" fill="#d8503c"/>'
            '<g fill="#14141a">'
            '<circle cx="7.1" cy="14.6" r="0.85"/><circle cx="10.3" cy="14.6" r="0.85"/>'
            '<circle cx="7.1" cy="17.2" r="0.85"/><circle cx="10.3" cy="17.2" r="0.85"/>'
            '<circle cx="7.1" cy="19.8" r="0.85"/><circle cx="10.3" cy="19.8" r="0.85"/>'
            '</g></svg>').format(px)


def home_link(px=20):
    """The way back to the sessions, first in every page's bar. An anchor, so
    it can be opened in a tab of its own like any other link, and the mark
    rather than the word "sessions": it is the same control on every page and
    should look like one. Styled inline because these pages each carry their
    own small stylesheet and this is one element in all of them."""
    return ('<a class="home" href="." title="roost — the sessions"'
            ' style="display:inline-flex;align-items:center;color:inherit;'
            'text-decoration:none;padding:.15rem .1rem;flex:none">%s</a>'
            % roost_icon(px))


def files_icon(px):
    """The files glyph at one size: a folder, and the tree it opens into."""
    return ('<svg viewBox="0 0 24 24" width="{0}" height="{0}" aria-hidden="true"'
            ' fill="none" stroke="currentColor" stroke-width="1.7"'
            ' stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M2.6 6.4a1.6 1.6 0 0 1 1.6-1.6h3.4l1.8 2h4.8a1.6 1.6 0 0'
            ' 1 1.6 1.6v2.2"/>'
            '<path d="M2.6 6.4v11.2a1.6 1.6 0 0 0 1.6 1.6h4.2"/>'
            '<path d="M12.6 9.2v9.2M12.6 12.4h3.2M12.6 18.4h3.2"/>'
            '<circle cx="18.4" cy="12.4" r="1.8"/>'
            '<circle cx="18.4" cy="18.4" r="1.8"/></svg>').format(px)

KATEX_TAGS = (
    '<link rel="stylesheet" href="%s">\n'
    '<script defer src="%s"></script>'
    % (_lib("katex/katex.min.css", "KaTeX/%s/katex.min.css" % KATEX_V, KATEX_V),
       _lib("katex/katex.min.js", "KaTeX/%s/katex.min.js" % KATEX_V, KATEX_V)))
HLJS_TAGS = (
    '<link rel="stylesheet" href="%s">\n'
    '<script defer src="%s"></script>'
    % (_lib("hljs/github-dark.min.css",
            "highlight.js/%s/styles/github-dark.min.css" % HLJS_V, HLJS_V),
       _lib("hljs/highlight.min.js",
            "highlight.js/%s/highlight.min.js" % HLJS_V, HLJS_V)))

FILE_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>__NAME__</title>
<link rel="icon" href="icon.png?s=64" type="image/png">
__HLJS__
__KATEX__
<style>
__INTER__
__SCROLLCSS__
  :root {
    --c-bg: #151515; --c-raised: #20201f; --c-deep: #0b0b0b;
    --c-text: #f0efec; --c-muted: #898781;
    --c-line: rgba(255,255,255,.10); --c-line-strong: rgba(255,255,255,.20);
    --c-accent: #63a8ee; --c-clay: #d97757;
    --c-font: system-ui, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    --c-mono: ui-monospace, SFMono-Regular, Menlo, monospace;
    /* Inter, at a weight below regular. Computer Modern was the right idea
       for a paper and the wrong one for a backlit dark screen: at reading
       size its stems bloom and every bold run reads as a shout. A slim
       grotesque holds its colour at 350 and lets bold be 600 rather than
       700. Variable, so those weights are real rather than synthesised,
       and self-hosted -- two files, latin only. */
    --c-read: Inter, system-ui, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    --c-read-ink: #e0ddd7;
    --c-measure: 37rem;        /* about 70 characters at this size */
    --c-measure-wide: 58rem;   /* and about 110 */
  }
  /* The header stays, and the two panels scroll on their own: walking a
     long tree should not carry the document away, and reading to the end of
     a document should not lose your place in the tree. */
  html, body { height: 100%; margin: 0; background: var(--c-bg);
               color: var(--c-text); font: 1rem/1.62 var(--c-font);
               overflow: hidden; }
  body { display: flex; flex-direction: column; }
  header { flex: none; display: flex; gap: .6rem; align-items: center;
           flex-wrap: wrap; padding: .5rem .8rem;
           border-bottom: 1px solid var(--c-line); background: var(--c-bg); }
  /* The tree is a panel beside the document, not over it: on a phone it
     takes the whole width instead, because a 14rem sidebar next to a 24rem
     document leaves neither readable. */
  #body { flex: 1 1 auto; display: flex; align-items: stretch;
          min-height: 0; overflow: hidden; }
  #tree { display: none; flex: 0 0 var(--treew, 17rem); max-width: 85vw;
          overflow-y: auto; overscroll-behavior: contain;
          border-right: 1px solid var(--c-line); padding: .4rem 0 2rem; }
  body.tree #tree { display: block; }
  /* The column is draggable because paths outgrow any width picked for
     them. The handle is the border: a few pixels of nothing, widened by a
     transparent hit area so a finger can still find it. Double-click puts
     it back. */
  #grip { display: none; flex: 0 0 5px; margin: 0 -2px; z-index: 2;
          cursor: col-resize; background: transparent;
          border-left: 2px solid transparent; }
  body.tree #grip { display: block; }
  #grip:hover, #grip.drag { background: var(--c-accent); opacity: .55; }
  body.grabbing { cursor: col-resize; user-select: none; }
  #tree .n { display: flex; align-items: center; gap: .3rem; cursor: pointer;
             padding: .12rem .5rem; white-space: nowrap; font-size: .82rem;
             color: var(--c-text); }
  #tree .n:hover { background: rgba(255,255,255,.05); }
  #tree .n.here { background: rgba(255,255,255,.09); font-weight: 600; }
  #tree .tw { color: var(--c-muted); width: .8rem; flex: none;
              font-size: .7rem; text-align: center; }
  /* File icons, the way an editor does them: not pictures but a glyph and a
     colour, which is what actually distinguishes them at this size. Colours
     follow the families a person sorts by — prose, data, shell, code, media,
     secrets — rather than one per extension. */
  #tree .ic { flex: none; width: 1rem; text-align: center; font-size: .78rem;
              opacity: .95; }
  #tree .ic-dir  { color: #7aa7ff; }
  #tree .ic-doc  { color: #6cb6ff; }
  #tree .ic-data { color: #e2c08d; }
  #tree .ic-sh   { color: #89d185; }
  #tree .ic-code { color: #4ec9b0; }
  #tree .ic-img  { color: #c586c0; }
  #tree .ic-key  { color: #d7ba7d; }
  #tree .ic-arch { color: #b58a5a; }
  #tree .ic-none { color: var(--c-muted); opacity: .6; }
  #tree .n.hidden .nm { opacity: .55; }
  #tree .nm { overflow: hidden; text-overflow: ellipsis; }
  #tree .kids { margin-left: .7rem; border-left: 1px solid var(--c-line); }
  /* The two reading modes sit at the far right, away from the controls that
     act on the tree: they are about this pane, not about that one. */
  #modes { margin-left: auto; display: flex; gap: .3rem; flex: none; }
  #modes button { padding: .18rem .4rem; line-height: 0; }
  #modes svg { display: block; }
  /* The glyph is the whole button, so it sets the height rather than sitting
     on a text baseline with a descender's worth of space beneath it. */
  #treebtn { line-height: 0; padding: .3rem .42rem; }
  #treebtn svg { display: block; }
  #treebtn.on, #sorttime.on, #sortname.on, #readbtn.on, #midbtn.on,
  #widebtn.on {
      background: var(--c-raised); border-color: var(--c-accent);
      color: var(--c-text); }
  /* The one that is not in force reads as available, not as chosen. */
  #sorttime, #sortname, #readbtn, #midbtn, #widebtn { color: var(--c-muted); }
  /* What a row in the tree actually is: where it lives, when it last
     changed, whose session it belongs to and which repository. Positioned
     against the viewport, so it is not clipped by the tree's own scroll. */
  /* Wide, because these are paths: at 34rem a research path under /tmp
     wrapped onto three lines and the shape of it -- which is what you are
     reading it for -- was gone. The box still shrinks to its content, so a
     short row gets a short box. */
  #tip { position: fixed; z-index: 20; max-width: min(72rem, 94vw);
         width: max-content;
         background: var(--c-raised); color: var(--c-text);
         border: 1px solid var(--c-line-strong); border-radius: 8px;
         padding: .45rem .6rem; font-size: .76rem; line-height: 1.5;
         box-shadow: 0 .5rem 1.4rem #000a; pointer-events: none; }
  #tip b { font-weight: 600; overflow-wrap: anywhere; }
  #tip div { display: flex; gap: .5rem; }
  #tip i { flex: 0 0 3.6rem; font-style: normal; color: var(--c-muted); }
  #tip span { overflow-wrap: anywhere; }
  #tip em { font-style: normal; color: var(--c-muted); }
  /* A moment's highlight, for the row the reveal button just found. */
  @keyframes found { from { background: var(--c-accent); }
                     to   { background: rgba(255,255,255,.09); } }
  #tree .n.found { animation: found 1.1s ease-out; }
  select, button { font: inherit; font-size: .78rem; color: var(--c-text);
      background: var(--c-raised); border: 1px solid var(--c-line-strong);
      border-radius: 6px; padding: .2rem .4rem; cursor: pointer; }
  @media (max-width: 700px) {
    body.tree #tree { flex: 1 1 100%; max-width: none; border-right: 0; }
    body.tree main, body.tree #grip { display: none; }
  }
  header .n { font-weight: 600; word-break: break-all; }
  header .s, header .p { color: var(--c-muted); font-size: .78rem; }
  header .p { word-break: break-all; }
  a { color: var(--c-accent); }
  main { flex: 1 1 auto; min-width: 0; overflow-y: auto;
         overscroll-behavior: contain; padding: .7rem .8rem 2rem; }
  pre { margin: 0; white-space: pre-wrap; word-break: break-word;
        font: 13px/1.55 var(--c-mono); }
  table { border-collapse: collapse; font-size: .92rem; display: block;
          overflow-x: auto; max-width: 100%; width: max-content; }
  /* A prose column will take everything it is offered if nothing stops it.
     This is the width at which a cell starts wrapping instead of pushing
     the next column off the page. */
  td, th { max-width: 30rem; }
  /* Cells wrap. nowrap suits a column of numbers or hashes and is exactly
     wrong for a column of sentences: a table of prose became one line per
     row, several thousand pixels wide, scrolling sideways inside a box that
     was already as wide as the page allowed. Wrapping lets the table fit
     the width it is given; the box keeps its horizontal scroll for the
     tables that genuinely need one. Numbers are unaffected -- there is
     nothing in "1.0821e-6" to wrap at. */
  th, td { border: 1px solid var(--c-line-strong); padding: .3rem .55rem;
           text-align: left; vertical-align: top; }
  th { background: rgba(255,255,255,.06); font-weight: 600;
       position: sticky; top: 0; }
  tbody tr:nth-child(2n) { background: rgba(255,255,255,.025); }
  .num { text-align: right; font-variant-numeric: tabular-nums; }
  .k { color: #9ecbff; } .str { color: #b5e8a9; }
  .lit { color: var(--c-clay); } .n { color: #e8c07d; }
  .note { color: var(--c-muted); font-size: .8rem; margin-top: .8rem; }
  .muted { color: var(--c-muted); }
  th.key { font-weight: 600; white-space: nowrap; text-align: left;
           background: rgba(255,255,255,.04); position: static; }
  h2 { font-size: .95rem; font-weight: 600; margin: 1.1rem 0 .35rem;
       color: var(--c-muted); text-transform: uppercase;
       letter-spacing: .04em; }
  /* A heading for the notes belonging to one row of the table above it.
     Subordinate to h2 by every means available -- smaller, dimmer, not
     uppercase -- because the browser default made it the loudest thing on
     a page whose headings are otherwise deliberately quiet. */
  h3 { font-size: .85rem; font-weight: 600; margin: .9rem 0 .3rem;
       color: var(--c-muted); opacity: .85; padding-left: .75rem;
       border-left: 2px solid rgba(255,255,255,.12); }
  h3 + table { margin-left: .75rem; }
  /* Notes on the document, as in a session's web tab: select a passage, say
     what you want done with it, and the notes go together as one message --
     here to a session you choose, since a file has no message box of its
     own. A column beside the document when the window has room; on a phone
     a sheet over its foot, with the document padded so its end can still be
     scrolled clear of it. */
  .gone { display: none !important; }
  #cmts { flex: 0 0 19rem; min-width: 0; box-sizing: border-box; overflow-y: auto;
          overscroll-behavior: contain; border-left: 1px solid var(--c-line);
          padding: .5rem .55rem 2rem; }
  @media (max-width: 900px) {
    #cmts { position: fixed; left: 0; right: 0; bottom: 0; z-index: 15;
            max-height: 45vh; border-left: 0; background: var(--c-bg);
            border-top: 1px solid var(--c-line-strong);
            padding-bottom: calc(.6rem + env(safe-area-inset-bottom)); }
    body.notes main { padding-bottom: 48vh; }
  }
  @media (max-width: 700px) {
    body.tree #cmts, body.tree #cmtbar { display: none !important; }
  }
  .cmt, #cmtnew { border: 1px solid var(--c-line-strong); border-radius: 8px;
                  padding: .4rem .55rem; margin-bottom: .4rem;
                  background: var(--c-raised); font-size: .85rem; position: relative; }
  .cmt .q, #cmtq { display: block; border-left: 3px solid var(--c-accent);
                   padding-left: .45rem; margin: 0 1.2rem .3rem 0; color: var(--c-muted);
                   font-size: .8rem; max-height: 4.3em; overflow: hidden;
                   overflow-wrap: anywhere; }
  .cmt .q { cursor: pointer; }
  .cmt .x { position: absolute; top: 3px; right: 4px; padding: 0 .4rem; }
  .cmt .t { white-space: pre-wrap; overflow-wrap: anywhere; }
  .cmt .t:empty { display: none; }
  .cmt .ed { margin-top: .3rem; padding: .1rem .5rem; font-size: .7rem; }
  .cmt .tag, #cmtnew .tag { display: inline-block; margin-bottom: .25rem; font-size: .68rem;
                            font-weight: 700; letter-spacing: .02em; color: var(--c-accent); }
  .cmt.k-wrong .tag, .cmt.k-needsfix .tag { color: var(--c-clay); }
  .cmt.k-wrong .q, .cmt.k-needsfix .q { border-left-color: var(--c-clay); }
  #cmtbar { position: fixed; z-index: 30; display: flex; gap: .3rem; flex-wrap: wrap;
            padding: .3rem; border-radius: 12px; background: #26262c;
            border: 1px solid var(--c-line-strong); box-shadow: 0 6px 20px rgba(0,0,0,.5); }
  #cmtbar:not(.low) { flex-direction: column; }
  #cmtbar.low { left: 8px; right: 8px; justify-content: center; }
  #cmtbar button { padding: .4rem .7rem; font-size: .8rem; }
  #cmtbar.low button { flex: 1 1 auto; padding: .55rem .4rem; }
  #cmtbar button[data-k="wrong"], #cmtbar button[data-k="needsfix"] { color: var(--c-clay); }
  #cmttext { display: block; width: 100%; box-sizing: border-box; resize: vertical;
             font: 14px/1.4 var(--c-font); color: var(--c-text);
             background: var(--c-bg); border: 1px solid var(--c-line-strong);
             border-radius: 8px; padding: .4rem .5rem; }
  #cmttext:focus { outline: none; border-color: var(--c-accent); }
  .cmtrow { display: flex; gap: .4rem; justify-content: flex-end; align-items: center;
            margin-top: .35rem; }
  /* The choice on a line of its own, Send under it: side by side in a
     19rem column the label wrapped and the list showed half a name. */
  #cmtfoot label { font-size: .78rem; color: var(--c-muted); white-space: nowrap; }
  #cmtto { flex: 1 1 auto; min-width: 0; padding: .35rem .4rem; }
  #cmtwhy { display: block; font-size: .72rem; color: var(--c-muted); text-align: right;
            min-height: 1em; }
  #cmtadd, #cmtsend { background: var(--c-accent); color: #0b1a2a; border: 0;
                      padding: .35rem .7rem; }
  #cmtsend:disabled { opacity: .45; cursor: default; }
  #cmtmsg { font-size: .8rem; color: var(--c-muted); margin-top: .4rem;
            overflow-wrap: anywhere; }
  #cmtmsg.bad { color: var(--c-clay); }
  #cmtmsg:empty { display: none; }
  __EXTRA__
</style></head><body>
<header>
  __HOMELINK__
  <button id="treebtn" type="button" title="files">__FILESICON__</button>
  <button id="sorttime" type="button" title="newest first">&darr;&#9719;</button>
  <button id="sortname" type="button" title="A to Z">&darr;A-Z</button>
  <select id="root" title="location">__ROOTS__</select>
  <button id="revealbtn" type="button"
          title="find this file in the tree">⇄ find</button>
  <span class="n">__NAME__</span><span class="s">__SIZE__</span>
  <a href="__RAW__">__RAWLABEL__</a><span class="p">__PATH__</span>
  <span id="modes">
    <button id="readbtn" type="button" title="reader — one column, set for reading">
      <svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true">
        <rect x="3.2" y="1.6" width="9.6" height="12.8" rx="1.4"
              fill="none" stroke="currentColor" stroke-width="1.2"/>
        <path d="M5.4 5h5.2M5.4 7.6h5.2M5.4 10.2h3.4" stroke="currentColor"
              stroke-width="1.2" stroke-linecap="round"/>
      </svg>
    </button>
    <button id="midbtn" type="button" title="wider column — a page and a half">
      <svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true">
        <rect x="1.4" y="2.8" width="13.2" height="10.4" rx="1.4"
              fill="none" stroke="currentColor" stroke-width="1.2"/>
        <path d="M3.6 6h8.8M3.6 8.5h8.8M3.6 11h6" stroke="currentColor"
              stroke-width="1.2" stroke-linecap="round"/>
      </svg>
    </button>
    <button id="widebtn" type="button" title="full width — use the whole window">
      <svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"
           fill="none" stroke="currentColor" stroke-width="1.3"
           stroke-linecap="round" stroke-linejoin="round">
        <path d="M6.2 2.2H2.2v4M9.8 2.2h4v4M6.2 13.8H2.2v-4M9.8 13.8h4v-4"/>
        <path d="M5.6 5.6 2.6 2.6M10.4 5.6l3-3M5.6 10.4l-3 3M10.4 10.4l3 3"/>
      </svg>
    </button>
  </span>
</header>
<div id="body"><nav id="tree"></nav><div id="grip"></div><main>__BODY__</main>
<aside id="cmts" class="gone" aria-label="notes on this document">
  <div id="cmtnew" class="gone">
    <span id="cmtkind" class="tag"></span>
    <div id="cmtq"></div>
    <textarea id="cmttext" rows="2" spellcheck="true" placeholder="your question"
              aria-label="a note on the selected text"></textarea>
    <div class="cmtrow"><button id="cmtcancel" type="button">Cancel</button>
      <button id="cmtadd" type="button">Add</button></div>
  </div>
  <div id="cmtlist"></div>
  <div id="cmtfoot" class="gone">
    <div class="cmtrow"><label for="cmtto">send to</label>
      <select id="cmtto" aria-label="the session these notes go to"></select></div>
    <span id="cmtwhy"></span>
    <div class="cmtrow"><button id="cmtsend" type="button" disabled>Send notes</button></div>
  </div>
  <div id="cmtmsg" role="status"></div>
</aside></div>
<div id="cmtbar" class="gone" role="toolbar" aria-label="on the selected text">
  <button type="button" class="main" data-k="ask">Ask</button>
  <button type="button" class="main" data-k="explain">Explain</button>
  <button type="button" class="main" data-k="expand">Expand</button>
  <button type="button" class="main" data-k="fix">Fix</button>
  <button type="button" class="main" data-k="mark">Mark ▾</button>
  <button type="button" class="mark gone" data-k="back" aria-label="back">‹</button>
  <button type="button" class="mark gone" data-k="wrong">Incorrect</button>
  <button type="button" class="mark gone" data-k="needsfix">Needs fixing</button>
</div>
<div id="tip" hidden></div>
<script>
let HERE = __HERE__;
// Where a note on this document goes unless you say otherwise: the session
// that last wrote it, or one working in its folder. Worked out by the server
// for each document shown, this one and any swapped in after it.
let SESSION = __SESSION__;
const HOMEDIR = __HOMEDIR__;
const HEREDIR = __HEREDIR__;
// A document opens at its beginning. The browser otherwise restores where
// the last one was left, which for a long file is somewhere in the middle of
// a document you have never seen.
try { history.scrollRestoration = "manual"; } catch (e) { /* older browser */ }
const mainEl = document.querySelector("main");
if (mainEl) mainEl.scrollTop = 0;
window.addEventListener("pageshow", () => { if (mainEl) mainEl.scrollTop = 0; });
const treeEl = document.getElementById("tree");
const treeBtn = document.getElementById("treebtn");
const rootSel = document.getElementById("root");

// Shown or hidden per browser, so it is a choice made once. Off by default:
// most of the time this page is opened to read one document.
function setTree(on) {
  document.body.classList.toggle("tree", on);
  treeBtn.classList.toggle("on", on);
  try { localStorage.setItem("roost.tree", on ? "1" : "0"); } catch (e) {}
  if (on && !treeEl.dataset.loaded) openTo(HEREDIR);
}
try { if (localStorage.getItem("roost.tree") === "1") setTree(true); }
catch (e) { /* private mode */ }
// Arriving from the dashboard's files icon: the tree is what was asked for.
if (new URL(window.location).searchParams.get("tree") === "1") setTree(true);
treeBtn.onclick = () => setTree(!document.body.classList.contains("tree"));

// Declared up here, not beside the sort helpers below: paintSort() runs at
// once and a `let` read before its declaration is a ReferenceError that
// kills the rest of the script.
let byTime = true;
try { byTime = localStorage.getItem("roost.sort") !== "name"; } catch (e) {}

// Two buttons rather than one that changes meaning: which order is in force
// is then visible without reading the label and working out whether it says
// what you have or what you would get.
const sortTime = document.getElementById("sorttime");
const sortName = document.getElementById("sortname");
let hereDir = HEREDIR;                    // the folder the tree is showing
function paintSort() {
  sortTime.classList.toggle("on", byTime);
  sortName.classList.toggle("on", !byTime);
}
paintSort();
// Find the open document in the tree again. After walking a long tree, or
// switching roots, the file you are reading is somewhere off-screen or in a
// branch that is no longer expanded; this puts the tree back around it.
const revealBtn = document.getElementById("revealbtn");
revealBtn.onclick = async () => {
  setTree(true);
  const root = await rootFor(HERE);
  if (root && rootSel.value !== root) rootSel.value = root;
  treeEl.dataset.loaded = "";
  await openTo(hereDir);
  const hit = treeEl.querySelector(".n.here");
  if (!hit) return;
  hit.classList.remove("found");
  void hit.offsetWidth;                  // restart the animation
  hit.classList.add("found");
};

// Which root the open document sits under, asked of the server so that the
// answer is the same innermost-root rule the rest of the viewer uses.
async function rootFor(path) {
  try {
    const d = await listDir(hereDir);
    return d.root || "";
  } catch (e) { return ""; }
}

function setSort(wantTime) {
  if (byTime === wantTime) return;
  byTime = wantTime;
  try { localStorage.setItem("roost.sort", byTime ? "time" : "name"); } catch (e) {}
  paintSort();
  sortRows();
  // The tree is rebuilt rather than shuffled: a row and the box holding its
  // children are siblings, so reordering one without the other is how a
  // folder ends up with somebody else's contents under it.
  if (treeEl.dataset.loaded) { treeEl.dataset.loaded = ""; openTo(hereDir); }
}
sortTime.onclick = () => setSort(true);
sortName.onclick = () => setSort(false);

// Reading width. A document opens in one column set for reading; the other
// button gives the window back, for a table that does not fit or a screen
// you would rather fill.
const widthBtn = { read: document.getElementById("readbtn"),
                   mid: document.getElementById("midbtn"),
                   wide: document.getElementById("widebtn") };
let width = "read";
try {
  const w = localStorage.getItem("roost.width");
  if (w === "read" || w === "mid" || w === "wide") width = w;
  else if (localStorage.getItem("roost.wide") === "1") width = "wide";  // older
} catch (e) {}
function paintWidth() {
  document.body.classList.toggle("mid", width === "mid");
  document.body.classList.toggle("wide", width === "wide");
  for (const k in widthBtn) widthBtn[k].classList.toggle("on", k === width);
}
paintWidth();
function setWidth(w) {
  if (width === w) return;
  width = w;
  try { localStorage.setItem("roost.width", w); } catch (e) {}
  paintWidth();
}
for (const k in widthBtn) widthBtn[k].onclick = () => setWidth(k);

// Dragging the divider. Pointer events rather than mouse events so a touch
// drag works the same, and pointer capture so a fast drag that leaves the
// 5px handle keeps resizing instead of stopping dead.
const grip = document.getElementById("grip");
const TREE_MIN = 140, TREE_DEF = 272;      // 17rem, the width it opens at
function treeWidth(px) {
  const max = Math.max(TREE_MIN, window.innerWidth - 220);   // leave a document
  const w = Math.round(Math.min(max, Math.max(TREE_MIN, px)));
  document.documentElement.style.setProperty("--treew", w + "px");
  return w;
}
try {
  const w = parseInt(localStorage.getItem("roost.treew"), 10);
  if (w > 0) treeWidth(w);
} catch (e) {}
grip.addEventListener("pointerdown", (e) => {
  e.preventDefault();
  const x0 = e.clientX, w0 = treeEl.getBoundingClientRect().width;
  grip.setPointerCapture(e.pointerId);
  grip.classList.add("drag");
  document.body.classList.add("grabbing");
  let w = w0;
  const move = (ev) => { w = treeWidth(w0 + ev.clientX - x0); };
  const done = () => {
    grip.removeEventListener("pointermove", move);
    grip.removeEventListener("pointerup", done);
    grip.removeEventListener("pointercancel", done);
    grip.classList.remove("drag");
    document.body.classList.remove("grabbing");
    try { localStorage.setItem("roost.treew", String(w)); } catch (e) {}
  };
  grip.addEventListener("pointermove", move);
  grip.addEventListener("pointerup", done);
  grip.addEventListener("pointercancel", done);
});
// Double-click fits the column to the longest name on screen, the way an
// editor does — one gesture for the case the drag exists to solve.
grip.addEventListener("dblclick", () => {
  let want = 0;
  for (const n of treeEl.querySelectorAll(".n")) {
    const nm = n.querySelector(".nm");
    if (nm) want = Math.max(want, n.offsetLeft + nm.scrollWidth + 28);
  }
  const w = treeWidth(want || TREE_DEF);
  try { localStorage.setItem("roost.treew", String(w)); } catch (e) {}
});

// --- ordering ----------------------------------------------------------
// Newest first, by default, with folders and files in one sequence: when
// you are looking for what you were last working on, "is this a folder" is
// not the question you are asking. A folder's time is the newest thing
// anywhere inside it, which the server works out. The other order is the
// usual one for a tree: folders first, then A to Z.
// Code-point order, not locale order: localeCompare ignores leading
// punctuation, which put __pycache__ above .claude and disagreed with the
// order the server sends.
function cmp(a, b) { return a < b ? -1 : a > b ? 1 : 0; }

function sortEntries(list) {
  return list.slice().sort(byTime
    ? (a, b) => (b.mt || 0) - (a.mt || 0) ||
                cmp(a.name.toLowerCase(), b.name.toLowerCase())
    : (a, b) => (a.dir ? 0 : 1) - (b.dir ? 0 : 1) ||
                cmp(a.name.toLowerCase(), b.name.toLowerCase()));
}

// The folder listing is a table the server already rendered, so it is
// reordered in place rather than fetched again. The ".." row carries no
// timestamp and is left where it is.
function sortRows() {
  const tb = mainPane.querySelector("table tbody");
  if (!tb) return;
  const rows = Array.from(tb.querySelectorAll("tr[data-mt]"));
  if (rows.length < 2) return;
  const nm = (r) => (r.cells[1].textContent || "").toLowerCase();
  rows.sort(byTime
    ? (a, b) => (+b.dataset.mt) - (+a.dataset.mt) || cmp(nm(a), nm(b))
    : (a, b) => (+b.dataset.dir) - (+a.dataset.dir) || cmp(nm(a), nm(b)));
  for (const r of rows) tb.appendChild(r);
}

async function listDir(path) {
  const r = await fetch("api/tree?path=" + encodeURIComponent(path));
  if (!r.ok) throw new Error(r.status);
  return r.json();
}

// Extension -> (family, glyph). Anything unlisted gets the quiet default,
// which is most of a tree and should look like it.
const ICONS = {
  md: ["doc", "≡"], markdown: ["doc", "≡"], txt: ["doc", "≡"],
  rst: ["doc", "≡"], adoc: ["doc", "≡"], tex: ["doc", "≡"], pdf: ["doc", "≡"],
  json: ["data", "{}"], yaml: ["data", "{}"], yml: ["data", "{}"],
  toml: ["data", "{}"], csv: ["data", "▦"], tsv: ["data", "▦"],
  jsonl: ["data", "{}"], lock: ["data", "{}"], ini: ["data", "{}"],
  sh: ["sh", "$"], bash: ["sh", "$"], zsh: ["sh", "$"], fish: ["sh", "$"],
  py: ["code", "◇"], js: ["code", "◇"], ts: ["code", "◇"], tsx: ["code", "◇"],
  jsx: ["code", "◇"], c: ["code", "◇"], h: ["code", "◇"], cpp: ["code", "◇"],
  rs: ["code", "◇"], go: ["code", "◇"], java: ["code", "◇"],
  html: ["code", "◇"], css: ["code", "◇"], sql: ["code", "◇"],
  v: ["code", "◇"], sv: ["code", "◇"], vhd: ["code", "◇"],
  png: ["img", "▣"], jpg: ["img", "▣"], jpeg: ["img", "▣"], gif: ["img", "▣"],
  webp: ["img", "▣"], svg: ["img", "▣"], mp4: ["img", "▣"],
  pem: ["key", "⚿"], key: ["key", "⚿"], crt: ["key", "⚿"], cert: ["key", "⚿"],
  gz: ["arch", "▤"], zip: ["arch", "▤"], tar: ["arch", "▤"], xz: ["arch", "▤"],
};

function iconFor(e) {
  if (e.dir) return ["dir", "▬"];
  const dot = e.name.lastIndexOf(".");
  const ext = dot > 0 ? e.name.slice(dot + 1).toLowerCase() : "";
  return ICONS[ext] || ["none", "·"];
}

// --- what a row is ------------------------------------------------------
// A tree shows names; a path in this dashboard belongs to a session and to a
// repository, and neither is visible from a name. The box says all of it, on
// hover, without a click that would navigate away from what you are reading.
const tip = document.getElementById("tip");
let tipTimer = null, tipFor = null;

function when(mt) {
  if (!mt) return "unknown";
  const d = new Date(mt * 1000), p = (n) => String(n).padStart(2, "0");
  return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate())
       + " " + p(d.getHours()) + ":" + p(d.getMinutes());
}

// "2026-09-11 04:33" answers when; "(21 minutes ago)" answers whether it is
// still warm, which is usually the actual question.
function ago(mt) {
  if (!mt) return "";
  let s = Math.round(Date.now() / 1000 - mt);
  const ahead = s < 0;
  s = Math.abs(s);
  const say = (n, u) => n + " " + u + (n === 1 ? "" : "s");
  let t;
  if (s < 45) t = "moments";
  else if (s < 5400) t = say(Math.round(s / 60), "minute");      // under 90m
  else if (s < 129600) t = say(Math.round(s / 3600), "hour");    // under 36h
  else if (s < 2592000) t = say(Math.round(s / 86400), "day");   // under 30d
  else if (s < 31536000) t = say(Math.round(s / 2592000), "month");
  else t = say(Math.round(s / 31536000), "year");
  return ahead ? "in " + t : t + " ago";
}

function short(p) { return p.startsWith(HOMEDIR) ? "~" + p.slice(HOMEDIR.length) : p; }

// The path of `p` inside `base`, or "" when that says nothing new.
function under(p, base) {
  if (!base) return "";
  const b = base.replace(/[/]+$/, "");
  if (p === b || !p.startsWith(b + "/")) return "";
  return p.slice(b.length + 1);
}

function tipRow(label, value, dim) {
  if (!value) return "";
  return '<div><i>' + label + '</i><span>'
       + (dim ? '<em>' + esc(dim) + '</em> ' : "") + esc(value) + '</span></div>';
}

function esc(t) {
  return String(t).replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function showTip(node, e, w) {
  tip.innerHTML =
      "<b>" + esc(short(e.path)) + "</b>"
    + tipRow("modified", when(e.mt) + (e.mt ? " (" + ago(e.mt) + ")" : ""))
    + tipRow("size", e.dir ? "" : sizeOf(e.size))
    + tipRow("session", w.sess ? (w.sess + " \u00b7 " + short(w.sroot))
                               : "not a session folder")
    // The path within each, worked out here rather than sent: the row knows
    // its own absolute path, and the folder's answer covers every row in it.
    + (w.sess ? tipRow("", under(e.path, w.sroot)) : "")
    + tipRow("git", w.git ? short(w.git) : "not in a repository")
    + tipRow("", under(e.path, w.git))
    + tipRow("branch", w.branch)
    + tipRow("worktree", w.wt === "linked"
        ? ("linked \u00b7 of " + short(w.main || "?"))
        : (w.wt === "main" ? "the repository's own" : ""))
    // Last, and asked for only when the box opens, for this one row: it
    // costs the server a few git invocations, which is fine once and
    // hopeless for a listing. Filled in when it lands, if the pointer has
    // not moved on.
    + '<div><i>state</i><span id="tipstate">checking\u2026</span></div>';
  tip.hidden = false;
  askState(node, e.path);
  const r = node.getBoundingClientRect(), t = tip.getBoundingClientRect();
  // Beside the row, and inside the window: on a narrow screen the box is
  // wider than the tree, and off the right edge is no use to anybody.
  let x = Math.min(r.right + 8, window.innerWidth - t.width - 8);
  let y = Math.min(r.top, window.innerHeight - t.height - 8);
  tip.style.left = Math.max(8, x) + "px";
  tip.style.top = Math.max(8, y) + "px";
}

const stateCache = new Map();

function setState(node, text) {
  if (tipFor !== node) return;            // the pointer has moved on
  const el = document.getElementById("tipstate");
  if (el) el.textContent = text;
}

function askState(node, path) {
  if (stateCache.has(path)) { setState(node, stateCache.get(path)); return; }
  fetch("api/gitstate?path=" + encodeURIComponent(path))
    .then((r) => (r.ok ? r.json() : null))
    .then((j) => {
      const t = (j && j.state) || "unknown";
      stateCache.set(path, t);
      setState(node, t);
    }, () => setState(node, "unknown"));
}

function hideTip() {
  clearTimeout(tipTimer);
  tipTimer = null; tipFor = null;
  tip.hidden = true;
}

function sizeOf(n) {
  if (!n) return "";
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
  return (n / 1048576).toFixed(1) + " MB";
}

function armTip(node, e, folder) {
  node.addEventListener("pointerenter", (ev) => {
    if (ev.pointerType === "touch") return;   // a finger has no hover
    clearTimeout(tipTimer);
    tipFor = node;
    tipTimer = setTimeout(() => {
      if (tipFor === node) showTip(node, e, e.w || folder);
    }, 280);
  });
  node.addEventListener("pointerleave", hideTip);
}

function nodeRow(e, depth, folder) {
  const n = document.createElement("div");
  n.className = "n" + (e.path === HERE ? " here" : "")
              + (e.name.startsWith(".") ? " hidden" : "");
  n.dataset.path = e.path;
  const tw = document.createElement("span");
  tw.className = "tw";
  tw.textContent = e.dir ? "▸" : "";        // a twisty only where it turns
  const [fam, glyph] = iconFor(e);
  const ic = document.createElement("span");
  ic.className = "ic ic-" + fam;
  ic.textContent = glyph;
  const nm = document.createElement("span");
  nm.className = "nm";
  nm.textContent = e.name;
  n.append(tw, ic, nm);
  armTip(n, e, folder || {});
  n.onclick = async (ev) => {
    hideTip();
    ev.stopPropagation();
    if (!e.dir) { loadDoc(e.path, true); return; }
    const box = n.nextElementSibling;
    if (box && box.classList.contains("kids")) {   // already open: fold it
      box.remove(); tw.textContent = "▸"; return;
    }
    tw.textContent = "▾";
    const kids = document.createElement("div");
    kids.className = "kids";
    n.after(kids);
    try {
      const d = await listDir(e.path);
      for (const c of sortEntries(d.entries))
        kids.appendChild(nodeRow(c, depth + 1, d.where));
    } catch (err) { kids.textContent = " (unreadable)"; }
  };
  return n;
}

// --- keeping the tree current --------------------------------------------
// The tree is fetched when it is opened and never again, which is fine for
// names and wrong for times: sorted newest-first, a folder these agents are
// writing into is out of date within a minute, and the file that was just
// written sits wherever it happened to be when the branch was drawn.
//
// So it is rebuilt on a timer, and on coming back to the tab. Rebuilt rather
// than patched, because a row and the box holding its children are siblings
// and reordering one without the other puts somebody else's files under a
// folder -- but the branches you had open are reopened and the scroll is put
// back, so it should read as nothing having happened.
let treeTouched = 0;
["pointerdown", "wheel", "scroll", "touchstart"].forEach((ev) =>
  treeEl.addEventListener(ev, () => { treeTouched = Date.now(); },
                          { passive: true }));

async function refreshTree() {
  if (!document.body.classList.contains("tree")) return;
  if (!treeEl.dataset.loaded) return;
  if (Date.now() - treeTouched < 4000) return;   // not under a moving finger
  const open = [...treeEl.querySelectorAll(".n")]
      .filter((n) => n.querySelector(".tw") &&
                     n.querySelector(".tw").textContent === "\u25be")
      .map((n) => n.dataset.path);
  const top = treeEl.scrollTop;
  treeEl.dataset.loaded = "";
  await openTo(hereDir);
  // Parents before children, or a child's row does not exist yet.
  for (const p of open.sort((a, b) => a.length - b.length)) {
    const row = [...treeEl.querySelectorAll(".n")]
        .find((n) => n.dataset.path === p);
    const tw = row && row.querySelector(".tw");
    if (tw && tw.textContent === "\u25b8") row.click();
  }
  treeEl.scrollTop = top;
}
setInterval(refreshTree, 30000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refreshTree();
});

// Open straight to the folder the document is in, with its ancestors
// expanded, so the tree arrives showing where you already are.
async function openTo(dir) {
  treeEl.dataset.loaded = "1";
  treeEl.innerHTML = "";
  let d;
  try { d = await listDir(dir); }
  catch (e) { treeEl.textContent = " (cannot read that folder)"; return; }
  rootSel.value = d.root || rootSel.value;
  const chain = [];
  let cur = d;
  while (cur.parent) {                      // walk up to the root
    chain.unshift(cur);
    try { cur = await listDir(cur.parent); } catch (e) { break; }
  }
  chain.unshift(cur);
  let host = treeEl;
  for (let i = 0; i < chain.length; i++) {
    const lvl = chain[i], next = chain[i + 1];
    let branch = null;
    for (const e of sortEntries(lvl.entries)) {
      const row = nodeRow(e, 0, lvl.where);
      host.appendChild(row);
      if (next && e.path === next.path) branch = row;   // came down here
    }
    // Descend only once this level is fully drawn. Switching hosts inside
    // the loop put every sibling that came AFTER the branch inside the
    // branch's own box: in a folder of 730 entries whose second row is the
    // one you came down, the 728 below it were rendered as that folder's
    // children, and the folder's real contents ended up beneath them --
    // which is why a file written a minute ago appeared at the bottom of
    // the tree with the sort working perfectly.
    if (!branch) break;
    branch.querySelector(".tw").textContent = "\u25be";
    const kids = document.createElement("div");
    kids.className = "kids";
    branch.after(kids);
    host = kids;
  }
  // Move the tree only. scrollIntoView walks up and scrolls whatever else
  // it finds on the way, which is how landing on a file near the bottom of
  // the tree arrived with the document already scrolled down.
  const here = treeEl.querySelector(".n.here");
  if (here) treeEl.scrollTop = Math.max(0, here.offsetTop - treeEl.clientHeight / 2);
}

rootSel.onchange = () => { treeEl.dataset.loaded = ""; openTo(rootSel.value); };

// --- swapping the document without reloading the page --------------------
// Following a file link used to reload everything: the tree was rebuilt,
// every folder you had opened folded again, and the scroll position went
// back to the top of a tree you had walked down. Only the document actually
// changes, so only the document is replaced.
const mainPane = document.querySelector("main");
const hdrName = document.querySelector("header .n");
const hdrSize = document.querySelector("header .s");
const hdrPath = document.querySelector("header .p");
const hdrRaw = document.querySelector('header a[href^="file?"]');
const extraStyle = document.createElement("style");
extraStyle.nonce = (document.currentScript || {}).nonce || "";
document.head.appendChild(extraStyle);

function markHere(path) {
  HERE = path;
  for (const n of treeEl.querySelectorAll(".n.here")) n.classList.remove("here");
  const hit = treeEl.querySelector('.n[data-path="' + CSS.escape(path) + '"]');
  if (hit) hit.classList.add("here");
}

async function loadDoc(path, push, raw) {
  let d;
  try {
    const r = await fetch("api/doc?path=" + encodeURIComponent(path)
                          + (raw ? "&raw=1" : ""));
    d = await r.json();
  } catch (e) {
    window.location = "file?path=" + encodeURIComponent(path);   // let the
    return;                                                      // browser try
  }
  if (d.kind === "raw") { window.location = d.url; return; }     // an image
  if (d.error || !d.body) {
    window.location = "file?path=" + encodeURIComponent(path);
    return;
  }
  extraStyle.textContent = d.extra || "";
  mainPane.innerHTML = d.body;
  hdrName.textContent = d.name;
  hdrSize.textContent = d.size;
  hdrPath.innerHTML = d.crumbs;          // built and escaped by the server
  hdrRaw.href = d.raw;
  hdrRaw.textContent = d.rawlabel;
  document.title = d.name;
  mainPane.scrollTop = 0;                // a document opens at its beginning
  typeset(mainPane);
  paint(mainPane);
  sortRows();                            // a folder arrives in name order
  hereDir = d.dir || hereDir;
  markHere(d.path);
  cmtDoc(d.session);                     // this document's notes, and its session
  if (push !== false) {
    history.pushState({ path: d.path, raw: !!raw }, "",
                      "file?path=" + encodeURIComponent(d.path)
                      + (raw ? "&view=source" : ""));
  }
}

// A link to something on this machine swaps the pane; raw, and anything
// else, is left to the browser.
function interceptLinks(scope) {
  scope.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("a");
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey || a.target === "_blank") return;
    const href = a.getAttribute("href") || "";
    // "raw" swaps the source into this page rather than opening a bare
    // text/plain document somewhere else: same tree, same place in it, and
    // the link becomes the way back.
    const RAW = "file?raw=1&path=";
    if (href.startsWith(RAW)) {
      e.preventDefault();
      loadDoc(decodeURIComponent(href.slice(RAW.length)), true, true);
      return;
    }
    if (!href.startsWith("file?path=")) return;
    e.preventDefault();
    loadDoc(decodeURIComponent(href.slice("file?path=".length)), true);
  });
}
interceptLinks(mainPane);
interceptLinks(document.querySelector("header"));

if (new URL(window.location).searchParams.get("view") === "source") {
  loadDoc(HERE, false, true);
}

window.addEventListener("popstate", (e) => {
  const u = new URL(window.location);
  const path = (e.state && e.state.path) || u.searchParams.get("path");
  const raw = (e.state && e.state.raw) || u.searchParams.get("view") === "source";
  if (path) loadDoc(path, false, raw);
});


__COPYJS__

// Colour the code once the highlighter has arrived. Optional in the same
// way the maths is: without it the source is still there, in a monospace
// font, perfectly readable — just grey.
// highlight.js ships no Lean, and Lean is what many documents here are
// written around. A small grammar of its own: comments (nested, the way Lean
// nests them), strings, the words that open a declaration, and the tactics
// that fill a proof.
function registerLean() {
  if (!window.hljs || hljs.getLanguage("lean")) return;
  hljs.registerLanguage("lean", (hljs) => ({
    name: "Lean",
    keywords: {
      keyword:
        "import export open namespace section end variable variables universe "
        + "noncomputable private protected partial unsafe mutual macro macro_rules "
        + "syntax notation infix infixl infixr prefix postfix set_option attribute "
        + "def abbrev theorem lemma example instance class structure inductive "
        + "deriving extends where with fun let rec have show from suffices calc "
        + "match do if then else return try catch for in at by axiom opaque "
        + "local scoped",
      built_in:
        "Type Sort Prop Nat Int Rat Real Complex Bool Char String List Array "
        + "Option Except Id IO Unit Empty Sigma Subtype Set Finset Matrix Fin "
        + "Function Decidable",
      literal: "true false none some"
    },
    contains: [
      hljs.COMMENT("/-", "-/", { contains: ["self"] }),
      hljs.COMMENT("--", "$"),
      { className: "string", begin: /"/, end: /"/, contains: [{ begin: /\\./ }] },
      { className: "meta", begin: /@\\[/, end: /\\]/ },
      { className: "symbol", begin: /`+[A-Za-z_][A-Za-z0-9_.']*/ },
      { className: "built_in", begin: TACTICS },
      hljs.C_NUMBER_MODE
    ]
  }));
}
// The tactics, as one alternation: a proof is mostly these, and reading it
// is mostly telling them from the terms they act on.
const TACTICS = new RegExp("\\\\b(" + [
  "simp", "simpa", "simp_all", "rw", "rwa", "rfl", "exact", "apply", "intro",
  "intros", "refine", "constructor", "cases", "rcases", "rintro", "obtain",
  "induction", "omega", "decide", "native_decide", "linarith", "nlinarith",
  "positivity", "polyrith", "ring", "ring_nf", "field_simp", "norm_num",
  "norm_cast", "push_cast", "gcongr", "aesop", "tauto", "trivial",
  "contradiction", "assumption", "use", "ext", "funext", "congr", "subst",
  "unfold", "dsimp", "change", "specialize", "generalize", "conv", "sorry",
  "admit", "all_goals", "any_goals", "repeat", "first"
].join("|") + ")\\\\b");

function paint(root) {
  if (!window.hljs) return;
  registerLean();
  for (const el of (root || document).querySelectorAll(
         "pre.src code:not([data-hl]), pre.code:not([data-hl])")) {
    el.dataset.hl = "1";
    try { hljs.highlightElement(el); } catch (e) { /* leave it plain */ }
  }
}

// --- notes on the document ------------------------------------------------
// The same notes as on a conversation, on a file: select a passage, say what
// you want done with it, keep reading, and send them together. A document
// has no session of its own to send to, so the notes carry a choice of one
// -- offered as the session that wrote the file, or one working in its
// folder -- and go through the route a session's message box uses, so the
// agent gets them exactly as if they had been typed there. Kept on this
// device, per file, until sent.
const COARSE = matchMedia("(pointer: coarse)").matches;
const CMT_KINDS = {
  ask:      { label: "Ask",          says: "Question about" },
  explain:  { label: "Explain",      says: "Explain this" },
  expand:   { label: "Expand",       says: "Expand on this" },
  fix:      { label: "Fix",          says: "Fix this" },
  wrong:    { label: "Incorrect",    says: "This is incorrect -- check it and correct it" },
  needsfix: { label: "Needs fixing", says: "This needs fixing" },
};
const cmtsEl = document.getElementById("cmts"), cmtNew = document.getElementById("cmtnew");
const cmtQ = document.getElementById("cmtq"), cmtText = document.getElementById("cmttext");
const cmtKindEl = document.getElementById("cmtkind"), cmtList = document.getElementById("cmtlist");
const cmtFoot = document.getElementById("cmtfoot"), cmtTo = document.getElementById("cmtto");
const cmtWhy = document.getElementById("cmtwhy"), cmtMsg = document.getElementById("cmtmsg");
const cmtSendBtn = document.getElementById("cmtsend"), cmtBar = document.getElementById("cmtbar");
const NL = String.fromCharCode(10);
let comments = [], selQuote = "";
let peers = null, peersAt = 0;        // the sessions that can take a message
let picked = "";                      // a target chosen by hand, for this document
let cmtSending = false;

function cmtKey() { return "roost.fnotes." + HERE; }
function cmtLoad() {
  comments = [];
  try { comments = JSON.parse(localStorage.getItem(cmtKey()) || "[]"); } catch (e) {}
  if (!Array.isArray(comments)) comments = [];
}
function cmtSave() {
  try {
    if (comments.length) localStorage.setItem(cmtKey(), JSON.stringify(comments));
    else localStorage.removeItem(cmtKey());
  } catch (e) {}
}
// A phone, or a window too narrow for a third column.
function cmtNarrow() { return COARSE || window.innerWidth <= 900; }

function cmtSay(text, bad, href) {
  cmtMsg.textContent = text || "";
  cmtMsg.classList.toggle("bad", !!bad);
  if (text && href) {
    const a = document.createElement("a");
    a.href = href; a.textContent = "open";
    cmtMsg.append(" \\u2014 ", a);
  }
}

// The choice of session. The server's default first, with its reason beside
// it; then whatever else is running. Nothing chosen, nothing sent.
async function cmtPeers() {
  peersAt = Date.now();
  try {
    const r = await fetch("api/peers", { cache: "no-store" });
    if (!r.ok) throw new Error("HTTP " + r.status);
    const j = await r.json();
    peers = Array.isArray(j) ? j.map((x) => x && x.name).filter(Boolean) : [];
    peersErr = false;
  } catch (e) {
    // Said, and asked again (docs/async.md, rule 7): dropped, the list
    // read "no session is running" while a dozen were.
    peers = peers || [];
    peersErr = true;
    setTimeout(cmtPeers, 5000);
  }
  cmtTargets();
}
let peersErr = false;
function cmtTargets() {
  const s = SESSION || {}, def = s.default || "";
  const names = [];
  for (const n of [def].concat(s.here || [],
       (peers || []).slice().sort((a, b) => cmp(a.toLowerCase(), b.toLowerCase()))))
    if (n && !names.includes(n)) names.push(n);
  const want = picked && names.includes(picked) ? picked : def;
  const opt = (label, value) => {
    const o = document.createElement("option");
    o.textContent = label; o.value = value;
    cmtTo.appendChild(o);
    return o;
  };
  cmtTo.textContent = "";
  opt(names.length ? "choose a session" : peersErr ? "could not load sessions \\u2014 retrying" : "no session is running", "").disabled = true;
  for (const n of names) opt("@" + n, n);
  cmtTo.value = want;
  cmtWhy.textContent = want && want === def && s.why ? "@" + def + " " + s.why : "";
  cmtSendBtn.disabled = !cmtTo.value || !comments.length || cmtSending;
}
cmtTo.onchange = () => { picked = cmtTo.value; cmtTargets(); };

function cmtDraw() {
  cmtList.textContent = "";
  comments.forEach((c, i) => {
    const k = CMT_KINDS[c.kind] ? c.kind : "ask";
    const d = document.createElement("div");
    d.className = "cmt k-" + k;
    const tag = document.createElement("span");
    tag.className = "tag"; tag.textContent = CMT_KINDS[k].label;
    const q = document.createElement("div");
    q.className = "q"; q.textContent = c.quote; q.title = "show it in the document";
    q.onclick = () => cmtFind(c.quote);
    const t = document.createElement("div");
    t.className = "t"; t.textContent = c.text || "";
    const ed = document.createElement("button");
    ed.type = "button"; ed.className = "ed";
    ed.textContent = c.text ? "edit" : "+ note";
    ed.onclick = () => cmtCompose1(k, c.quote, i);
    const x = document.createElement("button");
    x.type = "button"; x.className = "x"; x.textContent = "\\u00d7"; x.title = "remove";
    x.onclick = () => { comments.splice(i, 1); cmtSave(); cmtDraw(); };
    d.append(tag, q, t, ed, x);
    cmtList.appendChild(d);
  });
  cmtSendBtn.textContent = "Send " + comments.length + " note" + (comments.length === 1 ? "" : "s");
  cmtFoot.classList.toggle("gone", !comments.length);
  // Shown while there is something in it: a note, one being written, or the
  // word on where the last ones went.
  const shown = comments.length > 0 || !cmtNew.classList.contains("gone") || !!cmtMsg.textContent;
  cmtsEl.classList.toggle("gone", !shown);
  document.body.classList.toggle("notes", shown);
  if (shown && (peers === null || Date.now() - peersAt > 30000)) cmtPeers();
  cmtTargets();
}
function cmtFind(q) {
  const key = q.slice(0, 60);
  const el = [...mainPane.querySelectorAll("p, li, pre, td, th, h1, h2, h3, h4, blockquote")]
    .find((e) => e.textContent.replace(/\\s+/g, " ").includes(key));
  if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
}
// What is selected in the document, as one line, or null.
function cmtSelected() {
  const s = window.getSelection();
  if (!s || s.isCollapsed || !s.rangeCount) return null;
  const r = s.getRangeAt(0);
  if (!mainPane.contains(r.commonAncestorContainer)) return null;
  const text = s.toString().replace(/\\s+/g, " ").trim();
  return text.length >= 2 ? { text: text, range: r } : null;
}
function cmtBarMain(main) {
  cmtBar.querySelectorAll(".main").forEach((b) => b.classList.toggle("gone", !main));
  cmtBar.querySelectorAll(".mark").forEach((b) => b.classList.toggle("gone", main));
}
// The actions: beside the passage on a desktop; across the foot on a phone,
// clear of the phone's own selection menu and above the notes if they show.
function cmtOffer() {
  const sel = cmtSelected();
  if (!sel) { cmtBar.classList.add("gone"); cmtBarMain(true); return; }
  selQuote = sel.text;
  const was = cmtBar.classList.contains("gone");
  cmtBar.classList.remove("gone");
  if (was) cmtBarMain(true);
  if (cmtNarrow()) {
    cmtBar.classList.add("low");
    cmtBar.style.left = ""; cmtBar.style.top = "";
    cmtBar.style.bottom = ((cmtsEl.classList.contains("gone") ? 0 : cmtsEl.offsetHeight) + 10) + "px";
    return;
  }
  cmtBar.classList.remove("low");
  const r = sel.range.getBoundingClientRect();
  const node = sel.range.startContainer;
  const blk = (node.nodeType === 1 ? node : node.parentElement)
    .closest("p, li, pre, td, th, h1, h2, h3, h4, blockquote, table") || mainPane;
  const pane = mainPane.getBoundingClientRect();
  const edge = mainPane.contains(blk) ? blk.getBoundingClientRect().right : pane.right;
  cmtBar.style.bottom = "";
  cmtBar.style.left = Math.max(pane.left + 8,
    Math.min(pane.right - cmtBar.offsetWidth - 14, edge + 10)) + "px";
  cmtBar.style.top = Math.max(pane.top + 6,
    Math.min(window.innerHeight - cmtBar.offsetHeight - 20, r.top)) + "px";
}
let cmtTimer = 0;
document.addEventListener("selectionchange", () => {
  clearTimeout(cmtTimer);
  cmtTimer = setTimeout(cmtOffer, 150);
});
mainPane.addEventListener("scroll", () => {
  if (!cmtBar.classList.contains("gone")) cmtOffer();
}, { passive: true });
// Pressing a button must not clear the selection before it is read.
cmtBar.addEventListener("pointerdown", (e) => e.preventDefault());
cmtBar.addEventListener("mousedown", (e) => e.preventDefault());
cmtBar.addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.k === "mark") { cmtBarMain(false); return; }
  if (b.dataset.k === "back") { cmtBarMain(true); return; }
  const sel = cmtSelected();
  const q = sel ? sel.text : selQuote;
  if (!q || !CMT_KINDS[b.dataset.k]) return;
  cmtBar.classList.add("gone");
  try { window.getSelection().removeAllRanges(); } catch (err) {}
  cmtCompose1(b.dataset.k, q, -1);
});
// The box for words: a question, or a note on one already added (i >= 0).
function cmtCompose1(kind, quote, i) {
  cmtNew.dataset.kind = kind;
  cmtNew.dataset.quote = quote;
  cmtNew.dataset.edit = String(i);
  cmtKindEl.textContent = CMT_KINDS[kind].label;
  cmtQ.textContent = quote;
  cmtText.value = i >= 0 ? (comments[i].text || "") : "";
  cmtText.placeholder = kind === "ask" ? "your question"
    : "what you noticed, or why -- optional; Add sends it as it is";
  cmtNew.classList.remove("gone");
  cmtSay("");
  cmtDraw();
  cmtsEl.scrollTop = 0;
  cmtText.focus();
}
function cmtClose() { cmtNew.classList.add("gone"); cmtDraw(); }
function cmtAdd() {
  const text = cmtText.value.trim();
  const kind = cmtNew.dataset.kind || "ask";
  const i = parseInt(cmtNew.dataset.edit || "-1", 10);
  if (!text && kind === "ask") { cmtText.focus(); return; }
  if (i >= 0 && comments[i]) comments[i].text = text;
  else comments.push({ kind: kind, quote: cmtNew.dataset.quote || "", text: text, t: Date.now() });
  cmtSave();
  cmtClose();
}
document.getElementById("cmtadd").onclick = cmtAdd;
document.getElementById("cmtcancel").onclick = cmtClose;
cmtText.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey || (!COARSE && !e.shiftKey)) && !e.isComposing) {
    e.preventDefault(); cmtAdd();
  } else if (e.key === "Escape") cmtClose();
});
// The message the agent gets: which file, then what to do with each passage,
// the passage quoted, any note under it. The path in full -- the session it
// goes to may be working somewhere else.
function cmtCompose(list) {
  const lines = [list.length === 1 ? "On " + HERE + ":"
                                   : "Notes on " + HERE + " -- please deal with each:", ""];
  list.forEach((c, i) => {
    const k = CMT_KINDS[c.kind] ? c.kind : "ask";
    const q = c.quote.length > 400 ? c.quote.slice(0, 400) + "\\u2026" : c.quote;
    lines.push((list.length === 1 ? "" : (i + 1) + ". ") + CMT_KINDS[k].says + ": \\u201c" + q + "\\u201d");
    (c.text || "").split(NL).filter((l) => l.trim()).forEach((l) => lines.push("   " + l));
    lines.push("");
  });
  return lines.join(NL).trim();
}
// Sent, the notes go; refused -- no agent in front, or one stopped on a
// question -- they stay, with the reason, to send again or somewhere else.
async function cmtSend() {
  const to = cmtTo.value, key = cmtKey();
  if (!to || !comments.length || cmtSending) return;
  cmtSending = true;
  cmtSay("sending\\u2026");
  cmtTargets();
  let err = "";
  try {
    const r = await fetch("api/say?name=" + encodeURIComponent(to), {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ text: cmtCompose(comments) }) });
    let j = {};
    try { j = await r.json(); } catch (e) {}
    err = j.error || (r.ok ? "" : "refused (" + r.status + ")");
  } catch (e) { err = "could not send: " + e; }
  cmtSending = false;
  if (err) { cmtSay("not sent: " + err, true); cmtDraw(); return; }
  // The document may have been swapped while this was on its way: the notes
  // that went were the other one's, and these are not to be thrown away.
  if (cmtKey() === key) comments = [];
  try { localStorage.removeItem(key); } catch (e) {}
  cmtSay("sent to @" + to, false, "t?name=" + encodeURIComponent(to));
  cmtDraw();
}
cmtSendBtn.onclick = cmtSend;
// Another document in the pane: its own notes, and its own session.
function cmtDoc(session) {
  SESSION = session || { default: "", why: "", here: [] };
  picked = "";
  cmtNew.classList.add("gone");
  cmtBar.classList.add("gone");
  cmtSay("");
  cmtLoad();
  cmtDraw();
}
window.addEventListener("resize", () => { if (!cmtBar.classList.contains("gone")) cmtOffer(); });
cmtLoad();
cmtDraw();

window.addEventListener("load", () => {
  typeset(document); paint(document);
  sortRows();          // a listing the server rendered arrives in name order
});
</script>
</body></html>
""".replace("__HLJS__", HLJS_TAGS).replace("__KATEX__", KATEX_TAGS) \
     .replace("__INTER__", INTER_CSS).replace("__FILESICON__", files_icon(16)) \
     .replace("__HOMELINK__", home_link(18)) \
     .replace("__SCROLLCSS__", SCROLL_CSS).replace("__COPYJS__", COPY_JS)

_JSON_TOK = _re.compile(
    r'("(?:[^"\\]|\\.)*")\s*:|("(?:[^"\\]|\\.)*")|\b(true|false|null)\b'
    r'|(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)')

def _json_cell(v):
    """One value in a table. Containers are shown as a size, not inlined —
    an evidence file has arrays with thousands of entries in it."""
    if isinstance(v, bool) or v is None:
        return '<span class="lit">%s</span>' % ("null" if v is None else str(v).lower()), False
    if isinstance(v, (int, float)):
        return _html.escape("{:,}".format(v) if isinstance(v, int) else repr(v)), True
    if isinstance(v, list):
        # A short list of scalars is worth showing: it is usually the answer,
        # not a container.
        flat = [x for x in v[:6] if not isinstance(x, (dict, list))]
        if v and len(flat) == len(v) and len(v) <= 6:
            inline = ", ".join(_html.escape(str(x))[:40] for x in v)
            if len(inline) <= 160:
                return inline, False
        return '<span class="muted">[%d items]</span>' % len(v), False
    if isinstance(v, dict):
        scal = [k for k, x in v.items() if not isinstance(x, (dict, list))]
        if v and len(scal) == len(v) and len(v) <= 6:
            inline = ", ".join("%s: %s" % (_html.escape(str(k)),
                                           _html.escape(str(x))[:40])
                               for k, x in v.items())
            if len(inline) <= 200:
                return inline, False
        # Name what is in there rather than counting it. "{9 keys}" tells a
        # reader only that they are not being shown the thing they opened
        # the file for.
        names = ", ".join(_html.escape(str(k)) for k in list(v)[:5])
        return ('<span class="muted">{%s%s}</span>'
                % (names, " …" if len(v) > 5 else "")), False
    t = str(v)
    return _html.escape(t if len(t) <= 300 else t[:300] + " …"), False

def _kv_table(d):
    rows = []
    for k, v in list(d.items())[:400]:
        cell, num = _json_cell(v)
        rows.append('<tr><th class="key">%s</th><td%s>%s</td></tr>'
                    % (_html.escape(str(k)), ' class="num"' if num else "", cell))
    return "<table><tbody>%s</tbody></table>" % "".join(rows)

def _rows_table(items):
    cols, seen = [], set()
    for r in items[:500]:                       # column order as first seen
        for k in r:
            if k not in seen and len(cols) < 40:
                seen.add(k); cols.append(k)
    LIMIT = 2000
    body = []
    for r in items[:LIMIT]:
        tds = []
        for c in cols:
            cell, num = _json_cell(r.get(c)) if c in r else ("", False)
            tds.append("<td%s>%s</td>" % (' class="num"' if num else "", cell))
        body.append("<tr>%s</tr>" % "".join(tds))
    extra = ("<p class=\"note\">%d more rows not shown</p>" % (len(items) - LIMIT)
             if len(items) > LIMIT else "")
    return ("<table><thead><tr>%s</tr></thead><tbody>%s</tbody></table>%s"
            % ("".join("<th>%s</th>" % _html.escape(str(c)) for c in cols),
               "".join(body), extra))

def _keyed_rows_table(d):
    """A dict whose values are records: one row each, keyed by its name.

    {"a": {...}, "b": {...}} is a table with an extra first column, not a
    list of unrelated sections -- and reading it as a table is the only way
    to compare the entries, which is usually why it was opened."""
    seen = {}
    for v in d.values():
        if isinstance(v, dict):
            for a in v:
                seen[str(a)] = seen.get(str(a), 0) + 1
    # A name for the key column that none of the records already uses.
    head = next((c for c in ("key", "name", "id", "entry", "_key")
                 if c not in seen), "_key")

    # What every row answers is a column. What one row answers is a note
    # about that row: as a column it is empty everywhere else and squeezes
    # the columns that mean something. Keys a config keeps for its reader
    # are "_" prefixed by convention and are prose, never comparable.
    cols = [a for a, n in seen.items()
            if n >= 2 and not a.startswith("_")]
    notes = [a for a in seen if a not in cols]

    items = []
    for k, v in d.items():
        row = {head: k}
        row.update({str(a): b for a, b in v.items() if str(a) in cols})
        items.append(row)
    out = [_rows_table(items)]

    for k, v in d.items():
        extra = {a: b for a, b in v.items() if str(a) in notes}
        if extra:
            out.append('<h3>%s</h3>%s'
                       % (_html.escape(str(k)), _kv_table(extra)))
    return "".join(out)


def _json_tables(obj):
    """Tables when the shape is tabular, else None.

    Evidence JSON is almost always one of two shapes: a record — scalars
    with a nested block or two — or a list of records. Both are a table.
    Anything else falls through to the pretty-printed form, which is still
    better than a wall of text."""
    if isinstance(obj, list) and obj and all(isinstance(x, dict) for x in obj[:2000]):
        return _rows_table(obj)
    if not isinstance(obj, dict) or not obj:
        return None
    parts, flat = [], {k: v for k, v in obj.items()
                       if not isinstance(v, (dict, list))}
    if flat:
        parts.append(_kv_table(flat))
    for k, v in obj.items():
        if isinstance(v, dict) and v:
            # Records keyed by name tabulate; a plain record does not. The
            # notes a config keeps for its reader are conventionally "_"
            # prefixed, and they are prose rather than another record, so
            # they are shown beneath rather than forced into a column.
            recs = {a: b for a, b in v.items() if isinstance(b, dict) and b}
            rest = {a: b for a, b in v.items() if not (isinstance(b, dict) and b)}
            if len(recs) >= 2:
                parts.append("<h2>%s <span class=\"muted\">%d</span></h2>%s"
                             % (_html.escape(str(k)), len(recs),
                                _keyed_rows_table(recs)))
                if rest:
                    parts.append(_kv_table(rest))
            else:
                parts.append("<h2>%s</h2>%s"
                             % (_html.escape(str(k)), _kv_table(v)))
        elif isinstance(v, list) and v:
            if all(isinstance(x, dict) for x in v[:200]):
                parts.append("<h2>%s <span class=\"muted\">%d</span></h2>%s"
                             % (_html.escape(str(k)), len(v), _rows_table(v)))
            else:
                head = ", ".join(_html.escape(str(x))[:40] for x in v[:8])
                parts.append('<h2>%s <span class="muted">%d items</span></h2>'
                             '<pre>%s%s</pre>'
                             % (_html.escape(str(k)), len(v), head,
                                " …" if len(v) > 8 else ""))
    return "".join(parts) if parts else None

def _json_view(text):
    try:
        obj = json.loads(text)
    except (ValueError, RecursionError):
        return None                      # not JSON after all: fall through
    try:
        tables = _json_tables(obj)
    except RecursionError:
        return None
    if tables:
        return tables
    # Not a shape that tabulates: pretty-print and colour it instead.
    esc = _html.escape(json.dumps(obj, indent=2, ensure_ascii=False), quote=False)
    def paint(m):
        if m.group(1): return '<span class="k">%s</span>:' % m.group(1)
        if m.group(2): return '<span class="str">%s</span>' % m.group(2)
        if m.group(3): return '<span class="lit">%s</span>' % m.group(3)
        return '<span class="n">%s</span>' % m.group(4)
    return "<pre>%s</pre>" % _JSON_TOK.sub(paint, esc)

def _csv_view(text, sep=None):
    import csv, io
    sample = text[:8192]
    if sep is None:
        try:
            sep = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            sep = "\t" if "\t" in sample.split("\n")[0] else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=sep))
    if not rows:
        return None
    LIMIT = 2000
    shown, extra = rows[:LIMIT], max(0, len(rows) - LIMIT)
    head, body = shown[0], shown[1:]
    def cell(v, tag):
        num = ""
        try:
            float(v.replace(",", ""))
            num = ' class="num"'
        except ValueError:
            pass
        return "<%s%s>%s</%s>" % (tag, num if tag == "td" else "",
                                  _html.escape(v), tag)
    out = ["<table><thead><tr>",
           "".join(cell(c, "th") for c in head), "</tr></thead><tbody>"]
    for r in body:
        out.append("<tr>%s</tr>" % "".join(cell(c, "td") for c in r))
    out.append("</tbody></table>")
    if extra:
        out.append('<p class="note">%d more rows not shown</p>' % extra)
    return "".join(out)


# Extension -> highlight.js language. Only where the name differs from the
# extension or the guess is unreliable; anything unlisted is left to
# highlight.js to detect, and anything it cannot detect stays plain.
_HL_LANG = {
    "py": "python", "js": "javascript", "mjs": "javascript", "ts": "typescript",
    "tsx": "typescript", "jsx": "javascript", "sh": "bash", "bash": "bash",
    "zsh": "bash", "rs": "rust", "go": "go", "c": "c", "h": "c",
    "cpp": "cpp", "hpp": "cpp", "cc": "cpp", "java": "java", "rb": "ruby",
    "php": "php", "pl": "perl", "lua": "lua", "sql": "sql", "html": "xml",
    "xml": "xml", "svg": "xml", "css": "css", "scss": "scss",
    "yaml": "yaml", "yml": "yaml", "toml": "ini", "ini": "ini", "cfg": "ini",
    "make": "makefile", "mk": "makefile", "dockerfile": "dockerfile",
    "tex": "latex", "v": "verilog", "sv": "verilog", "vhd": "vhdl",
    "diff": "diff", "patch": "diff", "log": "accesslog",
    "json": "json", "jsonl": "json", "ndjson": "json", "geojson": "json",
    "lean": "lean", "md": "markdown", "txt": "", "text": "",
}

_SRC_CSS = """
  pre.src { margin: 0; white-space: pre; overflow-x: auto;
            font: 13px/1.5 var(--c-mono); tab-size: 4; }
  pre.src code { display: block; padding: .2rem 0; background: none; }
  pre.src code.hljs { background: none; padding: .2rem 0; }
"""

def file_view(f, data, size=None, partial=False):
    """(html, extra_css) for a file we can render, or None to serve as text."""
    ext = f.suffix.lower()
    if partial:
        # Only the head was read. Parsing half a document is not possible, so
        # show it as text and say plainly what is missing.
        return ('<p class="note">Showing the first %s of %s. '
                'The whole file is too large to render.</p><pre>%s</pre>'
                % (_size_of(len(data)), _size_of(size or 0),
                   _html.escape(data.decode("utf-8", "replace")))), ""
    if len(data) > FILE_VIEW_MAX:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if ext in (".html", ".htm"):
        # A page, shown as a page. It renders inside a frame rather than in
        # this document: the frame's own response disowns it (CSP sandbox,
        # opaque origin, nothing but inline script and a webfont), so a
        # generated report reads as itself without any of it running here.
        return ('<iframe class="page" src="file?raw=1&amp;path=%s" '
                'title="%s"></iframe>'
                % (_url_q(str(f)), _html.escape(f.name, quote=True))), _HTML_VIEW_CSS
    if ext in (".md", ".markdown"):
        return md_html(text, str(f.parent)), _MD_VIEW_CSS
    if ext == ".json":
        return _json_view(text), ""
    if ext in (".csv", ".tsv"):
        return _csv_view(text, "\t" if ext == ".tsv" else None), ""
    # Everything else that is text at all: a source file was being served as
    # text/plain, which the browser shows bare -- no page, and so no tree
    # beside it. It is a document like any other; it just wants a monospace
    # font and colours.
    lang = _HL_LANG.get(ext.lstrip("."), "")
    return ('<pre class="src"><code class="%s">%s</code></pre>'
            % ("language-" + lang if lang else "nohighlight",
               _html.escape(text))), _SRC_CSS

# Matched without the closing ">" because some carry attributes:
# <codex_internal_context source="goal">.
_CODEX_NOISE = ("<environment_context", "<user_instructions",
                "<skills_instructions", "<mcp_instructions",
                "<codex_internal_context",
                # What codex tells a side chat about the history it inherits:
                # written as a user turn, and nobody's message.
                "Side conversation boundary.")
# And the family in general, so the next wrapper codex invents is machinery
# from the start rather than after someone spots it in a transcript.
_CODEX_TAG = _re.compile(r"^<([a-z0-9_]+)[\s>]")
# Resuming a session re-injects the folder's AGENTS.md as a user turn, under a
# markdown heading rather than a tag -- so none of the tests above saw it, and
# a wall of workspace policy appeared in the conversation as though somebody
# had typed it. The heading is the tell, and so is the INSTRUCTIONS block it
# opens with.
_CODEX_ENV_HEAD = _re.compile(
    r"^#+\s*AGENTS\.md\b|^#+\s*instructions for\b|^<INSTRUCTIONS>", _re.I)

# Claude Code's own injections arrive as user turns: a task finishing in the
# background, a reminder the harness adds. Nobody typed them, and a wall of
# <task-notification> XML in a transcript is exactly the machinery the
# reading view exists to keep out.
_INJECTED_NAMES = ("system-reminder", "task-notification", "local-command-stdout",
                   "local-command-stderr", "command-name", "command-message",
                   "command-args", "user-prompt-submit-hook")
_INJECTED_START = _re.compile(r"^<(%s)\b" % "|".join(_INJECTED_NAMES), _re.I)
# The same blocks also turn up appended to something a person did write, and
# there they are noise inside the message rather than a message of their own.
_INJECTED_BLOCK = _re.compile(
    r"<(%s)\b[\s\S]*?</\1>\s*" % "|".join(_INJECTED_NAMES), _re.I)

# Claude Code records a pasted message -- which is how the web box delivers
# every message -- wrapped: <pasted_content id="0065"> ... </pasted_content>.
# The wrapper is the harness's, the text inside is what was said. Left in,
# the tags showed in the conversation, and the message never matched what
# the box had sent, so a stale "queued" copy of it sat at the bottom of the
# page under everything Claude had written since.
_PASTE_TAG = _re.compile(r'</?pasted_content(?:\s+id="[^"]*")?\s*>')


def strip_injected(text):
    """Remove harness blocks from a message, leaving what was actually said."""
    return _PASTE_TAG.sub("", _INJECTED_BLOCK.sub("", text or "")).strip()

_CODEX_INTENT = ("i'll", "i\u2019ll", "i will", "let me", "next,", "now i",
                 "going to", "starting", "i'm going", "i am going", "first,")

def _codex_kind(role, body):
    """ask = a real question · say = assistant · env/tool/out = machinery."""
    if role == "user":
        b = (body or "").lstrip()
        if _INJECTED_START.match(b):
            return "env"                 # a whole turn that nobody typed
        if b.startswith(_CODEX_NOISE):
            return "env"
        m = _CODEX_TAG.match(b)
        if m and (m.group(1).startswith("codex_")
                  or m.group(1).endswith(("_context", "_instructions"))):
            return "env"
        if _CODEX_ENV_HEAD.match(b) or b[:400].find("<INSTRUCTIONS>") >= 0:
            return "env"
        return "ask"
    if role == "assistant":
        return "say"
    if role == "thinking":
        return "think"
    if role in ("compacted", "goal"):
        return "mark"                    # where the thread was cut, not content
    if role == "question":
        return "say"                     # codex asking the person: conversation
    return "out" if role == "output" else "tool"

def _codex_essential(kinds, rows, i):
    """The thread of the conversation: what was asked, and what was concluded.

    A question always counts. For an assistant message the useful signal is
    structural: the one that ends a turn — nothing but tool traffic between it
    and the next question — is where codex says what it did and what came of
    it. The narration in the middle ("I'll read the handoff first") only
    counts when it is long and structured enough to be a summary in its own
    right, which is how a phase write-up mid-turn gets through."""
    if kinds[i] == "mark":
        return True                      # a cut in the thread is the thread
    if kinds[i] == "ask":
        return True
    if kinds[i] != "say":
        return False
    for j in range(i + 1, len(kinds)):
        if kinds[j] == "ask":
            return True                    # ends the turn
        if kinds[j] == "say":
            body = (rows[i][1] or "").strip()
            # Narration announces an intention; a conclusion reports a fact.
            # That distinction separates "I'll read the handoff first" from
            # "The integration suite passed: 1,204 checks with zero failures"
            # better than length alone does.
            if body[:40].lower().startswith(_CODEX_INTENT):
                return False
            return (len(body) >= 400
                    or any(m in body for m in ("\n- ", "\n## ", "\n**",
                                               "\n1. ")))
    return True                            # the newest thing said



# --------------------------------------------------- Claude Code transcripts
# Same shape as a codex rollout -- append-only JSONL -- so the cache and the
# renderer are shared. The entries are not the same, though: Claude keeps
# thinking blocks and pasted images alongside the conversation, and a great
# deal of bookkeeping (mode, ai-title, bridge-session, file-history-*) that
# is nobody's transcript. A live session is found by its record rather than
# by scanning: ~/.claude/sessions/<pid>.json gives the id and the cwd, and
# the file is <munged cwd>/<id>.jsonl.

CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"
CLAUDE_SESSIONS = Path.home() / ".claude" / "sessions"

# Where a transcript was found, kept. A session's file does not move, and
# looking for it is a search of every project folder -- done per session
# record, per request: three thousand directory reads to list the live
# sessions. Nothing alone (20 ms); but in the minute after a restart every
# open page asks at once, sixty threads each wait their turn after every
# one of those reads, and the dashboard took 15 to 55 seconds, a session
# page long enough to time out the deploy's own check. Four in ten of the
# requests stuck in that minute were in this search (seen with the threads'
# stacks sampled through it).
#
# Found: remembered for good, and confirmed with one look that it is still
# there. Not found: asked again after a moment -- a new session's file
# appears with its first message, and must be seen then.
_FOUND = {}                       # ("claude"|"codex", name) -> Path
_NOT_FOUND = {}                   # the same -> when it was last looked for
_NOT_FOUND_S = 3.0


def _found(kind, name, look):
    key = (kind, name)
    p = _FOUND.get(key)
    if p is not None:
        try:
            if p.is_file():
                return p
        except OSError:
            pass
        _FOUND.pop(key, None)
    now = time.time()
    if kind == "claude" and now - _NOT_FOUND.get(key, 0) < _NOT_FOUND_S:
        return None
    p = None
    try:
        for f in look():
            p = f
            break
    except OSError:
        p = None
    if p is None:
        if len(_NOT_FOUND) > 2000:
            _NOT_FOUND.clear()
        _NOT_FOUND[key] = now
        return None
    if len(_FOUND) > 2000:
        _FOUND.clear()
    _FOUND[key] = p
    return p


def claude_path(sid):
    """The transcript for a session id, or None. The id is from a query
    string, so it is constrained before it touches the filesystem."""
    if not sid or not all(c.isalnum() or c in "-_" for c in sid):
        return None
    return _found("claude", sid, lambda: CLAUDE_PROJECTS.glob("*/" + sid + ".jsonl"))

_CLAUDE_CWD = {}                  # path -> (size, the folder its last lines name)


def claude_cwd(path):
    """The folder a Claude conversation is working in, from its own lines.

    Every line Claude Code writes carries the cwd it was written in, and
    that is the folder a bare file name in an answer is relative to. The
    per-PID session records say a folder too, but there are several for one
    conversation -- one per process it has ever run in -- and they disagree:
    a conversation resumed in a worktree still had a record naming the
    folder it began in, the web view resolved `NOTES.md` against that, found
    nothing and left it unlinked, while the terminal tab linked it."""
    try:
        size = path.stat().st_size
    except OSError:
        return ""
    hit = _CLAUDE_CWD.get(str(path))
    if hit and hit[0] == size:
        return hit[1]
    cwd = ""
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, size - (1 << 20)))
            lines = fh.read().split(b"\n")
    except OSError:
        return ""
    for line in reversed(lines[1:] if size > (1 << 20) else lines):
        if b'"cwd"' not in line:
            continue
        o = _jobj(line)
        if isinstance(o, dict) and isinstance(o.get("cwd"), str) and o["cwd"].startswith("/"):
            cwd = o["cwd"]
            break
    if len(_CLAUDE_CWD) > 500:
        _CLAUDE_CWD.clear()
    _CLAUDE_CWD[str(path)] = (size, cwd)
    return cwd


def transcript_base(want, f, index):
    """The folder the relative paths in a transcript are relative to.

    For a Claude conversation, the one its own lines name. Only for this:
    the index's folder is also how a card finds its conversation, and that
    has to stay the folder the session was started in -- an agent that has
    since changed directory would otherwise lose its web view."""
    if want.startswith("claude:"):
        own = claude_cwd(f)
        if own:
            return own
    if want.startswith("grok:"):
        return grok_cwd(f)
    if want.startswith("gemini:"):
        return gemini_cwd(f)
    if want.startswith("opencode:"):
        return opencode_cwd(f.name)
    if want.startswith("pi:"):
        return pi_cwd(f)
    return next((x["cwd"] for x in index if x["file"] == want), "")


def claude_files(limit=40):
    """Live Claude sessions, newest transcript first, in codex_files' shape."""
    out = []
    try:
        recs = list(CLAUDE_SESSIONS.glob("*.json"))
    except OSError:
        return []
    for r in recs:
        d = session_record(r)
        if d is None:
            continue
        sid, cwd = d.get("sessionId"), d.get("cwd")
        f = claude_path(sid) if sid else None
        if not f:
            continue
        try:
            st = f.stat()
        except OSError:
            continue
        out.append({"file": "claude:" + sid, "cwd": cwd or "",
                    "mb": round(st.st_size / 1e6, 1), "mtime": st.st_mtime,
                    "name": (d.get("tmux") or "").split(":")[0],
                    "when": time.strftime("%m-%d %H:%M",
                                          time.localtime(st.st_mtime))})
    # One record per PID, and a session outlives its PIDs, so the same
    # transcript arrives several times. Keep the one that knows its tmux name.
    best = {}
    for e in out:
        cur = best.get(e["file"])
        if cur is None or (not cur["name"] and e["name"]):
            best[e["file"]] = e
    out = sorted(best.values(), key=lambda x: x["mtime"], reverse=True)
    return out[:limit]




# ------------------------------------------------------------------- slots
# A clipboard with named slots, rather than an address book.
#
# A session dumps its last answer into a slot addressed to another session --
# "for @app2 at 12:55" -- and that slot sits in the source's top bar until
# someone clicks it. Nothing is sent by dumping. This is deliberately not the
# earlier design: there, any bot that found ccmsg could enumerate the whole
# fleet and message any of it. Here a session cannot discover anybody; it can
# only fill a slot that a person addressed, and a person sends it.
#
# A route can be made sticky, and then dumps to that target go straight out.
# That is the only automatic path, it is per source-and-target pair, and it
# is off until switched on.

SLOTS_FILE = Path.home() / ".roost" / "slots.json"

def _slots_read():
    try:
        d = _jobj(SLOTS_FILE.read_text()) or {}
    except OSError:
        d = {}
    if not isinstance(d.get("slots"), list):
        d["slots"] = []
    d["slots"] = [x for x in d["slots"] if isinstance(x, dict)
                  and all(isinstance(x.get(k), str) for k in ("id", "to", "from", "text"))]
    if not isinstance(d.get("auto"), dict):
        d["auto"] = {}             # "@from>@to" -> True
    if not isinstance(d.get("reply"), dict):
        d.pop("reply", None)
    return d

def _slots_write(d):
    try:
        SLOTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        write_private(SLOTS_FILE, json.dumps(d, indent=2))
        return True
    except OSError:
        return False

# A slot has two halves. The BINDING -- owner, name, target -- is set by a
# person and is the only place a destination appears. The CONTENT is what a
# session dumped into it. A bot names the slot; it never names, and never
# learns, the session on the other end.

def slot_defs(owner=None):
    d = _slots_read()
    defs = d.setdefault("defs", [])
    o = owner.lstrip("@") if owner else None
    return [x for x in defs if o is None or x["owner"] == o]

@_locked(_SLOTS_LOCK)
def slot_bind(owner, name, to):
    """Point a named slot at a session. A person does this, not a bot."""
    hit, err = ccmsg.resolve(to.lstrip("@"))
    if not hit:
        return False, "target: " + err
    d = _slots_read()
    defs = d.setdefault("defs", [])
    o = owner.lstrip("@")
    for x in defs:
        if x["owner"] == o and x["name"] == name:
            x["to"] = hit[1]
            break
    else:
        defs.append({"owner": o, "name": name, "to": hit[1]})
    _slots_write(d)
    return True, "%s: slot %r -> @%s" % (owner, name, hit[1])

@_locked(_SLOTS_LOCK)
def _reply_set(owner, to):
    """Owe one answer back to `to`. One, not a standing arrangement."""
    d = _slots_read()
    d.setdefault("reply", {})[owner.lstrip("@")] = {"to": to.lstrip("@"),
                                                    "ts": time.time()}
    _slots_write(d)

def reply_target(owner):
    """Who this session owes an answer to, if it owes one."""
    r = _slots_read().get("reply", {}).get(owner.lstrip("@"))
    if isinstance(r, dict):
        return r.get("to", "")
    return r or ""                      # tolerate the older shape

@_locked(_SLOTS_LOCK)
def _reply_clear(owner):
    d = _slots_read()
    if d.get("reply", {}).pop(owner.lstrip("@"), None) is not None:
        _slots_write(d)

def slot_target(owner, name):
    for x in slot_defs(owner):
        if x["name"] == name:
            return x["to"]
    return ""

def slot_route(frm, to):
    return "%s>%s" % (frm.lstrip("@"), to.lstrip("@"))

def slots_for(owner):
    """Slots this session has filled and not yet sent."""
    o = owner.lstrip("@")
    d = _slots_read()
    return [x for x in d["slots"] if x["from"] == o and not x.get("sent")]

_AUTO_LAST = {}                 # route -> when it last sent by itself

@_locked(_SLOTS_LOCK)
def slot_dump(frm, slot, to=""):
    """Capture the source's last answer into one of its named slots.

    `slot` is what a bot supplies -- a name it was given, like "for-review".
    `to` is only ever passed by a person, from the dashboard, and binds the
    slot as a side effect. Sends nothing by itself, unless the route is
    sticky: the one case a person agreed to in advance."""
    hit, err = ccmsg.resolve(frm.lstrip("@"))
    if not hit:
        return None, "source: " + err
    owed = reply_target(hit[1])
    dest = to or slot_target(hit[1], slot) or owed
    used_reply = not to and not slot_target(hit[1], slot) and bool(owed)
    if not dest:
        return None, ("slot %r is not pointed anywhere yet — bind it from the "
                      "dashboard" % slot)
    dst, derr = ccmsg.resolve(dest.lstrip("@"))
    if not dst:
        return None, "target: " + derr
    if to:
        slot_bind(hit[1], slot, dst[1])
    if used_reply or (to and owed and dst[1] == owed):
        _reply_clear(hit[1])            # answered; the debt is discharged
    text = ccmsg.last_said(hit[1], hit[0])
    if not text:
        return None, "@%s has not said anything to hand over" % hit[1]
    d = _slots_read()
    # The id is the time in milliseconds, and two dumps can share one: the
    # second was then sent, drafted or dropped as the first. Moved on until
    # it is one no held slot has.
    sid = int(time.time() * 1000)
    taken = {x["id"] for x in d["slots"]}
    while str(sid) in taken:
        sid += 1
    rec = {"id": str(sid), "from": hit[1], "to": dst[1],
           "slot": slot, "at": time.strftime("%H:%M"), "ts": time.time(),
           "chars": len(text), "text": text, "sent": False}
    d["slots"] = (d["slots"] + [rec])[-200:]       # a clipboard, not an archive
    _slots_write(d)
    route = slot_route(hit[1], dst[1])
    if d["auto"].get(route):
        # Automatic sending is for answers to a person. An answer to
        # something that was itself forwarded is held for a click -- two
        # sticky routes pointing at each other would otherwise loop for as
        # long as both sessions keep answering -- and no route sends more
        # than once a minute on its own.
        if ccmsg.arrived_by_forward(hit[1], hit[0]):
            return rec, "held for @%s (an answer to a forward is not auto-sent)" % dst[1]
        now = time.time()
        if now - _AUTO_LAST.get(route, 0) < 60:
            return rec, "held for @%s (auto-send is limited to once a minute)" % dst[1]
        _AUTO_LAST[route] = now
        ok, detail = slot_send(rec["id"])
        return rec, ("auto-sent to @%s" % dst[1]) if ok else detail
    return rec, "held for @%s" % dst[1]

@_locked(_SLOTS_LOCK)
def slot_send(slot_id):
    d = _slots_read()
    for x in d["slots"]:
        if x["id"] != slot_id:
            continue
        if x.get("sent"):
            return False, "already sent"
        ok, detail = ccmsg.send(x["to"], ccmsg.FORWARD_MARK + "%s] %s"
                                % (x["from"], x["text"]))
        if ok:
            x["sent"] = True
            _slots_write(d)
            # The answer goes back where the work came from -- for THIS
            # answer, and then the arrangement is over. A standing binding
            # would quietly turn one handover into a permanent pipe out of
            # that session; making a route permanent is a separate act, and a
            # visible one (the purple chip).
            _reply_set(x["to"], x["from"])
        return ok, detail
    return False, "no such slot"

# A person's forward goes into the target's message box on its web tab, for
# them to read and send -- not typed into its terminal. Typed, a long answer
# arrived as a burst the agent took for a paste, the Enter after it landed
# inside that paste, and the text sat unsent until someone opened the
# terminal and pressed Enter. And never both: a draft is all a forward does,
# so the text cannot turn up in the terminal and the box at once. One draft
# per page, kept on disk so a page opened later still finds it; the first
# page to take it has it, so two open devices do not both fill.
DRAFTS_FILE = Path.home() / ".roost" / "drafts.json"
_DRAFTS_LOCK = _thr.Lock()


def _drafts_read():
    try:
        d = json.loads(DRAFTS_FILE.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _drafts_write(d):
    try:
        DRAFTS_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = DRAFTS_FILE.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(d, fh)
        os.replace(tmp, DRAFTS_FILE)
    except OSError:
        pass


@_locked(_SLOTS_LOCK)
def slot_draft(slot_id):
    """Put a held slot into its target's message box. (ok, detail)."""
    d = _slots_read()
    for x in d["slots"]:
        if x["id"] != slot_id:
            continue
        if x.get("sent"):
            return False, "already sent"
        text = ccmsg.FORWARD_MARK + "%s] %s" % (x["from"], (x["text"] or "").strip())
        with _DRAFTS_LOCK:
            dr = _drafts_read()
            old = (dr.get(x["to"]) or {}).get("text", "")
            # A second forward before the first was taken goes under it.
            dr[x["to"]] = {"text": (old + "\n\n" + text) if old else text,
                           "from": x["from"], "t": time.time()}
            _drafts_write(dr)
        x["sent"] = True
        _slots_write(d)
        _reply_set(x["to"], x["from"])
        return True, "in @%s's message box" % x["to"]
    return False, "no such slot"


def draft_peek(name):
    with _DRAFTS_LOCK:
        return name in _drafts_read()


def draft_take(name):
    with _DRAFTS_LOCK:
        dr = _drafts_read()
        got = dr.pop(name, None)
        if got is not None:
            _drafts_write(dr)
    return got


@_locked(_SLOTS_LOCK)
def slot_drop(slot_id):
    d = _slots_read()
    n = len(d["slots"])
    d["slots"] = [x for x in d["slots"] if x["id"] != slot_id]
    _slots_write(d)
    return len(d["slots"]) < n

@_locked(_SLOTS_LOCK)
def slot_auto(frm, to, on):
    d = _slots_read()
    k = slot_route(frm, to)
    if on:
        d["auto"][k] = True
    else:
        d["auto"].pop(k, None)
    _slots_write(d)
    return bool(d["auto"].get(k))

def claude_term_name(tmux_name):
    """The terminal name for a Claude session: its card's label. Codex
    terminals already own the bare names -- there is a codex terminal called
    fw and a Claude session called fw -- and the label is the name you
    see on the card anyway."""
    return tmux_name + SUFFIX

def ensure_claude_term(tmux_name):
    """Define a ttyd terminal for a Claude session, once.

    It attaches to a GROUPED session rather than the session itself, with
    window-size largest, so a phone joining cannot shrink the window under a
    desktop client already watching it. tmux stays the supervisor: dtach has
    no way to read a screen -- literally no capture code in it -- and the
    dashboard's snippets and status come from capture-pane.
    """
    name = claude_term_name(tmux_name)
    if not all(c.isalnum() or c in "-_" for c in name):
        return ""
    if is_dtach(tmux_name):
        return name            # its .cmd is the session itself, not an attach
    d = Path.home() / ".dtach"
    try:
        d.mkdir(exist_ok=True)
        f = d / (name + ".cmd")
        # mouse on, and only on this grouped session: tmux is always on the
        # alternate screen, where xterm turns every wheel tick into a cursor
        # key -- which is what sprayed ^[[B^[[B across the pane instead of
        # scrolling. With mouse reporting on, tmux takes the wheel itself and
        # scrolls its own history. Scoped to the -web session so a local
        # client's selection behaviour is untouched.
        cmd = ("export ROOST_NAME={t}; "
               "tmux new-session -A -s {n}-web -t {n} \\; "
               "set-option window-size largest \\; "
               "set-option mouse on").format(n=tmux_name, t=name)
        if not f.exists() or f.read_text().strip() != cmd:
            write_private(f, cmd)
    except OSError:
        return ""
    return name

def _dtach_started(name):
    """When the dtach session ~/.dtach/<name> was started, as epoch seconds,
    or 0 if no such process runs. From the process, not the socket: dtach
    changes the socket's mode on every attach, and a reboot leaves sockets
    behind with nothing listening."""
    want = [b"-n", str(Path.home() / ".dtach" / name).encode()]
    try:
        btime = next(int(ln.split()[1]) for ln in Path("/proc/stat").read_text().splitlines()
                     if ln.startswith("btime "))
        hz = os.sysconf("SC_CLK_TCK")
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except (OSError, StopIteration, ValueError):
        return 0
    for p in pids:
        try:
            # By name or by path: restart.sh says "dtach", a test its path.
            argv = Path("/proc/%s/cmdline" % p).read_bytes().split(b"\0")
            if argv[0].rsplit(b"/", 1)[-1] != b"dtach" or argv[1:3] != want:
                continue
            stat = Path("/proc/%s/stat" % p).read_text()
        except OSError:
            continue
        # Field 22, counted after the command name, which may hold spaces.
        try:
            return btime + int(stat.rsplit(")", 1)[1].split()[19]) / hz
        except (IndexError, ValueError):
            return 0
    return 0


def session_id_for(name):
    """The agent session id behind a roost name, from evidence only, or "".

    First the hook log: roost-watch records ROOST_NAME with the session id
    of every event, so the latest event for the name is the current session
    -- still right after a /clear. Failing that (a session that has not run a
    hook since it started), the live process itself: Claude Code puts its
    session id in CLAUDE_CODE_SESSION_ID, next to the ROOST_NAME the session
    was launched with. Never the newest file in a folder: another run in the
    same folder would win that, and show somebody else's conversation.

    The name in the log is only as good as the environment the hook ran in,
    and codex runs every session's hooks in one shared app-server, started
    by whichever session came first and carrying that session's ROOST_NAME:
    a second session's events were logged under the first one's name, and
    the first one's page opened the second one's conversation. So an event
    counts only from the folder the session runs in."""
    if not name or not all(c.isalnum() or c in "-_" for c in name):
        return ""
    try:
        home = _codex_cwd((Path.home() / ".dtach" / (name + ".cmd")).read_text())
    except OSError:
        home = ""
    log = Path.home() / ".roost" / "events.jsonl"
    try:
        with log.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - (1 << 20)))
            tail = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        tail = []
    # Only from the session running now. After a reboot delta's codex
    # started a new conversation, and its page kept showing the October one:
    # the last event under the name was that conversation's SessionEnd, from
    # before the reboot, and the new one had logged nothing yet. An ended
    # session is not the current one, and nor is anything logged before the
    # current process started.
    since = _dtach_started(name)
    for ln in reversed(tail):
        if ('"name": "%s"' % name) not in ln:
            continue
        try:
            ev = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(ev, dict) or (home and ev.get("cwd") != home):
            continue
        # A /btw side chat is a thread of its own, under the same name: its
        # start took the page to a conversation of three questions, and its
        # end read as the session's own and sent the page back to whatever
        # the definition names. It is beside the conversation: not counted.
        if is_side_chat(ev.get("session") or ""):
            continue
        at = ev.get("at")
        if since and isinstance(at, (int, float)) and at < since - 5:
            break                       # older still: from an earlier run
        if ev.get("event") == "SessionEnd":
            break
        sid = ev.get("session") or ""
        if isinstance(sid, str) and sid and all(c.isalnum() or c in "-_" for c in sid):
            return sid
    want = ("ROOST_NAME=" + name).encode()
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        pids = []
    for p in pids:
        try:
            if Path("/proc/%s/comm" % p).read_text().strip() != "claude":
                continue
            env = Path("/proc/%s/environ" % p).read_bytes().split(b"\0")
        except OSError:
            continue
        if want not in env:
            continue
        for kv in env:
            if kv.startswith(b"CLAUDE_CODE_SESSION_ID="):
                sid = kv.split(b"=", 1)[1].decode(errors="replace")
                if sid and all(c.isalnum() or c in "-_" for c in sid):
                    return sid
    return ""


def claude_sid_by_tmux():
    """tmux session name -> transcript id, for the live Claude sessions.
    The two halves of a session -- its pane and its transcript -- are found
    by different keys, and this is the join."""
    out = {}
    for f in claude_files(60):
        if f["name"]:
            out.setdefault(f["name"], f["file"])
    return out

def _queued(o):
    """(who, text) for a message Claude Code took while it was working, or
    None for any other line.

    A message typed while Claude Code is busy is not written as a "user"
    record. It is queued, and when Claude Code takes it the transcript gets
    an "attachment" of type queued_command carrying the prompt. Reading only
    "user" records dropped every one of them -- which is most of what anyone
    types, since the agent is usually busy -- and that is how messages
    vanished from the history.

    who is "user" for something a person typed, and "env" for the rest that
    arrives the same way: background-task notices, other sessions' messages,
    subagent hand-backs. Older transcripts carry no origin; a prompt there
    is a person's unless it opens with one of those tags."""
    if o.get("type") != "attachment":
        return None
    a = o.get("attachment") or {}
    if a.get("type") != "queued_command":
        return None
    p = a.get("prompt")
    if isinstance(p, str):
        text = p
    else:
        parts = []
        for b in p or []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text":
                parts.append(b.get("text") or "")
            elif b.get("type") == "image":
                parts.append("[image]")
        text = "\n".join(x for x in parts if x)
    origin = a.get("origin") or {}
    human = (a.get("commandMode") == "prompt"
             and (origin.get("kind") == "human"
                  or (not origin and not text.lstrip().startswith(
                      ("<task-notification", "<cross-session-message", "<agent-message")))))
    return ("user" if human else "env"), text


def _claude_full(o, rows):
    """Every entry, tool calls and thinking included, for the view that asks
    for them. The conversation-only reader above drops these."""
    q = _queued(o)
    if q:
        rows.append((q[0], strip_injected(q[1]) or q[1] if q[0] == "user" else q[1]))
        return
    t = o.get("type")
    if t not in ("user", "assistant"):
        return
    if o.get("isMeta"):
        t = "env"                         # not typed; see _claude_rows
    msg = o.get("message") or {}
    content = msg.get("content")
    if isinstance(content, str):
        rows.append((t, strip_injected(content) or content))
        return
    for b in content or []:
        bt = b.get("type")
        if bt == "text":
            raw = b.get("text") or ""
            rows.append((t, strip_injected(raw) if t == "user" else raw))
        elif bt == "thinking":
            rows.append(("thinking", b.get("thinking") or ""))
        elif bt == "image":
            rows.append((t, "[image]"))
        elif bt == "tool_use":
            rows.append(("tool " + (b.get("name") or ""),
                         json.dumps(b.get("input") or {}, indent=2)[:20000]))
        elif bt == "tool_result":
            rows.append(("output", _text_of(b.get("content"))))

# ------------------------------------------------------------- Grok Build
# Grok keeps a session as a folder, ~/.grok/sessions/<its folder, URL-quoted>/
# <session id>/, as seen on a real one (1.0.122): chat_history.jsonl is the
# conversation, a line a message; prompt_history.jsonl beside the sessions is
# what was typed and when; active_sessions.json says which process has which
# session open. The lines of the conversation carry no time.
GROK_HOME = Path.home() / ".grok"
_GROK_ID = _re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_GROK_QUERY = _re.compile(r"<user_query>\n?(.*?)\n?</user_query>", _re.S)


def grok_path(sid):
    """A session's conversation file, by its id -- which arrives in a query
    string, so it is an id and nothing else before it is looked for."""
    if not _GROK_ID.fullmatch(sid or ""):
        return None
    return _found("grok", sid, lambda: (GROK_HOME / "sessions").glob("*/%s/chat_history.jsonl" % sid))


def grok_cwd(path):
    """The folder a session works in: its folder's name is that, quoted."""
    from urllib.parse import unquote
    return unquote(path.parent.parent.name)


def _is_grok(path):
    return (GROK_HOME / "sessions") in path.parents


def grok_session_for(name, cmd):
    """The id of the session the card `name` has open, or "".

    By evidence first: Grok records which process holds which session, and a
    session roost started carries its card's name in its environment. Two
    Grok cards in one folder are told apart that way. With no such process
    -- the card is stopped -- the newest session of its folder that no other
    card's process holds."""
    from urllib.parse import quote
    cwd = _codex_cwd(cmd)
    if not cwd:
        return ""
    others = set()
    try:
        active = json.loads((GROK_HOME / "active_sessions.json").read_text())
    except (OSError, ValueError):
        active = []
    for a in active if isinstance(active, list) else []:
        if not isinstance(a, dict) or not _GROK_ID.fullmatch(str(a.get("session_id") or "")):
            continue
        try:
            env = Path("/proc/%d/environ" % int(a.get("pid"))).read_bytes().split(b"\0")
        except (OSError, TypeError, ValueError):
            continue                               # that process is gone
        if b"ROOST_NAME=" + name.encode() in env:
            return a["session_id"]
        others.add(a["session_id"])
    best, at = "", 0
    try:
        for f in (GROK_HOME / "sessions" / quote(os.path.realpath(cwd), safe="")).glob("*/chat_history.jsonl"):
            sid = f.parent.name
            if _GROK_ID.fullmatch(sid) and sid not in others and f.stat().st_mtime > at:
                best, at = sid, f.stat().st_mtime
    except OSError:
        pass
    return best


def grok_state(name, cmd):
    """("working" | "waiting" | "idle" | "", the tool it asks about) for the
    Grok card `name`, from the event log its session keeps: a turn started
    and not ended is work, and inside one a permission asked for and not
    yet answered is a question to the person. "" when there is no session
    to read -- not known, which is not the same as idle."""
    sid = grok_session_for(name, cmd)
    f = grok_path(sid) if sid else None
    if f is None:
        return "", ""
    try:
        with open(f.parent / "events.jsonl", "rb") as fh:
            size = fh.seek(0, 2)
            fh.seek(max(0, size - 65536))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return "", ""
    asked = ""
    for line in reversed(lines):
        o = _jobj(line)
        if not isinstance(o, dict):
            continue
        t = o.get("type")
        if t == "turn_ended":
            return "idle", ""
        if t == "permission_resolved" and not asked:
            asked = "-"                           # the newest request has its answer
        elif t == "permission_requested" and not asked:
            return "waiting", str(o.get("tool_name") or "")
        elif t == "turn_started":
            return "working", ""
    # Nothing that says in the last of it: a turn so long its start is out
    # of reach is still a turn; a log with no turn at all is a new session.
    return ("working", "") if lines else ("idle", "")


def _grok_rows(o, rows, hidden, full=False):
    """One line of a Grok conversation -> rows. Returns the hidden count.

    A user line is something typed only when it carries a prompt's number:
    the rest are what Grok puts in that role itself -- the environment, its
    rules, reminders. What was typed is inside <user_query>."""
    t = o.get("type")
    if t == "user":
        if "prompt_index" not in o or o.get("synthetic_reason"):
            return hidden + 1
        text = _text_of(o.get("content"))
        m = _GROK_QUERY.search(text)
        rows.append(("user", m.group(1) if m else text))
    elif t == "assistant":
        text = _text_of(o.get("content"))
        if text.strip():
            rows.append(("assistant", text))
        for call in o.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            if full:
                rows.append(("tool " + str(call.get("name") or ""), str(call.get("arguments") or "")[:20000]))
            else:
                hidden += 1
    elif t == "tool_result":
        if full:
            rows.append(("output", _text_of(o.get("content"))))
        else:
            hidden += 1
    return hidden


def _grok_turns(path, since):
    """[{t, text}] typed into this session at or after `since`: from the list
    of prompts Grok keeps for the folder, which has the time the
    conversation's own lines lack."""
    import datetime as _dt
    out, sid = [], path.parent.name
    try:
        lines = (path.parent.parent / "prompt_history.jsonl").read_text(errors="replace").splitlines()
    except OSError:
        return out
    for line in lines[-2000:]:
        o = _jobj(line)
        if not isinstance(o, dict) or o.get("session_id") != sid or not isinstance(o.get("prompt"), str):
            continue
        try:
            # nanoseconds: more digits than fromisoformat takes
            ts = _re.sub(r"(\.\d{6})\d+", r"\1", str(o.get("timestamp") or "")).replace("Z", "+00:00")
            t = _dt.datetime.fromisoformat(ts).timestamp()
        except ValueError:
            continue
        if t >= since:
            out.append({"t": t, "text": o["prompt"][:SAY_MAX + TURN_ROOM]})
    return out


# ------------------------------------------------------------- Gemini CLI
# Gemini keeps a session as one file, as seen on a real one (0.57):
# ~/.gemini/tmp/<project>/chats/session-<when>-<id>.jsonl, where <project>
# is the name ~/.gemini/projects.json gives the folder. Its first line says
# which session it is; after that a line is a message -- type user, gemini
# or info, with its time -- or a {"$set": ...} that replaces part of the
# session, the whole list of messages included.
GEMINI_HOME = Path.home() / ".gemini"
_GEMINI_REF = _re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]{0,80}):(session-[0-9A-Za-z-]{1,60})")


def gemini_path(ref):
    """A session's file from "<project>:<session file's name>", which
    arrives in a query string: two plain names, and a file that is there."""
    m = _GEMINI_REF.fullmatch(ref or "")
    if not m or ".." in ref:
        return None
    f = GEMINI_HOME / "tmp" / m.group(1) / "chats" / (m.group(2) + ".jsonl")
    return f if f.is_file() and not f.is_symlink() else None


def gemini_cwd(path):
    try:
        return (path.parent.parent / ".project_root").read_text().strip()
    except OSError:
        return ""


def _is_gemini(path):
    return (GEMINI_HOME / "tmp") in path.parents


def gemini_session_for(cmd, name=""):
    """"<project>:<session>" for a card's session, or "".

    The one its own hooks named, where they are installed. Else the newest
    session of the folder its definition works in: Gemini itself does not
    say which process has which session open, so without hooks two Gemini
    cards in one folder show the same one."""
    said = gemini_said(name)[2] if name else ""
    if said:
        p = Path(said)
        ref = "%s:%s" % (p.parent.parent.name, p.stem)
        if p.suffix == ".jsonl" and p.parent.name == "chats" and gemini_path(ref) == p:
            return ref
    cwd = _codex_cwd(cmd)
    if not cwd:
        return ""
    try:
        proj = (json.loads((GEMINI_HOME / "projects.json").read_text()).get("projects") or {}).get(os.path.realpath(cwd))
    except (OSError, ValueError, AttributeError):
        proj = None
    if not isinstance(proj, str):
        return ""
    best, at = "", 0
    try:
        for f in (GEMINI_HOME / "tmp" / proj / "chats").glob("session-*.jsonl"):
            if f.stat().st_mtime > at:
                best, at = f.stem, f.stat().st_mtime
    except OSError:
        pass
    ref = "%s:%s" % (proj, best)
    return ref if best and gemini_path(ref) else ""


_GEMINI_SAID = {}                 # card -> (state, tool, session's file) as its hooks last said

# What each of Gemini's hook events says of its session. BeforeTool comes
# before the question, Notification is the question, AfterTool its answer.
_GEMINI_EVENTS = {"SessionStart": "idle", "BeforeAgent": "working", "BeforeTool": "working",
                  "AfterTool": "working", "Notification": "waiting", "AfterAgent": "idle", "SessionEnd": ""}


def gemini_said(name):
    """(state, the tool it asks about, its session's file) for the Gemini
    card `name`, from roost-watch's log of its hooks -- where they are
    installed (docs/harnesses.md); ("", "", "") where nothing has been heard.

    The log is the last few hundred events of every agent, so what a quiet
    session last said is remembered here rather than looked for again."""
    for e in agent_events():
        if e.get("name") != name:
            continue
        s = _GEMINI_EVENTS.get(e.get("event"))
        if s is not None:
            # Not every event names the file: the last that did stands.
            _GEMINI_SAID[name] = (s, str(e.get("tool") or "") if s == "waiting" else "",
                                  str(e.get("transcript_path") or "") or _GEMINI_SAID.get(name, ("", "", ""))[2])
    return _GEMINI_SAID.get(name, ("", "", ""))


def harness_state(harness, name, cmd):
    """("working" | "waiting" | "idle" | "", tool) for a card of a harness
    that says what it is doing; ("", "") for one that does not, or has not."""
    if harness == "grok":
        return grok_state(name, cmd)
    if harness == "gemini":
        return gemini_said(name)[:2]
    if harness == "opencode":
        # From its newest answer: finished or failed is idle, anything
        # else is work. Its questions are not read yet.
        sid = opencode_session_for(cmd)
        return (opencode_conv(sid)["state"] if sid else ""), ""
    if harness == "pi":
        return pi_state(cmd), ""
    return "", ""


def _gemini_text(o):
    c = o.get("content")
    return c if isinstance(c, str) else _text_of(c)


def _gemini_rows(o, rows, hidden, ts=None, full=False):
    """One line of a Gemini session -> rows. Returns the hidden count.

    The first message of every session is Gemini's own account of where it
    is, in the user's role: not something typed."""
    if isinstance(o.get("$set"), dict):
        msgs = o["$set"].get("messages")
        if isinstance(msgs, list):
            # The whole conversation, again: what was read of it is replaced.
            del rows[:]
            if ts is not None:
                del ts[:]
            hidden = 0
            for m in msgs:
                if isinstance(m, dict):
                    n = len(rows)
                    hidden = _gemini_rows(m, rows, hidden, None, full)
                    if ts is not None:
                        ts.extend([_line_stamp(m)] * (len(rows) - n))
        return hidden
    t = o.get("type")
    if t == "user":
        text = _gemini_text(o)
        if text.lstrip().startswith("<session_context>"):
            return hidden + 1
        rows.append(("user", text))
    elif t == "gemini":
        text = _gemini_text(o)
        if text.strip():
            rows.append(("assistant", text))
        for call in o.get("toolCalls") or []:
            if not isinstance(call, dict):
                continue
            if full:
                rows.append(("tool " + str(call.get("name") or ""), json.dumps(call.get("args") or {}, indent=2)[:20000]))
                if call.get("result") is not None:
                    rows.append(("output", json.dumps(call.get("result"))[:20000]))
            else:
                hidden += 1
    elif t:
        hidden += 1                               # info, error: Gemini's own notices
    return hidden


def _gemini_turns(path, since):
    """[{t, text}] typed into this session at or after `since`."""
    import datetime as _dt
    rows, ts = [], []
    try:
        for line in path.read_text(errors="replace").splitlines():
            o = _jobj(line)
            if isinstance(o, dict):
                _gemini_rows(o, rows, 0, ts)
                ts.extend([_line_stamp(o)] * (len(rows) - len(ts)))
    except OSError:
        return []
    out = []
    for (role, text), stamp in zip(rows, ts):
        if role != "user" or not stamp:
            continue
        try:
            t = _dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if t >= since:
            out.append({"t": t, "text": text[:SAY_MAX + TURN_ROOM]})
    return out


# --------------------------------------------------------------------- Pi
# Pi keeps a session as one file, as seen on a real one (1.12.0, format 3):
# ~/.pi/agent/sessions/--<its folder, slashes as dashes>--/<when>_<id>.jsonl.
# The first line says which session and folder; after it a line of type
# "message" holds one -- role system, user, assistant or toolResult, its
# content a list of parts -- and the other types are Pi's own bookkeeping
# (the model chosen, the thinking level).
PI_HOME = Path.home() / ".pi" / "agent"
_PI_DONE = ("stop", "length", "error", "aborted")       # an answer that ends a turn, by its stopReason


def pi_path(sid):
    """A session's file by its id, which arrives in a query string: an id
    and nothing else before it is looked for."""
    if not _GROK_ID.fullmatch(sid or ""):
        return None
    return _found("pi", sid, lambda: (PI_HOME / "sessions").glob("*/*_%s.jsonl" % sid))


def _is_pi(path):
    return (PI_HOME / "sessions") in path.parents


def pi_session_for(cmd):
    """The id of the newest session of the folder a card works in, or "".
    Pi does not say which process has which session, so two Pi cards in
    one folder show the same one."""
    cwd = _codex_cwd(cmd)
    if not cwd:
        return ""
    d = PI_HOME / "sessions" / ("--" + os.path.realpath(cwd).strip("/").replace("/", "-") + "--")
    best, at = "", 0
    try:
        for f in d.glob("*_*.jsonl"):
            sid = f.stem.rsplit("_", 1)[-1]
            if _GROK_ID.fullmatch(sid) and f.stat().st_mtime > at:
                best, at = sid, f.stat().st_mtime
    except OSError:
        pass
    return best


def pi_cwd(path):
    try:
        with path.open("rb") as fh:
            o = _jobj(fh.readline())
        return str(o.get("cwd") or "") if isinstance(o, dict) else ""
    except OSError:
        return ""


def _pi_rows(o, rows, hidden, full=False):
    """One line of a Pi session -> rows. Returns the hidden count."""
    if o.get("type") != "message" or not isinstance(o.get("message"), dict):
        return hidden
    m = o["message"]
    role, content = m.get("role"), m.get("content")
    parts = content if isinstance(content, list) else [{"type": "text", "text": content}] if isinstance(content, str) else []
    if role in ("user", "assistant"):
        for p in parts:
            if not isinstance(p, dict):
                continue
            t = p.get("type")
            if t == "text" and isinstance(p.get("text"), str) and p["text"].strip():
                rows.append((role, p["text"]))
            elif t == "toolCall" and full:
                rows.append(("tool " + str(p.get("name") or ""), json.dumps(p.get("arguments") or {}, indent=2)[:20000]))
            elif t in ("toolCall", "thinking", "image"):
                hidden += 1
        # An answer that failed says so: otherwise it is a turn with no answer.
        if role == "assistant" and m.get("stopReason") == "error":
            rows.append(("assistant", "**The request failed**: %s" % str(m.get("errorMessage") or "no reason given")[:2000]))
    elif role == "toolResult":
        if full:
            rows.append(("output", _text_of(parts)[:20000]))
        else:
            hidden += 1
    elif role:
        hidden += 1                               # system: Pi's own instructions
    return hidden


def pi_state(cmd):
    """"working" | "idle" | "" for a Pi card, from the last message of its
    session: an answer that ended its turn is idle; a message typed, a tool
    called or a tool's result with no answer after it yet is work."""
    sid = pi_session_for(cmd)
    f = pi_path(sid) if sid else None
    if f is None:
        return ""
    try:
        with open(f, "rb") as fh:
            size = fh.seek(0, 2)
            fh.seek(max(0, size - 262144))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        o = _jobj(line)
        if not isinstance(o, dict) or o.get("type") != "message" or not isinstance(o.get("message"), dict):
            continue
        m = o["message"]
        if m.get("role") == "assistant":
            return "idle" if m.get("stopReason") in _PI_DONE else "working"
        if m.get("role") in ("user", "toolResult"):
            return "working"
    return "idle"                                 # a session nothing has been typed into


def _pi_turns(path, since):
    import datetime as _dt
    out = []
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        o = _jobj(line)
        if not isinstance(o, dict) or o.get("type") != "message":
            continue
        m = o.get("message") if isinstance(o.get("message"), dict) else {}
        if m.get("role") != "user":
            continue
        try:
            t = _dt.datetime.fromisoformat(str(o.get("timestamp") or "").replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        text = m.get("content") if isinstance(m.get("content"), str) else _text_of(m.get("content"))
        if t >= since and text:
            out.append({"t": t, "text": text[:SAY_MAX + TURN_ROOM]})
    return out


# --------------------------------------------------------------- OpenCode
# OpenCode keeps every session in one SQLite database, as seen on a real
# one (1.19.6): `session` (its folder, when it last changed), `message`
# (whose it is, when, and a JSON of its role, its times, its error) and
# `part` (a message's pieces: text, reasoning, a tool call, step marks).
# Read only, and never held open: OpenCode itself is writing to it.
OPENCODE_DB = Path.home() / ".local" / "share" / "opencode" / "opencode.db"
_OC_ID = _re.compile(r"ses_[A-Za-z0-9]{8,48}")
_OC_CONV = {}                     # (session, full) -> (what the database was, the conversation)


def _oc_query(sql, args=()):
    import sqlite3
    try:
        db = sqlite3.connect("file:%s?mode=ro" % OPENCODE_DB, uri=True, timeout=2)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()
    except (sqlite3.Error, OSError, ValueError):
        return []


def opencode_path(sid):
    """A session's place in the database, as a path the rest can carry: the
    database's own with the session's id after it. The id arrives in a
    query string, so it is an id, and of a session that is there."""
    if not _OC_ID.fullmatch(sid or "") or not _oc_query("select 1 from session where id = ?", (sid,)):
        return None
    return OPENCODE_DB / sid


def _is_opencode(path):
    return path.parent == OPENCODE_DB


def opencode_session_for(cmd):
    """The id of the newest session of the folder a card works in, or "".
    OpenCode does not say which process has which session, so two OpenCode
    cards in one folder show the same one."""
    cwd = _codex_cwd(cmd)
    if not cwd:
        return ""
    hit = _oc_query("select id from session where directory = ? and time_archived is null "
                    "order by time_updated desc limit 1", (os.path.realpath(cwd),))
    return hit[0][0] if hit and _OC_ID.fullmatch(str(hit[0][0])) else ""


def _oc_stamp(ms):
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms / 1000.0)) + ".%03dZ" % (int(ms) % 1000)
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def opencode_conv(sid, full=False):
    """{"rows", "ts", "hidden", "kinds", "ess", "state"} for a session: what
    was typed and what was answered, and -- since an answer that failed is
    the thing a person most needs to see -- the error where there was one.
    Built again only when the database has been written to."""
    try:
        sig = tuple(Path(str(OPENCODE_DB) + x).stat().st_mtime if Path(str(OPENCODE_DB) + x).exists() else 0 for x in ("", "-wal"))
    except OSError:
        sig = (0, 0)
    hit = _OC_CONV.get((sid, full))
    if hit and hit[0] == sig:
        return hit[1]
    rows, ts, hidden, last = [], [], 0, None
    parts = {}
    for mid, data in _oc_query("select message_id, data from part where session_id = ? order by time_created, id", (sid,)):
        o = _jobj(data) if isinstance(data, (str, bytes)) else None
        if isinstance(o, dict):
            parts.setdefault(mid, []).append(o)
    for mid, created, data in _oc_query("select id, time_created, data from message where session_id = ? order by time_created, id", (sid,)):
        m = _jobj(data) if isinstance(data, (str, bytes)) else None
        if not isinstance(m, dict):
            continue
        role, n = m.get("role"), len(rows)
        if role not in ("user", "assistant"):
            continue
        last = m
        for p in parts.get(mid, []):
            t = p.get("type")
            if t == "text" and isinstance(p.get("text"), str) and p["text"].strip() and not p.get("synthetic"):
                rows.append((role, p["text"]))
            elif t == "tool" and full:
                st = p.get("state") if isinstance(p.get("state"), dict) else {}
                rows.append(("tool " + str(p.get("tool") or ""), json.dumps(st.get("input") or {}, indent=2)[:20000]))
                if st.get("output") is not None:
                    rows.append(("output", str(st.get("output"))[:20000]))
            elif t in ("tool", "reasoning"):
                hidden += 1
        err = m.get("error") if isinstance(m.get("error"), dict) else None
        if err:
            msg = (err.get("data") or {}).get("message") if isinstance(err.get("data"), dict) else None
            rows.append(("assistant", "**The request failed** (%s): %s" % (err.get("name") or "error", str(msg or err.get("message") or "")[:2000])))
        ts.extend([_oc_stamp(created)] * (len(rows) - n))
    # Working until the last answer says it is finished, or failed.
    state = ""
    if last is not None:
        done = last.get("role") == "assistant" and ((last.get("time") or {}).get("completed") or last.get("error"))
        state = "idle" if done else "working"
    kinds = [_codex_kind(r, b) for r, b in rows]
    c = {"rows": rows, "ts": ts, "hidden": hidden, "kinds": kinds,
         "ess": [_codex_essential(kinds, rows, i) for i in range(len(rows))], "state": state}
    _OC_CONV[(sid, full)] = (sig, c)
    if len(_OC_CONV) > 64:
        _OC_CONV.pop(next(iter(_OC_CONV)))
    return c


def opencode_turns(sid, since):
    import datetime as _dt
    c, out = opencode_conv(sid), []
    for (role, text), stamp in zip(c["rows"], c["ts"]):
        if role != "user" or not stamp:
            continue
        try:
            t = _dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if t >= since:
            out.append({"t": t, "text": text[:SAY_MAX + TURN_ROOM]})
    return out


def opencode_cwd(sid):
    hit = _oc_query("select directory from session where id = ?", (sid,))
    return str(hit[0][0]) if hit and hit[0][0] else ""


def _claude_rows(o, rows, hidden):
    """One transcript line -> conversation rows. Returns the hidden count."""
    q = _queued(o)
    if q:
        if q[0] != "user":
            return hidden + 1             # a notice or a peer, not typed here
        rows.append(("user", strip_injected(q[1]) or q[1]))
        return hidden
    t = o.get("type")
    if t not in ("user", "assistant"):
        return hidden                     # bookkeeping, not conversation
    if o.get("isMeta"):
        return hidden + 1                 # injected into the user role
    msg = o.get("message") or {}
    content = msg.get("content")
    if isinstance(content, str):
        rows.append(("user", strip_injected(content) or content))
        return hidden
    for b in content or []:
        bt = b.get("type")
        if bt == "text":
            raw = b.get("text") or ""
            rows.append((t, strip_injected(raw) if t == "user" else raw))
        elif bt == "thinking":
            rows.append(("thinking", b.get("thinking") or ""))
        elif bt == "image":
            rows.append((t, "[image]"))   # base64; not worth carrying here
        else:
            hidden += 1                   # tool_use / tool_result
    return hidden

# --------------------------------------------------------- rollout cache
# A rollout is append-only JSONL, and the machinery in it dwarfs the
# conversation: t42 is 200MB of which 127 entries are things anyone said.
# Re-reading that on every 5s poll cost ~200ms of CPU per open page, so the
# conversation is kept in memory and only the newly appended bytes are
# parsed. Tool bodies are NOT kept — they are the 200MB — so asking for them
# still re-reads the file, which is the rare case.

_ROLL = {}
_ROLL_CHUNK = 4 << 20
FULL_READ_MAX = 48 << 20     # past this the everything view reads the tail
# One parse at a time per file. Without this, the count poll and the page
# fetch both start a full read of the same transcript, and a second viewer
# starts two more -- four passes over a 71MB file at once, each holding every
# message it has parsed so far. That is how the server reached 3.5GB and
# stopped answering. The lock makes the others wait for the first one's
# result instead of duplicating it.
import threading as _threading
_ROLL_LOCKS = {}
_ROLL_LOCKS_GUARD = _threading.Lock()

def _roll_lock(key):
    with _ROLL_LOCKS_GUARD:
        lk = _ROLL_LOCKS.get(key)
        if lk is None:
            lk = _ROLL_LOCKS[key] = _threading.Lock()
        return lk

# (For codex 0.180, where "/goal <words>" sets nothing, see goal_state.)
# A codex goal, set with /goal. The command is run, not said, so the
# transcript has no message for it -- only this event -- and a /goal sent
# from the web view left nothing on the page: it seemed not to work at all,
# though codex had taken it.
#
# Two forms. Up to codex 0.172 a thread_goal_updated event carried the
# objective and its status. By 0.179 "/goal <words>" is recorded as a user
# message, and the goal as the output of a tool codex calls on itself --
# a function_call_output named goal_objective -- with no event at all: the
# goal was set, ran for an hour and forty minutes, and the page said there
# was none. That form has no status; it is shown as active.
_GOAL_MARKS = (b'"thread_goal_updated"', b'"goal_objective"')


def _goal_of(o):
    p = o.get("payload") or {}
    if not isinstance(p, dict):
        return None
    if o.get("type") == "response_item":
        if p.get("type") == "function_call_output" and p.get("name") == "goal_objective" \
           and isinstance(p.get("output"), str) and p["output"].strip():
            return {"objective": p["output"].strip()[:2000], "status": "active"}
        return None
    if o.get("type") != "event_msg":
        return None
    if p.get("type") != "thread_goal_updated":
        return None
    g = p.get("goal") or {}
    if not isinstance(g, dict) or not isinstance(g.get("objective"), str):
        return None
    return {"objective": g["objective"][:2000], "status": str(g.get("status") or "")[:40]}


def _goal_asked(o):
    """A user message that is "/goal <words>": what was asked for, whether
    or not a goal came of it."""
    p = o.get("payload") or {}
    if o.get("type") != "response_item" or not isinstance(p, dict) \
       or p.get("type") != "message" or p.get("role") != "user":
        return None
    for c in p.get("content") or []:
        t = c.get("text") if isinstance(c, dict) else None
        if isinstance(t, str) and t.lstrip().startswith("/goal "):
            words = t.lstrip()[len("/goal "):].strip()
            if words and words.lower() not in ("pause", "resume", "clear"):
                return {"objective": words[:2000], "t": str(o.get("timestamp") or "")[:40]}
    return None


# Claude Code's own /goal (2.1.358, seen on a throwaway session): a
# condition it checks before stopping, turn after turn, until a second model
# judges it met. Each change is an attachment in its transcript:
#
#   {"type": "goal_status", "met": false, "sentinel": true, "condition": ...}   set
#   {"type": "goal_status", "met": false|true, "condition": ..., "reason": ...}   a verdict after a turn
#   {"type": "goal_status", "met": true, "sentinel": true, "condition": ...}    cleared by its owner
#
# There is no pause: it is active until met or cleared.
_CGOAL_MARK = b'"goal_status"'
_CGOAL = {}                       # path -> (size, the goal)


def claude_goal(path, span=64 << 20):
    """{"objective", "status": "active" | "achieved", "reason", "at"} from
    the last goal_status record in a Claude transcript, or None: no goal,
    or one its owner cleared. Read backwards from the end, the last `span`
    bytes at most, and again only when the file has grown."""
    try:
        size = path.stat().st_size
    except OSError:
        return None
    hit = _CGOAL.get(str(path))
    if hit and hit[0] == size:
        return hit[1]
    goal, found = None, False
    try:
        with open(path, "rb") as fh:
            end, carry, floor = size, b"", max(0, size - span)
            while end > floor and not found:
                start = max(floor, end - (4 << 20))
                fh.seek(start)
                buf = fh.read(end - start) + carry
                k = buf.rfind(_CGOAL_MARK)
                while k >= 0 and not found:
                    a = buf.rfind(b"\n", 0, k) + 1
                    b = buf.find(b"\n", k)
                    if a == 0 and start > floor:
                        break                   # its line starts in the chunk before
                    line = buf[a:b if b >= 0 else len(buf)]
                    # The words also sit inside what an agent read or wrote
                    # about goals: only the record itself counts, and it is short.
                    o = _jobj(line) if len(line) < (64 << 10) else None
                    att = o.get("attachment") if isinstance(o, dict) and o.get("type") == "attachment" else None
                    if isinstance(att, dict) and att.get("type") == "goal_status" and isinstance(att.get("condition"), str):
                        found = True
                        if not (att.get("met") and att.get("sentinel")):
                            goal = {"objective": att["condition"], "status": "achieved" if att.get("met") else "active",
                                    "reason": str(att.get("reason") or "")[:4000], "at": str(o.get("timestamp") or "")}
                    k = buf.rfind(_CGOAL_MARK, 0, a) if a > 0 else -1
                cut = buf.find(b"\n")
                carry = buf[:cut] if cut >= 0 else buf
                end = start
    except OSError:
        return None
    _CGOAL[str(path)] = (size, goal)
    if len(_CGOAL) > 256:
        _CGOAL.pop(next(iter(_CGOAL)))
    return goal


def goal_of_file(path):
    """The last goal event in a rollout, read backwards from its end."""
    return goal_state(path)[0]


# By codex 0.180 "/goal" in its terminal is a switch for persistent mode and
# takes no words: "/goal <words>" from the message box is a message like any
# other, and there is a goal only if the model then makes one with its own
# tool -- which a thread that never had a goal does not have. One sent to
# such a session was worked on for a quarter of an hour, written to a file by
# the model ("Goal recorded"), and the page went on offering "set goal" as
# if nothing had been asked. So the asking is found too, and said.
_ASKED_MARK = b'"/goal '


def goal_state(path):
    """(goal, asked): the last goal event in a rollout, and the last
    "/goal <words>" sent after it that no goal came of -- either may be None.

    Read backwards from the end, not through rollout_conv: after a restart
    that parses the whole file first -- alpha's is a gigabyte, minutes of
    work -- and the goal button, asking every second and a half, got its
    answers late or stale, gave up, and showed the state before the tap, so
    the next tap did the opposite. Goal events are rare and small; the
    newest is found from the end."""
    asked = None
    marks = _GOAL_MARKS + (_ASKED_MARK,)
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            end = fh.tell()
            carry = b""
            while end > 0:
                start = max(0, end - (4 << 20))
                fh.seek(start)
                buf = fh.read(end - start) + carry
                last = lambda upto: max(buf.rfind(mk, 0, upto) for mk in marks)
                k = last(len(buf))
                while k >= 0:
                    a = buf.rfind(b"\n", 0, k) + 1
                    b = buf.find(b"\n", k)
                    if a > 0 or start == 0:
                        line = buf[a:b if b >= 0 else len(buf)]
                        # A message someone typed is short. The same words
                        # also sit inside the megabytes a compaction keeps,
                        # which are not worth parsing to learn that.
                        if buf.startswith(_ASKED_MARK, k) and len(line) > (256 << 10):
                            k = last(a)
                            continue
                        o = _jobj(line) or {}
                        g = _goal_of(o)
                        if g:
                            return g, asked
                        if asked is None:
                            asked = _goal_asked(o)
                    else:
                        break               # its line starts in the chunk before
                    k = last(a)
                # Keep the first, partial line for the next chunk back.
                cut = buf.find(b"\n")
                carry = buf[:cut] if cut >= 0 else buf
                end = start
    except OSError:
        pass
    return None, asked


# What "/goal" does have on codex 0.180: persistent mode. Bare "/goal" in
# its terminal switches it on -- the session then works at what it is sent
# until it judges it done -- and the "goal" is that mode and the task, with
# no goal record at all: "/goal pause" there answers "No goal is currently
# set". One was switched on in a terminal and ran a single turn for eleven
# hours with the page showing no goal, nothing to say it was on, and no
# word that this was why the session never stopped.
#
# codex writes it at once, as the effort of the thread's settings.
def codex_persistent(path, span=48 << 20):
    """True or False: is the thread in persistent mode, by its last settings
    record. None when it has none in its last `span` bytes."""
    mark = b'"thread_settings_applied"'
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            end = fh.tell()
            stop = max(0, end - span)
            carry = b""
            while end > stop:
                start = max(stop, end - (4 << 20))
                fh.seek(start)
                buf = fh.read(end - start) + carry
                k = buf.rfind(mark)
                while k >= 0:
                    a = buf.rfind(b"\n", 0, k) + 1
                    b = buf.find(b"\n", k)
                    if a == 0 and start > 0:
                        break                   # its line starts in the chunk before
                    line = buf[a:b if b >= 0 else len(buf)]
                    o = _jobj(line) if len(line) < (1 << 20) else None
                    p = (o or {}).get("payload") or {}
                    s = p.get("thread_settings") if isinstance(p, dict) else None
                    if p.get("type") == "thread_settings_applied" and isinstance(s, dict) and "reasoning_effort" in s:
                        return s.get("reasoning_effort") == "persistent"
                    k = buf.rfind(mark, 0, a)
                cut = buf.find(b"\n")
                carry = buf[:cut] if cut >= 0 else buf
                end = start
    except OSError:
        pass
    return None


# codex asking the person something -- request_user_input(_async): titled
# questions with options. A tool call, so the web view hid it, and the
# questions were only answerable in the terminal ("2 questions · shift+← to
# answer") on a session driven from the web tab.
def _questions_of(pl):
    if pl.get("type") != "function_call" or not str(pl.get("name") or "").startswith("request_user_input"):
        return None
    try:
        a = json.loads(pl.get("arguments") or "{}")
    except ValueError:
        return None
    qs = []
    for q in (a.get("questions") or [])[:8] if isinstance(a, dict) else []:
        if not isinstance(q, dict):
            continue
        title = str(q.get("title") or q.get("question") or "")[:1000]
        opts = [str(o)[:300] for o in (q.get("options") or [])[:8] if isinstance(o, (str, int, float))]
        if title:
            qs.append({"title": title, "options": opts})
    return qs or None


def _goal_text(g):
    st = g.get("status") or ""
    return "goal: " + g["objective"] + ("" if st in ("", "active") else " · " + st)


def rollout_conv(path, _depth=0):
    """Cached conversation rows for a rollout, brought up to date.

    Returns {"rows", "hidden", "kinds", "ess"}. Rows are (role, text) for
    user and assistant entries only."""
    if _is_opencode(path):                 # not a file of lines: a session in OpenCode's database
        return opencode_conv(path.name)
    own = _rollout_conv_one(path)
    # A forked codex thread is its parent's conversation up to the fork, then
    # its own (see _codex_meta). The parent is read the same way, so a fork
    # of a fork of a fork is one conversation too.
    if _depth < 60:
        parent = codex_parent(path)
        if parent is not None:
            return _conv_joined(path, own, rollout_conv(parent, _depth + 1),
                                _codex_meta(path).get("timestamp") or "")
    return own


_JOINED = {}                      # path -> (what it was built from, the result)
FORK_MARK = "codex continued in a new thread here"


def _conv_joined(path, own, par, forked_at):
    """The parent's rows written before the fork, a mark, then the fork's.

    Cut by time, not by codex's ordinal: every row carries the stamp of its
    line, and a parent that went on after a side chat was opened must not
    lend the side chat what it said afterwards. Built again only when either
    side has grown, since a page asks every few seconds whether anything
    changed and the parent can be a gigabyte's worth of rows."""
    key = str(path)
    sig = (id(own), len(own["rows"]), id(par), len(par["rows"]), forked_at)
    hit = _JOINED.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    pts = list(par.get("ts") or [])
    n = len(par["rows"])
    pts += [""] * (n - len(pts))
    cut = forked_at[:19]
    while cut and n > 0 and pts[n - 1][:19] > cut:
        n -= 1
    rows = par["rows"][:n] + [("compacted", FORK_MARK)] + own["rows"]
    kinds = par["kinds"][:n] + ["mark"] + own["kinds"]
    ess = par["ess"][:n] + [True] + own["ess"]
    # Whether something said ends its turn depends on what follows it, and
    # what follows the parent's last words is now the fork: judge those again.
    k = n
    while k > 0 and kinds[k - 1] != "ask":
        k -= 1
    for i in range(k, n):
        ess[i] = _codex_essential(kinds, rows, i)
    out = {"rows": rows, "kinds": kinds, "ess": ess,
           "ts": pts[:n] + [forked_at] + list(own.get("ts") or []),
           "hidden": par.get("hidden", 0) + own.get("hidden", 0)}
    goal = own.get("goal") or par.get("goal")
    if goal:
        out["goal"] = goal
    _JOINED[key] = (sig, out)
    return out


# The conversation, kept across a restart. It lived in memory only, so every
# restart -- every deploy -- threw it away, and every open page then asked
# for its own at once: 880 MB of transcripts parsed again on the one core a
# Python server has, a minute in which the dashboard took 23 seconds and the
# list of sessions to forward to 35 (docs/health.md's first minute of
# numbers). What is kept is what the parse produced -- the rows, when each
# was written, how far into the file they reach -- so a start reads that and
# parses only what was appended since.
#
# Appended to, like the transcript it mirrors: a line a row, then a mark
# saying how far the file had been read when they were written. A copy cut
# short is good up to its last mark. Thrown away and made again when the
# transcript is a different file, or when the code that reads transcripts
# has changed -- its own text is hashed into the copy, so a fix to the
# parser is not hidden behind rows the old one made.
CONV_DIR = Path.home() / ".roost" / "conv"
CONV_SAVE_S = 120
CONV_KEEP_S = 14 * 86400
_CONV_V = []


def _conv_v():
    if not _CONV_V:
        import hashlib
        import inspect
        src = "".join(inspect.getsource(f) for f in (
            _rollout_conv_locked, _claude_rows, _grok_rows, _gemini_rows, _pi_rows, _text_of, _goal_of, _goal_text, _questions_of, _line_stamp))
        _CONV_V.append(hashlib.sha1(src.encode()).hexdigest()[:16])
    return _CONV_V[0]


def _conv_file(key):
    import hashlib
    return CONV_DIR / (hashlib.sha1(key.encode()).hexdigest()[:24] + ".jsonl")


def conv_load(key, st):
    """The kept copy of a transcript's conversation, as a cache entry ready
    to be read on from -- or None: none kept, not this file, not this code."""
    try:
        with open(_conv_file(key), "rb") as fh:
            head = json.loads(fh.readline() or b"null")
            if not isinstance(head, dict) or head.get("v") != _conv_v() \
               or head.get("path") != key or head.get("ino") != st.st_ino:
                return None
            rows, ts, good = [], [], None
            for line in fh:
                if not line.endswith(b"\n"):
                    break                          # cut short while being written
                o = json.loads(line)
                if "r" in o:
                    rows.append((o["r"][0], o["r"][1]))
                    ts.append(o.get("t", ""))
                elif o.get("n") == len(rows):
                    good = o
    except (OSError, ValueError, TypeError, IndexError, KeyError):
        return None
    if not good or not isinstance(good.get("off"), int) or good["off"] > st.st_size:
        return None
    n = good["n"]
    c = {"rows": rows[:n], "ts": ts[:n], "hidden": int(good.get("hidden") or 0), "off": good["off"],
         "ino": st.st_ino, "kinds": [], "ess": [], "size": -1, "mtime": 0,
         "saved": n, "saved_off": good["off"]}
    if isinstance(good.get("goal"), dict):
        c["goal"] = good["goal"]
    return c


def conv_save(key, c):
    """Write what has been added to a conversation since it was last kept.
    Called with the transcript's lock held."""
    rows, ts = c.get("rows") or [], c.get("ts") or []
    done = c.get("saved")
    if done == len(rows) and c.get("saved_off") == c.get("off"):
        return False
    row = lambda i: json.dumps({"r": [rows[i][0], rows[i][1]], "t": ts[i] if i < len(ts) else ""},
                               separators=(",", ":"))
    mark = json.dumps({"n": len(rows), "off": c["off"], "hidden": c.get("hidden", 0), "goal": c.get("goal")},
                      separators=(",", ":"))
    f = _conv_file(key)
    try:
        CONV_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        if done is None or not f.exists():
            tmp = str(f) + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(json.dumps({"v": _conv_v(), "path": key, "ino": c["ino"]}) + "\n")
                for i in range(len(rows)):
                    fh.write(row(i) + "\n")
                fh.write(mark + "\n")
            os.replace(tmp, f)
        else:
            fd = os.open(str(f), os.O_WRONLY | os.O_APPEND, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write("".join(row(i) + "\n" for i in range(done, len(rows))) + mark + "\n")
    except (OSError, ValueError, TypeError):
        return False
    c["saved"], c["saved_off"] = len(rows), c["off"]
    return True


def conv_save_all(wait=5.0):
    """Every conversation in memory that has grown. A transcript being read
    at this moment is waited for only briefly: its turn comes round again."""
    for key, c in list(_ROLL.items()):
        lk = _roll_lock(key)
        if not lk.acquire(timeout=wait):
            continue
        try:
            if _ROLL.get(key) is c:
                conv_save(key, c)
        finally:
            lk.release()


def _conv_saver():
    n = 0
    while True:
        time.sleep(CONV_SAVE_S)
        try:
            with _Bg("conv_save"):
                conv_save_all()
                n += 1
                if n % 30 == 1:                    # hourly: copies nobody has read in a fortnight
                    for f in CONV_DIR.glob("*.jsonl"):
                        if time.time() - f.stat().st_mtime > CONV_KEEP_S:
                            f.unlink()
        except Exception:
            pass


def _rollout_conv_one(path):
    key = str(path)
    with _roll_lock(key):
        try:
            return _rollout_conv_locked(path, key)
        except (TypeError, AttributeError, KeyError, IndexError):
            # A line of the right JSON but the wrong shape. The file is the
            # agent's, so say nothing rather than fail every poll.
            _ROLL.pop(key, None)
            return {"rows": [], "hidden": 0, "kinds": [], "ess": [], "ts": []}

# When each row was written, from its transcript line: both formats stamp
# every line with an ISO time. Kept as a list beside the rows rather than in
# them -- every reader of a row unpacks it as (role, text).
_TS_RE = _re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:?\d\d)?")


def _line_stamp(o):
    t = o.get("timestamp")
    return t if isinstance(t, str) and _TS_RE.fullmatch(t) else ""


def _rollout_conv_locked(path, key):
    try:
        st = path.stat()
    except OSError:
        return {"rows": [], "hidden": 0, "kinds": [], "ess": [], "ts": []}
    c = _ROLL.get(key)
    if c is None:
        c = conv_load(key, st)                     # what the server before this one read
    # A shrunken file, or a different inode, is a different file.
    if not c or c["ino"] != st.st_ino or st.st_size < c["off"]:
        c = {"rows": [], "hidden": 0, "off": 0, "ino": st.st_ino,
             "kinds": [], "ess": [], "ts": [], "size": -1, "mtime": 0}
    elif c["size"] == st.st_size and c["mtime"] == st.st_mtime:
        return c                                   # nothing appended

    rows, hidden = c["rows"], c["hidden"]
    ts = c["ts"]
    stamp = ""
    # Which transcript this is, decided by where it lives.
    is_claude = CLAUDE_PROJECTS in path.parents
    is_grok = _is_grok(path)
    is_gemini = _is_gemini(path)
    is_pi = _is_pi(path)
    try:
        with path.open("rb") as fh:
            fh.seek(c["off"])
            carry = b""
            while True:
                chunk = fh.read(_ROLL_CHUNK)       # bounded memory, not 200MB
                if not chunk:
                    break
                carry += chunk
                cut = carry.rfind(b"\n") + 1      # whole lines only: the tail
                if not cut:                        # may still be being written
                    continue
                for line in carry[:cut].split(b"\n"):
                    if not line:
                        continue
                    o = _jobj(line)
                    if o is None:
                        continue
                    ts.extend([stamp] * (len(rows) - len(ts)))   # the last line's rows
                    stamp = _line_stamp(o)
                    if is_claude:
                        hidden = _claude_rows(o, rows, hidden)
                        continue
                    if is_grok:
                        hidden = _grok_rows(o, rows, hidden)
                        continue
                    if is_gemini:
                        hidden = _gemini_rows(o, rows, hidden, ts)
                        continue
                    if is_pi:
                        hidden = _pi_rows(o, rows, hidden)
                        continue
                    g = _goal_of(o)
                    if g:
                        c["goal"] = g
                        rows.append(("goal", _goal_text(g)))
                        continue
                    if o.get("type") == "compacted":
                        # Codex compacts a long thread and prints a
                        # "Conversation recap" in its TUI. That recap is
                        # rendered, not recorded -- the rollout keeps the
                        # event and an empty message -- so the transcript
                        # cannot show the words. It can at least say where
                        # the thread was cut, which is what makes a jump in
                        # it explicable.
                        w = (o.get("payload") or {}).get("window_number")
                        rows.append(("compacted",
                                     "conversation compacted"
                                     + (" \u00b7 window %s" % w if w else "")))
                        continue
                    if o.get("type") != "response_item":
                        continue
                    pl = o.get("payload") or {}
                    t = pl.get("type")
                    if t == "message":
                        role = pl.get("role", "")
                        if role == "developer":
                            continue
                        rows.append((role, _text_of(pl.get("content"))))
                    elif _questions_of(pl):
                        rows.append(("question", json.dumps(_questions_of(pl))))
                    elif t in ("custom_tool_call", "function_call",
                               "custom_tool_call_output", "function_call_output"):
                        hidden += 1
                c["off"] += cut
                carry = carry[cut:]
    except OSError:
        pass
    ts.extend([stamp] * (len(rows) - len(ts)))
    # Gemini can write its whole conversation again (see _gemini_rows): the
    # copy kept on disk is then not a beginning of this one, so it is
    # written afresh rather than added to.
    if is_gemini:
        c["saved"] = None

    c["hidden"] = hidden
    c["size"], c["mtime"] = st.st_size, st.st_mtime
    # Classification is cheap over the conversation alone, and correct there:
    # the rule asks what the next non-machinery entry is, and this list is
    # nothing but non-machinery.
    c["kinds"] = kinds = [_codex_kind(r, b) for r, b in rows]
    c["ess"] = [_codex_essential(kinds, rows, i) for i in range(len(rows))]
    _ROLL[key] = c
    return c

def _codex_render(rows, kinds, ess, keep, items, skip, frm, md, base, ts=()):
    """The window, and the HTML for it. Shared by the cached
    conversation path and the full re-read that includes tool calls."""
    CAP = 20000     # generous now that it is hidden until asked for
    parts = []
    # Two ways to slice. `frm` is an absolute index from the START of the
    # transcript and is what the terminal page uses: anchoring there means new
    # entries extend the view instead of pushing old ones off the top. `skip`
    # counts back from the newest, for callers that just want the tail.
    if frm is not None:
        lo = max(0, min(frm, len(keep)))
        hi = min(len(keep), lo + items)
    else:
        hi = len(keep) - skip
        lo = max(0, hi - items)
    for i in keep[max(0, lo):max(0, hi)]:
        role, body = rows[i]
        conversation = role in ("user", "assistant")
        if role in ("compacted", "goal"):
            parts.append('<div class="e mark%s" data-k="mark" data-ess="1">'
                         '<span>%s</span></div>' % (" goal" if role == "goal" else "",
                                                    _html.escape(body or "")))
            continue
        if role == "question":
            # Each question with its options as buttons: a tap puts the
            # question and the choice in the message box (the page's
            # .qopt handler), to send as an ordinary message.
            try:
                qs = json.loads(body or "[]")
            except ValueError:
                qs = []
            inner = "".join(
                '<div class="q"><p>%s</p>%s</div>' % (
                    _html.escape(q.get("title", "")),
                    "".join('<button type="button" class="qopt" data-q="%s" data-opt="%s">%s</button>'
                            % (_html.escape(q.get("title", ""), quote=True), _html.escape(o, quote=True),
                               _html.escape(o)) for o in q.get("options") or []))
                for q in qs)
            stamp = ts[i] if i < len(ts) else ""
            parts.append('<details class="e asst ask" data-k="say" data-ess="1"%s open>'
                         '<summary><span class="who">codex asks</span><span class="head">%s</span>'
                         '<span class="size"></span></summary><div class="md qs">%s</div></details>'
                         % (' data-ts="%s"' % _html.escape(stamp) if stamp else "",
                            _html.escape((qs[0].get("title", "") if qs else "")[:80]), inner))
            continue
        cls = ("user" if role == "user" else
               "asst" if role == "assistant" else
               "out" if role == "output" else "tool")
        body = (body or "").strip()
        head, size = _summary(role, body)
        if len(body) > CAP:
            body = body[:CAP] + f"\n… [{len(body) - CAP} more characters]"
        # Only what a person wrote or the model said. A tool call is JSON and
        # its output is a command dump; markdown would mangle both.
        if md and conversation:
            shown = '<div class="md">%s</div>' % md_cached(body, base)
        else:
            shown = "<pre>%s</pre>" % _html.escape(body)
        # When it was written, for the hover: the page turns it into local
        # time and "3 minutes ago" at the moment you look.
        stamp = ts[i] if i < len(ts) else ""
        parts.append(
            '<details class="e {cls}" data-k="{k}" data-ess="{e}"{t}{op}>'
            '<summary><span class="who">{who}</span>'
            '<span class="head">{head}</span><span class="size">{size}</span></summary>'
            '{body}</details>'.format(
                cls=cls, k=kinds[i], e="1" if ess[i] else "0",
                t=' data-ts="%s"' % _html.escape(stamp) if stamp else "",
                op=" open" if conversation else "",
                who=_html.escape(role), head=_html.escape(head),
                size=size, body=shown))
    return ("".join(parts) or "<em>nothing to show</em>"), len(keep)

def codex_html(path, items, skip=0, frm=None, md=True, base="", conv=False):
    """Render the transcript, newest last.

    Everything is a <details>. The conversation (user prompts, assistant
    replies) opens by default because that is what you came to read; tool calls
    and their output stay shut, because a single run of diffs and command dumps
    buries the thread. Each closed entry shows its first line and size, which is
    usually enough to decide whether to open it.

    Skips the developer preamble (a large instruction blob repeated every
    session) and reasoning entries (encrypted, so unreadable anyway)."""
    if conv:
        c = rollout_conv(path)
        rows, kinds, ess = c["rows"], c["kinds"], c["ess"]
        # env is machinery too, and it arrives with role "user" -- which is
        # why it survived the message filter and read as something typed.
        keep = [i for i in range(len(rows)) if kinds[i] in ("ask", "say", "mark")]
        return _codex_render(rows, kinds, ess, keep, items, skip, frm, md, base, c.get("ts") or ())

    if _is_opencode(path):
        c = opencode_conv(path.name, full=True)
        return _codex_render(c["rows"], c["kinds"], c["ess"], list(range(len(c["rows"]))), items, skip, frm, md, base, c["ts"])
    rows, ts, stamp = [], [], ""
    # The machinery-included path reads the file whole, and it has to know
    # both formats too -- the cached path is not the only reader.
    claude = CLAUDE_PROJECTS in path.parents
    # It also keeps every tool call and every tool output, which for a large
    # transcript is the file itself in memory: work is 276MB. Two viewers
    # asking at once is how the server reached 3.5GB and stopped answering.
    # This view is a window onto the end anyway, so past a limit read only
    # the tail -- and say so rather than quietly showing less.
    head_skipped = 0
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    try:
        with open(path, "r", errors="replace") as fh:
            if size > FULL_READ_MAX:
                fh.seek(size - FULL_READ_MAX)
                fh.readline()               # drop the half line at the seam
                head_skipped = 1
            for line in fh:
                o = _jobj(line)
                if o is None:
                    continue
                ts.extend([stamp] * (len(rows) - len(ts)))
                stamp = _line_stamp(o)
                if claude:
                    _claude_full(o, rows)
                    continue
                if _is_grok(path):
                    _grok_rows(o, rows, 0, full=True)
                    continue
                if _is_gemini(path):
                    _gemini_rows(o, rows, 0, ts, full=True)
                    continue
                if _is_pi(path):
                    _pi_rows(o, rows, 0, full=True)
                    continue
                g = _goal_of(o)
                if g:
                    rows.append(("goal", _goal_text(g)))
                    continue
                if o.get("type") == "compacted":
                    w = (o.get("payload") or {}).get("window_number")
                    rows.append(("compacted", "conversation compacted"
                                 + (" \u00b7 window %s" % w if w else "")))
                    continue
                if o.get("type") != "response_item":
                    continue
                pl = o.get("payload") or {}
                t = pl.get("type")
                if t == "message":
                    role = pl.get("role", "")
                    if role == "developer":
                        continue
                    rows.append((role, _text_of(pl.get("content"))))
                elif _questions_of(pl):
                    rows.append(("question", json.dumps(_questions_of(pl))))
                elif t == "custom_tool_call":
                    rows.append(("tool " + (pl.get("name") or ""), pl.get("input") or ""))
                elif t == "function_call":
                    rows.append(("call " + (pl.get("name") or ""), pl.get("arguments") or ""))
                elif t in ("custom_tool_call_output", "function_call_output"):
                    rows.append(("output", _text_of(pl.get("output"))))
    except OSError:
        return "<em>cannot read that session</em>", 0
    ts.extend([stamp] * (len(rows) - len(ts)))

    # What each entry is, and whether it carries the thread. The transcript
    # is mostly machinery: in one real session, 1148 tool calls and their
    # 1148 outputs against 45 user turns — and a third of those turns are the
    # environment blob codex injects as a user message, not something anyone
    # asked. Hiding that by default is what makes the rest readable.
    kinds = [_codex_kind(r, b) for r, b in rows]
    ess = [_codex_essential(kinds, rows, i) for i in range(len(rows))]
    # `conv` drops the machinery before the window is taken, not after. With
    # it taken after, a page of 120 entries was ~110 tool calls that the
    # browser then hid, and a long conversation looked like six messages.
    # Classification still runs over the whole sequence, so a turn boundary
    # is judged against what actually happened.
    keep = [i for i in range(len(rows))
            if not conv or kinds[i] in ("ask", "say", "mark")]

    body, total = _codex_render(rows, kinds, ess, keep, items, skip, frm, md, base, ts)
    if head_skipped:
        body = ('<div class="e out"><pre>Showing the end of a large transcript. Untick &quot;tool calls&quot; for the whole conversation.</pre></div>') + body
    return body, total


# What an open terminal tab has told us about its own screen. In memory
# only, and only for as long as somebody is looking: a page reports when the
# screen settles on a question and again when it stops. Nothing polls, and
# the terminal's own data path is not touched -- a reader that cannot break
# the terminal is worth more than one that sees every session.
SCREEN_SAYS = {}
SCREEN_FRESH = 180      # a report older than this tells us nothing now

def screen_says(name):
    r = SCREEN_SAYS.get(name)
    if not r or time.time() - r.get("t", 0) > SCREEN_FRESH:
        return None
    return r

CODEX_QUIET_S = 40      # no new transcript for this long: it is waiting

def codex_quiet_for(cmd):
    """True when the codex session started by `cmd` has stopped writing."""
    m = _re.search(r"cd\s+(\S+)", cmd or "")
    if not m:
        return False
    try:
        want = str(_xpath(m.group(1)).resolve())
    except (OSError, ValueError, RuntimeError):
        return False
    # codex_files reports the file's NAME, not its path -- stat-ing that was
    # a FileNotFoundError swallowed by the except, so every session looked
    # busy. The listing carries the mtime itself now.
    mine, stirred = _codex_mine(want)
    newest = max((x.get("mt", 0) for x in mine), default=0.0)
    # No transcript at all means it has not started a conversation yet -- a
    # fresh codex sitting on its trust prompt or its composer. That is
    # waiting, not working.
    if not newest:
        return True
    quiet = time.time() - max(newest, stirred)
    if quiet <= CODEX_QUIET_S:
        return False
    # Quiet is not finished. Compacting, codex writes nothing for minutes --
    # 3m 39s on alpha -- and its card and web view said idle while it
    # worked. A turn it has started and not ended (task_started with no
    # task_complete or turn_aborted after it) is still going; only a turn
    # silent for half an hour is taken to have died with its codex.
    f = _codex_path(max(mine, key=lambda x: x.get("mt", 0))["file"])
    if f is not None and quiet < CODEX_OPEN_MAX_S and codex_turn_open(f):
        return False
    return True


CODEX_OPEN_MAX_S = 1800


def _codex_mine(want):
    """(a folder's own threads, when anything of codex's in that folder was
    last written). The second counts codex's helper threads too: while its
    reviewer is passing on a command, or an agent it spawned is working, the
    session's own thread is silent and the session is not idle. Its own
    thread is what is read; all of them are what says it is stirring."""
    every = [x for x in codex_files(80, helpers=True) if x.get("cwd") == want]
    own = {x["file"] for x in codex_files(80)}
    return [x for x in every if x["file"] in own], max((x.get("mt", 0) for x in every), default=0.0)


_TURN_RE = _re.compile(rb'"type"\s*:\s*"(task_started|task_complete|turn_aborted)"')
_TURN = {}                        # path -> (inode, how far it has been read, the last marker seen)


def codex_turn_open(path):
    """True when a rollout's last turn marker opens a turn: task_started with
    no task_complete or turn_aborted after it.

    However far back that marker is. It was looked for in the last 512 KB,
    and a turn in persistent mode runs for hours and writes tens of
    megabytes: the marker was long gone from that window, the turn read as
    closed, and the first forty quiet seconds -- a long command, the
    reviewer at work -- turned a working session's card blue. The file is
    read back to its last marker once, and after that only what has been
    added to it."""
    key = str(path)
    try:
        st = os.stat(path)
        hit = _TURN.get(key)
        with open(path, "rb") as fh:
            if hit and hit[0] == st.st_ino and hit[1] <= st.st_size:
                last, at = hit[2], hit[1]
                fh.seek(max(0, at - 64))                    # a marker cut in two by the last read
                for m in _TURN_RE.finditer(fh.read()):
                    last = m.group(1)
            else:
                last, end = None, st.st_size
                while end > 0 and last is None:
                    start = max(0, end - (4 << 20))
                    fh.seek(start)
                    for m in _TURN_RE.finditer(fh.read(end - start + 64)):
                        last = m.group(1)
                    end = start
    except OSError:
        return False
    if len(_TURN) > 500:
        _TURN.clear()
    _TURN[key] = (st.st_ino, st.st_size, last)
    return last == b"task_started"

CODEX_ASK_QUIET_S = 60
CODEX_WATCH_MS = 60000           # a call that says it will wait this long or more is a wait


def codex_watching(cmd):
    """True when the session is inside a turn but only looking in on
    something now and then: it started a job and is waiting on it.

    Two ways it shows. The last call in its thread is a poll -- write_stdin
    with nothing to write, or any call that announces a wait of a minute or
    more -- which is how codex watches a running command. Or the turn is
    open and nothing of codex's in the folder has been written for a while.
    Neither is finished, and neither wants anything: it is not idle (blue),
    and it is not what a person would call hard at work either."""
    want = _codex_cwd(cmd)
    if not want:
        return False
    mine, stirred = _codex_mine(want)
    rec = max(mine, key=lambda x: x.get("mt", 0), default=None)
    p = _codex_path(rec["file"]) if rec else None
    if p is None or not codex_turn_open(p):
        return False
    if time.time() - max(rec.get("mt", 0), stirred) > CODEX_QUIET_S:
        return True
    try:
        size = p.stat().st_size
        with open(p, "rb") as fh:
            fh.seek(max(0, size - (256 << 10)))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    for line in reversed(lines):
        o = _jobj(line)
        pl = (o or {}).get("payload") or {}
        if (o or {}).get("type") != "response_item":
            continue
        t = pl.get("type")
        if t in ("function_call", "custom_tool_call", "local_shell_call"):
            raw = pl.get("input") or pl.get("arguments") or ""
            raw = raw if isinstance(raw, str) else json.dumps(raw)
            if _re.search(r'write_stdin\(\s*\{[^}]*chars\s*:\s*""', raw):
                return True
            return any(int(n) >= CODEX_WATCH_MS for n in _re.findall(r'yield_time_ms"?\s*:\s*(\d{1,9})', raw))
        if t == "message":
            return False                  # it has said something since: thinking, not waiting
    return False


def codex_awaiting(cmd):
    return codex_pending(cmd) is not None


def _call_text(pl):
    """The command a codex call asks to run, readably: the cmd out of an
    exec_command script, the argv of a shell call, else the raw input."""
    raw = pl.get("input") or pl.get("arguments") or ""
    if not isinstance(raw, str):
        raw = json.dumps(raw)
    m = _re.search(r'cmd:\s*"((?:[^"\\]|\\.)*)"', raw)
    if m:
        try:
            return json.loads('"' + m.group(1) + '"')
        except ValueError:
            return m.group(1)
    o = _jobj(raw)
    if isinstance(o, dict):
        c = o.get("command") or o.get("cmd")
        if isinstance(c, list):
            return " ".join(str(x) for x in c)
        if isinstance(c, str):
            return c
    return raw


def codex_pending(cmd):
    """{"command": ...} when the codex session's last act was to ask to run
    a command and nothing has happened since, else None.

    An approval prompt leaves no trace in the transcript but this: the
    command call is the last thing written, with no output after it, and
    the file goes quiet. That is readable here with no terminal open, which
    nothing else about a codex prompt is. A session sat on one for hours reading
    idle -- and the Enter after a message sent from the web view answered
    it, "Yes, proceed", on the user's behalf.

    A command that simply runs for over a minute without output looks the
    same; holding a message back from it until it finishes is the safe side
    to be wrong on."""
    want = _codex_cwd(cmd)
    if not want:
        return None
    mine, stirred = _codex_mine(want)
    rec = max(mine, key=lambda x: x.get("mt", 0), default=None)
    # Quiet, counting codex's helpers: a call waiting on the reviewer's
    # verdict is the last thing in the session's own thread, with nothing
    # after it, for as long as the reviewer takes -- and is not a question
    # put to anyone.
    if not rec or time.time() - max(rec.get("mt", 0), stirred) < CODEX_ASK_QUIET_S:
        return None
    p = _codex_path(rec["file"])
    if p is None:
        return None
    try:
        size = p.stat().st_size
        with open(p, "rb") as fh:
            fh.seek(max(0, size - (256 << 10)))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        o = _jobj(line)
        if not isinstance(o, dict):
            continue
        pl = o.get("payload") or {}
        t = pl.get("type")
        if o.get("type") == "event_msg" and t in ("task_complete", "turn_aborted"):
            return None
        if o.get("type") != "response_item":
            continue
        if t in ("function_call", "custom_tool_call", "local_shell_call"):
            # A call that says how long it will wait is waiting, not asking,
            # until that long has passed: codex polls a running command with
            # "yield_time_ms": 120000 and writes nothing for those two
            # minutes. Taken for a question, the page offered "Yes, run it"
            # for a command already running -- a "y" typed into the session
            # -- and held back every message meanwhile.
            raw = pl.get("input") or pl.get("arguments") or ""
            raw = raw if isinstance(raw, str) else json.dumps(raw)
            waits = [int(n) for n in _re.findall(r'yield_time_ms"?\s*:\s*(\d{1,9})', raw)]
            if waits and time.time() - rec.get("mt", 0) < max(waits) / 1000.0 + CODEX_YIELD_GRACE_S:
                return None
            return {"command": _call_text(pl)[:2000]}
        return None
    return None


CODEX_YIELD_GRACE_S = 20         # past the wait a call announced, before it is taken for a question


CLAUDE_WATCHING = "shell"        # Claude Code's status for a turn ended with a job of its own still running


def session_ask(name):
    """What the web view shows above its message box: is the session
    working, idle, or waiting for the person -- and if codex is waiting to
    run a command, which one. A question the transcript does not record
    cannot be answered by someone who is never shown it."""
    card = name[:-len(SUFFIX)] if SUFFIX and name.endswith(SUFFIX) else name
    if card in FOLDERS:
        cc, _ = waiting_for(card, FOLDERS[card])
        state = {"waiting": "waiting", "idle": "idle"}.get(cc, "working" if cc else "idle")
        # Its turn is over and a job it started is still running: Claude
        # Code's record then says "shell" (seen on this very server's own
        # session, a test suite running behind it). Taken for work, the page
        # said "working" over a terminal that had stopped, for a quarter of
        # an hour at a time.
        return {"kind": "claude", "state": state, "watching": cc == CLAUDE_WATCHING, "command": None,
                "text": ("Claude Code is asking a question in the terminal"
                         if state == "waiting" else "")}
    try:
        cmd = (Path.home() / ".dtach" / (name + ".cmd")).read_text()
    except OSError:
        return {"kind": "", "state": "", "command": None, "text": ""}
    harness = ccmsg.harness_of_cmd(cmd) or "codex"
    if harness != "codex":
        # A harness whose state roost cannot read yet: a question seen on
        # its screen by an open terminal tab is all that is known. Nothing
        # is said of working or idle -- that would be a codex session's, in
        # the same folder, or a guess.
        said = screen_says(name)
        asking = bool(replay_asking(name) or (said and said.get("asking")))
        label = HARNESS_INFO.get(harness, {}).get("label", harness)
        # Grok says what it is doing in its own event log, Gemini through
        # its hooks (level 3).
        state, tool = harness_state(harness, name, cmd)
        if state == "waiting" and not asking:
            return {"kind": harness, "state": "waiting", "command": None,
                    "text": "%s is asking to use %s, in the terminal" % (label, tool or "a tool")}
        return {"kind": harness, "state": "waiting" if asking else state, "command": None,
                "text": "%s is asking a question in the terminal" % label if asking else ""}
    pend = codex_pending(cmd)
    said = screen_says(name)
    if pend or replay_asking(name) or (said and said.get("asking")):
        return {"kind": "codex", "state": "waiting",
                "command": pend["command"] if pend else None,
                "text": ("codex is asking to run a command" if pend
                         else "codex is asking a question in the terminal")}
    quiet = codex_quiet_for(cmd)
    return {"kind": "codex", "state": "idle" if quiet else "working",
            "command": None, "text": "",
            # In a turn, but only looking in on a job it started.
            "watching": (not quiet) and codex_watching(cmd),
            # Which panel of a split screen has the keyboard, when known:
            # each thread's page says so before a message is typed.
            "panel": codex_panel(name)}


# The keys codex's approval prompt takes. No Enter after any of them: the
# letter is the answer.
ANSWER_KEYS = {"yes": "y", "always": "p", "no": "\x1b"}


def _codex_cwd(cmd):
    """The folder a terminal definition runs in, for matching the sensor's
    lines to this card."""
    m = _re.search(r"cd\s+(\S+)", cmd or "")
    if not m:
        return ""
    try:
        return str(_xpath(m.group(1)).resolve())
    except (OSError, ValueError, RuntimeError):
        return ""


def _session_folders():
    """{session name: its folder}, read now rather than at start.

    The viewer's roots are built once, so a session added since is not among
    them, and they hold one name per folder where two sessions can share one.
    A note has to be able to go to either, so this keeps every name."""
    out = {}
    for card, d in FOLDERS.items():
        try:
            out[card + SUFFIX] = str(_xpath(d).resolve())
        except (OSError, ValueError, RuntimeError):
            pass
    try:
        for f in (Path.home() / ".dtach").glob("*.cmd"):
            d = _codex_cwd(_read_small(f))
            if d:
                out.setdefault(f.stem, d)
    except OSError:
        pass
    return out


def _inside(p, d):
    return bool(d) and (p == d or p.startswith(d.rstrip("/") + "/"))


def _last_writer(p, folders, span=9 << 20):       # the log's cap, and a bit
    """The session whose tool call last wrote file p, from roost's own event
    log, or "".

    roost-watch puts the paths a writing call names on its line. Only a call
    that finished counts -- a refused edit logs its start and nothing else --
    and only from the folder its session runs in: codex runs every session's
    hooks in one shared process carrying the first one's name, so a line's
    name is not to be believed on its own (see session_id_for). The log
    rotates, so this reaches back weeks, not for ever."""
    needle = json.dumps(p).encode()
    try:
        with EVENTS.open("rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - span))
            buf = fh.read()
    except OSError:
        return ""
    at = len(buf)
    for _ in range(200):                    # lines naming it, newest first
        at = buf.rfind(needle, 0, at)
        if at < 0:
            return ""
        start = buf.rfind(b"\n", 0, at) + 1
        end = buf.find(b"\n", at)
        try:
            ev = json.loads(buf[start: end if end >= 0 else len(buf)])
        except ValueError:
            ev = None
        at = start
        if not isinstance(ev, dict) or ev.get("event") != "PostToolUse":
            continue
        files, name = ev.get("files"), ev.get("name")
        if not isinstance(files, list) or p not in files or not isinstance(name, str):
            continue
        if _inside(str(ev.get("cwd") or ""), folders.get(name, "")):
            return name
    return ""


def doc_sessions(path):
    """Where a note on a file can go: {"default", "why", "here"}.

    The default is the session that last wrote the file; failing that, one
    whose folder holds it, the innermost such folder. "here" is every session
    in that folder -- two can share one, and nothing but the log says which
    of them wrote what. Only sessions with an agent in front are named: a
    note typed into a plain shell would be run as a command. No conversation
    is read for this."""
    try:
        p = str(_xpath(path).resolve())
    except (OSError, ValueError, RuntimeError):
        return {"default": "", "why": "", "here": []}
    try:
        live = {t[1] for t in ccmsg.targets()}
    except Exception:
        live = set()
    folders = {n: d for n, d in _session_folders().items() if n in live}
    depth = max([len(d) for d in folders.values() if _inside(p, d)] or [0])
    here = sorted((n for n, d in folders.items() if depth and len(d) == depth
                   and _inside(p, d)), key=str.lower)
    wrote = _last_writer(p, folders)
    if wrote:
        return {"default": wrote, "why": "wrote this file", "here": here}
    return {"default": here[0] if here else "",
            "why": "its folder" if here else "", "here": here}


def term_entries():
    """Codex terminals as list entries, alongside the Claude sessions.

    They are a different kind of thing — a dtach session behind ttyd, with no
    /rc bridge — so they carry kind="codex" and are identified as "term:<name>"
    to avoid colliding with a folder button of the same name (there is both a
    Claude session and a codex terminal called fw)."""
    d = Path.home() / ".dtach"
    out = []
    for f in sorted(d.glob("*.cmd")):
        n = f.stem
        try:
            cmd = f.read_text().strip()
        except OSError:
            cmd = ""
        # A migrated Claude session has a .cmd here too, and it already has a
        # card of its own -- without this every one of them was listed twice,
        # the second time as a codex terminal.
        if _re.search(r"(^|&&|;)\s*claude\b", cmd) or "tmux new-session" in cmd:
            continue        # a Claude session, migrated or still under tmux
        # Codex keeps no status record the way Claude Code does, so "is it
        # working or waiting for me" comes from its rollout: a session that
        # is thinking appends to that file constantly, and one waiting at its
        # prompt has not touched it for a while.
        # Which harness it starts. What follows reads codex's rollouts, by
        # folder: asked of another harness's card it would be told about a
        # codex session that happens to share the folder. For those, what
        # the session is doing is not known yet (docs/harnesses.md, level
        # 3), and the card says running and no more.
        harness = ccmsg.harness_of_cmd(cmd) or "codex"
        is_codex = harness == "codex"
        quiet = codex_quiet_for(cmd) if is_codex else False
        # An open tab may have seen the screen stop on a question. That beats
        # the transcript's silence, which cannot tell "finished" from "asked".
        said = screen_says(n) or {}
        pend = codex_pending(cmd) if is_codex else None
        gstate, gtool = harness_state(harness, n, cmd)
        asking = bool(said.get("asking")) or replay_asking(n) or bool(pend) or gstate == "waiting"
        # What the card says it is asking: the page's own words for it when a
        # tab saw the screen, else the command the transcript says is waiting.
        # Without a page there is no `said` -- reading it as one took the
        # whole dashboard down the first time a codex waited unwatched.
        question = said.get("text") or (("run: " + pend["command"]) if pend else "") \
            or (("asking to use " + (gtool or "a tool")) if gstate == "waiting" else "")
        out.append({
            # kind stays "codex" for every terminal card: it is what the
            # page asks to know how the card is started and stopped. Which
            # agent it is, is `harness`.
            "name": "term:" + n, "label": n, "kind": "codex",
            "harness": harness, "hlabel": harness_label(cmd),
            "state": "running" if (d / n).is_socket() else "stopped",
            "cc": "waiting" if asking else {"idle": "idle", "working": "busy"}.get(gstate, "unknown") if not is_codex
                  else "idle" if quiet else "watching" if codex_watching(cmd) else "busy",
            "rc": False, "count": 0, "model": "", "link": "",
            "note": "",
            "ask": ask_for(n, _codex_cwd(cmd), "waiting" if asking else ""),
            "snip": (question or cmd)[:160] if asking else cmd[:160],
            "href": "t?name=" + n,
            "fw": len(slots_for(n)), "owes": reply_target(n),
            "dir": _codex_cwd(cmd) or "",
        })
    return out


def saved_order():
    """The card order the last drag saved, or [] if nobody has dragged yet."""
    try:
        return list(json.loads(
            CONFIG.read_text()).get("card_order") or [])
    except (OSError, ValueError):
        return []

def favorites():
    try:
        return list(json.loads(CONFIG.read_text()).get("favorites", []))
    except (OSError, ValueError, AttributeError, TypeError):
        return []                      # a config being rewritten under us


@_locked(_CFG_LOCK)
def set_favorite(name, on):
    """Pin or unpin, persisted in config.json so it follows you between
    devices rather than living in one browser.

    Pinning moves the card to the front of the saved order as well. The two
    have to agree: the pinned cards are drawn first, and within that group
    the drag order still decides -- so a star that only set a flag left the
    card exactly where it was, which is not what a star means. Unpinning
    leaves the position alone; the card simply rejoins the others where it
    now sits, rather than springing back somewhere you have to go and find.
    """
    cfg = json.loads(CONFIG.read_text())
    favs = [f for f in cfg.get("favorites", []) if f != name]
    if on:
        favs.insert(0, name)
        order = [n for n in (cfg.get("card_order") or []) if n != name]
        if cfg.get("card_order"):
            cfg["card_order"] = [name] + order
    cfg["favorites"] = favs
    write_private(CONFIG, json.dumps(cfg, indent=2) + "\n")
    return favs


# Answering a question nobody should have to answer.
#
# Only ever "no". roost will decline a command its policy denies, and will
# never approve anything: the worst a mistake here can do is refuse work that
# would have been allowed, which costs a retry and is visible on the card.
# Everything else is left alone -- a destructive command, an unknown one, a
# question that is not about a command at all.
#
# It is verified rather than assumed. Escape is the decline; if the session
# has not left "waiting" a few seconds later, the keystroke did not mean what
# we thought, and roost stops touching that session and says so.
_ANSWERED = set()                 # (folder, command) roost has refused
AUTO_DECLINE = bool(CFG.get("auto_decline"))
DECLINE_MAX_PER_HOUR = int(CFG.get("auto_decline_per_hour", 6))
_DECLINED = {}                    # call id -> when roost answered it
_DECLINE_FAILED = {}              # session name -> why roost stopped trying
_DECLINE_LOG = Path.home() / ".roost" / "guard.jsonl"


def _decline_note(name):
    return _DECLINE_FAILED.get(name, "")


def _recent_declines(name):
    now = time.time()
    return sum(1 for (n, _), at in _DECLINED.items()
               if n == name and now - at < 3600)


def _log_decline(rec):
    try:
        _DECLINE_LOG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if _DECLINE_LOG.exists() and _DECLINE_LOG.stat().st_size > (4 << 20):
            _DECLINE_LOG.replace(_DECLINE_LOG.with_suffix(".jsonl.old"))
        with _DECLINE_LOG.open("a") as fh:
            fh.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def send_escape(name):
    """The key that means "no" at a permission prompt, in both agents."""
    if is_dtach(name):
        _dtach_push_path(dtach_sock(name), "\x1b", newline=False)
        return
    tmux("send-keys", "-t", f"{name}:", "Escape")


def waiting_for(name, path):
    """(status, pending call) for a session, from its own record and the
    sensor's line -- the two things roost can read without a screen."""
    infos = claude_infos(name, path)
    cc = infos[0].get("status", "") if infos else ""
    return cc, pending_ask(str(path), waiting_since(infos))


def _tell(name, path, reason):
    """Say why, and confirm it was said.

    A submitted line makes the session busy; text left in the composer does
    not, which is the only readable difference between the two. Checking the
    status before typing is not enough: a denied call hands control straight
    back to the model, which can be working again before the keystrokes
    land. The check therefore happens after, and a sentence that cannot be
    confirmed is withdrawn rather than reported as delivered -- a log that
    claims a delivery it did not make is worse than one that admits the
    miss."""
    type_into(name, "roost declined that automatically. " + reason)
    for _ in range(8):                             # up to ~4 seconds
        time.sleep(0.5)
        infos = claude_infos(name, path)
        cc = infos[0].get("status", "") if infos else ""
        if cc and cc != "idle":
            return "at its prompt"
    clear_composer(name)
    return "not told: it went back to work before the text landed"


def try_decline(name, path):
    """Answer one question, or explain why roost will not.

    Returns a note for the card, or "" when there is nothing to say."""
    if not AUTO_DECLINE:
        return ""
    cc, hit = waiting_for(name, path)
    if name in _DECLINE_FAILED:
        if cc != "waiting":
            _DECLINE_FAILED.pop(name, None)        # it moved; try again later
        return _decline_note(name)
    if cc != "waiting" or not hit:
        return ""
    cmd, at, _ = hit
    key = (name, cmd)
    if key in _DECLINED:
        return ""                                  # asked and answered
    decision, rule, reason = guard.judge(guard.unwrap(cmd), guard.load_policy())
    if decision != guard.DENY:
        return ""                                  # not roost's to answer
    if _recent_declines(name) >= DECLINE_MAX_PER_HOUR:
        _DECLINE_FAILED[name] = "declined too often this hour — left for you"
        return _DECLINE_FAILED[name]

    was = waiting_since(claude_infos(name, path))
    _DECLINED[key] = time.time()
    _ANSWERED.add((str(_xpath(path).resolve()), cmd))
    send_escape(name)
    moved = ""
    moved_to = ""
    for _ in range(16):                            # up to ~8 seconds
        time.sleep(0.5)
        infos = claude_infos(name, path)
        cc2 = infos[0].get("status", "") if infos else ""
        if cc2 != "waiting":
            moved, moved_to = "left waiting (%s)" % (cc2 or "gone"), cc2
            break
        if waiting_since(infos) > was + 0.5:
            moved = "stopped on the next question"
            break
    if not moved:
        # The keystroke did not do what we believed. Stop, and say so: a
        # second guess at a prompt we cannot read is how a session gets
        # answered wrongly.
        _DECLINE_FAILED[name] = "tried to decline and the session did not move"
        _log_decline({"at": time.time(), "session": name, "rule": rule,
                      "decision": "decline-failed", "cmd": cmd[:400]})
        return _DECLINE_FAILED[name]

    # It moved. Say why, so the next attempt is a better one rather than the
    # same one -- but only to a session that is at its prompt. Text typed at
    # a busy session lands in the composer and is read whenever the turn
    # ends, which is not the same as being told, and text typed at a session
    # sitting on another question answers that question instead.
    said = ""
    if moved_to == "idle":
        said = _tell(name, path, reason)
    else:
        said = "not told: it was %s" % (moved_to or "on another question")
    _log_decline({"at": time.time(), "session": name, "rule": rule,
                  "decision": "declined", "moved": moved, "told": said,
                  "cmd": cmd[:400]})
    return "declined: %s" % rule


WAITS = Path.home() / ".roost" / "waits.jsonl"
_FOLDED = {"seen": set(), "at": 0.0}


def fold_waits():
    """One line per finished tool call, kept small enough to keep for good.

    The raw event log rotates; this does not need to. A line is about 150
    bytes, a busy day is a few hundred lines, and the file is capped anyway
    -- a year of it is a few megabytes."""
    rows = agent_events()
    if not rows:
        return
    open_by = {}
    out = []
    for e in rows:
        key = (e.get("session"), e.get("cwd"),
               e.get("id") or ("%s\x00%s" % (e.get("tool"), e.get("cmd"))))
        ev = e.get("event")
        if ev == "PreToolUse":
            open_by[key] = e
        elif ev == "PostToolUse":
            start = open_by.pop(key, None)
            if not start:
                continue
            mark = "%s/%s" % (start.get("session"), start.get("at"))
            if mark in _FOLDED["seen"]:
                continue
            _FOLDED["seen"].add(mark)
            out.append({"cwd": start.get("cwd", ""), "tool": start.get("tool", ""),
                        "cmd": (start.get("cmd") or "")[:200],
                        "at": start.get("at", 0),
                        "secs": round(max(0.0, e.get("at", 0) - start.get("at", 0)), 1),
                        "ended": ev})
    if len(_FOLDED["seen"]) > 5000:
        _FOLDED["seen"] = set(list(_FOLDED["seen"])[-2000:])
    if not out:
        return
    try:
        WAITS.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if WAITS.exists() and WAITS.stat().st_size > (4 << 20):
            WAITS.replace(WAITS.with_suffix(".jsonl.old"))
        with WAITS.open("a") as fh:
            for r in out:
                fh.write(json.dumps(r) + "\n")
    except OSError:
        pass


# Time a session spent waiting on a person -- a permission, a trust prompt,
# codex's approval question -- measured, not the tool calls' durations above,
# which count the running too. Sampled every WAIT_TICK seconds from the same
# answer the web view's status line shows (session_ask); a wait that ends is
# one line in WAITED: who, from, to, how long, on what.
WAITED = Path.home() / ".roost" / "waited.jsonl"
WAIT_TICK = float(CFG.get("wait_tick") or 15)    # seconds; a test sets it short
_WAITING = {}                     # page name -> {"start", "what", "kind"}


def _waited_write(rows):
    if not rows:
        return
    try:
        WAITED.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(WAITED, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")
    except OSError:
        pass


def wait_tick(now, waiting):
    """Fold one sample into the open waits. waiting: {page: (kind, what,
    concrete)} for the sessions waiting right now -- concrete when what is the
    command rather than a description of the screen. Returns the waits that just ended, which
    are also written to WAITED."""
    ended = []
    for page, v in waiting.items():
        kind, what = v[0], v[1]
        concrete = v[2] if len(v) > 2 else bool(what)
        w = _WAITING.get(page)
        if w is None:
            _WAITING[page] = {"start": now, "what": what or "", "kind": kind, "concrete": concrete}
        elif what and (not w["what"] or (concrete and not w.get("concrete"))):
            # The command, once known, over a description of the screen.
            w["what"], w["concrete"] = what, concrete
    for page in [p for p in _WAITING if p not in waiting]:
        w = _WAITING.pop(page)
        ended.append({"name": page, "kind": w["kind"], "start": round(w["start"], 1),
                      "end": round(now, 1), "secs": round(now - w["start"], 1),
                      "what": (w["what"] or "")[:200]})
    _waited_write(ended)
    return ended


def waiting_now():
    """{page: (kind, what)} for every running session waiting on a person."""
    pages = [n + SUFFIX for n in FOLDERS] + [e["name"][len("term:"):] for e in term_entries()
                                            if e.get("state") == "running"]
    out = {}
    for page in pages:
        try:
            a = session_ask(page)
            # Only where an agent is in front: a codex question is found by
            # folder, and a plain shell in the same folder was counted as
            # waiting on the agent's question beside it.
            if a.get("state") != "waiting" or say_target(page)[3]:
                continue
        except Exception:
            continue
        what = a.get("command") or ""
        card = page[:-len(SUFFIX)] if SUFFIX and page.endswith(SUFFIX) else page
        if not what and card in FOLDERS:
            infos = claude_infos(card, FOLDERS[card])
            sid = infos[0].get("sessionId", "") if infos else ""
            hit = pending_ask(str(FOLDERS[card]), session=sid) if sid else None
            what = hit[0] if hit else ""               # the command, from its own hooks
        out[page] = (a.get("kind") or "", what or a.get("text") or "", bool(what))
    return out


def _wait_watch():
    while True:
        time.sleep(WAIT_TICK)
        try:
            with _Bg("wait_watch"):
                wait_tick(time.time(), waiting_now())
        except Exception:
            pass                      # a measurement; never a reason to fail


def waited_totals(since):
    """{"total": secs, "by": {page: secs}, "count": n} for waits that ended
    after `since`, plus the ones still open."""
    by, n = {}, 0
    try:
        lines = WAITED.read_text().splitlines()[-20000:]
    except OSError:
        lines = []
    for line in lines:
        r = _jobj(line)
        if not isinstance(r, dict) or not isinstance(r.get("end"), (int, float)):
            continue
        if r["end"] < since:
            continue
        secs = r.get("secs", 0) if r.get("start", 0) >= since else r["end"] - since
        by[r.get("name", "?")] = by.get(r.get("name", "?"), 0) + max(0, secs)
        n += 1
    now = time.time()
    for page, w in list(_WAITING.items()):
        by[page] = by.get(page, 0) + now - max(w["start"], since)
        n += 1
    return {"total": round(sum(by.values())), "count": n,
            "by": {k: round(v) for k, v in sorted(by.items(), key=lambda kv: -kv[1])}}


def waiting_since(infos):
    """When this session started waiting, in seconds, or 0."""
    at = (infos[0].get("statusUpdatedAt") if infos else 0) or 0
    try:
        at = float(at)
    except (TypeError, ValueError):
        return 0
    return at / 1000 if at > 1e11 else at          # some records are in ms


def ask_for(name, path, cc, infos=()):
    """The command a waiting session is waiting on, with how long it has
    been waiting, or "" when nothing can be read."""
    if cc != "waiting":
        return ""
    hit = pending_ask(str(path), waiting_since(infos))
    if not hit:
        return ""
    cmd, at, more = hit
    mins = max(0, int((time.time() - at) / 60))
    return (cmd + (" · %dm" % mins if mins else "")
            + (" · and %d more" % more if more else ""))


# One status build at a time, shared by whoever asks within a few seconds.
# Every open dashboard refreshes itself now, and after a restart they all
# asked at once: each request built every card's status cold -- 8 seconds
# alone -- and side by side they starved everything else. The first answer
# after a deploy took 35 seconds and the deploy was reported failed. Callers
# that arrive while a build is under way wait for it and share it. Anything
# that changes a session (every POST) drops the shared copy, so the refresh
# after an action shows the action.
_STATUS_LOCK = _thr.Lock()
_STATUS_SHARED = [0.0, None]
STATUS_SHARE_S = 4


def status_shared():
    with _STATUS_LOCK:
        t, v = _STATUS_SHARED
        if v is not None and time.time() - t < STATUS_SHARE_S:
            return v
        v = status_all()
        _STATUS_SHARED[:] = [time.time(), v]
        return v


def status_stale():
    _STATUS_SHARED[:] = [0.0, None]


def status_all():
    fold_waits()
    out = []
    for n, path in FOLDERS.items():
        st = state_of(n)
        cc, rc, count, model, link, href = "", False, 0, "", "", ""
        infos = []
        if st == "claude":
            infos = claude_infos(n, path)
            count = len(infos)
            if infos:
                cc = infos[0].get("status", "")
                # Waiting on a job it started: the colour between working
                # and idle, as a codex card has (session_ask).
                if cc == CLAUDE_WATCHING:
                    cc = "watching"
                bridge = infos[0].get("bridgeSessionId") or ""
                rc = bool(bridge)
                # Built from the session record rather than scraped out of the
                # pane, so it survives the transcript scrolling past the /rc reply.
                link = f"https://claude.ai/code/{bridge}" if bridge else ""
                model = model_of(infos[0])
        # The terminal link belongs to the session, not to its state. It used
        # to be built only for a session already reporting "claude", so a
        # session sitting on its very first prompt -- the trust question a new
        # folder asks -- reads as "shell", offers no link, and the card does
        # nothing when tapped. The one thing that would let you answer the
        # prompt was the one thing withheld until the prompt was answered.
        # Anything alive has something to attach to; only "dead" has not.
        if st != "dead":
            tn = ensure_claude_term(n)
            if tn:
                href = "t?name=" + tn
        out.append({"name": n, "label": n + SUFFIX, "state": st, "cc": cc, "rc": rc,
                    "count": count, "model": model, "link": link,
                    "kind": "claude", "href": href,
                    # The folder it works in: cards in one folder share a row.
                    "dir": os.path.realpath(str(path)),
                    "note": note_for(n, st) or _decline_note(n),
                    "ask": ask_for(n, path, cc, infos if st == "claude" else ()),
                    "snip": "" if st == "dead" else snippet(n)})
    for e in out:                      # what mail this session is holding
        e["fw"] = len(slots_for(e["label"]))
        e["owes"] = reply_target(e["label"])
    out.extend(term_entries())
    favs = favorites()
    for e in out:
        e["fav"] = e["name"] in favs
    # Dragging decides the order once it has been used: card_order lists every
    # card, of either kind, and anything new sorts to the end keeping the
    # order it arrived in. Until then, pinned first in the order they were
    # pinned -- and because the first drag saves exactly what is on screen,
    # the changeover moves nothing.
    # Pinned first, and inside each group the order dragging saved. A star
    # that did not move the card was the complaint: card_order alone decided
    # everything once anyone had dragged, so pinning set a flag and changed
    # nothing you could see.
    order = {n: i for i, n in enumerate(saved_order())}
    if order:
        out.sort(key=lambda e: (0 if e["fav"] else 1,
                                order.get(e["name"], len(order))))
    else:
        rank = {n: i for i, n in enumerate(favs)}
        out.sort(key=lambda e: (0, rank[e["name"]]) if e["name"] in rank else (1, 0))
    return out


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<link rel="icon" href="icon.png?s=64" type="image/png">
<link rel="apple-touch-icon" href="icon.png?s=180">
<link rel="manifest" href="manifest.webmanifest">
<meta name="theme-color" content="#0e0e11">
<title>roost</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; padding: 1rem; background: #111214; color: #e8e8ea;
         font: 17px/1.4 system-ui, sans-serif; }
  h1 { font-size: 1.1rem; font-weight: 600; color: #9a9aa0; margin: .2rem 0 1rem;
       display: flex; align-items: center; gap: .55rem; }
  /* Both controls are the same size and the same colour as the words around
     them: a tap target on a phone, not a decoration. */
  #hdr #home, #hdr #files {
    display: inline-flex; align-items: center; gap: .4rem;
    background: none; border: 0; padding: .3rem .4rem; margin: 0;
    color: inherit; font: inherit; border-radius: 8px; cursor: pointer;
    text-decoration: none; -webkit-tap-highlight-color: transparent; }
  #hdr #files { margin-left: auto; color: #7aa7ff; }
  #hdr #home:hover, #hdr #files:hover { background: rgba(255,255,255,.07); }
  #hdr #home:active, #hdr #files:active { background: rgba(255,255,255,.12); }
  #hdr #home svg, #hdr #files svg { display: block; }
  #hdr .hint { font-weight: 400; color: #6f6f76; }
  .waited { font-size: .68rem; font-weight: 600; color: #c9a7f0; white-space: nowrap;
            border: 1px solid #4a3a66; border-radius: 999px; padding: .05rem .45rem; }
  #hdr #new { color: #7aa7ff; margin-left: auto; }
  /* Which build this is, small, before the buttons: it takes their place
     at the right, and they follow it. */
  #hdr #build { margin-left: auto; font-size: .72rem; font-weight: 400; color: #6f6f76;
                font-variant-numeric: tabular-nums; white-space: nowrap; text-decoration: none; }
  #hdr a#build:hover { color: #9aa0aa; text-decoration: underline; }
  #hdr #build + #new { margin-left: .1rem; }
  #hdr #cog { background: none; border: 0; padding: .3rem .4rem; margin: 0; color: #7aa7ff;
              border-radius: 8px; cursor: pointer; -webkit-tap-highlight-color: transparent; }
  #hdr #cog svg { display: block; }
  #hdr #cog:hover, #hdr #cog.on { background: rgba(255,255,255,.07); }
  #manage { border: 1px solid #2c2c33; border-radius: 12px; background: #17181c;
            padding: .7rem .8rem; margin: -.4rem 0 1rem; font-size: .9rem; }
  #manage h2 { font-size: .95rem; font-weight: 600; margin: 0 0 .2rem; color: #e8e8ea; }
  #manage .ag + .ag { margin-top: .8rem; padding-top: .7rem; border-top: 1px solid #2c2c33; }
  #manage .ver { color: #9a9aa0; }
  #manage .ver b { color: #e8e8ea; font-weight: 600; }
  #manage .names { color: #9a9aa0; font-size: .8rem; overflow-wrap: anywhere; margin: .15rem 0; }
  #manage .btns { display: flex; flex-wrap: wrap; gap: .4rem; margin-top: .4rem; }
  #manage .hstate.amber, #manage .rows .h-amber span { color: #e0a84a; }
  #manage .hstate.red, #manage .rows .h-red span { color: #e0705c; font-weight: 600; }
  #manage .hstate.ok { color: #8fd18a; }
  #cog.warn { box-shadow: 0 0 0 2px #e0a84a inset; }
  #cog.bad { box-shadow: 0 0 0 2px #e0705c inset; }
  #manage label.opt { display: flex; align-items: center; gap: .5rem; color: #e8e8ea; padding: .25rem 0; }
  #manage label.opt .beta { font-size: .7rem; letter-spacing: .04em; text-transform: uppercase; color: #e0b458;
                            border: 1px solid #7a6330; border-radius: 999px; padding: 0 .4rem; flex: none; }
  #manage label.opt input { width: 1.15rem; height: 1.15rem; flex: none; accent-color: var(--c-accent, #6aa9ff); }
  #manage button { font: inherit; font-size: .82rem; font-weight: 600; color: #fff;
                   background: #26262c; border: 1px solid #44444e; border-radius: 999px;
                   padding: .35rem .8rem; cursor: pointer; }
  #manage button.arm { background: #8a2f22; border-color: #c05a45; }
  #manage button:disabled { opacity: .4; cursor: default; }
  #manage .rows { margin-top: .5rem; font-size: .8rem; }
  #manage .rows div { display: flex; gap: .5rem; padding: .1rem 0; }
  #manage .rows i { flex: 0 0 9.5rem; font-style: normal; color: #e8e8ea; overflow-wrap: anywhere; }
  #manage .rows span { color: #9a9aa0; }
  #manage .rows .did span { color: #8fd18a; }
  #manage .foot { margin-top: .7rem; display: flex; gap: .6rem; align-items: center; color: #9a9aa0; font-size: .8rem; }
  /* The files link used to be the one thing pushed to the end; now the two
     controls travel together. */
  #hdr #files { margin-left: 0; }

  /* The picker sits over the list rather than replacing it: it is a choice
     about the list, and closing it should leave everything as it was. */
  #picker { position: fixed; inset: 0; background: rgba(0,0,0,.55);
            display: flex; align-items: flex-end; justify-content: center;
            z-index: 20; }
  #picker[hidden] { display: none; }
  #picker .box { background: #16161a; border: 1px solid #2a2a31;
                 border-radius: 14px 14px 0 0; width: min(46rem, 100%);
                 max-height: 86vh; display: flex; flex-direction: column;
                 padding: .8rem .9rem 1rem; gap: .55rem; }
  @media (min-width: 700px) {
    #picker { align-items: center; }
    #picker .box { border-radius: 14px; }
  }
  #picker .ptop { display: flex; align-items: center; justify-content: space-between;
                  color: #d8d8de; font-size: 1.05rem; }
  #picker .ptop button { background: none; border: 0; color: #9a9aa0;
                         font-size: 1.5rem; line-height: 1; cursor: pointer;
                         padding: 0 .3rem; }
  #picker input { background: #0e0e11; border: 1px solid #2a2a31; color: #f0efec;
                  border-radius: 9px; padding: .55rem .6rem; font: inherit; }
  #picker input:focus { outline: none; border-color: #3a5a9a; }
  #pwhere { color: #8a8a93; font-size: .85rem; overflow-wrap: anywhere; }
  #plist { overflow-y: auto; -webkit-overflow-scrolling: touch;
           border: 1px solid #23232a; border-radius: 10px; min-height: 6rem; }
  #plist .prow { display: flex; align-items: center; gap: .45rem; width: 100%;
                 color: #f0efec; font: inherit; text-align: left;
                 padding: .42rem .6rem; cursor: pointer; }
  #plist .prow:hover { background: rgba(255,255,255,.05); }
  #plist .prow.sel { background: rgba(122,167,255,.14); }
  /* The twisty is its own tap target: opening a folder and choosing one are
     different intentions, exactly as in the file view's tree. */
  #plist .tw { color: #6f6f76; width: 1rem; flex: none; text-align: center; }
  #plist .prow .nm { overflow-wrap: anywhere; }
  #plist .prow .tag { font-size: .72rem; border-radius: 6px; padding: .05rem .35rem;
                      border: 1px solid #2f4d2f; color: #8fc98f; }
  #plist .prow .tag.on { border-color: #4a4a55; color: #8a8a93; }
  /* Public is the one worth seeing before you work in it: what goes into a
     public repository is out in the world. Private is the usual case and
     carries no mark. */
  #plist .prow .tag.pub { border-color: #8a6a1f; color: #e0b54a; }
  #plist .prow .tag.arch { border-color: #4a4a55; color: #6f6f76; }
  #ptabs { display: flex; border-bottom: 1px solid #2a2a31; }
  #ptabs[hidden] { display: none; }
  #ptabs button { flex: 1 1 0; background: none; border: 0; color: #8a8a93;
                  font: inherit; padding: .55rem .4rem; cursor: pointer;
                  border-bottom: 2px solid transparent; margin-bottom: -1px; }
  #ptabs button.on { color: #cfe0ff; border-bottom-color: #7aa7ff; }
  #plist .prow .desc { color: #6f6f76; font-size: .8rem; overflow: hidden;
                       white-space: nowrap; text-overflow: ellipsis; min-width: 0;
                       flex: 1 1 0; }
  #plist .empty { color: #6f6f76; padding: .7rem; }
  .pfoot { display: flex; gap: .5rem; flex-wrap: wrap; }
  /* Which agent, as two words you can hit rather than a dropdown: there are
     two, and the one in force should be readable without opening anything. */
  #pagent { display: inline-flex; flex: none; border: 1px solid #2a2a31;
            border-radius: 9px; overflow: hidden; }
  #pagent button { background: none; border: 0; color: #8a8a93; font: inherit;
                   padding: .55rem .7rem; cursor: pointer; }
  #pagent button.on { background: #23304a; color: #cfe0ff; }
  .pfoot #pname { flex: 1 1 auto; min-width: 0; }
  .pnewrow { display: flex; flex-wrap: wrap; gap: .4rem .8rem; align-items: center;
             padding: .45rem 0 0; font-size: .85rem; }
  .pnewrow[hidden] { display: none; }
  #pnew { background: none; border: 1px solid #3a5a9a; color: #cfe0ff;
          border-radius: 6px; padding: .3rem .6rem; font: inherit; }
  #pnew.on { background: #23304a; }
  .pfoot button { background: #23304a; border: 1px solid #3a5a9a; color: #cfe0ff;
                  border-radius: 9px; padding: .55rem .8rem; font: inherit;
                  cursor: pointer; }
  .pfoot button[disabled] { opacity: .5; cursor: default; }
  #pmsg { margin: 0; color: #c9a227; min-height: 1.2rem; font-size: .9rem; }
  /* On a phone the hint is the first thing worth losing: the two icons and
     the name have to stay reachable with a thumb. */
  @media (max-width: 460px) { #hdr .hint { display: none; } }
  /* A div, not a <button>: the card holds a link and a copy control, and
     nesting interactive elements inside a button is invalid and stops the
     link from being tappable. role/tabindex keep the keyboard behaviour. */
  /* Card and copy sit side by side; the row owns the vertical rhythm so the
     two stay exactly the same height (align-items: stretch). */
  /* Deliberately not the card's colour: copy is a different action from
     "press this session", so it must not read as part of the same surface. */
  /* One card per row, full width. The controls used to be full-height columns
     beside it, which on a phone left ~100px for the card and wrapped every
     label to one word per line. They are now a compact action bar inside it. */
  /* Card, restart, copy always in one row, buttons on the right. They shrink
     on narrow screens rather than wrapping underneath: at 390px that leaves
     ~212px for the card, against ~100px for the original fixed widths which
     wrapped every label to one word per line. */
  .row { display: flex; flex-wrap: nowrap; align-items: stretch;
         gap: .45rem; margin: .55rem 0; }
  .sess { display: block; flex: 1 1 auto; min-width: 0;
          padding: .75rem .85rem; border: 0;
         border-radius: 14px; font: inherit; color: #fff; text-align: left;
         cursor: pointer; -webkit-tap-highlight-color: transparent; }
  /* Status colours. These were lost when the card layout was rewritten: the
     classes were still being applied in render(), but their definitions had
     gone with the old CSS block, so every card came out unstyled. */
  .gray   { background: #4a4a50; }
  .yellow { background: #b8860b; }
  .green  { background: #2e7d32; }
  /* In a turn, looking in on a job now and then: darker, towards the blue. */
  .pine   { background: #1d5a4a; }
  /* Running, state not known (a harness roost cannot read it of yet). */
  .slate  { background: #3a4654; }
  /* Waiting for you, rather than working. */
  .blue   { background: #1f4e79; }
  /* Stopped on a question and going nowhere until it is answered. */
  .purple { background: #5b3a8e; }
  .orange { background: #cc5a1e; }
  .top { display: flex; align-items: center; gap: .5rem; }
  /* Star sits at the right end of the card's title line. */
  .star { margin-left: auto; flex: none; font-size: 1.15rem; line-height: 1;
          color: rgba(255,255,255,.35); cursor: pointer; user-select: none;
          padding: 0 .1rem; -webkit-tap-highlight-color: transparent; }
  .star.on { color: #ffd257; }
  /* Codex terminals: same list, visibly not a Claude session. */
  .codex { background: #1e2a3a; border: 1px solid #35506e; }

  .codex.stopped { background: #191c22; border-color: #2c313b; }
  .kind { font-size: .68rem; letter-spacing: .02em;
          color: rgba(255,255,255,.6); border: 1px solid rgba(255,255,255,.22);
          border-radius: 999px; padding: .08rem .45rem; flex: none;
          white-space: nowrap; }
  .grip { flex: none; width: 1.5rem; text-align: center; cursor: grab;
         color: rgba(255,255,255,.45); font-size: 1rem; line-height: 1;
         user-select: none; touch-action: none; }
  .grip:active { cursor: grabbing; }
  /* A finger needs something to aim at. The column widens where there is no
     mouse; a press held anywhere on the card picks it up as well. */
  @media (pointer: coarse) {
    .grip { width: 2.6rem; font-size: 1.35rem; }
  }
  /* Lifted while it is in the air, and no transition on the card itself:
     it should sit under the pointer exactly, not chase it. */
  .row.dragging .sess { box-shadow: 0 .5rem 1.4rem #000a;
                        outline: 1px solid rgba(255,255,255,.18); }
  .name { font-size: 1.15rem; font-weight: 650; }
  .sess small { display: block; font-size: .8rem; font-weight: 400;
         opacity: .9; margin-top: .2rem; }
  .sess small.snip { font-style: italic; opacity: .6; font-size: .72rem;
         margin-top: .3rem; overflow: hidden; display: -webkit-box;
         -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
  .row.dragging { opacity: .85; }
  .row.dragging .sess { outline: 2px dashed rgba(255,255,255,.5); outline-offset: -3px; }
  /* Pills, not slabs: readable but clearly secondary to the card itself. */
  /* Siblings of the card again, so they sit beside it and match its height. */
  .row > button { flex: 0 0 auto; font: inherit; font-size: .78rem;
         font-weight: 700; padding: 0 1.1rem; border-radius: 14px;
         cursor: pointer; -webkit-tap-highlight-color: transparent; }
  /* The other sessions of a row, beside the one shown: where Start and Stop
     used to sit, and shaped like them, in their own state's colour. */
  .row > .peer { color: #fff; border: 1px solid rgba(255,255,255,.22); opacity: .82;
                 max-width: 8rem; overflow: hidden; text-overflow: ellipsis;
                 white-space: nowrap; font-size: .74rem; padding: 0 .7rem; }
  .row > .peer:hover { opacity: 1; }
  /* Sideways is the pill's own gesture; up and down still scroll the page. */
  .row > .peer { touch-action: pan-y; }
  .row > .hdrag { opacity: 1; position: relative; z-index: 5; cursor: grabbing;
                  box-shadow: 0 .4rem 1.2rem #000a; outline: 2px dashed rgba(255,255,255,.5); }
  /* Flipped to: slides in from the side it came from. */
  .sess.in-l { animation: in-l .18s ease-out; }
  .sess.in-r { animation: in-r .18s ease-out; }
  @keyframes in-l { from { transform: translateX(-24px); opacity: .4; } }
  @keyframes in-r { from { transform: translateX(24px); opacity: .4; } }
  /* What a tap on a card offers, on top of it. */
  .acts { display: flex; flex-wrap: wrap; align-items: center; gap: .35rem;
          margin: -.1rem 0 .55rem; }
  /* With a mouse and the width for it, at the right of the card's first
     line and over it, not a row of their own above it: a click made the
     card a line taller and moved every card below, and the next click
     landed on a different one. On a phone there is not the width, and the
     row stays. */
  @media (min-width: 700px) and (pointer: fine) {
    .sess { position: relative; }
    .sess > .acts { position: absolute; top: .42rem; right: .6rem; z-index: 2; margin: 0;
                    max-width: calc(100% - 1.2rem); justify-content: flex-end;
                    background: inherit; border-radius: 10px; padding: .12rem 0 .12rem .7rem; }
    .sess > .acts .q.why { text-align: right; }
  }
  .acts button { font: inherit; font-size: .8rem; font-weight: 700; color: #fff;
                 padding: .38rem .85rem; border-radius: 999px; cursor: pointer;
                 background: rgba(0,0,0,.32); border: 1px solid rgba(255,255,255,.3);
                 -webkit-tap-highlight-color: transparent; }
  .acts button.open { background: #fff; color: #111; border-color: #fff; }
  .acts button.arm { background: #8a2f22; border-color: #c05a45; }
  /* Work going on out of sight (docs/async.md): the one pulse. */
  .acts button.busy { animation: actbusy 1s ease-in-out infinite alternate; }
  @keyframes actbusy { from { opacity: 1; } to { opacity: .45; } }
  .acts .still { font-size: .78rem; color: #cfcfd4; margin-left: .3rem; }
  .acts .still.bad { color: #ffb4a6; }
  .acts button:disabled { opacity: .35; cursor: default; }
  .acts .q { font-size: .8rem; opacity: .85; }
  .acts .q.why { flex: 1 1 100%; }
  .acts .q.why:empty { display: none; }
  /* 16px, or a phone zooms the page in when the box is tapped. */
  .acts input.newname { flex: 1 1 8rem; min-width: 6rem; font: inherit; font-size: 16px;
                        padding: .3rem .5rem; border-radius: 8px; color: #fff;
                        background: rgba(0,0,0,.35); border: 1px solid rgba(255,255,255,.5); }
  #msg { min-height: 1.4rem; color: #9a9aa0; font-size: .85rem; }
  /* On a phone the two labels ate ~150px of a 390px screen laid out
     horizontally, squeezing the card until its caption wrapped to three
     lines. Turned on their side they read the same but cost ~30px each,
     which gives the card back ~115px. Words, not glyphs: "restart" is
     unambiguous in a way that a symbol is not. */
  @media (max-width: 560px) {
    .row > button {
      writing-mode: vertical-rl; text-orientation: mixed;
      display: flex; align-items: center; justify-content: center;
      min-width: 0; width: 1.9rem; padding: .4rem 0;
      font-size: .72rem; letter-spacing: .01em;
      /* Sideways, a wrap would start a second column and overflow the
         fixed width, so keep each label on one line. */
      white-space: nowrap; overflow: hidden;
    }
    .row > .peer { max-width: none; max-height: 9rem; text-overflow: ellipsis; padding: .5rem 0; }
  }
</style>
</head>
<body>
<!-- Two controls, not five links. "codex" and "terminals" were separate
     ways into things a card already opens; the words "files" and "logs"
     were a menu where two icons say the same in the space of one. -->
<h1 id="hdr">
  <button id="home" type="button" title="roost — back to the sessions">
    <svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true">
      <!-- the app icon, drawn the same way: a remote control, sending -->
      <g fill="none" stroke="currentColor" stroke-width="1.6"
         stroke-linecap="round">
        <path d="M14.4 3.6a5.2 5.2 0 0 1 3.7 3.7"/>
        <path d="M15.2 0.9a8 8 0 0 1 5.9 5.9"/>
      </g>
      <rect x="4.6" y="7.4" width="8.2" height="15.2" rx="2.2"
            fill="currentColor"/>
      <circle cx="8.7" cy="10.8" r="1.35" fill="#d8503c"/>
      <g fill="#14141a">
        <circle cx="7.1" cy="14.6" r="0.85"/><circle cx="10.3" cy="14.6" r="0.85"/>
        <circle cx="7.1" cy="17.2" r="0.85"/><circle cx="10.3" cy="17.2" r="0.85"/>
        <circle cx="7.1" cy="19.8" r="0.85"/><circle cx="10.3" cy="19.8" r="0.85"/>
      </g>
    </svg>
    <span>roost</span>
  </button>
  <span class="hint">tap a session for its actions</span>
  __BUILDCHIP__
  <button id="new" type="button" title="new session — pick a repository">
    <svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"
         fill="none" stroke="currentColor" stroke-width="1.9"
         stroke-linecap="round">
      <path d="M12 5.5v13M5.5 12h13"/>
    </svg>
  </button>
  <a id="files" href="file?tree=1" target="_blank"
     title="files — the tree, and every session's folder (opens a tab)">
    __FILESICON__
  </a>
  <button id="cog" type="button" title="manage — installed versions, restart sessions"
          aria-label="manage sessions" aria-expanded="false">
    <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor"
         stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="3"/>
      <path d="M12 2.8v2.4M12 18.8v2.4M2.8 12h2.4M18.8 12h2.4M5.5 5.5l1.7 1.7M16.8 16.8l1.7 1.7M5.5 18.5l1.7-1.7M16.8 7.2l1.7-1.7"/>
    </svg>
  </button>
</h1>
<!-- Management, behind the cog: what is installed, which sessions are still
     on something older, and a restart for them. Drawn by the script. -->
<div id="manage" hidden></div>
<div id="list"></div>
<p id="msg"></p>

<!-- The picker. A session is a folder on this machine, so choosing one is
     browsing to it: the tree starts at src_dir (what onboarding.sh wrote)
     and cannot leave it. Search is there because src_dir is somebody's whole
     working life and clicking down to one repository is slow on a phone. -->
<div id="picker" hidden>
  <div class="box">
    <div class="ptop"><strong>new session</strong>
      <button id="pclose" type="button" title="close">&times;</button></div>
    <!-- Two ways to a session, as two tabs: a folder already on this
         machine (or a new repository made in one), or a repository on
         GitHub, cloned here first. Shown only with repo_sources set. -->
    <div id="ptabs" role="tablist" hidden>
      <button id="ptlocal" type="button" role="tab" class="on">on this machine</button>
      <button id="ptgh" type="button" role="tab">clone from GitHub</button>
    </div>
    <input id="pq" type="search" placeholder="search repositories under the root"
           autocomplete="off" spellcheck="false">
    <div id="pwhere"></div>
    <div id="plist"></div>
    <div class="pnewrow">
      <button id="pnew" type="button">+ new repository</button>
      <label id="ptmpll" hidden><input type="checkbox" id="ptmpl" checked>
        CLAUDE.md from template</label>
    </div>
    <div class="pfoot">
      <span id="pagent" role="group" aria-label="which agent">
        <button id="pclaude" type="button" class="on">Claude Code</button>
        <button id="pcodex" type="button">codex</button>
      </span>
      <input id="pname" placeholder="card name" autocomplete="off" spellcheck="false">
      <button id="pgo" type="button">choose a repository</button>
    </div>
    <p id="pmsg"></p>
  </div>
</div>
<script>
// Initial status is baked into the page: first paint costs a single request.
const INIT = __INIT__;
// A tap shows a card's actions; these name the one that fits, in the words
// on its button. They used to say what a tap did, and a tap no longer
// opens anything.
const HINT = { dead:  "not running — start launches it",
               shell: "session up but not running yet — "
                      + "open for the terminal, start relaunches it",
               // A codex terminal has no /rc bridge and no model to report;
               // its states are the dtach socket's, not tmux's. Without
               // these two the lookup missed and the card said "undefined".
               running: "open for the terminal and its history",
               stopped: "not started — start launches it" };

function describe(s) {
  if (s.state != "claude") return HINT[s.state] || s.state;
  // "waiting" is Claude Code's word for a modal it cannot pass; say what it
  // means, since the card is purple and the reason should be readable.
  if (s.cc === "waiting")
    return (s.ask ? "asking: " + s.ask : "stopped on a question")
         + " — answer it in the terminal"
         + (s.model ? " · " + s.model : "");
  return (s.cc || "running")
       + (s.model ? " · " + s.model : "")
       + (s.count > 1 ? " · " + s.count + " parallel sessions" : "")
       + (s.rc ? " · remote control ON — start re-sends the link"
               : " · remote control off — start sends /rc");
}


// Dragging a card, the way a board does it.
//
// The old version re-inserted the row into the DOM on every pointer move, so
// the thing under your finger kept changing size and position as you moved —
// which is what made it feel like it was fighting you. Nothing moves in the
// DOM until you let go. While dragging:
//
//   the card follows the pointer, on a transform, lifted and unanimated
//   the others slide out of its way, on transforms, with a transition
//   the target index comes from the geometry captured when the drag began,
//     so it does not drift as things move
//
// One order is committed at the end, and the server is told once.
let dragging = null;
let lastDragEnd = 0;

function beginDrag(row, ev) {
  const list = row.parentNode;
  const rows = Array.from(list.children);
  const rects = rows.map((r) => r.getBoundingClientRect());
  const from = rows.indexOf(row);
  dragging = {
    row, list, rows, rects, from, to: from,
    startY: ev.clientY, h: rects[from].height + 10,   // 10 = the row gap
    pointerId: ev.pointerId, moved: false,
  };
  row.classList.add("dragging");
  row.style.transition = "none";
  row.style.zIndex = "5";
  row.style.position = "relative";
  for (const r of rows) if (r !== row) r.style.transition = "transform .16s ease";
  try { row.setPointerCapture(ev.pointerId); } catch (e) {}
  // On the window, not on the grip. Capturing the pointer retargets every
  // later event to the row, and the grip is a CHILD of the row -- so the
  // grip's own move handler stopped firing the moment the drag began, and
  // what kept it working on a desktop was only that the mouse happened to
  // stay over a 24px column. A finger does not.
  window.addEventListener("pointermove", onDragMove, { passive: false });
  window.addEventListener("pointerup", endDrag);
  window.addEventListener("pointercancel", endDrag);
  // A touch that has not yet scrolled can still be stopped from scrolling.
  // This is what lets a card be picked up from the middle of a scrollable
  // list without the list running away underneath it.
  window.addEventListener("touchmove", blockScroll, { passive: false });
}

function onDragMove(ev) {
  if (!dragging || ev.pointerId !== dragging.pointerId) return;
  ev.preventDefault();
  moveDrag(ev);
}

function blockScroll(ev) { if (dragging) ev.preventDefault(); }

function moveDrag(ev) {
  const d = dragging;
  if (!d) return;
  const dy = ev.clientY - d.startY;
  if (Math.abs(dy) > 3) d.moved = true;
  d.row.style.transform = "translateY(" + dy + "px)";

  // Where would it land? Compare the dragged card's centre against the
  // centres the other rows had before anything moved.
  // Against the neighbour's near edge, not its centre. Against centres you
  // had to drag a whole row before anything gave way, which reads as the
  // card refusing to move; against edges it steps aside at about 60%.
  const centre = d.rects[d.from].top + d.rects[d.from].height / 2 + dy;
  let to = d.from;
  for (let i = 0; i < d.rows.length; i++) {
    if (i === d.from) continue;
    const r = d.rects[i];
    if (i < d.from && centre < r.top + r.height) to = Math.min(to, i);
    if (i > d.from && centre > r.top) to = Math.max(to, i);
  }
  d.to = to;

  // Everything between here and there steps aside by one row.
  for (let i = 0; i < d.rows.length; i++) {
    if (i === d.from) continue;
    let shift = 0;
    if (to < d.from && i >= to && i < d.from) shift = d.h;
    else if (to > d.from && i > d.from && i <= to) shift = -d.h;
    d.rows[i].style.transform = shift ? "translateY(" + shift + "px)" : "";
  }
}

async function endDrag(ev) {
  const d = dragging;
  if (!d) return;
  dragging = null;
  window.removeEventListener("pointermove", onDragMove);
  window.removeEventListener("pointerup", endDrag);
  window.removeEventListener("pointercancel", endDrag);
  window.removeEventListener("touchmove", blockScroll);
  // A card opens its session on click, and a click follows every pointerup.
  // Without this, letting go of a dragged card opened a terminal.
  lastDragEnd = Date.now();
  try { d.row.releasePointerCapture(d.pointerId); } catch (e) {}
  for (const r of d.rows) { r.style.transition = ""; r.style.transform = ""; }
  d.row.classList.remove("dragging");
  d.row.style.zIndex = ""; d.row.style.position = "";
  if (d.to === d.from || !d.moved) return;          // a tap, or put back

  const ref = d.rows[d.to];
  d.list.insertBefore(d.row, d.to > d.from ? ref.nextSibling : ref);
  // Every card of every row, in row order: a row holds all the sessions of
  // its folder, and the server refuses an order that leaves any out.
  const names = Array.from(d.list.children).flatMap((r) =>
    r.dataset.names ? JSON.parse(r.dataset.names) : [r.dataset.name]);
  try {
    const res = await fetch("api/reorder", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ names }),
    });
    const j = await res.json();
    document.getElementById("msg").textContent = j.result || j.error;
    if (j.error) refresh();          // server refused — resync with the truth
  } catch (err) {
    document.getElementById("msg").textContent = "reorder failed: " + err;
    refresh();
  }
}

// Picking a card up with a finger. The grip is a 24px column on a card that
// is about to move; on a phone that is not a target, it is a dare. So a
// press held on the card itself picks it up, the way a board app does: hold
// still for a third of a second and the card comes with you, move before
// that and it was a scroll, let go before that and it was a tap.
const HOLD_MS = 320, HOLD_SLOP = 10;

function armHold(row, card) {
  let timer = null, sx = 0, sy = 0, id = null;
  const cancel = () => { clearTimeout(timer); timer = null; };
  card.addEventListener("pointerdown", (e) => {
    // The mouse has the grip, and a mouse held still on a card is not asking
    // for anything. The star is a target of its own.
    if (e.button || e.pointerType === "mouse") return;
    if (e.target.closest && e.target.closest(".star")) return;
    sx = e.clientX; sy = e.clientY; id = e.pointerId;
    cancel();
    timer = setTimeout(() => {
      timer = null;
      if (dragging) return;
      axisDrag(row, card, sx, sy, id);
      // Say it has been picked up. Without the buzz there is nothing to tell
      // you the hold worked except the card moving, which is too late.
      try { navigator.vibrate && navigator.vibrate(12); } catch (err) {}
    }, HOLD_MS);
  });
  card.addEventListener("pointermove", (e) => {
    if (timer && (Math.abs(e.clientX - sx) > HOLD_SLOP ||
                  Math.abs(e.clientY - sy) > HOLD_SLOP)) cancel();
  });
  card.addEventListener("pointerup", cancel);
  card.addEventListener("pointercancel", cancel);
  card.addEventListener("pointerleave", cancel);
}

function gripFor(row) {
  const g = document.createElement("div");
  g.className = "grip";
  g.textContent = "⣿";
  g.title = "drag to reorder";
  g.onclick = (e) => e.stopPropagation();   // never open the terminal
  g.onpointerdown = (e) => {
    e.preventDefault(); e.stopPropagation();
    axisDrag(row, g.closest(".sess"), e.clientX, e.clientY, e.pointerId);
  };
  return g;
}

// Pinning. Stored server-side rather than in localStorage, so the order is
// the same on the phone and the desktop.
function starFor(s) {
  const st = document.createElement("span");
  st.className = "star" + (s.fav ? " on" : "");
  st.textContent = s.fav ? "★" : "☆";
  st.title = s.fav ? "unpin" : "pin to top";
  st.onclick = async (e) => {
    e.stopPropagation();          // never trigger the card's own action
    const on = !s.fav;
    st.className = "star" + (on ? " on" : "");
    st.textContent = on ? "★" : "☆";
    try {
      await fetch("api/favorite?name=" + encodeURIComponent(s.name)
                  + "&on=" + (on ? 1 : 0), { method: "POST" });
    } catch (err) { /* the refresh below will resync */ }
    refresh();
  };
  return st;
}


// Rows by folder. The sessions working in one folder -- beta and its Claude
// fork betacc2, alpha and alphacc2 -- share a row: one card shown, the others
// as pills on either side, where Start and Stop used to sit. A pill, or a
// swipe across the card on a phone, flips to that session. Which one a row
// shows is remembered on this device.
var LAST = [];
var OPEN_ACT = null;                 // the card whose actions are showing
let FLIP = null;                     // {key, from: "l" | "r"}: slide the next draw in
let lastSwipe = 0;
const ROWCUR_KEY = "roost.rowcur";
let ROWCUR = {};
try { ROWCUR = JSON.parse(localStorage.getItem(ROWCUR_KEY) || "{}") || {}; } catch (e) {}
function rowcurSet(key, name) {
  ROWCUR[key] = name;
  try { localStorage.setItem(ROWCUR_KEY, JSON.stringify(ROWCUR)); } catch (e) {}
}
function isDown(s) { return s.kind === "codex" ? s.state !== "running" : s.state === "dead"; }
function colourOf(s) {
  if (isDown(s)) return "gray";
  return s.cc === "waiting" ? "purple" : s.cc === "idle" ? "blue" : s.cc === "watching" ? "pine"
       : s.cc === "unknown" ? "slate" : "green";
}
// The agent programs that may be started: the two there always were, and
// what has been switched on in the cog and is installed (api/harnesses).
let HARNESSES = [{ name: "claude", label: "Claude Code" }, { name: "codex", label: "codex" }];
const hLabel = (n) => (HARNESSES.find((h) => h.name === n) || {}).label || n;
async function harnessLoad() {
  try {
    const all = await (await fetch("api/harnesses", { cache: "no-store" })).json();
    if (!Array.isArray(all)) return null;
    HARNESSES = all.filter((h) => h.on && h.installed).map((h) => ({ name: h.name, label: h.label }));
    if (typeof pagentDraw === "function") pagentDraw();
    return all;
  } catch (e) { return null; }
}

function render(sessions) {
  // Not under a question a card is asking -- which agent to fork as, the
  // name to rename to. The timed refresh already holds off for one, but a
  // refresh asked for earlier can answer late: on a slow phone link it
  // arrived after the rename box had opened, redrew the card, and the box
  // and what was typed in it were gone. The next refresh draws this.
  if (document.querySelector("#list .acts.arm")) return;
  LAST = sessions;
  const list = document.getElementById("list");
  list.innerHTML = "";
  const keys = [], by = {};
  for (const s of sessions) {
    const key = s.dir || ("card:" + s.name);
    if (!by[key]) { by[key] = []; keys.push(key); }
    by[key].push(s);
  }
  for (const key of keys) {
    const members = by[key];
    // The one chosen here before, else the first one running, else the first.
    const cur = members.find((m) => m.name === ROWCUR[key])
             || members.find((m) => !isDown(m)) || members[0];
    const at = members.indexOf(cur);
    const row = document.createElement("div");
    row.className = "row" + (members.length > 1 ? " multi" : "");
    row.dataset.name = cur.name;
    row.dataset.names = JSON.stringify(members.map((m) => m.name));
    members.slice(0, at).forEach((m) => row.appendChild(peerFor(m, key, "l")));
    const card = cardFor(cur, row);
    if (FLIP && FLIP.key === key) card.classList.add("in-" + FLIP.from);
    swipeFor(card, members, at, key);
    row.appendChild(card);
    members.slice(at + 1).forEach((m) => row.appendChild(peerFor(m, key, "r")));
    list.appendChild(row);
  }
  FLIP = null;
}

// A session of the row not shown: its name, in its state's colour, so one
// that is waiting on you is seen without flipping to it.
function peerFor(m, key, side) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "peer " + colourOf(m);
  b.dataset.name = m.name;
  b.textContent = "@" + (m.label || m.name);
  b.title = "show @" + (m.label || m.name) + " -- " + describe(m);
  b.onclick = (e) => {
    e.stopPropagation();
    if (Date.now() - lastHDrag < 400) return;      // the end of a drag
    rowcurSet(key, m.name);
    FLIP = { key, from: side };
    render(LAST);
  };
  hdragFor(b);
  return b;
}

// Sideways, a session moves along its row: the order of a folder's sessions,
// saved like the order of the rows. Either the card -- by its grip, or a
// finger held on it -- or one of the pills beside it. A mouse drags a pill
// at once; a finger holds it first, as it holds a card, so a quick touch is
// still a tap that flips to it.
let lastHDrag = 0;

// Drag el (a card or a pill) along its row from a pointer already down at
// sx, sy. On the window, not on el: a pointer that leaves el stops
// reporting to it.
function startHDrag(el, sx, sy, id) {
  const row = el.parentNode;
  const kids = [...row.children].filter((k) => k.dataset.name);
  const rects = kids.map((k) => k.getBoundingClientRect());
  el.classList.add("hdrag");
  try { navigator.vibrate && navigator.vibrate(12); } catch (e) {}
  const noScroll = (e) => e.preventDefault();
  const move = (e) => {
    if (e.pointerId !== id) return;
    e.preventDefault();
    el.style.transform = "translateX(" + (e.clientX - sx) + "px)";
  };
  const done = async (e) => {
    if (e.pointerId !== id) return;
    window.removeEventListener("pointermove", move);
    window.removeEventListener("pointerup", done);
    window.removeEventListener("pointercancel", done);
    window.removeEventListener("touchmove", noScroll);
    lastHDrag = Date.now();
    el.classList.remove("hdrag");
    el.style.transform = "";
    if (e.type === "pointercancel") return;
    const r = rects[kids.indexOf(el)];
    const centre = r.left + r.width / 2 + (e.clientX - sx);
    // Before the first sibling whose middle is past where it was let go.
    const after = kids.find((k, i) => k !== el && rects[i].left + rects[i].width / 2 > centre);
    const before = [...row.children].indexOf(el);
    if (after) row.insertBefore(el, after); else row.appendChild(el);
    if ([...row.children].indexOf(el) === before) return;
    row.dataset.names = JSON.stringify(
      [...row.children].filter((k) => k.dataset.name).map((k) => k.dataset.name));
    await saveOrder();
  };
  window.addEventListener("pointermove", move, { passive: false });
  window.addEventListener("pointerup", done);
  window.addEventListener("pointercancel", done);
  window.addEventListener("touchmove", noScroll, { passive: false });
}

function hdragFor(b) {
  b.addEventListener("pointerdown", (e) => {
    if (e.button) return;
    const sx = e.clientX, sy = e.clientY, id = e.pointerId, mouse = e.pointerType === "mouse";
    let timer = null;
    const stop = () => {
      clearTimeout(timer);
      window.removeEventListener("pointermove", watch);
      window.removeEventListener("pointerup", stop);
      window.removeEventListener("pointercancel", stop);
    };
    const go = () => { stop(); startHDrag(b, sx, sy, id); };
    const watch = (ev) => {
      if (ev.pointerId !== id) return;
      const dx = ev.clientX - sx, dy = ev.clientY - sy;
      if (mouse && Math.abs(dx) > 8 && Math.abs(dx) > Math.abs(dy)) go();
      else if (!mouse && Math.hypot(dx, dy) > HOLD_SLOP) stop();     // a scroll
    };
    if (!mouse) timer = setTimeout(go, HOLD_MS);
    window.addEventListener("pointermove", watch, { passive: false });
    window.addEventListener("pointerup", stop);
    window.addEventListener("pointercancel", stop);
  });
}

// The card, picked up by its grip or a held finger: the first movement
// decides. Sideways, in a row with others, it slides along the row past
// them; up or down, the whole row moves, as it always has.
function axisDrag(row, card, sx, sy, id) {
  const multi = row.classList.contains("multi");
  if (!multi) { beginDrag(row, { clientY: sy, pointerId: id }); return; }
  const noScroll = (e) => e.preventDefault();
  const stop = () => {
    window.removeEventListener("pointermove", watch);
    window.removeEventListener("pointerup", stop);
    window.removeEventListener("pointercancel", stop);
    window.removeEventListener("touchmove", noScroll);
  };
  const watch = (ev) => {
    if (ev.pointerId !== id) return;
    ev.preventDefault();
    const dx = ev.clientX - sx, dy = ev.clientY - sy;
    if (Math.hypot(dx, dy) < 6) return;
    stop();
    if (Math.abs(dx) > Math.abs(dy)) startHDrag(card, sx, sy, id);
    else { beginDrag(row, { clientY: sy, pointerId: id }); moveDrag(ev); }
  };
  window.addEventListener("pointermove", watch, { passive: false });
  window.addEventListener("pointerup", stop);
  window.addEventListener("pointercancel", stop);
  window.addEventListener("touchmove", noScroll, { passive: false });
}

// The whole arrangement, row by row and in each row its sessions in order:
// the server keeps one order for every card and refuses one that leaves any out.
async function saveOrder() {
  const list = document.getElementById("list");
  const names = [...list.children].flatMap((r) =>
    r.dataset.names ? JSON.parse(r.dataset.names) : [r.dataset.name]);
  try {
    const res = await fetch("api/reorder", {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ names }) });
    const j = await res.json();
    document.getElementById("msg").textContent = j.result || j.error;
    if (j.error) refresh();
  } catch (err) {
    document.getElementById("msg").textContent = "reorder failed: " + err;
    refresh();
  }
}

function swipeFor(card, members, at, key) {
  if (members.length < 2) return;
  let x0 = 0, y0 = 0, t0 = 0;
  card.addEventListener("touchstart", (e) => {
    x0 = e.touches[0].clientX; y0 = e.touches[0].clientY; t0 = Date.now();
  }, { passive: true });
  card.addEventListener("touchend", (e) => {
    const t = e.changedTouches[0];
    const dx = t.clientX - x0, dy = t.clientY - y0;
    if (Math.abs(dx) < 50 || Math.abs(dx) < 2 * Math.abs(dy) || Date.now() - t0 > 800) return;
    if (Date.now() - lastHDrag < 400) return;      // it was carried, not swiped
    // A swipe left brings the next one in from the right, as a page turns.
    const next = members[at + (dx < 0 ? 1 : -1)];
    if (!next) return;
    lastSwipe = Date.now();
    rowcurSet(key, next.name);
    FLIP = { key, from: dx < 0 ? "r" : "l" };
    render(LAST);
  });
}

function cardFor(s, row) {
    // Two colours and a dead one. The old scheme spent four on distinctions
    // the caption already makes in words; these two say the thing the
    // caption cannot say at a glance across fifteen cards -- green is
    // working, blue is waiting for you. For Claude that is its own status
    // record; for codex it is whether the transcript has stopped growing.
    const down = s.kind === "codex" ? s.state !== "running" : s.state === "dead";
    // Three live states, and the server already knows all three -- this costs
    // nothing beyond reading a field that was in the payload anyway.
    //   green  working
    //   pine   in a turn, but only looking in on something now and then: a
    //          job it started and is waiting on. Between green and blue,
    //          and never blue -- it has not finished and wants nothing
    //   blue   idle: finished, waiting for the next instruction
    //   purple stopped ON something: a prompt, a permission, a trust dialog
    const asking = !down && s.cc === "waiting";
    const idle = !down && s.cc === "idle";
    const card = document.createElement("div");
    //   slate  running, and what it is doing is not known: a harness roost
    //          cannot read the state of yet. Not green -- that would be a claim
    card.className = "sess " + (down ? "gray"
                                : asking ? "purple" : idle ? "blue" : s.cc === "watching" ? "pine"
                                : s.cc === "unknown" ? "slate" : "green");
    card.setAttribute("role", "button");
    card.tabIndex = 0;

    const top = document.createElement("div");
    top.className = "top";
    top.appendChild(gripFor(row));
    const nm = document.createElement("div");
    nm.className = "name";
    // The roost name, with its @: this is what one agent calls another, so it
    // should be the thing you read off the card, not a decoration.
    nm.textContent = "@" + (s.label || s.name);
    top.appendChild(nm);
    const k = document.createElement("span");
    k.className = "kind";
    // Which agent program it is: a terminal card says its own (codex, Grok
    // Build, ...), every other card is Claude Code.
    k.textContent = s.kind === "codex" ? (s.hlabel || "codex") : "Claude Code";
    top.appendChild(k);
    // How long this session waited on you in the last day: on its own card,
    // where it can be acted on, not as one total for all of them.
    const wpage = (s.href || "").split("name=")[1] || "";
    const wsecs = ((typeof WAITED_BY === "object" && WAITED_BY) || {})[wpage] || 0;
    if (wsecs >= 60) {
      const w = document.createElement("span");
      w.className = "waited";
      w.textContent = "waited " + durText(wsecs);
      w.title = "time this session spent waiting on you, last 24 hours";
      top.appendChild(w);
    }
    // Mail state, in the same hand as the conversation view: ↪ waiting to be
    // forwarded, ↩ an answer owed to whoever forwarded work here.
    for (const [cls, text, title] of [
          ["fw", s.fw ? "↪" + (s.fw > 1 ? s.fw : "") : "",
           s.fw + " waiting to be forwarded"],
          ["owes", s.owes ? "↩" : "", "owes an answer to @" + s.owes]]) {
      if (!text) continue;
      const b = document.createElement("span");
      b.className = "mail " + cls;
      b.textContent = text;
      b.title = title;
      top.appendChild(b);
    }
    top.appendChild(starFor(s));
    card.appendChild(top);

    const cap = document.createElement("small");
    cap.textContent = describe(s) + (s.note ? " · ⚠ " + s.note : "");
    card.appendChild(cap);

    if (s.snip) {
      const sn = document.createElement("small");
      sn.className = "snip";
      sn.textContent = s.snip;   // textContent: pane text can't inject HTML
      card.appendChild(sn);
    }

    // Tapping a card opens its terminal — for both kinds now. The history is
    // a tab in there, so it needs no button of its own out here.
    // A card opens its session in a window of its own: the dashboard is the
    // place you come back to, and losing it to every glance at a terminal is
    // what made it feel like a dead end.
    const go = () => {
      if (!s.href) return;
      // Not "noopener": window.open returns null when that is passed, by
      // specification and not because anything failed — so the "it was
      // blocked" fallback fired every time and opened the session twice, once
      // in a new window and once in this one. The target is this same origin,
      // so an opener reference is not a hazard here.
      const w = window.open(s.href, "_blank");
      if (!w) window.location = s.href;      // actually blocked: go there
    };
    // A tap shows what can be done with it, on top of the card, rather than
    // opening it: opening was one action of five, and the only one a tap
    // could reach. A second tap, or a tap anywhere else, puts them away.
    card.dataset.name = s.name;
    card.onclick = (e) => {
      // Letting go of a card you just dragged is a pointerup, and a click
      // follows it; so does the end of a swipe. Neither meant a tap.
      if (Date.now() - lastDragEnd < 400 || Date.now() - lastSwipe < 400
          || Date.now() - lastHDrag < 400) return;
      if (e.target.closest(".acts, .star")) return;
      const had = card.querySelector(".acts");
      document.querySelectorAll("#list .acts").forEach((b) => b.remove());
      OPEN_ACT = had ? null : s.name;
      if (!had) card.prepend(actsFor(s, card, go));
    };
    card.onkeydown = (e) => {
      if (e.key == "Enter" || e.key == " ") { e.preventDefault(); go(); }
    };
    if (OPEN_ACT === s.name) card.prepend(actsFor(s, card, go));
    armHold(row, card);
    return card;
}

// What a card can do: open it, start it (a second press when nothing moved
// arms a restart), stop it, fork another session into its folder, end it.
// Stop and End ask first, as Stop always has.
function actsFor(s, card, go) {
  const a = document.createElement("div");
  a.className = "acts";
  a.onclick = (e) => e.stopPropagation();
  const open = document.createElement("button");
  open.type = "button"; open.className = "open"; open.textContent = "open";
  open.disabled = !s.href;
  open.onclick = (e) => { e.stopPropagation(); go(); };
  a.append(open, startButton(s, card), stopButton(s), forkButton(s, a), renameButton(s, a), endButton(s));
  return a;
}

// Another name for the card: asked in place of the buttons, as fork asks
// its question. A fork is named by rule (a Claude Code session beside
// zeta-cx came out zeta-cxcc), and this is how the name gets to be the one
// meant. The server takes it only for a stopped session, and says so.
function renameButton(s, bar) {
  const b = document.createElement("button");
  b.type = "button"; b.className = "rename"; b.textContent = "rename";
  b.onclick = (e) => {
    e.stopPropagation();
    const keep = [...bar.children];
    bar.textContent = "";
    bar.classList.add("arm");
    const restore = () => { bar.classList.remove("arm"); bar.textContent = ""; bar.append(...keep); };
    const inp = document.createElement("input");
    inp.type = "text"; inp.className = "newname"; inp.value = s.name.replace(/^term:/, "");
    inp.autocapitalize = "off"; inp.autocomplete = "off"; inp.spellcheck = false;
    inp.maxLength = 40;
    inp.setAttribute("aria-label", "new name for " + (s.label || s.name));
    inp.onclick = (ev) => ev.stopPropagation();
    const go = document.createElement("button");
    go.type = "button"; go.className = "agent"; go.textContent = "rename";
    // Why not, beside the box: said only in the line at the top of the
    // page, a refusal read as a button that did nothing.
    const why = document.createElement("span");
    why.className = "q why";
    // A running session is renamed by stopping it, and that is asked for:
    // the refusal turns the button into the question, and a second tap is
    // the answer -- stop, rename, and for a Claude card start again.
    let stopToo = false;
    const word = () => (stopToo ? "stop & rename" : "rename");
    const run = async (ev) => {
      ev.stopPropagation();
      const msg = document.getElementById("msg"), label = s.label || s.name;
      const to = inp.value.trim();
      if (!to || to === s.name.replace(/^term:/, "")) { restore(); return; }
      if (go.classList.contains("busy")) return;       // Enter again while it is on its way
      const j = await pressed(go, stopToo ? "stopping, renaming\\u2026" : "renaming\\u2026", [back, inp], why,
        postJson("api/rename?name=" + encodeURIComponent(s.name) + "&to=" + encodeURIComponent(to) + (stopToo ? "&stop=1" : "")));
      msg.textContent = label + ": " + (j.error || j.result);
      if (j.error) {
        if (!stopToo && j.error.includes("stop it first")) {
          stopToo = true;
          go.classList.add("arm");
          why.textContent = "it is running \\u2014 press Enter or tap again to stop it, rename it"
            + (s.kind === "codex" ? "" : " and start it again");
        } else why.textContent = j.error;
        go.textContent = word();
        inp.focus();
        return;                                  // the name stays, to fix
      }
      if (j.name && s.dir) rowcurSet(s.dir, j.name);
      OPEN_ACT = null;
      bar.classList.remove("arm");
      refresh();
    };
    go.onclick = run;
    inp.onkeydown = (ev) => {
      if (ev.key === "Enter") run(ev);
      else if (ev.key === "Escape") { ev.stopPropagation(); restore(); }
    };
    const back = document.createElement("button");
    back.type = "button"; back.textContent = "‹"; back.title = "back";
    back.onclick = (ev) => { ev.stopPropagation(); restore(); };
    bar.append(back, inp, go, why);
    inp.focus(); inp.select();
  };
  return b;
}
document.addEventListener("click", (e) => {
  if (e.target.closest && e.target.closest("#list .sess")) return;
  document.querySelectorAll("#list .acts").forEach((b) => b.remove());
  OPEN_ACT = null;
});

function endButton(s) {
  const b = document.createElement("button");
  b.type = "button"; b.className = "end"; b.textContent = "end";
  let armed = false, disarm = null;
  const reset = () => { armed = false; b.classList.remove("arm"); b.textContent = "end"; };
  b.onclick = async (e) => {
    e.stopPropagation();
    if (!armed) {
      armed = true; b.classList.add("arm"); b.textContent = "end?";
      clearTimeout(disarm); disarm = setTimeout(reset, 5000);
      return;
    }
    clearTimeout(disarm); reset();
    const msg = document.getElementById("msg"), label = s.label || s.name;
    msg.textContent = label + ": ending…";
    const j = await pressed(b, "ending\\u2026", actPeers(b), actNote(b), postJson("api/end?name=" + encodeURIComponent(s.name)));
    msg.textContent = label + ": " + (j.result || j.error);
    if (j.error) { actSaid(b, "not ended: " + j.error, true); setTimeout(refresh, 10000); return; }
    OPEN_ACT = null;
    refresh();
  };
  return b;
}

// A button that asks the server for something (docs/async.md, rules 1 to
// 5): pressed, it says what it is doing and pulses, and it and whatever
// beside it would start the same thing are held; past three seconds the
// wait is counted beside it, past fifteen it says roost is not answering,
// and at sixty it gives up and says so. The answer -- or {error} -- is
// returned with the controls given back.
async function pressed(btn, doing, peers, note, ask) {
  const was = btn.textContent, all = [btn, ...peers], held = all.map((x) => x.disabled);
  // Its bar is not redrawn from under it by the timed refresh meanwhile.
  const bar = btn.closest(".acts"), armed = !!bar && bar.classList.contains("arm");
  if (bar) bar.classList.add("arm");
  btn.textContent = doing;
  btn.classList.add("busy");
  all.forEach((x) => { x.disabled = true; });
  note.classList.remove("bad");
  const t0 = Date.now();
  const tick = setInterval(() => {
    const s = Math.round((Date.now() - t0) / 1000);
    note.textContent = s >= 15 ? "roost is not answering \\u2014 still trying, " + s + " s"
                     : s >= 3 ? "still working\\u2026 " + s + " s" : "";
  }, 500);
  const ctl = new AbortController();
  const give = setTimeout(() => ctl.abort(), 60000);
  let out;
  try { out = await ask(ctl.signal); }
  catch (e) { out = { error: ctl.signal.aborted ? "roost did not answer in 60 s \\u2014 given up" : String(e) }; }
  clearInterval(tick); clearTimeout(give);
  btn.classList.remove("busy");
  btn.textContent = was;
  all.forEach((x, i) => { x.disabled = held[i]; });        // as each was: one that was off stays off
  if (bar && !armed) bar.classList.remove("arm");
  note.textContent = "";
  return out || { error: "no answer" };
}
// For a button among a card's actions: the others in its bar, and a place
// beside them for what is said of the wait and of what came of it.
const actPeers = (btn) => [...((btn.closest(".acts") || btn.parentElement || document).querySelectorAll("button"))].filter((x) => x !== btn);
function actNote(btn) {
  const bar = btn.closest(".acts");
  let n = bar && bar.querySelector(":scope > .still");
  if (bar && !n) { n = document.createElement("span"); n.className = "still"; bar.appendChild(n); }
  return n || document.createElement("span");
}
// What came of it, beside the control: ten seconds, or until the bar is drawn again.
function actSaid(btn, text, bad) {
  const n = actNote(btn);
  n.textContent = text;
  n.classList.toggle("bad", !!bad);
  // A failure keeps its bar from being drawn again while it is said: the
  // timed refresh otherwise took the words away within seconds of their
  // appearing, on a slow link before they could be read at all.
  const bar = btn.closest(".acts"), hold = !!bad && !!bar && !bar.classList.contains("arm");
  if (hold) bar.classList.add("arm");
  setTimeout(() => {
    if (n.textContent === text) n.textContent = "";
    if (hold) bar.classList.remove("arm");
  }, 10000);
}
const postJson = (url) => async (signal) => (await fetch(url, { method: "POST", signal })).json();

// Another session in the same folder, which joins this row: Claude Code or
// codex, asked in place of the buttons. Marked busy while it asks, so the
// timed refresh does not redraw the question away.
function forkButton(s, bar) {
  const b = document.createElement("button");
  b.type = "button"; b.className = "fork"; b.textContent = "fork";
  b.onclick = (e) => {
    e.stopPropagation();
    const keep = [...bar.children];
    bar.textContent = "";
    bar.classList.add("arm");
    const say = document.createElement("span");
    say.className = "q"; say.textContent = "fork as";
    const mk = (agent, text) => {
      const c = document.createElement("button");
      c.type = "button"; c.className = "agent"; c.dataset.agent = agent; c.textContent = text;
      c.onclick = async (ev) => {
        ev.stopPropagation();
        const msg = document.getElementById("msg"), label = s.label || s.name;
        // docs/async.md, rules 1 to 5. It said "…" and sat there with the
        // other agent's button live, so that was pressed too, and two forks
        // appeared later.
        const j = await pressed(c, "forking\\u2026", [...bar.querySelectorAll("button")].filter((x) => x !== c), note,
          async (signal) => (await fetch("api/fork?name=" + encodeURIComponent(s.name) + "&agent=" + agent,
                                         { method: "POST", signal })).json());
        const said = j.error ? "not forked: " + j.error : "forked as @" + j.name.replace(/^term:/, "") + ", " + j.result;
        msg.textContent = label + ": " + said;
        note.textContent = said;
        note.classList.toggle("bad", !!j.error);
        // A failure gives the buttons back, with why beside them.
        if (j.error) { setTimeout(() => { if (note.textContent === said) note.textContent = ""; }, 10000); return; }
        // The row shows the new one, which is what was just asked for.
        if (j.name && s.dir) rowcurSet(s.dir, j.name);
        bar.querySelectorAll("button").forEach((x) => { x.disabled = true; });
        setTimeout(() => { OPEN_ACT = null; bar.classList.remove("arm"); refresh(); }, 1500);
        // Once more, for the state of a session only just started -- and
        // soon: a redraw four seconds on fell under a finger already
        // sweeping the row, and the sweep was lost.
        setTimeout(refresh, 2600);
      };
      return c;
    };
    const back = document.createElement("button");
    back.type = "button"; back.textContent = "‹"; back.title = "back";
    back.onclick = (ev) => { ev.stopPropagation(); bar.classList.remove("arm"); bar.textContent = ""; bar.append(...keep); };
    const note = document.createElement("span");
    note.className = "still";
    bar.append(back, say, ...HARNESSES.map((h) => mk(h.name, h.label)), note);
  };
  return b;
}

// Start, among a card's actions: bring the session up, or send /rc to one
// already running.
//
// Pressing it again while nothing has changed is how you say "it is not
// answering" — so the second press arms a restart and says so, and the third
// carries it out. The confirmation is the arming: a restart takes a session
// off the air, and it should not be one tap away from a button you press
// when things are slow.
function startButton(s, card) {
  const b = document.createElement("button");
  b.className = "start";
  b.type = "button";
  b.textContent = "start";
  let armed = false, lastState = "", disarm = null;
  const reset = () => {
    armed = false; b.classList.remove("arm"); b.textContent = "start";
  };
  b.onclick = async (e) => {
    e.stopPropagation();
    const msg = document.getElementById("msg");
    const label = s.label || s.name;
    if (armed) {
      clearTimeout(disarm); reset();
      card.classList.add("busy");
      msg.textContent = label + ": restarting…";
      const j = await pressed(b, "restarting\\u2026", actPeers(b), actNote(b), postJson("api/restart?name=" + encodeURIComponent(s.name)));
      msg.textContent = label + ": " + (j.result || j.error);
      actSaid(b, j.error ? "not restarted: " + j.error : j.result, !!j.error);
      setTimeout(refresh, j.error ? 10000 : 2500);
      return;
    }
    const before = s.state + "/" + s.cc + "/" + s.rc;
    msg.textContent = label + ": starting…";
    const j = await pressed(b, "starting\\u2026", actPeers(b), actNote(b), postJson("api/press?name=" + encodeURIComponent(s.name)));
    msg.textContent = label + ": " + (j.result || j.error);
    actSaid(b, j.error ? "not started: " + j.error : j.result, !!j.error);
    // Nothing moved since the last press: offer the bigger hammer.
    if (lastState && lastState === before) {
      armed = true;
      b.classList.add("arm");
      b.textContent = "restart?";
      clearTimeout(disarm);
      disarm = setTimeout(reset, 6000);
    }
    lastState = before;
    setTimeout(refresh, 1500);
  };
  return b;
}

// Stop, among a card's actions. Two taps, like a restart: the first says "stop?", the
// second within five seconds does it. The session goes down; its definition
// stays, and Start brings it back on the same conversation. Nothing is typed
// into it, so a question on screen is not answered by stopping.
// How long sessions sat waiting on you, over the last day. The server
// measures it (wait_tick); this only shows it, and on a tap, by session.
function durText(s) {
  s = Math.round(s);
  if (s < 60) return s + "s";
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return h ? h + "h " + m + "m" : m + "m";
}
// var, not let: the cards are drawn before this line runs on the first pass.
var WAITED_BY = {};
async function refreshWaited() {
  try {
    const j = await (await fetch("api/waited?hours=24", { cache: "no-store" })).json();
    WAITED_BY = j.by || {};
  } catch (e) {}
}
refreshWaited();
setInterval(refreshWaited, 60000);

function stopButton(s) {
  const b = document.createElement("button");
  b.className = "stop";
  b.type = "button";
  b.textContent = "stop";
  const down = s.kind === "codex" ? s.state !== "running" : s.state === "dead";
  if (down) { b.disabled = true; b.title = "not running"; }
  let armed = false, disarm = null;
  const reset = () => { armed = false; b.classList.remove("arm"); b.textContent = "stop"; };
  b.onclick = async (e) => {
    e.stopPropagation();
    if (b.disabled) return;
    if (!armed) {
      armed = true;
      b.classList.add("arm");
      b.textContent = "stop?";
      clearTimeout(disarm);
      disarm = setTimeout(reset, 5000);
      return;
    }
    clearTimeout(disarm); reset();
    const msg = document.getElementById("msg");
    const label = s.label || s.name;
    msg.textContent = label + ": stopping…";
    const j = await pressed(b, "stopping\\u2026", actPeers(b), actNote(b), postJson("api/stop?name=" + encodeURIComponent(s.name)));
    msg.textContent = label + ": " + (j.result || j.error);
    actSaid(b, j.error ? "not stopped: " + j.error : j.result, !!j.error);
    setTimeout(refresh, j.error ? 10000 : 1200);
  };
  return b;
}

async function refresh(quiet) {
  try {
    const r = await fetch("api/status");
    render(await r.json());
    healthPeek().catch(() => {});      // at most once a minute: the cog's tint
  } catch (e) {
    // A timed refresh that misses -- a phone between networks -- says
    // nothing; the next one will do.
    if (!quiet) document.getElementById("msg").textContent = "status fetch failed: " + e;
  }
}

// ------------------------------------------------------------ management
// Behind the cog: for each agent, the version installed and the sessions
// still running an older one -- an update changes the program on disk and
// nothing that is running -- with a restart for those, or for all. The
// server restarts only idle sessions, each on the conversation it is in,
// and says of every one what it did or why not. Restarts ask first, as
// stop and end do; while they run the panel follows along.
const mg = document.getElementById("manage"), cog = document.getElementById("cog");
const AGENT_NAMES = { claude: "Claude Code", codex: "codex" };
let mgTimer = 0;
function mgEl(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
// The panel is drawn the moment the cog is pressed, with what is known --
// this device's switch, the harnesses the page already has, the versions
// from the last time -- and each part the server has to be asked for says
// "loading…" until it comes (docs/async.md, rules 6 to 8). It was one word,
// "checking…", until every answer was in, and with the server slow that
// was all the cog ever showed. Each is asked for on its own, so a slow one
// holds up nothing else; one that fails says so and is asked again.
let mgLast = null, mgTry = 0, mgAsk = 0;
async function mgLoad(fresh) {
  clearTimeout(mgTimer);
  if (mg.hidden) return;
  // An answer to an earlier asking is not drawn over a later one's: the cog
  // closed and opened again asks again, and the first may answer last.
  const mine = ++mgAsk;
  if (!mg.querySelector(".ag")) mgDraw(mgLast || { pending: true });
  healthPeek(true);
  harnessLoad().then((all) => {
    if (!all) return;
    mgHarness = all;
    if (!mg.hidden) mgDraw(mgLast || { pending: true, failed: mgTry > 0 });
  });
  let j;
  const stop = new AbortController(), t = setTimeout(() => stop.abort(), 20000);
  try {
    j = await (await fetch("api/manage" + (fresh ? "?fresh=1" : ""), { cache: "no-store", signal: stop.signal })).json();
    if (!j || j.error) throw new Error((j && j.error) || "no answer");
  } catch (e) {
    clearTimeout(t);
    if (mg.hidden || mine !== mgAsk) return;
    mgDraw(mgLast ? Object.assign({}, mgLast, { failed: true }) : { pending: true, failed: true });
    mgTimer = setTimeout(mgLoad, [2000, 5000][mgTry++] || 15000);
    return;
  }
  clearTimeout(t);
  if (mine !== mgAsk) return;
  mgTry = 0;
  mgLast = j;
  if (mg.hidden) return;
  mgDraw(j);
  if (j.job && j.job.running) mgTimer = setTimeout(mgLoad, 2000);
}
function mgButton(agent, scope, text, off) {
  const b = mgEl("button", "", text);
  b.type = "button"; b.disabled = !!off; b.dataset.scope = scope;
  let armed = false, t = 0;
  b.onclick = async (e) => {
    e.stopPropagation();
    if (!armed) {
      armed = true; b.classList.add("arm"); b.textContent = text + "?";
      clearTimeout(t);
      t = setTimeout(() => { armed = false; b.classList.remove("arm"); b.textContent = text; }, 6000);
      return;
    }
    clearTimeout(t);
    b.disabled = true; b.textContent = "starting…";
    try {
      const j = await (await fetch("api/manage/restart?agent=" + agent + "&scope=" + scope,
                                   { method: "POST" })).json();
      if (j.error) document.getElementById("msg").textContent = j.error;
    } catch (err) { document.getElementById("msg").textContent = String(err); }
    mgLoad();
  };
  return b;
}
// How the server itself is doing (docs/health.md): one line, the worst of
// its checks, and the cog tinted when one is red -- so a server that is
// slow or keeps dying is seen here, not first by a page that hangs. Asked
// when the cog is opened and at most once a minute with the dashboard's own
// refresh; never on a timer of its own.
let healthAt = 0, healthLast = null;
let mgHarness = null;            // what api/harnesses last said, for the cog's switches
async function healthPeek(now) {
  if (!now && Date.now() - healthAt < 60000) return;
  healthAt = Date.now();
  try { healthLast = await (await fetch("api/health", { cache: "no-store" })).json(); }
  catch (e) { return; }
  cog.classList.toggle("bad", healthLast.state === "red");
  cog.classList.toggle("warn", healthLast.state === "amber");
  if (!mg.hidden) healthDraw();
}
function healthDraw() {
  const h = healthLast;
  let box = document.getElementById("mghealth");
  if (!h || !h.checks) { if (box) box.remove(); return; }
  // After the switches, which are what the cog is opened for: the
  // measurements are a long list, and were the first thing in it.
  if (!box) {
    box = mgEl("div", "ag"); box.id = "mghealth"; box.dataset.agent = "health";
    const foot = mg.querySelector(":scope > .foot");
    if (foot) mg.insertBefore(box, foot); else mg.append(box);
  }
  box.textContent = "";
  box.append(mgEl("h2", "", "Health"));
  const say = (c) => c.what + ": " + c.value + (c.unit ? " " + c.unit : "");
  const line = mgEl("div", "ver hstate " + h.state,
    !h.minutes ? "no measurements yet \\u2014 the first is a minute after a start"
      : h.state === "ok" ? "all within limits" : say(h.worst));
  box.append(line);
  const rows = mgEl("div", "rows");
  for (const c of h.checks) {
    const d = mgEl("div", "h-" + c.state);
    d.append(mgEl("i", "", c.what), mgEl("span", "", c.value + (c.unit ? " " + c.unit : "")));
    rows.append(d);
  }
  const l = h.last || {};
  const extra = [];
  if (l.conv_mb != null) extra.push("conversations in memory: " + l.conv_n + ", from " + l.conv_mb + " MB");
  if (l.tx_mb != null) extra.push("transcripts on disk: " + l.tx_n + ", " + (l.tx_mb / 1000).toFixed(1) + " GB");
  if (l.load != null) extra.push("machine load " + l.load + (l.avail_mb != null ? ", " + Math.round(l.avail_mb / 1000) + " GB free" : ""));
  box.append(rows);
  if (extra.length) box.append(mgEl("div", "names", extra.join(" \\u00b7 ")));
  if (h.routes && h.routes.length)
    box.append(mgEl("div", "names", "most time, last 10 min: " + h.routes.slice(0, 4).map((r) =>
      r[0] + " " + r[1] + "\\u00d7 " + (r[2] / 1000).toFixed(1) + " s (worst " + (r[3] / 1000).toFixed(1)
      + (r[4] != null ? ", working " + (r[4] / 1000).toFixed(1) : "") + ")").join(" \\u00b7 ")));
  if (h.sessions && h.sessions.length)
    box.append(mgEl("div", "names", "largest sessions: " + h.sessions.slice(0, 5).map((s) =>
      "@" + s.name + " " + s.tx_mb + " MB transcript, " + s.rss_mb + " MB agent").join(" \\u00b7 ")));
}
function mgDraw(j) {
  mg.textContent = "";
  const busy = !!(j.job && j.job.running);
  for (const agent of ["claude", "codex"]) {
    const a = j[agent] || { sessions: [] };
    const run = a.sessions.filter((s) => s.running), behind = run.filter((s) => s.behind);
    const box = mgEl("div", "ag");
    box.dataset.agent = agent;
    box.append(mgEl("h2", "", AGENT_NAMES[agent]));
    if (j.pending) {
      box.append(mgEl("div", "ver wait", j.failed ? "could not load \\u2014 retrying" : "loading\\u2026"));
      mg.append(box);
      continue;
    }
    const ver = mgEl("div", "ver");
    ver.append("installed ", mgEl("b", "", a.installed || "not found"),
               " · " + run.length + " running, " + behind.length + " on an older version");
    box.append(ver);
    if (j.failed) box.append(mgEl("div", "names wait", "could not ask again \\u2014 retrying; this is from the last time"));
    if (behind.length) {
      box.append(mgEl("div", "names", "older: " + behind.map((s) =>
        "@" + s.label + (s.version ? " (" + s.version + ")" : "")).join(", ")));
    }
    const btns = mgEl("div", "btns");
    btns.append(mgButton(agent, "behind", "restart the " + behind.length + " on an older version", !behind.length || busy),
                mgButton(agent, "all", "restart all " + run.length, !run.length || busy));
    box.append(btns);
    if (j.job && j.job.agent === agent && (j.job.rows.length || busy)) {
      const rows = mgEl("div", "rows");
      for (const r of j.job.rows) {
        const d = mgEl("div", /^restarted/.test(r.result) ? "did" : "");
        d.append(mgEl("i", "", "@" + r.name), mgEl("span", "", r.result));
        rows.append(d);
      }
      if (busy) rows.append(mgEl("div", "", "restarting…"));
      box.append(rows);
    }
    mg.append(box);
  }
  // The agent programs a new session may be started with (docs/harnesses.md).
  // Claude Code and codex are always offered; the others are switched on
  // here, and are offered once they are and their program is installed. A
  // session there already is keeps working either way.
  if (mgHarness) {
    const hb = mgEl("div", "ag");
    hb.dataset.agent = "harnesses";
    hb.append(mgEl("h2", "", "Harnesses"));
    for (const h of mgHarness) {
      const lab = mgEl("label", "opt"), cb = mgEl("input");
      cb.type = "checkbox"; cb.dataset.harness = h.name; cb.checked = !!h.on; cb.disabled = !!h.fixed;
      cb.onchange = async () => {
        cb.disabled = true;
        try {
          const r = await (await fetch("api/harnesses?name=" + encodeURIComponent(h.name) + "&on=" + (cb.checked ? 1 : 0),
                                       { method: "POST" })).json();
          if (r.error) document.getElementById("msg").textContent = r.error;
        } catch (err) { document.getElementById("msg").textContent = String(err); }
        mgLoad();
      };
      lab.append(cb, " " + h.label);
      // Everything but the two roost was written for is newer here and
      // less tried: said beside its name.
      if (h.beta) lab.append(" ", mgEl("span", "beta", "beta"));
      if (!h.fixed && !h.installed) lab.append(" \\u2014 not installed here");
      hb.append(lab);
      const notes = [];
      if (h.level < 2) notes.push("terminal and messages only for now: no web view of its conversation, and its card does not say what it is doing");
      if (h.billing) notes.push(h.billing);
      // A variant is defined in the config file, not here: said, with the
      // options it starts its harness with.
      if (h.variant_of) notes.unshift("a variant of " + hLabel(h.variant_of) + ", started with: " + h.args + " \\u2014 defined in config.json");
      if ((!h.fixed || h.variant_of) && notes.length) hb.append(mgEl("div", "names", notes.join(" \\u00b7 ")));
    }
    mg.append(hb);
  } else {
    const hb = mgEl("div", "ag");
    hb.dataset.agent = "harnesses";
    hb.append(mgEl("h2", "", "Harnesses"), mgEl("div", "ver wait", "loading\\u2026"));
    mg.append(hb);
  }
  // Not the server's but this browser's: what a session's page keeps ready
  // of the sessions seen lately, for a swipe to one (see the session page,
  // "recent sessions, kept ready"). Here because it costs this device its
  // memory and its link, and this is where roost's switches are.
  const dev = mgEl("div", "ag");
  dev.dataset.agent = "device";
  dev.append(mgEl("h2", "", "This device"));
  const lab = mgEl("label", "opt"), pre = mgEl("input");
  pre.type = "checkbox"; pre.id = "mgpre";
  try { pre.checked = localStorage.getItem("roost.pre") !== "0"; } catch (e) {}
  pre.onchange = () => {
    try {
      if (pre.checked) localStorage.removeItem("roost.pre");
      else {
        localStorage.setItem("roost.pre", "0");
        // And what this tab was keeping; a session's page drops its own.
        for (let i = sessionStorage.length - 1; i >= 0; i--) {
          const k = sessionStorage.key(i);
          if (k && k.startsWith("roost.snap.")) sessionStorage.removeItem(k);
        }
      }
    } catch (e) {}
  };
  lab.append(pre, " keep recent sessions ready for a swipe");
  dev.append(lab, mgEl("div", "names", "the 5 sessions last seen, each for an hour, are loaded behind the one on "
    + "screen and kept up, so a swipe to one shows it at once. Off, nothing is loaded ahead: a swipe opens an "
    + "empty page that then fills in."));
  mg.append(dev);
  const foot = mgEl("div", "foot");
  const again = mgEl("button", "", "check again");
  again.type = "button"; again.id = "mgcheck";
  again.onclick = (e) => { e.stopPropagation(); again.textContent = "checking…"; mgLoad(true); };
  foot.append(again, mgEl("span", "", "only idle sessions are restarted, each on the conversation it is in"));
  mg.append(foot);
  // A restart that has just finished changed what the cards say.
  healthDraw();
  if (!busy && mg.dataset.busy === "1") refresh(true);
  mg.dataset.busy = busy ? "1" : "";
}
cog.onclick = (e) => {
  e.stopPropagation();
  mg.hidden = !mg.hidden;
  cog.classList.toggle("on", !mg.hidden);
  cog.setAttribute("aria-expanded", String(!mg.hidden));
  if (!mg.hidden) { mgDraw(mgLast || { pending: true }); mgLoad(); }
};
mg.addEventListener("click", (e) => e.stopPropagation());

// ---------------------------------------------------------------- picker
// Pick a folder, get a card. Everything on screen is built with textContent:
// these are names off somebody's disk, and the page is the one place where a
// folder called <img onerror> would matter.
const picker = document.getElementById("picker");
const plist = document.getElementById("plist");
const pwhere = document.getElementById("pwhere");
const pname = document.getElementById("pname");
const pgo = document.getElementById("pgo");
const pmsg = document.getElementById("pmsg");
const pq = document.getElementById("pq");
let pTree = null;                // every repository under the root
let pOpen = new Set();           // the folders showing their contents
let pSel = "";                   // the folder the footer acts on
let pSelNode = null;
let pRoot = "";
let pAgent = "claude";           // which agent the button will start
// The configured GitHub sources (repo_sources), and what they hold: null
// until listed. Their repositories already on disk stay in the tree, where
// they are; the GitHub tab offers the rest, to be cloned.
const GH_SOURCES = __GHSRC__;
let pRemote = null;
let pRemoteBy = new Map();       // owner/name, lower-cased -> repository
let pTab = "local";              // "local": the tree; "gh": GitHub
const ptabs = document.getElementById("ptabs");
const pnewrow = document.querySelector(".pnewrow");
ptabs.hidden = !GH_SOURCES.length;

function ptab(which) {
  if (which === pTab) return;
  pTab = which;
  document.getElementById("ptlocal").classList.toggle("on", which === "local");
  document.getElementById("ptgh").classList.toggle("on", which === "gh");
  pnewrow.hidden = which === "gh";
  if (which === "gh" && pNew) pnewmode(false);
  pq.placeholder = which === "gh" ? "search " + GH_SOURCES.join(", ") + " on GitHub"
                                  : "search repositories under the root";
  pSel = ""; pSelNode = null; pname.value = "";
  pact();
  pdraw();
  plist.scrollTop = 0;
}
document.getElementById("ptlocal").onclick = () => ptab("local");
document.getElementById("ptgh").onclick = () => ptab("gh");

function ptag(text, cls) {
  const t = document.createElement("span");
  t.className = "tag " + cls;
  t.textContent = text;
  return t;
}

function pdisk(nodes, into) {
  for (const n of nodes) { if (n.gh) into.add(n.gh); pdisk(n.kids, into); }
  return into;
}

// The GitHub tab: every listed repository not already on disk, newest push
// first within each source. Returns how many were not on disk, for the
// line above the list.
function pgithub(into, term) {
  const disk = pTree ? pdisk(pTree.nodes, new Set()) : new Set();
  const all = ((pRemote && pRemote.repos) || []).filter((r) => !disk.has(r.full.toLowerCase()));
  const hits = all.filter((r) => !term || r.full.toLowerCase().includes(term)
                                 || r.desc.toLowerCase().includes(term));
  for (const r of hits) {
    const row = document.createElement("div");
    const key = "gh:" + r.full;
    row.className = "prow" + (key === pSel ? " sel" : "");
    const n = document.createElement("span");
    n.className = "nm";
    n.textContent = r.full;
    row.appendChild(n);
    if (r.public) row.appendChild(ptag("public", "pub"));
    if (r.archived) row.appendChild(ptag("archived", "arch"));
    const d = document.createElement("span");
    d.className = "desc";
    d.textContent = r.desc;
    row.appendChild(d);
    row.onclick = () => psel({ path: key, name: r.name.replace(/[.]/g, "-"), remote: r });
    into.appendChild(row);
  }
  return all.length;
}

function shortPath(path) {
  if (!pRoot || path === pRoot) return path;
  return path.startsWith(pRoot + "/") ? "." + path.slice(pRoot.length) : path;
}

// The tree the picker shows is the file view's tree with one job: a twisty
// opens a folder, the name chooses it, and every branch leads to a
// repository because the server left out the ones that do not.
function ptree(nodes, depth, into, term) {
  for (const n of nodes) {
    const hit = !term || n.path.toLowerCase().includes(term);
    const kids = document.createElement("div");
    const shown = ptree(n.kids, depth + 1, kids, term);
    if (!hit && !shown) continue;          // nothing here matches
    const row = document.createElement("div");
    row.className = "prow" + (n.path === pSel ? " sel" : "");
    row.style.paddingLeft = (0.45 + depth * 0.85) + "rem";

    const tw = document.createElement("span");
    tw.className = "tw";
    const open = term ? true : pOpen.has(n.path);
    tw.textContent = n.kids.length ? (open ? "\u25be" : "\u25b8") : "\u00b7";
    tw.onclick = (e) => {
      e.stopPropagation();
      if (!n.kids.length) return;
      if (pOpen.has(n.path)) pOpen.delete(n.path); else pOpen.add(n.path);
      pdraw();
    };
    row.appendChild(tw);

    const name = document.createElement("span");
    name.className = "nm";
    name.textContent = n.name;
    row.appendChild(name);

    if (n.repo) {
      const t = document.createElement("span");
      t.className = "tag" + (n.added ? " on" : "");
      t.textContent = n.added ? "has a card" : "repo";
      row.appendChild(t);
      const r = n.gh && pRemoteBy.get(n.gh);
      if (r && r.public) row.appendChild(ptag("public", "pub"));
    }
    row.onclick = () => { psel(n); };
    into.appendChild(row);
    if (open && n.kids.length) into.appendChild(kids);
  }
  return into.childElementCount > 0;
}

// New repository: the selected folder is the parent -- the root when none
// is, and a folder need not be a repository to be one -- and the name field
// names the repository rather than a card for something that exists.
let pNew = false;
const pnew = document.getElementById("pnew");
const ptmpl = document.getElementById("ptmpl");
const ptmpll = document.getElementById("ptmpll");
function pnewmode(on) {
  pNew = on;
  // A repository on GitHub cannot be the parent of a new one.
  if (on && pSelNode && pSelNode.remote) { pSel = ""; pSelNode = null; }
  pdraw();
  pnew.classList.toggle("on", on);
  ptmpll.hidden = !on;
  pname.placeholder = on ? "new repository name" : "card name";
  pname.value = on ? "" : (pSelNode ? pSelNode.name : "");
  pact();
}
pnew.onclick = () => pnewmode(!pNew);
pname.oninput = () => { if (pNew) pact(); };

function pact() {
  const what = hLabel(pAgent);
  if (pNew) {
    const nm = pname.value.trim();
    const where = pSelNode ? pSelNode.name : (pRoot.split("/").pop() || pRoot);
    pgo.disabled = !nm;
    pgo.textContent = nm ? "create " + nm + " in " + where + ", start " + what
                         : "name the new repository";
    return;
  }
  if (!pSelNode) {
    pgo.disabled = true;
    pgo.textContent = pTab === "gh" ? "choose one to clone" : "choose a repository";
    return;
  }
  if (pSelNode.remote) {
    pgo.disabled = false;
    pgo.textContent = "clone " + pSelNode.remote.full + ", start " + what;
    return;
  }
  // "has a card" is about a Claude session in that folder; a codex terminal
  // beside it is an ordinary thing to want, so only Claude Code is refused.
  const taken = pSelNode.added && pAgent === "claude";
  pgo.disabled = taken;
  pgo.textContent = taken ? "already has a Claude Code card"
                          : "start " + what + " in " + pSelNode.name;
}

function psel(n) {
  if (pNew && n.path === pSel) {            // tap again: back to the root
    pSel = ""; pSelNode = null; pact(); pdraw(); return;
  }
  pSel = n.path;
  pSelNode = n;
  if (!pNew) pname.value = n.name;
  pact();
  pdraw();
}

function pagent(which) {
  pAgent = which;
  document.getElementById("pclaude").classList.toggle("on", which === "claude");
  document.getElementById("pcodex").classList.toggle("on", which === "codex");
  document.querySelectorAll("button.pmore").forEach((b) => b.classList.toggle("on", b.dataset.agent === which));
  pact();
}
document.getElementById("pclaude").onclick = () => pagent("claude");
document.getElementById("pcodex").onclick = () => pagent("codex");
// The harnesses switched on besides, after the two: a button each.
function pagentDraw() {
  document.querySelectorAll("button.pmore").forEach((b) => b.remove());
  let after = document.getElementById("pcodex");
  for (const h of HARNESSES) {
    if (h.name === "claude" || h.name === "codex") continue;
    const b = document.createElement("button");
    b.type = "button"; b.className = "pmore"; b.dataset.agent = h.name; b.textContent = h.label;
    b.onclick = () => pagent(h.name);
    after.after(b);
    after = b;
  }
  if (!HARNESSES.some((h) => h.name === pAgent)) pagent("claude");
}
harnessLoad().then((all) => { if (all) mgHarness = all; });   // there for the cog before it is opened

function pdraw() {
  if (!pTree) return;
  const term = pq.value.trim().toLowerCase();
  plist.textContent = "";
  const box = document.createElement("div");
  const empty = (text) => {
    const e = document.createElement("div");
    e.className = "empty";
    e.textContent = text;
    plist.appendChild(e);
  };
  if (pTab === "gh") {
    const left = pgithub(box, term);
    plist.appendChild(box);
    const busy = !pRemote || pRemote.loading;
    if (!box.childElementCount)
      empty(busy ? "listing GitHub\u2026" : term ? "nothing matches"
                 : pRemote.err ? "nothing listed" : "everything is cloned here already");
    pwhere.textContent = "GitHub \u00b7 " + GH_SOURCES.join(", ") + " \u00b7 "
      + (busy ? "listing\u2026" : left + " not cloned here")
      + (pRemote && pRemote.err ? " \u00b7 " + pRemote.err : "");
  } else {
    const any = ptree(pTree.nodes, 0, box, term);
    plist.appendChild(box);
    if (!any) empty(term ? "nothing matches" : "no repositories under the root");
    pwhere.textContent = shortPath(pTree.root) + " \u00b7 "
      + pTree.repos + " repositor" + (pTree.repos === 1 ? "y" : "ies")
      + (pTree.cut ? " (as far as it looked)" : "");
  }
  const sel = plist.querySelector(".prow.sel");
  if (sel && !pq.value) sel.scrollIntoView({ block: "nearest" });
}

async function pload() {
  pmsg.textContent = "looking for repositories\u2026";
  try {
    const r = await fetch("api/repos");
    pTree = await r.json();
    pRoot = pTree.root;
    pOpen = new Set();
    // Open enough to see something: the whole tree when it is small, the
    // first level when it is not.
    const count = (ns) => ns.reduce((n, x) => n + 1 + count(x.kids), 0);
    const all = count(pTree.nodes) <= 40;
    const open = (ns) => ns.forEach((x) => {
      if (x.kids.length) { pOpen.add(x.path); if (all) open(x.kids); }
    });
    open(pTree.nodes);
    pmsg.textContent = "";
    pdraw();
  } catch (e) { pmsg.textContent = "could not read the tree: " + e; }
  premote();
}

// After the tree, never before it: the listing is several calls to GitHub
// and the folders on disk should not wait for them.
async function premote() {
  if (!GH_SOURCES.length || (pRemote && pRemote.loading)) return;
  pRemote = Object.assign({ repos: [], sources: [] }, pRemote || {}, { loading: true });
  pdraw();
  try {
    const r = await fetch("api/remote");
    const j = await r.json();
    pRemote = { repos: j.repos || [], sources: j.sources || [], err: j.err || "" };
  } catch (e) {
    pRemote = { repos: [], sources: (pRemote && pRemote.sources) || [],
                err: "could not list: " + e };
  }
  pRemoteBy = new Map(pRemote.repos.map((r) => [r.full.toLowerCase(), r]));
  pdraw();
}

let pTimer = 0;
pq.oninput = () => { clearTimeout(pTimer); pTimer = setTimeout(pdraw, 120); };

pgo.onclick = async () => {
  if (!pSelNode && !pNew) return;
  pgo.disabled = true;
  const remote = !pNew && pSelNode && pSelNode.remote;
  pmsg.textContent = pNew ? "creating\u2026"
                   : remote ? "cloning " + remote.full + "\u2026" : "starting\u2026";
  try {
    const r = await fetch((remote ? "api/session?clone=" + encodeURIComponent(remote.full)
                                  : "api/session?path="
                                    + encodeURIComponent(pNew ? (pSel || pRoot) : pSel))
                          + "&name=" + encodeURIComponent(pname.value.trim())
                          + "&agent=" + pAgent
                          + (pNew ? "&create=1&template=" + (ptmpl.checked ? 1 : 0) : ""),
                          { method: "POST" });
    const j = await r.json();
    if (j.error) { pmsg.textContent = j.error; pgo.disabled = false; return; }
    picker.hidden = true;
    document.getElementById("msg").textContent = j.name + ": " + j.result;
    refresh();
    setTimeout(refresh, 2500);     // the card turns green a moment later
  } catch (e) { pmsg.textContent = "" + e; pgo.disabled = false; }
};

document.getElementById("new").onclick = () => {
  picker.hidden = false;
  pq.value = "";
  pTab = ""; ptab("local");       // always opens on this machine's tree
  pSel = ""; pSelNode = null;
  pagent(pAgent);
  pnewmode(false);
  pload();
};
document.getElementById("pclose").onclick = () => { picker.hidden = true; };
picker.onclick = (e) => { if (e.target === picker) picker.hidden = true; };
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !picker.hidden) picker.hidden = true;
});

render(INIT);
// Kept up to date on its own: it refreshed only on a tap of the icon, so a
// page left open showed sessions as they were when it was opened. Every
// 15 seconds while it is in view, and at once on coming back to it. Not
// while a card is mid-question ("stop?", "restart?") or busy, nor with the
// folder picker open: the redraw would undo the first tap or the choice.
const AUTO_REFRESH_MS = 15000;
function autoRefresh() {
  if (document.hidden || !picker.hidden || document.querySelector(".arm, .busy")) return;
  refresh(true);
}
setInterval(autoRefresh, AUTO_REFRESH_MS);
document.addEventListener("visibilitychange", () => { if (!document.hidden) autoRefresh(); });
window.addEventListener("pageshow", (e) => { if (e.persisted) autoRefresh(); });
// The icon is the refresh: the whole header used to take the tap, which
// swallowed the links inside it and left no way to tell a tap from a miss.
document.getElementById("home").onclick = () => {
  // Back to the default view: the session list, at the top, up to date.
  document.getElementById("msg").textContent = "";
  window.scrollTo(0, 0);
  refresh();
};
</script>
</body>
</html>
""".replace("__FILESICON__", files_icon(24)) \
   .replace("__BUILDCHIP__", _build_chip()) \
   .replace("__GHSRC__", _js([s.get("org") or s.get("user") or "" for s in REPO_SOURCES]))


LOGS_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<link rel="icon" href="icon.png?s=64" type="image/png">
<link rel="apple-touch-icon" href="icon.png?s=180">
<link rel="manifest" href="manifest.webmanifest">
<meta name="theme-color" content="#0e0e11">
<title>__TITLE__</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; padding: .6rem; background: #0e0e11; color: #d8d8de;
         font: 13px/1.35 ui-monospace, SFMono-Regular, Menlo, monospace; }
  header { display: flex; gap: .5rem; align-items: center; flex-wrap: wrap;
           margin-bottom: .5rem; font-family: system-ui, sans-serif; }
  a, select, button { font: inherit; font-family: system-ui, sans-serif; }
  a { color: #7aa7ff; text-decoration: none; }
  select, button, input { font: inherit; background: #1b1b1f; color: #e8e8ea;
                   border: 1px solid #33333b; border-radius: 999px;
                   padding: .4rem .8rem; -webkit-tap-highlight-color: transparent; }
  button { cursor: pointer; font-weight: 600; font-size: .78rem; }
  button:active { background: #2b2b33; }
  #live { margin-left: auto; font-size: .8rem; color: #7a7a83; }
  pre { margin: 0; white-space: pre-wrap; word-break: break-word;
        background: #000; padding: .6rem; border-radius: 10px;
        border: 1px solid #23232a; min-height: 55vh; }
  /* Sticks to the bottom so it stays reachable while the pane scrolls, and
     sits above the home indicator on a phone. */
  #cmdbar { position: sticky; bottom: 0; display: flex; align-items: center;
            gap: .5rem; margin-top: .5rem;
            padding: .5rem 0 calc(.5rem + env(safe-area-inset-bottom));
            background: #0e0e11; }
  #cmd { flex: 1; min-width: 0; font: inherit;
         font-family: system-ui, sans-serif; background: #1b1b1f;
         color: #e8e8ea; border: 1px solid #33333b; border-radius: 8px;
         padding: .5rem .6rem; }
  #cmd:disabled { opacity: .5; }
  #sent { font-family: system-ui, sans-serif; font-size: .8rem;
          color: #7a7a83; min-width: 3.5rem; }
</style>
</head>
<body>
<header>
  __HOMELINK__
  <select id="sess">__OPTIONS__</select>
  <select id="lines">
    <option value="60">60 lines</option>
    <option value="200" selected>200 lines</option>
    <option value="1000">1000 lines</option>
  </select>
  <button id="pause" type="button">pause</button>
  <a id="hist" href="">history</a>
  <span id="live">live</span>
</header>
<pre id="out">loading…</pre>
<form id="cmdbar" autocomplete="off">
  <input id="cmd" type="text" placeholder="type a command, Enter to send"
         autocapitalize="off" autocorrect="off" spellcheck="false">
  <span id="sent"></span>
</form>
<script>
// Mostly read-only: this polls capture-pane and renders it. The one exception
// is the command bar below, which types into the selected session — so this
// page CAN disturb a run, unlike every earlier version of it.
const out = document.getElementById("out");
const HIST = __HIST__;
const sess = document.getElementById("sess");
const lines = document.getElementById("lines");
const pause = document.getElementById("pause");
const live = document.getElementById("live");
let timer = null, paused = false, atBottom = true;

window.addEventListener("scroll", () => {
  atBottom = (window.innerHeight + window.scrollY) >= document.body.offsetHeight - 40;
});

async function tick() {
  if (paused) return;
  try {
    const r = await fetch("api/pane?name=" + encodeURIComponent(sess.value)
                          + "&lines=" + lines.value);
    const j = await r.json();
    out.innerHTML = j.html;
    live.textContent = "live · " + new Date().toLocaleTimeString();
    // Follow the tail unless the reader has scrolled up to look at something.
    if (atBottom) window.scrollTo(0, document.body.scrollHeight);
  } catch (e) {
    live.textContent = "disconnected";
  }
}
function restart() {
  if (timer) clearInterval(timer);
  tick();
  timer = setInterval(tick, 2000);
  const u = new URL(window.location);
  u.searchParams.set("name", sess.value);
  history.replaceState(null, "", u);
}
const cmdbar = document.getElementById("cmdbar");
const cmd = document.getElementById("cmd");
const sentmsg = document.getElementById("sent");
cmdbar.onsubmit = async (e) => {
  e.preventDefault();                       // Enter submits; never navigate
  const text = cmd.value;
  if (!text.trim()) return;
  cmd.disabled = true;
  try {
    const r = await fetch("api/type?name=" + encodeURIComponent(sess.value), {
      method: "POST",
      body: JSON.stringify({text: text}),
    });
    const j = await r.json();
    // Clear only on success, so a rejected line is not silently lost from
    // the box with nothing to retry from.
    if (j.result) { cmd.value = ""; sentmsg.textContent = "sent"; }
    else { sentmsg.textContent = j.error || "failed"; }
  } catch (err) {
    sentmsg.textContent = "failed";
  }
  cmd.disabled = false;
  cmd.focus();
  setTimeout(() => { sentmsg.textContent = ""; }, 2500);
  tick();                                   // show the echo without waiting
};

// The transcript for whichever session is showing. A codex pane has none
// here — it keeps its own, reachable from the terminals list — so the link
// disappears rather than going nowhere.
const histLink = document.getElementById("hist");
function syncHist() {
  const f = HIST[sess.value];
  histLink.style.display = f ? "" : "none";
  if (f) histLink.href = "codex?file=" + encodeURIComponent(f);
}
sess.onchange = () => { syncHist(); restart(); };
lines.onchange = restart;

syncHist();
restart();
</script>
</body>
</html>
""".replace("__HOMELINK__", home_link(18))

# Hovering an entry in a web view says when it was written, and how long
# ago -- worked out at the moment of the hover, so an open page never shows
# a stale "3 minutes ago". One copy, put into both pages that show entries.
STAMP_JS = """
function stampAgo(t) {
  const s = Math.max(0, (Date.now() - t.getTime()) / 1000);
  const n = (v, u) => v + " " + u + (v === 1 ? "" : "s") + " ago";
  if (s < 60) return "just now";
  if (s < 3600) return n(Math.floor(s / 60), "minute");
  if (s < 86400) return n(Math.floor(s / 3600), "hour");
  return n(Math.floor(s / 86400), "day");
}
function stampHover(root) {
  root.addEventListener("mouseover", (e) => {
    const d = e.target.closest && e.target.closest("details.e[data-ts]");
    if (!d) return;
    const t = new Date(d.dataset.ts);
    if (isNaN(t.getTime())) return;
    const today = t.toDateString() === new Date().toDateString();
    const when = t.toLocaleString([], today
      ? { hour: "2-digit", minute: "2-digit" }
      : { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
    d.title = when + " (" + stampAgo(t) + ")";
  });
}
"""

CODEX_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<link rel="icon" href="icon.png?s=64" type="image/png">
<link rel="apple-touch-icon" href="icon.png?s=180">
<link rel="manifest" href="manifest.webmanifest">
<meta name="theme-color" content="#0e0e11">
<title>codex — session</title>
__KATEX__
<style>
__INTER__
__SCROLLCSS__
  /* Claude's own dark palette, read off the app's stylesheet rather than
     eyeballed: gray-850 is the page, gray-800 the raised surface a person's
     turn sits on, gray-50 the text. The web font is theirs and not ours to
     serve, so this is the fallback chain their token names. */
  :root {
    --c-bg: #151515; --c-raised: #20201f; --c-deep: #0b0b0b;
    --c-text: #f0efec; --c-muted: #898781;
    --c-line: rgba(255,255,255,.10); --c-line-strong: rgba(255,255,255,.20);
    --c-accent: #63a8ee; --c-clay: #d97757;
    --c-font: system-ui, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    --c-mono: ui-monospace, SFMono-Regular, Menlo, monospace;
    /* The same face the document viewer reads in: Inter below regular
       weight, which holds its colour on a dark screen where the UI sans at
       UI weight shouts. A conversation is the part you sit and read. */
    --c-read: Inter, system-ui, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    --c-read-ink: #e0ddd7;
  }
  :root { color-scheme: dark; }
  body { margin: 0; padding: .6rem; background: var(--c-bg); color: var(--c-text);
         font: 14px/1.45 system-ui, sans-serif; }
  header { display: flex; gap: .5rem; align-items: center; flex-wrap: wrap;
           margin-bottom: .6rem; position: sticky; top: 0; background: var(--c-bg);
           padding: .3rem 0; z-index: 5; }
  a { color: #7aa7ff; text-decoration: none; }
  select, button, input { font: inherit; background: #1b1b1f; color: #e8e8ea;
                   border: 1px solid #33333b; border-radius: 999px;
                   padding: .4rem .8rem; max-width: 62vw;
                   -webkit-tap-highlight-color: transparent; }
  button { cursor: pointer; font-weight: 600; font-size: .78rem; }
  button:active { background: #2b2b33; }
  #meta { margin-left: auto; font-size: .78rem; color: #7a7a83; }
  .e { border-radius: 10px; margin: .4rem 0; border: 1px solid #23232a;
       background: #141419; overflow: hidden; }
  .e > summary { list-style: none; cursor: pointer; padding: .45rem .6rem;
       display: flex; gap: .5rem; align-items: baseline; }
  .e > summary::-webkit-details-marker { display: none; }
  .e > summary::before { content: "▸"; color: #6a6a75; flex: none; }
  .e[open] > summary::before { content: "▾"; }
  .who { font-size: .66rem; text-transform: uppercase; letter-spacing: .06em;
         color: #8a8a95; flex: none; }
  .head { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis;
          white-space: nowrap; color: #b8b8c2;
          font: 12px/1.3 ui-monospace, SFMono-Regular, Menlo, monospace; }
  .size { flex: none; font-size: .66rem; color: #6a6a75; }
  .e[open] .head { display: none; }
  .e pre { margin: 0; padding: 0 .65rem .55rem; white-space: pre-wrap;
           word-break: break-word;
           font: 12.5px/1.4 ui-monospace, SFMono-Regular, Menlo, monospace; }
  #alllab { font-family: system-ui, sans-serif; font-size: .8rem;
            color: #9a9aa4; display: flex; align-items: center; gap: .3rem; }
  .filehdr { margin: .9rem 0 .3rem; padding: .25rem .5rem; border-radius: 6px;
             background: #1b1b1f; border: 1px solid #33333b; color: #9a9aa4;
             font: 11.5px/1.3 ui-monospace, SFMono-Regular, Menlo, monospace; }
  /* Machinery is hidden until asked for. In a real session that is 2452 of
     2823 entries -- the transcript is unreadable with them in. */
  #out:not(.noise) .e[data-k="tool"],
  #out:not(.noise) .e[data-k="out"],
  #out:not(.noise) .e[data-k="env"],
  #out:not(.noise) .e[data-k="think"] { display: none; }
  /* Reading view, the default: no summary line, no disclosure arrow, no
     border and no rounding -- plain blocks of text butted together, each
     keeping a background colour so you can still see where a turn starts.
     Assistant text sits on the page's own black. "detailed" restores the
     transcript chrome. */
  #out:not(.detailed) .e > summary { display: none; }
  #out:not(.detailed) .e { border: 0; border-radius: 0; margin: 0; }
  #out:not(.detailed) .e .md { padding: .1rem .6rem .5rem; }
  #out:not(.detailed) .e pre { padding: .5rem .7rem;
      /* Prose, not console: the monospace grid is for the terminal, and
         this is the part you sit and read. */
      font: .95rem/1.68 var(--c-read); font-weight: 350;
      color: var(--c-read-ink); }
  #out:not(.detailed) .asst { background: var(--c-bg); }
  #out:not(.detailed) .asst pre, #out:not(.detailed) .asst .md { color: var(--c-text); }
  /* A person's turn as a bubble against the right edge, the way the web
     conversation reads: the band across the full width made every question
     look like a section heading. Text inside stays left-aligned — only the
     box moves. */
  /* Clear air on both sides: in a wall of assistant prose the bubble has
     to announce itself as the moment someone spoke. */
  #out:not(.detailed) .user { background: none; margin: 1.45rem 0; }
  #out:not(.detailed) .user .md,
  #out:not(.detailed) .user pre { background: var(--c-raised);
      color: var(--c-text); border-radius: 16px; padding: .5rem .85rem;
      width: fit-content; max-width: 85%; margin-left: auto; }
  #out:not(.detailed) .asst { margin-bottom: .3rem; }
  .hidden { display: none !important; }
  #noiselab, #noiselab2, #noiselab3 { font-size: .72rem; color: #9a9aa6; display: flex;
              align-items: center; gap: .3rem; }
  #noiselab input, #noiselab2 input, #noiselab3 input { margin: 0; }
  .e[data-ess="1"] > summary .who { color: #d8b45a; }
  /* Rendered markdown. The table scrolls inside its own box: a wide table
     must not make the whole page scroll sideways on a phone. */
  .e .md { padding: .1rem .7rem .55rem; color: var(--c-read-ink);
           font: .95rem/1.68 var(--c-read); font-weight: 350;
           -webkit-font-smoothing: antialiased;
           -moz-osx-font-smoothing: grayscale; }
  /* One step up from the text, not three. */
  .e .md strong, .e .md b { font-weight: 600; color: #f0eeea; }
  .e .md h1, .e .md h2, .e .md h3, .e .md h4 {
      font-weight: 600; color: #f0eeea; }
  .e .md > :first-child { margin-top: 0; }
  .e .md > :last-child { margin-bottom: 0; }
  .e .md p, .e .md ul, .e .md ol, .e .md blockquote { margin: .45rem 0; }
  .e .md h1, .e .md h2, .e .md h3, .e .md h4, .e .md h5, .e .md h6 {
      margin: .6rem 0 .3rem; font-size: 1.02em; font-weight: 700; }
  .e .md ul, .e .md ol { padding-left: 1.2rem; }
  .e .md li { margin: .15rem 0; }
  /* Centred in the column, as the document viewer has them: only as wide as
     it needs, up to the column, and scrolling in its own box beyond that. */
  .e .md table { border-collapse: collapse; margin: .5rem auto; font-size: .93em;
                 display: block; width: max-content; max-width: 100%; overflow-x: auto; }
  .e .md th, .e .md td { border: 1px solid var(--c-line-strong); padding: .3rem .55rem;
                         text-align: left; vertical-align: top; }
  .e .md th { background: rgba(255,255,255,.06); font-weight: 600; }
  .e .md code { background: rgba(255,255,255,.08); border-radius: 4px;
                padding: .05rem .3rem; font: .855em/1.4 var(--c-mono); }
  .e .md pre.code { background: var(--c-deep); border: 1px solid var(--c-line);
                    border-radius: 8px; margin: .55rem 0; padding: .5rem .6rem;
                    overflow-x: auto; white-space: pre;
                    font: 13px/1.5 var(--c-mono); }
  .e .md blockquote { border-left: 2px solid var(--c-line-strong);
                      padding-left: .7rem; color: var(--c-muted); }
  .math, .imath { font: 13px/1.5 var(--c-mono); }
  span.math { display: block; }
  /* Only as wide as the formula. A full-width band for a six-character
     inequality reads as a section break rather than as one line of maths;
     fit-content sizes the box to what is in it, and the cap plus the scroll
     handle a formula wider than the column. */
  .math { display: block; width: fit-content; max-width: 100%;
          white-space: pre-wrap; overflow-x: auto;
          background: var(--c-deep); border: 1px solid var(--c-line);
          border-radius: 8px; margin: .55rem 0; padding: .5rem .6rem; }
  /* KaTeX centres display maths. In a document of left-aligned prose that
     leaves each formula stranded in the middle of a wide line, disconnected
     from the sentence that introduces it, so it is set flush left like
     everything else. The outer .math box keeps the horizontal scroll for a
     formula wider than the column. */
  .math .katex-display,
  .math .katex-display > .katex { text-align: left; }
  .math .katex-display { margin: 0; }
  /* Source shown because the typesetter never arrived, not because the
     document meant it that way. */
  .noks { border-color: var(--c-clay) !important; opacity: .85; }
  .e .md a { color: var(--c-accent); }
  .e .md a.fileref::after { content: " \\2197"; font-size: .85em; opacity: .7; }
  /* Not in a cell, as in the document viewer: there it let a table split a
     column's words a letter at a time. */
  .e .md, .e .md p, .e .md li { overflow-wrap: anywhere; }
  .e .md td, .e .md th { overflow-wrap: normal; }
  .e .md a .u { color: var(--c-muted); font-size: .84em; overflow-wrap: anywhere; }
  /* Where codex cut the thread. Its own "Conversation recap" is drawn by
     the TUI and never written to the rollout, so the words cannot be shown
     -- but the seam can, and a jump in the conversation then has a reason. */
  .e.mark { display: flex; align-items: center; gap: .6rem; border: 0;
            margin: .9rem 0; padding: 0; background: none;
            color: var(--c-muted); font-size: .72rem; letter-spacing: .04em;
            text-transform: uppercase; }
  .e.mark::before, .e.mark::after { content: ""; flex: 1 1 auto;
            border-top: 1px solid var(--c-line); }

  /* A link whose address is on the hover rather than on the page says so
     with a dotted underline; the button beside it copies the address. */
  a.named { text-decoration: none; border-bottom: 1px dotted currentColor; }
  .linkhost { opacity: .6; font-size: .85em; }

  /* Copy the link, because selecting a URL that wraps over three lines with a
     thumb is not a thing anybody manages. Click copies the address; hold
     shift and it copies the path or URL as written instead. */
  .cp { font: inherit; font-size: .8em; line-height: 1; cursor: pointer;
        vertical-align: baseline; margin-left: .25em; padding: .1em .3em;
        color: var(--c-muted); background: none;
        border: 1px solid var(--c-line); border-radius: 5px;
        -webkit-tap-highlight-color: transparent; }
  .cp:hover { color: var(--c-text); border-color: var(--c-line-strong); }
  .cp.done { color: #89d185; border-color: #89d185; }

  /* A partial path keeps the shape it was written in, with what it resolves
     to on the line below, so the link is checkable at a glance. */
  .e .md a.pathref .u { display: block; }
  .e .md a.gh { display: block; color: var(--c-accent); font-size: .84em;
             word-break: break-all; opacity: .85; }
  .ghn { color: var(--c-muted); }
  /* A fence full of artefact URLs should wrap and be tappable, not scroll
     off the side of a phone. */
  .e .md pre.code:has(a) { white-space: pre-wrap; word-break: break-all; }
  .e .md pre.code a .u { color: var(--c-accent); font-size: 1em; }
  .e .md a:hover .u { color: var(--c-accent); }
  .e .md hr { border: 0; border-top: 1px solid var(--c-line); margin: .7rem 0; }
  .user { background: #16233a; border-color: #2c4670; }
  .asst { background: #14211a; border-color: #2a4a35; }
  .tool { background: #201a12; border-color: #4a3a22; }
  .out  { background: #101014; border-color: #26262e; color: #b6b6c0; }
  /* Sticky, so it stays reachable while the transcript scrolls under it. */
  #cbar { position: sticky; bottom: 0; display: flex; align-items: center;
          gap: .45rem; padding: .5rem 0; background: var(--c-bg); }
  #cbar input { flex: 1; min-width: 0; max-width: none; border-radius: 10px;
                font: 13px ui-monospace, SFMono-Regular, Menlo, monospace; }
  #cbar input:disabled { opacity: .45; }
  #csent { font-size: .72rem; color: #7a7a83; flex: none; }
</style>
</head>
<body>
<header>
  __HOMELINK__
  <select id="file">__OPTIONS__</select>
  <select id="items">
    <option value="60">last 60</option>
    <option value="200">last 200</option>
    <option value="100000" selected>everything</option>
  </select>
  <button id="pause" type="button">pause</button>
  <button id="expand" type="button">expand all</button>
  <button id="essential" type="button">essential</button>
  <button id="collapse" type="button">collapse all</button>
  <label id="noiselab"><input type="checkbox" id="detailed"> detailed</label>
  <label id="noiselab2"><input type="checkbox" id="noise"> tool calls</label>
  <label id="noiselab3"><input type="checkbox" id="mdbox" checked> render as .md</label>
  <a id="term" href="">terminal</a>
  <label id="alllab"><input type="checkbox" id="all"> all .json in folder</label>
  <span id="meta"></span>
</header>
<div id="out">loading…</div>
<form id="cbar" autocomplete="off">
  <input id="cin" type="text" placeholder="loading…" disabled
         autocapitalize="off" autocorrect="off" spellcheck="false">
  <span id="csent"></span>
</form>
<script>
// Reads codex's own rollout file, not a terminal. The whole session is there,
// so "everything" really is everything — no scrollback limit to run past.


__COPYJS__

const out = document.getElementById("out");
const TERMOF = __TERMOF__;
const file = document.getElementById("file");
const items = document.getElementById("items");
const pause = document.getElementById("pause");
const meta = document.getElementById("meta");
const all = document.getElementById("all");
let timer = null, paused = false, atBottom = true;

window.addEventListener("scroll", () => {
  atBottom = (window.innerHeight + window.scrollY) >= document.body.offsetHeight - 60;
});

async function tick() {
  if (paused) return;
  try {
    const r = await fetch("api/codex?file=" + encodeURIComponent(file.value)
                          + "&items=" + items.value
                          + (all.checked ? "&all=1" : "")
                          + "&md=" + (mdBox.checked ? "1" : "0"));
    const j = await r.json();
    if (j.error) { meta.textContent = j.error; return; }
    // Remember which entries the reader had opened, so a refresh doesn't
    // close them; entries are keyed by position in the list.
    const wasOpen = new Set();
    out.querySelectorAll("details.e").forEach((d, i) => { if (d.open) wasOpen.add(i); });
    const hadContent = out.children.length > 0;
    out.innerHTML = j.html;
    if (hadContent) {
      out.querySelectorAll("details.e").forEach((d, i) => {
        if (wasOpen.has(i)) d.open = true;
      });
    }
    typeset(out);
    applyDetailed();
    if (expandAll) applyExpand();
    setTarget(j.target || "");
    meta.textContent = j.total + " items"
                     + (j.files > 1 ? " · " + j.files + " files" : "")
                     + " · " + new Date().toLocaleTimeString();
    if (atBottom) window.scrollTo(0, document.body.scrollHeight);
  } catch (e) {
    meta.textContent = "disconnected";
  }
}
function restart() {
  if (timer) clearInterval(timer);
  tick();
  timer = setInterval(tick, 5000);
  const u = new URL(window.location);
  u.searchParams.set("file", file.value);
  history.replaceState(null, "", u);
}
// The live pane behind this transcript, when it has one.
const termLink = document.getElementById("term");
function syncTerm() {
  const n = TERMOF[file.value];
  termLink.style.display = n ? "" : "none";
  if (n) termLink.href = "logs?name=" + encodeURIComponent(n);
}
file.onchange = () => { syncTerm(); restart(); };
syncTerm();
items.onchange = restart;

// Typing needs a live session behind the file. The server finds one by
// matching this rollout's cwd against a pane running codex; when the run has
// ended the box stays disabled, because the transcript is then just history.
// Sends through /api/type — the same endpoint the /logs command bar uses.
const cin = document.getElementById("cin");
const csent = document.getElementById("csent");
// null, not "": the first update is usually "" (no live session), and an
// early return on an unchanged value would then never replace the initial
// "loading…" placeholder — the box would sit there looking broken.
let target = null;
function setTarget(t) {
  if (t === target) return;
  target = t;
  cin.disabled = !t;
  cin.placeholder = t ? ("send to " + t + " · Enter") : "no live codex session for this transcript";
  if (!t) csent.textContent = "";
}
document.getElementById("cbar").onsubmit = async (e) => {
  e.preventDefault();
  const text = cin.value;
  if (!text.trim() || !target) return;
  cin.disabled = true;
  try {
    const r = await fetch("api/type?name=" + encodeURIComponent(target), {
      method: "POST",
      body: JSON.stringify({text: text}),
    });
    const j = await r.json();
    // Clear only on success, so a rejected line isn't lost from the box.
    if (j.result) { cin.value = ""; csent.textContent = "sent"; }
    else { csent.textContent = j.error || "failed"; }
  } catch (err) {
    csent.textContent = "failed";
  }
  cin.disabled = false;
  cin.focus();
  setTimeout(tick, 900);   // codex takes a moment to append to the rollout
};
all.onchange = restart;
pause.onclick = () => {
  paused = !paused;
  pause.textContent = paused ? "resume" : "pause";
  if (!paused) tick();
};

// Expand-all is sticky across refreshes: a poll every 5s would otherwise slam
// shut whatever you had just opened to read.
const expand = document.getElementById("expand");
const collapse = document.getElementById("collapse");
// "all" is sticky across the 5s refresh; without it the poll would undo
// whatever you just did.
// null = as rendered · true/false = everything · "ess" = only the thread:
// the questions, and the message that ends each turn.
__STAMPJS__
stampHover(out);
let expandAll = null;
function applyExpand() {
  if (expandAll === null) return;
  out.querySelectorAll("details.e").forEach((d) => {
    d.open = expandAll === "ess" ? d.dataset.ess === "1" : expandAll;
  });
}
expand.onclick = () => { expandAll = true; applyExpand(); };
document.getElementById("essential").onclick = () => {
  expandAll = "ess"; applyExpand();
};
collapse.onclick = () => {
  expandAll = false;
  // Collapse everything, conversation included — that is what "all" means.
  applyExpand();
};

// Tool calls, their output and codex's environment blob: off unless asked
// for, remembered per browser. Shared with the terminal page's history tab,
// which is the same transcript under different chrome.
const noiseBox = document.getElementById("noise");
try { noiseBox.checked = localStorage.getItem("roost.noise") === "1"; }
catch (e) { /* private mode */ }
function applyNoise() {
  out.classList.toggle("noise", noiseBox.checked);
  try { localStorage.setItem("roost.noise", noiseBox.checked ? "1" : "0"); }
  catch (e) { /* not fatal */ }
}
noiseBox.onchange = applyNoise;
applyNoise();

// Reading view by default: entries opened so the text shows, summary hidden
// by CSS. Re-run after each refresh, which replaces the elements.
const detBox = document.getElementById("detailed");
try { detBox.checked = localStorage.getItem("roost.detailed") === "1"; }
catch (e) { /* private mode */ }
function applyDetailed() {
  out.classList.toggle("detailed", detBox.checked);
  if (!detBox.checked)
    out.querySelectorAll("details.e").forEach((d) => { d.open = true; });
  for (const id of ["expand", "essential", "collapse"])
    document.getElementById(id).classList.toggle("hidden", !detBox.checked);
  try { localStorage.setItem("roost.detailed", detBox.checked ? "1" : "0"); }
  catch (e) { /* not fatal */ }
}
detBox.onchange = applyDetailed;

const mdBox = document.getElementById("mdbox");
try {
  const v = localStorage.getItem("roost.md");
  if (v !== null) mdBox.checked = v === "1";
} catch (e) { /* private mode */ }
mdBox.onchange = () => {                 // rendered server-side: refetch
  try { localStorage.setItem("roost.md", mdBox.checked ? "1" : "0"); }
  catch (e) { /* not fatal */ }
  restart();
};
applyDetailed();
restart();
</script>
</body>
</html>
""".replace("__KATEX__", KATEX_TAGS).replace("__INTER__", INTER_CSS).replace("__HOMELINK__", home_link(18)) \
     .replace("__STAMPJS__", STAMP_JS) \
     .replace("__SCROLLCSS__", SCROLL_CSS).replace("__COPYJS__", COPY_JS)

TERMS_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<link rel="icon" href="icon.png?s=64" type="image/png">
<link rel="apple-touch-icon" href="icon.png?s=180">
<link rel="manifest" href="manifest.webmanifest">
<meta name="theme-color" content="#0e0e11">
<title>terminals</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; padding: .8rem; background: #0e0e11; color: #d8d8de;
         font: 15px/1.45 system-ui, sans-serif; }
  a { color: #7aa7ff; text-decoration: none; font-weight: 650; font-size: 1.05rem; }
  ul { list-style: none; padding: 0; margin: .6rem 0 0; }
  li { border: 1px solid #23232a; background: #141419; border-radius: 12px;
       padding: .7rem .8rem; margin: .5rem 0; }
  .s { font-size: .72rem; color: #8a8a95; margin-left: .4rem; }
  .c { font: 11.5px/1.35 ui-monospace, SFMono-Regular, Menlo, monospace;
       color: #7a7a83; margin-top: .35rem; word-break: break-all; }
  p { color: #7a7a83; font-size: .8rem; }
</style></head><body>
__HOMELINK__
<ul>__ROWS__</ul>
<p>Writable terminals, tailnet-only. Define one with
<code>scripts/term.sh &lt;name&gt; '&lt;command&gt;'</code>.</p>
</body></html>
""".replace("__HOMELINK__", home_link(18))

# The terminal itself is ttyd's page and has no chrome — once you are in it
# there is no way back to the dashboard. Wrapping it in an iframe under a slim
# header keeps a "back" link on screen; same origin and port, so the websocket
# is unaffected.
# The /rc experience for codex: connect and the conversation is already
# there. ttyd alone gives a bare terminal — dtach keeps no scrollback and
# codex does not replay on reconnect — so the transcript is rendered above the
# terminal from codex's own rollout file, and the terminal sits underneath for
# typing. Same origin and port, so the websocket is unaffected.
TERMWRAP_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<link rel="icon" href="icon.png?s=64" type="image/png">
<link rel="apple-touch-icon" href="icon.png?s=180">
<link rel="manifest" href="manifest.webmanifest">
<meta name="theme-color" content="#0e0e11">
<title>__NAME__</title>
__KATEX__
<style>
__INTER__
__SCROLLCSS__
  /* Claude's own dark palette, read off the app's stylesheet rather than
     eyeballed: gray-850 is the page, gray-800 the raised surface a person's
     turn sits on, gray-50 the text. The web font is theirs and not ours to
     serve, so this is the fallback chain their token names. */
  :root {
    --c-bg: #151515; --c-raised: #20201f; --c-deep: #0b0b0b;
    --c-text: #f0efec; --c-muted: #898781;
    --c-line: rgba(255,255,255,.10); --c-line-strong: rgba(255,255,255,.20);
    --c-accent: #63a8ee; --c-clay: #d97757;
    --c-font: system-ui, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    --c-mono: ui-monospace, SFMono-Regular, Menlo, monospace;
    /* The same face the document viewer reads in: Inter below regular
       weight, which holds its colour on a dark screen where the UI sans at
       UI weight shouts. A conversation is the part you sit and read. */
    --c-read: Inter, system-ui, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    --c-read-ink: #e0ddd7;
  }
  :root { color-scheme: dark; }
  html, body { height: 100%; margin: 0; background: var(--c-bg); color: var(--c-text);
               font: 14px/1.45 system-ui, sans-serif; }
  /* Chrome on Android reloads a page when a drag down at its top has
     nothing left to scroll. In a terminal that is never wanted, and with a
     program owning the screen it is every thumb-down: the reload looked
     like the terminal refreshing itself instead of scrolling back. */
  html, body { overscroll-behavior: none; }
  body { display: flex; flex-direction: column; }
  header { flex: none; display: flex; align-items: center; gap: .5rem .7rem;
           flex-wrap: wrap; padding: .45rem .7rem;
           border-bottom: 1px solid #23232a; }
  a { color: #7aa7ff; text-decoration: none; font-weight: 600; }
  .n { font-weight: 700; }
  .r { margin-left: auto; font-size: .72rem; color: #7a7a83; }
  /* Shown only while the link to the server is down, so a restart reads as
     a blip rather than a dead terminal. */
  #link { font-size: .72rem; font-weight: 600; color: #f0d99a;
          background: #3a3116; border: 1px solid #7a6320;
          border-radius: 999px; padding: .1rem .5rem; }
  button { font: inherit; font-size: .72rem; font-weight: 600; cursor: pointer;
           background: #1b1b1f; color: #e8e8ea; border: 1px solid #33333b;
           border-radius: 999px; padding: .3rem .7rem; }
  /* Tabs, not a split: on a phone two panes at once left neither one usable.
     Both fill the page and only one is shown at a time. */
  #hist { flex: 1 1 auto; overflow-y: auto; padding: .5rem .6rem;
          overscroll-behavior: contain;
          transition: transform .3s cubic-bezier(.2,.85,.25,1); }
  #hist.roost-pull { transition: none; }      /* follow the finger, no easing */
  /* A sweep across it is the page's to follow (the next session comes in
     beside it); up and down stays the browser's scroll. Something inside
     that scrolls sideways is its own scroller, and keeps its own. */
  #hist { touch-action: pan-y pinch-zoom; }
  /* While it is off to one side the page must not grow to hold it: a phone
     then zooms out to fit, and everything shrinks under the finger. */
  html.sw-on, html.sw-on body { overflow-x: clip; }
  #hist.sw-drag, #swpane.sw-drag { transition: none; }
  #hist.sw-anim, #swpane.sw-anim { transition: transform .18s ease-out; }
  /* The session a sweep is bringing in, beside the conversation and moving
     with it: the same box, so what is drawn in it sits where the page that
     opens next will draw it. Its rules are the conversation's own --
     :is(#hist,#swpane) below. */
  #swpane { position: fixed; left: 0; width: 100%; box-sizing: border-box;
            overflow: hidden; padding: .5rem .6rem; background: var(--c-bg);
            display: none; z-index: 2; will-change: transform;
            box-shadow: 0 0 0 1px var(--c-line); }     /* where one ends and the other begins */
  #swpane.on { display: block; }
  #swpane .swwait { display: block; padding: 1.2rem .4rem; color: var(--c-muted); font-style: normal; }
  /* The message box under the transcript. A flex item rather than fixed,
     so the transcript above it stops where it starts; --kb lifts it over a
     phone keyboard that covers the page without resizing it. */
  #say { flex: none; border-top: 1px solid var(--c-line); background: var(--c-bg);
         padding: .45rem .6rem calc(.45rem + env(safe-area-inset-bottom));
         margin-bottom: var(--kb, 0px); }
  /* One height for the empty box and the buttons beside it: a line of the
     box's text, its padding and its border. The box grows from there as
     lines are added; the buttons keep it, sitting at the bottom. Scales with
     the text-size setting, as both do. */
  #say { --sayh: calc(15px * var(--fs, 1) * 1.4 + 1rem + 2px); }
  #say > * { max-width: 46rem; margin-inline: auto; }
  body.mid #say > * { max-width: 64rem; }
  body.wide #say > * { max-width: none; }
  .sayrow { display: flex; gap: .45rem; align-items: flex-end; }
  #saytext { flex: 1 1 auto; min-width: 0; max-height: 40vh; resize: none;
             min-height: var(--sayh);
             box-sizing: border-box;   /* so scrollHeight + border is the height */
             font: calc(15px * var(--fs, 1))/1.4 var(--c-font); color: var(--c-text);
             background: var(--c-raised); border: 1px solid var(--c-line-strong);
             border-radius: 10px; padding: .5rem .65rem; }
  #saytext:focus { outline: none; border-color: var(--c-accent); }
  /* One line of hint, cut rather than wrapped: the empty box is one line. */
  #saytext:placeholder-shown { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
  #saysend, #sayattach, #saypaste { flex: none; height: var(--sayh); box-sizing: border-box;
                                    padding: 0 .8rem; border-radius: 10px; font-size: .85rem;
                                    display: inline-flex; align-items: center;
                                    justify-content: center; }
  #sayattach, #saypaste { gap: .25rem; padding: 0 .6rem; }
  #saypaste[hidden] { display: none; }
  #sayattach.has { color: var(--c-accent); border-color: var(--c-accent); }
  #saysend { background: var(--c-accent); color: #0b1a2a; border: 0; }
  #saysend:disabled { opacity: .45; cursor: default; }
  #sayimgs { display: flex; flex-wrap: wrap; gap: .4rem; }
  #sayimgs:empty { display: none; }
  #sayimgs .chip { position: relative; margin-bottom: .45rem; }
  #sayimgs img { height: 56px; border-radius: 6px; display: block;
                 border: 1px solid var(--c-line-strong); }
  #sayimgs .fname { display: block; max-width: 14rem; padding: .45rem .7rem;
                    border-radius: 6px; border: 1px solid var(--c-line-strong);
                    font-size: .8rem; overflow: hidden; text-overflow: ellipsis;
                    white-space: nowrap; }
  #sayimgs .chip button { position: absolute; top: -6px; right: -6px; padding: 0 .35rem;
                          border-radius: 999px; font-size: .75rem; line-height: 1.3; }
  #cog { display: inline-flex; align-items: center; justify-content: center;
         padding: .3rem .45rem; }
  #cog.on { color: var(--c-accent); border-color: var(--c-accent); }
  #modes:not(.gone) { display: flex; gap: .3rem; flex: none; }
  #modes button { padding: .3rem .4rem; line-height: 0; }
  #modes svg { display: block; }
  #modes button.on { color: var(--c-accent); border-color: var(--c-accent); }
  /* Narrower than the reader column all three widths are the same, and the
     buttons would only push the bar onto another line. */
  @media (max-width: 48rem) { #modes { display: none !important; } }
  #opts { display: inline-flex; flex-wrap: wrap; align-items: center; gap: .3rem .8rem; }
  /* The conversation's text is in rem, so the root size scales all of it --
     headings, code, tables -- and the reading column grows with it. */
  html { font-size: calc(16px * var(--fs, 1)); }
  #fsctl { display: inline-flex; align-items: center; gap: .3rem; }
  #fsctl button { padding: .1rem .5rem; font-size: 13px; line-height: 1.3; }
  #fsval { min-width: 2.6rem; text-align: center; font-size: 12px; color: var(--c-muted); }
  #statusrow { display: flex; align-items: center; gap: .6rem; min-width: 0; }
  #statusrow #askstate { flex: 0 1 auto; min-width: 0; overflow: hidden;
                         text-overflow: ellipsis; white-space: nowrap; }
  #goalbar { display: flex; align-items: center; gap: .45rem; font-size: .8rem;
             flex: 0 1 auto; min-width: 0; max-width: 60%; margin-left: auto; }
  #goalbar .glabel { color: var(--c-accent); font-weight: 700; flex: none; }
  #goalobj { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis;
             white-space: nowrap; color: var(--c-text); }
  #goalobj.none { color: var(--c-muted); font-style: italic; }
  #goalobj.lost { color: var(--c-clay); white-space: normal; }     /* asked for, not set: all of it, on two lines if need be */
  #goalbar.nogoal .glabel, #goalbar.nogoal #goalobj { display: none; }
  #goalst { flex: none; font-size: .72rem; font-weight: 700; padding: .12rem .55rem;
            border-radius: 999px; border: 1px solid var(--c-line-strong); color: var(--c-text);
            background: var(--c-raised); cursor: pointer; }
  #goalst:disabled { cursor: default; }
  #goalmsg { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis;
             white-space: nowrap; color: var(--c-clay); font-size: .78rem; }
  #goalst.busy { animation: goalbusy 1s ease-in-out infinite alternate; }
  @keyframes goalbusy { from { opacity: 1; } to { opacity: .45; } }
  #goalst.st-active, #goalst.st-persistent { color: #8fd19e; border-color: #3f7a4f; }
  #goalst.arm { color: #fff; background: #8a2f22; border-color: #c05a45; }
  /* Set goal, beside a goal the agent proposes. */
  .goaloffer { display: inline-flex; align-items: center; gap: .5rem; flex-wrap: wrap; margin: .2rem 0 .5rem;
               vertical-align: middle; font-family: inherit; white-space: normal; }
  .goaloffer button { font-size: .75rem; font-weight: 700; padding: .22rem .7rem; color: #8fd19e;
                      border-color: #3f7a4f; background: var(--c-bg); }
  .goaloffer button.busy { animation: goalbusy 1s ease-in-out infinite alternate; }
  .goaloffer button:disabled { cursor: default; }
  .goaloffer .gonote { font-size: .75rem; color: var(--c-muted); }
  .goaloffer .gonote.bad { color: var(--c-clay); }
  #goalobj { cursor: pointer; }
  /* All of the goal, opened by a tap on the line that cuts it. */
  #goalfull { font-size: .85rem; line-height: 1.45; white-space: pre-wrap; overflow-wrap: anywhere;
              color: var(--c-text); background: var(--c-raised); border: 1px solid var(--c-line);
              border-radius: 8px; padding: .5rem .65rem; margin: .3rem 0 .45rem;
              max-height: 40vh; overflow-y: auto; }
  #goalst.st-paused, #goalst.st-stalled, #goalst.st-budgetlimited, #goalst.st-budgetlimited,
  #goalst.st-limited { color: var(--c-clay); border-color: var(--c-clay); }
  #goalst.st-complete, #goalst.st-completed { color: var(--c-accent); border-color: var(--c-accent); }
  #goalset { flex: none; padding: .15rem .6rem; font-size: .75rem; }
  :is(#hist,#swpane) .e.mark.goal span { color: var(--c-accent); }
  /* codex asking: each question, its options as buttons. */
  :is(#hist,#swpane) .e.ask .who { color: var(--c-clay); }
  :is(#hist,#swpane) .qs .q { margin: .2rem 0 .8rem; }
  :is(#hist,#swpane) .qs .q p { margin: 0 0 .4rem; font-weight: 600; }
  :is(#hist,#swpane) .qopt { display: block; width: 100%; text-align: left; margin: .25rem 0;
                padding: .45rem .7rem; border-radius: 8px; font-size: .88rem;
                font-weight: 500; background: var(--c-raised); color: var(--c-text);
                border: 1px solid var(--c-line-strong); cursor: pointer; }
  :is(#hist,#swpane) .qopt:hover { border-color: var(--c-accent); }
  :is(#hist,#swpane) .qopt.picked { border-color: var(--c-accent); color: var(--c-accent); }
  #askbar { margin-bottom: .4rem; font-size: .8rem; }
  #askbar.elsewhere #askstate { color: var(--c-clay); }
  /* Swept away towards the next session: the conversation slides off the
     way the finger went while the next page loads. */
  #hist.leave-r, #hist.leave-l { transition: transform .22s ease-in, opacity .22s ease-in; opacity: 0; }
  #hist.leave-r { transform: translateX(40%); }
  #hist.leave-l { transform: translateX(-40%); }
  /* The other thread of a codex split screen: a way across, beside the name. */
  header a.thr { font-size: .74rem; padding: .12rem .5rem; border-radius: 999px;
                 border: 1px solid var(--c-line-strong); color: var(--c-accent);
                 text-decoration: none; }
  #askstate { color: var(--c-muted); }
  #askbar.waiting #askstate { color: var(--c-clay); font-weight: 600; font-size: .9rem; }
  #askcmd { display: block; margin: .3rem 0; padding: .4rem .55rem; border-radius: 8px;
            background: var(--c-deep); border: 1px solid var(--c-line-strong);
            font: 12.5px/1.4 var(--c-mono); white-space: pre-wrap; overflow-wrap: anywhere;
            max-height: 30vh; overflow-y: auto; }
  #askbtns { display: flex; gap: .4rem; flex-wrap: wrap; }
  #askbtns button, #askterm { padding: .45rem .8rem; border-radius: 8px; font-size: .85rem; }
  #askyes { background: var(--c-accent); color: #0b1a2a; border: 0; }
  /* Every button shows the press itself, before anything answers. */
  button:active:not(:disabled) { transform: translateY(1px); filter: brightness(1.25); }
  #askbtns button.busy { animation: goalbusy 1s ease-in-out infinite alternate; }
  /* No line under the box: a refusal or an upload's progress shows as a
     banner under the header, out of the bar, which never moves for it. */
  #saymsg { position: fixed; left: 50%; transform: translateX(-50%);
            top: calc(var(--hdr, 3rem) + 8px); z-index: 30; width: max-content;
            max-width: min(92vw, 40rem); margin: 0; box-sizing: border-box;
            font-size: .8rem; color: var(--c-text); background-color: #26262c;
            border: 1px solid var(--c-line-strong); border-radius: 8px;
            padding: .3rem .65rem; box-shadow: 0 6px 18px rgba(0,0,0,.45); }
  #saymsg:empty { display: none; }
  #saymsg.bad { color: var(--c-clay); border-color: var(--c-clay); }
  /* An upload under way: a thin bar along the note's foot, filled to --p. */
  #saymsg.prog { padding-bottom: calc(.3rem + 3px);
                 background-image: linear-gradient(to right, var(--c-accent) var(--p, 0%),
                                                   var(--c-line) var(--p, 0%));
                 background-position: left bottom; background-size: 100% 2px;
                 background-repeat: no-repeat; }
  /* Comments on the conversation: select text, comment on it, and the
     comments go together as one message. Beside the column when the window
     has room for it, like comments in a document's margin; otherwise -- a
     phone -- a sheet above the message box. */
  #cmts { flex: none; border-top: 1px solid var(--c-line); background: var(--c-bg);
          padding: .45rem .6rem; max-height: 38vh; overflow-y: auto; }
  #cmts > * { max-width: 46rem; margin-inline: auto; }
  body.mid #cmts > * { max-width: 64rem; }
  #cmts.side { position: fixed; right: 12px; top: calc(var(--hdr, 3rem) + 10px);
               overflow-y: auto; border: 1px solid var(--c-line-strong);
               border-radius: 10px; z-index: 20; box-sizing: border-box; }
  #cmts.side > * { max-width: none; }
  #hist.gone ~ #cmts, #hist.gone ~ #cmtbar { display: none !important; }
  .cmt, #cmtnew { border: 1px solid var(--c-line-strong); border-radius: 8px;
                  padding: .4rem .55rem; margin-bottom: .4rem; background: var(--c-raised);
                  font-size: .85rem; position: relative; }
  .cmt .q, #cmtq { display: block; border-left: 3px solid var(--c-accent);
                   padding-left: .45rem; margin: 0 1.2rem .3rem 0; color: var(--c-muted);
                   font-size: .8rem; max-height: 4.3em; overflow: hidden; }
  .cmt .q { cursor: pointer; }
  .cmt .x { position: absolute; top: 3px; right: 4px; padding: 0 .4rem; }
  .cmt .t { white-space: pre-wrap; }
  .cmt .t:empty { display: none; }
  .cmt .note { margin-top: .3rem; padding: .1rem .5rem; font-size: .7rem; }
  /* What is asked of the passage, at the top of its card: clay for the two
     that say something is wrong. */
  .cmt .tag, #cmtnew .tag { display: inline-block; margin-bottom: .25rem; font-size: .68rem;
                            font-weight: 700; letter-spacing: .02em; color: var(--c-accent); }
  .cmt.k-wrong .tag, .cmt.k-needsfix .tag { color: var(--c-clay); }
  .cmt.k-wrong .q, .cmt.k-needsfix .q { border-left-color: var(--c-clay); }
  #cmtbar { position: fixed; z-index: 30; display: flex; gap: .3rem; flex-wrap: wrap;
            padding: .3rem; border-radius: 12px; background: #26262c;
            border: 1px solid var(--c-line-strong); box-shadow: 0 6px 20px rgba(0,0,0,.5); }
  #cmtbar:not(.low) { flex-direction: column; }
  #cmtbar.low { left: 8px; right: 8px; justify-content: center; }
  #cmtbar button { padding: .4rem .7rem; font-size: .8rem; }
  #cmtbar.low button { flex: 1 1 auto; padding: .55rem .4rem; }
  #cmtbar button[data-k="wrong"], #cmtbar button[data-k="needsfix"] { color: var(--c-clay); }
  #cmttext { display: block; width: 100%; box-sizing: border-box; resize: vertical;
             font: calc(14px * var(--fs, 1))/1.4 var(--c-font); color: var(--c-text);
             background: var(--c-bg); border: 1px solid var(--c-line-strong);
             border-radius: 8px; padding: .4rem .5rem; }
  #cmttext:focus { outline: none; border-color: var(--c-accent); }
  .cmtrow { display: flex; gap: .4rem; justify-content: flex-end; margin-top: .35rem; }
  /* Where the passage goes, if not to this session: at the foot of the box,
     and quiet until something is chosen in it. */
  #cmtfwd { flex: 1 1 auto; min-width: 0; margin-right: auto; padding: .3rem .35rem; font: inherit; font-size: .75rem;
            color: var(--c-muted); background: transparent; border: 1px solid var(--c-line-strong); border-radius: 6px; }
  #cmtfwd.set { color: inherit; border-color: #7aa7ff; }
  #cmtadd, #cmtsend { background: var(--c-accent); color: #0b1a2a; border: 0; }
  .toast { position: fixed; right: 12px; bottom: 12px; z-index: 70;
           padding: .35rem .7rem; border-radius: 8px; background: #26262c;
           color: var(--c-text); border: 1px solid var(--c-line-strong);
           font-size: .85rem; box-shadow: 0 6px 20px rgba(0,0,0,.45); }
  /* Sent from the box and not yet in the transcript: the writer's side of a
     chat, right-aligned in the reading column, until the agent records it. */
  /* Selectors carry :is(#hist,#swpane):not(.x) and .e so they outrank the reading view's
     ":is(#hist,#swpane):not(.detailed) .user", which otherwise put them back on the left. */
  :is(#hist,#swpane):not(.none) .e.user.pending { width: fit-content; max-width: min(85%, 40rem);
                        margin: .5rem max(0px, calc((100% - 46rem) / 2)) .5rem auto;
                        background: none; opacity: .85; }
  body.mid :is(#hist,#swpane):not(.none) .e.user.pending { margin-right: max(0px, calc((100% - 64rem) / 2)); }
  body.wide :is(#hist,#swpane):not(.none) .e.user.pending { margin-right: 0; }
  :is(#hist,#swpane):not(.none) .e.user.pending .md { background: var(--c-raised); border-radius: 10px;
                            border: 1px dashed var(--c-line-strong); padding: .45rem .7rem; }
  /* Passed over: a later message got in and this one never did. */
  :is(#hist,#swpane) .e.user.pending.lost { opacity: .6; cursor: pointer; }
  :is(#hist,#swpane) .e.user.pending.lost .md { border-color: var(--c-clay); text-decoration: line-through;
                                   text-decoration-color: rgba(217,119,87,.6); }
  :is(#hist,#swpane) .e.user.pending.lost::before { content: "not received · send it again · tap to dismiss";
                                       color: var(--c-clay); }
  :is(#hist,#swpane) .e.user.pending::before { content: "queued"; display: block; text-align: right;
                                font-size: .7rem; color: var(--c-muted); margin-bottom: .15rem; }
  :is(#hist,#swpane) .e.user.pending.sending::before { content: "sending…"; }
  /* The line that says there is no conversation to show: with room at its
     left -- at the pane's edge its first letter was cut in half. */
  :is(#hist,#swpane) > em.notx { display: block; padding: .5rem .9rem; color: #9a9aa0; }
  :is(#hist,#swpane) .e.user.pending.typed { cursor: pointer; }
  :is(#hist,#swpane) .e.user.pending.typed:not(.sending)::before {
    content: "typed into its terminal · the answer is on the terminal tab · tap to dismiss"; }
  #term { flex: 1 1 auto; border: 0; width: 100%; display: block; }
  /* Behind the web view the terminal stays laid out at the size it will
     have when shown -- the whole area under the header -- only invisible.
     Hidden with display:none it measured 0x0, told the session it was two
     columns by one row, squeezed the program to that while the web view
     was being read, and had to resize and wait for a redraw when its tab
     was opened. */
  /* An explicit height: an iframe is a replaced element, so top and bottom
     alone leave it at its default 150px -- nine rows, still a resize. */
  #term.behind { position: fixed; left: 0; right: 0; top: var(--hdr, 3rem);
                 width: 100%; height: calc(100% - var(--hdr, 3rem));
                 visibility: hidden; pointer-events: none; z-index: -1; }
  .gone { display: none !important; }
  /* The reading widths, as in the document viewer: a conversation is prose
     too, and a line that runs the whole of a wide window is as hard to
     follow here as it is there. Only the transcript is affected -- the
     terminal is a grid and takes the window it is given. */
  /* What is left in the bar belongs to the session; the meta text takes the
     space the width buttons used to sit in. */
  #meta { margin-left: auto; }
  :is(#hist,#swpane) > * { max-width: 46rem; margin-inline: auto; }
  body.mid :is(#hist,#swpane) > * { max-width: 64rem; }
  body.wide :is(#hist,#swpane) > * { max-width: none; margin-inline: 0; }

  /* What this session has put on the clipboard, above the conversation.
     Yellow while it is waiting for you; purple once that route sends by
     itself, which is the difference worth seeing at a glance. */
  #replybtn { font: inherit; font-size: .72rem; font-weight: 600;
              background: #14331f; color: #a9e5bd; border: 1px solid #2f6b45;
              border-radius: 999px; padding: .22rem .6rem; cursor: pointer; }
  #toslot { font: inherit; font-size: .72rem; font-weight: 600;
            background: #3a3116; color: #f0d99a; border: 1px solid #7a6320;
            border-radius: 999px; padding: .22rem .5rem; cursor: pointer; }
  #slots { flex: none; display: flex; flex-wrap: wrap; gap: .35rem;
           padding: .35rem .7rem; }
  #slots:empty { display: none; }
  #slots .chip { display: flex; align-items: center; gap: .4rem;
                 border-radius: 999px; padding: .18rem .6rem; cursor: pointer;
                 font-size: .74rem; font-weight: 600;
                 background: #3a3116; color: #f0d99a;
                 border: 1px solid #7a6320; }
  #slots .chip.auto { background: #2e1f3d; color: #d9bcf5;
                      border-color: #6b46a0; }
  #slots .chip .x { opacity: .6; font-weight: 400; }
  #slots .chip:active { filter: brightness(1.25); }
  /* Same hint at the other end, where the gesture is a hold rather than a
     pull: keep the terminal stretched past its last line and it reattaches. */
  #pull.down { top: auto; bottom: 1.4rem; }
  /* Rides above the terminal while you pull down at the top of it. */
  #pull { position: fixed; left: 0; right: 0; top: 2.9rem; z-index: 5;
          display: flex; justify-content: center; pointer-events: none;
          opacity: 0; transition: opacity .12s linear; }
  /* Appears only when the terminal is parked away from the newest output —
     which otherwise just looks like a terminal that stopped. */
  #toend { position: fixed; right: .8rem; bottom: .9rem; z-index: 6;
           background: #2e7d32; color: #fff; border: 1px solid #3f9e45;
           border-radius: 999px; padding: .45rem .9rem; font-weight: 600;
           font-size: .78rem; box-shadow: 0 2px 10px #0008; }
  /* Stood down because another page took the terminal. Over the frame
     rather than instead of it: what was on screen stays readable. */
  #paused { position: absolute; inset: 0; z-index: 7; display: grid;
            place-items: center; background: #0e0e11d8; text-align: center; }
  #paused b { display: block; font-size: 1rem; margin-bottom: .2rem; }
  #paused p { margin: 0 0 .9rem; color: #a0a0aa; font-size: .82rem; }
  #takeover { background: #2e7d32; color: #fff; border: 1px solid #3f9e45;
              border-radius: 999px; padding: .45rem 1.1rem; font-weight: 600;
              font-size: .8rem; }
  #pull span { background: #1b1b1f; border: 1px solid #33333b;
               border-radius: 999px; padding: .25rem .8rem;
               font-size: .72rem; color: #c8c8d2; }
  .tab { border-radius: 999px 999px 999px 999px; }
  .tab.on { background: #2e7d32; border-color: #3f9e45; color: #fff; }
  .e { border-radius: 10px; margin: .35rem 0; border: 1px solid #23232a;
       background: #141419; overflow: hidden; }
  .e > summary { list-style: none; cursor: pointer; padding: .4rem .55rem;
       display: flex; gap: .5rem; align-items: baseline; }
  .e > summary::-webkit-details-marker { display: none; }
  .e > summary::before { content: "▸"; color: #6a6a75; flex: none; }
  .e[open] > summary::before { content: "▾"; }
  .who { font-size: .64rem; text-transform: uppercase; letter-spacing: .06em;
         color: #8a8a95; flex: none; }
  .head { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis;
          white-space: nowrap; color: #b8b8c2;
          font: 11.5px/1.3 ui-monospace, SFMono-Regular, Menlo, monospace; }
  .size { flex: none; font-size: .64rem; color: #6a6a75; }
  .e[open] .head { display: none; }
  .e pre { margin: 0; padding: 0 .6rem .5rem; white-space: pre-wrap;
           word-break: break-word;
           font: 12px/1.4 ui-monospace, SFMono-Regular, Menlo, monospace; }
  /* Machinery is hidden until asked for. In a real session that is 2452 of
     2823 entries -- the transcript is unreadable with them in. */
  :is(#hist,#swpane):not(.noise) .e[data-k="tool"],
  :is(#hist,#swpane):not(.noise) .e[data-k="out"],
  :is(#hist,#swpane):not(.noise) .e[data-k="env"],
  :is(#hist,#swpane):not(.noise) .e[data-k="think"] { display: none; }
  /* Reading view, the default: no summary line, no disclosure arrow, no
     border and no rounding -- plain blocks of text butted together, each
     keeping a background colour so you can still see where a turn starts.
     Assistant text sits on the page's own black. "detailed" restores the
     transcript chrome. */
  :is(#hist,#swpane):not(.detailed) .e > summary { display: none; }
  /* Auto at the sides, not 0: this outranks the column rule above, and a
     plain 0 took its centring away, so answers sat at the window's left
     edge while the messages and the box stayed in the middle. */
  :is(#hist,#swpane):not(.detailed) .e { border: 0; border-radius: 0; margin: 0 auto; }
  :is(#hist,#swpane):not(.detailed) .e .md { padding: .1rem .6rem .5rem; }
  :is(#hist,#swpane):not(.detailed) .e pre { padding: .5rem .7rem;
      /* Prose, not console: the monospace grid is for the terminal, and
         this is the part you sit and read. */
      font: .95rem/1.68 var(--c-read); font-weight: 350;
      color: var(--c-read-ink); }
  :is(#hist,#swpane):not(.detailed) .asst { background: var(--c-bg); }
  :is(#hist,#swpane):not(.detailed) .asst pre, :is(#hist,#swpane):not(.detailed) .asst .md { color: var(--c-text); }
  /* A person's turn as a bubble against the right edge, the way the web
     conversation reads: the band across the full width made every question
     look like a section heading. Text inside stays left-aligned — only the
     box moves. */
  /* Clear air on both sides: in a wall of assistant prose the bubble has
     to announce itself as the moment someone spoke. */
  /* auto at the sides, as for the answers: 0 took the column's centring
     away, and the bubble, right-aligned inside, sat at the window's left. */
  :is(#hist,#swpane):not(.detailed) .user { background: none; margin: 1.45rem auto; }
  :is(#hist,#swpane):not(.detailed) .user .md,
  :is(#hist,#swpane):not(.detailed) .user pre { background: var(--c-raised);
      color: var(--c-text); border-radius: 16px; padding: .5rem .85rem;
      width: fit-content; max-width: 85%; margin-left: auto; }
  :is(#hist,#swpane):not(.detailed) .asst { margin-bottom: .3rem; }
  #noiselab, #noiselab2, #noiselab3 { font-size: .72rem; color: #9a9aa6; display: flex;
              align-items: center; gap: .3rem; }
  #noiselab input, #noiselab2 input, #noiselab3 input { margin: 0; }
  .e[data-ess="1"] > summary .who { color: #d8b45a; }
  /* Rendered markdown. The table scrolls inside its own box: a wide table
     must not make the whole page scroll sideways on a phone. */
  .e .md { padding: .1rem .7rem .55rem; color: var(--c-read-ink);
           font: .95rem/1.68 var(--c-read); font-weight: 350;
           -webkit-font-smoothing: antialiased;
           -moz-osx-font-smoothing: grayscale; }
  /* One step up from the text, not three. */
  .e .md strong, .e .md b { font-weight: 600; color: #f0eeea; }
  .e .md h1, .e .md h2, .e .md h3, .e .md h4 {
      font-weight: 600; color: #f0eeea; }
  .e .md > :first-child { margin-top: 0; }
  .e .md > :last-child { margin-bottom: 0; }
  .e .md p, .e .md ul, .e .md ol, .e .md blockquote { margin: .45rem 0; }
  .e .md h1, .e .md h2, .e .md h3, .e .md h4, .e .md h5, .e .md h6 {
      margin: .6rem 0 .3rem; font-size: 1.02em; font-weight: 700; }
  .e .md ul, .e .md ol { padding-left: 1.2rem; }
  .e .md li { margin: .15rem 0; }
  /* Centred in the column, as the document viewer has them: only as wide as
     it needs, up to the column, and scrolling in its own box beyond that. */
  .e .md table { border-collapse: collapse; margin: .5rem auto; font-size: .93em;
                 display: block; width: max-content; max-width: 100%; overflow-x: auto; }
  .e .md th, .e .md td { border: 1px solid var(--c-line-strong); padding: .3rem .55rem;
                         text-align: left; vertical-align: top; }
  .e .md th { background: rgba(255,255,255,.06); font-weight: 600; }
  .e .md code { background: rgba(255,255,255,.08); border-radius: 4px;
                padding: .05rem .3rem; font: .855em/1.4 var(--c-mono); }
  .e .md pre.code { background: var(--c-deep); border: 1px solid var(--c-line);
                    border-radius: 8px; margin: .55rem 0; padding: .5rem .6rem;
                    overflow-x: auto; white-space: pre;
                    font: 13px/1.5 var(--c-mono); }
  .e .md blockquote { border-left: 2px solid var(--c-line-strong);
                      padding-left: .7rem; color: var(--c-muted); }
  /* Display maths is a block of its own here too, so that a formula the
     typesetter could not reach still reads as a formula. */
  .math, .imath { font: 13px/1.5 var(--c-mono); }
  span.math { display: block; }
  /* Only as wide as the formula. A full-width band for a six-character
     inequality reads as a section break rather than as one line of maths;
     fit-content sizes the box to what is in it, and the cap plus the scroll
     handle a formula wider than the column. */
  .math { display: block; width: fit-content; max-width: 100%;
          white-space: pre-wrap; overflow-x: auto;
          background: var(--c-deep); border: 1px solid var(--c-line);
          border-radius: 8px; margin: .55rem 0; padding: .5rem .6rem; }
  /* KaTeX centres display maths. In a document of left-aligned prose that
     leaves each formula stranded in the middle of a wide line, disconnected
     from the sentence that introduces it, so it is set flush left like
     everything else. The outer .math box keeps the horizontal scroll for a
     formula wider than the column. */
  .math .katex-display,
  .math .katex-display > .katex { text-align: left; }
  .math .katex-display { margin: 0; }
  .noks { border-color: var(--c-clay) !important; opacity: .85; }
  .e .md a { color: var(--c-accent); }
  .e .md a.fileref::after { content: " \\2197"; font-size: .85em; opacity: .7; }
  /* Not in a cell, as in the document viewer: there it let a table split a
     column's words a letter at a time. */
  .e .md, .e .md p, .e .md li { overflow-wrap: anywhere; }
  .e .md td, .e .md th { overflow-wrap: normal; }
  .e .md a .u { color: var(--c-muted); font-size: .84em; overflow-wrap: anywhere; }
  /* Where codex cut the thread. Its own "Conversation recap" is drawn by
     the TUI and never written to the rollout, so the words cannot be shown
     -- but the seam can, and a jump in the conversation then has a reason. */
  .e.mark { display: flex; align-items: center; gap: .6rem; border: 0;
            margin: .9rem 0; padding: 0; background: none;
            color: var(--c-muted); font-size: .72rem; letter-spacing: .04em;
            text-transform: uppercase; }
  .e.mark::before, .e.mark::after { content: ""; flex: 1 1 auto;
            border-top: 1px solid var(--c-line); }

  /* A link whose address is on the hover rather than on the page says so
     with a dotted underline; the button beside it copies the address. */
  a.named { text-decoration: none; border-bottom: 1px dotted currentColor; }
  .linkhost { opacity: .6; font-size: .85em; }

  /* Copy the link, because selecting a URL that wraps over three lines with a
     thumb is not a thing anybody manages. Click copies the address; hold
     shift and it copies the path or URL as written instead. */
  .cp { font: inherit; font-size: .8em; line-height: 1; cursor: pointer;
        vertical-align: baseline; margin-left: .25em; padding: .1em .3em;
        color: var(--c-muted); background: none;
        border: 1px solid var(--c-line); border-radius: 5px;
        -webkit-tap-highlight-color: transparent; }
  .cp:hover { color: var(--c-text); border-color: var(--c-line-strong); }
  .cp.done { color: #89d185; border-color: #89d185; }

  /* A partial path keeps the shape it was written in, with what it resolves
     to on the line below, so the link is checkable at a glance. */
  .e .md a.pathref .u { display: block; }
  .e .md a.gh { display: block; color: var(--c-accent); font-size: .84em;
             word-break: break-all; opacity: .85; }
  .ghn { color: var(--c-muted); }
  /* A fence full of artefact URLs should wrap and be tappable, not scroll
     off the side of a phone. */
  .e .md pre.code:has(a) { white-space: pre-wrap; word-break: break-all; }
  .e .md pre.code a .u { color: var(--c-accent); font-size: 1em; }
  .e .md a:hover .u { color: var(--c-accent); }
  .e .md hr { border: 0; border-top: 1px solid var(--c-line); margin: .7rem 0; }
  .user { background: #16233a; border-color: #2c4670; }
  .asst { background: #14211a; border-color: #2a4a35; }
  .tool { background: #201a12; border-color: #4a3a22; }
  .out  { background: #101014; border-color: #26262e; color: #b6b6c0; }

  /* The terminal's own right-click menu. The browser's would show a Copy
     that does nothing: with the webgl renderer there is no DOM selection
     for it to act on, however much text xterm is holding. */
</style></head><body>
<header>
  __HOMELINK__
  <span class="n">@__VIEW__</span>__THREADS__
  <button id="thist" class="tab on" type="button">web</button>
  <button id="tterm" class="tab" type="button">terminal</button>
  <button id="diag" type="button" title="terminal state / send a trace">·</button>
  <button id="exp" class="gone" type="button">expand all</button>
  <button id="ess" class="gone" type="button">essential</button>
  <button id="col" class="gone" type="button">collapse all</button>
  <!-- The web view's options, behind a cog: three checkboxes in the bar took
       a whole line on a phone for settings nobody changes often. -->
  <button id="cog" class="gone" type="button" title="view options"
          aria-label="view options" aria-expanded="false"><svg viewBox="0 0 24 24"
          width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"
          stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg></button>
  <span id="opts" class="gone">
    <label id="noiselab"><input type="checkbox" id="detailed"> detailed</label>
    <label id="noiselab2"><input type="checkbox" id="noise"> tool calls</label>
    <label id="noiselab3"><input type="checkbox" id="mdbox" checked> render as .md</label>
    <span id="fsctl">text <button id="fsdown" type="button" title="smaller text"
          aria-label="smaller text">A−</button><span id="fsval">100%</span><button
          id="fsup" type="button" title="larger text" aria-label="larger text">A+</button></span>
  </span>
  __HIST__
  <button id="replybtn" class="gone" type="button"></button>
  <select id="toslot" title="forward this session's last answer">
    <option value="">↪ Forward to…</option>
  </select>
  <span class="r" id="meta">…</span>
  <span id="link" class="gone">reconnecting…</span>
  <!-- The document viewer's three widths, the same icons and the same
       stored choice, so the two read alike. -->
  <span id="modes" class="gone">
    <button id="readbtn" type="button" title="reader — one column, set for reading">
      <svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true">
        <rect x="3.2" y="1.6" width="9.6" height="12.8" rx="1.4"
              fill="none" stroke="currentColor" stroke-width="1.2"/>
        <path d="M5.4 5h5.2M5.4 7.6h5.2M5.4 10.2h3.4" stroke="currentColor"
              stroke-width="1.2" stroke-linecap="round"/>
      </svg>
    </button>
    <button id="midbtn" type="button" title="wider column — a page and a half">
      <svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true">
        <rect x="1.4" y="2.8" width="13.2" height="10.4" rx="1.4"
              fill="none" stroke="currentColor" stroke-width="1.2"/>
        <path d="M3.6 6h8.8M3.6 8.5h8.8M3.6 11h6" stroke="currentColor"
              stroke-width="1.2" stroke-linecap="round"/>
      </svg>
    </button>
    <button id="widebtn" type="button" title="full width — use the whole window">
      <svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"
           fill="none" stroke="currentColor" stroke-width="1.3"
           stroke-linecap="round" stroke-linejoin="round">
        <path d="M6.2 2.2H2.2v4M9.8 2.2h4v4M6.2 13.8H2.2v-4M9.8 13.8h4v-4"/>
        <path d="M5.6 5.6 2.6 2.6M10.4 5.6l3-3M5.6 10.4l-3 3M10.4 10.4l3 3"/>
      </svg>
    </button>
  </span>
</header>
<div id="slots"></div>
<div id="pull"><span>start of scrollback</span></div>
<button id="toend" class="gone" type="button">↓ live</button>
<div id="paused" class="gone"><div>
  <b>paused</b>
  <p>another page is reading this terminal.</p>
  <button id="takeover" type="button">read it here</button>
</div></div>
<!-- No src until this page has claimed the terminal. Claiming disconnects
     whoever held it, and connecting first would only mean being disconnected
     by our own claim. -->
<iframe id="term" data-src="term/?arg=__NAME__" title="__NAME__"></iframe>
<div id="hist" class="gone">loading conversation…</div>
<div id="cmts" class="gone">
  <div id="cmtnew" class="gone">
    <span id="cmtkind" class="tag"></span>
    <div id="cmtq"></div>
    <textarea id="cmttext" rows="2" spellcheck="true" placeholder="your question"
              aria-label="a note on the selected text"></textarea>
    <div class="cmtrow"><select id="cmtfwd" aria-label="forward this passage to another session">
        <option value="">Forward to… (this session, unless chosen)</option></select>
      <button id="cmtcancel" type="button">Cancel</button>
      <button id="cmtadd" type="button">Add</button></div>
  </div>
  <div id="cmtlist"></div>
  <div id="cmtfoot" class="cmtrow gone"><button id="cmtsend" type="button">Send notes</button></div>
</div>
<div id="cmtbar" class="gone" role="toolbar" aria-label="on the selected text">
  <button type="button" class="main" data-k="ask">Ask</button>
  <button type="button" class="main" data-k="explain">Explain</button>
  <button type="button" class="main" data-k="expand">Expand</button>
  <button type="button" class="main" data-k="fix">Fix</button>
  <button type="button" class="main" data-k="mark">Mark ▾</button>
  <button type="button" class="mark gone" data-k="back" aria-label="back">‹</button>
  <button type="button" class="mark gone" data-k="wrong">Incorrect</button>
  <button type="button" class="mark gone" data-k="needsfix">Needs fixing</button>
</div>
<form id="say" class="gone" autocomplete="off">
  <!-- What the session is doing, and the question it is waiting on: codex
       records neither in its transcript, so this is the only place the web
       view can show them. -->
  <div id="askbar">
    <!-- One line: what the session is doing on the left, the goal a codex
         session works to on the right (/goal was a command typed blind, and
         the page never said whether it had taken). -->
    <div id="statusrow">
      <div id="askstate"></div>
      <div id="goalbar" class="gone">
        <span class="glabel">goal</span><button id="goalst" type="button" class="gone"></button><span id="goalmsg" class="gone"></span><span id="goalobj"></span>
        <button id="goalset" type="button">change</button>
      </div>
    </div>
    <code id="askcmd" class="gone"></code>
    <div id="askbtns" class="gone">
      <button id="askyes" type="button">Yes, run it</button>
      <button id="askalways" type="button" title="and don't ask again for this command">Always</button>
      <button id="askno" type="button">No</button>
    </div>
    <button id="askterm" type="button" class="gone">Answer in the terminal</button>
  </div>
  <div id="sayimgs"></div>
  <div class="sayrow">
    <button id="sayattach" type="button" title="attach a file"
            aria-label="attach a file"><svg viewBox="0 0 24 24" width="18" height="18"
            fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"
            stroke-linejoin="round" aria-hidden="true"><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg><span id="saycount"></span></button>
    <button id="saypaste" type="button" hidden title="paste a picture from the clipboard"
            aria-label="paste a picture from the clipboard"><svg viewBox="0 0 24 24" width="18"
            height="18" fill="none" stroke="currentColor" stroke-width="2"
            stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="8" y="2" width="8" height="4" rx="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/></svg></button>
    <input id="sayfile" type="file" multiple hidden>
    <!-- A textarea, deliberately. An editable div was tried so a phone
         keyboard could insert pictures, but Chrome only allows that behind
         a flag, and the div broke Android keyboard composition: each
         half-typed word was committed again, "i in inc inco ...". -->
    <textarea id="saytext" rows="1" spellcheck="true"
              aria-label="message to @__NAME__"></textarea>
    <button id="saysend" type="submit">Send</button>
  </div>
  <div id="saymsg" aria-live="polite"></div>
</form>
<script>
// The transcript comes from codex's rollout file, so it is the real
// conversation rather than terminal scrollback — which dtach does not keep.
// let: a page opened before its session has a transcript -- a codex makes
// its file on the first message -- finds it later (findTranscript).
let FILE = __FILE__;
const KIND = __KIND__;              // "codex" for a codex terminal, another harness's name for its, else ""
// A codex session with a side chat has a page for each thread, on the one
// terminal. VIEW is the name this page was opened under ("x", "x-side");
// SIDE is 0 for the main thread, 1 for the first side chat. A message says
// which it is from, and the server types it only while that thread's panel
// has the keyboard.
const VIEW = "__VIEW__", SIDE = __SIDE__;
const SAY_SIDE = SIDE ? "&side=" + SIDE : "";
const hist = document.getElementById("hist");
const sayForm = document.getElementById("say");
// Messages sent from the box, shown until the transcript has them. An agent
// records a message when it takes it, and a busy one holds a queued message
// for as long as it works -- so "the transcript grew" says nothing, and
// dropping them on that was how they vanished. They stay until a user turn
// in the transcript carries their text; the server keeps them too, so a
// reload or another device shows them as well.
let sayPending = [];                   // {text, images, t, el}
// What the transcript recorded since the oldest of them, with times: the
// evidence that settles each one. Matched by text alone, a message stayed
// queued forever when the agent never recorded it (an approval prompt
// swallowed it) or recorded it a little differently (a line break inside a
// word).
let userTurns = [];
// Text compared with every space and line break taken out: "loop" recorded
// with a line break after its "l" is still "loop" to whoever typed it.
const saySquash = (s) => (s || "").replace(/\\s+/g, "").toLowerCase();
// recorded: the transcript has it. lost: a later message got in and this
// one never did -- the agent did not take it, so say so rather than keep
// promising it. queued: neither yet.
//
// Equal, not contained: "go" is inside half the messages anyone sends, and
// matching by containment cleared a "go" the moment it was sent, so it
// showed nowhere until the agent got round to recording it. And each
// recorded message settles one queued message only, oldest first, so two
// "go"s in a row are two messages. A picture's message is recorded with the
// picture's path in front, so its text is compared as the ending.
// A recorded message that settled one stays spent: the second "go" must not
// be cleared by the first one's record.
// turn -> the time of the send it settled: kept, so a message passed over by
// a later one of its own stays "not received" after that one has gone.
const spentTurns = new Map();
const turnId = (u) => u.t + "|" + u.text;
// A record within seconds of a send is that send's, taken at once; only the
// rest pair oldest first (two "go"s queued behind a busy agent are recorded
// long after both were sent). Oldest-first alone gave a message sent twice --
// the first lost, the second taken at once -- the record to the lost one,
// and the one that arrived stayed "queued" for good.
function sayFates() {
  const fate = new Map();
  const ps = [...sayPending].sort((a, b) => a.t - b.t).filter((p) => !p.sending);
  const fits = (p, u) => {
    const key = saySquash(p.text);
    return !key || (p.images.length ? saySquash(u.text).endsWith(key) : saySquash(u.text) === key);
  };
  const take = (p, pick) => {
    const u = userTurns.find((u) => !spentTurns.has(turnId(u)) && pick(u) && fits(p, u));
    if (u) { spentTurns.set(turnId(u), p.t); fate.set(p, "recorded"); }
  };
  for (const p of ps) take(p, (u) => Math.abs(u.t - p.t) <= 10);
  for (const p of ps) if (!fate.has(p)) take(p, (u) => u.t >= p.t - 30);
  for (const p of ps) {
    if (fate.has(p)) continue;
    // Lost: something later got in and this did not -- a record nobody has
    // claimed, or one that settled a message sent after this one.
    const later = userTurns.some((u) => u.t > p.t + 5 && (!spentTurns.has(turnId(u))
                                                       || spentTurns.get(turnId(u)) > p.t + 5));
    fate.set(p, later ? "lost" : "queued");
  }
  return fate;
}
async function refreshTurns() {
  if (!FILE || !sayPending.length) return;
  const since = Math.min(...sayPending.map((p) => p.t)) - 60;
  try {
    const j = await (await fetch("api/userturns?file=" + encodeURIComponent(FILE)
                                 + "&since=" + since)).json();
    if (j.turns) userTurns = j.turns;
  } catch (e) {}
}
let NOCONV = __NOCONV__;                         // a harness below level 2 (docs/harnesses.md)
const DISMISSED = "roost-dismissed-" + "__NAME__";
function dismissedSet() {
  try { return new Set(JSON.parse(localStorage.getItem(DISMISSED) || "[]")); }
  catch (e) { return new Set(); }
}
function showPending() {
  hist.querySelectorAll(".user.pending").forEach((e) => e.remove());
  const gone = dismissedSet();
  const fates = sayFates();
  sayPending = sayPending.filter((p) => {
    p.el.classList.toggle("sending", !!p.sending);
    if (p.sending) return true;          // on its way; shown at once
    const fate = fates.get(p);
    if (fate === "recorded") return false;
    if (gone.has(Math.round(p.t))) return false;
    p.el.classList.toggle("lost", fate === "lost");
    // A harness whose conversation cannot be read has nothing to settle a
    // message against: "queued" stayed for good under one Grok had long
    // answered, and the session looked stuck. It was typed in; say that,
    // and where the answer is.
    p.el.classList.toggle("typed", NOCONV);
    return true;
  });
  sayPending.forEach((p) => hist.appendChild(p.el));
}
function settlePending() { refreshTurns().then(showPending); }
const meta = document.getElementById("meta");
// A path in a transcript opens in a window of its own. This tab is the
// session — the terminal is live in it — and following a file link out of
// here used to replace it, so you came back to a reconnect instead of the
// place you were reading. External links already carry target=_blank; the
// local ones are deliberately plain so the file viewer can follow them in
// place, which leaves this the one page that has to say otherwise.
hist.addEventListener("click", (e) => {
  const a = e.target.closest && e.target.closest("a.fileref, a.pathref");
  if (!a || e.button || e.metaKey || e.ctrlKey || e.shiftKey) return;
  e.preventDefault();
  const w = window.open(a.href, "_blank");   // not "noopener": returns null
  if (!w) window.location = a.href;          // actually blocked: go there
});
let atBottom = true;
// A page that opens on its kept copy (snapShow) is held at the end of the
// conversation while it settles. Where it is scrolled to says nothing then:
// the copy is put up before the fonts and the text size are in, and grows
// under a position worked out too early. Taken for "scrolled up", that left
// a session swiped to 400px short of its end, and each later draw
// faithfully kept it there.
//
// Held only against growth: a move with nothing having changed size is
// somebody's -- a finger, a key, a jump the page itself makes -- and ends
// it, as does the few seconds a page takes to settle.
let pinEnd = false, pinH = 0, pinC = 0;
const histToEnd = () => {
  hist.scrollTop = hist.scrollHeight;
  pinH = hist.scrollHeight; pinC = hist.clientHeight;
};
const pinGrown = () => hist.scrollHeight !== pinH || hist.clientHeight !== pinC;
const offEnd = () => hist.scrollHeight - hist.scrollTop - hist.clientHeight;
for (const ev of ["touchstart", "wheel", "mousedown", "keydown"])
  hist.addEventListener(ev, () => { pinEnd = false; }, { passive: true });
function holdEnd(ms) {
  pinEnd = true;
  histToEnd();
  const until = Date.now() + ms;
  const step = () => {
    if (!pinEnd) return;
    if (offEnd() > 1) { if (pinGrown()) histToEnd(); else pinEnd = false; }
    if (Date.now() > until) { pinEnd = false; return; }
    requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}
hist.addEventListener("scroll", () => {
  if (pinEnd && offEnd() > 1 && !pinGrown()) pinEnd = false;
  atBottom = pinEnd || hist.scrollTop + hist.clientHeight >= hist.scrollHeight - 40;
});
// At the end, it stays at the end when the room for it changes: the line
// above the message box appearing, the box growing, a phone's keyboard
// coming up each take a strip off the bottom, and what was the last line
// was left that far under it until the next refresh -- 31px, on every load.
if (window.ResizeObserver) new ResizeObserver(() => {
  if (pinEnd) histToEnd(); else if (atBottom) hist.scrollTop = hist.scrollHeight;
}).observe(hist);
const PAGE = 150;            // messages pulled per scroll-up
const QUICK = 30;            // the first load: a screenful
// Resolved once the web view first has something on it.
let firstPaintDone;
const firstPaint = new Promise((r) => { firstPaintDone = r; });
// An ABSOLUTE index into the transcript, not "the last N". Requesting the tail
// meant every new entry pushed an old one off the top — history visibly
// vanished as soon as you typed. Anchored here, new entries extend the view
// and what you were reading stays put.
let first = null;
let more = 0, loadingOlder = false;
let shownHtml = null;        // what the server sent that is on the page now

let lastTotal = -1;

async function findTranscript() {
  try {
    const j = await (await fetch("api/transcript?name=" + encodeURIComponent(VIEW),
                                 { cache: "no-store" })).json();
    if (j.file) {
      FILE = j.file;
      document.querySelectorAll("span.r").forEach((e) => {
        if (e.textContent === "no transcript found") e.remove();
      });
      // What is kept from the last visit stays up until the real thing is in.
      if (!hist.dataset.snap) { hist.innerHTML = ""; shownHtml = null; }
      lastTotal = -1;
      first = null;
    }
  } catch (e) {}
}

// What is up, made into what the server now sends, entry by entry: one that
// is the same is left on the page untouched, the others taken off or put in
// around it. Taking everything down for a conversation that had gained two
// entries was a flash of the whole page a moment after a swipe showed it --
// every time, for a session at work, since its kept copy is always a little
// behind. False when what is up is not what was sent last (then it is
// replaced, as before) or nothing of it is still there.
function histMerge(html) {
  if (!shownHtml) return false;
  const parse = (h) => { const t = document.createElement("template"); t.innerHTML = h; return [...t.content.children]; };
  const was = parse(shownHtml).map((e) => e.outerHTML);
  const now = parse(html);
  const up = [...hist.children].filter((e) => !e.classList.contains("pending"));
  if (!was.length || was.length !== up.length) return false;
  const want = now.map((e) => e.outerHTML);
  if (!want.some((w) => was.includes(w))) return false;
  let i = 0;
  now.forEach((el, n) => {
    const k = was.indexOf(want[n], i);
    if (k < 0) { hist.insertBefore(el, i < up.length ? up[i] : hist.querySelector(":scope > .pending")); return; }
    for (; i < k; i++) up[i].remove();
    i = k + 1;
  });
  for (; i < up.length; i++) up[i].remove();
  return true;
}

async function tick(force) {
  // Not while something in it is selected: rebuilding it drops the
  // selection, and with an agent at work it changes every few seconds --
  // text picked to comment on vanished under the finger. The next tick,
  // once the selection is gone, catches up.
  if (typeof cmtSelected === "function" && cmtSelected()) return;
  // No transcript yet: ask again on every tick. Settled once, at load, a
  // page opened on a new session said "no transcript" for good while the
  // agent worked, and every message sent from it stayed "queued".
  if (!FILE) await findTranscript();
  if (!FILE) {
    if (hist.querySelector(":scope > em.notx")) { showPending(); return; }
    // A harness whose conversation roost cannot read yet (docs/harnesses.md,
    // below level 2) says so, rather than that a transcript went missing.
    hist.innerHTML = NOCONV
      ? '<em class="notx">the web view does not show this harness\\u2019s conversation yet: use the terminal tab. Messages sent from here still reach it.</em>'
      : '<em class="notx">no transcript for this session</em>';
    shownHtml = null;
    firstPaintDone();
    showPending();          // a new session's messages still show, queued
    return;
  }
  // The transcript is half a megabyte of HTML; rebuilding it on a timer while
  // the tab is hidden was stealing frames from the terminal next to it.
  if (!force && hist.classList.contains("gone")) return;
  try {
    if (!force) {
      // Ask what changed before asking for it. ~60 bytes against ~500KB.
      const c = await fetch("api/codex?file=" + encodeURIComponent(FILE)
                            + "&count=1" + convArg());
      const cj = await c.json();
      if (cj.total === lastTotal) return;
    }
    // The first load asks for a screenful, not a window: 30 items fill a
    // phone, and arrive in a sixth of the time 150 did on a slow link. The
    // rest of the window follows in the background, through older(), which
    // keeps whatever is on screen where it is.
    const q = ((first === null) ? "&items=" + QUICK
                               : "&from=" + first + "&items=100000")
              + "&md=" + (mdBox.checked ? "1" : "0") + convArg();
    const r = await fetch("api/codex?file=" + encodeURIComponent(FILE) + q);
    const j = await r.json();
    if (j.error) { meta.textContent = j.error; return; }
    const open = new Set();
    hist.querySelectorAll("details.e").forEach((d, i) => { if (d.open) open.add(i); });
    // Not what a kept copy had open: that was drawn before this page's
    // controls were touched, and its entries are not these.
    const had = !hist.dataset.snap && hist.querySelector("details.e") !== null;
    delete hist.dataset.snap;
    // The screenful a first load brings is what is kept for the next visit
    // (snapPut): a later, longer window is not, it is too much to keep.
    if (first === null && typeof snapPut === "function" && preOn())
      snapPut(VIEW, { file: FILE, html: j.html, total: j.total || 0, flags: snapFlags() });
    // What is already up is left alone: put up again it is the same to
    // read, but everything in it is new -- a flash on a phone, a selection
    // lost, and the kept copy a page opens on looked "refreshed" a moment
    // after it appeared, by the answer that only confirmed it.
    // And what is only longer is added to, not rebuilt: the older entries
    // that follow a first screenful go in above it, new ones below. Each
    // entry is rendered on its own, so when the text on the page is the
    // end (or the start) of what came, the rest is whole entries.
    const part = shownHtml && j.html.length > shownHtml.length
      ? (j.html.endsWith(shownHtml) ? "above" : j.html.startsWith(shownHtml) ? "below" : "") : "";
    if (part) {
      const t = document.createElement("template");
      t.innerHTML = part === "above" ? j.html.slice(0, j.html.length - shownHtml.length)
                                     : j.html.slice(shownHtml.length);
      hist.querySelectorAll(".user.pending").forEach((e) => e.remove());   // showPending puts them back, last
      if (part === "above") hist.prepend(t.content); else hist.append(t.content);
      shownHtml = j.html;
      typeset(hist);     // only what is new: what it has done it leaves alone
      applyDetailed();
      applyAll();
    } else if (j.html !== shownHtml && histMerge(j.html)) {
      // A session at work has moved on since its copy was kept: the last
      // screenful is not the same thirty entries, and neither end of it is
      // what is up. Entries that are the same stay as they are.
      shownHtml = j.html;
      typeset(hist);
      applyDetailed();
      applyAll();
    } else if (j.html !== shownHtml) {
      shownHtml = j.html;
      hist.innerHTML = j.html;
      if (had) hist.querySelectorAll("details.e").forEach((d, i) => {
        if (open.has(i)) d.open = true;
      });
      typeset(hist);
      applyDetailed();   // the reading view re-opens what the refresh replaced
      applyAll();        // an explicit expand/collapse survives the refresh
    }
    showPending();     // at once, so they do not blink out
    settlePending();   // then against what the transcript recorded
    goalOffers();      // a goal the agent proposes gets its Set goal button
    tellOffers();      // and a message it proposes for another session, its Send button
    // First load lands on the tail; remember where that window starts so
    // every later poll asks for the same anchor onwards.
    lastTotal = j.total || 0;
    if (first === null) {
      first = Math.max(0, (j.total || 0) - QUICK);
      firstPaintDone();
      if (first > 0) setTimeout(older, 0);    // the rest of the window, behind it
    }
    more = (j.from !== null && j.from !== undefined) ? j.from : (j.more || 0);
    const hid = hist.querySelectorAll('.e[data-k="tool"], .e[data-k="out"],'
                                     + ' .e[data-k="env"]').length;
    meta.textContent = (j.total || 0) + " items"
      + (more ? " · " + more + " older" : "")
      + (hid && !noiseBox.checked ? " · " + hid + " hidden" : "");
    if (pinEnd) histToEnd(); else if (atBottom) hist.scrollTop = hist.scrollHeight;
  } catch (e) { meta.textContent = "disconnected"; }
}

// Scroll up to backfill, the way Claude Code does it: the terminal has no
// scrollback, so older turns come from the transcript on demand rather than
// from the pty. Anchor on scrollHeight so the view does not jump when older
// entries are prepended above what you are reading.
async function older() {
  if (loadingOlder || !more || !FILE) return;
  loadingOlder = true;
  meta.textContent = "loading older…";
  const before = hist.scrollHeight, top = hist.scrollTop;
  first = Math.max(0, first - PAGE);
  await tick(true);
  if (pinEnd) histToEnd(); else hist.scrollTop = top + (hist.scrollHeight - before);
  loadingOlder = false;
}
hist.addEventListener("scroll", () => {
  if (hist.scrollTop < 60) older();
});

tick(); setInterval(tick, 5000);
// expand/collapse all. null = leave entries as the renderer set them, which
// is conversation open and tool calls closed.
// null = as the renderer set it (conversation open, tool calls shut);
// true/false = all; "ess" = only what carries the thread — the questions and
// the message that ends each turn, which is where codex says what came of it.
__STAMPJS__
stampHover(hist);
let allState = null;
function applyAll() {
  if (allState === null) return;
  hist.querySelectorAll("details.e").forEach((d) => {
    d.open = allState === "ess" ? d.dataset.ess === "1" : allState;
  });
}
document.getElementById("exp").onclick = () => { allState = true; applyAll(); };
document.getElementById("ess").onclick = () => { allState = "ess"; applyAll(); };
document.getElementById("col").onclick = () => { allState = false; applyAll(); };

// Tool calls, their output and the environment blob: off unless asked for,
// remembered per browser so it is a decision made once.
const noiseBox = document.getElementById("noise");
try { noiseBox.checked = localStorage.getItem("roost.noise") === "1"; }
catch (e) { /* private mode */ }
// Machinery is dropped by the server, so PAGE counts messages. Asking for
// it back is a refetch, not a class toggle.
function convArg() { return noiseBox.checked ? "" : "&conv=1"; }

function applyNoise() {
  hist.classList.toggle("noise", noiseBox.checked);
  lastTotal = -1;          // the count means something different now
  first = null;            // and so does the window anchor
  if (typeof tick === "function") tick(true);
  try { localStorage.setItem("roost.noise", noiseBox.checked ? "1" : "0"); }
  catch (e) { /* not fatal */ }
}
noiseBox.onchange = applyNoise;
applyNoise();

// Detailed off is the reading view: every entry is opened so its text shows,
// and CSS hides the summary line. It has to run after each render, because
// the open flag lives on elements the refresh replaces.
const detBox = document.getElementById("detailed");
try { detBox.checked = localStorage.getItem("roost.detailed") === "1"; }
catch (e) { /* private mode */ }
function applyDetailed() {
  hist.classList.toggle("detailed", detBox.checked);
  if (!detBox.checked)
    hist.querySelectorAll("details.e").forEach((d) => { d.open = true; });
  syncControls();
  try { localStorage.setItem("roost.detailed", detBox.checked ? "1" : "0"); }
  catch (e) { /* not fatal */ }
}
detBox.onchange = applyDetailed;

// Markdown is rendered on the server, so switching it needs a refetch rather
// than a class toggle. Default on: tables and bold are most of why the
// transcript is worth reading at all.
const mdBox = document.getElementById("mdbox");
try {
  const v = localStorage.getItem("roost.md");
  if (v !== null) mdBox.checked = v === "1";
} catch (e) { /* private mode */ }
mdBox.onchange = () => {
  try { localStorage.setItem("roost.md", mdBox.checked ? "1" : "0"); }
  catch (e) { /* not fatal */ }
  tick(true);
};

// expand/essential/collapse act on open state, which the reading view does
// not have; the checkboxes belong to the history tab either way.
function syncControls() {
  const onTerm = hist.classList.contains("gone");
  for (const el of [expBtn, colBtn, document.getElementById("ess")])
    el.classList.toggle("gone", onTerm || !detBox.checked);
  // The options live behind the cog, and both belong to the web view only.
  const cog = document.getElementById("cog");
  cog.classList.toggle("gone", onTerm);
  document.getElementById("modes").classList.toggle("gone", onTerm);
  document.getElementById("opts").classList.toggle(
    "gone", onTerm || cog.getAttribute("aria-expanded") !== "true");
}
document.getElementById("cog").addEventListener("click", () => {
  const cog = document.getElementById("cog");
  const open = cog.getAttribute("aria-expanded") !== "true";
  cog.setAttribute("aria-expanded", open ? "true" : "false");
  cog.classList.toggle("on", open);
  syncControls();
});

// Terminal and history are two views of the same session, one at a time.
// Terminal is the default: this page exists to type into codex, and the
// history is what you consult. The iframe is hidden rather than removed, so
// switching tabs never drops the websocket or re-attaches dtach.
const term = document.getElementById("term");
const tabTerm = document.getElementById("tterm");
const tabHist = document.getElementById("thist");
const expBtn = document.getElementById("exp");
const colBtn = document.getElementById("col");

var termReady = false;       // var: read by show() before the script reaches it
window.addEventListener("resize", () => {
  document.body.style.setProperty("--hdr",
    Math.round(document.querySelector("header").getBoundingClientRect().bottom) + "px");
});
function show(which) {
  const t = which === "term";
  // The tab lives in the URL, so a refresh, a bookmark or a link back comes
  // up on the view you were reading. The web view is the default, so only
  // the terminal is written down.
  try {
    const u = new URL(window.location);
    if (t) u.searchParams.set("tab", "term");
    else u.searchParams.delete("tab");
    history.replaceState(null, "", u);
  } catch (e) { /* not fatal */ }
  // Never display:none -- see #term.behind. Its top follows the header,
  // which wraps to a different height on a phone than on a desktop.
  document.body.style.setProperty("--hdr",
    Math.round(document.querySelector("header").getBoundingClientRect().bottom) + "px");
  term.classList.toggle("behind", !t);
  hist.classList.toggle("gone", t);
  sayForm.classList.toggle("gone", t);
  tabTerm.classList.toggle("on", t);
  tabHist.classList.toggle("on", !t);
  // expand/collapse act on the transcript, so they only belong to that tab.
  syncControls();
  if (t) {
    // Not during the first show(): that runs above the declarations
    // startTerm reaches, and the end of the script starts it then anyway.
    if (termReady) startTerm();
    termToEnd();
    return;
  }
  tick(true).then(() => { if (atBottom) hist.scrollTop = hist.scrollHeight; });
  if (termReady) pollAsk();          // the script has run past its declarations
}
tabTerm.onclick = () => show("term");
tabHist.onclick = () => show("hist");
// A session opens on the web view; ?tab=term asks for the terminal. An old
// ?tab=hist link lands on the web view all the same.
const START = new URLSearchParams(location.search).get("tab") === "term"
            ? "term" : "hist";
// After the controls it reaches: syncControls() touches expBtn and colBtn,
// which are const and would still be in the dead zone further up.
applyDetailed();
show(START);

// ------------------------------------------------- recent sessions, kept ready
// A swipe to another session opened an empty page that then loaded: a second
// or two of nothing on a phone, for a session looked at a minute ago. So the
// conversations of the sessions seen lately are kept in this tab, and kept
// up while the page is open -- the screenful a first load would bring, the
// same request. A page opened on one of them draws it at once, then loads
// as it always did; a swipe shows it coming in under the finger.
//
// Kept as what the server sent, not as pages left running behind this one:
// a session's page claims its terminal, and claiming takes it from whoever
// is reading it -- five pages in the background would take five terminals
// from another device. (The browser's own prerendering would do just that,
// and is off wherever a debugger is attached, so no test could see it work.)
//
// Bounded, so a phone is not made to carry it: the PRE_MAX sessions seen
// most recently, each for PRE_AGE after it was last looked at, and nothing
// larger than PRE_CAP. In sessionStorage -- this tab's, gone with it. Which
// sessions were seen is in localStorage, a name and a time each, since a
// card opens in a tab of its own. The dashboard's cog turns it off
// (roost.pre = "0"): then nothing is fetched or kept, and a swipe opens
// the empty page it used to.
const PRE_MAX = 5, PRE_AGE = 3600e3, PRE_CAP = 400000, PRE_EVERY = 20000;
const SNAP = "roost.snap.";
function preOn() {
  try { return localStorage.getItem("roost.pre") !== "0"; } catch (e) { return false; }
}
// {view: when last looked at}, the hour's only.
function preSeen() {
  let all = {};
  try { all = JSON.parse(localStorage.getItem("roost.seen") || "{}") || {}; } catch (e) {}
  const now = Date.now(), fresh = {};
  for (const k of Object.keys(all))
    if (typeof all[k] === "number" && now - all[k] < PRE_AGE && now >= all[k] - 60000) fresh[k] = all[k];
  return fresh;
}
function preMark() {
  const seen = preSeen();
  seen[VIEW] = Date.now();
  const keep = {};
  Object.keys(seen).sort((a, b) => seen[b] - seen[a]).slice(0, PRE_MAX + 1)
    .forEach((k) => { keep[k] = seen[k]; });
  try { localStorage.setItem("roost.seen", JSON.stringify(keep)); } catch (e) {}
}
// The sessions to keep ready: not this one, newest first.
function preOthers() {
  const seen = preSeen();
  return Object.keys(seen).filter((k) => k !== VIEW)
    .sort((a, b) => seen[b] - seen[a]).slice(0, PRE_MAX);
}
// Drawn with the page's own switches, so it is only good under the same ones.
function snapFlags() { return (mdBox.checked ? "m" : "-") + (noiseBox.checked ? "n" : "-"); }
function snapDrop(view) { try { sessionStorage.removeItem(SNAP + view); } catch (e) {} }
function snapGet(view) {
  if (!preOn() || !(view === VIEW || preOthers().includes(view))) return null;
  try {
    const s = JSON.parse(sessionStorage.getItem(SNAP + view) || "null");
    return s && typeof s.html === "string" && s.flags === snapFlags() ? s : null;
  } catch (e) { return null; }
}
function snapPut(view, s) {
  const v = JSON.stringify(s);
  if (v.length > PRE_CAP) { snapDrop(view); return; }
  try { sessionStorage.setItem(SNAP + view, v); }
  catch (e) { snapPrune(true); }           // full: start over rather than keep half
}
// Out with whatever is no longer among the sessions kept: seen over an hour
// ago, pushed out by newer ones, or all of it once this is turned off.
function snapPrune(all) {
  const keep = all || !preOn() ? [] : preOthers().concat([VIEW]);
  try {
    for (let i = sessionStorage.length - 1; i >= 0; i--) {
      const k = sessionStorage.key(i);
      if (k && k.startsWith(SNAP) && !keep.includes(k.slice(SNAP.length))) sessionStorage.removeItem(k);
    }
  } catch (e) {}
}
// What the page does to a conversation it has just put up.
function histDress(el) {
  typeset(el);
  if (!detBox.checked) el.querySelectorAll("details.e").forEach((d) => { d.open = true; });
}
// This page's own copy, up before anything is asked of the server. Only for
// a session seen within the hour -- asked before this visit is written down.
(function snapShow() {
  snapPrune();
  if (!preOn()) return;
  const s = preSeen()[VIEW] ? snapGet(VIEW) : null;
  preMark();
  if (!s || (FILE && s.file !== FILE)) return;
  hist.innerHTML = s.html;
  shownHtml = s.html;
  hist.dataset.snap = "1";
  histDress(hist);
  holdEnd(6000);
})();
// Kept up behind the page: each of the others is asked how long its
// conversation is now -- sixty bytes -- and fetched again only when that
// has changed. One at a time, never while the page is hidden, and not on a
// connection its owner has asked to be spared.
(function preKeep() {
  const files = {};                        // view -> {file, at}: where its transcript is
  let busy = false;
  const ask = async (url) => (await fetch(url, { cache: "no-store" })).json();
  async function one(view) {
    let f = files[view];
    if (!f || Date.now() - f.at > 300e3) {
      const j = await ask("api/transcript?name=" + encodeURIComponent(view));
      f = files[view] = { file: j.file || "", at: Date.now() };
    }
    if (!f.file) { snapDrop(view); return; }
    const base = "api/codex?file=" + encodeURIComponent(f.file);
    const old = snapGet(view);
    if (old && old.file === f.file && (await ask(base + "&count=1" + convArg())).total === old.total) return;
    const j = await ask(base + "&items=" + QUICK + "&md=" + (mdBox.checked ? "1" : "0") + convArg());
    if (j.error || typeof j.html !== "string") { delete files[view]; return; }
    snapPut(view, { file: f.file, html: j.html, total: j.total || 0, flags: snapFlags() });
  }
  async function round() {
    if (busy || document.hidden) return;
    snapPrune();
    // Only where there is a swipe to be ready for: with a mouse a session
    // is opened from the dashboard, in a tab that has none of this.
    if (!COARSE) return;
    if (!preOn() || (navigator.connection && navigator.connection.saveData)) return;
    busy = true;
    for (const view of preOthers()) { try { await one(view); } catch (e) {} }
    busy = false;
  }
  firstPaint.then(() => setTimeout(round, 1200));
  setInterval(round, PRE_EVERY);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    if (preOn()) preMark();                // looked at again: its hour starts over
    round();
  });
})();

// Scroll the terminal to the newest output. xterm.js keeps its own scrolling
// viewport inside the iframe, so this reaches into that element directly
// rather than through ttyd's JS, which does not expose the terminal.
// Same origin and port, so the reach is allowed.
function viewport() {
  try {
    return term.contentDocument
        && term.contentDocument.querySelector(".xterm-viewport");
  } catch (e) { return null; }   // not loaded yet
}
function termToEnd() {
  const v = viewport();
  if (v) v.scrollTop = v.scrollHeight;
}

// dtach redraws the pane on attach (-r winch), and that redraw lands in
// pieces over the first few seconds — one scroll on load would fire before
// the output it is supposed to scroll past. Nudge it repeatedly at first,
// then let the observer below take over.
function chaseEnd() {
  let n = 0, mine = -1;
  const startedAt = Date.now();
  const id = setInterval(() => {
    tuneTerminal();
    // Give up the moment the reader takes over. Standing down for 1.2s and
    // then yanking again is worse than not chasing at all: it fights every
    // scroll for the whole five seconds.
    if (termTouching || lastTermTouch > startedAt) { clearInterval(id); return; }
    const v = viewport();
    // And give up on the evidence rather than on being told. A wheel over
    // the terminal lands on .xterm-screen, which is a SIBLING of the
    // scrolling element -- so a listener on the viewport never hears it and
    // lastTermTouch stays where it was while the view is being scrolled.
    // The position does not lie: if it is above where this left it, someone
    // moved it, and chasing the end from here is yanking it back.
    if (v && mine >= 0 && v.scrollTop < mine - 8) { clearInterval(id); return; }
    termToEnd();
    if (v) mine = v.scrollTop;
    if (++n > 20) clearInterval(id);
  }, 250);
}
// xterm keeps 1000 lines and throws the rest away, which is about fifteen
// page-ups and then the conversation simply stops. ttyd never sets the
// option, and raising it there would mean restarting ttyd -- which would
// take down the dtach masters it fathered, and those masters ARE the
// sessions. The live instance takes it just as well, so it is set from out
// here, as early as the terminal exists and before its first output.
const SCROLLBACK = 20000;
function setScrollback() {
  try {
    const x = term.contentWindow && term.contentWindow.term;
    if (!x || !x.options) return false;
    if (x.options.scrollback !== SCROLLBACK) x.options.scrollback = SCROLLBACK;
    return true;
  } catch (e) { return false; }
}
// ttyd builds the terminal some time after the frame loads, so this waits
// for it rather than assuming it. Twenty milliseconds apart for three
// seconds: the cost is a property read, and losing the race means losing
// the top of the conversation.
function chaseScrollback(n) {
  if (setScrollback() || (n || 0) > 150) return;
  setTimeout(() => chaseScrollback((n || 0) + 1), 20);
}
term.addEventListener("load", () => chaseScrollback(0));
chaseScrollback(0);

term.addEventListener("load", chaseEnd);
if (term.contentDocument && term.contentDocument.readyState === "complete") chaseEnd();

// --- paths in the terminal become links --------------------------------
// A path in the transcript has been a link for a while; the same path in
// the terminal was just text, and a path on a phone is not something you
// retype. ttyd keeps its xterm instance at window.term and the iframe is
// same-origin, so an extra link provider can be registered from out here
// without patching ttyd or rewriting its stream.
//
// Only under the roots the file viewer will actually serve: underlining a
// path that opens nothing is worse than leaving it as text.
const FILE_ROOTS = __ROOTDIRS__, HOME = __HOME__, CWD = __CWD__;
const TERM_PATH = /(?:~|[/])[A-Za-z0-9._+@%-]*(?:[/][A-Za-z0-9._+@%~-]+)+[/]?/g;
// Built rather than written: a quote inside a quoted string in a template
// that is itself a Python string loses an escape on the way out.
const TRAILING = ".,;:!?)]}>" + String.fromCharCode(34, 39);

// The extensions worth offering. Deliberately a list rather than "a dot and
// some letters": that matched "0.5", "e.g" and every version number on the
// screen, and a terminal underlined half its own output.
const TERM_EXT = ("md|markdown|txt|rst|tex|json|jsonl|yaml|yml|toml|csv|tsv|"
                  + "ini|cfg|conf|lock|log|py|js|mjs|ts|tsx|jsx|sh|bash|c|h|"
                  + "cpp|hpp|rs|go|java|rb|pl|sql|html|css|xml|patch|diff|"
                  + "lean|hs|ml|mli|nix|tf|proto|jl|kt|swift|scala|bib|sty|"
                  + "sv|vhd|zig|ipynb|"
                  + "png|jpg|jpeg|gif|svg|webp|pdf");
// A bare name or a relative path: the directory part is optional and
// greedy, so "Added tmp/codex-01a06fd2-t42/.../NOTES.md" links the
// whole path rather than just its last component.
const TERM_NAME = new RegExp(
  "\\\\b(?:[A-Za-z0-9][A-Za-z0-9._+-]*/)*"
  + "[A-Za-z0-9][A-Za-z0-9._+-]*\\\\.(?:" + TERM_EXT + ")\\\\b", "g");

const nameCache = new Map();         // name or relative path -> absolute, or ""

function resolveName(name) {
  if (nameCache.has(name)) return Promise.resolve(nameCache.get(name));
  const u = new URL("api/find", document.baseURI);
  u.searchParams.set("name", name);
  u.searchParams.set("base", CWD);
  return fetch(u.href)
    .then((r) => (r.ok ? r.json() : null))
    .then((j) => {
      const hit = (j && j.path) || "";
      nameCache.set(name, hit);
      return hit;
    }, () => "");
}

function openPath(abs) {
  // Absolute, from this page's own base. A relative URL here resolved
  // against the IFRAME -- the click starts inside ttyd, even though this
  // function belongs to the page around it -- and "file?path=..." became
  // "/term/file?path=...", which is ttyd's 404 rather than the viewer.
  const u = new URL("file", document.baseURI);
  u.searchParams.set("path", abs);
  const w = window.open(u.href, "_blank");
  if (!w) window.location = u.href;
}

function underRoot(p) {
  for (const r of FILE_ROOTS) if (p === r || p.indexOf(r + "/") === 0) return true;
  return false;
}

function addPathLinks(win) {
  let t = null;
  try { t = win && win.term; } catch (e) { return false; }   // not loaded yet
  if (!t || !t.registerLinkProvider || t._roostPaths) return !!(t && t._roostPaths);
  t._roostPaths = true;
  t.registerLinkProvider({
    provideLinks(y, cb) {
      try { findLinks(t, y, cb); }
      catch (e) { cb(undefined); }     // never leave xterm mid-gesture
    },
  });
  return true;
}

function findLinks(t, y, cb) {
      const buf = t.buffer.active;
      let first = y - 1;
      if (!buf.getLine(first)) { cb(undefined); return; }
      // A path wraps at the edge of a narrow terminal — which on a phone is
      // most of them — so the whole logical line is what gets searched, and
      // a match is mapped back to the row and column it started on.
      while (first > 0 && buf.getLine(first).isWrapped) first--;
      const rows = [];
      for (let r = first; ; r++) {
        const ln = buf.getLine(r);
        if (!ln) break;
        rows.push(ln.translateToString(false));
        const nx = buf.getLine(r + 1);
        if (!nx || !nx.isWrapped) break;
      }
      const text = rows.join("");
      const offs = [];
      let acc = 0;
      for (const r of rows) { offs.push(acc); acc += r.length; }
      const at = (i) => {
        for (let k = rows.length - 1; k >= 0; k--)
          if (i >= offs[k]) return { x: i - offs[k] + 1, y: first + k + 1 };
        return { x: 1, y: first + 1 };
      };
      const out = [], taken = [];
      TERM_PATH.lastIndex = 0;
      let m;
      while ((m = TERM_PATH.exec(text))) {
        let hit = m[0];
        // The full stop that ends the sentence is not part of the name.
        while (hit && TRAILING.indexOf(hit[hit.length - 1]) >= 0)
          hit = hit.slice(0, -1);
        if (hit.length < 4) continue;
        const abs = hit[0] === "~" ? HOME + hit.slice(1) : hit;
        if (!underRoot(abs)) continue;
        taken.push([m.index, m.index + hit.length]);
        out.push({
          range: { start: at(m.index), end: at(m.index + hit.length - 1) },
          text: abs,
          activate() { openPath(abs); },
        });
      }
      // Bare names next -- "Added DESIGN-NOTES.md (+91 -0)". A name with
      // no folder on it means nothing by itself, so the server resolves it
      // against the folder this session runs in (and the folders below it,
      // the same search the transcript's links use). Answers are cached,
      // misses included: an unhelpful name should cost one request, not one
      // per hover.
      const pend = [];
      if (CWD) {
        TERM_NAME.lastIndex = 0;
        while ((m = TERM_NAME.exec(text))) {
          const name = m[0], from = m.index, to = from + name.length;
          if (taken.some((t) => from < t[1] && to > t[0])) continue;
          pend.push({ name: name, from: from, to: to });
        }
      }
      if (!pend.length) { cb(out.length ? out : undefined); return; }
      Promise.all(pend.map((q) => resolveName(q.name))).then((paths) => {
        pend.forEach((q, i) => {
          const abs = paths[i];
          if (!abs) return;
          out.push({
            range: { start: at(q.from), end: at(q.to - 1) },
            text: abs,
            activate() { openPath(abs); },
          });
        });
        cb(out.length ? out : undefined);
      }, () => cb(out.length ? out : undefined));
}

// --- reading width -----------------------------------------------------
// The document viewer's three widths, with its buttons and its stored
// choice: a line that runs the whole of a wide window is as hard to follow
// in a conversation as in a document, and one choice covers both. Only the
// transcript moves; the terminal is a grid and takes whatever it is given,
// so the buttons are on the web tab only.
const widthBtn = { read: document.getElementById("readbtn"),
                   mid: document.getElementById("midbtn"),
                   wide: document.getElementById("widebtn") };
let width = "read";
try {
  const w = localStorage.getItem("roost.width");
  if (w === "read" || w === "mid" || w === "wide") width = w;
} catch (e) {}
function paintWidth() {
  document.body.classList.toggle("mid", width === "mid");
  document.body.classList.toggle("wide", width === "wide");
  for (const k in widthBtn) widthBtn[k].classList.toggle("on", k === width);
}
paintWidth();
for (const k in widthBtn) widthBtn[k].onclick = () => {
  width = k;
  try { localStorage.setItem("roost.width", k); } catch (e) {}
  paintWidth();
};

// --- staying connected -------------------------------------------------
// The terminal's websocket is relayed through roost, so every roost restart
// takes it down. ttyd tries to come back on its own, but badly for this
// case: its retry is immediate and unconditional, so the socket it opens
// while the server is still down fails -- and its error handler sets
// doReconnect = false. The terminal then parks on "Press ⏎ to Reconnect"
// and stays there. Waiting for a person to press a key is not a reconnect.
//
// So this watches from out here. It polls the server, and brings the frame
// back when the server has returned, or has returned as a DIFFERENT server,
// which is what a restart makes it -- that second test catches a restart
// quick enough that no poll ever saw it down. dtach still holds the
// session, so what comes back is the same screen.
let lastServerId = null, serverDown = false, lastRevive = 0;
const linkChip = document.getElementById("link");

function termOverlayText() {
  // ttyd's overlay is a bare <div> appended to the terminal element, with
  // no class of its own; its text is the whole of its state.
  try {
    const el = term.contentDocument && term.contentDocument.querySelector(".xterm");
    if (!el) return "";
    for (const n of el.children)
      if (n.tagName === "DIV" && !n.className) return n.textContent || "";
  } catch (e) {}
  return "";
}

function reviveTerm() {
  // Not while another page is reading it. Being disconnected is the point
  // of standing down, so bringing the connection back is the watchdog
  // undoing the handover -- and then the reader poll pauses it again, and
  // the two take turns for as long as both pages are open.
  if (typeof standingDown !== "undefined" && standingDown) return;
  if (Date.now() - lastRevive < 5000) return;   // one attempt at a time
  lastRevive = Date.now();
  try { term.contentWindow.location.reload(); }
  catch (e) { term.src = term.src; }            // cross-document: reload it
}

async function watchLink() {
  let j = null;
  try {
    const r = await fetch("api/ping", { cache: "no-store" });
    j = r.ok ? await r.json() : null;
  } catch (e) { j = null; }
  if (!j) {
    serverDown = true;
    linkChip.classList.remove("gone");
    return;
  }
  const restarted = lastServerId !== null && j.id !== lastServerId;
  const wasDown = serverDown;
  lastServerId = j.id;
  serverDown = false;
  // A different build is page code this open tab does not have. A deploy
  // revives the terminal frame but never this script, so a phone kept
  // running the old one -- a gesture already removed from the server still
  // switching tabs -- until somebody thought to reload by hand. Reload,
  // once per build: the draft is in storage and the tab is in the address.
  if (j.build && j.build !== BUILD) {
    // (Also asked the moment the tab is looked at again, below: a tab in
    // the background has its timers slowed or frozen, and one came back
    // showing the old page well after a deploy.)
    let tried = "";
    try { tried = sessionStorage.getItem("roost-reload-for") || ""; } catch (e) {}
    if (tried !== j.build) {
      try { sessionStorage.setItem("roost-reload-for", j.build); } catch (e) {}
      location.reload();
      return;
    }
  }
  // Stuck on ttyd's own dead end, whatever the server has been doing.
  const stuck = /Reconnect|Connection Closed/.test(termOverlayText());
  if (wasDown || restarted || stuck) {
    linkChip.classList.remove("gone");
    reviveTerm();
    setTimeout(() => linkChip.classList.add("gone"), 1500);
  } else {
    linkChip.classList.add("gone");
  }
}
setInterval(watchLink, 4000);
// At once on coming back to the tab, or back to the page from history: the
// interval does not run while a browser has the tab frozen or throttled, so
// a deploy reached a tab only some time after it was looked at again.
document.addEventListener("visibilitychange", () => { if (!document.hidden) watchLink(); });
window.addEventListener("pageshow", (e) => { if (e.persisted) watchLink(); });
watchLink();

// --- copying out of the terminal ---------------------------------------
// ttyd runs xterm with the webgl renderer, so what is on screen is painted,
// not markup: there is no DOM text for the browser to select, which is why
// the right-click Copy is greyed out and why Ctrl-C goes to the program as
// an interrupt rather than to the clipboard. xterm keeps its own selection,
// though, and hands it over on request -- so copying is a thing this page
// has to do, not something the browser can be left to.
//
// Select with the mouse as usual, then Ctrl-Shift-C.

function termSelection() {
  try {
    const t = term.contentWindow && term.contentWindow.term;
    return (t && t.getSelection && t.getSelection()) || "";
  } catch (e) { return ""; }
}

function mouseGrabbed() {
  // Claude Code turns on mouse reporting so it can handle clicks itself.
  // xterm then hands the drag to the program instead of selecting with it --
  // which is why a codex terminal selects on a plain drag and a Claude one
  // does not. Shift is the documented way past it.
  try {
    const t = term.contentWindow && term.contentWindow.term;
    const m = t && t.modes && t.modes.mouseTrackingMode;
    return !!m && m !== "none";
  } catch (e) { return false; }
}

async function copySelection() {
  const text = termSelection();
  if (!text) {
    flashCopy(mouseGrabbed() ? "select with shift-drag" : "nothing selected");
    return;
  }
  try {
    await navigator.clipboard.writeText(text);
    flashCopy("copied " + text.length + " chars");
  } catch (e) {
    // No clipboard permission (an insecure context, or a browser that wants
    // a gesture it did not see): fall back to the old trick.
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (err) {}
    ta.remove();
    flashCopy(ok ? "copied " + text.length + " chars" : "could not copy");
  }
}

// Short notices ("copied 40 chars", "refreshing…") in a toast. They used to
// rewrite the copy button's label; the button is gone from the bar.
let toastEl = null, toastTimer = null;
function flashCopy(msg, ms) {
  if (!toastEl) {
    toastEl = document.createElement("div");
    toastEl.className = "toast";
    document.body.appendChild(toastEl);
  }
  toastEl.textContent = msg;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    if (toastEl) { toastEl.remove(); toastEl = null; }
  }, ms || 1800);
}

// Copying out of the terminal is keyboard-only, deliberately. Intercepting
// presses -- so a plain drag would select while a program had the mouse, and
// a right-click would offer Copy -- grabbed the compatibility mouse events a
// phone's tap produces as well, and broke scrolling and focus on the phone
// more than once. Select with shift-drag, which is what xterm documents for
// a program that has the mouse, then Ctrl-C or Ctrl-Shift-C.
function bindCopyKey(win) {
  try {
    const d = win && win.document;
    if (!d || d._roostCopyKey) return false;
    d._roostCopyKey = true;
    d.addEventListener("keydown", (e) => {
      if (e.ctrlKey && e.shiftKey && (e.key === "C" || e.key === "c")) {
        e.preventDefault();
        e.stopPropagation();
        copySelection();
        return;
      }
      // Plain Ctrl-C copies when there is something to copy and interrupts
      // when there is not. A terminal that always interrupts is correct and
      // useless; one that always copies cannot stop a runaway program.
      if (e.ctrlKey && !e.shiftKey && !e.altKey && !e.metaKey
          && (e.key === "c" || e.key === "C") && termSelection()) {
        e.preventDefault();
        e.stopPropagation();
        copySelection();
      }
    }, true);
    return true;
  } catch (e) { return false; }
}

// --- pasting a picture -------------------------------------------------
// xterm pastes text and nothing else: its paste handler reads text/plain and
// stops, so an image on the clipboard has never reached a browser terminal.
// The image is uploaded instead, and its path typed into the session without
// a newline -- the agent reads files, so a path is the form it can act on,
// and you get to say what to do with it before pressing Enter.
//
// Any file, not only a picture: a PDF or a log is read from its path just the
// same. Only pictures were taken here, so a PDF pasted or dropped on the
// terminal went nowhere, without a word.
async function sendImage(file) {
  if (!file) return;
  const m = /\\.([A-Za-z0-9]{1,8})$/.exec(file.name || "");
  const label = (file.type || "").indexOf("image/") === 0 ? "picture" : file.name || "file";
  flashCopy("sending " + label + "…", 600000);
  try {
    const j = await uploadFile("api/paste?name=" + encodeURIComponent(NAME)
                               + (m ? "&ext=" + m[1].toLowerCase() : ""), file,
                               (l, t) => flashCopy(progressText(label, l, t)[1], 600000));
    if (j.path) {
      flashCopy("pasted " + j.path.split("/").pop());
      show("term");                     // watch it land
    } else {
      flashCopy(j.error || "could not send", 6000);
    }
  } catch (e) {
    flashCopy("could not send: " + e.message, 6000);
  }
}

function imageFrom(ev) {
  const items = (ev.clipboardData && ev.clipboardData.items) || [];
  for (const it of items)
    if (it.kind === "file")
      return it.getAsFile();
  return null;
}

function handlePaste(ev) {
  const f = imageFrom(ev);
  if (!f) return;                       // text: xterm's business, not ours
  ev.preventDefault();
  ev.stopPropagation();
  // On the history tab the picture belongs to the message being written,
  // not straight into the terminal's composer.
  if (!sayForm.classList.contains("gone")) { addPic(f); return; }
  sendImage(f);
}

document.addEventListener("paste", handlePaste, true);

function bindPaste(win) {
  try {
    const d = win && win.document;
    if (!d || d._roostPaste) return false;
    d._roostPaste = true;
    d.addEventListener("paste", handlePaste, true);
    // A file dragged onto the terminal: uploaded and its path typed, as a
    // paste is. Without this the browser took the drop itself.
    d.addEventListener("dragover", (e) => {
      if ([...(e.dataTransfer && e.dataTransfer.items || [])].some((it) => it.kind === "file"))
        e.preventDefault();
    }, true);
    d.addEventListener("drop", (e) => {
      const fs = [...(e.dataTransfer && e.dataTransfer.files || [])];
      if (!fs.length) return;
      e.preventDefault();
      e.stopPropagation();
      fs.forEach(sendImage);
    }, true);
    return true;
  } catch (e) { return false; }
}


// --- telling the dashboard what this screen is showing -------------------
// A codex session that has stopped to ask something looks exactly like one
// that has finished: the transcript stops growing either way, and codex
// records no event for the question. The screen is the only place it exists.
//
// This reads the screen -- not the private files behind it, which are
// codex's own business and change without notice -- and it reads it from
// out here rather than from inside the terminal's data path. The relay in
// the server carries the same bytes and could be tapped instead, with the
// same coverage (both need a tab open), but a bug in a reader must not be
// able to break the terminal it is reading.
//
// Nothing polls. xterm says when the screen changed; that is debounced, and
// only the last dozen rows of the VIEWPORT are looked at -- not the
// scrollback. A report goes out only when the answer changes.
const ASKING = [
  "\\\\([yY]/[nN]\\\\)", "\\\\[[yY]/[nN]\\\\]",
  "\\\\b[yY]\\\\s*/\\\\s*[nN]\\\\b",
  "\\\\bdo you (?:want|trust|wish)\\\\b",
  "\\\\ballow\\\\b[^?]*\\\\?", "\\\\bapprove\\\\b",
  "\\\\bpress\\\\s+(?:enter|y)\\\\b",
  "(?:^|\\\\s)1\\\\.\\\\s[\\\\s\\\\S]{0,80}?(?:^|\\\\s)2\\\\.\\\\s",
  "\\\\bhang tight\\\\b", "\\\\bretry with\\\\b",
].map((p) => new RegExp(p, "i"));
const SCREEN_TAIL = 12;
let screenSaid = null, screenTimer = null;

function screenState(win) {
  const t = win && win.term;
  if (!t || !t.buffer) return null;
  const buf = t.buffer.active;
  const top = buf.viewportY || 0;
  const rows = [];
  for (let y = Math.max(0, top + t.rows - SCREEN_TAIL); y < top + t.rows; y++) {
    const l = buf.getLine(y);
    if (!l) continue;
    const txt = l.translateToString(true).trim();
    if (txt) rows.push(txt);
  }
  // The composer is chrome, not content, and it is always the last line --
  // but codex draws its OPTIONS behind the same marker:
  //     \u203a 1. Retry with a faster model  2. Dismiss and keep waiting
  // Dropping every line that starts with one threw away the question. So a
  // line is chrome only if what follows the marker is the empty placeholder.
  const MARKER = new RegExp("^[\\\\u258c\\\\u2502>\\\\u203a]\\\\s*", "");
  const EMPTY = new RegExp(
      "^(?:ask anything|send a message|type a message|\\\\s*)$", "i");
  while (rows.length) {
    const last = rows[rows.length - 1];
    if (!MARKER.test(last) || !EMPTY.test(last.replace(MARKER, ""))) break;
    rows.pop();
  }
  if (!rows.length) return { asking: false, text: "" };
  const tail = rows.slice(-6).join(" ");
  // Either it looks like a prompt, or the settled screen simply ends on a
  // question -- which is the same thing said in words.
  const asking = ASKING.some((rx) => rx.test(tail))
              || /[?]\\s*$/.test(rows[rows.length - 1]);
  // The question itself: the last line that ends in one, else the last line
  // with words in it.
  let text = "";
  for (let i = rows.length - 1; i >= 0 && !text; i--)
    if (rows[i].indexOf("?") >= 0) text = rows[i];
  return { asking: asking, text: (text || rows[rows.length - 1]).slice(0, 200) };
}

function reportScreen() {
  let w = null;
  try { w = term.contentWindow; } catch (e) { return; }
  const st = screenState(w);
  if (!st) return;
  const key = (st.asking ? "1" : "0") + st.text;
  if (key === screenSaid) return;           // nothing new to say
  screenSaid = key;
  try {
    fetch("api/screen?name=" + encodeURIComponent(NAME),
          { method: "POST", body: JSON.stringify(st) });
  } catch (e) { screenSaid = null; }
}

function watchScreen(win) {
  const t = win && win.term;
  if (!t || !t.onRender || t._roostScreen) return false;
  t._roostScreen = true;
  t.onRender(() => {
    clearTimeout(screenTimer);
    screenTimer = setTimeout(reportScreen, 1500);   // when it settles
  });
  setTimeout(reportScreen, 2000);
  return true;
}

function chasePathLinks() {
  let n = 0;
  const id = setInterval(() => {
    let w = null;
    try { w = term.contentWindow; } catch (e) {}
    const done = addPathLinks(w);
    bindCopyKey(w);
    bindPaste(w);
    watchScreen(w);
    if (done || ++n > 60) clearInterval(id);
  }, 250);
}
term.addEventListener("load", chasePathLinks);
chasePathLinks();

// --- touch scrolling inside the terminal -------------------------------
// ttyd's page is not built for a phone: the viewport scrolls, but the
// browser treats the gesture as ambiguous and there is no feedback when you
// reach the end. Both are fixed from out here by injecting into the iframe
// (same origin), so ttyd itself stays stock.
let termTouching = false, lastTermTouch = 0;

// --- live capture, for when scrolling still misbehaves ------------------
// Off unless the URL says ?trace=1. Records every touch event and samples
// the viewport every 32ms through the gesture and for 2s after the finger
// leaves — which is the whole question: does scrollTop keep moving once you
// let go? Posted to the server as one record per gesture.
let TRACE = location.search.indexOf("trace=1") >= 0;
let traceBuf = [], traceFlush = null, traceSampler = null;



__COPYJS__

const BUILD = "__BUILD__", NAME = "__NAME__";

// --- the message box under the transcript ------------------------------
// Write to the session without the terminal: read the conversation, answer
// under it. The server pastes it in as one block and presses Enter, and
// refuses while the session is stopped on a question -- an Enter would
// answer that, and the highlighted answer is usually yes.
//
// A desktop sends on Enter, with Shift+Enter for a new line, the way chat
// boxes do. A phone's Enter is a new line and the button sends: there is
// no Shift on a phone keyboard. Ctrl/Cmd+Enter sends on either.
const sayText = document.getElementById("saytext");
const saySend = document.getElementById("saysend");
const sayImgs = document.getElementById("sayimgs");
const sayMsgEl = document.getElementById("saymsg");
const sayFile = document.getElementById("sayfile");
const sayAttach = document.getElementById("sayattach");
const COARSE = matchMedia("(pointer: coarse)").matches;

// Text size, behind the cog: A- and A+ step through these, remembered on
// this device. A phone starts a step up -- the reading text was set for a
// desktop and read small on one.
const FS_STEPS = [0.85, 0.95, 1, 1.1, 1.2, 1.35, 1.5, 1.7];
const FS_KEY = "roost.textsize";
let fsIdx = FS_STEPS.indexOf(COARSE ? 1.1 : 1);
try {
  const v = parseFloat(localStorage.getItem(FS_KEY));
  if (FS_STEPS.includes(v)) fsIdx = FS_STEPS.indexOf(v);
} catch (e) {}
function applyTextSize() {
  const s = FS_STEPS[fsIdx];
  document.documentElement.style.setProperty("--fs", String(s));
  document.getElementById("fsval").textContent = Math.round(s * 100) + "%";
  document.getElementById("fsdown").disabled = fsIdx === 0;
  document.getElementById("fsup").disabled = fsIdx === FS_STEPS.length - 1;
}
function stepTextSize(d) {
  fsIdx = Math.max(0, Math.min(FS_STEPS.length - 1, fsIdx + d));
  try { localStorage.setItem(FS_KEY, String(FS_STEPS[fsIdx])); } catch (e) {}
  applyTextSize();
  if (typeof sayGrow === "function") sayGrow();
}
document.getElementById("fsdown").addEventListener("click", () => stepTextSize(-1));
document.getElementById("fsup").addEventListener("click", () => stepTextSize(1));
applyTextSize();

const DRAFT = "roost-say-" + NAME;
let sayPics = [];                       // {path, url} already stored
sayText.placeholder = "message @" + NAME
  + (COARSE ? "" : "  ·  Enter sends, Shift+Enter for a new line");
sayText.setAttribute("enterkeyhint", COARSE ? "enter" : "send");
const sayCount = document.getElementById("saycount");

// Only what needs saying: a refusal or a failure, and an upload's progress
// (written straight to the element). "sending…" and "sent /goal resume"
// went: the bubble, the goal button and the conversation already show it,
// and the line they took under the box lifted the whole bar and dropped it.
// A refusal clears itself after a while rather than staying until something
// else happens to replace it.
let sayNoteTimer = 0;
function sayNote(t, bad) {
  if (t && !bad) return;
  clearTimeout(sayNoteTimer);
  sayMsgEl.textContent = t || "";
  sayMsgEl.classList.toggle("bad", !!bad);
  sayMsgEl.classList.remove("prog");
  if (t) sayNoteTimer = setTimeout(() => {
    if (sayMsgEl.textContent === t) sayNote("");
  }, 12000);
}

// An upload that says how far it has got. fetch cannot report the progress
// of what it sends, so a 31 MB PDF sat under one unchanging "uploading…" for
// as long as it took; XMLHttpRequest can. The file goes as itself, not read
// into memory first.
function uploadFile(url, file, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("POST", url);
    x.setRequestHeader("content-type", file.type || "application/octet-stream");
    x.upload.onprogress = (e) => { if (e.lengthComputable && onProgress) onProgress(e.loaded, e.total); };
    x.onload = () => {
      try { resolve(JSON.parse(x.responseText)); }
      catch (err) { resolve({ error: "the server answered " + x.status }); }
    };
    x.onerror = () => reject(new Error("the connection failed"));
    x.send(file);
  });
}
function sizeText(n) {
  return n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";
}
function progressText(label, loaded, total) {
  const pct = Math.min(100, Math.floor(loaded * 100 / Math.max(1, total)));
  return [pct, "uploading " + label + "… " + pct + "% (" + sizeText(loaded) + " of " + sizeText(total) + ")"];
}
function sayVal() { return sayText.value; }
// Grow with the text, from one line -- the buttons' height -- up to the CSS cap. Only the height is
// touched -- nothing in the box changes while a keyboard is composing.
// Measured only while it is on screen: hidden -- the terminal tab, or the
// page before its first paint -- scrollHeight is 0, and the box stayed 2px
// tall until something was typed into it.
function sayGrow() {
  sayText.style.height = "auto";
  if (!sayText.scrollHeight) return;
  // One line is the CSS minimum, the buttons' height exactly. scrollHeight
  // is a whole number of pixels, and setting it left the box 0.3px taller
  // than the buttons on a phone; past one line it is the only measure.
  // Empty is one line whatever the placeholder does: a long one wraps on a
  // narrow phone at a large text size, and the browser counts it in
  // scrollHeight -- the empty box stood two lines tall beside its buttons.
  const min = parseFloat(getComputedStyle(sayText).minHeight) || 0;
  const h = sayText.scrollHeight + 2;
  sayText.style.height = sayVal() && h > min + 1.5 ? h + "px" : "";
}
// With nothing in the box the button is not dead: it says "Keep going" and
// sends that -- what is said to an agent that has stopped more often than
// anything else, and on a phone it was a word to type and then a button.
// Not while the session is waiting on a question: there it would be an
// answer to the question, and the server would refuse it anyway. And not
// while it is working: it is going, and the button is then a plain Send,
// greyed until there is something typed to send.
const KEEP_GOING = "Keep going";
var ASK_STATE = "";              // what the session last said it is doing
function sayEmpty() {
  return !(sayVal().trim() || sayPics.length || (comments && comments.length));
}
function sayKeep() {
  return sayEmpty() && ASK_STATE !== "working" && ASK_STATE !== "waiting";
}
function sayReady() {
  const keep = sayKeep();
  saySend.textContent = keep ? KEEP_GOING : "Send";
  saySend.classList.toggle("keep", keep);
  saySend.disabled = sayEmpty() && !keep;
}
function saveDraft() {
  try { localStorage.setItem(DRAFT, sayVal()); } catch (e) {}
}
// A forward from another session lands here, in the box, for you to read
// and send -- the server types nothing into the terminal for it. Asked on
// load, every few seconds, and when the page comes back into view; taken
// only when there is one, and taking it is the claim, so a second open
// device does not fill too. Whatever was already in the box stays, above.
async function takeForward() {
  try {
    const peek = await (await fetch("api/draft?name=" + encodeURIComponent(NAME),
                                    { cache: "no-store" })).json();
    if (!peek.waiting) return;
    const got = await (await fetch("api/draft/take?name=" + encodeURIComponent(NAME),
                                   { method: "POST" })).json();
    const d = got && got.draft;
    if (!d || !d.text) return;
    const had = sayVal().trim();
    sayText.value = had ? had + "\\n\\n" + d.text : d.text;
    sayGrow(); sayReady(); saveDraft();
    flashCopy("forwarded from @" + (d.from || "?") + " — in the box, press Send", 5000);
  } catch (e) { /* offline: the draft waits on the server */ }
}
setInterval(takeForward, 4000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) takeForward(); });
takeForward();

// The goal, for codex: what it is now, from its transcript, and a button
// that starts "/goal " in the box -- typed and sent from there, as any
// message is, which codex runs as the command. Asked again after a send.
const goalBar = document.getElementById("goalbar"), goalObj = document.getElementById("goalobj");
const goalSt = document.getElementById("goalst");
function goalAction(st) {
  if (st === "active") return "pause";
  if (["paused", "stalled", "budget-limited", "budget_limited", "limited"].includes(st)) return "resume";
  return "";
}
// From the tap until codex records the change, the button says what it is
// doing -- "pausing…", "resuming…" -- rather than sitting on the old state
// as if the tap had missed. It asks every 1.5s; after 30s with no change it
// says so and shows the state again.
var goalPending = null;          // {from, act, until}
// What happened to a tap, said beside the button for a few seconds -- not in
// the banner, which stayed until something else replaced it.
const goalMsg = document.getElementById("goalmsg");
let goalMsgTimer = 0;
function goalNote(t) {
  clearTimeout(goalMsgTimer);
  goalMsg.textContent = t || "";
  goalMsg.classList.toggle("gone", !t);
  goalObj.classList.toggle("gone", !!t);
  if (t) goalMsgTimer = setTimeout(() => goalNote(""), 8000);
}
function goalShowPending() {
  goalSt.textContent = goalPending.act === "pause" ? "pausing\\u2026" : "resuming\\u2026";
  goalSt.classList.add("busy");
  goalSt.disabled = true;
}
// The whole goal, under the line, on a tap: the line has room for a dozen
// words of it and a goal is a paragraph.
const goalFull = document.createElement("div");
goalFull.id = "goalfull";
goalFull.className = "gone";
document.getElementById("statusrow").after(goalFull);
goalObj.addEventListener("click", () => {
  if (!goalObj.dataset.full) return;
  goalFull.textContent = goalObj.dataset.full;
  goalFull.classList.toggle("gone");
});
goalFull.addEventListener("click", () => goalFull.classList.add("gone"));
// Persistent mode, codex 0.180's own goal: there is no goal to pause, so
// the button stops the turn -- Escape, what its terminal takes -- and, once
// stopped, sends "Keep going". Which of the two it offers follows what the
// session is doing, asked every few seconds (pollAsk).
let goalArm = 0;
function goalPerDraw() {
  if (goalSt.dataset.status !== "persistent" || goalArm || goalSt.classList.contains("busy")) return;
  const working = ASK_STATE === "working";
  goalSt.textContent = "persistent " + (working ? "\\u23f8" : "\\u25b6");
  goalSt.disabled = ASK_STATE === "waiting";
  goalSt.title = working ? "stop what it is working on (Escape, as in the terminal). Persistent mode stays on."
    : "send \\u201cKeep going\\u201d: it works on, in persistent mode";
}
async function goalPerTap() {
  const post = async (url, body) => {
    try {
      const j = await (await fetch(url, { method: "POST", headers: { "content-type": "application/json" },
                                          body: body ? JSON.stringify(body) : undefined })).json();
      return j.error || "";
    } catch (e) { return String(e); }
  };
  if (ASK_STATE === "working") {
    // A second tap: this stops work that may have been hours in the doing.
    if (!goalArm) {
      goalSt.textContent = "stop it?";
      goalSt.classList.add("arm");
      goalArm = setTimeout(() => { goalArm = 0; goalSt.classList.remove("arm"); goalPerDraw(); }, 5000);
      return;
    }
    clearTimeout(goalArm); goalArm = 0;
    goalSt.classList.remove("arm");
    goalSt.classList.add("busy"); goalSt.disabled = true; goalSt.textContent = "stopping\\u2026";
    const err = await post("api/interrupt?name=" + encodeURIComponent(NAME));
    goalNote(err ? "not stopped: " + err : "stopped \\u2014 \\u25b6 or Keep going resumes");
  } else {
    goalSt.classList.add("busy"); goalSt.disabled = true; goalSt.textContent = "resuming\\u2026";
    const err = await post("api/say?name=" + encodeURIComponent(NAME) + SAY_SIDE, { text: "Keep going", images: [] });
    if (err) goalNote("not sent: " + err);
  }
  // The page learns what it is doing from the server, not from the tap.
  setTimeout(async () => { await pollAsk(); goalSt.classList.remove("busy"); goalPerDraw(); }, 2500);
}
// Claude Code's goal (docs/goals.md): a condition it checks before it
// stops, until a second model judges it met. It has no pause -- it is
// active, then achieved or cleared -- so the button on an active one clears
// it, on a second tap: that is what stops the work.
function goalClaudeDraw(g) {
  const active = !!g && g.status === "active";
  const st = g ? (active ? "claudeactive" : "achieved") : "";
  goalObj.textContent = g ? g.objective : "none set";
  goalObj.classList.remove("lost");
  goalObj.classList.toggle("none", !g);
  goalObj.title = g ? "tap to read all of it" : "";
  goalObj.dataset.full = g ? g.objective + (g.reason ? "\\n\\nits last check: " + g.reason : "") : "";
  if (!goalFull.classList.contains("gone")) goalFull.textContent = goalObj.dataset.full;
  if (!goalObj.dataset.full) goalFull.classList.add("gone");
  goalBar.classList.toggle("nogoal", !g);
  const set = document.getElementById("goalset");
  set.dataset.mode = "";
  set.textContent = g ? "change" : "set goal";
  set.classList.remove("gone");
  goalBar.classList.remove("gone");
  if (goalSt.dataset.status === st && (goalArm || goalSt.classList.contains("busy"))) return;   // mid-tap: left as it is
  goalSt.dataset.status = st;
  goalSt.className = st ? "st-" + (active ? "active" : "complete") : "gone";
  goalSt.textContent = active ? "active \\u2715" : g ? "achieved" : "";
  goalSt.disabled = !active;
  goalSt.title = active ? "stop working to this goal (/goal clear)" : "";
}
async function goalClaudeTap() {
  if (!goalArm) {
    goalSt.textContent = "clear it?";
    goalSt.classList.add("arm");
    goalArm = setTimeout(() => { goalArm = 0; goalSt.classList.remove("arm"); refreshGoal(); }, 5000);
    return;
  }
  clearTimeout(goalArm); goalArm = 0;
  goalSt.classList.remove("arm");
  goalSt.classList.add("busy"); goalSt.disabled = true; goalSt.textContent = "clearing\\u2026";
  let err = "";
  try {
    const j = await (await fetch("api/say?name=" + encodeURIComponent(NAME) + SAY_SIDE, {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ text: "/goal clear", images: [] }) })).json();
    err = j.error || "";
  } catch (e) { err = String(e); }
  if (err) goalNote("not sent: " + err);
  // What came of it is the record's to say, asked until it does.
  for (let i = 0; i < 8; i++) {
    await new Promise((r) => setTimeout(r, 1500));
    goalSt.classList.remove("busy");
    await refreshGoal();
    if (goalSt.dataset.status !== "claudeactive") break;
    goalSt.classList.add("busy"); goalSt.disabled = true; goalSt.textContent = "clearing\\u2026";
  }
  goalSt.classList.remove("busy");
  if (!err && goalSt.dataset.status === "claudeactive") goalNote("not cleared yet \\u2014 try again");
  refreshGoal();
}
goalSt.onclick = async () => {
  if (goalSt.dataset.status === "persistent") { goalPerTap(); return; }
  if (goalSt.dataset.status === "claudeactive") { goalClaudeTap(); return; }
  const from = goalSt.dataset.status || "";
  const act = goalAction(from);
  if (!act || goalPending) return;
  goalPending = { from, act, until: Date.now() + 30000 };
  goalShowPending();
  const fail = (why) => {
    goalPending = null;
    goalNote("not sent: " + why);
    refreshGoal();
  };
  try {
    const r = await fetch("api/say?name=" + encodeURIComponent(NAME) + SAY_SIDE, {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ text: "/goal " + act, images: [] }) });
    const j = await r.json();
    if (j.error) { fail(j.error); return; }
  } catch (e) { fail(e); return; }
  const poll = setInterval(async () => {
    await refreshGoal();
    if (!goalPending) clearInterval(poll);
  }, 1500);
};
// A goal the agent proposes, taken up in one click (docs/goals.md, rules
// 7-10). Asked to improve the goal it answers with the line to type --
// "/goal <words>" in a block of code -- and that had to be copied into the
// message box and sent. Each such piece of an answer gets a Set goal button
// beside it, which sends exactly what is shown.
//
// Looked for after every draw of the conversation, in the agent's answers
// only, and marked so it is found once. In a code block the text is the
// block's, without the copy button drawn into it.
var GOAL_NOW = null;             // what the goal line last learned (refreshGoal)
const GOAL_WORDS = /^\\/goal\\s+(?!(pause|resume|clear|edit)\\s*$)\\S/;
function goalOffers() {
  // Where there is a goal line: codex, and Claude Code once its page has
  // learned that it is one.
  if (KIND ? KIND !== "codex" : !(GOAL_NOW && GOAL_NOW.kind === "claude")) return;
  const textOf = (el) => {
    const c = el.cloneNode(true);
    c.querySelectorAll("button, .goaloffer").forEach((b) => b.remove());
    return c.textContent.trim();
  };
  for (const el of hist.querySelectorAll(".e.asst .md pre, .e.asst .md code, .e.asst .md p")) {
    if (el.dataset.goal || el.closest("[data-goal]") || el.closest(".user")) continue;
    if (el.tagName === "P" && el.querySelector("code")) continue;      // its code is asked on its own
    const text = textOf(el);
    if (!GOAL_WORDS.test(text)) continue;
    el.dataset.goal = "1";
    const wrap = document.createElement("span");
    wrap.className = "goaloffer";
    const b = document.createElement("button");
    b.type = "button"; b.textContent = "Set goal";
    b.title = "send this as the goal: " + text.slice(0, 200);
    const note = document.createElement("span");
    note.className = "gonote";
    b.onclick = (e) => { e.preventDefault(); e.stopPropagation(); goalTake(text, b, note); };
    wrap.append(b, note);
    if (el.tagName === "PRE") el.after(wrap); else el.append(" ", wrap);
  }
}
// A message the agent proposes for another session, sent in one tap
// (docs/tell.md). "Tell the reviewer that …" at the end of an answer had to
// be copied, the other session opened, and the words pasted there. Written
// as a block that begins "/tell @name", it gets a button beside it that
// sends what the block says, to that session, as this one's. Nothing goes
// until it is pressed. In the agent's answers only: not in the owner's own
// messages, nor in such a message as it arrives in the other session.
const TELL_WORDS = /^\\/tell\\s+@([A-Za-z0-9_-]{1,64})\\s+(\\S[\\s\\S]*)$/;
let tellSent = {};
try { tellSent = JSON.parse(sessionStorage.getItem("roost.told." + NAME) || "{}") || {}; } catch (e) {}
function tellOffers() {
  const textOf = (el) => {
    const c = el.cloneNode(true);
    c.querySelectorAll("button, .goaloffer").forEach((b) => b.remove());
    return c.textContent.trim();
  };
  for (const el of hist.querySelectorAll(".e.asst .md pre, .e.asst .md p")) {
    if (el.dataset.tell || el.closest("[data-tell]") || el.closest(".user")) continue;
    const m = TELL_WORDS.exec(textOf(el));
    if (!m || m[1] === NAME) continue;
    el.dataset.tell = "1";
    const to = m[1], msg = m[2].trim(), key = to + ":" + msg.length + ":" + msg.slice(0, 80);
    const wrap = document.createElement("span");
    wrap.className = "goaloffer telloffer";
    const b = document.createElement("button");
    b.type = "button";
    const label = () => (tellSent[key] ? "Send again to @" : "Send to @") + to;
    b.textContent = label();
    b.title = "send this to @" + to + ": " + msg.slice(0, 200);
    const note = document.createElement("span");
    note.className = "gonote";
    if (tellSent[key]) note.textContent = "sent " + tellSent[key];
    b.onclick = (e) => { e.preventDefault(); e.stopPropagation(); tellTake(to, msg, key, b, note, label); };
    wrap.append(b, note);
    if (el.tagName === "PRE") el.after(wrap); else el.append(" ", wrap);
  }
}
async function tellTake(to, msg, key, b, note, label) {
  b.disabled = true; b.classList.add("busy"); b.textContent = "sending\\u2026";
  note.textContent = ""; note.classList.remove("bad");
  const stop = new AbortController(), give = setTimeout(() => stop.abort(), 60000);
  const t0 = Date.now();
  const still = setInterval(() => {
    const s = Math.round((Date.now() - t0) / 1000);
    if (s >= 3) note.textContent = s < 15 ? "still sending\\u2026 " + s + " s" : "roost is not answering \\u2014 still trying";
  }, 1000);
  let err = "";
  try {
    const j = await (await fetch("api/say?name=" + encodeURIComponent(to) + "&from=" + encodeURIComponent(NAME), {
      method: "POST", headers: { "content-type": "application/json" }, signal: stop.signal,
      body: JSON.stringify({ text: msg, images: [] }) })).json();
    err = j.error || "";
  } catch (e) { err = e && e.name === "AbortError" ? "roost did not answer in a minute" : String(e); }
  clearTimeout(give); clearInterval(still);
  b.disabled = false; b.classList.remove("busy");
  if (err) {
    b.textContent = label();
    note.textContent = "not sent: " + err; note.classList.add("bad");
    return;
  }
  const d = new Date();
  tellSent[key] = String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  try { sessionStorage.setItem("roost.told." + NAME, JSON.stringify(tellSent)); } catch (e) {}
  b.textContent = label();
  note.textContent = "sent to @" + to;
  if (typeof refreshSlots === "function") refreshSlots();
}
async function goalTake(text, b, note) {
  const say = async (t) => {
    try {
      const j = await (await fetch("api/say?name=" + encodeURIComponent(NAME) + SAY_SIDE, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ text: t, images: [] }) })).json();
      return j.error || "";
    } catch (e) { return String(e); }
  };
  const done = (t, bad) => {
    b.disabled = false; b.classList.remove("busy"); b.textContent = "Set goal";
    note.textContent = t; note.classList.toggle("bad", !!bad);
  };
  b.disabled = true; b.classList.add("busy"); b.textContent = "setting\\u2026";
  note.textContent = ""; note.classList.remove("bad");
  await refreshGoal();                       // as the record is now, not as it was
  const st = GOAL_NOW || {};
  // No goal, and this codex has a persistent mode that is off: its /goal
  // switches the mode, and the words are the task sent after.
  if (!st.goal && st.persistent === false) {
    note.textContent = "turning on persistent mode\\u2026";
    let err = await say("/goal");
    if (err) { done("not set: " + err, true); return; }
    let on = false;
    for (let i = 0; i < 10 && !on; i++) {
      await new Promise((r) => setTimeout(r, 1500));
      await refreshGoal();
      on = !!(GOAL_NOW && GOAL_NOW.persistent === true);
    }
    if (!on) { done("persistent mode did not come on \\u2014 the goal was not sent", true); return; }
  }
  const err = await say(text);
  if (err) { done("not set: " + err, true); return; }
  // Claude Code records a goal the moment it takes one, so the button can
  // say what came of it: it stays "setting…", pulsing, until the session's
  // own record has this goal, and says so -- or that it has not, after a
  // quarter of a minute. Sent in a blink, it went straight back to "Set
  // goal" and the press looked like one that had done nothing.
  if (st.kind === "claude") {
    const want = text.replace(/^\\/goal\\s+/, "").trim();
    let got = false;
    for (let i = 0; i < 10 && !got; i++) {
      await new Promise((r) => setTimeout(r, 1500));
      await refreshGoal();
      const g = GOAL_NOW && GOAL_NOW.goal;
      got = !!g && g.objective.trim() === want;
    }
    done(got ? "set \\u2014 it is the goal now" : "sent, but not recorded as the goal yet \\u2014 see the goal line", !got);
    setTimeout(() => tick(), 500);
    return;
  }
  done("sent \\u2014 the goal line says whether it was set");
  setTimeout(refreshGoal, 2500);
  setTimeout(refreshGoal, 8000);
  setTimeout(() => tick(), 1500);
}
async function refreshGoal() {
  // codex, and Claude Code (whose page has no kind): each has a goal of its
  // own. Another harness has none, and its page no goal line.
  if (KIND && KIND !== "codex") return;
  try {
    const j = await (await fetch("api/goal?name=" + encodeURIComponent(NAME)
                                 + (FILE ? "&file=" + encodeURIComponent(FILE) : ""), { cache: "no-store" })).json();
    if (!j.kind) return;                  // a plain terminal: no goal line at all
    GOAL_NOW = j;
    const g = j.goal;
    if (j.kind === "claude") { goalClaudeDraw(g); return; }
    // Asked for and not set: said, and left up. codex took the words as a
    // message, and with nothing here the page looked as if no one had asked.
    const lost = !g && j.asked ? j.asked : null;
    // codex 0.180's own "goal": persistent mode, on. No goal record goes
    // with it -- the task is whatever it was sent -- so the mode is what is
    // shown, with the "/goal ..." last sent as the task when there was one.
    const per = !g && j.persistent === true;
    goalObj.textContent = g ? g.objective
      : per ? (lost ? lost.objective : "on \\u2014 it works at what it is sent until done")
      : lost ? "no goal set \\u2014 codex took \\u201c/goal " + lost.objective.slice(0, 40)
               + (lost.objective.length > 40 ? "\\u2026" : "") + "\\u201d as a plain message"
      : "none set";
    goalObj.classList.toggle("lost", !!lost && !per);
    // The state, as a button ahead of the objective (tacked on after it,
    // "(paused)" was what a long objective's ellipsis cut off). It says what
    // the goal is and what a tap does: active pauses, paused or stalled or
    // out of budget resumes -- codex's own /goal pause and /goal resume.
    // Complete has nothing to toggle, so it is a plain tag.
    const st = g ? (g.status || "active") : per ? "persistent" : "";
    if (goalPending) {
      if (st === goalPending.from && Date.now() < goalPending.until) { goalShowPending(); return; }
      if (st === goalPending.from)
        goalNote("not taken yet \\u2014 try again");
      goalPending = null;
      goalSt.classList.remove("busy");
    }
    goalSt.dataset.status = st;
    goalSt.className = st ? "st-" + st.replace(/[^a-z]/gi, "") : "gone";
    const act = goalAction(st);
    goalSt.textContent = st ? st + (act === "pause" ? " \\u23f8" : act === "resume" ? " \\u25b6" : "") : "";
    goalSt.disabled = !act;
    goalSt.title = act ? (act === "pause" ? "pause the goal (/goal pause)" : "resume the goal (/goal resume)") : "";
    if (per) goalPerDraw();
    goalObj.title = g || per ? "tap to read all of it" : lost
      ? "This codex sets no goal from /goal and some words: its /goal switches persistent mode, and the task is "
        + "what is sent after. Tap to read what was sent."  : "";
    // All of it, for the tap that opens it (docs/goals.md, rule 2).
    goalObj.dataset.full = g ? g.objective : lost ? lost.objective : "";
    if (!goalFull.classList.contains("gone")) goalFull.textContent = goalObj.dataset.full;
    if (!goalObj.dataset.full) goalFull.classList.add("gone");
    goalObj.classList.toggle("none", !g && !lost && !per);
    // No goal: just the button. "goal none set" took half a phone's line
    // from what the session is doing, and said nothing the button does not.
    goalBar.classList.toggle("nogoal", !g && !lost && !per);
    // The button: change a goal there is; switch persistent mode on where
    // that is what this codex has (it took "/goal ..." as a message, so it
    // is one of those); otherwise start "/goal " in the box.
    const set = document.getElementById("goalset");
    set.dataset.mode = !g && lost && !per ? "per" : "";
    set.textContent = g ? "change" : per ? "" : set.dataset.mode ? "turn on persistent mode" : "set goal";
    set.classList.toggle("gone", per);
    goalBar.classList.remove("gone");
  } catch (e) {}
}
document.getElementById("goalset").onclick = async (e) => {
  const set = e.currentTarget;
  if (set.dataset.mode === "per") {
    // Bare "/goal": what codex's own terminal takes to switch it on, and
    // it takes it while working too. Then asked until its record says so.
    set.disabled = true; set.textContent = "turning on\\u2026";
    try {
      const j = await (await fetch("api/say?name=" + encodeURIComponent(NAME) + SAY_SIDE, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ text: "/goal", images: [] }) })).json();
      if (j.error) goalNote("not sent: " + j.error);
    } catch (err) { goalNote("not sent: " + err); }
    for (let i = 0; i < 8; i++) {
      await new Promise((r) => setTimeout(r, 1500));
      await refreshGoal();
      if (set.classList.contains("gone")) break;
    }
    set.disabled = false;
    refreshGoal();
    return;
  }
  const had = sayVal().replace(/^\\/goal\\s*/, "");
  sayText.value = "/goal " + had;
  sayGrow(); sayReady(); saveDraft();
  sayText.focus();
  sayText.setSelectionRange(sayText.value.length, sayText.value.length);
};
refreshGoal();
setInterval(refreshGoal, 20000);

// codex's questions, answered from here: a tapped option goes into the box
// with its question -- added under anything already there, so several
// questions answer in one message -- and is sent as an ordinary message.
hist.addEventListener("click", (e) => {
  const b = e.target.closest && e.target.closest(".qopt");
  if (!b) return;
  e.preventDefault();
  const line = b.dataset.q + "\\n\\u2192 " + b.dataset.opt;
  const had = sayVal().trim();
  sayText.value = had ? had + "\\n\\n" + line : line;
  b.classList.add("picked");
  sayGrow(); sayReady(); saveDraft();
  sayText.focus();
});

// Notes on the conversation. Select some of it and say what you want done
// with it -- ask about it, have it explained, expanded or fixed, or mark it
// wrong -- and keep reading: the notes pile up, beside the column or above
// the box, and go to the agent together, as one message. Several asides in
// one round instead of one round each, which was wasteful and broke the
// agent's train of thought. They ride with whatever is in the box, so Send
// sends them too. Kept on this device until sent. var, not let: sayReady
// asks for them, and it can run before this point in the script.
var comments = [];
const CMT_KEY = "roost.cmts." + NAME;
try { comments = JSON.parse(localStorage.getItem(CMT_KEY) || "[]"); } catch (e) {}
if (!Array.isArray(comments)) comments = [];
// What each action is called on its button and card, and how the agent is
// told. Each opens a box for a note; Ask needs one, the rest can go without.
const CMT_KINDS = {
  ask:      { label: "Ask",          says: "Question about" },
  explain:  { label: "Explain",      says: "Explain this" },
  expand:   { label: "Expand",       says: "Expand on this" },
  fix:      { label: "Fix",          says: "Fix this" },
  wrong:    { label: "Incorrect",    says: "This is incorrect -- check it and correct it" },
  needsfix: { label: "Needs fixing", says: "This needs fixing" },
};
const cmtsEl = document.getElementById("cmts"), cmtNew = document.getElementById("cmtnew");
const cmtQ = document.getElementById("cmtq"), cmtText = document.getElementById("cmttext");
const cmtKindEl = document.getElementById("cmtkind");
const cmtList = document.getElementById("cmtlist"), cmtFoot = document.getElementById("cmtfoot");
const cmtSendBtn = document.getElementById("cmtsend"), cmtBar = document.getElementById("cmtbar");
// A passage can go to another session instead: chosen at the foot of the
// box, and not used unless something is chosen there. What this session
// said -- or what its owner told it -- is often what another needs to see.
const cmtFwd = document.getElementById("cmtfwd");
cmtFwd.onchange = () => cmtFwd.classList.toggle("set", !!cmtFwd.value);
const NL = String.fromCharCode(10);
let selQuote = "";

function cmtSave() {
  try { localStorage.setItem(CMT_KEY, JSON.stringify(comments)); } catch (e) {}
}
// Beside the column when the margin can hold a card, as in a document's
// margin; above the box otherwise.
function cmtMargin() {
  if (COARSE || document.body.classList.contains("wide")) return 0;
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
  const col = (document.body.classList.contains("mid") ? 64 : 46) * rem;
  return (window.innerWidth - col) / 2;
}
function cmtLayout() {
  const m = cmtMargin(), side = m >= 240;
  cmtsEl.classList.toggle("side", side);
  cmtsEl.style.width = side ? Math.min(320, m - 24) + "px" : "";
  // As tall as its cards, and no further than the top of the message box.
  const top = side ? cmtsEl.getBoundingClientRect().top || 60 : 0;
  cmtsEl.style.maxHeight = side ? Math.max(120, window.innerHeight - top
                                           - sayForm.offsetHeight - 12) + "px" : "";
}
function cmtDraw() {
  cmtList.textContent = "";
  comments.forEach((c, i) => {
    const k = CMT_KINDS[c.kind] ? c.kind : "ask";
    const d = document.createElement("div");
    d.className = "cmt k-" + k;
    const tag = document.createElement("span");
    tag.className = "tag"; tag.textContent = CMT_KINDS[k].label + (c.to ? " \\u2192 @" + c.to : "");
    const q = document.createElement("div");
    q.className = "q"; q.textContent = c.quote; q.title = "show it in the conversation";
    q.onclick = () => cmtFind(c.quote);
    const t = document.createElement("div");
    t.className = "t"; t.textContent = c.text || "";
    const note = document.createElement("button");
    note.type = "button"; note.className = "note";
    note.textContent = c.text ? "edit" : "+ note";
    note.onclick = () => cmtCompose1(k, c.quote, i);
    const x = document.createElement("button");
    x.type = "button"; x.className = "x"; x.textContent = "×"; x.title = "remove";
    x.onclick = () => { comments.splice(i, 1); cmtSave(); cmtDraw(); };
    d.append(tag, q, t, note, x);
    cmtList.appendChild(d);
  });
  cmtSendBtn.textContent = "Send " + comments.length + " note" + (comments.length === 1 ? "" : "s");
  cmtFoot.classList.toggle("gone", !comments.length);
  cmtsEl.classList.toggle("gone", !comments.length && cmtNew.classList.contains("gone"));
  cmtLayout();
  sayReady();
}
function cmtFind(q) {
  const key = q.slice(0, 60);
  const el = [...hist.querySelectorAll("details.e")].reverse()
    .find((e) => e.textContent.replace(/\\s+/g, " ").includes(key));
  if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
}
// What is selected in the conversation, as one line, or null.
function cmtSelected() {
  const s = window.getSelection();
  if (!s || s.isCollapsed || !s.rangeCount) return null;
  const r = s.getRangeAt(0);
  if (!hist.contains(r.commonAncestorContainer)) return null;
  const text = s.toString().replace(/\\s+/g, " ").trim();
  return text.length >= 2 ? { text: text, range: r } : null;
}
function cmtBarMain(main) {
  cmtBar.querySelectorAll(".main").forEach((b) => b.classList.toggle("gone", !main));
  cmtBar.querySelectorAll(".mark").forEach((b) => b.classList.toggle("gone", main));
}
// The actions: beside the selection, at the column's edge, on a desktop;
// above the box on a phone, clear of the phone's own selection menu.
function cmtOffer() {
  const sel = cmtSelected();
  if (!sel) { cmtBar.classList.add("gone"); cmtBarMain(true); return; }
  selQuote = sel.text;
  const was = cmtBar.classList.contains("gone");
  cmtBar.classList.remove("gone");
  if (was) cmtBarMain(true);
  if (COARSE || cmtMargin() < 160) {
    cmtBar.classList.add("low");
    cmtBar.style.left = ""; cmtBar.style.top = "";
    cmtBar.style.bottom = (sayForm.offsetHeight
      + (cmtsEl.classList.contains("gone") || cmtsEl.classList.contains("side") ? 0 : cmtsEl.offsetHeight) + 10) + "px";
    return;
  }
  cmtBar.classList.remove("low");
  const r = sel.range.getBoundingClientRect();
  const node = sel.range.startContainer;
  const entry = (node.nodeType === 1 ? node : node.parentElement).closest(".md, details.e") || hist;
  const edge = entry.getBoundingClientRect().right;
  cmtBar.style.bottom = "";
  cmtBar.style.left = Math.min(window.innerWidth - cmtBar.offsetWidth - 8, edge + 10) + "px";
  cmtBar.style.top = Math.max(60, Math.min(window.innerHeight - cmtBar.offsetHeight - 20, r.top)) + "px";
}
let cmtTimer = 0;
document.addEventListener("selectionchange", () => {
  clearTimeout(cmtTimer);
  cmtTimer = setTimeout(cmtOffer, 150);
});
hist.addEventListener("scroll", () => { if (!cmtBar.classList.contains("gone")) cmtOffer(); }, { passive: true });
// Pressing a button must not clear the selection before it is read.
cmtBar.addEventListener("pointerdown", (e) => e.preventDefault());
cmtBar.addEventListener("mousedown", (e) => e.preventDefault());
cmtBar.addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.k === "mark") { cmtBarMain(false); return; }
  if (b.dataset.k === "back") { cmtBarMain(true); return; }
  const sel = cmtSelected();
  const q = sel ? sel.text : selQuote;
  if (!q || !CMT_KINDS[b.dataset.k]) return;
  cmtBar.classList.add("gone");
  try { window.getSelection().removeAllRanges(); } catch (err) {}
  // Every action opens the box, cursor in it: what you noticed is usually
  // the point. Added without a note at one time, they read as bare verbs
  // and the reasoning had to be typed into each card afterwards.
  cmtCompose1(b.dataset.k, q, -1);
});
// The box for words: a question, or a note on one already added (i >= 0).
function cmtCompose1(kind, quote, i) {
  cmtNew.dataset.kind = kind;
  cmtNew.dataset.quote = quote;
  cmtNew.dataset.edit = String(i);
  cmtKindEl.textContent = CMT_KINDS[kind].label;
  cmtQ.textContent = quote;
  cmtText.value = i >= 0 ? (comments[i].text || "") : "";
  cmtText.placeholder = kind === "ask" ? "your question"
    : "what you noticed, or why -- optional; Add sends it as it is";
  const to = i >= 0 ? (comments[i].to || "") : "";
  cmtFwd.value = [...cmtFwd.options].some((o) => o.value === to) ? to : "";
  cmtFwd.classList.toggle("set", !!cmtFwd.value);
  cmtNew.classList.remove("gone");
  cmtDraw();
  cmtText.focus();
}
function cmtClose() { cmtNew.classList.add("gone"); cmtDraw(); }
function cmtAdd() {
  const text = cmtText.value.trim();
  const kind = cmtNew.dataset.kind || "ask";
  const i = parseInt(cmtNew.dataset.edit || "-1", 10);
  const to = cmtFwd.value;
  // A passage sent on to another session can go as it is; a question asked
  // here needs its words.
  if (!text && kind === "ask" && !to) { cmtText.focus(); return; }
  if (i >= 0 && comments[i]) { comments[i].text = text; comments[i].to = to; }
  else comments.push({ kind: kind, quote: cmtNew.dataset.quote || "", text: text, to: to, t: Date.now() });
  cmtSave();
  cmtClose();
}
document.getElementById("cmtadd").onclick = cmtAdd;
document.getElementById("cmtcancel").onclick = cmtClose;
cmtText.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey || (!COARSE && !e.shiftKey)) && !e.isComposing) {
    e.preventDefault(); cmtAdd();
  } else if (e.key === "Escape") cmtClose();
});
cmtSendBtn.onclick = () => saySubmit();
window.addEventListener("resize", cmtLayout);
new MutationObserver(cmtLayout).observe(document.body, { attributes: true, attributeFilter: ["class"] });
// The message the agent gets: what to do with each passage, the passage
// quoted, any note under it -- then whatever was typed in the box.
function cmtCompose(box, list) {
  if (!list.length) return box;
  const lines = [list.length === 1 ? "On the conversation above:"
                                   : "Notes on the conversation above -- please deal with each:", ""];
  list.forEach((c, i) => {
    const k = CMT_KINDS[c.kind] ? c.kind : "ask";
    const q = c.quote.length > 400 ? c.quote.slice(0, 400) + "…" : c.quote;
    lines.push((list.length === 1 ? "" : (i + 1) + ". ") + CMT_KINDS[k].says + ": \\u201c" + q + "\\u201d");
    (c.text || "").split(NL).filter((l) => l.trim()).forEach((l) => lines.push("   " + l));
    lines.push("");
  });
  if (box.trim()) lines.push(box.trim());
  return lines.join(NL).trim();
}
// The notes that name another session go there, one message a session, as
// this session's -- through the route a message typed in that session's box
// takes, so with its checks, and marked as forwarded. The passage goes whole:
// there it is the matter, not a pointer to something above.
function cmtForwardText(list) {
  const lines = ["From the conversation in @" + NAME + ":", ""];
  list.forEach((c, i) => {
    const k = CMT_KINDS[c.kind] ? c.kind : "ask";
    const says = k === "ask" && !(c.text || "").trim() ? "For you" : CMT_KINDS[k].says;
    lines.push((list.length === 1 ? "" : (i + 1) + ". ") + says + ": \\u201c" + c.quote + "\\u201d");
    (c.text || "").split(NL).filter((l) => l.trim()).forEach((l) => lines.push("   " + l));
    lines.push("");
  });
  return lines.join(NL).trim();
}
async function cmtForward(list) {
  const by = {};
  for (const c of list) (by[c.to] = by[c.to] || []).push(c);
  for (const to of Object.keys(by)) {
    cmtSendBtn.disabled = true; cmtSendBtn.classList.add("busy");
    sayNote("forwarding to @" + to + "\\u2026");
    let err = "";
    try {
      const j = await (await fetch("api/say?name=" + encodeURIComponent(to) + "&from=" + encodeURIComponent(NAME), {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ text: cmtForwardText(by[to]), images: [] }) })).json();
      err = j.error || "";
    } catch (e) { err = String(e); }
    cmtSendBtn.disabled = false; cmtSendBtn.classList.remove("busy");
    if (err) {
      // Not sent: they come back, as they were, to be sent again or changed.
      comments = by[to].concat(comments); cmtSave(); cmtDraw();
      sayNote("not forwarded to @" + to + ": " + err, true);
    } else sayNote("forwarded to @" + to);
  }
  if (typeof refreshSlots === "function") refreshSlots();
}
cmtDraw();
// A picture that arrives as an address rather than a file -- pasted as HTML,
// its bytes inline or in a blob -- is made a file and attached like any other.
function dataToFile(src) {
  const comma = src.indexOf(",");
  const type = src.slice(5, src.indexOf(";")) || "image/png";
  const bin = atob(src.slice(comma + 1));
  return new File([Uint8Array.from(bin, (c) => c.charCodeAt(0))], "pasted",
                  { type: type });
}
async function adoptSrc(src) {
  try {
    if (src.startsWith("data:image/")) addPic(dataToFile(src));
    else if (src.startsWith("blob:")) {
      const b = await (await fetch(src)).blob();
      addPic(new File([b], "pasted", { type: b.type || "image/png" }));
    }
  } catch (e) { sayNote("could not take that picture", true); }
}
// Every form a pasted picture has been seen to take: a file, an image item
// a browser does not call a file, and HTML carrying the picture inline.
function pastedPictures(dt) {
  // Any file on the clipboard -- a copied PDF as well as a screenshot.
  const files = [...(dt.files || [])];
  if (files.length) return { files: files, srcs: [] };
  for (const it of [...(dt.items || [])]) {
    if (it.kind === "file") {
      const f = it.getAsFile && it.getAsFile();
      if (f) files.push(f);
    }
  }
  if (files.length) return { files: files, srcs: [] };
  const html = dt.getData("text/html") || "";
  const srcs = html ? [...new DOMParser().parseFromString(html, "text/html")
                         .querySelectorAll("img")]
                      .map((i) => i.getAttribute("src") || "")
                      .filter((s) => s.startsWith("data:image/") || s.startsWith("blob:"))
                    : [];
  return { files: [], srcs: srcs };
}

// What a paste into the box carried, for when a phone's paste still does
// nothing: written to the trace so the next attempt says why.
function tracePaste(dt, took) {
  try {
    fetch("api/trace", { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ name: NAME, kind: "say-paste", build: BUILD, took: took,
        ua: navigator.userAgent,
        types: dt ? [...(dt.types || [])] : null,
        items: dt ? [...(dt.items || [])].map((i) => i.kind + ":" + i.type) : null,
        files: dt ? (dt.files || []).length : null }) });
  } catch (e) {}
}

function drawPics() {
  sayCount.textContent = sayPics.length ? String(sayPics.length) : "";
  sayAttach.classList.toggle("has", sayPics.length > 0);
  sayImgs.textContent = "";
  sayPics.forEach((p, i) => {
    const c = document.createElement("span");
    c.className = "chip";
    // A picture shows itself; any other file, its name.
    let im;
    if (p.url) {
      im = document.createElement("img");
      im.src = p.url;
      im.alt = p.path.split("/").pop();
    } else {
      im = document.createElement("span");
      im.className = "fname";
      im.textContent = p.name;
    }
    const x = document.createElement("button");
    x.type = "button"; x.textContent = "×"; x.title = "remove";
    x.onclick = () => {
      if (p.url) URL.revokeObjectURL(p.url);
      sayPics.splice(i, 1); drawPics(); sayReady();
    };
    c.append(im, x);
    sayImgs.appendChild(c);
  });
}

// Stored now, sent with the message. Typing the path into the composer at
// once -- what the terminal tab does -- would leave it there if the message
// were never sent.
// Any file, not only a picture: the agent reads a review or a log from its
// path just the same. A picture was the only kind this took, and anything
// else was dropped without a word.
async function addPic(file) {
  if (!file) return;
  const pic = (file.type || "").indexOf("image/") === 0;
  const m = /\\.([A-Za-z0-9]{1,8})$/.exec(file.name || "");
  const label = pic ? "picture" : file.name || "file";
  sayNote("uploading " + label + "…");
  try {
    const j = await uploadFile("api/paste?type=0&name=" + encodeURIComponent(NAME)
                               + (m ? "&ext=" + m[1].toLowerCase() : ""), file, (l, t) => {
      const [pct, text] = progressText(label, l, t);
      sayMsgEl.textContent = text;
      sayMsgEl.classList.remove("bad");
      sayMsgEl.classList.add("prog");
      sayMsgEl.style.setProperty("--p", pct + "%");
    });
    if (!j.path) { sayNote(j.error || "could not upload", true); return; }
    sayPics.push({ path: j.path, url: pic ? URL.createObjectURL(file) : "",
                   name: file.name || j.path.split("/").pop() });
    drawPics(); sayNote(""); sayReady();
  } catch (e) { sayNote("could not upload", true); }
}

function echoEl(text) {
  const d = document.createElement("div");
  d.className = "e user pending";
  const m = document.createElement("div");
  m.className = "md";
  m.style.whiteSpace = "pre-wrap";
  m.textContent = text;
  d.appendChild(m);
  return d;
}

function pendingOf(r) {
  const shown = (r.images || []).map((b) =>
      (/\\.(png|jpe?g|gif|webp)$/i.test(b) ? "[image] " : "[file] ") + b)
    .concat(r.text ? [r.text] : [])
    .join(String.fromCharCode(10));     // built: a \\n here would be Python's
  const p = { text: r.text || "", images: r.images || [], t: r.t, el: echoEl(shown) };
  // A message the agent never took can be tapped away; it stays gone on
  // this device.
  p.el.addEventListener("click", () => {
    if (!p.el.classList.contains("lost") && !p.el.classList.contains("typed")) return;
    const s = dismissedSet();
    s.add(Math.round(p.t));
    try { localStorage.setItem(DISMISSED, JSON.stringify([...s].slice(-200))); } catch (e) {}
    sayPending = sayPending.filter((x) => x !== p);
    p.el.remove();
  });
  return p;
}
// A slash command is run by the agent, not recorded as something said, so
// it would wait for a transcript entry that never comes.
const queueable = (r) => !(r.text || "").trim().startsWith("/") || (r.images || []).length;
// What this session was sent from the page, from the server's record: a
// reload, or the same session open on another device, shows it too.
async function loadSaid() {
  try {
    const j = await (await fetch("api/said?name=" + encodeURIComponent(NAME))).json();
    const have = new Set(sayPending.map((p) => Math.round(p.t)));
    for (const r of j.said || [])
      if (queueable(r) && !have.has(Math.round(r.t))) sayPending.push(pendingOf(r));
    sayPending.sort((a, b) => a.t - b.t);
    if (!hist.classList.contains("gone")) { showPending(); settlePending(); }
  } catch (e) {}
}
loadSaid();

// Shown the moment it is sent, not when the server answers: the answer
// waits out the pause before codex's Enter, and over a phone link that was
// seconds of a message that seemed to have gone nowhere. So the box is free
// again at once, and a second message sent meanwhile waits its turn here
// rather than being refused or crossing the first on the way in.
let sayChain = Promise.resolve();
function saySubmit(keep) {
  // keep: the button was pressed on an empty box. Only the button -- Enter
  // in an empty box sends nothing, as before: it is too easy to press.
  const box = keep && sayKeep() ? KEEP_GOING : sayVal();
  // The notes for another session go there, and are not this one's.
  const away = comments.filter((c) => c.to);
  if (away.length) {
    comments = comments.filter((c) => !c.to); cmtSave(); cmtDraw();
    cmtForward(away);
  }
  // The comments go with it, all of them, as the one message.
  const cms = comments.slice();
  const text = cmtCompose(box, cms);
  if (!(text.trim() || sayPics.length)) return;
  if (cms.length) { comments = []; cmtSave(); cmtDraw(); }
  // Recalled with Up is what was typed; "Keep going" has its button.
  if (typeof sentRemember === "function" && box !== KEEP_GOING) sentRemember(box);
  const pics = sayPics;
  const sent = { text: text.trim(), t: Date.now() / 1000,
                 images: pics.map((p) => p.path.split("/").pop()) };
  const mine = queueable(sent) ? pendingOf(sent) : null;
  if (mine) {
    mine.sending = true;
    sayPending.push(mine);
    showPending();
    atBottom = true;
    hist.scrollTop = hist.scrollHeight;
  }
  sayPics = []; drawPics();
  sayText.value = ""; sayGrow(); saveDraft(); sayReady();
  sayNote("sending…");
  const unsend = (msg) => {
    if (mine) { sayPending = sayPending.filter((x) => x !== mine); mine.el.remove(); }
    if (!sayVal() && !sayPics.length) {
      // What was typed comes back to be sent again; "Keep going" was not
      // typed, and the button still says it.
      sayText.value = box === KEEP_GOING && keep ? "" : box; sayGrow(); saveDraft();
      sayPics = pics; drawPics(); sayReady();
    }
    // Not sent: the comments come back, ahead of any added since.
    if (cms.length) { comments = cms.concat(comments); cmtSave(); cmtDraw(); }
    sayNote(msg, true);
  };
  sayChain = sayChain.then(async () => {
    try {
      const r = await fetch("api/say?name=" + encodeURIComponent(NAME) + SAY_SIDE, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ text: text, images: pics.map((p) => p.path) }) });
      const j = await r.json();
      if (j.error) { unsend(j.error); return; }
      if (mine) mine.sending = false;
      showPending();
      pics.forEach((p) => { if (p.url) URL.revokeObjectURL(p.url); });
      // A slash command is run, not said: it leaves no bubble and no
      // message in the conversation. Say it went, or it looks lost.
      if (!mine) {
        // Not "a command" for a codex goal: whether codex takes it as one
        // is for the goal line above to say, once codex has recorded it.
        const asGoal = KIND === "codex" && /^\\/goal\\s+\\S/.test(text.trim());
        sayNote(asGoal ? "sent -- the goal line says whether codex set it"
                       : "sent " + text.trim().split(/\\s+/)[0] + " -- a command, so it shows no bubble");
        setTimeout(() => sayNote(""), 6000);
        setTimeout(refreshGoal, 2500);
        if (asGoal) setTimeout(refreshGoal, 8000);
      } else sayNote("");
      setTimeout(() => tick(), 1500);
      setTimeout(() => tick(), 4000);
    } catch (e) {
      unsend("could not send: " + e);
    }
  });
}

sayForm.addEventListener("submit", (e) => { e.preventDefault(); saySubmit(true); });
sayText.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.isComposing) return;
  if (e.ctrlKey || e.metaKey || (!COARSE && !e.shiftKey)) {
    e.preventDefault();
    saySubmit();
  }
});
sayText.addEventListener("input", () => {
  sayGrow(); sayReady(); saveDraft();
  if (sayVal() !== sentShown) sentAt = -1;     // edited: it is a new message now
});

// Up in an empty box brings back what was sent from it, as a shell does:
// a typo in a message already gone is fixed by sending it again, and
// retyping all of it was the only way. Up again goes further back, down
// comes forward and past the newest empties the box. Only from an empty box
// (or one still showing a recalled message), so a draft is never replaced.
// Per session, on this device.
const SENT_KEY = "roost.sent." + NAME;
let sentList = [];
try { sentList = JSON.parse(localStorage.getItem(SENT_KEY) || "[]"); } catch (e) {}
if (!Array.isArray(sentList)) sentList = [];
var sentAt = -1, sentShown = null;
function sentRemember(text) {
  text = (text || "").trim();
  sentAt = -1; sentShown = null;
  if (!text || sentList[sentList.length - 1] === text) return;
  sentList = sentList.concat([text]).slice(-50);
  try { localStorage.setItem(SENT_KEY, JSON.stringify(sentList)); } catch (e) {}
}
function sentShow(at) {
  sentAt = at;
  sentShown = at < 0 ? null : sentList[sentList.length - 1 - at];
  sayText.value = sentShown || "";
  sayGrow(); sayReady(); saveDraft();
  sayText.setSelectionRange(sayText.value.length, sayText.value.length);
}
sayText.addEventListener("keydown", (e) => {
  if (e.isComposing || e.shiftKey || e.altKey || e.ctrlKey || e.metaKey) return;
  if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
  const recalled = sentAt >= 0 && sayVal() === sentShown;
  if (!recalled && sayVal() !== "") return;
  // Inside a recalled message of several lines the arrows move the cursor
  // between its lines first; only from its first line (up) or last (down)
  // do they change message.
  const v = sayVal(), at = sayText.selectionStart;
  if (e.key === "ArrowUp" && v.lastIndexOf("\\n", at - 1) >= 0) return;
  if (e.key === "ArrowDown" && v.indexOf("\\n", at) >= 0) return;
  if (e.key === "ArrowUp" && sentAt + 1 < sentList.length) { e.preventDefault(); sentShow(sentAt + 1); }
  else if (e.key === "ArrowDown" && recalled) { e.preventDefault(); sentShow(sentAt - 1); }
});
// A paste into the box. A picture in any form is attached; anything else is
// the textarea's own paste, which is plain text already.
sayText.addEventListener("paste", (e) => {
  const dt = e.clipboardData;
  if (e.defaultPrevented) { tracePaste(dt, "file"); return; }
  if (!dt) { tracePaste(dt, "browser"); return; }
  const p = pastedPictures(dt);
  if (p.files.length || p.srcs.length) {
    e.preventDefault();
    p.files.forEach(addPic);
    p.srcs.forEach(adoptSrc);
    tracePaste(dt, "picture");
    return;
  }
  tracePaste(dt, "text");
});

// Straight from the clipboard, for a phone whose keyboard will not hand a
// picture to a web page at all. The browser asks once whether the page may
// read the clipboard; only where it can be asked is the button shown.
const sayPaste = document.getElementById("saypaste");
if (navigator.clipboard && navigator.clipboard.read && window.isSecureContext) {
  sayPaste.hidden = false;
}
sayPaste.addEventListener("click", async () => {
  try {
    let found = 0;
    for (const item of await navigator.clipboard.read()) {
      const type = item.types.find((t) => t.startsWith("image/"));
      if (!type) continue;
      const b = await item.getType(type);
      addPic(new File([b], "pasted", { type: type }));
      found++;
    }
    if (!found) sayNote("no picture on the clipboard", true);
  } catch (e) {
    sayNote("the clipboard could not be read: " + (e.message || e), true);
  }
});
sayAttach.addEventListener("click", () => sayFile.click());
sayFile.addEventListener("change", () => {
  [...sayFile.files].forEach(addPic);
  sayFile.value = "";
});
// A file dragged onto the transcript or the box, on a desktop: any kind,
// as the paperclip takes.
for (const el of [hist, sayForm]) {
  el.addEventListener("dragover", (e) => {
    if ([...(e.dataTransfer && e.dataTransfer.items || [])]
          .some((it) => it.kind === "file")) e.preventDefault();
  });
  el.addEventListener("drop", (e) => {
    const fs = [...(e.dataTransfer && e.dataTransfer.files || [])];
    if (!fs.length) return;
    e.preventDefault();
    fs.forEach(addPic);
  });
}
// A phone keyboard covers the page without resizing it, so the box would
// sit under it. Lift the box by however much of the window is covered.
if (window.visualViewport) {
  const vv = window.visualViewport;
  const lift = () => {
    const h = Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop));
    document.body.style.setProperty("--kb", h + "px");
  };
  vv.addEventListener("resize", lift);
  vv.addEventListener("scroll", lift);
}
try { sayText.value = localStorage.getItem(DRAFT) || ""; } catch (e) {}
sayGrow(); sayReady();

// --- what the session is doing, and what it is asking -------------------
// Above the box, always: working, idle, or waiting for you. When codex is
// waiting to run a command, the command itself and the three answers its
// prompt takes -- the same keys the terminal would send. The server checks
// the prompt is still there before sending one.
const askBar = document.getElementById("askbar");
const askState = document.getElementById("askstate");
const askCmd = document.getElementById("askcmd");
const askBtns = document.getElementById("askbtns");
const askTerm = document.getElementById("askterm");
const ASK_WORDS = { working: "working…",
                    idle: "idle — waiting for your next message" };
async function pollAsk() {
  if (sayForm.classList.contains("gone")) return;
  let a = null;
  try {
    a = await (await fetch("api/ask?name=" + encodeURIComponent(NAME),
                           { cache: "no-store" })).json();
  } catch (e) { return; }
  const waiting = a.state === "waiting";
  const approval = waiting && a.kind === "codex" && !!a.command;
  askBar.classList.toggle("waiting", waiting);
  ASK_STATE = a.state || "";
  sayReady();                    // "Keep going" is not offered over a question, or over work
  if (typeof goalPerDraw === "function") goalPerDraw();     // nor a stop to a session that has stopped
  // In a turn but only looking in on a job: said, so "working" for an hour
  // with nothing appearing is not taken for a session that has hung.
  askState.textContent = waiting ? (a.text || "waiting for you")
                                 : a.state === "working" && a.watching ? "working\\u2026 waiting on a job it started"
                                 : (ASK_WORDS[a.state] || "");
  // The other panel has the keyboard: say so before a message is written
  // for a thread that would not get it. The server refuses it either way.
  const elsewhere = !waiting && a.panel && (SIDE ? a.panel !== "side" : a.panel === "side");
  if (elsewhere) {
    askState.textContent = "the keyboard is on the " + (a.panel === "side" ? "side chat's" : "main")
      + " panel \\u2014 ctrl-/ in the terminal moves it here";
  } else if (!waiting && SIDE && !a.panel && a.kind === "codex") {
    askState.textContent = "open the terminal tab once, so it is known which panel has the keyboard";
  }
  askBar.classList.toggle("elsewhere", !!elsewhere);
  askCmd.textContent = a.command || "";
  askCmd.classList.toggle("gone", !approval);
  askBtns.classList.toggle("gone", !approval);
  askTerm.classList.toggle("gone", !waiting || approval);
}
// The tapped answer says it was taken at once -- "sending…", all three
// buttons held -- until the server replies; a tap that changed nothing on
// screen read as a dead button, and "No" was pressed again and again.
async function answer(choice, btn) {
  const all = [...askBtns.querySelectorAll("button")];
  const was = btn ? btn.textContent : "";
  all.forEach((b) => { b.disabled = true; });
  if (btn) { btn.textContent = "sending\\u2026"; btn.classList.add("busy"); }
  try {
    const r = await fetch("api/answer?name=" + encodeURIComponent(NAME)
                          + "&choice=" + choice, { method: "POST" });
    const j = await r.json();
    if (j.error) sayNote(j.error, true);
  } catch (e) { sayNote("could not answer: " + e, true); }
  all.forEach((b) => { b.disabled = false; });
  if (btn) { btn.textContent = was; btn.classList.remove("busy"); }
  setTimeout(pollAsk, 1500);
}
document.getElementById("askyes").addEventListener("click", (e) => answer("yes", e.currentTarget));
document.getElementById("askalways").addEventListener("click", (e) => answer("always", e.currentTarget));
document.getElementById("askno").addEventListener("click", (e) => answer("no", e.currentTarget));
askTerm.addEventListener("click", () => show("term"));
pollAsk();
setInterval(pollAsk, 5000);

// Pull up past the end of the history and hold it there for a moment to
// refresh the page -- the same gesture, stretch and hint as the terminal's.
// A hold rather than a distance, because the end is where a flick lands.
// The whole page reloads: that also finds the transcript again, which a
// re-render of the old one would not, and the draft survives in storage.
var rowSwiping = false;          // a sweep across is under way: see rowSwipe
(function histPull() {
  const MAX = 76, DAMP = .34, TRIP = 46, HOLD_MS = 1200, HOLD_PX = 10;
  const hint = document.getElementById("pull");
  const hintText = hint.firstElementChild;
  let y0 = null, pull = 0, timer = null, armed = false;
  const atEnd = () => hist.scrollHeight - hist.scrollTop - hist.clientHeight <= 1;
  const showHint = () => {
    hint.classList.add("down");
    hint.style.bottom = (sayForm.offsetHeight + 12) + "px";   // above the box
    hint.style.opacity = pull === 0 ? 0 : Math.min(1, Math.abs(pull) / TRIP);
    hintText.textContent = armed ? "release to refresh" : "hold to refresh";
  };
  const reset = () => {
    clearTimeout(timer); timer = null; armed = false; pull = 0;
    hist.classList.remove("roost-pull");
    hist.style.transform = "";
    hint.style.opacity = 0;
    hint.style.bottom = "";
  };
  hist.addEventListener("touchstart", (e) => {
    y0 = atEnd() ? e.touches[0].clientY : null;
  }, { passive: true });
  hist.addEventListener("touchmove", (e) => {
    // A sweep across has the conversation (rowSwipe): it moves it sideways
    // with the same transform, and a thumb's few pixels of rise at the end
    // of the history must not arm a refresh under it.
    if (rowSwiping) { if (pull) reset(); y0 = null; return; }
    if (y0 === null) return;
    const dy = e.touches[0].clientY - y0;
    if (dy >= 0 || !atEnd()) { if (pull) reset(); return; }
    pull = Math.max(-MAX, dy * DAMP);
    hist.classList.add("roost-pull");
    hist.style.transform = "translateY(" + pull + "px)";
    if (pull <= -HOLD_PX && !timer && !armed) {
      timer = setTimeout(() => {
        timer = null;
        if (pull <= -HOLD_PX) { armed = true; showHint(); }
      }, HOLD_MS);
    }
    showHint();
  }, { passive: true });
  const release = () => {
    const go = armed;
    reset();
    y0 = null;
    if (go) { meta.textContent = "refreshing…"; location.reload(); }
  };
  hist.addEventListener("touchend", release, { passive: true });
  hist.addEventListener("touchcancel", release, { passive: true });
})();

// A finger swept across the conversation goes to the next session: from
// right to left for the row after this one on the dashboard, as a page is
// turned, and from left to right for the row before. (It was first built
// the other way round, from a description that said "swipe right".)
// On a phone every other way round is back to the dashboard, find the card,
// open it -- three taps and a page for what is one thought, "the next one".
//
// A row is the sessions of one folder, as on the dashboard, and the one
// landed on is the one last shown there or last swiped to: a row whose
// codex was the one being worked with comes back as its codex. The same
// record the dashboard keeps (roost.rowcur), so the two agree.
//
// A sweep, not a scroll: flat, begun away from the screen's edges (the
// browser's own back gesture lives there), with nothing selected, and not
// inside something that itself scrolls sideways -- a wide table or a block
// of code must still be read to its end.
//
// And under the finger from its first pixels, as the pull at the end of the
// history is: the conversation moves with it and the next session's comes
// in beside it (#swpane) -- its kept copy if it is one of those kept ready
// (snapGet), its name over an empty page if not. Decided only on release,
// by how far it went or how fast; short of that it slides back, so a sweep
// begun by mistake is undone by letting go. It used to be judged whole,
// after the finger had left: nothing moved, then the page went blank.
//
// Which session is next has to be known before the finger asks, so the
// dashboard's rows are fetched once the page is up and again each minute,
// and kept for the page that opens next (roost.rows). A sweep made before
// they are known is still judged whole, and asks then.
(function rowSwipe() {
  const EDGE = 24, SLOP = 12, FLAT = 1.5, GO = 90, FLICK = 50, FLICK_MS = 260, OUT_MS = 190;
  const ROWS = "roost.rows", ROWS_EVERY = 60000;
  let start = null, drag = null, going = false, pane = null, cards = null;
  const sideways = (el) => {
    for (; el && el !== hist; el = el.parentElement) {
      if (el.scrollWidth > el.clientWidth + 1) {
        const o = getComputedStyle(el).overflowX;
        if (o === "auto" || o === "scroll") return true;
      }
    }
    return false;
  };

  // ---- the rows
  try { cards = (JSON.parse(sessionStorage.getItem(ROWS) || "null") || {}).cards || null; } catch (e) {}
  async function rowsFetch() {
    const j = await (await fetch("api/status", { cache: "no-store" })).json();
    if (!Array.isArray(j)) return;
    // Only what the rows are made of, and only what has a page to go to.
    cards = j.filter((c) => c && c.href).map((c) => (
      { name: c.name, label: c.label, href: c.href, dir: c.dir, kind: c.kind, state: c.state }));
    try { sessionStorage.setItem(ROWS, JSON.stringify({ cards: cards })); } catch (e) {}
  }
  const rowsQuietly = () => { if (!document.hidden) rowsFetch().catch(() => {}); };
  firstPaint.then(() => setTimeout(rowsQuietly, 600));
  setInterval(rowsQuietly, ROWS_EVERY);
  // Rows as the dashboard draws them. {to, ...} for the session a step
  // lands on; {end} when there is no row that way; null while unknown.
  function neighbour(step) {
    if (!cards) return null;
    const keys = [], by = {};
    for (const c of cards) {
      const key = c.dir || ("card:" + c.name);
      if (!by[key]) { by[key] = []; keys.push(key); }
      by[key].push(c);
    }
    const mine = "t?name=" + NAME;
    const at = keys.findIndex((k) => by[k].some((c) => c.href === mine));
    const key = at < 0 ? undefined : keys[at + step];
    if (!key) return { end: at < 0 ? "this session is not on the dashboard"
                                  : step > 0 ? "this is the last row" : "this is the first row" };
    let cur = {};
    try { cur = JSON.parse(localStorage.getItem("roost.rowcur") || "{}") || {}; } catch (e) {}
    const down = (c) => (c.kind === "codex" ? c.state !== "running" : c.state === "dead");
    const to = by[key].find((c) => c.name === cur[key]) || by[key].find((c) => !down(c)) || by[key][0];
    return { to: to, key: key, hereKey: keys[at], here: by[keys[at]].find((c) => c.href === mine), cur: cur };
  }
  function leave(n, step) {
    // Where it lands is that row's last used from now on, and this row's
    // is the session being left.
    n.cur[n.key] = n.to.name;
    if (n.here) n.cur[n.hereKey] = n.here.name;
    try { localStorage.setItem("roost.rowcur", JSON.stringify(n.cur)); } catch (e) {}
    meta.textContent = (step > 0 ? "\\u2192 @" : "\\u2190 @") + (n.to.label || n.to.name);
  }

  // ---- what comes in beside the conversation
  function paneFor(to) {
    if (!pane) {
      pane = document.createElement("div");
      pane.id = "swpane";
      pane.setAttribute("aria-hidden", "true");
      document.body.appendChild(pane);
    }
    const r = hist.getBoundingClientRect();
    pane.style.top = r.top + "px";
    pane.style.height = r.height + "px";
    pane.style.fontSize = getComputedStyle(hist).fontSize;
    pane.className = ["detailed", "noise"].filter((c) => hist.classList.contains(c)).join(" ");
    const view = (/[?&]name=([A-Za-z0-9_-]+)/.exec(to.href) || [])[1] || "";
    const s = view ? snapGet(view) : null;
    const stamp = s ? view + "|" + s.total + "|" + s.flags : "";
    if (!s) {
      const em = document.createElement("em");
      em.className = "swwait";
      em.textContent = "@" + (to.label || to.name) + " \\u2026";
      pane.replaceChildren(em);
    } else if (pane.dataset.stamp !== stamp) {
      pane.innerHTML = s.html;           // what the server rendered, as tick() puts it up
      histDress(pane);
    }
    pane.dataset.stamp = stamp;
    pane.dataset.kept = s ? "1" : "";
    pane.classList.add("on");
    pane.scrollTop = pane.scrollHeight;  // a conversation opens on its end
  }
  const place = (x) => {
    hist.style.transform = x ? "translateX(" + x + "px)" : "";
    if (pane && drag && drag.n && drag.n.to)
      pane.style.transform = "translateX(" + (drag.step * drag.w + x) + "px)";
  };
  const settle = () => {
    rowSwiping = false;
    drag = null;
    document.documentElement.classList.remove("sw-on");
    hist.classList.remove("sw-drag", "sw-anim");
    hist.style.transform = "";
    if (pane) { pane.classList.remove("on", "sw-drag", "sw-anim"); pane.style.transform = ""; }
  };
  // The finger is off: the rest of the way, or back.
  function finish(go) {
    const d = drag;
    if (!d) return;
    for (const el of [hist, pane]) if (el) { el.classList.remove("sw-drag"); el.classList.add("sw-anim"); }
    if (go) {
      going = true;
      leave(d.n, d.step);
      place(-d.step * d.w);
      // Asked for now, not when the slide is over: the slide goes on while
      // the page is fetched, and what is on screen stays until it is in.
      window.location = d.n.to.href;
      return;
    }
    place(0);
    // In the bar, where the item count is: it says something for a
    // moment and the next look at the conversation puts the count back.
    if (d.n && d.n.end && Math.abs(d.x) >= GO * .25) meta.textContent = d.n.end;
    setTimeout(() => { if (drag === d) settle(); }, OUT_MS);
  }

  hist.addEventListener("touchstart", (e) => {
    start = null;
    if (going || drag || e.touches.length !== 1) return;
    // Zoomed in, a drag across is how the page is moved about.
    if (window.visualViewport && window.visualViewport.scale > 1.01) return;
    const t = e.touches[0];
    if (t.clientX < EDGE || t.clientX > window.innerWidth - EDGE) return;
    if (sideways(e.target)) return;
    start = { x: t.clientX, y: t.clientY, at: Date.now() };
  }, { passive: true });
  hist.addEventListener("touchmove", (e) => {
    if (!start || going) return;
    if (e.touches.length !== 1) { start = null; if (drag) finish(false); return; }
    const t = e.touches[0], dx = t.clientX - start.x, dy = t.clientY - start.y;
    if (!drag) {
      if (Math.abs(dy) > SLOP && Math.abs(dy) >= Math.abs(dx)) { start = null; return; }   // a scroll
      if (Math.abs(dx) < SLOP || Math.abs(dx) < FLAT * Math.abs(dy)) return;
      const sel = window.getSelection();
      if (sel && !sel.isCollapsed) { start = null; return; }
      const step = dx < 0 ? 1 : -1;      // right to left: the next one, as a page is turned
      const n = neighbour(step);
      if (!n) return;                    // rows not known yet: judged on release, below
      rowSwiping = true;
      drag = { step: step, n: n, w: window.innerWidth, x: 0 };
      document.documentElement.classList.add("sw-on");
      hist.classList.remove("sw-anim");
      hist.classList.add("sw-drag");
      if (n.to) { paneFor(n.to); pane.classList.remove("sw-anim"); pane.classList.add("sw-drag"); }
    }
    // Only the way it set out; and with no row that way, a little give
    // and no more, as the end of a list has.
    let x = drag.step > 0 ? Math.min(0, dx) : Math.max(0, dx);
    if (!drag.n.to) x *= .22;
    drag.x = x;
    place(x);
  }, { passive: true });
  hist.addEventListener("touchcancel", () => { start = null; if (drag && !going) finish(false); }, { passive: true });
  hist.addEventListener("touchend", (e) => {
    const s = start;
    start = null;
    if (!s || going || !e.changedTouches.length) return;
    const t = e.changedTouches[0], dx = t.clientX - s.x, dy = t.clientY - s.y;
    const far = Math.abs(dx) >= GO || (Math.abs(dx) >= FLICK && Date.now() - s.at < FLICK_MS);
    if (drag) { finish(!!drag.n.to && far && (dx < 0) === (drag.step > 0)); return; }
    // Before the rows were known nothing followed the finger: the sweep is
    // judged whole, as it used to be, and the rows asked for now.
    if (cards || !far || Math.abs(dx) < FLAT * Math.abs(dy)) return;
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed) return;
    rowGo(dx < 0 ? 1 : -1);
  }, { passive: true });
  // And the browser must let it be: zoomed in, the conversation takes
  // every touch again, as it did before a sweep meant anything.
  if (window.visualViewport) window.visualViewport.addEventListener("resize", () => {
    hist.style.touchAction = window.visualViewport.scale > 1.01 ? "auto" : "";
  });
  // Come back to from the browser's history, a page is as it was left:
  // half way off the screen.
  window.addEventListener("pageshow", (e) => { if (e.persisted) { going = false; settle(); } });

  async function rowGo(step) {
    going = true;
    try { await rowsFetch(); } catch (e) {}
    const n = neighbour(step);
    if (!n || !n.to) {
      going = false;
      if (!n) sayNote("could not ask which session is next", true);
      else meta.textContent = n.end;
      return;
    }
    leave(n, step);
    document.documentElement.classList.add("sw-on");
    hist.classList.add(step > 0 ? "leave-l" : "leave-r");     // off the way the finger went
    window.location = n.to.href;
  }
})();

const diag = document.getElementById("diag");
function termState() {
  let doc = null;
  try { doc = term.contentDocument; } catch (e) { return "cross-origin"; }
  if (!doc) return "no doc";
  const v = doc.querySelector(".xterm-viewport");
  if (!v) return doc.readyState === "complete" ? "no viewport" : "loading";
  return v.dataset.roostTuned ? "tuned" : "found, untuned";
}
setInterval(() => {
  diag.textContent = BUILD + " · " + termState() + (TRACE ? " · rec" : "");
}, 1000);
diag.onclick = () => {                 // tap it to start recording
  TRACE = true;
  trace("armed");
  flushTrace();
};

function doc0() { try { return term.contentDocument; } catch (e) { return null; } }
function traceEnv() {
  const v = viewport();
  if (!v) return { state: termState(), href: term.getAttribute("src"),
                   readyState: (() => {
                     try { return term.contentDocument
                             ? term.contentDocument.readyState : "null"; }
                     catch (e) { return "blocked"; } })() };
  const cs = term.contentWindow.getComputedStyle(v);
  return { state: termState(),
           touchAction: cs.touchAction, overflowY: cs.overflowY,
           overscrollY: cs.overscrollBehaviorY,
           scrollHeight: v.scrollHeight, clientHeight: v.clientHeight,
           scrollable: v.scrollHeight - v.clientHeight,   // 0 = nothing to do
           scrollTop: Math.round(v.scrollTop),
           rows: (doc0() || {}).querySelectorAll
                 ? doc0().querySelectorAll(".xterm-rows > div").length : null,
           tuned: !!v.dataset.roostTuned };
}
function trace(kind) {
  if (!TRACE) return;
  let v = null;
  try { v = viewport(); } catch (e) { v = null; }
  traceBuf.push({ t: Math.round(performance.now()), kind,
                  top: v ? Math.round(v.scrollTop) : null });
  if (traceBuf.length > 600) traceBuf.shift();
  clearTimeout(traceFlush);
  traceFlush = setTimeout(flushTrace, 2500);
  if (!traceSampler) {
    traceSampler = setInterval(() => {
      if (!termTouching && Date.now() - lastTermTouch > 2000) {
        clearInterval(traceSampler); traceSampler = null; return;
      }
      trace("sample");
    }, 32);
  }
}
// Reports itself once, a few seconds in, so a diagnosis does not depend on
// anyone reading a label off a phone screen and typing it back.
setTimeout(async () => {
  try {
    await fetch("api/trace", { method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ kind: "load", build: BUILD, name: document.title,
                             ua: navigator.userAgent, env: traceEnv(),
                             dpr: window.devicePixelRatio,
                             win: [window.innerWidth, window.innerHeight] }) });
  } catch (e) { /* the page works without this */ }
}, 4000);

async function flushTrace() {
  if (!traceBuf.length) return;
  const body = { name: document.title, ua: navigator.userAgent,
                 env: traceEnv(), samples: traceBuf };
  traceBuf = [];
  try {
    await fetch("api/trace", { method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body) });
    meta.textContent = "trace sent";
  } catch (e) { meta.textContent = "trace failed: " + e; }
}

function tuneTerminal() {
  const doc = term.contentDocument, v = viewport();
  if (!doc || !v || v.dataset.roostTuned) return;
  v.dataset.roostTuned = "1";
  const st = doc.createElement("style");
  st.textContent = ".xterm-viewport {"
    + "  -webkit-overflow-scrolling: touch;"   // momentum on iOS
    + "  overscroll-behavior: contain;"        // no page pull-to-refresh
    + "  touch-action: pan-y;"                 // pan at once, no tap delay
    + "  scrollbar-width: thin; }"
    + "html, body { overscroll-behavior: none; }"   // the frame's own root
    + ".xterm { transition: transform .3s cubic-bezier(.2,.85,.25,1); }"
    + ".xterm.roost-pull { transition: none; }";
  doc.head.appendChild(st);
  // Scroll events are the other half of the evidence: touch events say what
  // the finger did, these say what the element did about it.
  v.addEventListener("scroll", () => trace("scroll"), { passive: true });
  // A wheel is someone scrolling, the same as a finger. Without this the
  // end-chase only deferred to touch, so on a desktop the view was dragged
  // back to the last line while you were reading.
  // Caught on the document, in the capture phase, because that is where the
  // event actually passes: xterm paints .xterm-screen OVER .xterm-viewport
  // as a sibling, so a wheel lands on the screen and never reaches the
  // element that scrolls. A listener on the viewport hears nothing, which
  // is how the end-chase came to believe nobody was reading.
  doc.addEventListener("wheel", () => { lastTermTouch = Date.now(); },
                       { capture: true, passive: true });
  rubberBand(doc, v);
  codexKeys(doc);          // first: when it acts, nothing after it may
  accelWheel(doc);
}

// codex, when it has not asked for the mouse: the wheel and a thumb become
// Page Up / Page Down, which codex scrolls its history on.
//
// A codex already running when this server first saw it has its modes
// unknown -- it set them once, at startup, to nobody -- and one of them had
// turned its mouse off since. Telling the terminal it wanted the mouse sent
// it ESC [ < 65 ; ... M: the ESC interrupted its turn and the rest was typed
// into its composer. Telling it nothing left the wheel scrolling xterm's
// empty buffer, or, on the alternate screen, turned into arrow keys -- which
// codex reads as "recall an earlier message". A page key is neither: codex
// reads it as a key, whatever modes it is in, and scrolls. When codex has
// asked for the mouse, the wheel is reported as it asked, and this stays out.
const PAGE_UP = "\\x1b[5~", PAGE_DOWN = "\\x1b[6~";
function codexKeys(doc) {
  if (KIND !== "codex") return;
  let acc = 0;
  doc.addEventListener("wheel", (e) => {
    const x = term.contentWindow && term.contentWindow.term;
    if (!x || !x.modes || x.modes.mouseTrackingMode !== "none") return;
    // Whatever xterm holds above the screen. codex paints by cursor position
    // and never scrolls, so lines up there are not its history: whatever
    // went by before it took over, or a replay's leftovers. Stepping aside
    // for them let the wheel move thirteen stale lines on alpha and stop.
    e.stopImmediatePropagation();
    e.preventDefault();
    try { x.scrollToBottom(); } catch (err) {}    // where codex draws its pages
    const px = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaMode === 2 ? e.deltaY * 400 : e.deltaY;
    acc += px;
    while (Math.abs(acc) >= 100) {           // a mouse notch is 100px: one page
      const key = acc < 0 ? PAGE_UP : PAGE_DOWN;
      acc -= Math.sign(acc) * 100;
      try {
        if (typeof x.input === "function") x.input(key, true);
        else x._core.coreService.triggerDataEvent(key, true);
      } catch (err) {}
    }
  }, { capture: true, passive: false });
}

// Wheel acceleration, and only where the wheel is slow.
//
// The two kinds of terminal handle it differently. In a dtach one the wheel
// scrolls xterm's own buffer -- native, fast, nothing to improve. In a tmux
// one there is no buffer to scroll: tmux is on the alternate screen, so the
// wheel is reported to tmux, which scrolls a few lines of its own history
// per event. One round trip per tick, which is what makes it feel heavy.
//
// So: when the viewport has nothing to scroll -- exactly the tmux case --
// each real tick becomes several. It starts near normal and builds while you
// keep turning, then decays, so a nudge stays a nudge and a spin covers
// ground. Synthetic events are ignored on the way back in (isTrusted is
// false for them), which is what stops it feeding itself.
function accelWheel(doc) {
  let last = 0, run = 0;
  doc.addEventListener("wheel", (e) => {
    if (!e.isTrusted) return;
    const v = viewport();
    if (!v || v.scrollHeight > v.clientHeight + 1) return;   // xterm's job
    e.stopPropagation();
    const now = performance.now();
    run = (now - last < 140) ? Math.min(run + 1, 4) : 0;
    last = now;
    // Where the pointer is, too. Without clientX/clientY the copies land at
    // 0,0, xterm reports each as a wheel at row 1 column 1 -- and a program
    // that scrolls the pane under the pointer, codex, scrolled nothing.
    for (let i = 0; i < 2 + run; i++) {
      e.target.dispatchEvent(new WheelEvent("wheel", {
        deltaY: e.deltaY, deltaX: e.deltaX, deltaMode: e.deltaMode,
        clientX: e.clientX, clientY: e.clientY, screenX: e.screenX, screenY: e.screenY,
        bubbles: true, cancelable: true }));
    }
  }, { capture: true, passive: true });
}

// Touch handling, and where it has to live. The finger never lands on the
// element that scrolls: xterm paints .xterm-screen over .xterm-viewport as a
// SIBLING, so the touch target is not a descendant of the scroller. That is
// why xterm scrolls it by hand in a touchmove handler, why the browser can
// give no momentum here (the scrollable box is not in the target's ancestor
// chain), and why everything attached to the viewport saw nothing at all.
//
// So: listen on the document in the capture phase, which runs before xterm's
// own listener whatever the target is. xterm keeps doing the 1:1 drag — it
// works, and it feels direct — and the fling below is added after release.
function rubberBand(doc, v) {
  const box = doc.querySelector(".xterm") || v.parentNode;
  const MAX = 76, DAMP = .34, TRIP = 46;
  // Pulling up past the end is the other half of the gesture. Distance is
  // the wrong trigger there -- the end of a terminal is where a flick
  // naturally lands -- so this one is a HOLD: keep it stretched for a beat
  // and the terminal reattaches and redraws, which is the fix for a pane
  // that has gone stale behind a reconnect.
  const HOLD_MS = 1200, HOLD_PX = 10;
  const hint = document.getElementById("pull");
  const hintText = hint.firstElementChild;
  let y0 = 0, pull = 0, holdTimer = null, armed = false;

  const setHint = (px) => {
    const down = px < 0;
    hint.classList.toggle("down", down);
    hint.style.opacity = px === 0 ? 0 : Math.min(1, Math.abs(px) / TRIP);
    if (down) {
      hintText.textContent = armed ? "release to refresh" : "hold to refresh";
    } else {
      // The top of the scrollback says so, and that is all it does. It used
      // to switch to the history view past a distance, which made a firm
      // thumb-down -- the gesture for "further back" -- change tabs.
      hintText.textContent = "start of scrollback";
    }
  };

  const holdOff = () => {
    clearTimeout(holdTimer); holdTimer = null; armed = false;
  };
  const holdOn = () => {
    if (holdTimer || armed) return;
    holdTimer = setTimeout(() => {
      holdTimer = null;
      if (pull <= -HOLD_PX) { armed = true; setHint(pull); }
    }, HOLD_MS);
  };
  const opts = { capture: true, passive: true };

  // When the viewport has nothing to scroll, the program owns the screen --
  // Claude Code's fullscreen renderer, tmux -- and scrolls its own history
  // when it is sent a wheel. A desktop wheel already reaches it that way. A
  // finger never did: the viewport is at its top and its end at once, so
  // every drag down became the pull-for-history stretch and the program
  // heard nothing, which is why thumb-down did nothing on a phone and the
  // wheel worked on a laptop. So in that case the drag is turned into
  // wheel events, one per row of travel, sent where xterm listens for them
  // and reports them to the program.
  //
  // Which case this is comes from xterm itself: the alternate buffer is the
  // program owning the screen. Measuring the viewport instead was the first
  // attempt and missed every real session -- rows never divide the box
  // exactly, so a fullscreen Claude Code still has 3px of slack on a phone
  // and 31px on a laptop, and "nothing to scroll" was never quite true.
  let appScrolls = false, wheelY = 0, wheelAcc = 0, wheelAt = null;
  const rowPx = () => {
    const r = doc.querySelector(".xterm-rows > div");
    return (r && r.offsetHeight) || 17;
  };
  //
  // Mouse reporting is asked first, and it is the question that matters:
  // with it on, xterm hands a wheel to the program whatever buffer it is
  // in. The buffer alone was wrong for any viewer that attached late --
  // Claude Code re-sends its mouse modes when a viewer's attach resizes it,
  // but never the alternate screen, so a fresh terminal sat in the normal
  // buffer with nothing in it and every thumb-down became the stretch.
  const programOwnsScreen = () => {
    try {
      const t = doc.defaultView.term;
      const m = t.modes && t.modes.mouseTrackingMode;
      if (m && m !== "none") return true;
      const b = t.buffer.active;
      // codex scrolls itself, scrollback here or not, and the thumb's wheels
      // become its page keys (codexKeys).
      if (KIND === "codex") return true;
      if (b && b.type) return b.type === "alternate";
    } catch (e) {}
    return v.scrollHeight - v.clientHeight < rowPx();
  };

  doc.addEventListener("touchstart", (e) => {
    if (flinging) { cancelAnimationFrame(flinging); flinging = null; }
    vel = [];
    termTouching = true; y0 = e.touches[0].clientY; pull = 0;
    vel.push({ t: performance.now(), y: y0 });
    appScrolls = programOwnsScreen();
    wheelY = y0; wheelAcc = 0;
    wheelAt = { target: e.target, x: e.touches[0].clientX, y: y0 };
    trace("touchstart");
  }, opts);

  doc.addEventListener("touchmove", (e) => {
    const y = e.touches[0].clientY, dy = y - y0;
    vel.push({ t: performance.now(), y });
    if (vel.length > 6) vel.shift();
    trace("touchmove");
    if (appScrolls) {
      wheelAcc += y - wheelY; wheelY = y;
      const step = rowPx();
      while (Math.abs(wheelAcc) >= step) {
        const back = wheelAcc > 0;            // finger down: older lines
        wheelAcc -= back ? step : -step;
        wheelAt.target.dispatchEvent(new WheelEvent("wheel", {
          deltaY: back ? -step : step, deltaMode: 0,
          clientX: wheelAt.x, clientY: wheelAt.y,
          bubbles: true, cancelable: true }));
      }
      return;
    }
    const atTop = v.scrollTop <= 0;
    const atEnd = v.scrollHeight - v.scrollTop - v.clientHeight <= 1;
    if ((atTop && dy > 0) || (atEnd && dy < 0)) {
      pull = Math.max(-MAX, Math.min(MAX, dy * DAMP));
      box.classList.add("roost-pull");        // follow the finger, no easing
      box.style.transform = "translateY(" + pull + "px)";
      if (pull <= -HOLD_PX) holdOn(); else holdOff();
      setHint(pull);
    } else if (pull) {
      pull = 0; holdOff(); box.style.transform = ""; setHint(0);
    }
  }, opts);

  // And claim the drag. xterm used to do this for us: it cancels a touch
  // while it has scrollback to move, which is what kept the browser out of
  // it. With the program owning the screen there is no scrollback, xterm
  // lets the touch through, and the browser takes it -- page pan, pull to
  // refresh. The drag is ours in this case, so it is cancelled here.
  doc.addEventListener("touchmove", (e) => {
    if (appScrolls && e.cancelable) e.preventDefault();
  }, { capture: true, passive: false });

  const release = () => {
    termTouching = false; lastTermTouch = Date.now();
    if (appScrolls) { appScrolls = false; trace("touchend"); return; }
    const refresh = armed;
    pull = 0; holdOff();
    box.classList.remove("roost-pull");       // spring back under the easing
    box.style.transform = "";
    setHint(0);
    trace("touchend");
    if (refresh) { flashCopy("refreshing…"); reviveTerm(); return; }
    fling(v);
  };
  doc.addEventListener("touchend", release, opts);
  doc.addEventListener("touchcancel", release, opts);
}

// Momentum, computed from the finger. Velocity cannot come from scroll
// events here — those fire on an element the gesture never touches — so it
// is measured off the touch positions and converted: dragging the finger up
// moves the view down, which is the sign flip below.
let vel = [], flinging = null;

function fling(v) {
  if (flinging) { cancelAnimationFrame(flinging); flinging = null; }
  const s = vel; vel = [];
  if (s.length < 2) return;
  const a = s[0], b = s[s.length - 1];
  const dt = b.t - a.t;
  if (dt < 8 || dt > 400) return;             // stale samples: not a flick
  let speed = -(b.y - a.y) / dt;              // px of scrollTop per ms
  if (Math.abs(speed) < 0.15) return;         // a slow drag is not a flick
  speed = Math.max(-6, Math.min(6, speed));
  // xterm rounds scrollTop to whole rows behind our back:
  //     const e = buffer.ydisp * this._currentRowHeight;
  //     if (this._viewportElement.scrollTop !== e) ... scrollTop = e;
  // so the position has to be kept here as a float and never read back. It
  // also means a write worth less than a row moves nothing while still
  // costing a repaint — which is the stutter at the end of a coast. So: only
  // write once a full row has accumulated, and stop while still moving
  // faster than a third of a row per frame, rather than grinding to zero.
  const row = rowHeight(v);
  let pos = v.scrollTop, written = pos, last = performance.now();
  const max = v.scrollHeight - v.clientHeight;
  const step = (now) => {
    const d = Math.min(48, now - last); last = now;
    speed *= Math.pow(0.9965, d);             // ~ iOS deceleration
    pos = Math.max(0, Math.min(max, pos + speed * d));
    if (termTouching || pos <= 0 || pos >= max
        || Math.abs(speed) * 16 < row * .34) {
      if (Math.abs(pos - written) >= 1) v.scrollTop = Math.round(pos);
      flinging = null; return;                // hit an end, or slow enough
    }
    if (Math.abs(pos - written) >= row) {     // a whole row of travel
      v.scrollTop = Math.round(pos);          // absolute: no drift
      written = pos;
    }
    flinging = requestAnimationFrame(step);
  };
  flinging = requestAnimationFrame(step);
}

// One text row, in pixels. xterm keeps the number to itself, but it sizes a
// hidden measuring span to exactly one cell, which is the same thing.
function rowHeight(v) {
  let h = 0;
  try {
    const doc = term.contentDocument;
    const m = doc && doc.querySelector(".xterm-char-measure-element");
    if (m) h = m.getBoundingClientRect().height;
  } catch (e) { h = 0; }
  return (h > 4 && h < 60) ? h : 17;          // a sane default if it moves
}

// Keep following new output. A DOM observer would miss it — ttyd draws to a
// canvas, so output changes no nodes — and xterm's own scroll-on-output can
// be left behind by a redraw, so this polls the viewport instead. Only acts
// when the view is already near the bottom, so scrolling up to read
// something does not get yanked back down — and never during or just after a
// touch, which would fight the inertia mid-flick.
// The clipboard chips. Polled with everything else, and clicking one sends
// it — the slot holds a result until a person decides where it goes, which
// is the whole point of the arrangement.
// "Convert the last response into a slot": pick a target and it is captured
// here, waiting. The picker lists the other sessions because a person is
// choosing — this is the one place a destination is named, and no bot sees
// it.
const toSlot = document.getElementById("toslot");
// The list fills in after the page is drawn (docs/async.md, rules 6 to 8).
// It was asked for once: while the server was slow the list was empty with
// nothing to say why, and if the request failed the error was dropped and
// it stayed empty for good. Until it has them it says so, in a line that
// cannot be chosen, and it is asked again -- after 2 s, 5 s, then every 15.
const peersWait = document.createElement("option");
peersWait.disabled = true;
peersWait.textContent = "loading sessions\\u2026";
toSlot.appendChild(peersWait);
let peersTries = 0;
async function loadPeers() {
  try {
    const r = await fetch("api/peers", { cache: "no-store" });
    if (!r.ok) throw new Error("HTTP " + r.status);
    const list = await r.json();
    if (!Array.isArray(list)) throw new Error("not a list");
    toSlot.querySelectorAll("option[data-peer]").forEach((o) => o.remove());
    cmtFwd.querySelectorAll("option[data-peer]").forEach((o) => o.remove());
    peersWait.remove();
    for (const p of list) {
      if (p.name === NAME) continue;
      const o = document.createElement("option");
      o.value = p.name;
      o.dataset.peer = "1";
      o.textContent = "↪ @" + p.name + (p.kind === "codex" ? " (codex)" : "");
      toSlot.appendChild(o);
      cmtFwd.appendChild(o.cloneNode(true));     // and for a note's passage
    }
  } catch (e) {
    peersWait.textContent = "could not load sessions \\u2014 retrying";
    if (!peersWait.isConnected) toSlot.appendChild(peersWait);
    setTimeout(loadPeers, [2000, 5000][peersTries++] || 15000);
  }
}
loadPeers();
// Forward this session's last answer, and say what happened. Choosing a
// target is the decision to send, so it sends: it used to only capture the
// answer as a chip at the top, waiting for a second tap nobody knew to make,
// and its result -- or its error -- went to an element only the dashboard
// has. "Nothing happens" was the whole of it. A chip a bot captured still
// waits for a tap; this is a person's say-so.
async function forwardTo(to) {
  flashCopy("forwarding to @" + to + "…", 8000);
  try {
    const r = await fetch("api/slot/dump?from=" + encodeURIComponent(NAME)
                          + "&to=" + encodeURIComponent(to), { method: "POST" });
    const j = await r.json();
    if (j.error) { flashCopy("not forwarded: " + j.error, 6000); return; }
    if (/^held/.test(j.result || "") && j.slot) {
      // Into @to's message box, not its terminal: see takeForward.
      const s = await (await fetch("api/slot/draft?id=" + encodeURIComponent(j.slot),
                                   { method: "POST" })).json();
      flashCopy(s.error ? "not forwarded: " + s.error
                        : "in @" + to + "'s message box — open it there and press Send",
                s.error ? 6000 : 4000);
    } else {
      flashCopy(j.result || "forwarded to @" + to, 3000);
    }
  } catch (e) {
    flashCopy("not forwarded: " + e, 6000);
  } finally {
    refreshSlots();
  }
}
toSlot.onchange = () => {
  const to = toSlot.value;
  toSlot.value = "";
  if (to) forwardTo(to);
};

const replyBtn = document.getElementById("replybtn");
replyBtn.onclick = () => { if (replyBtn.dataset.to) forwardTo(replyBtn.dataset.to); };

const slotsEl = document.getElementById("slots");
async function refreshSlots() {
  try {
    const r = await fetch("api/slots?owner=" + encodeURIComponent(NAME));
    const d = await r.json();
    const auto = new Set(d.auto || []);
    // Whoever handed this session its work is where the answer goes back,
    // and it was learned when the handover was sent — so returning it is one
    // click here, with nothing to choose and nothing to set up.
    replyBtn.classList.toggle("gone", !d.reply);
    if (d.reply) {
      replyBtn.textContent = "↩ Reply to @" + d.reply;
      replyBtn.title = "answer @" + d.reply + ", who forwarded this work here";
      replyBtn.dataset.to = d.reply;
    }
    slotsEl.innerHTML = "";
    for (const s of d.slots || []) {
      const chip = document.createElement("div");
      const sticky = auto.has(s.from + ">" + s.to);
      chip.className = "chip" + (sticky ? " auto" : "");
      chip.title = s.chars + " characters from @" + s.from
                 + (sticky ? " — auto-forwarded on this route"
                           : " — click to forward");
      // ↪ forwarded on your say-so, ⇉ forwarded by itself. The icon is the
      // difference; the colour repeats it for anyone who reads colour first.
      const label = document.createElement("span");
      label.textContent = (sticky ? "⇉ Auto-fw @" : "↪ Fwd @") + s.to
                        + " · " + s.at;
      const x = document.createElement("span");
      x.className = "x";
      x.textContent = "✕";
      x.onclick = async (e) => {
        e.stopPropagation();
        await fetch("api/slot/drop?id=" + encodeURIComponent(s.id), { method: "POST" });
        refreshSlots();
      };
      chip.onclick = async () => {
        chip.textContent = "sending…";
        const res = await fetch("api/slot/send?id=" + encodeURIComponent(s.id),
                                { method: "POST" });
        const j = await res.json();
        flashCopy(j.error ? "not forwarded: " + j.error : (j.result || "forwarded"), j.error ? 6000 : 3000);
        refreshSlots();
      };
      chip.append(label, x);
      slotsEl.appendChild(chip);
    }
  } catch (e) { /* the page works without them */ }
}
refreshSlots();
setInterval(refreshSlots, 5000);

const toEnd = document.getElementById("toend");
toEnd.onclick = () => {
  if (flinging) { cancelAnimationFrame(flinging); flinging = null; }
  termToEnd();
  toEnd.classList.add("gone");
};

setInterval(() => {
  tuneTerminal();     // cheap once done; re-arms if ttyd rebuilds the terminal
  setScrollback();    // a property read, unless ttyd built a fresh terminal
  // Scrolled up, the terminal stops following output on purpose — but with
  // no sign of that it reads as a terminal that froze. Offer the way back.
  const vv = viewport();
  const away = !!vv && vv.scrollHeight - vv.scrollTop - vv.clientHeight > 40;
  const onTerm = hist.classList.contains("gone");   // history hidden
  toEnd.classList.toggle("gone", !onTerm || !away);
  if (termTouching || Date.now() - lastTermTouch < 1200) return;
  const v = viewport();
  // >40px from the end means the reader parked it there — leave it alone.
  if (v && v.scrollHeight - v.scrollTop - v.clientHeight < 40) termToEnd();
}, 1500);

// --- one reader at a time ----------------------------------------------
// The session has a single pty and a single size, and every attached client
// sets that size when it connects. Two pages open on the same session hand
// the geometry back and forth, and the one not holding it draws its last
// rows at the wrong height -- the clipped composer, the garbled bottom.
//
// There is nothing to gain from two live readers, so there is one: opening
// or refreshing a page claims the terminal, and the page that held it
// before drops its connection and says so. Dropping it is the point -- a
// connection that stays open keeps a size, whether anyone is watching or
// not. Taking it back is one click, or a refresh.
const TERM_SRC = term.dataset.src;
const pausedEl = document.getElementById("paused");
const takeover = document.getElementById("takeover");
const CID = Math.random().toString(36).slice(2) + Date.now().toString(36);
let standingDown = false;

function claimURL(path) {
  const u = new URL(path, document.baseURI);
  u.searchParams.set("name", NAME);
  u.searchParams.set("cid", CID);
  return u.href;
}

async function takeTerm() {
  try { await fetch(claimURL("api/term-claim"), { method: "POST" }); }
  catch (e) { /* offline: connect anyway, there is no one to hand it to */ }
  standingDown = false;
  pausedEl.classList.add("gone");
  // Always after the claim, first load included: the claim disconnects the
  // clients that were there, and this connection has to be the one left.
  // Unconditionally, and from blank: comparing term.src is no good -- it
  // reads back absolute while TERM_SRC is relative -- and a connection that
  // was already opening has to be dropped rather than raced.
  term.src = "about:blank";
  setTimeout(() => { term.src = TERM_SRC; }, 60);
}

function standDown() {
  if (standingDown) return;
  standingDown = true;
  pausedEl.classList.remove("gone");
  term.src = "about:blank";          // closes the websocket, frees the pty
}

async function checkReader() {
  if (!termStarted) return;          // not connected yet: nothing to check
  let cid = null;
  try {
    const u = new URL("api/term-reader", document.baseURI);
    u.searchParams.set("name", NAME);
    const r = await fetch(u.href, { cache: "no-store" });
    cid = r.ok ? (await r.json()).cid : null;
  } catch (e) { return; }            // server down: watchLink handles that
  if (!cid) { takeTerm(); return; }  // nobody holds it — after a restart
  if (cid !== CID) standDown();
}

takeover.onclick = takeTerm;
// Connect the terminal when it is what was asked for, or the moment its tab
// is opened -- never in the background behind the web view. Connecting is
// claiming: a page sitting on the web view took the terminal from the
// device actually using it.
let termStarted = false;
function startTerm() {
  if (termStarted) return;
  termStarted = true;
  takeTerm();
}
termReady = true;
if (START === "term") startTerm();
// Often, because the gap between losing the terminal and saying so is a
// gap in which the watchdog sees a dead connection and reconnects it. The
// request is a name and a short string.
setInterval(checkReader, 1500);
</script>
</body></html>
""".replace("__KATEX__", KATEX_TAGS).replace("__INTER__", INTER_CSS).replace("__HOMELINK__", home_link(18)) \
     .replace("__STAMPJS__", STAMP_JS) \
     .replace("__SCROLLCSS__", SCROLL_CSS).replace("__COPYJS__", COPY_JS)

# ---------------------------------------------------------------- app icon
# A remote control with two signal waves coming off it — the thing this page
# actually is. Drawn here rather than shipped as a file: the stdlib has no
# image library and no font, so the shapes come from signed-distance
# functions and the edges are anti-aliased from the distance itself. One
# drawing serves the favicon, the iOS home-screen icon and the manifest.

ICON_BG = (46, 125, 50)      # the dashboard's green
ICON_FG = (244, 244, 246)
ICON_RED = (209, 73, 63)

def _cov(d, px_per_unit):
    """Distance (in drawing units) -> pixel coverage, 0..1."""
    return min(1.0, max(0.0, 0.5 - d * px_per_unit))

def _sd_rrect(x, y, cx, cy, hx, hy, r):
    qx, qy = abs(x - cx) - hx + r, abs(y - cy) - hy + r
    return (min(max(qx, qy), 0.0)
            + math.hypot(max(qx, 0.0), max(qy, 0.0)) - r)

def _sd_circle(x, y, cx, cy, r):
    return math.hypot(x - cx, y - cy) - r

def _sd_arc(x, y, cx, cy, rad, half, k):
    """A ring of radius `rad`, kept only inside an upward cone of slope k —
    so it reads as a wave leaving the remote rather than a full circle."""
    dx, dy = x - cx, y - cy
    d = abs(math.hypot(dx, dy) - rad) - half
    n = math.hypot(k, 1.0)
    return max(d, (dy + k * dx) / n, (dy - k * dx) / n)

def _icon_shapes(x, y):
    """The glyph, as (distance, colour) in order back to front."""
    return (
        (_sd_arc(x, y, .46, .335, .215, .021, .62), ICON_FG),
        (_sd_arc(x, y, .46, .335, .145, .021, .62), ICON_FG),
        (_sd_rrect(x, y, .46, .655, .13, .275, .085), ICON_FG),
        (_sd_circle(x, y, .46, .465, .050), ICON_RED),
        (_sd_circle(x, y, .405, .585, .028), ICON_BG),
        (_sd_circle(x, y, .515, .585, .028), ICON_BG),
        (_sd_circle(x, y, .405, .675, .028), ICON_BG),
        (_sd_circle(x, y, .515, .675, .028), ICON_BG),
        (_sd_circle(x, y, .405, .765, .028), ICON_BG),
        (_sd_circle(x, y, .515, .765, .028), ICON_BG),
    )

def _png(rgba, w, h):
    raw = b"".join(b"\x00" + bytes(rgba[y * w * 4:(y + 1) * w * 4])
                   for y in range(h))
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))

_ICON_CACHE = {}

def icon_png(size, maskable=False):
    """`maskable` fills the square and insets the glyph: Android crops a
    home-screen icon to whatever shape the launcher uses, so the rounded
    corners have to go and the drawing needs room to lose."""
    key = (size, maskable)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    n = float(size)
    scale = .78 if maskable else 1.0
    radius = 0.0 if maskable else .22
    buf = bytearray(size * size * 4)
    o = 0
    for j in range(size):
        v = (j + .5) / n
        for i in range(size):
            u = (i + .5) / n
            a = _cov(_sd_rrect(u, v, .5, .5, .5, .5, radius), n)
            r, g, b = ICON_BG
            if a > 0:
                x, y = .5 + (u - .5) / scale, .5 + (v - .5) / scale
                if .09 < y < .96 and .17 < x < .76:   # glyph bounds: skip most
                    for d, col in _icon_shapes(x, y):
                        c = _cov(d, n * scale)
                        if c > 0:
                            r += (col[0] - r) * c
                            g += (col[1] - g) * c
                            b += (col[2] - b) * c
            buf[o] = int(r + .5); buf[o + 1] = int(g + .5)
            buf[o + 2] = int(b + .5); buf[o + 3] = int(a * 255 + .5)
            o += 4
    _ICON_CACHE[key] = _png(buf, size, size)
    return _ICON_CACHE[key]

MANIFEST = json.dumps({
    "name": "roost — remote control",
    "short_name": "roost",
    "start_url": ".",
    "scope": ".",
    "display": "standalone",
    "background_color": "#0e0e11",
    "theme_color": "#0e0e11",
    "icons": [
        {"src": "icon.png?s=192", "sizes": "192x192", "type": "image/png"},
        {"src": "icon.png?s=512", "sizes": "512x512", "type": "image/png"},
        {"src": "icon.png?s=512&m=1", "sizes": "512x512", "type": "image/png",
         "purpose": "maskable"},
    ],
})


# Shown inside the terminal iframe when the ttyd sub-path is not mapped on
# this port.
TERM_MISSING = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>terminal not mapped</title>
<style>
  body { margin: 0; padding: 1rem; background: #151515; color: #f0efec;
         font: 15px/1.6 system-ui, "Segoe UI", Roboto, sans-serif; }
  code { background: rgba(255,255,255,.08); border-radius: 4px;
         padding: .1rem .35rem; font: 13px/1.4 ui-monospace, Menlo, monospace;
         word-break: break-all; }
  p { max-width: 46rem; }
  .m { color: #898781; }
</style></head><body>
<p><strong>The terminal service is not mapped on this address.</strong></p>
<p class="m">ttyd is proxied at <code>/term</code> by tailscale serve, and
<code>__HOST__</code> has no mapping for it — so this request reached the
dashboard instead, which has no such page.</p>
<p>Add it, on the machine running roost:</p>
<p><code>cd ~/src/roost &amp;&amp; scripts/term.sh</code></p>
<p class="m">That re-adds the mapping on both the https and the plain-http
port. The transcript in the <em>history</em> tab does not depend on it and
works either way.</p>
</body></html>
"""

def transcript_for(n, cmd):
    """The "codex?file=..." history link for the session page named n, whose
    dtach definition is cmd, or "": by evidence first, then by what the
    definition names, then by folder."""
    # A Claude card on a conversation of its own (claude_launch): that
    # conversation, or nothing until its first message -- never another
    # card's in the same folder, and never a codex one.
    is_claude = bool(_re.search(r"(^|&&|;|\|\|)\s*claude\b", cmd))
    # A harness whose conversation roost cannot read yet has none to show:
    # what follows would find it a codex rollout by folder, and a Grok card
    # would open on the codex session's conversation next to it.
    harness = ccmsg.harness_of_cmd(cmd)
    if harness == "grok":
        sid = grok_session_for(n, cmd)
        return ("codex?file=grok:" + sid) if sid and grok_path(sid) else ""
    if harness == "gemini":
        ref = gemini_session_for(cmd, n)
        return ("codex?file=gemini:" + ref) if ref else ""
    if harness == "opencode":
        sid = opencode_session_for(cmd)
        return ("codex?file=opencode:" + sid) if sid else ""
    if harness == "pi":
        sid = pi_session_for(cmd)
        return ("codex?file=pi:" + sid) if sid and pi_path(sid) else ""
    if harness not in ("claude", "codex", ""):
        return ""
    pin = _re.search(r"--(?:resume|session-id)\s+([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", cmd)
    if is_claude and pin:
        return ("codex?file=claude:" + pin.group(1)) if claude_path(pin.group(1)) else ""
    m = _re.search(r"resume\s+([0-9a-f-]{36})", cmd)
    files = codex_files(200)        # newest first
    hist = ""
    # By evidence first: the session id this session's own hooks (or
    # its process) report under its roost name.
    nm = _re.search(r"ROOST_NAME=([A-Za-z0-9_-]+)", cmd)
    sid = session_id_for(nm.group(1) if nm else n)
    if sid:
        if claude_path(sid):
            hist = "codex?file=claude:" + sid
        else:
            for f in files:
                if sid in f["file"]:
                    hist = "codex?file=" + f["file"]
                    break
    if is_claude and not hist:
        # A Claude card says which conversation it is in, in its own record.
        # One defined long ago -- "claude --continue", no name in its
        # environment for a hook to report under -- had nothing else to go
        # by but its folder, and a session that has since worked somewhere
        # under it, or whose conversation is no longer among the newest, was
        # not found there: two cards on the live machine had no web view.
        card = n[:-len(SUFFIX)] if SUFFIX and n.endswith(SUFFIX) else n
        if card in FOLDERS:
            for info in claude_infos(card, FOLDERS[card])[:1]:
                own = str(info.get("sessionId") or "")
                if own and claude_path(own):
                    hist = "codex?file=claude:" + own
    if m and not hist:
        uid = m.group(1)
        for f in files:
            if uid in f["file"]:
                hist = "codex?file=" + f["file"]
                break
    if not hist:
        # A Claude terminal attaches to a tmux session; that session's
        # transcript is found by name, not by anything in the command.
        # Either name: "new-session -A -s alphacc-web -t alphacc" joins
        # a viewer session to the claude's group, and the table can
        # have the claude under either -- under -s it was, so a page
        # asking only by -t had no web view at all.
        if "tmux" in cmd:
            by = claude_sid_by_tmux()
            for flag in ("-t", "-s"):
                m2 = _re.search(flag + r"\s+([A-Za-z0-9_-]+)", cmd)
                if m2 and by.get(m2.group(1)):
                    hist = "codex?file=" + by[m2.group(1)]
                    break
    if not hist and "claude" in cmd:
        # A migrated Claude session: "cd <dir> && claude --continue".
        # No resume id and no tmux to match on, so it fell through to
        # the codex-by-folder fallback below and picked up an old
        # codex rollout that happened to share the folder -- which is
        # why work2's history showed one item instead of 6718.
        cm2 = _re.search(r"cd\s+(\S+)", cmd)
        want2 = ""
        if cm2:
            try:
                want2 = str(_xpath(cm2.group(1)).resolve())
            except (OSError, ValueError, RuntimeError):
                want2 = ""
        for x in claude_files(60):
            if want2 and x.get("cwd") == want2:
                hist = "codex?file=" + x["file"]
                break
    if not hist and not is_claude:
        # A session started fresh -- "cd <dir> && codex" -- carries no
        # id to match on, so its transcript is found by folder: the
        # newest rollout whose cwd is the one the command cd's to. Never
        # for a Claude card: with no conversation of its own yet, a Claude
        # fork of a codex session showed the codex conversation as its own.
        cm = _re.search(r"cd\s+(\S+)", cmd)
        if cm:
            try:
                want = str(_xpath(cm.group(1)).resolve())
            except (OSError, ValueError, RuntimeError):
                want = ""
            for f in files:
                if want and f.get("cwd") == want:
                    hist = "codex?file=" + f["file"]
                    break
    return hist


# ------------------------------------------------------------------ health
# What roost measures about itself: docs/health.md is the spec, and this
# keeps to it. The server had been at 160% of a core at rest, a minute of
# every restart unusable, and crashed three times in a row, with nothing
# written down anywhere: each was found by whoever was using it.
#
# Counters, added to as a request finishes, and one line a minute. Nothing
# here reads a transcript, takes a lock a request takes, or looks at another
# thread: sampling the threads' stacks from outside the interpreter is what
# crashed it. Every part is inside its own try -- a measurement must not be
# what breaks.
HEALTH_FILE = Path.home() / ".roost" / "health.jsonl"
HEALTH_MAX = 2 << 20
HEALTH_SIZES_S = 1800             # transcripts and sessions: twice an hour
_H = {"req": 0, "slow": 0, "routes": {}, "bg": {}, "lines": 0}
_H_SIZES = {}                     # the last tx_mb / tx_n, carried between


def health_route(path):
    """A request's route, for counting: the path with what is asked for cut
    off, so there are a few dozen at most and nothing private in them."""
    parts = (path or "").split("?", 1)[0].split("/")
    r = ("/api/" + parts[2]) if len(parts) > 2 and parts[1] == "api" else "/" + (parts[1] if len(parts) > 1 else "")
    return r if len(r) <= 32 and all(c.isalnum() or c in "/-_." for c in r) else "/other"


def health_write(o):
    try:
        try:
            if HEALTH_FILE.stat().st_size > HEALTH_MAX:
                os.replace(HEALTH_FILE, str(HEALTH_FILE) + ".old")
        except OSError:
            pass
        fd = os.open(str(HEALTH_FILE), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, (json.dumps(o, separators=(",", ":")) + "\n").encode())
        finally:
            os.close(fd)
    except (OSError, ValueError, TypeError):
        pass


def health_req(path, secs, cpu=0.0):
    """A request has finished: count it. Two dictionary updates.

    cpu is the processor time its own thread used. Beside how long it took,
    that says whether a slow request was working or waiting -- on a lock,
    the disk, or its turn at the interpreter -- which the time alone could
    not: polls that take 3 ms run by themselves were taking a second each
    in the live server, and nothing said which of the two it was."""
    try:
        r = health_route(path)
        rs = _H["routes"]
        if r not in rs and len(rs) >= 60:
            r = "/other"
        e = rs.get(r)
        if e is None:
            e = rs[r] = [0, 0.0, 0.0, 0.0]
        e[0] += 1
        _H["req"] += 1
        if r == "/term":
            return                # a terminal's relay is open for as long as the terminal is
        e[1] += secs
        e[3] += cpu
        if secs > e[2]:
            e[2] = secs
        if secs > 1:
            _H["slow"] += 1
        if secs > 5 and _H["lines"] < 20:
            _H["lines"] += 1
            health_write({"t": int(time.time()), "slow": r, "ms": int(secs * 1000)})
    except Exception:
        pass


class _Bg:
    """`with _Bg("name"):` around one turn of a background loop: the CPU it
    used is added to that loop's count for the minute."""

    def __init__(self, name):
        self.name = name

    def __enter__(self):
        self.t = time.thread_time()

    def __exit__(self, *a):
        try:
            _H["bg"][self.name] = _H["bg"].get(self.name, 0.0) + time.thread_time() - self.t
        except Exception:
            pass
        return False


def _proc_mb(pid):
    try:
        return int(Path("/proc/%d/statm" % pid).read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1e6
    except (OSError, ValueError, IndexError):
        return 0.0


def _tree_mb(pid, left=200):
    """Memory of a process and what it started, in MB."""
    total, todo = 0.0, [pid]
    while todo and left > 0:
        p = todo.pop()
        left -= 1
        total += _proc_mb(p)
        try:
            todo += [int(x) for x in Path("/proc/%d/task/%d/children" % (p, p)).read_text().split()]
        except (OSError, ValueError):
            pass
    return total


def health_line(now, up, secs, lag, cpu_secs):
    """This minute's line, from the counters -- which it empties."""
    routes, bg = _H["routes"], _H["bg"]
    _H["routes"], _H["bg"] = {}, {}
    req, slow = _H["req"], _H["slow"]
    _H["req"] = _H["slow"] = _H["lines"] = 0
    top = sorted(routes.items(), key=lambda kv: kv[1][1], reverse=True)[:5]
    o = {"t": int(now), "up": int(up), "lag_ms": int(lag * 1000),
         "cpu": round(cpu_secs / max(secs, 1e-6), 3), "rss_mb": int(_proc_mb(os.getpid())),
         "threads": _thr.active_count(), "req": req, "slow": slow,
         "routes": {k: [v[0], int(v[1] * 1000), int(v[2] * 1000), int(v[3] * 1000)] for k, v in top},
         "bg": {k: round(v / max(secs, 1e-6), 4) for k, v in bg.items()},
         "conv_n": len(_ROLL)}
    try:
        o["conv_mb"] = int(sum(c.get("off", 0) for c in list(_ROLL.values())) / 1e6)
        o["load"] = float(Path("/proc/loadavg").read_text().split()[0])
        for line in Path("/proc/meminfo").read_text().splitlines()[:5]:
            if line.startswith("MemAvailable:"):
                o["avail_mb"] = int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError, AttributeError):
        pass
    o.update(_H_SIZES)
    return o


def health_sizes():
    """Transcripts on disk, and each running session's own: twice an hour.
    The only part that looks at the disk, and it only asks sizes."""
    n = size = 0
    for root, pat in ((CODEX_DIR, "rollout-*.jsonl"), (CLAUDE_PROJECTS, "*.jsonl")):
        try:
            for f in root.rglob(pat):
                try:
                    size += f.stat().st_size
                    n += 1
                except OSError:
                    pass
        except OSError:
            pass
    _H_SIZES.update(tx_mb=int(size / 1e6), tx_n=n)
    sess = {}

    def add(label, pid, path):
        if not pid:
            return
        try:
            tx = path.stat().st_size / 1e6 if path else 0.0
        except OSError:
            tx = 0.0
        conv = (_ROLL.get(str(path)) or {}).get("off", 0) / 1e6 if path else 0.0
        sess[label] = {"tx_mb": int(tx), "rss_mb": int(_tree_mb(pid)), "conv_mb": int(conv)}
    for name in list(FOLDERS):
        try:
            rec = claude_proc(name)
            sid = rec.get("sessionId") if rec else None
            add(name + SUFFIX, rec.get("pid") if rec else 0, claude_path(sid) if sid else None)
        except Exception:
            pass
    try:
        terms = term_entries()
    except Exception:
        terms = []
    for e in terms:
        try:
            t = e["name"][len("term:"):]
            pid, _ = _agent_proc(Path.home() / ".dtach" / t, "codex")
            ref = transcript_for(t, (Path.home() / ".dtach" / (t + ".cmd")).read_text()) if pid else ""
            add(t, pid, _codex_path(ref.split("file=", 1)[1]) if "file=" in ref else None)
        except Exception:
            pass
    health_write({"t": int(time.time()), "sessions": sess})


def _health_loop():
    started = time.time()
    health_write({"t": int(started), "start": os.getpid()})
    last, cpu0, lag, sized = started, sum(os.times()[:2]), 0.0, 0.0
    while True:
        t0 = time.monotonic()
        time.sleep(1)
        lag = max(lag, time.monotonic() - t0 - 1)
        now = time.time()
        if now - last < 60:
            continue
        try:
            cpu1 = sum(os.times()[:2])
            health_write(health_line(now, now - started, now - last, lag, cpu1 - cpu0))
            last, cpu0, lag = now, cpu1, 0.0
            # Not in the first minutes: a start is when everything else asks too.
            if now - started > 300 and now - sized > HEALTH_SIZES_S:
                sized = now
                with _Bg("health_sizes"):
                    health_sizes()
        except Exception:
            last = now


# What counts as unhealthy: (amber, red), from docs/health.md.
HEALTH_LIMITS = {"lag_ms": (250, 1000), "cpu": (0.5, 1.0), "rss_mb": (1500, 3000), "slow": (5, 30),
                 "starts": (3, 6), "crashes": (1, 3), "tx_mb": (200, 1000), "sess_rss_mb": (2000, 6000)}


def _health_state(key, v):
    amber, red = HEALTH_LIMITS[key]
    return "red" if v > red or (key in ("starts", "crashes") and v >= red) else \
           "amber" if v > amber or (key in ("starts", "crashes") and v >= amber) else "ok"


def health_report(now=None):
    """The last hour, for the dashboard: each check with its number and its
    state, the worst of them, and the sessions that are large."""
    now = now or time.time()
    lines = []
    for p in (str(HEALTH_FILE) + ".old", str(HEALTH_FILE)):
        try:
            with open(p, "rb") as fh:
                fh.seek(0, 2)
                at = max(0, fh.tell() - (256 << 10))
                fh.seek(at)
                # Begun part way through the file, the first line is a piece of one.
                for raw in fh.read().split(b"\n")[1 if at else 0:]:
                    o = _jobj(raw) if raw else None
                    if o and isinstance(o.get("t"), (int, float)):
                        lines.append(o)
        except OSError:
            pass
    hour = [o for o in lines if now - o["t"] <= 3600]
    mins = [o for o in hour if "lag_ms" in o]
    ten = [o for o in mins if now - o["t"] <= 600]
    num = lambda o, k: o[k] if isinstance(o.get(k), (int, float)) else 0
    starts = [o for o in hour if "start" in o]
    # A start with no "stop" written before it: the server before it died.
    crashes, prev = 0, None
    for o in lines:
        if "start" in o:
            if prev is not None and "stop" not in prev and now - o["t"] <= 3600:
                crashes += 1
        if "start" in o or "stop" in o or "lag_ms" in o:
            prev = o
    sess = next((o["sessions"] for o in reversed(lines) if isinstance(o.get("sessions"), dict)), {})
    big_tx = max([num(v, "tx_mb") for v in sess.values() if isinstance(v, dict)] or [0])
    big_rss = max([num(v, "rss_mb") for v in sess.values() if isinstance(v, dict)] or [0])
    last = mins[-1] if mins else {}
    checks = [
        ("lag_ms", "slowest wake-up, last 10 min", max([num(o, "lag_ms") for o in ten] or [0]), "ms"),
        ("cpu", "CPU, last 10 min", round(sum(num(o, "cpu") for o in ten) / len(ten), 2) if ten else 0, "of a core"),
        ("rss_mb", "memory", num(last, "rss_mb"), "MB"),
        ("slow", "requests over 1 s, last 10 min", sum(num(o, "slow") for o in ten), ""),
        ("starts", "starts, last hour", len(starts), ""),
        ("crashes", "of those, after a crash", crashes, ""),
        ("tx_mb", "largest session transcript", big_tx, "MB"),
        ("sess_rss_mb", "largest session's agent memory", big_rss, "MB"),
    ]
    out = [{"key": k, "what": w, "value": v, "unit": u, "state": _health_state(k, v)} for k, w, v, u in checks]
    order = {"ok": 0, "amber": 1, "red": 2}
    worst = max(out, key=lambda c: order[c["state"]]) if out else None
    routes = {}
    for o in ten:
        for k, v in (o.get("routes") or {}).items():
            if isinstance(v, list) and len(v) in (3, 4):
                r = routes.setdefault(k, [0, 0, 0, 0])
                r[0] += v[0]; r[1] += v[1]; r[2] = max(r[2], v[2])
                r[3] += v[3] if len(v) == 4 else 0
    top = sorted(sess.items(), key=lambda kv: num(kv[1], "tx_mb") if isinstance(kv[1], dict) else 0, reverse=True)[:8]
    return {"state": worst["state"] if worst else "ok", "worst": worst, "checks": out, "minutes": len(mins),
            "last": {k: last.get(k) for k in ("up", "threads", "req", "conv_mb", "conv_n", "tx_mb", "tx_n",
                                                 "load", "avail_mb", "bg")},
            "routes": sorted(([k] + v for k, v in routes.items()), key=lambda r: r[2], reverse=True)[:6],
            "sessions": [dict(v, name=k) for k, v in top if isinstance(v, dict)]}


def with_nonce(page, extra=""):
    """(page, policy): the page's own <script> and <style> tags carry a fresh
    nonce, and only they may run. Everything a page shows from a file or a
    transcript is escaped, so a literal "<script>" can only be the
    template's. Style attributes stay allowed -- ANSI colours, table cells
    and KaTeX are drawn with them, from server-built values."""
    import secrets
    n = secrets.token_urlsafe(18)
    page = (page.replace("<script>", '<script nonce="%s">' % n)
                .replace("<style>", '<style nonce="%s">' % n))
    csp = ("default-src 'none'; base-uri 'none'; object-src 'none'; "
           "form-action 'none'; frame-ancestors 'self'; "
           "script-src 'self' 'nonce-%s'; style-src-elem 'self' 'nonce-%s'; "
           "style-src-attr 'unsafe-inline'; img-src 'self' data:; "
           "font-src 'self'; connect-src 'self'; manifest-src 'self'; "
           "frame-src 'self'%s" % (n, n, extra))
    return page, csp

class Handler(BaseHTTPRequestHandler):
    # A socket timeout while the request is read: without one, a client that
    # never finishes its headers holds a thread forever, and the identity
    # check only runs once they are in. term_relay clears it on the sockets
    # it takes over, so an idle terminal is unaffected.
    timeout = 30

    def _gzip(self, data, ctype):
        """(body, compressed). Text compresses about five-fold, and on a
        phone over a slow link the page and its transcript are most of the
        wait: 125 KB of history JSON was 4 s at airplane speed before
        anything showed. Only text types, only when the browser says it
        takes gzip, and only past a kilobyte; fonts and images are already
        compressed."""
        if len(data) < 1024 or "gzip" not in (self.headers.get("Accept-Encoding") or ""):
            return data, False
        if not (ctype.startswith("text/") or "json" in ctype
                or "javascript" in ctype or "svg" in ctype):
            return data, False
        import gzip as _gz
        return _gz.compress(data, 6), True

    def _send(self, code, body, ctype="application/json"):
        csp = None
        if ctype == "text/html":
            body, csp = with_nonce(body)
        data, packed = self._gzip(body.encode(), ctype)
        self.send_response(code)
        if csp:
            self.send_header("Content-Security-Policy", csp)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        if packed:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._no_framing()
        self.end_headers()
        self.wfile.write(data)

    def _no_framing(self):
        # A page on another site must not be able to frame this one: a click
        # inside the frame is a same-origin request, so same_site() would
        # pass it, and a framed terminal takes keystrokes.
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")

    def _send_bytes(self, data, ctype, cache="public, max-age=604800"):
        data, packed = self._gzip(data, ctype)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if packed:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self._no_framing()
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._guarded(self._get)

    def do_POST(self):
        # After, not before: a status built while the action ran would be
        # shared as if it showed the action.
        try:
            self._guarded(self._post)
        finally:
            status_stale()

    def _guarded(self, fn):
        """One bad input answers 500; it never drops the connection with
        nothing said, and never takes a page down for everyone."""
        t0, c0 = time.perf_counter(), time.thread_time()
        try:
            fn()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                self._send(500, json.dumps({"error": type(e).__name__}))
            except OSError:
                pass
        finally:
            # How long it took, counted by route (docs/health.md).
            health_req(getattr(self, "path", ""), time.perf_counter() - t0, time.thread_time() - c0)

    def _get(self):
        if not good_host(self.headers):
            self._send(403, json.dumps({"error": "unexpected Host"}))
            return
        if not allowed(self.headers):
            who = caller_login(self.headers) or "no Tailscale identity"
            self._send(403, DENIED.replace("__WHO__", _html.escape(who)),
                       "text/html")
            return
        # Another site may link here, and that is all. A cross-site request
        # that is not a top-level visit to the dashboard itself is somebody
        # else's page spending this server's time or memory as you.
        site = (self.headers.get("Sec-Fetch-Site") or "").lower()
        if site and site not in ("same-origin", "none") and page_visit(self.headers, self.path):
            # Let in, and written down: which browsers arrive this way, and
            # for what, is how the rule above came to be -- and how it will
            # be known if it should change again.
            refused_log(self.headers, self.path, let=True)
        elif site and site not in ("same-origin", "none"):
            refused_log(self.headers, self.path)
            self._send(403, json.dumps({
                "error": "cross-site request refused",
                # Said on the page, since the page is all a phone shows:
                # what was asked for, and what the browser said of it.
                "asked": self.path.split("?", 1)[0][:80], "site": site[:20],
                "mode": (self.headers.get("Sec-Fetch-Mode") or "")[:20],
                "dest": (self.headers.get("Sec-Fetch-Dest") or "")[:20]}))
            return
        if self.path in ("/", "/index.html"):
            # Escaped for a script element, not merely for HTML: pane
            # snippets are arbitrary terminal text, and "<!--<script>" in one
            # would swallow the rest of the page. textContent protects what
            # goes *into* the DOM; this blob is the script itself.
            init = _js(status_shared())
            self._send(200, PAGE.replace("__INIT__", init), "text/html")
        elif self.path == "/file" or self.path.startswith("/file?"):
            from urllib.parse import parse_qs, urlparse
            want = (parse_qs(urlparse(self.path).query).get("path") or [""])[0]
            f = safe_file(want)
            if f is None:
                d = safe_dir(want) or (safe_dir(FILE_ROOT) if not want else None)
                if d is not None:
                    self._send(200, dir_page(d), "text/html")
                    return
                self._send(404, json.dumps(
                    {"error": "no such file under " + str(FILE_ROOT)}))
                return
            partial = False
            try:
                size = f.stat().st_size
                if size > FILE_MAX:
                    # Read the head only: a 950MB evidence file must not be
                    # pulled into memory to answer a page request.
                    with f.open("rb") as fh:
                        data = fh.read(FILE_HEAD)
                    partial = True
                else:
                    data = f.read_bytes()
            except OSError as e:
                self._send(403, json.dumps({"error": str(e)}))
                return
            raw = (parse_qs(urlparse(self.path).query).get("raw") or ["0"])[0] == "1"
            ctype = FILE_TYPES.get(f.suffix.lower())
            view = None if (raw or ctype) else file_view(f, data, size, partial)
            if view and view[0]:
                # A page we generated ourselves. Its script carries this
                # response's nonce, the file's content is escaped before it
                # goes in, and the policy admits nothing else.
                body, extra = view
                mb = _size_of(size)
                page = (_page_common(FILE_PAGE, f, f.parent)
                        .replace("__EXTRA__", extra)
                        .replace("__BODY__", body)
                        .replace("__NAME__", _html.escape(f.name))
                        .replace("__SIZE__", mb)
                        .replace("__PATH__", _crumbs(f.parent))
                        .replace("__RAWLABEL__", "raw")
                        .replace("__RAW__", "file?raw=1&path=" + _url_q(str(f))))
                page, csp = with_nonce(page)
                out = page.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(out)))
                self.send_header("Content-Security-Policy", csp)
                self.send_header("Cache-Control", "no-store")
                self._no_framing()
                self.end_headers()
                self.wfile.write(out)
                return
            # Images and PDFs get their real type so they render; everything
            # else goes out as text, so a file from a transcript cannot run
            # script against this origin.
            #
            # HTML is the exception, because a page that will not render is
            # not a page: a generated report is worth reading as itself and
            # useless as source. It is served as HTML but disowned -- CSP
            # "sandbox" puts it in an opaque origin, so it shares nothing
            # with roost, and "allow-scripts" is granted only alongside a
            # policy with no connect-src and no external anything, so its
            # script can open a collapsed section and cannot phone anywhere.
            #
            # A PDF is the other exception, to the sandbox only. Desktop
            # Chrome will not open its PDF viewer in a sandboxed document --
            # it shows "blocked by Chrome", ERR_BLOCKED_BY_CLIENT -- so PDFs
            # were unreadable there. (Headless chromium renders a top-level
            # one regardless, and blocks one in a sandboxed frame, so the
            # harnesses cannot show the difference; they check the header.) The browser's viewer renders the file in a process
            # of its own, not as a page of this origin, so the sandbox was
            # guarding nothing there; nosniff, the exact type and the framing
            # rule stay.
            html = f.suffix.lower() in (".html", ".htm")
            pdf = ctype == "application/pdf"
            self.send_response(200)
            self.send_header("Content-Type",
                             "text/html; charset=utf-8" if html
                             else (ctype or "text/plain; charset=utf-8"))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             ("sandbox allow-scripts; default-src 'none'; "
                              "script-src 'unsafe-inline' 'unsafe-eval'; "
                              "style-src 'unsafe-inline'; "
                              "font-src data:; "
                              "img-src data:; frame-ancestors 'self'")
                             if html else "frame-ancestors 'self'" if pdf
                             else "sandbox; frame-ancestors 'self'")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            # ASCII only: a name with CR/LF would split the header, and one
            # outside latin-1 would not encode at all.
            self.send_header("Content-Disposition", 'inline; filename="%s"'
                             % "".join(c if " " <= c < "\x7f" and c not in '"\\'
                                       else "_" for c in f.name))
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        elif self.path.startswith("/vendor/"):
            # The two libraries the pages use, served from disk. Confined to
            # the vendor directory and to the handful of extensions those
            # libraries are made of -- this is not a second file server.
            from urllib.parse import unquote, urlparse
            rel = unquote(urlparse(self.path).path)[len("/vendor/"):]
            try:
                f = (VENDOR / rel).resolve()
                root = VENDOR.resolve()
                ok = (f.is_relative_to(root) and f.suffix in _VENDOR_TYPES
                      and f.is_file())
            except (OSError, ValueError):
                ok = False
            if not ok:
                self._send(404, "not found", "text/plain")
                return
            self._send_bytes(f.read_bytes(), _VENDOR_TYPES[f.suffix])
        elif self.path.startswith("/icon.png") or self.path == "/favicon.ico":
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            try:
                size = int((q.get("s") or ["180"])[0])
            except ValueError:
                size = 180
            # Bounded: the drawing is per-pixel, so an unbounded size would be
            # a way to make the server spin.
            size = min((16, 32, 64, 180, 192, 512), key=lambda x: abs(x - size))
            self._send_bytes(icon_png(size, bool(q.get("m"))), "image/png")
        elif self.path.startswith("/manifest.webmanifest"):
            self._send_bytes(MANIFEST.encode(), "application/manifest+json")
        elif self.path.startswith("/t?") or self.path == "/t":
            from urllib.parse import parse_qs, urlparse
            n = (parse_qs(urlparse(self.path).query).get("name") or [""])[0]
            # Constrained before it is echoed into the page or the iframe src.
            if not n or not all(c.isalnum() or c in "-_" for c in n):
                self._send(400, json.dumps({"error": "bad name"}))
                return
            import re as _re2
            # "<name>-side" is the side chat of <name>: the same terminal,
            # another conversation. Everything about the session below is
            # the session's; only the transcript, and the name shown, differ.
            view, (n, side) = n, session_view(n)
            cmd = ""
            try:
                cmd = (Path.home() / ".dtach" / f"{n}.cmd").read_text()
            except OSError:
                pass
            hist = view_transcript(view)
            others = [(n, "main")] if side else []
            for k in range(1, view_sides(n) + 1):
                if k != side:
                    others.append(("%s-side%s" % (n, "" if k == 1 else k), "side" + ("" if k == 1 else str(k))))
            threads = "".join('<a class="thr" href="t?name=%s">%s</a>' % (_html.escape(v, quote=True), label)
                              for v, label in others)
            # Where a bare file name in the terminal is resolved from: the
            # folder the session runs in.
            cwd = ""
            cmcwd = _re2.search(r"cd\s+(\S+)", cmd)
            if cmcwd:
                try:
                    cwd = str(_xpath(cmcwd.group(1)).resolve())
                except (OSError, ValueError, RuntimeError):
                    cwd = ""
            body = TERMWRAP_PAGE.replace("__BUILD__", BUILD).replace(
                # The roots the terminal may linkify, which are exactly the
                # roots the file viewer will serve.
                "__ROOTDIRS__", _js([str(d) for d, _ in FILE_ROOTS])).replace(
                "__CWD__", _js(cwd)).replace(
                "__HOME__", _js(str(Path.home()))).replace(
                "__VIEW__", view).replace("__SIDE__", str(side)).replace(
                "__THREADS__", threads).replace(
                "__NAME__", n).replace(
                "__FILE__", _js(hist.split("file=")[1] if hist else "")).replace(
                "__NOCONV__", "true" if (HARNESS_INFO.get(ccmsg.harness_of_cmd(cmd)) or {}).get("level", 4) < 2 else "false").replace(
                # The page's codex-only parts (goals, side chats) are for
                # "codex"; another harness is its own name, and has none.
                "__KIND__", _js("codex" if _re2.search(r"\bcodex\b", cmd)
                                and not _re2.search(r"\bclaude\b", cmd)
                                else ccmsg.harness_of_cmd(cmd) if ccmsg.harness_of_cmd(cmd) not in ("claude", "codex") else "")).replace(
                # The transcript now has its own tab; a link to the
                # standalone page would just be a second way in.
                "__HIST__",
                "" if hist else '<span class="r">no transcript found</span>')
            self._send(200, body, "text/html")
        elif self.path.startswith("/term/") or self.path == "/term":
            # Relay to ttyd rather than letting tailscale serve hand /term
            # straight to it. That puts the terminal behind the same identity
            # check as everything else -- serve has no notion of "this user
            # only" -- and lets ttyd bind loopback, so it cannot be reached
            # directly on the tailnet IP. Once the websocket upgrade is done
            # this is just bytes in both directions.
            #
            # same_site() as well, although this is a GET: the websocket
            # behind it is a writable shell, and a page on any site can open
            # one -- the login header rides along whoever asked.
            if not same_site(self.headers):
                self._send(403, json.dumps({"error": "cross-site"}))
                return
            if term_relay(self):
                return
            # Only reached when tailscale serve has no /term mapping on the
            # port this page came in on: with one, the proxy takes the
            # request long before it gets here. It used to fall through to
            # the JSON 404, which inside the terminal iframe read as
            # {"error": "not found"} and explained nothing.
            host = req_host(self.headers)
            self._send(200, TERM_MISSING.replace("__HOST__", _html.escape(host)),
                       "text/html")
        elif self.path.startswith("/terminals"):
            # Links into the single ttyd service (one port, ?arg=<name>).
            # Reached over the same tailnet hostname as this page: ttyd
            # listens on a private socket, so everything goes through the
            # dashboard's relay.
            import os
            d = Path.home() / ".dtach"
            # Relative link: the terminal is mounted at /term on THIS port
            # via `tailscale serve --set-path`, so one URL covers everything.
            rows = []
            for f in sorted(d.glob("*.cmd")):
                n = _html.escape(f.stem, quote=True)
                live = "running" if (d / f.stem).is_socket() else "not started"
                cmd = _html.escape(f.read_text()[:90])
                rows.append(
                    f'<li><a href="/t?name={n}">{n}</a>'
                    f' <span class="s">{live}</span><div class="c">{cmd}</div></li>')
            body = TERMS_PAGE.replace("__ROWS__", "".join(rows) or "<li><em>none defined yet</em></li>")
            self._send(200, body, "text/html")
        elif self.path.startswith("/codex"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            want = (q.get("file") or [""])[0]
            files = claude_files(40) + codex_files()
            if not any(f["file"] == want for f in files):
                want = files[0]["file"] if files else ""
            # Grouped by cwd rather than repeating it on every row. Codex
            # forks a fresh rollout per resume, so one folder owns four or
            # five files and the path -- the longest part of the label -- was
            # restated each time, which on a phone left no room for the two
            # fields that actually distinguish the rows.
            groups = {}
            for x in files:
                key = x["cwd"].replace(str(Path.home()), "~") or "?"
                key += " · Claude Code" if x["file"].startswith("claude:") else " · codex"
                groups.setdefault(key, []).append(x)
            opts = "".join(
                '<optgroup label="{g}">{rows}</optgroup>'.format(
                    g=_html.escape(k),
                    rows="".join(
                        '<option value="{f}"{sel}>{w} · {mb}MB</option>'.format(
                            f=_html.escape(x["file"], quote=True),
                            sel=" selected" if x["file"] == want else "",
                            w=x["when"], mb=x["mb"])
                        for x in v))
                for k, v in groups.items())
            termof = {v: k for k, v in claude_sid_by_tmux().items()}
            self._send(200, CODEX_PAGE.replace("__OPTIONS__", opts)
                       .replace("__TERMOF__", _js(termof)), "text/html")
        elif self.path.startswith("/api/codex"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            want = (q.get("file") or [""])[0]
            if not want:                      # default to the newest session
                files = codex_files(1)
                want = files[0]["file"] if files else ""
            f = _codex_path(want)
            if f is None:
                self._send(404, json.dumps({"error": "unknown session file"}))
                return
            try:
                n = max(10, min(100000, int((q.get("items") or ["100000"])[0])))
            except ValueError:
                n = 200
            try:
                skip = max(0, int((q.get("skip") or ["0"])[0]))
            except ValueError:
                skip = 0
            frm = None
            if q.get("from"):
                try:
                    frm = max(0, int(q["from"][0]))
                except ValueError:
                    frm = None
            index = codex_files(200) + claude_files(60)
            cwd_of = transcript_base(want, f, index)
            md = (q.get("md") or ["1"])[0] == "1"
            conv = (q.get("conv") or ["0"])[0] == "1"
            if (q.get("all") or ["0"])[0] == "1":
                # Every rollout sharing this one's folder, oldest first, each
                # with its own heading. Codex starts a new file on every
                # resume, so one line of work is spread across several -- and
                # reading them one at a time is exactly the thing the folder
                # grouping makes visible. `items` still caps EACH file, so a
                # 37 MB rollout cannot swamp the response.
                idx = index
                cwd = next((x["cwd"] for x in idx if x["file"] == want), None)
                mates = [x for x in idx if x["cwd"] == cwd] if cwd is not None \
                    else [x for x in idx if x["file"] == want]
                parts, total = [], 0
                for x in reversed(mates):          # index is newest-first
                    p = _codex_path(x["file"])
                    if p is None:
                        continue
                    b, t = codex_html(p, n, md=md, base=x["cwd"], conv=conv)
                    parts.append(
                        '<div class="filehdr">{w} · {mb}MB · {f}</div>'.format(
                            w=_html.escape(x["when"]), mb=x["mb"],
                            f=_html.escape(x["file"])) + b)
                    total += t
                self._send(200, json.dumps(
                    {"html": "".join(parts), "total": total,
                     "files": len(parts), "target": codex_target(cwd_of)}))
                return
            if (q.get("count") or ["0"])[0] == "1":
                # "Has anything changed?" — the poll's real question. Building
                # the HTML to answer it costs half a megabyte a time.
                _, total = codex_html(f, 10, 0, None, conv=conv)
                self._send(200, json.dumps({"total": total, "counted": True,
                                            "target": codex_target(cwd_of)}))
                return
            body, total = codex_html(f, n, skip, frm, md, cwd_of, conv)
            self._send(200, json.dumps({"html": body, "total": total,
                                        "skip": skip, "from": frm,
                                        "more": (frm if frm is not None
                                                 else max(0, total - skip - n)),
                                        "target": codex_target(cwd_of)}))
        elif self.path.startswith("/logs"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            want = (q.get("name") or [""])[0]
            sessions = tmux_sessions()
            if not any(x["name"] == want for x in sessions):
                want = sessions[0]["name"] if sessions else ""
            # Name the agent, not the process. pane_current_command is the
            # binary ("claude", "node", "bash"), which does not say which
            # assistant is in the pane -- and with codex sessions alongside
            # claude ones that is the thing you are choosing between.
            def _agent(cmd):
                c = (cmd or "").lower()
                if "codex" in c:
                    return "codex"
                if "claude" in c or c == "node":
                    return "claude"
                return cmd or "—"
            opts = "".join(
                '<option value="{n}"{sel}>{n} · {a}</option>'.format(
                    n=_html.escape(x["name"], quote=True),
                    sel=" selected" if x["name"] == want else "",
                    a=_html.escape(_agent(x["cmd"])))
                for x in sessions)
            body = (LOGS_PAGE.replace("__OPTIONS__", opts)
                             .replace("__HIST__", _js(claude_sid_by_tmux()))
                             .replace("__TITLE__", _html.escape(f"{want} — logs")))
            self._send(200, body, "text/html")
        elif self.path.startswith("/api/pane"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            name = (q.get("name") or [""])[0]
            try:
                n = max(10, min(5000, int((q.get("lines") or ["200"])[0])))
            except ValueError:
                n = 200
            if not any(x["name"] == name for x in tmux_sessions()):
                self._send(404, json.dumps({"error": "unknown session"}))
                return
            self._send(200, json.dumps({"html": pane_html(name, n)}))
        elif self.path.startswith("/api/doc"):
            # The body of a document, for swapping into a page that is
            # already open. Same resolution and the same renderers as /file;
            # what it leaves out is the page.
            from urllib.parse import parse_qs, urlparse
            want = (parse_qs(urlparse(self.path).query).get("path") or [""])[0]
            d = safe_dir(want)
            if d is not None:
                body, n = dir_body(d)
                self._send(200, json.dumps({
                    "kind": "dir", "path": str(d), "name": d.name or str(d),
                    "size": "%d items" % n, "dir": str(d),
                    "crumbs": _crumbs(d), "extra": _DIR_CSS, "body": body,
                    "session": doc_sessions(d),
                    "raw": "file?path=" + _url_q(str(d)), "rawlabel": "browse"}))
                return
            f = safe_file(want)
            if f is None:
                self._send(404, json.dumps({"error": "no such file"}))
                return
            try:
                size = f.stat().st_size
                partial = size > FILE_MAX
                with f.open("rb") as fh:
                    data = fh.read(FILE_HEAD if partial else size)
            except OSError as e:
                self._send(403, json.dumps({"error": str(e)}))
                return
            if FILE_TYPES.get(f.suffix.lower()):
                # An image or a PDF is not markup to drop into the page; let
                # the browser fetch it as itself.
                self._send(200, json.dumps({"kind": "raw",
                                            "url": "file?path=" + _url_q(str(f))}))
                return
            raw_q = (parse_qs(urlparse(self.path).query).get("raw") or [""])[0]
            if raw_q == "1":
                # The source of a file that normally renders -- JSON, a
                # document, a table -- shown in the page it was opened from,
                # with the tree still beside it. It used to be a link out to
                # text/plain, which is a different page with none of that.
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    self._send(200, json.dumps({"kind": "raw",
                                                "url": "file?path=" + _url_q(str(f))}))
                    return
                lang = _HL_LANG.get(f.suffix.lower().lstrip("."), "")
                body = ('<pre class="src"><code class="%s">%s</code></pre>'
                        % ("language-" + lang if lang else "nohighlight",
                           _html.escape(text)))
                self._send(200, json.dumps({
                    "kind": "file", "path": str(f), "name": f.name,
                    "size": _size_of(size) + " · source",
                    "dir": str(f.parent), "crumbs": _crumbs(f),
                    "extra": _SRC_CSS, "body": body,
                    "session": doc_sessions(f),
                    "raw": "file?path=" + _url_q(str(f)),
                    "rawlabel": "rendered"}))
                return
            view = file_view(f, data, size, partial)
            if view and view[0]:
                body, extra = view
            else:
                try:
                    body = "<pre>%s</pre>" % _html.escape(data.decode("utf-8"))
                    extra = ""
                except UnicodeDecodeError:
                    self._send(200, json.dumps({"kind": "raw",
                                                "url": "file?path=" + _url_q(str(f))}))
                    return
            self._send(200, json.dumps({
                "kind": "file", "path": str(f), "name": f.name,
                "size": _size_of(size), "dir": str(f.parent),
                "crumbs": _crumbs(f.parent), "extra": extra, "body": body,
                "session": doc_sessions(f),
                "raw": "file?raw=1&path=" + _url_q(str(f)), "rawlabel": "raw"}))
        elif self.path.startswith("/api/slots"):
            from urllib.parse import parse_qs, urlparse
            owner = (parse_qs(urlparse(self.path).query).get("owner") or [""])[0]
            d = _slots_read()
            self._send(200, json.dumps({
                "slots": [{k: v for k, v in x.items() if k != "text"}
                          for x in slots_for(owner)],
                "defs": slot_defs(owner),
                "auto": [k for k, v in d.get("auto", {}).items()
                         if v and k.startswith(owner.lstrip("@") + ">")],
                "reply": reply_target(owner)}))
        elif self.path.startswith("/api/gitstate"):
            from urllib.parse import parse_qs, urlparse
            want = (parse_qs(urlparse(self.path).query).get("path") or [""])[0]
            f = safe_file(want) or safe_dir(want)
            if f is None:
                self._send(404, json.dumps({"error": "no such path"}))
                return
            self._send(200, json.dumps(
                {"state": git_state(f, f.is_dir())}))
        elif self.path.startswith("/api/find"):
            # A bare file name off a terminal line -- "Added DESIGN-NOTES.md"
            # -- resolved against the folder the session runs in, then the
            # folders below it. The same search the transcript's links use.
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            name = (q.get("name") or [""])[0]
            base = (q.get("base") or [""])[0]
            # A bare name or a relative path -- "NOTES.md" or
            # "tmp/codex-01a06fd2-t42/solver-v1/NOTES.md".
            # Not an absolute one (that route needs no help) and nothing
            # that climbs: containment below would refuse it anyway, and
            # refusing it here keeps the search from wandering.
            parts = name.split("/")
            if (not name or name.startswith("/") or ".." in parts
                    or "." in parts or "" in parts):
                self._send(404, json.dumps({"error": "not a file name"}))
                return
            d = safe_dir(base) if base else None
            hit = None
            if d is not None:
                hit = (safe_file(d / name) or safe_dir(d / name)
                       or _find_below(d, name))
            if hit is None:
                self._send(404, json.dumps({"error": "not found"}))
                return
            self._send(200, json.dumps({"path": str(hit)}))
        elif self.path.startswith("/api/tree"):
            # One directory at a time, for the viewer's sidebar. Lazy on
            # purpose: a root like ~/src has tens of thousands of files under
            # it, and a tree that reads them all to draw one level is a tree
            # that never opens.
            from urllib.parse import parse_qs, urlparse
            want = (parse_qs(urlparse(self.path).query).get("path") or [""])[0]
            d = safe_dir(want) if want else (FILE_ROOTS[0][0] if FILE_ROOTS else None)
            if d is None:
                self._send(404, json.dumps({"error": "not a readable folder"}))
                return
            kids = []
            try:
                listing = sorted(listable(d),
                                 key=lambda x: (not x.is_dir(), x.name.lower()))[:2000]
                # Both orders are sent as one answer: the times ride along
                # and the page re-sorts without asking again, so flipping the
                # button is instant.
                times = entry_times(listing)
                here = where(d, True)
                for x in listing:
                    try:
                        isdir = x.is_dir()
                        e = {"name": x.name, "path": str(x), "dir": isdir,
                             "mt": int(times.get(x.name, 0)),
                             "size": 0 if isdir else x.stat().st_size}
                        # Only the differences travel: every row in a folder
                        # shares its session and its repository unless the row
                        # is itself a session root or a checkout of its own.
                        w = where(x, isdir)
                        for k in ("sess", "sroot", "git", "branch"):
                            if w[k] != here[k]:
                                e["w"] = w
                                break
                        kids.append(e)
                    except OSError:
                        continue           # a broken symlink: skip it
            except OSError as e:
                self._send(403, json.dumps({"error": str(e)}))
                return
            root = root_of(d)[0]
            self._send(200, json.dumps({
                "path": str(d), "name": d.name or str(d),
                "parent": str(d.parent) if root and d != root else "",
                "root": str(root) if root else "",
                "roots": [str(r) for r, _ in FILE_ROOTS],
                "where": here, "entries": kids}))
        elif self.path.startswith("/api/repos"):
            self._send(200, json.dumps(repo_tree()))
        elif self.path.startswith("/api/remote"):
            self._send(200, json.dumps(remote_repos("fresh=1" in self.path)))
        elif self.path == "/api/health":
            # How the server itself is doing, over the last hour: docs/health.md.
            self._send(200, json.dumps(health_report()))
        elif self.path.startswith("/api/waited"):
            # How long sessions sat waiting on a person: over the last
            # `hours` (default 24), by session, and the latest waits.
            from urllib.parse import parse_qs, urlparse
            try:
                hours = max(1.0, min(24 * 90, float((parse_qs(urlparse(self.path).query)
                                                     .get("hours") or ["24"])[0])))
            except ValueError:
                hours = 24.0
            t = waited_totals(time.time() - hours * 3600)
            recent = []
            try:
                for line in WAITED.read_text().splitlines()[-12:]:
                    r = _jobj(line)
                    if isinstance(r, dict):
                        recent.append(r)
            except OSError:
                pass
            t.update({"hours": hours, "recent": recent[::-1],
                      "open": {p: round(time.time() - w["start"]) for p, w in _WAITING.items()}})
            self._send(200, json.dumps(t))
        elif self.path == "/api/harnesses":
            # The agent programs there are: which are on, which installed.
            self._send(200, json.dumps(harness_list()))
        elif self.path.startswith("/api/manage"):
            if "fresh=1" in self.path:
                _VERS.clear()              # "check again": the version as it is now
            self._send(200, json.dumps(manage_state()))
        elif self.path.startswith("/api/peers"):
            self._send(200, json.dumps(
                [{"kind": k, "name": n, "session": a, "via": t}
                 for k, n, a, t in ccmsg.targets()]))
        elif self.path.startswith("/api/term-reader"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            n = q.get("name", [""])[0]
            self._send(200, json.dumps({"cid": TERM_READER.get(n, "")}))
        elif self.path.startswith("/api/ping"):
            self._send(200, json.dumps({"id": SERVER_ID, "build": BUILD}))
        elif self.path.startswith("/api/ask"):
            from urllib.parse import parse_qs, urlparse
            n = (parse_qs(urlparse(self.path).query).get("name") or [""])[0]
            if not n or not all(c.isalnum() or c in "-_" for c in n):
                self._send(400, json.dumps({"error": "bad name"}))
                return
            self._send(200, json.dumps(session_ask(n)))
        elif self.path.startswith("/api/userturns"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            p = _codex_path((q.get("file") or [""])[0])   # refuses outside the session trees
            try:
                since = float((q.get("since") or ["0"])[0])
            except ValueError:
                since = 0.0
            if p is None:
                self._send(400, json.dumps({"error": "no such transcript"}))
                return
            self._send(200, json.dumps({"turns": user_turns(p, since)}))
        elif self.path.startswith("/api/said"):
            from urllib.parse import parse_qs, urlparse
            n = (parse_qs(urlparse(self.path).query).get("name") or [""])[0]
            if not n or not all(c.isalnum() or c in "-_" for c in n):
                self._send(400, json.dumps({"error": "bad name"}))
                return
            self._send(200, json.dumps({"said": said_recent(n)}))
        elif self.path.startswith("/api/transcript"):
            # The transcript a session page shows, as the page itself names
            # it at load: for a page opened before there was one.
            from urllib.parse import parse_qs, urlparse
            n = (parse_qs(urlparse(self.path).query).get("name") or [""])[0]
            if not n or not all(c.isalnum() or c in "-_" for c in n):
                self._send(400, json.dumps({"error": "bad name"}))
                return
            ref = view_transcript(n)          # a side chat's page asks by its own name
            self._send(200, json.dumps({"file": ref.split("file=", 1)[1] if ref else ""}))
        elif self.path.startswith("/api/goal"):
            # The goal a codex session is working to, from its transcript's
            # last goal event; null for none, or for a Claude session.
            from urllib.parse import parse_qs, urlparse
            n = (parse_qs(urlparse(self.path).query).get("name") or [""])[0]
            if not n or not all(c.isalnum() or c in "-_" for c in n):
                self._send(400, json.dumps({"error": "bad name"}))
                return
            # asked: a "/goal <words>" sent since, that no goal came of.
            # persistent: codex's persistent mode, on or off (null: not said).
            # kind: whose goal this is -- codex's or Claude Code's, which has
            # one of its own -- or "" for a session that has no goal line.
            goal = asked = persistent = None
            kind = ""
            try:
                cmd = (Path.home() / ".dtach" / (n + ".cmd")).read_text()
                kind = ccmsg.harness_of_cmd(cmd)
                kind = kind if kind in ("codex", "claude") else ""
                ref = transcript_for(n, cmd) if kind else ""
                # A Claude card's page knows its conversation, which a
                # definition that only says --continue does not name.
                own = (parse_qs(urlparse(self.path).query).get("file") or [""])[0]
                if kind == "claude" and "file=claude:" not in ref and own.startswith("claude:"):
                    ref = "codex?file=" + own
                if kind == "codex" and "file=rollout-" in ref:
                    p = _codex_path(ref.split("file=", 1)[1])
                    if p is not None:
                        goal, asked = goal_state(p)
                        persistent = codex_persistent(p)
                elif kind == "claude" and "file=claude:" in ref:
                    p = _codex_path(ref.split("file=", 1)[1])
                    if p is not None:
                        goal = claude_goal(p)
            except OSError:
                pass
            self._send(200, json.dumps({"goal": goal, "asked": asked, "persistent": persistent, "kind": kind}))
        elif self.path.startswith("/api/draft"):
            from urllib.parse import parse_qs, urlparse
            n = (parse_qs(urlparse(self.path).query).get("name") or [""])[0]
            if not n or not all(c.isalnum() or c in "-_" for c in n):
                self._send(400, json.dumps({"error": "bad name"}))
                return
            self._send(200, json.dumps({"waiting": draft_peek(n)}))
        elif self.path.startswith("/api/whoami"):
            # What tailscaled's serve proxy says about the caller. These are
            # populated for tailnet traffic only, and tailscaled strips any
            # client-supplied copy before forwarding -- which is the property
            # the whole identity scheme rests on, so it is worth being able
            # to look at directly rather than taking on faith.
            self._send(200, json.dumps({
                "login": self.headers.get("Tailscale-User-Login", ""),
                "name": self.headers.get("Tailscale-User-Name", ""),
                "host": self.headers.get("Host", ""),
                "peer": self.client_address[0],
                "all_tailscale_headers": {k: v for k, v in self.headers.items()
                                          if k.lower().startswith("tailscale")},
                "forwarded": {k: v for k, v in self.headers.items()
                              if k.lower().startswith("x-forwarded")},
            }))
        elif self.path == "/api/status":
            self._send(200, json.dumps(status_shared()))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def _post(self):
        # Everything that changes something is a POST, so this is the whole
        # of the write surface.
        if not good_host(self.headers):
            self._send(403, json.dumps({"error": "unexpected Host"}))
            return
        if not same_site(self.headers):
            self._send(403, json.dumps(
                {"error": "cross-site request refused"}))
            return
        if not allowed(self.headers):
            who = caller_login(self.headers) or "no Tailscale identity"
            self._send(403, DENIED.replace("__WHO__", _html.escape(who)),
                       "text/html")
            return
        if self.path.startswith("/api/session"):
            # A card for a folder that already exists on disk. The session
            # itself is started the way every other one is -- by pressing the
            # card -- so there is one path into a running claude, not two.
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            agent = (q.get("agent") or ["claude"])[0]
            path = (q.get("path") or [""])[0]
            note = ""
            if (q.get("clone") or [""])[0]:
                # A GitHub repository from the configured sources: cloned
                # into src_dir, then a card as for any folder there.
                path, err = clone_repo(q["clone"][0], (q.get("name") or [""])[0], agent)
                if err:
                    self._send(400, json.dumps({"error": err}))
                    return
                note = "cloned into %s" % path
                if not (q.get("name") or [""])[0]:
                    q["name"] = [Path(path).name.replace(".", "-")]
            elif (q.get("create") or ["0"])[0] == "1":
                # A new repository first, in path as its parent; then the
                # card, exactly as for a folder that was already there.
                path, err, note = new_repo(path, (q.get("name") or [""])[0], agent,
                                           (q.get("template") or ["1"])[0] == "1")
                if err:
                    self._send(400, json.dumps({"error": err}))
                    return
            name, err = add_session(path, (q.get("name") or [""])[0], agent)
            if err:
                self._send(400, json.dumps({"error": err}))
                return
            result = "added"
            if (q.get("start") or ["1"])[0] == "1":
                result = (("codex started" if start_terminal(name[len("term:"):])
                           else "could not start codex")
                          if name.startswith("term:") else press(name))
            if note:
                result += "; " + note
            self._send(200, json.dumps({"result": result, "name": name}))
            return
        if self.path.startswith("/api/favorite"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            name = (q.get("name") or [""])[0]
            on = (q.get("on") or ["1"])[0] == "1"
            if name not in card_names():
                self._send(400, json.dumps({"error": "unknown card"}))
                return
            self._send(200, json.dumps({"result": "ok", "favorites": set_favorite(name, on)}))
            return
        if self.path == "/api/trace":
            # Debug sink for ?trace=1 on a terminal page. Appended, not
            # served back: it exists to be read from the machine.
            try:
                n = int(self.headers.get("Content-Length") or 0)
                rec = self.rfile.read(min(n, 1 << 20)).decode("utf-8", "replace")
                trace = Path.home() / ".roost" / "trace.jsonl"
                trace.parent.mkdir(mode=0o700, exist_ok=True)
                if trace.exists() and trace.stat().st_size > 8 << 20:
                    trace.replace(trace.with_suffix(".jsonl.old"))
                fd = os.open(trace, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with os.fdopen(fd, "a") as fh:
                    fh.write(rec.replace("\n", " ") + "\n")
            except Exception as e:
                self._send(500, json.dumps({"error": str(e)}))
                return
            self._send(200, json.dumps({"result": "ok"}))
            return
        if self.path == "/api/reorder":
            try:
                n = int(self.headers.get("Content-Length", 0))
                # A body that is not {"names": [...]} is refused, not read as
                # an empty order: "order saved" was the answer to garbage.
                names = (_jobj(self.rfile.read(n) or b"") or {}).get("names")
                if not isinstance(names, list) or \
                   not all(isinstance(x, str) for x in names):
                    raise ValueError
            except (ValueError, OSError, AttributeError):
                self._send(400, json.dumps({"error": "bad body"}))
                return
            ok, msg = reorder(names)
            self._send(200 if ok else 409, json.dumps(
                {"result": msg} if ok else {"error": msg}))
            return
        if self.path.startswith("/api/stop"):
            from urllib.parse import parse_qs, urlparse
            name = parse_qs(urlparse(self.path).query).get("name", [""])[0]
            ok, msg = stop_session(name)
            self._send(200 if ok else 400, json.dumps({"result" if ok else "error": msg}))
            return
        if self.path.startswith("/api/end"):
            from urllib.parse import parse_qs, urlparse
            name = parse_qs(urlparse(self.path).query).get("name", [""])[0]
            ok, msg = end_session(name)
            self._send(200 if ok else 400, json.dumps({"result" if ok else "error": msg}))
            return
        if self.path.startswith("/api/harnesses"):
            # A harness switched on or off for new sessions (the cog).
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            ok, said = harness_set((q.get("name") or [""])[0], (q.get("on") or ["0"])[0] == "1")
            self._send(200 if ok else 400, json.dumps({"result": said, "harnesses": harness_list()} if ok else {"error": said}))
            return
        if self.path.startswith("/api/manage/restart"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            ok, said = manage_restart((q.get("agent") or [""])[0], (q.get("scope") or ["behind"])[0])
            self._send(200 if ok else 409, json.dumps({"result" if ok else "error": said}))
            return
        if self.path.startswith("/api/rename"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            name, to = (q.get("name") or [""])[0], (q.get("to") or [""])[0]
            # stop=1: the page's second answer, after "it is running" -- stop
            # it, rename it, and bring a Claude card back. Asked first
            # whether the name can be had at all, so nothing is stopped for
            # a name that will be refused.
            was_up = False
            if (q.get("stop") or ["0"])[0] == "1":
                _, err = rename_session(name, to, dry=True)
                if err:
                    self._send(400, json.dumps({"error": err}))
                    return
                ok, said = stop_session(name)
                if not ok:
                    self._send(400, json.dumps({"error": said}))
                    return
                was_up = said == "stopped"
                for _ in range(40):                 # up to ~10 s for it to be down
                    new, err = rename_session(name, to)
                    if "is running" not in err:
                        break
                    time.sleep(0.25)
                if err:
                    err = "it was stopped, but could not be renamed: " + err
            else:
                new, err = rename_session(name, to)
            if err:
                self._send(400, json.dumps({"error": err}))
                return
            shown = new[len("term:"):] if new.startswith("term:") else new + SUFFIX
            result = "renamed to @" + shown
            if was_up and new.startswith("term:"):
                # Not started again: a codex terminal with no conversation
                # pinned begins a new one, and when to do that is yours.
                result = "stopped and " + result + " -- start it when you want it back"
            elif was_up:
                result = "stopped, " + result + ", and started again: " + press(new)
            self._send(200, json.dumps({"result": result, "name": new}))
            return
        if self.path.startswith("/api/fork"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            agent = (q.get("agent") or ["claude"])[0]
            of = (q.get("name") or [""])[0]
            # One fork of a card at a time (docs/async.md, rule 2): a second
            # press while the first was still being made, on the other
            # agent's button, made two.
            with _FORK_LOCK:
                if of in _FORKING:
                    self._send(409, json.dumps({"error": "a fork of this session is already being made"}))
                    return
                _FORKING.add(of)
            try:
                name, err = fork_session(of, agent)
                if err:
                    self._send(400, json.dumps({"error": err}))
                    return
                # Started at once, as a new card from the picker is.
                result = (("codex started" if start_terminal(name[len("term:"):])
                           else "could not start codex")
                          if name.startswith("term:") else press(name))
                self._send(200, json.dumps({"result": result, "name": name}))
            finally:
                with _FORK_LOCK:
                    _FORKING.discard(of)
            return
        if self.path.startswith("/api/restart"):
            from urllib.parse import parse_qs, urlparse
            name = parse_qs(urlparse(self.path).query).get("name", [""])[0]
            if name.startswith("term:"):
                # Restarting a codex terminal is stopping it and starting it
                # again from the same definition. The conversation is in its
                # rollout file, not in the process, so nothing is lost that
                # "codex resume" would not pick back up.
                t = name[len("term:"):]
                if not t or not all(c.isalnum() or c in "-_" for c in t):
                    self._send(400, json.dumps({"error": "bad name"}))
                    return
                sock = Path.home() / ".dtach" / t
                # The program first, while it still has a terminal to be
                # told on, then the master, then whatever clients are
                # attached. The other order leaves the program orphaned.
                master, kids = dtach_tree(sock)
                for pid in reversed(kids):
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except OSError:
                        pass
                for _ in range(20):          # let it flush and go
                    if not any(Path("/proc/%d" % p).exists() for p in kids):
                        break
                    time.sleep(0.1)
                for pid in master:
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except OSError:
                        pass
                # Anchored: unanchored, "dtach -A ~/.dtach/fo" also matched
                # the master of ~/.dtach/foo.
                subprocess.run(["pkill", "-f", "^dtach -A %s( |$)"
                                % _re.escape(str(sock))], capture_output=True)
                time.sleep(1)
                try:
                    sock.unlink()
                except OSError:
                    pass
                ok = start_terminal(t)
                self._send(200 if ok else 400, json.dumps(
                    {"result": "restarted"} if ok else {"error": "could not start " + t}))
                return
            if name not in FOLDERS:
                self._send(400, json.dumps({"error": "unknown session"}))
                return
            self._send(200, json.dumps({"result": restart(name)}))
            return
        if self.path.startswith("/api/screen"):
            # A page reporting what its own terminal is showing. Kept in
            # memory, never on disk: it describes a moment, not a fact.
            from urllib.parse import parse_qs, urlparse
            name = parse_qs(urlparse(self.path).query).get("name", [""])[0]
            if not name or not all(c.isalnum() or c in "-_" for c in name):
                self._send(400, json.dumps({"error": "bad name"}))
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = _jobj(self.rfile.read(min(n, 8192)) or b"{}")
                if body is None:
                    raise ValueError
            except (ValueError, OSError):
                self._send(400, json.dumps({"error": "bad body"}))
                return
            if len(SCREEN_SAYS) > 1000 and name not in SCREEN_SAYS:
                self._send(400, json.dumps({"error": "too many screens"}))
                return
            SCREEN_SAYS[name] = {"t": time.time(),
                                 "asking": bool(body.get("asking")),
                                 "text": str(body.get("text") or "")[:200]}
            self._send(200, json.dumps({"result": "noted"}))
            return
        if self.path.startswith("/api/paste"):
            # An image from the clipboard or the phone's camera roll. xterm
            # pastes text and nothing else -- its paste handler reads
            # text/plain and stops -- so an image dropped on a browser
            # terminal has never gone anywhere. It is saved here instead and
            # its path typed into the session, which is the form the agent
            # can actually act on: it reads the file itself.
            from urllib.parse import parse_qs, urlparse
            name = parse_qs(urlparse(self.path).query).get("name", [""])[0]
            if not name or not all(c.isalnum() or c in "-_" for c in name):
                self._send(400, json.dumps({"error": "bad name"}))
                return
            # Any file, not only a picture: a review, a log, a PDF is read by
            # the agent from its path just the same. A picture's extension
            # comes from its type; anything else's from its name, letters and
            # digits only, since it becomes part of a path typed into a
            # prompt.
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            want = (parse_qs(urlparse(self.path).query).get("ext") or [""])[0].lower()
            ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
                   "image/webp": ".webp"}.get(ctype) or (
                       "." + want if _re.fullmatch(r"[a-z0-9]{1,8}", want) else ".bin")
            # The page's name, resolved as a message's is. is_dtach() was asked
            # here, which wants a card's folder name, and every upload from the
            # message box was refused as "unknown session".
            kind, card, transport, err = say_target(name)
            if err:
                self._send(400, json.dumps({"error": err}))
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n <= 0:
                self._send(400, json.dumps({"error": "empty file"}))
                return
            if n > PASTE_MAX:
                self._send(413, json.dumps({"error": "too large to attach: %s, the limit is %s"
                                            % (_size_of(n), _size_of(PASTE_MAX))}))
                return
            # Straight to disk, a chunk at a time: gathering it in memory by
            # concatenation copied the whole file again for every 64 KB.
            got = 0
            try:
                pdir = paste_dir_for(kind, card)
                pdir.mkdir(mode=0o700, parents=True, exist_ok=True)
                f = pdir / (time.strftime("%Y%m%d-%H%M%S") + "-"
                            + _uuid.uuid4().hex[:6] + ext)
                fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as out:
                    while got < n:
                        chunk = self.rfile.read(min(n - got, 1 << 20))
                        if not chunk:
                            break
                        out.write(chunk)
                        got += len(chunk)
                if got < n:
                    f.unlink(missing_ok=True)
                    self._send(400, json.dumps({"error": "the upload was cut off (%s of %s)"
                                                % (_size_of(got), _size_of(n))}))
                    return
            except OSError as e:
                self._send(500, json.dumps({"error": str(e)}))
                return
            # type=0: store it and say where, for the history view's message
            # box, which sends the path with the message rather than leaving
            # it alone in the composer.
            if (parse_qs(urlparse(self.path).query).get("type") or ["1"])[0] != "0":
                # A space after it, so whatever you type next is a separate word.
                paste_into(name, card, transport, str(f) + " ")
            self._send(200, json.dumps({"path": str(f), "bytes": got}))
            return
        if self.path.startswith("/api/answer"):
            # A button in the web view answering codex's approval prompt:
            # the key the prompt takes, and nothing else -- and only while
            # the prompt is still there, re-checked now, so a stale tap
            # cannot put a "y" into the composer.
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            name = (q.get("name") or [""])[0]
            choice = (q.get("choice") or [""])[0]
            if not name or not all(c.isalnum() or c in "-_" for c in name) \
               or choice not in ANSWER_KEYS:
                self._send(400, json.dumps({"error": "bad request"}))
                return
            kind, card, transport, err = say_target(name)
            if err:
                self._send(400, json.dumps({"error": err}))
                return
            if kind != "codex":
                self._send(400, json.dumps({"error": "answer this one in the terminal"}))
                return
            a = session_ask(name)
            if a.get("state") != "waiting":
                self._send(409, json.dumps({"error": "@%s is not asking anything now" % name}))
                return
            _dtach_push_path(Path.home() / ".dtach" / name, ANSWER_KEYS[choice], newline=False)
            self._send(200, json.dumps({"result": "answered " + choice}))
            return
        if self.path.startswith("/api/interrupt"):
            # Stops the turn a codex session is working on: Escape, as in
            # its terminal. The goal line's pause for a session in
            # persistent mode (docs/goals.md), which has no other.
            #
            # Only while it is working, re-checked now. On a question an
            # Escape is the answer "no"; in an idle composer it throws away
            # whatever is typed there.
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            name = (q.get("name") or [""])[0]
            if not name or not all(c.isalnum() or c in "-_" for c in name):
                self._send(400, json.dumps({"error": "bad name"}))
                return
            kind, card, transport, err = say_target(name)
            if err:
                self._send(400, json.dumps({"error": err}))
                return
            if kind != "codex":
                self._send(400, json.dumps({"error": "stop this one in the terminal"}))
                return
            if say_waiting(kind, card):
                self._send(409, json.dumps({"error":
                    "@%s is waiting on a question in the terminal: answer it there" % name}))
                return
            if session_ask(name).get("state") != "working":
                self._send(409, json.dumps({"error": "@%s is not working on anything now" % name}))
                return
            no = panel_refusal(name, 0)
            if no:
                self._send(409, json.dumps({"error": no}))
                return
            _dtach_push_path(Path.home() / ".dtach" / name, "\x1b", newline=False)
            self._send(200, json.dumps({"result": "stopped"}))
            return
        if self.path.startswith("/api/say"):
            # A message from the history view's box: text, and the paths of
            # pictures already stored by /api/paste?type=0.
            from urllib.parse import parse_qs, urlparse
            name = parse_qs(urlparse(self.path).query).get("name", [""])[0]
            if not name or not all(c.isalnum() or c in "-_" for c in name):
                self._send(400, json.dumps({"error": "bad name"}))
                return
            try:
                n = int(self.headers.get("Content-Length", 0))
                body = _jobj(self.rfile.read(n) or b"{}") or {}
                text = body.get("text", "")
                images = body.get("images") or []
                if not isinstance(text, str) or not isinstance(images, list):
                    raise ValueError
            except (ValueError, OSError):
                self._send(400, json.dumps({"error": "bad body"}))
                return
            text = _clean_say(text)
            if len(text) > SAY_MAX:
                self._send(413, json.dumps({"error": "longer than %d characters" % SAY_MAX}))
                return
            kind, card, transport, err = say_target(name)
            if err:
                self._send(400, json.dumps({"error": err}))
                return
            # A message one session proposed for another, sent by its owner
            # with the button beside it (docs/tell.md): it goes as any message
            # from the box does, through everything below, and arrives marked
            # as a forward is -- so the session reads whose words they are,
            # and owes its answer there.
            frm = parse_qs(urlparse(self.path).query).get("from", [""])[0]
            sender = ""
            if frm:
                if not all(c.isalnum() or c in "-_" for c in frm) or frm == name:
                    self._send(400, json.dumps({"error": "a session's message goes to another session"}))
                    return
                src, serr = ccmsg.resolve(frm)
                if not src:
                    self._send(400, json.dumps({"error": "from: " + serr}))
                    return
                if not text:
                    self._send(400, json.dumps({"error": "empty"}))
                    return
                sender = src[1]
                text = ccmsg.FORWARD_MARK + "%s] %s" % (sender, text)
            # Only files this server stored -- in the session's own upload
            # folder, or the old shared one: anything else is a path into the
            # agent's prompt that nobody chose.
            paths = []
            pdirs = {PASTE_DIR.resolve(), paste_dir_for(kind, card).resolve()}
            for p in images:
                try:
                    q = Path(str(p)).resolve()
                except (OSError, ValueError, RuntimeError):
                    q = None
                if not q or q.parent not in pdirs or not q.is_file():
                    self._send(400, json.dumps({"error": "not a stored attachment"}))
                    return
                paths.append(str(q))
            msg = " ".join(paths + ([text] if text else []))
            if not msg:
                self._send(400, json.dumps({"error": "empty"}))
                return
            if say_waiting(kind, card):
                self._send(409, json.dumps({"error":
                    "@%s is waiting on a question in the terminal: answer it "
                    "there first, then send" % name}))
                return
            # A codex split screen: the message goes to the thread whose page
            # sent it, or nowhere.
            if kind == "codex":
                try:
                    side = max(0, int((parse_qs(urlparse(self.path).query).get("side") or ["0"])[0]))
                except ValueError:
                    side = 0
                no = panel_refusal(name, side)
                if no:
                    self._send(409, json.dumps({"error": no}))
                    return
            say_into(name, card, transport, msg, kind)
            said_log(name, text, paths)
            if sender:
                _reply_set(name, sender)      # one answer owed back, as after a forward
            self._send(200, json.dumps({"result": "sent"}))
            return
        if self.path.startswith("/api/type"):
            # Types one line into a tmux session and presses Enter. Note this
            # makes /logs no longer read-only: watching a run can now disturb
            # it, which the page says out loud rather than leaving to be
            # discovered.
            #
            # Scoped to sessions tmux actually reports, NOT to FOLDERS: the
            # point is to reach panes that config.json never listed. Validated
            # against the live list so an arbitrary string cannot become a
            # send-keys target.
            from urllib.parse import parse_qs, urlparse
            name = parse_qs(urlparse(self.path).query).get("name", [""])[0]
            if not any(x["name"] == name for x in tmux_sessions()):
                self._send(400, json.dumps({"error": "unknown session"}))
                return
            try:
                n = int(self.headers.get("Content-Length", 0))
                text = (_jobj(self.rfile.read(n) or b"{}") or {}).get("text", "")
                if not isinstance(text, str):
                    raise ValueError
            except (ValueError, OSError):
                self._send(400, json.dumps({"error": "bad body"}))
                return
            text = text.replace("\r", "").replace("\n", " ").strip()
            if not text:
                self._send(400, json.dumps({"error": "empty"}))
                return
            type_into(name, text)
            self._send(200, json.dumps({"result": "sent"}))
            return
        if self.path.startswith("/api/draft/take"):
            from urllib.parse import parse_qs, urlparse
            n = (parse_qs(urlparse(self.path).query).get("name") or [""])[0]
            if not n or not all(c.isalnum() or c in "-_" for c in n):
                self._send(400, json.dumps({"error": "bad name"}))
                return
            self._send(200, json.dumps({"draft": draft_take(n)}))
            return
        if self.path.startswith("/api/slot/"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            what = urlparse(self.path).path[len("/api/slot/"):]
            g = lambda k: (q.get(k) or [""])[0]
            if what == "dump":
                # Name it after the target when a person did not say: a slot
                # called "@app2" is the easiest thing to hold in your head,
                # and any other name still works for a bot that was given one.
                slot = g("slot") or (("@" + g("to").lstrip("@")) if g("to") else "out")
                rec, msg = slot_dump(g("from"), slot, g("to"))
                self._send(200 if rec else 400,
                           json.dumps({"result": msg, "slot": rec and rec["id"]}
                                      if rec else {"error": msg}))
            elif what == "send":
                ok, msg = slot_send(g("id"))
                self._send(200 if ok else 400,
                           json.dumps({"result" if ok else "error": msg}))
            elif what == "draft":
                ok, msg = slot_draft(g("id"))
                self._send(200 if ok else 400,
                           json.dumps({"result" if ok else "error": msg}))
            elif what == "drop":
                self._send(200, json.dumps({"result": "dropped"
                                            if slot_drop(g("id")) else "gone"}))
            elif what == "bind":
                slot = g("slot") or (("@" + g("to").lstrip("@")) if g("to") else "out")
                ok, msg = slot_bind(g("from"), slot, g("to"))
                self._send(200 if ok else 400,
                           json.dumps({"result" if ok else "error": msg}))
            elif what == "auto":
                on = slot_auto(g("from"), g("to"), g("on") == "1")
                self._send(200, json.dumps({"result": "auto" if on else "manual"}))
            else:
                self._send(404, json.dumps({"error": "no such slot action"}))
            return
        if self.path.startswith("/api/handover"):
            # roost does the whole thing: reads @from's last answer out of its
            # transcript and types it into @to. Neither session has to
            # cooperate, and the source does not have to be asked to repeat
            # what it just said.
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            src = (q.get("from") or [""])[0]
            dst = (q.get("to") or [""])[0]
            dry = (q.get("dry") or ["0"])[0] == "1"
            if not src or not dst:
                self._send(400, json.dumps({"error": "need from= and to="}))
                return
            ok, detail = ccmsg.forward(dst, src, dry)
            self._send(200 if ok else 400,
                       json.dumps({"result" if ok else "error": detail}))
            return
        if self.path.startswith("/api/msg"):
            # One address space for both kinds of agent. The routing and the
            # two write paths live in ccmsg, so the same thing works from a
            # shell when this server is not running -- which is the point:
            # an agent should not need the dashboard to reach another agent.
            from urllib.parse import parse_qs, urlparse
            to = parse_qs(urlparse(self.path).query).get("to", [""])[0]
            try:
                n = int(self.headers.get("Content-Length", 0))
                text = (_jobj(self.rfile.read(n) or b"{}") or {}).get("text", "")
                if not isinstance(text, str):
                    raise ValueError
            except (ValueError, OSError):
                self._send(400, json.dumps({"error": "bad body"}))
                return
            ok, detail = ccmsg.send(to, text)
            self._send(200 if ok else 400,
                       json.dumps({"result" if ok else "error": detail}))
            return
        if self.path.startswith("/api/term-claim"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            n, cid = q.get("name", [""])[0], q.get("cid", [""])[0]
            if not n or not cid:
                self._send(400, json.dumps({"error": "name and cid"}))
                return
            if not all(c.isalnum() or c in "-_" for c in n) or len(cid) > 100 \
               or len(TERM_READER) > 1000 and n not in TERM_READER:
                self._send(400, json.dumps({"error": "bad name"}))
                return
            self._send(200, json.dumps({"cid": claim_term(n, cid)}))
            return
        if self.path.startswith("/api/press"):
            name = ""
            if "name=" in self.path:
                from urllib.parse import parse_qs, urlparse, unquote
                name = parse_qs(urlparse(self.path).query).get("name", [""])[0]
            if name.startswith("term:"):
                # A codex terminal: its .cmd is the whole definition, so
                # starting it is starting the session.
                t = name[len("term:"):]
                if not all(c.isalnum() or c in "-_" for c in t):
                    self._send(400, json.dumps({"error": "bad name"}))
                    return
                live = (Path.home() / ".dtach" / t).is_socket()
                ok = start_terminal(t)
                self._send(200 if ok else 400, json.dumps(
                    {"result": "already running" if live else "started"} if ok
                    else {"error": "no definition for " + t}))
                return
            if name not in FOLDERS:
                self._send(400, json.dumps({"error": "unknown session"}))
                return
            self._send(200, json.dumps({"result": press(name)}))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def log_message(self, fmt, *args):
        pass  # keep the tmux pane quiet


def decline_loop():
    """The only clock this server has that does not need a browser.

    A question that arrives while nobody is watching is exactly the one worth
    answering, so this cannot wait for a page to poll."""
    while True:
        time.sleep(20)
        if not AUTO_DECLINE:
            continue
        try:
            with _Bg("decline"):
                for n, p in list(FOLDERS.items()):
                    note = try_decline(n, p)
                    if note:
                        print("guard %s: %s" % (n, note))
        except Exception as e:               # a watchdog must not die quietly
            print("guard loop: %s: %s" % (type(e).__name__, e))


if __name__ == "__main__":
    import socket as _socket
    import socketserver as _ss

    class UnixHTTPServer(_ss.ThreadingMixIn, _ss.UnixStreamServer):
        daemon_threads = True
        request_queue_size = 64     # a burst must not turn serve away

        def get_request(self):
            conn, _ = self.socket.accept()
            return conn, ("local", 0)     # handlers expect (host, port)

    # A socket left by a previous run is removed only if nothing answers on
    # it; a live one means another server is already up.
    import stat as _stat
    # The socket's directory must be ours alone: in a shared directory
    # another account could put its own listener where tailscaled looks.
    SOCK.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for d in (SOCK.parent, TTYD_SOCK.parent):
        st = os.stat(d)
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            sys.stderr.write(f"{d} must be owned by this user and mode 0700\n")
            sys.exit(3)
    try:
        st = os.lstat(SOCK)
    except FileNotFoundError:
        st = None
    if st is not None:
        if not _stat.S_ISSOCK(st.st_mode):
            sys.stderr.write(f"{SOCK} exists and is not a socket\n")
            sys.exit(3)
        probe = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        probe.settimeout(2)
        try:
            probe.connect(str(SOCK))
            sys.stderr.write(f"{SOCK} is already being served\n")
            sys.exit(3)
        except (ConnectionRefusedError, FileNotFoundError):
            SOCK.unlink()
        except OSError as e:
            sys.stderr.write(f"{SOCK}: {e}\n")
            sys.exit(3)
        finally:
            probe.close()
    if AUTO_DECLINE:
        _thr.Thread(target=decline_loop, daemon=True).start()
        print("auto-decline is on: roost will refuse commands its policy "
              "denies, and will never approve anything")
    # How long a thread that wants the interpreter waits before the one that
    # has it is made to give it up: a tenth of Python's 5 ms. Most of what a
    # request does here is small reads -- a directory, a file's size, a
    # process's status -- and after each one its thread has to take the
    # interpreter back. Beside one thread that is computing, each take waited
    # the full 5 ms: a listing of sessions that is a fifth of a second alone
    # took over ninety, and the minute after a restart, when every page asks
    # at once, was spent like that. At 0.5 ms the same listing took 21 s
    # (tmp/ro/convoy.sh); with fewer reads as well, under one. The cost is a
    # little more switching for the thread that is computing.
    sys.setswitchinterval(0.0005)
    srv = UnixHTTPServer(str(SOCK), Handler)
    os.chmod(SOCK, 0o600)
    replay_load()
    _thr.Thread(target=_replay_saver, daemon=True).start()
    _thr.Thread(target=_running_saver, daemon=True).start()
    _thr.Thread(target=_warm_transcripts, daemon=True).start()
    _thr.Thread(target=_wait_watch, daemon=True).start()
    _thr.Thread(target=_health_loop, daemon=True).start()
    _thr.Thread(target=_conv_saver, daemon=True).start()

    def _on_term(signum, frame):
        # Stopped on purpose: a start with no such line before it was a crash.
        health_write({"t": int(time.time()), "stop": os.getpid()})
        try:
            conv_save_all(wait=0.3)   # what the next server starts from
        except Exception:
            pass
        replay_save()                 # what a phone reconnects to next
        # A wait still open is counted to now, marked cut: the next server
        # starts its own count, and the time already spent is not lost.
        _waited_write([{"name": p, "kind": w["kind"], "start": round(w["start"], 1),
                        "end": round(time.time(), 1), "secs": round(time.time() - w["start"], 1),
                        "what": (w["what"] or "")[:200], "cut": True}
                       for p, w in list(_WAITING.items())])
        sys.exit(0)
    signal.signal(signal.SIGTERM, _on_term)
    print(f"roost serving on unix:{SOCK} (sessions: {', '.join(FOLDERS)})")
    srv.serve_forever()

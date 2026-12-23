"""Renaming a card on a machine whose cards carry a display suffix.

The live machine shows every Claude card with a "2" after its name, and the
name a session exports, its definition file and its page all carry it. A
fork beside the codex terminal zeta-cx came out as zeta-cxcc (shown
zeta-cxcc2); renamed to zeta-cc it must be zeta-cc2 everywhere roost keeps
something under a name -- and a card whose name merely starts the same must
not be touched. tests/test.sh covers the route on a machine with no suffix.
Run: python3 tests/rename_unit.py
"""
import importlib.util
import json
import os
import sys
import tempfile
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


home = Path(tempfile.mkdtemp(prefix="roost-rename-")).resolve()
os.environ["HOME"] = str(home)
src = home / "src"
(src / "zeta").mkdir(parents=True)
for d in (".dtach", ".roost/replay"):
    (home / d).mkdir(parents=True)
m.SRC, m.SUFFIX = src, "2"
m.CONFIG = home / "config.json"
cfg = {"allow_logins": ["t@x"], "display_suffix": "2",
       "folders": [{"path": "zeta", "name": "zeta-cxcc"}, {"path": "zeta", "name": "zeta-cxcc-old"}, "other"],
       "card_order": ["term:zeta-cx", "zeta-cxcc", "zeta-cxcc-old", "other"], "favorites": ["zeta-cxcc"]}
(src / "other").mkdir()
m.CONFIG.write_text(json.dumps(cfg))
m.FOLDERS.clear()
m.FOLDERS.update(m._folders(cfg["folders"]))
SID = "11111111-2222-3333-4444-555555555555"
dt = home / ".dtach"
(dt / "zeta-cxcc2.cmd").write_text("export ROOST_NAME=zeta-cxcc2; cd %s && claude --resume %s\n" % (src / "zeta", SID))
(dt / "zeta-cxcc-old2.cmd").write_text("export ROOST_NAME=zeta-cxcc-old2; cd %s && claude --continue\n" % (src / "zeta"))
(dt / "zeta-cx.cmd").write_text("export ROOST_NAME=zeta-cx; cd %s && codex\n" % (src / "zeta"))
m.REPLAY_DIR = home / ".roost" / "replay"
(m.REPLAY_DIR / "zeta-cxcc2.bin").write_bytes(b"saved output")
m._REPLAY["zeta-cxcc2"] = [[b"frame"], 5]
m.SLOTS_FILE = home / ".roost" / "slots.json"
m.DRAFTS_FILE = home / ".roost" / "drafts.json"
m.SLOTS_FILE.write_text(json.dumps({
    "slots": [{"id": "1", "from": "zeta-cxcc2", "to": "zeta-cx", "text": "a", "sent": False},
              {"id": "2", "from": "zeta-cx", "to": "zeta-cxcc2", "text": "b", "sent": False},
              {"id": "3", "from": "zeta-cxcc-old2", "to": "zeta-cx", "text": "c", "sent": False}],
    "defs": [{"owner": "zeta-cxcc2", "name": "review", "to": "zeta-cx"}],
    "auto": {"zeta-cxcc2>zeta-cx": True}, "reply": {"zeta-cx": {"to": "zeta-cxcc2", "ts": 1}}}))
m.DRAFTS_FILE.write_text(json.dumps({"zeta-cxcc2": {"text": "a draft", "from": "zeta-cx", "t": 1}}))
running = set()
m.is_dtach = lambda n: n in running
m.state_of = lambda n: "claude" if n in running else "dead"
m.dtach_tree = lambda sock: (None, [])
m.term_entries = lambda: [{"name": "term:" + f.stem} for f in sorted(dt.glob("*.cmd"))
                          if "codex" in f.read_text()]
rename = getattr(m, "rename_session", lambda n, t: ("", "no rename"))

print("while it runs")
running.add("zeta-cxcc")
new, err = rename("zeta-cxcc", "zeta-cc")
check("a running session is not renamed, and is told to stop first", (new, "stop it first" in err, "@zeta-cxcc2" in err), ("", True, True))
check("and nothing moved", ((dt / "zeta-cxcc2.cmd").exists(), (dt / "zeta-cc2.cmd").exists()), (True, False))
running.clear()

print("stopped")
check("the card is renamed", rename("zeta-cxcc", "zeta-cc"), ("zeta-cc", ""))
now = json.loads(m.CONFIG.read_text())
check("in the config, on the same folder", now["folders"][0], {"path": "zeta", "name": "zeta-cc"})
check("in the same place in the order, and still pinned",
      (now["card_order"], now["favorites"]), (["term:zeta-cx", "zeta-cc", "zeta-cxcc-old", "other"], ["zeta-cc"]))
check("the running server knows it by the new name only", ("zeta-cc" in m.FOLDERS, "zeta-cxcc" in m.FOLDERS), (True, False))
cmd = (dt / "zeta-cc2.cmd").read_text() if (dt / "zeta-cc2.cmd").exists() else ""
check("its definition is under the new name with the suffix, and the old one is gone",
      (bool(cmd), (dt / "zeta-cxcc2.cmd").exists()), (True, False))
check("exporting the new name, suffix and all", "export ROOST_NAME=zeta-cc2;" in cmd)
check("on the conversation it had, in the folder it had", ("--resume " + SID) in cmd and ("cd %s " % (src / "zeta")) in cmd)
check("private", oct((dt / "zeta-cc2.cmd").stat().st_mode & 0o777), "0o600")
check("a card whose name only starts the same is untouched",
      ((dt / "zeta-cxcc-old2.cmd").read_text().split(";")[0], now["folders"][1]),
      ("export ROOST_NAME=zeta-cxcc-old2", {"path": "zeta", "name": "zeta-cxcc-old"}))

print("what roost keeps under the name")
check("the terminal's saved output", ((m.REPLAY_DIR / "zeta-cc2.bin").read_bytes(), (m.REPLAY_DIR / "zeta-cxcc2.bin").exists(),
                                      "zeta-cc2" in m._REPLAY, "zeta-cxcc2" in m._REPLAY), (b"saved output", False, True, False))
s = json.loads(m.SLOTS_FILE.read_text())
check("forwards held from it and for it", [(x["from"], x["to"]) for x in s["slots"]],
      [("zeta-cc2", "zeta-cx"), ("zeta-cx", "zeta-cc2"), ("zeta-cxcc-old2", "zeta-cx")])
check("its named slot, its automatic route, the reply owed to it",
      (s["defs"][0]["owner"], s["auto"], s["reply"]["zeta-cx"]["to"]), ("zeta-cc2", {"zeta-cc2>zeta-cx": True}, "zeta-cc2"))
check("a draft waiting in its message box", list(json.loads(m.DRAFTS_FILE.read_text())), ["zeta-cc2"])

print("what is refused")
check("a name another card has", rename("zeta-cc", "other"), ("", "there is already a card called other"))
check("a name a codex terminal has", rename("zeta-cc", "zeta-cx"), ("", "there is already a card called zeta-cx"))
(dt / "ghost2.cmd").write_text("export ROOST_NAME=ghost2; cd /tmp && claude\n")
check("a name whose definition file is already there", rename("zeta-cc", "ghost")[1], "there is already a card called ghost")
for bad in ("", "a b", "../x", "x" * 41, "a;b", "a/b"):
    if rename("zeta-cc", bad)[1] != "a name may hold letters, digits, - and _ only":
        check("a name that is not a name: %r" % bad, rename("zeta-cc", bad), ("", "a name may hold letters, digits, - and _ only"))
        break
else:
    check("a name that is not letters, digits, - and _, or is too long", True)
check("its own name", rename("zeta-cc", "zeta-cc"), ("", "that is its name already"))
check("a card that is not there", rename("nosuch", "x"), ("", "unknown session"))

print("a codex terminal")
check("is renamed too", rename("term:zeta-cx", "zeta-codex"), ("term:zeta-codex", ""))
check("its definition under the new name, with no suffix, exporting it",
      ((dt / "zeta-codex.cmd").read_text().split(";")[0], (dt / "zeta-cx.cmd").exists()), ("export ROOST_NAME=zeta-codex", False))
check("and its place in the order", json.loads(m.CONFIG.read_text())["card_order"][0], "term:zeta-codex")
check("forwards follow it", [(x["from"], x["to"]) for x in json.loads(m.SLOTS_FILE.read_text())["slots"]][:2],
      [("zeta-cc2", "zeta-codex"), ("zeta-codex", "zeta-cc2")])

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)

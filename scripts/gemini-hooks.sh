#!/usr/bin/env bash
# Gemini CLI's hooks for roost, in ~/.gemini/settings.json: the sensor
# (roost-watch) on a turn's start and end, each tool call and its question,
# so a Gemini card says what its session is doing and shows its own
# conversation; and the guard (roost-guard) before its shell tool.
#
#   bash scripts/gemini-hooks.sh            show what would change, change nothing
#   bash scripts/gemini-hooks.sh install    add them (the file as it was is kept beside it)
#   bash scripts/gemini-hooks.sh remove     take roost's out, leaving every other hook
#
# Only entries whose command is one of roost's two programs are ever added
# or removed; whatever else the file holds is kept as it is. The file is its
# owner's, which is why this is run by hand and not by roost.
cd "$(dirname "$0")/.." || exit 1
exec python3 - "${1:-show}" "$PWD" <<'EOF'
import json, os, shutil, sys, time
from pathlib import Path

mode, repo = sys.argv[1], Path(sys.argv[2])
f = Path.home() / ".gemini" / "settings.json"
watch, guard = str(repo / "src" / "roost-watch"), str(repo / "src" / "roost-guard") + " --exit2"
want = {"SessionStart": [(None, watch)], "BeforeAgent": [(None, watch)], "AfterAgent": [(None, watch)],
        "BeforeTool": [(".*", watch), ("run_shell_command", guard)], "AfterTool": [(".*", watch)],
        "Notification": [(None, watch)]}
try:
    cfg = json.loads(f.read_text()) if f.exists() else {}
except ValueError as e:
    sys.exit("%s is not JSON (%s): left alone" % (f, e))
if not isinstance(cfg, dict) or not isinstance(cfg.get("hooks", {}), dict):
    sys.exit("%s does not have the shape expected: left alone" % f)
before = json.dumps(cfg, sort_keys=True)
hooks = cfg.setdefault("hooks", {})
ours = lambda h: isinstance(h, dict) and str(h.get("command", "")).split(" ")[0].rsplit("/", 1)[-1] in ("roost-watch", "roost-guard")
for ev in list(hooks):                       # roost's out first, so a second run adds nothing twice
    if not isinstance(hooks[ev], list):
        continue
    kept = []
    for g in hooks[ev]:
        if isinstance(g, dict) and isinstance(g.get("hooks"), list):
            g = dict(g, hooks=[h for h in g["hooks"] if not ours(h)])
            if not g["hooks"]:
                continue
        kept.append(g)
    hooks[ev] = kept
    if not kept:
        del hooks[ev]
if mode != "remove":
    for ev, entries in want.items():
        for matcher, cmd in entries:
            g = {"hooks": [{"type": "command", "command": cmd}]}
            if matcher:
                g = dict(matcher=matcher, **g)
            hooks.setdefault(ev, []).append(g)
if not hooks:
    del cfg["hooks"]
after = json.dumps(cfg, sort_keys=True)
print("%s: %s" % (f, "no change" if before == after else "would change" if mode == "show" else "changed"))
for ev in sorted(set(want) | set(cfg.get("hooks", {}))):
    for g in cfg.get("hooks", {}).get(ev, []):
        for h in g.get("hooks", []):
            print("  %-13s %-18s %s" % (ev, g.get("matcher") or "", str(h.get("command", "")).replace(str(Path.home()), "~")))
if mode in ("install", "remove") and before != after:
    f.parent.mkdir(mode=0o700, exist_ok=True)
    if f.exists():
        shutil.copy2(f, str(f) + ".before-roost-%s" % time.strftime("%Y%m%d-%H%M%S"))
    tmp = str(f) + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(json.dumps(cfg, indent=2) + "\n")
    os.replace(tmp, f)
EOF

#!/usr/bin/env bash
# Screenshots of the disposable roost, for a visual check of UI work.
# Always run as `bash tests/shots.sh`; images land in tmp/shots/.
cd "$(dirname "$0")/.." || exit 1
# Simulators as arguments: [desktop|phone] [lan|low|high|airplane] [drop-seconds]
[ -n "${1:-}" ] && export DEVICE="$1"
[ -n "${2:-}" ] && export NET="$2"
[ -n "${3:-}" ] && export NET_DROP="$3"
T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}   # short: unix socket paths are capped
mkdir -p "$T"; chmod 700 "$T"
S=$T/inst
SOCK=$T/rt.sock
# Its own: it shared the touch harness's port, and a run of this one just
# before tests/all.sh left the touch runs unable to bind.
PORT=27958
OUT="$PWD/tmp/shots"
PW=$(ls -d "$HOME"/.npm/_npx/*/node_modules/playwright 2>/dev/null | head -1)
if [ -z "$PW" ]; then echo "no local playwright"; exit 0; fi

rm -rf "$S" "$OUT"
mkdir -p "$S/app" "$S/h/src/demo" "$S/h/.dtach" "$OUT"
chmod 700 "$S" "$S/h/.dtach"
cp -r src/server.py src/ccmsg src/roost-guard src/roost-watch scripts/attach.sh vendor config.example.json "$S/app/"
cat > "$S/app/config.json" <<JSON
{ "allow_logins": ["t@x"], "folders": ["roost", "notes"], "src_dir": "$S/h/src",
  "socket": "$SOCK", "ttyd_socket": "$S/h/.dtach/t.sock",
  "repo_sources": [{"org": "acme"}, {"user": "me"}] }
JSON
bash tests/fakegh.sh "$S"
printf '{\n  "name": "roost",\n  "ports": [8444, 7690],\n  "live": true\n}\n' > "$S/h/src/demo/d.json"
cat > "$S/h/src/demo/nested.json" <<'JSON'
{
  "_what": "records keyed by name, which is the shape that used to render as a count",
  "root": "/srv",
  "areas": {
    "cache":  {"path": "a/cache",  "kind": "blob",    "size": "269M",
               "writer": "one", "indexed_by": "idx",
               "_note": "a long note that only this record carries, which as a column would be empty on every other row and squeeze the ones that mean something"},
    "inbox":  {"path": "a/inbox",  "kind": "dropbox", "size": "empty",
               "writers": ["one", "two"], "indexed_by": "idx"},
    "docs":   {"path": "a/docs",   "kind": "git",     "size": "1M",
               "writer": "two", "indexed_by": "idx"},
    "runs":   {"path": "a/runs",   "kind": "blob",    "size": "22G",
               "writer": "two", "indexed_by": "idx"}
  },
  "flat": {"one": 1, "two": 2, "three": 3}
}
JSON
cat > "$S/h/src/demo/p.lean" <<'LEAN'
-- a small Lean 4 file
import Mathlib.Data.Nat.Basic

/- a block comment,
   which Lean lets you nest -/
namespace Demo

theorem add_zero (n : Nat) : n + 0 = n := by
  simp

def double (n : Nat) : Nat := 2 * n

end Demo
LEAN

mkdir -p "$S/bin" "$S/tmux" "$S/h/src/roost" "$S/h/src/work/analysis" "$S/h/src/notes"
chmod 700 "$S/tmux"
ln -sf "$HOME/.local/bin/dtach" "$S/bin/dtach"
# Stub agents: a disposable instance never runs the real ones.
for a in claude codex; do
  printf '#!/bin/sh\n[ "$1" = --version ] && { echo "9.9.9 (stub %s)"; exit 0; }\necho "stub %s ready"\nexec sleep 3600\n' "$a" "$a" > "$S/bin/$a"
  chmod +x "$S/bin/$a"
done
git -C "$S/h/src/roost" init -q
git -C "$S/h/src/work/analysis" init -q
git -C "$S/h/src/notes" init -q
printf 'export ROOST_NAME=analysis; cd %s && codex' "$S/h/src/work/analysis" > "$S/h/.dtach/analysis.cmd"
python3 tests/fixture_tables.py "$S/h" "$S/h/src/demo" "$S/h/src/work/analysis"
# A real document to look at, if one was put there (tmp/ is not tracked).
[ -f tmp/real-table.md ] && cp tmp/real-table.md "$S/h/src/demo/real.md"
( cd "$S/app" && PATH="$S/bin:/usr/bin:/bin" TMUX_TMPDIR="$S/tmux" HOME="$S/h" nohup python3 server.py > "$S/srv.log" 2>&1 & )
sleep 2
python3 tests/fwd.py "$SOCK" "$PORT" > "$S/fwd.log" 2>&1 &
FWD=$!
sleep 1
PW_PATH="$PW" BASE="http://127.0.0.1:$PORT" DEMO="$S/h/src/demo" OUT="$OUT" node tests/shots.js
kill "$FWD" 2>/dev/null
TMUX_TMPDIR="$S/tmux" tmux kill-server 2>/dev/null
for pid in $(pgrep -x -f "python3 server.py"); do
  [ "$(readlink "/proc/$pid/cwd")" = "$S/app" ] && kill "$pid"
done
sleep 1
rm -f "$SOCK"
ls "$OUT"

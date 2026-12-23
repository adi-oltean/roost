#!/usr/bin/env bash
# GitHub, offline, for a disposable instance at $1: a gh on $1/bin that
# answers what its --jq would have printed, bare repositories under $1/gh,
# and a url rewrite in the instance's own ~/.gitconfig so that cloning
# https://github.com/<owner>/<name>.git reaches them. Sources: org acme,
# user me. Run by test.sh and browser.sh.
S=$1
mkdir -p "$S/gh/acme" "$S/gh/me" "$S/bin" "$S/h"
for r in acme/widget acme/site.io me/notes me/dots; do
  git init -q --bare "$S/gh/$r.git"
  git -C "$S/gh" clone -q "$S/gh/$r.git" "$S/gh/w" 2>/dev/null
  git -C "$S/gh/w" -c user.name=t -c user.email=t@x commit -q --allow-empty -m init
  git -C "$S/gh/w" push -q origin HEAD 2>/dev/null
  rm -rf "$S/gh/w"
done
printf '[url "file://%s/gh/"]\n\tinsteadOf = https://github.com/\n' "$S" >> "$S/h/.gitconfig"
cat > "$S/bin/gh" <<'GH'
#!/bin/sh
# (a string result of --jq is printed raw, as jq -r would)
r() { printf '{"full":"%s","vis":"%s","desc":"%s","pushed":"%s","archived":%s}\n' "$@"; }
case "$*" in
  *orgs/acme/*) r acme/widget private "the widget" 2026-10-01 false
                r acme/site.io public "" 2026-11-01 false
                r acme/old public "" 2020-01-01 true ;;
  *users/me/*)  r me/notes private "" 2026-09-01 false
                r me/dots public "" 2026-08-01 false ;;
  *user/repos*) r me/notes private "" 2026-09-01 false
                r someoneelse/x public "" 2026-09-01 false ;;
  *) echo "unexpected: $*" >&2; exit 1 ;;
esac
GH
chmod +x "$S/bin/gh"

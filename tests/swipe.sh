#!/usr/bin/env bash
# The swipe between sessions on a phone: follows the finger, shows the next
# session from the copy kept ready, keeps five for an hour, off at the cog.
#   bash tests/swipe.sh [lan|low|high|airplane]
#   bash tests/swipe.sh old [rev]     the same against the code before: must FAIL
cd "$(dirname "$0")/.." || exit 1
if [ "${1:-}" = old ]; then
  export OLD="${2:-HEAD}"
  shift $#
fi
BROWSER_JS=tests/swipe.js exec bash tests/browser.sh phone "$@"

#!/usr/bin/env bash
# The end-to-end replay test, run against the commit that cycled every
# terminal. It must fail there.
cd "$(dirname "$0")/.." || exit 1
T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}   # short: unix socket paths are capped
mkdir -p "$T"; chmod 700 "$T"
git show c5e79ee:server.py > $T/server-c5e79ee.py
T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}   # short: unix socket paths are capped
mkdir -p "$T"; chmod 700 "$T"
REPLAY_SERVER=$T/server-c5e79ee.py python3 tests/replay_e2e.py

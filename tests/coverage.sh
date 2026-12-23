#!/usr/bin/env bash
# Every harness, with the lines of roost's Python they run written down, and
# the report: bash tests/coverage.sh [harness args for all.sh]
# Not a gate -- a map of what no test reaches. See tests/cov/sitecustomize.py.
cd "$(dirname "$0")/.." || exit 1
T=${ROOST_TEST_TMP:-/tmp/roost-test-$(id -u)}
mkdir -p "$T"; chmod 700 "$T"
export ROOST_COV="$T/cov.log"
export PYTHONPATH="$PWD/tests/cov${PYTHONPATH:+:$PYTHONPATH}"
rm -f "$ROOST_COV"
bash tests/all.sh "$@"
RC=$?
python3 tests/cov_report.py "$ROOST_COV" > "$T/cov-report.txt"
tail -n 3 "$T/cov-report.txt"
echo "report: $T/cov-report.txt"
exit $RC

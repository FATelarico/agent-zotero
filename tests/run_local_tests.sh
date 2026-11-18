#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
PYTHON=${PYTHON:-python3}
cd "$ROOT"

printf '%s\n' '== Mocked API regression tests =='
"$PYTHON" -m unittest discover -s tests -p 'test_zotero_local.py' -v
printf '%s\n' '== Synthetic fixture parser and manuscript tests =='
"$PYTHON" -m unittest discover -s tests -p 'test_fixtures.py' -v
printf '%s\n' '== CLI smoke test =='
"$PYTHON" scripts/zotero_local.py --help >/dev/null
printf '%s\n' 'CLI help: PASS'

if [ "${ZOTERO_LOCAL_INTEGRATION:-0}" = "1" ]; then
  printf '%s\n' '== Opt-in live Zotero read-only integration tests =='
  "$PYTHON" -m unittest discover -s tests -p 'test_local_integration.py' -v
else
  printf '%s\n' 'Live Zotero tests not run. Set ZOTERO_LOCAL_INTEGRATION=1 after enabling the Zotero Local API.'
fi

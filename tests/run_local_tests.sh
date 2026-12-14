#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
PYTHON=${PYTHON:-python3}
cd "$ROOT"

if [ "${ZOTERO_LOCAL_INTEGRATION:-0}" = "1" ] && [ "${ZOTERO_LOCAL_WRITE_INTEGRATION:-0}" = "1" ]; then
  printf '%s\n' 'WARNING: opt-in live WRITE test enabled. Exactly one synthetic record may be created and left in the configured dedicated test collection.'
else
  printf '%s\n' 'Live Zotero write test skipped. Set both integration flags to 1 plus the documented collection safeguards to enable it.'
fi

printf '%s\n' '== Full offline, mocked API, fixture, orchestration, bibliography, and writer test suite =='
"$PYTHON" -m unittest discover -s tests -v

printf '%s\n' '== CLI smoke tests =='
"$PYTHON" scripts/zotero_local.py --help >/dev/null
"$PYTHON" scripts/ingest_urls.py --help >/dev/null
"$PYTHON" scripts/ingestion_plan.py --help >/dev/null
"$PYTHON" scripts/zotero_create_from_plan.py --help >/dev/null
printf '%s\n' 'CLI help: PASS'

if [ "${ZOTERO_LOCAL_INTEGRATION:-0}" = "1" ]; then
  printf '%s\n' 'Read-only live Zotero integration tests were enabled.'
else
  printf '%s\n' 'Read-only live Zotero integration tests were skipped.'
fi

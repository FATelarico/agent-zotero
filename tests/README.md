# Final test suite

This suite combines mocked API regression tests, synthetic metadata fixtures, cross-stage workflow tests, and opt-in live integration tests.

## Run the default suite

```bash
SKILL_ROOT="$HOME/.agents/skills/agent-zotero"
"$SKILL_ROOT/tests/run_local_tests.sh"
```

Or:

```bash
python3 -m unittest discover -s "$SKILL_ROOT/tests" -v
```

The default suite makes no live Zotero requests and creates/modifies no Zotero records. It uses fake clients and synthetic publication data. It includes `test_final_workflow.py`, which exercises the real metadata resolver, normalizer, ingestion-plan CLI and review workflow while mocking source browsing, Zotero screening/profile data, and write results.

## Coverage matrix

| Area | Tests and guarantees |
|---|---|
| Early duplicate screening | Exact DOI/ISBN and URL handling, URL normalization, repeated input URLs and batch identifier aliases. |
| Title matching | Punctuation/case/spacing variants, material title changes, exact-title candidates, conflicting authors and conflicting years. |
| Metadata resolution | Missing title, inaccessible source, conflicting identifiers, source provenance, and unresolved conflicts. |
| Normalization | Journal articles, reports, books, conference papers and webpages; DOI/date/URL/creator normalization; unknown item types and ambiguous dates. |
| Style profiling | Collection-only scope, whole-library fallback, descendant collections, item-type comparators, native field frequencies, and separation of Zotero/BBT/`.bib` conventions. |
| Ingestion planning | Ready-to-create, existing exact matches, possible matches, batch duplicates, invalid metadata and CLI failure outcomes. |
| BibTeX output | Verified Better BibTeX keys, explicitly accepted unstable generated keys, preview versus write, merge conflicts, overwrite protection and atomic-write failure handling. |
| Zotero writes | Read-only preflight, explicit destination acknowledgement, live schema validation, provenance requirements, exact and possible duplicate rechecks, authorization denial, partial outcomes and uncertain outcomes. |
| Privacy | External host and wrong-port rejection, redirect restrictions, proxy disabling, local-only API transport, and static checks that ingestion stages do not introduce external HTTP clients or direct URL fetches. |
| End-to-end | URL screening -> synthetic Codex metadata candidate -> real metadata resolution/normalization -> mocked collection profile -> real ingestion plan -> mocked read-only preflight -> explicitly authorized writer exercised with a fake client. |
| Live read-only integration | Opt-in API server, top-level item and collection reads. |
| Live write integration | Separate, opt-in test that creates exactly one synthetic webpage record in a dedicated collection whose name and key are explicitly configured and verified. |

## Optional live read-only tests

1. Start Zotero Desktop and enable the Local API in Zotero Settings > Advanced.
2. Run diagnostics:

   ```bash
   python3 "$SKILL_ROOT/scripts/zotero_local.py" diagnose --json
   ```

3. Run:

   ```bash
   ZOTERO_LOCAL_INTEGRATION=1 "$SKILL_ROOT/tests/run_local_tests.sh"
   ```

These tests use local GET requests only.

## Optional live write test — creates one persistent test record

**Do not run this against a production or academic collection.** The test intentionally leaves its synthetic record in Zotero because the skill does not have a delete operation.

Create a dedicated Zotero collection whose name clearly includes `test`, `sandbox`, `fixture`, `disposable`, or `QA`. Then set all of the following:

```bash
ZOTERO_LOCAL_INTEGRATION=1 \
ZOTERO_LOCAL_WRITE_INTEGRATION=1 \
ZOTERO_TEST_COLLECTION_KEY=ABCD2345 \
ZOTERO_TEST_COLLECTION_NAME='Zotero API Test Sandbox' \
ZOTERO_TEST_ALLOW_CREATE=I_ACKNOWLEDGE_ONE_TEST_RECORD_WILL_REMAIN \
"$SKILL_ROOT/tests/run_local_tests.sh"
```

Replace the key and name with the exact dedicated collection. The test checks that the key resolves to that exact name and that the name looks like a test collection. It requires Zotero's own local write authorization and creates one uniquely titled webpage using the reserved `example.invalid` domain. The test verifies the returned item and collection membership. Manually remove the synthetic record in Zotero after testing.

If Zotero denies authorization or a write response is uncertain, inspect Zotero before attempting the test again. Do not blindly rerun it.

## Synthetic BibTeX/RIS fixtures

The `.bib` and `.ris` files under `tests/fixtures/` contain fictional records. They are parser/import fixtures only and are never imported by the test runner. See `tests/fixtures/README.md`.

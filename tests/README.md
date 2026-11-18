# Local test suite

This suite separates safe, offline checks from opt-in live checks.

## 1. Run tests without Zotero

From any directory:

```sh
SKILL_ROOT="$HOME/.agents/skills/zotero-local-api"
"$SKILL_ROOT/tests/run_local_tests.sh"
```

The default suite uses mocked HTTP responses and synthetic fixture files. It does not contact Zotero or modify any library. It covers API failure handling, local-host restrictions, pagination and unpaginated full reads, batching, search routing, metadata normalization, BibTeX/RIS import/export, import safeguards, JSON output, and manuscript placeholder behavior.

Equivalent direct command:

```sh
python3 -m unittest discover -s "$SKILL_ROOT/tests" -v
```

## 2. Optional live Local API tests (read-only)

1. Start Zotero Desktop.
2. In Zotero Settings > Advanced, enable “Allow other applications on this computer to communicate with Zotero”.
3. Run the read-only diagnostics first:

   ```sh
   python3 "$SKILL_ROOT/scripts/zotero_local.py" diagnose --json
   ```

4. Then enable the opt-in suite:

   ```sh
   ZOTERO_LOCAL_INTEGRATION=1 "$SKILL_ROOT/tests/run_local_tests.sh"
   ```

These integration tests only use local GET requests. They verify API server metadata, a bounded top-level item read, and collection reads. If the variable is set but Zotero is unavailable, the suite fails clearly rather than reporting a false pass.

Optional checks for an existing item and imported dummy fixture:

```sh
ZOTERO_LOCAL_INTEGRATION=1 \
ZOTERO_TEST_ITEM_KEY=ABCD2345 \
ZOTERO_TEST_FIXTURE_TITLE='Zotero Local API Test Fixture: Metadata and Search' \
"$SKILL_ROOT/tests/run_local_tests.sh"
```

Replace `ABCD2345` with a real eight-character item key from your own library. The fixture-title check only runs when the exact title variable is set. It will fail if zero or multiple exact top-level records match.

Optional timeout override: `ZOTERO_TEST_TIMEOUT=10` (seconds).

## 3. Import synthetic items only if you want end-to-end tests

See [`fixtures/README.md`](fixtures/README.md). The `.bib` and `.ris` fixtures contain only fictional records with distinctive titles and no DOI/URL. Imports are never performed by the test runner. Preview the import, verify the destination test collection, and only then explicitly pass `--confirm` if you choose the CLI import route.

The skill does not provide a delete operation. Remove test records manually when finished. Never use these records as citations in real academic work.

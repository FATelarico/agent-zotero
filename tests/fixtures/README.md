# Synthetic Zotero fixture records

Everything in this directory is test data. These records are fictional, intentionally contain no DOI or URL, and must never be cited as real scholarship.

## Available fixtures

- `dummy-items.bib`: three synthetic records (article, book, conference paper).
- `dummy-items.ris`: two synthetic records (journal article, book).
- `manuscript.md` and `manuscript.tex`: disposable manuscripts with one citation placeholder each.

The BibTeX keys (`zlaFixtureArticle2024`, etc.) are source-file labels only. The importer stores them as provenance; they are **not** Zotero item keys and are not guaranteed to become Better BibTeX citation keys.

## Recommended safe import procedure

1. In Zotero Desktop, create a collection named `Zotero Local API Test Fixtures`.
2. Keep the test data in this collection. Do not import the fixtures into a production project collection.
3. Find the collection key with `python3 "$SKILL_ROOT/scripts/zotero_local.py" list-collections --json`; use the `key` field for the test collection. Set `SKILL_ROOT="$HOME/.agents/skills/zotero-local-api"` first.
4. From the skill root, preview the BibTeX import using that collection key:

   ```sh
   SKILL_ROOT="$HOME/.agents/skills/zotero-local-api"
   python3 "$SKILL_ROOT/scripts/zotero_local.py" import-records \
     --file "$SKILL_ROOT/tests/fixtures/dummy-items.bib" \
     --collection-key YOUR_TEST_COLLECTION_KEY --json
   ```

5. Review the proposed records and destination. The command above is a dry run and must not modify Zotero.
6. Only if the preview is correct, repeat with `--confirm`. Zotero 10+ and approved local write authorization are required for API imports. Alternatively, use Zotero's own File > Import UI and move the imported records into the test collection.
7. Repeat with `dummy-items.ris` only if you want to test RIS import too. The BibTeX and RIS fixtures contain different titles, so importing both should not create fixture-to-fixture duplicates.

Example using the CLI (commit operation; do not run until you have reviewed the dry run):

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" import-records \
  --file "$SKILL_ROOT/tests/fixtures/dummy-items.bib" \
  --collection-key YOUR_TEST_COLLECTION_KEY --confirm --json
```

The helper does not provide deletion. When finished, remove the synthetic records manually from Zotero after verifying that they are the fixture records. Do not use these files with an unreviewed bulk-import command.

## Run read-only integration checks against the fixtures

After importing the BibTeX fixture, search for its distinctive title and set the title variable when running the opt-in integration suite:

```sh
ZOTERO_LOCAL_INTEGRATION=1 \
ZOTERO_TEST_FIXTURE_TITLE='Zotero Local API Test Fixture: Metadata and Search' \
python3 -m unittest discover -s "$SKILL_ROOT/tests" -p 'test_local_integration.py' -v
```

This integration suite only performs read requests. It never imports, updates, or deletes records. It is optional; the default mocked suite does not need Zotero Desktop to be running.

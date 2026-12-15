# Usage examples

Set the installed path once in a shell:

```sh
SKILL_ROOT="$HOME/.agents/skills/agent-zotero"
ZOTERO="python3 $SKILL_ROOT/scripts/zotero_local.py"
```

The examples below show the helper's arguments directly. If your shell does not expand a command stored in a variable, use `python3 "$SKILL_ROOT/scripts/zotero_local.py"` instead.

## End-to-end URL-to-Zotero ingestion

The complete workflow is coordinated by `scripts/ingest_urls.py`. Codex performs source inspection between the local screening and metadata preparation stages; the CLI cannot call Codex's browsing tools itself.

### 1. Resolve a named collection

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" list-collections --json
```

Resolve the requested collection name to one exact key. Ask if the name is ambiguous. Use the exact key and name returned by this lookup; do not reuse an example key or a key from another run. If no collection is specified, the style corpus is the whole library and the destination is the library root.

### 2. Screen URLs before browsing

Create a new, unique work directory for each run in the current runtime’s writable working area. Prefer a relative path when the runtime provides a restricted scratch workspace. For URLs supplied in chat, pass each URL directly with `--url` (repeat the option for multiple URLs).

```sh
python3 "$SKILL_ROOT/scripts/ingest_urls.py" screen \
  --url "$INPUT_URL" \
  --work-dir zotero-ingest-trade-001 \
  --collection-key "$RESOLVED_COLLECTION_KEY" \
  --collection-name "$RESOLVED_COLLECTION_NAME"
```

Replace `$INPUT_URL` with the actual supplied URL. Set `RESOLVED_COLLECTION_KEY` and `RESOLVED_COLLECTION_NAME` from the exact collection lookup result. If the name is ambiguous, ask the user and do not run screening until it is resolved. Use `--urls-file` only for an existing file or after creating it with one URL per line. Omit the collection options when no collection was specified.

The screen stage writes the following files inside the work directory:
- `screening.json`: local URL/identifier match results.
- `research-queue.json`: unique URLs that need source inspection or identity clarification.
- `manifest.json`: run destination, options, and stage status.

Read the research queue after screening. Do not inspect any source page before the screen command has completed successfully, and browse only URLs listed in `research-queue.json`. The helper does not fetch URLs. Exact DOI/ISBN matches and repeated batch inputs should not be researched or proposed for creation by default. URL-only matches remain review candidates.

### 3. Inspect sources and search by title

Codex reads `zotero-ingest-trade-001/research-queue.json`, uses the browsing tools available in its runtime to inspect only the unresolved pages listed there, and writes a provenance-aware `candidates.json` matching `schemas/metadata-candidate.schema.json`.

Each candidate must preserve the original supplied `input_url`. Each populated field must have `field_provenance` with source URL, source type, verification status, and concise evidence. Search the local library by exact title and corroborating author/year/venue before deeper enrichment. Do not treat similar titles alone as duplicates.

### 4. Resolve metadata and profile the style corpus

```sh
python3 "$SKILL_ROOT/scripts/ingest_urls.py" prepare \
  --work-dir zotero-ingest-trade-001 \
  --candidates candidates.json
```

This runs `metadata_resolve.py`, `record_normalize.py`, and `style_profile.py`. It produces:
- `resolved.json`
- `normalized.json`
- `style-profile.json`
- updated `manifest.json`

The style corpus is the specified collection (optionally including descendants if `--include-subcollections` was set at screening), or the whole library when no collection was specified. The workflow skips Better BibTeX export profiling because this implementation targets Zotero JSON only. An existing `.bib` file can be passed as read-only context using `--bib-file`.

After this command, inspect `zotero-ingest-trade-001/normalized.json` and `zotero-ingest-trade-001/style-profile.json`. Apply evidence-supported Zotero-native field choices based on comparable records; preserve provenance and do not alter facts just to match a pattern.

### 5. Generate a plan and preflight

```sh
python3 "$SKILL_ROOT/scripts/ingest_urls.py" plan \
  --work-dir zotero-ingest-trade-001
```

This creates `zotero-ingest-trade-001/ingestion-plan.json` and `zotero-ingest-trade-001/preflight.json`. The plan contains proposed Zotero JSON only; no BibTeX file or citation key is generated. Preflight checks the current destination, duplicate candidates, and the live `itemTypes`, `itemTypeFields`, and `itemTypeCreatorTypes` schemas, as well as field provenance. It does not write to Zotero.

Read `zotero-ingest-trade-001/ingestion-plan.json` and `zotero-ingest-trade-001/preflight.json` and show the user the destination, existing matches, proposed bibliographic fields, exact Zotero payloads, and warnings. Only `ready_to_create` records with `no_match` status and no validation conflicts are eligible for a subsequent write. Ask for explicit approval of the exact records and destination before committing.

### 6. Commit only after approval

For a collection-targeted plan:

```sh
python3 "$SKILL_ROOT/scripts/zotero_create_from_plan.py" \
  zotero-ingest-trade-001/ingestion-plan.json \
  --confirm --collection-key "$RESOLVED_COLLECTION_KEY"
```

For a library-root plan, use `--confirm --library-root`. The acknowledgement must match the plan exactly. This requests local Zotero write authorization and uses the existing version-guarded client. Never retry an uncertain write until Zotero has been inspected.

## Diagnostics and discovery

Replace `$ITEM_KEY`, `$OTHER_ITEM_KEY`, and `$COLLECTION_KEY` in the examples with keys returned by the corresponding local lookup; they are placeholders, not literal Zotero keys.

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" diagnose --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" list-items --limit 25
python3 "$SKILL_ROOT/scripts/zotero_local.py" list-items --all --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" list-collections --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" list-tags --all
python3 "$SKILL_ROOT/scripts/zotero_local.py" get-item "$ITEM_KEY" --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" children "$ITEM_KEY"
```

Full-library operations such as `list-items --all`, duplicate checks, and whole-library exports use Zotero's unpaginated local response by default, usually reducing the scan to one API request. The helper falls back to pagination if response headers show that results are incomplete. Ordinary `list-items --limit N` remains bounded. Internal callers can explicitly pass `page_size` or `max_items` when they need bounded reads.

## Early URL duplicate screening (read-only)

Screen a list of URLs before asking Codex to inspect their source pages. This command does not fetch the supplied URLs; it checks local Zotero records only.

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" check-urls \
  --url "https://doi.org/10.1234/example" \
  --url "https://publisher.example/article?utm_source=mail" \
  --json
```

Alternatively, use an existing UTF-8 text file with one URL per line, or create it before running the command. Blank lines and lines beginning with `#` are ignored:

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" check-urls --urls-file urls.txt --json
```

Statuses:

- `existing_exact`: one exact DOI or checksum-valid ISBN match was found; normally skip creating another record.
- `possible_match`: the URL matches, identifiers conflict, or multiple records match; inspect the returned records before deciding.
- `duplicate_in_batch`: this URL repeats an earlier URL or DOI/ISBN in the same input batch; `duplicate_of_index` identifies the first input.
- `no_match`: targeted searches and the shared top-level fallback scan found no URL/identifier match. Title-based matching is not yet part of this command.
- `invalid_url`: the input is not a valid HTTP(S) URL or contains embedded credentials.

The command uses only Zotero's loopback Local API for library queries. It never fetches source pages or writes to Zotero. It performs targeted local quicksearches first, then at most one full top-level library scan for all unresolved URLs. `--json` returns counts, match reasons, candidate metadata, and the query/scan diagnostics.

## Search

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" search "causal inference"
python3 "$SKILL_ROOT/scripts/zotero_local.py" search --doi 10.1038/nature12373 --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" search --identifier 9781402894626 --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" search "transformer" --item-type journalArticle --year 2024 --all
python3 "$SKILL_ROOT/scripts/zotero_local.py" search --tag methods --collection-key "$COLLECTION_KEY"
python3 "$SKILL_ROOT/scripts/zotero_local.py" search "specific phrase" --qmode everything
```

`titleCreatorYear` is Zotero's default quicksearch mode. `everything` is broader and may match indexed full text. Full-text search depends on Zotero's local index and is not equivalent to reading the full PDF. Use exact DOI or item key for citation selection.

## Full text and duplicate/incomplete checks

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" fulltext "$ITEM_KEY" --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" duplicates --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" incomplete --json
```

Full text is retrieved only for the specified item and its child attachments. If a PDF attachment exists but Zotero has no indexed text, the result states that; it does not download the PDF or claim to have read it.

## Export

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" export --format bibtex --item-key "$ITEM_KEY"
python3 "$SKILL_ROOT/scripts/zotero_local.py" export --format bibtex --item-key "$ITEM_KEY" --item-key "$OTHER_ITEM_KEY"
python3 "$SKILL_ROOT/scripts/zotero_local.py" export --format ris --collection-key "$COLLECTION_KEY" --output selected.ris
python3 "$SKILL_ROOT/scripts/zotero_local.py" export --format bibtex --all --output library.bib
```

Selected `--item-key` values are retrieved in batches of up to 50 keys per Local API request, with output restored to the requested key order. Invalid keys are rejected before network access, and any missing keys are reported explicitly. If `--output` already exists, the helper refuses to overwrite it unless `--overwrite` is supplied. Better BibTeX exports use persistent keys when the extension returns them. Standard Zotero BibTeX export keys are generated during export and may change.

## Synchronize `references.bib`

Preview a merge first:

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" sync-bib --output references.bib --item-key "$ITEM_KEY"
```

Commit only after reviewing the preview and ensuring Better BibTeX keys are available:

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" sync-bib --output references.bib --item-key "$ITEM_KEY" --write
```

The merge preserves existing text, adds absent entries, and refuses same-key/different-entry conflicts by default. To replace conflicting entries, the user must explicitly authorize that behavior with `--overwrite-existing`. If stable keys are unavailable, use `--allow-generated-keys` only when the user accepts that keys may change.

## Insert a citation into a manuscript

Preview an exact DOI match and one placeholder replacement:

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" insert-citation --file paper.tex --placeholder '[[CITE:methods]]' --doi 10.1038/nature12373 --style latex --bib-file references.bib
python3 "$SKILL_ROOT/scripts/zotero_local.py" insert-citation --file paper.tex --placeholder '[[CITE:methods]]' --identifier 9781402894626 --style latex --bib-file references.bib
```

Commit after user approval:

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" insert-citation --file paper.md --placeholder '[[CITE:methods]]' --title 'An exact article title' --style markdown --bib-file references.bib --write
```

The placeholder must occur exactly once. DOI/title selection must resolve to one exact bibliographic record. You can also use `--author "Jane Smith"` or an exact surname, but only when it identifies one record; multiple records are rejected. `--bib-file references.bib` verifies that the key is already in the bibliography; it does not modify that file. Use `sync-bib` first if the key is missing. Existing Better BibTeX keys are preferred. A Zotero-generated key requires the explicit `--allow-generated-key` flag and is reported as unstable.

## Import BibTeX or RIS

Preview and review the proposed records and destination:

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" import-records --file selected.bib --collection-key "$COLLECTION_KEY" --json
```

Or target the library root explicitly:

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" import-records --file selected.ris --library-root --json
```

Only after confirming the record list and destination, commit:

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" import-records --file selected.bib --collection-key "$COLLECTION_KEY" --confirm --json
```

Imports create new records only. DOI matches are skipped; normalized title + year + first-author matches are also skipped. The heuristic is conservative, so review the dry-run output. Zotero 10+ and an approved local write authorization are required. Imports over 50 records are split into batches, and Zotero may prompt for each batch. Review the returned partial-failure data if any batch fails.


The current URL-ingestion workflow is Zotero-JSON-only. It produces a review plan and live schema preflight; it does not write a `.bib` file or propose citation keys. The standalone export/synchronization commands remain available for separate user requests.

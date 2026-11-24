# Usage examples

Set the installed path once in a shell:

```sh
SKILL_ROOT="$HOME/.agents/skills/zotero-local-api"
ZOTERO="python3 $SKILL_ROOT/scripts/zotero_local.py"
```

The examples below show the helper's arguments directly. If your shell does not expand a command stored in a variable, use `python3 "$SKILL_ROOT/scripts/zotero_local.py"` instead.

## Diagnostics and discovery

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" diagnose --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" list-items --limit 25
python3 "$SKILL_ROOT/scripts/zotero_local.py" list-items --all --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" list-collections --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" list-tags --all
python3 "$SKILL_ROOT/scripts/zotero_local.py" get-item ABCD2345 --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" children ABCD2345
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

Or provide one URL per line in a UTF-8 text file. Blank lines and lines beginning with `#` are ignored:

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
python3 "$SKILL_ROOT/scripts/zotero_local.py" search --tag methods --collection-key ABCD2345
python3 "$SKILL_ROOT/scripts/zotero_local.py" search "specific phrase" --qmode everything
```

`titleCreatorYear` is Zotero's default quicksearch mode. `everything` is broader and may match indexed full text. Full-text search depends on Zotero's local index and is not equivalent to reading the full PDF. Use exact DOI or item key for citation selection.

## Full text and duplicate/incomplete checks

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" fulltext ABCD2345 --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" duplicates --json
python3 "$SKILL_ROOT/scripts/zotero_local.py" incomplete --json
```

Full text is retrieved only for the specified item and its child attachments. If a PDF attachment exists but Zotero has no indexed text, the result states that; it does not download the PDF or claim to have read it.

## Export

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" export --format bibtex --item-key ABCD2345
python3 "$SKILL_ROOT/scripts/zotero_local.py" export --format bibtex --item-key ABCD2345 --item-key BCDE3456
python3 "$SKILL_ROOT/scripts/zotero_local.py" export --format ris --collection-key ABCD2345 --output selected.ris
python3 "$SKILL_ROOT/scripts/zotero_local.py" export --format bibtex --all --output library.bib
```

Selected `--item-key` values are retrieved in batches of up to 50 keys per Local API request, with output restored to the requested key order. Invalid keys are rejected before network access, and any missing keys are reported explicitly. If `--output` already exists, the helper refuses to overwrite it unless `--overwrite` is supplied. Better BibTeX exports use persistent keys when the extension returns them. Standard Zotero BibTeX export keys are generated during export and may change.

## Synchronize `references.bib`

Preview a merge first:

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" sync-bib --output references.bib --item-key ABCD2345
```

Commit only after reviewing the preview and ensuring Better BibTeX keys are available:

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" sync-bib --output references.bib --item-key ABCD2345 --write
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
python3 "$SKILL_ROOT/scripts/zotero_local.py" import-records --file selected.bib --collection-key ABCD2345 --json
```

Or target the library root explicitly:

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" import-records --file selected.ris --library-root --json
```

Only after confirming the record list and destination, commit:

```sh
python3 "$SKILL_ROOT/scripts/zotero_local.py" import-records --file selected.bib --collection-key ABCD2345 --confirm --json
```

Imports create new records only. DOI matches are skipped; normalized title + year + first-author matches are also skipped. The heuristic is conservative, so review the dry-run output. Zotero 10+ and an approved local write authorization are required. Imports over 50 records are split into batches, and Zotero may prompt for each batch. Review the returned partial-failure data if any batch fails.

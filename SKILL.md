---
name: zotero-local-api
description: Use Zotero Desktop's local API to search and inspect a reference library, retrieve indexed attachment text, export BibTeX/RIS, work with verified citation keys, synchronize references.bib, insert manuscript citations, or explicitly import bibliographic records. Use for Zotero, local references, URL lists to screen for existing records, Better BibTeX, citation keys, bibliographies, and Zotero-indexed full text.
---

# Zotero Local API

Use the helper script for deterministic API operations instead of hand-assembling HTTP requests. The helper uses Python 3.10+ and the standard library and is installed with this skill.

Implementation is modular: `scripts/zotero_skill/common.py` contains shared safety and normalization logic; `api.py` handles local Zotero transport and search; `bibliography.py` handles BibTeX/RIS operations; `manuscript.py` handles citation-source verification and safe file writes; and `cli.py` owns the command interface. `scripts/zotero_local.py` remains the stable entry point.

```sh
SKILL_ROOT="$HOME/.agents/skills/zotero-local-api"
python3 "$SKILL_ROOT/scripts/zotero_local.py" diagnose --json
```

If the installed skill path differs, use the path reported by skill discovery. Read [references/usage.md](references/usage.md) for command examples, [references/api-routes.md](references/api-routes.md) before using less-obvious API features, and [references/troubleshooting.md](references/troubleshooting.md) when diagnostics fail.

## Operating rules

1. **Local-only:** the helper permits requests only to the loopback Zotero service on port `23119`. Do not replace it with the Zotero Web API, send library content to an external host, or follow redirects to files or other hosts.
2. **Efficient full-library reads:** for full scans, use the helper's default unpaginated Local API reads. Do not force `limit`/`start` pages unless the user requests bounded results or memory constraints require it; the helper detects partial responses and safely paginates when indicated.
3. **Batch selected-item retrieval:** when multiple Zotero item keys are supplied, use the helper's batched `itemKey` endpoint (up to 50 keys per request) rather than issuing one request per item. Validate all keys before network access, preserve requested order, and report missing keys explicitly.
4. **Read-only by default:** diagnostics, listing, search, URL duplicate screening (`check-urls`), metadata retrieval, children, indexed full text, duplicate/incomplete checks, and exports do not write to Zotero. `fulltext` requests only Zotero's indexed text endpoint; it does not download PDF binaries or prove that a paper was read beyond the returned text.
5. **Treat Zotero item keys and citation keys as different identifiers.** Zotero item keys are eight-character keys such as `ABCD2345`; BibTeX/Better BibTeX citation keys are separate strings. Prefer keys returned by Better BibTeX JSON-RPC. Label keys from Zotero's standard BibTeX export as generated and potentially unstable. Never invent a citation key.
6. **Verify citation matches:** use an explicit Zotero item key or exact DOI when possible. Title matching must be exact after normalization and must identify one record only. Do not cite from a vague title match. If no existing key is available, ask whether the user wants to enable Better BibTeX or explicitly accept a Zotero-generated key.
7. **Manuscript edits are opt-in:** `sync-bib` and `insert-citation` preview by default. Only pass `--write` after the user explicitly asks for the edit and the target path, records, keys, and placeholder are unambiguous. When a manuscript uses `references.bib`, preview and synchronize that bibliography first, then pass `--bib-file references.bib` to `insert-citation` so the key is verified present before editing the manuscript. BibTeX sync adds entries and refuses same-key/different-content conflicts unless the user explicitly permits replacement with `--overwrite-existing`. Never remove unrelated entries.
8. **Zotero writes require explicit confirmation:** `import-records` is a dry run unless `--confirm` is supplied. Before using `--confirm`, present the record list, duplicates skipped, and exact destination collection (or library root), and obtain confirmation unless the user already specified both unambiguously. The helper then requests Zotero's own local write authorization; if Zotero denies it, stop. It never updates or deletes existing records.
9. **Avoid duplicates early:** run `check-urls` on supplied URLs before browsing or preparing new records. It normalizes URLs conservatively, extracts explicit DOI/ISBN identifiers, deduplicates the input batch, checks exact identifiers/URLs against the local library, and makes at most one full top-level fallback scan for unresolved URLs. Exact DOI/ISBN matches are classified as existing; URL-only matches require review because a URL can serve changed or conflicting content. Title-based matching is a later stage and is not implemented by `check-urls` itself. Imports compare DOI first, then normalized title + year + first author. This is a conservative heuristic, not proof of identity. Review the dry-run list. Source BibTeX keys are not Zotero item keys and are not automatically installed as Better BibTeX keys.
10. **Be honest about evidence:** report whether the data came from metadata, an abstract, an attachment record, or indexed full text. Do not claim to have read a paper if only its metadata or abstract was retrieved. Never invent publication details, page numbers, quotations, or evidence.
11. **Report partial writes accurately:** for imports, inspect the returned `result.successful`, `result.unchanged`, and `result.failed` data. A request returning HTTP 200 may still contain per-record failures. Never report all records imported unless the response confirms that.

## Common workflows

- Diagnose API access: `diagnose --json`.
- Browse: `list-items`, `list-collections`, `list-tags`, `get-item ITEM_KEY`, `children ITEM_KEY`.
- Screen URLs before ingestion: `check-urls --url https://doi.org/10.xxxx/xxxxx --url https://publisher.example/paper --json`, or `check-urls --urls-file urls.txt --json`. This is read-only and checks URL/identifier matches plus duplicates within the supplied batch; it does not yet perform title-based matching or fetch the supplied pages.
- Search: `search "exact phrase"`, `search --doi 10.xxxx/xxxxx`, `search --identifier 9781402894626`, or filter with `--item-type`, `--year`, `--tag`, and `--collection-key`. Bibliographic metadata searches use top-level item endpoints to avoid scanning child attachments/notes. DOI and identifier queries verify exact local metadata after quicksearch and scan top-level metadata only if quicksearch finds no exact match. Generic identifiers include local DOI, ISBN, ISSN, URL, archive/accession/report identifiers, and explicitly labeled identifier lines in Extra. Use `--qmode everything` only when broader quicksearch including indexed text is intended; it may return attachment records.
- Full text: `fulltext ITEM_KEY`; prefer a specific parent item or attachment, never sweep an entire library for PDF text without explicit scope.
- Export: `export --format bibtex --item-key ITEM_KEY`; `export --format ris --collection-key COLLECTION_KEY`; or `export --format bibtex --all --output library.bib`. Existing output files are protected unless `--overwrite` is supplied.
- Synchronize BibTeX: `sync-bib --output path/to/references.bib --item-key ITEM_KEY` previews by default. Use `--write` only after review. If Better BibTeX is unavailable, stable-key sync is blocked unless the user explicitly accepts `--allow-generated-keys`.
- Insert a citation: `insert-citation --file paper.tex --placeholder '[[CITE:method]]' --doi 10.xxxx/xxxxx --style latex --bib-file references.bib` previews by default; `--write` replaces exactly one placeholder. `--identifier` accepts ISBN/ISSN/PMID/arXiv IDs and other supported local metadata identifiers. Use `--author` only when that exact author uniquely identifies a record; otherwise disambiguate by DOI, exact title, or item key. Markdown style emits `[@key]`.
- Import: `import-records --file refs.bib --collection-key COLLECTION_KEY` previews by default. Use `--library-root` only when root placement is intended. After review and confirmation, rerun with `--confirm`.

## Output and exit codes

Use `--json` for a stable envelope: successful operations return `ok`, `command`, `data`, and `warnings`; failures return `ok: false`, `command`, and an `error` object. Exit codes: `0` success; `2` invalid input or safety guard; `3` connection failure; `4` API/protocol error; `5` no exact match or required data; `6` conflict or partial write failure; `7` local file I/O error; `130` interrupted (inspect Zotero before retrying if a write was in progress). Human-readable output is intended for interactive use; `export` without `--output` writes the raw export to stdout.

## Testing and synthetic fixtures

Run `tests/run_local_tests.sh` for the mocked regression suite and fixture validation. These tests do not contact Zotero or modify the library. `tests/test_local_integration.py` is opt-in and read-only; run it only with `ZOTERO_LOCAL_INTEGRATION=1` after enabling the Local API in Zotero Desktop. Optional fixture imports are fictional and must be manually reviewed; see `tests/README.md` and `tests/fixtures/README.md`. The test runner never imports, updates, or deletes Zotero records.

## Installation and environment limits

The skill follows the [current Codex skill conventions](https://developers.openai.com/codex/skills) and uses the user-level location `${HOME}/.agents/skills/zotero-local-api`. Zotero Local API access must be enabled in Zotero Settings > Advanced > “Allow other applications on this computer to communicate with Zotero”. Local API writes require Zotero 10+ and a user-granted local API key. Better BibTeX features require that extension to be installed and enabled. A missing endpoint or extension must be reported, not simulated.

<!-- BEGIN CODEX METADATA EXTRACTION WORKFLOW -->
## URL metadata extraction and title matching

When the user provides URL(s), consult `references/metadata-extraction.md` and use `schemas/metadata-candidate.schema.json` for provenance-aware metadata candidates.

1. Run the existing `check-urls` command first when available. Exact identifier matches should short-circuit source research; URL-only matches remain candidates unless corroborated.
2. For unresolved URLs, use the browsing/page-inspection tools available in the current Codex runtime to extract minimum identifying metadata. Do not build or assume a Python scraper can call Codex browsing tools.
3. Search the local Zotero library by exact title and corroborating metadata using the existing documented `search` CLI syntax. Do not invent flags. Check DOI/identifiers, authors, year and venue; similar titles alone are not definitive duplicates.
4. Return field-level provenance and classify each URL as `existing_exact`, `possible_match`, `no_match`, `needs_review`, or `insufficient_evidence`.
5. Do not profile collection style or prepare final Zotero/BibTeX output until duplicate screening and title matching are complete.
6. This stage is read-only. Do not create, update, move, delete Zotero records, or edit manuscripts.

For the full sequence, read `references/metadata-extraction.md`.
<!-- END CODEX METADATA EXTRACTION WORKFLOW -->

<!-- BEGIN ZOTERO COLLECTION STYLE PROFILE -->
## Collection-aware bibliographic style profiling

After URL duplicate screening, metadata extraction, resolution and normalization, run the read-only style profiler before formatting the proposed Zotero record or BibTeX entry.

Use `references/style-profiling.md` for details. The command is:

`python3 scripts/style_profile.py [--collection-key KEY] [--include-subcollections] [--target-item-type TYPE] [--bib-file references.bib]`

Rules:
1. If a collection key is supplied, use that collection as the reference corpus. Include descendants only when `--include-subcollections` is requested.
2. If no collection is supplied, use the whole library.
3. Use `--target-item-type` once the likely Zotero item type is known. Prefer same-type comparators; related types are secondary evidence.
4. Keep the three style layers separate: Zotero-native field usage, Better BibTeX/Zotero BibTeX export, and the optional supplied `.bib` file.
5. If Better BibTeX is unavailable, do not treat standard Zotero-generated citation keys as verified persistent keys.
6. Treat field frequencies as descriptive rather than mandatory rules. Bibliographic accuracy and item-type requirements take precedence over matching style.
7. The profiler is read-only, uses the local Zotero API, does not send library-derived information to external services, and never modifies a supplied bibliography.

<!-- END ZOTERO COLLECTION STYLE PROFILE -->

<!-- BEGIN ZOTERO REVIEWABLE INGESTION PLAN -->
## Produce a reviewable ingestion plan

After URL screening, Codex metadata extraction, title matching, metadata resolution/normalization, and collection style profiling, produce a reviewable plan before any write operation.

1. Consult `references/ingestion-plan.md` and run `scripts/ingestion_plan.py` with normalized record JSON, optional duplicate-screening JSON, optional style-profile JSON, and the selected destination collection.
2. If a collection is specified, use it as the destination. If none is specified, the plan targets the library root. The supplied style profile remains a separate, explicitly reported input; warn if its scope differs from the destination.
3. Review `recommended_action`, `existing_matches`, `field_provenance`, `conflicts`, `validation`, `warnings`, `proposed_zotero_item`, `proposed_bibtex`, and `citation_key` for each item.
4. Only `ready_to_create` records are eligible for a later authorized write stage. `needs_review` items may contain drafts for inspection but must not be written. `skip_existing` and `skip_duplicate_in_batch` must not be recreated.
5. A `proposed_generated` citation key is not a verified Better BibTeX key. Do not claim stability or synchronization.
6. Proposed Zotero field mappings are provisional and require item-type schema validation before use in a write stage.
7. This stage is offline and read-only. It does not fetch URLs, query Zotero, write records, overwrite files, or edit manuscripts. Never treat the plan as authorization to commit changes.

<!-- END ZOTERO REVIEWABLE INGESTION PLAN -->

<!-- BEGIN ZOTERO JSON CREATE PATH -->
## Create Zotero records from a reviewed ingestion plan

The sole implemented output path at this stage is Zotero JSON creation through the existing local API client. Do not generate or synchronize BibTeX as part of this write command.

1. Consult `references/zotero-json-output.md`.
2. Run `python3 scripts/zotero_create_from_plan.py /path/to/ingestion-plan.json` first. This is a read-only preflight that validates the planned destination, Zotero item/creator schema, field provenance, and current-library duplicates.
3. Review the complete JSON output and every proposed payload.
4. Only after explicit user authorization, rerun with `--confirm` and the matching destination acknowledgement: `--collection-key KEY` or `--library-root`. The acknowledgement must exactly match the destination in the plan.
5. Only `ready_to_create` plan items can be submitted. Items needing review, exact DOI duplicates, URL/title candidates, and within-batch duplicates are not written.
6. The script uses `zotero_skill.api.ZoteroClient.create_items`; it does not create a second HTTP client. The existing local authorization and library-version guards remain mandatory.
7. If any payload fails Zotero's live item/creator schema or provenance checks, no items are submitted. If the write result is partial or uncertain, inspect Zotero before retrying.
8. This stage does not generate BibTeX, update existing records, delete records, browse URLs, or edit manuscripts.

<!-- END ZOTERO JSON CREATE PATH -->

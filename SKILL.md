---
name: agent-zotero
description: Use Zotero Desktop's local API for URL-driven bibliographic ingestion, duplicate screening, collection-aware metadata normalization, reviewable Zotero JSON proposals, citation keys, BibTeX/RIS, indexed full text, and manuscript citation workflows.
---

# Agent Zotero

Use this skill when the user asks to add publication URLs to Zotero, prepare references from URLs, match a Zotero collection's bibliographic conventions, inspect local references, retrieve indexed attachment text, export bibliographies, or manage manuscript citations.

The primary workflow is URL-to-Zotero ingestion. Codex performs contextual source inspection using browsing/page-inspection tools actually available in the current runtime. The Python helper handles deterministic local-library operations, metadata reconciliation, style profiling, validation, duplicate checks, and review-plan generation. The helper cannot call Codex's browser tools itself.

Read `references/usage.md` for the end-to-end commands, `references/metadata-extraction.md` and `references/metadata-resolution.md` for metadata evidence rules, `references/style-profiling.md` for collection profiling, `references/ingestion-plan.md` for the review plan, and `references/zotero-json-output.md` before any write operation.

## Non-negotiable rules

1. **Local-only Zotero access.** Use `scripts/zotero_local.py` and the existing `scripts/zotero_skill/` client. Do not use the Zotero Web API or send local library contents, private notes, collection examples, or style profiles to external services.
2. **Read-only by default.** The ordinary URL-ingestion workflow ends with a review plan and live-schema preflight. It does not create, update, move, or delete records. Do not pass `--confirm` unless the user has explicitly approved the exact proposed records and destination after reviewing them.
3. **Duplicate screening comes first.** Complete URL screening and inspect its results before any web research. Browse only URLs present in the resulting `research-queue.json`. Exact DOI/ISBN matches should short-circuit research unless the user asks to audit the existing record. URL-only matches and title candidates require identity review. Deduplicate the input batch.
4. **Use Codex for source inspection.** For unresolved URLs, use the browsing tools available in this runtime. Never claim that a URL was inspected if browsing is unavailable or access fails. Do not implement a separate Python web scraper unless a demonstrated gap requires one.
5. **Provenance for every populated field.** Keep the original supplied `input_url`; record the actual source URL, source type, verification status, and concise evidence for each populated field. Never fabricate authors, dates, identifiers, publication details, page numbers, quotations, or citation keys.
6. **Title matching precedes deep enrichment.** After extracting minimum identifying metadata, search Zotero by exact title and corroborating authors, year, DOI, and venue. Similar titles alone are not proof of identity. Conflicts require review; never silently merge or enrich an existing record.
7. **Collection-specific style is evidence, not a mandate.** Resolve the collection name to one exact collection key using `list-collections --json`. If ambiguous, ask. If no collection is specified, use the whole library as the style corpus and the library root as destination. Prefer same-item-type comparators; never sacrifice factual accuracy to mimic style.
8. **Keep data layers distinct.** Zotero-native metadata, Better BibTeX citation keys, and the formatting of an existing `.bib` file are different. This ingestion workflow produces Zotero JSON only. It does not write a BibTeX file or generate citation keys.
9. **Validate before proposing and again before writing.** Use the metadata resolver and normalizer, inspect the style profile, generate the ingestion plan, then run the writer in default preflight mode. Only items marked `ready_to_create` with `duplicate_status=no_match`, valid metadata, no conflicts, and field provenance are eligible for a later authorized write.
10. **Report partial or uncertain writes accurately.** If a user later authorizes a write, inspect the per-item result. If the response is partial, malformed, or uncertain, tell the user to inspect Zotero before retrying. Never report success without returned evidence.

Run the commands below from the installed skill directory (normally `$HOME/.agents/skills/agent-zotero`); use the actual path reported by skill discovery if it differs.

## End-to-end URL workflow

When the user says something like “Add these URLs to my Zotero collection on international trade. Check for duplicates first, match the bibliographic style of existing records, and show me the proposed changes,” orchestrate the following workflow.

### 1. Resolve the destination

If a collection is named but its key is not known, run:

```sh
python3 scripts/zotero_local.py list-collections --json
```

Match the requested name to one collection. Use the exact key and name. If several collections are plausible, ask the user rather than guessing.

### 2. Screen URLs before browsing

Create a new, unique work directory for this ingestion run in the current runtime’s writable working area. Do not reuse a previous run directory. Prefer a relative path when the runtime provides a restricted scratch workspace. For URLs supplied in chat, pass each URL directly with `--url` (repeat the option for multiple URLs). Use `--urls-file` only when the file already exists or after actually creating it with one URL per line.

```sh
python3 scripts/ingest_urls.py screen \
  --url "$INPUT_URL" \
  --work-dir zotero-ingest-trade-001 \
  --collection-key "$RESOLVED_COLLECTION_KEY" \
  --collection-name "$RESOLVED_COLLECTION_NAME"
```

Replace `$INPUT_URL` with the actual supplied URL. Set `RESOLVED_COLLECTION_KEY` and `RESOLVED_COLLECTION_NAME` from the exact result of the collection lookup; never copy an example key or reuse a key from another run. If the name is ambiguous, ask the user and do not run the screen stage until the destination is resolved. If no collection was specified, omit the collection options. The screen stage writes `screening.json`, `research-queue.json`, and `manifest.json` inside the work directory. It calls only the local Zotero API and does not fetch the supplied pages.

Read `<work-dir>/research-queue.json` after screening. Do not call a browsing tool before the screen command has completed successfully and its research queue has been inspected. Browse only URLs listed in that queue. If it is empty, report the existing exact matches, duplicate inputs, and invalid URLs; do not browse or continue to create records for those inputs.

### 3. Inspect unresolved sources and perform title matching

Read `<work-dir>/research-queue.json`. For each queued URL:

- Inspect the supplied page using the available Codex browsing tools.
- Extract minimum identifying metadata: title, authors or issuing institution, date/year, DOI/ISBN/ISSN if present, canonical URL, likely publication type, and relevant venue/publisher/report details.
- Record field-level provenance in the format defined by `schemas/metadata-candidate.schema.json`.
- Search the local library by exact title and corroborating metadata, for example `python3 scripts/zotero_local.py search "Exact publication title" --json`. Use only documented CLI options.
- If an exact or probable record exists, include the matching item key and rationale in `zotero_match`. Do not create a candidate marked `no_match` when the title search was not performed.
- If the initial URL screen said `possible_match` but source inspection and title/identifier comparison establish that the Zotero record is a different work, preserve the original match in the review notes and update that URL's row in `screening.json` to `no_match` only with a concise evidence-based `resolution` note. Do not override unresolved matches.
- If sources conflict or are inaccessible, preserve the conflict and mark the candidate `needs_review` or `insufficient_evidence`.

Write `candidates.json` as one object containing a `candidates` array. Multiple source candidates for the same requested URL must use the same original `input_url`; each field's provenance identifies the actual source that supports it. Do not include exact existing records in the queue unless the user requests an audit.

### 4. Resolve, normalize, and profile the collection

```sh
python3 scripts/ingest_urls.py prepare \
  --work-dir zotero-ingest-trade-001 \
  --candidates candidates.json
```

This runs the offline metadata resolver and normalizer, then profiles the requested collection (or the whole library when no collection was specified). It writes `candidates.json`, `resolved.json`, `normalized.json`, `style-profile.json`, and updates `manifest.json`. It skips Better BibTeX export profiling for this Zotero-JSON-only workflow; an existing `.bib` file can be supplied with `--bib-file` as read-only contextual evidence if explicitly relevant.

Before proceeding, inspect `<work-dir>/normalized.json` and `<work-dir>/style-profile.json`. Use same-type examples and observed Zotero-native field conventions to refine field choices only where the source evidence supports them. Preserve provenance. Do not invent missing metadata or change bibliographic facts just to match a pattern. If you edit `normalized.json`, keep its schema and validation fields consistent; unresolved or inferred fields remain visible.

If the resolver or normalizer reports review status, do not suppress it. Investigate or keep the item in review.

### 5. Produce the proposed Zotero JSON and run preflight

```sh
python3 scripts/ingest_urls.py plan \
  --work-dir zotero-ingest-trade-001
```

This creates `<work-dir>/ingestion-plan.json` and `<work-dir>/preflight.json`. The plan is Zotero-JSON-only: it does not generate a BibTeX entry or citation key. Preflight uses the existing local API client to verify the destination, current duplicate candidates, supported item types, item-type fields, creator types, and field provenance. It never passes `--confirm`.

Read `<work-dir>/ingestion-plan.json` and `<work-dir>/preflight.json` and present a concise review to the user, including:
- destination collection name and key;
- input URLs already present or duplicated within the batch;
- proposed title, item type, authors, date, identifiers, and other populated fields for each `ready_to_create` record;
- evidence gaps, conflicts, possible duplicates, schema warnings, and items blocked from creation;
- the exact proposed Zotero JSON payloads.

Do not create records merely because the user initially asked to “add” them when they also requested to see the proposed changes. Show the plan first and obtain explicit approval of the exact records and destination.

### 6. Commit only after explicit approval

For a collection-targeted plan, after the user approves the reviewed payloads:

```sh
python3 scripts/zotero_create_from_plan.py \
  zotero-ingest-trade-001/ingestion-plan.json \
  --confirm --collection-key "$RESOLVED_COLLECTION_KEY"
```

For a plan targeting the library root, use `--confirm --library-root`. The destination acknowledgement must match the plan. Zotero must support local write authorization and the user must approve that authorization in Zotero. Never update or delete existing records. If any outcome is partial or uncertain, inspect Zotero before retrying.

## Other supported workflows

- Diagnostics: `python3 scripts/zotero_local.py diagnose --json`
- Library discovery: `list-items`, `list-collections`, `list-tags`, `get-item ITEM_KEY`, `children ITEM_KEY`
- URL screening only: `python3 scripts/zotero_local.py check-urls --url "$INPUT_URL" --json` (use the actual URL; repeat `--url` for multiple URLs, or use `--urls-file` with an existing file).
- Search: `search "exact phrase"`, `search --doi DOI`, `search --identifier IDENTIFIER`; use `--qmode everything` only for intentional indexed full-text searching.
- Full text: `fulltext ITEM_KEY` retrieves Zotero-indexed text only; it does not download PDFs or establish that a full paper was read.
- Export: `export --format bibtex|ris ...`; distinguish verified Better BibTeX keys from standard Zotero-generated keys.
- Bibliography and manuscript work: `sync-bib` and `insert-citation` preview by default and require explicit write flags.


### Rules for library, bibliography, and manuscript operations

- Use the default unpaginated Local API reads for full-library scans; the helper falls back to pagination when a response is incomplete. Use bounded reads only when the task requires them. Retrieve selected item keys in batches of up to 50, validating keys, retaining the requested order, and reporting missing items.
- Search bibliographic metadata on top-level items. For citation selection, prefer an explicit item key or exact DOI; an exact normalized title must identify a single record. Do not select a citation from an ambiguous title or author match. Report whether evidence came from metadata, an abstract, or indexed full text.
- Zotero item keys and citation keys are distinct. Prefer verified Better BibTeX keys. Standard Zotero BibTeX export keys are generated and may change; use `--allow-generated-keys` for `sync-bib` or `--allow-generated-key` for `insert-citation` only with the user's explicit acceptance. Never invent keys.
- Preview `sync-bib` and `insert-citation` and obtain approval of the exact paths, records, keys, and placeholder before `--write`. When a manuscript uses `references.bib`, synchronize it first if necessary and pass `--bib-file references.bib` to verify the key before inserting the citation. Replace exactly one placeholder. Bibliography synchronization preserves unrelated entries and refuses conflicting same-key content unless `--overwrite-existing` is explicitly authorized.
- `export` protects existing output files unless `--overwrite` is authorized. `import-records` previews BibTeX/RIS imports; review the records, skipped duplicates, and exact destination before `--confirm`. The command creates new records only and requires Zotero's own local write authorization. Check per-record success, unchanged, and failed results rather than treating HTTP success as proof of a complete import.
- Read `references/usage.md` for exact commands and flags. Do not simulate unavailable endpoints, citation keys, or extension features.

## Troubleshooting and tests

Read `references/troubleshooting.md` for Local API failures and `references/api-routes.md` before using less-obvious endpoints. Run offline tests with:

```sh
python3 -m unittest discover -s tests -v
```

Live integration tests are opt-in. The separately gated live write test creates one persistent synthetic record only in a verified dedicated test collection; see `tests/README.md`. Never import synthetic fixtures into a real collection automatically.

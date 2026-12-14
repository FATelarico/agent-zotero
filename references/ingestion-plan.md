# Reviewable Zotero/BibTeX ingestion plans

`scripts/ingestion_plan.py` combines normalized bibliographic records, optional duplicate-screening output, and an optional collection style profile into a reviewable JSON plan. It is deliberately offline and read-only: it does not call Zotero, browse URLs, write records, or edit manuscripts.

## Inputs

- **Normalized records**: one record, a list, or an object with `records`, `results`, or `normalized_records`, normally from `record_normalize.py`.
- **Duplicate screening** (`--screening-json`, optional): JSON results keyed by `input_url`, with a status such as `existing_exact`, `possible_match`, `no_match`, or `duplicate_in_batch`. If the normalized record already has `zotero_match`, that is used when no matching screening row is present.
- **Style profile** (`--style-profile`, optional): JSON from `style_profile.py`.
- **Destination**: `--collection-key` and optionally `--collection-name`. If no collection key is supplied, the plan targets the library root.

## Run

```bash
python3 scripts/ingestion_plan.py normalized.json \
  --screening-json url-screening.json \
  --style-profile /tmp/zotero-style-profile.json \
  --collection-key ABCD2345 --collection-name 'Trade networks' \
  --output /tmp/ingestion-plan.json
```

Omit `--collection-key` to use the library root. Use `--no-review-proposals` to avoid drafting proposals for items that require review. Use `--zotero-only` to include proposed Zotero JSON only and omit BibTeX entry drafts and citation-key proposals. The URL-to-Zotero orchestrator uses `--zotero-only`. The output file must not already exist; the script refuses to overwrite it.

## Review actions

- `ready_to_create`: normalized metadata is ready and the duplicate-screening status explicitly says `no_match`.
- `skip_existing`: a reliable existing-record match was reported.
- `skip_duplicate_in_batch`: an earlier candidate in the same plan already represents the same DOI/URL/title token.
- `needs_review`: a possible match, missing/inconclusive duplicate screening, unresolved metadata conflict, unsupported item type, or invalid candidate needs review.

The script may show draft payloads for `needs_review` items to help the user inspect them, but they are not eligible for writing. Use `--no-review-proposals` to suppress these draft payloads.

## Proposed Zotero item

`proposed_zotero_item` is a draft payload showing common Zotero field mappings, creators and the destination collection. It is not sent to Zotero. Item-type-specific field support must be validated against Zotero's item schema in a later implementation stage before using any payload for creation.

## Proposed BibTeX

`proposed_bibtex` is a draft entry when BibTeX preview is enabled. In `--zotero-only` mode it is `null` and no citation key is proposed. It uses the supplied style profile's field frequencies/order when an applicable profile is available, then falls back to conservative defaults. If a verified existing citation key is explicitly provided with `citation_key_status: "verified_existing"`, that key is preserved. Otherwise, a deterministic proposed key is generated and labelled `proposed_generated`; it is **not** claimed to be a verified Better BibTeX key. A future write stage should obtain a real Better BibTeX key after creation or import and reconcile the `.bib` file accordingly.

## Safety and limitations

- No network access and no Zotero writes.
- No manuscript changes.
- Existing exact matches are not proposed for recreation.
- Similar titles or a `possible_match` are not automatically accepted as duplicates.
- Generated keys can differ from the user's Better BibTeX rules; they are clearly marked.
- Zotero item payload mapping is provisional and should be validated before implementation of authorized writes.
- The plan is a review artifact, not a command to commit changes.

Exit codes: `0` if every item is ready or intentionally skipped; `2` if any item needs review; `3` for malformed input or output errors.

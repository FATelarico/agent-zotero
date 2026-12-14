# Authorized Zotero JSON output from a review plan

`scripts/zotero_create_from_plan.py` is the single write path for the URL-ingestion workflow. It consumes a reviewed JSON ingestion plan and uses the existing `zotero_skill.api.ZoteroClient`; it does not implement a second HTTP client and does not generate or modify BibTeX.

## 1. Read-only preflight

Run this first:

```bash
python3 scripts/zotero_create_from_plan.py /tmp/ingestion-plan.json
```

The preflight requires a running Zotero Desktop Local API because it:
- verifies the planned destination collection still exists;
- validates every eligible proposed item against the local `itemTypes`, `itemTypeFields?itemType=...`, and `itemTypeCreatorTypes?itemType=...` schema endpoints;
- requires source provenance for every populated bibliographic field;
- rechecks current top-level library items for exact DOI duplicates and possible URL/title matches;
- validates the destination collection assignment;
- reports the exact JSON payloads it would submit.

The command does not write anything without `--confirm`.

## 2. Commit after reviewing the preflight

For a plan targeting a collection:

```bash
python3 scripts/zotero_create_from_plan.py /tmp/ingestion-plan.json \
  --confirm --collection-key ABCD2345
```

The collection key must match the plan exactly. This is an additional destination acknowledgement; it does not override the plan's destination.

For a plan targeting the library root:

```bash
python3 scripts/zotero_create_from_plan.py /tmp/ingestion-plan.json \
  --confirm --library-root
```

A commit requests Zotero's local write authorization through the existing API client. This requires a compatible Zotero version (Zotero 10+) and user approval. The existing client performs version-guarded writes and reports per-item results.

## Eligibility and duplicate handling

Only plan items with all of the following are eligible:
- `recommended_action == "ready_to_create"`;
- `metadata_status == "ready"`;
- `duplicate_status == "no_match"`;
- `validation.is_valid == true`, no blocking issues, and no conflicts;
- a proposed Zotero JSON object;
- field-level provenance for all populated bibliographic fields, with a source URL and evidence.

Notes, attachments and annotations are not accepted by this bibliography URL-ingestion writer.

Immediately before writing, the script rechecks the whole local library:
- exact DOI match: skipped as an existing record;
- normalized URL match: blocked for review;
- exact title match with matching year and first author: blocked for review;
- exact title alone: blocked for review.

It also checks the current batch for duplicates. A possible match is not automatically merged or silently skipped as if identity were proven. Existing records are never updated or deleted.

## Schema validation

The script validates item types against `itemTypes`, item fields against `itemTypeFields?itemType=...`, and creator roles against `itemTypeCreatorTypes?itemType=...`. It deliberately does not call `/items/new`, which is not implemented by Zotero's Local API. Unknown fields, unsupported creator roles, invalid creator shapes, missing provenance, or destination mismatches block the entire write before any item is submitted.

If Zotero's schema endpoints are unavailable, the script fails closed rather than guessing allowed fields.

## Results and exit codes

JSON is always printed to stdout. Each record receives a status such as `would_create`, `created`, `skip_existing`, `needs_review_duplicate`, `needs_review_duplicate_in_batch`, `skipped_plan_review`, or `failed`.

- `0`: preflight succeeded or write results were fully successful, with no review-blocking item statuses.
- `2`: one or more records were skipped for review or were found to need review.
- `3`: malformed plan, invalid payload, missing provenance, or destination mismatch.
- `4`: local API/schema/destination error before a write.
- `5`: partial, failed, or uncertain write result; inspect Zotero before retrying.

A lost or malformed write response may leave the outcome uncertain. Inspect the library before retrying; do not blindly resubmit the same plan.

## Privacy and boundaries

- All API calls go through the existing local-only Zotero client.
- No URL browsing, external metadata lookup, Web API credentials, or external services are used.
- The BibTeX proposal embedded in the plan is ignored by this command.
- No manuscript or `.bib` file is read or modified.
- No record is updated or deleted.


## Zotero API references

- [Item type and field requests](https://www.zotero.org/support/dev/web_api/v3/types_and_fields) documents `/items/new?itemType=...` and `/itemTypeCreatorTypes?itemType=...`.
- [Write requests](https://www.zotero.org/support/dev/web_api/v3/write_requests) documents item creation and the editable JSON format. This skill uses the existing client's local-only, version-guarded write implementation.


The local item/field endpoints are documented in [Zotero Item Type/Field Requests](https://www.zotero.org/support/dev/web_api/v3/types_and_fields); the Local API's supported subset is described in [Zotero Local API](https://www.zotero.org/support/dev/web_api/v3/local_api).

The local creation response may represent an entry under `successful` as an item key string or as an item-shaped object. Both forms are accepted when mapping results back to proposed records; the live integration test then fetches the returned key to verify the created item.

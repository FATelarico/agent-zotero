# Metadata resolution and normalization

This stage consumes the provenance-aware candidates produced by Codex during source inspection. It is deliberately offline: it does not fetch URLs, call external metadata services, query Zotero, or write library records.

## Responsibilities

- `metadata_resolve.py` reconciles candidate records for the same `input_url`.
- `record_normalize.py` cleans and validates a resolved candidate into a canonical intermediate record.
- Codex remains responsible for contextual source evaluation: deciding which source is authoritative for the particular publication and explaining material disagreements.

Do not treat the source-priority heuristic in the resolver as a substitute for scholarly judgement. A conflict on title, date, author list, DOI, ISBN, or ISSN must remain visible and keeps the result in `needs_review`, even if one source is preferred for display.

## Candidate input

`metadata_resolve.py` accepts:
- a single candidate JSON object;
- a JSON array of candidates for one or more input URLs; or
- an object containing `"candidates": [...]`.

Every candidate uses the shape described in `schemas/metadata-candidate.schema.json`. To reconcile several sources for one supplied URL, each candidate must have the same `input_url`, while `field_provenance[field].source_url` identifies the actual page that supports that field.

Example:

```json
{
  "candidates": [
    {
      "schema_version": "1.0",
      "input_url": "https://publisher.example/paper",
      "canonical_url": "https://publisher.example/paper",
      "status": "ready",
      "item_type": "journalArticle",
      "fields": {
        "title": "A Test Paper",
        "doi": "10.5555/example.1"
      },
      "field_provenance": {
        "title": {
          "source_url": "https://publisher.example/paper",
          "source_type": "publisher",
          "verification_status": "verified",
          "evidence": "Title displayed on the publisher landing page."
        },
        "doi": {
          "source_url": "https://publisher.example/paper",
          "source_type": "publisher",
          "verification_status": "reported",
          "evidence": "DOI listed in publication metadata."
        }
      },
      "warnings": []
    }
  ]
}
```

## Run the resolver

```bash
python3 scripts/metadata_resolve.py candidates.json --output resolved.json
```

Or pipe JSON through standard input:

```bash
cat candidates.json | python3 scripts/metadata_resolve.py -
```

Exit codes:
- `0`: every output record is `ready`;
- `2`: output was produced but at least one record needs review or has insufficient evidence;
- `3`: invalid input or I/O/JSON error.

When several candidate sources disagree, the resolver ranks them using field-specific source priorities and the declared verification status. It keeps chosen and alternative values, source provenance, and a conflict classification. It never discards the conflict. Conflicting identifiers always require review.

## Run the normalizer

```bash
python3 scripts/record_normalize.py resolved.json --output normalized.json
```

The normalizer:
- standardizes whitespace and Unicode normalization;
- normalizes DOI prefixes and URL tracking parameters conservatively;
- preserves meaningful URL query parameters and path case;
- normalizes ISO-like dates and derives a year only when the date makes it unambiguous;
- maps common publication-type labels to known Zotero item types;
- converts author objects to a stable `creators` representation while keeping corporate names literal;
- identifies missing titles, unknown item types, invalid identifiers, date/year conflicts and unresolved metadata conflicts.

The output is a canonical intermediate record, **not yet a Zotero API item payload**. Mapping to Zotero's item-type-specific field schema and rendering BibTeX are separate later steps. Do not write this JSON directly to Zotero.

## Important limits

- Source ranking is a conservative heuristic, not a universal statement that one source is always authoritative.
- Dates such as `03/04/2020` are ambiguous and are not guessed into ISO format.
- Author strings are retained as literal names rather than guessed into given/family names. Codex should provide `first_name` and `last_name` only when the source supports that split.
- Unknown item types are not silently mapped to webpages.
- `ready` means structurally plausible and free of detected conflicts; it does not guarantee every optional field is complete or prove that the full text was read.
- Neither command accesses the network or changes Zotero or manuscript files.

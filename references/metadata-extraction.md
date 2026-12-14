# Codex metadata extraction and title matching

This workflow is for URL-driven bibliographic ingestion. Codex performs source inspection and contextual metadata reconciliation; the local Python helper performs deterministic Zotero queries, validation, and output generation.

## Required sequence

### 1. Run early URL/identifier screening

Before browsing, pass all supplied URLs to the existing `check-urls` command when available. Use JSON output. Do not treat a normalized URL match as definitive publication identity unless the record's metadata corroborates it.

Classify each URL as:
- `existing_exact`: a reliable identifier such as DOI matches an existing record.
- `possible_match`: URL or other evidence suggests a match but does not establish identity.
- `duplicate_in_batch`: the same normalized URL or reliable identifier occurs elsewhere in the submitted batch.
- `no_match`: no existing record has been identified.
- `invalid_url`: the input is not a supported absolute HTTP(S) URL.

Skip expensive source research for `existing_exact` items unless the user asks to audit or enrich them. Do not modify an existing record as part of duplicate screening.

### 2. Inspect sources and extract minimum identifying metadata

For every unresolved URL, use the browsing or page-inspection tools actually available in the current Codex runtime. Do not assume that Python scripts can invoke Codex's browsing tools.

Inspect the supplied page first. If necessary and available, consult an authoritative publisher, DOI landing page, institutional repository, or official publication record. Extract at least:
- title;
- authors or issuing institution;
- publication date/year;
- DOI or other persistent identifier, if present;
- canonical URL;
- publication type;
- journal/book/conference/report details relevant to the source;
- provenance for each field and any conflicts.

Use `schemas/metadata-candidate.schema.json` for the structured candidate format. Every field that has a value must have a provenance entry. Also include `field_provenance.item_type` for the proposed Zotero item type; the guarded writer requires evidence for both the title and item type. Provenance should identify the source URL, source type, verification status, and concise supporting evidence. Keep evidence excerpts short; do not copy large sections of copyrighted text.

Do not invent missing fields. Use `null` or omit optional fields when the source does not establish them. Distinguish a value inferred from context from one explicitly stated by the source. If sources disagree, retain the conflict and mark the candidate `needs_review`.

External services may be queried for public metadata when appropriate, but never send Zotero records, collection contents, private notes, or the library-derived style profile to an external service. If browsing is unavailable or a page cannot be accessed, report that limitation and do not claim the metadata was verified.

### 3. Search Zotero by title and corroborating metadata

After extracting the minimum identifying metadata, search the local Zotero library before resolving non-essential fields or building a style profile.

Use the helper's existing `search` command and its documented `--help` / `references/usage.md` syntax. Do not invent CLI flags. Search the exact title first where supported, then compare candidate records using:
1. DOI or another reliable identifier;
2. exact title plus matching authors;
3. exact title plus publication year and corroborating venue/publisher;
4. normalized title similarity as a candidate-generation aid only.

Do not call two records duplicates solely because their titles are similar. Titles may be shared by distinct works, translations, editions, preprints, corrections, and reports. Conflicting identifiers or materially different publication details require review.

Return one of:
- `existing_exact`: identity established by a reliable identifier;
- `possible_match`: candidate record needs user review;
- `no_match`: no sufficiently similar record found;
- `needs_review`: metadata conflict or insufficient evidence prevents a reliable decision.

When a probable match exists, show its Zotero item key and relevant bibliographic fields. Ask whether to reuse it, enrich it, or create a separate record when the decision is ambiguous. Enrichment is a separate write operation and requires explicit authorization.

### Output contract

For each URL, return:
- original URL and canonical URL;
- early screening result;
- structured metadata candidate;
- source/provenance summary;
- Zotero search results and matching rationale;
- unresolved fields and warnings;
- recommended next action.

Do not profile collection style or prepare final Zotero/BibTeX output until this title/identifier matching stage is complete. Existing records should normally short-circuit the workflow.

## Safety and scope

This workflow is read-only. It must not create, update, move, or delete Zotero records. Do not modify manuscripts. Later ingestion stages must separately preview proposed Zotero JSON/BibTeX and require explicit confirmation for library writes.

# Collection-aware Zotero style profiling

Use `scripts/style_profile.py` after URL/title duplicate screening and metadata normalization, when the candidate's likely Zotero item type is known. The profiler is read-only and uses the existing local-only Zotero client.

## Choose the reference corpus

- With `--collection-key KEY`, profile records assigned to that collection.
- With `--include-subcollections`, include records from its descendant collections as well.
- Without a collection key, profile the whole library.
- `--target-item-type` creates a focused comparator section. Prefer the same type first; related types are supporting evidence only.
- `--bib-file references.bib` profiles that file independently. It is never edited.

## Run

Profile a collection, focusing on institutional reports and comparing its native Zotero metadata, Better BibTeX export and an existing bibliography:

```bash
python3 scripts/style_profile.py \
  --collection-key ABCD2345 \
  --target-item-type report \
  --bib-file references.bib \
  --output /tmp/zotero-style-profile.json
```

Include subcollections:

```bash
python3 scripts/style_profile.py \
  --collection-key ABCD2345 \
  --include-subcollections \
  --target-item-type journalArticle
```

Use the whole library when no collection is specified:

```bash
python3 scripts/style_profile.py \
  --target-item-type journalArticle \
  --output /tmp/zotero-library-style-profile.json
```

For a faster profile that skips Zotero/Better BibTeX BibTeX export:

```bash
python3 scripts/style_profile.py --collection-key ABCD2345 --skip-bibtex-export
```

The output is JSON. By default, it is printed to standard output. If `--output` is specified, the script refuses to overwrite an existing file. The exit code is 0 when the selected corpus has bibliographic records, 2 when the corpus is empty, and the existing Zotero helper's error code (or 4) on errors.

## Three independent style layers

### 1. Zotero-native metadata

Field frequencies are calculated from raw top-level records, grouped by Zotero item type. Examples show keys, titles, creators, selected style-relevant values and present field names. Abstracts, notes and full text are deliberately excluded from examples.

Field frequency is descriptive. It is not a schema: low-frequency fields can still be required for a specific item type.

### 2. Better BibTeX / BibTeX export

The profiler uses the existing bibliography exporter. When the Better BibTeX export path returns verified persistent keys, it labels the profile accordingly. If it falls back to Zotero's standard BibTeX translator, generated keys are explicitly marked unstable and must not be treated as verified Better BibTeX keys.

Export field frequencies and entry types are profiled independently from Zotero-native field frequencies. The profiler does not infer a universal citation-key formula from a few examples.

### 3. Supplied `references.bib`

If `--bib-file` is provided, the existing BibTeX parser profiles entry types, field frequencies, key examples and selected field values from that file. This profile describes the file's current conventions, which may differ from the Zotero translator's output. The file is read-only.

## How Codex should use the profile

1. Prefer same-item-type records from the requested collection.
2. If there are too few examples, consider the related item types listed under `relevant_comparators`; state when the sample is sparse.
3. Use observed field frequencies and examples as conventions, not rules that override factual accuracy or item-type requirements.
4. Keep Zotero-native fields, Better BibTeX export fields, and supplied `.bib` conventions distinct.
5. Do not send the profile, record examples, collection names, or other library-derived information to external services.
6. Do not use the profile as a duplicate detector or as evidence that a source's metadata is correct.
7. Profiling never writes to Zotero and never modifies the supplied bibliography.

## Notes and limitations

- The target collection is the style corpus by default; a separate style corpus option is intentionally not introduced in this first version.
- Standalone notes and attachments are excluded from bibliographic style statistics, while standalone books, reports, articles, webpages and other bibliographic item types remain eligible.
- Better BibTeX may be absent or unable to export some items. The native profile remains available and the export warning is retained.
- Citation-key samples are examples only. No key-generation rule is guaranteed by this profiler.

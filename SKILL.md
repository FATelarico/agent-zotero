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

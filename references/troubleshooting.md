# Troubleshooting

Run `diagnose --json` first. It is read-only and never starts or restarts Zotero.

| Symptom | Likely meaning | Action |
| --- | --- | --- |
| Connection refused / timeout on `localhost:23119` | Zotero is not running, the Local API listener is unavailable, or this Codex runtime cannot reach the desktop session. | Start Zotero Desktop yourself, then enable Settings > Advanced > “Allow other applications on this computer to communicate with Zotero”. Rerun diagnostics. |
| HTTP 403 | The local API preference is disabled or the service forbids the request. | Enable the preference in Zotero; do not try Web API credentials as a fallback. |
| API root responds but `/items`, `/collections`, or `/tags` returns 404/501 | Unsupported route, non-Zotero service on the port, or a version mismatch. | Compare the exact route with `references/api-routes.md` and the official Local API documentation. |
| Item GET returns 404 | The key does not identify an item in the local user's library, or the item was removed. | Verify the Zotero item key. Do not substitute a BibTeX citation key. |
| Full-text GET returns 404 | The attachment is missing or Zotero has not indexed full text for it. | Inspect the attachment metadata in Zotero and allow Zotero to index it. The helper does not download PDFs. |
| Full-text endpoint returns 405/501 | The running version does not support the endpoint. | Report the limitation; do not claim to have read the paper. |
| Better BibTeX reports not detected | The extension is not installed/enabled, or its JSON-RPC route is unavailable. | Enable/install Better BibTeX if stable citation keys are needed. Standard Zotero BibTeX exports can generate nonpersistent keys. |
| `sync-bib` refuses because stable keys are missing | Better BibTeX did not return keys for every selected item. | Enable Better BibTeX, or explicitly accept generated keys with `--allow-generated-keys`. |
| Import write authorization fails | Zotero version may be older than 10, the local API write key was denied, or the server ID changed. | Do not retry blindly. Review the message and Zotero's authorization prompt; no Web API key is applicable. |
| Import returns per-record failures | Zotero rejected some items or a batch. | Inspect `result.failed` and `result.successful`; report partial completion exactly. Fix invalid field/type mappings before retrying only the failed records. If `outcome_uncertain` is true, inspect Zotero for that batch before retrying because the request may have been processed without a usable response. |
| BibTeX import reports unmapped fields or crossref | The helper uses a conservative mapping rather than Zotero's full import translators. | For fidelity-critical imports, use Zotero's own Import UI, then inspect the resulting metadata. |
| `insert-citation` reports multiple matches | The title or DOI is not unique in the local library. | Use the exact Zotero item key after manually checking the record. |
| File write refused or conflict reported | Existing output would be overwritten or a citation key maps to different BibTeX content. | Review the diff/conflicting key; pass `--overwrite`, `--write`, or `--overwrite-existing` only when the user authorizes that exact change. |

The helper does not read Zotero's SQLite database, scan the Zotero profile, expose local file paths, send library data externally, or alter API preferences. If the local API is unavailable in the current environment, report that integration was not verified and provide the exact local setup needed.

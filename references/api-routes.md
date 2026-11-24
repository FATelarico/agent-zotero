# Zotero Local API route notes

Primary documentation:

- Zotero Local API: https://www.zotero.org/support/dev/web_api/v3/local_api
- API basics, resources, query parameters, and item export formats: https://www.zotero.org/support/dev/web_api/v3/basics
- Write requests (Zotero 10+ local API): https://www.zotero.org/support/dev/web_api/v3/write_requests
- Indexed full-text content: https://www.zotero.org/support/dev/web_api/v3/fulltext_content
- Better BibTeX JSON-RPC: https://retorque.re/zotero-better-bibtex/exporting/json-rpc/

The helper pins all Zotero API calls to `http://localhost:23119/api/` and `users/0` (the local user's library). It disables environment-configured proxies, rejects redirects, and validates every request and pagination URL. It never uses `https://api.zotero.org`, credentials for the Web API, or remote fallbacks.

## Read endpoints used

| Purpose | Route | Notes |
| --- | --- | --- |
| Detect API/version | `GET /api/` | Read `Zotero-API-Version`, `Zotero-Schema-Version`, and (Zotero 10+) `Zotero-Server-ID` headers. The body need not be JSON. |
| All item records | `GET /api/users/0/items` | Includes child attachments and notes; supports `q`, `qmode`, `itemType`, `tag`, `itemKey`, `limit`, and `start`. `itemKey` accepts up to 50 comma-separated item keys per request. Used when an explicit `qmode=everything` search needs indexed attachment-text matches. |
| Top-level items | `GET /api/users/0/items/top` | Used for bibliographic metadata searches, year filters, identifier fallbacks, library scans, and duplicate checks to avoid scanning child attachment/note records. The collection equivalent is `/collections/{collectionKey}/items/top`. |
| One item | `GET /api/users/0/items/{itemKey}` | Zotero item key is not a BibTeX citation key. |
| Child records | `GET /api/users/0/items/{itemKey}/children` | Includes child attachment and note metadata. |
| Collections | `GET /api/users/0/collections`, `GET /api/users/0/collections/{collectionKey}` | Collection records include `parentCollection`; helper builds paths. |
| Items in collection | `GET /api/users/0/collections/{collectionKey}/items` | Includes child records; reserved for workflows that explicitly need attachments/notes. Bibliography export uses the `/items/top` variant to avoid retrieving children unnecessarily. |
| Tags | `GET /api/users/0/tags` | Tag metadata may include `meta.numItems`. |
| Indexed full text | `GET /api/users/0/items/{attachmentKey}/fulltext` | `attachmentKey` must identify an attachment with indexed text. A 404 means no text was found or the attachment is missing. The helper never fetches the attachment binary. |
| Search within a saved search | `/api/users/0/searches/{searchKey}/items` | Documented local-only route; not currently exposed as a dedicated CLI command. |

## Early URL duplicate screening

The `check-urls` command normalizes supplied HTTP(S) URLs locally and extracts DOI/ISBN identifiers only where their presence is explicit or checksum-valid. It first checks the input batch for repeated normalized URLs or identifiers, then queries `/users/0/items/top` with local quicksearch for identifiers and URLs. Exact DOI/ISBN matches are distinguished from URL-only candidates. URL-only matches remain `possible_match` for review because the same URL can serve changed content or have conflicting identifiers. If targeted searches find no match, the command makes one shared unpaginated `/users/0/items/top` fallback scan for all unresolved URLs. It does not fetch the supplied web pages, use external services, perform title-based matching, or modify Zotero records.

## Search and pagination

- `q` defaults to Zotero's `titleCreatorYear` quicksearch. `qmode=everything` broadens local quicksearch and includes indexed full text where Zotero supports it. The local implementation can return different results from the Web API.
- `itemType` and `tag` accept Zotero's documented boolean search syntax. Repeated `tag` parameters are ANDed by Zotero.
- Year filtering is performed locally on returned item dates because there is no dedicated year query parameter in the item search API.
- Metadata-only searches use `/items/top` (or `/collections/{collectionKey}/items/top`) so child attachment/note records are not scanned. Explicit free-text searches with `qmode=everything` use `/items` to retain indexed attachment-text results. DOI and generic identifier searches first query local quicksearch, then verify exact local metadata equality; only when no exact candidate is found do they scan top-level metadata as a fallback. Generic identifiers include DOI, ISBN, ISSN, URL, archive/accession/report identifiers, and explicitly labeled Extra-field values. The helper does not invent or remotely resolve identifiers.
- Local API results are not paginated by default, but `limit`, `start`, `Total-Results`, and `Link` headers are supported. The helper's `fetch_all()` now omits `limit` and `start` by default, so a full-library read normally uses one request. If the response explicitly indicates that it is partial (`Link: rel="next"` or `Total-Results` greater than the returned count), it continues with safe local pagination. Passing `page_size` or `max_items` opts into bounded pagination. The helper follows pagination links only when they remain on the same loopback host, port 23119, and `/api/` path. It does not follow redirects.
- `format=bibtex` and `format=ris` are item export formats; export requests are chunked to at most 50 item keys. Zotero's standard BibTeX exporter may generate keys at export time. Those keys are not equivalent to persistent Better BibTeX keys.
- Selected-item retrieval uses the same documented `itemKey` parameter in batches of at most 50. Results are reordered to match the requested keys; invalid keys are rejected before any request, and missing keys are reported together rather than silently omitted. Duplicate requested keys are fetched once.

## Better BibTeX optional endpoints

The extension exposes `POST http://localhost:23119/better-bibtex/json-rpc`.

- `api.ready` reports Zotero and Better BibTeX versions.
- `item.citationkey` resolves existing citation keys for Zotero item keys.
- `item.export` exports by citation key using the `Better BibTeX` translator.

The helper uses these routes only when the extension responds. It does not create or regenerate keys. If the extension is unavailable or returns no key, the helper reports that limitation and does not pretend a generated Zotero key is a verified persistent key.

## Write endpoints and safeguards

Local writes are supported in Zotero 10+ and require a local API key granted at runtime. The helper's write surface is intentionally restricted to:

1. `POST /api/local/authorize` after `--confirm`, with `Zotero-Server-ID`.
2. `POST /api/users/0/items` to create items only, after a dry run and explicit `--confirm`.

It does not expose `PUT`, `PATCH`, or `DELETE` for Zotero records, and it never silently modifies or removes existing items. Before each item-create batch, the helper reads `Last-Modified-Version` and sends it as `If-Unmodified-Since-Version`, in addition to `Zotero-Server-ID` and the local `Zotero-API-Key`. If the version header is missing or the precondition fails, it stops rather than making an unguarded write. Import is batched at 50 records per request; Zotero may show an authorization prompt for each batch. The actual per-record `successful`, `unchanged`, and `failed` response is preserved in the result.

BibTeX/RIS import is implemented as a conservative field mapping into Zotero's documented editable JSON object schema, not as Zotero's full translator import engine. Unsupported BibTeX/RIS fields, BibTeX string macros, and crossrefs are reported rather than claimed to be fully imported. Incoming BibTeX keys are recorded as `Imported BibTeX key` provenance in Extra; they are not assigned as Zotero item keys or asserted to be Better BibTeX keys. For complete Zotero translator semantics, use Zotero's own import UI when the mapping warnings are unacceptable.

"""Command-line parser, orchestration, output formatting, and process entry point."""
from __future__ import annotations

from .common import *
from .api import *
from .bibliography import *
from .manuscript import *
from .dedup import *

def _parse_output_json(data: Any, *, command: str, warnings: Sequence[str] | None = None) -> dict[str, Any]:
    return {"ok": True, "command": command, "data": data, "warnings": list(warnings or [])}
def _add_json_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="Emit a machine-readable JSON envelope.")
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read Zotero Desktop through its local API; writes are guarded.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("diagnose", help="Read-only API, endpoint, process, and Better BibTeX diagnostics.")
    _add_json_flag(p)

    p = sub.add_parser("list-items", help="List and normalize bibliographic items.")
    p.add_argument("--limit", type=int, default=25)
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--all", action="store_true", dest="all_records")
    p.add_argument("--collection-key")
    p.add_argument("--tag", action="append", default=[])
    p.add_argument("--query")
    p.add_argument("--qmode", choices=("titleCreatorYear", "everything"), default="titleCreatorYear")
    p.add_argument("--item-type")
    p.add_argument("--year")
    _add_json_flag(p)

    p = sub.add_parser("list-collections", help="List collections and subcollections with full paths.")
    _add_json_flag(p)

    p = sub.add_parser("list-tags", help="List tags in the local library.")
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--all", action="store_true", dest="all_records")
    _add_json_flag(p)

    p = sub.add_parser("get-item", help="Retrieve one item's normalized metadata.")
    p.add_argument("item_key")
    _add_json_flag(p)

    p = sub.add_parser("children", help="List child notes and attachments for an item.")
    p.add_argument("item_key")
    _add_json_flag(p)

    p = sub.add_parser("check-urls", help="Screen URLs for existing Zotero records and duplicates within an input batch; read-only.")
    url_source = p.add_mutually_exclusive_group(required=True)
    url_source.add_argument("--url", action="append", help="URL to screen; may be repeated.")
    url_source.add_argument("--urls-file", help="UTF-8 text file with one URL per line; blank lines and # comments are ignored.")
    _add_json_flag(p)

    p = sub.add_parser("search", help="Search by title/author, DOI, tag, collection, type, or year.")
    p.add_argument("query", nargs="?")
    p.add_argument("--doi")
    p.add_argument("--identifier", help="Exact local metadata identifier such as ISBN, ISSN, PMID, arXiv ID, or URL.")
    p.add_argument("--item-type")
    p.add_argument("--tag", action="append", default=[])
    p.add_argument("--collection-key")
    p.add_argument("--year")
    p.add_argument("--qmode", choices=("titleCreatorYear", "everything"), default="titleCreatorYear")
    p.add_argument("--limit", type=int, default=25)
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--all", action="store_true", dest="all_records")
    _add_json_flag(p)

    p = sub.add_parser("fulltext", help="Retrieve indexed full text for one item or its attachment children.")
    p.add_argument("item_key")
    _add_json_flag(p)

    p = sub.add_parser("duplicates", help="Identify likely duplicate top-level bibliographic records.")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("incomplete", help="Find bibliographic records missing important metadata.")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("export", help="Export selected records to BibTeX or RIS.")
    p.add_argument("--item-key", action="append", default=[])
    p.add_argument("--collection-key")
    p.add_argument("--all", action="store_true", dest="all_items")
    p.add_argument("--format", choices=("bibtex", "ris"), required=True)
    p.add_argument("--output")
    p.add_argument("--overwrite", action="store_true")
    p.add_argument("--allow-generated-keys", action="store_true")
    _add_json_flag(p)

    p = sub.add_parser("sync-bib", help="Merge selected Zotero records into a manuscript's references.bib without silent overwrites.")
    p.add_argument("--item-key", action="append", default=[])
    p.add_argument("--collection-key")
    p.add_argument("--all", action="store_true", dest="all_items")
    p.add_argument("--output", required=True)
    p.add_argument("--write", action="store_true", help="Commit the merge; without this flag, preview only.")
    p.add_argument("--overwrite-existing", action="store_true", help="Replace differing entries with the same key.")
    p.add_argument("--allow-generated-keys", action="store_true")
    _add_json_flag(p)

    p = sub.add_parser("insert-citation", help="Replace exactly one placeholder with a verified citation.")
    p.add_argument("--file", required=True)
    p.add_argument("--placeholder", required=True)
    selector = p.add_mutually_exclusive_group(required=True)
    selector.add_argument("--item-key")
    selector.add_argument("--doi")
    selector.add_argument("--identifier", help="Exact identifier other than Zotero item key, e.g. ISBN or PMID.")
    selector.add_argument("--title")
    selector.add_argument("--author")
    p.add_argument("--style", choices=("latex", "markdown"), default="latex")
    p.add_argument("--write", action="store_true", help="Commit the exact one-placeholder replacement; without this flag, preview only.")
    p.add_argument("--allow-generated-key", action="store_true")
    p.add_argument("--bib-file", help="Optional references.bib to verify contains the selected citation key before manuscript editing.")
    _add_json_flag(p)

    p = sub.add_parser("import-records", help="Safely import BibTeX or RIS records into Zotero; dry-run unless --confirm is supplied.")
    p.add_argument("--file", required=True)
    p.add_argument("--format", choices=("bibtex", "ris"))
    destination = p.add_mutually_exclusive_group(required=True)
    destination.add_argument("--collection-key")
    destination.add_argument("--library-root", action="store_true")
    p.add_argument("--confirm", action="store_true", help="Commit the reviewed import and request Zotero's local write authorization.")
    _add_json_flag(p)

    return parser
def _print_human(command: str, data: Any, warnings: Sequence[str] = ()) -> None:
    if warnings:
        for warning in warnings:
            print(f"WARNING: {warning}", file=sys.stderr)
    if command == "export" and isinstance(data, dict) and "content" in data:
        print(data["content"], end="")
        if data.get("output_path"):
            print(f"Exported {data.get('count', 0)} items to {data['output_path']}", file=sys.stderr)
        return
    if command == "fulltext" and isinstance(data, dict):
        attachments = data.get("attachments", [])
        if not attachments:
            print(f"No indexed full text available for Zotero item {data.get('item_key')}.")
        for attachment in attachments:
            print(f"Item {attachment.get('parent_item_key') or data.get('item_key')} / attachment {attachment.get('attachment_key')}: {attachment.get('status')}")
            if attachment.get("content"):
                print(attachment["content"])
        return
    if command == "check-urls" and isinstance(data, dict):
        print(f"Screened {data.get('input_count', 0)} URL(s); {data.get('unique_valid_url_count', 0)} unique valid URL(s).")
        print(f"Quicksearch calls: {data.get('quicksearch_calls', 0)}; full-library fallback scan: {'yes' if data.get('full_library_scan_used') else 'no'}.")
        for record in data.get("records", []):
            status = record.get("status", "unknown")
            print(f"[{status}] #{record.get('index')}: {record.get('input_url')}")
            if record.get("reason"):
                print(f"  Reason: {record['reason']}")
            if record.get("duplicate_of_index"):
                print(f"  Duplicate of input #{record['duplicate_of_index']} (library result: {record.get('duplicate_of_status') or 'pending'}).")
            for match in record.get("matches", []):
                print(f"  Zotero: {match.get('title') or '[untitled]'} [{match.get('item_key') or 'no-key'}] via {match.get('match_type')}")
        return
    if command == "list-items" or command == "search" or command in {"duplicates", "incomplete", "children"}:
        records = data.get("items", data.get("duplicates", data.get("records", []))) if isinstance(data, dict) else data
        if command == "children" and isinstance(data, dict):
            records = data.get("children", [])
        if command == "duplicates" and isinstance(data, dict):
            records = data.get("duplicates", [])
        if command == "incomplete" and isinstance(data, dict):
            records = data.get("records", [])
        if isinstance(records, list):
            print(f"{len(records)} result(s)")
            for record in records:
                if not isinstance(record, Mapping):
                    print(str(record))
                    continue
                title = record.get("title") or record.get("existing_title") or "[untitled]"
                key = record.get("item_key") or record.get("existing_item_key") or "no-key"
                authors = "; ".join(record.get("authors", [])) if isinstance(record.get("authors"), list) else ""
                year = record.get("year") or "n.d."
                doi = record.get("doi") or ""
                print(f"- {title} [{key}] ({year}) {authors}".rstrip())
                if doi:
                    print(f"  DOI: {doi}")
            return
    print(json.dumps(data, ensure_ascii=False, indent=2))
def run_command(args: argparse.Namespace, client: ZoteroClient) -> tuple[Any, list[str]]:
    command = args.command
    warnings: list[str] = []
    if command == "diagnose":
        return diagnose(client), warnings
    if command == "list-items":
        params: dict[str, Any] = {}
        if args.query:
            params.update({"q": args.query, "qmode": args.qmode})
        if args.item_type:
            params["itemType"] = args.item_type
        if args.tag:
            params["tag"] = args.tag
        include_children = bool(args.query and args.qmode == "everything")
        path = _items_endpoint(args.collection_key, include_children=include_children)
        needs_all = args.all_records or bool(args.year)
        records, total = _get_page_records(client, path, params, limit=args.limit, start=args.start, all_records=needs_all)
        if args.year:
            records = [record for record in records if _raw_item_year(record) == str(args.year)]
            if needs_all:
                total = len(records)
        return {"items": client.enrich_normalized(records), "total_results": total, "returned": len(records), "start": args.start, "complete_scan": needs_all}, warnings
    if command == "check-urls":
        urls = list(args.url or []) if args.url else read_urls_file(args.urls_file)
        return screen_urls(client, urls), warnings
    if command == "list-collections":
        return {"collections": collection_paths(client.fetch_all(f"{LIBRARY_PREFIX}/collections"))}, warnings
    if command == "list-tags":
        path = f"{LIBRARY_PREFIX}/tags"
        if args.all_records:
            records = client.fetch_all(path)
            total = len(records)
        else:
            page = client.fetch_page(path, limit=args.limit)
            records, total = page["items"], page["total"]
        tags = []
        for record in records:
            data = _item_data(record)
            tag = data.get("tag") or record.get("tag") or data.get("name")
            if tag is not None:
                tags.append({"tag": str(tag), "num_items": (record.get("meta") or {}).get("numItems") if isinstance(record.get("meta"), Mapping) else None})
        return {"tags": tags, "total_results": total, "returned": len(tags)}, warnings
    if command == "get-item":
        raw = client.get_item_raw(args.item_key)
        return client.enrich_normalized([raw])[0], warnings
    if command == "children":
        raw_children = client.get_children_raw(args.item_key)
        return {"parent_item_key": validate_item_key(args.item_key), "children": client.enrich_normalized(raw_children), "count": len(raw_children)}, warnings
    if command == "search":
        if not (args.query or args.doi or args.identifier or args.item_type or args.tag or args.collection_key or args.year):
            raise InputError("Provide a query or at least one filter (--doi, --identifier, --item-type, --tag, --collection-key, or --year).")
        return search_items(client, query=args.query, doi=args.doi, identifier=args.identifier, item_type=args.item_type, tags=args.tag,
                            collection_key=args.collection_key, year=args.year, qmode=args.qmode,
                            limit=args.limit, start=args.start, all_records=args.all_records), warnings
    if command == "fulltext":
        key = validate_item_key(args.item_key)
        raw = client.get_item_raw(key)
        data = _item_data(raw)
        item_type = data.get("itemType")
        if item_type == "attachment":
            attachments = [raw]
            parent_key = data.get("parentItem") or key
        else:
            children = client.get_children_raw(key)
            attachments = [child for child in children if _item_data(child).get("itemType") == "attachment"]
            parent_key = key
        results = []
        for attachment in attachments:
            attachment_key = _item_key(attachment)
            if not attachment_key:
                continue
            attachment_data = _item_data(attachment)
            base = {"parent_item_key": parent_key, "attachment_key": attachment_key,
                    "filename": attachment_data.get("filename"), "content_type": attachment_data.get("contentType"),
                    "status": "unknown"}
            try:
                fulltext_value, _ = client.get_json(f"{LIBRARY_PREFIX}/items/{attachment_key}/fulltext")
                if not isinstance(fulltext_value, dict) or not isinstance(fulltext_value.get("content"), str):
                    base.update({"status": "malformed_fulltext_response", "content": None})
                else:
                    base.update({"status": "available", "content": fulltext_value["content"],
                                 "indexed_pages": fulltext_value.get("indexedPages"), "total_pages": fulltext_value.get("totalPages"),
                                 "indexed_chars": fulltext_value.get("indexedChars"), "total_chars": fulltext_value.get("totalChars")})
            except HTTPFailure as exc:
                if exc.status == 404:
                    base.update({"status": "attachment_exists_but_no_indexed_text", "content": None,
                                 "message": "The attachment record exists, but Zotero returned 404 for indexed full text."})
                elif exc.status in (405, 501):
                    base.update({"status": "fulltext_endpoint_unsupported", "content": None, "message": str(exc)})
                else:
                    raise
            results.append(base)
        return {"item_key": key, "attachments_found": len(attachments), "attachments": results,
                "message": "No child attachments were found." if not attachments else None}, warnings
    if command in {"duplicates", "incomplete"}:
        raw_items = [item for item in client.fetch_all(f"{LIBRARY_PREFIX}/items/top") if _bibliographic_item(item)]
        if command == "duplicates":
            seen_doi: dict[str, Mapping[str, Any]] = {}
            seen_composite: dict[tuple[str, str, str], Mapping[str, Any]] = {}
            duplicates = []
            for raw in raw_items:
                normalized = normalize_item(raw)
                doi = normalized.get("doi")
                title = normalize_text(normalized.get("title"))
                year = normalized.get("year") or ""
                author = _author_surname(raw) or ""
                match = None
                reason = None
                if doi and doi.casefold() in seen_doi:
                    match, reason = seen_doi[doi.casefold()], "doi"
                elif title and year and author and (title, year, author) in seen_composite:
                    match, reason = seen_composite[(title, year, author)], "title_year_first_author"
                if match:
                    duplicates.append({"item_key": normalized.get("item_key"), "title": normalized.get("title"),
                                       "doi": doi, "year": year or None, "duplicate_of_key": _item_key(match),
                                       "duplicate_of_title": _item_data(match).get("title"), "match": reason})
                else:
                    if doi:
                        seen_doi[doi.casefold()] = raw
                    if title and year and author:
                        seen_composite[(title, year, author)] = raw
            return {"scanned": len(raw_items), "duplicates": duplicates, "count": len(duplicates)}, warnings
        incomplete = []
        for raw in raw_items:
            normalized = normalize_item(raw)
            missing = []
            if not normalized.get("title"):
                missing.append("title")
            if not normalized.get("authors"):
                missing.append("authors")
            if not normalized.get("year"):
                missing.append("year/date")
            if normalized.get("item_type") == "journalArticle" and not normalized.get("publication_title"):
                missing.append("publication_title")
            if missing:
                incomplete.append({"item_key": normalized.get("item_key"), "title": normalized.get("title"),
                                   "item_type": normalized.get("item_type"), "missing_fields": missing})
        return {"scanned": len(raw_items), "records": incomplete, "count": len(incomplete)}, warnings
    if command == "export":
        records = get_export_selection(client, item_keys=args.item_key, collection_key=args.collection_key, all_items=args.all_items)
        content, meta = export_records(client, records, args.format, allow_generated_keys=args.allow_generated_keys)
        data = {"content": content, **meta, "output_path": None}
        if args.output:
            path = Path(args.output).expanduser()
            _atomic_write(path, content, overwrite=args.overwrite)
            data["output_path"] = str(path)
            data.pop("content", None)
        warnings.extend(meta.get("warnings", []))
        return data, warnings
    if command == "sync-bib":
        records = get_export_selection(client, item_keys=args.item_key, collection_key=args.collection_key, all_items=args.all_items)
        bib_content, export_meta = export_records(client, records, "bibtex", allow_generated_keys=args.allow_generated_keys)
        if export_meta.get("exported_count") != export_meta.get("selected_count"):
            raise ZoteroError(f"BibTeX sync stopped because the exporter returned {export_meta.get('exported_count')} entries for {export_meta.get('selected_count')} selected items; no bibliography file was changed.")
        if export_meta.get("citation_key_mode") != "verified Better BibTeX keys" and not args.allow_generated_keys:
            raise SafetyError("BibTeX synchronization requires verified Better BibTeX keys by default. Install/enable Better BibTeX or pass --allow-generated-keys to accept unstable Zotero-generated keys.")
        path = Path(args.output).expanduser()
        if path.exists() and not path.is_file():
            raise LocalIOError(f"Output path is not a regular file: {path}")
        existing_text = _read_text_file(path)
        merged = merge_bibtex(existing_text, bib_content, overwrite_existing=args.overwrite_existing)
        if merged["conflicts"]:
            raise WriteConflictError(f"BibTeX key conflicts detected; no file was written: {merged['conflicts']}", details=merged["conflicts"])
        if args.write:
            _atomic_write(path, merged["content"], overwrite=True)
        warnings.extend(export_meta.get("warnings", []))
        return {"output_path": str(path), "written": bool(args.write), "added_keys": merged["added_keys"],
                "replaced_keys": merged["replaced_keys"], "already_present_keys": merged["already_present_keys"],
                "incoming_entry_count": merged["incoming_entry_count"], "existing_entry_count": merged["existing_entry_count"],
                "citation_key_mode": export_meta.get("citation_key_mode")}, warnings
    if command == "insert-citation":
        path = Path(args.file).expanduser()
        if not path.exists() or not path.is_file():
            raise LocalIOError(f"Manuscript file does not exist: {path}")
        if not args.placeholder:
            raise InputError("--placeholder must not be empty.")
        raw_item = _select_exact_item(client, item_key=args.item_key, doi=args.doi, identifier=args.identifier,
                                      title=args.title, author=args.author)
        if not _bibliographic_item(raw_item):
            raise InputError("Citations can only be inserted from bibliographic items, not attachments, notes, or annotations.")
        citation_key, key_source = _get_citation_key_for_item(client, raw_item, allow_generated=args.allow_generated_key)
        citation_key = validate_citation_key(citation_key)
        bib_file = Path(args.bib_file).expanduser() if args.bib_file else None
        if bib_file:
            if not bib_file.exists() or not bib_file.is_file():
                raise LocalIOError(f"Associated BibTeX file does not exist: {bib_file}")
            bib_text = _read_text_file(bib_file)
            bib_keys = {entry["key"] for entry in parse_bibtex_entries(bib_text)}
            if citation_key not in bib_keys:
                raise NoMatchError(f"Citation key {citation_key!r} is not present in {bib_file}. Sync the selected Zotero record into that file first; the manuscript was not changed.")
        data = _item_data(raw_item)
        if args.style == "latex":
            citation = f"\\cite{{{citation_key}}}"
        else:
            citation = f"[@{citation_key}]"
        text = _read_text_file(path)
        count = text.count(args.placeholder)
        if count != 1:
            raise WriteConflictError(f"Placeholder must occur exactly once in {path}; found {count} occurrences. No change was made.")
        proposed = text.replace(args.placeholder, citation, 1)
        if args.write:
            _atomic_write(path, proposed, overwrite=True)
        return {"file": str(path), "written": bool(args.write), "placeholder": args.placeholder,
                "replacement": citation, "citation_key": citation_key, "citation_key_source": key_source,
                "bib_file": str(bib_file) if bib_file else None, "bib_key_present": True if bib_file else None,
                "source_item_key": _item_key(raw_item), "source_title": data.get("title"),
                "source_doi": normalize_doi(data.get("DOI")), "style": args.style}, warnings
    if command == "import-records":
        input_path = Path(args.file).expanduser()
        records, parse_warnings = parse_input_records(input_path, args.format)
        collection_key = validate_collection_key(args.collection_key) if args.collection_key else None
        plan = _prepare_import_records(client, records, collection_key=collection_key)
        warnings.extend(parse_warnings)
        if not plan["records_to_create"]:
            return {"dry_run": not args.confirm, "written": False, "destination": plan["destination"],
                    "input_record_count": plan["input_record_count"], "records_to_create": [],
                    "duplicates_skipped": plan["duplicates_skipped"], "message": "No new records to import."}, warnings
        if not args.confirm:
            return {"dry_run": True, "written": False, "destination": plan["destination"],
                    "input_record_count": plan["input_record_count"],
                    "records_to_create": [{"title": record.get("title"), "item_type": record.get("itemType"), "doi": normalize_doi(record.get("DOI"))} for record in plan["records_to_create"]],
                    "duplicates_skipped": plan["duplicates_skipped"], "existing_records_scanned": plan["existing_records_scanned"],
                    "message": "Dry run only. Review these records and destination, then rerun with --confirm to request Zotero write authorization."}, warnings
        created_result = client.create_items(plan["records_to_create"], confirmed=True)
        summary = _item_creation_result_summary(created_result)
        message = ("Import partially completed or some records were rejected; inspect result.successful and result.failed before retrying. "
                   if summary["failed_count"] else "Import request completed; inspect the per-record result to confirm every item.")
        if any(isinstance(value, Mapping) and value.get("outcome_uncertain") for value in created_result.get("failed", {}).values()):
            message += " A write response was lost or malformed, so inspect Zotero for the affected batch before retrying. "
        message += "Imported BibTeX keys are not Zotero item keys. BibTeX source keys were stored only as provenance in Extra where available; Better BibTeX may assign its own citation keys."
        return {"dry_run": False, "written": True, "destination": plan["destination"],
                "input_record_count": plan["input_record_count"], "duplicates_skipped": plan["duplicates_skipped"],
                "existing_records_scanned": plan["existing_records_scanned"], "result": summary,
                "source_citation_keys_preserved_as_zotero_keys": False, "message": message}, warnings
    raise InputError(f"Unknown command: {command}")
def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    client = ZoteroClient()
    try:
        data, warnings = run_command(args, client)
        if getattr(args, "json", False):
            print(json.dumps(_parse_output_json(data, command=args.command, warnings=warnings), ensure_ascii=False, indent=2))
        else:
            _print_human(args.command, data, warnings)
        if isinstance(data, dict) and isinstance(data.get("result"), dict) and data["result"].get("failed_count", 0):
            return EXIT_CONFLICT
        return EXIT_OK
    except ZoteroError as exc:
        if getattr(args, "json", False):
            payload = {"ok": False, "command": args.command, "data": None, "warnings": [],
                       "error": {"code": exc.code, "message": str(exc), "details": exc.details}}
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR [{exc.code}]: {exc}", file=sys.stderr)
            if exc.details is not None:
                print(json.dumps(exc.details, ensure_ascii=False, indent=2), file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("ERROR [interrupted]: Operation interrupted; inspect Zotero and output files before retrying.", file=sys.stderr)
        return EXIT_CONFLICT
    except Exception as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "command": args.command, "data": None, "warnings": [],
                              "error": {"code": "unexpected_error", "message": f"Unexpected error: {exc}", "details": None}}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR [unexpected_error]: {exc}", file=sys.stderr)
        return EXIT_API

__all__ = [name for name in globals() if not name.startswith("__")]

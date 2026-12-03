#!/usr/bin/env python3
"""Profile Zotero field conventions, Better BibTeX output, and an optional .bib file.

Reads only the local Zotero API. Never writes to Zotero or to the supplied bibliography.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from zotero_skill.api import (
        LIBRARY_PREFIX, ZoteroClient, _bibliographic_item, _item_data, _item_key,
        collection_paths,
    )
    from zotero_skill.common import InputError, ZoteroError, validate_collection_key
    from zotero_skill.bibliography import export_records, parse_bibtex_entries
except ImportError as exc:  # friendly failure if the script is copied without its package
    raise SystemExit(
        "Could not import the installed zotero-local-api package. "
        "Place style_profile.py under scripts/ beside the zotero_skill/ package."
    ) from exc

IGNORED_NATIVE_FIELDS = {
    "itemType", "key", "version", "dateAdded", "dateModified", "collections",
    "tags", "relations", "seeAlso", "parentItem", "creators",
}
VALUE_SAMPLE_FIELDS = {
    "publicationTitle", "journalAbbreviation", "proceedingsTitle", "bookTitle",
    "websiteTitle", "blogTitle", "forumTitle", "publisher", "institution",
    "reportNumber", "series", "seriesTitle", "volume", "issue", "number",
    "pages", "edition", "place", "language", "rights", "shortTitle",
    "archive", "archiveLocation", "callNumber", "ISBN", "ISSN", "DOI", "url",
    "date", "type",
}
BIB_VALUE_SAMPLE_FIELDS = {
    "author", "editor", "journal", "journaltitle", "booktitle", "publisher",
    "institution", "organization", "school", "type", "number", "series",
    "volume", "number", "pages", "edition", "location", "address", "year",
    "date", "doi", "url", "urldate", "language", "shorttitle",
}
TYPE_COMPARATORS = {
    "journalArticle": ["journalArticle", "preprint", "conferencePaper", "magazineArticle", "newspaperArticle"],
    "report": ["report", "thesis", "document"],
    "book": ["book", "bookSection"],
    "bookSection": ["bookSection", "book"],
    "conferencePaper": ["conferencePaper", "journalArticle", "bookSection"],
    "webpage": ["webpage", "blogPost", "forumPost"],
    "blogPost": ["blogPost", "webpage"],
    "thesis": ["thesis", "report"],
}
ZOTERO_TO_BIBTEX = {
    "title": ["title"],
    "creators": ["author", "editor", "translator"],
    "date": ["date", "year"],
    "DOI": ["doi"],
    "ISBN": ["isbn"],
    "ISSN": ["issn"],
    "url": ["url"],
    "publicationTitle": ["journal/journaltitle", "booktitle (depending on item type)"],
    "publisher": ["publisher"],
    "institution": ["institution", "organization"],
    "reportNumber": ["number"],
    "volume": ["volume"],
    "issue": ["number"],
    "pages": ["pages"],
    "edition": ["edition"],
    "place": ["location/address"],
    "language": ["language"],
    "abstractNote": ["abstract"],
    "shortTitle": ["shorttitle"],
    "extra": ["varies; inspect Zotero/Better BibTeX export"],
}
TYPE_ALIASES = {
    "article": "journalArticle", "journal article": "journalArticle",
    "journal_article": "journalArticle", "book chapter": "bookSection",
    "chapter": "bookSection", "conference paper": "conferencePaper",
    "web page": "webpage", "website": "webpage", "technical report": "report",
    "institutional report": "report", "working paper": "report",
    "dissertation": "thesis", "doctoral thesis": "thesis",
}

def canonical_type(value: Any) -> str:
    text = str(value or "unknown").strip()
    return TYPE_ALIASES.get(text.casefold(), text)

def _nonempty(value: Any) -> bool:
    if value is None or value == "" or value == [] or value == {}:
        return False
    if isinstance(value, str) and not value.strip():
        return False
    return True

def _compact(value: Any, max_len: int = 160) -> Any:
    if isinstance(value, str):
        value = re.sub(r"\s+", " ", value).strip()
        return value if len(value) <= max_len else value[:max_len - 1] + "…"
    return value

def _creator_summary(raw: Mapping[str, Any]) -> tuple[Counter, list[str], list[str]]:
    roles: Counter = Counter()
    corporate: list[str] = []
    people: list[str] = []
    data = _item_data(raw)
    for creator in data.get("creators", []) if isinstance(data.get("creators"), list) else []:
        if not isinstance(creator, Mapping):
            continue
        role = str(creator.get("creatorType") or "author")
        roles[role] += 1
        if creator.get("name"):
            corporate.append(str(creator["name"]))
        else:
            name = " ".join(str(creator.get(k) or "").strip() for k in ("firstName", "lastName")).strip()
            if name:
                people.append(name)
    return roles, corporate, people

def _sample_values(records: Sequence[Mapping[str, Any]], fields: set[str], max_values: int = 5) -> dict[str, list[Any]]:
    found: dict[str, list[Any]] = defaultdict(list)
    seen: dict[str, set[str]] = defaultdict(set)
    for raw in records:
        data = _item_data(raw)
        for field in fields:
            value = data.get(field)
            if not _nonempty(value):
                continue
            if isinstance(value, list):
                rendered = "; ".join(
                    str(x.get("tag") if isinstance(x, Mapping) and x.get("tag") is not None else x)
                    for x in value
                )
            elif isinstance(value, Mapping):
                rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
            else:
                rendered = str(value)
            rendered = re.sub(r"\s+", " ", rendered).strip()
            key = rendered.casefold()
            if key not in seen[field] and len(found[field]) < max_values:
                seen[field].add(key)
                found[field].append(_compact(rendered))
    return dict(sorted(found.items()))

def _field_frequency(records: Sequence[Mapping[str, Any]], *, ignore: set[str] | None = None) -> dict[str, Any]:
    ignore = ignore or set()
    counts: Counter = Counter()
    total = len(records)
    for raw in records:
        data = _item_data(raw)
        for field, value in data.items():
            if field in ignore or not _nonempty(value):
                continue
            counts[str(field)] += 1
    return {
        field: {"count": count, "share": round(count / total, 4) if total else 0.0}
        for field, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0].casefold()))
    }

def _record_example(raw: Mapping[str, Any]) -> dict[str, Any]:
    data = _item_data(raw)
    creators = []
    for creator in data.get("creators", []) if isinstance(data.get("creators"), list) else []:
        if not isinstance(creator, Mapping):
            continue
        if creator.get("name"):
            creators.append({"name": _compact(str(creator["name"])), "creator_type": creator.get("creatorType", "author")})
        else:
            name = " ".join(str(creator.get(k) or "").strip() for k in ("firstName", "lastName")).strip()
            if name:
                creators.append({"name": _compact(name), "creator_type": creator.get("creatorType", "author")})
    present = [str(k) for k, v in data.items() if _nonempty(v) and k not in IGNORED_NATIVE_FIELDS]
    sample_values = {k: _compact(data[k]) for k in sorted(VALUE_SAMPLE_FIELDS) if _nonempty(data.get(k))}
    return {
        "item_key": _item_key(raw),
        "item_type": data.get("itemType"),
        "title": _compact(data.get("title") or ""),
        "creators": creators[:8],
        "date": data.get("date"),
        "doi": data.get("DOI") or data.get("doi"),
        "present_native_fields": sorted(present),
        "style_relevant_values": sample_values,
    }

def _profile_native_records(records: Sequence[Mapping[str, Any]], *, max_examples: int = 3) -> dict[str, Any]:
    by_type: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    creator_roles: Counter = Counter()
    corporate_creator_count = 0
    people_creator_count = 0
    for raw in records:
        data = _item_data(raw)
        item_type = canonical_type(data.get("itemType"))
        by_type[item_type].append(raw)
        roles, corporate, people = _creator_summary(raw)
        creator_roles.update(roles)
        corporate_creator_count += len(corporate)
        people_creator_count += len(people)

    type_profiles = {}
    for item_type, group in sorted(by_type.items(), key=lambda pair: (-len(pair[1]), pair[0])):
        field_freq = _field_frequency(group, ignore=IGNORED_NATIVE_FIELDS)
        examples = [_record_example(raw) for raw in group[:max_examples]]
        type_profiles[item_type] = {
            "record_count": len(group),
            "field_frequency": field_freq,
            "style_relevant_value_examples": _sample_values(group, VALUE_SAMPLE_FIELDS),
            "examples": examples,
        }

    target_type = None
    return {
        "record_count": len(records),
        "item_type_counts": {t: len(group) for t, group in sorted(by_type.items(), key=lambda pair: (-len(pair[1]), pair[0]))},
        "creator_role_counts": dict(sorted(creator_roles.items())),
        "creator_name_forms": {
            "corporate_literal_creator_count": corporate_creator_count,
            "personal_name_creator_count": people_creator_count,
        },
        "by_item_type": type_profiles,
        "native_to_bibtex_field_mapping_hints": ZOTERO_TO_BIBTEX,
        "notes": [
            "Field frequencies describe the selected corpus, not mandatory Zotero fields.",
            "A low-frequency field may still be required for a specific publication type.",
            "Values shown are limited examples; abstracts, notes, and full text are not emitted.",
            "Zotero-native metadata is separate from BibTeX export conventions and from a supplied .bib file."
        ],
    }

def _bib_profile_from_entries(entries: Sequence[Mapping[str, Any]], *, max_examples: int = 3) -> dict[str, Any]:
    by_type: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for entry in entries:
        by_type[str(entry.get("type") or "unknown").casefold()].append(entry)
    profiles = {}
    for entry_type, group in sorted(by_type.items(), key=lambda pair: (-len(pair[1]), pair[0])):
        counts: Counter = Counter()
        for entry in group:
            fields = entry.get("fields", {})
            if isinstance(fields, Mapping):
                counts.update(str(k).casefold() for k, v in fields.items() if _nonempty(v))
        total = len(group)
        samples = []
        for entry in group[:max_examples]:
            fields = entry.get("fields", {}) if isinstance(entry.get("fields", {}), Mapping) else {}
            samples.append({
                "citation_key": entry.get("key"),
                "fields_present": sorted(str(k).casefold() for k, v in fields.items() if _nonempty(v)),
                "style_relevant_values": {
                    str(k).casefold(): _compact(v)
                    for k, v in fields.items()
                    if str(k).casefold() in BIB_VALUE_SAMPLE_FIELDS and _nonempty(v)
                },
            })
        profiles[entry_type] = {
            "entry_count": total,
            "field_frequency": {
                field: {"count": count, "share": round(count / total, 4) if total else 0.0}
                for field, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
            },
            "citation_key_examples": [str(e.get("key")) for e in group[:max_examples] if e.get("key")],
            "examples": samples,
        }
    return {"entry_count": len(entries), "entry_type_counts": {k: len(group) for k, group in sorted(by_type.items())}, "by_entry_type": profiles}

def _read_bib_file(path: str) -> dict[str, Any]:
    target = Path(path).expanduser()
    if not target.is_file():
        raise InputError(f"BibTeX file does not exist: {target}")
    text = target.read_text(encoding="utf-8")
    entries = parse_bibtex_entries(text)
    return {
        "source_path": str(target.resolve()),
        "profile": _bib_profile_from_entries(entries),
        "warnings": [] if entries else ["The supplied BibTeX file contains no parseable entries."],
    }

def _is_bibliographic(raw: Mapping[str, Any]) -> bool:
    return _bibliographic_item(raw)

def _fetch_scope(client: ZoteroClient, collection_key: str | None, include_subcollections: bool) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    warnings: list[str] = []
    if collection_key:
        all_collections_raw = client.fetch_all(f"{LIBRARY_PREFIX}/collections")
        collection_list = collection_paths(all_collections_raw)
        collection_by_key = {str(c["key"]).upper(): c for c in collection_list}
        key = validate_collection_key(collection_key)
        if key not in collection_by_key:
            raise InputError(f"Collection key {key} was not found in the local Zotero library.")
        selected = [key]
        if include_subcollections:
            parent_map: dict[str, list[str]] = defaultdict(list)
            for c in collection_list:
                if c.get("parent_key"):
                    parent_map[str(c["parent_key"]).upper()].append(str(c["key"]).upper())
            queue = [key]
            seen = {key}
            while queue:
                current = queue.pop(0)
                for child in parent_map.get(current, []):
                    if child not in seen:
                        seen.add(child)
                        selected.append(child)
                        queue.append(child)
        records_by_key: dict[str, dict[str, Any]] = {}
        for key_to_fetch in selected:
            route = f"{LIBRARY_PREFIX}/collections/{key_to_fetch}/items/top"
            for record in client.fetch_all(route):
                key_value = _item_key(record)
                if key_value:
                    records_by_key[key_value] = record
        collection_info = {
            "mode": "collection",
            "collection_key": key,
            "collection_path": collection_by_key[key].get("path"),
            "include_subcollections": include_subcollections,
            "collections_included": [
                {"key": ckey, "path": collection_by_key.get(ckey, {}).get("path")}
                for ckey in selected
            ],
        }
        return list(records_by_key.values()), collection_info, warnings

    if include_subcollections:
        warnings.append("--include-subcollections has no effect when no collection key is supplied; the whole library is already the corpus.")
    records = client.fetch_all(f"{LIBRARY_PREFIX}/items/top")
    return records, {"mode": "whole_library", "collection_key": None, "collection_path": None,
                     "include_subcollections": False, "collections_included": []}, warnings

def _profile_bibtex_export(client: ZoteroClient, records: Sequence[Mapping[str, Any]], *, skip: bool) -> dict[str, Any]:
    if skip:
        return {"status": "skipped_by_request", "citation_key_mode": None, "profile": None, "warnings": []}
    bibliographic_records = [record for record in records if _is_bibliographic(record)]
    if not bibliographic_records:
        return {"status": "unavailable_empty_corpus", "citation_key_mode": None, "profile": None,
                "warnings": ["No bibliographic records were available for BibTeX export profiling."]}
    try:
        content, meta = export_records(client, bibliographic_records, "bibtex", allow_generated_keys=True)
        entries = parse_bibtex_entries(content)
        key_mode = meta.get("citation_key_mode")
        verified = key_mode == "verified Better BibTeX keys"
        warnings = list(meta.get("warnings", []))
        if not verified:
            warnings.append("Citation-key examples come from a standard Zotero export and are not verified stable Better BibTeX keys; do not infer persistent key rules from them.")
        return {
            "status": "available" if entries else "empty_export",
            "exporter": "Better BibTeX" if verified else "Zotero standard BibTeX export",
            "citation_key_mode": key_mode,
            "citation_keys_verified": verified,
            "profile": _bib_profile_from_entries(entries),
            "warnings": warnings,
        }
    except Exception as exc:
        return {"status": "unavailable", "citation_key_mode": None, "profile": None,
                "warnings": [f"BibTeX export profiling failed: {type(exc).__name__}: {exc}"]}

def build_style_profile(
    records: Sequence[Mapping[str, Any]],
    *,
    scope: Mapping[str, Any],
    target_item_type: str | None = None,
    bibtex_export: Mapping[str, Any] | None = None,
    bib_file_profile: Mapping[str, Any] | None = None,
    warnings: Sequence[str] = (),
    max_examples: int = 3,
) -> dict[str, Any]:
    bibliographic = [r for r in records if _is_bibliographic(r)]
    native = _profile_native_records(bibliographic, max_examples=max_examples)
    target = canonical_type(target_item_type) if target_item_type else None
    relevant_types = TYPE_COMPARATORS.get(target, [target] if target else [])
    comparable = {}
    if target:
        for t in relevant_types:
            if t in native["by_item_type"]:
                comparable[t] = native["by_item_type"][t]
        if not comparable:
            warnings = list(warnings) + [f"No records of target type {target!r} or its configured comparators were found in the selected corpus."]
    return {
        "schema_version": "1.0",
        "scope": dict(scope),
        "corpus": {
            "records_returned": len(records),
            "bibliographic_records_profiled": len(bibliographic),
            "excluded_non_bibliographic_records": len(records) - len(bibliographic),
        },
        "target_item_type": target,
        "comparable_item_types": relevant_types if target else [],
        "relevant_comparators": comparable,
        "zotero_native_profile": native,
        "better_bibtex_export_profile": dict(bibtex_export or {
            "status": "not_requested", "citation_key_mode": None, "profile": None, "warnings": []
        }),
        "supplied_bibtex_file_profile": dict(bib_file_profile or {
            "status": "not_supplied", "profile": None, "warnings": []
        }),
        "warnings": list(dict.fromkeys(warnings)),
        "interpretation_rules": [
            "Use the selected collection as the reference corpus when a collection key is supplied; otherwise use the whole library.",
            "Prefer same-item-type comparators. Related types are secondary examples, not interchangeable templates.",
            "Treat field frequencies as descriptive evidence, not mandatory schemas.",
            "Keep Zotero-native metadata, Better BibTeX output conventions, and supplied references.bib conventions separate.",
            "Never infer a verified existing citation key from standard Zotero-generated export keys.",
            "Do not send this library-derived profile or example records to external services."
        ],
    }

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a read-only style profile from a Zotero collection or the whole local library.")
    parser.add_argument("--collection-key", help="Use this collection as the style corpus; default is the whole library.")
    parser.add_argument("--include-subcollections", action="store_true", help="Include descendant collections when --collection-key is supplied.")
    parser.add_argument("--target-item-type", help="Target Zotero type, e.g. journalArticle, report, bookSection, webpage.")
    parser.add_argument("--bib-file", help="Optional existing .bib file whose field and key conventions should be profiled.")
    parser.add_argument("--skip-bibtex-export", action="store_true", help="Skip Zotero/Better BibTeX export profiling for a faster native-metadata-only profile.")
    parser.add_argument("--max-examples", type=int, default=3, help="Maximum record/value examples per item type (default: 3).")
    parser.add_argument("--output", help="Write profile JSON to a new file; existing files are never overwritten.")
    args = parser.parse_args(argv)

    if args.max_examples < 0 or args.max_examples > 20:
        parser.error("--max-examples must be between 0 and 20")

    client = ZoteroClient()
    try:
        records, scope, warnings = _fetch_scope(client, args.collection_key, args.include_subcollections)
        bib_export = _profile_bibtex_export(client, records, skip=args.skip_bibtex_export)
        if bib_export.get("warnings"):
            warnings.extend(bib_export["warnings"])
        bib_file = _read_bib_file(args.bib_file) if args.bib_file else None
        profile = build_style_profile(
            records, scope=scope, target_item_type=args.target_item_type,
            bibtex_export=bib_export, bib_file_profile=bib_file,
            warnings=warnings, max_examples=args.max_examples,
        )
        encoded = json.dumps(profile, indent=2, ensure_ascii=False) + "\n"
        if args.output:
            target = Path(args.output).expanduser()
            if target.exists():
                raise InputError(f"Output file already exists; refusing to overwrite: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("x", encoding="utf-8") as handle:
                handle.write(encoded)
        else:
            sys.stdout.write(encoded)
        return 0 if profile["corpus"]["bibliographic_records_profiled"] else 2
    except (ZoteroError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}}, indent=2), file=sys.stderr)
        return getattr(exc, "exit_code", 4)

if __name__ == "__main__":
    raise SystemExit(main())

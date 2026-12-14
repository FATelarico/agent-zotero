#!/usr/bin/env python3
"""Build a reviewable, offline Zotero/BibTeX ingestion plan from normalized records.

No network access, Zotero writes, manuscript edits, or existing-file overwrites.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ZOTERO_FIELD_MAP = {
    "title": "title", "date": "date", "doi": "DOI", "isbn": "ISBN", "issn": "ISSN",
    "url": "url", "publisher": "publisher", "institution": "institution",
    "report_number": "reportNumber", "volume": "volume", "issue": "issue",
    "pages": "pages", "edition": "edition", "abstract": "abstractNote", "language": "language",
}
PUBLICATION_FIELD_BY_TYPE = {
    "journalArticle": "publicationTitle", "magazineArticle": "publicationTitle",
    "newspaperArticle": "publicationTitle", "bookSection": "bookTitle",
    "conferencePaper": "proceedingsTitle", "webpage": "websiteTitle",
    "blogPost": "blogTitle", "forumPost": "forumTitle",
}
BIB_TYPE_MAP = {
    "journalArticle": "article", "magazineArticle": "article", "newspaperArticle": "article",
    "book": "book", "bookSection": "incollection", "conferencePaper": "inproceedings",
    "report": "report", "thesis": "thesis", "webpage": "online", "blogPost": "online",
    "forumPost": "online", "preprint": "misc", "manuscript": "unpublished",
    "presentation": "misc", "document": "misc", "computerProgram": "software",
}
DEFAULT_BIB_FIELD_MAP = {
    "title": "title", "authors": "author", "date": "date", "year": "year", "doi": "doi",
    "isbn": "isbn", "issn": "issn", "url": "url", "publication_title": "journal",
    "publisher": "publisher", "institution": "institution", "report_number": "number",
    "volume": "volume", "issue": "number", "pages": "pages", "edition": "edition",
    "language": "language", "abstract": "abstract",
}

class PlanError(Exception):
    pass

def _norm(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return " ".join(re.sub(r"[^\w]+", " ", text, flags=re.UNICODE).split())

def _clean(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, (str, int, float)):
        return None
    text = unicodedata.normalize("NFC", str(value))
    text = re.sub(r"\s+", " ", text).strip()
    return text or None

def _url_identity(value: Any) -> str:
    """Conservatively normalize URLs for duplicate matching; preserve path case and meaningful query parameters."""
    text = _clean(value) or ""
    try:
        parts = urlsplit(text)
        if parts.scheme.casefold() not in {"http", "https"} or not parts.hostname:
            return text
        scheme = parts.scheme.casefold()
        host = parts.hostname.casefold()
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = parts.port
        netloc = host if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443) else f"{host}:{port}"
        tracking = {"fbclid", "gclid", "mc_cid", "mc_eid"}
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                 if not k.casefold().startswith("utm_") and k.casefold() not in tracking]
        return urlunsplit((scheme, netloc, parts.path or "/", urlencode(query, doseq=True), ""))
    except (ValueError, UnicodeError):
        return text

def _load_json(path: str) -> Any:
    if path == "-":
        return json.load(sys.stdin)
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)

def _records(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        for key in ("normalized_records", "records", "results"):
            if isinstance(payload.get(key), list):
                return [x for x in payload[key] if isinstance(x, dict)]
        if isinstance(payload.get("fields"), dict) and "input_url" in payload:
            return [payload]
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    raise PlanError("Normalized input must be one record, a list, or an object containing records/results.")

def _unwrap(payload: Any) -> Any:
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]
    return payload

def _extract_screening_map(payload: Any) -> dict[str, dict[str, Any]]:
    payload = _unwrap(payload)
    if isinstance(payload, dict):
        rows = None
        for key in ("results", "items", "records", "urls"):
            if isinstance(payload.get(key), list):
                rows = payload[key]
                break
        if rows is None and any(k in payload for k in ("input_url", "original_url", "url")):
            rows = [payload]
        rows = rows or []
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        for field in ("input_url", "original_url", "url", "normalized_url", "canonical_url"):
            url = row.get(field)
            if url:
                result[str(url)] = row
                result[_url_identity(url)] = row
    return result

def _status_from(record: Mapping[str, Any], screen: Mapping[str, Any] | None) -> tuple[str, list[dict[str, Any]], list[str]]:
    warnings = list(record.get("warnings", [])) if isinstance(record.get("warnings"), list) else []
    match = record.get("zotero_match") if isinstance(record.get("zotero_match"), dict) else {}
    matches = list(match.get("matches", [])) if isinstance(match.get("matches"), list) else []
    statuses = [str(match.get("status") or "not_checked")]
    if screen:
        screen_status = str(screen.get("status") or screen.get("classification") or "")
        if screen_status:
            statuses.append(screen_status)
        screen_matches = screen.get("matches") or screen.get("existing_matches") or []
        if isinstance(screen_matches, list):
            matches.extend(x for x in screen_matches if isinstance(x, dict) and x not in matches)
        for warning in screen.get("warnings", []) if isinstance(screen.get("warnings"), list) else []:
            if warning not in warnings:
                warnings.append(str(warning))
    # Conservative precedence: positive duplicate evidence cannot be erased by a weaker no-match result.
    if "existing_exact" in statuses:
        status = "existing_exact"
    elif "duplicate_in_batch" in statuses:
        status = "duplicate_in_batch"
    elif any(s in {"possible_match", "needs_review"} for s in statuses):
        status = "possible_match"
    elif "no_match" in statuses:
        status = "no_match"
    else:
        status = "not_checked"
    return status, matches, warnings

def _existing_keys(style: Mapping[str, Any] | None) -> set[str]:
    keys: set[str] = set()
    if not style:
        return keys
    layers = [style.get("supplied_bibtex_file_profile", {}), style.get("better_bibtex_export_profile", {})]
    for layer in layers:
        if not isinstance(layer, dict):
            continue
        profile = layer.get("profile")
        if not isinstance(profile, dict):
            continue
        for value in profile.get("by_entry_type", {}).values() if isinstance(profile.get("by_entry_type"), dict) else []:
            if not isinstance(value, dict):
                continue
            keys.update(str(k) for k in value.get("citation_key_examples", []) if k)
            for example in value.get("examples", []):
                if isinstance(example, dict) and example.get("citation_key"):
                    keys.add(str(example["citation_key"]))
    # Some profiles place citation key examples directly in the layer.
    keys.update(str(k) for k in layer.get("citation_key_examples", []) if isinstance(k, str))
    return keys

def _person_name(creator: Mapping[str, Any]) -> str:
    if creator.get("name"):
        return str(creator["name"]).strip()
    first = str(creator.get("first_name") or creator.get("firstName") or "").strip()
    last = str(creator.get("last_name") or creator.get("lastName") or "").strip()
    return " ".join(x for x in (first, last) if x)

def _make_key(record: Mapping[str, Any], used: set[str]) -> str:
    creators = record.get("creators", []) if isinstance(record.get("creators"), list) else []
    base_author = ""
    if creators and isinstance(creators[0], dict):
        c = creators[0]
        base_author = str(c.get("last_name") or c.get("lastName") or c.get("name") or "")
    if not base_author:
        base_author = str(record.get("fields", {}).get("institution") or "")
    author_token = re.sub(r"[^A-Za-z0-9]", "", base_author.split()[-1] if base_author else "Source") or "Source"
    fields = record.get("fields", {}) if isinstance(record.get("fields"), dict) else {}
    year = fields.get("year") or (str(fields.get("date") or "")[:4] if str(fields.get("date") or "")[:4].isdigit() else "nd")
    title_words = re.findall(r"[A-Za-z0-9]+", str(fields.get("title") or ""))
    stop = {"a", "an", "the", "of", "and", "for", "in", "on", "to", "with"}
    title_token = next((w for w in title_words if w.casefold() not in stop), "Work")
    key = f"{author_token}{year}{title_token[:1].upper() + title_token[1:]}"
    key = re.sub(r"[^A-Za-z0-9_:+/-]", "", key) or "Source"
    candidate = key
    suffix = 2
    while candidate.casefold() in {x.casefold() for x in used}:
        candidate = f"{key}{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate

def _bib_escape(value: Any) -> str:
    text = _clean(value) or ""
    replacements = {
        "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "%": r"\%",
        "&": r"\&", "_": r"\_", "#": r"\#", "$": r"\$",
    }
    return "".join(replacements.get(ch, ch) for ch in text)

def _bib_author(creators: Sequence[Mapping[str, Any]]) -> str:
    authors = []
    for creator in creators:
        role = str(creator.get("creator_type") or "author").casefold()
        if role != "author":
            continue
        if creator.get("name"):
            name = _bib_escape(creator["name"])
            authors.append("{{" + name + "}}")
        else:
            first = _bib_escape(creator.get("first_name") or "")
            last = _bib_escape(creator.get("last_name") or "")
            if last and first:
                authors.append(f"{last}, {first}")
            elif last or first:
                authors.append(last or first)
    return " and ".join(authors)

def _entry_type(record: Mapping[str, Any]) -> str | None:
    return BIB_TYPE_MAP.get(str(record.get("item_type") or ""))

def _bib_fields(record: Mapping[str, Any], style: Mapping[str, Any] | None) -> tuple[dict[str, str], list[str]]:
    fields = record.get("fields", {}) if isinstance(record.get("fields"), dict) else {}
    creators = record.get("creators", []) if isinstance(record.get("creators"), list) else []
    warnings: list[str] = []
    result: dict[str, str] = {}
    author = _bib_author([c for c in creators if isinstance(c, dict)])
    if author:
        result["author"] = author
    # Prefer a supplied .bib convention profile, then exporter conventions, then generic mappings.
    preferred_order: list[str] = []
    if style:
        for layer_name in ("supplied_bibtex_file_profile", "better_bibtex_export_profile"):
            layer = style.get(layer_name, {})
            profile = layer.get("profile") if isinstance(layer, dict) else None
            by_type = profile.get("by_entry_type", {}) if isinstance(profile, dict) else {}
            bib_type = _entry_type(record)
            candidates = [bib_type] if bib_type in by_type else []
            if not candidates:
                candidates = list(by_type.keys())
            for candidate in candidates:
                entry_profile = by_type.get(candidate, {})
                freq = entry_profile.get("field_frequency", {}) if isinstance(entry_profile, dict) else {}
                for name, _meta in sorted(freq.items(), key=lambda pair: (-int(pair[1].get("count", 0)), pair[0])):
                    if name not in preferred_order:
                        preferred_order.append(name)
            if preferred_order:
                break
    # Source fields are mapped conservatively; don't invent type-specific fields.
    for source_field, bib_field in DEFAULT_BIB_FIELD_MAP.items():
        value = fields.get(source_field)
        if source_field == "authors":
            continue
        if value is None or value == "":
            continue
        if source_field == "year":
            value = str(value)
        if source_field == "publication_title":
            if record.get("item_type") == "journalArticle":
                bib_field = "journal"
            elif record.get("item_type") in {"bookSection", "conferencePaper"}:
                bib_field = "booktitle"
            elif record.get("item_type") in {"webpage", "blogPost", "forumPost"}:
                bib_field = "organization"
            else:
                warnings.append("publication_title was not mapped to BibTeX because its meaning depends on item type.")
                continue
        if source_field == "issue" and record.get("item_type") in {"report", "book", "thesis"}:
            bib_field = "number"
        result[bib_field] = _bib_escape(value)
    # Prefer date over redundant year if both are available, except styles with a year-only convention.
    if "date" in result and "year" in result:
        if "date" in preferred_order and "year" not in preferred_order:
            result.pop("year", None)
        else:
            result.pop("date", None)
    return result, warnings

def _render_bibtex(key: str, entry_type: str, fields: Mapping[str, str], style: Mapping[str, Any] | None) -> str:
    preferred_order: list[str] = []
    if style:
        for layer_name in ("supplied_bibtex_file_profile", "better_bibtex_export_profile"):
            layer = style.get(layer_name, {})
            profile = layer.get("profile") if isinstance(layer, dict) else None
            by_type = profile.get("by_entry_type", {}) if isinstance(profile, dict) else {}
            entry_profile = by_type.get(entry_type, {}) if isinstance(by_type, dict) else {}
            freq = entry_profile.get("field_frequency", {}) if isinstance(entry_profile, dict) else {}
            preferred_order = [name for name, _ in sorted(freq.items(), key=lambda pair: (-int(pair[1].get("count", 0)), pair[0]))]
            if preferred_order:
                break
    order = [f for f in preferred_order if f in fields]
    order.extend(f for f in fields if f not in order)
    lines = [f"@{entry_type}{{{key},"]
    for index, field in enumerate(order):
        comma = "," if index < len(order) - 1 else ""
        lines.append(f"  {field} = {{{fields[field]}}}{comma}")
    lines.append("}")
    return "\n".join(lines)

def _zotero_payload(record: Mapping[str, Any], destination_key: str | None) -> tuple[dict[str, Any] | None, list[str]]:
    item_type = record.get("item_type")
    fields = record.get("fields", {}) if isinstance(record.get("fields"), dict) else {}
    creators = record.get("creators", []) if isinstance(record.get("creators"), list) else []
    warnings: list[str] = []
    if not item_type or not fields.get("title"):
        return None, ["Cannot propose a Zotero item without a supported item type and title."]
    payload: dict[str, Any] = {"itemType": item_type}
    for source_field, target_field in ZOTERO_FIELD_MAP.items():
        value = fields.get(source_field)
        if value is not None and value != "":
            payload[target_field] = value
    pub_field = PUBLICATION_FIELD_BY_TYPE.get(str(item_type))
    if fields.get("publication_title"):
        if pub_field:
            payload[pub_field] = fields["publication_title"]
        else:
            warnings.append(f"publication_title was not mapped for Zotero item type {item_type}; review whether it belongs in another field.")
    normalized_creators = []
    for creator in creators:
        if not isinstance(creator, dict):
            continue
        creator_type = str(creator.get("creator_type") or "author")
        item_creator: dict[str, Any] = {"creatorType": creator_type}
        if creator.get("name"):
            item_creator["name"] = creator["name"]
        else:
            if creator.get("first_name"):
                item_creator["firstName"] = creator["first_name"]
            if creator.get("last_name"):
                item_creator["lastName"] = creator["last_name"]
        if len(item_creator) > 1:
            normalized_creators.append(item_creator)
    if normalized_creators:
        payload["creators"] = normalized_creators
    if destination_key:
        payload["collections"] = [destination_key]
    return payload, warnings

def _match_status(record: Mapping[str, Any], screening: Mapping[str, Any] | None) -> tuple[str, list[dict[str, Any]], list[str]]:
    status, matches, warnings = _status_from(record, screening)
    if status in {"existing_exact", "duplicate_in_batch"}:
        return status, matches, warnings
    if status in {"possible_match", "needs_review"}:
        return "possible_match", matches, warnings
    if status in {"no_match"}:
        return status, matches, warnings
    return status or "not_checked", matches, warnings

def _style_summary(style: Mapping[str, Any] | None, item_type: str | None) -> dict[str, Any]:
    if not style:
        return {"available": False, "message": "No style profile supplied; generic conservative BibTeX conventions will be used."}
    comparators = style.get("relevant_comparators", {})
    selected = comparators if isinstance(comparators, dict) else {}
    if item_type and item_type in selected:
        chosen = {item_type: selected[item_type]}
    else:
        chosen = selected
    return {
        "available": True,
        "scope": style.get("scope"),
        "target_item_type": style.get("target_item_type"),
        "comparable_item_types": style.get("comparable_item_types", []),
        "comparator_sample_counts": {k: v.get("record_count", v.get("entry_count")) for k, v in chosen.items() if isinstance(v, dict)},
        "zotero_profile_status": "available" if isinstance(style.get("zotero_native_profile"), dict) else "unavailable",
        "better_bibtex_status": (style.get("better_bibtex_export_profile") or {}).get("status"),
        "bib_file_status": (style.get("supplied_bibtex_file_profile") or {}).get("status"),
        "warnings": style.get("warnings", []),
    }

def _validate_collection_key(value: str | None) -> str | None:
    if value is None:
        return None
    key = value.strip().upper()
    if not re.fullmatch(r"[23456789ABCDEFGHIJKLMNPQRSTUVWXYZ]{8}", key):
        raise PlanError(f"Invalid Zotero collection key {value!r}; expected an 8-character Zotero key.")
    return key

def build_plan(
    records: Sequence[Mapping[str, Any]], *, screening: Mapping[str, Any] | None = None,
    style: Mapping[str, Any] | None = None, collection_key: str | None = None,
    collection_name: str | None = None, allow_review_proposals: bool = True,
    zotero_only: bool = False,
) -> dict[str, Any]:
    screening_map = _extract_screening_map(screening) if screening is not None else {}
    collection_key = _validate_collection_key(collection_key)
    if collection_name and not collection_key:
        raise PlanError("--collection-name requires --collection-key; otherwise the destination is the library root.")
    destination = {"type": "collection", "collection_key": collection_key, "collection_name": collection_name} if collection_key else {"type": "library_root", "collection_key": None, "collection_name": None}
    used_keys = _existing_keys(style)
    plan_items: list[dict[str, Any]] = []
    batch_seen_identifiers: dict[str, int] = {}
    batch_seen_titles: dict[str, int] = {}
    for index, record in enumerate(records):
        input_url = str(record.get("input_url") or "")
        screen = screening_map.get(input_url) or screening_map.get(_url_identity(input_url))
        status, matches, warnings = _match_status(record, screen)
        fields = record.get("fields", {}) if isinstance(record.get("fields"), dict) else {}
        item_type = record.get("item_type")
        title = _clean(fields.get("title"))
        creators = record.get("creators", []) if isinstance(record.get("creators"), list) else []
        doi_id = _norm(fields.get("doi"))
        url_id = _url_identity(fields.get("url") or record.get("canonical_url") or input_url)
        title_id = _norm(title)
        duplicate_index = None
        duplicate_basis = None
        for kind, identity in (("doi", doi_id), ("url", url_id)):
            token = f"{kind}:{identity}" if identity else None
            if token and token in batch_seen_identifiers:
                duplicate_index, duplicate_basis = batch_seen_identifiers[token], kind
                break
        if duplicate_index is not None and status not in {"existing_exact", "possible_match"}:
            status = "duplicate_in_batch"
            warnings.append(f"Candidate shares its {duplicate_basis} with input record #{duplicate_index + 1} in this batch.")
        elif title_id and title_id in batch_seen_titles and status not in {"existing_exact", "possible_match", "duplicate_in_batch"}:
            status = "possible_match"
            warnings.append(f"Candidate has the same normalized title as input record #{batch_seen_titles[title_id] + 1}; different URLs require identity review.")
        if doi_id:
            batch_seen_identifiers.setdefault(f"doi:{doi_id}", index)
        if url_id:
            batch_seen_identifiers.setdefault(f"url:{url_id}", index)
        if title_id:
            batch_seen_titles.setdefault(title_id, index)

        validation = record.get("validation", {}) if isinstance(record.get("validation"), dict) else {}
        blocking = list(validation.get("blocking_issues", [])) if isinstance(validation.get("blocking_issues"), list) else []
        if validation.get("is_valid") is not True:
            if not blocking:
                blocking.append("validation_failed")
            if "Validation is missing or did not pass; manual review is required." not in warnings:
                warnings.append("Validation is missing or did not pass; manual review is required.")
        conflicts = record.get("conflicts", []) if isinstance(record.get("conflicts"), list) else []
        for conflict in conflicts:
            if isinstance(conflict, dict):
                label = f"Unresolved metadata conflict: {conflict.get('field', 'unknown field')}"
                if label not in warnings:
                    warnings.append(label)
        record_status = str(record.get("status") or "needs_review")
        if status == "existing_exact":
            action = "skip_existing"
            rationale = "A reliable existing-record match was reported; no new record should be created."
        elif status == "duplicate_in_batch":
            action = "skip_duplicate_in_batch"
            rationale = "Another input in this batch already represents the same candidate; review the first occurrence."
        elif status == "possible_match":
            action = "needs_review"
            rationale = "Potential existing record(s) need human identity review before creating anything."
        elif record_status != "ready" or blocking or conflicts or not title or not item_type:
            action = "needs_review"
            rationale = "Metadata validation is incomplete or conflicts remain unresolved."
        elif status != "no_match":
            action = "needs_review"
            rationale = "A completed no-match result is required before proposing a new record."
            warnings.append("Duplicate screening status is missing or inconclusive; run title/identifier matching before proceeding.")
        else:
            action = "ready_to_create"
            rationale = "Metadata is marked ready and duplicate screening found no sufficiently strong match."

        can_propose = action == "ready_to_create" or (allow_review_proposals and action == "needs_review" and bool(title) and bool(item_type))
        zotero_payload = None
        bibtex_entry = None
        citation_key = {"value": None, "status": "not_available", "source": None}
        if can_propose:
            zotero_payload, payload_warnings = _zotero_payload(record, collection_key)
            warnings.extend(payload_warnings)
            if zotero_only:
                citation_key = {"value": None, "status": "not_requested", "source": None}
                bibtex_entry = None
            else:
                verified_key = record.get("citation_key")
                key_status = record.get("citation_key_status")
                key_source = record.get("citation_key_source")
                if verified_key and key_status == "verified_existing":
                    key = str(verified_key)
                    citation_key = {"value": key, "status": "verified_existing", "source": key_source or "provided_metadata"}
                else:
                    key = _make_key(record, used_keys)
                    citation_key = {"value": key, "status": "proposed_generated", "source": "ingestion_plan.py"}
                    warnings.append("The BibTeX citation key is a proposed generated key, not a verified Better BibTeX key.")
                bib_type = _entry_type(record)
                if bib_type and fields.get("title"):
                    bib_fields, bib_warnings = _bib_fields(record, style)
                    warnings.extend(bib_warnings)
                    bibtex_entry = _render_bibtex(key, bib_type, bib_fields, style)
                else:
                    warnings.append(f"No BibTeX entry type mapping is available for Zotero item type {item_type!r}.")
        plan_items.append({
            "input_index": index,
            "input_url": input_url or None,
            "canonical_url": record.get("canonical_url"),
            "title": title,
            "item_type": item_type,
            "metadata_status": record_status,
            "duplicate_status": status,
            "existing_matches": matches,
            "destination": destination,
            "style_guidance": _style_summary(style, item_type),
            "proposed_zotero_item": zotero_payload,
            "zotero_payload_status": "provisional_mapping_requires_item_schema_validation" if zotero_payload else "not_proposed",
            "proposed_bibtex": bibtex_entry,
            "citation_key": citation_key,
            "field_provenance": record.get("field_provenance", {}),
            "conflicts": conflicts,
            "validation": validation,
            "warnings": list(dict.fromkeys(warnings)),
            "recommended_action": action,
            "rationale": rationale,
        })
    counts: dict[str, int] = {}
    for item in plan_items:
        action = item["recommended_action"]
        counts[action] = counts.get(action, 0) + 1
    plan_warnings = []
    if style and collection_key:
        style_scope = style.get("scope", {}) if isinstance(style.get("scope"), dict) else {}
        if style_scope.get("mode") == "collection" and str(style_scope.get("collection_key") or "").upper() != collection_key:
            plan_warnings.append("The destination collection differs from the style-profile collection; review whether this is intentional.")
        elif style_scope.get("mode") == "whole_library":
            plan_warnings.append("The destination is a collection but the style profile was derived from the whole library.")
    return {
        "schema_version": "1.0",
        "plan_type": "zotero_bibliographic_ingestion_review",
        "read_only": True,
        "writes_performed": False,
        "destination": destination,
        "style_profile_supplied": style is not None,
        "items_count": len(plan_items),
        "action_counts": counts,
        "warnings": plan_warnings,
        "items": plan_items,
        "review_instructions": [
            "Review source provenance, conflicts, existing matches, and destination before accepting any proposed record.",
            "Only ready_to_create items are eligible for a subsequent authorized write stage.",
            "needs_review items may include draft payloads for inspection but must not be written.",
            "Proposed generated citation keys are not verified Better BibTeX keys.",
            "This plan is not an API write payload; no network or library operation was performed."
        ]
    }

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a reviewable, offline Zotero/BibTeX ingestion plan.")
    parser.add_argument("normalized_json", help="Normalized candidate JSON file")
    parser.add_argument("--screening-json", help="Optional URL/identifier duplicate-screening JSON")
    parser.add_argument("--style-profile", help="Optional JSON output from style_profile.py")
    parser.add_argument("--collection-key", help="Destination/reference collection key; without it, library root is used")
    parser.add_argument("--collection-name", help="Human-readable destination collection name")
    parser.add_argument("--no-review-proposals", action="store_true", help="Do not draft payloads for records requiring review")
    parser.add_argument("--zotero-only", action="store_true", help="Include proposed Zotero JSON only; omit BibTeX entry drafts and citation-key proposals")
    parser.add_argument("--output", help="Write JSON plan to a new file; existing files are never overwritten")
    args = parser.parse_args(argv)
    try:
        normalized_payload = _load_json(args.normalized_json)
        records = _records(normalized_payload)
        screening = _load_json(args.screening_json) if args.screening_json else None
        style = _load_json(args.style_profile) if args.style_profile else None
        if style is not None and not isinstance(style, dict):
            raise PlanError("Style profile must be a JSON object.")
        plan = build_plan(records, screening=screening, style=style,
                          collection_key=args.collection_key, collection_name=args.collection_name,
                          allow_review_proposals=not args.no_review_proposals, zotero_only=args.zotero_only)
        encoded = json.dumps(plan, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            target = Path(args.output).expanduser()
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("x", encoding="utf-8") as handle:
                handle.write(encoded)
        else:
            sys.stdout.write(encoded)
    except (OSError, json.JSONDecodeError, PlanError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 3
    return 0 if all(i["recommended_action"] in {"ready_to_create", "skip_existing", "skip_duplicate_in_batch"} for i in plan["items"]) else 2

if __name__ == "__main__":
    raise SystemExit(main())

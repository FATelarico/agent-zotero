#!/usr/bin/env python3
"""Validate and optionally create Zotero items from a reviewed ingestion plan.

Uses the existing zotero_skill local API client. All requests stay on loopback.
Without --confirm, this is a read-only preflight. A commit also requires an
explicit destination acknowledgement (--collection-key or --library-root).
No BibTeX is generated or modified by this command.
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

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from zotero_skill.api import LIBRARY_PREFIX, ZoteroClient, _item_data, _item_key
    from zotero_skill.common import (
        HTTPFailure, InputError, SafetyError, ZoteroError,
        normalize_doi, normalize_text, validate_collection_key,
    )
except ImportError as exc:
    raise SystemExit(
        "Could not import scripts/zotero_skill. Install this script inside the existing "
        "zotero-local-api skill; do not run it as a standalone HTTP client."
    ) from exc

PLAN_TYPE = "zotero_bibliographic_ingestion_review"
NON_BIBLIOGRAPHIC_TYPES = {"note", "attachment", "annotation"}
FIELD_SOURCE_MAP = {
    "title": "title",
    "date": "date",
    "DOI": "doi",
    "ISBN": "isbn",
    "ISSN": "issn",
    "url": "url",
    "publisher": "publisher",
    "institution": "institution",
    "reportNumber": "report_number",
    "volume": "volume",
    "issue": "issue",
    "pages": "pages",
    "edition": "edition",
    "abstractNote": "abstract",
    "language": "language",
    "publicationTitle": "publication_title",
    "bookTitle": "publication_title",
    "proceedingsTitle": "publication_title",
    "websiteTitle": "publication_title",
    "blogTitle": "publication_title",
    "forumTitle": "publication_title",
}

class PlanCommitError(Exception):
    def __init__(self, message: str, *, exit_code: int = 3, details: Any = None):
        super().__init__(message)
        self.exit_code = exit_code
        self.details = details

def _clean(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, (str, int, float)):
        return None
    text = unicodedata.normalize("NFC", str(value))
    text = re.sub(r"\s+", " ", text).strip()
    return text or None

def normalize_url(value: Any) -> str:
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

def _data(item: Mapping[str, Any]) -> Mapping[str, Any]:
    value = item.get("data")
    return value if isinstance(value, Mapping) else item

def _year(value: Any) -> str | None:
    match = re.search(r"(?<!\d)(\d{4})(?!\d)", str(value or ""))
    return match.group(1) if match else None

def _doi_from_item(item: Mapping[str, Any]) -> str | None:
    data = _data(item)
    value = data.get("DOI") or data.get("doi")
    doi = normalize_doi(value)
    if doi:
        return doi.casefold()
    for line in str(data.get("extra") or "").splitlines():
        match = re.match(r"(?i)^\s*doi\s*:\s*(.*?)\s*$", line)
        if match:
            doi = normalize_doi(match.group(1))
            if doi:
                return doi.casefold()
    return None

def _first_author_signature(creators: Any) -> str:
    if not isinstance(creators, list):
        return ""
    for creator in creators:
        if not isinstance(creator, Mapping) or str(creator.get("creatorType") or "author").casefold() != "author":
            continue
        if creator.get("name"):
            return normalize_text(creator["name"])
        first = str(creator.get("firstName") or "").strip()
        last = str(creator.get("lastName") or "").strip()
        return normalize_text(" ".join(part for part in (first, last) if part))
    return ""

def _candidate_author_signature(payload: Mapping[str, Any]) -> str:
    return _first_author_signature(payload.get("creators"))

def _duplicate_match(candidate: Mapping[str, Any], existing_items: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    candidate_doi = normalize_doi(candidate.get("DOI"))
    candidate_doi = candidate_doi.casefold() if candidate_doi else None
    candidate_url = normalize_url(candidate.get("url")) if candidate.get("url") else None
    candidate_title = normalize_text(candidate.get("title"))
    candidate_year = _year(candidate.get("date"))
    candidate_author = _candidate_author_signature(candidate)

    for item in existing_items:
        data = _data(item)
        if str(data.get("itemType") or "").casefold() in NON_BIBLIOGRAPHIC_TYPES:
            continue
        key = _item_key(item)
        title = normalize_text(data.get("title"))
        doi = _doi_from_item(item)
        url = normalize_url(data.get("url")) if data.get("url") else None
        year = _year(data.get("date"))
        author = _first_author_signature(data.get("creators"))

        if candidate_doi and doi and candidate_doi == doi:
            return {"status": "existing_exact", "basis": "doi", "item_key": key,
                    "title": data.get("title"), "doi": doi}
        if candidate_url and url and candidate_url == url:
            return {"status": "possible_match", "basis": "normalized_url", "item_key": key,
                    "title": data.get("title"), "doi": doi,
                    "reason": "URL identity is a strong candidate but does not alone prove the same bibliographic work."}
        if candidate_title and title and candidate_title == title:
            if candidate_year and year and candidate_year == year and candidate_author and author and candidate_author == author:
                return {"status": "possible_match", "basis": "title_year_first_author",
                        "item_key": key, "title": data.get("title"), "doi": doi,
                        "reason": "Exact title, year and first author match; review before creating a second record."}
            return {"status": "possible_match", "basis": "exact_title",
                    "item_key": key, "title": data.get("title"), "doi": doi,
                    "reason": "Exact title match needs identity review because other metadata is insufficient or differs."}
    return None

def _batch_duplicate_match(candidate: Mapping[str, Any], earlier: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    return _duplicate_match(candidate, earlier)

def _load_plan(path: str) -> dict[str, Any]:
    try:
        if path == "-":
            value = json.load(sys.stdin)
        else:
            with open(path, "r", encoding="utf-8") as handle:
                value = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PlanCommitError(f"Could not read ingestion plan JSON: {exc}", exit_code=3) from exc
    if not isinstance(value, dict):
        raise PlanCommitError("Ingestion plan must be a JSON object.", exit_code=3)
    if value.get("plan_type") != PLAN_TYPE or value.get("schema_version") != "1.0":
        raise PlanCommitError("Unsupported plan type or schema version.", exit_code=3)
    if value.get("read_only") is not True or value.get("writes_performed") is not False:
        raise PlanCommitError("Input is not a read-only review plan. Refusing to treat it as an approved write payload.", exit_code=3)
    if not isinstance(value.get("items"), list):
        raise PlanCommitError("Ingestion plan has no items array.", exit_code=3)
    return value

def _destination_identity(destination: Any) -> tuple[str, str | None]:
    if not isinstance(destination, Mapping):
        raise PlanCommitError("Plan destination is missing or malformed.", exit_code=3)
    dest_type = destination.get("type")
    key = destination.get("collection_key") or destination.get("key")
    if dest_type == "library_root":
        if key:
            raise PlanCommitError("Library-root destination must not include a collection key.", exit_code=3)
        return "library_root", None
    if dest_type == "collection":
        try:
            return "collection", validate_collection_key(str(key or ""))
        except ZoteroError as exc:
            raise PlanCommitError(f"Invalid collection destination in plan: {exc}", exit_code=3) from exc
    raise PlanCommitError(f"Unsupported plan destination type: {dest_type!r}", exit_code=3)

def _check_explicit_destination(plan_dest: tuple[str, str | None], args: argparse.Namespace) -> None:
    provided = int(bool(args.collection_key)) + int(bool(args.library_root))
    if provided > 1:
        raise PlanCommitError("Choose one destination acknowledgement: --collection-key or --library-root.", exit_code=3)
    if args.confirm and provided != 1:
        raise PlanCommitError("A commit requires explicit destination acknowledgement: --collection-key KEY or --library-root.", exit_code=3)
    if provided:
        if args.collection_key:
            try:
                supplied = ("collection", validate_collection_key(args.collection_key))
            except ZoteroError as exc:
                raise PlanCommitError(str(exc), exit_code=3) from exc
        else:
            supplied = ("library_root", None)
        if supplied != plan_dest:
            raise PlanCommitError(f"Explicit destination {supplied!r} does not match plan destination {plan_dest!r}; no write was attempted.", exit_code=3)

def _verify_destination(client: ZoteroClient, plan: Mapping[str, Any], dest: tuple[str, str | None]) -> dict[str, Any]:
    destination = plan.get("destination") if isinstance(plan.get("destination"), Mapping) else {}
    if dest[0] == "library_root":
        return {"type": "library_root", "collection_key": None, "collection_name": None}
    key = dest[1]
    try:
        value, _ = client.get_json(f"{LIBRARY_PREFIX}/collections/{key}")
    except HTTPFailure as exc:
        if exc.status == 404:
            raise PlanCommitError(f"Destination collection {key} no longer exists; no records were changed.", exit_code=4) from exc
        raise
    if not isinstance(value, Mapping):
        raise PlanCommitError(f"Zotero returned malformed data for destination collection {key}.", exit_code=4)
    data = _data(value)
    returned_key = str(data.get("key") or value.get("key") or "").upper()
    if returned_key and returned_key != key:
        raise PlanCommitError(f"Zotero returned collection {returned_key}, not requested collection {key}.", exit_code=4)
    actual_name = data.get("name")
    planned_name = destination.get("collection_name")
    warning = None
    if planned_name and actual_name and str(planned_name) != str(actual_name):
        warning = f"Collection name changed since the plan was created: plan={planned_name!r}, current={actual_name!r}; key {key} remains the destination."
    result = {"type": "collection", "collection_key": key, "collection_name": actual_name or planned_name}
    if warning:
        result["warning"] = warning
    return result

def _validate_item_payload(client: ZoteroClient, payload: Any, plan_item: Mapping[str, Any],
                           destination: tuple[str, str | None], schema_cache: dict[str, tuple[set[str], set[str]]]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise PlanCommitError("Proposed Zotero item is missing or not an object.", exit_code=3)
    item_type = str(payload.get("itemType") or "")
    plan_type = str(plan_item.get("item_type") or "")
    if not item_type or item_type != plan_type:
        raise PlanCommitError(f"Proposed itemType {item_type!r} does not match plan item type {plan_type!r}.", exit_code=3)
    if item_type.casefold() in NON_BIBLIOGRAPHIC_TYPES:
        raise PlanCommitError(f"Item type {item_type!r} is not accepted by the URL bibliography ingestion writer.", exit_code=3)
    title = _clean(payload.get("title"))
    if not title or title != _clean(plan_item.get("title")):
        raise PlanCommitError("Proposed title is missing or does not match the reviewed plan title.", exit_code=3)

    if item_type not in schema_cache:
        try:
            item_types_response, _ = client.get_json("itemTypes")
            fields_response, _ = client.get_json("itemTypeFields", {"itemType": item_type})
            creator_response, _ = client.get_json("itemTypeCreatorTypes", {"itemType": item_type})
        except ZoteroError as exc:
            raise PlanCommitError(f"Could not retrieve local Zotero schema for {item_type}: {exc}", exit_code=4) from exc

        if not isinstance(item_types_response, list) or not all(
            isinstance(row, Mapping) and row.get("itemType") for row in item_types_response
        ):
            raise PlanCommitError("Zotero returned an invalid item-type schema.", exit_code=4)
        supported_types = {str(row["itemType"]) for row in item_types_response}
        if item_type not in supported_types:
            raise PlanCommitError(f"Zotero does not report {item_type!r} as a supported item type.", exit_code=3)

        if not isinstance(fields_response, list) or not all(
            isinstance(row, Mapping) and row.get("field") for row in fields_response
        ):
            raise PlanCommitError(f"Zotero returned an invalid field schema for {item_type!r}.", exit_code=4)
        if not isinstance(creator_response, list) or not all(
            isinstance(row, Mapping) and row.get("creatorType") for row in creator_response
        ):
            raise PlanCommitError(f"Zotero returned an invalid creator-type schema for {item_type!r}.", exit_code=4)

        # /items/new is a Web API endpoint but is not implemented by the Zotero
        # Local API. Build the allowed payload schema from local schema endpoints.
        structural_fields = {"itemType", "creators", "tags", "collections", "relations"}
        allowed_fields = {str(row["field"]) for row in fields_response} | structural_fields
        allowed_creators = {str(row["creatorType"]) for row in creator_response}
        schema_cache[item_type] = (allowed_fields, allowed_creators)

    allowed_fields, allowed_creators = schema_cache[item_type]
    unknown = sorted(set(payload.keys()) - allowed_fields)
    if unknown:
        raise PlanCommitError(f"Fields are not supported by Zotero's {item_type} schema: {', '.join(unknown)}.", exit_code=3)
    if "collections" not in allowed_fields:
        raise PlanCommitError("Zotero item schema did not support collection assignment; refusing to write without schema validation.", exit_code=4)

    for field, value in payload.items():
        if field in {"itemType", "creators", "collections", "tags", "relations", "seeAlso"}:
            continue
        # Zotero bibliographic item fields are strings in its live item template.
        if not isinstance(value, str):
            raise PlanCommitError(f"Zotero field {field!r} must be a string, got {type(value).__name__}.", exit_code=3)
        if field == "url" and not value.startswith(("http://", "https://")):
            raise PlanCommitError("The proposed URL must be an absolute HTTP(S) URL.", exit_code=3)
        if field == "DOI" and not re.fullmatch(r"10\.\d{4,9}/\S+", value.strip(), flags=re.I):
            raise PlanCommitError("The proposed DOI does not match the expected DOI syntax.", exit_code=3)

    creators = payload.get("creators", [])
    if not isinstance(creators, list):
        raise PlanCommitError("creators must be an array.", exit_code=3)
    for index, creator in enumerate(creators):
        if not isinstance(creator, Mapping):
            raise PlanCommitError(f"Creator {index + 1} must be an object.", exit_code=3)
        allowed_creator_fields = {"creatorType", "firstName", "lastName", "name"}
        extra = sorted(set(creator.keys()) - allowed_creator_fields)
        if extra:
            raise PlanCommitError(f"Creator {index + 1} contains unsupported keys: {', '.join(extra)}.", exit_code=3)
        role = str(creator.get("creatorType") or "")
        if role not in allowed_creators:
            raise PlanCommitError(f"Creator type {role!r} is not supported for Zotero item type {item_type!r}.", exit_code=3)
        has_literal = bool(_clean(creator.get("name")))
        has_personal = bool(_clean(creator.get("firstName")) or _clean(creator.get("lastName")))
        if has_literal == has_personal:
            raise PlanCommitError(f"Creator {index + 1} must contain either a corporate name or a personal name, not both/neither.", exit_code=3)
        for key in ("name", "firstName", "lastName"):
            if key in creator and not isinstance(creator[key], str):
                raise PlanCommitError(f"Creator {index + 1} field {key!r} must be a string.", exit_code=3)

    collections = payload.get("collections", [])
    if not isinstance(collections, list) or not all(isinstance(k, str) for k in collections):
        raise PlanCommitError("collections must be an array of collection keys.", exit_code=3)
    if destination[0] == "collection":
        if collections != [destination[1]]:
            raise PlanCommitError("Proposed item's collections must contain exactly the plan's destination collection key.", exit_code=3)
    elif collections:
        raise PlanCommitError("Library-root plan contains a non-empty collections list; refusing to write to a different destination.", exit_code=3)

    # Return a defensive copy; no unknown fields are silently removed.
    return json.loads(json.dumps(payload, ensure_ascii=False))

def _check_provenance(plan_item: Mapping[str, Any], payload: Mapping[str, Any]) -> list[str]:
    provenance = plan_item.get("field_provenance")
    if not isinstance(provenance, Mapping):
        raise PlanCommitError("Field provenance is missing; the record is not eligible for writing.", exit_code=3)
    required_sources = {"title": "title", "itemType": "item_type"}
    for payload_field, source_field in FIELD_SOURCE_MAP.items():
        if payload_field in payload and payload.get(payload_field) not in (None, ""):
            required_sources[payload_field] = source_field
    if payload.get("creators"):
        required_sources["creators"] = "authors"

    warnings = []
    for payload_field, source_field in required_sources.items():
        entry = provenance.get(source_field)
        if not isinstance(entry, Mapping):
            raise PlanCommitError(f"No field provenance for {source_field!r} (payload field {payload_field!r}).", exit_code=3)
        source_url = entry.get("source_url")
        evidence = entry.get("evidence")
        if not isinstance(source_url, str) or not isinstance(evidence, str) or not evidence.strip():
            raise PlanCommitError(f"Provenance for {source_field!r} lacks a source URL or evidence.", exit_code=3)
        try:
            source_parts = urlsplit(source_url)
        except ValueError as exc:
            raise PlanCommitError(f"Provenance source URL for {source_field!r} is invalid.", exit_code=3) from exc
        if source_parts.scheme.casefold() not in {"http", "https"} or not source_parts.hostname:
            raise PlanCommitError(f"Provenance source URL for {source_field!r} must be an absolute HTTP(S) URL.", exit_code=3)
        status = str(entry.get("verification_status") or "unverified")
        if status in {"unverified", "conflicting"}:
            raise PlanCommitError(f"Provenance for {source_field!r} is marked {status}; resolve it before writing.", exit_code=3)
        if status == "inferred":
            warnings.append(f"Field {source_field!r} was inferred; review it carefully.")
    return warnings

def _ready_plan_item(item: Mapping[str, Any], plan_dest: tuple[str, str | None]) -> tuple[bool, str]:
    if item.get("recommended_action") != "ready_to_create":
        return False, f"Plan action is {item.get('recommended_action')!r}, not ready_to_create."
    if item.get("metadata_status") != "ready":
        return False, f"Metadata status is {item.get('metadata_status')!r}, not ready."
    if item.get("duplicate_status") != "no_match":
        return False, f"Duplicate status is {item.get('duplicate_status')!r}, not no_match."
    validation = item.get("validation")
    if not isinstance(validation, Mapping) or validation.get("is_valid") is not True or validation.get("blocking_issues"):
        return False, "Metadata validation is missing or contains blocking issues."
    if item.get("conflicts"):
        return False, "Unresolved metadata conflicts remain."
    item_dest = _destination_identity(item.get("destination"))
    if item_dest != plan_dest:
        return False, "Item destination does not match the plan destination."
    return True, "Eligible for preflight."

def _plan_payload_items(plan: Mapping[str, Any], plan_dest: tuple[str, str | None]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    eligible = []
    results = []
    for item in plan["items"]:
        if not isinstance(item, Mapping):
            results.append({"input_index": None, "status": "blocked", "reason": "Plan item is not an object."})
            continue
        idx = item.get("input_index")
        ok, reason = _ready_plan_item(item, plan_dest)
        if not ok:
            results.append({"input_index": idx, "title": item.get("title"), "status": "skipped_plan_review", "reason": reason})
            continue
        payload = item.get("proposed_zotero_item")
        if not isinstance(payload, dict):
            results.append({"input_index": idx, "title": item.get("title"), "status": "blocked", "reason": "No proposed Zotero JSON payload."})
            continue
        try:
            provenance_warnings = _check_provenance(item, payload)
        except PlanCommitError as exc:
            results.append({"input_index": idx, "title": item.get("title"), "status": "blocked_validation", "reason": str(exc)})
            continue
        eligible.append({"input_index": idx, "plan_item": dict(item), "payload": payload, "provenance_warnings": provenance_warnings})
    return eligible, results

def _extract_result_key(value: Any) -> str | None:
    """Extract a Zotero item key from either Local API response representation.

    Zotero's Local API may return the created item's key as a string, whereas
    other responses/translators may return an item-shaped object.
    """
    if isinstance(value, str):
        key = value.strip()
        return key or None
    if isinstance(value, Mapping):
        if value.get("key"):
            return str(value["key"])
        data = value.get("data")
        if isinstance(data, Mapping) and data.get("key"):
            return str(data["key"])
    return None

def _write_result_rows(result: Mapping[str, Any], eligible: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    buckets = [
        ("successful", "created"),
        ("success", "created"),
        ("unchanged", "unchanged"),
        ("failed", "failed"),
    ]
    used_indexes = set()
    for source_bucket, status in buckets:
        bucket = result.get(source_bucket, {})
        if not isinstance(bucket, Mapping):
            continue
        for raw_index, value in bucket.items():
            try:
                index = int(raw_index)
            except (TypeError, ValueError):
                continue
            if index < 0 or index >= len(eligible) or index in used_indexes:
                continue
            used_indexes.add(index)
            row = eligible[index]
            rows.append({
                "input_index": row["input_index"],
                "title": row["plan_item"].get("title"),
                "status": status,
                "item_key": _extract_result_key(value),
                "details": value if status == "failed" else None,
            })
    for index, row in enumerate(eligible):
        if index not in used_indexes:
            rows.append({
                "input_index": row["input_index"],
                "title": row["plan_item"].get("title"),
                "status": "outcome_unknown",
                "item_key": None,
                "details": "Zotero did not report a per-item result for this submitted record; inspect Zotero before retrying.",
            })
    return sorted(rows, key=lambda row: (row["input_index"] is None, row["input_index"] if row["input_index"] is not None else -1))

def _run(client: ZoteroClient, plan: Mapping[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    plan_dest = _destination_identity(plan.get("destination"))
    _check_explicit_destination(plan_dest, args)
    destination = _verify_destination(client, plan, plan_dest)
    eligible, initial_rows = _plan_payload_items(plan, plan_dest)
    output_rows = list(initial_rows)
    if not eligible:
        blocked = any(row.get("status") in {"blocked", "blocked_validation"} for row in output_rows)
        return {
            "ok": not blocked, "operation": "zotero_create_from_plan", "dry_run": not args.confirm,
            "writes_performed": False, "destination": destination, "items": output_rows,
            "candidate_count": 0, "created_count": 0,
            "message": (
                "No records were written because one or more candidate payloads failed provenance or validation checks."
                if blocked else
                "No plan items are eligible for Zotero creation. Nothing was written."
            )
        }

    # Validate every proposed payload against Zotero's live local item/creator schema
    # before performing any writes. If one payload is invalid, fail the entire preflight.
    schema_cache: dict[str, tuple[set[str], set[str]]] = {}
    preflight_errors = []
    valid = []
    for row in eligible:
        try:
            payload = _validate_item_payload(client, row["payload"], row["plan_item"], plan_dest, schema_cache)
            row["payload"] = payload
            valid.append(row)
        except PlanCommitError as exc:
            preflight_errors.append({"input_index": row["input_index"], "title": row["plan_item"].get("title"), "error": str(exc)})
    if preflight_errors:
        return {
            "ok": False, "operation": "zotero_create_from_plan", "dry_run": not args.confirm,
            "writes_performed": False, "destination": destination, "items": output_rows,
            "preflight_errors": preflight_errors, "candidate_count": len(eligible), "created_count": 0,
            "message": "Preflight failed. No Zotero records were written."
        }

    # Recheck against the current library immediately before any possible write.
    existing = client.fetch_all(f"{LIBRARY_PREFIX}/items/top")
    pending: list[dict[str, Any]] = []
    batch_prior: list[Mapping[str, Any]] = []
    for row in valid:
        payload = row["payload"]
        match = _duplicate_match(payload, existing)
        if match:
            status = "skip_existing" if match["status"] == "existing_exact" else "needs_review_duplicate"
            output_rows.append({
                "input_index": row["input_index"], "title": row["plan_item"].get("title"),
                "status": status, "duplicate_match": match,
                "reason": "A current-library match was found after the ingestion plan was created; this record was not written."
            })
            continue
        batch_match = _batch_duplicate_match(payload, batch_prior)
        if batch_match:
            output_rows.append({
                "input_index": row["input_index"], "title": row["plan_item"].get("title"),
                "status": "needs_review_duplicate_in_batch", "duplicate_match": batch_match,
                "reason": "Another proposed record in this batch may represent the same work; this record was not written."
            })
            continue
        batch_prior.append(payload)
        payload_copy = dict(payload)
        pending.append({**row, "payload": payload_copy})

    for row in pending:
        output_rows.append({
            "input_index": row["input_index"], "title": row["plan_item"].get("title"),
            "status": "would_create" if not args.confirm else "queued_for_creation",
            "proposed_zotero_item": row["payload"],
            "provenance_warnings": row["provenance_warnings"],
        })

    if not args.confirm:
        return {
            "ok": True, "operation": "zotero_create_from_plan", "dry_run": True,
            "writes_performed": False, "destination": destination, "items": output_rows,
            "candidate_count": len(eligible), "would_create_count": len(pending), "created_count": 0,
            "message": "Read-only preflight complete. Review each payload and destination. Rerun with --confirm and explicit destination acknowledgement to request Zotero's local write authorization."
        }

    if not pending:
        return {
            "ok": True, "operation": "zotero_create_from_plan", "dry_run": False,
            "writes_performed": False, "destination": destination, "items": output_rows,
            "candidate_count": len(eligible), "created_count": 0,
            "message": "No records remained eligible after the current-library duplicate recheck. Nothing was written."
        }

    created_result = client.create_items([row["payload"] for row in pending], confirmed=True)
    write_rows = _write_result_rows(created_result, pending)
    output_rows = [row for row in output_rows if row.get("status") != "queued_for_creation"] + write_rows
    successful = sum(row["status"] == "created" for row in write_rows)
    failed = sum(row["status"] in {"failed", "outcome_unknown"} for row in write_rows)
    uncertain = any(
        isinstance(value, Mapping) and value.get("outcome_uncertain")
        for value in (created_result.get("failed") or {}).values()
    )
    return {
        "ok": failed == 0,
        "operation": "zotero_create_from_plan",
        "dry_run": False,
        "writes_performed": bool(successful or failed or created_result.get("unchanged")),
        "destination": destination,
        "items": sorted(output_rows, key=lambda row: (row.get("input_index") is None, row.get("input_index") if row.get("input_index") is not None else -1)),
        "candidate_count": len(eligible),
        "submitted_count": len(pending),
        "created_count": successful,
        "failed_count": failed,
        "outcome_uncertain": uncertain,
        "message": (
            "Zotero reported one or more failed or unconfirmed item outcomes. Inspect Zotero before retrying."
            if failed or uncertain else
            "Zotero returned per-item creation results. Review the item keys and statuses."
        ),
    }

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate a reviewed ingestion plan and optionally create records in local Zotero.")
    parser.add_argument("plan_json", help="Reviewable ingestion-plan JSON file, or - for stdin")
    parser.add_argument("--confirm", action="store_true", help="Commit eligible records after preflight and request local Zotero write authorization.")
    destination = parser.add_mutually_exclusive_group()
    destination.add_argument("--collection-key", help="Explicitly acknowledge the exact collection key in the plan.")
    destination.add_argument("--library-root", action="store_true", help="Explicitly acknowledge the library-root destination in the plan.")
    args = parser.parse_args(argv)
    try:
        plan = _load_plan(args.plan_json)
        client = ZoteroClient()
        result = _run(client, plan, args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result.get("ok"):
            return 5 if result.get("writes_performed") else 3
        if any(str(row.get("status", "")).startswith("needs_review") or row.get("status") in {"blocked", "blocked_validation", "skipped_plan_review"} for row in result.get("items", [])):
            return 2
        return 0
    except PlanCommitError as exc:
        print(json.dumps({"ok": False, "operation": "zotero_create_from_plan", "writes_performed": False,
                          "error": str(exc), "details": exc.details}, ensure_ascii=False, indent=2), file=sys.stderr)
        return exc.exit_code
    except ZoteroError as exc:
        print(json.dumps({"ok": False, "operation": "zotero_create_from_plan", "writes_performed": False,
                          "error": str(exc), "code": getattr(exc, "code", "zotero_error"),
                          "details": getattr(exc, "details", None)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return getattr(exc, "exit_code", 4)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(json.dumps({"ok": False, "operation": "zotero_create_from_plan", "writes_performed": False,
                          "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 3

if __name__ == "__main__":
    raise SystemExit(main())

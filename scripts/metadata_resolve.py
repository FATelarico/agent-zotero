#!/usr/bin/env python3
"""Resolve multiple provenance-aware metadata candidates without network access.

Input may be:
  - one candidate object,
  - a list of candidate objects, or
  - {"candidates": [candidate, ...]}.

Candidates for the same input_url are reconciled together. Conflicts are preserved
and flagged; this script never fetches pages or modifies Zotero.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SOURCE_PRIORITY = {
    "doi_registry": 6,
    "publisher": 5,
    "official_institution": 5,
    "repository": 4,
    "supplied_page": 3,
    "other": 1,
}
STATUS_PRIORITY = {
    "verified": 3,
    "reported": 2,
    "inferred": 1,
    "unverified": 0,
    "conflicting": -1,
}
FIELD_SOURCE_PRIORITY = {
    "doi": {"doi_registry": 7, "publisher": 5, "official_institution": 4, "repository": 4, "supplied_page": 3, "other": 1},
    "isbn": {"publisher": 6, "official_institution": 5, "repository": 4, "supplied_page": 3, "doi_registry": 2, "other": 1},
    "issn": {"publisher": 6, "doi_registry": 5, "repository": 4, "supplied_page": 3, "other": 1},
    "institution": {"official_institution": 7, "publisher": 5, "repository": 4, "supplied_page": 3, "other": 1},
    "report_number": {"official_institution": 7, "publisher": 5, "repository": 4, "supplied_page": 3, "other": 1},
    "publication_title": {"publisher": 6, "doi_registry": 5, "repository": 4, "supplied_page": 3, "other": 1},
}
FIELDS = (
    "title", "authors", "date", "year", "doi", "isbn", "issn", "url",
    "publication_title", "publisher", "institution", "report_number",
    "volume", "issue", "pages", "edition", "abstract", "language",
)

def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, (str, int, float)):
        return None
    text = unicodedata.normalize("NFC", str(value))
    text = re.sub(r"\s+", " ", text).strip()
    return text or None

def _norm_doi(value: Any) -> str | None:
    text = _clean_text(value)
    if not text:
        return None
    text = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", text, flags=re.I)
    text = text.strip().rstrip(".,;)")
    return text.casefold() or None

def _norm_url(value: Any) -> str | None:
    text = _clean_text(value)
    if not text:
        return None
    try:
        p = urlsplit(text)
        if p.scheme.casefold() not in {"http", "https"} or not p.hostname:
            return text
        host = p.hostname.casefold()
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = p.port
        netloc = host if port is None or (p.scheme.casefold() == "http" and port == 80) or (p.scheme.casefold() == "https" and port == 443) else f"{host}:{port}"
        tracking = {"fbclid", "gclid", "mc_cid", "mc_eid"}
        query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                 if not k.casefold().startswith("utm_") and k.casefold() not in tracking]
        return urlunsplit((p.scheme.casefold(), netloc, p.path or "/", urlencode(query, doseq=True), ""))
    except (ValueError, UnicodeError):
        return text

def _norm_value(field: str, value: Any) -> str:
    if field == "doi":
        return (_norm_doi(value) or "").casefold()
    if field == "url":
        # Host/scheme are normalized by _norm_url; preserve path case because
        # URL paths may be case-sensitive.
        return _norm_url(value) or ""
    if field == "authors":
        if not isinstance(value, list):
            return str(value).strip().casefold()
        bits = []
        for author in value:
            if isinstance(author, dict):
                bits.append("|".join(str(author.get(k) or "").strip().casefold()
                                     for k in ("literal", "last_name", "first_name", "creator_type")))
            else:
                bits.append(str(author).strip().casefold())
        return ";".join(bits)
    if field in {"year"}:
        return str(value).strip()
    return (_clean_text(value) or "").casefold()

def _field_rank(field: str, candidate: dict[str, Any]) -> tuple[int, int, int]:
    prov = candidate.get("field_provenance", {}).get(field, {})
    source = prov.get("source_type", "other")
    source_score = FIELD_SOURCE_PRIORITY.get(field, {}).get(source, SOURCE_PRIORITY.get(source, 1))
    status = prov.get("verification_status", "unverified")
    status_score = STATUS_PRIORITY.get(status, 0)
    # Source authority is deliberately the primary factor; verification breaks ties.
    return (source_score, status_score, -int(candidate.get("_input_order", 0)))

def _source_info(candidate: dict[str, Any], field: str) -> dict[str, Any]:
    prov = candidate.get("field_provenance", {}).get(field, {})
    return {
        "source_url": prov.get("source_url") or candidate.get("canonical_url") or candidate.get("input_url"),
        "source_type": prov.get("source_type", "other"),
        "verification_status": prov.get("verification_status", "unverified"),
        "evidence": prov.get("evidence", ""),
    }

def _norm_item_type(value: Any) -> str:
    text = _clean_text(value) or ""
    compact = re.sub(r"[^a-z0-9]", "", text.casefold())
    aliases = {
        "article": "journalarticle",
        "journalarticle": "journalarticle",
        "bookchapter": "booksection",
        "chapter": "booksection",
        "proceedingspaper": "conferencepaper",
        "conferencepaper": "conferencepaper",
        "webpage": "webpage",
        "website": "webpage",
        "workingpaper": "report",
        "technicalreport": "report",
        "institutionalreport": "report",
        "dissertation": "thesis",
        "doctoraldissertation": "thesis",
        "software": "computerprogram",
    }
    return aliases.get(compact, compact)

def _item_type_rank(candidate: dict[str, Any]) -> tuple[int, int, int]:
    prov = candidate.get("field_provenance", {}).get("item_type", {})
    source = prov.get("source_type", "other")
    status = prov.get("verification_status", "unverified")
    return (SOURCE_PRIORITY.get(source, 1), STATUS_PRIORITY.get(status, 0), -int(candidate.get("_input_order", 0)))

def resolve_group(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    if not candidates:
        raise ValueError("No metadata candidates supplied")
    input_url = candidates[0].get("input_url")
    for c in candidates:
        if not isinstance(c, dict) or not c.get("input_url"):
            raise ValueError("Every candidate must be an object with input_url")
        if c.get("input_url") != input_url:
            raise ValueError("resolve_group accepts candidates for one input_url only")

    warnings: list[str] = []
    conflicts: list[dict[str, Any]] = []
    for candidate in candidates:
        existing_conflicts = candidate.get("conflicts", [])
        if isinstance(existing_conflicts, list):
            for existing_conflict in existing_conflicts:
                if existing_conflict not in conflicts:
                    conflicts.append(existing_conflict)
        candidate_warnings = candidate.get("warnings", [])
        if isinstance(candidate_warnings, list):
            for warning in candidate_warnings:
                if warning not in warnings:
                    warnings.append(warning)
    resolved_fields: dict[str, Any] = {}
    provenance: dict[str, Any] = {}

    for field in FIELDS:
        values = []
        for c in candidates:
            val = c.get("fields", {}).get(field)
            if val is None or val == "" or val == []:
                continue
            values.append((c, val, _norm_value(field, val)))
        if not values:
            continue
        groups: dict[str, list[tuple[dict[str, Any], Any, str]]] = defaultdict(list)
        for item in values:
            groups[item[2]].append(item)
        ranked = sorted(values, key=lambda x: _field_rank(field, x[0]), reverse=True)
        chosen_c, chosen_val, chosen_norm = ranked[0]
        distinct = list(groups.keys())
        if len(distinct) > 1:
            contenders = []
            for norm, group in groups.items():
                best = max(group, key=lambda x: _field_rank(field, x[0]))
                contenders.append((best, norm))
            contenders.sort(key=lambda x: _field_rank(field, x[0][0]), reverse=True)
            top, top_norm = contenders[0]
            second, second_norm = contenders[1]
            top_rank = _field_rank(field, top[0])
            second_rank = _field_rank(field, second[0])
            score_gap = (top_rank[0] - second_rank[0]) * 10 + (top_rank[1] - second_rank[1])
            severe = field in {"title", "authors", "year", "date", "doi", "isbn", "issn"}
            resolvable = score_gap >= 20 and top_rank[0] >= 4 and top_rank[1] >= 2
            conflict = {
                "field": field,
                "chosen_value": top[1],
                "chosen_source": _source_info(top[0], field),
                "alternatives": [
                    {"value": v[1], "source": _source_info(v[0], field)}
                    for v, _norm in contenders[1:]
                ],
                "resolution": "preferred_by_source_priority" if resolvable else "unresolved",
            }
            conflicts.append(conflict)
            if resolvable and not (field in {"doi", "isbn", "issn"}):
                resolved_fields[field] = top[1]
                provenance[field] = _source_info(top[0], field)
                warnings.append(f"Conflicting {field} values; selected the higher-priority source but review is required.")
            else:
                # Keep the best-supported value visible for review, but never imply the conflict is settled.
                resolved_fields[field] = top[1]
                provenance[field] = _source_info(top[0], field)
                warnings.append(f"Conflicting {field} values require review.")
            continue
        resolved_fields[field] = chosen_val
        provenance[field] = _source_info(chosen_c, field)

    item_types = [(c, c.get("item_type")) for c in candidates if c.get("item_type")]
    item_type = None
    if item_types:
        item_types.sort(key=lambda pair: _item_type_rank(pair[0]), reverse=True)
        item_type = item_types[0][1]
        provenance["item_type"] = _source_info(item_types[0][0], "item_type")
        unique_types = {_norm_item_type(v) for _, v in item_types}
        if len(unique_types) > 1:
            conflicts.append({
                "field": "item_type",
                "chosen_value": item_type,
                "chosen_source": _source_info(item_types[0][0], "item_type"),
                "alternatives": [
                    {"value": v, "source": _source_info(c, "item_type")}
                    for c, v in item_types[1:] if _norm_item_type(v) != _norm_item_type(item_type)
                ],
                "resolution": "unresolved",
            })
            warnings.append("Conflicting item types require review.")

    # Canonical URL comes from a candidate whose canonical_url exists; never infer it from a different work.
    canonical = next((c.get("canonical_url") for c in candidates if c.get("canonical_url")), None)
    all_warnings = []
    for c in candidates:
        for w in c.get("warnings", []) if isinstance(c.get("warnings", []), list) else []:
            if w not in all_warnings:
                all_warnings.append(w)
    for w in warnings:
        if w not in all_warnings:
            all_warnings.append(w)

    match = next((c.get("zotero_match") for c in candidates if c.get("zotero_match")), None)
    candidate_statuses = {c.get("status") for c in candidates}
    status = "needs_review" if conflicts or candidate_statuses.intersection({"needs_review", "inaccessible", "insufficient_evidence"}) else "ready"
    if not resolved_fields.get("title"):
        status = "insufficient_evidence"
        all_warnings.append("No title was resolved from the supplied candidates.")
    elif "inaccessible" in candidate_statuses:
        status = "needs_review"
        all_warnings.append("At least one source candidate was inaccessible; verify whether the available evidence is sufficient.")
    elif "insufficient_evidence" in candidate_statuses:
        status = "needs_review"
        all_warnings.append("At least one source candidate reports insufficient evidence.")

    return {
        "schema_version": "1.0",
        "input_url": input_url,
        "canonical_url": canonical,
        "status": status,
        "item_type": item_type,
        "fields": resolved_fields,
        "field_provenance": provenance,
        "zotero_match": match or {"status": "not_checked", "matches": []},
        "conflicts": conflicts,
        "warnings": all_warnings,
        "candidate_count": len(candidates),
    }

def load_input(path: str) -> Any:
    if path == "-":
        return json.load(sys.stdin)
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def resolve_payload(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict) and "candidates" in payload:
        candidates = payload["candidates"]
    elif isinstance(payload, list):
        candidates = payload
    elif isinstance(payload, dict):
        candidates = [payload]
    else:
        raise ValueError("Input must be a candidate object, a list, or an object with 'candidates'")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("'candidates' must be a non-empty list")
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for i, c in enumerate(candidates):
        if not isinstance(c, dict) or not isinstance(c.get("input_url"), str):
            raise ValueError(f"Candidate {i} must be an object with string input_url")
        c = dict(c)
        c["_input_order"] = i
        grouped[c["input_url"]].append(c)
    return [resolve_group(group) for group in grouped.values()]

def main() -> int:
    parser = argparse.ArgumentParser(description="Reconcile provenance-aware bibliographic metadata candidates.")
    parser.add_argument("input", nargs="?", default="-", help="JSON input file, or - for stdin (default)")
    parser.add_argument("--output", help="Write result JSON to this path instead of stdout")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON (default)")
    args = parser.parse_args()
    try:
        payload = load_input(args.input)
        results = resolve_payload(payload)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 3
    output: Any = results[0] if len(results) == 1 else {"results": results}
    encoded = json.dumps(output, indent=2 if args.pretty or True else None, ensure_ascii=False) + "\n"
    if args.output:
        Path(args.output).write_text(encoded, encoding="utf-8")
    else:
        sys.stdout.write(encoded)
    return 0 if all(r["status"] == "ready" for r in results) else 2

if __name__ == "__main__":
    raise SystemExit(main())

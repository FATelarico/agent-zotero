#!/usr/bin/env python3
"""Normalize and validate a provenance-aware bibliographic candidate.

No network access. No Zotero writes. Output is an intermediate canonical record,
not a Zotero API payload; item-type-specific field mapping happens in a later stage.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ITEM_TYPES = {
    "artwork", "audioRecording", "bill", "blogPost", "book", "bookSection", "case",
    "computerProgram", "conferencePaper", "dictionaryEntry", "document",
    "email", "encyclopediaArticle", "film", "forumPost", "hearing", "instantMessage",
    "interview", "journalArticle", "letter", "magazineArticle", "manuscript", "map",
    "newspaperArticle", "patent", "podcast", "preprint", "presentation", "radioBroadcast",
    "report", "statute", "thesis", "tvBroadcast", "videoRecording", "webpage", "note",
    "attachment",
}
TYPE_ALIASES = {
    "article": "journalArticle", "journal article": "journalArticle", "journal_article": "journalArticle",
    "book chapter": "bookSection", "chapter": "bookSection", "booksection": "bookSection",
    "conference paper": "conferencePaper", "proceedings paper": "conferencePaper",
    "web page": "webpage", "website": "webpage",
    "institutional report": "report", "technical report": "report", "working paper": "report",
    "dissertation": "thesis", "doctoral thesis": "thesis", "masters thesis": "thesis",
    "computer program": "computerProgram", "software": "computerProgram",
    "audio recording": "audioRecording", "magazine article": "magazineArticle",
    "newspaper article": "newspaperArticle", "encyclopedia article": "encyclopediaArticle",
    "blog post": "blogPost", "pre-print": "preprint",
}
CANONICAL_FIELDS = (
    "title", "date", "year", "doi", "isbn", "issn", "url", "publication_title",
    "publisher", "institution", "report_number", "volume", "issue", "pages",
    "edition", "abstract", "language",
)
TRACKING_KEYS = {"fbclid", "gclid", "mc_cid", "mc_eid"}

def clean_text(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, (str, int, float)):
        return None
    value = unicodedata.normalize("NFC", str(value))
    value = re.sub(r"\s+", " ", value).strip()
    return value or None

def normalize_doi(value: Any) -> str | None:
    text = clean_text(value)
    if not text:
        return None
    text = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", text, flags=re.I)
    text = text.strip().rstrip(".,;)")
    return text.casefold() or None

def normalize_url(value: Any) -> str | None:
    text = clean_text(value)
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
        if port is not None and not ((p.scheme.casefold() == "http" and port == 80) or (p.scheme.casefold() == "https" and port == 443)):
            netloc = f"{host}:{port}"
        else:
            netloc = host
        query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                 if not k.casefold().startswith("utm_") and k.casefold() not in TRACKING_KEYS]
        return urlunsplit((p.scheme.casefold(), netloc, p.path or "/", urlencode(query, doseq=True), ""))
    except (ValueError, UnicodeError):
        return text

def normalize_year(value: Any, date_value: Any = None) -> int | None:
    if value is not None and value != "":
        try:
            year = int(value)
            if 1000 <= year <= 9999:
                return year
        except (ValueError, TypeError):
            pass
    date_text = clean_text(date_value)
    if date_text:
        match = re.match(r"^(\d{4})(?:-|$)", date_text)
        if match:
            return int(match.group(1))
    return None

def normalize_date(value: Any) -> str | None:
    text = clean_text(value)
    if not text:
        return None
    if re.fullmatch(r"\d{4}", text):
        return text
    if re.fullmatch(r"\d{4}-\d{2}", text):
        year, month = map(int, text.split("-"))
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}"
        return text
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            return text
    # Do not guess ambiguous natural-language dates.
    return text

def normalize_item_type(value: Any) -> str | None:
    text = clean_text(value)
    if not text:
        return None
    if text in ITEM_TYPES:
        return text
    key = text.casefold().replace("-", " ").replace("_", " ")
    key = re.sub(r"\s+", " ", key).strip()
    if key in TYPE_ALIASES:
        return TYPE_ALIASES[key]
    # Preserve a valid case-insensitive canonical spelling.
    for item_type in ITEM_TYPES:
        if item_type.casefold() == text.casefold():
            return item_type
    return None

def normalize_creators(authors: Any, warnings: list[str]) -> list[dict[str, str]]:
    if authors is None:
        return []
    if not isinstance(authors, list):
        warnings.append("Authors must be a list; author data was not converted.")
        return []
    creators: list[dict[str, str]] = []
    seen = set()
    for i, author in enumerate(authors):
        if isinstance(author, str):
            literal = clean_text(author)
            creator_type = "author"
            creator = {"creator_type": creator_type, "name": literal} if literal else None
        elif isinstance(author, dict):
            creator_type = clean_text(author.get("creator_type") or author.get("creatorType")) or "author"
            literal = clean_text(author.get("literal") or author.get("name"))
            first = clean_text(author.get("first_name") or author.get("firstName"))
            last = clean_text(author.get("last_name") or author.get("lastName"))
            if literal:
                creator = {"creator_type": creator_type, "name": literal}
            elif first or last:
                creator = {"creator_type": creator_type}
                if first:
                    creator["first_name"] = first
                if last:
                    creator["last_name"] = last
            else:
                creator = None
        else:
            creator = None
        if not creator:
            warnings.append(f"Author entry {i + 1} has no usable name and was omitted.")
            continue
        key = tuple((k, v.casefold()) for k, v in sorted(creator.items()))
        if key not in seen:
            seen.add(key)
            creators.append(creator)
    return creators

def normalize_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    warnings = list(candidate.get("warnings", [])) if isinstance(candidate.get("warnings", []), list) else []
    fields_in = candidate.get("fields", {})
    if not isinstance(fields_in, dict):
        fields_in = {}
        warnings.append("Input fields was not an object.")
    fields: dict[str, Any] = {}
    for field in CANONICAL_FIELDS:
        raw = fields_in.get(field)
        if raw is None or raw == "":
            continue
        if field == "doi":
            value = normalize_doi(raw)
            if value and not re.fullmatch(r"10\.\d{4,9}/\S+", value, flags=re.I):
                warnings.append("DOI format could not be validated; manual review is required.")
        elif field == "url":
            value = normalize_url(raw)
            if value and not value.startswith(("http://", "https://")):
                warnings.append("URL is not an absolute HTTP(S) URL.")
        elif field == "date":
            value = normalize_date(raw)
        elif field == "year":
            value = normalize_year(raw, fields_in.get("date"))
            if value is None:
                warnings.append("Year could not be normalized to a four-digit integer.")
        else:
            value = clean_text(raw)
        if value is not None:
            fields[field] = value

    if "year" not in fields and "date" in fields:
        derived = normalize_year(None, fields["date"])
        if derived:
            fields["year"] = derived

    creators = normalize_creators(fields_in.get("authors", candidate.get("creators")), warnings)

    item_type = normalize_item_type(candidate.get("item_type") or candidate.get("zotero_item_type"))
    if not item_type:
        warnings.append("Item type is missing or unsupported; a Zotero item type must be reviewed.")
    if not fields.get("title"):
        warnings.append("Title is missing; record is not ready for output.")
    if fields.get("year") and fields.get("date"):
        date_year = normalize_year(None, fields["date"])
        if date_year and date_year != fields["year"]:
            warnings.append(f"Year ({fields['year']}) conflicts with date ({fields['date']}).")

    conflicts = candidate.get("conflicts", [])
    if not isinstance(conflicts, list):
        conflicts = []
        warnings.append("Conflicts field was malformed and has been reset.")

    status = candidate.get("status", "ready")
    blocking = []
    if not fields.get("title"):
        blocking.append("missing_title")
    if not item_type:
        blocking.append("unsupported_item_type")
    if conflicts:
        blocking.append("metadata_conflicts")
    if any("conflict" in w.casefold() or "manual review" in w.casefold() or "unsupported" in w.casefold() for w in warnings):
        blocking.append("review_warning")
    if status in {"needs_review", "insufficient_evidence", "inaccessible"}:
        blocking.append(status)

    if "missing_title" in blocking:
        status = "insufficient_evidence"
    elif blocking:
        status = "needs_review"
    else:
        status = "ready"

    provenance = candidate.get("field_provenance", {})
    if not isinstance(provenance, dict):
        provenance = {}
        warnings.append("Field provenance was malformed.")
    # Remove authors from fields: creators are the normalized representation.
    return {
        "schema_version": "1.0",
        "input_url": candidate.get("input_url"),
        "canonical_url": normalize_url(candidate.get("canonical_url") or fields.get("url")),
        "status": status,
        "item_type": item_type,
        "fields": fields,
        "creators": creators,
        "field_provenance": provenance,
        "zotero_match": candidate.get("zotero_match") or {"status": "not_checked", "matches": []},
        "conflicts": conflicts,
        "warnings": list(dict.fromkeys(warnings)),
        "validation": {
            "is_valid": not blocking,
            "blocking_issues": list(dict.fromkeys(blocking)),
            "recommended_fields_missing": [
                f for f in ("authors", "date", "doi", "url")
                if (f == "authors" and not creators) or (f != "authors" and not fields.get(f))
            ],
        },
    }

def load_json(path: str) -> Any:
    if path == "-":
        return json.load(sys.stdin)
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def main() -> int:
    parser = argparse.ArgumentParser(description="Normalize and validate a provenance-aware Zotero metadata candidate.")
    parser.add_argument("input", nargs="?", default="-", help="Candidate JSON file, or - for stdin")
    parser.add_argument("--output", help="Write normalized JSON to this path instead of stdout")
    args = parser.parse_args()
    try:
        payload = load_json(args.input)
        if isinstance(payload, dict) and "results" in payload and isinstance(payload["results"], list):
            normalized = [normalize_candidate(x) for x in payload["results"]]
        elif isinstance(payload, list):
            normalized = [normalize_candidate(x) for x in payload]
        elif isinstance(payload, dict):
            normalized = normalize_candidate(payload)
        else:
            raise ValueError("Input must be a candidate object or a list of candidate objects")
    except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 3
    encoded = json.dumps(normalized, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        Path(args.output).write_text(encoded, encoding="utf-8")
    else:
        sys.stdout.write(encoded)
    records = normalized if isinstance(normalized, list) else [normalized]
    return 0 if all(r["status"] == "ready" for r in records) else 2

if __name__ == "__main__":
    raise SystemExit(main())

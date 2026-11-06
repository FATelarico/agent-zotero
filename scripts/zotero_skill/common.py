#!/usr/bin/env python3
"""Safe, standard-library-only client for Zotero Desktop's Local API."""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

DEFAULT_API_BASE = "http://localhost:23119/api/"
DEFAULT_BBT_RPC = "http://localhost:23119/better-bibtex/json-rpc"
LIBRARY_PREFIX = "users/0"
ITEM_KEY_RE = re.compile(r"^[23456789ABCDEFGHIJKLMNPQRSTUVWXYZ]{8}$")
ITEM_KEY_BATCH_SIZE = 50  # Zotero documents a maximum of 50 keys per itemKey request.
DOI_RE = re.compile(r"10\.\d{4,9}/\S+", re.IGNORECASE)
BIB_ENTRY_RE = re.compile(r"@([A-Za-z][A-Za-z0-9_-]*)\s*([({])")
CITATION_KEY_LINE_RE = re.compile(r"(?im)^\s*(?:citation\s*key|citationkey)\s*:\s*([^\s]+)\s*$")

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_CONNECTION = 3
EXIT_API = 4
EXIT_NO_MATCH = 5
EXIT_CONFLICT = 6
EXIT_IO = 7


class ZoteroError(Exception):
    exit_code = EXIT_API
    code = "zotero_error"

    def __init__(self, message: str, *, details: Any = None):
        super().__init__(message)
        self.details = details


class InputError(ZoteroError):
    exit_code = EXIT_INPUT
    code = "invalid_input"


class ConnectionFailure(ZoteroError):
    exit_code = EXIT_CONNECTION
    code = "connection_unavailable"


class MalformedResponse(ZoteroError):
    exit_code = EXIT_API
    code = "malformed_response"


class SafetyError(ZoteroError):
    exit_code = EXIT_INPUT
    code = "safety_guard"


class NoMatchError(ZoteroError):
    exit_code = EXIT_NO_MATCH
    code = "no_match"


class WriteConflictError(ZoteroError):
    exit_code = EXIT_CONFLICT
    code = "write_conflict"


class LocalIOError(ZoteroError):
    exit_code = EXIT_IO
    code = "local_io_error"


class HTTPFailure(ZoteroError):
    def __init__(self, status: int, url: str, body: str = "", headers: Mapping[str, Any] | None = None):
        self.status = status
        self.url = url
        self.body = body[:1000]
        self.headers = dict(headers or {})
        self.code = "http_error"
        self.exit_code = EXIT_API
        if status == 403:
            message = "HTTP 403 Forbidden. The Zotero Local API may be disabled in Settings > Advanced."
        elif status == 404:
            message = "HTTP 404 Not Found. The item may not exist, or this endpoint may be unsupported."
        elif status in (405, 501):
            message = f"HTTP {status}. This endpoint or operation is not supported by the running Zotero version."
        elif status == 401:
            message = "HTTP 401 Unauthorized. A local write authorization may be missing or expired."
        elif status == 412:
            message = "HTTP 412 Precondition Failed. The local Zotero data changed or the server ID did not match."
        elif status == 428:
            message = "HTTP 428 Precondition Required. This Zotero version requires a server ID or version precondition."
        else:
            message = f"HTTP {status} from the local Zotero service."
        super().__init__(message, details={"status": status, "url": url, "body": self.body})


def _header_value(headers: Mapping[str, Any], name: str) -> Any:
    target = name.casefold()
    for key, value in headers.items():
        if str(key).casefold() == target:
            return value
    return None


@dataclass
class HTTPResponse:
    status: int
    headers: Mapping[str, Any]
    body: bytes
    url: str

    def text(self) -> str:
        content_type = str(_header_value(self.headers, "Content-Type") or "")
        match = re.search(r"charset=([A-Za-z0-9._-]+)", content_type, re.IGNORECASE)
        encoding = match.group(1) if match else "utf-8"
        try:
            return self.body.decode(encoding, "replace")
        except LookupError:
            return self.body.decode("utf-8", "replace")


class NoProxyHandler(urllib.request.ProxyHandler):
    """Suppress urllib's environment-based proxy handler and keep requests direct."""

    def __init__(self):
        super().__init__({})

    def http_open(self, request):
        return None

    def https_open(self, request):
        return None


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Do not let urllib follow redirects to file:// or arbitrary network hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_local_url(url: str, *, allowed_prefixes: Sequence[str] = ("/api/",)) -> str:
    """Validate a URL before any request; only the Zotero loopback service is allowed."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise SafetyError(f"Invalid URL: {exc}") from exc
    if parts.scheme != "http":
        raise SafetyError("Only plain HTTP to the local Zotero service is permitted.")
    if (parts.hostname or "").lower() not in {"localhost", "127.0.0.1", "::1"}:
        raise SafetyError("Blocked non-loopback URL; library data must remain on the local Zotero service.")
    if port != 23119:
        raise SafetyError("Blocked URL on a port other than Zotero's documented local port 23119.")
    if parts.username or parts.password or parts.fragment:
        raise SafetyError("URLs with credentials or fragments are not permitted.")
    decoded_path = urllib.parse.unquote(parts.path)
    if "\\" in decoded_path or any(segment in {".", ".."} for segment in decoded_path.split("/")):
        raise SafetyError("Path traversal is not permitted in local service URLs.")
    if not any(parts.path.startswith(prefix) for prefix in allowed_prefixes):
        raise SafetyError(f"Blocked URL path outside the documented local service: {parts.path!r}")
    return url


def validate_item_key(value: str) -> str:
    key = (value or "").strip().upper()
    if not ITEM_KEY_RE.fullmatch(key):
        raise InputError(
            f"Invalid Zotero item key {value!r}. Expected 8 characters from 23456789ABCDEFGHIJKLMNPQRSTUVWXYZ. "
            "A Zotero item key is not a BibTeX citation key."
        )
    return key


def validate_collection_key(value: str) -> str:
    return validate_item_key(value)


def validate_citation_key(value: str) -> str:
    key = (value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:+/-]*", key):
        raise InputError(f"Citation key {value!r} contains characters unsafe for automatic insertion. Review the key manually; it was not altered.")
    return key


def _safe_relative_api_path(path: str) -> str:
    if path.startswith("/") or "?" in path or "#" in path or "://" in path or "\\" in path:
        raise SafetyError("API paths must be relative paths without a scheme, query, fragment, or backslash.")
    if any(segment in {".", ".."} for segment in path.split("/")):
        raise SafetyError("Path traversal is not permitted in API routes.")
    return path


def _parse_json(text: str, *, context: str) -> Any:
    if not text.strip():
        raise MalformedResponse(f"The local service returned an empty response where JSON was expected ({context}).")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise MalformedResponse(f"The local service returned malformed JSON ({context}): {exc.msg} at byte {exc.pos}.") from exc


def _response_items(value: Any, *, context: str) -> list[dict[str, Any]]:
    if isinstance(value, list):
        if all(isinstance(item, dict) for item in value):
            return value
        raise MalformedResponse(f"Expected an array of objects from {context}.")
    if isinstance(value, dict):
        for key in ("items", "data", "results"):
            candidate = value.get(key)
            if isinstance(candidate, list) and all(isinstance(item, dict) for item in candidate):
                return candidate
    raise MalformedResponse(f"Expected an array of objects from {context}.")


def _item_data(item: Mapping[str, Any]) -> Mapping[str, Any]:
    data = item.get("data")
    return data if isinstance(data, Mapping) else item


def _item_key(item: Mapping[str, Any]) -> str | None:
    data = _item_data(item)
    key = item.get("key") or data.get("key")
    return str(key).upper() if key else None


def _display_creator(creator: Mapping[str, Any]) -> str:
    if creator.get("name"):
        return str(creator["name"]).strip()
    first = str(creator.get("firstName") or "").strip()
    last = str(creator.get("lastName") or "").strip()
    return " ".join(part for part in (first, last) if part)


def _extract_year(value: Any) -> str | None:
    if value is None:
        return None
    match = re.search(r"(?<!\d)(\d{4})(?!\d)", str(value))
    return match.group(1) if match else None


def normalize_doi(value: Any) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    text = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^doi\s*:\s*", "", text, flags=re.IGNORECASE).strip()
    match = DOI_RE.search(text)
    return match.group(0).rstrip(".,;)]}>\"'") if match else None


def normalize_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return " ".join(re.sub(r"[^\w]+", " ", text, flags=re.UNICODE).split())


def _identifier_value_normalized(value: Any) -> str:
    text = str(value or "").strip()
    text = re.sub(r"(?i)^\s*(?:doi|pmid|pmcid|arxiv|isbn|issn|accession\s+number)\s*:\s*", "", text)
    doi = normalize_doi(text)
    text = doi or text
    if re.fullmatch(r"[0-9Xx\s-]+", text):
        return re.sub(r"[\s-]+", "", text).casefold()
    return normalize_text(text)


def _item_matches_identifier(item: Mapping[str, Any], identifier: str) -> bool:
    wanted = _identifier_value_normalized(identifier)
    if not wanted:
        return False
    if _item_matches_doi(item, identifier):
        return True
    data = _item_data(item)
    identifier_fields = {"doi", "isbn", "issn", "url", "archiveid", "archivelocation", "callnumber",
                         "accessionnumber", "patentnumber", "reportnumber", "seriesnumber", "pmid", "pmcid", "arxivid"}
    for field, value in data.items():
        field_name = str(field).casefold()
        if field_name in identifier_fields:
            values = value if isinstance(value, list) else [value]
            for candidate in values:
                if _identifier_value_normalized(candidate) == wanted:
                    return True
        elif field_name == "extra" and value:
            for line in str(value).splitlines():
                match = re.match(r"(?i)^\s*(?:doi|pmid|pmcid|arxiv|isbn|issn|accession\s+number)\s*:\s*(.*?)\s*$", line)
                if match and _identifier_value_normalized(match.group(1)) == wanted:
                    return True
    return False


def _citation_key_from_extra(value: Any) -> str | None:
    if not value:
        return None
    match = CITATION_KEY_LINE_RE.search(str(value))
    return match.group(1).strip() if match else None


def normalize_item(
    item: Mapping[str, Any],
    *,
    collection_names: Mapping[str, str] | None = None,
    citation_key: str | None = None,
    citation_key_source: str | None = None,
) -> dict[str, Any]:
    data = _item_data(item)
    meta = item.get("meta") if isinstance(item.get("meta"), Mapping) else {}
    creators_raw = data.get("creators") if isinstance(data.get("creators"), list) else []
    creators = []
    authors = []
    for creator in creators_raw:
        if not isinstance(creator, Mapping):
            continue
        name = _display_creator(creator)
        if not name:
            continue
        creator_type = str(creator.get("creatorType") or "author")
        creators.append({"name": name, "creator_type": creator_type})
        if creator_type.casefold() == "author":
            authors.append(name)
    tags_raw = data.get("tags") if isinstance(data.get("tags"), list) else []
    tags = []
    for tag in tags_raw:
        if isinstance(tag, Mapping) and tag.get("tag") is not None:
            tags.append(str(tag.get("tag")))
        elif isinstance(tag, str):
            tags.append(tag)
    collections_raw = data.get("collections") if isinstance(data.get("collections"), list) else []
    collection_keys = [str(key).upper() for key in collections_raw if key]
    names_map = collection_names or {}
    item_type = str(data.get("itemType") or item.get("itemType") or "unknown")
    date = data.get("date") or meta.get("parsedDate") or ""
    key = _item_key(item)
    extra_key = _citation_key_from_extra(data.get("extra"))
    if citation_key:
        resolved_key = citation_key
        resolved_source = citation_key_source or "better-bibtex"
    elif extra_key:
        resolved_key = extra_key
        resolved_source = "extra-field"
    else:
        resolved_key = None
        resolved_source = None
    pub_title = (
        data.get("publicationTitle")
        or data.get("journalAbbreviation")
        or data.get("proceedingsTitle")
        or data.get("bookTitle")
        or data.get("websiteTitle")
        or data.get("blogTitle")
        or data.get("forumTitle")
    )
    result = {
        "item_key": key,
        "citation_key": resolved_key,
        "citation_key_source": resolved_source,
        "title": str(data.get("title") or "").strip() or None,
        "authors": authors,
        "creators": creators,
        "year": _extract_year(date),
        "date": str(date).strip() or None,
        "item_type": item_type,
        "doi": normalize_doi(data.get("DOI") or data.get("doi")),
        "url": str(data.get("url") or "").strip() or None,
        "publication_title": str(pub_title).strip() if pub_title else None,
        "journal_abbreviation": str(data.get("journalAbbreviation") or "").strip() or None,
        "abstract": str(data.get("abstractNote") or "").strip() or None,
        "tags": tags,
        "collections": collection_keys,
        "collection_names": [names_map[k] for k in collection_keys if k in names_map],
        "publisher": str(data.get("publisher") or "").strip() or None,
        "volume": str(data.get("volume") or "").strip() or None,
        "issue": str(data.get("issue") or data.get("number") or "").strip() or None,
        "pages": str(data.get("pages") or "").strip() or None,
        "isbn": str(data.get("ISBN") or data.get("isbn") or "").strip() or None,
        "issn": str(data.get("ISSN") or data.get("issn") or "").strip() or None,
        "language": str(data.get("language") or "").strip() or None,
        "parent_item": str(data.get("parentItem") or "").strip() or None,
        "date_added": str(data.get("dateAdded") or "").strip() or None,
        "date_modified": str(data.get("dateModified") or "").strip() or None,
        "num_children": meta.get("numChildren"),
        "extra": str(data.get("extra") or "").strip() or None,
    }
    if item_type == "note":
        result["note_content"] = str(data.get("note") or "").strip() or None
    if item_type == "attachment":
        result["attachment"] = {
            "content_type": data.get("contentType"),
            "link_mode": data.get("linkMode"),
            "filename": data.get("filename"),
            "url": data.get("url"),
        }
    return result

def _item_matches_doi(item: Mapping[str, Any], doi: str) -> bool:
    data = _item_data(item)
    candidate = normalize_doi(data.get("DOI") or data.get("doi"))
    if not candidate:
        for line in str(data.get("extra") or "").splitlines():
            labeled_doi = re.match(r"(?i)^\s*doi\s*:\s*(.*?)\s*$", line)
            if labeled_doi:
                candidate = normalize_doi(labeled_doi.group(1))
                if candidate:
                    break
    wanted = normalize_doi(doi)
    return bool(candidate and wanted and candidate.casefold() == wanted.casefold())

__all__ = [name for name in globals() if not name.startswith("__")]

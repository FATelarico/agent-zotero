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


class ZoteroClient:
    """Local-only Zotero API client. Public operations are read-only by default."""

    def __init__(self, base_url: str = DEFAULT_API_BASE, *, timeout: float = 5.0, opener: Any = None):
        base = base_url.rstrip("/") + "/"
        validate_local_url(base, allowed_prefixes=("/api/",))
        base_parts = urllib.parse.urlsplit(base)
        if base_parts.query or base_parts.fragment or base_parts.path != "/api/":
            raise SafetyError("The Zotero API base URL must be exactly the local /api/ path without a query or fragment.")
        self.base_url = base
        self.timeout = timeout
        # Disable environment-configured HTTP proxies: even loopback requests must never be forwarded externally.
        self.opener = opener or urllib.request.build_opener(NoProxyHandler, NoRedirectHandler)
        self._server_id: str | None = None
        self._api_version: str | None = None
        self._schema_version: str | None = None
        self._bbt_ready: dict[str, Any] | None = None
        self._bbt_checked = False

    def _build_api_url(self, path: str, params: Mapping[str, Any] | None = None) -> str:
        path = _safe_relative_api_path(path)
        url = self.base_url + path
        if params:
            query = urllib.parse.urlencode(params, doseq=True)
            url = url + ("&" if "?" in url else "?") + query
        validate_local_url(url, allowed_prefixes=("/api/",))
        return url

    def _request_url(self, url: str, *, method: str = "GET", body: bytes | None = None,
                     headers: Mapping[str, str] | None = None, allowed_prefixes: Sequence[str] = ("/api/",)) -> HTTPResponse:
        validate_local_url(url, allowed_prefixes=allowed_prefixes)
        request_headers = {
            "Accept": "application/json",
            "User-Agent": "zotero-local-api-skill/1.0",
        "Zotero-API-Version": "3",
        }
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                result = HTTPResponse(response.status, dict(response.headers.items()), response.read(), response.geturl())
        except urllib.error.HTTPError as exc:
            try:
                error_body = exc.read().decode("utf-8", "replace")
            except Exception:
                error_body = ""
            if 300 <= exc.code < 400:
                raise SafetyError(f"Blocked HTTP redirect from the local Zotero service (HTTP {exc.code}); redirects are not followed.") from exc
            raise HTTPFailure(exc.code, url, error_body, dict(exc.headers.items()) if exc.headers else {}) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (ConnectionRefusedError, TimeoutError, OSError)):
                raise ConnectionFailure(
                    f"Cannot reach Zotero at {url}. Ensure Zotero Desktop is running and the Local API is enabled. ({reason})"
                ) from exc
            raise ConnectionFailure(f"Cannot reach the local Zotero service at {url}: {reason}") from exc
        except (TimeoutError, ConnectionRefusedError, OSError) as exc:
            raise ConnectionFailure(f"Cannot reach the local Zotero service at {url}: {exc}") from exc
        if result.status < 200 or result.status >= 300:
            raise HTTPFailure(result.status, url, result.text(), result.headers)
        return result

    def get_raw(self, path: str, params: Mapping[str, Any] | None = None) -> HTTPResponse:
        url = self._build_api_url(path, params)
        return self._request_url(url, method="GET", allowed_prefixes=("/api/",))

    def get_json(self, path: str, params: Mapping[str, Any] | None = None) -> tuple[Any, HTTPResponse]:
        response = self.get_raw(path, params)
        return _parse_json(response.text(), context=path), response

    def _request_bbt(self, method: str, params: Any) -> Any:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode("utf-8")
        response = self._request_url(
            DEFAULT_BBT_RPC,
            method="POST",
            body=body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            allowed_prefixes=("/better-bibtex/",),
        )
        parsed = _parse_json(response.text(), context=f"Better BibTeX JSON-RPC {method}")
        if isinstance(parsed, dict) and parsed.get("error"):
            raise ZoteroError(f"Better BibTeX JSON-RPC {method} failed: {parsed['error']}")
        if not isinstance(parsed, dict) or "result" not in parsed:
            raise MalformedResponse(f"Unexpected Better BibTeX JSON-RPC response for {method}.")
        return parsed["result"]

    def bbt_status(self) -> dict[str, Any] | None:
        if self._bbt_checked:
            return self._bbt_ready
        self._bbt_checked = True
        try:
            result = self._request_bbt("api.ready", [])
            if isinstance(result, dict):
                self._bbt_ready = result
        except (ZoteroError, SafetyError, ConnectionFailure, HTTPFailure, MalformedResponse):
            self._bbt_ready = None
        return self._bbt_ready

    def citation_keys(self, item_keys: Sequence[str]) -> dict[str, str]:
        keys = list(dict.fromkeys(validate_item_key(key) for key in item_keys))
        if not keys or self.bbt_status() is None:
            return {}
        result: Any = None
        try:
            result = self._request_bbt("item.citationkey", {"item_keys": keys})
        except ZoteroError:
            try:
                result = self._request_bbt("item.citationkey", [keys])
            except ZoteroError:
                return {}
        if not isinstance(result, dict):
            return {}
        mapping: dict[str, str] = {}
        for key in keys:
            value = result.get(key) or result.get(key.upper())
            if isinstance(value, str) and value.strip():
                mapping[key] = value.strip()
        return mapping

    def bbt_export(self, citekeys: Sequence[str], translator: str = "Better BibTeX") -> str | None:
        if not citekeys or self.bbt_status() is None:
            return None
        try:
            result = self._request_bbt("item.export", [list(citekeys), translator])
        except ZoteroError:
            try:
                result = self._request_bbt("item.export", {"citekeys": list(citekeys), "translator": translator})
            except ZoteroError:
                return None
        return result if isinstance(result, str) and result.strip() else None

    def server_info(self) -> dict[str, Any]:
        response = self.get_raw("")
        self._server_id = _header_value(response.headers, "Zotero-Server-ID")
        self._api_version = _header_value(response.headers, "Zotero-API-Version")
        self._schema_version = _header_value(response.headers, "Zotero-Schema-Version")
        return {
            "api_version": self._api_version,
            "schema_version": self._schema_version,
            "server_id": self._server_id,
            "status": response.status,
        }

    def library_version(self) -> str | None:
        """Read the current local library version for Zotero's write precondition."""
        response = self.get_raw(f"{LIBRARY_PREFIX}/items", {"limit": 1})
        value = _header_value(response.headers, "Last-Modified-Version")
        if value is None:
            return None
        version = str(value).strip()
        return version if version.isdigit() else None

    def fetch_page(self, path: str, *, params: Mapping[str, Any] | None = None,
                   limit: int = 25, start: int = 0) -> dict[str, Any]:
        query = dict(params or {})
        query["limit"] = max(1, min(int(limit), 100))
        query["start"] = max(0, int(start))
        value, response = self.get_json(path, query)
        items = _response_items(value, context=path)
        total_raw = _header_value(response.headers, "Total-Results")
        try:
            total = int(total_raw) if total_raw is not None else None
        except (TypeError, ValueError):
            total = None
        return {"items": items, "total": total, "start": query["start"], "limit": query["limit"], "headers": dict(response.headers)}

    def fetch_all(self, path: str, *, params: Mapping[str, Any] | None = None,
                  page_size: int = 100, max_items: int | None = None, max_pages: int = 10000) -> list[dict[str, Any]]:
        query = dict(params or {})
        initial_start = int(query.pop("start", 0) or 0)
        page_size = max(1, min(int(page_size), 100))
        collected: list[dict[str, Any]] = []
        start = initial_start
        next_url: str | None = None
        for _ in range(max_pages):
            if next_url:
                response = self._request_url(next_url, allowed_prefixes=("/api/",))
                value = _parse_json(response.text(), context=next_url)
                page_items = _response_items(value, context=next_url)
            else:
                page_query = dict(query)
                page_query.update({"limit": page_size, "start": start})
                value, response = self.get_json(path, page_query)
                page_items = _response_items(value, context=path)
            if not page_items:
                break
            collected.extend(page_items)
            if max_items is not None and len(collected) >= max_items:
                return collected[:max_items]
            link_header = _header_value(response.headers, "Link") or ""
            next_url = _next_link_url(link_header, response.url or self._build_api_url(path, query), self.base_url)
            total_raw = _header_value(response.headers, "Total-Results")
            try:
                total = int(total_raw) if total_raw is not None else None
            except (TypeError, ValueError):
                total = None
            start += len(page_items)
            if not next_url:
                if total is not None and start - initial_start >= total:
                    break
                if total is None and len(page_items) < page_size:
                    break
                if total is None and len(page_items) == page_size:
                    continue
                if total is not None and start - initial_start < total:
                    continue
                break
        else:
            raise MalformedResponse(f"Pagination exceeded {max_pages} pages for {path}.")
        return collected

    def get_item_raw(self, item_key: str) -> dict[str, Any]:
        key = validate_item_key(item_key)
        try:
            value, _ = self.get_json(f"{LIBRARY_PREFIX}/items/{key}")
        except HTTPFailure as exc:
            if exc.status == 404:
                raise NoMatchError(f"No item was found for Zotero item key {key}; check that it belongs to the local user's library.") from exc
            raise
        if not isinstance(value, dict):
            raise MalformedResponse(f"Expected a single item object for key {key}.")
        return value

    def get_children_raw(self, item_key: str) -> list[dict[str, Any]]:
        key = validate_item_key(item_key)
        value, _ = self.get_json(f"{LIBRARY_PREFIX}/items/{key}/children")
        return _response_items(value, context=f"children of {key}")

    def collection_index(self) -> dict[str, str]:
        records = self.fetch_all(f"{LIBRARY_PREFIX}/collections")
        index: dict[str, str] = {}
        for record in records:
            data = _item_data(record)
            key = _item_key(record)
            name = data.get("name")
            if key and name:
                index[key] = str(name)
        return index

    def enrich_normalized(self, raw_items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        keys = [key for item in raw_items if (key := _item_key(item))]
        bbt_keys = self.citation_keys(keys) if keys else {}
        has_collections = any(_item_data(item).get("collections") for item in raw_items)
        if has_collections:
            try:
                names = self.collection_index()
            except ZoteroError:
                names = {}
        else:
            names = {}
        output = []
        for item in raw_items:
            key = _item_key(item)
            citekey = bbt_keys.get(key or "")
            output.append(normalize_item(item, collection_names=names, citation_key=citekey,
                                         citation_key_source="better-bibtex" if citekey else None))
        return output

    def write_json(self, path: str, payload: Any, *, confirmed: bool, headers: Mapping[str, str] | None = None) -> Any:
        """Guarded write surface; only the Zotero 10 authorization and item-create routes are allowed."""
        if not confirmed:
            raise SafetyError("Write operation blocked: explicit confirmation is required.")
        if path not in {"local/authorize", f"{LIBRARY_PREFIX}/items"}:
            raise SafetyError(f"Write operation blocked for unsupported route {path!r}.")
        if path == f"{LIBRARY_PREFIX}/items" and not isinstance(payload, list):
            raise SafetyError("Item creation requires a JSON array of records.")
        url = self._build_api_url(path)
        merged_headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if headers:
            merged_headers.update(headers)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        response = self._request_url(url, method="POST", body=body, headers=merged_headers, allowed_prefixes=("/api/",))
        if not response.body:
            return None
        return _parse_json(response.text(), context=f"POST {path}")

    def authorize_write(self, *, confirmed: bool) -> str:
        if not confirmed:
            raise SafetyError("Write authorization blocked: explicit confirmation is required.")
        info = self.server_info()
        server_id = info.get("server_id")
        if not server_id:
            raise ZoteroError("This Zotero Local API did not provide Zotero-Server-ID. Local API writes require Zotero 10+; no write was attempted.")
        try:
            result = self.write_json("local/authorize", {"appName": "Codex zotero-local-api skill"},
                                     confirmed=True, headers={"Zotero-Server-ID": str(server_id)})
        except HTTPFailure as exc:
            if exc.status == 403:
                try:
                    denied = json.loads(exc.body).get("denied")
                except (json.JSONDecodeError, AttributeError):
                    denied = False
                if denied:
                    raise SafetyError("Zotero denied the local write authorization; no records were changed.") from exc
            raise
        if not isinstance(result, dict):
            raise MalformedResponse("Zotero write authorization returned an unexpected response.")
        if result.get("denied"):
            raise SafetyError("Zotero denied the local write authorization; no records were changed.")
        key = result.get("key")
        if not isinstance(key, str) or not key:
            raise MalformedResponse("Zotero authorization response did not contain a local API key.")
        return key

    def create_items(self, records: Sequence[Mapping[str, Any]], *, confirmed: bool) -> dict[str, Any]:
        if not confirmed:
            raise SafetyError("Import blocked: pass --confirm only after reviewing the exact records and destination.")
        if not records:
            return {"successful": {}, "unchanged": {}, "failed": {}, "message": "No new records to import."}
        server_id = self.server_info().get("server_id")
        if not server_id:
            raise ZoteroError("Local writes require Zotero 10+ and a Zotero-Server-ID response header. No records were changed.")
        aggregate: dict[str, Any] = {"successful": {}, "unchanged": {}, "failed": {}}
        for offset in range(0, len(records), 50):
            batch = list(records[offset:offset + 50])
            batch_number = offset // 50
            try:
                library_version = self.library_version()
                if library_version is None:
                    raise ZoteroError("Zotero did not return Last-Modified-Version for the local library. A safe version-guarded write cannot be made.")
                local_key = self.authorize_write(confirmed=True)
            except ZoteroError as exc:
                if offset == 0:
                    raise
                aggregate["failed"][f"batch_{batch_number}"] = {
                    "code": exc.code, "message": str(exc), "unattempted_records": len(records) - offset,
                    "partial_import": True,
                }
                break
            headers = {"Zotero-Server-ID": str(server_id), "Zotero-API-Key": local_key,
                       "If-Unmodified-Since-Version": library_version}
            try:
                result = self.write_json(f"{LIBRARY_PREFIX}/items", batch, confirmed=True, headers=headers)
            except HTTPFailure as exc:
                if exc.status != 401:
                    aggregate["failed"][f"batch_{offset // 50}"] = {
                        "code": exc.status, "message": str(exc),
                        "outcome_uncertain": exc.status >= 500,
                    }
                    break
                local_key = self.authorize_write(confirmed=True)
                headers["Zotero-API-Key"] = local_key
                try:
                    result = self.write_json(f"{LIBRARY_PREFIX}/items", batch, confirmed=True, headers=headers)
                except ZoteroError as retry_exc:
                    uncertain = isinstance(retry_exc, (ConnectionFailure, MalformedResponse)) or (isinstance(retry_exc, HTTPFailure) and retry_exc.status >= 500)
                    aggregate["failed"][f"batch_{offset // 50}"] = {"code": getattr(retry_exc, "code", "write_error"),
                                                                         "message": str(retry_exc), "outcome_uncertain": uncertain}
                    break
            except ZoteroError as exc:
                uncertain = isinstance(exc, (ConnectionFailure, MalformedResponse)) or (isinstance(exc, HTTPFailure) and exc.status >= 500)
                aggregate["failed"][f"batch_{offset // 50}"] = {"code": exc.code, "message": str(exc), "outcome_uncertain": uncertain}
                break
            if not isinstance(result, dict):
                aggregate["failed"][f"batch_{offset // 50}"] = {"code": "malformed_response", "message": "Zotero item creation returned an unexpected response."}
                break
            for bucket in ("successful", "success", "unchanged", "failed"):
                values = result.get(bucket, {})
                if not isinstance(values, Mapping):
                    continue
                target = "successful" if bucket == "success" else bucket
                for index, value in values.items():
                    try:
                        global_index = str(offset + int(index))
                    except (TypeError, ValueError):
                        global_index = f"batch_{offset // 50}_{index}"
                    aggregate[target][global_index] = value
        return aggregate


def _next_link_url(link_header: str, current_url: str, base_url: str) -> str | None:
    if not link_header:
        return None
    for segment in link_header.split(","):
        match = re.match(r"\s*<([^>]+)>\s*;\s*rel\s*=\s*\"?([^\";]+)\"?", segment, re.IGNORECASE)
        if not match:
            continue
        rels = match.group(2).split()
        if "next" in rels:
            target = urllib.parse.urljoin(current_url, match.group(1))
            validate_local_url(target, allowed_prefixes=("/api/",))
            return target
    return None


def _detect_zotero_installation() -> dict[str, Any]:
    candidates: list[str] = []
    found_path = shutil.which("zotero") or shutil.which("Zotero")
    if found_path:
        candidates.append(found_path)
    system = platform.system().lower()
    if system == "darwin":
        candidates.extend(["/Applications/Zotero.app/Contents/MacOS/zotero", str(Path.home() / "Applications/Zotero.app/Contents/MacOS/zotero")])
    elif system == "windows":
        for root in (os.environ.get("ProgramFiles", "C:\\Program Files"), os.environ.get("LOCALAPPDATA", "")):
            if root:
                candidates.extend([str(Path(root) / "Zotero" / "zotero.exe"), str(Path(root) / "Programs" / "Zotero" / "zotero.exe")])
    else:
        candidates.extend(["/usr/bin/zotero", "/usr/local/bin/zotero", "/opt/zotero/zotero", "/usr/lib/zotero/zotero", str(Path.home() / ".local/opt/zotero/zotero")])
    installed_paths = list(dict.fromkeys(path for path in candidates if Path(path).exists()))
    process_detected = False
    process_check = "unavailable"
    try:
        if system == "windows":
            result = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=2, check=False)
            process_detected = "zotero.exe" in result.stdout.casefold()
        else:
            result = subprocess.run(["ps", "-A", "-o", "comm="], capture_output=True, text=True, timeout=2, check=False)
            process_detected = any("zotero" in line.casefold() for line in result.stdout.splitlines())
        process_check = "completed"
    except (OSError, subprocess.SubprocessError):
        pass
    if installed_paths:
        install_status = "detected"
    elif process_detected:
        install_status = "process_detected_path_unknown"
    else:
        install_status = "not_detected"
    return {"status": install_status, "paths": installed_paths, "process_detected": process_detected, "process_check": process_check}


def diagnose(client: ZoteroClient) -> dict[str, Any]:
    result: dict[str, Any] = {
        "zotero_desktop": _detect_zotero_installation(),
        "local_api": {"status": "unknown", "base_url": client.base_url},
        "endpoints": {},
        "better_bibtex": {"status": "not_detected"},
        "read_only": True,
    }
    try:
        info = client.server_info()
        result["local_api"].update({"status": "available", **info})
    except ConnectionFailure as exc:
        result["local_api"].update({"status": "unavailable", "diagnosis": "application_not_running_or_port_unavailable", "error": str(exc)})
        return result
    except HTTPFailure as exc:
        if exc.status == 403:
            result["local_api"].update({"status": "disabled_or_forbidden", "diagnosis": "local_api_disabled_or_forbidden", "error": str(exc)})
        elif exc.status in (404, 501):
            result["local_api"].update({"status": "unsupported_or_unexpected_service", "diagnosis": "api_root_unsupported", "error": str(exc)})
        else:
            result["local_api"].update({"status": "error", "diagnosis": "http_error", "error": str(exc), "http_status": exc.status})
        return result
    except ZoteroError as exc:
        result["local_api"].update({"status": "error", "diagnosis": exc.code, "error": str(exc)})
        return result
    probes = {
        "items": f"{LIBRARY_PREFIX}/items",
        "collections": f"{LIBRARY_PREFIX}/collections",
        "tags": f"{LIBRARY_PREFIX}/tags",
    }
    for name, path in probes.items():
        try:
            page = client.fetch_page(path, limit=1)
            result["endpoints"][name] = {"status": "available", "total_results": page["total"], "sample_count": len(page["items"])}
        except HTTPFailure as exc:
            status = "unsupported_endpoint" if exc.status in (404, 405, 501) else "http_error"
            result["endpoints"][name] = {"status": status, "http_status": exc.status, "error": str(exc)}
        except ZoteroError as exc:
            result["endpoints"][name] = {"status": "error", "error": str(exc), "code": exc.code}
    items_probe = result["endpoints"].get("items", {})
    if items_probe.get("status") == "available":
        if items_probe.get("total_results") == 0 and items_probe.get("sample_count") == 0:
            result["library_query"] = {"status": "available_empty_or_no_matching_items", "readable": True}
        else:
            result["library_query"] = {"status": "available", "readable": True}
    else:
        result["library_query"] = {"status": "unavailable", "readable": False}
    bbt = client.bbt_status()
    if bbt:
        result["better_bibtex"] = {"status": "available", "versions": bbt}
    return result


def collection_paths(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    for record in records:
        data = _item_data(record)
        key = _item_key(record)
        if not key:
            continue
        parent = data.get("parentCollection")
        by_key[key] = {"key": key, "name": str(data.get("name") or ""),
                       "parent_key": str(parent).upper() if parent else None,
                       "num_items": (record.get("meta") or {}).get("numItems") if isinstance(record.get("meta"), Mapping) else None}
    def path_for(key: str, seen: set[str] | None = None) -> str:
        seen = set(seen or set())
        if key in seen:
            return by_key[key]["name"]
        seen.add(key)
        node = by_key[key]
        parent = node["parent_key"]
        if parent and parent in by_key:
            return path_for(parent, seen) + "/" + node["name"]
        return node["name"]
    output = []
    for key, node in by_key.items():
        item = dict(node)
        item["path"] = path_for(key)
        output.append(item)
    return sorted(output, key=lambda item: item["path"].casefold())


def _get_page_records(client: ZoteroClient, path: str, params: Mapping[str, Any], *, limit: int, start: int, all_records: bool) -> tuple[list[dict[str, Any]], int | None]:
    if all_records:
        records = client.fetch_all(path, params=params, page_size=min(limit, 100))
        return records, len(records)
    page = client.fetch_page(path, params=params, limit=limit, start=start)
    return page["items"], page["total"]


def _bibliographic_item(item: Mapping[str, Any]) -> bool:
    item_type = str(_item_data(item).get("itemType") or "").casefold()
    return item_type not in {"attachment", "note", "annotation"}


def _raw_item_year(item: Mapping[str, Any]) -> str | None:
    data = _item_data(item)
    meta = item.get("meta") if isinstance(item.get("meta"), Mapping) else {}
    return _extract_year(data.get("date") or meta.get("parsedDate"))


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


def search_items(client: ZoteroClient, *, query: str | None = None, doi: str | None = None,
                 identifier: str | None = None, item_type: str | None = None, tags: Sequence[str] = (), collection_key: str | None = None,
                 year: str | None = None, qmode: str = "titleCreatorYear", limit: int = 25,
                 start: int = 0, all_records: bool = False) -> dict[str, Any]:
    params: dict[str, Any] = {}
    primary_selectors = sum(bool(value) for value in (query, doi, identifier))
    if primary_selectors > 1:
        raise InputError("Use only one primary search selector: free-text query, --doi, or --identifier. Other filters may be combined with them.")
    if query:
        params["q"] = query
        params["qmode"] = qmode
    if doi:
        normalized_doi = normalize_doi(doi)
        if not normalized_doi:
            raise InputError(f"Invalid DOI {doi!r}; provide a DOI such as 10.1234/example.")
        params["q"] = normalized_doi
        params["qmode"] = "everything"
    if identifier:
        params["q"] = identifier
        params["qmode"] = "everything"
    if item_type:
        params["itemType"] = item_type
    if tags:
        params["tag"] = list(tags)
    path = f"{LIBRARY_PREFIX}/items"
    if collection_key:
        key = validate_collection_key(collection_key)
        path = f"{LIBRARY_PREFIX}/collections/{key}/items"
    needs_local_filter_all = bool(year or doi or identifier)
    fetch_everything = all_records or needs_local_filter_all
    records, total = _get_page_records(client, path, params, limit=limit, start=start, all_records=fetch_everything)
    if doi:
        records = [record for record in records if _item_matches_doi(record, doi)]
        if not records:
            # DOI matching in Zotero quicksearch varies by version; exact local metadata scan is the fallback.
            fallback_path = path if collection_key else f"{LIBRARY_PREFIX}/items/top"
            fallback_params = {name: value for name, value in params.items() if name not in {"q", "qmode"}}
            candidates = client.fetch_all(fallback_path, params=fallback_params)
            records = [record for record in candidates if _item_matches_doi(record, doi)]
    if identifier:
        records = [record for record in records if _item_matches_identifier(record, identifier)]
        if not records:
            fallback_path = path if collection_key else f"{LIBRARY_PREFIX}/items/top"
            fallback_params = {name: value for name, value in params.items() if name not in {"q", "qmode"}}
            candidates = client.fetch_all(fallback_path, params=fallback_params)
            records = [record for record in candidates if _item_matches_identifier(record, identifier)]
    if year:
        wanted = str(year).strip()
        records = [record for record in records if _raw_item_year(record) == wanted]
    if not all_records and not needs_local_filter_all:
        total_filtered = total
    else:
        total_filtered = len(records)
    normalized = client.enrich_normalized(records)
    return {"items": normalized, "total_results": total_filtered, "returned": len(normalized),
            "query": query, "doi": normalize_doi(doi) if doi else None, "identifier_filter": identifier, "year_filter": year,
            "item_type_filter": item_type, "tag_filters": list(tags), "collection_key": collection_key,
            "qmode": qmode, "complete_scan": fetch_everything}


def get_export_selection(client: ZoteroClient, *, item_keys: Sequence[str] = (), collection_key: str | None = None,
                         all_items: bool = False) -> list[dict[str, Any]]:
    selections = int(bool(item_keys)) + int(bool(collection_key)) + int(bool(all_items))
    if selections != 1:
        raise InputError("Choose exactly one export scope: --item-key (one or more), --collection-key, or --all.")
    if item_keys:
        records = [client.get_item_raw(validate_item_key(key)) for key in item_keys]
    elif collection_key:
        key = validate_collection_key(collection_key)
        records = client.fetch_all(f"{LIBRARY_PREFIX}/collections/{key}/items")
    else:
        records = client.fetch_all(f"{LIBRARY_PREFIX}/items/top")
    unique: dict[str, dict[str, Any]] = {}
    for record in records:
        key = _item_key(record)
        if key and _bibliographic_item(record):
            unique[key] = dict(record)
    return list(unique.values())


def export_records(client: ZoteroClient, records: Sequence[Mapping[str, Any]], fmt: str,
                   *, allow_generated_keys: bool = False) -> tuple[str, dict[str, Any]]:
    if fmt not in {"bibtex", "ris"}:
        raise InputError("Export format must be bibtex or ris.")
    keys = [key for record in records if (key := _item_key(record))]
    if not keys:
        raise NoMatchError("The selected scope contains no exportable bibliographic items. Attachments, notes, and annotations are excluded from bibliography exports.")
    warnings: list[str] = []
    if fmt == "bibtex":
        key_map = client.citation_keys(keys)
        if len(key_map) == len(keys):
            content = client.bbt_export(list(key_map.values()), "Better BibTeX")
            if content:
                exported_count = len(parse_bibtex_entries(content))
                bbt_warnings = []
                if exported_count != len(keys):
                    bbt_warnings.append(f"Better BibTeX exported {exported_count} entries for {len(keys)} selected items; review the output for missing records.")
                return content.rstrip() + "\n", {"format": fmt, "count": len(keys), "selected_count": len(keys), "exported_count": exported_count,
                                                        "citation_key_mode": "verified Better BibTeX keys", "warnings": bbt_warnings}
        if not allow_generated_keys:
            warnings.append("Better BibTeX stable citation keys were not available for every selected item; the standard Zotero BibTeX exporter may generate keys that change on later exports.")
        else:
            warnings.append("Using keys generated by Zotero's standard export; these are not verified existing Better BibTeX citation keys and may change.")
    chunks: list[str] = []
    for offset in range(0, len(keys), 50):
        chunk = keys[offset:offset + 50]
        response = client.get_raw(f"{LIBRARY_PREFIX}/items", {
            "itemKey": ",".join(chunk), "format": fmt, "limit": 50,
        })
        chunks.append(response.text().strip())
    separator = "\n\n" if fmt == "bibtex" else "\n"
    content = separator.join(chunk for chunk in chunks if chunk)
    if content:
        content += "\n"
    if fmt == "bibtex":
        exported_count = len(parse_bibtex_entries(content)) if content else 0
    else:
        exported_count = len(re.findall(r"(?m)^TY\s+-", content)) if content else 0
    if exported_count != len(keys):
        warnings.append(f"The Zotero exporter returned {exported_count} entries for {len(keys)} selected items; review the output for missing records.")
    mode = "Zotero-generated export keys (not verified stable)" if fmt == "bibtex" else None
    return content, {"format": fmt, "count": len(keys), "selected_count": len(keys), "exported_count": exported_count,
                     "citation_key_mode": mode, "warnings": warnings}


def _atomic_write(path: Path, content: str, *, overwrite: bool) -> None:
    if path.exists() and not overwrite:
        raise SafetyError(f"Refusing to overwrite existing file {path}; pass --overwrite after reviewing it.")
    parent = path.parent if str(path.parent) else Path(".")
    if not parent.exists() or not parent.is_dir():
        raise LocalIOError(f"Output directory does not exist: {parent}")
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=str(parent), prefix=f".{path.name}.", suffix=".tmp", delete=False) as handle:
            temp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists() and not overwrite:
            temp_path.unlink(missing_ok=True)
            raise SafetyError(f"Refusing to overwrite existing file {path}; pass --overwrite after reviewing it.")
        os.replace(temp_path, path)
    except ZoteroError:
        raise
    except OSError as exc:
        try:
            if "temp_path" in locals():
                temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise LocalIOError(f"Could not write {path}: {exc}") from exc


def _find_bib_entry_end(text: str, open_index: int, opening: str) -> int:
    closing = "}" if opening == "{" else ")"
    depth = 0
    in_quote = False
    escaped = False
    for index in range(open_index, len(text)):
        char = text[index]
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == '"' and opening == "{":
            in_quote = not in_quote
            continue
        if in_quote:
            continue
        if char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if depth == 0:
                return index + 1
    raise InputError("Unterminated BibTeX entry; refusing to import malformed data.")


def parse_bibtex_entries(text: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    position = 0
    while True:
        match = BIB_ENTRY_RE.search(text, position)
        if not match:
            break
        kind = match.group(1).casefold()
        opening = match.group(2)
        open_index = match.end() - 1
        end = _find_bib_entry_end(text, open_index, opening)
        full = text[match.start():end]
        if kind not in {"comment", "preamble", "string"}:
            inner = text[open_index + 1:end - 1]
            comma = _first_top_level_comma(inner)
            if comma < 0:
                raise InputError(f"BibTeX entry {kind!r} has no citation-key separator comma.")
            key = inner[:comma].strip()
            if not key:
                raise InputError(f"BibTeX entry {kind!r} has an empty citation key.")
            entries.append({"type": kind, "key": key, "text": full, "start": match.start(), "end": end,
                            "fields": parse_bibtex_fields(inner[comma + 1:])})
        position = end
    return entries


def _first_top_level_comma(text: str) -> int:
    depth = 0
    in_quote = False
    escaped = False
    for index, char in enumerate(text):
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == '"' and depth == 0:
            in_quote = not in_quote
        elif not in_quote:
            if char == "{":
                depth += 1
            elif char == "}":
                depth = max(0, depth - 1)
            elif char == "," and depth == 0:
                return index
    return -1


def _strip_bib_value(value: str) -> str:
    value = value.strip()
    pieces: list[str] = []
    start = 0
    depth = 0
    in_quote = False
    escaped = False
    for index, char in enumerate(value):
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == '"' and depth == 0:
            in_quote = not in_quote
        elif not in_quote:
            if char == "{":
                depth += 1
            elif char == "}":
                depth = max(0, depth - 1)
            elif char == "#" and depth == 0:
                pieces.append(value[start:index].strip())
                start = index + 1
    pieces.append(value[start:].strip())
    decoded = []
    for piece in pieces:
        if len(piece) >= 2 and piece[0] == "{" and piece[-1] == "}":
            decoded.append(piece[1:-1].strip())
        elif len(piece) >= 2 and piece[0] == '"' and piece[-1] == '"':
            decoded.append(piece[1:-1].strip())
        else:
            decoded.append(piece)
    return " ".join(part for part in decoded if part).strip()


def parse_bibtex_fields(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    index = 0
    while index < len(text):
        while index < len(text) and (text[index].isspace() or text[index] == ","):
            index += 1
        match = re.match(r"([A-Za-z][A-Za-z0-9_-]*)\s*=", text[index:])
        if not match:
            next_comma = _first_top_level_comma(text[index:])
            if next_comma < 0:
                break
            index += next_comma + 1
            continue
        name = match.group(1).casefold()
        index += match.end()
        start = index
        depth = 0
        in_quote = False
        escaped = False
        while index < len(text):
            char = text[index]
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"' and depth == 0:
                in_quote = not in_quote
            elif not in_quote:
                if char == "{":
                    depth += 1
                elif char == "}":
                    depth = max(0, depth - 1)
                elif char == "," and depth == 0:
                    break
            index += 1
        fields[name] = _strip_bib_value(text[start:index])
        if index < len(text) and text[index] == ",":
            index += 1
    return fields


def _split_bibtex_names(value: str) -> list[dict[str, str]]:
    names: list[str] = []
    current: list[str] = []
    depth = 0
    index = 0
    while index < len(value):
        char = value[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(0, depth - 1)
        delimiter = re.match(r"\s+and\s+", value[index:], re.IGNORECASE) if depth == 0 and char.isspace() else None
        if delimiter:
            names.append("".join(current).strip())
            current = []
            index += delimiter.end()
            continue
        current.append(char)
        index += 1
    if current:
        names.append("".join(current).strip())
    output = []
    for name in names:
        if not name:
            continue
        if name.startswith("{") and name.endswith("}"):
            output.append({"creatorType": "author", "name": name[1:-1].strip()})
        elif "," in name:
            last, first = name.split(",", 1)
            output.append({"creatorType": "author", "firstName": first.strip(), "lastName": last.strip()})
        else:
            parts = name.split()
            if len(parts) == 1:
                output.append({"creatorType": "author", "lastName": parts[0]})
            else:
                output.append({"creatorType": "author", "firstName": " ".join(parts[:-1]), "lastName": parts[-1]})
    return output


BIB_TYPE_MAP = {
    "article": "journalArticle", "book": "book", "inbook": "bookSection", "incollection": "bookSection",
    "inproceedings": "conferencePaper", "conference": "conferencePaper", "proceedings": "book",
    "phdthesis": "thesis", "mastersthesis": "thesis", "thesis": "thesis", "techreport": "report",
    "report": "report", "online": "webpage", "www": "webpage", "electronic": "webpage",
    "unpublished": "manuscript", "misc": "document", "manual": "document", "dataset": "dataset",
    "patent": "patent", "inreference": "encyclopediaArticle",
}


def _make_item_from_bib(entry: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    fields = dict(entry.get("fields") or {})
    kind = str(entry.get("type") or "misc").casefold()
    item_type = BIB_TYPE_MAP.get(kind, "document")
    item: dict[str, Any] = {"itemType": item_type, "title": fields.get("title", "").strip(), "creators": [], "tags": [], "collections": [], "relations": {}}
    warnings: list[str] = []
    if kind not in BIB_TYPE_MAP:
        warnings.append(f"BibTeX entry {entry.get('key')}: unsupported entry type {kind!r} mapped to Zotero document.")
    if fields.get("author"):
        item["creators"].extend(_split_bibtex_names(fields["author"]))
    if fields.get("editor"):
        editor_creators = _split_bibtex_names(fields["editor"])
        for creator in editor_creators:
            creator["creatorType"] = "editor"
        item["creators"].extend(editor_creators)
    field_map = {
        "abstract": "abstractNote", "doi": "DOI", "url": "url",
        "journal": "publicationTitle", "journaltitle": "publicationTitle",
        "publisher": "publisher", "volume": "volume", "number": "issue", "issue": "issue", "pages": "pages",
        "edition": "edition", "series": "series", "isbn": "ISBN", "issn": "ISSN", "language": "language",
        "address": "place", "location": "place", "institution": "institution", "school": "university",
        "organization": "institution", "type": "reportType", "chapter": "section",
        "howpublished": "medium", "urldate": "accessDate", "note": "extra",
    }
    mapped_source = {"title", "author", "editor", "crossref", "key", "entryset", "file", "keywords", "year", "date", "month", "booktitle"}
    for source, target in field_map.items():
        if source in fields:
            item[target] = fields[source].strip()
    if fields.get("booktitle"):
        item.pop("proceedingsTitle", None)
        item["bookTitle" if kind in {"inbook", "incollection", "inreference"} else "proceedingsTitle"] = fields["booktitle"].strip()
    if fields.get("date"):
        item["date"] = fields["date"].strip()
    elif fields.get("year") and fields.get("month"):
        item["date"] = f"{fields['month'].strip()} {fields['year'].strip()}"
    elif fields.get("year"):
        item["date"] = fields["year"].strip()
    if fields.get("keywords"):
        item["tags"] = [{"tag": value.strip()} for value in re.split(r"[,;]", fields["keywords"]) if value.strip()]
    original_key = str(entry.get("key") or "").strip()
    extra_lines = []
    if original_key:
        extra_lines.append(f"Imported BibTeX key: {original_key}")
    mapped = mapped_source | set(field_map) | {"abstract", "doi", "url", "journal", "journaltitle", "booktitle", "publisher", "volume", "number", "issue", "pages", "edition", "series", "isbn", "issn", "language", "address", "location", "institution", "school", "organization", "type", "chapter", "month", "howpublished", "urldate", "keywords"}
    unknown = sorted(field for field in fields if field not in mapped)
    if "crossref" in fields:
        warnings.append(f"BibTeX entry {original_key}: crossref was not expanded.")
    if unknown:
        warnings.append(f"BibTeX entry {original_key}: unmapped fields were not imported: {', '.join(unknown)}.")
    if extra_lines:
        existing_extra = str(item.get("extra") or "").strip()
        item["extra"] = "\n".join(([existing_extra] if existing_extra else []) + extra_lines)
    return item, warnings


def _parse_ris_records(text: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    current: dict[str, list[str]] | None = None
    last_tag: str | None = None
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        match = re.match(r"^([A-Z0-9]{2})\s{2}-\s?(.*)$", line)
        if match:
            tag, value = match.group(1), match.group(2).strip()
            if tag == "TY":
                if current:
                    records.append(current)
                current = {"TY": [value]}
            elif tag == "ER":
                if current:
                    records.append(current)
                current = None
                last_tag = None
            elif current is not None:
                current.setdefault(tag, []).append(value)
            last_tag = tag
        elif current is not None and line.startswith("      ") and last_tag and current.get(last_tag):
            current[last_tag][-1] += " " + line.strip()
    if current:
        records.append(current)
    return records


RIS_TYPE_MAP = {
    "JOUR": "journalArticle", "JFULL": "journalArticle", "BOOK": "book", "CHAP": "bookSection",
    "CONF": "conferencePaper", "CPAPER": "conferencePaper", "THES": "thesis", "RPRT": "report",
    "ELEC": "webpage", "WEB": "webpage", "DATA": "dataset", "GEN": "document", "UNPB": "manuscript",
    "MGZN": "magazineArticle", "NEWS": "newspaperArticle", "PAT": "patent", "MAP": "map", "VIDEO": "videoRecording",
}


def _first(record: Mapping[str, list[str]], *tags: str) -> str:
    for tag in tags:
        values = record.get(tag)
        if values and values[0].strip():
            return values[0].strip()
    return ""


def _make_item_from_ris(record: Mapping[str, list[str]], index: int) -> tuple[dict[str, Any], list[str]]:
    ris_type = _first(record, "TY").upper()
    item: dict[str, Any] = {"itemType": RIS_TYPE_MAP.get(ris_type, "document"), "title": _first(record, "TI", "T1"),
                            "creators": [], "tags": [], "collections": [], "relations": {}}
    authors = record.get("AU", []) or record.get("A1", [])
    for author in authors:
        if "," in author:
            last, first = author.split(",", 1)
            item["creators"].append({"creatorType": "author", "firstName": first.strip(), "lastName": last.strip()})
        else:
            parts = author.split()
            if len(parts) > 1:
                item["creators"].append({"creatorType": "author", "firstName": " ".join(parts[:-1]), "lastName": parts[-1]})
            elif parts:
                item["creators"].append({"creatorType": "author", "lastName": parts[0]})
    editors = record.get("ED", []) or record.get("A2", [])
    for editor in editors:
        if "," in editor:
            last, first = editor.split(",", 1)
            item["creators"].append({"creatorType": "editor", "firstName": first.strip(), "lastName": last.strip()})
        elif editor.strip():
            parts = editor.split()
            item["creators"].append({"creatorType": "editor", "firstName": " ".join(parts[:-1]), "lastName": parts[-1]})
    field_map = {
        "JO": "publicationTitle", "JF": "publicationTitle", "JA": "journalAbbreviation", "T2": "publicationTitle",
        "BT": "proceedingsTitle", "VL": "volume", "IS": "issue", "PB": "publisher", "CY": "place",
        "DO": "DOI", "UR": "url", "AB": "abstractNote", "LA": "language", "ET": "edition",
        "N1": "extra", "M3": "reportType", "KW": "tags",
    }
    for tag, target in field_map.items():
        values = record.get(tag, [])
        if not values:
            continue
        if tag == "BT" and item["itemType"] == "bookSection":
            target = "bookTitle"
        if target == "tags":
            item["tags"] = [{"tag": value.strip()} for raw in values for value in re.split(r"[,;]", raw) if value.strip()]
        elif target == "extra":
            item[target] = "\n".join(values)
        else:
            item[target] = values[0]
    serial_number = _first(record, "SN")
    if serial_number:
        item["ISSN" if item["itemType"] == "journalArticle" else "ISBN"] = serial_number
    date = _first(record, "PY", "Y1", "DA")
    if date:
        item["date"] = date
    start_page = _first(record, "SP")
    end_page = _first(record, "EP")
    pages = "-".join(part for part in (start_page, end_page) if part)
    if pages:
        item["pages"] = pages
    warnings: list[str] = []
    if ris_type not in RIS_TYPE_MAP:
        warnings.append(f"RIS record {index}: unsupported RIS type {ris_type!r} mapped to Zotero document.")
    known_tags = {"TY", "ER", "TI", "T1", "AU", "A1", "ED", "A2", "JO", "JF", "JA", "T2", "BT", "VL", "IS", "PB", "CY", "DO", "UR", "AB", "LA", "ET", "N1", "M3", "KW", "PY", "Y1", "DA", "SP", "EP", "SN", "ID", "AD", "AN", "C1", "RP", "RI", "CL", "OP", "ST", "T3", "SE", "SV", "TT", "Y2", "AV", "DB", "M1", "M2", "NV", "CA", "CP", "DI", "L1", "L2", "L3", "L4", "LK"}
    unknown_tags = sorted(tag for tag in record if tag not in known_tags)
    if unknown_tags:
        warnings.append(f"RIS record {index}: unsupported tags were not imported: {', '.join(unknown_tags)}.")
    if not item["title"]:
        warnings.append(f"RIS record {index}: title is missing.")
    return item, warnings


def _author_surname(item: Mapping[str, Any]) -> str | None:
    data = _item_data(item)
    creators = data.get("creators") if isinstance(data.get("creators"), list) else []
    for creator in creators:
        if isinstance(creator, Mapping) and str(creator.get("creatorType") or "author") == "author":
            return normalize_text(creator.get("lastName") or creator.get("name") or _display_creator(creator))
    return None


def find_duplicate(candidate: Mapping[str, Any], existing: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    candidate_data = _item_data(candidate)
    candidate_doi = normalize_doi(candidate_data.get("DOI") or candidate_data.get("doi"))
    candidate_title = normalize_text(candidate_data.get("title"))
    candidate_year = _extract_year(candidate_data.get("date"))
    candidate_author = _author_surname(candidate)
    for item in existing:
        data = _item_data(item)
        existing_doi = normalize_doi(data.get("DOI") or data.get("doi"))
        if candidate_doi and existing_doi and candidate_doi.casefold() == existing_doi.casefold():
            return item
        existing_title = normalize_text(data.get("title"))
        existing_year = _extract_year(data.get("date"))
        existing_author = _author_surname(item)
        if candidate_title and candidate_title == existing_title and candidate_year and candidate_year == existing_year and candidate_author and existing_author and candidate_author == existing_author:
            return item
    return None


def _item_creation_result_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    successful = result.get("successful", result.get("success", {})) or {}
    unchanged = result.get("unchanged", {}) or {}
    failed = result.get("failed", {}) or {}
    created = []
    for index, value in successful.items() if isinstance(successful, Mapping) else []:
        if isinstance(value, Mapping):
            key = value.get("key") or value.get("data", {}).get("key") if isinstance(value.get("data", {}), Mapping) else value.get("key")
        else:
            key = value
        created.append({"index": index, "item_key": key})
    return {"created": created, "unchanged": unchanged, "failed": failed,
            "success_count": len(successful) if isinstance(successful, Mapping) else 0,
            "unchanged_count": len(unchanged) if isinstance(unchanged, Mapping) else 0,
            "failed_count": len(failed) if isinstance(failed, Mapping) else 0}


def parse_input_records(path: Path, fmt: str | None) -> tuple[list[dict[str, Any]], list[str]]:
    if not path.exists() or not path.is_file():
        raise LocalIOError(f"Input file does not exist or is not a file: {path}")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise LocalIOError(f"Could not read {path} as UTF-8: {exc}") from exc
    selected_fmt = fmt or ("bibtex" if path.suffix.casefold() in {".bib", ".bibtex"} else "ris" if path.suffix.casefold() == ".ris" else None)
    if selected_fmt not in {"bibtex", "ris"}:
        raise InputError("Could not infer input format; pass --format bibtex or --format ris.")
    records: list[dict[str, Any]] = []
    warnings: list[str] = []
    if selected_fmt == "bibtex":
        if re.search(r"(?im)@string\s*[({]", text):
            warnings.append("BibTeX @string definitions/macros are not expanded by this conservative importer.")
        entries = parse_bibtex_entries(text)
        for entry in entries:
            item, item_warnings = _make_item_from_bib(entry)
            if not item.get("title"):
                warnings.append(f"BibTeX entry {entry.get('key')}: title is missing; it will not be imported.")
                continue
            records.append(item)
            warnings.extend(item_warnings)
    else:
        entries = _parse_ris_records(text)
        for index, entry in enumerate(entries, start=1):
            item, item_warnings = _make_item_from_ris(entry, index)
            if not item.get("title"):
                warnings.append(f"RIS record {index}: title is missing; it will not be imported.")
                continue
            records.append(item)
            warnings.extend(item_warnings)
    if not records:
        raise InputError(f"No importable {selected_fmt.upper()} records with titles were found in {path}.")
    return records, warnings


def _prepare_import_records(client: ZoteroClient, records: Sequence[Mapping[str, Any]], *, collection_key: str | None) -> dict[str, Any]:
    if collection_key:
        key = validate_collection_key(collection_key)
        collection_value, _ = client.get_json(f"{LIBRARY_PREFIX}/collections/{key}")
        if not isinstance(collection_value, dict):
            raise MalformedResponse(f"Unexpected collection response for {key}.")
        collection_data = _item_data(collection_value)
        destination = {"type": "collection", "key": key, "name": collection_data.get("name")}
    else:
        destination = {"type": "library_root", "key": None, "name": "My Library root"}
    existing = client.fetch_all(f"{LIBRARY_PREFIX}/items/top")
    accepted: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    for index, record in enumerate(records):
        duplicate = find_duplicate(record, existing)
        if duplicate:
            normalized = normalize_item(duplicate)
            candidate_doi = normalize_doi(_item_data(record).get("DOI"))
            existing_doi = normalized.get("doi")
            duplicates.append({"input_index": index, "title": _item_data(record).get("title"),
                               "existing_item_key": normalized.get("item_key"), "existing_title": normalized.get("title"),
                               "match_scope": "library" if normalized.get("item_key") else "same_import_batch",
                               "match": "doi" if candidate_doi and existing_doi and candidate_doi.casefold() == existing_doi.casefold() else "title_year_first_author"})
            continue
        item = dict(record)
        item["collections"] = [collection_key] if collection_key else []
        accepted.append(item)
        existing.append(item)
    return {"destination": destination, "records_to_create": accepted, "duplicates_skipped": duplicates,
            "existing_records_scanned": len(existing), "input_record_count": len(records)}


def _bib_entry_signature(entry: str) -> str:
    return " ".join(entry.strip().split())


def merge_bibtex(existing_text: str, incoming_text: str, *, overwrite_existing: bool = False) -> dict[str, Any]:
    existing_entries = parse_bibtex_entries(existing_text)
    incoming_entries = parse_bibtex_entries(incoming_text)
    existing_by_key = {entry["key"]: entry for entry in existing_entries}
    existing_counts: dict[str, int] = {}
    for entry in existing_entries:
        existing_counts[entry["key"]] = existing_counts.get(entry["key"], 0) + 1
    additions: list[str] = []
    replacements: list[tuple[int, int, str, str]] = []
    conflicts: list[dict[str, str]] = []
    already_present: list[str] = []
    incoming_by_key: dict[str, Mapping[str, Any]] = {}
    for entry in incoming_entries:
        key = entry["key"]
        prior_incoming = incoming_by_key.get(key)
        if prior_incoming is not None:
            if _bib_entry_signature(prior_incoming["text"]) != _bib_entry_signature(entry["text"]):
                conflicts.append({"key": key, "reason": "selected Zotero records export different content under the same citation key"})
            continue
        incoming_by_key[key] = entry
        if existing_counts.get(key, 0) > 1:
            conflicts.append({"key": key, "reason": "existing bibliography already contains this citation key more than once"})
            continue
        current = existing_by_key.get(key)
        if current is None:
            additions.append(entry["text"].strip())
        elif _bib_entry_signature(current["text"]) == _bib_entry_signature(entry["text"]):
            already_present.append(key)
        elif overwrite_existing:
            replacements.append((current["start"], current["end"], entry["text"].strip(), key))
        else:
            conflicts.append({"key": key, "reason": "existing entry differs from Zotero export"})
    merged = existing_text
    newline = "\r\n" if "\r\n" in existing_text else "\n"
    if not conflicts:
        for start, end, replacement, _key in sorted(replacements, reverse=True):
            replacement = replacement.replace("\r\n", "\n").replace("\r", "\n").replace("\n", newline)
            merged = merged[:start] + replacement + merged[end:]
        if additions:
            if merged and not merged.endswith(("\n", "\r")):
                merged += newline
            if merged.strip():
                merged += newline
            normalized_additions = [entry.replace("\r\n", "\n").replace("\r", "\n").replace("\n", newline) for entry in additions]
            merged += (newline + newline).join(normalized_additions) + newline
        elif replacements and merged and not merged.endswith(("\n", "\r")):
            merged += newline
    return {"content": merged, "added_keys": [parse_bibtex_entries(entry)[0]["key"] for entry in additions],
            "replaced_keys": [key for _start, _end, _entry, key in replacements],
            "already_present_keys": already_present, "conflicts": conflicts,
            "incoming_entry_count": len(incoming_entries), "existing_entry_count": len(existing_entries)}


def _read_text_file(path: Path) -> str:
    if not path.exists():
        return ""
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            return handle.read()
    except (OSError, UnicodeError) as exc:
        raise LocalIOError(f"Could not read {path} as UTF-8: {exc}") from exc


def _select_exact_item(client: ZoteroClient, *, item_key: str | None = None, doi: str | None = None,
                       identifier: str | None = None, title: str | None = None, author: str | None = None) -> dict[str, Any]:
    selected = sum(bool(value) for value in (item_key, doi, identifier, title, author))
    if selected != 1:
        raise InputError("Choose exactly one citation source: --item-key, --doi, --identifier, --title, or --author.")
    if item_key:
        return client.get_item_raw(validate_item_key(item_key))
    if doi:
        query = normalize_doi(doi)
        if not query:
            raise InputError(f"Invalid DOI: {doi!r}")
        result = search_items(client, doi=query, all_records=True)
        matches = [item for item in result["items"] if (item.get("doi") or "").casefold() == query.casefold()]
    elif identifier:
        result = search_items(client, identifier=identifier, all_records=True)
        matches = [item for item in result["items"] if _item_matches_identifier(item, identifier)]
    elif title:
        exact = normalize_text(title)
        if not exact:
            raise InputError("--title must not be empty.")
        result = search_items(client, query=title, qmode="titleCreatorYear", all_records=True)
        matches = [item for item in result["items"] if normalize_text(item.get("title")) == exact]
        if not matches:
            raw_candidates = client.fetch_all(f"{LIBRARY_PREFIX}/items/top")
            matches = [raw for raw in raw_candidates if _bibliographic_item(raw) and normalize_text(_item_data(raw).get("title")) == exact]
    else:
        exact_author = normalize_text(author)
        if not exact_author:
            raise InputError("--author must not be empty.")
        raw_candidates = client.fetch_all(f"{LIBRARY_PREFIX}/items/top")
        matches = []
        for raw in raw_candidates:
            if not _bibliographic_item(raw):
                continue
            creators = _item_data(raw).get("creators") or []
            for creator in creators:
                if not isinstance(creator, Mapping) or str(creator.get("creatorType") or "author").casefold() != "author":
                    continue
                full_name = normalize_text(_display_creator(creator))
                surname = normalize_text(creator.get("lastName") or creator.get("name") or "")
                if exact_author in {full_name, surname}:
                    matches.append(raw)
                    break
    if not matches:
        raise NoMatchError("No exact Zotero record match was found; no citation was inserted.")
    if len(matches) > 1:
        keys = [item.get("item_key") or _item_key(item) for item in matches]
        raise WriteConflictError(f"More than one exact Zotero record matched ({keys}); use --item-key to disambiguate.")
    key = matches[0].get("item_key") or _item_key(matches[0])
    if not key:
        raise MalformedResponse("Matched Zotero record has no item key.")
    return client.get_item_raw(key)


def _get_citation_key_for_item(client: ZoteroClient, raw_item: Mapping[str, Any], *, allow_generated: bool) -> tuple[str, str]:
    key = _item_key(raw_item)
    if not key:
        raise MalformedResponse("Zotero item response has no key.")
    mapping = client.citation_keys([key])
    if mapping.get(key):
        return mapping[key], "better-bibtex"
    data = _item_data(raw_item)
    extra_key = _citation_key_from_extra(data.get("extra"))
    if extra_key:
        return extra_key, "extra-field"
    if not allow_generated:
        raise NoMatchError("No existing citation key was available from Better BibTeX or the item's Extra field. Install/enable Better BibTeX, or explicitly pass --allow-generated-key to use a Zotero-export-generated key.")
    bib, meta = export_records(client, [raw_item], "bibtex", allow_generated_keys=True)
    entries = parse_bibtex_entries(bib)
    if not entries:
        raise NoMatchError("Zotero's standard BibTeX exporter did not return a citation key.")
    return entries[0]["key"], "zotero-generated-export"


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
        path = f"{LIBRARY_PREFIX}/items"
        if args.collection_key:
            path = f"{LIBRARY_PREFIX}/collections/{validate_collection_key(args.collection_key)}/items"
        needs_all = args.all_records or bool(args.year)
        records, total = _get_page_records(client, path, params, limit=args.limit, start=args.start, all_records=needs_all)
        if args.year:
            records = [record for record in records if _raw_item_year(record) == str(args.year)]
            if needs_all:
                total = len(records)
        return {"items": client.enrich_normalized(records), "total_results": total, "returned": len(records), "start": args.start, "complete_scan": needs_all}, warnings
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


if __name__ == "__main__":
    raise SystemExit(main())

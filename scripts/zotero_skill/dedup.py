"""Early, read-only duplicate screening for URL-driven Zotero ingestion.

This module does not fetch user-supplied URLs. It normalizes them locally and
queries only Zotero's loopback Local API for candidate existing records.
"""
from __future__ import annotations

import re
import urllib.parse
from pathlib import Path
from typing import Any, Mapping, Sequence

from .common import InputError, LocalIOError, normalize_doi, normalize_item
from .api import (
    LIBRARY_PREFIX,
    ZoteroClient,
    _bibliographic_item,
    _item_data,
    _item_key,
    _item_matches_doi,
    _item_matches_identifier,
)

TRACKING_QUERY_KEYS = {
    "fbclid", "gclid", "dclid", "gbraid", "wbraid", "mc_cid", "mc_eid",
    "igshid", "ref_src", "yclid", "vero_conv", "vero_id", "oly_anon_id",
    "oly_enc_id", "_hsenc", "_hsmi", "mkt_tok",
}
ISBN_CANDIDATE_RE = re.compile(r"(?<![0-9Xx])(?:97[89][0-9Xx-]{10,18}|[0-9Xx-]{10,18})(?![0-9Xx])")
DOI_PATH_RE = re.compile(r"(?:^|/)doi/(?:full/|abs/|pdf/|epdf/)?(10\.\d{4,9}/[^?#]+)$", re.IGNORECASE)


def normalize_isbn(value: Any) -> str | None:
    """Return a normalized, checksum-valid ISBN-10 or ISBN-13, if present."""
    if value is None:
        return None
    text = re.sub(r"[\s-]+", "", str(value)).upper()
    if len(text) == 10 and re.fullmatch(r"\d{9}[\dX]", text):
        total = sum((10 - index) * (10 if char == "X" else int(char)) for index, char in enumerate(text))
        return text if total % 11 == 0 else None
    if len(text) == 13 and text.isdigit() and text.startswith(("978", "979")):
        total = sum(int(char) * (1 if index % 2 == 0 else 3) for index, char in enumerate(text[:12]))
        check_digit = (10 - total % 10) % 10
        return text if check_digit == int(text[-1]) else None
    return None


def normalize_url_for_matching(value: str) -> str:
    """Normalize URL syntax conservatively for duplicate comparison.

    Scheme, path case, trailing slash, and non-tracking query parameters are
    preserved because they can distinguish resources. Fragments and known
    tracking parameters are removed. This function performs no network access.
    """
    raw = str(value or "").strip()
    try:
        parts = urllib.parse.urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise InputError(f"Invalid URL {value!r}: {exc}") from exc
    if parts.scheme.casefold() not in {"http", "https"}:
        raise InputError(f"Unsupported URL scheme in {value!r}; only http and https URLs are accepted.")
    if not parts.hostname:
        raise InputError(f"URL {value!r} has no hostname.")
    if parts.username is not None or parts.password is not None:
        raise InputError("URLs containing embedded credentials are not accepted for duplicate screening.")

    host = parts.hostname.rstrip(".").casefold()
    if not host or any(char.isspace() for char in host):
        raise InputError(f"URL {value!r} has an invalid hostname.")
    if ":" not in host:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise InputError(f"URL {value!r} has an invalid internationalized hostname.") from exc
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    default_port = (parts.scheme.casefold() == "http" and port == 80) or (parts.scheme.casefold() == "https" and port == 443)
    netloc = host if port is None or default_port else f"{host}:{port}"

    query_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True, strict_parsing=False)
    kept_pairs = []
    for key, val in query_pairs:
        key_folded = key.casefold()
        if key_folded.startswith("utm_") or key_folded in TRACKING_QUERY_KEYS:
            continue
        kept_pairs.append((key, val))
    query = urllib.parse.urlencode(kept_pairs, doseq=True)
    path = parts.path or "/"
    return urllib.parse.urlunsplit((parts.scheme.casefold(), netloc, path, query, ""))


def extract_url_identifiers(value: str) -> dict[str, str | None]:
    """Extract only explicit/high-confidence DOI and ISBN identifiers from a URL."""
    parts = urllib.parse.urlsplit(value)
    host = (parts.hostname or "").casefold().rstrip(".")
    path = urllib.parse.unquote(parts.path or "")
    query_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    query_by_key: dict[str, list[str]] = {}
    for key, val in query_pairs:
        query_by_key.setdefault(key.casefold(), []).append(val)

    doi: str | None = None
    if host in {"doi.org", "dx.doi.org", "www.doi.org"}:
        doi = normalize_doi(path.lstrip("/"))
    if not doi:
        for candidate in query_by_key.get("doi", []):
            doi = normalize_doi(candidate)
            if doi:
                break
    if not doi:
        match = DOI_PATH_RE.search(path)
        if match:
            candidate = match.group(1).rstrip("/")
            candidate = re.sub(r"/(?i:full|pdf|abstract|epdf)$", "", candidate)
            doi = normalize_doi(candidate)

    isbn: str | None = None
    for name in ("isbn", "isbn10", "isbn13"):
        for candidate in query_by_key.get(name, []):
            isbn = normalize_isbn(candidate)
            if isbn:
                break
        if isbn:
            break
    if not isbn:
        path_segments = [urllib.parse.unquote(segment) for segment in parts.path.split("/") if segment]
        for index, segment in enumerate(path_segments[:-1]):
            if segment.casefold() in {"isbn", "isbn10", "isbn13"}:
                isbn = normalize_isbn(path_segments[index + 1])
                if isbn:
                    break
    if not isbn:
        for match in ISBN_CANDIDATE_RE.finditer(path):
            isbn = normalize_isbn(match.group(0))
            if isbn:
                break

    return {"doi": doi, "isbn": isbn}


def read_urls_file(path: str) -> list[str]:
    """Read one URL per line; ignore blank lines and comments beginning with #."""
    try:
        content = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise LocalIOError(f"Could not read URL list {path!r}: {exc}") from exc
    urls = []
    for line in content.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            urls.append(stripped)
    if not urls:
        raise InputError(f"URL list {path!r} contains no URLs.")
    return urls


def _record_url(raw: Mapping[str, Any]) -> str | None:
    value = _item_data(raw).get("url")
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return normalize_url_for_matching(value)
    except InputError:
        return None


def _record_doi(raw: Mapping[str, Any]) -> str | None:
    data = _item_data(raw)
    doi = normalize_doi(data.get("DOI") or data.get("doi"))
    if doi:
        return doi
    for line in str(data.get("extra") or "").splitlines():
        match = re.match(r"(?i)^\s*doi\s*:\s*(.*?)\s*$", line)
        if match:
            doi = normalize_doi(match.group(1))
            if doi:
                return doi
    return None


def _record_isbn_match(raw: Mapping[str, Any], isbn: str) -> bool:
    data = _item_data(raw)
    candidates = [data.get("ISBN"), data.get("isbn")]
    candidates.extend(re.findall(r"(?im)^\s*ISBN(?:-10|-13)?\s*:\s*(.*?)\s*$", str(data.get("extra") or "")))
    return any(normalize_isbn(candidate) == isbn for candidate in candidates if candidate)


def _match_summary(raw: Mapping[str, Any], match_type: str) -> dict[str, Any]:
    normalized = normalize_item(raw)
    return {
        "item_key": normalized.get("item_key"),
        "title": normalized.get("title"),
        "authors": normalized.get("authors", []),
        "year": normalized.get("year"),
        "item_type": normalized.get("item_type"),
        "doi": normalized.get("doi"),
        "isbn": normalized.get("isbn"),
        "url": normalized.get("url"),
        "match_type": match_type,
    }


def _evaluate_candidates(entry: Mapping[str, Any], candidates: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    doi = entry.get("identifiers", {}).get("doi")
    isbn = entry.get("identifiers", {}).get("isbn")
    wanted_url = entry.get("normalized_url")
    strong: list[tuple[Mapping[str, Any], str]] = []
    url_matches: list[Mapping[str, Any]] = []
    identifier_conflict_keys: set[str] = set()
    for index, raw in enumerate(candidates):
        if not _bibliographic_item(raw):
            continue
        key = _item_key(raw) or f"anonymous-{index}"
        data = _item_data(raw)
        record_doi = _record_doi(raw)
        record_isbn = normalize_isbn(data.get("ISBN") or data.get("isbn"))
        doi_match = bool(doi and _item_matches_doi(raw, doi))
        isbn_match = bool(isbn and _record_isbn_match(raw, isbn))
        if doi_match:
            strong.append((raw, "doi"))
        elif isbn_match:
            strong.append((raw, "isbn"))
        if doi and record_doi and record_doi.casefold() != doi.casefold():
            identifier_conflict_keys.add(key)
        if isbn and record_isbn and record_isbn != isbn:
            identifier_conflict_keys.add(key)
        record_url = _record_url(raw)
        if wanted_url and record_url and record_url == wanted_url:
            url_matches.append(raw)

    strong_by_key: dict[str, tuple[Mapping[str, Any], str]] = {}
    for index, (raw, match_type) in enumerate(strong):
        key = _item_key(raw) or f"anonymous-{index}"
        strong_by_key[key] = (raw, match_type)
    url_by_key = {_item_key(raw) or f"url-{i}": raw for i, raw in enumerate(url_matches)}
    strong_keys = set(strong_by_key)
    url_keys = set(url_by_key)
    all_matches: list[dict[str, Any]] = []
    for raw, match_type in strong_by_key.values():
        all_matches.append(_match_summary(raw, match_type))
    for key, raw in url_by_key.items():
        if key not in strong_keys:
            all_matches.append(_match_summary(raw, "url"))

    if strong_by_key:
        conflicting_url_record = any(key not in strong_keys for key in url_keys)
        conflicting_identifier = any(key in identifier_conflict_keys for key in strong_keys)
        if len(strong_by_key) == 1 and not conflicting_url_record and not conflicting_identifier:
            match_type = next(iter(strong_by_key.values()))[1]
            return {"status": "existing_exact", "reason": f"exact_{match_type}",
                    "matches": all_matches, "next_action": "skip_existing"}
        return {"status": "possible_match", "reason": "multiple_or_conflicting_identifier_matches",
                "matches": all_matches, "next_action": "review"}
    if url_matches:
        conflicting_identifiers = any(key in identifier_conflict_keys for key in url_by_key)
        return {"status": "possible_match",
                "reason": "url_match_identifier_conflict" if conflicting_identifiers else "exact_normalized_url",
                "matches": all_matches, "next_action": "review"}
    return None


def _quicksearch(client: ZoteroClient, query: str) -> list[dict[str, Any]]:
    return [raw for raw in client.fetch_all(
        f"{LIBRARY_PREFIX}/items/top", params={"q": query, "qmode": "everything"}
    ) if _bibliographic_item(raw)]


def screen_urls(client: ZoteroClient, urls: Sequence[str]) -> dict[str, Any]:
    """Screen a URL batch against the local Zotero library without writing.

    Exact DOI/ISBN matches are classified as existing records. URL-only matches
    are review candidates because the same URL can later serve different content.
    If targeted searches fail, at most one full top-level-library scan is made
    for all unresolved primary URLs combined.
    """
    if not urls:
        raise InputError("Provide at least one URL.")

    entries: list[dict[str, Any]] = []
    url_to_root: dict[str, int] = {}
    doi_to_root: dict[str, int] = {}
    isbn_to_root: dict[str, int] = {}
    roots: list[int] = []

    for index, raw_value in enumerate(urls, start=1):
        original = str(raw_value).strip()
        entry: dict[str, Any] = {
            "index": index, "input_url": original, "normalized_url": None,
            "identifiers": {"doi": None, "isbn": None}, "status": None,
            "reason": None, "duplicate_of_index": None, "duplicate_of_status": None,
            "matches": [], "next_action": None,
        }
        try:
            normalized = normalize_url_for_matching(original)
            identifiers = extract_url_identifiers(original)
        except (InputError, ValueError) as exc:
            entry.update({"status": "invalid_url", "reason": str(exc), "next_action": "fix_input"})
            entries.append(entry)
            continue
        entry["normalized_url"] = normalized
        entry["identifiers"] = identifiers

        possible_roots = []
        if normalized in url_to_root:
            possible_roots.append(url_to_root[normalized])
        if identifiers.get("doi") and identifiers["doi"].casefold() in doi_to_root:
            possible_roots.append(doi_to_root[identifiers["doi"].casefold()])
        if identifiers.get("isbn") and identifiers["isbn"] in isbn_to_root:
            possible_roots.append(isbn_to_root[identifiers["isbn"]])
        if possible_roots:
            root = min(possible_roots)
            merged_roots = set(possible_roots) - {root}
            # A later URL can bridge two earlier aliases (for example, one URL
            # was seen before its DOI was known). Merge those pending roots
            # before any Zotero queries so only one representative is screened.
            for merged in merged_roots:
                prior = entries[merged]
                prior.update({"status": "duplicate_in_batch", "reason": "identity_aliases_resolve_to_same_input_record",
                              "duplicate_of_index": root + 1, "next_action": "skip_duplicate_input"})
                if merged in roots:
                    roots.remove(merged)
                for mapping in (url_to_root, doi_to_root, isbn_to_root):
                    for alias, mapped_root in list(mapping.items()):
                        if mapped_root == merged:
                            mapping[alias] = root
            entry.update({"status": "duplicate_in_batch", "reason": "same_normalized_url_or_identifier_as_an_earlier_input",
                          "duplicate_of_index": root + 1, "next_action": "skip_duplicate_input"})
            # Learn additional identity aliases from this duplicate so later
            # inputs can point straight to the original root.
            url_to_root[normalized] = root
            if identifiers.get("doi"):
                doi_to_root[identifiers["doi"].casefold()] = root
            if identifiers.get("isbn"):
                isbn_to_root[identifiers["isbn"]] = root
        else:
            root = index - 1
            entry["status"] = "pending"
            roots.append(root)
            url_to_root[normalized] = root
            if identifiers.get("doi"):
                doi_to_root[identifiers["doi"].casefold()] = root
            if identifiers.get("isbn"):
                isbn_to_root[identifiers["isbn"]] = root
        entries.append(entry)

    quicksearch_calls = 0
    unresolved_roots: list[int] = []
    for root in roots:
        entry = entries[root]
        identifiers = entry["identifiers"]
        identifier_candidates: dict[str, dict[str, Any]] = {}
        exact_match_found = False
        for identifier_query in (identifiers.get("doi"), identifiers.get("isbn")):
            if not identifier_query:
                continue
            candidates = _quicksearch(client, identifier_query)
            quicksearch_calls += 1
            for candidate_index, candidate in enumerate(candidates):
                candidate_key = _item_key(candidate) or f"anonymous-{identifier_query}-{candidate_index}"
                identifier_candidates[candidate_key] = candidate
            match = _evaluate_candidates(entry, list(identifier_candidates.values()))
            if match and match["status"] == "existing_exact":
                entry.update(match)
                exact_match_found = True
                break
        if exact_match_found:
            continue
        match = _evaluate_candidates(entry, list(identifier_candidates.values()))
        if match:
            entry.update(match)
            continue
        candidates = _quicksearch(client, entry["normalized_url"])
        quicksearch_calls += 1
        match = _evaluate_candidates(entry, candidates)
        if match:
            entry.update(match)
        else:
            unresolved_roots.append(root)

    full_scan_used = False
    library_records_scanned = 0
    if unresolved_roots:
        raw_items = [raw for raw in client.fetch_all(f"{LIBRARY_PREFIX}/items/top") if _bibliographic_item(raw)]
        full_scan_used = True
        library_records_scanned = len(raw_items)
        for root in unresolved_roots:
            match = _evaluate_candidates(entries[root], raw_items)
            if match:
                entries[root].update(match)
            else:
                entries[root].update({"status": "no_match", "reason": "no_url_or_identifier_match",
                                      "matches": [], "next_action": "continue_ingestion"})

    # Resolve input duplicates after the primary URL has been screened, so each
    # duplicate also reports the primary input's library-match outcome. Resolve
    # any alias chains created when a later URL links two earlier batch entries.
    def canonical_root_index(entry_index: int) -> int:
        seen: set[int] = set()
        current = entry_index
        while entries[current]["status"] == "duplicate_in_batch":
            if current in seen:
                break
            seen.add(current)
            target = entries[current].get("duplicate_of_index")
            if not target:
                break
            current = int(target) - 1
        return current

    for entry_index, entry in enumerate(entries):
        if entry["status"] == "duplicate_in_batch":
            root_index = canonical_root_index(entry_index)
            root = entries[root_index]
            entry["duplicate_of_index"] = root_index + 1
            entry["duplicate_of_status"] = root["status"]
            entry["matches"] = list(root.get("matches") or [])

    counts: dict[str, int] = {}
    for entry in entries:
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
    return {
        "input_count": len(entries),
        "unique_valid_url_count": len(roots),
        "status_counts": counts,
        "quicksearch_calls": quicksearch_calls,
        "full_library_scan_used": full_scan_used,
        "library_records_scanned": library_records_scanned,
        "read_only": True,
        "records": entries,
    }


__all__ = [name for name in globals() if not name.startswith("__")]

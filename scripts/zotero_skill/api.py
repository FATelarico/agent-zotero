"""Local Zotero API transport, diagnostics, discovery, and search."""
from __future__ import annotations

from .common import *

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
                  page_size: int | None = None, max_items: int | None = None,
                  max_pages: int = 10000) -> list[dict[str, Any]]:
        """Fetch every matching record.

        Zotero's Local API returns all matching records when ``limit`` and
        ``start`` are omitted. Use that one-request fast path by default.
        Callers can pass ``page_size`` or ``max_items`` to request bounded,
        paginated reads. If an ostensibly unbounded response advertises more
        results than it contains, continue safely using its next Link or
        explicit local pagination parameters.
        """
        query = dict(params or {})
        had_start_parameter = "start" in query
        had_limit_parameter = "limit" in query
        initial_start = int(query.pop("start", 0) or 0)
        requested_limit = query.pop("limit", None)
        if max_items is not None and int(max_items) <= 0:
            return []

        # Preserve explicit/bounded pagination for callers that need to cap
        # response sizes. Full-library reads without these options use one
        # unpaginated Local API request first.
        bounded = (page_size is not None or max_items is not None or requested_limit is not None
                   or had_start_parameter or had_limit_parameter or initial_start != 0)
        if bounded:
            if page_size is None:
                page_size = min(100, int(max_items)) if max_items is not None else (int(requested_limit) if requested_limit is not None else 100)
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

        # Fast path: no limit/start query parameters. This is Zotero Local
        # API's documented default and avoids one round trip per 100 records.
        value, response = self.get_json(path, query or None)
        collected = _response_items(value, context=path)
        total_raw = _header_value(response.headers, "Total-Results")
        try:
            total = int(total_raw) if total_raw is not None else None
        except (TypeError, ValueError):
            total = None
        next_url = _next_link_url(
            _header_value(response.headers, "Link") or "",
            response.url or self._build_api_url(path, query),
            self.base_url,
        )
        start = len(collected)
        pages_fetched = 1
        while next_url or (total is not None and start < total):
            if pages_fetched >= max_pages:
                raise MalformedResponse(f"Pagination exceeded {max_pages} pages for {path}.")
            if next_url:
                response = self._request_url(next_url, allowed_prefixes=("/api/",))
                value = _parse_json(response.text(), context=next_url)
                page_items = _response_items(value, context=next_url)
            else:
                # Defensive fallback for local versions/proxies that return a
                # partial response without a Link header despite Total-Results.
                page_query = dict(query)
                page_query.update({"limit": 100, "start": start})
                value, response = self.get_json(path, page_query)
                page_items = _response_items(value, context=path)
            if not page_items:
                break
            collected.extend(page_items)
            start += len(page_items)
            pages_fetched += 1
            link_header = _header_value(response.headers, "Link") or ""
            next_url = _next_link_url(
                link_header,
                response.url or self._build_api_url(path, query),
                self.base_url,
            )
            total_raw = _header_value(response.headers, "Total-Results")
            if total_raw is not None:
                try:
                    total = int(total_raw)
                except (TypeError, ValueError):
                    total = None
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

    def get_items_raw(self, item_keys: Sequence[str]) -> list[dict[str, Any]]:
        """Fetch selected items in documented itemKey batches, in requested order.

        Zotero accepts up to 50 comma-separated item keys per multi-item request.
        All keys are validated before network access. Missing keys are collected
        across batches and reported together instead of silently dropping them.
        Duplicate input keys are fetched once but retained in the returned order.
        """
        requested_keys = [validate_item_key(key) for key in item_keys]
        if not requested_keys:
            return []

        unique_keys = list(dict.fromkeys(requested_keys))
        records_by_key: dict[str, dict[str, Any]] = {}
        for offset in range(0, len(unique_keys), ITEM_KEY_BATCH_SIZE):
            batch = unique_keys[offset:offset + ITEM_KEY_BATCH_SIZE]
            context = f"items for Zotero keys {', '.join(batch)}"
            value, _ = self.get_json(f"{LIBRARY_PREFIX}/items", {"itemKey": ",".join(batch)})
            records = _response_items(value, context=context)
            expected = set(batch)
            batch_records: dict[str, dict[str, Any]] = {}
            for record in records:
                key = _item_key(record)
                if not key:
                    raise MalformedResponse(f"Zotero returned an item without an item key ({context}).")
                if key not in expected:
                    raise MalformedResponse(
                        f"Zotero returned unexpected item key {key} for a batched lookup ({context})."
                    )
                if key in batch_records:
                    raise MalformedResponse(f"Zotero returned duplicate item key {key} ({context}).")
                batch_records[key] = record
            records_by_key.update(batch_records)

        missing = [key for key in unique_keys if key not in records_by_key]
        if missing:
            missing_text = ", ".join(missing)
            raise NoMatchError(
                f"No Zotero item was found for requested item key(s): {missing_text}. "
                "Check that the keys belong to the local user's library.",
                details={"missing_item_keys": missing, "requested_item_keys": unique_keys},
            )

        return [records_by_key[key] for key in requested_keys]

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
        # Zotero's Local API is unpaginated by default; avoid forcing 100-item
        # pages for searches that explicitly request all matching records.
        records = client.fetch_all(path, params=params)
        return records, len(records)
    page = client.fetch_page(path, params=params, limit=limit, start=start)
    return page["items"], page["total"]
def _bibliographic_item(item: Mapping[str, Any]) -> bool:
    item_type = str(_item_data(item).get("itemType") or "").casefold()
    return item_type not in {"attachment", "note", "annotation"}
def _items_endpoint(collection_key: str | None = None, *, include_children: bool = False) -> str:
    """Return a documented items route, excluding child records by default."""
    suffix = "items" if include_children else "items/top"
    if collection_key:
        key = validate_collection_key(collection_key)
        return f"{LIBRARY_PREFIX}/collections/{key}/{suffix}"
    return f"{LIBRARY_PREFIX}/{suffix}"
def _raw_item_year(item: Mapping[str, Any]) -> str | None:
    data = _item_data(item)
    meta = item.get("meta") if isinstance(item.get("meta"), Mapping) else {}
    return _extract_year(data.get("date") or meta.get("parsedDate"))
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

    # Metadata-only searches should use /items/top so Zotero does not return
    # child attachment/note records. An explicit free-text `everything` query
    # can include indexed attachment text, so preserve /items for that mode.
    identifier_search = bool(doi or identifier)
    fulltext_query = bool(query and qmode == "everything" and not identifier_search)
    path = _items_endpoint(collection_key, include_children=fulltext_query)
    needs_local_filter_all = bool(year or identifier_search)
    fetch_everything = all_records or needs_local_filter_all

    if identifier_search:
        # Exact-first strategy: quicksearch narrows candidates; local metadata
        # comparison determines identity. Scan top-level metadata only if the
        # quicksearch candidates do not contain an exact match.
        candidates = client.fetch_all(path, params=params)
        if doi:
            records = [record for record in candidates
                       if _bibliographic_item(record) and _item_matches_doi(record, doi)]
        else:
            records = [record for record in candidates
                       if _bibliographic_item(record) and _item_matches_identifier(record, identifier or "")]

        if not records:
            fallback_path = _items_endpoint(collection_key, include_children=False)
            fallback_params = {name: value for name, value in params.items() if name not in {"q", "qmode"}}
            fallback_candidates = client.fetch_all(fallback_path, params=fallback_params)
            if doi:
                records = [record for record in fallback_candidates
                           if _bibliographic_item(record) and _item_matches_doi(record, doi)]
            else:
                records = [record for record in fallback_candidates
                           if _bibliographic_item(record) and _item_matches_identifier(record, identifier or "")]
        total = len(records)
    else:
        fetch_everything = all_records or bool(year)
        records, total = _get_page_records(client, path, params, limit=limit, start=start, all_records=fetch_everything)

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
        records = client.get_items_raw(item_keys)
    elif collection_key:
        key = validate_collection_key(collection_key)
        records = client.fetch_all(f"{LIBRARY_PREFIX}/collections/{key}/items/top")
    else:
        records = client.fetch_all(f"{LIBRARY_PREFIX}/items/top")
    unique: dict[str, dict[str, Any]] = {}
    for record in records:
        key = _item_key(record)
        if key and _bibliographic_item(record):
            unique[key] = dict(record)
    return list(unique.values())

__all__ = [name for name in globals() if not name.startswith("__")]

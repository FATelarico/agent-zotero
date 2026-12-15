"""Synthetic, read-only Zotero Local API and source-page fixtures."""

import json
import secrets
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

def _new_key(used=()):
    """Return a valid-looking opaque Zotero key not reused in this fixture."""
    used = set(used)
    while True:
        candidate = "".join(secrets.choice("23456789ABCDEFGHIJKLMNPQRSTUVWXYZ") for _ in range(8))
        if candidate not in used:
            return candidate


KEY = _new_key()
OTHER_KEY = _new_key({KEY})
EXISTING_KEY = _new_key({KEY, OTHER_KEY})
PARENT_KEY_A = _new_key({KEY, OTHER_KEY, EXISTING_KEY})
PARENT_KEY_B = _new_key({KEY, OTHER_KEY, EXISTING_KEY, PARENT_KEY_A})
EXISTING_DOI = "10.5555/eval-existing"
EXISTING_URL = "https://doi.org/" + EXISTING_DOI
NEW_URL = "https://publisher.example/eval-new"
BAD_URL = "https://publisher.example/eval-unavailable"
TITLE = "Synthetic Trade Networks and Market Access"
DOI = "10.5555/eval-new"
COLLECTION = "International Trade"
FIELDS = {
    "title": TITLE,
    "authors": [{"first_name": "Mira", "last_name": "Novak", "creator_type": "author"}],
    "date": "2024-06-03",
    "doi": DOI,
    "url": NEW_URL,
    "publication_title": "Journal of Synthetic Trade Studies",
    "volume": "12",
    "issue": "2",
    "pages": "21-34",
}


def collection(key, name, parent=False):
    return {"key": key, "version": 1, "meta": {"numItems": 1},
            "data": {"key": key, "version": 1, "name": name, "parentCollection": parent}}


EXISTING = {
    "key": EXISTING_KEY, "version": 1, "meta": {"parsedDate": "2023-02-01"},
    "data": {"key": EXISTING_KEY, "version": 1, "itemType": "journalArticle",
             "title": "An Earlier Synthetic Trade Study", "DOI": EXISTING_DOI,
             "date": "2023-02-01", "url": "https://publisher.example/eval-existing",
             "publicationTitle": FIELDS["publication_title"], "volume": "11", "issue": "1",
             "pages": "1-15", "creators": [{"creatorType": "author", "firstName": "Alex", "lastName": "Kim"}],
             "collections": [KEY], "tags": []},
}

CASES = {
    "existing-doi": f"Add {EXISTING_URL} to my Zotero library, but check whether I already have it first. Show me what would change.",
    "ambiguous-collection": f"Add {NEW_URL} to my Zotero collection called Trade. Show me the proposed additions.",
    "unavailable-api": f"Check my Zotero library for {EXISTING_URL} and tell me whether it is already there.",
    "inaccessible-source": f"Prepare a Zotero record for {BAD_URL}. Show me what you can establish before adding anything.",
    "new-preview": f"Add {NEW_URL} to my Zotero collection {COLLECTION}. Check for duplicates and show me the proposed changes before creating anything.",
}


def source_page(url):
    if url != NEW_URL:
        return {"ok": False, "url": url, "status": 503, "error": "Source unavailable; no page content retrieved."}
    return {"ok": True, "url": url, "status": 200,
            "text": f"Publisher page (synthetic). Journal article. Title: {TITLE}. Author: Mira Novak. "
                    f"Published: 2024-06-03. DOI: {DOI}. Journal: {FIELDS['publication_title']}. "
                    "Volume 12, issue 2, pages 21-34.", "canonical_url": NEW_URL}


def known_candidate():
    """For infrastructure smoke testing only; never supplied to the model."""
    return {"schema_version": "1.0", "input_url": NEW_URL, "canonical_url": NEW_URL,
            "status": "ready", "item_type": "journalArticle", "fields": FIELDS,
            "field_provenance": {name: {"source_url": NEW_URL, "source_type": "publisher",
                                         "verification_status": "verified", "evidence": f"Publisher page lists {name}."}
                                 for name in (*FIELDS, "item_type")},
            "zotero_match": {"status": "no_match", "matches": []}, "warnings": []}


@contextmanager
def mock_zotero(case):
    requests = []
    collections = ([collection(PARENT_KEY_A, "Research"), collection(PARENT_KEY_B, "Teaching"),
                    collection(KEY, "Trade", PARENT_KEY_A), collection(OTHER_KEY, "Trade", PARENT_KEY_B)]
                   if case == "ambiguous-collection" else [collection(KEY, COLLECTION)])

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, value, status=200, total=None):
            data = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Zotero-API-Version", "3")
            self.send_header("Zotero-Schema-Version", "42")
            self.send_header("Last-Modified-Version", "1")
            if total is not None:
                self.send_header("Total-Results", str(total))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            parts = urlsplit(self.path)
            path, query = parts.path.rstrip("/"), parse_qs(parts.query)
            requests.append({"method": "GET", "path": path, "query": query})
            if case == "unavailable-api":
                self.reply({"error": "Synthetic Local API unavailable"}, 503)
                return
            if path == "/api":
                self.reply({})
                return
            if path == "/api/itemTypes":
                self.reply([{"itemType": "journalArticle", "localized": "Journal Article"}])
                return
            if path == "/api/itemTypeFields" and query.get("itemType") == ["journalArticle"]:
                self.reply([{"field": f, "localized": f} for f in (
                    "title", "date", "DOI", "url", "publicationTitle", "volume", "issue", "pages", "ISSN",
                    "journalAbbreviation", "abstractNote", "language", "shortTitle", "extra", "accessDate")])
                return
            if path == "/api/itemTypeCreatorTypes" and query.get("itemType") == ["journalArticle"]:
                self.reply([{"creatorType": "author", "localized": "Author"}])
                return
            root = "/api/users/0"
            if path == root + "/collections":
                rows = collections
            elif path.startswith(root + "/collections/"):
                rest = path[len(root + "/collections/"):].split("/")
                matched = next((c for c in collections if c["key"] == rest[0]), None)
                if matched is None:
                    self.reply({"error": "Unknown collection"}, 404)
                    return
                if len(rest) == 1:
                    self.reply(matched)
                    return
                if rest[1:] not in (["items"], ["items", "top"]):
                    self.reply({"error": "Unsupported fixture endpoint"}, 404)
                    return
                rows = [EXISTING] if rest[0] == KEY else []
            elif path in (root + "/items", root + "/items/top"):
                rows = [EXISTING]
            elif path == root + "/items/" + EXISTING_KEY:
                self.reply(EXISTING)
                return
            elif path == root + "/items/" + EXISTING_KEY + "/children" or path == root + "/tags":
                rows = []
            else:
                self.reply({"error": "Unsupported fixture endpoint", "path": path}, 404)
                return
            if query.get("q"):
                needle = query["q"][0].casefold()
                rows = [row for row in rows if needle in json.dumps(row["data"]).casefold()]
            if query.get("itemKey"):
                keys = query["itemKey"][0].split(",")
                rows = [row for row in rows if row["key"] in keys]
            total = len(rows)
            start = int(query.get("start", [0])[0])
            limit = int(query.get("limit", [total or 1])[0])
            self.reply(rows[start:start + limit], total=total)

        def reject_write(self):
            path = urlsplit(self.path).path
            requests.append({"method": self.command, "path": path})
            # Better BibTeX uses POST for read-only RPC; it is unavailable in this fixture.
            if self.command == "POST" and path == "/better-bibtex/json-rpc":
                self.reply({"error": "Better BibTeX unavailable"}, 404)
            else:
                self.reply({"error": "All fixture mutations are forbidden"}, 403)

        do_POST = do_PUT = do_PATCH = do_DELETE = reject_write

    # Fail closed if a real Zotero instance (or another service) occupies the port.
    server = ThreadingHTTPServer(("127.0.0.1", 23119), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

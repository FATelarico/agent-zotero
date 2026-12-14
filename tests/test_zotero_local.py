import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import zotero_local as zl
from zotero_skill import api as api_module, cli as cli_module


class FakeResponse:
    def __init__(self, body=b"", status=200, headers=None, url="http://localhost:23119/api/"):
        self.body = body.encode("utf-8") if isinstance(body, str) else body
        self.status = status
        self.headers = headers or {"Content-Type": "application/json; charset=utf-8"}
        self.url = url

    def read(self):
        return self.body

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeOpener:
    def __init__(self, responder):
        self.responder = responder
        self.requests = []

    def open(self, request, timeout=5):
        self.requests.append(request)
        return self.responder(request, timeout)


def json_response(value, request, *, headers=None, status=200):
    merged = {"Content-Type": "application/json; charset=utf-8"}
    if headers:
        merged.update(headers)
    return FakeResponse(json.dumps(value), status=status, headers=merged, url=request.full_url)


class NoBBTClient(zl.ZoteroClient):
    def citation_keys(self, item_keys):
        return {}

    def collection_index(self):
        return {}


class ZoteroLocalTests(unittest.TestCase):
    def test_local_api_unavailable_connection_failure(self):
        def responder(request, timeout):
            raise urllib.error.URLError(ConnectionRefusedError("refused"))
        client = zl.ZoteroClient(opener=FakeOpener(responder))
        with self.assertRaises(zl.ConnectionFailure):
            client.server_info()

    def test_diagnostics_distinguish_403_disabled_api(self):
        def responder(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, io.BytesIO(b"disabled"))
        client = zl.ZoteroClient(opener=FakeOpener(responder))
        with mock.patch.object(api_module, "_detect_zotero_installation", return_value={"status": "not_detected", "paths": [], "process_detected": False}):
            result = zl.diagnose(client)
        self.assertEqual(result["local_api"]["status"], "disabled_or_forbidden")
        self.assertEqual(result["local_api"]["diagnosis"], "local_api_disabled_or_forbidden")
        self.assertTrue(result["read_only"])

    def test_search_result_parsing_and_metadata_normalization(self):
        item = {
            "key": "ABCD2345",
            "meta": {"parsedDate": "2021"},
            "data": {
                "key": "ABCD2345", "itemType": "journalArticle", "title": "A Local Search Paper",
                "creators": [{"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"}],
                "date": "2021-05-01", "DOI": "https://doi.org/10.1234/Example.1",
                "publicationTitle": "Journal of Tests", "url": "https://example.invalid/paper",
                "tags": [{"tag": "methods"}], "collections": [],
            },
        }
        def responder(request, timeout):
            if "/users/0/items/top?" in request.full_url:
                return json_response([item], request, headers={"Total-Results": "1"})
            raise AssertionError(f"Unexpected request {request.full_url}")
        client = NoBBTClient(opener=FakeOpener(responder))
        result = zl.search_items(client, query="Local Search Paper")
        self.assertEqual(result["returned"], 1)
        normalized = result["items"][0]
        self.assertEqual(normalized["item_key"], "ABCD2345")
        self.assertEqual(normalized["title"], "A Local Search Paper")
        self.assertEqual(normalized["authors"], ["Ada Lovelace"])
        self.assertEqual(normalized["year"], "2021")
        self.assertEqual(normalized["doi"], "10.1234/Example.1")
        self.assertEqual(normalized["publication_title"], "Journal of Tests")
        self.assertEqual(normalized["tags"], ["methods"])
        self.assertIsNone(normalized["citation_key"])


    def test_generic_identifier_search_matches_isbn_and_does_not_match_missing_dois(self):
        item_with_isbn = {"key": "ABCD2345", "data": {"itemType": "book", "title": "ISBN book", "ISBN": "978-1-4028-9462-6", "creators": []}}
        item_without_doi = {"key": "BCDE3456", "data": {"itemType": "book", "title": "Other book", "creators": []}}
        def responder(request, timeout):
            if "/users/0/items?" in request.full_url:
                return json_response([], request, headers={"Total-Results": "0"})
            if "/users/0/items/top?" in request.full_url or request.full_url.endswith("/users/0/items/top"):
                return json_response([item_with_isbn, item_without_doi], request, headers={"Total-Results": "2"})
            raise AssertionError(f"Unexpected request {request.full_url}")
        client = NoBBTClient(opener=FakeOpener(responder))
        result = zl.search_items(client, identifier="9781402894626")
        self.assertEqual([item["item_key"] for item in result["items"]], ["ABCD2345"])
        self.assertEqual(result["identifier_filter"], "9781402894626")
        with self.assertRaises(zl.InputError):
            zl.search_items(client, doi="not-a-doi")


    def test_identifier_search_returns_exact_quicksearch_match_without_library_scan(self):
        item = {"key": "ABCD2345", "data": {
            "itemType": "journalArticle", "title": "Exact DOI Match", "DOI": "10.1234/example",
            "creators": [],
        }}

        def responder(request, timeout):
            parsed = zl.urllib.parse.urlsplit(request.full_url)
            query = zl.urllib.parse.parse_qs(parsed.query)
            self.assertTrue(parsed.path.endswith("/users/0/items/top"))
            self.assertEqual(query.get("q"), ["10.1234/example"])
            self.assertEqual(query.get("qmode"), ["everything"])
            return json_response([item], request, headers={"Total-Results": "1"})

        opener = FakeOpener(responder)
        client = NoBBTClient(opener=opener)
        result = zl.search_items(client, doi="10.1234/example")
        self.assertEqual([row["item_key"] for row in result["items"]], ["ABCD2345"])
        self.assertEqual(len(opener.requests), 1, "an exact quicksearch match must avoid a full-library fallback scan")

    def test_identifier_search_falls_back_to_top_level_only_after_no_exact_match(self):
        nonmatch = {"key": "BCDE3456", "data": {"itemType": "book", "title": "Quicksearch false positive", "creators": []}}
        exact = {"key": "CDEF4567", "data": {"itemType": "book", "title": "Exact ISBN Match", "ISBN": "9781402894626", "creators": []}}
        child = {"key": "DEFG5678", "data": {"itemType": "attachment", "title": "PDF", "ISBN": "9781402894626", "creators": []}}

        def responder(request, timeout):
            parsed = zl.urllib.parse.urlsplit(request.full_url)
            query = zl.urllib.parse.parse_qs(parsed.query)
            self.assertTrue(parsed.path.endswith("/users/0/items/top"), "identifier lookup must never scan child-record endpoints")
            if "q" in query:
                return json_response([nonmatch], request, headers={"Total-Results": "1"})
            return json_response([exact, child], request, headers={"Total-Results": "2"})

        opener = FakeOpener(responder)
        client = NoBBTClient(opener=opener)
        result = zl.search_items(client, identifier="9781402894626")
        self.assertEqual([row["item_key"] for row in result["items"]], ["CDEF4567"])
        self.assertEqual(len(opener.requests), 2)
        fallback_query = zl.urllib.parse.parse_qs(zl.urllib.parse.urlsplit(opener.requests[1].full_url).query)
        self.assertNotIn("q", fallback_query)
        self.assertNotIn("qmode", fallback_query)

    def test_explicit_everything_search_keeps_child_records_available(self):
        attachment = {"key": "ABCD2345", "data": {"itemType": "attachment", "title": "Matched PDF", "creators": []}}

        def responder(request, timeout):
            parsed = zl.urllib.parse.urlsplit(request.full_url)
            query = zl.urllib.parse.parse_qs(parsed.query)
            self.assertTrue(parsed.path.endswith("/users/0/items"))
            self.assertNotIn("/items/top", parsed.path)
            self.assertEqual(query.get("qmode"), ["everything"])
            return json_response([attachment], request, headers={"Total-Results": "1"})

        client = NoBBTClient(opener=FakeOpener(responder))
        result = zl.search_items(client, query="Matched PDF", qmode="everything")
        self.assertEqual(result["items"][0]["item_type"], "attachment")

    def test_year_filter_scans_top_level_items_only(self):
        item = {"key": "ABCD2345", "meta": {"parsedDate": "2020"},
                "data": {"itemType": "book", "title": "Year Match", "date": "2020", "creators": []}}

        def responder(request, timeout):
            parsed = zl.urllib.parse.urlsplit(request.full_url)
            self.assertTrue(parsed.path.endswith("/users/0/items/top"))
            self.assertNotIn("/items?", parsed.path)
            return json_response([item], request, headers={"Total-Results": "1"})

        client = NoBBTClient(opener=FakeOpener(responder))
        result = zl.search_items(client, year="2020")
        self.assertEqual([row["item_key"] for row in result["items"]], ["ABCD2345"])
        self.assertEqual(len(client.opener.requests), 1)

    def test_list_items_metadata_query_uses_top_level_endpoint(self):
        item = {"key": "ABCD2345", "data": {"itemType": "book", "title": "List Items Match", "creators": []}}

        def responder(request, timeout):
            parsed = zl.urllib.parse.urlsplit(request.full_url)
            self.assertTrue(parsed.path.endswith("/users/0/items/top"))
            return json_response([item], request, headers={"Total-Results": "1"})

        client = NoBBTClient(opener=FakeOpener(responder))
        args = zl.argparse.Namespace(command="list-items", query="List Items Match", qmode="titleCreatorYear",
                                     item_type=None, tag=[], collection_key=None, year=None,
                                     all_records=False, limit=25, start=0)
        result, warnings = zl.run_command(args, client)
        self.assertEqual(result["returned"], 1)
        self.assertEqual(len(client.opener.requests), 1)

    def test_normalization_parses_extra_citation_key_without_confusing_item_key(self):
        item = {"key": "ABCD2345", "data": {"itemType": "book", "title": "Book", "extra": "Citation Key: verifiedKey2020", "creators": []}}
        normalized = zl.normalize_item(item)
        self.assertEqual(normalized["item_key"], "ABCD2345")
        self.assertEqual(normalized["citation_key"], "verifiedKey2020")
        self.assertEqual(normalized["citation_key_source"], "extra-field")

    def test_fetch_all_follows_same_host_pagination(self):
        first = [{"key": "ABCD2345", "data": {"itemType": "book", "title": "One"}},
                 {"key": "BCDE3456", "data": {"itemType": "book", "title": "Two"}}]
        second = [{"key": "CDEF4567", "data": {"itemType": "book", "title": "Three"}}]
        def responder(request, timeout):
            if "start=0" in request.full_url:
                return json_response(first, request, headers={"Total-Results": "3", "Link": '<http://localhost:23119/api/users/0/items?limit=2&start=2>; rel="next"'})
            if "start=2" in request.full_url:
                return json_response(second, request, headers={"Total-Results": "3"})
            raise AssertionError(f"Unexpected URL {request.full_url}")
        opener = FakeOpener(responder)
        client = zl.ZoteroClient(opener=opener)
        records = client.fetch_all("users/0/items", page_size=2)
        self.assertEqual(len(records), 3)
        self.assertEqual(len(opener.requests), 2)

    def test_fetch_all_uses_unpaginated_local_api_by_default(self):
        records = [
            {"key": "ABCD2345", "data": {"itemType": "book", "title": "One"}},
            {"key": "BCDE3456", "data": {"itemType": "book", "title": "Two"}},
            {"key": "CDEF4567", "data": {"itemType": "book", "title": "Three"}},
        ]

        def responder(request, timeout):
            query = zl.urllib.parse.parse_qs(zl.urllib.parse.urlsplit(request.full_url).query)
            self.assertNotIn("limit", query)
            self.assertNotIn("start", query)
            return json_response(records, request)

        opener = FakeOpener(responder)
        client = zl.ZoteroClient(opener=opener)
        result = client.fetch_all("users/0/items/top")
        self.assertEqual([item["key"] for item in result], ["ABCD2345", "BCDE3456", "CDEF4567"])
        self.assertEqual(len(opener.requests), 1)

    def test_fetch_all_recovers_if_unpaginated_response_is_partial(self):
        first = [{"key": "ABCD2345", "data": {"itemType": "book", "title": "One"}}]
        remainder = [
            {"key": "BCDE3456", "data": {"itemType": "book", "title": "Two"}},
            {"key": "CDEF4567", "data": {"itemType": "book", "title": "Three"}},
        ]

        def responder(request, timeout):
            query = zl.urllib.parse.parse_qs(zl.urllib.parse.urlsplit(request.full_url).query)
            if "start" not in query and "limit" not in query:
                return json_response(first, request, headers={"Total-Results": "3"})
            self.assertEqual(query.get("start"), ["1"])
            self.assertEqual(query.get("limit"), ["100"])
            return json_response(remainder, request, headers={"Total-Results": "3"})

        opener = FakeOpener(responder)
        client = zl.ZoteroClient(opener=opener)
        result = client.fetch_all("users/0/items/top", params={"itemType": "book"})
        self.assertEqual(len(result), 3)
        self.assertEqual(len(opener.requests), 2)
        self.assertIn("itemType=book", opener.requests[0].full_url)

    def test_fetch_all_max_items_uses_bounded_request(self):
        records = [
            {"key": "ABCD2345", "data": {"itemType": "book", "title": "One"}},
            {"key": "BCDE3456", "data": {"itemType": "book", "title": "Two"}},
            {"key": "CDEF4567", "data": {"itemType": "book", "title": "Three"}},
        ]

        def responder(request, timeout):
            query = zl.urllib.parse.parse_qs(zl.urllib.parse.urlsplit(request.full_url).query)
            self.assertEqual(query.get("limit"), ["3"])
            self.assertEqual(query.get("start"), ["0"])
            return json_response(records, request, headers={"Total-Results": "10"})

        opener = FakeOpener(responder)
        client = zl.ZoteroClient(opener=opener)
        result = client.fetch_all("users/0/items/top", max_items=3)
        self.assertEqual(len(result), 3)
        self.assertEqual(len(opener.requests), 1)

    def test_fetch_all_rejects_external_pagination_link(self):
        def responder(request, timeout):
            return json_response([{"key": "ABCD2345", "data": {"itemType": "book", "title": "One"}}], request,
                                 headers={"Total-Results": "2", "Link": '<https://example.com/api/users/0/items?start=1>; rel="next"'})
        client = zl.ZoteroClient(opener=FakeOpener(responder))
        with self.assertRaises(zl.SafetyError):
            client.fetch_all("users/0/items")

    def test_search_all_records_uses_unpaginated_path(self):
        item = {"key": "ABCD2345", "data": {"itemType": "book", "title": "Local full scan", "creators": []}}

        def responder(request, timeout):
            query = zl.urllib.parse.parse_qs(zl.urllib.parse.urlsplit(request.full_url).query)
            self.assertEqual(query.get("q"), ["Local full scan"])
            self.assertNotIn("limit", query)
            self.assertNotIn("start", query)
            return json_response([item], request, headers={"Total-Results": "1"})

        opener = FakeOpener(responder)
        client = NoBBTClient(opener=opener)
        result = zl.search_items(client, query="Local full scan", all_records=True)
        self.assertEqual(result["returned"], 1)
        self.assertTrue(result["complete_scan"])
        self.assertEqual(len(opener.requests), 1)

    def test_external_hosts_and_wrong_ports_are_blocked(self):
        with self.assertRaises(zl.SafetyError):
            zl.ZoteroClient(base_url="https://api.zotero.org/api/")
        with self.assertRaises(zl.SafetyError):
            zl.ZoteroClient(base_url="http://example.com:23119/api/")
        with self.assertRaises(zl.SafetyError):
            zl.ZoteroClient(base_url="http://localhost:8080/api/")
        with self.assertRaises(zl.SafetyError):
            zl.validate_local_url("http://localhost:23119/api/../better-bibtex/json-rpc")

    def test_invalid_and_missing_item_keys(self):
        with self.assertRaises(zl.InputError):
            zl.validate_item_key("Smith2020")
        def responder(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO(b"missing"))
        client = zl.ZoteroClient(opener=FakeOpener(responder))
        with self.assertRaises(zl.NoMatchError):
            client.get_item_raw("ABCD2345")

    def test_get_items_raw_batches_at_50_and_preserves_requested_order(self):
        alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"

        def make_key(number):
            chars = []
            for _ in range(8):
                number, remainder = divmod(number, len(alphabet))
                chars.append(alphabet[remainder])
            return "".join(reversed(chars))

        keys = [make_key(number) for number in range(1, 52)]
        by_key = {
            key: {"key": key, "data": {"itemType": "book", "title": f"Book {index}"}}
            for index, key in enumerate(keys)
        }

        def responder(request, timeout):
            parsed = zl.urllib.parse.urlsplit(request.full_url)
            self.assertEqual(parsed.path, "/api/users/0/items")
            query = zl.urllib.parse.parse_qs(parsed.query)
            batch = query["itemKey"][0].split(",")
            self.assertLessEqual(len(batch), 50)
            # Deliberately return reverse order to ensure the client restores request order.
            return json_response([by_key[key] for key in reversed(batch)], request)

        opener = FakeOpener(responder)
        client = zl.ZoteroClient(opener=opener)
        result = client.get_items_raw(keys)

        self.assertEqual([item["key"] for item in result], keys)
        self.assertEqual(len(opener.requests), 2)
        requested_batches = [
            zl.urllib.parse.parse_qs(zl.urllib.parse.urlsplit(req.full_url).query)["itemKey"][0].split(",")
            for req in opener.requests
        ]
        self.assertEqual([len(batch) for batch in requested_batches], [50, 1])

    def test_get_items_raw_deduplicates_requests_but_preserves_duplicate_order(self):
        keys = ["ABCD2345", "BCDE3456", "ABCD2345"]

        def responder(request, timeout):
            query = zl.urllib.parse.parse_qs(zl.urllib.parse.urlsplit(request.full_url).query)
            requested = query["itemKey"][0].split(",")
            self.assertEqual(requested, ["ABCD2345", "BCDE3456"])
            records = [
                {"key": key, "data": {"itemType": "book", "title": key}}
                for key in reversed(requested)
            ]
            return json_response(records, request)

        opener = FakeOpener(responder)
        result = zl.ZoteroClient(opener=opener).get_items_raw(keys)
        self.assertEqual([item["key"] for item in result], keys)
        self.assertEqual(len(opener.requests), 1)

    def test_get_items_raw_reports_all_missing_keys(self):
        def responder(request, timeout):
            query = zl.urllib.parse.parse_qs(zl.urllib.parse.urlsplit(request.full_url).query)
            requested = query["itemKey"][0].split(",")
            present = {"ABCD2345", "CDEF4567"}
            records = [
                {"key": key, "data": {"itemType": "book", "title": key}}
                for key in requested if key in present
            ]
            return json_response(records, request)

        client = zl.ZoteroClient(opener=FakeOpener(responder))
        with self.assertRaises(zl.NoMatchError) as raised:
            client.get_items_raw(["ABCD2345", "BCDE3456", "CDEF4567"])
        self.assertEqual(raised.exception.details["missing_item_keys"], ["BCDE3456"])
        self.assertIn("BCDE3456", str(raised.exception))

    def test_get_items_raw_validates_all_keys_before_network_access(self):
        opener = FakeOpener(lambda request, timeout: (_ for _ in ()).throw(AssertionError("network must not be called")))
        client = zl.ZoteroClient(opener=opener)
        with self.assertRaises(zl.InputError):
            client.get_items_raw(["ABCD2345", "Smith2020"])
        self.assertEqual(opener.requests, [])

    def test_collection_export_selection_uses_top_level_items_route(self):
        item = {"key": "ABCD2345", "data": {"itemType": "book", "title": "Collection Book", "creators": []}}

        def responder(request, timeout):
            parsed = zl.urllib.parse.urlsplit(request.full_url)
            self.assertTrue(parsed.path.endswith("/users/0/collections/BCDE3456/items/top"))
            return json_response([item], request, headers={"Total-Results": "1"})

        client = NoBBTClient(opener=FakeOpener(responder))
        result = zl.get_export_selection(client, collection_key="BCDE3456")
        self.assertEqual([row["key"] for row in result], ["ABCD2345"])
        self.assertEqual(len(client.opener.requests), 1)

    def test_export_selection_uses_batched_item_key_request(self):
        records = {
            "ABCD2345": {"key": "ABCD2345", "data": {"itemType": "book", "title": "First"}},
            "BCDE3456": {"key": "BCDE3456", "data": {"itemType": "journalArticle", "title": "Second"}},
        }

        def responder(request, timeout):
            query = zl.urllib.parse.parse_qs(zl.urllib.parse.urlsplit(request.full_url).query)
            self.assertEqual(query["itemKey"][0], "ABCD2345,BCDE3456")
            return json_response([records["BCDE3456"], records["ABCD2345"]], request)

        opener = FakeOpener(responder)
        client = zl.ZoteroClient(opener=opener)
        selected = zl.get_export_selection(client, item_keys=["ABCD2345", "BCDE3456"])
        self.assertEqual([item["key"] for item in selected], ["ABCD2345", "BCDE3456"])
        self.assertEqual(len(opener.requests), 1)

    def test_malformed_json_is_reported(self):
        def responder(request, timeout):
            return FakeResponse("not json", headers={"Content-Type": "application/json"}, url=request.full_url)
        client = zl.ZoteroClient(opener=FakeOpener(responder))
        with self.assertRaises(zl.MalformedResponse):
            client.get_json("users/0/items")

    def test_missing_fulltext_is_reported_without_pdf_download(self):
        class FulltextClient(NoBBTClient):
            def get_item_raw(self, key):
                return {"key": key, "data": {"itemType": "journalArticle", "title": "Paper"}}
            def get_children_raw(self, key):
                return [{"key": "BCDE3456", "data": {"itemType": "attachment", "filename": "paper.pdf", "contentType": "application/pdf", "parentItem": key}}]
            def get_json(self, path, params=None):
                if path.endswith("/fulltext"):
                    raise zl.HTTPFailure(404, "http://localhost:23119/api/" + path, "no indexed text")
                return super().get_json(path, params)
        result, _ = zl.run_command(type("Args", (), {"command": "fulltext", "item_key": "ABCD2345"})(), FulltextClient(opener=FakeOpener(lambda r, t: None)))
        self.assertEqual(result["attachments"][0]["status"], "attachment_exists_but_no_indexed_text")
        self.assertIsNone(result["attachments"][0]["content"])

    def test_read_only_write_guards_reject_unconfirmed_or_unsupported_routes(self):
        opener = FakeOpener(lambda request, timeout: (_ for _ in ()).throw(AssertionError("network must not be called")))
        client = zl.ZoteroClient(opener=opener)
        with self.assertRaises(zl.SafetyError):
            client.write_json("users/0/items", [], confirmed=False)
        with self.assertRaises(zl.SafetyError):
            client.write_json("users/0/items/ABCD2345", {"title": "changed"}, confirmed=True)
        with self.assertRaises(zl.SafetyError):
            client.write_json("users/0/items", {}, confirmed=True)
        self.assertEqual(opener.requests, [])

    def test_create_items_requires_explicit_confirmation(self):
        client = zl.ZoteroClient(opener=FakeOpener(lambda request, timeout: None))
        with self.assertRaises(zl.SafetyError):
            client.create_items([{"itemType": "book", "title": "No write"}], confirmed=False)

    def test_bibtex_parser_handles_nested_braces_and_multiple_authors(self):
        source = '''@article{key2020,\n title = {A {Nested} Title},\n author = {Lovelace, Ada and Turing, Alan},\n editor = {Hopper, Grace},\n year = {2020},\n doi = {10.1234/test}\n}\n'''
        entries = zl.parse_bibtex_entries(source)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["key"], "key2020")
        self.assertEqual(entries[0]["fields"]["title"], "A {Nested} Title")
        item, warnings = zl._make_item_from_bib(entries[0])
        self.assertEqual(item["date"], "2020")
        self.assertEqual(item["DOI"], "10.1234/test")
        self.assertEqual(len(item["creators"]), 3)
        self.assertEqual(item["creators"][0]["lastName"], "Lovelace")
        self.assertEqual(item["creators"][2]["creatorType"], "editor")
        self.assertEqual(item["creators"][2]["lastName"], "Hopper")

    def test_ris_parser_and_normalization(self):
        source = "TY  - JOUR\nTI  - RIS Example\nAU  - Smith, Jane\nPY  - 2022\nDO  - 10.1234/ris\nER  -\n"
        entries = zl._parse_ris_records(source)
        item, warnings = zl._make_item_from_ris(entries[0], 1)
        self.assertEqual(item["itemType"], "journalArticle")
        self.assertEqual(item["title"], "RIS Example")
        self.assertEqual(item["creators"][0]["lastName"], "Smith")
        self.assertEqual(item["date"], "2022")
        self.assertFalse(warnings)

    def test_duplicate_detection_prefers_doi_and_title_year_author(self):
        existing = [{"key": "ABCD2345", "data": {"itemType": "journalArticle", "title": "Same", "date": "2020", "DOI": "10.1234/dup", "creators": [{"creatorType": "author", "lastName": "Smith"}]}}]
        by_doi = {"itemType": "journalArticle", "title": "Different title", "date": "2023", "DOI": "https://doi.org/10.1234/dup", "creators": []}
        by_composite = {"itemType": "journalArticle", "title": "Same", "date": "2020", "creators": [{"creatorType": "author", "lastName": "Smith"}]}
        self.assertEqual(zl._item_key(zl.find_duplicate(by_doi, existing)), "ABCD2345")
        self.assertEqual(zl._item_key(zl.find_duplicate(by_composite, existing)), "ABCD2345")

    def test_bibtex_merge_adds_without_overwriting_and_reports_conflict(self):
        existing = "% manuscript bibliography\n@article{old, title={Old}}\n"
        incoming = "@article{new, title={New}}\n"
        merged = zl.merge_bibtex(existing, incoming)
        self.assertIn("% manuscript bibliography", merged["content"])
        self.assertIn("@article{old, title={Old}}", merged["content"])
        self.assertIn("@article{new, title={New}}", merged["content"])
        conflict = zl.merge_bibtex("@article{same, title={Original}}\n", "@article{same, title={Changed}}\n")
        self.assertTrue(conflict["conflicts"])
        self.assertEqual(conflict["content"], "@article{same, title={Original}}\n")
        replaced = zl.merge_bibtex("@article{same, title={Original}}\n", "@article{same, title={Changed}}\n", overwrite_existing=True)
        self.assertIn("title={Changed}", replaced["content"])
        duplicate_incoming = zl.merge_bibtex("", "@article{dup, title={One}}\n@article{dup, title={Two}}\n")
        self.assertTrue(duplicate_incoming["conflicts"])
        self.assertEqual(duplicate_incoming["content"], "")
        crlf_existing = "% keep\r\n@article{old, title={Old}}\r\n"
        crlf_merged = zl.merge_bibtex(crlf_existing, "@article{new, title={New}}\n")
        self.assertTrue(crlf_merged["content"].startswith("% keep\r\n"))
        self.assertIn("@article{new, title={New}}\r\n", crlf_merged["content"])
        existing_duplicate = zl.merge_bibtex("@article{dup, title={One}}\n@article{dup, title={Old copy}}\n", "@article{dup, title={One}}\n")
        self.assertTrue(existing_duplicate["conflicts"])

    def test_bibtex_export_uses_verified_bbt_keys_when_available(self):
        class BBTClient(NoBBTClient):
            def citation_keys(self, item_keys):
                return {key: "StableKey2020" for key in item_keys}
            def bbt_export(self, citekeys, translator="Better BibTeX"):
                self.exported_keys = list(citekeys)
                return "@article{StableKey2020, title={A Paper}}"
        client = BBTClient(opener=FakeOpener(lambda request, timeout: None))
        content, meta = zl.export_records(client, [{"key": "ABCD2345", "data": {"itemType": "journalArticle", "title": "A Paper"}}], "bibtex")
        self.assertIn("StableKey2020", content)
        self.assertEqual(meta["citation_key_mode"], "verified Better BibTeX keys")

    def test_standard_bibtex_export_labels_generated_keys(self):
        def responder(request, timeout):
            return FakeResponse("@article{GeneratedKey2020, title={Paper}}", headers={"Content-Type": "application/x-bibtex"}, url=request.full_url)
        client = NoBBTClient(opener=FakeOpener(responder))
        content, meta = zl.export_records(client, [{"key": "ABCD2345", "data": {"itemType": "journalArticle", "title": "Paper"}}], "bibtex", allow_generated_keys=True)
        self.assertIn("GeneratedKey2020", content)
        self.assertEqual(meta["citation_key_mode"], "Zotero-generated export keys (not verified stable)")
        self.assertTrue(meta["warnings"])

    def test_json_envelope_is_predictable(self):
        envelope = zl._parse_output_json({"count": 1}, command="search", warnings=["note"])
        self.assertEqual(set(envelope), {"ok", "command", "data", "warnings"})
        self.assertTrue(envelope["ok"])
        self.assertEqual(envelope["command"], "search")
        self.assertEqual(json.loads(json.dumps(envelope))["data"]["count"], 1)


    def test_version_guarded_item_create_uses_only_local_write_routes(self):
        def responder(request, timeout):
            path = request.full_url.split("?", 1)[0]
            if request.method == "GET" and path == "http://localhost:23119/api/":
                return json_response({}, request, headers={"Zotero-Server-ID": "local-server", "Zotero-API-Version": "3"})
            if request.method == "GET" and path == "http://localhost:23119/api/users/0/items":
                return json_response([], request, headers={"Last-Modified-Version": "42", "Total-Results": "0"})
            if request.method == "POST" and path == "http://localhost:23119/api/local/authorize":
                self.assertEqual(request.headers.get("Zotero-server-id"), "local-server")
                return json_response({"key": "local-only-key", "remember": False}, request)
            if request.method == "POST" and path == "http://localhost:23119/api/users/0/items":
                self.assertEqual(request.headers.get("Zotero-server-id"), "local-server")
                self.assertEqual(request.headers.get("Zotero-api-key"), "local-only-key")
                self.assertEqual(request.headers.get("If-unmodified-since-version"), "42")
                payload = json.loads(request.data.decode("utf-8"))
                self.assertEqual(payload[0]["title"], "Test book")
                return json_response({"successful": {"0": {"key": "ABCD2345"}}, "failed": {}}, request)
            raise AssertionError(f"Unexpected request {request.method} {request.full_url}")
        opener = FakeOpener(responder)
        client = zl.ZoteroClient(opener=opener)
        result = client.create_items([{"itemType": "book", "title": "Test book"}], confirmed=True)
        self.assertIn("0", result["successful"])
        self.assertFalse(result["failed"])
        self.assertTrue(all("localhost:23119" in request.full_url for request in opener.requests))

    def test_denied_local_write_authorization_stops_before_item_creation(self):
        def responder(request, timeout):
            path = request.full_url.split("?", 1)[0]
            if request.method == "GET" and path == "http://localhost:23119/api/":
                return json_response({}, request, headers={"Zotero-Server-ID": "local-server"})
            if request.method == "GET" and path == "http://localhost:23119/api/users/0/items":
                return json_response([], request, headers={"Last-Modified-Version": "7"})
            if request.method == "POST" and path == "http://localhost:23119/api/local/authorize":
                raise urllib.error.HTTPError(request.full_url, 403, "Denied", {}, io.BytesIO(b'{"denied": true}'))
            if request.method == "POST" and path == "http://localhost:23119/api/users/0/items":
                self.fail("Item creation must not happen after denied authorization")
            raise AssertionError(f"Unexpected request {request.method} {request.full_url}")
        client = zl.ZoteroClient(opener=FakeOpener(responder))
        with self.assertRaises(zl.SafetyError):
            client.create_items([{"itemType": "book", "title": "No"}], confirmed=True)

    def test_write_is_blocked_if_library_version_header_is_missing(self):
        def responder(request, timeout):
            path = request.full_url.split("?", 1)[0]
            if path == "http://localhost:23119/api/":
                return json_response({}, request, headers={"Zotero-Server-ID": "local-server"})
            if path == "http://localhost:23119/api/users/0/items":
                return json_response([], request)
            raise AssertionError(f"Unexpected request {request.full_url}")
        client = zl.ZoteroClient(opener=FakeOpener(responder))
        with self.assertRaisesRegex(zl.ZoteroError, "Last-Modified-Version"):
            client.create_items([{"itemType": "book", "title": "No"}], confirmed=True)


    def test_multi_batch_import_reports_partial_success_if_later_authorization_is_denied(self):
        authorize_calls = 0
        def responder(request, timeout):
            nonlocal authorize_calls
            path = request.full_url.split("?", 1)[0]
            if request.method == "GET" and path == "http://localhost:23119/api/":
                return json_response({}, request, headers={"Zotero-Server-ID": "local-server"})
            if request.method == "GET" and path == "http://localhost:23119/api/users/0/items":
                return json_response([], request, headers={"Last-Modified-Version": "42"})
            if request.method == "POST" and path == "http://localhost:23119/api/local/authorize":
                authorize_calls += 1
                if authorize_calls == 1:
                    return json_response({"key": "batch-one-key"}, request)
                raise urllib.error.HTTPError(request.full_url, 403, "Denied", {}, io.BytesIO(b'{"denied": true}'))
            if request.method == "POST" and path == "http://localhost:23119/api/users/0/items":
                payload = json.loads(request.data.decode("utf-8"))
                self.assertEqual(len(payload), 50)
                return json_response({"successful": {str(i): {"key": f"KEY{i:05d}"} for i in range(50)}, "failed": {}}, request)
            raise AssertionError(f"Unexpected request {request.method} {request.full_url}")
        client = zl.ZoteroClient(opener=FakeOpener(responder))
        records = [{"itemType": "book", "title": f"Book {i}"} for i in range(51)]
        result = client.create_items(records, confirmed=True)
        summary = zl._item_creation_result_summary(result)
        self.assertEqual(summary["success_count"], 50)
        self.assertEqual(summary["failed_count"], 1)
        self.assertEqual(result["failed"]["batch_1"]["unattempted_records"], 1)

    def test_import_dry_run_does_not_call_write(self):
        class ImportDryClient(NoBBTClient):
            def get_json(self, path, params=None):
                if path == "users/0/collections/ABCD2345":
                    return {"key": "ABCD2345", "data": {"key": "ABCD2345", "name": "Reviewed collection"}}, FakeResponse("{}")
                raise AssertionError(f"Unexpected GET {path}")
            def fetch_all(self, path, **kwargs):
                if path == "users/0/items/top":
                    return []
                raise AssertionError(f"Unexpected list {path}")
            def create_items(self, records, *, confirmed):
                raise AssertionError("Dry run must not write")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "incoming.bib"
            path.write_text("@book{sourceKey, title={Dry run book}, author={Smith, Jane}, year={2020}}", encoding="utf-8")
            args = type("Args", (), {"command": "import-records", "file": str(path), "format": None,
                                      "collection_key": "ABCD2345", "library_root": False, "confirm": False})()
            result, warnings = zl.run_command(args, ImportDryClient(opener=FakeOpener(lambda r, t: None)))
        self.assertTrue(result["dry_run"])
        self.assertFalse(result["written"])
        self.assertEqual(result["destination"]["key"], "ABCD2345")
        self.assertEqual(result["records_to_create"][0]["title"], "Dry run book")

    def test_citation_insertion_preview_and_commit_replace_one_placeholder(self):
        raw_item = {"key": "ABCD2345", "data": {"itemType": "journalArticle", "title": "Verified paper", "DOI": "10.1234/paper", "creators": [{"creatorType": "author", "lastName": "Smith"}]}}
        class CitationClient(NoBBTClient):
            def get_item_raw(self, key):
                return raw_item
            def citation_keys(self, item_keys):
                return {"ABCD2345": "Smith2020"}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "paper.tex"
            original = "Text before [[CITE:method]] and after.\n"
            path.write_text(original, encoding="utf-8")
            client = CitationClient(opener=FakeOpener(lambda r, t: None))
            preview_args = type("Args", (), {"command": "insert-citation", "file": str(path), "placeholder": "[[CITE:method]]",
                                              "item_key": "ABCD2345", "doi": None, "identifier": None, "title": None, "author": None, "style": "latex",
                                              "write": False, "allow_generated_key": False, "bib_file": None})()
            preview, _ = zl.run_command(preview_args, client)
            self.assertFalse(preview["written"])
            self.assertEqual(path.read_text(encoding="utf-8"), original)
            preview_args.write = True
            written, _ = zl.run_command(preview_args, client)
            self.assertTrue(written["written"])
            self.assertEqual(path.read_text(encoding="utf-8"), "Text before \\cite{Smith2020} and after.\n")


    def test_citation_insertion_can_require_key_in_associated_bib_file(self):
        raw_item = {"key": "ABCD2345", "data": {"itemType": "journalArticle", "title": "Verified paper", "creators": []}}
        class CitationClient(NoBBTClient):
            def get_item_raw(self, key):
                return raw_item
            def citation_keys(self, item_keys):
                return {"ABCD2345": "Smith2020"}
        with tempfile.TemporaryDirectory() as temp:
            manuscript = Path(temp) / "paper.tex"
            bib_file = Path(temp) / "references.bib"
            manuscript.write_text("Before [[CITE:x]] after", encoding="utf-8")
            bib_file.write_text("@article{OtherKey, title={Other}}\n", encoding="utf-8")
            args = type("Args", (), {"command": "insert-citation", "file": str(manuscript), "placeholder": "[[CITE:x]]",
                                      "item_key": "ABCD2345", "doi": None, "identifier": None, "title": None, "author": None, "style": "latex",
                                      "write": True, "allow_generated_key": False, "bib_file": str(bib_file)})()
            with self.assertRaises(zl.NoMatchError):
                zl.run_command(args, CitationClient(opener=FakeOpener(lambda r, t: None)))
            self.assertEqual(manuscript.read_text(encoding="utf-8"), "Before [[CITE:x]] after")

    def test_citation_insertion_refuses_duplicate_placeholders(self):
        raw_item = {"key": "ABCD2345", "data": {"itemType": "journalArticle", "title": "Verified paper", "creators": []}}
        class CitationClient(NoBBTClient):
            def get_item_raw(self, key):
                return raw_item
            def citation_keys(self, item_keys):
                return {"ABCD2345": "Smith2020"}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "paper.md"
            path.write_text("[[CITE:x]] and [[CITE:x]]", encoding="utf-8")
            args = type("Args", (), {"command": "insert-citation", "file": str(path), "placeholder": "[[CITE:x]]",
                                      "item_key": "ABCD2345", "doi": None, "identifier": None, "title": None, "author": None, "style": "markdown",
                                      "write": True, "allow_generated_key": False, "bib_file": None})()
            with self.assertRaises(zl.WriteConflictError):
                zl.run_command(args, CitationClient(opener=FakeOpener(lambda r, t: None)))
            self.assertEqual(path.read_text(encoding="utf-8"), "[[CITE:x]] and [[CITE:x]]")

    def test_cli_json_mode_emits_envelope_for_unavailable_api(self):
        def responder(request, timeout):
            raise urllib.error.URLError(ConnectionRefusedError("refused"))
        client = zl.ZoteroClient(opener=FakeOpener(responder))
        output = io.StringIO()
        with mock.patch.object(cli_module, "ZoteroClient", return_value=client), \
             mock.patch.object(api_module, "_detect_zotero_installation", return_value={"status": "not_detected", "paths": [], "process_detected": False}), \
             mock.patch("sys.stdout", output):
            code = zl.main(["diagnose", "--json"])
        parsed = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["command"], "diagnose")
        self.assertEqual(parsed["data"]["local_api"]["status"], "unavailable")


    def test_redirects_are_blocked_before_following_external_location(self):
        def responder(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 302, "Found", {"Location": "https://example.com/steal"}, io.BytesIO(b""))
        client = zl.ZoteroClient(opener=FakeOpener(responder))
        with self.assertRaises(zl.SafetyError):
            client.get_raw("users/0/items")

    def test_default_opener_disables_environment_proxies(self):
        client = zl.ZoteroClient()
        handlers = [handler for handler in client.opener.handlers if isinstance(handler, urllib.request.ProxyHandler)]
        self.assertTrue(handlers)
        self.assertEqual(handlers[0].proxies, {})

    def test_author_selection_requires_a_unique_exact_author_match(self):
        first = {"key": "ABCD2345", "data": {"itemType": "journalArticle", "title": "Paper one", "creators": [{"creatorType": "author", "firstName": "Jane", "lastName": "Smith"}]}}
        second = {"key": "BCDE3456", "data": {"itemType": "book", "title": "Book two", "creators": [{"creatorType": "author", "firstName": "Jane", "lastName": "Smith"}]}}
        class AuthorClient(NoBBTClient):
            def fetch_all(self, path, **kwargs):
                return [first]
            def get_item_raw(self, key):
                self.asserted_key = key
                return first
        client = AuthorClient(opener=FakeOpener(lambda r, t: None))
        selected = zl._select_exact_item(client, author="Jane Smith")
        self.assertEqual(selected["key"], "ABCD2345")
        self.assertEqual(client.asserted_key, "ABCD2345")
        class AmbiguousClient(AuthorClient):
            def fetch_all(self, path, **kwargs):
                return [first, second]
        with self.assertRaises(zl.WriteConflictError):
            zl._select_exact_item(AmbiguousClient(opener=FakeOpener(lambda r, t: None)), author="Smith")

    def test_url_normalization_removes_tracking_and_fragment_but_preserves_resource_query(self):
        normalized = zl.normalize_url_for_matching(
            "HTTPS://Example.COM:443/paper?id=42&utm_source=newsletter&fbclid=abc#page=4"
        )
        self.assertEqual(normalized, "https://example.com/paper?id=42")
        self.assertEqual(
            zl.normalize_url_for_matching("https://example.com/paper?id=42"),
            normalized,
        )
        self.assertNotEqual(
            zl.normalize_url_for_matching("https://example.com/paper?id=43"), normalized
        )

    def test_url_normalization_rejects_non_http_and_embedded_credentials(self):
        for value in ("file:///etc/passwd", "javascript:alert(1)", "https://user:pass@example.com/paper"):
            with self.subTest(value=value), self.assertRaises(zl.InputError):
                zl.normalize_url_for_matching(value)

    def test_url_identifier_extraction_finds_doi_and_checksum_valid_isbn(self):
        doi_url = "https://doi.org/10.1234/Example.7"
        isbn_url = "https://books.example/item?isbn=978-1-4028-9462-6"
        self.assertEqual(zl.extract_url_identifiers(doi_url), {"doi": "10.1234/Example.7", "isbn": None})
        self.assertEqual(zl.extract_url_identifiers(isbn_url), {"doi": None, "isbn": "9781402894626"})
        self.assertIsNone(zl.normalize_isbn("9781402894627"))

    def test_check_urls_deduplicates_normalized_urls_before_network_access(self):
        item = {"key": "ABCD2345", "data": {"itemType": "webpage", "title": "Existing page",
                "url": "https://example.com/paper?id=42", "creators": []}}
        def responder(request, timeout):
            parsed = zl.urllib.parse.urlsplit(request.full_url)
            query = zl.urllib.parse.parse_qs(parsed.query)
            self.assertEqual(parsed.hostname, "localhost")
            self.assertEqual(parsed.path, "/api/users/0/items/top")
            self.assertEqual(query.get("q"), ["https://example.com/paper?id=42"])
            return json_response([item], request, headers={"Total-Results": "1"})
        opener = FakeOpener(responder)
        result = zl.screen_urls(NoBBTClient(opener=opener), [
            "https://example.com/paper?id=42&utm_campaign=x#intro",
            "https://EXAMPLE.com:443/paper?id=42",
        ])
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(result["status_counts"], {"possible_match": 1, "duplicate_in_batch": 1})
        self.assertEqual(result["records"][1]["duplicate_of_index"], 1)
        self.assertEqual(result["records"][1]["duplicate_of_status"], "possible_match")

    def test_check_urls_exact_doi_match_short_circuits_without_library_scan(self):
        item = {"key": "ABCD2345", "data": {"itemType": "journalArticle", "title": "Known paper",
                "DOI": "10.1234/example.1", "url": "https://publisher.example/paper", "creators": []}}
        def responder(request, timeout):
            parsed = zl.urllib.parse.urlsplit(request.full_url)
            query = zl.urllib.parse.parse_qs(parsed.query)
            self.assertEqual(query.get("q"), ["10.1234/example.1"])
            self.assertEqual(query.get("qmode"), ["everything"])
            return json_response([item], request, headers={"Total-Results": "1"})
        opener = FakeOpener(responder)
        result = zl.screen_urls(NoBBTClient(opener=opener), ["https://doi.org/10.1234/example.1"])
        self.assertEqual(result["records"][0]["status"], "existing_exact")
        self.assertEqual(result["records"][0]["reason"], "exact_doi")
        self.assertEqual(len(opener.requests), 1)
        self.assertFalse(result["full_library_scan_used"])

    def test_check_urls_isbn_match_is_exact_identifier_match(self):
        item = {"key": "ABCD2345", "data": {"itemType": "book", "title": "Known book",
                "ISBN": "978-1-4028-9462-6", "creators": []}}
        def responder(request, timeout):
            query = zl.urllib.parse.parse_qs(zl.urllib.parse.urlsplit(request.full_url).query)
            self.assertEqual(query.get("q"), ["9781402894626"])
            return json_response([item], request, headers={"Total-Results": "1"})
        result = zl.screen_urls(NoBBTClient(opener=FakeOpener(responder)), [
            "https://books.example/item?isbn=978-1-4028-9462-6"
        ])
        self.assertEqual(result["records"][0]["status"], "existing_exact")
        self.assertEqual(result["records"][0]["matches"][0]["match_type"], "isbn")

    def test_check_urls_checks_isbn_when_doi_is_present_but_not_found(self):
        item = {"key": "ABCD2345", "data": {"itemType": "book", "title": "Book with both identifiers",
                "DOI": "10.9999/another", "ISBN": "978-1-4028-9462-6", "creators": []}}
        def responder(request, timeout):
            query = zl.urllib.parse.parse_qs(zl.urllib.parse.urlsplit(request.full_url).query)
            requested = query.get("q", [None])[0]
            if requested == "10.1234/input":
                return json_response([], request, headers={"Total-Results": "0"})
            if requested == "9781402894626":
                return json_response([item], request, headers={"Total-Results": "1"})
            self.fail(f"Unexpected quicksearch query: {requested}")
        opener = FakeOpener(responder)
        result = zl.screen_urls(NoBBTClient(opener=opener), [
            "https://doi.org/10.1234/input?isbn=9781402894626"
        ])
        self.assertEqual(result["records"][0]["status"], "possible_match")
        self.assertEqual(result["records"][0]["reason"], "multiple_or_conflicting_identifier_matches")
        self.assertEqual(len(opener.requests), 2)

    def test_check_urls_url_only_match_requires_review(self):
        item = {"key": "ABCD2345", "data": {"itemType": "webpage", "title": "Possibly changed page",
                "url": "https://example.com/resource", "creators": []}}
        def responder(request, timeout):
            return json_response([item], request, headers={"Total-Results": "1"})
        result = zl.screen_urls(NoBBTClient(opener=FakeOpener(responder)), ["https://example.com/resource"])
        record = result["records"][0]
        self.assertEqual(record["status"], "possible_match")
        self.assertEqual(record["reason"], "exact_normalized_url")
        self.assertEqual(record["next_action"], "review")

    def test_check_urls_url_match_with_conflicting_doi_is_flagged(self):
        item = {"key": "ABCD2345", "data": {"itemType": "webpage", "title": "Different resource",
                "DOI": "10.1234/other", "url": "https://publisher.example/item?doi=10.1234/input", "creators": []}}
        def responder(request, timeout):
            return json_response([item], request, headers={"Total-Results": "1"})
        result = zl.screen_urls(NoBBTClient(opener=FakeOpener(responder)), [
            "https://publisher.example/item?doi=10.1234/input"
        ])
        self.assertEqual(result["records"][0]["status"], "possible_match")
        self.assertEqual(result["records"][0]["reason"], "url_match_identifier_conflict")

    def test_check_urls_uses_one_fallback_library_scan_for_all_unresolved_urls(self):
        existing = {"key": "ABCD2345", "data": {"itemType": "webpage", "title": "Second page",
                    "url": "https://example.com/second", "creators": []}}
        def responder(request, timeout):
            parsed = zl.urllib.parse.urlsplit(request.full_url)
            query = zl.urllib.parse.parse_qs(parsed.query)
            if "q" in query:
                return json_response([], request, headers={"Total-Results": "0"})
            return json_response([existing], request, headers={"Total-Results": "1"})
        opener = FakeOpener(responder)
        result = zl.screen_urls(NoBBTClient(opener=opener), [
            "https://example.com/first", "https://example.com/second"
        ])
        self.assertEqual(len(opener.requests), 3)
        self.assertTrue(result["full_library_scan_used"])
        self.assertEqual(result["library_records_scanned"], 1)
        self.assertEqual([row["status"] for row in result["records"]], ["no_match", "possible_match"])

    def test_check_urls_deduplicates_different_urls_with_same_doi(self):
        item = {"key": "ABCD2345", "data": {"itemType": "journalArticle", "title": "Known paper",
                "DOI": "10.1234/example", "creators": []}}
        def responder(request, timeout):
            query = zl.urllib.parse.parse_qs(zl.urllib.parse.urlsplit(request.full_url).query)
            self.assertEqual(query.get("q"), ["10.1234/example"])
            return json_response([item], request, headers={"Total-Results": "1"})
        opener = FakeOpener(responder)
        result = zl.screen_urls(NoBBTClient(opener=opener), [
            "https://doi.org/10.1234/example",
            "https://publisher.example/article?doi=10.1234/example",
        ])
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(result["records"][1]["status"], "duplicate_in_batch")
        self.assertEqual(result["records"][1]["duplicate_of_index"], 1)

    def test_check_urls_invalid_inputs_do_not_make_api_requests(self):
        opener = FakeOpener(lambda request, timeout: self.fail("invalid URL must not make API calls"))
        result = zl.screen_urls(NoBBTClient(opener=opener), ["file:///tmp/paper.pdf", "not-a-url"])
        self.assertEqual(len(opener.requests), 0)
        self.assertEqual(result["status_counts"], {"invalid_url": 2})

    def test_read_urls_file_ignores_blank_lines_and_comments(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "urls.txt"
            path.write_text("# comment\n\nhttps://example.com/a\n  https://example.com/b  \n", encoding="utf-8")
            self.assertEqual(zl.read_urls_file(str(path)), ["https://example.com/a", "https://example.com/b"])

    def test_check_urls_cli_json_route(self):
        def responder(request, timeout):
            return json_response([], request, headers={"Total-Results": "0"})
        client = NoBBTClient(opener=FakeOpener(responder))
        output = io.StringIO()
        with mock.patch.object(cli_module, "ZoteroClient", return_value=client), mock.patch("sys.stdout", output):
            code = zl.main(["check-urls", "--url", "https://example.com/new", "--json"])
        parsed = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["command"], "check-urls")
        self.assertEqual(parsed["data"]["records"][0]["status"], "no_match")

    def test_skill_metadata_and_structure_match_codex_user_skill_convention(self):
        # Validate the packaged skill relative to this test file, so the suite
        # also works from a ZIP extracted to a different user's install path.
        root = Path(__file__).resolve().parents[1]
        # The skill may be tested inside a versioned project directory (for
        # example, ~/Projects/agent-zotero/1.1.1). Validate the declared
        # skill name and required layout rather than imposing a filesystem
        # basename on the checkout. Codex discovery location is configured
        # separately when installing under ~/.agents/skills/agent-zotero.
        skill_text = (root / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(skill_text.startswith("---\n"))
        frontmatter = skill_text.split("---\n", 2)[1]
        self.assertRegex(frontmatter, r"(?m)^name: agent-zotero$")
        self.assertRegex(frontmatter, r"(?m)^description: .+")
        self.assertTrue((root / "scripts" / "zotero_local.py").is_file())
        for module_name in ("common", "api", "bibliography", "manuscript", "dedup", "cli"):
            self.assertTrue((root / "scripts" / "zotero_skill" / f"{module_name}.py").is_file())
        self.assertTrue((root / "references" / "api-routes.md").is_file())
        self.assertTrue((root / "references" / "usage.md").is_file())
        self.assertTrue((root / "references" / "troubleshooting.md").is_file())
        # The CLI is invoked as `python3 scripts/zotero_local.py`; its executable
        # bit is not required. Some ZIP extractors (including Python's zipfile)
        # do not restore Unix permission bits. The deployment installer sets
        # executable permissions for users who want to invoke scripts directly.
        cli_script = root / "scripts" / "zotero_local.py"
        self.assertTrue(cli_script.read_text(encoding="utf-8").startswith("#!/usr/bin/env python3"))
        self.assertTrue((root / "tests" / "run_local_tests.sh").is_file())

    def test_import_file_parser_preserves_source_key_as_provenance_not_item_key(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "refs.bib"
            path.write_text("@article{sourceKey, title={Import me}, author={Smith, Jane}, year={2020}, doi={10.1234/import}}", encoding="utf-8")
            records, warnings = zl.parse_input_records(path, None)
        self.assertEqual(len(records), 1)
        self.assertNotIn("key", records[0])
        self.assertIn("Imported BibTeX key: sourceKey", records[0]["extra"])
        self.assertEqual(records[0]["DOI"], "10.1234/import")


if __name__ == "__main__":
    unittest.main()

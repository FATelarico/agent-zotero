import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

spec = importlib.util.spec_from_file_location("zotero_create_from_plan", SCRIPTS / "zotero_create_from_plan.py")
writer = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(writer)

COLLECTION_KEY = "ABCD2345"
URL = "https://publisher.example/paper"
TITLE = "A Test Paper"
TEMPLATE = {
    "itemType": "journalArticle", "title": "",
    "creators": [{"creatorType": "author", "firstName": "", "lastName": ""}],
    "date": "", "DOI": "", "url": "", "publicationTitle": "",
    "volume": "", "issue": "", "pages": "", "collections": [], "tags": [], "relations": {},
}
CREATOR_TYPES = [{"creatorType": "author"}, {"creatorType": "editor"}]

def provenance(source_url=URL, status="verified"):
    return {"source_url": source_url, "source_type": "publisher",
            "verification_status": status, "evidence": "Synthetic test evidence from the source page."}

def make_plan_item(index=0, *, title=TITLE, doi="10.5555/example.1", url=URL,
                   destination_key=COLLECTION_KEY, action="ready_to_create"):
    payload = {
        "itemType": "journalArticle", "title": title,
        "creators": [{"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"}],
        "date": "2024-02-03", "DOI": doi, "url": url,
        "publicationTitle": "Journal of Tests",
        "collections": [destination_key] if destination_key else [],
    }
    fp = {
        "title": provenance(), "item_type": provenance(), "authors": provenance(),
        "date": provenance(), "doi": provenance(), "url": provenance(),
        "publication_title": provenance(),
    }
    return {
        "input_index": index, "input_url": URL, "title": title, "item_type": "journalArticle",
        "metadata_status": "ready" if action == "ready_to_create" else "needs_review",
        "duplicate_status": "no_match" if action == "ready_to_create" else "possible_match",
        "destination": {"type": "collection" if destination_key else "library_root",
                        "collection_key": destination_key,
                        "collection_name": "Test collection" if destination_key else None},
        "proposed_zotero_item": payload, "field_provenance": fp, "conflicts": [],
        "validation": {"is_valid": True, "blocking_issues": []}, "warnings": [],
        "recommended_action": action, "rationale": "Synthetic test plan.",
    }

def make_plan(*items, destination_key=COLLECTION_KEY):
    return {
        "schema_version": "1.0", "plan_type": writer.PLAN_TYPE,
        "read_only": True, "writes_performed": False,
        "destination": {"type": "collection" if destination_key else "library_root",
                        "collection_key": destination_key,
                        "collection_name": "Test collection" if destination_key else None},
        "items_count": len(items), "items": list(items),
    }

class FakeClient:
    def __init__(self, existing=None, template=None, creator_types=None):
        self.existing = list(existing or [])
        self.template = template or TEMPLATE
        self.creator_types = creator_types or CREATOR_TYPES
        self.calls = []
        self.created = None
    def get_json(self, path, params=None):
        self.calls.append(("get_json", path, params))
        if path == f"users/0/collections/{COLLECTION_KEY}":
            return {"key": COLLECTION_KEY, "data": {"key": COLLECTION_KEY, "name": "Test collection"}}, None
        if path == "itemTypes":
            return [{"itemType": "journalArticle"}, {"itemType": "webpage"}, {"itemType": "note"}], None
        if path == "itemTypeFields":
            if not isinstance(params, dict) or not params.get("itemType"):
                raise AssertionError("itemTypeFields requires itemType")
            fields = [k for k in self.template if k not in {
                "itemType", "creators", "tags", "collections", "relations"
            }]
            return [{"field": field, "localized": field} for field in fields], None
        if path == "itemTypeCreatorTypes":
            return list(self.creator_types), None
        raise AssertionError(f"Unexpected GET path: {path}")
    def fetch_all(self, path, params=None):
        self.calls.append(("fetch_all", path, params))
        if path != "users/0/items/top":
            raise AssertionError(f"Unexpected fetch_all path: {path}")
        return list(self.existing)
    def create_items(self, records, *, confirmed):
        self.calls.append(("create_items", list(records), confirmed))
        self.created = list(records)
        return {"successful": {str(i): {"key": f"NEWKEY{i:02d}", "data": {"key": f"NEWKEY{i:02d}"}} for i in range(len(records))},
                "unchanged": {}, "failed": {}}

def args(*, confirm=False, collection_key=None, library_root=False):
    return SimpleNamespace(confirm=confirm, collection_key=collection_key, library_root=library_root)

def existing_item(key, title=TITLE, doi="10.5555/example.1", url=URL, date="2024-02-03", item_type="journalArticle"):
    return {"key": key, "data": {
        "key": key, "itemType": item_type, "title": title, "DOI": doi, "url": url, "date": date,
        "creators": [{"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"}],
    }}

class CreateFromPlanTests(unittest.TestCase):
    def test_preview_is_read_only_and_uses_local_schema(self):
        client = FakeClient()
        result = writer._run(client, make_plan(make_plan_item()), args())
        self.assertTrue(result["dry_run"])
        self.assertFalse(result["writes_performed"])
        self.assertEqual(result["would_create_count"], 1)
        self.assertIsNone(client.created)
        self.assertIn(("get_json", "itemTypes", None), client.calls)
        self.assertIn(("get_json", "itemTypeFields", {"itemType": "journalArticle"}), client.calls)
        self.assertIn(("get_json", "itemTypeCreatorTypes", {"itemType": "journalArticle"}), client.calls)
        self.assertFalse(any(call[1] == "items/new" for call in client.calls if call[0] == "get_json"))

    def test_commit_requires_explicit_destination_acknowledgement(self):
        with self.assertRaises(writer.PlanCommitError):
            writer._check_explicit_destination(("collection", COLLECTION_KEY), args(confirm=True))

    def test_commit_requires_destination_to_match_plan(self):
        with self.assertRaises(writer.PlanCommitError):
            writer._check_explicit_destination(("collection", COLLECTION_KEY), args(confirm=True, collection_key="BCDE3456"))

    def test_commit_uses_existing_local_client_and_confirmed_create_items(self):
        client = FakeClient()
        result = writer._run(client, make_plan(make_plan_item()), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertEqual(result["created_count"], 1)
        self.assertTrue(result["writes_performed"])
        create_calls = [c for c in client.calls if c[0] == "create_items"]
        self.assertEqual(len(create_calls), 1)
        self.assertTrue(create_calls[0][2])
        self.assertEqual(create_calls[0][1][0]["collections"], [COLLECTION_KEY])

    def test_exact_doi_duplicate_is_skipped(self):
        client = FakeClient(existing=[existing_item("EFGH6789")])
        result = writer._run(client, make_plan(make_plan_item()), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertEqual(result["created_count"], 0)
        self.assertFalse(result["writes_performed"])
        self.assertTrue(any(row.get("status") == "skip_existing" for row in result["items"]))
        self.assertIsNone(client.created)

    def test_url_only_match_requires_review_and_is_not_written(self):
        client = FakeClient(existing=[existing_item("EFGH6789", doi="10.5555/different")])
        result = writer._run(client, make_plan(make_plan_item()), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertEqual(result["created_count"], 0)
        self.assertTrue(any(row.get("status") == "needs_review_duplicate" for row in result["items"]))
        self.assertIsNone(client.created)

    def test_title_year_author_match_requires_review_and_is_not_written(self):
        client = FakeClient(existing=[existing_item("EFGH6789", doi="10.5555/different", url="https://other.example/paper")])
        result = writer._run(client, make_plan(make_plan_item()), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertEqual(result["created_count"], 0)
        self.assertTrue(any(row.get("duplicate_match", {}).get("basis") == "title_year_first_author" for row in result["items"]))
        self.assertIsNone(client.created)

    def test_exact_title_alone_requires_review(self):
        client = FakeClient(existing=[existing_item("EFGH6789", doi="10.5555/different", url="https://other.example/paper", date="2022")])
        result = writer._run(client, make_plan(make_plan_item()), args())
        self.assertTrue(any(row.get("duplicate_match", {}).get("basis") == "exact_title" for row in result["items"]))
        self.assertEqual(result["would_create_count"], 0)

    def test_unknown_zotero_field_blocks_all_writes(self):
        item = make_plan_item()
        item["proposed_zotero_item"]["madeUpField"] = "x"
        client = FakeClient()
        result = writer._run(client, make_plan(item), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertFalse(result["ok"])
        self.assertFalse(result["writes_performed"])
        self.assertEqual(len(result["preflight_errors"]), 1)
        self.assertIsNone(client.created)

    def test_one_invalid_payload_blocks_the_entire_batch(self):
        first = make_plan_item(index=0)
        second = make_plan_item(index=1, url="https://publisher.example/second")
        second["proposed_zotero_item"]["notARealZoteroField"] = "bad"
        client = FakeClient()
        result = writer._run(client, make_plan(first, second), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertFalse(result["ok"])
        self.assertFalse(result["writes_performed"])
        self.assertIsNone(client.created)
        self.assertEqual(len(result["preflight_errors"]), 1)

    def test_invalid_url_blocks_all_writes(self):
        item = make_plan_item()
        item["proposed_zotero_item"]["url"] = "javascript:alert(1)"
        client = FakeClient()
        result = writer._run(client, make_plan(item), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertFalse(result["ok"])
        self.assertFalse(result["writes_performed"])
        self.assertIsNone(client.created)

    def test_invalid_doi_blocks_all_writes(self):
        item = make_plan_item()
        item["proposed_zotero_item"]["DOI"] = "not-a-doi"
        client = FakeClient()
        result = writer._run(client, make_plan(item), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertFalse(result["ok"])
        self.assertFalse(result["writes_performed"])
        self.assertIsNone(client.created)

    def test_invalid_creator_type_blocks_all_writes(self):
        item = make_plan_item()
        item["proposed_zotero_item"]["creators"][0]["creatorType"] = "inventedRole"
        client = FakeClient()
        result = writer._run(client, make_plan(item), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertFalse(result["ok"])
        self.assertFalse(result["writes_performed"])
        self.assertIsNone(client.created)

    def test_missing_field_provenance_blocks_write(self):
        item = make_plan_item()
        item["field_provenance"].pop("doi")
        client = FakeClient()
        result = writer._run(client, make_plan(item), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertFalse(result["ok"])
        self.assertFalse(result["writes_performed"])
        self.assertIsNone(client.created)

    def test_non_http_provenance_source_blocks_write(self):
        item = make_plan_item()
        item["field_provenance"]["title"]["source_url"] = "file:///etc/passwd"
        client = FakeClient()
        result = writer._run(client, make_plan(item), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertFalse(result["ok"])
        self.assertFalse(result["writes_performed"])
        self.assertIsNone(client.created)

    def test_unverified_field_provenance_blocks_write(self):
        item = make_plan_item()
        item["field_provenance"]["doi"]["verification_status"] = "unverified"
        client = FakeClient()
        result = writer._run(client, make_plan(item), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertFalse(result["ok"])
        self.assertFalse(result["writes_performed"])
        self.assertIsNone(client.created)

    def test_plan_items_needing_review_are_never_written(self):
        item = make_plan_item(action="needs_review")
        client = FakeClient()
        result = writer._run(client, make_plan(item), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertEqual(result["created_count"], 0)
        self.assertIsNone(client.created)
        self.assertTrue(any(row.get("status") == "skipped_plan_review" for row in result["items"]))

    def test_wrong_item_destination_blocks_write(self):
        item = make_plan_item()
        item["proposed_zotero_item"]["collections"] = ["BCDE3456"]
        client = FakeClient()
        result = writer._run(client, make_plan(item), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertFalse(result["ok"])
        self.assertFalse(result["writes_performed"])
        self.assertIsNone(client.created)

    def test_collection_root_plan_requires_explicit_root_acknowledgement(self):
        plan = make_plan(make_plan_item(destination_key=None), destination_key=None)
        with self.assertRaises(writer.PlanCommitError):
            writer._check_explicit_destination(("library_root", None), args(confirm=True))
        writer._check_explicit_destination(("library_root", None), args(confirm=True, library_root=True))

    def test_same_batch_doi_duplicate_only_queues_first_record(self):
        first = make_plan_item(index=0)
        second = make_plan_item(index=1, url="https://publisher.example/alternate-url")
        client = FakeClient()
        result = writer._run(client, make_plan(first, second), args())
        self.assertEqual(result["would_create_count"], 1)
        self.assertTrue(any(row.get("status") == "needs_review_duplicate_in_batch" for row in result["items"]))

    def test_non_bibliographic_types_are_rejected(self):
        item = make_plan_item()
        item["item_type"] = "note"
        item["proposed_zotero_item"]["itemType"] = "note"
        client = FakeClient(template={"itemType": "note", "note": "", "title": "", "collections": [], "tags": [], "relations": {}},
                            creator_types=[])
        result = writer._run(client, make_plan(item), args())
        self.assertFalse(result["ok"])
        self.assertFalse(result["writes_performed"])
        self.assertIsNone(client.created)

    def test_malformed_plan_is_rejected(self):
        import json
        import tempfile
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json") as handle:
            json.dump({"schema_version": "9", "items": []}, handle)
            handle.flush()
            with self.assertRaises(writer.PlanCommitError):
                writer._load_plan(handle.name)

    def test_unknown_creator_schema_is_rejected_before_write(self):
        client = FakeClient(creator_types={"creatorTypes": [{"creatorType": "author"}]})
        result = writer._run(client, make_plan(make_plan_item()), args(confirm=True, collection_key=COLLECTION_KEY))
        self.assertFalse(result["ok"])
        self.assertFalse(result["writes_performed"])
        self.assertIsNone(client.created)

    def test_creation_results_accept_string_item_keys(self):
        item = make_plan_item()
        eligible = [{"input_index": 7, "plan_item": item, "payload": item["proposed_zotero_item"]}]
        rows = writer._write_result_rows(
            {"successful": {"0": "ABCD1234"}, "unchanged": {}, "failed": {}},
            eligible,
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "created")
        self.assertEqual(rows[0]["item_key"], "ABCD1234")
        self.assertEqual(rows[0]["input_index"], 7)

    def test_creation_results_map_back_to_plan_items(self):
        client = FakeClient()
        result = writer._run(client, make_plan(make_plan_item()), args(confirm=True, collection_key=COLLECTION_KEY))
        created = [row for row in result["items"] if row.get("status") == "created"]
        self.assertEqual(created[0]["item_key"], "NEWKEY00")
        self.assertEqual(created[0]["input_index"], 0)

if __name__ == "__main__":
    unittest.main()

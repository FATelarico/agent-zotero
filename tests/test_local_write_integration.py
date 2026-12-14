"""Opt-in live write test.

This test creates exactly one synthetic webpage record and intentionally leaves it
in a verified dedicated test collection. It is skipped unless the user sets
three independent opt-in variables. Never point it at a production collection.
"""
from __future__ import annotations

import os
import unittest
import uuid
from collections.abc import Mapping
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from zotero_skill.api import LIBRARY_PREFIX, ZoteroClient, _item_data
from zotero_skill.common import ZoteroError, validate_collection_key
from zotero_create_from_plan import _extract_result_key

ENABLED = (os.environ.get("ZOTERO_LOCAL_INTEGRATION") == "1"
           and os.environ.get("ZOTERO_LOCAL_WRITE_INTEGRATION") == "1")
ACK = "I_ACKNOWLEDGE_ONE_TEST_RECORD_WILL_REMAIN"

@unittest.skipUnless(
    ENABLED,
    "set both integration flags to 1 plus the dedicated test-collection acknowledgement to enable live writes",
)
class LocalZoteroWriteIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        collection_key = os.environ.get("ZOTERO_TEST_COLLECTION_KEY", "").strip()
        expected_name = os.environ.get("ZOTERO_TEST_COLLECTION_NAME", "").strip()
        acknowledgement = os.environ.get("ZOTERO_TEST_ALLOW_CREATE", "")
        if not collection_key or not expected_name:
            raise RuntimeError(
                "Live write testing requires ZOTERO_TEST_COLLECTION_KEY and ZOTERO_TEST_COLLECTION_NAME."
            )
        if acknowledgement != ACK:
            raise RuntimeError(
                "Live write testing requires ZOTERO_TEST_ALLOW_CREATE=" + ACK
            )
        cls.collection_key = validate_collection_key(collection_key)
        cls.expected_collection_name = expected_name
        cls.client = ZoteroClient(timeout=float(os.environ.get("ZOTERO_TEST_TIMEOUT", "5")))

        server = cls.client.server_info()
        if not server.get("server_id"):
            raise RuntimeError(
                "The local Zotero API did not return Zotero-Server-ID; guarded writes are unavailable."
            )
        collection, _ = cls.client.get_json(
            f"{LIBRARY_PREFIX}/collections/{cls.collection_key}"
        )
        data = _item_data(collection) if isinstance(collection, Mapping) else {}
        actual_name = str(data.get("name") or "")
        if actual_name != cls.expected_collection_name:
            raise RuntimeError(
                f"Collection key {cls.collection_key} has name {actual_name!r}, "
                f"not the explicitly configured {cls.expected_collection_name!r}."
            )
        safe_tokens = ("test", "sandbox", "fixture", "disposable", "qa")
        if not any(token in actual_name.casefold() for token in safe_tokens):
            raise RuntimeError(
                "Refusing to create a test record: the target collection name must clearly identify "
                "a test/sandbox/fixture/disposable/QA collection."
            )

    def test_create_one_synthetic_record_in_the_dedicated_test_collection(self):
        item_types, _ = self.client.get_json("itemTypes")
        fields, _ = self.client.get_json("itemTypeFields", {"itemType": "webpage"})
        creator_types, _ = self.client.get_json("itemTypeCreatorTypes", {"itemType": "webpage"})

        if not isinstance(item_types, list) or not any(
            isinstance(row, Mapping) and row.get("itemType") == "webpage" for row in item_types
        ):
            self.fail("Zotero does not report webpage as a supported item type.")
        if not isinstance(fields, list) or not all(
            isinstance(row, Mapping) and row.get("field") for row in fields
        ):
            self.fail("Zotero returned an invalid webpage field schema; no write was attempted.")
        valid_fields = {str(row["field"]) for row in fields}
        if not {"title", "url"}.issubset(valid_fields):
            self.fail("The live webpage schema lacks title or url; no write was attempted.")
        if not isinstance(creator_types, list) or not all(
            isinstance(row, Mapping) and row.get("creatorType") for row in creator_types
        ):
            self.fail("Zotero returned an invalid webpage creator schema; no write was attempted.")

        # The Local API does not implement /items/new. Construct a minimal item
        # directly, using only fields verified by the supported schema endpoints.
        unique = uuid.uuid4().hex
        title = f"TEST ONLY - Zotero Local API integration fixture - {unique}"
        payload = {
            "itemType": "webpage",
            "title": title,
            "url": f"https://example.invalid/zotero-local-api-test/{unique}",
            "collections": [self.collection_key],
            "creators": [],
            "tags": [],
            "relations": {},
        }
        allowed_structural = {"itemType", "creators", "tags", "collections", "relations"}
        unknown_fields = set(payload) - valid_fields - allowed_structural
        if unknown_fields:
            self.fail(f"Test payload contains fields outside Zotero's local schema: {sorted(unknown_fields)}")

        # This is the only test in the suite that may write to a live library.
        # Zotero's local authorization flow is still required by create_items().
        result = self.client.create_items([payload], confirmed=True)
        successful = result.get("successful", result.get("success", {}))
        if not isinstance(successful, Mapping) or "0" not in successful:
            self.fail(
                "Zotero did not confirm creation of the synthetic record. Inspect the returned result "
                "and Zotero before retrying: " + repr(result)
            )
        item_key = _extract_result_key(successful["0"])
        self.assertTrue(item_key, "Zotero reported success without a retrievable item key.")
        created, _ = self.client.get_json(f"{LIBRARY_PREFIX}/items/{item_key}")
        data = _item_data(created) if isinstance(created, Mapping) else {}
        self.assertEqual(data.get("title"), title)
        self.assertIn(
            self.collection_key,
            data.get("collections", []),
            "The created synthetic record was not returned as a member of the dedicated test collection.",
        )
        print(
            f"\nCreated test-only Zotero item {item_key} in collection "
            f"{self.expected_collection_name!r} ({self.collection_key}). "
            "The record is intentionally not deleted; remove it manually after testing."
        )

if __name__ == "__main__":
    unittest.main()

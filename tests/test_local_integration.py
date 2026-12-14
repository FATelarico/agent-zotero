"""Opt-in, read-only integration tests for a running local Zotero Desktop.

Run with ZOTERO_LOCAL_INTEGRATION=1. These tests only issue local GET requests.
They never create, edit, import, or delete Zotero records.
"""
from __future__ import annotations

import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from zotero_skill.api import ZoteroClient  # noqa: E402
from zotero_skill.common import validate_item_key  # noqa: E402

ENABLED = os.environ.get("ZOTERO_LOCAL_INTEGRATION") == "1"


@unittest.skipUnless(ENABLED, "set ZOTERO_LOCAL_INTEGRATION=1 to run read-only live Zotero checks")
class LocalZoteroReadOnlyIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = ZoteroClient(timeout=float(os.environ.get("ZOTERO_TEST_TIMEOUT", "5")))
        # Fail clearly if the user explicitly enabled live integration but Zotero is unavailable.
        cls.server_info = cls.client.server_info()

    def test_api_root_reports_server_information(self):
        self.assertEqual(self.server_info.get("status"), 200)
        self.assertTrue(self.server_info.get("api_version"), "Zotero-API-Version header should be present")
        self.assertTrue(self.server_info.get("server_id"), "Zotero-Server-ID header should be present for supported local API")

    def test_top_level_items_endpoint_is_readable_and_excludes_children(self):
        page = self.client.fetch_page("users/0/items/top", limit=5, start=0)
        self.assertIsInstance(page["items"], list)
        self.assertLessEqual(len(page["items"]), 5)
        for item in page["items"]:
            self.assertIsInstance(item, dict)
            data = item.get("data", item)
            self.assertIsInstance(data, dict)
            self.assertTrue(item.get("key") or data.get("key"), "each returned item should have a Zotero item key")
            self.assertFalse(data.get("parentItem"), "top-level endpoint must not return child records")

    def test_collections_endpoint_is_readable(self):
        page = self.client.fetch_page("users/0/collections", limit=5, start=0)
        self.assertIsInstance(page["items"], list)
        for collection in page["items"]:
            data = collection.get("data", collection)
            self.assertTrue(data.get("key") or collection.get("key"))
            self.assertIn("name", data)

    def test_configured_item_key_can_be_retrieved_read_only(self):
        raw_key = os.environ.get("ZOTERO_TEST_ITEM_KEY", "").strip()
        if not raw_key:
            self.skipTest("set ZOTERO_TEST_ITEM_KEY to test a specific existing item")
        key = validate_item_key(raw_key)
        item, _response = self.client.get_json(f"users/0/items/{key}")
        self.assertIsInstance(item, dict)
        data = item.get("data", item)
        self.assertEqual(str(item.get("key") or data.get("key") or "").upper(), key.upper())

    def test_configured_fixture_title_can_be_found_exactly(self):
        title = os.environ.get("ZOTERO_TEST_FIXTURE_TITLE", "").strip()
        if not title:
            self.skipTest("import dummy-items.bib and set ZOTERO_TEST_FIXTURE_TITLE to its exact title")
        records = self.client.fetch_all(
            "users/0/items/top",
            params={"q": title, "qmode": "titleCreatorYear"},
        )
        exact = []
        for item in records:
            data = item.get("data", item)
            if re.sub(r"\s+", " ", str(data.get("title") or "")).strip().casefold() == re.sub(r"\s+", " ", title).strip().casefold():
                exact.append(item)
        self.assertEqual(len(exact), 1, f"expected one exact top-level title match for {title!r}; found {len(exact)}")
        self.assertTrue(exact[0].get("key") or exact[0].get("data", {}).get("key"))


if __name__ == "__main__":
    unittest.main(verbosity=2)

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

spec = importlib.util.spec_from_file_location("style_profile", SCRIPTS / "style_profile.py")
style_profile = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(style_profile)

def raw_item(key, item_type, title, **fields):
    data = {"key": key, "itemType": item_type, "title": title}
    data.update(fields)
    return {"key": key, "data": data}

class FakeClient:
    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = []
    def fetch_all(self, path, params=None):
        self.calls.append((path, params))
        if path not in self.mapping:
            raise AssertionError(f"Unexpected route {path}")
        return self.mapping[path]

class StyleProfileTests(unittest.TestCase):
    def setUp(self):
        self.collection = {"key": "ABCD2345", "data": {"key": "ABCD2345", "name": "Reports", "parentCollection": ""}}
        self.child_collection = {"key": "BCDE3456", "data": {"key": "BCDE3456", "name": "Energy", "parentCollection": "ABCD2345"}}
        self.report1 = raw_item("CDEF4567", "report", "Grid Regulation Review", date="2024", institution="Energy Agency",
                                reportNumber="TR-24", publisher="Energy Agency", collections=["ABCD2345"])
        self.report2 = raw_item("DEFG5678", "report", "Market Monitoring Report", date="2023", institution="Energy Agency",
                                reportNumber="TR-23", collections=["ABCD2345"])
        self.article = raw_item("EFGH6789", "journalArticle", "Regulatory Incentives", date="2022",
                                publicationTitle="Journal of Energy", volume="8", issue="2", pages="10-25",
                                creators=[{"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"}],
                                collections=["BCDE3456"])
        self.note = raw_item("FGHJ7892", "note", "Private standalone note", note="do not emit", collections=["ABCD2345"])

    def test_collection_scope_excludes_unrelated_records_and_notes(self):
        client = FakeClient({
            "users/0/collections": [self.collection, self.child_collection],
            "users/0/collections/ABCD2345/items/top": [self.report1, self.report2, self.note],
        })
        records, scope, warnings = style_profile._fetch_scope(client, "ABCD2345", False)
        profile = style_profile.build_style_profile(records, scope=scope, target_item_type="report")
        self.assertEqual(profile["corpus"]["records_returned"], 3)
        self.assertEqual(profile["corpus"]["bibliographic_records_profiled"], 2)
        self.assertEqual(profile["corpus"]["excluded_non_bibliographic_records"], 1)
        self.assertEqual(profile["scope"]["collection_path"], "Reports")
        self.assertEqual(profile["zotero_native_profile"]["item_type_counts"], {"report": 2})
        self.assertEqual(len(client.calls), 2)

    def test_whole_library_scope_does_not_fetch_collection_index(self):
        client = FakeClient({"users/0/items/top": [self.report1, self.article]})
        records, scope, warnings = style_profile._fetch_scope(client, None, False)
        self.assertEqual(scope["mode"], "whole_library")
        self.assertEqual(len(records), 2)
        self.assertEqual(client.calls, [("users/0/items/top", None)])

    def test_include_subcollections_adds_descendant_items_and_deduplicates(self):
        client = FakeClient({
            "users/0/collections": [self.collection, self.child_collection],
            "users/0/collections/ABCD2345/items/top": [self.report1],
            "users/0/collections/BCDE3456/items/top": [self.article, self.report1],
        })
        records, scope, warnings = style_profile._fetch_scope(client, "ABCD2345", True)
        self.assertEqual({r["key"] for r in records}, {"CDEF4567", "EFGH6789"})
        self.assertEqual(len(records), 2)
        self.assertTrue(scope["include_subcollections"])
        self.assertEqual(len(scope["collections_included"]), 2)

    def test_target_type_selects_same_and_related_comparators(self):
        profile = style_profile.build_style_profile(
            [self.report1, self.article],
            scope={"mode": "test"},
            target_item_type="report",
            bibtex_export={"status": "skipped_by_request"},
        )
        self.assertEqual(profile["target_item_type"], "report")
        self.assertIn("report", profile["relevant_comparators"])
        self.assertNotIn("journalArticle", profile["relevant_comparators"])
        self.assertIn("thesis", profile["comparable_item_types"])

    def test_native_profile_counts_fields_by_item_type(self):
        profile = style_profile.build_style_profile([self.report1, self.report2, self.article],
                                                      scope={"mode": "test"})
        report = profile["zotero_native_profile"]["by_item_type"]["report"]
        self.assertEqual(report["record_count"], 2)
        self.assertEqual(report["field_frequency"]["institution"]["count"], 2)
        self.assertEqual(report["field_frequency"]["reportNumber"]["count"], 2)
        article = profile["zotero_native_profile"]["by_item_type"]["journalArticle"]
        self.assertEqual(article["field_frequency"]["publicationTitle"]["count"], 1)

    def test_profile_examples_do_not_expose_abstracts_or_note_content(self):
        item = raw_item("CDEF4567", "report", "Public Report", abstractNote="long abstract", note="private")
        profile = style_profile.build_style_profile([item], scope={"mode": "test"})
        examples = profile["zotero_native_profile"]["by_item_type"]["report"]["examples"]
        serialized = json.dumps(examples)
        self.assertNotIn("long abstract", serialized)
        self.assertNotIn("private", serialized)

    def test_bibtex_export_receives_only_bibliographic_records(self):
        fake_bib = "@report{agency2024, title={Report}, year={2024}}"
        seen = {}
        def fake_export(client, records, fmt, allow_generated_keys=False):
            seen["types"] = [r["data"]["itemType"] for r in records]
            return fake_bib, {
                "citation_key_mode": "Zotero-generated export keys (not verified stable)",
                "warnings": []
            }
        with patch.object(style_profile, "export_records", side_effect=fake_export):
            style_profile._profile_bibtex_export(
                FakeClient({}), [self.report1, self.note], skip=False
            )
        self.assertEqual(seen["types"], ["report"])

    def test_bibtex_export_marks_generated_keys_as_unverified(self):
        fake_bib = "@report{agency2024, title={Report}, institution={Agency}, year={2024}}"
        with patch.object(style_profile, "export_records", return_value=(fake_bib, {
            "citation_key_mode": "Zotero-generated export keys (not verified stable)",
            "warnings": []
        })):
            result = style_profile._profile_bibtex_export(FakeClient({}), [self.report1], skip=False)
        self.assertEqual(result["status"], "available")
        self.assertFalse(result["citation_keys_verified"])
        self.assertIn("not verified stable", " ".join(result["warnings"]))

    def test_bibtex_file_profile_is_separate_and_read_only(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "references.bib"
            content = "@article{smith2024, author={Smith, Jane}, title={Example}, journal={Journal}, year={2024}, doi={10.5555/example}}"
            path.write_text(content, encoding="utf-8")
            before = path.read_bytes()
            result = style_profile._read_bib_file(str(path))
            after = path.read_bytes()
        self.assertEqual(before, after)
        self.assertEqual(result["profile"]["entry_count"], 1)
        self.assertEqual(result["profile"]["entry_type_counts"], {"article": 1})
        self.assertIn("doi", result["profile"]["by_entry_type"]["article"]["field_frequency"])

    def test_invalid_collection_key_is_rejected_before_item_fetch(self):
        client = FakeClient({"users/0/collections": [self.collection]})
        with self.assertRaises(style_profile.InputError):
            style_profile._fetch_scope(client, "invalid!", False)
        self.assertEqual(len(client.calls), 1)

if __name__ == "__main__":
    unittest.main()

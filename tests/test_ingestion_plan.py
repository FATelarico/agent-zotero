import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ingestion_plan.py"
spec = importlib.util.spec_from_file_location("ingestion_plan", SCRIPT)
plan_module = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(plan_module)

def record(url="https://publisher.example/article", title="A Reproducible Example", **overrides):
    data = {
        "schema_version": "1.0",
        "input_url": url,
        "canonical_url": url,
        "status": "ready",
        "item_type": "journalArticle",
        "fields": {
            "title": title, "date": "2024-02-03", "year": 2024,
            "doi": "10.5555/example.2024.001", "url": url,
            "publication_title": "Journal of Reproducible Examples", "volume": "3", "issue": "2", "pages": "10-20"
        },
        "creators": [{"creator_type": "author", "first_name": "Ada", "last_name": "Lovelace"}],
        "field_provenance": {
            "title": {"source_url": url, "source_type": "publisher", "verification_status": "verified", "evidence": "Page title."},
            "doi": {"source_url": url, "source_type": "publisher", "verification_status": "verified", "evidence": "DOI field."}
        },
        "zotero_match": {"status": "no_match", "matches": []},
        "conflicts": [], "warnings": [],
        "validation": {"is_valid": True, "blocking_issues": [], "recommended_fields_missing": []}
    }
    data.update(overrides)
    return data

class IngestionPlanTests(unittest.TestCase):
    def test_ready_record_has_reviewable_zotero_and_bibtex_proposals(self):
        plan = plan_module.build_plan([record()], collection_key="ABCD2345", collection_name="Trade")
        item = plan["items"][0]
        self.assertEqual(item["recommended_action"], "ready_to_create")
        self.assertEqual(item["destination"]["collection_key"], "ABCD2345")
        self.assertEqual(item["proposed_zotero_item"]["itemType"], "journalArticle")
        self.assertEqual(item["proposed_zotero_item"]["DOI"], "10.5555/example.2024.001")
        self.assertEqual(item["proposed_zotero_item"]["publicationTitle"], "Journal of Reproducible Examples")
        self.assertIn("@article{", item["proposed_bibtex"])
        self.assertEqual(item["citation_key"]["status"], "proposed_generated")
        self.assertFalse(plan["writes_performed"])

    def test_existing_exact_match_is_skipped_without_payload(self):
        r = record(zotero_match={"status": "existing_exact", "matches": [{"item_key": "ABCD2345", "match_basis": "doi"}]})
        plan = plan_module.build_plan([r])
        item = plan["items"][0]
        self.assertEqual(item["recommended_action"], "skip_existing")
        self.assertIsNone(item["proposed_zotero_item"])
        self.assertIsNone(item["proposed_bibtex"])

    def test_possible_match_requires_review(self):
        r = record(zotero_match={"status": "possible_match", "matches": [{"item_key": "ABCD2345", "match_basis": "title"}]})
        item = plan_module.build_plan([r])["items"][0]
        self.assertEqual(item["recommended_action"], "needs_review")
        self.assertIsNotNone(item["proposed_zotero_item"])
        self.assertIn("human identity review", item["rationale"])

    def test_not_checked_duplicate_status_does_not_propose_create(self):
        r = record(zotero_match={"status": "not_checked", "matches": []})
        item = plan_module.build_plan([r])["items"][0]
        self.assertEqual(item["recommended_action"], "needs_review")
        self.assertIsNotNone(item["proposed_zotero_item"])
        self.assertTrue(any("Duplicate screening status" in w for w in item["warnings"]))

    def test_unresolved_metadata_conflict_requires_review(self):
        r = record(conflicts=[{"field": "title", "resolution": "unresolved"}])
        item = plan_module.build_plan([r])["items"][0]
        self.assertEqual(item["recommended_action"], "needs_review")
        self.assertTrue(any("title" in w for w in item["warnings"]))

    def test_invalid_record_does_not_create_payload_without_title(self):
        r = record(fields={"doi": "10.5555/example"}, validation={"is_valid": False, "blocking_issues": ["missing_title"]})
        item = plan_module.build_plan([r])["items"][0]
        self.assertEqual(item["recommended_action"], "needs_review")
        self.assertIsNone(item["proposed_zotero_item"])
        self.assertIsNone(item["proposed_bibtex"])

    def test_library_root_is_default_destination(self):
        plan = plan_module.build_plan([record()])
        self.assertEqual(plan["destination"]["type"], "library_root")
        self.assertIsNone(plan["items"][0]["proposed_zotero_item"]["collections"] if "collections" in plan["items"][0]["proposed_zotero_item"] else None)

    def test_collection_is_added_to_proposed_item(self):
        item = plan_module.build_plan([record()], collection_key="ABCD2345")["items"][0]
        self.assertEqual(item["proposed_zotero_item"]["collections"], ["ABCD2345"])

    def test_batch_duplicate_is_marked(self):
        first = record("https://publisher.example/one", "Shared Title")
        second = record("https://publisher.example/two", "Different displayed title")
        second["fields"]["doi"] = first["fields"]["doi"]
        plan = plan_module.build_plan([first, second])
        self.assertEqual(plan["items"][0]["recommended_action"], "ready_to_create")
        self.assertEqual(plan["items"][1]["recommended_action"], "skip_duplicate_in_batch")

    def test_same_title_with_different_urls_requires_review_not_auto_skip(self):
        first = record("https://publisher.example/one", "Shared Title")
        second = record("https://repository.example/two", "Shared Title")
        second["fields"]["doi"] = "10.5555/different.work"
        plan = plan_module.build_plan([first, second])
        self.assertEqual(plan["items"][1]["recommended_action"], "needs_review")
        self.assertEqual(plan["items"][1]["duplicate_status"], "possible_match")

    def test_url_batch_dedup_ignores_tracking_parameters_but_preserves_path_case(self):
        first = record("https://publisher.example/article?utm_source=mail", "First Title")
        first["fields"]["url"] = "https://publisher.example/article?utm_source=mail"
        first["fields"]["doi"] = None
        second = record("https://PUBLISHER.example:443/article", "Second Title")
        second["fields"]["url"] = "https://publisher.example/article"
        second["fields"]["doi"] = None
        third = record("https://publisher.example/Article", "Third Title")
        third["fields"]["url"] = "https://publisher.example/Article"
        third["fields"]["doi"] = None
        plan = plan_module.build_plan([first, second, third])
        self.assertEqual(plan["items"][1]["recommended_action"], "skip_duplicate_in_batch")
        self.assertEqual(plan["items"][2]["recommended_action"], "ready_to_create")

    def test_invalid_collection_key_is_rejected(self):
        with self.assertRaises(plan_module.PlanError):
            plan_module.build_plan([record()], collection_key="not-a-key")

    def test_collection_name_without_collection_key_is_rejected(self):
        with self.assertRaises(plan_module.PlanError):
            plan_module.build_plan([record()], collection_name="Trade")

    def test_false_validation_flag_blocks_ready_action(self):
        r = record(validation={"is_valid": False, "blocking_issues": []})
        item = plan_module.build_plan([r])["items"][0]
        self.assertEqual(item["recommended_action"], "needs_review")

    def test_screening_result_overrides_not_checked_candidate(self):
        r = record(zotero_match={"status": "not_checked", "matches": []})
        screen = {"results": [{"input_url": r["input_url"], "status": "no_match", "matches": []}]}
        item = plan_module.build_plan([r], screening=screen)["items"][0]
        self.assertEqual(item["recommended_action"], "ready_to_create")

    def test_no_match_screening_cannot_override_existing_exact_match(self):
        r = record(zotero_match={"status": "existing_exact", "matches": [{"item_key": "ABCD2345", "match_basis": "doi"}]})
        screen = {"results": [{"input_url": r["input_url"], "status": "no_match", "matches": []}]}
        item = plan_module.build_plan([r], screening=screen)["items"][0]
        self.assertEqual(item["recommended_action"], "skip_existing")

    def test_missing_validation_does_not_mark_record_ready(self):
        r = record()
        r.pop("validation")
        item = plan_module.build_plan([r])["items"][0]
        self.assertEqual(item["recommended_action"], "needs_review")
        self.assertTrue(any("Validation is missing" in w for w in item["warnings"]))

    def test_style_profile_reports_comparators_and_verified_key_examples(self):
        style = {
            "scope": {"mode": "collection", "collection_key": "ABCD2345"},
            "target_item_type": "journalArticle", "comparable_item_types": ["journalArticle"],
            "relevant_comparators": {"journalArticle": {"record_count": 12}},
            "zotero_native_profile": {},
            "better_bibtex_export_profile": {"status": "available", "citation_key_mode": "verified Better BibTeX keys",
                "profile": {"by_entry_type": {"article": {"citation_key_examples": ["smith2024paper"], "field_frequency": {"journal": {"count": 9}}}}}},
            "supplied_bibtex_file_profile": {"status": "not_supplied", "profile": None}
        }
        item = plan_module.build_plan([record()], style=style)["items"][0]
        self.assertTrue(item["style_guidance"]["available"])
        self.assertEqual(item["style_guidance"]["comparator_sample_counts"]["journalArticle"], 12)
        self.assertEqual(item["citation_key"]["status"], "proposed_generated")
        self.assertNotEqual(item["citation_key"]["value"], "smith2024paper")

    def test_zotero_only_mode_omits_bibtex_and_citation_key_proposals(self):
        item = plan_module.build_plan([record()], zotero_only=True)["items"][0]
        self.assertIsNotNone(item["proposed_zotero_item"])
        self.assertIsNone(item["proposed_bibtex"])
        self.assertEqual(item["citation_key"]["status"], "not_requested")
        self.assertFalse(any("citation key is a proposed generated key" in warning for warning in item["warnings"]))

    def test_verified_existing_key_is_preserved(self):
        r = record(citation_key="Lovelace2024Reproducible", citation_key_status="verified_existing", citation_key_source="Better BibTeX")
        item = plan_module.build_plan([r])["items"][0]
        self.assertEqual(item["citation_key"]["value"], "Lovelace2024Reproducible")
        self.assertEqual(item["citation_key"]["status"], "verified_existing")

    def test_existing_output_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as td:
            normalized = Path(td) / "normalized.json"
            output = Path(td) / "plan.json"
            normalized.write_text(json.dumps([record()]), encoding="utf-8")
            output.write_text("keep", encoding="utf-8")
            proc = subprocess.run([sys.executable, str(SCRIPT), str(normalized), "--output", str(output)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 3)
            self.assertEqual(output.read_text(encoding="utf-8"), "keep")

    def test_cli_writes_json_plan(self):
        with tempfile.TemporaryDirectory() as td:
            normalized = Path(td) / "normalized.json"
            output = Path(td) / "plan.json"
            normalized.write_text(json.dumps([record()]), encoding="utf-8")
            proc = subprocess.run([sys.executable, str(SCRIPT), str(normalized), "--output", str(output)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(result["plan_type"], "zotero_bibliographic_ingestion_review")
            self.assertEqual(result["action_counts"]["ready_to_create"], 1)

if __name__ == "__main__":
    unittest.main()

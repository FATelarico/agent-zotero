import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

spec = importlib.util.spec_from_file_location("ingest_urls", SCRIPTS / "ingest_urls.py")
ingest = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(ingest)

URL1 = "https://publisher.example/one"
URL2 = "https://publisher.example/two"
COLLECTION_KEY = "ABCD2345"

def screening_fixture():
    return {
        "input_count": 4,
        "records": [
            {"index": 1, "input_url": URL1, "normalized_url": URL1, "status": "no_match", "matches": [], "identifiers": {"doi": None, "isbn": None}},
            {"index": 2, "input_url": "https://publisher.example/existing", "normalized_url": "https://publisher.example/existing", "status": "existing_exact", "matches": [{"item_key": "EFGH2345"}]},
            {"index": 3, "input_url": URL2, "normalized_url": URL2, "status": "possible_match", "matches": [{"item_key": "IJKL2345"}]},
            {"index": 4, "input_url": "https://publisher.example/two?utm_source=x", "normalized_url": URL2, "status": "duplicate_in_batch", "duplicate_of_index": 3, "matches": []},
        ],
    }

def candidate_fixture(url=URL1):
    fields = {
        "title": "A Verified Example Paper",
        "authors": [{"first_name": "Ada", "last_name": "Lovelace", "creator_type": "author"}],
        "date": "2024-02-03",
        "doi": "10.5555/example.1",
        "url": url,
        "publication_title": "Journal of Examples",
    }
    provenance = {
        field: {"source_url": url, "source_type": "publisher", "verification_status": "verified", "evidence": f"Synthetic evidence for {field}."}
        for field in fields
    }
    provenance["item_type"] = {"source_url": url, "source_type": "publisher", "verification_status": "verified", "evidence": "Source identifies a journal article."}
    return {
        "schema_version": "1.0", "input_url": url, "canonical_url": url, "status": "ready",
        "item_type": "journalArticle", "fields": fields, "field_provenance": provenance,
        "zotero_match": {"status": "no_match", "matches": []}, "warnings": [],
    }

def normalized_fixture(url=URL1):
    c = candidate_fixture(url)
    return {
        "schema_version": "1.0", "input_url": url, "canonical_url": url, "status": "ready",
        "item_type": "journalArticle",
        "fields": {"title": c["fields"]["title"], "date": "2024-02-03", "year": 2024,
                   "doi": "10.5555/example.1", "url": url, "publication_title": "Journal of Examples"},
        "creators": [{"creator_type": "author", "first_name": "Ada", "last_name": "Lovelace"}],
        "field_provenance": c["field_provenance"], "zotero_match": {"status": "no_match", "matches": []},
        "conflicts": [], "warnings": [],
        "validation": {"is_valid": True, "blocking_issues": [], "recommended_fields_missing": []},
    }

def style_fixture():
    return {
        "schema_version": "1.0",
        "scope": {"mode": "whole_library", "collection_key": None},
        "zotero_native_profile": {"item_type_counts": {"journalArticle": 5}, "by_item_type": {}},
        "better_bibtex_export_profile": {"status": "available", "profile": {"by_entry_type": {}}},
        "supplied_bibtex_file_profile": {"status": "not_supplied", "profile": None},
        "relevant_comparators": {}, "warnings": [],
    }

def args(**kwargs):
    defaults = {
        "url": [URL1], "urls_file": None, "work_dir": None,
        "collection_key": None, "collection_name": None,
        "include_subcollections": False, "bib_file": None, "target_item_type": None,
        "candidates": None, "no_review_proposals": False,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)

class FakeClient:
    pass

class IngestUrlsOrchestrationTests(unittest.TestCase):
    def test_screen_writes_read_only_screening_and_only_queues_unresolved_unique_urls(self):
        with tempfile.TemporaryDirectory() as td:
            work_dir = Path(td) / "run"
            with patch.object(ingest, "ZoteroClient", return_value=FakeClient()), \
                 patch.object(ingest, "screen_urls", return_value=screening_fixture()):
                result = ingest.run_screen(args(work_dir=str(work_dir)))
            self.assertEqual(result["stage"], "screen")
            self.assertEqual(result["unresolved_unique_url_count"], 2)
            queue = json.loads((work_dir / "research-queue.json").read_text())
            self.assertEqual([item["input_url"] for item in queue["items"]], [URL1, URL2])
            self.assertTrue((work_dir / "screening.json").is_file())
            self.assertTrue((work_dir / "manifest.json").is_file())

    def test_screen_refuses_to_reuse_existing_work_directory(self):
        with tempfile.TemporaryDirectory() as td:
            work_dir = Path(td) / "run"
            work_dir.mkdir()
            with self.assertRaises(ingest.WorkflowError):
                ingest.run_screen(args(work_dir=str(work_dir)))

    def test_prepare_requires_candidates_for_every_unresolved_unique_url(self):
        with tempfile.TemporaryDirectory() as td:
            work_dir = Path(td) / "run"
            work_dir.mkdir()
            (work_dir / "screening.json").write_text(json.dumps(screening_fixture()))
            (work_dir / "manifest.json").write_text(json.dumps({
                "workflow": "zotero_url_ingestion", "destination": {"type": "library_root", "collection_key": None, "collection_name": None},
                "options": {}, "stages": {"screen": {"status": "complete"}}
            }))
            candidates = Path(td) / "candidates.json"
            candidates.write_text(json.dumps({"candidates": [candidate_fixture(URL1)]}))
            with self.assertRaisesRegex(ingest.WorkflowError, "missing for unresolved"):
                ingest.run_prepare(args(work_dir=str(work_dir), candidates=str(candidates)))

    def test_prepare_runs_resolve_normalize_and_style_profile(self):
        with tempfile.TemporaryDirectory() as td:
            work_dir = Path(td) / "run"
            work_dir.mkdir()
            screen = {"records": [{"index": 1, "input_url": URL1, "normalized_url": URL1, "status": "no_match", "matches": []}]}
            (work_dir / "screening.json").write_text(json.dumps(screen))
            (work_dir / "manifest.json").write_text(json.dumps({
                "workflow": "zotero_url_ingestion", "destination": {"type": "collection", "collection_key": COLLECTION_KEY, "collection_name": "Trade"},
                "options": {"include_subcollections": True}, "stages": {"screen": {"status": "complete"}}
            }))
            candidates_path = Path(td) / "candidates.json"
            candidates_path.write_text(json.dumps({"candidates": [candidate_fixture()]}))

            def fake_run(command, **kwargs):
                command = list(command)
                stage = next((name for name in ("metadata_resolve.py", "record_normalize.py", "style_profile.py") if any(str(part).endswith(name) for part in command)), None)
                if stage == "metadata_resolve.py":
                    out = Path(command[command.index("--output") + 1])
                    out.write_text(json.dumps(candidate_fixture()))
                elif stage == "record_normalize.py":
                    out = Path(command[command.index("--output") + 1])
                    out.write_text(json.dumps(normalized_fixture()))
                elif stage == "style_profile.py":
                    out = Path(command[command.index("--output") + 1])
                    out.write_text(json.dumps(style_fixture()))
                else:
                    raise AssertionError(command)
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            with patch.object(ingest.subprocess, "run", side_effect=fake_run):
                parser = ingest.build_parser()
                argv = ["prepare", "--work-dir", str(work_dir), "--candidates", str(candidates_path)]
                for flags, message in (
                    (["--collection-key", "EFGH2345"], "destination differs"),
                    (["--collection-key", COLLECTION_KEY, "--collection-name", "Other"], "destination differs"),
                    (["--collection-name", "Trade"], "cannot be used without"),
                ):
                    with self.subTest(flags=flags):
                        with self.assertRaisesRegex(ingest.WorkflowError, message):
                            ingest.run_prepare(parser.parse_args(argv + flags))
                parsed = parser.parse_args(argv)
                self.assertIsNone(parsed.collection_key)
                self.assertIsNone(parsed.collection_name)
                result = ingest.run_prepare(parsed)
            self.assertEqual(result["status"], "complete")
            self.assertTrue((work_dir / "resolved.json").is_file())
            self.assertTrue((work_dir / "normalized.json").is_file())
            self.assertTrue((work_dir / "style-profile.json").is_file())
            manifest = json.loads((work_dir / "manifest.json").read_text())
            self.assertEqual(manifest["stages"]["prepare"]["normalized_record_count"], 1)

    def test_plan_generates_plan_and_read_only_preflight_without_confirm(self):
        with tempfile.TemporaryDirectory() as td:
            work_dir = Path(td) / "run"
            work_dir.mkdir()
            manifest = {
                "workflow": "zotero_url_ingestion", "input_count": 1,
                "destination": {"type": "library_root", "collection_key": None, "collection_name": None},
                "screening_status_counts": {"no_match": 1},
                "stages": {"screen": {"status": "complete"}, "prepare": {"status": "complete"}},
            }
            (work_dir / "manifest.json").write_text(json.dumps(manifest))
            (work_dir / "screening.json").write_text(json.dumps({"records": []}))
            (work_dir / "normalized.json").write_text(json.dumps(normalized_fixture()))
            (work_dir / "style-profile.json").write_text(json.dumps(style_fixture()))
            plan_payload = {
                "schema_version": "1.0", "plan_type": "zotero_bibliographic_ingestion_review",
                "read_only": True, "writes_performed": False, "destination": {"type": "library_root", "collection_key": None, "collection_name": None},
                "items_count": 1, "action_counts": {"ready_to_create": 1},
                "items": [{"input_index": 0, "title": "A Verified Example Paper", "recommended_action": "ready_to_create",
                           "item_type": "journalArticle", "proposed_zotero_item": {"itemType": "journalArticle", "title": "A Verified Example Paper"}, "warnings": []}],
            }
            def fake_run(command, **kwargs):
                command = list(command)
                if any(str(part).endswith("ingestion_plan.py") for part in command):
                    out = Path(command[command.index("--output") + 1])
                    out.write_text(json.dumps(plan_payload))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if any(str(part).endswith("zotero_create_from_plan.py") for part in command):
                    self.assertNotIn("--confirm", command)
                    return SimpleNamespace(returncode=0, stdout=json.dumps({
                        "ok": True, "operation": "zotero_create_from_plan", "dry_run": True,
                        "writes_performed": False, "destination": {"type": "library_root"},
                        "items": [{"input_index": 0, "status": "would_create"}],
                    }), stderr="")
                raise AssertionError(command)
            with patch.object(ingest.subprocess, "run", side_effect=fake_run):
                result = ingest.run_plan(args(work_dir=str(work_dir)))
            self.assertEqual(result["status"], "complete")
            self.assertFalse(result["writes_performed"])
            self.assertTrue((work_dir / "ingestion-plan.json").is_file())
            self.assertTrue((work_dir / "preflight.json").is_file())
            self.assertEqual(result["proposed_changes"][0]["recommended_action"], "ready_to_create")

    def test_parser_exposes_three_orchestration_stages(self):
        parser = ingest.build_parser()
        with self.assertRaises(SystemExit) as caught:
            parser.parse_args([])
        self.assertEqual(caught.exception.code, 2)

if __name__ == "__main__":
    unittest.main()

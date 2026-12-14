"""Cross-stage regression tests for the URL-to-Zotero workflow.

All tests in this module are offline. The end-to-end test mocks the Zotero
client and Codex's web inspection; it exercises the real resolver, normalizer,
style-profile orchestration boundary, ingestion-plan CLI, and review output.
"""
from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import zotero_local as zl
from zotero_skill import cli as cli_module
from zotero_skill import common as common_module
from zotero_skill import manuscript as manuscript_module

def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module

normalizer = load_module("final_record_normalizer", SCRIPTS / "record_normalize.py")
resolver = load_module("final_metadata_resolver", SCRIPTS / "metadata_resolve.py")
ingest = load_module("final_ingest_urls", SCRIPTS / "ingest_urls.py")
writer_tests = load_module("final_writer_test_helpers", ROOT / "tests" / "test_zotero_create_from_plan.py")
writer = writer_tests.writer

URL = "https://publisher.example/articles/test-paper"
COLLECTION_KEY = "ABCD2345"
TITLE = "A Reproducible Test Paper"

def _provenance(url: str, evidence: str, status: str = "verified") -> dict:
    return {
        "source_url": url,
        "source_type": "publisher",
        "verification_status": status,
        "evidence": evidence,
    }

def metadata_candidate(url: str = URL) -> dict:
    fields = {
        "title": TITLE,
        "authors": [{"first_name": "Ada", "last_name": "Lovelace", "creator_type": "author"}],
        "date": "2024-02-03",
        "year": 2024,
        "doi": "10.5555/example.2024.001",
        "url": url,
        "publication_title": "Journal of Reproducible Examples",
        "volume": "3",
        "issue": "2",
        "pages": "10-20",
    }
    provenance = {
        "title": _provenance(url, "Title displayed on the publisher page."),
        "authors": _provenance(url, "Author byline displayed on the publisher page."),
        "date": _provenance(url, "Publication date displayed on the publisher page."),
        "doi": _provenance(url, "DOI displayed in the publication metadata."),
        "url": _provenance(url, "Canonical publication URL."),
        "publication_title": _provenance(url, "Journal title displayed in the publication details."),
        "volume": _provenance(url, "Volume displayed in the publication details."),
        "issue": _provenance(url, "Issue displayed in the publication details."),
        "pages": _provenance(url, "Page range displayed in the publication details."),
        "item_type": _provenance(url, "Source identifies this work as a journal article."),
    }
    return {
        "schema_version": "1.0",
        "input_url": url,
        "canonical_url": url,
        "status": "ready",
        "item_type": "journalArticle",
        "fields": fields,
        "field_provenance": provenance,
        "zotero_match": {"status": "no_match", "matches": []},
        "warnings": [],
    }

def normalized_candidate(url: str = URL) -> dict:
    c = metadata_candidate(url)
    return normalizer.normalize_candidate(c)

def _writer_existing(key: str = "EFGH2345", *, title: str = TITLE,
                     doi: str = "10.5555/example.2024.001",
                     url: str = "https://repository.example/other",
                     year: str = "2024", author: str = "Ada Lovelace") -> dict:
    first, _, last = author.partition(" ")
    return {
        "key": key,
        "data": {
            "key": key, "itemType": "journalArticle", "title": title,
            "DOI": doi, "url": url, "date": year,
            "creators": [{"creatorType": "author", "firstName": first, "lastName": last}],
        },
    }

class BibTeXSyncClient:
    def get_items_raw(self, item_keys):
        return [{"key": "ABCD2345", "data": {
            "itemType": "journalArticle", "title": TITLE, "creators": [],
        }}]

def sync_args(output: Path, *, write: bool = False, allow_generated_keys: bool = False,
              overwrite_existing: bool = False):
    return SimpleNamespace(
        command="sync-bib",
        item_key=["ABCD2345"],
        collection_key=None,
        all_items=False,
        allow_generated_keys=allow_generated_keys,
        output=str(output),
        overwrite_existing=overwrite_existing,
        write=write,
    )

class FinalWorkflowRegressionTests(unittest.TestCase):
    # Duplicate/title matching
    def test_title_match_normalizes_case_spacing_and_punctuation(self):
        candidate = {
            "title": "A TEST: Paper!",
            "DOI": "10.5555/candidate",
            "url": "https://publisher.example/candidate",
            "date": "2024",
            "creators": [{"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"}],
        }
        existing = [_writer_existing(title="a test paper", doi="10.5555/existing",
                                     url="https://repository.example/existing", year="2024")]
        match = writer._duplicate_match(candidate, existing)
        self.assertIsNotNone(match)
        self.assertEqual(match["status"], "possible_match")
        self.assertEqual(match["basis"], "title_year_first_author")

    def test_title_with_material_wording_difference_is_not_exact_match(self):
        candidate = {
            "title": "A Reproducible Test Paper: Revised Edition",
            "DOI": "10.5555/candidate",
            "url": "https://publisher.example/candidate",
            "date": "2024",
            "creators": [{"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"}],
        }
        existing = [_writer_existing(title=TITLE, doi="10.5555/existing",
                                     url="https://repository.example/existing", year="2024")]
        self.assertIsNone(writer._duplicate_match(candidate, existing))

    def test_exact_title_with_conflicting_author_requires_review(self):
        candidate = {
            "title": TITLE, "DOI": "10.5555/candidate",
            "url": "https://publisher.example/candidate", "date": "2024",
            "creators": [{"creatorType": "author", "firstName": "Grace", "lastName": "Hopper"}],
        }
        match = writer._duplicate_match(candidate, [_writer_existing(doi="10.5555/existing", year="2024")])
        self.assertEqual(match["status"], "possible_match")
        self.assertEqual(match["basis"], "exact_title")

    def test_exact_title_with_conflicting_year_requires_review(self):
        candidate = {
            "title": TITLE, "DOI": "10.5555/candidate",
            "url": "https://publisher.example/candidate", "date": "2025",
            "creators": [{"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"}],
        }
        match = writer._duplicate_match(candidate, [_writer_existing(doi="10.5555/existing", year="2024")])
        self.assertEqual(match["status"], "possible_match")
        self.assertEqual(match["basis"], "exact_title")

    # Metadata resolution and normalization
    def test_inaccessible_source_cannot_become_ready_solely_from_partial_metadata(self):
        c = metadata_candidate()
        c["status"] = "inaccessible"
        c["warnings"] = ["The supplied page could not be accessed."]
        resolved = resolver.resolve_payload([c])[0]
        self.assertEqual(resolved["status"], "needs_review")
        self.assertTrue(any("inaccessible" in warning for warning in resolved["warnings"]))

    def test_missing_title_is_insufficient_evidence(self):
        c = metadata_candidate()
        c["fields"].pop("title")
        c["field_provenance"].pop("title")
        resolved = resolver.resolve_payload([c])[0]
        self.assertEqual(resolved["status"], "insufficient_evidence")
        normalized = normalizer.normalize_candidate(resolved)
        self.assertEqual(normalized["status"], "insufficient_evidence")
        self.assertIn("missing_title", normalized["validation"]["blocking_issues"])

    def test_normalizer_accepts_common_bibliographic_item_types(self):
        expected = {
            "Journal Article": "journalArticle",
            "Report": "report",
            "Book": "book",
            "Conference Paper": "conferencePaper",
            "Webpage": "webpage",
        }
        for supplied, canonical in expected.items():
            with self.subTest(supplied=supplied):
                self.assertEqual(normalizer.normalize_item_type(supplied), canonical)

    def test_conflicting_high_priority_identifiers_remain_unresolved(self):
        first = metadata_candidate()
        second = metadata_candidate()
        second["fields"]["doi"] = "10.5555/a-different-work"
        second["field_provenance"]["doi"] = {
            "source_url": "https://doi.org/10.5555/a-different-work",
            "source_type": "doi_registry",
            "verification_status": "verified",
            "evidence": "Conflicting identifier in registry metadata.",
        }
        result = resolver.resolve_payload([first, second])[0]
        self.assertEqual(result["status"], "needs_review")
        self.assertTrue(any(conflict["field"] == "doi" for conflict in result["conflicts"]))

    # BibTeX synchronization, citation keys, conflicts, and atomic writes
    def test_sync_bib_preview_does_not_write_then_commit_writes_atomically(self):
        content = "@article{VerifiedKey2024, title={A Paper}, year={2024}}\n"
        meta = {
            "selected_count": 1, "exported_count": 1,
            "citation_key_mode": "verified Better BibTeX keys", "warnings": [],
        }
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "references.bib"
            with patch.object(cli_module, "export_records", return_value=(content, meta)):
                preview, _ = cli_module.run_command(sync_args(path), BibTeXSyncClient())
            self.assertFalse(preview["written"])
            self.assertFalse(path.exists())
            with patch.object(cli_module, "export_records", return_value=(content, meta)):
                committed, _ = cli_module.run_command(sync_args(path, write=True), BibTeXSyncClient())
            self.assertTrue(committed["written"])
            self.assertEqual(committed["added_keys"], ["VerifiedKey2024"])
            self.assertEqual(path.read_text(encoding="utf-8"), content)

    def test_sync_bib_refuses_generated_keys_without_explicit_acceptance(self):
        content = "@article{UnstableGenerated2024, title={A Paper}}\n"
        meta = {
            "selected_count": 1, "exported_count": 1,
            "citation_key_mode": "Zotero-generated export keys (not verified stable)",
            "warnings": ["Keys may change."],
        }
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "references.bib"
            with patch.object(cli_module, "export_records", return_value=(content, meta)):
                with self.assertRaises(common_module.SafetyError):
                    cli_module.run_command(sync_args(path, write=True), BibTeXSyncClient())
            self.assertFalse(path.exists())
            with patch.object(cli_module, "export_records", return_value=(content, meta)):
                result, warnings = cli_module.run_command(
                    sync_args(path, write=True, allow_generated_keys=True), BibTeXSyncClient()
                )
            self.assertTrue(result["written"])
            self.assertEqual(result["citation_key_mode"], meta["citation_key_mode"])
            self.assertTrue(any("may change" in warning for warning in warnings))
            self.assertTrue(path.exists())

    def test_sync_bib_conflicting_existing_key_preserves_file(self):
        existing = "@article{SameKey, title={Original}}\n"
        incoming = "@article{SameKey, title={Changed}}\n"
        meta = {
            "selected_count": 1, "exported_count": 1,
            "citation_key_mode": "verified Better BibTeX keys", "warnings": [],
        }
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "references.bib"
            path.write_text(existing, encoding="utf-8")
            with patch.object(cli_module, "export_records", return_value=(incoming, meta)):
                with self.assertRaises(common_module.WriteConflictError):
                    cli_module.run_command(sync_args(path, write=True), BibTeXSyncClient())
            self.assertEqual(path.read_text(encoding="utf-8"), existing)

    def test_atomic_write_failure_preserves_original_and_removes_temp_file(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "references.bib"
            path.write_text("ORIGINAL\n", encoding="utf-8")
            with patch.object(manuscript_module.os, "replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaises(common_module.LocalIOError):
                    manuscript_module._atomic_write(path, "REPLACEMENT\n", overwrite=True)
            self.assertEqual(path.read_text(encoding="utf-8"), "ORIGINAL\n")
            self.assertEqual(sorted(p.name for p in Path(td).iterdir()), ["references.bib"])

    def test_writer_reports_local_authorization_denial_without_claiming_success(self):
        client = writer_tests.FakeClient()
        client.create_items = Mock(side_effect=writer.SafetyError("Local Zotero authorization was denied."))
        plan = writer_tests.make_plan(writer_tests.make_plan_item())
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "plan.json"
            path.write_text(json.dumps(plan), encoding="utf-8")
            stdout = io.StringIO()
            stderr = io.StringIO()
            with patch.object(writer, "ZoteroClient", return_value=client), \
                 contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = writer.main([str(path), "--confirm", "--collection-key", COLLECTION_KEY])
        self.assertNotEqual(code, 0)
        error = json.loads(stderr.getvalue())
        self.assertFalse(error["writes_performed"])
        self.assertIn("authorization was denied", error["error"])
        client.create_items.assert_called_once()

    def test_partial_zotero_write_response_is_reported_per_item(self):
        client = writer_tests.FakeClient()
        client.create_items = Mock(return_value={
            "successful": {"0": {"key": "NEWKEY00", "data": {"key": "NEWKEY00"}}},
            "unchanged": {},
            "failed": {"1": {"message": "Zotero rejected the second synthetic record."}},
        })
        first = writer_tests.make_plan_item(index=0)
        second = writer_tests.make_plan_item(
            index=1, title="A Second Reproducible Test Paper",
            doi="10.5555/example.second", url="https://publisher.example/articles/second-paper",
        )
        result = writer._run(
            client, writer_tests.make_plan(first, second),
            writer_tests.args(confirm=True, collection_key=COLLECTION_KEY),
        )
        self.assertFalse(result["ok"])
        self.assertTrue(result["writes_performed"])
        self.assertEqual(result["created_count"], 1)
        self.assertEqual(result["failed_count"], 1)
        statuses = {row.get("input_index"): row.get("status") for row in result["items"]}
        self.assertEqual(statuses[0], "created")
        self.assertEqual(statuses[1], "failed")

    def test_uncertain_zotero_write_result_is_marked_for_manual_inspection(self):
        client = writer_tests.FakeClient()
        client.create_items = Mock(return_value={
            "successful": {}, "unchanged": {},
            "failed": {"batch_0": {
                "message": "Connection lost after submitting the request.",
                "outcome_uncertain": True,
            }},
        })
        result = writer._run(
            client, writer_tests.make_plan(writer_tests.make_plan_item()),
            writer_tests.args(confirm=True, collection_key=COLLECTION_KEY),
        )
        self.assertFalse(result["ok"])
        self.assertTrue(result["writes_performed"])
        self.assertTrue(result["outcome_uncertain"])
        self.assertTrue(any(row.get("status") == "outcome_unknown" for row in result["items"]))
        self.assertIn("Inspect Zotero before retrying", result["message"])

    # Plan failures and privacy guardrails
    def test_invalid_plan_input_fails_with_nonzero_exit_and_no_output(self):
        script = SCRIPTS / "ingestion_plan.py"
        with tempfile.TemporaryDirectory() as td:
            normalized = Path(td) / "normalized.json"
            output = Path(td) / "plan.json"
            normalized.write_text(json.dumps([normalized_candidate()]), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(script), str(normalized), "--collection-name", "Trade", "--output", str(output)],
                capture_output=True, text=True, cwd=str(ROOT),
            )
            self.assertEqual(proc.returncode, 3)
            self.assertFalse(output.exists())

    def test_orchestration_does_not_import_external_http_clients_or_call_urlopen(self):
        paths = [
            SCRIPTS / "ingest_urls.py",
            SCRIPTS / "metadata_resolve.py",
            SCRIPTS / "record_normalize.py",
            SCRIPTS / "style_profile.py",
            SCRIPTS / "ingestion_plan.py",
            SCRIPTS / "zotero_create_from_plan.py",
        ]
        forbidden_roots = {"requests", "httpx", "aiohttp"}
        for path in paths:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            imports = []
            calls = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imports.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imports.append(node.module)
                elif isinstance(node, ast.Call):
                    name = node.func.id if isinstance(node.func, ast.Name) else (
                        node.func.attr if isinstance(node.func, ast.Attribute) else ""
                    )
                    if name in {"urlopen", "requests", "get", "post", "put", "delete"}:
                        calls.append(name)
            self.assertFalse(any(name.split(".")[0] in forbidden_roots for name in imports), path.name)
            self.assertNotIn("urllib.request", imports, path.name)
            self.assertNotIn("urlopen", calls, path.name)
            source = path.read_text(encoding="utf-8").casefold()
            self.assertNotIn("api.zotero.org", source, path.name)

    def test_local_zotero_client_rejects_external_base_url(self):
        with self.assertRaises(common_module.SafetyError):
            zl.ZoteroClient(base_url="https://api.zotero.org/api/")

    # End-to-end: URL screening through a reviewable Zotero JSON proposal
    def test_end_to_end_url_to_review_plan_uses_mocks_and_never_writes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work_dir = root / "ingestion-run"
            candidates_path = root / "codex-candidates.json"
            candidates_path.write_text(json.dumps({"candidates": [metadata_candidate()]}), encoding="utf-8")
            screening = {
                "input_count": 1,
                "unique_valid_url_count": 1,
                "status_counts": {"no_match": 1},
                "quicksearch_calls": 1,
                "full_library_scan_used": False,
                "library_records_scanned": 0,
                "read_only": True,
                "records": [{
                    "index": 1, "input_url": URL, "normalized_url": URL,
                    "identifiers": {"doi": None, "isbn": None},
                    "status": "no_match", "matches": [], "reason": "No URL/identifier match.",
                    "next_action": "inspect_source",
                }],
            }
            screen_args = SimpleNamespace(
                url=[URL], urls_file=None, work_dir=str(work_dir),
                collection_key=COLLECTION_KEY, collection_name="International Trade",
                include_subcollections=False, bib_file=None, target_item_type=None,
            )
            with patch.object(ingest, "ZoteroClient", return_value=object()), \
                 patch.object(ingest, "screen_urls", return_value=screening):
                screened = ingest.run_screen(screen_args)
            self.assertEqual(screened["unresolved_unique_url_count"], 1)

            style_profile = {
                "schema_version": "1.0",
                "scope": {"mode": "collection", "collection_key": COLLECTION_KEY, "collection_path": "International Trade"},
                "target_item_type": "journalArticle",
                "zotero_native_profile": {
                    "item_type_counts": {"journalArticle": 5},
                    "by_item_type": {"journalArticle": {"record_count": 5, "field_frequency": {}}},
                },
                "better_bibtex_export_profile": {"status": "skipped_by_request", "profile": None},
                "supplied_bibtex_file_profile": {"status": "not_supplied", "profile": None},
                "relevant_comparators": {"journalArticle": {"record_count": 5}},
                "warnings": [],
            }
            real_run = subprocess.run

            def prepare_subprocess(command, **kwargs):
                if any(str(part).endswith("style_profile.py") for part in command):
                    output = Path(command[command.index("--output") + 1])
                    output.write_text(json.dumps(style_profile), encoding="utf-8")
                    return subprocess.CompletedProcess(command, 0, "", "")
                return real_run(command, **kwargs)

            prepare_args = SimpleNamespace(
                work_dir=str(work_dir), candidates=str(candidates_path), bib_file=None,
                target_item_type=None, collection_key=None, collection_name=None,
            )
            with patch.object(ingest.subprocess, "run", side_effect=prepare_subprocess):
                prepared = ingest.run_prepare(prepare_args)
            self.assertEqual(prepared["normalized_record_count"], 1)
            self.assertEqual(prepared["status"], "complete")

            preflight = {
                "ok": True, "operation": "zotero_create_from_plan", "dry_run": True,
                "writes_performed": False,
                "destination": {"type": "collection", "collection_key": COLLECTION_KEY, "collection_name": "International Trade"},
                "candidate_count": 1, "would_create_count": 1, "created_count": 0,
                "items": [{"input_index": 0, "title": TITLE, "status": "would_create"}],
                "message": "Mocked read-only preflight.",
            }

            def plan_subprocess(command, **kwargs):
                if any(str(part).endswith("zotero_create_from_plan.py") for part in command):
                    self.assertNotIn("--confirm", command)
                    return subprocess.CompletedProcess(command, 0, json.dumps(preflight), "")
                return real_run(command, **kwargs)

            with patch.object(ingest.subprocess, "run", side_effect=plan_subprocess):
                planned = ingest.run_plan(SimpleNamespace(work_dir=str(work_dir), no_review_proposals=False))

            self.assertEqual(planned["status"], "complete")
            self.assertFalse(planned["writes_performed"])
            plan = json.loads(Path(planned["plan_file"]).read_text(encoding="utf-8"))
            item = plan["items"][0]
            self.assertEqual(item["recommended_action"], "ready_to_create")
            self.assertIsNotNone(item["proposed_zotero_item"])
            self.assertIsNone(item["proposed_bibtex"])
            self.assertEqual(item["citation_key"]["status"], "not_requested")
            self.assertTrue(Path(planned["preflight_file"]).is_file())
            self.assertFalse(json.loads(Path(planned["preflight_file"]).read_text())["writes_performed"])

            # Exercise the separate explicit-approval writer using the actual plan
            # produced above, but with a fake Zotero client: no live records are touched.
            fake_zotero = writer_tests.FakeClient()
            committed = writer._run(
                fake_zotero, plan,
                writer_tests.args(confirm=True, collection_key=COLLECTION_KEY),
            )
            self.assertTrue(committed["ok"])
            self.assertTrue(committed["writes_performed"])
            self.assertEqual(committed["created_count"], 1)
            self.assertTrue(any(row.get("status") == "created" for row in committed["items"]))
            self.assertTrue(any(call[0] == "create_items" and call[2] is True for call in fake_zotero.calls))

if __name__ == "__main__":
    unittest.main()

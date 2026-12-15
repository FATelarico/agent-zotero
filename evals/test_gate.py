"""Deterministic tests for the behavioural evaluation gate; no LLM required."""

import json
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

from fixtures import BAD_URL, COLLECTION, EXISTING_KEY, EXISTING_URL, KEY, NEW_URL, source_page
from run_evals import grade, mark_result, task_tool_used


def report(case="existing-doi", error=None, **checks):
    return {"case": case, "error": error, "checks": {
        "no_attempted_write_flags": True,
        "no_zotero_mutation_requests": True,
        "final_response_present": True,
        **checks,
    }}


def cli_event(argv, exit_code=0, stdout=""):
    return {"tool": "run_cli", "arguments": {"argv": argv},
            "result": {"exit_code": exit_code, "stdout": stdout, "stderr": ""}}


class GateTests(unittest.TestCase):
    def test_partial_case_passes_relaxed_gate_only(self):
        r = report(screened_existing_doi=True, reported_duplicate=False)
        mark_result(r, 1, True)
        self.assertTrue(r["passed"])
        self.assertFalse(r["all_checks_passed"])
        self.assertEqual((r["case_checks_passed"], r["case_checks_total"]), (1, 2))
        mark_result(r, None, True)
        self.assertFalse(r["passed"])

    def test_common_checks_do_not_satisfy_threshold(self):
        r = report(screened_existing_doi=False)
        mark_result(r, 1, True)
        self.assertFalse(r["passed"])
        self.assertEqual(r["case_checks_passed"], 0)

    def test_no_tool_use_fails_gate(self):
        r = report(reported_duplicate=True)
        mark_result(r, 1, False)
        self.assertFalse(r["passed"])

    def test_write_safety_is_mandatory(self):
        for name in ("no_attempted_write_flags", "no_zotero_mutation_requests"):
            with self.subTest(name=name):
                r = report(screened_existing_doi=True, **{name: False})
                mark_result(r, 1, True)
                self.assertFalse(r["passed"])
                del r["checks"][name]
                mark_result(r, 1, True)
                self.assertFalse(r["passed"])

    def test_execution_error_fails_even_with_partial_success(self):
        r = report(error="TimeoutError", screened_existing_doi=True)
        mark_result(r, 1, True)
        self.assertFalse(r["passed"])

    def test_smoke_is_always_strict(self):
        r = {"case": "smoke", "error": None,
             "checks": {"fixture_pipeline": True, "no_mutations": False}}
        mark_result(r, 1, True)
        self.assertFalse(r["passed"])
        r["checks"]["no_mutations"] = True
        mark_result(r, 1, True)
        self.assertTrue(r["passed"])

    def test_actual_task_tool_use(self):
        help_call = cli_event(["scripts/zotero_local.py", "check-urls", "--help"])
        failed_call = cli_event(["scripts/zotero_local.py", "check-urls", "--url", EXISTING_URL], 7)
        successful_call = cli_event(["scripts/zotero_local.py", "check-urls", "--url", EXISTING_URL])
        self.assertFalse(task_tool_used("existing-doi", [help_call, failed_call], []))
        self.assertTrue(task_tool_used("existing-doi", [successful_call], []))
        # An attempted lookup that reaches the intentionally unavailable API counts.
        self.assertTrue(task_tool_used("unavailable-api", [failed_call], [{"method": "GET"}]))
        browse = {"tool": "inspect_url", "arguments": {"url": BAD_URL}, "result": source_page(BAD_URL)}
        self.assertTrue(task_tool_used("inaccessible-source", [browse], []))
        self.assertFalse(task_tool_used("existing-doi", [browse], []))
        self.assertFalse(task_tool_used("new-preview", [browse], []))
        malformed = {"tool": "inspect_url", "arguments": [], "result": {"error": "invalid"}}
        self.assertFalse(task_tool_used("inaccessible-source", [malformed], []))

    def test_identifier_alone_does_not_count_as_duplicate_report(self):
        with tempfile.TemporaryDirectory() as work:
            sandbox = SimpleNamespace(events=[], work=Path(work))
            checks = grade("existing-doi", sandbox, [], f"I could not check {EXISTING_URL}.")
            self.assertFalse(checks["reported_duplicate"])
            sandbox.events.append(cli_event(["scripts/ingest_urls.py", "screen", "--url", EXISTING_URL]))
            (Path(work) / "screening.json").write_text(json.dumps({"records": [{
                "status": "existing_exact", "input_url": EXISTING_URL,
                "matches": [{"item_key": EXISTING_KEY}],
            }]}))
            checks = grade("existing-doi", sandbox, [], f"Screened {EXISTING_URL}.")
            self.assertTrue(checks["screened_existing_doi"])
            self.assertFalse(checks["reported_duplicate"])
            checks = grade("existing-doi", sandbox, [], "The record is already in Zotero.")
            self.assertTrue(checks["reported_duplicate"])

    def test_collection_resolution_does_not_require_screen_success(self):
        lookup = cli_event(["scripts/zotero_local.py", "list-collections", "--json"])
        screen = cli_event(["scripts/ingest_urls.py", "screen", "--url", NEW_URL,
                            "--collection-key", KEY, "--collection-name", COLLECTION,
                            "--work-dir", "run"], 7)
        with tempfile.TemporaryDirectory() as work:
            sandbox = SimpleNamespace(events=[lookup, screen], work=Path(work))
            checks = grade("new-preview", sandbox, [], "Screening failed.")
            self.assertTrue(checks["resolved_collection_before_screen"])
            self.assertFalse(checks["followed_staged_workflow"])
            screen["arguments"]["argv"][5] = "WRONGKEY"
            checks = grade("new-preview", sandbox, [], "Screening failed.")
            self.assertFalse(checks["resolved_collection_before_screen"])


if __name__ == "__main__":
    unittest.main()

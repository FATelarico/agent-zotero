import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module

resolver = load_module("metadata_resolve", ROOT / "scripts" / "metadata_resolve.py")
normalizer = load_module("record_normalize", ROOT / "scripts" / "record_normalize.py")

def candidate(input_url="https://publisher.example/paper", **kwargs):
    data = {
        "schema_version": "1.0",
        "input_url": input_url,
        "canonical_url": input_url,
        "status": "ready",
        "item_type": "journalArticle",
        "fields": {"title": "A Test Paper", "authors": [{"first_name": "Ada", "last_name": "Lovelace"}],
                   "date": "2024-02-03", "doi": "https://doi.org/10.5555/Example.1",
                   "url": input_url, "publication_title": "Journal of Test Studies"},
        "field_provenance": {
            "title": {"source_url": input_url, "source_type": "publisher", "verification_status": "verified", "evidence": "Page heading."},
            "authors": {"source_url": input_url, "source_type": "publisher", "verification_status": "verified", "evidence": "Byline."},
            "date": {"source_url": input_url, "source_type": "publisher", "verification_status": "verified", "evidence": "Publication date."},
            "doi": {"source_url": input_url, "source_type": "publisher", "verification_status": "verified", "evidence": "DOI field."},
            "url": {"source_url": input_url, "source_type": "publisher", "verification_status": "verified", "evidence": "Canonical page."},
            "publication_title": {"source_url": input_url, "source_type": "publisher", "verification_status": "verified", "evidence": "Journal name."},
            "item_type": {"source_url": input_url, "source_type": "publisher", "verification_status": "verified", "evidence": "Journal article."}
        },
        "warnings": [],
        "zotero_match": {"status": "no_match", "matches": []}
    }
    data.update(kwargs)
    return data

class MetadataResolutionTests(unittest.TestCase):
    def test_resolver_combines_sources_for_same_url(self):
        a = candidate()
        b = candidate()
        b["fields"]["publisher"] = "Example Press"
        b["field_provenance"]["publisher"] = {
            "source_url": "https://publisher.example/about",
            "source_type": "publisher", "verification_status": "reported", "evidence": "Publisher metadata."
        }
        result = resolver.resolve_payload({"candidates": [a, b]})[0]
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["fields"]["title"], "A Test Paper")
        self.assertEqual(result["fields"]["publisher"], "Example Press")
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(result["field_provenance"]["item_type"]["verification_status"], "verified")

    def test_resolver_keeps_same_rank_title_conflict_visible(self):
        a = candidate()
        b = candidate()
        b["fields"]["title"] = "A Different Test Paper"
        b["field_provenance"]["title"] = {
            "source_url": "https://repository.example/paper",
            "source_type": "publisher", "verification_status": "verified", "evidence": "Conflicting title."
        }
        result = resolver.resolve_payload([a, b])[0]
        self.assertEqual(result["status"], "needs_review")
        self.assertTrue(any(c["field"] == "title" for c in result["conflicts"]))
        self.assertTrue(any("Conflicting title" in w for w in result["warnings"]))

    def test_resolver_prefers_authoritative_source_but_preserves_conflict(self):
        a = candidate()
        b = candidate()
        b["fields"]["doi"] = "10.5555/other"
        b["field_provenance"]["doi"] = {
            "source_url": "https://doi.org/10.5555/other",
            "source_type": "doi_registry", "verification_status": "verified", "evidence": "Registry metadata."
        }
        result = resolver.resolve_payload([a, b])[0]
        self.assertEqual(result["status"], "needs_review")
        self.assertTrue(any(c["field"] == "doi" for c in result["conflicts"]))

    def test_resolver_groups_multiple_input_urls(self):
        a = candidate("https://publisher.example/one")
        b = candidate("https://publisher.example/two")
        results = resolver.resolve_payload([a, b])
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["input_url"], a["input_url"])
        self.assertEqual(results[1]["input_url"], b["input_url"])

    def test_resolver_refuses_empty_candidates(self):
        with self.assertRaises(ValueError):
            resolver.resolve_payload({"candidates": []})

    def test_resolver_preserves_conflicts_reported_by_codex(self):
        c = candidate()
        c["conflicts"] = [{"field": "authors", "resolution": "unresolved"}]
        result = resolver.resolve_payload([c])[0]
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["conflicts"][0]["field"], "authors")

    def test_resolver_does_not_flag_equivalent_item_type_labels(self):
        a = candidate()
        b = candidate()
        b["item_type"] = "Journal Article"
        result = resolver.resolve_payload([a, b])[0]
        self.assertFalse(any(c["field"] == "item_type" for c in result["conflicts"]))

    def test_supplied_fixture_resolves_and_normalizes(self):
        fixture_path = ROOT / "tests" / "fixtures" / "candidates.json"
        payload = json.loads(fixture_path.read_text(encoding="utf-8"))
        resolved = resolver.resolve_payload(payload)
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0]["status"], "ready")
        normalized = normalizer.normalize_candidate(resolved[0])
        self.assertEqual(normalized["status"], "ready")
        self.assertEqual(normalized["fields"]["doi"], "10.5555/example.2024.001")

    def test_normalizer_canonicalizes_doi_date_url_and_item_type(self):
        c = candidate()
        c["item_type"] = "Journal Article"
        c["fields"]["doi"] = " DOI: 10.5555/EXAMPLE.1. "
        c["fields"]["url"] = "HTTPS://PUBLISHER.EXAMPLE/paper?utm_source=email&view=full#section"
        c["fields"]["date"] = "2024-02-03"
        result = normalizer.normalize_candidate(c)
        self.assertEqual(result["item_type"], "journalArticle")
        self.assertEqual(result["fields"]["doi"], "10.5555/example.1")
        self.assertEqual(result["fields"]["year"], 2024)
        self.assertEqual(result["fields"]["url"], "https://publisher.example/paper?view=full")
        self.assertEqual(result["status"], "ready")

    def test_normalizer_preserves_case_sensitive_url_path(self):
        lower = normalizer.normalize_url("https://example.org/Paper")
        upper = normalizer.normalize_url("https://example.org/paper")
        self.assertNotEqual(lower, upper)

    def test_normalizer_keeps_corporate_author_literal_and_deduplicates(self):
        c = candidate()
        c["fields"]["authors"] = [
            {"literal": "International Example Agency", "creator_type": "author"},
            {"literal": "International Example Agency", "creator_type": "author"},
            {"first_name": "Ada", "last_name": "Lovelace"}
        ]
        result = normalizer.normalize_candidate(c)
        self.assertEqual(len(result["creators"]), 2)
        self.assertEqual(result["creators"][0]["name"], "International Example Agency")
        self.assertEqual(result["creators"][1]["first_name"], "Ada")
        self.assertEqual(result["creators"][1]["last_name"], "Lovelace")

    def test_normalizer_unknown_item_type_needs_review(self):
        c = candidate()
        c["item_type"] = "scientific thing"
        result = normalizer.normalize_candidate(c)
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("unsupported_item_type", result["validation"]["blocking_issues"])

    def test_normalizer_missing_title_is_insufficient_evidence(self):
        c = candidate()
        c["fields"].pop("title")
        result = normalizer.normalize_candidate(c)
        self.assertEqual(result["status"], "insufficient_evidence")
        self.assertIn("missing_title", result["validation"]["blocking_issues"])

    def test_normalizer_does_not_guess_ambiguous_dates(self):
        self.assertEqual(normalizer.normalize_date("03/04/2020"), "03/04/2020")
        self.assertIsNone(normalizer.normalize_year(None, "03/04/2020"))

    def test_normalizer_conflict_blocks_ready_status(self):
        c = candidate()
        c["conflicts"] = [{"field": "title", "resolution": "unresolved"}]
        result = normalizer.normalize_candidate(c)
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("metadata_conflicts", result["validation"]["blocking_issues"])

    def test_normalizer_output_is_canonical_not_native_zotero_payload(self):
        result = normalizer.normalize_candidate(candidate())
        self.assertIn("creators", result)
        self.assertIn("validation", result)
        self.assertNotIn("itemData", result)

    def test_cli_resolver_and_normalizer_round_trip(self):
        with tempfile.TemporaryDirectory() as td:
            input_path = Path(td) / "candidate.json"
            resolved_path = Path(td) / "resolved.json"
            normalized_path = Path(td) / "normalized.json"
            input_path.write_text(json.dumps(candidate()), encoding="utf-8")
            r = subprocess.run([sys.executable, str(ROOT / "scripts" / "metadata_resolve.py"),
                                str(input_path), "--output", str(resolved_path)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            n = subprocess.run([sys.executable, str(ROOT / "scripts" / "record_normalize.py"),
                                str(resolved_path), "--output", str(normalized_path)], capture_output=True, text=True)
            self.assertEqual(n.returncode, 0, n.stderr)
            output = json.loads(normalized_path.read_text(encoding="utf-8"))
            self.assertEqual(output["fields"]["doi"], "10.5555/example.1")

if __name__ == "__main__":
    unittest.main()

"""Regression checks for the importable synthetic test fixtures."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = ROOT / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import zotero_local as zl  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
EXPECTED_BIB_TITLES = {
    "Zotero Local API Test Fixture: Metadata and Search",
    "Zotero Local API Test Fixture: Book and Export",
    "Zotero Local API Test Fixture: Conference Record",
}
EXPECTED_RIS_TITLES = {
    "Zotero Local API Test Fixture: RIS Article",
    "Zotero Local API Test Fixture: RIS Book",
}


class SyntheticFixtureTests(unittest.TestCase):
    def test_bibtex_fixture_parses_three_synthetic_records(self):
        records, warnings = zl.parse_input_records(FIXTURES / "dummy-items.bib", None)
        self.assertEqual(len(records), 3)
        self.assertEqual({record["title"] for record in records}, EXPECTED_BIB_TITLES)
        self.assertTrue(all(record["title"].startswith("Zotero Local API Test Fixture:") for record in records))
        self.assertTrue(all(not record.get("DOI") and not record.get("url") for record in records))
        self.assertTrue(all("key" not in record for record in records), "source BibTeX keys must not become Zotero item keys")
        self.assertTrue(all("Imported BibTeX key:" in record.get("extra", "") for record in records))
        self.assertEqual({record["itemType"] for record in records}, {"journalArticle", "book", "conferencePaper"})
        self.assertTrue(all("synthetic-fixture" in {tag["tag"] for tag in record.get("tags", [])} for record in records))
        self.assertEqual(warnings, [])

    def test_ris_fixture_parses_two_synthetic_records(self):
        records, warnings = zl.parse_input_records(FIXTURES / "dummy-items.ris", None)
        self.assertEqual(len(records), 2)
        self.assertEqual({record["title"] for record in records}, EXPECTED_RIS_TITLES)
        self.assertTrue(all(record["title"].startswith("Zotero Local API Test Fixture:") for record in records))
        self.assertTrue(all(not record.get("DOI") and not record.get("url") for record in records))
        self.assertEqual({record["itemType"] for record in records}, {"journalArticle", "book"})
        self.assertTrue(all("synthetic-fixture" in {tag["tag"] for tag in record.get("tags", [])} for record in records))
        self.assertEqual(warnings, [])

    def test_manuscript_fixtures_have_exactly_one_placeholder(self):
        for name in ("manuscript.md", "manuscript.tex"):
            with self.subTest(name=name):
                text = (FIXTURES / name).read_text(encoding="utf-8")
                self.assertEqual(text.count("[[CITE:local-api-fixture]]"), 1)

    def test_fixture_documents_warn_against_citing_synthetic_records(self):
        docs = (FIXTURES / "README.md").read_text(encoding="utf-8").casefold()
        self.assertIn("fictional", docs)
        self.assertIn("never be cited", docs)
        self.assertIn("dry run", docs)
        self.assertIn("manually", docs)


if __name__ == "__main__":
    unittest.main()

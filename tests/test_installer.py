"""Offline installer tests using a synthetic skill, never a real Zotero library."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("bash"), "installer requires bash")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "checkout"
        self.source.mkdir()
        for name in ("scripts", "references", "schemas", "tests"):
            (self.source / name).mkdir()
        for name, content in (("SKILL.md", "---\nname: agent-zotero\n---\n"),
                              ("README.md", "test\n"), ("LICENSE", "test\n"),
                              ("scripts/zotero_local.py", "#!/usr/bin/env python3\n")):
            (self.source / name).write_text(content, encoding="utf-8")
        (self.source / "scripts/__pycache__").mkdir()
        (self.source / "scripts/__pycache__/dummy.pyc").write_bytes(b"not bytecode")
        shutil.copy2(ROOT / "agent-zotero.sh", self.source / "agent-zotero.sh")
        self.runner = self.source / "tests/run_local_tests.sh"
        self.runner.write_text('#!/bin/sh\nset -eu\n'
                               'test "$ZOTERO_LOCAL_INTEGRATION" = 0\n'
                               'test "$ZOTERO_LOCAL_WRITE_INTEGRATION" = 0\n', encoding="utf-8")
        self.target = self.root / "skills" / "agent-zotero"

    def install(self, target=None):
        env = os.environ.copy()
        env.update(PYTHON=sys.executable, ZOTERO_LOCAL_INTEGRATION="1",
                   ZOTERO_LOCAL_WRITE_INTEGRATION="1")
        return subprocess.run(["bash", str(self.source / "agent-zotero.sh"), str(target or self.target)],
                              env=env, capture_output=True, text=True)

    def test_install_and_update_with_full_backup(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.target / "SKILL.md").is_file())
        self.assertFalse((self.target / "scripts/__pycache__").exists())
        (self.target / "custom.txt").write_text("preserve me", encoding="utf-8")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        backups = list(self.target.parent.glob("agent-zotero.backup-*.tar.gz"))
        self.assertEqual(len(backups), 1)
        with tarfile.open(backups[0]) as archive:
            self.assertEqual(archive.extractfile("agent-zotero/custom.txt").read(), b"preserve me")
        self.assertFalse((self.target / "custom.txt").exists())

    def test_failed_tests_leave_existing_installation_unchanged(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.target / "custom.txt").write_text("old", encoding="utf-8")
        self.runner.write_text("#!/bin/sh\nexit 9\n", encoding="utf-8")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.target / "custom.txt").read_text(encoding="utf-8"), "old")
        self.assertEqual(list(self.target.parent.glob("*.tar.gz")), [])

    def test_rejects_noncanonical_target(self):
        result = self.install(self.root / "wrong-name")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "wrong-name").exists())

    def test_rejects_unrelated_existing_directory(self):
        self.target.mkdir(parents=True)
        (self.target / "unrelated.txt").write_text("keep", encoding="utf-8")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.target / "unrelated.txt").is_file())

#!/usr/bin/env python3
"""Generate a binary-inclusive corrective Git patch for Agent Zotero cd55456.

Run from the repository. The current checkout and index are not edited.
Stdout is the patch; diagnostics and optional tests go to stderr.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

BASE = "cd554567ed232a99a001e9b64215bf0872e9e874"

INSTALLER = r'''#!/usr/bin/env bash
set -euo pipefail

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
exec "${PYTHON:-python3}" - "$ROOT" "$@" <<'PY_INSTALL'
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile


def main():
    if len(sys.argv) > 3 or (len(sys.argv) == 3 and sys.argv[2] in {"-h", "--help"}):
        print("Usage: bash agent-zotero.sh [path/to/agent-zotero]")
        return 0 if len(sys.argv) == 3 else 2
    source = Path(sys.argv[1]).resolve()
    requested = Path(sys.argv[2]).expanduser() if len(sys.argv) == 3 else Path.home() / ".agents/skills/agent-zotero"
    if requested.name != "agent-zotero":
        raise ValueError("The installation directory must be named agent-zotero.")
    target = requested.parent.resolve() / requested.name
    if target.is_symlink() or (target.exists() and not target.is_dir()):
        raise ValueError(f"Refusing a symlink or non-directory target: {target}")
    if source == target or source in target.parents or target in source.parents:
        raise ValueError("The source and installation directories must not overlap.")
    def validate_existing():
        if target.is_symlink() or (target.exists() and not target.is_dir()):
            raise ValueError(f"Refusing a symlink or non-directory target: {target}")
        if target.exists():
            skill_file = target / "SKILL.md"
            if skill_file.is_symlink() or not skill_file.is_file():
                raise ValueError(f"Refusing to replace a directory without a regular SKILL.md: {target}")
            if not re.search(r"(?m)^name: (?:agent-zotero|zotero-local-api|local-zotero-api)$", skill_file.read_text(encoding="utf-8")):
                raise ValueError(f"Refusing to replace an unrelated skill: {target}")

    validate_existing()
    if not re.search(r"(?m)^name: agent-zotero$", (source / "SKILL.md").read_text(encoding="utf-8")):
        raise ValueError("The source skill must declare name: agent-zotero.")

    target.parent.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix=".agent-zotero-install-", dir=target.parent))
    stage = workspace / "agent-zotero"
    previous = workspace / "previous"
    backup = None
    try:
        stage.mkdir()
        for name in ("SKILL.md", "README.md", "LICENSE", "agent-zotero.sh"):
            shutil.copy2(source / name, stage / name)
        for name in ("scripts", "references", "schemas", "tests"):
            shutil.copytree(source / name, stage / name, symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "*.orig", ".pytest_cache"))
        # ZIP extractors need not preserve executable bits.
        for path in [stage / "agent-zotero.sh", stage / "tests/run_local_tests.sh", *(stage / "scripts").glob("*.py")]:
            if path.is_file() and not path.is_symlink():
                path.chmod(path.stat().st_mode | 0o111)

        env = os.environ.copy()
        env.update(PYTHON=sys.executable, PYTHONDONTWRITEBYTECODE="1",
                   ZOTERO_LOCAL_INTEGRATION="0", ZOTERO_LOCAL_WRITE_INTEGRATION="0")
        print("Running offline tests on the staged installation...", flush=True)
        subprocess.run(["bash", "tests/run_local_tests.sh"], cwd=stage, env=env, check=True)

        validate_existing()
        if target.exists():
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            backup = target.with_name(f"{target.name}.backup-{stamp}.tar.gz")
            # A tar archive beside the skill cannot be discovered as another skill.
            fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as handle:
                    with tarfile.open(fileobj=handle, mode="w:gz", dereference=False) as archive:
                        archive.add(target, arcname=target.name)
            except BaseException:
                backup.unlink(missing_ok=True)
                raise
            print(f"Backup: {backup}", flush=True)
            os.replace(target, previous)
        try:
            os.replace(stage, target)
        except BaseException:
            if previous.exists() and not target.exists():
                os.replace(previous, target)
            raise
        if previous.exists():
            shutil.rmtree(previous)
        print(f"Installed: {target}")
        print("Refresh the agent session to discover the skill.")
        return 0
    finally:
        # Never delete the previous installation if a rollback itself failed.
        if previous.exists():
            print(f"Previous installation retained at: {previous}", file=sys.stderr)
        else:
            shutil.rmtree(workspace)


try:
    raise SystemExit(main())
except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError) as exc:
    print(f"Installation failed: {exc}", file=sys.stderr)
    raise SystemExit(1)
PY_INSTALL
'''

INSTALLER_TEST = r'''"""Offline installer tests using a synthetic skill, never a real Zotero library."""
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
'''

RESTORED_GUIDANCE = '''
### Rules for library, bibliography, and manuscript operations

- Use the default unpaginated Local API reads for full-library scans; the helper falls back to pagination when a response is incomplete. Use bounded reads only when the task requires them. Retrieve selected item keys in batches of up to 50, validating keys, retaining the requested order, and reporting missing items.
- Search bibliographic metadata on top-level items. For citation selection, prefer an explicit item key or exact DOI; an exact normalized title must identify a single record. Do not select a citation from an ambiguous title or author match. Report whether evidence came from metadata, an abstract, or indexed full text.
- Zotero item keys and citation keys are distinct. Prefer verified Better BibTeX keys. Standard Zotero BibTeX export keys are generated and may change; use `--allow-generated-keys` for `sync-bib` or `--allow-generated-key` for `insert-citation` only with the user's explicit acceptance. Never invent keys.
- Preview `sync-bib` and `insert-citation` and obtain approval of the exact paths, records, keys, and placeholder before `--write`. When a manuscript uses `references.bib`, synchronize it first if necessary and pass `--bib-file references.bib` to verify the key before inserting the citation. Replace exactly one placeholder. Bibliography synchronization preserves unrelated entries and refuses conflicting same-key content unless `--overwrite-existing` is explicitly authorized.
- `export` protects existing output files unless `--overwrite` is authorized. `import-records` previews BibTeX/RIS imports; review the records, skipped duplicates, and exact destination before `--confirm`. The command creates new records only and requires Zotero's own local write authorization. Check per-record success, unchanged, and failed results rather than treating HTTP success as proof of a complete import.
- Read `references/usage.md` for exact commands and flags. Do not simulate unavailable endpoints, citation keys, or extension features.

'''


def git(repo: Path, *args: str, **kwargs):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, **kwargs)


def replace_once(text: str, old: str, new: str, path: str) -> str:
    if text.count(old) != 1:
        raise RuntimeError(f"Expected exactly one occurrence in {path}: {old[:120]!r}")
    return text.replace(old, new, 1)


def write(path: Path, text: str):
    path.write_text(text, encoding="utf-8")


def edit(root: Path):
    known = ("README.md", "SKILL.md", "references/usage.md", "tests/README.md",
             "tests/test_zotero_local.py", "scripts/ingest_urls.py")
    for name in known:
        path = root / name
        text = path.read_text(encoding="utf-8")
        if not re.search(r"zotero-local-api|local-zotero-api", text):
            raise RuntimeError(f"Expected legacy name in {name}")
        write(path, re.sub(r"zotero-local-api|local-zotero-api", "agent-zotero", text))

    p = root / "README.md"
    s = p.read_text(encoding="utf-8")
    edits = [
        ("coordinates the deduplication of URLs, the reconciliation/normalisation of metadata, the profiling of the 'style' of a collection, the ingestion plans, and read-only runs.",
         "coordinates URL duplicate screening, metadata reconciliation and normalization, collection style profiling, ingestion planning, and read-only preflight."),
        ("- `schemas/metadata-candidate.schema.json` — schema for provenance-aware metadata candidates.",
         "    - `metadata_resolve.py` — reconciles provenance-aware metadata candidates offline.\n    - `record_normalize.py` — normalizes and validates resolved metadata offline.\n- `schemas/metadata-candidate.schema.json` — schema for provenance-aware metadata candidates.\n- `schemas/normalized-record.schema.json` — schema for normalized intermediate records."),
        ("    - `FINAL_TEST_COVERAGE.md` — AI-generated file documenting regression, integration, and ingestion workflow test coverage.",
         "    - [`FINAL_TEST_COVERAGE.md`](tests/FINAL_TEST_COVERAGE.md) — documents regression, integration, and ingestion workflow test coverage."),
        ("Unzip the archive, then run the following from the directory containing the extracted `agent-zotero` folder:",
         "For a new installation, unzip the archive (or clone the repository), then run the following from the directory containing the `agent-zotero` folder:"),
        ('mkdir -p "$HOME/.agents/skills"\ncp -R agent-zotero "$HOME/.agents/skills/agent-zotero"\npython3 "$HOME/.agents/skills/agent-zotero/scripts/zotero_local.py" diagnose --json',
         'SKILL_ROOT="$HOME/.agents/skills/agent-zotero"\nmkdir -p "$HOME/.agents/skills"\nif [ -e "$SKILL_ROOT" ] || [ -L "$SKILL_ROOT" ]; then\n    printf \'%s\\n\' "Installation already exists; use the installer to update it." >&2\nelse\n    cp -R agent-zotero "$SKILL_ROOT" &&\n        python3 "$SKILL_ROOT/scripts/zotero_local.py" diagnose --json\nfi'),
        ("If a directory with this name already exists, back it up or inspect it before copying over it.",
         "Use the installer below for updates rather than copying into an existing installation."),
        ("Alternatively, starting in v. 1.0.3, use the installer by running:",
         "Alternatively, from the extracted skill or repository directory, run the installer:"),
        ('bash ./agent-zotero.sh "$HOME/.agents/skills/agent-zotero" # or a project\'s own skill directory',
         'bash ./agent-zotero.sh "$HOME/.agents/skills/agent-zotero"'),
        ("The script also runs the offline test suite and, if updating an existing installation, creates a timestamped backup.",
         "The installer also accepts a project-local destination named `agent-zotero`. It runs the offline test suite on a staged copy before replacing an installation and retains a timestamped full backup as a `.tar.gz` archive beside the destination. Local modifications are retained in the backup, not merged into the new installation.\n\nIf you previously installed the skill under `zotero-local-api`, move that installation outside the agent's skill discovery paths (keeping a backup) before installing `agent-zotero`. The installer does not automatically migrate or remove the old directory."),
        ("Ingestion-plan generation is offline and does not query or modify Zotero.",
         "The standalone `ingestion_plan.py` is offline and does not query or modify Zotero."),
        ("The URL-ingestion workflow coordinated by `ingest_urls.py` also performs a read-only run when generating the ingestion plan during which source-page inspection is performed using the browsing tools available in the agent runtime.",
         "The coordinated `ingest_urls.py plan` stage additionally performs read-only preflight against the local Zotero API. Source-page inspection occurs separately, between screening and metadata preparation, using the browsing tools available in the agent runtime."),
        ("An optional live write test is included in a dedicated (and isolated) test collection, whereas the offline test suite and the read-only integration test do not attempt to edit the Zotero library.",
         "The default and read-only integration tests do not create or modify Zotero records. A separately gated live write test creates one persistent synthetic record in a verified dedicated test collection. See [`tests/README.md`](tests/README.md) for the required opt-ins and cleanup instructions."),
        ("Review `normalized.json` against `style-profile.json` and refine the normalized metadata where supported by the available evidence.",
         "   Review `normalized.json` against `style-profile.json` and refine the normalized metadata where supported by the available evidence."),
        ("4. Run `scripts/ingestion_plan.py` with normalized record JSON, optional duplicate-screening JSON, optional style-profile JSON, and the intended destination. Review each record's recommended action, matches, field provenance, conflicts, validation, warnings, proposed Zotero item, proposed  citation keys (BibTeX keys can only be created after the entries are added to the library).",
         "4. Run `scripts/ingestion_plan.py` with normalized record JSON, optional duplicate-screening JSON, optional style-profile JSON, and the intended destination. Use `--zotero-only` for this workflow. Review each record's recommended action, matches, field provenance, conflicts, validation, warnings, and proposed Zotero item."),
        ("Only `ready_to_create` records are eligible for the later write stage;", "   Only `ready_to_create` records are eligible for the later write stage;"),
    ]
    for old, new in edits:
        s = replace_once(s, old, new, str(p))
    s = re.sub(r"\n{3,}(?=> \[!NOTE\])", "\n\n", s)
    s = s.rstrip() + "\n\nThe coordinated URL-ingestion workflow does not generate BibTeX drafts or citation keys. Verified Better BibTeX citation keys remain distinct from Zotero item keys and can be retrieved separately after creation when the extension provides them. The standalone planner can still produce explicitly labeled, unverified BibTeX/key proposals when `--zotero-only` is omitted.\n"
    write(p, s)

    p = root / "SKILL.md"
    s = p.read_text(encoding="utf-8")
    s = replace_once(s, 'logo: "logo.png"\n', '', str(p))
    s = replace_once(s, '# Zotero Local API\n', '# Agent Zotero\n', str(p))
    s = replace_once(s, '## End-to-end URL workflow',
                     'Run the commands below from the installed skill directory (normally `$HOME/.agents/skills/agent-zotero`); use the actual path reported by skill discovery if it differs.\n\n## End-to-end URL workflow', str(p))
    s = replace_once(s, '## Troubleshooting and tests', RESTORED_GUIDANCE + '## Troubleshooting and tests', str(p))
    s = replace_once(s, 'Live integration tests are opt-in. Never import synthetic fixtures into a real collection automatically.',
                     'Live integration tests are opt-in. The separately gated live write test creates one persistent synthetic record only in a verified dedicated test collection; see `tests/README.md`. Never import synthetic fixtures into a real collection automatically.', str(p))
    write(p, s)

    p = root / "tests/test_zotero_local.py"
    s = p.read_text(encoding="utf-8")
    s = replace_once(s, 'self.assertIn("name: agent-zotero", frontmatter)', 'self.assertRegex(frontmatter, r"(?m)^name: agent-zotero$")', str(p))
    write(p, s)

    # Put the write-test warning before the test run rather than after it.
    p = root / "tests/run_local_tests.sh"
    s = p.read_text(encoding="utf-8")
    warning = 'if [ "${ZOTERO_LOCAL_WRITE_INTEGRATION:-0}" = "1" ]; then\n  printf \'%s\\n\' \'WARNING: opt-in live WRITE test enabled. Exactly one synthetic record may be created and left in the configured dedicated test collection.\'\nelse\n  printf \'%s\\n\' \'Live Zotero write test skipped. Set ZOTERO_LOCAL_WRITE_INTEGRATION=1 plus the documented collection safeguards to enable it.\'\nfi'
    s = replace_once(s, warning, '', str(p))
    s = replace_once(s, 'cd "$ROOT"\n', 'cd "$ROOT"\n\n' + warning + '\n', str(p))
    write(p, s.rstrip() + '\n')

    # Make the documented read-only opt-in an actual prerequisite for live writes.
    p = root / "tests/test_local_write_integration.py"
    s = p.read_text(encoding="utf-8")
    s = replace_once(s, 'ENABLED = os.environ.get("ZOTERO_LOCAL_WRITE_INTEGRATION") == "1"',
                     'ENABLED = (os.environ.get("ZOTERO_LOCAL_INTEGRATION") == "1"\n           and os.environ.get("ZOTERO_LOCAL_WRITE_INTEGRATION") == "1")', str(p))
    s = replace_once(s, 'set ZOTERO_LOCAL_WRITE_INTEGRATION=1 plus the dedicated test-collection acknowledgement to enable live writes',
                     'set both integration flags to 1 plus the dedicated test-collection acknowledgement to enable live writes', str(p))
    write(p, s)
    p = root / "tests/run_local_tests.sh"
    s = p.read_text(encoding="utf-8")
    s = replace_once(s, 'if [ "${ZOTERO_LOCAL_WRITE_INTEGRATION:-0}" = "1" ]; then',
                     'if [ "${ZOTERO_LOCAL_INTEGRATION:-0}" = "1" ] && [ "${ZOTERO_LOCAL_WRITE_INTEGRATION:-0}" = "1" ]; then', str(p))
    s = replace_once(s, 'Set ZOTERO_LOCAL_WRITE_INTEGRATION=1 plus the documented collection safeguards to enable it.',
                     'Set both integration flags to 1 plus the documented collection safeguards to enable it.', str(p))
    write(p, s)

    # Add a new installer only if absent from the pinned revision.
    for name, content in (("agent-zotero.sh", INSTALLER), ("tests/test_installer.py", INSTALLER_TEST)):
        path = root / name
        if path.exists():
            raise RuntimeError(f"Unexpected existing file in base: {name}")
        write(path, content)
    (root / "agent-zotero.sh").chmod(0o755)

    p = root / ".gitignore"
    existing = p.read_text(encoding="utf-8") if p.exists() else ""
    patterns = ["__pycache__/", "*.py[cod]", ".pytest_cache/", "*.orig"]
    missing = [line for line in patterns if line not in existing.splitlines()]
    if missing:
        write(p, (existing.rstrip() + "\n\n" if existing.strip() else "") + "# Generated Python and patch artifacts\n" + "\n".join(missing) + "\n")

    # Remove generated Python bytecode from version control, including binary blobs.
    paths = git(root, "ls-files", "-z", stdout=subprocess.PIPE).stdout.split(b"\0")
    generated = [os.fsdecode(x) for x in paths if x and (Path(os.fsdecode(x)).suffix in {".pyc", ".pyo"} or "__pycache__" in Path(os.fsdecode(x)).parts)]
    if generated:
        git(root, "rm", "--", *generated, stdout=sys.stderr)
    print(f"Removed {len(generated)} tracked generated files from the proposed tree.", file=sys.stderr)

    # Audit other text files for legacy names. Do not silently rewrite external references.
    for raw in paths:
        if not raw:
            continue
        name = os.fsdecode(raw)
        if name in known or name in generated:
            continue
        path = root / name
        if path.suffix not in {".md", ".py", ".sh", ".yaml", ".yml", ".json", ".toml", ".txt"} or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if re.search(r"zotero-local-api|local-zotero-api", line):
                print(f"Review remaining legacy-name reference {name}:{i}: {line}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-tests", action="store_true", help="Generate and validate the patch without running the repository's offline tests.")
    args = parser.parse_args()
    repo = Path(git(Path.cwd(), "rev-parse", "--show-toplevel", stdout=subprocess.PIPE, text=True).stdout.strip())
    git(repo, "cat-file", "-e", BASE + "^{commit}")
    env = os.environ.copy()
    # Never allow local Zotero requests or writes during verification, even when
    # the caller happens to have enabled integration tests in their shell.
    env.update(PYTHONDONTWRITEBYTECODE="1", ZOTERO_LOCAL_INTEGRATION="0", ZOTERO_LOCAL_WRITE_INTEGRATION="0", PYTHON=sys.executable)
    with tempfile.TemporaryDirectory(prefix="agent-zotero-patch-") as temp:
        worktree = Path(temp) / "checkout"
        git(repo, "-c", "core.hooksPath=/dev/null", "worktree", "add", "--detach", str(worktree), BASE, stdout=sys.stderr)
        try:
            edit(worktree)
            git(worktree, "add", "-A", stdout=sys.stderr)
            git(worktree, "diff", "--cached", "--check", stdout=sys.stderr)
            if not args.skip_tests:
                subprocess.run(["bash", "tests/run_local_tests.sh"], cwd=worktree, env=env, stdout=sys.stderr, check=True)
            patch = git(worktree, "diff", "--cached", "--binary", "--full-index", "--no-ext-diff", "--no-textconv", "--no-color", "--src-prefix=a/", "--dst-prefix=b/", "HEAD", stdout=subprocess.PIPE).stdout
            if not patch:
                raise RuntimeError("Generated patch is empty")
            git(worktree, "diff", "--cached", "--stat", stdout=sys.stderr)
            git(worktree, "reset", "--hard", "HEAD", stdout=sys.stderr)
            git(worktree, "apply", "--check", "-", input=patch, stdout=sys.stderr)
            print("Patch applies cleanly to the pinned base.", file=sys.stderr)
        finally:
            git(repo, "worktree", "remove", "--force", str(worktree), stdout=sys.stderr)
    sys.stdout.buffer.write(patch)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Patch generation failed: {exc}", file=sys.stderr)
        raise SystemExit(1)

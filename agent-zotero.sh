#!/usr/bin/env bash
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

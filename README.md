# zotero-local-api Codex skill

<img width="2230" height="1254" alt="image" src="https://github.com/user-attachments/assets/155122ed-29c5-4527-aeff-e720b870d92f" />

A reusable Codex skill for interacting with Zotero Desktop through Zotero's local API. It uses Python 3.10+ and the standard library; no Zotero Web API credentials or third-party Python packages are required.

## Package contents

- `SKILL.md` — Codex skill instructions and safety rules.
- `scripts/zotero_local.py` — backward-compatible command-line entry point.
- `scripts/zotero_skill/common.py` — shared errors, URL guards, validation, and normalization.
- `scripts/zotero_skill/api.py` — local HTTP client, diagnostics, discovery, and search.
- `scripts/zotero_skill/bibliography.py` — BibTeX/RIS parsing, export, import planning, and synchronization.
- `scripts/zotero_skill/manuscript.py` — safe file operations and citation-source verification.
- `scripts/zotero_skill/cli.py` — argument parsing, command orchestration, and output formatting.
- `references/` — API route notes, examples, and troubleshooting.
- `tests/test_zotero_local.py` — mocked API regression tests; they do not modify a Zotero library.
- `tests/test_fixtures.py` — validates the importable synthetic BibTeX/RIS and manuscript fixtures.
- `tests/test_local_integration.py` — opt-in read-only tests against a running local Zotero Desktop.
- `tests/fixtures/` — clearly labeled dummy records and disposable Markdown/LaTeX manuscripts.
- `tests/run_local_tests.sh` — one-command test runner.

## Install for the current user

Unzip the archive, then run the following from the directory containing the extracted `zotero-local-api` folder:

```sh
mkdir -p "$HOME/.agents/skills"
cp -R zotero-local-api "$HOME/.agents/skills/zotero-local-api"
python3 "$HOME/.agents/skills/zotero-local-api/scripts/zotero_local.py" diagnose --json
```

If a directory with this name already exists, back it up or inspect it before copying over it. The skill is normally discovered by Codex from `$HOME/.agents/skills/zotero-local-api/SKILL.md`; restart or refresh the Codex session if the skill does not appear.

## Verify the package

```sh
python3 -m unittest discover -s "$HOME/.agents/skills/zotero-local-api/tests" -v
python3 "$HOME/.agents/skills/zotero-local-api/scripts/zotero_local.py" --help
```

## Enable Zotero Local API

In Zotero Desktop, open **Settings → Advanced** and enable **Allow other applications on this computer to communicate with Zotero**. Run `diagnose --json` again. The helper restricts HTTP requests to the loopback Zotero service on port `23119`; it does not use Zotero Web API credentials.

Some optional functionality depends on your Zotero version or extensions. Local API writes require supported Zotero authorization; Better BibTeX-specific citation-key access requires Better BibTeX to be installed and running. Read `references/troubleshooting.md` and `references/api-routes.md` for details.

## Safety defaults

Library discovery, search, metadata retrieval, indexed full-text retrieval, and export are read-only. Imports are dry-run by default and require explicit `--confirm`; manuscript bibliography synchronization and citation insertion preview by default and require `--write` to change files. Review the exact targets and changes before authorizing any write.


## Local testing

Run the mocked regression tests and fixture checks without starting Zotero:

```sh
"$HOME/.agents/skills/zotero-local-api/tests/run_local_tests.sh"
```

For read-only checks against a running Zotero Desktop, enable the Local API in Zotero Settings > Advanced, then run:

```sh
ZOTERO_LOCAL_INTEGRATION=1 "$HOME/.agents/skills/zotero-local-api/tests/run_local_tests.sh"
```

Optional fixture-specific checks and safe instructions for importing synthetic records into a dedicated test collection are documented in `tests/README.md` and `tests/fixtures/README.md`. The test runner never imports or deletes Zotero records.

## Early URL duplicate screening

Before researching or importing a list of sources, screen the URLs against your local library:

```sh
python3 scripts/zotero_local.py check-urls --urls-file urls.txt --json
```

This read-only command normalizes URLs, extracts explicit DOI/ISBN identifiers, deduplicates the input batch, checks targeted local quicksearches, and uses at most one full top-level fallback scan for unresolved URLs. It does not fetch the supplied pages or perform title-based matching; those are subsequent ingestion stages.

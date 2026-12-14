# Agent Zotero

<div align="right">
    <a href="https://agentskill.sh/@fatelarico/agent-zotero" target="_blank">
        <img src="https://img.shields.io/badge/Available%20on-AgentSkill.sh-red?logo=agentskills"/>
    </a>
    <img src="https://img.shields.io/github/actions/workflow/status/FATelarico/agent-zotero/tests.yml?branch=main&label=pytest"/>
</div>
</br>
<div align="center">
   <img height="360" alt="image" src="https://github.com/user-attachments/assets/155122ed-29c5-4527-aeff-e720b870d92f" />
</div>


A reusable Codex skill for interacting with Zotero Desktop through Zotero's local API using Python 3.10+ and the standard library.

## Package contents

- `SKILL.md` — Codex skill instructions and safety rules.
- `agent-zotero.sh` — installs or updates the skill, backs up existing installations, and runs offline regression tests.
- `scripts/`
    - `zotero_local.py` — backward-compatible command-line entry point.
    - `zotero_skill/common.py` — shared errors, URL guards, validation, and normalization.
    - `zotero_skill/api.py` — local HTTP client, diagnostics, discovery, and search.
    - `zotero_skill/bibliography.py` — BibTeX/RIS parsing, export, import planning, and synchronization.
    - `zotero_skill/manuscript.py` — safe file operations and citation-source verification.
    - `zotero_skill/cli.py` — argument parsing, command orchestration, and output formatting.
    - `ingest_urls.py` — coordinates the deduplication of URLs, the reconciliation/normalisation of metadata, the profiling of the 'style' of a collection, the ingestion plans, and read-only runs.
    - `metadata_resolve.py` — reconciles provenance-aware metadata candidates.
    - `record_normalize.py` — normalises and validates bibliographic metadata.
    - `style_profile.py` — read-only, collection-aware bibliographic style profiling.
    - `ingestion_plan.py` — generates reviewable ingestion plans from normalized metadata and optional duplicate-screening and style-profile data.
    - `zotero_create_from_plan.py` — preflights and creates Zotero records from reviewed ingestion plans after explicit authorization.
- `schemas/metadata-candidate.schema.json` — schema for provenance-aware metadata candidates.
- `schemas/normalized-record.schema.json` — schema for normalised bibliographic records.
- `references/` — API route notes, examples, troubleshooting, metadata extraction, style profiling, ingestion planning, and Zotero JSON creation instructions.
- `tests/`
    - `test_zotero_local.py` — mocked API regression tests; they do not modify a Zotero library.
    - `test_fixtures.py` — validates the importable synthetic BibTeX/RIS and manuscript fixtures.
    - `test_local_integration.py` — opt-in read-only tests against a running local Zotero Desktop.
    - `fixtures/` — clearly labeled dummy records and disposable Markdown/LaTeX manuscripts.
    - `run_local_tests.sh` — one-command test runner.
    - `FINAL_TEST_COVERAGE.md` — AI-generated file documenting regression, integration, and ingestion workflow test coverage.

## Install for the current user

Unzip the archive, then run the following from the directory containing the extracted `agent-zotero` folder:

```sh
mkdir -p "$HOME/.agents/skills"
cp -R agent-zotero "$HOME/.agents/skills/agent-zotero"
python3 "$HOME/.agents/skills/agent-zotero/scripts/zotero_local.py" diagnose --json
```

If a directory with this name already exists, back it up or inspect it before copying over it. The skill is normally discovered by Codex from `$HOME/.agents/skills/agent-zotero/SKILL.md`; restart or refresh the Codex session if the skill does not appear.

Alternatively, starting in v. 1.0.3, use the installer by running:

```sh
bash ./agent-zotero.sh "$HOME/.agents/skills/agent-zotero" # or a project's own skill directory
```

The script also runs the offline test suite and, if updating an existing installation, creates a timestamped backup.

## Verify the package

```sh
python3 -m unittest discover -s "$HOME/.agents/skills/agent-zotero/tests" -v
python3 "$HOME/.agents/skills/agent-zotero/scripts/zotero_local.py" --help
```

## Enable Zotero Local API

In Zotero Desktop, open **Settings → Advanced** and enable **Allow other applications on this computer to communicate with Zotero**. Run `diagnose --json` again. The helper restricts HTTP requests to the loopback Zotero service on port `23119`; it does not use Zotero Web API credentials.

Some optional functionality depends on your Zotero version or extensions. Local API writes require supported Zotero authorization; Better BibTeX-specific citation-key access requires Better BibTeX to be installed and running. Read `references/troubleshooting.md` and `references/api-routes.md` for details.

## Safety defaults

Library discovery, search, metadata retrieval, indexed full-text retrieval, URL duplicate screening, export, collection style profiling, and ingestion-plan generation are read-only. The style profiler uses the local Zotero API and does not send library-derived information to external services. Ingestion-plan generation with `ingestion_plan.py` is offline and does not query or modify Zotero. Imports through `import-records` are dry-run by default and require explicit `--confirm`. Plan-based record creation also requires a successful read-only preflight, review of the proposed payloads, explicit authorization, and a destination acknowledgement matching the plan; only `ready_to_create` records may be submitted. Manuscript bibliography synchronization and citation insertion preview by default and require `--write` to change files. Review the exact targets and changes before authorizing any write.

The URL-ingestion workflow coordinated by `ingest_urls.py` also performs a read-only preflight when generating the ingestion plan. Source-page inspection is performed separately using the browsing tools available in the agent runtime.

## Local testing

Run the mocked regression tests and fixture checks without starting Zotero:

```sh
"$HOME/.agents/skills/agent-zotero/tests/run_local_tests.sh"
```

For read-only checks against a running Zotero Desktop, enable the Local API in Zotero Settings > Advanced, then run:

```sh
ZOTERO_LOCAL_INTEGRATION=1 "$HOME/.agents/skills/agent-zotero/tests/run_local_tests.sh"
```

An optional live write test is included in a dedicated (and isolated) test collection, whereas the offline test suite and the read-only integration test do not attempt to edit the Zotero library. See `tests/README.md` for the required opt-ins.

## Early URL duplicate screening

Before researching or importing a list of sources, screen the URLs against your local library:

```sh
python3 scripts/zotero_local.py check-urls --urls-file urls.txt --json
```

This read-only command normalizes URLs, extracts explicit DOI/ISBN identifiers, deduplicates the input batch, checks targeted local quicksearches, and uses at most one full top-level fallback scan for unresolved URLs. It does not fetch the supplied pages or perform title-based matching; those are subsequent ingestion stages.

For staged URL ingestion, `scripts/ingest_urls.py screen` coordinates the initial local duplicate screening and generates a research queue for unresolved sources. This allows the agent to focus source-page inspection and metadata extraction on records requiring further verification.

## Reviewable bibliographic ingestion

For new sources, use the staged workflow documented in `SKILL.md` and the referenced files. The stages are deliberately separate so that duplicate screening, metadata verification, style analysis, planning, and writing can be reviewed independently.

For example, the agent can be asked to add a list of URLs to a named Zotero collection, check for duplicates, follow the bibliographic conventions of existing records, and present the proposed additions for review. 

Under the hood, the agent will execute the following:



> [!NOTE]
> 
> The staged workflow can also be coordinated through `scripts/ingest_urls.py`, which exposes the `screen`, `prepare`, and `plan` steps.
> Intermediate results remain available for inspection and refinement before any records are submitted to Zotero.




1. Run `check-urls` before researching supplied URLs. Exact DOI/ISBN matches should short-circuit further source research; URL-only matches remain candidates until corroborated. When using `ingest_urls.py screen`, the screening results are also used to generate a research queue for unresolved sources.

2. For unresolved URLs, use the browsing and page-inspection tools available in the Codex runtime. Record field-level provenance, then search Zotero using exact titles and corroborating identifiers, authors, year, and venue. See `references/metadata-extraction.md` and `schemas/metadata-candidate.schema.json`.

3. After matching and metadata normalization, run the read-only style profiler:

   ```sh
   python3 scripts/style_profile.py [--collection-key KEY] [--include-subcollections] [--target-item-type TYPE] [--bib-file references.bib]
   ```

   A supplied collection is the reference corpus; descendants are included only with `--include-subcollections`. Without a collection key, the profiler uses the whole library. Keep Zotero-native field usage, Zotero/Better BibTeX export, and any supplied `.bib` file distinct. Field frequencies are descriptive, not mandatory rules. See `references/style-profiling.md`. Alternatively, `scripts/ingest_urls.py prepare` coordinates metadata reconciliation, normalization, and style profiling. Review `normalized.json` against `style-profile.json` and refine the normalized metadata where supported by the available evidence.
   
4. Run `scripts/ingestion_plan.py` with normalized record JSON, optional duplicate-screening JSON, optional style-profile JSON, and the intended destination. Review each record's recommended action, matches, field provenance, conflicts, validation, warnings, proposed Zotero item, proposed citation keys (if available; these are not verified Better BibTeX keys). The workflow coordinated by `ingest_urls.py` does not generate BibTeX drafts or citation keys. Only `ready_to_create` records are eligible for the later write stage; records marked `needs_review`, `skip_existing`, or `skip_duplicate_in_batch` must not be created. See `references/ingestion-plan.md`. When using the coordinated workflow, `scripts/ingest_urls.py plan` generates `ingestion-plan.json` and performs read-only preflight, saving the results to `preflight.json`. Review both before authorizing record creation.

5. First run:

   ```sh
   python3 scripts/zotero_create_from_plan.py /path/to/ingestion-plan.json
   ```

   This performs a read-only preflight. Review the complete output and proposed payloads. Only after explicit authorization, rerun with `--confirm` and the destination acknowledgement matching the plan: `--collection-key KEY` or `--library-root`. The command submits only `ready_to_create` records through the existing local API client. It does not update or delete existing records, browse URLs, edit manuscripts, or generate/synchronize BibTeX. See `references/zotero-json-output.md`.

   The plan-based JSON creation workflow is separate from the existing `import-records` BibTeX/RIS workflow; it does not replace that command. If no destination collection is specified, the ingestion plan targets the library root. The style-profile scope is a separate input, so review any mismatch between the reference corpus and the intended destination.
  

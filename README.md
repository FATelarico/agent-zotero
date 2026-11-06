# Agent Zotero: An AI Agent Skill

<img width="2230" height="1254" alt="image" src="https://github.com/user-attachments/assets/155122ed-29c5-4527-aeff-e720b870d92f" />

A reusable skill for AI agents (tested with Codex) that lets them interact with a user's Zotero library through the local API. Its main feature is helping agents turn URLs to non-standard sources, such as think-tank reports and technical documents, into bibliographic records. The metadata is completed using the conventions found in comparable entries in the user's library or in a specified collection.

## Example agent workflows

Ask your agent to:

- Find relevant references in my Zotero library and show their metadata and DOIs.
- Retrieve the indexed text available for a specific Zotero attachment.
- Preview synchronising selected references into my manuscript's `references.bib`.
- Replace a citation placeholder with a verified Zotero citation.
- Preview importing a BibTeX file into a chosen Zotero collection and identify likely duplicates first.
- Create a bibliographic item from a URL and use comparable entries in my library to guide its metadata.

## Why this skill?

Agent Zotero takes a different approach from other Zotero backends and integrations:

- **Local API:** Agent Zotero uses Zotero's local API rather than the Zotero Web API used by [`pyzotero`](https://github.com/urschrei/pyzotero). Reads through the local API do not require Web API credentials, while write operations request authorisation through Zotero. This keeps the interaction local and avoids the need to manage API credentials.
- **Different focus from `zotero-use`:** Agent Zotero and [`zotero-use`](https://github.com/drguptavivek/zotero-use) share some functionality: both allow AI agents to search, read and write to a Zotero library. However, `zotero-use` includes an MCP for semantic searches and focuses on inserting citations into MS Word `.docx` files. Agent Zotero instead delegates semantic search to the LLM and focuses on creating bibliographic items from URLs to non-standard sources, using comparable entries from the library or a selected collection to guide the metadata.

## Requirements

- Python [3.10+](https://docs.python.org/3/whatsnew/3.10.html) and the standard library.
- Zotero Desktop [10+](https://www.zotero.org/blog/zotero-10/).
- [Better BibTeX](https://github.com/retorquere/zotero-better-bibtex/releases) is optional and provides access to additional citation-key functionality.
- An AI agent harness that supports skills. The skill has been tested with Codex; for Linux, see the [community Codex Desktop build](https://github.com/ilysenko/codex-desktop-linux).

## Package contents

- `SKILL.md` — agent instructions and safety rules.
- `scripts/zotero_local.py` — backward-compatible command-line entry point.
- `scripts/zotero_skill/common.py` — shared errors, URL guards, validation and normalisation.
- `scripts/zotero_skill/api.py` — local HTTP client, diagnostics, discovery and search.
- `scripts/zotero_skill/bibliography.py` — BibTeX/RIS parsing, export, import planning and synchronisation.
- `scripts/zotero_skill/manuscript.py` — safe file operations and citation-source verification.
- `scripts/zotero_skill/cli.py` — argument parsing, command orchestration and output formatting.
- `references/` — API route notes, examples and troubleshooting.
- `tests/test_zotero_local.py` — mocked unit tests; they do not modify a Zotero library.

## Install for the current user

Unzip the archive, then run the following from the directory containing the extracted `zotero-local-api` folder:

```sh
mkdir -p "$HOME/.agents/skills"
cp -R zotero-local-api "$HOME/.agents/skills/zotero-local-api"
python3 "$HOME/.agents/skills/zotero-local-api/scripts/zotero_local.py" diagnose --json
```

If a directory with this name already exists, back it up or inspect it before copying over it. Codex normally discovers the skill from `$HOME/.agents/skills/zotero-local-api/SKILL.md`; restart or refresh the session if the skill does not appear.

## Verify the package

```sh
python3 -m unittest discover -s "$HOME/.agents/skills/zotero-local-api/tests" -v
python3 "$HOME/.agents/skills/zotero-local-api/scripts/zotero_local.py" --help
```

## Enable Zotero Local API

In Zotero Desktop, open **Settings → Advanced** and enable **Allow other applications on this computer to communicate with Zotero**. Run `diagnose --json` again. The helper restricts HTTP requests to the local Zotero service on the loopback interface and its standard port (`23119`); it does not use Zotero Web API credentials.

Some functionality depends on your version of Zotero Desktop or on installed extensions. Local API writes require supported Zotero authorisation. Access to Better BibTeX citation keys requires Better BibTeX to be installed and running.

For more details, see `references/troubleshooting.md` and `references/api-routes.md`.

## Safety defaults

The following operations are read-only:

- Searching the library.
- Retrieving bibliographic metadata.
- Retrieving indexed full text.
- Exporting to supported formats.

Operations that can change the library or files have additional safeguards:

- Imports run as dry-runs by default and require explicit confirmation with `--confirm`.
- Manuscript bibliography synchronisation and citation insertion are previewed by default. The `--write` flag is required to modify files.

Review the proposed targets and changes before authorising any write.

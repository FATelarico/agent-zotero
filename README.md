# Agent Zotero: An AI Agent Skill

<img width="2230" height="1254" alt="image" src="https://github.com/user-attachments/assets/155122ed-29c5-4527-aeff-e720b870d92f" />


A reusable skill for AI agents (tested in Codex) allowin them to interact with the user's Zotero library through the local API. The distinguishing feature of Agent Zotero is that it teaches AI agents how to turn an arbitrary URL pointing to a non-standard source (e.g., think tank report, technical document) and fill-in the metadata following the conventions established by similar bibliographic entries in the user's library (or a specific collection).

## Example agent workflows

Ask your agent to:

- Find relevant references in my Zotero library and show their metadata and DOIs.
- Retrieve the indexed text available for a specific Zotero attachment.
- Preview synchronizing selected references into my manuscript's `references.bib`.
- Replace a specific citation placeholder with a verified Zotero citation.
- Preview importing a BibTeX file into a chosen Zotero collection and identify likely duplicates first.

## Why this skill?

This skill differs from other backend/interfaces to Zotero:

- Agent Zotero implements partly a different  backend that is faster and simpler than [`pyzotero`](https://github.com/urschrei/pyzotero) since reads from the [local API](https://www.zotero.org/support/dev/web_api/v3/local_api) do not require authentication and writes acquite consent via a pop-up window.
- Agent Zotero and [`zotero-use`](https://github.com/drguptavivek/zotero-use) share some of features: both allow AI agents to read from and search through the library as well as write to it. However, `zotero-use` is heavier (e.g., it implements an MCP for semantic searches) and narrower (i.e., it focuses on inserting citations in MS Word `docx` files). Conversely, Agent Zotero delegates semantic searches to the LLM and focuses on creating new bibliographic items from unstructured/non-standard sources through URL mining in the same style as comparable entries from a specified collection. 

## Requirements

The requirements to use this sklill are:

- Python [3.10+](https://docs.python.org/3/whatsnew/3.10.html) and the standard library;
- Zotero v. [10+](https://www.zotero.org/blog/zotero-10/);
	- [Better BibTeX](https://github.com/retorquere/zotero-better-bibtex/releases) gives access to additional features.
- An AI agent harness (tested on [ChatGPT Community](https://github.com/ilysenko/codex-desktop-linux).

## Package contents

- `SKILL.md` — Codex skill instructions and safety rules.
- `scripts/zotero_local.py` — command-line helper.
- `references/` — API route notes, examples, and troubleshooting.
- `tests/test_zotero_local.py` — mocked unit tests; they do not modify a Zotero library.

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

In Zotero Desktop, click *Settings* → *Advanced* and tick the box by *Allow other applications on this computer to communicate with Zotero*. Run `diagnose --json` again. The helper restricts HTTP requests to the loopback interfae and Zotero's standard port (`23119`).

Some optional functionality depends on the specific version of the Zotero Desktop application and extensions. Local API writes require supported Zotero authorization; access to Better BibTeX citation keys requires the extension to be installed and running.

Read `references/troubleshooting.md` and `references/api-routes.md` for details.

## Safety defaults

To prevent the AI agent from damaging the library, the following operations use read-only permissions:

- searching acrossing the library;
- retrieving metadata from a bibliographic item;
- retrieving from indexed full-text;,
- exporting to supported formats.

Furthermore, some safegueards are implemented even when attempting to write files or change the library:

- imports are executed as dry-runs and require explicit human confirmation;
- synchronising the references in a markdown or LaTeX document are just previewed nd require explicit authorisation.

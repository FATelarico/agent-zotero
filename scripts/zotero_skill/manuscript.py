"""Safe manuscript file operations and exact citation-source resolution."""
from __future__ import annotations

from .common import *
from .api import LIBRARY_PREFIX, ZoteroClient, _bibliographic_item, search_items
from .bibliography import export_records, parse_bibtex_entries

def _atomic_write(path: Path, content: str, *, overwrite: bool) -> None:
    if path.exists() and not overwrite:
        raise SafetyError(f"Refusing to overwrite existing file {path}; pass --overwrite after reviewing it.")
    parent = path.parent if str(path.parent) else Path(".")
    if not parent.exists() or not parent.is_dir():
        raise LocalIOError(f"Output directory does not exist: {parent}")
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=str(parent), prefix=f".{path.name}.", suffix=".tmp", delete=False) as handle:
            temp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists() and not overwrite:
            temp_path.unlink(missing_ok=True)
            raise SafetyError(f"Refusing to overwrite existing file {path}; pass --overwrite after reviewing it.")
        os.replace(temp_path, path)
    except ZoteroError:
        raise
    except OSError as exc:
        try:
            if "temp_path" in locals():
                temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise LocalIOError(f"Could not write {path}: {exc}") from exc
def _read_text_file(path: Path) -> str:
    if not path.exists():
        return ""
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            return handle.read()
    except (OSError, UnicodeError) as exc:
        raise LocalIOError(f"Could not read {path} as UTF-8: {exc}") from exc
def _select_exact_item(client: ZoteroClient, *, item_key: str | None = None, doi: str | None = None,
                       identifier: str | None = None, title: str | None = None, author: str | None = None) -> dict[str, Any]:
    selected = sum(bool(value) for value in (item_key, doi, identifier, title, author))
    if selected != 1:
        raise InputError("Choose exactly one citation source: --item-key, --doi, --identifier, --title, or --author.")
    if item_key:
        return client.get_item_raw(validate_item_key(item_key))
    if doi:
        query = normalize_doi(doi)
        if not query:
            raise InputError(f"Invalid DOI: {doi!r}")
        result = search_items(client, doi=query, all_records=True)
        matches = [item for item in result["items"] if (item.get("doi") or "").casefold() == query.casefold()]
    elif identifier:
        result = search_items(client, identifier=identifier, all_records=True)
        matches = [item for item in result["items"] if _item_matches_identifier(item, identifier)]
    elif title:
        exact = normalize_text(title)
        if not exact:
            raise InputError("--title must not be empty.")
        result = search_items(client, query=title, qmode="titleCreatorYear", all_records=True)
        matches = [item for item in result["items"] if normalize_text(item.get("title")) == exact]
        if not matches:
            raw_candidates = client.fetch_all(f"{LIBRARY_PREFIX}/items/top")
            matches = [raw for raw in raw_candidates if _bibliographic_item(raw) and normalize_text(_item_data(raw).get("title")) == exact]
    else:
        exact_author = normalize_text(author)
        if not exact_author:
            raise InputError("--author must not be empty.")
        raw_candidates = client.fetch_all(f"{LIBRARY_PREFIX}/items/top")
        matches = []
        for raw in raw_candidates:
            if not _bibliographic_item(raw):
                continue
            creators = _item_data(raw).get("creators") or []
            for creator in creators:
                if not isinstance(creator, Mapping) or str(creator.get("creatorType") or "author").casefold() != "author":
                    continue
                full_name = normalize_text(_display_creator(creator))
                surname = normalize_text(creator.get("lastName") or creator.get("name") or "")
                if exact_author in {full_name, surname}:
                    matches.append(raw)
                    break
    if not matches:
        raise NoMatchError("No exact Zotero record match was found; no citation was inserted.")
    if len(matches) > 1:
        keys = [item.get("item_key") or _item_key(item) for item in matches]
        raise WriteConflictError(f"More than one exact Zotero record matched ({keys}); use --item-key to disambiguate.")
    key = matches[0].get("item_key") or _item_key(matches[0])
    if not key:
        raise MalformedResponse("Matched Zotero record has no item key.")
    return client.get_item_raw(key)
def _get_citation_key_for_item(client: ZoteroClient, raw_item: Mapping[str, Any], *, allow_generated: bool) -> tuple[str, str]:
    key = _item_key(raw_item)
    if not key:
        raise MalformedResponse("Zotero item response has no key.")
    mapping = client.citation_keys([key])
    if mapping.get(key):
        return mapping[key], "better-bibtex"
    data = _item_data(raw_item)
    extra_key = _citation_key_from_extra(data.get("extra"))
    if extra_key:
        return extra_key, "extra-field"
    if not allow_generated:
        raise NoMatchError("No existing citation key was available from Better BibTeX or the item's Extra field. Install/enable Better BibTeX, or explicitly pass --allow-generated-key to use a Zotero-export-generated key.")
    bib, meta = export_records(client, [raw_item], "bibtex", allow_generated_keys=True)
    entries = parse_bibtex_entries(bib)
    if not entries:
        raise NoMatchError("Zotero's standard BibTeX exporter did not return a citation key.")
    return entries[0]["key"], "zotero-generated-export"

__all__ = [name for name in globals() if not name.startswith("__")]

#!/usr/bin/env python3
"""Orchestrate the URL-driven Zotero ingestion workflow.

Codex performs web/source inspection between `screen` and `prepare`. This script
only coordinates deterministic local stages. It never browses the web and never
commits Zotero writes. `plan` ends with a read-only preflight.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from zotero_skill.api import ZoteroClient
    from zotero_skill.common import InputError, ZoteroError, validate_collection_key
    from zotero_skill.dedup import read_urls_file, screen_urls, normalize_url_for_matching
except ImportError as exc:
    raise SystemExit(
        "Could not import the existing zotero_skill package. Install ingest_urls.py "
        "inside the agent-zotero skill."
    ) from exc


class WorkflowError(Exception):
    pass


def _load_json(path: str | Path) -> Any:
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise WorkflowError(f"Could not read JSON file {path}: {exc}") from exc


def _write_json_new(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    except FileExistsError as exc:
        raise WorkflowError(f"Refusing to overwrite existing file: {path}") from exc
    except OSError as exc:
        raise WorkflowError(f"Could not write {path}: {exc}") from exc


def _write_json_replace(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _read_manifest(work_dir: Path) -> dict[str, Any]:
    path = work_dir / "manifest.json"
    manifest = _load_json(path)
    if not isinstance(manifest, dict) or manifest.get("workflow") != "zotero_url_ingestion":
        raise WorkflowError(f"{path} is not a manifest created by ingest_urls.py screen.")
    return manifest


def _write_manifest(work_dir: Path, manifest: dict[str, Any]) -> None:
    _write_json_replace(work_dir / "manifest.json", manifest)


def _records_from_payload(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("candidates", "normalized_records", "records", "results"):
            if isinstance(payload.get(key), list):
                return [x for x in payload[key] if isinstance(x, dict)]
        if "input_url" in payload and isinstance(payload.get("fields"), dict):
            return [payload]
    raise WorkflowError("JSON must contain a record, a list of records, or a recognised records/candidates/results array.")


def _screen_rows(screening: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = screening.get("records", [])
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _unresolved_unique_rows(screening: Mapping[str, Any]) -> list[dict[str, Any]]:
    result = []
    for row in _screen_rows(screening):
        if row.get("status") not in {"no_match", "possible_match"}:
            continue
        if row.get("duplicate_of_index"):
            continue
        result.append(row)
    return result


def _validate_destination(collection_key: str | None, collection_name: str | None) -> dict[str, Any]:
    if collection_name and not collection_key:
        raise WorkflowError("--collection-name requires --collection-key.")
    if collection_key:
        try:
            key = validate_collection_key(collection_key)
        except ZoteroError as exc:
            raise WorkflowError(str(exc)) from exc
        return {"type": "collection", "collection_key": key, "collection_name": collection_name}
    return {"type": "library_root", "collection_key": None, "collection_name": None}


def run_screen(args: argparse.Namespace) -> dict[str, Any]:
    work_dir = Path(args.work_dir).expanduser().resolve()
    if work_dir.exists():
        raise WorkflowError(f"Work directory already exists; refusing to reuse or overwrite it: {work_dir}")
    urls = list(args.url or []) if args.url else read_urls_file(args.urls_file)
    if not urls:
        raise WorkflowError("Provide at least one URL.")
    destination = _validate_destination(args.collection_key, args.collection_name)
    if args.bib_file and not Path(args.bib_file).expanduser().is_file():
        raise WorkflowError(f"BibTeX file does not exist: {args.bib_file}")

    client = ZoteroClient()
    screening = screen_urls(client, urls)
    rows = _screen_rows(screening)
    research_queue = []
    for row in _unresolved_unique_rows(screening):
        research_queue.append({
            "index": row.get("index"),
            "input_url": row.get("input_url"),
            "normalized_url": row.get("normalized_url"),
            "identifiers": row.get("identifiers", {}),
            "initial_status": row.get("status"),
            "initial_matches": row.get("matches", []),
            "task": "inspect_source_extract_minimum_metadata_and_check_title_match",
        })

    work_dir.mkdir(parents=True, exist_ok=False)
    _write_json_new(work_dir / "screening.json", screening)
    _write_json_new(work_dir / "research-queue.json", {
        "schema_version": "1.0",
        "work_dir": str(work_dir),
        "unresolved_unique_url_count": len(research_queue),
        "items": research_queue,
        "instructions": [
            "Use Codex's available browsing/page-inspection tools to inspect each queued URL.",
            "Do not research URLs classified existing_exact unless the user asks to audit them.",
            "For each queued URL, search Zotero by exact title and corroborating metadata before doing deeper metadata resolution.",
            "Write provenance-aware candidates to candidates.json; preserve the original input_url from this queue.",
            "Do not create or modify Zotero records during source inspection."
        ],
    })
    manifest = {
        "schema_version": "1.0",
        "workflow": "zotero_url_ingestion",
        "work_dir": str(work_dir),
        "destination": destination,
        "options": {
            "include_subcollections": bool(args.include_subcollections),
            "bib_file": str(Path(args.bib_file).expanduser().resolve()) if args.bib_file else None,
            "target_item_type": args.target_item_type,
        },
        "input_count": len(urls),
        "screening_status_counts": _count_statuses(rows),
        "stages": {
            "screen": {
                "status": "complete",
                "screening_file": str(work_dir / "screening.json"),
                "research_queue_file": str(work_dir / "research-queue.json"),
                "unresolved_unique_url_count": len(research_queue),
            }
        },
    }
    _write_json_new(work_dir / "manifest.json", manifest)
    return {
        "ok": True,
        "stage": "screen",
        "work_dir": str(work_dir),
        "screening_file": str(work_dir / "screening.json"),
        "research_queue_file": str(work_dir / "research-queue.json"),
        "input_count": len(urls),
        "screening_status_counts": manifest["screening_status_counts"],
        "unresolved_unique_url_count": len(research_queue),
        "next_step": (
            "Inspect the queued URLs with Codex, then run the prepare stage."
            if research_queue else
            "No URLs require metadata extraction. Report existing matches, batch duplicates and invalid URLs; do not create new records."
        ),
    }


def _count_statuses(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        status = str(row.get("status") or "unknown")
        counts[status] = counts.get(status, 0) + 1
    return counts


def _candidate_url_identities(candidates: Sequence[Mapping[str, Any]]) -> set[str]:
    identities = set()
    for candidate in candidates:
        value = candidate.get("input_url")
        if not isinstance(value, str) or not value.strip():
            continue
        try:
            identities.add(normalize_url_for_matching(value))
        except (InputError, ValueError):
            identities.add(value.strip())
    return identities


def _ensure_candidate_coverage(screening: Mapping[str, Any], candidates: Sequence[Mapping[str, Any]]) -> None:
    identities = _candidate_url_identities(candidates)
    missing = []
    for row in _unresolved_unique_rows(screening):
        url = str(row.get("input_url") or "")
        try:
            identity = normalize_url_for_matching(url)
        except (InputError, ValueError):
            continue
        if identity not in identities:
            missing.append(url)
    if missing:
        preview = "\n".join(f"  - {url}" for url in missing[:20])
        extra = f"\n  ... and {len(missing) - 20} more" if len(missing) > 20 else ""
        raise WorkflowError(
            "Metadata candidates are missing for unresolved unique URL(s). Inspect these sources and add "
            "a provenance-aware candidate for each before preparing the plan:\n" + preview + extra
        )


def _run_stage(command: list[str], *, stage: str, accepted_codes: set[int], expected_output: Path | None = None) -> dict[str, Any]:
    completed = subprocess.run(command, capture_output=True, text=True, cwd=str(SKILL_ROOT), check=False)
    result = {
        "stage": stage,
        "return_code": completed.returncode,
        "stdout": completed.stdout.strip()[-4000:],
        "stderr": completed.stderr.strip()[-4000:],
        "command": command,
    }
    if completed.returncode not in accepted_codes:
        raise WorkflowError(
            f"Stage {stage!r} failed with exit code {completed.returncode}. "
            f"stderr: {completed.stderr.strip()[-2000:] or '(empty)'}"
        )
    if expected_output is not None and not expected_output.is_file():
        raise WorkflowError(f"Stage {stage!r} exited {completed.returncode} but did not create {expected_output}.")
    return result


def run_prepare(args: argparse.Namespace) -> dict[str, Any]:
    work_dir = Path(args.work_dir).expanduser().resolve()
    if not work_dir.is_dir():
        raise WorkflowError(f"Work directory does not exist: {work_dir}. Run the screen stage first.")
    manifest = _read_manifest(work_dir)
    screening_path = work_dir / "screening.json"
    if not screening_path.is_file():
        raise WorkflowError(f"Missing screening output: {screening_path}")
    destination = manifest.get("destination", {})
    if args.collection_key:
        supplied = _validate_destination(args.collection_key, args.collection_name or destination.get("collection_name"))
        if supplied != destination:
            raise WorkflowError("The requested destination differs from the destination recorded during screening.")
    elif args.collection_name:
        raise WorkflowError("--collection-name cannot be used without --collection-key.")

    candidate_source = Path(args.candidates).expanduser().resolve()
    if not candidate_source.is_file():
        raise WorkflowError(f"Candidate JSON file does not exist: {candidate_source}")
    candidate_target = work_dir / "candidates.json"
    if candidate_source != candidate_target:
        if candidate_target.exists():
            raise WorkflowError(f"Refusing to overwrite existing candidate file: {candidate_target}")
        shutil.copyfile(candidate_source, candidate_target)

    candidates_payload = _load_json(candidate_target)
    candidates = _records_from_payload(candidates_payload)
    screening = _load_json(screening_path)
    _ensure_candidate_coverage(screening, candidates)

    for filename in ("resolved.json", "normalized.json", "style-profile.json"):
        if (work_dir / filename).exists():
            raise WorkflowError(f"Refusing to overwrite existing stage output: {work_dir / filename}")

    stage_results = []
    resolved_path = work_dir / "resolved.json"
    normalized_path = work_dir / "normalized.json"
    style_path = work_dir / "style-profile.json"
    python = sys.executable

    stage_results.append(_run_stage(
        [python, str(SCRIPT_DIR / "metadata_resolve.py"), str(candidate_target), "--output", str(resolved_path)],
        stage="metadata_resolve", accepted_codes={0, 2}, expected_output=resolved_path,
    ))
    stage_results.append(_run_stage(
        [python, str(SCRIPT_DIR / "record_normalize.py"), str(resolved_path), "--output", str(normalized_path)],
        stage="record_normalize", accepted_codes={0, 2}, expected_output=normalized_path,
    ))

    normalized_payload = _load_json(normalized_path)
    normalized_records = _records_from_payload(normalized_payload)
    item_types = {str(row.get("item_type")) for row in normalized_records if row.get("item_type")}
    target_type = args.target_item_type or manifest.get("options", {}).get("target_item_type") or (next(iter(item_types)) if len(item_types) == 1 else None)

    style_command = [python, str(SCRIPT_DIR / "style_profile.py")]
    if destination.get("type") == "collection":
        style_command.extend(["--collection-key", str(destination["collection_key"])])
    if manifest.get("options", {}).get("include_subcollections"):
        style_command.append("--include-subcollections")
    if target_type:
        style_command.extend(["--target-item-type", target_type])
    # This workflow creates Zotero JSON only. Skip Better BibTeX export profiling;
    # an optional supplied .bib file may still be read as contextual style evidence.
    style_command.append("--skip-bibtex-export")
    bib_file = args.bib_file or manifest.get("options", {}).get("bib_file")
    if bib_file:
        bib_path = Path(bib_file).expanduser().resolve()
        if not bib_path.is_file():
            raise WorkflowError(f"BibTeX file does not exist: {bib_path}")
        style_command.extend(["--bib-file", str(bib_path)])
    style_command.extend(["--output", str(style_path)])
    stage_results.append(_run_stage(
        style_command, stage="style_profile", accepted_codes={0, 2}, expected_output=style_path,
    ))

    style_profile = _load_json(style_path)
    statuses = [str(record.get("status") or "needs_review") for record in normalized_records]
    needs_review = (
        any(status != "ready" for status in statuses)
        or any(result["return_code"] == 2 for result in stage_results if result["stage"] in {"metadata_resolve", "record_normalize"})
    )
    manifest["options"]["target_item_type"] = target_type
    if bib_file:
        manifest["options"]["bib_file"] = str(Path(bib_file).expanduser().resolve())
    manifest["stages"]["prepare"] = {
        "status": "needs_review" if needs_review else "complete",
        "candidate_file": str(candidate_target),
        "resolved_file": str(resolved_path),
        "normalized_file": str(normalized_path),
        "style_profile_file": str(style_path),
        "normalized_record_count": len(normalized_records),
        "normalized_status_counts": _count_statuses([{"status": s} for s in statuses]),
        "stage_results": stage_results,
        "style_scope": style_profile.get("scope"),
        "warnings": style_profile.get("warnings", []),
    }
    _write_manifest(work_dir, manifest)
    return {
        "ok": True,
        "stage": "prepare",
        "status": "needs_review" if needs_review else "complete",
        "work_dir": str(work_dir),
        "resolved_file": str(resolved_path),
        "normalized_file": str(normalized_path),
        "style_profile_file": str(style_path),
        "normalized_record_count": len(normalized_records),
        "normalized_status_counts": manifest["stages"]["prepare"]["normalized_status_counts"],
        "style_scope": style_profile.get("scope"),
        "style_item_type_counts": style_profile.get("zotero_native_profile", {}).get("item_type_counts", {}),
        "next_step": (
            "Codex must inspect normalized.json and style-profile.json, reconcile only evidence-supported field choices, then run the plan stage."
        ),
    }


def run_plan(args: argparse.Namespace) -> dict[str, Any]:
    work_dir = Path(args.work_dir).expanduser().resolve()
    if not work_dir.is_dir():
        raise WorkflowError(f"Work directory does not exist: {work_dir}")
    manifest = _read_manifest(work_dir)
    screening_path = work_dir / "screening.json"
    normalized_path = work_dir / "normalized.json"
    style_path = work_dir / "style-profile.json"
    for path in (screening_path, normalized_path, style_path):
        if not path.is_file():
            raise WorkflowError(f"Required stage file is missing: {path}")
    plan_path = work_dir / "ingestion-plan.json"
    preflight_path = work_dir / "preflight.json"
    if plan_path.exists() or preflight_path.exists():
        raise WorkflowError("Plan or preflight output already exists; refusing to overwrite. Use a new work directory for a new run.")

    destination = manifest.get("destination", {})
    command = [
        sys.executable, str(SCRIPT_DIR / "ingestion_plan.py"), str(normalized_path),
        "--screening-json", str(screening_path), "--style-profile", str(style_path),
        "--output", str(plan_path),
    ]
    if destination.get("type") == "collection":
        command.extend(["--collection-key", str(destination["collection_key"])])
        if destination.get("collection_name"):
            command.extend(["--collection-name", str(destination["collection_name"])])
    command.append("--zotero-only")
    if args.no_review_proposals:
        command.append("--no-review-proposals")

    plan_stage = _run_stage(command, stage="ingestion_plan", accepted_codes={0, 2}, expected_output=plan_path)
    plan = _load_json(plan_path)

    # Always run the writer's default preflight without --confirm. It is a GET-only
    # operation and validates the proposed JSON against the current local Zotero schema.
    writer_command = [sys.executable, str(SCRIPT_DIR / "zotero_create_from_plan.py"), str(plan_path)]
    writer = subprocess.run(writer_command, capture_output=True, text=True, cwd=str(SKILL_ROOT), check=False)
    preflight_result: Any
    if writer.stdout.strip():
        try:
            preflight_result = json.loads(writer.stdout)
        except json.JSONDecodeError:
            preflight_result = {"ok": False, "writes_performed": False, "error": "Preflight stdout was not valid JSON.", "stdout": writer.stdout[-4000:]}
    elif writer.stderr.strip():
        try:
            preflight_result = json.loads(writer.stderr)
        except json.JSONDecodeError:
            preflight_result = {"ok": False, "writes_performed": False, "error": writer.stderr[-4000:]}
    else:
        preflight_result = {"ok": False, "writes_performed": False, "error": f"Preflight returned no JSON (exit {writer.returncode})."}
    if isinstance(preflight_result, dict) and preflight_result.get("writes_performed") is True:
        raise WorkflowError("Safety invariant violated: preflight unexpectedly reports writes_performed=true.")
    _write_json_new(preflight_path, preflight_result)

    plan_items = plan.get("items", []) if isinstance(plan, dict) else []
    action_counts = plan.get("action_counts", {}) if isinstance(plan, dict) else {}
    preflight_ok = bool(isinstance(preflight_result, dict) and preflight_result.get("ok") is True)
    needs_review = (
        plan_stage["return_code"] == 2
        or not preflight_ok
        or any(item.get("recommended_action") == "needs_review" for item in plan_items if isinstance(item, dict))
        or any(str(item.get("status", "")).startswith("needs_review") for item in preflight_result.get("items", []) if isinstance(item, dict))
    )
    manifest["stages"]["plan"] = {
        "status": "needs_review" if needs_review else "complete",
        "plan_file": str(plan_path),
        "preflight_file": str(preflight_path),
        "plan_action_counts": action_counts,
        "preflight_exit_code": writer.returncode,
        "preflight_ok": preflight_ok,
        "preflight_writes_performed": False,
    }
    _write_manifest(work_dir, manifest)
    return {
        "ok": True,
        "stage": "plan",
        "status": "needs_review" if needs_review else "complete",
        "work_dir": str(work_dir),
        "plan_file": str(plan_path),
        "preflight_file": str(preflight_path),
        "input_url_count": manifest.get("input_count"),
        "screening_status_counts": manifest.get("screening_status_counts"),
        "plan_item_count": plan.get("items_count", len(plan_items)),
        "plan_action_counts": action_counts,
        "preflight_ok": preflight_ok,
        "preflight_exit_code": writer.returncode,
        "writes_performed": False,
        "proposed_changes": [
            {
                "input_index": item.get("input_index"),
                "title": item.get("title"),
                "recommended_action": item.get("recommended_action"),
                "item_type": item.get("item_type"),
                "proposed_zotero_item": item.get("proposed_zotero_item"),
                "warnings": item.get("warnings", []),
            }
            for item in plan_items if isinstance(item, dict)
        ],
        "next_step": (
            "Review ingestion-plan.json and preflight.json. No records were written. If the user explicitly approves the exact proposed records and destination, use the separate writer command with --confirm and destination acknowledgement."
        ),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Coordinate URL-to-Zotero ingestion while keeping source research in Codex.")
    sub = parser.add_subparsers(dest="stage", required=True)

    screen = sub.add_parser("screen", help="Screen URLs locally and create a queue for Codex source inspection.")
    sources = screen.add_mutually_exclusive_group(required=True)
    sources.add_argument("--url", action="append", help="URL to screen; may be repeated.")
    sources.add_argument("--urls-file", help="UTF-8 file with one URL per line.")
    screen.add_argument("--work-dir", required=True, help="New directory for this ingestion run; must not already exist.")
    screen.add_argument("--collection-key", help="Destination Zotero collection key.")
    screen.add_argument("--collection-name", help="Display name for the destination collection.")
    screen.add_argument("--include-subcollections", action="store_true")
    screen.add_argument("--bib-file", help="Optional existing .bib file to profile read-only.")
    screen.add_argument("--target-item-type", help="Optional Zotero item type override for style profiling.")

    prepare = sub.add_parser("prepare", help="Resolve metadata, normalize records, and profile the selected collection.")
    prepare.add_argument("--work-dir", required=True)
    prepare.add_argument("--candidates", required=True, help="Codex-created provenance-aware candidate JSON.")
    prepare.add_argument("--collection-key", help="Optional assertion of the collection key recorded during screening.")
    prepare.add_argument("--collection-name", help="Optional assertion of the collection name recorded during screening; requires --collection-key.")
    prepare.add_argument("--bib-file", help="Optional existing .bib file; read-only.")
    prepare.add_argument("--target-item-type", help="Override the inferred target item type.")

    plan = sub.add_parser("plan", help="Create a review plan and run read-only Zotero schema/duplicate preflight.")
    plan.add_argument("--work-dir", required=True)
    plan.add_argument("--no-review-proposals", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.stage == "screen":
            result = run_screen(args)
        elif args.stage == "prepare":
            result = run_prepare(args)
        elif args.stage == "plan":
            result = run_plan(args)
        else:
            raise WorkflowError(f"Unknown stage {args.stage!r}")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("status", "complete") == "complete" or result.get("stage") == "screen" else 2
    except (WorkflowError, InputError, ZoteroError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "stage": args.stage, "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return getattr(exc, "exit_code", 3)


if __name__ == "__main__":
    raise SystemExit(main())

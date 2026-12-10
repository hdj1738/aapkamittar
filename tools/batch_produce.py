#!/usr/bin/env python3
"""Batch production driver: runs orchestrator prompts at volume.

Usage:
    python tools/batch_produce.py .agent_tasks/production_spec.json [--resume] [--limit N] [--dry-run]

Features:
  - Sequential execution (one orchestrator run at a time).
  - Per-run timeout 900s; timeouts recorded as failed, never crashes the batch.
  - Honest accounting per unit: run id, terminal state, model calls, whether the
    named path exists on disk, file size.
  - Resume via .agent_tasks/production_state.json — completed unit ids are skipped.
  - Without --resume the batch starts fresh (reports and exits).
  - Diversity validation: reject duplicate ids or duplicate (kind, name) pairs.
  - Dry-run: prints plan (counts per kind/language, estimated calls) with zero subprocess calls.
  - Kill switch: ORCHESTRATOR_BATCH_PRODUCE=0 skips execution entirely.
"""

from __future__ import annotations

import argparse
import json
import os
import os.path
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ──────────────────────────────────────────────
# 1. Spec loading and validation
# ──────────────────────────────────────────────

def _load_spec(spec_path: Path) -> List[Dict[str, Any]]:
    """Load the batch generation spec from a JSON file."""
    with open(spec_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError("batch spec must be a list of generation units")
    return data


def _validate_spec(spec_units: List[Dict[str, Any]]) -> Optional[str]:
    """Validate the spec for duplicate ids and duplicate (kind, name) pairs.

    Returns None when valid, or a message string explaining the problem.
    """
    valid_kinds = {"html-game", "html-site", "tsx-component", "python-tool"}
    seen_ids: set = set()
    seen_kind_name: set = set()

    for i, unit in enumerate(spec_units):
        # Check required fields
        for key in ("id", "kind", "name", "path", "prompt", "language"):
            if key not in unit:
                return f"Unit {i}: missing required key '{key}'"

        # Check valid kind
        if unit["kind"] not in valid_kinds:
            return f"Unit {i}: unknown kind '{unit['kind']}'"

        # Check duplicate ids
        uid = unit["id"]
        if uid in seen_ids:
            return f"Duplicate id '{uid}' at unit {i} and previously at unit {list(seen_ids).index(uid)}"
        seen_ids.add(uid)

        # Check duplicate (kind, name) pairs
        kn = (unit["kind"], unit["name"])
        if kn in seen_kind_name:
            return f"Duplicate (kind, name) pair {kn[0]} / {kn[1]} already seen"
        seen_kind_name.add(kn)

    return None


# ──────────────────────────────────────────────
# 2. Runner subprocess helper
# ──────────────────────────────────────────────

def _run_unit(prompt: str, timeout: int = 900) -> Tuple[Optional[str], Optional[Dict[str, Any]], int]:
    """Run `orchestrator run "<prompt>"` via subprocess.

    Returns (run_id, report_dict, exit_code).
    Timeout returns (None, {"error": "timeout"}, non-zero).
    """
    cmd = [
        sys.executable,
        "-m",
        "orchestrator",
        "run",
        prompt,
    ]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        exit_code = result.returncode
    except subprocess.TimeoutExpired:
        return None, {"error": "timeout"}, 1

    output = result.stdout + result.stderr

    # Extract run_id from output. The orchestrator CLI prints:
    #   "TASK-\d{8,}-[0-9A-Z]+"
    import re
    run_id_match = re.search(r"TASK-\d{8,}-[0-9A-Z]+", output)
    run_id = run_id_match.group(0) if run_id_match else None

    # Build a minimal report from stdout/stderr
    report: Dict[str, Any] = {"raw_output": output[-1000:]}
    m = re.search(r'"model_calls"\s*:\s*(\d+)', output)
    if m:
        report["model_calls"] = int(m.group(1))
    else:
        report["model_calls"] = None

    if run_id is not None:
        report["run_id"] = run_id
    else:
        report["run_id"] = None

    return run_id, report, exit_code


# ──────────────────────────────────────────────
# 3. Resume state management
# ──────────────────────────────────────────────

def _load_resume_state(state_path: Path) -> set:
    """Load the set of completed unit ids from the resume state file."""
    if state_path.exists():
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return set(data.get("completed_ids", []))
        except (json.JSONDecodeError, IOError):
            return set()
    return set()


def _save_resume_state(state_path: Path, completed_ids: List[str]) -> None:
    """Save the set of completed unit ids to the resume state file."""
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump({"completed_ids": completed_ids}, f, indent=2)


# ──────────────────────────────────────────────
# 4. Per-unit accounting
# ──────────────────────────────────────────────

def _read_run_outcome(state_dir: Path, run_id: str) -> Optional[Dict[str, Any]]:
    """Read a run's terminal state and model-call count from the state DB."""
    import sqlite3

    db_path = Path(state_dir) / "state.db"
    if not db_path.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT state FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is None:
            return None
        model_calls = conn.execute(
            "SELECT COUNT(*) AS n FROM events WHERE run_id = ? AND event = 'model_call'",
            (run_id,),
        ).fetchone()["n"]
        return {"state": row["state"], "model_calls": int(model_calls)}
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _unit_accounting(
    unit: Dict[str, Any],
    run_id: Optional[str],
    report: Optional[Dict[str, Any]],
    exit_code: int,
    timeout: int,
) -> Dict[str, Any]:
    """Produce honest accounting for one batch unit.

    Returns a dict with: run_id, terminal_state, model_calls, exists_on_disk,
    file_size, timed_out, error.
    """
    timed_out = False
    terminal_state: Optional[str] = None
    model_calls: Optional[int] = None
    error: Optional[str] = None

    if run_id is not None:
        # The durable record beats exit codes and stdout parsing: the run's
        # terminal state and its model calls live in the state DB.  Inferring
        # from exit codes reported failed runs as COMPLETED (a failed run that
        # printed a report exits 1, and the default below said COMPLETED).
        outcome = _read_run_outcome(Path(".orchestrator"), run_id)
        if outcome is not None:
            terminal_state = outcome.get("state")
            model_calls = outcome.get("model_calls")
        if terminal_state in ("FAILED", "CANCELLED", "BLOCKED"):
            error = report.get("run_error", "run failed") if report else "run failed"
        elif terminal_state is None:
            terminal_state = "UNKNOWN"
    elif exit_code != 0:
        error = (
            report.get("error", f"subprocess exit code {exit_code}")
            if report
            else f"subprocess exit code {exit_code}"
        )

    # Check whether the named path exists on disk
    path = unit.get("path", "")
    exists_on_disk = False
    file_size = 0
    if path:
        p = Path(path)
        if p.exists():
            exists_on_disk = True
            try:
                file_size = p.stat().st_size
            except OSError:
                file_size = 0

    if timed_out:
        terminal_state = "TIMEDOUT"

    return {
        "run_id": run_id,
        "terminal_state": terminal_state,
        "model_calls": model_calls,
        "exists_on_disk": exists_on_disk,
        "file_size": file_size,
        "error": error,
    }


# ──────────────────────────────────────────────
# 5. Dry-run plan
# ──────────────────────────────────────────────

def _dry_run_plan(spec_units: List[Dict[str, Any]]) -> None:
    """Print the dry-run plan: counts per kind/language, estimated calls."""
    from collections import Counter

    kind_counts: Counter = Counter()
    language_counts: Counter = Counter()

    for unit in spec_units:
        kind_counts[unit["kind"]] += 1
        language_counts[unit["language"]] += 1

    print(f"=== Dry-run plan: {len(spec_units)} units ===")
    print("Counts per kind:")
    for kind in sorted(kind_counts):
        print(f"  {kind}: {kind_counts[kind]}")
    print("Counts per language:")
    for lang in sorted(language_counts):
        print(f"  {lang}: {language_counts[lang]}")

    # Estimated model calls: ~6 per run per the council's cost note
    estimated_calls = 6 * len(spec_units)
    print(f"Estimated model calls: {estimated_calls} "
          f"(~6 per run x {len(spec_units)} runs).")

    print("Diversity validation: check for duplicate ids and (kind, name) pairs.")


# ──────────────────────────────────────────────
# 6. Main batch execution
# ──────────────────────────────────────────────

def run_batch(spec_path: str, *, resume: bool = False, limit: Optional[int] = None, dry_run: bool = False) -> Dict[str, Any]:
    """Execute the batch production run.

    Args:
        spec_path: Path to the JSON spec file.
        resume: If True, skip units whose ids are in the resume state.
        limit: Maximum number of units to run (None = all).
        dry_run: If True, print plan only, zero subprocess calls.

    Returns:
        A report dict with per-unit results and a summary.
    """
    spec_path = Path(spec_path)
    spec_units = _load_spec(spec_path)

    # Validate spec
    val_error = _validate_spec(spec_units)
    if val_error is not None:
        print(f"Spec validation rejected: {val_error}", file=sys.stderr)
        return {
            "status": "rejected",
            "reason": val_error,
            "units_processed": 0,
            "total_model_calls": 0,
            "unit_results": [],
        }

    # Kill-switch check
    if os.environ.get("ORCHESTRATOR_BATCH_PRODUCE", "") == "0":
        return {
            "status": "kill-switched",
            "reason": "ORCHESTRATOR_BATCH_PRODUCE=0",
            "units_processed": 0,
            "total_model_calls": 0,
            "unit_results": [],
        }

    # Dry-run
    if dry_run:
        _dry_run_plan(spec_units)
        return {
            "status": "dry-run",
            "planned_units": len(spec_units),
            "total_model_calls": 0,
            "units_processed": 0,
            "unit_results": [],
        }

    # Resume state
    state_path = Path(".agent_tasks") / "production_state.json"
    completed_ids = _load_resume_state(state_path)

    if resume:
        # Filter out already-completed units
        original_count = len(spec_units)
        spec_units = [u for u in spec_units if u["id"] not in completed_ids]
        print(f"Resume: skipping {original_count - len(spec_units)} already-completed units, "
              f"running {len(spec_units)} remaining.")
    else:
        # Fresh start — clear any previous state
        # We do NOT delete the file automatically; the user explicitly opts in
        # by not using --resume. But we report that we start fresh.
        pass

    # Apply limit
    if limit is not None:
        spec_units = spec_units[:limit]

    # Setup workspace and state dir
    workspace = Path.cwd()
    state_dir = workspace / ".orchestrator"
    state_dir.mkdir(parents=True, exist_ok=True)

    report: Dict[str, Any] = {
        "status": "running",
        "planned_units": len(spec_units),
        "units_processed": 0,
        "total_model_calls": 0,
        "unit_results": [],
        "completed_ids": [],  # track for resume state
    }

    # Get previously completed ids (fresh or resumed)
    all_completed = set()
    if resume:
        all_completed = completed_ids

    # Execute units sequentially
    for idx, unit in enumerate(spec_units, start=1):
        unit_id = unit["id"]
        kind = unit["kind"]
        name = unit["name"]
        path = unit["path"]
        prompt = unit["prompt"]
        language = unit["language"]

        # Skip if already completed (resume)
        if unit_id in all_completed:
            print(f"[SKIP] Unit {idx}/{len(spec_units)} id={unit_id} name={name} (already completed in resume state)")
            # Still record it as completed for the report
            all_completed.add(unit_id)
            report["completed_ids"].append(unit_id)
            report["units_processed"] = idx
            continue

        print(f"\n=== Unit {idx}/{len(spec_units)} ===")
        print(f"id: {unit_id}, kind: {kind}, name: {name}")
        print(f"path: {path}")
        print(f"language: {language}")

        # Run the orchestrator run
        run_id, run_report, exit_code = _run_unit(prompt, timeout=900)

        # Per-unit accounting
        accounting = _unit_accounting(unit, run_id, run_report, exit_code, 900)

        # Check if the named path exists on disk
        exists = accounting["exists_on_disk"]
        file_size = accounting["file_size"]
        terminal_state = accounting["terminal_state"]
        model_calls = accounting["model_calls"]
        error = accounting["error"]

        # Record completed id if the path exists on disk (succeeded)
        if exists:
            all_completed.add(unit_id)
            report["completed_ids"].append(unit_id)

        unit_result = {
            "unit_index": idx,
            "unit_id": unit_id,
            "kind": kind,
            "name": name,
            "path": path,
            "run_id": accounting["run_id"],
            "terminal_state": terminal_state,
            "model_calls": model_calls,
            "exists_on_disk": exists,
            "file_size": file_size,
            "error": error,
        }
        report["unit_results"].append(unit_result)
        report["total_model_calls"] += (model_calls if model_calls is not None else 0)
        report["units_processed"] = idx

        # Surface result
        status_marker = "OK" if exists else "FAIL/Missing"
        if error:
            status_marker += f" (error: {error})"
        if terminal_state == "TIMEDOUT":
            status_marker += " (timeout)"
        print(f"  -> run_id={run_id}, terminal={terminal_state}, "
              f"model_calls={model_calls}, exists_on_disk={exists} "
              f"(size={file_size}), {status_marker}")

        # Early exit: if we've hit the limit, stop
        if limit is not None and idx >= limit:
            print(f"Reached --limit of {limit}, stopping batch.")
            break

    # Finalize: determine overall status
    completed_count = len(set(report["completed_ids"]))
    failed_count = len([r for r in report["unit_results"] if not r.get("exists_on_disk")])
    missing_artifact_count = failed_count  # units where path doesn't exist on disk

    print("\n=== Batch Summary ===")
    print(f"status: {'completed' if missing_artifact_count == 0 else 'completed_with_missing'}")
    print(f"planned_units: {report['planned_units']}")
    print(f"units_processed: {report['units_processed']}")
    print(f"total_model_calls: {report['total_model_calls']}")
    print(f"completed: {completed_count}")
    print(f"failed (missing artifact): {failed_count}")
    print(f"missing-artifact count: {missing_artifact_count}")

    # Save resume state
    final_completed = sorted(all_completed)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    _save_resume_state(state_path, final_completed)
    print(f"Resume state saved to {state_path} ({len(final_completed)} completed ids)")

    report["completed_ids"] = final_completed
    return report


# ──────────────────────────────────────────────
# 7. CLI entry point
# ──────────────────────────────────────────────

def main(argv: Optional[List[str]] = None) -> int:
    """CLI entry point: python tools/batch_produce.py <spec> [--resume] [--limit N] [--dry-run]"""
    parser = argparse.ArgumentParser(description="Batch production driver for orchestrator prompts")
    parser.add_argument("spec", help="Path to the JSON spec file")
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Skip units whose ids are already in the resume state file",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of units to run (default: all)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print plan only, zero subprocess calls",
    )

    args = parser.parse_args(argv)

    # Kill-switch check early (before spec loading too, but after argparse)
    if os.environ.get("ORCHESTRATOR_BATCH_PRODUCE", "") == "0":
        print("Kill switch: ORCHESTRATOR_BATCH_PRODUCE=0; execution skipped.", file=sys.stderr)
        return 0

    result = run_batch(
        spec_path=args.spec,
        resume=args.resume,
        limit=args.limit,
        dry_run=args.dry_run,
    )

    # Print summary
    print("\n=== Batch Summary ===")
    print(f"status: {result['status']}")
    print(f"planned_units: {result['planned_units']}")
    print(f"units_processed: {result['units_processed']}")
    print(f"total_model_calls: {result['total_model_calls']}")
    completed_count = len(result.get('completed_ids', []))
    failed_count = sum(1 for r in result.get('unit_results', []) if not r.get('exists_on_disk'))
    print(f"completed: {completed_count}")
    print(f"failed (missing artifact): {failed_count}")

    for ur in result.get("unit_results", []):
        exists = ur.get("exists_on_disk", False)
        status = "OK" if exists else "MISSING"
        print(f"  unit {ur['unit_index']}: id={ur['unit_id']} {status} "
              f"(run_id={ur['run_id']}, state={ur['terminal_state']}, "
              f"model_calls={ur['model_calls']}, size={ur['file_size']})")

    if result["status"] in ("kill-switched", "dry-run", "rejected"):
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
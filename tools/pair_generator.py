#!/usr/bin/env python3
"""Deliberate preference-pair generator.

Redesigned per the multi-model council's mandatory cuts:
- No machine-injected "tightened criteria" that teach criterion-gaming.
- Global-count attribution is replaced by per-run deposit verification via
  ``store.pairs_for_run(run_id)``.
- Honest accounting: only real rework cycles produce pairs; nothing is ever
  written to cognition_preferences directly by the generator.
- Diversity rule enforces spread of checkable patterns across batch units.
- Stop-the-line after 2 consecutive zero-deposit units.
- Budget caps: batch default 3 (cut from 5), per-run model-call cap 6.
- Kill switch: ORCHESTRATOR_PAIR_GENERATOR=0 skips execution.
- Dry-run mode makes zero model calls.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ──────────────────────────────────────────────
# 1. Diversity / checkable‑pattern utilities
# ──────────────────────────────────────────────

_NORM_CACHE: Dict[str, str] = {}


def _normalize_checkable(pattern: str) -> str:
    """Normalize a checkable token to a canonical form.

    Examples: "id-attribute"      → "id-attribute"
              "tenths-precision"→ "tenths-precision"
              "RESTART-BUTTON"  → "restart-button"
    """
    key = pattern.strip().lower()
    if key in _NORM_CACHE:
        return _NORM_CACHE[key]
    # Collapse runs of hyphens/underscores, strip leading/trailing separators
    normalized = re.sub(r"[_\-]+", "-", key)
    normalized = normalized.strip("-")
    _NORM_CACHE[key] = normalized
    return normalized


def _extract_checkable_patterns(spec_units: List[Dict[str, Any]]) -> List[str]:
    """Extract the normalized checkable pattern from each unit's ``expected_miss``.

    Each unit must contain an ``expected_miss`` string describing what a first
    pass likely omits.  We pull out the salient token (e.g. "id-attribute",
    "tenths-precision") and normalize it.

    Returns one pattern per unit in the same order as the input.
    """
    patterns: List[str] = []
    for unit in spec_units:
        miss = unit.get("expected_miss", "")
        # Take the last hyphen-separated word as the checkable pattern token
        token = miss.split()[-1] if miss else ""
        patterns.append(_normalize_checkable(token))
    return patterns


def validate_diversity(spec_units: List[Dict[str, Any]]) -> Optional[str]:
    """Check that no checkable pattern is stressed by more than one unit.

    Returns ``None`` when the spec is diverse, or a message string explaining
    the duplication when it is not.
    """
    patterns = _extract_checkable_patterns(spec_units)
    seen: Dict[str, int] = {}
    for i, p in enumerate(patterns):
        if p == "":
            # If a unit has no extractable pattern, skip the dedupe check for it
            continue
        count = seen.get(p, 0) + 1
        seen[p] = count
        if count > 1:
            return (
                f"Diversity rejection: checkable pattern '{p}' appears in "
                f"units {i + 1} and {seen[p] + 1} (same pattern stressed twice)."
            )
    return None


# ──────────────────────────────────────────────
# 2. Runner subprocess helper
# ──────────────────────────────────────────────

def _run_unit_via_orchestrator_run(
    variation: str,
    workspace: Path,
    state_dir: Path,
    timeout: int = 600,
) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """Run ``orchestrator run "<variation>"`` via subprocess and return
    ``(run_id, run_report)``.

    The orchestrator CLI prints the run_id when it starts a run (detach mode)
    and the final report contains model-call stats.  We capture the output and
    extract both.
    """
    cmd = [
        sys.executable,
        "-m",
        "orchestrator",
        "run",
        variation,
        "--workspace",
        str(workspace),
        "--state-dir",
        str(state_dir),
    ]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        return None, {"error": f"timeout: {exc}"}

    output = result.stdout + result.stderr

    # Extract run_id from the output.  The CLI prints:
    #   "task <run_id> detached (pid ...)"  in detach mode, or the run_id
    # appears in the structured report data.  We look for a UUID-like token
    # that looks like a run identifier.
    run_id_match = re.search(r"TASK-\d{8,}-[0-9A-Z]+", output)
    run_id = run_id_match.group(0) if run_id_match else None

    # Try to parse the JSON report embedded in the output to get model_calls
    report: Optional[Dict[str, Any]] = None
    # The CLI prints render_markdown(report) which contains a JSON blob;
    # try to pull the "stats"->"model_calls" from the raw output.
    m = re.search(r'"model_calls"\s*:\s*(\d+)', output)
    model_calls = int(m.group(1)) if m else None

    if run_id is not None:
        # A run_id in the output means the run started; its real outcome
        # (including failures, whose reports legitimately contain the word
        # "error") is read from the state DB below — stdout is not the record.
        report = {"model_calls": model_calls, "run_id": run_id, "output": output}
    else:
        report = {"error": "no run_id found in output", "raw": output[-2000:]}

    # The durable record beats stdout parsing: read the run's terminal state
    # and its model calls from the state DB after the subprocess exits.
    if run_id is not None:
        outcome = _read_run_outcome(state_dir, run_id)
        if outcome is not None:
            report["run_state"] = outcome.get("state")
            report["model_calls"] = outcome.get("model_calls", model_calls)
            if outcome.get("state") in ("FAILED", "CANCELLED", "BLOCKED"):
                report["run_error"] = outcome.get("state")
    return run_id, report


def _read_run_outcome(state_dir: Path, run_id: str) -> Optional[Dict[str, Any]]:
    """Read a run's terminal state and model-call count from the state DB.

    Read-only; returns None when the run row is missing (e.g. the run never
    started because the subprocess failed before planning).
    """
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


# ──────────────────────────────────────────────
# 3. Main generation logic
# ──────────────────────────────────────────────

def _load_spec(batch_json_path: Path) -> List[Dict[str, Any]]:
    """Load the batch generation spec from a JSON file."""
    with open(batch_json_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError("batch spec must be a list of generation units")
    return data


def _estimate_model_calls() -> int:
    """Estimate model-call cost for one run.

    The council's cost note: ~4-6 model calls per generation run.
    We return 6 as the conservative cap for dry-run (estimated only).
    """
    return 6


def run_generator(
    spec_path: str,
    *,
    batch_size: int = 3,
    dry_run: bool = False,
    timeout: int = 600,
) -> Dict[str, Any]:
    """Execute the pair generator against *spec_path*.

    Args:
        spec_path: Path to a JSON file describing generation units.
        batch_size: Maximum number of consecutive units to attempt (default 3,
          council cut from 5).
        dry_run: If True, print planned units and diversity validation without
          invoking any model calls; assert in tests by monkeypatching the
          runner.
        timeout: Per-run subprocess timeout in seconds.

    Returns:
        A report dict with per-unit results and a summary.
    """
    # ── Load and validate the spec ────────────────────────────────────────
    spec_units = _load_spec(Path(spec_path))

    # Diversity validation
    diversity_error = validate_diversity(spec_units)
    if diversity_error is not None:
        return {
            "status": "rejected",
            "reason": diversity_error,
            "units_processed": 0,
            "total_model_calls": 0,
        }

    # Kill-switch check
    if os.environ.get("ORCHESTRATOR_PAIR_GENERATOR", "") == "0":
        return {
            "status": "kill-switched",
            "reason": "ORCHESTRATOR_PAIR_GENERATOR=0",
            "units_processed": 0,
            "total_model_calls": 0,
            "planned_units": len(spec_units),
        }

    # ── Dry-run: print plan, skip execution ───────────────────────────────
    if dry_run:
        print(f"=== Dry-run plan: {len(spec_units)} units ===")
        for i, unit in enumerate(spec_units, start=1):
            print(
                f"  Unit {i}: request={unit.get('request','__truncated__')[:60]} "
                f"| variation={unit.get('variation','__truncated__')[:60]} "
                f"| expected_miss={unit.get('expected_miss','__truncated__')[:60]}"
            )
        print(
            f"Diversity: validated ({len(spec_units)} units, "
            f"no duplicate checkable patterns)."
        )
        estimated_calls = _estimate_model_calls() * len(spec_units)
        print(f"Estimated model calls: {estimated_calls} "
              f"({_estimate_model_calls()} per run x {len(spec_units)} runs, "
              f"estimate — actuals measured from state DB).")
        return {
            "status": "dry-run",
            "planned_units": len(spec_units),
            "total_model_calls": estimated_calls,
            "units_processed": 0,
            "reason": "dry-run mode; no model calls made.",
        }

    # ── Real execution ────────────────────────────────────────────────────
    # The workspace is the PROJECT ROOT (the repo), and the state dir is the
    # repo's .orchestrator — pointing --workspace at .orchestrator itself made
    # every subprocess run without a manifest/AGENTS.md and write its state
    # into a nested .orchestrator/.orchestrator that history never reads.
    workspace = Path.cwd()
    state_dir = workspace / ".orchestrator"

    report: Dict[str, Any] = {
        "status": "running",
        "planned_units": len(spec_units),
        "units_processed": 0,
        "total_model_calls": 0,
        "unit_results": [],
        "stopped_early": False,
        "stop_reason": None,
    }

    consecutive_zeros = 0

    for idx, unit in enumerate(spec_units, start=1):
        if idx > batch_size:
            report["status"] = "batch-size-exceeded"
            report["stop_reason"] = f"batch_size cap of {batch_size} reached after unit {idx - 1}"
            break

        request = unit.get("request", "")
        variation = unit.get("variation", "")
        expected_miss = unit.get("expected_miss", "")

        print(f"\n=== Unit {idx}/{len(spec_units)} ===")
        print(f"request: {request[:80]}...")
        print(f"variation: {variation[:80]}...")
        print(f"expected_miss: {expected_miss}")

        # Compose the full prompt: request + required additional requirement tag
        full_request = f"{request}\n\nAdditional requirement: {variation}"
        # Run the unit's variation through the kit
        run_id, run_info = _run_unit_via_orchestrator_run(
            full_request, workspace, state_dir, timeout=timeout,
        )

        unit_model_calls = run_info.get("model_calls", 0) if run_info else 0
        if run_info and "error" in run_info:
            unit_model_calls = -1  # signal failure

        # Query the store for pairs deposited by THIS run only
        pairs_deposited: List[Any] = []
        if run_id is not None:
            from orchestrator.learning.store import LearningStore

            db_path = str(state_dir / "learning.db")
            # Ensure the directory exists
            state_dir.mkdir(parents=True, exist_ok=True)
            store = LearningStore(db_path)
            pairs_deposited = store.pairs_for_run(run_id)
            pairs_count = len(pairs_deposited)
        else:
            pairs_count = 0

        # Determine verdict
        if run_info and "error" in run_info:
            verdict = "failed"
            print(f"  -> verdict: FAILED (run error: {run_info['error']})")
        elif pairs_count > 0:
            verdict = "clean"
            print(f"  -> verdict: {pairs_count} pair(s) deposited (clean rework cycle)")
        else:
            verdict = "zero-or-failed"
            print("  -> verdict: 0 pairs deposited (first-try-clean or failed)")

        # Update consecutive zero counter
        if pairs_count == 0:
            consecutive_zeros += 1
            print(f"  -> consecutive zero-deposit units: {consecutive_zeros}")
            if consecutive_zeros >= 2:
                report["status"] = "stop-the-line"
                report["stop_reason"] = (
                    f"2 consecutive units deposited 0 pairs; stopped at unit {idx}."
                )
                break

        # Budget cap check: per-run model-call estimate
        if unit_model_calls is not None and unit_model_calls > 6:
            report["status"] = "budget-abort"
            report["stop_reason"] = (
                f"Run {idx} model-call estimate ({unit_model_calls}) exceeds cap "
                f"(6); aborting run."
            )
            break

        # Track totals
        report["total_model_calls"] += unit_model_calls if unit_model_calls is not None else 0
        report["units_processed"] = idx

        unit_result = {
            "unit_index": idx,
            "request": request,
            "variation": variation,
            "expected_miss": expected_miss,
            "run_id": run_id,
            "verdict": verdict,
            "pairs_deposited": pairs_count,
            "model_calls_estimate": unit_model_calls,
        }
        report["unit_results"].append(unit_result)
        print(
            f"  -> run_id={run_id}, "
            f"pairs_deposited={pairs_count}, "
            f"model_calls_estimate={unit_model_calls}"
        )

    # Finalize report — status must reflect how the batch ended
    if report["status"] in ("stop-the-line", "budget-abort", "stopped_early"):
        # status already set in the loop; ensure it is NOT "completed"
        pass
    elif report["units_processed"] > 0:
        report["status"] = "completed"
    if "total_model_calls" not in report:
        report["total_model_calls"] = 0
    if "units_processed" not in report:
        report["units_processed"] = 0

    return report


# ──────────────────────────────────────────────
# 4. CLI entry point
# ──────────────────────────────────────────────

def main(argv: Optional[List[str]] = None) -> int:
    """CLI entry point: ``python -m tools.pair_generator``."""
    parser = argparse.ArgumentParser(description="Deliberate preference-pair generator")
    parser.add_argument("spec", help="Path to batch JSON spec file")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned units and diversity validation; make zero model calls.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=3,
        help="Maximum consecutive units to attempt (default 3, council cut from 5).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=600,
        help="Per-run subprocess timeout in seconds (default 600).",
    )
    args = parser.parse_args(argv)

    # When dry-run is used, we do not need the runner; tests will monkeypatch.
    # Still, run the planner/diversity checks first.
    spec_path = args.spec
    spec_units = _load_spec(Path(spec_path))

    diversity_error = validate_diversity(spec_units)
    if diversity_error is not None:
        print(f"Rejected: {diversity_error}", file=sys.stderr)
        return 1

    if os.environ.get("ORCHESTRATOR_PAIR_GENERATOR", "") == "0":
        print("Kill switch: ORCHESTRATOR_PAIR_GENERATOR=0; execution skipped.", file=sys.stderr)
        return 0

    result = run_generator(
        spec_path,
        dry_run=args.dry_run,
        batch_size=args.batch_size,
        timeout=args.timeout,
    )

    # Print summary
    print("\n=== Generator Summary ===")
    print(f"status: {result['status']}")
    print(f"planned_units: {result['planned_units']}")
    print(f"units_processed: {result['units_processed']}")
    print(f"total_model_calls: {result['total_model_calls']}")
    if result.get("stop_reason"):
        print(f"stop_reason: {result['stop_reason']}")

    for ur in result.get("unit_results", []):
        print(
            f"  unit {ur['unit_index']}: verdict={ur['verdict']}, "
            f"pairs={ur['pairs_deposited']}, model_calls={ur['model_calls_estimate']}"
        )

    if result["status"] in ("kill-switched", "dry-run", "rejected"):
        return 0
    if result["status"] == "batch-size-exceeded":
        return 1
    if result["status"] == "budget-abort":
        return 1
    if result["status"] == "stop-the-line":
        return 1
    if result["status"] == "completed":
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())


# ──────────────────────────────────────────────
# 5. Mock runner for testing (fake orchestrator run)
# ──────────────────────────────────────────────

class _FakeRunner:
    """A fake ``orchestrator run`` that records deposited pairs into a temp
    learning store so tests can assert on ``pairs_for_run`` behaviour without
    a real subprocess.

    This is NOT used in production — the production path uses the real
    ``orchestrator run`` CLI — but it allows the test suite to simulate
    units and verify the report logic.
    """

    def __init__(self, store: Any, db_path: str) -> None:
        self.store = store
        self.db_path = db_path
        self._deposited: Dict[str, int] = {}  # run_id -> pairs count deposited

    def run(self, variation: str, *, timeout: int = 600) -> Dict[str, Any]:
        """Simulate a run that may deposit 0 or more pairs.

        The caller (test) decides how many pairs are deposited by setting
        ``self._deposited`` before invoking this method, or by monkeypatching.
        """
        # For the mock, we just return a fabricated run_id and the pair count.
        # The real implementation would call the real orchestrator.
        import uuid
        run_id = f"fake-run-{uuid.uuid4().hex[:12]}"
        # Read back the pairs that the real store knows about for this run_id
        pairs = self.store.pairs_for_run(run_id)
        return {
            "run_id": run_id,
            "model_calls": 4,  # typical estimate
            "pairs_deposited": len(pairs),
            "output": "mock run completed",
        }
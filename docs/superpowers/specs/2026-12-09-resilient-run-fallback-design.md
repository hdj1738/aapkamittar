# Design: make runs fail-forward — fallback chain instead of dead stops

Date: 2026-12-09. The kit dies at three points (traced, file:line evidence):
planner exhaustion (planner.py:274-281), broken criteria path extraction
(verification.py:614-615) plus identical-failure guard (supervisor.py:1567), and
any-failed-task → FAILED with no salvage (supervisor.py:2558-2568).

## Intent and the why

The user's goal is the kit's *ability*, not the artifacts. Today a single planner
mistake or one broken criterion kills the whole run and blocks dependents. The
kit must instead detect, repair, salvage, and continue — and report honestly what
it could not do.

## Goals / non-goals

- Goals: (1) fix the path-extraction bug so criteria check the real path;
  (2) rework feedback includes expected vs actually-delivered paths, so the
  worker can self-correct instead of repeating; (3) when the planner exhausts
  attempts, build a deterministic fallback plan from the request instead of
  dying; (4) verdict distinguishes COMPLETED_WITH_FAILURES from FAILED — a run
  that delivers its primary artifact with partial failure is not a dead loss;
  (5) identical-failure guard escalates to a strategy change, not just a stop.
- Non-goals: no weakening of role/scope safety (the manifest stays the
  envelope); no auto-approval of unmet criteria; no changes to human gates;
  no quota-raising behavior. Fallbacks must stay inside the manifest's
  default-deny envelope.

## Approaches (considered, one picked)

1. Raise max_plan_attempts / add model tiers — rejected: the repetition is
   deterministic (broken path check), more attempts burn quota on the same bug.
2. Wrap each failing stage in try/except and continue — rejected: hides defects,
   produces unverified output. Fail-forward ≠ fail-blind.
3. **Layered repair (chosen):** fix the extraction bug at the source; add
   delivery-mismatch detection that turns a real mismatch into actionable rework
   feedback (expected vs actual paths); deterministic fallback plan when the
   planner can't converge (single task, the requested deliverable, role chosen
   from the manifest's writable envelope for the requested scope); verdict
   promotes COMPLETED when the primary deliverable exists even if auxiliary
   tasks failed, recorded as `degraded` in the report.

Each layer has its own test. Nothing about the repair bypasses the interceptor
or writes outside role writable paths.

## Parts of the how (my calls, flagged for the human)

- The fallback plan is *derived*, not stored: request + manifest writable paths
  → one task, role = the first role whose writable set covers the inferred
  target directory, criteria = the request's own checkable statements.
- Verdict taxonomy gains `COMPLETED_WITH_FAILURES` (new terminal state) — the
  report lists which tasks failed; `verified_success` semantics unchanged for
  clean runs. If the primary task failed, the run stays FAILED (honest).
- The identical-failure guard, after detecting a repeat, escalates once to a
  strategy-change rework (feedback now includes the delivery mismatch data);
  a second repeat still stops the loop (no infinite rework).

## What's left to the builder

Five changes with tests: (1) `_criterion_text` preserves underscores/paths
(verification.py); (2) delivery-mismatch detection in the supervisor path that
already computes QA outcome (supervisor.py ~1468-1597); (3) fallback plan
constructor (planner.py, new function + wiring at the give-up point);
(4) verdict/report change (supervisor.py _finalize_run + report writer);
(5) tests per change + one E2E that a planner-hostile prompt still delivers.
Repo conventions: unittest (not pytest), .venv/bin/python, verify via
tools/repo-verify skill commands.
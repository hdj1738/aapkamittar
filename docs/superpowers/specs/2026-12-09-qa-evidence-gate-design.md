# Design: QA rejections must cite evidence on unverifiable criteria

Date: 2026-12-09. Failure: TASK-20261209163820-B9C332 — the planner wrote a
behavioral criterion ("Game logic works: player choice, random computer
choice…"), the kit's own checker correctly marked it `unverified` (events:
"unverified: HTML file generated at inferred path; unverified: frontend
component"), and the QA model twice ruled it `not met` with no concrete
defect cited. The delivered file contained the logic (Math.random, listeners,
scoring). Rework cap (1) killed the run.

## Intent

A QA rejection is a correctness gate only when it names a defect the worker
can act on. A model's bare judgment on an uncheckable criterion is opinion,
not evidence — and today it fails runs (and would flood preference data with
noise). The kit must distinguish "this is broken, here is where" from "I
cannot verify this from the files".

## The fix

In the QA outcome path (supervisor `_run_qa` handling / verification gate):
when a criterion is **not mechanically verifiable** (no checkable token — no
file path, no contains/grep/regex trigger — i.e. the checker already reports
it `unverified`) and the QA decision is REJECT/REQUEST_REWORK, require
**concrete evidence**: the QA payload's per-criterion `evidence` must cite a
specific location or content gap (the existing genuine-defect shape — e.g.
"greet function missing from the delivered file" with a file path).

- With concrete evidence → current behavior unchanged: reject, rework, and
  the genuine-defect test stays green.
- Without evidence → the criterion counts as **unverified** (reported in the
  run report's unverified list, verdict `implemented_unverified` semantics
  already exist) instead of blocking the task. The QA decision is downgraded
  only for that criterion; any other criterion with evidence still gates.

Non-goals: no change to the checker, no change to genuine-defect handling, no
auto-accept of unmet mechanical checks (exists/grep still hard-fail).

## Tests (before implementation)

- QA rejects an unverifiable criterion with evidence → task reworks (current
  behavior; the existing genuine-defect test keeps passing unchanged).
- QA rejects an unverifiable criterion with NO concrete evidence → task
  completes, criterion reported unverified, verdict reflects unverified.
- QA rejects a MECHANICALLY VERIFIABLE criterion (file missing) with no
  evidence → still fails (the checker's verdict stands).
- Mixed: one evidenced + one bare unverifiable → evidenced one gates, bare
  one is reported unverified.
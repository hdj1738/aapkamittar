# Design: deliberate preference-pair generator

Date: 2026-12-10. Training's data gate (200 pairs) has real capture machinery
(commit 9346778: reject→accept cycles deposit pairs) but organic supply is
starving: the reliability fixes made first-try-clean runs the norm, and pairs
only come from rework cycles. 5 consecutive clean runs deposited 0 pairs.

## Intent

Manufacture rework cycles *honestly* so the pair corpus grows at a usable rate.
The kit does the work; the generator only chooses prompts that make one
checkable criterion naturally fail on the first attempt, forcing a real
QA reject → worker rework → accept cycle. Every pair remains genuine training
material (a rejected attempt vs the accepted one for the same task).

## The mechanism

`tools/pair_generator.py` (stdlib only, no new deps):

- Input: a batch spec — a list of small project requests plus, per request, a
  "tightened variant" prompt: the same deliverable with ONE additional
  checkable criterion that a natural first pass misses (e.g. base: "single
  self-contained index.html with a score display"; tightened adds: "the score
  element must declare id=\"score\"" — checkable, natural to omit first pass).
- Run each tightened prompt through the kit (`orchestrator run`, existing CLI)
  sequentially, bounded by a batch size and a per-run timeout.
- The existing run-loop capture (9346778) deposits the pair when the task
  recovers. The generator verifies deposit: after each run it reads
  `cognition_preferences` count and reports the delta.
- Guardrails: batch size cap (default 5 runs), kill switch
  `ORCHESTRATOR_PAIR_GENERATOR=0`, dedupe by request signature (never re-run an
  identical prompt in one batch), dry-run mode that prints the planned prompts
  without spending model calls.
- Honest accounting: a tightened run that passes first-try (no rework) yields no
  pair — reported as such, never fabricated. A tightened run that FAILS yields
  no pair and is reported as a failed generation.

## Non-goals

- No fake pairs, no synthetic handoffs, no writing to cognition_preferences
  directly — pairs come only from real runs.
- No changes to QA, the rework loop, or the capture path.
- No quota bypass: each run costs what it costs; batch caps keep it bounded.

## Tests

- Batch spec validation (duplicate request rejection, cap enforcement)
- Dry-run makes zero model calls (mock the runner, assert no invocation)
- Delta reporting: given a mock runner that records a rework cycle, the report
  shows pairs produced/attempted; a first-try-clean run is reported as 0 pairs
- Kill switch disables execution

## Cost note

Each generation run is 1 planner call + 1-2 worker calls + QA + audit (≈4-6
model calls). Default batch of 5 ≈ 25-30 calls. That is the deliberate price
of accelerating a 200-pair gate; documented in the report output.
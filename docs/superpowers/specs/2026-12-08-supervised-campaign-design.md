# Design: first supervised campaign (combined)

Date: 2026-12-08. Approved by the human partner as a batch ("go ahead with ur pick —
combined campaign"). Per docs/autonomy-roadmap.md rung 2: human approves the batch
design once; the kit drafts, tests, and reviews; the human watches.

## Intent and the why

One campaign that advances all three routes at once: the kit's brain (calibration),
its pipeline (planner reliability measured, not guessed), and a shipped product
(the games portfolio). A single supervised batch produces real product, real
episodes, and real planner data at the same time.

## Goals

- G1: A calibration report that checks recorded shadow predictions against actual
  run outcomes with measured numbers (accuracy, brier, per-class breakdown).
  Read-mostly over `.orchestrator/learning.db`. No gate weakened.
- G2: A ranked planner failure taxonomy from recorded live runs, with evidence per
  class — measurement only, no planner code changes this batch.
- G3: Six finished self-contained games (snake, pong, breakout, mole, typing,
  memory) in the 2048 pattern, plus a real portfolio page that links them, plus
  removal of the two stray duplicate 2048 files.

## Non-goals / anti-goals

- No live model spend this batch beyond at most one smoke call if a lane needs it.
- No changes to orchestrator/, tests of the core runtime, or governance. (Kit lanes
  write only tools/ and one new test file; game lanes write only game HTML.)
- No new dependencies, no bundler, no framework — plain HTML/CSS/JS.
- Not a fix campaign: planner fixes are a later batch once G2 ranks the classes.
- Deleting the stray duplicates only after hash-verifying they duplicate the 2048
  work; untracked files, no history loss.

## Constraints

- Games: single self-contained index.html per game, inline CSS+JS, no external
  files, no TypeScript, keyboard/pointer input, score, win/lose or game-over
  state. Verified with `node --check` on extracted JS.
- snake and breakout have PRDs (docs/prd_snake.md, docs/PRD_breakout_game.md) —
  implement to the PRD. pong, mole, typing, memory have no PRD: implemented as
  the canonical classics — my call, stated here, approved by batch approval.
- 2048 at src/components/games/puzzle2048/index.html is the reference pattern
  (path reference, not content copy).

## Approach (ways considered)

1. Games only (visible product, no kit depth) — rejected: orthogonal to the thesis.
2. Calibration + planner fixes only (kit depth, no product) — rejected: nothing to
   show the human; fixes before measurement.
3. Combined batch (chosen): three routes in one supervised pass, disjoint write
   scopes so lanes run in parallel.

## How it gets made (calls I made)

- Lane split: L1 calibration (tools/calibration_report.py + one test), L2 planner
  taxonomy (docs/planner-reliability-2026-12-08.md only), L3a snake+pong,
  L3b breakout+mole, L3c typing+memory+portfolio+stray cleanup.
- Portfolio page replaces games/portfolio/index.html (currently a duplicate 2048).
- Human sees the games via a local HTTP server started at the end of the batch;
  URLs reported, nothing deployed.
- Commit each lane's work as its own commit after I reconcile diffs; the user's
  "see what games it made" is satisfied by running verification output + URLs.

## What's left to the builder

Per-game implementation to spec, calibration math over the existing shadow
predictions table, taxonomy counting from existing run records. All mechanical
given this doc; questions come back to me, not to the human.
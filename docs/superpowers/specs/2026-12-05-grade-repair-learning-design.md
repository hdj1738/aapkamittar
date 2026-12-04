# Design — Grade repair for the CAT kit: contract workspace, self-running verification, deployment, and stepped self-learning

**Date:** 2026-12-05
**Status:** awaiting approval
**Author:** Orchestrator (design), to be planned with superpowers:writing-plans

## Intent and why

An independent audit graded the project **B-**. The deductions were: (1) the macOS
deployment is blocked on OS-level provisioning; (2) `TASK_02_API` from the declared
`task_spec.json` was never implemented (`src/api/` does not exist); (3) the UI
components are placeholder stubs that ignore the shared types contract
(`src/types/index.ts`); (4) the kit should be *smarter and more self-learning*.

The user's answers that shape this design:

- "All of them go in steps" — the three gaps named in `docs/learning.md` are built in
  three sequential, independently shippable steps.
- "I don't want to run the project every time by telling you to do it; I need to be
  able to do it myself" — every deliverable ships with a command *the user can run*:
  one verification entry point covering Python and TypeScript, one documented
  command per manual step.
- "Any architectural change must be thoroughly thought through and then only done" —
  this design makes the minimum set of changes; anything beyond it (new
  dependencies, contract edits, new engines) is escalated, not assumed.

## Current state (verified)

- Python orchestrator with a large unittest suite (`tests/`, 50+ files). Project
  reports claim green (492 in `PHASE1_ENGINEERING_REPORT.md`, 813 in
  `CRITICAL_REVIEW_REPORT.md`); **exact count is re-run by the verification lane
  before sign-off and never assumed** — the working tree also has uncommitted
  changes, so the historical numbers are not evidence of the current state.
- **Learning loop already exists**: `orchestrator/learning/` (engine, store, models,
  CLI) with capture → propose → validate → retrieve → apply → measure, wired into
  `orchestrator/supervisor.py` (`_learning_engine`, `_capture_learning`,
  `_retrieve_lessons`). `docs/learning.md` names three gaps: lessons shape only the
  planner prompt; no HTTP API for lessons; retrieval is deterministic token overlap.
- `src/` workspace: contract `src/types/index.ts` (140 lines: enums, core models,
  JSON-RPC types, `TaskListProps`, `ModelUsageTableProps`, validation types),
  three stub components, no `src/api/`. **No `package.json`, no `tsc`, no Node test
  runner anywhere in the repo** — nothing mechanically enforces the contract today.
  Node 26.13 / npm 11.20 are installed; Node's strip-only TS mode rejects the
  contract's `enum` syntax (verified empirically here: running `node` on an
  `export enum` file fails with `ERR_UNSUPPORTED_TYPESCRIPT_SYNTAX`); the npm
  registry is reachable (`npm view typescript version` → 7.0.2; the lane pins
  `^5.x` for known-stable `tsc` behavior).
- Deployment blockers (from `COMPLETION_STATUS`): 8 service users, group
  `mcp_agents` GID 10000, `/var/run/mcp_governance` 0750, launchd definitions —
  all privileged operations.

## Goals / non-goals / anti-goals

**Goals**

1. `src/` becomes a real, verified workspace: `tsc --noEmit` and unit tests prove the
   components and API use the contract; `TASK_02_API` exists as typed REST + JSON-RPC
   endpoints over `node:http` with zero runtime dependencies.
2. One command verifies everything: `./verify.sh` (extended) and `npm run verify`
   for `src/`; the user can run either without the agent.
3. Deployment becomes a single documented, re-runnable provisioning script the user
   runs with `sudo`; nothing destructive, everything logged.
4. Learning reaches QA and the auditor, then a read-only HTTP surface, then
   (optional, env-gated) semantic retrieval — each step independently shippable with
   tests and no change to validated-lesson semantics.

**Non-goals**

- Rewriting the orchestrator itself; touching the shared contract's *content*;
  introducing runtime npm dependencies; changing LiteLLM routing or model choices;
  GUI redesign.

**Anti-goals (failure even if it "works")**

- Any component/API drifting from `src/types/index.ts` (the exact B- deduction).
- A learning feature that can override policy (docs/learning.md's rule: lessons are
  advisory, never authoritative).
- A verification command the user can't run on a clean checkout.
- Silent architecture changes: new deps, engine swaps, or contract edits require an
  explicit approval round.

## Constraints

- `src/types/index.ts` is the single source of truth for `src/` (AGENTS.md §10);
  workers import from it only.
- Worker isolation per `task_spec.json`: UI and API have disjoint directories.
- No network-dependent steps in the verify path except `npm ci` when
  `src/package.json` exists (dev-only `typescript`).
- Orchestrator changes follow the repo's gates: ruff, pyright, bandit, gitleaks,
  full unittest suite.

## Deliverable 1 — `src/` workspace: contract-first API and UI

**Approaches considered**

- *A (chosen): minimal `src/package.json`, `typescript` as the only devDependency.*
  `tsc --noEmit` becomes the mechanical gate; `npm test` runs `node --test` on the
  compiled output. Contract untouched. Cost: one `npm i` (network).
- *B: convert contract enums to erasable `const` objects so Node runs the TS
  directly.* Rejected as primary: it edits the shared contract (an architectural
  change the user reserved for thorough approval) and loses `tsc` semantics. Kept as
  the documented fallback if the network install fails.
- *C: leave `src/` as-is and fix docs only.* Rejected: it is literally the deduction.

**Design**

- `src/api/` (TASK_02_API, backend lane, imports from `../types/index.ts` only):
  - `src/api/server.ts` — `node:http` server; routes `GET /api/health`,
    `/api/agents`, `/api/tasks`, `/api/model-usage`, `POST /api/policy/check`
    (request/response typed `PolicyDecision`), `POST /api/rpc` (contract
    `JsonRpcRequest`/`JsonRpcResponse`/`JsonRpcError`, error codes from
    `JsonRpcErrorCode`), 404/400/405 JSON errors; no filesystem or shell surface.
  - `src/api/routing.ts` — minimal typed router + in-memory fixture store seeded
    with contract-typed data.
  - `src/api/policy.ts` — `checkPolicy(role, tier, action): PolicyDecision`.
  - `src/api/rpc.ts` — JSON-RPC dispatch with contract error shapes.
  - `src/api/__tests__/*.test.ts` — `node:test`: status codes, contract-shaped
    bodies, error codes, denied tiers.
- `src/components/` (UI lane, imports from `../types/index.ts` only):
  - `TaskList.tsx` implementing `TaskListProps` (renders `Task[]`, calls
    `onTaskStatusChange`); `ModelUsageTable.tsx` implementing `ModelUsageTableProps`
    (renders `ModelUsage[]` with `TaskComplexity`/cost formatting);
    `Counter.tsx` and `UserCard.tsx` typed with `ComponentProps`; `TestComponent.tsx`
    removed (it was pure scaffolding).
  - `src/components/__tests__/*.test.tsx`-free: testing React DOM needs a renderer
    dependency; instead, tests import the prop-typed modules and assert handler
    wiring through exported pure helpers (keeps zero runtime deps).
- `src/package.json`: `typecheck` → `tsc --noEmit`; `build` → `tsc -p .`;
  `test` → `npm run build && node --test dist-test/`; `verify` → typecheck + build +
  test. `tsconfig.json` includes `src/**` and `src/api/__tests__`. `typescript` is
  pinned at `^5.x` (the only devDependency; `^7` exists but is not battle-tested for
  this repo's expectations).
- Prerequisites documented in `README.md` "How to verify": `.venv` with
  `requirements-dev.txt` (+ gitleaks) for `./verify.sh`; Node/npm for the `src/`
  lane. Both are runnable by the user without the agent.
- Root `verify.sh` gains a `src/` lane: if `src/node_modules` exists after `npm ci`,
  run `npm run verify` inside `src/`. Documented in `README.md` under "How to
  verify".

**Decision left to the builder:** none beyond "fixture store is in-memory" — the
contract defines no persistence contract, and inventing a DB is scope creep.

## Deliverable 2 — macOS deployment provisioning (user-executed, agent-written)

`tools/provision_macos.sh` (+ `tools/launchd/*.plist.template`):

- `--dry-run` prints every command; default is prompted, re-runnable (idempotent:
  checks for existing user/group before creating), logs to `mcp_audit.log`-style
  output.
- Creates group `mcp_agents` GID 10000; 8 service users
  (`mcp_orchestrator, mcp_pm, mcp_sa, mcp_tp, mcp_fe, mcp_be, mcp_qa, mcp_ca`) in
  that group; `/var/run/mcp_governance` 0750 root:`mcp_agents`; installs launchd
  plists for the launcher daemon.
- `docs/deployment-macos.md`: prerequisites, exact `sudo ./tools/provision_macos.sh`
  command, post-checks (`dscl . -list /Users | grep mcp_`, `ls -ld
  /var/run/mcp_governance`), and the free-tier LiteLLM API key note.
- The agent **cannot** run it (no sudo password): the user runs it; `COMPLETION_STATUS`
  is updated by the agent after the user pastes evidence. This is the one external
  manual step; everything else the agent runs and shows.

## Deliverable 3 — smarter, more self-learning (three steps, independently shippable)

Step 1 — **Lessons reach QA and the auditor.**

- `engine.retrieve()` already returns validated lessons by token match and writes
  `Application` rows; the supervisor renders the advisory block into the *planner*
  prompt only. Extend: same renderer, same "advisory never overrides" banner, now
  also composed into the QA and code-auditor prompt builders; applications record
  which role consumed the lesson (`role` field, default `planner` for existing rows
  — additive store migration).
- Events reuse the existing `lessons_retrieved` (governance category); no new
  taxonomy needed. `docs/learning.md` "Not implemented yet" bullets updated per
  step.

Step 2 — **Read-only HTTP API for lessons.**

- `orchestrator/api.py` gains `GET /api/lessons` (filter by status) and
  `GET /api/lessons/{lesson_id}`, backed by a new read-only
  `orchestrator/learning/query.py` service over `<state_dir>/learning.db`
  (same `connect_readonly` discipline as `replay.py`), same bearer-token auth.
  Tests follow `tests/test_api.py` patterns.

Step 3 — **Semantic retrieval, env-gated, never authoritative.**

- New `orchestrator/learning/embeddings.py`: providers selected by env
  `LEARNING_EMBEDDING_MODEL` (e.g. `groq/...`); embeddings computed through the
  existing LiteLLM gateway call shape (`litellm/routing.py`), cached in a
  `learning_embeddings` table keyed by text hash. **Default off** — with no env var
  set, behavior is byte-identical to today's token matching (deliberate: provider
  quota is a documented constraint, Groq free tier ~30 RPM).
- Retrieval = token overlap ∩(cosine ≥ threshold, only validated lessons); every
  retrieval still writes `Application` rows; provider failure or timeout falls back
  to token matching and emits `learning_retrieval_fallback` (governance). Pure
  function `rank_lessons(...)` unit-tested for: cache hit, quota failure, threshold
  boundary, fallback equivalence.

## Verification (what "done" means, per lane)

| Lane | Command | Evidence |
|---|---|---|
| Python + lint + security | `./verify.sh` | exit 0, "VERIFY: clean" |
| New orchestrator tests | `.venv/bin/python -m unittest discover -s tests -p "test_*.py"` | exit 0, counts |
| `src/` contract workspace | `(cd src && npm ci && npm run verify)` | exit 0, tsc clean, node --test pass |
| Provisioning script | `bash -n tools/provision_macos.sh` + `./tools/provision_macos.sh --dry-run` | syntax clean, dry-run output |
| Deployment (external) | user-runs `sudo ./tools/provision_macos.sh` | pasted output; then `COMPLETION_STATUS` updated |

## Delegation lanes (disjoint write scopes)

1. `src/api/` + `src/tsconfig.json` + `src/package.json` — backend lane.
2. `src/components/` — frontend lane.
3. `tools/provision_macos.sh` + `tools/launchd/` + `docs/deployment-macos.md` — platform lane.
4. Step 1: `orchestrator/supervisor.py` prompt composition + `orchestrator/learning/` role field — learning-lane-1 (tests lane with it).
5. Step 2: `orchestrator/api.py` + `orchestrator/learning/query.py` + tests — learning-lane-2.
6. Step 3: `orchestrator/learning/embeddings.py` + retrieval wiring + tests — learning-lane-3.
7. `verify.sh` extension + README — orchestrator-owned, mechanical.

Steps 3.1–3.3 are sequential (each builds on the previous one's tests/doc state).
Lanes 1, 2 and 4 step-1 are independent; lanes 5 and 6 depend on lane 4's doc/test
baseline only through shared test files — reconciled by dedicated test ownership
(`tests/test_learning_loop.py` extended by the same writer per step).

## Open items resolved as my calls (flagging for approval)

- **Tooling choice A vs B**: chose A (typescript devDep, contract untouched). B only
  if `npm install` is impossible in this environment.
- **Step 3 default-off**: semantic retrieval ships disabled unless
  `LEARNING_EMBEDDING_MODEL` is set — avoids the documented quota constraint.
- **Fixture store in `src/api` is in-memory** — no persistence contract exists;
  inventing a DB would be an architecture change.
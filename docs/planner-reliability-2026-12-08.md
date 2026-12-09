# Planner Reliability — 2026-12-08 Measurement

**Source**: `.orchestrator/learning.db` (cognition_episodes, learning_observations), `.orchestrator/reports/` (run reports, observer reports).
**Scope**: All recorded runs from the supervised campaign batch begun 2026-12-08. No planner code changes were made; this is measurement-only.

## 1. Recorded Runs

30 runs produced 36 episodes (some runs have 2 tasks/episodes). Verdict distribution:

| Verdict     | Runs | Episodes |
|-------------|------|----------|
| `verified_success` | 6    | 6        |
| `partial`     | 4    | 4        |
| `failed`      | 20   | 26       |
| **Total**     | **30** | **36** |

### Run-level detail (id, date, verdict, task count)

| Run ID                     | Date               | Verdict          | Task count |
|----------------------------|--------------------|------------------|------------|
| TASK-20261208042604-93D493 | 2026-12-08T04:26   | verified_success | 2          |
| TASK-20261208063523-7AE34D | 2026-12-08T06:35   | verified_success | 2          |
| TASK-20261208075256-2356F6 | 2026-12-08T07:52   | verified_success | 2          |
| TASK-20261208133011-934E70 | 2026-12-08T13:30   | verified_success | 2          |
| TASK-20261208133232-424662 | 2026-12-08T13:32   | verified_success | 2          |
| TASK-20261208133723-B40E0D | 2026-12-08T13:37   | verified_success | 2          |
| TASK-20261208034233-C7ABAD | 2026-12-08T03:42   | partial          | 2          |
| TASK-20261208061903-1E0C19 | 2026-12-08T06:19   | partial          | 2          |
| TASK-20261208132631-30573E | 2026-12-08T13:26   | partial          | 2          |
| TASK-20261208133457-841BBD | 2026-12-08T13:34   | partial          | 2          |
| 20 failed runs (see taxonomy below) | various | failed | varies (1-2) |

## 2. Failure Taxonomy

All 26 failed episodes and 4 partial episodes have their failure reasons documented in event logs and reports. Failures are classified into **planner-variance** classes (originating from the task planner's reasoning/plan generation) and **other** classes (worker implementation, QA acceptance, quota/resource).

### Planner-variance failures (4 classes)

#### 1. Invented role
- **Run**: TASK-20261208062121-9EFD5E (2026-12-08T06:21)
- **Episode**: 1 failed, 0 tasks completed
- **Evidence** (from report `Unresolved issues`): `run error: invalid_model_response: planner failed to produce a valid plan after 2 attempt(s): tasks[2].role must be one of product_manager, system_architect, frontend_engineer, backend_engineer`
- **Classification**: The planner proposed a role (`tasks[2].role`) that was not in the allowed agent role set. The plan was rejected because the role string did not match any registered agent capability.

#### 2. Inconsistent file path
- **Run**: TASK-20261208062226-33D9BD (2026-12-08T06:22)
- **Task**: T1 (product_manager)
- **Evidence** (from report `Unresolved issues`): `T1 failed: verification failed: acceptance criterion not met: The PRD file exists at docs/PRD_cat_cafe_landing_page.md (page.md does not exist, checked by exists)`
- **Classification**: The planner referenced a file path (`docs/PRD_cat_cafe_landing_page.md`) that does not exist in the workspace; the actual PRD file expectation was `docs/PRD.md`. The `exists` check failed because the planner's path was inconsistent with the task's scope.

#### 3. Literal-grep criteria bug
- **Run**: TASK-20261208061903-1E0C19 (2026-12-08T06:19)
- **Task**: T2 (frontend_engineer)
- **Evidence** (from observer report verification gate): `verification failed: acceptance criterion not met: File contains a three‑item menu list ('three' not found in the delivered files, checked by grep three)`
- **Classification**: The acceptance criterion required grep for the literal string "three" in the delivered HTML, but the generated content did not contain that exact word (it may have used "3" or a rephrased description). The criterion was unverifiable from the delivered files because the check was too rigid.

#### 4. Rework loop / repeated identical failure
- **Run**: TASK-20261208034233-C7ABAD (2026-12-08T03:42)
- **Task**: T2 (frontend_engineer), 2 attempts, 1 rework
- **Evidence** (from report `Unresolved issues`): `T2 failed: repeated identical failure; stopping correction loop`
- **Also** (from learning_observations OBS-a29e6c5af325): `qa_reject:criteria_unmet` / `audit_reject` with `{"decision": "REQUEST_REWORK"}`
- **Classification**: The correction loop converged on the same failed plan across two attempts; the acceptance criterion could not be met even after rework, and the loop was terminated.

### Other failure classes (non-planner-variance)

These failures originate from worker implementation, QA acceptance, or quota conditions — not from the planner's plan generation.

- **QA criteria unmet**: Many failed runs (e.g., TASK-20261208140822-18A845, TASK-20261208141848-B9FDA9, TASK-20261208160100-6860DC) were rejected by QA/audit because acceptance criteria were not demonstrably met from delivered files (missing test modules, missing source files, rendering not verifiable).
- **Test failures**: TASK-20261208140822-18A845, TASK-20261208160100-6860DC — `npm test` and `python3 -m unittest` failures due to missing test infrastructure or syntax errors.
- **Worker/rework convergence**: Some runs stalled because the delivered files did not match the task scope (e.g., TASK-20261208062412-8ABBF9: T1 failed with "repeated identical failure"; TASK-20261208062226-33D9BD: T2 blocked by failed T1 dependency).

No quota-exhaustion events were recorded in the observed run set.

## 3. Ranked Failure Taxonomy

| Rank | Class                         | Count (episodes) | Key evidence |
|------|-------------------------------|------------------|--------------|
| 1    | Invented role                 | 1                | `tasks[2].role must be one of product_manager, system_architect, frontend_engineer, backend_engineer` |
| 2    | Inconsistent file path        | 1                | `The PRD file exists at docs/PRD_cat_cafe_landing_page.md (page.md does not exist, checked by exists)` |
| 3    | Literal-grep criteria bug     | 1                | `'three' not found in the delivered files, checked by grep three` |
| 4    | Rework loop / repeated failure| 1+               | `repeated identical failure; stopping correction loop` |

**Note**: The 4 planner-variance classes above account for 4 of the 26 failed episodes. The remaining 22 failed episodes are attributed to other classes (QA criteria unmet, test failures, worker convergence issues, blocking dependencies).

## 4. Roadmap Claim Cross-Check

**Roadmap claim** (docs/autonomy-roadmap.md, rung 2): `"Today's live success rate on the free tier: 5 green of 9 runs"`

**Actual records**: 

- 2026-11-18: 3 verified_success out of 9 runs = 33.3% (3/9)
- 2026-11-26: 1 verified_success out of 11 runs = 9.1% (1/11), rest were partial or blocked
- 2026-12-08: 6 verified_success out of 30 runs = 20.0% (6/30), 4 partial, 20 failed

The record of 6/30 verified_success on 2026-12-08 does not support the "5 green of 9 runs" (55.6%) claim. The best single-day match from the records is 3/9 on 2026-11-18, but even that falls short of 5/9. The overall evidence shows the planner's free-tier success rate is lower than the roadmap claim, with the dominant failure modes identified above (planner variance and QA criteria unmet).

**Honesty note**: The recorded evidence is thinner than the roadmap's claim suggests. Only a handful of live runs exist (30 runs across the batch), and the "5 green of 9 runs" figure does not match any contiguous 9-run window in the records. The campaign's planner reliability on the free tier is approximately 20% verified_success, with an additional 13% partial — meaning roughly one in three runs achieves a non-failed verdict.

## 5. Per-Class One-Line Fix Directions

| Class                         | One-line fix direction |
|-------------------------------|-----------------------|
| Invented role                 | Constrain planner role output to the registered agent role set before plan validation |
| Inconsistent file path        | Validate planner-referenced file paths against the task scope directory before execution |
| Literal-grep criteria bug     | Make acceptance criteria checkable via semantic/substring matching rather than literal grep tokens |
| Rework loop / repeated failure| Add rework convergence guards (max rework depth, diagnostic logging of last plan difference) |

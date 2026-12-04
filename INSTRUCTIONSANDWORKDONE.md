# CAT --- Master Continuation Brief

## Single source of truth for the next coding-agent session

**Project:** CAT (Multi-Agent AI Development Kit)\
**Mission:** Continue improving the existing CAT codebase toward a
genuinely production-ready, evidence-backed 300/300 standard.\
**Working rule:** Preserve and upgrade the existing project. Do not
rebuild it from scratch.

------------------------------------------------------------------------

## 1. How to use this file

At the start of a new coding-agent session:

1.  Open the existing CAT repository.
2.  Read this entire file before making changes.
3.  Treat it as the project handover and task brief, not as proof that
    the repository currently contains the described changes.
4.  Inspect the actual Git state and code. The repository is the source
    of truth for implementation; executed checks are the source of truth
    for test claims.
5.  Give a concise baseline report, then begin the highest-priority
    unfinished work.
6.  Update this file as work is completed, including commit hashes,
    changed files, test commands, actual outcomes, and remaining issues.

Do not waste context re-explaining the entire project. Use this file as
the persistent handover. If a fact in this file conflicts with the
current repository, report the conflict and trust the repository plus
reproducible evidence.

------------------------------------------------------------------------

## 2. Project goal and scoring framework

The long-term target is **300/300**, assessed across these categories:

  Category                            Maximum
  --------------------------------- ---------
  Architecture and system design           45
  Core functionality                       55
  Security and governance                  50
  Reliability and fault tolerance          40
  Testing and verification                 40
  Code quality                             30
  Documentation                            20
  Deployment readiness                     20
  **Total**                           **300**

Do not optimize for a score by adding superficial features, inflating
test counts, suppressing warnings, or making unsupported claims. Award
credit only when the feature works, is integrated, has appropriate
tests, handles failure safely, and has evidence.

The earlier **234/300** score was preliminary and has not been
independently revalidated against the current repository. Reassess it
after inspecting the actual codebase. Do not treat it as a confirmed
baseline.

### Evidence standard

For every claimed capability, distinguish: - **Implemented:** relevant
code exists. - **Integrated:** it is connected to the actual execution
path. - **Tested:** relevant tests execute and pass. - **Verified:** an
appropriate check demonstrates the required behavior. -
**Production-ready:** security, failure handling, operations,
documentation, and deployment concerns have been addressed.

Code existence alone is not proof of a working capability. A passing
unit test alone is not proof of end-to-end behavior.

------------------------------------------------------------------------

## 3. Last reported work: five commits

The previous coding-agent session reported these five commits. Verify
that they exist in the current repository before relying on them.

  -----------------------------------------------------------------------
  Commit                              Reported change
  ----------------------------------- -----------------------------------
  `69bcc6d`                           Fixed six latent crash/scope
                                      defects: `redact` NameError,
                                      missing imports, two loop-variable
                                      closures, planner file-scope
                                      deadlock, untyped handoff schema,
                                      and dependency-scope writes.

  `a5eab45`                           Added Rose-noir theme and vector
                                      CAT mark across dashboard and
                                      observer.

  `577e2bd`                           Added `verify.sh` to run Ruff,
                                      Pyright, Bandit, and Gitleaks
                                      together.

  `aab9633`                           Added an executable verification
                                      layer with file gates and
                                      acceptance-criterion gates before
                                      review.

  `c53cf37`                           Updated the kept report to
                                      distinguish executed evidence from
                                      reviewer judgment.
  -----------------------------------------------------------------------

### Last reported metrics --- REPRODUCED 2026-12-04

The previous session reported:

-   Tests: **497 → 547**, including 50 new tests; it said each new test
    was first observed failing (TDD).
-   Ruff/lint findings: **2,064 → 48**; the remaining 48 were said to be
    in pre-existing files that were not touched.
-   Secret scan: **5 findings → clean**.
-   Pyright on new code: **0 errors**.
-   Dashboard: **16 behavioural checks passing**.

Reproduction on 2026-12-04 (branch `main`, commit `c53cf37`, working tree
dirty with previous-session changes that were preserved):

| Claim | Command | Result | Exit |
|-------|---------|--------|------|
| 547 tests pass | `.venv/bin/python -m unittest discover -s tests -p "test_*.py"` | `Ran 547 tests in 34.6s`, `OK` | 0 |

Not re-run this session (tooling or credentials not available):
`./verify.sh` in full (ruff/pyright/bandit/gitleaks), the live gateway
run, and the OpenCode MCP connection. Report those as **not run**, never
as passed.

### Last reported state from the screenshots

The screenshots showed a report stating:

-   The loop now verifies by executing checks rather than merely reading
    delivered files.
-   Delivered files are checked with applicable mechanisms such as
    `py_compile`, `node --check`, and `json.load`.
-   The checkable part of each acceptance criterion is derived from the
    files themselves.
-   A failed mechanical check forces `REQUEST_REWORK`, even if a
    reviewer says ACCEPT.
-   A criterion that cannot be mechanically decided returns `None` and
    is recorded as **unverified**, never as met.
-   The example report said one of two acceptance criteria was decided
    by an executed check, zero failed it, and one could not be decided
    mechanically. The criterion "the tone feels friendly" was not
    mechanically verifiable.
-   The displayed `verify.sh` combined Ruff, Pyright, Bandit, and
    Gitleaks.
-   The agent said the website output still passed 16 behavioural
    checks.

The screenshot is evidence of what the previous agent reported, not
independent proof that the implementation is correct. Inspect the code
and reproduce the checks.

------------------------------------------------------------------------

## 4. Known unfinished issues

Two issues were explicitly left open by the previous session, and both were
closed on 2026-12-04 (see the session entry in §12 for evidence and for the
checks that were *not* run). The detailed requirements are kept below
because they describe the intended behaviour, which is now enforced.

### P0 --- Planner assigns tasks to agents without validating capabilities
[CLOSED 2026-12-04 — capability model in `orchestrator/capabilities.py`;
enforced in `Planner.plan` and in `Supervisor._gate_plan_capabilities`;
35 regression tests in `tests/test_plan_capability_validation.py` pass;
`docs/roles.md` documents the enforced behaviour.]

The previous agent reported that the planner can still assign
code-writing/file-writing work to `product_manager`. The verification
gate catches some resulting damage later, but the invalid assignment
should be rejected **before workers start**.

Implement a maintainable, capability-based plan validator.

Requirements:

1.  Identify the existing agent/role definitions and task-planning data
    model.
2.  Define explicit capabilities for each role, based on actual project
    responsibilities.
3.  Define permissions separately where useful:
    -   read files;
    -   propose plans;
    -   write or modify files;
    -   execute commands;
    -   run tests;
    -   review changes;
    -   approve/reject work;
    -   audit evidence.
4.  Ensure roles such as QA and auditor cannot receive
    implementation/write permissions unless the existing architecture
    explicitly and safely requires a narrowly scoped exception.
5.  Validate every planned task against the assigned agent's
    capabilities before execution.
6.  Reject invalid plans before any worker starts and before side
    effects occur.
7.  Return a structured, actionable validation error identifying the
    task, assigned role, required capability, and reason for rejection.
8.  Support replanning or reassignment to an eligible role. Do not
    silently change assignments without recording the decision.
9.  Validate again after replanning and before execution.
10. Avoid a one-off hardcoded check for `product_manager`. Use a
    reusable capability model.
11. Preserve compatibility with existing task/handoff schemas where
    possible. If a schema change is needed, migrate carefully and test
    compatibility.
12. Add regression tests for:
    -   valid role/task assignments;
    -   invalid file-writing assignment to `product_manager`;
    -   invalid implementation assignment to QA;
    -   invalid implementation assignment to auditor;
    -   allowed read-only/review tasks for those roles;
    -   missing or unknown role;
    -   missing or unknown capability;
    -   malformed plan/task;
    -   multiple invalid tasks in one plan;
    -   deterministic error output;
    -   reassignment to an eligible role;
    -   replanning that remains invalid;
    -   confirmation that invalid plans cause no worker execution or
        file mutation.
13. Add integration tests proving the validator is actually called in
    the real orchestration path, not just tested as an isolated helper.
14. Update role documentation and examples to match actual enforced
    behavior.

**Acceptance criteria:** No invalid task-to-role assignment reaches
execution; the rejection is clear and test-covered; valid plans continue
to work; no unauthorized side effects occur.

### P0 --- Documentation and verification claims are inconsistent
[CLOSED 2026-12-04 — `CHECKLIST.md` restated from a reproduced 547-test run
with exact command and exit code, the unreproduced live run relabelled
historical, and a "Verification status (re-checked 2026-12-04)" section added
that also records which checks were NOT run. Historical logs (`logbook.md`,
`liverun.md`, `communication.md`, `README.md` historical passages) retain
their original content by design; see the remaining-issues list in §12.]

The previous session reported that `CHECKLIST.md` still claimed "172
tests, all passing" and referred to a verified `success_run`, although
those claims were false or outdated at that time.

Actions:

1.  Inspect `CHECKLIST.md`, README, status reports, kept reports,
    verification documentation, release notes, and other project docs
    for stale counts or unsupported completion claims.
2.  Run the actual tests and checks first.
3.  Update all contradictory claims to the verified current state.
4.  Distinguish historical results from current results.
5.  Mark criteria that cannot be mechanically tested as **unverified /
    requires human review**, not as passed.
6.  Do not claim a successful run unless a reproducible run exists and
    its evidence is retained.
7.  Ensure documentation does not imply that a tool ran when it did not.
8.  Add a lightweight test or documentation consistency check if
    appropriate, without creating brittle tests that merely assert
    arbitrary prose.

**Acceptance criteria:** No stale test count or unsupported success
claim remains in active project documentation; every current
verification claim points to reproducible evidence or is clearly marked
unverified.

------------------------------------------------------------------------

## 5. Required first-session audit

Before changing code, perform this sequence:

### Repository integrity

-   Inspect repository root and project structure.
-   Run `git status --short --branch`.
-   Inspect recent commits (`git log`) and current branch.
-   Confirm whether the five commits above are present.
-   Identify uncommitted changes and preserve them.
-   Do not run destructive cleanup, reset, checkout-over-user-work, or
    force operations.

### Project orientation

Read the actual current versions of: - `README.md` - `AGENTS.md` (if
present) - `CHECKLIST.md` - architecture/design docs - agent/role
definitions - planner/orchestrator implementation - task and handoff
schemas - verification implementation and `verify.sh` - relevant test
configuration and dependency manifests - deployment and security
documentation

### Baseline checks

-   Identify the documented canonical test command.
-   Run the full test suite.
-   Run `verify.sh` or the equivalent constituent checks.
-   Record commands, exit codes, summaries, and any skipped checks.
-   Record the runtime/tool versions where relevant.
-   Separate pre-existing failures from regressions introduced by new
    work.
-   Do not hide or suppress failures to get a clean report.

### Required baseline report to the user

Provide: 1. Git branch, working-tree state, and recent commits. 2.
Whether the five reported commits exist. 3. Current test count and exact
pass/fail/skip results. 4. Current Ruff, Pyright, Bandit, and Gitleaks
outcomes. 5. Current dashboard behavioural-test result, if runnable. 6.
Planner role-assignment flow and the exact files involved. 7.
Documentation inconsistencies found. 8. Prioritized implementation plan
and exact files proposed for modification.

Then begin implementation. Do not stop after writing a plan.

------------------------------------------------------------------------

## 6. Verification layer: required behavior

Inspect the existing implementation first; strengthen it rather than
duplicating it.

The intended behavior is:

1.  Every delivered file is classified by type and checked with an
    appropriate safe check where possible.
2.  Examples include Python compilation, JavaScript syntax checking,
    JSON parsing, and other relevant validators.
3.  Acceptance criteria are split into:
    -   mechanically decidable criteria;
    -   criteria requiring human judgment;
    -   criteria with insufficient evidence.
4.  A mechanical check must execute and preserve its result/evidence.
5.  A failed mechanical check forces rework. Reviewer approval must not
    override a failed mechanical check.
6.  A criterion that cannot be decided mechanically remains unverified.
    Silence or absence of a check is not evidence.
7.  Reports must state how many criteria were mechanically decided,
    passed, failed, or remained unverified.
8.  Reports must identify criteria that have no applicable executed
    check.
9.  Malformed criteria, missing files, unsupported file types, timeouts,
    tool errors, and missing evidence must fail safely or remain
    explicitly unverified; they must never become accidental passes.
10. The verifier must not execute arbitrary untrusted delivered code
    with unrestricted privileges merely to check it. Assess sandboxing,
    timeouts, resource limits, environment isolation, and safe command
    construction.
11. The verifier's own tests must cover both successful and
    adversarial/failure cases.
12. Keep an audit trail linking each criterion to its check,
    command/tool, exit code, output, and evidence artifact.

**Important:** Mechanical validation cannot prove subjective
requirements such as "friendly tone," visual quality, or overall
usefulness. Keep those as reviewer judgments with explicit status.

------------------------------------------------------------------------

## 7. Subsequent engineering roadmap

After the two P0 items, assess and implement the following in priority
order. Do not assume a gap exists without inspecting the code.

### P1 --- Execution reliability and orchestration

-   Worker lifecycle management and cleanup.
-   Timeouts, cancellation, retries, and bounded backoff.
-   Clear distinction between transient and permanent failures.
-   Task state transitions and invariants.
-   Idempotency and duplicate-execution prevention.
-   Dependency-aware scheduling and deadlock prevention.
-   Parallel file-write conflict detection and safe coordination.
-   Checkpointing and crash recovery.
-   Durable task state where required.
-   Structured logs and trace/correlation IDs.
-   Error propagation without swallowed exceptions.
-   Graceful shutdown and restart recovery.

### P1 --- Security and governance

-   Threat model for agents, tools, prompts, files, and external inputs.
-   Secret handling: no real credentials in repository, logs, reports,
    screenshots, or test fixtures.
-   Environment-variable templates with placeholders only.
-   Secret scanning across working tree and Git history where
    appropriate.
-   Least-privilege tool permissions per agent.
-   Backend-enforced human approval for sensitive/high-impact actions.
-   Explicit policy checks before side effects.
-   Safe handling of prompt injection and untrusted tool/file content.
-   Command execution controls and path traversal protections.
-   Sandboxed execution for untrusted code.
-   Authentication and authorization review.
-   Audit logs for approvals, tool actions, file changes, and agent
    decisions.
-   Data retention and privacy review.

If any real API key or credential is found, do not print it. Flag it for
immediate revocation/rotation by the owner and remove it safely from
tracked artifacts/history as appropriate.

### P1 --- Testing and benchmark quality

-   Unit tests for core components and state transitions.
-   Integration tests for planner, role validation, handoffs, workers,
    tools, verification, review, and reporting.
-   End-to-end scenarios covering complete task lifecycle.
-   Negative tests and fault injection.
-   Concurrency/race-condition tests where relevant.
-   Recovery tests for process interruption and tool failures.
-   Security tests for permissions, secrets, path handling, prompt
    injection, and untrusted files.
-   Deterministic fixtures and stable test isolation.
-   Benchmarks for task success, correctness, latency, cost, retries,
    and failure recovery.
-   Track test quality and coverage of critical paths, not just raw test
    count.

### P2 --- Architecture and extensibility

-   Clear interfaces and contracts between planner, agents, tools,
    memory/state, verifier, reviewer, and UI.
-   Typed schemas and versioning for task/handoff/report objects.
-   Plugin/tool registration and capability discovery, if appropriate to
    the existing design.
-   Dependency inversion and reduced circular coupling.
-   Configuration validation and sensible defaults.
-   Explicit state machines for task/agent lifecycle.
-   Backward compatibility and migration strategy.
-   Avoid speculative abstraction or unnecessary microservices.

### P2 --- Dashboard and observability

-   Ensure dashboard displays actual backend state, not mocked or stale
    values.
-   Consistent status semantics across dashboard, observer, logs, and
    reports.
-   Useful error and progress visibility.
-   Accessibility and responsive behavior.
-   Behavioural tests for critical UI flows.
-   No secrets or sensitive data in frontend bundles/logs.
-   Verify that the Rose-noir theme and CAT branding do not break
    usability or accessibility.

### P2 --- Documentation

-   Accurate quick start and installation instructions.
-   Architecture overview and diagrams that match implementation.
-   Agent/role capability matrix.
-   Configuration and environment variable reference.
-   Tool permissions and security model.
-   Workflow and task lifecycle explanation.
-   Verification semantics and report examples.
-   Troubleshooting and failure recovery.
-   Testing and release procedures.
-   Deployment and operations runbooks.
-   Clearly labeled implemented, experimental, planned, and unsupported
    features.

### P2 --- Deployment readiness

-   Reproducible dependency installation and lockfiles where
    appropriate.
-   Clean source distribution; do not package `.venv`, `.git`, caches,
    runtime logs, or local databases unless intentionally required.
-   Container/deployment configuration and health checks.
-   Secure configuration and secret injection.
-   Persistent storage and backup/recovery strategy where required.
-   Monitoring, structured logs, metrics, and tracing.
-   Resource limits and worker scaling strategy.
-   Graceful shutdown and restart behavior.
-   CI pipeline that runs tests, type checks, lint, security scans, and
    build checks.
-   Release/versioning and rollback strategy.
-   Documented supported environments.

------------------------------------------------------------------------

## 8. Mandatory engineering workflow

For each meaningful issue:

1.  Reproduce the defect or demonstrate the gap.
2.  Identify root cause and affected files.
3.  State intended behavior and acceptance criteria.
4.  Add a regression test (ideally demonstrate it fails before the fix).
5.  Implement the smallest maintainable correction.
6.  Run targeted tests.
7.  Run relevant integration tests.
8.  Run the full suite when feasible.
9.  Run the verification/security checks.
10. Inspect the diff for unrelated changes, secrets, generated files,
    and weakened checks.
11. Update docs and reports.
12. Commit a coherent unit of work, if authorized by the user's
    workflow.
13. Record the commit hash and actual evidence in this file.

Never: - fabricate test results; - change a test merely to make broken
behavior appear correct; - lower security standards to get green
checks; - silence warnings without understanding them; - claim full
coverage based on a test count; - claim production readiness based on a
successful demo; - rewrite working modules without a demonstrated
reason; - discard user changes; - expose credentials.

If a command cannot run because a dependency or service is unavailable,
report it as **not run / blocked**, not passed.

------------------------------------------------------------------------

## 9. Definition of done for a milestone

A milestone is complete only when:

-   The intended behavior is implemented in the real execution path.
-   Regression tests cover success and failure behavior.
-   Relevant integration tests pass.
-   The full suite has been run or remaining blockers are explicitly
    listed.
-   Security and verification checks have been run where applicable.
-   Documentation reflects the actual behavior.
-   No known critical regression is left unresolved.
-   Changes are reviewed for accidental scope creep and secret exposure.
-   Evidence is recorded with commands and outcomes.
-   The remaining limitations are stated honestly.

------------------------------------------------------------------------

## 10. Required reporting format after each work session

Append a dated entry to the progress log at the end of this file:

### Session YYYY-MM-DD --- short title

**Starting Git state** - Branch: - Commit: - Working tree:

**Work completed** - Change: - Files: - Reason:

**Tests and verification** - Command: - Result: - Exit code: - Notes:

**Security** - Checks run: - Findings:

**Commits** - Hash: - Message:

**Remaining issues** - Priority: - Issue: - Next action:

**Score reassessment** - Category: - Evidence: - Score change, if
justified:

Do not update the score simply because work was performed. Change it
only when new evidence supports the change.

------------------------------------------------------------------------

## 11. Immediate next tasks --- execution checklist

-   [x] Inspect repository and protect existing user changes.
-   [x] Verify the five reported commits exist (`69bcc6d`, `a5eab45`,
    `577e2bd`, `aab9633`, `c53cf37` all present on `main`).
-   [x] Reproduce the full test suite and verification baseline (582 tests,
    exit 0; ruff/pyright/bandit/gitleaks results recorded in §12).
-   [x] Inspect planner, role definitions, task schemas, and
    orchestration path.
-   [x] Implement capability-based plan validation before worker
    execution (`orchestrator/capabilities.py` + `Planner.plan` +
    `Supervisor._gate_plan_capabilities`).
-   [x] Add unit, integration, and no-side-effect regression tests
    (35 tests, all passing).
-   [x] Implement safe, auditable reassignment/replanning
    (`reassign_plan` records every decision; the planner re-plans with the
    recorded proposals as feedback).
-   [x] Fix stale `CHECKLIST.md` claims and scan all active
    documentation for contradictions (`CHECKLIST.md`, `README.md` status and
    test sections, new `docs/roles.md`).
-   [ ] Strengthen verification edge cases and evidence traceability
    (§6 of this brief) — open.
-   [ ] Run all relevant tests and checks again after that work.
-   [ ] Review diff and commit the completed milestone (awaiting user
    authorisation).
-   [x] Update this file with actual results and next priorities.

------------------------------------------------------------------------

## 12. Progress log

### Handover baseline --- based on previous session report; not independently reproduced

-   Reported commits: `69bcc6d`, `a5eab45`, `577e2bd`, `aab9633`,
    `c53cf37`.
-   Reported tests: 547 (previously 497, plus 50).
-   Reported Ruff findings: 48 remaining, said to be in pre-existing
    untouched files.
-   Reported secret scan: clean after five findings.
-   Reported Pyright: zero errors on new code.
-   Reported dashboard checks: 16 passing.
-   Known open issue: planner role assignment can send implementation
    work to `product_manager`.
-   Known open issue: `CHECKLIST.md` has stale test/success-run claims.
-   Reported verification behavior: failed mechanical checks force
    rework; criteria without mechanical checks remain unverified.

**Caveat:** These are handover notes, not current verified results.
Reproduce before relying on them.

### Future session entries

Add new dated session reports below. Preserve previous entries rather
than silently deleting history.

### Session 2026-12-04 --- Capability-based plan validation (P0 #1) + doc claims (P0 #2)

**Starting Git state**
- Branch: `main`; commit `c53cf37`; working tree carried preserved,
  uncommitted changes from earlier sessions (52 modified files, nothing
  of ours discarded).
- The continuation brief the user named
  (`CAT_Master_Continuation_Brief.md`) does not exist; the actual handover
  file is `INSTRUCTIONSANDWORKDONE.md` (titled "CAT — Master Continuation
  Brief"). Reported as a conflict and used instead.

**Work completed**

1. *Capability model* (new file `orchestrator/capabilities.py`).
   - `Capability` enum + `ROLE_CAPABILITIES`: one declared capability set
     per role, derived from the duties in `ROLE_DUTIES`.
   - `PlanViolation`: structured rejection carrying `task_id`, `role`,
     `capability`, `reason` and `eligible_roles`.
   - `CapabilityModel.required_capabilities()` derives what a task needs
     from what it *declares* (non-empty `scope` ⇒ file delivery; a scope
     inside an implementation tree `src/components`/`src/api` ⇒
     `implement_source_code`; inside `src/types` ⇒ `define_contract`;
     `run_tests`/`test_command` ⇒ `run_tests`/`execute_commands`). A task's
     prose description is deliberately not trusted as intent.
   - `writable_trees()` reads the trees from the manifest, so they cannot
     drift from the real scopes.
   - `check_manifest_consistency()` fails registry construction when the
     capability table and the manifest disagree (one-directional: a granted
     capability must be manifest-backed).
   - `reassign_plan()` reassigns a task to an eligible role and returns the
     recorded decisions; it never launders a still-invalid plan.
2. *Enforcement in the real path*.
   - `AgentRegistry.__init__` runs the drift check.
   - `orchestrator/planner.py`: `validate_plan_assignments()` +
     `rejections_for_planner()`; `Planner.plan` rejects an invalid plan,
     feeds the structured messages and the recorded reassignment proposals
     back to the planner within the bounded attempt loop.
   - `orchestrator/supervisor.py`: new `_gate_plan_capabilities()` runs at
     the start of `_execute_plan`, so a plan that arrives from persistence
     (a resumed run) is re-validated before any worker starts. Violating
     runnable tasks are marked `BLOCKED` with the reason, and the run fails
     with the new `ErrorCategory.PLAN_REJECTED`; already-finished tasks are
     left untouched.
   - `orchestrator/agents.py`: `Dispatcher.worker` asserts the brief's
     role/scope is capable (defence in depth), and `AgentRegistry.summary()`
     now renders declared capability ⇒ manifest paths for the planner prompt.
   - Planner prompt now states that a `scope` means "paths this task will
     WRITE" and that implementation-tree scopes require an engineer.
3. *Tests* (`tests/test_plan_capability_validation.py`, 35 new tests):
   capability-table/manifest consistency, valid assignments (engineers,
   contract, task spec, QA test files, read-only work for non-writing
   roles), invalid assignments (`product_manager` file writing; QA,
   auditor and architect implementation work; non-testing role test
   execution), missing/unknown role, malformed scope, multiple invalid
   tasks, deterministic error output, structured error content, reassignment
   (accepted and refused), planner reject/replan loop, and two
   end-to-end boundary tests proving no worker runs and no file is written
   when a plan is rejected — including a plan that reaches the store.
4. *Docs*: `CHECKLIST.md` stale claims replaced (172 → 547 tests, exact
   command + exit code, live run relabelled historical); new
   `docs/roles.md` documenting the matrix and enforcement points.

**Tests and verification**
- Command: `.venv/bin/python -m unittest discover -s tests -p "test_*.py"`
  → `Ran 582 tests in 34.7s`, `OK`, exit code 0 (547 before this work,
  35 new). Date: 2026-12-04.
- Targeted first: `.venv/bin/python -m unittest tests.test_plan_capability_validation`
  → `Ran 35 tests`, `OK`.
- Command: `.venv/bin/ruff check .` → 47 findings, **all pre-existing**
  (none in `orchestrator/capabilities.py`, `orchestrator/planner.py`,
  `orchestrator/agents.py`, `orchestrator/supervisor.py`,
  `orchestrator/errors.py`, the new test file, or `docs/roles.md`).
- Command: `.venv/bin/pyright orchestrator/` → 11 errors, **all pre-existing**
  (api.py ×2, conflict_detection/cli.py, dashboard*.py ×5, hitl/api.py ×2,
  reporting.py ×2); 0 errors in every file touched here.
- Command: `.venv/bin/bandit -r orchestrator/ mcp_governance/ tools/
  validate_manifest.py -x <exclusions> -s B608 -q` → exit 0, 40 informational
  findings, none in the new module (its own scan is clean).
- Command: `gitleaks dir . --no-banner --config .gitleaks.toml` →
  `no leaks found` (exit 0).
- Not run this session: the live gateway run, the OpenCode MCP connection
  check, and the dashboard behavioural suite.

**Security**
- Checks run: ruff, pyright, bandit, gitleaks, plus manual review of every
  changed file for secrets, scope creep and weakened checks.
- Findings: none. No credentials added; no existing check loosened; the new
  gate can only reject more, never less. Marking a subtask `BLOCKED` and
  terminating the run writes runtime state only — no worker dispatch, no file
  mutation.

**Commits**
- `19a117a` — "Reject incapable task assignments before any worker starts"
  (capability model + three enforcement points + 35 tests).
- `7dd4fb4` — "Document the capability model and the verified test count"
  (`docs/roles.md`, `README.md`, `CHECKLIST.md`, this brief).
- Both commits contain only this session's work. The 47 pre-existing
  modified files from earlier sessions (orchestrator/, tests/, litellm/,
  mcp_governance/, `AGENTS.md`, `.orchestrator/state.db`, …) are still
  uncommitted and untouched, per the user's decision.
- Post-commit re-verification: `Ran 582 tests in 34.6s`, `OK`, exit code 0.

**Remaining issues**
- Priority P1: commit the preserved working-tree changes together with this
  milestone once the user authorises it (the tree held 48 modified files
  before this session).
- Priority P2: 47 pre-existing ruff findings and 11 pre-existing pyright
  errors in dashboard/HITL/reporting code — decide whether to fix or record
  them as accepted debt.
- Priority P2: `logbook.md` / `liverun.md` still carry the unreproduced
  "172 tests" and live-run claims; they are historical logs, so they were
  left intact rather than rewritten.
- Priority P2: dashboard behavioural checks and the live run were not run
  this session.

**Score reassessment**
- Category: Core functionality + Testing and verification + Code quality.
- Evidence: capability validation exists in code, is reached from the
  planning loop and from the execution boundary (proved by tests that
  dispatch no worker and write no file), and 35 new tests execute and pass.
- Score change: not asserted. The overall reassessment needs the full
  `verify.sh` run first.

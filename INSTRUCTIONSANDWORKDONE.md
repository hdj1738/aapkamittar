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
-   [x] Strengthen verification edge cases and evidence traceability
    (§6 of this brief) — an unchecked file is now recorded as "not checked",
    never as a pass or a failure; commit `0a30149`.
-   [x] Run all relevant tests and checks again after that work
    (593 tests, exit 0; ruff/pyright/bandit/gitleaks recorded in §12).
-   [ ] Review diff and commit the completed milestone (awaiting user
    authorisation).
-   [x] Update this file with actual results and next priorities.
-   [x] Capability intelligence (§13.2): discover/register/evaluate/select
    with permission awareness; integrated into runs (`capability_selected`
    events) and the CLI; 59 tests; commit `8fb41b1`.
-   [x] Assigned-to-Human workspace (§13.3): audited lifecycle, dependency
    pausing, redacted submissions, deterministic expiry, `waiting_on`; CLI and
    38 tests; commit `0e07445`.
-   [x] Evidence-based learning (§13.4): capture → propose (≥2 runs) →
    validate → retrieve (validated only, advisory prompt block) → measure
    (scored applications); integrated into planning and run end; 21 tests
    including the end-to-end proof; commit `c3ad04d`.
-   [x] Assigned-to-Human **execution gate**: plan fields
    `requires_human_assignment` / `requires_human_decision`, durable
    `RUNNING → PAUSED` pause, auto-proposal, transitive waiting, safe resume
    (re-check, not replay), revision loop, unknown/cancelled assignment
    blocking, restart-safe state; `resume_after_revision` added to the human
    workspace; 11 tests in `tests/test_human_gate.py`; see §12 session entry.
-   [x] §13.5 design intelligence: token + pattern libraries consumed by the
    shipped frontend (approvals.css imports the generated tokens; render.mjs
    uses the patterns); WCAG contrast floors enforced by tests; 33 frontend
    tests; `docs/design.md`.
-   [x] §13.6 multi-domain domain packs: `orchestrator/domains/` + `domains/*.json`
    (software default, data_science first non-software pack), deterministic
    selection recorded as `domain_pack_selected` and injected into the planner
    prompt; 14 tests including the end-to-end run; commit `acf0a7b`.
-   [x] §13.7 personality contract: `orchestrator/personality.py` voice rules,
    hard rules, checked CLI closing line; 8 tests; remaining work is extending
    the voice to reports/dashboard (adaptive behaviour is out of scope until it
    can be shown not to touch safety or evidence).
-   [x] Commit the preserved working tree (47 files) — **done 2026-12-07**
    (`f01cdab` + `1f1552f`, part of 21 commits, pushed to origin).
-   [x] Run `./verify.sh` in full, the live gateway run and the dashboard
    behavioural suite — **done 2026-12-07**: `./verify.sh` → VERIFY clean
    (ruff/pyright 0 errors/bandit exit 0/gitleaks no leaks/1012 tests OK/
    `src` npm 25 tests); live run `TASK-20261207104955-85853A` →
    `verified_success`; gitleaks 8.30.1 installed to `~/.local/bin`.
-   [x] Lint debt triage: 21 of the 47 repo-wide ruff findings fixed in files
    clean at HEAD (`d759bbe`); the remaining 23 all live in the preserved
    uncommitted tree (launcher/**, models.py, conflict coordinator, hitl/store,
    replay, litellm/**, one test file) and are deliberately untouched until the
    user authorises that commit. Lesson recorded: the SIM118 rewrite was
    reverted — rows there are sqlite3.Row objects whose iteration yields
    values, not keys.
-   [x] The Tk dashboard consumes the design tokens: Rose-noir is a named theme
    in `tokens.json`; `orchestrator/design_tokens.py` loads it;
    `dashboard_report.PINK_THEME` is derived from it (`ae62b05`).
-   [x] Double-escaped JSON deliveries are repaired on the governed write path
    (`orchestrator/tools.normalise_delivered_text`, `tool_call_normalised`
    event, 8 tests including a previously-failing full run; `8f7c093`).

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

### Session 2026-12-04 (audit) --- Re-read, baseline re-check, next-task selection

**Starting Git state**
- Branch `main` @ `b07c02f`; 48 modified files preserved from earlier
  sessions, untouched; untracked `.agents/`, `skills-lock.json`.
- Commits present: the five reported ones plus `19a117a`, `7dd4fb4`,
  `b07c02f` (the earlier session today).

**Audit performed (read-only, no implementation)**
- Whole-brief re-read; the checklist in §11 has exactly one open item.
- Command: `.venv/bin/python -m unittest discover -s tests -p "test_*.py"`
  → `Ran 582 tests in 34.8s`, `OK`, exit code 0. No regression.
- Operator hygiene: four orphaned `python -m orchestrator observer`
  processes (PIDs 57159, 60115, 57116, 73043) were holding Tkinter windows
  open against temp workspaces; closed. The LiteLLM gateway, the MCP proxy
  and `serve.py` were left running — they are the platform, not clutter.
- Measured before closing them: a **full** suite run spawns no observer
  (process count 0 before, 0 after), so the orphans came from CLI /
  dashboard / detached-subprocess usage, not from the test suite.

**Finding 1 — the selected next task: a delivered file can be recorded as
checked when nothing checked it**
- Executed evidence (`.venv/bin/python`, temp workspace, one `index.html`
  deliverable): `verify_changes` → `gate.ok = True`, `failures = []`, and
  the recorded payload is
  `{"kind": "unchecked", "checker": "", "command": "", "exit_code": null,
  "ok": true}`. `orchestrator/supervisor.py:792-810` then logs
  `verification_gate` with the message "delivered files passed their checks".
- Same result for `.css`, `.tsx`, `.ts`, and for `.js`/`.mjs`/`.cjs` when
  `node` is absent (`orchestrator/verification.py:130-141` returns
  `ok=True, kind="skipped"`).
- This is the failure the module's own docstring forbids ("a storefront
  whose JavaScript loaded an ES module over `file://` rendered blank while
  every other check reported the files as present") and that §6.9
  ("must never become accidental passes") and §6.8 require to be named.
- Acceptance *criteria* already carry the three-state model
  (`ok=None` → unverified, listed by name in the report,
  `orchestrator/run_report.py:163-180, 465-497`). File checks do not.
- Already correct, no change needed: `py_compile` / `node --check` /
  `json.load` are parse-only, so no untrusted code is executed (§6.10);
  a timeout becomes exit 124 and a failure, not a pass (§6.9); the audit
  trail carries command, exit code and evidence per check (§6.12).

**Finding 2 — observer lifecycle (follow-up, not selected)**
- The popup is a detached process with no reaper: nothing closes it when
  the run terminates, when the state DB is removed, or when the workspace
  (a temp dir in these cases) is deleted (`orchestrator/observer.py:396-456`).
- The auto-launch guard `_running_under_tests()`
  (`orchestrator/observer.py:459-475`) only walks the in-process stack, so a
  run started from the CLI, from the dashboard button
  (`orchestrator/dashboard.py:1055`) or from a detached subprocess is not
  suppressed. Suggested shape when it is chosen: self-terminate when the
  watched run is terminal and the popup was auto-opened; exit when the state
  DB or workspace disappears; suppress when the run is detached from a TTY.

**Finding 3 — unchanged debt, no action taken**
- 47 pre-existing ruff findings and 11 pre-existing pyright errors, all in
  files the previous session did not touch.
- 48 files of preserved earlier-session changes remain uncommitted (user
  decision).
- Historical logs (`logbook.md`, `liverun.md`, `communication.md`) still
  carry the "172 tests" and live-run claims — historical by design.

**Proposed next task (A) — give file verification an explicit
"unverified" state; no architecture change**
- `orchestrator/verification.py`: `FileCheck.ok` becomes
  `Optional[bool]` (True = passed, False = failed, None = could not
  decide); `check_path` returns `ok=None` for kind `unchecked` (no checker
  for that extension) and kind `skipped` (checker unavailable, e.g. node
  missing); `VerificationResult` gains `unverified: List[str]` beside
  `failures`; `ok` stays "no failures", so a real defect still forces
  rework.
- `orchestrator/supervisor.py:792-810`: the event message must stop
  claiming "passed their checks" when some checks are unverified, and the
  event data must carry the unverified paths; behaviour for real failures
  is unchanged.
- `orchestrator/run_report.py` (`_verification`, Verification section):
  add a `file_unverified` count, list the paths in the markdown, and state
  how many delivered files were actually checked.
- `tests/test_verification.py`: `.html`/`.css`/`.tsx` → `ok=None`
  kind `unchecked`; node-missing `.js` → `ok=None` kind `skipped`
  (monkeypatched `shutil.which`); a genuine syntax failure still `ok=False`
  and still fails the gate.
- `tests/test_verification_gate.py`: run-level gate still fails on a real
  syntax error and now reports unverified files without failing the run.
- `tests/test_report_verification_section.py`: the report counts and names
  unverified files, and the markdown says so.
- Full suite must stay green (no loosening of any gate).
- Verification to record: full suite, ruff on touched files, pyright,
  bandit, gitleaks, with exit codes.
- **Status: awaiting the user's approval. No code was changed in this
  session.**

### Session 2026-12-04 (implementation) --- Task A: unchecked files are "not checked", never a pass

**Starting Git state**
- Branch `main` @ `b07c02f`; the 48 preserved earlier-session files
  untouched; this session changed only the six files listed below.

**Work completed (approved task A, no architecture change)**
1. *`orchestrator/verification.py`* — `FileCheck.ok` is now three-valued:
   `True` = an executed check passed, `False` = it failed, `None` = no
   executed check applied. `check_path` returns `None` for kind `unchecked`
   (no checker for that extension) and kind `skipped` (checker unavailable,
   e.g. node missing — previously `ok=True`). `VerificationResult` gained
   `unverified: List[str]` beside `failures`, naming each file and the
   reason; `ok` still means "no failures", so behaviour is unchanged for
   every real defect. An `unreadable` file now has an explicit failure
   message instead of falling through silently.
2. *`orchestrator/supervisor.py:792-811`* — the `verification_gate` event
   distinguishes three cases: everything checked → "delivered files passed
   their checks"; nothing checked / partial → "N of M delivered file(s) were
   checked and passed; <file> was not checked (…)"; a failure → the failure
   list as before. A failed mechanical check still forces rework via
   `_gate_failure`.
3. *`orchestrator/run_report.py`* — `_verification` additionally returns
   `file_executed`, `file_passed`, `file_unverified` and
   `file_unverified_details`; the markdown states how many delivered files
   had a check that executed (passed/failed) and how many could not be
   checked, lists those files by name, and renders them in the table as
   "not checked" rather than "passed" or "failed".
4. *Tests* — 11 new: `tests/test_verification.py` (`UnverifiedIsNotAPassTest`:
   `.html`/`.css`/`.tsx`/`.ts` → `ok=None` kind `unchecked`; node-missing
   `.js` → `ok=None` kind `skipped` via a patched `shutil.which`; the batch
   verdict lists unverified files; a real syntax error still fails the gate;
   the recorded payload carries the three-state),
   `tests/test_verification_gate.py` (`UncheckedFilesInARunTest`: a run
   delivering `index.html`/`styles.css` completes, the gate payload records
   `ok: None`/kind `unchecked`/the named unverified file, and the event
   message no longer claims a pass),
   `tests/test_report_verification_section.py` (counts
   `file_executed`/`file_passed`/`file_unverified`; the markdown names files
   no check applied to and never renders them as passed or failed; a failing
   check still counts as a failure and renders "failed").

**Tests and verification**
- Command: `.venv/bin/python -m unittest discover -s tests -p "test_*.py"`
  → `Ran 593 tests in 35.0s`, `OK`, exit code 0 (582 before, 11 new).
- Targeted first: `tests.test_verification` (15), `tests.test_verification_gate`
  (14), `tests.test_report_verification_section` (8) — all `OK`.
- Command: `.venv/bin/ruff check` on the six touched files → `All checks passed`.
- Command: `.venv/bin/pyright` on `verification.py`/`supervisor.py`/
  `run_report.py` → `0 errors, 0 warnings`.
- Command: `bandit -r` on the same three modules → exit 0; the B101
  (assert) / B404 / B603 findings are pre-existing and unchanged.
- Command: `gitleaks dir . --no-banner --config .gitleaks.toml` →
  `no leaks found`.
- Not run this session: the live gateway run, the dashboard suite, and
  `verify.sh` as a whole script.

**Security**
- Checks run: ruff, pyright, bandit, gitleaks, plus a review of the diff
  for scope creep and weakened checks. Finding: none. No check was loosened;
  `gate.ok` still fails a run on any executed failure. Executed checks
  remain parse-only (`py_compile`, `node --check`, `json.load`), so no
  untrusted delivered code is executed.

**Commits**
- `0a30149` — "Report files no check applies to instead of passing them"
  (six files: `verification.py`, `supervisor.py`, `run_report.py`, and the
  three test files). No other path was staged; the 48 preserved
  earlier-session files remain uncommitted.

**Remaining issues**
- Priority P1: commit the preserved working tree (48 files) when the user
  authorises it — see the classification in the next session entry.

**Score reassessment**
- Category: Testing and verification + Reliability and fault tolerance.
- Evidence: the gate can no longer record a pass for work it did not run,
  the report names every file that was not checked, and 11 new tests
  execute and pass, including a run-level test proving an unchecked file
  does not fail the run and is not reported as passed.
- Score change: not asserted; the overall reassessment still needs
  `verify.sh` and a live run.

### Session 2026-12-04 (lifecycle) --- Observer retirement + classification of the preserved tree

**Starting Git state**
- Branch `main` @ `944267a`. 47 files still uncommitted from earlier
  sessions; the user asked not to commit them yet, only to classify them.
- Four orphaned `python -m orchestrator observer` processes found in the
  previous audit were closed then; this session removes the cause.

**Work completed**

1. *Classification of the preserved 47-file diff* (`git diff`, 5,118
   insertions / 1,846 deletions):
   - **Group A — mechanical lint cleanup (~40 files, safe).** Unused-import
     removal and import de-duplication/reordering across
     `orchestrator/**`, `mcp_governance/launcher/**`, `litellm/routing.py`
     and `tests/**`; `print(f"...")` → `print("...")` in
     `litellm/validate_gateway.py`; `except Conflict as exc:` → `except
     Conflict:`; and a merged `.mjs`/`.js` branch in
     `orchestrator/hitl/api.py` whose two arms set the same
     `content_type`, i.e. a no-op. Verified: `tests/test_conflict_detection.py`
     is import-reorganisation only (no assertion changed), and the suite
     passes on the tree.
   - **Group B — generated runtime artifacts (2 files).** `mcp_audit.log`
     (+6,677/-1,677 lines) and `.orchestrator/state.db` (binary, +8 KB):
     data appended by test/proxy runs, not source. Flagged: committing them
     rides log noise into the history; the clean fix is a `.gitignore` entry,
     which is a user decision because the files are tracked today.
   - **Group C — `AGENTS.md` (+28/-1).** An appended must-follow rules block
     that includes instructions copied from an unrelated template
     ("drizzle generate and migrate", "next build") which do not apply to
     this Python kit. User content, unrelated to the code; flagged rather
     than rewritten.
   - Nothing half-finished: no `TODO`/`FIXME` markers were added, no
     re-exported name was lost (`conflict_detection` exports verified), and
     no test assertion was weakened.
2. *Observer lifecycle fix* (the orphan cause).
   - `orchestrator/observer.py`: new `AutoCloseTracker` (pure, no Tk) that
     counts polls and returns the reason an **auto-opened** popup should
     close: the run reached a terminal state (`COMPLETED`/`FAILED`/
     `CANCELLED`) and stayed there for `TERMINAL_GRACE_POLLS` (3 ≈ 4.5 s, so
     the operator still sees the final result), or the state database has
     been absent for `MISSING_DB_POLLS` (2, because a run's workspace can be
     a temporary directory that is cleaned up afterwards). A terminal run
     that is *resumed* resets the counter, so the window waits for the new
     outcome. `launch()` gained `auto_close`, which appends the
     `--auto-close` flag to the child command.
   - `orchestrator/supervisor.py` `_open_observer` passes `auto_close=True`;
     the dashboard's open-observer button does not, because that window is
     the operator's.
   - `orchestrator/observer_ui.py`: `run_observer`/`build_observer` accept
     `auto_close`; the popup builds a tracker only then, and each poll
     (`handles["tick"]`) records the run's **stored** state and whether the
     database file still exists, closing the window with the reason in the
     status line. `build_observer` now also returns `tick` in its handles.
     Operator-opened windows keep the documented behaviour: "it closes only
     when the operator closes it", including when the run finished or the
     data went away.
   - `orchestrator/cli.py`: `orchestrator observe` accepts `--auto-close`
     and forwards it.
   - Tests (`tests/test_observer.py`, 16 new): the tracker's rules
     (terminal/failed/cancelled retirement, grace period, resume resetting
     the terminal counter, missing-database retirement and its reset,
     unknown states never terminal, and an operator popup never retiring);
     `launch()` passing/omitting the flag; and six popup-level tests over a
     real Tk window — an auto popup closes on a completed run and on a
     missing database, an operator popup stays open in both cases, an auto
     popup does not close a live run, and the single-instance pid lock is
     released when it retires.

**Tests and verification**
- Command: `.venv/bin/python -m unittest discover -s tests -p "test_*.py"`
  → `Ran 609 tests in 35.2s`, `OK`, exit code 0 (593 before, 16 new).
- Targeted first: `.venv/bin/python -m unittest tests.test_observer` →
  `Ran 48 tests`, `OK`.
- End-to-end probe (real run, mock backend, real detached popup): run
  `COMPLETED`; observer process count 1 immediately after the run, then 0
  after ≈5.1 s; still 0 after the temporary workspace was deleted.
- Command: `.venv/bin/ruff check` on the five touched files → only the two
  pre-existing `SIM105` findings in `observer_ui.py`'s untouched `close()`.
- Command: `.venv/bin/pyright` on `observer.py`/`observer_ui.py`/`cli.py` →
  `0 errors, 0 warnings`.
- Not run this session: bandit/gitleaks on the new code paths, the live
  gateway run, and `verify.sh` as a whole script.

**Security**
- Checks run: ruff, pyright, plus a review of the diff for scope creep and
  weakened checks. Findings: none. The fix only makes an auto-opened window
  exit; it never writes to the run's database and never grants the window
  new powers.

**Commits**
- `2652f26` — "Retire the automatic observer popup when its run or its data
  ends" (five files: `observer.py`, `observer_ui.py`, `cli.py`,
  `supervisor.py`, `tests/test_observer.py`). Nothing else was staged; the
  47-file preserved working tree remains uncommitted, per the user's
  instruction.
- Post-commit re-verification: `Ran 609 tests in 38.3s`, `OK`, exit code 0.

**Remaining issues**
- Priority P1: `mcp_audit.log` and `.orchestrator/state.db` are tracked
  runtime artifacts that grow with every run — decide whether to
  `.gitignore` them (and drop them from the index).
- Priority P2: `AGENTS.md`'s appended rules block contains
  project-irrelevant instructions from another template; the user should
  trim it.
- Priority P2: 47 pre-existing ruff findings and 11 pre-existing pyright
  errors; decide fix-or-accept.
- Priority P2: §6 audit trail refinement (per-check evidence artifact
  reference beyond the event payload).

**Score reassessment**
- Category: Reliability and fault tolerance + Testing and verification.
- Evidence: orphaned popups no longer occur after a terminal run or a
  deleted workspace (proved by unit tests, popup-level tests and a live
  probe), and the observable behaviour of an operator-opened window is
  unchanged and test-covered.
- Score change: not asserted; the overall reassessment still needs
  `verify.sh` and a live run.


------------------------------------------------------------------------

### Session 2026-12-04 (long-term vision) --- Capability intelligence, Assigned-to-Human workspace, learning engine

**Starting Git state**
- Branch `main` @ `6d80310`; 47 preserved earlier-session files uncommitted and
  untouched (user decision, kept); untracked `.agents/`, `skills-lock.json`.
- Baseline reproduced: `.venv/bin/python -m unittest discover -s tests -p "test_*.py"`
  → `Ran 609 tests`, `OK`, exit 0.
- Mission: progress the §13 long-term vision in the user's priority order
  (capability intelligence → human workspace → learning → design intelligence
  → multi-domain → personality), working autonomously.

**Work completed (four committed slices; the user's priority order 1-3 and 5)**

1. *Capability intelligence --- `8fb41b1`* (+ docs commit `78ae23b`).
   - New `orchestrator/capability_registry.py`: `CapabilityRecord` (stable
     `kind:name` id, task types, provides, required manifest permissions,
     credentials, availability + reason, risk, side effects, evidence,
     metadata), `CapabilityRegistry.discover/select/evaluate/describe`.
   - Discovery reads only sources CAT already owns: `litellm/routing.py` +
     `litellm/config.yaml` (models), `orchestrator/capabilities.py` + the
     permission manifest (agents), `skills-lock.json` (skills),
     `orchestrator/tools.py`'s governed surface (tools), an optional
     `plugins/` directory (none configured → reported, never invented).
   - Availability is evaluated, not assumed: a missing provider credential
     makes a model alias `unavailable` with the variable named; an alias the
     routing policy names but the gateway config does not configure is
     `unavailable`; a missing interceptor disables the whole tool family.
   - Selection is deterministic and least-privileged; denied candidates are
     removed and listed with reasons; an approval-gated use is selected but
     `authorized=False`; a declared fallback substitutes for an unavailable
     primary only with `fallback_used=True` recorded (and
     `allow_fallback=False` refuses it). Discovery never authorizes: the
     manifest and interceptor stay the only enforcement points.
   - Real path: `Orchestrator.capabilities` is built in
     `orchestrator/runtime.py` (`discover_from_repo`, shared by the CLI); the
     supervisor emits a `capability_selected` governance event (new name in
     `orchestrator/eventtypes.py`) with the agent + model decisions **before**
     every worker starts; CLI `python -m orchestrator capabilities
     list|show|select|evaluate`.
   - Tests: `tests/test_capability_registry.py` (55) +
     `tests/test_capability_selection_events.py` (4), including run-level
     tests proving a rejected plan produces no capability event and no worker.
2. *Assigned-to-Human workspace --- `0e07445`*.
   - New package `orchestrator/human_tasks/` (models, store, service, cli):
     assignments carry title, one-sentence objective, `why_human`, exact
     instructions, prerequisites, expected output, example, effort estimate,
     difficulty, acceptance criteria, learning value, priority, dependencies,
     due date and run linkage.
   - Lifecycle `PROPOSED → ASSIGNED → IN_PROGRESS → SUBMITTED → REVIEWING →
     ACCEPTED` with `NEEDS_REVISION`, `BLOCKED`, `CANCELLED`, `EXPIRED`; only
     the tabled transitions exist (`TransitionError` otherwise); terminal
     states never transition.
   - Persistence: own SQLite DB `<state_dir>/assignments.db`, `human_tasks_`
     tables, append-only audit per transition in the same transaction, guarded
     status updates.
   - Rules enforced in code: dependencies pause safely (a dependent assignment
     cannot start until every dependency is ACCEPTED; independent work is
     unaffected); submissions are redacted of credential-shaped content before
     storage (`orchestrator.models.redact`); only auto-expirable states expire
     past their due date, deterministically; `waiting_on(run_id)` reports human
     work still gating a run.
   - CLI: `python -m orchestrator.human_tasks ...` and
     `python -m orchestrator assignments ...` (forwarded in
     `orchestrator/cli.py`).
   - Tests: `tests/test_human_assignments.py` (38) covering validation,
     lifecycle, audit survival across reopen, redaction (including DB-byte
     inspection), dependencies, expiry, CLI end-to-end and determinism.
3. *Evidence-based learning --- `c3ad04d`* (+ docs commit `80f5795`).
   - New package `orchestrator/learning/` (models, store, engine, cli).
   - Capture: a finished run's recorded facts become observations with
     deterministic signatures classified from structured fields (qa/audit
     decisions, rework counts, test outcomes, scope/verification events).
   - Propose: a signature from ≥2 independent runs proposes a lesson from a
     fixed template table (idempotent). Validate: ≥2 distinct runs or an
     explicit human confirmation (`origin: human_confirmed`); single-run
     automated rules are refused with the missing evidence named. Retrieve:
     only validated lessons, deterministic token match, every retrieval writes
     an application. Render: an advisory `<verified_lessons>` block that states
     in the prompt that it never overrides rules, the manifest, the capability
     model or explicit constraints. Measure: each application scored by a fixed
     rule at run end (helped / neutral / hurt / unknown).
   - Real path: the supervisor retrieves lessons at the `PLANNING` state and
     passes the block to the planner prompt (`Planner.plan(lessons=...)` →
     `Dispatcher.planning_prompt`), captures observations and proposes lessons
     at run end, and records outcomes; events `lessons_retrieved`,
     `learning_captured`, `learning_outcomes_recorded`,
     `learning_capture_failed`. A learning failure logs a warning and never
     fails the run.
   - Tests: `tests/test_learning_loop.py` (21), including an end-to-end run
     proving a validated lesson reaches a later run's planner prompt with a
     recorded, scored application, and that the first run alone proposes
     nothing.

**Tests and verification**
- Command: `.venv/bin/python -m unittest discover -s tests -p "test_*.py"`
  → after slice 1 `Ran 667 tests`, after slice 2 `Ran 706 tests`, after slice 3
  `Ran 727 tests in 35.6s`, after the domain-pack slice `Ran 741 tests in
  36.0s`, `OK`, exit 0 (609 baseline + 132 new). Date: 2026-12-04.
- Targeted: `tests.test_capability_registry` (55), `tests.test_capability_selection_events`
  (4), `tests.test_human_assignments` (38), `tests.test_learning_loop` (21) —
  all `OK`.
- Command: `.venv/bin/ruff check .` → 47 findings, the same pre-existing set as
  the baseline (verified none in any file this session created or touched;
  touched-file scans are clean).
- Command: `.venv/bin/pyright` on every created/touched module →
  `0 errors, 0 warnings`; whole-package `orchestrator/` retains the 11
  pre-existing errors in dashboard/HITL/reporting files.
- Bandit on new modules: only the established B101 test-file pattern; no new
  findings.
- Gitleaks: **not run** — the `gitleaks` binary is not installed in this
  environment. Recorded as not run, not passed.
- Manual CLI verification of every documented command (capabilities,
  human_tasks/assignments, learning) against real repo sources, with state
  under `/tmp`; the verification artifact the docs subagent accidentally created
  in the repo (`.orchestrator/assignments.db`) was removed before committing.
- Not run this session: `./verify.sh` as a whole script, the live gateway run,
  the dashboard behavioural suite, the OpenCode MCP connection check.

**Security**
- Checks run: ruff, pyright, bandit, plus review of every diff for secrets,
  scope creep and weakened checks. Findings: none.
- Capability discovery never authorizes: selection records permission state
  and `authorized` only when the manifest allows; the interceptor and manifest
  remain the only enforcement points (unchanged).
- Human-assignment submissions are redacted before storage; the workspace never
  asks for a credential and never keeps one.
- Learning can only add advisory prompt text from recorded facts; lessons
  cannot override system instructions, and the outcome rule is fixed in code.

**Commits**
- `8fb41b1` capability registry (+ tests, runtime, supervisor, CLI, eventtypes).
- `78ae23b` `docs/capabilities.md`.
- `0e07445` Assigned-to-Human workspace (+ tests, CLI forwarding, README).
- `c3ad04d` learning engine (+ tests, supervisor/planner/prompt wiring).
- `80f5795` `docs/learning.md` + README section.
- Each commit contains only its own slice; the 47 preserved earlier-session
  files remain uncommitted, per the user's standing instruction.

**Remaining issues**
- Priority P1: commit the preserved working tree (47 files) when the user
  authorises it.
- Priority P1: §13.5 model-independent design intelligence and the §13.7
  personality contract are the remaining long-term items. §13.5 was deferred
  deliberately: the honest implementations (extracting the dashboard theme
  into shared design tokens, or a pattern library with a consumer) both touch
  either the preserved uncommitted files or the frontend build, and neither
  may be smuggled into this session's commits. §13.7 was deferred because a
  personality module with no runtime consumer is an empty framework.

### Session 2026-12-04 (human gate) --- the runtime honours the Assigned-to-Human workspace

**Starting Git state**
- Branch `main` @ `8a796eb`; the 47 preserved earlier-session files still
  uncommitted and untouched; suite at 741 tests, `OK`.

**Work completed**
1. *Plan contract* (`orchestrator/contracts.py`): `PlannedTask` gained
   `requires_human_assignment` (an existing `HAT-…` id) and
   `requires_human_decision` (a reason; CAT proposes the assignment).
   `normalize_plan` refuses a malformed id, an empty reason, and declaring
   both. Both fields survive `as_dict`, so the plan persists with the gate.
2. *Run state* (`orchestrator/store.py`): new `PAUSED` state — active, not
   terminal — with `RUNNING → PAUSED` and `PAUSED → RUNNING | CANCELLED`.
3. *Supervisor gate* (`orchestrator/supervisor.py`, new `_human_gate` family):
   - every loop iteration re-evaluates the gates from durable state;
   - `requires_human_decision` auto-proposes and assigns an assignment
     (`human_assignment_proposed`) built from the task's own declared fields,
     idempotent per run+task;
   - a gated task is never dispatched; tasks with no gate continue;
   - when every remaining task waits (directly or transitively), the run
     transitions to `PAUSED` with `execution_paused`, the waiting reason
     persisted on the subtask, and **no finalization**;
   - unknown or cancelled/expired assignments block that task
     (`human_assignment_unknown` / `human_assignment_unusable`) instead of
     pausing forever;
   - `_drive` re-checks the gate for a `PAUSED` run: satisfied →
     `execution_resumed` + `PAUSED → RUNNING`; not satisfied → paused again,
     nothing dispatched.
4. *Workspace addition* (`orchestrator/human_tasks/service.py`):
   `resume_after_revision` (`needs_revision → in_progress`) — the lifecycle
   edge existed but had no method, which made revision a dead end.
5. *Resume path* (`orchestrator/runtime.py`): `Orchestrator.resume` accepts a
   `PAUSED` run and resumes it (a re-check, not a replay).
6. *Tests* (`tests/test_human_gate.py`, 11): plan contract refusals; pause with
   independent continuation; premature resume; acceptance resume to COMPLETED;
   revision loop; unknown and cancelled assignments; transitive dependent
   waiting; a full restart with fresh store/service/orchestrator objects;
   `waiting_on` reporting. `tests/test_human_assignments.py` (38) unchanged and
   green.

**Tests and verification**
- Command: `.venv/bin/python -m unittest discover -s tests -p "test_*.py"`
  → `Ran 752 tests in 36.2s`, `OK`, exit 0 (741 before, 11 new).
- Targeted: `tests.test_human_gate` (11) and `tests.test_human_assignments`
  (38) → `OK`.
- Command: `.venv/bin/ruff check` on every touched file → clean; whole-repo
  count unchanged (47 pre-existing, none in touched files).
- Command: `.venv/bin/pyright` on every touched file → `0 errors`.
- Manual: a full CLI walkthrough (run → pause → `assignments waiting-on` →
  submit → decide accept → resume → completed).
- Not run this session: `./verify.sh` as a whole script, the live gateway run,
  the dashboard suite, gitleaks (binary not installed).

**Security**
- The gate can only *delay* work; it never grants a permission and never
  dispatches a gated task. A pause writes run state and subtask reasons only —
  no worker dispatch, no file mutation. Auto-proposed assignments are derived
  from the task's declared fields and carry no secrets.

**Commits**
- `97252be` — "Make the runtime honour the Assigned-to-Human workspace"
  (contracts, store state, supervisor gate, workspace method, resume path,
  11 tests, docs, this entry). The 47-file preserved tree stays uncommitted
  per the user's standing instruction.

**Remaining issues**
- Priority P1: §13.5 design intelligence (next per the user's order) and
  §13.7 personality.
- Priority P2: `human_gate_waiting` is registered in the event taxonomy but
  the pause path records `execution_paused`; the reserved name stays for a
  finer-grained per-task event if one is ever needed.
- Priority P2: §13.5 model-independent design intelligence and §13.6
  multi-domain domain packs are still unimplemented (see the note added to
  §13); §13.7 personality guidance is not yet written down anywhere the
  runtime reads.
- Priority P2: the supervisor does not yet pause a run on `waiting_on` — the
  human workspace exposes the query, but no execution gate consumes it.
- Priority P2: pre-existing 47 ruff findings / 11 pyright errors (fix or accept).
- Priority P2: no HTTP API for capabilities, human assignments or lessons
  (CLI + events only).

**Score reassessment**
- Categories: Core functionality, Security and governance, Architecture and
  system design, Testing and verification, Documentation.
- Evidence: three capabilities exist in code, are reached from the real
  execution path (proved by run-level tests and CLI demos), fail safely
  (unavailable/denied/illegal-transition cases tested), and are documented
  with their limits. Score change: not asserted; the overall reassessment
  still needs the full `verify.sh` run and a live run.

### Session 2026-12-04 (vision, part 2) --- human execution gate, design intelligence, voice, and a live website build

**Starting Git state**
- Branch `main` @ `97252be`; suite at 752 tests, `OK`.

**Work completed**
1. *Assigned-to-Human execution gate* — `97252be` (recorded in the previous
   entry): plan fields `requires_human_assignment` / `requires_human_decision`,
   a durable resumable `PAUSED` run state, auto-proposal, transitive waiting,
   re-check resume, revision loop, unknown/cancelled blocking, 11 tests.
   A live demonstration script (`tools/demo_human_gate.py`) walks the whole
   loop and passes.
2. *Design intelligence* — `frontend/src/design/`: `tokens.json` (single source
   of truth for colour, type, space, radius, shadow, focus, motion, stacking),
   `build-tokens.mjs` (deterministic generator; committed `tokens.css`), and
   `patterns.mjs` (badge, panel, buttonRow, keyValueGrid + the status/risk pill
   vocabulary). Consumed by the real frontend: `approvals.css` now imports the
   tokens (zero colour literals remain) and `render.mjs` renders every pill
   through `badge(...)`. The token file declares WCAG contrast pairs; the tests
   compute the ratios and enforce the declared floor. 16 design tests
   (`node --test`); all 33 frontend tests pass.
3. *Domain selection fix* — `orchestrator/domains/registry.py`: multi-word task
   types must now appear as phrases; single generic words are weak evidence.
   Regression found by the live demo: a website task mentioning a "data array"
   selected the data-science pack. Now it selects `software` (the default) with
   the reason recorded; a genuine data-analysis task still selects
   `data_science` with phrase evidence. Two regression tests added.
4. *Interaction voice* — `orchestrator/personality.py`: `VOICE_RULES`,
   `HARD_RULES`, `closing_line(state, verdict, run_id, report_path)` and
   `check_line`. The CLI's run completion line is produced by `closing_line`
   and checked by `check_line`; a line that would overclaim fails the command
   rather than shipping. 8 tests (`tests/test_personality.py`).
5. *Verification needle fixes* — `orchestrator/verification.py` + 8 new
   regression tests in `tests/test_criteria_checks.py`. Live runs exposed three
   real defects: (a) prose around a quoted literal was searched as part of the
   needle, so correct work failed its check every rework round; (b) the
   evidence claimed a case-insensitive hit while the verdict was `unmet`;
   (c) a criterion reduced to the stop word "an" matched anything. Fixed:
   filler/quote/prose stripping, trailing-literal extraction, honest
   hit/miss evidence, a needle sanity guard, and the `@media` rule checked
   before the generic contains rule.
6. *Live demonstration* — a real `orchestrator run` (real gateway, real models)
   built the Rose-noir Coffee website now in `demo_website/`, with QA ACCEPT /
   audit APPROVE on the frontend task, `capability_selected` and
   `domain_pack_selected` events on the real path, and a scope-violation block
   when a worker reached outside its declared scope. The same task's
   `menu.json` was refused by the mechanical `json-parse` check on every rework
   attempt (the model returned escaped-newline text) and the run stopped
   bounded instead of shipping an unparseable file — recorded in
   `demo_website/README.md` with the evidence, not hidden.

**Tests and verification**
- Python: `.venv/bin/python -m unittest discover -s tests -p "test_*.py"` after
  each change; final `Ran 752 tests`, `OK`, exit 0 (the gate slice's 11 tests
  plus the design, personality and criteria regressions above; the count moves
  as each slice lands — recorded per commit).
- Frontend: `node --test frontend/src/design/ frontend/src/features/approvals/`
  → 33 pass, 0 fail.
- `tools/demo_human_gate.py` → DEMO PASSED (pause → assignment → refused
  premature resume → decision → acceptance → resume → COMPLETED).
- Live run: `orchestrator run` against the real LiteLLM gateway completed the
  frontend deliverables with QA ACCEPT / audit APPROVE; the events and the
  final report are persisted in the run's state database.
- Ruff on every touched file: clean; repo total unchanged (47 pre-existing).
- Pyright on every touched file: 0 errors.
- Not run this session: `./verify.sh` as a whole script, gitleaks (binary not
  installed), the dashboard behavioural suite, the OpenCode MCP connection.

**Security**
- No secrets added; submissions redacted; the design layer escapes every
  interpolated value; the voice rules forbid claiming an unrun check (enforced
  in code by `check_line`). The live run's blocked `scope_violation` write is
  the manifest enforcing exactly as designed.

**Commits**
- `97252be` human execution gate (previous entry).
- `d1205b6` design token + pattern layer consumed by the frontend (33 frontend
  tests) and `docs/design.md`.
- `7a44798` enforced interaction voice (`orchestrator/personality.py` + CLI +
  8 tests).
- `e207f7c` domain phrase-selection fix, three criterion-checker fixes with
  regression tests, and `tools/demo_human_gate.py` (demo passes).
- `25f469b` `demo_website/` (real run output) + README + this brief.
- `eabbab4` / `1b2806a` lint and type fixes in the voice module and demo.

**Remaining issues**
- Priority P2: the free-tier model repeatedly returns JSON as an escaped
  string for `menu.json`; the runtime refuses it correctly, but a retry with
  feedback does not correct the model. Worth a worker-side normalisation or a
  clearer handoff rule.
- Priority P2: `demo_website/` is an untracked demonstration artifact, not a
  product directory; keep or delete by preference.
- Priority P2: the Tk dashboard still themes itself in code; wiring it to the
  token layer is the next design-intelligence step.

**Score reassessment**
- Categories: Core functionality, Security and governance, Architecture,
  Testing, Documentation.
- Evidence: the human gate now governs a real run (demonstrated live), the
  design layer is consumed by the shipped frontend with enforced contrast
  floors, and the verifier's needle defects were found by live runs and fixed
  with regression tests. Score change: not asserted without a full `verify.sh`.

## 13. Long Term Goals

This section is the product direction. It is **not** a claim that these
capabilities already exist. Every item stays planned until the
repository, tests, and real workflows demonstrate otherwise.

**North star:** CAT should become more capable without becoming less
trustworthy. Every new capability must improve a real user outcome while
preserving evidence, user control, security, and recoverability.

CAT is intended to evolve from a multi-agent software-development kit
into a reliable, model-independent, human-guided AI work platform. It
should coordinate agents, tools, skills, plugins, and people to complete
meaningful work across multiple domains. It must become more capable
through evidence-backed learning, not by merely accumulating conversation
history.

### 13.1 Core product outcomes

1.  **Deliver outcomes, not just agent activity.** CAT should turn a goal
    into a plan, identify the capabilities and resources required, execute
    work safely, verify the result against explicit acceptance criteria,
    and report what is complete, incomplete, blocked, or uncertain.
2.  **Coordinate the right capabilities.** CAT should select agents,
    models, tools, skills, and integrations based on task requirements
    and demonstrated suitability.
3.  **Learn from evidence.** CAT should convert verified outcomes,
    failures, corrections, and human decisions into inspectable lessons
    that improve later task planning and execution.
4.  **Use human effort intelligently.** CAT should delegate genuinely
    useful tasks and decisions to the user when human judgment, access,
    knowledge, or real-world action is needed.
5.  **Create consistently high-quality outputs.** CAT should reuse
    model-independent patterns, templates, and quality standards instead
    of reinventing interfaces and deliverables on every task.
6.  **Expand carefully beyond software.** CAT should add new work domains
    through modular, testable domain packs rather than turning the core
    into a collection of unrelated features.
7.  **Remain trustworthy.** CAT must be transparent about evidence,
    uncertainty, permissions, tool use, costs, risks, and what it has or
    has not actually done.

### 13.2 Capability intelligence

**[IMPLEMENTED 2026-12-04 — commit `8fb41b1`, docs `docs/capabilities.md`,
59 tests.]** The unified capability registry now exists and is consulted on
the real execution path (a `capability_selected` governance event is recorded
before every worker starts). Discovery reads only CAT's own sources; a missing
credential or interceptor makes a capability unavailable with the reason;
selection is deterministic, least-privileged and never authorizes execution.
Not yet built: plugin entries (no `plugins/` directory is configured), an HTTP
query API, and semantic (as opposed to exact-token) selection.

Build toward a unified capability registry and selection layer for
skills, tools, plugins, and models.

The registry should describe each capability with:

-   Stable identifier, name, version, description, and capability
    category.
-   Supported task types, inputs, outputs, and constraints.
-   Invocation schema and validation rules.
-   Required permissions, credentials, environment, dependencies, and
    setup steps.
-   Cost, latency, rate limits, availability, and relevant operational
    limits when known.
-   Risk level, data-access scope, side effects, and whether human
    approval is required.
-   Health/status, provenance, compatibility, and evidence of
    reliability.
-   Installation, configuration, and removal instructions where
    applicable.

The orchestration layer should:

-   Discover capabilities from explicitly configured and approved
    sources.
-   Match task requirements to capability metadata and actual
    constraints.
-   Check prerequisites and permissions before attempting invocation.
-   Ask the user for missing access, credentials, configuration, or
    decisions; never fabricate access.
-   Prefer the least-privileged capability that can safely complete the
    task.
-   Support interchangeable model and provider adapters so the workflow
    is not tied to one vendor.
-   Handle unavailable, failing, rate-limited, or incompatible
    capabilities with bounded retries and safe alternatives.
-   Record which capability was selected, why it was selected, what it
    received, and what it returned.
-   Keep capability discovery separate from permission to execute:
    discovering a tool must not silently authorize it.

**Acceptance evidence:** tests for schema validation, permission denial,
missing prerequisites, unavailable tools, provider fallback, malformed
outputs, timeout handling, audit records, and confirmation that
unauthorized side effects do not occur.

### 13.3 Assigned to Human workspace

**[IMPLEMENTED 2026-12-04 — commit `0e07445`, docs `docs/human-tasks.md`,
38 tests.]** The workspace persists assignments with the full contract the
section requires, enforces the documented lifecycle, audits every transition,
redacts credential-shaped submissions, pauses dependent work safely and
exposes `waiting_on(run_id)`. Not yet built: an HTTP API, and a supervisor gate
that actually pauses a run on `waiting_on` (the query exists; no execution gate
consumes it).

Create a dedicated **Assigned to Human** area for work that CAT should
not silently do on the user's behalf or cannot complete without human
input.

Appropriate assignments include:

-   Decisions involving personal taste, product direction, priorities, or
    trade-offs.
-   Account creation, API-key generation, OAuth consent, and other
    actions requiring the user's identity or credentials.
-   Real-world actions or access CAT does not possess.
-   Domain-specific judgments that need the user's knowledge.
-   Small research, data, design, or implementation tasks that help the
    user learn while contributing to the project.

Every assignment should include:

-   A clear title and one-sentence objective.
-   Why CAT needs the human contribution and why it cannot safely infer
    the answer.
-   Exact step-by-step instructions, including where to go and what to
    do.
-   Required tools, access, files, and prerequisites.
-   Expected output and an example or template where useful.
-   Estimated time and difficulty.
-   Acceptance criteria describing what makes the submission usable.
-   Learning value: what the user can understand or practise by doing it.
-   Priority, dependencies, due date if relevant, and status.
-   A way to submit text, files, links, decisions, or evidence.
-   CAT's follow-up validation, feedback, and next action.

The workflow should support at least:
`PROPOSED → ASSIGNED → IN_PROGRESS → SUBMITTED → REVIEWING → ACCEPTED`,
with `NEEDS_REVISION`, `BLOCKED`, `CANCELLED`, and `EXPIRED` where
appropriate.

Rules:

-   Assignments must have genuine value; do not offload busywork to
    create the appearance of collaboration.
-   Do not block unrelated work while waiting for a human response.
-   Clearly distinguish required decisions from optional contributions.
-   Never ask users to paste secrets into ordinary task text. Provide a
    secure, least-privilege configuration path where supported.
-   CAT should explain, coach, and give constructive feedback so the user
    becomes more capable over time.
-   Preserve assignment history and the relationship between the human
    contribution and the resulting project outcome.

**Acceptance evidence:** create, assign, update, submit, review, accept,
and revise assignments end-to-end; verify persistence, permissions,
audit history, clear instructions, and that dependent tasks pause safely
while independent work continues.

### 13.4 Evidence-based learning

**[IMPLEMENTED 2026-12-04 — commit `c3ad04d`, docs `docs/learning.md`,
21 tests.]** The loop captures recorded facts, proposes a lesson only from two
independent runs, validates (human confirmation can substitute), retrieves
only validated lessons as an advisory planner block, and scores every
application at run end. Proved end-to-end: a validated lesson reaches a later
run's planner prompt. Not yet built: semantic retrieval, lessons in the QA /
auditor prompts, and an HTTP API.

CAT must distinguish **memory** from **learning**.

-   Memory stores information.
-   Learning extracts a reusable, evidence-backed lesson.
-   Improvement occurs only when the lesson changes a later decision or
    outcome in a measurable way.

Build a structured learning loop:

1.  Capture task context, plan, selected capabilities, execution events,
    outputs, verification results, failures, and human feedback.
2.  Separate raw observations from inferred lessons.
3.  Extract candidate lessons with source links, timestamps, scope,
    confidence, and known limitations.
4.  Validate lessons against repeated evidence or explicit human
    confirmation when appropriate.
5.  Store accepted lessons in a searchable, versioned knowledge base.
6.  Retrieve only relevant lessons during future planning or execution.
7.  Record whether a lesson was applied and whether it helped.
8.  Measure outcome changes and allow lessons to be corrected,
    superseded, or retired.

Each lesson should record:

-   The situation in which it applies.
-   The observed problem or successful practice.
-   The evidence and source tasks supporting it.
-   Confidence, sample size, date, and limitations.
-   Recommended action and conditions where it should not apply.
-   Whether it is human-approved, automatically proposed, or
    experimentally validated.
-   Application history and measured effect.

Safeguards:

-   Do not treat one failure or one success as a universal rule.
-   Do not promote untrusted task content, tool output, or prompt
    injection into policy.
-   Do not let learned lessons override system instructions, security
    controls, user permissions, or explicit task constraints.
-   Keep conflicting lessons visible; use scope, evidence, recency, and
    confidence rather than silently choosing one.
-   Allow users to inspect, correct, disable, and remove lessons through
    supported controls.
-   Do not autonomously rewrite core code, security policy, or execution
    rules.

Any future self-improvement to code must use isolated
branches/environments, explicit authorization, reviewable diffs, tests,
security checks, rollback, and a clear record of who approved the change.

**Acceptance evidence:** demonstrate that a verified lesson is retrieved
in a later relevant task, changes a decision, improves a defined metric,
and can be inspected and corrected. A growing database alone does not
count as learning.

### 13.5 Model-independent design and output library

**[IMPLEMENTED 2026-12-04 — `frontend/src/design/`, `docs/design.md`, 33
frontend tests.]** One token library (`tokens.json` → generated `tokens.css`)
and one pattern library (`patterns.mjs`) now back the shipped approvals
dashboard, which imports the tokens and renders every pill through a pattern;
the token file declares WCAG contrast floors the tests enforce. Not yet done:
the Tk dashboard does not consume the tokens, and there is no pattern
preview/catalogue UI.

Build a reusable library of UI patterns, design systems, templates, and
quality standards that any supported agent or model can use.

The library should be:

-   Independent of a particular model or agent prompt.
-   Searchable by purpose, platform, component, visual style,
    accessibility needs, and implementation technology.
-   Versioned, previewable, composable, and documented.
-   Responsive across supported screen sizes.
-   Accessible, keyboard-friendly, and consistent with defined contrast
    and semantic standards.
-   Clear about licensing, attribution, provenance, and permitted reuse.
-   Accompanied by implementation examples, tokens, component rules, and
    validation guidance.

Start with a small, high-quality set of patterns and prove reuse in real
CAT interfaces before expanding the catalogue. Do not prioritize visual
polish over usability, accessibility, performance, or maintainability.

**Acceptance evidence:** at least two distinct workflows or agents can
reuse the same pattern successfully; visual and functional checks verify
responsive behavior, accessibility basics, and consistency.

### 13.6 Modular expansion beyond software

Keep the core orchestration, governance, capability registry, human
collaboration, and learning systems domain-neutral. Add domain-specific
behavior through versioned **domain packs**.

A domain pack may define:

-   Task types and workflow templates.
-   Domain terminology and structured artifacts.
-   Specialized agent roles and capability requirements.
-   Validation rules, quality checklists, and acceptance criteria.
-   Safety, privacy, licensing, and data-handling constraints.
-   Example projects and evaluation tasks.

Proposed expansion order:

1.  Software engineering remains the first proving ground.
2.  Data analysis and Kaggle-style workflows.
3.  Research and evidence synthesis.
4.  Writing and documentation.
5.  Design and product work.
6.  Business and operational workflows.
7.  Additional domains only when there is a clear use case and adequate
    validation.

Do not build every domain at once. Prove one domain pack end-to-end,
measure quality, and only then generalize the pattern.

### 13.7 Evolving personality and interaction

**[PARTIALLY IMPLEMENTED 2026-12-04 — `orchestrator/personality.py`,
`tests/test_personality.py`.]** The voice contract exists as code (voice rules,
hard rules, a checked closing line in the CLI) and is tested; what is not yet
done is extending the same voice to the report renderer and the dashboard, and
any adaptive behaviour (which must never touch safety or evidence).

CAT may develop a consistent, recognizable interaction style over time,
but personality must remain separate from execution authority and
security policy.

Desired qualities:

-   Clear, practical, thoughtful, collaborative, and appropriately
    proactive.
-   Honest about uncertainty, limitations, mistakes, and incomplete work.
-   Able to explain decisions at the level the user needs.
-   Consistent across supported models and agents.
-   Respectful of user control, time, and learning goals.

Personality must never:

-   Invent progress, evidence, capabilities, or tool access.
-   Pressure the user to grant permissions or accept recommendations.
-   Override safety, privacy, security, or approval requirements.
-   Hide uncertainty or make unsupported claims to appear confident.

### 13.8 How these goals are judged

Establish baselines before setting numerical targets. Do not invent
current performance figures. A metric without a reliable measurement
method should be marked as not yet measurable.

Track measures such as:

-   **Task success:** proportion of tasks meeting acceptance criteria.
-   **Verified completion:** proportion of reported completions backed by
    appropriate evidence.
-   **Rework rate:** frequency and cost of corrections after delivery.
-   **Failure recovery:** proportion of recoverable failures handled
    without unsafe side effects.
-   **Permission correctness:** unauthorized actions blocked; required
    approvals obtained.
-   **Capability selection quality:** appropriate selection, successful
    invocation, and fallback rate.
-   **Human assignment quality:** usefulness, clarity, completion rate,
    and user-rated learning value.
-   **Learning effectiveness:** improvement on comparable tasks after a
    lesson is applied.
-   **Reuse effectiveness:** successful reuse of design patterns and
    domain-pack workflows.
-   **Operational health:** latency, cost, timeout rate, crash rate, and
    recovery time where measurable.
-   **Maintainability:** unresolved defects, type/lint debt, flaky tests,
    and documentation drift.

For each metric, record its definition, data source, baseline, target,
measurement window, and known limitations.

These goals do not authorize a large implementation pass. Sections 6–8
and the session checklist in §11 remain the near-term work. Map each
long-term goal to existing code before proposing a change, and implement
one approved vertical slice at a time.


---

# Cognitive Learning Core — Final Plan (appended 2026-12-06)



**Date:** 2026-12-06 · **Status:** finalised, awaiting implementation · **Device:** Apple M5, 16 GB, Python 3.14.10, macOS
**Repo:** `/Users/jadiya/Downloads/cat` (main, clean ruff/pyright, **837 tests OK / ~41 s**)

## 1. Goal

Turn CAT from an LLM-orchestrated multi-agent runtime into an architecture that **learns from experience, measures its own improvement, and can host real trainable neural models** — without weakening any existing guarantee (permissions, verification gates, advisory-only lessons).

**Non-goals:** no new orchestration layer; no second memory store; no training during a run; no online weight updates; no from-scratch training; no dependency added without approval; no new authoritative store.

## 2. Architecture — two systems, one core, one contract

```
A. CONTINUOUS LEARNING (every run)                         B. CONTROLLED NEURAL TRAINING (periodic, offline)
collect → memory (episodic/semantic/procedural)            curate + validate → train/fine-tune → benchmark on
→ pattern detection → retrieval → advisory adaptation      held-out evidence → compare to active → promote only
                                                            improvements (rollback always available)
                 └──────── derives features & preference pairs ┘                    │
                                              ▼                                     ▼
                              NeuralModel protocol  ◄──── registered model version ────┘
                              ModelRegistry (SQLite, immutable versions, audited promote/rollback)
                              Benchmark (the ONLY thing allowed to say "better")
```

**The contract that stops these becoming two codebases:** a `NeuralModel` protocol every predictor implements identically (baseline today, torch/PEFT tomorrow); a `ModelRegistry` whose versions are immutable artefacts; a `Benchmark` that pins seed + dataset hash + code version. Swapping in a trained model is then a *new registered version*, not a rewrite.

**Storage invariants (verified, not assumed):** `state.db` remains the authoritative event/audit record and is only ever read; `learning.db` holds all derived learning data; vectors live **inside** the SQLite file via `sqlite-vec` — no second store, no server. Capture is fail-soft: a broken memory degrades retrieval, never the verdict.

## 3. Research conclusions baked into this plan

| Question | Answer | Why |
|---|---|---|
| Vector store | **sqlite-vec** (same SQLite file, no server, macOS-arm64/py3.14 wheel) | Only option that preserves "SQLite is the single source of truth". Qdrant = optional adapter, never authoritative |
| Embeddings | **nomic-embed-text** (768-dim, MTEB 62.28, 274 MB) via **Ollama + one LiteLLM alias**; `bge-small-en-v1.5` (384-dim, 130 MB) as smaller alternative | Groq has no embeddings API; Ollama route adds **zero pip packages** and coexists with the existing 4.7 GB model |
| Embedding cache | Store **packed fp32/int8 BLOBs**, not JSON (768-dim JSON ≈ 15 KB/text vs ~3 KB packed) | Existing `learning_embeddings` stores JSON — 5× waste at scale |
| Neural training | **PyTorch MPS + fp16 + TRL**, `Qwen2.5-0.5B-Instruct`; **MLX 4-bit only if 3B+ is ever needed** | Measured on 16 GB: 0.5B = 1.06 GB peak, 5.35 it/s; 1.5B = 3.18 GB, 2.23 it/s → **10–20 min (0.5B) / 30–45 min (1.5B) per run** |
| MPS hard constraints | `bf16` unavailable (use fp16); **bitsandbytes/QLoRA unavailable on MPS**; `attn_implementation="sdpa"`; `PYTORCH_ENABLE_MPS_FALLBACK=1`; `PYTORCH_MPS_*_WATERMARK_RATIO=0.0`; `num_workers=0`; `pin_memory=False`; `caffeinate` long runs | Silent degradation avoided by encoding these in the trainer |
| Preference method | **ORPO** (not DPO) for ≤2,000 pairs; validate pairs, 10% holdout, win-rate ≥55% with 95% CI lower bound >50%, KL <0.5 nats | Fewer knobs, better on small data; promotion rule is statistical, not vibes |
| Prior art | Design matches the literature (Voyager success-gated skills, Zep bi-temporal validity, MemGuard trust scores, Reflexion admissibility) | Adopted: confidence+validity per memory, immutable audit metadata, forgetting as first-class, retrieve-don't-inject |
| skills.sh | **Install nothing** — no ML/PyTorch/HF skills exist there; the harness already loads the needed process skills | 1.66M generic skills, none relevant |
| SQLite vs MySQL | **SQLite stays.** 540 KB after 23 runs (~23 KB/run); 10k inserts in 0.02 s; indexed query 4.5 ms | Migration triggers: >1 writer machine, >500 writes/s, >20–50 GB DB, or per-user RLS → Postgres behind `LearningStore`, a backend swap |

## 4. Phases and gates

| Phase | Deliverable | Gate to enter |
|---|---|---|
| **1 Foundation** | three-type memory, experience capture, 5 neural interfaces + baselines, registry/benchmark/rollback, curated dataset export, wiring, docs | approved |
| 2 Retrieval | Ollama alias live, `sqlite-vec` index, recall@k benchmark written | phase 1 green + `ollama pull nomic-embed-text` + alias approval |
| 3 Predictors in the loop | advisory capability selection, rework limits, human-ask threshold; every application scored helped/neutral/hurt | ≥ ~200 recorded episodes |
| 4 Neural models | torch models on derived features, registered as versions, shadow mode → promotion | phase 3 shows signal + torch install approval |
| 5 Controlled training | ORPO/LoRA over curated pairs (MPS fp16), promotion by win-rate + CI + KL | curation validated, pair gate met, human sign-off |

## 5. Phase 1 — 8 tasks, TDD, 4 commits (all dependency-free, stdlib only)

| # | Task | Files | Key interfaces produced | Tests |
|---|---|---|---|---|
| 1.1 | Cognitive model + episodic store | `models.py`+, `store.py`+, `tests/test_cognition_store.py` | `Episode`, `Experience`, `PredictionRecord`, `ModelVersion`, `BenchmarkResult`, `PreferencePair`, `EvalCase` + store methods (`upsert_episode`, `experiences`, `signature_outcomes`, `register_model`, `active_model`, `benchmarks`, `preference_pairs`, `_migrate_cognition`) | 6 |
| 1.2 | Embedding/vector abstraction | `vector.py`, `tests/test_cognition_vector.py` | `EmbeddingProvider`, `VectorIndex`, `LiteLLMEmbeddingProvider`, `LocalVectorIndex`, import-guarded `SentenceTransformersProvider` / `QdrantVectorIndex` | 6 |
| 1.3 | MemoryCore + features | `memory.py`, `features.py`, `tests/test_cognition_memory.py` | `MemoryCore.remember/recall_episodes/semantic_memory/procedural_memory/retrieve/features` | 7 |
| 1.4 | Experience collector | `experience.py`, `tests/test_cognition_experience.py` | `RunSource`, `ExperienceCollector.capture/capture_if_new`, `run_outcome`, `episode_signature` | 10 |
| 1.5 | Neural interfaces + baselines | `interfaces.py`, `tests/test_cognition_interfaces.py` | 5 protocols + `build_baseline_stack(memory)` | 6 |
| 1.6 | Registry, benchmark, promote/rollback | `evaluation.py`, `tests/test_cognition_evaluation.py` | `Benchmark.cases`, `ModelRegistry.register/benchmark/promote/rollback/improvement_curve` | 8 |
| 1.7 | Curation + gated trainer | `curation.py`, `tests/test_cognition_curation.py` | `PreferenceCurator.collect/validate/export_jsonl`, `NeuralTrainer`, import-guarded `PeftPreferenceTrainer` | 6 |
| 1.8 | Wiring, CLI, docs | `supervisor.py` (1 hook), `learning/cli.py`, `__main__.py`, `__init__.py`, `docs/cognitive-architecture.md`, README row, `tests/test_cognition_pipeline.py` | `_capture_experience`, CLI `episodes/episode/memories/models/benchmark/promote/rollback/export-preferences` | 6 |

**Commits:** C1 = 1.1+1.2 · C2 = 1.3+1.4 · C3 = 1.5+1.6+1.7 · C4 = 1.8. Each commit uses explicit `git add <paths>` (never `-A`; the tree has unrelated uncommitted changes).

**Review focus (the inputs most likely to break a real user):**
1. Malformed/missing run data → capture returns `None`, logs `cognition_capture_failed`, run still reaches its verdict.
2. Two runs terminal at once → no lost/duplicated episodes (WAL + `BEGIN IMMEDIATE` + idempotent upsert — the pattern is verified working on py3.14).
3. Older `learning.db` → additive migration adds `cognition_*` tables, existing rows untouched.
4. Embedding provider unconfigured/failing → token-matched results, `fallback=True`, never raises, never returns non-validated lessons.
5. Promote/rollback with no active model / no benchmark / nothing to restore → explicit typed error, no partial state, audit row still written.
6. Credential-shaped strings in evidence → redaction matches the existing event sanitizer; curation refuses offending pairs.

## 6. Verification (baseline recorded, must be re-run after each commit)

```
.venv/bin/python -m unittest discover -s tests        # baseline: Ran 837 tests ... OK
.venv/bin/ruff check .                                # baseline: All checks passed!
.venv/bin/ruff format --check .
.venv/bin/pyright orchestrator/                       # baseline: 0 errors
.venv/bin/bandit -r orchestrator/learning -s B608 -q
.venv/bin/python tools/mock_run.py --workers 2        # offline end-to-end demo
.venv/bin/python -m orchestrator.learning episodes --json
```

## 7. Next steps (in order)

1. Switch out of plan mode.
2. Append this plan to `INSTRUCTIONSANDWORKDONE.md` as a standing future reference (write once, do not keep editing).
3. Task 1.1 → 1.8 with TDD, four commits, verification after each.
4. Full verification pass + offline mock_run demo (episode → benchmark → promote → rollback).
5. Independent review of the branch against `AGENTS.md`'s verification chain.
6. Then phase 2, on approval: `ollama pull nomic-embed-text` + alias + sqlite-vec recall benchmark.

## 8. Decisions already made (no need to re-litigate)

- Extend `orchestrator/learning` rather than create a second memory package (no duplicate system).
- SQLite, not MySQL. No MLflow (SQLite registry does versioning/promotion/rollback with an audit trail).
- All neural dependencies deferred; everything optional is import-guarded and tested for its failure behaviour.
- Lessons/predictions are advisory only; nothing learned may change a verdict, permission or capability rule.
- Phase 3 is code-buildable in one day but *validated* only after ~200 real episodes (wall-clock, not effort).

## 9. Open items to verify with Context7 / a dry run before the code that needs it

- `sqlite-vec` exact package name, macOS load-extension path, and the `ef_search` claim (docs I saw are brute-force only).
- LiteLLM Ollama embedding alias shape (lane supplied a config; confirm against current docs).
- TRL `ORPOConfig` API + MPS behaviour for the installed version.
- `nomic-embed-text` latency on M5 (measured elsewhere: ~66 ms median for short prompts).

## 10. Risks

| Risk | Mitigation |
|---|---|
| 800+ tests break via the supervisor hook | one fail-soft call site; run full suite per commit |
| Schema migration on existing `learning.db` | additive migration + a test that opens a pre-cognition DB |
| Model quality in phases 4–5 disappointing | promotion gate means we simply don't promote; baselines remain active |
| Episodes never accumulate fast enough to gate phase 3 | offline mock harness can generate synthetic episodes for interface tests; real gate stays real |


---

### Session 2026-12-07 (completion day) --- risk clearance, HEAD self-sufficiency, Cognitive Core phases 4-5, and a live-run defect ladder

**Starting Git state**
- Branch `main` @ `2165559`, 15 commits ahead of `origin/main` (never pushed), with the preserved
  uncommitted tree (30 modified + 9 untracked files) the user had been holding. User authorised
  completing everything today: all risks first, the HEAD split problem, then all 5 phases.
- Proven defect before any work: `git archive HEAD` copy → `python -m orchestrator approvals` →
  `ModuleNotFoundError` (committed `cli.py` imported untracked `orchestrator/approvals.py`).

**Work completed**
1. *Risk clearance (Track 0).* Committed the untracked load-bearing files (`8ec4ade`) and proved the
   fresh-archive smoke test (approvals CLI + 3 test modules, 24 tests OK). Untracked runtime
   artifacts (`state.db`, `mcp_audit.log`, ignored `learning.db`, `reports/`) and committed the
   preserved source tree (`f01cdab`, `1f1552f`). Installed gitleaks 8.30.1 (`~/.local/bin`).
2. *Live-run defect ladder (gateway healthy, Groq free tier, temp workspaces).* Seven live runs
   found and fixed five real defects, each with tests:
   - planner prompt's hardcoded role list still named the retired `task_planner` → options now
     derived from `PLAN_ROLES` (`9b3aaa5`);
   - capability model offered the unschedulable `task_planner` as eligible/reassignment target →
     eligible roles are now `PLAN_ROLES`-filtered (`1c3ce12`);
   - undeliverable roles' manifest paths shown as assignable → annotated reference-only (`9cab6c6`);
   - a descriptive criterion ("contains a short haiku about a cat") grep'd as a literal → prose
     objects are now `unverified`, never `unmet` (`04d2cea`);
   - PM's manifest trees (`docs/**`, `.agent_tasks/**`) made every docs task unplannable → PM
     restored `DELIVER_ARTIFACT`, implementation trees stay sealed (`f553233`);
   - the worker prompt's own example (`workspace/relative/path`) deadlocked the scope gate →
     prompt fixed, paths normalised (workspace-prefix stripped, dot-dirs preserved, traversal
     rejected) (`ba00699`).
   Run #7: `verdict=verified_success`, QA `ACCEPT`, audit `APPROVE`, 0 rework.
3. *Phase 4 (Track 2).* `torch_models.TorchSuccessPredictor` behind the unchanged protocol
   (import-guarded, deterministic, save/load with artifact validation) (`1a712ab`); benchmark cases
   carry the episode+experiences so any predictor scores the same evidence; config-gated
   `shadow_predictions` records per-task rows (`shadow=1`) that never touch a verdict
   (shadow runner + additive store migration + one supervisor call site); `tools/demo_neural.py`
   trains, measures (accuracy 1.000, Brier 0.000 vs baseline 0.500/0.250 on synthetic data),
   registers and leaves promotion to the gates.
4. *Phase 5 (Track 3).* Wilson-CI pair gate before a gated training export (`7a68b09`); MPS-safe
   ORPO/LoRA trainer boundary — gate first, typed `unavailable` result for missing packages,
   `prepared` (never a fabricated `success`) until training actually runs, deterministic holdout,
   measured win-rate + KL proxy from the two real models, model revision pinned
   (`6fe7679`, `ade2008`, `7d48523`). `tools/demo_training.py` proves the gate on 200 synthetic
   pairs and reports `TRAINING BLOCKED: cannot import name 'ORPOConfig' from 'trl'` — the pinned
   TRL 1.19 ships no ORPO API, so no real training run exists and none is claimed.
5. *Environment.* `requirements-neural.txt` pins torch 2.15.0 / trl 1.19.0 / peft 0.22.0 /
   accelerate 1.16.0 (MPS available; runtime `requirements.txt` untouched). Qwen2.5-0.5B-Instruct
   cached locally.

**Tests and verification**
- `.venv/bin/python -m unittest discover -s tests -p "test_*.py"` after every commit; final
  `Ran 1011 tests in 47.4s`, `OK`, exit 0 (966 at session start; +45: torch models 6, pair gate 6,
  trainer 5, shadow 10, prompt-roles 3, scope-paths 4, retired-role 2, descriptive-contains 3,
  ledger-adjacent updates).
- `.venv/bin/ruff check .` → All checks passed. `.venv/bin/pyright orchestrator/` → 0 errors.
- `.venv/bin/bandit -r orchestrator/ mcp_governance/ tools/ -s B608` → exit 0 (two new B615
  unpinned-download findings found and fixed by pinning the revision; demos' asserts replaced
  with reported failures).
- gitleaks 8.30.1 → `no leaks found`.
- `node --test frontend/src/design/ frontend/src/features/approvals/` → 33 pass.
- `./verify.sh` full run (ruff/pyright/bandit/gitleaks/unittest/`src` npm verify 25 tests) → all
  sections green.
- `tools/mock_run.py --workers 2` → `verified_success`; `tools/demo_neural.py` → DEMO PASSED;
  `tools/demo_training.py` → DEMO PASSED (gate verified, training blocked with reason).
- Live evidence: run `TASK-20261207104955-85853A` `verified_success` (report kept in its
  workspace; historical live runs remain labelled historical).

**Security**
- No secrets added; gitleaks clean; the new submission/prediction paths reuse the existing
  redaction. No check loosened: the capability gate still rejects implementation work for PM;
  promotion still requires a benchmark row and a measured gain; shadow can only add a row.
- Ruling recorded (user-visible): PM regained file delivery for its manifest documentation trees.
  The alternative (docs tasks unplannable) was proven by live runs.

**Commits** (20 total today; main, NOT pushed)
`8ec4ade` `3c949a2` `f01cdab` `1f1552f` `e7c9ab3` `4103ac9` `9b3aaa5` `1c3ce12` `9cab6c6`
`f553233` `1a712ab` `7a68b09` `04d2cea` `6fe7679` `ba00699` `ade2008` shadow wiring
`7d48523` + docs commits. Each commit carries only its own slice (explicit `git add <paths>`).

**Remaining issues**
- P1: push to `origin/main` (15+ commits ahead) — awaiting the user's word.
- P1: ORPO execution is blocked by the pinned TRL 1.19 (no ORPO API). Code path is complete and
  honestly reports blocked; an ORPO-capable TRL/version is a dependency decision for the user.
- P2: the promotion gate for a trained model (phase 5's last step) requires measured win-rate +
  CI + KL **and human sign-off**; no real preference pairs exist yet (learning DB starts empty;
  ~200 episodes accumulate only from real runs).
- P2: OS provisioning (8 macOS service users, group, socket dir, launchd) remains the only
  production-deployment blocker; local runs use trusted orchestration metadata.
- P2: 17 pre-existing pyright findings in `tests/test_plan_capability_validation.py` (`tests/` is
  outside verify.sh's pyright scope) — recorded, not fixed.

**Score reassessment**
- Categories: Core functionality, Security and governance, Testing and verification, Reliability
  and fault tolerance, Documentation.
- Evidence: five live-found defects fixed with regression tests and a `verified_success` live run;
  phases 4-5 exist in code with synthetic-data proof and honest gates; HEAD is now self-sufficient
  and the full gate is green. Score change: not asserted as a number; the evidence is recorded.
-   [x] 2026-12-07 completion day: 21 commits — HEAD self-sufficiency, risk
    clearance, five live-found defects fixed, Cognitive Core phase 4 shipped
    and phase 5 code-complete (ORPO execution blocked by TRL 1.19, reported
    honestly). Full gate green; pushed to origin (91b1ae9..c0c3396). Session
    entry in §12 has the evidence.
-   [x] OQ-1: TRL/ORPO dependency decision — **resolved 2026-12-07 (late)**: ORPO
    is importable at `trl.experimental.orpo` in the pinned TRL 1.19 (the
    top-level import was removed in 0.29). Real ORPO run executed on MPS:
    win-rate 0.000 / Wilson lower −0.000 / KL 0.005 on 200 synthetic pairs;
    the promotion gate correctly refused. Import-path and device fixes
    committed. See the session entry.
-   [ ] OQ-2: phase-5 promotion needs real preference pairs (learning DB starts
    empty; ~200 episodes accumulate only from real runs) plus human sign-off.
-   [ ] OQ-3: optional backlog — dashboard approvals button, true 2/3-role
    roster, personality voice in reports/dashboard, HTTP API for
    capabilities/lessons/assignments, semantic retrieval, remaining domain
    packs, 17 pre-existing pyright findings in tests/ (outside verify.sh scope).

### Session 2026-12-07 (evening addendum) — ORPO found and executed; the promotion gate refuses

**Work completed**
- The evening investigation (`.superpowers/sdd/.../trl-orpo-report.md`) found ORPO
  alive at `trl.experimental.orpo` in the pinned TRL 1.19 — the top-level import
  was removed in 0.29, so the morning "blocked" record was an import-path error,
  not a missing API. Corrected the probe and the training body to try the
  experimental path first (top-level fallback), and the experimental warning is
  silenced only inside the scoped constraint environment.
- A real ORPO/LoRA run then executed on MPS and exposed three genuine defects,
  all fixed with the existing tests kept green: the holdout scorer fed CPU
  tensors to an MPS policy (`_text_logprob` now moves inputs to the model's
  device); `from_pretrained` deprecated `torch_dtype` (now `dtype=` with a
  fallback); the trainer needed `dataloader_pin_memory=False` and
  `remove_unused_columns=False` (the preference collator warned).
- `tools/demo_training.py` now runs the whole boundary for real:
  gate (200 pairs, Wilson lower 0.981) → prepare → **ORPO train** → measure →
  `win_rate=0.000`, `wilson_lower=-0.000`, `kl=0.005` → **promotion gate not
  met**. The gate refusing a worse model is the intended behaviour, and it is
  now demonstrated rather than asserted.

**Tests and verification**
- `.venv/bin/python -m unittest tests.test_learning_trainer` → `Ran 8 tests`,
  `OK` (8-step real training replaced by contract tests with a mocked
  `_orpo_run`; the real run is the demo's evidence, not a unit test's).
- `.venv/bin/ruff check` + `.venv/bin/pyright` on every touched file → clean /
  0 errors.
- Real run evidence: `python tools/demo_training.py --keep` → `DEMO PASSED
  (trained, measured)` with the numbers above; artifacts kept in the printed
  temp dir.

**Security**
- Nothing promoted; `min_gain`/benchmark rules untouched; the experimental TRL
  API is recorded as a stability risk mitigated by the `trl==1.19.0` pin.

**Commits**: import-path probe + device/dtype/config fixes + contract tests
(this addendum). Evening commits pushed with the day's 21.

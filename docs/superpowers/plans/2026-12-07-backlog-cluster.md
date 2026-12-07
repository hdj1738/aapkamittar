# Backlog Cluster: Approvals Visibility, Report Voice, Test-Type Debt

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Close three long-standing items in one pass: the dashboard shows pending human approvals (the remaining half of the human-approval channel), the run report speaks in the enforced personality voice, and the 17 pre-existing pyright findings in the capability tests are fixed properly.

**Architecture:** Three independent tasks with disjoint files. The dashboard stays strictly read-only (`mode=ro` is its documented guarantee, and the approvals a live run waits on live in that run's in-memory store — a cross-process grant is explicitly out of scope and stays documented as such). The report voice reuses the existing checked `closing_line` contract rather than inventing a second voice. The type-debt fix narrows types without touching a single assertion.

**Tech Stack:** Python 3.14, existing Tk dashboard (read-only), `orchestrator/personality.py` (existing contract), `orchestrator/run_report.py`, unittest + the dashboard's 68 behavioural checks.

**Spec:** `INSTRUCTIONSANDWORKDONE.md` §12 remaining issues; `README.md` "Run-loop approval visibility" limitation note; `docs/` voice/personality notes.

## Global Constraints

- The dashboard remains strictly read-only: no writes, no grants, no process control. It may only display what the audit log already records.
- The personality voice's hard rules are frozen: never claim an unrun check, never invent evidence, never overclaim. Any report line the voice produces must pass `check_line` or the renderer must fail loudly.
- No new dependency, no new runtime surface, no new event types beyond reuse of the existing taxonomy.
- Full gate after every commit: suite green, ruff, pyright 0 errors on touched files.

---

### Task A: Dashboard shows pending approvals (read-only)

**Files:** Modify `orchestrator/dashboard.py` (or `dashboard_report.py` — implementer follows the existing popup's structure); Test: extend the existing dashboard behavioural suite (`tests/test_dashboard*.py`, append only).

- [ ] **Step 1:** Failing behavioural test: with a state DB whose audit log shows pending approvals, the dashboard's rendered summary includes a "Pending human approvals" section naming agent, category, action, target and the grant channel (the out-of-band env-var mechanism), and marks it read-only.
- [ ] **Step 2:** Implement: reuse `orchestrator.approvals.pending_approvals`/`render_pending` (already committed, read-only, fail-closed) — the dashboard must not re-implement audit parsing. Absent/empty log renders a clean "none" state; a malformed log must not crash the popup.
- [ ] **Step 3:** Dashboard's "strictly read-only" guarantee is unchanged and pinned by an existing test; add one line to the popup's own text making the no-grant boundary explicit to the operator.
- [ ] **Step 4:** Dashboard behavioural suite green; full suite green; ruff + pyright clean on touched files.

### Task B: The run report speaks in the checked voice

**Files:** Modify `orchestrator/run_report.py` (+ `orchestrator/personality.py` only if a helper is genuinely missing); Test: new `tests/test_report_voice.py`.

- [ ] **Step 1:** Failing test: a report for a `completed`/`verified_success` run renders its closing line through `personality.closing_line`, and the rendered line passes `personality.check_line`; a report for a failed run does the same with the failure verdict (honest, no victory phrasing).
- [ ] **Step 2:** Implement: the markdown report's final line (and the CLI's report-path print if it prints one) uses the existing voice; the voice's hard rules are enforced by `check_line` — if a line would overclaim, the renderer must fail loudly rather than ship it.
- [ ] **Step 3:** Existing report tests stay green (their fixtures don't break); new tests pin: success voice, failure voice, unverified-criterion honesty (the line must not claim criteria that were unverified).
- [ ] **Step 4:** Full suite green; ruff + pyright clean.

### Task C: Fix the 17 pyright findings in the capability tests (controller lane)

**Files:** `tests/test_plan_capability_validation.py` only.

- [ ] **Step 1:** Reproduce: `.venv/bin/pyright tests/test_plan_capability_validation.py` → 17 errors (`Plan | None` passed to validators; `cache_clear` on a function).
- [ ] **Step 2:** Narrow types properly: bind the plan, `assert plan is not None` (or restructure the normalize_plan consumption), and fix the lru_cache access. No assertion in any test changes meaning; the suite must stay green with the same count.
- [ ] **Step 3:** `pyright tests/test_plan_capability_validation.py` → 0 errors; module suite green; ruff clean.

## Review Focus

1. **Dashboard claims a grant it cannot make** — the section must say read-only and name the out-of-band channel, never imply an in-popup approve button (Task A's own test pins the wording).
2. **Voice overclaims on an unverified criterion** — `check_line` rejects; the renderer fails loudly instead of shipping (Task B).
3. **Test narrowing weakens a check** — Task C's diff must contain no assertion changes; reviewer diffs semantics, not just types.
4. **Absent or malformed audit log** crashes the popup — Task A pins a clean "none" state and no crash.
5. **Report fixtures break** downstream consumers of the markdown — Task B keeps every existing report test green.
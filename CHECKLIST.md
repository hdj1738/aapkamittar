# CHECKLIST.md — Prioritized Action Items

## Verification status (re-checked 2026-12-04)
- Command: `.venv/bin/python -m unittest discover -s tests -p "test_*.py"`
- Tests: **547** (verified 2026-12-04, exit code 0)
- Notes: ruff, pyright, bandit, gitleaks were NOT run this session.

> Last updated after the live-run remediation pass. The full suite is
> **547 tests, verified 2026-12-04**, `opencode mcp list` reports
> `✓ gov-proxy  connected`, and a **live run against real models completed with
> verdict `verified_success`** (`TASK-20261126100256-5AD98C`).
> See [`liverun.md`](liverun.md) for the full monitored report.
> The live E2E claim (`TASK-20261126100256-5AD98C`) is historical evidence from a
> prior session and has not been reproduced this session. Live run requires
> model credentials and a gateway that is not running now.

## ✅ COMPLETED

### 1. OpenCode Session Persistence — FIXED
- [x] Debug why OpenCode "dropped" the MCP connection after `initialize`
- [x] Root cause: the proxy only spoke LSP-style `Content-Length` framing,
      while the MCP stdio transport (and OpenCode) uses **newline-delimited
      JSON**. The proxy blocked waiting for a header that never arrived, which
      surfaced as "Request timed out".
- [x] Proxy now accepts both framings and replies in the framing the client used
- [x] Launcher now serves multiple requests per connection (the proxy's
      `issue_credential` + `activate` handshake previously hit a broken pipe)
- [x] Wrapper resolves its own directory, so it works from any cwd
- [x] `opencode.json` uses the published `$schema` and an explicit interpreter
- [x] Verified: `opencode mcp list` → `✓ gov-proxy  connected` (6 tools)

### 3. Orchestrator Integration — DONE (mock **and** live)
- [x] Offline E2E: plan → worker → QA → audit → report
- [x] 2-worker and 3-worker profiles via `tools/mock_run.py`
- [x] Bounded rework loop verified (`attempts=2`, `rework=1`)
- [x] Governed tool execution verified through the proxy
- [x] Final report generated
- [x] **Live E2E against real models**: `TASK-20261126100256-5AD98C` →
      `COMPLETED` / `verified_success`, 4 model calls, 18,794 tokens, 0 rework,
      QA `ACCEPT`, auditor `APPROVE`, 3 files written and audit-logged `ALLOW`
- [x] Live run was killed mid-flight and recovered by `orchestrator resume`
      without re-running completed stages or re-spending their tokens

### 5. Security & Reliability Review — DONE
- [x] Permission enforcement tests (path traversal, symlink, governance blocks)
- [x] Least-privilege manifest scopes for every role
- [x] `requires_approval: null` now actually triggers approval
- [x] Audit logs capture all decisions
- [x] Dashboard surfaces denied tools, scope violations and blocked tasks

### 7. Install / Secrets Hygiene — DONE
- [x] `.gitignore` (`.env`, `__pycache__`, logs)
- [x] `.env.example` at project root
- [x] `requirements.txt`
- [x] `README.md`
- [x] `__pycache__` untracked from git
- [x] `.env` auto-loading in the CLI (existing env vars still win)

### 8. Dashboard — DONE
- [x] Read-only Tkinter popup: `python -m orchestrator dashboard`
- [x] Per-agent state, current task, attempts, rework, last event
- [x] Task ownership, dependencies, scope and allocation warnings
- [x] Recorded model calls / failures / tokens
- [x] Configured limits and rework remaining
- [x] **Live message feed** — every runtime event, newest first, level-coloured
      and human-labelled
- [x] **Per-agent "Doing now" column** derived from live state
- [x] Per-agent token counts, event age, elapsed run time
- [x] Strictly read-only (`mode=ro` on the state database)

### 9. Live Runtime Hardening — DONE
- [x] Fixed the LiteLLM API-key interpolation (`${VAR}` → `os.environ/VAR`)
- [x] Removed the `environment_variables:` null block that blanked the key
- [x] `validate_gateway.py` fails the build on either regression
- [x] Added `tools/gateway.sh` — supervised launcher that restarts LiteLLM and
      waits for health
- [x] Wired the local Ollama tier as a zero-quota fallback for every alias
- [x] Cut `context_char_limit` 24,000 → 12,000 to fit Groq's 8,000 TPM cap
- [x] `reasoning_effort: low` so reasoning tokens stop eating the output budget
- [x] File delivery gated on the **manifest**, not a hard-coded role list
- [x] Worker prompt made role-aware; `<original_request>` propagated to workers
- [x] QA scoped to each task's own acceptance criteria
- [x] Removed `TASK_PLANNER` from `PLAN_ROLES`; planner rules tightened
      (no needless contract task, only checkable criteria)

---

## 🔲 STILL OPEN

### 2b. Human approval channel — high impact
- [ ] Add `orchestrator approve` command + dashboard button
- [ ] Require human approval before any write to `src/types/**` (the
      `system_architect` can currently rewrite the shared contract unguarded)
- [ ] Let a blocked agent ask for human input instead of stalling the pipeline

> **Why**: `AGENTS.md` requires human approval for contract changes and
> destructive operations, but there is no path for it in the run loop. These two
> items close together.

### 4. Cline Integration — optional second client
- [ ] Install Cline VS Code extension
- [ ] Add MCP server config (same as OpenCode)
- [ ] Verify governed proxy works with Cline

### 6. OS Provisioning — only for production deployment
- [ ] 8 macOS service users
- [ ] `mcp_agents` group (GID 10000)
- [ ] `/var/run/mcp_governance` socket dir
- [ ] Launchd plists + Ed25519 key distribution

### 7. Phase 0 gate + contract ownership
- [x] Enforce `.agent_tasks/task_spec.json` as a hard gate (orchestrator/phase0.py + supervisor._phase0_gate + tests/test_phase0_gate.py); Phase 0 IS a hard gate — it fails a run before any model call if task_spec.json is missing/empty, has duplicate ids, overlapping directories, or a task with no target directory; it is a no-op when no spec is declared (tests/test_phase0_gate.py).
- [x] `system_architect` writes to `src/types/index.ts` are gated by `mcp_governance/manifest.json` governance_paths (line 55: `${WORKSPACE_ROOT}/src/types/`) and interceptor enforcement at write time (`mcp_governance/interceptor.py:612-624`); `governance_modification_requires_approval` is true and the interceptor blocks ungranted modifications.

### 8. True 2/3-role roster
- [ ] Make `AgentRegistry` accept a role subset
- [ ] Decide how independent review is preserved when QA/auditor are removed

### 9. Runtime robustness
- [ ] Let the planner schedule a real `test_command` so QA has runtime
      evidence, not just file inspection
- [ ] Detach run processes (`setsid`) so a shell exit cannot kill a live run

---

## ✅ CORE KIT STATUS

| Component | Status |
|-----------|--------|
| F-01 Manifest + Interceptor | Scoped, least-privilege; 106 tests PASS |
| F-02 Proxy Tests (e2e/smoke) | 20/20 PASS (both framings) |
| E.2.1 Launcher auth | 31/31 PASS; handshake fixed |
| L.1 Gateway Config | 10/10 validations PASS; **live gateway verified** |
| L.2 Role→Model Routing | 8/8 roles configured; **live calls verified** on Groq + Ollama |
| O.1 Orchestrator | **547 tests PASS** (verified 2026-12-04); live run `verified_success` historical |
| OpenCode Integration | Connected — 6 governed tools; live call verified |
| Dashboard | Read-only popup with live message feed — working |

---

## 📋 YOUR INPUT NEEDED

| Item | You Provide | I Do |
|------|-------------|------|
| OS provisioning (optional) | Run the privileged setup, or skip it | Keep the runtime on trusted orchestration metadata |
| Human-approval workflow | Decide the UX: CLI command, dashboard button, or both | Implement the channel and gate `src/types/**` writes behind it |
| Test strategy for generated code | Choose the command a planner may schedule | Wire `test_command` into the plan so QA has runtime evidence |
| Tier / quota choice | Accept smaller prompts, or use a paid tier | Tune context and token limits to fit the tier |

> **No key is needed to start.** The local Ollama tier runs the whole pipeline
> with no quota and no credentials. A Groq free-tier key only makes the hosted
> reasoning models available as the primary tier.

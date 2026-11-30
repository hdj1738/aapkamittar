# Architecture discovery findings

Repository inspection performed before any edit. No source was modified.

## 1. Orchestrator architecture

- **Language/runtime:** Python 3.11+ (repo runs 3.14); **no web framework**. The `orchestrator` package is a self-contained runtime; CLI is `python -m orchestrator`.
- **`orchestrator/runtime.py`** `Orchestrator` facade; `build()` composes config, `Store`, `ModelRouter`, `AgentRegistry`, `GovernedTools`, `Supervisor`.
- **`orchestrator/supervisor.py`** `Supervisor.execute(...)` drives a bounded state machine; `resume(...)` recovers from persisted state. **No arbitrary pause/resume hook exists.** Cancellation is cooperative (`cancel_requested`, checked at safe checkpoints; `request_cancel`). Terminal states `COMPLETED/FAILED/CANCELLED`. `BLOCKED` is only escapable via `CANCELLED`.
- **`orchestrator/contracts.py`** roles, 12-field handoff, plan validation, QA/audit contracts. Shared; not modified.
- **`orchestrator/identity.py`** trusted-orchestration-metadata identity; never trusts payload. Human approver identity is **not** an orchestrator role, so HITL defines its own `Principal`.
- **`orchestrator/observability.py`** `EventLog` → `store.record_event`; redacted. Events table is Phase 1; we emit only via optional `StoreEventEmitter`.

## 2. Existing approval / escalation mechanisms

- **`mcp_governance/interceptor.py`** is the real governance gate. `intercept_request(...)`. `default_policy: deny`. `_agent_allows` returns `(allowed, denied, requires_approval)`. `_required_approval_reason` maps operations to manifest `human_approval.required_for` keys: `deleting_files`, `installing_dependencies`, `modifying_secrets_or_credentials`, `destructive_database_operations`, `git_push_and_publishing`, `unrestricted_network_access`, `changes_outside_assigned_workspace_boundaries`, `modifying_governance_rules`. `_is_governance_target`. Scope enforcement. Path-traversal/symlink checks.
- **In-memory human-approval channel** in `mcp_governance/interceptor.py`: `_approval_store`, `_request_approval`, `_grant_approval`, `_approve_request`, `_consume_approval_reason`, `_find_matching_approval`, `_try_env_approval`. Bound to agent+tool+action+target+request; single-use; TTL; `agent_self_approval_forbidden`; fail-closed audit; **not durable across restart**, **not shown in any UI**, **no CLI**. `HUMAN_APPROVAL_REQUIRED` error category in `orchestrator.errors`.
- **`ErrorCategory.HUMAN_APPROVAL_REQUIRED`** exists; no pause path in the run loop; `Supervisor` would mark a task failed/blocked. README lists "no human-escalation path in the run loop" and "no `orchestrator approve` command" as known gaps. **This Phase 5 subsystem fills that gap as an independent module + adapter**, without editing those files.
- **Governance separation is explicit:** approval does not grant permission; `_human_approval_check` runs *inside* `_intercept` alongside `_agent_allows`; `_consume_approval` re-validates binding. We preserve this; see `tests/test_hitl_governance.py`.

## 3. Existing pause / resume capabilities

- `orchestrator cancel` → `Orchestrator.cancel` → `Store.request_cancel` (sets `cancel_requested`); supervisor stops at next safe checkpoint. No pause. `resume` → `Supervisor.execute(..., resume=True)` → `_prepare_resume` resets interrupted `RUNNING` subtasks to `BLOCKED`; resumes from persisted state; no approval gate. No unsafe replay.
- **Conclusion:** native pause/resume is incomplete. Per §5, we implement `OrchestratorControlAdapter` + `ApprovalGate` + standalone `RecordingAdapter`/`CallbackAdapter`, persist `hitl_pauses`, and document what the native orchestrator must connect. We do **not** rewrite the orchestrator.

## 4. Existing API conventions

- No HTTP API exists. CLI prints JSON with `--json`, `_print_error`, exit codes, `--json`, global `--workspace/--state-dir/--manifest`. `dashboard` is a read-only **Tkinter** app over SQLite `mode=ro`.
- We add `orchestrator/hitl/api.py` using **stdlib `http.server.ThreadingHTTPServer`** (no new dependency), matching CLI conventions; `POST /api/approvals/...`, `GET ...`, JSON envelope `{"ok":...}` / `{"error": {code,message,details}}`, pagination `limit/offset/order`. Token auth. No arbitrary execution.

## 5. Existing frontend conventions

- Frontend is **not React/Vite**. `src/components/` has a tiny TS demo; `src/components/site/` is a static site; `orchestrator/dashboard.py` is Tkinter. No `package.json`.
- We add an **independently owned, framework-agnostic ES-module feature** `frontend/src/features/approvals/`, servable by our API and testable with `node --test`. Does not rewrite shared dashboard pages or the Tkinter dashboard.

## 6. Existing persistence

- **SQLite** via `orchestrator/store.py` `Store`, single connection + `threading.RLock`, `with conn:` transactions, WAL, `busy_timeout`, `PRAGMA foreign_keys`, `sqlite3.Row`. Schema `_SCHEMA` executed idempotently; `SCHEMA_VERSION`. **No migration registry.** Tables: `meta`, `runs`, `transitions`, `subtasks`, `events`.
- **Decision:** independent `hitl_*` schema in a dedicated `approvals.db`, with `migrations/001_approvals.sql`. No shared table is read/written; safe to apply to `state.db`. `BEGIN IMMEDIATE`, conditional `UPDATE ... WHERE status='PENDING'`, `UNIQUE(approval_id)` on decisions, append-only `hitl_audit`. Phase 1 untouched.

## 7. Governance / security rules that must be preserved

- deny-by-default manifest; known roles/tools; canonical paths; no traversal; symlink off; scope; governance files need approval; fail-closed audit; secret redaction; no unrestricted shell; test allowlist; identity from trusted layer; approval binding; `agent_self_approval_forbidden`.
- We add our own authorization layer *on top*, never bypassing governance; `ExecutionAuthorization.governance_required` is always `True`.
- `.clinerules/01-hard-constraints.md`, `02-phase-zero-contract.md`, `03-multi-agent-architecture.md`, `AGENTS.md` read. Phase-0 contract/task spec and human-approval requirements honored. No shared contract modified.

## 8. Shared interfaces that remain untouched

`orchestrator.store.Store`, `RunState`, `TRANSITIONS`; `orchestrator.observability.EventLog`; `orchestrator.contracts.*`; `mcp_governance.interceptor.intercept_request`; `mcp_governance.manifest.json`; `permission_matrix.json`; `litellm/routing.py`; `orchestrator.cli.main`; `orchestrator.dashboard.*`; `src/types/**`; `.agent_tasks/task_spec.json`.

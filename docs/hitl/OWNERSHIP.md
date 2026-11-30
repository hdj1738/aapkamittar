# Ownership map (Phase 5 HITL vs Phase 1 Observability)

## Branch and worktree

- **Branch:** `feature/hitl-control-plane`
- **Worktree:** this independent Git worktree; nothing outside it is read or written.
- **Other agent (Phase 1):** owns Phase 1 event persistence, Run Replay, execution timeline, shared SQLite tables/migrations. We do **not** touch those.

## Owned by this subsystem (safe to edit, only on `feature/hitl-control-plane`)

### New package `orchestrator/hitl/**`
| File | Owns |
|---|---|
| `models.py` | HITL contracts, validation, state machine, errors, `Principal` |
| `store.py` | `hitl_*` SQLite schema + transactional persistence |
| `policies.py` | escalation policies + execution authorization |
| `service.py` | `ApprovalService` lifecycle/authz/idempotency/expiry |
| `events.py` | event contract + optional emitters |
| `adapter.py` | `OrchestratorControlAdapter`, `ApprovalGate`, standalone impls |
| `api.py` | HTTP API + token scopes + static serving |
| `cli.py` | standalone CLI |
| `__init__.py`, `__main__.py` | package exports + `python -m orchestrator.hitl` |
| `migrations/001_approvals.sql` | independently owned migration artifact |

### New frontend feature `frontend/src/features/approvals/**`
`index.html`, `approvals.css`, `approvals.mjs`, `api.mjs`, `logic.mjs`, `render.mjs`, `logic.test.mjs`. No shared dashboard page is rewritten; this is additive.

### New tests `tests/test_hitl_*.py`, `tests/hitl_test_support.py`

### New docs `docs/hitl/**`

### New CLI wrapper `tools/orchestrator-approvals`

## Explicitly untouched (shared / Phase 1-owned)

- `orchestrator/store.py`, `orchestrator/supervisor.py`, `orchestrator/runtime.py`, `orchestrator/cli.py`, `orchestrator/dashboard.py`, `orchestrator/contracts.py`, `orchestrator/models.py`, `orchestrator/observability.py`, `orchestrator/config.py`, `orchestrator/identity.py`, `orchestrator/__init__.py`, `orchestrator/__main__.py`
- `mcp_governance/**` (manifest, interceptor, proxy, launcher) — inspected, not modified. `permission_matrix.json`, `.mcp.json`, `mcp_audit.log`
- `litellm/**` (routing, gateway, aliases, `config.yaml`)
- `.agent_tasks/**` shared task specs
- `src/types/**` shared contract
- `src/components/**`, `src/components/site/**` existing demo frontend; no `package.json` added
- `.orchestrator/state.db` and its Phase 1 tables; `.clinerules/**`, `AGENTS.md`, `README.md`
- existing `tests/**` except newly added `tests/test_hitl_*.py` + `tests/hitl_test_support.py`

## Isolation guarantees for this subsystem

- HITL tables are prefixed `hitl_`.
- HITL data lives in a dedicated `approvals.db` by default; it can also point at `state.db` because no shared table is read or written. (Confirmed: `hitl_*` only.)
- `ApprovalService` never calls `GovernedTools`, `intercept_request`, a shell, or `supervisor`. No arbitrary execution.
- Events reach Phase 1 only via the **optional** `StoreEventEmitter`, which uses the existing public `Store.record_event`; default is a no-op `NullEventEmitter`. Not wired by default.
- No changes to LiteLLM routing or MCP governance; governance is re-checked independently after HITL.

## Integration seams (no shared-file edits required)

1. **Adapter** `orchestrator.hitl.adapter.OrchestratorControlAdapter` implemented by the native orchestrator.
2. **Events** `orchestrator.hitl.events.EventEmitter`; `StoreEventEmitter` optional.
3. **CLI registration** independent `python -m orchestrator.hitl`; optional 1-block patch in `docs/hitl/patches/` to add `approvals` to `orchestrator/cli.py`.
4. **Persistence** `orchestrator/hitl/migrations/001_approvals.sql` applied as-is to a new DB or the main `state.db`.

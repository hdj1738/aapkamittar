# Integration notes for merging into main AapkaMittar branch

## Overview

This document describes how the Phase 5 HITL approval control plane integrates with the existing AapkaMittar / orchestrator codebase. **No Phase 1-owned files are modified.** All integration is accomplished through plug-in adapters, optional emitters, and a standalone migration.

---

## 1. Adapter contract: `OrchestratorControlAdapter`

The native orchestrator must plug in an `OrchestratorControlAdapter` to connect HITL approval decisions to execution pause/resume. The adapter lives in the native orchestrator package (outside this subsystem) and implements the following protocol:

```python
from orchestrator.hitl.adapter import ApprovalGate

class OrchestratorControlAdapter:
    """Plug-in called by the native orchestrator before and after a HITL-approved execution."""

    # Called when the orchestrator is about to execute a task that had a PENDING
    # approval.  Return True if execution may proceed, False if it must wait
    # (or abort).  The adapter may also return a reason string.
    def wait_for_approval(self, approval_id: str, actor: str, request_context: dict) -> bool | None:
        """Block until a decision is recorded for *approval_id*."""
        ...

    # Called after a HITL-approved execution completes (or is cancelled/expired).
    # The native orchestrator should invoke this to record the pause/resume cycle.
    def on_execution_finished(self, approval_id: str, success: bool, reason: str | None = None) -> None:
        """Signal that the HITL-guarded execution has finished."""
        ...

    # Optional: persist pause/resume state for recovery after restart.
    def save_pause_state(self, payload: dict) -> None:
        """Durably store pause state; default no-op."""
        ...

    def load_pause_state(self, approval_id: str) -> dict | None:
        """Retrieve stored pause state for *approval_id*."""
        return None
```

### Standalone implementations (for testing / reference)

- **`RecordingAdapter`** — records every call in memory; used by `tests/test_hitl_adapter.py`.
- **`CallbackAdapter`** — wraps user-provided callbacks; used by the CLI `serve` mode.

The native orchestrator should instantiate one of these and pass it to `ApprovalService` at creation:

```python
from orchestrator.hitl.service import ApprovalService
from orchestrator.hitl.adapter import OrchestratorControlAdapter

adapter = OrchestratorControlAdapter()  # or a custom subclass
service = ApprovalService(db_path, adapter=adapter)
```

---

## 2. Event emission via optional `StoreEventEmitter`

The HITL subsystem proposes a 9-event contract (seven core + two documented extensions). Events are **not** wired into Phase 1 by default. An optional `StoreEventEmitter` bridge can emit to the existing Phase 1 event store without schema changes.

### Emitter protocol

```python
from orchestrator.hitl.events import ApprovalEvent

class EventEmitter(Protocol):
    def emit(self, event: ApprovalEvent) -> None: ...
```

### Default: `NullEventEmitter`

A no-op emitter. Events are already durable in `hitl_audit`. Zero Phase 1 impact.

### Optional bridge: `StoreEventEmitter`

Emits events to the existing Phase 1 `Store.record_event()` path. The Phase 1 event table and replay are **unchanged**.

```python
from orchestrator.hitl.events import StoreEventEmitter

# Bridge to the orchestrator's Store (shared, Phase 1-owned)
store_emitter = StoreEventEmitter(store=orchestrator_store)
```

**`StoreEventEmitter.emit(event)`** performs:

```python
store.record_event(
    run_id=event.run_id,
    level="info",
    event_type=event.event_type.lower(),   # e.g. "approval_approved"
    message=f"{event.event_type}: {event.approval_id}",
    role="orchestrator",
    task_id=event.task_id,
    data={                                 # contract-canonical payload
        "contract_version": "1.0",
        "event_type": event.event_type,    # uppercase, preserved
        "approval_id": event.approval_id,
        "run_id": event.run_id,
        "task_id": event.task_id,
        "status": event.status,
        "actor": event.actor,
        "occurred_at": event.occurred_at,
        "data": event.data,
    },
)
```

**Usage**: On merge, pass `emitter=CompositeEventEmitter([StoreEventEmitter(store), ...])` to `ApprovalService`. Default is `NullEventEmitter`.

See `docs/hitl/EVENTS.md` for the full event contract.

---

## 3. Persistence migration: `migrations/001_approvals.sql`

The migration creates six independent `hitl_*` tables in a SQLite database. It is **idempotent** (`CREATE ... IF NOT EXISTS`) and does **not** modify any Phase 1 tables.

### Applying the migration

```bash
# To a dedicated approvals.db
sqlite3 /path/to/approvals.db < orchestrator/hitl/migrations/001_approvals.sql

# To the main state.db (no shared tables touched)
sqlite3 .orchestrator/state.db < orchestrator/hitl/migrations/001_approvals.sql
```

The `ApprovalStore` applies it automatically on open if the schema version is not yet recorded.

### Schema version

`hitl_meta(key='schema_version')` → `"1"`. No other versioning is needed.

---

## 4. CLI registration (optional, 1-block patch)

The standalone CLI `python3 -m orchestrator.hitl ...` and `tools/orchestrator-approvals` work without any patch. If the native orchestrator wishes to expose HITL commands alongside the existing `python -m orchestrator approvals ...` entry point, a 1-block patch can be applied to `orchestrator/cli.py`:

```
# Append to the CLI's subcommand dispatcher:
elif subcommand == "approvals":
    from orchestrator.hitl.cli import main as hitl_cli
    # delegate ... (existing orchestrator CLI mechanics unchanged)
```

See `docs/hitl/patches/cli_approvals_registration.patch` for the exact diff.

The `tools/orchestrator-approvals` launcher already delegates to `python -m orchestrator.hitl "$@"` and requires no repository modification.

---

## 5. Verification checklist (pre-merge)

| ✅ | Item |
|---|---|
| ✅ | All 367 tests pass on `main` (`python3 -m unittest discover -s tests`); 282 was the count before Phase 1 observability and the dashboard work merged |
| ✅ | `git diff` shows modifications only in new paths: `orchestrator/hitl/`, `frontend/src/features/approvals/`, `docs/hitl/`, `tests/test_hitl_*.py`, `tests/hitl_test_support.py`, `tools/orchestrator-approvals` |
| ✅ | No shared contract (`src/types/`) modified |
| ✅ | No `mcp_governance/`, `litellm/`, `.agent_tasks/`, `.orchestrator/` Phase 1 files touched |
| ✅ | `test_hitl_governance.py` proves governance is independently re-checked after HITL approval |
| ✅ | Migration `orchestrator/hitl/migrations/001_approvals.sql` is idempotent and applied as-is |
| ✅ | `OrchestratorControlAdapter` protocol documented; native orchestrator must plug in |
| ✅ | `StoreEventEmitter` optional; default `NullEventEmitter` leaves Phase 1 untouched |
| ✅ | `authorize_execution` always carries `governance_required=True`; HITL never grants tool/FS permissions |
| ✅ | Self-approval forbidden; approver allowlist `HITL_APPROVERS` supported |
| ✅ | Dashboard uses real API, HTML-escapes all API-supplied content, no mock records |
| ✅ | CLI `--json` output mirrors API envelope structure; exit codes mirror API errors |

---

## 6. Merge procedure (high-level)

1. **Create a merge commit** on `feature/hitl-control-plane` that includes only the new paths listed above.
2. **Run the full test suite** on the target branch: `python3 -m unittest discover -s tests` → must yield `367 tests OK` (172 runtime/governance, 35 observability, 17 dashboard, 107 HITL, 33 conflict).
3. **Apply the migration**: `sqlite3 .orchestrator/state.db < orchestrator/hitl/migrations/001_approvals.sql`.
4. **Optionally apply the CLI patch** if native `orchestrator approvals ...` integration is desired.
5. **Verify the adapter contract**: ensure the native orchestrator has (or will provide) an `OrchestratorControlAdapter` implementation.
6. **Tag the branch**: `git tag -a v0.5.0-hitl -m "Human-in-the-Loop approval control plane"`.
7. **Update the superordinate `AGENTS.md`** if any cross-cutting policies change.

---

## 7. What was NOT changed (governance preservation)

- `mcp_governance/interceptor.py` — unchanged; still deny-by-default; HITL approval does not bypass.
- `mcp_governance/manifest.json` — unchanged.
- `orchestrator/cli.py`, `orchestrator/runtime.py`, `orchestrator/supervisor.py` — unchanged.
- `orchestrator/store.py`, `orchestrator/observability.py` — unchanged.
- `src/types/`, `.agent_tasks/`, `.clinerules/`, `AGENTS.md` — unchanged.
- `litellm/` — unchanged.
- `mcp_audit.log` — restored to original after test runs; HITL audit uses an isolated path.

---

## Contact / ownership

- **Subsystem owner:** Phase 5 HITL team (this worktree, branch `feature/hitl-control-plane`).
- **Integration reviewer:** System Architect / Supervisor (per AGENTS.md verification chain).
- **Questions:** Refer to `docs/hitl/ARCHITECTURE.md`, `docs/hitl/INTEGRATION.md`, or the structured deliverables in the final report.
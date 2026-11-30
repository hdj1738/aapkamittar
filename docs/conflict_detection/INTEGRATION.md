# Integration Contracts — Conflict Detection & HITL / Run Replay

This document describes how the File Conflict Detection & Integration Gate
Engine integrates with the HITL approval control plane and the Run Replay
observability system. Neither integration is wired by default; both are
documented contracts for when the branches are merged.

---

## 1. HITL Integration

The conflict detection engine can request HITL approval for HIGH or CRITICAL
conflicts before allowing integration. It does **not** duplicate the HITL
approval engine and does **not** import HITL implementation code directly.

### Integration point

Gate evaluation accepts optional HITL parameters:

```python
gate_engine.evaluate(
    branch=...,
    agent_id=...,
    base_commit=...,
    change_report=...,
    conflict_result=...,
    htil_approval_ids=["APR-...", "APR-..."],   # HITL approval IDs
    htil_approval_satisfied=True,               # whether HITL approved
)
```

### How it works

1. The conflict engine detects a HIGH or CRITICAL conflict (e.g.,
   `protected_file_violation`, `direct_file_conflict` on a shared contract).
2. The integration gate returns `REQUIRES_HUMAN_APPROVAL` with the conflict
   IDs listed as `missing_approvals`.
3. The operator creates a HITL approval request via
   `orchestrator.hitl.service.ApprovalService.create_request(...)` with the
   conflict details as the `requested_action`.
4. A human approver approves/rejects via the HITL API, CLI, or dashboard.
5. The operator re-runs the gate evaluation with
   `htil_approval_ids=[approval_id]` and
   `htil_approval_satisfied=<decision was APPROVED>`.
6. If HITL approval is satisfied, the gate may proceed (subject to existing
   MCP governance still independently authorizing the operation).

### What the conflict engine does NOT do

- It does not call `ApprovalService` directly (no import coupling).
- It does not create HITL approvals itself.
- It does not bypass MCP governance — HITL approval is only one input; the
  existing manifest/interceptor still independently authorizes every operation.

### HITL event contract for conflicts

When the operator creates a HITL approval for a conflict, the approval's
`requested_action` should include:

```json
{
  "action": "conflict.resolve",
  "category": "conflict",
  "target": "<conflict-id>",
  "conflict_id": "CONFLICT-...",
  "conflict_category": "protected_file_violation",
  "severity": "CRITICAL",
  "involved_agents": ["alice", "bob"],
  "involved_branches": ["feature/alice", "feature/bob"],
  "affected_files": ["AGENTS.md"],
  "description": "..."
}
```

---

## 2. Run Replay Integration

Conflict detection events can be recorded in the existing Run Replay
observability system without modifying EventLog or the events table.

### Event contract

Events use the same pattern as HITL's `StoreEventEmitter` — they call the
existing public `Store.record_event(run_id, level, event_type, message, role,
task_id, data)` method without changing the schema.

### Event names

| Event | When |
|---|---|
| `conflict.scan.started` | A conflict scan begins |
| `conflict.detected` | A conflict is detected |
| `conflict.resolved` | A conflict is resolved |
| `conflict.waived` | A conflict is waived with human approval |
| `integration.gate.evaluated` | An integration gate is evaluated |
| `integration.readiness.computed` | Final readiness decision computed |
| `ownership.registered` | File ownership is registered |
| "ownership.violation" | An ownership violation is detected |

### Event payload

```json
{
  "contract_version": "1.0",
  "event_type": "conflict.detected",
  "conflict_id": "CONFLICT-...",
  "category": "protected_file_violation",
  "severity": "CRITICAL",
  "agents": ["alice"],
  "branches": ["feature/alice"],
  "files": ["AGENTS.md"],
  "explanation": "...",
  "recommended_resolution": "...",
  "timestamp": "2026-11-29T..."
}
```

### Integration point

```python
from orchestrator.conflict_detection.events import ConflictEventEmitter
# or define your own emitter that calls store.record_event(...)
emitter = ConflictEventEmitter(store=orchestrator_store)
```

The `ConflictEventEmitter` is a proposed class — implementers define it in
their integration layer. The conflict detection module itself does not emit
Run Replay events by default.

---

## 3. What is NOT modified

| File/Directory | Status |
|---|---|
| `orchestrator/store.py` | Unmodified |
| `orchestrator/observability.py` | Unmodified |
| `orchestrator/cli.py` | Unmodified |
| `orchestrator/supervisor.py` | Unmodified |
| `orchestrator/runtime.py` | Unmodified |
| `mcp_governance/` | Unmodified |
| `orchestrator/hitl/` | Unmodified |
| `src/types/` | Unmodified |
| `.clinerules/` | Unmodified |
| `AGENTS.md` | Unmodified |

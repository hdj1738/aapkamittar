# Event contract (proposed, additive)

The seven events requested, plus three documented extensions. `event_type` is uppercase. `contract_version="1.0"`.

## Events

| Event | When |
|---|---|
| `APPROVAL_REQUESTED` | A pending request is created. |
| `APPROVAL_APPROVED` | `PENDING → APPROVED`. |
| `APPROVAL_REJECTED` | `PENDING → REJECTED`. |
| `APPROVAL_EXPIRED` | `PENDING → EXPIRED`. |
| `APPROVAL_CANCELLED` | `PENDING → CANCELLED`. |
| `EXECUTION_PAUSED` | Orchestrator adapter paused at a safe checkpoint. |
| `EXECUTION_RESUMED` | Orchestrator adapter resumed after a valid approval. |
| `APPROVAL_CHANGES_REQUESTED` *(ext)* | Approver asked the requester for clarification; still pending. |
| `EXECUTION_RESUME_FAILED` *(ext)* | Orchestrator refused/failed resume; nothing was executed. |
| `EXECUTION_ABORTED` *(ext)* | Rejected/cancelled/expired/timeout; workflow aborted without executing. |

## Payload

```json
{
  "contract_version": "1.0",
  "event_type": "APPROVAL_APPROVED",
  "approval_id": "APR-...",
  "run_id": "TASK-...",
  "task_id": "T1" | null,
  "status": "PENDING|APPROVED|REJECTED|CANCELLED|EXPIRED",
  "actor": "alice" | null,
  "occurred_at": "ISO-8601 UTC",
  "data": {}
}
```

`EVENT_PAYLOAD_SCHEMA` in `orchestrator.hitl.events` mirrors this.

## Emitter

```python
class EventEmitter(Protocol):
    def emit(self, event: ApprovalEvent) -> None: ...
```
- `NullEventEmitter` (default; no-op; events are already in `hitl_audit`).
- `CallbackEventEmitter` (tests/custom).
- `CompositeEventEmitter`.
- `StoreEventEmitter(store)` — **optional** bridge calling existing `Store.record_event(run_id, level, event_type.lower(), msg, role="orchestrator", task_id=..., data=payload)`. Does not change Phase 1 schema. Event name lowercased for existing dashboard labels; uppercase contract name in `data.event_type`.
- A throwing emitter never rolls back a durable decision.

## Phase 1 compatibility

Not wired by default. The Phase 1 `events` table and replay are untouched. On merge, pass `emitter=CompositeEventEmitter([StoreEventEmitter(orchestrator.store), ...])`. See `INTEGRATION.md`.

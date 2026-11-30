# Approval state machine

## States

| State | Meaning | Terminal |
|---|---|---|
| `PENDING` | Created; awaiting a human decision; no decision recorded | no |
| `APPROVED` | A human approver authorized; a `hitl_decisions` row exists | yes |
| `REJECTED` | A human rejected; nothing may execute | yes |
| `CANCELLED` | Withdrawn by the requester/approver; nothing may execute | yes |
| `EXPIRED` | `expires_at` passed before a decision; cannot be approved later | yes |

## Legal transitions

```
                         ┌──────────────┐
                         │   PENDING    │
                         └──────┬───────┘
            ┌───────────────┬───┼────────────────┐──────────────┐
            ▼               ▼   ▼                ▼              ▼
      APPROVED          REJECTED            CANCELLED         EXPIRED
        (term)             (term)              (term)            (term)
```

- `PENDING → APPROVED` — `approve`, requires authorized approver, not expired.
- `PENDING → REJECTED` — `reject`, requires authorized approver.
- `PENDING → CANCELLED` — `cancel`, requester or approver/orchestrator.
- `PENDING → EXPIRED` — `expire_due`/automatic; `expires_at ≤ now`. Or a late decision is rejected with `Expired` and the request is durably marked `EXPIRED`.
- No transitions out of terminal states. A repeated identical decision is an **idempotent no-op** returning `idempotent=true`; a conflicting decision raises `Conflict`. "Invalid transitions are rejected."

## Additional rules

1. **Only pending requests receive a decision.**
2. **Expired requests cannot be approved** (nor rejected/cancelled; only `EXPIRED` itself is idempotent). Expired *approvals* also can no longer authorize execution (`authorize_execution` checks `expires_at`).
3. **Repeated decisions are handled safely** — never silently overwritten. `hitl_decisions` has `UNIQUE(approval_id)`.
4. **Original context is retained** — `requested_action`, `context`, `metadata`, `policy_key`, `risk_level`, `run_id`, `task_id`, `requesting_agent`, `approval_type`, `created_at`, `expires_at` are immutable after insertion; only `status`, `updated_at` and the append-only `hitl_audit` change.
5. **Decision records are append-only.** `approval_decisions`/`hitl_decisions` is never updated; `hitl_audit` is never deleted.
6. **Self-approval is forbidden** (`principal.actor == requesting_agent`).
7. **`request_changes` / clarification does not change state**; it appends an `APPROVAL_CHANGES_REQUESTED` audit entry while `PENDING`.
8. **A decision that cannot be audited does not become usable** (audit insert in same transaction; rollback on failure).
9. **Governance still independently authorizes execution** after `APPROVED`.

## Concurrency

- Single `sqlite3` connection guarded by `threading.RLock`.
- `BEGIN IMMEDIATE` for decision transactions.
- `UPDATE ... WHERE approval_id=? AND status='PENDING'`; `rowcount==1` required.
- `UNIQUE` decision id + `UNIQUE approval_id` in `hitl_decisions`; `IntegrityError` → return durable winner or `Conflict`.
- `busy_timeout=30000`, WAL, `foreign_keys=ON`.
- Two concurrent decisions: exactly one wins; see `tests/test_hitl_store.py::test_concurrent_decisions_produce_one_winner`.

## Idempotency

- Same decision, same/any authorized actor, after terminal → `idempotent=true`, no duplicate row, no duplicate event.
- `dedupe_key` (stable hash of run/task/agent/type/action/target) prevents duplicate *pending* requests; returns existing pending unless `dedupe=false`.
- `expire_due` is idempotent.

## Python API

`orchestrator.hitl.models.can_transition`, `require_transition`, `ApprovalStatus`, `DecisionKind`, `APPROVAL_TRANSITIONS`, `TERMINAL_STATUSES`.

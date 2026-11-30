# HITL Approval Control Plane (Phase 5)

A self-contained Human-in-the-Loop subsystem for AapkaMittar. It can be built,
tested and reviewed independently of Phase 1 (Observability / Run Replay) and
is designed to plug into the native orchestrator through a small adapter,
without changing its execution architecture.

## What it does

- **Approval requests** with full original context, unique id, risk level and expiry.
- **Approval queues** with pagination, filtering by status/run/agent, and read-only inspection.
- **Approval decisions**: approve, reject, cancel, plus request-changes/clarification.
- **State machine**: `PENDING → APPROVED | REJECTED | CANCELLED | EXPIRED` (see `STATE_MACHINE.md`).
- **Escalation policies**: deterministic default-deny for configured approval-required operations (see `ORCHESTRATOR_HITL.md` §4); no LLM is used to validate approvals.
- **Human intervention**: pause execution, inspect, approve, reject, request changes, cancel, resume — through an `OrchestratorControlAdapter`, never arbitrary process termination or unsafe resume (see `adapter.py`).
- **Pause/resume adapter**: `ApprovalGate` + `OrchestratorControlAdapter`, with a standalone `RecordingAdapter`/`CallbackAdapter`.
- **Event contract**: `APPROVAL_REQUESTED`, `APPROVAL_APPROVED`, `APPROVAL_REJECTED`, `APPROVAL_EXPIRED`, `APPROVAL_CANCELLED`, `EXECUTION_PAUSED`, `EXECUTION_RESUMED` (+ documented extensions). No Phase 1 event implementation is modified (see `EVENTS.md`).
- **Persistent approval history**: append-only audit; durable pending state; recovery after restart; transaction-safe; concurrency-safe (see `PERSISTENCE.md`).
- **Authorization**: every operation requires a verified principal; decision endpoints require an approver token and an actor id; self-approval is forbidden; approver allowlist supported; **approval never grants filesystem/shell/tool permission**.
- **CLI**: `python -m orchestrator.hitl …` or `tools/orchestrator-approvals …` (see `CLI.md`).
- **Dashboard**: standalone feature module at `frontend/src/features/approvals/`, real API data, dark-first responsive (see `DASHBOARD.md`).
- **HTTP API**: `orchestrator.hitl.api`, stdlib `http.server`, token auth, pagination, no arbitrary execution (see `API.md`).
- **Migration artifact**: `orchestrator/hitl/migrations/001_approvals.sql`, namespaced `hitl_*` tables, no changes to shared tables or the central migration registry.

## Layout

```
orchestrator/hitl/
  models.py          contracts, validation, state machine, error taxonomy
  store.py           durable SQLite persistence (namespaced hitl_* tables)
  policies.py        escalation policies + execution authorization
  service.py         ApprovalService: lifecycle, authz, idempotency, expiry
  events.py          proposed event contract + optional emitters
  adapter.py         OrchestratorControlAdapter, ApprovalGate, standalone impls
  api.py             HTTP approval queue API
  cli.py             standalone CLI
  __main__.py        `python -m orchestrator.hitl`
  migrations/001_approvals.sql
frontend/src/features/approvals/
  index.html  approvals.css  approvals.mjs  api.mjs  logic.mjs  render.mjs  logic.test.mjs
tests/
  test_hitl_*.py
docs/hitl/
  README.md  OWNERSHIP.md  ARCHITECTURE.md  STATE_MACHINE.md
  API.md  EVENTS.md  PERSISTENCE.md  CLI.md  DASHBOARD.md
  SECURITY.md  INTEGRATION.md  TEST_RESULTS.md
```

## Run the tests

```bash
python3 -m unittest discover -s tests          # full suite, incl. HITL
python3 -m unittest discover -s tests -p "test_hitl_*.py" -v
node --test frontend/src/features/approvals/
```

## Run the CLI

```bash
export HITL_DB_PATH="$PWD/.orchestrator/approvals.db"
export HITL_APPROVERS="alice"                 # optional allowlist

python3 -m orchestrator.hitl pending
python3 -m orchestrator.hitl show APR-...
python3 -m orchestrator.hitl approve APR-... --actor alice
python3 -m orchestrator.hitl reject  APR-... --actor alice --reason "not needed"
python3 -m orchestrator.hitl cancel  APR-... --actor alice
python3 -m orchestrator.hitl history
python3 -m orchestrator.hitl request-changes APR-... --actor alice --message "which file?"
python3 -m orchestrator.hitl policy-check --action file.modify --target src/types/index.ts --category file
python3 -m orchestrator.hitl authorize --approval-id APR-... --action file.modify --target src/types/index.ts --category file
```

## Run the API + dashboard

```bash
export HITL_DB_PATH="$PWD/.orchestrator/approvals.db"
export HITL_APPROVER_TOKEN="$(python3 -c 'import secrets;print(secrets.token_urlsafe(24))')"
export HITL_REQUESTER_TOKEN="$(python3 -c 'import secrets;print(secrets.token_urlsafe(24))')"
export HITL_APPROVERS="alice"

python3 -m orchestrator.hitl serve --host 127.0.0.1 --port 8787
# dashboard: http://127.0.0.1:8787/approvals
```

See `INTEGRATION.md` for exact merge instructions for the main AapkaMittar
branch, the orchestrator adapter contract, event wiring and the optional CLI
registration patch. **No Phase 1-owned file is modified.**

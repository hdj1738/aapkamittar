# Persistence

## Engine

SQLite (stdlib `sqlite3`), matching `orchestrator.store`. WAL, `busy_timeout=30000`, `foreign_keys=ON`, `PRAGMA journal_mode=WAL`. Single connection + `RLock`. `isolation_level=None`, explicit `BEGIN IMMEDIATE`/`COMMIT`/`ROLLBACK`. **No LLM.** No external dependency.

## Database location

- Default `ApprovalStore.default_db_path()`:
  - `$HITL_DB_PATH` (file, or dir → `approvals.db`), else
  - `$ORCHESTRATOR_STATE_DIR/approvals.db`, else
  - `<cwd>/.orchestrator/approvals.db`.
- **Dedicated file** `approvals.db` by default. Can point at `.orchestrator/state.db` because every table is prefixed `hitl_`; no shared Phase 1 table is read/written.

## Schema (`orchestrator/hitl/migrations/001_approvals.sql`, `SCHEMA_VERSION="1"`)

```sql
hitl_meta(key PK, value)
hitl_approvals(
  approval_id TEXT PK, run_id TEXT NOT NULL, task_id TEXT NULL,
  requesting_agent TEXT NOT NULL, approval_type TEXT NOT NULL,
  description TEXT NOT NULL, requested_action_json TEXT NOT NULL,
  risk_level TEXT NOT NULL, status TEXT NOT NULL,        -- PENDING|APPROVED|REJECTED|CANCELLED|EXPIRED
  created_at TEXT NOT NULL, expires_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  policy_key TEXT NULL, context_json TEXT NOT NULL DEFAULT '{}',
  metadata_json TEXT NOT NULL DEFAULT '{}', dedupe_key TEXT NULL
)
hitl_decisions(
  decision_id TEXT PK, approval_id TEXT NOT NULL UNIQUE, decision TEXT NOT NULL,  -- APPROVED|REJECTED|CANCELLED|EXPIRED
  actor TEXT NOT NULL, actor_role TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
  decided_at TEXT NOT NULL, metadata_json TEXT NOT NULL DEFAULT '{}',
  FK approval_id → hitl_approvals(approval_id)
)
hitl_audit(id INTEGER PK AUTOINCREMENT, approval_id TEXT NOT NULL, ts TEXT NOT NULL,
           event TEXT NOT NULL, actor TEXT NULL, message TEXT NOT NULL, data_json TEXT NULL, FK...)
hitl_pauses(pause_id TEXT PK, approval_id TEXT NOT NULL, run_id TEXT NOT NULL, task_id TEXT NULL,
            state TEXT NOT NULL, created_at, updated_at, metadata_json, FK...)   -- PAUSED|RESUMED|RESUME_FAILED|ABORTED|PAUSE_FAILED
```

Indexes: `(status,created_at)`, `(run_id,created_at)`, `(status,expires_at)`, `(dedupe_key,status)`, `hitl_decisions(decision,decided_at)`, `hitl_audit(approval_id,id)`, `hitl_pauses(approval_id,created_at)`, `hitl_pauses(state,updated_at)`. Pending-request queries use `idx_hitl_approvals_status_created` + `idx_hitl_approvals_expiry`.

## Guarantees

- One row per `approval_id`; created once; original context immutable.
- `hitl_decisions` append-only, one final decision per approval; repeated identical decision → idempotent; conflicting → `Conflict`. Not silently overwritten.
- `hitl_audit` append-only; every transition + decision + clarification + execution pause/resume + rejected decision writes a row **in the same transaction**.
- Expiry deterministic & durable; `expire_due` re-applied safely; late decision → `Expired` + durable `EXPIRED`.
- **Transaction safety:** decision = conditional update + insert + audit in one `BEGIN IMMEDIATE`; any failure rolls back (see `test_failed_decision_write_rolls_back`).
- **Concurrency:** `UNIQUE`, `rowcount==1`, `BEGIN IMMEDIATE`, `busy_timeout`; one winner (see `test_concurrent_decisions_produce_one_winner`).
- **Recovery after restart / interruption:** file-backed; `hitl_pauses` recorded; no in-memory-only state; `wait_for_decision` re-reads durable state; no unsafe resume. See `test_decision_history_survives_a_restart`.
- **No silent deletion** of history; nothing is `DELETE`d.

## Migration

Apply `migrations/001_approvals.sql`. Idempotent (`CREATE ... IF NOT EXISTS`, `INSERT OR REPLACE hitl_meta`). Not added to any shared/central registry. `ApprovalStore` also applies it on open. To integrate with the main DB: `sqlite3 .orchestrator/state.db < orchestrator/hitl/migrations/001_approvals.sql` **or** `python3 -m orchestrator.hitl --db .orchestrator/state.db ...`. No Phase 1 table is touched.

## Schema versioning

`hitl_meta['schema_version']='1'`; `ApprovalStore.schema_version()`.

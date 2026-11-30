-- HITL approval control plane, migration 001.
--
-- Integration guidance:
--   * Apply this file to a dedicated approvals.db, or
--   * apply it to the main state.db as-is. Every table is namespaced with
--     `hitl_` and no existing Phase 1 table is read, altered or dropped.
--
-- The migration is idempotent (CREATE ... IF NOT EXISTS).

CREATE TABLE IF NOT EXISTS hitl_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hitl_approvals (
    approval_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    task_id TEXT,
    requesting_agent TEXT NOT NULL,
    approval_type TEXT NOT NULL,
    description TEXT NOT NULL,
    requested_action_json TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    policy_key TEXT,
    context_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    dedupe_key TEXT
);

CREATE INDEX IF NOT EXISTS idx_hitl_approvals_status_created
    ON hitl_approvals(status, created_at);
CREATE INDEX IF NOT EXISTS idx_hitl_approvals_run
    ON hitl_approvals(run_id, created_at);
CREATE INDEX IF NOT EXISTS idx_hitl_approvals_expiry
    ON hitl_approvals(status, expires_at);
CREATE INDEX IF NOT EXISTS idx_hitl_approvals_dedupe
    ON hitl_approvals(dedupe_key, status);

CREATE TABLE IF NOT EXISTS hitl_decisions (
    decision_id TEXT PRIMARY KEY,
    approval_id TEXT NOT NULL UNIQUE,
    decision TEXT NOT NULL,
    actor TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    decided_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (approval_id) REFERENCES hitl_approvals(approval_id)
);

CREATE INDEX IF NOT EXISTS idx_hitl_decisions_decision
    ON hitl_decisions(decision, decided_at);

CREATE TABLE IF NOT EXISTS hitl_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    approval_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    event TEXT NOT NULL,
    actor TEXT,
    message TEXT NOT NULL,
    data_json TEXT,
    FOREIGN KEY (approval_id) REFERENCES hitl_approvals(approval_id)
);

CREATE INDEX IF NOT EXISTS idx_hitl_audit_approval
    ON hitl_audit(approval_id, id);

CREATE TABLE IF NOT EXISTS hitl_pauses (
    pause_id TEXT PRIMARY KEY,
    approval_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    task_id TEXT,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (approval_id) REFERENCES hitl_approvals(approval_id)
);

CREATE INDEX IF NOT EXISTS idx_hitl_pauses_approval
    ON hitl_pauses(approval_id, created_at);
CREATE INDEX IF NOT EXISTS idx_hitl_pauses_state
    ON hitl_pauses(state, updated_at);

INSERT OR REPLACE INTO hitl_meta(key, value) VALUES ('schema_version', '1');

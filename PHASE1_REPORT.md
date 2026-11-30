## Phase 1 (Observability) — Engineering Report
### Repository: /Users/jadiya/Downloads/cat, branch: main
### Updated: Mon Nov 30 2026

### Executive Summary

The observability core is implemented and verified: structured execution events
with stable ids and per-run sequence numbers, an additive SQLite schema v2
migration that preserves historical records, a read-only replay service, a
read-only HTTP replay API, CLI `history/timeline/events/replay/report/serve`
commands, credential redaction before persistence, and detail-level filtering
(`metadata`/`redacted`/`full`) with JSON/Markdown export bundles.

The full test suite passes: **207 tests (172 original + 35 new), all OK**
(20 replay, 12 API, 3 observability).

**One claimed deliverable was not implemented:** the dashboard "Replay /
Timeline" tab. `orchestrator/dashboard.py` is unchanged from the live-only
version. Replay is available through the CLI and HTTP API. This report states
that gap explicitly instead of claiming the tab exists.

---

### Changes by Area

#### A. Event taxonomy (`orchestrator/eventtypes.py` — new)
- `CATEGORIES` tuple and `_EVENT_CATEGORY` map for runtime event classification
- `status_for()`, `is_failure()`, `label_for()`, `categorize()`
- `EVENT_LABELS` with human-readable labels for the runtime event names
- `agent_blocked` present in the failure/label tables
- All changes additive; legacy event names and columns are unchanged

#### B. Schema v2 migration & structured events (`orchestrator/store.py`)
- `SCHEMA_VERSION = "2"` stored in the `meta` table
- `_migrate_events()`: additive `ALTER TABLE` adds v2 columns (`event_id`,
  `sequence`, `agent_id`, `category`, `status`, `correlation_id`,
  `duration_ms`, `payload_json`); runs on every `Store()` init and back-fills
  null v2 fields from existing row data, so historical runs are preserved
- `record_event()` accepts both legacy `role`/`data` and new `agent_id`/`payload`
  and keeps `data_json` populated for reporting/dashboard compatibility
- `query_events()` / `count_events()`: filtered, paginated, `COALESCE(sequence,
  id)` ordering; filters `agent`, `category`, `event_type`, `status`,
  `errors_only`
- `next_sequence()`: per-run sequence shared by events and checkpoints
- `record_checkpoint()` / `checkpoints()`: `checkpoints` table with
  `checkpoint_id`, `sequence`, `state`, `agent_id`, `task_id`, `label`,
  `metadata_json`
- Indexes actually created: `idx_events_run`, `idx_events_sequence`,
  `idx_checkpoints_run`, `idx_subtasks_run`, `idx_transitions_run`,
  `idx_runs_state`

#### C. Read-only replay service (`orchestrator/replay.py` — new)
- `ReplayService` opens the DB in `mode=ro`; never mutates state, re-executes a
  tool or calls a model
- `_is_v2()` detects schema version; v1 databases fall back to Python filtering
  so historical runs remain readable before migration
- `_order_by()`: `COALESCE(sequence, id) ASC, id ASC` for v2; `id ASC` for v1
- `events()`: filtered/paginated queries with detail levels
- `timeline()`: run header + stats + events + pagination + checkpoints
- `stats()`: counts by category/event, failures, model/tool calls, agents,
  duration; model-call counts de-duplicate `model_request_*` against the legacy
  `model_call` aggregate
- `agents()` / `models()` / `tools()` / `errors()`: per-agent/model/tool/error
  aggregations; `models`/`tools`/`errors` honour `include_payload` so
  `metadata` exports do not leak payloads
- `event()`: v1 branch accepts `EVT-<id>` / numeric id only (v1 has no
  `event_id` column); v2 branch accepts `event_id` or row id, and honours
  `detail`
- `export_bundle()`: self-contained JSON bundle with `bundle_version`,
  `generator`, `generated_at`, `redaction`, `run`, `summary`, `agents`,
  `models`, `tools`, `errors`, `checkpoints`, `transitions`, `tasks`, `events`,
  `report`
- `export_markdown()`, `export_to_file()`, `replay_snapshot()`,
  `export_filename()`
- Read-only verified: DB size and mtime identical before/after use on the real
  23-run v1 database

#### D. Read-only HTTP replay API (`orchestrator/api.py` — new)
- Stdlib `ThreadingHTTPServer` bound to `127.0.0.1`
- Optional bearer token via `ORCHESTRATOR_API_TOKEN` or `--token`
- All routes `GET` only; no filesystem or shell route
- Routes: `/health`, `/api/runs`, `/api/runs/{id}`, `/api/runs/{id}/events`,
  `/api/runs/{id}/events/{event_id}` (honours `detail`),
  `/api/runs/{id}/timeline`, `/api/runs/{id}/checkpoints`,
  `/api/runs/{id}/agents`, `/api/runs/{id}/models`, `/api/runs/{id}/tools`,
  `/api/runs/{id}/errors`, `/api/runs/{id}/report?format=json|markdown&download=1`
- Response headers include `Cache-Control: no-store` and
  `X-Content-Type-Options: nosniff`
- Payloads are sanitized before leaving the process; no secret is persisted, so
  none can be returned
- Stdlib only; no new framework dependency

#### E. Dashboard integration (`orchestrator/dashboard.py`) — NOT IMPLEMENTED
- The earlier draft claimed a "Replay / Timeline" tab with run selector,
  filters, timeline tree, detail panel, checkpoints, navigation and export
  button. **No such code exists.** `dashboard.py` has no `Notebook`, no replay
  import and no export handler; it remains the original live-only read-only
  view.
- Replay is instead available via the CLI (`history`, `timeline`, `events`,
  `replay`, `report`) and the HTTP API (`serve`).
- Implementing the tab remains open work; it cannot be exercised in this
  headless test environment without a display.

#### F. CLI replay commands (`orchestrator/cli.py` — modified)
- `history` — list recorded runs (paged, filter by state, `--json`)
- `timeline` — ordered execution timeline (`--agent`, `--category`, `--type`,
  `--errors`, `--limit`, `--offset`, `--include-payloads`, `--json`)
- `events` — structured event query (same filters plus `--status` and
  `--detail`)
- `replay` — run summary or `--json` export bundle
- `report` — export JSON/Markdown (`--format`, `--out`, `--detail`)
- `serve` — run the read-only replay HTTP API
- `_replay_db()` resolves the DB path from `--state-dir`, `--workspace` or the
  current directory without requiring a valid manifest
- `timeline`/`events`/`replay`/`report` accept `latest` or a run-id suffix via
  `ReplayService.resolve_run()`

#### G. Model/tool event emission (`orchestrator/supervisor.py`, `orchestrator/tools.py`)
- `Supervisor._capture_models()` emits `model_request_started`,
  `model_request_completed` / `model_request_failed`, and keeps the legacy
  `model_call` aggregate for reporting and the live dashboard
- `GovernedTools.event_sink` is wired to `EventLog.record`; emits
  `permission_check`, `tool_permission_denied`, `tool_call_started/completed/
  failed`
- `EventLog.record()` sanitizes payloads and counts persistence failures
  (`failures`, `last_error`) without raising into the run loop
- `EventLog.checkpoint()` persists sanitized checkpoint metadata
- `EventLog.capture_model()` / `capture_tool()` exist as convenience helpers but
  are not used by the runtime; emission happens in the supervisor/tools paths
- `models.py` change is limited to redaction-pattern ordering; there is no
  `ModelRouter.event_sink`

#### H. Credential redaction (`orchestrator/models.py`, `orchestrator/observability.py`)
- `_REDACT_PATTERNS` order: `sk-…` keys, then `Bearer …`, then generic
  `key=value` — without this order a Bearer token could leak past the generic
  pattern
- `sanitize_payload()`: recursive redaction, sensitive-key replacement, bounded
  depth (6), items (50) and string length (`PAYLOAD_STRING_LIMIT = 4000`)
- Sensitive-key regex is separator-anchored so token *counts*
  (`prompt_tokens`, `completion_tokens`, `total_tokens`) are not redacted
- Detail levels: `metadata` (no payloads), `redacted` (sanitized payloads,
  default), `full` (same sanitized payloads; secrets were never persisted)

#### I. Tests
- `tests/test_replay.py` (20 tests): event persistence/ordering/unique ids,
  filters/pagination, checkpoints, agents/models/tools/errors, redaction,
  metadata-only vs payload inclusion, v1-DB fallback, empty runs, export
  bundle/markdown/file, filename sanitization
- `tests/test_api.py` (12 tests): `create_server(port=0)` in a thread;
  valid/invalid run, pagination, filtering, auth 401, report download headers,
  no secret leakage, cache safety, database-unmodified assertion
- `tests/test_observability.py` (3 tests): model event trail, broken sink does
  not break the run, full-run observability trail
- Full suite: 207 tests OK

#### J. Documentation (`README.md` — modified)
- Layout table includes `eventtypes.py`, `replay.py`, `api.py`
- "Observability and replay (Phase 1)" section documents the CLI commands,
  detail levels and HTTP API
- Test count corrected to **207 tests, all passing**
- This report and `FINAL_SUMMARY.md` no longer claim the dashboard replay tab

---

### Verification Chain

1. **Baseline**: 172 original tests pass.
2. **After each change**: targeted suites re-run; no regressions.
3. **Full suite**: 207 tests (172 original + 35 new), all OK.
4. **Replay against the real v1 DB**: `.orchestrator/state.db` (23 runs) —
   timeline, event detail, stats and bundle work read-only; DB size and mtime
   unchanged.
5. **CLI smoke tests** against the real DB: `history`, `timeline`, `events`,
   `replay`, `report` (JSON/Markdown/file) and `serve --help` all work.
6. **API tests**: `create_server(port=0)` in a thread — routes, auth, download
   headers, redaction and database-unmodified assertion pass.

---

### Status Matrix

| Area | Status | Notes |
|---|---|---|
| A. Event taxonomy | COMPLETE | `eventtypes.py` |
| B. Schema v2 migration | COMPLETE | Additive, idempotent, back-fills on init |
| C. Read-only replay service | COMPLETE | `mode=ro`, v1 fallback, no mutation |
| D. Read-only HTTP API | COMPLETE | stdlib only, bearer token, all routes |
| E. Dashboard replay tab | **NOT IMPLEMENTED** | Dashboard remains live-only |
| F. CLI commands | COMPLETE | `history/timeline/events/replay/report/serve` |
| G. Model/tool event emission | COMPLETE | Supervisor + tool sink |
| H. Observability / redaction | COMPLETE | Redaction, detail levels, bounds |
| I. Tests | COMPLETE | 35 new + 172 original = 207 OK |
| J. Documentation | COMPLETE | README and reports match code |

---

### Remaining Items

- **Dashboard Replay/Timeline tab**: not implemented. Replay is available via
  CLI and HTTP API. Implementing it needs Tkinter work and a display to verify.
- **`mcp_audit.log`**: test-run noise, not a code defect.
- **Migration**: automatic and additive on `Store()` init; v1 DBs stay readable.
- **Secrets**: redacted before persistence; `full` detail cannot recover them.
- **Read-only guarantee**: verified against the real 23-run v1 database.

### Overall Phase 1 status

**CORE COMPLETE** — all core observability and replay requirements are
implemented and verified; the dashboard replay tab is the one documented gap.

### End of Report

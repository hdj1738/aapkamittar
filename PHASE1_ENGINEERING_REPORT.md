# Phase 1 Observability — Engineering Report

**Overall verdict (current): CORE COMPLETE — VERIFIED.**
Full suite: **207 tests, all passing**. One claimed deliverable — the dashboard
"Replay / Timeline" tab — was never implemented and is documented as a gap.

> **Post-fix addendum (Mon Nov 30 2026).** This report supersedes the earlier
> "PARTIALLY COMPLETE / 168 pass + 2 fail + 27 errors" draft. Every blocker in
> that draft has been resolved:
>
> - The two `test_observability` failures were caused by the test's nested mock
>   handler using `re` without importing it. Adding `import re` fixed them; the
>   runs were never actually failing.
> - Schema v2 migration is now automatic and additive on `Store()` init, with a
>   back-fill for historical rows.
> - `ReplayService.event()` now branches on schema version and works on the real
>   v1 database (23 runs), read-only.
> - `metadata` exports no longer leak payloads (`errors`/`models`/`tools` honour
>   `include_payload`).
> - The CLI replay commands exist and are smoke-tested against the real DB.
> - Current result: `Ran 207 tests ... OK` (172 original + 35 new).
>
> The only remaining gap is the dashboard replay tab (see below).

---

## Summary of Changes

### Created

1. **`orchestrator/eventtypes.py`** — event taxonomy:
   `CATEGORIES` (lifecycle, model, tool, governance, other), `categorize()`,
   `status_for()`, `is_failure()`, `label_for()`, `EVENT_LABELS`. Additive; it
   classifies the existing lowercase snake_case names instead of renaming them.

2. **`orchestrator/replay.py`** — read-only `ReplayService`:
   - `connect_readonly()` opens SQLite in `mode=ro`
   - `runs`, `run`, `events`, `timeline`, `checkpoints`, `stats`, `agents`,
     `models`, `tools`, `errors`, `event`
   - `export_bundle()`, `export_markdown()`, `export_to_file()`,
     `replay_snapshot()`, `export_filename()`
   - v1/v2 branching via `_is_v2()`; `COALESCE(sequence, id)` ordering for v2
   - model-call de-duplication so `model_request_*` and the legacy `model_call`
     aggregate are not double-counted

3. **`orchestrator/api.py`** — read-only HTTP replay API:
   - stdlib `ThreadingHTTPServer`, bound to `127.0.0.1`
   - optional bearer token (`ORCHESTRATOR_API_TOKEN` or `--token`)
   - routes under `/api/runs/...` for runs, events, timeline, checkpoints,
     agents, models, tools, errors and report download
   - all `GET`, read-only, no filesystem or shell route
   - sanitized payloads; no secret is persisted, so none can be returned

4. **`tests/test_replay.py`** (20 tests), **`tests/test_api.py`** (12 tests),
   **`tests/test_observability.py`** (3 tests).

### Modified

- **`orchestrator/store.py`** — `SCHEMA_VERSION = "2"`; additive
  `_migrate_events()` with back-fill; structured `record_event()`, `events()`,
  `query_events()`, `count_events()`, `checkpoints()`, `next_sequence()`;
  `record_checkpoint()` with metadata. Indexes actually created:
  `idx_events_run`, `idx_events_sequence`, `idx_checkpoints_run`,
  `idx_subtasks_run`, `idx_transitions_run`, `idx_runs_state`.
- **`orchestrator/observability.py`** — `EventLog.record()` and `checkpoint()`
  with failure isolation (`failures`, `last_error`); `sanitize_payload()` with
  sensitive-key redaction and depth/item/string bounds; separator-anchored
  sensitive-key regex so token *counts* are not redacted.
- **`orchestrator/supervisor.py`** — `run_started`, `run_completed/failed/
  cancelled`, `agent_started/completed/failed/blocked`, structured model events
  plus the legacy `model_call` aggregate, and plan/task/run checkpoints; wires
  `tools.event_sink = log.record`.
- **`orchestrator/tools.py`** — `GovernedTools.event_sink`; emits
  `permission_check`, `tool_permission_denied`, `tool_call_started/completed/
  failed`.
- **`orchestrator/cli.py`** — `history`, `timeline`, `events`, `replay`,
  `report`, `serve`.
- **`orchestrator/models.py`** — redaction-pattern ordering only.
- **`README.md`** — Phase 1 replay docs; test count corrected to 207.

### Not modified

- **`orchestrator/dashboard.py`** — no Replay/Timeline tab. The earlier claim
  that it had one was false. The dashboard remains the live-only read-only view.

---

## Claim-by-Claim Verification

| # | Claim | Status | Evidence |
|---|-------|--------|----------|
| 1 | Event taxonomy in `eventtypes.py` | ✅ VERIFIED | `CATEGORIES`, `categorize`, `status_for`, `is_failure`, `label_for` |
| 2 | `_REDACT_PATTERNS` reordered | ✅ VERIFIED | `sk-…` → `Bearer …` → `key=value` |
| 3 | Additive schema v2 migration | ✅ VERIFIED | `SCHEMA_VERSION = "2"`, `_migrate_events()`, back-fill on init |
| 4 | Read-only replay service | ✅ VERIFIED | `mode=ro`; real v1 DB replayed; size/mtime unchanged |
| 5 | Read-only HTTP API | ✅ VERIFIED | `create_server`, bearer auth, all `GET`, 12 API tests |
| 6 | Test count | ✅ CORRECTED | 207 tests (172 original + 35 new), all OK |
| 7 | Model/tool event emission | ✅ VERIFIED | Supervisor `_capture_models`; `GovernedTools.event_sink` |
| 8 | Dashboard Replay/Timeline tab | ❌ NOT IMPLEMENTED | `dashboard.py` unchanged; no Notebook/replay code |
| 9 | CLI replay commands | ✅ VERIFIED | Commands exist; smoke-tested against real DB |
| 10 | Credential redaction | ✅ VERIFIED | Redaction before persistence; `metadata` exports carry no payloads |
| 11 | v1 DB compatibility | ✅ VERIFIED | v1 fallback in replay; additive migration preserves rows |
| 12 | Read-only guarantee | ✅ VERIFIED | DB size/mtime unchanged on the 23-run v1 DB |

---

## Test Results

| Suite | Tests | Result |
|---|---|---|
| Original suite | 172 | PASS |
| `tests/test_replay.py` | 20 | PASS |
| `tests/test_api.py` | 12 | PASS |
| `tests/test_observability.py` | 3 | PASS |
| **Full suite** | **207** | **OK** |

Command: `.venv/bin/python -m unittest discover -s tests -p "test_*.py"`.

The earlier "212 / 40 new / 168 pass + 2 fail + 27 errors" numbers were wrong.
The two observability failures were a missing `import re` in the test's nested
mock handler; the errors were import/schema issues fixed during remediation.

---

## Remaining Gap

### Dashboard Replay/Timeline tab — NOT IMPLEMENTED
**Severity:** Medium (feature gap, not a correctness defect)
**Impact:** Users cannot browse replay inside the Tkinter dashboard.
**Mitigation:** Replay is fully available via `python -m orchestrator history/
timeline/events/replay/report` and `serve` (HTTP API).
**Why not implemented here:** Tkinter UI code cannot be exercised in this
headless test environment, so shipping it would be unverified. Implementing and
verifying it needs a display.

---

## Final Recommendation

**Phase 1 core is complete and verified.** Mark the observability/replay core as
done. Track the dashboard replay tab as a separate, explicitly-scoped UI task
rather than claiming it as complete.

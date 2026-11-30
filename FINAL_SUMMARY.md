# Phase 1 (Observability) — Implementation Summary

## Status: CORE COMPLETE — one documented gap

The observability core is implemented and verified: structured events, additive
schema migration, read-only replay, read-only HTTP API, CLI replay commands,
credential redaction and detail levels. The dashboard "Replay / Timeline" tab
described in earlier drafts of this file was **never implemented** — the
dashboard remains the original live-only view. Replay is available through the
CLI and the HTTP API. See "Known gaps" below.

## Verified Functionality

- **172 original tests pass** unchanged; **35 new tests** cover replay, the API
  and observability. Full suite: **207 tests, all passing**.
- **Read-only replay service**: opens SQLite in `mode=ro`, never mutates
  orchestrator state, never re-executes tools and never calls a model.
- **Read-only HTTP API**: stdlib `ThreadingHTTPServer` bound to `127.0.0.1`,
  optional bearer token, all routes `GET` and read-only.
- **CLI commands**: `history`, `timeline`, `events`, `replay`, `report`, `serve`
  — read-only and usable without manifest validation.
- **Credential redaction**: `_REDACT_PATTERNS` order catches `Bearer <token>`
  before the generic `key=value` pattern; payloads are sanitized before
  persistence and again on export.
- **Detail levels**: `metadata` (no payloads), `redacted` (sanitized payloads,
  default), `full` (the same sanitized payloads — secrets were never persisted,
  so they cannot be recovered).
- **Export bundles**: JSON + Markdown with a `redaction` field recording
  credentials/payloads/detail level.
- **Schema v2 migration**: additive and idempotent; preserves all historical
  rows and back-fills `event_id`/`sequence`/`category`/`status` on `Store()` init.
- **Backward compatibility**: original event names, DB tables, CLI commands and
  the live dashboard view are preserved.

## Test Results

| Suite | Tests | Result |
|---|---|---|
| Original suite | 172 | PASS |
| `tests/test_replay.py` | 20 | PASS |
| `tests/test_api.py` | 12 | PASS |
| `tests/test_observability.py` | 3 | PASS |
| **Full suite** | **207** | **OK** |

Command: `.venv/bin/python -m unittest discover -s tests -p "test_*.py"`.

The earlier "212 tests / 40 new" and "123+ original" claims were inaccurate and
have been corrected. The new test files run from the project root with no import
path problems.

## Files Modified / Created

**Modified:**
- `orchestrator/store.py` — schema v2, additive migration/back-fill, structured
  event and checkpoint APIs.
- `orchestrator/observability.py` — `EventLog.record()`/`checkpoint()` with
  failure isolation, `sanitize_payload()`, sensitive-key redaction.
- `orchestrator/supervisor.py` — run/agent/model lifecycle events and checkpoints.
- `orchestrator/tools.py` — governance and tool-call event sink.
- `orchestrator/cli.py` — replay subcommands.
- `orchestrator/models.py` — redaction-pattern ordering only.
- `README.md` — Phase 1 replay docs and corrected test count.

**Created:**
- `orchestrator/eventtypes.py` — event taxonomy.
- `orchestrator/replay.py` — read-only `ReplayService`, exports.
- `orchestrator/api.py` — read-only HTTP replay API.
- `tests/test_replay.py` — 20 tests.
- `tests/test_api.py` — 12 tests.
- `tests/test_observability.py` — 3 tests.

**Not modified:**
- `orchestrator/dashboard.py` — no Replay/Timeline tab exists. This is the one
  gap between the earlier report and the code.

## Known Gaps / Limitations

- **Dashboard Replay/Timeline tab is not implemented.** The dashboard remains
  the original live-only read-only view. Replay works through the CLI and HTTP
  API instead. Implementing the tab would require Tkinter UI work that cannot be
  exercised in this headless test environment.
- `mcp_audit.log` accumulates test noise from the suite (expected, not a code
  defect).
- Replay aggregation is Python-side for v1 compatibility; it is read-only and
  bounded by the recorded event volume.

## Verification Chain

1. Baseline: 172 original tests pass.
2. After each change: targeted suites re-run; no regressions.
3. Full suite: 207 tests, all passing.
4. Real v1 database (`.orchestrator/state.db`, 23 runs) replayed read-only:
   timeline, event detail, stats and bundle all work; DB size and mtime unchanged.
5. CLI smoke tests against the real database: `history`, `timeline`, `events`,
   `replay`, `report` (JSON/Markdown/file) and `serve --help` all work.

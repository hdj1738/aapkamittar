# File Conflict Detection & Integration Gate Engine

A self-contained subsystem for AapkaMittar that detects file conflicts between
parallel AI-agent development branches, enforces integration gates, and produces
human-readable integration-readiness reports.

It lives alongside the HITL approval control plane (`orchestrator/hitl/`) and
integrates with it through adapter interfaces. It does **not** modify Phase 1
observability, Run Replay, the native orchestrator, MCP governance, or the HITL
implementation.

## What it does

- **File Ownership Registry:** Track which agent owns which files, branches,
  and worktrees. Detect overlapping ownership and unauthorized modifications.
- **Git-aware Change Detector:** Read-only inspection of Git state — modified,
  added, deleted, renamed and untracked files, branch differences, and
  overlapping line ranges.
- **Conflict Detection Engine:** Classify conflicts by category (direct file
  conflict, semantic conflict, shared contract conflict, ownership violation,
  protected-file violation) and severity (LOW, MEDIUM, HIGH, CRITICAL).
- **Integration Gate Engine:** Six configurable gates (git cleanliness, file
  ownership, conflict detection, protected-file safety, test evidence,
  integration readiness) with explainable decisions.
- **Integration Coordinator:** Discover agent branches, collect change reports,
  detect conflicts, run gates, produce readiness reports, and recommend
  integration order.
- **CLI:** `python -m orchestrator.conflict_detection` or
  `tools/orchestrator-conflicts` — isolated commands that don't modify the
  shared `orchestrator/cli.py`.

## Layout

```
orchestrator/conflict_detection/
  __init__.py        package exports
  __main__.py        python -m orchestrator.conflict_detection
  models.py          data models, taxonomy, validation
  registry.py        File Ownership Registry (Component A)
  store.py           SQLite persistence (conflict_* tables)
  detector.py        Git-aware Change Detector (Component B)
  engine.py          Conflict Detection Engine (Component C)
  gates.py           Integration Gate Engine (Component D)
  coordinator.py     Integration Coordinator (Component E)
  cli.py             standalone CLI (Component G)
tests/
  test_conflict_detection.py   33 tests
docs/conflict_detection/       documentation
tools/orchestrator-conflicts   CLI launcher
```

## Run the tests

```bash
# Full suite (includes HITL + conflict detection)
python3 -m unittest discover -s tests

# Conflict detection only
python3 -m unittest tests.test_conflict_detection -v
```

## Run the CLI

```bash
# Via python -m
python3 -m orchestrator.conflict_detection conflicts scan \
  --agent-branch alice:feature/alice:/tmp/wt/a \
  --agent-branch bob:feature/bob:/tmp/wt/b

python3 -m orchestrator.conflict_detection conflicts status
python3 -m orchestrator.conflict_detection conflicts ownership list
python3 -m orchestrator.conflict_detection integration check --agent alice
python3 -m orchestrator.conflict_detection integration plan

# Via launcher
tools/orchestrator-conflicts conflicts scan --help
```

Environment variables:
- `CONFLICT_DB_PATH` — path to the conflict SQLite database (default:
  `.orchestrator/conflicts.db`)
- `ORCHESTRATOR_STATE_DIR` — alternate base directory for the database

## Integration contracts

### HITL integration

The conflict engine can request HITL approval for HIGH/CRITICAL conflicts
through an adapter interface. It does **not** duplicate the HITL approval
engine. The integration point is `htil_approval_ids` and
`htil_approval_satisfied` parameters on gate evaluation, which reference HITL
approval IDs created via `orchestrator.hitl.service.ApprovalService`.

See `docs/conflict_detection/INTEGRATION.md` for the full contract.

### Run Replay integration

Conflict scan events, gate results, and ownership violations can be recorded
as events in the existing Run Replay observability system. Event names and
payloads are defined in the module but not wired by default — no changes to
EventLog or Run Replay implementation.

See `docs/conflict_detection/INTEGRATION.md` for the event contract.

## Safety properties

- **Read-only detector:** Git state is inspected without modifying the working
  tree, branches, or commits.
- **No automatic merge:** The coordinator never merges, force-pushes, deletes
  branches, or overwrites files.
- **No governance bypass:** Protected-file violations require explicit human
  approval; existing MCP governance is never weakened.
- **No shared DB writes:** All persistence uses `conflict_*` prefixed tables in
  a dedicated `conflicts.db`, following the same namespacing pattern as HITL's
  `hitl_*` tables.
- **Deterministic IDs:** Conflict IDs are content-hashed for idempotent
  re-detection.

## Integration readiness outcomes

| Outcome | Meaning |
|---|---|
| `READY` | All gates passed; safe to integrate |
| `READY_WITH_WARNINGS` | Warnings present; review before integrating |
| `BLOCKED` | Blocking gate failures; do not integrate |
| `REQUIRES_HUMAN_APPROVAL` | Human approval required (HITL) before integrating |

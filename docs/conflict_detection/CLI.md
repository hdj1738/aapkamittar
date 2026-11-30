# CLI Reference — Conflict Detection & Integration Gate Engine

Commands are run via:

```bash
python3 -m orchestrator.conflict_detection <command> [options]
# or
tools/orchestrator-conflicts <command> [options]
```

Global options:
- `--db PATH` — conflict database path (default: from `CONFLICT_DB_PATH` or `.orchestrator/conflicts.db`)
- `--repo PATH` — Git repository path (default: `.`)
- `--base-commit SHA` — base commit for comparison
- `--agent-branch AGENT:BRANCH:WORKTREE` — register an agent branch (repeatable)
- `--agent AGENT_ID` — target agent for check/report commands
- `--json` — JSON output
- `--limit N` — result limit (default: 50)
- `--offset N` — result offset

---

## conflicts scan

Inspect Git state and detect conflicts across registered branches.

```bash
python3 -m orchestrator.conflict_detection conflicts scan \
  --agent-branch alice:feature/alice:/tmp/wt/a \
  --agent-branch bob:feature/bob:/tmp/wt/b
```

Output (text): summary of conflicts by severity, overlapping files, and
potential line-range overlaps.

Output (json): full conflict details, overlapping files map, line-range
overlaps, and counts.

---

## conflicts status

Show recorded conflicts from the database.

```bash
python3 -m orchestrator.conflict_detection conflicts status
python3 -m orchestrator.conflict_detection conflicts status --severity CRITICAL
python3 -m orchestrator.conflict_detection conflicts status --agent alice
```

Options: `--agent`, `--branch`, `--severity`, `--status`, `--limit`, `--offset`.

---

## conflicts report

Generate a detailed integration-readiness report for an agent.

```bash
python3 -m orchestrator.conflict_detection conflicts report alice \
  --agent-branch alice:feature/alice:/tmp/wt/a \
  --agent-branch bob:feature/bob:/tmp/wt/b
```

---

## conflicts ownership

Manage the file ownership registry.

### List ownership records

```bash
python3 -m orchestrator.conflict_detection conflicts ownership list
python3 -m orchestrator.conflict_detection conflicts ownership list --agent alice --status ACTIVE
```

### Find overlapping ownership

```bash
python3 -m orchestrator.conflict_detection conflicts ownership overlap
```

### Find owner for a file

```bash
python3 -m orchestrator.conflict_detection conflicts ownership owner-for src/types/index.ts
```

---

## integration check

Run integration gates for an agent's branch.

```bash
python3 -m orchestrator.conflict_detection integration check alice \
  --agent-branch alice:feature/alice:/tmp/wt/a \
  --agent-branch bob:feature/bob:/tmp/wt/b \
  --test-results '{"tests_run": 10, "tests_passed": 10, "tests_failed": 0}' \
  --htil-approval-id APR-... \
  --htil-approved
```

Options:
- `--agent-branch AGENT:BRANCH:WORKTREE` — register branches (repeatable)
- `--test-results JSON` — test summary as JSON
- `--htil-approval-id ID` — HITL approval ID (repeatable)
- `--htil-approved` — HITL approval already satisfied

Exit code: `0` if ready/ready-with-warnings, `1` if blocked.

---

## integration plan

Propose a safe integration order for all registered branches.

```bash
python3 -m orchestrator.conflict_detection integration plan \
  --agent-branch alice:feature/alice:/tmp/wt/a \
  --agent-branch bob:feature/bob:/tmp/wt/b
```

Output: recommended order (non-blocked branches first), dependencies between
branches, blocked branches, and reasoning.

---

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success / ready |
| 1 | Blocked (integration check) |
| 2 | Usage / validation error |
| 130 | Interrupted (Ctrl+C) |

---

## Examples

### Register agents and scan for conflicts

```bash
tools/orchestrator-conflicts conflicts scan \
  --agent-branch frontend:feature/ui:/tmp/wt/frontend \
  --agent-branch backend:feature/api:/tmp/wt/backend \
  --agent-branch infra:feature/infra:/tmp/wt/infra
```

### Check if a branch is ready for integration

```bash
tools/orchestrator-conflicts integration check frontend \
  --agent-branch frontend:feature/ui:/tmp/wt/frontend \
  --agent-branch backend:feature/api:/tmp/wt/backend \
  --test-results '{"tests_run": 42, "tests_passed": 42, "tests_failed": 0}'
```

### Get integration plan

```bash
tools/orchestrator-conflicts integration plan \
  --agent-branch frontend:feature/ui:/tmp/wt/frontend \
  --agent-branch backend:feature/api:/tmp/wt/backend
```

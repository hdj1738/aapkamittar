# Assigned-to-Human Workspace

CAT can hand off genuine human-work to the operator, with full lifecycle tracking,
dependency pausing, and audit trails. The workspace lives in its own SQLite database
(`<state_dir>/assignments.db`) and is accessed exclusively through the CLI or the
`AssignmentService` API.

## 1. Assignment lifecycle

Every assignment follows an explicit state machine. Only legal transitions are allowed;
any other edge raises `TransitionError`.

```
PROPOSED → ASSIGNED → IN_PROGRESS → SUBMITTED → REVIEWING → ACCEPTED
                                              │           │
                                              └→ (terminal)├→ NEEDS_REVISION → IN_PROGRESS
Any state except the terminal ones may go to CANCELLED;
active states may go to BLOCKED, and BLOCKED returns to IN_PROGRESS.
The table below is the complete, authoritative edge list.
```

| Status | Meaning |
|---|---|
| `proposed` | Assignment created, awaiting assignment to a human |
| `assigned` | Assigned to a human operator; may not yet have started work |
| `in_progress` | Human has started working |
| `submitted` | Human has handed work back; awaiting review |
| `reviewing` | Reviewer (CAT or human) is evaluating the submission |
| `accepted` | Work approved; assignment is complete |
| `needs_revision` | Reviewer requested changes; human may return to `in_progress` |
| `blocked` | Work paused due to a blocker or unmet dependency |
| `cancelled` | Assignment abandoned |
| `expired` | Due date passed without action; auto-determined by `expire_due()` |

Legal transitions (current → target):

| From \ To | ASSIGNED | IN_PROGRESS | SUBMITTED | REVIEWING | ACCEPTED | NEEDS_REVISION | BLOCKED | CANCELLED | EXPIRED |
|---|---|---|---|---|---|---|---|---|---|
| **PROPOSED** | yes | | | | | | yes | yes | |
| **ASSIGNED** | | yes | | | | | yes | yes | yes |
| **IN_PROGRESS** | | | yes | | | yes | yes | yes | yes |
| **SUBMITTED** | | | | yes | yes | | | | |
| **REVIEWING** | | | | | yes | yes | yes | | |
| **NEEDS_REVISION** | yes | | | | | | | | |
| **BLOCKED** | yes | yes | | yes | | | | yes | yes |
| **CANCELLED** | | | | | | | | | |
| **EXPIRED** | | | | | | | | | |

A proposal is deliberately excluded from auto-expiry: an unassigned idea has no deadline.

## 2. Assignment data model

Each assignment carries all of these fields:

| Field | Purpose |
|---|---|
| `title` (max 200 chars) | Short title of the task |
| `objective` (max 4000 chars) | One-sentence statement of what the task achieves |
| `why_human` | Why CAT cannot do this alone (keeps assignments genuine) |
| `instructions` (1–24 steps) | Exact step-by-step directions for the human |
| `prerequisites` | Tools, access, or files the human needs before starting |
| `dependencies` | Optional HAT assignment IDs this one depends on |
| `expected_output` | What "done" looks like before starting |
| `example` | Optional example or template |
| `estimated_minutes` (positive int) | Rough effort estimate |
| `difficulty` | `easy` / `moderate` / `hard` |
| `acceptance_criteria` (1–20 items) | Checkable criteria the submission must satisfy |
| `learning_value` | What the human gains from doing this |
| `priority` | `low` / `normal` / `high` / `urgent` |
| `due_at` (ISO-8601 or null) | Expiry deadline; auto-expires past this date |
| `linked_run_id` / `linked_task_id` | Ties the human contribution to a CAT run outcome |
| `assigned_to` | Name of the human operator |
| `status` | Current lifecycle state (default: `proposed`) |
| `created_by` | Who created the assignment (default: `cat`) |
| `created_at` / `updated_at` | ISO-8601 timestamps |

## 3. Dependencies — safe pause

An assignment whose `dependencies` list contains IDs not yet `ACCEPTED` cannot start.
`AssignmentService.start()` validates this: if any dependency is not `ACCEPTED`, a
`ValidationError` is raised and the assignment stays where it is. Independent
assignments (no dependencies, or all deps accepted) proceed without waiting.

## 4. Submissions — never a place for secrets

When a human submits work, the content is passed through `orchestrator.models.redact`
before storage: any credential-shaped substrings (e.g. env var patterns, API key
forms) are removed. The workspace never asks for a key and never keeps one.

Submission kinds: `text`, `file`, `link`, `decision`, `evidence`.

## 5. Review and acceptance

After submission, the assignment enters `REVIEWING`. A reviewer decides `accept` or
`needs_revision` and must provide feedback when accepting. `needs_revision` returns the
assignment to `IN_PROGRESS` for the human to address. Terminal states are `ACCEPTED`
and `CANCELLED`.

## 6. Expiry

Assignments with a `due_at` date in `ASSIGNED`, `IN_PROGRESS`, or `BLOCKED` status are
deterministically expired by `expire_due()`, oldest first. The system re-transitions
them to `EXPIRED` with the reason "due date YYYY-MM-DD passed". Proposals are excluded
from auto-expiry.

## 7. Waiting on a run

`waiting_on(run_id)` lists all assignments linked to a given CAT run that are not yet
in a finished state (`ACCEPTED`, `CANCELLED`, `EXPIRED`). These are the human items
gate a run from completing.

## 8. CLI

All CLI commands use `--state-dir` for the database location and `--json` for
machine-readable output. The top-level flags come **before** the subcommand:

```
# Propose a new human assignment
python -m orchestrator.human_tasks propose \
    --title "Rotate the staging key" \
    --objective "Rotate the API key used for staging env" \
    --why-human "CAT cannot manage credential rotation autonomously" \
    --instruction "Step 1: Retrieve the current key from the vault" \
    --instruction "Step 2: Generate a new key with rotation tool" \
    --instruction "Step 3: Update the secret in all three environments" \
    --expected-output "Staging key rotated and verified" \
    --criterion "Key works in staging env without errors" \
    --estimated-minutes 15 \
    --difficulty easy \
    --priority normal

# List all assignments
python -m orchestrator.human_tasks list

# List pending for a run
python -m orchestrator.human_tasks waiting-on --run RUN-202612041001

# Show full outcome for one assignment
python -m orchestrator.human_tasks show HAT-92ffd75c2d36

# Assign, start, submit, review, decide
python -m orchestrator.human_tasks assign HAT-... --actor alice
python -m orchestrator.human_tasks start HAT-... --actor alice
python -m orchestrator.human_tasks submit HAT-... --kind decision --content "yes"
python -m orchestrator.human_tasks review HAT-...
python -m orchestrator.human_tasks decide HAT-... accept --feedback "clear"

# Expire past-due assignments
python -m orchestrator.human_tasks expire
```

## 9. The execution gate — the supervisor consumes waiting_on

The workspace is not a side notebook: the runtime honours it. A plan task may
declare one of two gate fields:

| Plan field | Meaning |
|---|---|
| `requires_human_assignment` | waits for a **pre-created** assignment id (`HAT-…`) |
| `requires_human_decision` | states *why* a human is needed; CAT proposes and assigns an assignment for the task, then waits |

Semantics, all enforced in `orchestrator/supervisor.py`:

- **No dispatch while waiting.** A gated task is never dispatched to a worker
  until its assignment is `accepted`.
- **Independent work continues.** Tasks with no gate keep running; the run only
  pauses when every remaining task (directly or through a dependency) waits on
  a human. Dependents of a gated task wait transitively.
- **The pause is durable.** The run moves `RUNNING → PAUSED` (a new, resumable
  state — not terminal), the waiting reason is persisted on the subtask, and
  the assignment status lives in the assignments database. A restart resumes
  from exactly this point; nothing is replayed.
- **Resume is a re-check, not a command.** `orchestrator resume RUN-…` (or
  `Orchestrator.resume`) re-evaluates the gate from durable state: not accepted
  yet → the run pauses again and nothing is dispatched; accepted → the run
  transitions `PAUSED → RUNNING` and the gated task executes.
- **Revision keeps the pause.** A `needs_revision` review leaves the run paused
  until the human continues (`resume_after_revision`), resubmits, and the
  submission is accepted.
- **Unusable assignments fail loudly.** A plan naming an assignment that does
  not exist, or one that is `cancelled`/`expired`, blocks that task
  (`human_assignment_unknown` / `human_assignment_unusable` events) instead of
  pausing the run forever; other tasks still finish.

Run events (all in the taxonomy): `human_assignment_proposed`,
`human_assignment_unknown`, `human_assignment_unusable`, `human_gate_waiting`,
`execution_paused`, `execution_resumed`.

CLI flow:

```bash
python -m orchestrator run "..."                 # pauses when it needs you
python -m orchestrator assignments waiting-on --run RUN-...
python -m orchestrator assignments submit HAT-... --kind decision --content "..."
python -m orchestrator assignments decide HAT-... accept --feedback "..."
python -m orchestrator resume RUN-...            # continues the paused run
```

Tests: `tests/test_human_gate.py` (11) covers the plan contract, pause with an
auto-proposed assignment, independent continuation, transitive waiting,
premature resume, acceptance resume, the revision loop, unknown and cancelled
assignments, a full restart with fresh objects, and `waiting_on` reporting.

## 10. Not implemented yet

- HTTP API for human_tasks: the workspace is currently only accessible via CLI and
  the `AssignmentService` API; no HTTP endpoints are exposed in this slice.
- Supervisor pausing a run on `waiting_on`: the supervisor automatically pauses a run when human work gates it via `_human_gate` (~371-433), transitioning `RUNNING→PAUSED` and persisting state; re-checks on resume in `_prepare_resume` (~1203-1236). Tests: `tests/test_human_gate.py` (11).
- Multi-operator support: `assigned_to` is stored as free text; there is no
  principal/identity layer beyond the name.

## 11. Code location

- **Models + state machine**: `orchestrator/human_tasks/models.py` (≈530 lines)
- **Persistence (SQLite)**: `orchestrator/human_tasks/store.py` (≈490 lines)
- **Workflow service**: `orchestrator/human_tasks/service.py` (≈350 lines)
- **CLI**: `orchestrator/human_tasks/cli.py` (≈380 lines), also registered as
  `python -m orchestrator assignments ...` via forwarding in `orchestrator/cli.py`
- **Runtime integration**: `orchestrator/models.py` references `redact` for
  credential sanitization; `waiting_on` is callable from the supervisor.
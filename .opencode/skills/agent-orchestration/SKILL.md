---
name: Agent Orchestration
description: Full multi-agent procedure for this repo — roles, delegation order, structured handoff fields, worker isolation, independent review, escalation, contract and task-spec rules, model tiers, final report. Use when coordinating any task that involves more than one specialist, planning Phase 0, writing a handoff, or resolving a blocked/failed task.
---

# Agent Orchestration (this repo)

`.clinerules/01-hard-constraints.md`, `02-phase-zero-contract.md` and
`03-multi-agent-architecture.md` are authoritative. If this skill and a
`.clinerules/` file disagree, the `.clinerules/` file wins.

## Roles

| Role | Owns |
| --- | --- |
| Supervisor / Orchestrator | Intake, task assignment, boundary enforcement, handoff approval, Phase 0 validation, final gate. Reports to the human. |
| Product Manager | Requirements, PRD, acceptance criteria, ambiguity removal. |
| System Architect | Architecture, module boundaries, the shared contract file. Sole owner of the contract. |
| Task Planner | Splits work into non-overlapping tasks, assigns IDs, allowed/forbidden dirs, allowed imports; writes `.agent_tasks/task_spec.json`. |
| Specialist Workers (frontend/backend/etc.) | Implementation inside their assigned directory only. |
| QA Engineer | Executes tests, validates acceptance criteria, reports reproducible failures. |
| Code Auditor | Independent inspection of code they did not write: contract compliance, bugs, security, unnecessary complexity. Never reviews their own or the same model's output when avoidable. |

## Delegation order

1. Intake; Product Manager clarifies ambiguity.
2. Architect writes architecture + shared contract.
3. Task Planner writes `.agent_tasks/task_spec.json`; Supervisor validates contract and spec.
4. Supervisor releases tasks with disjoint directory ownership.
5. Workers implement inside their scope.
6. Worker submits a structured handoff.
7. Code Auditor reviews independently.
8. Supervisor accepts or returns for remediation.
9. QA runs the gate; Supervisor closes.

## Handoff fields (all required)

`task_id`, `assigned_agent`, `objective`, `input_artifacts`,
`allowed_directories`, `forbidden_directories`, `expected_output`,
`dependencies`, `acceptance_criteria`, `completion_status`
(`pending` | `in_progress` | `completed` | `blocked`), `files_modified`
(absolute paths), `test_results`.

Never change another agent's files. Shared-contract changes go through the
Supervisor/Architect, never applied by a worker.

## Verification chain

```
Supervisor → Worker → Independent Reviewer (not the author) → Supervisor
```

No task is complete until the Supervisor has reviewed the auditor's sign-off.
The reviewer needs evidence: exact commands, exit statuses, artifacts.

## Quality gate (all stages)

Contract compliance → type check → lint → unit tests → integration tests →
independent review → acceptance-criteria verification. Report failures
honestly; never claim a test passed that was not run. See the `repo-verify`
skill for this repo's exact commands.

## Escalation

- Worker blocked → `blocked` status plus the required unblocking action.
- Review failure → Auditor documents defects; Supervisor returns to the same
  worker for remediation (not a new lane).
- QA failure → task stays open until the failure is reproduced and fixed.
- Contract conflict → request through the Supervisor.
- Budget/quota near limit → stop and report; never bypass.
- Security finding → Auditor escalates immediately; pause the affected area.

## Contracts and task spec

- Contract file is the single source of truth for data models, API types,
  props, enums. No duplicate or conflicting definitions in worker code. Adapt
  the format to the stack (not necessarily TypeScript).
- Contract first: no implementation in worker directories before it exists.
- `.agent_tasks/task_spec.json` shape:

```json
{
  "version": "1.0",
  "project_name": "...",
  "contract_file": "path/to/contract",
  "tasks": [
    {
      "task_id": "TASK-001",
      "target_directory": "src/components/",
      "allowed_imports": [],
      "forbidden_directories": [],
      "required_files": [],
      "types_to_implement": [],
      "instructions": "..."
    }
  ]
}
```

Target directories must not overlap. Validate the JSON before releasing tasks.

## Model selection

- Low complexity (formatting, docs, basic test analysis): fast economical model.
- Medium (component work, small API changes, bug investigation, refactors):
  capable coding model.
- High (architecture, hard debugging, multi-file, security-sensitive): strongest
  suitable model.
- Critical (independent review, final criteria verification, audits): strongest
  model, and not the model that implemented the change. Runtime check:
  `litellm/routing.py review_independence()`. The free tier has one hosted
  provider, so same-provider review is reported as `degraded` and needs a
  recorded human sign-off; same-model review is rejected outright.

Gateway rules (when LiteLLM is used): route through the configured proxy, keep
per-purpose aliases, provider fallbacks, request/token limits, budgets in
environment variables, never hardcoded keys. Inspect the environment and get
approval before installing gateway software.

## Directory confinement

Enforce assigned-directory limits with tool permissions where possible, not
just instructions. Publish shared changes through the orchestrator.

## Final report

Requirements completed; agents and models used; files created/modified; tests
run with results; review findings; remaining issues; approximate usage when
available. Never claim completion without verification.

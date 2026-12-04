# Documentation: Role-Based Capability Model

This file records the capability model that the orchestrator enforces. All claims are traceable to the source files in `orchestrator/` and `mcp_governance/`.

## 1. What the model is

The orchestrator checks **two independent layers** before any worker starts:

1. **Capability layer** (`orchestrator/capabilities.py:36-145`): Declares *what kind of work* a role may be assigned. The source of truth is the `Capability` enum and `ROLE_CAPABILITIES` dict. Each role is granted a frozen set of capabilities; a task may only be assigned to a role whose set covers everything the task declares it needs.

2. **Permission manifest layer** (`mcp_governance/manifest.json:64-381`): Declares *which paths* a role may write. The manifest is the single authority on paths; `AgentRegistry.__init__` (`orchestrator/agents.py:128-148`) constructs `RoleSpec` from it and immediately runs `check_manifest_consistency` to ensure no capability the table grants the manifest cannot enforce. Drift between the two is a configuration error.

Both layers must pass. A plan that assigns implementation work to a role that cannot perform it will be rejected at plan-validation time, never silently proceed to a worker.

## 2. Capability matrix

The table below derives strictly from `ROLE_CAPABILITIES` (`orchestrator/capabilities.py:71-145`). Rows are roles, columns are every capability in the `Capability` enum. A `yes` entry means the role holds that capability; `no` means it does not.

| Role \ Capability | read_project | propose_plan | deliver_artifact | modify_files | implement_source | define_contract | execute_commands | run_tests | review_changes | approve_work | audit_evidence |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **orchestrator** | yes | yes | no | no | no | no | no | no | yes | yes | yes |
| **product_manager** | yes | yes | no | no | no | no | no | no | yes | no | no |
| **system_architect** | yes | yes | yes | no | no | yes | no | no | yes | no | no |
| **task_planner** | yes | yes | yes | no | no | no | no | no | yes | no | no |
| **frontend_engineer** | yes | yes | yes | yes | yes | no | yes | yes | yes | no | no |
| **backend_engineer** | yes | yes | yes | yes | yes | no | yes | yes | yes | no | no |
| **qa_engineer** | yes | yes | yes | no | no | no | yes | yes | yes | no | yes |
| **code_auditor** | yes | no | no | no | no | no | no | no | yes | yes | yes |

## 3. What each role may do at runtime

This table maps each role to its declared capabilities (comma-separated, sorted by `Capability.value`) and the actual writable paths from the permission manifest (`mcp_governance/manifest.json:64-381`). Paths are workspace-relative directories where the manifest grants create or modify permission.

| Role | Declared capabilities (sorted) | Writable paths from manifest |
|---|---|---|
| **orchestrator** | read_project, propose_plan, review_changes, approve_work, audit_evidence | (none — file create/modify explicitly denied) |
| **product_manager** | propose_plan, read_project, review_changes | docs/**, .agent_tasks/** |

> The writable paths above are what the manifest grants for **file
> create/write**. `directory.access` entries are not file permissions, so a
> role that may *read* `src/types/**` (such as `task_planner`) does not appear
> here unless the manifest also grants file create/write on it.
| **system_architect** | propose_plan, read_project, define_contract, deliver_artifact, review_changes | src/types/** |
| **task_planner** | propose_plan, read_project, deliver_artifact, review_changes | .agent_tasks/** |
| **frontend_engineer** | execute_commands, implement_source, deliver_artifact, modify_files, read_project, run_tests, review_changes | src/components/** |
| **backend_engineer** | execute_commands, implement_source, deliver_artifact, modify_files, read_project, run_tests, review_changes | src/api/** |
| **qa_engineer** | execute_commands, run_tests, deliver_artifact, review_changes, read_project, audit_evidence | tests/** |
| **code_auditor** | approve_work, audit_evidence, read_project, review_changes | (none — read-only; file create/modify denied) |

**Notes:**

- `product_manager` is deliberately granted no file-delivery capability in the capability table (`orchestrator/capabilities.py:81-87`); its deliverable is the handoff `result` text, so a planner cannot hand it file-writing work and then discover the failure at verification time.
- `qa_engineer`'s `tests/**` create/write capability (`mcp_governance/manifest.json:303-346`) is a narrowly scoped exception the existing architecture relies on (`orchestrator/capabilities.py:127-136`, `agents.py:200-215`). The manifest is what actually confines it to that tree.

## 4. How a planned task is checked

A task's `scope` field declares the paths the task will **write**. The validation logic (`orchestrator/capabilities.py:256-328`, `planner.py:184-193`, `agents.py:437-457`) works as follows:

1. **Non-empty scope** means "the paths this task will write" → the task must be able to deliver files → `DELIVER_ARTIFACT` capability is required (`capabilities.py:278-286`).
2. **Scope inside an implementation tree** (`src/components`, `src/api`) → `IMPLEMENT_SOURCE` capability is required (`capabilities.py:291-306`). The tree is determined from the manifest's writable paths for that capability.
3. **Scope inside the contract tree** (`src/types`) → `DEFINE_CONTRACT` capability is required (`capabilities.py:291-306`).
4. **`run_tests` / `test_command` present** → `RUN_TESTS` (and `EXECUTE_COMMANDS` for the command) are required (`capabilities.py:308-322`).
5. **Free-text description is NOT trusted as evidence of intent** (`capabilities.py:18-21`). The planner produces the scope and commands; a planner that mislabels its own task would pass its own check. The validation runs against declared scope and commands, not against the description.

## 5. What a rejection looks like

One realistic example of a `PlanViolation.message()` string, copied from the actual format used in code (`orchestrator/capabilities.py:182-188`):

```
task 'T7': role 'product_manager' lacks capability 'deliver_artifact_files': the task declares scope ('docs/PRD.md'), so it must be able to deliver files (eligible roles: system_architect, task_planner, frontend_engineer, backend_engineer, qa_engineer)
```

- `label` = `task 'T7'` (the task ID)
- `required` = `deliver_artifact_files` (the capability value)
- The reason mentions the declared scope and that files must be deliverable
- `eligible_roles` lists roles that hold the missing capability

The `PlanViolation.message()` method format (`orchestrator/capabilities.py:182-188`):

```
{label}: role '{role}' lacks capability '{required}': {reason}
(eligible roles: {role1, role2, ...})  # only if eligible_roles is non-empty
```

## 6. Enforcement points

The capability model is enforced at three layers, in order:

1. **Plan validation inside `Planner.plan`** (`orchestrator/planner.py:253-261`): After the planner produces a plan, `validate_plan_roles` and `validate_plan_assignments` run. If violations exist, the planner receives replan feedback that includes reassignment proposals (`reassign_plan` at `capabilities.py:447-507`), naming eligible roles so the planner can re-plan with a capable role instead of a bare "no".

2. **Execution-boundary gate `Supervisor._gate_plan_capabilities`** (`orchestrator/supervisor.py:318-376`): Before any worker starts (including resumed runs from persistence), the same capability validation runs on every subtask whose state is `PENDING`, `READY` or `REWORK`. Any other state — `COMPLETED`, `FAILED`, `BLOCKED`, `CANCELLED` — is left alone: the gate stops *future* side effects, it does not rewrite history. A violating subtask is set to `BLOCKED` with the violation text stored as its `last_error`, and the run terminates `FAILED` with the structured violation list in the run's `error` payload.

3. **Dispatcher-level check as defence in depth** (`orchestrator/agents.py:437-457`): `Dispatcher.worker` calls `registry.capability_model().validate_assignment` again. This can only fire if a brief is built from somewhere other than the planning path, since the planner already rejected incapable assignments.

## 7. Plan target roles

`PLAN_ROLES` (`orchestrator/contracts.py:46-51`) defines the roles a plan may assign work to:

- `product_manager`
- `system_architect`
- `frontend_engineer`
- `backend_engineer`

The following roles are **not** plan targets; they are runtime stages:

- `qa_engineer` — runs as a QA stage after execution
- `code_auditor` — runs as an audit stage after execution
- `orchestrator` — the runtime itself; a plan is never assigned to it
- `task_planner` — the plan is already the planner's deliverable; a planning task would only repeat it

## 8. Changing the model safely

To update the table or manifest consistently:

- `AgentRegistry` construction fails on drift via `check_manifest_consistency` (`capabilities.py:411-444`). The test `test_capability_table_matches_the_manifest` (`tests/test_plan_capability_validation.py:93-94`) asserts the drift list is empty.
- If `ROLE_CAPABILITIES` is modified such that a capability is granted to a role but the manifest cannot enforce it, `check_manifest_consistency` will report a `ConfigurationError` (`agents.py:143-148`).
- Tests live in `/Users/jadiya/Downloads/cat/tests/test_plan_capability_validation.py` — 35 tests all passing as of 2026-12-04.
- The test command: `.venv/bin/python -m unittest discover -s tests -p "test_*.py"` — 582 tests total, exit 0 on 2026-12-04.

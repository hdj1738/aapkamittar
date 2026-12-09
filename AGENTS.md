# AGENTS.md — Global Agent Orchestration Rules

Central orchestration instructions for all software projects in this repository.
This file holds the rules that apply to every turn. The long procedure lives in
two project skills, loaded only when needed:

- `agent-orchestration` — roles in full, delegation order, handoff fields,
  escalation, contract/task-spec rules, model tiers, final report.
- `repo-verify` — exact verification commands and repo traps.

Load `agent-orchestration` before delegating, planning Phase 0, writing a
handoff, or unblocking a failed task. Load `repo-verify` before claiming any
task is done.

## Relationship to `.clinerules/`

This file summarizes; the `.clinerules/` documents are authoritative and take
precedence on any conflict:

- `.clinerules/01-hard-constraints.md` — non-negotiable constraints
- `.clinerules/02-phase-zero-contract.md` — contract-driven Phase 0
- `.clinerules/03-multi-agent-architecture.md` — multi-agent architecture

---
## 1. Agent Roles and Responsibilities

Supervisor/Orchestrator (assigns, enforces boundaries, validates Phase 0,
approves handoffs, final gate) · Product Manager (PRD, acceptance criteria) ·
System Architect (architecture + shared contract, sole owner) · Task Planner
(non-overlapping tasks, `.agent_tasks/task_spec.json`) · Specialist Workers
(implement only in their assigned directory) · QA Engineer (runs tests, reports
reproducible failures) · Code Auditor (independent review of code they did not
write). Full definitions: `agent-orchestration` skill.

## 2. Task Delegation Protocol

Intake → architecture + contract → task spec validated by Supervisor → tasks
released with disjoint directory ownership → workers implement → structured
handoff → independent audit → Supervisor accept/return → QA gate → close.
Dependencies run in order; independent lanes run in parallel.

## 3. Structured Handoff Format

Every agent returns all of: `task_id`, `assigned_agent`, `objective`,
`input_artifacts`, `allowed_directories`, `forbidden_directories`,
`expected_output`, `dependencies`, `acceptance_criteria`, `completion_status`,
`files_modified` (absolute), `test_results`. No silent edits to another agent's
files; shared changes go through the orchestrator.

## 4. Verification Chain

```
Supervisor → Worker → Independent Reviewer → Supervisor
```

No task is complete until the Supervisor has reviewed the Independent
Reviewer's sign-off. Reviewers must not be the author, and must not be the
model that produced the change when another model is available
(`litellm/routing.py review_independence()`; `degraded` results need a recorded
human sign-off).

## 5. File Ownership and Worker Isolation

One worker, one target directory. No worker touches another's files or
directories. Shared contract files are owned by the System Architect. Enforce
with tool permissions wherever possible, not only by instruction.

## 6. Independent Review Requirements

The reviewer verifies contract compliance, bugs, security weaknesses and
unnecessary complexity, and documents findings with evidence. Never approve
without evidence.

## 7. Testing and Verification Requirements

Every significant change passes: contract validation → type check → lint →
unit tests → integration tests where applicable → independent review →
acceptance-criteria verification. Run `./verify.sh`; use the `repo-verify` skill
for targeted commands and known traps. Report failed or skipped checks honestly.
Never claim tests passed unless they were actually run.

## 8. Human Approval Requirements

Phase 0 completion · shared contract changes · architecture changes (new
dependency, directory restructuring) · budget/quota thresholds · final
completion.

## 9. Failure Escalation and Reporting

Blocked worker → `blocked` plus the unblocking action. Review failure → document
defects, return to the same worker. QA failure → task stays open. Contract
conflict → request through the Supervisor. Budget exhausted → stop and report.
Security finding → escalate immediately and pause the affected area. All
failures appear in the Final Report.

## 10. Shared Contracts and Task Specifications

Contract first: no implementation code in worker directories before the shared
contract exists. It is the single source of truth for data models, API types,
props, enums; no duplicate definitions. `.agent_tasks/task_spec.json` must have
non-overlapping `target_directory` values, `allowed_imports`,
`forbidden_directories`, and valid JSON before workers start. Exact schema:
`agent-orchestration` skill.

## 11. Model Selection and Tool Permissions

Match model to complexity: fast model for formatting/docs/basic test analysis;
capable coding model for components, small API changes, bug investigation,
refactors; strongest suitable model for architecture, hard debugging,
multi-file and security-sensitive work; strongest model plus independence for
review and final acceptance.

When LiteLLM is configured: route through the proxy, keep per-purpose aliases
and provider fallbacks, set request/token limits and budgets, keep keys in
environment variables, monitor usage. Never install gateway software without
inspecting the existing environment and getting approval. Worker directory
restrictions belong in tool permissions where available.

## 12. Final Report

Report requirements completed, agents and models used, files created/modified,
tests executed with results, review findings, remaining issues, and approximate
usage when available. Never claim completion without verification.

## 13. Language Agnosticism

These principles — contract-first, worker isolation, structured handoffs,
independent review, verification chains — apply to every stack. Adapt paths and
formats (for example `src/types/index.ts`) to the actual technology.

---follow the above rules whenever possible---
---the below rules are must always be followed---

PROCESS OF GIVING OUTPUT 
CRITICAL RULES - MUST FOLLOW
RESPONSES
Keep responses concise and to the point - unless the user asks otherwise
PLANNING MODE
Always ask clarifying questions
Never assume design, tech stack or features
Use deep-dive sub-agents to assist with research
Use deep-dive sub-agents to review the different aspects of your plan before presenting to the user
CHANGE / EDIT MODE
Never implement features yourself when possible - use sub-agents!
Identify changes from the plan that can be implemented in parallel, and use sub-agents to implement the features efficiently
When using sub-agents to implement features, act as a coordinator only
Use the best model for the task - premium models for complex tasks (like coding) and mid-tier models for simpler tasks, like documentation
After completing features (large or small), always run commands like lint, type check and next build to check code quality
DATABASE SCHEMA CHANGES
Whenever you make changes to the database schema, ALWAYS run the drizzle generate and migrate commands
NEVER run drizzle push!
TESTING
Use any testing tools, libraries available to the project for testing your changes
Never assume your changes simply work, always test!
If the project does not have any testing tools, scripts, MCP tools, skills, etc. available for testing, ask the user whether testing should be skipped.

Today's date: Tue Dec 08 2026

# AGENTS.md — Global Agent Orchestration Rules

This file is the central orchestration instruction file for all software projects in this repository. It defines agent roles, responsibilities, task delegation, handoffs, file ownership, review requirements, and the verification chain.

## Relationship to `.clinerules/`

This file does **not** duplicate the contents of `.clinerules/`. It references and synthesizes them. The authoritative rule documents remain:

- `.clinerules/01-hard-constraints.md` — Non-negotiable constraints for every task
- `.clinerules/02-phase-zero-contract.md` — Contract-driven Phase 0 process
- `.clinerules/03-multi-agent-architecture.md` — Multi-agent system architecture

All agents must read and comply with both this `AGENTS.md` and the referenced `.clinerules/` documents. Where this file and a `.clinerules/` file appear to conflict, the `.clinerules/` file takes precedence.

---
## 1. Agent Roles and Responsibilities

### Supervisor / Orchestrator
- Receives user requirements and coordinates all specialist agents
- Assigns tasks, enforces task boundaries, and approves handoffs
- Validates all Phase 0 deliverables (contract + task spec) before implementation begins
- Collects structured deliverables and reports project status
- Approves shared contract changes requested by workers
- Final gate before any code is considered complete

### Product Manager
- Understands user requirements and identifies functional/non-functional requirements
- Produces a structured PRD and defines acceptance criteria
- Identifies ambiguities before implementation begins

### System Architect
- Designs application architecture and defines shared data contracts
- Establishes module boundaries and API interfaces
- Identifies dependencies and technical risks
- Creates the shared contract file (`src/types/index.ts` or language equivalent)

### Task Planner
- Converts approved architecture into independent, non-overlapping subtasks
- Assigns each task a unique ID (e.g., `TASK-001`)
- Defines allowed directories, forbidden directories, and allowed imports per task
- Prevents overlapping file ownership between workers
- Creates `.agent_tasks/task_spec.json`

### Specialist Workers (Frontend Engineer, Backend Engineer, etc.)
- Implement only within their assigned target directories
- Import only from their `allowed_imports` list
- Never modify another worker's files or directories
- Use types strictly from the shared contract
- Request shared contract changes through the orchestrator, not independently
- Return structured deliverables per the handoff format

### QA Engineer
- Executes tests and validates acceptance criteria
- Identifies regressions and reports reproducible failures
- Never claims tests passed unless they have been run

### Code Auditor
- Independently inspects implementation (not the worker who wrote it)
- Identifies bugs, security weaknesses, and unnecessary complexity
- Verifies contract compliance
- Never approves code without evidence

## 2. Task Delegation Protocol

1. **Requirements intake:** Supervisor receives user requirements; Product Manager clarifies ambiguities.
2. **Architecture:** System Architect designs the architecture and shared contract.
3. **Phase 0 validation:** Task Planner creates `.agent_tasks/task_spec.json`; Supervisor validates both contract and task spec.
4. **Task release:** Supervisor assigns tasks to workers with non-overlapping directory ownership.
5. **Implementation:** Workers implement within their assigned directories only.
6. **Handoff:** Worker submits a structured deliverable to the Supervisor.
7. **Independent review:** Code Auditor reviews the deliverable independently.
8. **Supervisor approval:** Supervisor reviews the auditor's findings and approves or rejects.
9. **QA verification:** QA Engineer executes tests and validates acceptance criteria.
10. **Closure:** Supervisor marks the task complete only after all gates pass.

## 3. Structured Handoff Format

Every agent must return a structured deliverable containing all of the following fields:

| Field | Description |
|-------|-------------|
| `task_id` | Unique task identifier (e.g., `TASK-001`) |
| `assigned_agent` | Role of the agent who performed the work |
| `objective` | Statement of what the task was intended to achieve |
| `input_artifacts` | List of files/artifacts used as input |
| `allowed_directories` | Directories the agent was permitted to modify |
| `forbidden_directories` | Directories the agent was prohibited from touching |
| `expected_output` | List of expected deliverables |
| `dependencies` | List of task IDs this task depends on |
| `acceptance_criteria` | Criteria that must be met for completion |
| `completion_status` | One of: `pending`, `in_progress`, `completed`, `blocked` |
| `files_modified` | List of absolute file paths changed |
| `test_results` | Results of any tests executed |

Agents must **not** silently change another agent's assigned files. Any required shared change must be requested through the orchestrator.

## 4. Verification Chain

```
Supervisor → Worker → Independent Reviewer → Supervisor
```

1. **Supervisor** assigns a task to a **Worker** with a defined scope and boundaries.
2. **Worker** implements the solution and submits a structured deliverable.
3. **Independent Reviewer** (Code Auditor) inspects the implementation independently — they must not be the same agent who wrote the code.
4. **Supervisor** reviews the auditor's findings and either approves or requires remediation.

No task is complete until the Supervisor has reviewed and accepted the Independent Reviewer's sign-off.

## 5. File Ownership and Worker Isolation

- Each worker owns exactly one target directory (e.g., `src/components/` or `src/api/`).
- Workers must **only** modify their explicitly assigned directories.
- Workers must **not** modify another worker's files.
- Directory restrictions are enforced through tool permissions wherever possible, not merely through instructions.
- Shared contract files (e.g., `src/types/index.ts`) are owned by the System Architect; workers request changes through the orchestrator.
- If a shared change is required, the worker submits a request to the Supervisor, who coordinates the update.

## 6. Independent Review Requirements

- Every significant implementation must undergo independent review by a Code Auditor who did not write the code.
- The reviewer must verify: contract compliance, absence of bugs, absence of security weaknesses, and absence of unnecessary complexity.
- Review findings must be documented with evidence.
- The reviewer must never approve code without evidence.
- Review results feed back to the Supervisor as part of the verification chain.

## 7. Testing and Verification Requirements

Every significant implementation must pass the full quality gate before completion:

1. **Contract validation** — implementation matches the shared contract (`src/types/index.ts` or equivalent)
2. **Type checking** — static type analysis passes (where applicable to the language)
3. **Linting** — code style and quality checks pass
4. **Unit tests** — relevant unit tests pass
5. **Integration tests** — where applicable, integration tests pass
6. **Independent code review** — Code Auditor sign-off
7. **Acceptance criteria verification** — all acceptance criteria from the task spec are met

Failed checks must be reported honestly. Agents must never claim tests passed unless they were actually run.

## 8. Human Approval Requirements

Human approval is required for:

- **Phase 0 completion:** Supervisor validates contract and task spec before any implementation begins
- **Shared contract changes:** Any modification to `src/types/index.ts` (or language equivalent) must be approved by the System Architect through the orchestrator
- **Architecture changes:** No silent architecture changes — new dependencies, directory restructuring, or architectural decisions require approval
- **Budget/quota thresholds:** When model usage approaches configured limits, work must stop and be reported
- **Final completion:** Supervisor confirms all quality gates pass before marking a task complete

## 9. Failure Escalation and Reporting

- **Worker blocked:** Worker reports status `blocked` to Supervisor with reason and required unblocking action
- **Review failure:** Code Auditor documents defects with evidence; Supervisor returns task to Worker for remediation
- **QA failure:** QA Engineer reports reproducible failures; task remains open until resolved
- **Contract conflict:** Worker requests shared contract change through Supervisor; does not modify independently
- **Budget exhausted:** Stop work, report to Supervisor, do not bypass quotas
- **Security finding:** Code Auditor escalates immediately to Supervisor; work in affected area pauses pending review

All failures must be reported in the Final Report (see Section 12).

## 10. Shared Contracts and Task Specifications

### Shared Contract (`src/types/index.ts` or language equivalent)

All agents must use the shared contract as the single source of truth for:

- Core data models and interfaces
- API request and response types
- Component props
- Shared enums and constants
- Validation-related types

**Rules:**
- No duplicate or conflicting type definitions across workers
- Workers must not independently redefine types; request changes through the orchestrator
- If the project is not TypeScript-based, adapt the contract format to the actual technology stack rather than creating TypeScript-specific files
- Contract first: no implementation code in worker directories until the contract is created and saved

### Task Specification (`.agent_tasks/task_spec.json`)

Structure:

```json
{
  "version": "1.0",
  "project_name": "PROJECT_NAME",
  "contract_file": "path/to/contract",
  "tasks": [
    {
      "task_id": "TASK-001",
      "target_directory": "src/components/",
      "allowed_imports": [],
      "forbidden_directories": [],
      "required_files": [],
      "types_to_implement": [],
      "instructions": "Specific implementation instructions"
    }
  ]
}
```

**Rules:**
- Tasks must have non-overlapping target directories
- `allowed_imports` restricts which modules a worker may import from
- `forbidden_directories` enforces worker isolation
- Supervisor validates the task spec is valid JSON before releasing workers

## 11. Model Selection and Tool Permissions

### Model Selection by Complexity

| Complexity | Examples | Preferred Model |
|------------|----------|-----------------|
| Low | Formatting, documentation, basic test analysis | Fast, economical model |
| Medium | Component implementation, small API changes, bug investigation, refactoring | Capable coding model with reasonable latency |
| High | System architecture, complex debugging, multi-file implementation, security-sensitive changes | Strongest available suitable model |

### Model Gateway Rules (when LiteLLM is configured)

- Route agent requests through the configured LiteLLM proxy
- Maintain separate model aliases for planning, coding, reviewing, and testing
- Configure provider fallbacks
- Configure request and token limits
- Configure per-model and per-user budgets where supported
- Monitor usage and errors
- Keep API keys in environment variables — never hardcode credentials
- Do not install or configure LiteLLM without first inspecting the existing environment and obtaining approval

### Tool Permissions

- Directory restrictions are enforced through available tool permissions wherever possible
- Workers must only modify their explicitly assigned directories
- No silent architecture changes or dependency introductions without approval
- Do not install all orchestration frameworks simultaneously; choose one based on actual requirements

## 12. Final Report

At the end of each development cycle, the Supervisor reports:

- Requirements completed
- Agents involved
- Models used
- Files created and modified
- Tests executed and their results
- Review findings
- Remaining issues
- Approximate model usage when available

**Never claim completion without verification.**

## 13. Language Agnosticism

These rules are reusable across different programming languages and project types. Where a rule references TypeScript-specific paths (e.g., `src/types/index.ts`), adapt the path and format to the project's actual technology stack. The principles — contract-first, worker isolation, structured handoffs, independent review, and verification chains — apply universally.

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


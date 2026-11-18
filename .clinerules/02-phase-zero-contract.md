# 02 — Phase 0: Contract-Driven Architecture

Before implementation, the orchestrator MUST complete Phase 0.

## Step 1 — Create the shared contract

Create and save `src/types/index.ts` before implementation.

It must define:
- Core data models and interfaces
- API request and response types
- Component props
- Shared enums and constants
- Validation-related types where applicable

Avoid duplicate or conflicting type definitions across workers.

## Step 2 — Create the task specification

Create `.agent_tasks/task_spec.json`.

Use this structure:

```json
{
  "version": "1.0",
  "project_name": "PROJECT_NAME",
  "contract_file": "src/types/index.ts",
  "tasks": [
    {
      "task_id": "TASK-001",
      "target_directory": "src/components/",
      "allowed_imports": [],
      "forbidden_directories": ["src/api/"],
      "required_files": [],
      "types_to_implement": [],
      "instructions": "Specific implementation instructions"
    }
  ]
}
```

## Step 3 — Validate before implementation

Before assigning implementation tasks:
- Confirm the contract file exists and is saved.
- Confirm the task specification is valid JSON.
- Ensure workers have non-overlapping directory ownership.
- Ensure dependencies and shared types are defined.
- Identify missing requirements or conflicting responsibilities.

## Step 4 — Release workers

Only after Phase 0 is complete may implementation begin.

- UI worker: owns `src/components/` only.
- API worker: owns `src/api/` only.
- Workers must use the shared contract.
- Workers must request shared contract changes rather than independently redefining types.

## Important

If the project does not use TypeScript, adapt the contract format to its actual technology stack instead of blindly creating TypeScript files.
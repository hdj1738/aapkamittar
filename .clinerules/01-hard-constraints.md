# 01 — Hard Constraints

These rules apply to every task. Do not violate them.

1. **No placeholders:** Never write `TODO`, `TBD`, placeholder implementations, mock implementations, or incomplete code as if the task were finished.
2. **No `any`:** Never use TypeScript's `any` type. Use proper types, generics, or `unknown` with appropriate narrowing.
3. **Contract first:** Never write implementation code inside `/src/components/` or `/src/api/` until `src/types/index.ts` has been created and saved.
4. **Respect file ownership:** Workers must only modify their explicitly assigned directories.
5. **No unauthorized changes:** Do not modify another worker's files. If a shared change is required, request an update through the orchestrator.
6. **No silent architecture changes:** Do not introduce dependencies, change architectural decisions, or restructure directories without approval.
7. **Verify before completion:** Run relevant checks and report actual results. Never claim tests passed unless they were run.
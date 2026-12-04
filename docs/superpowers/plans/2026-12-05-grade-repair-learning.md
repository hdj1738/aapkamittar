# Grade Repair & Self-Learning Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Repair the B- audit deductions (missing `TASK_02_API`, contract-blind UI, blocked macOS deployment) and extend the kit's learning loop in three verified steps, with every deliverable runnable by the user without the agent.

**Architecture:** Four independent work areas: (1) a real `src/` TypeScript workspace (contract-first API + UI) gated by `tsc --noEmit` and `node --test`; (2) an idempotent, user-run macOS provisioning script; (3) three sequential learning steps (QA/auditor prompts → read-only HTTP API → env-gated semantic retrieval); (4) one verification entry point covering Python and TypeScript. Lane tasks touch disjoint files; learning step 3 waits for step 1's engine changes.

**Tech Stack:** TypeScript 5.x + `node:http` + `node:test` (dev deps: typescript, @types/node, @types/react); Python orchestrator (stdlib + unittest); bash provisioning.

**Spec:** `docs/superpowers/specs/2026-12-05-grade-repair-learning-design.md`

## Global Constraints

- `src/**` imports types **only** from `src/types/index.ts` (the declared contract). No runtime npm dependencies; `typescript`/`@types/*` are dev-only.
- `src/package.json` pins `typescript ^5.9.3`; `npm ci` must produce a committed lockfile.
- Python lanes: ruff clean, `pyright orchestrator/` clean, full `unittest` suite green (exact counts recorded, never assumed from reports).
- Lessons remain **advisory only**: they may shape prompts, never policy, permissions, or the capability model.
- Embeddings are OFF by default (`LEARNING_EMBEDDING_MODEL` unset ⇒ byte-identical retrieval to today); failures fall back to token matching and log `learning_retrieval_fallback` (governance).
- Provisioning script: requires root (checks `EUID`), touches nothing in `--dry-run`, idempotent per item.
- Commit only the exact files each task lists (`git add <paths>`); never `git add -A` — the tree has unrelated uncommitted changes.

## Review Focus

| # | Input / condition | Expected behavior | Owning task |
|---|---|---|---|
| 1 | JSON-RPC body that is not valid JSON, or missing `jsonrpc`/`method`/`id` | `JsonRpcError` with `-32700` / `-32600` per contract `JsonRpcErrorCode`; never a stack trace or HTML 500 | Task 2 |
| 2 | `POST /api/policy/check` with a role string not in `AgentRole`, or a tier not in `PermissionTier` | unknown role ⇒ `PolicyDecision{allowed:false}` with reason (it's a decision, not a server error); malformed tier ⇒ 400 JSON error | Task 2 |
| 3 | A validated lesson reaching QA/auditor prompts | renders with the advisory "never overrides" banner, inside untrusted guidance framing; no permission/policy fields ever enter the block | Task 5 |
| 4 | `/api/lessons` read while a run holds `learning.db` open for write | `mode=ro` open; on lock/error the route returns a JSON error and the server stays alive; no write route exists | Task 6 |
| 5 | Provisioning script run twice, or after a partial earlier run | second run detects existing user/group/dir, makes no changes, exits 0 with a per-item report; `--dry-run` creates nothing (asserted in test) | Task 4 |

---

## Task 1: `src/` tooling baseline + contract hygiene

**Files:**
- Create: `src/package.json`, `src/tsconfig.json`
- Modify: `src/types/api.ts` (placeholder → generic), delete `src/types/user.ts` (a sentence, not a type — not part of the contract)

**Interfaces:**
- Consumes: nothing.
- Produces: scripts `typecheck` (`tsc --noEmit`), `build` (`tsc -p .`, outDir `dist`), `test` (`npm run build && node --test dist/`), `verify` (typecheck + build + test); `strict` tsconfig, `module: nodenext`, `jsx: react-jsx`, `outDir: dist`, `rootDir: .`; devDeps `typescript ^5.9.3`, `@types/node ^24.10.0`, `@types/react ^18.3.12`.

- [ ] **Step 1: Create `src/package.json` and `src/tsconfig.json`**

`{"name":"cat-src-workspace","private":true,"type":"module","scripts":{"typecheck":"tsc --noEmit","build":"tsc -p .","test":"npm run build && node --test dist/","verify":"npm run typecheck && npm run test"},"devDependencies":{"typescript":"^5.9.3","@types/node":"^24.10.0","@types/react":"^18.3.12"}}` — tsconfig: `strict: true`, `module: "nodenext"`, `moduleResolution: "nodenext"`, `jsx: "react-jsx"`, `outDir: "dist"`, `rootDir: "."`, `include: ["**/*.ts","**/*.tsx"]`, `exclude: ["dist","node_modules"]`.

- [ ] **Step 2: Install and lock**

Run: `cd src && npm install`
Expected: exit 0; `src/package-lock.json` created.

- [ ] **Step 3: Baseline typecheck — record the stub failures**

Run: `cd src && npm run typecheck`
Expected: fails listing `src/types/user.ts` (invalid syntax) and `src/types/api.ts` (`any`) plus the component stubs in Task 3's scope. This failure list is the evidence that the contract was unenforced.

- [ ] **Step 4: Contract hygiene (orchestrator-owned change)**

Replace `src/types/api.ts` content with `export interface ApiResponse<T> { data: T; error?: string; }` and delete `src/types/user.ts` (it contained only placeholder text and is imported nowhere — verified by grep before deleting; record the grep in the handoff).

- [ ] **Step 5: Re-run typecheck — only Task-3 stubs may remain red**

Run: `cd src && npm run typecheck`
Expected: only `src/components/*` failures remain (Task 3 removes them).

- [ ] **Step 6: Commit**

```bash
git add src/package.json src/package-lock.json src/tsconfig.json src/types/api.ts
git rm --cached src/types/user.ts 2>/dev/null; rm -f src/types/user.ts
git commit -m "feat(src): add TS tooling baseline and contract hygiene"
```

## Task 2: `src/api/` — TASK_02_API (contract-first REST + JSON-RPC)

**Depends on:** Task 1.
**Files:**
- Create: `src/api/routing.ts`, `src/api/policy.ts`, `src/api/rpc.ts`, `src/api/fixtures.ts`, `src/api/server.ts`, `src/api/api.test.ts`
- Modify: none (contract untouched).

**Interfaces:**
- Consumes: `src/types/index.ts` — `Agent`, `AgentRole`, `Task`, `ModelUsage`, `PermissionTier`, `PolicyDecision`, `JsonRpcRequest`, `JsonRpcResponse`, `JsonRpcError`, `JsonRpcErrorCode`, `RPC_VERSION`, `TaskComplexity`.
- Produces: `createServer(): http.Server` in `server.ts` (listens on `127.0.0.1`, port from `process.env.PORT ?? 8787`); `checkPolicy(role: string, tier: string, action: string): PolicyDecision` in `policy.ts`; `dispatchRpc(body: unknown): JsonRpcResponse` in `rpc.ts`.

- [ ] **Step 1: Write the failing tests (`src/api/api.test.ts`)**

Test names and assertions (all assert against contract types):
- `health route returns ok` → `GET /api/health` body `{ "status": "ok" }`.
- `agents route returns eight contract Agents` → each item has `role` that is a value of `AgentRole`; array length 8, one per enum member.
- `tasks route returns contract Tasks with valid statuses` → every item matches `Task` (fields present; `completion_status` in the four union values).
- `model-usage route returns contract ModelUsage` → `task_complexity` ∈ `TaskComplexity`, `cost_usd` ≥ 0, `tokens_used` ≥ 0.
- `policy check allows system role on tier 1 and denies guest` → `POST /api/policy/check` `{"role":"orchestrator","tier":"tier_1","action":"write"}` ⇒ `allowed: true`; role `"guest"` (not an `AgentRole` value) ⇒ `{allowed:false, reason non-empty}`.
- `policy check rejects malformed tier with 400` → body `{"role":"orchestrator","tier":"nope","action":"x"}` ⇒ status 400 and JSON `{"error": ...}`.
- `rpc ping returns pong` → `POST /api/rpc` `{"jsonrpc":"2.0","method":"ping","id":1}` ⇒ `result === "pong"`, `id === 1`, `jsonrpc === RPC_VERSION`.
- `rpc unknown method returns METHOD_NOT_FOUND` ⇒ `error.code === -32601` (`JsonRpcErrorCode.METHOD_NOT_FOUND`).
- `rpc malformed body returns PARSE_ERROR` ⇒ body `"}{"` ⇒ `error.code === -32700`.
- `rpc missing fields returns INVALID_REQUEST` ⇒ `{"jsonrpc":"2.0","id":1}` ⇒ `error.code === -32600`.
- `unknown route returns 404 JSON` and `wrong method returns 405 JSON`.

- [ ] **Step 2: Run tests, verify they fail**

Run: `cd src && npm test`
Expected: FAIL (module `../api/server` missing).

- [ ] **Step 3: Implement the four modules**

- `routing.ts`: tiny typed router — `route(method: string, path: string): {handler} | null`, splitting path into segments; no dependency on URL globbing beyond the fixed route table.
- `policy.ts`: `checkPolicy` as produced above. Deterministic rule: `tier_1` and `tier_2` actions allowed for roles `orchestrator` and `system_architect`; all other role/tier combinations `allowed:false` with a reason naming the tier; unknown role string ⇒ `allowed:false`, reason `"unknown role"`.
- `rpc.ts`: `dispatchRpc(body: unknown): JsonRpcResponse` — methods `ping` ⇒ `"pong"`, `policy.check` (params `{role,tier,action}`) ⇒ `PolicyDecision`; JSON parse failure ⇒ `-32700`; missing/invalid `jsonrpc`/`method`/`id` ⇒ `-32600`; unknown method ⇒ `-32601`; ids echo back as given.
- `fixtures.ts`: contract-typed fixtures — 8 `Agent`s (one per `AgentRole`), 3 `Task`s (statuses `completed`/`in_progress`/`blocked`), 3 `ModelUsage` rows, exported typed consts.
- `server.ts`: `node:http` server on `127.0.0.1`; JSON body parse with size cap; responses `{...}` JSON with `content-type: application/json`; error envelope `{ "error": string, "status": number }` (matches the repo's `orchestrator/api.py` style); unknown route 404, wrong method 405.

- [ ] **Step 4: Run tests, verify they pass; typecheck clean**

Run: `cd src && npm test && npm run typecheck`
Expected: PASS + exit 0.

- [ ] **Step 5: Smoke-run the server**

Run: `cd src && (PORT=8791 node dist/api/server.js &) && sleep 1 && curl -s 127.0.0.1:8791/api/health && curl -s -X POST 127.0.0.1:8791/api/rpc -d '{"jsonrpc":"2.0","method":"ping","id":1}' && pkill -f "dist/api/server.js"`
Expected: `{"status":"ok"}` and a JSON-RPC `pong` response. Paste output in the handoff.

- [ ] **Step 6: Commit**

```bash
git add src/api src/tsconfig.json
git commit -m "feat(src): implement TASK_02_API contract-first REST and JSON-RPC"
```

## Task 3: `src/components/` — contract-typed UI

**Depends on:** Task 1.
**Files:**
- Create: `src/components/taskListLogic.ts`, `src/components/modelUsageLogic.ts`, `src/components/TaskList.tsx`, `src/components/ModelUsageTable.tsx`, `src/components/taskListLogic.test.ts`, `src/components/modelUsageLogic.test.ts`
- Delete: `src/components/UserCard.tsx`, `src/components/TestComponent.tsx`
- Modify: `src/components/Counter.tsx`

**Interfaces:**
- Consumes: `src/types/index.ts` — `Task`, `TaskListProps`, `ModelUsage`, `ModelUsageTableProps`, `TaskComplexity`, `ComponentProps`.
- Produces: `TaskList(props: TaskListProps & ComponentProps)` and `ModelUsageTable(props: ModelUsageTableProps & ComponentProps)` components; `nextStatuses(current: Task["completion_status"]): Task["completion_status"][]`; `formatTaskStatus(status: Task["completion_status"]): string`; `totalTokens(usage: ModelUsage[]): number`; `totalCost(usage: ModelUsage[]): number`; `formatUsd(n: number): string`; `Counter(props: ComponentProps)`.

- [ ] **Step 1: Write the failing tests**

`src/components/taskListLogic.test.ts`:
- `nextStatuses` from `pending` ⇒ `["in_progress","blocked"]`; from `in_progress` ⇒ `["completed","blocked"]`; from `blocked` ⇒ `["in_progress"]`; from `completed` ⇒ `[]`.
- `formatTaskStatus("in_progress")` ⇒ `"In progress"`.
`src/components/modelUsageLogic.test.ts`:
- `totalTokens` and `totalCost` sum over three fixtures; `formatUsd(1.5)` ⇒ `"$1.50"`, `formatUsd(0)` ⇒ `"$0.00"`.

- [ ] **Step 2: Run tests, verify they fail**

Run: `cd src && npm test`
Expected: FAIL (logic modules missing).

- [ ] **Step 3: Implement logic + components**

- `taskListLogic.ts` / `modelUsageLogic.ts`: the pure functions above (exact signatures).
- `TaskList.tsx`: renders `<ul>` of tasks; each row shows `task_id`, `assigned_agent`, current status via `formatTaskStatus`, and one button per `nextStatuses(status)` calling `props.onTaskStatusChange(task.task_id, next)`. Accepts and forwards `ComponentProps` (`className`, `id`, `ariaLabel`).
- `ModelUsageTable.tsx`: renders a `<table>` with columns model/provider/complexity/tokens/cost, a totals row using `totalTokens`/`totalCost`, and cell text via `formatUsd`. Forwards `ComponentProps`.
- `Counter.tsx`: keeps the counting behavior; props type `ComponentProps` with `className` applied to the wrapper.

- [ ] **Step 4: Delete the stubs, run tests + typecheck**

Delete `UserCard.tsx` and `TestComponent.tsx` (placeholder text, imported nowhere — grep-verified).
Run: `cd src && npm test && npm run typecheck`
Expected: PASS + exit 0 with zero remaining red files.

- [ ] **Step 5: Commit**

```bash
git add src/components
git rm -f src/components/UserCard.tsx src/components/TestComponent.tsx
git commit -m "feat(src): contract-typed TaskList and ModelUsageTable; drop stubs"
```

## Task 4: macOS deployment provisioning (user-executed, agent-written)

**Files:**
- Create: `tools/provision_macos.sh`, `tools/launchd/mcp_governance.launchd.plist.template`, `docs/deployment-macos.md`, `tools/tests/test_provision_dryrun.sh`

**Interfaces:**
- Consumes: `COMPLETION_STATUS` (the blocker list), `mcp_governance/manifest.json` (socket paths/users if it names them — implementer greps for the eight usernames before hardcoding).
- Produces: `./tools/provision_macos.sh [--dry-run] [--socket-dir DIR] [--gid GID]`; exit 0 on success/idempotent re-run, non-zero on a real failure with a per-item report; `--dry-run` prints every planned command and executes nothing.

- [ ] **Step 1: Write the failing test (`tools/tests/test_provision_dryrun.sh`)**

Assertions: (a) `bash -n tools/provision_macos.sh` exits 0; (b) `./tools/provision_macos.sh --dry-run` exits 0; (c) its output contains all eight usernames, the group name, the socket dir, and the word `launchd`; (d) after dry-run, `id -u mcp_orchestrator` still fails (user not created) and the socket dir does not exist; (e) running dry-run twice produces identical output (idempotent plan).

- [ ] **Step 2: Run the test, verify it fails**

Run: `bash tools/tests/test_provision_dryrun.sh`
Expected: FAIL (script missing).

- [ ] **Step 3: Implement the script**

- Root guard: unless `--dry-run`, require `EUID -eq 0`, else print the exact `sudo` command and exit 1.
- `ensure_group`: create `mcp_agents` with GID from `--gid` (default 10000) via `dseditgroup -o create` if `dscl . -read /Groups/mcp_agents` fails; else log "exists".
- `ensure_user name`: `sysadminctl -addUser "$name" -shell /usr/bin/false -home /var/empty` if `id -u "$name"` fails; then `dseditgroup -o edit -a "$name" -t user mcp_agents` (idempotent).
- `ensure_dir`: `install -d -m 0750 -o root -g mcp_agents "$SOCKET_DIR"` (default `/var/run/mcp_governance`).
- Launchd: install `tools/launchd/mcp_governance.launchd.plist.template` (with `{{SOCKET_DIR}}`/`{{GROUP}}` placeholders, sed-substituted) to `/Library/LaunchDaemons/mcp_governance.launchd.plist`; never overwrite silently — diff, back up, then install.
- Every action echoes `[done]`/`[skip]`/`[plan]` lines; a final summary table; an audit line appended to stdout only (never to a privileged path from an unprivileged run).
- `docs/deployment-macos.md`: prerequisites, exact `sudo ./tools/provision_macos.sh` command, post-checks (`dscl . -list /Users | grep ^mcp_`, `ls -ld /var/run/mcp_governance`, `launchctl print system/mcp_governance`), the LiteLLM free-tier API key note, and what to paste back so the orchestrator can update `COMPLETION_STATUS`.

- [ ] **Step 4: Run the test, verify it passes**

Run: `bash tools/tests/test_provision_dryrun.sh && shellcheck tools/provision_macos.sh 2>/dev/null || true`
Expected: PASS (shellcheck advisory only).

- [ ] **Step 5: Commit**

```bash
git add tools/provision_macos.sh tools/launchd tools/tests docs/deployment-macos.md
git commit -m "feat(deploy): idempotent macOS provisioning script with dry-run"
```

## Task 5: Learning step 1 — validated lessons reach QA and the auditor

**Files:**
- Modify: `orchestrator/supervisor.py` (`_retrieve_lessons` + `_run_qa` + `_run_auditor`), `orchestrator/learning/engine.py` (`retrieve`, `render_lessons`), `orchestrator/learning/models.py` (`Application`), `orchestrator/learning/store.py` (additive migration)
- Modify: `tests/test_learning_loop.py` (extend), create `tests/test_learning_roles.py`

**Interfaces:**
- Consumes: existing `LearningEngine.retrieve(task, run_id)`, `render_lessons(matches)`, `record_outcomes(run_id, state, rework_total, rejected)`; `_run_qa(...)` at `supervisor.py:1622`, `_run_auditor(...)` at `:1690`.
- Produces: `retrieve(task: str, run_id: str, role: str = "planner")` — `role` recorded on every `Application` row (existing rows default `"planner"` via additive store migration); `render_lessons(matches, role: str = "planner") -> str` — same advisory body, role-specific banner; new `Supervisor._advisory_for(run_id: str, task: str, log: EventLog, role: str) -> str` reusing `_retrieve_lessons`'s error handling.

- [ ] **Step 1: Write the failing tests**

`tests/test_learning_roles.py`:
- `retrieve records the requested role` — engine seeded with one validated lesson; `retrieve("task text", "run_x", role="qa_engineer")`; assert the recorded application row has `role == "qa_engineer"`; same call without `role` ⇒ `"planner"`.
- `render banner changes per role` — `render_lessons(matches, "code_auditor")` output contains `"advisory"` and `"never overrides"`; `"qa_engineer"` similarly; planner banner unchanged from today's text.
- `qa prompt includes the advisory block` — run supervisor against a temp state dir with a validated lesson; assert the QA prompt passed to the QA model contains the lesson id and the advisory banner (use the existing test harness pattern from `tests/test_learning_loop.py`; stub the model call).
- `auditor prompt includes the advisory block` — same for `_run_auditor`.
- `lessons never carry policy fields` — the rendered block contains none of `allowed`, `tier`, `permission` as data keys (string check on the JSON-ish block).
- Regression: the existing end-to-end planner test in `tests/test_learning_loop.py` still passes.

- [ ] **Step 2: Run tests, verify they fail**

Run: `.venv/bin/python -m unittest tests.test_learning_roles -v`
Expected: FAIL (`role` not accepted / prompts lack the block).

- [ ] **Step 3: Implement**

- `models.py`: add `role: str = "planner"` to `Application`; store schema for `learning_lesson_applications` gains `role TEXT NOT NULL DEFAULT 'planner'` (additive migration in `store.py`'s existing migration path, following the repo's existing `_migrate` pattern).
- `engine.py`: `retrieve(..., role="planner")` passes role into the recorded application; `render_lessons(matches, role="planner")` swaps the banner line per role (body unchanged).
- `supervisor.py`: `_retrieve_lessons(run_id, task, log, role="planner")`; add `_advisory_for(run_id, task, log, role)`; in `_run_qa` and `_run_auditor`, obtain `self._advisory_for(..., role="qa_engineer"|"code_auditor")` and append it to the prompt inside the existing untrusted-guidance framing.

- [ ] **Step 4: Run tests + the full learning suite + ruff**

Run: `.venv/bin/python -m unittest tests.test_learning_roles tests.test_learning_loop -v && .venv/bin/ruff check orchestrator/ tests/`
Expected: PASS + clean.

- [ ] **Step 5: Update `docs/learning.md`**

Remove the "Lessons do not yet feed the QA or auditor prompts" bullet from "Not implemented yet"; adjust the Apply section to name the three consumers (planner, qa_engineer, code_auditor).

- [ ] **Step 6: Commit**

```bash
git add orchestrator/learning orchestrator/supervisor.py tests/test_learning_roles.py tests/test_learning_loop.py docs/learning.md
git commit -m "feat(learning): validated lessons advise QA and the auditor, not only planning"
```

## Task 6: Learning step 2 — read-only HTTP API for lessons

**Depends on:** Task 1 only (files disjoint from Task 5). May run in parallel with Task 5.
**Files:**
- Create: `orchestrator/learning/query.py`, `tests/test_learning_api.py`
- Modify: `orchestrator/api.py`

**Interfaces:**
- Consumes: `orchestrator/replay.py:connect_readonly` pattern (read-only URI open), `ReplayRequestHandler` auth/JSON helpers in `orchestrator/api.py`; the learning store schema (`learning_lessons`, `learning_lesson_events`).
- Produces: `LearningQuery(db_path)` with `lessons(status: Optional[str] = None) -> List[Dict]` (filters `LessonStatus`), `lesson(lesson_id: str) -> Optional[Dict]` (includes event history), `counts() -> Dict[str,int]`; routes `GET /api/lessons`, `GET /api/lessons/{lesson_id}` on the existing bearer-authed read-only API; the server bootstrap resolves the learning db path next to the replay db (env `ORCHESTRATOR_LEARNING_DB` override, default `<state_dir>/learning.db`).

- [ ] **Step 1: Write the failing tests (`tests/test_learning_api.py`)**

Following `tests/test_api.py`'s server-harness pattern:
- `lessons route lists lessons and filters by status` — temp `learning.db` seeded via the existing store API with one proposed and one validated lesson; `GET /api/lessons` returns both; `?status=validated` returns one.
- `lesson route returns history` — `GET /api/lessons/{id}` includes the `learning_lesson_events` transition rows.
- `unknown lesson returns 404 JSON`.
- `read-only connect is enforced` — opening the db through `LearningQuery` with a second connection holding a write lock returns a JSON error and the server stays up (no crash; assert a `502`/`503`-class JSON error response, not a stack trace).
- `bearer auth unchanged` — with `ORCHESTRATOR_API_TOKEN` set, no token ⇒ 401.
- No `POST`/`PUT`/`DELETE` route exists for lessons (assert 405 on `POST /api/lessons`).

- [ ] **Step 2: Run tests, verify they fail**

Run: `.venv/bin/python -m unittest tests.test_learning_api -v`
Expected: FAIL (routes/module missing).

- [ ] **Step 3: Implement `learning/query.py` and the routes**

- `query.py`: `learning_readonly(path)` opening `file:...?mode=ro` (same discipline as `replay.py`); `LearningQuery` methods as produced above; dict payloads contain only lesson fields, never observation payloads.
- `api.py`: two `GET` routes in the existing `_dispatch`, service constructed alongside `ReplayService` in the server bootstrap; unknown id ⇒ `self._error(404, ...)`.

- [ ] **Step 4: Run tests + api suite + ruff**

Run: `.venv/bin/python -m unittest tests.test_learning_api tests.test_api -v && .venv/bin/ruff check orchestrator/`
Expected: PASS + clean.

- [ ] **Step 5: Update `docs/learning.md` and the API docs**

Remove the "no HTTP API for lessons" bullet; add the two routes to the read-only route list (`docs/learning.md` "Persistence and access" or the observability API docs — implementer picks the file that already lists `/api/runs` routes).

- [ ] **Step 6: Commit**

```bash
git add orchestrator/learning/query.py orchestrator/api.py tests/test_learning_api.py docs/learning.md
git commit -m "feat(learning): read-only HTTP API for lessons"
```

## Task 7: Learning step 3 — semantic retrieval, env-gated, never authoritative

**Depends on:** Task 5 (shares `engine.retrieve` and the store).
**Files:**
- Create: `orchestrator/learning/embeddings.py`, `tests/test_learning_embeddings.py`
- Modify: `orchestrator/learning/engine.py` (retrieval ranking), `orchestrator/learning/store.py` (additive `learning_embeddings` table), `litellm/routing.py` (only if no embedding call exists — add `litellm_embedding(**params)` sibling to `litellm_completion`)

**Interfaces:**
- Consumes: `LearningEngine.retrieve` (post-Task-5 signature), `litellm/routing.py` provider resolution.
- Produces: `embed_texts(texts: List[str], model: Optional[str]) -> Optional[List[List[float]]]` (None ⇒ caller falls back); `rank_lessons(query: str, candidates: List[Tuple[Lesson, float]], embeddings: Optional[...]) -> List[Tuple[Lesson, float]]` — pure, deterministic, tie-break by `lesson_id`; config from env: `LEARNING_EMBEDDING_MODEL` (unset ⇒ feature off), `LEARNING_EMBEDDING_THRESHOLD` (default `0.72`), timeout 10s; store table `learning_embeddings(text_hash PRIMARY KEY, vector_json, model, created_at)`.

- [ ] **Step 1: Write the failing tests (`tests/test_learning_embeddings.py`)**

- `feature off by default` — with no env var, `rank_lessons` output equals the legacy token-overlap ordering (assert identical order and scores on a fixed fixture).
- `semantic ranking respects the threshold` — with fake vectors, a lesson below `0.72` similarity is excluded, one above is kept.
- `provider failure falls back and logs` — monkeypatched `embed_texts` returning `None` ⇒ retrieval equals legacy ordering and the run event `learning_retrieval_fallback` is emitted (assert via the engine's event sink hook or the supervisor path used by `tests/test_learning_loop.py`).
- `cache reuse` — second `embed_texts` call for the same text hits `learning_embeddings` (assert the provider call count is 1).
- `only validated lessons are ever returned` — mixed proposed/validated store, embeddings on ⇒ result contains only validated ids.

- [ ] **Step 2: Run tests, verify they fail**

Run: `.venv/bin/python -m unittest tests.test_learning_embeddings -v`
Expected: FAIL (module missing).

- [ ] **Step 3: Implement**

- `embeddings.py`: gateway call through the same `litellm` client shape as `litellm/routing.py` (add `litellm_embedding` only if absent); timeout + broad except ⇒ `None`; cosine helper.
- `engine.py`: in `retrieve`, if semantic enabled and embeddings resolve, rank validated candidates by `max(token_score, cosine)` with the threshold floor on cosine; identical legacy path otherwise; any failure ⇒ fallback + `learning_retrieval_fallback` warning (never fails retrieval).
- `store.py`: additive `learning_embeddings` migration following the existing `_migrate` pattern.

- [ ] **Step 4: Run tests + learning suites + ruff + pyright**

Run: `.venv/bin/python -m unittest tests.test_learning_embeddings tests.test_learning_loop -v && .venv/bin/ruff check orchestrator/ && .venv/bin/pyright orchestrator/learning/`
Expected: PASS + clean.

- [ ] **Step 5: Update `docs/learning.md`**

Replace the "No retrieval by semantic similarity" bullet with the opt-in description (env vars, fallback rule, default off).

- [ ] **Step 6: Commit**

```bash
git add orchestrator/learning litellm/routing.py tests/test_learning_embeddings.py docs/learning.md
git commit -m "feat(learning): opt-in semantic lesson retrieval via the LiteLLM gateway"
```

## Task 8: One verification entry point + docs (orchestrator-executed, mechanical)

**Depends on:** Tasks 1–7 committed.
**Files:**
- Modify: `verify.sh`, `README.md`, `COMPLETION_STATUS` (only to restate what remains blocked — the deployment status itself changes after the user runs Task 4's script with sudo, outside this plan).

**Interfaces:**
- Consumes: everything above.
- Produces: `./verify.sh` gains a `src/` lane; README gains "How to verify" (three commands: Python, TypeScript, deployment); `npm run verify` inside `src/`.

- [ ] **Step 1: Extend `verify.sh`**

After the unit-tests section, add: if `command -v npm` and `src/package.json` exist ⇒ `(cd src && npm ci --silent && npm run verify) || status=1`; also add `src/node_modules` and `src/dist` to the gitleaks/ruff scan exclusions (follow the existing `EXCLUDE` variable).

- [ ] **Step 2: README "How to verify"**

Three commands with prerequisites: (1) Python: `.venv/bin/pip install -r requirements-dev.txt` (+ gitleaks) then `./verify.sh`; (2) TypeScript: `cd src && npm ci && npm run verify`; (3) Deployment: `sudo ./tools/provision_macos.sh` after reading `docs/deployment-macos.md`.

- [ ] **Step 3: Full verification, evidence captured**

Run: `./verify.sh` — expected exit 0 with every section green and the exact unittest count printed; then `cd src && npm run verify` — expected exit 0.

- [ ] **Step 4: Commit**

```bash
git add verify.sh README.md COMPLETION_STATUS
git commit -m "chore(verify): one command verifies Python and TypeScript lanes"
```

## Execution order

- **Phase A:** Task 1, then in parallel — Task 2, Task 3, Task 4, Task 5, Task 6 (disjoint files).
- **Phase B:** Task 7 (after Task 5).
- **Phase C:** Task 8; then the orchestrator's final reconciliation: full `./verify.sh` + `src` lane + dry-run + a fresh reviewer pass over the whole diff.
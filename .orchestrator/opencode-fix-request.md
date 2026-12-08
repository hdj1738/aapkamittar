# Fix request from Cursor (inspect-and-flag pass, 2026-12-07)

You are OpenCode working in `/Users/jadiya/Downloads/cat` (CAT multi-agent kit).
The human (CS) asked Cursor to inspect why the application cannot be run properly, then to **send this list to you and ask you to fix it**.

Do the work in this repo. Prefer the smallest change that unblocks running. Do not rebuild the kit. Do not rewrite history. Do not commit unless the human later asks.

## What already works (do not “fix” these)

- `.venv` Python 3.14, `.env` has Groq + matching LiteLLM keys.
- `./tools/gateway.sh status` → healthy; live `simple-fast` chat completion returned OK.
- `.venv/bin/python -m orchestrator doctor` → gateway ok (launcher unavailable is expected until OS provisioning).
- `.venv/bin/python tools/mock_run.py --workers 2` → COMPLETED / verified_success.
- `cd src && npm run verify` → 25 tests pass.
- Ollama is running (`qwen2.5-coder:7b`, `nomic-embed-text`).

## Fix these (ranked)

### 1. Broken Cat Clicker demo (MUST)

README / liverun still say the site is `src/components/site/index.html`.
On disk that directory only has `app.js` and `styles.css`. **`index.html` is missing.**
The real showcase lives at `frontend/src/site/` and must be served over HTTP from `frontend/src` (`file://` breaks ES module imports).

Do both:
- Restore a working `src/components/site/index.html` that matches `app.js` / `styles.css` (Cat Clicker: heading, subtitle, Fast/Governed/Audited, Count button, Clicks: 0).
- Update README (and any other docs that still point at the old path as the only way) so the showcase command is documented:

```bash
cd frontend/src
python3 -m http.server 8055
# open http://127.0.0.1:8055/site/index.html
```

### 2. No single “how do I run this” path (MUST)

Root has no `npm start` / `python app.py`. Add a short **Run** section at the top of README (keep existing detail below) that names the four real entry points:

| Goal | Command |
|---|---|
| Live agents | `./tools/gateway.sh start` then `.venv/bin/python -m orchestrator run "…"` |
| Dashboard | `.venv/bin/python -m orchestrator dashboard` (macOS GUI / Terminal.app; Tkinter, not a browser) |
| Offline demo | `.venv/bin/python tools/mock_run.py --workers 2` |
| Showcase site | HTTP server from `frontend/src` as above |

Note that `/health` without the LiteLLM master key returns 401; health checks must use `/health/liveliness` (as `tools/gateway.sh` already does).

### 3. GENERIC_PROJECT Phase 0 spec hijacks every live run (MUST)

`.agent_tasks/task_spec.json` is always loaded when present. Current content is a generic UI+API split (`GENERIC_PROJECT`, `src/components/` vs `src/api/`). Every `orchestrator run` in this workspace is steered at those folders even if the user asked for something else.

Fix so a normal demo/run is not forced through that generic spec. Prefer:
- Keep a **sample** spec (e.g. `.agent_tasks/task_spec.example.json`) and stop using the generic file as the live gate for this kit’s own workspace, **or**
- Replace the live spec with one that matches the actual kit (orchestrator + optional src demo) and does not invent TASK_02_API for unrelated prompts.

Do not weaken `orchestrator/phase0.py` for other workspaces. When a spec **is** declared it must still be a hard gate.

### 4. `opencode.json` hardcoded absolute path (MUST)

```json
"command": ["/bin/bash", "/Users/jadiya/Downloads/cat/launch_proxy_test.sh"]
```

Make this portable (relative to the project, or a wrapper that resolves its own directory). `launch_proxy_test.sh` already `cd`s to its script dir.

### 5. `src/` is not runnable as an app (SHOULD)

`src/package.json` has no `start` script and no `react` runtime (only `@types/react`). `Counter.tsx` typechecks but cannot boot. Add a documented way to run the **JSON API** (`src/api/server.ts` → `127.0.0.1:8787`) after `npm run build`, e.g. a `start` script that runs the compiled server. Do **not** add a React bundler unless you can do it with zero new architecture (the kit’s rule: no silent new deps). If React cannot run without a bundler, document that `src/components` is typecheck-only and the clickable demo is the static site.

### 6. Stale docs that cause “I followed the instructions and it failed” (SHOULD)

Reconcile without rewriting history:
- `CHECKLIST.md` still says Phase 0 is not a hard gate and `src/types` is unguarded. Both are implemented (`orchestrator/phase0.py`, `mcp_governance/manifest.json` governance_paths includes `src/types/`).
- `docs/human-tasks.md` §10 contradicts §9 about supervisor pause on human assignments.
- `liverun.md` remaining issues #2 / #5 / #8 are partly closed (`--detach`, phase0 gate, types governance). Mark them closed-with-pointer, keep real remaining holes.
- Dashboard/observer: document they need a GUI session; `ORCHESTRATOR_OBSERVER=0` to disable the popup.

### 7. Live-run landmines to mitigate in code/docs (SHOULD, no provider-account work)

- Groq free tier ~8k TPM; context_char_limit is 12000 because AGENTS.md eats the budget. Document: prefer Ollama fallback, or `ORCHESTRATOR_CONTEXT_CHARS`, and that a 429 is quota not a dead kit.
- Human approval for interceptor grants is **in-process**. CLI/dashboard HITL cannot inject a grant into a running interceptor. Document the actual grant channel (`MCP_APPROVAL_*` / interceptor env) and that a governance write (`src/types/`, manifest, deletes) will stall without it. Do not pretend `orchestrator hitl approve` unblocks a live interceptor process unless you actually wire that (hard; only do it if you can do it safely with tests).

## Do NOT do (human / OS only)

- `sudo ./tools/provision_macos.sh` (mcp_* users, `/var/run/mcp_governance`, launchd). Document as optional; `doctor` already reports launcher unavailable and uses trusted orchestration metadata.
- Spend Groq quota on a full live website run unless you already have a tight smoke (one small `simple-fast` call is enough).
- Force-push, amend published history, commit secrets, install Cline, add torch unless already gated.

## Verify before you stop

```bash
./tools/gateway.sh status
.venv/bin/python -m orchestrator doctor
.venv/bin/python tools/mock_run.py --workers 2
cd src && npm run verify
# restore/check Cat Clicker:
test -f src/components/site/index.html
# if you touch Python:
.venv/bin/python -m unittest discover -s tests -p "test_*.py"
```

Report: files changed, commands run, what you did **not** fix (OS provisioning, Groq TPM, Tk GUI).

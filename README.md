# Multi-Agent Development Kit

A bounded, contract-driven multi-agent orchestration runtime with MCP governance
and a LiteLLM model gateway. The orchestrator plans work, assigns roles, runs
workers, verifies through QA and an independent auditor, and writes a report.

## Status

**Verified end-to-end against live models** *(historical evidence, not
re-run)*. A real run of the orchestrator — planner → worker → QA → auditor →
report, through the LiteLLM gateway — built a static website and completed with
verdict `verified_success`: `TASK-20261126100256-5AD98C`. That run needs model
credentials and a running gateway, so it has not been reproduced since. See
[`liverun.md`](liverun.md) for the full monitored report, and
[`.orchestrator/reports/`](.orchestrator/reports/) for runtime-generated reports.

The offline mock path is also verified. The OpenCode MCP launcher path works
for the handshake but needs OS provisioning for full process isolation; see
[Known limitations](#known-limitations). This is a working prototype, not a
production deployment.

## Run

A quick-start guide to the four real entry points for this kit:

| Goal | Command |
|---|---|
| Live agents | `./tools/gateway.sh start` then `.venv/bin/python -m orchestrator run "…"` |
| Dashboard | `.venv/bin/python -m orchestrator dashboard` (macOS GUI / Terminal.app; Tkinter, not a browser) |
| Offline demo | `.venv/bin/python tools/mock_run.py --workers 2` |
| Showcase site | `cd frontend/src && python3 -m http.server 8055` → http://127.0.0.1:8055/site/index.html |

Note that `/health` without the LiteLLM master key returns 401; health checks use the unauthenticated liveliness endpoint at `/health/liveliness` (as `tools/gateway.sh` already does).

## How to verify

Three commands, no agent needed — run whichever is relevant to the change:

```bash
# 1. Python runtime, governance, dashboard, tests (prereq: .venv + tooling)
.venv/bin/pip install -r requirements-dev.txt   # once; + gitleaks, see file
./verify.sh                                      # ruff, pyright, bandit, gitleaks, unittest, src/ lane

# 2. src/ TypeScript workspace: contract-first API and UI (prereq: Node/npm)
cd src && npm ci && npm run verify               # tsc --noEmit + build + node --test

# 3. macOS deployment provisioning (prereq: sudo; preview first with --dry-run)
./tools/provision_macos.sh --dry-run             # plan only, changes nothing
sudo ./tools/provision_macos.sh                  # apply, then re-run to confirm idempotence
```

`verify.sh` runs the `src/` lane automatically when `npm` is available; the
provisioning script's test is `bash tools/tests/test_provision_dryrun.sh`. See
[`docs/deployment-macos.md`](docs/deployment-macos.md) for what the provisioning
creates and [`docs/learning.md`](docs/learning.md) for the self-learning loop
(planner/QA/auditor prompts, read-only lessons API, opt-in semantic retrieval).

## Layout

| Path | Purpose |
|---|---|
| `orchestrator/` | Runtime, planner, supervisor, governed tools, state, reports, dashboard |
| `orchestrator/eventtypes.py` | Event taxonomy: categories, statuses, human-readable labels |
| `orchestrator/replay.py` | Read-only replay service over the recorded state database |
| `orchestrator/api.py` | Read-only HTTP replay API (standard library only) |
| `orchestrator/hitl/` | Human-in-the-loop approval control plane (requests, decisions, pause/resume gate) |
| `orchestrator/conflict_detection/` | File ownership registry, conflict detector, integration gate |
| `orchestrator/dashboard_report.py` | Per-agent moment-by-moment activity and the Markdown replay report |
| `orchestrator/dashboard_ui.py` | Pink-themed replay tab: filters, debugger, activity tree, export |
| `orchestrator/dashboard_debugger.py` | Playback, search, jump-to-event and state reconstruction logic |
| `orchestrator/dashboard_hitl.py` | Read-only approval snapshot + decisions through the HITL subsystem |
| `orchestrator/dashboard_hitl_ui.py` | The dashboard's human-in-the-loop tab |
| `orchestrator/observer.py` | Live Agent Observer state, translation, naming, single-instance guard |
| `orchestrator/observer_ui.py` | The observer popup window |
| `orchestrator/agent_flow.py` | Agent flow graph data (recorded relationships only) |
| `orchestrator/dashboard_flow_ui.py` | Agent flow visualizer tab |
| `orchestrator/file_activity.py` | File activity from events + read-only Git inspection |
| `orchestrator/dashboard_files_ui.py` | File activity explorer tab |
| `orchestrator/run_report.py` | The end-of-run report the operator keeps |
| `orchestrator/learning/` | Evidence-based learning core: lessons, cognitive memory (episodes/experiences), interfaces, registry |
| `orchestrator/webui/` | Read-only web UI: local assets plus the cognitive-core JSON routes it renders |
| `mcp_governance/` | Permission manifest, interceptor, stdio proxy, trusted launcher |
| `litellm/` | Gateway aliases, routing policy, validation |
| `tests/` | Governance, launcher, proxy, orchestrator, dashboard, HITL and conflict tests |
| `tools/gateway.sh` | Supervised LiteLLM launcher (`start`/`stop`/`status`/`run`) |
| `tools/mock_run.py` | Offline 2/3-worker demo |
| `liverun.md` | Monitored live-run report: findings, fixes, remaining issues |
| `.orchestrator/` | Runtime database and reports (created on first run) |
| `src/` | Small demo workspace, not the orchestration core |
| `src/components/site/` | Cat Clicker demo (static: index.html + app.js + styles.css). Richer showcase at `frontend/src/site/` served over HTTP (ES modules don't work over file://) |

## Requirements

- Python 3.11+ (the checked-in `.venv` uses Python 3.14)
- Tkinter for the popup dashboard (included with the macOS Python build)
- Git
- **Optional:** [Ollama](https://ollama.com) for the local fallback tier
- **Optional:** a free-tier NVIDIA NIM key (build.nvidia.com, NVIDIA_API_KEY) for the primary tier

Install runtime dependencies into a virtual environment:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

## Configuration

Copy the template and fill in local values:

```bash
cp .env.example .env
# edit .env
set -a; source .env; set +a
```

| Variable | Purpose | Required? |
|---|---|---|
| `NVIDIA_API_KEY` | Provider key for the NVIDIA NIM aliases in `litellm/config.yaml` | For the hosted tier |
| `LITELLM_MASTER_KEY` | Local LiteLLM gateway authentication | Yes |
| `LITELLM_API_KEY` | Key the orchestrator sends to LiteLLM; normally equal to the master key | Yes |
| `ORCHESTRATOR_REQUEST_TIMEOUT` | Per-request timeout in seconds; raise it for local models | No (default 120) |

`LITELLM_MASTER_KEY` and `LITELLM_API_KEY` are two roles for one local secret:
any non-empty random string works, as long as both sides use the same value.
No provider account is needed for them.

The orchestrator CLI loads `.env` from the current directory and does not
override already-exported variables. Never commit `.env`.

**Live-run limits:** Groq's free-tier 8K TPM cap was the historical reason the tier
was swapped out as live primary (back-to-back QA+auditor calls triggered 429s). The
current posture is: NIM free tier is request-rate limited (RPM), Ollama local has
no cap, and a 429 still means quota exhaustion, not a broken kit. The context char
limit can be overridden via `ORCHESTRATOR_CONTEXT_CHARS` if needed.

### Provider tiers

Every alias has a fallback on the other provider, so the gateway still answers
when one tier is unavailable:

| Tier | Provider | Credential | Use |
|---|---|---|---|
| Primary | NVIDIA NIM free tier (build.nvidia.com, NVIDIA_API_KEY, request-rate limited) | `NVIDIA_API_KEY` | Hosted reasoning models; more reliable at structured JSON |
| Fallback | Ollama (`http://127.0.0.1:11434`) | none | Local, no quota, no credits |

```bash
ollama pull qwen2.5-coder:7b   # installs the local fallback model
```

Start the gateway with the supervised launcher — it restarts LiteLLM and waits
for health, so a crashed gateway does not silently end a run:

```bash
./tools/gateway.sh start
./tools/gateway.sh status
./tools/gateway.sh stop
```

Or run it directly:

```bash
.venv/bin/litellm --config litellm/config.yaml
```

Then check connectivity:

```bash
.venv/bin/python -m orchestrator doctor
```

## Run a task

```bash
.venv/bin/python -m orchestrator run "Create a counter component"
.venv/bin/python -m orchestrator run "Create a counter component" --detach
.venv/bin/python -m orchestrator list
.venv/bin/python -m orchestrator status <run-id-or-suffix>
.venv/bin/python -m orchestrator show <run-id-or-suffix>
```

`--detach` runs the task in a child process in its own session, so it survives
the parent shell exiting. It prints the run id, the log file
(`.orchestrator/runs/<run_id>.log`) and the pid file, and returns immediately;
monitor with `status` and recover with `resume`.

If a run dies mid-flight, `resume` picks it back up from its last persisted
state without re-running completed stages or re-spending their tokens:

```bash
.venv/bin/python -m orchestrator resume <run-id-or-suffix>
.venv/bin/python -m orchestrator cancel <run-id-or-suffix>
```

`doctor` reports the workspace, manifest, roles, routing aliases, gateway health,
identity mode and whether the launcher is available.

### Watch a run live

```bash
.venv/bin/python -m orchestrator dashboard --refresh 1
```

The dashboard is read-only and answers "which agent is doing what right now,
and what is it saying?" — a live message feed, a per-agent "Doing now" column,
per-agent token counts, event age and elapsed run time.

## Offline 2/3-worker testing

No provider key is required. The harness creates a temporary workspace, uses the
injectable mock backend, and exercises the real supervisor, planner, QA, audit,
dependency and rework loop.

```bash
.venv/bin/python tools/mock_run.py --workers 2
.venv/bin/python tools/mock_run.py --workers 3 --keep
```

The fixed governance roles (planner, QA, auditor, orchestrator) still run. This
is intentional: a literal two-role system would remove independent review.

## Dashboard

The dashboard is read-only and refreshes from `.orchestrator/state.db`:

```bash
.venv/bin/python -m orchestrator dashboard
.venv/bin/python -m orchestrator dashboard --run latest --refresh 1
```

It shows:

- each agent's state, current task, attempts, rework and last event
- a **live message feed** — every runtime event, newest first, colour-coded by
  level and given a human-readable label
- a **"Doing now" column** per agent, derived from live state
- per-agent token counts and event age, plus elapsed run time
- task ownership, dependencies, scope and allocation warnings
- recorded model calls, failures and token usage
- configured run limits and rework remaining

It opens the state database in `mode=ro` and never writes to it.

The window has two tabs, both pink and cat-supervised
(`(=^･ω･^=) Live` and `(ฅ^•ﻌ•^ฅ) Replay / Timeline`):

**Live** (the original view, restyled):

- each agent's state, current task, attempts, rework and last event
- a **live message feed** — every runtime event, newest first, colour-coded by
  level and given a human-readable label
- a **"Doing now" column** per agent, derived from live state
- per-agent token counts and event age, plus elapsed run time
- task ownership, dependencies, scope and allocation warnings
- recorded model calls, failures and token usage
- configured run limits and rework remaining

**Replay / Timeline** (an interactive execution debugger):

- run selector, agent / category / errors-only filters, payload and detail-level
  (`metadata` / `redacted` / `full`) switches
- the ordered timeline with sequence, time, category, event, agent, task, status
  and duration, colour-coded by status
- an event detail panel with the full structured record
- the checkpoint list
- **what each agent was doing, moment by moment** — one row per agent, expanded
  into every event that agent produced, with per-agent roll-ups (moment count,
  failures, recorded duration, first/last seen)
- **reconstructed state** — the agents and tasks exactly as they stood at the
  moment being inspected (state, current task, model/tool calls, permissions
  allowed vs denied, failures, last action)
- **execution playback** — play/pause/stop, previous/next, speeds 0.25x to 4x, a
  progress readout (`n / total (%)` plus the current sequence number),
  progressive highlighting of played rows and a live cursor, all driven by
  cancellable `after` callbacks so the window never blocks
- **timeline search** — case-insensitive partial matching across event name,
  category, agent, task, status, message and payload, with a match count and
  next/previous navigation that scrolls to and highlights each match
- **jump-to-event** — by sequence number (`452`) or event id (`EVT-…`);
  invalid targets show a friendly message instead of failing
- navigation: first / prev / next / last, next failure, next checkpoint
- **Export report…** — writes the same run as a Markdown report or a JSON bundle
  (including the agent-by-agent activity), so it can be sent to another AI agent
  for review. Exports carry no credentials: payloads are redacted before
  persistence.

Playback, search, jump and reconstruction all read the events that were actually
persisted — nothing is re-executed and no model is called.

**Human in the loop** — the merged approval control plane, surfaced in the same
window:

- pending approvals with risk, time left, requesting agent, requested action and
  the escalation policy that required them
- the selected approval's context and its append-only audit trail
- the decision history (kind, actor, time, reason)
- **Approve / Reject / Request changes / Cancel** buttons that route the decision
  through `ApprovalService`, so idempotency, self-approval refusal, expiry and
  the audit trail behave exactly as in `python -m orchestrator hitl`
- this is the only tab that can write; Live and Replay stay read-only

Provider quota is **not** tracked live in SQLite. The dashboard labels configured
limits and recorded usage, and points you to the provider/LiteLLM dashboard for
remaining quota.

## Observability and replay (Phase 1)

Every run records structured events (lifecycle, model, tool and governance) with
a stable `event_id`, a per-run `sequence`, a category, a status and an optional
duration. Credential-shaped strings are redacted before persistence, and an
event-log failure is counted rather than raised into the run loop.

Historical runs remain readable. The replay service opens the state database in
`mode=ro`, never re-executes a tool and never calls a model:

```bash
.venv/bin/python -m orchestrator history
.venv/bin/python -m orchestrator timeline latest --limit 50
.venv/bin/python -m orchestrator events latest --category model
.venv/bin/python -m orchestrator replay latest
.venv/bin/python -m orchestrator report latest --format markdown
.venv/bin/python -m orchestrator serve --port 8765
```

Pending governance approvals a run is blocked on are also visible from the
interceptor's audit log. This is read-only — it reports what was requested and
never consumed and names the trusted grant channel; it never grants anything:

```bash
.venv/bin/python -m orchestrator approvals
.venv/bin/python -m orchestrator approvals --audit-log /path/to/mcp_audit.log --json
```

Detail levels are `metadata` (no payloads), `redacted` (sanitized payloads, the
default) and `full` (the same sanitized payloads; secrets were never persisted,
so they cannot be recovered). The HTTP API binds to `127.0.0.1` and accepts an
optional bearer token (`ORCHESTRATOR_API_TOKEN` or `--token`). All routes are
`GET` and read-only.

**Human approvals for governance writes:** The interceptor's approval store is
in-process (per-process), so CLI/dashboard HITL cannot inject a grant into a
running interceptor. Writes to governance paths (`src/types/`, `manifest`, deletes,
secrets) will stall without the appropriate `MCP_APPROVE_*` environment variable
grant channel. Do not claim `orchestrator hitl approve` unblocks a live interceptor
process unless the grant is already present in that process's in-store.

## Human-in-the-loop approvals and conflict detection

Two subsystems are reachable from the same CLI. They store their state in their
own namespaced SQLite tables (`hitl_*`, `conflict_*`) and never touch the
Phase 1 event tables.

```bash
# Human-in-the-loop approval control plane
# (Identity flags come before the subcommand; --actor/--role build the Principal.)
.venv/bin/python -m orchestrator hitl --actor system_architect --role agent create \
    --run-id TASK-20261130000000-ABCDEF --task-id T1 --agent system_architect \
    --type file_modification --description "Change shared contract" \
    --action file.modify --target src/types/index.ts --category file --risk high
.venv/bin/python -m orchestrator hitl --actor alice --role approver pending
.venv/bin/python -m orchestrator hitl --actor alice --role approver approve <approval-id>

# File conflict detection and integration gate
.venv/bin/python -m orchestrator conflicts --repo . branch --agent alice:feature/alice:/tmp/wt-alice
.venv/bin/python -m orchestrator conflicts --repo . conflicts status
```

An approval pauses a run at a safe checkpoint, waits for a human decision
(`approve`, `reject`, `request-changes`, `cancel`) and only then resumes or
aborts through the orchestrator's own execution path. Approvals expire, and an
expired request can never be approved. Decisions are durable and idempotent:
two humans answering at once produce exactly one winner. An agent can only
request approvals for itself and can never approve its own request.

`HITL_DB_PATH` overrides the standalone approval database; otherwise it follows
the runtime state directory. Design notes: [`docs/hitl/`](docs/hitl/) and
[`docs/conflict_detection/`](docs/conflict_detection/); the implementation
record is [`humanloop.md`](humanloop.md).

## Assigned-to-human workspace

CAT can hand off genuine human work with full lifecycle tracking, dependency
pausing, and audit trails. Assignments carry title, objective, why_human,
step-by-step instructions, expected output, acceptance criteria, and a state
machine (`PROPOSED → ASSIGNED → IN_PROGRESS → SUBMITTED → REVIEWING →
ACCEPTED` with `NEEDS_REVISION`, `BLOCKED`, `CANCELLED`, `EXPIRED`). The
workspace lives in its own SQLite database (`<state_dir>/assignments.db`). See
[`docs/human-tasks.md`](docs/human-tasks.md) for the full model, CLI
(`python -m orchestrator.human_tasks propose|list|show|assign|start|submit|review|decide|block|cancel|waiting-on|expire`),
and dependency/expiry behaviour.

## Role capabilities and plan validation

A plan is untrusted input, so it is checked against what each role may actually
do before a worker is dispatched. Two independent layers must both pass:

1. **Capabilities** — what kind of work a role may be assigned
   (`orchestrator/capabilities.py`). A non-empty task `scope` means "the paths
   this task will write" and requires the ability to deliver files; a scope
   inside `src/components/` or `src/api/` requires `implement_source_code`,
   which only the two engineer roles hold; `run_tests`/`test_command` requires
   the matching permissions. A task's prose description is deliberately **not**
   treated as evidence of intent.
2. **Paths** — the permission manifest
   (`mcp_governance/manifest.json`) still decides which directories each role
   may write, and the interceptor enforces those paths at write time.

Rejections are structured (`task`, `role`, `capability`, `reason`, eligible
roles) and name the roles that could take the work. Enforcement happens in the
planner's bounded replan loop, again at the execution boundary (so a resumed
run cannot execute a persisted plan the model forbids), and once more in the
dispatcher as defence in depth. Full matrix and rules:
[`docs/roles.md`](docs/roles.md); tests:
`tests/test_plan_capability_validation.py`.

**Unified capability registry** — CAT also maintains a registry that discovers
capabilities from model aliases, agent roles, installed skills, governed tools,
and optional plugins. Selection is deterministic and least-privileged, with
permission checks against the manifest. See [`docs/capabilities.md`](docs/capabilities.md)
for the full model, CLI (`python -m orchestrator capabilities list|show|select|evaluate`),
and integration details.

**Evidence-based learning** — a verified outcome from one run can change a
later run's plan: the runtime captures recorded facts as observations, proposes
a lesson only after two independent runs show the same signature, validates it
(refusing single-run rules unless a human confirms), and injects only validated
lessons into the planner prompt as advisory notes. Every application is recorded
and scored, so "the lesson helped" is a fact, not a claim. See
[`docs/learning.md`](docs/learning.md) for the loop, safeguards and CLI
(`python -m orchestrator.learning list|show|validate|propose|retire`).

**Cognitive learning core** — every finished run is also captured as one
episode with its granular experiences (successes, failures, rework, approvals,
evidence) in the additive `cognition_` tables of `learning.db`, read-only from
`state.db` and fail-soft: a broken memory degrades the capture, never the run.
Three memory types are kept apart — episodic (what happened), semantic
(validated lessons plus real per-signature base rates), procedural (traces from
successful episodes) — retrieval answers via an embedding provider when
configured and deterministic token overlap otherwise, and predictor advice is
advisory-only, exactly like validated lessons. Model versions are immutable
artefacts: a benchmark (accuracy, Brier, calibration error, on held-out runs,
seed + dataset hash + code version pinned) is the only thing allowed to say
"better", promotion requires a measured gain, and rollback is an audited status
change. See [`docs/cognitive-architecture.md`](docs/cognitive-architecture.md)
for the architecture, invariants and phase gates, and the CLI
(`python -m orchestrator.learning episodes|episode <id>|memories|models|
benchmark|promote|rollback|export-preferences|retrieve <query>|recall|
advisory <task> --signature X|applications|score <run_id>`) for inspecting all
of it. Retrieval answers from a durable vector index inside `learning.db` when
`LEARNING_EMBEDDING_MODEL` is set (default-off, token matching otherwise), and
predictor advisories are gated by `cognitive_advisory_mode`
(`off|shadow|live`, default `off`) with every application scored. The
same data is browsable read-only at `python -m orchestrator serve --port 8765`
(the web UI under `orchestrator/webui/`, bearer-token protected, local assets
only, GET-only routes — no agent in the loop).

**Modular domain expansion** — domain behaviour arrives as versioned packs
under `domains/`: task types, validation rules, acceptance templates,
terminology and constraints. The core stays domain-neutral; a pack adds checks
and vocabulary and can never grant permissions. `software` is the documented
default; `data_science` is the first non-software domain. At planning the
runtime selects a pack deterministically, records a `domain_pack_selected`
event and injects the pack's checks into the planner prompt. See
[`docs/domains.md`](docs/domains.md).

**Design intelligence** — CAT's interfaces share one model-independent design
layer: `frontend/src/design/tokens.json` is the single source of truth,
`tokens.css` is generated from it (no build step needed), and `patterns.mjs`
provides the reusable markup patterns. The shipped approvals dashboard consumes
both — it contains zero colour literals and renders every status pill through
the pattern library — the Rose-noir desktop palette is a named theme in the
same file that the Tk dashboard reads through `orchestrator/design_tokens.py`,
and the token file declares WCAG contrast floors both test suites enforce. See
[`docs/design.md`](docs/design.md).

**Interaction voice** — CAT's personality is a documented contract
(`orchestrator/personality.py`): voice rules, hard rules that no tone may
soften, and a checked closing line in the CLI that names the real state and
points at the report instead of promising anything the runtime cannot prove.


## Unified hub: observer popup, flow visualizer, file explorer

The dashboard is the entry point for everything read-only. The window has six
views, each in its own module so a failure in one leaves the others usable:

| Tab | What it is |
|---|---|
| `(=^･ω･^=) Live` | the original live view, with an "At a glance" digest |
| `(ฅ^•ﻌ•^ฅ) Replay / Timeline` | the execution debugger (playback, search, jump, state) |
| `(· ᴥ ·) Human in the loop` | approvals, audit trail, decisions |
| `(=^･ω･^=) Agent flow` | the recorded graph of agents, tasks and handoffs |
| `(ฅ^•ﻌ•^ฅ) File activity` | files read/created/modified, per agent, per task |

Two buttons in the Live toolbar open the rest:

```bash
# the observer popup by itself (also opens automatically when a run starts)
.venv/bin/python -m orchestrator observer
.venv/bin/python -m orchestrator observer TASK-20261130061917-52279F

# regenerate the end-of-run report on demand, and open it
.venv/bin/python -m orchestrator run-report latest --open
```

### Live Agent Observer (popup)

A separate, lightweight, strictly read-only window that appears automatically
when a run begins (set `ORCHESTRATOR_OBSERVER=0` to disable). It:

- shows every agent in the current run, including dynamically delegated ones
- gives each agent a status — Planning, Working, Reviewing, Waiting, Completed,
  Failed, Idle
- states what that agent is doing **in plain English**, translated from the
  recorded events only; unknown signals are humanised, never invented
- shows the assigned task and progress (`completed/total` subtasks when the run
  has subtasks, otherwise the recorded step count, labelled as such)
- lets you set a **friendly display name** per agent — display only: identity,
  model alias and provider are untouched
- opens a per-agent profile (its full event history in plain English) on
  selection or double-click
- **never closes itself**: not when the run finishes, not when agents go idle,
  not when the dashboard is used. Only closing it, or killing the process, ends
  it. It is single-instance (a pid file in the state directory), so reopening
  focuses the existing window rather than orphaning a second one.

It stores no history: there is no observer database. The artifact kept after a
run is the report.

### Agent flow visualizer

A read-only canvas of agents (ellipses) and tasks (rectangles), with edges only
where a recorded event or subtask field states the relationship: owned, started,
completed, handed over, reviewed, checked, audited, depends on. Clicking a node
shows its recorded details. Works for any run, including finished ones, and a run
with no recorded relationships simply draws fewer edges.

### File activity explorer

Every recorded file action with its agent, task, timestamp and outcome, plus
per-path interaction history and any available diff. Rows are labelled by
source: `recorded` (the run's own events and subtask handoffs) or `git` (a
read-only `git log`/`git diff` inspection of the workspace). Denied attempts are
kept and marked. Nothing is inferred: if the events do not name a file, it does
not appear.

### End-of-run report

Written automatically when a run reaches a terminal state, to
`.orchestrator/reports/<run_id>-observer-report.md`, and announced in the run
log as `run_report_written`. The dashboard's **End-of-run report** button
regenerates and opens it for the selected run. It contains: the request, run id
and timestamps, final status, agents (with friendly names), what each agent was
assigned, a plain-English work summary per agent, the activity timeline, files
created/modified/deleted, commits found in Git, test results, errors, retries and
recovery, deliverables, and a concise overall summary. Sections state their
source, and unavailable data is written as unavailable.

## OpenCode MCP integration

The project is already registered as an OpenCode MCP server:

```jsonc title="opencode.json"
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "gov-proxy": {
        "type": "local",
        "command": ["/bin/bash", "/Users/jadiya/Downloads/cat/launch_proxy_test.sh"]
      }
    }
  }
}
```

Check it with:

```bash
opencode mcp list   # expect: ✓ gov-proxy  connected
```

The proxy speaks the MCP stdio transport correctly: it accepts **newline-delimited
JSON** (what OpenCode sends) and legacy `Content-Length` framing, and always
replies using the framing the client used.

`launch_proxy_test.sh` runs the proxy in test mode, where the agent role comes
from `MCP_AGENT_ROLE` (default `frontend_engineer`). The production path
authenticates against the trusted launcher instead and ignores that variable.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Current state: **1011 tests, all passing** (~48 s), re-verified 2026-12-07 with
the command above (exit code 0). The largest groups are the permission
interceptor (77), the dashboard replay/debugger (68), plan capability
validation (35), file conflict detection (33), the observer (32),
agent-flow/file/report checks (27), agent identity (25) and the HITL control
plane (124); newer groups add the Phase-0 contract gate, the detached-run path
and the pending-approvals view. Ruff, Pyright, Bandit and Gitleaks are run by
[`verify.sh`](verify.sh); they were not re-run on that date.

Some launcher/proxy tests use a temporary Unix socket and local key material.
They do not require `/var/run/mcp_governance` or OS service users.

The two validators also gate the gateway and governance configuration:

```bash
.venv/bin/python validate_manifest.py
.venv/bin/python litellm/validate_gateway.py
```

`validate_gateway.py` fails if a provider key is hard-coded, if the
`${VAR}` interpolation form returns (LiteLLM does **not** substitute it), if an
`environment_variables:` override block reappears, or if the registry and the
gateway config disagree about providers.

## Live run evidence

The runtime has been exercised end-to-end against live models. Run
`TASK-20261126100256-5AD98C` planned a one-task website build, the
`frontend_engineer` wrote three files under governance, QA returned `ACCEPT`
and the independent auditor returned `APPROVE`:

| | |
|---|---|
| Verdict | `verified_success` |
| Model calls | 4 |
| Tokens | 16,864 prompt + 1,930 completion = 18,794 |
| Rework | 0 |
| Files written | `src/components/site/{index.html,styles.css,app.js}` |

[`liverun.md`](liverun.md) documents the whole exercise: the delivered
artifact, the diagnostic ladder for the ten runs that failed before it, the
provider and infrastructure findings, the dashboard changes, and the remaining
issues.

## Security model

- Agent identity comes from the trusted orchestration layer, not from request
  payloads.
- The manifest is deny-by-default. File create/modify scopes are explicit.
- Frontend, backend, architect, planner, PM and QA have separate write scopes.
- File delivery is gated on the **manifest**, not on a hard-coded role list, so
  a role may deliver files exactly when its manifest scope allows it.
- Governance files, deletes, secrets and other sensitive actions require human
  approval through the interceptor's approval channel.
- The runtime never exposes an unrestricted shell; test commands are
  allowlisted and executed through the governed tool layer.

## Known limitations

- Real calls depend on provider quota. The NVIDIA NIM free tier is request-rate limited
  (approximately 30 RPM / 1K requests/day / **8K TPM**) are tight: the gateway
  counts *prompt + reserved max_tokens* against the cap, so the runtime keeps
  the project context under 12,000 characters. The local Ollama tier has no cap
  and is the fallback.
- The `ORCHESTRATOR_CONTEXT_CHARS` environment variable tunes the project context
  character limit (default 12,000, set in `orchestrator/config.py`), and a 429 response
  from the provider indicates quota exhaustion, not a broken kit.
- ~~**The `system_architect` could write `src/types/**` without a human gate.**~~
  **Closed:** `src/types/**` is now declared a governance path in
  `mcp_governance/manifest.json`, so any contract modification requires the same
  single-use, agent-bound human approval as manifest/governance edits. Tests:
  `tests/test_interceptor.py`,
  `tests/test_manifest_security.py`.
- Run-loop **approval visibility** is now available: `orchestrator approvals`
  lists what a run is blocked on (agent, category, action, target, reason) and
  names the trusted out-of-band grant channel, reading the fail-closed audit log
  — see [Observability and replay](#observability-and-replay-phase-1). The run
  loop's in-process human gate (`requires_human_decision` / `requires_human_assignment`)
  pauses a run and hands a tracked task to a human; that escalation path is
  covered by [`humanloop.md`](humanloop.md) and `tests/test_human_gate.py`.
  A cross-process *grant* injected into a live run's in-memory approval store is
  still not wired (the interceptor's approvals are per-process) — this remains a
  documented architecture change, but operators can now at least see what is
  pending.
- The kernel-verified launcher path requires OS service users, the `mcp_agents`
  group, `/var/run/mcp_governance` and launchd definitions. The runtime reports
  this as unavailable and uses trusted orchestration metadata instead. The
  launcher handshake itself is tested and working; only the OS provisioning is
  missing.
- The planner can use a subset of implementation roles, but the role registry
  still requires all eight manifest roles. A true 2/3-role roster is a separate
  architectural change.
- ~~The phase-0 `task_spec.json` is loaded as context but is not yet a hard
  gate.~~ **Closed:** when a workspace declares
  `.agent_tasks/task_spec.json`, the runtime now validates it before planning
  (`orchestrator/phase0.py`) and fails the run before any model call if the
  declared contract is missing/empty, task ids duplicate, directories overlap,
  or a task declares no target directory. When none is declared the gate is a
  no-op. Tests: `tests/test_phase0_gate.py`.
- ~~Run processes are not fully detached.~~ **Closed:** `orchestrator run
  --detach` hands execution to a child process in its own session (survives the
  parent shell exiting), writing `.orchestrator/runs/<run_id>.log` and a `.pid`
  file; monitor with `status` and recover with `resume`. Tests:
  `tests/test_run_detach.py`.

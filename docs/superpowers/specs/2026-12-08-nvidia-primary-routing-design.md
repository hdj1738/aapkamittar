# Design: Swap the live primary tier from Groq to NVIDIA NIM (Phase 1)

Date: 2026-12-08 · Status: approved approach (user picked NVIDIA NIM + Ollama fallback, Phase 1 only)

## Intent and why

Live website runs die on Groq's free-tier **8k tokens-per-minute** cap: QA and auditor
calls land back-to-back (~9.8k prompt tokens in one minute) → 429 → retries → rework
(historical record: 10 of 11 runs failed 26 Nov; the one success has not been re-run).
A full website run is small — 4 model calls, ~21.6k tokens total — so the fix is the
per-minute token budget, not total volume. NVIDIA NIM's free tier is request-rate
limited (RPM), which 4 sequential calls sit far under. `ORCHESTRATOR_MAX_PARALLEL=1`
keeps calls sequential, so no burst behavior is needed.

## Goals / non-goals

- Goal: a live website run completes without a provider-side 429.
- Goal: keep the alias contract (`simple-fast`, `moderate-standard`, `complex-reasoning`,
  `critical-review` + their `-fallback` Ollama twins) and the exact model family the
  prompts were tuned against — **openai/gpt-oss-20b and openai/gpt-oss-120b are hosted
  on both Groq and NIM**, so only the host and the key change.
- Non-goal: no new dependencies, no LiteLLM upgrade, no orchestrator behavior changes,
  no new tiers (OpenRouter deferred to a possible Phase 2).
- Anti-goal: do not weaken the credential-flips-fallback capability mechanism; it stays,
  keyed on `NVIDIA_API_KEY` instead of `GROQ_API_KEY`.

## Scope (files)

| File | Change |
|---|---|
| `litellm/config.yaml` | 4 primary entries: `groq/openai/gpt-oss-20b`/`-120b` → `nvidia_nim/openai/gpt-oss-20b`/`-120b`, `api_key: os.environ/NVIDIA_API_KEY`; keep `reasoning_effort` params and the 4 Ollama fallback entries and the router `fallbacks` unchanged |
| `litellm/routing.py` | `PROVIDER_MAP`/`ENV_VAR_MAP`: the 4 primaries → provider `nvidia_nim`, env `NVIDIA_API_KEY`; Ollama entries unchanged |
| `litellm/validate_gateway.py` | `expected_vars` → `{"NVIDIA_API_KEY"}` |
| `tests/test_capability_registry.py` | the Groq-credential tests (~lines 648, 657, 664-669, 706-711) exercise the same mechanism with `NVIDIA_API_KEY` |
| `.env.example` | document `NVIDIA_API_KEY` (build.nvidia.com, free, no card) |
| `README.md` | provider-tiers table + live-run limits: NIM primary replaces Groq as the live tier; keep a one-line historical note that Groq's 8k TPM was the prior blocker |
| `docs/superpowers/specs/` | this file |

Explicitly NOT touched: `.env` (the human adds the key), `orchestrator/**`, history
files (`liverun.md`, `logbook.md`, `INSTRUCTIONSANDWORKDONE.md`), the phase0/spec work
from 2026-12-07, `allam-2-7b` (kept if referenced by tests/CLI — grep first; it is not
used by any phase).

## Human step (blocking the live run, not the code change)

Create the free NVIDIA key at build.nvidia.com (login → any model → Generate API Key;
no credit card) and add `NVIDIA_API_KEY=...` to `.env`. Until then the capability
mechanism cleanly flips primaries to the Ollama fallbacks, exactly as it did for a
missing Groq key.

## Verification plan

1. Per-lane focused checks (each lane runs, evidence required):
   - gateway lane: `python -m json.tool`-equivalent YAML parse (`.venv/bin/python -c` yaml
     load), `grep` that no Groq primary remains, `litellm/validate_gateway.py`.
   - test/docs lane: `python -m unittest tests.test_capability_registry` focused.
2. Orchestrator final gate at settled state: full `unittest discover`, `./verify.sh`,
   `tools/mock_run.py --workers 2`.
3. Manual smoke (needs the key): one small call per alias — 4 calls total, seconds each —
   through the gateway, asserting a strict-JSON reply shape. If `reasoning_effort` is
   rejected by NIM on gpt-oss, drop that one param and re-smoke.
4. Only after the smoke passes: the live website run (`orchestrator run`), which is the
   thing this change exists to unblock.

## Calls made (mine, rejectable)

- Same model family, different host: keeps prompt/response behavior identical to the
  tuned Groq setup; avoids re-tuning prompts for unknown-output models.
- Phase 1 only: NIM + existing Ollama fallback; OpenRouter deferred (50/day free ceiling
  and churning `:free` IDs make it a worse primary, fine as a later middle tier).
- Groq key may remain in `.env` unused; it is simply no longer in the live chain.

## Addendum (discovered during verification, 2026-12-08)

Running the full suite surfaced **8 pre-existing failures** in
`tests/test_launcher_daemon.py` + `tests/test_mcp_proxy_smoke.py`, reproducible at
clean HEAD with the NIM swap stashed — not caused by this change. Root cause: the
machine is now **partially provisioned** — the `mcp_agents` group exists (service
users mcp_orchestrator…mcp_ca are members) but the human user (uid 501) is not, and
`/var/run/mcp_governance` + the launchd job are still absent. With the group present,
`TrustedLauncher.setup_socket()` attempts `os.chown(socket, -1, gid)`, gets EPERM, and
the exception killed the daemon thread before `listen()` — every proxy trusting the
launcher then failed auth. Fixes applied (both small, both required for the suite to
be trustworthy again):

1. `mcp_governance/launcher/daemon.py`: the chown now degrades to a warning on
   `OSError` (unprovisioned `KeyError` path unchanged); the daemon always reaches
   `listen()`.
2. Both test files: the launcher wait now gates on the socket **accepting** a probe
   connection instead of the file merely existing (the daemon binds before it
   listens), which is the correct readiness signal and surfaces daemon crashes
   earlier.

Note for the human: partial provisioning explains why `doctor` still reports the
launcher unavailable; finish `sudo ./tools/provision_macos.sh` when ready — the
EPERM-tolerant daemon now works in all three states (unprovisioned, partially
provisioned, fully provisioned as root).

## Live-run validation (2026-12-08, run `TASK-20261208034233-C7ABAD`)

Gate passed: 4/4 alias smoke calls returned strict JSON, then the full website run
executed on the NIM tier — **12 model calls, 0 provider failures, 0 × 429**
(planner kimi-k3.1-pro ×2, worker/minimax+lightning, QA lightning ×3, auditor
nemotron-3-ultra/kimi mix; slowest single call 35s, run ~4 min). The pipeline ran
end to end: plan (2 tasks) → PM wrote `docs/PRD.md` → worker wrote
`docs/index.html` (complete, valid: hero + 3 cards + footer, inline CSS) → QA
ACCEPT on T1 → T2 REQUEST_REWORK → rework → circuit breaker.

Run exit 1 on a **review-semantics issue, not quota**: the auditor treated
"The page renders correctly in a browser (manual visual check)" as
acceptance-blocking. A text agent can never satisfy that criterion, so rework
reproduced identical output and the identical-failure circuit breaker stopped the
run ("T2 failed: repeated identical failure"). The Groq-era success carried the
same finding as `[medium]` non-blocking. Next step options (human's call): (a)
kit-level — QA/auditor should classify human-only criteria as advisory
(defer-to-human) rather than blocking; (b) prompt-level — re-run with criteria constrained to file-verifiable checks.

**Resolution (kit fix, approved):** `orchestrator/verification.py` gained
`classify_criterion()` (kind a = mechanically checkable / b = agent-verifiable /
c = human-only, keyword list errs toward c), and `orchestrator/supervisor.py`
`_decide()` now demotes kind-(c) items at BOTH consumption sites — QA's unmet
criteria list and the auditor's `acceptance_blocked`/`blocks_acceptance` findings
(defense in depth: a model that wrongly marks a human-only criterion blocking can
no longer force rework). Demoted items are recorded as a
`human_verification_deferred` event and as non-blocking findings; the auditor
prompt gained the matching rule. Report honesty preserved: `unverified` counting
and the empty-closing-line rule are untouched, so a run with pending human
verification still does not claim `verified_success`.

**Re-run after the fix (TASK-20261208042604-93D493, same prompt):**
`verdict=verified_success`, exit 0, 8 model calls / 0 failures / 0 rework, T1+T2
ACCEPT, files `docs/PRD.md` + `src/components/index.html`. Suite 1040 OK,
`verify.sh` clean, 17 gate tests + 14 classifier tests green.
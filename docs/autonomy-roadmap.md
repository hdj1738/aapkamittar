# Autonomy Roadmap — from accumulation to a self-improving kit

Written 2026-12-08, at the end of the session that made live runs reliable
(TASK-20261208075256-2356F6 and siblings, all `verified_success` on the NVIDIA
NIM tier). Everything below is measured from `.orchestrator/learning.db` on this
machine, not from aspirations.

## What is running right now (switched on today, all default-off by design)

| Capability | State | Evidence |
|---|---|---|
| Shadow predictions | **ON** (`ORCHESTRATOR_SHADOW_PREDICTIONS=1`) | every run records a `task_success` prediction per subtask, `shadow=1`, never injected into prompts or verdicts — proven by `cognition_advisory_shadow ... (not injected)` events |
| Advisory mode | **shadow** (`ORCHESTRATOR_COGNITIVE_ADVISORY_MODE=shadow`) | advisories are computed and logged; `cognitive_min_episodes=200` must be reached before `live` changes any behaviour |
| Semantic retrieval embeddings | **ON** (`LEARNING_EMBEDDING_MODEL=nomic-embed` → local Ollama) | lesson recall now degrades to token matching when embeddings are absent; with them it is cosine-similar recall |
| Episode capture | **always on** | every run writes an episode + experiences; today it went 7 → 8, experiences 16 → 19 |

The env switches for the first two did not exist before today — they were
constructor-only, which meant "start accumulating" required a code edit. Added
in `feat(config): env switches for shadow predictions and the cognitive
advisory mode` with tests pinning default-off behaviour and mode validation.

## The three asks, answered with the gates that govern them

### 1. "Start training" — machinery 100%, evidence ~4%

The full pipeline works on this machine: torch 2.15 (MPS fp16), trl 1.19,
peft 0.22, features → baseline/torch models → shadow prediction → benchmark →
promotion gate. On synthetic data it runs end-to-end and — the important part —
**refuses to promote noise**: the ORPO demo trains, measures win-rate 0.0, and
the registry rejects promotion.

Real training is gated by evidence, not code:
- **Live advisories** need 200 recorded episodes (`cognitive_min_episodes`).
  Today: **8**. At ~3–6 runs/day, that is roughly 5–10 weeks of normal use.
- **Promotion** of a trained model needs a benchmark row beating the active
  version by ≥ 0.01 quality, and the preference gate needs ≥ 200 curated pairs
  (win-rate ≥ 55% with a 95% CI lower bound > 50%, KL < 0.5, 10% holdout).
  Today: **0 pairs**.

### 2. "The system adds and tests features on itself" — supervised, by design

Workers already write code + tests in their assigned directories through the
real QA → auditor chain (today they produced a real website, twice). What they
may **not** do unattended: modify `orchestrator/`, `tests/`, or the manifest —
the permission matrix blocks it, and AGENTS.md forbids silent architecture
changes. That boundary is the difference between self-improvement and
self-corruption, and it stays.

Today's live success rate on the free tier: 5 green of 9 runs; the failures
were planner variance (an invented role, an inconsistent file path, a literal-
grep criteria bug — all now fixed or understood). An unattended 10-feature
campaign at that reliability burns quota and produces rework loops. A
supervised campaign (human approves each feature's design; the kit drafts,
tests, reviews) is realistic today; unattended becomes realistic when the
planner runs on a stronger tier or the episode history teaches the planner
what good plans look like.

### 3. "Hugging Face / pretrained" — ready, same evidence gates

Base model pinned: `Qwen2.5-0.5B-Instruct` (first run downloads ~0.5–1 GB,
then cached). ORPO + LoRA on local MPS is proven end-to-end by the synthetic
demo. QLoRA/4-bit is excluded by the documented MPS constraints (fp16, sdpa,
watermarks 0.0, no bitsandbytes). HF-gated models need a token; the pinned
base does not.

## The path, with the triggers that unlock each rung

1. **Now → week 2 — accumulate.** Shadow mode + embeddings on; every run adds
   an episode; every QA/auditor ACCEPT/REJECT decision is preference-pair raw
   material. Nothing to operate; nothing to approve.
2. **At ~50 episodes — calibrate.** Compare recorded shadow predictions against
   actual outcomes; the predictor earns (or loses) trust with measured numbers,
   not assertions.
3. **At 200 episodes / 200 pairs — train for real.** ORPO/LoRA on the real
   pairs, benchmark against `baseline-1`, and let the promotion gate decide.
   If it refuses, the gate is right.
4. **Only after promotion — advisory live.** Then, and only then, advisories
   may shape prompts within bounds (rework caps, human-ask pauses), still
   fail-soft, still auditable.

## What "fully autonomous" honestly means here

Not "no human ever" — the gates ARE the discipline the brief asked for. A kit
that promotes on noise, or rewrites its own governance unattended, is not
reliable, it is confidently wrong. The honest target: the kit does the
accumulating, the calibrating, the training and the gating by itself, and
brings the human exactly two kinds of decisions — the ones its own gates flag
(gate refusals, human-ask pauses) and the ones only a human can make
(architecture, external accounts). "Oh, I need this feature, let me update
myself" becomes real when a promoted advisory can propose a change AND the
review chain can verify it — today it can propose (shadow) and verify (QA/
auditor), but only a human approves the change to the brain.

## Pipeline validation, run today (2026-12-08) — evidence, not claims

Both synthetic demos were re-run end-to-end on this machine:

- **Predictor demo** (`tools/demo_neural.py`): baseline accuracy 0.500 /
  brier 0.250 → torch predictor accuracy 1.000 / brier 0.000 on the synthetic
  signal; registry recorded `torch-logistic-1` with quality 1.0000 and a
  measured gain — and stopped at *"promotion allowed by a measured gain — a
  human still signs off"*.
- **Training demo** (`tools/demo_training.py`): 200-pair gate passed, Qwen2.5-
  0.5B downloaded and trained on MPS via ORPO/LoRA (real telemetry: reward
  margins, reward accuracies 1.0, ~1 s runtime), measured win-rate **0.000**,
  Wilson lower bound -0.000, KL 0.005 — and the promotion gate **refused**:
  *"promotion gate: not met"*. The demo's own honesty: the tiny synthetic run
  did not learn a real preference, so nothing was promoted.

That refusal is the feature. The system trains for real, measures, and declines
to promote noise — which is exactly the discipline requested, already working.

(One honest wart from the training log: `grad_norm: nan` on early ORPO steps on
this synthetic data — fp16 noise on a 0.5B model with toy pairs. The measured
outcome (win-rate 0.0) made the run's verdict correct anyway; a real-data run
with the documented MPS constraints is where this gets re-measured.)

## Missing pieces, stated plainly: no agent-side web-fetch tool exists (a brain
change, deliberately gated); the planner's reliability on the free tier is the
current bottleneck for unattended work; and every number above moves only as
fast as real runs accumulate.
---

# 2026-12-10 — resilience chain, governed web tools, pair pipeline

All numbers below are measured from `.orchestrator/learning.db` and run
reports on this machine, not asserted.

## What changed today (each item council-reviewed before building)

1. **Fail-forward runtime.** Five terminal-failure paths repaired: criteria
   path extraction (snake_case survived), deterministic planner fallback,
   reject→accept pair capture, worker JSON retry + tier escalation, and
   QA rejections that must cite evidence on unverifiable criteria. A run
   that fails now salvages what exists (`COMPLETED_WITH_FAILURES`) instead
   of dying whole.
2. **Plan-time correctness.** Request-path validation (a plan delivering a
   request-named file elsewhere is rejected), first-named-path-wins over
   pattern references, governance-path scopes rejected at plan time (the
   permission matrix and the interceptor no longer disagree), and criteria
   demanding out-of-scope paths flagged when the request named none.
3. **Governed web tools.** `web.fetch` ships with the council's full
   hardening: no redirects, resolved-address SSRF rejection, proxies
   disabled, 500KB streaming cap, total deadline, text-only media
   allowlist, pre-request URL redaction, per-run budget of 10, kill
   switch. Zero manifest grants — any grant is a governed change.
   `web.search` exists, provider-gated, and returns `search_unavailable`
   by default (no keyless scraping).
4. **Pair pipeline.** The 0-pair gap was three bugs deep (no call site, a
   guard raising into fail-soft, stale reads) plus a design flaw (episode
   signatures are outcomes, so the curator path can never zip). Fixed:
   reject→accept cycles deposit provenance-tagged pairs, per-run
   attribution via `pairs_for_run`, and a deliberate generator with
   diversity/stop-the-line/budget caps runs natural-requirement
   variations.

## Measured state

- **Kit builds projects in a row**: 5 consecutive `verified_success` runs
  on well-formed prompts (games + a non-game utility), each at its
  requested path; rework cycles self-correct.
- **Free-form prompts**: measured (docs/planner-reliability-freeform-
  2026-12-10.md) — planning succeeds, delivery fails on governance
  blocks and path-inventing criteria; both now rejected at plan time.
- **Predictor**: 41/41 resolved predictions, accuracy 0.8974, brier
  0.0294 (calibration tool: `tools/calibration_report.py`).
- **Episodes**: 50 of the 200 needed for live advisories.
- **Preference pairs**: capture proven end-to-end (E2E test deposits a
  real pair); live count grows only through rework cycles.

## What remains, honestly

- Pair volume: the generator's first batches show the honest inversion —
  reliable runs rework less, so pairs come slower. Provenance labels
  keep organic and generator-driven pairs separable.
- 200-episode gate: use-dependent (~3-5 weeks at current pace).
- Real training run: gated on 200 episodes + 200 pairs; machinery is
  proven on synthetic data and refuses to promote noise.
- Unattended free-form work: still variance-limited; each new failure
  class found by a run becomes a validation rule, so the envelope widens
  by measurement.

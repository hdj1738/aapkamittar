# Completion Plan: Risk Clearance, HEAD Integrity, Cognitive Phases 4–5

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** By end of 2026-12-07: (0) every known risk cleared and the repo self-sufficient at HEAD, (1) environment prepared for neural work, (2) Phase 4 (torch models, shadow mode) and (3) Phase 5 (controlled ORPO/LoRA training with code-enforced promotion gates) implemented TDD with all five phases of the Cognitive Learning Core either shipped or honestly gated.

**Architecture:** Four sequential-or-parallel tracks. Track 0 (integrity) runs first and alone on git — everything else commits on top of it. Track 1 (dependency install) runs in the background immediately. Tracks 2 and 3 are disjoint file lanes (`orchestrator/learning/torch_models.py` + shadow wiring vs. `curation.py`/trainer) executed as parallel subagents, each TDD, each writing only its own files. Track 4 reconciles every writer, then runs the full quality gate once at the settled state.

**Tech Stack:** Python 3.14.10 stdlib core; optional ML stack `torch` (darwin-arm64, MPS fp16) + `trl` (ORPO) + `peft` (LoRA) + `accelerate`, import-guarded, pinned in a NEW `requirements-neural.txt` (never `requirements.txt`); unittest throughout.

**Spec:** `INSTRUCTIONSANDWORKDONE.md` §"Cognitive Learning Core — Final Plan" (phases, gates, MPS constraints, decisions) + §13 long-term goals.

## Global Constraints

- All learned/predicted behaviour stays **advisory**: nothing may change a verdict, permission, capability rule or audit record. Phases 4–5 may only add registered model versions and shadow predictions.
- Promotion is already code-enforced by the shipped `ModelRegistry.promote(name, version, *, actor, min_gain=0.01)`: no benchmark row → `RegistryError`; against an active version the quality (`accuracy - brier`) must improve ≥ `min_gain`. Plans 4–5 add no new promotion path; they feed this one.
- Phase 5 gates frozen from the spec: win-rate ≥ 55% with 95% CI lower bound > 50%; KL < 0.5 nats; 10% holdout; ≤2,000 pairs (ORPO).
- MPS constraints encoded in the trainer, never assumed: fp16 (no bf16), `attn_implementation="sdpa"`, `PYTORCH_ENABLE_MPS_FALLBACK=1`, `PYTORCH_MPS_*_WATERMARK_RATIO=0.0`, `num_workers=0`, `pin_memory=False`. No bitsandbytes/QLoRA.
- No new runtime dependency: torch et al. live only in `requirements-neural.txt`, behind import guards, with tested failure behavior when absent.
- Commits use explicit `git add <paths>` — never `-A`. One coherent commit per task.
- A gate that cannot be met today (200 real episodes, live win-rate evidence, human sign-off) is recorded as **pending with its reason** — never as passed.

## Review Focus

1. **Torch absent or broken install** → every entry point falls back to the baseline stack, logs, never raises, never changes a verdict. (Task 2.1, 3.2)
2. **Shadow prediction leaks into the run** → shadow outputs are recorded in `cognition_predictions` only; a run-level test proves identical verdict/audit with and without shadow enabled. (Task 2.2)
3. **Promotion without evidence** → registry refuses: no active model, no benchmark, or benchmark not better (incl. equal score). (Tasks 2.2, 3.1)
4. **MPS silent degradation** → trainer writes the constraint env vars/attrs and a test asserts each one. (Task 3.2)
5. **Credential-shaped training data** → curation refuses the offending pair before export; redaction matches the existing event sanitizer. (Task 3.1)

---

## Track 0 — Risks cleared + HEAD made self-sufficient (sequential; orchestrator + fixer)

### Task 0.1: Commit the untracked load-bearing files

**Files:** Create commit from: `orchestrator/approvals.py`, `tests/test_phase0_gate.py`, `tests/test_run_detach.py`, `tests/test_run_approvals.py`, `tools/generate_site_demo.py`, `frontend/src/site/**`, deletion of tracked `src/components/site/index.html`, `tests/test_cognition_advisory_wiring.py` (verify tracked), `tests/test_cognition_retrieval.py` (verify tracked).

- [ ] **Step 1:** Prove the defect: `git archive HEAD | tar -x -C /tmp/x` → `python -m orchestrator approvals` fails `ModuleNotFoundError` (already reproduced 2026-12-07; keep as evidence note).
- [ ] **Step 2:** `git add` the exact untracked paths above + `git rm src/components/site/index.html` + `git add frontend/src/site`. Do not stage anything else.
- [ ] **Step 3:** Commit: `fix: commit the files HEAD depends on (approvals CLI, phase-0/detach tests, site demo)`.
- [ ] **Step 4:** Re-run the archive smoke test: fresh `git archive HEAD` copy → `python -m orchestrator approvals` runs; `python -m unittest tests.test_phase0_gate tests.test_run_detach tests.test_run_approvals` → OK (use the archive copy with the repo `.venv`).

### Task 0.2: Runtime artifacts leave git; preserved source tree is committed

**Files:** Modify `.gitignore`; `git rm --cached .orchestrator/state.db mcp_audit.log`; commit modified tracked sources (`orchestrator/**`, `litellm/validate_gateway.py`, `mcp_governance/**`, `tests/**`, `AGENTS.md`, `skills-lock.json`, `.agents/`).

- [ ] **Step 1:** Add to `.gitignore`: `.orchestrator/*.db`, `.orchestrator/reports/`, `mcp_audit.log`, `.orchestrator/learning.db` (keep `.orchestrator/logs/` rule).
- [ ] **Step 2:** `git rm --cached .orchestrator/state.db mcp_audit.log .orchestrator/learning.db` (untracked now; will be ignored).
- [ ] **Step 3:** Sanity: full suite still passes on the working tree (`.venv/bin/python -m unittest discover -s tests -p "test_*.py"` → `OK`, exit 0) *before* committing sources.
- [ ] **Step 4:** Commit in two logical units: `chore: untrack runtime artifacts (state.db, audit log, learning db)` and `chore: commit preserved tree (lint cleanup, HITL/conflict wiring, AGENTS.md)` — the latter with explicit paths from the modified list only.
- [ ] **Step 5:** Verify `git status` shows a clean tree except genuinely-new work files.

### Task 0.3: Verification tooling + full gate baseline

**Files:** none (environment only); record results in the brief later.

- [ ] **Step 1:** Install gitleaks per `requirements-dev.txt` comment (`~/.local/bin/gitleaks`, darwin-arm64 tarball).
- [ ] **Step 2:** `./verify.sh` end-to-end (includes `src` npm verify — needs network once). Record every section's result verbatim, exit code. Any finding is a new Task 0.4.
- [ ] **Step 3:** Attempt one live run via `tools/gateway.sh start` + a mock-backed CLI smoke; if the gateway cannot reach a provider, record **blocked (quota/network)** — not passed.

### Task 0.4: (conditional) Fix anything verify.sh surfaces

One fixer subagent, bounded to the findings, TDD where behavior changes. None expected beyond gitleaks history noise (decide: `.gitleaks.toml` allowlist entry vs. history rewrite — allowlist entry only, no history rewrite without user approval).

---

## Track 1 — Neural dependency lane (background, starts immediately, parallel to everything)

### Task 1.1: Pin and install the optional neural stack

**Files:** Create `requirements-neural.txt` (pins: `torch`, `trl`, `peft`, `accelerate`, `datasets` — latest darwin-arm64/py3.14-compatible versions resolved by pip freeze after install; record exact resolved versions in the file).

- [ ] **Step 1:** Write `requirements-neural.txt` with a header stating: optional, never installed by the kit, import-guarded consumers.
- [ ] **Step 2:** `.venv/bin/pip install torch trl peft accelerate datasets` (background; ~3 GB, 346 GB free — no disk risk).
- [ ] **Step 3:** Freeze resolved versions into `requirements-neural.txt`; verify `python -c "import torch; print(torch.__version__, torch.backends.mps.is_available())"` → MPS available True on this M5.
- [ ] **Step 4:** Confirm `requirements.txt` unchanged (`git diff --stat requirements.txt` → empty).
- [ ] **Step 5:** Commit `build: pin the optional neural stack (torch/trl/peft) for phases 4-5`.

---

## Track 2 — Phase 4: torch models + shadow mode (subagent lane; disjoint files)

### Task 2.1: A real trainable model behind the existing protocol

**Files:** Create `orchestrator/learning/torch_models.py`; Test: `tests/test_learning_torch_models.py`. Consumes: `NeuralModel`, `TaskSuccessPredictor`, `BaselineSuccessPredictor`, `build_baseline_stack`, `_clamp` from `interfaces.py`; the module function `features(episode, experiences) -> Dict[str, float]` from `features.py`; `ModelVersion` from `models.py`.

- [ ] **Step 1:** Failing tests: `TorchSuccessPredictor` trains on synthetic labeled features and beats/tracks the baseline on a held-out split; `_import_torch()` returns None (module import fails) → constructor raises `LearningError` with "torch not installed"; `build_stack(memory, prefer_torch=True)` returns the baseline stack when torch is missing (no raise).
- [ ] **Step 2:** Implement `_import_torch()` lazy import guard; `TorchSuccessPredictor(TaskSuccessPredictor)` — small logistic model on `features.features()` vector, BCE loss, deterministic seed (fixed `torch.manual_seed`), `.train(dataset)`, `.predict(context)` returning the protocol's `Prediction` shape (clamped via existing `_clamp`), `.save(path)`/`.load(path)` state-dict round-trip; `build_stack(memory, prefer_torch=False)` returning baseline dicts (existing `build_baseline_stack` untouched).
- [ ] **Step 3:** Tests pass with torch installed: `tests.test_learning_torch_models` → OK. Ruff + pyright clean on both files.
- [ ] **Step 4:** Commit `feat(learning): trainable torch predictor behind the NeuralModel protocol`.

### Task 2.2: Shadow mode — predictions recorded, verdicts untouched

**Files:** Modify `orchestrator/learning/engine.py` (or the capture hook site in `supervisor.py` if that is where predictions attach — implementer reads the current wiring and picks the existing single call site); Test: extend `tests/test_cognition_pipeline.py` + new `tests/test_learning_shadow.py`.

- [ ] **Step 1:** Failing tests: with shadow enabled, each dispatched task writes a `cognition_predictions` row tagged `shadow=True`; run report/verdict/audit bytes are identical with shadow on vs off (compare serialized report + event log); `ModelRegistry.promote` refuses (existing `RegistryError`) for: no benchmark row, gain < `min_gain=0.01`, equal or worse score — regression-pinned here so phase 4's registration flow can't bypass it.
- [ ] **Step 2:** Implement `ShadowRunner` (or add to existing pipeline module): loads active version for `TaskSuccessPredictor` via `ModelRegistry.active`, falls back to baseline when absent or torch missing, records predictions via the existing store method, exceptions caught and logged (`shadow_prediction_failed`) — never failing the run.
- [ ] **Step 3:** Wire exactly one call in the supervisor's existing capture/retrieval hook; no other behavior changes.
- [ ] **Step 4:** Tests pass; run-level proof test included. Ruff/pyright clean.
- [ ] **Step 5:** Commit `feat(learning): shadow-mode predictions recorded, verdicts untouched`.

### Task 2.3: Phase-4 demo + bench

**Files:** Create `tools/demo_neural.py`; Test: none (script) — but it must assert its own claims and print PASS/FAIL like `tools/demo_human_gate.py`.

- [ ] **Step 1:** Script: synthetic episodes via the existing offline harness → `MemoryCore` → train `TorchSuccessPredictor` → `ModelRegistry.register` (v1) → benchmark vs baseline → register improved v2 → shadow record → print a verdict line stating which gates were met.
- [ ] **Step 2:** Run it: `DEMO PASSED ...` with real numbers (scores, n cases). Commit `demo: phase-4 shadow vs baseline`.

---

## Track 3 — Phase 5: controlled training with enforced gates (subagent lane; disjoint files)

### Task 3.1: Pair gate as code (win-rate + CI + KL)

**Files:** Modify `orchestrator/learning/curation.py` (or new `gates.py` inside `learning/` if curation.py is beyond ~400 lines — implementer checks); Test: new `tests/test_learning_pair_gate.py`.

- [ ] **Step 1:** Failing tests: synthetic preference pairs with true win-rate 0.62 → gate passes (lower bound > 0.50); win-rate 0.52 → refused with the CI printed; <10 pairs → refused ("insufficient evidence"); any credential-shaped string in a pair → refused before export (reuse existing redaction).
- [ ] **Step 2:** Implement `pair_gate(pairs, *, min_pairs=10, holdout=0.10, win_rate=0.55, kl=0.5) -> GateResult` — deterministic, stdlib `statistics` for CI, returns counts + reasons; wired so `export_jsonl` refuses when the gate fails.
- [ ] **Step 3:** Tests pass. Ruff/pyright clean. Commit `feat(learning): statistical pair gate before any training export`.

### Task 3.2: ORPO/LoRA trainer, import-guarded, MPS-safe

**Files:** Modify `orchestrator/learning/curation.py` (harden the existing `PeftPreferenceTrainer` stub — its frozen signature is `train(pairs: Sequence[PreferencePair], *, out_dir: str) -> Mapping[str, Any]`, its `_require(package)` import guard stays); Test: new `tests/test_learning_trainer.py`. Consumes: `PreferenceCurator.export_jsonl`, `pair_gate` from Task 3.1.

- [ ] **Step 1:** Failing tests: without torch/trl installed (monkeypatched import failure) `train()` returns a typed result `{status: "unavailable", reason: ...}` and writes nothing; with deps present, `_mps_config()` asserts/forces every constraint in Global Constraints (fp16, sdpa, env vars, watermark ratios, workers, pin_memory) — test pins each value; a pair gate failure aborts before any model call.
- [ ] **Step 2:** Implement `PeftPreferenceTrainer.train(pairs, *, base_model: str) -> TrainingResult` — runs the gate first, writes ORPOConfig with the frozen constraints, LoRA target modules minimal, holdout split, returns paths + measured win-rate + KL estimate; `torch`/`trl`/`peft` imported lazily inside the methods only.
- [ ] **Step 3:** Tests pass (both installed and simulated-missing paths). Ruff/pyright clean. Commit `feat(learning): import-guarded ORPO/LoRA trainer with MPS constraints`.

### Task 3.3: Phase-5 synthetic end-to-end + honest gate record

**Files:** Create `tools/demo_training.py`; modify `docs/cognitive-architecture.md` (gate status section).

- [ ] **Step 1:** Script: synthetic preference pairs → `pair_gate` → `PeftPreferenceTrainer.train` with a tiny base model (e.g. `Qwen2.5-0.5B-Instruct` per spec; time-boxed, M5-fp16) → measured win-rate/KL → promotion decision recorded via `ModelRegistry` with `actor="synthetic-demo"`, promotion only if the gate passes and benchmark beats active.
- [ ] **Step 2:** Run it; record actual numbers. If the model download or compute fails: script must exit reporting `TRAINING BLOCKED: <reason>` — never fabricate metrics.
- [ ] **Step 3:** Update `docs/cognitive-architecture.md`: phase 4–5 status, what was proven (numbers), and the remaining real-world gates: ≥200 recorded episodes (repo DB currently 0 — accumulates only from real runs), live win-rate on real pairs, human sign-off for any promotion of a trained model.
- [ ] **Step 4:** Commit `feat(learning): controlled-training demo and gate status`.

---

## Track 4 — Reconcile, full gate, closeout (after all writers report)

- [ ] **Step 1:** Collect every writer's summary; inspect each diff for scope creep/secrets with `git log`/`git diff` per commit range.
- [ ] **Step 2:** One full gate at the settled state: `./verify.sh` (ruff, format-check note, pyright, bandit, gitleaks, full unittest, `src` npm verify) + `node --test frontend/src/design/ frontend/src/features/approvals/ frontend/src/site/` + offline `tools/mock_run.py --workers 2` → record command, output, exit code for each.
- [ ] **Step 3:** Docs: README test count set to the **final measured number**; append today's session entry to `INSTRUCTIONSANDWORKDONE.md` §12 in the mandated format (git state, work, verification with commands/exits, security, commits, remaining issues — including every unmet gate with its reason).
- [ ] **Step 4:** Push decision: 15 commits are ahead of origin; push only on explicit user approval.
- [ ] **Step 5:** Final report per AGENTS.md §12 (requirements, agents, models, files, tests, review findings, remaining issues).

## Honest "done" definition for today

Shipped with evidence: all five phases code-complete; phases 4–5 proven on synthetic data with recorded numbers; HEAD self-sufficient; gate tooling complete (gitleaks live); ruff/pyright/bandit/tests green. Explicitly **not** claimable today: 200-episode accumulation, live-model win-rate, human promotion sign-off, OS provisioning — each recorded as pending with its blocker.
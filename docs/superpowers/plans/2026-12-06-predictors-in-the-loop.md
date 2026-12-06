# Predictors in the Loop — Phase 3 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Put the phase-1 predictors into the runtime loop as config-gated advisories — capability ranking, rework cap, human-ask — with every application recorded and scored helped/neutral/hurt, defaulting to `off` so a fresh install behaves exactly as today.

**Architecture:** `learning/advisory.py` mirrors the phase-1 lesson pipeline (select active model with baseline fallback → compute a provenance-carrying `Advisory` bundle → record `cognition_applications` rows → score by the same fixed rule). The supervisor calls it at its three existing decision points (`_advisory_for`, the rework-limit decision, the human-gate pause path), all gated on `cognitive_advisory_mode` (`off|shadow|live`), all fail-soft. No new dependency, no new layer, no behavior change at `off`.

**Tech Stack:** Python 3.14 stdlib only; SQLite WAL (additive `cognition_applications` migration); unittest.

**Spec:** `docs/superpowers/specs/2026-12-06-predictors-in-the-loop-design.md` — read it first. Phases/gates and invariants: `docs/cognitive-architecture.md`.

## Global Constraints

- Runtime dependencies stay exactly `litellm==1.110.0`, `PyYAML>=6.0`, `cryptography>=42.0`, `cbor2>=5.6`. **Phase 3 adds zero packages.**
- `state.db` is only ever **read**; `learning.db` is the single durable learning store; new tables are prefixed `cognition_`.
- Advisories are advisory-only: the rework advisory may only *lower* the effective limit within `[cognitive_rework_floor, config.max_rework]`; the human-ask advisory only *adds* a pause, never suppresses a declared gate; prompt injection only *appends* a `<predictor_advisory>` block. Nothing learned may change a verdict, a permission or a capability rule.
- `cognitive_advisory_mode` defaults to `off`; an unknown mode raises `ConfigurationError` at config load.
- Every advisory path is fail-soft: a broken advisory engine degrades to "no advisory" and logs; it never changes a run's outcome.
- Commit only the exact files each task lists (`git add <paths>`); never `git add -A` — the tree has unrelated uncommitted changes.
- Verification baseline (re-run after each commit; never assume): `python -m unittest discover -s tests` → 938+ tests OK; `ruff check .` clean; `ruff format --check` on touched files clean; `pyright orchestrator/` 0 errors; `bandit -r orchestrator/ -s B608` clean.

## Review Focus

| # | Input / condition | Expected behaviour | Owning task |
|---|---|---|---|
| 1 | Mode `off` | byte-identical behaviour to phase 2: no advisory rows, no log lines beyond today's, prompt text unchanged | 3.1/3.4 |
| 2 | Mode `live` with 10 recorded episodes (< `cognitive_min_episodes` 200) | advisories withheld (the evidence floor); run promotes predicates as today; nothing crashes | 3.1 |
| 3 | Advisory engine broken (store raises, predictor raises) | supervisor logs `cognition_advisory_failed`, the run reaches its verdict, no advisory injected, no partial rows | 3.2/3.4 |
| 4 | A task with a declared human gate plus a human-ask advisory | the declared gate still fires first; the advisory pause is additive; the run never silently proceeds past the gate | 3.4 |
| 5 | Re-scoring the same run twice | no duplicate/contradictory application rows; the second run updates outcomes in place | 3.1 |
| 6 | Signature with zero recorded episodes, mode `live`, above the episode floor | `advisory_for` returns `None` (no evidence rule); the human-ask advisory is not raised | 3.1 |

---

## Task 3.1: Advisory config + engine + application store

**Files:**
- Modify: `orchestrator/config.py` (appended, mirrored shape to `evidence_runs`/`models` fields), `orchestrator/learning/store.py` (append `cognition_applications` to `_SCHEMA` and `_COGNITION_TABLES`, add the three methods), `orchestrator/learning/models.py` (id builder)
- Create: `orchestrator/learning/advisory.py`, `tests/test_cognition_advisory.py`

**Interfaces:**
- Consumes: `interfaces.py` (`NeuralModel` stack, `SelectionCandidate`, `SelectionDecision`, `build_baseline_stack`, `PRIOR`), `evaluation.py` (`ModelRegistry.active(name) -> Optional[ModelVersion]`), `memory.py` (`store.signature_outcomes`, `store.episodes`), `engine.py`'s Application-outcome vocabulary (`ApplicationOutcome`).
- Produces:
  - `AdvisoryMode(str, Enum)` — `OFF`/`SHADOW`/`LIVE`, values `"off"`/`"shadow"`/`"live"`.
  - `Advisory` frozen dataclass: `signature: str, success_prediction: float, confidence: float, capabilities: Tuple[SelectionDecision, ...], rework_cap: Optional[int], human_ask: bool, why: str, model_name: str, model_version: str, samples: int`.
  - `AdvisoryEngine(memory: MemoryCore, registry: ModelRegistry, config: Mapping[str, Any])` with:
    - `advisory_for(task: str, *, signature: str, context: Optional[Mapping[str, Any]] = None, run_id: str = "") -> Optional[Advisory]` — `None` when mode is OFF, when mode is LIVE and recorded episodes < `config["cognitive_min_episodes"]`, or when the signature has zero recorded episodes (the design's withholding rule); otherwise picks `registry.active(name)` per predictor falling back to the baseline stack, computes the bundle, and — only when `run_id` is non-empty — records three `cognition_applications` rows (kinds `success`, `rework_cap`, `human_ask`; `actual`/`outcome` empty). One call per task; later hooks read the recorded rows instead of recomputing.
    - `recorded(run_id: str) -> Dict[str, str]` — the already-recorded advisory for a run, `{kind: advised}`; empty dict when nothing was recorded.
    - `render(advisory: Advisory, role: str = "planner") -> str` — a `<predictor_advisory>` block: banner with "advisory only; never overrides", provenance (`model_name`/`model_version`), the numbers, the ranked capabilities, and `why`.
    - `score_run(run_id: str, *, state: str, rework_total: int, human_asked: bool) -> int` — the fixed rule (`completed, no rework → HELPED`; `completed, rework → NEUTRAL`; `failed/rejected → HURT`; else UNKNOWN), updating each application's `actual`/`outcome` via `set_cognition_application_outcome`; returns the number of rows written; idempotent (re-scoring updates in place).
  - store: `insert_cognition_application(run_id: str, subject: str, kind: str, advised: str, note: str) -> str` (generates and returns the id), `cognition_applications(run_id: Optional[str] = None, *, outcome: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]`, `set_cognition_application_outcome(application_id: str, actual: str, outcome: ApplicationOutcome, note: str) -> None`.
  - `models.py`: `new_cognition_application_id()` → `CAP-` (same style as `new_lesson_id`).

- [ ] **Step 1:** Write the failing test `tests/test_cognition_advisory.py` (names: `test_off_mode_withholds_everything` (mode OFF → `advisory_for` returns None and no rows), `test_live_mode_withholds_below_the_evidence_floor` (mode live, 10 episodes, min 200 → None), `test_cold_signature_is_withheld_in_live_mode` (mode live, 25 episodes overall but zero for the queried signature → None), `test_shadow_mode_advises_and_records` (mode shadow, 3 episodes for the signature → Advisory returned with `samples == 3`, `model_name == "task_success"`, three stored rows), `test_registry_active_version_beats_the_baseline` (register + promote a version named `task_success` → the bundle's `model_name`/`model_version` come from it), `test_human_ask_needs_evidence_and_low_confidence` (2 failed episodes for a signature → `human_ask is True`; zero episodes → None; all-success episodes → False), `test_rework_cap_respects_configured_bounds` (context `signature` base rate 0.25 over 8 episodes → `rework_cap == 2` default; a cap above `config.max_rework` clamps down; below `cognitive_rework_floor` is ignored), `test_scoring_rule_table` (completed/rework/failed/unknown states → HELPED/NEUTRAL/HURT/UNKNOWN rows), `test_rescoring_is_idempotent` (score twice → same rows, updated in place, no duplicates), `test_render_is_advisory_and_carries_provenance` (assert the text contains "advisory", "never overrides", the model name+version and the numbers)). Fixtures: build a `LearningStore` over a temp `learning.db` and real episodes via `upsert_episode`; models from `build_baseline_stack` (real objects, no mocks).
- [ ] **Step 2:** Run `.venv/bin/python -m unittest tests.test_cognition_advisory -v` → expect ImportError/AttributeError (no module).
- [ ] **Step 3:** Implement the config fields (with `ConfigurationError` on unknown mode / bad bounds), the `cognition_applications` table + methods, the id builder, and `advisory.py`.
- [ ] **Step 4:** Re-run the module → all pass.
- [ ] **Step 5:** Lint + types + regression: `.venv/bin/ruff check orchestrator/ tests/test_cognition_advisory.py && .venv/bin/ruff format --check orchestrator/learning tests/test_cognition_advisory.py && .venv/bin/pyright orchestrator/ && .venv/bin/python -m unittest tests.test_learning_loop tests.test_cognition_store tests.test_cognition_evaluation`
- [ ] **Step 6:** Commit:
  `git add orchestrator/config.py orchestrator/learning/store.py orchestrator/learning/models.py orchestrator/learning/advisory.py tests/test_cognition_advisory.py && git commit -m "feat(learning): advisory engine with config modes and scored applications"`

## Task 3.2: Supervisor hooks (prompt, rework, scoring)

**Files:**
- Modify: `orchestrator/supervisor.py` (engine construction beside `_learning_engine`; `_advisory_for` extension; the rework-limit decision; scoring beside `_capture_experience`)
- Test: `tests/test_cognition_advisory_wiring.py`

**Interfaces:**
- Consumes: Task 3.1 (`AdvisoryEngine`, `Advisory`, `AdvisoryMode`, `cognition_applications`).
- Produces (inside `Supervisor`):
  - `_advisory_engine(self) -> Optional[AdvisoryEngine]` — lazily built from `self._learning_engine()`; `None` (and no logging) when the engine is unavailable or the config has no mode set. Mirrors `_learning_engine`'s fail-soft shape.
  - `_advisory_for(self, run_id, task, log, role="planner")` extended: mode LIVE appends `engine.render(advisory, role)` after the lesson block; mode SHADOW records and logs `cognition_advisory_shadow` without touching the prompt; OFF leaves the method's output identical.
  - The rework-limit decision: mode LIVE reads the recorded advisory via `engine.recorded(run_id)["rework_cap"]` (recorded once at planning time — no recompute) and sets `effective = min(self.config.max_rework, int(cap) or self.config.cognitive_rework_cap_default)`; logs `cognition_rework_advisory` with `old`, `new`, model name/version; an advisory engine failure logs `cognition_advisory_failed` and keeps `self.config.max_rework`.
  - A `_score_advisory(self, run_id, log)` called beside `_capture_experience` after a terminal run: scores this run's applications, logs `cognition_advisory_scored` (count) or `cognition_advisory_scoring_failed`; never raises.

- [ ] **Step 1:** Write the failing test `tests/test_cognition_advisory_wiring.py` (names: `test_off_mode_prompt_and_events_are_identical` (mode off; capture the planner prompt + event list from a mock run; assert no `predictor_advisory` substring and no `cognition_advisory_*` events — compare against the same run shape used by `tests/test_cognition_pipeline.py`), `test_shadow_mode_records_without_injecting` (mode shadow; assert application rows exist for the run, the prompt contains no `predictor_advisory`, and `cognition_advisory_shadow` fired), `test_live_mode_appends_the_advisory_block` (mode live with enough episodes; assert the prompt contains `<predictor_advisory>` with provenance), `test_rework_advisory_only_lowers_the_limit` (mode live; a signature whose advisory cap is 1 with `max_rework` 2 → the logged event carries old=2,new=1; a broken engine leaves new=2), `test_advisory_failure_never_fails_the_run` (monkeypatch the engine to raise; run a mock task; assert the run still completes and `cognition_advisory_failed` logged), `test_scoring_runs_after_terminal_capture` (mock run completes; `cognition_advisory_scored` logged; applications carry outcomes)).
- [ ] **Step 2:** Run `.venv/bin/python -m unittest tests.test_cognition_advisory_wiring -v` → expect failure (no wiring).
- [ ] **Step 3:** Implement the four hooks, each fail-soft, reusing the existing `_learning_engine`/`_engine` construction pattern; keep the OFF path literally unchanged.
- [ ] **Step 4:** Re-run the module → all pass.
- [ ] **Step 5:** Full verification: `.venv/bin/python -m unittest discover -s tests && .venv/bin/ruff check . && .venv/bin/ruff format --check orchestrator/supervisor.py tests/test_cognition_advisory_wiring.py && .venv/bin/pyright orchestrator/ && .venv/bin/bandit -r orchestrator/ -s B608 -q`
- [ ] **Step 6:** Commit:
  `git add orchestrator/supervisor.py tests/test_cognition_advisory_wiring.py && git commit -m "feat(learning): wire predictor advisories into supervisor prompt, rework and scoring"`

## Task 3.3: Human-ask advisory gate

**Files:**
- Modify: `orchestrator/supervisor.py` (the `_human_gate`/`_pause_for_human` path), `orchestrator/learning/cli.py` (`advisory`, `applications`, `score` subcommands), `docs/learning.md` (modes + commands), `docs/cognitive-architecture.md` (phase 3 status line)
- Test: `tests/test_cognition_advisory_gate.py`

**Interfaces:**
- Consumes: Task 3.2 (`_advisory_engine`, the event vocabulary), the existing `_pause_for_human` mechanism and `AssignmentStatus` flow.
- Produces:
  - In the human-gate evaluation, mode LIVE: for each unfinished task whose recorded advisory says `human_ask` (read via `engine.recorded(run_id)`, never recomputed), the run pauses with reason `advisory human-ask: <model> <version> at <confidence> on <signature>` through the *existing* pause path; declared gates are evaluated first and unchanged; SHADOW records the application row but does not pause; OFF unchanged.
  - CLI: `advisory <task> --signature X --json` (recomputes the bundle without recording it — pass no `run_id`), `applications [--run RUN] [--outcome helped|neutral|hurt|unknown] [--limit N] --json`, `score <run_id>` (re-score idempotently).

- [ ] **Step 1:** Write the failing test `tests/test_cognition_advisory_gate.py` (names: `test_advisory_pause_is_additive_to_a_declared_gate` (a task with a real declared gate + an advisory human-ask in live mode: the declared gate still resolves first; when the human accepts, the advisory pause also fires; the run completes), `test_shadow_mode_does_not_pause` (shadow; advisory says human-ask; run completes without a pause; application row recorded), `test_off_mode_never_pauses` (off; no pause, no rows), `test_pause_reason_carries_provenance` (the pause reason contains model name, version, confidence), `test_cli_advisory_and_applications` (capsys JSON: `advisory` returns the bundle shape; `applications` returns rows with outcomes; `score` re-scores idempotently)).
- [ ] **Step 2:** Run `.venv/bin/python -m unittest tests.test_cognition_advisory_gate -v` → expect failure.
- [ ] **Step 3:** Implement the gate hook + the three CLI subcommands; update the two docs.
- [ ] **Step 4:** Re-run the module → all pass.
- [ ] **Step 5:** Full verification + demo: `.venv/bin/python -m unittest discover -s tests && .venv/bin/ruff check . && .venv/bin/ruff format --check orchestrator/supervisor.py orchestrator/learning/cli.py docs/ tests/test_cognition_advisory_gate.py && .venv/bin/pyright orchestrator/ && .venv/bin/bandit -r orchestrator/ -s B608 -q` then a shadow-mode end-to-end mock run into a temp state dir with `cognitive_advisory_mode=shadow` (via the runtime config API), asserting `python -m orchestrator.learning applications --json` shows scored rows and the planner prompt contains no `predictor_advisory`; record the measured counts in the ledger.
- [ ] **Step 6:** Commit:
  `git add orchestrator/supervisor.py orchestrator/learning/cli.py docs/learning.md docs/cognitive-architecture.md tests/test_cognition_advisory_gate.py && git commit -m "feat(learning): advisory human-ask gate and the advisory CLI"`

## Phase 3 exit

Phase 3 is done when: advisories are computed with provenance and recorded in every mode, the three hooks are fail-soft and gated, every application is scored helped/neutral/hurt with the fixed rule, and an end-to-end shadow-mode demo shows scored rows with the prompt untouched. Live activation stays a human decision (`cognitive_advisory_mode=live`), and the phase-4 signal gate reads the same scored rows.
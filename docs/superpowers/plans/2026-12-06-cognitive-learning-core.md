# Cognitive Learning Core Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give CAT a centralized, agent-independent Cognitive Learning Core: three memory types (episodic, semantic, procedural), an experience capture/evaluation pipeline, interfaces for future neural models, model versioning/benchmark/rollback, a curated preference dataset, and a live read-only website — with no new runtime dependencies and no change to any existing guarantee.

**Architecture:** Two systems sharing one core and one contract. (A) Continuous learning runs inside every run: collect experiences from a finished run (read-only from `state.db`) → three-type memory in `learning.db` → retrieval → advisory adaptation. (B) Controlled neural training runs periodically offline: curate + validate → train → benchmark on held-out evidence → promote only improvements, rollback always available. The contract is the `NeuralModel` protocol, the `ModelRegistry` (immutable, audited versions) and the `Benchmark` (seed + dataset hash + code version pinned). Everything extends the existing `orchestrator/learning/` package — there is exactly one durable learning store and one audit trail.

**Tech Stack:** Python 3.14 stdlib only (no new dependencies; optional adapters are import-guarded). SQLite (WAL, `BEGIN IMMEDIATE`, additive migrations). Later phases, each gated: `sqlite-vec` (vectors inside the same SQLite file), `nomic-embed-text` via the existing LiteLLM gateway + Ollama, PyTorch MPS fp16 + TRL + PEFT (LoRA), ORPO for preference learning.

**Spec:** `docs/cognitive-architecture.md` (architecture, invariants, phase gates, research decisions) — read it first.

## Global Constraints

- Runtime dependencies stay exactly `litellm==1.110.0`, `PyYAML>=6.0`, `cryptography>=42.0`, `cbor2>=5.6`. **Phase 1 adds zero packages.**
- New tables are prefixed `cognition_` and live in the existing `learning.db`. `state.db` is only ever **read** by this subsystem.
- Ruff: line-length 100, rules `E4,E7,E9,F,B,SIM,I`, double quotes; `pyright orchestrator/` must stay at 0 errors.
- Commit only the exact files each task lists (`git add <paths>`); never `git add -A` — the tree has unrelated uncommitted changes.
- Lessons/predictions are **advisory only**: they may shape prompts, never policy, permissions, capabilities or verdicts.
- Every capture path is fail-soft: a broken memory degrades retrieval, never the run outcome.
- Verification baseline (re-run after each commit; never assume): `python -m unittest discover -s tests` → **837 tests, OK, ~41 s**; `ruff check .` clean; `pyright orchestrator/` 0 errors.

## Current state (verified 2026-12-06)

- Everything is unbuilt except documentation and the first red test.
- `tests/test_cognition_store.py` exists and **fails by design** (`ImportError`: `Episode` etc. are not yet in `orchestrator/learning/models.py`). That is Task 1.1's red state — do not delete it, do not skip it.
- `docs/cognitive-architecture.md` (reference) and this plan (executable) are the two documents to work from.
- The tree has unrelated uncommitted changes; only touch the files each task names.

## Review Focus

| # | Input / condition | Expected behaviour | Owning task |
|---|---|---|---|
| 1 | Run finished with malformed/missing data (no subtasks, empty events, bad JSON) | capture returns `None`, logs `cognition_capture_failed`, run still reaches its verdict | 1.4 |
| 2 | Two runs terminal at once on the same `learning.db` | no lost or duplicated episodes (WAL + `BEGIN IMMEDIATE` + idempotent upsert on run/task/kind) | 1.1 |
| 3 | An older `learning.db` (pre-cognition schema) opened by this code | additive migration adds tables, existing rows untouched | 1.1 |
| 4 | Embedding provider unconfigured or failing | retrieval returns token-matched results, `fallback=True`, never raises, never returns non-validated lessons | 1.2/1.3 |
| 5 | Promote/rollback with no active model, no benchmark, or nothing to restore | explicit typed error, no partial state change, audit row still written | 1.6 |
| 6 | Credential-shaped strings in captured evidence | redaction matches the existing event sanitizer; curation refuses offending pairs | 1.4/1.7 |

---

## Task 1.1: Cognitive data model + episodic store

**Files:**
- Modify: `orchestrator/learning/models.py` (append), `orchestrator/learning/store.py` (append), `orchestrator/learning/__init__.py` (exports)
- Test: `tests/test_cognition_store.py` (already written, currently red)

**Interfaces:**
- Consumes: the existing `LearningStore` plumbing (`_connect`, `_write`, `_conn`, `_lock`) and dataclass/id conventions in `models.py`.
- Produces, in `models.py`: `MemoryKind`, `EpisodeOutcome` (SUCCESS/UNVERIFIED/PARTIAL/FAILED/BLOCKED/CANCELLED), `ExperienceKind` (SUCCESS/FAILURE/CORRECTION/FEEDBACK/EVIDENCE), `FailureFamily`; frozen dataclasses `Episode`, `Experience`, `SemanticFact`, `ProceduralStrategy`, `RetrievalResult`, `PredictionRecord`, `ModelVersion`, `BenchmarkResult`, `PreferencePair`, `EvalCase`; id builders `new_episode_id()` → `EPI-`, `new_experience_id()` → `EXP-`, `new_prediction_id()` → `PRD-`, `new_benchmark_id()` → `BEN-`, `new_preference_id()` → `PREF-` (same style as `new_lesson_id`).
  - `Episode`: `episode_id, run_id, task_id: Optional[str], kind: str, outcome: EpisodeOutcome, signature: str, summary: str, role: str, model_alias: str, domain_pack: str, request: str, metrics: Mapping[str, Any], context: Mapping[str, Any], created_at: str`
  - `Experience`: `experience_id, episode_id, kind: ExperienceKind, source: str, source_ref: str, detail: str, payload: Mapping[str, Any], created_at: str`
  - `PredictionRecord`: `prediction_id, episode_id, model_name, version, target, subject, predicted: float, actual: Optional[float], created_at`
  - `ModelVersion`: `model_name, version, status: str, implementation: str, artifact: Mapping[str, Any], metrics: Mapping[str, Any], created_at, promoted_at: Optional[str], promoted_by: Optional[str], retired_reason: Optional[str]`
  - `BenchmarkResult`: `benchmark_id, model_name, version, dataset: Mapping[str, Any], metrics: Mapping[str, Any], created_at, created_by: str`
  - `PreferencePair`: `pair_id, episode_id, target, context: Mapping[str, Any], chosen: str, rejected: str, evidence: Tuple[str, ...], weight: float, created_at`
- Produces, in `store.py` (append to the module `_SCHEMA` string and add methods): `cognition_episodes` (PK `episode_id`, UNIQUE `(run_id, task_id, kind)`), `cognition_experiences`, `cognition_predictions`, `cognition_models` (PK `(model_name, version)`), `cognition_benchmarks`, `cognition_preferences`; methods `upsert_episode(Episode) -> Tuple[Episode, bool]`, `episode(str)`, `episode_for_run(str, kind=None)`, `episodes(*, limit=50, outcome=None, kind=None, signature=None)`, `insert_experience(Experience)`, `experiences(str, *, kind=None)`, `signature_outcomes(str)`, `insert_prediction`, `predictions(model_name, *, version=None)`, `register_model(name, version, *, implementation, artifact=None, metrics=None)`, `set_model_status(name, version, status, *, actor, reason=None)`, `models(name=None)`, `active_model(name)`, `insert_benchmark(...)`, `benchmarks(name, *, limit=20)`, `insert_preference_pair`, `preference_pairs(*, limit=1000)`, `count_preference_pairs()`.

- [ ] **Step 1:** Confirm the red test fails
  Run: `.venv/bin/python -m unittest tests.test_cognition_store -v` → expect `ImportError`.
- [ ] **Step 2:** Add the enums, dataclasses and id builders to `models.py`
  Mirror the existing style (`from __future__ import annotations`, frozen `@dataclass`, `as_dict()` where a store write needs it, `Mapping[str, Any]` for JSON columns, `to_iso(utc_now())` defaults for `created_at`).
- [ ] **Step 3:** Add the `cognition_*` tables and the store methods to `store.py`
  Append the tables to the module-level `_SCHEMA` string (so `IF NOT EXISTS` runs in `_connect` for existing databases — this is the additive migration), add `_row_to_episode`-style converters, and implement each method inside the existing `self._lock` / `self._write()` pattern. `upsert_episode` must be idempotent on `(run_id, task_id, kind)`: insert when absent, otherwise update the payload and return `(episode, False)`.
- [ ] **Step 4:** Export the new names from `orchestrator/learning/__init__.py` (`__all__` included).
- [ ] **Step 5:** Run the tests
  Run: `.venv/bin/python -m unittest tests.test_cognition_store -v` → expect all 10 pass.
- [ ] **Step 6:** Lint/type/regress
  Run: `.venv/bin/ruff check orchestrator/learning tests/test_cognition_store.py && .venv/bin/ruff format --check orchestrator/learning && .venv/bin/pyright orchestrator/ && .venv/bin/python -m unittest tests.test_learning_loop tests.test_learning_api tests.test_learning_roles tests.test_learning_embeddings`
- [ ] **Step 7:** Commit
  `git add orchestrator/learning/models.py orchestrator/learning/store.py orchestrator/learning/__init__.py tests/test_cognition_store.py && git commit -m "feat(learning): cognitive data model and episodic store"`

## Task 1.2: Embedding / vector abstraction

**Files:**
- Create: `orchestrator/learning/vector.py`
- Test: `tests/test_cognition_vector.py`

**Interfaces:**
- Consumes: nothing beyond `orchestrator/learning/embeddings.py` (`embed_texts`, `embedding_enabled`) — delegate to it, never reimplement the gateway call.
- Produces: `EmbeddingProvider` protocol (`embed_texts(Sequence[str]) -> Optional[List[List[float]]]`), `VectorIndex` protocol (`upsert(keys, vectors, payloads)`, `search(vector, *, limit) -> List[Tuple[str, float]]`), `LiteLLMEmbeddingProvider` (returns `None` when unconfigured, never raises), `LocalVectorIndex` (in-process cosine), `SentenceTransformersProvider` and `QdrantVectorIndex` (raise `VectorUnavailable` naming the missing package; **never imported at module load**).

- [ ] **Step 1:** Write the failing test (names: `test_protocols_are_satisfied_by_a_fake_provider`, `test_unconfigured_litellm_provider_returns_none_without_raising`, `test_local_index_ranks_by_cosine`, `test_sentence_transformers_adapter_reports_unavailable_when_not_installed`, `test_qdrant_adapter_reports_unavailable_when_not_installed`, `test_optional_adapters_are_not_imported_at_module_import` — the last asserts `qdrant_client`/`torch`/`sentence_transformers` are absent from `sys.modules` after importing the module).
- [ ] **Step 2:** Run it, confirm failure. **Step 3:** Implement `vector.py`. **Step 4:** Run it, confirm pass. **Step 5:** Lint + pyright + the learning regression suite. **Step 6:** Commit `feat(learning): embedding and vector abstraction behind protocols`.

## Task 1.3: MemoryCore and derived features

**Files:**
- Create: `orchestrator/learning/memory.py`, `orchestrator/learning/features.py`
- Test: `tests/test_cognition_memory.py`

**Interfaces:**
- Consumes: Task 1.1 (`Episode`, `Experience`, store methods, `LessonStatus`), Task 1.2 (`EmbeddingProvider`, `VectorIndex`).
- Produces: `MemoryCore(store, *, embedding_provider=None, vector_index=None)` with `remember(episode, experiences)`, `episodes(...)`, `episode(id)`, `experiences(id, *, kind=None)`, `semantic_memory(*, limit=20, signature=None)`, `procedural_memory(*, limit=20, signature=None)`, `retrieve(query, *, kinds=..., limit=10) -> RetrievalResult`, `features(episode, experiences) -> Dict[str, float]`.
  - Semantic memory = **validated lessons only** + per-signature statistics ("signature X: 7 successes / 9 episodes"). Never proposed lessons.
  - Procedural memory = validated lessons + successful workflow traces derived from SUCCESS/CORRECTION experiences.
  - `retrieve` uses the embedding provider when supplied, else token overlap; sets `RetrievalResult.source` to `"embedding"`/`"token"` and `fallback` accordingly.
  - `features.py` produces the stable, explainable feature vector a future model trains on (base rates, counts, role/scope flags).

- [ ] **Step 1:** Write the failing test (7 cases as listed in the architecture doc). **Step 2–3:** Implement `memory.py` + `features.py`. **Step 4:** Run, confirm pass. **Step 5:** Lint + pyright + regression. **Step 6:** Commit `feat(learning): MemoryCore with episodic, semantic and procedural memory`.

## Task 1.4: Experience collector and evaluator

**Files:**
- Create: `orchestrator/learning/experience.py`
- Test: `tests/test_cognition_experience.py`

**Interfaces:**
- Consumes: Task 1.3 (`MemoryCore`), the real `orchestrator.store.Store` (read-only use) and the verdict vocabulary in `orchestrator/reporting.py`.
- Produces: `RunSource` protocol (`get_run`, `subtasks`, `events`), `ExperienceCollector(memory, source, *, events_limit=4000)` with `capture(run_id) -> Optional[Episode]` (None when the run is unknown or not terminal) and `capture_if_new(run_id)`; `run_outcome(run, subtasks) -> EpisodeOutcome` mapping `verified_success→SUCCESS`, `implemented_unverified→UNVERIFIED`, `partial→PARTIAL`, `failed/blocked/cancelled`; `episode_signature(...) -> str` in the existing short deterministic class style (`qa_reject:tests_failed`).
  - Captures per run: SUCCESS (per successful subtask), FAILURE (per failed subtask, with signature and `last_error`), CORRECTION (rework counts, repeated-signature detection), FEEDBACK (`approval_*` events with decision and reason), EVIDENCE (files modified, tests run/failed, token usage, denials).

- [ ] **Step 1:** Write the failing test (10 cases, including `test_capture_never_raises_on_malformed_source` and `test_capture_against_a_real_state_database` which builds a run with the real `Store`). **Step 2–3:** Implement. **Step 4:** Run, confirm pass. **Step 5:** Lint + pyright + regression. **Step 6:** Commit `feat(learning): experience capture and outcome evaluation`.

## Task 1.5: Neural model interfaces and baselines

**Files:**
- Create: `orchestrator/learning/interfaces.py`
- Test: `tests/test_cognition_interfaces.py`

**Interfaces:**
- Consumes: Task 1.3 (`MemoryCore`, `features`), `FailureFamily` from Task 1.1.
- Produces: `NeuralModel` ABC (`name`, `version`, `describe()`); `TaskSuccessPredictor.predict(task, context) -> float`; `ActionQualityEstimator.estimate(action, context) -> float`; `FailureClassifier.classify(failure, context) -> FailureClass`; `AgentToolSelector.select(candidates, context) -> Tuple[SelectionDecision, ...]`; `ConfidenceEstimator.calibrate(prediction, context) -> float`; dataclasses `FailureClass`, `SelectionCandidate`, `SelectionDecision`; `build_baseline_stack(memory) -> Dict[str, NeuralModel]` returning `BaselineSuccessPredictor` (signature base rate, 0.5 prior), `BaselineActionQualityEstimator`, `BaselineFailureClassifier` (tests failed→VERIFICATION_GAP, scope/permission→PERMISSION_DENIED, repeated signature→REWORK_LOOP, else UNKNOWN), `BaselineAgentToolSelector` (history → capability coverage → least privilege → cost), `BaselineConfidenceEstimator` (shrinkage toward the prior by sample count).

- [ ] **Step 1:** Write the failing test (6 cases). **Step 2–3:** Implement. **Step 4:** Run, confirm pass. **Step 5:** Lint + pyright. **Step 6:** Commit `feat(learning): neural model interfaces with deterministic baselines`.

## Task 1.6: Model registry, benchmark, promotion, rollback

**Files:**
- Create: `orchestrator/learning/evaluation.py`
- Test: `tests/test_cognition_evaluation.py`

**Interfaces:**
- Consumes: Task 1.1 (`ModelVersion`, `BenchmarkResult`, `EvalCase`, store methods), Task 1.5 (`NeuralModel`).
- Produces: `Benchmark(memory, *, limit=20)` → `cases()` (deterministic, held out by run); `ModelRegistry(store)` → `register(name, version, *, implementation, artifact=None, metrics=None)`, `benchmark(name, version, model, cases) -> BenchmarkResult` (metrics `accuracy`, `brier`, `calibration_error`, `n`; pins `seed`, `dataset_hash`, `code_version`), `promote(name, version, *, actor, min_gain=0.01)`, `rollback(name, *, actor, reason)`, `active(name)`, `history(name)`, `improvement_curve(name)`. Promotion is impossible without a benchmark row showing a gain over the active version.

- [ ] **Step 1:** Write the failing test (8 cases). **Step 2–3:** Implement. **Step 4:** Run, confirm pass. **Step 5:** Lint + pyright. **Step 6:** Commit `feat(learning): model versioning, benchmark, promotion and rollback`.

## Task 1.7: Curated dataset export and gated trainer

**Files:**
- Create: `orchestrator/learning/curation.py`
- Test: `tests/test_cognition_curation.py`

**Interfaces:**
- Consumes: Task 1.3 (`MemoryCore`), Task 1.1 (`PreferencePair`).
- Produces: `PreferenceCurator(memory)` → `collect() -> List[PreferencePair]` (episodes plus `HELPED`→chosen / `HURT`→rejected applications), `validate(pairs) -> ValidationReport` (required keys, weight bounds, redaction check), `export_jsonl(path) -> int`; `NeuralTrainer` ABC (`train(pairs, *, out_dir) -> Mapping[str, Any]`); `PeftPreferenceTrainer(*, min_pairs=200, base_model)` — import-guarded, raising `InsufficientData` below the gate and `TrainingUnavailable` (naming the missing package) when torch/trl are absent.

- [ ] **Step 1:** Write the failing test (6 cases). **Step 2–3:** Implement. **Step 4:** Run, confirm pass. **Step 5:** Lint + pyright. **Step 6:** Commit `feat(learning): preference curation and gated trainer boundary`.

## Task 1.8: Wiring, CLI, docs

**Files:**
- Modify: `orchestrator/supervisor.py` (one hook), `orchestrator/learning/cli.py`, `orchestrator/learning/__main__.py` (only if the entry point needs it), `README.md` (one Layout row + one paragraph)
- Test: `tests/test_cognition_pipeline.py`

**Interfaces:**
- Consumes: Tasks 1.1–1.7.
- Produces: `Supervisor._capture_experience(run_id, log)` — built from `self._learning.store`, called immediately after `_capture_learning(run_id, log)`, emits `cognition_episode_captured` / `cognition_capture_failed`, never raises (mirror the existing `_capture_learning` pattern exactly). CLI subcommands `episodes`, `episode <id>`, `memories`, `models`, `benchmark <name> <version>`, `promote <name> <version> --actor`, `rollback <name> --actor --reason`, `export-preferences <path>` — read-only except promote/rollback, all `--json`-capable, following the existing `_engine(args)` / `_emit(payload, as_json)` pattern.

- [ ] **Step 1:** Write the failing test: `test_end_to_end_run_produces_an_episode` (offline mock run, real `state.db` — reuse the fixture pattern in `tests/test_learning_loop.py`), `test_hook_failure_never_fails_the_run`, `test_hook_is_idempotent_on_resume`, and the four CLI tests.
- [ ] **Step 2:** Run, confirm failure. **Step 3:** Implement the hook and CLI. **Step 4:** Run, confirm pass. **Step 5:** Full verification: `unittest discover -s tests`, `ruff check .`, `ruff format --check .`, `pyright orchestrator/`, `bandit -r orchestrator/learning -s B608 -q`. **Step 6:** Demo: `.venv/bin/python tools/mock_run.py --workers 2` then `.venv/bin/python -m orchestrator.learning episodes --json`. **Step 7:** Commit `feat(learning): capture experiences after every run and expose the CLI`.

## Task 1.9: Live website (no agent in the loop)

**Files:**
- Create: `orchestrator/webui/static/{index.html,app.js,styles.css}`
- Modify: `orchestrator/api.py` (static routes + cognitive-core JSON routes), `README.md`
- Test: `tests/test_webui.py`

**Interfaces:**
- Consumes: Tasks 1.1–1.8 (`MemoryCore`, `ModelRegistry`), the existing `orchestrator/api.py` handler and bearer-token auth, `frontend/src/design/tokens.json` via `orchestrator/design_tokens.py`.
- Produces: routes `/api/episodes`, `/api/episode/<id>`, `/api/memories`, `/api/models`, `/api/benchmarks`, `/api/cognition/stats`, plus static file serving; one command `.venv/bin/python -m orchestrator serve --port 8765`.

- [ ] **Step 1:** Write the failing test (401 without token, 200 with, unknown route 404, GET-only, HTML references only local assets). **Step 2:** Run, confirm failure. **Step 3:** Implement. **Step 4:** Run, confirm pass. **Step 5:** Full verification + open the page and screenshot each tab. **Step 6:** Commit `feat(api): read-only web UI for runs, lessons and the cognitive core`.

## Phases 2–5 (each needs explicit approval — see `docs/cognitive-architecture.md` §phases)

Do not start these without a go-ahead: Ollama embedding alias + `sqlite-vec` recall benchmark (phase 2); advisory predictors after ~200 recorded episodes (phase 3); PyTorch MPS fp16 + TRL models on derived features, registered as versions (phase 4); ORPO/LoRA preference training over curated pairs (phase 5). Every one is gated on a written benchmark, and none may change a verdict, a permission or a capability rule.

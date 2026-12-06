# Predictors in the Loop — Phase 3 Design

**Date:** 2026-12-06 · **Status:** approved by the human partner (option B: config-gated, shadow-first) · **Supersedes:** nothing
**Repo:** `/Users/jadiya/Downloads/cat` (main; phases 1–2 shipped; 938 tests green; ruff/pyright/bandit clean)
**Companion documents:** `docs/cognitive-architecture.md` (phase gates, invariants) · `docs/superpowers/plans/2026-12-06-cognitive-learning-core.md` (phase 1) · `docs/superpowers/plans/2026-12-06-cognitive-learning-retrieval.md` (phase 2)

## Intent and the why

Phase 1 built the predictors; phase 2 made retrieval real. Phase 3 puts the predictors **into the runtime loop as advisories**: advisory capability selection, an advisory rework limit, and an advisory human-ask — with every application recorded and scored helped/neutral/hurt so the phase-4 gate ("shows signal") has measured evidence instead of impressions.

The whole phase is deliberately reversible: a config mode (`off | shadow | live`) decides whether advisories are ignored, merely recorded, or actually rendered into prompts, and the default is `off` — a fresh install behaves byte-identically to today until a human flips the switch.

## Goals

1. **One advisory bundle per task**, produced by the *active* registry version of each predictor (baseline stack falls back when the registry has none): predicted success, calibrated confidence, a ranked capability list, a suggested rework cap, and a human-ask recommendation.
2. **Provenance everywhere**: every advisory and every scored application carries the model name + version that produced it, and the recorded evidence (signature, sample size) it used.
3. **Shadow mode that truly shadows**: advisories and applications are recorded and scored in shadow mode without ever reaching a prompt, a rework limit, or a pause — so the helped/neutral/hurt numbers accumulate before anything is injected.
4. **Advisory-only, structurally**: in live mode an advisory may *lower* the effective rework limit within configured bounds (never raise it above policy), may *add* a human-review pause (never remove or bypass a gate), and may *append* an advisory block to planner/QA/auditor prompts (never edit or replace anything). Nothing learned may change a verdict, a permission, or a capability rule.
5. **Evidence floor**: even in live mode, advisories require at least `cognitive_min_episodes` recorded episodes; below that the advisory is withheld (prior, not advice) so a cold store cannot shape planning.

## Non-goals

- No training of any kind (phases 4–5), no torch, no new runtime dependency.
- No automatic mode switching: a human sets `cognitive_advisory_mode`; nothing promotes itself off `shadow`.
- No change whatsoever when the mode is `off` — the same events, the same prompts, byte-identical.
- No second memory or advisory store: everything lands in `learning.db`.

## Constraints (inherited, restated because they bind the build)

- Runtime dependencies stay exactly `litellm==1.110.0`, `PyYAML>=6.0`, `cryptography>=42.0`, `cbor2>=5.6`. Phase 3 adds zero packages.
- `state.db` is only ever **read** by this subsystem; `learning.db` is the single durable learning store; new tables are prefixed `cognition_`.
- Commit only the exact files each task lists (`git add <paths>`); never `git add -A` — the tree has unrelated uncommitted changes.
- Every capture/score path is fail-soft: a broken advisory degrades to "no advisory", never the run outcome.
- Verification after each commit: `python -m unittest discover -s tests` (baseline 938 OK), `ruff check .`, `ruff format --check` on touched files, `pyright orchestrator/` 0 errors, `bandit -r orchestrator/ -s B608` clean.

## Approaches considered

| Approach | Shape | Why not / why yes |
|---|---|---|
| A. Predictor advisories as `learning_applications` rows | Reuse the lesson application table, keyed by a synthetic lesson id | **Rejected:** `learning_applications.lesson_id` is a lesson contract; mixing predictor provenance into it blurs the audit trail and breaks the "one row per retrieved lesson" meaning the engine's scorer relies on. |
| B. New advisory module + `cognition_applications` + three supervisor hooks | `learning/advisory.py` owns selection, rendering, recording and scoring; supervisor calls it at the three existing decision points; outcomes land in a new `cognition_*` table | **Chosen:** mirrors the phase-1 lesson pipeline exactly (retrieve → advisory block → Application row → fixed-rule scorer), keeps predictor provenance separate and auditable, and adds no layer — the supervisor already has the hooks. |
| C. A prompt middleware wrapping every model call | Intercept and decorate all calls centrally | **Rejected:** the owners' non-goals explicitly forbid a new orchestration layer; the existing `_advisory_for` hook already covers the only place lessons are injected. |

## The parts of the how (as decided with the human partner)

### 1. Config (`orchestrator/config.py`)

```
cognitive_advisory_mode: str = "off"      # off | shadow | live (validated; unknown = ConfigurationError)
cognitive_rework_floor: int = 1           # advisory rework cap never below this
cognitive_rework_cap_default: int = 2     # used when the advisory engine has no better suggestion
cognitive_human_ask_threshold: float = 0.4  # calibrated confidence below which a human-ask is advised
cognitive_min_episodes: int = 200         # live-mode evidence floor (architecture doc's phase-3 gate)
```

Validation: mode ∈ {off, shadow, live}; floor ≥ 0; 0 ≤ threshold ≤ 1; min_episodes ≥ 0. Unknown mode raises `ConfigurationError` at config load (fail loudly at startup, not mid-run).

### 2. `orchestrator/learning/advisory.py` (new)

```python
class AdvisoryMode(str, Enum):       # OFF / SHADOW / LIVE, value == config string
    OFF = "off"; SHADOW = "shadow"; LIVE = "live"

@dataclass(frozen=True)
class Advisory:                       # one bundle, fully provenance-carrying
    signature: str
    success_prediction: float         # raw predictor output
    confidence: float                 # calibrated
    capabilities: Tuple[SelectionDecision, ...]   # from the active tool selector
    rework_cap: Optional[int]         # advisory cap (already clamped to bounds)
    human_ask: bool
    why: str                          # human-readable, e.g. "base rate 0.25 over 4 episodes"
    model_name: str; model_version: str
    samples: int

class AdvisoryEngine:
    def __init__(self, memory: MemoryCore, registry: ModelRegistry, config: Mapping) -> None: ...
    def advisory_for(self, task: str, *, signature: str, context: Mapping | None = None) -> Optional[Advisory]
        # None when: mode off; episodes below cognitive_min_episodes in live mode;
        # or the signature carries zero recorded episodes (no evidence at all).
    def render(self, advisory: Advisory, role: str) -> str
        # <predictor_advisory> block: advisory-only banner + provenance + numbers.
    def score_run(self, run_id: str, *, run_state: str, rework_total: int, human_asked: bool) -> int
        # Fixed rule, mirroring LearningEngine's lesson scorer exactly:
        # terminal success without rework           -> HELPED
        # success after rework                       -> NEUTRAL
        # failed / rejected                          -> HURT
        # undecidable                                -> UNKNOWN
        # Writes one cognition_applications row per recorded advisory application.
```

`advisory_for` picks models via `registry.active(name)` per predictor name, falling back to `build_baseline_stack(memory)`; the bundle records which answered. Capability ranking uses `AgentToolSelector.select` over `SelectionCandidate`s derived from the caller's context (candidate list comes from the task planner; the selector only orders it — it never invents capabilities). Human-ask is advised when calibrated confidence < `cognitive_human_ask_threshold` **and** the signature carries ≥ 1 recorded episode (a cold signature yields no advice).

**Builder-check ruling (my call):** the "withheld" condition is exactly **zero recorded episodes for the signature** — not a margin over the prior. With ≥1 episode the advisory is emitted even when the calibrated value equals `PRIOR` (0.5), because the sample count and the calibrated number *are* the honest advice ("we have seen this signature once and it went well/poorly"); inventing a numeric margin (e.g. 0.55) would both suppress evidence-based advisories and be a constant no one chose. The two cold-store guards that do exist are the ones above: `cognitive_min_episodes` in live mode (the architecture doc's phase-3 gate) and zero-evidence withholding.

### 3. Store (`orchestrator/learning/store.py`)

New table (additive migration, `_COGNITION_TABLES` grows):

```sql
CREATE TABLE IF NOT EXISTS cognition_applications (
    application_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    subject TEXT NOT NULL,        -- "task_success@baseline-1" style provenance
    kind TEXT NOT NULL,           -- success | rework_cap | human_ask
    advised TEXT NOT NULL,        -- the advised value, as text
    actual TEXT,                  -- what happened, once known
    outcome TEXT,                 -- ApplicationOutcome value once scored
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);
```

Methods: `insert_cognition_application(...)`, `cognition_applications(run_id=None, *, outcome=None, limit=100)`, `set_cognition_application_outcome(application_id, actual, outcome, note)`.

Each advisory bundle records one row per kind (3 rows per application), so "was the rework cap followed?" and "was the human-ask honoured?" are answerable per run.

### 4. Supervisor wiring (`orchestrator/supervisor.py`)

Three hooks, all config-gated, all fail-soft, each logging a distinct event:

- **Prompt injection** (`_advisory_for`): LIVE appends the rendered `<predictor_advisory>` block after the lesson block; SHADOW records the application rows and logs `cognition_advisory_shadow` without touching the prompt; OFF does nothing.
- **Rework limit** (the `max_rework` decision, ~line 1292): LIVE computes `effective = min(config.max_rework, advisory.rework_cap or default)` — the advisory can only tighten, never loosen — and logs `cognition_rework_advisory` with old/new values and provenance. Below `cognitive_rework_floor` the advisory is ignored.
- **Human ask** (`_human_gate`/`_pause_for_human` path): LIVE converts a human-ask advisory into an extra pause-with-reason ("advisory: model X vY is 0.31 confident on signature …; a human review is advised") via the existing pause mechanism. Declared gates run exactly as before; the advisory pause is additive and never suppresses one.
- **Scoring** (beside `_capture_experience`, after the run is terminal): `AdvisoryEngine.score_run(...)` scores this run's applications with the fixed rule and logs `cognition_advisory_scored`; any failure logs `cognition_advisory_scoring_failed` and changes nothing.

### 5. CLI (`orchestrator/learning/cli.py`)

- `advisory <task> --signature X --json` — what the current advisories are for a task (works in shadow too; read-only).
- `applications [--run RUN] [--outcome helped] --json` — list scored/unscored advisory applications.
- `score <run_id>` — re-score a run's applications on demand (idempotent).

### 6. Tests

- `tests/test_cognition_advisory.py` — engine unit tests: mode gating (OFF = no advisory, no rows), evidence floor withholds below 200 episodes in LIVE, baseline fallback + registry-active selection, rework cap clamping (`floor ≤ cap ≤ config.max_rework`), human-ask threshold with/without evidence, scoring-rule table (every branch), idempotent re-scoring, provenance on every row.
- `tests/test_cognition_advisory_wiring.py` — supervisor: OFF produces byte-identical prompts/events to today (baseline comparison); SHADOW records rows but the prompt does not contain `predictor_advisory`; LIVE appends it; rework advisory only ever lowers the limit; human-ask pause is additive to a declared gate and the gate still fires; a broken advisory engine never fails the run; scoring runs after terminal capture.
- `tests/test_cognition_pipeline.py` — extended end-to-end: a mock run in shadow mode leaves applications with outcomes, and the CLI `applications --json` shows them.

## What is left to the builder

Exact SQL text and indexes; the enum spelling in config; the event names and their `data` payloads; fixture shapes; CLI flag spellings; where `AdvisoryEngine` is constructed (lazily beside `_learning_engine`, mirroring that pattern). The approved design fixes everything above; these are mechanics.

## Verification plan

Per commit: full suite + ruff + pyright + bandit (baseline 938 OK, must end higher). One offline end-to-end demo in shadow mode: a mock run, then `python -m orchestrator.learning applications --json` showing scored rows, then the same run with mode flipped to live showing the `<predictor_advisory>` block in the planner prompt capture. No live run activates anything: the config default stays `off` and the human flips it when they choose.
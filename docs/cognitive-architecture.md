# CAT's Cognitive Learning Core — architecture and roadmap

**Status:** design approved 2026-12-06; phase 1 shipped (tasks 1.1–1.9); phase 2 (retrieval) shipped — Ollama `nomic-embed` alias live, durable vector index inside `learning.db`, recall@k benchmark green; phase 3 (predictors in the loop) shipped — config-gated advisories (`off|shadow|live`, default off), rework-limit and human-ask hooks, every application scored; **phase 4 shipped 2026-12-07** — `torch_models.TorchSuccessPredictor` behind the unchanged `NeuralModel` protocol (advisory-only, import-guarded), benchmark cases now carry the episode so any predictor scores the same evidence, and config-gated `shadow_predictions` records per-task predictions (`cognition_predictions.shadow=1`) that never touch a verdict; **phase 5 executed 2026-12-07 (late)** — the Wilson-CI pair gate and the MPS-safe trainer boundary (fp16/sdpa/env watermarks, no bitsandbytes) are tested; ORPO turned out to be available at `trl.experimental.orpo` in the pinned TRL 1.19 (the top-level import was removed in 0.29 — an import-path issue, not a missing API), and `tools/demo_training.py` now runs a REAL ORPO/LoRA run on MPS: measured win-rate **0.000** (Wilson lower bound −0.000) and KL 0.005 on 200 synthetic pairs — the promotion gate correctly REFUSED (win-rate 0.00 < 0.55; CI lower bound ≤ 0.50). Model quality on synthetic 8-step training is meaningless by construction; what is proven is the boundary: gate → prepare → train → measure → refuse. Promotion stays gated on measured win-rate + 95% CI lower bound > 0.50 + KL < 0.5 **and human sign-off**, and real preference pairs (~200 episodes of evidence) do not exist yet.
**Companion plan:** `docs/superpowers/plans/2026-12-06-cognitive-learning-core.md` — the executable task list.
**Owners' summary:** see the "Cognitive Learning Core — Final Plan" section of `INSTRUCTIONSANDWORKDONE.md`.

## Why

CAT already records rich, trustworthy evidence — every model call, tool call, retry, rework, QA verdict, auditor verdict and human decision lands as an event in SQLite — and turns some of it into *validated lessons* that advise a later planner. What it lacks is a memory it can reason over: "what happened" is mixed up with "what is true" and "what works", and there is no path from experience to a learned model. This core closes that gap, deliberately in two halves.

## Two systems, one core, one contract

```
A. CONTINUOUS LEARNING                        B. CONTROLLED NEURAL TRAINING
(every run)                                   (periodic, offline)
collect experiences from the run ─────────►  build + validate a curated dataset
three-type memory (learning.db)  ─────────►  train / fine-tune offline
retrieval                                    benchmark against held-out evidence
advisory adaptation (planner/QA/auditor     compare to the active model
prompts, rework limits, human-ask)          promote only improvements
                                            (rollback always available)
```

**The contract that keeps them one system rather than two codebases:**

- **`NeuralModel` protocol** — every predictor (deterministic baseline today, torch/PEFT tomorrow) implements the same five interfaces, so a trained model enters as a *new registered version*, never a rewrite.
- **`ModelRegistry`** (SQLite) — versions are immutable artefacts; promotion and rollback are audited rows, not weight edits.
- **`Benchmark`** — the only thing allowed to say "better": the same held-out cases, the same metrics, with seed + dataset hash + code version pinned in the version row.

## Three memory types

| Type | Content | Source | Written by |
|---|---|---|---|
| **Episodic** | what happened: one episode per finished run (outcome, metrics, context) + granular experiences (success, failure, correction, feedback, evidence) | read-only from `state.db` | `experience.py` → `cognition_episodes`/`cognition_experiences` |
| **Semantic** | what is verified true: validated lessons + per-signature statistics | existing `learning_lessons` (validated only) + derived counts | `memory.py` views |
| **Procedural** | what has worked: validated lessons + successful workflow traces | existing lessons + SUCCESS/CORRECTION experiences | `memory.py` views |

## Invariants (do not break these)

1. **`state.db` is the authoritative event and audit record.** This subsystem reads it and never writes it.
2. **`learning.db` is the single durable learning store.** Vectors live *inside* it (`sqlite-vec`), never in a second authoritative store.
3. **Only validated lessons influence anything.** An episode is evidence, never a rule; promotion to a rule keeps the existing two-independent-runs-plus-human rule.
4. **Nothing learned may change a verdict, a permission, a capability rule or a manifest.** Advisory only — the same rule validated lessons already obey.
5. **Capture is fail-soft.** A broken memory degrades retrieval, never the run outcome.
6. **Every model change is versioned, benchmarked and reversible.**
7. **No training during a run, no online weight updates, nothing trained from scratch.**

## Technology decisions (researched, not assumed)

| Concern | Decision | Why |
|---|---|---|
| Database | **SQLite stays** | 540 KB after 23 runs (~23 KB/run); 10k inserts in 0.02 s; indexed query 4.5 ms; already carries five subsystems and 837 tests. Migration triggers (>1 writer machine, >500 writes/s, >20–50 GB, per-user RLS) would mean Postgres behind the existing `LearningStore` seam — a backend swap, not a rewrite |
| Vector search | **packed fp32 BLOB index inside `learning.db`** (table `cognition_vectors`) | Keeps "one source of truth" with no server. The `sqlite-vec` wheel installs on this runtime, but python.org macOS Python 3.14 builds are compiled without SQLite loadable-extension support (`enable_load_extension` absent — see the 3.14 `sqlite3` docs note), so a `vec0` virtual table cannot load in-process; fp32 BLOBs are the format this doc already chose for the embedding cache. An extension-capable runtime can add a `vec0`-backed `VectorIndex` implementation behind the same protocol with no caller changes |
| Embeddings | **`nomic-embed-text`** (768-dim, MTEB 62.28, 274 MB) via **Ollama + one LiteLLM alias** | Groq has no embeddings API; Ollama is already running with the fallback model. Zero pip packages. Smaller alternative: `bge-small-en-v1.5` (384-dim, 130 MB) |
| Embedding cache | packed fp32/int8 BLOBs, not JSON | 768-dim JSON ≈ 15 KB/text vs ~3 KB packed |
| Neural training | **PyTorch MPS fp16 + TRL**, `Qwen2.5-0.5B-Instruct` | Measured on 16 GB: 0.5B = 1.06 GB peak at 5.35 it/s, 1.5B = 3.18 GB at 2.23 it/s → 10–20 / 30–45 min per run |
| MPS constraints | fp16 (bf16 unsupported), `sdpa` not flash-attn-2, `PYTORCH_ENABLE_MPS_FALLBACK=1`, watermarks 0.0, `num_workers=0`, `caffeinate` | Encoded in the trainer, not left to memory |
| 4-bit / bigger models | **Apple MLX 4-bit** only if 3B+ is ever needed | bitsandbytes is CUDA-only; MLX is the Mac-native alternative |
| Preference method | **ORPO** over DPO for ≤2,000 pairs | Fewer knobs, better on small data; promotion by win-rate ≥55% with 95% CI lower bound >50%, KL <0.5 nats |
| Experiment tracking | **None** (no MLflow) | The SQLite registry already does versioning, promotion and rollback with an audit trail |
| Agent skills | **Install none** | `skills.sh` has no ML/PyTorch/HF skills; the harness supplies the process skills needed |

## Phases and gates

| Phase | Deliverable | Gate |
|---|---|---|
| 1 Foundation | three-type memory, experience capture, 5 neural interfaces + baselines, registry/benchmark/rollback, curated dataset export, wiring, live website | approved |
| 2 Retrieval | Ollama alias live, durable vector index inside `learning.db`, recall@k benchmark | phase 1 green + `ollama pull nomic-embed-text` + alias approval |
| 3 Predictors in the loop | advisory capability selection, rework limits, human-ask threshold; every application scored helped/neutral/hurt | ≥ ~200 recorded episodes |
| 4 Neural models | torch models on derived features, registered as versions, shadow mode → promotion | phase 3 shows signal + torch install approval |
| 5 Controlled training | ORPO/LoRA over curated pairs, promotion by win-rate + CI + KL | curation validated, pair gate met, human sign-off |

## Package layout (phase 1)

```
orchestrator/learning/
  models.py      + Episode, Experience, MemoryKind, PredictionRecord, ModelVersion,
                  BenchmarkResult, PreferencePair, SemanticFact, ProceduralStrategy ...
  store.py       + cognition_episodes / experiences / predictions / models /
                  benchmarks / preferences  (additive migration on learning.db)
  vector.py      EmbeddingProvider / VectorIndex protocols; LiteLLM provider;
                 LocalVectorIndex; import-guarded SentenceTransformers / Qdrant adapters
  features.py    derived, explainable feature vectors (the training surface)
  memory.py      MemoryCore: the one agent-independent entry point
  experience.py  ExperienceCollector + outcome evaluation
  interfaces.py  the 5 neural protocols + deterministic baselines
  evaluation.py  Benchmark + ModelRegistry: register / benchmark / promote / rollback
  curation.py    PreferenceCurator + validation gate + gated trainer boundary
  cli.py         episodes / episode / memories / models / benchmark / promote /
                 rollback / export-preferences
orchestrator/webui/static/   the live read-only website (task 1.9)
```

## Verification

Baseline: `unittest discover -s tests` → **837 tests, OK, ~41 s**; `ruff check .` clean; `pyright orchestrator/` 0 errors; `bandit -r orchestrator/ -s B608` clean. Re-run all of it after every commit — never assume.

## Prior art this design stands on

Letta/MemGPT, Voyager, ExpeL, Reflexion, A-MEM, Mem0, Zep/Graphiti and MetaGPT all reach the same conclusion: learned memory is **advisory and gated** — it can never pass a permission or verification check on its own (Voyager adds skills only on recorded success; Zep keeps bi-temporal validity windows; MemGuard composites a trust score; Reflexion checks admissibility against a constraint set). CAT already enforces this. Lessons adopted: confidence and validity carried with every memory, immutable audit metadata, and *forgetting* as a first-class operation.

# Evidence-Based Learning

Memory stores information; learning changes a later decision. This document
describes the learning loop that is implemented in
`orchestrator/learning/` and wired into the real execution path.

## The loop

1. **Capture** — after a run reaches a terminal state, the supervisor captures
   its recorded facts (subtask qa/audit decisions, rework counts, test
   outcomes, and the run's events) as `Observation` rows. Each observation
   carries a deterministic `signature` that groups like with like, classified
   from structured fields — never from prose:

   | Signature | Recorded fact behind it |
   |---|---|
   | `qa_reject:tests_failed` | QA rejected and the recorded tests failed |
   | `qa_reject:criteria_unmet` | QA rejected with unmet acceptance criteria |
   | `qa_reject:other` | QA rejected with neither recorded |
   | `audit_reject` | the independent auditor rejected |
   | `scope_violation` | a delivered file fell outside the declared scope |
   | `test_failure` | a runtime test command failed |
   | `verification_failure` | a delivered file failed its mechanical check |
   | `rework_recovered` | the task was accepted after at least one rework |

2. **Propose** — a signature seen in **two or more independent runs** proposes
   a `Lesson` from a fixed template table. One run never proposes; proposing is
   idempotent, so repeated captures cannot duplicate a rule.

3. **Validate** — a proposed lesson becomes `validated` only with
   `MIN_EVIDENCE_RUNS` (2) distinct evidence runs, or an explicit human
   confirmation (recorded as `origin: human_confirmed`). A single-run automated
   rule is refused with the missing evidence named.

4. **Retrieve** — only `validated` lessons are retrieved, by deterministic
   token matching between the task text and the lesson's situation and scope.
   Every retrieval writes an `Application` row, so "was this lesson applied?"
   is answerable rather than assumed.

5. **Apply** — the retrieved lessons render as advisory blocks in the planner,
   QA, and auditor prompts. The block states its own limits in the prompt itself:
   it may inform the plan and **never** overrides the system rules, the permission
   manifest, the capability model or an explicit task constraint.

6. **Measure** — when the run ends, each application is scored by a fixed rule:
   completed without rework → `helped`; completed after rework → `neutral`;
   run failed or work rejected → `hurt`; anything else → `unknown`. The rule is
   recorded next to the application.

## Lifecycle

`proposed → validated → retired`, with `rejected` for proposed lessons that
should never have existed. Every transition is an append-only audit row
(`learning_lesson_events`) with actor and reason, and retiring a lesson
requires a reason. Lessons are never silently deleted.

## Safeguards

- A lesson it cannot trace to recorded evidence is never validated.
- Conflicting lessons stay separate and visible; nothing is silently merged.
- Retrieval only ever sees validated lessons.
- A learning failure (unreadable store, bad payload) logs a
  `learning_capture_failed` warning and never fails the user's run.
- Observations are clipped facts, not free-form prose, so untrusted task
  content cannot promote itself into policy.

## Persistence and access

Own SQLite database `<state_dir>/learning.db`, tables prefixed `learning_`.
The same `LearningEngine` serves the runtime and the CLI:

```bash
python -m orchestrator.learning list --status validated
python -m orchestrator.learning show LES-...
python -m orchestrator.learning validate LES-... --actor you
python -m orchestrator.learning propose --situation "..." --action "..." --signature manual:...
python -m orchestrator.learning retire LES-... --reason "superseded by ..."
```

`--state-dir` and `--json` are top-level flags and come **before** the
subcommand.

Run events on the learning path: `learning_captured`, `lessons_retrieved`,
`learning_outcomes_recorded`, `learning_capture_failed` (all `governance`).

## HTTP API for lessons

Read-only HTTP surface over the learning database, same bearer-token auth as
the replay API:

* `GET /api/lessons` — list lessons, optional `?status=validated` filter
* `GET /api/lessons/{lesson_id}` — return a lesson with its
  `learning_lesson_events` history

## Not implemented yet (continued)

- Semantic retrieval is opt-in via ``LEARNING_EMBEDDING_MODEL`` environment
  variable; when unset, behavior is byte-identical to today's deterministic
  token-overlap matching (provider quota is a documented constraint; Groq free
  tier ~30 RPM).
- When ``LEARNING_EMBEDDING_MODEL`` is set, retrieval combines token overlap
  with cosine similarity, floor at ``LEARNING_EMBEDDING_THRESHOLD`` (default
  0.72); embeddings are cached per text hash in the ``learning_embeddings``
  table, so repeat retrievals make no new gateway call.
- Provider failure or timeout falls back to token matching and emits a
  ``learning_retrieval_fallback`` governance warning; retrieval never raises.

## Cognitive core retrieval (phase 2)

- ``python -m orchestrator.learning retrieve "<query>" --json`` searches the
  three memory types (episodic, semantic, procedural). With
  ``LEARNING_EMBEDDING_MODEL`` unset it answers by token overlap; with it set,
  the query is embedded once and the durable index inside ``learning.db``
  answers. The result records which path answered (``source``, ``fallback``).
- The gateway alias for embeddings is ``nomic-embed`` (``ollama/nomic-embed-text``,
  768-dim, local, free). Enable it with ``LEARNING_EMBEDDING_MODEL=nomic-embed``
  once the model is pulled (``ollama pull nomic-embed-text``) and the Ollama
  server is running. No paid provider and no quota is involved.
## Predictor advisories (phase 3)

- Advisories are gated by ``cognitive_advisory_mode`` (default ``off``):
  ``off`` — phase-2 behaviour, byte for byte; ``shadow`` — advisories are
  computed, recorded and scored but never injected; ``live`` — the advisory
  block is appended to QA/auditor prompts, a low-confidence signature may
  lower the rework limit within ``[cognitive_rework_floor, max_rework]``, and
  a human-ask advisory creates a real Assigned-to-Human assignment so the run
  pauses through the normal acceptance flow. Live mode also requires
  ``cognitive_min_episodes`` (default 200) recorded episodes before any
  advisory is given.
- Every advisory is advisory-only: it can never change a verdict, a permission
  or a capability rule, and a broken advisory engine degrades to "no advisory"
  without failing the run. Each advisory and application carries its
  provenance (model name + version).
- CLI: ``advisory <task> --signature X --json`` (the current bundle, read-only),
  ``applications [--run RUN] [--outcome helped|neutral|hurt|unknown] --json``
  (every recorded advisory application with its scored outcome),
  ``score <run_id>`` (re-score a run's applications, idempotent).
- Scoring uses the same fixed rule as lessons: completed without rework →
  helped, completed after rework → neutral, failed/rejected → hurt,
  undecidable → unknown.

## Cognitive core retrieval (phase 2)
  episodes — and the vectors persist inside ``learning.db`` (table
  ``cognition_vectors``, fp32-packed), so retrieval quality survives restarts
  with no second authoritative store.
- ``python -m orchestrator.learning recall --json`` scores retrieval quality:
  recall@k for the token, batch-embedding and vector-index paths over the
  same recorded episodes (a query is an episode's own request; it counts as a
  hit when that episode lands in the path's top-k among all candidates). The
  three numbers are directly comparable — same episodes, same candidate set,
  same k.

Everything above is implemented. Nothing on this list is outstanding.

## Tests

`tests/test_learning_loop.py` covers capture classification, the
two-run proposal rule, validation refusal and human confirmation, retirement
audit, retrieval restrictions, the advisory rendering, the outcome rule, and an
end-to-end run proving a validated lesson reaches a later run's planner prompt
with a recorded, scored application.
# Cognitive Learning Core — Phase 2 Retrieval Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Make phase-1 retrieval actually semantic: live `nomic-embed-text` embeddings through the existing LiteLLM gateway alias, a durable vector index inside `learning.db`, a vector-backed `retrieve` path with the existing fallbacks, and a recall@k benchmark that proves the vector path beats token matching.

**Architecture:** Phase 1 built `EmbeddingProvider`/`VectorIndex` protocols with in-process defaults. Phase 2 fills in the durable backend: `DurableVectorIndex` stores fp32-packed vectors inside the same `learning.db` (invariant 2 — one durable store, no second authoritative store; sqlite-vec's vec0 is impossible on this runtime, ledgered in Task 2.1), `MemoryCore` gains an `index()` sync and a vector-first `retrieve` path that still falls back to batch-embedding and then token overlap, and `recall.py` scores all three paths on the same candidate set so the benchmark is apples-to-apples.

**Tech Stack:** Python 3.14 stdlib only (no new packages — the durable vector index is fp32-packed BLOBs inside `learning.db`; the runtime cannot load SQLite extensions); Ollama `nomic-embed-text` (768-dim) via the existing LiteLLM alias `nomic-embed`; SQLite WAL.

**Spec:** `docs/cognitive-architecture.md` — read it first. Phase 2 row: "Retrieval | Ollama alias live, sqlite-vec index, recall@k benchmark | phase 1 green + `ollama pull nomic-embed-text` + alias approval". Preconditions verified 2026-12-06: phase-1 suite green (912 tests, ruff clean, pyright 0 errors); model pulled (`ollama list` shows `nomic-embed-text`, 768-dim confirmed through `litellm_embedding`); runtime cannot load SQLite extensions (ledgered ruling, Task 2.1); alias approval granted by the human partner for the whole phase.

## Global Constraints

- Runtime deps stay exactly `litellm==1.110.0`, `PyYAML>=6.0`, `cryptography>=42.0`, `cbor2>=5.6`. Phase 2 adds zero packages: the durable vector index is fp32-packed BLOBs inside `learning.db` because the runtime cannot load SQLite extensions (ledgered ruling, Task 2.1).
- Embeddings stay **default-off**: with `LEARNING_EMBEDDING_MODEL` unset, retrieval is byte-identical to phase 1 (`source="token"`, `fallback=True`). Turning the feature on = `LEARNING_EMBEDDING_MODEL=nomic-embed`.
- New tables are prefixed `cognition_` and live in the existing `learning.db`; the durable vector rows (metadata plus fp32-packed BLOB) live in plain table `cognition_vectors`. `state.db` is only ever **read**.
- Gateway aliases are added to **both** `litellm/config.yaml` and `litellm/model_registry.yaml` (validate_gateway.py fails otherwise); `litellm/validate_gateway.py` must stay green.
- Ruff: line-length 100, rules `E4,E7,E9,F,B,SIM,I`, double quotes; `pyright orchestrator/` must stay at 0 errors; `bandit -r orchestrator/ -s B608` clean; `ruff format --check .` clean.
- Commit only the exact files each task lists (`git add <paths>`); never `git add -A` — the tree has unrelated uncommitted changes.
- Lessons/predictions are advisory only; capture and retrieval are fail-soft (a broken memory degrades retrieval, never the run outcome).
- Verification baseline (re-run after each commit; never assume): `python -m unittest discover -s tests` → 912+ tests OK; `ruff check .`; `ruff format --check .`; `pyright orchestrator/`; `bandit -r orchestrator/ -s B608`.

## Review Focus

| # | Input / condition | Expected behaviour | Owning task |
|---|---|---|---|
| 1 | A Phase-1 `learning.db` opened by this code (no `cognition_vectors`), then indexed | additive migration adds the table; upsert/search work; existing rows untouched | 2.1/2.2 |
| 2 | Older `learning.db` without cognition tables opened by this code | additive migration adds the table; upsert/search work immediately; existing rows untouched | 2.1 |
| 3 | Provider configured but Ollama down / gateway times out | `retrieve` falls back to token matching (`fallback=True`), never raises, never returns non-validated lessons | 2.2 |
| 4 | Vectors of a different dimension upserted (e.g. 384-dim model swapped in) | index rebuilt cleanly under the store lock (dim mismatch clears the old rows), no partial state | 2.1 |
| 5 | `recall` run on a memory with < k episodes, or an empty store, or no provider | reports zeros / recall 1.0 where mathematically true, never crashes, never claims 1.0 for an empty index | 2.3 |

---

## Task 2.1: durable vector index inside learning.db

**Files:**
- Modify: `orchestrator/learning/vector.py` (append `DurableVectorIndex`), `orchestrator/learning/store.py` (append `cognition_vectors` with the fp32 BLOB column to `_SCHEMA`; `check_same_thread=False`)
- Create: `tests/test_cognition_sqlite_vec.py`

**Interfaces:**
- Consumes: `LearningStore` plumbing (`_conn`, `_lock`, `_write`), `VectorIndex` protocol and `VectorUnavailable` already in `vector.py`.
- Produces: `DurableVectorIndex(store: LearningStore, *, table: str = "cognition_vectors")` implementing `VectorIndex`:
  - `upsert(keys, vectors, payloads) -> None` — replaces existing keys (delete + insert in one `_write()` transaction); writes one row (`key`, `model`, `payload_json`, `dim`, `vector` BLOB, `created_at`).
  - `search(vector, *, limit=10) -> List[Tuple[str, float]]` — cosine over every stored vector (same helper as `LocalVectorIndex`, identical scores), best first, ties by key ascending.
  - `dimension() -> Optional[int]`, `count() -> int`, `drop()` — helpers the sync/rebuild path needs.
  - One row per key in `cognition_vectors` (metadata plus the `vector` fp32-packed BLOB); no extension and no extra table. When a later upsert's dim differs, the stored rows are cleared first (old rows cannot score against the new dimension) — never an error.
  - All DB access under `store._lock` (RLock) inside `store._write()` transactions; every sqlite/vec failure surfaces as `VectorUnavailable` (never a raw `sqlite3.Error` to callers of the protocol).
  - Everything lives in `_SCHEMA` (additive migration for old DBs). Ruling (ledger): the python.org macOS Python 3.14 build is compiled without SQLite loadable-extension support (`enable_load_extension` absent on every interpreter on this machine, per the 3.14 sqlite3 docs note), so `sqlite-vec`'s `vec0` cannot load in-process; packed fp32 BLOBs (the architecture doc's own embedding-cache format) are the durable backend that works — invariant 2 preserved, zero new dependencies.

- [x] **Step 1:** Write the failing test `tests/test_cognition_sqlite_vec.py` (names: `test_upsert_and_search_ranks_by_cosine`, `test_index_is_durable_across_reopen`, `test_upsert_replaces_existing_key`, `test_search_with_a_foreign_dimension_raises` (query dim differs from the stored dim; assert `VectorUnavailable`), `test_dimension_change_rebuilds_index` (upsert 4-dim then 8-dim rows; assert search works, old keys gone, no exception), `test_concurrent_upserts_lose_no_rows` (two threads × 25 keys into one index; assert 50 keys). Skip the whole module when `sqlite_vec` is not importable (`unittest.skipUnless(importlib.util.find_spec("sqlite_vec"), ...)`) except `test_missing_package_raises_vector_unavailable`, which must run either way.
- [x] **Step 2:** Run `.venv/bin/python -m unittest tests.test_cognition_sqlite_vec -v` → expect failure (no `DurableVectorIndex`).
- [x] **Step 3:** Implement `DurableVectorIndex` in `vector.py`, add `cognition_vectors` (columns: `key TEXT PRIMARY KEY, model TEXT, payload_json TEXT, dim INTEGER, vector BLOB NOT NULL, created_at TEXT`) to `store.py`'s `_SCHEMA`, and switch the store connection to `check_same_thread=False`.
- [x] **Step 4:** Re-run the module → all pass.
- [x] **Step 5:** Lint + types + regression: `.venv/bin/ruff check orchestrator/learning tests/test_cognition_sqlite_vec.py && .venv/bin/ruff format --check orchestrator/learning && .venv/bin/pyright orchestrator/ && .venv/bin/python -m unittest tests.test_cognition_store tests.test_cognition_vector tests.test_learning_embeddings`
- [x] **Step 6:** Commit:
  `git add orchestrator/learning/vector.py orchestrator/learning/store.py tests/test_cognition_sqlite_vec.py && git commit -m "feat(learning): durable vector index inside learning.db"`

## Task 2.2: Live embeddings, vector-backed retrieval, retrieve CLI

**Files:**
- Modify: `litellm/config.yaml` (alias), `litellm/model_registry.yaml` (alias), `orchestrator/learning/memory.py` (index + vector retrieve path), `orchestrator/learning/cli.py` (`retrieve` subcommand), `orchestrator/learning/__init__.py` (export `DurableVectorIndex`), `docs/learning.md` (embedding env + alias), `docs/deployment-macos.md` (one note)
- Create: `tests/test_cognition_retrieval.py`

**Interfaces:**
- Consumes: Task 2.1 (`DurableVectorIndex`), phase-1 `MemoryCore`, `LiteLLMEmbeddingProvider`, `embeddings.embed_texts`.
- Produces:
  - Gateway alias `nomic-embed` in `config.yaml` (`model: ollama/nomic-embed-text`, `api_base: http://127.0.0.1:11434`, `model_info: {provider: ollama, free_tier_confirmed: true, cost_per_1k_tokens_usd: 0.00, capabilities: [embeddings]}`) and the matching entry in `model_registry.yaml` (`alias: nomic-embed`, `provider: ollama`, `model_id: nomic-embed-text`, `verification_status: verified`, `notes` naming 768-dim and the local-only path).
  - `MemoryCore.index(*, kinds=None, limit=_SCAN_LIMIT) -> int` — embeds the same candidate texts `_candidates()` builds and upserts them into `self.vector_index`; returns the number indexed; returns 0 without a provider or index, and 0 when the provider returns `None` (fallback path unchanged). Idempotent: re-running upserts and replaces.
  - `MemoryCore.retrieve(query, *, kinds=None, limit=10)` — unchanged signature; new precedence when a provider AND index exist and the query embeds: `index.search(query_vector, limit)` → items by key, `source="embedding"`, `fallback=False`. Provider without index keeps the phase-1 batch path. Any provider/index failure falls through to token overlap exactly as before. Never raises.
  - `MemoryCore.embedding_index_available() -> bool`.
  - CLI: `retrieve <query> [--kinds a,b] [--limit 10] [--no-embed] --json` — embeddings on when `LEARNING_EMBEDDING_MODEL` is set (unless `--no-embed`); the CLI's `_memory` helper attaches `DurableVectorIndex(store)`; prints the phase-1-shaped payload plus `source`/`fallback` per result.

- [x] **Step 1:** Write the failing test `tests/test_cognition_retrieval.py` (names: `test_alias_present_in_gateway_configs` (parse both YAMLs; assert `nomic-embed` in config `model_list` names and registry aliases, model id `ollama/nomic-embed-text`, `cost_per_1k_tokens_usd` 0.00), `test_retrieve_prefers_the_vector_index` (fake deterministic provider + `DurableVectorIndex`; assert results come from index search and `fallback is False`), `test_retrieve_falls_back_when_provider_fails` (provider raising `Exception`; assert `source == "token"`, `fallback is True`, no raise), `test_index_is_idempotent` (index twice; count unchanged, search identical), `test_retrieve_never_returns_non_validated_lessons` (semantic memory holds a proposed lesson; assert it never appears), `test_cli_retrieve_emits_json` (capsys; `main(["retrieve", "fix tests", "--json", "--state-dir", tmp])`; assert JSON list with `source` in {"embedding","token"})). Fake provider: sha256(text) → first 16 bytes as floats (deterministic, offline).
- [x] **Step 2:** Run `.venv/bin/python -m unittest tests.test_cognition_retrieval -v` → expect failure.
- [x] **Step 3:** Add both YAML entries; implement `MemoryCore.index`/vector-`retrieve` in `memory.py`; add `DurableVectorIndex` export to `__init__.py`; add the CLI subcommand + `_memory(args, *, embed)` helper wiring; document `LEARNING_EMBEDDING_MODEL=nomic-embed` in `docs/learning.md` (semantic retrieval section) and one deployment note (pull command + alias + Ollama running).
- [x] **Step 4:** Re-run the module → all pass.
- [x] **Step 5:** Full verification: `.venv/bin/python -m unittest discover -s tests && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pyright orchestrator/ && .venv/bin/bandit -r orchestrator/ -s B608 -q && .venv/bin/python litellm/validate_gateway.py`
- [x] **Step 6:** Commit:
  `git add litellm/config.yaml litellm/model_registry.yaml orchestrator/learning/memory.py orchestrator/learning/cli.py orchestrator/learning/__init__.py docs/learning.md docs/deployment-macos.md tests/test_cognition_retrieval.py && git commit -m "feat(learning): ollama embedding alias and vector-backed retrieval"`

## Task 2.3: recall@k benchmark and CLI

**Files:**
- Create: `orchestrator/learning/recall.py`
- Modify: `orchestrator/learning/cli.py` (`recall` subcommand), `docs/learning.md` (benchmark section), `docs/cognitive-architecture.md` (phase 2 status line)
- Test: `tests/test_cognition_recall.py`

**Interfaces:**
- Consumes: Task 2.2 (`MemoryCore`, `DurableVectorIndex`), phase-1 `embeddings._cosine_similarity`, `engine._words`.
- Produces: `RecallBenchmark(memory: MemoryCore)` → `run(*, k: int = 5, limit: int = 20) -> Dict[str, Any]` returning `{"k": k, "n": n, "paths": {"token": {...}, "embedding": {...}, "vector": {...}}, "queries": [...]}` where each path is `{"hits": int, "recall": float}`. Query construction is deterministic and held-out-honest: episodes sorted by `episode_id`, the first `limit` episodes each contribute one query (their `request` text, falling back to `summary`), and the relevant key is that episode's own `episode_id` — ranking must surface it among all other candidates. All three paths score the identical candidate set and query list. Paths: `token` = overlap of `_words` sets; `embedding` = batch cosine via the memory's provider; `vector` = query embedded once, `vector_index.search(query_vector, k)`. A path whose inputs are missing (no provider / no index / < k candidates) reports zeros — or `recall: 1.0` only when every query's relevant key is genuinely inside the top-k (e.g. fewer candidates than k). CLI: `recall [--k 5] [--limit 20] --json` runs it against the live store and prints the report.

- [x] **Step 1:** Write the failing test `tests/test_cognition_recall.py` (names: `test_vector_path_beats_token_path_on_paraphrases` (episodes built from paraphrase pairs sharing few tokens; fake provider whose vector is topic-seeded so paraphrases cluster; assert `vector.recall >= token.recall` and strictly greater on the crafted set), `test_empty_memory_reports_zeros` (no episodes; `n == 0`, all path recalls 0.0, no raise), `test_recall_is_one_when_candidates_fit_under_k` (2 episodes, k=5; every recall 1.0), `test_report_shape_is_stable` (keys exactly `{"k","n","paths","queries"}`, paths exactly the three names), `test_cli_recall_emits_json` (capsys; `main(["recall", "--json", "--state-dir", tmp])`; parse JSON, assert the shape)). Provider fake: 8-dim vector where a topic keyword sets one hot coordinate and the rest is sha256-derived — deterministic offline.
- [x] **Step 2:** Run `.venv/bin/python -m unittest tests.test_cognition_recall -v` → expect failure.
- [x] **Step 3:** Implement `recall.py` and the CLI subcommand; update the two docs.
- [x] **Step 4:** Re-run the module → all pass.
- [x] **Step 5:** Full verification: `.venv/bin/python -m unittest discover -s tests && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pyright orchestrator/ && .venv/bin/bandit -r orchestrator/ -s B608 -q`
- [x] **Step 6:** Live smoke (Ollama must be serving): `LEARNING_EMBEDDING_MODEL=nomic-embed .venv/bin/python -m orchestrator.learning episodes --json | head -5` then `LEARNING_EMBEDDING_MODEL=nomic-embed .venv/bin/python -m orchestrator.learning recall --json` — expect a report with the `vector` path present and `fallback` not required anywhere. Record the measured recall@5 numbers in the ledger.
- [x] **Step 7:** Commit:
  `git add orchestrator/learning/recall.py orchestrator/learning/cli.py docs/learning.md docs/cognitive-architecture.md tests/test_cognition_recall.py && git commit -m "feat(learning): recall@k benchmark for token, embedding and vector retrieval"`

## Phase 2 exit

Phase 2 is done when: the alias is live and served (gateway validation green, a real embedding call returned 768-dim vectors), the durable index persists vectors inside `learning.db` and survives reopen, `retrieve` answers from the vector path with fallbacks intact, and the recall benchmark's `vector` path is ≥ the `token` path on recorded episodes. Each later phase stays gated per `docs/cognitive-architecture.md` §phases — nothing here touches a verdict, a permission or a capability rule.
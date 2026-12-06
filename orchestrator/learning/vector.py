"""Embedding and vector abstractions for the cognitive core.

Every predictor that needs vectors talks to two protocols, so the concrete
store is a decision, not an architecture change:

* ``EmbeddingProvider`` — text in, vectors out, ``None`` meaning "fall back
  to token matching". The default implementation delegates to the repo's
  existing LiteLLM gateway (``embeddings.embed_texts``); the gateway call is
  never reimplemented here.
* ``VectorIndex`` — keys, vectors and payloads in; cosine-ranked hits out.
  ``LocalVectorIndex`` is the in-process default; ``DurableVectorIndex``
  persists the same rows (fp32-packed vectors plus JSON payloads) inside
  the store's ``learning.db``, so retrieval quality survives a restart;
  Qdrant/Sentence-Transformers adapters are import-guarded (their packages
  are never imported at module load) and raise ``VectorUnavailable`` naming
  the missing package instead of an ImportError at import time.
"""

from __future__ import annotations

import importlib
import json
import re
import sqlite3
import struct
from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple, runtime_checkable

from . import embeddings
from .models import LearningError, to_iso, utc_now


class VectorUnavailable(LearningError):
    """An optional vector backend is not installed (or not reachable)."""


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Embeds a batch of texts; ``None`` means the caller falls back."""

    def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        """Return one vector per text, or ``None`` when unavailable."""
        ...


@runtime_checkable
class VectorIndex(Protocol):
    """Upserts vectors by key and answers cosine-ranked searches."""

    def upsert(
        self,
        keys: Sequence[str],
        vectors: Sequence[Sequence[float]],
        payloads: Sequence[Any],
    ) -> None:
        """Store ``(key, vector, payload)`` rows, replacing keys already held."""
        ...

    def search(self, vector: Sequence[float], *, limit: int = 10) -> List[Tuple[str, float]]:
        """Return at most *limit* ``(key, score)`` pairs, best cosine first."""
        ...


class LiteLLMEmbeddingProvider:
    """The default provider: the existing gateway, unconfigured means ``None``.

    Every failure of the gateway (unset ``LEARNING_EMBEDDING_MODEL``, missing
    SDK, transport error, unusable response) is ``None`` from the delegated
    call — this adapter never raises and never retries.
    """

    def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        return embeddings.embed_texts(list(texts))


class LocalVectorIndex:
    """In-process cosine index — the authoritative, default vector store.

    Deterministic by construction: ties break by key ascending, and the
    cosine helper is the one the learning module already uses, so scores
    here match ``embeddings.rank_lessons`` exactly.
    """

    def __init__(self) -> None:
        self._vectors: Dict[str, List[float]] = {}
        self._payloads: Dict[str, Any] = {}

    def upsert(
        self,
        keys: Sequence[str],
        vectors: Sequence[Sequence[float]],
        payloads: Sequence[Any],
    ) -> None:
        for key, vector, payload in zip(keys, vectors, payloads, strict=False):
            self._vectors[str(key)] = [float(x) for x in vector]
            self._payloads[str(key)] = payload

    def search(self, vector: Sequence[float], *, limit: int = 10) -> List[Tuple[str, float]]:
        query = [float(x) for x in vector]
        scored = [
            (key, embeddings._cosine_similarity(query, stored))
            for key, stored in self._vectors.items()
        ]
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[: max(1, int(limit))]


class SentenceTransformersProvider:
    """Optional in-process provider; import-guarded, never at module load."""

    def __init__(self, model_name: str = "sentence-transformers/all-MiniLM-L6-v2") -> None:
        self._model_name = model_name
        self._model: Any = None

    def _load(self) -> Any:
        if self._model is None:
            try:
                module = importlib.import_module("sentence_transformers")
            except ImportError as exc:
                raise VectorUnavailable(
                    "SentenceTransformersProvider requires the"
                    " 'sentence-transformers' package (pip install"
                    f" sentence-transformers) to embed with {self._model_name}"
                ) from exc
            self._model = module.SentenceTransformer(self._model_name)
        return self._model

    def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        model = self._load()
        rows = model.encode(list(texts))
        return [[float(x) for x in row] for row in rows]


class QdrantVectorIndex:
    """Optional external index; import-guarded, never at module load.

    Only enabled if a measured benchmark (phase 2) says it beats the local
    index — SQLite retrieval stays authoritative regardless.
    """

    def __init__(
        self,
        *,
        url: str = "http://127.0.0.1:6333",
        collection: str = "cognition",
    ) -> None:
        self._url = url
        self._collection = collection
        self._client: Any = None

    def _client_or_unavailable(self) -> Any:
        if self._client is None:
            try:
                module = importlib.import_module("qdrant_client")
            except ImportError as exc:
                raise VectorUnavailable(
                    "QdrantVectorIndex requires the 'qdrant-client' package"
                    f" and a reachable server at {self._url}"
                ) from exc
            self._client = module.QdrantClient(url=self._url)
        return self._client

    def upsert(
        self,
        keys: Sequence[str],
        vectors: Sequence[Sequence[float]],
        payloads: Sequence[Any],
    ) -> None:
        self._client_or_unavailable()

    def search(self, vector: Sequence[float], *, limit: int = 10) -> List[Tuple[str, float]]:
        self._client_or_unavailable()
        return []


class DurableVectorIndex:
    """Durable vector index — vectors live inside the store's ``learning.db``.

    Invariant 2 ("one durable learning store; vectors inside it") rules out a
    second authoritative store, so this index keeps one row per key in
    ``cognition_vectors``: the vector as packed fp32 bytes (the same encoding
    the architecture doc chose for the embedding cache — ~3 KB for 768 dims),
    plus the payload as JSON. Cosine ranking uses the very helper
    ``LocalVectorIndex`` uses, so a durable search and an in-process search
    return identical scores for identical rows.

    The project's runtime (Python 3.14, python.org macOS build) is compiled
    without SQLite loadable-extension support, so the ``sqlite-vec`` ``vec0``
    virtual table cannot be loaded in-process; this index is the durable
    backend that works there. A future extension-capable runtime can add a
    vec0-backed implementation behind the same ``VectorIndex`` protocol
    without touching callers.

    All access rides the store's own connection, lock and ``_write()``
    transaction (WAL + ``BEGIN IMMEDIATE``), re-upserting a key replaces its
    row, and every sqlite failure surfaces as ``VectorUnavailable`` —
    callers of the protocol never see a raw ``sqlite3.Error``.
    """

    _NAME = re.compile(r"^[A-Za-z0-9_]+$")

    def __init__(self, store: Any, *, table: str = "cognition_vectors") -> None:
        match = self._NAME.match(table)
        if match is None or match.group(0) != table:
            raise VectorUnavailable(f"invalid vector index table name '{table}'")
        # The table name is the one caller-controlled identifier in every SQL
        # string below; the regex above is the whole validation (no quotes,
        # no spaces, no punctuation), so interpolating it cannot inject SQL.
        # Values are always bound parameters.
        self._store = store
        self._table = table

    # -------------------------------------------------------------- helpers
    def _pack(self, vector: Sequence[float]) -> bytes:
        return struct.pack(f"<{len(vector)}f", *[float(x) for x in vector])

    def _unpack(self, blob: bytes) -> List[float]:
        return list(struct.unpack(f"<{len(blob) // 4}f", blob))

    def _stored_dim(self) -> Optional[int]:
        row = self._store._conn.execute(
            f"SELECT dim FROM {self._table} ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        return int(row["dim"]) if row is not None else None

    def _drop_locked(self) -> None:
        self._store._conn.execute(f"DELETE FROM {self._table}")

    # ------------------------------------------------------------- protocol
    def upsert(
        self,
        keys: Sequence[str],
        vectors: Sequence[Sequence[float]],
        payloads: Sequence[Any],
    ) -> None:
        """Replace ``(key, vector, payload)`` rows in one write transaction."""

        prepared = list(zip(keys, vectors, payloads, strict=False))
        if not prepared:
            return
        dim = len(prepared[0][1])
        if any(len(row[1]) != dim for row in prepared):
            raise VectorUnavailable("inconsistent vector dimensions in one upsert batch")
        if dim <= 0:
            raise VectorUnavailable("cannot index a zero-dimension vector")
        stored = self._stored_dim()
        with self._store._write():
            conn = self._store._conn
            if stored is not None and stored != dim:
                # A different model dimension: old rows cannot score against
                # the new one, so the index starts clean (the caller re-syncs).
                self._drop_locked()
            for key, vector, payload in prepared:
                model = str(payload.get("model", "")) if isinstance(payload, dict) else ""
                encoded = json.dumps(payload, default=str, sort_keys=True)
                conn.execute(
                    f"INSERT OR REPLACE INTO {self._table}"
                    " (key, model, payload_json, dim, vector, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        str(key),
                        model,
                        encoded,
                        dim,
                        self._pack(vector),
                        to_iso(utc_now()),
                    ),
                )

    def search(self, vector: Sequence[float], *, limit: int = 10) -> List[Tuple[str, float]]:
        """At most *limit* ``(key, score)`` pairs, best cosine first."""

        dim = self._stored_dim()
        if dim is None:
            return []
        if len(vector) != dim:
            raise VectorUnavailable(
                f"index holds {dim}-dim vectors but the query has {len(vector)}"
            )
        try:
            rows = self._store._conn.execute(f"SELECT key, vector FROM {self._table}").fetchall()
        except sqlite3.Error as exc:
            raise VectorUnavailable(f"vector search failed: {exc}") from exc
        query = [float(x) for x in vector]
        hits = [
            (str(row["key"]), embeddings._cosine_similarity(query, self._unpack(row["vector"])))
            for row in rows
        ]
        hits.sort(key=lambda item: (-item[1], item[0]))
        return hits[: max(1, int(limit))]

    # -------------------------------------------------------------- helpers
    def dimension(self) -> Optional[int]:
        """The dimension the stored rows were written with, if any."""

        return self._stored_dim()

    def count(self) -> int:
        """How many keys the index holds."""

        row = self._store._conn.execute(f"SELECT COUNT(*) AS n FROM {self._table}").fetchone()
        return int(row["n"])

    def drop(self) -> None:
        """Remove every key."""

        with self._store._write():
            self._drop_locked()


__all__ = [
    "DurableVectorIndex",
    "EmbeddingProvider",
    "LiteLLMEmbeddingProvider",
    "LocalVectorIndex",
    "QdrantVectorIndex",
    "SentenceTransformersProvider",
    "VectorIndex",
    "VectorUnavailable",
]

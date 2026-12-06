"""Embedding and vector abstractions for the cognitive core.

Every predictor that needs vectors talks to two protocols, so the concrete
store is a decision, not an architecture change:

* ``EmbeddingProvider`` — text in, vectors out, ``None`` meaning "fall back
  to token matching". The default implementation delegates to the repo's
  existing LiteLLM gateway (``embeddings.embed_texts``); the gateway call is
  never reimplemented here.
* ``VectorIndex`` — keys, vectors and payloads in; cosine-ranked hits out.
  ``LocalVectorIndex`` is the in-process default and stays authoritative;
  Qdrant/Sentence-Transformers adapters are import-guarded (their packages
  are never imported at module load) and raise ``VectorUnavailable`` naming
  the missing package instead of an ImportError at import time.
"""

from __future__ import annotations

import importlib
from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple, runtime_checkable

from . import embeddings
from .models import LearningError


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


__all__ = [
    "EmbeddingProvider",
    "LiteLLMEmbeddingProvider",
    "LocalVectorIndex",
    "QdrantVectorIndex",
    "SentenceTransformersProvider",
    "VectorIndex",
    "VectorUnavailable",
]

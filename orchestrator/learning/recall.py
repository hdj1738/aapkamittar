"""Recall@k benchmark for the three retrieval paths.

One episode set, one query list, three scoring paths — so the numbers are
directly comparable:

* **token** — deterministic keyword overlap (the phase-1 path);
* **embedding** — one batch call, cosine via the gateway provider;
* **vector** — the query embedded once, answered by the durable index.

A query is an episode's own request text (falling back to its summary) and it
counts as a hit when that episode's key lands in the path's top-k among *all*
candidates — episodic, semantic and procedural alike. A path whose inputs are
missing reports zeros rather than guessing; nothing here raises, and nothing
here touches a verdict, a permission or a capability rule.
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence, Tuple

from . import embeddings
from .engine import _words as _tokens
from .memory import MemoryCore
from .models import Episode, MemoryKind

#: The report's shape is a contract; keep these lists in one place.
_PATH_NAMES: Tuple[str, str, str] = ("token", "embedding", "vector")


class RecallBenchmark:
    """Score retrieval quality on the episodes a MemoryCore already holds."""

    def __init__(self, memory: MemoryCore) -> None:
        self._memory = memory

    def run(self, *, k: int = 5, limit: int = 20) -> Dict[str, Any]:
        k = max(1, int(k))
        episodes: List[Episode] = sorted(
            self._memory.episodes(limit=limit), key=lambda item: item.episode_id
        )
        queries = [
            (episode.episode_id, episode.request or episode.summary)
            for episode in episodes
            if (episode.request or episode.summary)
        ]
        candidates = self._memory._candidates(tuple(MemoryKind))
        hits: Dict[str, List[bool]] = {name: [] for name in _PATH_NAMES}
        for episode_key, query_text in queries:
            wanted_tokens = set(_tokens(query_text))
            token_keys = self._token_ranking(wanted_tokens, candidates)
            for name, ranked in (
                ("token", token_keys),
                ("embedding", self._batch_ranking(query_text, wanted_tokens, candidates)),
                ("vector", self._index_ranking(query_text, candidates)),
            ):
                hits[name].append(episode_key in ranked[:k])
        report: Dict[str, Any] = {
            "k": k,
            "n": len(queries),
            "paths": {
                name: {
                    "hits": sum(1 for flag in hits[name] if flag),
                    "recall": _ratio(sum(1 for flag in hits[name] if flag), len(queries)),
                }
                for name in _PATH_NAMES
            },
            "queries": [
                {
                    "episode_id": episode_key,
                    "query": query_text[:200],
                    "hits": {name: hits[name][index] for name in _PATH_NAMES},
                }
                for index, (episode_key, query_text) in enumerate(queries)
            ],
        }
        return report

    # ------------------------------------------------------------- rankings
    @staticmethod
    def _token_ranking(wanted_tokens: set, candidates: Sequence[Tuple[str, str, Any]]) -> List[str]:
        scored = [
            (key, float(len(wanted_tokens & set(_tokens(text))))) for key, text, _item in candidates
        ]
        scored.sort(key=lambda row: (-row[1], row[0]))
        return [key for key, _score in scored]

    def _batch_ranking(
        self,
        query_text: str,
        wanted_tokens: set,
        candidates: Sequence[Tuple[str, str, Any]],
    ) -> List[str]:
        """One batch call embedding the query and every candidate text."""

        del wanted_tokens
        texts = [query_text] + [text for _, text, _ in candidates]
        vectors = self._memory._embed(texts)
        if vectors is None or len(vectors) != len(texts):
            return []
        query = vectors[0]
        scored = [
            (key, embeddings._cosine_similarity(query, vector))
            for (key, _text, _item), vector in zip(candidates, vectors[1:], strict=False)
        ]
        scored.sort(key=lambda row: (-row[1], row[0]))
        return [key for key, _score in scored]

    def _index_ranking(
        self, query_text: str, candidates: Sequence[Tuple[str, str, Any]]
    ) -> List[str]:
        """One query embedding, answered by the durable vector index."""

        if not self._memory.embedding_index_available():
            return []
        vectors = self._memory._embed([query_text])
        if vectors is None or len(vectors) != 1:
            return []
        try:
            hits = self._memory.vector_index.search(  # type: ignore[union-attr]
                vectors[0], limit=max(len(candidates), 1)
            )
        except Exception:
            return []
        return [key for key, _score in hits]


def _ratio(part: int, whole: int) -> float:
    return (part / whole) if whole else 0.0


__all__ = ["RecallBenchmark"]

"""MemoryCore — three memory types over one store, retrieval with fallbacks.

The three kinds stay separate on purpose:

* **episodic** — the ``cognition_episodes``/``cognition_experiences`` rows:
  what actually happened, in one run;
* **semantic** — *validated* lessons plus per-signature statistics
  ("signature X: 7 successes / 9 episodes"). A proposed lesson is never here,
  because retrieval must never hand an unvalidated rule to the planner;
* **procedural** — validated lessons plus workflow traces derived from the
  SUCCESS/CORRECTION experiences of successful episodes.

``retrieve`` ranks all three by the embedding provider when one is supplied,
and by deterministic token overlap otherwise; the fallback is recorded on the
result (``source``, ``fallback``) so the caller can see which path answered.
Every path here is read-only over the store except ``remember``, and nothing
here can change a verdict, a permission or a capability rule.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import embeddings
from .engine import _words as _tokens
from .models import (
    Episode,
    EpisodeOutcome,
    Experience,
    ExperienceKind,
    LessonStatus,
    MemoryKind,
    ProceduralStrategy,
    RetrievalResult,
    SemanticFact,
)
from .store import LearningStore
from .vector import EmbeddingProvider, VectorIndex

#: How far each scan reaches before giving the reader a bounded answer.
_SCAN_LIMIT = 200


class MemoryCore:
    """Read/write surface for the cognitive core's three memory types."""

    def __init__(
        self,
        store: LearningStore,
        *,
        embedding_provider: Optional[EmbeddingProvider] = None,
        vector_index: Optional[VectorIndex] = None,
    ) -> None:
        self.store = store
        self.embedding_provider = embedding_provider
        self.vector_index = vector_index

    # ----------------------------------------------------------- episodic write
    def remember(self, episode: Episode, experiences: Sequence[Experience]) -> Episode:
        """Capture (or re-capture) one episode plus its granular experiences.

        The episode upsert is idempotent on ``(run_id, task_id, kind)``;
        experiences are appended to the stored episode.
        """
        stored, _ = self.store.upsert_episode(episode)
        for item in experiences:
            self.store.insert_experience(
                Experience(
                    experience_id=item.experience_id,
                    episode_id=stored.episode_id,
                    kind=item.kind,
                    source=item.source,
                    source_ref=item.source_ref,
                    detail=item.detail,
                    payload=dict(item.payload),
                    created_at=item.created_at,
                )
            )
        return stored

    # ----------------------------------------------------------- episodic reads
    def episodes(self, **kwargs: Any) -> List[Episode]:
        return self.store.episodes(**kwargs)

    def episode(self, episode_id: str) -> Optional[Episode]:
        return self.store.episode(episode_id)

    def episode_for_run(self, run_id: str, kind: Optional[str] = None) -> Optional[Episode]:
        return self.store.episode_for_run(run_id, kind)

    def experiences(
        self, episode_id: str, *, kind: Optional[ExperienceKind] = None
    ) -> List[Experience]:
        return self.store.experiences(episode_id, kind=kind)

    def features(self, episode: Episode, experiences: Sequence[Experience]) -> Dict[str, float]:
        from .features import features as _features

        return _features(episode, experiences)

    # ---------------------------------------------------------- semantic reads
    def semantic_memory(
        self, *, limit: int = 20, signature: Optional[str] = None
    ) -> List[SemanticFact]:
        """Validated lessons plus per-signature base rates — never proposed."""

        facts: List[SemanticFact] = []
        for lesson in self.store.lessons(status=LessonStatus.VALIDATED, limit=limit):
            if signature is not None and lesson.signature != signature:
                continue
            facts.append(
                SemanticFact(
                    fact_id=f"LES-{lesson.lesson_id}",
                    signature=lesson.signature,
                    statement=lesson.situation,
                    confidence=lesson.confidence,
                    sample_size=lesson.sample_size,
                    source="lesson",
                )
            )
        facts.extend(self._signature_statistics(limit=limit, signature=signature))
        return facts[: max(1, int(limit))]

    def _signature_statistics(self, *, limit: int, signature: Optional[str]) -> List[SemanticFact]:
        if signature is not None:
            groups: Dict[str, List[Episode]] = {}
            outcomes = self.store.signature_outcomes(signature)
            if outcomes:
                groups[signature] = list(outcomes)
        else:
            groups = {}
            for episode in self.store.episodes(limit=_SCAN_LIMIT):
                groups.setdefault(episode.signature, []).append(episode)
        facts: List[SemanticFact] = []
        for sig in sorted(groups):
            episodes_ = groups[sig]
            successes = sum(1 for item in episodes_ if item.outcome is EpisodeOutcome.SUCCESS)
            total = len(episodes_)
            facts.append(
                SemanticFact(
                    fact_id=f"STAT-{sig}",
                    signature=sig,
                    statement=f"signature {sig}: {successes} successes / {total} episodes",
                    confidence=(successes / total) if total else 0.0,
                    sample_size=total,
                    source="signature_statistics",
                )
            )
        return facts[: max(1, int(limit))]

    # -------------------------------------------------------- procedural reads
    def procedural_memory(
        self, *, limit: int = 20, signature: Optional[str] = None
    ) -> List[ProceduralStrategy]:
        """Validated lessons plus traces from successful episodes only."""

        strategies: List[ProceduralStrategy] = []
        for lesson in self.store.lessons(status=LessonStatus.VALIDATED, limit=limit):
            if signature is not None and lesson.signature != signature:
                continue
            strategies.append(
                ProceduralStrategy(
                    strategy_id=f"LES-{lesson.lesson_id}",
                    signature=lesson.signature,
                    trigger=lesson.situation,
                    steps=(lesson.recommended_action,),
                    evidence_runs=tuple(lesson.evidence_runs),
                    confidence=lesson.confidence,
                    sample_size=lesson.sample_size,
                )
            )
        for episode in self.store.episodes(limit=_SCAN_LIMIT):
            if episode.outcome is not EpisodeOutcome.SUCCESS:
                continue
            if signature is not None and episode.signature != signature:
                continue
            steps = tuple(
                item.detail[:200]
                for item in self.store.experiences(episode.episode_id)
                if item.kind is ExperienceKind.SUCCESS
            )
            if not steps:
                continue
            strategies.append(
                ProceduralStrategy(
                    strategy_id=f"TRACE-{episode.episode_id}",
                    signature=episode.signature,
                    trigger=(episode.request or episode.summary)[:200],
                    steps=steps,
                    evidence_runs=(episode.run_id,),
                    confidence=1.0,
                    sample_size=len(steps),
                )
            )
        return strategies[: max(1, int(limit))]

    # ------------------------------------------------------------------ index
    def embedding_index_available(self) -> bool:
        """True when a provider AND a durable vector index are wired in."""

        return self.embedding_provider is not None and self.vector_index is not None

    def index(self, *, kinds: Optional[Sequence[Any]] = None, limit: int = _SCAN_LIMIT) -> int:
        """Embed the current candidates into the durable vector index.

        Without a provider or an index this is a no-op returning 0, and a
        provider that answers ``None`` (unconfigured or failing) also indexes
        nothing — the token path stays in charge. Idempotent: re-running
        re-embeds and replaces the same keys.
        """

        if not self.embedding_index_available():
            return 0
        candidates = self._candidates(self._resolve_kinds(kinds))
        if not candidates:
            return 0
        texts = [text for _, text, _ in candidates]
        vectors = self._embed(texts)
        if vectors is None or len(vectors) != len(candidates):
            return 0
        self.vector_index.upsert(  # type: ignore[union-attr]
            [key for key, _, _ in candidates],
            vectors,
            [{"key": key, "text": text} for key, text, _ in candidates],
        )
        return len(candidates)

    # --------------------------------------------------------------- retrieval
    def retrieve(
        self,
        query: str,
        *,
        kinds: Optional[Sequence[Any]] = None,
        limit: int = 10,
    ) -> RetrievalResult:
        """Rank episodic, semantic and procedural items against *query*.

        Three paths, first available wins, all recorded on the result:

        1. **durable index** — provider + vector index: the query is embedded
           once and the index answers (``source="embedding"``,
           ``fallback=False``);
        2. **batch embedding** — provider only: every candidate is embedded
           in one call and cosine ranks them (same ``source``/``fallback``);
        3. **token overlap** — deterministic keywords (``source="token"``,
           ``fallback=True``).

        A provider that is absent, fails, or returns an unusable shape falls
        back silently — retrieval never raises and never returns a
        non-validated lesson.
        """
        wanted = self._resolve_kinds(kinds)
        candidates = self._candidates(wanted)
        if not candidates:
            return RetrievalResult(query=query, source="token", items=(), fallback=True)
        indexed = self._search_index(query, candidates)
        if indexed is not None:
            return RetrievalResult(query=query, source="embedding", items=indexed, fallback=False)
        vectors = self._embed([query] + [text for _, text, _ in candidates])
        if vectors is not None and len(vectors) == len(candidates) + 1:
            scored = [
                (key, embeddings._cosine_similarity(vectors[0], vector), item)
                for (key, _, item), vector in zip(candidates, vectors[1:], strict=False)
            ]
            scored.sort(key=lambda row: (-row[1], row[0]))
            items = tuple(item for _, _, item in scored[: max(1, int(limit))])
            return RetrievalResult(query=query, source="embedding", items=items, fallback=False)
        wanted_tokens = set(_tokens(query))
        scored = [
            (key, float(len(wanted_tokens & set(_tokens(text)))), item)
            for key, text, item in candidates
        ]
        scored.sort(key=lambda row: (-row[1], row[0]))
        matches = [row for row in scored if row[1] > 0.0][: max(1, int(limit))]
        items = tuple(item for _, _, item in matches)
        return RetrievalResult(query=query, source="token", items=items, fallback=True)

    @staticmethod
    def _resolve_kinds(kinds: Optional[Sequence[Any]]) -> Tuple[MemoryKind, ...]:
        if kinds is None:
            return tuple(MemoryKind)
        resolved = []
        for kind in kinds:
            resolved.append(kind if isinstance(kind, MemoryKind) else MemoryKind(kind))
        seen: List[MemoryKind] = []
        for kind in resolved:
            if kind not in seen:
                seen.append(kind)
        return tuple(seen)

    def candidates(self, kinds: Optional[Sequence[Any]] = None) -> List[Tuple[str, str, Any]]:
        """The retrieval candidate set: ``(key, text, item)`` per memory row.

        The same set ``retrieve`` and ``index`` rank over, exposed so tools
        that score retrieval (e.g. the recall benchmark) rank exactly what
        retrieval sees.
        """

        return self._candidates(self._resolve_kinds(kinds))

    def _candidates(self, wanted: Tuple[MemoryKind, ...]) -> List[Tuple[str, str, Any]]:
        candidates: List[Tuple[str, str, Any]] = []
        if MemoryKind.EPISODIC in wanted:
            for episode in self.store.episodes(limit=_SCAN_LIMIT):
                text = f"{episode.request} {episode.summary}"
                candidates.append((episode.episode_id, text, episode))
        if MemoryKind.SEMANTIC in wanted:
            for fact in self.semantic_memory(limit=_SCAN_LIMIT):
                candidates.append((fact.fact_id, fact.statement, fact))
        if MemoryKind.PROCEDURAL in wanted:
            for strategy in self.procedural_memory(limit=_SCAN_LIMIT):
                text = f"{strategy.trigger} {' '.join(strategy.steps)}"
                candidates.append((strategy.strategy_id, text, strategy))
        return candidates

    def _embed(self, texts: List[str]) -> Optional[List[List[float]]]:
        if self.embedding_provider is None:
            return None
        try:
            return self.embedding_provider.embed_texts(texts)
        except Exception:
            return None

    def _search_index(
        self, query: str, candidates: List[Tuple[str, str, Any]]
    ) -> Optional[Tuple[Any, ...]]:
        """Rank *candidates* through the durable index; ``None`` to fall back.

        Only one embedding is computed (the query). Any failure — provider
        absent or raising, index absent, raising, or holding a different
        dimension — returns ``None`` and the caller uses the phase-1 paths.
        """

        if not self.embedding_index_available():
            return None
        vectors = self._embed([query])
        if vectors is None or len(vectors) != 1:
            return None
        by_key = {key: item for key, _, item in candidates}
        try:
            hits = self.vector_index.search(vectors[0], limit=len(candidates))  # type: ignore[union-attr]
        except Exception:
            return None
        items = tuple(by_key[key] for key, _score in hits if key in by_key)
        return items if items else None


__all__ = ["MemoryCore"]

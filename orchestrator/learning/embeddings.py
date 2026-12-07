"""Semantic embedding gateway for lesson retrieval.

Provides:
  - ``embed_texts``: compute vector embeddings through the repo's LiteLLM
    gateway (``litellm/routing.py``'s ``litellm_embedding``, loaded by path
    via ``orchestrator.models.routing_module`` to dodge the SDK name clash)
  - ``rank_lessons``: rank lesson candidates by ``max(token_score, cosine)``
    with a cosine floor at the threshold
  - never raises: every failure means "fall back to token matching"

Default-off: with ``LEARNING_EMBEDDING_MODEL`` unset, ``embed_texts`` returns
``None`` and callers keep their legacy behaviour unchanged.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

DEFAULT_THRESHOLD = 0.72
GATEWAY_TIMEOUT = 10  # seconds

#: The gateway's alias table (``litellm/config.yaml``), cached with the file's
#: mtime so a config edit is picked up without a restart.
_ALIAS_CACHE: Optional[Tuple[Optional[int], Dict[str, Dict[str, Any]]]] = None


def _alias_config_path() -> Path:
    """The gateway config path; a seam tests can point at a temp file."""

    return Path(__file__).resolve().parents[2] / "litellm" / "config.yaml"


def _alias_table() -> Dict[str, Dict[str, Any]]:
    """Parse the gateway config into ``{alias: entry}``; empty on failure."""

    global _ALIAS_CACHE
    try:
        stamp: Optional[int] = _alias_config_path().stat().st_mtime_ns
    except OSError:
        stamp = None
    if _ALIAS_CACHE is not None and stamp is not None and _ALIAS_CACHE[0] == stamp:
        return _ALIAS_CACHE[1]
    table: Dict[str, Dict[str, Any]] = {}
    try:
        import yaml  # type: ignore

        with _alias_config_path().open("r", encoding="utf-8") as handle:
            config = yaml.safe_load(handle) or {}
        for entry in config.get("model_list", []) or []:
            if isinstance(entry, dict) and isinstance(entry.get("model_name"), str):
                table[entry["model_name"]] = entry
    except Exception:
        table = {}
    _ALIAS_CACHE = (stamp, table) if stamp is not None else None
    return table


def resolve_embedding_model(model: str) -> Tuple[str, Dict[str, Any]]:
    """Resolve a gateway alias to ``(provider-qualified model, extra params)``.

    ``litellm.embedding`` needs a ``provider/model`` string (a bare alias is a
    BadRequestError), while operators should only ever set a friendly alias.
    An unknown or already-qualified model passes through untouched; every
    failure degrades to "call the gateway with what we were given".
    """

    entry = _alias_table().get(model)
    if not isinstance(entry, dict):
        return model, {}
    params = entry.get("litellm_params") or {}
    resolved = params.get("model")
    if not isinstance(resolved, str) or not resolved:
        return model, {}
    extra: Dict[str, Any] = {}
    api_base = params.get("api_base")
    if isinstance(api_base, str) and api_base:
        extra["api_base"] = api_base
    return resolved, extra


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity in ``[-1, 1]``; 0.0 for empty/zero vectors."""

    if not a or not b:
        return 0.0
    na = sum(x * x for x in a) ** 0.5
    nb = sum(x * x for x in b) ** 0.5
    if na == 0 or nb == 0:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    return dot / (na * nb) if dot else 0.0


def embedding_enabled() -> bool:
    """True when semantic retrieval is switched on via the environment."""

    return bool(os.environ.get("LEARNING_EMBEDDING_MODEL"))


def threshold_from_env() -> float:
    """The cosine floor; an unparsable value falls back to the default."""

    raw = os.environ.get("LEARNING_EMBEDDING_THRESHOLD", "")
    try:
        return float(raw) if raw else DEFAULT_THRESHOLD
    except ValueError:
        return DEFAULT_THRESHOLD


def embed_texts(
    texts: List[str],
    model: Optional[str] = None,
) -> Optional[List[List[float]]]:
    """Embed *texts* through the LiteLLM gateway.

    Returns ``None`` — never an exception — when the feature is off (no
    ``LEARNING_EMBEDDING_MODEL``), the SDK is missing, the gateway fails, or
    the response shape is unusable. ``None`` means: fall back to token
    matching. One call embeds the whole batch.
    """

    if not texts:
        return []

    embed_model = os.environ.get("LEARNING_EMBEDDING_MODEL") or model or ""
    if not embed_model:
        return None

    try:
        # Load the kit's routing module by path: a plain `litellm.routing`
        # import would resolve to the installed litellm SDK, not this repo.
        from ..models import routing_module

        resolved, extra = resolve_embedding_model(embed_model)
        response = routing_module().litellm_embedding(
            model=resolved, input=texts, timeout=GATEWAY_TIMEOUT, **extra
        )
    except Exception:
        return None

    try:
        rows = response["data"] if isinstance(response, dict) else response.data
        vectors: List[List[float]] = []
        for row in rows:
            vector = row["embedding"] if isinstance(row, dict) else row.embedding
            vectors.append([float(x) for x in vector])
        if len(vectors) != len(texts):
            return None
        return vectors
    except Exception:
        return None


def rank_lessons(
    query_vector: Optional[Sequence[float]],
    candidates: List[Tuple[Any, float]],
    lesson_vectors: Optional[Sequence[Optional[Sequence[float]]]] = None,
    *,
    threshold: float = DEFAULT_THRESHOLD,
) -> List[Tuple[Any, float]]:
    """Rank ``(lesson, token_score)`` candidates, deterministically.

    Pure function: no I/O, no provider calls. With ``query_vector`` and
    ``lesson_vectors`` (one aligned entry per candidate; ``None`` entries
    score as cosine 0), a candidate's final score is
    ``max(token_score, cosine)`` when ``cosine >= threshold`` and its token
    score otherwise. Without vectors the ordering is the legacy token order.
    Ties break by ``lesson_id`` ascending.
    """

    if not candidates:
        return []

    if query_vector is None or lesson_vectors is None:
        return sorted(candidates, key=lambda item: (-item[1], item[0].lesson_id))

    scored: List[Tuple[Any, float]] = []
    for index, (lesson, token_score) in enumerate(candidates):
        vector = lesson_vectors[index] if index < len(lesson_vectors) else None
        cosine = _cosine_similarity(query_vector, vector) if vector is not None else 0.0
        final = max(token_score, cosine) if cosine >= threshold else token_score
        scored.append((lesson, final))
    scored.sort(key=lambda item: (-item[1], item[0].lesson_id))
    return scored


def embed_with_cache(
    texts: List[str],
    store: Any,
    model: Optional[str] = None,
    on_fallback: Optional[Callable[[str], None]] = None,
) -> Optional[List[Optional[List[float]]]]:
    """Embed *texts*, using the ``learning_embeddings`` cache per text hash.

    Returns ``None`` (and calls *on_fallback* once) when the gateway fails,
    so the caller falls back to token matching. Cached texts count as
    served; cache hits make no gateway call.
    """

    if not embedding_enabled() and not model:
        return None

    import hashlib

    def _hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    cached: List[Optional[List[float]]] = []
    missing: List[str] = []
    missing_index: List[int] = []
    for index, text in enumerate(texts):
        hit = store.cached_embedding(_hash(text))
        if hit is not None:
            cached.append(hit)
        else:
            cached.append(None)
            missing.append(text)
            missing_index.append(index)

    if missing:
        fresh = embed_texts(missing, model)
        if fresh is None:
            if on_fallback is not None:
                on_fallback(
                    "learning_retrieval_fallback: embedding call failed, "
                    "falling back to token matching"
                )
            return None
        for offset, vector in zip(missing_index, fresh, strict=False):
            cached[offset] = vector
            store.store_embedding(_hash(texts[offset]), vector, model or "gateway")

    return cached


__all__ = [
    "DEFAULT_THRESHOLD",
    "embedding_enabled",
    "resolve_embedding_model",
    "threshold_from_env",
    "embed_texts",
    "rank_lessons",
    "embed_with_cache",
]

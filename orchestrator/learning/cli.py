"""Standalone CLI for the learning subsystem.

Registered alongside the other subsystem CLIs and runnable directly::

    python -m orchestrator.learning list
    python -m orchestrator.learning list --status validated
    python -m orchestrator.learning show LES-...
    python -m orchestrator.learning validate LES-... --actor you
    python -m orchestrator.learning propose --situation ... --action ... --signature ...
    python -m orchestrator.learning retire LES-... --reason "superseded by ..."

Every command calls the same :class:`LearningEngine` the runtime uses, so the
same validation, evidence and audit rules apply. ``--json`` prints the full
records for scripting.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Sequence

from . import embeddings
from .curation import PreferenceCurator
from .engine import LearningEngine
from .evaluation import Benchmark, ModelRegistry
from .interfaces import build_baseline_stack
from .memory import MemoryCore
from .models import LearningError, MemoryKind, ValidationError
from .recall import RecallBenchmark
from .store import LearningStore, default_db_path
from .vector import DurableVectorIndex, LiteLLMEmbeddingProvider


def _engine(args: argparse.Namespace) -> LearningEngine:
    state_dir = getattr(args, "state_dir", None) or ".orchestrator"
    return LearningEngine(LearningStore(str(default_db_path(state_dir))))


def _emit(payload: Any, as_json: bool) -> None:
    print(json.dumps(payload, indent=2) if as_json else _render(payload))


def _render(payload: Any) -> str:
    if isinstance(payload, dict) and "lesson" in payload:
        lesson = payload["lesson"]
        lines = [
            f"{lesson['lesson_id']} [{lesson['status']}] {lesson['situation']}",
            f"    action: {lesson['recommended_action']}",
            f"    signature: {lesson['signature']}  origin: {lesson['origin']}"
            f"  confidence: {lesson['confidence']:.2f}  samples: {lesson['sample_size']}",
            f"    evidence runs: {', '.join(lesson['evidence_runs']) or '(none)'}",
        ]
        if lesson.get("scope"):
            lines.append(f"    scope: {lesson['scope']}")
        if lesson.get("not_applicable_when"):
            lines.append(f"    not applicable when: {lesson['not_applicable_when']}")
        if lesson.get("limitations"):
            lines.append(f"    limitations: {lesson['limitations']}")
        applications = payload.get("applications") or []
        if applications:
            lines.append(f"    applications: {len(applications)}")
            for item in applications[-5:]:
                lines.append(
                    f"      {item['application_id']} run={item['run_id']} outcome={item['outcome']}"
                )
        return "\n".join(lines)
    if isinstance(payload, dict):
        return json.dumps(payload, indent=2)
    if isinstance(payload, list):
        if not payload:
            return "(none)"
        return "\n".join(_render(item) if isinstance(item, dict) else str(item) for item in payload)
    return str(payload)


def _cmd_list(args: argparse.Namespace) -> int:
    engine = _engine(args)
    try:
        lessons = engine.lessons(status=args.status)
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit([item.as_dict() for item in lessons], args.json)
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    engine = _engine(args)
    try:
        detail = engine.lesson_detail(args.lesson_id)
    except LearningError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(detail, args.json)
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    engine = _engine(args)
    try:
        lesson = engine.validate_lesson(
            args.lesson_id, actor=args.actor or "cat", reason=args.reason or ""
        )
    except (LearningError, ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(lesson.as_dict(), args.json)
    return 0


def _cmd_propose(args: argparse.Namespace) -> int:
    engine = _engine(args)
    payload: Dict[str, Any] = {
        "situation": args.situation,
        "recommended_action": args.action,
        "signature": args.signature,
        "scope": args.scope or "",
        "not_applicable_when": args.not_when or "",
        "evidence_runs": list(args.evidence_run or []),
        "confidence": args.confidence,
    }
    try:
        lesson = engine.propose_human_lesson(payload, actor=args.actor or "human")
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(lesson.as_dict(), args.json)
    return 0


def _cmd_retire(args: argparse.Namespace) -> int:
    engine = _engine(args)
    try:
        lesson = engine.retire_lesson(args.lesson_id, args.actor or "cat", args.reason or "")
    except (LearningError, ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(lesson.as_dict(), args.json)
    return 0


def _memory(args: argparse.Namespace, *, embed: bool = False) -> MemoryCore:
    """A MemoryCore over the CLI's state dir.

    With *embed* set, the CLI wires the same gateway the runtime uses
    (``LEARNING_EMBEDDING_MODEL`` decides) plus the durable vector index, so
    ``retrieve`` answers from the index. Without it, the core is the phase-1
    token-matching core — byte-identical results.
    """

    store = _engine(args).store
    if not embed or not embeddings.embedding_enabled():
        return MemoryCore(store)
    return MemoryCore(
        store,
        embedding_provider=LiteLLMEmbeddingProvider(),
        vector_index=DurableVectorIndex(store),
    )


def _cmd_retrieve(args: argparse.Namespace) -> int:
    memory = _memory(args, embed=not getattr(args, "no_embed", False))
    kinds: Optional[List[MemoryKind]] = None
    if args.kinds:
        kinds = [MemoryKind(name.strip().lower()) for name in args.kinds.split(",") if name.strip()]
    result = memory.retrieve(args.query, kinds=kinds, limit=args.limit)
    payload = [
        {"item": item.as_dict(), "source": result.source, "fallback": result.fallback}
        for item in result.items
    ]
    _emit(payload, args.json)
    return 0


def _advisory_config() -> Dict[str, Any]:
    """The engine config the CLI inspects with: compute-as-shadow.

    The CLI is read-only, so it asks for the bundle without the live evidence
    floor — the runtime's own mode and thresholds stay the supervisor's call.
    """

    return {
        "cognitive_advisory_mode": "shadow",
        "cognitive_rework_floor": 1,
        "cognitive_rework_cap_default": 2,
        "cognitive_human_ask_threshold": 0.4,
        "cognitive_min_episodes": 0,
        "max_rework": 2,
    }


def _advisory_engine(args: argparse.Namespace) -> Any:
    from .advisory import AdvisoryEngine
    from .evaluation import ModelRegistry

    memory = _memory(args, embed=False)
    return AdvisoryEngine(memory, ModelRegistry(memory.store), _advisory_config())


def _cmd_advisory(args: argparse.Namespace) -> int:
    engine = _advisory_engine(args)
    advisory = engine.advisory_for(args.task, signature=args.signature)
    if advisory is None:
        _emit({"signature": args.signature, "advisory": None}, args.json)
        return 0
    _emit(advisory.as_dict(), args.json)
    return 0


def _cmd_applications(args: argparse.Namespace) -> int:
    memory = _memory(args)
    rows = memory.store.cognition_applications(
        run_id=getattr(args, "run", None),
        outcome=getattr(args, "outcome", None),
        limit=args.limit,
    )
    _emit(rows, args.json)
    return 0


def _human_asked(state_dir: str, run_id: str) -> bool:
    """Whether an accepted human assignment exists for *run_id*.

    The same lookup the supervisor's ``_score_advisory`` performs, so the
    CLI re-scores the human-ask rows against reality instead of assuming no
    human was involved.
    """

    from ..human_tasks.service import AssignmentService
    from ..human_tasks.store import AssignmentStore
    from ..human_tasks.store import default_db_path as assignments_db_path

    try:
        service = AssignmentService(AssignmentStore(str(assignments_db_path(state_dir))))
        return bool(service.list_assignments(status="accepted", linked_run_id=run_id))
    except Exception:  # noqa: BLE001 - unknown is not an error here
        return False


def _cmd_score(args: argparse.Namespace) -> int:
    from ..store import Store as StateStore

    engine = _advisory_engine(args)
    state_dir = getattr(args, "state_dir", None) or ".orchestrator"
    run = None
    state = ""
    subtasks: List[Dict[str, Any]] = []
    try:
        state_store = StateStore(str(default_db_path(state_dir).parent / "state.db"))
        try:
            run = state_store.get_run(args.run_id)
            state = str(run.get("state")) if run else ""
            subtasks = state_store.subtasks(args.run_id)
        finally:
            state_store.close()
    except Exception:  # noqa: BLE001 - an unreadable state store scores nothing
        state = ""
    rework_total = sum(int(item.get("rework") or 0) for item in subtasks)
    scored = engine.score_run(
        args.run_id,
        state=state,
        rework_total=rework_total,
        human_asked=_human_asked(state_dir, args.run_id),
    )
    _emit({"run_id": args.run_id, "scored": scored}, args.json)
    return 0


def _cmd_recall(args: argparse.Namespace) -> int:
    memory = _memory(args, embed=not getattr(args, "no_embed", False))
    if memory.embedding_index_available():
        memory.index()
    report = RecallBenchmark(memory).run(k=args.k, limit=args.limit)
    _emit(report, args.json)
    return 0


def _cmd_episodes(args: argparse.Namespace) -> int:
    memory = _memory(args)
    episodes = memory.episodes(limit=args.limit, signature=args.signature)
    _emit([item.as_dict() for item in episodes], args.json)
    return 0


def _cmd_episode(args: argparse.Namespace) -> int:
    memory = _memory(args)
    episode = memory.episode(args.episode_id)
    if episode is None:
        print(f"error: unknown episode '{args.episode_id}'", file=sys.stderr)
        return 2
    payload = {
        "episode": episode.as_dict(),
        "experiences": [item.as_dict() for item in memory.experiences(episode.episode_id)],
    }
    _emit(payload, args.json)
    return 0


def _cmd_memories(args: argparse.Namespace) -> int:
    memory = _memory(args)
    payload = {
        "semantic": [item.as_dict() for item in memory.semantic_memory(limit=args.limit)],
        "procedural": [item.as_dict() for item in memory.procedural_memory(limit=args.limit)],
    }
    _emit(payload, args.json)
    return 0


def _cmd_models(args: argparse.Namespace) -> int:
    versions = ModelRegistry(_engine(args).store).history(args.name)
    _emit([item.as_dict() for item in versions], args.json)
    return 0


def _cmd_benchmark(args: argparse.Namespace) -> int:
    memory = _memory(args)
    registry = ModelRegistry(memory.store)
    stack = build_baseline_stack(memory)
    model = stack.get(args.name)
    if model is None:
        print(f"error: no baseline model named '{args.name}'", file=sys.stderr)
        return 2
    result = registry.benchmark(args.name, args.version, model, Benchmark(memory).cases())
    _emit(result.as_dict(), args.json)
    return 0


def _cmd_promote(args: argparse.Namespace) -> int:
    registry = ModelRegistry(_engine(args).store)
    promoted = registry.promote(
        args.name, args.version, actor=args.actor or "cat", min_gain=args.min_gain
    )
    _emit(promoted.as_dict(), args.json)
    return 0


def _cmd_rollback(args: argparse.Namespace) -> int:
    registry = ModelRegistry(_engine(args).store)
    restored = registry.rollback(args.name, actor=args.actor or "cat", reason=args.reason or "")
    _emit(restored.as_dict(), args.json)
    return 0


def _cmd_export_preferences(args: argparse.Namespace) -> int:
    curator = PreferenceCurator(_memory(args))
    pairs = curator.collect()

    # Also load cognition_preference pairs from the store so that rework pairs
    # (generated by the pair generator with source="generator") are visible in
    # the exported corpus.  Merge by pair_id, keeping the first occurrence
    # (rework pairs retain their provenance context; episodes are imported as-is).
    store = _engine(args).store
    stored_pairs = store.preference_pairs(limit=10_000)
    seen_ids: set = set()
    merged: List[Any] = []
    for p in pairs + stored_pairs:
        pid = p.pair_id
        if pid in seen_ids:
            continue
        seen_ids.add(pid)
        merged.append(p)

    count = curator.export_jsonl(merged, args.path)
    report = curator.validate(merged)
    _emit(
        {
            "exported": count,
            "path": str(args.path),
            "validation": {
                "ok": report.ok,
                "reasons": list(report.reasons),
                "pair_count": report.pair_count,
            },
        },
        args.json,
    )
    return 0


def _add_json(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="machine-readable output",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m orchestrator.learning",
        description="Evidence-based learning: lessons from verified outcomes.",
    )
    parser.add_argument("--state-dir", default=None, help="runtime state directory")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    subparsers = parser.add_subparsers(dest="command", required=True)

    listing = subparsers.add_parser("list", help="list lessons")
    listing.add_argument("--status", default=None, help="proposed|validated|retired|rejected")
    listing.set_defaults(func=_cmd_list)
    _add_json(listing)

    show = subparsers.add_parser("show", help="one lesson with applications and audit")
    show.add_argument("lesson_id")
    show.set_defaults(func=_cmd_show)
    _add_json(show)

    validate = subparsers.add_parser("validate", help="promote a proposed lesson (needs evidence)")
    validate.add_argument("lesson_id")
    validate.add_argument("--actor", default=None)
    validate.add_argument("--reason", default=None)
    validate.set_defaults(func=_cmd_validate)
    _add_json(validate)

    propose = subparsers.add_parser("propose", help="record a human-stated lesson as proposed")
    propose.add_argument("--situation", required=True)
    propose.add_argument("--action", required=True, help="recommended action")
    propose.add_argument("--signature", required=True)
    propose.add_argument("--scope", default=None)
    propose.add_argument("--not-when", default=None)
    propose.add_argument("--evidence-run", action="append", help="a supporting run id")
    propose.add_argument("--confidence", type=float, default=0.5)
    propose.add_argument("--actor", default=None)
    propose.set_defaults(func=_cmd_propose)
    _add_json(propose)

    retire = subparsers.add_parser("retire", help="retire or reject a lesson with a reason")
    retire.add_argument("lesson_id")
    retire.add_argument("--reason", default=None)
    retire.add_argument("--actor", default=None)
    retire.set_defaults(func=_cmd_retire)
    _add_json(retire)

    retrieve = subparsers.add_parser(
        "retrieve", help="search episodic, semantic and procedural memory"
    )
    retrieve.add_argument("query", help="what to search memory for")
    retrieve.add_argument(
        "--kinds", default=None, help="comma-separated: episodic,semantic,procedural"
    )
    retrieve.add_argument("--limit", type=int, default=10, help="max hits")
    retrieve.add_argument(
        "--no-embed",
        action="store_true",
        default=argparse.SUPPRESS,
        help="force token matching even when LEARNING_EMBEDDING_MODEL is set",
    )
    retrieve.set_defaults(func=_cmd_retrieve)
    _add_json(retrieve)

    recall = subparsers.add_parser(
        "recall", help="score token, embedding and vector retrieval recall@k"
    )
    recall.add_argument("--k", type=int, default=5, help="recall@k")
    recall.add_argument("--limit", type=int, default=20, help="episodes scored")
    recall.add_argument(
        "--no-embed",
        action="store_true",
        default=argparse.SUPPRESS,
        help="score token matching only, even with LEARNING_EMBEDDING_MODEL set",
    )
    recall.set_defaults(func=_cmd_recall)
    _add_json(recall)

    advisory = subparsers.add_parser(
        "advisory", help="the predictor advisory for a task (read-only)"
    )
    advisory.add_argument("task")
    advisory.add_argument("--signature", required=True)
    advisory.set_defaults(func=_cmd_advisory)
    _add_json(advisory)

    applications = subparsers.add_parser(
        "applications", help="advisory applications with their scored outcomes"
    )
    applications.add_argument("--run", default=None, help="only this run id")
    applications.add_argument(
        "--outcome",
        default=None,
        help="helped|neutral|hurt|unknown",
    )
    applications.add_argument("--limit", type=int, default=100, help="max rows")
    applications.set_defaults(func=_cmd_applications)
    _add_json(applications)

    score = subparsers.add_parser("score", help="score a run's advisory applications (idempotent)")
    score.add_argument("run_id")
    score.set_defaults(func=_cmd_score)
    _add_json(score)

    episodes = subparsers.add_parser("episodes", help="list captured episodes")
    episodes.add_argument("--limit", type=int, default=50)
    episodes.add_argument("--signature", default=None)
    episodes.set_defaults(func=_cmd_episodes)
    _add_json(episodes)

    episode = subparsers.add_parser("episode", help="one episode with its experiences")
    episode.add_argument("episode_id")
    episode.set_defaults(func=_cmd_episode)
    _add_json(episode)

    memories = subparsers.add_parser("memories", help="semantic and procedural memory")
    memories.add_argument("--limit", type=int, default=20)
    memories.set_defaults(func=_cmd_memories)
    _add_json(memories)

    models = subparsers.add_parser("models", help="list registered model versions")
    models.add_argument("name", nargs="?", default=None)
    models.set_defaults(func=_cmd_models)
    _add_json(models)

    benchmark = subparsers.add_parser("benchmark", help="score a version on held-out cases")
    benchmark.add_argument("name")
    benchmark.add_argument("version")
    benchmark.set_defaults(func=_cmd_benchmark)
    _add_json(benchmark)

    promote = subparsers.add_parser("promote", help="promote a benchmarked version")
    promote.add_argument("name")
    promote.add_argument("version")
    promote.add_argument("--actor", default=None)
    promote.add_argument("--min-gain", type=float, default=0.01)
    promote.set_defaults(func=_cmd_promote)
    _add_json(promote)

    rollback = subparsers.add_parser("rollback", help="restore the previous version")
    rollback.add_argument("name")
    rollback.add_argument("--actor", default=None)
    rollback.add_argument("--reason", default=None)
    rollback.set_defaults(func=_cmd_rollback)
    _add_json(rollback)

    export = subparsers.add_parser(
        "export-preferences", help="write the curated preference dataset as JSONL"
    )
    export.add_argument("path")
    export.set_defaults(func=_cmd_export_preferences)
    _add_json(export)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    except LearningError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

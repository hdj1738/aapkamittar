"""Graph data for the Agent Flow Visualizer.

Pure functions that turn the events and subtasks a run actually recorded into
nodes and edges — agents, tasks/subtasks, delegation or handoff, and task
dependencies. Nothing is invented: an edge exists only when an event or a
subtask field records the relationship, and missing data produces fewer nodes
rather than fabricated ones.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

AGENT = "agent"
TASK = "task"

#: Statuses a node can carry.
TASK_PENDING = "PENDING"
TASK_RUNNING = "RUNNING"
TASK_DONE = "COMPLETED"
TASK_FAILED = "FAILED"
TASK_BLOCKED = "BLOCKED"

#: Events that connect two agents (a handoff, a review, a decision).
_AGENT_TO_AGENT = {
    "worker_handoff": "handed work to",
    "handoff_received": "received work from",
    "review_decision": "reviewed",
    "qa_decision": "checked",
    "audit_decision": "audited",
    "handoff_invalid": "rejected the handoff of",
    "agent_blocked": "blocked",
}

#: Events that connect an agent to a task.
_AGENT_TO_TASK = {
    "agent_started": "started",
    "agent_completed": "completed",
    "agent_failed": "failed",
    "agent_blocked": "blocked",
    "worker_handoff": "handed over",
}

_TASK_FROM_STATE = {
    "COMPLETED": TASK_DONE,
    "FAILED": TASK_FAILED,
    "BLOCKED": TASK_BLOCKED,
    "RUNNING": TASK_RUNNING,
    "REWORK": TASK_RUNNING,
    "PENDING": TASK_PENDING,
    "READY": TASK_PENDING,
}


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _role_of(event: Dict[str, Any]) -> str:
    return _text(event.get("agent_id")) or _text(event.get("role")) or "orchestrator"


def build_graph(
    events: Sequence[Dict[str, Any]],
    *,
    subtasks: Optional[Sequence[Dict[str, Any]]] = None,
    names: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Build ``{"nodes": [...], "edges": [...], "stats": {...}}`` for a run.

    Nodes are agents and tasks; edges are recorded relationships only. Task
    nodes without any recorded agent still appear (from the subtask table), so a
    task that was never started is shown as pending instead of being dropped.
    """

    names = names or {}
    nodes: Dict[Tuple[str, str], Dict[str, Any]] = {}
    edges: List[Dict[str, Any]] = []
    seen_edges: set = set()

    def add_node(kind: str, key: str, **extra: Any) -> Dict[str, Any]:
        identifier = (kind, key)
        if identifier not in nodes:
            nodes[identifier] = {
                "id": f"{kind}:{key}",
                "kind": kind,
                "key": key,
                "label": names.get(key, key),
                "status": None,
                "detail": {},
                **extra,
            }
        return nodes[identifier]

    def add_edge(source: str, target: str, relation: str, evidence: Dict[str, Any]) -> None:
        signature = (source, target, relation)
        if signature in seen_edges:
            return
        seen_edges.add(signature)
        edges.append(
            {
                "source": source,
                "target": target,
                "relation": relation,
                "event": evidence.get("event"),
                "event_id": evidence.get("event_id"),
                "ts": evidence.get("ts"),
                "message": evidence.get("message"),
            }
        )

    for event in events:
        name = _text(event.get("event"))
        agent = _role_of(event)
        agent_node = add_node(AGENT, agent)
        if event.get("status") in ("failed", "denied", "error", "blocked"):
            agent_node["status"] = "FAILED"
        elif agent_node["status"] not in ("FAILED",) and name in (
            "agent_completed",
            "run_completed",
        ):
            agent_node["status"] = "COMPLETED"
        elif name in ("agent_started", "worker_handoff", "model_request_started"):
            agent_node["status"] = "WORKING"
        agent_node["detail"].setdefault("events", 0)
        agent_node["detail"]["events"] += 1

        task_id = _text(event.get("task_id"))
        if task_id:
            task_node = add_node(TASK, task_id, label=task_id)
            task_node["status"] = (
                "FAILED"
                if event.get("status") in ("failed", "denied", "error", "blocked")
                else "COMPLETED"
                if name in ("agent_completed",)
                else "RUNNING"
                if name in ("agent_started", "worker_handoff", "tool_call_started")
                else task_node["status"]
            )
            task_node["detail"]["agent"] = agent
            task_node["detail"]["last_event"] = name
            if name in _AGENT_TO_TASK:
                add_edge(agent_node["id"], task_node["id"], _AGENT_TO_TASK[name], event)

        if name in _AGENT_TO_AGENT:
            message = _text(event.get("message"))
            target = _target_from_message(message, event)
            if target:
                other = add_node(AGENT, target)
                add_edge(
                    agent_node["id"], other["id"], _AGENT_TO_AGENT[name], event
                )

    for task in subtasks or []:
        task_id = _text(task.get("task_id"))
        if not task_id:
            continue
        node = add_node(TASK, task_id, label=task_id)
        node["status"] = _TASK_FROM_STATE.get(
            _text(task.get("state")).upper(), TASK_PENDING
        )
        node["detail"].update(
            {
                "state": task.get("state"),
                "role": task.get("role"),
                "attempts": task.get("attempts"),
                "rework": task.get("rework"),
                "decision": task.get("decision"),
                "scope": task.get("scope"),
                "acceptance_criteria": task.get("acceptance_criteria"),
            }
        )
        role = _text(task.get("role"))
        if role:
            agent_node = add_node(AGENT, role)
            add_edge(agent_node["id"], node["id"], "owns", {})
        for dependency in task.get("dependencies") or []:
            add_edge(f"{TASK}:{dependency}", node["id"], "depends on", {})

    return {
        "nodes": [nodes[key] for key in sorted(nodes, key=lambda k: (k[0], k[1]))],
        "edges": edges,
        "stats": {
            "agents": sum(1 for key in nodes if key[0] == AGENT),
            "tasks": sum(1 for key in nodes if key[0] == TASK),
            "edges": len(edges),
            "completed_tasks": sum(
                1 for key, node in nodes.items()
                if key[0] == TASK and node["status"] == TASK_DONE
            ),
            "failed_tasks": sum(
                1 for key, node in nodes.items()
                if key[0] == TASK and node["status"] == TASK_FAILED
            ),
        },
    }


def _target_from_message(message: str, event: Dict[str, Any]) -> Optional[str]:
    """The other agent in a handoff/review message, when the event names one."""

    payload = event.get("payload") or event.get("data") or {}
    for key in ("reviewer", "reviewed_by", "actor", "target_agent", "to_agent"):
        value = payload.get(key) if isinstance(payload, dict) else None
        if _text(value):
            return _text(value)
    for marker in ("for ", "by ", "to "):
        if marker in message:
            candidate = message.split(marker, 1)[1].strip().split(" ", 1)[0]
            if candidate and candidate.isidentifier():
                return candidate
    return None


def graph_rows(graph: Dict[str, Any]) -> List[Tuple[str, str, str, str]]:
    """Flat rows for a list view: (kind, label, status, detail)."""

    rows: List[Tuple[str, str, str, str]] = []
    for node in graph.get("nodes", []):
        detail = node.get("detail") or {}
        if node["kind"] == AGENT:
            summary = f"{detail.get('events', 0)} event(s)"
        else:
            summary = ", ".join(
                f"{key}={value}"
                for key, value in (
                    ("state", detail.get("state")),
                    ("role", detail.get("role")),
                    ("attempts", detail.get("attempts")),
                    ("decision", detail.get("decision")),
                )
                if value not in (None, "")
            ) or "no recorded detail"
        rows.append((node["kind"], node["label"], node.get("status") or "unknown", summary))
    return rows


__all__ = ["AGENT", "TASK", "build_graph", "graph_rows"]
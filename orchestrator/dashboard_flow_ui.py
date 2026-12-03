"""The dashboard's Agent Flow Visualizer tab.

Draws the run's recorded graph: agents, tasks/subtasks, delegation and
dependencies. It is read-only and every node and edge comes from
:mod:`orchestrator.agent_flow`, which only asserts relationships the run
actually recorded. Clicking a node opens its details.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from . import agent_flow, dashboard_report
from .dashboard_ui import theme_text
from .replay import DEFAULT_PAGE_SIZE, ReplayService

#: Canvas colour per node kind / status.
_NODE_COLOURS = {
    ("agent", "WORKING"): dashboard_report.PINK_THEME["working"],
    ("agent", "COMPLETED"): dashboard_report.PINK_THEME["completed"],
    ("agent", "FAILED"): dashboard_report.PINK_THEME["failed"],
    ("agent", None): dashboard_report.PINK_THEME["accent_soft"],
    ("task", "COMPLETED"): dashboard_report.PINK_THEME["completed"],
    ("task", "FAILED"): dashboard_report.PINK_THEME["failed"],
    ("task", "BLOCKED"): dashboard_report.PINK_THEME["warning"],
    ("task", "RUNNING"): dashboard_report.PINK_THEME["started"],
    ("task", "PENDING"): dashboard_report.PINK_THEME["accent_soft"],
}

_COLUMNS = 4
_COLUMN_WIDTH = 210
_ROW_HEIGHT = 74


def _readable_on(fill: str) -> str:
    """Dark ink on light node fills, rose-white on dark ones."""

    value = fill.lstrip("#")
    try:
        r, g, b = (int(value[i:i + 2], 16) for i in (0, 2, 4))
    except (ValueError, IndexError):
        return dashboard_report.PINK_THEME["text"]
    luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255
    return (
        dashboard_report.PINK_THEME["on_accent"]
        if luminance > 0.62
        else dashboard_report.PINK_THEME["text"]
    )


def build_flow_tab(parent: Any, db_path: str) -> Dict[str, Any]:
    import tkinter as tk
    from tkinter import ttk

    state: Dict[str, Any] = {
        "db_path": db_path,
        "run_id": "latest",
        "graph": {"nodes": [], "edges": [], "stats": {}},
        "selected": None,
        "nodes": {},
    }

    header = ttk.Frame(parent, style="Panel.TFrame", padding=(8, 8, 8, 4))
    header.pack(fill=tk.X, padx=6, pady=(6, 2))
    ttk.Label(header, text="Run:", style="Panel.TLabel").pack(side=tk.LEFT)
    from tkinter import StringVar

    run_var = StringVar(value="latest")
    combo = ttk.Combobox(header, textvariable=run_var, width=44, state="readonly")
    combo.pack(side=tk.LEFT, padx=(4, 8))
    ttk.Button(header, text="Refresh", command=lambda: reload()).pack(side=tk.LEFT)
    summary = StringVar(value="")
    ttk.Label(header, textvariable=summary, style="Title.TLabel").pack(
        side=tk.RIGHT, fill=tk.X, expand=True
    )
    ttk.Label(header, text="recorded relationships only", style="MutedPanel.TLabel").pack(
        side=tk.RIGHT
    )

    body = ttk.Frame(parent)
    body.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
    canvas = tk.Canvas(body, background=dashboard_report.PINK_THEME["field"], height=380)
    canvas.pack(fill=tk.BOTH, expand=True, side=tk.LEFT)
    scrollbar = ttk.Scrollbar(body, orient=tk.VERTICAL, command=canvas.yview)
    scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
    canvas.configure(yscrollcommand=scrollbar.set)

    detail = tk.Text(parent, height=9, wrap=tk.WORD, state=tk.DISABLED)
    theme_text(detail, mono=True)
    detail.pack(fill=tk.X, padx=6, pady=(0, 6))

    # -------------------------------------------------------------- behaviours
    def reload() -> None:
        try:
            with ReplayService(state["db_path"]) as service:
                run = service.resolve_run(run_var.get() or "latest")
                if run is None:
                    summary.set(f"no matching run for '{run_var.get()}'")
                    return
                state["run_id"] = run["run_id"]
                events = service.events(
                    run["run_id"], limit=DEFAULT_PAGE_SIZE, include_payload=False
                )["events"]
                subtasks = (service.run(run["run_id"]) or {}).get("subtasks", [])
                runs = [item["run_id"] for item in service.runs(limit=100)["runs"]]
        except Exception as exc:  # noqa: BLE001 - the UI must never crash
            summary.set(f"ERROR: {type(exc).__name__}: {exc}")
            return
        state["graph"] = agent_flow.build_graph(events, subtasks=subtasks)
        combo.configure(values=runs)
        draw()
        stats = state["graph"]["stats"]
        summary.set(
            f"{run['run_id']} · {run['state']} · {stats['agents']} agent(s), "
            f"{stats['tasks']} task(s), {stats['completed_tasks']} done, "
            f"{stats['failed_tasks']} failed"
        )
        show_detail(None)

    def draw() -> None:
        canvas.delete("all")
        state["nodes"] = {}
        graph = state["graph"]
        positions: Dict[str, Any] = {}
        column = row = 0
        for node in graph["nodes"]:
            x = 16 + column * _COLUMN_WIDTH
            y = 16 + row * _ROW_HEIGHT
            colour = _NODE_COLOURS.get(
                (node["kind"], node.get("status")), _NODE_COLOURS[(node["kind"], None)]
            )
            width = 150 if node["kind"] == "agent" else 176
            height = 54
            shape = "oval" if node["kind"] == "agent" else "rect"
            item_id = canvas.create_polygon(
                *([x, y, x + width, y, x + width, y + height, x, y + height]
                  if shape == "rect" else
                  [x + width // 2, y, x + width, y + height // 2,
                   x + width // 2, y + height, x, y + height // 2]),
                fill=colour,
                outline=dashboard_report.PINK_THEME["border"],
                width=2,
                tags=("node", node["id"]),
            )
            label = f"{node['label']}\n{node.get('status') or 'unknown'}"
            canvas.create_text(
                x + width // 2,
                y + height // 2,
                text=label,
                width=width - 8,
                fill=_readable_on(colour),
                font=("Helvetica Neue", 9),
            )
            positions[node["id"]] = (x + width // 2, y + height // 2, width, height)
            state["nodes"][node["id"]] = node
            canvas.tag_bind(node["id"], "<Button-1>", lambda _e, n=node: show_detail(n))
            canvas.tag_bind(node["id"], "<Double-1>", lambda _e, n=node: show_detail(n))
            row += 1
            if row >= _COLUMNS:
                row = 0
                column += 1

        for edge in graph["edges"]:
            source = positions.get(edge["source"])
            target = positions.get(edge["target"])
            if not source or not target:
                continue
            canvas.create_line(
                source[0], source[1] + source[3] // 2,
                target[0], target[1] + target[3] // 2,
                fill=dashboard_report.PINK_THEME["accent"],
                dash=(3, 2),
                arrow="last",
                tags=("edge",),
            )
            canvas.create_text(
                (source[0] + target[0]) // 2,
                (source[1] + target[1]) // 2,
                text=edge["relation"],
                font=("Helvetica Neue", 8),
                fill=dashboard_report.PINK_THEME["accent_alt"],
            )
        canvas.configure(scrollregion=(0, 0, 2000, 16 + graph and (len(graph["nodes"]) // _COLUMNS + 2) * _ROW_HEIGHT))

    def show_detail(node: Optional[Dict[str, Any]]) -> None:
        import json

        state["selected"] = node
        detail.configure(state=tk.NORMAL)
        detail.delete("1.0", tk.END)
        if node is None:
            query = state["graph"]["nodes"]
            detail.insert(
                tk.END,
                f"Click a node to see it. {len(query)} node(s) drawn; "
                "edges appear only where a recorded event or subtask field "
                "states the relationship.\n\n"
                + "\n".join(
                    f"· {node['kind']} {node['label']} — {node.get('status') or 'unknown'}"
                    for node in query[:14]
                ),
            )
        else:
            detail.insert(tk.END, json.dumps(node, indent=2, default=str, sort_keys=True))
        detail.configure(state=tk.DISABLED)

    combo.bind("<<ComboboxSelected>>", lambda _e: reload())
    reload()
    return {"reload": reload, "summary": summary, "state": state}


__all__ = ["build_flow_tab"]
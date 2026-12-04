"""The Live Agent Observer popup window.

A separate, lightweight, strictly read-only floating window that follows the
current run. It shows every agent in the run (including dynamically delegated
ones), each agent's status, a plain-English description of what it is doing now,
its assigned task and its progress, plus rename-for-display and a detail view.

It closes only when the operator closes it. It reuses the orchestrator's event
store through :class:`~orchestrator.replay.ReplayService` and holds no state of
its own.
"""

from __future__ import annotations

import atexit
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any, Dict, Optional

from . import dashboard_report
from . import observer as observer_logic
from .replay import DEFAULT_PAGE_SIZE, ReplayService

#: Window geometry, small enough to keep out of the way.
GEOMETRY = "640x520"
#: Poll interval; one small read per tick, never a blocking sleep.
REFRESH_MS = 1500


def run_observer(
    db_path: str,
    run_id: str = "latest",
    *,
    workspace: Optional[str] = None,
    state_dir: Optional[str] = None,
    refresh_ms: int = REFRESH_MS,
    auto_close: bool = False,
) -> int:
    """Open the popup and stay in the event loop until the operator closes it.

    ``auto_close`` retires the window on its own when the run it watches ends
    or its data disappears; only the automatic popup asks for that.
    """

    try:
        root = tk.Tk()
    except tk.TclError as exc:  # pragma: no cover - platform dependent
        print(f"error: unable to open a window: {exc}", file=sys.stderr)
        return 2

    from .dashboard_ui import apply_pink_theme

    apply_pink_theme(root)
    handles = build_observer(
        root,
        db_path,
        run_id,
        workspace=workspace,
        state_dir=state_dir,
        refresh_ms=refresh_ms,
        auto_close=auto_close,
    )
    root.protocol("WM_DELETE_WINDOW", handles["close"])
    root.deiconify()
    root.lift()
    root.mainloop()
    handles["close"]()
    return 0


def build_observer(
    root: Any,
    db_path: str,
    run_id: str = "latest",
    *,
    workspace: Optional[str] = None,
    state_dir: Optional[str] = None,
    refresh_ms: int = REFRESH_MS,
    auto_close: bool = False,
) -> Dict[str, Any]:
    """Build the popup inside *root*; returns the handles a test may drive."""

    root.title("Live Agent Observer — read-only")
    root.geometry(GEOMETRY)
    root.minsize(520, 400)

    pid_file = observer_logic.pid_path(state_dir)
    claimed = observer_logic.claim(pid_file)
    if claimed and pid_file is not None:
        # Safety net: window-close, interpreter exit or an external signal all
        # release the single-instance lock, so no stale file can block reopening.
        atexit.register(observer_logic.release, pid_file)
    naming = observer_logic.AgentNaming(observer_logic.names_path(state_dir))
    state: Dict[str, Any] = {
        "db_path": db_path,
        "run_id": run_id,
        "workspace": workspace,
        "state_dir": state_dir,
        "events": [],
        "rows": [],
        "subtasks": [],
        "run": None,
        "run_state": None,
        "claimed": claimed,
        "after_id": None,
        "closed": False,
        "tracker": observer_logic.AutoCloseTracker() if auto_close else None,
    }

    # ------------------------------------------------------------------ header
    from .dashboard_ui import brand_header

    status_var = tk.StringVar(value="starting…")
    brand_header(
        root,
        "Live Agent Observer",
        "read-only · follows the current run · closes when you close it",
        status_var=status_var,
    )

    body = ttk.Frame(root)
    body.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

    columns = ("agent", "status", "doing", "task", "progress", "moment")
    tree = ttk.Treeview(body, columns=columns, show="headings", height=12)
    for column, label, width in (
        ("agent", "agent", 150),
        ("status", "status", 92),
        ("doing", "what it's doing now", 300),
        ("task", "task", 70),
        ("progress", "progress", 90),
        ("moment", "last event", 110),
    ):
        tree.heading(column, text=label)
        tree.column(column, width=width, stretch=column == "doing")
    scroll = ttk.Scrollbar(body, orient=tk.VERTICAL, command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    scroll.pack(side=tk.RIGHT, fill=tk.Y)

    footer = ttk.Frame(root, padding=(6, 0, 6, 6))
    footer.pack(fill=tk.X)
    ttk.Label(footer, text="Friendly name:").pack(side=tk.LEFT)
    rename_var = tk.StringVar()
    ttk.Entry(footer, textvariable=rename_var, width=22).pack(side=tk.LEFT, padx=4)
    ttk.Button(footer, text="Rename", command=lambda: rename_selected()).pack(side=tk.LEFT)
    ttk.Button(
        footer, text="Details", command=lambda: show_detail()
    ).pack(side=tk.LEFT, padx=6)
    ttk.Label(
        footer,
        text="display names only — identity, model and provider are unchanged",
        style="Muted.TLabel",
    ).pack(side=tk.LEFT, padx=10)

    theme = dashboard_report.PINK_THEME
    tree.tag_configure(observer_logic.STATUS_WORKING, foreground=theme["working"])
    tree.tag_configure(observer_logic.STATUS_PLANNING, foreground=theme["planning"])
    tree.tag_configure(observer_logic.STATUS_REVIEWING, foreground=theme["reviewing"])
    tree.tag_configure(observer_logic.STATUS_WAITING, foreground=theme["waiting"])
    tree.tag_configure(observer_logic.STATUS_COMPLETED, foreground=theme["completed"])
    tree.tag_configure(observer_logic.STATUS_FAILED, foreground=theme["failed"])
    tree.tag_configure(observer_logic.STATUS_IDLE, foreground=theme["idle"])

    detail_window: Dict[str, Any] = {"window": None}

    # -------------------------------------------------------------- behaviours
    def tick() -> None:
        if state["closed"]:
            return
        db_exists = Path(state["db_path"]).is_file()
        if db_exists:
            try:
                reload()
            except Exception as exc:  # noqa: BLE001 - the popup must never die
                status_var.set(f"observer paused: {type(exc).__name__}: {exc}")
        else:
            # The run's workspace may be a temporary directory that was cleaned
            # up; the data really is gone, so say so instead of blaming a bug.
            status_var.set(f"waiting for the state database at {state['db_path']}…")
        tracker = state.get("tracker")
        if tracker is not None:
            reason = tracker.observe(db_exists=db_exists, run_state=state.get("run_state"))
            if reason:
                status_var.set(
                    f"{state.get('run_id') or 'run'} · closing: {reason}"
                )
                close()
                return
        state["after_id"] = root.after(refresh_ms, tick)

    def reload() -> None:
        with ReplayService(state["db_path"]) as service:
            run = service.resolve_run(state["run_id"] or "latest")
            if run is None:
                status_var.set(f"no run matches '{state['run_id']}'")
                return
            state["run_id"] = run["run_id"]
            record = service.run(run["run_id"]) or {}
            # The run's own recorded state is authoritative: events are for
            # display, and "COMPLETED" from a stored row is what decides.
            state["run_state"] = record.get("state") or run.get("state")
            events = service.events(
                run["run_id"], limit=DEFAULT_PAGE_SIZE, include_payload=False
            )["events"]
            subtasks = [
                {
                    "task_id": task.get("task_id"),
                    "role": task.get("role"),
                    "state": task.get("state"),
                }
                for task in record.get("subtasks", [])
            ]
        state["events"] = events
        state["subtasks"] = subtasks
        state["rows"] = observer_logic.agent_rows(
            events, names=naming.all(), subtasks=subtasks
        )
        render()

    def render() -> None:
        for item in tree.get_children():
            tree.delete(item)
        for row in state["rows"]:
            if row["progress_mode"] == "subtasks":
                progress = f"{row['progress_done']}/{row['progress_total']} tasks"
            else:
                progress = f"{row['progress_total']} steps"
            tree.insert(
                "",
                tk.END,
                iid=row["agent"],
                values=(
                    row["display_name"],
                    row["status"],
                    row["activity"],
                    row["current_task"] or "not reported",
                    progress,
                    row["last_event"].replace("_", " "),
                ),
                tags=(row["status"],),
            )
        summary = observer_logic.run_summary(state["events"])
        status_var.set(
            f"{state['run_id']} · {summary['run_state']} · "
            f"{len(state['rows'])} agent(s) · {summary['events']} event(s)"
        )

    def rename_selected() -> None:
        selection = tree.selection()
        if not selection:
            status_var.set("select an agent to give it a display name")
            return
        agent = selection[0]
        naming.set(agent, rename_var.get())
        rename_var.set("")
        reload()

    def show_detail() -> None:
        selection = tree.selection()
        if not selection:
            status_var.set("select an agent to open its profile")
            return
        agent = selection[0]
        if detail_window["window"] is not None:
            detail_window["window"].lift()
            detail_window["window"].focus_force()
            fill_detail(agent)
            return
        window = tk.Toplevel(root)
        window.title(f"{agent} — activity profile")
        window.geometry("560x420")
        window.configure(background=dashboard_report.PINK_THEME["bg"])
        detail_window["window"] = window
        detail_window["agent"] = agent
        from .dashboard_ui import brand_header, theme_text

        brand_header(
            window,
            f"{agent} — activity profile",
            "recorded events for this agent only",
        )
        header_text = tk.Text(window, height=5, wrap=tk.WORD, state=tk.DISABLED)
        theme_text(header_text, mono=True)
        header_text.pack(fill=tk.X, padx=6, pady=6)
        events_columns = ("when", "event", "task", "status", "what")
        events_tree = ttk.Treeview(window, columns=events_columns, show="headings", height=12)
        for column, label, width in (
            ("when", "when", 150),
            ("event", "event", 170),
            ("task", "task", 60),
            ("status", "status", 90),
            ("what", "in plain English", 300),
        ):
            events_tree.heading(column, text=label)
            events_tree.column(column, width=width, stretch=column == "what")
        events_tree.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))
        detail_window["header"] = header_text
        detail_window["tree"] = events_tree

        def on_close() -> None:
            detail_window["window"] = None
            window.destroy()

        window.protocol("WM_DELETE_WINDOW", on_close)
        fill_detail(agent)

    def fill_detail(agent: str) -> None:
        window = detail_window.get("window")
        if window is None:
            return
        own = [
            event for event in state["events"]
            if (event.get("agent_id") or event.get("role")) == agent
        ]
        row = next((r for r in state["rows"] if r["agent"] == agent), None)
        header_text = detail_window["header"]
        header_text.configure(state=tk.NORMAL)
        header_text.delete("1.0", tk.END)
        header_text.insert(
            tk.END,
            "\n".join(
                [
                    f"Agent: {agent}"
                    + (f"  (shown as “{naming.get(agent)}”)" if naming.get(agent) != agent else ""),
                    f"Status: {(row or {}).get('status', observer_logic.STATUS_UNKNOWN)}",
                    f"Doing now: {(row or {}).get('activity', observer_logic.STATUS_UNKNOWN)}",
                    f"Assigned task: {(row or {}).get('current_task') or 'not reported'}",
                    f"Recorded events: {len(own)}"
                    + (
                        f" · first {own[0].get('ts')} · last {own[-1].get('ts')}"
                        if own
                        else ""
                    ),
                ]
            ),
        )
        header_text.configure(state=tk.DISABLED)
        tree_widget = detail_window["tree"]
        for item in tree_widget.get_children():
            tree_widget.delete(item)
        for event in own[-200:]:
            tree_widget.insert(
                "",
                tk.END,
                values=(
                    event.get("ts"),
                    event.get("event"),
                    event.get("task_id") or "-",
                    event.get("status") or "-",
                    observer_logic.describe_event(event),
                ),
            )

    def close() -> None:
        state["closed"] = True
        if state["after_id"] is not None:
            try:
                root.after_cancel(state["after_id"])
            except Exception:  # pragma: no cover - already fired
                pass
        if state["claimed"]:
            observer_logic.release(pid_file)
        try:
            root.destroy()
        except Exception:  # pragma: no cover - already destroyed
            pass

    tree.bind("<Double-1>", lambda _e: show_detail())

    def initial_load() -> None:
        try:
            reload()
        except Exception as exc:  # noqa: BLE001 - open with a friendly message
            status_var.set(
                f"no run data yet ({type(exc).__name__}: {exc}) — "
                "start a task and this window fills in"
            )

    initial_load()
    state["after_id"] = root.after(refresh_ms, tick)
    return {
        "reload": reload,
        "close": close,
        "tick": tick,
        "tree": tree,
        "status": status_var,
        "state": state,
        "naming": naming,
    }

__all__ = ["build_observer", "run_observer"]
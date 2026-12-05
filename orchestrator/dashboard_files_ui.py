"""The dashboard's File Activity Explorer tab.

Read-only. Every row is labelled with where it came from: ``recorded`` (the run's
own events and subtask handoffs) or ``git`` (a read-only inspection of the
workspace). Clicking a file shows its recorded activity and any available diff.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from . import dashboard_report, file_activity
from .dashboard_ui import theme_text
from .replay import DEFAULT_PAGE_SIZE, ReplayService

_COLUMNS = (
    ("path", "file", 260),
    ("action", "action", 90),
    ("agent", "agent", 150),
    ("task", "task", 62),
    ("when", "when", 150),
    ("status", "outcome", 90),
    ("source", "source", 90),
    ("detail", "detail", 200),
)


def build_files_tab(parent: Any, db_path: str) -> Dict[str, Any]:
    import tkinter as tk
    from tkinter import StringVar, ttk

    state: Dict[str, Any] = {
        "db_path": db_path,
        "rows": [],
        "workspace": None,
    }

    header = ttk.Frame(parent, style="Panel.TFrame", padding=(8, 8, 8, 4))
    header.pack(fill=tk.X, padx=6, pady=(6, 2))
    ttk.Label(header, text="Run:", style="Panel.TLabel").pack(side=tk.LEFT)
    run_var = StringVar(value="latest")
    combo = ttk.Combobox(header, textvariable=run_var, width=44, state="readonly")
    combo.pack(side=tk.LEFT, padx=(4, 8))
    ttk.Label(header, text="Path filter:", style="Panel.TLabel").pack(side=tk.LEFT)
    filter_var = StringVar()
    ttk.Entry(header, textvariable=filter_var, width=18).pack(side=tk.LEFT, padx=4)
    ttk.Button(header, text="Refresh", command=lambda: reload()).pack(side=tk.LEFT)
    summary = StringVar(value="")
    ttk.Label(header, textvariable=summary, style="Title.TLabel").pack(
        side=tk.RIGHT, fill=tk.X, expand=True
    )
    ttk.Label(header, text="recorded vs git, never guessed", style="MutedPanel.TLabel").pack(
        side=tk.RIGHT
    )

    body = ttk.Frame(parent)
    body.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
    columns = tuple(name for name, _label, _width in _COLUMNS)
    tree = ttk.Treeview(body, columns=columns, show="headings", height=12)
    for name, label, width in _COLUMNS:
        tree.heading(name, text=label)
        tree.column(name, width=width, stretch=name in ("path", "detail"))
    scroll = ttk.Scrollbar(body, orient=tk.VERTICAL, command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    scroll.pack(side=tk.RIGHT, fill=tk.Y)

    detail = tk.Text(parent, height=11, wrap=tk.WORD, state=tk.DISABLED)
    theme_text(detail, mono=True)
    detail.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))
    ttk.Label(
        parent,
        text="recorded = the run's own events · git = read-only `git` inspection of "
             "the workspace · nothing else is shown",
        style="Muted.TLabel",
    ).pack(anchor=tk.W, padx=6, pady=(0, 6))

    tree.tag_configure("denied", foreground=dashboard_report.PINK_THEME["failed"])
    tree.tag_configure("git", foreground=dashboard_report.PINK_THEME["model"])
    tree.tag_configure("recorded", foreground=dashboard_report.PINK_THEME["accent_alt"])

    # -------------------------------------------------------------- behaviours
    def reload() -> None:
        try:
            with ReplayService(state["db_path"]) as service:
                run = service.resolve_run(run_var.get() or "latest")
                if run is None:
                    summary.set(f"no matching run for '{run_var.get()}'")
                    return
                run_id = run["run_id"]
                events = service.events(
                    run_id, limit=DEFAULT_PAGE_SIZE, include_payload=False
                )["events"]
                subtasks = (service.run(run_id) or {}).get("subtasks", [])
                runs = [item["run_id"] for item in service.runs(limit=100)["runs"]]
                state["workspace"] = run.get("workspace")
        except Exception as exc:  # noqa: BLE001 - the UI must never crash
            summary.set(f"ERROR: {type(exc).__name__}: {exc}")
            return

        rows = file_activity.from_events(events) + file_activity.from_subtasks(subtasks)
        prefix = filter_var.get().strip()
        if prefix:
            rows = [row for row in rows if prefix in row["path"]]
        state["rows"] = rows
        counters = file_activity.summarise(rows)
        combo.configure(values=runs)
        for item in tree.get_children():
            tree.delete(item)
        for index, row in enumerate(rows):
            tree.insert(
                "",
                tk.END,
                iid=str(index),
                values=(
                    row["path"],
                    row["action"],
                    row["agent"],
                    row.get("task_id") or "-",
                    str(row.get("ts") or "")[:19] or "-",
                    row["status"],
                    row["source"],
                    row.get("reason") or "-",
                ),
                tags=(row["status"], row["source"]),
            )
        actions = ", ".join(
            f"{count} {name}" for name, count in sorted(counters["actions"].items())
        )
        summary.set(
            f"{run_id} · {counters['total']} recorded action(s)"
            f" ({actions or 'none'}) · {counters['denied']} denied"
            f" · {len(counters['paths'])} path(s)"
        )
        show_detail(None)

    def show_detail(_row: Optional[Dict[str, Any]]) -> None:

        selection = tree.selection()
        detail.configure(state=tk.NORMAL)
        detail.delete("1.0", tk.END)
        if not selection:
            paths = sorted({row["path"] for row in state["rows"]})
            commits = (
                file_activity.commits_for_paths(paths, workspace=state["workspace"])
                if paths
                else []
            )
            detail.insert(
                tk.END,
                "Click a file row to see its recorded activity.\n\n"
                "Files touched by this run:\n"
                + ("\n".join(f"  · {path}" for path in paths) or "  (none recorded)")
                + "\n\nGit commit context:\n"
                + (
                    "\n".join(
                        f"  · {commit['short']} {commit['date']} {commit['author']}: "
                        f"{commit['subject']}"
                        for commit in commits
                    )
                    or "  (no commit matched these paths, or no repository)"
                ),
            )
            detail.configure(state=tk.DISABLED)
            return
        index = int(selection[0])
        row = state["rows"][index]
        own = [
            item for item in state["rows"] if item["path"] == row["path"]
        ]
        diff = file_activity.diff_for_path(row["path"], workspace=state["workspace"])
        commits = file_activity.commits_for_paths(
            [row["path"]], workspace=state["workspace"]
        )
        history_lines = [
            f"  · {str(item.get('ts'))[:19]} {item['action']} by {item.get('agent', '')} for task {item.get('task_id') or '-'} — {item['status']}"
            for item in own
        ]
        all_lines: list[str] = [
            f"File: {row['path']}",
            f"Recorded actions: {len(own)}",
            "",
            "History (from the run's events):",
            "",
        ] + history_lines + ["\n", "Git diff:"]
        git_diff: str | None = diff.get("diff") if diff.get("available") else None
        if git_diff is not None:
            all_lines += [git_diff]
        else:
            all_lines += [f"  ({diff.get('reason')})"]
        all_lines += "\n"
        all_lines += "Git commits:"
        _commits_text = (
            "\n".join(
                f"  · {commit['short']} {commit['date']} {commit['author']}: "
                f"{commit['subject']}"
                for commit in commits
            )
            or "  (none recorded for this path)"
        )
        all_lines += [_commits_text]
        detail.insert(tk.END, "\n".join(all_lines))
        if row["source"] == file_activity.GIT:
            detail.insert(tk.END, "\n\nRow source: git")
        detail.configure(state=tk.DISABLED)

    tree.bind("<<TreeviewSelect>>", lambda _e: show_detail(None))
    filter_var.trace_add("write", lambda *_a: parent.after_idle(reload))
    combo.bind("<<ComboboxSelected>>", lambda _e: reload())
    reload()
    return {"reload": reload, "summary": summary, "state": state}


__all__ = ["build_files_tab"]
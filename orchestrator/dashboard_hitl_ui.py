"""The dashboard's "Human in the loop" tab.

It reuses the merged HITL subsystem rather than reimplementing it:
`orchestrator.dashboard_hitl` reads approvals read-only and routes decisions
through `ApprovalService`, so idempotency, self-approval refusal, expiry and the
append-only audit trail all behave exactly as they do in the HITL CLI and API.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import dashboard_hitl
from .dashboard_ui import apply_pink_theme  # re-exported for convenience


def build_hitl_tab(
    parent: Any, db_path: Optional[str], *, hitl_db: Optional[str] = None
) -> Dict[str, Any]:
    """Build the human-in-the-loop tab; returns the handles a test may drive."""

    import tkinter as tk
    from tkinter import ttk

    from . import dashboard_report

    hitl_db = hitl_db or dashboard_hitl.resolve_db_path(db_path)
    state: Dict[str, Any] = {
        "db_path": db_path,
        "hitl_db": hitl_db,
        "pending": [],
        "history": [],
        "selected": None,
        "after_ids": [],
    }

    # ------------------------------------------------------------------ header
    header = ttk.Frame(parent, style="Panel.TFrame", padding=(8, 8, 8, 4))
    header.pack(fill=tk.X, padx=6, pady=(6, 2))
    ttk.Label(header, text="Approver:").pack(side=tk.LEFT)
    actor_var = tk.StringVar(value="alice")
    ttk.Entry(header, textvariable=actor_var, width=14).pack(side=tk.LEFT, padx=(4, 8))
    ttk.Label(header, text="Role:").pack(side=tk.LEFT)
    role_var = tk.StringVar(value="approver")
    ttk.Combobox(
        header, textvariable=role_var, width=10, state="readonly",
        values=("approver", "admin"),
    ).pack(side=tk.LEFT, padx=(4, 10))
    ttk.Button(header, text="Refresh", command=lambda: reload()).pack(side=tk.LEFT)
    summary_var = tk.StringVar(value="loading…")
    ttk.Label(header, textvariable=summary_var, style="Title.TLabel").pack(
        side=tk.RIGHT, fill=tk.X, expand=True
    )
    ttk.Label(
        header,
        text="🙀 a human holds the pen  ^⸝^⸝^",
        style="Cat.TLabel",
    ).pack(side=tk.RIGHT)

    banner = ttk.Frame(parent, style="Panel.TFrame", padding=(8, 0, 8, 6))
    banner.pack(fill=tk.X, padx=6)
    ttk.Label(
        banner,
        text="      /\\_/\\        Human in the loop — the merged approval control plane\n"
             "     ( -.-)        this tab decides; every other tab stays read-only\n"
             "      > ^ <        decisions are idempotent, audited, and never self-approved\n"
             "     /|   |\\       `^⸝^⸝^\n",
        style="Cat.TLabel",
    ).pack(side=tk.LEFT)

    # ------------------------------------------------------------------ body
    body = ttk.Frame(parent)
    body.pack(fill=tk.BOTH, expand=True, padx=6, pady=(2, 4))

    pending_frame = ttk.LabelFrame(body, text="Waiting for a human")
    pending_frame.pack(fill=tk.BOTH, expand=True)
    pending_columns = ("id", "risk", "time", "run", "task", "who", "what", "why")
    pending_tree = ttk.Treeview(
        pending_frame, columns=pending_columns, show="headings", height=8
    )
    for column, label, width in (
        ("id", "approval", 210),
        ("risk", "risk", 70),
        ("time", "expires", 130),
        ("run", "run", 210),
        ("task", "task", 60),
        ("who", "requesting agent", 150),
        ("what", "requested action", 260),
        ("why", "why approval", 320),
    ):
        pending_tree.heading(column, text=label)
        pending_tree.column(column, width=width, stretch=column in ("what", "why"))
    pending_scroll = __import__("tkinter").ttk.Scrollbar(
        pending_frame, orient=tk.VERTICAL, command=pending_tree.yview
    )
    pending_tree.configure(yscrollcommand=pending_scroll.set)
    pending_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    pending_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    detail_frame = ttk.LabelFrame(body, text="Selected approval and its audit trail")
    detail_frame.pack(fill=tk.BOTH, expand=True, pady=(6, 0))
    detail_text = tk.Text(detail_frame, height=9, wrap=tk.WORD, state=tk.DISABLED)
    detail_text.pack(fill=tk.X, padx=4, pady=4)
    audit_columns = ("when", "event", "actor", "detail")
    audit_tree = ttk.Treeview(
        detail_frame, columns=audit_columns, show="headings", height=6
    )
    for column, label, width in (
        ("when", "when", 170),
        ("event", "event", 190),
        ("actor", "actor", 130),
        ("detail", "detail", 420),
    ):
        audit_tree.heading(column, text=label)
        audit_tree.column(column, width=width, stretch=column == "detail")
    audit_tree.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

    history_frame = ttk.LabelFrame(body, text="Decisions taken")
    history_frame.pack(fill=tk.X)
    history_columns = ("id", "status", "decision", "actor", "when", "reason", "run")
    history_tree = ttk.Treeview(
        history_frame, columns=history_columns, show="headings", height=6
    )
    for column, label, width in (
        ("id", "approval", 210),
        ("status", "status", 100),
        ("decision", "decision", 130),
        ("actor", "actor", 110),
        ("when", "decided", 170),
        ("reason", "reason", 300),
        ("run", "run", 210),
    ):
        history_tree.heading(column, text=label)
        history_tree.column(column, width=width, stretch=column == "reason")
    history_scroll = __import__("tkinter").ttk.Scrollbar(
        history_frame, orient=tk.VERTICAL, command=history_tree.yview
    )
    history_tree.configure(yscrollcommand=history_scroll.set)
    history_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    history_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    # ------------------------------------------------------------- decisions
    actions = ttk.Frame(parent, padding=(6, 4))
    actions.pack(fill=tk.X)
    reason_var = tk.StringVar()
    ttk.Label(actions, text="Reason:").pack(side=tk.LEFT)
    ttk.Entry(actions, textvariable=reason_var, width=52).pack(side=tk.LEFT, padx=4)
    for label, kind in (
        ("✓ Approve", "approve"),
        ("✗ Reject", "reject"),
        ("✎ Request changes", "request-changes"),
        ("✖ Cancel", "cancel"),
    ):
        ttk.Button(
            actions,
            text=label,
            command=lambda k=kind: decide(k),
            style="Accent.TButton" if kind == "approve" else "TButton",
        ).pack(side=tk.LEFT, padx=3)
    message_var = tk.StringVar(value="")
    ttk.Label(actions, textvariable=message_var, width=46).pack(side=tk.RIGHT)

    pending_tree.tag_configure("high", foreground="#b0004e")
    pending_tree.tag_configure("medium", foreground="#b26a00")
    pending_tree.tag_configure("low", foreground="#00695c")

    # ------------------------------------------------------------- behaviours
    def set_message(text: str) -> None:
        message_var.set(text)

    def reload() -> None:
        data = dashboard_hitl.snapshot(state["hitl_db"])
        state["pending"] = data["pending"]
        state["history"] = data["history"]
        for tree in (pending_tree, history_tree):
            for item in tree.get_children():
                tree.delete(item)
        for approval in state["pending"]:
            pending_tree.insert(
                "",
                tk.END,
                iid=str(approval["approval_id"]),
                values=(
                    approval["approval_id"],
                    approval.get("risk_level") or "-",
                    dashboard_hitl.time_left(approval.get("expires_at")),
                    approval.get("run_id") or "-",
                    approval.get("task_id") or "-",
                    approval.get("requesting_agent") or "-",
                    approval.get("approval_type") or "-",
                    dashboard_hitl.escalation_reason(approval),
                ),
                tags=(str(approval.get("risk_level") or "low").lower(),),
            )
        for approval in state["history"]:
            decision = approval.get("decision") or {}
            history_tree.insert(
                "",
                tk.END,
                values=(
                    approval["approval_id"],
                    approval.get("status"),
                    decision.get("kind") or "-",
                    decision.get("actor") or "-",
                    decision.get("decided_at") or "-",
                    decision.get("reason") or "-",
                    approval.get("run_id") or "-",
                ),
            )
        counters = dashboard_hitl.summarise(state["pending"], state["history"])
        if data.get("error"):
            summary_var.set(f"{counters['pending']} waiting · {data['error']}")
        else:
            risks = " ".join(f"{k}={v}" for k, v in sorted(counters["by_risk"].items()))
            summary_var.set(
                f"{counters['pending']} waiting · {counters['history']} decided"
                + (f" · {risks}" if risks else "")
            )
        if state["selected"] is None:
            fill_detail(None)

    def fill_detail(approval: Optional[Dict[str, Any]]) -> None:
        state["selected"] = approval
        for item in audit_tree.get_children():
            audit_tree.delete(item)
        detail_text.configure(state=tk.NORMAL)
        detail_text.delete("1.0", tk.END)
        if approval is None:
            detail_text.insert(tk.END, "Select a waiting approval to see why it was raised.")
        else:
            detail_text.insert(
                tk.END,
                json_dump(
                    {
                        "approval_id": approval.get("approval_id"),
                        "requested_by": approval.get("requesting_agent"),
                        "run": approval.get("run_id"),
                        "task": approval.get("task_id"),
                        "action": approval.get("approval_type"),
                        "risk": approval.get("risk_level"),
                        "why": dashboard_hitl.escalation_reason(approval),
                        "expires_at": approval.get("expires_at"),
                        "time_left": dashboard_hitl.time_left(approval.get("expires_at")),
                        "context": approval.get("context"),
                    }
                ),
            )
            for entry in dashboard_hitl.audit_trail(
                state["hitl_db"], str(approval["approval_id"])
            ):
                detail = entry.get("message") or ""
                extra = {
                    key: value
                    for key, value in entry.items()
                    if key not in ("ts", "message", "event", "actor", "approval_id")
                }
                if extra:
                    detail = f"{detail}  {json_dump(extra)}" if detail else json_dump(extra)
                audit_tree.insert(
                    "",
                    tk.END,
                    values=(
                        entry.get("ts") or "-",
                        entry.get("event") or "-",
                        entry.get("actor") or "-",
                        str(detail)[:400],
                    ),
                )
        detail_text.configure(state=tk.DISABLED)

    def on_pending_select(_event: Any = None) -> None:
        selection = pending_tree.selection()
        if not selection:
            return
        approval_id = selection[0]
        for approval in state["pending"]:
            if str(approval["approval_id"]) == approval_id:
                fill_detail(approval)
                return

    def decide(kind: str) -> None:
        approval = state.get("selected")
        if approval is None:
            selection = pending_tree.selection()
            if not selection:
                set_message("select a waiting approval first")
                return
            for candidate in state["pending"]:
                if str(candidate["approval_id"]) == selection[0]:
                    approval = candidate
                    break
        if approval is None:
            set_message("select a waiting approval first")
            return
        actor = actor_var.get().strip() or "operator"
        ok, message = dashboard_hitl.decide(
            state["hitl_db"],
            str(approval["approval_id"]),
            kind,
            actor=actor,
            role=role_var.get().strip() or "approver",
            reason=reason_var.get().strip(),
        )
        set_message(message[:120])
        reload()
        if ok:
            reason_var.set("")

    def json_dump(payload: Any) -> str:
        import json

        try:
            return json.dumps(payload, indent=2, default=str, sort_keys=True)
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return str(payload)

    pending_tree.bind("<<TreeviewSelect>>", on_pending_select)
    actor_var.trace_add("write", lambda *_a: parent.after_idle(reload))
    reload()
    return {
        "reload": reload,
        "decide": decide,
        "pending_tree": pending_tree,
        "history_tree": history_tree,
        "summary": summary_var,
        "message": message_var,
        "hitl_db": state["hitl_db"],
    }


__all__ = ["apply_pink_theme", "build_hitl_tab"]
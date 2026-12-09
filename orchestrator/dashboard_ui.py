"""The dashboard's "Replay / Timeline" tab, as an execution debugger.

All database access goes through :class:`orchestrator.replay.ReplayService`,
which opens SQLite in ``mode=ro``. The tab therefore cannot mutate orchestrator
state, re-execute a tool or call a model, and neither can its export button.

What this tab adds over the CLI and the HTTP API:

* a per-agent, moment-by-moment tree (what each agent did, and when);
* execution playback: play/pause/stop, previous/next, 0.25x-4x speed, progress,
  progressive highlighting and live reconstructed agent/task state;
* timeline search across event name, category, agent, task, status, message and
  payload, with match counts and next/previous navigation;
* jump-to-event by sequence number or event id, synchronising the timeline,
  the detail panel, playback and the reconstructed state;
* navigation (first / prev / next / last, next failure, next checkpoint);
* one-click export of the same run as JSON or Markdown, so the report can be
  handed to another AI agent.

All playback/search/jump/reconstruction logic lives in
:mod:`orchestrator.dashboard_debugger`; this module only renders it, and drives
it with cancellable ``after`` callbacks so the UI never blocks.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, cast

from . import dashboard_debugger, dashboard_report
from .eventtypes import CATEGORIES
from .replay import DEFAULT_PAGE_SIZE, DETAIL_LEVELS, ReplayService

_TAG_COLOURS = {
    "failed": dashboard_report.PINK_THEME["failed"],
    "denied": dashboard_report.PINK_THEME["denied"],
    "error": dashboard_report.PINK_THEME["error"],
    "blocked": dashboard_report.PINK_THEME["blocked"],
    "warning": dashboard_report.PINK_THEME["warning"],
    "cancelled": dashboard_report.PINK_THEME["cancelled"],
    "started": dashboard_report.PINK_THEME["started"],
    "completed": dashboard_report.PINK_THEME["completed"],
    "lifecycle": dashboard_report.PINK_THEME["lifecycle"],
    "model": dashboard_report.PINK_THEME["model"],
    "tool": dashboard_report.PINK_THEME["tool"],
    "governance": dashboard_report.PINK_THEME["governance"],
}

_FAILURE_STATUSES = ("failed", "denied", "error", "blocked")
_FAILED_STATES = ("FAILED", "BLOCKED", "REJECTED", "COMPLETED_WITH_FAILURES")

#: How often the playback controller is advanced, in milliseconds.
_TICK_MS = 80


def _short_time(value: Any) -> str:
    """Keep the clock time readable in a narrow tree column."""

    text = str(value or "")
    if len(text) >= 19:
        return text[11:19]
    return text or "-"


def _format_ms(value: Any) -> str:
    if value is None or value == "":
        return "-"
    try:
        return f"{int(value)}ms"
    except (TypeError, ValueError):
        return str(value)


def _tags(event: Dict[str, Any]) -> Sequence[str]:
    tags: List[str] = []
    for key in ("status", "category"):
        value = event.get(key)
        if value in _TAG_COLOURS and value not in tags:
            tags.append(value)
    return tags


def apply_pink_theme(root: Any) -> None:
    """Apply the rose-noir theme to a Tk root/notebook.

    Safe to call more than once: style names are registered once and only
    recoloured afterwards. Every colour comes from ``PINK_THEME`` so the
    dashboard, the observer popup and the exported report stay in sync.
    """

    from tkinter import ttk

    theme = dashboard_report.PINK_THEME
    root.configure(background=theme["bg"])
    # The combobox popdown is a classic listbox, outside the ttk style system.
    root.option_add("*TCombobox*Listbox.background", theme["field"])
    root.option_add("*TCombobox*Listbox.foreground", theme["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", theme["accent_soft"])
    root.option_add("*TCombobox*Listbox.selectForeground", theme["text"])
    root.option_add("*Menu.background", theme["panel"])
    root.option_add("*Menu.foreground", theme["text"])
    root.option_add("*Menu.activeBackground", theme["accent_soft"])
    root.option_add("*Menu.activeForeground", theme["text"])
    style = ttk.Style(root)
    with contextlib.suppress(Exception):  # pragma: no cover - platform dependent
        style.theme_use("clam")
    style.configure(
        ".",
        background=theme["bg"],
        foreground=theme["text"],
        fieldBackground=theme["field"],
        insertcolor=theme["text"],
        bordercolor=theme["border"],
        lightcolor=theme["panel_alt"],
        darkcolor=theme["panel"],
        selectbackground=theme["accent_soft"],
        selectforeground=theme["text"],
    )
    style.configure("TFrame", background=theme["bg"])
    style.configure("Panel.TFrame", background=theme["panel"])
    style.configure("TLabel", background=theme["bg"], foreground=theme["text"])
    style.configure(
        "Title.TLabel",
        background=theme["panel"],
        foreground=theme["accent_alt"],
        font=("Helvetica Neue", 11, "bold"),
    )
    style.configure(
        "Brand.TLabel",
        background=theme["panel"],
        foreground=theme["text"],
        font=("Helvetica Neue", 15, "bold"),
    )
    style.configure(
        "BrandSub.TLabel",
        background=theme["panel"],
        foreground=theme["muted"],
        font=("Helvetica Neue", 10),
    )
    style.configure(
        "Status.TLabel",
        background=theme["panel"],
        foreground=theme["accent_alt"],
        font=("Menlo", 10),
    )
    style.configure(
        "Cat.TLabel",
        background=theme["panel"],
        foreground=theme["muted"],
        font=("Helvetica Neue", 10),
    )
    style.configure(
        "Muted.TLabel",
        background=theme["bg"],
        foreground=theme["muted"],
        font=("Helvetica Neue", 10),
    )
    style.configure(
        "MutedPanel.TLabel",
        background=theme["panel"],
        foreground=theme["muted"],
        font=("Helvetica Neue", 10),
    )
    style.configure(
        "Panel.TLabel",
        background=theme["panel"],
        foreground=theme["text"],
    )
    style.configure(
        "Panel.TCheckbutton",
        background=theme["panel"],
        foreground=theme["text"],
        indicatorcolor=theme["field"],
        indicatorbackground=theme["field"],
    )
    style.map(
        "Panel.TCheckbutton",
        background=[("active", theme["panel"])],
        indicatorcolor=[("selected", theme["accent"])],
    )
    style.configure(
        "Eyebrow.TLabel",
        background=theme["bg"],
        foreground=theme["accent"],
        font=("Helvetica Neue", 10, "bold"),
    )
    style.configure(
        "TButton",
        background=theme["accent_soft"],
        foreground=theme["accent_alt"],
        padding=(10, 4),
        relief="flat",
        borderwidth=0,
    )
    style.map(
        "TButton",
        background=[("active", theme["accent"]), ("pressed", theme["accent_alt"])],
        foreground=[("active", theme["on_accent"]), ("pressed", theme["on_accent"])],
    )
    style.configure(
        "Accent.TButton",
        background=theme["accent"],
        foreground=theme["on_accent"],
        font=("Helvetica Neue", 10, "bold"),
        padding=(12, 5),
        relief="flat",
        borderwidth=0,
    )
    style.map(
        "Accent.TButton",
        background=[("active", theme["accent_alt"]), ("pressed", theme["accent_alt"])],
        foreground=[("active", theme["on_accent"]), ("pressed", theme["on_accent"])],
    )
    style.configure(
        "TCheckbutton",
        background=theme["bg"],
        foreground=theme["text"],
        indicatorcolor=theme["field"],
        indicatorbackground=theme["field"],
    )
    style.map(
        "TCheckbutton",
        background=[("active", theme["bg"])],
        indicatorcolor=[("selected", theme["accent"])],
    )
    style.configure(
        "TRadiobutton",
        background=theme["bg"],
        foreground=theme["text"],
        indicatorcolor=theme["field"],
    )
    style.map("TRadiobutton", indicatorcolor=[("selected", theme["accent"])])
    style.configure(
        "TEntry",
        fieldbackground=theme["field"],
        foreground=theme["text"],
        insertcolor=theme["accent"],
        bordercolor=theme["border"],
        padding=(6, 3),
    )
    style.map(
        "TEntry",
        fieldbackground=[("focus", theme["panel_alt"])],
        bordercolor=[("focus", theme["accent"])],
    )
    style.configure(
        "TCombobox",
        fieldbackground=theme["field"],
        background=theme["accent_soft"],
        foreground=theme["text"],
        arrowcolor=theme["accent_alt"],
        bordercolor=theme["border"],
        padding=(6, 3),
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", theme["field"])],
        foreground=[("readonly", theme["text"])],
        selectbackground=[("readonly", theme["accent_soft"])],
        selectforeground=[("readonly", theme["text"])],
        bordercolor=[("focus", theme["accent"])],
    )
    style.configure(
        "Treeview",
        background=theme["field"],
        foreground=theme["text"],
        rowheight=24,
        fieldbackground=theme["field"],
        bordercolor=theme["border"],
        borderwidth=0,
    )
    style.map(
        "Treeview",
        background=[("selected", theme["accent_soft"])],
        foreground=[("selected", theme["text"])],
    )
    style.configure(
        "Treeview.Heading",
        background=theme["panel_alt"],
        foreground=theme["accent_alt"],
        font=("Helvetica Neue", 10, "bold"),
        relief="flat",
        borderwidth=0,
        padding=(6, 4),
    )
    style.map(
        "Treeview.Heading",
        background=[("active", theme["accent_soft"])],
        foreground=[("active", theme["text"])],
    )
    style.configure("TPanedwindow", background=theme["bg"], sashwidth=6)
    style.configure("TNotebook", background=theme["bg"], borderwidth=0, tabmargins=(8, 6, 8, 0))
    style.configure(
        "TNotebook.Tab",
        background=theme["bg"],
        foreground=theme["muted"],
        padding=(16, 8),
        borderwidth=0,
        font=("Helvetica Neue", 11),
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", theme["panel"])],
        foreground=[("selected", theme["accent"]), ("active", theme["text"])],
        expand=[("selected", (0, 0, 0, 0))],
    )
    style.configure(
        "TLabelframe",
        background=theme["bg"],
        bordercolor=theme["border"],
        borderwidth=1,
        relief="solid",
    )
    style.configure(
        "TLabelframe.Label",
        background=theme["bg"],
        foreground=theme["accent_alt"],
        font=("Helvetica Neue", 10, "bold"),
    )
    style.configure(
        "TScrollbar",
        background=theme["panel_alt"],
        troughcolor=theme["bg"],
        arrowcolor=theme["accent_alt"],
        bordercolor=theme["bg"],
        borderwidth=0,
    )
    style.map("TScrollbar", background=[("active", theme["accent_soft"])])
    style.configure("TSeparator", background=theme["border"])
    style.configure(
        "TSpinbox",
        fieldbackground=theme["field"],
        foreground=theme["text"],
        arrowcolor=theme["accent_alt"],
        bordercolor=theme["border"],
    )
    style.configure(
        "TMenubutton",
        background=theme["accent_soft"],
        foreground=theme["accent_alt"],
        padding=(10, 4),
    )


def theme_text(widget: Any, *, mono: bool = False, background: str = "field") -> Any:
    """Colour a classic ``tk.Text`` so it matches the ttk widgets around it."""

    theme = dashboard_report.PINK_THEME
    widget.configure(
        background=theme[background],
        foreground=theme["text"],
        insertbackground=theme["accent"],
        selectbackground=theme["accent_soft"],
        selectforeground=theme["text"],
        highlightthickness=1,
        highlightbackground=theme["border"],
        highlightcolor=theme["accent"],
        relief="flat",
        padx=8,
        pady=6,
    )
    if mono:
        widget.configure(font=("Menlo", 10))
    return widget


def cat_mark(parent: Any, size: int = 24, *, background: str = "panel") -> Any:
    """A small vector cat head.

    Drawn as lines and shapes, never as text, so it carries the cat identity
    without putting an emoticon in the middle of the interface.
    """

    import tkinter as tk

    theme = dashboard_report.PINK_THEME
    canvas = tk.Canvas(
        parent,
        width=size,
        height=size,
        highlightthickness=0,
        background=theme[background],
    )
    s = float(size)
    line = max(1.0, s / 16.0)
    accent = theme["accent"]
    light = theme["accent_alt"]
    # ears
    canvas.create_polygon(
        3, s * 0.40, 5, 1, 10, s * 0.30, fill="", outline=accent, width=line
    )
    canvas.create_polygon(
        s - 3, s * 0.40, s - 5, 1, s - 10, s * 0.30, fill="", outline=accent, width=line
    )
    # head
    canvas.create_oval(2, s * 0.30, s - 2, s - 1, outline=accent, width=line)
    # eyes
    canvas.create_oval(
        s * 0.30, s * 0.52, s * 0.40, s * 0.62, fill=light, outline=""
    )
    canvas.create_oval(
        s * 0.60, s * 0.52, s * 0.70, s * 0.62, fill=light, outline=""
    )
    # nose
    canvas.create_polygon(
        s * 0.46, s * 0.70, s * 0.54, s * 0.70, s * 0.50, s * 0.76,
        fill=light, outline="",
    )
    return canvas


def brand_header(
    parent: Any,
    title: str,
    subtitle: str = "",
    *,
    status_var: Any = None,
    right_text: str = "",
    padding: tuple = (12, 8, 12, 8),
) -> Any:
    """A compact identity bar: cat mark, wordmark, subtitle, optional status."""

    import tkinter as tk
    from tkinter import ttk

    theme = dashboard_report.PINK_THEME
    bar = ttk.Frame(parent, style="Panel.TFrame", padding=padding)
    bar.pack(fill=tk.X)
    mark = cat_mark(bar, 26)
    mark.pack(side=tk.LEFT, padx=(0, 10))
    words = ttk.Frame(bar, style="Panel.TFrame")
    words.pack(side=tk.LEFT)
    ttk.Label(words, text=title, style="Brand.TLabel").pack(anchor=tk.W)
    if subtitle:
        ttk.Label(words, text=subtitle, style="BrandSub.TLabel").pack(anchor=tk.W)
    if status_var is not None:
        ttk.Label(bar, textvariable=status_var, style="Status.TLabel").pack(side=tk.RIGHT)
    elif right_text:
        ttk.Label(bar, text=right_text, style="Status.TLabel").pack(side=tk.RIGHT)
    tk.Frame(parent, height=1, background=theme["accent"]).pack(fill=tk.X)
    return bar


def build_replay_tab(parent: Any, db_path: str) -> Dict[str, Any]:
    """Build the read-only replay tab inside *parent*; returns widget handles."""

    import tkinter as tk
    from tkinter import ttk

    state: Dict[str, Any] = {
        "db_path": db_path,
        "events": [],
        "checkpoints": [],
        "activity": [],
        "run": None,
        "stats": {},
        "matches": [],
        "match_position": -1,
        "after_ids": [],
        "playback": dashboard_debugger.PlaybackController(),
        "last_tick": 0.0,
    }

    # ------------------------------------------------------------- toolbar row
    header = ttk.Frame(parent, style="Panel.TFrame", padding=(8, 8, 8, 4))
    header.pack(fill=tk.X, padx=6, pady=(6, 2))
    ttk.Label(header, text="Run:", style="Panel.TLabel").pack(side=tk.LEFT)
    run_combo = ttk.Combobox(header, width=42, state="readonly")
    run_combo.pack(side=tk.LEFT, padx=(4, 10))

    ttk.Label(header, text="Agent:", style="Panel.TLabel").pack(side=tk.LEFT)
    agent_var = tk.StringVar()
    ttk.Entry(header, textvariable=agent_var, width=16).pack(side=tk.LEFT, padx=(4, 10))

    ttk.Label(header, text="Category:", style="Panel.TLabel").pack(side=tk.LEFT)
    category_var = tk.StringVar(value="all")
    ttk.Combobox(
        header,
        textvariable=category_var,
        width=12,
        state="readonly",
        values=("all",) + tuple(CATEGORIES),
    ).pack(side=tk.LEFT, padx=(4, 10))

    errors_only = tk.BooleanVar(value=False)
    include_payloads = tk.BooleanVar(value=False)
    ttk.Checkbutton(
        header, text="errors only", variable=errors_only, style="Panel.TCheckbutton"
    ).pack(side=tk.LEFT)
    ttk.Checkbutton(
        header, text="payloads", variable=include_payloads, style="Panel.TCheckbutton"
    ).pack(side=tk.LEFT, padx=(8, 0))

    ttk.Label(header, text="Detail:", style="Panel.TLabel").pack(side=tk.LEFT, padx=(10, 2))
    detail_var = tk.StringVar(value="redacted")
    ttk.Combobox(
        header,
        textvariable=detail_var,
        width=11,
        state="readonly",
        values=tuple(DETAIL_LEVELS),
    ).pack(side=tk.LEFT)

    ttk.Button(header, text="Refresh", command=lambda: refresh()).pack(side=tk.LEFT, padx=(12, 0))
    ttk.Label(
        header,
        text="read-only · exported reports match this view",
        style="MutedPanel.TLabel",
    ).pack(side=tk.RIGHT, fill=tk.X, expand=True)
    ttk.Button(
        header, text="Export report…", command=lambda: export_report(), style="Accent.TButton"
    ).pack(side=tk.RIGHT, padx=(8, 0))

    # ---------------------------------------------------------- replay eyebrow
    ttk.Label(
        parent,
        text="Replay / Timeline — execution debugger",
        style="Eyebrow.TLabel",
    ).pack(anchor=tk.W, padx=10, pady=(2, 4))

    # ------------------------------------------- execution playback controls
    playback_bar = ttk.Frame(parent, padding=(6, 0, 6, 4))
    playback_bar.pack(fill=tk.X)
    play_button = ttk.Button(playback_bar, text="▶ Play", width=9)
    play_button.pack(side=tk.LEFT, padx=(0, 4))
    ttk.Button(playback_bar, text="⏹ Stop", width=8, command=lambda: stop_playback()).pack(
        side=tk.LEFT, padx=4
    )
    ttk.Button(playback_bar, text="◀ Prev", width=8, command=lambda: step(-1)).pack(
        side=tk.LEFT, padx=4
    )
    ttk.Button(playback_bar, text="Next ▶", width=8, command=lambda: step(1)).pack(
        side=tk.LEFT, padx=4
    )
    speed_var = tk.StringVar(value="1x")
    ttk.Combobox(
        playback_bar,
        textvariable=speed_var,
        width=5,
        state="readonly",
        values=tuple(f"{speed:g}x" for speed in dashboard_debugger.PLAYBACK_SPEEDS),
    ).pack(side=tk.LEFT, padx=(8, 4))
    playback_progress = tk.StringVar(value="0 / 0")
    ttk.Label(playback_bar, textvariable=playback_progress, style="Title.TLabel").pack(
        side=tk.LEFT, padx=6
    )
    playback_state = tk.StringVar(value="idle")
    ttk.Label(playback_bar, textvariable=playback_state).pack(side=tk.LEFT)

    # ------------------------------------------------------ timeline search
    search_var = tk.StringVar()
    ttk.Label(playback_bar, text="Search:").pack(side=tk.LEFT, padx=(16, 2))
    ttk.Entry(playback_bar, textvariable=search_var, width=22).pack(side=tk.LEFT)
    search_count = tk.StringVar(value="")
    ttk.Label(playback_bar, textvariable=search_count, width=9).pack(side=tk.LEFT, padx=4)
    ttk.Button(
        playback_bar, text="↑", width=3, command=lambda: cycle_match(-1)
    ).pack(side=tk.LEFT)
    ttk.Button(
        playback_bar, text="↓", width=3, command=lambda: cycle_match(1)
    ).pack(side=tk.LEFT, padx=(2, 4))
    ttk.Button(playback_bar, text="Clear", command=lambda: clear_search()).pack(side=tk.LEFT)

    # ------------------------------------------------------- jump-to-event
    jump_var = tk.StringVar()
    ttk.Label(playback_bar, text="Jump:").pack(side=tk.LEFT, padx=(16, 2))
    ttk.Entry(playback_bar, textvariable=jump_var, width=16).pack(side=tk.LEFT)
    ttk.Button(
        playback_bar,
        text="Go",
        command=lambda: jump_to_event(),
        style="Accent.TButton",
    ).pack(side=tk.LEFT, padx=4)
    error_var = tk.StringVar(value="")
    ttk.Label(playback_bar, textvariable=error_var, width=34).pack(side=tk.LEFT, padx=4)

    # ----------------------------------------------------------------- body
    body = ttk.PanedWindow(parent, orient=tk.VERTICAL)
    body.pack(fill=tk.BOTH, expand=True, padx=6, pady=(2, 4))

    top = ttk.PanedWindow(body, orient=tk.HORIZONTAL)
    events_frame = ttk.LabelFrame(top, text="Timeline")
    detail_frame = ttk.LabelFrame(top, text="Event detail and checkpoints")
    top.add(events_frame, weight=4)
    top.add(detail_frame, weight=2)
    body.add(top, weight=3)

    events_columns = (
        "seq", "time", "category", "event", "agent", "task", "status", "ms", "message",
    )
    events_tree = ttk.Treeview(events_frame, columns=events_columns, show="headings", height=16)
    for column, label, width, anchor in (
        ("seq", "#", 42, "e"),
        ("time", "time", 150, "w"),
        ("category", "category", 82, "w"),
        ("event", "event", 190, "w"),
        ("agent", "agent", 130, "w"),
        ("task", "task", 62, "w"),
        ("status", "status", 78, "w"),
        ("ms", "ms", 62, "e"),
        ("message", "what happened", 460, "w"),
    ):
        events_tree.heading(column, text=label)
        events_tree.column(
            column, width=width, anchor=cast("Literal['nw', 'n', 'ne', 'w', 'center', 'e', 'sw', 's', 'se']", anchor), stretch=column == "message"
        )
    events_scroll = ttk.Scrollbar(events_frame, orient=tk.VERTICAL, command=events_tree.yview)
    events_tree.configure(yscrollcommand=events_scroll.set)
    events_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    events_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    detail_text = tk.Text(detail_frame, height=16, wrap=tk.WORD, state=tk.DISABLED)
    theme_text(detail_text, mono=True)
    detail_text.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
    checkpoints_tree = ttk.Treeview(
        detail_frame,
        columns=("seq", "state", "agent", "task", "label"),
        show="headings",
        height=6,
    )
    for column, label, width in (
        ("seq", "#", 42),
        ("state", "state", 96),
        ("agent", "agent", 110),
        ("task", "task", 60),
        ("label", "checkpoint", 260),
    ):
        checkpoints_tree.heading(column, text=label)
        checkpoints_tree.column(column, width=width)
    checkpoints_tree.pack(fill=tk.X, padx=4, pady=(4, 6))

    activity_frame = ttk.LabelFrame(
        body, text="What each agent was doing — moment by moment"
    )
    body.add(activity_frame, weight=2)
    activity_columns = (
        "agent", "count", "window", "now", "moments", "failures", "duration",
    )
    activity_tree = ttk.Treeview(
        activity_frame, columns=activity_columns, show="headings", height=8
    )
    for column, label, width in (
        ("agent", "agent", 150),
        ("count", "moments", 62),
        ("window", "first seen → last seen", 300),
        ("now", "last action", 220),
        ("moments", "by category", 200),
        ("failures", "failures", 62),
        ("duration", "duration", 90),
    ):
        activity_tree.heading(column, text=label)
        activity_tree.column(
            column, width=width, stretch=column in ("window", "now", "moments")
        )
    activity_scroll = ttk.Scrollbar(
        activity_frame, orient=tk.VERTICAL, command=activity_tree.yview
    )
    activity_tree.configure(yscrollcommand=activity_scroll.set)
    activity_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    activity_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    # -------------------------------------- reconstructed state (debugger)
    state_frame = ttk.LabelFrame(
        body, text="Reconstructed state as the run unfolds — who is doing what right now"
    )
    body.add(state_frame, weight=2)
    agents_state_tree = ttk.Treeview(
        state_frame,
        columns=("agent", "state", "current", "calls", "models", "tools", "allowed", "denied", "failures", "last"),
        show="headings",
        height=5,
    )
    for column, label, width in (
        ("agent", "agent", 140),
        ("state", "state", 96),
        ("current", "current task", 90),
        ("calls", "events", 56),
        ("models", "model calls", 78),
        ("tools", "tool calls", 68),
        ("allowed", "allowed", 62),
        ("denied", "denied", 62),
        ("failures", "failures", 62),
        ("last", "last action", 300),
    ):
        agents_state_tree.heading(column, text=label)
        agents_state_tree.column(column, width=width, stretch=column == "last")
    agents_state_tree.pack(fill=tk.X, padx=4, pady=(4, 2))
    tasks_state_tree = ttk.Treeview(
        state_frame,
        columns=("task", "agent", "state", "decision", "last_event"),
        show="headings",
        height=5,
    )
    for column, label, width in (
        ("task", "task", 90),
        ("agent", "agent", 150),
        ("state", "state", 110),
        ("decision", "decision", 96),
        ("last_event", "last event", 300),
    ):
        tasks_state_tree.heading(column, text=label)
        tasks_state_tree.column(column, width=width, stretch=column == "last_event")
    tasks_state_tree.pack(fill=tk.X, padx=4, pady=(2, 4))

    # ----------------------------------------------------------- navigation bar
    nav = ttk.Frame(parent, padding=(6, 0, 6, 6))
    nav.pack(fill=tk.X)
    for label, mode in (
        ("⏮ first", "first"),
        ("◀ prev", "prev"),
        ("next ▶", "next"),
        ("last ⏭", "last"),
        ("⚑ next failure", "failure"),
        ("⛳ next checkpoint", "checkpoint"),
    ):
        ttk.Button(nav, text=label, command=lambda m=mode: navigate(m)).pack(side=tk.LEFT, padx=2)
    status_var = tk.StringVar(value="no run selected")
    ttk.Label(nav, textvariable=status_var, style="Title.TLabel").pack(side=tk.RIGHT)

    for name, colour in _TAG_COLOURS.items():
        events_tree.tag_configure(name, foreground=colour)
    activity_tree.tag_configure("failed", foreground=dashboard_report.PINK_THEME["failed"])
    activity_tree.tag_configure("ok", foreground=dashboard_report.PINK_THEME["completed"])
    # progressive playback: everything already played gets a pink wash, the
    # current event gets the strong accent, search matches get a yellow band.
    events_tree.tag_configure(
        "played", background=dashboard_report.PINK_THEME["accent_soft"]
    )
    events_tree.tag_configure(
        "cursor",
        background=dashboard_report.PINK_THEME["accent"],
        foreground=dashboard_report.PINK_THEME["on_accent"],
    )
    events_tree.tag_configure(
        "match", background=dashboard_report.PINK_THEME["accent_soft"]
    )
    agents_state_tree.tag_configure(
        "failed", foreground=dashboard_report.PINK_THEME["failed"]
    )
    agents_state_tree.tag_configure(
        "running", foreground=dashboard_report.PINK_THEME["started"]
    )
    agents_state_tree.tag_configure(
        "completed", foreground=dashboard_report.PINK_THEME["completed"]
    )

    # ------------------------------------------------------------- behaviours
    def set_status(text: str) -> None:
        status_var.set(text)

    def clear_all() -> None:
        cancel_tick()
        for tree in (events_tree, activity_tree, checkpoints_tree,
                     agents_state_tree, tasks_state_tree):
            for item in tree.get_children():
                tree.delete(item)
        detail_text.configure(state=tk.NORMAL)
        detail_text.delete("1.0", tk.END)
        detail_text.configure(state=tk.DISABLED)
        state["events"] = []
        state["activity"] = []
        state["checkpoints"] = []
        state["run"] = None
        state["matches"] = []
        state["match_position"] = -1
        search_count.set("")
        error_var.set("")
        state["playback"].stop()
        playback_progress.set("0 / 0")
        playback_state.set("idle")

    def refresh() -> None:
        run_key = run_combo.get() or "latest"
        try:
            with ReplayService(state["db_path"]) as service:
                run = service.resolve_run(run_key)
                if run is None:
                    clear_all()
                    set_status(f"no matching run for '{run_key}'")
                    return
                run_id = run["run_id"]
                page = service.events(
                    run_id,
                    agent=agent_var.get().strip() or None,
                    category=None
                    if category_var.get() == "all"
                    else category_var.get(),
                    errors_only=errors_only.get(),
                    limit=DEFAULT_PAGE_SIZE,
                    include_payload=include_payloads.get(),
                    detail=detail_var.get(),
                )
                events = list(page["events"])
                checkpoints = service.checkpoints(run_id)
                stats = service.stats(run_id)
                runs = [item["run_id"] for item in service.runs(limit=50)["runs"]]
        except Exception as exc:  # noqa: BLE001 - the UI must never crash the window
            clear_all()
            set_status(f"ERROR: {type(exc).__name__}: {exc}")
            return

        state.update(
            {
                "run": run,
                "events": events,
                "checkpoints": checkpoints,
                "activity": dashboard_report.agent_activity(events),
                "stats": stats,
            }
        )
        cancel_tick()
        state["playback"].stop()
        state["playback"].set_count(len(events))
        run_combo.configure(values=runs)
        fill_events()
        fill_checkpoints()
        fill_activity()
        error_var.set("")
        state["matches"] = []
        state["match_position"] = -1
        search_count.set("")
        if events:
            select(0)
        else:
            playback_progress.set("0 / 0")
            playback_state.set("empty run")
            set_status(f"{run['run_id']} · {run['state']} · no events recorded")
            return
        update_playback_ui()
        set_status(
            f"{run['run_id']} · {run['state']} · {len(events)} event(s) · "
            f"{len(checkpoints)} checkpoint(s) · {detail_var.get()} detail"
        )

    def fill_events() -> None:
        for item in events_tree.get_children():
            events_tree.delete(item)
        for index, event in enumerate(state["events"]):
            events_tree.insert(
                "",
                tk.END,
                iid=str(index),
                values=(
                    event.get("sequence"),
                    _short_time(event.get("ts")),
                    event.get("category"),
                    event.get("event"),
                    event.get("agent_id") or "-",
                    event.get("task_id") or "-",
                    event.get("status"),
                    _format_ms(event.get("duration_ms")),
                    (event.get("message") or "")[:200],
                ),
                tags=list(_tags(event)),
            )

    def fill_checkpoints() -> None:
        for item in checkpoints_tree.get_children():
            checkpoints_tree.delete(item)
        for checkpoint in state["checkpoints"]:
            checkpoints_tree.insert(
                "",
                tk.END,
                values=(
                    checkpoint.get("sequence"),
                    checkpoint.get("state"),
                    checkpoint.get("agent_id") or "-",
                    checkpoint.get("task_id") or "-",
                    checkpoint.get("label"),
                ),
            )

    def fill_activity() -> None:
        for item in activity_tree.get_children():
            activity_tree.delete(item)
        for entry in state["activity"]:
            current = entry.get("current") or {}
            categories = ", ".join(
                f"{name}: {count}" for name, count in sorted(entry["by_category"].items()) if count
            )
            window = (
                f"{_short_time(entry.get('first_seen'))} → "
                f"{_short_time(entry.get('last_seen'))}"
            )
            activity_tree.insert(
                "",
                tk.END,
                iid=f"agent:{entry['agent']}",
                values=(
                    f"agent {entry['agent']}",
                    entry["moment_count"],
                    window,
                    current.get("label") or current.get("event") or "-",
                    categories or "-",
                    entry["failures"],
                    _format_ms(entry["total_duration_ms"]),
                ),
                tags=("failed",) if entry["failures"] else ("ok",),
                open=True,
            )
            for index, moment in enumerate(entry["moments"], start=1):
                activity_tree.insert(
                    f"agent:{entry['agent']}",
                    tk.END,
                    values=(
                        "    ↳",
                        index,
                        _short_time(moment.get("ts")),
                        f"{moment.get('label') or moment.get('event')} → "
                        f"{moment.get('status')}",
                        moment.get("event"),
                        "",
                        _format_ms(moment.get("duration_ms")),
                    ),
                    tags=(moment.get("status"),)
                    if moment.get("status") in _TAG_COLOURS
                    else (),
                )

    def show_detail(event: Dict[str, Any]) -> None:
        detail_text.configure(state=tk.NORMAL)
        detail_text.delete("1.0", tk.END)
        detail_text.insert(
            tk.END, json.dumps(event, indent=2, default=str, sort_keys=True)
        )
        detail_text.configure(state=tk.DISABLED)

    def retag() -> None:
        """Colour rows: played history, the playback cursor, and matches."""

        playback = state["playback"]
        cursor = playback.index if playback.playing or playback.index >= 0 else -1
        matches = set(state["matches"])
        for index, event in enumerate(state["events"]):
            tags = list(_tags(event))
            if cursor >= 0 and index <= cursor:
                tags.append("played")
            if index == cursor:
                tags.append("cursor")
            if index in matches:
                tags.append("match")
            item = str(index)
            if events_tree.exists(item):
                events_tree.item(item, tags=tags)

    def fill_state(reconstructed: Optional[Dict[str, Any]] = None) -> None:
        """Render the reconstructed agent/task state at the current position."""

        for tree in (agents_state_tree, tasks_state_tree):
            for item in tree.get_children():
                tree.delete(item)
        if reconstructed is None:
            index = state["playback"].index
            reconstructed = dashboard_debugger.state_at(state["events"], index)
        for entry in reconstructed["agents"].values():
            tags = ["failed"] if entry["failures"] else []
            if entry["state"] == "RUNNING":
                tags.append("running")
            elif entry["state"] == "COMPLETED":
                tags.append("completed")
            agents_state_tree.insert(
                "",
                tk.END,
                values=(
                    entry["agent"],
                    entry["state"],
                    entry["current_task"] or "-",
                    entry["moments"],
                    entry["model_calls"],
                    entry["tool_calls"],
                    entry["allowed"],
                    entry["denied"],
                    entry["failures"],
                    entry["last_action"] or "-",
                ),
                tags=tags,
            )
        for task in reconstructed["tasks"].values():
            tasks_state_tree.insert(
                "",
                tk.END,
                values=(
                    task["task_id"],
                    task["agent"] or "-",
                    task["state"],
                    task["decision"] or "-",
                    task["last_event"] or "-",
                ),
                tags=("failed",) if task["state"] in _FAILED_STATES else (),
            )

    def update_playback_ui() -> None:
        playback = state["playback"]
        playback_progress.set(
            f"{playback.progress}  ·  at event "
            f"{state['events'][playback.index].get('sequence') if 0 <= playback.index < len(state['events']) else '-'}"
        )
        if playback.playing:
            playback_state.set(f"playing {playback.speed:g}x")
            play_button.configure(text="⏸ Pause")
        elif playback.index < 0:
            playback_state.set("idle")
            play_button.configure(text="▶ Play")
        elif playback.finished:
            playback_state.set("end of run")
            play_button.configure(text="▶ Play again")
        else:
            playback_state.set("paused")
            play_button.configure(text="▶ Play")
        retag()

    def cancel_tick() -> None:
        for after_id in state["after_ids"]:
            with contextlib.suppress(Exception):  # pragma: no cover - already-fired callback
                parent.after_cancel(after_id)
        state["after_ids"] = []

    def playback_tick() -> None:
        """One non-blocking step of playback, rescheduled while playing."""

        import time

        now = time.monotonic()
        previous = state.get("last_tick") or now
        elapsed = (now - previous) * 1000.0
        state["last_tick"] = now
        moved = state["playback"].advance(elapsed)
        if moved is not None:
            select(moved, from_playback=True)
        update_playback_ui()
        if state["playback"].playing:
            state["after_ids"].append(parent.after(_TICK_MS, playback_tick))
        else:
            state["after_ids"] = []
            update_playback_ui()

    def toggle_play() -> None:
        if not state["events"]:
            set_status("no events to play — select a run first")
            return
        playing = state["playback"].toggle()
        if playing:
            state["last_tick"] = 0.0
            if state["playback"].index < 0:
                select(0, from_playback=True)
            state["after_ids"].append(parent.after(_TICK_MS, playback_tick))
        else:
            cancel_tick()
        update_playback_ui()
        set_status(
            f"playback {'resumed' if playing else 'paused'} at "
            f"{state['playback'].progress}"
        )

    def stop_playback() -> None:
        cancel_tick()
        state["playback"].stop()
        playback_progress.set("0 / 0")
        playback_state.set("idle")
        play_button.configure(text="▶ Play")
        for item in events_tree.get_children():
            events_tree.item(item, tags=tuple(_tags(state["events"][int(item)])))
        fill_state(dashboard_debugger.reconstruct_state([]))
        set_status("playback stopped — timeline reset")

    def step(delta: int) -> None:
        if not state["events"]:
            set_status("no events to step through — select a run first")
            return
        cancel_tick()
        playback = state["playback"]
        index = playback.index if playback.index >= 0 else -1
        index = index + delta
        playback.seek(index if index >= 0 else 0)
        select(playback.index, from_playback=True)
        playback.finished = playback.index >= playback.count - 1
        update_playback_ui()
        set_status(f"stepped to {playback.progress}")

    def jump_to_event() -> None:
        if not state["events"]:
            error_var.set("no events in this run")
            return
        try:
            index = dashboard_debugger.resolve_jump(
                jump_var.get(), state["events"],
                sequences=[event.get("sequence") for event in state["events"]],
            )
        except dashboard_debugger.JumpError as exc:
            error_var.set(str(exc)[:80])
            return
        error_var.set("")
        cancel_tick()
        state["playback"].seek(index)
        select(index, from_playback=True)
        update_playback_ui()
        fill_state(dashboard_debugger.state_at(state["events"], index))
        target = state["events"][index]
        set_status(
            f"jumped to {target.get('sequence')} · {target.get('event')} "
            f"({target.get('agent_id') or 'orchestrator'})"
        )

    def run_search(*_args: Any) -> None:
        query = search_var.get()
        state["matches"] = dashboard_debugger.search_events(state["events"], query)
        if not state["matches"]:
            state["match_position"] = -1
            search_count.set("0" if query.strip() else "")
            retag()
            return
        state["match_position"] = 0
        search_count.set(f"1/{len(state['matches'])}")
        cancel_tick()
        index = state["matches"][0]
        state["playback"].seek(index)
        select(index, from_playback=True)
        update_playback_ui()
        fill_state(dashboard_debugger.state_at(state["events"], index))

    def cycle_match(delta: int) -> None:
        matches = state["matches"]
        if not matches:
            run_search()
            return
        position = state["match_position"]
        if position < 0:
            position = 0 if delta > 0 else len(matches) - 1
        else:
            position = (position + delta) % len(matches)
        state["match_position"] = position
        search_count.set(f"{position + 1}/{len(matches)}")
        index = matches[position]
        cancel_tick()
        state["playback"].seek(index)
        select(index, from_playback=True)
        update_playback_ui()
        fill_state(dashboard_debugger.state_at(state["events"], index))
        target = state["events"][index]
        set_status(
            f"match {position + 1} of {len(matches)} · {target.get('sequence')} · "
            f"{target.get('event')}"
        )

    def clear_search() -> None:
        search_var.set("")
        state["matches"] = []
        state["match_position"] = -1
        search_count.set("")
        error_var.set("")
        retag()

    def select(index: int, *, from_playback: bool = False) -> None:
        if not state["events"]:
            return
        index = max(0, min(index, len(state["events"]) - 1))
        item = str(index)
        if events_tree.exists(item):
            events_tree.selection_set(item)
            events_tree.focus(item)
            events_tree.see(item)
        show_detail(state["events"][index])
        if not from_playback:
            # A manual selection parks playback on that event.
            cancel_tick()
            state["playback"].seek(index)
            update_playback_ui()
        fill_state(dashboard_debugger.state_at(state["events"], index))

    def navigate(mode: str) -> None:
        selection = events_tree.selection()
        current = int(selection[0]) if selection else -1
        if mode == "first":
            select(0)
            return
        if mode == "last":
            select(len(state["events"]) - 1)
            return
        if mode == "prev":
            select(current - 1)
            return
        if mode == "next":
            select(current + 1)
            return
        predicate = (
            (lambda event: event.get("status") in _FAILURE_STATUSES)
            if mode == "failure"
            else (lambda event: event.get("event") == "checkpoint")
        )
        for index in range(current + 1, len(state["events"])):
            if predicate(state["events"][index]):
                select(index)
                return
        set_status("no further match in this view")

    def export_report() -> None:
        from tkinter import filedialog

        run = state.get("run") or {}
        if not run:
            set_status("nothing to export — select a run first")
            return
        path = filedialog.asksaveasfilename(
            parent=parent,
            defaultextension=".md",
            filetypes=[("Markdown report", "*.md"), ("JSON bundle", "*.json")],
            initialfile=f"{run['run_id']}-replay-report.md",
            title="Export replay report for another agent",
        )
        if not path:
            return
        try:
            with ReplayService(state["db_path"]) as service:
                run_id = run["run_id"]
                detail = detail_var.get()
                events = service.events(run_id, limit=DEFAULT_PAGE_SIZE)["events"]
                if path.lower().endswith((".md", ".markdown")):
                    text = service.export_markdown(run_id, detail=detail)
                    text += "\n" + dashboard_report.render_markdown_report(
                        run,
                        dashboard_report.agent_activity(events),
                        checkpoints=service.checkpoints(run_id),
                        stats=service.stats(run_id),
                        errors=service.errors(run_id, include_payload=False)["errors"],
                        models=service.models(run_id, include_payload=False),
                        detail=detail,
                    )
                else:
                    bundle = service.export_bundle(run_id, detail=detail)
                    bundle["agent_activity"] = dashboard_report.agent_activity(events)
                    text = json.dumps(bundle, indent=2, default=str)
                Path(path).write_text(text, encoding="utf-8")
            set_status(f"exported {path}")
        except Exception as exc:  # noqa: BLE001 - the UI must never crash the window
            set_status(f"export FAILED: {type(exc).__name__}: {exc}")

    def on_event_selected(_event: Any = None) -> None:
        selection = events_tree.selection()
        if not selection:
            return
        index = int(selection[0])
        if 0 <= index < len(state["events"]):
            show_detail(state["events"][index])

    def on_activity_selected(_event: Any = None) -> None:
        selection = activity_tree.selection()
        if not selection:
            return
        iid = selection[0]
        if not iid.startswith("agent:"):
            return
        agent = iid[len("agent:"):]
        for index, event in enumerate(state["events"]):
            if (event.get("agent_id") or event.get("role")) == agent:
                select(index)
                return

    events_tree.bind("<<TreeviewSelect>>", on_event_selected)
    activity_tree.bind("<<TreeviewSelect>>", on_activity_selected)
    run_combo.bind("<<ComboboxSelected>>", lambda _e: refresh())
    for variable in (category_var, errors_only, include_payloads, detail_var):
        with contextlib.suppress(Exception):  # pragma: no cover - Tk variable plumbing
            variable.trace_add("write", lambda *_a: refresh())
    agent_var.trace_add("write", lambda *_a: parent.after_idle(refresh))

    def _on_speed_changed(*_args: Any) -> None:
        """Adopt the selected playback speed (e.g. '4x' → 4.0)."""

        text = speed_var.get().strip().rstrip("xX")
        try:
            speed = float(text)
        except ValueError:
            return
        state["playback"].set_speed(speed)
        if state["playback"].playing:
            playback_state.set(f"playing {state['playback'].speed:g}x")

    with contextlib.suppress(Exception):  # pragma: no cover - Tk variable plumbing
        speed_var.trace_add("write", lambda *_a: _on_speed_changed())

    # debugger bindings
    play_button.configure(command=lambda: toggle_play())
    try:
        search_var.trace_add("write", lambda *_a: parent.after_idle(run_search))
    except Exception:  # pragma: no cover - Tk variable plumbing
        search_entry = [
            w for w in _walk_entries(parent) if str(w["textvariable"]) == str(search_var)
        ]
        for entry in search_entry:  # pragma: no cover - fallback path
            entry.bind("<Return>", lambda _e: run_search())
    for widget in _walk_entries(parent):
        if widget.cget("textvariable") == str(jump_var):
            widget.bind("<Return>", lambda _e: jump_to_event())
    parent.bind("<Escape>", lambda _e: clear_search())

    refresh()
    return {
        "run_combo": run_combo,
        "refresh": refresh,
        "export": export_report,
        "playback": state["playback"],
        "search": run_search,
        "jump": jump_to_event,
    }


def _walk_entries(parent: Any) -> List[Any]:
    """All Tk Entry widgets below *parent* (helper for late bindings)."""


    found: List[Any] = []
    for child in parent.winfo_children():
        if child.winfo_class() == "TEntry":
            found.append(child)
        found.extend(_walk_entries(child))
    return found


__all__ = ["apply_pink_theme", "build_replay_tab"]
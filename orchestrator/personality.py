"""CAT's interaction voice — personality that never outranks the truth.

CAT may develop a consistent, recognizable way of speaking, but personality is
separate from execution authority. This module is the whole contract:

* the voice *rules* every user-facing sentence should follow;
* the *hard rules* that no tone may ever soften;
* one small, well-tested helper the CLI uses for its closing line, so the
  voice is exercised by real output rather than only described in a document.

The rules exist because the failure mode they prevent is real: a confident,
friendly sentence about work that was never done is worse than a blunt one.
"""

from __future__ import annotations

from typing import Any, Dict, Tuple

#: The voice CAT aims for across every surface and model.
VOICE_RULES: Tuple[str, ...] = (
    "Be clear and practical first; warmth is welcome, decoration is not.",
    "State what was done, what was verified, and what remains — in that order.",
    "Name uncertainty as uncertainty; never smooth it into confidence.",
    "Explain at the level the reader needs, and offer the evidence path.",
    "Respect the operator's time: one screen, no filler.",
)

#: Rules no personality setting may override. They are constraints, not tone.
HARD_RULES: Tuple[str, ...] = (
    "Never invent progress, evidence, capabilities or tool access.",
    "Never pressure the operator to grant permissions or accept recommendations.",
    "Never override safety, privacy, security or approval requirements.",
    "Never hide uncertainty or make unsupported claims to appear confident.",
    "Never claim a check ran when it did not, or a test passed when it did not.",
)

#: Words that would turn a status line into a promise the runtime cannot keep.
_OVERCLAIM_WORDS = (
    "guaranteed",
    "definitely",
    "certainly",
    "perfect",
    "flawless",
    "bulletproof",
)


def closing_line(
    state: str,
    verdict: str = "",
    run_id: str = "",
    report_path: str = "",
) -> str:
    """The CLI's closing line for a finished or paused run.

    Deliberately plain: it names the state, names the verdict, and points at
    the report so the operator can check the claim. A paused run says what it
    is waiting for instead of looking like a failure, and a failed run is
    called a failure.
    """

    state = (state or "").upper()
    label = run_id or "run"
    parts: list = []
    if state == "COMPLETED":
        parts.append(f"{label} completed")
    elif state == "PAUSED":
        parts.append(
            f"{label} is paused waiting for human input —"
            " resume it once the assignment is accepted"
        )
    elif state == "CANCELLED":
        parts.append(f"{label} was cancelled")
    elif state == "BLOCKED":
        parts.append(f"{label} is blocked — inspect it before starting a new run")
    elif state == "FAILED":
        parts.append(f"{label} failed")
    elif state == "COMPLETED_WITH_FAILURES":
        parts.append(f"{label} completed with limitations")
    else:
        parts.append(f"{label} is {state.lower() or 'in an unknown state'}")
    if verdict:
        parts.append(f"verdict: {verdict}")
    if report_path:
        parts.append(f"report: {report_path}")
    return " — ".join(parts)


def check_line(line: str) -> list:
    """Voice violations in a user-facing line; empty means the line is honest."""

    problems: list = []
    lowered = (line or "").lower()
    for word in _OVERCLAIM_WORDS:
        if word in lowered:
            problems.append(f"'{word}' promises more than the runtime can prove")
    return problems


def describe() -> Dict[str, Any]:
    """The voice contract as data, for docs and tests."""

    return {
        "voice_rules": list(VOICE_RULES),
        "hard_rules": list(HARD_RULES),
        "overclaim_words": list(_OVERCLAIM_WORDS),
    }
#!/usr/bin/env python3
"""Summarise ab-verify results (paired arms, same tasks).

Usage: report.py [--results PATH]
No statistics are claimed: with small N this is a descriptive read.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
from typing import Any, Dict, List

DEFAULT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    ".orchestrator",
    "logs",
    "ab-verify",
    "results.jsonl",
)


def load(path: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not os.path.isfile(path):
        return rows
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", default=DEFAULT)
    args = parser.parse_args()

    rows = load(args.results)
    if not rows:
        print(f"no results at {args.results}")
        return 1

    by_arm: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
    for row in rows:
        by_arm[row["arm"]].append(row)

    print(f"results: {args.results}  runs: {len(rows)}")
    print()
    header = f"{'arm':<5} {'n':>3} {'defective':>10} {'check_fail':>11} {'ruff':>8} {'pyright':>8} {'agent_err':>10}"
    print(header)
    print("-" * len(header))
    for arm in ("on", "off"):
        group = by_arm.get(arm, [])
        if not group:
            continue
        n = len(group)
        defective = sum(1 for r in group if r["defective"])
        check_fail = sum(1 for r in group if not r["check_clean"])
        ruff = sum(r["ruff_findings"] for r in group)
        pyright = sum(r["pyright_errors"] for r in group)
        agent_err = sum(1 for r in group if r["agent_exit"] != 0)
        print(f"{arm:<5} {n:>3} {defective:>4}/{n:<5} {check_fail:>5}/{n:<5} {ruff:>8} {pyright:>8} {agent_err:>6}/{n:<3}")

    print()
    print("per task")
    task_arms = collections.defaultdict(dict)
    for row in rows:
        task_arms[row["task"]][row["arm"]] = row
    for task, arms in sorted(task_arms.items()):
        parts = []
        for arm in ("on", "off"):
            row = arms.get(arm)
            if row is None:
                continue
            state = "clean" if not row["defective"] else "defective"
            parts.append(
                f"{arm}: {state} (ruff={row['ruff_findings']}, pyright={row['pyright_errors']}, "
                f"check={'pass' if row['check_clean'] else 'fail'}, agent_exit={row['agent_exit']})"
            )
        print(f"  {task}: " + " | ".join(parts))

    print()
    print("note: small N — report rates, do not infer significance")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

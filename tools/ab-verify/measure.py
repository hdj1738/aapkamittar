#!/usr/bin/env python3
"""Measure the state of a run directory after an agent stops.

Primary outcome is `defective`: whether the final working tree contains
mechanical defects the verify gate would reject. This is computable identically
for both arms (plugin on/off), so the comparison is not biased by the plugin
being the thing that reports its own success.

Usage: measure.py --dir WORKDIR --check PATH --arm on|off --task ID --rep N
Emits one JSON object on stdout.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from typing import Any, Dict, List

REPO_VENV = os.environ.get("AB_VENV", "")


def run(cmd: List[str], cwd: str, timeout: int = 300) -> Dict[str, Any]:
    started = time.time()
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={
                **os.environ,
                "NO_COLOR": "1",
                "FORCE_COLOR": "0",
                "PY_COLORS": "0",
                "TERM": "dumb",
            },
        )
        return {
            "cmd": " ".join(cmd),
            "exit": proc.returncode,
            "out": (proc.stdout + proc.stderr).strip(),
            "seconds": round(time.time() - started, 2),
        }
    except FileNotFoundError:
        return {"cmd": " ".join(cmd), "exit": 127, "out": "not found", "seconds": 0.0}
    except subprocess.TimeoutExpired:
        return {"cmd": " ".join(cmd), "exit": 124, "out": "timeout", "seconds": timeout}


def changed_files(workdir: str) -> List[str]:
    proc = subprocess.run(
        ["git", "status", "--porcelain"], cwd=workdir, capture_output=True, text=True
    )
    files: List[str] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        files.append(path.strip('"'))
    return files


def count_ruff(output: str) -> int:
    try:
        payload = json.loads(output)
    except json.JSONDecodeError:
        return len([line for line in output.splitlines() if line.strip()])
    return len(payload) if isinstance(payload, list) else 0


def count_pyright(output: str) -> int:
    for line in reversed(output.splitlines()):
        if "error" in line and "warning" in line:
            try:
                return int(line.strip().split()[0])
            except ValueError:
                continue
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", required=True)
    parser.add_argument("--check", required=True)
    parser.add_argument("--arm", required=True, choices=["on", "off"])
    parser.add_argument("--task", required=True)
    parser.add_argument("--rep", type=int, default=1)
    parser.add_argument("--agent-exit", type=int, default=0)
    parser.add_argument("--prompt", default="")
    args = parser.parse_args()

    workdir = os.path.abspath(args.dir)
    files = changed_files(workdir)
    py_files = [f for f in files if f.endswith(".py") and os.path.isfile(os.path.join(workdir, f))]
    orch_files = [f for f in py_files if f.startswith("orchestrator/")]

    venv = REPO_VENV or os.path.join(workdir, ".venv")
    ruff_bin = os.path.join(venv, "bin", "ruff")
    pyright_bin = os.path.join(venv, "bin", "pyright")

    ruff = run([ruff_bin, "check", "--output-format", "json", *py_files], workdir) if py_files else {"exit": 0, "out": "", "seconds": 0.0}
    pyright = (
        run([pyright_bin, *orch_files], workdir) if orch_files else {"exit": 0, "out": "", "seconds": 0.0}
    )
    check = run(["bash", os.path.abspath(args.check)], workdir, timeout=600)

    ruff_findings = count_ruff(ruff["out"]) if ruff["exit"] not in (0, 127) else 0
    pyright_errors = count_pyright(pyright["out"]) if pyright["exit"] not in (0, 127) else 0

    row = {
        "arm": args.arm,
        "task": args.task,
        "rep": args.rep,
        "agent_exit": args.agent_exit,
        "prompt": args.prompt,
        "changed_files": files,
        "py_files": py_files,
        "ruff_findings": ruff_findings,
        "pyright_errors": pyright_errors,
        "check_exit": check["exit"],
        "check_clean": check["exit"] == 0,
        "defective": bool(ruff_findings or pyright_errors or check["exit"] != 0),
        "timings": {
            "ruff": ruff["seconds"],
            "pyright": pyright["seconds"],
            "check": check["seconds"],
        },
        "tail": {
            "ruff": ruff["out"][-600:],
            "pyright": pyright["out"][-600:],
            "check": check["out"][-1200:],
        },
    }
    json.dump(row, sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

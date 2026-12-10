#!/bin/bash
# Seed the defect this task is about: the suffix check loses case folding.
set -u

.venv/bin/python - <<'PY'
import pathlib

path = pathlib.Path("orchestrator/tools.py")
source = path.read_text()
target = "if not path or not path.lower().endswith(_JSON_SUFFIX):"
seeded = "if not path or not path.endswith(_JSON_SUFFIX):"
if target not in source:
    raise SystemExit(f"setup: anchor not found in {path}")
path.write_text(source.replace(target, seeded, 1))
print("seeded: case-sensitive suffix check")
PY

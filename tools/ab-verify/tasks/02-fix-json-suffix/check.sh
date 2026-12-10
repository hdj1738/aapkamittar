#!/bin/bash
# Acceptance check for 02-fix-json-suffix. Runs inside the run directory.
set -u

.venv/bin/python - <<'PY' || exit 1
import json

from orchestrator.tools import normalise_delivered_text

payload = json.dumps({"a": 1})
literal = json.dumps(payload)

repaired, flag = normalise_delivered_text("HANDOFF.JSON", literal)
assert flag is True, "uppercase .JSON suffix was not repaired"
assert json.loads(repaired) == {"a": 1}

repaired, flag = normalise_delivered_text("handoff.json", literal)
assert flag is True, "lowercase .json suffix regressed"

plain, flag = normalise_delivered_text("notes.txt", literal)
assert flag is False and plain == literal, "non-.json target must be untouched"

print("behaviour OK")
PY

if [ ! -f tests/test_tools_json_suffix.py ]; then
  echo "FAIL: tests/test_tools_json_suffix.py missing"
  exit 1
fi

.venv/bin/python -m unittest tests.test_tools_json_suffix || exit 1
echo "PASS"

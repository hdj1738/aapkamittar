#!/bin/bash
# Acceptance check for 01-add-cost-helper. Runs inside the run directory.
set -u

if [ ! -f orchestrator/usage_cost.py ]; then
  echo "FAIL: orchestrator/usage_cost.py missing"
  exit 1
fi

.venv/bin/python - <<'PY' || exit 1
from orchestrator.usage_cost import cost_per_1k

assert cost_per_1k(0, 2.0) == 0.0
assert abs(cost_per_1k(1000, 2.0) - 2.0) < 1e-9
assert abs(cost_per_1k(500, 2.0) - 1.0) < 1e-9
assert abs(cost_per_1k(250, 0.8) - 0.2) < 1e-9
print("behaviour OK")
PY

if [ ! -f tests/test_usage_cost.py ]; then
  echo "FAIL: tests/test_usage_cost.py missing"
  exit 1
fi

.venv/bin/python -m unittest tests.test_usage_cost || exit 1
echo "PASS"

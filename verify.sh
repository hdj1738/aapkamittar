#!/bin/bash
# Single-command verification loop for this kit.
#
# Run it after every change, per the quality gate in AGENTS.md section 7:
#   ./verify.sh
#
# Everything below is a fast single-binary tool except the test suite:
#   ruff     lint + format   (Rust)
#   pyright  type check      (node binary, downloaded on first run)
#   bandit   security        (Python, ~1s over this repo)
#   gitleaks secrets         (Go)
#
# Tooling install:  .venv/bin/pip install -r requirements-dev.txt
# plus gitleaks (a Go binary, see the comment in requirements-dev.txt).

cd "$(dirname "$0")" || exit 1
VENV=".venv"

# Third-party code and generated output are never scanned.
EXCLUDE=".venv,.git,.ruff_cache,.agents,node_modules,build,dist,frontend,src/components/site,src/node_modules,src/dist"
# B608 is skipped after review: every dynamic SQL statement in this kit builds
# its WHERE clause from a fixed whitelist of clauses with "?" placeholders and
# passes all values as bound parameters (see orchestrator/replay.py runs() and
# _order_by(), which returns one of two hardcoded strings). No user input
# reaches the SQL text, so the 17 raw findings are false positives.
BANDIT_SKIP="B608"

status=0

echo "=== ruff check (lint) ============================================"
"$VENV/bin/ruff" check . || status=1

echo
echo "=== ruff format --check (opt-in: 98 files would change) =========="
"$VENV/bin/ruff" format --check . | tail -2 || true

echo
echo "=== pyright (type check) ========================================="
"$VENV/bin/pyright" orchestrator/ | tail -6 || status=1

echo
echo "=== bandit (security, own code only) ============================="
"$VENV/bin/bandit" -r orchestrator/ mcp_governance/ tools/ validate_manifest.py \
  -x "$EXCLUDE" -s "$BANDIT_SKIP" -q \
  --format custom --msg-template "{relpath}:{line} [{test_id}] {msg}" || status=1

echo
echo "=== gitleaks (secrets, with repo allowlist) ======================"
GITLEAKS="${GITLEAKS_BIN:-$HOME/.local/bin/gitleaks}"
if [ -x "$GITLEAKS" ]; then
  "$GITLEAKS" dir . --no-banner --config .gitleaks.toml || status=1
else
  echo "SKIPPED - gitleaks not at $GITLEAKS"
fi

echo
echo "=== unit tests ==================================================="
"$VENV/bin/python" -m unittest discover -s tests -p "test_*.py" || status=1

echo
echo "=== src/ TypeScript workspace (contract-first API and UI) =========="
# The src/ workspace has its own toolchain (package.json, tsc, node:test).
# npm ci needs the network once; afterwards it is offline-fast.
if [ -f src/package.json ] && command -v npm > /dev/null 2>&1; then
  ( cd src && npm ci --silent && npm run verify ) || status=1
elif [ -f src/package.json ]; then
  echo "SKIPPED - npm not found; install Node/npm to verify src/"
else
  echo "SKIPPED - no src/package.json"
fi

echo
if [ "$status" -eq 0 ]; then
  echo "VERIFY: clean"
else
  echo "VERIFY: issues found (see above)"
fi
exit "$status"
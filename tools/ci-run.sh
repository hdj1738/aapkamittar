#!/bin/bash
# Headless, gated agent run.
#
#   tools/ci-run.sh "<prompt>" [extra opencode run flags...]
#
# Runs one unattended OpenCode session, then runs the full verification gate
# (./verify.sh) whether or not the session succeeded. The run is only reported
# clean when both pass. Nothing is committed, staged, reverted or cleaned.
#
# Exit codes:
#   0  agent run and verify.sh both succeeded
#   1  agent run or verify.sh failed (see the summary and the log)
#   2  usage or preflight error (nothing was run)
#
# Logs: .orchestrator/logs/ci-run-<UTC timestamp>.log (git-ignored)

set -u

cd "$(dirname "$0")/.." || exit 2

usage() {
  echo "usage: tools/ci-run.sh \"<prompt>\" [opencode run flags...]" >&2
  echo "  example: tools/ci-run.sh \"add a test for replay.py\" --agent build" >&2
}

if [ "$#" -lt 1 ] || [ -z "${1// /}" ]; then
  usage
  exit 2
fi

PROMPT="$1"
shift

if ! command -v opencode > /dev/null 2>&1; then
  echo "ci-run: opencode is not on PATH" >&2
  exit 2
fi

if [ ! -x ./verify.sh ]; then
  echo "ci-run: ./verify.sh is missing or not executable" >&2
  exit 2
fi

mkdir -p .orchestrator/logs
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LOG=".orchestrator/logs/ci-run-${STAMP}.log"
PRE=".orchestrator/logs/ci-run-${STAMP}.pre"
POST=".orchestrator/logs/ci-run-${STAMP}.post"

BASE_COMMIT="$(git rev-parse --verify --quiet HEAD 2> /dev/null || echo "no-commit")"
git status --porcelain 2> /dev/null | sort > "$PRE"

{
  echo "=== ci-run ${STAMP} ==============================================="
  echo "base commit: ${BASE_COMMIT}"
  echo "prompt: ${PROMPT}"
  echo "flags: $*"
  echo
  echo "=== opencode run (archived) ====================================="
} | tee "$LOG"

# The session is archived so scripted runs stay out of the session list.
opencode run --archived "$@" "$PROMPT" 2>&1 | tee -a "$LOG"
AGENT_STATUS="${PIPESTATUS[0]}"

echo | tee -a "$LOG"
echo "=== verify.sh ===================================================" | tee -a "$LOG"
./verify.sh 2>&1 | tee -a "$LOG"
VERIFY_STATUS="${PIPESTATUS[0]}"

git status --porcelain 2> /dev/null | sort > "$POST"
NEW_ENTRIES="$(comm -13 "$PRE" "$POST" 2> /dev/null || true)"

{
  echo
  echo "=== ci-run summary =============================================="
  echo "agent:  exit ${AGENT_STATUS}"
  echo "verify: exit ${VERIFY_STATUS}"
  if [ -n "$NEW_ENTRIES" ]; then
    echo "working-tree changes during this run:"
    echo "$NEW_ENTRIES"
  else
    echo "working-tree changes during this run: none"
  fi
  echo "log: ${LOG}"
  if [ "$AGENT_STATUS" -eq 0 ] && [ "$VERIFY_STATUS" -eq 0 ]; then
    echo "RESULT: clean — run finished and verification passed"
  else
    echo "RESULT: NOT clean — do not report this work as done"
  fi
} | tee -a "$LOG"

rm -f "$PRE" "$POST"

if [ "$AGENT_STATUS" -ne 0 ] || [ "$VERIFY_STATUS" -ne 0 ]; then
  exit 1
fi
exit 0

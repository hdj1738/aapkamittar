#!/bin/bash
# Paired A/B: same task, same agent, plugin on vs plugin off.
#
#   tools/ab-verify/run.sh [--reps N] [--tasks "01 02"] [--arms "on off"]
#                          [--agent build] [--timeout SECS] [--keep]
#
# Each run happens in a throwaway copy of HEAD (git archive, no .venv copy —
# it is symlinked) so the experiment never touches this checkout. Both arms get
# the same AGENTS.md and skills; only .opencode/plugins/verify-on-edit differs.
#
# Results: .orchestrator/logs/ab-verify/results.jsonl (one JSON object per run)
# Logs:    .orchestrator/logs/ab-verify/<stamp>-<task>-<arm>-r<rep>.log
#
# This spends real model calls. Start with one rep and one task.

set -u

cd "$(dirname "$0")/../.." || exit 1
REPO="$(pwd)"
HERE="$REPO/tools/ab-verify"
OUT="$REPO/.orchestrator/logs/ab-verify"
RESULTS="$OUT/results.jsonl"

REPS=1
TASKS=""
ARMS="on off"
AGENT="build"
TIMEOUT=900
KEEP=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --reps) REPS="$2"; shift 2 ;;
    --tasks) TASKS="$2"; shift 2 ;;
    --arms) ARMS="$2"; shift 2 ;;
    --agent) AGENT="$2"; shift 2 ;;
    --timeout) TIMEOUT="$2"; shift 2 ;;
    --keep) KEEP=1; shift ;;
    -h | --help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

if ! command -v opencode > /dev/null 2>&1; then
  echo "ab-verify: opencode is not on PATH" >&2
  exit 2
fi
if [ ! -x .venv/bin/ruff ] || [ ! -x .venv/bin/pyright ]; then
  echo "ab-verify: .venv tooling missing (install requirements-dev.txt)" >&2
  exit 2
fi

if [ -z "$TASKS" ]; then
  TASKS="$(ls "$HERE/tasks" | grep -E '^[0-9]+-' | sort | tr '\n' ' ')"
fi

mkdir -p "$OUT"

for arm in $ARMS; do
  for task in $TASKS; do
    TASKDIR="$HERE/tasks/$task"
    if [ ! -f "$TASKDIR/prompt.txt" ] || [ ! -f "$TASKDIR/check.sh" ]; then
      echo "ab-verify: task $task is missing prompt.txt or check.sh" >&2
      exit 2
    fi

    for rep in $(seq 1 "$REPS"); do
      STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
      SLUG="${STAMP}-${task}-${arm}-r${rep}"
      LOG="$OUT/${SLUG}.log"
      WORK="$(mktemp -d)/proj"
      mkdir -p "$WORK"

      git archive HEAD | tar -x -C "$WORK" || exit 1
      cp "$REPO/AGENTS.md" "$WORK/AGENTS.md"
      mkdir -p "$WORK/.opencode"
      cp -R "$REPO/.opencode/skills" "$WORK/.opencode/skills"
      if [ "$arm" = "on" ]; then
        cp -R "$REPO/.opencode/plugins" "$WORK/.opencode/plugins"
      fi
      ln -s "$REPO/.venv" "$WORK/.venv"

      if [ -f "$TASKDIR/setup.sh" ]; then
        ( cd "$WORK" && bash "$TASKDIR/setup.sh" >> "$LOG" 2>&1 ) || {
          echo "ab-verify: task $task setup failed" >&2
          exit 1
        }
      fi

      (
        cd "$WORK" || exit 1
        git init -q .
        git add -A
        git -c user.email=ab@local -c user.name=ab commit -qm baseline
      ) || exit 1

      PROMPT="$(cat "$TASKDIR/prompt.txt")"
      {
        echo "=== ab-verify ${SLUG} ==="
        echo "arm: ${arm}  task: ${task}  rep: ${rep}  agent: ${AGENT}"
        echo "workdir: ${WORK}"
        echo
      } > "$LOG"

      # perl's alarm survives exec, so it is a reliable hard timeout without
      # leaving a watchdog process holding the log pipe open.
      (
        cd "$WORK" || exit 1
        if command -v perl > /dev/null 2>&1; then
          perl -e 'alarm shift; exec @ARGV' "$TIMEOUT" \
            opencode run --archived --auto --agent "$AGENT" "$PROMPT"
        else
          opencode run --archived --auto --agent "$AGENT" "$PROMPT"
        fi
      ) >> "$LOG" 2>&1

      AGENT_EXIT="$?"

      AB_VENV="$REPO/.venv" "$REPO/.venv/bin/python" "$HERE/measure.py" \
        --dir "$WORK" \
        --check "$TASKDIR/check.sh" \
        --arm "$arm" \
        --task "$task" \
        --rep "$rep" \
        --agent-exit "$AGENT_EXIT" \
        --prompt "$PROMPT" >> "$RESULTS"

      SUMMARY="$(tail -1 "$RESULTS" | "$REPO/.venv/bin/python" -c 'import json,sys; d=json.loads(sys.stdin.read()); print("defective=%s ruff=%s pyright=%s check_exit=%s" % (d["defective"], d["ruff_findings"], d["pyright_errors"], d["check_exit"]))')"
      echo "  ${task} ${arm} r${rep}: agent_exit=${AGENT_EXIT} ${SUMMARY}"

      if [ "$KEEP" -eq 0 ]; then
        rm -rf "$(dirname "$WORK")"
      else
        echo "  kept: $WORK"
      fi
    done
  done
done

echo
echo "results: $RESULTS"
echo "report:  tools/ab-verify/report.py"

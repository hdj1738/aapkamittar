# ab-verify — does the edit-time feedback plugin actually help?

Paired experiment: the same task, same agent, same repo state, with
`verify-on-edit` **on** and **off**. Both arms get the same `AGENTS.md` and
skills; the only difference is whether `.opencode/plugins/verify-on-edit` exists
in the run directory.

## Why this measure

The plugin's claim is that mechanical defects get fixed at the edit instead of
at the gate. So the outcome is measured after the agent **stops**, by the
harness, not by the plugin: the run directory is checked for changed files,
those files are linted/type-checked, and a hidden acceptance test runs.

`defective` is true when any of these is non-zero/failing at stop time. It is
computed identically for both arms, so "the plugin reported itself happy" can
never count as success.

## Run it

```sh
# pilot: one task, one rep, both arms (~2 real agent runs)
tools/ab-verify/run.sh --tasks 01-add-cost-helper --reps 1

# full pass: both tasks, three reps per arm (12 runs)
tools/ab-verify/run.sh --reps 3

# one arm only
tools/ab-verify/run.sh --arms on --reps 2

.venv/bin/python tools/ab-verify/report.py
```

Flags: `--agent build` (default), `--timeout SECS` (per run, default 900),
`--keep` (keep the run directory for inspection), `--tasks "01-… 02-…"`.

Each run uses a throwaway copy of `HEAD` (via `git archive`), so this checkout
is never touched. `.venv` is symlinked in, not copied. Nothing is committed or
cleaned in your tree.

## Read the output honestly

- `defective` / `check_fail` per arm is the primary result.
- `ruff` and `pyright` are totals across runs, not per run.
- `agent_err` counts runs where the agent process itself failed (rate limit,
  timeout) — those should be excluded, not counted as clean.
- Small N. With a handful of runs this is a **rate**, not evidence of
  significance. If the arms come out equal, the honest conclusion is "no
  measurable difference at this N", not "the plugin does nothing".

## Known limits

- Non-deterministic model: repeat runs vary. Paired tasks reduce, not remove,
  that noise.
- `AGENTS.md` and the `repo-verify` skill already tell agents to run checks, so
  the plugin's incremental value is bounded by how often the agent obeys that.
  That is exactly what this measures.
- Task difficulty is not controlled. If every arm passes task 01, that task is
  too easy to discriminate; the answer is another task, not a bigger N.

## Adding a task

`tasks/<NN-name>/` needs:

- `prompt.txt` — self-contained task, no reference to the hidden check.
- `check.sh` — acceptance test, exit 0 only on a correct result (run inside the
  run directory; use `.venv/bin/python`).
- `setup.sh` — optional; seeds a bug or fixture **before** the baseline commit.

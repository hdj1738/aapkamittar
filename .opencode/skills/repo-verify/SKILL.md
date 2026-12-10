---
name: Repo Verification
description: Exact verification commands and traps for this repo (unittest not pytest, pyright scope, opt-in ruff format, src workspace, gateway and manifest validators). Use before claiming any task is done, before committing, or when lint/type/test output is unclear.
---

# Repo Verification

`./verify.sh` is the single gate. Run it from the repo root after every change.
It exits non-zero on the first failing stage and prints `VERIFY: clean` only
when everything passed. Do not claim a task is complete without its output.

## Full gate

```sh
./verify.sh
```

Stages, in order: `ruff check` → `ruff format --check` (informational) →
`pyright orchestrator/` → `bandit` (orchestrator, mcp_governance, tools) →
`gitleaks dir .` → `python -m unittest discover -s tests -p "test_*.py"` →
`src/` npm workspace (`npm ci && npm run verify`). Takes ~50s without the npm
stage.

## Targeted checks (use while iterating, not instead of the gate)

| Change | Command |
| --- | --- |
| Any Python file | `.venv/bin/ruff check <file>` |
| `orchestrator/**.py` | `.venv/bin/pyright orchestrator/<file>` |
| One test module | `.venv/bin/python -m unittest tests.test_<name> -v` |
| Gateway routing/config | `.venv/bin/python litellm/validate_gateway.py` |
| MCP manifest | `.venv/bin/python validate_manifest.py` |
| `src/` TypeScript | `cd src && npm run verify` |

An OpenCode plugin (`verify-on-edit`) already runs ruff, pyright (for
`orchestrator/`) and the matching `tests/test_<stem>.py` after each edit and
appends findings to the tool result. The full suite is still `verify.sh`.

## Traps

- **unittest, not pytest.** There is no `.venv/bin/pytest`; `pytest` is not in
  `requirements-dev.txt`. Use `python -m unittest`, and `-k` style filtering
  does not exist — name the module or method.
- **pyright only covers `orchestrator/`.** Files under `litellm/`, `tools/`,
  `mcp_governance/` are not type-gated; do not "fix" pre-existing pyright noise
  outside the gate's scope.
- **`ruff format` is opt-in and not clean.** `verify.sh` runs it with
  `--check` and ignores the result (98 files would change). Never run
  `ruff format .` as part of a task; format only lines you touched if asked.
- **gitleaks must be installed** at `~/.local/bin/gitleaks` (override with
  `GITLEAKS_BIN`); otherwise that stage prints SKIPPED rather than failing.
- **The unit suite writes temporary key files** to the OS temp dir
  (`launcher.key`/`.pub` lines). That is expected output, not a failure.
- **`src/` is a separate workspace** with its own `package.json`, `tsc` and
  `node:test`. Root tooling does not cover it.
- **Database**: any schema change needs `drizzle generate` + `migrate` in the
  owning workspace. Never `drizzle push`.

## Reporting

Quote the exact command and its exit status. For failures, include the failing
stage name and the first relevant error line; say "not run" for anything you
skipped.

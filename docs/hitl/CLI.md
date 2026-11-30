# CLI

Registered in the shared entry point as `python -m orchestrator hitl …` (the two CLI grammars are kept separate, so the shared parser forwards the remaining arguments verbatim). Also runnable standalone as `python -m orchestrator.hitl …` or via `tools/orchestrator-approvals`. Follows existing conventions (`--json`, `--db`, `--actor`, `--role`, error to stderr, non-zero exit).

```bash
python3 -m orchestrator.hitl [--db PATH] [--actor ID] [--role approver|agent|viewer]
                             [--workspace DIR] [--manifest PATH] [--json] COMMAND
# or
tools/orchestrator-approvals ...            # prefers .venv/bin/python
```

Global options precede the subcommand. Environment: `HITL_DB_PATH`, `ORCHESTRATOR_STATE_DIR`, `HITL_APPROVER_ID`, `HITL_APPROVER_ROLE`, `HITL_APPROVERS`, `MCP_MANIFEST`, `HITL_APPROVER_TOKEN`, `HITL_REQUESTER_TOKEN`, `HITL_READ_TOKEN`.

## Commands

| Command | Purpose |
|---|---|
| `list [--status --run --agent --limit --offset --order]` | list requests |
| `pending [--limit --offset]` | `orchestrator approvals pending` equivalent |
| `history [--limit --offset]` | decided requests |
| `show <approval_id>` | detail + audit + pauses |
| `approve <approval_id> [--reason]` | approve (authorized approver) |
| `reject <approval_id> [--reason]` | reject |
| `cancel <approval_id> [--reason]` | cancel |
| `request-changes <approval_id> --message …` | clarification, stays pending |
| `expire` | expire due pending |
| `audit <approval_id>` | audit trail |
| `create …` | create request (agent role; `--action-json` or `--action/--target/--category`) |
| `policy-check --action --target --category` | why approval is required |
| `authorize --approval-id --action --target --category …` | check HITL + governance requirement; exit 4 if not allowed |
| `serve --host --port …` | HTTP API + dashboard |

Suggested native aliases map cleanly: `orchestrator approvals list|pending|show|approve|reject|history` → `python3 -m orchestrator.hitl list|pending|show|approve|reject|history`. See `docs/hitl/patches/cli_approvals_registration.patch`.

## Authorization parity

CLI builds a `Principal` from `--actor`/`--role` (default actor `HITL_APPROVER_ID` or OS user, role `HITL_APPROVER_ROLE` or `approver`; a local operator with DB access is `authenticated=True`). It calls the **same `ApprovalService`** as the API, so:
- missing identity → error; role `agent`/`viewer` → cannot decide; `HITL_APPROVERS` allowlist enforced; self-approval forbidden; same validation, idempotency, expiry, audit.
- `approve`/`reject`/`cancel`/`request-changes` never execute the paused operation.
- exit codes: `0` ok, `2` validation/usage, `3` unauthorized, `4` not-found/conflict/expired/not-allowed, `130` interrupt.

## Examples

```bash
python3 -m orchestrator.hitl --actor system_architect --role agent create \
  --run-id TASK-20261129120000-ABCDEF --task-id T1 --agent system_architect \
  --type file_modification --description "Change shared contract" \
  --action file.modify --target src/types/index.ts --category file --risk high

python3 -m orchestrator.hitl --actor alice --role approver pending --json
python3 -m orchestrator.hitl --actor alice approve APR-... --reason "reviewed diff"
```

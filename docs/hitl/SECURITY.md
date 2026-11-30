# Security review

## What this subsystem must not break

The existing model is deny-by-default; identity from trusted orchestration; governance re-checked independently; fail-closed audit; no unrestricted shell; no arbitrary execution; no secret leakage; no self-approval. We preserve all of it and add a HITL layer. **We did not add any permission bypass.**

## Authorization model

- `Principal(actor, role, authenticated, source)`. `authenticated` set only by the transport boundary. Never inferred from payloads. `require_authenticated` + valid actor.
- Roles: `agent`, `viewer`, `approver`, `supervisor`, `admin`, `orchestrator_admin`, `orchestrator`. Decisions require `approver` family (`APPROVER_ROLES`). `orchestrator`/`admin` may create on behalf; still cannot decide unless approver.
- **Approver allowlist** `HITL_APPROVERS`. Empty = any authenticated approver; document deployments should set it.
- **Token scopes** `HITL_APPROVER_TOKEN` / `HITL_REQUESTER_TOKEN` / `HITL_READ_TOKEN`, constant-time `hmac.compare_digest`. Separate requester vs approver vs read. Secure default refuses to start without approver token. `allow_anonymous` dev-only, read-only, cannot decide.
- **Self-approval forbidden** (`actor == requesting_agent`). Also `agent_self_approval_forbidden` in existing interceptor, untouched.
- Requester may only request for itself unless orchestrator/admin.
- Cancellation restricted to requester/approver/orchestrator.
- `request_changes` requires approver.

## Core invariants

- `PENDING` only; terminal can't change; expired can't be approved; one durable decision; append-only audit; decision written in same tx as state change; failure rolls back.
- Repeated identical decision idempotent; conflicting rejected. No silent overwrite. Unique ids.
- `approval_id` validated. Unknown → `NotFound`. Missing identity → `401`. Unauthorized → `403`.
- **`ExecutionAuthorization.governance_required=True` always.** `authorize_execution` never calls tools. `ApprovalGate` never executes. API never executes. CLI never executes.
- Approval binding checked (`run_id`,`task_id`,`agent`,`action`,`category`,`target`, `expires_at`, `status=APPROVED`). Mismatch denied.
- Existing `intercept_request` re-checks manifest scope independently. `tests/test_hitl_governance.py` proves a HITL-approved action still DENIES under governance. No HITL code writes governance files or `mcp_audit.log` (tests redirect audit).

## Input validation

Strict field validation; enum checks; size limits; JSON-only; `Content-Length` cap; path normalization for policy matching; `..`/outside-workspace detection; static path confinement; no arbitrary execution from API. SQL is parameterized; no raw SQL from requests; no unrestricted DB access.

## Secrets

No secrets stored. Tokens env-only, not logged. `requested_action` retained but a requester can include sensitive data in `context`; **do not put secrets in approval payloads** (recommend referencing paths). Existing `redact` used by EventLog; HITL messages bounded. `mcp_audit.log` untouched.

## No destruction of history

No `DELETE`; no silent migration; no modifying `hitl_decisions`/`hitl_audit`. Approval cancellation is a state change, not deletion. No arbitrary process termination.

## Findings / notes

- No known exploitable gap in scope. Residual risks (documented, not silently ignored):
  1. `approver_token` is a shared secret; production should sit behind real SSO/OIDC in front of `_authenticate`. The seam is `Principal` + allowlist.
  2. `STORE` assumes a trusted local host; SQLite has no row-level security; protect the `approvals.db` file.
  3. Approval content (`requested_action`/`context`) is as trustworthy as the requesting agent; approvers should review; it is retained verbatim.
  4. Native orchestrator **must** connect `OrchestratorControlAdapter` and re-run governance; not wired (documented in `INTEGRATION.md`). `EXECUTION_RESUMED` is not emitted if `adapter.resume` rejects.
- No `eval`, `exec`, shell-out, template-from-user, or dynamic import of user data.

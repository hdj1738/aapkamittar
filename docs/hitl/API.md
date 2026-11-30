# HTTP API contract

Transport: stdlib `http.server.ThreadingHTTPServer`, no framework, no arbitrary execution. Base path `/api/approvals`.

## Authentication & authorization

- Bearer token required on all `/api/*` (except `GET /health`).
- Tokens (read from env, never logged):
  - `HITL_APPROVER_TOKEN` → role `approver` (read + create + decide + maintenance).
  - `HITL_REQUESTER_TOKEN` → role `agent` (read + create only; **cannot decide**).
  - `HITL_READ_TOKEN` → role `viewer` (read only).
- `X-Actor-Id` required on all `/api/*`; validated; identity is **not** taken from the request body. (Matches `trusted_orchestration_metadata`.)
- `HITL_APPROVERS` (comma-separated) → optional approver allowlist.
- **Self-approval forbidden.** Agent cannot approve/reject its own request; only requester/orchestrator/approver may cancel.
- `allow_anonymous` exists for localhost dev and **still cannot decide**; off by default; server refuses to start without an approver token.
- CORS off by default; `--cors-origin` allowlist optional.
- Body size limit (64 KiB); JSON object only; strict validation; no unrestricted DB access; no arbitrary execution; secret-shaped strings not logged.

## Endpoints

| Method | Path | Scope | Notes |
|---|---|---|---|
| GET | `/health` | none | `{ok, service, auth_required}` only |
| GET | `/api/approvals` | read | `?status&run_id&agent&limit&offset&order` |
| GET | `/api/approvals/pending` | read | `?limit&offset` |
| GET | `/api/approvals/history` | read | decided only; `?limit&offset` |
| GET | `/api/approvals/run/{run_id}` | read | `?limit&offset` |
| GET | `/api/approvals/{approval_id}` | read | `+ audit + pauses` |
| GET | `/api/approvals/{approval_id}/audit` | read | append-only audit trail |
| POST | `/api/approvals` | create | create request → `201` |
| POST | `/api/approvals/{approval_id}/approve` | **decide** | `{reason?,metadata?}` |
| POST | `/api/approvals/{approval_id}/reject` | **decide** | `{reason?,metadata?}` |
| POST | `/api/approvals/{approval_id}/cancel` | read + requester/approver | `{reason?,metadata?}` |
| POST | `/api/approvals/{approval_id}/request-changes` | **decide** | `{message}` (required) |
| POST | `/api/approvals/expire` | **decide** | expire due pending |
| GET | `/approvals`, `/`, `/approvals/*`, `/approvals.css`, `*.mjs` | none | standalone dashboard |

## Create request body

```json
{
  "run_id": "TASK-20261129120000-ABCDEF",
  "task_id": "T1",
  "requesting_agent": "system_architect",
  "approval_type": "file_modification",
  "description": "Why approval is needed",
  "requested_action": { "action": "file.modify", "category": "file", "target": "src/types/index.ts" },
  "risk_level": "high",
  "expires_in": 1800,
  "policy_key": "shared_contract_change",
  "context": {},
  "metadata": {},
  "dedupe_key": null,
  "dedupe": true
}
```

`requested_action` is retained verbatim; `expires_in` (1..2592000 s) or `expires_at` (future ISO-8601). Validation rejects unknown enums, malformed ids, oversized bodies, non-serialisable JSON, missing identity, unknown agents (can't create for another agent unless orchestrator).

## Response envelope

```json
{ "approval": {…}, "decision": {…}|null, "idempotent": false }
```
Lists: `{ "items": [...], "total": N, "limit": L, "offset": O, "has_more": bool }`.

## Errors

`{ "ok": false, "error": { "code", "message", "details" } }` with HTTP:
- `400` `validation_error`
- `401` `authentication_required` (missing/invalid token or actor)
- `403` `unauthorized`
- `404` `not_found` (invalid/unknown approval id)
- `409` `conflict` / `invalid_transition` (e.g. decide an already-decided request; repeated *different* decision)
- `410` `approval_expired`
- `500` `internal_error` / `persistence_failure`

Repeated **identical** decision → `200` `idempotent=true`. Repeated **different** decision → `409`.

## CORS / static

`--cors-origin`, `--static-dir`. Static paths are confined to the dashboard root; no directory traversal. The dashboard talks to the real API; no fabricated records.

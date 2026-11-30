# Approval dashboard

Independently owned, framework-agnostic feature module at `frontend/src/features/approvals/`. No shared dashboard page is rewritten; no build step; no npm dependency. Served by `orchestrator.hitl serve` at `/approvals`, or by any static server that also proxies `/api` + `/health` to the HITL API.

## Real data only

`api.mjs` issues real `fetch` calls to `GET/POST /api/approvals…`. No fabricated/mock records. Loading, error, and empty states are rendered. API-supplied strings are HTML-escaped.

## Connection

Token + actor entered in-session, kept in `sessionStorage` only, sent as `Authorization: Bearer …` + `X-Actor-Id`. Optional API base URL. Approver token required to decide.

## Views

- **Queue (Pending / All / History tabs):** Approval ID, associated run, requesting agent, requested operation, reason for escalation (description), risk level, time submitted, current status. Search filter, pagination, auto-refresh, keyboard select.
- **Details panel (selected request):** full description, requested-action summary (JSON), relevant context, risk explanation, associated run/task, requesting agent, previous decision, append-only audit trail, pause history.
- **Decision interface:** **Approve**, **Reject**, **Request clarification**, **Cancel**. Confirmation dialog with a reason field. **Explicit confirmation required for high-impact (`high`/`critical`) requests**: type `APPROVE` (or `APPROVE <id>` for critical). Self-requests are disabled. Disabled when not pending or lacking approver token.
- **History:** previous approvals, rejections, expirations, cancellations, decision timestamps, authorized decision-maker.

## Design

Dark-first (CSS variables; `data-theme="dark"`), responsive (`@media` 1080/720), clear status/risk badges, professional density, minimal motion (`prefers-reduced-motion`).

## Modules

`logic.mjs` (pure, testable), `render.mjs` (string renderers), `api.mjs` (`ApprovalsApi`), `approvals.mjs` (controller), `approvals.css`, `index.html`. Tests: `logic.test.mjs` via `node --test` (17 cases), also run from Python `tests/test_hitl_frontend.py`.

## Serve

```bash
HITL_APPROVER_TOKEN=… python3 -m orchestrator.hitl serve --port 8787
# http://127.0.0.1:8787/approvals
```

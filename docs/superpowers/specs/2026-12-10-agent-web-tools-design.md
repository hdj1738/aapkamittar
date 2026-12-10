# Design: agent-side web search and fetch

Date: 2026-12-10. The autonomy roadmap lists "no agent-side web-fetch tool
exists (a brain change, deliberately gated)" as a missing piece. The human
partner has now explicitly approved adding web search AND fetch, with standing
authority to proceed without per-step approvals.

## Intent

Let kit agents research external facts (current docs, error messages, API
references) inside the governed boundary: deny-by-default, audited, redacted,
bounded. This is a capability addition to the kit's tool surface, not a
loosening of governance.

## The mechanism

Two new governed tools, enforced through the existing interceptor path
(mcp_governance/manifest.json + interceptor), deny-by-default:

1. `web.search(query)` — keyless search via the DuckDuckGo HTML endpoint
   (no provider account exists in this kit; documented best-effort, parsed
   with stdlib html.parser). Returns title/URL/snippet list, capped at N
   results. A provider API key can be slotted later without an interface
   change (`WEB_SEARCH_PROVIDER` env: `ddg` default).
2. `web.fetch(url)` — stdlib urllib fetch with: scheme allowlist (http/https
   only), SSRF guard (reject private/loopback/link-local IPs and non-standard
   ports), timeout (default 10s), size cap (default 1MB), content-type
   allowlist (text/html, text/plain, application/json, text/markdown), and
   HTML→text extraction for stored/returned content.

Safety properties:
- **No secrets egress**: requests carry no kit credentials; the URL and query
  are the only user-controlled inputs, both logged through the audit trail.
- **Redaction**: fetched content passes `orchestrator.models.redact` before it
  is stored or shown to a model.
- **Role scoping**: manifest grants `web.search`/`web.fetch` to specific roles
  only (proposed: `product_manager` for research tasks; every other role
  denied by default). Granting a role requires a manifest change — the
  governed path, unchanged.
- **Kill switch**: `ORCHESTRATOR_WEB_TOOLS=0` disables both tools entirely.
- **Bounded storage**: fetched text is clipped (default 8k chars) before it
  enters any context or learning record.

## Non-goals

- No headless browser, no JS execution, no login/cookie flows, no POST-based
  interactions (read-only GET fetch and search).
- No new dependencies (stdlib only).
- No default-enable for any role: the ships with zero grants; grants are a
  human/architect decision through the manifest.

## Tests

- URL validation: private IPs, loopback, non-http schemes, bad ports rejected
- Size cap + timeout enforced (mock the HTTP layer)
- Content-type allowlist enforced; HTML extraction strips scripts/styles
- Redaction applied to fetched content containing credential-shaped strings
- Kill switch disables both tools
- Manifest: absent grants → interceptor denies; granted role → allow, audited
- Search parsing: DDG HTML shape parsed into title/url/snippet records
  (recorded fixture, no network in tests)
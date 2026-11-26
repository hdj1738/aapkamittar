# F-02 Audit Report — MCP Runtime Integration

> **⚠️ Point-in-time record — 2026-11-17.**
> This is a pre-implementation audit. It describes the system **as it was
> before** the F-02 work landed. The trusted launcher, proxy authentication and
> the proxy's MCP framing are all implemented now, and the interceptor is
> connected to the live runtime.
> **Current state:** `logbook.md` §B, [`SECURITY.md`](SECURITY.md),
> [`liverun.md`](../liverun.md) §7.
> **What changed since:** the launcher exists
> (`launcher/{daemon,session,credential,keygen}.py`, 29 tests), the proxy speaks
> both MCP framings, and a live run wrote files through the governed tool layer
> with `ALLOW` decisions in `mcp_audit.log`.

**Date:** 2026-11-17  
**Repository:** `/Users/jadiya/Downloads/cat/`  
**Status:** Pre-implementation audit  

## 1. Existing Architecture

### 1.1 Components

| Component | Path | Purpose |
|-----------|------|---------|
| Permission manifest | `mcp_governance/manifest.json` | F-01 populated 8-agent least-privilege policies |
| Interceptor engine | `mcp_governance/interceptor.py` | JSON-RPC permission evaluator; `_intercept()` is entry point |
| Tests | `tests/test_interceptor.py` | 74 passing unit tests |
| Validator | `validate_manifest.py` | 8 acceptance criteria, all passing |
| Permission matrix | `permission_matrix.json` | Source design for F-01 manifest |
| TypeScript contracts | `src/types/index.ts` | Shared contract for agent roles/tasks |
| LiteLLM config | `litellm/config.yaml` + related YAMLs | Model routing (NOT MCP-related) |
| Agent rules | `AGENTS.md`, `.clinerules/` | Multi-agent orchestration rules |

### 1.2 Interceptor Capabilities (already implemented)

The interceptor provides:

- **`_intercept(request, agent_role, ws_root, mf)`** — Core evaluation. Returns original request when allowed, or JSON-RPC 2.0 error when denied.
- **`intercept_request()`** — Public wrapper for `_intercept()`.
- **CLI entry point** — `python interceptor.py --agent <role> '<json>'`
- **Method-to-category mapping** — Maps MCP methods to permission categories.
- **Action derivation** — Policy action from method, never from untrusted params.
- **Default-deny** — Unknown agents, tools, permissions denied.
- **Path confinement** — Workspace boundary, `..` rejection, symlink/hard-link refusal.
- **Governance file protection** — Modification of governance paths requires approval.
- **Approval framework** — UUID-bound, single-use, TTL-limited, anti-self-approval.
- **Audit logging** — JSONL append with fsync, fail-closed on audit failure.
- **Secret redaction** — API keys, tokens, JWTs redacted in logs.

### 1.3 What the Interceptor Does NOT Do

| Missing | Detail |
|---------|--------|
| MCP transport | No stdio, HTTP, or SSE transport handling |
| Request forwarding | Does not forward allowed requests to any MCP server |
| Tool discovery | No `tools/list` filtering or proxying |
| Tool invocation proxy | No `tools/call` forwarding |
| Trusted identity channel | Identity from `--agent` CLI arg or `MCP_AGENT_ROLE` env var only |
| OpenCode integration | No OpenCode MCP server configuration exists |
| Process isolation | Runs in-process; no subprocess sandboxing |

## 2. Current Execution Flow

The interceptor is a **library/evaluator only**, not a runtime gateway. There is no MCP server in this repository. There is no OpenCode MCP configuration. There is no proxy between any agent and any MCP server.

**Current flow (conceptual only — no implementation exists):**

```
Agent / OpenCode
       |
       v  (no governed entry point)
MCP server (direct, ungoverned)
       |
       v
Response
```

**Bypass points:**
1. No governed MCP entry point exists — agents can connect to any MCP server directly.
2. No interceptor in the request path — `_intercept()` is never called automatically.
3. No trusted identity propagation — no mechanism to establish agent identity at the MCP transport layer.
4. No tool filtering — `tools/list` returns all tools from any server without governance filtering.

## 3. Security Gaps Identified

| Gap | Severity | Description |
|-----|----------|-------------|
| G-01 | Critical | No MCP proxy/gateway exists. The interceptor is not in any request path. |
| G-02 | Critical | No trusted agent identity mechanism at the transport layer. `MCP_AGENT_ROLE` env var can be set by any process. |
| G-03 | Critical | No tool discovery filtering. `tools/list` is not intercepted. |
| G-04 | High | No `tools/call` forwarding through the interceptor. |
| G-05 | Medium | No stdio/HTTP/SSE transport wrapper for MCP protocol. |
| G-06 | High | OpenCode has no MCP server configuration pointing to a governed entry point. |
| G-07 | Medium | No runtime verification path exists. |

## 4. Recommended Minimal Integration Approach

**Architecture:** A stdio-based MCP proxy/gateway that:

1. Starts the underlying MCP server as a subprocess.
2. Acts as the MCP server to the client (OpenCode/agent).
3. Forwards `initialize`, `notifications/initialized`, and `tools/list` through (with optional tool filtering).
4. Intercepts every `tools/call` request, evaluates it through `_intercept()`, and only forwards to the underlying server if permitted.
5. Returns the underlying server's response to the client.
6. Uses stderr for all diagnostics (never stdout, which carries MCP stdio messages).
7. Reads agent identity from `MCP_AGENT_ROLE` environment variable (set by the trusted orchestrator before launching the proxy).

**Trust boundary:** The orchestrator launches the proxy with `MCP_AGENT_ROLE` set to the specific agent. The proxy does not accept identity from the client — it comes from the process environment, which the orchestrator controls.

**Files to create:**
- `mcp_governance/mcp_proxy.py` — The stdio MCP proxy/gateway
- `tests/test_mcp_integration.py` — Integration tests with mock MCP server

**Files to modify:** None (existing interceptor, manifest, and tests remain unchanged).

## 5. Implementation Readiness

- F-01 manifest is populated and validated ✅
- Interceptor `_intercept()` is the single authoritative evaluation path ✅
- All 74 existing tests pass ✅
- No Python `mcp` package installed; must use stdlib only ✅
- No git repository — no Git diff available for change tracking ⚠️

**Ready to proceed to Phase B (design) and Phase C (implementation).**

## 6. Trusted Agent Identity Assessment

### Current identity mechanism

The proxy (`mcp_proxy.py`) reads identity exclusively from the `MCP_AGENT_ROLE` environment variable:

```python
def _resolve_agent_identity() -> Optional[str]:
    role = os.environ.get("MCP_AGENT_ROLE")
    if not isinstance(role, str) or not role.strip():
        return None
    return role.strip()
```

The role string is passed directly to `_intercept(request, agent_role=agent_role, ...)`. The interceptor's `_resolve_agent()` checks whether the role exists as a key in the manifest's `agents` dict. Unknown roles return `None`, causing `_intercept()` to deny the request.

### Trust boundary

| Identity source | Who controls it? | Can an agent modify it? | Trusted? |
|---|---|---|---|
| `MCP_AGENT_ROLE` env var | Process launcher (orchestrator intended) | **Yes** — any worker can set it before launching `mcp_proxy.py` | **NO** — unverified |
| JSON-RPC metadata | Client/agent | Yes | NO — untrusted |
| Tool arguments | Client/agent | Yes | NO — untrusted |
| Orchestrator assignment | Not implemented | N/A | Not implemented |
| Proxy process identity | Not isolated | N/A | Not implemented |

### Spoofing opportunities

1. **Direct proxy relaunch:** A frontend_engineer worker can run `MCP_AGENT_ROLE=orchestrator python mcp_proxy.py` and obtain orchestrator permissions. The proxy does not validate that the calling process is authorized to claim that role.
2. **No process binding:** Identity is not bound to a specific process, connection, or authenticated session. It is read once from the environment at startup and never re-validated.
3. **No identity change detection:** The proxy reads identity once at startup. If the environment variable is modified during the session (not possible within the same process, but possible by relaunching), there is no detection mechanism.

### Process isolation

All agents share the same operating-system account. There is no OS-level process isolation between agents. Any worker can:
- Read the proxy source code
- Launch their own instance of `mcp_proxy.py` with any `MCP_AGENT_ROLE` value
- Connect to the underlying MCP server directly (bypassing the proxy entirely)

### Recommended implementation

**Minimal fix:** Validate `MCP_AGENT_ROLE` against the 8 valid roles in the proxy. Reject unknown roles immediately with a clear error. This prevents accidental misconfiguration but does NOT prevent a determined worker from launching their own proxy with a different valid role.

**Architectural limitation:** Without a trusted launch mechanism (separate trusted process that sets `MCP_AGENT_ROLE` and prevents workers from launching their own proxies), strong identity security cannot be guaranteed. The environment variable is under the control of whoever launches the proxy process.

Detailed trusted-launch findings, threat analysis, solution comparison, and remaining identity limitations are documented in `TRUSTED_LAUNCH_ASSESSMENT.md`.



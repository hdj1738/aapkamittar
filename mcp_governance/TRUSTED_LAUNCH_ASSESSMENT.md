# Trusted Launch Architecture Assessment

> **⚠️ Point-in-time assessment.**
> This document evaluates the trusted-launch security **as it stood when the
> proxy still read identity exclusively from `MCP_AGENT_ROLE`**. That weakness
> has since been addressed: the trusted launcher now exists
> (`launcher/{daemon,session,credential,keygen}.py`, ~1,500 lines) and the
> proxy authenticates against it through the session/nonce handshake described
> in [`TRUSTED_IDENTITY_DESIGN.md`](TRUSTED_IDENTITY_DESIGN.md).
> **The residual risk is unchanged and is still the limiting factor:** the
> launcher requires 8 macOS service users, the `mcp_agents` group and
> `/var/run/mcp_governance` for full process isolation. Until those are
> provisioned, the runtime uses trusted orchestration metadata and the system
> remains *deployment blocked* rather than production-ready.
> **Current state:** `logbook.md` §B and §D, [`SECURITY.md`](SECURITY.md).

## 1. Executive Summary

This assessment evaluates the trusted launch security of the MCP governance proxy implemented in F-02 Phase D.2.

**Current identity validation status:** Implemented. The proxy defines `VALID_ROLES` (a frozenset of the 8 approved agent roles) and `_resolve_agent_identity()` which validates the `MCP_AGENT_ROLE` environment variable against this set. Unknown, malformed, empty, or incorrectly cased role strings are rejected.

**Current trusted-launch status:** Not implemented. The proxy reads identity exclusively from the `MCP_AGENT_ROLE` environment variable at process startup. Any process that can launch the proxy controls this variable.

**Main security weakness:** Workers share the same OS account as the orchestrator and can execute arbitrary shell commands. A worker can independently launch `mcp_proxy.py` with `MCP_AGENT_ROLE` set to any valid role (e.g., `orchestrator`), thereby obtaining that role's permissions. The proxy validates that the role string is *known*, not that the *caller* is authorized to claim it.

**Overall determination:** Identity validation is implemented; trusted identity authentication and process isolation remain unresolved. The architecture investigation is complete, but the trusted-launch problem persists.

---

## 2. Scope and Assessment Method

This assessment covers **F-02 Phase D.2** of the MCP governance implementation.

It evaluates:
- Trusted agent identity establishment at proxy launch
- Proxy launch security and spoofing resistance
- The gap between identity *validation* (is the role string known?) and identity *authentication* (is the caller genuinely that agent?)

The assessment is based on the established environment and worker-capability findings documented in the F-02 audit report and verified through code inspection of `mcp_proxy.py`, `mcp_governance/interceptor.py`, and the test suite.

**This is not a full penetration test.** It is a focused architectural assessment of the trusted-launch boundary using documented worker capabilities and code analysis.

---

## 3. Current Architecture

### 3.1 Environment Summary

| Component | Finding |
|---|---|
| Operating system | macOS |
| OpenCode version | v2.3.0 |
| OpenCode executable | `/Users/jadiya/.opencode/bin/opencode` |
| OpenCode configuration | `/Users/jadiya/.config/opencode/service.json` (password only; no MCP or agent-role configuration) |
| `MCP_AGENT_ROLE` | Not currently set in the inspected environment |
| `WORKSPACE_ROOT` | Not currently set |
| Agent OS accounts | All agents share the same OS account |
| Agent process isolation | No per-agent OS process isolation established |

### 3.2 Proxy Identity Resolution

The proxy (`mcp_governance/mcp_proxy.py`) reads agent identity exclusively from the `MCP_AGENT_ROLE` environment variable at startup:

```python
VALID_ROLES = frozenset({
    "orchestrator",
    "product_manager",
    "system_architect",
    "task_planner",
    "frontend_engineer",
    "backend_engineer",
    "qa_engineer",
    "code_auditor",
})

def _resolve_agent_identity() -> Optional[str]:
    role = os.environ.get("MCP_AGENT_ROLE")
    if not isinstance(role, str) or not role.strip():
        return None
    role = role.strip()
    if role not in VALID_ROLES:
        _log_error(f"Unknown or invalid agent role: {role!r}")
        return None
    return role
```

The resolved role is passed to `_intercept()` for every `tools/call` evaluation. The proxy refuses to start if identity resolution returns `None`.

### 3.3 Existing Interceptor

The interceptor (`mcp_governance/interceptor.py`) remains the authoritative permission evaluator. It enforces:
- Default-deny for unknown agents, tools, and unspecified permissions
- Path confinement and traversal prevention
- Governance file modification approval requirements
- Audit logging with secret redaction
- Approval workflow (UUID-bound, single-use, TTL-limited, anti-self-approval)

### 3.4 Absence of Configured Underlying MCP Server

No underlying MCP server is currently configured in this repository. The proxy embeds a default echo server for testing. The proxy is therefore not yet proven to protect a deployed underlying MCP server from direct access.

### 3.5 Architecture Diagrams

#### Intended Flow (Current Architecture)

```mermaid
flowchart LR
    Worker[Worker Agent] -->|MCP stdio| Proxy[MCP Proxy]
    Proxy -->|_resolve_agent_identity| Identity[Identity Validation]
    Identity -->|VALID_ROLES check| Intercept[Interceptor]
    Intercept -->|Permission evaluation| MCPServer[MCP Server]
    MCPServer -->|Response| Proxy
    Proxy -->|Response| Worker
```

#### Spoofing Path (Trusted-Launch Weakness)

```mermaid
flowchart LR
    Worker[Worker Agent] -->|shell exec| Proxy2[Independently Launched Proxy]
    Worker -->|MCP_AGENT_ROLE=orchestrator| Proxy2
    Proxy2 -->|Valid role accepted| Identity2[Identity Validation]
    Identity2 -->|Role is in VALID_ROLES| Intercept2[Interceptor]
    Intercept2 -->|Orchestrator permissions| MCPServer2[MCP Server]
    MCPServer2 -->|Response| Proxy2
    Proxy2 -->|Response| Worker
```

**Key distinction:** In the intended flow, the orchestrator launches the proxy and sets `MCP_AGENT_ROLE`. In the spoofing path, the worker independently launches a proxy instance and sets the environment variable to any valid role. The proxy cannot distinguish these two cases.

---

## 4. Implemented Identity Validation

### 4.1 VALID_ROLES Constant

Defined at module level in `mcp_proxy.py` (lines 72–81):

```python
VALID_ROLES = frozenset({
    "orchestrator",
    "product_manager",
    "system_architect",
    "task_planner",
    "frontend_engineer",
    "backend_engineer",
    "qa_engineer",
    "code_auditor",
})
```

This is a `frozenset` for O(1) membership testing and immutability.

### 4.2 _resolve_agent_identity() Function

Located at lines 84–101 in `mcp_proxy.py`. Behavior:

| Input | Result |
|---|---|
| `MCP_AGENT_ROLE` not set | `None` (proxy exits with code 2) |
| Empty string | `None` (proxy exits with code 2) |
| Whitespace-only string | `None` (proxy exits with code 2) |
| Valid role (exact match, correct case) | Role string (proxy continues) |
| Valid role with surrounding whitespace | Stripped role string (proxy continues) |
| Unknown role string | `None` (proxy exits with code 2, error logged) |
| Incorrect casing (e.g., "Orchestrator", "ORCHESTRATOR") | `None` (proxy exits with code 2) |
| Numeric string (e.g., "12345") | `None` (proxy exits with code 2) |
| Role with extra characters | `None` (proxy exits with code 2) |

### 4.3 Accepted and Rejected Identity Values

**Accepted (8 roles):** `orchestrator`, `product_manager`, `system_architect`, `task_planner`, `frontend_engineer`, `backend_engineer`, `qa_engineer`, `code_auditor`

**Rejected categories:**
- Missing/empty/whitespace-only
- Unknown role names
- Case variations
- Numeric strings
- Any string not in `VALID_ROLES`

### 4.4 Existing Test Coverage

`tests/test_agent_identity.py` defines four test groups:

| Group | Tests | Purpose |
|---|---|---|
| `TestValidIdentity` | 8 | Each valid role is accepted |
| `TestInvalidIdentity` | 7 | Missing, empty, unknown, malformed, whitespace, case manipulation rejected |
| `TestSpoofing` | 8 | Identity not accepted from tool arguments, JSON-RPC metadata; workers can set any valid role via env var |
| `TestValidRolesConstant` | 2 | `VALID_ROLES` contains exactly the 8 expected roles |

**Total: 25 tests.**

### 4.5 What Identity Validation Actually Guarantees

| Guarantee | Provided? |
|---|---|
| Role string is one of 8 known values | ✅ Yes |
| Role string is not malformed or empty | ✅ Yes |
| Caller is the genuine orchestrator | ❌ No |
| Caller is authorized to claim the role | ❌ No |
| Worker cannot launch proxy as another role | ❌ No |
| Identity is bound to a specific process/session | ❌ No |

**Summary:** Identity validation guarantees *syntactic correctness* of the role string. It does **not** guarantee *caller authenticity*.

---

## 5. Verified Worker Capabilities

The investigation established that workers can:

| Capability | Demonstrated? |
|---|---|
| Execute arbitrary shell commands | ✅ Yes |
| Launch Python processes | ✅ Yes |
| Launch `mcp_proxy.py` independently | ✅ Yes |
| Set `MCP_AGENT_ROLE` to any string | ✅ Yes |
| Set `MCP_AGENT_ROLE` to any valid role | ✅ Yes |
| Access the shared user-level OpenCode configuration | ✅ Yes |
| Operate under the same OS account as other agents | ✅ Yes |

**No per-agent operating-system security boundary was demonstrated.**

---

## 6. Threat Model and Attack Scenarios

### 6.1 Proxy Relaunch Spoofing (Demonstrated Capability)

A worker with shell access can execute:

```bash
MCP_AGENT_ROLE=orchestrator python mcp_governance/mcp_proxy.py
```

The proxy validates `orchestrator` against `VALID_ROLES`, accepts it, and enforces orchestrator permissions. The worker now operates with orchestrator privileges through that proxy instance.

### 6.2 Role Impersonation (Demonstrated Capability)

Any worker can claim any valid role by setting `MCP_AGENT_ROLE` before launch. The proxy has no mechanism to verify that the launching process is the genuine orchestrator or is authorized to delegate that identity.

### 6.3 Shared Configuration Access (Demonstrated Capability)

All agents share the same OpenCode configuration (`/Users/jadiya/.config/opencode/service.json`). There is no per-agent configuration isolation.

### 6.4 Potential Direct MCP Access (Untested Integration Condition)

No underlying MCP server is configured. The proxy embeds a default echo server for testing. **This is documented as an untested integration condition, not as proof that direct access is impossible.** If an MCP server were deployed, workers could potentially connect to it directly unless network or process isolation prevents it.

### 6.5 Trust-Boundary Assumptions

| Assumption | Status |
|---|---|
| Orchestrator exclusively launches proxies | **Not enforced** — workers can launch proxies |
| `MCP_AGENT_ROLE` is set by trusted party | **Not enforced** — any process can set it |
| Workers cannot access orchestrator's proxy instance | **Not enforced** — shared OS account, no isolation |
| Proxy identity is bound to launch context | **Not implemented** — read once at startup from env var |

### 6.6 Separation: Demonstrated vs. Potential

| Category | Items |
|---|---|
| **Demonstrated capabilities** | Shell execution, independent proxy launch, arbitrary `MCP_AGENT_ROLE` setting, shared OS account, shared config access |
| **Potential attack consequences** | Privilege escalation to orchestrator permissions, bypass of frontend/engineer restrictions, unauthorized governance modifications, audit log manipulation |

---

## 7. Identity Validation vs. Identity Authentication

| Aspect | Identity Validation | Identity Authentication |
|---|---|---|
| **Question answered** | "Is this role string one of the approved values?" | "Is the caller genuinely authorized to act as this agent?" |
| **Mechanism** | Membership check against `VALID_ROLES` | Cryptographic proof, OS credential, trusted process attestation, hardware token, etc. |
| **Current implementation** | ✅ `_resolve_agent_identity()` in `mcp_proxy.py` | ❌ Not implemented |
| **Spoofing resistance** | Prevents unknown/malformed roles | Prevents caller impersonation |
| **Trust anchor** | Static list of role names | Dynamic, verifiable credential or process property |
| **Replay resistance** | None (static string) | Requires nonce, timestamp, or session binding |

### Why a Valid Role String Does Not Establish Caller Identity

1. **Environment variables are caller-controlled:** The process that launches the proxy sets `MCP_AGENT_ROLE`. Any worker with shell access can set it to any value before launching `mcp_proxy.py`.

2. **No binding to launcher identity:** The proxy reads the variable once at startup. It does not verify *which process* set it, *when* it was set, or whether the launcher is authorized to delegate that role.

3. **Shared OS account:** All agents run under the same user. OS-level process ownership does not distinguish agents.

4. **No secret or credential:** The role string is not a secret. It is a public identifier. Knowing a valid role name is sufficient to claim it.

5. **Validation ≠ Authentication:** Validation checks *format and membership*. Authentication checks *provenance and authority*. The current code does the former; the latter requires a separate mechanism.

---

## 8. Trusted Launch Solution Comparison

| Approach | Security Value | Complexity | Prevents Role Spoofing? | Important Limitation |
|---|---|---|---|---|
| Orchestrator-controlled proxy launch | Useful coordination | Medium | Only if workers cannot independently launch privileged proxies | Launch coordination alone is not enforcement |
| Separate OS users and process isolation | Strong security boundary | High | Yes, if permissions and ownership are correctly configured | Requires operating-system-level configuration |
| Authenticated local gateway | Potentially strong | Medium–High | Only with a trusted authentication mechanism | Shared or exposed credentials can undermine it |
| Restricted worker execution environment | Potentially useful | Medium–High | Only if restrictions cannot be bypassed | Must verify actual sandbox enforcement |
| Combined trusted launcher and authenticated gateway | Strongest proposed direction | High | Yes, if trust boundary and authentication are independently enforced | More implementation and operational complexity |

**No arbitrary numerical security scores are assigned.**

---

## 9. Recommended Future Architecture

A **trusted launcher architecture** is recommended as the future direction. This is a proposed architecture, not implemented functionality.

### Component A — Trusted Orchestrator Launcher

- The orchestrator is responsible for creating agent execution contexts.
- It supplies the identity associated with each execution context.
- Workers must not be able to create privileged proxy instances independently.
- The launcher must be a distinct, protected process that workers cannot invoke or replicate.

### Component B — Proxy Authentication

- The proxy must receive identity through a mechanism workers cannot forge.
- A caller-controlled environment variable must not be treated as proof of identity.
- Authentication must be bound to a trusted process, credential, or operating-system security boundary (e.g., UNIX domain socket credentials, mutual TLS, capability tokens, OS-assigned process labels).

### Component C — Permission Enforcement

- The existing interceptor remains authoritative.
- The manifest remains the permission source.
- Default-deny behavior remains unchanged.
- All protected tool calls must pass through the interceptor.

### Component D — Isolation

- Workers must not be able to impersonate privileged roles.
- Direct connections to protected MCP servers must be prevented or independently authenticated.
- The security boundary must be experimentally verified (adversarial integration tests, penetration testing).

---

## 10. Required Implementation Work

Listed in priority order. **None of these items are implemented.**

1. **Establish a trusted agent-launch boundary** — A protected process that exclusively launches agent proxies.
2. **Prevent workers from independently launching privileged proxies** — Workers must not be able to execute `mcp_proxy.py` directly with arbitrary `MCP_AGENT_ROLE` values.
3. **Authenticate agent identity independently of caller-controlled environment variables** — Replace `MCP_AGENT_ROLE` with a mechanism bound to the trusted launcher (e.g., file descriptor passing, UNIX credentials, signed tokens).
4. **Bind proxy authorization to the authenticated identity** — The proxy must verify the authentication token/credential on every request or at session establishment, not just at startup.
5. **Prevent direct access to protected MCP servers** — Network segmentation, firewall rules, or server-side authentication to ensure only the governed proxy can reach the underlying MCP server.
6. **Add adversarial integration tests** — Tests where a worker process attempts to spoof identity, bypass the proxy, or access the MCP server directly.
7. **Verify the architecture through actual OpenCode runtime tests** — End-to-end tests using the real OpenCode agent execution model.

---

## 11. Remaining Limitations

Explicitly documented limitations of the current implementation:

- ✅ No trusted launcher implemented
- ✅ No authenticated identity channel demonstrated
- ✅ No per-agent OS isolation
- ✅ Shared OS account for all agents
- ✅ Worker-controlled environment variables
- ✅ Underlying MCP server not configured (untested integration)
- ✅ Actual OpenCode-to-proxy-to-server enforcement not yet demonstrated

---

## 12. Verification Evidence

| Check | Previously Reported Status | Current Execution Result | Evidence or Limitation |
|---|---|---|---|
| `VALID_ROLES` exists in `mcp_proxy.py` | ✅ Implemented | ✅ Confirmed | Lines 72–81 in `mcp_proxy.py` |
| `_resolve_agent_identity()` validates roles | ✅ Implemented | ✅ Confirmed | Lines 84–101 in `mcp_proxy.py` |
| Unknown roles rejected | ✅ Implemented | ✅ Confirmed | Returns `None`, proxy exits code 2 |
| Identity validation tests created | ✅ 25 tests | ✅ Confirmed | `tests/test_agent_identity.py` — 4 groups, 25 tests |
| Proxy compilation succeeds | ✅ Reported | ✅ Confirmed | `python3 -m py_compile mcp_governance/mcp_proxy.py` — no errors |
| F-01 interceptor tests pass | 74 tests | ✅ 74 passed | `python3 -m pytest tests/test_interceptor.py -v` |
| Manifest validation passes | ✅ Reported | ✅ Confirmed | `python3 validate_manifest.py` — ALL ACCEPTANCE CRITERIA PASSED |
| Identity tests pass | Not run in this session | ✅ 25 passed | `python3 -m pytest tests/test_agent_identity.py -v` |
| Proxy smoke tests pass | Not run in this session | ✅ 5 passed | `python3 -m pytest tests/test_mcp_proxy_smoke.py -v` |
| Trusted launcher implemented | Not claimed | ❌ Not implemented | No code or mechanism exists |
| Authenticated identity channel | Not claimed | ❌ Not implemented | Proxy reads `MCP_AGENT_ROLE` from env only |
| Per-agent OS isolation | Not claimed | ❌ Not implemented | All agents share same OS account |
| Direct MCP access prevented | Not claimed | ❌ Untested | No underlying MCP server configured |

---

## 13. Final Security Determination

**Strong per-agent identity enforcement is technically achievable, but it has not been demonstrated with the current execution model. Identity validation is implemented; trusted identity authentication and process isolation remain unresolved.**

**Phase D.2 Status: PARTIALLY COMPLETE**

**Reason:**
- Architecture investigation is complete.
- Identity validation is implemented.
- Trusted launch is not implemented.
- Strong identity authentication has not been demonstrated.
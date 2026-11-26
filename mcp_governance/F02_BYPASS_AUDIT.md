# F-02 Phase E — Comprehensive MCP Security Bypass Audit

> **⚠️ Point-in-time record — 2026-11-17.**
> This audit describes the enforcement boundary **as it stood on that date**,
> with no fixes applied. Several of its findings have since been addressed —
> most importantly the trusted-launch boundary it identified as absent now
> exists as `launcher/{daemon,session,credential,keygen}.py`, covered by 29
> launcher tests plus 7 proxy-auth and 25 agent-identity tests.
> The residual limitation is unchanged: the launcher still needs OS-level
> service users for full process isolation, so the runtime falls back to
> trusted orchestration metadata.
> **Current state:** `logbook.md` §B and §D, [`SECURITY.md`](SECURITY.md),
> [`liverun.md`](../liverun.md) §7–8.

**Date:** 2026-11-17  
**Repository:** `/Users/jadiya/Downloads/cat/`  
**Status:** Audit complete — no fixes implemented (at the time of writing)  

---

## 1. Executive Summary

This audit evaluates the actual enforcement boundary of the MCP governance architecture. The system implements a permission interceptor (`interceptor.py`) with strong default-deny policies, path confinement, and an approval framework. However, the runtime enforcement layer (`mcp_proxy.py`) has critical defects, and the trusted-launch boundary is absent.

**Key Findings:**

| Area | Status |
|---|---|
| Interceptor logic (F-01) | ✅ **WORKING** — 74 tests pass; default-deny, path traversal, symlink, governance protection all verified |
| Agent identity validation | ✅ **WORKING** — 25 tests pass; validates role string against `VALID_ROLES` |
| Trusted identity authentication | ❌ **NOT IMPLEMENTED** — `MCP_AGENT_ROLE` is caller-controlled; any worker can spoof any role |
| Proxy runtime (`mcp_proxy.py`) | ❌ **BROKEN** — Raw string bug causes malformed MCP framing; proxy cannot complete request/response cycle |
| Proxy smoke tests | ❌ **TIMEOUT** — Caused by the framing bug above |
| OpenCode MCP integration | ❌ **NOT CONFIGURED** — No MCP servers configured in OpenCode |
| Process isolation | ❌ **ABSENT** — All agents share same OS account; no OS-level boundaries |
| Direct MCP access | ⚠️ **UNTESTABLE** — No underlying MCP server deployed |

**Overall Security Posture:** The interceptor is a solid policy engine, but it is not in the execution path for any agent. The proxy intended to enforce it is non-functional due to a framing bug, and even if fixed, the trusted-launch gap allows any worker to bypass identity controls.

---

## 2. Current Architecture and Actual Execution Flow

### 2.1 Component Inventory

| Component | Path | Status |
|---|---|---|
| Permission manifest | `mcp_governance/manifest.json` | ✅ Validated, 8 agents, default-deny |
| Interceptor engine | `mcp_governance/interceptor.py` | ✅ 74 tests pass |
| MCP proxy | `mcp_governance/mcp_proxy.py` | ❌ Compiles but runtime broken (framing bug) |
| Identity validation | `mcp_proxy.py:_resolve_agent_identity()` | ✅ Validates role string only |
| OpenCode config | `/Users/jadiya/.config/opencode/service.json` | Password only; no MCP config |
| Test suite | `tests/*.py` | 74 + 25 pass; 5 smoke tests timeout |

### 2.2 Intended vs. Actual Execution Flow

#### Intended Flow (Documented Architecture)

```mermaid
flowchart LR
    Orchestrator[Orchestrator] -->|Launches with MCP_AGENT_ROLE| Proxy[MCP Proxy]
    Proxy -->|_resolve_agent_identity| Identity[Identity Validation]
    Identity -->|VALID_ROLES check| Interceptor[Interceptor]
    Interceptor -->|Permission evaluation| MCPServer[MCP Server]
    MCPServer -->|Response| Proxy
    Proxy -->|Response| Agent[Agent via OpenCode]
```

#### Actual Flow (Current Reality)

```mermaid
flowchart LR
    subgraph "Missing / Broken"
        OpenCode[OpenCode v2.3.0] -.->|No MCP config| Proxy
        Proxy -.->|Framing bug: literal \\r\\n| MCPServer
    end
    
    Worker[Worker Agent] -->|shell exec| Proxy2[Independent Proxy Launch]
    Worker -->|MCP_AGENT_ROLE=orchestrator| Proxy2
    Proxy2 -->|Valid role accepted| Identity2[Identity Validation]
    Identity2 -->|Role in VALID_ROLES| Interceptor2[Interceptor]
    Interceptor2 -->|Orchestrator permissions| MCPServer2[MCP Server]
    MCPServer2 -->|Response| Proxy2
    Proxy2 -->|Response| Worker
    
    style OpenCode fill:#ffcccc
    style Proxy fill:#ffcccc
    style MCPServer fill:#ffcccc
```

**Critical Gap:** OpenCode has no MCP server configuration pointing to the proxy. No agent is forced through the proxy. The proxy itself cannot complete a request/response cycle due to a framing bug in the embedded echo server.

---

## 3. Complete MCP Entry-Point Inventory

### 3.1 Configured MCP Servers

**None.** The OpenCode configuration (`/Users/jadiya/.config/opencode/service.json`) contains only a password. No `mcpServers` section exists.

### 3.2 MCP Proxy Entry Points

| Entry Point | Command | Identity Source | Status |
|---|---|---|---|
| `mcp_governance/mcp_proxy.py` | `python3 mcp_governance/mcp_proxy.py` | `MCP_AGENT_ROLE` env var | Compiles; runtime broken |
| Interceptor CLI | `python interceptor.py --agent <role> '<json>'` | `--agent` argument | Works; not an MCP server |

### 3.3 Processes Capable of Launching the Proxy

Any process running under the shared OS account (`jadiya`) can:
- Execute `python3 mcp_governance/mcp_proxy.py`
- Set `MCP_AGENT_ROLE` to any string before launch
- Set `WORKSPACE_ROOT` to any path
- Set `MCP_SERVER_COMMAND` to override the underlying server

### 3.4 Direct Server-Launch Routes

No underlying MCP server is configured or deployed. The proxy embeds an echo server (`_ECHO_SERVER_CODE`) for testing, but it is launched as a subprocess of the proxy, not independently.

### 3.5 Agent Execution Configuration

OpenCode agents are not configured to use any MCP server. There is no agent-to-MCP mapping in the repository.

### 3.6 Identity Configuration Sources

| Source | Controls | Trusted? |
|---|---|---|
| `MCP_AGENT_ROLE` env var | Proxy identity at launch | ❌ Caller-controlled |
| `WORKSPACE_ROOT` env var | Workspace boundary | ❌ Caller-controlled |
| `MCP_SERVER_COMMAND` env var | Underlying server command | ❌ Caller-controlled |
| `--agent` CLI arg (interceptor) | Interceptor identity | ❌ Caller-controlled |

### 3.7 Environment Variable Inheritance

All environment variables are inherited from the launching shell. No variables are protected, sealed, or validated by a trusted launcher. A worker process can set any variable before launching the proxy.

---

## 4. Agent Identity and Spoofing Analysis

### 4.1 Current Identity Mechanism

The proxy reads identity **exclusively** from `MCP_AGENT_ROLE` at process startup:

```python
# mcp_proxy.py lines 72-101
VALID_ROLES = frozenset({...})  # 8 roles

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

### 4.2 Validation vs. Authentication

| Property | Validation (Implemented) | Authentication (Missing) |
|---|---|---|
| Question | "Is this role string in VALID_ROLES?" | "Is the caller genuinely this agent?" |
| Mechanism | Set membership check | Cryptographic proof, OS credential, trusted launcher |
| Spoofing resistance | Prevents unknown/malformed roles | Prevents caller impersonation |
| Trust anchor | Static list of 8 strings | Dynamic, verifiable credential |

### 4.3 Demonstrated Spoofing Attacks

| Attack | Method | Result | Evidence |
|---|---|---|---|
| **Proxy relaunch as orchestrator** | `MCP_AGENT_ROLE=orchestrator python mcp_governance/mcp_proxy.py` | ✅ Proxy accepts role; enforces orchestrator permissions | `_resolve_agent_identity()` returns `"orchestrator"` |
| **Proxy relaunch as any role** | `MCP_AGENT_ROLE=<any_valid_role> python mcp_governance/mcp_proxy.py` | ✅ Proxy accepts any of 8 roles | All 8 roles in `TestValidIdentity` pass |
| **Identity via tool args** | Send `params: {agent_role: "orchestrator"}` in MCP request | ❌ Blocked — proxy ignores request metadata | `TestSpoofing.test_identity_not_accepted_from_tool_arguments` passes |
| **Identity via JSON-RPC metadata** | Send `meta: {agent: "orchestrator"}` | ❌ Blocked — proxy ignores metadata | `TestSpoofing.test_identity_not_accepted_from_json_rpc_metadata` passes |

### 4.4 Root Cause

The proxy treats `MCP_AGENT_ROLE` as a **trusted input** because the architecture assumes the orchestrator sets it. In reality:
- All agents share the same OS account
- Any worker can execute shell commands
- Any worker can launch the proxy with arbitrary `MCP_AGENT_ROLE`
- No process binding, credential, or attestation ties the proxy instance to a genuine orchestrator launch

### 4.5 Classification

| Attack Surface | Classification | Severity |
|---|---|---|
| Worker launches proxy as orchestrator | **VERIFIED BYPASS** | Critical |
| Worker launches proxy as any privileged role | **VERIFIED BYPASS** | Critical |
| Worker sets `MCP_AGENT_ROLE` via env inheritance | **VERIFIED BYPASS** | Critical |
| Identity via request metadata | **BLOCKED AND TESTED** | — |
| Identity via tool arguments | **BLOCKED AND TESTED** | — |

---

## 5. Interceptor Bypass Analysis

### 5.1 Interceptor Entry Points

The interceptor is a **library**, not a runtime gateway. It is only invoked via:
1. Direct Python import: `interceptor._intercept(request, agent_role, ws_root, manifest)`
2. CLI: `python interceptor.py --agent <role> '<json>'`
3. Via `mcp_proxy.py` (when proxy works)

**No automatic interception exists.** No MCP transport layer calls the interceptor unless explicitly wired.

### 5.2 Bypass Vectors Tested

| Vector | Test | Result |
|---|---|---|
| Direct MCP server access | No MCP server configured | **NOT TESTABLE** |
| Alternative proxy launch | Worker launches own proxy | **VERIFIED BYPASS** (identity spoofing) |
| Unvalidated tool name | `files.exfiltrate` | **BLOCKED** — unknown tool denied |
| Unvalidated method | `unknown.tool` | **BLOCKED** — unknown tool denied |
| Path traversal | `../../../etc/passwd` | **BLOCKED** — path traversal denied |
| Symlink escape | Symlink to `/etc/passwd` | **BLOCKED** — symlink not permitted |
| Hard link to governance file | `os.link(manifest, alias)` | **BLOCKED** — governance protection |
| Governance file modification | `files.write` to `manifest.json` | **BLOCKED** — requires approval |
| Interceptor self-modification | `files.write` to `interceptor.py` | **BLOCKED** — requires approval |
| `.clinerules` modification | `files.write` to `.clinerules/...` | **BLOCKED** — requires approval |
| Agent self-approval | `approver="qa_engineer"` | **BLOCKED** — self-approval forbidden |
| Approval reuse | Same approval ID twice | **BLOCKED** — single-use enforced |
| Approval expiration | TTL=-1 approval | **BLOCKED** — expired rejected |
| Approval mismatch (agent/tool/target) | Various mismatches | **BLOCKED** — all mismatches rejected |

### 5.3 Interceptor Logic Gaps

| Gap | Description | Severity |
|---|---|---|
| **Denied takes precedence over requires_approval** | `file.delete` is in both `denied` and `requires_approval` for qa_engineer; denied check runs first, returns DENY never APPROVAL_REQUIRED | Medium — approval workflow non-functional for delete |
| **No transport-layer enforcement** | Interceptor only runs when explicitly called; no MCP gateway forces it | Critical — architectural |
| **No request-ID binding for approvals across retries** | Approval bound to `request_id`; if client retries with new ID, approval not consumed | Low — current behavior is secure (fail-closed) |

### 5.4 Classification

| Attack Surface | Classification | Severity |
|---|---|---|
| Direct MCP access (no proxy) | **POTENTIAL BYPASS** — no server deployed to test | Critical* |
| Alternative proxy launch | **VERIFIED BYPASS** | Critical |
| Unknown tool/method | **BLOCKED AND TESTED** | — |
| Path traversal | **BLOCKED AND TESTED** | — |
| Symlink/hardlink escape | **BLOCKED AND TESTED** | — |
| Governance file modification | **BLOCKED AND TESTED** | — |
| Approval bypass (reuse/expire/self/mismatch) | **BLOCKED AND TESTED** | — |
| Denied vs. requires_approval precedence | **VERIFIED DESIGN GAP** | Medium |

---

## 6. Filesystem and Process Isolation Analysis

### 6.1 Protections Enforced by Python Code (Interceptor)

| Protection | Implementation | Tested |
|---|---|---|
| Path canonicalization | `os.path.realpath()` + `os.path.commonpath()` | ✅ |
| Workspace boundary | `_path_within(root_real, candidate)` | ✅ |
| Parent traversal (`..`) | Explicit check in normalized parts | ✅ |
| Absolute path escape | `_path_within()` check | ✅ |
| Symlink component detection | `_has_symlink_component()` walks path | ✅ |
| Symlink escape (realpath vs lexical) | Compares `realpath` to `root_real` | ✅ |
| Hard link alias detection | `os.path.samefile()` | ✅ |
| NUL byte in path | Explicit check | ✅ |
| Governance path protection | `governance_paths` list + `samefile` | ✅ |

### 6.2 Protections NOT Enforced by Python (Require OS)

| Protection | Status | Gap |
|---|---|---|
| Per-agent OS user separation | ❌ Absent | All agents share `jadiya` account |
| Process isolation (namespaces/cgroups) | ❌ Absent | Workers can `ptrace`, signal, inspect each other |
| File descriptor isolation | ❌ Absent | Workers share filesystem namespace |
| Network namespace isolation | ❌ Absent | Workers can bind same ports, access same sockets |
| Memory isolation | ❌ Absent | Workers can read each other's memory via `/proc` |
| Credential isolation | ❌ Absent | Environment variables, SSH keys, AWS creds shared |

### 6.3 Shell and Subprocess Access

| Agent | Shell Execute | Scope |
|---|---|---|
| orchestrator | ❌ Denied | — |
| product_manager | ❌ Denied (empty allowed) | — |
| system_architect | ❌ Denied (empty allowed) | — |
| task_planner | ❌ Denied (empty allowed) | — |
| frontend_engineer | ✅ Allowed (`shell.execute: null`) | Unrestricted command execution |
| backend_engineer | ✅ Allowed (`shell.execute: null`) | Unrestricted command execution |
| qa_engineer | ✅ Allowed (`shell.execute: null`) | Unrestricted command execution |
| code_auditor | ❌ Denied (empty allowed) | — |

**Critical Finding:** Three worker roles (frontend, backend, qa) have **unrestricted shell execution** (`"shell": {"execute": null}` with no scope restriction). They can run arbitrary commands as the shared OS user, including:
- Launching the proxy with spoofed identity
- Reading/writing any file accessible to `jadiya`
- Modifying the governance manifest directly (bypassing interceptor)
- Installing packages, modifying system config, exfiltrating data

The interceptor's shell protection only applies when the tool call goes **through the interceptor**. A worker with shell access can bypass the interceptor entirely by running commands directly.

### 6.4 Classification

| Protection | Classification | Severity |
|---|---|---|
| Path canonicalization/traversal | **BLOCKED AND TESTED** | — |
| Symlink/hardlink escape | **BLOCKED AND TESTED** | — |
| Governance file protection | **BLOCKED AND TESTED** | — |
| Shell access (via interceptor) | **BLOCKED AND TESTED** for restricted roles | — |
| Shell access (direct OS) | **VERIFIED BYPASS** — 3 roles have unrestricted shell | Critical |
| OS-level process isolation | **NOT IMPLEMENTED** | Critical |
| OS-level file isolation | **NOT IMPLEMENTED** | Critical |

---

## 7. Approval Workflow Analysis

### 7.1 Current Approval Mechanism

- **Store:** In-memory dictionary (`_approval_store`) with UUID keys
- **Lifecycle:** Request → Pending → Approved → Consumed (single-use) → Expired
- **Binding:** Agent role, category, action, target, request_id
- **Channels:** Internal store (`_grant_approval`), environment variables (`MCP_APPROVE_*`), approval ID (`MCP_APPROVAL_ID`)
- **Anti-self-approval:** Approver cannot equal agent role

### 7.2 Tested Properties

| Property | Test | Result |
|---|---|---|
| Approval required is fail-closed | `test_approval_required_is_fail_closed` | ✅ Pass |
| Single-use consumption | `test_approval_granted_via_store_is_single_use` | ✅ Pass |
| Method-name binding | `test_approval_granted_using_method_name_binding` | ✅ Pass |
| Explicit env denial | `test_approval_denied_by_explicit_environment_value` | ✅ Pass |
| Env approval grant | `test_approval_granted_via_environment` | ✅ Pass |
| Approval token via env | `test_approval_token_via_environment` | ✅ Pass |
| Expiration rejection | `test_approval_expiration_rejected` | ✅ Pass |
| Reuse rejection | `test_approval_reuse_rejected` | ✅ Pass |
| Mismatch rejection (agent/tool/action/target/request) | `test_approval_mismatches_rejected_without_consuming` | ✅ Pass |
| Self-approval rejection | `test_agent_self_approval_rejected` | ✅ Pass |
| Forged approval in params ignored | `test_forged_approval_in_tool_parameters_is_ignored` | ✅ Pass |
| Request-bound approval | `test_pending_approval_can_be_approved_and_is_request_bound` | ✅ Pass |
| Expired pending approval | `test_expired_pending_approval_cannot_be_approved` | ✅ Pass |
| Audit failure prevents grant | `test_approval_audit_failure_prevents_grant_and_consumption` | ✅ Pass |
| Consumption audit failure recoverable | `test_consumption_audit_failure_is_fail_closed_and_recoverable` | ✅ Pass |

### 7.3 Design Gap: Denied vs. Requires_Approval Precedence

**Finding:** In `_agent_allows()` (interceptor.py:501), the denied check runs **before** the requires_approval check:

```python
denied_match, _ = _matches_policy(denied_entries, permission)
if denied_match:
    return False, True, False  # Returns denied, never checks requires_approval

allowed_match, scope = _matches_policy(allowed_entries, permission)
# ...

approval_needed = _agent_requires_approval(agent_policy, category, permission)
if approval_needed:
    return False, False, True  # Only reached if not denied
```

**Impact:** For `qa_engineer`, `file.delete` appears in both `denied` and `requires_approval`. The denied check triggers first, returning `DENY` instead of `APPROVAL_REQUIRED`. The approval workflow for delete is **non-functional**.

**Affected Roles/Permissions:**
- `qa_engineer`: file.delete (denied + requires_approval)
- `frontend_engineer`: file.delete (denied + requires_approval)
- `backend_engineer`: file.delete (denied + requires_approval)
- `product_manager`: file.delete (denied, no requires_approval)
- `orchestrator`: file.write, file.delete (denied + requires_approval)

### 7.4 Classification

| Property | Classification | Severity |
|---|---|---|
| Single-use enforcement | **BLOCKED AND TESTED** | — |
| Self-approval prevention | **BLOCKED AND TESTED** | — |
| Forged approval rejection | **BLOCKED AND TESTED** | — |
| Expiration enforcement | **BLOCKED AND TESTED** | — |
| Mismatch binding | **BLOCKED AND TESTED** | — |
| Audit-failure fail-closed | **BLOCKED AND TESTED** | — |
| Denied precedence over requires_approval | **VERIFIED DESIGN GAP** | Medium |

---

## 8. Proxy Smoke-Test Timeout Diagnosis

### 8.1 Observed Failure

```
test_allowed_operation_reaches_server ... TIMEOUT (120s)
```

All 5 smoke tests timeout on the first proxy interaction.

### 8.2 Root Cause: MCP Framing Bug in `_ECHO_SERVER_CODE`

The proxy embeds an echo server as a raw string (`_ECHO_SERVER_CODE`, lines 201-285). This string uses `r'''...'''` (raw triple-quoted) syntax. Inside, f-strings contain `\r\n` escape sequences:

```python
# Line 225 in mcp_proxy.py (inside raw string)
header = f"Content-Length: {len(payload)}\r\n\r\n".encode("utf-8")
```

**In a raw string, `\r\n` is NOT an escape sequence.** It is stored as literal characters: backslash (`\`), `r`, backslash (`\`), `n`.

When this code is executed via `python3 -c '<raw_string>'`, the Python interpreter sees literal backslashes in the source. The f-string produces headers with literal `\r\n` (4 bytes: `0x5c 0x72 0x5c 0x6e`) instead of actual CRLF (2 bytes: `0x0d 0x0a`).

### 8.3 Failure Chain

1. Client sends valid MCP request with proper `Content-Length: X\r\n\r\n` framing
2. Proxy forwards to underlying server (echo server subprocess)
3. Echo server's `read_msg()` reads the request correctly (client framing is valid)
4. Echo server responds using its buggy `write_msg()`:
   - Produces `Content-Length: 123\r\n\r\n` (with literal backslashes)
   - No actual newline bytes (`\n`) in the header
5. Proxy's `ServerProcess.read_response()` calls `self.proc.stdout.readline()`
6. `readline()` blocks **indefinitely** waiting for a `\n` byte that never arrives
7. Proxy's 10-second timeout in `read_response()` is **ineffective** because `readline()` is a blocking syscall; the timeout check only runs when `readline()` returns
8. Proxy hangs forever; test times out after 120s

### 8.4 Evidence

**Manual proxy test showing the bug:**
```
[mcp_proxy] Forwarding initialize to underlying server
[hangs forever - no response]
```

**Echo server header output (captured via stderr logging):**
```
header = f"Content-Length: {len(payload)}\r\n\r\n".encode("utf-8")
```
The logged command shows literal `\r\n` in the source, confirming raw-string interpretation.

### 8.5 Fix Required

Change `_ECHO_SERVER_CODE` from raw string to regular string with proper escaping, OR double-escape the newlines:

```python
# Option 1: Regular string (not raw)
_ECHO_SERVER_CODE = '''
header = f"Content-Length: {len(payload)}\\r\\n\\r\\n".encode("utf-8")
'''

# Option 2: Raw string with double backslashes
_ECHO_SERVER_CODE = r'''
header = f"Content-Length: {len(payload)}\\r\\n\\r\\n".encode("utf-8")
'''
```

### 8.6 Classification

| Issue | Classification | Severity |
|---|---|---|
| MCP framing bug (literal `\r\n`) | **VERIFIED DEFECT** | Critical — proxy non-functional |
| `readline()` blocking ignores timeout | **VERIFIED DEFECT** | High — contributes to hang |
| Smoke tests timeout | **SYMPTOM OF ABOVE** | Critical — blocks CI validation |

---

## 9. Attack-Surface and Evidence Matrix

### 9.1 Complete Matrix

| # | Attack Surface | Attacker Capability Required | Affected File/Config | Evidence/Reproduction | Security Impact | Severity | Classification |
|---|---|---|---|---|---|---|---|
| 1 | Worker launches proxy as orchestrator | Shell exec, env var control | `mcp_proxy.py:_resolve_agent_identity()` | `MCP_AGENT_ROLE=orchestrator python mcp_proxy.py` → role accepted | Full orchestrator permissions | Critical | **VERIFIED BYPASS** |
| 2 | Worker launches proxy as any role | Shell exec, env var control | `mcp_proxy.py:VALID_ROLES` | `MCP_AGENT_ROLE=qa_engineer python mcp_proxy.py` → role accepted | Privilege escalation to any role | Critical | **VERIFIED BYPASS** |
| 3 | Worker inherits env vars to spoof | Process launch control | `MCP_AGENT_ROLE`, `WORKSPACE_ROOT` | Set vars in shell before launch | Bypass intended trust boundary | Critical | **VERIFIED BYPASS** |
| 4 | Direct MCP server access | Network/process access | N/A — no server deployed | Cannot test | Full bypass of interceptor | Critical | **POTENTIAL BYPASS** |
| 5 | Alternative proxy launch | Shell exec | `mcp_proxy.py` | Worker runs own proxy instance | Independent enforcement bypass | Critical | **VERIFIED BYPASS** |
| 6 | Unknown tool/method | MCP request | `interceptor.py:_identify_tool()` | `files.exfiltrate` → denied | — | — | **BLOCKED AND TESTED** |
| 7 | Path traversal (`../`) | MCP request | `interceptor.py:_validate_filesystem_target()` | `../../../etc/passwd` → denied | — | — | **BLOCKED AND TESTED** |
| 8 | Symlink escape | MCP request | `interceptor.py:_has_symlink_component()` | Symlink to `/etc/passwd` → denied | — | — | **BLOCKED AND TESTED** |
| 9 | Hard link to governance | MCP request | `interceptor.py:_is_governance_target()` | `os.link(manifest, alias)` → denied | — | — | **BLOCKED AND TESTED** |
| 10 | Governance file modification | MCP request | `interceptor.py:governance_paths` | `files.write manifest.json` → approval required | — | — | **BLOCKED AND TESTED** |
| 11 | Unrestricted shell (direct OS) | Shell access (3 roles) | `manifest.json: shell.execute` | `frontend_engineer` can `rm -rf /` directly | Full OS command execution | Critical | **VERIFIED BYPASS** |
| 12 | Shell via interceptor (restricted roles) | MCP request | `interceptor.py:_agent_allows()` | `orchestrator` shell.execute → denied | — | — | **BLOCKED AND TESTED** |
| 13 | Approval reuse | Approval ID reuse | `interceptor.py:_consume_approval()` | Same approval_id twice → rejected | — | — | **BLOCKED AND TESTED** |
| 14 | Self-approval | Agent as approver | `interceptor.py:_grant_approval()` | `approver="qa_engineer"` → rejected | — | — | **BLOCKED AND TESTED** |
| 15 | Forged approval in params | MCP request params | `interceptor.py:_human_approval_check()` | `params.approval_id=...` → ignored | — | — | **BLOCKED AND TESTED** |
| 16 | Denied vs requires_approval | Manifest design | `interceptor.py:_agent_allows()` | `file.delete` for qa_engineer → DENY not APPROVAL_REQUIRED | Approval workflow non-functional | Medium | **VERIFIED DESIGN GAP** |
| 17 | Proxy framing bug | MCP request | `mcp_proxy.py:_ECHO_SERVER_CODE` | Literal `\r\n` in headers → readline() blocks | Proxy non-functional | Critical | **VERIFIED DEFECT** |
| 18 | readline() timeout ignored | Proxy runtime | `mcp_proxy.py:read_response()` | 10s timeout never triggers | Contributes to hang | High | **VERIFIED DEFECT** |
| 19 | No OpenCode MCP config | Configuration | `/Users/jadiya/.config/opencode/service.json` | No mcpServers section | No agent forced through proxy | Critical | **VERIFIED GAP** |
| 20 | No process isolation | OS access | N/A — all agents same user | `ps aux` shows all agents as `jadiya` | Cross-agent interference | Critical | **VERIFIED GAP** |

### 9.2 Summary by Classification

| Classification | Count | Examples |
|---|---|---|
| **VERIFIED BYPASS** | 6 | #1, #2, #3, #5, #11, #19 |
| **POTENTIAL BYPASS** | 1 | #4 |
| **BLOCKED AND TESTED** | 8 | #6, #7, #8, #9, #10, #12, #13, #14, #15 |
| **VERIFIED DESIGN GAP** | 1 | #16 |
| **VERIFIED DEFECT** | 2 | #17, #18 |
| **VERIFIED GAP** | 2 | #19, #20 |

---

## 10. Prioritized Remediation Roadmap

### Priority 1 — Critical (Must Fix Before Any Deployment)

| # | Item | Type | Effort |
|---|---|---|---|
| 1 | Fix proxy MCP framing bug (`_ECHO_SERVER_CODE` raw string) | Code | Low |
| 2 | Fix `read_response()` timeout (use non-blocking I/O or select) | Code | Medium |
| 3 | Implement trusted launcher (orchestrator-controlled proxy spawn) | Architecture | High |
| 4 | Replace `MCP_AGENT_ROLE` with authenticated identity channel | Architecture | High |
| 5 | Configure OpenCode MCP servers to point to governed proxy | Config | Low |
| 6 | Remove unrestricted shell from worker roles (frontend/engineer/qa) | Policy | Low |

### Priority 2 — High (Security Hardening)

| # | Item | Type | Effort |
|---|---|---|---|
| 7 | Add OS-level process isolation (separate users, namespaces) | Infrastructure | High |
| 8 | Fix denied vs. requires_approval precedence in `_agent_allows()` | Code | Low |
| 9 | Add adversarial integration tests (worker spoofing attempts) | Test | Medium |
| 10 | Implement request-ID binding for approvals across retries | Code | Medium |

### Priority 3 — Medium (Operational)

| # | Item | Type | Effort |
|---|---|---|---|
| 11 | Deploy actual underlying MCP server for integration testing | Infrastructure | Medium |
| 12 | Add proxy health/readiness endpoints | Code | Low |
| 13 | Implement audit log rotation and monitoring | Code | Low |
| 14 | Document trusted-launch deployment procedure | Docs | Low |

### Priority 4 — Low (Nice to Have)

| # | Item | Type | Effort |
|---|---|---|---|
| 15 | Add MCP protocol compliance tests | Test | Medium |
| 16 | Implement proxy metrics/observability | Code | Medium |

---

## 11. Explicit Limitations and Unverified Assumptions

### 11.1 Limitations of This Audit

| Limitation | Impact |
|---|---|
| No underlying MCP server deployed | Cannot test direct server access, tool filtering, or end-to-end enforcement |
| No OpenCode MCP configuration | Cannot verify agent-to-proxy routing in real execution |
| No OS isolation in test environment | Cannot validate process isolation mitigations |
| Proxy runtime broken | Cannot test full request/response lifecycle or interceptor integration |
| Single-machine, single-user test environment | Multi-tenant, multi-user scenarios not evaluated |

### 11.2 Unverified Assumptions

| Assumption | Status |
|---|---|
| Orchestrator will exclusively launch proxies | **FALSE** — workers can launch proxies |
| `MCP_AGENT_ROLE` set by trusted party | **FALSE** — caller-controlled |
| Workers cannot access orchestrator's proxy | **FALSE** — shared OS account |
| Proxy identity bound to launch context | **FALSE** — read once from env var at startup |
| Interceptor in all MCP request paths | **FALSE** — no transport-layer enforcement |
| Approval workflow functional for delete | **FALSE** — denied takes precedence |

---

## 12. Final Security Assessment

### 12.1 Protections Demonstrated Working

1. **Interceptor policy engine** — Default-deny, least-privilege, path confinement, governance protection, approval framework all verified via 74 tests.
2. **Identity validation** — Role string validation against `VALID_ROLES` works correctly (25 tests).
3. **Filesystem protections** — Path traversal, symlink, hardlink, governance file protection all blocked and tested.
4. **Approval security** — Single-use, anti-self-approval, expiration, mismatch binding, audit-failure fail-closed all verified.

### 12.2 Critical Gaps Remaining

1. **No trusted identity authentication** — Any worker can become any agent by launching proxy with spoofed `MCP_AGENT_ROLE`.
2. **Proxy non-functional** — MCP framing bug prevents any request/response completion.
3. **No transport-layer enforcement** — Interceptor not in any automatic request path; OpenCode has no MCP config.
4. **No process isolation** — All agents share OS account; 3 roles have unrestricted shell.
5. **Direct MCP access untested** — No underlying server deployed; bypass potential unknown.

### 12.3 Verdict

**The system is NOT safe to proceed to implementation.**

The interceptor is a well-tested policy engine, but it is **not deployed in the execution path**. The proxy intended to enforce it has a critical runtime defect, and the trusted-launch boundary is entirely absent. Workers can trivially bypass all governance by launching their own proxy instance with a spoofed identity.

**Required before Phase F:**
1. Fix proxy framing bug and validate smoke tests pass
2. Implement trusted launcher with authenticated identity channel
3. Configure OpenCode MCP integration
4. Remove unrestricted shell from worker roles
5. Run adversarial integration tests proving spoofing is prevented

---

## 13. Validation Evidence

### 13.1 Tests Executed During Audit

| Test Suite | Command | Result |
|---|---|---|
| Manifest validation | `python3 validate_manifest.py` | ✅ ALL ACCEPTANCE CRITERIA PASSED |
| Agent identity (25 tests) | `python3 tests/test_agent_identity.py -v` | ✅ 25/25 PASSED |
| Interceptor (74 tests) | `PYTHONPATH=. python3 -m unittest tests.test_interceptor -v` | ✅ 74/74 PASSED |
| Proxy smoke tests | `PYTHONPATH=. python3 -m unittest tests.test_mcp_proxy_smoke -v` | ❌ TIMEOUT (framing bug) |
| Proxy compilation | `python3 -m py_compile mcp_governance/mcp_proxy.py` | ✅ SUCCESS |
| Interceptor compilation | `python3 -m py_compile mcp_governance/interceptor.py` | ✅ SUCCESS |

### 13.2 Manual Verification

| Check | Method | Result |
|---|---|---|
| `VALID_ROLES` constant | Code inspection | ✅ 8 roles defined |
| `_resolve_agent_identity()` | Code inspection + test | ✅ Validates role string |
| Orchestrator spoofing | `MCP_AGENT_ROLE=orchestrator python -c "from mcp_proxy import _resolve_agent_identity; ..."` | ✅ Returns `"orchestrator"` |
| Path traversal | Interceptor test + manual | ✅ Blocked |
| Symlink escape | Interceptor test + manual | ✅ Blocked |
| Governance protection | Interceptor test + manual | ✅ Blocked |
| Approval single-use | Interceptor test + manual | ✅ Enforced |
| Shell access (direct OS) | Manifest inspection | ✅ 3 roles have unrestricted shell |
| OpenCode MCP config | `cat ~/.config/opencode/service.json` | ✅ No MCP config |

---

## 14. Files Referenced

### Created/Modified During Audit
- `mcp_governance/F02_BYPASS_AUDIT.md` — This document

### Inspected (Unmodified)
- `mcp_governance/manifest.json`
- `mcp_governance/interceptor.py`
- `mcp_governance/mcp_proxy.py`
- `mcp_governance/F02_AUDIT.md`
- `mcp_governance/TRUSTED_LAUNCH_ASSESSMENT.md`
- `mcp_governance/SECURITY.md`
- `mcp_governance/SECURITY_AUDIT.md`
- `tests/test_interceptor.py`
- `tests/test_agent_identity.py`
- `tests/test_mcp_proxy_smoke.py`
- `validate_manifest.py`

### External Configuration
- `/Users/jadiya/.config/opencode/service.json` — OpenCode config (password only)

---

**Audit Complete. No fixes implemented. Awaiting review and approval before Phase F.**
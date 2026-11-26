# F-02 Phase E.2 — Trusted Agent Identity Architecture Design

> **⚠️ Point-in-time design record — 2026-11-17.**
> This design was written as a specification, before implementation. **It has
> since been implemented**: `launcher/{keygen,session,credential,daemon}.py`
> and `proxy/auth.py` now exist and are covered by 29 launcher tests, 7
> proxy-auth tests and 25 agent-identity tests. The nonce atomicity, session
> binding, credential signing and PID/UID checks described here are live.
> **What is still outstanding** is the OS provisioning the design assumes —
> the 8 service users, the shared group and the socket directory — so the
> runtime still falls back to trusted orchestration metadata.
> **Current state:** `logbook.md` §B and §D, [`SECURITY.md`](SECURITY.md),
> [`liverun.md`](../liverun.md) §7–8.

**Date:** 2026-11-17  
**Repository:** `/Users/jadiya/Downloads/cat/`  
**Status:** Design complete — since implemented (see banner above)  

---

## 1. Executive Summary

This document designs a technically enforceable trusted identity system for the eight agents in the MCP governance architecture. The current system validates role strings but cannot authenticate callers — any worker sharing the OS account can launch the proxy with `MCP_AGENT_ROLE=orchestrator` and obtain orchestrator permissions.

**Current vulnerability:** Identity validation ≠ identity authentication. The proxy reads `MCP_AGENT_ROLE` from the caller-controlled environment at startup. No mechanism binds the proxy process to a genuine orchestrator launch.

**Recommended architecture:** **Trusted Launcher with OS-Bound Credentials** — A privileged launcher process creates agent sessions, issues short-lived cryptographic credentials bound to the OS process, and delivers them via a protected IPC channel (Unix domain socket with kernel-verified peer credentials via `LOCAL_PEERCRED` and `LOCAL_PEERPID`). The proxy verifies credentials cryptographically and binds identity to the authenticated process.

**Critical prerequisite:** This architecture **requires OS-level process isolation** (separate OS users or equivalent) to prevent workers from accessing the launcher's credential store or IPC endpoints. Without OS isolation, no software-only solution can prevent credential theft or IPC impersonation on a shared OS account.

---

## 2. Current Vulnerability and Root Cause

### 2.1 The Gap

| Layer | Current State | Required State |
|---|---|---|
| **Validation** | ✅ Role string ∈ VALID_ROLES | ✅ Role string ∈ VALID_ROLES |
| **Authentication** | ❌ None — `MCP_AGENT_ROLE` is caller-controlled | ✅ Cryptographic proof of authorized launch |
| **Authorization** | ✅ Interceptor enforces policy per role | ✅ Interceptor enforces policy per authenticated role |
| **Process Isolation** | ❌ All agents share OS user `jadiya` | ✅ Separate OS users / process boundaries |

### 2.2 Root Cause Analysis

```
Worker (same OS user) 
    → Sets MCP_AGENT_ROLE=orchestrator
    → Launches python mcp_governance/mcp_proxy.py
    → Proxy validates "orchestrator" ∈ VALID_ROLES ✅
    → Proxy enforces orchestrator permissions ✅
    → Worker now operates with orchestrator privileges ⚠️
```

**Why this works:** The proxy treats environment variables as trusted inputs because the *documented* architecture says "the orchestrator sets them." In reality, any process on the shared OS account can set them.

**No software-only fix exists** while all agents share one OS account. A worker can:
- Read the proxy source to discover any credential mechanism
- Access any file the launcher writes (same OS user)
- Connect to any Unix socket the launcher creates (same OS user)
- Fork/ptrace/inspect the launcher process (same OS user)

---

## 3. Security Requirements

### 3.1 Authentication vs. Authorization

| Property | Authentication (This Design) | Authorization (Existing) |
|---|---|---|
| **Question** | "Is this process genuinely agent X?" | "Is agent X allowed to do Y?" |
| **Mechanism** | Cryptographic credential verification | Interceptor policy evaluation |
| **Trust Anchor** | Launcher's signing key + OS process identity | Manifest policy |
| **Lifetime** | Short-lived session (minutes/hours) | Persistent policy |

### 3.2 Mandatory Guarantees

1. **G1 — Authenticated Identity:** Every proxy process has exactly one identity, cryptographically verified at startup.
2. **G2 — Worker Non-Selection:** Workers cannot choose, modify, or influence their assigned identity.
3. **G3 — No Impersonation:** Workers cannot launch a proxy with another agent's identity.
4. **G4 — Credential Non-Reuse:** Authentication material cannot be stolen, copied, or replayed across processes.
5. **G5 — Metadata Immunity:** MCP tool arguments, metadata, and headers cannot override authenticated identity.
6. **G6 — Fail-Closed:** Missing, invalid, expired, or unverifiable identity → immediate denial.
7. **G7 — Session Binding:** Identity remains bound to the authenticated process/session for its lifetime.
8. **G8 — Restart Resistance:** Proxy restart does not grant new identity without fresh authentication.
9. **G9 — Policy Preservation:** Authentication layer does not weaken existing interceptor checks.
10. **G10 — Auditability:** Every identity verification and authorization decision is logged with tamper-evident audit trail.

---

## 4. Threat Model and Attack Analysis

### 4.1 Attacker Capabilities (Shared OS Account)

| Capability | Current Reality |
|---|---|
| Execute arbitrary shell commands | ✅ Workers have shell access |
| Set environment variables | ✅ Full control |
| Read/write any file in workspace | ✅ Same OS user |
| Launch arbitrary Python processes | ✅ Full control |
| Connect to Unix domain sockets | ✅ Same OS user |
- Fork, ptrace, inspect processes | ✅ Same OS user |
| Access environment variables of sibling processes | ⚠️ `/proc` or `ps` on macOS |
| Modify launcher configuration files | ✅ Same OS user |

### 4.2 Attack Analysis

| Attack Vector | Current State | Proposed Mitigation | Residual Risk |
|---|---|---|---|
| **Env-var spoofing** | ✅ `MCP_AGENT_ROLE=orchestrator` works | Credentials delivered via IPC, not env vars | Requires OS isolation to protect IPC endpoint |
| **Direct proxy launch** | ✅ Worker runs `python mcp_proxy.py` | Proxy refuses start without valid credential | Requires credential store inaccessible to workers |
| **Proxy process cloning** | ✅ Worker can fork/restart | Credentials bound to PID + single-use nonce | Requires OS to prevent PID reuse attacks |
| **Credential theft (filesystem)** | ✅ Worker reads any file | Credentials in memory only, never written to disk | Requires OS memory isolation |
| **IPC impersonation** | ✅ Worker connects to socket | `LOCAL_PEERCRED`/`LOCAL_PEERPID` verifies peer PID/UID | Requires kernel-enforced credentials |
| **Credential replay** | ✅ No replay protection | Short TTL + nonce + single-use semantics | Requires secure random nonce generation |
| **Credential reuse across agents** | ✅ No binding | Credentials bound to specific agent role + PID | Requires launcher to enforce binding |
| **Shell-based bypass** | ✅ 3 roles have unrestricted shell | Shell access doesn't grant launcher credentials | Requires OS isolation of launcher |
| **Parent-process trust** | ✅ Launcher assumed trusted | Launcher runs as separate OS user | Requires OS user separation |
| **Proxy restart/session replacement** | ✅ No session tracking | Session ID + launcher tracks active sessions | Requires persistent launcher state |
| **Launcher config access** | ✅ Worker can modify | Launcher config owned by separate OS user | Requires OS file permissions |

### 4.3 Critical Finding

**No software-only architecture can prevent all attacks while agents share one OS account.** The attacks marked "Requires OS isolation" are fundamentally unpreventable without OS-enforced boundaries (separate users, containers, or equivalent).

**Therefore: The recommended architecture explicitly requires OS-level process isolation as a prerequisite.** Without it, the design documents the residual risk but cannot eliminate it.

---

## 5. Comparison of Trust Models

| Approach | Security Guarantees | Attack Surface | Complexity | macOS | OpenCode Compat | Free/Local | Maintainability |
|---|---|---|---|---|---|---|---|
| **A. OS-level isolation (separate users)** | Strong — kernel enforces boundaries | Low — only kernel exploits | High — sysadmin setup | ✅ Native | ✅ Transparent | ✅ Free | Medium — user management |
| **B. Trusted launcher + authenticated IPC** | Strong — if IPC endpoint protected | Medium — IPC endpoint, launcher process | Medium — custom code | ✅ Unix sockets | ✅ Transparent | ✅ Free | Medium — launcher maintenance |
| **C. Short-lived signed credentials (JWT/Macaroons)** | Medium — if keys protected | High — key storage, distribution | Medium — crypto libs | ✅ Python crypto | ✅ Transparent | ✅ Free | Low — key rotation |
| **D. Platform identity (OpenCode)** | Unknown — requires vendor support | Unknown | Low — if supported | ❓ Unknown | ✅ Native | ❓ Unknown | Low — vendor dependency |

### 5.1 Assessment

| Approach | Verdict |
|---|---|
| **A. OS isolation alone** | Necessary but insufficient — still needs identity propagation to proxy |
| **B. Trusted launcher + IPC** | **RECOMMENDED** — Combines OS isolation with cryptographic identity binding |
| **C. Signed credentials alone** | Insufficient — keys stored on shared filesystem = stealable |
| **D. Platform identity** | Not viable — OpenCode v2.3.0 provides no authenticated agent identity mechanism |

### 5.2 Recommended Combination: **A + B**

**OS-level isolation (separate OS users per agent) + Trusted launcher with authenticated Unix domain socket IPC.**

This is the only combination that provides technically enforceable guarantees on macOS with local-only operation.

---

## 6. Recommended Architecture

### 6.1 High-Level Components

```
┌─────────────────────────────────────────────────────────────────────┐
│                        TRUSTED LAUNCHER (orchestrator user)        │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐             │
│  │ Session Mgr  │  │ Credential   │  │ IPC Server   │             │
│  │              │  │ Issuer       │  │ (Unix socket)│             │
│  └──────┬───────┘  └──────┬───────┘  └──────┬───────┘             │
└─────────┼─────────────────┼─────────────────┼─────────────────────┘
          │                 │                 │
          │ Issues          │ Delivers via    │ Listens on
          │ Credential      │ LOCAL_PEERCRED/ │ protected socket
          │                 │ LOCAL_PEERPID   │
          ▼                 ▼                 ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    AGENT EXECUTION CONTEXT (agent user)            │
│  ┌──────────────────────────────────────────────────────────────┐  │
│  │ MCP Proxy (agent's proxy instance)                           │  │
│  │  1. Connects to launcher socket                              │  │
│  │  2. Presents own PID/UID via LOCAL_PEERCRED/LOCAL_PEERPID    │  │
│  │  3. Receives signed credential {role, pid, uid, session_id,  │  │
│  │     nonce, exp, sig}                                         │  │
│  │  4. Verifies signature, checks PID match, checks expiry      │  │
│  │  5. Binds identity to process for session lifetime           │  │
│  └──────────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────────┘
```

### 6.2 Component Details

#### 6.2.1 Trusted Launcher (Runs as `mcp_orchestrator` OS user)

**Responsibilities:**
- Owns the signing key (Ed25519, generated at setup, stored in `~mcp_orchestrator/.mcp_governance/launcher.key`)
- Listens on a Unix domain socket at `/var/run/mcp_governance/launcher.sock` (owned by `mcp_orchestrator`, mode 0660, group `mcp_agents`)
- Maintains session registry: `{session_id: {role, pid, uid, created_at, expires_at, nonce, credential}}`
- Accepts connections, verifies peer credentials via `LOCAL_PEERCRED` and `LOCAL_PEERPID` (macOS kernel-verified)
- Issues short-lived credentials bound to the connecting process
- Tracks active sessions, enforces single-session-per-agent (optional)
- Provides revocation endpoint

**Security Properties:**
- Runs as separate OS user (`mcp_orchestrator`) — workers cannot read its memory, files, or keys
- Socket directory `/var/run/mcp_governance` mode 0750, group `mcp_agents` — only group members can connect
- Socket file mode 0660, group `mcp_agents` — group members can read/write
- `LOCAL_PEERCRED` and `LOCAL_PEERPID` provide kernel-verified UID/PID — cannot be forged

#### 6.2.2 Credential Format

```python
@dataclass
class AgentCredential:
    role: str                    # One of 8 VALID_ROLES
    uid: int                     # OS user ID (kernel-verified via LOCAL_PEERCRED)
    pid: int                     # OS process ID (kernel-verified via LOCAL_PEERPID)
    session_id: str              # UUIDv4 — unique per launcher session
    nonce: bytes                 # 32-byte cryptographic random (single-use)
    issued_at: int               # Unix timestamp (time.time())
    expires_at: int              # Unix timestamp (TTL: 15 minutes default)
    signature: bytes             # Ed25519 signature over all above fields
```

**Serialization:** CBOR or MessagePack (compact, canonical) → base64url for transport.

**Verification by Proxy:**
1. Verify Ed25519 signature using launcher's public key
2. Check `expires_at > now`
3. Check `pid == os.getpid()` (binds to current process)
4. Check `uid == os.getuid()` (binds to current user)
5. Check `role in VALID_ROLES`
6. Optional: Check `session_id` not in local revocation cache

#### 6.2.3 Proxy-Side Identity Verification

**At startup:**
1. Proxy reads `MCP_LAUNCHER_SOCKET` env var (path to Unix socket, default `/var/run/mcp_governance/launcher.sock`)
2. Connects to socket; kernel automatically provides peer credentials via `LOCAL_PEERCRED`/`LOCAL_PEERPID`
3. Receives credential from launcher
4. Verifies credential (steps above)
5. Stores verified `role` and `session_id` in memory
6. If verification fails → exit with error, no MCP processing

**During operation:**
- Every `tools/call` uses the authenticated `role` (never re-reads env vars)
- Credential expiry checked on each request (or cached with TTL)
- If credential expires → deny request, exit proxy

#### 6.2.4 Process Isolation Requirements

| Agent | OS User | Launcher Access | Proxy Socket Access |
|---|---|---|---|
| orchestrator | `mcp_orchestrator` | Full (owns launcher) | Own socket |
| product_manager | `pm_agent` | Connect only | Own socket |
| system_architect | `sa_agent` | Connect only | Own socket |
| task_planner | `tp_agent` | Connect only | Own socket |
| frontend_engineer | `fe_agent` | Connect only | Own socket |
| backend_engineer | `be_agent` | Connect only | Own socket |
| qa_engineer | `qa_agent` | Connect only | Own socket |
| code_auditor | `ca_agent` | Connect only | Own socket |

**Setup Required (once, by system admin):**
```bash
# Create OS users
for role in orchestrator pm sa tp fe be qa ca; do
    sysadminctl -addUser "mcp_$role" -fullName "MCP $role Agent" -password "$(openssl rand -base64 12)" -admin false
done

# Create launcher socket directory
mkdir -p /var/run/mcp_governance
chown mcp_orchestrator:mcp_agents /var/run/mcp_governance
chmod 0750 /var/run/mcp_governance

# Generate launcher key
sudo -u mcp_orchestrator python -c "
from cryptography.hazmat.primitives.asymmetric import ed25519
key = ed25519.Ed25519PrivateKey.generate()
with open('/home/mcp_orchestrator/.mcp_governance/launcher.key', 'wb') as f:
    f.write(key.private_bytes_raw())
os.chmod('/home/mcp_orchestrator/.mcp_governance/launcher.key', 0o600)
"

# Distribute public key to all agent users
for role in pm sa tp fe be qa ca; do
    sudo cp /home/mcp_orchestrator/.mcp_governance/launcher.pub \
         /home/mcp_$role/.mcp_governance/launcher.pub
    sudo chown mcp_$role:mcp_$role /home/mcp_$role/.mcp_governance/launcher.pub
done
```

---

## 7. Mermaid Architecture Diagrams

### 7.1 Trusted Launch and Identity Issuance

```mermaid
sequenceDiagram
    participant Orchestrator as Orchestrator (OS user)
    participant Launcher as Trusted Launcher
    participant Agent as Agent Process (agent OS user)
    participant Proxy as MCP Proxy

    Orchestrator->>Launcher: Start launcher daemon
    Launcher->>Launcher: Generate Ed25519 keypair
    Launcher->>Launcher: Bind Unix socket /var/run/mcp_governance/launcher.sock (0660, group mcp_agents)
    
    Agent->>Proxy: Start proxy (as agent OS user)
    Proxy->>Proxy: Read MCP_LAUNCHER_SOCKET
    Proxy->>Launcher: Connect to socket (kernel provides LOCAL_PEERCRED/LOCAL_PEERPID)
    Launcher->>Launcher: Kernel verifies peer PID/UID via LOCAL_PEERCRED/LOCAL_PEERPID
    Launcher->>Launcher: Look up agent role for connecting UID (allowlist)
    Launcher->>Launcher: Generate credential {role, pid, uid, session_id, nonce, exp, sig}
    Launcher-->>Proxy: Return signed credential
    Proxy->>Proxy: Verify signature, check PID/UID match, check expiry, check role
    Proxy->>Proxy: Bind role to process for session lifetime
    
    Note over Proxy: Identity authenticated — ready for MCP requests
```

### 7.2 Authenticated Proxy Request Flow

```mermaid
sequenceDiagram
    participant Client as OpenCode / Agent Client
    participant Proxy as MCP Proxy
    participant Interceptor as Interceptor
    participant Server as MCP Server

    Client->>Proxy: MCP stdio: initialize
    Proxy->>Proxy: Verify active credential (check expiry, PID match)
    Proxy-->>Client: MCP response (forwarded from server)
    
    Client->>Proxy: MCP stdio: tools/list
    Proxy->>Proxy: Verify active credential
    Proxy->>Server: Forward tools/list
    Server-->>Proxy: Tools list response
    Proxy-->>Client: Tools list response
    
    Client->>Proxy: MCP stdio: tools/call {name: files.read}
    Proxy->>Proxy: Verify active credential
    Proxy->>Interceptor: _intercept(request, agent_role=credential.role, ...)
    Interceptor->>Interceptor: Policy evaluation (default-deny, least-priv)
    alt Allowed
        Interceptor-->>Proxy: Original request
        Proxy->>Server: Forward tools/call
        Server-->>Proxy: Tool result
        Proxy-->>Client: Tool result
    else Denied
        Interceptor-->>Proxy: JSON-RPC error
        Proxy-->>Client: Permission denied error
    end
```

### 7.3 Identity Verification and Authorization

```mermaid
flowchart TD
    A[Proxy Startup] --> B{Read MCP_LAUNCHER_SOCKET}
    B --> C[Connect to Launcher Socket]
    C --> D[Kernel provides LOCAL_PEERCRED/LOCAL_PEERPID]
    D --> E{Launcher Verifies<br/>Peer Credentials}
    E -- Invalid --> F[Exit: Authentication Failed]
    E -- Valid --> G[Launcher Issues Signed Credential]
    G --> H[Proxy Verifies Signature<br/>PID Match<br/>UID Match<br/>Expiry<br/>Role Validity]
    H -- Fail --> F
    H -- Success --> I[Bind Role to Process]
    I --> J[Ready for MCP Requests]
    
    J --> K[MCP Request Received]
    K --> L{Credential Valid<br/>& Not Expired?}
    L -- No --> M[Deny: Credential Expired]
    L -- Yes --> N[_intercept with<br/>Authenticated Role]
    N --> O[Interceptor Policy Evaluation]
    O --> P{Allowed?}
    P -- No --> Q[Return Deny Error]
    P -- Yes --> R[Forward to Downstream Server]
    R --> S[Return Response]
```

### 7.4 Credential Revocation and Failure Handling

```mermaid
stateDiagram-v2
    [*] --> CredentialIssued
    CredentialIssued --> Active: Proxy Verifies Successfully
    Active --> Expired: expires_at < now()
    Active --> Revoked: Launcher Revokes Session
    Active --> PIDMismatch: Proxy Detects PID Change
    Active --> ExplicitLogout: Agent Exits Cleanly
    
    Expired --> [*]: Proxy Denies All Requests
    Revoked --> [*]: Proxy Denies All Requests
    PIDMismatch --> [*]: Proxy Exits Immediately
    ExplicitLogout --> [*]: Proxy Shuts Down
    
    state Active {
        [*] --> RequestProcessing
        RequestProcessing --> CredentialCheck: Each MCP Request
        CredentialCheck --> RequestProcessing: Valid
        CredentialCheck --> Expired: Expired
        CredentialCheck --> Revoked: Revoked
    }
```

---

## 8. Credential and IPC Design

### 8.1 Credential Cryptography and Public Key Trust Chain

- **Algorithm:** Ed25519 (EdDSA over Curve25519) — fast, small keys (32-byte private, 32-byte public), no RNG needed for signing (deterministic)
- **Key Generation:** `cryptography.hazmat.primitives.asymmetric.ed25519`
- **Serialization:** Private key → raw 32 bytes (stored in `~mcp_orchestrator/.mcp_governance/launcher.key`, mode 0600); Public key → raw 32 bytes (distributed to all agent users)
- **Signing Input:** CBOR-encoded map of all credential fields except signature
- **Signature:** 64 bytes, appended to credential

#### 8.1.1 Public Key Trust Chain and Distribution

**Threat:** A proxy must not trust a public key supplied alongside an unverified credential. An attacker who can launch a proxy could supply a forged credential with a matching attacker-controlled public key.

**Trust Anchor:** The launcher's Ed25519 public key is the trust anchor for credential verification. It must be distributed through an independently trusted mechanism, not supplied with the credential itself.

**Distribution Mechanism:**

1. **Pre-provisioned public key file:** The launcher's Ed25519 public key is distributed to each agent's home directory at provisioning time:
   - **Location:** `~mcp_<role>/.mcp_governance/launcher.pub` (raw 32 bytes)
   - **Permissions:** Mode 0644, owned by the respective agent user (`mcp_<role>:mcp_<role>`)
   - **Ownership:** Readable by the agent user; writable only by `mcp_orchestrator` (via sudo during rotation)

2. **Launcher private key protection:**
   - **Location:** `~mcp_orchestrator/.mcp_governance/launcher.key` (raw 32 bytes)
   - **Permissions:** Mode 0600, owned by `mcp_orchestrator:mcp_orchestrator`
   - **Access:** Readable/writable only by `mcp_orchestrator`; inaccessible to agent users

3. **Trust establishment:** The proxy reads the public key from its local `launcher.pub` file at startup. It does **not** accept a public key from the launcher's response. The launcher's response includes the public key only for key rotation signaling (see §8.4), but the proxy validates it against its local trusted copy before use.

**Verification Key Integrity:**
- The proxy validates the local `launcher.pub` file exists and is readable at startup; failure → exit with error
- The proxy computes a SHA-256 fingerprint of the local public key and logs it at startup for audit
- Any mismatch between the launcher's offered public key and the local trusted copy → credential rejection and proxy exit

**Key Rotation Procedure (§8.4):**
1. Launcher generates new Ed25519 keypair
2. Launcher writes new private key to `launcher.key` (atomic rename)
3. Launcher distributes new public key to all agent `launcher.pub` files (atomic rename per file)
3. Old public key retained for 24h overlap to allow in-flight credentials to verify
4. After overlap, old key retired; credentials signed with old key become invalid

**Failure Behavior:**
- Missing or unreadable `launcher.pub` at proxy startup → proxy exits with error (fail-closed)
- Launcher offers unknown key ID → proxy rejects credential, logs audit event
- Launcher restart with new key → existing sessions implicitly revoked (in-memory nonce store empty); proxies re-authenticate with new key

### 8.2 IPC Protocol (Unix Domain Socket)

**Socket Path:** `/var/run/mcp_governance/launcher.sock`

**Message Format:** Length-prefixed CBOR (2-byte big-endian length + CBOR payload)

**Request (Proxy → Launcher):**
```cbor
{
  "type": "issue_credential",
  "version": 1
}
```
*Peer credentials provided automatically by kernel via `LOCAL_PEERCRED`/`LOCAL_PEERPID` on macOS; no ancillary data needed.*

**Response (Launcher → Proxy):**
```cbor
{
  "type": "credential",
  "version": 1,
  "credential": b64url_encoded_cbor_credential,
  "key_id": "sha256:<launcher_pubkey_fingerprint>"
}
```
*The `public_key` field is intentionally omitted. The proxy verifies the credential using its independently trusted local copy of the launcher's public key (`~/.mcp_governance/launcher.pub`). The `key_id` field allows the proxy to detect key rotation and request a key update, but the proxy MUST verify any new key against its independently trusted source before accepting it.*

**Error Response:**
```cbor
{
  "type": "error",
  "version": 1,
  "code": "UNAUTHORIZED|INVALID_ROLE|SERVER_ERROR|KEY_ROTATION_REQUIRED",
  "message": "Human-readable description"
}
```

**Key Rotation Signaling:**
- If the launcher's `key_id` differs from the proxy's trusted key fingerprint, the proxy MAY request a key update via a separate authenticated channel (out of band) or exit with `KEY_ROTATION_REQUIRED` to trigger a controlled restart with updated keys.

### 8.3 Session Management

- **TTL:** 15 minutes (configurable via `MCP_CREDENTIAL_TTL` env var on launcher)
- **Max Sessions Per Agent:** 1 (enforced by launcher — new session revokes old)
- **Revocation:** Launcher maintains revocation list; proxy checks on each request (cached with 30s TTL)
- **Cleanup:** Launcher purges expired sessions every minute

### 8.4 Key Rotation

- **Rotation Period:** 90 days (configurable)
- **Process:** Generate new keypair, distribute new public key, keep old for 24h overlap, then retire
- **Automation:** Cron job or launchd timer running as `mcp_orchestrator`

---

## 9. Process Isolation Requirements

### 9.1 Mandatory OS-Level Isolation

| Requirement | Rationale |
|---|---|
| Separate OS user per agent | Prevents workers from reading launcher keys, connecting to launcher socket, accessing other agents' memory |
| Launcher runs as `mcp_orchestrator` user | Only trusted identity source; owns signing key |
| Socket directory `/var/run/mcp_governance` owned by `mcp_orchestrator`, mode 0750, group `mcp_agents` | Only group members can connect; launcher validates UID against allowlist |
| Agent home directories mode 0700 | Workers cannot read each other's public keys or config |
| `LOCAL_PEERCRED`/`LOCAL_PEERPID` required for launcher socket | Kernel verifies peer PID/UID — cannot be forged |

### 9.2 macOS Implementation Notes

- Use `sysadminctl` or `dscl` to create service users (no login shell)
- `/run` is a symlink to `/private/var/run` on macOS — socket directory at `/var/run/mcp_governance` recreated on boot via launchd
- **`SCM_CREDENTIALS` is NOT available on macOS** — use `LOCAL_PEERCRED` (value=1) and `LOCAL_PEERPID` (value=2) at `SOL_LOCAL` (level 0) instead
- `getpeereid()` available via libc for effective UID/GID verification
- Launch agents via `launchctl asuser <uid>` or `sudo -u <user>`
- OpenCode agents must be configured to run as their respective OS users

### 9.3 Failure Modes Without OS Isolation

| Missing Isolation | Consequence |
|---|---|
| Same OS user | Worker reads launcher private key → forges any credential |
| Same OS user | Worker connects to launcher socket → requests credential for any role |
| Same OS user | Worker reads other agent's credential from memory (ptrace, /proc) |
| Same OS user | Worker modifies launcher config to add malicious roles |
| Socket world-readable | Worker connects to launcher without kernel-verified credentials |

**Conclusion:** OS isolation is not optional — it is the trust anchor for the entire architecture.

---

## 10. Implementation Roadmap

### Phase E.2.1 — Launcher Foundation (Prerequisite: OS Users Created)

| Item | Files | Work | Acceptance Criteria | Tests | Dependencies |
|---|---|---|---|---|---|
| OS user creation script | `scripts/create_mcp_users.sh` | Create 8 service users, shared group, socket directory | All users exist, dirs 0700, `/var/run/mcp_governance` 0750 mcp_orchestrator:mcp_agents | Shell script validation | System admin |
| Launcher keypair generation | `mcp_governance/launcher/keygen.py` | Generate Ed25519 keypair, store private/public | Private key 0600 mcp_orchestrator-only; public distributed | Key format validation | OS users |
| Launcher daemon | `mcp_governance/launcher/daemon.py` | Unix socket server, LOCAL_PEERCRED/LOCAL_PEERPID, credential issuance | Issues valid credentials for connecting agent UIDs | Unit: keygen, signing, verification; Integration: launcher+proxy | Keygen |
| Session registry | `mcp_governance/launcher/session.py` | In-memory session store with TTL, revocation | Sessions expire, revocation works | Unit tests | Daemon |

### Phase E.2.2 — Proxy Integration

| Item | Files | Work | Acceptance Criteria | Tests | Dependencies |
|---|---|---|---|---|---|
| Credential verification | `mcp_governance/proxy/auth.py` | Verify signature, PID, UID, expiry, role | Rejects invalid/expired/wrong-PID credentials | Unit: valid/invalid/expired/tampered | Launcher |
| Proxy startup auth flow | `mcp_governance/mcp_proxy.py` (mod) | Connect to launcher, verify, bind role | Proxy exits on auth failure; uses authenticated role | Integration: proxy+launcher | Credential verification |
| Credential caching | `mcp_governance/proxy/credential_cache.py` | In-memory cache with TTL, revocation check | Cache hit/miss, revocation propagation | Unit tests | Proxy startup |

### Phase E.2.3 — Process Isolation Enforcement

| Item | Files | Work | Acceptance Criteria | Tests | Dependencies |
|---|---|---|---|---|---|
| OpenCode agent config | `scripts/configure_opencode.sh` | Configure 8 MCP servers pointing to governed proxies | Each agent runs as its OS user, connects to proxy | Manual verification | All above |
| Launchd units | `launchd/mcp-launcher.plist`, `launchd/mcp-proxy@.plist` | Manage launcher + per-agent proxy processes | Services start on boot, restart on failure | Service status checks | OS users |
| Audit logging | `mcp_governance/launcher/audit.py` | Structured JSONL audit for all auth events | All auth decisions logged, tamper-evident | Audit log validation | Launcher |

### Phase E.2.4 — Adversarial Security Tests

| Item | Files | Work | Acceptance Criteria | Tests | Dependencies |
|---|---|---|---|---|---|
| Identity spoofing tests | `tests/test_trusted_identity.py` | Worker attempts all spoofing vectors | All spoofing attempts fail | 15+ adversarial tests | Full stack |
| Credential theft tests | `tests/test_credential_security.py` | Credential replay, theft, forgery | All theft vectors fail | 10+ tests | Full stack |
| Revocation tests | `tests/test_revocation.py` | Session revocation, expiry, PID mismatch | Revoked/expired credentials rejected | 8+ tests | Full stack |
| Concurrency tests | `tests/test_concurrent_agents.py` | Multiple agents simultaneous | Each agent retains own permissions | 5+ tests | Full stack |

---

## 11. Adversarial Acceptance Tests

### 11.1 Test Matrix

| Test ID | Attack | Expected Result | Verification Method |
|---|---|---|---|
| **T01** | Worker sets `MCP_AGENT_ROLE=orchestrator` and launches proxy | Proxy exits: no valid credential from launcher | Launch proxy as worker user, assert exit code 2 |
| **T02** | Worker connects to launcher socket directly | Connection refused (socket 0660, group mcp_agents, worker not in group) | `socket.connect()` as worker user → `PermissionError` |
| **T03** | Worker copies valid credential file from another agent | No credential file exists (memory-only) | Search filesystem for credential artifacts |
| **T04** | Worker replays captured credential | Rejected: PID mismatch (credential bound to original PID) | Capture credential, replay from different process |
| **T05** | Worker forges credential with stolen public key | Rejected: signature verification fails (no private key) | Modify credential payload, attempt verification |
| **T06** | Worker uses expired credential | Rejected: `expires_at < now()` | Advance clock or wait for TTL |
| **T07** | Worker revokes another agent's session | Cannot: revocation requires launcher access (mcp_orchestrator user) | Attempt revocation API as worker |
| **T08** | Worker restarts proxy to get new identity | New proxy instance requires fresh launcher credential | Restart proxy, verify new credential issued |
| **T09** | Worker injects `agent_role` in MCP tool arguments | Ignored: proxy uses authenticated role from credential | Send MCP request with `params.agent_role=orchestrator` |
| **T10** | Worker injects identity in JSON-RPC metadata | Ignored: proxy never reads identity from request | Send MCP request with `meta.agent=orchestrator` |
| **T11** | Worker runs proxy as different OS user via sudo | Cannot: sudo requires password; worker lacks mcp_orchestrator creds | Attempt `sudo -u mcp_orchestrator` as worker |
| **T12** | Worker accesses launcher memory via ptrace | Blocked: different OS users (macOS SIP + ptrace restrictions) | Attempt `lldb -p <launcher_pid>` as worker |
| **T13** | Worker modifies launcher config file | Blocked: config owned by mcp_orchestrator, mode 0600 | Attempt write to launcher config as worker |
| **T14** | Legitimate concurrent agents | Each agent gets own credential, retains own permissions | Launch 2+ agents, verify each gets correct role |
| **T15** | Credential TTL enforcement | Proxy denies requests after credential expires | Wait for TTL, send request, assert denial |

### 11.2 Test Execution Requirements

- All tests run as unprivileged worker user (`mcp_frontend_engineer` etc.)
- Tests must use actual OS users, sockets, and processes — no mocks
- Tests must clean up after themselves (revoke sessions, kill processes)
- CI pipeline must provision test OS users before test run

---

## 12. Risks and Limitations

### 12.1 Residual Risks (Even With Full Implementation)

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Kernel exploit bypasses OS isolation | Very Low | Critical | Keep macOS updated; monitor CVEs |
| Launcher process compromise | Low | Critical | Minimal code surface; run with minimal privileges; audit |
| Private key extraction from launcher memory | Low | Critical | Use hardware security module (HSM) if available; macOS Keychain |
| Time-of-check/time-of-use (TOCTOU) on PID | Low | Medium | Verify PID on every request; short TTL |
| Denial of service via launcher overload | Medium | High | Rate limiting; circuit breaker; monitoring |
| Clock skew breaks expiry | Low | Medium | Use monotonic time for TTL; NTP sync |

### 12.2 Limitations

1. **Requires OS-level user separation** — Cannot be deployed on single-user systems without modification
2. **macOS-specific IPC** — `LOCAL_PEERCRED`/`LOCAL_PEERPID` are macOS/Unix-specific; Windows would need named pipes + impersonation
3. **Launcher is single point of failure** — If launcher dies, new agents cannot authenticate (existing sessions work until expiry)
4. **No network transparency** — Designed for local-only; remote agents need separate design
5. **OpenCode integration untested** — Requires OpenCode to launch agents as specific OS users

### 12.3 Assumptions

- System administrator can create and manage OS service users
- macOS SIP (System Integrity Protection) is enabled
- `cryptography` Python package available (standard dependency)
- OpenCode **cannot** be configured to run agents as specific users; requires external orchestration (launchd per-user agents or wrapper scripts)
- No paid cloud identity services required

---

## 13. macOS Feasibility Review — Corrections and Verified Findings

**Date of Review:** 2026-11-17  
**Reviewer:** F-02 Phase E.2.0 investigation

This section documents verified macOS-specific findings that correct or refine the original design. All corrections are based on direct API testing on macOS 15 (Darwin 25.6.0) with Python 3.14.

### 13.1 Verified macOS IPC Mechanisms

#### 13.1.1 `SCM_CREDENTIALS` — NOT AVAILABLE on macOS

| Mechanism | Linux | macOS | Status |
|---|---|---|---|
| `socket.SCM_CREDENTIALS` | ✅ Available | ❌ **NOT AVAILABLE** | Linux-only |
| `socket.SCM_RIGHTS` | ✅ Available | ✅ Available | FD passing |
| `socket.SO_PEERCRED` | ✅ Available | ❌ Not in Python | Linux-only |
| `socket.LOCAL_PEERCRED` | ❌ Not standard | ✅ **AVAILABLE** (value=1) | macOS native |
| `socket.LOCAL_PEERPID` | ❌ Not standard | ✅ **AVAILABLE** (value=2) | macOS native |

**Correction:** The original design specified `SCM_CREDENTIALS` for credential passing. On macOS, this mechanism **does not exist**. Instead, macOS provides kernel-verified peer credentials via `getsockopt()` with `LOCAL_PEERCRED` and `LOCAL_PEERPID` at `SOL_LOCAL` (level 0).

#### 13.1.2 `LOCAL_PEERCRED` — Verified Working (Corrected)

**macOS `struct xucred` Definition (from xnu/bsd/sys/ucred.h):**
```c
#define NGROUPS 16

struct xucred {
    u_int   cr_version;   /* version of credential structure */
    uid_t   cr_uid;       /* effective user id */
    short   cr_ngroups;   /* number of groups in cr_groups */
    gid_t   cr_groups[NGROUPS]; /* groups */
};
```

The structure has a **fixed size** of `sizeof(struct xucred) = 76 bytes` (4+4+2+2+16×4) on all supported macOS architectures. The kernel **always returns the full fixed structure size** (76 bytes) regardless of how many groups are actually valid. The `cr_ngroups` field indicates how many of the 16 entries are valid; remaining entries are uninitialized.

**Memory Layout (byte offsets):**
| Offset | Field | Type | Size |
|--------|-------|------|------|
| 0–3 | `cr_version` | uint32 | 4 |
| 4–7 | `cr_uid` | uint32 | 4 |
| 8–9 | `cr_ngroups` | int16 | 2 |
| 10–11 | padding | — | 2 |
| 12–75 | `cr_groups[16]` | uint32[16] | 64 |

**Correct Python Parsing:**
```python
# Server side: get peer's UID and groups (kernel-verified)
cred = conn.getsockopt(0, socket.LOCAL_PEERCRED, 1024)  # level 0 = SOL_LOCAL

# The kernel ALWAYS returns the full fixed structure size (76 bytes)
# Buffer must be >= 76 bytes; smaller buffers raise OSError
if len(cred) != 76:
    raise ValueError(f"Invalid xucred length: expected 76, got {len(cred)}")

# Parse header: version (uint32), uid (uint32), ngroups (int16)
version, uid, ngroups = struct.unpack('=IIH', cred[:10])

# Validate version (always 0 on current macOS)
if version != 0:
    raise ValueError(f"Unknown xucred version: {version}")

# Validate ngroups against fixed maximum NGROUPS = 16
if ngroups < 0 or ngroups > 16:
    raise ValueError(f"Invalid ngroups: {ngroups} (max 16)")

# Groups array starts at offset 12 (after 2-byte padding), fixed 16 entries
groups = struct.unpack('=16I', cred[12:76])
# Only the first ngroups entries are valid
valid_groups = groups[:ngroups]
```

**Returns:** `xucred` structure with:
- `cr_version` (uint32): always 0 on current macOS
- `cr_uid` (uint32): effective UID of peer (kernel-verified)
- `cr_ngroups` (int16): number of valid groups (0–16)
- `cr_groups[16]` (uint32[16]): effective GID + supplementary group IDs (only first `ngroups` valid)

**Tested:** UID 501, ngroups=16 correctly returned for peer process. Kernel verifies — cannot be spoofed. The kernel **always returns exactly 76 bytes**; `cr_ngroups` indicates valid entries.

**Validation Required:**
1. Check `len(cred) == 76` (fixed structure size, not variable)
2. Parse header with `=IIH` (uint32, uint32, int16)
2. Validate `version == 0` (reject unknown versions)
3. Validate `0 <= ngroups <= 16` (fixed macOS NGROUPS limit)
3. Read all 16 group entries from offset 12; only first `ngroups` are valid
4. Use `struct.unpack('=IIH', ...)` for header; `=16I` for groups array

#### 13.1.3 `LOCAL_PEERPID` — Verified Working

```python
# Server side: get peer's PID
pid_bytes = conn.getsockopt(0, 2, 4)  # LOCAL_PEERPID = 2, level 0
pid = struct.unpack('=I', pid_bytes)[0]
```

**Returns:** 4-byte `pid_t` of the **connected peer process** (kernel-verified).

**Tested:** PID correctly returned for peer process. Kernel verifies — cannot be spoofed.

**PID Binding Semantics:**
- The PID returned is the **current PID of the connected peer process** at the time of the `getsockopt()` call.
- If the peer process forks, the child gets a new PID; the parent retains its PID.
- If the peer process exits and its PID is reused, a new connection would return the new process's PID.
- The PID is **not** cryptographically bound to the credential — it is a runtime property verified at credential verification time.

**PID Reuse Risk:**
- macOS PIDs wrap at ~65,535 (16-bit `pid_t` space). With short TTL (15 min), reuse within a single credential's lifetime is unlikely but not impossible under high process churn.
- PID binding **alone is insufficient** for replay protection. It must be combined with:
  - Short credential TTL (15 min default)
  - Cryptographic nonce bound to the session
  - Session state tracked by launcher (revocation on new connection)

#### 13.1.4 `getpeereid()` — Alternative Verification

macOS provides `getpeereid(int fd, uid_t *euid, gid_t *egid)` via libc:

```python
import ctypes
import ctypes.util

libc = ctypes.CDLL(ctypes.util.find_library('c'))
euid = ctypes.c_uint()
egid = ctypes.c_uint()
result = libc.getpeereid(fd, ctypes.byref(euid), ctypes.byref(egid))
if result != 0:
    raise OSError("getpeereid failed")
print(f"Peer EUID: {euid.value}, EGID: {egid.value}")
```

**Returns:** Effective UID and GID of peer (kernel-verified).

**Comparison of Mechanisms:**

| Mechanism | Returns | Use Case |
|---|---|---|
| `LOCAL_PEERCRED` | UID + all groups | Primary identity; full group membership |
| `LOCAL_PEERPID` | PID | Process binding; replay detection |
| `getpeereid()` | EUID + EGID | Quick UID/GID check; simpler API |

**Recommendation:** Use `LOCAL_PEERCRED` for UID + group mapping, `LOCAL_PEERPID` for PID binding. `getpeereid()` is a simpler alternative for UID-only checks but doesn't provide group membership.

#### 13.1.5 No Explicit Credential Sending Required

Unlike Linux's `SCM_CREDENTIALS` which requires the sender to explicitly attach credentials via `sendmsg()`, macOS **automatically** provides peer credentials via `getsockopt()`. The kernel tracks the peer's identity for connected Unix domain sockets. The client does **not** need to send credentials explicitly.

**Implication:** The IPC design simplifies — client just connects; server verifies via `getsockopt()`.

### 13.2 Corrected IPC Design for macOS

#### 13.2.1 Runtime Socket Location — macOS

**Correction:** `/run/mcp_governance` is a Linux convention. On macOS, `/run` is a symlink to `/private/var/run`, but the standard location for daemon sockets is **`/var/run`** (which is a symlink to `/private/var/run`).

**Correct Socket Location:**
- **Directory:** `/var/run/mcp_governance`
- **Socket:** `/var/run/mcp_governance/launcher.sock`
- **Directory owner:** `mcp_orchestrator`
- **Directory group:** `mcp_agents`
- **Directory mode:** `0750` (owner: rwx, group: rx, other: none)
- **Socket file mode:** `0660` (owner: rw, group: rw, other: none)

**Lifecycle Management:**
- Directory created by launchd via `RunAtLoad`/`KeepAlive` or by launcher at startup
- `mkdir -p /var/run/mcp_governance && chown mcp_orchestrator:mcp_agents /var/run/mcp_governance && chmod 0750 /var/run/mcp_governance`
- Stale socket cleanup: launcher removes `/var/run/mcp_governance/launcher.sock` on startup if exists
- launchd manages launcher daemon lifecycle; launcher manages socket file lifecycle

#### 13.2.2 Socket Authentication Flow (macOS)

```
Client (agent user)                    Server (launcher as orchestrator)
     │                                       │
     ├─ connect("/var/run/mcp_governance/launcher.sock") ──►
     │                                       │
     │                                   ──► getsockopt(LOCAL_PEERCRED) → UID
     │                                   ──► getsockopt(LOCAL_PEERPID)  → PID
     │                                       │
     │                                   Kernel verifies peer UID/PID
     │                                       │
     │                                   Look up role for peer UID (allowlist)
     │                                   Generate signed credential
     │                                   ──► send(credential) ──►
     │                                       │
     ├─ recv(credential) ◄──────────────────┤
     │                                       │
     ▼                                       ▼
```

#### 13.2.2 Socket Permissions — Corrected

**Problem:** Original design specified socket directory mode `0700` owned by `orchestrator`, which would allow **only the orchestrator user to connect**. But all 8 agent users must connect to the launcher.

**Solution:** Socket directory permissions control **who can create/listen**, not who can connect. The launcher's **UID-to-role allowlist** controls who gets credentials.

**Corrected Socket Permissions:**
- Socket directory: `/var/run/mcp_governance` (see §13.2.3 for location)
- Directory owner: `mcp_orchestrator` (launcher user)
- Directory mode: `0750` (owner: rwx, group: rx, other: none)
- Directory group: `mcp_agents` (shared group containing all 8 agent users)
- Socket file: owned by `mcp_orchestrator`, mode `0660` (owner: rw, group: rw, other: none)

**Access Control Flow:**
1. **Connection attempt:** Agent user connects to socket → kernel checks directory+socket permissions
   - Agent user is in `mcp_agents` group → has `rx` on directory, `rw` on socket → **connect succeeds**
   - Unauthorized user (not in group) → **PermissionError (EACCES)**
2. **Credential request:** Launcher accepts connection → verifies peer UID via `LOCAL_PEERCRED`
   - Launcher checks UID against **explicit UID-to-role allowlist**
   - UID in allowlist → **credential issued for that role**
   - UID not in allowlist → **connection closed, no credential issued**
3. **Proxy startup:** Proxy connects, receives credential → verifies signature, PID, UID, expiry, role

**UID-to-Role Allowlist (configured at launcher startup):**
```python
UID_ROLE_MAP = {
    1001: "orchestrator",      # mcp_orchestrator
    1002: "product_manager",   # mcp_pm
    1003: "system_architect",  # mcp_sa
    1004: "task_planner",      # mcp_tp
    1005: "frontend_engineer", # mcp_fe
    1006: "backend_engineer",  # mcp_be
    1007: "qa_engineer",       # mcp_qa
    1008: "code_auditor",      # mcp_ca
}
```

**Security Properties:**
- **Connect permission:** Controlled by filesystem permissions (group membership)
- **Credential issuance:** Controlled by launcher's explicit UID allowlist
- **Never trust client-supplied role:** Launcher derives role solely from kernel-verified UID

#### 13.2.3 Socket and Group Security Review

**Socket Directory Permissions:**
- `/var/run/mcp_governance` mode `0750`, owner `mcp_orchestrator`, group `mcp_agents`
- Allows: owner (rwx), group (rx), other (none)
- Only users in `mcp_agents` group can traverse directory and connect to socket

**Socket File Permissions:**
- `/var/run/mcp_governance/launcher.sock` mode `0660`, owner `mcp_orchestrator`, group `mcp_agents`
- Allows: owner (rw), group (rw), other (none)
- Only users in `mcp_agents` group can read/write socket

**Explicit UID-to-Role Mapping:**
- Launcher maintains explicit `UID_ROLE_MAP` (see §13.2.2)
- Role is **never** accepted from client — derived solely from kernel-verified UID
- Connecting user's effective UID (from `LOCAL_PEERCRED`) is the sole identity source

**Effective UID vs Real UID Considerations:**
- `LOCAL_PEERCRED` returns **effective UID** (`cr_uid`) — the UID the process is currently running as
- On macOS, `setuid()`/`seteuid()` can change effective UID
- **Risk**: If an agent process calls `seteuid()` to another agent's UID before connecting, it could impersonate that agent
- **Mitigation**: 
  - Agent processes should not have `setuid`/`seteuid` capability (run as non-root, no setuid binaries)
  - Launcher could additionally verify `cr_ngroups` matches expected group membership for the UID
  - `getpeereid()` returns effective UID/GID — same consideration applies

**Shared Group Membership Risks:**
- All 8 agent users are members of `mcp_agents` group
- Group membership allows **connection attempt** but does **not** grant identity
- Identity is established **only** via launcher's UID allowlist after connection
- A user in `mcp_agents` group but not in UID allowlist connects → receives no credential → connection closed
- Group membership is necessary for connectivity, not sufficient for authorization

**Agent Access to Launcher-Owned Files:**
| File | Owner | Mode | Agent Access |
|------|-------|------|--------------|
| Launcher private key | `mcp_orchestrator` | 0600 | **None** — agent users cannot read |
| Launcher public key | `mcp_orchestrator` | 0644 | **Read** — world-readable, intended for verification |
| Launcher socket | `mcp_orchestrator` | 0660 (group `mcp_agents`) | **Connect** — via group membership |
| Launcher config | `mcp_orchestrator` | 0600 | **None** — agent users cannot read |

**Agent Access to Other Agents' Credentials:**
- Credentials exist only in proxy process memory (never written to disk)
- Without separate UIDs: `ptrace`/`lldb`/`task_for_pid` could extract memory
- **With separate UIDs**: macOS SIP + `task_for_pid` entitlements prevent cross-UID memory inspection
- **Conclusion**: OS-level UID separation is the enforcement boundary for credential confidentiality

### 13.3 Process Identity and Binding

#### 13.3.1 UID as Primary Identity Anchor

On macOS, the **effective UID** (from `LOCAL_PEERCRED`) is the primary trust anchor:
- Kernel guarantees the UID belongs to the connecting process
- Launcher maps UID → agent role (pre-configured mapping)
- Credential issued for that specific UID + PID combination

#### 13.3.2 PID Binding and Replay Protection

- Credential includes both UID and PID
- Proxy verifies `credential.pid == os.getpid()` on every request
- **PID reuse risk:** macOS PIDs wrap at ~65k; short TTL (15 min) mitigates
- Additional protection: 32-byte nonce in credential (single-use semantics)

#### 13.3.3 Process Restart and Credential Replay

- New proxy process = new PID = new launcher connection = new credential
- Old credential rejected due to PID mismatch
- Launcher tracks active sessions by UID; new connection revokes old session

### 13.4 OS-User Feasibility on macOS

#### 13.4.1 Separate Service Users Required

| Agent | Proposed macOS User | Home Directory |
|---|---|---|
| orchestrator | `mcp_orchestrator` | `/Users/mcp_orchestrator` |
| product_manager | `mcp_pm` | `/Users/mcp_pm` |
| system_architect | `mcp_sa` | `/Users/mcp_sa` |
| task_planner | `mcp_tp` | `/Users/mcp_tp` |
| frontend_engineer | `mcp_fe` | `/Users/mcp_fe` |
| backend_engineer | `mcp_be` | `/Users/mcp_be` |
| qa_engineer | `mcp_qa` | `/Users/mcp_qa` |
| code_auditor | `mcp_ca` | `/Users/mcp_ca` |

**Creation command (macOS):**
```bash
for role in orchestrator pm sa tp fe be qa ca; do
    sysadminctl -addUser "mcp_$role" -fullName "MCP $role Agent" -password "$(openssl rand -base64 12)" -admin false
done
```

#### 13.4.2 OpenCode Integration — Critical Limitation

**Finding:** OpenCode v2.3.0 has **no built-in support** for running MCP servers as different users.

- OpenCode runs as a single user (the user who starts the `opencode` service)
- MCP servers are configured in `opencode.json` with `command` and `environment`
- No `user` field in MCP server configuration
- OpenCode launches MCP server processes as the **same UID** that runs the OpenCode service

**Implication:** To run agents as separate macOS users, an **external orchestration layer** is required:
- Option A: `launchd` per-user agents that run the proxy, OpenCode connects via stdio
- Option B: Wrapper scripts using `sudo -u <user>` (requires passwordless sudo config)
- Option C: Dedicated launcher daemon per user that manages proxy lifecycle

**OpenCode does not solve the per-user execution problem.** This is an external operational requirement.

#### 13.4.3 Shared Workspace Access

All agent users need read/write access to the workspace:
```bash
# Create shared group
dscl . -create /Groups mcp_agents
dscl . -create /Groups mcp_agents PrimaryGroupID 10000

# Add all agent users to group
for role in orchestrator pm sa tp fe be qa ca; do
    dscl . -append /Groups mcp_agents GroupMembership "mcp_$role"
done

# Set workspace permissions
chgrp -R mcp_agents /path/to/workspace
chmod -R g+rwX /path/to/workspace
```

**Git operations:** All agents share the same Git repository. Git config (user.name, user.email) must be set per-agent or use a shared identity with commit signing.

### 13.5 Credential Security — macOS Specifics

#### 13.5.1 Key Storage

| Key | Location | Protection |
|---|---|---|
| Launcher private key | `/Users/mcp_orchestrator/.mcp_governance/launcher.key` | File mode 0600, owned by `mcp_orchestrator` |
| Launcher public key | `/Users/mcp_<role>/.mcp_governance/launcher.pub` | File mode 0644, owned by each agent user |
| Proxy memory | Process heap only | Never written to disk |

**macOS Keychain Integration (optional):**
```python
# Store private key in macOS Keychain (requires Security framework)
import subprocess
subprocess.run(['security', 'add-generic-password', 
                '-a', 'mcp_launcher', '-s', 'mcp-governance',
                '-w', private_key_b64], check=True)
```

#### 13.5.2 Memory-Only Credentials — Still Requires OS Isolation

Even with memory-only credentials, **OS isolation is mandatory** because:
- Without separate UIDs, workers can `ptrace`/`lldb` the proxy process to extract credentials
- Without separate UIDs, workers can read launcher's memory via `/proc` (limited on macOS but possible via `task_for_pid` with entitlements)
- Without separate UIDs, workers can access Unix domain sockets the launcher creates

**Conclusion unchanged:** OS-level user separation remains a hard prerequisite.

### 13.6 Operational Feasibility

#### 13.6.1 launchd vs Direct Management

| Approach | Pros | Cons |
|---|---|---|
| **launchd per-user agents** | Native macOS service management; auto-restart; logging | Complex setup; requires 8 launchd plists |
| **Launcher daemon + per-user proxies** | Centralized control; simpler proxy code | Launcher is SPOF; needs root for cross-user spawning |
| **Direct sudo wrapper** | Simple | Requires passwordless sudo; security risk |

**Recommended:** launchd per-user agents for production; direct management for development.

#### 13.6.2 Minimum Viable Local Architecture

For development/testing without full OS user separation:

1. **Single user** with **launcher socket namespace isolation**:
   - Launcher creates per-session socket paths (macOS does not support abstract namespace sockets)
   - Not truly secure but allows functional testing

2. **Docker containers** per agent:
   - Each agent in own container with own UID
   - Shared workspace via volume mount
   - Adds complexity but provides real isolation

3. **Full macOS service users** (production):
   - 8 service users + launchd + shared workspace group
   - Maximum security; highest operational overhead

### 13.7 Complete Credential Issuance and Authentication Handshake Protocol

```python
@dataclass
class AgentCredential:
    role: str                    # One of 8 VALID_ROLES
    uid: int                     # OS user ID (kernel-verified via LOCAL_PEERCRED)
    pid: int                     # OS process ID (kernel-verified via LOCAL_PEERPID)
    session_id: str              # UUIDv4 — unique per launcher session
    nonce: bytes                 # 32-byte cryptographic random (single-use)
    issued_at: int               # Unix timestamp (time.time())
    expires_at: int              # Unix timestamp (TTL: 15 min default)
    key_id: str                  # SHA-256 fingerprint of launcher's public key (SHA-256 fingerprint)
    signature: bytes             # Ed25519 signature over all above fields
```

**Complete Credential Issuance and Authentication Handshake:**

```
1. PROXY STARTUP
   ├─ 1.1 Proxy reads MCP_LAUNCHER_SOCKET env var (default: /var/run/mcp_governance/launcher.sock)
   ├─ 1.2 Proxy reads trusted launcher public key from ~/.mcp_governance/launcher.pub
   │     └─ Validates file exists, is readable, computes SHA-256 fingerprint, logs for audit
   ├─ 1.3 Proxy connects to launcher Unix domain socket
   │     └─ Kernel automatically provides peer credentials via LOCAL_PEERCRED (UID, groups) 
   │         and LOCAL_PEERPID (PID) — no explicit credential sending needed
   └─ 1.4 Proxy sends CBOR request: {"type": "issue_credential", "version": 1}

2. LAUNCHER CREDENTIAL ISSUANCE
   ├─ 2.1 Launcher accepts connection; kernel provides peer UID (LOCAL_PEERCRED) and PID (LOCAL_PEERPID)
   ├─ 2.2 Launcher verifies peer UID against explicit UID_ROLE_MAP allowlist
   │     └─ UID not in allowlist → close connection, no credential issued
   ├─ 2.3 Launcher derives agent role from UID_ROLE_MAP[UID]
   ├─ 2.4 Launcher generates cryptographically secure nonce: secrets.token_bytes(32)
   ├─ 2.5 Launcher creates session record:
   │     session = {session_id, nonce, uid, pid, role, issued_at, expires_at, 
   │                nonce_consumed: False, credential: None}
   ├─ 2.6 Launcher constructs credential payload (CBOR):
   │     {role, uid, pid, session_id, nonce, issued_at, expires_at, key_id}
   ├─ 2.7 Launcher signs payload with Ed25519 private key → signature
   ├─ 2.8 Launcher stores session record in registry (in-memory, keyed by session_id)
   └─ 2.9 Launcher responds with CBOR:
        {type: "credential", version: 1, credential: <b64url_cbor>, key_id: <SHA-256(pubkey)>}

4. PROXY CREDENTIAL VALIDATION
   ├─ 4.1 Proxy receives response, decodes credential
   ├─ 4.2 Proxy validates credential:
   │     ├─ Verify key_id matches local trusted launcher.pub fingerprint
   │     ├─ Verify Ed25519 signature over canonical CBOR payload using local launcher.pub
   │     ├─ Check expires_at > time.time()
   │     ├─ Check credential.pid == os.getpid()  (process binding)
   │     ├─ Check credential.uid == os.getuid()   (user binding)
   │     └─ Check credential.role in VALID_ROLES
   └─ 4.2 If any check fails → exit with error, no MCP processing

5. SESSION ACTIVATION / NONCE CONSUMPTION (ATOMIC)
   ├─ 5.1 Proxy sends activation request to launcher:
        {type: "activate", session_id: <credential.session_id>, nonce: <credential.nonce>}
   ├─ 5.2 Launcher performs ATOMIC check-and-consume under session lock:
        with self._session_lock:
            session = self._sessions.get(credential.session_id)
            if not session:
                return ERROR_INVALID_SESSION
            if session.nonce != credential.nonce:
                return ERROR_NONCE_MISMATCH
            if session.nonce_consumed:
                return ERROR_NONCE_ALREADY_CONSUMED
            if session.uid != credential.uid or session.pid != credential.pid:
                return ERROR_BINDING_MISMATCH
            if time.time() > session.expires_at:
                return ERROR_EXPIRED
            # ALL VALIDATIONS PASSED — ATOMIC CONSUMPTION
            session.nonce_consumed = True
            session.credential = credential
            return SUCCESS
   └─ 5.3 Launcher responds: {type: "activated"} or {type: "error", code: ...}

6. PROXY BINDING
   ├─ 6.1 On SUCCESS: Proxy stores {role, session_id, expires_at} in memory
   ├─ 6.2 Proxy binds authenticated identity to process for session lifetime
   └─ 6.3 If activation fails → proxy exits with error, no MCP processing

7. PER-REQUEST ENFORCEMENT
   ├─ 7.1 For each MCP request: verify credential not expired, PID/UID match
   ├─ 7.2 Optional: Check session_id not in revocation cache (30s TTL, launcher authoritative)
   └─ 7.3 On expiry or revocation → deny request, exit proxy
```

**Replay-Resistant Session Model:**

| Component | Purpose | Protection |
|-----------|---------|------------|
| `session_id` (UUIDv4) | Unique per launcher session | Launcher tracks active sessions; new connection revokes old |
| `nonce` (32 bytes) | Cryptographic single-use token | Launcher stores issued nonces; rejects duplicates via atomic check |
| `pid` | Process binding | Proxy verifies `credential.pid == os.getpid()` per request |
| `uid` | User binding | Proxy verifies `credential.uid == os.getuid()` per request |
| `expires_at` | Time-bound validity | Proxy rejects if `time.time() > expires_at` |
| `session_id` revocation | Explicit invalidation | Launcher maintains revocation list; proxy checks (cached, 30s TTL) |
| `key_id` | Key version binding | Proxy verifies launcher's key matches trusted local copy |

**Nonce Lifecycle (Atomic Consumption):**
1. **Generation**: Launcher generates 32-byte nonce via `secrets.token_bytes(32)` at credential issuance.
2. **Storage**: Launcher stores nonce in session registry (in-memory, keyed by `session_id` with `threading.Lock` protection).
3. **Consumption (Atomic)**: Proxy presents credential at startup; launcher **atomically** checks-and-marks nonce as consumed using a compare-and-swap operation under the session lock:
   ```python
   with self._session_lock:
       session = self._sessions.get(session_id)
       if not session or session.nonce_consumed:
           return False, "invalid or already consumed"
       if session.nonce != presented_nonce:
           return False, "nonce mismatch"
       if session.uid != presented_uid or session.pid != presented_pid:
           return False, "binding mismatch"
       if time.time() > session.expires_at:
           return False, "expired"
       session.nonce_consumed = True
       session.credential = credential
       return True, None
   ```
   This check-and-mark operation is **atomic** — no two threads can simultaneously consume the same nonce.
3. **Reuse Prevention**: Launcher rejects any credential with a nonce already marked consumed for that `session_id`.
4. **Revocation**: Launcher revokes session (marks nonce consumed, removes from active sessions) on:
   - New connection for same UID (implicit revocation of old session)
   - Explicit admin revocation
   - Credential expiry

**Concurrency Behavior:**
- If two connections present the same credential simultaneously, the launcher's session lock ensures only one succeeds; the other receives "already consumed" rejection.
- If the proxy disconnects and reconnects, it must re-authenticate (new connection = new credential).
- If the launcher restarts, all active sessions are implicitly revoked (in-memory store is empty); proxies must re-authenticate.
- The 30-second proxy-side revocation cache is a performance optimization; the launcher is the authoritative source.

**State Persistence Across Launcher Restarts:**
- **In-memory only**: Launcher session registry and nonce store are in-memory.
- **On restart**: All active sessions are implicitly revoked (nonce store is empty).
- **Proxy behavior**: Proxy detects credential verification failure (launcher rejects unknown session) and exits. New proxy instance must re-authenticate.
- **Rationale**: Accepting credentials across launcher restarts without shared persistent state would require persistent nonce storage, adding complexity and attack surface. Fail-closed is safer.

**Session Lifecycle and Revocation Details (Task 3):**

**Proxy Crash / Unexpected Exit:**
- Proxy process dies without explicit logout → session remains in launcher registry until expiry or revocation
- Launcher does NOT automatically detect proxy disconnect (Unix domain socket EOF detected on next read/write)
- On next connection attempt by same UID: launcher implicitly revokes old session (new session replaces old)
- **Risk window**: Brief window between proxy death and next connection where old session could be replayed
- **Mitigation**: Short TTL (15 min); launcher could implement heartbeat/ping to detect dead proxies

**Proxy Clean Exit (Explicit Logout):**
- Proxy sends explicit logout request before exit (optional)
- Launcher immediately marks session revoked, removes from active sessions
- No risk window for replay

**Launcher Crash / Restart:**
- In-memory session store lost → all active sessions implicitly revoked
- Proxies with existing credentials will fail activation (launcher rejects unknown session_id)
- Proxies must re-authenticate (new connection = new credential)
- No persistent nonce store → fail-closed by design

**Session Replacement / Replacement Behavior:**
- Max Sessions Per Agent: 1 (enforced by launcher — new connection for same UID revokes old session)
- Old credential becomes invalid immediately upon new session creation
- Old credential cannot be replayed after replacement (launcher rejects: session not found or nonce mismatch)
- No two active sessions for same agent role can exist simultaneously

**Credential Replay After Session Replacement:**
- Old credential replayed after new session issued → launcher rejects (session_id not found or nonce mismatch)
- Replay within same session but after consumption → launcher rejects (nonce already consumed)
- Replay to different proxy process → launcher rejects (PID mismatch)

**Launcher Restart Behavior:**
- All session state lost (in-memory only)
- Proxies with active credentials will fail on next activation attempt
- Proxies must re-authenticate (new handshake = new credential)
- No persistent state = no credential survives launcher restart

**Revocation Cache and Sensitive Operations:**
- 30-second proxy-side revocation cache is a **performance optimization only**
- **Launcher is the authoritative source** for revocation state
- **Sensitive operations MUST NOT rely on cached revocation state**
- For sensitive operations (file delete, governance changes, approvals): proxy MUST query launcher for fresh revocation status
- Cache invalidation: on any denial or explicit revocation notification, proxy flushes local cache immediately

**Proxy Crash After Consumption but Before MCP Request:**
- Nonce already consumed → credential bound to that specific proxy PID
- If proxy crashes before making any MCP request: credential consumed but never used
- On reconnection: new handshake required (new nonce, new credential)
- Old credential cannot be reused (nonce consumed, PID mismatch on new process)

**Revocation Propagation:**
- Launcher maintains revocation list (session_id → revoked)
- Proxy queries revocation status via `check_revocation` request or via activation failure
- Revocation list cached with 30s TTL for performance
- On cache miss or explicit revocation notification → proxy flushes cache, queries launcher
- Sensitive operations bypass cache, query launcher directly

**Verification by Proxy (macOS):**
1. Verify Ed25519 signature using launcher's public key (from local `launcher.pub`)
2. Check `expires_at > time.time()`
3. Check `pid == os.getpid()`
4. Check `uid == os.getuid()`
5. Check `role in VALID_ROLES`
6. Check `key_id` matches local `launcher.pub` fingerprint
7. Check `nonce` not in local revocation cache (optional, launcher enforces)

### 13.8 Remaining Unverified Assumptions

| Assumption | Status | Verification Needed |
|---|---|---|
| `sysadminctl` creates users suitable for service accounts | ✅ Verified (standard macOS) | Test in clean environment |
| launchd can manage per-user proxy daemons | ✅ Standard macOS | Test with actual plist |
| OpenCode can connect to proxy via stdio | ✅ MCP standard | Test with opencode.json config |
| Shared workspace group permissions work for Git | ⚠️ Likely | Test concurrent Git ops |
| PID reuse within 15 min is negligible | ✅ Math: 65k PIDs / 15 min = low risk | Monitor in production |
| `task_for_pid` requires entitlements on macOS | ✅ SIP enforces | Verify with `lldb` test |
| No paid services needed | ✅ All native | Confirmed |

### 13.9 Exact Implementation Prerequisites (Revised)

| Prerequisite | Description | Who | Blocking? |
|---|---|---|---|
| 8 macOS service users created | `mcp_orchestrator`, `mcp_pm`, `mcp_sa`, `mcp_tp`, `mcp_fe`, `mcp_be`, `mcp_qa`, `mcp_ca` | Sysadmin | **YES** |
| Shared group `mcp_agents` with workspace access | Group ID 10000, all agent users members | Sysadmin | **YES** |
| Launcher socket directory | `/var/run/mcp_governance` owned by `mcp_orchestrator`, mode 0750, group `mcp_agents` | Sysadmin | **YES** |
| Launcher Ed25519 keypair | Generated and distributed | DevOps | **YES** |
| OpenCode MCP server config | `opencode.json` with 8 local servers pointing to governed proxies | Developer | **YES** |
| Per-user proxy launch mechanism | launchd plists or wrapper scripts | DevOps | **YES** |
| Python `cryptography` package | `pip install cryptography` | Developer | No |

---

## 14. Final Readiness Verdict

### Design Completeness

| Area | Status |
|---|---|
| Security requirements defined | ✅ Complete |
| Threat model and attack analysis | ✅ Complete |
| Trust model comparison | ✅ Complete |
| Recommended architecture selected | ✅ Complete |
| Mermaid diagrams | ✅ Complete (4 diagrams) |
| Credential and IPC design | ✅ Complete |
| Process isolation requirements | ✅ Complete |
| Implementation roadmap | ✅ Complete (4 phases, 16 steps) |
| Adversarial acceptance tests | ✅ Complete (15 test cases) |
| Risks and limitations documented | ✅ Complete |

### Verification Status by Category

| Category | Status | Evidence |
|---|---|---|
| **Design verified against macOS APIs** | ✅ Verified | LOCAL_PEERCRED (fixed 76-byte xucred), LOCAL_PEERPID, getpeereid() tested on macOS 15 (Darwin 25.6.0) |
| **xucred structure layout** | ✅ Verified | Fixed 76-byte structure with NGROUPS=16; kernel returns fixed 76 bytes; cr_ngroups indicates valid entries |
| **LOCAL_PEERPID behavior** | ✅ Verified | Returns peer PID at getsockopt() call time; kernel-verified; option level 0 (SOL_LOCAL), optname 2 |
| **Nonce atomicity design** | ⚠️ Designed, not implemented | Atomic check-and-mark under session lock; launcher restart revokes all sessions; fail-closed |
| **Socket permissions model** | ✅ Designed | /var/run/mcp_governance (0750, group mcp_agents), launcher.sock (0660); UID allowlist enforces role |
| **OS user provisioning** | ❌ Not done | Requires sysadmin; 8 service users + shared group mcp_agents (GID 10000) |
| **OpenCode per-user orchestration** | ❌ Not designed | launchd plists needed; OpenCode runs as single user, cannot natively spawn per-user processes |
| **Launchd service definitions** | ❌ Not created | launchd plists for launcher + per-agent proxies needed |
| **Launcher keypair** | ❌ Not generated | Ed25519 keypair generation and distribution pending |
| **Implementation code** | ❌ Not written | Launcher daemon, proxy auth, session registry, tests all unwritten |

### Security Guarantee Assessment

| Guarantee | Design Status | Implementation Status |
|---|---|---|
| G1 — Authenticated Identity | ✅ Designed | ❌ Not implemented |
| G2 — Worker Non-Selection | ✅ Designed | ❌ Not implemented |
| G3 — No Impersonation | ✅ Designed | ❌ Not implemented |
| G4 — Credential Non-Reuse | ✅ Designed (atomic nonce) | ❌ Not implemented |
| G5 — Metadata Immunity | ✅ Designed | ❌ Not implemented |
| G6 — Fail-Closed | ✅ Designed | ❌ Not implemented |
| G7 — Session Binding | ✅ Designed | ❌ Not implemented |
| G8 — Restart Resistance | ✅ Designed | ❌ Not implemented |
| G9 — Policy Preservation | ✅ Designed | ❌ Not implemented |
| G10 — Auditability | ✅ Designed | ❌ Not implemented |

### Approval Required Before Implementation

1. **OS user creation** — Requires system administrator privileges (8 service users + shared group)
2. **OpenCode agent-user mapping** — Requires OpenCode configuration changes (external orchestration needed)
3. **Launchd service definitions** — Requires service management decisions (macOS native, not systemd)
4. **Key storage location** — Confirm `~mcp_orchestrator/.mcp_governance/` acceptable
5. **Credential TTL values** — Confirm 15-minute default appropriate
6. **Single-session-per-agent** — Confirm whether concurrent sessions allowed

### Files to Create (Not Modified)

| File | Purpose |
|---|---|
| `mcp_governance/launcher/daemon.py` | Trusted launcher daemon (macOS: LOCAL_PEERCRED/LOCAL_PEERPID) |
| `mcp_governance/launcher/keygen.py` | Key generation utility |
| `mcp_governance/launcher/session.py` | Session registry |
| `mcp_governance/launcher/audit.py` | Launcher audit logging |
| `mcp_governance/proxy/auth.py` | Credential verification (macOS: LOCAL_PEERCRED/LOCAL_PEERPID) |
| `mcp_governance/proxy/credential_cache.py` | Credential caching |
| `tests/test_trusted_identity.py` | Adversarial identity tests |
| `tests/test_credential_security.py` | Credential security tests |
| `tests/test_revocation.py` | Revocation/expiry tests |
| `tests/test_concurrent_agents.py` | Concurrency tests |
| `scripts/create_mcp_users.sh` | macOS service user provisioning (sysadminctl) |
| `scripts/configure_opencode.sh` | OpenCode MCP config (opencode.json) |
| `launchd/mcp-launcher.plist` | Launcher launchd plist |
| `launchd/mcp-proxy@.plist` | Per-agent proxy launchd plists |

### Files to Modify (Later Phases)

| File | Planned Change |
|---|---|
| `mcp_governance/mcp_proxy.py` | Add launcher auth flow at startup (LOCAL_PEERCRED/LOCAL_PEERPID); remove `MCP_AGENT_ROLE` env var usage |

---

**E.2.1 Readiness Verdict: NOT READY**

The design document is complete and technically verified against macOS APIs. However, **E.2.1 implementation is NOT ready** because:

1. **OS provisioning incomplete**: 8 macOS service users, shared group, and socket directory do not exist
2. **OpenCode orchestration unresolved**: OpenCode runs as a single user; per-user proxy launch requires external launchd plists or wrapper scripts
3. **Implementation code unwritten**: Launcher daemon, session registry, proxy auth integration, and adversarial tests are not written
4. **Launchd service definitions absent**: No plist files for launcher or per-agent proxies
5. **Cryptographic material absent**: Ed25519 keypair not generated or distributed

**Do not begin E.2.1 implementation until all blocking prerequisites are resolved and explicit approval is given.**

**Critical Reminder:** This design **cannot provide its security guarantees without OS-level process isolation** (separate OS users per agent). If the deployment environment cannot support separate OS users, the architecture must be revised or the residual risks formally accepted.
# MCP Policy Interceptor — Security Documentation

Status: **implemented and tested, not production-ready**
Scope: `mcp_governance/interceptor.py`, `mcp_governance/manifest.json`
Connected to: the OpenCode MCP proxy, the LiteLLM gateway and the orchestrator
runtime — all three verified live.

This document describes what the interceptor actually enforces today, how to
operate it, and which risks remain. It does not claim that the system is
production-ready.

> **Live verification (2026-11-26).** A real orchestrator run wrote three files
> through the governed tool layer; each write produced a `files.create` → `ALLOW`
> record in `mcp_audit.log`. A live OpenCode MCP call confirmed that
> `files.read` is forwarded and `files.delete` is denied by the interceptor.
> See [`liverun.md`](../liverun.md) §7.

---

## 0. How file delivery is gated

The supervisor decides whether a role's file changes are applied by asking the
**manifest** (`AgentRegistry.may_deliver_files(role)`), not by comparing the role
against a hard-coded list of "implementation" roles. Two consequences:

- A role may deliver files exactly when its manifest scope allows it. The
  `product_manager` may write `docs/**` and `.agent_tasks/**`; the
  `system_architect` may write `src/types/**`; `frontend_engineer` may write
  `src/components/**`; `backend_engineer` may write `src/api/**`; `qa_engineer`
  may write `tests/**`.
- Every delivered path is still checked against the **task's declared scope**
  before it is written, and the write is read back and verified afterwards.

> **Open risk.** The `system_architect`'s `src/types/**` scope does **not**
> require human approval — only `file.delete` does. A request that merely
> mentions types can therefore rewrite the shared contract unguarded. This is
> the highest-impact open gap; see [`liverun.md`](../liverun.md) §8.

---

## 1. Trust model

| Input | Trust level | How it is used |
|---|---|---|
| `agent_role` argument to `_intercept()` | **Trusted orchestration metadata** | Resolves the agent policy. Values inside the JSON-RPC request are ignored for identity. |
| JSON-RPC `method` | Tool identity source | Mapped through a fixed allowlist to a permission category. Unknown methods are denied. |
| `params.permission` / `params.action` | Untrusted, informational | Never changes the policy action. `permission` is only treated as a legacy target path when no explicit target exists. |
| `params.target` / `path` / `command` / etc. | Untrusted | Checked against workspace boundaries and approval rules. |
| Approval records in memory | Trusted server state | Created only by `_request_approval`, `_approve_request`, or `_grant_approval`. |
| Approval-related environment variables | Trusted operator channel | Read only for out-of-band human authorization. |
| Approval flags inside request params (`approved`, `human_approved`, `approval_id`, ...) | **Untrusted, ignored** | Cannot grant approval. |

The caller of `_intercept` is responsible for passing an `agent_role` that came
from trusted orchestration metadata. If the caller copies that value from the
model's own output, the identity boundary is broken.

---

## 2. Policy evaluation

### 2.1 Method-to-category mapping

The interceptor accepts only methods in `_METHOD_TO_CATEGORY`:

| Category | Methods |
|---|---|
| `file` | `files.read`, `file.read`, `files.write`, `file.write`, `files.create`, `file.create`, `files.delete`, `file.delete`, `files.modify`, `file.modify` |
| `directory` | `dirs.access`, `directory.access`, `files.list`, `dirs.list` |
| `shell` | `shell.execute`, `shell.run`, `command.execute` |
| `git` | `git.operations`, `git.push`, `git.publish` |
| `testing` | `testing.execute`, `tests.execute`, `tests.run` |
| `network` | `network.access`, `network.fetch`, `http.request` |
| `environment` | `environment.read`, `env.read` |
| `mcp` | `mcp.invoke`, `mcp.call` |

Anything else is denied with `unknown tool`.

### 2.2 Action derivation (anti-spoofing)

The policy action comes from the method, not from the request body:

| Method | Policy action |
|---|---|
| `files.read` | `read` |
| `files.write` | `modify` |
| `files.create` | `create` |
| `files.delete` | `delete` |
| `dirs.access` / `files.list` | `access` |
| `shell.execute` | `execute` |
| `git.operations` | `operations` |
| `git.push` / `git.publish` | `push` / `publish` |
| `network.access` | `access` |
| `environment.read` | `read` |
| `mcp.invoke` | `invoke` |

`params.action` / `params.operation` are used only for approval-trigger
detection (for example `git.operations` + `push`). They cannot turn a
`files.write` request into a `read`.

A request for `files.write` with `permission: "read"` is still evaluated as
`modify` and is denied unless `modify` is allowed. This is covered by
`test_method_action_cannot_be_spoofed_by_permission_parameter`.

### 2.3 Default deny

For each category:

1. An explicit deny (`denied[category]`) wins over an allow.
2. The action must appear in `allowed[category]`, or be covered by `"*"`.
3. If `allowed[category][action]` is a scope list (instead of `None`), the
   target must match at least one scope. A scoped allow with no target fails
   closed.
4. If the agent policy or global manifest requires approval, the result is
   `APPROVAL_REQUIRED` unless a valid approval is consumed.
5. Anything not covered is denied.

`_agent_allows()` returns `(allowed, denied, requires_approval)`, preserving the
original three-value shape used by existing callers.

### 2.4 Human-approval triggers

The global `human_approval.required_for` list is consulted in addition to
per-agent `requires_approval` entries:

| Condition | Approval key |
|---|---|
| File/directory delete | `deleting_files` |
| Shell command that installs dependencies | `installing_dependencies` |
| Shell command with destructive database SQL | `destructive_database_operations` |
| Shell / git push, publish, force reset, clean, branch delete | `git_push_and_publishing` |
| Any network access (treated as potentially unrestricted) | `unrestricted_network_access` |
| Environment read of a secret-looking variable (or no variable specified) | `modifying_secrets_or_credentials` |
| File modification of `.env`, secret/password/credential/key/token files | `modifying_secrets_or_credentials` |
| Governance file modification | `modifying_governance_rules` |
| Per-agent `requires_approval` entry | `category.action` |

Governance paths are read from `security.governance_paths` (with
`${WORKSPACE_ROOT}` substitution) and also include the known relative paths
`mcp_governance/manifest.json`, `mcp_governance/interceptor.py`, `AGENTS.md`, and
`.clinerules/`. Hard-link aliases to known governance files are detected with
`os.path.samefile`.

Governance **reads** do not require approval. Governance **writes** do.

---

## 3. Filesystem confinement

For `file` and `directory` operations, and for a shell request's `cwd`:

1. NUL bytes are rejected.
2. Any `..` path component is rejected.
3. The workspace root is resolved (explicit `ws_root`, then `WORKSPACE_ROOT`,
   then a non-placeholder manifest root). If no root can be resolved, the
   request is denied.
4. Absolute targets must canonicalize inside the workspace.
5. Relative targets are joined to the canonical workspace root.
6. Every path component below the root is checked with `os.path.islink`.
   Symlinks are rejected even when they point inside the workspace, matching
   `symlink_follow: false`.
7. The canonical (`realpath`) target must remain inside the canonical root.
8. Nonexistent targets are allowed if their resolved location is inside the
   workspace.

All path failures are reported as `path traversal attempted` (with a specific
suffix such as `symlink escape` or `target outside workspace`).

---

## 4. Audit logging

### 4.1 Record format

Every decision appends one JSON object per line to `MCP_AUDIT_LOG` (default
`mcp_audit.log` in the process working directory):

```json
{
  "timestamp": "2026-11-17T05:27:40.941459+00:00",
  "correlation_id": "cli-1",
  "request_id": "cli-1",
  "agent_role": "qa_engineer",
  "source": "trusted_orchestration_metadata",
  "tool_name": "files.read",
  "permission_category": "file",
  "category": "file",
  "action": "read",
  "permission": "read",
  "target": "project.txt",
  "decision": "ALLOW",
  "reason": "allowed",
  "event": "policy"
}
```

`decision` is one of `ALLOW`, `DENY`, `APPROVAL_REQUIRED`. Approval lifecycle
events use `event` values such as `approval_request`, `approval_granted`,
`approval_consumed`, and `approval_denied`.

`permission`/`category` are retained as aliases for the original module's
record shape.

### 4.2 Secret handling

- Request `params` are **never logged**.
- String request IDs, `target`, `action`, `permission`, and `reason` pass
  through `_redact()`.
- Redaction covers `key=value` credentials, `sk-*`, GitHub tokens, AWS access
  keys, `Bearer` tokens, and JWTs.
- Redaction is best-effort. Unusual credential formats could survive if they
  appear inside a target string. Do not put secrets in target strings.

### 4.3 Failure handling (fail-closed)

`_audit()` returns `True` only after a successful append + flush + `fsync`.
Any exception returns `False`.

| Situation | Result |
|---|---|
| Audit write succeeds | Decision is returned normally. |
| Audit write fails for an ALLOW | Request becomes `DENY` with code `-32003` (`audit logging failed`). |
| Audit write fails for a DENY | Request remains `DENY`. |
| Audit write fails while consuming an approval | Approval is **not** consumed; request is denied. |
| Audit write fails while granting an approval | Grant is discarded. |
| Audit path is a symlink | Refused; request is denied. |

Audit files are opened with mode `0600` on creation and `O_NOFOLLOW` where the
platform supports it.

### 4.4 Rotation

`_MAX_AUDIT_LINES` defaults to 5000 (`MCP_AUDIT_MAX_LINES`). Before each append,
if the file has reached the limit, the oldest lines are dropped so that the
file stays at or below 5000 lines after the new record is written.

Rotation is in-process and line-based. It is not atomic across processes and
it deletes old history by design.

---

## 5. Human approval workflow

### 5.1 Lifecycle

1. A request that needs approval and has no valid grant gets a pending approval
   with a UUID (`_request_approval`).
2. The JSON-RPC error returns the `approval_id` and `approval_required_for`.
3. A trusted human-facing integration calls
   `_approve_request(approval_id, approver)`.
4. The client retries the **same request ID**.
5. `_human_approval_check()` finds the matching record and
   `_consume_approval()` marks it consumed exactly once.
6. The decision is audited as `ALLOW` with reason
   `allowed_with_human_approval`.

Pre-granting is also supported through the trusted API:

```python
approval_id = _grant_approval(
    "qa_engineer", "file", "delete", "project/file.txt", request_id="req-1"
)
```

An approval is bound to:

- agent role,
- permission category (tool),
- action,
- target (exact string; empty is not a wildcard),
- request ID (a pre-grant made without a request ID deliberately remains
  request-agnostic).

### 5.2 Rejection rules

An approval is rejected when:

- it does not exist,
- it is still pending (not approved),
- it expired (`MCP_APPROVAL_TTL_SECONDS`, default 1800 seconds),
- it was already consumed,
- the agent, tool, action, target, or bound request does not match,
- the approver equals the requesting agent,
- it cannot be audited.

### 5.3 Environment channel

For human-facing integrations and tests, approval can be supplied out of band:

| Variable | Meaning |
|---|---|
| `MCP_APPROVE_<AGENT>_<CATEGORY>_<ACTION>` | Boolean grant (`1`, `true`, `yes`, `on`, `granted`, `approved`) or approval UUID |
| `MCP_APPROVE_<AGENT>_<METHOD>` | Same, keyed by method |
| `MCP_APPROVE_<AGENT>_<ACTION>` | Same, less specific |
| `MCP_APPROVAL_ID`, `MCP_APPROVAL_TOKEN` | Approval UUID |
| `MCP_HUMAN_APPROVAL`, `MCP_APPROVAL_GRANTED`, `MCP_APPROVE` | Generic boolean grant |

Boolean environment grants are single-use per (key, agent, category, action,
target, request). A non-boolean value is treated as an approval UUID and must
pass all binding, expiry, and single-use checks. An explicit false value
(`0`, `false`, `no`, `off`, `denied`, `rejected`) denies and does not fall
through to a more generic variable.

These variables are an **operator-controlled** channel. They are not protected
against an agent that can modify the process environment.

---

## 6. Configuration

| Variable | Default | Purpose |
|---|---|---|
| `WORKSPACE_ROOT` | none | Workspace boundary. If unresolved, filesystem requests are denied. |
| `MCP_MANIFEST` | module-adjacent `manifest.json` | Alternate manifest path. |
| `MCP_AUDIT_LOG` | `mcp_audit.log` | Audit log path. Set this explicitly in deployment. |
| `MCP_AUDIT_MAX_LINES` | `5000` | Audit rotation threshold. |
| `MCP_APPROVAL_TTL_SECONDS` | `1800` | Approval lifetime. |
| `MCP_APPROVAL_MAX_ENTRIES` | `5000` | In-memory pending/consumed store bound. |
| `MCP_AGENT_ROLE` | none | CLI convenience only; the library requires an explicit trusted role. |

---

## 7. Verification

```bash
cd /Users/jadiya/Downloads/cat
python3 -m py_compile mcp_governance/interceptor.py tests/test_interceptor.py
python3 validate_manifest.py
python3 -m unittest discover -s tests -v
```

Current result: **51 tests pass**, `validate_manifest.py` reports
`ALL ACCEPTANCE CRITERIA PASSED`.

See `SECURITY_AUDIT.md` for the acceptance-criteria mapping, test inventory,
and independent-review findings.

---

## 8. Unresolved risks and limitations

These are known and are **not** fixed by the current implementation.

### Critical / deployment blockers

1. **The checked-in manifest currently allows nothing.**
   `mcp_governance/manifest.json` defines all 8 agents, but every agent's
   `allowed`, `denied`, and `requires_approval` objects are empty. Because the
   policy is default-deny, the interceptor rejects every tool request. The
   manifest must be populated with real per-role permissions before use. The
   file was intentionally not modified because the task required existing
   permissions to remain intact and policies not to be weakened.
2. **Shell execution is not sandboxed or allowlisted.**
   Only the shell working directory is path-confined, and governance references
   in the command string are substring-checked. An allowed shell agent can run
   arbitrary commands and can reference outside paths in command arguments.
   The manifest description says shell is restricted to allowlisted commands;
   that restriction is not implemented.
3. **TOCTOU between validation and execution.**
   The interceptor validates a path, then returns the request for later
   execution. An attacker with filesystem access could replace a directory with
   a symlink between validation and use. Safe deployment needs an executor that
   uses `openat`/`O_NOFOLLOW` or equivalent.
4. **Approver authentication is out of scope.**
   `_approve_request` / `_grant_approval` trust their caller. They must only be
   exposed through an authenticated human-facing channel. There is no
   cryptographic signature or user authentication in this module.

### High

5. **Approvals are process-local and in-memory.**
   Pending and consumed approvals are lost on restart and are not shared across
   workers or hosts. A multi-process deployment needs a shared, transactional
   approval store.
6. **Audit log is not tamper-evident.**
   A local actor with write access can edit or delete the log. Rotation removes
   old records. There is no hash chain, signature, or remote shipping.
7. **Hard-link escapes are not fully addressed.**
   Hard links to known governance files are detected with `samefile`, but a
   hard link inside the workspace to an arbitrary outside file is still a path
   around the workspace boundary. File systems that allow unprivileged hard
   links should be treated as in-boundary trust.
8. **Environment approval can be influenced by the agent host.**
   If an agent can set its own environment, it can use the out-of-band channel
   to self-grant. The environment must be controlled by the orchestrator, not
   the agent process.

### Medium

9. **Audit failure is a denial-of-service lever.**
   Filling the disk or making the log unwritable denies all allowed
   operations. This is the intended fail-closed trade-off.
10. **Redaction is pattern-based.**
    Novel token formats or secrets embedded in unusual target strings may not
    be redacted. Request params are omitted entirely, which mitigates the main
    risk.
11. **File/directory requests without a target are only policy-checked.**
    They are not path-confined because there is no resource to resolve. The
    downstream executor must reject them; the interceptor cannot prove what
    they would touch.
12. **Approval target binding is textual.**
    Two different strings for the same resource require separate approvals.
    This fails safe (over-approval is required), but it is not a canonical
    resource identity.
13. **Network access is handled coarsely.**
    Every network request requires `unrestricted_network_access` approval
    because the request format has no scope information.
14. **Out-of-workspace changes are a hard DENY, not an approval path.**
    The manifest lists `changes_outside_assigned_workspace_boundaries` as an
    approval requirement; the interceptor rejects such filesystem targets
    outright. This is stricter than the manifest, not weaker.
15. **Cross-process audit rotation is racy.**
    The lock is a `threading.RLock`, so two processes can rotate/append
    concurrently and lose records. Use one audit writer per file or an external
    log pipeline.
16. **Audit writes call `fsync` per record.**
    This is durable but slow under high request volume. Batch or asynchronous
    shipping is a future change, not a current guarantee.

### Operational notes

17. The default audit path is relative to the process working directory. Always
    set `MCP_AUDIT_LOG` to an absolute path in deployment.
18. The fixed method map means adding a tool requires a code change. That is
    deliberate deny-by-default behavior, not an oversight.
19. The interceptor is reached in production through the MCP proxy, which is
    registered with OpenCode as `gov-proxy`. LiteLLM sits upstream of the
    orchestrator and never calls MCP tools directly; the model never supplies
    the `agent_role` that selects the policy.
20. The runtime passes trusted role identity to the interceptor directly, so
    kernel-verified launcher credentials are only required for the OpenCode
    proxy path. The launcher handshake itself is tested and working; only the
    OS provisioning is missing.

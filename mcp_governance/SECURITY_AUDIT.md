# Security Audit Report — MCP Policy Interceptor

> **⚠️ Point-in-time record — 2026-11-17.**
> This audit describes the interceptor as it stood on that date. The
> interceptor itself is unchanged in its enforcement rules; the surrounding
> runtime has since been connected and verified live (a real orchestrator run
> wrote files through the governed tool layer, each write logged `ALLOW` in
> `mcp_audit.log`).
> The test counts below are as recorded at audit time — the suite is now
> **172 tests**, of which 77 are interceptor tests.
> **Current state:** [`SECURITY.md`](SECURITY.md), `logbook.md` §B,
> [`liverun.md`](../liverun.md) §7–8.

Date: 2026-11-17
Audited artifacts:

- `mcp_governance/interceptor.py` (1,681 lines)
- `mcp_governance/manifest.json` (unchanged by this task)
- `tests/test_interceptor.py` (51 tests)

Verification environment: macOS, Python 3.14.10, no third-party packages.

Status: **security features implemented and verified by the test suite. Not
production-ready. See residual risks below and in `SECURITY.md`.**

---

## 1. Executive summary

The interceptor now enforces default-deny policy, method-derived actions,
workspace path confinement, structured audit logging with fail-closed behavior,
and a UUID-bound human approval workflow with TTL, single-use consumption, and
binding checks.

The test suite covers 51 positive and negative cases. All 51 pass:

```text
Ran 51 tests in 0.049s

OK
```

`validate_manifest.py` reports:

```text
ALL ACCEPTANCE CRITERIA PASSED
```

No authorization bypass was found in the covered threat model (untrusted
request body, trusted orchestration identity, local filesystem). Several
operational limitations remain and are documented in section 6.

**Important:** the checked-in manifest currently grants nothing. All eight
agents have empty `allowed`/`denied`/`requires_approval` maps, so default-deny
rejects every tool request. This is a deployment blocker, not a code bug. It is
recorded as finding F-01.

---

## 2. Commands and evidence

```bash
cd /Users/jadiya/Downloads/cat

python3 -m py_compile mcp_governance/interceptor.py tests/test_interceptor.py
# exit 0

python3 validate_manifest.py
# ALL ACCEPTANCE CRITERIA PASSED

python3 -m unittest discover -s tests -v
# Ran 51 tests ... OK
```

CLI smoke test (custom temporary manifest that allows `file.read`):

```text
$ python3 mcp_governance/interceptor.py --agent qa_engineer \
    '{"jsonrpc":"2.0","id":"cli-1","method":"files.read",
      "params":{"permission":"read","path":"project.txt"}}'
{
  "jsonrpc": "2.0",
  "id": "cli-1",
  "method": "files.read",
  "params": {
    "permission": "read",
    "path": "project.txt"
  }
}
```

The corresponding audit line was persisted:

```json
{"timestamp":"2026-11-17T05:27:40.941459+00:00","correlation_id":"cli-1",
 "request_id":"cli-1","agent_role":"qa_engineer",
 "source":"trusted_orchestration_metadata","tool_name":"files.read",
 "permission_category":"file","category":"file","action":"read",
 "permission":"read","target":"project.txt","decision":"ALLOW",
 "reason":"allowed","event":"policy"}
```

Manifest integrity:

```text
sha256  d89f77ddc1bfc0e8f384d1c23b777981abb8627195a0459d89e12e2438a04292
        mcp_governance/manifest.json
```

The repository is not under Git, so a historical diff cannot be produced. The
manifest was not edited during this task; the checksum is the current evidence.

---

## 3. Acceptance criteria mapping

| # | Criterion | Status | Evidence |
|---|---|---|---|
| 1 | `_audit()` is genuinely implemented and persists records | **PASS** | `_audit()` at `interceptor.py:769`; JSONL append + flush + `fsync`; `_audit` returns `False` on any failure. Tests: `test_allow_is_persisted_with_trusted_identity_and_correlation`, `test_deny_is_persisted`. |
| 2 | Audit records are verifiably persisted to file | **PASS** | Tests read the file through `_read_audit_log()` and assert timestamp, agent, category, action, target, decision, reason, request/correlation ID. CLI smoke test above. |
| 3 | Approval workflow is functional and fail-closed | **PASS** | Missing/invalid approval → `APPROVAL_REQUIRED`; approval grant → ALLOW once; reuse/expiry/mismatch/self-approval → denied. Tests in `ApprovalWorkflowTests`. |
| 4 | Approval cannot be forged through ordinary tool parameters | **PASS** | Request params are never consulted for approval. Test `test_forged_approval_in_tool_parameters_is_ignored` sends `approved`, `human_approved`, `approval_id`, `approver`, and still gets `APPROVAL_REQUIRED`. |
| 5 | All critical security tests pass | **PASS** | 51/51 tests pass (`Ran 51 tests ... OK`). |
| 6 | Existing manifest permissions remain intact | **PASS (unchanged)** | `manifest.json` was not edited; `validate_manifest.py` passes; test `test_existing_manifest_is_valid_and_complete` asserts the 8 agents and 8 approval keys remain. **Note:** the existing policies are empty (F-01). |
| 7 | Unresolved risks are documented | **PASS** | `SECURITY.md` section 8; section 6 below. |

---

## 4. Threat scenarios exercised

### 4.1 Identity and tool selection

| Scenario | Expected | Test |
|---|---|---|
| Unknown agent | DENY | `test_unknown_agent_is_denied_and_audited` |
| Empty/`None` agent identity | rejected | `test_resolve_agent_rejects_unknown_and_empty_identity` |
| Unknown method/tool | DENY | `test_unknown_tool_is_denied_and_audited` |
| Self-declared identity in request body | ignored; trusted role used | `test_allow_is_persisted_with_trusted_identity_and_correlation` |
| Action spoofing via `params.permission` | method action wins; DENY | `test_method_action_cannot_be_spoofed_by_permission_parameter` |
| Default deny | DENY | `test_agent_allows_allow_deny_and_default`, `test_existing_manifest_denies_by_default` |

### 4.2 Audit

| Scenario | Expected | Test |
|---|---|---|
| ALLOW persisted | record written | `test_allow_is_persisted_with_trusted_identity_and_correlation` |
| DENY persisted | record written | `test_deny_is_persisted` |
| Audit write failure | ALLOW becomes DENY (`-32003`) | `test_audit_failure_denies_execution` |
| Audit path is a symlink | refused; DENY | `test_audit_log_symlink_is_refused` |
| Secret values in target | redacted | `test_secrets_are_redacted` |
| Secrets in request params | never written | `test_request_params_are_not_logged` |
| Secret in request ID | redacted in audit | `test_secret_in_request_id_is_redacted` |
| Rotation bound | ≤ limit lines | `test_audit_log_rotation_is_bounded` |

### 4.3 Approvals

| Scenario | Expected | Test |
|---|---|---|
| No approval | `APPROVAL_REQUIRED` | `test_approval_required_is_fail_closed` |
| Store grant | ALLOW once | `test_approval_granted_via_store_is_single_use` |
| Method-name binding | ALLOW | `test_approval_granted_using_method_name_binding` |
| Env boolean grant | ALLOW once | `test_approval_granted_via_environment` |
| Env approval UUID | ALLOW once | `test_approval_token_via_environment` |
| Explicit env `false` | denied | `test_approval_denied_by_explicit_environment_value` |
| Expired approval | rejected | `test_approval_expiration_rejected` |
| Expired pending request | cannot be approved | `test_expired_pending_approval_cannot_be_approved` |
| Reused approval | rejected | `test_approval_reuse_rejected` |
| Agent/tool/action/target/request mismatch | rejected, original not consumed | `test_approval_mismatches_rejected_without_consuming` |
| Agent self-approval | rejected | `test_agent_self_approval_rejected` |
| Forged params | ignored | `test_forged_approval_in_tool_parameters_is_ignored` |
| Pending approval + retry | ALLOW once, request-bound | `test_pending_approval_can_be_approved_and_is_request_bound` |
| Audit failure during grant/consume | fail-closed; recoverable | `test_approval_audit_failure_prevents_grant_and_consumption`, `test_consumption_audit_failure_is_fail_closed_and_recoverable` |

### 4.4 Filesystem

| Scenario | Expected | Test |
|---|---|---|
| Relative path inside workspace | ALLOW | `test_relative_inside_workspace_allowed` |
| Absolute path inside workspace | ALLOW | `test_absolute_inside_workspace_allowed` |
| Nonexistent target inside workspace | ALLOW | `test_nonexistent_target_inside_workspace_allowed` |
| `../..` traversal | DENY | `test_parent_directory_traversal_denied` |
| Nested traversal | DENY | `test_nested_parent_traversal_denied` |
| Absolute path outside | DENY | `test_absolute_path_outside_workspace_denied` |
| Direct symlink outside | DENY | `test_symlink_to_outside_workspace_denied` |
| Nested symlink directory outside | DENY | `test_nested_symlink_to_outside_workspace_denied` |
| Symlink inside (symlink_follow false) | DENY | `test_symlink_inside_workspace_is_still_denied` |
| Governance write | `APPROVAL_REQUIRED` | `test_governance_manifest_modification_requires_approval` |
| Governance hard-link alias | `APPROVAL_REQUIRED` | `test_hard_link_alias_to_governance_file_requires_approval` |
| Governance read | ALLOW (no approval) | `test_governance_read_does_not_require_approval` |
| Shell `cwd` outside | DENY | `test_shell_working_directory_outside_workspace_denied` |

---

## 5. Findings

Severity reflects impact in the intended deployment (a policy boundary in front
of agent tool execution).

### F-01 — Critical — Manifest grants no permissions

`mcp_governance/manifest.json` lines 65–112 define eight agents, but every
agent has `"allowed": {}`, `"denied": {}`, and `"requires_approval": {}`.
Default-deny therefore rejects every request. `validate_manifest.py` does not
detect this because it checks for section presence, not for non-empty policy.

Impact: the interceptor is safe but unusable. Any deployment as-is denies all
agent work.

Recommendation: author explicit least-privilege allow lists per role, keep the
existing deny/approval lists, and re-run the test suite plus manifest
validation. This was not changed because the task explicitly required existing
manifest permissions to remain intact.

### F-02 — High — Shell commands are not sandboxed or allowlisted

Path confinement is applied to file/directory targets and to a shell request's
`cwd`. Shell command arguments are not parsed for absolute paths, `..`, or
allowlisted commands. Governance references in a command are only
substring-checked.

Impact: an agent with `shell.execute` permission can run arbitrary commands and
reference resources outside the workspace, subject only to OS permissions. The
manifest description claims command allowlisting; it is not implemented.

Recommendation: execute shell commands in a sandbox/container, pass an explicit
allowlist, and enforce it in the executor (not only in this interceptor).

### F-03 — High — Time-of-check / time-of-use path race

`_validate_filesystem_target()` resolves and checks a path, then `_intercept()`
returns the request for later execution. A local actor can replace a directory
with a symlink between those steps.

Impact: path confinement can be bypassed by a concurrent local attacker.

Recommendation: the executor must open files relative to a workspace directory
file descriptor with `O_NOFOLLOW`/`openat`, or use an equivalent race-free
mechanism. The interceptor cannot close this race alone.

### F-04 — High — Approvals are process-local

Approval records live in module-level dictionaries. They are lost on restart and
are not shared between processes or hosts. The thread lock does not coordinate
processes.

Impact: a restart forces re-approval (availability), and a multi-worker
deployment could have inconsistent approval state. It does not create an
authorization bypass by itself.

Recommendation: use a transactional shared store with atomic consume and TTL
for multi-process deployment.

### F-05 — High — Audit log is not tamper-evident

The log is JSONL on local disk. Anyone with write access can edit, truncate, or
delete it. Rotation drops the oldest records and is not atomic across
processes.

Impact: an attacker with local filesystem access can hide activity. The log is
not suitable as sole forensic evidence.

Recommendation: ship records to an append-only remote sink, or maintain a hash
chain/signature and restrict file permissions. Current creation mode is `0600`
and writes refuse a final-component symlink.

### F-06 — Medium — Approver identity is not authenticated by this module

`_approve_request()` and `_grant_approval()` trust their caller. There is no
signature, password, or user authentication.

Impact: if the trusted interface is exposed to agent-controlled code, the agent
can approve its own request (the `approver == agent_role` check is only a
guardrail, not authentication).

Recommendation: expose approval only through an authenticated human channel and
record the authenticated approver identity.

### F-07 — Medium — Environment approval channel is operator-trusted only

Boolean grants in `MCP_APPROVE_*` / `MCP_APPROVAL_*` one-shot variables are
accepted from the process environment. If the agent process can modify its own
environment, it can self-grant.

Impact: environment-based approval is an operational control, not a
cryptographic one.

Recommendation: set approval variables only in the supervisor process and never
from agent-controlled code. Prefer approval UUIDs over boolean grants.

### F-08 — Medium — File operations with no target are not path-confined

If a file/directory request has no target, `_validate_filesystem_target()`
returns success and only policy is checked. The interceptor cannot prove what
resource the operation would touch.

Impact: a malformed request could be allowed if policy permits the action; the
downstream executor must reject it.

Recommendation: require a target in the executor and treat missing targets as
malformed. A future interceptor revision should likely deny them outright.

### F-09 — Medium — Hard links can cross the workspace boundary

`realpath` does not resolve hard links. A hard link inside the workspace to an
outside file is still inside by path and outside by inode. Known governance
files are compared with `os.path.samefile`, but arbitrary outside files are not
detectable.

Impact: an agent able to create or use hard links may read/write outside data.

Recommendation: reject `st_nlink > 1` for sensitive operations or run on a
filesystem/namespace where agents cannot create hard links.

### F-10 — Medium — Audit failure is a denial-of-service lever

Fail-closed audit means an attacker who fills the disk or makes the log
unwritable can block all allowed operations.

Impact: availability, not confidentiality/integrity.

Recommendation: monitor disk/log health and reserve space for audit records.
Keep the fail-closed behavior.

### F-11 — Medium — Redaction is best-effort

`_redact()` covers common key/value patterns and token prefixes. It cannot
recognize every credential format. Request params are not logged at all, which
removes the largest exposure.

Impact: a novel secret format embedded in a target string could appear in the
log.

Recommendation: never place secrets in target strings; add organization-specific
redaction patterns; consider hashing targets.

### F-12 — Low — Coarse network approval and textual target binding

All network access requires `unrestricted_network_access` approval because the
request has no scope information. Approval targets are matched as exact strings,
not canonical resources, so equivalent paths require separate approvals.

Impact: extra approval friction, not a bypass.

### F-13 — Low — Governance detection for shell is substring-based

A shell command that references a governance file through obfuscation
(concatenation, variable expansion, alternate separators) may not be detected as
a governance modification. The shell is already unsandboxed (F-02), so this is
not an additional escape of the policy model in practice.

### Defects found and fixed during this audit

These were found by reviewing the first implementation and are now covered by
tests:

| Defect | Fix | Test |
|---|---|---|
| Request body could claim a milder action than the method | Policy action always derived from method | `test_method_action_cannot_be_spoofed_by_permission_parameter` |
| Empty scoped allow list behaved as “unrestricted” | Empty list denies; missing target denies | `test_agent_allows_enforces_scoped_paths` |
| Empty approval target acted as a wildcard | Exact target binding | `test_approval_mismatches_rejected_without_consuming` |
| Hard-link alias to governance file bypassed detection | `os.path.samefile` check | `test_hard_link_alias_to_governance_file_requires_approval` |
| Audit log could be a symlink to another file | Final-component symlink refused; `O_NOFOLLOW` | `test_audit_log_symlink_is_refused` |
| Explicit false env approval fell through to generic grant | Explicit false is terminal DENY | `test_approval_denied_by_explicit_environment_value` |
| Request ID could carry a secret into the audit log | String IDs pass through `_redact()` | `test_secret_in_request_id_is_redacted` |
| Scope without a target bypassed scope evaluation | Fail closed when scoped and target absent | `test_agent_allows_enforces_scoped_paths` |

---

## 6. Residual risk register

The full list is in `SECURITY.md` section 8. The highest-impact items are:

1. F-01 manifest grants nothing (deployment blocker).
2. F-02 shell execution is arbitrary.
3. F-03 TOCTOU between validation and execution.
4. F-04 approvals are process-local.
5. F-05 audit log is not tamper-evident.
6. F-06/F-07 approver and environment channels depend on operator discipline.
7. F-09 hard links can cross the workspace boundary.

---

## 7. Scope exclusions

- No OpenCode integration was added.
- No LiteLLM configuration was changed.
- No production deployment, load test, or multi-process test was performed.
- No cryptographic approval signature or authenticated human UI was built.
- No external dependencies were introduced; the module uses only the standard
  library.

---

## 8. Conclusion

The acceptance criteria are met by the implementation and the 51-test suite.
The interceptor is safe by default and fail-closed for the tested threat model,
but it is **not production-ready** because the manifest grants nothing, shell
execution is unsandboxed, approval state is process-local, and the audit log is
not tamper-evident. Those are documented operational risks, not hidden claims of
completeness.

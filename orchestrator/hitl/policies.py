"""Escalation policies for operations that require human authorization.

This engine answers one question: *does this operation require a human
approval?*  It deliberately does **not** grant filesystem, shell or tool
permissions.  A satisfied HITL approval is only one input; the existing
manifest/interceptor governance must still authorize the operation separately.

Policies are deterministic and local.  No LLM is involved in deciding whether
a human approval is required or valid.
"""

from __future__ import annotations

import fnmatch
import json
import os
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .models import (
    ApprovalRequest,
    ApprovalStatus,
    RiskLevel,
    ValidationError,
    highest_risk,
    parse_iso,
    utc_now,
)

_SECRET_FILE_RE = re.compile(
    r"(?i)(^\.env(\..*)?$|(^|/)(secrets?|credentials?)(/|$)|"
    r".*\.(pem|key|p12|pfx)$|.*(secret|password|passwd|credential|private[_-]?key|token).*)"
)
_INSTALL_RE = re.compile(
    r"(?i)\b(pip3?|npm|yarn|pnpm|brew|apt(?:-get)?|gem|cargo|go|poetry|uv)\s+"
    r"(install|add|get|update|upgrade)\b"
)
_DESTRUCTIVE_DB_RE = re.compile(
    r"(?i)\b(drop\s+(table|database|schema)|truncate\s+table|delete\s+from)\b"
)
_DESTRUCTIVE_GIT_RE = re.compile(
    r"(?i)\bgit\s+(push|publish|reset\s+--hard|clean\s+-[a-z]*f|branch\s+-D)\b"
)
_SHELL_RE = re.compile(r"(?i)\b(rm\s+-rf|sudo|chmod\s+777|mkfs|dd\s+if=)")


@dataclass(frozen=True)
class ActionContext:
    """Normalised description of the operation the orchestrator wants to run."""

    action: str
    category: str = ""
    target: str = ""
    agent: str = ""
    run_id: str = ""
    task_id: str = ""
    declared_action: str = ""
    workspace: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_requested_action(
        cls,
        requested_action: Mapping[str, Any],
        *,
        agent: str = "",
        run_id: str = "",
        task_id: str = "",
        workspace: str = "",
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> "ActionContext":
        action = str(
            requested_action.get("action")
            or requested_action.get("operation")
            or requested_action.get("declared_action")
            or ""
        ).strip()
        category = str(requested_action.get("category") or "").strip().lower()
        target = str(requested_action.get("target") or requested_action.get("path") or "").strip()
        declared = str(requested_action.get("declared_action") or "").strip()
        return cls(
            action=action,
            category=category,
            target=target,
            agent=agent,
            run_id=run_id,
            task_id=task_id,
            declared_action=declared,
            workspace=workspace,
            metadata=dict(metadata or {}),
        )


@dataclass(frozen=True)
class PolicyDecision:
    required: bool
    policy_key: Optional[str]
    risk_level: RiskLevel
    reason: str
    explanation: str
    matched_rules: Tuple[str, ...] = ()

    def as_dict(self) -> Dict[str, Any]:
        return {
            "required": self.required,
            "policy_key": self.policy_key,
            "risk_level": self.risk_level.value,
            "reason": self.reason,
            "explanation": self.explanation,
            "matched_rules": list(self.matched_rules),
        }


@dataclass(frozen=True)
class ExecutionAuthorization:
    allowed: bool
    approval_required: bool
    approval_satisfied: bool
    governance_required: bool
    policy_key: Optional[str]
    risk_level: RiskLevel
    approval_id: Optional[str]
    reason: str
    matched_rules: Tuple[str, ...] = ()

    def as_dict(self) -> Dict[str, Any]:
        return {
            "allowed": self.allowed,
            "approval_required": self.approval_required,
            "approval_satisfied": self.approval_satisfied,
            "governance_required": self.governance_required,
            "policy_key": self.policy_key,
            "risk_level": self.risk_level.value,
            "approval_id": self.approval_id,
            "reason": self.reason,
            "matched_rules": list(self.matched_rules),
            "note": (
                "HITL approval never grants filesystem, shell or tool permissions."
                " The existing manifest/interceptor governance must still authorize"
                " the operation independently."
            ),
        }


Matcher = Callable[[ActionContext], Optional[str]]


@dataclass(frozen=True)
class EscalationPolicy:
    key: str
    description: str
    risk_level: RiskLevel
    matcher: Matcher
    explanation: str

    def match(self, context: ActionContext) -> Optional[str]:
        return self.matcher(context)


def _norm_target(target: str, workspace: str = "") -> str:
    raw = (target or "").replace("\\", "/").strip()
    if not raw:
        return ""
    if os.path.isabs(raw) and workspace:
        try:
            raw = os.path.relpath(os.path.realpath(raw), os.path.realpath(workspace))
        except (OSError, ValueError):
            pass
    normalized = posixpath.normpath(raw)
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def _under(target: str, prefix: str) -> bool:
    target = target.strip("/")
    prefix = prefix.strip("/")
    return target == prefix or target.startswith(prefix + "/")


def _path_matches(target: str, patterns: Iterable[str]) -> bool:
    if not target:
        return False
    for pattern in patterns:
        if fnmatch.fnmatch(target, pattern):
            return True
        if pattern.endswith("/**") and _under(target, pattern[:-3]):
            return True
        if target == pattern:
            return True
    return False


def _action_in(context: ActionContext, *names: str) -> bool:
    values = {
        context.action.lower(),
        context.declared_action.lower(),
        f"{context.category}.{context.action}".lower(),
    }
    return any(name.lower() in values for name in names)


def _metadata_true(context: ActionContext, key: str) -> bool:
    value = context.metadata.get(key)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


# ---------------------------------------------------------------------------
# Default policy set
# ---------------------------------------------------------------------------


def _governance(context: ActionContext) -> Optional[str]:
    target = _norm_target(context.target, context.workspace)
    if _under(target, "mcp_governance") or _under(target, ".clinerules") or target == "AGENTS.md":
        return "target is a governance rule or governance implementation file"
    if _metadata_true(context, "governance_modification"):
        return "operation is marked as a governance modification"
    if _action_in(context, "governance.modify", "governance.change"):
        return "operation is a governance modification"
    return None


def _shared_contract(context: ActionContext) -> Optional[str]:
    target = _norm_target(context.target, context.workspace)
    if _under(target, "src/types"):
        return "target is the shared contract under src/types/"
    if _metadata_true(context, "shared_contract") or _metadata_true(context, "shared_contract_change"):
        return "operation changes a shared contract"
    return None


def _permissions(context: ActionContext) -> Optional[str]:
    target = _norm_target(context.target, context.workspace)
    if target in ("permission_matrix.json", "mcp_governance/manifest.json", ".mcp.json"):
        return "target controls agent permissions"
    if _action_in(context, "permission.modify", "permission.grant", "permission.revoke"):
        return "operation modifies permissions"
    if _metadata_true(context, "permission_modification"):
        return "operation is marked as a permission modification"
    return None


def _secrets(context: ActionContext) -> Optional[str]:
    target = _norm_target(context.target, context.workspace)
    if target and _SECRET_FILE_RE.search(target):
        return "target looks like a secret, credential or environment file"
    if context.category == "environment":
        return "operation touches environment or credential state"
    if _action_in(context, "secret.read", "secret.modify", "credential.modify"):
        return "operation modifies secrets or credentials"
    return None


def _deleting(context: ActionContext) -> Optional[str]:
    if context.category in ("file", "directory") and _action_in(
        context, "delete", "remove", "unlink", "rmdir"
    ):
        return "operation deletes a file or directory"
    if _action_in(context, "file.delete", "directory.delete", "delete"):
        return "operation deletes data"
    return None


def _dependency_install(context: ActionContext) -> Optional[str]:
    target = context.target or ""
    if _action_in(context, "dependency.install", "package.install", "install"):
        return "operation installs dependencies"
    if _INSTALL_RE.search(target):
        return "command installs dependencies"
    return None


def _destructive_db(context: ActionContext) -> Optional[str]:
    if _DESTRUCTIVE_DB_RE.search(context.target or "") or _DESTRUCTIVE_DB_RE.search(
        context.action or ""
    ):
        return "operation is destructive to a database"
    if _action_in(context, "database.drop", "database.truncate", "database.delete"):
        return "operation is destructive to a database"
    return None


def _git_publish(context: ActionContext) -> Optional[str]:
    if _action_in(context, "git.push", "git.publish", "publish", "release"):
        return "operation publishes or pushes code"
    if _DESTRUCTIVE_GIT_RE.search(context.target or ""):
        return "git command is destructive or publishes code"
    return None


def _network(context: ActionContext) -> Optional[str]:
    if context.category == "network":
        return "operation requests unrestricted network access"
    if _action_in(context, "network.access", "network.open"):
        return "operation requests network access"
    return None


def _protected_directory(context: ActionContext) -> Optional[str]:
    target = _norm_target(context.target, context.workspace)
    if _under(target, ".git") or _under(target, ".clinerules"):
        return "target is a protected repository directory"
    if target in ("AGENTS.md", ".gitignore", "opencode.json"):
        return "target is a protected repository control file"
    return None


def _high_impact_integration(context: ActionContext) -> Optional[str]:
    if _action_in(
        context,
        "integration.deploy",
        "deploy",
        "release",
        "migration.apply",
        "infrastructure.apply",
    ):
        return "operation is a high-impact integration or deployment step"
    if _metadata_true(context, "high_impact"):
        return "operation is explicitly marked high-impact"
    return None


def _outside_workspace(context: ActionContext) -> Optional[str]:
    target = context.target or ""
    normalized = _norm_target(target, context.workspace)
    if normalized.startswith("../") or normalized == "..":
        return "target escapes the workspace"
    if os.path.isabs(target) and context.workspace:
        try:
            root = os.path.realpath(context.workspace)
            candidate = os.path.realpath(target)
            if os.path.commonpath([root, candidate]) != root:
                return "target is outside the workspace boundary"
        except (OSError, ValueError):
            return "target path cannot be resolved inside the workspace"
    if _metadata_true(context, "outside_workspace"):
        return "operation is marked as outside the workspace boundary"
    return None


def _explicit(context: ActionContext) -> Optional[str]:
    if _metadata_true(context, "requires_human_approval") or _metadata_true(
        context, "explicit_human_approval"
    ):
        return "operation is explicitly marked as requiring human approval"
    return None


def _shell_destructive(context: ActionContext) -> Optional[str]:
    if context.category == "shell" and _SHELL_RE.search(context.target or ""):
        return "shell command is destructive"
    if context.category == "shell" and _action_in(context, "shell.execute"):
        return "operation executes a shell command"
    return None


DEFAULT_POLICIES: Tuple[EscalationPolicy, ...] = (
    EscalationPolicy(
        "modifying_governance_rules",
        "Changes to governance rules, the interceptor, AGENTS.md or .clinerules.",
        RiskLevel.CRITICAL,
        _governance,
        "Governance changes can alter every agent's permissions, so a human must approve them.",
    ),
    EscalationPolicy(
        "shared_contract_change",
        "Changes to the shared contract (src/types or equivalent).",
        RiskLevel.HIGH,
        _shared_contract,
        "The shared contract is the single source of truth for all workers.",
    ),
    EscalationPolicy(
        "permission_modification",
        "Changes to the permission manifest or permission matrix.",
        RiskLevel.CRITICAL,
        _permissions,
        "Permission changes affect the security boundary of every agent.",
    ),
    EscalationPolicy(
        "modifying_secrets_or_credentials",
        "Reading or modifying secrets, credentials or environment files.",
        RiskLevel.CRITICAL,
        _secrets,
        "Secret and credential changes can leak or rotate production access.",
    ),
    EscalationPolicy(
        "deleting_files",
        "Deleting files or directories.",
        RiskLevel.HIGH,
        _deleting,
        "Deletion is destructive and may not be recoverable.",
    ),
    EscalationPolicy(
        "installing_dependencies",
        "Installing or updating dependencies.",
        RiskLevel.MEDIUM,
        _dependency_install,
        "Dependency installation changes the supply chain and the runtime environment.",
    ),
    EscalationPolicy(
        "destructive_database_operations",
        "Dropping, truncating or bulk-deleting database data.",
        RiskLevel.CRITICAL,
        _destructive_db,
        "Destructive database operations can permanently remove data.",
    ),
    EscalationPolicy(
        "git_push_and_publishing",
        "Pushing, publishing or releasing code.",
        RiskLevel.HIGH,
        _git_publish,
        "Publishing makes the change externally visible and hard to retract.",
    ),
    EscalationPolicy(
        "unrestricted_network_access",
        "Unrestricted network access.",
        RiskLevel.HIGH,
        _network,
        "Network access can exfiltrate data or reach untrusted services.",
    ),
    EscalationPolicy(
        "changes_outside_assigned_workspace_boundaries",
        "Operations outside the assigned workspace boundary.",
        RiskLevel.HIGH,
        _outside_workspace,
        "Writing outside the workspace can affect unrelated projects or the host.",
    ),
    EscalationPolicy(
        "protected_directory_modification",
        "Changes to protected repository control directories.",
        RiskLevel.HIGH,
        _protected_directory,
        "Protected control files define how the repository and agents behave.",
    ),
    EscalationPolicy(
        "high_impact_integration",
        "High-impact integration, deployment or migration operations.",
        RiskLevel.HIGH,
        _high_impact_integration,
        "Integration steps can change live environments or shared infrastructure.",
    ),
    EscalationPolicy(
        "destructive_shell_command",
        "Destructive or unrestricted shell execution.",
        RiskLevel.HIGH,
        _shell_destructive,
        "Shell execution is powerful and must not be authorized implicitly.",
    ),
    EscalationPolicy(
        "explicit_human_approval",
        "An operation explicitly marked as requiring human approval.",
        RiskLevel.HIGH,
        _explicit,
        "The caller explicitly requested a human gate for this operation.",
    ),
)


class EscalationPolicyEngine:
    """Evaluate operations against deterministic escalation policies."""

    def __init__(
        self,
        policies: Optional[Sequence[EscalationPolicy]] = None,
        *,
        manifest: Optional[Mapping[str, Any]] = None,
        workspace: str = "",
    ) -> None:
        self.policies: Tuple[EscalationPolicy, ...] = tuple(policies or DEFAULT_POLICIES)
        self.manifest = dict(manifest or {})
        self.workspace = workspace
        self.manifest_keys = self._manifest_required_keys(self.manifest)

    @staticmethod
    def _manifest_required_keys(manifest: Mapping[str, Any]) -> Tuple[str, ...]:
        human = manifest.get("human_approval") if isinstance(manifest, dict) else None
        if not isinstance(human, Mapping):
            return ()
        required = human.get("required_for", ())
        if isinstance(required, Mapping):
            return tuple(str(key) for key, enabled in required.items() if enabled)
        if isinstance(required, (list, tuple, set)):
            return tuple(str(item) for item in required)
        return ()

    def evaluate(self, context: ActionContext) -> PolicyDecision:
        matches: List[Tuple[EscalationPolicy, str]] = []
        for policy in self.policies:
            reason = policy.match(context)
            if reason:
                matches.append((policy, reason))

        # Manifest-declared keys that are not represented by a default policy
        # still escalate.  This keeps the HITL subsystem aligned with the
        # existing manifest without editing it.
        covered = {policy.key for policy in self.policies}
        for key in self.manifest_keys:
            if key in covered:
                continue
            if self._manifest_key_matches(key, context):
                synthetic = EscalationPolicy(
                    key,
                    f"Manifest requires human approval for {key}.",
                    RiskLevel.HIGH,
                    lambda _ctx: f"manifest human_approval.required_for contains '{key}'",
                    "The existing permission manifest requires a human gate for this operation.",
                )
                matches.append((synthetic, synthetic.description))

        if not matches:
            return PolicyDecision(
                required=False,
                policy_key=None,
                risk_level=RiskLevel.LOW,
                reason="no escalation policy matched",
                explanation=(
                    "No HITL escalation policy matched this operation. Existing"
                    " manifest/interceptor governance still applies."
                ),
            )

        risk = highest_risk(*(policy.risk_level for policy, _ in matches))
        # Choose the highest-risk match as the primary policy key.  Risk is an
        # enum with a meaningful order; alphabetical sorting would rank
        # "medium" above "critical".
        from .models import RISK_ORDER

        primary = sorted(
            matches,
            key=lambda item: (RISK_ORDER[item[0].risk_level], item[0].key),
            reverse=True,
        )[0][0]
        reasons = [reason for _, reason in matches]
        return PolicyDecision(
            required=True,
            policy_key=primary.key,
            risk_level=risk,
            reason="; ".join(dict.fromkeys(reasons)),
            explanation=" ".join(
                dict.fromkeys(policy.explanation for policy, _ in matches)
            ),
            matched_rules=tuple(dict.fromkeys(policy.key for policy, _ in matches)),
        )

    @staticmethod
    def _manifest_key_matches(key: str, context: ActionContext) -> bool:
        lowered = key.lower()
        values = {
            context.action.lower(),
            context.declared_action.lower(),
            f"{context.category}.{context.action}".lower(),
        }
        if lowered in values:
            return True
        if lowered == "deleting_files" and _deleting(context):
            return True
        if lowered == "installing_dependencies" and _dependency_install(context):
            return True
        if lowered == "modifying_secrets_or_credentials" and _secrets(context):
            return True
        if lowered == "destructive_database_operations" and _destructive_db(context):
            return True
        if lowered == "git_push_and_publishing" and _git_publish(context):
            return True
        if lowered == "unrestricted_network_access" and _network(context):
            return True
        if lowered == "modifying_governance_rules" and _governance(context):
            return True
        if lowered == "changes_outside_assigned_workspace_boundaries" and _outside_workspace(context):
            return True
        if str(context.metadata.get("approval_key") or "").lower() == lowered:
            return True
        return False

    def authorize_execution(
        self,
        context: ActionContext,
        approval: Optional[ApprovalRequest],
        *,
        now: Optional[Any] = None,
    ) -> ExecutionAuthorization:
        """Check whether a HITL approval satisfies the escalation policy.

        The result always carries ``governance_required=True``.  This method
        never calls a tool, writes a file or executes the operation.
        """

        current = now or utc_now()
        decision = self.evaluate(context)
        if not decision.required:
            return ExecutionAuthorization(
                allowed=True,
                approval_required=False,
                approval_satisfied=False,
                governance_required=True,
                policy_key=None,
                risk_level=decision.risk_level,
                approval_id=None,
                reason=decision.reason,
                matched_rules=decision.matched_rules,
            )

        if approval is None:
            return ExecutionAuthorization(
                allowed=False,
                approval_required=True,
                approval_satisfied=False,
                governance_required=True,
                policy_key=decision.policy_key,
                risk_level=decision.risk_level,
                approval_id=None,
                reason=f"human approval required: {decision.reason}",
                matched_rules=decision.matched_rules,
            )

        if approval.status != ApprovalStatus.APPROVED:
            return ExecutionAuthorization(
                allowed=False,
                approval_required=True,
                approval_satisfied=False,
                governance_required=True,
                policy_key=decision.policy_key,
                risk_level=decision.risk_level,
                approval_id=approval.approval_id,
                reason=f"approval is {approval.status.value}, not APPROVED",
                matched_rules=decision.matched_rules,
            )

        if parse_iso(approval.expires_at) <= current:
            return ExecutionAuthorization(
                allowed=False,
                approval_required=True,
                approval_satisfied=False,
                governance_required=True,
                policy_key=decision.policy_key,
                risk_level=decision.risk_level,
                approval_id=approval.approval_id,
                reason="approval has expired and can no longer authorize execution",
                matched_rules=decision.matched_rules,
            )

        mismatch = self._binding_mismatch(context, approval)
        if mismatch:
            return ExecutionAuthorization(
                allowed=False,
                approval_required=True,
                approval_satisfied=False,
                governance_required=True,
                policy_key=decision.policy_key,
                risk_level=decision.risk_level,
                approval_id=approval.approval_id,
                reason=f"approval does not match the requested operation: {mismatch}",
                matched_rules=decision.matched_rules,
            )

        return ExecutionAuthorization(
            allowed=True,
            approval_required=True,
            approval_satisfied=True,
            governance_required=True,
            policy_key=decision.policy_key,
            risk_level=decision.risk_level,
            approval_id=approval.approval_id,
            reason=(
                "HITL approval satisfied; existing governance must still authorize"
                " the operation independently"
            ),
            matched_rules=decision.matched_rules,
        )

    @staticmethod
    def _binding_mismatch(context: ActionContext, approval: ApprovalRequest) -> Optional[str]:
        if context.run_id and approval.run_id != context.run_id:
            return "run_id differs"
        if context.task_id and (approval.task_id or "") != context.task_id:
            return "task_id differs"
        if context.agent and approval.requesting_agent != context.agent:
            return "requesting_agent differs"

        requested = approval.requested_action or {}
        expected_action = str(
            requested.get("action")
            or requested.get("operation")
            or requested.get("declared_action")
            or ""
        ).strip()
        if expected_action and context.action and expected_action.lower() != context.action.lower():
            return "action differs"
        expected_target = _norm_target(
            str(requested.get("target") or requested.get("path") or ""), context.workspace
        )
        actual_target = _norm_target(context.target, context.workspace)
        if expected_target != actual_target:
            return "target differs"
        expected_category = str(requested.get("category") or "").strip().lower()
        if expected_category and context.category and expected_category != context.category:
            return "category differs"
        return None

    def explain(self, context: ActionContext) -> str:
        decision = self.evaluate(context)
        if not decision.required:
            return decision.explanation
        return (
            f"Human approval required ({decision.policy_key}, risk={decision.risk_level.value}):"
            f" {decision.reason}. {decision.explanation}"
        )

    @classmethod
    def from_manifest_path(
        cls,
        manifest_path: Optional[str],
        *,
        workspace: str = "",
        policies: Optional[Sequence[EscalationPolicy]] = None,
    ) -> "EscalationPolicyEngine":
        manifest: Dict[str, Any] = {}
        if manifest_path:
            try:
                with open(manifest_path, "r", encoding="utf-8") as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, dict):
                    manifest = loaded
            except (OSError, json.JSONDecodeError):
                manifest = {}
        return cls(policies=policies, manifest=manifest, workspace=workspace)


__all__ = [
    "ActionContext",
    "DEFAULT_POLICIES",
    "EscalationPolicy",
    "EscalationPolicyEngine",
    "ExecutionAuthorization",
    "PolicyDecision",
]

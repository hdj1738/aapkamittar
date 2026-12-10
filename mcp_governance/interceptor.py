#!/usr/bin/env python3
"""MCP policy interceptor with fail-closed audit logging and human approval.

Security model
--------------
* Agent identity is supplied by the trusted orchestration layer (the
  ``agent_role`` argument). Self-declared identity inside a request is never
  trusted.
* The operation / permission category is derived from the JSON-RPC method.
  Unknown methods are rejected.
* The workspace boundary is enforced with canonical paths, ``..`` rejection
  and symlink rejection.
* Every decision is written to a structured audit log. If the audit write
  fails, execution is denied (fail-closed).
* Human approvals are UUIDs stored in a trusted server-side store (or supplied
  through a trusted out-of-band environment variable). Approval values in
  ordinary tool parameters are ignored, so an agent cannot forge approval by
  sending ``"approved": true``.
* Approvals are bound to agent + tool + action + target + request, expire after
  30 minutes and are single-use.

This module intentionally uses only the Python standard library.
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import posixpath
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_MANIFEST = os.path.join(_MODULE_DIR, "manifest.json")


def _env_number(name: str, default: Any, cast: Callable[[Any], Any]) -> Any:
    """Read a numeric environment setting without crashing on bad input."""

    try:
        return cast(os.environ.get(name, default))
    except (TypeError, ValueError):
        return cast(default)


# ---------------------------------------------------------------------------
# Manifest loading / identity resolution
# ---------------------------------------------------------------------------


def _load_manifest(path: Optional[str] = None) -> Dict[str, Any]:
    """Load the permission manifest.

    Resolution order:
    1. explicit *path* argument,
    2. ``MCP_MANIFEST`` environment variable,
    3. ``manifest.json`` next to this module.
    """

    candidate = path or os.environ.get("MCP_MANIFEST") or _DEFAULT_MANIFEST
    with open(candidate, "r", encoding="utf-8") as handle:
        manifest = json.load(handle)
    if not isinstance(manifest, dict):
        raise ValueError("manifest must be a JSON object")
    return manifest


def _get_manifest(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """Compatibility shim retained for callers of the original module."""

    return manifest


def _resolve_agent(manifest: Dict[str, Any], agent_role: Any) -> Optional[Dict[str, Any]]:
    """Resolve a trusted agent role to its policy.

    A missing, empty or non-string identity is rejected. Identity must come
    from trusted orchestration metadata, not from the request body.
    """

    if not isinstance(agent_role, str) or not agent_role:
        return None
    agents = manifest.get("agents", {})
    if not isinstance(agents, dict):
        return None
    policy = agents.get(agent_role)
    return policy if isinstance(policy, dict) else None


# ---------------------------------------------------------------------------
# Tool / action identification
# ---------------------------------------------------------------------------

_METHOD_TO_CATEGORY: Dict[str, str] = {
    "files.read": "file",
    "file.read": "file",
    "files.write": "file",
    "file.write": "file",
    "files.create": "file",
    "file.create": "file",
    "files.delete": "file",
    "file.delete": "file",
    "files.modify": "file",
    "file.modify": "file",
    "dirs.access": "directory",
    "directory.access": "directory",
    "files.list": "directory",
    "dirs.list": "directory",
    "shell.execute": "shell",
    "shell.run": "shell",
    "command.execute": "shell",
    "git.operations": "git",
    "git.push": "git",
    "git.publish": "git",
    "testing.execute": "testing",
    "tests.execute": "testing",
    "tests.run": "testing",
    "network.access": "network",
    "network.fetch": "network",
    "http.request": "network",
    "web.fetch": "network",
    "web.search": "network",
    "environment.read": "environment",
    "env.read": "environment",
    "mcp.invoke": "mcp",
    "mcp.call": "mcp",
}

_METHOD_TO_ACTION: Dict[str, str] = {
    "files.read": "read",
    "file.read": "read",
    "files.write": "modify",
    "file.write": "modify",
    "files.create": "create",
    "file.create": "create",
    "files.delete": "delete",
    "file.delete": "delete",
    "files.modify": "modify",
    "file.modify": "modify",
    "dirs.access": "access",
    "directory.access": "access",
    "files.list": "access",
    "dirs.list": "access",
    "shell.execute": "execute",
    "shell.run": "execute",
    "command.execute": "execute",
    "git.operations": "operations",
    "git.push": "push",
    "git.publish": "publish",
    "testing.execute": "execute",
    "tests.execute": "execute",
    "tests.run": "execute",
    "network.access": "access",
    "network.fetch": "access",
    "http.request": "access",
    "web.fetch": "access",
    "web.search": "access",
    "environment.read": "read",
    "env.read": "read",
    "mcp.invoke": "invoke",
    "mcp.call": "invoke",
}

_ACTION_ALIASES: Dict[str, set] = {
    "read": {"read", "view"},
    "view": {"read", "view"},
    "create": {"create", "add"},
    "add": {"create", "add"},
    "modify": {"modify", "write", "update", "edit"},
    "write": {"modify", "write", "update", "edit"},
    "update": {"modify", "write", "update", "edit"},
    "edit": {"modify", "write", "update", "edit"},
    "delete": {"delete", "remove", "unlink"},
    "remove": {"delete", "remove", "unlink"},
    "access": {"access", "list", "stat"},
    "list": {"access", "list", "stat"},
    "execute": {"execute", "run"},
    "run": {"execute", "run"},
    "operations": {"operations", "git"},
    "invoke": {"invoke", "call"},
    "call": {"invoke", "call"},
}

_TARGET_KEYS = ("target", "path", "resource", "file", "destination", "dest")
_CATEGORY_TARGET_KEYS: Dict[str, Tuple[str, ...]] = {
    "shell": ("command",) + _TARGET_KEYS + ("cwd", "workdir", "working_directory"),
    "network": ("url",) + _TARGET_KEYS,
    "environment": ("variable", "env_var", "name") + _TARGET_KEYS,
    "mcp": ("tool", "name") + _TARGET_KEYS,
    "testing": ("suite", "test", "command") + _TARGET_KEYS,
}
_SHELL_CWD_KEYS = ("cwd", "workdir", "working_directory", "directory")


def _identify_tool(request: Any, manifest: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Return the permission category for a request, or ``None`` if unknown."""

    if not isinstance(request, dict):
        return None
    method = request.get("method")
    if not isinstance(method, str) or not method:
        return None
    return _METHOD_TO_CATEGORY.get(method)


def _action_candidates(action: str) -> set:
    action = (action or "").strip().lower()
    return set(_ACTION_ALIASES.get(action, {action})) or {action}


def _actions_equivalent(left: str, right: str) -> bool:
    return bool(_action_candidates(left) & _action_candidates(right))


def _normalize_tool(tool: Any, action: str = "") -> Tuple[str, str]:
    """Map a method name to its permission category and derive an action."""

    if not isinstance(tool, str):
        return str(tool or ""), action
    derived_action = action or _METHOD_TO_ACTION.get(tool, "")
    return _METHOD_TO_CATEGORY.get(tool, tool), derived_action


def _known_actions(category: str, manifest: Optional[Dict[str, Any]]) -> set:
    actions = set()
    aliases = {alias for group in _ACTION_ALIASES.values() for alias in group}
    actions.update(aliases)
    if isinstance(manifest, dict):
        categories = manifest.get("permission_categories", {})
        if isinstance(categories, dict):
            entry = categories.get(category, {})
            if isinstance(entry, dict):
                actions.update(str(key).lower() for key in entry)
    return actions


def _first_string(params: Dict[str, Any], keys: Tuple[str, ...]) -> str:
    for key in keys:
        value = params.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _parse_request(
    request: Dict[str, Any],
    category: str,
    manifest: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str, str, str]:
    """Return ``(action, target, path_target, declared_action)``.

    The *action* used for policy is derived from the JSON-RPC method, never
    from an agent-supplied permission string. ``params.permission`` is kept for
    backward compatibility as a target path when no explicit target is given.
    """

    params = request.get("params")
    if not isinstance(params, dict):
        params = {}
    method = request.get("method", "")
    action = _METHOD_TO_ACTION.get(method, "")

    declared = ""
    for key in ("action", "operation", "op"):
        value = params.get(key)
        if isinstance(value, str) and value:
            declared = value
            break

    target_keys = _CATEGORY_TARGET_KEYS.get(category, _TARGET_KEYS)
    target = _first_string(params, target_keys)

    raw_permission = params.get("permission")
    if (
        isinstance(raw_permission, str)
        and raw_permission
        and not target
        and raw_permission.lower() not in _known_actions(category, manifest)
    ):
        # Legacy requests used params.permission as a path. It is only treated
        # as a target; the policy action still comes from the method.
        target = raw_permission

    path_target = ""
    if category in ("file", "directory"):
        path_target = target
    elif category == "shell":
        path_target = _first_string(params, _SHELL_CWD_KEYS)
        if not target and isinstance(raw_permission, str):
            target = raw_permission

    if not action:
        action = declared or "unspecified"

    return action, target, path_target, declared


# ---------------------------------------------------------------------------
# Workspace / path confinement
# ---------------------------------------------------------------------------


def _resolve_workspace_root(
    manifest: Optional[Dict[str, Any]], ws_root: Optional[str]
) -> Optional[str]:
    root = ws_root or os.environ.get("WORKSPACE_ROOT")
    if not root and isinstance(manifest, dict):
        declared = manifest.get("workspace", {}).get("root", "")
        if isinstance(declared, str) and declared and "${" not in declared:
            root = declared
    if not root:
        return None
    expanded = os.path.expandvars(os.path.expanduser(root))
    if "${" in expanded:
        return None
    return os.path.realpath(os.path.abspath(expanded))


def _path_within(base: str, candidate: str) -> bool:
    try:
        return os.path.commonpath([os.path.abspath(base), os.path.abspath(candidate)]) == os.path.abspath(base)
    except (ValueError, OSError):
        return False


def _has_symlink_component(base: str, relative: str) -> bool:
    current = base
    for part in relative.split(os.sep):
        if part in ("", "."):
            continue
        current = os.path.join(current, part)
        if os.path.islink(current):
            return True
    return False


def _validate_filesystem_target(
    category: str,
    target: str,
    ws_root: Optional[str],
    manifest: Dict[str, Any],
) -> Tuple[bool, str, str]:
    """Validate that *target* stays inside the workspace.

    Returns ``(ok, reason, canonical_target)``. Parent traversal, absolute
    escapes, symlink components and symlink escapes are all rejected.
    """

    if not target:
        return True, "", ""
    if "\x00" in target:
        return False, "path traversal attempted: NUL byte in path", ""

    normalized_parts = target.replace("\\", "/").split("/")
    if ".." in normalized_parts:
        return False, "path traversal attempted", ""

    root = _resolve_workspace_root(manifest, ws_root)
    if not root:
        return False, "workspace root not configured", ""
    root_real = os.path.realpath(root)

    if os.path.isabs(target):
        lexical = os.path.normpath(target)
        canonical = os.path.realpath(lexical)
        if not _path_within(root_real, canonical) and not _path_within(root, canonical):
            return False, "path traversal attempted: target outside workspace", canonical
        scan_base = None
        if _path_within(root_real, lexical):
            scan_base = root_real
        elif _path_within(root, lexical):
            scan_base = root
        if scan_base:
            rel = os.path.relpath(lexical, scan_base)
            if rel != "." and _has_symlink_component(scan_base, rel):
                return False, "path traversal attempted: symlink not permitted", canonical
        return True, "", canonical

    lexical = os.path.abspath(os.path.join(root_real, target))
    if not _path_within(root_real, lexical):
        return False, "path traversal attempted", lexical
    rel = os.path.relpath(lexical, root_real)
    if rel != "." and _has_symlink_component(root_real, rel):
        return False, "path traversal attempted: symlink not permitted", lexical
    canonical = os.path.realpath(lexical)
    if not _path_within(root_real, canonical):
        return False, "path traversal attempted: symlink escape", canonical
    return True, "", canonical


def _scope_allows(target: str, scopes: Any, manifest: Dict[str, Any], ws_root: Optional[str]) -> bool:
    if scopes is None:
        return True
    if isinstance(scopes, str):
        if not scopes:
            return False
        scopes = [scopes]
    if not isinstance(scopes, (list, tuple, set)):
        return False
    if not scopes:
        # An explicitly empty scope list allows no paths.
        return False
    root = _resolve_workspace_root(manifest, ws_root) or ""
    if os.path.isabs(target):
        candidate = os.path.realpath(target)
    elif root:
        candidate = os.path.realpath(os.path.join(root, target))
    else:
        candidate = os.path.abspath(target)
    for scope in scopes:
        if not isinstance(scope, str) or not scope:
            continue
        expanded = os.path.expandvars(scope.replace("${WORKSPACE_ROOT}", root))
        if root and not os.path.isabs(expanded):
            expanded = os.path.join(root, expanded)
        expanded = os.path.normpath(expanded)
        if expanded.endswith(os.sep + "**") or expanded.endswith("/**"):
            prefix = os.path.realpath(expanded[:-3].rstrip("/*"))
            if candidate == prefix or candidate.startswith(prefix + os.sep):
                return True
        elif fnmatch.fnmatch(candidate, expanded) or fnmatch.fnmatch(os.path.basename(candidate), expanded):
            return True
        elif root:
            relative = os.path.relpath(candidate, root)
            if fnmatch.fnmatch(relative, scope):
                return True
    return False


def _policy_entries(raw: Any) -> Dict[str, Any]:
    """Normalize an allow/deny policy entry to ``{action: scope}``."""

    if isinstance(raw, list):
        return {str(item).lower(): None for item in raw if isinstance(item, str)}
    if isinstance(raw, dict):
        return {str(key).lower(): value for key, value in raw.items()}
    return {}


def _matches_policy(entries: Dict[str, Any], action: str) -> Tuple[bool, Any]:
    if not action:
        return False, None
    keys: List[str] = []
    for wildcard in ("*", "all"):
        if wildcard in entries:
            keys.append(wildcard)
    keys.extend(candidate for candidate in _action_candidates(action) if candidate in entries)
    if not keys:
        return False, None

    matched = [entries[key] for key in keys]
    if any(scope is None for scope in matched):
        return True, None
    scopes: List[Any] = []
    for scope in matched:
        if isinstance(scope, (list, tuple, set)):
            scopes.extend(scope)
        elif isinstance(scope, str):
            scopes.append(scope)
    return True, scopes


def _agent_requires_approval(
    policy: Dict[str, Any], category: str, action: str, reason_key: str = ""
) -> bool:
    required = policy.get("requires_approval", {})
    values: List[Any] = []
    if isinstance(required, dict):
        for key in (category, "*"):
            entry = required.get(key, [])
            if isinstance(entry, str):
                values.append(entry)
            elif isinstance(entry, (list, tuple, set)):
                values.extend(entry)
            elif isinstance(entry, dict):
                # A key that is present requests approval unless it is
                # explicitly disabled with ``false``. ``null`` previously made
                # approval requirements silently disappear.
                values.extend(
                    key_name
                    for key_name, enabled in entry.items()
                    if enabled is not False
                )
    elif isinstance(required, list):
        values.extend(required)
    hints = {action.lower(), f"{category}.{action}".lower()}
    if reason_key:
        hints.add(reason_key.lower())
    if action.lower() in ("delete", "remove", "unlink"):
        hints.add("deleting_files")
    if category == "network":
        hints.add("unrestricted_network_access")
    if category == "environment":
        hints.add("modifying_secrets_or_credentials")
    if action.lower() in ("push", "publish"):
        hints.add("git_push_and_publishing")

    for value in values:
        if not isinstance(value, str):
            continue
        lowered = value.lower()
        if lowered in ("*", "all") or lowered in hints:
            return True
    return False


def _agent_allows(
    agent_policy: Dict[str, Any],
    category: str,
    permission: str,
    manifest: Dict[str, Any],
    target: str = "",
    ws_root: Optional[str] = None,
) -> Tuple[bool, bool, bool]:
    """Evaluate an agent policy.

    Returns ``(allowed, denied, requires_approval)``. Anything not explicitly
    allowed is denied. A policy may deny a category with ``"*"``. Optional
    scope lists under ``allowed[category][action]`` are enforced when a target
    is supplied.
    """

    allowed_entries = _policy_entries(agent_policy.get("allowed", {}).get(category, []))
    denied_entries = _policy_entries(agent_policy.get("denied", {}).get(category, []))

    denied_match, _ = _matches_policy(denied_entries, permission)
    if denied_match:
        return False, True, False

    allowed_match, scope = _matches_policy(allowed_entries, permission)
    if not allowed_match:
        return False, True, False

    if scope is not None and not target:
        # A scoped allow cannot be evaluated without a resource, so fail closed.
        return False, True, False
    if target and scope is not None and not _scope_allows(target, scope, manifest, ws_root):
        return False, True, False

    approval_needed = _agent_requires_approval(agent_policy, category, permission)
    if approval_needed:
        return False, False, True
    return True, False, False


# ---------------------------------------------------------------------------
# Approval triggers / governance detection
# ---------------------------------------------------------------------------

_GOVERNANCE_SUFFIXES = (
    "mcp_governance/manifest.json",
    "mcp_governance/interceptor.py",
    "AGENTS.md",
    ".clinerules/",
)

_READ_ONLY_ACTIONS = {"read", "view", "list", "stat", "access"}

_SECRET_NAME_RE = re.compile(
    r"(?i)(api[_-]?key|secret|passwd|password|credential|private[_-]?key|access[_-]?token|auth[_-]?token)"
)
_SECRET_FILE_RE = re.compile(
    r"(?i)^(\.env(\..*)?|.*(secret|password|passwd|credential|private[_-]?key|token).*)$"
)
_INSTALL_RE = re.compile(
    r"(?i)\b(pip3?|npm|yarn|pnpm|brew|apt(?:-get)?|gem|cargo|go|poetry|uv)\s+"
    r"(install|add|get|update|upgrade)\b"
)
_DESTRUCTIVE_DB_RE = re.compile(r"(?i)\b(drop\s+(table|database|schema)|truncate\s+table|delete\s+from)\b")
_DESTRUCTIVE_GIT_RE = re.compile(r"(?i)\bgit\s+(push|publish|reset\s+--hard|clean\s+-[a-z]*f|branch\s+-D)\b")


def _is_modification_action(category: str, action: str) -> bool:
    if category in ("mcp", "shell"):
        return True
    return action.lower() not in _READ_ONLY_ACTIONS


def _is_governance_target(
    category: str,
    target: str,
    manifest: Dict[str, Any],
    ws_root: Optional[str],
    canonical: str = "",
) -> bool:
    if not target:
        return False
    raw = target.replace("\\", "/")
    normalized = posixpath.normpath(raw)
    if normalized in _GOVERNANCE_SUFFIXES[:3] or normalized.startswith(".clinerules/"):
        return True
    if category == "shell" and any(marker in raw for marker in _GOVERNANCE_SUFFIXES):
        return True

    security = manifest.get("security", {})
    governance_paths = security.get("governance_paths", [])
    if not isinstance(governance_paths, list):
        return False

    root = _resolve_workspace_root(manifest, ws_root)
    candidate = canonical
    if not candidate:
        if os.path.isabs(raw):
            candidate = os.path.realpath(raw)
        elif root:
            candidate = os.path.realpath(os.path.join(root, raw))
    if not candidate:
        return False

    for configured in governance_paths:
        if not isinstance(configured, str) or not configured:
            continue
        expanded = configured.replace("${WORKSPACE_ROOT}", root or "")
        expanded = os.path.expandvars(expanded)
        if not os.path.isabs(expanded):
            if not root:
                continue
            expanded = os.path.join(root, expanded)
        resolved = os.path.realpath(expanded)
        if configured.endswith("/") or configured.endswith(os.sep):
            if _path_within(resolved, candidate):
                return True
        elif resolved == os.path.realpath(candidate):
            return True
        else:
            try:
                # Catch hard-link aliases to governance files as well.
                if os.path.exists(resolved) and os.path.exists(candidate) and os.path.samefile(resolved, candidate):
                    return True
            except OSError:
                pass
    return False


def _required_approval_reason(
    category: str,
    action: str,
    target: str,
    request: Dict[str, Any],
    manifest: Dict[str, Any],
    ws_root: Optional[str],
    canonical: str = "",
    declared_action: str = "",
) -> Optional[str]:
    """Return the manifest approval key that applies, or ``None``."""

    human = manifest.get("human_approval", {})
    required = human.get("required_for", []) if isinstance(human, dict) else []
    if isinstance(required, dict):
        required_set = {str(key) for key, enabled in required.items() if enabled}
    elif isinstance(required, (list, tuple, set)):
        required_set = {str(item) for item in required}
    else:
        required_set = set()
    effective_action = (declared_action or action or "").lower()
    target_lower = (target or "").lower()

    def enabled(key: str) -> bool:
        return not required_set or key in required_set

    security = manifest.get("security", {})
    governance_flag = security.get("governance_modification_requires_approval", True)
    if (
        governance_flag
        and _is_modification_action(category, action)
        and _is_governance_target(category, target, manifest, ws_root, canonical)
    ):
        return "modifying_governance_rules"

    if category in ("file", "directory"):
        if effective_action in ("delete", "remove", "unlink") and enabled("deleting_files"):
            return "deleting_files"
        if effective_action not in _READ_ONLY_ACTIONS:
            basename = os.path.basename(target.rstrip("/")) if target else ""
            if basename and _SECRET_FILE_RE.match(basename) and enabled("modifying_secrets_or_credentials"):
                return "modifying_secrets_or_credentials"

    if category == "shell":
        command = target if target else ""
        if _INSTALL_RE.search(command) and enabled("installing_dependencies"):
            return "installing_dependencies"
        if _DESTRUCTIVE_DB_RE.search(command) and enabled("destructive_database_operations"):
            return "destructive_database_operations"
        if _DESTRUCTIVE_GIT_RE.search(command) and enabled("git_push_and_publishing"):
            return "git_push_and_publishing"

    if category == "git":
        if effective_action in ("push", "publish") and enabled("git_push_and_publishing"):
            return "git_push_and_publishing"
        if _DESTRUCTIVE_GIT_RE.search(target or "") and enabled("git_push_and_publishing"):
            return "git_push_and_publishing"

    if category == "network" and enabled("unrestricted_network_access"):
        return "unrestricted_network_access"

    if (
        category == "environment"
        and (not target or _SECRET_NAME_RE.search(target))
        and enabled("modifying_secrets_or_credentials")
    ):
        return "modifying_secrets_or_credentials"

    if (
        category == "mcp"
        and target_lower
        and any(marker in target_lower for marker in _GOVERNANCE_SUFFIXES)
        and enabled("modifying_governance_rules")
    ):
        return "modifying_governance_rules"

    return None


# ---------------------------------------------------------------------------
# Structured audit log
# ---------------------------------------------------------------------------

_AUDIT_LOG = os.environ.get("MCP_AUDIT_LOG", "mcp_audit.log")
_AUDIT_LOG_PATH = _AUDIT_LOG
_audit_log_file = _AUDIT_LOG
_MAX_AUDIT_LINES = _env_number("MCP_AUDIT_MAX_LINES", 5000, int)
_audit_lock = threading.RLock()

_SECRET_PATTERNS = (
    (re.compile(r"(?i)((?:api[_-]?key|apikey|secret|password|passwd|token|authorization|credential|private[_-]?key)\s*[=:]\s*)([^\s&;,]+)"), r"\1[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer [REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"), "[REDACTED_JWT]"),
)


def _redact(value: Any) -> str:
    """Remove common credential shapes before anything reaches the log."""

    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text[:1000]


def _audit_log_path() -> str:
    return os.environ.get("MCP_AUDIT_LOG") or _AUDIT_LOG_PATH


def _audit_limit() -> int:
    try:
        return max(1, int(_MAX_AUDIT_LINES))
    except (TypeError, ValueError):
        return 5000


def _rotate_audit_log_locked(path: str) -> None:
    limit = _audit_limit()
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        lines = handle.readlines()
    if len(lines) < limit:
        return
    keep = lines[-(limit - 1):] if limit > 1 else []
    with open(path, "w", encoding="utf-8") as handle:
        handle.writelines(keep)


def _rotate_audit_log(path: Optional[str] = None) -> bool:
    """Bound the audit log to ``_MAX_AUDIT_LINES`` (default 5000)."""

    try:
        target = path or _audit_log_path()
        with _audit_lock:
            _rotate_audit_log_locked(target)
        return True
    except OSError:
        return False


def _audit(
    decision: str,
    agent_role: Optional[str],
    tool_name: Optional[str],
    permission: Optional[str],
    target: Optional[str],
    request: Any,
    reason: str = "",
    *,
    category: Optional[str] = None,
    event: str = "policy",
    request_id: Any = None,
) -> bool:
    """Append one structured audit record.

    Returns ``True`` only when the record was durably appended. Callers must
    treat ``False`` as a reason to deny execution.
    """

    try:
        if request_id is None and isinstance(request, dict):
            request_id = request.get("id")
        if request_id is None:
            request_id = uuid.uuid4().hex
        if isinstance(request_id, (int, float, bool)) or request_id is None:
            safe_request_id: Any = request_id
        elif isinstance(request_id, str):
            safe_request_id = _redact(request_id)
        else:
            safe_request_id = "[invalid-id]"
        permission_category = category or tool_name or "unknown"
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "correlation_id": safe_request_id,
            "request_id": safe_request_id,
            "agent_role": agent_role or "unknown",
            "source": "trusted_orchestration_metadata",
            "tool_name": tool_name or "unknown",
            "permission_category": permission_category,
            "category": permission_category,
            "action": _redact(permission or "unknown"),
            "permission": _redact(permission or "unknown"),
            "target": _redact(target or ""),
            "decision": str(decision or "DENY").upper(),
            "reason": _redact(reason),
            "event": event,
        }
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))

        target_path = _audit_log_path()
        parent = os.path.dirname(os.path.abspath(target_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with _audit_lock:
            if os.path.islink(target_path):
                return False
            _rotate_audit_log_locked(target_path)
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            descriptor = os.open(target_path, flags, 0o600)
            with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
                with contextlib.suppress(OSError):
                    os.fsync(handle.fileno())
        return True
    except Exception:
        # A logging failure must never be silent to the policy engine. The
        # caller converts False into a DENY (fail-closed).
        return False


def _read_audit_log(path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Read audit records; malformed lines are ignored."""

    target_path = path or _audit_log_path()
    records: List[Dict[str, Any]] = []
    try:
        with open(target_path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    records.append(parsed)
    except OSError:
        return []
    return records


# ---------------------------------------------------------------------------
# Human approval workflow
# ---------------------------------------------------------------------------

_APPROVAL_TTL = _env_number(
    "MCP_APPROVAL_TTL_SECONDS",
    _env_number("MCP_APPROVAL_TTL", 1800, float),
    float,
)
_APPROVAL_MAX_ENTRIES = _env_number("MCP_APPROVAL_MAX_ENTRIES", 5000, int)

_approval_store: Dict[str, Dict[str, Any]] = {}
_consumed_approvals: Dict[str, Dict[str, Any]] = {}
_approval_uses: Dict[str, int] = {}
_env_grants_used: set = set()
_approval_lock = threading.RLock()

_TRUTHY_ENV = {"1", "true", "yes", "on", "granted", "approved"}


def _current_ttl() -> float:
    for name in ("MCP_APPROVAL_TTL_SECONDS", "MCP_APPROVAL_TTL"):
        raw = os.environ.get(name)
        if raw is not None:
            try:
                return float(raw)
            except ValueError:
                pass
    return float(_APPROVAL_TTL)


def _is_expired(grant_time: Any) -> bool:
    """Return True when an approval timestamp / record has expired."""

    ttl = _current_ttl()
    if isinstance(grant_time, dict):
        expires_at = grant_time.get("expires_at")
        if isinstance(expires_at, (int, float)):
            return time.time() > float(expires_at)
        created_at = grant_time.get("created_at", grant_time.get("grant_time", 0))
        return (time.time() - float(created_at)) > ttl
    try:
        return (time.time() - float(grant_time)) > ttl
    except (TypeError, ValueError):
        return True


def _same_request(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return True
    return str(left) == str(right)


def _same_target(left: Any, right: Any) -> bool:
    # Target is part of the approval binding. An empty target only matches an
    # empty target; it is never a wildcard.
    return str(left or "") == str(right or "")


def _prune_approvals_locked() -> None:
    now = time.time()
    for approval_id, entry in list(_approval_store.items()):
        if entry.get("consumed") or (entry.get("expires_at", now + 1) <= now):
            del _approval_store[approval_id]
    while len(_approval_store) > _APPROVAL_MAX_ENTRIES:
        oldest = min(_approval_store, key=lambda key: _approval_store[key].get("created_at", 0))
        del _approval_store[oldest]
    while len(_consumed_approvals) > _APPROVAL_MAX_ENTRIES:
        oldest = min(_consumed_approvals, key=lambda key: _consumed_approvals[key].get("consumed_at", 0))
        del _consumed_approvals[oldest]


def _new_approval_entry(
    agent_role: str,
    tool: str,
    action: str,
    target: str,
    request_id: Any,
    approver: Optional[str],
    ttl: Optional[float],
) -> Dict[str, Any]:
    now = time.time()
    lifetime = _current_ttl() if ttl is None else float(ttl)
    approval_id = str(uuid.uuid4())
    return {
        "approval_id": approval_id,
        "id": approval_id,
        "agent_role": agent_role,
        "tool": tool,
        "permission": action,
        "action": action,
        "target": target or "",
        "request_id": request_id,
        "created_at": now,
        "grant_time": now,
        "expires_at": now + lifetime,
        "approved": approver is not None,
        "approver": approver,
        "status": "approved" if approver is not None else "pending",
        "consumed": False,
        "consumed_at": None,
    }


def _request_approval(
    agent_role: str,
    tool: str,
    action: str,
    target: str,
    request_id: Any = None,
    reason: str = "",
    audit: bool = True,
) -> str:
    """Create a pending, UUID-bound approval request and return its ID."""

    tool, action = _normalize_tool(tool, action)
    with _approval_lock:
        _prune_approvals_locked()
        entry = _new_approval_entry(agent_role, tool, action, target, request_id, None, None)
        _approval_store[entry["approval_id"]] = entry
        _approval_uses[entry["approval_id"]] = 0
    if audit:
        _audit(
            "APPROVAL_REQUIRED",
            agent_role,
            tool,
            action,
            target,
            {"id": request_id},
            reason=reason or "approval_required",
            category=tool,
            event="approval_request",
        )
    return entry["approval_id"]


def _grant_approval(
    agent_role: str,
    tool: str,
    permission: str,
    target: str,
    request_id: Any = None,
    approver: Optional[str] = None,
    approval_id: Optional[str] = None,
    ttl: Optional[float] = None,
) -> Optional[str]:
    """Trusted approval interface.

    ``approver`` identifies the human / trusted approver. An agent cannot
    approve its own request. When ``approval_id`` is supplied, an existing
    pending request is approved in place; otherwise a new already-approved
    record is created for callers that grant before the request arrives.
    """

    tool, permission = _normalize_tool(tool, permission)
    approver = approver or "trusted_approval_interface"
    if approver == agent_role:
        _audit(
            "DENY",
            agent_role,
            tool,
            permission,
            target,
            {"id": request_id},
            reason="agent_self_approval_forbidden",
            category=tool,
            event="approval_denied",
        )
        return None

    with _approval_lock:
        _prune_approvals_locked()
        if approval_id:
            entry = _approval_store.get(approval_id)
            if entry is None:
                return None
            if _is_expired(entry) or entry.get("consumed"):
                if _is_expired(entry):
                    _approval_store.pop(approval_id, None)
                return None
            if entry.get("agent_role") != agent_role:
                return None
            entry["approved"] = True
            entry["approver"] = approver
            entry["status"] = "approved"
            entry["approved_at"] = time.time()
            result_id = approval_id
        else:
            entry = _new_approval_entry(
                agent_role, tool, permission, target, request_id, approver, ttl
            )
            _approval_store[entry["approval_id"]] = entry
            _approval_uses[entry["approval_id"]] = 0
            result_id = entry["approval_id"]

    ok = _audit(
        "ALLOW",
        agent_role,
        tool,
        permission,
        target,
        {"id": request_id},
        reason="approval_granted",
        category=tool,
        event="approval_granted",
    )
    if not ok:
        # An approval that cannot be audited must not become usable.
        with _approval_lock:
            _approval_store.pop(result_id, None)
        return None
    return result_id


def _approve_request(approval_id: str, approver: Optional[str] = None) -> bool:
    """Approve a pending request through the trusted human-facing boundary."""

    with _approval_lock:
        entry = _approval_store.get(approval_id)
        if entry is None or entry.get("consumed") or _is_expired(entry):
            return False
        agent_role = entry["agent_role"]
        tool = entry["tool"]
        action = entry["action"]
        target = entry["target"]
        request_id = entry["request_id"]
    granted = _grant_approval(
        agent_role,
        tool,
        action,
        target,
        request_id=request_id,
        approver=approver or "trusted_human_interface",
        approval_id=approval_id,
    )
    return granted is not None


def _consume_approval_reason(
    approval_id: str,
    agent_role: str,
    tool: str,
    permission: str,
    target: str,
    request_id: Any = None,
) -> Tuple[bool, str]:
    tool, permission = _normalize_tool(tool, permission)
    with _approval_lock:
        entry = _approval_store.get(approval_id)
        if entry is None:
            if approval_id in _consumed_approvals:
                reason = "approval_reused"
            else:
                reason = "approval_not_found"
            _audit(
                "DENY",
                agent_role,
                tool,
                permission,
                target,
                {"id": request_id},
                reason=reason,
                category=tool,
                event="approval_denied",
            )
            return False, reason

        if entry.get("consumed"):
            _audit("DENY", agent_role, tool, permission, target, {"id": request_id},
                   reason="approval_reused", category=tool, event="approval_denied")
            return False, "approval_reused"

        if _is_expired(entry):
            _approval_store.pop(approval_id, None)
            _audit("DENY", agent_role, tool, permission, target, {"id": request_id},
                   reason="approval_expired", category=tool, event="approval_denied")
            return False, "approval_expired"

        if not entry.get("approved"):
            _audit("DENY", agent_role, tool, permission, target, {"id": request_id},
                   reason="approval_pending", category=tool, event="approval_denied")
            return False, "approval_pending"

        if entry.get("approver") and str(entry["approver"]) == str(agent_role):
            _audit("DENY", agent_role, tool, permission, target, {"id": request_id},
                   reason="agent_self_approval_forbidden", category=tool, event="approval_denied")
            return False, "agent_self_approval_forbidden"

        if entry.get("agent_role") != agent_role:
            _audit("DENY", agent_role, tool, permission, target, {"id": request_id},
                   reason="approval_agent_mismatch", category=tool, event="approval_denied")
            return False, "approval_agent_mismatch"

        if entry.get("tool") != tool:
            _audit("DENY", agent_role, tool, permission, target, {"id": request_id},
                   reason="approval_tool_mismatch", category=tool, event="approval_denied")
            return False, "approval_tool_mismatch"

        if not _actions_equivalent(entry.get("action", ""), permission):
            _audit("DENY", agent_role, tool, permission, target, {"id": request_id},
                   reason="approval_action_mismatch", category=tool, event="approval_denied")
            return False, "approval_action_mismatch"

        if not _same_target(entry.get("target", ""), target):
            _audit("DENY", agent_role, tool, permission, target, {"id": request_id},
                   reason="approval_target_mismatch", category=tool, event="approval_denied")
            return False, "approval_target_mismatch"

        if not _same_request(entry.get("request_id"), request_id):
            _audit("DENY", agent_role, tool, permission, target, {"id": request_id},
                   reason="approval_request_mismatch", category=tool, event="approval_denied")
            return False, "approval_request_mismatch"

        ok = _audit(
            "ALLOW",
            agent_role,
            tool,
            permission,
            target,
            {"id": request_id},
            reason="approval_consumed",
            category=tool,
            event="approval_consumed",
        )
        if not ok:
            return False, "audit_logging_failed"

        entry["consumed"] = True
        entry["consumed_at"] = time.time()
        entry["status"] = "consumed"
        _consumed_approvals[approval_id] = entry
        _approval_store.pop(approval_id, None)
        _approval_uses[approval_id] = 1
        return True, "approval_consumed"


def _consume_approval(
    approval_id: str,
    agent_role: str,
    tool: str,
    permission: str,
    target: str,
    request_id: Any = None,
) -> bool:
    """Single-use approval consumption; returns True only if usable."""

    allowed, _reason = _consume_approval_reason(
        approval_id, agent_role, tool, permission, target, request_id
    )
    return allowed


def _find_matching_approval(
    agent_role: str,
    tool: str,
    action: str,
    target: str,
    request_id: Any = None,
) -> Optional[Dict[str, Any]]:
    tool, action = _normalize_tool(tool, action)
    with _approval_lock:
        matches: List[Dict[str, Any]] = []
        expired: List[str] = []
        for approval_id, entry in _approval_store.items():
            if entry.get("consumed") or not entry.get("approved"):
                continue
            if _is_expired(entry):
                expired.append(approval_id)
                continue
            if entry.get("agent_role") != agent_role or entry.get("tool") != tool:
                continue
            if not _actions_equivalent(entry.get("action", ""), action):
                continue
            if not _same_target(entry.get("target", ""), target):
                continue
            if not _same_request(entry.get("request_id"), request_id):
                continue
            matches.append(entry)
        for approval_id in expired:
            entry = _approval_store.pop(approval_id, None)
            if entry is not None:
                _audit(
                    "DENY",
                    agent_role,
                    tool,
                    action,
                    target,
                    {"id": request_id},
                    reason="approval_expired",
                    category=tool,
                    event="approval_denied",
                )
        if not matches:
            return None
        matches.sort(key=lambda item: item.get("created_at", 0))
        return matches[0]


def _env_component(value: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", (value or "").upper()).strip("_")


def _env_approval_keys(agent_role: str, category: str, action: str, request: Dict[str, Any]) -> List[str]:
    agent = _env_component(agent_role)
    category_key = _env_component(category)
    action_key = _env_component(action)
    method = request.get("method", "") if isinstance(request, dict) else ""
    method_key = _env_component(method)
    keys = [
        f"MCP_APPROVE_{agent}_{category_key}_{action_key}",
    ]
    if method_key:
        keys.append(f"MCP_APPROVE_{agent}_{method_key}")
    keys.extend([
        f"MCP_APPROVE_{agent}_{action_key}",
        "MCP_APPROVAL_ID",
        "MCP_APPROVAL_TOKEN",
        "MCP_HUMAN_APPROVAL",
        "MCP_APPROVAL_GRANTED",
        "MCP_APPROVE",
    ])
    return keys


def _try_env_approval(
    agent_role: str,
    category: str,
    action: str,
    target: str,
    request: Dict[str, Any],
    request_id: Any,
) -> Optional[bool]:
    """Read the trusted out-of-band approval channel.

    Returns ``True``/``False`` when an env variable decided the request, or
    ``None`` when no approval variable is configured.
    """

    for key in _env_approval_keys(agent_role, category, action, request):
        raw = os.environ.get(key)
        if raw is None or raw.strip() == "":
            continue
        value = raw.strip()
        lowered = value.lower()
        if lowered in ("0", "false", "no", "off", "denied", "rejected"):
            _audit("DENY", agent_role, category, action, target, {"id": request_id},
                   reason="approval_denied_by_env", category=category, event="approval_denied")
            return False
        if lowered in _TRUTHY_ENV:
            usage_key = (key, agent_role, category, action, target, "" if request_id is None else str(request_id))
            with _approval_lock:
                if usage_key in _env_grants_used:
                    _audit("DENY", agent_role, category, action, target, {"id": request_id},
                           reason="approval_reused", category=category, event="approval_denied")
                    return False
                ok = _audit(
                    "ALLOW", agent_role, category, action, target, {"id": request_id},
                    reason="approval_granted_via_env", category=category, event="approval_granted",
                )
                if not ok:
                    return False
                _env_grants_used.add(usage_key)
            return True

        # A non-boolean value is interpreted as an approval UUID. Invalid,
        # expired, reused or mismatched tokens are terminal failures.
        allowed, _reason = _consume_approval_reason(
            value, agent_role, category, action, target, request_id
        )
        return allowed
    return None


def _human_approval_check(
    agent_role: str,
    tool: str,
    permission: str,
    target: str,
    request: Any,
    reason: Optional[str] = None,
    manifest: Optional[Dict[str, Any]] = None,
) -> bool:
    """Check the trusted approval boundary for a required approval.

    The request body is never consulted for approval flags. Only the internal
    approval store and the out-of-band environment channel can grant.
    """

    if not isinstance(request, dict):
        request = {}
    category, permission = _normalize_tool(tool, permission)

    if reason == "":
        return True
    if reason is None:
        loaded = manifest
        if loaded is None:
            try:
                loaded = _load_manifest()
            except Exception:
                loaded = {}
        action = permission
        root = _resolve_workspace_root(loaded, None)
        reason = _required_approval_reason(category, action, target, request, loaded, root)
        if reason is None:
            policy = _resolve_agent(loaded, agent_role)
            if policy and _agent_requires_approval(policy, category, action):
                reason = f"{category}.{action}"
        if reason is None:
            return True

    request_id = request.get("id")
    env_decision = _try_env_approval(
        agent_role, category, permission, target, request, request_id
    )
    if env_decision is not None:
        return env_decision

    entry = _find_matching_approval(agent_role, category, permission, target, request_id)
    if entry is None:
        return False
    return _consume_approval(
        entry["approval_id"], agent_role, category, permission, target, request_id
    )


def _reset_for_tests() -> None:
    """Clear in-memory approval state. Intended for tests only."""

    with _approval_lock:
        _approval_store.clear()
        _consumed_approvals.clear()
        _approval_uses.clear()
        _env_grants_used.clear()


# ---------------------------------------------------------------------------
# Interception
# ---------------------------------------------------------------------------


def _error_response(
    request: Any,
    message: str,
    decision: str = "DENY",
    data: Optional[Dict[str, Any]] = None,
    code: int = -32001,
) -> Dict[str, Any]:
    request_id = request.get("id") if isinstance(request, dict) else None
    payload: Dict[str, Any] = {"decision": decision}
    if isinstance(data, dict):
        payload.update(data)
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message, "data": payload},
    }


def _intercept(
    request: Any,
    agent_role: Optional[str] = None,
    ws_root: Optional[str] = None,
    mf: Optional[Dict[str, Any]] = None,
) -> Any:
    """Evaluate one JSON-RPC request against the manifest.

    Returns the original request unchanged when allowed, or a JSON-RPC error
    object for DENY / APPROVAL_REQUIRED decisions.
    """

    if not isinstance(request, dict):
        return _error_response(request, "invalid request")

    method = request.get("method") if isinstance(request.get("method"), str) else "unknown"
    category: Optional[str] = None
    action = ""
    target = ""
    canonical = ""
    declared = ""

    try:
        manifest = mf if mf is not None else _load_manifest()
        if not isinstance(manifest, dict):
            raise ValueError("manifest must be an object")

        policy = _resolve_agent(manifest, agent_role)
        if policy is None:
            _audit("DENY", agent_role, "unknown", "", "", request, reason="unknown agent")
            return _error_response(
                request,
                "unknown agent",
                data={"agent_role": agent_role},
            )

        category = _identify_tool(request, manifest)
        if category is None:
            _audit(
                "DENY", agent_role, method, "", "", request,
                reason="unknown tool", category="unknown",
            )
            return _error_response(
                request,
                "unknown tool",
                data={"agent_role": agent_role, "tool": method},
            )

        params = request.get("params")
        if params is not None and not isinstance(params, dict):
            _audit(
                "DENY", agent_role, method, "", "", request,
                reason="invalid params", category=category,
            )
            return _error_response(request, "invalid params")

        action, target, path_target, declared = _parse_request(request, category, manifest)

        # Path confinement is evaluated before policy so an escaping target is
        # rejected even if the agent happens to have the category permission.
        if category in ("file", "directory"):
            ok, path_reason, canonical = _validate_filesystem_target(
                category, target, ws_root, manifest
            )
            if not ok:
                _audit(
                    "DENY", agent_role, method, action, target, request,
                    reason=path_reason, category=category,
                )
                return _error_response(
                    request,
                    path_reason,
                    data={
                        "agent_role": agent_role,
                        "category": category,
                        "action": action,
                    },
                )
        elif category == "shell" and path_target:
            ok, path_reason, _ = _validate_filesystem_target(
                "directory", path_target, ws_root, manifest
            )
            if not ok:
                _audit(
                    "DENY", agent_role, method, action, target, request,
                    reason=path_reason, category=category,
                )
                return _error_response(
                    request,
                    path_reason,
                    data={
                        "agent_role": agent_role,
                        "category": category,
                        "action": action,
                    },
                )

        allowed, denied, approval_needed = _agent_allows(
            policy,
            category,
            action,
            manifest,
            target=target,
            ws_root=ws_root,
        )

        governance_write = (
            _is_modification_action(category, action)
            and _is_governance_target(category, target, manifest, ws_root, canonical)
        )

        if denied or (not allowed and not approval_needed):
            reason = "permission denied"
            if governance_write:
                reason = "permission denied (governance modification requires approval)"
            _audit(
                "DENY", agent_role, method, action, target, request,
                reason=reason, category=category,
            )
            return _error_response(
                request,
                reason,
                data={
                    "agent_role": agent_role,
                    "category": category,
                    "action": action,
                    "governance": governance_write,
                },
            )

        approval_reason = _required_approval_reason(
            category, action, target, request, manifest, ws_root, canonical, declared
        )
        if approval_needed and not approval_reason:
            approval_reason = f"{category}.{action}"

        used_approval = bool(approval_reason)
        if approval_reason:
            approved = _human_approval_check(
                agent_role,
                category,
                action,
                target,
                request,
                reason=approval_reason,
                manifest=manifest,
            )
            if not approved:
                approval_id = _request_approval(
                    agent_role,
                    category,
                    action,
                    target,
                    request_id=request.get("id"),
                    reason=approval_reason,
                    audit=False,
                )
                _audit(
                    "APPROVAL_REQUIRED", agent_role, method, action, target, request,
                    reason=approval_reason, category=category, event="approval_request",
                )
                message = (
                    "governance modification requires approval"
                    if governance_write
                    else "approval required"
                )
                return _error_response(
                    request,
                    message,
                    decision="APPROVAL_REQUIRED",
                    data={
                        "agent_role": agent_role,
                        "category": category,
                        "action": action,
                        "target": target,
                        "approval_id": approval_id,
                        "approval_required_for": approval_reason,
                        "expires_in_seconds": _current_ttl(),
                    },
                )

        audit_reason = "allowed_with_human_approval" if used_approval else "allowed"
        audit_ok = _audit(
            "ALLOW", agent_role, method, action, target, request,
            reason=audit_reason, category=category, event="policy",
        )
        if not audit_ok:
            return _error_response(
                request,
                "audit logging failed",
                code=-32003,
                data={
                    "agent_role": agent_role,
                    "category": category,
                    "action": action,
                },
            )
        return request

    except Exception as exc:
        _audit(
            "DENY", agent_role, method, action, target, request,
            reason=f"internal error: {type(exc).__name__}",
            category=category or "unknown",
        )
        return _error_response(
            request,
            "internal error",
            data={
                "agent_role": agent_role,
                "category": category,
                "action": action,
                "error_type": type(exc).__name__,
            },
        )


def intercept_request(
    request: Any,
    agent_role: Optional[str] = None,
    ws_root: Optional[str] = None,
    mf: Optional[Dict[str, Any]] = None,
) -> Any:
    """Public wrapper for the interceptor."""

    return _intercept(request, agent_role, ws_root, mf)


def intercept_request_OLD(
    mf: Dict[str, Any],
    request: Any,
    ar: Optional[str] = None,
    ws: Optional[str] = None,
) -> Any:
    """Backward-compatible wrapper retained from the original module."""

    return _intercept(request, ar, ws, mf)


def main(argv: Optional[List[str]] = None) -> int:
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    agent_role = os.environ.get("MCP_AGENT_ROLE")
    ws_root = os.environ.get("WORKSPACE_ROOT")
    positional: List[str] = []
    index = 0
    while index < len(args):
        argument = args[index]
        if argument in ("--agent", "--agent-role") and index + 1 < len(args):
            agent_role = args[index + 1]
            index += 2
        elif argument in ("--workspace", "--workspace-root") and index + 1 < len(args):
            ws_root = args[index + 1]
            index += 2
        else:
            positional.append(argument)
            index += 1

    if not positional:
        print(" Usage: python interceptor.py --agent <role> '<json>' ")
        return 2
    try:
        request = json.loads(positional[0])
    except json.JSONDecodeError:
        print("Invalid JSON")
        return 2
    result = _intercept(request, agent_role=agent_role, ws_root=ws_root)
    json.dump(result, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

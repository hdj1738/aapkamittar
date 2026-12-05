"""Governed tool layer.

Every filesystem or test execution performed by the runtime goes through the
existing MCP interceptor with the *assigned role* as the trusted identity.
The runtime never bypasses the manifest and never exposes an unrestricted
shell.

Ownership and scope enforcement therefore happen in exactly one place
(``mcp_governance/interceptor.py``); this module only executes an operation
after the interceptor has allowed it.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shlex
import subprocess  # nosec B404: subprocess imported for test execution; command validated before use
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .config import RuntimeConfig
from .errors import ErrorCategory, OrchestratorError, ToolDenied
from .models import redact

_KIT_ROOT = Path(__file__).resolve().parent.parent
_INTERCEPTOR_PATH = _KIT_ROOT / "mcp_governance" / "interceptor.py"

#: Characters that must never appear in a test command. The command is parsed
#: with ``shlex`` and executed without a shell, so these are rejected as an
#: explicit defence against accidental shell semantics.
_FORBIDDEN_COMMAND_CHARS = (";", "|", "&", ">", "<", "`", "$", "\n", "\r", "\x00")

_MAX_TEST_OUTPUT = 8000

#: Deliveries whose target is a JSON file are repaired when the model
#: double-escaped its output (a JSON string literal containing the intended
#: JSON). The repair is encoding-only and never touches the data.
_JSON_SUFFIX = ".json"


def normalise_delivered_text(path: str, content: str) -> Tuple[str, bool]:
    """Repair one mechanical delivery defect: JSON returned as a JSON string.

    A model that double-escapes its handoff delivers ``"[\\n  {\\n ..."`` —
    a JSON string literal whose decoded value is the intended JSON document.
    The mechanical verifier refuses such a file (it does not parse) and rework
    cannot fix a deterministic model defect, so the runtime repairs the
    encoding layer.

    The repair is deliberately narrow: it applies only to ``.json`` targets,
    and only when the content is a JSON string literal *and* the decoded text
    is itself a JSON object or array. A file that is legitimately a JSON string
    is left untouched, and the returned flag says a repair happened so the
    caller can record it.
    """

    if not path or not path.lower().endswith(_JSON_SUFFIX):
        return content, False
    stripped = content.strip()
    if len(stripped) < 2 or stripped[0] != '"' or stripped[-1] != '"':
        return content, False
    try:
        decoded = json.loads(stripped)
    except (TypeError, ValueError):
        return content, False
    if not isinstance(decoded, str):
        return content, False
    candidate = decoded.strip()
    if not candidate.startswith(("{", "[")):
        return content, False
    try:
        json.loads(candidate)
    except (TypeError, ValueError):
        return content, False
    return candidate, True



def _load_interceptor() -> Any:
    spec = importlib.util.spec_from_file_location("_kit_mcp_interceptor", _INTERCEPTOR_PATH)
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise OrchestratorError(
            ErrorCategory.CONFIGURATION_ERROR,
            f"unable to load the MCP interceptor from {_INTERCEPTOR_PATH}",
        )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_INTERCEPTOR: Any = None


def interceptor_module() -> Any:
    global _INTERCEPTOR
    if _INTERCEPTOR is None:
        _INTERCEPTOR = _load_interceptor()
    return _INTERCEPTOR


@dataclass
class ToolOutcome:
    ok: bool
    data: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    category: Optional[str] = None
    decision: str = "ALLOW"


@dataclass
class FileChangeResult:
    written: List[str] = field(default_factory=list)
    denied: List[Dict[str, str]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    existing: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.denied and not self.errors


@dataclass
class TestRun:
    command: str
    passed: bool
    exit_code: Optional[int]
    duration_ms: int
    output: str
    denied: bool = False
    error: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "command": self.command,
            "passed": self.passed,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "denied": self.denied,
            "error": self.error,
        }

    def as_evidence_line(self, role: str) -> str:
        if self.denied:
            return f"{self.command}: denied ({self.error})"
        if self.error:
            return f"{self.command}: not completed ({self.error})"
        status = "passed" if self.passed else f"failed (exit_code={self.exit_code})"
        return f"{self.command}: {status} [runtime-executed as {role}, {self.duration_ms}ms]"


def validate_test_command(command: Any, allowed: Sequence[str]) -> Optional[str]:
    """Return a human-readable problem, or ``None`` when the command is safe."""

    if not isinstance(command, str) or not command.strip():
        return "test command must be a non-empty string"
    for marker in _FORBIDDEN_COMMAND_CHARS:
        if marker in command:
            return f"test command contains a forbidden character: {marker!r}"
    try:
        tokens = shlex.split(command)
    except ValueError as exc:
        return f"test command cannot be parsed: {exc}"
    if not tokens:
        return "test command is empty"
    if tokens[0].startswith("/") or tokens[0].startswith("."):
        return "test command must start with an allowlisted executable name"
    normalized = " ".join(tokens)
    for prefix in allowed:
        if normalized == prefix or normalized.startswith(prefix + " "):
            if any(token in ("-c",) for token in tokens[1:]):
                return "inline code execution is not permitted in test commands"
            return None
    return (
        "test command is not in the allowlist"
        f" ({', '.join(list(allowed)[:4])}, ...)"
    )


class GovernedTools:
    """Execute role-scoped operations after interceptor approval."""

    def __init__(self, config: RuntimeConfig, manifest: Dict[str, Any]) -> None:
        self.config = config
        self.manifest = manifest
        self.workspace = str(Path(config.workspace).resolve())
        self.interceptor = interceptor_module()
        self._request_counter = 0
        #: Optional ``EventLog.record``-compatible sink for observability.
        self.event_sink: Optional[Callable[..., Any]] = None

    # -------------------------------------------------------------- observability
    def _emit(self, event: str, message: str = "", **kwargs: Any) -> None:
        sink = self.event_sink
        if sink is None:
            return
        with contextlib.suppress(Exception):
            sink(event, message, **kwargs)

    # ------------------------------------------------------------------ policy
    def _next_id(self, prefix: str) -> str:
        self._request_counter += 1
        return f"{prefix}-{self._request_counter}"

    def _intercept(self, role: str, method: str, params: Dict[str, Any]) -> ToolOutcome:
        request = {
            "jsonrpc": "2.0",
            "id": self._next_id("tool"),
            "method": method,
            "params": params,
        }
        try:
            result = self.interceptor.intercept_request(
                request, role, self.workspace, self.manifest
            )
        except Exception as exc:  # pragma: no cover - interceptor fails closed
            return ToolOutcome(
                ok=False,
                error=f"interceptor failure: {type(exc).__name__}",
                category=ErrorCategory.TOOL_DENIED.value,
                decision="DENY",
            )

        if isinstance(result, dict) and "error" in result:
            error = result.get("error") or {}
            data = error.get("data") if isinstance(error, dict) else {}
            data = data if isinstance(data, dict) else {}
            decision = str(data.get("decision") or "DENY")
            message = str(error.get("message") if isinstance(error, dict) else error)
            self._emit(
                "permission_check",
                f"{method} {decision.lower()}: {message}",
                role=role,
                payload={
                    "method": method,
                    "role": role,
                    "decision": decision,
                    "reason": message,
                },
                category="governance",
                status="denied" if decision.upper() != "ALLOW" else "completed",
            )
            self._emit(
                "tool_permission_denied",
                f"{method} denied for {role}: {message}",
                level="ERROR",
                role=role,
                payload={
                    "tool": method,
                    "role": role,
                    "decision": decision,
                    "reason": message,
                },
                category="governance",
                status="denied",
            )
            return ToolOutcome(
                ok=False,
                data=data,
                error=message,
                category=data.get("category"),
                decision=decision,
            )
        self._emit(
            "permission_check",
            f"{method} allowed",
            role=role,
            payload={"method": method, "role": role, "decision": "ALLOW"},
            category="governance",
            status="completed",
        )
        return ToolOutcome(ok=True, decision="ALLOW")

    # ------------------------------------------------------------------ paths
    def resolve_path(self, relative: str) -> Path:
        """Resolve a workspace-relative path, rejecting escapes and symlinks."""

        if not isinstance(relative, str) or not relative.strip():
            raise OrchestratorError(ErrorCategory.INVALID_HANDOFF, "file path must not be empty")
        cleaned = relative.replace("\\", "/").strip()
        if "\x00" in cleaned:
            raise OrchestratorError(ErrorCategory.TOOL_DENIED, "file path contains a NUL byte")
        parts = cleaned.split("/")
        if ".." in parts:
            raise OrchestratorError(
                ErrorCategory.TOOL_DENIED, f"path traversal rejected: {relative}"
            )
        candidate = Path(self.workspace, cleaned) if not os.path.isabs(cleaned) else Path(cleaned)
        lexical = Path(os.path.abspath(str(candidate)))
        root = Path(self.workspace)
        try:
            lexical.relative_to(root)
        except ValueError as exc:
            raise OrchestratorError(
                ErrorCategory.TOOL_DENIED, f"path escapes the workspace: {relative}"
            ) from exc
        if lexical.exists() and lexical.is_symlink():
            raise OrchestratorError(
                ErrorCategory.TOOL_DENIED, f"symlink targets are not permitted: {relative}"
            )
        return lexical

    def relative(self, path: Path) -> str:
        return path.resolve().relative_to(Path(self.workspace).resolve()).as_posix()

    # ------------------------------------------------------------------- read
    def read_file(self, role: str, relative: str) -> str:
        path = self.resolve_path(relative)
        outcome = self._intercept(role, "files.read", {"path": self.relative(path)})
        if not outcome.ok:
            raise ToolDenied(
                f"role '{role}' may not read '{relative}': {outcome.error}",
                detail={"role": role, "path": relative, "decision": outcome.decision},
            )
        if not path.is_file():
            raise OrchestratorError(
                ErrorCategory.TOOL_UNAVAILABLE, f"file does not exist: {relative}"
            )
        if path.stat().st_size > self.config.max_file_bytes:
            raise OrchestratorError(
                ErrorCategory.CONFIGURATION_ERROR,
                f"file is larger than the {self.config.max_file_bytes}-byte limit: {relative}",
            )
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise OrchestratorError(
                ErrorCategory.TOOL_UNAVAILABLE, f"unable to read {relative}: {exc}"
            ) from exc

    def list_directory(self, role: str, relative: str = ".") -> List[str]:
        path = self.resolve_path(relative)
        outcome = self._intercept(role, "files.list", {"path": self.relative(path)})
        if not outcome.ok:
            raise ToolDenied(
                f"role '{role}' may not list '{relative}': {outcome.error}",
                detail={"role": role, "path": relative},
            )
        if not path.is_dir():
            raise OrchestratorError(
                ErrorCategory.TOOL_UNAVAILABLE, f"directory does not exist: {relative}"
            )
        entries: List[str] = []
        for child in sorted(path.iterdir(), key=lambda item: item.name):
            suffix = "/" if child.is_dir() else ""
            entries.append(child.name + suffix)
        return entries

    # ------------------------------------------------------------------ write
    def write_file(self, role: str, relative: str, content: str) -> Tuple[str, bool]:
        """Write *content* as *role*.

        Returns ``(relative_path, created)``. New paths use ``files.create``;
        existing paths use ``files.write`` (policy action ``modify``). The
        interceptor decides whether the role may do that.
        """

        if not isinstance(content, str):
            raise OrchestratorError(ErrorCategory.INVALID_HANDOFF, "file content must be a string")
        content, repaired = normalise_delivered_text(relative, content)
        encoded = content.encode("utf-8")
        if len(encoded) > self.config.max_file_bytes:
            raise OrchestratorError(
                ErrorCategory.CONFIGURATION_ERROR,
                f"file content exceeds the {self.config.max_file_bytes}-byte limit: {relative}",
            )

        path = self.resolve_path(relative)
        target = self.relative(path)
        created = not path.exists()
        method = "files.create" if created else "files.write"
        self._emit(
            "tool_call_started",
            f"{method} {target}",
            role=role,
            payload={"tool": method, "path": target, "role": role},
            category="tool",
            status="started",
        )
        outcome = self._intercept(role, method, {"path": target, "content_length": len(encoded)})
        if not outcome.ok:
            self._emit(
                "tool_call_failed",
                f"{method} {target} denied",
                level="ERROR",
                role=role,
                payload={
                    "tool": method,
                    "path": target,
                    "role": role,
                    "error": outcome.error,
                    "decision": outcome.decision,
                },
                category="tool",
                status="denied",
            )
            raise ToolDenied(
                f"role '{role}' may not {method.split('.')[1]} '{target}': {outcome.error}",
                detail={
                    "role": role,
                    "path": target,
                    "method": method,
                    "decision": outcome.decision,
                },
            )
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        except OSError as exc:
            self._emit(
                "tool_call_failed",
                f"{method} {target} failed",
                level="ERROR",
                role=role,
                payload={"tool": method, "path": target, "role": role, "error": str(exc)},
                category="tool",
                status="failed",
            )
            raise OrchestratorError(
                ErrorCategory.TOOL_UNAVAILABLE, f"unable to write {target}: {exc}"
            ) from exc
        if repaired:
            self._emit(
                "tool_call_normalised",
                f"{method} {target}: content was a double-escaped JSON string;"
                " the encoding layer was repaired before the write",
                role=role,
                payload={"tool": method, "path": target, "role": role, "repair": "json-unescape"},
                category="tool",
                status="completed",
            )
        self._emit(
            "tool_call_completed",
            f"{method} {target}",
            role=role,
            payload={
                "tool": method,
                "path": target,
                "role": role,
                "created": created,
                "bytes": len(encoded),
            },
            category="tool",
            status="completed",
        )
        return target, created

    def apply_file_changes(self, role: str, changes: Any) -> FileChangeResult:
        result = FileChangeResult()
        if not isinstance(changes, list):
            result.errors.append("file_changes must be a list")
            return result
        if len(changes) > self.config.max_file_changes:
            result.errors.append(
                f"file_changes contains {len(changes)} entries; the maximum is"
                f" {self.config.max_file_changes}"
            )
            return result

        seen: set = set()
        for index, change in enumerate(changes):
            if not isinstance(change, dict):
                result.errors.append(f"file_changes[{index}] must be an object")
                continue
            path_value = change.get("path")
            content_value = change.get("content")
            if not isinstance(path_value, str) or not path_value.strip():
                result.errors.append(f"file_changes[{index}].path must be a non-empty string")
                continue
            if not isinstance(content_value, str):
                result.errors.append(f"file_changes[{index}].content must be a string")
                continue
            try:
                target, created = self.write_file(role, path_value, content_value)
            except ToolDenied as exc:
                result.denied.append(
                    {
                        "path": str(path_value),
                        "reason": exc.message,
                        "category": exc.category.value,
                    }
                )
                continue
            except OrchestratorError as exc:
                result.errors.append(f"{path_value}: {exc.message}")
                continue
            if target in seen:
                result.errors.append(f"duplicate file_changes entry for '{target}'")
                continue
            seen.add(target)
            result.written.append(target)
            if not created:
                result.existing.append(target)
        return result

    # ------------------------------------------------------------------- tests
    def _allowed_test_command(self, command: str) -> Optional[str]:
        return validate_test_command(command, self.config.test_commands)

    def run_tests(self, role: str, command: str, cwd: Optional[str] = None) -> TestRun:
        started = time.monotonic()
        problem = self._allowed_test_command(command)
        if problem is not None:
            return TestRun(
                command=command,
                passed=False,
                exit_code=None,
                duration_ms=int((time.monotonic() - started) * 1000),
                output="",
                error=problem,
            )

        workdir = self.workspace
        if cwd:
            try:
                workdir = str(self.resolve_path(cwd))
            except OrchestratorError as exc:
                return TestRun(
                    command=command,
                    passed=False,
                    exit_code=None,
                    duration_ms=0,
                    output="",
                    error=exc.message,
                )

        outcome = self._intercept(
            role, "testing.execute", {"command": command, "cwd": workdir}
        )
        if not outcome.ok:
            return TestRun(
                command=command,
                passed=False,
                exit_code=None,
                duration_ms=int((time.monotonic() - started) * 1000),
                output="",
                denied=True,
                error=f"{outcome.error} ({outcome.decision})",
            )

        tokens = shlex.split(command)
        try:
            completed = subprocess.run(
                tokens,
                cwd=workdir,
                shell=False,
                capture_output=True,
                text=True,
                timeout=self.config.test_timeout,
                env=self._test_env(),
            )  # nosec B603 B404: command validated and tokens derived via shlex.split from allowed command
        except subprocess.TimeoutExpired as exc:
            output = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            return TestRun(
                command=command,
                passed=False,
                exit_code=None,
                duration_ms=int((time.monotonic() - started) * 1000),
                output=redact(output, _MAX_TEST_OUTPUT),
                error=f"test command exceeded the {self.config.test_timeout:.0f}s timeout",
            )
        except OSError as exc:
            return TestRun(
                command=command,
                passed=False,
                exit_code=None,
                duration_ms=int((time.monotonic() - started) * 1000),
                output="",
                error=f"unable to execute test command: {exc}",
            )

        combined = (completed.stdout or "") + (
            ("\n" + completed.stderr) if completed.stderr else ""
        )
        return TestRun(
            command=command,
            passed=completed.returncode == 0,
            exit_code=completed.returncode,
            duration_ms=int((time.monotonic() - started) * 1000),
            output=redact(combined, _MAX_TEST_OUTPUT),
        )

    def _test_env(self) -> Dict[str, str]:
        """Minimal subprocess environment; secrets are not forwarded blindly."""

        keep = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "VIRTUAL_ENV")
        env = {key: os.environ[key] for key in keep if key in os.environ}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    # ------------------------------------------------------------------ verify
    def verify_changed_files(self, role: str, paths: Iterable[str]) -> List[str]:
        """Read back each written file as *role* and return content problems."""

        problems: List[str] = []
        for relative in paths:
            try:
                self.read_file(role, relative)
            except OrchestratorError as exc:
                problems.append(f"{relative}: {exc.message}")
        return problems

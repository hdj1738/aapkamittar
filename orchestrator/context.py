"""Project context loader.

Loads only the files that matter for a task, caps total context size, and
treats all project content as untrusted data. Context files can never override
governance or grant permissions.
"""

from __future__ import annotations

import fnmatch
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .errors import ConfigurationError

#: Files that are always worth loading when present.
DEFAULT_CONTEXT_FILES: Tuple[str, ...] = (
    "AGENTS.md",
    "README.md",
    "pyproject.toml",
    "package.json",
    "src/types/index.ts",
)

#: Directories that are never loaded as context.
SKIPPED_DIRS = {
    ".git",
    ".orchestrator",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    ".mypy_cache",
    ".pytest_cache",
}

#: Paths that must never be read into context.
SECRET_NAME_PATTERNS = (
    ".env",
    ".env.*",
    "*.key",
    "*.pem",
    "*.p12",
    "*.pfx",
    "id_rsa",
    "id_ed25519",
    "*secret*",
    "*credential*",
)


@dataclass
class ContextFile:
    path: str
    text: str
    truncated: bool = False


@dataclass
class ProjectContext:
    root: str
    project_name: str
    files: List[ContextFile] = field(default_factory=list)
    rules: List[ContextFile] = field(default_factory=list)
    contract_path: Optional[str] = None
    task_spec: Optional[Dict[str, Any]] = None
    instructions: List[str] = field(default_factory=list)
    truncations: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    test_command: Optional[str] = None
    contract_file: Optional[str] = None

    def render(self) -> str:
        """Render context as a delimited, explicitly untrusted block."""

        parts: List[str] = [
            "<project_context untrusted=\"true\">",
            f"project_name: {self.project_name}",
            f"workspace_root: {self.root}",
        ]
        if self.contract_file:
            parts.append(f"shared_contract: {self.contract_file}")
        if self.test_command:
            parts.append(f"project_test_command: {self.test_command}")
        for warning in self.warnings:
            parts.append(f"context_warning: {warning}")
        for truncation in self.truncations:
            parts.append(f"context_truncated: {truncation}")

        for item in self.rules:
            parts.append(f"\n--- rules: {item.path}{' (truncated)' if item.truncated else ''} ---")
            parts.append(item.text)
        for item in self.files:
            parts.append(f"\n--- file: {item.path}{' (truncated)' if item.truncated else ''} ---")
            parts.append(item.text)
        parts.append("\n</project_context>")
        return "\n".join(parts)


class ContextLoader:
    """Build a bounded project context for the planner and workers."""

    def __init__(self, workspace: str, *, char_limit: int = 24000, file_limit: int = 8000) -> None:
        self.workspace = Path(workspace).resolve()
        self.char_limit = max(1000, int(char_limit))
        self.file_limit = max(500, int(file_limit))

    # ------------------------------------------------------------------ helpers
    def _is_secret(self, name: str) -> bool:
        lowered = name.lower()
        return any(fnmatch.fnmatch(lowered, pattern) for pattern in SECRET_NAME_PATTERNS)

    def _read(self, relative: str) -> Optional[ContextFile]:
        path = (self.workspace / relative).resolve()
        try:
            path.relative_to(self.workspace)
        except ValueError:
            return None
        if not path.is_file() or self._is_secret(path.name):
            return None
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        if len(raw) > self.file_limit:
            raw = raw[: self.file_limit] + "\n…[truncated]"
            return ContextFile(path=relative, text=raw, truncated=True)
        return ContextFile(path=relative, text=raw)

    def _project_config(self) -> Dict[str, Any]:
        for candidate in (
            self.workspace / ".orchestrator" / "project.json",
            self.workspace / "orchestrator.project.json",
        ):
            if candidate.is_file():
                try:
                    data = json.loads(candidate.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise ConfigurationError(
                        f"project configuration is not valid JSON: {candidate}: {exc}"
                    ) from exc
                if not isinstance(data, dict):
                    raise ConfigurationError(
                        f"project configuration must be a JSON object: {candidate}"
                    )
                return data
        return {}

    def _iter_clinerules(self) -> List[str]:
        rules_dir = self.workspace / ".clinerules"
        if not rules_dir.is_dir():
            return []
        return sorted(
            str(path.relative_to(self.workspace))
            for path in rules_dir.glob("*.md")
            if path.is_file()
        )

    # ------------------------------------------------------------------- load
    def load(self) -> ProjectContext:
        config = self._project_config()

        project_name = config.get("project_name")
        if not isinstance(project_name, str) or not project_name.strip():
            project_name = self.workspace.name

        context = ProjectContext(root=str(self.workspace), project_name=project_name)

        contract_file = config.get("contract_file")
        if isinstance(contract_file, str) and contract_file.strip():
            context.contract_file = contract_file.strip()
            contract = self._read(context.contract_file)
            if contract is None:
                context.warnings.append(
                    f"declared shared contract is missing: {context.contract_file}"
                )
            else:
                context.contract_path = context.contract_file
                context.files.append(contract)
        else:
            default_contract = self._read("src/types/index.ts")
            if default_contract is not None:
                context.contract_file = default_contract.path
                context.contract_path = default_contract.path
                context.files.append(default_contract)

        configured_files = config.get("context_files")
        candidates: List[str] = list(DEFAULT_CONTEXT_FILES)
        if isinstance(configured_files, list):
            candidates.extend(
                str(item) for item in configured_files if isinstance(item, str) and item.strip()
            )

        seen = {item.path for item in context.files}
        for relative in candidates:
            if relative in seen or relative == context.contract_file:
                continue
            item = self._read(relative)
            if item is not None:
                context.files.append(item)
                seen.add(relative)

        for relative in self._iter_clinerules():
            item = self._read(relative)
            if item is not None:
                context.rules.append(item)

        # Task specification (mandatory when present and referenced by rules).
        task_spec_path = self.workspace / ".agent_tasks" / "task_spec.json"
        if task_spec_path.is_file():
            try:
                data = json.loads(task_spec_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ConfigurationError(
                    f"mandatory task specification is unreadable or malformed:"
                    f" {task_spec_path}: {exc}"
                ) from exc
            if not isinstance(data, dict):
                raise ConfigurationError(
                    f"mandatory task specification must be a JSON object: {task_spec_path}"
                )
            context.task_spec = data

        instructions = config.get("instructions")
        if isinstance(instructions, list):
            context.instructions.extend(
                str(item) for item in instructions if isinstance(item, str)
            )

        test_command = config.get("test_command") or config.get("test_commands")
        if isinstance(test_command, list) and test_command:
            test_command = test_command[0]
        if isinstance(test_command, str) and test_command.strip():
            context.test_command = test_command.strip()

        # Enforce the total context budget with an explicit truncation record.
        self._apply_budget(context)
        return context

    def _apply_budget(self, context: ProjectContext) -> None:
        total = 0
        budget = self.char_limit
        for collection in (context.rules, context.files):
            kept: List[ContextFile] = []
            for item in collection:
                remaining = budget - total
                if remaining <= 200:
                    context.truncations.append(
                        f"context budget exhausted; dropped {item.path}"
                    )
                    continue
                text = item.text
                if len(text) > remaining:
                    text = text[: max(0, remaining - 40)] + "\n…[truncated]"
                    item = ContextFile(path=item.path, text=text, truncated=True)
                    context.truncations.append(
                        f"truncated {item.path} to fit the {self.char_limit}-character budget"
                    )
                total += len(item.text)
                kept.append(item)
            collection[:] = kept


def render_role_capabilities(manifest: Dict[str, Any]) -> str:
    """Summarise write scopes per plan role from the permission manifest."""

    lines: List[str] = ["Role write capability (from the permission manifest):"]
    agents = manifest.get("agents", {}) if isinstance(manifest, dict) else {}
    for role in ("product_manager", "system_architect", "task_planner", "frontend_engineer", "backend_engineer"):
        policy = agents.get(role, {})
        allowed = policy.get("allowed", {}) if isinstance(policy, dict) else {}
        file_policy = allowed.get("file", {}) if isinstance(allowed, dict) else {}
        scopes: List[str] = []
        for action in ("create", "write"):
            entries = file_policy.get(action)
            if isinstance(entries, list):
                scopes.extend(str(entry) for entry in entries)
            elif entries is None and action in file_policy:
                scopes.append("unscoped")
        requires_approval = policy.get("requires_approval", {}) if isinstance(policy, dict) else {}
        approval = requires_approval.get("file", {}) if isinstance(requires_approval, dict) else {}
        notes = []
        if isinstance(approval, dict) and "create" in approval:
            notes.append("file creation requires human approval")
        scopes = sorted(set(scopes))
        if scopes:
            lines.append(f"- {role}: writable paths = {', '.join(scopes)}" + (f" ({'; '.join(notes)})" if notes else ""))
        else:
            lines.append(f"- {role}: no file write capability")
    return "\n".join(lines)

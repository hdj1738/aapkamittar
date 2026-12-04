"""Runtime composition and the public orchestration API."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .agents import AgentRegistry, Dispatcher
from .capability_registry import discover_from_repo
from .config import RuntimeConfig
from .context import ContextLoader
from .errors import ConfigurationError, ErrorCategory, OrchestratorError
from .identity import verify_manifest_identity
from .models import GatewayBackend, ModelBackend, ModelRouter
from .reporting import build_report, render_markdown
from .store import RunState, Store
from .supervisor import Supervisor
from .tools import GovernedTools


def load_manifest(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            manifest = json.load(handle)
    except OSError as exc:
        raise ConfigurationError(f"unable to read manifest '{path}': {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigurationError(f"manifest '{path}' is not valid JSON: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ConfigurationError(f"manifest '{path}' must be a JSON object")
    verify_manifest_identity(manifest)
    return manifest


class Orchestrator:
    """High-level facade used by the CLI and tests."""

    def __init__(self, config: RuntimeConfig, backend: Optional[ModelBackend] = None) -> None:
        config.validate()
        config.ensure_state_dirs()
        self.config = config
        self.manifest = load_manifest(config.manifest_path)
        if backend is None:
            if config.model_backend == "mock":
                raise ConfigurationError(
                    "the mock model backend cannot be constructed by the CLI;"
                    " inject a ModelBackend programmatically"
                )
            backend = GatewayBackend(config.gateway_url, config.gateway_api_key_env)
        self.backend = backend
        self.store = Store(str(config.db_path()))
        self.router = ModelRouter(backend, config)
        self.registry = AgentRegistry(config, self.manifest)
        # The unified capability registry is built from the same sources the
        # runtime already trusts (routing policy, gateway config, this
        # registry's roles, the skill lockfile, the governed tool surface), so
        # a run can record which capability it selected and why. Discovery
        # failures fail construction here rather than at dispatch time.
        self.capabilities = discover_from_repo(self.manifest, self.registry)
        self.tools = GovernedTools(config, self.manifest)
        self.dispatcher = Dispatcher(self.router, self.registry)
        self.supervisor = Supervisor(
            config,
            self.store,
            self.router,
            self.registry,
            self.dispatcher,
            self.tools,
            capabilities=self.capabilities,
        )

    # ------------------------------------------------------------------ intake
    def submit(self, task: str) -> Dict[str, Any]:
        if not isinstance(task, str) or not task.strip():
            raise OrchestratorError(
                ErrorCategory.CONFIGURATION_ERROR, "task description must not be empty"
            )
        if len(task) > 20000:
            raise OrchestratorError(
                ErrorCategory.CONFIGURATION_ERROR,
                "task description exceeds the 20000-character limit",
            )
        return self.store.create_run(
            task.strip(),
            str(Path(self.config.workspace).resolve()),
            self.config.manifest_path,
            self.config.model_backend,
        )

    def run_task(self, task: str, *, quiet: bool = False) -> Dict[str, Any]:
        run = self.submit(task)
        return self.execute(run["run_id"], quiet=quiet)

    def execute(self, run_id: str, *, resume: bool = False, quiet: bool = False) -> Dict[str, Any]:
        return self.supervisor.execute(run_id, resume=resume, quiet=quiet)

    def resume(self, run_id: str, *, quiet: bool = False) -> Dict[str, Any]:
        run = self.get(run_id)
        if run is None:
            raise OrchestratorError(
                ErrorCategory.PERSISTENCE_FAILURE, f"unknown task '{run_id}'"
            )
        if run["state"] in RunState.TERMINAL:
            raise OrchestratorError(
                ErrorCategory.CONFIGURATION_ERROR,
                f"task {run['run_id']} is already {run['state']} and cannot be resumed",
            )
        if run["state"] == RunState.BLOCKED:
            raise OrchestratorError(
                ErrorCategory.CONFIGURATION_ERROR,
                f"task {run['run_id']} is BLOCKED; fix the external condition and"
                " start a new run, or inspect it with 'show'",
            )
        if run["state"] == RunState.PAUSED:
            # Paused on human input: resumable by design. The supervisor
            # re-evaluates the human gate from durable state, so the resume is
            # a no-op that pauses again when the assignments are not accepted
            # yet, and continues when they are.
            return self.execute(run["run_id"], resume=True, quiet=quiet)
        return self.execute(run["run_id"], resume=True, quiet=quiet)

    # ------------------------------------------------------------------- query
    def get(self, identifier: str) -> Optional[Dict[str, Any]]:
        return self.store.resolve_run(identifier)

    def require(self, identifier: str) -> Dict[str, Any]:
        run = self.get(identifier)
        if run is None:
            raise OrchestratorError(
                ErrorCategory.PERSISTENCE_FAILURE, f"unknown task '{identifier}'"
            )
        return run

    def list(self, limit: int = 20) -> List[Dict[str, Any]]:
        return self.store.list_runs(limit, workspace=str(Path(self.config.workspace).resolve()))

    def status(self, identifier: str) -> Dict[str, Any]:
        run = self.require(identifier)
        subtasks = self.store.subtasks(run["run_id"])
        events = self.store.events(run["run_id"], limit=50)
        return {"run": run, "subtasks": subtasks, "events": events}

    def show(self, identifier: str) -> Dict[str, Any]:
        result = self.status(identifier)
        run = result["run"]
        events = self.store.events(run["run_id"])
        subtasks = result["subtasks"]
        report = run.get("final_report") or build_report(run, subtasks, events)
        return {**result, "events": events, "report": report}

    def markdown(self, identifier: str) -> str:
        return render_markdown(self.show(identifier)["report"])

    # ----------------------------------------------------------------- control
    def cancel(self, identifier: str) -> Dict[str, Any]:
        run = self.require(identifier)
        if run["state"] in RunState.TERMINAL:
            return {
                "run": run,
                "message": f"task {run['run_id']} is already {run['state']}",
            }
        self.store.request_cancel(run["run_id"])
        return {
            "run": self.store.get_run(run["run_id"]),
            "message": (
                f"cancellation requested for {run['run_id']}; a running process will"
                " stop at the next safe checkpoint"
            ),
        }

    def context_preview(self) -> Dict[str, Any]:
        loader = ContextLoader(
            self.config.workspace,
            char_limit=self.config.context_char_limit,
            file_limit=self.config.context_file_limit,
        )
        context = loader.load()
        return {
            "project_name": context.project_name,
            "contract_file": context.contract_file,
            "test_command": context.test_command,
            "files": [item.path for item in context.files],
            "rules": [item.path for item in context.rules],
            "truncations": context.truncations,
            "warnings": context.warnings,
            "rendered_chars": len(context.render()),
        }

    def close(self) -> None:
        self.store.close()


def build(
    workspace: Optional[str] = None,
    *,
    state_dir: Optional[str] = None,
    manifest_path: Optional[str] = None,
    gateway_url: Optional[str] = None,
    model_backend: Optional[str] = None,
    max_rework: Optional[int] = None,
    max_parallel: Optional[int] = None,
    request_timeout: Optional[float] = None,
    run_timeout: Optional[float] = None,
    max_steps: Optional[int] = None,
    backend: Optional[ModelBackend] = None,
) -> Orchestrator:
    config = RuntimeConfig.build(
        workspace,
        state_dir=state_dir,
        manifest_path=manifest_path,
        gateway_url=gateway_url,
        model_backend=model_backend,
        max_rework=max_rework,
        max_parallel=max_parallel,
        request_timeout=request_timeout,
        run_timeout=run_timeout,
        max_steps=max_steps,
    )
    return Orchestrator(config, backend=backend)

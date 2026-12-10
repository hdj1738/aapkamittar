"""Runtime configuration with explicit limits and validation.

All knobs are environment-overridable so the runtime can be deployed without
editing source. Every limit is explicit and bounded.

Fallback control:
  ORCHESTRATOR_PLAN_FALLBACK (default on): when the planner exhausts its
  attempts, a deterministic fallback plan is constructed from the request
  instead of raising ModelResponseError. Set to "0" or "false" to disable
  and restore the old raise behaviour.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, Tuple

from .errors import ConfigurationError

_KIT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_TEST_COMMANDS: Tuple[str, ...] = (
    "python3 -m unittest",
    "python -m unittest",
    "python3 -m pytest",
    "python -m pytest",
    "pytest",
    "npm test",
    "npm run test",
    "yarn test",
)

#: Purposes map to the complexity tier used by the existing routing policy.
PURPOSE_COMPLEXITY = {
    "plan": "complex",
    "worker": "moderate",
    "qa": "moderate",
    "audit": "critical",
}


def _env_str(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw in (None, ""):
        return default
    lowered = raw.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    raise ConfigurationError(f"{name} must be a boolean (got {raw!r})")


def _env_int(name: str, default: int, minimum: int, maximum: Optional[int] = None) -> int:
    raw = os.environ.get(name)
    if raw in (None, ""):
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer") from exc
    if value < minimum:
        raise ConfigurationError(f"{name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ConfigurationError(f"{name} must be <= {maximum}")
    return value


def _env_float(name: str, default: float, minimum: float) -> float:
    raw = os.environ.get(name)
    if raw in (None, ""):
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number") from exc
    if value < minimum:
        raise ConfigurationError(f"{name} must be >= {minimum}")
    return value


@dataclass
class RuntimeConfig:
    """Resolved runtime configuration."""

    workspace: str
    state_dir: str
    manifest_path: str
    gateway_url: str = "http://127.0.0.1:4000"
    gateway_api_key_env: str = "LITELLM_API_KEY"
    request_timeout: float = 60.0
    max_retries: int = 2
    retry_backoff: float = 0.5
    max_plan_attempts: int = 2
    max_plan_tasks: int = 12
    orchestrator_plan_fallback: bool = True
    max_rework: int = 2
    max_parallel: int = 1
    max_steps: int = 200
    run_timeout: float = 1800.0
    test_timeout: float = 300.0
    #: Project context budget. The configured provider is Groq's free tier,
    #: which allows 8,000 tokens per minute. Groq counts prompt tokens plus
    #: the reserved max_tokens against that limit, so the context has to stay
    #: small enough for the largest reserved completion (4096 tokens) to fit:
    #: 12000 chars is roughly 2700 tokens, leaving headroom under the cap.
    context_char_limit: int = 12000
    context_file_limit: int = 4000
    model_backend: str = "gateway"
    #: Predictor advisory mode (cognitive learning core, phase 3): off = the
    #: phase-2 behaviour byte for byte; shadow = advisories recorded and
    #: scored but never injected; live = advisories may shape prompts, lower
    #: the rework limit within bounds, or add a human-ask pause.
    cognitive_advisory_mode: str = "off"
    #: Phase-4 task-success predictions are recorded only when explicitly
    #: enabled; they never enter prompts or any runtime decision.
    shadow_predictions: bool = False
    orchestrator_preference_capture: bool = True
    #: Alias cooldown window in seconds for rate-limited / provider-unavailable aliases.
    #: Default 300, range 0-3600, env ORCHESTRATOR_ALIAS_COOLDOWN_SECONDS.
    orchestrator_alias_cooldown_seconds: int = 300
    #: Advisory rework caps never go below this (nor above ``max_rework``).
    cognitive_rework_floor: int = 1
    #: The cap used when the advisory engine has no better suggestion.
    cognitive_rework_cap_default: int = 2
    #: Calibrated confidence below which a human-ask is advised.
    cognitive_human_ask_threshold: float = 0.4
    #: Recorded episodes required before live advisories are given at all.
    cognitive_min_episodes: int = 200
    allowed_roots: Tuple[str, ...] = ()
    test_commands: Tuple[str, ...] = DEFAULT_TEST_COMMANDS
    default_test_command: Optional[str] = None
    max_file_changes: int = 20
    max_file_bytes: int = 400_000

    # ------------------------------------------------------------------ helpers
    @property
    def workspace_path(self) -> Path:
        return Path(self.workspace)

    def state_path(self) -> Path:
        return Path(self.state_dir)

    def db_path(self) -> Path:
        return self.state_path() / "state.db"

    def log_dir(self) -> Path:
        return self.state_path() / "logs"

    def validate(self) -> None:
        workspace = Path(self.workspace)
        if not workspace.exists():
            raise ConfigurationError(f"workspace does not exist: {self.workspace}")
        if not workspace.is_dir():
            raise ConfigurationError(f"workspace is not a directory: {self.workspace}")
        if self.allowed_roots:
            resolved = os.path.realpath(str(workspace))
            permitted = False
            for root in self.allowed_roots:
                root_real = os.path.realpath(root)
                try:
                    if os.path.commonpath([root_real, resolved]) == root_real:
                        permitted = True
                        break
                except ValueError:
                    continue
            if not permitted:
                raise ConfigurationError(
                    f"workspace '{self.workspace}' is outside the allowed roots"
                    f" configured in ORCHESTRATOR_ALLOWED_ROOTS"
                )
        if not Path(self.manifest_path).is_file():
            raise ConfigurationError(f"manifest not found: {self.manifest_path}")
        if self.max_parallel < 1:
            raise ConfigurationError("max_parallel must be >= 1")
        if self.max_parallel > 4:
            raise ConfigurationError("max_parallel must be <= 4 (conservative limit)")
        if self.max_rework < 0:
            raise ConfigurationError("max_rework must be >= 0")
        if self.max_rework > 10:
            raise ConfigurationError("max_rework must be <= 10")
        if self.max_steps < 1:
            raise ConfigurationError("max_steps must be >= 1")
        if self.max_plan_attempts < 1:
            raise ConfigurationError("max_plan_attempts must be >= 1")
        if self.max_plan_tasks < 1 or self.max_plan_tasks > 24:
            raise ConfigurationError("max_plan_tasks must be between 1 and 24")
        if self.request_timeout <= 0:
            raise ConfigurationError("request_timeout must be positive")
        if self.run_timeout <= 0:
            raise ConfigurationError("run_timeout must be positive")
        if self.model_backend not in ("gateway", "mock"):
            raise ConfigurationError(
                f"unknown model backend '{self.model_backend}' (expected 'gateway' or 'mock')"
            )
        if (
            self.model_backend == "mock"
            and os.environ.get("ORCHESTRATOR_ENABLE_MOCK_BACKEND") != "1"
        ):
            raise ConfigurationError(
                "the mock model backend is disabled; set ORCHESTRATOR_ENABLE_MOCK_BACKEND=1 to"
                " enable it (development only)"
            )
        if self.cognitive_advisory_mode not in ("off", "shadow", "live"):
            raise ConfigurationError(
                f"unknown cognitive advisory mode '{self.cognitive_advisory_mode}'"
                " (expected 'off', 'shadow' or 'live')"
            )
        if self.cognitive_rework_floor < 0:
            raise ConfigurationError("cognitive_rework_floor must be >= 0")
        if self.cognitive_rework_cap_default < 0:
            raise ConfigurationError("cognitive_rework_cap_default must be >= 0")
        if not 0.0 <= self.cognitive_human_ask_threshold <= 1.0:
            raise ConfigurationError("cognitive_human_ask_threshold must be within [0, 1]")
        if self.cognitive_min_episodes < 0:
            raise ConfigurationError("cognitive_min_episodes must be >= 0")

    # ----------------------------------------------------------------- factory
    @classmethod
    def build(
        cls,
        workspace: Optional[str] = None,
        *,
        state_dir: Optional[str] = None,
        manifest_path: Optional[str] = None,
        gateway_url: Optional[str] = None,
        model_backend: Optional[str] = None,
        test_commands: Optional[Iterable[str]] = None,
        default_test_command: Optional[str] = None,
        max_rework: Optional[int] = None,
        max_parallel: Optional[int] = None,
        request_timeout: Optional[float] = None,
        run_timeout: Optional[float] = None,
        max_plan_attempts: Optional[int] = None,
        max_steps: Optional[int] = None,
    ) -> "RuntimeConfig":
        resolved_workspace = os.path.abspath(
            os.path.expanduser(workspace or os.environ.get("WORKSPACE_ROOT") or os.getcwd())
        )
        resolved_state = os.path.abspath(
            os.path.expanduser(
                state_dir
                or os.environ.get("ORCHESTRATOR_STATE_DIR")
                or os.path.join(resolved_workspace, ".orchestrator")
            )
        )
        resolved_manifest = os.path.abspath(
            os.path.expanduser(
                manifest_path
                or os.environ.get("MCP_MANIFEST")
                or str(_KIT_ROOT / "mcp_governance" / "manifest.json")
            )
        )

        if test_commands is None:
            raw_commands = os.environ.get("ORCHESTRATOR_TEST_COMMANDS")
            commands = (
                tuple(item.strip() for item in raw_commands.split(",") if item.strip())
                if raw_commands
                else DEFAULT_TEST_COMMANDS
            )
        else:
            commands = tuple(test_commands)

        raw_roots = os.environ.get("ORCHESTRATOR_ALLOWED_ROOTS", "")
        allowed_roots = tuple(
            os.path.abspath(os.path.expanduser(item.strip()))
            for item in raw_roots.replace(os.pathsep, ",").split(",")
            if item.strip()
        )

        config = cls(
            workspace=resolved_workspace,
            state_dir=resolved_state,
            manifest_path=resolved_manifest,
            gateway_url=gateway_url
            or os.environ.get("ORCHESTRATOR_GATEWAY_URL")
            or os.environ.get("LITELLM_BASE_URL")
            or "http://127.0.0.1:4000",
            gateway_api_key_env=_env_str("ORCHESTRATOR_GATEWAY_KEY_ENV", "LITELLM_API_KEY"),
            request_timeout=request_timeout
            if request_timeout is not None
            else _env_float("ORCHESTRATOR_REQUEST_TIMEOUT", 60.0, 1.0),
            max_retries=_env_int("ORCHESTRATOR_MAX_RETRIES", 2, 0, 10),
            retry_backoff=_env_float("ORCHESTRATOR_RETRY_BACKOFF", 0.5, 0.0),
            max_plan_attempts=max_plan_attempts
            if max_plan_attempts is not None
            else _env_int("ORCHESTRATOR_MAX_PLAN_ATTEMPTS", 2, 1, 5),
            orchestrator_plan_fallback=_env_bool(
                "ORCHESTRATOR_PLAN_FALLBACK", True
            ),
            max_plan_tasks=_env_int("ORCHESTRATOR_MAX_PLAN_TASKS", 12, 1, 24),
            max_rework=max_rework
            if max_rework is not None
            else _env_int("ORCHESTRATOR_MAX_REWORK", 2, 0, 10),
            max_parallel=max_parallel
            if max_parallel is not None
            else _env_int("ORCHESTRATOR_MAX_PARALLEL", 1, 1, 4),
            max_steps=max_steps
            if max_steps is not None
            else _env_int("ORCHESTRATOR_MAX_STEPS", 200, 1, 100_000),
            run_timeout=run_timeout
            if run_timeout is not None
            else _env_float("ORCHESTRATOR_RUN_TIMEOUT", 1800.0, 1.0),
            test_timeout=_env_float("ORCHESTRATOR_TEST_TIMEOUT", 300.0, 1.0),
            context_char_limit=_env_int("ORCHESTRATOR_CONTEXT_CHARS", 12000, 1000, 200_000),
            context_file_limit=_env_int("ORCHESTRATOR_CONTEXT_FILE_CHARS", 4000, 500, 100_000),
            model_backend=model_backend
            or os.environ.get("ORCHESTRATOR_MODEL_BACKEND")
            or "gateway",
            allowed_roots=allowed_roots,
            test_commands=commands,
            default_test_command=default_test_command
            if default_test_command is not None
            else (os.environ.get("ORCHESTRATOR_DEFAULT_TEST_COMMAND") or None),
            max_file_changes=_env_int("ORCHESTRATOR_MAX_FILE_CHANGES", 20, 1, 500),
            max_file_bytes=_env_int("ORCHESTRATOR_MAX_FILE_BYTES", 400_000, 1024, 10_000_000),
            cognitive_advisory_mode=_env_str(
                "ORCHESTRATOR_COGNITIVE_ADVISORY_MODE", "off"
            ),
            shadow_predictions=_env_bool("ORCHESTRATOR_SHADOW_PREDICTIONS", False),
            orchestrator_preference_capture=_env_bool(
                "ORCHESTRATOR_PREFERENCE_CAPTURE", True
            ),
            orchestrator_alias_cooldown_seconds=_env_int(
                "ORCHESTRATOR_ALIAS_COOLDOWN_SECONDS", 300, 0, 3600
            ),
        )
        config.validate()
        return config

    def ensure_state_dirs(self) -> None:
        self.state_path().mkdir(parents=True, exist_ok=True)
        self.log_dir().mkdir(parents=True, exist_ok=True)

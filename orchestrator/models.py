"""Model execution layer.

Reuses the existing routing policy in ``litellm/routing.py`` for role ->
complexity -> model alias resolution, and talks to the configured LiteLLM
gateway over its OpenAI-compatible HTTP API.

Constraints enforced here:

* Only model aliases configured in ``litellm/config.yaml`` are permitted.
* No paid fallback and no silent provider substitution — an unavailable alias
  fails and the caller records the failure.
* Timeouts and bounded retries with backoff for transient provider errors.
* Secrets are never logged.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .errors import (
    ConfigurationError,
    ErrorCategory,
    ModelResponseError,
    OrchestratorError,
)

#: Default cooldown window in seconds for rate-limited / provider-unavailable aliases.
#: Can be overridden via ORCHESTRATOR_ALIAS_COOLDOWN_SECONDS (0-3600, default 300).
_ALIAS_COOLDOWN_DEFAULT = 300

_KIT_ROOT = Path(__file__).resolve().parent.parent
_ROUTING_PATH = _KIT_ROOT / "litellm" / "routing.py"
_LITELLM_CONFIG = _KIT_ROOT / "litellm" / "config.yaml"

_REDACT_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)((?:api[_-]?key|secret|password|token|authorization)\s*[=:]\s*)([^\s&;,]+)"),
)


def redact(text: Any, limit: int = 2000) -> str:
    """Remove credential-shaped substrings from text destined for logs."""

    if text is None:
        return ""
    value = text if isinstance(text, str) else str(text)
    for pattern in _REDACT_PATTERNS:
        value = pattern.sub(lambda m: (m.group(1) + "[REDACTED]") if m.groups() else "[REDACTED]", value)
    return value[:limit]


# ---------------------------------------------------------------------------
# Routing bridge (existing routing policy is the source of truth)
# ---------------------------------------------------------------------------

_routing_module: Any = None


def routing_module() -> Any:
    """Load ``litellm/routing.py`` by path to avoid package name collisions."""

    global _routing_module
    if _routing_module is None:
        if not _ROUTING_PATH.is_file():
            raise ConfigurationError(f"routing policy not found: {_ROUTING_PATH}")
        spec = importlib.util.spec_from_file_location("_kit_model_routing", _ROUTING_PATH)
        if spec is None or spec.loader is None:  # pragma: no cover - defensive
            raise ConfigurationError("unable to load routing policy module")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _routing_module = module
    return _routing_module


_alias_cache: Optional[set] = None


def configured_aliases() -> set:
    """Return the aliases permitted by the gateway configuration.

    Reads ``litellm/config.yaml`` when PyYAML is available; otherwise falls
    back to the alias constants in the routing policy.
    """

    global _alias_cache
    if _alias_cache is not None:
        return set(_alias_cache)

    aliases: set = set()
    if _LITELLM_CONFIG.is_file():
        try:
            import yaml  # type: ignore

            with _LITELLM_CONFIG.open("r", encoding="utf-8") as handle:
                config = yaml.safe_load(handle) or {}
            for entry in config.get("model_list", []) or []:
                if isinstance(entry, dict) and isinstance(entry.get("model_name"), str):
                    aliases.add(entry["model_name"])
        except Exception:
            aliases = set()

    if not aliases:
        routing = routing_module()
        aliases = set(getattr(routing, "PROVIDER_MAP", {}).keys())

    if not aliases:
        raise ConfigurationError("no model aliases configured for the gateway")
    _alias_cache = aliases
    return set(aliases)


def infer_complexity(purpose: str) -> str:
    from .config import PURPOSE_COMPLEXITY

    if purpose not in PURPOSE_COMPLEXITY:
        raise ConfigurationError(f"unknown model purpose '{purpose}'")
    return PURPOSE_COMPLEXITY[purpose]


@dataclass
class ModelRequest:
    role: str
    purpose: str
    system: str
    prompt: str
    model_alias: str
    temperature: float = 0.1
    max_tokens: int = 4096


@dataclass
class ModelResponse:
    text: str
    model_alias: str
    provider: str
    usage: Dict[str, Any] = field(default_factory=dict)
    meta: Dict[str, Any] = field(default_factory=dict)


class ModelBackend:
    """Interface implemented by concrete model transports."""

    name = "abstract"

    def complete(self, request: ModelRequest, timeout: float) -> ModelResponse:
        raise NotImplementedError

    def health(self) -> Tuple[bool, str]:
        return True, "ok"


# ---------------------------------------------------------------------------
# LiteLLM gateway backend (OpenAI-compatible HTTP)
# ---------------------------------------------------------------------------


def _chat_endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/v1"):
        return base + "/chat/completions"
    return base + "/v1/chat/completions"


def _provider_for_alias(alias: str) -> str:
    try:
        routing = routing_module()
        provider = routing.get_provider(alias)
        return str(provider) if provider else "unknown"
    except Exception:
        return "unknown"


class GatewayBackend(ModelBackend):
    """HTTP client for a running LiteLLM proxy (OpenAI-compatible)."""

    name = "gateway"

    def __init__(self, base_url: str, api_key_env: str = "LITELLM_API_KEY") -> None:
        self.base_url = base_url
        self.api_key_env = api_key_env
        self.endpoint = _chat_endpoint(base_url)

    def _api_key(self) -> Optional[str]:
        value = os.environ.get(self.api_key_env)
        return value or None

    def health(self) -> Tuple[bool, str]:
        base = self.base_url.rstrip("/")
        health_url = base + "/health/liveliness"
        # Validate URL scheme is http/https to prevent SSRF via file:// or other schemes
        if not health_url.startswith(("http://", "https://")):
            return False, f"invalid URL scheme for health check: {health_url}"
        try:
            request = urllib.request.Request(health_url, method="GET")
            with urllib.request.urlopen(request, timeout=5) as response:  # nosec B310: URL scheme validated to http/https
                response.read(256)
            return True, "gateway reachable"
        except Exception as exc:  # pragma: no cover - depends on environment
            return False, f"gateway unreachable: {redact(exc, 200)}"

    def complete(self, request: ModelRequest, timeout: float) -> ModelResponse:
        payload = {
            "model": request.model_alias,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.prompt},
            ],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
            "stream": False,
        }
        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        api_key = self._api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        http_request = urllib.request.Request(
            self.endpoint, data=body, headers=headers, method="POST"
        )
        # Validate URL scheme is http/https to prevent SSRF via file:// or other schemes
        if not self.endpoint.startswith(("http://", "https://")):
            raise ConfigurationError(
                f"invalid URL scheme for model request: {self.endpoint}",
            )
        try:
            with urllib.request.urlopen(http_request, timeout=timeout) as response:  # nosec B310: URL scheme validated to http/https
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            with contextlib.suppress(Exception):
                detail = exc.read().decode("utf-8", "replace")[:500]
            if exc.code == 429:
                raise OrchestratorError(
                    ErrorCategory.RATE_LIMITED,
                    f"provider rate limited alias '{request.model_alias}'",
                    retryable=True,
                    detail={"status": exc.code, "body": redact(detail)},
                ) from exc
            if exc.code >= 500:
                raise OrchestratorError(
                    ErrorCategory.PROVIDER_UNAVAILABLE,
                    f"provider error {exc.code} for alias '{request.model_alias}'",
                    retryable=True,
                    detail={"status": exc.code, "body": redact(detail)},
                ) from exc
            raise OrchestratorError(
                ErrorCategory.CONFIGURATION_ERROR,
                f"gateway rejected the request ({exc.code}) for alias '{request.model_alias}'",
                retryable=False,
                detail={"status": exc.code, "body": redact(detail)},
            ) from exc
        except (urllib.error.URLError, socket.timeout, TimeoutError) as exc:
            raise OrchestratorError(
                ErrorCategory.PROVIDER_UNAVAILABLE,
                f"gateway unavailable at {self.base_url}: {redact(exc, 200)}",
                retryable=True,
            ) from exc

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise OrchestratorError(
                ErrorCategory.PROVIDER_UNAVAILABLE,
                "gateway returned a non-JSON response",
                retryable=True,
                detail={"body": redact(raw[:500])},
            ) from exc

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise OrchestratorError(
                ErrorCategory.PROVIDER_UNAVAILABLE,
                "gateway response did not contain a completion",
                retryable=True,
                detail={"body": redact(raw[:500])},
            ) from exc
        if not isinstance(content, str):
            raise OrchestratorError(
                ErrorCategory.PROVIDER_UNAVAILABLE,
                "gateway returned a non-text completion",
                retryable=True,
            )

        # If content is empty/whitespace, try to extract from the Model reasoning field
        # (NIM reasoning models produce content only in a `reasoning` field).
        if not content.strip():
            try:
                reasoning = data["choices"][0]["message"].get("reasoning", "")
            except (KeyError, IndexError, TypeError):
                reasoning = ""
            if isinstance(reasoning, str) and reasoning.strip():
                content = reasoning.strip()

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return ModelResponse(
            text=content,
            model_alias=request.model_alias,
            provider=_provider_for_alias(request.model_alias),
            usage=usage,
            meta={"endpoint": self.endpoint, "model_reported": data.get("model")},
        )


# ---------------------------------------------------------------------------
# Mock backend (development / deterministic tests only)
# ---------------------------------------------------------------------------


class MockBackend(ModelBackend):
    """Deterministic backend for tests and offline pipeline verification.

    ``handler`` receives the :class:`ModelRequest` and returns either a JSON
    serialisable object or a raw string. It is never selected by the CLI unless
    ``ORCHESTRATOR_ENABLE_MOCK_BACKEND=1`` and the backend is explicitly set.
    """

    name = "mock"

    def __init__(self, handler: Callable[[ModelRequest], Any]) -> None:
        self.handler = handler
        self.requests: List[ModelRequest] = []

    def complete(self, request: ModelRequest, timeout: float) -> ModelResponse:
        self.requests.append(request)
        result = self.handler(request)
        text = result if isinstance(result, str) else json.dumps(result)
        return ModelResponse(
            text=text,
            model_alias=request.model_alias,
            provider="mock",
            usage={"prompt_tokens": 0, "completion_tokens": 0},
            meta={"mock": True},
        )


# ---------------------------------------------------------------------------
# Router with bounded fallback along the configured free-tier chain
# ---------------------------------------------------------------------------


class ModelRouter:
    """Resolve role/complexity to a model alias chain and invoke the backend."""

    #: Cooldown state file name inside the state dir.  Cooldowns persist
    #: across processes: every kit run is a fresh process, so an in-memory
    #: cooldown alone never survives a run boundary and each new run
    #: re-hammers a rate-limited alias.
    _COOLDOWN_FILE = "alias_cooldown.json"

    def __init__(self, backend: ModelBackend, config: Any) -> None:
        self.backend = backend
        self.config = config
        self.records: List[Dict[str, Any]] = []
        self.alias_cooldown: Dict[str, float] = {}
        self._cooldowns_loaded = False

    # ------------------------------------------------------------------
    # Per-alias cooldown (rate-limit / provider-unavailable skip)
    # ------------------------------------------------------------------

    def _cooldown_path(self) -> Optional[Path]:
        state_dir = getattr(self.config, "state_dir", None)
        return Path(state_dir) / self._COOLDOWN_FILE if state_dir else None

    def _load_cooldowns(self) -> None:
        """Load persisted cooldowns (wall-clock expiries) once per process."""
        if self._cooldowns_loaded:
            return
        self._cooldowns_loaded = True
        path = self._cooldown_path()
        if not path or not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, dict):
            return
        now = time.time()
        loaded: Dict[str, float] = {}
        for alias, until in data.items():
            try:
                deadline = float(until)
            except (TypeError, ValueError):
                continue
            if deadline > now:
                loaded[alias] = deadline
        self.alias_cooldown.update(loaded)

    def _persist_cooldowns(self) -> None:
        path = self._cooldown_path()
        if not path:
            return
        data = dict(self.alias_cooldown)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass

    def _is_alias_cooling(self, alias: str) -> bool:
        """Return True if *alias* is currently inside its cooldown window."""
        self._load_cooldowns()
        deadline = self.alias_cooldown.get(alias, 0)
        return bool(deadline and time.time() < deadline)

    def _mark_alias_cooling(self, alias: str, window_seconds: int) -> None:
        """Mark *alias* as cooling for *window_seconds*, persisted for other runs."""
        self._load_cooldowns()
        self.alias_cooldown[alias] = time.time() + float(window_seconds)
        self._persist_cooldowns()

    def _clear_alias_cooling(self, alias: str) -> None:
        """Clear the cooldown flag for *alias* (called on a successful use)."""
        self._load_cooldowns()
        if self.alias_cooldown.pop(alias, None) is not None:
            self._persist_cooldowns()

    def alias_chain(self, role: str, complexity: str) -> List[str]:
        routing = routing_module()
        if not routing.validate_role(role):
            raise ConfigurationError(f"unknown agent role '{role}'")
        chain = routing.get_model_chain(role, complexity)
        if not chain:
            raise ConfigurationError(f"no routing chain for role '{role}' at tier '{complexity}'")
        allowed = configured_aliases()
        permitted = [alias for alias in chain if alias in allowed]
        if not permitted:
            raise ConfigurationError(
                f"no configured model alias available for role '{role}' at tier '{complexity}'"
                " (policy chain is not present in litellm/config.yaml)"
            )
        return permitted

    def complete(
        self,
        *,
        role: str,
        purpose: str,
        system: str,
        prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        complexity: Optional[str] = None,
    ) -> ModelResponse:
        if complexity is None:
            complexity = infer_complexity(purpose)
        chain = self.alias_chain(role, complexity)
        last_error: Optional[OrchestratorError] = None

        for alias in chain:
            # Skip aliases that are currently cooling
            if self._is_alias_cooling(alias):
                continue
            attempts = max(0, int(self.config.max_retries)) + 1
            for attempt in range(attempts):
                request = ModelRequest(
                    role=role,
                    purpose=purpose,
                    system=system,
                    prompt=prompt,
                    model_alias=alias,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                started = time.monotonic()
                try:
                    response = self.backend.complete(request, self.config.request_timeout)
                except OrchestratorError as exc:
                    last_error = exc
                    self._record(role, purpose, alias, exc, attempt, started)
                    # If rate-limited or provider-unavailable, mark alias cooling
                    # so it is skipped on subsequent calls within the cooldown window.
                    if exc.retryable and exc.category in (
                        ErrorCategory.RATE_LIMITED,
                        ErrorCategory.PROVIDER_UNAVAILABLE,
                    ):
                        self._mark_alias_cooling(alias, self.config.orchestrator_alias_cooldown_seconds)
                        break  # skip to next alias; no further retries on this alias
                    if exc.retryable and attempt < attempts - 1:
                        if self.config.retry_backoff:
                            time.sleep(self.config.retry_backoff * (2 ** attempt))
                        continue
                    break  # next alias in the configured chain
                except Exception as exc:  # pragma: no cover - defensive
                    last_error = OrchestratorError(
                        ErrorCategory.AGENT_CRASH,
                        f"model backend raised {type(exc).__name__}: {redact(exc, 200)}",
                    )
                    self._record(role, purpose, alias, last_error, attempt, started)
                    break
                self._clear_alias_cooling(alias)
                self._record(role, purpose, alias, None, attempt, started, response)
                return response

        if last_error is not None:
            raise last_error
        raise OrchestratorError(
            ErrorCategory.PROVIDER_UNAVAILABLE,
            f"no model available for role '{role}' at tier '{complexity}'",
        )

    def _record(
        self,
        role: str,
        purpose: str,
        alias: str,
        error: Optional[OrchestratorError],
        attempt: int,
        started: float,
        response: Optional[ModelResponse] = None,
    ) -> None:
        record: Dict[str, Any] = {
            "role": role,
            "purpose": purpose,
            "model_alias": alias,
            "provider": response.provider if response else _provider_for_alias(alias),
            "attempt": attempt + 1,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "ok": error is None,
        }
        if response is not None and response.usage:
            record["usage"] = {
                key: response.usage.get(key)
                for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                if key in response.usage
            }
        if error is not None:
            record["error"] = error.category.value
            record["error_message"] = redact(error.message, 300)
        self.records.append(record)

    def alias_name_for(self, role: str, purpose: str) -> str:
        """Return the primary alias that would be used (no invocation)."""

        return self.alias_chain(role, infer_complexity(purpose))[0]


# ---------------------------------------------------------------------------
# Structured-output helpers
# ---------------------------------------------------------------------------

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_json(text: str) -> Tuple[Optional[Any], Optional[str]]:
    """Extract the first JSON value from model output.

    Handles fenced blocks, leading prose and truncated output. Returns
    ``(value, error)`` — exactly one is ``None``.
    """

    if not isinstance(text, str) or not text.strip():
        return None, "model returned an empty response"

    candidates: List[str] = []
    for match in _FENCE_RE.finditer(text):
        candidates.append(match.group(1).strip())
    candidates.append(text.strip())

    for candidate in candidates:
        try:
            return json.loads(candidate), None
        except json.JSONDecodeError:
            pass
        value = _scan_for_object(candidate)
        if value is not None:
            return value, None

    return None, "model output did not contain valid JSON"


def _scan_for_object(text: str) -> Optional[Any]:
    """Find a balanced JSON object/array inside arbitrary text."""

    start = None
    opener = closer = ""
    for index, char in enumerate(text):
        if char in "{[":
            start = index
            opener = char
            closer = "}" if char == "{" else "]"
            break
    if start is None:
        return None

    depth = 0
    in_string = False
    escape = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                snippet = text[start:index + 1]
                try:
                    return json.loads(snippet)
                except json.JSONDecodeError:
                    # Truncated or malformed; try to repair a single trailing
                    # unclosed container is not safe, so report failure.
                    return None
    return None


@dataclass
class StructuredResult:
    payload: Any
    attempts: int
    raw_responses: List[str] = field(default_factory=list)
    salvaged: Optional[List[str]] = field(default=None)


def _salvage_field(
    payload: Any,
    errors: List[str],
    salvage_set: Optional[set] = None,
) -> Optional[Tuple[Any, List[str]]]:
    """Return (payload, notes) if all errors are salvageable non-empty-string
    errors for fields in *salvage_set*, otherwise None.

    *notes* is a list of human-readable explanations of what was derived.
    """
    if salvage_set is None:
        salvage_set = {"summary"}
    # Collect only the errors that match the salvage pattern
    salvage_errors: List[str] = []
    non_salvage_errors: List[str] = []
    for err in errors:
        # Match patterns like:
        #   QA 'summary' must be a non-empty string
        #   audit 'summary' must be a non-empty string
        #   'summary' must be a non-empty string
        m = re.match(r"^(.?)'([^']+)' must be a non-empty string$", err)
        if m is None:
            # Also try the QA/audit prefixed forms
            m = re.match(r"^(QA|audit) '([^']+)' must be a non-empty string$", err)
            if m is None:
                non_salvage_errors.append(err)
                continue
        field_name = m.group(2)
        if field_name in salvage_set:
            salvage_errors.append(err)
        else:
            non_salvage_errors.append(err)
    if non_salvage_errors:
        return None
    # All errors are salvage errors – but we can only derive a summary from
    # a dict payload. If the payload is not a dict, do not salvage.
    if not isinstance(payload, dict):
        return None
    # All errors are salvage errors – we can synthesise the missing field.
    return _derive_payload_from_errors(payload, salvage_errors)


def _derive_payload_from_errors(payload: Any, salvage_errors: List[str]) -> Tuple[Any, List[str]]:
    """Derive the missing 'summary' field from the existing payload content.

    The derivation uses only what the model already returned: ``decision``,
    ``acceptance_criteria`` (criterion + evidence), and ``findings``.
    The result is labelled as derived, e.g.
        "[derived] ACCEPT: present; guidelines followed"
    and limited to 500 characters.

    If *payload* is not a dict, return it unchanged with an empty notes list
    so the caller can decide whether to salvage or not.
    """
    notes: List[str] = []
    if isinstance(payload, dict):
        decision = payload.get("decision", "")
        criteria: List[Dict[str, Any]] = payload.get("acceptance_criteria", [])
        findings: List[str] = payload.get("findings", [])

        # Gather evidence snippets from acceptance_criteria
        evidence_snippets: List[str] = []
        for item in criteria:
            ev = item.get("evidence", "")
            if ev:
                evidence_snippets.append(ev)
        # Also pull from findings
        for f in findings:
            if f:
                evidence_snippets.append(f)

        body = "; ".join(evidence_snippets)[:500]
        derived = f"[derived] {decision}: {body}" if body else f"[derived] {decision}"
        notes.append(
            f"salvaged summary from decision='{decision}' and {len(evidence_snippets)} evidence snippet(s)"
        )

        # Produce a new payload with the derived summary added
        new_payload = dict(payload)
        new_payload["summary"] = derived
        return new_payload, notes
    # Non-dict payload – cannot derive a summary; caller should not salvage.
    return payload, notes


def request_structured(
    router: ModelRouter,
    *,
    role: str,
    purpose: str,
    system: str,
    prompt: str,
    validator: Callable[[Any], List[str]],
    max_attempts: int,
    temperature: float = 0.1,
    max_tokens: int = 4096,
) -> StructuredResult:
    """Call the model and validate its JSON output with bounded correction."""

    if max_attempts < 1:
        raise ConfigurationError("max_attempts must be >= 1")

    current_prompt = prompt
    errors: List[str] = []
    raws: List[str] = []
    payload: Any = None  # assigned in loop; defined for salvage pass after loop
    final_attempt = max_attempts  # capture for salvage return

    for attempt in range(max_attempts):
        response = router.complete(
            role=role,
            purpose=purpose,
            system=system,
            prompt=current_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        raws.append(response.text)
        payload, parse_error = extract_json(response.text)
        errors = [parse_error or "invalid JSON"] if payload is None else validator(payload)

        if not errors:
            return StructuredResult(payload=payload, attempts=attempt + 1, raw_responses=raws)

        correction = (
            "\n\nYour previous response was rejected for these reasons:\n- "
            + "\n- ".join(errors[:12])
            + "\nReturn ONLY corrected JSON with no prose and no code fences."
        )
        current_prompt = prompt + correction

    # ------------------------------------------------------------------
    # Salvage pass: if the ONLY errors are "<field> must be a non-empty string"
    # for fields in the explicit SALVAGE set, synthesise the missing field
    # from the payload itself and return normally so the caller can proceed.
    # ------------------------------------------------------------------
    result = _salvage_field(payload, errors)
    if result is not None:
        payload, salvage_notes = result
        # Attach the last salvage notes to the module-level for the caller
        # to read (used in the return below).
        global _last_salvage_notes  # type: ignore[var-annotated]
        _last_salvage_notes = salvage_notes
        return StructuredResult(
            payload=payload,
            attempts=final_attempt,
            raw_responses=raws,
            salvaged=_last_salvage_notes,  # type: ignore[attr-defined]
        )

    raise ModelResponseError(
        f"model output failed validation after {max_attempts} attempt(s): "
        + "; ".join(errors[:6]),
        detail={"errors": errors, "role": role, "purpose": purpose},
    )

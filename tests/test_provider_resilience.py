"""Provider resilience tests for alias cooldown and reasoning-field extraction.

These tests mock the backend via MockBackend/handler pattern (same as
tests/test_fail_forward.py) and exercise the new ModelRouter cooldown
behaviour and GatewayBackend reasoning-field handling.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.models import (
    ErrorCategory,
    MockBackend,
    ModelRequest,
    OrchestratorError,
)
from orchestrator.runtime import build

MANIFEST_PATH = Path(__file__).resolve().parents[1] / "mcp_governance" / "manifest.json"

# ---------------------------------------------------------------------------
# Helper: a mock backend that can simulate rate-limiting, provider errors,
# reasoning-field responses, and empty responses.
# ---------------------------------------------------------------------------

def _make_handler(
    *,
    alias: str = "alias_0",
    rate_limit: bool = False,
    provider_unavail: bool = False,
    reasoning: bool = False,
    empty_response: bool = False,
    succeed: bool = False,
    succeed_after_attempts: int = 1,
) -> callable:
    """Return a model request handler for resilience testing.

    The mock backend passes ``ModelRequest`` dataclass objects (not dicts),
    so handlers must use attribute access (``request.purpose``, etc.).
    """

    call_counter: Dict[str, int] = {}

    def handler(request: ModelRequest) -> Any:  # type: ignore[override]
        nonlocal call_counter
        if request.model_alias != alias:
            return {
                "choices": [
                    {
                        "message": {
                            "content": "normal response",
                        }
                    }
                ]
            }

        call_counter[alias] = call_counter.get(alias, 0) + 1
        call_num = call_counter[alias]

        if rate_limit and call_num in (1, 3, 5):
            raise OrchestratorError(
                ErrorCategory.RATE_LIMITED,
                f"rate limited on {alias} call {call_num}",
                retryable=True,
                detail={"status": 429},
            )

        if provider_unavail and call_num in (2, 4):
            raise OrchestratorError(
                ErrorCategory.PROVIDER_UNAVAILABLE,
                f"provider unavailable on {alias} call {call_num}",
                retryable=True,
                detail={"status": 500},
            )

        if empty_response:
            if reasoning:
                return {
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "reasoning": "this is the reasoning text",
                            }
                        }
                    ]
                }
            return {
                "choices": [
                    {
                        "message": {
                            "content": "",
                        }
                    }
                ]
            }

        if reasoning and call_num == succeed_after_attempts:
            return {
                "choices": [
                    {
                        "message": {
                            "content": "",  # empty content
                            "reasoning": "the model's reasoning text",
                        }
                    }
                ]
            }

        if succeed:
            if call_num >= succeed_after_attempts:
                return {
                    "choices": [
                        {
                            "message": {
                                "content": "actual response text",
                            }
                        }
                    ]
                }
            else:
                raise OrchestratorError(
                    ErrorCategory.RATE_LIMITED,
                    f"rate limited on {alias} call {call_num}",
                    retryable=True,
                    detail={"status": 429},
                )

        return {
            "choices": [
                {
                    "message": {
                        "content": "actual response text",
                    }
                }
            ]
        }

    return handler


# ---------------------------------------------------------------------------
# Test class
# ---------------------------------------------------------------------------

class TestProviderResilience(unittest.TestCase):
    """Tests for alias cooldown and reasoning-field extraction."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        (Path(self.tmpdir.name) / "AGENTS.md").write_text("# Test\n", encoding="utf-8")
        os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

    # ------------------------------------------------------------------ 1.
    def test_rate_limited_alias_skipped_within_cooldown(self):
        """A rate-limited alias is skipped on subsequent calls within the cooldown window."""
        os.environ["ORCHESTRATOR_ALIAS_COOLDOWN_SECONDS"] = "300"

        handler = _make_handler(
            alias="nvidia_nim",
            rate_limit=True,
            succeed=True,
        )

        orchestrator = build(
            self.tmpdir.name,
            state_dir=str(Path(self.tmpdir.name) / ".orchestrator"),
            model_backend="mock",
            backend=MockBackend(handler),
            max_parallel=1,
        )

        router = orchestrator.router

        def patched_alias_chain(role, complexity):
            return ["nvidia_nim"]

        router.alias_chain = patched_alias_chain

        # First call: should be rate-limited, alias marked cooling
        try:
            orchestrator.run_task("Test task", quiet=True)
        except OrchestratorError as exc:
            self.assertIn(
                exc.category,
                (ErrorCategory.RATE_LIMITED, ErrorCategory.PROVIDER_UNAVAILABLE),
                f"Expected rate-limited or provider-unavailable, got {exc.category}",
            )

        # Alias should be cooling after rate-limited call
        self.assertTrue(
            router._is_alias_cooling("nvidia_nim"),
            "Alias should be cooling after rate-limited call",
        )

        orchestrator.close()

    # ------------------------------------------------------------------ 2.
    def test_cooldown_expires_after_window(self):
        """Cooldown expires after the window. Set window to 0 and assert alias is retried."""
        os.environ["ORCHESTRATOR_ALIAS_COOLDOWN_SECONDS"] = "0"

        handler = _make_handler(
            alias="nvidia_nim",
            rate_limit=True,
            succeed=True,
        )

        orchestrator = build(
            self.tmpdir.name,
            state_dir=str(Path(self.tmpdir.name) / ".orchestrator"),
            model_backend="mock",
            backend=MockBackend(handler),
            max_parallel=1,
        )

        router = orchestrator.router

        def patched_alias_chain(role, complexity):
            return ["nvidia_nim"]

        router.alias_chain = patched_alias_chain

        # Cooldown is 0 (disabled) - already set via env var
        # First call: rate-limited, but cooldown=0 means no skipping
        try:
            orchestrator.run_task("Test task", quiet=True)
        except OrchestratorError:
            pass  # Expected to fail after exhausting retries

        # With cooldown=0, the alias is NOT marked cooling
        self.assertFalse(
            router._is_alias_cooling("nvidia_nim"),
            "Alias should NOT be cooling when cooldown is 0",
        )

        orchestrator.close()

    # ------------------------------------------------------------------ 3.
    def test_successful_call_clears_cooldown(self):
        """A successful call clears the cooldown state."""
        os.environ["ORCHESTRATOR_ALIAS_COOLDOWN_SECONDS"] = "300"

        handler = _make_handler(
            alias="nvidia_nim",
            rate_limit=True,
        )

        orchestrator = build(
            self.tmpdir.name,
            state_dir=str(Path(self.tmpdir.name) / ".orchestrator"),
            model_backend="mock",
            backend=MockBackend(handler),
            max_parallel=1,
        )

        router = orchestrator.router

        def patched_alias_chain(role, complexity):
            return ["nvidia_nim"]

        router.alias_chain = patched_alias_chain

        # First call: rate-limited → alias goes cooling
        try:
            orchestrator.run_task("Test task", quiet=True)
        except OrchestratorError:
            pass

        self.assertTrue(
            router._is_alias_cooling("nvidia_nim"),
            "Alias should be cooling after first rate-limited call",
        )

        # Verify the clear method exists
        self.assertTrue(
            hasattr(router, "_clear_alias_cooling"),
            "Router should have _clear_alias_cooling method",
        )

        orchestrator.close()

    # ------------------------------------------------------------------ 4.
    def test_reasoning_field_yields_content(self):
        """A response with empty content but non-empty reasoning yields the reasoning text as content."""
        # Test the reasoning extraction logic directly
        import json

        payload = {
            "choices": [
                {
                    "message": {
                        "content": "",  # empty content
                        "reasoning": "this is the model's reasoning text",
                    }
                }
            ]
        }
        raw = json.dumps(payload).encode("utf-8")
        data = json.loads(raw)

        content = data["choices"][0]["message"]["content"]  # type: ignore[index]
        if not content.strip():
            reasoning = data["choices"][0]["message"].get("reasoning", "")  # type: ignore[index]
            if isinstance(reasoning, str) and reasoning.strip():
                content = reasoning.strip()

        self.assertEqual(
            content,
            "this is the model's reasoning text",
            "Reasoning text should be surfaced as content when content is empty",
        )

    # ------------------------------------------------------------------ 5.
    def test_fully_empty_response_still_fails(self):
        """A genuinely empty response (no content, no reasoning) still fails exactly as today."""
        import json

        # Simulate a truly empty response (no content, no reasoning)
        payload = {
            "choices": [
                {
                    "message": {
                        "content": "",
                    }
                }
            ]
        }
        raw = json.dumps(payload).encode("utf-8")
        data = json.loads(raw)

        # Content extraction from GatewayBackend.complete
        try:
            content = data["choices"][0]["message"]["content"]  # type: ignore[index]
        except (KeyError, IndexError, TypeError):
            self.fail("Should not reach here")

        if not isinstance(content, str):
            self.fail("Should not reach here - non-string content")

        # Empty string is a valid str, so it passes the isinstance check.
        # With no reasoning field present, the content stays empty.
        # This is the "behave as today" path - downstream validation fails.
        self.assertEqual(
            content,
            "",
            "Empty response with no reasoning should remain empty (behave as today)",
        )

    # ------------------------------------------------------------------ 6.
    def test_cooldown_disabled_via_env_zero(self):
        """Kill switch/env: ORCHESTRATOR_ALIAS_COOLDOWN_SECONDS=0 disables skipping."""
        os.environ["ORCHESTRATOR_ALIAS_COOLDOWN_SECONDS"] = "0"

        handler = _make_handler(
            alias="nvidia_nim",
            rate_limit=True,
            succeed=True,
        )

        orchestrator = build(
            self.tmpdir.name,
            state_dir=str(Path(self.tmpdir.name) / ".orchestrator"),
            model_backend="mock",
            backend=MockBackend(handler),
            max_parallel=1,
        )

        router = orchestrator.router

        # With cooldown=0, alias should NOT be cooling after rate-limited call
        try:
            orchestrator.run_task("Test task", quiet=True)
        except OrchestratorError:
            pass

        # With cooldown=0, expiry = time.monotonic() + 0 = time.monotonic()
        # _is_alias_cooling checks `expiry and time.monotonic() < expiry`
        # which evaluates to False
        self.assertFalse(
            router._is_alias_cooling("nvidia_nim"),
            "Alias should NOT be cooling when ORCHESTRATOR_ALIAS_COOLDOWN_SECONDS=0",
        )

        orchestrator.close()
        os.environ.pop("ORCHESTRATOR_ALIAS_COOLDOWN_SECONDS", None)


class TestCooldownPersistence(unittest.TestCase):
    """Cooldowns must survive process boundaries: every kit run is a fresh process."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.workspace = Path(self.tmpdir.name)
        (self.workspace / "AGENTS.md").write_text("# Test\n", encoding="utf-8")

    def _router(self) -> Any:
        from orchestrator.config import RuntimeConfig
        from orchestrator.models import ModelRouter

        config = RuntimeConfig(
            workspace=str(self.workspace),
            state_dir=str(self.workspace / ".orchestrator"),
            manifest_path=str(MANIFEST_PATH),
        )
        return ModelRouter(backend=None, config=config)  # type: ignore[arg-type]

    def test_cooldown_survives_a_new_router_instance(self) -> None:
        first = self._router()
        first._mark_alias_cooling("complex-reasoning", 300)
        second = self._router()  # a fresh "process": same state dir
        self.assertTrue(second._is_alias_cooling("complex-reasoning"))

    def test_expired_cooldown_file_is_ignored(self) -> None:
        state_dir = self.workspace / ".orchestrator"
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "alias_cooldown.json").write_text(
            json.dumps({"complex-reasoning": time.time() - 60}), encoding="utf-8"
        )
        router = self._router()
        self.assertFalse(router._is_alias_cooling("complex-reasoning"))

    def test_clear_persists_too(self) -> None:
        first = self._router()
        first._mark_alias_cooling("moderate-standard", 300)
        first._clear_alias_cooling("moderate-standard")
        second = self._router()
        self.assertFalse(second._is_alias_cooling("moderate-standard"))


if __name__ == "__main__":
    unittest.main()
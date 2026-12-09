#!/usr/bin/env python3
"""Shared model-routing layer for all eight agent roles.

Provides role-appropriate model selection based on task complexity,
with free-tier-only fallback chains and safe failure behavior.
"""

import contextlib
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

# Add parent directory to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def litellm_completion(**params: Any) -> Any:
    """Call the LiteLLM SDK lazily.

    The routing helper is importable without LiteLLM installed (for config
    inspection), and only requires the SDK when a caller actually asks for a
    completion. This avoids both a hard import-time dependency and the previous
    NameError in the fallback path.
    """

    try:
        from litellm import completion
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise RuntimeError(
            "litellm is not installed; install requirements.txt before making model calls"
        ) from exc
    return completion(**params)


def litellm_embedding(**params: Any) -> Any:
    """Call the LiteLLM embedding SDK lazily.

    Sibling to :func:`litellm_completion`; provides the same safe-import
    guarantee so the embedding gateway can be inspected without the SDK installed
    and only requires it at call time.
    """

    try:
        from litellm import embedding
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise RuntimeError(
            "litellm is not installed; install requirements.txt before making embedding calls"
        ) from exc
    return embedding(**params)


# Model alias constants
SIMPLE_FAST = "simple-fast"
SIMPLE_FAST_FALLBACK = "simple-fast-fallback"
MODERATE_STANDARD = "moderate-standard"
MODERATE_STANDARD_FALLBACK = "moderate-standard-fallback"
COMPLEX_REASONING = "complex-reasoning"
COMPLEX_REASONING_FALLBACK = "complex-reasoning-fallback"
CRITICAL_REVIEW = "critical-review"
CRITICAL_REVIEW_FALLBACK = "critical-review-fallback"

# Role-to-complexity routing map
ROUTING_TABLE = {
    "frontend_engineer": {
        "simple": [SIMPLE_FAST, SIMPLE_FAST_FALLBACK],
        "moderate": [MODERATE_STANDARD, MODERATE_STANDARD_FALLBACK],
        "complex": [COMPLEX_REASONING, COMPLEX_REASONING_FALLBACK],
        "critical": [CRITICAL_REVIEW, CRITICAL_REVIEW_FALLBACK],
    },
    "backend_engineer": {
        "simple": [SIMPLE_FAST, SIMPLE_FAST_FALLBACK],
        "moderate": [MODERATE_STANDARD, MODERATE_STANDARD_FALLBACK],
        "complex": [COMPLEX_REASONING, COMPLEX_REASONING_FALLBACK],
        "critical": [CRITICAL_REVIEW, CRITICAL_REVIEW_FALLBACK],
    },
    "task_planner": {
        "simple": [SIMPLE_FAST, SIMPLE_FAST_FALLBACK],
        "moderate": [MODERATE_STANDARD, MODERATE_STANDARD_FALLBACK],
        "complex": [COMPLEX_REASONING, COMPLEX_REASONING_FALLBACK],
        "critical": [CRITICAL_REVIEW, CRITICAL_REVIEW_FALLBACK],
    },
    "code_auditor": {
        "simple": [SIMPLE_FAST, SIMPLE_FAST_FALLBACK],
        "moderate": [MODERATE_STANDARD, MODERATE_STANDARD_FALLBACK],
        "complex": [COMPLEX_REASONING, COMPLEX_REASONING_FALLBACK],
        "critical": [CRITICAL_REVIEW, CRITICAL_REVIEW_FALLBACK],
    },
    "qa_engineer": {
        "simple": [SIMPLE_FAST, SIMPLE_FAST_FALLBACK],
        "moderate": [MODERATE_STANDARD, MODERATE_STANDARD_FALLBACK],
        "complex": [COMPLEX_REASONING, COMPLEX_REASONING_FALLBACK],
        "critical": [CRITICAL_REVIEW, CRITICAL_REVIEW_FALLBACK],
    },
    "product_manager": {
        "simple": [SIMPLE_FAST, SIMPLE_FAST_FALLBACK],
        "moderate": [MODERATE_STANDARD, MODERATE_STANDARD_FALLBACK],
        "complex": [COMPLEX_REASONING, COMPLEX_REASONING_FALLBACK],
        "critical": [CRITICAL_REVIEW, CRITICAL_REVIEW_FALLBACK],
    },
    "system_architect": {
        "simple": [SIMPLE_FAST, SIMPLE_FAST_FALLBACK],
        "moderate": [MODERATE_STANDARD, MODERATE_STANDARD_FALLBACK],
        "complex": [COMPLEX_REASONING, COMPLEX_REASONING_FALLBACK],
        "critical": [CRITICAL_REVIEW, CRITICAL_REVIEW_FALLBACK],
    },
    "orchestrator": {
        "simple": [SIMPLE_FAST, SIMPLE_FAST_FALLBACK],
        "moderate": [MODERATE_STANDARD, MODERATE_STANDARD_FALLBACK],
        "complex": [COMPLEX_REASONING, COMPLEX_REASONING_FALLBACK],
        "critical": [CRITICAL_REVIEW, CRITICAL_REVIEW_FALLBACK],
    },
}


# Provider mapping per alias. Primary aliases use the NVIDIA NIM free tier,
# whose hosted reasoning models are far more reliable at the structured JSON
# handoff contract. Every alias falls back to the local Ollama server, which has
# no quota and so still answers when the hosted tier is rate limited.
PROVIDER_MAP = {
    SIMPLE_FAST: "nvidia_nim",
    SIMPLE_FAST_FALLBACK: "ollama",
    MODERATE_STANDARD: "nvidia_nim",
    MODERATE_STANDARD_FALLBACK: "ollama",
    COMPLEX_REASONING: "nvidia_nim",
    COMPLEX_REASONING_FALLBACK: "ollama",
    CRITICAL_REVIEW: "nvidia_nim",
    CRITICAL_REVIEW_FALLBACK: "ollama",
}


# Exact upstream model behind each alias. Kept in lockstep with
# litellm/config.yaml; litellm/validate_gateway.py fails when they drift.
# Independence is checked on these values, not on the alias names: two aliases
# that point at the same model are the same reviewer.
MODEL_ID_MAP = {
    SIMPLE_FAST: "nvidia_nim/minimaxai/minimax-m3.1-flash",
    SIMPLE_FAST_FALLBACK: "ollama/qwen2.5-coder:7b",
    MODERATE_STANDARD: "nvidia_nim/nvidia/nemotron-3.5-lightning-30b-a3b",
    MODERATE_STANDARD_FALLBACK: "ollama/qwen2.5-coder:7b",
    COMPLEX_REASONING: "nvidia_nim/mistralai/mistral-large-4-1t-a52b",
    COMPLEX_REASONING_FALLBACK: "ollama/qwen2.5-coder:7b",
    CRITICAL_REVIEW: "nvidia_nim/nvidia/nemotron-3-ultra-550b-a55b",
    CRITICAL_REVIEW_FALLBACK: "ollama/qwen2.5-coder:7b",
}

# Who must not share a model with whom (see routing_policy.yaml
# review_independence). Independent review is a correctness gate, not a
# performance preference.
REVIEWER_ROLES = {"code_auditor"}
IMPLEMENTER_ROLES = {"frontend_engineer", "backend_engineer"}


# Environment variable map. The local Ollama provider needs no credentials.
ENV_VAR_MAP = {
    "nvidia_nim": "NVIDIA_API_KEY",
    "groq": "GROQ_API_KEY",
    "ollama": None,
}


# Valid roles set
VALID_ROLES = {
    "frontend_engineer",
    "backend_engineer",
    "task_planner",
    "code_auditor",
    "qa_engineer",
    "product_manager",
    "system_architect",
    "orchestrator",
}


def validate_role(role: str) -> bool:
    """Check if the given role is valid."""
    return role in VALID_ROLES


def get_model_chain(role: str, complexity: str) -> Optional[List[str]]:
    """Get the model alias chain for a given role and complexity tier."""
    if role not in VALID_ROLES:
        return None
    if complexity not in ["simple", "moderate", "complex", "critical"]:
        return None
    return ROUTING_TABLE.get(role, {}).get(complexity)


def get_provider(alias: str) -> Optional[str]:
    """Get the provider name for a given model alias."""
    return PROVIDER_MAP.get(alias)


def get_env_var(provider: str) -> Optional[str]:
    """Get the environment variable name for a given provider."""
    return ENV_VAR_MAP.get(provider)


def validate_complexity(complexity: str) -> bool:
    """Check if the complexity tier is valid."""
    return complexity in ["simple", "moderate", "complex", "critical"]


def route_model(role: str, complexity: str) -> Optional[Dict[str, Any]]:
    """Route a model request for a given agent role and complexity tier.

    Returns a dict with:
    - model_alias: primary model alias
    - provider: provider name
    - env_var: environment variable name
    - fallback_chain: list of fallback aliases in order
    """
    if role not in VALID_ROLES:
        raise ValueError(f"Unknown agent role: {role}")

    if complexity not in ["simple", "moderate", "complex", "critical"]:
        raise ValueError(f"Unknown complexity tier: {complexity}")

    chain = get_model_chain(role, complexity)
    if chain is None:
        return None

    primary_alias = chain[0]
    provider = get_provider(primary_alias)
    env_var = get_env_var(provider)

    return {
        "model_alias": primary_alias,
        "provider": provider,
        "env_var": env_var,
        "fallback_chain": chain[1:],  # remaining aliases after primary
    }


def review_independence(
    implementer_role: str,
    reviewer_role: str,
    complexity: str,
    reviewer_complexity: Optional[str] = None,
) -> Dict[str, Any]:
    """Check that a reviewer is not the model that did the work.

    ``reviewer_complexity`` lets a review run at a different tier than the
    implementation (in practice review runs at ``critical``); it defaults to
    ``complexity``.

    Returns:
    - ok: False when the reviewer and implementer resolve to the same model.
    - same_model: True when the upstream model ids match.
    - same_provider: True when only the provider matches (free-tier limit).
    - degraded: True when independence rests on the model alone, so the
      reviewing step needs a recorded human sign-off.
    - reason: human-readable explanation for logs and handoff records.
    """
    result: Dict[str, Any] = {
        "ok": False,
        "reviewer_alias": None,
        "implementer_alias": None,
        "reviewer_model": None,
        "implementer_model": None,
        "same_model": False,
        "same_provider": False,
        "degraded": False,
        "reason": "",
    }

    if not validate_role(implementer_role) or not validate_role(reviewer_role):
        result["reason"] = "unknown_role"
        return result
    if not validate_complexity(complexity):
        result["reason"] = "unknown_complexity"
        return result
    if reviewer_complexity is not None and not validate_complexity(reviewer_complexity):
        result["reason"] = "unknown_reviewer_complexity"
        return result

    implementer_chain = get_model_chain(implementer_role, complexity) or []
    reviewer_chain = get_model_chain(reviewer_role, reviewer_complexity or complexity) or []
    if not implementer_chain or not reviewer_chain:
        result["reason"] = "no_routing_chain"
        return result

    implementer_alias = implementer_chain[0]
    reviewer_alias = reviewer_chain[0]
    implementer_model = MODEL_ID_MAP.get(implementer_alias)
    reviewer_model = MODEL_ID_MAP.get(reviewer_alias)

    result.update(
        {
            "reviewer_alias": reviewer_alias,
            "implementer_alias": implementer_alias,
            "reviewer_model": reviewer_model,
            "implementer_model": implementer_model,
        }
    )

    if implementer_model is None or reviewer_model is None:
        result["reason"] = "alias_missing_from_model_id_map"
        return result

    if reviewer_alias == implementer_alias or reviewer_model == implementer_model:
        result["same_model"] = True
        result["reason"] = (
            f"reviewer {reviewer_alias} resolves to the implementer's model "
            f"({reviewer_model}); independent review requires a different model"
        )
        return result

    same_provider = get_provider(reviewer_alias) == get_provider(implementer_alias)
    result["ok"] = True
    result["same_provider"] = same_provider
    result["degraded"] = same_provider
    if same_provider:
        result["reason"] = (
            f"reviewer {reviewer_alias} uses a different model on the same provider "
            f"({get_provider(reviewer_alias)}); record human sign-off for provider "
            "independence (free tier has one hosted provider)"
        )
    else:
        result["reason"] = (
            f"reviewer {reviewer_alias} and implementer {implementer_alias} differ "
            "in provider and model"
        )
    return result


def resolve_model_with_fallback(
    role: str,
    complexity: str,
    timeout: int = 60,
    max_retries: int = 3,
) -> Tuple[Optional[dict], Optional[str]]:
    """Attempt to resolve a model, with fallback chain exhaustion.

    Returns (response, error_message). On success, error_message is None.
    On failure (all models exhausted), returns (None, error_string).
    Never routes to a paid model -- fails safely instead.
    """
    if role not in VALID_ROLES:
        return None, f"Invalid agent role: {role}"

    if complexity not in ["simple", "moderate", "complex", "critical"]:
        return None, f"Invalid complexity tier: {complexity}"

    chain = get_model_chain(role, complexity)
    if chain is None:
        return None, f"No routing chain configured for {role}/{complexity}"

    # Try each alias in the chain in order
    for attempt, alias in enumerate(chain):
        provider = get_provider(alias)
        env_var = get_env_var(provider)

        # Check if the required environment variable is set
        env_value = os.environ.get(env_var)
        if not env_value:
            # If this is the last alias in the chain, fail safely
            if attempt == len(chain) - 1:
                return None, f"No API key available for {provider} (env var: {env_var}) and no fallbacks remaining"
            # Otherwise, try next alias
            continue

        try:
            # Attempt completion with timeout
            params = {
                "model": alias,
                "messages": [{"role": "user", "content": f"Task for {role} at {complexity} tier"}],
                "temperature": 0.2,
                "max_tokens": 8192,
            }

            # Add timeout if litellm supports it
            with contextlib.suppress(Exception):
                params["timeout"] = timeout

            response = litellm_completion(**params)
            return response, None

        except Exception as e:
            error_msg = str(e)
            # If this is the last alias in the chain, fail safely
            if attempt == len(chain) - 1:
                # Don't fall back to paid model - fail safely
                return None, f"All models exhausted for {role}/{complexity}. Last error: {error_msg}"
            # Otherwise, try next alias
            continue

    # Should not reach here, but fail safely
    return None, f"Model routing failed unexpectedly for {role}/{complexity}"


def route_for_task(
    agent_role: str,
    task_description: str,
    timeout: int = 60,
    max_retries: int = 3,
) -> Tuple[Optional[dict], Optional[str]]:
    """Determine the appropriate model for a task based on role and description.

    Analyzes the task description to infer complexity, then routes the
    appropriate model through the shared routing layer.
    """
    if agent_role not in VALID_ROLES:
        return None, f"Invalid agent role: {agent_role}"

    # Infer complexity from task description keywords
    task_lower = task_description.lower()
    complexity = "simple"  # default

    critical_kw = ["review", "audit", "security", "authorize", "approve", "final", "criteria"]
    complex_kw = ["implement", "architecture", "design", "complex", "multi-file", "security-sensitive"]
    moderate_kw = ["component", "API change", "bug investigation", "refactor", "module"]

    if any(kw in task_lower for kw in critical_kw):
        complexity = "critical"
    elif any(kw in task_lower for kw in complex_kw):
        complexity = "complex"
    elif any(kw in task_lower for kw in moderate_kw):
        complexity = "moderate"
    # else default to "simple"

    return resolve_model_with_fallback(agent_role, complexity, timeout, max_retries)


# Convenience functions per complexity tier
def simple_model(role: str) -> Optional[Dict[str, Any]]:
    """Get the simple model for a given role."""
    return route_model(role, "simple")


def moderate_model(role: str) -> Optional[Dict[str, Any]]:
    """Get the moderate model for a given role."""
    return route_model(role, "moderate")


def complex_model(role: str) -> Optional[Dict[str, Any]]:
    """Get the complex model for a given role."""
    return route_model(role, "complex")


def critical_model(role: str) -> Optional[Dict[str, Any]]:
    """Get the critical model for a given role."""
    return route_model(role, "critical")


if __name__ == "__main__":
    # Simple demo
    print("Model routing demo for all 8 agent roles:")
    print("-" * 60)
    for role in sorted(VALID_ROLES):
        simple = route_model(role, "simple")
        complex_ = route_model(role, "complex")
        critical = route_model(role, "critical")
        s = simple["model_alias"] if simple else "N/A"
        c = complex_["model_alias"] if complex_ else "N/A"
        cl = critical["model_alias"] if critical else "N/A"
        print(f"  {role:20s}: simple={s:20s} complex={c:20s} critical={cl}")
    print("-" * 60)
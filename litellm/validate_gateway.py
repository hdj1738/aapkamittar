#!/usr/bin/env python3
"""LiteLLM Gateway Configuration Validation Script."""

import os
import sys

import yaml

errors = []

yaml_files = [
    "litellm/config.yaml",
    "litellm/model_registry.yaml",
    "litellm/provider_capabilities.yaml",
    "litellm/routing_policy.yaml",
]

loaded = {}
for f in yaml_files:
    try:
        with open(f) as fh:
            loaded[f] = yaml.safe_load(fh)
        print(f"[PASS] {f}: valid YAML")
    except Exception as e:
        errors.append(f"{f}: invalid YAML — {e}")
        print(f"[FAIL] {f}: invalid YAML — {e}")

if errors:
    print(f"\n{len(errors)} YAML parsing errors. Stopping.")
    sys.exit(1)

config = loaded["litellm/config.yaml"]
registry = loaded["litellm/model_registry.yaml"]
routing = loaded["litellm/routing_policy.yaml"]
print()
# ---------------------------------------------------------------------------
# 2. Model aliases in config.yaml match model_registry.yaml
# ---------------------------------------------------------------------------
config_model_names = {m["model_name"] for m in config.get("model_list", [])}
registry_aliases = {m["alias"] for m in registry.get("models", [])}

missing_from_registry = config_model_names - registry_aliases
if missing_from_registry:
    errors.append(f"Models in config but not in registry: {missing_from_registry}")
    print(f"[FAIL] Models in config but not in registry: {missing_from_registry}")
else:
    print("[PASS] All config model aliases exist in model_registry.yaml")

not_in_config = registry_aliases - config_model_names
print(f"[INFO] Registry models not in config: {not_in_config}")
print()
# ---------------------------------------------------------------------------
# 3. No paid models are configured
# ---------------------------------------------------------------------------
paid_indicators = ["gpt-4", "claude", "text-davinci", "o1-", "text-embedding"]
paid_found = False
for m in config.get("model_list", []):
    model_id = m.get("litellm_params", {}).get("model", "")
    for paid in paid_indicators:
        if paid.lower() in model_id.lower():
            errors.append(f"Potential paid model: {m['model_name']} -> {model_id}")
            print(f"[FAIL] Potential paid model: {m['model_name']} -> {model_id}")
            paid_found = True

if not paid_found:
    print("[PASS] No paid model indicators found in model_list")
print()
# ---------------------------------------------------------------------------
# 4. Cerebras is excluded from model_list
# ---------------------------------------------------------------------------
cerebras_in_config = any(
    "cerebras" in m.get("litellm_params", {}).get("model", "").lower()
    for m in config.get("model_list", [])
)
if cerebras_in_config:
    errors.append("Cerebras model found in config.yaml — should be excluded")
    print("[FAIL] Cerebras model found in config.yaml")
else:
    print("[PASS] Cerebras excluded from config.yaml model_list")
print()
# ---------------------------------------------------------------------------
# 5. Budgets are all $0.00
# ---------------------------------------------------------------------------
budgets = config.get("budgets", [])
all_zero = all(b.get("max_budget", 999) == 0.00 for b in budgets)
if all_zero and budgets:
    print(f"[PASS] All budgets are $0.00 ({len(budgets)} budget entries)")
else:
    errors.append(f"Not all budgets are $0.00: {budgets}")
    print("[FAIL] Not all budgets are $0.00")
print()

# ---------------------------------------------------------------------------
# 6. All API keys use environment variable references
# ---------------------------------------------------------------------------
# LiteLLM resolves `os.environ/NAME` at request time. The `${NAME}` form is
# NOT substituted by the YAML loader and reaches the provider verbatim, which
# makes every call fail with an authentication error.
hardcoded_keys = []
for m in config.get("model_list", []):
    api_key = m.get("litellm_params", {}).get("api_key", "")
    if not api_key:
        continue
    if not api_key.startswith("os.environ/"):
        hardcoded_keys.append((m["model_name"], api_key))

if hardcoded_keys:
    errors.append(
        f"API keys must use the 'os.environ/NAME' form: {hardcoded_keys}"
    )
    print(f"[FAIL] API keys not using os.environ/ references: {hardcoded_keys}")
else:
    print("[PASS] All API keys use environment variable references")
print()

# ---------------------------------------------------------------------------
# 7. OpenCode is not listed as a model provider
# ---------------------------------------------------------------------------
opencode_in_config = any(
    "opencode" in m.get("litellm_params", {}).get("model", "").lower()
    for m in config.get("model_list", [])
)
if opencode_in_config:
    errors.append("OpenCode found as model provider — should NOT be an inference provider")
    print("[FAIL] OpenCode listed as model provider")
else:
    print("[PASS] OpenCode not listed as model provider (execution platform only)")
print()

# ---------------------------------------------------------------------------
# 8. Environment variables documented
# ---------------------------------------------------------------------------
# The config deliberately has no `environment_variables:` block: LiteLLM treats
# a null-valued entry there as an override that replaces the real value already
# present in the process environment. Provider keys are therefore documented in
# `litellm/.env.example` instead.
if "environment_variables" in config:
    errors.append(
        "config.yaml declares environment_variables: — LiteLLM would override "
        "the process environment and blank out provider keys"
    )
    print("[FAIL] environment_variables block present in config.yaml (overrides env)")
else:
    print("[PASS] No environment_variables override block in config.yaml")

# Only NVIDIA NIM is used in the current free-tier configuration.
expected_vars = {"NVIDIA_API_KEY"}
env_example_path = "litellm/.env.example"
try:
    with open(env_example_path, encoding="utf-8") as handle:
        env_example_text = handle.read()
except OSError:
    env_example_text = ""

undocumented = {v for v in expected_vars if v not in env_example_text}
if undocumented:
    errors.append(f"Missing environment variables: {undocumented}")
    print(f"[FAIL] Missing env vars: {undocumented}")
else:
    print("[PASS] All expected environment variables documented")

env_example_exists = os.path.exists(env_example_path)
print(f"[INFO] .env.example exists: {env_example_exists}")
print()

# ---------------------------------------------------------------------------
# 9. Provider names consistent between registry and config
# ---------------------------------------------------------------------------
registry_providers = {m["alias"]: m["provider"] for m in registry.get("models", [])}
provider_mismatch = False
for alias, provider in registry_providers.items():
    if alias in config_model_names:
        config_model = next(m for m in config.get("model_list", []) if m["model_name"] == alias)
        config_provider = config_model.get("model_info", {}).get("provider", "")
        if provider != config_provider:
            errors.append(f"Provider mismatch for {alias}: registry={provider}, config={config_provider}")
            provider_mismatch = True
            print(f"[FAIL] Provider mismatch for {alias}")

if not provider_mismatch:
    print("[PASS] Provider names consistent between registry and config")
print()

# ---------------------------------------------------------------------------
# 10. Router fallback chains reference valid models
# ---------------------------------------------------------------------------
router_fallbacks = config.get("router", {}).get("fallbacks", [])
for fb in router_fallbacks:
    primary = fb["model_name"]
    fallbacks = fb.get("fallbacks", [])
    for fb_model in fallbacks:
        if fb_model not in config_model_names:
            errors.append(f"Fallback model '{fb_model}' not found in config model_list")
            print(f"[FAIL] Fallback model '{fb_model}' not in config model_list")

if not any("Fallback model" in e for e in errors):
    print("[PASS] All router fallback models exist in config model_list")
print()

# ---------------------------------------------------------------------------
# 11. Reviewer independence: policy is declared and model ids match config
# ---------------------------------------------------------------------------
review_policy = routing.get("review_independence") or {}
policy_ok = (
    review_policy.get("enforced") is True
    and bool(review_policy.get("reviewer_roles"))
    and bool(review_policy.get("implementer_roles"))
)
if not policy_ok:
    errors.append(
        "routing_policy.yaml is missing an enforced review_independence block "
        "with reviewer_roles and implementer_roles"
    )
    print("[FAIL] review_independence policy missing or not enforced")
else:
    print("[PASS] review_independence policy declared and enforced")

try:
    import importlib.util

    routing_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "routing.py")
    spec = importlib.util.spec_from_file_location("_gateway_routing", routing_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {routing_path}")
    review_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(review_mod)
    model_id_map = dict(getattr(review_mod, "MODEL_ID_MAP", {}))
except Exception as exc:  # pragma: no cover - defensive
    review_mod = None
    model_id_map = {}
    errors.append(f"unable to load MODEL_ID_MAP from litellm/routing.py: {exc}")
    print(f"[FAIL] unable to load MODEL_ID_MAP: {exc}")

config_by_alias = {
    m["model_name"]: m.get("litellm_params", {}).get("model", "")
    for m in config.get("model_list", [])
}

drift = []
for alias, model_id in model_id_map.items():
    configured = config_by_alias.get(alias)
    if configured is None:
        drift.append(f"{alias}: in routing.py but not in config model_list")
    elif configured != model_id:
        drift.append(f"{alias}: routing.py={model_id} config={configured}")

if drift:
    errors.append(f"MODEL_ID_MAP drift from config.yaml: {drift}")
    print(f"[FAIL] MODEL_ID_MAP drift from config.yaml: {drift}")
elif not model_id_map:
    errors.append("MODEL_ID_MAP is empty; routing.py did not load")
    print("[FAIL] MODEL_ID_MAP is empty")
else:
    print(f"[PASS] MODEL_ID_MAP matches config.yaml ({len(model_id_map)} aliases)")

if policy_ok and model_id_map and review_mod is not None:
    reviewers = list(review_policy.get("reviewer_roles") or [])
    implementers = list(review_policy.get("implementer_roles") or [])
    for reviewer in reviewers:
        for implementer in implementers:
            for tier in ("simple", "moderate", "complex"):
                check = review_mod.review_independence(
                    implementer, reviewer, tier, reviewer_complexity="critical"
                )
                if not check["ok"]:
                    print(
                        f"[WARN] {implementer}@{tier} vs {reviewer}@critical: "
                        f"{check['reason']}"
                    )
                elif check["degraded"]:
                    print(
                        f"[INFO] {implementer}@{tier} vs {reviewer}@critical: "
                        "different model, same provider — record human sign-off"
                    )
            same_tier = review_mod.review_independence(implementer, reviewer, "critical")
            if not same_tier["ok"]:
                print(
                    f"[WARN] {implementer}@critical vs {reviewer}@critical: "
                    "same model — not an independent review; implement at "
                    "complex tier or require human sign-off"
                )
print()

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
print("=" * 60)
if errors:
    print(f"VALIDATION FAILED — {len(errors)} error(s):")
    for e in errors:
        print(f"  - {e}")
    sys.exit(1)
else:
    print("ALL VALIDATION CHECKS PASSED")
    sys.exit(0)
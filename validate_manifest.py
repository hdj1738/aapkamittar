#!/usr/bin/env python3
"""Validate the MCP permission manifest against acceptance criteria."""

import json
import sys

with open("mcp_governance/manifest.json") as f:
    m = json.load(f)

errors = []

# 1. Valid JSON (already loaded successfully)
print("[PASS] Valid JSON")

# 2. All 8 agents defined
agents = m.get("agents", {})
expected_agents = [
    "orchestrator", "product_manager", "system_architect", "task_planner",
    "frontend_engineer", "backend_engineer", "qa_engineer", "code_auditor"
]
missing = [a for a in expected_agents if a not in agents]
if missing:
    errors.append(f"Missing agents: {missing}")
    print(f"[FAIL] Missing agents: {missing}")
else:
    print(f"[PASS] All 8 agents defined: {list(agents.keys())}")

# 3. Explicit allow and deny policies
for aid in expected_agents:
    ainfo = agents[aid]
    if "allowed" not in ainfo:
        errors.append(f"{aid}: missing 'allowed' section")
        print(f"[FAIL] {aid}: missing 'allowed' section")
    if "denied" not in ainfo:
        errors.append(f"{aid}: missing 'denied' section")
        print(f"[FAIL] {aid}: missing 'denied' section")
if not any("missing" in e for e in errors):
    print("[PASS] All agents have explicit allow and deny policies")

# 4. Human approval requirements
ha = m.get("human_approval", {})
if not ha.get("required_for"):
    errors.append("human_approval.required_for is empty")
    print("[FAIL] human_approval.required_for is empty")
else:
    print(f"[PASS] Human approval required for: {ha['required_for']}")

# 5. Default-deny behaviour
if m.get("default_policy") != "deny":
    errors.append("default_policy is not 'deny'")
    print("[FAIL] default_policy is not 'deny'")
else:
    print("[PASS] Default policy is 'deny'")

sec = m.get("security", {})
if not sec.get("deny_unknown_agents"):
    errors.append("deny_unknown_agents is not true")
    print("[FAIL] deny_unknown_agents is not true")
else:
    print("[PASS] Deny unknown agents: true")

if not sec.get("deny_unspecified_permissions"):
    errors.append("deny_unspecified_permissions is not true")
    print("[FAIL] deny_unspecified_permissions is not true")
else:
    print("[PASS] Deny unspecified permissions: true")

# 6. Workspace boundaries
ws = m.get("workspace", {})
if not ws.get("root"):
    errors.append("workspace.root is missing")
    print("[FAIL] workspace.root is missing")
else:
    print(f"[PASS] Workspace root: {ws['root']}")

if not ws.get("path_traversal_prevention"):
    errors.append("path_traversal_prevention is not true")
    print("[FAIL] path_traversal_prevention is not true")
else:
    print("[PASS] Path traversal prevention: true")

# 7. No unrestricted access
for aid in expected_agents:
    ainfo = agents[aid]
    allowed = ainfo.get("allowed", {})
    for cat, cat_perms in allowed.items():
        if isinstance(cat_perms, dict):
            for perm, paths in cat_perms.items():
                if perm in ("create", "modify", "write"):
                    if paths is None:
                        errors.append(
                            f"{aid}: unscoped {cat}.{perm} (use an explicit path list)"
                        )
                        print(f"[FAIL] {aid}: unscoped {cat}.{perm}")
                    elif isinstance(paths, list) and not paths:
                        errors.append(f"{aid}: empty scope for {cat}.{perm}")
                        print(f"[FAIL] {aid}: empty scope for {cat}.{perm}")
                if isinstance(paths, list):
                    for p in paths:
                        if p == "${WORKSPACE_ROOT}/**" and perm in ("create", "modify", "delete"):
                            errors.append(f"{aid}: unrestricted {cat}.{perm}")
                            print(f"[FAIL] {aid}: unrestricted {cat}.{perm}")

# 8. Documentation
required_sections = ["version", "manifest_type", "default_policy", "workspace", "permission_categories", "security", "agents", "human_approval", "reusability", "default_deny", "manifest_versioning"]
for s in required_sections:
    if s not in m:
        errors.append(f"Missing section: {s}")
        print(f"[FAIL] Missing section: {s}")
if not any("Missing section" in e for e in errors):
    print(f"[PASS] All required sections present: {required_sections}")

# Summary
print()
print("=" * 60)
if errors:
    print(f"VALIDATION FAILED — {len(errors)} error(s):")
    for e in errors:
        print(f"  - {e}")
    sys.exit(1)
else:
    print("ALL ACCEPTANCE CRITERIA PASSED")
    sys.exit(0)
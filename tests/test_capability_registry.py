"""Tests for the unified capability registry.

The registry is the first vertical slice of capability intelligence: it
discovers models, agents, skills, tools and plugins from the sources CAT
already owns, evaluates their availability, and selects one with a recorded,
permission-aware decision.

Adversarial cases matter more here than happy paths, because a registry that
quietly marks an unusable capability available, or that lets a discovery
result authorize an action, would turn a safety layer into a liability:

* a missing credential must make a model unavailable, not available-and-late;
* a denied permission must remove a candidate and appear in the decision;
* an approval-gated use must never report as authorized;
* discovery must never fabricate a capability it did not read;
* selection must leave the workspace untouched.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.capability_registry import (  # noqa: E402
    DEFAULT_PLUGIN_DIR,
    Availability,
    CapabilityKind,
    CapabilityRecord,
    CapabilityRegistry,
    PermissionRef,
    PermissionState,
    RiskLevel,
    SelectionDecision,
    discover_agents,
    discover_models,
    discover_plugins,
    discover_skills,
    discover_tools,
    load_skills_lock,
    manifest_permission,
)
from orchestrator.config import RuntimeConfig  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = REPO_ROOT / "mcp_governance" / "manifest.json"


class _FakeRouting:
    """The slice of litellm/routing.py the registry reads."""

    ROUTING_TABLE = {
        "backend_engineer": {
            "simple": ["alpha"],
            "complex": ["beta", "beta-fallback"],
        },
        "qa_engineer": {
            "simple": ["alpha"],
        },
    }
    PROVIDER_MAP = {
        "alpha": "hosted",
        "beta": "hosted",
        "beta-fallback": "local",
        "orphan-alias": "hosted",
    }
    ENV_VAR_MAP = {"hosted": "HOSTED_KEY", "local": None}


def _litellm_config() -> Dict[str, Any]:
    return {
        "model_list": [
            {
                "model_name": "alpha",
                "litellm_params": {"model": "hosted/alpha"},
                "model_info": {"provider": "hosted", "max_tokens": 8192,
                               "verification_status": "verified"},
            },
            {
                "model_name": "beta-fallback",
                "litellm_params": {"model": "local/beta"},
                "model_info": {"provider": "local", "max_tokens": 4096},
            },
        ]
    }


def _record(**overrides: Any) -> CapabilityRecord:
    values: Dict[str, Any] = dict(
        id="tool:example",
        kind=CapabilityKind.TOOL,
        name="example",
        description="an example tool",
        source="tests",
    )
    values.update(overrides)
    return CapabilityRecord(**values)


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------


class RecordSchemaTests(unittest.TestCase):
    def test_well_formed_record_validates_clean(self) -> None:
        self.assertEqual(_record().validate(), [])

    def test_empty_id_is_rejected(self) -> None:
        problems = _record(id="").validate()
        self.assertTrue(any("id" in problem for problem in problems))

    def test_id_must_carry_its_kind(self) -> None:
        problems = _record(id="agent:example").validate()
        self.assertTrue(
            any("does not match its kind" in problem for problem in problems), problems
        )

    def test_id_without_separator_is_rejected(self) -> None:
        problems = _record(id="example").validate()
        self.assertTrue(any("'kind:name'" in problem for problem in problems), problems)

    def test_unavailable_requires_a_reason(self) -> None:
        problems = _record(
            availability=Availability.UNAVAILABLE, availability_reason=""
        ).validate()
        self.assertTrue(any("without a stated reason" in p for p in problems), problems)

    def test_malformed_task_type_is_rejected(self) -> None:
        problems = _record(task_types=("ok", "  ")).validate()
        self.assertTrue(any("malformed task type" in p for p in problems), problems)

    def test_registry_rejects_duplicate_ids(self) -> None:
        registry = CapabilityRegistry([_record(), _record()])
        problems = registry.validate()
        self.assertTrue(any("duplicate capability id" in p for p in problems), problems)

    def test_as_dict_is_json_serializable(self) -> None:
        payload = _record(required_permissions=(PermissionRef("file", "read"),)).as_dict()
        text = json.dumps(payload)
        self.assertIn("file.read", text)


# ---------------------------------------------------------------------------
# Model discovery
# ---------------------------------------------------------------------------


class ModelDiscoveryTests(unittest.TestCase):
    def test_alias_with_present_credential_is_available(self) -> None:
        records = discover_models(
            _FakeRouting(), _litellm_config(), {"HOSTED_KEY": "set"}
        )
        alpha = _by_id(records, "model:alpha")
        self.assertEqual(alpha.availability, Availability.AVAILABLE)
        self.assertEqual(alpha.credentials, ("HOSTED_KEY",))
        self.assertIn("tier:simple", alpha.task_types)
        self.assertIn("qa_engineer", alpha.metadata["roles"])

    def test_missing_credential_makes_alias_unavailable_with_reason(self) -> None:
        records = discover_models(_FakeRouting(), _litellm_config(), {})
        alpha = _by_id(records, "model:alpha")
        self.assertEqual(alpha.availability, Availability.UNAVAILABLE)
        self.assertIn("HOSTED_KEY", alpha.availability_reason)

    def test_local_provider_needs_no_credential(self) -> None:
        records = discover_models(_FakeRouting(), _litellm_config(), {})
        local = _by_id(records, "model:beta-fallback")
        self.assertEqual(local.credentials, ())
        self.assertEqual(local.availability, Availability.AVAILABLE)
        self.assertTrue(local.metadata["is_fallback"])

    def test_routing_alias_absent_from_gateway_config_is_unavailable(self) -> None:
        records = discover_models(_FakeRouting(), _litellm_config(), {"HOSTED_KEY": "set"})
        beta = _by_id(records, "model:beta")
        self.assertEqual(beta.availability, Availability.UNAVAILABLE)
        self.assertIn("not configured", beta.availability_reason)

    def test_unreadable_gateway_config_disables_every_alias(self) -> None:
        records = discover_models(_FakeRouting(), None, {"HOSTED_KEY": "set"})
        self.assertTrue(records)
        for record in records:
            self.assertEqual(record.availability, Availability.UNAVAILABLE)

    def test_fallback_chain_is_recorded_with_full_ids(self) -> None:
        config = _litellm_config()
        config["model_list"].append(
            {"model_name": "beta", "litellm_params": {"model": "hosted/beta"},
             "model_info": {"provider": "hosted"}}
        )
        records = discover_models(_FakeRouting(), config, {"HOSTED_KEY": "set"})
        beta = _by_id(records, "model:beta")
        self.assertEqual(beta.metadata["fallback_chain"], ["model:beta-fallback"])

    def test_orphan_provider_map_alias_is_still_registered(self) -> None:
        records = discover_models(_FakeRouting(), _litellm_config(), {"HOSTED_KEY": "set"})
        orphan = _by_id(records, "model:orphan-alias")
        self.assertEqual(orphan.availability, Availability.UNAVAILABLE)
        self.assertIn("not configured", orphan.availability_reason)


# ---------------------------------------------------------------------------
# Agent, skill, tool and plugin discovery
# ---------------------------------------------------------------------------


class _FakeSpec:
    def __init__(self, role: str, writable: tuple, approval: bool = False) -> None:
        self.role = role
        self.duty = f"duty of {role}"
        self.writable = writable
        self.may_create = bool(writable)
        self.may_modify = bool(writable)
        self.may_test = role == "qa_engineer"
        self.may_read = True
        self.may_execute_commands = role in ("frontend_engineer", "backend_engineer")
        self.requires_approval_for_create = approval


class _FakeAgentRegistry:
    def __init__(self) -> None:
        self._specs = {
            "backend_engineer": _FakeSpec("backend_engineer", ("src/api/",)),
            "product_manager": _FakeSpec("product_manager", (), approval=True),
            "code_auditor": _FakeSpec("code_auditor", ()),
        }

    def roles(self) -> tuple:
        return tuple(self._specs)

    def spec(self, role: str) -> _FakeSpec:
        return self._specs[role]


class AgentDiscoveryTests(unittest.TestCase):
    def test_provides_matches_the_declared_capability_table(self) -> None:
        records = discover_agents(_FakeAgentRegistry())
        engineer = _by_id(records, "agent:backend_engineer")
        self.assertIn("implement_source_code", engineer.provides)
        self.assertIn("read_project_files", engineer.provides)
        self.assertEqual(engineer.risk_level, RiskLevel.MEDIUM)
        self.assertTrue(engineer.side_effects)
        self.assertEqual(engineer.metadata["writable_paths"], ["src/api/"])

    def test_read_only_role_is_low_risk_and_effect_free(self) -> None:
        records = discover_agents(_FakeAgentRegistry())
        auditor = _by_id(records, "agent:code_auditor")
        self.assertEqual(auditor.risk_level, RiskLevel.LOW)
        self.assertFalse(auditor.side_effects)
        self.assertNotIn("implement_source_code", auditor.provides)

    def test_approval_gated_role_is_limited_not_available(self) -> None:
        records = discover_agents(_FakeAgentRegistry())
        manager = _by_id(records, "agent:product_manager")
        self.assertEqual(manager.availability, Availability.LIMITED)
        self.assertIn("approval", manager.availability_reason)
        self.assertTrue(manager.requires_approval)


class SkillDiscoveryTests(unittest.TestCase):
    def test_lock_entries_are_registered_with_provenance(self) -> None:
        lock = {
            "skills": {
                "code-review": {
                    "source": "mattpocock/skills",
                    "commit": "fe3b143d813e0d9f0",
                    "sourceType": "github",
                    "skillPath": "skills/engineering/code-review/SKILL.md",
                    "computedHash": "ce86b40ad3a1648a",
                }
            }
        }
        records = discover_skills(lock)
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.id, "skill:code-review")
        self.assertIn("mattpocock/skills", record.source)
        self.assertTrue(any("ce86b40a" in line for line in record.evidence))
        self.assertEqual(record.availability, Availability.AVAILABLE)

    def test_missing_lock_registers_nothing(self) -> None:
        self.assertEqual(discover_skills(None), [])

    def test_malformed_entry_is_skipped(self) -> None:
        records = discover_skills({"skills": {"good": {"source": "s"}, "bad": "nope"}})
        self.assertEqual([r.id for r in records], ["skill:good"])

    def test_real_lockfile_loads_when_present(self) -> None:
        lock = load_skills_lock()
        if lock is None:  # the repo does not track a lockfile
            self.skipTest("skills-lock.json not present")
        records = discover_skills(lock)
        self.assertTrue(records)
        for record in records:
            self.assertEqual(record.validate(), [])


class ToolDiscoveryTests(unittest.TestCase):
    def test_governed_surface_is_registered_with_permissions(self) -> None:
        records = discover_tools(True)
        by_name = {record.name: record for record in records}
        self.assertEqual(
            set(by_name), {"read_project_files", "list_directory", "write_files", "run_tests"}
        )
        self.assertEqual(
            [ref.as_path() for ref in by_name["write_files"].required_permissions],
            ["file.create", "file.modify"],
        )
        self.assertTrue(by_name["write_files"].side_effects)
        self.assertEqual(by_name["run_tests"].risk_level, RiskLevel.HIGH)

    def test_missing_interceptor_makes_every_tool_unavailable(self) -> None:
        for record in discover_tools(False):
            self.assertEqual(record.availability, Availability.UNAVAILABLE)
            self.assertIn("interceptor", record.availability_reason)


class PluginDiscoveryTests(unittest.TestCase):
    def test_absent_directory_reports_not_configured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            records, note = discover_plugins(Path(tmp) / "does-not-exist")
        self.assertEqual(records, [])
        self.assertEqual(note, "no plugin directory configured")

    def test_valid_descriptor_is_registered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp) / "plugins" / "demo"
            plugin.mkdir(parents=True)
            (plugin / "capability.json").write_text(
                json.dumps(
                    {
                        "name": "demo",
                        "description": "a demo plugin",
                        "task_types": ["demo_task"],
                        "provides": ["demo_capability"],
                        "required_permissions": ["file.read"],
                        "risk_level": "medium",
                        "side_effects": True,
                    }
                ),
                encoding="utf-8",
            )
            records, note = discover_plugins(Path(tmp) / "plugins")
        self.assertEqual([r.id for r in records], ["plugin:demo"])
        self.assertEqual(records[0].task_types, ("demo_task",))
        self.assertIn("plugin directory", note)

    def test_malformed_descriptor_is_dropped_with_a_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp) / "plugins" / "broken"
            plugin.mkdir(parents=True)
            (plugin / "capability.json").write_text("{not json", encoding="utf-8")
            nameless = Path(tmp) / "plugins" / "nameless"
            nameless.mkdir()
            (nameless / "capability.json").write_text(
                json.dumps({"description": "no name"}), encoding="utf-8"
            )
            records, note = discover_plugins(Path(tmp) / "plugins")
        self.assertEqual(records, [])
        self.assertIn("broken", note)
        self.assertIn("nameless", note)


# ---------------------------------------------------------------------------
# Permission checks
# ---------------------------------------------------------------------------


class PermissionTests(unittest.TestCase):
    MANIFEST = {
        "agents": {
            "writer": {
                "allowed": {"file": {"create": ["x"], "write": ["x"]}},
                "denied": {"file": {"delete": None}},
                "requires_approval": {"testing": {"execute": None}},
            },
            "reader": {"allowed": {"file": {"read": None}}},
        }
    }

    def test_allowed_permission(self) -> None:
        state = manifest_permission(self.MANIFEST, "writer", PermissionRef("file", "create"))
        self.assertIs(state, PermissionState.ALLOWED)

    def test_write_key_grants_modify_requirement(self) -> None:
        state = manifest_permission(self.MANIFEST, "writer", PermissionRef("file", "modify"))
        self.assertIs(state, PermissionState.ALLOWED)

    def test_denied_permission(self) -> None:
        state = manifest_permission(self.MANIFEST, "writer", PermissionRef("file", "delete"))
        self.assertIs(state, PermissionState.DENIED)

    def test_missing_permission_is_denied_not_silently_allowed(self) -> None:
        state = manifest_permission(self.MANIFEST, "reader", PermissionRef("file", "modify"))
        self.assertIs(state, PermissionState.DENIED)

    def test_approval_gated_permission(self) -> None:
        state = manifest_permission(
            self.MANIFEST, "writer", PermissionRef("testing", "execute")
        )
        self.assertIs(state, PermissionState.APPROVAL_REQUIRED)

    def test_unknown_role_is_denied(self) -> None:
        state = manifest_permission(self.MANIFEST, "nobody", PermissionRef("file", "read"))
        self.assertIs(state, PermissionState.DENIED)

    def test_no_role_is_not_evaluated(self) -> None:
        state = manifest_permission(self.MANIFEST, None, PermissionRef("file", "read"))
        self.assertIs(state, PermissionState.NOT_EVALUATED)

    def test_record_without_permissions_is_not_applicable(self) -> None:
        registry = CapabilityRegistry([_record(id="model:x", kind=CapabilityKind.MODEL,
                                               name="x")])
        state, why = registry.permission_for(_must(registry, "model:x"), "anyone")
        self.assertIs(state, PermissionState.NOT_APPLICABLE)
        self.assertIn("no manifest permission", why)

    def test_registry_denies_a_role_the_manifest_does_not_cover(self) -> None:
        registry = CapabilityRegistry(
            [_record(required_permissions=(PermissionRef("file", "read"),))],
            manifest=self.MANIFEST,
        )
        state, why = registry.permission_for(_must(registry, "tool:example"), "reader")
        self.assertIs(state, PermissionState.ALLOWED)
        state, why = registry.permission_for(_must(registry, "tool:example"), "writer")
        self.assertIs(state, PermissionState.DENIED)
        self.assertIn("manifest denies", why)


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def _selection_record(  # noqa: N802
    *,
    capability_id: str,
    kind: CapabilityKind = CapabilityKind.TOOL,
    availability: Availability = Availability.AVAILABLE,
    availability_reason: str = "",
    risk_level: RiskLevel = RiskLevel.LOW,
    required_permissions: tuple = (),
    provides: tuple = (),
    task_types: tuple = (),
    side_effects: bool = False,
    metadata: Optional[Dict[str, Any]] = None,
) -> CapabilityRecord:
    name = capability_id.split(":", 1)[-1]
    return CapabilityRecord(
        id=capability_id,
        kind=kind,
        name=name,
        description=f"{capability_id} test record",
        source="tests",
        task_types=task_types,
        provides=provides,
        required_permissions=required_permissions,
        availability=availability,
        availability_reason=availability_reason,
        risk_level=risk_level,
        side_effects=side_effects,
        metadata=metadata or {},
    )


class SelectionTests(unittest.TestCase):
    def test_refuses_when_no_candidate_matches(self) -> None:
        registry = CapabilityRegistry([])
        selection = registry.select(kind=CapabilityKind.TOOL)
        self.assertIsNone(selection.record)
        self.assertFalse(selection.ok)
        self.assertIn("no tool capability", selection.decision.reason)

    def test_task_type_filtering(self) -> None:
        records = [
            _record(id="tool:a", name="a", task_types=("tier:simple",)),
            _record(id="tool:b", name="b", task_types=("tier:complex",)),
        ]
        registry = CapabilityRegistry(records)
        selection = registry.select(kind=CapabilityKind.TOOL, task_types=["tier:complex"])
        self.assertEqual(selection.decision.capability_id, "tool:b")

    def test_capability_filter_uses_provides(self) -> None:
        records = [
            _record(id="tool:a", name="a", provides=("read_project_files",)),
            _record(id="tool:b", name="b", provides=("modify_existing_files",)),
        ]
        registry = CapabilityRegistry(records)
        selection = registry.select(
            kind=CapabilityKind.TOOL, capability="modify_existing_files", role=None
        )
        self.assertEqual(selection.decision.capability_id, "tool:b")

    def test_denied_candidate_is_removed_and_named_in_the_decision(self) -> None:
        manifest = {"agents": {"writer": {"allowed": {"file": {"read": None}}}}}
        records = [
            _record(
                id="tool:needs-write",
                name="needs-write",
                provides=("modify_existing_files",),
                required_permissions=(PermissionRef("file", "modify"),),
            ),
        ]
        registry = CapabilityRegistry(records, manifest=manifest)
        selection = registry.select(
            kind=CapabilityKind.TOOL, capability="modify_existing_files", role="writer"
        )
        self.assertFalse(selection.ok)
        self.assertIn("tool:needs-write: manifest denies", selection.decision.alternatives[0])

    def test_approval_gated_selection_is_not_authorized(self) -> None:
        manifest = {
            "agents": {
                "writer": {
                    "allowed": {"testing": {"execute": None}},
                    "requires_approval": {"testing": {"execute": None}},
                }
            }
        }
        records = [
            _selection_record(
                capability_id="tool:tests",
                provides=("run_tests",),
                required_permissions=(PermissionRef("testing", "execute"),),
                risk_level=RiskLevel.HIGH,
            )
        ]
        registry = CapabilityRegistry(records, manifest=manifest)
        selection = registry.select(kind=CapabilityKind.TOOL, capability="run_tests", role="writer")
        self.assertTrue(selection.ok)
        self.assertEqual(selection.decision.capability_id, "tool:tests")
        self.assertEqual(selection.decision.permission, PermissionState.APPROVAL_REQUIRED)
        self.assertFalse(selection.decision.authorized)
        self.assertIn("approval", selection.decision.reason)

    def test_ranking_prefers_low_risk_and_no_side_effects(self) -> None:
        records = [
            _selection_record(
                capability_id="tool:risky", risk_level=RiskLevel.HIGH, side_effects=True
            ),
            _selection_record(capability_id="tool:calm"),
            _selection_record(capability_id="tool:middle", risk_level=RiskLevel.MEDIUM),
        ]
        registry = CapabilityRegistry(records)
        selection = registry.select(kind=CapabilityKind.TOOL)
        self.assertEqual(selection.decision.capability_id, "tool:calm")
        self.assertTrue(
            any(item.startswith("tool:risky: ranked lower") for item in selection.decision.alternatives)
        )

    def test_limited_availability_ranks_below_available(self) -> None:
        records = [
            _selection_record(
                capability_id="tool:gated",
                availability=Availability.LIMITED,
                availability_reason="approval gated",
            ),
            _selection_record(capability_id="tool:open"),
        ]
        registry = CapabilityRegistry(records)
        selection = registry.select(kind=CapabilityKind.TOOL)
        self.assertEqual(selection.decision.capability_id, "tool:open")

    def test_unavailable_primary_selects_its_declared_fallback(self) -> None:
        primary = _selection_record(
            capability_id="model:beta",
            kind=CapabilityKind.MODEL,
            availability=Availability.UNAVAILABLE,
            availability_reason="credential missing",
            metadata={"fallback_chain": ["model:beta-fallback"]},
        )
        fallback = _selection_record(capability_id="model:beta-fallback", kind=CapabilityKind.MODEL)
        registry = CapabilityRegistry([primary, fallback])
        selection = registry.select(kind=CapabilityKind.MODEL)
        self.assertEqual(selection.decision.capability_id, "model:beta-fallback")
        self.assertTrue(selection.decision.fallback_used)
        self.assertIn("declared fallback", selection.decision.reason)
        self.assertTrue(
            any("unavailable" in item for item in selection.decision.alternatives)
        )

    def test_fallback_can_be_refused(self) -> None:
        primary = _selection_record(
            capability_id="model:beta",
            kind=CapabilityKind.MODEL,
            availability=Availability.UNAVAILABLE,
            availability_reason="credential missing",
            metadata={"fallback_chain": ["model:beta-fallback"]},
        )
        fallback = _selection_record(capability_id="model:beta-fallback", kind=CapabilityKind.MODEL)
        registry = CapabilityRegistry([primary, fallback])
        selection = registry.select(kind=CapabilityKind.MODEL, allow_fallback=False)
        self.assertFalse(selection.ok)
        self.assertFalse(selection.decision.fallback_used)

    def test_selection_is_deterministic(self) -> None:
        records = [
            _record(id=f"tool:t{index}", name=f"t{index}")
            for index in range(6)
        ]
        first = CapabilityRegistry(records).select(kind=CapabilityKind.TOOL)
        second = CapabilityRegistry(list(reversed(records))).select(kind=CapabilityKind.TOOL)
        self.assertEqual(first.decision, second.decision)

    def test_decision_dict_is_json_serializable(self) -> None:
        decision = SelectionDecision(capability_id="tool:x", kind="tool", reason="why")
        json.dumps(decision.as_dict())


# ---------------------------------------------------------------------------
# End-to-end discovery over the repository's real sources
# ---------------------------------------------------------------------------


class RealSourceDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.config = RuntimeConfig(
            workspace=self.tmpdir.name,
            state_dir=self.tmpdir.name,
            manifest_path=str(MANIFEST_PATH),
            test_commands=("python3 -m unittest",),
        )

    def _registry(self, *, environment: Dict[str, str], interceptor: bool = True) -> CapabilityRegistry:
        from orchestrator.agents import AgentRegistry
        from orchestrator.models import routing_module

        agents = AgentRegistry(self.config, json.loads(MANIFEST_PATH.read_text(encoding="utf-8")))
        return CapabilityRegistry.discover(
            manifest=agents.manifest,
            agent_registry=agents,
            routing=routing_module(),
            litellm_config=_load_real_config(),
            skills_lock=load_skills_lock(),
            plugin_dir=DEFAULT_PLUGIN_DIR,
            interceptor_available=interceptor,
            environment=environment,
        )

    def test_real_sources_populate_every_expected_family(self) -> None:
        registry = self._registry(environment={"NVIDIA_API_KEY": "present"})
        self.assertTrue(registry.records(CapabilityKind.MODEL))
        self.assertEqual(len(registry.records(CapabilityKind.AGENT)), 8)
        self.assertEqual(len(registry.records(CapabilityKind.TOOL)), 4)
        self.assertEqual(len(registry.records(CapabilityKind.PLUGIN)), 0)
        self.assertEqual(registry.validate(), [])
        self.assertIn("no plugin directory configured", registry.describe())

    def test_real_skills_come_from_the_lockfile(self) -> None:
        registry = self._registry(environment={"NVIDIA_API_KEY": "present"})
        skills = registry.records(CapabilityKind.SKILL)
        if not skills:
            self.skipTest("skills-lock.json not present")
        for record in skills:
            self.assertIn("skills-lock.json", record.source)

    def test_missing_nvidia_credential_flips_primaries_to_their_fallbacks(self) -> None:
        registry = self._registry(environment={})
        selection = registry.select(kind=CapabilityKind.MODEL, task_types=["tier:complex"])
        self.assertTrue(selection.ok)
        self.assertTrue(selection.decision.fallback_used)
        self.assertIn("fallback", selection.decision.reason)

    def test_tool_selection_for_a_read_only_role_stays_denied_on_write(self) -> None:
        registry = self._registry(environment={"NVIDIA_API_KEY": "present"})
        # code_auditor holds no write permission in the manifest.
        selection = registry.select(
            kind=CapabilityKind.TOOL, capability="modify_existing_files", role="code_auditor"
        )
        self.assertFalse(selection.ok)
        self.assertIn("manifest denies", " ".join(selection.decision.alternatives))

    def test_engineer_write_selection_is_allowed(self) -> None:
        registry = self._registry(environment={"NVIDIA_API_KEY": "present"})
        selection = registry.select(
            kind=CapabilityKind.TOOL, capability="modify_existing_files", role="backend_engineer"
        )
        self.assertTrue(selection.ok)
        self.assertEqual(selection.decision.permission, PermissionState.ALLOWED)
        self.assertTrue(selection.decision.authorized)

    def test_interceptor_absence_disables_the_tool_family(self) -> None:
        registry = self._registry(environment={"NVIDIA_API_KEY": "present"}, interceptor=False)
        selection = registry.select(kind=CapabilityKind.TOOL, role="backend_engineer")
        self.assertFalse(selection.ok)
        self.assertTrue(
            all("interceptor" in item for item in selection.decision.alternatives)
        )

    def test_discovery_and_selection_do_not_touch_the_workspace(self) -> None:
        before = sorted(path.name for path in Path(self.tmpdir.name).iterdir())
        registry = self._registry(environment={"NVIDIA_API_KEY": "present"})
        registry.select(kind=CapabilityKind.TOOL, role="backend_engineer")
        registry.select(kind=CapabilityKind.AGENT, capability="implement_source_code")
        registry.evaluate("model:complex-reasoning", environment={})
        after = sorted(path.name for path in Path(self.tmpdir.name).iterdir())
        self.assertEqual(before, after)

    def test_evaluate_reports_what_it_checked(self) -> None:
        registry = self._registry(environment={"NVIDIA_API_KEY": "present"})
        report = registry.evaluate("model:complex-reasoning", environment={})
        self.assertEqual(report["availability"], "unavailable")
        self.assertTrue(report["checked"])
        self.assertIn("NVIDIA_API_KEY", report["reason"])
        self.assertEqual(
            registry.evaluate("does-not-exist").get("error"), "unknown capability"
        )


def _load_real_config() -> Optional[Dict[str, Any]]:
    config_path = REPO_ROOT / "litellm" / "config.yaml"
    try:
        import yaml

        with open(config_path, "r", encoding="utf-8") as handle:
            return yaml.safe_load(handle) or {}
    except Exception:
        return None


def _must(registry: CapabilityRegistry, capability_id: str) -> CapabilityRecord:
    record = registry.get(capability_id)
    assert record is not None, capability_id
    return record


def _by_id(records: List[CapabilityRecord], capability_id: str) -> CapabilityRecord:
    for record in records:
        if record.id == capability_id:
            return record
    raise AssertionError(f"no record with id {capability_id}")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
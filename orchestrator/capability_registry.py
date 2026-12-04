"""Unified capability registry: discover, register, evaluate, select.

CAT already owns every source this registry reads — it did not own one place
that treats them as *capabilities* with a permission, a health state and a
selection decision:

* models: the alias tables in ``litellm/routing.py`` and the gateway
  configuration in ``litellm/config.yaml`` (read through
  ``orchestrator.models.routing_module``);
* agents: the eight roles and their declared capabilities in
  ``orchestrator.capabilities``, together with the manifest facts in
  ``AgentRegistry``;
* tools: the governed surface in ``orchestrator.tools.GovernedTools``, whose
  every call is already mediated by ``mcp_governance/interceptor.py``;
* skills: the installed-skill lockfile ``skills-lock.json``;
* plugins: an optional ``plugins/`` directory that this kit does not ship —
  discovery reports it as not configured instead of inventing entries.

Design rules kept deliberately small:

* Discovery reads only explicitly configured sources. A missing source yields
  an empty result plus a recorded note, never a fabricated capability.
* Discovery is not authorization. ``select`` may name a capability and record
  why it was chosen, but a record never grants execution: the interceptor and
  the manifest stay the only enforcement points, and the decision says so.
* Availability is evaluated honestly. A model alias whose provider credential
  is absent is ``unavailable`` with the reason, not ``available`` with a hidden
  failure later; a tool whose interceptor cannot be loaded is likewise
  ``unavailable``.
* Selection is deterministic: a fixed ranking order (availability, risk, side
  effects, permission count, id) so the same inputs always produce the same
  decision, and every considered-but-rejected candidate is listed in the
  decision with its reason.
* Least privilege first: among candidates that can do the work, the registry
  prefers the one with the lowest risk and the fewest required permissions.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

from .capabilities import ROLE_CAPABILITIES, Capability, capabilities_of

_KIT_ROOT = Path(__file__).resolve().parent.parent

#: Contract version of the record schema. Bump when a field changes meaning.
RECORD_SCHEMA_VERSION = "1.0"

#: Where plugin discovery looks. CAT ships no plugin directory; the default
#: path is where one would live, so "not configured" is the honest default.
DEFAULT_PLUGIN_DIR = _KIT_ROOT / "plugins"


class CapabilityKind(str, Enum):
    """The five capability families CAT can discover."""

    MODEL = "model"
    AGENT = "agent"
    SKILL = "skill"
    TOOL = "tool"
    PLUGIN = "plugin"

    def __str__(self) -> str:
        return self.value


class Availability(str, Enum):
    """Whether a discovered capability can be used right now, and why.

    ``available``  — invocable now (credential present, or none required).
    ``limited``    — invocable, with a restriction the operator must know
                     about (for example writes gated on human approval).
    ``unavailable``— discovered but not usable now; ``reason`` says why.
    """

    AVAILABLE = "available"
    LIMITED = "limited"
    UNAVAILABLE = "unavailable"

    def __str__(self) -> str:
        return self.value


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    def __str__(self) -> str:
        return self.value

    @property
    def order(self) -> int:
        return {"low": 0, "medium": 1, "high": 2}[self.value]


class PermissionState(str, Enum):
    """What a permission check concluded. Deny is the only default."""

    ALLOWED = "allowed"
    APPROVAL_REQUIRED = "approval_required"
    DENIED = "denied"
    #: No manifest permission applies to this capability family (models, skills).
    NOT_APPLICABLE = "not_applicable"
    #: No role was supplied, so no check ran; authorization must not be assumed.
    NOT_EVALUATED = "not_evaluated"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class PermissionRef:
    """One manifest permission, written ``category.action``.

    The categories are the manifest's own ``permission_categories`` keys, so a
    requirement can never name a permission the manifest cannot express.
    """

    category: str
    action: str

    def as_path(self) -> str:
        return f"{self.category}.{self.action}"

    def __str__(self) -> str:
        return self.as_path()


@dataclass(frozen=True)
class CapabilityRecord:
    """One registered capability: what it is, what it needs, what it may do.

    ``id`` is stable across runs (``kind:name``) so decisions, reports and
    tests can reference a capability without embedding volatile state.
    """

    id: str
    kind: CapabilityKind
    name: str
    description: str
    #: Provenance: where the record was discovered from (a file path or module).
    source: str
    #: Task types this capability declares it can serve. Discovery never
    # guesses these; a capability with no declared task types only matches a
    # selection that did not ask for any.
    task_types: Tuple[str, ...] = ()
    #: Capability tokens this record provides, in the same vocabulary as
    # ``orchestrator.capabilities.Capability`` where one applies.
    provides: Tuple[str, ...] = ()
    #: Manifest permissions a role needs before this capability may be used.
    required_permissions: Tuple[PermissionRef, ...] = ()
    #: Credential environment variables this capability needs, if any. Empty
    #: means none required; a missing name means unavailable, not optional.
    credentials: Tuple[str, ...] = ()
    availability: Availability = Availability.AVAILABLE
    availability_reason: str = ""
    risk_level: RiskLevel = RiskLevel.LOW
    side_effects: bool = False
    requires_approval: bool = False
    version: str = ""
    #: Human-readable evidence for the availability verdict, e.g. which file
    #: declared the capability and which check ran.
    evidence: Tuple[str, ...] = ()
    #: Family-specific facts (routing tiers, provider, fallback chains…).
    metadata: Dict[str, Any] = field(default_factory=dict)

    # ---------------------------------------------------------------- schema
    def validate(self) -> List[str]:
        """Schema problems in this record; empty means well-formed."""

        problems: List[str] = []
        if not self.id or not isinstance(self.id, str):
            problems.append("record id must be a non-empty string")
        elif ":" not in self.id:
            problems.append(f"record id '{self.id}' must be 'kind:name'")
        elif self.id.split(":", 1)[0] != self.kind.value:
            problems.append(
                f"record id '{self.id}' does not match its kind '{self.kind.value}'"
            )
        if not self.name:
            problems.append(f"record '{self.id}' has no name")
        if not self.description:
            problems.append(f"record '{self.id}' has no description")
        if not self.source:
            problems.append(f"record '{self.id}' has no source")
        for value in self.task_types:
            if not isinstance(value, str) or not value.strip():
                problems.append(f"record '{self.id}' has a malformed task type {value!r}")
        for value in self.provides:
            if not isinstance(value, str) or not value.strip():
                problems.append(f"record '{self.id}' has a malformed provides entry {value!r}")
        if self.availability is Availability.UNAVAILABLE and not self.availability_reason:
            problems.append(
                f"record '{self.id}' is unavailable without a stated reason"
            )
        return problems

    def requires_permission(self, ref: PermissionRef) -> bool:
        return ref in self.required_permissions

    def as_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind.value,
            "name": self.name,
            "description": self.description,
            "source": self.source,
            "task_types": list(self.task_types),
            "provides": list(self.provides),
            "required_permissions": [ref.as_path() for ref in self.required_permissions],
            "credentials": list(self.credentials),
            "availability": self.availability.value,
            "availability_reason": self.availability_reason,
            "risk_level": self.risk_level.value,
            "side_effects": self.side_effects,
            "requires_approval": self.requires_approval,
            "version": self.version,
            "evidence": list(self.evidence),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class SelectionDecision:
    """Why one capability was chosen, and what was rejected instead.

    ``authorized`` is True only when a permission check ran for a role and
    allowed the use. Discovery and selection never authorize by themselves.
    """

    capability_id: str
    kind: str
    reason: str
    task_types: Tuple[str, ...] = ()
    role: Optional[str] = None
    permission: PermissionState = PermissionState.NOT_EVALUATED
    authorized: bool = False
    fallback_used: bool = False
    #: Candidates that were considered, as ``id: reason`` strings.
    alternatives: Tuple[str, ...] = ()
    metadata: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "capability_id": self.capability_id,
            "kind": self.kind,
            "reason": self.reason,
            "task_types": list(self.task_types),
            "role": self.role,
            "permission": self.permission.value,
            "authorized": self.authorized,
            "fallback_used": self.fallback_used,
            "alternatives": list(self.alternatives),
            "metadata": dict(self.metadata),
        }

    def message(self) -> str:
        state = "selected"
        if not self.capability_id:
            state = "refused"
        return f"capability {state}: {self.capability_id or '(none)'} — {self.reason}"


@dataclass(frozen=True)
class Selection:
    """A decision plus the record it chose (None when the selection refused)."""

    decision: SelectionDecision
    record: Optional[CapabilityRecord] = None

    @property
    def ok(self) -> bool:
        return self.record is not None


# ---------------------------------------------------------------------------
# Permission checks (the manifest is the only authority on permissions)
# ---------------------------------------------------------------------------


class _ManifestLike(Protocol):
    def get(self, key: str, default: Any = None) -> Any: ...


def _policy_block(manifest: Any, role: str, block: str) -> Dict[str, Any]:
    agents = manifest.get("agents") if isinstance(manifest, dict) else None
    if not isinstance(agents, dict):
        return {}
    policy = agents.get(role)
    if not isinstance(policy, dict):
        return {}
    section = policy.get(block)
    return section if isinstance(section, dict) else {}


def _grants(granted: Any, action: str) -> bool:
    """Whether a manifest permission block grants *action*.

    ``file.write`` and ``file.modify`` are the same action in this manifest's
    dialect — ``AgentRegistry._build_spec`` already reads them as one — so a
    requirement written as ``modify`` is granted by either key.
    """

    keys = granted if isinstance(granted, dict) else {}
    if action in keys:
        return True
    return bool(action == "modify" and "write" in keys)


def manifest_permission(
    manifest: Any,
    role: Optional[str],
    ref: PermissionRef,
) -> PermissionState:
    """Answer one permission question exactly the way ``AgentRegistry`` reads
    the manifest: a key present in ``allowed`` and absent from ``denied`` is a
    grant, a key in ``requires_approval`` gates it on a human, and everything
    else is denied. An unknown role is denied — the manifest's
    ``deny_unknown_agents`` policy, not a new rule.
    """

    if role is None:
        return PermissionState.NOT_EVALUATED
    allowed = _policy_block(manifest, role, "allowed")
    denied = _policy_block(manifest, role, "denied")
    approval = _policy_block(manifest, role, "requires_approval")
    if _grants(denied.get(ref.category), ref.action):
        return PermissionState.DENIED
    if _grants(approval.get(ref.category), ref.action):
        return PermissionState.APPROVAL_REQUIRED
    if _grants(allowed.get(ref.category), ref.action):
        return PermissionState.ALLOWED
    return PermissionState.DENIED


# ---------------------------------------------------------------------------
# Discovery — one pure function per source family
# ---------------------------------------------------------------------------


def _routing_tables(routing: Any) -> Tuple[Dict[str, Dict[str, List[str]]], Dict[str, str], Dict[str, Optional[str]]]:
    table = getattr(routing, "ROUTING_TABLE", {}) or {}
    providers = getattr(routing, "PROVIDER_MAP", {}) or {}
    env_map = getattr(routing, "ENV_VAR_MAP", {}) or {}
    return table, providers, env_map


def discover_models(
    routing: Any,
    litellm_config: Optional[Dict[str, Any]],
    environment: Mapping[str, str],
) -> List[CapabilityRecord]:
    """Register every model alias the routing policy and gateway config name.

    Availability is evaluated, not assumed: an alias whose provider needs a
    credential that is absent is ``unavailable`` with the variable named, and
    an alias the routing policy names but the gateway does not configure is
    ``unavailable`` with that fact, because the router filters it out anyway
    (``ModelRouter.alias_chain``). The local fallback provider needs no
    credential, so it stays ``available`` with the caveat recorded as evidence:
    a reachable local server is a runtime fact discovery cannot prove offline.
    """

    table, providers, env_map = _routing_tables(routing)
    configured: Dict[str, Dict[str, Any]] = {}
    gateway_present = litellm_config is not None
    for entry in (litellm_config or {}).get("model_list", []) or []:
        if isinstance(entry, dict) and isinstance(entry.get("model_name"), str):
            info = entry.get("model_info")
            configured[entry["model_name"]] = info if isinstance(info, dict) else {}

    aliases: Dict[str, List[str]] = {}  # alias -> tiers it serves
    for _role, tiers in table.items():
        if not isinstance(tiers, dict):
            continue
        for tier, chain in tiers.items():
            if not isinstance(chain, list):
                continue
            for alias in chain:
                if isinstance(alias, str):
                    aliases.setdefault(alias, [])
                    if tier not in aliases[alias]:
                        aliases[alias].append(tier)
    for alias in providers:
        if isinstance(alias, str):
            aliases.setdefault(alias, [])
    for alias in configured:
        aliases.setdefault(alias, [])

    fallback_chain: Dict[str, List[str]] = {}
    is_fallback: Dict[str, bool] = {}
    for tiers in table.values():
        if not isinstance(tiers, dict):
            continue
        for chain in tiers.values():
            if not isinstance(chain, list):
                continue
            for index, alias in enumerate(chain):
                if not isinstance(alias, str):
                    continue
                if index > 0:
                    is_fallback[alias] = True
                for later in chain[index + 1 :]:
                    if isinstance(later, str) and later not in fallback_chain.setdefault(alias, []):
                        fallback_chain[alias].append(later)

    records: List[CapabilityRecord] = []
    for alias in sorted(aliases):
        tiers = sorted(aliases[alias])
        provider = providers.get(alias)
        env_var = env_map.get(provider) if provider else None
        info = configured.get(alias, {})
        roles = sorted(
            role
            for role, role_tiers in table.items()
            if isinstance(role_tiers, dict)
            and any(alias in (chain or []) for chain in role_tiers.values())
        )
        evidence: List[str] = ["declared in litellm/routing.py ROUTING_TABLE/PROVIDER_MAP"]
        if alias in configured:
            evidence.append("configured in litellm/config.yaml model_list")
        else:
            evidence.append("not configured in litellm/config.yaml model_list")
        if env_var:
            evidence.append(f"credential variable {env_var}")

        metadata: Dict[str, Any] = {
            "provider": provider,
            "routing_tiers": tiers,
            "roles": roles,
            "fallback_chain": sorted(f"model:{item}" for item in fallback_chain.get(alias, [])),
            "is_fallback": bool(is_fallback.get(alias)),
            "gateway_model": info.get("model"),
            "max_tokens": info.get("max_tokens"),
            "verification_status": info.get("verification_status"),
        }

        if env_var and not environment.get(env_var):
            availability = Availability.UNAVAILABLE
            reason = f"credential {env_var} is not present in the environment"
        elif not gateway_present:
            availability = Availability.UNAVAILABLE
            reason = "litellm/config.yaml could not be read; no alias is usable"
        elif alias not in configured:
            availability = Availability.UNAVAILABLE
            reason = "alias is declared in the routing policy but not configured in litellm/config.yaml"
        else:
            availability = Availability.AVAILABLE
            reason = ""
            if provider == "ollama":
                evidence.append(
                    "local provider: needs no credential; a reachable server is"
                    " verified per call, not at discovery"
                )

        records.append(
            CapabilityRecord(
                id=f"model:{alias}",
                kind=CapabilityKind.MODEL,
                name=alias,
                description=(
                    f"Model alias '{alias}' served by provider"
                    f" '{provider or 'unknown'}'"
                    + (f" at tiers {', '.join(tiers)}" if tiers else "")
                ),
                source="litellm/routing.py + litellm/config.yaml",
                task_types=tuple(f"tier:{tier}" for tier in tiers),
                provides=(),
                credentials=(env_var,) if env_var else (),
                availability=availability,
                availability_reason=reason,
                risk_level=RiskLevel.LOW,
                side_effects=False,
                requires_approval=False,
                version=str(info.get("verification_status") or "routing-policy"),
                evidence=tuple(evidence),
                metadata=metadata,
            )
        )
    return records


def discover_agents(registry: Any) -> List[CapabilityRecord]:
    """Register the eight agent roles with their declared capabilities and the
    manifest facts (writable trees, approval gates) that confine them."""

    records: List[CapabilityRecord] = []
    roles: Sequence[str]
    try:
        roles = registry.roles()
    except Exception:  # pragma: no cover - defensive: unexpected registry shape
        roles = tuple(ROLE_CAPABILITIES)
    for role in roles:
        spec = registry.spec(role)
        caps = capabilities_of(role)
        provides = tuple(sorted(cap.value for cap in caps if isinstance(cap, Capability)))
        approval_gated = bool(getattr(spec, "requires_approval_for_create", False))
        risk = RiskLevel.MEDIUM if Capability.IMPLEMENT_SOURCE in caps else RiskLevel.LOW
        evidence = [
            "capability table orchestrator/capabilities.py",
            f"manifest writable paths: {', '.join(spec.writable) if spec.writable else '(none)'}",
        ]
        if approval_gated:
            evidence.append("file creation requires human approval (manifest)")
        records.append(
            CapabilityRecord(
                id=f"agent:{role}",
                kind=CapabilityKind.AGENT,
                name=role,
                description=f"Agent role '{role}': {getattr(spec, 'duty', '')}".rstrip(": "),
                source="orchestrator/capabilities.py + permission manifest",
                task_types=(),
                provides=provides,
                required_permissions=(),
                credentials=(),
                availability=Availability.LIMITED if approval_gated else Availability.AVAILABLE,
                availability_reason=(
                    "file creation requires human approval" if approval_gated else ""
                ),
                risk_level=risk,
                side_effects=bool(spec.writable),
                requires_approval=approval_gated,
                evidence=tuple(evidence),
                metadata={
                    "capabilities": provides,
                    "writable_paths": list(spec.writable),
                    "may_create": bool(spec.may_create),
                    "may_modify": bool(spec.may_modify),
                    "may_run_tests": bool(spec.may_test),
                    "may_execute_commands": bool(spec.may_execute_commands),
                },
            )
        )
    return records


def discover_skills(skills_lock: Optional[Dict[str, Any]]) -> List[CapabilityRecord]:
    """Register every skill the lockfile proves is installed.

    A lockfile entry is evidence of an install with a recorded source and
    content hash, so the record carries that provenance. The registry does not
    claim a task-type match for a skill: its lockfile entry declares none, and
    guessing would make selection lie.
    """

    if not isinstance(skills_lock, dict):
        return []
    skills = skills_lock.get("skills")
    if not isinstance(skills, dict):
        return []
    records: List[CapabilityRecord] = []
    for name in sorted(skills):
        entry = skills.get(name)
        if not isinstance(entry, dict):
            continue
        source = str(entry.get("source") or "unknown")
        commit = str(entry.get("commit") or "")
        digest = str(entry.get("computedHash") or "")
        evidence = [f"skills-lock.json: source={source}"]
        if commit:
            evidence.append(f"pinned commit {commit[:12]}")
        if digest:
            evidence.append(f"content hash {digest[:16]}…")
        records.append(
            CapabilityRecord(
                id=f"skill:{name}",
                kind=CapabilityKind.SKILL,
                name=str(name),
                description=f"Installed skill '{name}' from {source}",
                source=f"skills-lock.json ({source})",
                task_types=(),
                provides=(),
                credentials=(),
                availability=Availability.AVAILABLE,
                risk_level=RiskLevel.MEDIUM,
                side_effects=False,
                requires_approval=False,
                version=commit[:12] if commit else "",
                evidence=tuple(evidence),
                metadata={"skillPath": entry.get("skillPath"), "sourceType": entry.get("sourceType")},
            )
        )
    return records


#: The governed tool surface in ``orchestrator.tools.GovernedTools``, with the
#: manifest permission each operation actually needs. Keeping the table next to
#: discovery means a new governed operation appears here or not at all.
_TOOL_SURFACE: Tuple[Dict[str, Any], ...] = (
    {
        "name": "read_project_files",
        "description": "Read a workspace file through the permission interceptor",
        "method": "read_file",
        "permissions": (("file", "read"),),
        "risk": RiskLevel.LOW,
        "provides": ("read_project_files",),
    },
    {
        "name": "list_directory",
        "description": "List a workspace directory through the permission interceptor",
        "method": "list_directory",
        "permissions": (("directory", "access"),),
        "risk": RiskLevel.LOW,
        "provides": ("read_project_files",),
    },
    {
        "name": "write_files",
        "description": "Write or apply workspace file changes through the permission interceptor",
        "method": "write_file / apply_file_changes",
        "permissions": (("file", "create"), ("file", "modify")),
        "risk": RiskLevel.MEDIUM,
        "provides": ("deliver_artifact_files", "modify_existing_files"),
        "side_effects": True,
    },
    {
        "name": "run_tests",
        "description": "Run a validated test command through the permission interceptor",
        "method": "run_tests",
        "permissions": (("testing", "execute"),),
        "risk": RiskLevel.HIGH,
        "provides": ("run_tests", "execute_commands"),
    },
)


def discover_tools(interceptor_available: bool) -> List[CapabilityRecord]:
    """Register the governed tool surface, gated on the interceptor's presence.

    If the interceptor module cannot be loaded, every tool is ``unavailable``
    with that reason: the tools are the interceptor's callers, so without it
    there is no governed path left to use.
    """

    records: List[CapabilityRecord] = []
    for entry in _TOOL_SURFACE:
        permissions = tuple(
            PermissionRef(category, action) for category, action in entry["permissions"]
        )
        # Approval gating is a per-role manifest fact, so it cannot be decided
        # at discovery without a role; selection reports it per role instead.
        reason = "" if interceptor_available else "the MCP interceptor could not be loaded"
        records.append(
            CapabilityRecord(
                id=f"tool:{entry['name']}",
                kind=CapabilityKind.TOOL,
                name=str(entry["name"]),
                description=str(entry["description"]),
                source="orchestrator/tools.py GovernedTools",
                task_types=(),
                provides=tuple(entry.get("provides", ())),
                required_permissions=permissions,
                availability=(
                    Availability.AVAILABLE if interceptor_available else Availability.UNAVAILABLE
                ),
                availability_reason=reason,
                risk_level=entry.get("risk", RiskLevel.LOW),
                side_effects=bool(entry.get("side_effects", False)),
                requires_approval=False,
                evidence=(
                    "mcp_governance/interceptor.py present" if interceptor_available
                    else "mcp_governance/interceptor.py missing",
                ),
                metadata={"method": entry["method"]},
            )
        )
    return records


def discover_plugins(plugin_dir: Optional[Path]) -> Tuple[List[CapabilityRecord], str]:
    """Register plugins from an explicitly configured directory.

    CAT ships no plugin directory, so the normal result is an empty list and
    the note "no plugin directory configured" — discovery reports the absence
    instead of inventing a capability. When a directory does exist, each
    subdirectory must carry a ``capability.json``; a malformed descriptor is
    dropped with a note rather than half-trusted.
    """

    if plugin_dir is None or not plugin_dir.is_dir():
        return [], "no plugin directory configured"
    records: List[CapabilityRecord] = []
    dropped: List[str] = []
    for child in sorted(plugin_dir.iterdir()):
        if not child.is_dir():
            continue
        descriptor = child / "capability.json"
        if not descriptor.is_file():
            dropped.append(f"{child.name}: no capability.json")
            continue
        try:
            data = json.loads(descriptor.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            dropped.append(f"{child.name}: unreadable descriptor ({exc})")
            continue
        if not isinstance(data, dict):
            dropped.append(f"{child.name}: descriptor is not an object")
            continue
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            dropped.append(f"{child.name}: descriptor has no name")
            continue
        permissions = []
        for item in data.get("required_permissions", []) or []:
            if isinstance(item, str) and "." in item:
                category, action = item.split(".", 1)
                permissions.append(PermissionRef(category, action))
        try:
            risk_level = RiskLevel(str(data.get("risk_level", "medium")))
        except ValueError:
            dropped.append(f"{name}: unknown risk_level {data.get('risk_level')!r}")
            continue
        record = CapabilityRecord(
            id=f"plugin:{name}",
            kind=CapabilityKind.PLUGIN,
            name=name,
            description=str(data.get("description") or ""),
            source=str(descriptor),
            task_types=tuple(str(t) for t in data.get("task_types", []) or []),
            provides=tuple(str(t) for t in data.get("provides", []) or []),
            required_permissions=tuple(permissions),
            credentials=tuple(str(c) for c in data.get("credentials", []) or []),
            availability=Availability.AVAILABLE,
            risk_level=risk_level,
            side_effects=bool(data.get("side_effects", False)),
            requires_approval=bool(data.get("requires_approval", False)),
            version=str(data.get("version") or ""),
            evidence=(f"descriptor {descriptor}",),
        )
        problems = record.validate()
        if problems:
            dropped.append(f"{name}: {'; '.join(problems)}")
            continue
        records.append(record)
    note = f"plugin directory {plugin_dir}"
    if dropped:
        note += f" (dropped: {'; '.join(dropped)})"
    return records, note


# ---------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------


class CapabilityRegistry:
    """The registered capabilities for one runtime, plus selection over them."""

    def __init__(
        self,
        records: Sequence[CapabilityRecord],
        manifest: Any = None,
        notes: Sequence[str] = (),
    ) -> None:
        self.manifest = manifest
        self.notes: Tuple[str, ...] = tuple(notes)
        self._records: Tuple[CapabilityRecord, ...] = tuple(
            sorted(records, key=lambda record: (record.kind.value, record.name))
        )

    # ------------------------------------------------------------------ build
    @classmethod
    def discover(
        cls,
        *,
        manifest: Any,
        agent_registry: Any = None,
        routing: Any = None,
        litellm_config: Optional[Dict[str, Any]] = None,
        skills_lock: Optional[Dict[str, Any]] = None,
        plugin_dir: Optional[Path] = None,
        interceptor_available: bool = True,
        environment: Optional[Mapping[str, str]] = None,
    ) -> "CapabilityRegistry":
        """Discover from every configured source and register the results.

        Every source is optional and explicit: a source that is absent
        contributes nothing and leaves a note, so the registry can never quietly
        claim capabilities it did not read.
        """

        import os

        env: Mapping[str, str] = environment if environment is not None else os.environ
        records: List[CapabilityRecord] = []
        notes: List[str] = []
        if routing is not None:
            records.extend(discover_models(routing, litellm_config, env))
        else:
            notes.append("models: no routing policy supplied; model capabilities not registered")
        if agent_registry is not None:
            records.extend(discover_agents(agent_registry))
        else:
            notes.append("agents: no agent registry supplied; agent capabilities not registered")
        if skills_lock is None:
            notes.append("skills: skills-lock.json not readable; no skills registered")
        else:
            records.extend(discover_skills(skills_lock))
        records.extend(discover_tools(interceptor_available))
        plugin_records, plugin_note = discover_plugins(plugin_dir)
        records.extend(plugin_records)
        notes.append(plugin_note)
        registry = cls(records, manifest=manifest, notes=notes)
        problems = registry.validate()
        if problems:
            raise ValueError(
                "capability registry failed schema validation: " + "; ".join(problems[:8])
            )
        return registry

    # ------------------------------------------------------------------ query
    def records(self, kind: Optional[CapabilityKind] = None) -> Tuple[CapabilityRecord, ...]:
        if kind is None:
            return self._records
        return tuple(record for record in self._records if record.kind is kind)

    def get(self, capability_id: str) -> Optional[CapabilityRecord]:
        for record in self._records:
            if record.id == capability_id:
                return record
        return None

    def kinds(self) -> Tuple[CapabilityKind, ...]:
        seen: List[CapabilityKind] = []
        for record in self._records:
            if record.kind not in seen:
                seen.append(record.kind)
        return tuple(seen)

    def validate(self) -> List[str]:
        problems: List[str] = []
        seen_ids = set()
        for record in self._records:
            problems.extend(record.validate())
            if record.id in seen_ids:
                problems.append(f"duplicate capability id '{record.id}'")
            seen_ids.add(record.id)
        return problems

    # ------------------------------------------------------------- permission
    def permission_for(
        self, record: CapabilityRecord, role: Optional[str]
    ) -> Tuple[PermissionState, str]:
        """The permission state for using *record* as *role*.

        Families with no manifest permission (models, skills, plugins without
        declared permissions) report ``not_applicable``; a role that lacks one
        required permission is denied. Approval gating is reported, never
        bypassed: an approval-required use is not an allowed use.
        """

        if not record.required_permissions:
            return PermissionState.NOT_APPLICABLE, "no manifest permission applies"
        if role is None:
            return PermissionState.NOT_EVALUATED, "no role supplied to check against the manifest"
        states: List[Tuple[PermissionState, PermissionRef]] = []
        for ref in record.required_permissions:
            states.append((manifest_permission(self.manifest, role, ref), ref))
        if any(state is PermissionState.DENIED for state, _ in states):
            denied = ", ".join(ref.as_path() for state, ref in states if state is PermissionState.DENIED)
            return PermissionState.DENIED, f"manifest denies {denied} for role '{role}'"
        if any(state is PermissionState.APPROVAL_REQUIRED for state, _ in states):
            gated = ", ".join(
                ref.as_path() for state, ref in states if state is PermissionState.APPROVAL_REQUIRED
            )
            return PermissionState.APPROVAL_REQUIRED, f"manifest requires human approval for {gated}"
        return PermissionState.ALLOWED, "manifest allows every required permission"

    # -------------------------------------------------------------- selection
    def select(
        self,
        *,
        kind: CapabilityKind,
        task_types: Sequence[str] = (),
        role: Optional[str] = None,
        capability: Optional[str] = None,
        allow_fallback: bool = True,
    ) -> Selection:
        """Choose one capability of *kind*, recording what was rejected and why.

        Ranking is deterministic: availability, then risk, then side effects,
        then permission count, then id. Permission-denied candidates are
        removed before ranking and listed in the decision; an unavailable
        primary whose declared fallback is available selects the fallback and
        says so, mirroring the router's "no silent substitution" rule.
        """

        wanted = tuple(task_types)
        candidates = [
            record
            for record in self.records(kind)
            if not wanted or set(wanted) & set(record.task_types)
        ]
        if capability:
            candidates = [record for record in candidates if capability in record.provides]
        if not candidates:
            reason = f"no {kind.value} capability"
            if wanted:
                reason += f" serves task types {', '.join(sorted(wanted))}"
            if capability:
                reason += f" and provides '{capability}'"
            return Selection(
                SelectionDecision(
                    capability_id="",
                    kind=kind.value,
                    reason=reason,
                    task_types=wanted,
                    role=role,
                )
            )

        alternatives: List[str] = []
        usable: List[Tuple[CapabilityRecord, PermissionState, str]] = []
        for record in sorted(candidates, key=lambda item: item.id):
            if record.availability is Availability.UNAVAILABLE:
                alternatives.append(f"{record.id}: unavailable — {record.availability_reason}")
                continue
            state, why = self.permission_for(record, role)
            if state is PermissionState.DENIED:
                alternatives.append(f"{record.id}: {why}")
                continue
            usable.append((record, state, why))

        if not allow_fallback:
            # The caller does not accept a substitute for an unavailable
            # primary, so a declared fallback is removed rather than silently
            # chosen — the same rule the router applies to provider chains.
            kept: List[Tuple[CapabilityRecord, PermissionState, str]] = []
            for item in usable:
                is_fallback = any(
                    other.availability is Availability.UNAVAILABLE
                    and item[0].id in tuple(other.metadata.get("fallback_chain", ()))
                    for other in candidates
                )
                if is_fallback:
                    alternatives.append(
                        f"{item[0].id}: fallback substitution not allowed by the caller"
                    )
                else:
                    kept.append(item)
            usable = kept

        if not usable:
            return Selection(
                SelectionDecision(
                    capability_id="",
                    kind=kind.value,
                    reason=f"every {kind.value} candidate was unavailable or denied",
                    task_types=wanted,
                    role=role,
                    alternatives=tuple(alternatives),
                )
            )

        def rank(item: Tuple[CapabilityRecord, PermissionState, str]) -> Tuple[Any, ...]:
            record, state, _ = item
            return (
                # An agent selection for a known role prefers that role's own
                # record: the decision documents the assignment that is about
                # to run, not a different role that could also do the work.
                0 if kind is CapabilityKind.AGENT and role and record.name == role else 1,
                0 if record.availability is Availability.AVAILABLE else 1,
                record.risk_level.order,
                1 if record.side_effects else 0,
                len(record.required_permissions),
                0 if state is PermissionState.ALLOWED else 1,
                record.id,
            )

        usable.sort(key=rank)
        chosen, state, permission_why = usable[0]
        for record, _, _ in usable[1:]:
            alternatives.append(f"{record.id}: ranked lower than {chosen.id}")
        if len(usable) > 1:
            alternatives.append(f"{chosen.id}: highest-ranked candidate")

        fallback_used = False
        reason = f"selected as the least-privileged available {kind.value} capability"
        if role is not None:
            reason += f" for role '{role}'"
        if permission_why and state is PermissionState.APPROVAL_REQUIRED:
            reason += f"; {permission_why}"
        for record in self.records(kind):
            if (
                allow_fallback
                and record.availability is Availability.UNAVAILABLE
                and chosen.id in tuple(record.metadata.get("fallback_chain", ()))
            ):
                fallback_used = True
                reason = (
                    f"primary '{record.id}' is unavailable"
                    f" ({record.availability_reason}); '{chosen.id}' is its declared fallback"
                )
                break

        decision = SelectionDecision(
            capability_id=chosen.id,
            kind=kind.value,
            reason=reason,
            task_types=wanted,
            role=role,
            permission=state,
            authorized=state is PermissionState.ALLOWED,
            fallback_used=fallback_used,
            alternatives=tuple(alternatives),
            metadata={
                "provides": list(chosen.provides),
                "availability": chosen.availability.value,
                "risk_level": chosen.risk_level.value,
            },
        )
        return Selection(decision=decision, record=chosen)

    # --------------------------------------------------------------- evaluate
    def evaluate(
        self,
        capability_id: str,
        environment: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, Any]:
        """Re-check one capability's availability without changing the registry.

        Models are evaluated against the given (or current) environment;
        tools against the interceptor file; anything else keeps the verdict it
        was discovered with. The report states what ran, so a caller can tell
        an executed check from a carried-forward one.
        """

        import os

        record = self.get(capability_id)
        if record is None:
            return {"capability_id": capability_id, "checked": [], "error": "unknown capability"}
        env: Mapping[str, str] = environment if environment is not None else os.environ
        checks: List[str] = []
        if record.kind is CapabilityKind.MODEL:
            missing = [name for name in record.credentials if not env.get(name)]
            checks.append("credential variables re-read from the environment")
            if missing:
                availability, reason = Availability.UNAVAILABLE, (
                    f"credential {', '.join(missing)} is not present in the environment"
                )
            else:
                availability, reason = record.availability, record.availability_reason
        elif record.kind is CapabilityKind.TOOL:
            present = (_KIT_ROOT / "mcp_governance" / "interceptor.py").is_file()
            checks.append("mcp_governance/interceptor.py presence re-checked")
            availability, reason = (
                (Availability.AVAILABLE, "")
                if present
                else (Availability.UNAVAILABLE, "the MCP interceptor could not be loaded")
            )
        else:
            checks.append("no live check applies; the discovered verdict is carried forward")
            availability, reason = record.availability, record.availability_reason
        return {
            "capability_id": capability_id,
            "availability": availability.value,
            "reason": reason,
            "checked": checks,
        }

    # ---------------------------------------------------------------- display
    def describe(self) -> str:
        """A deterministic human-readable listing (the CLI's ``list`` output)."""

        lines: List[str] = []
        for kind in CapabilityKind:
            group = self.records(kind)
            if not group:
                lines.append(f"{kind.value}: (none registered)")
                continue
            lines.append(f"{kind.value}: {len(group)} registered")
            for record in group:
                state = record.availability.value
                if record.availability_reason:
                    state += f" ({record.availability_reason})"
                lines.append(f"  {record.id} — {state} — risk {record.risk_level.value}")
        if self.notes:
            lines.append("notes:")
            lines.extend(f"  - {note}" for note in self.notes)
        return "\n".join(lines)


def discover_from_repo(
    manifest: Any,
    agent_registry: Any,
    *,
    plugin_dir: Optional[Path] = None,
) -> CapabilityRegistry:
    """Discover every capability CAT's own sources declare, with repo defaults.

    The runtime and the CLI both build the registry through this one function
    so the two views cannot drift: the same routing policy, gateway config,
    role registry, skill lockfile, governed tool surface and plugin directory,
    evaluated against the current environment.
    """

    from .models import routing_module
    from .tools import interceptor_module

    try:
        interceptor_ok = True
        interceptor_module()
    except Exception:
        interceptor_ok = False
    return CapabilityRegistry.discover(
        manifest=manifest,
        agent_registry=agent_registry,
        routing=routing_module(),
        litellm_config=load_litellm_config(),
        skills_lock=load_skills_lock(),
        plugin_dir=plugin_dir if plugin_dir is not None else DEFAULT_PLUGIN_DIR,
        interceptor_available=interceptor_ok,
    )


def load_skills_lock(path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Read ``skills-lock.json`` when present; a missing lockfile is None."""

    target = path or (_KIT_ROOT / "skills-lock.json")
    try:
        with open(target, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def load_litellm_config(path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Read ``litellm/config.yaml`` when PyYAML is available and the file parses.

    Returns None when the gateway configuration cannot be read; model
    discovery then marks every alias unavailable with that reason instead of
    guessing which aliases the gateway would accept.
    """

    target = path or (_KIT_ROOT / "litellm" / "config.yaml")
    try:
        import yaml  # type: ignore

        with open(target, "r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
    except Exception:
        return None
    return data if isinstance(data, dict) else None
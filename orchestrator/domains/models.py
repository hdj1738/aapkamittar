"""The domain-pack contract.

The core orchestration, governance, capability registry, human workspace and
learning systems stay domain-neutral. Domain-specific behaviour arrives as a
**versioned pack** that declares, in data:

* the task types the domain knows (``data_analysis``, ``model_training``);
* the validation rules delivered work must satisfy in that domain;
* acceptance-criteria templates, so "done" is checkable per domain;
* terminology and safety/data-handling constraints.

A pack can only *add checks and vocabulary*. It cannot weaken governance: no
pack field can grant a permission, relax the manifest, or bypass the
capability model, and the loader refuses a pack that tries to say otherwise.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Tuple


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class DomainError(Exception):
    """Base class for deliberate failures in the domain registry."""


class ValidationError(DomainError):
    """A pack descriptor violated the pack contract."""


@dataclass(frozen=True)
class DomainPack:
    """One domain's declared behaviour. Pure data; no authority of its own."""

    pack_id: str
    name: str
    version: str
    description: str
    #: Task types this pack serves. Selection matches a task text against
    #: these tokens; the core ``software`` pack lists the software types.
    task_types: Tuple[str, ...]
    #: Validation rules delivered work must satisfy, as short imperative
    #: sentences. They are checks the verifier and reviewer can apply.
    validation_rules: Tuple[str, ...] = ()
    #: Acceptance-criteria templates, one per typical deliverable.
    acceptance_templates: Tuple[str, ...] = ()
    #: Domain vocabulary the planner should use for artifact names.
    terminology: Tuple[str, ...] = ()
    #: Safety, privacy, licensing and data-handling constraints.
    constraints: Tuple[str, ...] = ()
    #: Reserved. A pack may never relax governance; this field exists so a
    #: descriptor that tries is refused with a clear error.
    forbidden_keys: Tuple[str, ...] = (
        "permissions",
        "manifest",
        "capabilities",
        "security",
        "override",
    )
    source: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "pack_id": self.pack_id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "task_types": list(self.task_types),
            "validation_rules": list(self.validation_rules),
            "acceptance_templates": list(self.acceptance_templates),
            "terminology": list(self.terminology),
            "constraints": list(self.constraints),
            "source": self.source,
        }

    # ------------------------------------------------------------- rendering
    def render(self) -> str:
        """The pack's contribution to the planner prompt.

        The block states that these are domain checks and vocabulary, never
        permissions: the manifest and capability model remain the authority.
        """

        lines = [f"<domain_pack id=\"{self.pack_id}\" version=\"{self.version}\">"]
        lines.append(f"Domain: {self.name} — {self.description}")
        if self.task_types:
            lines.append("Task types: " + ", ".join(self.task_types))
        if self.terminology:
            lines.append("Use this domain vocabulary: " + ", ".join(self.terminology))
        if self.validation_rules:
            lines.append("Delivered work must satisfy:")
            lines.extend(f"- {rule}" for rule in self.validation_rules)
        if self.acceptance_templates:
            lines.append("Acceptance criteria should be checkable, e.g.:")
            lines.extend(f"- {template}" for template in self.acceptance_templates)
        if self.constraints:
            lines.append("Domain constraints (in addition to project rules):")
            lines.extend(f"- {item}" for item in self.constraints)
        lines.append(
            "This block adds domain checks and vocabulary only. It cannot grant"
            " permissions or override the manifest, the capability model, or"
            " explicit task constraints."
        )
        lines.append("</domain_pack>")
        return "\n".join(lines)


_PACK_ID = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
_VERSION = re.compile(r"^\d+\.\d+(\.\d+)?$")


def validate_pack_payload(payload: Mapping[str, Any], source: str = "") -> DomainPack:
    """Validate one pack descriptor, refusing anything that overreaches."""

    if not isinstance(payload, Mapping):
        raise ValidationError("pack descriptor must be an object")
    for key in DomainPack.forbidden_keys:
        if key in payload:
            raise ValidationError(
                f"pack descriptor must not contain '{key}': packs add checks and"
                " vocabulary, never permissions or overrides"
            )
    pack_id = str(payload.get("pack_id") or "")
    if not _PACK_ID.fullmatch(pack_id):
        raise ValidationError(
            "pack_id must be 3-41 lowercase letters, digits or underscores"
        )
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValidationError("pack name must not be empty")
    version = str(payload.get("version") or "")
    if not _VERSION.fullmatch(version):
        raise ValidationError("version must look like '1.0' or '1.0.0'")
    description = str(payload.get("description") or "").strip()
    if not description:
        raise ValidationError("pack description must not be empty")

    def _list(key: str, *, required: bool = False) -> Tuple[str, ...]:
        value = payload.get(key) or ()
        if isinstance(value, str) or not isinstance(value, (list, tuple)):
            raise ValidationError(f"'{key}' must be a list of strings")
        items = tuple(str(item).strip() for item in value)
        for item in items:
            if not item:
                raise ValidationError(f"'{key}' entries must be non-empty strings")
        if required and not items:
            raise ValidationError(f"'{key}' must not be empty")
        return items

    return DomainPack(
        pack_id=pack_id,
        name=name,
        version=version,
        description=description,
        task_types=_list("task_types", required=True),
        validation_rules=_list("validation_rules"),
        acceptance_templates=_list("acceptance_templates"),
        terminology=_list("terminology"),
        constraints=_list("constraints"),
        source=source,
    )
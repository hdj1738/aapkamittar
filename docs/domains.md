# Modular Domain Expansion

The core orchestration, governance, capability registry, human workspace and
learning systems stay domain-neutral. Domain-specific behaviour arrives as a
**versioned pack**: a declarative JSON descriptor under the repository's
`domains/` directory.

## What a pack declares

| Field | Meaning |
|---|---|
| `pack_id` | stable id (`software`, `data_science`) |
| `name`, `version`, `description` | identity; `version` looks like `1.0` |
| `task_types` | the task types the domain serves — selection matches on these |
| `validation_rules` | checks delivered work must satisfy in that domain |
| `acceptance_templates` | checkable acceptance-criteria examples |
| `terminology` | domain vocabulary the planner should use |
| `constraints` | safety, privacy, licensing and data-handling constraints |

## What a pack can never do

A pack adds checks and vocabulary. It cannot grant a permission, relax the
manifest, or override the capability model or an explicit task constraint.
The loader refuses any descriptor containing `permissions`, `manifest`,
`capabilities`, `security` or `override` keys, and the rendered prompt block
states the limit in the prompt itself.

## Shipped packs

- `software` (v1.0) — the proving ground and the **documented default**: a task
  that matches no other domain still gets the software checks.
- `data_science` (v1.0) — the first non-software domain: dataset provenance,
  executed notebooks, named metrics and validation splits, and submission
  files matching the competition's required columns.

## Selection

Deterministic: exact token overlap between the task text and each pack's
declared task types and terminology. Ties break by the fixed pack order
(`data_science` before `software`), then id. A task that matches nothing
selects the `software` pack with the reason "no domain matched; the software
pack is the default"; an empty task text selects nothing and says so.

Discovery is honest: a missing `domains/` directory and a malformed or
overreaching descriptor are reported as notes, never invented around.

## On the real path

At the `PLANNING` state the supervisor selects a pack, records a
`domain_pack_selected` governance event (pack id, version, reason) and injects
the pack's block into the planner prompt next to the advisory lessons block.
`tests/test_domain_packs.py` proves a real run's planner prompt carries the
selected pack's checks.

## Not implemented yet

- Packs cannot add agent roles or tool permissions (deliberate: governance is
  not domain-configurable).
- Domain-specific verifiers (a notebook executor, a submission-column checker)
  are not built; the pack states the rules, the existing verifier checks what
  it can, and the rest stay for the reviewer.
- No HTTP API for packs; the run events and `DomainRegistry` are the surface.

## Tests

`tests/test_domain_packs.py`: pack contract and overreach refusal, schema
refusals, the shipped packs, deterministic selection (including the software
default and the empty-text refusal), discovery honesty, and the end-to-end
run.
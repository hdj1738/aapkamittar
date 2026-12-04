# Unified Capability Registry

The orchestrator maintains a **unified capability registry** that discovers and
records every source of capabilities the runtime may use. A single `CapabilityRegistry`
instance is built at startup from five independent sources — models, agents, skills,
governed tools, and plugins — and a deterministic selection function picks the
least-privileged available capability for the given work.

## 1. What the registry discovers

| Source | File / Module | What it registers |
|---|---|---|
| **Model aliases** | `litellm/routing.py` + `litellm/config.yaml` | Model names, provider, tiers, credential env vars |
| **Agent roles** | `orchestrator/capabilities.py` + permission manifest | Eight role names, declared capabilities, writable paths, approval gates |
| **Installed skills** | `skills-lock.json` | Skill names, source, pinned commit, content hash |
| **Governed tools** | `orchestrator/tools.py` `GovernedTools` | `read_project_files`, `list_directory`, `write_files`, `run_tests` |
| **Plugins** | optional `plugins/` directory | Each subdirectory's `capability.json` descriptor |

Discovery is **not authorization** — the manifest and interceptor remain the only
enforcement points. A record may be "available" without granting execution.

## 2. Capability record model

Each registered capability is a `CapabilityRecord` with these fields:

| Field | Meaning |
|---|---|
| `id` | Stable `kind:name` string, e.g. `model:simple-fast` or `agent:frontend_engineer` |
| `kind` | One of: `model`, `agent`, `skill`, `tool`, `plugin` |
| `name` | Human-readable name |
| `description` | Free text describing the capability |
| `source` | Where it was discovered from |
| `task_types` | Declared task types the capability serves (empty tuple = any) |
| `provides` | Capability tokens it provides (e.g. `deliver_artifact_files`) |
| `required_permissions` | Manifest `category.action` refs needed to use it |
| `credentials` | Env vars the capability needs; missing = `unavailable` |
| `availability` | `available` / `limited` / `unavailable` |
| `availability_reason` | Why it is not available (empty when available) |
| `risk_level` | `low` / `medium` / `high` |
| `side_effects` | Whether usage mutates state |
| `requires_approval` | Human approval gating is required |
| `evidence` | Files/checks that support the availability verdict |
| `metadata` | Family-specific facts (provider, fallback chains, writable paths…) |

## 3. Selection — deterministic least-privileged choice

`CapabilityRegistry.select(kind, task_types, role, capability, allow_fallback)` returns a
`Selection` with a `SelectionDecision`:

- **Ranking order**: availability (`available` before `limited`), then lowest
  `risk_level`, then fewest `side_effects`, then fewest `required_permissions`, then
  stable `id`. An agent selection for a known role prefers that role's own record.
  `unavailable` candidates are removed before ranking and listed as alternatives.
- **Permission check**: every usable candidate is checked against the manifest via
  `manifest_permission(manifest, role, ref)`. A denied state removes the candidate;
  an approval-required state gates it on human approval.
- **Fallback rule**: if the primary capability is `unavailable` and `allow_fallback=True`,
  the registry substitutes the declared fallback **and records that it did**
  (`fallback_used=True`, with the reason naming the primary and why it was skipped) —
  the same "no silent substitution" rule the model router applies. If
  `allow_fallback=False`, the fallback is refused and listed as an alternative.
- **Authorized flag**: `True` only when the permission check concluded `ALLOWED`; never
  set by discovery or selection alone.

## 4. Availability evaluation (honest, no silent failures)

- **Model**: unavailable if the credential env var is absent from the environment; local
  `ollama` provider needs no credential but a reachable server is verified per-call, not at
  discovery time.
- **Tool**: unavailable if `mcp_governance/interceptor.py` cannot be loaded.
- **Agent**: availability is `limited` when file creation requires human approval in the
  manifest; otherwise `available`.
- **Skill**: always `available` (lockfile proves install).
- **Plugin**: always `available` when the directory and descriptor are well-formed.

## 5. Permission checks (manifest is the single authority)

`manifest_permission(manifest, role, ref)` evaluates exactly as `AgentRegistry` does:

- A key present in `allowed` and absent from `denied` → `allowed`
- A key in `requires_approval` → `approval_required` (human gate)
- A key in `denied` → `denied`
- Unknown role → `denied`
- No manifest permission applies (models, skills, plugins without declared perms) →
  `not_applicable`

## 6. CLI

```
# List all capabilities
python -m orchestrator capabilities list

# Filter by kind
python -m orchestrator capabilities list --kind model

# Select one for a role and task type
python -m orchestrator capabilities select --kind model --task-type tier:simple --role orchestrator

# Show one capability's details
python -m orchestrator capabilities show model:simple-fast

# Re-evaluate availability for a capability
python -m orchestrator capabilities evaluate model:simple-fast
```

## 7. Limits of this slice

- Plugins are discovered, but CAT ships no `plugins/` directory, so the registry
  reports "no plugin directory configured" instead of inventing entries.
- The CLI and the `capability_selected` run events are the only access surfaces;
  there is no HTTP API for capability queries yet.
- Discovery reports credential presence, not reachability: a model alias whose
  key exists is `available`, and provider reachability is proven per call by the
  gateway, not at discovery time.

## 8. Code location

- **Registry + discovery**: `orchestrator/capability_registry.py` (≈1100 lines)
- **CLI entry point**: `orchestrator/cli.py` `_cmd_capabilities`
- **Runtime build**: `orchestrator/runtime.py` `Orchestrator.__init__` →
  `discover_from_repo(manifest, registry)`
- **Event emission**: `orchestrator/eventtypes.py` `"capability_selected": GOVERNANCE`
  is emitted before every worker start with the agent + model decisions as payload.
# macOS Deployment Provisioning

**Required:** Root (sudo). This script creates the OS-level infrastructure required for the MCP governance service.

## Prerequisites

- macOS operating system
- `sudo` access
- Approximately 1–2 minutes to complete

## Provisioning Command

Preview first (unprivileged, changes nothing — the plan prints with `[plan] ...would...` lines only):

```bash
./tools/provision_macos.sh --dry-run
```

Then apply:

```bash
sudo ./tools/provision_macos.sh
```

The script validates the rendered launchd plist with `plutil -lint` before installing it, then prints the one follow-up command to register the daemon:

```bash
sudo launchctl bootstrap system /Library/LaunchDaemons/mcp_governance.launchd.plist
```

The apply step also generates the daemon's Ed25519 keypair into
`/var/root/.mcp_governance` (the keygen step the daemon requires — without it
the job exits 1 with *"Keys not found… Run keygen.py first"*). It is skipped
when the keys already exist, so re-running the script is safe. On a host
provisioned before this step existed, generate them by hand and restart the
job:

```bash
sudo .venv/bin/python mcp_governance/launcher/keygen.py --key-dir /var/root/.mcp_governance
sudo launchctl kickstart -k system/mcp_governance
```

Then confirm the daemon is alive — `sudo launchctl list | grep mcp_governance`
must show a PID, not `-`, and `sudo launchctl print system/mcp_governance`
must report `state = running`.

## Where the daemon runs from

The launchd job invokes the daemon directly from the checked-out kit directory
(`{{KIT_DIR}}/mcp_governance/launcher/daemon.py`, socket `{{SOCKET_DIR}}/launcher.sock`).
For a production host, copy the kit to a stable path and re-run with
`--kit-dir /path/to/kit` so the plist points at the stable location, not a
downloads folder.

## After a reboot

`/var/run` is ephemeral on macOS. The launcher recreates its socket directory
itself at load, but with default permissions — re-run
`sudo ./tools/provision_macos.sh` (idempotent, exits 0 with `[skip]` lines for
existing items) after a reboot to restore `0750 root:mcp_agents`.

## Post-Checks

After the script completes, verify the following:

```bash
# List MCP service users
dscl . -list /Users | grep "^mcp_"

# Check socket directory
ls -ld /var/run/mcp_governance

# Check launchd service
launchctl print system/mcp_governance
```

## LiteLLM Free-Tier API Key Note

If you plan to use LiteLLM embedding models, obtain a free-tier API key from:
<https://litellm.ai/docs/> and set it via the `LITELM_API_KEY` environment variable.

**Note:** The free-tier quota is approximately 30 RPM (requests per minute). Embedding models are opt-in via `LEARNING_EMBEDDING_MODEL`.

For the cognitive learning core's semantic retrieval, the embedding model is
local and needs no key: pull it once (`ollama pull nomic-embed-text`), keep the
Ollama server running, and set `LEARNING_EMBEDDING_MODEL=nomic-embed` (the
`nomic-embed` gateway alias, 768-dim). Without that variable, retrieval stays
on deterministic token matching and nothing else changes.

## Updating COMPLETION_STATUS

After successful provisioning, paste the output of `sudo ./tools/provision_macos.sh` so the orchestrator can update `COMPLETION_STATUS` and unblock the deployment lane.

## Idempotent Re-Runs

Running the script a second time (or after a partial earlier run) detects existing users, groups, and directories. It makes no changes and exits 0 with a per-item report.
#!/bin/bash
# Wrapper script for OpenCode to launch the MCP governance proxy in test mode.
# Works from any current directory by resolving the project root first.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

export MCP_TEST_MODE="${MCP_TEST_MODE:-1}"
export MCP_AGENT_ROLE="${MCP_AGENT_ROLE:-frontend_engineer}"
export WORKSPACE_ROOT="${WORKSPACE_ROOT:-$SCRIPT_DIR}"

PYTHON_BIN="${PYTHON_BIN:-$SCRIPT_DIR/.venv/bin/python3}"
if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="python3"
fi

# ``python -m mcp_governance.mcp_proxy`` needs the project root on sys.path.
cd "$SCRIPT_DIR"
exec "$PYTHON_BIN" -m mcp_governance.mcp_proxy

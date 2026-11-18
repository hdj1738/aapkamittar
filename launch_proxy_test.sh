#!/bin/bash
# Wrapper script for OpenCode to launch the MCP governance proxy with test mode

export MCP_TEST_MODE=1
export MCP_AGENT_ROLE=frontend_engineer
export WORKSPACE_ROOT=/Users/jadiya/Downloads/cat

exec /Users/jadiya/Downloads/cat/.venv/bin/python3 -m mcp_governance.mcp_proxy
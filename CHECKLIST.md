# CHECKLIST.md — Prioritized Action Items

## 🎯 RECOMMENDED ORDER (Development-First)

### 1. OpenCode Session Persistence — Fix stdin/connection issue
- [ ] Debug why OpenCode closes MCP stdin after `initialize`
- [ ] Test proxy manually with `MCP_TEST_MODE=1` + `MCP_AGENT_ROLE=frontend_engineer`
- [ ] Check OpenCode MCP config for keep-alive / session settings
- [ ] Fix proxy or wrapper to maintain persistent session

> **Why**: Proxy works perfectly manually; OpenCode drops connection after initialize. This blocks real agent integration.

---

### 2. LiteLLM Live Runtime — Configure one provider + verify real response
- [ ] Add one free-tier API key (e.g., `GROQ_API_KEY` for Llama 3)
- [ ] Start gateway: `litellm --config litellm/config.yaml`
- [ ] Health check: `curl http://127.0.0.1:4000/health/liveliness`
- [ ] Test model call: `curl -X POST http://127.0.0.1:4000/v1/chat/completions ...`

> **Why**: Orchestrator runs in mock mode. Real model calls validate the full chain.

---

### 3. Orchestrator Integration — Execute one task end-to-end
- [ ] Run: `python3 -m orchestrator run "Create a simple React component"`
- [ ] Verify: plan → worker → QA → audit → report
- [ ] Check governed tool execution via proxy
- [ ] Confirm final report generated

> **Why**: Validates the complete pipeline: orchestrator → routing → gateway → proxy → interceptor.

---

### 4. Cline Integration — Add second client
- [ ] Install Cline VS Code extension
- [ ] Add MCP server config (same as OpenCode)
- [ ] Verify governed proxy works with Cline

---

### 5. Security & Reliability Review — Test integrated system
- [ ] Test permission enforcement under load
- [ ] Test rework loops, cancellation, recovery
- [ ] Test path traversal, symlink, governance modification blocks
- [ ] Verify audit logs capture all decisions

---

### 6. OS Provisioning — Only when production deployment needed
- [ ] 8 macOS service users
- [ ] `mcp_agents` group (GID 10000)
- [ ] `/var/run/mcp_governance` socket dir
- [ ] Launchd plists + Ed25519 key distribution

---

## ✅ CORE KIT STATUS (No Action Needed)

| Component | Status |
|-----------|--------|
| F-01 Manifest + Interceptor | 74/74 tests PASS |
| F-02 E2E Proxy Tests | 10/10 tests PASS |
| L.1 Gateway Config | 10/10 validations PASS |
| L.2 Role→Model Routing | 8/8 roles configured |
| O.1 Orchestrator | 130+ tests PASS (mock) |
| OpenCode Config | Configured (session issue only) |

---

## 🚀 IMMEDIATE NEXT STEPS (I Can Do Autonomously)

### For #1 OpenCode Session:
- Investigate OpenCode MCP client behavior
- Modify proxy/wrapper to handle session persistence
- Test with `opencode mcp list` staying connected

### For #2 LiteLLM:
- Need one API key from you (GROQ_API_KEY recommended — free, fast)
- I can then start gateway, test health, test model call

---

## 📋 YOUR INPUT NEEDED

| Item | You Provide | I Do |
|------|-------------|------|
| GROQ_API_KEY (or other) | Set env var / provide key | Start gateway, test, integrate |
| OpenCode config tweaks | Approve config changes | Debug session persistence |

**Ready to start on #1 and #2.** Just need one free-tier API key (Groq recommended — generous free tier, no credit card).
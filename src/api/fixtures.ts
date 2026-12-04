import { Agent, Task, ModelUsage, AgentRole, TaskComplexity } from '../types/index.js'

export const Agents = [
  { id: 'a1', role: AgentRole.ORCHESTRATOR, name: 'orchestrator', capabilities: ['coordination'] },
  { id: 'a2', role: AgentRole.PRODUCT_MANAGER, name: 'product_manager', capabilities: ['product'] },
  { id: 'a3', role: AgentRole.SYSTEM_ARCHITECT, name: 'system_architect', capabilities: ['architecture'] },
  { id: 'a4', role: AgentRole.TASK_PLANNER, name: 'task_planner', capabilities: ['planning'] },
  { id: 'a5', role: AgentRole.FRONTEND_ENGINEER, name: 'frontend_engineer', capabilities: ['frontend'] },
  { id: 'a6', role: AgentRole.BACKEND_ENGINEER, name: 'backend_engineer', capabilities: ['backend'] },
  { id: 'a7', role: AgentRole.QA_ENGINEER, name: 'qa_engineer', capabilities: ['qa'] },
  { id: 'a8', role: AgentRole.CODE_AUDITOR, name: 'code_auditor', capabilities: ['audit'] },
]

export const Tasks = [
  {
    task_id: '1',
    assigned_agent: AgentRole.BACKEND_ENGINEER,
    objective: 'Implement API routing',
    completion_status: 'completed',
  },
  {
    task_id: '2',
    assigned_agent: AgentRole.FRONTEND_ENGINEER,
    objective: 'Implement UI components',
    completion_status: 'in_progress',
  },
  {
    task_id: '3',
    assigned_agent: AgentRole.QA_ENGINEER,
    objective: 'Test the implementation',
    completion_status: 'blocked',
  },
]

export const ModelUsageRows = [
  { model: 'gpt-4', provider: 'openai', task_complexity: TaskComplexity.HIGH, tokens_used: 1500, cost_usd: 3.0 },
  { model: 'claude-2', provider: 'anthropic', task_complexity: TaskComplexity.MEDIUM, tokens_used: 800, cost_usd: 1.5 },
  { model: 'gemini-1.5', provider: 'google', task_complexity: TaskComplexity.LOW, tokens_used: 500, cost_usd: 0.5 },
]
import { PolicyDecision, PermissionTier, AgentRole } from '../types/index.js'

export const checkPolicy = (role: string, tier: string, action: string): PolicyDecision => {
  // Unknown role → allowed:false reason 'unknown role'
  if (role !== AgentRole.ORCHESTRATOR && role !== AgentRole.SYSTEM_ARCHITECT && role !== AgentRole.PRODUCT_MANAGER && role !== AgentRole.TASK_PLANNER && role !== AgentRole.FRONTEND_ENGINEER && role !== AgentRole.BACKEND_ENGINEER && role !== AgentRole.QA_ENGINEER && role !== AgentRole.CODE_AUDITOR) {
    return { allowed: false, tier: tier as PermissionTier, reason: 'unknown role' }
  }

  // tier_1/tier_2 allowed for AgentRole.ORCHESTRATOR and AgentRole.SYSTEM_ARCHITECT
  if ((tier === PermissionTier.TIER_1 || tier === PermissionTier.TIER_2) && (role === AgentRole.ORCHESTRATOR || role === AgentRole.SYSTEM_ARCHITECT)) {
    return { allowed: true, tier: tier as PermissionTier, reason: '' }
  }

  // every other known role+tier → allowed:false with reason `role X not allowed on tier Y`
  return { allowed: false, tier: tier as PermissionTier, reason: `role ${role} not allowed on tier ${tier}` }
}
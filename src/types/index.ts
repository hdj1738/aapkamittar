// src/types/index.ts
// Phase 0 Single Source of Truth — Shared Contract
// Defines core data models, API request/response types, component props,
// shared enums/constants, and validation-related types.

/* ============================================================================
   Shared Enums and Constants
   ============================================================================ */

export enum AgentRole {
  ORCHESTRATOR = "orchestrator",
  PRODUCT_MANAGER = "product_manager",
  SYSTEM_ARCHITECT = "system_architect",
  TASK_PLANNER = "task_planner",
  FRONTEND_ENGINEER = "frontend_engineer",
  BACKEND_ENGINEER = "backend_engineer",
  QA_ENGINEER = "qa_engineer",
  CODE_AUDITOR = "code_auditor",
}

export enum TaskComplexity {
  LOW = "low",
  MEDIUM = "medium",
  HIGH = "high",
}

export enum PermissionTier {
  TIER_1 = "tier_1", // System / Administrative
  TIER_2 = "tier_2", // Application / Developer
  TIER_3 = "tier_3", // User / Guest
}

export enum JsonRpcErrorCode {
  PARSE_ERROR = -32700,
  INVALID_REQUEST = -32600,
  METHOD_NOT_FOUND = -32601,
  INVALID_PARAMS = -32602,
  INTERNAL_ERROR = -32603,
  PERMISSION_DENIED = -32000,
  POLICY_VIOLATION = -32001,
}

export const RPC_VERSION = "2.0" as const;

/* ============================================================================
   Core Data Models
   ============================================================================ */

export interface Agent {
  id: string;
  role: AgentRole;
  name: string;
  capabilities: string[];
}

export interface Task {
  task_id: string;
  assigned_agent: AgentRole;
  objective: string;
  input_artifacts: string[];
  allowed_directories: string[];
  forbidden_directories: string[];
  expected_output: string[];
  dependencies: string[];
  acceptance_criteria: string[];
  completion_status: "pending" | "in_progress" | "completed" | "blocked";
  files_modified: string[];
  test_results: string[];
}

export interface ModelUsage {
  model: string;
  provider: string;
  task_complexity: TaskComplexity;
  tokens_used: number;
  cost_usd: number;
}

/* ============================================================================
   API Request and Response Types
   ============================================================================ */

export interface JsonRpcRequest {
  jsonrpc: typeof RPC_VERSION;
  method: string;
  params: Record<string, unknown>;
  id: string | number;
}

export interface JsonRpcResponse {
  jsonrpc: typeof RPC_VERSION;
  result?: unknown;
  error?: JsonRpcError;
  id: string | number;
}

export interface JsonRpcError {
  code: JsonRpcErrorCode;
  message: string;
  data?: unknown;
}

export interface PolicyDecision {
  allowed: boolean;
  tier: PermissionTier;
  reason: string;
}

/* ============================================================================
   Component Props
   ============================================================================ */

export interface ComponentProps {
  className?: string;
  id?: string;
  ariaLabel?: string;
}

export interface TaskListProps {
  tasks: Task[];
  onTaskStatusChange: (taskId: string, status: Task["completion_status"]) => void;
}

export interface ModelUsageTableProps {
  usage: ModelUsage[];
}

/* ============================================================================
   Validation Types
   ============================================================================ */

export interface ValidationResult {
  valid: boolean;
  errors: string[];
}

export interface ContractValidationResult extends ValidationResult {
  contractFile: string;
  missingTypes: string[];
}
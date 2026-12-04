export function totalTokens(usage: { model: string; provider: string; task_complexity: string; tokens_used: number; cost_usd: number }[]): number {
  return usage.reduce((sum, u) => sum + u.tokens_used, 0);
}

export function totalCost(usage: { model: string; provider: string; task_complexity: string; tokens_used: number; cost_usd: number }[]): number {
  return usage.reduce((sum, u) => sum + u.cost_usd, 0);
}

export function formatUsd(n: number): string {
  return `$${n.toFixed(2)}`;
}
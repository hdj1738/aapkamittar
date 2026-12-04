import { Agents, Tasks, ModelUsageRows } from './fixtures.js'
import { checkPolicy } from './policy.js'
import { dispatchRpc } from './rpc.js'
import { PermissionTier } from '../types/index.js'

const getOnlyPaths = new Set(['/api/health', '/api/agents', '/api/tasks', '/api/model-usage'])
const postOnlyPaths = new Set(['/api/policy/check', '/api/rpc'])

const jsonError = (status: number, message: string) => ({ status, body: { error: message, status } })

export const handle = (
  method: string,
  rawBody: string,
  path: string,
): { status: number; body: unknown } => {
  // 405: wrong method on a known path
  if (getOnlyPaths.has(path) && method !== 'GET') return jsonError(405, 'Method not allowed')
  if (postOnlyPaths.has(path) && method !== 'POST') return jsonError(405, 'Method not allowed')

  // GET routes
  if (method === 'GET' && path === '/api/health') {
    return { status: 200, body: { status: 'ok' } }
  }
  if (method === 'GET' && path === '/api/agents') {
    return { status: 200, body: Agents }
  }
  if (method === 'GET' && path === '/api/tasks') {
    return { status: 200, body: Tasks }
  }
  if (method === 'GET' && path === '/api/model-usage') {
    return { status: 200, body: ModelUsageRows }
  }

  // POST /api/policy/check → PolicyDecision
  if (method === 'POST' && path === '/api/policy/check') {
    let parsed: { role?: unknown; tier?: unknown; action?: unknown }
    try {
      parsed = JSON.parse(rawBody || '{}')
    } catch {
      return jsonError(400, 'Invalid JSON')
    }
    const tier = parsed?.tier
    if (
      tier !== PermissionTier.TIER_1 &&
      tier !== PermissionTier.TIER_2 &&
      tier !== PermissionTier.TIER_3
    ) {
      return jsonError(400, 'Invalid tier')
    }
    const decision = checkPolicy(
      String(parsed?.role ?? ''),
      tier as PermissionTier,
      String(parsed?.action ?? ''),
    )
    return { status: 200, body: decision }
  }

  // POST /api/rpc → JsonRpcResponse (dispatchRpc parses the raw body itself)
  if (method === 'POST' && path === '/api/rpc') {
    return { status: 200, body: dispatchRpc(rawBody) }
  }

  return jsonError(404, 'Not found')
}
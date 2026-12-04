import { test, describe, before, after } from 'node:test'
import { strictEqual, ok } from 'node:assert'
import http from 'node:http'
import { createServer } from './server.js'

describe('API routes', () => {
  let server: http.Server
  let base: string
  let port: number

  before(async () => {
    server = createServer(0)
    await new Promise<void>((resolve) => server.once('listening', resolve))
    const address = server.address()
    port = typeof address === 'object' && address !== null ? address.port : 8787
    base = `http://127.0.0.1:${port}`
  })

  after(() => {
    server.close()
  })

  const get = async (path: string): Promise<{ status: number; body: string }> => {
    const response = await new Promise<http.IncomingMessage>((resolve, reject) => {
      const req = http.get(`${base}${path}`, (res) => resolve(res))
      req.on('error', reject)
    })
    const body = await new Promise<string>((resolve, reject) => {
      let data = ''
      response.on('data', (chunk: string) => { data += chunk })
      response.on('end', () => resolve(data))
    })
    return { status: response.statusCode ?? 0, body }
  }

  const post = async (path: string, data: string): Promise<{ status: number; body: string }> => {
    const response = await new Promise<http.IncomingMessage>((resolve, reject) => {
      const req = http.request(
        { hostname: '127.0.0.1', port, path, method: 'POST', headers: { 'Content-Type': 'application/json' } },
        (res) => resolve(res),
      )
      req.on('error', reject)
      req.write(data)
      req.end()
    })
    const body = await new Promise<string>((resolve, reject) => {
      let data = ''
      response.on('data', (chunk: string) => { data += chunk })
      response.on('end', () => resolve(data))
    })
    return { status: response.statusCode ?? 0, body }
  }

  test('health route returns ok', async () => {
    const { status, body } = await get('/api/health')
    strictEqual(status, 200)
    const payload = JSON.parse(body)
    ok(payload.status === 'ok', 'body has status ok')
  })

  test('agents route returns eight contract Agents', async () => {
    const { status, body } = await get('/api/agents')
    strictEqual(status, 200)
    const agents = JSON.parse(body)
    strictEqual(agents.length, 8, 'array length is 8')
    const validRoles = ['orchestrator', 'product_manager', 'system_architect', 'task_planner', 'frontend_engineer', 'backend_engineer', 'qa_engineer', 'code_auditor']
    for (const agent of agents) {
      ok(validRoles.includes(agent.role), `agent role ${agent.role} is a contract enum value`)
    }
  })

  test('tasks route returns contract Tasks with valid statuses', async () => {
    const { status, body } = await get('/api/tasks')
    strictEqual(status, 200)
    const tasks = JSON.parse(body)
    strictEqual(Array.isArray(tasks), true, 'body is array')
    for (const task of tasks) {
      ok(task.task_id !== undefined, 'task has task_id')
      ok(task.assigned_agent !== undefined, 'task has assigned_agent')
      ok(task.objective !== undefined, 'task has objective')
      ok(
        ['pending', 'in_progress', 'completed', 'blocked'].includes(task.completion_status),
        `task completion_status ${task.completion_status} is valid`,
      )
    }
  })

  test('model-usage route returns contract ModelUsage', async () => {
    const { status, body } = await get('/api/model-usage')
    strictEqual(status, 200)
    const usages = JSON.parse(body)
    for (const usage of usages) {
      ok(usage.model !== undefined, 'usage has model')
      ok(usage.provider !== undefined, 'usage has provider')
      ok(
        ['low', 'medium', 'high'].includes(usage.task_complexity),
        `usage task_complexity ${usage.task_complexity} is valid`,
      )
      ok(usage.tokens_used >= 0, 'tokens_used >= 0')
      ok(usage.cost_usd >= 0, 'cost_usd >= 0')
    }
  })

  test('policy check allows orchestrator on tier_1 and denies guest', async () => {
    const allowed = await post('/api/policy/check', JSON.stringify({ role: 'orchestrator', tier: 'tier_1', action: 'write' }))
    strictEqual(allowed.status, 200)
    const decision = JSON.parse(allowed.body)
    ok(decision.allowed === true, 'orchestrator on tier_1 allowed')
    ok(decision.reason !== undefined, 'reason provided')

    const guest = await post('/api/policy/check', JSON.stringify({ role: 'guest', tier: 'tier_1', action: 'write' }))
    strictEqual(guest.status, 200)
    const denied = JSON.parse(guest.body)
    ok(denied.allowed === false, 'unknown role guest denied')
    ok(denied.reason === 'unknown role', 'reason names the unknown role')
  })

  test('policy check rejects malformed tier with 400', async () => {
    const { status, body } = await post('/api/policy/check', JSON.stringify({ role: 'orchestrator', tier: 'nope', action: 'x' }))
    strictEqual(status, 400)
    const error = JSON.parse(body)
    ok(error.error !== undefined, 'error provided')
  })

  test('rpc ping returns pong', async () => {
    const { status, body } = await post('/api/rpc', JSON.stringify({ jsonrpc: '2.0', method: 'ping', id: 1 }))
    strictEqual(status, 200)
    const response = JSON.parse(body)
    ok(response.jsonrpc === '2.0', 'jsonrpc is 2.0')
    ok(response.result === 'pong', 'result is pong')
    ok(response.id === 1, 'id is 1')
  })

  test('rpc unknown method returns METHOD_NOT_FOUND', async () => {
    const { body } = await post('/api/rpc', JSON.stringify({ jsonrpc: '2.0', method: 'unknown.method', id: 2 }))
    const response = JSON.parse(body)
    ok(response.jsonrpc === '2.0', 'jsonrpc is 2.0')
    ok(response.error.code === -32601, `error code is -32601 (METHOD_NOT_FOUND)`)
    ok(response.id === 2, 'id is 2')
  })

  test('rpc malformed body returns PARSE_ERROR', async () => {
    const { body } = await post('/api/rpc', '}{')
    const response = JSON.parse(body)
    ok(response.jsonrpc === '2.0', 'jsonrpc is 2.0')
    ok(response.error.code === -32700, `error code is -32700 (PARSE_ERROR)`)
  })

  test('rpc missing fields returns INVALID_REQUEST', async () => {
    const { body } = await post('/api/rpc', JSON.stringify({ jsonrpc: '2.0', id: 1 }))
    const response = JSON.parse(body)
    ok(response.jsonrpc === '2.0', 'jsonrpc is 2.0')
    ok(response.error.code === -32600, `error code is -32600 (INVALID_REQUEST)`)
    ok(response.id === 1, 'id is 1')
  })

  test('unknown route returns 404 JSON', async () => {
    const { status, body } = await get('/api/nonexistent')
    strictEqual(status, 404)
    const error = JSON.parse(body)
    ok(error.error !== undefined, 'error provided')
  })

  test('wrong method returns 405 JSON', async () => {
    const { status, body } = await post('/api/health', '')
    strictEqual(status, 405)
    const error = JSON.parse(body)
    ok(error.error !== undefined, 'error provided')
  })
})
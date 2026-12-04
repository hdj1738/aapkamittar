import { JsonRpcRequest, JsonRpcResponse, JsonRpcError, JsonRpcErrorCode, RPC_VERSION } from '../types/index.js'
import { checkPolicy } from '../api/policy.js'

export const dispatchRpc = (body: unknown): JsonRpcResponse => {
  // Accept a JSON string → parse it; failure → code -32700 PARSE_ERROR
  if (typeof body === 'string') {
    try {
      body = JSON.parse(body)
    } catch {
      return {
        jsonrpc: RPC_VERSION,
        result: undefined,
        error: { code: JsonRpcErrorCode.PARSE_ERROR, message: 'Parse error' },
        id: '0',
      }
    }
  }

  // Validate: must be object with jsonrpc, method, id
  const parsedBody = body as JsonRpcRequest
  if (typeof body !== 'object' || body === null || !('jsonrpc' in body) || !('method' in body) || !('id' in parsedBody)) {
    const id = ('id' in parsedBody ? parsedBody.id : '0') as string | number
    return {
      jsonrpc: RPC_VERSION,
      result: undefined,
      error: { code: JsonRpcErrorCode.INVALID_REQUEST, message: 'Invalid request' },
      id,
    }
  }

  const req = body as JsonRpcRequest

  // Missing/invalid jsonrpc version
  if (req.jsonrpc !== RPC_VERSION) {
    const id = req.id as string | number
    return {
      jsonrpc: RPC_VERSION,
      result: undefined,
      error: { code: JsonRpcErrorCode.INVALID_REQUEST, message: 'Invalid JSON-RPC version' },
      id,
    }
  }

  // Missing/invalid method
  if (typeof req.method !== 'string') {
    const id = req.id as string | number
    return {
      jsonrpc: RPC_VERSION,
      result: undefined,
      error: { code: JsonRpcErrorCode.INVALID_REQUEST, message: 'Invalid method' },
      id,
    }
  }

  // Handle known methods
  switch (req.method) {
    case 'ping': {
      return {
        jsonrpc: RPC_VERSION,
        result: 'pong',
        error: undefined,
        id: req.id as string | number,
      }
    }
    case 'policy.check': {
      // params should be {role, tier, action}
      const { role, tier, action } = req.params || {}
      const policyDecision = checkPolicy(role as string, tier as string, action as string)
      return {
        jsonrpc: RPC_VERSION,
        result: policyDecision,
        error: undefined,
        id: req.id as string | number,
      }
    }
    default: {
      const id = req.id
      return {
        jsonrpc: RPC_VERSION,
        result: undefined,
        error: { code: JsonRpcErrorCode.METHOD_NOT_FOUND, message: 'Method not found' },
        id,
      }
    }
  }
}
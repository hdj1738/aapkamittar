import { createServer as createHttpServer, Server } from 'node:http'
import { handle } from './routing.js'

const HOST = '127.0.0.1'
const DEFAULT_PORT = 8787
const MAX_BODY_SIZE = 1024 // 1KB cap

/** Create the API server and start listening on 127.0.0.1.
 *
 * Pass an explicit port (tests use 0 for an ephemeral port); the default
 * comes from the PORT environment variable. Nothing happens at import
 * time — importing this module must never open a socket.
 */
export function createServer(port: number = Number(process.env.PORT ?? DEFAULT_PORT)): Server {
  const httpServer = createHttpServer((req, res) => {
    res.setHeader('Content-Type', 'application/json')

    if (req.method === 'OPTIONS') {
      res.writeHead(204)
      res.end()
      return
    }

    // Per-request body state; never shared between requests.
    const chunks: Buffer[] = []
    let size = 0
    let aborted = false
    req.on('data', (chunk: Buffer) => {
      if (aborted) return
      size += chunk.length
      if (size > MAX_BODY_SIZE) {
        aborted = true
        res.writeHead(400, { 'Content-Type': 'application/json' })
        res.end(JSON.stringify({ error: 'Request body too large', status: 400 }))
        return
      }
      chunks.push(chunk)
    })
    req.on('end', () => {
      if (aborted) return
      const rawBody = Buffer.concat(chunks).toString('utf-8')
      const result = handle(req.method ?? 'GET', rawBody, req.url ?? '')
      res.writeHead(result.status, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify(result.body))
    })
  })

  httpServer.listen(port, HOST)
  return httpServer
}

// Only start when executed directly; never on import.
if (import.meta.main) {
  createServer()
  console.log(`Server running at http://${HOST}:${Number(process.env.PORT ?? DEFAULT_PORT)}/`)
}
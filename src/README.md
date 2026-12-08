# src/ TypeScript Demo Workspace

## API Entry Point

A documented, runnable JSON API is available at **http://127.0.0.1:8787**.

### How to run

```bash
# From the project root
npm ci          # install dependencies
npm run build # compile TypeScript to dist/
npm start      # start the API server (node dist/api/server.js)
```

The server listens on `127.0.0.1:8787` by default (override with `PORT` env var).

### API routes (GET)

| Route               | Response |
| ------------------- | -------- |
| `/api/health`       | `{ "status": "ok" }` |
| `/api/agents`       | Agent list |
| `/api/tasks`        | Task list |
| `/api/model-usage`  | Model usage rows |

### Caveats

- `src/components/` is **typecheck-only**: no React runtime is installed — only `@types/react` is available.
- The static demo showcase is at `frontend/src/site/` (clickable HTML site).

### Development scripts

| Script       | Description                    |
| ------------ | ------------------------------ |
| `typecheck`  | Run TypeScript type checker    |
| `build`      | Compile TypeScript to `dist/`   |
| `test`       | Build + run Node.js unit tests |
| `verify`     | typecheck + test (CI lane)     |
| `start`      | Start the API server (`node ...`) |

### Smoke test

```bash
curl -s http://127.0.0.1:8787/api/health
# => {"status":"ok"}
```
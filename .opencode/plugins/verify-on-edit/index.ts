import { Plugin } from "@opencode/plugin"
import { execFile } from "node:child_process"
import { existsSync } from "node:fs"
import path from "node:path"

// Feedback loop: after the model edits a Python file, run the same fast checks
// verify.sh runs (ruff + pyright) and append the findings to the tool result so
// the model sees them in the same step. Full test suite stays in verify.sh
// (~50s); only the target module's own test file runs here.
//
// Scope and limits are deliberately narrow: this must never slow the agent loop
// or hide the edit's real result.

const EDIT_TOOLS = new Set(["write", "edit", "patch"])
const SKIP_DIRS = ["/.venv/", "/node_modules/", "/.ruff_cache/", "/.git/", "/frontend/", "/src/node_modules/"]
// Matches verify.sh: pyright is only gated on orchestrator/. Checking other
// trees here would surface pre-existing errors the gate does not own.
const PYRIGHT_ROOTS = ["orchestrator/"]
const MAX_OUTPUT_CHARS = 4000
const MAX_LINES = 80

function relTargets(tool: string, input: unknown, root: string): string[] {
  if (!input || typeof input !== "object") return []
  const record = input as Record<string, unknown>

  if (tool === "patch") {
    const text = typeof record.patchText === "string" ? record.patchText : ""
    const found = [...text.matchAll(/^\*\*\* (?:Add|Update|Delete) File: (.+)$/gm)]
    return found.map((m) => path.resolve(root, m[1].trim()))
  }

  const candidate = record.path ?? record.filePath
  return typeof candidate === "string" ? [path.resolve(root, candidate)] : []
}

type Run = { ok: boolean; output: string; missing?: boolean }

function run(command: string, args: string[], cwd: string, timeout: number): Promise<Run> {
  return new Promise((resolve) => {
    execFile(
      command,
      args,
      { cwd, timeout, maxBuffer: 4 * 1024 * 1024, env: { ...process.env, FORCE_COLOR: "0", NO_COLOR: "1", PY_COLORS: "0", TERM: "dumb" } },
      (error, stdout, stderr) => {
        const output = `${stdout}${stderr}`.trim()
        if (error && (error as NodeJS.ErrnoException).code === "ENOENT") {
          resolve({ ok: true, output: "", missing: true })
          return
        }
        resolve({ ok: !error, output })
      },
    )
  })
}

function truncate(lines: string[]): { text: string; omitted: number } {
  let text = lines.slice(0, MAX_LINES).join("\n")
  if (text.length > MAX_OUTPUT_CHARS) text = `${text.slice(0, MAX_OUTPUT_CHARS)}\n[truncated]`
  return { text, omitted: Math.max(0, lines.length - MAX_LINES) }
}

function keep(output: string, limit = 20): string[] {
  const lines = output.split("\n").filter((line) => line.trim().length > 0)
  if (lines.length <= limit) return lines
  return [...lines.slice(0, limit), `[+${lines.length - limit} more lines]`]
}

export default Plugin.define({
  id: "verify-on-edit",
  async setup(ctx) {
    const root = ctx.location.directory
    const venv = path.join(root, ".venv", "bin")

    await ctx.tool.hook("execute.after", async (event) => {
      if (event.status !== "completed") return
      if (!EDIT_TOOLS.has(event.tool)) return

      const targets = relTargets(event.tool, event.input, root)
        .filter((file) => file.startsWith(root + path.sep))
        .filter((file) => !SKIP_DIRS.some((dir) => file.includes(dir)))
        .filter((file) => file.endsWith(".py"))

      if (targets.length === 0) return

      const report: string[] = []

      for (const file of targets) {
        const rel = path.relative(root, file)
        const section: string[] = []

        const ruff = existsSync(path.join(venv, "ruff"))
          ? await run(path.join(venv, "ruff"), ["check", "--output-format", "concise", file], root, 30_000)
          : await run("ruff", ["check", "--output-format", "concise", file], root, 30_000)
        if (!ruff.missing && !ruff.ok) section.push(...["ruff:", ...keep(ruff.output)])

        if (PYRIGHT_ROOTS.some((prefix) => rel.startsWith(prefix))) {
          const pyright = existsSync(path.join(venv, "pyright"))
            ? await run(path.join(venv, "pyright"), [rel], root, 30_000)
            : await run("pyright", [rel], root, 30_000)
          if (!pyright.missing && !pyright.ok) section.push(...["pyright:", ...keep(pyright.output)])
        }

        const stem = path.basename(file, ".py")
        const testFile = path.join(root, "tests", `test_${stem}.py`)
        const isTestFile = rel.startsWith(`tests${path.sep}`) && stem.startsWith("test_")
        if ((isTestFile || existsSync(testFile)) && existsSync(path.join(venv, "python"))) {
          const module = `tests.${stem}`
          const tests = await run(path.join(venv, "python"), ["-m", "unittest", module], root, 90_000)
          if (!tests.ok) section.push(...[`unittest ${module}:`, ...keep(tests.output, 30)])
        }

        if (section.length > 0) report.push(`verify-on-edit: ${rel}`, ...section, "")
      }

      if (report.length === 0) return

      const { text, omitted } = truncate(report)
      const note = omitted > 0 ? `\n[+${omitted} lines omitted]` : ""
      const block = {
        type: "text" as const,
        text: `\n${text}${note}\nFix these before claiming the change is done. Full gate: ./verify.sh`,
      }

      const current = event.result.content
      const content =
        typeof current === "string"
          ? [{ type: "text" as const, text: current }, block]
          : [...(current ?? []), block]

      event.result = { ...event.result, content, metadata: { ...event.result.metadata, verifyOnEdit: true } }
    })
  },
})

# Rose-noir Coffee — a website CAT built

This directory is **real CAT output**, not a hand-written sample. It was
produced by one `orchestrator run` against a fresh workspace with only an
`AGENTS.md` and the shared contract in place. The task:

> Build a marketing website for the fictional coffee brand 'Rose-noir
> Coffee'. … index.html (hero, menu section, contact section), styles.css
> (dark, responsive, accessible), app.js (menu rendering + contact form
> validation), and src/api/menu.json with the menu data.

## What the run demonstrates

| Capability | What happened in this run |
|---|---|
| Capability intelligence | Every worker dispatch is preceded by a `capability_selected` governance event naming the agent record and the model tier decision. |
| Domain packs | The `software` pack was selected deterministically (`domain_pack_selected`) and its checks ("delivered files must parse", "write only inside the declared scope", "any claimed test result must correspond to an executed command") were injected into the planner prompt. |
| Governed writes | The permission manifest confined each task to its declared scope; a worker that tried to write `src/api/menu.json` from the frontend task was blocked with `scope_violation`. |
| Mechanical verification | Acceptance criteria were decided by executed checks (file-exists, grep, JSON parse), not by reading the worker's word. |
| Learning | The run's outcome was captured as observations; nothing was proposed, because one run never makes a rule (the two-run rule). |
| Evidence | The run's final report and full event trail live in the workspace's state database (`.orchestrator/`). |

## What is here

- `index.html` — hero, `#menu`, `#contact` sections and a validated contact form.
- `styles.css` — dark-first, responsive (`@media`).
- `app.js` — menu rendering from a `menuItems` array and a `DOMContentLoaded` hook.

Open `index.html` in a browser; there are no build steps and no dependencies.

## The honest part

The same task's second deliverable, `src/api/menu.json`, was **refused**: the
worker returned its content as a JSON string with escaped newlines
(`[\n  {\n …`), and the runtime's `json-parse` check failed it
(`Expecting value: line 1 column 2`) on every rework attempt until the bounded
loop stopped the run. That is the verifier working as designed — CAT stopped
instead of shipping a file it could not parse. The page above is unaffected
because `app.js` carries its own menu data.

Reproduce with:

```bash
python -m orchestrator run "<the task text above>" --workspace <fresh dir>
```

Regenerate the design tokens or run the frontend tests with:

```bash
node frontend/src/design/build-tokens.mjs
node --test frontend/src/design/ frontend/src/features/approvals/
```
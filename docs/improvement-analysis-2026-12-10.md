# Improvement & feature analysis — 2026-12-10

Grounded in today's measured evidence: 5-run kit streak, 4-run free-form
measurement, council review of two designs, three generator batches, and the
NIM rate-limit cascade that exposed the fallback path's behavior.

## What the evidence says the kit is (measured, not claimed)

- **Builds reliably on well-formed prompts**: 5 consecutive verified_success
  runs, self-correcting through rework.
- **Fails honestly elsewhere**: free-form prompts die at governance blocks
  and path-inventing criteria (now plan-time rejections); provider
  rate-limits cascade to a weaker local tier whose output then fails QA.
- **Learns, slowly**: predictor 0.8974 accuracy on 41 resolved predictions;
  pair capture proven end-to-end; volume gated by rework frequency and
  provider health.

## Ranked improvements (impact × evidence)

### 1. Provider-tier resilience (highest evidence, lowest code cost)
Today's cascade: NIM rate-limited → Ollama fallback produced weak output →
auditor blocked → runs failed *and burned quota on the way down*. Missing:
- a **pre-flight health probe** per alias with a short cooldown (skip a
  rate-limited alias for N minutes instead of retrying it 3× every run);
- **reasoning-model content extraction**: NIM reasoning models can return
  content in a `reasoning` field; empty-content responses should be
  detected and retried once on the same alias before falling back;
- run reports already record the cascade; the fix is routing, not reporting.

### 2. Production volume driver (the 50-project capability)
Nothing schedules diverse work: every run is one hand-typed prompt. Needed:
a spec-driven batch driver (target language/path/type per project) with
resume, honest per-project accounting, and a diversity rule — the same
pattern the pair generator proved.

### 3. Plan-time scope for more languages
Workers write via manifest scopes: frontend → src/components/**, backend →
src/api/**, PM → docs/**, architect → src/types/**. A 50-project run across
"different languages" maps cleanly (HTML/JS pages, TSX components, Python
tools under src/api/), but the planner should be TOLD the target language
per request — the driver spec carries it, no manifest change needed.

### 4. Criteria quality (the #1 free-form killer)
Planner-written criteria still drift between mechanical and judgment-based.
The QA evidence gate handles judgment; the plan-time rule handles
out-of-scope paths. Next: a criteria-quality check that flags criteria
whose verdict depends on unverifiable prose AND that names no artifact —
the "HTML file generated at inferred path" class that failed two
generator batches.

### 5. Pair supply vs reliability inversion
Reliable runs rework less → fewer pairs. The generator exists; the honest
accelerator is deliberate variation runs (provenance-tagged), which need
provider health (item 1) first.

### 6. Search provider slot
web.search ships disabled-by-default per the council. When a keyed
provider exists (Brave/Serper/Google CSE), the slot is `WEB_SEARCH_PROVIDER`
+ `WEB_SEARCH_API_KEY` — no code change, one env set.

## Deliberately NOT now

- Agent tool-calling loop (the council's precondition for richer web use):
  large surface, needs its own design pass.
- Unattended architecture changes: the human-gate posture stays.
- Training-run driver: gated on 200/200; building it before the gates pass
  would be ceremony.

## Feature adds shipped from this analysis

- Production driver (`tools/batch_produce.py`): spec-driven multi-language
  project generation with resume + honest accounting (item 2 + 3).
- Provider pre-flight health with alias cooldown (item 1) — next patch
  after the production run proves the volume path.
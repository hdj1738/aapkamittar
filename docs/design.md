# Model-Independent Design Intelligence

CAT's interfaces should look and behave like one product no matter which
model or agent produced them. This layer is the shared vocabulary that makes
that true, and it is **consumed by the real frontend**, not a parallel
mock-up.

## What exists

```
frontend/src/design/
  tokens.json        the single source of truth (colour, type, space, radius,
                     shadow, focus, motion, stacking) + declared contrast pairs
  build-tokens.mjs   generator: tokens.json → tokens.css (deterministic, no deps)
  tokens.css         the generated output — committed, so no build step is needed
  patterns.mjs       reusable markup patterns: badge, panel, buttonRow,
                     keyValueGrid + the status/risk pill vocabulary
  tokens.test.mjs    schema, generation determinism, WCAG contrast floor
  patterns.test.mjs  markup and escaping behaviour
```

## Tokens

`tokens.json` is authoritative; `tokens.css` is generated from it and is what
interfaces import. Every token carries a description, and the palette keeps
the CAT surface names (`--bg`, `--text`, `--accent`, `--ok`, `--warn`,
`--danger`, …) so an existing stylesheet consumes them unchanged.

Regenerate (and verify contrast) with:

```bash
node frontend/src/design/build-tokens.mjs
```

The generator prints each declared contrast pair and exits non-zero if any
pair falls below its declared minimum. The test suite additionally fails when
the committed `tokens.css` drifts from `tokens.json`, so the checked-in file
can never silently disagree with the source.

## Themes

One token file can carry more than one named palette. Two exist:

| Theme | Used by | Applied with |
|---|---|---|
| default (`:root`) | the approval control plane | — |
| `rose-noir` | the Tk dashboard and the observer | `data-theme="rose-noir"` |

Both declare their own WCAG contrast pairs, and the tests recompute every pair
on both sides (node and Python). A web surface can opt into the desktop
palette with one attribute; the desktop consumes the same file through the
Python loader:

```python
from orchestrator.design_tokens import palette
theme = palette("rose-noir")  # {name: hex}, identical to the JSON
```

`orchestrator/dashboard_report.PINK_THEME` is now derived from that call, and
`tests/test_design_tokens.py` fails if the two ever drift.

## The accessibility floor

The token file declares WCAG 2.1 contrast pairs with minimum ratios (body
text pairs declare 4.5:1). The current palette measures:

| pair | ratio | minimum |
|---|---|---|
| text on bg | 16.29:1 | 4.5 |
| muted on bg | 7.16:1 | 4.5 |
| accent on bg | 6.75:1 | 4.5 |
| ok / warn / pending on bg | 7.57 / 7.61 / 7.61:1 | 4.5 |
| danger on bg | 5.73:1 | 4.5 |
| on-accent on accent-strong | 4.62:1 | 4.5 |

These are measured values from the generator, not aspirations; a palette
change that breaks the floor fails the tests.

## Patterns

`patterns.mjs` builds the shapes CAT surfaces kept re-writing: status pills
(`badge`, `statusBadge`, `riskBadge`), panels, button rows and key/value
grids. The module depends on nothing — the design layer is the bottom of the
dependency stack — and escapes every interpolated value, so a pattern can
safely render untrusted content.

## Consumption (proof, not promise)

The approval control plane — `frontend/src/features/approvals/` — now:

- imports `tokens.css` instead of defining its own `:root` palette
  (the file contains zero colour literals);
- renders every status/risk pill through `badge(...)` from `patterns.mjs`;
- resolves focus rings, modal elevation, modal stacking, the spinner period,
  the brand gradient and the selected-row wash from tokens.

Any future CAT surface (dashboard, observer, a generated website) can consume
the same tokens and patterns and stay visually consistent.

## Not implemented yet

- No component framework: patterns are markup builders, which is what the
  shipped frontend uses.
- Tokens are not yet consumed by the Tk dashboard (that surface is themed in
  `orchestrator/dashboard_ui.py`); wiring it is a deliberate next step, not a
  claim.
- No dark/light theme switching: the token file is dark-first, matching the
  shipped product.

## Tests

```bash
node --test frontend/src/design/ frontend/src/features/approvals/
```

33 tests: token schema, malformed-document refusal, generation determinism,
committed-file freshness, contrast math and floor, pattern markup and escaping.
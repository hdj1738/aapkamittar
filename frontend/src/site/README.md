# CAT showcase site

An interactive, static showcase of the multi-agent orchestration kit. It renders
every subsystem — the governed deny-by-default interceptor, human-in-the-loop
approvals, conflict detection, the Phase-0 contract gate, the role × capability
matrix, observability/replay, the Live Agent Observer, the learning loop, domain
packs, detached runs, and approval visibility — and it is built *on the product's
own design system* so it doubles as a demo of that: `showcase.css` imports
`../design/tokens.css` and `showcase.mjs` renders through
`../design/patterns.mjs`, with a theme toggle between the default and the pink
`rose-noir` palette.

## View it

Serve from `frontend/src` (not from this directory), because the CSS imports
`../design/tokens.css` and the JS imports `../design/patterns.mjs`, and those live
one level up:

```bash
cd frontend/src
python3 -m http.server 8055
# then open http://127.0.0.1:8055/site/index.html
```

`file://` will not work: `showcase.mjs` is an ES module and imports
`../design/patterns.mjs`, which browsers only allow over `http(s)://`.

No build step, no dependencies — `tokens.css` is committed.
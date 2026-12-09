# Design: preference pairs from the rework cycle

Date: 2026-12-09. The roadmap's data gate (200 curated pairs) is stuck at 0.

## Root cause (measured)

- `insert_preference_pair` had no callers; the curator ran only from a manual
  CLI export. Fixed in bfdf831 (run-loop capture) — and it still produced 0
  pairs, which exposed the deeper flaw:
- `PreferenceCurator._from_episodes` groups episodes by `episode.signature`,
  and the signature is the **outcome** (`run:verified_success`,
  `run:failed:unknown` — verified by dumping all 44 episodes). Every bucket is
  therefore all-success or all-failure; the success/failure zip is empty by
  construction. And even if it fired, the paired text is a status label
  ("COMPLETED run: 1 completed, 0 failed") — no training signal.

## Intent

Preference pairs must carry real work product: the same task, attempted twice,
one attempt rejected with reasons and one accepted. The kit already produces
exactly this raw material on every reworked task — it just throws it away.

## The fix

In the supervisor's task loop, on a `REQUEST_REWORK`/reject decision, keep the
rejected attempt's normalized handoff in memory (per run+task; no schema
change — the supervisor instance owns the run's lifetime). When the task is
later ACCEPTED **and** rejected attempts exist, build pairs:

- `chosen` = the accepted handoff (objective, delivered files, test results)
- `rejected` = each earlier rejected handoff for that task, one pair each
- `evidence` = (run_id, task_id, attempt markers); `target` = the task role
- bounded content (clip); fail-soft; kill switch `ORCHESTRATOR_PREFERENCE_CAPTURE`
  (already exists, default on)

The existing curator/experience.py capture stays as-is (inert but harmless);
this run-loop path is the real source. The CLI export keeps working — it will
export whatever the store holds.

## Non-goals

- No new tables, no state.db schema change (in-memory per-run rejected attempts)
- No pairing across runs (a different task's output is not a valid rejection)
- No weakening of QA/audit decisions — pairs are evidence, never gates

## Tests (before implementation)

- Pure builder: accepted + one rejected handoff → exactly 1 pair, content
  bounded, evidence correct; accepted + zero rejected → no pairs
- Supervisor E2E (mock backend): task rejected once then accepted → 1 pair in
  the learning DB; task accepted first try → 0 pairs; kill switch off → 0 pairs
- Fail-soft: a broken learning store never changes the run outcome
// Node test suite for the approval dashboard logic and rendering.
// Run with: node --test frontend/src/features/approvals/
//
// Angle brackets are built from char codes so the expectations stay literal
// and cannot be confused with real markup.

import test from "node:test";
import assert from "node:assert/strict";

import {
  buildQuery,
  confirmationPhrase,
  decisionAvailability,
  escapeHtml,
  filterApprovals,
  formatAge,
  normalizeListResponse,
  operationSummary,
  pagination,
  parseApiError,
  requiresExplicitConfirmation,
  riskClass,
  shortId,
  sortApprovals,
  statusClass,
} from "./logic.mjs";

import {
  renderDetails,
  renderEmpty,
  renderHistory,
  renderLoading,
  renderQueue,
} from "./render.mjs";

const LT = String.fromCharCode(60);
const GT = String.fromCharCode(62);
const AMP = String.fromCharCode(38);
const QUOT = String.fromCharCode(34);

const RAW_IMG = `${LT}img src=x onerror=${QUOT}alert(1)${QUOT}${GT}`;
const ESCAPED_IMG = `${AMP}lt;img src=x onerror=${AMP}quot;alert(1)${AMP}quot;${AMP}gt;`;
const RAW_SCRIPT = `${LT}script${GT}alert(1)${LT}/script${GT}`;
const ESCAPED_SCRIPT = `${AMP}lt;script${AMP}gt;alert(1)${AMP}lt;/script${AMP}gt;`;

const SAMPLE = [
  {
    approval_id: "APR-20261129T120000Z-ABCDEF1234",
    run_id: "TASK-1",
    task_id: "T1",
    requesting_agent: "system_architect",
    approval_type: "file_modification",
    description: "Change shared contract",
    requested_action: { action: "file.modify", target: "src/types/index.ts", category: "file" },
    risk_level: "high",
    status: "PENDING",
    created_at: "2026-11-29T12:00:00+00:00",
    expires_at: "2026-11-29T12:30:00+00:00",
    policy_key: "shared_contract_change",
    decision: null,
  },
  {
    approval_id: "APR-20261129T130000Z-ZZZZZ99999",
    run_id: "TASK-2",
    task_id: "T2",
    requesting_agent: "backend_engineer",
    approval_type: "dependency_install",
    description: "Install package",
    requested_action: { action: "dependency.install", target: "pip install requests" },
    risk_level: "medium",
    status: "REJECTED",
    created_at: "2026-11-29T13:00:00+00:00",
    expires_at: "2026-11-29T13:30:00+00:00",
    policy_key: "installing_dependencies",
    decision: {
      decision: "REJECTED",
      actor: "alice",
      actor_role: "approver",
      decided_at: "2026-11-29T13:10:00+00:00",
      reason: "not needed",
    },
  },
];

test("escapeHtml neutralises markup", () => {
  assert.equal(escapeHtml(RAW_IMG), ESCAPED_IMG);
  assert.equal(escapeHtml("a & b"), `a ${AMP}amp; b`);
  assert.equal(escapeHtml(RAW_SCRIPT), ESCAPED_SCRIPT);
});

test("status and risk classes map to known buckets", () => {
  assert.match(statusClass("PENDING"), /status-pending/);
  assert.match(statusClass("approved"), /status-approved/);
  assert.match(statusClass("EXPIRED"), /status-expired/);
  assert.match(riskClass("critical"), /risk-critical/);
  assert.match(riskClass("nonsense"), /risk-unknown/);
});

test("operationSummary renders action, category and target", () => {
  assert.equal(
    operationSummary({ action: "file.modify", target: "src/types/index.ts", category: "file" }),
    "file: file.modify → src/types/index.ts",
  );
  assert.equal(operationSummary(null), "unspecified operation");
});

test("filterApprovals matches status, run and free text", () => {
  assert.equal(filterApprovals(SAMPLE, { status: "PENDING" }).length, 1);
  assert.equal(filterApprovals(SAMPLE, { runId: "TASK-2" }).length, 1);
  assert.equal(filterApprovals(SAMPLE, { search: "architect" }).length, 1);
  assert.equal(filterApprovals(SAMPLE, { search: "nothing-here" }).length, 0);
});

test("sortApprovals orders by created_at", () => {
  const ascending = sortApprovals(SAMPLE, "asc").map((item) => item.run_id);
  const descending = sortApprovals(SAMPLE, "desc").map((item) => item.run_id);
  assert.deepEqual(ascending, ["TASK-1", "TASK-2"]);
  assert.deepEqual(descending, ["TASK-2", "TASK-1"]);
});

test("high and critical approvals require explicit confirmation", () => {
  assert.equal(requiresExplicitConfirmation(SAMPLE[0]), true);
  assert.equal(requiresExplicitConfirmation(SAMPLE[1]), false);
  assert.equal(confirmationPhrase(SAMPLE[0]), "APPROVE");
  assert.match(confirmationPhrase({ ...SAMPLE[0], risk_level: "critical" }), /^APPROVE /);
});

test("an agent cannot decide its own request", () => {
  const availability = decisionAvailability(SAMPLE[0], {
    canDecide: true,
    actor: "system_architect",
  });
  assert.equal(availability.approve, false);
  assert.match(availability.reason, /cannot decide its own request/);

  const other = decisionAvailability(SAMPLE[0], { canDecide: true, actor: "alice" });
  assert.equal(other.approve, true);
  assert.equal(other.reject, true);
  assert.equal(other.requestChanges, true);
});

test("decided requests expose no decision actions", () => {
  const availability = decisionAvailability(SAMPLE[1], { canDecide: true, actor: "alice" });
  assert.equal(availability.approve, false);
  assert.match(availability.reason, /REJECTED/);
});

test("pagination reports page bounds", () => {
  const info = pagination(120, 50, 50);
  assert.equal(info.page, 2);
  assert.equal(info.pages, 3);
  assert.equal(info.hasPrevious, true);
  assert.equal(info.hasNext, true);
  assert.equal(info.nextOffset, 100);
  assert.equal(info.previousOffset, 0);
});

test("buildQuery skips empty values", () => {
  assert.equal(buildQuery({ status: "PENDING", run_id: "", limit: 10 }), "?status=PENDING&limit=10");
  assert.equal(buildQuery({}), "");
});

test("parseApiError extracts the API error envelope", () => {
  const parsed = parseApiError({ error: { code: "conflict", message: "already decided" } });
  assert.equal(parsed.code, "conflict");
  assert.equal(parsed.message, "already decided");
  assert.equal(parseApiError(null, "fallback").message, "fallback");
});

test("normalizeListResponse tolerates partial payloads", () => {
  const normalized = normalizeListResponse({ items: [1, 2], total: 2, limit: 10, offset: 0 });
  assert.equal(normalized.items.length, 2);
  assert.equal(normalized.total, 2);
  assert.equal(normalized.hasMore, false);
  assert.deepEqual(normalizeListResponse(null).items, []);
});

test("formatAge and shortId produce readable values", () => {
  const now = Date.parse("2026-11-29T12:05:00Z");
  assert.equal(formatAge("2026-11-29T12:00:00Z", now), "5m 0s ago");
  assert.equal(formatAge(null, now), "-");
  assert.ok(shortId(SAMPLE[0].approval_id).length < SAMPLE[0].approval_id.length);
});

test("queue rendering escapes API supplied content", () => {
  const hostile = [
    {
      ...SAMPLE[0],
      description: RAW_SCRIPT,
      requested_action: { action: "file.modify", target: `${LT}img onerror=1${GT}` },
    },
  ];
  const html = renderQueue(hostile, SAMPLE[0].approval_id);
  assert.ok(!html.includes(RAW_SCRIPT));
  assert.ok(!html.includes(`${LT}script${GT}`));
  assert.ok(html.includes(`${AMP}lt;img onerror=1${AMP}gt;`));
});

test("detail rendering includes context, audit and actions", () => {
  const html = renderDetails(
    SAMPLE[0],
    [
      {
        ts: "2026-11-29T12:00:00Z",
        event: "APPROVAL_REQUESTED",
        actor: "system_architect",
        message: "requested",
      },
    ],
    { approve: true, reject: true, cancel: true, requestChanges: true, reason: "" },
  );
  assert.ok(html.includes(SAMPLE[0].approval_id));
  assert.ok(html.includes("APPROVAL_REQUESTED"));
  assert.ok(html.includes(`data-action=${QUOT}approve${QUOT}`));
  assert.ok(html.includes("src/types/index.ts"));
});

test("history rendering shows the decision maker", () => {
  const html = renderHistory([SAMPLE[1]]);
  assert.ok(html.includes("alice"));
  assert.ok(html.includes("REJECTED"));
});

test("loading, empty and error states are renderable", () => {
  assert.ok(renderLoading("Loading").includes("Loading"));
  assert.ok(renderEmpty("none", "hint").includes("hint"));
});

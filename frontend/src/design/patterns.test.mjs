// Tests for the reusable UI patterns. Run with: node --test frontend/src/design/

import test from "node:test";
import assert from "node:assert/strict";

import {
  badge,
  buttonRow,
  escapeHtml,
  keyValueGrid,
  panel,
  riskBadge,
  riskVariant,
  statusBadge,
  statusVariant,
} from "./patterns.mjs";

// Entities are built from char codes so the expectations cannot be confused
// with markup.
const AMP = String.fromCharCode(38) + "amp;";
const LT = String.fromCharCode(38) + "lt;";
const GT = String.fromCharCode(38) + "gt;";

test("escapeHtml neutralises markup and quotes", () => {
  const text = `<script>alert("x") & 'y'</script>`;
  const expected = `${LT}script${GT}alert(${String.fromCharCode(38)}quot;x${String.fromCharCode(
    38
  )}quot;) ${AMP} ${String.fromCharCode(38)}#39;y${String.fromCharCode(38)}#39;${LT}/script${GT}`;
  assert.equal(escapeHtml(text), expected);
  assert.equal(escapeHtml(null), "");
  assert.equal(escapeHtml(42), "42");
});

test("badge composes the variant class and escapes its inputs", () => {
  assert.equal(
    badge("PENDING", "status-pending"),
    '<span class="badge status-pending">PENDING</span>'
  );
  assert.equal(
    badge("<b>", "status-ok", { title: `a"b` }),
    `<span class="badge status-ok" title="a${String.fromCharCode(38)}quot;b">${LT}b${GT}</span>`
  );
  assert.equal(badge(undefined, "risk-low"), '<span class="badge risk-low">unknown</span>');
});

test("panel renders head, body and foot only when present", () => {
  const bare = panel({ body: "x" });
  assert.ok(bare.startsWith('<section class="panel">'));
  assert.ok(bare.includes('<div class="panel-body">x</div>'));
  assert.ok(!bare.includes("panel-head"));
  const full = panel({ title: "Queue", tools: "<b>t</b>", body: "rows", foot: "pager", id: "q" });
  assert.ok(full.includes('id="q"'));
  assert.ok(full.includes("<h3>Queue</h3>"));
  assert.ok(full.includes('<div class="panel-tools"><b>t</b></div>'));
  assert.ok(full.includes("<footer class=\"panel-foot\">pager</footer>"));
});

test("buttonRow keeps order and marks disabled entries", () => {
  const html = buttonRow([
    { label: "Approve", action: "approve", variant: "button-approve" },
    { label: "Reject", action: "reject", variant: "button-reject", disabled: true, title: "no" },
  ]);
  assert.ok(html.indexOf("Approve") < html.indexOf("Reject"), "buttons render in order");
  assert.ok(html.includes('data-action="approve"'));
  assert.ok(html.includes("disabled"));
  assert.ok(html.includes('title="no"'));
  assert.equal(buttonRow([]), '<div class="button-row"></div>');
});

test("keyValueGrid marks mono values and defaults to a dash", () => {
  const html = keyValueGrid([
    { label: "Run", value: "R-1", mono: true },
    { label: "Task", value: "" },
  ]);
  assert.ok(html.includes('<dd class="mono">R-1</dd>'));
  assert.ok(html.includes("<dd class=\"\">-</dd>"));
});

test("status and risk vocabulary maps known values and falls back", () => {
  assert.equal(statusVariant("pending"), "status-pending");
  assert.equal(statusVariant("APPROVED"), "status-approved");
  assert.equal(statusVariant("expired"), "status-expired");
  assert.equal(statusVariant("nonsense"), "status-unknown");
  assert.equal(riskVariant("critical"), "risk-critical");
  assert.equal(riskVariant("moderate"), "risk-medium");
  assert.equal(riskVariant("nonsense"), "risk-unknown");
  assert.equal(statusBadge("pending"), '<span class="badge status-pending">PENDING</span>');
  // risk pills keep the lowercase vocabulary; status pills are uppercase.
  assert.equal(riskBadge("HIGH"), '<span class="badge risk-high">high</span>');
  assert.equal(
    statusBadge(undefined),
    '<span class="badge status-unknown">UNKNOWN</span>'
  );
});
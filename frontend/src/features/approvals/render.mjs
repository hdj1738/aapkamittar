// Rendering helpers for the approval dashboard. Pure string builders.

import {
  escapeHtml,
  formatAge,
  formatDateTime,
  operationSummary,
  riskClass,
  shortId,
  statusClass,
} from "./logic.mjs";

export function renderLoading(message = "Loading approvals…") {
  return `<div class="state-block state-loading" role="status"><span class="spinner" aria-hidden="true"></span><p>${escapeHtml(message)}</p></div>`;
}

export function renderError(message, detail = "") {
  return `<div class="state-block state-error" role="alert">
    <h3>Request failed</h3>
    <p>${escapeHtml(message)}</p>
    ${detail ? `<pre class="state-detail">${escapeHtml(detail)}</pre>` : ""}
  </div>`;
}

export function renderEmpty(title, hint) {
  return `<div class="state-block state-empty">
    <h3>${escapeHtml(title)}</h3>
    <p>${escapeHtml(hint)}</p>
  </div>`;
}

export function renderQueue(items, selectedId = "") {
  if (!items.length) {
    return renderEmpty(
      "No approval requests",
      "Requests appear here as soon as an agent asks for human authorization.",
    );
  }
  const rows = items
    .map((item) => {
      const selected = item.approval_id === selectedId ? " is-selected" : "";
      return `<tr class="queue-row${selected}" data-approval-id="${escapeHtml(item.approval_id)}" tabindex="0" aria-selected="${item.approval_id === selectedId}">
        <td class="cell-id"><span class="mono">${escapeHtml(shortId(item.approval_id))}</span></td>
        <td class="cell-run"><span class="mono">${escapeHtml(item.run_id || "-")}</span></td>
        <td>${escapeHtml(item.requesting_agent || "-")}</td>
        <td class="cell-operation" title="${escapeHtml(operationSummary(item.requested_action))}">${escapeHtml(operationSummary(item.requested_action))}</td>
        <td><span class="${riskClass(item.risk_level)}">${escapeHtml(item.risk_level || "unknown")}</span></td>
        <td class="cell-age">${escapeHtml(formatAge(item.created_at))}</td>
        <td><span class="${statusClass(item.status)}">${escapeHtml(item.status || "UNKNOWN")}</span></td>
      </tr>`;
    })
    .join("");
  return `<table class="queue-table">
    <thead><tr>
      <th>Approval</th><th>Run</th><th>Agent</th><th>Operation</th>
      <th>Risk</th><th>Submitted</th><th>Status</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

export function renderHistory(items) {
  if (!items.length) {
    return renderEmpty("No decision history", "Approved, rejected, cancelled and expired requests are listed here.");
  }
  const rows = items
    .map((item) => {
      const decision = item.decision || {};
      return `<tr>
        <td class="cell-id"><span class="mono">${escapeHtml(shortId(item.approval_id))}</span></td>
        <td class="cell-run"><span class="mono">${escapeHtml(item.run_id || "-")}</span></td>
        <td>${escapeHtml(item.requesting_agent || "-")}</td>
        <td class="cell-operation">${escapeHtml(operationSummary(item.requested_action))}</td>
        <td><span class="${statusClass(item.status)}">${escapeHtml(item.status || "-")}</span></td>
        <td>${escapeHtml(decision.actor || "system")}</td>
        <td class="cell-age">${escapeHtml(formatDateTime(decision.decided_at))}</td>
      </tr>`;
    })
    .join("");
  return `<table class="queue-table">
    <thead><tr>
      <th>Approval</th><th>Run</th><th>Agent</th><th>Operation</th>
      <th>Status</th><th>Decided by</th><th>Decided at</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

export function renderAudit(audit) {
  if (!Array.isArray(audit) || !audit.length) {
    return `<p class="muted">No audit records.</p>`;
  }
  const items = audit
    .map(
      (entry) => `<li class="audit-entry">
        <span class="audit-event">${escapeHtml(entry.event)}</span>
        <span class="audit-time mono">${escapeHtml(formatDateTime(entry.ts))}</span>
        <span class="audit-actor">${escapeHtml(entry.actor || "system")}</span>
        <span class="audit-message">${escapeHtml(entry.message || "")}</span>
      </li>`,
    )
    .join("");
  return `<ol class="audit-list">${items}</ol>`;
}

export function renderDetails(approval, audit, availability) {
  if (!approval) {
    return renderEmpty("Select an approval", "Choose a request from the queue to inspect its context and decide.");
  }
  const decision = approval.decision;
  const decisionBlock = decision
    ? `<div class="decision-card">
        <span class="${statusClass(approval.status)}">${escapeHtml(decision.decision)}</span>
        <p>by <strong>${escapeHtml(decision.actor)}</strong> (${escapeHtml(decision.actor_role)}) at ${escapeHtml(formatDateTime(decision.decided_at))}</p>
        ${decision.reason ? `<p class="muted">${escapeHtml(decision.reason)}</p>` : ""}
      </div>`
    : `<div class="decision-card decision-card-empty"><span class="${statusClass(approval.status)}">${escapeHtml(approval.status)}</span><p class="muted">No decision recorded yet.</p></div>`;

  const disabled = availability.approve ? "" : " disabled";
  const disabledTitle = availability.reason ? ` title="${escapeHtml(availability.reason)}"` : "";
  const riskNote = approval.context?.escalation?.explanation
    ? `<p class="risk-note">${escapeHtml(approval.context.escalation.explanation)}</p>`
    : "";

  return `<div class="details">
    <header class="details-header">
      <div>
        <h2 class="mono">${escapeHtml(approval.approval_id)}</h2>
        <p class="muted">${escapeHtml(approval.approval_type)} · submitted ${escapeHtml(formatDateTime(approval.created_at))}</p>
      </div>
      <div class="details-badges">
        <span class="${statusClass(approval.status)}">${escapeHtml(approval.status)}</span>
        <span class="${riskClass(approval.risk_level)}">${escapeHtml(approval.risk_level)}</span>
      </div>
    </header>

    <dl class="detail-grid">
      <div><dt>Run</dt><dd class="mono">${escapeHtml(approval.run_id || "-")}</dd></div>
      <div><dt>Task</dt><dd class="mono">${escapeHtml(approval.task_id || "-")}</dd></div>
      <div><dt>Requesting agent</dt><dd>${escapeHtml(approval.requesting_agent || "-")}</dd></div>
      <div><dt>Policy</dt><dd>${escapeHtml(approval.policy_key || "-")}</dd></div>
      <div><dt>Expires</dt><dd>${escapeHtml(formatDateTime(approval.expires_at))}</dd></div>
    </dl>

    <section class="detail-section">
      <h3>Why approval is required</h3>
      <p>${escapeHtml(approval.description || "No description supplied.")}</p>
      ${riskNote}
    </section>

    <section class="detail-section">
      <h3>Requested action</h3>
      <pre class="code-block">${escapeHtml(JSON.stringify(approval.requested_action ?? {}, null, 2))}</pre>
    </section>

    ${
      approval.context && Object.keys(approval.context).length
        ? `<section class="detail-section"><h3>Context</h3><pre class="code-block">${escapeHtml(JSON.stringify(approval.context, null, 2))}</pre></section>`
        : ""
    }

    <section class="detail-section">
      <h3>Decision</h3>
      ${decisionBlock}
    </section>

    <section class="detail-section">
      <h3>Audit trail</h3>
      ${renderAudit(audit)}
    </section>

    <section class="detail-section decision-actions">
      <h3>Actions</h3>
      ${availability.reason ? `<p class="muted">${escapeHtml(availability.reason)}</p>` : ""}
      <div class="button-row">
        <button class="button button-approve" data-action="approve"${disabled}${disabledTitle}>Approve</button>
        <button class="button button-reject" data-action="reject"${disabled}${disabledTitle}>Reject</button>
        <button class="button button-changes" data-action="request-changes"${disabled}${disabledTitle}>Request clarification</button>
        <button class="button button-cancel" data-action="cancel"${availability.cancel ? "" : " disabled"}>Cancel</button>
      </div>
    </section>
  </div>`;
}

export function renderStatusLine({ connected, actor, baseUrl, count }) {
  const state = connected ? "connected" : "disconnected";
  return `<span class="conn conn-${state}"><span class="dot" aria-hidden="true"></span>${state}</span>
    <span class="muted">${escapeHtml(actor || "no actor")}</span>
    <span class="muted mono">${escapeHtml(baseUrl || "same origin")}</span>
    <span class="muted">${escapeHtml(String(count ?? 0))} request(s)</span>`;
}

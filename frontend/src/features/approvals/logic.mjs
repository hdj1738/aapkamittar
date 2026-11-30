// Pure helpers for the approval dashboard. No DOM, no network, no mock data.

const RISK_RANK = { low: 0, medium: 1, high: 2, critical: 3 };

export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function shortId(value) {
  const text = String(value ?? "");
  if (text.length <= 18) return text;
  return `${text.slice(0, 10)}…${text.slice(-5)}`;
}

export function formatAge(iso, now = Date.now()) {
  if (!iso) return "-";
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return "-";
  const seconds = Math.max(0, Math.floor((now - then) / 1000));
  if (seconds < 1) return "just now";
  if (seconds < 60) return `${seconds}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${seconds % 60}s ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m ago`;
  return `${Math.floor(seconds / 86400)}d ago`;
}

export function formatDateTime(iso) {
  if (!iso) return "-";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "-";
  return date.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function statusClass(status) {
  switch (String(status ?? "").toUpperCase()) {
    case "PENDING":
      return "status status-pending";
    case "APPROVED":
      return "status status-approved";
    case "REJECTED":
      return "status status-rejected";
    case "CANCELLED":
      return "status status-cancelled";
    case "EXPIRED":
      return "status status-expired";
    default:
      return "status status-unknown";
  }
}

export function riskClass(risk) {
  const key = String(risk ?? "").toLowerCase();
  return `risk risk-${Object.hasOwn(RISK_RANK, key) ? key : "unknown"}`;
}

export function riskRank(risk) {
  return RISK_RANK[String(risk ?? "").toLowerCase()] ?? -1;
}

export function operationSummary(action) {
  if (!action || typeof action !== "object") return "unspecified operation";
  const name = action.action || action.operation || action.declared_action || "operation";
  const target = action.target || action.path || "";
  const category = action.category ? `${action.category}: ` : "";
  return `${category}${name}${target ? ` → ${target}` : ""}`;
}

export function filterApprovals(items, { status = "", search = "", runId = "" } = {}) {
  const needle = String(search ?? "").trim().toLowerCase();
  return (Array.isArray(items) ? items : []).filter((item) => {
    if (status && String(item.status).toUpperCase() !== String(status).toUpperCase()) {
      return false;
    }
    if (runId && String(item.run_id) !== String(runId)) return false;
    if (!needle) return true;
    const haystack = [
      item.approval_id,
      item.run_id,
      item.task_id,
      item.requesting_agent,
      item.approval_type,
      item.description,
      operationSummary(item.requested_action),
    ]
      .join(" ")
      .toLowerCase();
    return haystack.includes(needle);
  });
}

export function sortApprovals(items, order = "desc") {
  const direction = String(order).toLowerCase() === "asc" ? 1 : -1;
  return [...(Array.isArray(items) ? items : [])].sort((left, right) => {
    const a = Date.parse(left.created_at) || 0;
    const b = Date.parse(right.created_at) || 0;
    if (a === b) return String(left.approval_id).localeCompare(String(right.approval_id)) * direction;
    return (a - b) * direction;
  });
}

export function requiresExplicitConfirmation(approval) {
  return riskRank(approval?.risk_level) >= RISK_RANK.high;
}

export function confirmationPhrase(approval) {
  if (riskRank(approval?.risk_level) >= RISK_RANK.critical) {
    return `APPROVE ${shortId(approval?.approval_id)}`;
  }
  return "APPROVE";
}

export function decisionAvailability(approval, { canDecide = true, actor = "" } = {}) {
  const status = String(approval?.status ?? "").toUpperCase();
  const pending = status === "PENDING";
  const selfRequest = actor && actor === approval?.requesting_agent;
  const allowed = pending && canDecide && !selfRequest;
  let reason = "";
  if (!pending) reason = `request is ${status || "not pending"}`;
  else if (selfRequest) reason = "an agent cannot decide its own request";
  else if (!canDecide) reason = "this session does not have the approver token";
  return {
    approve: allowed,
    reject: allowed,
    cancel: pending && (canDecide || actor === approval?.requesting_agent),
    requestChanges: allowed,
    reason,
  };
}

export function pagination(total, limit, offset) {
  const safeTotal = Math.max(0, Number(total) || 0);
  const safeLimit = Math.max(1, Number(limit) || 50);
  const safeOffset = Math.max(0, Number(offset) || 0);
  const page = Math.floor(safeOffset / safeLimit) + 1;
  const pages = Math.max(1, Math.ceil(safeTotal / safeLimit));
  return {
    total: safeTotal,
    limit: safeLimit,
    offset: safeOffset,
    page,
    pages,
    hasPrevious: safeOffset > 0,
    hasNext: safeOffset + safeLimit < safeTotal,
    nextOffset: Math.min(safeTotal, safeOffset + safeLimit),
    previousOffset: Math.max(0, safeOffset - safeLimit),
  };
}

export function buildQuery(params = {}) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    query.set(key, String(value));
  }
  const text = query.toString();
  return text ? `?${text}` : "";
}

export function parseApiError(payload, fallback = "request failed") {
  if (payload && typeof payload === "object" && payload.error) {
    return {
      code: payload.error.code || "error",
      message: payload.error.message || fallback,
      details: payload.error.details || {},
    };
  }
  return { code: "error", message: fallback, details: {} };
}

export function normalizeListResponse(payload) {
  if (!payload || typeof payload !== "object") {
    return { items: [], total: 0, limit: 50, offset: 0, hasMore: false };
  }
  return {
    items: Array.isArray(payload.items) ? payload.items : [],
    total: Number(payload.total) || 0,
    limit: Number(payload.limit) || 50,
    offset: Number(payload.offset) || 0,
    hasMore: Boolean(payload.has_more),
  };
}

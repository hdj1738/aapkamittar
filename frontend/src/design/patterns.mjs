// Model-independent UI patterns for CAT interfaces.
//
// These are the recurring shapes CAT's surfaces hand-wrote before this module
// existed: status pills, panels, button rows and key/value grids. They emit
// plain markup against the design tokens (frontend/src/design/tokens.css), so
// any surface — the approval control plane, the dashboard, the observer, a
// generated website — renders identically from one implementation.
//
// The design layer is deliberately dependency-free: it does not import from
// any feature, so features can depend on it and it on nothing. That is why a
// local escapeHtml lives here rather than being imported from a feature.

// HTML entities, built from char codes so no literal entity sequence can be
// mangled by tooling on the way in.
const AMP = String.fromCharCode(38) + "amp;";
const LT = String.fromCharCode(38) + "lt;";
const GT = String.fromCharCode(38) + "gt;";
const QUOT = String.fromCharCode(38) + "quot;";
const APOS = String.fromCharCode(38) + "#39;";

/** Escape text for HTML text nodes and quoted attribute values. */
export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", AMP)
    .replaceAll("<", LT)
    .replaceAll(">", GT)
    .replaceAll('"', QUOT)
    .replaceAll("'", APOS);
}

/**
 * A status/risk pill. `variant` is the caller's class (e.g. statusClass(...));
 * the pill's colour, radius and type come from the tokens, not from inline
 * styles, so a re-themed surface needs no change here.
 */
export function badge(label, variant, options = {}) {
  const className = `badge ${variant}`.trim();
  const text = escapeHtml(label ?? "unknown");
  const title = options.title ? ` title="${escapeHtml(options.title)}"` : "";
  const aria = options.srLabel ? ` aria-label="${escapeHtml(options.srLabel)}"` : "";
  return `<span class="${className}"${title}${aria}>${text}</span>`;
}

/** A titled panel: head (title + tools), body, optional foot. */
export function panel({ title = "", tools = "", body = "", foot = "", id = "" } = {}) {
  const head =
    title || tools
      ? `<header class="panel-head"><h3>${escapeHtml(title)}</h3>${
          tools ? `<div class="panel-tools">${tools}</div>` : ""
        }</header>`
      : "";
  const footer = foot ? `<footer class="panel-foot">${foot}</footer>` : "";
  const idAttr = id ? ` id="${escapeHtml(id)}"` : "";
  return `<section class="panel"${idAttr}>${head}<div class="panel-body">${body}</div>${footer}</section>`;
}

/** A row of buttons, in order; `disabled` entries keep their title. */
export function buttonRow(buttons = []) {
  const items = buttons
    .map((button) => {
      const className = `button ${button.variant || ""}`.trim();
      const disabled = button.disabled ? " disabled" : "";
      const title = button.title ? ` title="${escapeHtml(button.title)}"` : "";
      return `<button class="${className}" type="button" data-action="${escapeHtml(
        button.action || ""
      )}"${disabled}${title}>${escapeHtml(button.label || "")}</button>`;
    })
    .join("");
  return `<div class="button-row">${items}</div>`;
}

/** A definition grid of key/value pairs (mono values optional). */
export function keyValueGrid(entries = []) {
  const items = entries
    .map((entry) => {
      const valueClass = entry.mono ? "mono" : "";
      const raw = entry.value;
      const missing =
        raw === undefined || raw === null || String(raw).trim() === "";
      return `<div><dt>${escapeHtml(entry.label)}</dt><dd class="${valueClass}">${escapeHtml(
        missing ? "-" : raw
      )}</dd></div>`;
    })
    .join("");
  return `<dl class="detail-grid">${items}</dl>`;
}

/**
 * Variant helpers for the pill vocabulary CAT uses across surfaces: approval
 * status and risk level. Keeping the mapping in the design layer means the
 * dashboard, the observer and any generated UI agree on what "pending" looks
 * like.
 */
const STATUS_VARIANTS = {
  PENDING: "status-pending",
  APPROVED: "status-approved",
  REJECTED: "status-rejected",
  CANCELLED: "status-cancelled",
  EXPIRED: "status-expired",
  CHANGES_REQUESTED: "status-cancelled",
  UNKNOWN: "status-unknown",
};

const RISK_VARIANTS = {
  low: "risk-low",
  moderate: "risk-medium",
  high: "risk-high",
  critical: "risk-critical",
};

export function statusVariant(status) {
  return STATUS_VARIANTS[String(status || "").toUpperCase()] || STATUS_VARIANTS.UNKNOWN;
}

export function riskVariant(risk) {
  return RISK_VARIANTS[String(risk || "").toLowerCase()] || "risk-unknown";
}

export function statusBadge(status) {
  return badge(String(status || "UNKNOWN").toUpperCase(), statusVariant(status));
}

export function riskBadge(risk) {
  return badge(String(risk || "unknown").toLowerCase(), riskVariant(risk));
}
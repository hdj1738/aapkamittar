// Approval dashboard controller. Talks to the real HITL HTTP API only.

import { ApprovalsApi, ApiError } from "./api.mjs";
import {
  confirmationPhrase,
  decisionAvailability,
  escapeHtml,
  filterApprovals,
  pagination,
  requiresExplicitConfirmation,
  sortApprovals,
} from "./logic.mjs";
import {
  renderDetails,
  renderEmpty,
  renderError,
  renderHistory,
  renderLoading,
  renderQueue,
  renderStatusLine,
} from "./render.mjs";

const STORAGE = {
  token: "aapkamittar.hitl.token",
  actor: "aapkamittar.hitl.actor",
  baseUrl: "aapkamittar.hitl.baseUrl",
};

const state = {
  api: null,
  view: "pending",
  items: [],
  total: 0,
  limit: 50,
  offset: 0,
  search: "",
  selected: null,
  audit: [],
  connected: false,
  loading: false,
  error: null,
  pendingAction: null,
  timer: null,
};

const el = {};

function cacheElements() {
  for (const id of [
    "conn-bar",
    "status-line",
    "queue",
    "details",
    "search",
    "error-banner",
    "view-pending",
    "view-all",
    "view-history",
    "refresh-btn",
    "auto-refresh",
    "token-input",
    "actor-input",
    "base-input",
    "connect-btn",
    "disconnect-btn",
    "modal",
    "modal-title",
    "modal-body",
    "modal-confirm",
    "modal-cancel",
    "modal-close",
    "page-info",
    "page-prev",
    "page-next",
  ]) {
    el[id] = document.getElementById(id);
  }
}

function readSession() {
  const token = sessionStorage.getItem(STORAGE.token) || "";
  const actor = sessionStorage.getItem(STORAGE.actor) || "";
  const baseUrl = sessionStorage.getItem(STORAGE.baseUrl) || "";
  el["token-input"].value = token;
  el["actor-input"].value = actor;
  el["base-input"].value = baseUrl;
  return { token, actor, baseUrl };
}

function writeSession() {
  const token = el["token-input"].value.trim();
  const actor = el["actor-input"].value.trim();
  const baseUrl = el["base-input"].value.trim();
  sessionStorage.setItem(STORAGE.token, token);
  sessionStorage.setItem(STORAGE.actor, actor);
  sessionStorage.setItem(STORAGE.baseUrl, baseUrl);
  return { token, actor, baseUrl };
}

function setError(message) {
  state.error = message;
  renderErrorBanner();
}

function clearError() {
  state.error = null;
  renderErrorBanner();
}

function renderErrorBanner() {
  if (!state.error) {
    el["error-banner"].innerHTML = "";
    el["error-banner"].hidden = true;
    return;
  }
  el["error-banner"].hidden = false;
  el["error-banner"].innerHTML = renderError(state.error);
}

function currentApi() {
  if (!state.api) return null;
  return state.api;
}

async function connect() {
  const { token, actor, baseUrl } = writeSession();
  if (!token) {
    setError("An API token is required. Use the approver token to decide approvals.");
    return;
  }
  if (!actor) {
    setError("An actor identity is required. It is sent as the X-Actor-Id header.");
    return;
  }
  state.api = new ApprovalsApi({ baseUrl, token, actor });
  state.connected = false;
  try {
    await state.api.health();
    state.connected = true;
    clearError();
    await refresh();
    startAutoRefresh();
  } catch (error) {
    state.connected = false;
    setError(error instanceof ApiError ? error.message : String(error?.message || error));
  }
  renderStatus();
}

function disconnect() {
  state.api = null;
  state.connected = false;
  state.items = [];
  state.selected = null;
  state.audit = [];
  stopAutoRefresh();
  sessionStorage.removeItem(STORAGE.token);
  renderStatus();
  renderQueueView();
  renderDetailsView();
}

async function loadItems() {
  const api = currentApi();
  if (!api) return;
  if (state.view === "pending") {
    return api.pending({ limit: state.limit, offset: state.offset });
  }
  if (state.view === "history") {
    return api.history({ limit: state.limit, offset: state.offset });
  }
  return api.list({ limit: state.limit, offset: state.offset, order: "desc" });
}

async function refresh() {
  const api = currentApi();
  if (!api) return;
  state.loading = true;
  renderQueueView();
  try {
    const payload = await loadItems();
    state.items = Array.isArray(payload.items) ? payload.items : [];
    state.total = payload.total || 0;
    state.limit = payload.limit || state.limit;
    state.offset = payload.offset || 0;
    state.connected = true;
    clearError();
    if (state.selected) {
      const still = state.items.find((item) => item.approval_id === state.selected.approval_id);
      if (still) state.selected = still;
    }
  } catch (error) {
    state.connected = false;
    setError(error instanceof ApiError ? error.message : String(error?.message || error));
  } finally {
    state.loading = false;
    renderQueueView();
    renderDetailsView();
    renderStatus();
  }
}

async function selectApproval(approvalId) {
  const api = currentApi();
  if (!api) return;
  state.loading = true;
  renderDetailsView();
  try {
    const payload = await api.get(approvalId);
    state.selected = payload.approval;
    state.audit = Array.isArray(payload.audit) ? payload.audit : [];
    clearError();
  } catch (error) {
    setError(error instanceof ApiError ? error.message : String(error?.message || error));
  } finally {
    state.loading = false;
    renderDetailsView();
    renderQueueView();
  }
}

function renderStatus() {
  const api = currentApi();
  el["status-line"].innerHTML = renderStatusLine({
    connected: state.connected,
    actor: api?.actor || "",
    baseUrl: api?.baseUrl || "",
    count: state.total,
  });
  el["connect-btn"].disabled = state.connected;
  el["disconnect-btn"].hidden = state.connected;
}

function renderQueueView() {
  if (!state.api) {
    el["queue"].innerHTML = renderEmpty(
      "Not connected",
      "Provide an API token and actor identity to load the approval queue.",
    );
    renderPagination();
    return;
  }
  if (state.loading && !state.items.length) {
    el["queue"].innerHTML = renderLoading();
    renderPagination();
    return;
  }
  const visible = filterApprovals(sortApprovals(state.items), {
    search: state.search,
  });
  el["queue"].innerHTML =
    state.view === "history"
      ? renderHistory(visible)
      : renderQueue(visible, state.selected?.approval_id || "");
  renderPagination();
}

function renderPagination() {
  const info = pagination(state.total, state.limit, state.offset);
  el["page-info"].textContent = `Page ${info.page} of ${info.pages} · ${info.total} total`;
  el["page-prev"].disabled = !info.hasPrevious;
  el["page-next"].disabled = !info.hasNext;
  el["page-prev"].dataset.offset = String(info.previousOffset);
  el["page-next"].dataset.offset = String(info.nextOffset);
}

function renderDetailsView() {
  const api = currentApi();
  if (!api) {
    el["details"].innerHTML = renderEmpty(
      "No approval selected",
      "Connect to the API to inspect a request.",
    );
    return;
  }
  if (state.loading && !state.selected) {
    el["details"].innerHTML = renderLoading("Loading approval…");
    return;
  }
  const availability = decisionAvailability(state.selected || {}, {
    canDecide: true,
    actor: api.actor,
  });
  el["details"].innerHTML = renderDetails(state.selected, state.audit, availability);
}

function openModal(action, approval) {
  state.pendingAction = { action, approval };
  const title = {
    approve: "Approve request",
    reject: "Reject request",
    cancel: "Cancel request",
    "request-changes": "Request clarification",
  }[action] || "Decision";
  el["modal-title"].textContent = title;
  el["modal-body"].innerHTML = modalBody(action, approval);
  el["modal"].hidden = false;
  const input = el["modal-body"].querySelector("[data-role=confirmation]");
  if (input) input.focus();
}

function modalBody(action, approval) {
  const summary = `
    <p class="muted">${escapeHtml(approval.approval_id)} · ${escapeHtml(approval.requesting_agent)}</p>
    <p>${escapeHtml(approval.description || "")}</p>`;
  if (action === "request-changes") {
    return `${summary}
      <label class="field"><span>Message to the requesting agent</span>
        <textarea data-role="message" rows="4" placeholder="What needs to change before you approve this?"></textarea>
      </label>`;
  }
  const needsPhrase = requiresExplicitConfirmation(approval);
  const phrase = confirmationPhrase(approval);
  return `${summary}
    <label class="field"><span>Reason (recorded in the audit trail)</span>
      <textarea data-role="reason" rows="3" placeholder="Why are you making this decision?"></textarea>
    </label>
    ${
      needsPhrase
        ? `<label class="field"><span>Type <code>${escapeHtml(phrase)}</code> to confirm this high-impact decision</span>
             <input type="text" data-role="confirmation" autocomplete="off" spellcheck="false" />
           </label>`
        : `<p class="muted">This decision is permanent and is written to the audit trail.</p>`
    }`;
}

function closeModal() {
  state.pendingAction = null;
  el["modal"].hidden = true;
  el["modal-body"].innerHTML = "";
}

async function confirmModal() {
  const pending = state.pendingAction;
  if (!pending) return;
  const api = currentApi();
  if (!api) return;
  const { action, approval } = pending;
  const reason = el["modal-body"].querySelector("[data-role=reason]")?.value?.trim() || "";
  const message = el["modal-body"].querySelector("[data-role=message]")?.value?.trim() || "";
  const confirmation = el["modal-body"].querySelector("[data-role=confirmation]")?.value?.trim() || "";

  if (action === "request-changes" && !message) {
    setError("A clarification message is required.");
    return;
  }
  if (requiresExplicitConfirmation(approval) && confirmation !== confirmationPhrase(approval)) {
    setError(`Type "${confirmationPhrase(approval)}" exactly to confirm this decision.`);
    return;
  }
  clearError();
  el["modal-confirm"].disabled = true;
  try {
    if (action === "approve") await api.approve(approval.approval_id, { reason });
    else if (action === "reject") await api.reject(approval.approval_id, { reason });
    else if (action === "cancel") await api.cancel(approval.approval_id, { reason });
    else await api.requestChanges(approval.approval_id, { message });
    closeModal();
    await refresh();
    await selectApproval(approval.approval_id);
  } catch (error) {
    setError(error instanceof ApiError ? error.message : String(error?.message || error));
  } finally {
    el["modal-confirm"].disabled = false;
  }
}

function startAutoRefresh() {
  stopAutoRefresh();
  state.timer = window.setInterval(() => {
    if (document.visibilityState === "visible" && state.connected) refresh();
  }, 5000);
}

function stopAutoRefresh() {
  if (state.timer) {
    window.clearInterval(state.timer);
    state.timer = null;
  }
}

function bindEvents() {
  el["connect-btn"].addEventListener("click", connect);
  el["disconnect-btn"].addEventListener("click", disconnect);
  el["refresh-btn"].addEventListener("click", refresh);
  el["auto-refresh"].addEventListener("change", (event) => {
    if (event.target.checked) startAutoRefresh();
    else stopAutoRefresh();
  });

  el["view-pending"].addEventListener("click", () => {
    state.view = "pending";
    state.offset = 0;
    updateViewButtons();
    refresh();
  });
  el["view-all"].addEventListener("click", () => {
    state.view = "all";
    state.offset = 0;
    updateViewButtons();
    refresh();
  });
  el["view-history"].addEventListener("click", () => {
    state.view = "history";
    state.offset = 0;
    updateViewButtons();
    refresh();
  });

  el["search"].addEventListener("input", (event) => {
    state.search = event.target.value;
    renderQueueView();
  });

  el["queue"].addEventListener("click", (event) => {
    const row = event.target.closest("[data-approval-id]");
    if (row) selectApproval(row.dataset.approvalId);
  });
  el["queue"].addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const row = event.target.closest("[data-approval-id]");
    if (row) {
      event.preventDefault();
      selectApproval(row.dataset.approvalId);
    }
  });

  el["details"].addEventListener("click", (event) => {
    const button = event.target.closest("[data-action]");
    if (!button || !state.selected) return;
    openModal(button.dataset.action, state.selected);
  });

  el["page-prev"].addEventListener("click", () => {
    state.offset = Number(el["page-prev"].dataset.offset || 0);
    refresh();
  });
  el["page-next"].addEventListener("click", () => {
    state.offset = Number(el["page-next"].dataset.offset || 0);
    refresh();
  });

  el["modal-confirm"].addEventListener("click", confirmModal);
  el["modal-cancel"].addEventListener("click", closeModal);
  el["modal-close"].addEventListener("click", closeModal);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !el["modal"].hidden) closeModal();
  });
}

function updateViewButtons() {
  el["view-pending"].classList.toggle("is-active", state.view === "pending");
  el["view-all"].classList.toggle("is-active", state.view === "all");
  el["view-history"].classList.toggle("is-active", state.view === "history");
}

export function init() {
  cacheElements();
  readSession();
  bindEvents();
  updateViewButtons();
  renderQueueView();
  renderDetailsView();
  renderStatus();
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
}

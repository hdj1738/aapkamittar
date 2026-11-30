// Real HTTP client for the HITL approvals API. No mock records.

import { buildQuery, normalizeListResponse, parseApiError } from "./logic.mjs";

export class ApiError extends Error {
  constructor(message, { status = 0, code = "error", details = {} } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export class ApprovalsApi {
  constructor({ baseUrl = "", token = "", actor = "" } = {}) {
    this.baseUrl = String(baseUrl || "").replace(/\/+$/, "");
    this.token = token;
    this.actor = actor;
  }

  withCredentials({ token = this.token, actor = this.actor, baseUrl = this.baseUrl } = {}) {
    return new ApprovalsApi({ baseUrl, token, actor });
  }

  headers(extra = {}) {
    const headers = { Accept: "application/json", ...extra };
    if (this.token) headers.Authorization = `Bearer ${this.token}`;
    if (this.actor) headers["X-Actor-Id"] = this.actor;
    return headers;
  }

  async request(path, { method = "GET", body = undefined, signal = undefined } = {}) {
    const headers = this.headers(body === undefined ? {} : { "Content-Type": "application/json" });
    let response;
    try {
      response = await fetch(`${this.baseUrl}${path}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal,
      });
    } catch (error) {
      if (error?.name === "AbortError") throw error;
      throw new ApiError(`network error: ${error?.message || "request failed"}`, {
        code: "network_error",
      });
    }

    const text = await response.text();
    let payload = null;
    if (text) {
      try {
        payload = JSON.parse(text);
      } catch {
        payload = null;
      }
    }
    if (!response.ok) {
      const parsed = parseApiError(payload, `HTTP ${response.status}`);
      throw new ApiError(parsed.message, {
        status: response.status,
        code: parsed.code,
        details: parsed.details,
      });
    }
    return payload;
  }

  health() {
    return this.request("/health");
  }

  list({ status = "", runId = "", agent = "", limit = 50, offset = 0, order = "desc" } = {}) {
    return this.request(
      `/api/approvals${buildQuery({ status, run_id: runId, agent, limit, offset, order })}`,
    ).then(normalizeListResponse);
  }

  pending({ limit = 50, offset = 0 } = {}) {
    return this.request(`/api/approvals/pending${buildQuery({ limit, offset })}`).then(
      normalizeListResponse,
    );
  }

  history({ limit = 50, offset = 0 } = {}) {
    return this.request(`/api/approvals/history${buildQuery({ limit, offset })}`).then(
      normalizeListResponse,
    );
  }

  forRun(runId, { limit = 100, offset = 0 } = {}) {
    return this.request(
      `/api/approvals/run/${encodeURIComponent(runId)}${buildQuery({ limit, offset })}`,
    ).then(normalizeListResponse);
  }

  get(approvalId) {
    return this.request(`/api/approvals/${encodeURIComponent(approvalId)}`);
  }

  audit(approvalId) {
    return this.request(`/api/approvals/${encodeURIComponent(approvalId)}/audit`);
  }

  approve(approvalId, { reason = "", metadata = undefined } = {}) {
    return this.request(`/api/approvals/${encodeURIComponent(approvalId)}/approve`, {
      method: "POST",
      body: { reason, metadata },
    });
  }

  reject(approvalId, { reason = "", metadata = undefined } = {}) {
    return this.request(`/api/approvals/${encodeURIComponent(approvalId)}/reject`, {
      method: "POST",
      body: { reason, metadata },
    });
  }

  cancel(approvalId, { reason = "", metadata = undefined } = {}) {
    return this.request(`/api/approvals/${encodeURIComponent(approvalId)}/cancel`, {
      method: "POST",
      body: { reason, metadata },
    });
  }

  requestChanges(approvalId, { message = "", metadata = undefined } = {}) {
    return this.request(
      `/api/approvals/${encodeURIComponent(approvalId)}/request-changes`,
      { method: "POST", body: { message, metadata } },
    );
  }

  expire() {
    return this.request("/api/approvals/expire", { method: "POST", body: {} });
  }
}

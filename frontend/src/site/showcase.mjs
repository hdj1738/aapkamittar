// CAT showcase site — interactive demo for the Python multi-agent orchestration kit.
// All UI text is escaped via patterns.mjs; no raw strings touch innerHTML.
import {
  escapeHtml,
  badge,
  panel,
  buttonRow,
  keyValueGrid,
  statusBadge,
  riskBadge,
  statusVariant,
  riskVariant,
} from "../design/patterns.mjs";

const STAGES = [
  { id: "plan", label: "Plan" },
  { id: "implement", label: "Implement" },
  { id: "qa", label: "QA" },
  { id: "audit", label: "Independent audit" },
  { id: "report", label: "Report" },
];

const ROLE_SCOPES = {
  frontend_engineer: ["src/components/"],
  backend_engineer: ["src/api/"],
  system_architect: ["src/types/"],
  task_planner: [".agent_tasks/"],
  product_manager: ["docs/", ".agent_tasks/"],
  qa_engineer: ["tests/"],
  code_auditor: [],
  orchestrator: [],
};

const GOVERNANCE_PATHS = ["src/types/", "mcp_governance/manifest.json", ".clinerules/", "AGENTS.md"];

const MATRIX_ROLES = [
  "frontend_engineer",
  "backend_engineer",
  "system_architect",
  "task_planner",
  "product_manager",
  "qa_engineer",
  "code_auditor",
  "orchestrator",
];

const MATRIX_CAPS = [
  { key: "read", label: "Read" },
  { key: "create", label: "Create" },
  { key: "modify", label: "Modify" },
  { key: "delete", label: "Delete" },
  { key: "shell", label: "Shell" },
  { key: "tests", label: "Tests" },
  { key: "governance", label: "Governance write" },
];

const MATRIX_DATA = {
  frontend_engineer: { read: true, create: true, modify: true, delete: false, shell: true, tests: true, governance: false },
  backend_engineer: { read: true, create: true, modify: true, delete: false, shell: true, tests: true, governance: false },
  system_architect: { read: true, create: true, modify: true, delete: false, shell: false, tests: false, governance: "approval" },
  task_planner: { read: true, create: true, modify: true, delete: false, shell: false, tests: false, governance: false },
  product_manager: { read: true, create: true, modify: true, delete: false, shell: false, tests: false, governance: false },
  qa_engineer: { read: true, create: true, modify: true, delete: false, shell: true, tests: true, governance: false },
  code_auditor: { read: true, create: false, modify: false, delete: false, shell: false, tests: false, governance: false },
  orchestrator: { read: true, create: false, modify: false, delete: false, shell: false, tests: false, governance: false },
};

const APPROVALS = [
  { id: "A-101", agent: "qa_engineer", action: "file.create", target: "tests/new_flow.test.ts", risk: "low" },
  { id: "A-102", agent: "frontend_engineer", action: "file.modify", target: "src/components/Button.ts", risk: "moderate" },
  { id: "A-103", agent: "backend_engineer", action: "file.create", target: "src/api/users.py", risk: "high" },
];

const TIMELINE = [
  { seq: 1, time: "10:00:01", category: "planning", event: "task.submitted", agent: "orchestrator", status: "ok" },
  { seq: 2, time: "10:00:03", category: "planning", event: "phase0.validated", agent: "task_planner", status: "ok" },
  { seq: 3, time: "10:00:05", category: "governance", event: "permission.checked", agent: "orchestrator", status: "ok" },
  { seq: 4, time: "10:00:08", category: "planning", event: "plan.approved", agent: "product_manager", status: "ok" },
  { seq: 5, time: "10:00:12", category: "working", event: "implement.started", agent: "frontend_engineer", status: "pending" },
  { seq: 6, time: "10:00:14", category: "governance", event: "approval.requested", agent: "qa_engineer", status: "pending" },
  { seq: 7, time: "10:00:16", category: "working", event: "qa.ran", agent: "qa_engineer", status: "pending" },
  { seq: 8, time: "10:00:19", category: "audit", event: "independent.review", agent: "code_auditor", status: "pending" },
];

const OBSERVER_AGENTS = [
  { id: "frontend_engineer", doing: "Writing Button component unit tests" },
  { id: "qa_engineer", doing: "Running regression suite on src/api" },
  { id: "code_auditor", doing: "Reviewing phase-0 contract gate" },
];

let pipelineRunning = false;
let playbackTimer = null;
let playbackPos = 0;

// ------------------------------------------------------------------ helpers

function $id(id) {
  return document.getElementById(id);
}

function isInWorkspace(path) {
  if (!path || typeof path !== "string") return false;
  const p = path.trim();
  if (p === "") return false;
  if (p.startsWith("/") || p.startsWith("..") || p.match(/^[a-zA-Z]:/)) return false;
  return true;
}

function pathMatchesScope(path, scopes) {
  if (!scopes || scopes.length === 0) return false;
  const p = path.trim();
  return scopes.some((s) => p.startsWith(s) || p === s.slice(0, -1));
}

function isGovernancePath(path) {
  const p = path.trim();
  return GOVERNANCE_PATHS.some((g) => p.startsWith(g) || p === g.slice(0, -1));
}

function escapeAttr(value) {
  return escapeHtml(String(value));
}

// ------------------------------------------------------------------ theme toggle

function initTheme() {
  const toggle = $id("theme-toggle");
  const label = $id("theme-label") || document.querySelector(".theme-label");
  const setChecked = (checked) => {
    toggle.checked = checked;
    toggle.setAttribute("aria-checked", String(checked));
    if (label) label.textContent = checked ? "rose-noir" : "default";
    document.documentElement.dataset.theme = checked ? "rose-noir" : "";
  };

  toggle.addEventListener("change", () => setChecked(toggle.checked));
  setChecked(false);
}

// ------------------------------------------------------------------ hero pipeline

function renderPipeline() {
  const container = $id("pipeline");
  if (!container) return;
  container.innerHTML = STAGES.map((s) =>
    statusBadge(s.label, statusVariant("pending"), { title: `${escapeAttr(s.label)} — pending` })
  ).join("");
}

function setStageStatus(stageId, status) {
  const els = document.querySelectorAll("#pipeline .badge");
  let index = STAGES.findIndex((s) => s.id === stageId);
  if (index < 0) return;
  const el = els[index];
  if (!el) return;
  el.className = `badge ${statusVariant(status)}`;
  el.textContent = STAGES[index].label;
  el.setAttribute("title", `${escapeHtml(STAGES[index].label)} — ${escapeHtml(status)}`);
}

function runPipeline() {
  if (pipelineRunning) return;
  pipelineRunning = true;
  const btnRun = $id("btn-run");
  const btnReset = $id("btn-reset");
  const verdict = $id("run-verdict");
  const reportPath = $id("run-report-path");
  if (btnRun) btnRun.disabled = true;
  if (btnReset) btnReset.disabled = true;
  if (verdict) {
    verdict.className = "run-verdict";
    verdict.textContent = "";
  }
  if (reportPath) reportPath.textContent = "";

  let stageIndex = 0;
  const step = () => {
    if (stageIndex >= STAGES.length) {
      finishPipeline();
      return;
    }
    // previous stage -> completed
    if (stageIndex > 0) setStageStatus(STAGES[stageIndex - 1].id, "completed");
    // current stage -> running
    setStageStatus(STAGES[stageIndex].id, "running");
    stageIndex++;
    setTimeout(step, 700);
  };
  step();
}

function finishPipeline() {
  pipelineRunning = false;
  const last = STAGES[STAGES.length - 1].id;
  setStageStatus(last, "completed");
  const verdict = $id("run-verdict");
  const reportPath = $id("run-report-path");
  const btnRun = $id("btn-run");
  const btnReset = $id("btn-reset");
  if (verdict) {
    verdict.className = "run-verdict";
    verdict.textContent = "verified_success · 4 model calls · 0 rework";
  }
  if (reportPath) {
    reportPath.textContent = "End-of-run report: .orchestrator/reports/R-7.md";
  }
  if (btnRun) btnRun.disabled = false;
  if (btnReset) btnReset.disabled = false;
}

function resetPipeline() {
  pipelineRunning = false;
  STAGES.forEach((s) => setStageStatus(s.id, "pending"));
  const verdict = $id("run-verdict");
  const reportPath = $id("run-report-path");
  const btnRun = $id("btn-run");
  const btnReset = $id("btn-reset");
  if (verdict) {
    verdict.className = "run-verdict empty";
    verdict.textContent = "";
  }
  if (reportPath) reportPath.textContent = "";
  if (btnRun) btnRun.disabled = false;
  if (btnReset) btnReset.disabled = false;
}

function initPipeline() {
  renderPipeline();
  const btnRun = $id("btn-run");
  const btnReset = $id("btn-reset");
  if (btnRun) btnRun.addEventListener("click", runPipeline);
  if (btnReset) btnReset.addEventListener("click", resetPipeline);
}

// ------------------------------------------------------------------ governance

function initGovernance() {
  const roleSel = $id("gov-role");
  const pathInput = $id("gov-path");
  const actionSel = $id("gov-action");
  const checkBtn = $id("gov-check");
  const verdictEl = $id("gov-verdict");

  function evaluate() {
    const role = roleSel.value;
    const path = pathInput.value.trim();
    const action = actionSel.value;

    let verdict;
    let reason;

    if (!isInWorkspace(path)) {
      verdict = "DENY";
      reason = "Path escapes the workspace — deny-by-default.";
    } else if (action === "read") {
      verdict = "ALLOW";
      reason = "All roles read anywhere in-workspace.";
    } else if (isGovernancePath(path)) {
      verdict = "APPROVAL_REQUIRED";
      reason = "Governance path — write requires human approval (MCP_APPROVE_…=1).";
    } else if (ROLE_SCOPES[role] && pathMatchesScope(path, ROLE_SCOPES[role])) {
      verdict = "ALLOW";
      reason = `${role} owns ${ROLE_SCOPES[role].join(", ")}.`;
    } else {
      verdict = "DENY";
      reason = `${role} has no write scope for ${path}.`;
    }

    const pill = badge(verdict, `pill-${verdict.toLowerCase()}`, {
      title: `${verdict}: ${escapeHtml(reason)}`,
    });
    const reasonText = escapeHtml(reason);
    verdictEl.innerHTML = `<div class="gov-verdict">${pill} <span class="muted small">${reasonText}</span></div>`;
  }

  checkBtn.addEventListener("click", evaluate);
  [roleSel, pathInput, actionSel].forEach((el) => el.addEventListener("change", evaluate));
  evaluate();
}

// ------------------------------------------------------------------ human-in-the-loop approvals

function initApprovals() {
  const container = $id("approvals-list");
  if (!container) return;

  const state = APPROVALS.map((a) => ({ ...a, decided: false }));

  function render() {
    container.innerHTML = state.map((a) => {
      const meta = keyValueGrid([
        { label: "Id", value: a.id, mono: true },
        { label: "Agent", value: a.agent, mono: true },
        { label: "Action", value: a.action },
        { label: "Target", value: a.target, mono: true },
      ]);
      const pill = statusBadge(a.decided ? (a.decision === "approve" ? "APPROVED" : "REJECTED") : "PENDING");
      const risk = riskBadge(a.risk);
      const actions = a.decided
        ? ""
        : buttonRow([
            { label: "Approve", action: `approve-${a.id}`, variant: "button-approve" },
            { label: "Reject", action: `reject-${a.id}`, variant: "button-reject" },
          ]);
      return `<div class="approval-card"><div class="approval-meta">${meta}<div style="margin-top:6px">${pill} ${risk}</div></div><div class="approval-actions">${actions}</div></div>`;
    }).join("");

    state.forEach((a) => {
      const approveBtn = document.querySelector(`button[data-action="approve-${a.id}"]`);
      const rejectBtn = document.querySelector(`button[data-action="reject-${a.id}"]`);
      if (approveBtn && !a.decided) {
        approveBtn.addEventListener("click", () => decide(a.id, "approve"));
      }
      if (rejectBtn && !a.decided) {
        rejectBtn.addEventListener("click", () => decide(a.id, "reject"));
      }
    });
  }

  function decide(id, decision) {
    const a = state.find((x) => x.id === id);
    if (!a || a.decided) return;
    a.decided = true;
    a.decision = decision;
    render();
  }

  render();
}

// ------------------------------------------------------------------ conflict detection

function initConflicts() {
  const inputA = $id("conf-a");
  const inputB = $id("conf-b");
  const checkBtn = $id("conf-check");
  const verdictEl = $id("conf-verdict");
  const presets = document.querySelectorAll(".conf-preset");

  const examples = [
    { a: "src/api/user.ts, src/types/**", b: "src/api/user.ts", conflict: true },
    { a: "src/api/user.ts", b: "src/components/Button.ts", conflict: false },
  ];

  function check(aRaw, bRaw) {
    const a = aRaw.split(",").map((s) => s.trim()).filter(Boolean);
    const b = bRaw.split(",").map((s) => s.trim()).filter(Boolean);
    const overlap = a.some((x) => b.some((y) => x === y || x.startsWith(y) || y.startsWith(x)));
    return overlap;
  }

  function render(aRaw, bRaw) {
    const overlap = check(aRaw, bRaw);
    const verdict = overlap ? "CONFLICT" : "CLEAR";
    const reason = overlap
      ? `Both branches touch ${aRaw.split(",").map((s) => s.trim()).find((x) => bRaw.split(",").map((s) => s.trim()).includes(x) || bRaw.split(",").map((s) => s.trim()).find((y) => x.startsWith(y) || y.startsWith(x)))} — integration blocked.`
      : "No shared paths — clear to integrate.";
    const pill = badge(verdict, overlap ? "pill-deny" : "pill-approved", {
      title: escapeHtml(reason),
    });
    verdictEl.innerHTML = `<div class="conf-verdict">${pill} <span class="muted small">${escapeHtml(reason)}</span></div>`;
  }

  checkBtn.addEventListener("click", () => render(inputA.value, inputB.value));
  presets.forEach((btn) => {
    btn.addEventListener("click", () => {
      inputA.value = btn.dataset.a;
      inputB.value = btn.dataset.b;
      render(btn.dataset.a, btn.dataset.b);
    });
  });
  render(inputA.value, inputB.value);
}

// ------------------------------------------------------------------ role × capability matrix

function initMatrix() {
  const body = $id("matrix-body");
  if (!body) return;
  const rows = MATRIX_ROLES.map((role) => {
    const cells = MATRIX_CAPS.map((cap) => {
      const val = MATRIX_DATA[role][cap.key];
      let cls = "deny";
      let ch = "—";
      if (val === true) { cls = "allow"; ch = "✓"; }
      if (val === "approval") { cls = "approval"; ch = "▲"; }
      return `<td class="${cls}">${ch}</td>`;
    }).join("");
    return `<tr><td><code class="mono">${escapeHtml(role)}</code></td>${cells}</tr>`;
  }).join("");
  body.innerHTML = rows;
}

// ------------------------------------------------------------------ phase-0 contract gate

function initPhase0() {
  const dirA = $id("p0-dir-a");
  const dirB = $id("p0-dir-b");
  const contractToggle = $id("p0-contract");
  const validateBtn = $id("p0-validate");
  const verdictEl = $id("p0-verdict");

  function validate() {
    const problems = [];
    const a = dirA.value.trim();
    const b = dirB.value.trim();
    const contractExists = contractToggle.checked;

    // overlapping directories
    if (a && b && (a === b || a.startsWith(b + "/") || b.startsWith(a + "/"))) {
      problems.push(`tasks 'TASK-A' and 'TASK-B' declare overlapping directories ('${escapeHtml(a)}' vs '${escapeHtml(b)}'); worker directory ownership must not overlap`);
    }
    // duplicate ids (simulated)
    if (a === b && a !== "") {
      problems.push("duplicate task_id 'TASK-A'");
    }
    // missing target dir
    if (!a) problems.push("task 'TASK-A' must declare a non-empty target_directory (worker ownership is required)");
    if (!b) problems.push("task 'TASK-B' must declare a non-empty target_directory (worker ownership is required)");
    // missing/empty contract
    if (!contractExists) {
      problems.push("declared shared contract 'src/types/index.ts' is empty; Phase 0 is not complete until it is saved");
    }

    if (problems.length === 0) {
      verdictEl.innerHTML = `<div class="p0-verdict">${badge("VALID", "status-approved", { title: "Phase-0 gate passed" })} <span class="muted small">Contract gate passed — spec can seed a plan.</span></div>`;
    } else {
      const list = problems.map((p) => `<li>${escapeHtml(p)}</li>`).join("");
      verdictEl.innerHTML = `<div class="p0-verdict">${badge("INVALID", "status-rejected", { title: "Phase-0 gate failed" })} <ul class="muted small" style="margin:4px 0 0 14px">${list}</ul></div>`;
    }
  }

  validateBtn.addEventListener("click", validate);
  [dirA, dirB, contractToggle].forEach((el) => el.addEventListener("change", validate));
  validate();
}

// ------------------------------------------------------------------ observability & replay

function categoryClass(cat) {
  const map = {
    planning: "category-pending",
    governance: "category-warn",
    working: "category-ok",
    audit: "category-ok",
  };
  return map[cat] || "category-pending";
}

function statusClass(st) {
  const map = {
    ok: "status-ok",
    pending: "status-pending",
    warn: "status-warn",
    danger: "status-danger",
  };
  return map[st] || "status-pending";
}

function initTimeline() {
  const body = $id("timeline-body");
  const scrubber = $id("playback-scrubber");
  const label = $id("playback-label");
  if (!body) return;

  function render(highlightSeq) {
    body.innerHTML = TIMELINE.map((e) => {
      const catCls = categoryClass(e.category);
      const statCls = statusClass(e.status);
      const isHighlight = highlightSeq === e.seq;
      return `<tr class="${isHighlight ? "highlight" : ""}"><td class="cell-id mono">${e.seq}</td><td class="mono muted">${escapeHtml(e.time)}</td><td><span class="badge ${catCls}">${escapeHtml(e.category)}</span></td><td class="mono">${escapeHtml(e.event)}</td><td class="mono">${escapeHtml(e.agent)}</td><td><span class="badge ${statCls}">${escapeHtml(e.status)}</span></td></tr>`;
    }).join("");
    if (label) label.textContent = `${Math.min(highlightSeq, TIMELINE.length)} / ${TIMELINE.length}`;
  }

  function highlight(seq) {
    const rows = body.querySelectorAll("tr");
    rows.forEach((row, i) => {
      row.classList.toggle("highlight", TIMELINE[i].seq === seq);
    });
    render(seq);
  }

  let playing = false;
  let pos = 0;

  scrubber.max = TIMELINE.length;
  scrubber.value = 0;
  render(0);
  highlight(0);

  scrubber.addEventListener("input", () => {
    pos = parseInt(scrubber.value, 10) || 0;
    if (pos < 0) pos = 0;
    if (pos > TIMELINE.length) pos = TIMELINE.length;
    highlight(pos);
    playing = false;
  });

  document.querySelectorAll(".timeline-table tr").forEach((row, i) => {
    row.addEventListener("click", () => {
      pos = TIMELINE[i].seq;
      scrubber.value = pos;
      highlight(pos);
      playing = false;
    });
  });
}

// ------------------------------------------------------------------ live agent observer

function initObserver() {
  const container = $id("observer-cards");
  if (!container) return;
  container.innerHTML = OBSERVER_AGENTS.map((a) => {
    const friendly = escapeHtml(a.id);
    return `<div class="observer-card"><div class="observer-agent">${escapeHtml(a.id)}</div><div class="observer-doing">${escapeHtml(a.doing)}</div><div class="observer-name"><span>Friendly name</span><input type="text" value="${friendly}" readonly class="mono" style="border:none;background:transparent;color:inherit;width:140px" readonly /></div></div>`;
  }).join("");
}

// ------------------------------------------------------------------ domain packs

function initDomain() {
  const packSel = $id("domain-pack");
  const taskSpan = $id("domain-task");
  const switchBtn = $id("domain-switch");

  const routing = {
    software: "api_endpoint",
    data_science: "notebook_pipeline",
  };

  function update() {
    const pack = packSel.value;
    taskSpan.textContent = routing[pack] || routing.software;
  }

  switchBtn.addEventListener("click", () => {
    update();
  });
  packSel.addEventListener("change", update);
  update();
}

// ------------------------------------------------------------------ detached runs

function initDetached() {
  const grid = $id("detached-grid");
  if (!grid) return;
  const runId = "R-7";
  const stateDir = ".orchestrator";
  grid.innerHTML = keyValueGrid([
    { label: "Run id", value: runId, mono: true },
    { label: "Log", value: `${stateDir}/runs/${runId}.log`, mono: true },
    { label: "Pid", value: `${stateDir}/runs/${runId}.pid`, mono: true },
    { label: "Command", value: `orchestrator run --detach "refactor auth flow"`, mono: true },
    { label: "Survives shell exit", value: "yes — detached child, start_new_session", mono: false },
  ]);
}

// ------------------------------------------------------------------ approval visibility CLI (static content already in HTML)

// ------------------------------------------------------------------ design intelligence (contrast table is static HTML)

// ------------------------------------------------------------------ playback reduced motion

function respectReducedMotion() {
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    const style = document.createElement("style");
    style.textContent = `
      .stage[data-status="running"] { animation: none; }
    `;
    document.head.appendChild(style);
  }
}

// ------------------------------------------------------------------ init

document.addEventListener("DOMContentLoaded", () => {
  initTheme();
  initPipeline();
  initGovernance();
  initApprovals();
  initConflicts();
  initMatrix();
  initPhase0();
  initTimeline();
  initObserver();
  initDomain();
  initDetached();
  respectReducedMotion();
});

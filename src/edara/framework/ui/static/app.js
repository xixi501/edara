(() => {
  const $ = (sel) => document.querySelector(sel);
  const state = { runs: [], active: null, tab: "overview" };

  const esc = (value) => String(value ?? "")
    .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;").replaceAll("'", "&#39;");
  const n = (value) => Number(value || 0).toLocaleString();
  const money = (value) => "$" + (Number(value || 0) / 1_000_000).toFixed(4);
  const badge = (value) => {
    const v = String(value || "unknown");
    return `<span class="badge ${esc(v)}">${esc(v)}</span>`;
  };

  async function api(path, options) {
    const response = await fetch(path, options);
    if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
    return response.json();
  }

  function md(source) {
    const lines = String(source || "").split("\n");
    let html = "", list = false, table = false;
    const inline = (text) => esc(text)
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    const close = () => {
      if (list) { html += "</ul>"; list = false; }
      if (table) { html += "</table>"; table = false; }
    };
    for (const raw of lines) {
      const line = raw.trimEnd();
      if (!line.trim()) { close(); continue; }
      if (line.startsWith("# ")) { close(); html += `<h1>${inline(line.slice(2))}</h1>`; continue; }
      if (line.startsWith("## ")) { close(); html += `<h2>${inline(line.slice(3))}</h2>`; continue; }
      if (line.startsWith("### ")) { close(); html += `<h3>${inline(line.slice(4))}</h3>`; continue; }
      if (line.startsWith("|")) {
        if (!table) { html += "<table>"; table = true; }
        const cells = line.replace(/^\|/, "").replace(/\|$/, "").split("|");
        if (cells.every((cell) => /^:?-{2,}:?$/.test(cell.trim()))) continue;
        html += "<tr>" + cells.map((cell) => `<td>${inline(cell.trim())}</td>`).join("") + "</tr>";
        continue;
      }
      if (/^[-*] /.test(line)) {
        if (!list) { html += "<ul>"; list = true; }
        html += `<li>${inline(line.slice(2))}</li>`;
        continue;
      }
      close();
      html += `<p>${inline(line)}</p>`;
    }
    close();
    return html;
  }

  function topbar(run) {
    $("#crumb").textContent = run ? "Workspace / " + run.label : "Select a workspace";
    $("#title").textContent = run ? run.topic : "E-DARA Flow";
    $("#meta").innerHTML = run
      ? `<span class="mono">${esc(run.workspace)}</span> · ${n(run.counts.claims)} claims · ${money(run.cost_microusd)}`
      : "";
    $("#status").innerHTML = run
      ? `${badge(run.proposal_status || "missing")}${badge(run.review_verdict || "review missing")}`
      : "";
  }

  async function loadRuns(select = true) {
    const data = await api("/api/runs");
    state.runs = data.runs || [];
    renderRuns();
    if (select && state.runs.length) await selectRun(state.runs[0].run_id);
  }

  async function createTopic() {
    const topic = $("#topic-input").value.trim();
    const mode = $("#topic-mode").value;
    const files = $("#topic-files").files;
    const status = $("#topic-status");
    if (topic.length < 3) { status.textContent = "Enter a topic"; return; }
    if (mode === "upload" && !files.length) { status.textContent = "Choose at least one PDF"; return; }
    const form = new FormData();
    form.append("topic", topic);
    form.append("mode", mode);
    for (const file of files) form.append("files", file);
    status.textContent = "Creating…";
    try {
      const response = await fetch("/api/topics", {method: "POST", body: form});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || `${response.status}`);
      status.textContent = "Created";
      await loadRuns(false);
      await selectRun(data.run_id);
    } catch (error) {
      status.textContent = error.message;
    }
  }

  function renderRuns() {
    $("#runs").innerHTML = state.runs.map((run) => `
      <button class="run ${run.run_id === state.active ? "active" : ""}" data-run="${esc(run.run_id)}">
        <div class="run-name">${esc(run.label)}</div>
        <div class="run-topic">${esc(run.topic)}</div>
      </button>`).join("");
    document.querySelectorAll("[data-run]").forEach((button) => {
      button.onclick = () => selectRun(button.dataset.run);
    });
  }

  async function selectRun(runId) {
    state.active = runId;
    renderRuns();
    const run = state.runs.find((item) => item.run_id === runId);
    topbar(run);
    await renderTab();
  }

  function setTab(tab) {
    state.tab = tab;
    document.querySelectorAll("#tabs button").forEach((button) => {
      button.classList.toggle("active", button.dataset.tab === tab);
    });
    if (state.active) renderTab();
  }

  async function renderTab() {
    const content = $("#content");
    content.innerHTML = `<div class="loading">Loading ${esc(state.tab)}…</div>`;
    try {
      if (state.tab === "overview") {
        const [run, policy] = await Promise.all([api(`/api/runs/${state.active}`), api(`/api/runs/${state.active}/policy`)]);
        return renderOverview(run, policy);
      }
      if (state.tab === "comparison") return renderComparison(await api("/api/comparison"));
      if (state.tab === "pipeline") return renderPipeline(await api(`/api/runs/${state.active}/pipeline`));
      if (state.tab === "evidence") return renderEvidence(await api(`/api/runs/${state.active}/evidence`));
      if (state.tab === "references") return renderReferences(await api(`/api/runs/${state.active}/references`));
      if (state.tab === "policy") return renderPolicy(await api(`/api/runs/${state.active}/policy-runs`));
      if (state.tab === "versions") return renderVersions(await api(`/api/runs/${state.active}/versions`));
      if (state.tab === "proposal") return renderProposal(await api(`/api/runs/${state.active}/proposal`));
      if (state.tab === "rubrics") return renderRubrics(await api(`/api/runs/${state.active}/rubrics`));
      if (state.tab === "ledger") return renderLedger(await api(`/api/runs/${state.active}/ledger`));
      if (state.tab === "baseline") return renderBaseline(await api(`/api/runs/${state.active}/baseline`));
    } catch (error) {
      content.innerHTML = `<div class="error">Failed to load: ${esc(error.message)}</div>`;
    }
  }

  function renderOverview(run, policy) {
    const c = run.counts;
    const decision = (policy || {}).decision || {};
    $("#content").innerHTML = `
      <div class="card" style="border-color:#cfe3dc;background:#f4fbf8">
        <h3>Policy next action</h3>
        <div class="metric" style="font-size:20px">${esc(decision.action || "—")}</div>
        <p>${esc(decision.reason || "")} ${decision.new_version ? "· new version required" : ""}</p>
      </div>
      <div class="grid">
        <div class="card"><h3>Proposal</h3><div class="metric">${esc(run.proposal_status || "—")}</div><p>${n(c.claims)} claims · 14-Rubric review</p></div>
        <div class="card"><h3>Evidence</h3><div class="metric">${n(c.evidence)}</div><p>${n(c.papers)} papers · claim-level rows</p></div>
        <div class="card"><h3>Research graph</h3><div class="metric">${n(c.mechanisms + c.conditions)}</div><p>${n(c.cross_edges)} cross edges · ${n(c.gaps)} gaps</p></div>
        <div class="card"><h3>Cost</h3><div class="metric">${money(run.cost_microusd)}</div><p>${n(run.p4b_reports)} P4b report(s)</p></div>
      </div>
      <div class="section-title"><h2>At a glance</h2><span class="muted">read-only snapshot</span></div>
      <div class="grid three">
        <div class="card"><h3>Final Review</h3><div class="metric" style="font-size:18px">${esc(run.review_verdict || "missing")}</div><p>${esc(run.proposal_id || "")}</p></div>
        <div class="card"><h3>Hash</h3><div class="mono" style="margin-top:8px;overflow-wrap:anywhere">${esc(run.hash || "—")}</div></div>
        <div class="card"><h3>Ideas / Method</h3><div class="metric">${n(c.ideas)} <small>/ ${n(c.methods)}</small></div><p>${n(c.claims)} claims bound to evidence</p></div>
      </div>`;
  }

  function renderComparison(data) {
    const overall = data.overall || {};
    const rows = data.topics || [];
    const pref = (value) => value === null || value === undefined ? "—" : Number(value).toFixed(3);
    $("#content").innerHTML = `
      <div class="grid">
        <div class="card"><h3>Topics</h3><div class="metric">${n(overall.topics)}</div><p>real benchmark workspaces</p></div>
        <div class="card"><h3>Positive</h3><div class="metric">${n(overall.positive)}</div><p>${n(overall.inconclusive)} inconclusive · ${n(overall.negative)} negative</p></div>
        <div class="card"><h3>B1 preference</h3><div class="metric">${pref((overall.by_baseline || {}).B1?.preference)}</div><p>${n((overall.by_baseline || {}).B1?.wins)} wins / ${n((overall.by_baseline || {}).B1?.losses)} losses</p></div>
        <div class="card"><h3>Human eval</h3><div class="metric" style="font-size:18px">${esc(overall.human_eval || "deferred")}</div><p>automatic judge, not human review</p></div>
      </div>
      <div class="section-title"><h2>Per topic</h2><span class="muted">click a row to open it</span></div>
      <div class="table-wrap"><table><thead><tr><th>Topic</th><th>Verdict</th><th>B1</th><th>B2</th><th>B3</th><th>Claims</th><th>Cost</th></tr></thead>
      <tbody>${rows.map((row) => `<tr class="clickable" data-compare-run="${esc(row.run_id)}">
        <td>${esc(row.topic)}<div class="muted">${esc(row.label)}</div></td>
        <td>${badge(row.verdict)}</td>
        <td>${n((row.B1 || {}).wins)}/${n((row.B1 || {}).n)}</td>
        <td>${n((row.B2 || {}).wins)}/${n((row.B2 || {}).n)}</td>
        <td>${n((row.B3 || {}).wins)}/${n((row.B3 || {}).n)}</td>
        <td>${n(row.claims)}</td><td>${money(row.cost_microusd)}</td>
      </tr>`).join("") || `<tr><td colspan="7" class="muted">No workspaces</td></tr>`}</tbody></table></div>
      <div class="section-title"><h2>Overall pairwise</h2><span class="muted">all topics</span></div>
      <div class="table-wrap"><table><thead><tr><th>Baseline</th><th>Wins</th><th>Losses</th><th>Ties</th><th>n</th><th>Preference</th></tr></thead>
      <tbody>${Object.entries(overall.by_baseline || {}).map(([label, value]) => `<tr><td>${esc(label)}</td>
        <td>${n(value.wins)}</td><td>${n(value.losses)}</td><td>${n(value.ties)}</td><td>${n(value.n)}</td>
        <td>${pref(value.preference)}</td></tr>`).join("")}</tbody></table></div>`;
    document.querySelectorAll("[data-compare-run]").forEach((row) => {
      row.onclick = () => {
        const run = state.runs.find((item) => item.run_id === row.dataset.compareRun);
        if (run) { setTab("overview"); selectRun(run.run_id); }
      };
    });
  }

  function renderPipeline(data) {
    $("#content").innerHTML = `
      <div class="timeline">${data.stages.map((stage) => `
        <div class="stage ${esc(stage.state)}">
          <div class="stage-dot">${stage.state === "done" ? "✓" : "·"}</div>
          <div class="stage-name">${esc(stage.label)}</div>
          <div class="stage-detail">${esc(stage.detail)} · ${n(stage.count)}</div>
        </div>`).join("")}</div>
      <div class="section-title"><h2>Stage detail</h2><span class="muted">no writes</span></div>
      <div class="table-wrap"><table><thead><tr><th>Stage</th><th>State</th><th>Count</th><th>Detail</th></tr></thead>
      <tbody>${data.stages.map((stage) => `<tr><td>${esc(stage.label)}</td><td>${badge(stage.state)}</td>
        <td>${n(stage.count)}</td><td class="muted">${esc(stage.detail)}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function renderEvidence(data) {
    $("#content").innerHTML = `
      <div class="section-title"><h2>${n(data.evidence.length)} evidence rows</h2><span class="muted">${n(data.papers.length)} papers</span></div>
      <div class="table-wrap"><table><thead><tr><th>ID</th><th>Paper</th><th>Claim</th><th>Quote</th></tr></thead>
      <tbody>${data.evidence.map((row) => `<tr>
        <td class="mono">${esc(row.evidence_id)}</td>
        <td class="mono">${esc(row.paper_id)}</td>
        <td>${esc(row.claim)}</td>
        <td><div class="quote">${esc(row.quote)}</div></td>
      </tr>`).join("") || `<tr><td colspan="4" class="muted">No evidence</td></tr>`}</tbody></table></div>
      <div class="section-title"><h2>Claims</h2><span class="muted">${n(data.claims.length)}</span></div>
      <div class="table-wrap"><table><thead><tr><th>Section</th><th>Claim</th><th>Evidence IDs</th></tr></thead>
      <tbody>${data.claims.map((claim) => `<tr><td>${esc(claim.section)}</td><td>${esc(claim.text)}</td>
        <td class="mono">${esc((claim.evidence_ids || []).join(", "))}</td></tr>`).join("") || `<tr><td colspan="3" class="muted">No claims</td></tr>`}</tbody></table></div>`;
  }

  function renderReferences(data) {
    const hits = data.hits || [];
    $("#content").innerHTML = `
      <div class="card" style="border-color:#efd9a7;background:#fffaf0">
        <h3>Reference-only discovery</h3>
        <p>These rows came from Scout metadata search. They are <strong>not evidence</strong> and cannot support Proposal claims until downloaded, atomized, linked and source-reviewed.</p>
      </div>
      <div class="section-title"><h2>Queries</h2><span class="muted">${n((data.queries || []).length)}</span></div>
      <div class="table-wrap"><table><thead><tr><th>Query</th><th>Source</th><th>Status</th><th>Results</th></tr></thead>
      <tbody>${(data.queries || []).map((item) => `<tr><td>${esc(item.query)}</td><td>${esc(item.source)}</td>
        <td>${badge(item.status)}</td><td>${n(item.result_count)}</td></tr>`).join("") || `<tr><td colspan="4" class="muted">No Scout queries</td></tr>`}</tbody></table></div>
      <div class="section-title"><h2>Hits</h2><span class="muted">${n(hits.filter((item) => item.status === "reference").length)} references · ${n(hits.filter((item) => item.status === "rejected").length)} rejected</span></div>
      <div class="table-wrap"><table><thead><tr><th>Title</th><th>Authors</th><th>Year</th><th>Source</th><th>Status</th><th>URL</th></tr></thead>
      <tbody>${hits.map((item) => `<tr><td>${esc(item.title)}<div class="muted">${esc(item.abstract || "")}</div></td>
        <td>${esc(item.authors || "")}</td><td>${esc(item.year || "")}</td><td>${esc(item.source)}</td>
        <td>${badge(item.status)}</td><td class="mono">${esc(item.url)}</td></tr>`).join("") || `<tr><td colspan="6" class="muted">No references</td></tr>`}</tbody></table></div>`;
  }

  function renderPolicy(data) {
    const runs = data.runs || [];
    $("#content").innerHTML = `
      <div class="card"><h3>Policy runs</h3><p>Audit of model decisions, high-risk audits and dispatched roles. Pause/cancel are cooperative between steps; resume uses the stored run configuration. Start uses configured live profiles when available, otherwise fake.</p><button class="btn" onclick="policyStart()">Start Policy</button> <button class="btn" onclick="reviewInbox()">Review inbox</button></div>
      ${runs.map((run) => `<div class="section-title"><h2 class="mono">${esc(run.policy_run_id)}</h2>
        <span class="muted">${esc(run.status)} · ${money(run.budget_microusd)} budget</span>
        <span style="margin-left:12px">${run.can_pause ? `<button class="btn" onclick="policyControl('${esc(run.policy_run_id)}','pause')">Pause</button>` : ""}
          ${run.can_resume ? `<button class="btn" onclick="policyControl('${esc(run.policy_run_id)}','resume')">Resume</button>` : ""}
          ${run.status === "paused_budget" ? `<button class="btn" onclick="policyBudget('${esc(run.policy_run_id)}')">Add budget</button>` : ""}
          ${run.status === "running" ? `<button class="btn" onclick="policyControl('${esc(run.policy_run_id)}','cancel')">Cancel</button>` : ""}
          ${run.status === "paused_budget" || run.status === "paused" ? `<button class="btn" onclick="policySkip('${esc(run.policy_run_id)}')">Skip optional</button>` : ""}
          ${run.status === "paused_budget" || run.status === "paused" ? `<button class="btn" onclick="policySwitch('${esc(run.policy_run_id)}')">Switch profile</button>` : ""}
          ${run.status === "paused_budget" || run.status === "paused" ? `<button class="btn" onclick="policyRollback('${esc(run.policy_run_id)}')">Rollback</button>` : ""}
          ${run.status === "paused_budget" ? `<button class="btn" onclick="policyControl('${esc(run.policy_run_id)}','stop')">Stop</button>` : ""}</span></div>
        <div class="table-wrap"><table><thead><tr><th>Step</th><th>Action</th><th>Role</th><th>Status</th><th>Cost</th><th>Error</th></tr></thead>
        <tbody>${(run.steps || []).map((step) => `<tr><td>${n(step.step)}</td><td>${esc(step.action)}</td>
          <td>${esc(step.role || "—")}</td><td>${badge(step.status)}</td><td>${money(step.cost_microusd)}</td>
          <td>${esc(step.error || "")}</td></tr>`).join("") || `<tr><td colspan="6" class="muted">No steps</td></tr>`}</tbody></table></div>`).join("") || `<div class="card muted">No Policy runs</div>`}`;
  }

  async function reviewInbox() {
    try {
      const data = await api(`/api/runs/${state.active}/review-inbox`);
      const panels = data.panels || [];
      $("#content").innerHTML = `<div class="card"><h3>Review inbox</h3>${panels.length ? panels.map((p) =>
        `<div class="section-title"><strong class="mono">${esc(p.target_kind)}</strong> ${esc(p.target_id)} · ${esc(p.aggregate_verdict)}
         <div class="muted">${(p.votes || []).map((v) => `${esc(v.reviewer)}:${esc(v.verdict)}`).join(" · ")}</div></div>`).join("")
        : '<p class="muted">No open review panels.</p>'}</div>`;
    } catch (error) { $("#content").innerHTML = `<div class="card error">${esc(error.message)}</div>`; }
  }

  async function policyStart() {
    try {
      const defaults = await api("/api/policy-defaults");
      await api(`/api/runs/${state.active}/policy-runs/start`, {method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({mode: defaults.available ? "live" : "fake", execute: true,
                              max_steps: 4, budget_microusd: 50000})});
      setTimeout(() => renderTab(), 350);
    } catch (error) {
      $("#content").innerHTML = `<div class="card error">${esc(error.message)}</div>`;
    }
  }

  async function policyBudget(policyRunId) {
    const amount = Number(prompt("Additional budget in microUSD:", "50000"));
    if (!Number.isFinite(amount) || amount <= 0) return;
    try {
      await api(`/api/runs/${state.active}/policy-runs/${policyRunId}/budget`, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({amount_microusd: amount, actor: "ui", reason: "user budget grant"})});
      await api(`/api/runs/${state.active}/policy-runs/${policyRunId}/resume`, {method: "POST"});
      setTimeout(() => renderTab(), 350);
    } catch (error) {
      $("#content").innerHTML = `<div class="card error">${esc(error.message)}</div>`;
    }
  }

  async function policySkip(policyRunId) {
    try {
      await api(`/api/runs/${state.active}/policy-runs/${policyRunId}/skip-optional`, {method: "POST"});
      await renderTab();
    } catch (error) { $("#content").innerHTML = `<div class="card error">${esc(error.message)}</div>`; }
  }

  async function policySwitch(policyRunId) {
    const policyPath = prompt("Policy model config path:");
    if (!policyPath) return;
    const auditPath = prompt("Audit model config path (optional):") || null;
    try {
      await api(`/api/runs/${state.active}/policy-runs/${policyRunId}/switch-profile`, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({policy_model_config: policyPath, audit_model_config: auditPath})});
      await renderTab();
    } catch (error) { $("#content").innerHTML = `<div class="card error">${esc(error.message)}</div>`; }
  }

  async function policyRollback(policyRunId) {
    const statepoint = prompt("Statepoint ID:");
    if (!statepoint) return;
    try {
      await api(`/api/runs/${state.active}/policy-runs/${policyRunId}/rollback`, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({statepoint})});
      await renderTab();
    } catch (error) { $("#content").innerHTML = `<div class="card error">${esc(error.message)}</div>`; }
  }

  async function policyControl(policyRunId, action) {
    try {
      await api(`/api/runs/${state.active}/policy-runs/${policyRunId}/${action}`, {method: "POST"});
      await renderTab();
    } catch (error) {
      $("#content").innerHTML = `<div class="card error">${esc(error.message)}</div>`;
    }
  }

  function renderVersions(data) {
    const rows = data.versions || [];
    $("#content").innerHTML = `
      <div class="card"><h3>Current proposal</h3><div class="mono" style="margin-top:8px">${esc(data.current || "—")}</div>
        <p>Latest immutable row is marked current; older rows remain readable history.</p></div>
      <div class="section-title"><h2>Version history</h2><span class="muted">${n(rows.length)} proposals</span></div>
      <div class="table-wrap"><table><thead><tr><th>Proposal</th><th>Status</th><th>Title</th><th>SHA</th><th>Created</th></tr></thead>
      <tbody>${rows.map((row) => `<tr><td class="mono">${esc(row.proposal_id)}${row.current ? " · current" : ""}</td>
        <td>${badge(row.status)}</td><td>${esc(row.title || "—")}</td>
        <td class="mono">${esc((row.content_sha256 || "—").slice(0, 16))}</td><td class="muted">${esc(row.created_at || "")}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">No proposals</td></tr>`}</tbody></table></div>`;
  }

  function renderProposal(data) {
    const review = data.review || {};
    const rubric = data.rubric || {};
    const ratings = rubric.ratings || [];
    const human = data.human_decision;
    const actions = data.actions || [];
    $("#content").innerHTML = `
      <div class="review-grid">
        <div class="card"><h3>Proposal status</h3><div class="metric" style="font-size:18px">${esc(data.status || "—")}</div>
          <p class="mono">${esc(data.hash || "")}</p></div>
        <div class="card"><h3>Final Review</h3><div class="metric" style="font-size:18px">${esc(review.verdict || "missing")}</div>
          <p>${esc(typeof review.scores === "object" ? JSON.stringify(review.scores) : review.scores || "")}</p></div>
      </div>
      <div class="section-title"><h2>Human review</h2><span class="muted">append-only audit · does not replace Final Review</span></div>
      <div class="human-panel">
        <div class="human-state">${human ? `Latest: ${badge(human.action)} by ${esc(human.actor)}` : `<span class="muted">No human decision recorded.</span>`}</div>
        <div class="form-row">
          <input id="human-actor" class="input" placeholder="your name" maxlength="80">
          <input id="human-reason" class="input wide" placeholder="reason (required, >= 3 chars)" maxlength="2000">
        </div>
        <div class="form-row buttons">
          <button class="btn primary" data-action="approve_proposal">Approve proposal</button>
          <button class="btn" data-action="reject_proposal">Reject</button>
          <button class="btn" data-action="request_revision">Request revision</button>
          <button class="btn" data-action="annotate">Annotate</button>
          <span id="human-feedback" class="muted"></span>
        </div>
      </div>
      <div class="section-title"><h2>Rendered proposal</h2><span class="muted">proposal.md</span></div>
      <div class="proposal">${data.markdown ? md(data.markdown) : `<p class="muted">proposal.md not found</p>`}</div>
      <div class="section-title"><h2>14-Rubric ratings</h2><span class="muted">${esc(rubric.rubric_version || "")}</span></div>
      <div class="table-wrap"><table><thead><tr><th>Criterion</th><th>Level</th><th>Note</th></tr></thead>
      <tbody>${ratings.map((item) => `<tr><td class="mono">${esc(item.criterion_id)}</td><td>${badge(item.level)}</td>
        <td>${esc(item.note)}</td></tr>`).join("") || `<tr><td colspan="3" class="muted">No rubric evaluation</td></tr>`}</tbody></table></div>
      <div class="section-title"><h2>Human audit</h2><span class="muted">${actions.length} action(s)</span></div>
      <div class="table-wrap"><table><thead><tr><th>Action</th><th>Actor</th><th>Reason</th><th>Time</th></tr></thead>
      <tbody>${actions.map((item) => `<tr><td>${badge(item.action)}</td><td>${esc(item.actor)}</td>
        <td>${esc(item.reason)}</td><td class="mono">${esc(item.created_at || "")}</td></tr>`).join("") || `<tr><td colspan="4" class="muted">No human actions</td></tr>`}</tbody></table></div>`;
    document.querySelectorAll("#content [data-action]").forEach((button) => {
      button.onclick = () => submitHumanAction(data, button.dataset.action);
    });
  }

  async function submitHumanAction(data, action) {
    const actor = $("#human-actor").value.trim();
    const reason = $("#human-reason").value.trim();
    const feedback = $("#human-feedback");
    if (!actor || reason.length < 3) {
      feedback.textContent = "actor and reason are required";
      return;
    }
    try {
      const response = await fetch(`/api/runs/${state.active}/actions`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, actor, reason, target_kind: "proposal",
                               target_sha: data.hash || null }),
      });
      if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
      await renderTab();
    } catch (error) {
      feedback.textContent = "Action failed: " + error.message;
    }
  }

  function renderRubrics(data) {
    const active = data.active || {};
    const versions = data.versions || [];
    $("#content").innerHTML = `
      <div class="grid three">
        <div class="card"><h3>Default rubric</h3><div class="metric" style="font-size:18px">${esc(active.default || "—")}</div><p>locked unless explicitly approved</p></div>
        <div class="card"><h3>Sandbox rubric</h3><div class="metric" style="font-size:18px">${esc(active.sandbox || "—")}</div><p>candidate-only scope</p></div>
        <div class="card"><h3>Candidates</h3><div class="metric">${n(versions.length)}</div><p>versioned criteria, never edited in place</p></div>
      </div>
      <div class="section-title"><h2>Rubric versions</h2><span class="muted">default is protected</span></div>
      <div class="table-wrap"><table><thead><tr><th>Version</th><th>Status</th><th>Scope</th><th>Criteria</th><th>Parent</th><th>Actions</th></tr></thead>
      <tbody>${versions.map((item) => `<tr><td class="mono">${esc(item.version)}</td><td>${badge(item.status)}</td>
        <td>${esc(item.scope_key)}</td><td>${n(item.criteria_count)}</td><td class="mono">${esc(item.parent_version || "—")}</td>
        <td>${item.status === "draft" ? `<button class="btn" data-rubric-action="approve_sandbox" data-version="${esc(item.version)}">Approve sandbox</button>
          <button class="btn" data-rubric-action="reject_candidate" data-version="${esc(item.version)}">Reject</button>
          <button class="btn" data-rubric-action="request_validation" data-version="${esc(item.version)}">Request validation</button>` : `<span class="muted">—</span>`}</td></tr>`).join("") || `<tr><td colspan="6" class="muted">No rubric versions</td></tr>`}</tbody></table></div>
      <div class="section-title"><h2>Decision</h2><span class="muted">append-only audit; default is not changed here</span></div>
      <div class="human-panel">
        <div class="form-row"><input id="rubric-actor" class="input" placeholder="your name" maxlength="80">
          <input id="rubric-reason" class="input wide" placeholder="reason (required, >= 3 chars)" maxlength="2000"></div>
        <div class="form-row"><span id="rubric-feedback" class="muted">Choose an action on a draft candidate.</span></div>
      </div>`;
    document.querySelectorAll("[data-rubric-action]").forEach((button) => {
      button.onclick = () => submitRubricAction(button.dataset.version, button.dataset.rubricAction);
    });
  }

  async function submitRubricAction(version, action) {
    const actor = $("#rubric-actor").value.trim();
    const reason = $("#rubric-reason").value.trim();
    const feedback = $("#rubric-feedback");
    if (!actor || reason.length < 3) { feedback.textContent = "actor and reason are required"; return; }
    try {
      const response = await fetch(`/api/runs/${state.active}/rubric-actions`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, version, actor, reason }),
      });
      if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
      await renderTab();
    } catch (error) { feedback.textContent = "Action failed: " + error.message; }
  }

  function renderLedger(data) {
    $("#content").innerHTML = `
      <div class="grid three">
        <div class="card"><h3>Calls</h3><div class="metric">${n(data.calls.length)}</div><p>latest 300</p></div>
        <div class="card"><h3>Cost</h3><div class="metric">${money(data.cost_microusd)}</div><p>settled + held</p></div>
        <div class="card"><h3>Jobs</h3><div class="metric">${n(data.jobs.length)}</div><p>latest 300</p></div>
      </div>
      <div class="section-title"><h2>Calls</h2><span class="muted">ledger</span></div>
      <div class="table-wrap"><table><thead><tr><th>Kind</th><th>Phase</th><th>Attempt</th><th>Cost</th><th>Error</th></tr></thead>
      <tbody>${data.calls.map((row) => `<tr><td>${esc(row.kind)}</td><td>${esc(row.phase)}</td>
        <td>${n(row.attempt)}</td><td>${money(Number(row.cost_microusd || 0) + Number(row.held_microusd || 0))}</td>
        <td class="muted">${esc(row.error || "")}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">No calls</td></tr>`}</tbody></table></div>`;
  }

  function renderBaseline(data) {
    if (!data.available) {
      $("#content").innerHTML = `<div class="empty"><div class="empty-mark">◌</div><h2>No P4b baseline report</h2><p>Run a baseline for this workspace to see pairwise results.</p></div>`;
      return;
    }
    const report = data.report || {};
    const summary = report.summary || {};
    $("#content").innerHTML = `
      <div class="grid three">
        <div class="card"><h3>Verdict</h3><div class="metric" style="font-size:18px">${esc(report.verdict || "—")}</div><p>automatic judge; human deferred</p></div>
        <div class="card"><h3>Repeats</h3><div class="metric">${n(report.repeats)}</div><p>randomized A/B positions</p></div>
        <div class="card"><h3>Cost</h3><div class="metric">${money(report.cost_microusd)}</div><p>${n(report.calls)} calls</p></div>
      </div>
      <div class="section-title"><h2>Pairwise</h2><span class="muted">vs baselines</span></div>
      <div class="table-wrap"><table><thead><tr><th>Baseline</th><th>Wins</th><th>Losses</th><th>Ties</th><th>Preference</th></tr></thead>
      <tbody>${Object.entries(summary).map(([name, row]) => `<tr><td>${esc(name)}</td><td>${n(row.wins)}</td>
        <td>${n(row.losses)}</td><td>${n(row.ties)}</td><td>${n(row.preference)}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">No pairwise summary</td></tr>`}</tbody></table></div>`;
  }

  document.querySelectorAll("#tabs button").forEach((button) => {
    button.onclick = () => setTab(button.dataset.tab);
  });
  $("#create-topic").onclick = createTopic;

  (async () => {
    try {
      await loadRuns();
      if (!state.runs.length) {
        $("#content").innerHTML = `<div class="error">No workspace loaded. Start edara-ui with --workspace.</div>`;
      }
    } catch (error) {
      $("#content").innerHTML = `<div class="error">Cannot reach API: ${esc(error.message)}</div>`;
    }
  })();
})();

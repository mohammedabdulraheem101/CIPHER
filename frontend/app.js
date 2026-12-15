/**
 * CIPHER frontend - connects dashboard to FastAPI backend.
 * No secrets here. All memory/LLM calls go through backend.
 */
(() => {
  "use strict";

  const state = {
    incidents: [],
    analytics: null,
    selectedIncidentId: null,
    lastInvestigation: null, // {type: 'investigate'|'evaluate', incidentId, payload}
    health: { api: null, hindsight: null, groq: null },
    busy: false,
    knowledge: [],
    meetings: [],
    projects: [],
    projectUpdates: [],
    signals: [],
    summary: null,
  };

  const $ = (id) => document.getElementById(id);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  // ---------- Utilities ----------
  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtDate(iso) {
    if (!iso) return "—";
    const d = new Date(iso.replace(" ", "T"));
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString([], { year: "numeric", month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  }

  function shortText(text, n = 120) {
    const t = String(text || "").trim().replace(/\s+/g, " ");
    if (t.length <= n) return t;
    return t.slice(0, n - 1) + "…";
  }

  function toast(message, type = "info") {
    const el = $("toast");
    el.textContent = message;
    el.className = `toast ${type}`;
    el.classList.remove("hidden");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.add("hidden"), 4200);
  }

  function setBusy(btn, busy, label, busyLabel) {
    if (!btn) return;
    btn.disabled = busy;
    btn.textContent = busy ? busyLabel : label;
  }

  async function api(path, options = {}) {
    const opts = {
      headers: { "Accept": "application/json", ...(options.body ? { "Content-Type": "application/json" } : {}), ...(options.headers || {}) },
      ...options,
    };
    let res;
    try {
      res = await fetch(path, opts);
    } catch (err) {
      throw new Error(`Network error: ${err.message}. Is the FastAPI server running?`);
    }
    const text = await res.text();
    let data = null;
    if (text) {
      try { data = JSON.parse(text); } catch { data = { raw: text }; }
    }
    if (!res.ok) {
      const detail = data?.detail;
      let msg;
      if (typeof detail === "string") msg = detail;
      else if (detail && typeof detail === "object") msg = detail.error || detail.message || JSON.stringify(detail);
      else msg = data?.message || `Request failed (${res.status})`;
      const err = new Error(msg);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function severityClass(sev) {
    return ({ critical: "sev-critical", high: "sev-high", medium: "sev-medium", low: "sev-low" })[sev] || "";
  }

  function statusBadge(status) {
    const map = {
      open: ["Open", "badge-warn"],
      resolved: ["Resolved", "badge-ok"],
    };
    const [label, cls] = map[status] || [status || "Unknown", "badge-muted"];
    return `<span class="badge ${cls}">${escapeHtml(label)}</span>`;
  }

  function outcomeBadge(outcome) {
    const map = { worked: ["Worked", "badge-ok"], failed: ["Failed", "badge-bad"], partial: ["Partial", "badge-warn"] };
    const [label, cls] = map[outcome] || [outcome || "n/a", "badge-muted"];
    return `<span class="badge ${cls}">${escapeHtml(label)}</span>`;
  }

  function formatErrorValue(value) {
    if (value == null) return "";
    if (typeof value === "string") return value;
    if (typeof value === "object") {
      return [value.type, value.message, value.detail || value.status_code]
        .filter(Boolean)
        .map(String)
        .join(" | ");
    }
    return String(value);
  }

  // ---------- Navigation ----------
  function showView(name) {
    $$(".view").forEach(v => v.classList.toggle("hidden", v.id !== `view-${name}`));
    $$(".nav-item").forEach(btn => btn.classList.toggle("active", btn.dataset.view === name));
    const titles = {
      overview: ["Operations Overview", "Monitor incidents, retrieve past experience, and ground recommendations in real memory."],
      memory: ["Organizational Memory", "Store and retrieve organizational knowledge with real Hindsight memory."],
      assistant: ["AI Assistant", "Ask questions answered from real Hindsight recall with Groq reasoning and evidence."],
      submit: ["New Incident", "Report an incident and retain it in Hindsight for future investigations."],
      investigate: ["Investigate", "Recall relevant memories from Hindsight and generate evidence-based recommendations."],
      history: ["Incident History", "Review reported incidents, investigations, and verified outcomes."],
      meetings: ["Meetings", "Capture meeting notes, extract decisions/actions with Groq, and retain knowledge in Hindsight."],
      projects: ["Projects", "Track project decisions, milestones, blockers and ask evidence-backed status questions."],
      knowledge: ["Knowledge Hub", "Unified view of knowledge, meetings, and project updates."],
      proactive: ["Proactive Intelligence", "Signals detected from actual stored records, with evidence."],
      security: ["Security & Administration", "Honest security/integration status for this demo."],
      integrations: ["Integrations", "Real configured integration status. No fake syncs."],
      analytics: ["Analytics", "See recurring root causes and fix outcomes across the incident record."],
    };
    const [t, sub] = titles[name] || ["CIPHER", ""];
    $("pageTitle").textContent = t;
    $("pageSub").textContent = sub;
    if (name === "analytics") loadAnalytics();
    if (name === "history") renderHistory();
    if (name === "investigate") syncInvestigateSelect();
    if (name === "memory" || name === "knowledge") loadKnowledge().then(renderKnowledgeHub);
    if (name === "meetings") loadMeetings();
    if (name === "projects") loadProjects();
    if (name === "proactive") loadProactive();
    if (name === "integrations" || name === "security" || name === "overview") loadHealth();
  }

  function wireNav() {
    $$(".nav-item[data-view]").forEach(btn => {
      btn.addEventListener("click", () => showView(btn.dataset.view));
    });
    $$(".btn[data-goto]").forEach(btn => {
      btn.addEventListener("click", () => showView(btn.dataset.goto));
    });
  }
  // ---------- Health ----------
  async function loadHealth() {
    const pill = $("systemStatusPill");
    const dot = $("systemDot");
    const text = $("systemStatusText");
    const details = $("healthDetails");
    // Clear previous live results before starting new checks. Without this, a
    // stale failed check could make the pill read "Issue: Hindsight" while a
    // fresh check is still in flight.
    state.health.hindsight = { ok: null, checking: true };
    state.health.groq = { ok: null, checking: true };
    $("systemStatusPill").title = "Checking live Hindsight and Groq connections.";
    try {
      const h = await api("/api/health");
      state.health.api = h;
      let html = `<div><span class="ok">API:</span> reachable</div>`;
      html += `<div><span class="${h.hindsight_configured ? "ok" : "bad"}">Hindsight:</span> ${h.hindsight_configured ? "configured" : "not configured"}</div>`;
      html += `<div><span class="${h.groq_configured ? "ok" : "bad"}">Groq:</span> ${h.groq_configured ? "configured" : "not configured"} (model: <code>${escapeHtml(h.model || "n/a")}</code>)</div>`;
      html += `<div class="muted" style="margin-top:8px">Live connectivity checks run when you use Investigate/Seed or the health endpoints. This status reflects configuration presence, not a fabricated live test.</div>`;

      // Optional live checks (best-effort, non-fabricated): only call if configured.
      if (h.hindsight_configured) {
        html += `<div id="hsLive" class="muted" style="margin-top:8px">Hindsight live check: running…</div>`;
      }
      if (h.groq_configured) {
        html += `<div id="groqLive" class="muted">Groq live check: running…</div>`;
      }
      details.innerHTML = html;

      // Set overall pill based on config
      const configured = h.hindsight_configured && h.groq_configured;
      dot.className = `dot ${configured ? "dot-warn" : "dot-bad"}`;
      text.textContent = configured ? "Configured (checking live…)" : "Configuration missing";

      // Fire live checks in background
      if (h.hindsight_configured) {
        api("/api/health/hindsight").then((r) => {
          state.health.hindsight = { ...r, checking: false };
          const el = $("hsLive");
          if (el) el.innerHTML = `<span class="ok">Hindsight live check:</span> connected (bank: <code>${escapeHtml(r.bank?.bank_id || h.bank_id || "")}</code>).`;
          updatePillFromLive();
        }).catch((e) => {
          state.health.hindsight = { ok: false, checking: false, configured: true, error: e.message, data: e.data };
          const el = $("hsLive");
          const detail = e.data?.detail?.error || e.data?.detail?.message || "";
          if (el) el.innerHTML = `<span class="bad">Hindsight live check failed:</span> ${escapeHtml(e.message)}${detail ? ` — ${escapeHtml(detail)}` : ""}`;
          updatePillFromLive();
        });
      } else {
        state.health.hindsight = { ok: false, checking: false, configured: false };
      }
      if (h.groq_configured) {
        api("/api/health/groq").then((r) => {
          state.health.groq = { ...r, checking: false };
          const el = $("groqLive");
          if (el) {
            const avail = r.configured_model_available;
            const availText = avail === true ? "available" : avail === false ? "NOT found in model list" : "availability unknown";
            el.innerHTML = `<span class="${avail === false ? "warn" : "ok"}">Groq live check:</span> connected (model: <code>${escapeHtml(r.configured_model || "")}</code>, ${availText}).`;
          }
          updatePillFromLive();
        }).catch((e) => {
          state.health.groq = { ok: false, checking: false, configured: true, error: e.message, data: e.data };
          const el = $("groqLive");
          if (el) el.innerHTML = `<span class="bad">Groq live check failed:</span> ${escapeHtml(e.message)}`;
          updatePillFromLive();
        });
      } else {
        state.health.groq = { ok: false, checking: false, configured: false };
      }
      updatePillFromLive();
    } catch (e) {
      dot.className = "dot dot-bad";
      text.textContent = "API unreachable";
      details.innerHTML = `<span class="bad">Cannot reach backend API.</span> ${escapeHtml(e.message)}<br><span class="muted">Start the server with <code>uvicorn backend.main:app --reload</code>.</span>`;
    }
  }

  function updatePillFromLive() {
    const dot = $("systemDot");
    const text = $("systemStatusText");
    const pill = $("systemStatusPill");
    const h = state.health;
    if (!h.api) return;
    const hsOk = h.hindsight?.ok === true;
    const groqOk = h.groq?.ok === true;
    const hsBad = h.hindsight && h.hindsight.ok === false;
    const groqBad = h.groq && h.groq.ok === false;
    const hsErr = h.hindsight?.error || h.hindsight?.data?.detail?.error || "";
    const groqErr = h.groq?.error || h.groq?.data?.detail?.error || "";
    if (hsOk && groqOk) {
      dot.className = "dot dot-ok";
      text.textContent = "Hindsight + Groq connected";
      pill.title = "Live health checks succeeded for both Hindsight and Groq.";
    } else if (hsBad || groqBad) {
      dot.className = "dot dot-bad";
      const parts = [];
      const details = [];
      if (hsBad) {
        parts.push(h.hindsight.configured === false ? "Hindsight not configured" : "Hindsight check failed");
        if (hsErr) details.push(`Hindsight: ${String(hsErr).slice(0, 300)}`);
      }
      if (groqBad) {
        parts.push(h.groq.configured === false ? "Groq not configured" : "Groq check failed");
        if (groqErr) details.push(`Groq: ${String(groqErr).slice(0, 300)}`);
      }
      text.textContent = parts.join(" & ");
      pill.title = details.length ? details.join(" | ") : "See the live health check details below.";
    } else {
      dot.className = "dot dot-warn";
      text.textContent = "Checking connections…";
      pill.title = "Live Hindsight and Groq checks are in progress.";
    }
  }
  // ---------- Incidents ----------
  async function loadIncidents() {
    const data = await api("/api/incidents");
    state.incidents = data.incidents || [];
    renderRecent();
    renderHistory();
    syncInvestigateSelect();
    return state.incidents;
  }

  function renderRecent() {
    const tbody = $("recentIncidentsBody");
    const items = state.incidents.slice(0, 6);
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty">No incidents yet. Create one or seed demo data.</td></tr>`;
      return;
    }
    tbody.innerHTML = items.map(inc => `
      <tr>
        <td class="mono-cell">${escapeHtml(inc.incident_id)}</td>
        <td class="title-cell">${escapeHtml(shortText(inc.title, 60))}${inc.synthetic ? ' <span class="badge badge-muted">synthetic</span>' : ''}</td>
        <td>${escapeHtml(inc.affected_service || "—")}</td>
        <td class="${severityClass(inc.severity)}">${escapeHtml(inc.severity || "—")}</td>
        <td>${statusBadge(inc.status)}</td>
      </tr>
    `).join("");
  }

  function renderHistory() {
    const tbody = $("historyBody");
    const q = ($("historySearch")?.value || "").trim().toLowerCase();
    let items = state.incidents.slice();
    if (q) {
      items = items.filter(inc => {
        const hay = `${inc.incident_id} ${inc.title} ${inc.affected_service} ${inc.severity} ${inc.status}`.toLowerCase();
        return hay.includes(q);
      });
    }
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="8" class="empty">${q ? "No incidents match the search." : "No incidents yet."}</td></tr>`;
      return;
    }
    tbody.innerHTML = items.map(inc => `
      <tr>
        <td class="mono-cell">${escapeHtml(inc.incident_id)}</td>
        <td class="title-cell">${escapeHtml(shortText(inc.title, 70))}</td>
        <td>${escapeHtml(inc.affected_service || "—")}</td>
        <td class="${severityClass(inc.severity)}">${escapeHtml(inc.severity || "—")}</td>
        <td>${statusBadge(inc.status)}</td>
        <td class="muted">${escapeHtml(fmtDate(inc.created_at))}</td>
        <td>${inc.synthetic ? '<span class="badge badge-muted">synthetic</span>' : '<span class="muted">—</span>'}</td>
        <td><button class="btn btn-ghost btn-sm" data-investigate="${escapeHtml(inc.incident_id)}">Investigate</button></td>
      </tr>
    `).join("");

    $$("button[data-investigate]", tbody).forEach(btn => {
      btn.addEventListener("click", () => {
        state.selectedIncidentId = btn.dataset.investigate;
        showView("investigate");
        syncInvestigateSelect();
        renderSelectedIncident();
      });
    });
  }

  function syncInvestigateSelect() {
    const sel = $("investigateIncidentSelect");
    const current = state.selectedIncidentId || sel.value;
    const items = state.incidents;
    if (!items.length) {
      sel.innerHTML = `<option value="">No incidents available</option>`;
      return;
    }
    sel.innerHTML = `<option value="">Select an incident…</option>` + items.map(inc => {
      const label = `${inc.incident_id} — ${shortText(inc.title, 60)} (${inc.affected_service})${inc.synthetic ? " [synthetic]" : ""}`;
      return `<option value="${escapeHtml(inc.incident_id)}">${escapeHtml(label)}</option>`;
    }).join("");
    if (current && items.some(i => i.incident_id === current)) {
      sel.value = current;
      state.selectedIncidentId = current;
    } else if (!state.selectedIncidentId && items.length) {
      // don't auto-select; leave placeholder
    }
    renderSelectedIncident();
  }

  function getSelectedIncident() {
    return state.incidents.find(i => i.incident_id === state.selectedIncidentId) || null;
  }

  function renderSelectedIncident() {
    const box = $("selectedIncidentDetails");
    const inc = getSelectedIncident();
    if (!inc) {
      box.className = "incident-details empty-state";
      box.textContent = "Select an incident to see its details.";
      return;
    }
    box.className = "incident-details";
    const lastInv = (inc.investigations || []).slice(-1)[0];
    const lastFb = (inc.feedback || []).slice(-1)[0];
    box.innerHTML = `
      <div class="detail-card">
        <div class="detail-top">
          <div>
            <div class="detail-id">${escapeHtml(inc.incident_id)}</div>
            <h3 class="detail-title">${escapeHtml(inc.title)}</h3>
          </div>
          <div>${statusBadge(inc.status)} ${inc.synthetic ? '<span class="badge badge-muted">synthetic</span>' : ''}</div>
        </div>
        <div class="detail-meta">
          <span><strong>Service:</strong> ${escapeHtml(inc.affected_service || "—")}</span>
          <span><strong>Severity:</strong> <span class="${severityClass(inc.severity)}">${escapeHtml(inc.severity || "—")}</span></span>
          <span><strong>Created:</strong> ${escapeHtml(fmtDate(inc.created_at))}</span>
          <span><strong>Investigations:</strong> ${(inc.investigations || []).length}</span>
          <span><strong>Feedback entries:</strong> ${(inc.feedback || []).length}</span>
        </div>
        <div class="detail-block">
          <div class="detail-label">Description</div>
          <div class="detail-text">${escapeHtml(inc.description || "")}</div>
        </div>
        <div class="detail-block">
          <div class="detail-label">Error logs / signals</div>
          <pre class="log-block">${escapeHtml(inc.error_logs || "(none provided)")}</pre>
        </div>
        ${lastInv ? `<div class="detail-block"><div class="detail-label">Latest investigation</div><div class="detail-text muted">${escapeHtml(fmtDate(lastInv.created_at))} — memory ${lastInv.memory_enabled ? "enabled" : "disabled"}${lastInv.analysis?.confidence ? `, confidence ${escapeHtml(lastInv.analysis.confidence)}` : ""}</div></div>` : ""}
        ${lastFb ? `<div class="detail-block"><div class="detail-label">Latest feedback</div><div class="detail-text">${outcomeBadge(lastFb.outcome)} <span class="muted" style="margin-left:8px">${escapeHtml(shortText(lastFb.fix_applied, 140))}</span></div></div>` : ""}
      </div>
    `;
  }
  // ---------- Investigation / Evaluation ----------
  function getInvestigationControls() {
    return {
      incidentId: $("investigateIncidentSelect").value,
      budget: $("memoryBudget").value || "mid",
      max_tokens: Math.max(256, Math.min(8192, parseInt($("memoryMaxTokens").value || "2048", 10) || 2048)),
    };
  }

  function ensureIncidentSelected() {
    const { incidentId } = getInvestigationControls();
    if (!incidentId) {
      toast("Select an incident first.", "error");
      return null;
    }
    state.selectedIncidentId = incidentId;
    return incidentId;
  }

  async function runInvestigation(useMemory) {
    const incidentId = ensureIncidentSelected();
    if (!incidentId) return;
    const { budget, max_tokens } = getInvestigationControls();
    const btn = useMemory ? $("runInvestigationBtn") : $("runNoMemoryBtn");
    const otherBtn = useMemory ? $("runNoMemoryBtn") : $("runInvestigationBtn");
    const evalBtn = $("runEvalBtn");
    const label = useMemory ? "Investigate with memory" : "Run without memory (comparison)";
    const busyLabel = useMemory ? "Recalling + analyzing…" : "Analyzing without memory…";
    setBusy(btn, true, label, busyLabel);
    otherBtn.disabled = true; evalBtn.disabled = true;
    $("investigationBadge").className = "badge badge-info";
    $("investigationBadge").textContent = "Running…";
    $("investigationResult").className = "investigation-result empty-state";
    $("investigationResult").textContent = useMemory
      ? "Recalling relevant incidents from Hindsight and generating recommendations with Groq…"
      : "Generating recommendations with Groq (memory disabled for comparison)…";
    $("memoryResults").className = "memory-results empty-state";
    $("memoryResults").textContent = useMemory ? "Retrieving memories from Hindsight…" : "Memory was disabled for this run.";
    $("memoryCountBadge").className = "badge badge-muted";
    $("memoryCountBadge").textContent = "…";

    try {
      const data = await api(`/api/incidents/${encodeURIComponent(incidentId)}/investigate`, {
        method: "POST",
        body: JSON.stringify({ use_memory: useMemory, budget, max_tokens }),
      });
      state.lastInvestigation = { type: "investigate", incidentId, payload: data };
      renderInvestigation(data.investigation, { mode: useMemory ? "memory" : "no-memory" });
      // refresh incident list to include stored investigation
      await loadIncidents();
      state.selectedIncidentId = incidentId;
      syncInvestigateSelect();
      toast(useMemory ? "Investigation complete (memory enabled)." : "Comparison run complete (memory disabled).", "success");
    } catch (e) {
      $("investigationBadge").className = "badge badge-bad";
      $("investigationBadge").textContent = "Failed";
      $("investigationResult").className = "investigation-result empty-state";
      $("investigationResult").innerHTML = renderErrorBlock(e, useMemory ? "Investigation failed" : "Comparison run failed");
      $("memoryResults").className = "memory-results empty-state";
      $("memoryResults").textContent = useMemory ? "No memories to show because the investigation failed." : "Memory was disabled.";
      $("memoryCountBadge").textContent = "0 memories";
      toast(e.message, "error");
    } finally {
      setBusy(btn, false, label, busyLabel);
      otherBtn.disabled = false; evalBtn.disabled = false;
    }
  }

  async function runEvaluation() {
    const incidentId = ensureIncidentSelected();
    if (!incidentId) return;
    const { budget, max_tokens } = getInvestigationControls();
    const btn = $("runEvalBtn");
    const b1 = $("runInvestigationBtn"), b2 = $("runNoMemoryBtn");
    setBusy(btn, true, "Run A/B evaluation", "Running A/B evaluation…");
    b1.disabled = true; b2.disabled = true;
    $("investigationBadge").className = "badge badge-info";
    $("investigationBadge").textContent = "Running evaluation…";
    $("investigationResult").className = "investigation-result empty-state";
    $("investigationResult").textContent = "Running memory-enabled and memory-disabled investigations for comparison…";
    $("memoryResults").className = "memory-results empty-state";
    $("memoryResults").textContent = "Retrieving memories from Hindsight for the memory-enabled run…";
    $("memoryCountBadge").textContent = "…";
    try {
      const data = await api(`/api/incidents/${encodeURIComponent(incidentId)}/evaluate`, {
        method: "POST",
        body: JSON.stringify({ use_memory: true, budget, max_tokens }),
      });
      state.lastInvestigation = { type: "evaluate", incidentId, payload: data };
      renderEvaluation(data);
      await loadIncidents();
      state.selectedIncidentId = incidentId;
      syncInvestigateSelect();
      toast("A/B evaluation complete.", "success");
    } catch (e) {
      $("investigationBadge").className = "badge badge-bad";
      $("investigationBadge").textContent = "Failed";
      $("investigationResult").className = "investigation-result empty-state";
      $("investigationResult").innerHTML = renderErrorBlock(e, "Evaluation failed");
      $("memoryResults").className = "memory-results empty-state";
      $("memoryResults").textContent = "No memories to show because the evaluation failed.";
      $("memoryCountBadge").textContent = "0 memories";
      toast(e.message, "error");
    } finally {
      setBusy(btn, false, "Run A/B evaluation", "Running A/B evaluation…");
      b1.disabled = false; b2.disabled = false;
    }
  }

  function renderErrorBlock(err, title) {
    const detail = err.data?.detail;
    let extra = "";
    if (detail && typeof detail === "object") {
      if (detail.hindsight_error) extra += `<div style="margin-top:8px"><strong>Hindsight error:</strong> ${escapeHtml(formatErrorValue(detail.hindsight_error))}</div>`;
      if (detail.hindsight_error_detail) extra += `<div style="margin-top:8px"><strong>Hindsight detail:</strong> ${escapeHtml(formatErrorValue(detail.hindsight_error_detail))}</div>`;
      if (detail.groq_error) extra += `<div style="margin-top:8px"><strong>Groq error:</strong> ${escapeHtml(formatErrorValue(detail.groq_error))}</div>`;
      if (detail.hint) extra += `<div style="margin-top:8px"><strong>Hint:</strong> ${escapeHtml(detail.hint)}</div>`;
      if (detail.error && detail.error !== err.message) extra += `<div style="margin-top:8px">${escapeHtml(detail.error)}</div>`;
    }
    return `<div class="warn-box"><h3>${escapeHtml(title)}</h3><p style="margin:0;font-size:13px;color:#6a3a3a;line-height:1.7">${escapeHtml(err.message)}${extra}</p></div>`;
  }
  function renderInvestigation(investigation, opts = {}) {
    const mode = opts.mode || (investigation.memory_enabled ? "memory" : "no-memory");
    const analysis = investigation.analysis || {};
    const memories = investigation.recalled_memories || [];
    const badge = $("investigationBadge");
    if (mode === "memory") {
      badge.className = "badge badge-ok";
      badge.textContent = "Memory enabled";
    } else {
      badge.className = "badge badge-warn";
      badge.textContent = "Memory disabled (comparison)";
    }

    // Evidence panel
    const recallMeta = investigation.recall_meta || {};
    const evidenceSummary = recallMeta.evidence_summary || null;
    $("memoryCountBadge").className = "badge badge-info";
    $("memoryCountBadge").textContent = recallMeta.raw_count && recallMeta.raw_count !== memories.length
      ? `${memories.length} curated / ${recallMeta.raw_count} raw memories`
      : `${memories.length} memor${memories.length === 1 ? "y" : "ies"}`;
    renderMemories(memories, { disabled: mode !== "memory" });

    // Analysis panel
    const conf = (analysis.confidence || "low").toLowerCase();
    const confPill = conf === "high" ? "good" : conf === "medium" ? "warn" : "bad";
    const memPill = analysis.memory_used ? "good" : "warn";
    const similarIds = analysis.similar_incident_ids || [];
    const causes = analysis.likely_root_causes || [];
    const steps = analysis.recommended_investigation_steps || [];
    const fixes = analysis.recommended_fixes || [];
    const gaps = analysis.evidence_gaps || [];
    const warnings = analysis.warnings || [];

    let html = `
      <div class="result-section">
        <div class="kv">
          <span class="pill ${confPill}">Confidence: ${escapeHtml(conf)}</span>
          <span class="pill ${memPill}">Memory used: ${analysis.memory_used ? "yes" : "no"}</span>
          <span class="pill info">Similar incidents: ${similarIds.length}</span>
          ${investigation.investigation_id ? `<span class="pill">Run: ${escapeHtml(investigation.investigation_id)}</span>` : ""}
        </div>
        <div class="result-summary">${escapeHtml(analysis.summary || "No summary returned.")}</div>
        ${analysis.confidence_reason ? `<p class="form-hint" style="margin-top:10px"><strong>Confidence reason:</strong> ${escapeHtml(analysis.confidence_reason)}</p>` : ""}
        ${similarIds.length ? `<div class="rec-meta" style="margin-top:10px">${similarIds.map(id => `<span class="tag id">${escapeHtml(id)}</span>`).join("")}</div>` : ""}
      </div>
    `;

    if (evidenceSummary) {
      html += `
        <div class="result-section">
          <h3>Evidence quality (deduplicated)</h3>
          <div class="rec-meta">
            <span class="pill info">distinct IDs: ${escapeHtml(String(evidenceSummary.distinct_incident_ids?.length ?? 0))}</span>
            <span class="tag worked">verified root causes: ${escapeHtml(String(evidenceSummary.verified_root_cause_count ?? 0))}</span>
            <span class="tag worked">successful fixes: ${escapeHtml(String(evidenceSummary.successful_fix_count ?? 0))}</span>
            <span class="tag failed">failed fixes: ${escapeHtml(String(evidenceSummary.failed_fix_count ?? 0))}</span>
            <span class="tag risky">risky mitigations: ${escapeHtml(String(evidenceSummary.risky_temporary_mitigation_count ?? 0))}</span>
            <span class="tag hypothesis">unverified/hypotheses: ${escapeHtml(String((evidenceSummary.hypothesis_count ?? 0) + (evidenceSummary.unverified_observation_count ?? 0)))}</span>
            <span class="pill warn">duplicates dropped: ${escapeHtml(String(evidenceSummary.duplicate_count ?? 0))}</span>
          </div>
          <p class="form-hint">${escapeHtml(evidenceSummary.confidence_note || "Repeated memories are not independent corroboration.")}</p>
        </div>
      `;
    }

    html += `
      <div class="result-section">
        <h3>Likely root causes</h3>
        ${causes.length ? `<div class="card-list">${causes.map(c => `
          <div class="rec-card">
            <h4>${escapeHtml(c.cause || "")}</h4>
            <p><strong>Evidence:</strong> ${escapeHtml(c.evidence || "No evidence provided.")}</p>
            <div class="rec-meta">
              <span class="pill ${c.confidence === "high" ? "good" : c.confidence === "medium" ? "warn" : "bad"}">confidence: ${escapeHtml(c.confidence || "low")}</span>
              <span class="tag ${c.evidence_status === "verified" ? "worked" : c.evidence_status === "failed" ? "failed" : "hypothesis"}">${escapeHtml(c.evidence_status || "hypothesis")}</span>
              ${(c.based_on_incident_ids || []).length
                ? (c.based_on_incident_ids || []).map(id => `<span class="tag id">${escapeHtml(id)}</span>`).join("")
                : `<span class="tag hypothesis">no historical ID cited</span>`}
            </div>
          </div>`).join("")}</div>` : `<div class="empty-state">No root causes returned.</div>`}
      </div>
    `;

    html += `
      <div class="result-section">
        <h3>Recommended investigation steps</h3>
        ${steps.length ? `<div class="card-list">${steps.map((s, i) => `
          <div class="rec-card">
            <h4>${escapeHtml(String(s.priority ?? i + 1))}. ${escapeHtml(s.step || "")}</h4>
            <p>${escapeHtml(s.rationale || "")}</p>
          </div>`).join("")}</div>` : `<div class="empty-state">No steps returned.</div>`}
      </div>
    `;

    html += `
      <div class="result-section">
        <h3>Recommended fixes</h3>
        ${fixes.length ? `<div class="card-list">${fixes.map(f => {
          const ev = f.evidence_type || "hypothesis";
          const evClass = ev === "historical_verified" ? "worked" : ev === "historical_failed" ? "failed" : ev === "historical_partial" ? "risky" : "hypothesis";
          const evLabel = ev === "historical_verified" ? "successful fix (verified)" : ev === "historical_failed" ? "failed fix (caution)" : ev === "historical_partial" ? "partial / risky" : ev === "unverified_observation" ? "unverified observation" : "hypothesis";
          return `
          <div class="rec-card">
            <h4>${escapeHtml(f.fix || "")}</h4>
            <p><strong>Rationale:</strong> ${escapeHtml(f.rationale || "")}</p>
            <div class="rec-meta">
              <span class="tag ${evClass}">${escapeHtml(evLabel)}</span>
              <span class="pill ${f.risk === "high" ? "bad" : f.risk === "medium" ? "warn" : "good"}">risk: ${escapeHtml(f.risk || "medium")}</span>
              ${f.temporary_mitigation ? `<span class="tag risky">temporary mitigation</span>` : ""}
              ${f.requires_engineer_approval ? `<span class="pill warn">engineer approval required</span>` : ""}
              ${(f.based_on_incident_ids || []).length
                ? (f.based_on_incident_ids || []).map(id => `<span class="tag id">${escapeHtml(id)}</span>`).join("")
                : `<span class="tag hypothesis">no historical ID cited</span>`}
            </div>
          </div>`;
        }).join("")}</div>` : `<div class="empty-state">No fixes returned.</div>`}
      </div>
    `;

    if (gaps.length || warnings.length) {
      html += `
        <div class="result-section warn-box">
          <h3>Evidence gaps / warnings</h3>
          ${gaps.length ? `<p style="margin:0 0 6px;font-size:12px;color:#6a5a3a"><strong>Evidence gaps</strong></p><ul class="gap-list">${gaps.map(g => `<li>${escapeHtml(g)}</li>`).join("")}</ul>` : ""}
          ${warnings.length ? `<p style="margin:10px 0 6px;font-size:12px;color:#6a5a3a"><strong>Warnings</strong></p><ul class="warn-list">${warnings.map(w => `<li>${escapeHtml(w)}</li>`).join("")}</ul>` : ""}
        </div>
      `;
    }

    html += `
      <div class="result-section">
        <p class="form-hint">AI output is advisory. Verify root cause and fixes before taking action. Recommendations should cite retrieved incident IDs when historical evidence exists.</p>
      </div>
    `;

    $("investigationResult").className = "investigation-result";
    $("investigationResult").innerHTML = html;

    // Link feedback to investigation
    if (investigation.investigation_id) {
      $("feedbackInvestigationId").value = investigation.investigation_id;
      $("feedbackInvestigationLabel").value = investigation.investigation_id;
    }
  }

  function renderMemories(memories, opts = {}) {
    const box = $("memoryResults");
    if (opts.disabled) {
      box.className = "memory-results empty-state";
      box.textContent = "Memory was disabled for this run. No Hindsight recall was performed.";
      return;
    }
    if (!memories || !memories.length) {
      box.className = "memory-results empty-state";
      box.textContent = "No relevant memories were returned by Hindsight for this query. The agent will rely on the current incident only (and should report low evidence).";
      return;
    }
    box.className = "memory-results";
    box.innerHTML = memories.map((m, idx) => {
      const score = m.score !== undefined && m.score !== null ? Number(m.score) : null;
      const scoreText = score !== null && !Number.isNaN(score) ? score.toFixed(3) : "n/a";
      return `
        <div class="memory-card">
          <div class="memory-card-top">
            <div class="memory-id">Memory #${idx + 1}${m.incident_id ? ` • ${escapeHtml(m.incident_id)}` : ""}</div>
            <div class="badge badge-muted">score: ${escapeHtml(String(scoreText))}</div>
          </div>
          <div class="memory-text">${escapeHtml(m.text || "(no text)")}</div>
          <div class="memory-meta">
            ${m.incident_id ? `<span class="tag id">${escapeHtml(m.incident_id)}</span>` : `<span class="tag">no incident_id</span>`}
            ${m.record_type ? `<span class="tag">${escapeHtml(m.record_type)}</span>` : ""}
            ${m.evidence_class ? `<span class="tag ${m.verified ? "worked" : m.evidence_class === "failed_fix" ? "failed" : m.evidence_class === "risky_temporary_mitigation" ? "risky" : "hypothesis"}">${escapeHtml(m.evidence_class.replaceAll("_", " "))}</span>` : ""}
            ${m.verified ? `<span class="tag worked">verified</span>` : ""}
            ${m.outcome ? `<span class="tag ${m.outcome === "worked" ? "worked" : m.outcome === "failed" ? "failed" : ""}">outcome: ${escapeHtml(m.outcome)}</span>` : ""}
            ${m.requires_engineer_approval ? `<span class="tag risky">needs approval</span>` : ""}
            ${m.document_id ? `<span class="tag">doc: ${escapeHtml(shortText(m.document_id, 36))}</span>` : ""}
            ${m.type ? `<span class="tag">type: ${escapeHtml(String(m.type))}</span>` : ""}
          </div>
        </div>
      `;
    }).join("");
  }
  function renderEvaluation(data) {
    const memRun = data.memory_enabled_run || {};
    const noMemRun = data.memory_disabled_run || {};
    const memories = memRun.recalled_memories || [];
    $("memoryCountBadge").className = "badge badge-info";
    $("memoryCountBadge").textContent = `${memories.length} memor${memories.length === 1 ? "y" : "ies"} (memory-enabled run)`;
    renderMemories(memories, { disabled: false });
    $("investigationBadge").className = "badge badge-info";
    $("investigationBadge").textContent = "A/B evaluation";

    const notes = data.comparison_notes || [];
    const withA = memRun.analysis || {};
    const withoutA = noMemRun.analysis || {};

    function miniAnalysis(title, analysis, memoryUsed) {
      const conf = (analysis.confidence || "low").toLowerCase();
      const confPill = conf === "high" ? "good" : conf === "medium" ? "warn" : "bad";
      const ids = analysis.similar_incident_ids || [];
      const fixes = (analysis.recommended_fixes || []).slice(0, 3);
      const causes = (analysis.likely_root_causes || []).slice(0, 2);
      return `
        <div class="rec-card" style="background:#fff">
          <h4>${escapeHtml(title)}</h4>
          <div class="rec-meta" style="margin-bottom:8px">
            <span class="pill ${confPill}">confidence: ${escapeHtml(conf)}</span>
            <span class="pill ${memoryUsed ? "good" : "warn"}">memory: ${memoryUsed ? "enabled" : "disabled"}</span>
            <span class="pill info">cited IDs: ${ids.length}</span>
          </div>
          <p><strong>Summary:</strong> ${escapeHtml(analysis.summary || "—")}</p>
          ${ids.length ? `<p><strong>Similar incident IDs:</strong> ${ids.map(id => `<span class="tag id">${escapeHtml(id)}</span>`).join(" ")}</p>` : `<p><strong>Similar incident IDs:</strong> <span class="muted">none cited</span></p>`}
          ${causes.length ? `<p><strong>Top cause:</strong> ${escapeHtml(causes[0].cause || "")}</p>` : ""}
          ${fixes.length ? `<div style="margin-top:8px"><p style="margin-bottom:4px"><strong>Fix recommendations (sample):</strong></p>
            <ul style="margin:0;padding-left:18px;font-size:12px;color:#5f6f7f;line-height:1.7">
              ${fixes.map(f => `<li>${escapeHtml(f.fix || "")} <span class="tag ${(f.evidence_type === "historical_verified") ? "worked" : (f.evidence_type === "historical_failed") ? "failed" : (f.evidence_type === "historical_partial") ? "risky" : "hypothesis"}">${escapeHtml((f.evidence_type || "hypothesis").replaceAll("_", " "))}</span>${f.requires_engineer_approval ? ` <span class="pill warn">approval required</span>` : ""}</li>`).join("")}
            </ul></div>` : ""}
          ${analysis.confidence_reason ? `<p style="margin-top:8px"><strong>Why:</strong> ${escapeHtml(analysis.confidence_reason)}</p>` : ""}
        </div>
      `;
    }

    const html = `
      <div class="result-section">
        <div class="kv">
          <span class="pill info">A/B evaluation</span>
          <span class="pill good">Memory-enabled recalled: ${memRun.recalled_count ?? memories.length}</span>
          <span class="pill warn">Memory-disabled recalled: ${noMemRun.recalled_count ?? 0}</span>
        </div>
        <div class="result-summary">Comparison of two real Groq runs for the same incident: one with Hindsight recall enabled, one with memory disabled. This demonstrates how retrieved experience changes recommendations.</div>
      </div>
      <div class="result-section">
        <h3>Side-by-side comparison</h3>
        <div class="card-list">
          ${miniAnalysis("Run A — With Hindsight memory (real recall)", withA, true)}
          ${miniAnalysis("Run B — Without memory (comparison)", withoutA, false)}
        </div>
      </div>
      <div class="result-section">
        <h3>What changed</h3>
        ${notes.length ? `<ul class="gap-list" style="color:#355266">${notes.map(n => `<li>${escapeHtml(n)}</li>`).join("")}</ul>` : `<div class="empty-state">No comparison notes.</div>`}
      </div>
      <div class="result-section">
        <p class="form-hint">The memory-enabled run uses actual Hindsight recall results shown in the evidence panel. The memory-disabled run intentionally skips recall. Neither run is a fake.</p>
      </div>
    `;
    $("investigationResult").className = "investigation-result";
    $("investigationResult").innerHTML = html;
  }
  // ---------- Submit incident ----------
  async function handleIncidentSubmit(e) {
    e.preventDefault();
    const form = e.target;
    const btn = $("submitIncidentBtn");
    const fd = new FormData(form);
    const payload = {
      title: String(fd.get("title") || "").trim(),
      description: String(fd.get("description") || "").trim(),
      affected_service: String(fd.get("affected_service") || "").trim(),
      severity: String(fd.get("severity") || "").trim(),
      error_logs: String(fd.get("error_logs") || "").trim(),
      synthetic: fd.get("synthetic") === "on",
    };

    setBusy(btn, true, "Save & retain in Hindsight", "Saving & retaining…");
    try {
      const data = await api("/api/incidents", { method: "POST", body: JSON.stringify(payload) });
      const inc = data.incident;
      const hs = data.hindsight || {};
      await loadIncidents();
      state.selectedIncidentId = inc.incident_id;
      syncInvestigateSelect();
      form.reset();
      if (hs.ok) {
        toast(`Incident ${inc.incident_id} saved and retained in Hindsight.`, "success");
      } else {
        toast(`Incident ${inc.incident_id} saved locally, but Hindsight retain failed: ${hs.error || "unknown error"}`, "error");
      }
      showView("investigate");
      renderSelectedIncident();
    } catch (err) {
      toast(`Failed to create incident: ${err.message}`, "error");
    } finally {
      setBusy(btn, false, "Save & retain in Hindsight", "Saving & retaining…");
    }
  }

  // ---------- Feedback ----------
  async function handleFeedbackSubmit(e) {
    e.preventDefault();
    const incidentId = ensureIncidentSelected();
    if (!incidentId) return;
    const form = e.target;
    const btn = $("submitFeedbackBtn");
    const fd = new FormData(form);
    const payload = {
      outcome: String(fd.get("outcome") || "").trim(),
      root_cause: String(fd.get("root_cause") || "").trim(),
      fix_applied: String(fd.get("fix_applied") || "").trim(),
      investigation_steps: String(fd.get("investigation_steps") || "").trim(),
      notes: String(fd.get("notes") || "").trim(),
      investigation_id: String(fd.get("investigation_id") || "").trim() || null,
    };

    setBusy(btn, true, "Save outcome & retain learning", "Saving feedback…");
    try {
      const data = await api(`/api/incidents/${encodeURIComponent(incidentId)}/feedback`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      const hs = data.hindsight || {};
      await loadIncidents();
      state.selectedIncidentId = incidentId;
      syncInvestigateSelect();
      form.reset();
      // preserve investigation id label cleared by reset
      $("feedbackInvestigationId").value = "";
      $("feedbackInvestigationLabel").value = "";
      if (hs.ok) {
        toast("Feedback saved and retained in Hindsight. Future investigations can learn from this.", "success");
      } else {
        toast(`Feedback saved locally, but Hindsight retain failed: ${hs.error || "unknown error"}`, "error");
      }
      renderSelectedIncident();
      await loadAnalytics();
    } catch (err) {
      toast(`Failed to save feedback: ${err.message}`, "error");
    } finally {
      setBusy(btn, false, "Save outcome & retain learning", "Saving feedback…");
    }
  }
  // ---------- Analytics ----------
  async function loadAnalytics() {
    try {
      const data = await api("/api/analytics");
      state.analytics = data.analytics || null;
      state.incidents = data.incidents || state.incidents;
      renderAnalytics();
      renderRecent();
      renderHistory();
      syncInvestigateSelect();
    } catch (e) {
      // show partial error in analytics area
      console.error("Analytics load failed", e);
      toast(`Failed to load analytics: ${e.message}`, "error");
    }
  }

  function renderAnalytics() {
    const a = state.analytics;
    if (!a) return;
    $("statTotal").textContent = String(a.total_incidents ?? 0);
    $("statOpen").textContent = String(a.open_incidents ?? 0);
    $("statResolved").textContent = String(a.resolved_incidents ?? 0);
    const fo = a.fix_outcomes || {};
    $("statOutcomes").textContent = `${fo.worked ?? 0} / ${fo.failed ?? 0} / ${fo.partial ?? 0}`;
    $("statTotalMeta").textContent = a.total_incidents === 1 ? "1 incident recorded" : `${a.total_incidents ?? 0} incidents recorded`;

    $("anWorked").textContent = String(fo.worked ?? 0);
    $("anFailed").textContent = String(fo.failed ?? 0);
    $("anPartial").textContent = String(fo.partial ?? 0);
    $("anSynthetic").textContent = String(a.synthetic_incidents ?? 0);

    renderBars("rootCauseList", (a.top_recurring_root_causes || []).map(x => ({ label: x.root_cause, count: x.count })), "teal");
    renderBars("serviceList", Object.entries(a.by_service || {}).map(([label, count]) => ({ label, count })).sort((a,b) => b.count - a.count), "navy");
  }

  function renderBars(containerId, items, color) {
    const el = $(containerId);
    if (!items.length) {
      el.className = "bar-list empty-state";
      el.textContent = "No data yet.";
      return;
    }
    const max = Math.max(...items.map(i => i.count || 0), 1);
    el.className = "bar-list";
    el.innerHTML = items.map(item => {
      const pct = Math.round(((item.count || 0) / max) * 100);
      return `
        <div class="bar-row">
          <div class="bar-label" title="${escapeHtml(item.label)}">${escapeHtml(item.label)}</div>
          <div class="bar-track"><div class="bar-fill ${color === "teal" ? "teal" : "navy"}" style="width:${pct}%"></div></div>
          <div class="bar-count">${escapeHtml(String(item.count || 0))}</div>
        </div>
      `;
    }).join("");
  }

  // ---------- Seed demo ----------
  async function seedDemo() {
    const btn = $("quickSeedBtn");
    if (!confirm("Seed synthetic demo incidents? This will create labeled synthetic demo incidents and retain new ones in Hindsight (real API call). Existing demo incidents are skipped. Continue?")) return;
    setBusy(btn, true, "Seed demo data", "Seeding…");
    try {
      const data = await api("/api/demo/seed", { method: "POST" });
      await loadHealth();
      await loadIncidents();
      await loadAnalytics();
      const added = Number(data.added_count ?? (data.created_incident_ids || []).length ?? 0);
      const skipped = Number(data.skipped_count ?? 0);
      const errCount = (data.errors || []).length;
      const parts = [];
      parts.push(`Added ${added} synthetic demo incident${added === 1 ? "" : "s"}`);
      parts.push(`skipped ${skipped} existing`);
      if (errCount) {
        toast(`${parts.join(", ")}. ${errCount} Hindsight retain operation(s) failed (see console).`, "error");
        console.warn("Seed errors", data.errors);
      } else if (added === 0) {
        toast(`${parts.join(", ")}. No duplicates created.`, "success");
      } else {
        toast(`${parts.join(", ")} and retained new incidents in Hindsight.`, "success");
      }
      showView("history");
    } catch (e) {
      toast(`Seed failed: ${e.message}`, "error");
    } finally {
      setBusy(btn, false, "Seed demo data", "Seeding…");
    }
  }


  // ---------- Knowledge / Memory ----------
  async function loadKnowledge() {
    try {
      const data = await api('/api/knowledge');
      state.knowledge = data.knowledge || [];
      renderKnowledgeList();
      return state.knowledge;
    } catch (e) {
      toast(`Failed to load knowledge: ${e.message}`, 'error');
      return [];
    }
  }

  function renderKnowledgeList() {
    const el = $('knowledgeList');
    if (!el) return;
    const items = state.knowledge || [];
    if (!items.length) { el.className = 'memory-results empty-state'; el.textContent = 'No knowledge records yet.'; return; }
    el.className = 'memory-results';
    el.innerHTML = items.map(k => `
      <div class="memory-card">
        <div class="memory-card-top"><div class="memory-id">${escapeHtml(k.knowledge_id || '')} - ${escapeHtml(k.category || 'other')}</div><div class="badge badge-muted">${k.synthetic ? 'synthetic' : 'record'}</div></div>
        <div class="memory-text"><strong>${escapeHtml(k.title || '')}</strong>\n${escapeHtml(shortText(k.content || '', 280))}</div>
        <div class="memory-meta"><span class="tag">source: ${escapeHtml(shortText(k.source || '', 40))}</span><span class="tag">captured: ${escapeHtml(fmtDate(k.created_at))}</span>${(k.tags||[]).slice(0,5).map(t=>'<span class="tag">'+escapeHtml(t)+'</span>').join('')}</div>
      </div>`).join('');
  }

  async function handleKnowledgeSubmit(e) {
    e.preventDefault();
    const form = e.target; const btn = $('saveKnowledgeBtn');
    const fd = new FormData(form);
    const tags = String(fd.get('tags') || '').split(',').map(s=>s.trim()).filter(Boolean);
    const payload = { title: String(fd.get('title')||'').trim(), content: String(fd.get('content')||'').trim(), category: String(fd.get('category')||'other'), source: String(fd.get('source')||'').trim(), tags, synthetic: fd.get('synthetic') === 'on' };
    setBusy(btn, true, 'Save & retain in Hindsight', 'Saving...');
    try {
      const data = await api('/api/knowledge', { method:'POST', body: JSON.stringify(payload) });
      if (data.deduped) { toast('Duplicate knowledge record already exists; skipped.', 'info'); }
      else if (data.hindsight && data.hindsight.ok) { toast(`Knowledge ${data.knowledge.knowledge_id} saved and retained in Hindsight.`, 'success'); }
      else { toast(`Knowledge saved locally, but Hindsight retain failed: ${(data.hindsight && data.hindsight.error) || 'unknown error'}`, 'error'); }
      form.reset();
      await loadKnowledge(); renderKnowledgeHub();
    } catch (err) { toast(`Failed to save knowledge: ${err.message}`, 'error'); }
    finally { setBusy(btn, false, 'Save & retain in Hindsight', 'Saving...'); }
  }

  async function handleAskSubmit(e) {
    e.preventDefault();
    const btn = $('askBtn'); const q = $('askQuestion').value.trim();
    if (!q) return;
    setBusy(btn, true, 'Ask with memory', 'Recalling + answering...');
    $('askBadge').className = 'badge badge-info'; $('askBadge').textContent = 'Running';
    $('askAnswer').className = 'investigation-result empty-state'; $('askAnswer').textContent = 'Recalling memories from Hindsight and generating answer with Groq...';
    $('askEvidence').className = 'memory-results empty-state'; $('askEvidence').textContent = 'Retrieving...';
    try {
      const data = await api('/api/knowledge/ask', { method:'POST', body: JSON.stringify({ question:q, budget: $('askBudget').value || 'mid', max_tokens: Math.max(256, Math.min(8192, parseInt($('askMaxTokens').value||'2048',10)||2048)) }) });
      renderAskAnswer(data);
      toast('Answer generated from retrieved memory.', 'success');
    } catch (err) {
      $('askBadge').className = 'badge badge-bad'; $('askBadge').textContent = 'Failed';
      $('askAnswer').className = 'investigation-result empty-state'; $('askAnswer').innerHTML = renderErrorBlock(err, 'Knowledge question failed');
      $('askEvidence').className = 'memory-results empty-state'; $('askEvidence').textContent = 'No evidence to show because the request failed.';
      $('askEvidenceCount').textContent = '0 memories';
      toast(err.message, 'error');
    } finally { setBusy(btn, false, 'Ask with memory', 'Recalling + answering...'); }
  }

  function renderAskAnswer(data) {
    const ans = data.answer || {}; const memories = data.recalled_memories || [];
    $('askBadge').className = 'badge badge-ok'; $('askBadge').textContent = 'Answered';
    $('askEvidenceCount').textContent = `${memories.length} memor${memories.length===1?'y':'ies'}`;
    renderMemoriesInto('askEvidence', memories, { disabled:false });
    const evidence = ans.supporting_evidence || [];
    const uncertainties = ans.uncertainties || [];
    const next = ans.recommended_next_actions || [];
    $('askAnswer').className = 'investigation-result';
    $('askAnswer').innerHTML = `
      <div class="result-section"><div class="kv"><span class="pill ${ans.confidence==='high'?'good':ans.confidence==='medium'?'warn':'bad'}">Confidence: ${escapeHtml(ans.confidence||'low')}</span><span class="pill info">Evidence items: ${memories.length}</span></div>
      <div class="result-summary">${escapeHtml(ans.answer || 'No answer returned.')}</div>
      ${ans.confidence_reason ? `<p class="form-hint" style="margin-top:10px"><strong>Why:</strong> ${escapeHtml(ans.confidence_reason)}</p>` : ''}</div>
      <div class="result-section"><h3>Supporting evidence</h3>${evidence.length?'<div class="card-list">'+evidence.map(e=>`<div class="rec-card"><h4>${escapeHtml(e.source_id||'source')}</h4><p>${escapeHtml(e.claim||'')}</p><p class="muted">${escapeHtml(e.why_relevant||'')}</p></div>`).join('')+'</div>':'<div class="empty-state">No structured evidence citations returned.</div>'}</div>
      <div class="result-section"><h3>Uncertainties / next actions</h3>${uncertainties.length?'<ul class="gap-list">'+uncertainties.map(u=>`<li>${escapeHtml(u)}</li>`).join('')+'</ul>':'<p class="form-hint">No uncertainties listed.</p>'}${next.length?'<ul class="gap-list" style="margin-top:8px">'+next.map(n=>`<li>${escapeHtml(n)}</li>`).join('')+'</ul>':''}</div>`;
  }

  function renderMemoriesInto(containerId, memories, opts={}) {
    const box = $(containerId); if (!box) return;
    if (opts.disabled) { box.className='memory-results empty-state'; box.textContent='Memory disabled; no recall performed.'; return; }
    if (!memories || !memories.length) { box.className='memory-results empty-state'; box.textContent='No relevant memories were returned by Hindsight for this query.'; return; }
    box.className='memory-results';
    box.innerHTML = memories.map((m, idx) => {
      const score = m.score !== undefined && m.score !== null ? Number(m.score) : null;
      const scoreText = score !== null && !Number.isNaN(score) ? score.toFixed(3) : 'n/a';
      const inc = m.incident_id ? `<span class="tag id">${escapeHtml(m.incident_id)}</span>` : '';
      const rt = m.record_type ? `<span class="tag">${escapeHtml(m.record_type)}</span>` : '';
      const doc = m.document_id ? `<span class="tag">doc: ${escapeHtml(shortText(m.document_id,36))}</span>` : '';
      const out = m.outcome ? `<span class="tag ${m.outcome==='worked'?'worked':m.outcome==='failed'?'failed':''}">outcome: ${escapeHtml(m.outcome)}</span>` : '';
      return `<div class="memory-card"><div class="memory-card-top"><div class="memory-id">Memory #${idx+1}${m.incident_id?` - ${escapeHtml(m.incident_id)}`:''}</div><div class="badge badge-muted">score: ${escapeHtml(String(scoreText))}</div></div>
      <div class="memory-text">${escapeHtml(m.text || '(no text)')}</div>
      <div class="memory-meta">${inc}${rt}${doc}${out}</div></div>`;
    }).join('');
  }

  // ---------- Meetings ----------
  async function loadMeetings() {
    try { const data = await api('/api/meetings'); state.meetings = data.meetings || []; renderMeetings(); renderKnowledgeHub(); return state.meetings; }
    catch(e){ toast(`Failed to load meetings: ${e.message}`, 'error'); return []; }
  }
  function renderMeetings() {
    const el = $('meetingsList'); if (!el) return; const items = state.meetings || [];
    if (!items.length) { el.className='memory-results empty-state'; el.textContent='No meetings yet.'; return; }
    el.className='memory-results';
    el.innerHTML = items.map(m => {
      const a = m.analysis || null;
      const decisions = (a && a.decisions ? a.decisions : []).length; const actions = (a && a.action_items ? a.action_items : []).length;
      const summary = a && a.summary ? `\n\nSummary: ${escapeHtml(shortText(a.summary,220))}` : '';
      return `<div class="memory-card"><div class="memory-card-top"><div class="memory-id">${escapeHtml(m.meeting_id||'')} ${m.meeting_date?`- ${escapeHtml(m.meeting_date)}`:''}</div><div>${a?'<span class="badge badge-ok">analyzed</span>':'<span class="badge badge-warn">not analyzed</span>'}</div></div>
        <div class="memory-text"><strong>${escapeHtml(m.title||'')}</strong>\n${escapeHtml(shortText(m.notes||'',220))}${summary}</div>
        <div class="memory-meta"><span class="tag">source: ${escapeHtml(shortText(m.source||'',30))}</span><span class="tag">decisions: ${decisions}</span><span class="tag">actions: ${actions}</span>${m.project_id?`<span class="tag id">${escapeHtml(m.project_id)}</span>`:''}</div>
        <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap"><button class="btn btn-secondary btn-sm" data-analyze-meeting="${escapeHtml(m.meeting_id)}">Analyze & retain</button></div></div>`;
    }).join('');
    $$('#meetingsList [data-analyze-meeting]').forEach(btn => btn.addEventListener('click', () => analyzeMeeting(btn.dataset.analyzeMeeting)));
  }
  async function handleMeetingSubmit(e){
    e.preventDefault(); const form=e.target; const btn=$('saveMeetingBtn'); const fd=new FormData(form);
    const participants = String(fd.get('participants')||'').split(',').map(s=>s.trim()).filter(Boolean);
    const payload = { title:String(fd.get('title')||'').trim(), meeting_date:String(fd.get('meeting_date')||'').trim(), participants, notes:String(fd.get('notes')||'').trim(), source:String(fd.get('source')||'manual_entry').trim() || 'manual_entry', synthetic:false };
    setBusy(btn,true,'Save meeting','Saving...');
    try { const data = await api('/api/meetings',{method:'POST',body:JSON.stringify(payload)}); toast(`Meeting ${data.meeting.meeting_id} saved.`, 'success'); form.reset(); await loadMeetings(); }
    catch(err){ toast(`Failed to save meeting: ${err.message}`, 'error'); }
    finally{ setBusy(btn,false,'Save meeting','Saving...'); }
  }
  async function analyzeMeeting(meetingId){
    if(!meetingId) return;
    try {
      toast('Analyzing meeting with Groq and retaining to Hindsight...', 'info');
      const data = await api(`/api/meetings/${encodeURIComponent(meetingId)}/analyze`, {method:'POST', body: JSON.stringify({retain:true})});
      if (data.hindsight && data.hindsight.ok) toast('Meeting analyzed and retained in Hindsight.', 'success');
      else toast(`Meeting analyzed, but Hindsight retain failed: ${(data.hindsight && data.hindsight.error) || 'unknown'}`, 'error');
      await loadMeetings();
    } catch(err){ toast(`Meeting analysis failed: ${err.message}`, 'error'); }
  }

  // ---------- Projects ----------
  async function loadProjects() {
    try { const data = await api('/api/projects'); state.projects = data.projects || []; renderProjects(); return state.projects; }
    catch(e){ toast(`Failed to load projects: ${e.message}`, 'error'); return []; }
  }
  function renderProjects(){
    const sel = $('projectSelect'); const sel2 = $('projectUpdateSelect');
    const items = state.projects || [];
    const opts = '<option value="">Select a project...</option>' + items.map(p => `<option value="${escapeHtml(p.project_id)}">${escapeHtml(p.project_id)} - ${escapeHtml(shortText(p.name,50))} (${escapeHtml(p.status||'')})</option>`).join('');
    if (sel) sel.innerHTML = opts;
    if (sel2) sel2.innerHTML = opts;
    if (state.selectedProjectId) { if(sel) sel.value = state.selectedProjectId; if(sel2) sel2.value = state.selectedProjectId; }
    renderProjectDetails();
    renderKnowledgeHub();
  }
  async function handleProjectSubmit(e){
    e.preventDefault(); const form=e.target; const btn=$('saveProjectBtn'); const fd=new FormData(form);
    const payload = { name:String(fd.get('name')||'').trim(), description:String(fd.get('description')||'').trim(), owner:String(fd.get('owner')||'').trim(), status:String(fd.get('status')||'active'), synthetic: fd.get('synthetic')==='on' };
    setBusy(btn,true,'Create project','Creating...');
    try { const data = await api('/api/projects',{method:'POST',body:JSON.stringify(payload)}); state.selectedProjectId = data.project.project_id; toast(`Project ${data.project.project_id} created.`, 'success'); form.reset(); await loadProjects(); }
    catch(err){ toast(`Failed to create project: ${err.message}`, 'error'); }
    finally{ setBusy(btn,false,'Create project','Creating...'); }
  }
  async function handleProjectUpdateSubmit(e){
    e.preventDefault(); const form=e.target; const btn=$('saveProjectUpdateBtn'); const projectId = $('projectUpdateSelect').value;
    if(!projectId){ toast('Select a project first.', 'error'); return; }
    const fd=new FormData(form);
    const payload = { kind:String(fd.get('kind')||'note'), title:String(fd.get('title')||'').trim(), content:String(fd.get('content')||'').trim(), source:String(fd.get('source')||'manual_entry').trim()||'manual_entry', synthetic:false };
    setBusy(btn,true,'Add update & retain','Saving...');
    try { const data = await api(`/api/projects/${encodeURIComponent(projectId)}/updates`, {method:'POST', body:JSON.stringify(payload)}); if(data.hindsight && data.hindsight.ok) toast('Project update saved and retained in Hindsight.','success'); else toast(`Update saved locally, but Hindsight retain failed: ${(data.hindsight && data.hindsight.error)||'unknown'}`,'error'); form.reset(); $('projectUpdateSelect').value = projectId; state.selectedProjectId = projectId; await loadProjects(); await renderProjectDetails(projectId); }
    catch(err){ toast(`Failed to save project update: ${err.message}`,'error'); }
    finally{ setBusy(btn,false,'Add update & retain','Saving...'); }
  }
  async function renderProjectDetails(projectId = null){
    const id = projectId || ($('projectSelect') && $('projectSelect').value) || state.selectedProjectId || '';
    const box = $('projectDetails'); if(!box) return;
    if(!id){ box.className='incident-details empty-state'; box.textContent='Select a project to see details.'; return; }
    try {
      const data = await api(`/api/projects/${encodeURIComponent(id)}`);
      state.selectedProjectId = id;
      const p = data.project; const updates = data.updates || [];
      box.className='incident-details';
      box.innerHTML = `<div class="detail-card"><div class="detail-top"><div><div class="detail-id">${escapeHtml(p.project_id)}</div><h3 class="detail-title">${escapeHtml(p.name||'')}</h3></div><div>${statusBadge(p.status)}</div></div>
        <div class="detail-meta"><span><strong>Owner:</strong> ${escapeHtml(p.owner||'-')}</span><span><strong>Updates:</strong> ${updates.length}</span><span><strong>Created:</strong> ${escapeHtml(fmtDate(p.created_at))}</span></div>
        <div class="detail-block"><div class="detail-label">Description</div><div class="detail-text">${escapeHtml(p.description||'(none)')}</div></div>
        <div class="detail-block"><div class="detail-label">Recent updates</div>${updates.length?'<div class="card-list">'+updates.slice(0,8).map(u=>`<div class="rec-card"><h4>${escapeHtml(u.kind)}: ${escapeHtml(u.title||'')}</h4><p>${escapeHtml(shortText(u.content||'',220))}</p><div class="rec-meta"><span class="tag">${escapeHtml(u.update_id||'')}</span><span class="tag">${escapeHtml(fmtDate(u.created_at))}</span><span class="tag">source: ${escapeHtml(shortText(u.source||'',24))}</span></div></div>`).join('')+'</div>':'<div class="empty-state">No updates yet.</div>'}</div></div>`;
    } catch(err){ box.className='incident-details empty-state'; box.textContent = `Failed to load project: ${err.message}`; }
  }
  async function handleProjectAsk(e){
    e.preventDefault(); const id = ($('projectSelect') && $('projectSelect').value) || state.selectedProjectId; const q = $('projectQuestion').value.trim(); const btn=$('projectAskBtn');
    if(!id){ toast('Select a project first.','error'); return; }
    if(!q){ toast('Enter a project question.','error'); return; }
    setBusy(btn,true,'Ask project question','Asking...');
    $('projectAnswer').className='investigation-result empty-state'; $('projectAnswer').textContent='Recalling project memory from Hindsight and generating answer...';
    try {
      const data = await api(`/api/projects/${encodeURIComponent(id)}/ask`, {method:'POST', body: JSON.stringify({question:q, budget:'mid', max_tokens:2048})});
      const a = data.answer || {}; const mems = data.recalled_memories || [];
      $('projectAnswer').className='investigation-result';
      $('projectAnswer').innerHTML = `<div class="result-section"><div class="kv"><span class="pill ${a.confidence==='high'?'good':a.confidence==='medium'?'warn':'bad'}">Confidence: ${escapeHtml(a.confidence||'low')}</span><span class="pill info">Status: ${escapeHtml(a.status_assessment||'unknown')}</span><span class="pill info">Evidence: ${mems.length}</span></div><div class="result-summary">${escapeHtml(a.answer||'No answer')}</div>${a.confidence_reason?`<p class="form-hint" style="margin-top:10px"><strong>Why:</strong> ${escapeHtml(a.confidence_reason)}</p>`:''}</div>
      <div class="result-section"><h3>Evidence / uncertainties</h3>${(a.evidence||[]).length?'<ul class="gap-list">'+(a.evidence||[]).map(ev=>`<li><strong>${escapeHtml(ev.source_id||'source')}:</strong> ${escapeHtml(ev.claim||'')}</li>`).join('')+'</ul>':'<p class="form-hint">No structured evidence returned.</p>'}${(a.uncertainties||[]).length?`<p class="form-hint" style="margin-top:8px"><strong>Uncertainties:</strong> ${escapeHtml((a.uncertainties||[]).join(' | '))}</p>`:''}</div>`;
      toast('Project answer generated.', 'success');
    } catch(err){ $('projectAnswer').className='investigation-result empty-state'; $('projectAnswer').innerHTML = renderErrorBlock(err,'Project question failed'); toast(err.message,'error'); }
    finally{ setBusy(btn,false,'Ask project question','Asking...'); }
  }

  // ---------- Knowledge Hub / Proactive ----------
  function renderKnowledgeHub(){
    const el = $('knowledgeHub'); if(!el) return;
    const items = [];
    (state.knowledge||[]).forEach(k => items.push({type:'Knowledge', id:k.knowledge_id, title:k.title, text:k.content, meta:`${k.category} · ${k.source||''}`, when:k.created_at}));
    (state.meetings||[]).forEach(m => items.push({type:'Meeting', id:m.meeting_id, title:m.title, text:(m.analysis && m.analysis.summary) || m.notes, meta:`${m.source||''}${m.meeting_date?` · ${m.meeting_date}`:''}`, when:m.created_at}));
    (state.projects||[]).forEach(p => items.push({type:'Project', id:p.project_id, title:p.name, text:p.description || p.status, meta:`status: ${p.status||''}`, when:p.created_at}));
    items.sort((a,b)=>String(b.when||'').localeCompare(String(a.when||'')));
    if(!items.length){ el.className='memory-results empty-state'; el.textContent='No records yet.'; return; }
    el.className='memory-results';
    el.innerHTML = items.slice(0,50).map(i => `<div class="memory-card"><div class="memory-card-top"><div class="memory-id">${escapeHtml(i.type)} · ${escapeHtml(i.id||'')}</div><div class="badge badge-muted">${escapeHtml(fmtDate(i.when))}</div></div><div class="memory-text"><strong>${escapeHtml(i.title||'')}</strong>\n${escapeHtml(shortText(i.text||'',260))}</div><div class="memory-meta"><span class="tag">${escapeHtml(i.meta||'')}</span></div></div>`).join('');
  }

  async function loadProactive(){
    const box = $('proactiveSignals'); if(box){ box.className='memory-results empty-state'; box.textContent='Loading signals from stored records...'; }
    try {
      const data = await api('/api/proactive');
      state.signals = data.signals || [];
      renderProactive();
    } catch(err){ if(box){ box.className='memory-results empty-state'; box.textContent = `Failed to load signals: ${err.message}`; } toast(err.message,'error'); }
  }
  function renderProactive(){
    const box = $('proactiveSignals'); if(!box) return; const items = state.signals || [];
    if(!items.length){ box.className='memory-results empty-state'; box.textContent='No proactive signals detected from current records.'; return; }
    box.className='memory-results';
    box.innerHTML = items.map(s => `<div class="memory-card"><div class="memory-card-top"><div class="memory-id">${escapeHtml(s.type||'signal')}</div><div class="badge ${s.severity==='high'?'badge-bad':s.severity==='medium'?'badge-warn':'badge-muted'}">${escapeHtml(s.severity||'low')}</div></div>
      <div class="memory-text"><strong>${escapeHtml(s.title||'')}</strong>\n${escapeHtml(s.explanation||'')}</div>
      <div class="detail-block"><div class="detail-label">Evidence</div>${(s.evidence||[]).length?'<ul class="gap-list">'+(s.evidence||[]).map(ev=>`<li><strong>${escapeHtml(ev.source_type||'source')} ${escapeHtml(ev.source_id||'')}</strong>: ${escapeHtml(ev.label||ev.detail||'')}</li>`).join('')+'</ul>':'<p class="form-hint">No evidence listed.</p>'}</div>
      <div class="memory-meta"><span class="tag">action: ${escapeHtml(shortText(s.recommended_action||'',80))}</span></div></div>`).join('');
  }

  async function refreshAll() {
    const btn = $("refreshBtn");
    setBusy(btn, true, "Refresh", "Refreshing…");
    try {
      await Promise.all([loadHealth(), loadIncidents(), loadAnalytics()]);
      // preserve selected incident details
      renderSelectedIncident();
      toast("Data refreshed.", "success");
    } catch (e) {
      toast(`Refresh failed: ${e.message}`, "error");
    } finally {
      setBusy(btn, false, "Refresh", "Refreshing…");
    }
  }

  // ---------- Init ----------
  function wireEvents() {
    $("incidentForm").addEventListener("submit", handleIncidentSubmit);
    $("feedbackForm").addEventListener("submit", handleFeedbackSubmit);
    $("runInvestigationBtn").addEventListener("click", () => runInvestigation(true));
    $("runNoMemoryBtn").addEventListener("click", () => runInvestigation(false));
    $("runEvalBtn").addEventListener("click", runEvaluation);
    $("quickSeedBtn").addEventListener("click", seedDemo);
    $("refreshBtn").addEventListener("click", refreshAll);
    $("investigateIncidentSelect").addEventListener("change", (e) => {
      state.selectedIncidentId = e.target.value || null;
      renderSelectedIncident();
    });
    $("historySearch").addEventListener("input", renderHistory);
    const kf = $("knowledgeForm"); if (kf) kf.addEventListener("submit", handleKnowledgeSubmit);
    const af = $("askForm"); if (af) af.addEventListener("submit", handleAskSubmit);
    const mf = $("meetingForm"); if (mf) mf.addEventListener("submit", handleMeetingSubmit);
    const pf = $("projectForm"); if (pf) pf.addEventListener("submit", handleProjectSubmit);
    const puf = $("projectUpdateForm"); if (puf) puf.addEventListener("submit", handleProjectUpdateSubmit);
    const ps = $("projectSelect"); if (ps) ps.addEventListener("change", (e)=>{ state.selectedProjectId = e.target.value || null; renderProjectDetails(state.selectedProjectId); const u=$("projectUpdateSelect"); if(u) u.value = state.selectedProjectId || ''; });
    const pus = $("projectUpdateSelect"); if (pus) pus.addEventListener("change", (e)=>{ state.selectedProjectId = e.target.value || state.selectedProjectId; const s2=$("projectSelect"); if(s2 && e.target.value) s2.value=e.target.value; renderProjectDetails(state.selectedProjectId); });
    const paf = $("projectAskForm"); if (paf) paf.addEventListener("submit", handleProjectAsk);
    const rpb = $("refreshProactiveBtn"); if (rpb) rpb.addEventListener("click", loadProactive);
  }

  async function init() {
    wireNav();
    wireEvents();
    showView("overview");
    // Initial load
    await Promise.allSettled([loadHealth(), loadIncidents(), loadAnalytics(), loadKnowledge(), loadMeetings(), loadProjects(), loadProactive()]);
    renderSelectedIncident();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();

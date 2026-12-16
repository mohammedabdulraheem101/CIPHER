(() => {
  'use strict';

  const state = {
    apiReachable: false,
    health: { api: null, hindsight: null, groq: null },
    incidents: [],
    analytics: null,
    proactive: null,
    knowledge: [],
    meetings: [],
    projects: [],
    selectedProjectId: null,
    selectedId: 'INC-2841',
    currentView: 'overview',
    currentFilter: 'all',
    lastAskResult: null,
    lastProjectAsk: null,
    lastEvalByIncident: {},
    lastAgentByIncident: {},
    conversations: [],
    activeConversationId: null,
    chatBusy: false,
    briefingBusy: false,
    chatIncidentId: '',
  };

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const escapeHtml = (value) =>
    String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');

  const shortText = (text, max = 120) => {
    const clean = String(text || '').trim().replace(/\s+/g, ' ');
    return clean.length > max ? clean.slice(0, max - 1) + '…' : clean;
  };

  const fmtDate = (iso) => {
    if (!iso) return '—';
    const d = new Date(String(iso).replace(' ', 'T'));
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString([], { year: 'numeric', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit' });
  };

  const relTime = (iso) => {
    if (!iso) return 'Just now';
    const d = new Date(String(iso).replace(' ', 'T'));
    if (Number.isNaN(d.getTime())) return iso;
    const mins = Math.max(1, Math.floor((Date.now() - d.getTime()) / 60000));
    if (mins < 60) return `Opened ${mins}m ago`;
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return `Opened ${hrs}h ago`;
    return `Opened ${Math.floor(hrs / 24)}d ago`;
  };

  function renderSafeMarkdown(raw) {
    const escaped = escapeHtml(raw || '');
    const blocks = [];
    const withPlaceholders = escaped.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, _lang, code) => {
      const idx = blocks.length;
      blocks.push(`<pre><code>${code.trim()}</code></pre>`);
      return `@@CODEBLOCK_${idx}@@`;
    });
    const formatInline = (s) =>
      s
        .replace(/`([^`]+)`/g, '<code>$1</code>')
        .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
        .replace(/\*([^*]+)\*/g, '<em>$1</em>');
    const out = [];
    let inUl = false;
    for (const line of withPlaceholders.split(/\r?\n/)) {
      const trimmed = line.trim();
      const cb = trimmed.match(/^@@CODEBLOCK_(\d+)@@$/);
      if (cb) {
        if (inUl) { out.push('</ul>'); inUl = false; }
        out.push(blocks[Number(cb[1])]);
        continue;
      }
      if (!trimmed) {
        if (inUl) { out.push('</ul>'); inUl = false; }
        continue;
      }
      const ul = trimmed.match(/^[-*]\s+(.+)$/);
      if (ul) {
        if (!inUl) { out.push('<ul>'); inUl = true; }
        out.push(`<li>${formatInline(ul[1])}</li>`);
        continue;
      }
      if (inUl) { out.push('</ul>'); inUl = false; }
      const h = trimmed.match(/^(#{1,3})\s+(.+)$/);
      if (h) {
        out.push(`<p><strong>${formatInline(h[2])}</strong></p>`);
        continue;
      }
      out.push(`<p>${formatInline(trimmed)}</p>`);
    }
    if (inUl) out.push('</ul>');
    return out.join('');
  }

  function provenanceLabel(item) {
    if (item.synthetic_provenance_known === true) return item.synthetic ? 'synthetic' : 'live';
    return item.synthetic ? 'synthetic (provenance unknown)' : 'provenance unknown';
  }

  const toast = $('#toast');
  const showToast = (message) => {
    toast.firstChild.textContent = message + ' ';
    toast.classList.add('show');
    clearTimeout(window.toastTimer);
    window.toastTimer = setTimeout(() => toast.classList.remove('show'), 3600);
  };

  async function api(path, options = {}) {
    const opts = {
      headers: {
        Accept: 'application/json',
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...(options.headers || {}),
      },
      ...options,
    };
    const res = await fetch(path, opts);
    const text = await res.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { raw: text };
      }
    }
    if (!res.ok) {
      if (res.status === 404 && typeof text === 'string' && /<html[\s>]/i.test(text)) {
        throw new Error('CIPHER API unavailable. Start the FastAPI backend via uvicorn backend.main:app or scripts/start_backend.sh.');
      }
      const detail = data?.detail;
      const detailErr = detail && typeof detail === 'object' ? detail.error : null;
      const msg =
        typeof detail === 'string'
          ? detail
          : (typeof detailErr === 'string' ? detailErr : detailErr?.message) ||
            detail?.hindsight_error ||
            detail?.message ||
            detail?.summary ||
            data?.message ||
            `Request failed (${res.status})`;
      const err = new Error(msg);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  const severityMeta = {
    critical: { priority: 'P1', barClass: 'critical-bar', pillClass: 'red', color: 'var(--red)', status: 'INVESTIGATING' },
    high: { priority: 'P2', barClass: 'high-bar', pillClass: 'orange', color: 'var(--orange)', status: 'MITIGATING' },
    medium: { priority: 'P3', barClass: 'medium-bar', pillClass: 'yellow', color: 'var(--yellow)', status: 'MONITORING' },
    low: { priority: 'P4', barClass: 'medium-bar', pillClass: 'yellow', color: 'var(--yellow)', status: 'TRIAGE' },
  };

  const fallbackDetails = {
    'INC-2841': {
      incident_id: 'INC-2841',
      title: 'Suspicious OAuth activity',
      severity: 'critical',
      status: 'open',
      affected_service: 'Identity platform',
      created_at_label: 'Opened 18m ago',
      description: 'Three unfamiliar sessions were created within 90 seconds of an OAuth consent event.',
      error_logs: 'WARN oauth-gateway unusual token exchange burst (session_count=8, window=90s)',
      assessment:
        'This incident matches a known token theft pattern from Q3. Three unfamiliar sessions were created within 90 seconds of an OAuth consent event.',
      ownersHtml: '<span class="mini-avatar purple">HK</span><span class="mini-avatar orange">AR</span><span><b>Hannah Kim</b> · Alex Rivera</span>',
    },
    'INC-2839': {
      incident_id: 'INC-2839',
      title: 'API latency in EU-West',
      severity: 'high',
      status: 'open',
      affected_service: 'Payments API',
      created_at_label: 'Opened 42m ago',
      description: 'Elevated p99 latency detected across EU-West payment gateway pods following a connection pool saturation spike.',
      error_logs: 'WARN payments-api HikariPool-1 connection acquisition > 1200ms',
      assessment: 'Elevated p99 latency detected across EU-West payment gateway pods following a connection pool saturation spike.',
      ownersHtml: '<span class="mini-avatar blue">JN</span><span><b>Jordan Nair</b> · On-call SRE</span>',
    },
    'INC-2837': {
      incident_id: 'INC-2837',
      title: 'Failed backup snapshots',
      severity: 'medium',
      status: 'open',
      affected_service: 'Data infrastructure',
      created_at_label: 'Opened 2h ago',
      description: 'Two incremental snapshot jobs failed checksum validation in the primary warehouse cluster.',
      error_logs: 'ERROR snapshot-worker checksum mismatch on partition 2026-12-16',
      assessment: 'Two incremental snapshot jobs failed checksum validation in the primary warehouse cluster; automated retry is monitoring.',
      ownersHtml: '<span class="mini-avatar green">TS</span><span><b>Tessa Sato</b> · Data Platform</span>',
    },
    'INC-2832': {
      incident_id: 'INC-2832',
      title: 'Unusual data egress detected',
      severity: 'medium',
      status: 'open',
      affected_service: 'Analytics workspace',
      created_at_label: 'Opened 3h ago',
      description: 'Outbound transfer volume exceeded the 7-day baseline by 2.4x from an analytics export job.',
      error_logs: 'WARN egress-monitor outbound bytes 2.4x baseline on job=export_weekly',
      assessment: 'Outbound transfer volume exceeded the 7-day baseline by 2.4x from an analytics export job awaiting owner confirmation.',
      ownersHtml: '<span class="mini-avatar pink">KL</span><span><b>Kai Lin</b> · SecOps Triage</span>',
    },
  };

  // ---------- Health ----------
  async function loadHealth() {
    try {
      const h = await api('/api/health');
      state.apiReachable = true;
      state.health.api = h;
      state.health.hindsight = h.hindsight_configured ? { checking: true, configured: true } : { ok: false, configured: false };
      state.health.groq = h.groq_configured ? { checking: true, configured: true } : { ok: false, configured: false };
      updateHealthIndicators();

      if (h.hindsight_configured) {
        api('/api/health/hindsight')
          .then((r) => {
            state.health.hindsight = { ...r, checking: false };
            updateHealthIndicators();
            if (state.currentView === 'security') renderModuleView('security');
          })
          .catch((e) => {
            state.health.hindsight = { ok: false, checking: false, configured: true, error: e.message };
            updateHealthIndicators();
            if (state.currentView === 'security') renderModuleView('security');
          });
      }
      if (h.groq_configured) {
        api('/api/health/groq')
          .then((r) => {
            state.health.groq = { ...r, checking: false };
            updateHealthIndicators();
            if (state.currentView === 'security') renderModuleView('security');
          })
          .catch((e) => {
            state.health.groq = { ok: false, checking: false, configured: true, error: e.message };
            updateHealthIndicators();
            if (state.currentView === 'security') renderModuleView('security');
          });
      }
    } catch {
      state.apiReachable = false;
    }
  }

  function updateHealthIndicators() {
    const onlineEl = $('.online-label');
    const hs = state.health.hindsight;
    const gq = state.health.groq;
    const apiH = state.health.api;
    const llmReady = Boolean(apiH?.llm_configured || apiH?.groq_configured || apiH?.freellmapi_configured);

    if (onlineEl && apiH) {
      if (hs?.ok && (gq?.ok || apiH.freellmapi_configured)) {
        onlineEl.innerHTML = '<i></i> Online';
        onlineEl.style.color = '#4bd69a';
      } else if (hs?.checking || gq?.checking) {
        onlineEl.innerHTML = '<i></i> Checking…';
        onlineEl.style.color = '#ebc258';
      } else if (!apiH.hindsight_configured || !llmReady) {
        onlineEl.innerHTML = '<i></i> Config needed';
        onlineEl.style.color = '#ebc258';
      } else {
        onlineEl.innerHTML = '<i></i> Degraded';
        onlineEl.style.color = '#ff5d6b';
      }
    }

    const modelLabel = $('#modelBtn span');
    if (modelLabel && apiH?.primary_model) {
      modelLabel.textContent = apiH.primary_model;
    }

    const cards = $$('.signal-card');
    if (cards.length >= 4 && apiH) {
      const score = hs?.ok && (gq?.ok || apiH.freellmapi_configured) ? 98 : apiH.hindsight_configured && llmReady ? 88 : apiH.hindsight_configured || llmReady ? 60 : 40;
      cards[3].querySelector('.signal-number').innerHTML = `${score}<span class="unit">%</span>`;
      cards[3].querySelector('.signal-footer span:first-child').textContent =
        hs?.ok && llmReady ? 'Hindsight + LLM live' : apiH.hindsight_configured && llmReady ? 'Providers configured' : 'Set keys in .env';
    }
  }

  function formatMttrHtml(seconds) {
    if (seconds == null || Number.isNaN(Number(seconds))) {
      return '—<span class="unit"> pending</span>';
    }
    const totalSec = Math.max(0, Math.round(Number(seconds)));
    if (totalSec < 60) {
      return `00<span class="unit">m ${String(totalSec).padStart(2, '0')}s</span>`;
    }
    const mins = Math.floor(totalSec / 60);
    const secs = totalSec % 60;
    if (mins < 60) {
      return `${String(mins).padStart(2, '0')}<span class="unit">m ${String(secs).padStart(2, '0')}s</span>`;
    }
    const hrs = Math.floor(mins / 60);
    const remMins = mins % 60;
    return `${String(hrs).padStart(2, '0')}<span class="unit">h ${String(remMins).padStart(2, '0')}m</span>`;
  }

  // ---------- Overview Queue & Cards ----------
  function renderOverviewFromBackend() {
    const incidents = state.incidents;
    const listEl = $('#incidentList');
    const cards = $$('.signal-card');
    const ana = state.analytics || {};
    const lm = ana.learning_metrics || {};

    if (state.apiReachable && cards.length >= 4) {
      const openCount = incidents.filter((i) => i.status !== 'resolved').length;
      const critCount = incidents.filter((i) => i.status !== 'resolved' && i.severity === 'critical').length;
      const resolvedCount = incidents.filter((i) => i.status === 'resolved').length;
      cards[0].querySelector('.signal-number').textContent = String(openCount).padStart(2, '0');
      cards[0].querySelector('.signal-footer span:first-child').innerHTML = `${critCount} critical requires<br>attention`;
      cards[0].querySelector('.trend-down').innerHTML = `${resolvedCount} resolved<br>total`;

      cards[1].querySelector('.signal-number').innerHTML = formatMttrHtml(ana.avg_resolution_seconds);
      cards[1].querySelector('.signal-footer span:first-child').innerHTML =
        resolvedCount > 0 ? `${resolvedCount} resolved<br>avg turnaround` : 'Resolve an incident<br>to measure MTTR';
      cards[1].querySelector('.trend-up').innerHTML = `${lm.resolution_rate_pct ?? 0}% solved<br>(${lm.feedback_recorded ?? 0} verified)`;

      const actionsCount = (state.proactive?.signals || []).filter((s) => s.type === 'unresolved_action_item').length;
      const projCount = state.proactive?.summary?.project_count ?? state.projects.length;
      cards[2].querySelector('.signal-number').textContent = String(actionsCount).padStart(2, '0');
      cards[2].querySelector('.signal-footer span:first-child').textContent = `Across ${projCount} project${projCount === 1 ? '' : 's'}`;

      const navIncCount = $('.nav-item[data-view="incidents"] .nav-count');
      if (navIncCount) {
        navIncCount.textContent = String(openCount).padStart(2, '0');
      }
    }

    if (!state.apiReachable) {
      bindIncidentRows();
      return;
    }

    if (incidents.length === 0) {
      $('.tab[data-filter="all"] span').textContent = '0';
      $('.tab[data-filter="critical"] span').textContent = '0';
      $('.tab[data-filter="mine"] span').textContent = '0';
      state.selectedId = '';
      listEl.innerHTML = `
        <div class="overview-empty">
          <strong>No incidents stored in SQLite yet</strong>
          <p>Seed 4 realistic demo incidents (including a worked fix &amp; a negative failed-fix memory) into SQLite &amp; Hindsight Cloud, or declare a new outage to test the learning loop.</p>
          <div class="drawer-btn-row">
            <button class="primary-button" id="emptySeedBtn" type="button">Load Demo Incidents ✦</button>
            <button class="secondary-button" id="emptyDeclareBtn" type="button">+ Declare Incident</button>
          </div>
        </div>
      `;
      $('#emptySeedBtn')?.addEventListener('click', () => seedDemoOutages(true));
      $('#emptyDeclareBtn')?.addEventListener('click', openDeclare);
      $('.briefing p').innerHTML = '“Ready for incident intake. Load the 4 synthetic demo outages or declare a live incident to watch <strong>Hindsight recall</strong> and <strong>CIPHER learning</strong> in action.”';
      $('.briefing-source b').textContent = 'SQLite connected · 0 incidents';
      $('.briefing-source small').textContent = 'Click Load Demo Incidents to begin';
      return;
    }

    const activeItems = incidents.slice(0, 6);
    const critLen = incidents.filter((i) => i.severity === 'critical').length;
    const openLen = incidents.filter((i) => i.status !== 'resolved').length;
    $('.tab[data-filter="all"] span').textContent = String(activeItems.length);
    $('.tab[data-filter="critical"] span').textContent = String(critLen);
    $('.tab[data-filter="mine"] span').textContent = String(openLen);

    listEl.innerHTML = activeItems
      .map((inc, idx) => {
        const meta = severityMeta[inc.severity] || severityMeta.medium;
        const statusLabel = inc.status === 'resolved' ? 'RESOLVED' : meta.status;
        const initials = (inc.affected_service || 'OP')
          .split(/[\s-]+/)
          .map((p) => p[0] || '')
          .join('')
          .slice(0, 2)
          .toUpperCase();
        const isSelected = inc.incident_id === state.selectedId || (idx === 0 && !activeItems.some((x) => x.incident_id === state.selectedId));
        if (isSelected) state.selectedId = inc.incident_id;
        return `
          <button class="incident-row ${isSelected ? 'selected' : ''}" data-id="${escapeHtml(inc.incident_id)}" data-severity="${escapeHtml(inc.severity)}" data-status="${escapeHtml(inc.status)}" type="button">
            <span class="severity-bar ${meta.barClass}"></span>
            <span class="incident-main">
              <span class="incident-title"><b>${escapeHtml(inc.incident_id)}</b> — ${escapeHtml(shortText(inc.title, 54))}</span>
              <span class="incident-meta">
                <span class="status-pill ${meta.pillClass}">${meta.priority} · ${statusLabel}</span>
                <span>${escapeHtml(inc.affected_service || 'Service')}</span><span>·</span><span>${escapeHtml(relTime(inc.created_at))}</span>
              </span>
            </span>
            <span class="owner-stack">
              <span class="mini-avatar ${idx % 2 === 0 ? 'purple' : 'blue'}">${escapeHtml(initials || 'OP')}</span>
              ${inc.synthetic ? '<span class="mini-avatar more">SIM</span>' : ''}
            </span>
            <span class="row-arrow">↗</span>
          </button>
        `;
      })
      .join('');

    bindIncidentRows();
    applyIncidentFilter();
  }

  function applyIncidentFilter() {
    $$('.incident-row').forEach((row) => {
      const filter = state.currentFilter;
      if (filter === 'all') row.hidden = false;
      else if (filter === 'critical') row.hidden = row.dataset.severity !== 'critical';
      else row.hidden = row.dataset.status ? row.dataset.status === 'resolved' : !row.textContent.includes('AR');
    });
  }

  // ---------- Incident Drawer ----------
  const drawer = $('#incidentDrawer');
  const backdrop = $('#drawerBackdrop');

  function getIncidentById(id) {
    return state.incidents.find((i) => i.incident_id === id) || fallbackDetails[id] || null;
  }

  function renderDrawerContent(inc) {
    const meta = severityMeta[inc.severity] || severityMeta.critical;
    const isResolved = inc.status === 'resolved';
    const lastInv = (inc.investigations || []).slice(-1)[0];
    const evalData = state.lastEvalByIncident[inc.incident_id] || (lastInv?.type === 'evaluation' ? lastInv.evaluation : null);
    const agentData = state.lastAgentByIncident[inc.incident_id] || null;
    const analysis = lastInv?.analysis || null;
    const memories = agentData?.memory_evidence?.results || lastInv?.recalled_memories || [];
    const recallMeta = lastInv?.recall_meta || {};
    const evidenceSummary = recallMeta.evidence_summary || analysis?.evidence_summary || null;

    $('#drawerId').textContent = inc.incident_id;
    $('#drawerTitle').textContent = inc.title;
    $('#incidentDrawer .drawer-identity .status-pill').textContent = meta.priority;
    $('#incidentDrawer .drawer-severity').style.background = meta.color;
    $('#incidentDrawer .drawer-status').innerHTML =
      `<span class="status-pill ${meta.pillClass}">${isResolved ? 'RESOLVED' : meta.status}</span><span>${escapeHtml(inc.created_at_label || relTime(inc.created_at))}</span><span>·</span><span>${escapeHtml(inc.affected_service || '')}</span>`;

    const descBlock = $('#drawerDescriptionBlock');
    if (inc.description || inc.error_logs) {
      descBlock.hidden = false;
      $('#drawerDescription').textContent = inc.description || '';
      const logsEl = $('#drawerLogs');
      logsEl.textContent = inc.error_logs || '';
      logsEl.hidden = !inc.error_logs;
    } else {
      descBlock.hidden = true;
    }

    const metaList = $('#drawerInvestigateMeta');
    const rootBox = $('#drawerRootCauses');
    const warnBox = $('#drawerWarnings');
    const traceBox = $('#drawerAgentTrace');
    const memBox = $('#drawerMemoriesList');
    const evBtn = $('#drawerEvidenceBtn');

    if (lastInv?.investigation_id) {
      $('#drawerFeedbackInvId').value = lastInv.investigation_id;
      $('#drawerFeedbackInvLabel').value = lastInv.investigation_id;
    } else {
      $('#drawerFeedbackInvId').value = '';
      $('#drawerFeedbackInvLabel').value = '';
    }

    traceBox.innerHTML = '';

    if (agentData) {
      $('#drawerConfidence').textContent = `✦ Agent: ${(agentData.status || 'completed').toUpperCase()} (${agentData.tool_calls || 0} tools)`;
      $('#drawerAssessment').innerHTML = renderSafeMarkdown(agentData.summary || 'Autonomous investigation completed.');
      const providerChips = (agentData.providers_used || []).map(
        (p) => `<span class="drawer-chip ok">${escapeHtml(p.provider || 'llm')}: ${escapeHtml(p.model || '')}</span>`
      );
      metaList.innerHTML = providerChips.join('');
      rootBox.innerHTML = '';
      warnBox.innerHTML = '';
      const trace = agentData.trace || [];
      if (trace.length) {
        traceBox.innerHTML = `<div class="drawer-subcard"><h4>Autonomous Tool Execution Trace (${trace.length})</h4>${trace
          .map((t, i) => `<p>${i + 1}. <code>${escapeHtml(t.tool || '')}</code> — ${escapeHtml(shortText(JSON.stringify(t.result || {}), 120))}</p>`)
          .join('')}</div>`;
      }
    } else if (evalData) {
      const memRun = evalData.memory_enabled_run || {};
      const noMemRun = evalData.memory_disabled_run || {};
      $('#drawerConfidence').textContent = `✦ A/B Evaluation`;
      $('#drawerAssessment').textContent = (evalData.comparison_notes || []).join(' ') || 'Comparison complete.';
      metaList.innerHTML = [
        `<span class="drawer-chip ok">With Memory: ${escapeHtml(memRun.analysis?.confidence || 'low')} (${memRun.recalled_count ?? 0} recalled)</span>`,
        `<span class="drawer-chip warn">No Memory: ${escapeHtml(noMemRun.analysis?.confidence || 'low')} (0 recalled)</span>`,
      ].join('');
      rootBox.innerHTML = `
        <div class="drawer-subcard"><h4>Run A — With Hindsight Memory</h4><p>${escapeHtml(memRun.analysis?.summary || '—')}</p></div>
        <div class="drawer-subcard"><h4>Run B — Without Memory</h4><p>${escapeHtml(noMemRun.analysis?.summary || '—')}</p></div>
      `;
      warnBox.innerHTML = '';
    } else if (analysis) {
      $('#drawerConfidence').textContent = `✦ ${(analysis.confidence || 'low').toUpperCase()} confidence`;
      $('#drawerAssessment').textContent = analysis.summary || 'Investigation completed.';
      const chips = [
        `<span class="drawer-chip ${analysis.memory_used ? 'ok' : 'warn'}">memory: ${analysis.memory_used ? 'enabled' : 'disabled'}</span>`,
        ...(analysis.similar_incident_ids || []).map((id) => `<span class="drawer-chip">${escapeHtml(id)}</span>`),
      ];
      if (evidenceSummary) {
        chips.push(`<span class="drawer-chip ok">verified fixes: ${evidenceSummary.successful_fix_count ?? 0}</span>`);
        if (evidenceSummary.failed_fix_count) chips.push(`<span class="drawer-chip bad">failed fixes: ${evidenceSummary.failed_fix_count}</span>`);
        if (evidenceSummary.risky_temporary_mitigation_count) chips.push(`<span class="drawer-chip warn">risky: ${evidenceSummary.risky_temporary_mitigation_count}</span>`);
        if (evidenceSummary.duplicate_count) chips.push(`<span class="drawer-chip">dups dropped: ${evidenceSummary.duplicate_count}</span>`);
      }
      metaList.innerHTML = chips.join('');

      const causes = analysis.likely_root_causes || [];
      rootBox.innerHTML = causes.length
        ? causes
            .map(
              (c) => `<div class="drawer-subcard"><h4>${escapeHtml(c.cause || '')}</h4><p>${escapeHtml(c.evidence || '')}</p><div class="drawer-meta-list"><span class="drawer-chip">${escapeHtml(c.evidence_status || 'hypothesis')}</span><span class="drawer-chip">conf: ${escapeHtml(c.confidence || 'low')}</span>${(c.based_on_incident_ids || []).map((id) => `<span class="drawer-chip">${escapeHtml(id)}</span>`).join('')}</div></div>`
            )
            .join('')
        : '';

      const warns = [...(analysis.warnings || []), ...(analysis.evidence_gaps || [])];
      warnBox.innerHTML = warns.length
        ? `<div class="drawer-subcard"><h4>Warnings &amp; Evidence Gaps</h4>${warns.map((w) => `<p>• ${escapeHtml(w)}</p>`).join('')}</div>`
        : '';
    } else {
      $('#drawerConfidence').textContent = inc.verified_root_cause ? '✦ Verified outcome' : '✦ Ready to investigate';
      $('#drawerAssessment').textContent = inc.verified_root_cause
        ? `Verified root cause: ${inc.verified_root_cause}. Fix: ${inc.verified_fix || 'Recorded'}`
        : inc.assessment || 'Run the Autonomous Agent or Investigate with Memory to recall past outages from Hindsight Cloud and generate grounded recommendations.';
      metaList.innerHTML = inc.feedback?.length
        ? inc.feedback.slice(-2).map((f) => `<span class="drawer-chip ${f.outcome === 'worked' ? 'ok' : f.outcome === 'failed' ? 'bad' : 'warn'}">feedback: ${escapeHtml(f.outcome)}</span>`).join('')
        : '';
      rootBox.innerHTML = '';
      warnBox.innerHTML = '';
    }

    evBtn.innerHTML = `View ${memories.length} supporting memor${memories.length === 1 ? 'y' : 'ies'} <span>↗</span>`;
    memBox.innerHTML = memories.length
      ? memories
          .map(
            (m, i) => `
            <div class="memory-snippet">
              <small>#${i + 1} · ${escapeHtml(m.incident_id || m.source_id || m.document_id || 'memory')} · ${escapeHtml((m.verification_classification || m.evidence_class || 'observation').replaceAll('_', ' '))}${m.score != null ? ` · score ${Number(m.score).toFixed(3)}` : ''}</small>
              <div>${escapeHtml(shortText(m.text, 240))}</div>
            </div>`
          )
          .join('')
      : '<div class="memory-snippet">No matching Hindsight memories retrieved yet.</div>';

    if (analysis) {
      const steps = analysis.recommended_investigation_steps || [];
      const fixes = analysis.recommended_fixes || [];
      const items = [
        ...fixes.map((f, idx) => ({
          num: String(idx + 1).padStart(2, '0'),
          title: f.fix,
          sub: `${(f.evidence_type || 'hypothesis').replaceAll('_', ' ')} · risk: ${f.risk || 'medium'}${f.requires_engineer_approval ? ' · approval required' : ''}`,
        })),
        ...steps.map((s, idx) => ({
          num: String(fixes.length + idx + 1).padStart(2, '0'),
          title: s.step,
          sub: s.rationale || 'Investigation step',
        })),
      ];
      if (items.length) {
        $('#drawerActionList').innerHTML = items
          .slice(0, 6)
          .map(
            (it) => `<button type="button"><span class="action-number">${it.num}</span><span><b>${escapeHtml(it.title)}</b><small>${escapeHtml(it.sub)}</small></span><span>→</span></button>`
          )
          .join('');
      }
    }

    $('.drawer-owners').innerHTML =
      inc.ownersHtml || '<span class="mini-avatar orange">AR</span><span><b>Alex Rivera</b> · Incident Commander</span>';

    bindActionButtons();
  }

  function openDrawerForId(id) {
    const inc = getIncidentById(id);
    if (!inc) return;
    state.selectedId = inc.incident_id;
    renderDrawerContent(inc);
    drawer.classList.add('open');
    backdrop.classList.add('open');
  }

  const closeDrawer = () => {
    drawer.classList.remove('open');
    backdrop.classList.remove('open');
  };

  function bindIncidentRows() {
    $$('.incident-row').forEach((row) => {
      row.onclick = () => {
        $$('.incident-row').forEach((r) => r.classList.remove('selected'));
        row.classList.add('selected');
        const id = row.dataset.id || row.querySelector('.incident-title b').textContent.trim();
        state.selectedId = id;
        showToast(`${id} loaded into command view`);
        openDrawerForId(id);
      };
    });
  }

  function bindActionButtons() {
    $$('#drawerActionList button').forEach((button) => {
      button.onclick = () => {
        const fixTitle = button.querySelector('b')?.textContent?.trim() || '';
        const fixInput = $('#drawerFeedbackForm [name="fix_applied"]');
        if (fixInput && fixTitle) {
          fixInput.value = fixTitle;
          fixInput.focus();
          showToast(`Copied "${shortText(fixTitle, 42)}" into Outcome form`);
        }
      };
    });
  }

  // ---------- Investigation / Autonomous Agent / Evaluation ----------
  function getDrawerParams() {
    return {
      budget: $('#drawerBudget')?.value || 'mid',
      max_tokens: Math.max(256, Math.min(8192, parseInt($('#drawerMaxTokens')?.value || '2048', 10) || 2048)),
    };
  }

  async function runAutonomousAgent(id) {
    if (!state.incidents.some((i) => i.incident_id === id)) {
      showToast('Preview row only — declare or seed an incident first');
      return;
    }
    const btn = $('#runAutonomousBtn');
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = 'Running agent…';
    try {
      const res = await api(`/api/agent/incidents/${encodeURIComponent(id)}/run`, {
        method: 'POST',
        body: JSON.stringify({ max_steps: 5 }),
      });
      delete state.lastEvalByIncident[id];
      state.lastAgentByIncident[id] = res;
      await refreshData();
      openDrawerForId(id);
      $('.briefing p').innerHTML = `“<strong>${escapeHtml(id)} (Autonomous Agent)</strong>: ${escapeHtml(shortText(res.summary || 'Completed.', 220))}”`;
      $('.briefing-source b').textContent = `Executed ${res.tool_calls || 0} agent tool call(s)`;
      $('.briefing-source small').textContent = `Status: ${res.status || 'completed'}`;
      showToast(`Autonomous agent finished for ${id}`);
    } catch (err) {
      $('#drawerAssessment').textContent = `Autonomous agent failed: ${err.message}`;
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }

  async function runInvestigate(id, useMemory = true) {
    if (!state.incidents.some((i) => i.incident_id === id)) {
      showToast('Preview row only — declare or seed an incident first');
      return;
    }
    const btn = useMemory ? $('#investigateIncidentBtn') : $('#investigateNoMemBtn');
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = useMemory ? 'Recalling & analyzing…' : 'Analyzing…';
    try {
      const { budget, max_tokens } = getDrawerParams();
      const data = await api(`/api/incidents/${encodeURIComponent(id)}/investigate`, {
        method: 'POST',
        body: JSON.stringify({ use_memory: useMemory, budget, max_tokens }),
      });
      delete state.lastEvalByIncident[id];
      delete state.lastAgentByIncident[id];
      await refreshData();
      openDrawerForId(id);
      updateCopilotFromInvestigation(id, data.investigation);
      showToast(useMemory ? `Investigation complete for ${id}` : `Comparison run (no memory) complete for ${id}`);
    } catch (err) {
      $('#drawerAssessment').textContent = `Investigation failed: ${err.message}`;
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }

  async function runEvaluate(id) {
    if (!state.incidents.some((i) => i.incident_id === id)) {
      showToast('Select a stored incident to run A/B evaluation');
      return;
    }
    const btn = $('#evaluateIncident');
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = 'Evaluating…';
    try {
      const { budget, max_tokens } = getDrawerParams();
      const data = await api(`/api/incidents/${encodeURIComponent(id)}/evaluate`, {
        method: 'POST',
        body: JSON.stringify({ use_memory: true, budget, max_tokens }),
      });
      delete state.lastAgentByIncident[id];
      state.lastEvalByIncident[id] = data;
      await refreshData();
      openDrawerForId(id);
      showToast(`A/B evaluation finished for ${id}`);
    } catch (err) {
      $('#drawerAssessment').textContent = `Evaluation failed: ${err.message}`;
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }

  function updateCopilotFromInvestigation(id, inv) {
    const analysis = inv?.analysis;
    if (!analysis) return;
    const memories = inv.recalled_memories || [];
    $('.briefing p').innerHTML = `“<strong>${escapeHtml(id)}</strong>: ${escapeHtml(analysis.summary || 'Analysis ready.')}”`;
    $('.briefing-source b').textContent = `Based on ${memories.length} retrieved memor${memories.length === 1 ? 'y' : 'ies'}`;
    $('.briefing-source small').textContent = `Confidence: ${analysis.confidence || 'low'}`;
  }

  async function askWorkmind(prompt) {
    const q = (prompt || '').trim();
    if (!q || state.briefingBusy) return;
    if (!state.apiReachable) {
      showToast('Backend offline — start uvicorn backend.main:app for live Workmind answers');
      return;
    }
    const activeInc = state.incidents.some((i) => i.incident_id === state.selectedId) ? state.selectedId : null;
    state.briefingBusy = true;
    const sendBtn = $('#sendChat');
    const cmdBtn = $('#commandSend');
    if (sendBtn) sendBtn.disabled = true;
    if (cmdBtn) cmdBtn.disabled = true;
    showToast('Querying CIPHER assistant, Hindsight memory & LLM…');
    try {
      const res = await api('/api/assistant/chat', {
        method: 'POST',
        body: JSON.stringify({
          message: q,
          history: [],
          incident_id: activeInc,
        }),
      });
      const tools = (res.tool_calls || []).map((t) => t.tool).filter(Boolean);
      const memCount = (res.evidence || []).length;
      $('.briefing p').innerHTML = `“${escapeHtml(shortText(res.reply || 'No response returned.', 280))}”`;
      $('.briefing-source b').textContent = memCount ? `Based on ${memCount} Hindsight memory item(s)` : tools.length ? `Used tools: ${tools.join(', ')}` : 'CIPHER Assistant response';
      $('.briefing-source small').textContent = res.hindsight_used ? 'Hindsight memory consulted' : 'Direct assistant response';
      showToast('Workmind briefing updated');
    } catch (err) {
      $('.briefing p').textContent = `Unable to query assistant: ${err.message}`;
      showToast(err.message);
    } finally {
      state.briefingBusy = false;
      if (sendBtn) sendBtn.disabled = false;
      if (cmdBtn) cmdBtn.disabled = false;
    }
  }

  // ---------- Conversational Assistant State & Actions ----------
  function getActiveConversation() {
    let conv = state.conversations.find((c) => c.id === state.activeConversationId);
    if (!conv) {
      conv = { id: `conv-${Date.now()}`, title: 'New conversation', messages: [] };
      state.conversations.unshift(conv);
      state.activeConversationId = conv.id;
    }
    return conv;
  }

  async function sendAssistantMessage(text) {
    const q = String(text || '').trim();
    if (!q || state.chatBusy) return;
    const conv = getActiveConversation();
    if (conv.messages.length === 0) conv.title = shortText(q, 32);
    const history = conv.messages
      .filter((m) => !m.error && (m.role === 'user' || m.role === 'assistant'))
      .slice(-16)
      .map((m) => ({ role: m.role, content: String(m.content || '').slice(0, 4000) }));

    conv.messages.push({ role: 'user', content: q });
    state.chatBusy = true;
    renderModuleView('copilot');

    try {
      const res = await api('/api/assistant/chat', {
        method: 'POST',
        body: JSON.stringify({
          message: q,
          history,
          incident_id: state.chatIncidentId || null,
        }),
      });
      conv.messages.push({
        role: 'assistant',
        content: res.reply || 'No reply returned.',
        toolCalls: res.tool_calls || [],
        hindsightUsed: Boolean(res.hindsight_used),
        evidence: res.evidence || [],
      });
    } catch (err) {
      conv.messages.push({ role: 'assistant', error: true, content: err.message });
      showToast(err.message);
    } finally {
      state.chatBusy = false;
      if (state.currentView === 'copilot') renderModuleView('copilot');
    }
  }

  // ---------- Declare Incident Modal ----------
  const declareModal = $('#declareModal');
  const declareBackdrop = $('#declareBackdrop');
  const openDeclare = () => {
    declareModal.classList.add('open');
    declareBackdrop.classList.add('open');
  };
  const closeDeclare = () => {
    declareModal.classList.remove('open');
    declareBackdrop.classList.remove('open');
  };

  $('#newIncident').addEventListener('click', openDeclare);
  $('#closeDeclareModal').addEventListener('click', closeDeclare);
  $('#cancelDeclareModal').addEventListener('click', closeDeclare);
  declareBackdrop.addEventListener('click', closeDeclare);

  $('#declareForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const form = event.target;
    const fd = new FormData(form);
    const payload = {
      title: String(fd.get('title') || '').trim(),
      affected_service: String(fd.get('affected_service') || '').trim(),
      severity: String(fd.get('severity') || 'high'),
      description: String(fd.get('description') || '').trim(),
      error_logs: String(fd.get('error_logs') || '').trim(),
      synthetic: fd.get('synthetic') === 'on',
    };
    const btn = $('#submitDeclareForm');
    btn.disabled = true;
    btn.textContent = 'Saving…';
    try {
      const data = await api('/api/incidents', { method: 'POST', body: JSON.stringify(payload) });
      form.reset();
      closeDeclare();
      await refreshData();
      if (state.currentView === 'incidents') renderModuleView('incidents');
      state.selectedId = data.incident.incident_id;
      openDrawerForId(data.incident.incident_id);
      const hs = data.hindsight || {};
      showToast(hs.ok ? `${data.incident.incident_id} saved & retained in Hindsight` : `${data.incident.incident_id} saved locally (${hs.error || 'Hindsight unconfigured'})`);
    } catch (err) {
      showToast(`Create failed: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = 'Save & Retain Incident';
    }
  });

  // ---------- Drawer Feedback Form ----------
  $('#drawerFeedbackForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const id = state.selectedId;
    if (!state.incidents.some((i) => i.incident_id === id)) {
      showToast('Preview row only — declare or seed an incident to record feedback');
      return;
    }
    const form = event.target;
    const fd = new FormData(form);
    const payload = {
      outcome: String(fd.get('outcome') || 'worked'),
      root_cause: String(fd.get('root_cause') || '').trim(),
      fix_applied: String(fd.get('fix_applied') || '').trim(),
      investigation_steps: String(fd.get('investigation_steps') || '').trim(),
      notes: String(fd.get('notes') || '').trim(),
      investigation_id: String(fd.get('investigation_id') || '').trim() || null,
    };
    const btn = $('#submitDrawerFeedback');
    btn.disabled = true;
    btn.textContent = 'Retaining…';
    try {
      const data = await api(`/api/incidents/${encodeURIComponent(id)}/feedback`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      form.reset();
      await refreshData();
      openDrawerForId(id);
      if (state.currentView !== 'overview') renderModuleView(state.currentView);
      showToast(data.hindsight?.ok ? `Outcome saved & retained for ${id}` : `Outcome saved locally for ${id}`);
    } catch (err) {
      showToast(`Feedback failed: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = 'Save outcome & retain in Hindsight';
    }
  });

  $('#drawerEvidenceBtn').addEventListener('click', () => {
    const box = $('#drawerMemoriesList');
    box.hidden = !box.hidden;
  });

  $('#runAutonomousBtn').addEventListener('click', () => runAutonomousAgent(state.selectedId));
  $('#investigateIncidentBtn').addEventListener('click', () => runInvestigate(state.selectedId, true));
  $('#investigateNoMemBtn').addEventListener('click', () => runInvestigate(state.selectedId, false));
  $('#evaluateIncident').addEventListener('click', () => runEvaluate(state.selectedId));
  $('#closeDrawer').addEventListener('click', closeDrawer);
  backdrop.addEventListener('click', closeDrawer);

  // ---------- Secondary Module Views ----------
  function renderBarsHtml(items, green = false) {
    if (!items || !items.length) return '<div class="module-item">No data recorded yet.</div>';
    const max = Math.max(...items.map((x) => x.count || 0), 1);
    return `<div class="bar-list">${items
      .map((item) => {
        const pct = Math.round(((item.count || 0) / max) * 100);
        return `<div class="bar-row"><div class="bar-label" title="${escapeHtml(item.label)}">${escapeHtml(item.label)}</div><div class="bar-track"><div class="bar-fill ${green ? 'green' : ''}" style="width:${pct}%"></div></div><div class="bar-count">${item.count || 0}</div></div>`;
      })
      .join('')}</div>`;
  }

  function renderModuleView(view) {
    const shell = $('#overviewShell');
    const mod = $('#moduleView');
    if (view === 'overview') {
      shell.classList.remove('hidden');
      mod.classList.add('hidden');
      return;
    }
    shell.classList.add('hidden');
    mod.classList.remove('hidden');

    if (view === 'incidents') {
      mod.innerHTML = `
        <section class="page-heading">
          <div><div class="eyebrow"><span class="live-dot"></span> INCIDENT HISTORY &amp; TRIAGE</div><h1>Incidents<span class="accent">.</span></h1><p>Search stored incidents, seed demo outages, declare new incidents, or run autonomous investigation.</p></div>
          <div class="module-actions">
            <input class="module-input" id="incSearchInput" placeholder="Search ID, title, service…" />
            <button class="secondary-button" id="modRefreshBtn" type="button">Refresh</button>
            <button class="secondary-button" id="modSeedBtn" type="button">Seed demo data</button>
            <button class="primary-button" id="modDeclareBtn" type="button"><span>+</span> Declare Incident</button>
          </div>
        </section>
        <div class="module-card">
          <div class="module-table-wrap">
            <table class="module-table">
              <thead><tr><th>ID</th><th>Title</th><th>Service</th><th>Severity</th><th>Status</th><th>Created</th><th>Provenance</th><th>Action</th></tr></thead>
              <tbody id="modIncidentsBody"></tbody>
            </table>
          </div>
        </div>
      `;
      const drawTable = () => {
        const q = ($('#incSearchInput')?.value || '').trim().toLowerCase();
        const items = state.incidents.filter((i) => !q || `${i.incident_id} ${i.title} ${i.affected_service} ${i.severity} ${i.status}`.toLowerCase().includes(q));
        $('#modIncidentsBody').innerHTML = items.length
          ? items
              .map(
                (i) => `<tr><td><b>${escapeHtml(i.incident_id)}</b></td><td>${escapeHtml(shortText(i.title, 60))}</td><td>${escapeHtml(i.affected_service)}</td><td>${escapeHtml(i.severity)}</td><td>${escapeHtml(i.status)}</td><td>${escapeHtml(fmtDate(i.created_at))}</td><td>${escapeHtml(provenanceLabel(i))}</td><td><button class="secondary-button" data-open-inc="${escapeHtml(i.incident_id)}" type="button">Investigate ↗</button></td></tr>`
              )
              .join('')
          : '<tr><td colspan="8">No incidents recorded yet. Click "Seed demo data" or "+ Declare Incident".</td></tr>';
        $$('[data-open-inc]', mod).forEach((b) => b.addEventListener('click', () => openDrawerForId(b.dataset.openInc)));
      };
      drawTable();
      $('#incSearchInput')?.addEventListener('input', drawTable);
      $('#modDeclareBtn')?.addEventListener('click', openDeclare);
      $('#modSeedBtn')?.addEventListener('click', () => seedDemoOutages(true));
      $('#modRefreshBtn')?.addEventListener('click', async () => {
        await refreshData();
        renderModuleView('incidents');
        showToast('Incidents refreshed');
      });
      return;
    }

    if (view === 'copilot') {
      const conv = getActiveConversation();
      const incOpts = ['<option value="">None (general organizational query)</option>']
        .concat(
          state.incidents.map(
            (i) => `<option value="${escapeHtml(i.incident_id)}" ${i.incident_id === state.chatIncidentId ? 'selected' : ''}>${escapeHtml(i.incident_id)} — ${escapeHtml(shortText(i.title, 44))}</option>`
          )
        )
        .join('');
      const ask = state.lastAskResult;
      const ans = ask?.answer || null;

      mod.innerHTML = `
        <section class="page-heading">
          <div><div class="eyebrow"><span class="live-dot"></span> CONVERSATIONAL AI ASSISTANT</div><h1>CIPHER AI Copilot<span class="accent">.</span></h1><p>Multi-turn assistant backed by live CIPHER SQLite store, Hindsight Cloud recall, and LLM tool calls.</p></div>
          <div class="module-actions">
            <button class="secondary-button" id="modNewChatBtn" type="button">+ New Chat</button>
            <button class="primary-button" id="modChatInvestigateBtn" type="button">Run Autonomous Agent on Context ✦</button>
          </div>
        </section>
        <div class="module-card">
          <div class="chat-shell">
            <div class="chat-history-col">
              <div class="eyebrow small">CONVERSATIONS</div>
              ${state.conversations
                .filter((c) => c.messages.length > 0 || c.id === conv.id)
                .slice(0, 10)
                .map(
                  (c) => `<button type="button" class="chat-history-btn ${c.id === conv.id ? 'active' : ''}" data-conv="${escapeHtml(c.id)}">${escapeHtml(shortText(c.title, 28))}</button>`
                )
                .join('')}
              <label style="margin-top:8px;font-size:10px;color:#b4b8c0;display:flex;flex-direction:column;gap:5px">
                INCIDENT CONTEXT
                <select id="modChatIncSelect" class="module-input" style="min-width:0;width:100%">${incOpts}</select>
              </label>
            </div>
            <div class="chat-main-col">
              <div class="chat-thread" id="modChatThread">
                ${
                  conv.messages.length
                    ? conv.messages
                        .map((m, idx) => {
                          if (m.role === 'user') return `<div class="chat-msg user">${escapeHtml(m.content)}</div>`;
                          if (m.error) return `<div class="chat-msg error"><strong>Error:</strong> ${escapeHtml(m.content)}</div>`;
                          const chips = [
                            m.hindsightUsed ? '<span class="drawer-chip ok">Hindsight memory</span>' : '',
                            ...(m.toolCalls || []).map((t) => `<span class="drawer-chip">${escapeHtml(t.tool || 'tool')}</span>`),
                          ]
                            .filter(Boolean)
                            .join('');
                          const ev = (m.evidence || []).length
                            ? `<div class="drawer-subcard"><h4>Retrieved Hindsight Evidence (${m.evidence.length})</h4>${m.evidence
                                .slice(0, 4)
                                .map((e) => `<p>• <b>${escapeHtml(e.incident_id || e.document_id || 'source')}</b>: ${escapeHtml(shortText(e.text, 160))}</p>`)
                                .join('')}</div>`
                            : '';
                          return `<div class="chat-msg assistant">${renderSafeMarkdown(m.content)}${ev}${chips ? `<div class="drawer-meta-list">${chips}</div>` : ''}<div style="margin-top:6px"><button class="secondary-button" data-copy-idx="${idx}" type="button">Copy response</button></div></div>`;
                        })
                        .join('')
                    : `<div class="module-item"><strong>Ask CIPHER anything about incidents, past fixes, runbooks, meetings, or projects.</strong><div class="module-actions" style="margin-top:10px">
                         <button class="secondary-button" data-starter="Summarize open incidents and top recurring root causes." type="button">Summarize open incidents</button>
                         <button class="secondary-button" data-starter="What fixes worked for checkout-service 500 errors?" type="button">Past fixes for checkout 500s</button>
                         <button class="secondary-button" data-starter="Show proactive risks and blocked projects." type="button">Proactive risks</button>
                       </div></div>`
                }
                ${state.chatBusy ? '<div class="module-item">Querying CIPHER store, Hindsight memory &amp; LLM…</div>' : ''}
              </div>
              <form id="modChatForm" class="cipher-form">
                <div class="module-actions">
                  <input id="modChatInput" class="module-input" style="flex:1" placeholder="Ask CIPHER Assistant (or select an incident context above)..." ${state.chatBusy ? 'disabled' : ''} />
                  <button class="primary-button" type="submit" id="modChatSendBtn" ${state.chatBusy ? 'disabled' : ''}>Send ↗</button>
                </div>
              </form>
            </div>
          </div>
        </div>
        <div class="module-card">
          <h3>Direct Organizational Knowledge Query (<code style="font-size:12px">POST /api/knowledge/ask</code>)</h3>
          <form id="modAskForm" class="cipher-form">
            <div class="form-row">
              <input id="modAskInput" placeholder="Direct knowledge question..." />
              <select id="modAskBudget"><option value="low">Low budget</option><option value="mid" selected>Mid budget</option><option value="high">High budget</option></select>
            </div>
            <button class="secondary-button" type="submit" id="modAskBtn">Ask Organizational Memory</button>
          </form>
          ${ans ? `<div class="module-item" style="margin-top:10px"><strong>Confidence: ${escapeHtml(ans.confidence || 'low')}</strong><div>${escapeHtml(ans.answer || '')}</div></div>` : ''}
        </div>
      `;

      const thread = $('#modChatThread');
      if (thread) thread.scrollTop = thread.scrollHeight;

      $('#modNewChatBtn')?.addEventListener('click', () => {
        state.activeConversationId = null;
        getActiveConversation();
        renderModuleView('copilot');
      });
      $('#modChatIncSelect')?.addEventListener('change', (e) => {
        state.chatIncidentId = e.target.value;
      });
      $$('[data-conv]', mod).forEach((b) =>
        b.addEventListener('click', () => {
          state.activeConversationId = b.dataset.conv;
          renderModuleView('copilot');
        })
      );
      $$('[data-starter]', mod).forEach((b) => b.addEventListener('click', () => sendAssistantMessage(b.dataset.starter)));
      $$('[data-copy-idx]', mod).forEach((b) =>
        b.addEventListener('click', async () => {
          const msg = conv.messages[Number(b.dataset.copyIdx)];
          if (msg) {
            await navigator.clipboard.writeText(msg.content || '');
            showToast('Response copied');
          }
        })
      );
      $('#modChatForm')?.addEventListener('submit', (e) => {
        e.preventDefault();
        sendAssistantMessage($('#modChatInput')?.value);
      });
      $('#modChatInvestigateBtn')?.addEventListener('click', async () => {
        const incId = state.chatIncidentId || state.selectedId;
        if (!state.incidents.some((i) => i.incident_id === incId)) {
          showToast('Select a stored incident in the Incident Context dropdown first');
          return;
        }
        conv.messages.push({ role: 'user', content: `Run autonomous investigation on ${incId}` });
        state.chatBusy = true;
        renderModuleView('copilot');
        try {
          const res = await api(`/api/agent/incidents/${encodeURIComponent(incId)}/run`, {
            method: 'POST',
            body: JSON.stringify({ max_steps: 5 }),
          });
          conv.messages.push({
            role: 'assistant',
            content: res.summary || 'Autonomous investigation completed.',
            toolCalls: (res.trace || []).map((t) => ({ tool: t.tool })),
            hindsightUsed: Boolean(res.memory_evidence),
            evidence: res.memory_evidence?.results || [],
          });
          await refreshData();
          showToast(`Autonomous investigation saved for ${incId}`);
        } catch (err) {
          conv.messages.push({ role: 'assistant', error: true, content: err.message });
          showToast(err.message);
        } finally {
          state.chatBusy = false;
          renderModuleView('copilot');
        }
      });
      $('#modAskForm')?.addEventListener('submit', async (e) => {
        e.preventDefault();
        const q = $('#modAskInput')?.value.trim();
        if (!q) return;
        const btn = $('#modAskBtn');
        btn.disabled = true;
        try {
          state.lastAskResult = await api('/api/knowledge/ask', {
            method: 'POST',
            body: JSON.stringify({ question: q, budget: $('#modAskBudget').value || 'mid', max_tokens: 2048 }),
          });
          renderModuleView('copilot');
        } catch (err) {
          showToast(err.message);
        } finally {
          btn.disabled = false;
        }
      });
      return;
    }

    if (view === 'memory') {
      const a = state.analytics || {};
      const fo = a.fix_outcomes || {};
      const lm = a.learning_metrics || {};
      const hs = state.health.hindsight;
      const abIncId = state.chatIncidentId || state.incidents[0]?.incident_id || '';
      const abOptions = state.incidents.length
        ? state.incidents
            .map((i) => `<option value="${escapeHtml(i.incident_id)}" ${i.incident_id === abIncId ? 'selected' : ''}>${escapeHtml(i.incident_id)} — ${escapeHtml(shortText(i.title, 48))}</option>`)
            .join('')
        : '<option value="">Load or declare an incident first</option>';
      const abEval = abIncId ? state.lastEvalByIncident[abIncId] : null;
      const abMem = abEval?.memory_enabled_run || null;
      const abNoMem = abEval?.memory_disabled_run || null;

      mod.innerHTML = `
        <section class="page-heading">
          <div><div class="eyebrow"><span class="live-dot"></span> ORGANIZATIONAL MEMORY &amp; LEARNING CURVE</div><h1>Memory &amp; Graph<span class="accent">.</span></h1><p>Hindsight Cloud retain/recall telemetry, Before vs. After proof, and organizational knowledge records.</p></div>
          <div class="module-actions">
            <button class="secondary-button" id="modMemSeedBtn" type="button">Load Demo Data</button>
          </div>
        </section>
        <div class="module-stats">
          <div class="module-card"><div class="eyebrow small">HINDSIGHT BANK</div><div class="signal-number" style="font-size:20px">${hs?.ok ? 'Connected' : escapeHtml(state.health.api?.bank_id || 'Pending')}</div><div class="module-sub">${escapeHtml(hs?.bank?.bank_id || state.health.api?.bank_id || 'cipher-incidents')}</div></div>
          <div class="module-card"><div class="eyebrow small">MEMORY-GUIDED RUNS</div><div class="signal-number">${lm.memory_enabled_runs ?? 0}</div><div class="module-sub">${lm.total_investigations ?? 0} total investigations</div></div>
          <div class="module-card"><div class="eyebrow small">VERIFIED WORKED FIXES</div><div class="signal-number">${fo.worked ?? 0}</div><div class="module-sub">${fo.failed ?? 0} failed signals blocked</div></div>
          <div class="module-card"><div class="eyebrow small">RESOLUTION RATE</div><div class="signal-number">${lm.resolution_rate_pct ?? 0}<span class="unit">%</span></div><div class="module-sub">${a.resolved_incidents ?? 0}/${a.total_incidents ?? 0} incidents resolved</div></div>
        </div>
        <div class="module-card">
          <h3>Hindsight Learning Curve Progression</h3>
          <div class="module-stats three-col">
            <div class="drawer-subcard"><h4>Stage 1 · Cold Start (Memory OFF)</h4><p>Generic hypotheses with <b>0</b> historical incident citations and no awareness of prior failed fixes.</p></div>
            <div class="drawer-subcard"><h4>Stage 2 · Outcomes Retained (${lm.feedback_recorded ?? 0} logged)</h4><p>Worked fixes &amp; failed remediation warnings stored in Hindsight bank <code>${escapeHtml(hs?.bank?.bank_id || state.health.api?.bank_id || 'cipher-incidents')}</code>.</p></div>
            <div class="drawer-subcard"><h4>Stage 3 · Compounding Recall (${a.total_incidents ?? 0} incidents · ${state.knowledge.length} docs)</h4><p>Deduplicates noisy memories, avoids <b>${fo.failed ?? 0}</b> known bad fix(es), and calibrates confidence.</p></div>
          </div>
        </div>
        <div class="module-card">
          <h3>Before vs. After Proof (Memory OFF vs. Hindsight Memory ON)</h3>
          <p style="font-size:11.5px;color:#b4b8c0;margin-bottom:10px">Run the exact same incident without Hindsight memory (generic baseline) and with Hindsight memory enabled (citing historical outages, verified fixes, and failed-fix warnings).</p>
          <div class="module-actions" style="margin-bottom:12px">
            <select id="modAbIncidentSelect" class="module-input" style="flex:1">${abOptions}</select>
            <button class="primary-button" id="modAbRunBtn" type="button" ${state.incidents.length ? '' : 'disabled'}>Run Before / After A/B Test ✦</button>
          </div>
          ${
            abEval
              ? `<div class="drawer-meta-list" style="margin-bottom:10px">
                   <span class="drawer-chip warn">Without Memory: ${escapeHtml(abNoMem?.analysis?.confidence || 'low')} (0 recalled)</span>
                   <span class="drawer-chip ok">With Hindsight Memory: ${escapeHtml(abMem?.analysis?.confidence || 'low')} (${abMem?.recalled_count ?? 0} recalled)</span>
                 </div>
                 <div class="module-grid">
                   <div class="drawer-subcard"><h4>Before — Memory OFF (Generic)</h4><p>${escapeHtml(abNoMem?.analysis?.summary || '—')}</p></div>
                   <div class="drawer-subcard"><h4>After — Hindsight Memory ON (Grounded)</h4><p>${escapeHtml(abMem?.analysis?.summary || '—')}</p></div>
                 </div>
                 <div class="drawer-subcard" style="margin-top:8px"><h4>Comparison Notes</h4>${(abEval.comparison_notes || []).map((n) => `<p>• ${escapeHtml(n)}</p>`).join('')}</div>`
              : '<div class="module-item">Select a stored incident above and click <strong>Run Before / After A/B Test</strong> to observe the memory delta live.</div>'
          }
        </div>
        <div class="module-grid">
          <div class="module-card">
            <h3>Store Organizational Knowledge</h3>
            <form id="modKnowledgeForm" class="cipher-form">
              <label>Title <input name="title" required minlength="3" placeholder="e.g. Rollback procedure for checkout-service" /></label>
              <div class="form-row">
                <label>Category
                  <select name="category">
                    <option value="decision">Decision</option><option value="policy">Policy</option>
                    <option value="runbook">Runbook</option><option value="architecture">Architecture</option>
                    <option value="lesson">Lesson</option><option value="other" selected>Other</option>
                  </select>
                </label>
                <label>Source <input name="source" required minlength="2" placeholder="postmortem / ticket #123" /></label>
              </div>
              <label>Tags (comma separated) <input name="tags" placeholder="checkout, deployment, rollback" /></label>
              <label>Content <textarea name="content" required minlength="10" rows="4" placeholder="What was decided or learned?"></textarea></label>
              <label class="checkbox-row"><input type="checkbox" name="synthetic" /> Mark as synthetic/demo data</label>
              <button class="primary-button" type="submit" id="modSaveKnowledgeBtn">Save &amp; Retain in Hindsight</button>
            </form>
          </div>
          <div class="module-card">
            <h3>Stored Knowledge Records (${state.knowledge.length})</h3>
            <div class="module-list">${
              state.knowledge.length
                ? state.knowledge
                    .map(
                      (k) => `<div class="module-item"><strong>${escapeHtml(k.knowledge_id)} · ${escapeHtml(k.title)}</strong><small>${escapeHtml(k.category)} · source: ${escapeHtml(k.source)} · ${escapeHtml(fmtDate(k.created_at))}</small><div style="margin-top:4px">${escapeHtml(shortText(k.content, 200))}</div></div>`
                    )
                    .join('')
                : '<div class="module-item">No knowledge records yet.</div>'
            }</div>
          </div>
        </div>
      `;
      $('#modMemSeedBtn')?.addEventListener('click', () => seedDemoOutages(true));
      $('#modAbIncidentSelect')?.addEventListener('change', (e) => {
        state.chatIncidentId = e.target.value;
        renderModuleView('memory');
      });
      $('#modAbRunBtn')?.addEventListener('click', async () => {
        const iid = $('#modAbIncidentSelect')?.value;
        if (!iid) return;
        const btn = $('#modAbRunBtn');
        btn.disabled = true;
        btn.textContent = 'Running A/B Test…';
        try {
          state.lastEvalByIncident[iid] = await api(`/api/incidents/${encodeURIComponent(iid)}/evaluate`, {
            method: 'POST',
            body: JSON.stringify({ use_memory: true, budget: 'mid', max_tokens: 2048 }),
          });
          await refreshData();
          renderModuleView('memory');
          showToast(`Before / After comparison ready for ${iid}`);
        } catch (err) {
          showToast(err.message);
          btn.disabled = false;
          btn.textContent = 'Run Before / After A/B Test ✦';
        }
      });
      $('#modKnowledgeForm')?.addEventListener('submit', async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const btn = $('#modSaveKnowledgeBtn');
        btn.disabled = true;
        try {
          const payload = {
            title: String(fd.get('title') || '').trim(),
            category: String(fd.get('category') || 'other'),
            source: String(fd.get('source') || '').trim(),
            tags: String(fd.get('tags') || '').split(',').map((s) => s.trim()).filter(Boolean),
            content: String(fd.get('content') || '').trim(),
            synthetic: fd.get('synthetic') === 'on',
          };
          const res = await api('/api/knowledge', { method: 'POST', body: JSON.stringify(payload) });
          await refreshData();
          renderModuleView('memory');
          showToast(res.deduped ? 'Duplicate knowledge skipped' : `Saved ${res.knowledge.knowledge_id}`);
        } catch (err) {
          showToast(err.message);
        } finally {
          btn.disabled = false;
        }
      });
      return;
    }

    if (view === 'meetings') {
      mod.innerHTML = `
        <section class="page-heading"><div><div class="eyebrow"><span class="live-dot"></span> MEETING INTELLIGENCE</div><h1>Meetings<span class="accent">.</span></h1><p>Save meeting notes, extract summary/decisions/actions with LLM, and retain to Hindsight.</p></div></section>
        <div class="module-grid">
          <div class="module-card">
            <h3>Capture Meeting Notes</h3>
            <form id="modMeetingForm" class="cipher-form">
              <label>Title <input name="title" required minlength="3" placeholder="Incident postmortem / planning meeting" /></label>
              <div class="form-row">
                <label>Date <input name="meeting_date" placeholder="YYYY-MM-DD" /></label>
                <label>Source <input name="source" value="manual_entry" /></label>
              </div>
              <label>Participants (comma separated) <input name="participants" placeholder="Alex, Hannah, Jordan" /></label>
              <label>Notes / transcript <textarea name="notes" required minlength="10" rows="5" placeholder="Paste meeting notes or transcript..."></textarea></label>
              <button class="primary-button" type="submit" id="modSaveMeetingBtn">Save Meeting</button>
            </form>
          </div>
          <div class="module-card">
            <h3>Saved Meetings (${state.meetings.length})</h3>
            <div class="module-list">${
              state.meetings.length
                ? state.meetings
                    .map((m) => {
                      const a = m.analysis || null;
                      return `<div class="module-item"><strong>${escapeHtml(m.meeting_id)} · ${escapeHtml(m.title)}</strong><small>${escapeHtml(m.meeting_date || '')} · ${a ? `Analyzed (decisions: ${(a.decisions || []).length}, actions: ${(a.action_items || []).length})` : 'Not analyzed yet'}</small><div style="margin-top:4px">${escapeHtml(shortText(a?.summary || m.notes, 200))}</div><div class="module-actions" style="margin-top:8px"><button class="secondary-button" data-analyze-meeting="${escapeHtml(m.meeting_id)}" type="button">Analyze &amp; Retain ↗</button></div></div>`;
                    })
                    .join('')
                : '<div class="module-item">No meetings recorded yet.</div>'
            }</div>
          </div>
        </div>
      `;
      $('#modMeetingForm')?.addEventListener('submit', async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const btn = $('#modSaveMeetingBtn');
        btn.disabled = true;
        try {
          const res = await api('/api/meetings', {
            method: 'POST',
            body: JSON.stringify({
              title: String(fd.get('title') || '').trim(),
              meeting_date: String(fd.get('meeting_date') || '').trim(),
              participants: String(fd.get('participants') || '').split(',').map((s) => s.trim()).filter(Boolean),
              source: String(fd.get('source') || 'manual_entry').trim() || 'manual_entry',
              notes: String(fd.get('notes') || '').trim(),
              synthetic: false,
            }),
          });
          await refreshData();
          renderModuleView('meetings');
          showToast(`Saved ${res.meeting.meeting_id}`);
        } catch (err) {
          showToast(err.message);
        } finally {
          btn.disabled = false;
        }
      });
      $$('[data-analyze-meeting]', mod).forEach((b) =>
        b.addEventListener('click', async () => {
          b.disabled = true;
          b.textContent = 'Analyzing…';
          try {
            const res = await api(`/api/meetings/${encodeURIComponent(b.dataset.analyzeMeeting)}/analyze`, {
              method: 'POST',
              body: JSON.stringify({ retain: true }),
            });
            await refreshData();
            renderModuleView('meetings');
            showToast(res.hindsight?.ok ? 'Meeting analyzed & retained' : 'Meeting analyzed locally');
          } catch (err) {
            showToast(err.message);
            b.disabled = false;
            b.textContent = 'Analyze & Retain ↗';
          }
        })
      );
      return;
    }

    if (view === 'projects') {
      const selId = state.selectedProjectId || state.projects[0]?.project_id || '';
      state.selectedProjectId = selId;
      const projOpts = state.projects.length
        ? state.projects.map((p) => `<option value="${escapeHtml(p.project_id)}" ${p.project_id === selId ? 'selected' : ''}>${escapeHtml(p.project_id)} — ${escapeHtml(p.name)} (${escapeHtml(p.status)})</option>`).join('')
        : '<option value="">No projects yet</option>';
      const pa = state.lastProjectAsk;

      mod.innerHTML = `
        <section class="page-heading"><div><div class="eyebrow"><span class="live-dot"></span> PROJECT INTELLIGENCE</div><h1>Projects<span class="accent">.</span></h1><p>Track milestones, decisions, and blockers; retain updates to Hindsight; ask status questions.</p></div></section>
        <div class="module-grid">
          <div class="module-card">
            <h3>Create Project</h3>
            <form id="modProjectForm" class="cipher-form">
              <div class="form-row">
                <label>Name <input name="name" required minlength="2" placeholder="Auth Migration" /></label>
                <label>Owner <input name="owner" placeholder="Owner" /></label>
              </div>
              <div class="form-row">
                <label>Status <select name="status"><option value="planned">Planned</option><option value="active" selected>Active</option><option value="blocked">Blocked</option><option value="completed">Completed</option></select></label>
                <label class="checkbox-row"><input type="checkbox" name="synthetic" /> Synthetic/demo</label>
              </div>
              <label>Description <textarea name="description" rows="2" placeholder="Project goal and scope"></textarea></label>
              <button class="primary-button" type="submit" id="modSaveProjectBtn">Create Project</button>
            </form>
            <h3 style="margin-top:18px">Add Project Update &amp; Retain</h3>
            <form id="modProjectUpdateForm" class="cipher-form">
              <label>Project <select id="modProjUpdateSelect">${projOpts}</select></label>
              <div class="form-row">
                <label>Type <select name="kind"><option value="milestone">Milestone</option><option value="decision">Decision</option><option value="blocker">Blocker</option><option value="status_update">Status update</option><option value="note" selected>Note</option></select></label>
                <label>Source <input name="source" value="manual_entry" /></label>
              </div>
              <label>Title <input name="title" required minlength="3" /></label>
              <label>Content <textarea name="content" required minlength="3" rows="2"></textarea></label>
              <button class="secondary-button" type="submit" id="modSaveProjUpdateBtn">Add Update &amp; Retain</button>
            </form>
          </div>
          <div class="module-card">
            <h3>Project Details &amp; Q&amp;A</h3>
            <form class="cipher-form" id="modProjAskForm">
              <label>Selected project <select id="modProjSelect">${projOpts}</select></label>
              <div id="modProjDetails" class="module-list"><div class="module-item">Select a project to view details.</div></div>
              <label>Ask project question <textarea id="modProjQ" rows="2" placeholder="What is blocking this project?"></textarea></label>
              <button class="primary-button" type="submit" id="modProjAskBtn">Ask Project Question ↗</button>
            </form>
            ${pa ? `<div class="module-item" style="margin-top:10px"><strong>${escapeHtml(pa.answer?.status_assessment || 'status')} · conf: ${escapeHtml(pa.answer?.confidence || 'low')}</strong><div>${escapeHtml(pa.answer?.answer || '')}</div></div>` : ''}
          </div>
        </div>
      `;

      const loadSelectedProjectDetails = async (pid) => {
        const box = $('#modProjDetails');
        if (!pid || !box) return;
        try {
          const data = await api(`/api/projects/${encodeURIComponent(pid)}`);
          const p = data.project;
          const updates = data.updates || [];
          box.innerHTML = `<div class="module-item"><strong>${escapeHtml(p.name)} (${escapeHtml(p.status)})</strong><small>Owner: ${escapeHtml(p.owner || '—')} · Updates: ${updates.length}</small><div>${escapeHtml(p.description || '')}</div></div>` +
            updates.slice(0, 5).map((u) => `<div class="module-item"><strong>${escapeHtml(u.kind)}: ${escapeHtml(u.title)}</strong><small>${escapeHtml(fmtDate(u.created_at))}</small><div>${escapeHtml(shortText(u.content, 160))}</div></div>`).join('');
        } catch (err) {
          box.innerHTML = `<div class="module-item">${escapeHtml(err.message)}</div>`;
        }
      };
      if (selId) loadSelectedProjectDetails(selId);

      $('#modProjSelect')?.addEventListener('change', (e) => {
        state.selectedProjectId = e.target.value;
        loadSelectedProjectDetails(state.selectedProjectId);
      });

      $('#modProjectForm')?.addEventListener('submit', async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        try {
          const res = await api('/api/projects', {
            method: 'POST',
            body: JSON.stringify({
              name: String(fd.get('name') || '').trim(),
              owner: String(fd.get('owner') || '').trim(),
              status: String(fd.get('status') || 'active'),
              description: String(fd.get('description') || '').trim(),
              synthetic: fd.get('synthetic') === 'on',
            }),
          });
          state.selectedProjectId = res.project.project_id;
          await refreshData();
          renderModuleView('projects');
          showToast(`Created ${res.project.project_id}`);
        } catch (err) {
          showToast(err.message);
        }
      });

      $('#modProjectUpdateForm')?.addEventListener('submit', async (e) => {
        e.preventDefault();
        const pid = $('#modProjUpdateSelect')?.value;
        if (!pid) return showToast('Select a project first');
        const fd = new FormData(e.target);
        try {
          const res = await api(`/api/projects/${encodeURIComponent(pid)}/updates`, {
            method: 'POST',
            body: JSON.stringify({
              kind: String(fd.get('kind') || 'note'),
              source: String(fd.get('source') || 'manual_entry').trim() || 'manual_entry',
              title: String(fd.get('title') || '').trim(),
              content: String(fd.get('content') || '').trim(),
              synthetic: false,
            }),
          });
          state.selectedProjectId = pid;
          await refreshData();
          renderModuleView('projects');
          showToast(res.hindsight?.ok ? 'Update saved & retained' : 'Update saved locally');
        } catch (err) {
          showToast(err.message);
        }
      });

      $('#modProjAskForm')?.addEventListener('submit', async (e) => {
        e.preventDefault();
        const pid = $('#modProjSelect')?.value;
        const q = $('#modProjQ')?.value.trim();
        if (!pid || !q) return showToast('Select a project and enter a question');
        const btn = $('#modProjAskBtn');
        btn.disabled = true;
        try {
          state.lastProjectAsk = await api(`/api/projects/${encodeURIComponent(pid)}/ask`, {
            method: 'POST',
            body: JSON.stringify({ question: q, budget: 'mid', max_tokens: 2048 }),
          });
          renderModuleView('projects');
          showToast('Project answer generated');
        } catch (err) {
          showToast(err.message);
        } finally {
          btn.disabled = false;
        }
      });
      return;
    }

    if (view === 'knowledge') {
      const signals = state.proactive?.signals || [];
      const hub = [
        ...state.knowledge.map((k) => ({ kind: 'Knowledge', id: k.knowledge_id, title: k.title, text: k.content, meta: `${k.category} · ${k.source}`, when: k.created_at })),
        ...state.meetings.map((m) => ({ kind: 'Meeting', id: m.meeting_id, title: m.title, text: m.analysis?.summary || m.notes, meta: m.source, when: m.created_at })),
        ...state.projects.map((p) => ({ kind: 'Project', id: p.project_id, title: p.name, text: p.description || p.status, meta: `status: ${p.status}`, when: p.created_at })),
      ].sort((a, b) => String(b.when || '').localeCompare(String(a.when || '')));

      mod.innerHTML = `
        <section class="page-heading">
          <div><div class="eyebrow"><span class="live-dot"></span> KNOWLEDGE HUB &amp; PROACTIVE SIGNALS</div><h1>Knowledge Base<span class="accent">.</span></h1><p>Unified organizational records paired with proactive signals derived from actual stored data.</p></div>
          <button class="secondary-button" id="modRefreshProactive" type="button">Refresh Signals</button>
        </section>
        <div class="module-grid">
          <div class="module-card">
            <h3>Knowledge Hub (${hub.length})</h3>
            <div class="module-list">${
              hub.length
                ? hub.slice(0, 20).map((h) => `<div class="module-item"><strong>${escapeHtml(h.kind)} · ${escapeHtml(h.id)} — ${escapeHtml(h.title)}</strong><small>${escapeHtml(h.meta)} · ${escapeHtml(fmtDate(h.when))}</small><div>${escapeHtml(shortText(h.text, 180))}</div></div>`).join('')
                : '<div class="module-item">No knowledge, meeting, or project records yet.</div>'
            }</div>
          </div>
          <div class="module-card">
            <h3>Proactive Intelligence (${signals.length})</h3>
            <div class="module-list">${
              signals.length
                ? signals
                    .map(
                      (s) => `<div class="module-item"><strong>[${escapeHtml((s.severity || 'low').toUpperCase())}] ${escapeHtml(s.title)}</strong><div>${escapeHtml(s.explanation)}</div><small>Action: ${escapeHtml(s.recommended_action || '')}</small></div>`
                    )
                    .join('')
                : '<div class="module-item">No proactive signals detected from stored records.</div>'
            }</div>
          </div>
        </div>
      `;
      $('#modRefreshProactive')?.addEventListener('click', async () => {
        await refreshData();
        renderModuleView('knowledge');
        showToast('Proactive signals refreshed');
      });
      return;
    }

    if (view === 'analytics') {
      const a = state.analytics || {};
      const fo = a.fix_outcomes || {};
      const lm = a.learning_metrics || {};
      const serviceItems = Object.entries(a.by_service || {})
        .map(([label, count]) => ({ label, count }))
        .sort((x, y) => y.count - x.count);
      const rcItems = (a.top_recurring_root_causes || []).map((r) => ({ label: r.root_cause, count: r.count }));
      mod.innerHTML = `
        <section class="page-heading"><div><div class="eyebrow"><span class="live-dot"></span> RELIABILITY ANALYTICS &amp; LEARNING CURVE</div><h1>Analytics<span class="accent">.</span></h1><p>Fix outcomes, Hindsight learning progression, recurring root causes, and service hotspots across stored incidents.</p></div></section>
        <div class="module-stats">
          <div class="module-card"><div class="eyebrow small">WORKED FIXES</div><div class="signal-number">${fo.worked ?? 0}</div><div class="module-sub">Verified successful outcomes</div></div>
          <div class="module-card"><div class="eyebrow small">FAILED FIXES</div><div class="signal-number">${fo.failed ?? 0}</div><div class="module-sub">Negative signals remembered</div></div>
          <div class="module-card"><div class="eyebrow small">MEMORY-ENABLED RUNS</div><div class="signal-number">${lm.memory_enabled_runs ?? 0}</div><div class="module-sub">Out of ${lm.total_investigations ?? 0} total runs</div></div>
          <div class="module-card"><div class="eyebrow small">MEAN TIME TO RESPOND</div><div class="signal-number">${formatMttrHtml(a.avg_resolution_seconds)}</div><div class="module-sub">${lm.resolution_rate_pct ?? 0}% resolved · ${fo.partial ?? 0} partial</div></div>
        </div>
        <div class="module-grid">
          <div class="module-card"><h3>Recurring Root Causes</h3>${renderBarsHtml(rcItems, true)}</div>
          <div class="module-card"><h3>Incidents by Service</h3>${renderBarsHtml(serviceItems, false)}</div>
        </div>
      `;
      return;
    }

    if (view === 'security') {
      const apiH = state.health.api;
      const hs = state.health.hindsight;
      const gq = state.health.groq;
      mod.innerHTML = `
        <section class="page-heading"><div><div class="eyebrow"><span class="live-dot"></span> SYSTEM, SECURITY &amp; INTEGRATIONS</div><h1>System Status<span class="accent">.</span></h1><p>Live connectivity checks for Hindsight Cloud &amp; LLM providers plus honest security/connector boundaries.</p></div></section>
        <div class="module-grid">
          <div class="module-card">
            <h3>Live Integrations &amp; Storage</h3>
            <div class="module-list">
              <div class="module-item"><strong>Hindsight Cloud (Memory)</strong><small>${hs?.ok ? `Connected (bank: ${escapeHtml(hs.bank?.bank_id || apiH?.bank_id || '')})` : escapeHtml(hs?.error || (apiH?.hindsight_configured ? 'Checking / check failed' : 'Not configured in .env'))}</small></div>
              <div class="module-item"><strong>LLM Provider (${escapeHtml(apiH?.primary_provider || 'groq')})</strong><small>${gq?.ok ? `Connected (primary: ${escapeHtml(gq.configured_primary_model || apiH?.primary_model || '')}, fallback: ${escapeHtml(apiH?.fallback_model || 'none')})` : escapeHtml(gq?.error || (apiH?.llm_configured ? `Configured (${apiH?.primary_model || ''})` : 'Not configured in .env'))}</small></div>
              <div class="module-item"><strong>Local Storage Backend</strong><small>${escapeHtml(apiH?.storage_backend || 'sqlite')} (migrated via backend/db.py &amp; backend/migrate.py)</small></div>
              <div class="module-item"><strong>External Connectors</strong><small>Slack, Jira, GitHub, and Calendar connectors are not implemented in this local demo (no fake syncs).</small></div>
            </div>
          </div>
          <div class="module-card">
            <h3>Security &amp; Administration</h3>
            <div class="module-list">
              <div class="module-item"><strong>Authentication / RBAC</strong><small>Not implemented in this local demo; do not expose directly as multi-tenant production auth.</small></div>
              <div class="module-item"><strong>Secrets Handling</strong><small>Implemented: API keys remain backend-only in .env (never in frontend code).</small></div>
              <div class="module-item"><strong>Payload Validation</strong><small>Implemented via FastAPI + Pydantic v2 models across incidents, agent runs, assistant chat, knowledge, meetings, and projects.</small></div>
            </div>
          </div>
        </div>
      `;
    }
  }

  async function seedDemoOutages(skipConfirm = false) {
    if (!skipConfirm && !confirm('Seed synthetic demo incidents and retain them in Hindsight Cloud? Existing demo records are skipped.')) return;
    try {
      const res = await api('/api/demo/seed', { method: 'POST' });
      await refreshData();
      renderModuleView(state.currentView);
      showToast(`Added ${res.added_count ?? 0} demo outage(s), skipped ${res.skipped_count ?? 0} existing`);
    } catch (err) {
      showToast(err.message);
    }
  }

  // ---------- Global Command Palette & Navigation ----------
  const commandPalette = $('#commandPalette');
  const commandBackdrop = $('#commandBackdrop');
  const commandInput = $('#commandInput');

  const openCommand = () => {
    commandPalette.classList.add('open');
    commandBackdrop.classList.add('open');
    setTimeout(() => commandInput.focus(), 50);
  };

  const closeCommand = () => {
    commandPalette.classList.remove('open');
    commandBackdrop.classList.remove('open');
    commandInput.value = '';
    $$('.command-result').forEach((item) => {
      item.style.display = 'flex';
    });
  };

  function selectView(view, customLabel = null) {
    state.currentView = view;
    $$('.nav-item').forEach((nav) => nav.classList.toggle('active', nav.dataset.view === view));
    const navMatch = $(`.nav-item[data-view="${view}"]`);
    const label = customLabel || navMatch?.querySelector('.nav-text')?.textContent.trim() || view;
    $('.breadcrumb .current').textContent = view === 'overview' ? 'Incident response' : label;
    renderModuleView(view);
    showToast(`${label} view selected`);
  }

  $$('.nav-item').forEach((item) => {
    item.addEventListener('click', () => selectView(item.dataset.view || 'overview'));
  });

  $$('.tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      $$('.tab').forEach((button) => button.classList.remove('active'));
      tab.classList.add('active');
      state.currentFilter = tab.dataset.filter || 'all';
      applyIncidentFilter();
      showToast(state.currentFilter === 'all' ? 'Showing all active incidents' : `Filtered to ${tab.textContent.trim()}`);
    });
  });

  $('.search').addEventListener('click', openCommand);
  commandBackdrop.addEventListener('click', closeCommand);

  document.addEventListener('keydown', (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      openCommand();
    }
    if (event.key === 'Escape') {
      closeCommand();
      closeDrawer();
      closeDeclare();
    }
  });

  commandInput.addEventListener('input', () => {
    const query = commandInput.value.toLowerCase();
    $$('.command-result').forEach((item) => {
      item.style.display = item.textContent.toLowerCase().includes(query) ? 'flex' : 'none';
    });
  });

  commandInput.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      const first = $$('.command-result').find((item) => item.style.display !== 'none');
      if (first) first.click();
    }
  });

  $$('[data-command]').forEach((item) => {
    item.addEventListener('click', () => {
      const cmd = item.dataset.command;
      if (cmd === 'privacy') selectView('security', 'Security & System');
      else selectView(cmd);
      closeCommand();
    });
  });

  $('#viewIncidents').addEventListener('click', () => selectView('incidents'));
  $('#viewAllActions')?.addEventListener('click', () => selectView('knowledge'));
  $('#openMemorySources')?.addEventListener('click', () => openDrawerForId(state.selectedId));

  $('#sendChat').addEventListener('click', () => {
    const input = $('#chatInput');
    if (input.value.trim()) {
      const q = input.value;
      input.value = '';
      askWorkmind(q);
    }
  });

  $('#chatInput').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') $('#sendChat').click();
  });

  $$('.copilot-suggestions button').forEach((button) => {
    button.addEventListener('click', () => {
      const action = button.dataset.action;
      const activeId = state.incidents.some((i) => i.incident_id === state.selectedId)
        ? state.selectedId
        : state.incidents[0]?.incident_id;
      if (!activeId) {
        selectView('incidents');
        showToast('Load demo data or declare an incident first');
        return;
      }
      if (action === 'analyze-active') {
        askWorkmind(`Analyze ${activeId} using past similar incidents in Hindsight and summarize the top root cause and next steps.`);
      } else if (action === 'recall-fixes') {
        askWorkmind(`For ${activeId}, recall which historical fixes worked and which fixes failed in Hindsight memory.`);
      } else {
        askWorkmind(`Draft a concise incident stakeholder update for ${activeId} citing current status and grounded next steps.`);
      }
    });
  });

  const commandComposer = $('#commandComposer');
  const sendCommand = () => {
    const q = commandComposer.value.trim() || commandComposer.placeholder;
    commandComposer.value = '';
    askWorkmind(q);
  };
  $('#commandSend').addEventListener('click', sendCommand);
  commandComposer.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') sendCommand();
  });

  $('#modelBtn')?.addEventListener('click', () => {
    const apiH = state.health.api;
    if (apiH) {
      showToast(`Provider: ${apiH.primary_provider} · Primary: ${apiH.primary_model || 'unset'} · Fallback: ${apiH.fallback_model || 'none'}`);
    } else {
      selectView('security', 'System Status');
    }
  });

  $('#agentBtn')?.addEventListener('click', () => {
    if (state.incidents.some((i) => i.incident_id === state.selectedId)) {
      runAutonomousAgent(state.selectedId);
    } else {
      selectView('copilot', 'AI Copilot');
    }
  });
  $('#seedOverviewBtn')?.addEventListener('click', () => seedDemoOutages(true));
  $('#attachBtn')?.addEventListener('click', openDeclare);
  $('#workspaceSwitcher')?.addEventListener('click', () => showToast('Workspace: Northstar Security'));
  $$('.sidebar-utility').forEach((btn) =>
    btn.addEventListener('click', () => {
      const util = btn.dataset.utility;
      if (util === 'timeline') selectView('incidents');
      else selectView('knowledge');
    })
  );
  $('#settingsBtn')?.addEventListener('click', () => selectView('security', 'Security & System'));
  $('.notification')?.addEventListener('click', () => selectView('knowledge'));
  $('.help')?.addEventListener('click', () => showToast('Press ⌘ K to open command palette'));

  $$('.win-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const mode = btn.dataset.layout;
      if (mode === 'reset') {
        document.body.classList.remove('hide-sidebar', 'hide-command', 'hide-copilot');
        $$('.win-btn').forEach((b) => b.classList.remove('active'));
        showToast('Layout reset');
        return;
      }
      document.body.classList.toggle(`hide-${mode}`);
      btn.classList.toggle('active');
    });
  });

  async function refreshData() {
    try {
      const [incRes, anaRes, proRes, knowRes, meetRes, projRes] = await Promise.all([
        api('/api/incidents'),
        api('/api/analytics'),
        api('/api/proactive'),
        api('/api/knowledge'),
        api('/api/meetings'),
        api('/api/projects'),
      ]);
      state.apiReachable = true;
      state.incidents = incRes.incidents || [];
      state.analytics = anaRes.analytics || null;
      state.proactive = proRes || null;
      state.knowledge = knowRes.knowledge || [];
      state.meetings = meetRes.meetings || [];
      state.projects = projRes.projects || [];
      renderOverviewFromBackend();
    } catch {
      state.apiReachable = false;
      bindIncidentRows();
    }
  }

  function updateLiveClock() {
    const el = $('#liveClock');
    if (!el) return;
    const now = new Date();
    const day = String(now.getUTCDate()).padStart(2, '0');
    const months = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'];
    const mon = months[now.getUTCMonth()];
    const yr = now.getUTCFullYear();
    const hh = String(now.getUTCHours()).padStart(2, '0');
    const mm = String(now.getUTCMinutes()).padStart(2, '0');
    el.textContent = `· ${day} ${mon} ${yr} / ${hh}:${mm} UTC`;
  }

  updateLiveClock();
  setInterval(updateLiveClock, 30000);
  bindIncidentRows();
  bindActionButtons();
  loadHealth();
  refreshData();
})();

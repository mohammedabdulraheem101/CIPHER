(() => {
  'use strict';

  const state = {
    apiReachable: false,
    health: null,
    incidents: [],
    analytics: null,
    proactive: null,
    knowledge: [],
    meetings: [],
    projects: [],
    selectedId: 'INC-2841',
    currentView: 'overview',
    currentFilter: 'all',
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

  const toast = $('#toast');
  const showToast = (message) => {
    toast.firstChild.textContent = message + ' ';
    toast.classList.add('show');
    clearTimeout(window.toastTimer);
    window.toastTimer = setTimeout(() => toast.classList.remove('show'), 3200);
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
      const detail = data?.detail;
      const msg =
        typeof detail === 'string'
          ? detail
          : detail?.error || detail?.hindsight_error || detail?.message || data?.message || `Request failed (${res.status})`;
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

  // ---------- Overview Queue & Cards ----------
  function renderOverviewFromBackend() {
    const incidents = state.incidents;
    const listEl = $('#incidentList');
    const cards = $$('.signal-card');

    if (state.apiReachable && cards.length >= 4) {
      const openCount = incidents.filter((i) => i.status !== 'resolved').length;
      const critCount = incidents.filter((i) => i.status !== 'resolved' && i.severity === 'critical').length;
      const resolvedCount = incidents.filter((i) => i.status === 'resolved').length;
      if (incidents.length > 0) {
        cards[0].querySelector('.signal-number').textContent = String(openCount).padStart(2, '0');
        cards[0].querySelector('.signal-footer span:first-child').innerHTML = `${critCount} critical requires<br>attention`;
        cards[0].querySelector('.trend-down').innerHTML = `${resolvedCount} resolved<br>total`;
      }

      if (state.proactive) {
        const actionsCount = (state.proactive.signals || []).filter((s) => s.type === 'unresolved_action_item').length;
        const projCount = state.proactive.summary?.project_count ?? state.projects.length;
        if (actionsCount > 0 || projCount > 0) {
          cards[2].querySelector('.signal-number').textContent = String(actionsCount).padStart(2, '0');
          cards[2].querySelector('.signal-footer span:first-child').textContent = `Across ${projCount} project${projCount === 1 ? '' : 's'}`;
        }
      }

      if (state.health) {
        const score = state.health.hindsight_configured && state.health.groq_configured ? 96 : state.health.hindsight_configured || state.health.groq_configured ? 65 : 40;
        cards[3].querySelector('.signal-number').innerHTML = `${score}<span class="unit">%</span>`;
        cards[3].querySelector('.signal-footer span:first-child').textContent =
          score >= 90 ? 'Hindsight + Groq ready' : 'Set API keys in .env';
        const navIncCount = $('.nav-item[data-view="incidents"] .nav-count');
        if (navIncCount && incidents.length > 0) {
          navIncCount.textContent = String(openCount).padStart(2, '0');
        }
      }
    }

    if (!state.apiReachable || incidents.length === 0) {
      bindIncidentRows();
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
      if (filter === 'all') {
        row.hidden = false;
      } else if (filter === 'critical') {
        row.hidden = row.dataset.severity !== 'critical';
      } else {
        row.hidden = row.dataset.status ? row.dataset.status === 'resolved' : !row.textContent.includes('AR');
      }
    });
  }

  // ---------- Incident Drawer ----------
  const drawer = $('#incidentDrawer');
  const backdrop = $('#drawerBackdrop');

  function getIncidentById(id) {
    const live = state.incidents.find((i) => i.incident_id === id);
    if (live) return live;
    return fallbackDetails[id] || null;
  }

  function renderDrawerContent(inc) {
    const meta = severityMeta[inc.severity] || severityMeta.critical;
    const isResolved = inc.status === 'resolved';
    const lastInv = (inc.investigations || []).slice(-1)[0];
    const analysis = lastInv?.analysis || null;
    const memories = lastInv?.recalled_memories || [];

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
    const memBox = $('#drawerMemoriesList');
    const evBtn = $('#drawerEvidenceBtn');

    if (analysis) {
      $('#drawerConfidence').textContent = `✦ ${(analysis.confidence || 'low').toUpperCase()} confidence`;
      $('#drawerAssessment').textContent = analysis.summary || 'Investigation completed.';
      const chips = [
        `<span class="drawer-chip ${analysis.memory_used ? 'ok' : 'warn'}">memory: ${analysis.memory_used ? 'enabled' : 'disabled'}</span>`,
        ...(analysis.similar_incident_ids || []).map((id) => `<span class="drawer-chip">${escapeHtml(id)}</span>`),
        ...(analysis.warnings || []).slice(0, 2).map((w) => `<span class="drawer-chip warn">${escapeHtml(shortText(w, 60))}</span>`),
      ];
      metaList.innerHTML = chips.join('');

      evBtn.innerHTML = `View ${memories.length} supporting memories <span>↗</span>`;
      memBox.innerHTML = memories.length
        ? memories
            .slice(0, 6)
            .map(
              (m) => `
              <div class="memory-snippet">
                <small>${escapeHtml(m.incident_id || m.document_id || 'memory')} · ${escapeHtml((m.evidence_class || 'observation').replaceAll('_', ' '))}</small>
                <div>${escapeHtml(shortText(m.text, 220))}</div>
              </div>`
            )
            .join('')
        : '<div class="memory-snippet">No matching Hindsight memories retrieved.</div>';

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
          .slice(0, 5)
          .map(
            (it) => `<button type="button"><span class="action-number">${it.num}</span><span><b>${escapeHtml(it.title)}</b><small>${escapeHtml(it.sub)}</small></span><span>→</span></button>`
          )
          .join('');
      }
    } else {
      $('#drawerConfidence').textContent = inc.verified_root_cause ? '✦ Verified outcome' : '✦ Ready to investigate';
      $('#drawerAssessment').textContent =
        inc.verified_root_cause
          ? `Verified root cause: ${inc.verified_root_cause}. Fix: ${inc.verified_fix || 'Recorded'}`
          : inc.assessment || 'Run "Investigate with Memory" below to recall past outages from Hindsight Cloud and generate grounded recommendations with Groq.';
      metaList.innerHTML = inc.feedback?.length
        ? inc.feedback.slice(-2).map((f) => `<span class="drawer-chip ${f.outcome === 'worked' ? 'ok' : 'bad'}">feedback: ${escapeHtml(f.outcome)}</span>`).join('')
        : '';
      evBtn.innerHTML = state.incidents.some((x) => x.incident_id === inc.incident_id)
        ? 'View recalled memories (0) <span>↗</span>'
        : 'View 14 supporting memories <span>↗</span>';
      memBox.innerHTML = '';
      memBox.hidden = true;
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
      button.onclick = () => showToast(`${button.querySelector('b')?.textContent || 'Action'} queued for engineer review`);
    });
  }

  // ---------- Live Investigation / Evaluation / Feedback ----------
  async function runInvestigate(id, useMemory = true) {
    if (!state.incidents.some((i) => i.incident_id === id)) {
      showToast('Preview row only — declare or seed an incident to run live Hindsight + Groq investigation');
      return;
    }
    const btn = $('#investigateIncidentBtn');
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = 'Recalling & analyzing…';
    try {
      const data = await api(`/api/incidents/${encodeURIComponent(id)}/investigate`, {
        method: 'POST',
        body: JSON.stringify({ use_memory: useMemory, budget: 'mid', max_tokens: 2048 }),
      });
      await refreshData();
      openDrawerForId(id);
      updateCopilotFromInvestigation(id, data.investigation);
      showToast(`Investigation complete for ${id}`);
    } catch (err) {
      $('#drawerAssessment').textContent = `Investigation unavailable: ${err.message}`;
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
      const data = await api(`/api/incidents/${encodeURIComponent(id)}/evaluate`, {
        method: 'POST',
        body: JSON.stringify({ use_memory: true, budget: 'mid', max_tokens: 2048 }),
      });
      await refreshData();
      openDrawerForId(id);
      const notes = (data.comparison_notes || []).join(' ');
      if (notes) $('#drawerAssessment').textContent = `A/B Comparison: ${notes}`;
      showToast(`A/B evaluation finished for ${id}`);
    } catch (err) {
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
    if (!q) return;
    const incMatch = q.match(/INC-[A-Z0-9-]+/i);
    if (incMatch && state.incidents.some((i) => i.incident_id.toUpperCase() === incMatch[0].toUpperCase())) {
      await runInvestigate(incMatch[0].toUpperCase(), true);
      return;
    }
    if (!state.apiReachable) {
      showToast('Backend offline — start uvicorn backend.main:app for live Workmind answers');
      return;
    }
    showToast('Querying Hindsight memory & Groq…');
    try {
      const data = await api('/api/knowledge/ask', {
        method: 'POST',
        body: JSON.stringify({ question: q, budget: 'mid', max_tokens: 2048 }),
      });
      const ans = data.answer || {};
      const memCount = (data.recalled_memories || []).length;
      $('.briefing p').innerHTML = `“${escapeHtml(ans.answer || 'No grounded answer returned.')}”`;
      $('.briefing-source b').textContent = `Based on ${memCount} retrieved memor${memCount === 1 ? 'y' : 'ies'}`;
      $('.briefing-source small').textContent = `Confidence: ${ans.confidence || 'low'}`;
      showToast('Workmind briefing updated');
    } catch (err) {
      $('.briefing p').textContent = `Unable to query live memory: ${err.message}`;
      showToast(err.message);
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
      state.selectedId = data.incident.incident_id;
      openDrawerForId(data.incident.incident_id);
      const hs = data.hindsight || {};
      showToast(hs.ok ? `${data.incident.incident_id} saved & retained in Hindsight` : `${data.incident.incident_id} saved locally`);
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
      notes: '',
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

  $('#investigateIncidentBtn').addEventListener('click', () => runInvestigate(state.selectedId, true));
  $('#evaluateIncident').addEventListener('click', () => runEvaluate(state.selectedId));
  $('#closeDrawer').addEventListener('click', closeDrawer);
  backdrop.addEventListener('click', closeDrawer);

  // ---------- Secondary Module Views ----------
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
          <div><div class="eyebrow"><span class="live-dot"></span> INCIDENT QUEUE</div><h1>Incidents<span class="accent">.</span></h1><p>Create, investigate with Hindsight memory, and record verified fix outcomes.</p></div>
          <div class="module-actions">
            <button class="secondary-button" id="modSeedBtn" type="button">Seed demo outages</button>
            <button class="primary-button" id="modDeclareBtn" type="button"><span>+</span> Declare Incident</button>
          </div>
        </section>
        <div class="module-card">
          <h3>Stored Incidents (${state.incidents.length})</h3>
          <div class="module-list">
            ${
              state.incidents.length
                ? state.incidents
                    .map(
                      (i) => `<div class="module-item"><strong>${escapeHtml(i.incident_id)} — ${escapeHtml(i.title)}</strong><small>${escapeHtml(i.severity)} · ${escapeHtml(i.status)} · ${escapeHtml(i.affected_service)}${i.verified_fix ? ` · Fix: ${escapeHtml(shortText(i.verified_fix, 80))}` : ''}</small><div class="module-actions" style="margin-top:8px"><button class="secondary-button" data-open-inc="${escapeHtml(i.incident_id)}" type="button">Open &amp; Investigate ↗</button></div></div>`
                    )
                    .join('')
                : '<div class="module-item">No incidents in local store yet. Click "Seed demo outages" or "Declare Incident".</div>'
            }
          </div>
        </div>
      `;
      $('#modDeclareBtn')?.addEventListener('click', openDeclare);
      $('#modSeedBtn')?.addEventListener('click', seedDemoOutages);
      $$('[data-open-inc]', mod).forEach((b) => b.addEventListener('click', () => openDrawerForId(b.dataset.openInc)));
      return;
    }

    if (view === 'analytics') {
      const a = state.analytics || {};
      const fo = a.fix_outcomes || {};
      mod.innerHTML = `
        <section class="page-heading"><div><div class="eyebrow"><span class="live-dot"></span> ANALYTICS</div><h1>Reliability &amp; Memory<span class="accent">.</span></h1><p>Verified root causes, resolution outcomes, and service hotspots.</p></div></section>
        <div class="module-grid">
          <div class="module-card"><h3>Incident &amp; Fix Outcomes</h3><div class="module-list"><div class="module-item"><strong>Total: ${a.total_incidents ?? 0}</strong> · Open: ${a.open_incidents ?? 0} · Resolved: ${a.resolved_incidents ?? 0}</div><div class="module-item">Worked: ${fo.worked ?? 0} · Failed: ${fo.failed ?? 0} · Partial: ${fo.partial ?? 0}</div></div></div>
          <div class="module-card"><h3>Top Recurring Root Causes</h3><div class="module-list">${
            (a.top_recurring_root_causes || []).length
              ? a.top_recurring_root_causes.map((r) => `<div class="module-item"><strong>${escapeHtml(r.root_cause)}</strong><small>${r.count} incident(s)</small></div>`).join('')
              : '<div class="module-item">No verified root causes recorded yet.</div>'
          }</div></div>
        </div>
      `;
      return;
    }

    if (view === 'memory' || view === 'knowledge' || view === 'copilot') {
      const signals = state.proactive?.signals || [];
      mod.innerHTML = `
        <section class="page-heading"><div><div class="eyebrow"><span class="live-dot"></span> ORGANIZATIONAL MEMORY</div><h1>${view === 'copilot' ? 'AI Copilot' : view === 'knowledge' ? 'Knowledge base' : 'Memory & Graph'}<span class="accent">.</span></h1><p>Hindsight Cloud organizational memory, runbooks, and proactive signals.</p></div></section>
        <div class="module-grid">
          <div class="module-card">
            <h3>Stored Knowledge (${state.knowledge.length})</h3>
            <div class="module-list">${
              state.knowledge.length
                ? state.knowledge.map((k) => `<div class="module-item"><strong>${escapeHtml(k.title)}</strong><small>${escapeHtml(k.category)} · ${escapeHtml(k.source)}</small></div>`).join('')
                : '<div class="module-item">No organizational knowledge records yet.</div>'
            }</div>
          </div>
          <div class="module-card">
            <h3>Proactive Signals (${signals.length})</h3>
            <div class="module-list">${
              signals.length
                ? signals.slice(0, 6).map((s) => `<div class="module-item"><strong>${escapeHtml(s.title)}</strong><small>${escapeHtml(s.explanation)}</small></div>`).join('')
                : '<div class="module-item">No proactive signals detected yet.</div>'
            }</div>
          </div>
        </div>
      `;
      return;
    }

    const items = view === 'projects' ? state.projects : state.meetings;
    mod.innerHTML = `
      <section class="page-heading"><div><div class="eyebrow"><span class="live-dot"></span> WORKSPACE MODULE</div><h1>${escapeHtml(view.charAt(0).toUpperCase() + view.slice(1))}<span class="accent">.</span></h1><p>Synced with FastAPI backend records.</p></div></section>
      <div class="module-card">
        <h3>${view === 'projects' ? 'Projects' : 'Meetings'} (${items.length})</h3>
        <div class="module-list">${
          items.length
            ? items.map((x) => `<div class="module-item"><strong>${escapeHtml(x.name || x.title)}</strong><small>${escapeHtml(x.status || x.meeting_date || '')}</small></div>`).join('')
            : `<div class="module-item">No ${escapeHtml(view)} recorded yet.</div>`
        }</div>
      </div>
    `;
  }

  async function seedDemoOutages() {
    try {
      const res = await api('/api/demo/seed', { method: 'POST' });
      await refreshData();
      renderModuleView(state.currentView);
      showToast(`Seeded ${res.added_count} demo incident(s)`);
    } catch (err) {
      showToast(err.message);
    }
  }

  // ---------- Global Command Palette ----------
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

  $$('.nav-item').forEach((item) => {
    item.addEventListener('click', () => {
      $$('.nav-item').forEach((nav) => nav.classList.remove('active'));
      item.classList.add('active');
      const view = item.dataset.view || 'overview';
      state.currentView = view;
      const label = item.querySelector('.nav-text')?.textContent.trim() || item.textContent.trim();
      $('.breadcrumb .current').textContent = label === 'Overview' ? 'Incident response' : label;
      renderModuleView(view);
      showToast(`${label} view selected`);
    });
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
      const target = $(`[data-view="${item.dataset.command}"]`);
      if (target) target.click();
      else showToast(`${item.textContent.trim()} opened`);
      closeCommand();
    });
  });

  $('#viewIncidents').addEventListener('click', () => $('[data-view="incidents"]').click());
  $('#viewAllActions')?.addEventListener('click', () => showToast('Showing open action items'));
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
      const label = button.querySelector('span')?.textContent.trim() || button.textContent.trim();
      showToast(`${label} draft created`);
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

  const models = ['GPT-5.6-Codex', 'Llama-3.3-70B (Groq)', 'Gemini-4-Pro'];
  let modelIdx = 0;
  $('#modelBtn')?.addEventListener('click', (event) => {
    modelIdx = (modelIdx + 1) % models.length;
    event.currentTarget.querySelector('span').textContent = models[modelIdx];
    showToast(`Model switched to ${models[modelIdx]}`);
  });

  $('#agentBtn')?.addEventListener('click', () => showToast('CIPHER Incident Agent active'));
  $('#attachBtn')?.addEventListener('click', () => openDeclare());
  $('#workspaceSwitcher')?.addEventListener('click', () => showToast('Workspace: Northstar Security'));
  $$('.sidebar-utility').forEach((btn) => btn.addEventListener('click', () => showToast(`${btn.textContent.trim()} panel toggled`)));
  $('#settingsBtn')?.addEventListener('click', () => showToast('Configure Hindsight & Groq keys in .env'));
  $('.notification')?.addEventListener('click', () => showToast('Incident alerts active'));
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
      const [health, incRes, anaRes, proRes, knowRes, meetRes, projRes] = await Promise.all([
        api('/api/health'),
        api('/api/incidents'),
        api('/api/analytics'),
        api('/api/proactive'),
        api('/api/knowledge'),
        api('/api/meetings'),
        api('/api/projects'),
      ]);
      state.apiReachable = true;
      state.health = health;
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

  bindIncidentRows();
  bindActionButtons();
  refreshData();
})();

const toast = document.querySelector('#toast');
const showToast = (message) => {
  toast.firstChild.textContent = message + ' ';
  toast.classList.add('show');
  clearTimeout(window.toastTimer);
  window.toastTimer = setTimeout(() => toast.classList.remove('show'), 2800);
};

const drawer = document.querySelector('#incidentDrawer');
const backdrop = document.querySelector('#drawerBackdrop');

const incidentDetails = {
  'INC-2841': {
    priority: 'P1',
    severityColor: 'var(--red)',
    age: 'Opened 18 minutes ago',
    service: 'Identity platform',
    assessment: 'This incident matches a known token theft pattern from Q3. Three unfamiliar sessions were created within 90 seconds of an OAuth consent event.',
    owners: '<span class="mini-avatar purple">HK</span><span class="mini-avatar orange">AR</span><span><b>Hannah Kim</b> · Alex Rivera</span>',
  },
  'INC-2839': {
    priority: 'P2',
    severityColor: 'var(--orange)',
    age: 'Opened 42 minutes ago',
    service: 'Payments API',
    assessment: 'Elevated p99 latency detected across EU-West payment gateway pods following a connection pool saturation spike.',
    owners: '<span class="mini-avatar blue">JN</span><span><b>Jordan Nair</b> · On-call SRE</span>',
  },
  'INC-2837': {
    priority: 'P3',
    severityColor: 'var(--yellow)',
    age: 'Opened 2 hours ago',
    service: 'Data infrastructure',
    assessment: 'Two incremental snapshot jobs failed checksum validation in the primary warehouse cluster; automated retry is monitoring.',
    owners: '<span class="mini-avatar green">TS</span><span><b>Tessa Sato</b> · Data Platform</span>',
  },
  'INC-2832': {
    priority: 'P3',
    severityColor: 'var(--yellow)',
    age: 'Opened 3 hours ago',
    service: 'Analytics workspace',
    assessment: 'Outbound transfer volume exceeded the 7-day baseline by 2.4x from an analytics export job awaiting owner confirmation.',
    owners: '<span class="mini-avatar pink">KL</span><span><b>Kai Lin</b> · SecOps Triage</span>',
  },
};

const openDrawer = (row) => {
  const fullTitle = row.querySelector('.incident-title').textContent;
  const id = row.querySelector('.incident-title b').textContent.trim();
  const title = fullTitle.split('—')[1]?.trim() || fullTitle;
  const pill = row.querySelector('.status-pill').textContent.split('·')[1]?.trim() || 'INVESTIGATING';
  const info = incidentDetails[id] || incidentDetails['INC-2841'];

  document.querySelector('#drawerId').textContent = id;
  document.querySelector('#drawerTitle').textContent = title;
  document.querySelector('#incidentDrawer .drawer-identity .status-pill').textContent = info.priority;
  document.querySelector('#incidentDrawer .drawer-severity').style.background = info.severityColor;
  document.querySelector('#incidentDrawer .drawer-status').innerHTML =
    `<span class="status-pill red">${pill}</span><span>${info.age}</span><span>·</span><span>${info.service}</span>`;
  document.querySelector('#drawerAssessment').textContent = info.assessment;
  document.querySelector('.drawer-owners').innerHTML = info.owners;

  drawer.classList.add('open');
  backdrop.classList.add('open');
};

const closeDrawer = () => {
  drawer.classList.remove('open');
  backdrop.classList.remove('open');
};

const commandPalette = document.querySelector('#commandPalette');
const commandBackdrop = document.querySelector('#commandBackdrop');
const commandInput = document.querySelector('#commandInput');

const openCommand = () => {
  commandPalette.classList.add('open');
  commandBackdrop.classList.add('open');
  setTimeout(() => commandInput.focus(), 50);
};

const closeCommand = () => {
  commandPalette.classList.remove('open');
  commandBackdrop.classList.remove('open');
  commandInput.value = '';
  document.querySelectorAll('.command-result').forEach((item) => {
    item.style.display = 'flex';
  });
};

document.querySelectorAll('.nav-item').forEach((item) => {
  item.addEventListener('click', () => {
    document.querySelectorAll('.nav-item').forEach((nav) => nav.classList.remove('active'));
    item.classList.add('active');
    const label = item.querySelector('.nav-text')?.textContent.trim() || item.textContent.trim();
    document.querySelector('.breadcrumb .current').textContent =
      label === 'Overview' ? 'Incident response' : label;
    showToast(`${label} view selected`);
  });
});

document.querySelectorAll('.incident-row').forEach((row) => {
  row.addEventListener('click', () => {
    document.querySelectorAll('.incident-row').forEach((incident) => incident.classList.remove('selected'));
    row.classList.add('selected');
    const id = row.querySelector('.incident-title b').textContent.trim();
    showToast(`${id} loaded into command view`);
    openDrawer(row);
  });
});

document.querySelectorAll('.tab').forEach((tab) => {
  tab.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach((button) => button.classList.remove('active'));
    tab.classList.add('active');
    const filter = tab.dataset.filter;
    document.querySelectorAll('.incident-row').forEach((row) => {
      const isMine = row.textContent.includes('AR');
      row.hidden = filter === 'mine' ? !isMine : filter !== 'all' && row.dataset.severity !== filter;
    });
    showToast(filter === 'all' ? 'Showing all active incidents' : `Filtered to ${tab.textContent.trim()}`);
  });
});

document.querySelector('#newIncident').addEventListener('click', () => showToast('Incident declaration flow opened'));
document.querySelector('.search').addEventListener('click', openCommand);
commandBackdrop.addEventListener('click', closeCommand);

document.addEventListener('keydown', (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault();
    openCommand();
  }
  if (event.key === 'Escape') {
    closeCommand();
    closeDrawer();
  }
});

commandInput.addEventListener('input', () => {
  const query = commandInput.value.toLowerCase();
  document.querySelectorAll('.command-result').forEach((item) => {
    item.style.display = item.textContent.toLowerCase().includes(query) ? 'flex' : 'none';
  });
});

commandInput.addEventListener('keydown', (event) => {
  if (event.key === 'Enter') {
    const first = [...document.querySelectorAll('.command-result')].find((item) => item.style.display !== 'none');
    if (first) first.click();
  }
});

document.querySelectorAll('[data-command]').forEach((item) => {
  item.addEventListener('click', () => {
    const target = document.querySelector(`[data-view="${item.dataset.command}"]`);
    if (target) {
      target.click();
    } else {
      showToast(`${item.textContent.trim()} opened`);
    }
    closeCommand();
  });
});

document.querySelector('#viewIncidents').addEventListener('click', () => {
  document.querySelector('[data-view="incidents"]').click();
});

document.querySelector('#viewAllActions')?.addEventListener('click', () => {
  showToast('Showing 23 open action items across 6 projects');
});

document.querySelector('#openMemorySources')?.addEventListener('click', () => {
  showToast('Loaded 14 supporting memories for INC-2841');
});

document.querySelector('#sendChat').addEventListener('click', () => {
  const input = document.querySelector('#chatInput');
  if (input.value.trim()) {
    showToast('Workmind is thinking…');
    input.value = '';
  }
});

document.querySelector('#chatInput').addEventListener('keydown', (event) => {
  if (event.key === 'Enter') document.querySelector('#sendChat').click();
});

document.querySelectorAll('.copilot-suggestions button').forEach((button) => {
  button.addEventListener('click', () => {
    const label = button.querySelector('span')?.textContent.trim() || button.textContent.trim();
    showToast(`${label} draft created`);
  });
});

document.querySelector('#closeDrawer').addEventListener('click', closeDrawer);
backdrop.addEventListener('click', closeDrawer);
document.querySelector('#resolveIncident').addEventListener('click', () => {
  closeDrawer();
  showToast('Resolution checklist created');
});
document.querySelector('#escalateIncident').addEventListener('click', () => {
  showToast('Incident escalated to security leadership');
});

document.querySelectorAll('.action-list button').forEach((button) => {
  button.addEventListener('click', () => {
    showToast(`${button.querySelector('b').textContent} task created`);
  });
});

const commandComposer = document.querySelector('#commandComposer');
const commandSend = document.querySelector('#commandSend');
const sendCommand = () => {
  if (commandComposer.value.trim()) {
    showToast('Workmind is analyzing the incident…');
    commandComposer.value = '';
  } else {
    showToast('Analyzing INC-2841 response plan…');
  }
};

commandSend.addEventListener('click', sendCommand);
commandComposer.addEventListener('keydown', (event) => {
  if (event.key === 'Enter') sendCommand();
});

const models = ['GPT-5.6-Codex', 'Claude-4.5-Sonnet', 'Gemini-4-Pro'];
let modelIdx = 0;
document.querySelector('#modelBtn')?.addEventListener('click', (event) => {
  modelIdx = (modelIdx + 1) % models.length;
  event.currentTarget.querySelector('span').textContent = models[modelIdx];
  showToast(`Model switched to ${models[modelIdx]}`);
});

document.querySelector('#agentBtn')?.addEventListener('click', () => {
  showToast('Codex incident agent active');
});

document.querySelector('#attachBtn')?.addEventListener('click', () => {
  showToast('Select log or memory artifact to attach');
});

document.querySelector('#workspaceSwitcher')?.addEventListener('click', () => {
  showToast('Workspace: Northstar Security');
});

document.querySelectorAll('.sidebar-utility').forEach((btn) => {
  btn.addEventListener('click', () => {
    showToast(`${btn.textContent.trim()} panel toggled`);
  });
});

document.querySelector('#settingsBtn')?.addEventListener('click', () => {
  showToast('Workspace settings opened');
});

document.querySelector('.notification')?.addEventListener('click', () => {
  showToast('1 critical alert requires attention');
});

document.querySelector('.help')?.addEventListener('click', () => {
  showToast('Press ⌘ K to open command palette');
});

document.querySelectorAll('.win-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    const mode = btn.dataset.layout;
    if (mode === 'reset') {
      document.body.classList.remove('hide-sidebar', 'hide-command', 'hide-copilot');
      document.querySelectorAll('.win-btn').forEach((b) => b.classList.remove('active'));
      showToast('Layout reset');
      return;
    }
    const cls = `hide-${mode}`;
    document.body.classList.toggle(cls);
    btn.classList.toggle('active');
  });
});

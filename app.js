const toast = document.querySelector('#toast');
const showToast = (message) => { toast.firstChild.textContent = message + ' '; toast.classList.add('show'); clearTimeout(window.toastTimer); window.toastTimer = setTimeout(() => toast.classList.remove('show'), 2800); };
const drawer = document.querySelector('#incidentDrawer');
const backdrop = document.querySelector('#drawerBackdrop');
const openDrawer = (row) => {
  const title = row.querySelector('.incident-title').textContent.split('—')[1].trim();
  document.querySelector('#drawerId').textContent = row.querySelector('.incident-title b').textContent;
  document.querySelector('#drawerTitle').textContent = title;
  const pill = row.querySelector('.status-pill').textContent.split('·')[1]?.trim() || 'INVESTIGATING';
  document.querySelector('#incidentDrawer .drawer-status .status-pill').textContent = pill;
  drawer.classList.add('open'); backdrop.classList.add('open');
};
const closeDrawer = () => { drawer.classList.remove('open'); backdrop.classList.remove('open'); };
const commandPalette = document.querySelector('#commandPalette');
const commandBackdrop = document.querySelector('#commandBackdrop');
const commandInput = document.querySelector('#commandInput');
const openCommand = () => { commandPalette.classList.add('open'); commandBackdrop.classList.add('open'); setTimeout(() => commandInput.focus(), 50); };
const closeCommand = () => { commandPalette.classList.remove('open'); commandBackdrop.classList.remove('open'); commandInput.value = ''; document.querySelectorAll('.command-result').forEach((item) => item.style.display = 'flex'); };

document.querySelectorAll('.nav-item').forEach((item) => item.addEventListener('click', () => {
  document.querySelectorAll('.nav-item').forEach((nav) => nav.classList.remove('active'));
  item.classList.add('active');
  showToast(`${item.textContent.trim()} view selected`);
}));

document.querySelectorAll('.incident-row').forEach((row) => row.addEventListener('click', () => {
  document.querySelectorAll('.incident-row').forEach((incident) => incident.classList.remove('selected'));
  row.classList.add('selected');
  const id = row.querySelector('.incident-title b').textContent;
  showToast(`${id} loaded into command view`);
  openDrawer(row);
}));

document.querySelectorAll('.tab').forEach((tab) => tab.addEventListener('click', () => {
  document.querySelectorAll('.tab').forEach((button) => button.classList.remove('active'));
  tab.classList.add('active');
  const filter = tab.dataset.filter;
  document.querySelectorAll('.incident-row').forEach((row) => {
    const isMine = row.textContent.includes('AR');
    row.hidden = filter === 'mine' ? !isMine : filter !== 'all' && row.dataset.severity !== filter;
  });
  showToast(filter === 'all' ? 'Showing all active incidents' : `Filtered to ${tab.textContent.trim()}`);
}));

document.querySelector('#newIncident').addEventListener('click', () => showToast('Incident declaration flow opened'));
document.querySelector('.search').addEventListener('click', openCommand);
commandBackdrop.addEventListener('click', closeCommand);
document.addEventListener('keydown', (event) => { if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') { event.preventDefault(); openCommand(); } if (event.key === 'Escape') { closeCommand(); closeDrawer(); } });
commandInput.addEventListener('input', () => { const query = commandInput.value.toLowerCase(); document.querySelectorAll('.command-result').forEach((item) => { item.style.display = item.textContent.toLowerCase().includes(query) ? 'flex' : 'none'; }); });
commandInput.addEventListener('keydown', (event) => { if (event.key === 'Enter') { const first = [...document.querySelectorAll('.command-result')].find((item) => item.style.display !== 'none'); if (first) first.click(); } });
document.querySelectorAll('[data-command]').forEach((item) => item.addEventListener('click', () => { const target = document.querySelector(`[data-view="${item.dataset.command}"]`); if (target) target.click(); closeCommand(); }));
document.querySelector('#viewIncidents').addEventListener('click', () => document.querySelector('[data-view="incidents"]').click());
document.querySelector('#sendChat').addEventListener('click', () => { const input = document.querySelector('#chatInput'); if (input.value.trim()) { showToast('Workmind is thinking…'); input.value = ''; } });
document.querySelector('#chatInput').addEventListener('keydown', (event) => { if (event.key === 'Enter') document.querySelector('#sendChat').click(); });
document.querySelectorAll('.copilot-suggestions button').forEach((button) => button.addEventListener('click', () => showToast(`${button.textContent.replace('→', '').trim()} draft created`)));
document.querySelector('#closeDrawer').addEventListener('click', closeDrawer);
backdrop.addEventListener('click', closeDrawer);
document.querySelector('#resolveIncident').addEventListener('click', () => { closeDrawer(); showToast('Resolution checklist created'); });
document.querySelector('#escalateIncident').addEventListener('click', () => showToast('Incident escalated to security leadership'));
document.querySelectorAll('.action-list button').forEach((button) => button.addEventListener('click', () => showToast(`${button.querySelector('b').textContent} task created`)));
const commandComposer = document.querySelector('#commandComposer');
const commandSend = document.querySelector('#commandSend');
const sendCommand = () => { if (commandComposer.value.trim()) { showToast('Workmind is analyzing the incident…'); commandComposer.value = ''; } };
commandSend.addEventListener('click', sendCommand);
commandComposer.addEventListener('keydown', (event) => { if (event.key === 'Enter') sendCommand(); });

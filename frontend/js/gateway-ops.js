'use strict';
// =============================================================================
// System Configuration · Secure Transfer Gateway · Operations view:
// connection status, manual sync, polling, inbox files and processed messages.
// Uses the shared helpers in cc-core.js.
// =============================================================================

const gw = { view: 'ops', pollRunning: false, enabled: true, loaded: false };

function gwCell(text, className = '') {
  const cell = document.createElement('td');
  if (className) cell.className = className;
  cell.textContent = text ?? '';
  return cell;
}

function gwEmpty(body, columns, text, className = 'muted') {
  const row = document.createElement('tr');
  const cell = gwCell(text, className);
  cell.colSpan = columns;
  row.append(cell);
  body.replaceChildren(row);
}

// ── View switch (Operations | Settings) ─────────────────────────────────────
function showGatewayView(view) {
  if ((view === 'settings' || view === 'relay') && !canConfigure()) view = 'ops';
  gw.view = view;
  document.querySelectorAll('[data-gw-view]').forEach(button => button.setAttribute('aria-selected', String(button.dataset.gwView === view)));
  document.querySelectorAll('[data-gw-pane]').forEach(pane => { pane.hidden = pane.dataset.gwPane !== view; });
}
document.querySelectorAll('[data-gw-view]').forEach(button => button.addEventListener('click', () => showGatewayView(button.dataset.gwView)));

// ── Status ──────────────────────────────────────────────────────────────────
function setGatewayStatus(state, title, detail = '') {
  const dot = $('ops-dot');
  dot.className = `connection-dot${state === 'ok' ? ' online' : state === 'bad' ? ' offline' : ''}`;
  $('ops-status').textContent = title;
  $('ops-detail').textContent = detail;
}

// Called by system-config.js after its live SFTP check.
window.gatewayHealth = sftp => {
  if (!sftp) return;
  if (gw.enabled === false) { setGatewayStatus('bad', 'Gateway switched off', 'Turn it on under Settings.'); return; }
  setGatewayStatus(sftp.connected ? 'ok' : 'bad', sftp.connected ? 'Connected' : 'Not connected', sftp.detail || sftp.value || '');
};

function setPollButton(running) {
  gw.pollRunning = Boolean(running);
  $('ops-poll').textContent = running ? 'Pause polling' : 'Resume polling';
  $('ops-poll').disabled = !gw.enabled;
  $('ops-sync').disabled = !gw.enabled;
}

function setStats(stats = {}) {
  $('ops-total').textContent = Number(stats.total || 0).toLocaleString();
  $('ops-clean').textContent = Number(stats.clean || 0).toLocaleString();
  $('ops-blocked').textContent = Number((stats.blocked || 0) + (stats.pending || 0)).toLocaleString();
}

async function loadGatewayStatus() {
  try {
    const data = await api('/api/sftp/config');
    const config = data.config || {};
    gw.enabled = config.enabled !== false;
    setPollButton(data.auto_poll_running);
    setStats(data.stats);
    if (!gw.enabled) setGatewayStatus('bad', 'Gateway switched off', canConfigure() ? 'Turn it on under Settings.' : '');
    else if (!canConfigure()) {
      setGatewayStatus('', `Gateway ${config.host || ''}`.trim(), `Polling ${data.auto_poll_running ? 'active' : 'paused'}`);
    }
  } catch (error) {
    setGatewayStatus('bad', 'Status unavailable', error.message);
  }
}

// ── Inbox and history ───────────────────────────────────────────────────────
async function loadInbox() {
  const body = $('ops-files');
  gwEmpty(body, 4, 'Scanning the inbox…');
  try {
    const data = await api('/api/sftp/files');
    $('ops-inbox').textContent = Number(data.count || 0).toLocaleString();
    if (!data.success) { gwEmpty(body, 4, data.message || 'The inbox could not be read.', 'text-danger'); return; }
    if (!data.files?.length) { gwEmpty(body, 4, 'The inbox is empty.'); return; }
    body.replaceChildren(...data.files.map(file => {
      const row = document.createElement('tr');
      row.append(
        gwCell(file.filename, 'fw-semibold text-break'),
        gwCell(file.size != null ? `${(file.size / 1024).toFixed(1)} KB` : '–'),
        gwCell(file.modified ? new Date(file.modified * 1000).toLocaleString() : '–', 'small muted'),
        gwCell(file.path, 'font-monospace small muted text-break'));
      return row;
    }));
  } catch (error) {
    gwEmpty(body, 4, `Could not read the inbox: ${error.message}`, 'text-danger');
  }
}

const RESULT_LABELS = { CLEAN: ['Released', 'ok'], BLOCKED: ['Rejected', 'bad'], ON_HOLD: ['On hold', 'warn'] };

async function loadHistory() {
  const body = $('ops-history');
  try {
    const data = await api('/api/sftp/history?limit=30');
    setStats(data.stats);
    const records = data.records || [];
    if (!records.length) { gwEmpty(body, 8, 'No messages processed yet.'); return; }
    body.replaceChildren(...records.map(item => {
      const row = document.createElement('tr');
      const [label, tone] = RESULT_LABELS[item.status] || [item.status || 'Error', 'bad'];
      const result = document.createElement('td');
      const pill = document.createElement('span');
      pill.className = `cc-result-pill ${tone}`;
      pill.textContent = label;
      result.append(pill);
      const hits = gwCell(item.detections_count || 0, item.detections_count ? 'text-danger fw-bold' : 'muted');
      row.append(
        gwCell(item.formatted_time, 'small muted text-nowrap'),
        gwCell(item.filename || 'unknown', 'fw-semibold text-break'),
        gwCell(item.message_type || 'MT', 'font-monospace small'),
        gwCell(item.message_io || '?', 'font-monospace small'),
        result,
        gwCell(item.fields_count || 0),
        hits,
        gwCell(item.dest_path, 'font-monospace small muted text-break'));
      return row;
    }));
  } catch (error) {
    gwEmpty(body, 8, `Could not load the history: ${error.message}`, 'text-danger');
  }
}

// ── Actions ─────────────────────────────────────────────────────────────────
$('ops-sync').addEventListener('click', event => withBusy(event.currentTarget, async () => {
  setMsg('ops', 'Checking the inbox and screening new messages…', 'busy');
  try {
    const result = await send('/api/sftp/sync', 'POST');
    setMsg('ops', result.message || (result.success ? 'Sync finished.' : 'Sync finished with a problem.'), result.success ? 'ok' : 'err');
    await Promise.all([loadHistory(), loadInbox()]);
  } catch (error) { setMsg('ops', error.message, 'err'); }
}));

$('ops-poll').addEventListener('click', event => withBusy(event.currentTarget, async () => {
  try {
    const result = await send('/api/sftp/poll/toggle', 'POST');
    setPollButton(result.auto_poll_running);
    setMsg('ops', result.auto_poll_running ? 'Automatic polling is running.' : 'Automatic polling is paused.', 'ok');
    if (typeof loadSftp === 'function' && canConfigure() && !dirtySections().includes('sftp')) loadSftp().catch(() => {});
  } catch (error) { setMsg('ops', error.message, 'err'); }
}));

$('ops-scan').addEventListener('click', event => withBusy(event.currentTarget, loadInbox));
$('ops-refresh').addEventListener('click', event => withBusy(event.currentTarget, loadHistory));

window.loadGatewayStatus = loadGatewayStatus;

function loadGatewayOps() {
  if (gw.loaded) return;
  gw.loaded = true;
  loadGatewayStatus();
  loadHistory();
  loadInbox();
}

// Load the first time the gateway tab is shown (or straight away if it is open).
function maybeLoadGateway() { if (!$('panel-sftp').hidden) loadGatewayOps(); }
new MutationObserver(maybeLoadGateway).observe($('panel-sftp'), { attributes: true, attributeFilter: ['hidden'] });
maybeLoadGateway();

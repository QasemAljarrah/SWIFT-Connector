const pageSize = 50;
let pageOffset = 0;
let totalRecords = 0;

async function api(path, options = {}, action = 'database') {
  const headers = new Headers(options.headers || {});
  headers.set('X-UI-Action', action);
  const response = await fetch(path, { credentials: 'same-origin', ...options, headers });
  let body = {};
  try { body = await response.json(); } catch (_) { /* no JSON body */ }
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
  return body;
}

async function csrfHeaders() {
  const csrf = await api('/api/auth/csrf');
  return { 'X-CSRF-Token': csrf.csrf_token };
}

const techView = () => document.documentElement.classList.contains('tech-view');

function showMessage(message, isError = true) {
  const box = document.getElementById('page-message');
  box.textContent = message;
  box.className = `alert ${isError ? 'alert-danger' : 'alert-info'}`;
}

function setConnection(connected, text) {
  document.getElementById('database-status').textContent = text;
  document.getElementById('database-dot').className = `connection-dot ${connected ? 'online' : 'offline'}`;
}

function addCell(row, value, className = '') {
  const cell = document.createElement('td');
  cell.textContent = value === null || value === undefined || value === '' ? '—' : String(value);
  if (className) cell.className = className;
  row.append(cell);
}

function renderMessageList(items) {
  const tbody = document.getElementById('message-list');
  tbody.replaceChildren();
  if (!items.length) {
    const row = document.createElement('tr');
    const cell = document.createElement('td');
    cell.colSpan = 4;
    cell.className = 'muted';
    cell.textContent = 'No SWIFT messages have been saved yet.';
    row.append(cell); tbody.append(row); return;
  }
  for (const item of items) {
    const row = document.createElement('tr');
    row.className = 'database-record-row';
    row.tabIndex = 0;
    row.setAttribute('role', 'button');
    addCell(row, `#${item.message_id}${item.message_reference ? ` · ${item.message_reference}` : ''}`);
    addCell(row, item.message_type);
    addCell(row, item.screening_status || item.message_status);
    addCell(row, item.field_count);
    row.addEventListener('click', () => loadRecord(item.message_id));
    row.addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') loadRecord(item.message_id); });
    tbody.append(row);
  }
}

async function loadList() {
  const response = await api(`/api/mt-messages?limit=${pageSize}&offset=${pageOffset}`);
  totalRecords = response.total;
  document.getElementById('record-count').textContent = `${totalRecords} total`;
  document.getElementById('page-label').textContent = totalRecords
    ? `${pageOffset + 1}-${Math.min(pageOffset + response.items.length, totalRecords)} of ${totalRecords}` : '0 records';
  document.getElementById('previous-page').disabled = pageOffset <= 0;
  document.getElementById('next-page').disabled = pageOffset + pageSize >= totalRecords;
  renderMessageList(response.items);
}

function jsonText(value) {
  if (value === undefined || value === null) return 'No data stored.';
  if (typeof value === 'string') {
    try { return JSON.stringify(JSON.parse(value), null, 2); } catch (_) { return value; }
  }
  return JSON.stringify(value, null, 2);
}

function panel(title, content) {
  const section = document.createElement('section');
  section.className = 'info-card mb-3';
  const heading = document.createElement('h3');
  heading.className = 'h6'; heading.textContent = title;
  section.append(heading, content);
  return section;
}

function codeBlock(value) {
  const pre = document.createElement('pre');
  pre.className = 'response-output mb-0';
  pre.textContent = value;
  return pre;
}

function renderFields(fields) {
  const wrapper = document.createElement('div');
  wrapper.className = 'table-responsive';
  const table = document.createElement('table');
  table.className = 'table table-sm table-striped align-middle';
  const head = document.createElement('thead');
  const headerRow = document.createElement('tr');
  for (const label of ['Order', 'Field', 'Option', 'Original value', 'Normalized value']) {
    const th = document.createElement('th'); th.textContent = label; headerRow.append(th);
  }
  head.append(headerRow); table.append(head);
  const body = document.createElement('tbody');
  for (const field of fields || []) {
    const row = document.createElement('tr');
    for (const value of [field.field_sequence, field.field_tag, field.field_option, field.field_value, field.normalized_value]) addCell(row, value);
    body.append(row);
  }
  table.append(body); wrapper.append(table);
  if (!fields?.length) wrapper.textContent = 'No parsed fields were stored.';
  return wrapper;
}

function renderDetections(detections) {
  const wrapper = document.createElement('div');
  if (!detections?.length) { wrapper.className = 'muted'; wrapper.textContent = 'No detections recorded for this execution.'; return wrapper; }
  const tableWrap = document.createElement('div'); tableWrap.className = 'table-responsive';
  const table = document.createElement('table'); table.className = 'table table-sm table-striped align-middle';
  const head = document.createElement('thead'); const tr = document.createElement('tr');
  for (const label of ['Field', 'Matched entity', 'Watchlist', 'Score', 'Evidence']) {
    const th = document.createElement('th'); th.textContent = label;
    if (label === 'Evidence') th.dataset.tech = '';
    tr.append(th);
  }
  head.append(tr); table.append(head);
  const body = document.createElement('tbody');
  for (const detection of detections) {
    const row = document.createElement('tr');
    for (const value of [detection.field_tag, detection.matched_entity, detection.watchlist_name || detection.watchlist_id, detection.match_score, jsonText(detection.matching_evidence)]) addCell(row, value);
    row.lastElementChild.dataset.tech = '';
    body.append(row);
  }
  table.append(body); tableWrap.append(table); wrapper.append(tableWrap); return wrapper;
}

function renderResults(results) {
  const wrapper = document.createElement('div');
  if (!results?.length) { wrapper.className = 'muted'; wrapper.textContent = 'No screening executions stored.'; return wrapper; }
  for (const result of results) {
    const details = document.createElement('details'); details.className = 'detection-card mb-2';
    const summary = document.createElement('summary');
    const title = document.createElement('strong');
    title.textContent = techView()
      ? `Result #${result.result_id} · ${result.screening_status || 'Unknown'} · ${result.screening_profile || 'API'}`
      : `Result #${result.result_id} · ${result.screening_status || 'Unknown'}`;
    const meta = document.createElement('span'); meta.className = 'detection-meta';
    meta.textContent = `${result.total_detections || 0} detection(s) · score ${result.maximum_score ?? '—'}`;
    summary.append(title, meta); details.append(summary);
    const content = document.createElement('div'); content.className = 'detection-detail';
    const request = result.screening_details?.request_body;
    const response = result.screening_details?.response;
    const requestBlock = document.createElement('details');
    requestBlock.dataset.tech = '';
    const requestSummary = document.createElement('summary'); requestSummary.textContent = 'Sent request body';
    requestBlock.append(requestSummary, codeBlock(jsonText(request)));
    const responseBlock = document.createElement('details'); responseBlock.className = 'mt-2';
    responseBlock.dataset.tech = '';
    const responseSummary = document.createElement('summary'); responseSummary.textContent = 'Received response and stored details';
    responseBlock.append(responseSummary, codeBlock(jsonText(response ?? result.screening_details)));
    content.append(requestBlock, responseBlock, renderDetections(result.detections));
    details.append(content); wrapper.append(details);
  }
  return wrapper;
}

function renderHistory(history) {
  const wrap = document.createElement('div'); wrap.className = 'table-responsive';
  const table = document.createElement('table'); table.className = 'table table-sm align-middle';
  const head = document.createElement('thead'); const header = document.createElement('tr');
  for (const label of ['Time', 'Event', 'Description', 'Status']) { const th = document.createElement('th'); th.textContent = label; header.append(th); }
  head.append(header); table.append(head);
  const body = document.createElement('tbody');
  for (const item of history || []) {
    const row = document.createElement('tr');
    for (const value of [item.event_at, item.event_type, item.description, `${item.old_status || '—'} → ${item.new_status || '—'}`]) addCell(row, value);
    body.append(row);
  }
  table.append(body); wrap.append(table);
  if (!history?.length) wrap.textContent = 'No processing history stored.';
  return wrap;
}

async function loadRecord(messageId) {
  const placeholder = document.getElementById('record-placeholder');
  const root = document.getElementById('record-detail');
  placeholder.classList.add('d-none'); root.classList.remove('d-none');
  root.replaceChildren();
  const loading = document.createElement('section'); loading.className = 'info-card'; loading.textContent = `Loading message #${messageId}...`; root.append(loading);
  try {
    const record = await api(`/api/mt-messages/${messageId}`);
    const message = record.message || {};
    root.replaceChildren();
    const heading = document.createElement('h2'); heading.className = 'h5 mb-3'; heading.textContent = `Message #${message.message_id} · ${message.message_type || 'SWIFT'}`;
    root.append(heading);
    const metadata = document.createElement('div'); metadata.className = 'small muted mb-3';
    metadata.textContent = `Reference: ${message.message_reference || '—'} · Direction: ${message.direction || '—'} · Current status: ${message.message_status || '—'}`;
    root.append(metadata);
    root.append(panel('Complete original SWIFT message', codeBlock(message.raw_message || 'No original message stored.')));
    root.append(panel(`Parsed message fields (${record.fields?.length || 0})`, renderFields(record.fields)));
    root.append(panel(`Screening executions (${record.screening_results?.length || 0})`, renderResults(record.screening_results)));
    root.append(panel(`Processing history (${record.history?.length || 0})`, renderHistory(record.history)));
  } catch (error) { showMessage(error.message); }
}

async function refreshPage() {
  const button = document.getElementById('refresh-button');
  button.disabled = true;
  try {
    const db = await api('/api/database/status');
    document.getElementById('database-connection').textContent = db.connection_string || 'Not configured';
    document.getElementById('database-location').textContent = `Host ${db.host}:${db.port} · Database ${db.database} · Schema ${db.schema} · User ${db.user}`;
    if (!db.connected) {
      setConnection(false, 'PostgreSQL disconnected');
      throw new Error(db.error || 'Could not connect to PostgreSQL. Check the database settings in config/app_config.json.');
    }
    setConnection(true, 'PostgreSQL connected');
    await loadList();
    document.getElementById('page-message').className = 'alert d-none';
  } catch (error) {
    setConnection(false, 'Database records unavailable');
    showMessage(techView() ? error.message : 'Message records are not available at the moment. Please try again later or contact your administrator.');
  } finally { button.disabled = false; }
}

document.getElementById('refresh-button').addEventListener('click', refreshPage);
document.getElementById('previous-page').addEventListener('click', async () => { pageOffset = Math.max(0, pageOffset - pageSize); await refreshPage(); });
document.getElementById('next-page').addEventListener('click', async () => { if (pageOffset + pageSize < totalRecords) { pageOffset += pageSize; await refreshPage(); } });
const logoutBtn = document.getElementById('logout');
if (logoutBtn) {
  logoutBtn.addEventListener('click', async () => {
    try { await api('/api/auth/logout', { method: 'POST', headers: await csrfHeaders() }, 'logout'); }
    finally { window.location.href = '/login?signed_out=1'; }
  });
}

refreshPage();

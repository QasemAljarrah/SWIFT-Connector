'use strict';
// =============================================================================
// System Configuration: API connectivity, database and Secure Transfer Gateway.
// Uses the shared helpers in cc-core.js. The overview lives in control-center.js.
// =============================================================================

const ROUTE_NAMES = { alternative: 'Name-matching engine', authenticated: 'Token-secured API' };
const overview = { route: 'alternative', authBase: '', data: null };

// =============================================================================
// 01 · Screening engine
// =============================================================================
// "http://host:5001/match" -> { base: "http://host:5001", path: "/match" }. A saved address wins.
function splitServerUrl(url, savedBase = '') {
  const value = String(url || '').trim();
  if (savedBase || !/^https?:\/\//i.test(value)) return { base: savedBase, path: value };
  try {
    const parsed = new URL(value);
    return { base: parsed.origin, path: `${parsed.pathname}${parsed.search}` || '/' };
  } catch (_) { return { base: '', path: value }; }
}

function engineFullUrl() {
  const base = $('engine-base').value.trim().replace(/\/+$/, '');
  const path = $('engine-url').value.trim();
  if (/^https?:\/\//i.test(path)) return path;
  return base ? `${base}/${path.replace(/^\/+/, '')}` : path;
}

function engineSnapshot() {
  let body = $('engine-body').value;
  try { body = JSON.stringify(JSON.parse(body)); } catch (_) { /* keep raw text */ }
  return JSON.stringify([$('engine-base').value.trim(), $('engine-url').value.trim(), $('engine-method').value, body]);
}

async function loadEngine() {
  const config = await api('/api/config');
  // Older settings kept one full URL; show it as server address + path.
  const parts = splitServerUrl(config.alternative_screening_url || '', config.alternative_base_url || '');
  $('engine-base').value = parts.base;
  $('engine-url').value = parts.path;
  $('engine-method').value = config.alternative_screening_method || 'POST';
  $('engine-body').value = JSON.stringify(config.alternative_screening_body_template || {}, null, 2);
  setRoute(config.screening_api_mode);
  markSaved('engine');
}

const SLOW_MS = 3000;
function formatMs(ms) { return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${ms} ms`; }

// Tests the live route: the matcher, or the token-secured API when that is switched on.
async function testEngine() {
  const tokenRoute = overview.route === 'authenticated';
  const routeName = ROUTE_NAMES[overview.route] || 'Live route';
  if (!tokenRoute) setChip('engine-chip', 'Testing…');
  setTile('engine', 'pending', 'Checking…', routeName);
  const started = performance.now();
  try {
    const result = await api('/api/aml/test-connection', { method: 'POST' });
    const ms = Math.round(performance.now() - started);
    const ok = Boolean(result.connected);
    const slow = ok && ms > SLOW_MS;
    if (!tokenRoute) setChip('engine-chip', ok ? `Connected · HTTP ${result.status_code}` : `HTTP ${result.status_code}`, ok ? 'ok' : 'warn');
    setTile('engine', ok && !slow ? 'ok' : 'warn', ok ? (slow ? `Slow · ${formatMs(ms)}` : `Online · ${formatMs(ms)}`) : `Responded HTTP ${result.status_code}`,
      slow ? 'Screening answers slowly: messages will take longer to release'
        : ok ? `${routeName} · ${tokenRoute ? 'token → screen → case result' : engineFullUrl()}`
          : `${routeName} answered with an error: check the URL and request body`);
    return ok;
  } catch (error) {
    if (!tokenRoute) setChip('engine-chip', 'Unreachable', 'bad');
    setTile('engine', 'bad', 'Unreachable', `${routeName} · ${error.message}`);
    return false;
  }
}

async function saveEngine() {
  setMsg('engine', 'Saving…', 'busy');
  try {
    let body;
    try { body = JSON.parse($('engine-body').value); } catch (error) { throw new Error(`Request body is not valid JSON: ${error.message}`); }
    if (!body || Array.isArray(body) || typeof body !== 'object') throw new Error('Request body must be a JSON object.');
    if (!JSON.stringify(body).includes('{name}') && !('name' in body)) throw new Error('The template needs a "name" field (use "{name}").');
    await send('/api/config', 'POST', {
      alternative_base_url: $('engine-base').value.trim(),
      alternative_screening_url: $('engine-url').value.trim(),
      alternative_screening_method: $('engine-method').value,
      alternative_screening_body_template: body,
    });
    markSaved('engine');
    setMsg('engine', 'Saved. Testing the new endpoint…', 'ok');
    const ok = await testEngine();
    setMsg('engine', ok ? 'Saved and connected.' : 'Saved, but the matcher did not answer successfully.', ok ? 'ok' : 'err');
  } catch (error) { setMsg('engine', error.message, 'err'); throw error; }
}

registerSection('engine', 'Name-matching engine', engineSnapshot, saveEngine);
$('engine-save').addEventListener('click', event => withBusy(event.currentTarget, () => saveEngine().catch(() => {})));
$('engine-test').addEventListener('click', event => withBusy(event.currentTarget, async () => {
  const dirty = dirtySections().includes('engine');
  setMsg('engine', dirty ? 'Testing the saved endpoint. Save first to test your edits.' : 'Testing…', 'busy');
  const ok = await testEngine();
  setMsg('engine', ok ? 'The matcher answered successfully.' : 'The matcher did not answer successfully.', ok ? 'ok' : 'err');
}));
$('engine-format').addEventListener('click', () => {
  try { $('engine-body').value = JSON.stringify(JSON.parse($('engine-body').value), null, 2); setMsg('engine', ''); }
  catch (error) { setMsg('engine', `Invalid JSON: ${error.message}`, 'err'); }
});

// =============================================================================
// 02 · Database: PostgreSQL (live data store), Oracle, Microsoft SQL Server
// =============================================================================
const DB_ENGINES = {
  postgresql: { label: 'PostgreSQL', port: 5432, schema: 'public', dbLabel: 'Database', schemaLabel: 'Schema', dbPlaceholder: 'swift_screening' },
  oracle: { label: 'Oracle Database', port: 1521, schema: '', dbLabel: 'Service name', schemaLabel: 'Schema (owner)', dbPlaceholder: 'ORCLPDB1' },
  mssql: { label: 'Microsoft SQL Server', port: 1433, schema: 'dbo', dbLabel: 'Database', schemaLabel: 'Schema', dbPlaceholder: 'SwiftScreening' },
};
const db = { engine: 'postgresql', live: 'postgresql', drafts: {}, saved: {}, drivers: {} };

function blankProfile(engine) {
  const spec = DB_ENGINES[engine];
  return { engine, host: '', port: spec.port, database: '', user: '', password: '', schema: spec.schema,
           has_password: false, options: engine === 'mssql' ? { driver: 'pymssql', encrypt: true, trust_server_certificate: false, odbc_driver: 'ODBC Driver 18 for SQL Server' }
             : engine === 'oracle' ? { driver: 'oracledb', connect_mode: 'service_name' } : { driver: 'psycopg', sslmode: 'prefer' } };
}

function readDbForm() {
  const engine = db.engine;
  const previous = db.drafts[engine] || blankProfile(engine);
  const options = { ...previous.options };
  if (engine === 'postgresql') options.sslmode = $('db-sslmode').value;
  if (engine === 'oracle') options.connect_mode = $('db-oracle-mode').value;
  if (engine === 'mssql') {
    options.driver = $('db-mssql-driver').value;
    options.odbc_driver = $('db-odbc-driver').value.trim();
    options.encrypt = $('db-encrypt').checked;
    options.trust_server_certificate = $('db-trust-cert').checked;
  }
  db.drafts[engine] = {
    ...previous, engine, host: $('db-host').value.trim(), port: Number($('db-port').value) || DB_ENGINES[engine].port,
    database: $('db-name').value.trim(), user: $('db-user').value.trim(), password: $('db-password').value,
    schema: $('db-schema').value.trim(), options,
  };
  return db.drafts[engine];
}

function writeDbForm(engine) {
  const spec = DB_ENGINES[engine];
  const profile = db.drafts[engine] || blankProfile(engine);
  db.drafts[engine] = profile;
  const options = profile.options || {};
  $('db-host').value = profile.host || '';
  $('db-port').value = profile.port || spec.port;
  $('db-name').value = profile.database || '';
  $('db-name').placeholder = spec.dbPlaceholder;
  $('db-user').value = profile.user || '';
  $('db-password').value = profile.password || '';
  $('db-password').placeholder = profile.has_password ? '•••••••• saved · leave blank to keep' : 'Enter password';
  $('db-schema').value = profile.schema || '';
  $('db-schema').placeholder = engine === 'oracle' ? 'Defaults to the user name' : spec.schema;
  $('db-sslmode').value = options.sslmode || 'prefer';
  $('db-oracle-mode').value = options.connect_mode || 'service_name';
  $('db-mssql-driver').value = options.driver === 'pyodbc' ? 'pyodbc' : 'pymssql';
  $('db-odbc-driver').value = options.odbc_driver || 'ODBC Driver 18 for SQL Server';
  $('db-encrypt').checked = options.encrypt !== false;
  $('db-trust-cert').checked = Boolean(options.trust_server_certificate);
}

function dbUrlPreview(profile) {
  if (!profile.host) return '–';
  const options = profile.options || {};
  const user = encodeURIComponent(profile.user || 'user');
  const secret = profile.password || profile.has_password ? ':***' : '';
  const hostPort = `${profile.host}:${profile.port}`;
  if (profile.engine === 'oracle') {
    return options.connect_mode === 'sid'
      ? `oracle+oracledb://${user}${secret}@${hostPort}/${profile.database}`
      : `oracle+oracledb://${user}${secret}@${hostPort}?service_name=${profile.database}`;
  }
  if (profile.engine === 'mssql') {
    if (options.driver === 'pyodbc') {
      const query = [`driver=${encodeURIComponent(options.odbc_driver || '').replace(/%20/g, '+')}`, `Encrypt=${options.encrypt ? 'yes' : 'no'}`];
      if (options.trust_server_certificate) query.push('TrustServerCertificate=yes');
      return `mssql+pyodbc://${user}${secret}@${hostPort}/${profile.database}?${query.join('&')}`;
    }
    return `mssql+pymssql://${user}${secret}@${hostPort}/${profile.database}`;
  }
  const ssl = options.sslmode && options.sslmode !== 'prefer' ? `?sslmode=${options.sslmode}` : '';
  return `postgresql+psycopg://${user}${secret}@${hostPort}/${profile.database}${ssl}`;
}

function updateDbView() {
  const engine = db.engine;
  const spec = DB_ENGINES[engine];
  document.querySelectorAll('input[name="db-engine"]').forEach(input => {
    input.checked = input.value === engine;
    input.closest('.cc-db-engine').classList.toggle('active', input.checked);
  });
  document.querySelectorAll('[data-db-flag]').forEach(flag => {
    const key = flag.dataset.dbFlag;
    const driver = db.drivers[key];
    if (key === db.live) { flag.textContent = 'Live'; flag.className = 'cc-db-flag live'; }
    else if (driver && !driver.installed) { flag.textContent = 'Driver missing'; flag.className = 'cc-db-flag warn'; }
    else if (db.saved[key]?.host) { flag.textContent = 'Profile saved'; flag.className = 'cc-db-flag'; }
    else { flag.textContent = ''; flag.className = 'cc-db-flag'; }
  });
  $('db-name-label').textContent = engine === 'oracle' && $('db-oracle-mode').value === 'sid' ? 'SID' : spec.dbLabel;
  $('db-schema-label').textContent = spec.schemaLabel;
  document.querySelectorAll('[data-db-opt]').forEach(node => {
    node.hidden = node.dataset.dbOpt !== engine || (node.hasAttribute('data-db-odbc') && $('db-mssql-driver').value !== 'pyodbc');
  });
  const note = $('db-engine-note');
  const driver = db.drivers[engine];
  const lines = [];
  if (engine !== db.live) {
    lines.push(`Saved as a profile. The app keeps using ${DB_ENGINES[db.live].label}.`);
  }
  if (driver && !driver.installed) lines.push(`Driver missing: pip install ${driver.package}`);
  note.hidden = !lines.length;
  note.textContent = lines.join(' ');
  $('db-save').textContent = engine === db.live ? 'Save & apply' : 'Save profile';
  $('db-url-preview').textContent = dbUrlPreview(readDbForm());
}

function databaseSnapshot() {
  readDbForm();
  return JSON.stringify(Object.keys(DB_ENGINES).map(key => {
    const { has_password, connection_string, ...rest } = db.drafts[key] || {};
    return rest;
  }));
}

function showDbFacts(info) {
  for (const key of ['host', 'port', 'database', 'user']) {
    const node = document.querySelector(`[data-db="${key}"]`);
    if (node && info[key] != null) node.textContent = info[key];
  }
  const engineNode = document.querySelector('[data-db="engine"]');
  if (engineNode) engineNode.textContent = DB_ENGINES[db.live]?.label || db.live;
  const tileEngine = $('tile-db-engine');
  if (tileEngine) tileEngine.textContent = DB_ENGINES[db.live]?.label || db.live;
}

async function loadDatabase({ keepEngine = false } = {}) {
  const config = await api('/api/database/config');
  db.live = config.active_engine || 'postgresql';
  db.drivers = Object.fromEntries((config.engines || []).map(item => {
    const chosen = (config.profiles?.[item.engine]?.options?.driver) || item.drivers?.[0]?.driver;
    return [item.engine, item.drivers?.find(driver => driver.driver === chosen) || item.drivers?.[0]];
  }));
  const profiles = config.profiles || {};
  if (!profiles.postgresql) {
    profiles.postgresql = { engine: 'postgresql', host: config.host, port: config.port, database: config.database, user: config.user,
                            schema: config.schema, has_password: config.has_password, options: { driver: 'psycopg', sslmode: 'prefer' } };
  }
  db.saved = {};
  for (const key of Object.keys(DB_ENGINES)) {
    const profile = profiles[key] ? { ...blankProfile(key), ...profiles[key], password: '' } : blankProfile(key);
    profile.options = { ...blankProfile(key).options, ...(profiles[key]?.options || {}) };
    db.saved[key] = profile;
    db.drafts[key] = structuredClone(profile);
  }
  if (!keepEngine) db.engine = db.live;
  writeDbForm(db.engine);
  updateDbView();
  showDbFacts(config);
  markSaved('database');
}

async function checkDatabaseStatus() {
  setChip('database-chip', 'Checking…');
  const started = performance.now();
  try {
    const status = await api('/api/database/status');
    const ms = Math.round(performance.now() - started);
    const label = DB_ENGINES[db.live]?.label || 'Database';
    if (status.connected) {
      const slow = ms > SLOW_MS;
      setChip('database-chip', `${label} · connected`, 'ok');
      setTile('database', slow ? 'warn' : 'ok', slow ? `Slow · ${formatMs(ms)}` : `Connected · ${formatMs(ms)}`,
        slow ? 'The database answers slowly: screens and reports will lag' : `${status.database} on ${status.host}:${status.port}`);
      showDbFacts(status);
    } else {
      setChip('database-chip', `${label} · disconnected`, 'bad');
      setTile('database', 'bad', 'Disconnected', status.error || 'Database unreachable');
    }
    return Boolean(status.connected);
  } catch (error) {
    setChip('database-chip', 'Unknown', 'warn');
    setTile('database', 'warn', 'Unknown', error.message);
    return false;
  }
}

function databasePayload() {
  const profile = readDbForm();
  const spec = DB_ENGINES[profile.engine];
  if (!profile.host) throw new Error('Enter the database host.');
  if (!profile.database) throw new Error(`Enter the ${spec.dbLabel.toLowerCase()}.`);
  if (!profile.user) throw new Error('Enter the database user.');
  const { has_password, connection_string, ...payload } = profile;
  if (!payload.password) delete payload.password;
  return payload;
}

async function saveDatabase() {
  setMsg('database', 'Saving…', 'busy');
  try {
    const payload = databasePayload();
    const result = await send('/api/database/config', 'POST', payload);
    await loadDatabase({ keepEngine: true });
    if (result.active === false) {
      setMsg('database', result.message || 'Profile saved.', 'ok');
      return;
    }
    const ok = await checkDatabaseStatus();
    setMsg('database', ok ? 'Saved and connected. All pages now use this database.' : 'Saved, but the database is not reachable.', ok ? 'ok' : 'err');
  } catch (error) { setMsg('database', error.message, 'err'); throw error; }
}

registerSection('database', 'Database', databaseSnapshot, saveDatabase);
document.querySelectorAll('input[name="db-engine"]').forEach(input => input.addEventListener('change', () => {
  readDbForm();
  db.engine = input.value;
  writeDbForm(db.engine);
  updateDbView();
  setMsg('database', '');
  refreshDirty();
}));
['db-host', 'db-port', 'db-name', 'db-user', 'db-password', 'db-schema', 'db-odbc-driver'].forEach(id => $(id).addEventListener('input', updateDbView));
['db-sslmode', 'db-oracle-mode', 'db-mssql-driver', 'db-encrypt', 'db-trust-cert'].forEach(id => $(id).addEventListener('change', updateDbView));
$('db-save').addEventListener('click', event => withBusy(event.currentTarget, () => saveDatabase().catch(() => {})));
$('db-test').addEventListener('click', event => withBusy(event.currentTarget, async () => {
  setMsg('database', `Opening a ${DB_ENGINES[db.engine].label} connection…`, 'busy');
  try {
    const result = await send('/api/database/test-connection', 'POST', databasePayload());
    const version = result.server_version ? ` ${result.server_version}` : '';
    setMsg('database', `${result.message || (result.connected ? 'Connected.' : 'Connection failed.')}${result.connected ? version : ''}`, result.connected ? 'ok' : 'err');
  } catch (error) { setMsg('database', error.message, 'err'); }
}));

// =============================================================================
// 04 · SFTP connector
// =============================================================================
// server: which SFTP server holds the folder when core banking and SWIFT use two servers.
// two: the folder exists only in the two-server layout. nested: saved inside swift_server.
const FOLDERS = [
  { key: 'input_dir', num: '1', name: 'Core to SWIFT', help: 'Inbound from core banking; polled.', tone: 'in', suffix: '1_CORE_TO_SWIFT', server: 'core' },
  { key: 'swift_to_core_dir', num: '2', name: 'SWIFT to Core', help: 'Inbound from SWIFT; polled.', tone: 'in', suffix: '2_SWIFT_TO_CORE', server: 'swift' },
  { key: 'clean_to_swift_dir', num: '3', name: 'Cleared to SWIFT', help: 'Clean outgoing (I) messages.', tone: 'clear', suffix: '3_CLEARED_TO_SWIFT', server: 'swift' },
  { key: 'clean_to_core_dir', num: '3', name: 'Cleared to Core', help: 'Clean incoming (O) messages.', tone: 'clear', suffix: '3_CLEARED_TO_CORE', server: 'core' },
  { key: '__hold', num: '4', name: 'On hold', help: 'Hits waiting for a Case Results decision. Always under the root.', tone: 'hold', suffix: '4_ON_HOLD', readonly: true, server: 'core' },
  { key: 'swift_hold', num: '4', name: 'On hold (SWIFT server)', help: 'Held incoming messages wait here for a decision.', tone: 'hold', suffix: '4_ON_HOLD', server: 'swift', two: true, nested: true },
  { key: 'blocked_dir', num: '5', name: 'Rejected', help: 'Blocked after review.', tone: 'bad', suffix: '5_REJECTED', server: 'core' },
  { key: 'error_dir', num: '6', name: 'Errors', help: 'Unreadable files and failures.', tone: 'bad', suffix: '6_ERRORS', server: 'core' },
  { key: 'archive_dir', num: '7', name: 'Archive', help: 'Copy of every original file.', tone: 'neutral', suffix: '7_ARCHIVE', server: 'core' },
  { key: 'transfer_copy_dir', num: '8', name: 'Transferred copies', help: 'Copy of every message delivered to the other server.', tone: 'neutral', suffix: '8_TRANSFERRED', server: 'core', two: true },
];
const SERVER_LABEL = { core: 'Core banking server', swift: 'SWIFT server' };
let swiftHasPassword = false;
let swiftHasKey = false;
const twoServers = () => $('sftp-topology-two').checked;
let sftpHasPassword = false;
let sftpHasKey = false;

function renderFolders() {
  const root = $('sftp-folders');
  root.replaceChildren();
  for (const folder of FOLDERS) {
    const card = document.createElement('div');
    card.className = 'cc-folder';
    card.dataset.tone = folder.tone;
    const num = document.createElement('span');
    num.className = 'cc-folder-num';
    num.textContent = folder.num;
    const label = document.createElement('label');
    label.htmlFor = `folder-${folder.key}`;
    label.textContent = folder.name;
    const input = document.createElement('input');
    input.id = `folder-${folder.key}`;
    input.className = 'form-control font-monospace';
    input.spellcheck = false;
    input.readOnly = Boolean(folder.readonly);
    const help = document.createElement('small');
    help.textContent = folder.help;
    const server = document.createElement('span');
    server.className = 'cc-folder-server';
    server.dataset.server = folder.server;
    server.textContent = SERVER_LABEL[folder.server];
    if (folder.two) card.dataset.two = '';
    card.append(num, label, server, input, help);
    root.append(card);
  }
}

function sftpRoot() { return ($('sftp-root').value.trim() || '/var/swift').replace(/\/+$/, ''); }
function updateHoldFolder() { $('folder-__hold').value = `${sftpRoot()}/4_ON_HOLD`; }

function sftpPayload() {
  const payload = {
    enabled: $('sftp-enabled').checked,
    host: $('sftp-host').value.trim(),
    port: Number($('sftp-port').value) || 22,
    auth_mode: $('sftp-auth').value,
    username: $('sftp-username').value.trim(),
    strict_host_key: $('sftp-strict').checked,
    timeout: Number($('sftp-timeout').value) || 30,
    swift_root_dir: sftpRoot(),
    file_pattern: $('sftp-pattern').value.trim() || '*.txt,*.fin,*.swift,*.mt,*.xml',
    delete_after_processing: $('sftp-delete').checked,
    auto_poll: $('sftp-autopoll').checked,
    poll_interval_seconds: Number($('sftp-interval').value) || 60,
    archive_retention_enabled: $('sftp-retention-on').checked,
    archive_retention_days: retentionDays(),
  };
  for (const folder of FOLDERS) if (!folder.readonly && !folder.nested) payload[folder.key] = $(`folder-${folder.key}`).value.trim();
  payload.swift_server = {
    enabled: twoServers(),
    host: $('swift-host').value.trim(),
    port: Number($('swift-port').value) || 22,
    timeout: Number($('swift-timeout').value) || 30,
    username: $('swift-username').value.trim(),
    auth_mode: $('swift-auth').value,
    strict_host_key: $('swift-strict').checked,
    hold_dir: $('folder-swift_hold').value.trim() || `${sftpRoot()}/4_ON_HOLD`,
  };
  if ($('swift-password').value) payload.swift_server.password = $('swift-password').value;
  if ($('swift-key').value.trim()) payload.swift_server.private_key = $('swift-key').value.trim();
  if ($('swift-passphrase').value) payload.swift_server.private_key_passphrase = $('swift-passphrase').value;
  if ($('sftp-password').value) payload.password = $('sftp-password').value;
  if ($('sftp-key').value.trim()) payload.private_key = $('sftp-key').value.trim();
  if ($('sftp-passphrase').value) payload.private_key_passphrase = $('sftp-passphrase').value;
  return payload;
}

function sftpSnapshot() { return JSON.stringify(sftpPayload()); }

function updateAuthMode() {
  const mode = $('sftp-auth').value;
  document.querySelectorAll('[data-auth]').forEach(node => { node.hidden = node.dataset.auth !== mode; });
  $('sftp-password').placeholder = sftpHasPassword ? '•••••••• saved · leave blank to keep' : 'Enter password';
  $('sftp-key').placeholder = sftpHasKey ? 'A key is saved · leave blank to keep' : '-----BEGIN OPENSSH PRIVATE KEY-----';
}

function updatePatternHint() {
  const patterns = $('sftp-pattern').value.toLowerCase().split(',').map(item => item.trim());
  const xml = patterns.some(item => item.endsWith('.xml') || item === '*');
  const mxOn = Boolean(overview.data?.rules?.mx_enabled?.length);
  const hint = $('sftp-pattern-hint');
  hint.innerHTML = '';
  if (mxOn && !xml) {
    hint.className = 'form-text text-warning-emphasis';
    hint.append('MX rules are on, but XML files are not picked up. ');
    const add = document.createElement('button');
    add.type = 'button';
    add.className = 'btn btn-link btn-sm p-0 align-baseline';
    add.textContent = 'Add *.xml';
    add.addEventListener('click', () => {
      $('sftp-pattern').value = `${$('sftp-pattern').value.replace(/,\s*$/, '')},*.xml`;
      updatePatternHint();
      refreshDirty();
    });
    hint.append(add);
  } else {
    hint.className = 'form-text';
    hint.textContent = 'Comma-separated, for example *.txt,*.xml';
  }
}

// ── Archive retention ──
function retentionDays() {
  const days = Math.round(Number($('sftp-retention-days').value));
  return Number.isFinite(days) ? Math.min(3650, Math.max(1, days)) : 90;
}

function updateRetention() {
  const on = $('sftp-retention-on').checked;
  $('sftp-retention-days').disabled = !on;
  $('sftp-retention-days').closest('.cc-retention').classList.toggle('off', !on);
  const days = retentionDays();
  const hint = $('sftp-retention-hint');
  hint.textContent = on ? `Deleted after ${days} day${days === 1 ? '' : 's'}.` : 'Kept until deleted manually.';
  if (on && !$('sftp-autopoll').checked) hint.textContent += ' Polling is off: use “Delete expired files now”.';
}

function describeCleanup(result, when) {
  if (!result) return 'No cleanup has run since the server started.';
  const stamp = when ? new Date(when * 1000).toLocaleString() : '';
  return `Last cleanup ${stamp}: ${result.message || ''}`.trim();
}

async function loadLastCleanup() {
  try {
    const data = await api('/api/sftp/archive/cleanup');
    $('sftp-retention-last').textContent = describeCleanup(data.result, data.last_run);
  } catch (_) { $('sftp-retention-last').textContent = ''; }
}

async function runRetention(dryRun) {
  if (sections.sftp && sections.sftp.snapshot() !== sections.sftp.saved) {
    setMsg('sftp-retention', 'Save the SFTP settings first, so the cleanup uses the days shown here.', 'err');
    return;
  }
  setMsg('sftp-retention', dryRun ? 'Counting…' : 'Deleting…', 'busy');
  try {
    if (!dryRun) {
      const preview = await send('/api/sftp/archive/cleanup?dry_run=true', 'POST');
      if (!preview.success) throw new Error(preview.message);
      if (!preview.expired_count) { setMsg('sftp-retention', `Nothing to delete. ${preview.message}`, 'ok'); return; }
      const sure = window.confirm(`Delete ${preview.expired_count} archived file(s) older than ${preview.retention_days} day(s) from ${preview.archive_dir}?\n\nThis cannot be undone.`);
      if (!sure) { setMsg('sftp-retention', 'Nothing was deleted.', ''); return; }
    }
    const result = await send(`/api/sftp/archive/cleanup?dry_run=${dryRun}`, 'POST');
    if (!result.success) throw new Error(result.message);
    setMsg('sftp-retention', result.message, result.failed_count ? 'err' : 'ok');
    if (!dryRun) loadLastCleanup();
  } catch (error) { setMsg('sftp-retention', error.message, 'err'); }
}

// ── Two-server layout (core banking and SWIFT on different SFTP servers) ──
function updateTopology() {
  const two = twoServers();
  $('sftp-swift-block').hidden = !two;
  $('sftp-route-steps').hidden = !two;
  $('sftp-core-title').textContent = two ? 'Core banking SFTP server' : 'SSH endpoint & authentication';
  document.querySelector('label[for="sftp-root"]').textContent = two ? 'Core banking server root folder' : 'SWIFT root folder';
  $('sftp-apply-root').textContent = two ? 'Fill Core server folders from root' : 'Fill all folders from root';
  $('sftp-test').textContent = two ? 'Test Core banking server' : 'Test SSH handshake';
  $('sftp-folders').classList.toggle('two-servers', two);
  document.querySelectorAll('#sftp-folders [data-two]').forEach(card => { card.hidden = !two; });
  const hold = FOLDERS.find(folder => folder.key === '__hold');
  document.querySelector('label[for="folder-__hold"]').textContent = two ? 'On hold (Core banking server)' : hold.name;
  if (!two) ['swift-host', 'swift-username'].forEach(id => setInvalid(id, false));
}

function updateSwiftAuth() {
  const mode = $('swift-auth').value;
  document.querySelectorAll('[data-swift-auth]').forEach(node => { node.hidden = node.dataset.swiftAuth !== mode; });
  $('swift-password').placeholder = swiftHasPassword ? '•••••••• saved · leave blank to keep' : 'Enter password';
  $('swift-key').placeholder = swiftHasKey ? 'A key is saved · leave blank to keep' : '-----BEGIN OPENSSH PRIVATE KEY-----';
}

// Inline validation: mark the field and show its message (linked with aria-describedby).
function setInvalid(id, invalid) {
  const input = $(id);
  input.classList.toggle('is-invalid', invalid);
  input.setAttribute('aria-invalid', String(invalid));
}

function validateSwiftServer() {
  if (!twoServers()) return true;
  let first = null;
  for (const id of ['swift-host', 'swift-username']) {
    const missing = !$(id).value.trim();
    setInvalid(id, missing);
    if (missing && !first) first = $(id);
  }
  first?.focus();
  return !first;
}

async function testSwiftServer() {
  if (!validateSwiftServer()) { setMsg('swift', 'Enter the host and username first.', 'err'); return; }
  setMsg('swift', 'Connecting to the SWIFT server…', 'busy');
  try {
    const result = await send('/api/sftp/test', 'POST', { ...sftpPayload(), server: 'swift' });
    const missing = Object.values(result.directories || {}).filter(dir => !dir.exists).map(dir => dir.path);
    const note = result.success && missing.length ? ` Missing folders: ${missing.join(', ')} (use “Verify & create folders” after saving).` : '';
    setMsg('swift', (result.message || (result.success ? 'Connected.' : 'Connection failed.')) + note, result.success ? (missing.length ? '' : 'ok') : 'err');
  } catch (error) { setMsg('swift', error.message, 'err'); }
}

async function loadSftp() {
  const data = await api('/api/sftp/config');
  const config = data.config || {};
  sftpHasPassword = Boolean(config.has_password);
  sftpHasKey = Boolean(config.has_private_key);
  $('sftp-enabled').checked = config.enabled !== false;
  $('sftp-host').value = config.host || '';
  $('sftp-port').value = config.port || 22;
  $('sftp-timeout').value = config.timeout || 30;
  $('sftp-username').value = config.username || '';
  $('sftp-auth').value = config.auth_mode || 'password';
  $('sftp-strict').checked = Boolean(config.strict_host_key);
  $('sftp-root').value = config.swift_root_dir || '/var/swift';
  for (const folder of FOLDERS) if (!folder.readonly && !folder.nested) $(`folder-${folder.key}`).value = config[folder.key] || `${sftpRoot()}/${folder.suffix}`;
  updateHoldFolder();
  const swift = config.swift_server || {};
  swiftHasPassword = Boolean(swift.has_password);
  swiftHasKey = Boolean(swift.has_private_key);
  $(swift.enabled ? 'sftp-topology-two' : 'sftp-topology-one').checked = true;
  $('swift-host').value = swift.host || '';
  $('swift-port').value = swift.port || 22;
  $('swift-timeout').value = swift.timeout || 30;
  $('swift-username').value = swift.username || '';
  $('swift-auth').value = swift.auth_mode || 'password';
  $('swift-strict').checked = Boolean(swift.strict_host_key);
  $('folder-swift_hold').value = swift.hold_dir || `${sftpRoot()}/4_ON_HOLD`;
  $('swift-password').value = '';
  $('swift-key').value = '';
  $('swift-passphrase').value = '';
  updateSwiftAuth();
  updateTopology();
  $('sftp-pattern').value = config.file_pattern || '*.txt,*.fin,*.swift,*.mt,*.xml';
  $('sftp-interval').value = config.poll_interval_seconds || 60;
  $('sftp-autopoll').checked = Boolean(config.auto_poll);
  $('sftp-delete').checked = config.delete_after_processing !== false;
  $('sftp-retention-on').checked = Boolean(config.archive_retention_enabled);
  $('sftp-retention-days').value = config.archive_retention_days || 90;
  updateRetention();
  loadLastCleanup();
  $('sftp-password').value = '';
  $('sftp-key').value = '';
  $('sftp-passphrase').value = '';
  updateAuthMode();
  updatePatternHint();
  markSaved('sftp');
}

async function saveSftp() {
  setMsg('sftp', 'Saving…', 'busy');
  try {
    const payload = sftpPayload();
    if (!payload.host) throw new Error('Enter the SFTP host.');
    if (!payload.input_dir || !payload.blocked_dir) throw new Error('The Core to SWIFT and Rejected folders are required.');
    if (!validateSwiftServer()) throw new Error('Complete the SWIFT server settings, or choose “One SFTP server”.');
    const saved = await send('/api/sftp/config', 'POST', payload);
    await loadSftp();
    setMsg('sftp', `Saved. Automatic polling is ${saved.auto_poll_running ? 'running' : 'stopped'}.`, 'ok');
    if (!dirtySections().includes('sftp')) checkGateway();
    window.loadGatewayStatus?.();
  } catch (error) { setMsg('sftp', error.message, 'err'); throw error; }
}

registerSection('sftp', 'Secure Transfer Gateway', sftpSnapshot, saveSftp);
renderFolders();
$('sftp-auth').addEventListener('change', updateAuthMode);
document.querySelectorAll('input[name="sftp-topology"]').forEach(radio => radio.addEventListener('change', () => { updateTopology(); refreshDirty(); }));
$('swift-auth').addEventListener('change', updateSwiftAuth);
['swift-host', 'swift-username'].forEach(id => $(id).addEventListener('input', () => { if ($(id).value.trim()) setInvalid(id, false); }));
$('swift-test').addEventListener('click', event => withBusy(event.currentTarget, testSwiftServer));
$('sftp-pattern').addEventListener('input', updatePatternHint);
$('sftp-root').addEventListener('input', updateHoldFolder);
$('sftp-apply-root').addEventListener('click', () => {
  const root = sftpRoot();
  // Two servers: the root belongs to the Core banking server; SWIFT server folders are left as they are.
  for (const folder of FOLDERS) {
    if (folder.readonly || (twoServers() && folder.server === 'swift')) continue;
    $(`folder-${folder.key}`).value = `${root}/${folder.suffix}`;
  }
  updateHoldFolder();
  refreshDirty();
});
$('sftp-save').addEventListener('click', event => withBusy(event.currentTarget, () => saveSftp().catch(() => {})));
$('sftp-retention-on').addEventListener('change', updateRetention);
$('sftp-retention-days').addEventListener('input', updateRetention);
$('sftp-autopoll').addEventListener('change', updateRetention);
$('sftp-retention-preview').addEventListener('click', event => withBusy(event.currentTarget, () => runRetention(true)));
$('sftp-retention-run').addEventListener('click', event => withBusy(event.currentTarget, () => runRetention(false)));
$('sftp-test').addEventListener('click', event => withBusy(event.currentTarget, async () => {
  setMsg('sftp', 'Connecting…', 'busy');
  try {
    const result = await send('/api/sftp/test', 'POST', sftpPayload());
    const ok = Boolean(result.success ?? result.connected);
    setMsg('sftp', result.message || (ok ? 'Connected.' : 'Connection failed.'), ok ? 'ok' : 'err');
    if (!dirtySections().includes('sftp')) checkGateway();
    window.loadGatewayStatus?.();
  } catch (error) { setMsg('sftp', error.message, 'err'); }
}));
$('sftp-folders-create').addEventListener('click', event => withBusy(event.currentTarget, async () => {
  if (dirtySections().includes('sftp')) { setMsg('sftp', 'Save the SFTP settings first, then create the folders.', 'err'); return; }
  setMsg('sftp', 'Checking folders on the server…', 'busy');
  try {
    const result = await send('/api/sftp/directories/create', 'POST');
    setMsg('sftp', result.message || (result.success ? 'All folders exist.' : 'Some folders could not be created.'), result.success ? 'ok' : 'err');
  } catch (error) { setMsg('sftp', error.message, 'err'); }
}));

// =============================================================================
// Live route and tab state
// =============================================================================
function setRoute(mode) {
  overview.route = mode === 'authenticated' ? 'authenticated' : 'alternative';
  document.querySelectorAll('[data-route-badge]').forEach(badge => {
    const live = badge.dataset.routeBadge === overview.route;
    badge.textContent = live ? 'Live route' : 'Standby';
    badge.classList.toggle('live', live);
    badge.closest('.cc-route-card')?.classList.toggle('live', live);
  });
  const note = $('engine-auth-note');
  if (note) note.hidden = overview.route !== 'authenticated';
}

// Real SFTP check; colours the gateway tab.
async function checkGateway() {
  try {
    const health = await api('/api/system/health');
    const g = health.sftp || {};
    setTile('sftp', g.state || 'warn', g.value || 'Unknown', g.detail || '');
    window.gatewayHealth?.(g);
    return g.state === 'ok';
  } catch (error) {
    setTile('sftp', 'warn', 'Unknown', error.message);
    return false;
  }
}

async function loadSystemFlags() {
  try {
    overview.data = await api('/api/system/overview');
    if (overview.data.screening?.mode) setRoute(overview.data.screening.mode);
    updatePatternHint();
  } catch (_) { /* hints only */ }
}

// =============================================================================
// API Connectivity: switch between the two connection profiles
// =============================================================================
function showApiView(view) {
  if (view === 'authapi' && !$('panel-authapi')) view = 'engine';
  document.querySelectorAll('.cc-route-card[data-api-view]').forEach(card => {
    const active = card.dataset.apiView === view;
    card.setAttribute('aria-selected', String(active));
    card.tabIndex = active ? 0 : -1;
  });
  document.querySelectorAll('[data-api-pane]').forEach(pane => { pane.hidden = pane.dataset.apiPane !== view; });
}
document.querySelectorAll('.cc-route-card[data-api-view]').forEach(card => card.addEventListener('click', () => {
  if (!card.disabled) showApiView(card.dataset.apiView);
}));

// =============================================================================
// Tabs and initial load
// =============================================================================
initTabs({
  store: 'swift_sys_tab',
  aliases: { engine: 'api', authapi: 'api', 'sftp-settings': 'sftp', 'oracle-export': 'oracle' },
  onHash: hash => { if (hash === '#engine' || hash === '#authapi') showApiView(hash.slice(1)); },
});

// Users who may run SFTP operations but not change settings see only the
// gateway's Operations view.
function canConfigure() {
  const me = window.SwiftAccount;
  return !me || me.is_admin || (me.permissions || []).includes('settings.manage');
}

function accountReady() {
  if (window.SwiftAccount) return Promise.resolve(window.SwiftAccount);
  return new Promise(resolve => {
    const timer = setTimeout(() => resolve(null), 4000);
    document.addEventListener('swift:account', event => { clearTimeout(timer); resolve(event.detail); }, { once: true });
  });
}

function operationsOnly() {
  for (const name of ['api', 'database', 'oracle', 'oracleinstall']) {
    document.querySelector(`.cc-tab[data-tab="${name}"]`)?.remove();
    $(`panel-${name}`)?.remove();
  }
  ccTabs.tabs = ccTabs.tabs.filter(tab => tab.isConnected);
  ccTabs.names = ccTabs.tabs.map(tab => tab.dataset.tab);
  document.querySelector('[data-gw-view="settings"]')?.remove();
  $('gw-settings')?.remove();
  document.querySelector('.cc-hero h1').textContent = 'Secure Transfer Gateway';
  showTab('sftp');
}

// Oracle Export tab (formerly its own page): its script only runs for users
// who may change settings, so operations-only users never call its API.
function loadOracleExport() {
  if (!$('panel-oracle') || document.querySelector('script[data-oracle-export]')) return;
  const script = document.createElement('script');
  script.src = '/static/js/oracle-export.js?v=bankbi-11';
  script.dataset.oracleExport = '';
  document.body.append(script);
}

(async function init() {
  const me = await accountReady();
  if (me && !canConfigure()) { operationsOnly(); window.loadGatewayStatus?.(); return; }
  loadOracleExport();
  if (location.hash === '#sftp-settings') showGatewayView('settings');
  const loaders = [['engine', loadEngine], ['database', loadDatabase], ['sftp', loadSftp]];
  await Promise.all(loaders.map(([name, load]) => load().catch(error => setMsg(name, `Could not load: ${error.message}`, 'err'))));
  refreshDirty();
  loadSystemFlags();
  testEngine();
  checkDatabaseStatus();
  checkGateway();
})();

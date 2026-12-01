'use strict';
// =============================================================================
// System Configuration · Secure Transfer Gateway · Source → Destination view.
// A separate relay configuration (/api/sftp-relay/*): pulls files from one SFTP
// server and puts them on another. It never touches the gateway settings.
// Uses the shared helpers in cc-core.js.
// =============================================================================

const relay = { loaded: false, config: null };
const RELAY_MASK = '••••••••';

/** One server form (host, login, folder) rendered into the source / destination fieldset. */
function relayEndpointForm(side) {
  const box = $(`relay-${side}`);
  const id = name => `relay-${side}-${name}`;
  const wrap = document.createElement('div');
  wrap.className = 'row g-2';
  wrap.innerHTML = `
    <div class="col-8"><label class="form-label" for="${id('host')}">Host</label><input id="${id('host')}" class="form-control" type="text" placeholder="sftp.example.local" autocomplete="off"></div>
    <div class="col-4"><label class="form-label" for="${id('port')}">Port</label><input id="${id('port')}" class="form-control" type="number" min="1" max="65535"></div>
    <div class="col-6"><label class="form-label" for="${id('username')}">Username</label><input id="${id('username')}" class="form-control" type="text" autocomplete="off"></div>
    <div class="col-6"><label class="form-label" for="${id('auth')}">Sign in with</label>
      <select id="${id('auth')}" class="form-select"><option value="password">Password</option><option value="key">SSH private key</option></select></div>
    <div class="col-12" data-relay-auth="password"><label class="form-label" for="${id('password')}">Password</label>
      <input id="${id('password')}" class="form-control" type="password" autocomplete="new-password"></div>
    <div class="col-12" data-relay-auth="key" hidden><label class="form-label" for="${id('key')}">Private key (PEM / OpenSSH)</label>
      <textarea id="${id('key')}" class="form-control code-input" rows="3" spellcheck="false"></textarea></div>
    <div class="col-12" data-relay-auth="key" hidden><label class="form-label" for="${id('passphrase')}">Key passphrase</label>
      <input id="${id('passphrase')}" class="form-control" type="password" autocomplete="new-password" placeholder="Optional"></div>
    <div class="col-8"><label class="form-label" for="${id('folder')}">Folder</label><input id="${id('folder')}" class="form-control font-monospace" type="text" spellcheck="false" placeholder="${side === 'source' ? '/outbox' : '/inbox'}"></div>
    <div class="col-4"><label class="form-label" for="${id('timeout')}">Timeout (s)</label><input id="${id('timeout')}" class="form-control" type="number" min="1" max="300"></div>
    <div class="col-12"><label class="cc-inline-check"><input class="form-check-input" type="checkbox" id="${id('strict')}"> Check the host key (known_hosts)</label></div>
    <div class="col-12 cc-relay-test">
      <button type="button" class="btn btn-sm btn-outline-secondary" id="${id('test')}">Test connection</button>
      <span class="cc-msg" id="${id('msg')}" role="status"></span>
    </div>`;
  box.append(wrap);
  $(id('auth')).addEventListener('change', () => relayShowAuth(side));
  $(id('test')).addEventListener('click', event => withBusy(event.currentTarget, () => testRelaySide(side)));
}

function relayShowAuth(side) {
  const mode = $(`relay-${side}-auth`).value;
  $(`relay-${side}`).querySelectorAll('[data-relay-auth]').forEach(node => { node.hidden = node.dataset.relayAuth !== mode; });
}

function fillRelaySide(side, endpoint) {
  const id = name => `relay-${side}-${name}`;
  $(id('host')).value = endpoint.host || '';
  $(id('port')).value = endpoint.port || 22;
  $(id('username')).value = endpoint.username || '';
  $(id('auth')).value = endpoint.auth_mode || 'password';
  $(id('folder')).value = endpoint.folder || '/';
  $(id('timeout')).value = endpoint.timeout || 30;
  $(id('strict')).checked = Boolean(endpoint.strict_host_key);
  for (const [field, flag] of [['password', 'has_password'], ['key', 'has_private_key']]) {
    $(id(field)).value = '';
    $(id(field)).placeholder = endpoint[flag] ? 'Saved · leave blank to keep it' : '';
  }
  $(id('passphrase')).value = '';
  relayShowAuth(side);
}

function readRelaySide(side) {
  const id = name => `relay-${side}-${name}`;
  const endpoint = {
    host: $(id('host')).value.trim(),
    port: Number($(id('port')).value) || 22,
    username: $(id('username')).value.trim(),
    auth_mode: $(id('auth')).value,
    folder: $(id('folder')).value.trim() || '/',
    timeout: Number($(id('timeout')).value) || 30,
    strict_host_key: $(id('strict')).checked,
    // Blank means "keep the saved value"; the server keeps it.
    password: $(id('password')).value || RELAY_MASK,
    private_key: $(id('key')).value.trim() || RELAY_MASK,
    private_key_passphrase: $(id('passphrase')).value || RELAY_MASK,
  };
  if (side === 'source') endpoint.done_folder = $('relay-done').value.trim();
  return endpoint;
}

function readRelay() {
  return {
    enabled: $('relay-enabled').checked,
    source: readRelaySide('source'),
    destination: readRelaySide('destination'),
    file_pattern: $('relay-pattern').value.trim(),
    after_transfer: $('relay-after').value,
    overwrite: $('relay-overwrite').checked,
    auto_transfer: $('relay-auto').checked,
    interval_seconds: Number($('relay-interval').value) || 60,
  };
}

function fillRelay(data) {
  const config = data.config;
  relay.config = config;
  $('relay-enabled').checked = Boolean(config.enabled);
  fillRelaySide('source', config.source);
  fillRelaySide('destination', config.destination);
  $('relay-pattern').value = config.file_pattern || '';
  $('relay-after').value = config.after_transfer || 'delete';
  $('relay-done').value = config.source.done_folder || '';
  $('relay-overwrite').checked = Boolean(config.overwrite);
  $('relay-auto').checked = Boolean(config.auto_transfer);
  $('relay-interval').value = config.interval_seconds || 60;
  $('relay-done-wrap').hidden = $('relay-after').value !== 'move';
  showRelayState(data);
}

function showRelayState(data) {
  const config = data.config;
  const last = data.last_result;
  const parts = [];
  if (!config.enabled) parts.push('Relay is off');
  else parts.push(data.running ? `Transferring automatically every ${config.interval_seconds} s` : 'Manual transfers only');
  if (last) parts.push(`last run ${new Date(last.finished_at * 1000).toLocaleTimeString()}: ${last.message}`);
  $('relay-state').textContent = parts.join(' · ');
}

const RELAY_TONES = { MOVED: 'ok', COPIED: 'ok', SKIPPED: 'warn', FAILED: 'bad' };
const RELAY_LABELS = { MOVED: 'Transferred', COPIED: 'Copied', SKIPPED: 'Skipped', FAILED: 'Failed' };

function relaySize(bytes) {
  if (!bytes) return '0 B';
  return bytes < 1024 ? `${bytes} B` : bytes < 1048576 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1048576).toFixed(1)} MB`;
}

async function loadRelayHistory() {
  const body = $('relay-history');
  try {
    const { items } = await api('/api/sftp-relay/history?limit=50');
    if (!items.length) { gwEmpty(body, 6, 'No transfers yet.'); return; }
    body.replaceChildren(...items.map(item => {
      const row = document.createElement('tr');
      const result = gwCell('');
      const chip = document.createElement('span');
      chip.className = `cc-chip ${RELAY_TONES[item.status] || ''}`;
      chip.textContent = RELAY_LABELS[item.status] || item.status;
      if (item.detail) chip.title = item.detail;
      result.append(chip);
      row.append(gwCell(new Date(item.time * 1000).toLocaleString()), gwCell(item.filename, 'font-monospace'),
        gwCell(relaySize(item.size)), result, gwCell(item.source, 'small muted text-break'), gwCell(item.destination, 'small muted text-break'));
      return row;
    }));
  } catch (error) { gwEmpty(body, 6, `Could not load the transfers: ${error.message}`, 'text-danger'); }
}

async function testRelaySide(side) {
  const msg = $(`relay-${side}-msg`);
  msg.className = 'cc-msg busy';
  msg.textContent = 'Connecting…';
  try {
    const result = await send('/api/sftp-relay/test', 'POST', { side, endpoint: readRelaySide(side) });
    msg.className = `cc-msg ${result.success && !(result.missing || []).length ? 'ok' : result.success ? '' : 'err'}`;
    msg.textContent = result.message;
  } catch (error) { msg.className = 'cc-msg err'; msg.textContent = error.message; }
}

async function saveRelay() {
  setMsg('relay', 'Saving…', 'busy');
  try {
    const data = await send('/api/sftp-relay/config', 'POST', readRelay());
    fillRelay(data);
    setMsg('relay', 'Saved.', 'ok');
  } catch (error) { setMsg('relay', error.message, 'err'); }
}

async function runRelay() {
  setMsg('relay', 'Transferring…', 'busy');
  try {
    const result = await send('/api/sftp-relay/run', 'POST');
    setMsg('relay', result.message, result.success ? 'ok' : 'err');
    loadRelayHistory();
    showRelayState(await api('/api/sftp-relay/config'));
  } catch (error) { setMsg('relay', error.message, 'err'); }
}

window.loadRelay = async function loadRelay() {
  if (!$('gw-relay') || relay.loaded) return;
  relay.loaded = true;
  relayEndpointForm('source');
  relayEndpointForm('destination');
  $('relay-after').addEventListener('change', () => { $('relay-done-wrap').hidden = $('relay-after').value !== 'move'; });
  $('relay-save').addEventListener('click', event => withBusy(event.currentTarget, saveRelay));
  $('relay-run').addEventListener('click', event => withBusy(event.currentTarget, runRelay));
  $('relay-refresh').addEventListener('click', loadRelayHistory);
  try { fillRelay(await api('/api/sftp-relay/config')); }
  catch (error) { setMsg('relay', `Could not load: ${error.message}`, 'err'); }
  loadRelayHistory();
};

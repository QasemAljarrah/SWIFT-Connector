'use strict';
// =============================================================================
// Configuration pages (Control Center and SWIFT Configuration): shared helpers.
// Requests, status chips/tiles, unsaved-change tracking, save bar and tabs.
// =============================================================================

const $ = id => document.getElementById(id);

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set('X-UI-Action', 'configuration');
  const response = await fetch(path, { credentials: 'same-origin', ...options, headers });
  let data = {};
  try { data = await response.json(); } catch (_) { /* empty body */ }
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map(item => item.msg).join('; ') : (data.detail || data.message);
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return data;
}

let csrfToken = null;
async function csrf() {
  if (!csrfToken) csrfToken = (await api('/api/auth/csrf')).csrf_token;
  return csrfToken;
}

async function send(path, method, body) {
  const headers = { 'X-CSRF-Token': await csrf() };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  try {
    return await api(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch (error) {
    if (/CSRF/i.test(error.message)) {          // token expired: refresh once
      csrfToken = null;
      headers['X-CSRF-Token'] = await csrf();
      return api(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    }
    throw error;
  }
}

function setMsg(section, text, kind = '') {
  const node = $(`${section}-msg`);
  if (!node) return;
  node.textContent = text;
  node.className = `cc-msg ${kind}`;
}

function setChip(id, text, kind = '') {
  const chip = $(id);
  if (!chip) return;
  chip.textContent = text;
  chip.className = `cc-chip ${kind}`;
}

// Overview tile -> the tab that configures it.
const TILE_TAB = { engine: 'api', database: 'database', sftp: 'sftp', rules: 'rules', duplicates: 'duplicates' };

function setTile(name, state, value, detail = '') {
  const tile = document.querySelector(`[data-tile="${name}"]`);
  if (tile) {
    tile.dataset.state = state;
    tile.querySelector('[data-tile-value]').textContent = value;
    tile.querySelector('[data-tile-detail]').textContent = detail || ' ';
    tile.querySelector('[data-tile-detail]').title = detail || '';
  }
  const tab = document.querySelector(`.cc-tab[data-tab="${TILE_TAB[name] || name}"]`);
  if (tab) {
    tab.dataset.state = state;
    tab.querySelector('.cc-tab-state')?.setAttribute('title', `${value}${detail ? ` · ${detail}` : ''}`);
  }
  if (typeof window.ccOnTileChange === 'function') window.ccOnTileChange();
}

async function withBusy(button, task) {
  const original = button.innerHTML;
  button.disabled = true;
  try { return await task(); }
  finally { button.disabled = false; button.innerHTML = original; }
}

// ── Unsaved-change tracking ─────────────────────────────────────────────────
const sections = {};   // name -> { label, snapshot(), saved, save() }

function registerSection(name, label, snapshot, save) {
  sections[name] = { label, snapshot, save, saved: null };
}

function markSaved(name) {
  const section = sections[name];
  if (section) section.saved = section.snapshot();
  refreshDirty();
}

function dirtySections() {
  return Object.entries(sections)
    .filter(([, section]) => section.saved !== null && section.snapshot() !== section.saved)
    .map(([name]) => name);
}

function refreshDirty() {
  const dirty = dirtySections();
  const tabSections = tab => (tab.dataset.sections || tab.dataset.tab).split(' ');
  document.querySelectorAll('.cc-tab[data-tab]').forEach(tab => tab.classList.toggle('dirty', tabSections(tab).some(name => dirty.includes(name))));
  document.querySelectorAll('.cc-route-card[data-api-view]').forEach(card => card.classList.toggle('dirty', dirty.includes(card.dataset.apiView)));
  if (!$('cc-savebar')) return;  // pages without settings (Control Center overview)
  $('cc-savebar').hidden = dirty.length === 0;
  $('savebar-count').textContent = dirty.length;
  $('savebar-names').textContent = dirty.map(name => sections[name].label).join(', ');
}

document.addEventListener('input', event => { if (event.target.closest('.cc-section')) refreshDirty(); });
document.addEventListener('change', event => { if (event.target.closest('.cc-section')) refreshDirty(); });

$('save-all')?.addEventListener('click', async () => {
  const button = $('save-all');
  await withBusy(button, async () => {
    for (const name of dirtySections()) {
      try { await sections[name].save(); } catch (_) { /* each save reports its own error */ }
    }
  });
});

window.addEventListener('beforeunload', event => {
  if (dirtySections().length) { event.preventDefault(); event.returnValue = ''; }
});

// =============================================================================
// Tabs, addressable by URL hash. Each page calls initTabs() with its own
// storage key, hash aliases and a hook for hashes that need extra work.
// =============================================================================
const ccTabs = { tabs: [], names: [], store: '', aliases: {}, onHash: null };

function tabFromHash(hash) {
  const name = (hash || '').replace(/^#/, '');
  if (ccTabs.names.includes(name)) return name;
  return ccTabs.aliases[name] || null;
}

function showTab(name, { focus = false, updateHash = true } = {}) {
  if (!ccTabs.names.includes(name)) name = ccTabs.names[0];
  const current = ccTabs.tabs.find(tab => tab.dataset.tab === name);
  for (const tab of ccTabs.tabs) {
    const active = tab === current;
    tab.setAttribute('aria-selected', String(active));
    tab.tabIndex = active ? 0 : -1;
    tab.classList.toggle('active', active);
    const panel = $(tab.getAttribute('aria-controls'));
    if (panel) panel.hidden = !active;
  }
  if (focus) current.focus({ preventScroll: true });
  if (updateHash && location.hash !== `#${name}`) history.replaceState(null, '', `#${name}`);
  try { localStorage.setItem(ccTabs.store, name); } catch (_) { /* storage unavailable */ }
  // If the user had scrolled far down a long tab, bring the new tab's top into view.
  const bar = document.querySelector('.cc-tabbar');
  if (bar && window.scrollY > bar.offsetTop) window.scrollTo({ top: bar.offsetTop - 8 });
}

function arrowNav(list, event, activate) {
  const index = list.indexOf(document.activeElement);
  if (index < 0) return;
  const moves = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: list.length - 1 };
  if (!(event.key in moves)) return;
  event.preventDefault();
  activate(list[(moves[event.key] + list.length) % list.length]);
}

function initTabs({ store, aliases = {}, onHash = null }) {
  ccTabs.tabs = [...document.querySelectorAll('.cc-tab[data-tab]')];
  ccTabs.names = ccTabs.tabs.map(tab => tab.dataset.tab);
  Object.assign(ccTabs, { store, aliases, onHash });
  ccTabs.tabs.forEach(tab => tab.addEventListener('click', () => showTab(tab.dataset.tab)));
  document.querySelector('.cc-tabs').addEventListener('keydown', event =>
    arrowNav(ccTabs.tabs, event, next => showTab(next.dataset.tab, { focus: true })));

  // In-page links such as #sftp (tiles, warnings, hints) open the matching tab.
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href^="#"]');
    if (!link) return;
    const href = link.getAttribute('href');
    const name = tabFromHash(href);
    if (!name) return;
    event.preventDefault();
    ccTabs.onHash?.(href);
    showTab(name, { focus: true });
  });
  window.addEventListener('hashchange', () => {
    const name = tabFromHash(location.hash);
    if (!name) return;
    ccTabs.onHash?.(location.hash);
    showTab(name, { updateHash: false });
  });

  let stored = null;
  try { stored = localStorage.getItem(store); } catch (_) { /* storage unavailable */ }
  const fromHash = tabFromHash(location.hash);
  if (fromHash) ccTabs.onHash?.(location.hash);
  // Keep an alias hash (#rules-mx, #engine …) so the page can still read it.
  showTab(fromHash || (ccTabs.names.includes(stored) ? stored : ccTabs.names[0]), { updateHash: !fromHash });
}

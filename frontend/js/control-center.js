'use strict';
// =============================================================================
// Control Center: a read-only system monitor. Nothing here changes settings;
// connections are configured on System Configuration and messages on SWIFT
// Configuration (neither is linked from this page).
// =============================================================================

const ROUTE_NAMES = { alternative: 'Name-matching engine', authenticated: 'Token-secured API' };
const OUTCOMES = [['released', 'Released'], ['hold', 'On hold'], ['rejected', 'Rejected'], ['error', 'Error']];
const SLOW_MS = 3000;
const HISTORY_KEY = 'swift_cc_checks';
const CHART_OUTCOMES = [['clear', 'Clear'], ['hit', 'Possible match'], ['error', 'Error'], ['other', 'Not finished']];
let leaving = false;
window.addEventListener('pagehide', () => { leaving = true; });
window.addEventListener('beforeunload', () => { leaving = true; });

const monitor = { route: 'alternative', engineUrl: '', data: null, health: null, overview: null, timer: null, live: true, checks: {},
                  prefs: { hidden: [], refresh_seconds: 60, activity_period: 'day', activity_view: 'chart' }, period: 'day', view: 'chart', custom: null, activity: null };

// Old links such as /configuration#database now live on their own pages.
const SYSTEM_HASH = /^#(api|engine|authapi|database|sftp)$/.test(location.hash);
const SWIFT_HASH = /^#(rules|rules-mx|duplicates|swift|country)$/.test(location.hash);
if (SYSTEM_HASH) location.replace(`/system-configuration${location.hash}`);
else if (SWIFT_HASH) location.replace(`/swift-configuration${location.hash === '#swift' ? '' : location.hash}`);

// ── Formatting ──────────────────────────────────────────────────────────────
function formatMs(ms) { return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`; }
function ago(seconds) {
  if (!seconds) return '–';
  const diff = Math.max(0, Date.now() / 1000 - seconds);
  if (diff < 60) return 'just now';
  if (diff < 3600) return `${Math.round(diff / 60)} min ago`;
  if (diff < 86400) return `${Math.round(diff / 3600)} h ago`;
  return `${Math.round(diff / 86400)} d ago`;
}
function duration(seconds) {
  const s = Math.max(0, Math.round(seconds || 0));
  const d = Math.floor(s / 86400); const h = Math.floor((s % 86400) / 3600); const m = Math.floor((s % 3600) / 60);
  return d ? `${d} d ${h} h` : h ? `${h} h ${m} min` : `${m} min`;
}
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

// ── Check history (kept for this browser session) ──────────────────────────
function loadHistory() {
  try { return JSON.parse(sessionStorage.getItem(HISTORY_KEY)) || {}; } catch (_) { return {}; }
}
const checkHistory = loadHistory();
function remember(name, ok, ms) {
  const list = checkHistory[name] || (checkHistory[name] = []);
  list.push({ t: Date.now(), ok, ms: ms ?? null });
  if (list.length > 30) list.splice(0, list.length - 30);
  try { sessionStorage.setItem(HISTORY_KEY, JSON.stringify(checkHistory)); } catch (_) { /* storage full */ }
}

const STATE_LABELS = { ok: 'Healthy', warn: 'Attention', bad: 'Problem', off: 'Off', pending: 'Checking' };

function renderSpark(card, list) {
  const box = card.querySelector('.cc-spark');
  const points = list.filter(item => item.ms != null);
  if (points.length < 2) { box.replaceChildren(); box.title = ''; return; }
  const width = 240; const height = 36;
  const max = Math.max(...points.map(item => item.ms), 1);
  const step = width / (points.length - 1);
  const coords = points.map((item, i) => `${(i * step).toFixed(1)},${(height - 3 - (item.ms / max) * (height - 8)).toFixed(1)}`);
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  svg.setAttribute('preserveAspectRatio', 'none');
  const line = document.createElementNS(ns, 'polyline');
  line.setAttribute('points', coords.join(' '));
  svg.append(line);
  box.replaceChildren(svg);
  box.title = `Response time over the last ${points.length} checks: ${formatMs(Math.min(...points.map(p => p.ms)))} – ${formatMs(max)}`;
}

function setService(name, state, value, detail = '', ms = null) {
  if (leaving) return;
  monitor.checks[name] = { state, value, detail };
  const card = document.querySelector(`[data-service="${name}"]`);
  card.dataset.state = state;
  const tag = card.querySelector('.cc-state-tag');
  tag.dataset.state = state;
  tag.textContent = STATE_LABELS[state] || state;
  card.querySelector('.cc-service-value').textContent = value;
  card.querySelector('.cc-service-detail').textContent = detail || ' ';
  card.querySelector('.cc-service-detail').title = detail || '';
  if (state !== 'pending') {
    remember(name, state === 'ok', ms);
    const list = checkHistory[name];
    const okCount = list.filter(item => item.ok).length;
    card.querySelector('.cc-service-uptime').textContent = `${Math.round((okCount / list.length) * 100)}% healthy · last ${list.length} check${list.length === 1 ? '' : 's'}`;
    renderSpark(card, list);
  }
  renderReadiness();
}

// ── Live checks ─────────────────────────────────────────────────────────────
async function loadConnectionInfo() {
  try {
    const config = await api('/api/config');
    const base = String(config.alternative_base_url || '').replace(/\/+$/, '');
    const path = String(config.alternative_screening_url || '');
    monitor.engineUrl = /^https?:\/\//i.test(path) ? path : base ? `${base}/${path.replace(/^\/+/, '')}` : path;
    monitor.route = config.screening_api_mode === 'authenticated' ? 'authenticated' : 'alternative';
  } catch (_) { /* route name only */ }
}

async function checkEngine() {
  const routeName = ROUTE_NAMES[monitor.route];
  $('engine-meta').textContent = routeName;
  const started = performance.now();
  try {
    const result = await api('/api/aml/test-connection', { method: 'POST' });
    const ms = performance.now() - started;
    const ok = Boolean(result.connected);
    const slow = ok && ms > SLOW_MS;
    setService('engine', ok && !slow ? 'ok' : 'warn',
      ok ? (slow ? `Slow · ${formatMs(ms)}` : `Online · ${formatMs(ms)}`) : `Answered HTTP ${result.status_code}`,
      slow ? 'Answers slowly: messages take longer to release'
        : ok ? (monitor.route === 'authenticated' ? routeName : monitor.engineUrl || routeName) : `${routeName} answered with an error`, ms);
  } catch (error) {
    setService('engine', 'bad', 'Unreachable', error.message);
  }
}

async function checkDatabase() {
  const started = performance.now();
  try {
    const status = await api('/api/database/status');
    const ms = performance.now() - started;
    if (!status.connected) { setService('database', 'bad', 'Disconnected', status.error || 'Database unreachable'); return; }
    const slow = ms > SLOW_MS;
    $('database-meta').textContent = `${status.database}`;
    setService('database', slow ? 'warn' : 'ok', slow ? `Slow · ${formatMs(ms)}` : `Connected · ${formatMs(ms)}`,
      slow ? 'Answers slowly: screens and reports will lag' : `${status.host}:${status.port}`, ms);
  } catch (error) {
    setService('database', 'warn', 'Unknown', error.message);
  }
}

async function checkGateway() {
  try {
    const health = await api('/api/system/health');
    monitor.health = health;
    const g = health.sftp || {};
    const poll = g.poller || {};
    $('sftp-meta').textContent = poll.running ? `Polling every ${poll.interval_seconds} s` : 'Polling paused';
    setService('sftp', g.state || 'warn', g.value || 'Unknown', g.detail || '', g.latency_ms);
  } catch (error) {
    monitor.health = { pipeline: { state: 'warn', detail: 'Could not be checked' } };
    setService('sftp', 'warn', 'Unknown', error.message);
  }
}

async function loadMonitor() {
  try {
    const [data, overview] = await Promise.all([api('/api/system/monitor'), api('/api/system/overview').catch(() => null)]);
    monitor.data = data;
    monitor.overview = overview;
    if (data.screening?.mode) monitor.route = data.screening.mode === 'authenticated' ? 'authenticated' : 'alternative';
    renderToday(data.today);
    renderFacts();
    renderRecent(data.recent);
    renderWarnings(overview?.warnings || []);
  } catch (error) {
    $('recent-body').replaceChildren(row([el('td', 'text-danger', `Monitoring data unavailable: ${error.message}`)], 6));
  }
  renderReadiness();
}

// ── Today, facts, feed ──────────────────────────────────────────────────────
function renderToday(today = {}) {
  document.querySelectorAll('[data-today]').forEach(node => {
    node.textContent = Number(today[node.dataset.today] || 0).toLocaleString();
  });
}

function renderFacts() {
  const data = monitor.data || {};
  const g = monitor.health?.sftp?.poller || {};
  const review = data.review || {};
  const facts = [
    ['Waiting for review', review.waiting ? `${review.waiting} message${review.waiting === 1 ? '' : 's'} · oldest ${ago(review.oldest)}` : 'None', review.waiting ? 'warn' : ''],
    ['Last file received', data.last_file ? ago(data.last_file) : 'No files yet'],
    ['Last successful poll', g.last_success ? ago(g.last_success) : g.running ? 'Not yet' : 'Polling paused', g.consecutive_failures ? 'bad' : ''],
    ['Screening route', ROUTE_NAMES[monitor.route]],
    ['Message types screened', data.screening ? `${data.screening.types_screened} · minimum score ${data.screening.minimum_score}%` : '–'],
    ['Duplicates found', Number(data.duplicates?.total_incidents || 0).toLocaleString()],
    ['High-risk country hits (30 days)', data.country ? `${Number(data.country.total || 0).toLocaleString()} · ${data.country.held || 0} held` : '–'],
    ['Messages processed (all time)', Number(data.totals?.total || 0).toLocaleString()],
    ['Server running for', data.server ? duration(data.server.uptime_seconds) : '–'],
  ];
  $('facts').replaceChildren(...facts.flatMap(([term, value, tone]) => [el('dt', '', term), el('dd', tone ? `tone-${tone}` : '', value)]));
}

function row(cells, span) {
  const tr = document.createElement('tr');
  if (span) cells[0].colSpan = span;
  tr.append(...cells);
  return tr;
}

const OUTCOME_TONE = { released: 'ok', hold: 'warn', rejected: 'bad', error: 'bad' };
function renderRecent(items = []) {
  const body = $('recent-body');
  if (!items.length) { body.replaceChildren(row([el('td', 'muted', 'No messages yet.')], 6)); return; }
  body.replaceChildren(...items.map(item => {
    const result = el('td');
    result.append(el('span', `cc-result-pill ${OUTCOME_TONE[item.outcome] || ''}`, (OUTCOMES.find(([key]) => key === item.outcome) || [0, item.outcome])[1]));
    return row([
      el('td', 'small muted text-nowrap', item.time ? new Date(item.time * 1000).toLocaleString() : '–'),
      el('td', 'fw-semibold text-break', item.file || '–'),
      el('td', 'font-monospace small', item.type || '–'),
      result,
      el('td', item.hits ? 'text-danger fw-bold' : 'muted', item.hits),
      el('td', item.country ? 'small text-danger' : 'small muted', item.country || '–'),
    ]);
  }));
}

function renderWarnings(warnings) {
  $('cc-warnings').replaceChildren(...warnings.map(text => el('div', 'cc-warning', text)));
}

// ── Activity chart: day / week / month / custom ─────────────────────────────
const PERIOD_TITLES = { day: 'Last 24 hours', week: 'Last 7 days', month: 'Last 30 days' };

function bucketLabel(stamp, bucket, long = false) {
  const date = new Date(stamp * 1000);
  if (bucket === 'hour') {
    const time = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    return long ? `${date.toLocaleDateString([], { day: '2-digit', month: 'short' })} ${time}` : time;
  }
  return date.toLocaleDateString([], long ? { weekday: 'short', day: '2-digit', month: 'short', year: 'numeric' } : { day: '2-digit', month: 'short' });
}

async function loadActivity() {
  const period = monitor.period;
  let query = `period=${period}`;
  if (period === 'custom') {
    if (!monitor.custom) return;
    query += `&start=${monitor.custom.start}&end=${monitor.custom.end}`;
  }
  try {
    const data = await api(`/api/system/activity?${query}`);
    if (period !== monitor.period) return;          // the user switched while loading
    monitor.activity = data;
    const first = bucketLabel(data.since, 'day', true);
    const last = bucketLabel(data.until - 1, 'day', true);
    $('activity-title').textContent = period === 'custom' ? (first === last ? first : `${first} – ${last}`) : PERIOD_TITLES[period];
    const total = CHART_OUTCOMES.reduce((sum, [key]) => sum + (data.totals[key] || 0), 0);
    $('activity-total').textContent = `${total.toLocaleString()} screened message${total === 1 ? '' : 's'} · ${data.bucket === 'hour' ? 'per hour' : 'per day'}`;
    renderActivity(data);
    setMsg('period', '');
  } catch (error) {
    $('activity-chart').replaceChildren(el('p', 'cc-chart-empty text-danger', `Activity unavailable: ${error.message}`));
    $('activity-total').textContent = ' ';
  }
}

// Simple view: totals per outcome with a share bar, and one plain bar per period.
function renderSimple(data) {
  const totals = data.totals || {};
  const all = CHART_OUTCOMES.reduce((sum, [key]) => sum + (totals[key] || 0), 0);
  $('activity-simple').replaceChildren(...CHART_OUTCOMES.filter(([key]) => key !== 'other' || totals.other).map(([key, label]) => {
    const count = totals[key] || 0;
    const share = all ? Math.round((count / all) * 100) : 0;
    const item = el('li', `cc-simple-row tone-${key}`);
    const track = el('span', 'cc-simple-track');
    const fill = el('i');
    fill.style.width = `${all ? (count / all) * 100 : 0}%`;
    track.append(fill);
    item.append(el('span', 'cc-simple-label', label), el('b', '', count.toLocaleString()), el('small', '', `${share}%`), track);
    return item;
  }));
}

function renderActivity(data) {
  const simple = monitor.view === 'simple';
  $('activity-simple').hidden = !simple;
  $('activity-legend').hidden = simple;
  if (simple) renderSimple(data);
  const buckets = data.buckets || [];
  const chart = $('activity-chart');
  const ns = 'http://www.w3.org/2000/svg';
  const width = 720; const height = 300; const left = 34; const bottom = 24; const top = 10;
  const plotH = height - bottom - top;
  const totals = buckets.map(item => CHART_OUTCOMES.reduce((sum, [key]) => sum + (item[key] || 0), 0));
  const peak = Math.max(...totals, 0);
  const max = peak <= 4 ? 4 : Math.ceil(peak / 4) * 4;
  const slot = (width - left) / Math.max(buckets.length, 1);
  const barW = Math.max(2, Math.min(22, slot - (slot > 10 ? 6 : 2)));
  const stride = Math.max(1, Math.ceil(buckets.length / 8));
  $('legend-other').hidden = !(data.totals?.other);
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  svg.setAttribute('role', 'img');
  svg.setAttribute('aria-label', `${$('activity-title').textContent}: ${totals.reduce((a, b) => a + b, 0)} screened messages`);
  const defs = document.createElementNS(ns, 'defs');
  defs.innerHTML = '<pattern id="cc-hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="6" height="6" class="cc-hatch-bg"/><line x1="0" y1="0" x2="0" y2="6" class="cc-hatch-line"/></pattern>';
  svg.append(defs);
  for (const value of [0, max / 2, max]) {          // recessive grid: 0, half, max
    const y = top + plotH - (value / max) * plotH;
    const line = document.createElementNS(ns, 'line');
    line.setAttribute('x1', left); line.setAttribute('x2', width); line.setAttribute('y1', y); line.setAttribute('y2', y);
    line.setAttribute('class', value === 0 ? 'cc-axis' : 'cc-grid');
    svg.append(line);
    const label = document.createElementNS(ns, 'text');
    label.setAttribute('x', left - 8); label.setAttribute('y', y + 4); label.setAttribute('class', 'cc-axis-label'); label.setAttribute('text-anchor', 'end');
    label.textContent = value;
    svg.append(label);
  }
  buckets.forEach((item, i) => {
    const x = left + i * slot + (slot - barW) / 2;
    const group = document.createElementNS(ns, 'g');
    group.setAttribute('class', 'cc-bar');
    let y = top + plotH;
    const segments = simple ? (totals[i] ? [['total']] : []) : CHART_OUTCOMES.filter(([key]) => item[key]);
    segments.forEach(([key], index) => {
      const h = ((key === 'total' ? totals[i] : item[key]) / max) * plotH;
      const gap = index ? 2 : 0;                     // 2px surface gap between stacked segments
      const segH = Math.max(1, h - gap);
      y -= h;
      const r = index === segments.length - 1 ? Math.min(4, barW / 2, segH) : 0;   // rounded data end on top only
      const yTop = y; const yBottom = y + segH;
      const path = document.createElementNS(ns, 'path');
      path.setAttribute('d', `M${x},${yBottom} V${yTop + r} Q${x},${yTop} ${x + r},${yTop} H${x + barW - r} Q${x + barW},${yTop} ${x + barW},${yTop + r} V${yBottom} Z`);
      path.setAttribute('class', `cc-seg cc-seg-${key}`);
      group.append(path);
    });
    const hit = document.createElementNS(ns, 'rect');   // hit target larger than the bar
    hit.setAttribute('x', left + i * slot); hit.setAttribute('y', top); hit.setAttribute('width', slot); hit.setAttribute('height', plotH);
    hit.setAttribute('class', 'cc-hit');
    hit.addEventListener('mouseenter', event => showTip(event, item, totals[i], data.bucket));
    hit.addEventListener('mousemove', moveTip);
    hit.addEventListener('mouseleave', hideTip);
    group.append(hit);
    svg.append(group);
    if (i % stride === 0) {
      const label = document.createElementNS(ns, 'text');
      label.setAttribute('x', left + i * slot + slot / 2); label.setAttribute('y', height - 6);
      label.setAttribute('text-anchor', 'middle'); label.setAttribute('class', 'cc-axis-label');
      label.textContent = bucketLabel(item.start, data.bucket);
      svg.append(label);
    }
  });
  chart.replaceChildren(svg);
  if (!peak) chart.append(el('p', 'cc-chart-empty', 'No screened messages in this period.'));
  const tableRows = buckets.filter((_, i) => totals[i]).map(item => row([
    el('td', '', bucketLabel(item.start, data.bucket, true)),
    ...CHART_OUTCOMES.map(([key]) => el('td', '', item[key] || 0)),
  ]));
  $('activity-table').replaceChildren(...(tableRows.length ? tableRows : [row([el('td', 'muted', 'No screened messages in this period.')], 5)]));
}

function showTip(event, item, total, bucket) {
  const tip = $('activity-tip');
  const title = bucket === 'hour'
    ? `${bucketLabel(item.start, 'hour', true)} – ${bucketLabel(item.start + 3600, 'hour')}`
    : bucketLabel(item.start, 'day', true);
  tip.replaceChildren(el('strong', '', `${title} · ${total} message${total === 1 ? '' : 's'}`),
    ...CHART_OUTCOMES.filter(([key]) => item[key]).map(([key, label]) => {
      const line = el('span', `cc-tip-row tone-${key}`);
      line.append(el('i'), el('span', '', label), el('b', '', item[key]));
      return line;
    }));
  tip.hidden = false;
  moveTip(event);
}
function moveTip(event) {
  const tip = $('activity-tip');
  const box = $('activity-chart').closest('.cc-activity').getBoundingClientRect();
  const x = Math.min(event.clientX - box.left + 14, box.width - tip.offsetWidth - 8);
  tip.style.left = `${Math.max(8, x)}px`;
  tip.style.top = `${event.clientY - box.top + 14}px`;
}
function hideTip() { $('activity-tip').hidden = true; }

function isoDay(date) { return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`; }

function choosePeriod(period, { save = true } = {}) {
  monitor.period = period;
  document.querySelectorAll('[data-period]').forEach(button => button.setAttribute('aria-checked', String(button.dataset.period === period)));
  $('period-custom').hidden = period !== 'custom';
  if (period === 'custom') {
    if (!$('period-start').value) {
      const today = new Date();
      $('period-end').value = isoDay(today);
      $('period-start').value = isoDay(new Date(today.getFullYear(), today.getMonth(), today.getDate() - 13));
    }
    if (!monitor.custom) { $('activity-title').textContent = 'Choose a range'; $('activity-chart').replaceChildren(); return; }
  } else if (save && monitor.prefs.activity_period !== period) {
    monitor.prefs.activity_period = period;
    savePrefs(monitor.prefs).catch(() => {});       // remember the period quietly
  }
  loadActivity();
}

document.querySelectorAll('[data-period]').forEach(button => button.addEventListener('click', () => choosePeriod(button.dataset.period)));

function chooseView(view, { save = true } = {}) {
  monitor.view = view === 'simple' ? 'simple' : 'chart';
  document.querySelectorAll('[data-activity-view]').forEach(button => button.setAttribute('aria-checked', String(button.dataset.activityView === monitor.view)));
  if (save && monitor.prefs.activity_view !== monitor.view) {
    monitor.prefs.activity_view = monitor.view;
    savePrefs(monitor.prefs).catch(() => {});       // remember the view quietly
  }
  if (monitor.activity) renderActivity(monitor.activity);
}
document.querySelectorAll('[data-activity-view]').forEach(button => button.addEventListener('click', () => chooseView(button.dataset.activityView)));
$('period-apply').addEventListener('click', () => {
  const start = $('period-start').value; const end = $('period-end').value;
  if (!start || !end) { setMsg('period', 'Choose both dates.', 'err'); return; }
  if (end < start) { setMsg('period', 'The end date is before the start date.', 'err'); return; }
  monitor.custom = { start, end };
  setMsg('period', 'Loading…', 'busy');
  loadActivity();
});

// ── Overall status ──────────────────────────────────────────────────────────
const READY_CHECKS = [['engine', 'Screening API'], ['database', 'Database'], ['sftp', 'Secure Transfer Gateway']];

function renderReadiness() {
  const rows = READY_CHECKS.map(([name, text]) => {
    const { state = 'pending', value = '', detail = '' } = monitor.checks[name] || {};
    return { state, text, detail: state === 'ok' || state === 'pending' || !detail ? value : detail };
  });
  const flow = monitor.health?.pipeline;
  rows.push({ state: flow ? flow.state : 'pending', text: 'Message flow', detail: flow ? flow.detail : '' });
  const warnings = monitor.overview ? (monitor.overview.warnings || []).length : null;
  rows.push({ state: warnings === null ? 'pending' : warnings ? 'warn' : 'ok', text: 'Configuration', detail: warnings ? `${warnings} conflict(s)` : warnings === 0 ? 'No conflicts' : '' });
  let passing = 0; let pending = 0;
  $('ready-list').replaceChildren(...rows.map(item => {
    if (item.state === 'ok') passing += 1;
    if (item.state === 'pending') pending += 1;
    const li = el('li');
    li.dataset.state = item.state;
    li.append(el('span', 'cc-check-name', item.text), el('small', '', item.detail));
    return li;
  }));
  const total = rows.length;
  const failing = total - passing - pending;
  $('ready-score').textContent = `${passing}/${total}`;
  $('ready-ring').style.setProperty('--pct', String(Math.round((passing / total) * 100)));
  $('ready-ring').dataset.state = passing === total ? 'ok' : rows.some(item => item.state === 'bad') ? 'bad' : 'warn';
  $('ready-title').textContent = pending ? 'Checking the system…'
    : passing === total ? 'All systems are running normally' : `${failing} item${failing === 1 ? '' : 's'} need${failing === 1 ? 's' : ''} attention`;
}

// ── View settings (per user, saved on the server) ───────────────────────────
const WIDGETS = [
  ['Overview', [['status', 'System status']]],
  ['Services', [['service_engine', 'Screening API'], ['service_database', 'Database'], ['service_sftp', 'Secure Transfer Gateway']]],
  ['Messages', [['today', 'Today’s messages'], ['activity', 'Activity chart'], ['facts', 'Right now'], ['recent', 'Latest messages']]],
];
const DEFAULT_PREFS = { hidden: [], refresh_seconds: 60, activity_period: 'day', activity_view: 'chart' };

async function loadPrefs() {
  try { return { ...DEFAULT_PREFS, ...(await api('/api/me/preferences/control-center')).value }; }
  catch (_) { return { ...DEFAULT_PREFS }; }
}
async function savePrefs(prefs) {
  const result = await send('/api/me/preferences/control-center', 'PUT', prefs);
  return { ...DEFAULT_PREFS, ...result.value };
}

function applyView(prefs) {
  const hidden = new Set(prefs.hidden || []);
  document.querySelectorAll('[data-widget]').forEach(node => { node.hidden = hidden.has(node.dataset.widget); });
  $('cc-warnings').hidden = hidden.has('status');
  const services = [...document.querySelectorAll('.cc-service')].filter(card => !card.hidden).length;
  document.querySelector('.cc-services').hidden = !services;
  document.querySelector('.cc-services').style.setProperty('--svc-cols', String(Math.max(1, services)));
  const grid = document.querySelector('.cc-monitor-grid');
  const inGrid = ['activity', 'facts'].filter(name => !hidden.has(name)).length;
  grid.hidden = !inGrid;
  grid.classList.toggle('single', inGrid === 1);
  const all = WIDGETS.flatMap(([, items]) => items.map(([key]) => key));
  $('empty-view').hidden = !all.every(key => hidden.has(key));
}

function readViewForm() {
  const hidden = [...document.querySelectorAll('#view-options input[data-widget-key]')].filter(input => !input.checked).map(input => input.dataset.widgetKey);
  return { ...monitor.prefs, hidden, refresh_seconds: Number($('view-refresh').value) };
}

function buildViewForm(prefs) {
  const hidden = new Set(prefs.hidden || []);
  $('view-options').replaceChildren(...WIDGETS.map(([group, items]) => {
    const box = el('fieldset', 'cc-view-group');
    box.append(el('legend', '', group));
    for (const [key, label] of items) {
      const line = el('label', 'cc-view-option');
      const input = el('input', 'form-check-input');
      input.type = 'checkbox';
      input.dataset.widgetKey = key;
      input.checked = !hidden.has(key);
      input.addEventListener('change', () => applyView(readViewForm()));   // live preview
      line.append(input, el('span', '', label));
      box.append(line);
    }
    return box;
  }));
  $('view-refresh').value = String(prefs.refresh_seconds);
}

function openView() {
  buildViewForm(monitor.prefs);
  setMsg('view', '');
  $('view-panel').hidden = false;
  $('view-toggle').setAttribute('aria-expanded', 'true');
  $('view-options').querySelector('input')?.focus();
}
function closeView({ revert = true } = {}) {
  if ($('view-panel').hidden) return;
  if (revert) applyView(monitor.prefs);
  $('view-panel').hidden = true;
  $('view-toggle').setAttribute('aria-expanded', 'false');
}

$('view-toggle').addEventListener('click', () => ($('view-panel').hidden ? openView() : closeView()));
$('view-cancel').addEventListener('click', () => { closeView(); $('view-toggle').focus(); });
$('view-all').addEventListener('click', () => {
  document.querySelectorAll('#view-options input[data-widget-key]').forEach(input => { input.checked = true; });
  applyView(readViewForm());
});
$('view-save').addEventListener('click', event => withBusy(event.currentTarget, async () => {
  setMsg('view', 'Saving…', 'busy');
  try {
    const previousRefresh = monitor.prefs.refresh_seconds;
    monitor.prefs = await savePrefs(readViewForm());
    applyView(monitor.prefs);
    if (monitor.prefs.refresh_seconds !== previousRefresh) setLive(true);
    closeView({ revert: false });
    $('view-toggle').focus();
  } catch (error) { setMsg('view', error.message, 'err'); }
}));
document.addEventListener('keydown', event => { if (event.key === 'Escape' && !$('view-panel').hidden) { closeView(); $('view-toggle').focus(); } });
document.addEventListener('click', event => {
  if (!$('view-panel').hidden && !event.target.closest('.cc-view-menu')) closeView();
});

// ── Refresh cycle ───────────────────────────────────────────────────────────
async function refresh() {
  if (monitor.busy) return;
  monitor.busy = true;
  $('live-pill').dataset.busy = 'true';
  await Promise.all([checkEngine(), checkDatabase(), checkGateway(), loadMonitor(), loadActivity()]);
  renderFacts();
  monitor.busy = false;
  $('live-pill').dataset.busy = 'false';
  monitor.lastRun = Date.now();
  $('ready-time').textContent = `Updated ${new Date().toLocaleTimeString()}`;
}

const REFRESH_TEXT = { 30: 'every 30 s', 60: 'every minute', 300: 'every 5 min' };
function setLive(on) {
  const seconds = monitor.prefs.refresh_seconds;
  const manual = !seconds;
  monitor.live = on && !manual;
  clearInterval(monitor.timer);
  monitor.timer = monitor.live ? setInterval(() => { if (!document.hidden) refresh(); }, seconds * 1000) : null;
  $('live-pill').dataset.state = monitor.live ? 'on' : 'off';
  $('live-text').textContent = manual ? 'Manual refresh' : monitor.live ? `Live · ${REFRESH_TEXT[seconds]}` : 'Paused';
  $('live-toggle').hidden = manual;
  $('live-toggle').textContent = monitor.live ? 'Pause' : 'Resume';
}

$('run-checks').addEventListener('click', event => withBusy(event.currentTarget, refresh));
$('live-toggle').addEventListener('click', () => setLive(!monitor.live));
document.addEventListener('visibilitychange', () => {
  const seconds = monitor.prefs.refresh_seconds;
  if (!document.hidden && monitor.live && monitor.lastRun && Date.now() - monitor.lastRun > seconds * 1000) refresh();
});

(async function init() {
  if (SYSTEM_HASH || SWIFT_HASH) return;
  monitor.prefs = await loadPrefs();
  applyView(monitor.prefs);
  setLive(true);
  renderReadiness();
  monitor.period = monitor.prefs.activity_period || 'day';
  chooseView(monitor.prefs.activity_view, { save: false });
  document.querySelectorAll('[data-period]').forEach(button => button.setAttribute('aria-checked', String(button.dataset.period === monitor.period)));
  await loadConnectionInfo();
  refresh();
})();

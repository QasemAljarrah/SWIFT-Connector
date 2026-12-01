async function api(path, options = {}, action = 'unspecified') {
  const headers = new Headers(options.headers || {});
  headers.set('X-UI-Action', action);
  const response = await fetch(path, { credentials: 'same-origin', ...options, headers });
  let data = {};
  try { data = await response.json(); } catch (_) { /* response may be empty */ }
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map(item => item.msg).join('; ') : data.detail;
    const error = new Error(detail || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return data;
}

async function csrfHeader() {
  const result = await api('/api/auth/csrf');
  return { 'X-CSRF-Token': result.csrf_token };
}

const $ = id => document.getElementById(id);
const PAGE_SIZE = 20;
const state = { config: null, connected: false, query: '', status: '', duplicates: false, offset: 0, lastApiBody: null,
  items: [], total: 0 };   // items: every result loaded so far (all page layouts render from it)

// ---------- small DOM helpers (textContent only, never innerHTML with data) ----------
const techView = () => document.documentElement.classList.contains('tech-view');
function tech(node) { node.dataset.tech = ''; return node; }

function h(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function showMessage(text, success = false) {
  const element = $('case-message');
  element.textContent = text;
  element.className = `alert mt-3 mb-0 ${success ? 'alert-success' : 'alert-danger'}`;
}
function hideMessage() { $('case-message').className = 'alert d-none mt-3 mb-0'; }

function source() { return 'db'; }

function formatDate(value) {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

function scoreLevel(score) {
  if (score == null) return 'none';
  if (score >= 90) return 'high';
  if (score >= 75) return 'medium';
  return 'low';
}

const STATUS_WORDS = { HIT: 'Possible match', CLEAR: 'Clear', ERROR: 'Screening failed', 'ON HOLD': 'On hold', UNKNOWN: 'Unknown' };
function statusBadge(status) {
  const value = String(status || 'UNKNOWN').toUpperCase();
  const badge = h('span', `cr-status cr-status-${value.toLowerCase().replace(/\s+/g, '-')}`, STATUS_WORDS[value] || value);
  badge.title = value;
  return badge;
}

// ---------- duplicate payment flag ----------
const DUP_LEVELS = {
  EXACT_HASH: { label: 'Identical message', key: 'exact_hash_enabled' },
  FIELD_MATCH: { label: 'All selected fields match', key: 'field_match_enabled' },
  UETR: { label: 'Same UETR', key: 'uetr_enabled' },
  TRN_REFERENCE: { label: 'Same sender reference', key: 'trn_reference_enabled' },
  PROTOCOL_FLAG: { label: 'PDE / PDM flag', key: 'pde_pdm_enabled' },
  FINANCIAL_ATTRIBUTES: { label: 'Same payment details', key: 'financial_attributes_enabled' },
};
const DUP_CHECKS = [
  ['field_match_enabled', 'All selected fields match'],
  ['pde_pdm_enabled', 'PDE / PDM flag'],
];
const DUP_TONE = { CRITICAL: 'critical', HIGH: 'high', MEDIUM: 'medium', NONE: 'none' };
const POLICY_WORDS = { FLAG_AND_WARN: 'Flag and warn', HOLD: 'Hold for review', LOG_ONLY: 'Log only' };

/** Pill shown on result cards when the verdict stored at screening time says "duplicate". */
function duplicateFlag(dup) {
  if (!dup || !dup.is_duplicate) return null;
  const tone = DUP_TONE[dup.risk_level] || 'high';
  const flag = h('span', `cx-dup-flag tone-${tone}`);
  flag.append(icon('dup'), h('span', '', 'Possible duplicate'));
  const levels = (dup.match_levels || []).map(level => DUP_LEVELS[level]?.label || level);
  flag.title = `${dup.headline || 'Possible duplicate payment'}${levels.length ? ` — ${levels.join(', ')}` : ''}`;
  return flag;
}

/** Badge for a message held by Local Country Detection. */
function countryFlag(check) {
  if (!check || !check.hits || !check.hits.length) return null;
  const flag = h('span', `cx-dup-flag tone-${check.action === 'HOLD' ? 'high' : 'medium'}`);
  flag.append(icon('flag'), h('span', '', `High-risk country: ${check.hits.map(hit => hit.iso2).join(', ')}`));
  flag.title = check.headline || '';
  return flag;
}

/** Plain list of the risk countries found locally, for the review panel. */
function countryPanel(check) {
  if (!check || !check.hits || !check.hits.length) return null;
  const SOURCES = { BIC: 'bank BIC', STRUCTURED: 'country code', IBAN: 'IBAN', CURRENCY: 'currency', NAME: 'country name', CITY: 'city', FUZZY: 'disguised name' };
  const box = h('div', `alert ${check.action === 'HOLD' ? 'alert-danger' : 'alert-warning'} py-2 small`);
  box.append(h('strong', '', 'Local Country Detection'));
  const list = h('ul', 'mb-0 mt-1 ps-3');
  for (const hit of check.hits) {
    list.append(h('li', '', `${hit.country} (${hit.iso2}) · ${hit.risk_category || 'risk list'} · ${hit.confidence}% · found by ${(hit.sources || []).map(code => SOURCES[code] || code).join(', ')}`));
  }
  box.append(list);
  return box;
}

/** Full duplicate-check card: runs a live check of a stored message against the others. */
function duplicatePanel(messageId, stored = null) {
  const panel = h('section', 'cx-dup-panel tone-loading');
  const head = h('div', 'cx-dup-head');
  const icon = h('div', 'cx-dup-icon', '⧉');
  const text = h('div', 'cx-dup-text');
  const title = h('strong', 'cx-dup-title', 'Checking for duplicate payments…');
  const sub = h('div', 'cx-dup-sub', 'Comparing this message with the other stored messages.');
  text.append(title, sub);
  head.append(icon, text);
  panel.append(head);
  if (messageId == null) {
    panel.className = 'cx-dup-panel tone-none';
    title.textContent = 'Duplicate check not available';
    sub.textContent = 'This result is not linked to a stored message.';
    return panel;
  }
  api(`/api/mt-messages/${encodeURIComponent(messageId)}/duplicate-check`, {}, 'duplicate-detection').then(result => {
    const tone = result.is_duplicate ? (DUP_TONE[result.risk_level] || 'high') : result.complete ? 'ok' : 'none';
    panel.className = `cx-dup-panel tone-${tone}`;
    icon.textContent = result.is_duplicate ? '⧉' : result.complete ? '✓' : '?';
    title.textContent = result.is_duplicate ? result.headline : result.complete ? 'No duplicate found' : 'Duplicate check incomplete';
    sub.textContent = result.recommendation;
    if (stored?.is_duplicate && !result.is_duplicate) {
      sub.textContent += ' It was flagged when it was screened; the matching message may since have been removed or the checks changed.';
    }

    if (result.detections?.length) {
      const list = h('ul', 'cx-dup-signals');
      for (const item of result.detections) {
        const li = h('li', `tone-${DUP_TONE[item.severity] || 'high'}`);
        const main = h('div', 'cx-dup-signal-main');
        main.append(h('strong', '', item.title || DUP_LEVELS[item.match_level]?.label || item.match_level),
          h('span', '', item.description));
        const matched = item.matched_message;
        if (matched) {
          const meta = h('div', 'cx-dup-match');
          meta.append(chip(`Message #${matched.message_id}`), chip(matched.message_type || 'MT'));
          if (matched.message_reference) meta.append(chip(matched.message_reference));
          if (matched.received_at) meta.append(chip(`Received ${formatDate(matched.received_at)}`));
          if (matched.message_status) meta.append(chip(STATUS_WORDS[matched.message_status] || matched.message_status));
          const view = h('button', 'btn btn-link btn-sm cx-dup-view', 'View its results →');
          view.type = 'button';
          view.addEventListener('click', () => {
            closeDrawer();
            $('case-id').value = String(matched.message_id);
            $('case-clear').hidden = false;
            state.duplicates = false;
            state.status = '';
            runSearch();
          });
          meta.append(view);
          main.append(meta);
        }
        li.append(h('span', 'cx-dup-confidence', `${item.confidence_score}%`), main);
        list.append(li);
      }
      panel.append(list);
    }

    const footer = h('div', 'cx-dup-checks');
    const matchedKeys = new Set((result.detections || []).map(item => DUP_LEVELS[item.match_level]?.key));
    for (const [key, label] of DUP_CHECKS) {
      const on = result.checks?.[key] !== false;
      const hit = on && matchedKeys.has(key);
      const pill = h('span', `cx-check ${!on ? 'off' : hit ? 'hit' : 'pass'}`, `${!on ? '–' : hit ? '!' : '✓'} ${label}`);
      pill.title = !on ? 'Turned off in Settings → Duplicate checks' : hit ? 'Matched' : 'Checked — no match';
      footer.append(pill);
    }
    footer.append(h('span', 'cx-dup-window', `${result.lookback_window_days}-day window · ${POLICY_WORDS[result.policy_action] || result.policy_action}`));
    panel.append(footer);
  }).catch(error => {
    panel.className = 'cx-dup-panel tone-none';
    icon.textContent = '?';
    title.textContent = 'Could not run the duplicate check';
    sub.textContent = error.message;
  });
  return panel;
}

/** One plain-language "what should I do next" box at the top of the drawer. */
function nextStep(status, detectedCount, dup) {
  let tone = 'ok';
  let title = 'Nothing to do';
  let text = 'No sanctions matches were recorded for this value.';
  if (status === 'HIT') {
    tone = 'hit';
    title = 'Review the possible matches';
    text = `${detectedCount} possible match${detectedCount === 1 ? '' : 'es'} found. Compare the highest scores and evidence with the payment before deciding.`;
  } else if (status === 'ERROR') {
    tone = 'error';
    title = 'Screening did not finish';
    text = 'Resolve the error and screen the message again before taking a decision.';
  }
  if (dup?.is_duplicate) {
    if (tone === 'ok') { tone = 'dup'; title = 'Check for a duplicate payment'; text = ''; }
    text = `${text} ${dup.headline || 'Possible duplicate'} — confirm this payment is not a repeat before releasing it.`.trim();
  }
  const box = h('div', `cx-next tone-${tone}`);
  box.append(h('div', 'cx-next-icon', { ok: '✓', hit: '!', error: '?', dup: '⧉' }[tone]));
  const copy = h('div');
  copy.append(h('strong', '', title), h('div', '', text));
  box.append(copy);
  return box;
}

function scoreRing(score, size = 'md') {
  const ring = h('div', `cr-ring cr-ring-${size} cr-level-${scoreLevel(score)}`);
  const pct = score == null ? 0 : Math.max(0, Math.min(100, Number(score)));
  ring.style.setProperty('--pct', pct);
  ring.append(h('span', '', score == null ? '–' : `${Math.round(pct)}`));
  ring.title = score == null ? 'No score' : `Match score ${pct}`;
  return ring;
}

function initials(name) {
  return String(name || '?').split(/\s+/).filter(Boolean).slice(0, 2).map(part => part[0]).join('').toUpperCase() || '?';
}

function chip(text, className = '') { return h('span', `cr-chip ${className}`, text); }

const ICON_PATHS = {
  dup: '<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/>',
  flag: '<path d="M4 22V4a1 1 0 0 1 1-1h11l-2 4 2 4H5"/>',
};
/** Small decorative SVG icon (aria-hidden): the text next to it carries the meaning. */
function icon(name) {
  const span = h('span', 'cx-dup-flag-icon');
  span.setAttribute('aria-hidden', 'true');
  span.innerHTML = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">${ICON_PATHS[name]}</svg>`;
  return span;
}

function jsonBlock(title, value, technical = true) {
  const details = h('details', 'cr-json');
  if (technical) tech(details);
  details.append(h('summary', '', title));
  const pre = h('pre', 'response-output');
  pre.textContent = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
  details.append(pre);
  return details;
}

// ---------- detection card (shared by API and database views) ----------
function pick(record, pattern) {
  if (!record || typeof record !== 'object') return null;
  const entry = Object.entries(record).find(([key, value]) => pattern.test(key) && value != null && value !== '' && typeof value !== 'object');
  return entry ? entry[1] : null;
}

function detectionCard({ name, score, watchlist, watchlistId, matchType, program, screenedValue, fieldTag, raw }) {
  const card = h('details', `cr-detection cr-level-${scoreLevel(score)}`);
  const summary = h('summary', 'cr-detection-head');
  const avatar = h('div', 'cr-avatar', initials(name));
  const body = h('div', 'cr-detection-main');
  body.append(h('strong', 'cr-detection-name', name || 'Unnamed detection'));
  const chips = h('div', 'cr-chips');
  if (watchlist) chips.append(chip(watchlist, 'cr-chip-list'));
  if (watchlistId) chips.append(chip(`ID ${watchlistId}`));
  if (matchType) chips.append(chip(matchType));
  if (program) chips.append(chip(program));
  if (fieldTag) chips.append(chip(`:${fieldTag}:`, 'cr-chip-tag'));
  body.append(chips);
  if (screenedValue) body.append(h('div', 'small muted', `Screened value: ${screenedValue}`));
  const scoreBox = h('div', 'cr-score');
  const bar = h('div', 'cr-bar');
  const fill = h('span');
  fill.style.width = `${score == null ? 0 : Math.max(0, Math.min(100, Number(score)))}%`;
  bar.append(fill);
  scoreBox.append(h('span', 'cr-score-value', score == null ? 'No score' : `${Number(score).toFixed(score % 1 ? 1 : 0)}%`), bar);
  summary.append(avatar, body, scoreBox);
  card.append(summary);
  if (raw !== undefined) {
    const pre = tech(h('pre', 'response-output mt-2'));
    pre.textContent = typeof raw === 'string' ? raw : JSON.stringify(raw, null, 2);
    card.append(pre);
    if (window.ScreeningResults?.readableFields) card.append(window.ScreeningResults.readableFields(raw));
  }
  return card;
}

async function renderCounterpartyBic(container, rawMessage, messageDetails = null) {
  const section = h('section', 'cr-bic-summary');
  section.append(h('h3', 'cr-subhead', 'Counterparty bank'));
  const content = h('div', 'small muted', 'Checking the BIC directory…');
  section.append(content);
  container.append(section);
  try {
    const headers = { ...(await csrfHeader()), 'Content-Type': 'application/json' };
    let result = await api('/api/mt-bic-detect', {
      method: 'POST', headers, body: JSON.stringify({ raw_message: rawMessage }),
    }, 'case-result');
    let item = (result.items || [])[0];
    if (!item && messageDetails) {
      const inbound = /^(INBOUND|I)$/i.test(messageDetails.direction || '');
      const code = inbound ? messageDetails.receiver_bic : messageDetails.sender_bic;
      if (code) {
        const clean = String(code).replace(/[^A-Z0-9]/gi, '').toUpperCase();
        const address = clean.length === 8 ? `${clean}XXXX` : clean.length === 11 ? `${clean.slice(0, 8)}X${clean.slice(8)}` : clean;
        const fallback = inbound ? `{2:I103${address}N}` : `{1:F01${address}}`;
        result = await api('/api/mt-bic-detect', {
          method: 'POST', headers, body: JSON.stringify({ raw_message: fallback }),
        }, 'case-result');
        item = (result.items || [])[0];
      }
    }
    content.replaceChildren();
    if (!item) {
      content.textContent = 'No counterparty BIC was found in the message header.';
      return;
    }
    const row = h('div', `cr-bic-row ${item.found ? 'found' : 'missing'}`);
    const code = h('strong', 'font-monospace', item.bic_code);
    const badge = h('span', item.found ? 'badge text-bg-success' : item.lookup_status === 'unavailable'
      ? 'badge text-bg-secondary' : 'badge text-bg-warning', item.found
        ? item.match_type === 'bic8' ? 'Institution matched by BIC8' : 'Found in directory'
        : item.lookup_status === 'unavailable' ? 'Directory unavailable' : 'Not in directory');
    row.append(code, badge);
    const name = h('div', 'fw-semibold mt-2', item.found ? item.institution_name || 'Institution name unavailable' : '');
    const country = h('div', 'small muted', item.found ? item.country_name || item.iso_country || 'Country not listed'
      : item.lookup_status === 'unavailable' ? 'The BIC directory could not be checked.' : 'No matching counterparty record exists in the loaded directory.');
    content.append(row, name, country);
  } catch (error) {
    content.className = 'small text-danger';
    content.textContent = `Could not load counterparty BIC details: ${error.message}`;
  }
}

function sortedStoredDetections(results) {
  return (results || []).flatMap(result => (result.detections || []).map(item => ({ item, status: result.screening_status })))
    .sort((a, b) => Number(b.item.match_score ?? -1) - Number(a.item.match_score ?? -1));
}

// One screening result = one detection (the screened value); its alerts are listed one by one.
function detectionOptions(result, detections) {
  const details = result.screening_details || {};
  const first = (detections || [])[0] || {};
  const tag = first.field_tag && first.field_tag !== 'UNMAPPED' ? `Field :${first.field_tag}:` : null;
  return {
    value: details.request_body?.name || first.original_value || '',
    source: tag,
    status: result.screening_status,
    alerts: window.ScreeningResults.alertsFromStored(detections),
    note: details.error && techView() ? details.error : null,
  };
}

function renderStoredDetections(container, results) {
  container.classList.add('alert-view');
  const ordered = [...(results || [])].sort((a, b) =>
    (b.screening_status === 'HIT') - (a.screening_status === 'HIT') || Number(b.maximum_score ?? -1) - Number(a.maximum_score ?? -1));
  if (!ordered.length) {
    container.append(emptyState('No screening detections were recorded.', 'clear'));
    return;
  }
  for (const result of ordered) {
    window.ScreeningResults.renderDetection(container, {
      ...detectionOptions(result, result.detections), collapsible: true, open: result.screening_status === 'HIT',
    });
  }
}

// ---------- AML API source ----------
function renderApiResult(caseId, result) {
  const section = $('api-section');
  section.classList.remove('d-none');
  $('api-title').textContent = `Case ${caseId}`;
  let body = result.body;
  if (body && typeof body === 'object' && typeof body.result === 'string') {
    try { body = { ...body, result: JSON.parse(body.result) }; } catch (_) { /* keep original */ }
  }
  state.lastApiBody = body;
  const helpers = window.ScreeningResults;
  const records = (helpers.findRecords(body) || []).filter(record => record && typeof record === 'object');
  const scored = records.map((record, index) => ({ record, score: helpers.getScore(record), name: helpers.getLabel(record, index) }));
  const looksLikeDetections = scored.some(item => item.score != null);
  const items = looksLikeDetections ? scored : [];
  const max = items.reduce((best, item) => (item.score != null && item.score > best ? item.score : best), -1);
  const status = !result.success ? 'ERROR' : items.length ? 'HIT' : 'CLEAR';
  const badge = $('api-status');
  badge.replaceWith(Object.assign(statusBadge(status), { id: 'api-status' }));

  const summary = $('api-summary');
  summary.replaceChildren();
  summary.append(
    scoreRing(max < 0 ? null : max, 'lg'),
    summaryStat('Detections', items.length),
    tech(summaryStat('HTTP status', result.status_code)),
    tech(summaryStat('Response type', result.summary?.response_type || '—')),
  );
  const alerts = $('api-alerts');
  alerts.replaceChildren();
  alerts.append(h('div', `alert ${status === 'HIT' ? 'alert-warning' : status === 'ERROR' ? 'alert-danger' : 'alert-success'} py-2 small`,
    status === 'HIT'
      ? `${items.length} potential match${items.length === 1 ? '' : 'es'} found. Review the highest scores and evidence first.`
      : status === 'ERROR' ? 'The AML API lookup failed. Resolve the error before making a decision.' : 'No screening detections were returned for this case.'));
  const bicDetails = $('api-bic-details');
  bicDetails.replaceChildren();
  const rawMessage = findRawSwiftMessage(body);
  if (rawMessage) renderCounterpartyBic(bicDetails, rawMessage);
  renderApiDetections($('detection-sort').value);
  $('response-headers').textContent = JSON.stringify(result.headers || {}, null, 2);
  $('response-body').textContent = typeof body === 'string' ? body : JSON.stringify(body, null, 2);
}

function findRawSwiftMessage(value, depth = 0) {
  if (!value || depth > 7) return null;
  if (typeof value === 'string') return /\{1:[A-Z0-9]{8,12}/.test(value) && /\{2:[IO][0-9]{3}/.test(value) ? value : null;
  if (Array.isArray(value)) {
    for (const item of value) { const found = findRawSwiftMessage(item, depth + 1); if (found) return found; }
    return null;
  }
  if (typeof value !== 'object') return null;
  for (const [key, item] of Object.entries(value)) {
    if (/raw.?message|swift.?message|fin.?message/i.test(key)) {
      const found = findRawSwiftMessage(item, depth + 1);
      if (found) return found;
    }
  }
  for (const item of Object.values(value)) { const found = findRawSwiftMessage(item, depth + 1); if (found) return found; }
  return null;
}

function renderApiDetections(sortMode) {
  const root = $('api-detections');
  root.replaceChildren();
  const helpers = window.ScreeningResults;
  const records = (helpers.findRecords(state.lastApiBody) || []).filter(record => record && typeof record === 'object');
  let items = records.map((record, index) => ({ record, score: helpers.getScore(record), name: helpers.getLabel(record, index) }));
  // Only treat records as detections when the response carries match scores.
  if (!items.some(item => item.score != null)) items = [];
  if (sortMode === 'name') items.sort((a, b) => a.name.localeCompare(b.name));
  else items.sort((a, b) => (b.score ?? -1) - (a.score ?? -1));
  root.classList.add('alert-view');
  window.ScreeningResults.renderDetection(root, {
    value: $('api-title').textContent || null, source: 'AML API case',
    status: items.length ? 'HIT' : 'CLEAR', sortMode,
    alerts: items.map(item => window.ScreeningResults.normalizeAlert(item.record, { name: item.name, score: item.score })),
  });
}

function summaryStat(label, value) {
  const box = h('div', 'cr-stat');
  box.append(h('span', 'cr-stat-label', label), h('strong', 'cr-stat-value', value ?? '—'));
  return box;
}

function emptyState(text, tone = '') {
  const box = h('div', `ds-state ds-state--empty cx-empty ${tone}`);
  box.append(h('p', 'ds-state__text', text));
  return box;
}

async function searchApi(caseId) {
  if (!caseId) { $('api-section').classList.add('d-none'); return; }
  if (state.config?.screening_api_mode === 'alternative' && !state.connected) {
    throw new Error('AML API lookup needs the primary AML connection.');
  }
  const result = await api('/api/aml/case-result', {
    method: 'POST', headers: { ...(await csrfHeader()), 'Content-Type': 'application/json' },
    body: JSON.stringify({ case_id: caseId })
  }, 'case-result');
  renderApiResult(caseId, result);
}

// ---------- Database source ----------
function activeFilter() {
  if (state.duplicates) return 'dup';
  return { HIT: 'hit', CLEAR: 'clear', ERROR: 'error' }[state.status] || 'all';
}

function updateKpis(totals, duplicateTotal) {
  const all = Object.values(totals || {}).reduce((sum, value) => sum + value, 0);
  $('kpi-all').textContent = all;
  $('kpi-hit').textContent = totals?.HIT || 0;
  $('kpi-clear').textContent = totals?.CLEAR || 0;
  $('kpi-error').textContent = totals?.ERROR || 0;
  $('kpi-dup').textContent = duplicateTotal ?? 0;
  const counts = { all, hit: totals?.HIT || 0, clear: totals?.CLEAR || 0, error: totals?.ERROR || 0, dup: duplicateTotal || 0 };
  document.querySelectorAll('.cx-filter').forEach(button => {
    const share = all ? Math.round((counts[button.dataset.filter] || 0) / all * 100) : 0;
    button.style.setProperty('--share', `${button.dataset.filter === 'all' ? 100 : share}%`);
    button.title = button.dataset.filter === 'all' ? '' : `${share}% of all results`;
  });
  const current = activeFilter();
  document.querySelectorAll('.cx-filter').forEach(button => {
    const on = button.dataset.filter === current;
    button.classList.toggle('active', on);
    button.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
}

function resultHeadline(item) {
  const count = Number(item.total_detections ?? 0);
  if (item.screening_status === 'HIT') return count ? `${count} possible match${count === 1 ? '' : 'es'} to review` : 'Possible match to review';
  if (item.screening_status === 'ERROR') return 'Screening did not finish';
  return 'No matches found';
}

/** One worklist row: status · payment · route · score · time. Opens the result drawer. */
function resultRow(item) {
  const dup = item.duplicate_check;
  const status = String(item.screening_status || '').toLowerCase();
  const row = h('button', `cx-row cr-result-${status}${dup?.is_duplicate ? ' is-duplicate' : ''}`);
  row.type = 'button';
  const reference = item.message_reference || `Message #${item.message_id}`;
  row.setAttribute('aria-label', `${STATUS_WORDS[String(item.screening_status || '').toUpperCase()] || item.screening_status}: `
    + `${reference}, ${resultHeadline(item)}. Open details.`);

  const statusCell = h('span', 'cx-cell cx-cell-status');
  statusCell.append(statusBadge(item.screening_status));
  const flag = duplicateFlag(dup);
  if (flag) statusCell.append(flag);

  const main = h('span', 'cx-cell cx-cell-main');
  main.append(h('strong', 'cx-result-ref', reference),
    h('span', 'cx-result-sub', item.screened_value ? `“${item.screened_value}” · ${resultHeadline(item)}` : resultHeadline(item)));
  const route = h('span', 'cx-cell-route');
  route.append(h('span', 'cr-type', item.message_type || 'MT'));
  if (item.sender_bic) {
    route.append(h('span', 'cx-route', `${item.sender_bic} → ${item.receiver_bic || '?'}`));
    route.title = `${item.sender_bic} → ${item.receiver_bic || '?'}${item.uetr ? ` · UETR ${item.uetr}` : ''}`;
  }
  main.append(route);

  const score = h('span', 'cx-cell cx-cell-score num');
  score.append(scoreMeter(item.maximum_score));

  const when = h('span', 'cx-cell cx-cell-time num');
  const time = document.createElement('time');
  time.dateTime = item.screened_at || '';
  time.textContent = shortDate(item.screened_at);
  time.title = formatDate(item.screened_at);
  when.append(time, h('small', 'muted', `#${item.result_id}`));

  row.append(statusCell, main, score, when);
  row.addEventListener('click', () => openResult(item.result_id));
  return row;
}

/** Match score as a bar + number (comparable down a column), coloured by band. */
function scoreMeter(score) {
  const pct = score == null ? null : Math.max(0, Math.min(100, Number(score)));
  const meter = h('span', `cx-score cr-level-${scoreLevel(score)}`);
  meter.style.setProperty('--pct', `${pct ?? 0}%`);
  meter.title = pct == null ? 'No score' : `Highest match score ${pct}`;
  meter.append(h('span', 'cx-score-bar'), h('span', 'cx-score-value', pct == null ? '–' : String(Math.round(pct))));
  return meter;
}

/** "10:07" for today, otherwise "30 Nov, 17:42". */
function shortDate(value) {
  const date = new Date(value);
  if (!value || Number.isNaN(date.getTime())) return '';
  const today = new Date();
  const sameDay = date.toDateString() === today.toDateString();
  return sameDay ? date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    : date.toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
}

const BANKBI_STATE = {
  WAITING_SEND: ['on-hold', 'Waiting to be sent to BankBI'],
  UNDER_REVIEW: ['on-hold', 'Under review in BankBI'],
  NOT_FOUND: ['on-hold', 'Not found in BankBI yet'],
  CHECK_FAILED: ['error', 'BankBI check failed'],
};

/** One line saying where a held message stands in BankBI (the decision is taken there). */
function bankbiLine(record, bankbi) {
  const line = h('div', 'cr-result-meta mt-2');
  if (record.decision_source === 'MANUAL') {
    line.append(chip('Not sent to BankBI (no possible match) · manual decision'));
    return line;
  }
  const [tone, label] = BANKBI_STATE[record.bankbi_state] || ['unknown', 'Checking BankBI…'];
  const pill = h('span', `cr-status cr-status-${tone}`, label);
  if (record.bankbi_error) pill.title = record.bankbi_error;
  line.append(pill);
  if (record.bankbi_cus_num) line.append(chip(`CUS_NUM ${record.bankbi_cus_num}`));
  if (record.bankbi_final_status != null) line.append(chip(`FINAL_STATUS ${record.bankbi_final_status}`));
  if (record.bankbi_checked_at) line.append(chip(`Checked ${formatDate(new Date(record.bankbi_checked_at * 1000).toISOString())}`));
  if (bankbi) line.append(h('small', 'muted', `Block = ${bankbi.block_status} · Release = ${bankbi.release_status}`));
  return line;
}

/** Audit list: held messages that were released or blocked, who decided and why. */
function renderDecided(decided) {
  const list = $('sftp-decided-list');
  if (!list) return;
  list.replaceChildren();
  if (!decided.length) {
    list.append(emptyState('No held message has been decided yet.'));
    return;
  }
  for (const record of decided) {
    const card = h('article', 'cr-result');
    const main = h('div', 'cr-result-main');
    const top = h('div', 'cr-result-top');
    const released = record.review_action === 'RELEASE';
    top.append(h('span', `cr-status cr-status-${released ? 'clear' : 'hit'}`, released ? 'Released' : 'Blocked'),
      h('span', 'cr-type', record.message_type || 'SWIFT'), h('strong', '', record.filename || 'Message'));
    const by = record.decided_by === 'BankBI'
      ? `Decided in BankBI · FINAL_STATUS ${record.bankbi_final_status ?? '?'}`
      : `Decided manually by ${record.decided_by || 'a user'}`;
    main.append(top, h('div', 'cr-result-value', `${by} · routed to ${record.dest_path || '?'}`));
    const meta = h('div', 'cr-result-meta');
    if (record.reviewed_at) meta.append(chip(formatDate(new Date(record.reviewed_at * 1000).toISOString())));
    if (record.bankbi_cus_num) meta.append(chip(`CUS_NUM ${record.bankbi_cus_num}`));
    if (record.message_id != null) meta.append(chip(`Database message #${record.message_id}`));
    main.append(meta);
    card.append(main);
    list.append(card);
  }
}

async function checkBankbiNow(button) {
  button.disabled = true;
  try {
    const result = await api('/api/sftp/review-queue/check', {
      method: 'POST', headers: { ...(await csrfHeader()), 'Content-Type': 'application/json' }, body: '{}',
    }, 'sftp');
    const text = result.skipped || `Checked ${result.checked}: ${result.released} released, ${result.blocked} blocked, ${result.waiting} still waiting.`;
    showMessage(result.errors?.length ? `${text} ${result.errors[0]}` : text, !result.errors?.length);
    await loadSftpReviewQueue();
  } catch (error) { showMessage(error.message); }
  button.disabled = false;
}

async function loadSftpReviewQueue() {
  const list = $('sftp-review-list');
  try {
    const data = await api('/api/sftp/review-queue', {}, 'sftp');
    const records = data.records || [];
    $('sftp-review-count').textContent = `${records.length} on hold`;
    renderDecided(data.decided || []);
    list.replaceChildren();
    if (!records.length) {
      list.append(emptyState('No message is on hold.', 'clear'));
      return;
    }
    for (const record of records) {
      const card = h('article', 'cr-result');
      const main = h('div', 'cr-result-main');
      const top = h('div', 'cr-result-top');
      top.append(statusBadge('ON HOLD'));
      const holdFlag = duplicateFlag(record.duplicate_check);
      if (holdFlag) top.append(holdFlag);
      const riskFlag = countryFlag(record.country_check);
      if (riskFlag) top.append(riskFlag);
      top.append(h('span', 'cr-type', record.message_type || 'SWIFT'), h('strong', '', record.filename || 'Message'));
      main.append(top, h('div', 'cr-result-value', record.summary || 'Potential sanctions match held for review.'));
      if (record.message_id != null) main.append(chip(`Database message #${record.message_id}`));
      main.append(bankbiLine(record, data.bankbi));
      const report = h('details', 'mt-2');
      report.append(h('summary', 'small fw-semibold', 'Review matches, duplicate check and counterparty bank'));
      const review = h('div', 'mt-3');
      const technical = tech(h('details', 'mt-3'));
      technical.append(h('summary', 'small fw-semibold', 'Original message and technical details'));
      const raw = h('pre', 'response-output mt-2');
      raw.textContent = record.message_id == null ? 'This held message has no database message ID.' : 'Technical details will load with the review summary.';
      technical.append(raw);
      let databaseRecordLoaded = false;
      let reviewActionButtons = [];
      report.addEventListener('toggle', async () => {
        if (!report.open || databaseRecordLoaded || record.message_id == null) return;
        raw.textContent = 'Loading the saved message and screening results…';
        try {
          const stored = await api(`/api/mt-messages/${encodeURIComponent(record.message_id)}`, {}, 'database');
          const screeningResults = stored.screening_results || [];
          review.replaceChildren();
          const detections = sortedStoredDetections(screeningResults);
          const hitCount = detections.length;
          review.append(h('div', `alert ${hitCount ? 'alert-warning' : 'alert-success'} py-2 small`, hitCount
            ? `${hitCount} potential match${hitCount === 1 ? '' : 'es'} found. The decision is taken in BankBI; the details are shown here for viewing and audit.`
            : 'No screening detections were recorded for this message.'));
          const countryBox = countryPanel(record.country_check);
          if (countryBox) review.append(countryBox);
          review.append(duplicatePanel(record.message_id, record.duplicate_check));
          if (stored.message?.raw_message) await renderCounterpartyBic(review, stored.message.raw_message, stored.message);
          review.append(h('h3', 'cr-subhead', 'Detections · alerts listed one by one'));
          const detectionList = h('div', 'cr-detections');
          renderStoredDetections(detectionList, screeningResults);
          review.append(detectionList);
          raw.textContent = JSON.stringify({
            message: stored.message,
            parsed_fields: stored.fields,
            screening_results: screeningResults,
            history: stored.history,
          }, null, 2);
          report.querySelector('summary').textContent = `Review details · ${hitCount} detection(s)`;
          databaseRecordLoaded = true;
          reviewActionButtons.forEach(button => { button.disabled = false; button.removeAttribute('title'); });
        } catch (error) {
          review.replaceChildren(h('div', 'alert alert-danger py-2 small', `Could not load review details: ${error.message}`));
          raw.textContent = `Could not retrieve the saved message from PostgreSQL: ${error.message}`;
        }
      });
      report.append(review, technical);
      main.append(report);
      // Messages with a possible match are released or blocked from BankBI (FINAL_STATUS):
      // no buttons here. Only messages held without a match keep the manual decision.
      if (record.decision_source !== 'MANUAL') {
        card.append(main);
        list.append(card);
        continue;
      }
      const actions = h('div', 'd-flex flex-wrap gap-2 mt-3');
      actions.dataset.requires = 'cases.decide';
      const release = h('button', 'btn btn-success btn-sm', 'Release to core');
      const block = h('button', 'btn btn-danger btn-sm', 'Block message');
      reviewActionButtons = [release, block];
      for (const button of reviewActionButtons) {
        button.disabled = true;
        button.title = 'Open and load the review details before taking action.';
      }
      for (const [button, action] of [[release, 'release'], [block, 'block']]) {
        button.type = 'button';
        button.addEventListener('click', async () => {
          button.disabled = true;
          try {
            const result = await api(`/api/sftp/review/${encodeURIComponent(record.id)}`, {
              method: 'POST', headers: { ...(await csrfHeader()), 'Content-Type': 'application/json' },
              body: JSON.stringify({ action }),
            }, 'sftp');
            showMessage(`Message ${action === 'release' ? 'released' : 'blocked'} and routed to ${result.record.dest_path}.`, true);
            await loadSftpReviewQueue();
          } catch (error) { showMessage(error.message); button.disabled = false; }
        });
      }
      actions.append(release, block);
      main.append(actions);
      card.append(main);
      list.append(card);
    }
  } catch (error) {
    list.replaceChildren(emptyState(`Could not load SFTP review queue: ${error.message}`));
  }
}

async function searchDatabase(append = false) {
  if (!append) state.offset = 0;
  const params = new URLSearchParams({ q: state.query, status: state.status, limit: PAGE_SIZE, offset: state.offset });
  if (state.duplicates) params.set('duplicates', 'true');
  const data = await api(`/api/screening-results?${params}`, {}, 'database');
  updateKpis(data.totals, data.duplicate_total);
  const list = $('db-list');
  if (!append) { list.replaceChildren(); state.items = []; }
  state.items.push(...data.items);
  state.total = data.total;
  for (const item of data.items) list.append(resultRow(item));
  if (!list.children.length) {
    list.append(emptyState(state.duplicates ? 'No possible duplicate payments found.'
      : state.query ? `No results match “${state.query}”. Try a shorter reference or clear the search.`
        : 'No screening results are stored yet.', state.duplicates ? 'clear' : ''));
  }
  state.offset += data.items.length;
  const filterName = { hit: 'Possible matches', dup: 'Possible duplicate payments', clear: 'Clear results', error: 'Failed screenings' }[activeFilter()];
  $('db-title').textContent = state.query ? `Results for “${state.query}”` : filterName || 'Recent screening results';
  $('db-count').textContent = `Showing ${Math.min(state.offset, data.total)} of ${data.total}`;
  $('load-more').classList.toggle('d-none', state.offset >= data.total);
  window.CaseLayouts?.render(append);
}

// ---------- Result drawer ----------
// In the Split view layout the drawer is docked in the page: no overlay, no scroll lock, never closed.
const drawerDocked = () => $('drawer').classList.contains('is-docked');
function openDrawer() {
  $('drawer').classList.add('open'); $('drawer').setAttribute('aria-hidden', 'false');
  if (!drawerDocked()) document.body.classList.add('cr-no-scroll');
}
function closeDrawer() {
  if (drawerDocked()) return;
  $('drawer').classList.remove('open'); $('drawer').setAttribute('aria-hidden', 'true'); document.body.classList.remove('cr-no-scroll');
}
document.querySelectorAll('[data-close]').forEach(node => node.addEventListener('click', closeDrawer));
document.addEventListener('keydown', event => { if (event.key === 'Escape') closeDrawer(); });

async function openResult(resultId) {
  const body = $('drawer-body');
  body.replaceChildren(emptyState('Loading result…'));
  $('drawer-title').textContent = `Result #${resultId}`;
  openDrawer();
  try {
    const data = await api(`/api/screening-results/${resultId}`, {}, 'database');
    renderDrawer(data);
  } catch (error) {
    body.replaceChildren(emptyState(error.message));
  }
}

function renderDrawer({ result, message, detections, history }) {
  const details = result.screening_details || {};
  const request = details.request_body || {};
  $('drawer-eyebrow').textContent = techView()
    ? `${message?.message_type || 'MT'} · ${result.screening_profile === 'alternative' ? 'ALTERNATIVE API' : 'PRIMARY AML'}`
    : `${message?.message_type || 'SWIFT'} · SCREENING RESULT`;
  $('drawer-title').textContent = message?.message_reference || `Result #${result.result_id}`;
  const body = $('drawer-body');
  body.replaceChildren();

  const hero = h('div', `cr-drawer-hero cr-result-${String(result.screening_status).toLowerCase()}`);
  const heroText = h('div');
  const badges = h('div', 'cx-hero-badges');
  badges.append(statusBadge(result.screening_status));
  const flag = duplicateFlag(details.duplicate_check);
  if (flag) badges.append(flag);
  heroText.append(badges, h('div', 'cr-drawer-value', request.name || 'Screened value not recorded'),
    h('div', 'small muted', `Screened ${formatDate(result.screened_at)} · reference ${result.screening_reference || '—'}`));
  hero.append(scoreRing(result.maximum_score, 'lg'), heroText);
  body.append(hero);

  const stats = h('div', 'cr-summary');
  stats.append(summaryStat('Detections', result.total_detections ?? detections.length),
    summaryStat('Minimum score', request.minimumNameScore ?? '—'),
    tech(summaryStat('HTTP status', details.http_status ?? '—')),
    summaryStat('Message status', message?.message_status || '—'));
  body.append(stats);

  if (details.error) {
    body.append(tech(h('div', 'alert alert-danger py-2 small', details.error)));
    const plain = h('div', 'alert alert-danger py-2 small', 'Screening did not complete for this value, so it has not been checked. Ask your administrator to re-run it.');
    plain.dataset.nontech = '';
    body.append(plain);
  }
  const detectedCount = detections.length;
  body.append(nextStep(result.screening_status, detectedCount, details.duplicate_check));

  body.append(h('h3', 'cr-subhead', 'Duplicate payment check'));
  body.append(duplicatePanel(message?.message_id ?? result.message_id, details.duplicate_check));

  body.append(h('h3', 'cr-subhead', 'Detection · alerts listed one by one'));
  const list = h('div', 'cr-detections alert-view');
  window.ScreeningResults.renderDetection(list, detectionOptions(result, detections));
  body.append(list);
  if (message?.raw_message) renderCounterpartyBic(body, message.raw_message, message);

  if (message) {
    body.append(h('h3', 'cr-subhead', 'Message'));
    const grid = h('dl', 'cr-meta-grid');
    for (const [label, value] of [['Message ID', message.message_id], ['Type', message.message_type], ['Direction', message.direction],
      ['Sender', message.sender_bic], ['Receiver', message.receiver_bic], ['UETR', message.uetr]]) {
      grid.append(h('dt', '', label), h('dd', '', value ?? '—'));
    }
    body.append(grid);
  }

  if (history?.length) {
    body.append(h('h3', 'cr-subhead', 'History'));
    const timeline = h('ol', 'cr-timeline');
    for (const event of history) {
      const li = h('li', `cr-tl-${String(event.new_status || '').toLowerCase()}`);
      li.append(h('strong', '', event.event_type.replaceAll('_', ' ').toLowerCase()), h('span', 'small muted', formatDate(event.event_at)));
      if (event.description) li.append(h('div', 'small', event.description));
      timeline.append(li);
    }
    body.append(timeline);
  }

  body.append(tech(h('h3', 'cr-subhead', 'Technical details')));
  body.append(jsonBlock('Request sent', request), jsonBlock('API response', details.response ?? null));
  if (message?.raw_message) body.append(jsonBlock('Original SWIFT message', message.raw_message, false));
}

// ---------- Search orchestration ----------
async function runSearch(append = false) {
  hideMessage();
  state.query = $('case-id').value.trim();
  const mode = source();
  $('db-section').classList.toggle('d-none', mode === 'api');
  $('kpi-row').classList.toggle('d-none', mode === 'api');
  if (mode === 'db') $('api-section').classList.add('d-none');
  const button = $('case-button');
  button.disabled = true;
  const errors = [];
  const tasks = [];
  if (mode !== 'db') {
    if (!state.query) { if (mode === 'api') errors.push('Enter a case ID to look it up in the AML API.'); $('api-section').classList.add('d-none'); }
    else tasks.push(searchApi(state.query).catch(error => { $('api-section').classList.add('d-none'); errors.push(`AML API: ${error.message}`); }));
  }
  if (mode !== 'api') tasks.push(searchDatabase(append).catch(error => {
    $('db-list').replaceChildren(emptyState(error.message));
    errors.push(`Database: ${error.message}`);
  }));
  await Promise.all(tasks);
  if (errors.length) showMessage(errors.join(' · '));
  button.disabled = false;
}

$('case-form').addEventListener('submit', event => { event.preventDefault(); runSearch(); });
document.querySelectorAll('input[name="source"]').forEach(input => input.addEventListener('change', () => runSearch()));
document.querySelectorAll('.cx-filter').forEach(button => button.addEventListener('click', () => {
  state.status = button.dataset.status;
  state.duplicates = button.dataset.filter === 'dup';
  searchDatabase().catch(error => showMessage(error.message));
}));
$('case-id').addEventListener('input', () => { $('case-clear').hidden = !$('case-id').value; });
$('case-clear').addEventListener('click', () => {
  $('case-id').value = '';
  $('case-clear').hidden = true;
  runSearch();
  $('case-id').focus();
});
$('load-more').addEventListener('click', () => { searchDatabase(true).catch(error => showMessage(error.message)); });
$('detection-sort').addEventListener('change', event => { if (state.lastApiBody !== null) renderApiDetections(event.target.value); });

// ---------- Connection ----------
async function authenticate(force = false) {
  const button = $('connection-button');
  const status = $('connection-status');
  const dot = $('connection-dot');
  button.disabled = true;
  status.textContent = 'Connecting to database…';
  dot.className = 'connection-dot';
  try {
    const db = await api('/api/database/status');
    if (!db.connected) {
      state.connected = false;
      status.textContent = 'PostgreSQL disconnected';
      dot.className = 'connection-dot offline';
      $('connection-detail').textContent = db.error || 'Could not connect to PostgreSQL. Check config/app_config.json.';
      return false;
    }
    state.connected = true;
    status.textContent = 'PostgreSQL connected';
    dot.className = 'connection-dot online';
    $('connection-detail').textContent = `${db.database} on ${db.host}:${db.port}`;
    return true;
  } catch (error) {
    state.connected = false;
    status.textContent = 'Database disconnected';
    dot.className = 'connection-dot offline';
    $('connection-detail').textContent = error.message;
    return false;
  } finally { button.disabled = false; }
}

$('connection-button').addEventListener('click', async () => { if (await authenticate(true)) runSearch(); });

const caseLogoutBtn = $('case-logout');
if (caseLogoutBtn) {
  caseLogoutBtn.addEventListener('click', async () => {
    try {
      await api('/api/auth/logout', { method: 'POST', headers: await csrfHeader() }, 'logout');
      location.assign('/login?signed_out=1');
    } catch (error) { showMessage(error.message); }
  });
}

(async () => {
  const params = new URLSearchParams(location.search);
  if (params.get('case')) { $('case-id').value = params.get('case'); $('case-clear').hidden = false; }
  if (params.get('filter') === 'duplicates') state.duplicates = true;
  await authenticate();
  $('sftp-bankbi-check')?.addEventListener('click', event => checkBankbiNow(event.currentTarget));
  await Promise.all([loadSftpReviewQueue(), runSearch()]);
})();

// Design style picker in the page header (the same setting as the sidebar).
document.addEventListener('DOMContentLoaded', () => {
  const slot = document.getElementById('cx-design-slot');
  if (slot && window.SwiftUI?.designControl) slot.append(window.SwiftUI.designControl('Design style'));
});

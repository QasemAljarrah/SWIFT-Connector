'use strict';
// =============================================================================
// Reports: pick a report, generate it, then print / save as PDF / export.
// Every report has the same shape (see backend/reports.py), so one renderer
// handles all of them. Data is only ever written with textContent.
// =============================================================================

const $ = id => document.getElementById(id);
const state = { reports: [], selected: null, current: null };
const ICON_PATHS = {
  activity: '<path d="M3 3v18h18"/><path d="M7 15l4-4 3 3 5-6"/>',
  decisions: '<path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/>',
  countries: '<circle cx="12" cy="12" r="10"/><path d="M2 12h20"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>',
  duplicates: '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
  configuration: '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/>',
};
const icon = id => `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON_PATHS[id] || ICON_PATHS.activity}</svg>`;
const LEVEL_WORDS = { risk: 'Action needed', warn: 'Review', info: 'Note', ok: 'OK' };

async function api(path) {
  const response = await fetch(path, { credentials: 'same-origin', headers: { 'X-UI-Action': 'reports' } });
  let data = {};
  try { data = await response.json(); } catch (_) { /* empty body */ }
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map(item => item.msg).join('; ') : data.detail;
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return data;
}

function h(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function showMessage(text) {
  const box = $('report-message');
  box.textContent = text;
  box.className = 'alert alert-danger mt-3 mb-0';
}
function hideMessage() { $('report-message').className = 'alert d-none mt-3 mb-0'; }

function isoDate(date) {
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 10);
}
function formatDateTime(value) {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}
function formatDay(value) {
  if (!value) return '';
  const date = new Date(`${value}T00:00:00`);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
}
/** Table cells: ISO timestamps and dates read better localised. */
function cellText(value) {
  if (value === null || value === undefined || value === '') return '—';
  const text = String(value);
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(text)) return formatDateTime(text);
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return formatDay(text);
  return text;
}

// ---------- catalog ----------
function renderCatalog() {
  const root = $('report-catalog');
  root.replaceChildren();
  for (const report of state.reports) {
    const card = h('button', 'rp-card');
    card.type = 'button';
    card.setAttribute('role', 'radio');
    card.dataset.id = report.id;
    const badge = h('span', 'rp-card-icon');
    badge.innerHTML = icon(report.id);
    const text = h('span', 'rp-card-text');
    text.append(h('strong', '', report.title), h('span', '', report.description));
    card.append(badge, text);
    card.addEventListener('click', () => selectReport(report.id));
    root.append(card);
  }
}

function selectReport(id) {
  state.selected = state.reports.find(report => report.id === id) || state.reports[0];
  document.querySelectorAll('.rp-card').forEach(card => {
    const on = card.dataset.id === state.selected.id;
    card.classList.toggle('active', on);
    card.setAttribute('aria-checked', on ? 'true' : 'false');
  });
  $('period-controls').hidden = !state.selected.period;
  $('no-period').hidden = state.selected.period;
  $('generate').textContent = 'Generate report';
  try { localStorage.setItem('swift_report', state.selected.id); } catch (_) { /* storage blocked */ }
}

function setPeriod(days, month = false) {
  const today = new Date();
  const from = month ? new Date(today.getFullYear(), today.getMonth(), 1) : new Date(today.getTime() - (days - 1) * 86400000);
  $('date-from').value = isoDate(from);
  $('date-to').value = isoDate(today);
  document.querySelectorAll('.rp-preset').forEach(button => {
    button.classList.toggle('active', month ? button.dataset.month === '1' : Number(button.dataset.days) === days);
  });
}

// ---------- report rendering ----------
function renderReport(report) {
  const out = $('report-output');
  out.replaceChildren();
  const doc = h('article', 'rp-doc info-card');

  // Toolbar (hidden when printing)
  const toolbar = h('div', 'rp-toolbar');
  toolbar.append(h('span', 'rp-toolbar-label', 'Export'));
  for (const [label, handler, primary] of [['Print / Save as PDF', () => window.print(), true],
    ['Download CSV', () => downloadCsv(report)], ['Download JSON', () => downloadJson(report)]]) {
    const button = h('button', `btn btn-sm ${primary ? 'btn-primary' : 'btn-outline-secondary'}`, label);
    button.type = 'button';
    button.addEventListener('click', handler);
    toolbar.append(button);
  }
  doc.append(toolbar);

  // Document header: company, classification, title, report details
  const stamp = new Date(report.generated_at);
  const pad = n => String(n).padStart(2, '0');
  const number = `RPT-${stamp.getFullYear()}${pad(stamp.getMonth() + 1)}${pad(stamp.getDate())}-${pad(stamp.getHours())}${pad(stamp.getMinutes())}-${report.id.toUpperCase().slice(0, 4)}`;
  const head = h('header', 'rp-doc-head');
  const top = h('div', 'rp-doc-top');
  const logo = h('img', 'rp-doc-logo');
  logo.src = '/static/img/logo-full.png';
  logo.alt = 'PIO TECH Solutions · SWIFT Connector';
  top.append(logo, h('span', 'rp-doc-class', 'Confidential · internal use'));
  head.append(top, h('h2', 'rp-doc-title', report.title), h('p', 'rp-doc-sub', report.subtitle));
  const meta = h('dl', 'rp-doc-meta');
  const metaItems = [['Report no.', number], ['Generated by', report.generated_by], ['Generated on', formatDateTime(report.generated_at)]];
  if (report.period) metaItems.splice(1, 0, ['Period', `${formatDay(report.period.from)} – ${formatDay(report.period.to)}`]);
  for (const [label, value] of metaItems) {
    const item = h('div');
    item.append(h('dt', '', label), h('dd', '', value));
    meta.append(item);
  }
  head.append(meta);
  doc.append(head);
  let sectionNo = 0;
  const sectionTitle = text => h('h3', 'rp-section-title', `${++sectionNo}. ${text}`);

  // Summary tiles
  if (report.summary?.length) {
    const block = h('section', 'rp-section');
    block.append(sectionTitle('Key figures'));
    const tiles = h('div', 'rp-tiles');
    for (const tile of report.summary) {
      const box = h('div', `rp-tile tone-${tile.tone || 'neutral'}`);
      box.append(h('span', 'rp-tile-label', tile.label), h('strong', 'rp-tile-value', tile.value));
      if (tile.hint) box.append(h('span', 'rp-tile-hint', tile.hint));
      tiles.append(box);
    }
    block.append(tiles);
    doc.append(block);
  }

  // Findings
  if (report.findings?.length) {
    const block = h('section', 'rp-section');
    block.append(sectionTitle('Findings'));
    const order = { risk: 0, warn: 1, info: 2, ok: 3 };
    const list = h('ul', 'rp-findings');
    for (const finding of [...report.findings].sort((a, b) => (order[a.level] ?? 9) - (order[b.level] ?? 9))) {
      const li = h('li', `level-${finding.level}`);
      li.append(h('span', 'rp-finding-level', LEVEL_WORDS[finding.level] || finding.level), h('span', '', finding.text));
      list.append(li);
    }
    block.append(list);
    doc.append(block);
  }

  // Sections
  for (const section of report.sections || []) {
    const block = h('section', 'rp-section');
    block.id = `section-${section.id}`;
    block.append(sectionTitle(section.title));
    if (section.description) block.append(h('p', 'rp-section-desc', section.description));
    if (section.kind === 'kv') {
      const grid = h('dl', 'rp-kv');
      for (const item of section.items || []) {
        if (item.label === 'Note' && (item.value === '—' || !item.value)) continue;
        const row = h('div');
        row.append(h('dt', '', item.label), h('dd', '', cellText(item.value)));
        grid.append(row);
      }
      block.append(grid);
    } else if (!section.rows?.length) {
      block.append(h('div', 'rp-empty-small', section.empty || 'Nothing to show.'));
    } else {
      const wrap = h('div', 'rp-table-wrap');
      const tableEl = h('table', 'rp-table');
      const thead = h('thead');
      const headRow = h('tr');
      for (const column of section.columns) headRow.append(h('th', '', column));
      thead.append(headRow);
      const tbody = h('tbody');
      for (const row of section.rows) {
        const tr = h('tr');
        row.forEach((value, index) => {
          const td = h('td', typeof value === 'number' ? 'num' : '', cellText(value));
          td.dataset.label = section.columns[index];
          tr.append(td);
        });
        tbody.append(tr);
      }
      tableEl.append(thead, tbody);
      wrap.append(tableEl);
      block.append(wrap);
    }
    doc.append(block);
  }

  // Sign-off and footer
  const sign = h('section', 'rp-signoff');
  for (const role of ['Prepared by', 'Reviewed by', 'Date']) {
    const box = h('div', 'rp-sign');
    box.append(h('span', 'rp-sign-line'), h('span', 'rp-sign-label', role));
    sign.append(box);
  }
  doc.append(sign);
  doc.append(h('footer', 'rp-doc-foot', `${number} · ${report.title} · Confidential · SWIFT Screening Connector`));
  out.append(doc);
  doc.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

// ---------- export ----------
function fileName(report, ext) {
  const stamp = report.period ? `${report.period.from}_to_${report.period.to}` : report.generated_at.slice(0, 10);
  return `swift-${report.id}-report_${stamp}.${ext}`;
}

function download(name, content, type) {
  const blob = new Blob([content], { type });
  const url = URL.createObjectURL(blob);
  const link = h('a');
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function csvCell(value) {
  const text = value === null || value === undefined ? '' : String(value);
  // Prefix formula-like values so spreadsheets do not execute them.
  const safe = /^[=+\-@\t\r]/.test(text) ? `'${text}` : text;
  return /[",\n\r]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
}

function downloadCsv(report) {
  const lines = [];
  const row = cells => lines.push(cells.map(csvCell).join(','));
  row([`${report.title} report`]);
  if (report.period) row(['Period', report.period.from, report.period.to]);
  row(['Generated', report.generated_at]);
  row(['Generated by', report.generated_by]);
  lines.push('');
  row(['Summary']);
  for (const tile of report.summary || []) row([tile.label, tile.value, tile.hint || '']);
  lines.push('');
  row(['Findings']);
  for (const finding of report.findings || []) row([LEVEL_WORDS[finding.level] || finding.level, finding.text]);
  for (const section of report.sections || []) {
    lines.push('');
    row([section.title]);
    if (section.kind === 'kv') {
      for (const item of section.items || []) row([item.label, item.value]);
    } else {
      row(section.columns);
      for (const cells of section.rows || []) row(cells);
    }
  }
  // BOM so Excel opens UTF-8 (arrows, accents) correctly.
  download(fileName(report, 'csv'), `﻿${lines.join('\r\n')}`, 'text/csv;charset=utf-8');
}

function downloadJson(report) {
  download(fileName(report, 'json'), JSON.stringify(report, null, 2), 'application/json');
}

// ---------- generate ----------
async function generate(event) {
  event?.preventDefault();
  if (!state.selected) return;
  hideMessage();
  const button = $('generate');
  button.disabled = true;
  const label = button.textContent;
  button.textContent = 'Generating…';
  $('report-output').replaceChildren(h('div', 'rp-placeholder rp-loading', 'Building the report…'));
  try {
    const params = new URLSearchParams();
    if (state.selected.period) {
      if (!$('date-from').value || !$('date-to').value) throw new Error('Choose a start and end date.');
      params.set('date_from', $('date-from').value);
      params.set('date_to', $('date-to').value);
    }
    const query = params.toString();
    state.current = await api(`/api/reports/${encodeURIComponent(state.selected.id)}${query ? `?${query}` : ''}`);
    renderReport(state.current);
  } catch (error) {
    $('report-output').replaceChildren(h('div', 'rp-placeholder', 'The report could not be generated.'));
    showMessage(error.message);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

$('report-form').addEventListener('submit', generate);
document.querySelectorAll('.rp-preset').forEach(button => button.addEventListener('click', () => {
  setPeriod(Number(button.dataset.days) || 0, button.dataset.month === '1');
}));
['date-from', 'date-to'].forEach(id => $(id).addEventListener('change', () => {
  document.querySelectorAll('.rp-preset').forEach(button => button.classList.remove('active'));
}));

(async () => {
  setPeriod(30);
  try {
    state.reports = (await api('/api/reports')).reports;
    renderCatalog();
    let remembered = null;
    try { remembered = localStorage.getItem('swift_report'); } catch (_) { /* storage blocked */ }
    const params = new URLSearchParams(location.search);
    const wanted = params.get('report') || remembered || 'configuration';
    selectReport(state.reports.some(report => report.id === wanted) ? wanted : state.reports[0].id);
    // Bookmarkable links: /reports?report=activity&from=2026-11-01&to=2026-11-21&run=1
    if (/^\d{4}-\d{2}-\d{2}$/.test(params.get('from') || '')) $('date-from').value = params.get('from');
    if (/^\d{4}-\d{2}-\d{2}$/.test(params.get('to') || '')) $('date-to').value = params.get('to');
    if (params.get('run') === '1') generate();
  } catch (error) {
    $('report-catalog').replaceChildren(h('div', 'rp-empty-small', `Could not load the report list: ${error.message}`));
  }
})();

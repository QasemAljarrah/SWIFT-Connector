'use strict';
// =============================================================================
// Reports: pick a report, generate it, then print / save as PDF / export.
// Every report has the same shape (see backend/reports.py), so one renderer
// handles all of them. Data is only ever written with textContent.
// =============================================================================

const $ = id => document.getElementById(id);
const state = { reports: [], selected: null, current: null };
const ICONS = { configuration: '⚙', activity: '▤', duplicates: '⧉' };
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
    card.append(h('span', 'rp-card-icon', ICONS[report.id] || '▦'));
    const text = h('span', 'rp-card-text');
    text.append(h('strong', '', report.title), h('span', '', report.description));
    card.append(text, h('span', 'rp-card-tag', report.period ? 'Date range' : 'Current settings'));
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
  // Lower-case the first word unless it is an acronym ("SWIFT configuration" stays as is).
  const name = state.selected.title.replace(/^([A-Z][a-z]+)/, word => word.toLowerCase());
  $('generate').textContent = `Generate ${name} report`;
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

  // Title block
  const head = h('header', 'rp-doc-head');
  const brand = h('div', 'rp-doc-brand');
  brand.append(h('span', 'brand-mark small-mark', 'S'), h('span', '', 'SWIFT Screening Connector'));
  head.append(brand, h('h2', 'rp-doc-title', `${report.title} report`), h('p', 'rp-doc-sub', report.subtitle));
  const meta = h('dl', 'rp-doc-meta');
  const metaItems = [['Generated', formatDateTime(report.generated_at)], ['Generated by', report.generated_by]];
  if (report.period) metaItems.unshift(['Period', `${formatDay(report.period.from)} – ${formatDay(report.period.to)}`]);
  for (const [label, value] of metaItems) {
    const item = h('div');
    item.append(h('dt', '', label), h('dd', '', value));
    meta.append(item);
  }
  head.append(meta);
  doc.append(head);

  // Summary tiles
  if (report.summary?.length) {
    const tiles = h('div', 'rp-tiles');
    for (const tile of report.summary) {
      const box = h('div', `rp-tile tone-${tile.tone || 'neutral'}`);
      box.append(h('span', 'rp-tile-label', tile.label), h('strong', 'rp-tile-value', tile.value));
      if (tile.hint) box.append(h('span', 'rp-tile-hint', tile.hint));
      tiles.append(box);
    }
    doc.append(tiles);
  }

  // Findings
  if (report.findings?.length) {
    const block = h('section', 'rp-section');
    block.append(h('h3', 'rp-section-title', 'Findings'));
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
    block.append(h('h3', 'rp-section-title', section.title));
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

  doc.append(h('footer', 'rp-doc-foot',
    `${report.title} report · generated ${formatDateTime(report.generated_at)} · passwords and keys are never included.`));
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

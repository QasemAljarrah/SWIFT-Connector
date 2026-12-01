'use strict';
// =============================================================================
// Case results · page layouts (structures) over the same data.
//   workbench  metric cards, result list, on-hold queue beside it (case-result.js)
//   split      list on the left, the selected result's details docked on the right
//   table      full-width spreadsheet with sortable columns
//   board      kanban columns by status
//   timeline   results grouped by day on a time rail
//   triage     one result at a time, previous / next, keyboard shortcuts
// Renders from state.items (filled by searchDatabase in case-result.js) and opens
// details with openResult(). Uses h, statusBadge, duplicateFlag, scoreMeter,
// scoreRing, shortDate, formatDate, resultHeadline and emptyState from there.
// =============================================================================
(() => {
  const ICONS = {
    workbench: '<rect x="3" y="3" width="18" height="5" rx="1"/><rect x="3" y="11" width="12" height="10" rx="1"/><rect x="17" y="11" width="4" height="10" rx="1"/>',
    split: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M10 3v18M3 9h7M3 15h7"/>',
    table: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M3 15h18M9 3v18M15 3v18"/>',
    board: '<rect x="3" y="3" width="5" height="18" rx="1"/><rect x="10" y="3" width="5" height="12" rx="1"/><rect x="17" y="3" width="4" height="8" rx="1"/>',
    timeline: '<path d="M6 3v18"/><circle cx="6" cy="7" r="2"/><circle cx="6" cy="17" r="2"/><path d="M11 7h9M11 17h9"/>',
    triage: '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="m10 9 3 3-3 3"/>',
  };
  const LAYOUTS = [
    ['workbench', 'Workbench', 'Overview: list with the on-hold queue beside it'],
    ['split', 'Split view', 'List on the left, details on the right'],
    ['table', 'Table', 'Cases in pages of 10 or 20, choose the columns, open a case under its row'],
    ['board', 'Board', 'Columns by status'],
    ['timeline', 'Timeline', 'Grouped by day on a time rail'],
    ['triage', 'Triage', 'One result at a time (← → or J K)'],
  ];
  const KEY = 'swift_cr_layout';
  const main = document.querySelector('.cx-v2');
  const view = document.getElementById('cx-view');
  const drawer = document.getElementById('drawer');
  if (!main || !view || !drawer) return;

  let layout = LAYOUTS.some(([id]) => id === localStorage.getItem(KEY)) ? localStorage.getItem(KEY) : 'workbench';
  let sort = { key: 'screened_at', dir: 'descending' };
  let selectedId = null;       // split view
  let triageIndex = 0;

  const items = () => state.items || [];
  const ref = item => item.message_reference || `Message #${item.message_id}`;
  const statusOf = item => String(item.screening_status || '').toUpperCase();

  function svg(name, size = 16) {
    return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]}</svg>`;
  }

  // ── Switcher ──────────────────────────────────────────────────────────────
  function buildSwitcher() {
    const slot = document.getElementById('cx-layout-slot');
    const group = h('div', 'cx-layouts');
    group.setAttribute('role', 'radiogroup');
    group.setAttribute('aria-label', 'Page layout');
    group.append(h('span', 'cx-layouts-label', 'Layout'));
    for (const [id, name, help] of LAYOUTS) {
      const button = h('button', 'cx-layout-btn');
      button.type = 'button';
      button.dataset.layout = id;
      button.setAttribute('role', 'radio');
      button.title = help;
      button.innerHTML = svg(id);
      button.append(h('span', '', name));
      button.addEventListener('click', () => setLayout(id));
      group.append(button);
    }
    group.addEventListener('keydown', event => {
      if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
      const ids = LAYOUTS.map(([id]) => id);
      const next = ids[(ids.indexOf(layout) + (event.key === 'ArrowRight' ? 1 : ids.length - 1)) % ids.length];
      setLayout(next);
      group.querySelector(`[data-layout="${next}"]`).focus();
      event.preventDefault();
    });
    slot.append(group);
  }

  function setLayout(id) {
    const wasTable = layout === 'table' && state.paging;
    layout = id;
    if (id === 'table' && !state.paging) {
      state.paging = { page: 0, size: tablePrefs.page_size, sort: '', dir: 'desc' };
      loadTablePrefs();
      if (started) searchDatabase(false).catch(error => showMessage(error.message));
    } else if (id !== 'table' && wasTable) {
      closeCase();
      state.paging = null;
      searchDatabase(false).catch(error => showMessage(error.message));
    }
    localStorage.setItem(KEY, id);
    main.dataset.layout = id;
    document.querySelectorAll('.cx-layout-btn').forEach(button => {
      const on = button.dataset.layout === id;
      button.setAttribute('aria-checked', String(on));
      button.tabIndex = on ? 0 : -1;
    });
    dockDrawer(id === 'split');
    render();
  }

  // Split view: the drawer lives in the right pane instead of sliding over the page.
  function dockDrawer(docked) {
    if (docked) {
      drawer.classList.add('is-docked');
      drawer.removeAttribute('role');
      document.body.classList.remove('cr-no-scroll');
    } else if (drawer.classList.contains('is-docked')) {
      drawer.classList.remove('is-docked', 'open');
      drawer.setAttribute('role', 'dialog');
      drawer.setAttribute('aria-hidden', 'true');
      document.body.append(drawer);
    }
  }

  // ── Rendering ─────────────────────────────────────────────────────────────
  function render() {
    closeCase();
    if (layout === 'workbench') { view.hidden = true; view.replaceChildren(); return; }
    view.hidden = false;
    view.replaceChildren();
    if (!items().length) {
      view.append(emptyState(state.query ? `No results match “${state.query}”.` : 'No screening results to show for this filter.'));
      if (layout === 'split') dockInto(view);
      return;
    }
    ({ split: renderSplit, table: renderTable, board: renderBoard, timeline: renderTimeline, triage: renderTriage })[layout]();
  }

  function dockInto(container) { container.append(drawer); }

  function compactCard(item, className = 'cx-card') {
    const card = h('button', `${className} cr-result-${statusOf(item).toLowerCase()}${item.duplicate_check?.is_duplicate ? ' is-duplicate' : ''}`);
    card.type = 'button';
    card.dataset.id = item.result_id;
    const top = h('span', 'cx-card-top');
    top.append(statusBadge(item.screening_status));
    const flag = duplicateFlag(item.duplicate_check);
    if (flag) top.append(flag);
    top.append(scoreMeter(item.maximum_score));
    card.append(top, h('strong', 'cx-card-ref', ref(item)),
      h('span', 'cx-card-sub', item.screened_value ? `“${item.screened_value}”` : resultHeadline(item)));
    const foot = h('span', 'cx-card-foot');
    foot.append(h('span', 'cr-type', item.message_type || 'MT'), h('span', 'cx-card-time', shortDate(item.screened_at)));
    card.append(foot);
    card.setAttribute('aria-label', `${statusOf(item)} ${ref(item)}: ${resultHeadline(item)}. Open details.`);
    return card;
  }

  // Split view ------------------------------------------------------------------
  function renderSplit() {
    const list = h('div', 'cx-split-list');
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', 'Screening results');
    const pane = h('div', 'cx-split-detail');
    for (const item of items()) {
      const row = compactCard(item, 'cx-split-item');
      row.setAttribute('role', 'option');
      row.addEventListener('click', () => select(item.result_id));
      list.append(row);
    }
    list.addEventListener('keydown', event => {
      if (!['ArrowDown', 'ArrowUp'].includes(event.key)) return;
      const rows = [...list.children];
      const at = rows.findIndex(row => row.dataset.id === String(selectedId));
      const next = rows[Math.max(0, Math.min(rows.length - 1, at + (event.key === 'ArrowDown' ? 1 : -1)))];
      if (next) { next.focus(); select(Number(next.dataset.id)); }
      event.preventDefault();
    });
    view.append(list, pane);
    dockInto(pane);
    const keep = items().some(item => item.result_id === selectedId);
    select(keep ? selectedId : items()[0].result_id);

    function select(id) {
      selectedId = id;
      list.querySelectorAll('.cx-split-item').forEach(row => {
        const on = row.dataset.id === String(id);
        row.setAttribute('aria-selected', String(on));
        row.tabIndex = on ? 0 : -1;
      });
      openResult(id);
    }
  }

  // Table -----------------------------------------------------------------------
  // One server page at a time (10 or 20 rows), sorted on the server, columns chosen
  // per user (/api/me/preferences/case-table). A case opens in a row under its own row.
  const CASE_STATES = {
    RECEIVED: ['neutral', 'Received'], PENDING: ['neutral', 'Pending'], SCREENING: ['info', 'Screening'],
    HIT: ['danger', 'Possible match'], ON_HOLD: ['warning', 'On hold'], HELD: ['warning', 'On hold'],
    BLOCKED: ['danger', 'Blocked'], REJECTED: ['danger', 'Rejected'], RELEASED: ['success', 'Released'],
    CLEAN: ['success', 'Clear'], CLEAR: ['success', 'Clear'], DELIVERED: ['success', 'Delivered'],
    ERROR: ['warning', 'Error'], SCREENING_ERROR: ['warning', 'Screening error'],
  };
  function caseState(value) {
    const key = String(value || '').toUpperCase();
    const [tone, label] = CASE_STATES[key] || ['neutral', key ? key.toLowerCase().replace(/_/g, ' ').replace(/^./, c => c.toUpperCase()) : 'Unknown'];
    return h('span', `ds-status ds-status--${tone}`, label);
  }
  const directionWord = value => ({ INBOUND: 'Inbound', OUTBOUND: 'Outbound' })[String(value || '').toUpperCase()] || (value || '—');

  // id: [label, sort key or '', kind, cell(item)]
  const TABLE_COLUMNS = {
    status: ['Result', 'status', 'text', item => {
      const cell = h('span', 'cx-cell-pills');
      cell.append(statusBadge(item.screening_status));
      const flag = duplicateFlag(item.duplicate_check);
      if (flag) cell.append(flag);
      return cell;
    }],
    case_state: ['Case state', 'case_state', 'text', item => caseState(item.message_status)],
    reference: ['Payment reference', 'reference', 'text', item => h('strong', 'cx-ref', ref(item))],
    name: ['Screened name', 'name', 'text', item => h('span', 'cx-clip', item.screened_value || '—')],
    type: ['Type', 'type', 'text', item => h('span', 'cr-type', item.message_type || '—')],
    direction: ['Direction', 'direction', 'text', item => document.createTextNode(directionWord(item.direction))],
    sender: ['Sender bank', 'sender', 'text', item => h('span', 'cx-mono', item.sender_bic || '—')],
    receiver: ['Receiver bank', 'receiver', 'text', item => h('span', 'cx-mono', item.receiver_bic || '—')],
    matches: ['Matches', 'matches', 'num', item => document.createTextNode(String(item.total_detections ?? 0))],
    score: ['Score', 'score', 'num', item => scoreMeter(item.maximum_score)],
    screened_at: ['Screened', 'screened_at', 'num', item => {
      const time = document.createElement('time');
      time.dateTime = item.screened_at || '';
      time.textContent = shortDate(item.screened_at);
      time.title = formatDate(item.screened_at);
      return time;
    }],
    case_reference: ['Case reference', 'case_reference', 'text', item => h('span', 'cx-mono', item.screening_reference || '—')],
    uetr: ['UETR', '', 'text', item => h('span', 'cx-mono cx-clip', item.uetr || '—')],
    result_id: ['Result #', 'result_id', 'num', item => document.createTextNode(`#${item.result_id}`)],
  };
  const DEFAULT_COLUMNS = ['status', 'case_state', 'reference', 'name', 'sender', 'receiver', 'score', 'screened_at'];
  let tablePrefs = { columns: [...DEFAULT_COLUMNS], page_size: 10 };
  let tablePrefsLoaded = false;
  let openCaseId = null;

  async function loadTablePrefs() {
    if (tablePrefsLoaded) return;
    tablePrefsLoaded = true;
    try {
      const value = (await api('/api/me/preferences/case-table', {}, 'case-result')).value || {};
      tablePrefs = { columns: (value.columns || DEFAULT_COLUMNS).filter(id => TABLE_COLUMNS[id]), page_size: value.page_size || 10 };
    } catch (_) { /* defaults */ }
    if (layout === 'table' && state.paging && state.paging.size !== tablePrefs.page_size) {
      state.paging.size = tablePrefs.page_size;
      searchDatabase(false).catch(error => showMessage(error.message));
    } else if (layout === 'table') render();
  }

  async function saveTablePrefs() {
    try {
      await api('/api/me/preferences/case-table', {
        method: 'PUT', headers: { ...(await csrfHeader()), 'Content-Type': 'application/json' },
        body: JSON.stringify(tablePrefs),
      }, 'case-result');
    } catch (error) { window.SwiftUI?.toast?.(`Your table settings could not be saved: ${error.message}`, 'error'); }
  }

  function goToPage(page) {
    closeCase();
    state.paging.page = page;
    searchDatabase(false, true).then(() => view.querySelector('.cx-table')?.focus()).catch(error => showMessage(error.message));
  }

  function pager(position) {
    const { page, size, total = state.total } = state.paging;
    const pages = Math.max(1, Math.ceil(total / size));
    const nav = h('nav', `cx-pager cx-pager-${position}`);
    nav.setAttribute('aria-label', position === 'top' ? 'Table pages' : 'Table pages (bottom)');
    const from = total ? page * size + 1 : 0;
    const to = Math.min(total, (page + 1) * size);
    nav.append(h('span', 'cx-pager-range ds-num', `${from}–${to} of ${total}`));
    const buttons = h('span', 'cx-pager-buttons');
    const make = (label, aria, target, disabled) => {
      const button = h('button', 'btn btn-outline-secondary btn-sm', label);
      button.type = 'button';
      button.setAttribute('aria-label', aria);
      button.disabled = disabled;
      button.addEventListener('click', () => goToPage(target));
      return button;
    };
    buttons.append(make('«', 'First page', 0, page === 0), make('‹ Previous', 'Previous page', page - 1, page === 0),
      h('span', 'cx-pager-page ds-num', `Page ${page + 1} of ${pages}`),
      make('Next ›', 'Next page', page + 1, page >= pages - 1), make('»', 'Last page', pages - 1, page >= pages - 1));
    nav.append(buttons);
    return nav;
  }

  function tableTools() {
    const tools = h('div', 'cx-table-tools');
    // Rows per page
    const sizeLabel = h('label', 'cx-tool');
    sizeLabel.append(h('span', '', 'Rows per page'));
    const size = h('select', 'form-select form-select-sm');
    for (const value of [10, 20]) size.add(new Option(String(value), String(value)));
    size.value = String(state.paging.size);
    size.addEventListener('change', () => {
      tablePrefs.page_size = Number(size.value);
      state.paging.size = tablePrefs.page_size;
      saveTablePrefs();
      closeCase();
      searchDatabase(false).catch(error => showMessage(error.message));
    });
    sizeLabel.append(size);
    // Columns menu
    const menu = h('details', 'cx-addfilter cx-columns');
    const summary = h('summary', 'btn btn-outline-secondary btn-sm');
    summary.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16M15 4v16"/></svg>';
    summary.append(h('span', '', `Columns (${tablePrefs.columns.length})`));
    const list = h('fieldset', 'cx-addfilter-list cx-columns-list');
    list.append(h('legend', 'visually-hidden', 'Columns to show'));
    for (const [id, [label]] of Object.entries(TABLE_COLUMNS)) {
      const option = h('label', 'cx-column-option');
      const box = h('input', 'form-check-input');
      box.type = 'checkbox';
      box.checked = tablePrefs.columns.includes(id);
      box.disabled = box.checked && tablePrefs.columns.length === 1;     // keep at least one column
      box.addEventListener('change', () => {
        tablePrefs.columns = box.checked
          ? Object.keys(TABLE_COLUMNS).filter(key => key === id || tablePrefs.columns.includes(key))
          : tablePrefs.columns.filter(key => key !== id);
        saveTablePrefs();
        render();
        view.querySelector('.cx-columns').open = true;
        view.querySelector(`.cx-columns input[data-column="${id}"]`)?.focus();
      });
      box.dataset.column = id;
      option.append(box, h('span', '', label));
      list.append(option);
    }
    const reset = h('button', 'cx-addfilter-reset', 'Reset to the default columns');
    reset.type = 'button';
    reset.addEventListener('click', () => { tablePrefs.columns = [...DEFAULT_COLUMNS]; saveTablePrefs(); render(); });
    list.append(reset);
    menu.addEventListener('keydown', event => { if (event.key === 'Escape') { menu.open = false; summary.focus(); } });
    menu.append(summary, list);
    tools.append(sizeLabel, menu, pager('top'));
    return tools;
  }

  function renderTable() {
    const columns = tablePrefs.columns.filter(id => TABLE_COLUMNS[id]);
    view.append(tableTools());
    const wrap = h('div', 'cx-table-wrap');
    const table = h('table', 'cx-table');
    table.tabIndex = -1;
    table.append(h('caption', 'visually-hidden', 'Screening cases. Select a row to open the case under it; column headers sort all cases.'));
    const head = h('thead');
    const headRow = h('tr');
    const expandHead = h('th', 'cx-col-expand');
    expandHead.scope = 'col';
    expandHead.append(h('span', 'visually-hidden', 'Open'));
    headRow.append(expandHead);
    for (const id of columns) {
      const [label, sortKey, kind] = TABLE_COLUMNS[id];
      const th = h('th', kind === 'num' ? 'num' : '');
      th.scope = 'col';
      if (sortKey) {
        const active = state.paging.sort === sortKey;
        th.setAttribute('aria-sort', active ? (state.paging.dir === 'asc' ? 'ascending' : 'descending') : 'none');
        const button = h('button', 'ds-sort', label);
        button.type = 'button';
        button.addEventListener('click', () => {
          state.paging.dir = active && state.paging.dir === 'desc' ? 'asc' : 'desc';
          state.paging.sort = sortKey;
          closeCase();
          searchDatabase(false).then(() => view.querySelector(`th[aria-sort]:not([aria-sort="none"]) .ds-sort`)?.focus())
            .catch(error => showMessage(error.message));
        });
        th.append(button);
      } else th.textContent = label;
      headRow.append(th);
    }
    head.append(headRow);
    const body = h('tbody');
    for (const item of items()) {
      const row = h('tr', `cx-case-row cr-result-${statusOf(item).toLowerCase()}`);
      row.dataset.id = item.result_id;
      const toggleCell = h('td', 'cx-col-expand');
      const toggle = h('button', 'cx-expand-btn');
      toggle.type = 'button';
      toggle.setAttribute('aria-expanded', 'false');
      toggle.setAttribute('aria-controls', `cx-case-${item.result_id}`);
      toggle.setAttribute('aria-label', `Open case ${ref(item)}`);
      toggle.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>';
      toggle.addEventListener('click', event => { event.stopPropagation(); toggleCase(item, row); });
      toggleCell.append(toggle);
      row.append(toggleCell);
      for (const id of columns) {
        const [, , kind, cell] = TABLE_COLUMNS[id];
        const td = h('td', kind === 'num' ? 'num' : '');
        td.append(cell(item));
        row.append(td);
      }
      row.addEventListener('click', () => toggleCase(item, row));
      body.append(row);
    }
    table.append(head, body);
    wrap.append(table);
    view.append(wrap, pager('bottom'));
  }

  // Opens one case under its row (the case details are docked there); closes any other.
  function toggleCase(item, row) {
    const opening = openCaseId !== item.result_id;
    closeCase();
    if (!opening) { row.querySelector('.cx-expand-btn')?.focus(); return; }
    openCaseId = item.result_id;
    row.classList.add('is-open');
    row.querySelector('.cx-expand-btn').setAttribute('aria-expanded', 'true');
    const detailRow = h('tr', 'cx-case-detail');
    detailRow.id = `cx-case-${item.result_id}`;
    const cell = h('td');
    cell.colSpan = row.children.length;
    const box = h('div', 'cx-case-box');
    const bar = h('div', 'cx-case-bar');
    bar.append(h('strong', '', `Case ${ref(item)}`));
    const hide = h('button', 'btn btn-outline-secondary btn-sm', 'Close case');
    hide.type = 'button';
    hide.addEventListener('click', () => { closeCase(); row.querySelector('.cx-expand-btn')?.focus(); });
    bar.append(hide);
    box.append(bar);
    cell.append(box);
    detailRow.append(cell);
    row.after(detailRow);
    dockDrawer(true);
    box.append(drawer);
    openResult(item.result_id);
    detailRow.scrollIntoView({ block: 'nearest', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  }

  function closeCase() {
    if (openCaseId == null) return;
    view.querySelector('.cx-case-detail')?.remove();
    view.querySelectorAll('.cx-case-row.is-open').forEach(row => {
      row.classList.remove('is-open');
      row.querySelector('.cx-expand-btn')?.setAttribute('aria-expanded', 'false');
    });
    openCaseId = null;
    dockDrawer(false);
  }

  // Board -----------------------------------------------------------------------
  function renderBoard() {
    const columns = [
      ['hit', 'Possible matches', item => statusOf(item) === 'HIT'],
      ['dup', 'Possible duplicates', item => statusOf(item) !== 'HIT' && item.duplicate_check?.is_duplicate],
      ['error', 'Failed', item => statusOf(item) === 'ERROR' && !item.duplicate_check?.is_duplicate],
      ['clear', 'Clear', item => statusOf(item) === 'CLEAR' && !item.duplicate_check?.is_duplicate],
    ];
    const board = h('div', 'cx-board');
    for (const [tone, title, test] of columns) {
      const matching = items().filter(test);
      const column = h('section', `cx-board-col tone-${tone}`);
      column.setAttribute('aria-label', `${title}: ${matching.length}`);
      const head = h('header', 'cx-board-head');
      head.append(h('h3', '', title), h('span', 'cx-board-count ds-num', String(matching.length)));
      const list = h('div', 'cx-board-list');
      for (const item of matching) {
        const card = compactCard(item);
        card.addEventListener('click', () => openResult(item.result_id));
        list.append(card);
      }
      if (!matching.length) list.append(h('p', 'cx-board-empty', 'Nothing here'));
      column.append(head, list);
      board.append(column);
    }
    view.append(board);
  }

  // Timeline --------------------------------------------------------------------
  function dayLabel(date) {
    const today = new Date();
    const yesterday = new Date(today); yesterday.setDate(today.getDate() - 1);
    if (date.toDateString() === today.toDateString()) return 'Today';
    if (date.toDateString() === yesterday.toDateString()) return 'Yesterday';
    return date.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
  }

  function renderTimeline() {
    const groups = new Map();
    for (const item of [...items()].sort((a, b) => String(b.screened_at).localeCompare(String(a.screened_at)))) {
      const date = new Date(item.screened_at);
      const label = Number.isNaN(date.getTime()) ? 'Unknown date' : dayLabel(date);
      if (!groups.has(label)) groups.set(label, []);
      groups.get(label).push(item);
    }
    const wrap = h('div', 'cx-timeline');
    for (const [label, group] of groups) {
      const section = h('section', 'cx-tl-day');
      section.append(h('h3', 'cx-tl-label', `${label} · ${group.length}`));
      const list = h('ol', 'cx-tl-list');
      for (const item of group) {
        const li = h('li', `cx-tl-item cr-result-${statusOf(item).toLowerCase()}`);
        const time = document.createElement('time');
        time.className = 'cx-tl-time';
        time.dateTime = item.screened_at || '';
        time.textContent = new Date(item.screened_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
        const marker = h('span', 'cx-tl-marker');
        marker.setAttribute('aria-hidden', 'true');
        const card = compactCard(item);
        card.addEventListener('click', () => openResult(item.result_id));
        li.append(time, marker, card);
        list.append(li);
      }
      section.append(list);
      wrap.append(section);
    }
    view.append(wrap);
  }

  // Triage ----------------------------------------------------------------------
  function renderTriage() {
    triageIndex = Math.max(0, Math.min(triageIndex, items().length - 1));
    const item = items()[triageIndex];
    const card = h('article', `cx-triage cr-result-${statusOf(item).toLowerCase()}`);
    card.setAttribute('aria-live', 'polite');
    const top = h('div', 'cx-triage-top');
    top.append(statusBadge(item.screening_status));
    const flag = duplicateFlag(item.duplicate_check);
    if (flag) top.append(flag);
    top.append(h('span', 'cr-type', item.message_type || 'MT'), h('span', 'cx-triage-pos ds-num', `${triageIndex + 1} of ${state.total || items().length}`));
    const body = h('div', 'cx-triage-body');
    const text = h('div', 'cx-triage-text');
    text.append(h('h2', 'cx-triage-ref', ref(item)),
      h('p', 'cx-triage-name', item.screened_value ? `“${item.screened_value}”` : 'Screened value not recorded'),
      h('p', 'cx-triage-headline', resultHeadline(item)));
    const facts = h('dl', 'cx-triage-facts');
    for (const [label, value] of [['Sender', item.sender_bic], ['Receiver', item.receiver_bic], ['UETR', item.uetr],
      ['Screened', formatDate(item.screened_at)], ['Minimum score', item.minimum_score], ['Result', `#${item.result_id}`]]) {
      facts.append(h('dt', '', label), h('dd', '', value ?? '—'));
    }
    text.append(facts);
    body.append(scoreRing(item.maximum_score, 'lg'), text);
    const nav = h('div', 'cx-triage-nav');
    const prev = h('button', 'btn btn-outline-secondary', '← Previous');
    prev.type = 'button';
    prev.disabled = triageIndex === 0;
    prev.addEventListener('click', () => move(-1));
    const open = h('button', 'btn btn-primary', 'Open full details');
    open.type = 'button';
    open.addEventListener('click', () => openResult(item.result_id));
    const next = h('button', 'btn btn-outline-secondary', 'Next →');
    next.type = 'button';
    const more = state.offset < state.total;
    next.disabled = triageIndex >= items().length - 1 && !more;
    next.addEventListener('click', () => move(1));
    nav.append(prev, open, next);
    card.append(top, body, nav, h('p', 'cx-triage-keys', 'Keyboard: ← → or J K to move · Enter to open details'));
    view.append(card);
  }

  async function move(step) {
    if (step > 0 && triageIndex >= items().length - 1 && state.offset < state.total) {
      await searchDatabase(true);          // load the next page, then continue
    }
    triageIndex = Math.max(0, Math.min(items().length - 1, triageIndex + step));
    render();
    view.querySelector('.cx-triage-nav .btn-primary')?.focus();
  }

  document.addEventListener('keydown', event => {
    if (layout !== 'triage' || event.target.closest('input, textarea, select, [contenteditable]') || document.getElementById('drawer').classList.contains('open')) return;
    if (event.key === 'ArrowRight' || event.key.toLowerCase() === 'j') { move(1); event.preventDefault(); }
    if (event.key === 'ArrowLeft' || event.key.toLowerCase() === 'k') { move(-1); event.preventDefault(); }
    if (event.key === 'Enter' && event.target === document.body) { openResult(items()[triageIndex].result_id); }
  });

  window.CaseLayouts = {
    render(append = false) {
      if (!append) triageIndex = 0;
      render();
    },
  };
  buildSwitcher();
  let started = false;          // the page's first search is started by case-result.js
  setLayout(layout);
  started = true;
})();

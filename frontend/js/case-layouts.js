'use strict';
// =============================================================================
// Case results · page layouts (structures) over the same data.
//   table      pages of 10 / 20, chosen columns, a case opens under its own row
//   board      kanban columns by case status
//   timeline   results grouped by day on a time rail
//   triage     one result at a time, previous / next, keyboard shortcuts
// Renders from state.items (filled by searchDatabase in case-result.js) and opens
// details with openResult(). Uses h, statusBadge, duplicateFlag, scoreMeter,
// scoreRing, shortDate, formatDate, resultHeadline and emptyState from there.
// =============================================================================
(() => {
  const ICONS = {
    table: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M3 15h18M9 3v18M15 3v18"/>',
    board: '<rect x="3" y="3" width="5" height="18" rx="1"/><rect x="10" y="3" width="5" height="12" rx="1"/><rect x="17" y="3" width="4" height="8" rx="1"/>',
    timeline: '<path d="M6 3v18"/><circle cx="6" cy="7" r="2"/><circle cx="6" cy="17" r="2"/><path d="M11 7h9M11 17h9"/>',
    triage: '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="m10 9 3 3-3 3"/>',
  };
  const LAYOUTS = [
    ['table', 'Table', 'Cases in pages of 10 or 20, choose the columns, open a case under its row'],
    ['board', 'Board', 'Columns by case status'],
    ['timeline', 'Timeline', 'Grouped by day on a time rail'],
    ['triage', 'Triage', 'One case at a time (← → or J K)'],
  ];
  const KEY = 'swift_cr_layout';
  const main = document.querySelector('.cx-v2');
  const view = document.getElementById('cx-view');
  const drawer = document.getElementById('drawer');
  if (!main || !view || !drawer) return;

  let layout = LAYOUTS.some(([id]) => id === localStorage.getItem(KEY)) ? localStorage.getItem(KEY) : 'table';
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
    dockDrawer(false);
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
    document.querySelector('#db-section .cx-panel-head .cx-table-tools')?.remove();
    view.hidden = false;
    view.replaceChildren();
    if (!items().length) {
      view.append(emptyState(state.query ? `No results match “${state.query}”.` : 'No screening results to show for this filter.'));
      return;
    }
    ({ table: renderTable, board: renderBoard, timeline: renderTimeline, triage: renderTriage })[layout]();
  }

  function dockInto(container) { container.append(drawer); }

  function compactCard(item, className = 'cx-card') {
    const card = h('button', `${className} cr-result-${statusOf(item).toLowerCase()}${item.duplicate_check?.is_duplicate ? ' is-duplicate' : ''}`);
    card.type = 'button';
    card.dataset.id = item.result_id;
    const top = h('span', 'cx-card-top');
    top.append(caseStatusPill(item));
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

  // Table -----------------------------------------------------------------------
  // One server page at a time (10 or 20 rows), sorted on the server, columns chosen
  // per user (/api/me/preferences/case-table). A case opens in a row under its own row.
  // One case status: decision (released / blocked), hold queue, then the screening result.
  const CASE_STATUS = {
    POSSIBLE_MATCH: ['danger', 'Possible match', 'cx-st-match'], ON_HOLD: ['warning', 'On hold', 'cx-st-hold'],
    RELEASED: ['success', 'Released', 'cx-st-released'], BLOCKED: ['danger', 'Blocked', ''],
    CLEAR: ['success', 'Clear', ''], FAILED: ['warning', 'Failed', ''],
  };
  const caseStatusOf = item => (CASE_STATUS[item.case_status] ? item.case_status
    : ({ HIT: 'POSSIBLE_MATCH', ERROR: 'FAILED' })[statusOf(item)] || 'CLEAR');
  function caseStatusPill(item) {
    const [tone, label, extra] = CASE_STATUS[caseStatusOf(item)];
    return h('span', `ds-status ds-status--${tone} ${extra}`.trim(), label);
  }
  const directionWord = value => ({ INBOUND: 'Inbound', OUTBOUND: 'Outbound' })[String(value || '').toUpperCase()] || (value || '—');

  // Table rows are cases (one per payment message, from /api/cases).
  // id: [label, sort key or '', kind, cell(item)]
  const money = item => (item.amount != null && item.amount !== ''
    ? `${item.currency ? `${item.currency} ` : ''}${Number(item.amount).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
    : '—');
  const TABLE_COLUMNS = {
    case_status: ['Case status', 'case_status', 'text', item => {
      const cell = h('span', 'cx-cell-pills');
      cell.append(caseStatusPill(item));
      if (item.any_dup) cell.append(h('span', 'ds-status ds-status--warning cx-dup-flag', 'Possible duplicate'));
      return cell;
    }],
    reference: ['Payment reference', 'reference', 'text', item => h('strong', 'cx-ref', ref(item))],
    type: ['Type', 'type', 'text', item => h('span', 'cr-type', item.message_type || '—')],
    direction: ['Direction', 'direction', 'text', item => document.createTextNode(directionWord(item.direction))],
    sender: ['Sender bank', 'sender', 'text', item => h('span', 'cx-mono', item.sender_bic || '—')],
    receiver: ['Receiver bank', 'receiver', 'text', item => h('span', 'cx-mono', item.receiver_bic || '—')],
    amount: ['Amount', '', 'num', item => h('span', 'ds-num', money(item))],
    values: ['Values screened', 'values', 'num', item => document.createTextNode(String(item.values_screened ?? 0))],
    matches: ['Alerts', 'matches', 'num', item => document.createTextNode(String(item.alerts ?? 0))],
    score: ['Top score', 'score', 'num', item => scoreMeter(item.max_score)],
    screened_at: ['Screened', 'screened_at', 'num', item => {
      const time = document.createElement('time');
      time.dateTime = item.last_screened || '';
      time.textContent = shortDate(item.last_screened);
      time.title = formatDate(item.last_screened);
      return time;
    }],
    uetr: ['UETR', '', 'text', item => h('span', 'cx-mono cx-clip', item.uetr || '—')],
    case_id: ['Case #', 'case_id', 'num', item => document.createTextNode(`#${item.message_id}`)],
  };
  const DEFAULT_COLUMNS = ['case_status', 'reference', 'type', 'sender', 'receiver', 'amount', 'matches', 'score', 'screened_at'];
  let tablePrefs = { columns: [...DEFAULT_COLUMNS], page_size: 10 };
  let tablePrefsLoaded = false;
  let openCaseId = null;
  let bottomTools = null;

  async function loadTablePrefs() {
    if (tablePrefsLoaded) return;
    tablePrefsLoaded = true;
    try {
      const value = (await api('/api/me/preferences/case-table', {}, 'case-result')).value || {};
      // The two old status columns ("Result", "Case state") are now one: "Case status".
      const legacy = { status: 'case_status', case_state: 'case_status', result_id: 'case_id' };
      const columns = (value.columns || DEFAULT_COLUMNS).map(id => legacy[id] || id)
        .filter((id, index, list) => TABLE_COLUMNS[id] && list.indexOf(id) === index);
      tablePrefs = { columns: columns.length ? columns : [...DEFAULT_COLUMNS], page_size: value.page_size || 10 };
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
    const where = h('span', 'cx-pager-page ds-num', `${page + 1} / ${pages}`);
    where.setAttribute('aria-label', `Page ${page + 1} of ${pages}`);
    buttons.append(make('«', 'First page', 0, page === 0), make('‹', 'Previous page', page - 1, page === 0), where,
      make('›', 'Next page', page + 1, page >= pages - 1), make('»', 'Last page', pages - 1, page >= pages - 1));
    nav.append(buttons);
    return nav;
  }

  function tableTools() {
    const tools = h('div', 'cx-table-tools');
    // Rows per page
    const sizeLabel = h('label', 'cx-tool');
    sizeLabel.append(h('span', '', 'Rows'));
    const size = h('select', 'form-select form-select-sm');
    for (const value of [10, 20, 50]) size.add(new Option(String(value), String(value)));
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
    tools.append(menu);
    bottomTools = sizeLabel;               // shown at the bottom left with the pager
    return tools;
  }

  function renderTable() {
    const columns = tablePrefs.columns.filter(id => TABLE_COLUMNS[id]);
    // The Columns menu sits in the panel heading, next to the result count.
    document.querySelector('#db-section .cx-panel-head')?.append(tableTools());
    const wrap = h('div', 'cx-table-wrap');
    const table = h('table', 'cx-table');
    table.tabIndex = -1;
    table.append(h('caption', 'visually-hidden', 'Cases, one per payment message. Select a case to see it and its alerts below the table; column headers sort all cases.'));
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
      row.dataset.id = item.message_id;
      const toggleCell = h('td', 'cx-col-expand');
      const toggle = h('button', 'cx-expand-btn');
      toggle.type = 'button';
      toggle.setAttribute('aria-expanded', 'false');
      toggle.setAttribute('aria-controls', 'cx-case-panel');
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
    const foot = h('div', 'cx-table-foot');
    foot.append(bottomTools, pager('bottom'));
    view.append(wrap, foot);
  }

  // Selecting a case shows it below the main table: its summary, then a table of all its alerts.
  function toggleCase(item, row) {
    const opening = openCaseId !== item.message_id;
    closeCase();
    if (!opening) { row.querySelector('.cx-expand-btn')?.focus(); return; }
    openCaseId = item.message_id;
    row.classList.add('is-open');
    row.querySelector('.cx-expand-btn').setAttribute('aria-expanded', 'true');
    const panel = h('section', 'cx-case-panel');
    panel.id = 'cx-case-panel';
    panel.setAttribute('aria-label', `Case ${ref(item)}`);
    const bar = h('div', 'cx-case-bar');
    const title = h('h2', 'cx-case-title', `Case ${ref(item)}`);
    title.tabIndex = -1;
    const titleBox = h('div', 'cx-case-titlebox');
    titleBox.append(title, caseStatusPill(item));
    const actions = h('div', 'cx-case-actions');
    const hide = h('button', 'btn btn-outline-secondary btn-sm', 'Close case');
    hide.type = 'button';
    hide.addEventListener('click', () => { closeCase(); row.querySelector('.cx-expand-btn')?.focus(); });
    actions.append(hide);
    bar.append(titleBox, actions);
    panel.append(bar);
    if (caseStatusOf(item) === 'ON_HOLD') panel.append(heldDecision(item, row));
    const facts = h('dl', 'cx-case-facts');
    for (const [label, value, mono] of [['Type', item.message_type], ['Direction', directionWord(item.direction)],
      ['Sender bank', item.sender_bic, true], ['Receiver bank', item.receiver_bic, true], ['Amount', money(item)],
      ['Values screened', String(item.values_screened ?? 0)], ['Top score', item.max_score != null ? String(Math.round(item.max_score)) : '—'],
      ['UETR', item.uetr, true]]) {
      const pair = h('div');
      pair.append(h('dt', '', label), h('dd', mono ? 'cx-mono' : '', value || '—'));
      facts.append(pair);
    }
    panel.append(facts);
    const alerts = h('div', 'cx-case-alerts');
    alerts.append(emptyState('Loading the alerts of this case…'));
    panel.append(alerts);
    view.append(panel);
    loadCaseAlerts(item, alerts, actions);
    requestAnimationFrame(() => {
      panel.scrollIntoView({ block: 'start', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
      title.focus({ preventScroll: true });
    });
  }

  async function loadCaseAlerts(item, box, actions) {
    try {
      const data = await api(`/api/mt-messages/${encodeURIComponent(item.message_id)}`, {}, 'database');
      if (openCaseId !== item.message_id) return;
      const results = data.screening_results || [];
      const detections = results.flatMap(result => (result.detections || []).map(detection => ({
        ...detection, screened_value: detection.original_value || result.screening_details?.request_body?.name || '' })));
      const head = h('div', 'cx-case-alerts-head');
      head.append(h('h3', 'cr-subhead', `Alerts · ${detections.length}`),
        h('span', 'muted', `${results.length} value${results.length === 1 ? '' : 's'} screened`));
      box.replaceChildren(head, alertsTable(detections, '', true));
      if (results.length) {
        const full = h('button', 'btn btn-outline-secondary btn-sm', 'Full screening details');
        full.type = 'button';
        full.title = 'Message, history and technical details of the latest screening';
        full.addEventListener('click', () => openResult(results[0].result_id));
        actions.prepend(full);
      }
    } catch (error) {
      if (openCaseId === item.message_id) box.replaceChildren(emptyState(error.message));
    }
  }

  // A held case: a person releases or blocks it here, unless BankBI decides it.
  function heldDecision(item, row) {
    const panel = h('div', 'cx-held');
    if (!item.manual_decision || !item.hold_record_id) {
      panel.append(h('span', 'ds-status ds-status--warning cx-st-hold', 'On hold'),
        h('span', '', 'This payment is decided in BankBI (FINAL_STATUS). The case status changes when BankBI decides.'));
      return panel;
    }
    panel.append(h('span', 'ds-status ds-status--warning cx-st-hold', 'On hold'),
      h('span', '', 'Held without a possible match, so it is not decided in BankBI. Release it to its destination or block it.'));
    const actions = h('span', 'cx-held-actions');
    actions.dataset.requires = 'cases.decide';
    for (const [action, label, style] of [['release', 'Release to destination', 'btn-primary'], ['block', 'Block message', 'btn-danger']]) {
      const button = h('button', `btn btn-sm ${style}`, label);
      button.type = 'button';
      button.addEventListener('click', () => confirmDecision(item, action, button, row));
      actions.append(button);
    }
    panel.append(actions);
    return panel;
  }

  let decisionDialog = null;
  function confirmDecision(item, action, button, row) {
    if (!decisionDialog) {
      decisionDialog = h('dialog', 'ds-dialog');
      decisionDialog.setAttribute('aria-labelledby', 'cx-decision-title');
      decisionDialog.innerHTML = '<h2 class="h5" id="cx-decision-title"></h2><p id="cx-decision-text"></p>'
        + '<p class="alert alert-danger d-none" id="cx-decision-error" role="alert"></p>'
        + '<div class="ds-dialog__actions"><button type="button" class="btn btn-outline-secondary" data-cancel>Cancel</button>'
        + '<button type="button" class="btn" data-confirm></button></div>';
      document.body.append(decisionDialog);
      decisionDialog.querySelector('[data-cancel]').addEventListener('click', () => decisionDialog.close());
    }
    const release = action === 'release';
    decisionDialog.querySelector('#cx-decision-title').textContent = `${release ? 'Release' : 'Block'} ${ref(item)}?`;
    decisionDialog.querySelector('#cx-decision-text').textContent = release
      ? 'The payment file is moved out of 4_ON_HOLD and delivered to its destination. This cannot be undone here.'
      : 'The payment file is moved to 5_REJECTED and is not delivered. This cannot be undone here.';
    const error = decisionDialog.querySelector('#cx-decision-error');
    error.classList.add('d-none');
    const confirm = decisionDialog.querySelector('[data-confirm]');
    confirm.className = `btn ${release ? 'btn-primary' : 'btn-danger'}`;
    confirm.textContent = release ? 'Release payment' : 'Block payment';
    confirm.onclick = async () => {
      confirm.disabled = true;
      confirm.setAttribute('aria-busy', 'true');
      try {
        await api(`/api/sftp/review/${encodeURIComponent(item.hold_record_id)}`, {
          method: 'POST', headers: { ...(await csrfHeader()), 'Content-Type': 'application/json' },
          body: JSON.stringify({ action }),
        }, 'sftp');
        decisionDialog.close();
        window.SwiftUI?.toast?.(`${ref(item)} was ${release ? 'released' : 'blocked'}.`, 'success');
        await searchDatabase(false, true);          // the case status updates in the table
      } catch (err) {
        error.textContent = err.message;
        error.classList.remove('d-none');
      } finally {
        confirm.disabled = false;
        confirm.removeAttribute('aria-busy');
      }
    };
    decisionDialog.showModal();
    decisionDialog.querySelector('[data-cancel]').focus();
  }

  function closeCase() {
    if (openCaseId == null) return;
    document.getElementById('cx-case-panel')?.remove();
    view.querySelectorAll('.cx-case-row.is-open').forEach(row => {
      row.classList.remove('is-open');
      row.querySelector('.cx-expand-btn')?.setAttribute('aria-expanded', 'false');
    });
    openCaseId = null;
  }

  // Board -----------------------------------------------------------------------
  function renderBoard() {
    const columns = [
      ['hit', 'Possible match', item => caseStatusOf(item) === 'POSSIBLE_MATCH'],
      ['dup', 'On hold', item => caseStatusOf(item) === 'ON_HOLD'],
      ['clear', 'Released', item => caseStatusOf(item) === 'RELEASED'],
      ['blocked', 'Blocked', item => caseStatusOf(item) === 'BLOCKED'],
      ['clear', 'Clear', item => caseStatusOf(item) === 'CLEAR'],
      ...(items().some(item => caseStatusOf(item) === 'FAILED') ? [['error', 'Failed', item => caseStatusOf(item) === 'FAILED']] : []),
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
    top.append(caseStatusPill(item));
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

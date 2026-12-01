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
    ['table', 'Table', 'Every field in a sortable column'],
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
    layout = id;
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
  const COLUMNS = [
    ['screening_status', 'Status', 'text'], ['message_reference', 'Reference', 'text'], ['screened_value', 'Screened name', 'text'],
    ['message_type', 'Type', 'text'], ['sender_bic', 'Sender', 'text'], ['receiver_bic', 'Receiver', 'text'],
    ['total_detections', 'Matches', 'num'], ['maximum_score', 'Score', 'num'], ['screened_at', 'Screened', 'num'],
  ];

  function sorted() {
    const [key] = COLUMNS.find(([k]) => k === sort.key);
    const factor = sort.dir === 'ascending' ? 1 : -1;
    return [...items()].sort((a, b) => {
      const x = a[key] ?? '', y = b[key] ?? '';
      if (typeof x === 'number' || typeof y === 'number') return ((Number(x) || -1) - (Number(y) || -1)) * factor;
      return String(x).localeCompare(String(y)) * factor;
    });
  }

  function renderTable() {
    const wrap = h('div', 'table-responsive cx-table-wrap');
    const table = h('table', 'table table-hover cx-table');
    const caption = h('caption', 'visually-hidden', 'Screening results. Column headers sort the table.');
    const head = h('thead');
    const headRow = h('tr');
    for (const [key, label, kind] of COLUMNS) {
      const th = h('th', kind === 'num' ? 'num' : '');
      th.scope = 'col';
      th.setAttribute('aria-sort', sort.key === key ? sort.dir : 'none');
      const button = h('button', 'ds-sort', label);
      button.type = 'button';
      button.addEventListener('click', () => {
        sort = { key, dir: sort.key === key && sort.dir === 'descending' ? 'ascending' : 'descending' };
        render();
        view.querySelector(`th[aria-sort]:not([aria-sort="none"]) .ds-sort`)?.focus();
      });
      th.append(button);
      headRow.append(th);
    }
    head.append(headRow);
    const body = h('tbody');
    for (const item of sorted()) {
      const row = h('tr', `cr-result-${statusOf(item).toLowerCase()}`);
      const status = h('td');
      status.append(statusBadge(item.screening_status));
      const flag = duplicateFlag(item.duplicate_check);
      if (flag) status.append(flag);
      const refCell = h('td');
      const link = h('button', 'cx-link', ref(item));
      link.type = 'button';
      link.addEventListener('click', event => { event.stopPropagation(); openResult(item.result_id); });
      refCell.append(link);
      const score = h('td', 'num');
      score.append(scoreMeter(item.maximum_score));
      const when = h('td', 'num');
      when.textContent = shortDate(item.screened_at);
      when.title = formatDate(item.screened_at);
      row.append(status, refCell, h('td', 'cx-td-name', item.screened_value || '—'), h('td', '', item.message_type || ''),
        h('td', 'cx-mono', item.sender_bic || '—'), h('td', 'cx-mono', item.receiver_bic || '—'),
        h('td', 'num', String(item.total_detections ?? 0)), score, when);
      row.addEventListener('click', () => openResult(item.result_id));
      body.append(row);
    }
    table.append(caption, head, body);
    wrap.append(table);
    view.append(wrap);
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
  setLayout(layout);
})();

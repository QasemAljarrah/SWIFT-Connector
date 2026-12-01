'use strict';
// =============================================================================
// Case results · filter panel. Each user chooses which filter fields to show
// (saved per user: /api/me/preferences/case-filters). The fields and their checks
// come from the server (/api/screening-results/filters); values are sent as query
// parameters by searchDatabase() (state.filters) and kept in the page address.
// Uses state, h, api, csrfHeader and runSearch from case-result.js.
// =============================================================================
(() => {
  const slot = document.getElementById('cx-filter-slot');
  if (!slot) return;
  const RESERVED = new Set(['q', 'case', 'filter', 'status', 'limit', 'offset', 'duplicates', 'waiting']);
  const QUICK = new Set(['message_family']);   // shown as the Format control, not as a field

  // Values from the address are applied before the first search runs.
  const fromUrl = {};
  for (const [key, value] of new URLSearchParams(location.search)) {
    if (!RESERVED.has(key) && /^[a-z_]+$/.test(key) && value.trim()) fromUrl[key] = value;
  }
  state.filters = { ...fromUrl };
  state.waiting = new URLSearchParams(location.search).get('waiting') === '1';

  let catalog = [];          // [{id, label, kind, options?}]
  let defaults = [];
  let groups = {};
  let fields = [];           // the ids this user shows, in order
  let timer = null;

  const byId = id => catalog.find(field => field.id === id);

  async function load() {
    try {
      const data = await api('/api/screening-results/filters', {}, 'case-result');
      catalog = data.fields || [];
      defaults = data.default_fields || [];
      groups = data.groups || {};
    } catch (_) { return; }               // no catalog: the page works with the main search only
    try {
      fields = (await api('/api/me/preferences/case-filters', {}, 'case-result')).value?.fields || [...defaults];
    } catch (_) { fields = [...defaults]; }
    for (const key of Object.keys(fromUrl)) if (byId(key) && !QUICK.has(key) && !fields.includes(key)) fields.push(key);
    fields = fields.filter(id => byId(id) && !QUICK.has(id));
    render();
  }

  async function saveFields() {
    try {
      await api('/api/me/preferences/case-filters', {
        method: 'PUT', headers: { ...(await csrfHeader()), 'Content-Type': 'application/json' },
        body: JSON.stringify({ fields }),
      }, 'case-result');
    } catch (error) { window.SwiftUI?.toast?.(`Your filter fields could not be saved: ${error.message}`, 'error'); }
  }

  // ── Applying ──────────────────────────────────────────────────────────────
  function apply(delay = 0) {
    clearTimeout(timer);
    timer = setTimeout(() => {
      const url = new URL(location.href);
      for (const field of catalog) url.searchParams.delete(field.id);
      for (const [key, value] of Object.entries(state.filters)) if (String(value).trim()) url.searchParams.set(key, value);
      if (state.waiting) url.searchParams.set('waiting', '1'); else url.searchParams.delete('waiting');
      history.replaceState(null, '', url);
      updateCount();
      runSearch();
    }, delay);
  }

  function setValue(id, value) {
    if (String(value ?? '').trim()) state.filters[id] = value; else delete state.filters[id];
  }

  // ── Rendering ─────────────────────────────────────────────────────────────
  function control(field) {
    const id = `cxf-${field.id}`;
    let input;
    if (field.kind === 'choice') {
      input = h('select', 'form-select form-select-sm');
      input.add(new Option('Any', ''));
      for (const option of field.options || []) input.add(new Option(option.label, option.value));
    } else {
      input = h('input', `form-control form-control-sm${field.kind === 'bic' ? ' cx-mono' : ''}`);
      input.type = { number: 'number', count: 'number', date: 'date' }[field.kind] || 'search';
      if (field.kind === 'money') { input.inputMode = 'decimal'; input.placeholder = 'e.g. 10000'; }
      if (field.kind === 'number') { input.min = '0'; input.max = '100'; input.step = '1'; input.placeholder = '0–100'; }
      if (field.kind === 'count') { input.min = '0'; input.step = '1'; input.placeholder = '0'; }
      if (field.kind === 'bic') { input.placeholder = 'e.g. BANKDEFF'; input.maxLength = 11; input.autocapitalize = 'characters'; }
      if (field.kind === 'text') input.maxLength = 100;
      input.autocomplete = 'off';
      input.spellcheck = false;
    }
    input.id = id;
    input.value = state.filters[field.id] ?? '';
    const live = field.kind === 'text' || field.kind === 'bic';
    input.addEventListener(live ? 'input' : 'change', () => {
      if (field.kind === 'bic') input.value = input.value.toUpperCase();
      input.classList.toggle('is-invalid', !input.checkValidity());
      if (!input.checkValidity()) return;
      setValue(field.id, input.value);
      apply(live ? 450 : 0);
    });
    input.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); apply(0); } });

    const box = h('div', `cx-fctl${state.filters[field.id] ? ' has-value' : ''}`);
    box.dataset.field = field.id;
    const label = h('label', 'cx-fctl-label', field.label);
    label.htmlFor = id;
    const remove = h('button', 'cx-fctl-remove');
    remove.type = 'button';
    remove.setAttribute('aria-label', `Remove the ${field.label} filter`);
    remove.title = 'Remove this filter';
    remove.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>';
    remove.addEventListener('click', () => removeField(field.id));
    const head = h('div', 'cx-fctl-head');
    head.append(label, remove);
    input.addEventListener('input', () => box.classList.toggle('has-value', Boolean(input.value)));
    input.addEventListener('change', () => box.classList.toggle('has-value', Boolean(input.value)));
    box.append(head, input);
    return box;
  }

  function addMenu() {
    const menu = h('details', 'cx-addfilter');
    const summary = h('summary', 'btn btn-outline-secondary btn-sm');
    summary.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>';
    summary.append(h('span', '', 'Add filter'));
    const list = h('div', 'cx-addfilter-list');
    const available = catalog.filter(field => !fields.includes(field.id) && !QUICK.has(field.id));
    if (!available.length) list.append(h('p', 'cx-addfilter-empty', 'Every filter is already shown.'));
    for (const [groupId, groupName] of Object.entries(groups)) {
      const inGroup = available.filter(field => (field.group || 'case') === groupId);
      if (!inGroup.length) continue;
      list.append(h('p', 'cx-addfilter-group', groupName));
      for (const field of inGroup) {
        const option = h('button', 'cx-addfilter-item', field.label);
        option.type = 'button';
        option.addEventListener('click', () => { menu.open = false; addField(field.id); });
        list.append(option);
      }
    }
    const reset = h('button', 'cx-addfilter-reset', 'Reset to the default filters');
    reset.type = 'button';
    reset.addEventListener('click', () => { menu.open = false; resetFields(); });
    list.append(reset);
    menu.addEventListener('keydown', event => { if (event.key === 'Escape') { menu.open = false; summary.focus(); } });
    menu.append(summary, list);
    return menu;
  }

  function quickControls() {
    const row = h('div', 'cx-quick');
    // Format: All / MT / MX
    const format = byId('message_family');
    if (format) {
      const group = h('div', 'cx-seg');
      group.setAttribute('role', 'radiogroup');
      group.setAttribute('aria-label', 'Message format');
      group.append(h('span', 'cx-seg-label', 'Format'));
      for (const [value, label] of [['', 'All'], ['MT', 'MT'], ['MX', 'MX']]) {
        const button = h('button', 'cx-seg-btn', label);
        button.type = 'button';
        button.setAttribute('role', 'radio');
        const on = (state.filters.message_family || '') === value;
        button.setAttribute('aria-checked', String(on));
        button.title = value ? (format.options || []).find(o => o.value === value)?.label || value : 'MT and MX';
        button.addEventListener('click', () => {
          setValue('message_family', value);
          group.querySelectorAll('.cx-seg-btn').forEach(b => b.setAttribute('aria-checked', String(b === button)));
          apply(0);
        });
        group.append(button);
      }
      row.append(group);
    }
    // Waiting for action only
    const waiting = h('label', 'cx-switch');
    const box = h('input', 'form-check-input');
    box.type = 'checkbox';
    box.setAttribute('role', 'switch');
    box.checked = state.waiting;
    box.addEventListener('change', () => { state.waiting = box.checked; apply(0); });
    waiting.append(box, h('span', '', 'Waiting for action only'), h('small', 'muted', 'cases on hold'));
    row.append(waiting);
    return row;
  }

  function render() {
    slot.replaceChildren();
    const bar = h('section', 'cx-filterbar');
    bar.setAttribute('aria-label', 'Filters');
    const head = h('div', 'cx-filterbar-head');
    const title = h('h2', 'cx-filterbar-title', 'Filters');
    const count = h('span', 'cx-filter-count ds-num');
    count.id = 'cx-filter-count';
    title.append(count);
    const tools = h('div', 'cx-filterbar-tools');
    const clear = h('button', 'btn btn-link btn-sm', 'Clear all');
    clear.type = 'button';
    clear.id = 'cx-filter-clear';
    clear.addEventListener('click', clearAll);
    tools.append(clear, addMenu());
    head.append(title, quickControls(), tools);
    bar.append(head);
    if (!fields.length) bar.append(h('p', 'cx-filter-none', 'No filters shown. Use “Add filter” to choose the ones you need.'));
    const all = h('div', 'cx-fgroups');
    for (const [groupId, groupName] of Object.entries(groups)) {
      const inGroup = fields.filter(id => (byId(id)?.group || 'case') === groupId);
      if (!inGroup.length) continue;
      const section = h('div', 'cx-fgroup');
      section.style.setProperty('--fields', inGroup.length);
      section.append(h('h3', 'cx-fgroup-title', groupName));
      const grid = h('div', 'cx-filtergrid');
      for (const id of inGroup) grid.append(control(byId(id)));
      section.append(grid);
      all.append(section);
    }
    bar.append(all);
    slot.append(bar);
    updateCount();
  }

  function updateCount() {
    const active = Object.keys(state.filters).filter(key => (fields.includes(key) || QUICK.has(key)) && String(state.filters[key]).trim()).length
      + (state.waiting ? 1 : 0);
    const count = document.getElementById('cx-filter-count');
    if (count) { count.textContent = active ? `${active} active` : ''; count.hidden = !active; }
    const clear = document.getElementById('cx-filter-clear');
    if (clear) clear.disabled = !active;
  }

  // ── Changing the field set (saved per user) ───────────────────────────────
  function addField(id) {
    fields.push(id);
    render();
    saveFields();
    document.getElementById(`cxf-${id}`)?.focus();
  }

  function removeField(id) {
    const index = fields.indexOf(id);
    fields = fields.filter(field => field !== id);
    const hadValue = Boolean(state.filters[id]);
    delete state.filters[id];
    render();
    saveFields();
    if (hadValue) apply(0);
    const next = slot.querySelectorAll('.cx-fctl input, .cx-fctl select')[Math.min(index, fields.length - 1)];
    (next || slot.querySelector('.cx-addfilter summary'))?.focus();
  }

  function resetFields() {
    const removed = fields.filter(id => !defaults.includes(id) && state.filters[id]);
    fields = [...defaults];
    for (const id of removed) delete state.filters[id];
    render();
    saveFields();
    if (removed.length) apply(0);
  }

  function clearAll() {
    const had = Object.keys(state.filters).length + (state.waiting ? 1 : 0);
    state.filters = {};
    state.waiting = false;
    render();
    if (had) apply(0);
    slot.querySelector('.cx-fctl input, .cx-fctl select')?.focus();
  }

  load();
})();

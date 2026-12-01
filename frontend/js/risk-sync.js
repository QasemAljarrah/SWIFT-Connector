'use strict';
// =============================================================================
// High-risk country updates: schedule, sources, download settings, run / preview.
// Uses $, api, send, setMsg and withBusy from cc-core.js and RS from risk-sync-common.js.
// =============================================================================
(() => {
  const FIELDS = ['name', 'url', 'category', 'risk_level', 'fatf_status', 'action_required', 'sanctions_regime',
    'list_heading', 'start_text', 'end_text', 'replaced_url'];
  const CHECKS = ['enabled', 'remove_missing', 'overwrite_manual'];
  let meta = { categories: [], levels: [], default_source: {} };
  let config = null;
  let saved = '';

  // ── Sources ──────────────────────────────────────────────────────────────
  function sourceCard(source) {
    const node = $('rs-source-tpl').content.firstElementChild.cloneNode(true);
    node.dataset.id = source.id || '';
    const fill = (select, values, current) => {
      const options = [...values];
      if (current && !options.includes(current)) options.push(current);
      select.innerHTML = options.map(value => `<option value="${RS.esc(value)}">${RS.esc(value)}</option>`).join('');
      select.value = current || options[0];
    };
    fill(node.querySelector('[data-f="category"]'), meta.categories, source.category);
    fill(node.querySelector('[data-f="risk_level"]'), meta.levels, source.risk_level);
    FIELDS.forEach(key => {
      const input = node.querySelector(`[data-f="${key}"]`);
      if (input && input.tagName !== 'SELECT') input.value = source[key] ?? '';
    });
    CHECKS.forEach(key => { node.querySelector(`[data-f="${key}"]`).checked = !!source[key]; });
    updateSummary(node);
    node.addEventListener('input', () => updateSummary(node));
    node.addEventListener('change', () => updateSummary(node));
    const replaced = node.querySelector('[data-replaced]');
    if (source.replaced_url) {
      replaced.hidden = false;
      replaced.textContent = 'This source now reads the HM Treasury notice on GOV.UK, which republishes the FATF lists '
        + 'after every FATF plenary. The previous link (fatf-gafi.org) blocks automated downloads. Save to keep this change.';
    }
    // Label the checkboxes (the template has no ids).
    node.querySelectorAll('.form-check').forEach((check, index) => {
      const id = `rs-${Math.random().toString(36).slice(2, 9)}-${index}`;
      const input = check.querySelector('input');
      const label = check.querySelector('label');
      if (input && label) { input.id = id; label.htmlFor = id; }
    });
    node.querySelectorAll('label.form-label').forEach((label, index) => {
      const field = label.parentElement.querySelector('[data-f]');
      if (field) { field.id = field.id || `rs-f-${Math.random().toString(36).slice(2, 9)}-${index}`; label.htmlFor = field.id; }
    });
    return node;
  }

  // One line instead of the whole form: category · level · where the list comes from.
  function updateSummary(node) {
    const value = key => node.querySelector(`[data-f="${key}"]`)?.value.trim() || '';
    let where = value('url');
    try { where = new URL(where).hostname.replace(/^www\./, ''); } catch (_) { /* a file path */ }
    const heading = value('list_heading');
    node.querySelector('[data-summary]').innerHTML = [
      `<span class="ds-status ds-status--${value('category') === 'Black List' ? 'danger' : 'warning'}">${RS.esc(value('category'))}</span>`,
      `<span class="ds-status ds-status--neutral">${RS.esc(value('risk_level'))}</span>`,
      `<span class="muted">${RS.esc(where)}${heading ? ` · “${RS.esc(heading)}”` : ''}</span>`,
    ].join(' ');
  }

  function readSource(node) {
    const source = { id: node.dataset.id || '' };
    FIELDS.forEach(key => { source[key] = node.querySelector(`[data-f="${key}"]`).value.trim(); });
    CHECKS.forEach(key => { source[key] = node.querySelector(`[data-f="${key}"]`).checked; });
    return source;
  }

  function renumber() {
    const cards = [...$('rs-sources').querySelectorAll('[data-source]')];
    cards.forEach((card, index) => {
      card.querySelector('[data-order]').textContent = index + 1;
      card.querySelector('[data-act="up"]').disabled = index === 0;
      card.querySelector('[data-act="down"]').disabled = index === cards.length - 1;
    });
    if (!cards.length) $('rs-sources').innerHTML = '<p class="muted mb-0" data-empty>No sources yet. Add one to start.</p>';
  }

  function showSources(sources) {
    $('rs-sources').innerHTML = '';
    sources.forEach(source => $('rs-sources').appendChild(sourceCard(source)));
    renumber();
  }

  // ── Form ─────────────────────────────────────────────────────────────────
  function fillForm(data) {
    config = data;
    $('rs-enabled').checked = !!data.enabled;
    $('rs-frequency').value = data.frequency || 'daily';
    $('rs-time').value = data.time || '06:00';
    $('rs-weekday').value = String(data.weekday ?? 0);
    $('rs-monthday').value = data.month_day ?? 1;
    $('rs-timeout').value = data.timeout_seconds ?? 30;
    $('rs-proxy').value = data.proxy || '';
    $('rs-verify').checked = data.verify_tls !== false;
    $('rs-sanctions').checked = data.sanctions_enabled !== false;
    showSources(data.sources || []);
    syncSchedule();
    fillImportSources(data.sources || []);
    saved = JSON.stringify(readForm());
  }

  function fillImportSources(sources) {
    const select = $('rs-imp-source');
    if (!select) return;
    const current = select.value;
    select.innerHTML = sources.map(source => `<option value="${RS.esc(source.id)}">${RS.esc(source.name)} · ${RS.esc(source.category)}</option>`).join('')
      || '<option value="">Add and save a source first</option>';
    if (sources.some(source => source.id === current)) select.value = current;
  }

  function readForm() {
    return {
      enabled: $('rs-enabled').checked,
      frequency: $('rs-frequency').value,
      time: $('rs-time').value,
      weekday: Number($('rs-weekday').value),
      month_day: Number($('rs-monthday').value),
      timeout_seconds: Number($('rs-timeout').value),
      proxy: $('rs-proxy').value.trim(),
      verify_tls: $('rs-verify').checked,
      sanctions_enabled: $('rs-sanctions').checked,
      sources: [...$('rs-sources').querySelectorAll('[data-source]')].map(readSource),
    };
  }

  function syncSchedule() {
    const frequency = $('rs-frequency').value;
    $('rs-weekday-col').hidden = frequency !== 'weekly';
    $('rs-monthday-col').hidden = frequency !== 'monthly';
    $('rs-enabled-label').textContent = $('rs-enabled').checked ? 'On' : 'Off';
  }

  function showStatus(status) {
    const on = !!status.enabled;
    $('rs-state').dataset.state = status.running ? 'on' : on ? 'on' : 'off';
    $('rs-state').dataset.busy = String(!!status.running);
    $('rs-state-text').textContent = status.running ? 'Updating…' : on ? 'Automatic' : 'Off';
    $('rs-next').textContent = on && status.next_run ? RS.when(status.next_run) : 'Off';
    const last = status.last_run;
    $('rs-last').textContent = last ? RS.when(last.started_at) : 'Never';
    $('rs-last-result').innerHTML = last
      ? `${RS.pill(RS.STATUS, last.status)} <small class="muted">${last.added || 0} added · ${last.updated || 0} updated · ${last.removed || 0} removed</small>`
      : '–';
    $('rs-last-result').classList.add('rs-last-result');
  }

  function dirty() { return JSON.stringify(readForm()) !== saved; }

  async function load() {
    const data = await api('/api/risk-sync');
    meta = data;
    fillForm(data.config);
    showStatus(data.status);
  }

  async function save(button) {
    const section = button.closest('section').id;
    await withBusy(button, async () => {
      setMsg(section, 'Saving…');
      try {
        const data = await send('/api/risk-sync/config', 'POST', readForm());
        fillForm(data.config);
        showStatus(data.status);
        setMsg(section, 'Saved.', 'ok');
      } catch (error) { setMsg(section, error.message, 'bad'); }
    });
  }

  // ── Test one source ──────────────────────────────────────────────────────
  async function testSource(card, button) {
    const box = card.querySelector('[data-test]');
    box.hidden = false;
    box.className = 'rs-test';
    box.innerHTML = '<span class="muted">Downloading…</span>';
    await withBusy(button, async () => {
      try {
        const form = readForm();
        const result = await send('/api/risk-sync/test', 'POST', {
          source: readSource(card), timeout_seconds: form.timeout_seconds, proxy: form.proxy, verify_tls: form.verify_tls,
        });
        const chips = result.countries.map(item => `<span class="rs-chip" title="${RS.esc(item.text)}"><b>${RS.esc(item.iso2)}</b> ${RS.esc(item.name)}</span>`).join('');
        box.classList.add(result.countries.length ? 'ok' : 'warn');
        const published = result.published ? ` · published ${RS.esc(result.published)}` : '';
        box.innerHTML = `<div class="rs-test-head"><b>${result.countries.length} countries found</b>
          <span class="muted">· ${RS.esc(result.format)}${published} · ${RS.bytes(result.bytes)} · ${(result.elapsed_ms / 1000).toFixed(1)} s · nothing was changed</span></div>
          ${result.warning ? `<div class="alert alert-warning mt-2 mb-2">${RS.esc(result.warning)}</div>` : ''}
          <div class="rs-chips">${chips || '<span class="muted">No country names were found. Check the link, or the start and end text.</span>'}</div>
          ${(result.unknown || []).length ? `<div class="muted mt-1">Not recognised: ${RS.esc(result.unknown.join(', '))}</div>` : ''}`;
      } catch (error) {
        box.classList.add('bad');
        box.innerHTML = `<b>Test failed.</b> ${RS.esc(error.message)}`;
        if (/blocks automated downloads/i.test(error.message)) {
          const url = card.querySelector('[data-f="url"]').value.trim();
          box.insertAdjacentHTML('beforeend', `<div class="rs-test-actions">
            ${/^https?:/i.test(url) ? `<a class="btn btn-sm btn-outline-secondary" href="${RS.esc(url)}" target="_blank" rel="noopener">Open the page in the browser</a>` : ''}
            <button type="button" class="btn btn-sm btn-primary" data-act="by-hand">Load this list by hand</button></div>`);
        }
      }
    });
  }

  // ── Run / preview ────────────────────────────────────────────────────────
  function openDialog(title, body, { apply = false, applyImport = false, log = false } = {}) {
    $('rs-dialog-title').textContent = title;
    $('rs-dialog-body').innerHTML = body;
    $('rs-dialog-apply').hidden = !(apply || applyImport);
    $('rs-dialog-apply').dataset.mode = applyImport ? 'import' : 'run';
    $('rs-dialog-log').hidden = !log;
    setMsg('rs-dialog', '');
    if (!$('rs-dialog').open) $('rs-dialog').showModal();
  }

  async function run(preview, button) {
    if (dirty()) {
      setMsg('rs-auto', 'Save the settings first: the update uses the saved sources.', 'warn');
      return;
    }
    await withBusy(button, async () => {
      setMsg('rs-auto', preview ? 'Downloading the sources…' : 'Updating…');
      try {
        const result = await send('/api/risk-sync/run', 'POST', { preview });
        setMsg('rs-auto', '');
        const changed = (result.added || 0) + (result.updated || 0) + (result.reactivated || 0) + (result.removed || 0);
        openDialog(preview ? 'Preview: nothing has been saved' : `Update #${result.run_id} finished`,
          `<p class="mb-2">${RS.pill(RS.STATUS, result.status)} ${preview
            ? (changed ? `${changed} change(s) would be made.` : 'The list is already up to date.')
            : (changed ? `${changed} change(s) were saved.` : 'The list was already up to date.')}</p>${RS.runBody(result)}`,
          { apply: preview && changed > 0, log: !preview });
        refreshStatus();
        if (!preview) window.dispatchEvent(new CustomEvent('risk-list-changed', { detail: result }));
      } catch (error) { setMsg('rs-auto', error.message, 'bad'); }
    });
  }

  // ── Load a list by hand (paste / upload) ─────────────────────────────────
  let importFile = null;
  async function importList(preview, button) {
    if (dirty()) {
      setMsg('rs-imp', 'Save the settings first: the list uses the saved source settings.', 'warn');
      return;
    }
    const pasted = $('rs-imp-text').value;
    if (!importFile && !pasted.trim()) { setMsg('rs-imp', 'Paste the list or choose a file first.', 'warn'); return; }
    await withBusy(button, async () => {
      setMsg('rs-imp', 'Reading the list…');
      try {
        const content = importFile ? await importFile.text() : pasted;
        const body = { source: $('rs-imp-source').value, content, filename: importFile?.name || '', preview };
        const result = await send('/api/risk-sync/import', 'POST', body);
        setMsg('rs-imp', '');
        const changed = (result.added || 0) + (result.updated || 0) + (result.reactivated || 0) + (result.removed || 0);
        const found = result.found || 0;
        openDialog(preview ? 'Preview: nothing has been saved' : `Update #${result.run_id} finished`,
          `<p class="mb-2">${RS.pill(RS.STATUS, result.status)} ${found} countries in the list. ${preview
            ? (changed ? `${changed} change(s) would be made.` : 'The list is already up to date.')
            : (changed ? `${changed} change(s) were saved.` : 'The list was already up to date.')}</p>${RS.runBody(result)}`,
          { applyImport: preview && changed > 0, log: !preview });
        if (!preview) {
          refreshStatus();
          window.dispatchEvent(new CustomEvent('risk-list-changed', { detail: result }));
        }
      } catch (error) { setMsg('rs-imp', error.message, 'bad'); }
    });
  }

  async function refreshStatus() {
    try { showStatus(await api('/api/risk-sync/status').then(status => ({ ...status }))); } catch (_) { /* keep */ }
  }

  // ── Events ───────────────────────────────────────────────────────────────
  document.addEventListener('DOMContentLoaded', () => {
    ['rs-frequency', 'rs-enabled'].forEach(id => $(id).addEventListener('change', syncSchedule));
    document.querySelectorAll('[data-rs-save]').forEach(button => button.addEventListener('click', () => save(button)));
    $('rs-add').addEventListener('click', () => {
      $('rs-sources').querySelector('[data-empty]')?.remove();
      const card = sourceCard({ ...meta.default_source, name: '', enabled: true });
      $('rs-sources').appendChild(card);
      renumber();
      card.querySelector('[data-f="name"]').focus();
    });
    $('rs-sources').addEventListener('click', event => {
      const button = event.target.closest('[data-act]');
      if (!button) return;
      const card = button.closest('[data-source]');
      const action = button.dataset.act;
      if (action === 'remove') {
        const name = card.querySelector('[data-f="name"]').value || 'this source';
        if (!confirm(`Remove ${name}? Countries it added stay on the list.`)) return;
        card.remove();
      } else if (action === 'up' && card.previousElementSibling) {
        card.parentElement.insertBefore(card, card.previousElementSibling);
      } else if (action === 'down' && card.nextElementSibling) {
        card.parentElement.insertBefore(card.nextElementSibling, card);
      } else if (action === 'test') {
        testSource(card, button);
        return;
      } else if (action === 'by-hand') {
        // Pick this source in "Load a list by hand" and go there.
        if (card.dataset.id) $('rs-imp-source').value = card.dataset.id;
        $('rs-imp').closest('details').open = true;
        $('rs-imp').scrollIntoView({ behavior: 'smooth', block: 'start' });
        setTimeout(() => $('rs-imp-text').focus({ preventScroll: true }), 400);
        setMsg('rs-imp', 'Open the page in your browser, copy the list of countries and paste it here (or upload the saved page), then Preview changes.');
        return;
      }
      renumber();
    });
    $('rs-run').addEventListener('click', event => run(false, event.currentTarget));
    $('rs-preview').addEventListener('click', event => run(true, event.currentTarget));
    $('rs-dialog-close').addEventListener('click', () => $('rs-dialog').close());
    $('rs-dialog-apply').addEventListener('click', () => ($('rs-dialog-apply').dataset.mode === 'import'
      ? importList(false, $('rs-dialog-apply')) : run(false, $('rs-dialog-apply'))));
    $('rs-dialog-log').addEventListener('click', () => $('rs-dialog').close());
    $('rs-imp-file').addEventListener('change', event => {
      importFile = event.target.files[0] || null;
      if (importFile && importFile.size > 5 * 1024 * 1024) {
        setMsg('rs-imp', 'The file is larger than 5 MB.', 'bad');
        importFile = null;
        event.target.value = '';
      } else setMsg('rs-imp', importFile ? `${importFile.name} will be read (the pasted text is ignored).` : '');
    });
    $('rs-imp-preview').addEventListener('click', event => importList(true, event.currentTarget));
    $('rs-imp-apply').addEventListener('click', event => importList(false, event.currentTarget));
    window.addEventListener('beforeunload', event => { if (config && dirty()) { event.preventDefault(); event.returnValue = ''; } });
    load().catch(error => setMsg('rs-auto', error.message, 'bad'));
    setInterval(refreshStatus, 30000);
  });
})();

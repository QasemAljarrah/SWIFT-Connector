'use strict';
// =============================================================================
// High-risk country update log: progress of a running update, past updates and
// every country change. Uses $, api, send, setMsg, withBusy (cc-core.js) and RS.
// =============================================================================
(() => {
  let runFilter = '';
  let changeFilter = '';
  let searchTimer = null;
  let wasRunning = false;
  let timer = null;

  // ── Status / progress ────────────────────────────────────────────────────
  function showStatus(status) {
    const progress = status.progress;
    const running = !!status.running && !!progress;
    $('rl-state').dataset.state = running || status.enabled ? 'on' : 'off';
    $('rl-state').dataset.busy = String(running);
    $('rl-state-text').textContent = running ? 'Updating…' : status.enabled ? 'Automatic' : 'Manual only';
    $('rl-progress').hidden = !running;
    if (running) {
      const share = progress.total ? Math.round((progress.done / progress.total) * 100) : 0;
      $('rl-bar-fill').style.width = `${Math.max(share, 4)}%`;
      $('rl-bar').setAttribute('aria-valuenow', String(share));
      const seconds = Math.round(Date.now() / 1000 - progress.started_at);
      $('rl-progress-text').textContent = `${progress.step}${progress.source ? `: ${progress.source}` : ''} · `
        + `${progress.done} of ${progress.total} sources · ${seconds} s`;
    }
    const last = status.last_run;
    $('rl-last-when').innerHTML = last ? `${RS.when(last.started_at)} · ${RS.trigger(last)} · took ${RS.took(last)}` : 'No update has run yet.';
    $('rl-last-status').outerHTML = last ? RS.pill(RS.STATUS, last.status).replace('<span ', '<span id="rl-last-status" ')
      : '<span class="cc-result-pill" id="rl-last-status">–</span>';
    ['found', 'added', 'updated', 'reactivated', 'removed', 'skipped'].forEach(key => {
      $(`rl-${key}`).textContent = last ? (last[key] ?? 0) : '–';
    });
    $('rl-next').textContent = status.enabled && status.next_run
      ? `Next automatic update: ${RS.when(status.next_run)}.`
      : 'Automatic updates are off; updates run only when someone clicks "Update now".';
    if (wasRunning && !running) { loadRuns(); loadChanges(); }
    wasRunning = running;
    schedule(running ? 2000 : 30000);
  }

  function schedule(ms) {
    clearTimeout(timer);
    timer = setTimeout(refresh, ms);
  }

  async function refresh() {
    try { showStatus(await api('/api/risk-sync/status')); }
    catch (error) { setMsg('rl-runs', error.message, 'bad'); schedule(30000); }
  }

  // ── Updates ──────────────────────────────────────────────────────────────
  async function loadRuns() {
    try {
      const query = new URLSearchParams({ limit: '100' });
      if (runFilter) query.set('status', runFilter);
      const { items } = await api(`/api/risk-sync/runs?${query}`);
      setMsg('rl-runs', '');
      $('rl-runs').innerHTML = items.length ? items.map(run => `
        <tr>
          <td>${RS.when(run.started_at)}</td>
          <td>${RS.trigger(run)}</td>
          <td>${RS.pill(RS.STATUS, run.status)}${run.error ? `<div class="rs-row-error" title="${RS.esc(run.error)}">${RS.esc(run.error)}</div>` : ''}</td>
          <td class="text-end">${run.found}</td>
          <td class="text-end">${run.added || '<span class="muted">0</span>'}</td>
          <td class="text-end">${run.updated || '<span class="muted">0</span>'}</td>
          <td class="text-end">${run.reactivated || '<span class="muted">0</span>'}</td>
          <td class="text-end">${run.removed || '<span class="muted">0</span>'}</td>
          <td class="text-end">${run.skipped || '<span class="muted">0</span>'}</td>
          <td>${RS.took(run)}</td>
          <td class="text-end"><button type="button" class="btn btn-sm btn-outline-secondary" data-run="${run.run_id}">Details</button></td>
        </tr>`).join('') : `<tr><td colspan="11" class="muted">${runFilter ? 'No updates with this result.' : 'No update has run yet.'}</td></tr>`;
    } catch (error) { setMsg('rl-runs', error.message, 'bad'); }
  }

  async function openRun(id) {
    $('rl-dialog-title').textContent = `Update #${id}`;
    $('rl-dialog-body').innerHTML = '<p class="muted">Loading…</p>';
    setMsg('rl-dialog', '');
    $('rl-dialog').showModal();
    try {
      const run = await api(`/api/risk-sync/runs/${encodeURIComponent(id)}`);
      $('rl-dialog-title').innerHTML = `Update #${run.run_id} ${RS.pill(RS.STATUS, run.status)}`;
      $('rl-dialog-body').innerHTML = `<p class="muted mb-2">${RS.when(run.started_at)} · ${RS.trigger(run)} · took ${RS.took(run)}</p>${RS.runBody(run)}`;
    } catch (error) { setMsg('rl-dialog', error.message, 'bad'); }
  }

  // ── Changes ──────────────────────────────────────────────────────────────
  async function loadChanges() {
    try {
      const query = new URLSearchParams({ limit: '300' });
      if (changeFilter) query.set('action', changeFilter);
      const q = $('rl-search').value.trim();
      if (q) query.set('q', q);
      const { items } = await api(`/api/risk-sync/changes?${query}`);
      setMsg('rl-changes', '');
      $('rl-changes').innerHTML = items.length ? items.map(change => `
        <tr>
          <td class="text-nowrap">${RS.when(change.created_at)}</td>
          <td class="text-nowrap">${RS.country(change)}</td>
          <td>${RS.pill(RS.ACTION, change.action)}</td>
          <td>${RS.details(change)}</td>
          <td>${RS.esc(change.source_name || '')}</td>
          <td><button type="button" class="btn btn-link btn-sm p-0" data-run="${change.run_id}">#${change.run_id}</button></td>
        </tr>`).join('') : `<tr><td colspan="6" class="muted">${changeFilter || q ? 'No matching changes.' : 'No country has been changed yet.'}</td></tr>`;
    } catch (error) { setMsg('rl-changes', error.message, 'bad'); }
  }

  // ── Run now ──────────────────────────────────────────────────────────────
  async function runNow(button) {
    await withBusy(button, async () => {
      setMsg('rl-runs', '');
      const pending = send('/api/risk-sync/run', 'POST', {});
      schedule(600);                 // show the progress while it runs
      try {
        const result = await pending;
        await refresh();
        window.dispatchEvent(new CustomEvent('risk-list-changed', { detail: result }));
        openRun(result.run_id);
      } catch (error) { setMsg('rl-runs', error.message, 'bad'); refresh(); }
    });
  }

  document.addEventListener('DOMContentLoaded', () => {
    RS.filterGroup('rl-run-filter', value => { runFilter = value; loadRuns(); });
    RS.filterGroup('rl-change-filter', value => { changeFilter = value; loadChanges(); });
    $('rl-search').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadChanges, 300); });
    document.addEventListener('click', event => {
      const button = event.target.closest('[data-run]');
      if (button) openRun(button.dataset.run);
    });
    $('rl-dialog-close').addEventListener('click', () => $('rl-dialog').close());
    $('rl-run').addEventListener('click', event => runNow(event.currentTarget));
    window.addEventListener('risk-list-changed', () => { refresh(); loadRuns(); loadChanges(); });
    refresh();
    loadRuns();
    loadChanges();
    setInterval(() => { if (!wasRunning) { loadRuns(); loadChanges(); } }, 60000);
  });
})();

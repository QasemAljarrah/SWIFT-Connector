'use strict';
// =============================================================================
// High-risk country updates: helpers shared by the settings page and the log.
// =============================================================================
const RS = (() => {
  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));

  const STATUS = {
    OK: ['ok', 'Succeeded'], PARTIAL: ['warn', 'Partly failed'], FAILED: ['bad', 'Failed'],
    RUNNING: ['warn', 'Running'], PREVIEW: ['', 'Preview'],
  };
  const ACTION = {
    ADDED: ['ok', 'Added'], UPDATED: ['', 'Updated'], REACTIVATED: ['ok', 'Reactivated'],
    REMOVED: ['bad', 'Removed'], SKIPPED: ['warn', 'Skipped'],
  };
  const FIELD = {
    risk_category: 'Category', risk_level: 'Level', fatf_status: 'FATF status',
    action_required: 'Action', sanctions_regime: 'Sanctions', source_url: 'Source link',
  };

  function pill(map, key) {
    const [tone, label] = map[key] || ['', key || '–'];
    return `<span class="cc-result-pill ${tone}">${esc(label)}</span>`;
  }

  function when(value) {
    if (!value) return '–';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return esc(value);
    return date.toLocaleString(undefined, { year: 'numeric', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit' });
  }

  function took(run) {
    if (!run.started_at || !run.finished_at) return run.status === 'RUNNING' ? 'running…' : '–';
    const seconds = Math.max(0, (new Date(run.finished_at) - new Date(run.started_at)) / 1000);
    return seconds < 60 ? `${seconds.toFixed(seconds < 10 ? 1 : 0)} s` : `${Math.floor(seconds / 60)} min ${Math.round(seconds % 60)} s`;
  }

  function bytes(value) {
    if (value == null) return '–';
    return value < 1024 ? `${value} B` : value < 1048576 ? `${(value / 1024).toFixed(1)} KB` : `${(value / 1048576).toFixed(1)} MB`;
  }

  function trigger(run) {
    const how = { scheduled: 'Scheduled', manual: 'Manual', preview: 'Preview', import: 'Pasted / uploaded list' }[run.trigger] || run.trigger || '–';
    return run.requested_by ? `${esc(how)} <span class="muted">· ${esc(run.requested_by)}</span>` : esc(how);
  }

  /** "Category: Grey List → Black List" lines, or the reason a country was skipped/removed. */
  function details(change) {
    const d = change.details || {};
    const parts = [];
    if (d.reason) parts.push(esc(d.reason));
    const after = d.after || {};
    const before = d.before || {};
    Object.keys(after).forEach(key => {
      if (change.action === 'ADDED') {
        if (['risk_category', 'risk_level'].includes(key) && after[key]) parts.push(`${FIELD[key] || key}: <b>${esc(after[key])}</b>`);
        return;
      }
      if (key === 'source_url') return;
      parts.push(`${FIELD[key] || key}: ${before[key] ? `<s>${esc(before[key])}</s> → ` : ''}<b>${esc(after[key])}</b>`);
    });
    if (change.action === 'REACTIVATED' && !Object.keys(after).length) parts.push('Switched on again');
    return parts.join('<br>') || '<span class="muted">–</span>';
  }

  function country(change) {
    const code = change.iso_alpha2 || change.iso2 || '';
    return `<span class="rs-iso">${esc(code)}</span> ${esc(change.country_name || change.country || '')}`;
  }

  /** Per-source results and the change list of one run (log detail and preview). */
  function runBody(run) {
    const sources = (run.sources || []).map(source => `
      <tr>
        <td><b>${esc(source.name)}</b><div class="rs-url" title="${esc(source.url)}">${esc(source.url)}</div></td>
        <td>${source.status === 'OK' ? pill(STATUS, 'OK') : pill(STATUS, 'FAILED')}</td>
        <td>${esc(source.format || '–')} <span class="muted">· ${bytes(source.bytes)}</span></td>
        <td class="text-end">${source.found ?? '–'}</td>
        <td>${source.elapsed_ms != null ? `${(source.elapsed_ms / 1000).toFixed(1)} s` : '–'}</td>
      </tr>
      ${source.error ? `<tr class="rs-error-row"><td colspan="5">${esc(source.error)}</td></tr>` : ''}
      ${source.warning ? `<tr class="rs-warning-row"><td colspan="5"><span class="ds-status ds-status--warning">Check</span> ${esc(source.warning)}</td></tr>` : ''}
      ${(source.unknown || []).length ? `<tr><td colspan="5" class="muted">Not recognised: ${esc(source.unknown.join(', '))}</td></tr>` : ''}`).join('');
    const changes = (run.changes || []).filter(change => change.action);
    const counts = ['added', 'updated', 'reactivated', 'removed', 'skipped', 'unchanged']
      .map(key => `${run[key] || 0} ${key}`).join(' · ');
    return `
      ${run.error ? `<p class="rs-error">${esc(run.error)}</p>` : ''}
      <h3 class="cc-sub">Sources</h3>
      <div class="table-responsive"><table class="table table-sm mb-0 cc-gw-table">
        <thead><tr><th>Source</th><th>Download</th><th>Format</th><th class="text-end">Countries</th><th>Took</th></tr></thead>
        <tbody>${sources || '<tr><td colspan="5" class="muted">–</td></tr>'}</tbody></table></div>
      <h3 class="cc-sub mt-3">Changes <span class="muted">· ${counts}</span></h3>
      ${changes.length ? `<div class="table-responsive"><table class="table table-sm mb-0 cc-gw-table">
        <thead><tr><th>Country</th><th>Change</th><th>Details</th><th>Source</th></tr></thead>
        <tbody>${changes.map(change => `<tr><td>${country(change)}</td><td>${pill(ACTION, change.action)}</td>
          <td>${details(change)}</td><td>${esc(change.source_name || change.source || '')}</td></tr>`).join('')}</tbody>
      </table></div>` : '<p class="muted mb-0">No country was added, changed or removed.</p>'}`;
  }

  function filterGroup(id, onChange) {
    const group = document.getElementById(id);
    group?.addEventListener('click', event => {
      const button = event.target.closest('button[data-filter]');
      if (!button) return;
      group.querySelectorAll('button').forEach(item => item.setAttribute('aria-checked', String(item === button)));
      onChange(button.dataset.filter);
    });
  }

  return { esc, pill, when, took, bytes, trigger, details, country, runBody, filterGroup, STATUS, ACTION };
})();

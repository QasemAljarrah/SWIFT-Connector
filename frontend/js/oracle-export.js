'use strict';
// =============================================================================
// Oracle export: settings, connection test, automatic sending and send log.
// Uses $, api, send and setMsg/setChip from cc-core.js.
// =============================================================================
(() => {
  const VALUE_KEYS = ['country_code', 'inst_code', 'bra_code', 'initial_status', 'aml_scenario_code',
    'filter_method', 'minimum_score', 'line_value', 'tag_no', 'req_id', 'aml_rule_code', 'fields_scenario_code', 'cus_num_format', 'parameter_code_format',
    'mx_aml_scenario_code', 'mx_aml_rule_code', 'mx_fields_scenario_code'];
  const STATUS_PILL = { SENT: ['ok', 'Sent'], FAILED: ['bad', 'Failed'], WAITING: ['warn', 'Waiting'] };
  const DEFAULT_AFTER = 'DECLARE P_STATUS NUMBER; BEGIN FILL_PIO_WATCH_SDN_AKA_HIS(400, 1, P_STATUS); END;';
  let filter = '';
  let refreshTimer = null;

  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));

  function when(value) {
    if (!value) return '–';
    const date = typeof value === 'number' ? new Date(value * 1000) : new Date(value);
    if (Number.isNaN(date.getTime())) return '–';
    const today = new Date().toDateString() === date.toDateString();
    return today ? date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
      : date.toLocaleString([], { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
  }

  // ---- settings form -------------------------------------------------------
  function fillForm(config) {
    $('ox-enabled').checked = !!config.enabled;
    $('ox-from').value = config.send_from || '';
    $('ox-interval').value = String(config.interval_seconds || 30);
    $('ox-dsn').value = config.dsn || '';
    $('ox-user').value = config.username || '';
    $('ox-pass').value = '';
    $('ox-pass').placeholder = config.has_password ? 'Saved (leave empty to keep it)' : '';
    $('ox-schema').value = config.schema || '';
    $('ox-customers').value = config.customers_table || '';
    $('ox-watchlist').value = config.watchlist_table || '';
    $('ox-fields').value = config.fields_table || '';
    $('ox-fields-enabled').checked = config.fields_enabled !== false;
    VALUE_KEYS.forEach(key => { $(`ox-v-${key}`).value = config.values?.[key] ?? ''; });
    $('ox-after-enabled').checked = config.after_insert_enabled !== false;
    $('ox-after-sql').value = config.after_insert_sql || '';
    $('ox-decision-enabled').checked = config.decision_enabled !== false;
    $('ox-decision-block').value = config.decision_block_status ?? '4';
    $('ox-decision-release').value = config.decision_release_status ?? '2';
    syncAfter();
  }

  function syncAfter() {
    $('ox-after-sql').disabled = !$('ox-after-enabled').checked;
    $('ox-after-label').textContent = $('ox-after-enabled').checked ? 'On' : 'Off';
    $('ox-fields-label').textContent = $('ox-fields-enabled').checked ? 'On' : 'Off';
    $('ox-sql-fields').disabled = !$('ox-fields-enabled').checked;
    $('ox-decision-label').textContent = $('ox-decision-enabled').checked ? 'On' : 'Off';
  }

  // ---- editable INSERT statements -----------------------------------------
  const STATEMENT_KEYS = ['customers', 'watchlist', 'fields'];
  let statementDefaults = null;          // the statements built from the table settings
  const squash = sql => String(sql || '').replace(/;\s*$/, '').replace(/\s+/g, ' ').trim().toUpperCase();

  function markEdited(key) {
    const edited = !!statementDefaults && squash($(`ox-sql-${key}`).value) !== squash(statementDefaults[key]);
    document.querySelector(`[data-custom="${key}"]`).hidden = !edited;
    document.querySelector(`[data-reset="${key}"]`).hidden = !edited;
  }

  let decisionDefault = '';
  function showStatements(statements) {
    if (!statements) return;
    statementDefaults = statements.defaults || {};
    decisionDefault = statements.decision_default || '';
    $('ox-decision-sql').value = statements.decision || decisionDefault;
    STATEMENT_KEYS.forEach(key => {
      $(`ox-sql-${key}`).value = statements[key] || '';
      document.querySelector(`[data-binds="${key}"]`).innerHTML = (statements.binds?.[key] || [])
        .map(name => `<button type="button" class="ox-bind" data-bind="${key}" title="Insert :${name}">:${name}</button>`).join('');
      markEdited(key);
    });
  }

  // An unchanged statement is sent as "" so it keeps following the table names.
  function statementValue(key) {
    const text = $(`ox-sql-${key}`).value.trim();
    return statementDefaults && squash(text) === squash(statementDefaults[key]) ? '' : text;
  }

  function readForm() {
    const values = {};
    VALUE_KEYS.forEach(key => { values[key] = $(`ox-v-${key}`).value.trim(); });
    const body = {
      enabled: $('ox-enabled').checked,
      send_from: $('ox-from').value || null,
      interval_seconds: Number($('ox-interval').value),
      dsn: $('ox-dsn').value.trim(),
      username: $('ox-user').value.trim(),
      schema: $('ox-schema').value.trim(),
      customers_table: $('ox-customers').value.trim(),
      watchlist_table: $('ox-watchlist').value.trim(),
      fields_table: $('ox-fields').value.trim(),
      fields_enabled: $('ox-fields-enabled').checked,
      values,
      after_insert_enabled: $('ox-after-enabled').checked,
      after_insert_sql: $('ox-after-sql').value.trim(),
      decision_enabled: $('ox-decision-enabled').checked,
      decision_block_status: $('ox-decision-block').value.trim(),
      decision_release_status: $('ox-decision-release').value.trim(),
    };
    if (statementDefaults) {          // unchanged = "" so it keeps following the customers table name
      const query = $('ox-decision-sql').value.trim();
      body.decision_sql = squash(query) === squash(decisionDefault) ? '' : query;
    }
    if (statementDefaults) STATEMENT_KEYS.forEach(key => { body[`${key}_sql`] = statementValue(key); });
    if ($('ox-pass').value) body.password = $('ox-pass').value;
    return body;
  }

  function showStatus(status) {
    const on = !!status?.enabled;
    $('ox-state').dataset.state = on ? 'on' : 'off';
    $('ox-state-text').textContent = !status?.driver ? 'Oracle driver missing' : on ? 'Sending automatically' : 'Off';
    $('ox-enabled-label').textContent = on ? 'On' : 'Off';
    $('ox-last').textContent = status?.last_run ? when(status.last_run) : '–';
    $('ox-last').title = status?.last_error ? `Last error: ${status.last_error}` : '';
  }

  async function save(sectionMsg, body = readForm()) {
    try {
      const data = await send('/api/oracle-export/config', 'POST', body);
      fillForm(data.config);
      showStatus(data.status);
      showStatements(data.statements);
      setMsg(sectionMsg, 'Saved.', 'ok');
      loadLog();
      return true;
    } catch (error) {
      setMsg(sectionMsg, error.message, 'bad');
      return false;
    }
  }

  // ---- connection test -----------------------------------------------------
  async function testConnection() {
    const list = $('ox-checks');
    list.hidden = true;
    setChip('ox-chip', 'Testing…');
    setMsg('ox-conn', 'Connecting to Oracle…');
    try {
      const body = readForm();
      delete body.enabled;
      const result = await send('/api/oracle-export/test', 'POST', body);
      setChip('ox-chip', result.ok ? 'Connected' : 'Failed', result.ok ? 'ok' : 'bad');
      setMsg('ox-conn', result.message, result.ok ? 'ok' : 'bad');
      if (result.tables?.length) {
        list.innerHTML = result.tables.map(item =>
          `<li><span class="cc-result-pill ${item.ok ? 'ok' : 'bad'}">${item.ok ? 'Ready' : 'Problem'}</span>`
          + `<code>${esc(item.table)}</code><span class="muted">${item.ok ? '' : esc(item.message)}</span></li>`).join('');
        list.hidden = false;
      }
    } catch (error) {
      setChip('ox-chip', 'Failed', 'bad');
      setMsg('ox-conn', error.message, 'bad');
    }
  }

  // ---- log -----------------------------------------------------------------
  const selected = new Set();
  let deleteIds = null;                  // ids shown in the delete confirmation

  function syncSelection() {
    const boxes = [...document.querySelectorAll('#ox-rows [data-pick]')];
    $('ox-delete-selected').disabled = !selected.size;
    $('ox-delete-selected').textContent = selected.size ? `Delete selected (${selected.size})` : 'Delete selected';
    $('ox-check-all').checked = boxes.length > 0 && boxes.every(box => box.checked);
    $('ox-check-all').indeterminate = selected.size > 0 && !$('ox-check-all').checked;
  }

  function statusDetail(item) {
    if (item.status === 'SENT') {
      const extra = item.after_status == null ? ''
        : /^-?\d+(\.\d+)?$/.test(item.after_status) ? ` · P_STATUS ${item.after_status}` : ` · ${item.after_status}`;
      return esc(`${item.customers} customer · ${item.matches} match rows${extra} · ${when(item.sent_at)}`);
    }
    if (item.status === 'FAILED') return `${esc(item.error || 'Failed')}${item.attempts ? ` (attempt ${item.attempts})` : ''}`;
    return '';
  }

  function renderRows(items) {
    const body = $('ox-rows');
    const visible = new Set(items.map(item => String(item.result_id)));
    [...selected].forEach(id => { if (!visible.has(id)) selected.delete(id); });
    if (!items.length) {
      const empty = { WAITING: 'Nothing is waiting.', SENT: 'Nothing has been sent yet.', FAILED: 'No failures.' }[filter]
        || 'No possible matches since the start date.';
      body.innerHTML = `<tr><td colspan="8" class="muted">${empty}</td></tr>`;
      syncSelection();
      return;
    }
    body.innerHTML = items.map(item => {
      const [tone, label] = STATUS_PILL[item.status] || ['', item.status];
      const id = String(item.result_id);
      const send = item.status === 'SENT' ? '' :
        `<button type="button" class="btn btn-outline-primary" data-send="${id}">${item.status === 'FAILED' ? 'Retry' : 'Send'}</button>`;
      return `<tr>
        <td class="ox-check"><input type="checkbox" class="form-check-input" data-pick="${id}" ${selected.has(id) ? 'checked' : ''} aria-label="Select result ${id}"></td>
        <td>${when(item.screened_at)}</td>
        <td class="font-monospace">${esc(item.message_reference || '–')}<div class="muted small">${esc(item.message_type || '')}</div></td>
        <td class="ox-name" title="${esc(item.names || '')}">${esc(item.names || '–')}</td>
        <td>${item.total_detections ?? '–'}</td>
        <td><span class="cc-result-pill ${tone}">${label}</span></td>
        <td class="ox-detail ${item.status === 'FAILED' ? 'bad' : ''}">${statusDetail(item)}</td>
        <td class="ox-actions">${item.status === 'SENT' ? '' : `<button type="button" class="btn btn-outline-secondary" data-preview="${id}">Preview</button> `}${send}
          <button type="button" class="btn btn-outline-danger" data-delete="${id}">Delete</button></td>
      </tr>`;
    }).join('');
    syncSelection();
  }

  async function loadLog() {
    try {
      const data = await api(`/api/oracle-export/log?limit=100${filter ? `&status=${filter}` : ''}`);
      $('ox-sent-today').textContent = data.counts.sent_today;
      $('ox-waiting').textContent = data.counts.waiting;
      $('ox-failed').textContent = data.counts.failed;
      showStatus(data.status);
      renderRows(data.items);
    } catch (error) {
      setMsg('ox-log', error.message, 'bad');
      $('ox-rows').innerHTML = '<tr><td colspan="8" class="muted">The log could not be loaded.</td></tr>';
    }
  }

  async function sendOne(button) {
    const id = button.dataset.send;
    button.disabled = true;
    button.textContent = 'Sending…';
    try {
      const result = await send(`/api/oracle-export/send/${id}`, 'POST');
      const which = (result.result_ids || [id]).join(', ');
      setMsg('ox-log', !result.ok ? `Results ${which} were not sent: ${result.error}`
        : result.matches ? `Message sent (results ${which}): ${result.customers} customer and ${result.matches} match rows.`
          : `Results ${which}: ${result.after_status || 'nothing new to send'}.`, result.ok ? 'ok' : 'bad');
    } catch (error) {
      setMsg('ox-log', error.message, 'bad');
    }
    loadLog();
  }

  function dialogMode(deleting) {
    document.querySelector('.ox-del-oracle').hidden = !deleting;
    $('ox-del-confirm').hidden = !deleting;
    $('ox-del-oracle').checked = false;
  }

  async function preview(id) {
    const dialog = $('ox-preview');
    dialogMode(false);
    $('ox-preview-title').textContent = 'Statements that will be sent for this message';
    $('ox-preview-sql').textContent = 'Loading…';
    setMsg('ox-preview', '');
    if (!dialog.open) dialog.showModal();
    try {
      const data = await api(`/api/oracle-export/preview/${id}`);
      $('ox-preview-title').textContent = `Message ${data.reference || ''} · results ${(data.result_ids || [id]).join(', ')}`;
      $('ox-preview-sql').textContent = data.sql;
      setMsg('ox-preview', `${data.customers.length} customer row(s), ${data.matches.length} match row(s), `
        + `${(data.fields || []).length} screened field row(s).`);
    } catch (error) {
      $('ox-preview-sql').textContent = '';
      setMsg('ox-preview', error.message, 'bad');
    }
  }

  // Delete: first show what happens (log entries + the Oracle DELETEs), then confirm.
  async function askDelete(ids) {
    const dialog = $('ox-preview');
    dialogMode(true);
    deleteIds = null;
    $('ox-del-confirm').disabled = true;
    $('ox-preview-title').textContent = 'Delete from the send log';
    $('ox-preview-sql').textContent = 'Loading…';
    setMsg('ox-preview', '');
    if (!dialog.open) dialog.showModal();
    try {
      const plan = await send('/api/oracle-export/delete', 'POST', { result_ids: ids, preview: true });
      deleteIds = plan.result_ids;
      const extra = plan.result_ids.length > ids.length ? ' (with the rest of the same message)' : '';
      $('ox-preview-title').textContent = `Delete ${plan.result_ids.length} log entr${plan.result_ids.length === 1 ? 'y' : 'ies'}${extra}`;
      $('ox-preview-sql').textContent = plan.oracle_statements
        ? `-- Run in Oracle only if "Also delete these rows from Oracle" is ticked:\n\n${plan.sql}`
        : '-- Nothing was inserted into Oracle for these entries.';
      document.querySelector('.ox-del-oracle').hidden = !plan.oracle_statements;
      setMsg('ox-preview', `Results ${plan.result_ids.join(', ')} leave the log and are not sent again.`);
      $('ox-del-confirm').disabled = false;
    } catch (error) {
      $('ox-preview-sql').textContent = '';
      setMsg('ox-preview', error.message, 'bad');
    }
  }

  async function confirmDelete() {
    if (!deleteIds) return;
    const oracle = $('ox-del-oracle').checked;
    $('ox-del-confirm').disabled = true;
    setMsg('ox-preview', oracle ? 'Deleting from Oracle…' : 'Removing…');
    try {
      const result = await send('/api/oracle-export/delete', 'POST', { result_ids: deleteIds, oracle });
      deleteIds.forEach(id => selected.delete(String(id)));
      $('ox-preview').close();
      setMsg('ox-log', `Removed ${result.removed} log entr${result.removed === 1 ? 'y' : 'ies'}`
        + (oracle ? ` and deleted ${result.oracle_rows_deleted} row(s) from Oracle.` : '.'), 'ok');
      loadLog();
    } catch (error) {
      setMsg('ox-preview', error.message, 'bad');
      $('ox-del-confirm').disabled = false;
    }
  }

  // ---- events --------------------------------------------------------------
  $('ox-enabled').addEventListener('change', async event => {
    const ok = await save('ox-auto');
    if (!ok) event.target.checked = !event.target.checked;
    else setMsg('ox-auto', event.target.checked ? 'Automatic sending is on.' : 'Automatic sending is off.', 'ok');
  });
  ['ox-from', 'ox-interval'].forEach(id => $(id).addEventListener('change', () => save('ox-auto')));
  document.querySelectorAll('[data-ox-save]').forEach(button => button.addEventListener('click', () =>
    withBusy(button, () => save(button.closest('section').id.replace(/^ox-(conn|values|sql|decision)$/, 'ox-$1')))));
  $('ox-after-enabled').addEventListener('change', syncAfter);
  $('ox-decision-enabled').addEventListener('change', syncAfter);
  $('ox-decision-default').addEventListener('click', () => {
    $('ox-decision-sql').value = decisionDefault;
    setMsg('ox-decision', 'Default restored. Press Save settings to keep it.');
  });
  $('ox-fields-enabled').addEventListener('change', syncAfter);
  STATEMENT_KEYS.forEach(key => $(`ox-sql-${key}`).addEventListener('input', () => markEdited(key)));
  $('ox-sql').addEventListener('click', event => {
    const chip = event.target.closest('[data-bind]');
    if (chip) {                                   // insert :NAME at the cursor
      const box = $(`ox-sql-${chip.dataset.bind}`);
      if (box.disabled) return;
      const start = box.selectionStart ?? box.value.length;
      const end = box.selectionEnd ?? start;
      box.setRangeText(chip.textContent, start, end, 'end');
      box.focus();
      markEdited(chip.dataset.bind);
      return;
    }
    const reset = event.target.closest('[data-reset]');
    if (reset && statementDefaults) {
      const key = reset.dataset.reset;
      $(`ox-sql-${key}`).value = statementDefaults[key] || '';
      markEdited(key);
      setMsg('ox-sql', 'Default restored. Press Save settings to keep it.');
    }
  });
  $('ox-after-default').addEventListener('click', () => {
    $('ox-after-sql').value = DEFAULT_AFTER;
    $('ox-after-enabled').checked = true;
    syncAfter();
    setMsg('ox-sql', 'Default restored. Press Save settings to keep it.');
  });
  $('ox-test').addEventListener('click', event => withBusy(event.currentTarget, testConnection));
  $('ox-run').addEventListener('click', event => withBusy(event.currentTarget, async () => {
    setMsg('ox-auto', 'Sending…');
    try {
      const result = await send('/api/oracle-export/run', 'POST');
      const text = result.sent || result.failed
        ? `Sent ${result.sent}, failed ${result.failed}.${result.errors?.length ? ` ${result.errors[0]}` : ''}`
        : 'Nothing was waiting.';
      setMsg('ox-auto', text, result.failed ? 'bad' : 'ok');
    } catch (error) {
      setMsg('ox-auto', error.message, 'bad');
    }
    loadLog();
  }));
  document.querySelector('.ox-filter').addEventListener('click', event => {
    const button = event.target.closest('button[data-filter]');
    if (!button) return;
    filter = button.dataset.filter;
    document.querySelectorAll('.ox-filter button').forEach(b => b.setAttribute('aria-checked', String(b === button)));
    loadLog();
  });
  $('ox-rows').addEventListener('change', event => {
    const box = event.target.closest('[data-pick]');
    if (!box) return;
    if (box.checked) selected.add(box.dataset.pick); else selected.delete(box.dataset.pick);
    syncSelection();
  });
  $('ox-check-all').addEventListener('change', event => {
    document.querySelectorAll('#ox-rows [data-pick]').forEach(box => {
      box.checked = event.target.checked;
      if (box.checked) selected.add(box.dataset.pick); else selected.delete(box.dataset.pick);
    });
    syncSelection();
  });
  $('ox-delete-selected').addEventListener('click', () => askDelete([...selected].map(Number)));
  $('ox-del-confirm').addEventListener('click', confirmDelete);
  $('ox-rows').addEventListener('click', event => {
    const deleteButton = event.target.closest('[data-delete]');
    if (deleteButton) return askDelete([Number(deleteButton.dataset.delete)]);
    const sendButton = event.target.closest('[data-send]');
    if (sendButton) return sendOne(sendButton);
    const previewButton = event.target.closest('[data-preview]');
    if (previewButton) preview(previewButton.dataset.preview);
  });
  $('ox-preview-close').addEventListener('click', () => $('ox-preview').close());
  $('ox-preview').addEventListener('click', event => { if (event.target === event.currentTarget) event.currentTarget.close(); });
  $('ox-preview-copy').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText($('ox-preview-sql').textContent);
      setMsg('ox-preview', 'Copied.', 'ok');
    } catch (_) {
      setMsg('ox-preview', 'Copy failed: select the text and press Ctrl+C.', 'bad');
    }
  });

  async function init() {
    try {
      const data = await api('/api/oracle-export');
      fillForm(data.config);
      showStatus(data.status);
      showStatements(data.statements);
      if (!data.status.driver) setMsg('ox-conn', 'The Oracle driver (python-oracledb) is not installed on the server.', 'bad');
    } catch (error) {
      setMsg('ox-auto', error.message, 'bad');
    }
    loadLog();
    refreshTimer = setInterval(() => { if (!document.hidden) loadLog(); }, 15000);
  }
  init();
})();

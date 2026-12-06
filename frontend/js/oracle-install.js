'use strict';
// =============================================================================
// System Configuration · Install on Oracle: a four-step wizard that creates the
// connector's database tables on Oracle from the live PostgreSQL structure.
//   1 Connect (check rights)  2 Choose tables  3 Review script  4 Install & verify
// Administrators only (the server refuses everyone else). The Oracle password is
// sent with each step and never stored, unless the saved Oracle Export
// connection is used.
// =============================================================================
(() => {
  const panel = document.getElementById('panel-oracleinstall');
  if (!panel) return;
  const $ = id => document.getElementById(id);
  const wiz = { step: 1, target: null, tables: [], script: '', files: [], loaded: false };
  const mode = () => panel.querySelector('input[name="oi-conn"]:checked').value;   // download | export | other
  const downloadOnly = () => mode() === 'download';

  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  async function call(path, body) {
    const options = { credentials: 'same-origin', cache: 'no-store', headers: {} };
    if (body !== undefined) {
      options.method = 'POST';
      options.headers = { 'Content-Type': 'application/json', 'X-CSRF-Token': await window.SwiftUI.csrfToken() };
      options.body = JSON.stringify(body);
    }
    const response = await fetch(path, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `Request failed (${response.status})`);
    return data;
  }
  const say = (id, text, tone = '') => { const node = $(id); node.textContent = text; node.className = `cc-msg ${tone}`; };

  function go(step) {
    wiz.step = step;
    panel.querySelectorAll('.oi-pane').forEach(pane => { pane.hidden = Number(pane.dataset.pane) !== step; });
    panel.querySelectorAll('.oi-steps li').forEach(item => {
      const n = Number(item.dataset.step);
      item.classList.toggle('current', n === step);
      item.classList.toggle('done', n < step);
      item.setAttribute('aria-current', n === step ? 'step' : 'false');
    });
    panel.querySelector(`.oi-pane[data-pane="${step}"] button, .oi-pane[data-pane="${step}"] input`)?.focus();
  }
  panel.querySelectorAll('[data-back]').forEach(button => button.addEventListener('click', () => go(Number(button.dataset.back))));

  function connection() {
    if (mode() === 'export') return { use_export_connection: true };
    return { dsn: $('oi-dsn').value.trim(), username: $('oi-user').value.trim(), password: $('oi-pass').value };
  }
  function options() {
    return {
      ...connection(),
      tables: [...panel.querySelectorAll('#oi-tables input:checked')].map(box => box.value),
      prefix: $('oi-prefix').value.trim(),
      tablespace: downloadOnly() ? $('oi-tablespace-name').value.trim() : $('oi-tablespace').value,
      include_indexes: $('oi-indexes').checked, include_foreign_keys: $('oi-fks').checked,
      skip_existing: $('oi-skip').checked, max_name_length: wiz.target?.max_name_length || 128,
    };
  }

  async function load() {
    if (wiz.loaded) return;
    wiz.loaded = true;
    try {
      const data = await call('/api/oracle-install/structure');
      wiz.tables = data.tables;
      const exp = data.export_connection;
      $('oi-export-conn').textContent = exp.dsn ? `${exp.username || '?'} @ ${exp.dsn}${exp.has_password ? '' : ' (no password saved)'}`
        : 'Not set up yet: use "Another Oracle user"';
      const list = $('oi-tables');
      list.replaceChildren(...wiz.tables.map(table => {
        const label = el('label', 'oi-table');
        const box = el('input', 'form-check-input');
        box.type = 'checkbox';
        box.value = table.name;
        box.checked = true;
        label.append(box, el('span', 'oi-table-name', table.name),
          el('small', '', `${table.columns} columns · ${table.indexes} indexes`));
        return label;
      }));
      $('oi-table-count').textContent = `Tables from PostgreSQL schema "${data.source_schema}" (${wiz.tables.length})`;
    } catch (error) {
      say('oi-check-msg', error.message, 'err');
    }
  }

  // The chosen path shapes the rest of the wizard: "download only" has no step 4 and no Install button.
  function applyMode() {
    const only = downloadOnly();
    $('oi-other').hidden = mode() !== 'other';
    $('oi-download-opts').hidden = !only;
    $('oi-check').textContent = only ? 'Continue' : 'Connect and check';
    $('oi-ts-pick').hidden = only;
    $('oi-ts-type').hidden = !only;
    $('oi-skip-label').hidden = only;
    $('oi-install').hidden = only;
    panel.querySelector('.oi-steps li[data-step="4"]').hidden = only;
    if (only) $('oi-target').hidden = true;
    say('oi-check-msg', '');
  }
  panel.querySelectorAll('input[name="oi-conn"]').forEach(radio => radio.addEventListener('change', applyMode));
  applyMode();

  $('oi-check').addEventListener('click', async () => {
    if (downloadOnly()) {                       // no connection: only the name length matters
      wiz.target = { max_name_length: Number($('oi-version').value) };
      go(2);
      return;
    }
    say('oi-check-msg', 'Connecting…', 'busy');
    $('oi-check').disabled = true;
    try {
      const target = await call('/api/oracle-install/check', connection());
      wiz.target = target;
      const facts = $('oi-target');
      const rows = [
        ['Oracle', target.version || '–'], ['User / schema', `${target.user} / ${target.schema}`],
        ['Can create tables', target.can_create_table ? 'Yes' : 'No'],
        ['Tablespace', (target.default_tablespace || '–') + (target.unlimited_tablespace ? ' (unlimited)' : target.quota_tablespaces.length ? ` (quota on ${target.quota_tablespaces.join(', ')})` : ' (no quota)')],
        ['Tables already there', String(target.existing_tables.length)],
        ['Name length', `${target.max_name_length} characters`],
      ];
      facts.replaceChildren(...rows.flatMap(([term, value]) => [el('dt', '', term), el('dd', '', value)]));
      facts.hidden = false;
      const select = $('oi-tablespace');
      select.replaceChildren(new Option(`Default${target.default_tablespace ? ` (${target.default_tablespace})` : ''}`, ''),
        ...target.quota_tablespaces.filter(name => name !== target.default_tablespace).map(name => new Option(name, name)));
      if (!target.can_create_table) {
        say('oi-check-msg', `Connected, but ${target.user} may not create tables. Ask the DBA for CREATE TABLE and a tablespace quota.`, 'err');
        return;
      }
      if (!target.unlimited_tablespace && !target.quota_tablespaces.length) {
        say('oi-check-msg', 'Connected, but this user has no tablespace quota, so tables cannot store rows. Ask the DBA for a quota.', 'err');
      } else {
        say('oi-check-msg', 'Connected.', 'ok');
      }
      go(2);
    } catch (error) {
      say('oi-check-msg', error.message, 'err');
    } finally {
      $('oi-check').disabled = false;
    }
  });

  $('oi-all').addEventListener('click', () => panel.querySelectorAll('#oi-tables input').forEach(box => { box.checked = true; }));
  $('oi-none').addEventListener('click', () => panel.querySelectorAll('#oi-tables input').forEach(box => { box.checked = false; }));

  $('oi-build').addEventListener('click', async () => {
    say('oi-build-msg', 'Building…', 'busy');
    try {
      const result = await call('/api/oracle-install/script', options());
      wiz.script = result.script;
      const count = kind => result.statements.filter(item => item.kind === kind).length;
      $('oi-counts').replaceChildren(...[['Tables', count('TABLE')], ['Indexes', count('INDEX')], ['Foreign keys', count('FOREIGN KEY')],
        ['Notes', result.notes.length]].map(([label, value]) => {
        const box = el('div', 'oi-count');
        box.append(el('strong', '', String(value)), el('span', '', label));
        return box;
      }));
      $('oi-notes-title').textContent = `${result.notes.length} item(s) not created the same way on Oracle`;
      $('oi-notes').replaceChildren(...result.notes.map(note => el('li', '', note)));
      $('oi-notes-box').hidden = !result.notes.length;
      $('oi-script').textContent = result.script;
      wiz.files = result.files || [];
      $('oi-files').replaceChildren(...wiz.files.map((file, index) => {
        const item = el('li', `oi-file${file.file.startsWith('99_') ? ' danger' : ''}`);
        const button = el('button', 'btn btn-outline-secondary btn-sm', 'Download');
        button.type = 'button';
        button.setAttribute('aria-label', `Download ${file.file}`);
        button.addEventListener('click', () => save(new Blob([file.content], { type: 'text/plain' }), file.file));
        const kb = Math.max(1, Math.round(new Blob([file.content]).size / 1024));
        item.append(el('span', 'oi-file-name', `${file.file}  ·  ${kb} KB`), el('small', '', `${file.title}: ${file.description}`), button);
        if (index === 0) button.className = 'btn btn-primary btn-sm';
        return item;
      }));
      say('oi-build-msg', '');
      go(3);
    } catch (error) {
      say('oi-build-msg', error.message, 'err');
    }
  });

  function save(blob, name) {
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = name;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }

  $('oi-zip').addEventListener('click', async () => {
    const button = $('oi-zip');
    button.disabled = true;
    say('oi-install-msg', 'Preparing the .zip…', 'busy');
    try {
      const response = await fetch('/api/oracle-install/download', {
        method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': await window.SwiftUI.csrfToken() },
        body: JSON.stringify(options()),
      });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(typeof data.detail === 'string' ? data.detail : `Download failed (${response.status})`);
      }
      const name = /filename="([^"]+)"/.exec(response.headers.get('Content-Disposition') || '')?.[1] || 'swift_connector_oracle.zip';
      save(await response.blob(), name);
      say('oi-install-msg', `Downloaded ${name}.`, 'ok');
    } catch (error) {
      say('oi-install-msg', error.message, 'err');
    } finally {
      button.disabled = false;
    }
  });

  $('oi-install').addEventListener('click', async () => {
    const chosen = options();
    if (!window.confirm(`Create ${chosen.tables.length} table(s) on Oracle as ${wiz.target?.user || 'this user'}? `
      + (chosen.skip_existing ? 'Existing tables are left unchanged.' : ''))) return;
    say('oi-install-msg', 'Installing… this can take a minute.', 'busy');
    $('oi-install').disabled = true;
    try {
      const outcome = await call('/api/oracle-install/install', chosen);
      const c = outcome.counts;
      $('oi-result-counts').replaceChildren(...[['Created', c.CREATED, 'ok'], ['Already there', c.EXISTS, ''], ['Failed', c.FAILED, c.FAILED ? 'bad' : 'ok']]
        .map(([label, value, tone]) => {
          const box = el('div', `oi-count ${tone}`);
          box.append(el('strong', '', String(value)), el('span', '', label));
          return box;
        }));
      $('oi-results').replaceChildren(...outcome.results.map(item => {
        const row = el('tr');
        const status = el('td');
        status.append(el('span', `cc-result-pill ${item.status === 'CREATED' ? 'ok' : item.status === 'FAILED' ? 'bad' : 'warn'}`,
          { CREATED: 'Created', EXISTS: 'Already there', FAILED: 'Failed' }[item.status]));
        row.append(el('td', 'font-monospace small', item.name), el('td', '', item.kind.toLowerCase()), status, el('td', 'small', item.message));
        return row;
      }));
      $('oi-verify').replaceChildren(...outcome.verify.map(item => {
        const row = el('tr');
        row.append(el('td', '', item.table), el('td', 'font-monospace small', item.oracle_table), el('td', 'num', String(item.columns)),
          el('td', 'num', item.oracle_columns == null ? '–' : String(item.oracle_columns)),
          el('td', item.ok ? 'text-success' : 'text-danger', item.ok ? 'OK' : 'Different'));
        return row;
      }));
      say('oi-install-msg', '');
      go(4);
    } catch (error) {
      say('oi-install-msg', error.message, 'err');
    } finally {
      $('oi-install').disabled = false;
    }
  });

  // Load when the tab is opened; administrators only (others do not see the tab).
  const start = async () => {
    const me = window.SwiftAccount || (await new Promise(resolve => {
      document.addEventListener('swift:account', event => resolve(event.detail), { once: true });
      setTimeout(() => resolve(null), 4000);
    }));
    if (me && !me.is_admin) {
      document.getElementById('tab-oracleinstall')?.remove();
      panel.remove();
      try {                                      // keep the tab bar's own list in step
        ccTabs.tabs = ccTabs.tabs.filter(tab => tab.isConnected);
        ccTabs.names = ccTabs.tabs.map(tab => tab.dataset.tab);
      } catch (_) { /* tab bar not set up */ }
      return;
    }
    const tab = document.getElementById('tab-oracleinstall');
    tab?.addEventListener('click', load);
    if (!panel.hidden) load();
  };
  start();
})();

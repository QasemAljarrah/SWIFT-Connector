'use strict';
// =============================================================================
// BIC Directory · load the SWIFTRef BIC directory file by hand.
// The file is sent as the raw request body to POST /api/bic-directory/import
// (permission bic.manage). The server checks the whole file before it changes
// anything; a FULL file replaces the directory, a DELTA file applies its changes.
// =============================================================================
(() => {
  const button = document.getElementById('bic-load-btn');
  const dialog = document.getElementById('bic-load-dialog');
  if (!button || !dialog) return;
  const $ = id => document.getElementById(id);
  const input = $('bic-file');
  const drop = $('bic-drop');
  const start = $('bic-load-start');
  const cancel = $('bic-load-cancel');
  const progress = $('bic-load-progress');
  const bar = $('bic-load-bar');
  const barWrap = $('bic-load-bar-wrap');
  const step = $('bic-load-step');
  const error = $('bic-load-error');
  const result = $('bic-load-result');
  const MAX = 600 * 1024 * 1024;
  let file = null;
  let request = null;
  let done = false;

  const size = bytes => (bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`);
  const num = value => Number(value || 0).toLocaleString();

  function reset() {
    file = null;
    done = false;
    input.value = '';
    drop.classList.remove('has-file', 'is-over');
    drop.hidden = false;
    $('bic-drop-title').innerHTML = 'Drop the file here or <u>browse</u>';
    $('bic-drop-hint').textContent = 'e.g. BICDIR2018_V1_FULL_20220527.txt · up to 600 MB';
    progress.classList.add('d-none');
    error.classList.add('d-none');
    result.classList.add('d-none');
    result.replaceChildren();
    start.disabled = true;
    start.textContent = 'Load file';
    start.hidden = false;
    cancel.textContent = 'Cancel';
    cancel.disabled = false;
  }

  function showError(message) {
    error.textContent = message;
    error.classList.remove('d-none');
  }

  function choose(chosen) {
    error.classList.add('d-none');
    if (!chosen) return;
    if (!/\.(txt|tsv|dat)$/i.test(chosen.name)) { showError('Choose the BIC directory TXT file from SWIFTRef (a .txt file).'); return; }
    if (chosen.size > MAX) { showError('The file is larger than 600 MB.'); return; }
    if (!chosen.size) { showError('The file is empty.'); return; }
    file = chosen;
    drop.classList.add('has-file');
    $('bic-drop-title').textContent = chosen.name;
    const kind = /delta/i.test(chosen.name) ? 'DELTA file: only its changes are applied'
      : /full/i.test(chosen.name) ? 'FULL file: replaces the whole directory' : 'The server checks whether it is a FULL or DELTA file';
    $('bic-drop-hint').textContent = `${size(chosen.size)} · ${kind}`;
    start.disabled = false;
  }

  function setProgress(percent, text) {
    progress.classList.remove('d-none');
    if (percent == null) {
      bar.classList.add('progress-bar-striped', 'progress-bar-animated');
      bar.style.width = '100%';
      barWrap.removeAttribute('aria-valuenow');
    } else {
      bar.classList.remove('progress-bar-striped', 'progress-bar-animated');
      bar.style.width = `${percent}%`;
      barWrap.setAttribute('aria-valuenow', String(percent));
    }
    step.textContent = text;
  }

  function showResult(data) {
    const list = tag => document.createElement(tag);
    const title = list('p');
    title.className = 'bic-load-result-title';
    const changes = data.changes;
    title.textContent = data.mode === 'delta'
      ? `Changes applied from ${data.file}.`
      : `${data.file} loaded: the directory was replaced.`;
    const facts = list('dl');
    facts.className = 'bic-load-facts';
    const rows = data.mode === 'delta'
      ? [['Added', changes?.added], ['Changed', changes?.updated], ['Deleted', changes?.deleted], ['Banks in the directory now', data.total_records]]
      : [['Banks loaded', data.total_records], ['Countries', data.countries], ['Head offices', data.head_offices], ['Branches', data.branches]];
    if (data.mode !== 'delta' && data.deleted_in_file) rows.push(['Left out (deleted by SWIFT)', data.deleted_in_file]);
    if (data.skipped_lines) rows.push(['Unreadable lines skipped', data.skipped_lines]);
    for (const [label, value] of rows) {
      const pair = list('div');
      const dt = list('dt'); dt.textContent = label;
      const dd = list('dd'); dd.textContent = num(value);
      pair.append(dt, dd);
      facts.append(pair);
    }
    result.replaceChildren(title, facts);
    result.classList.remove('d-none');
  }

  async function upload() {
    if (!file) return;
    error.classList.add('d-none');
    start.disabled = true;
    start.setAttribute('aria-busy', 'true');
    drop.hidden = true;
    const token = await (window.SwiftUI?.csrfToken?.() ?? Promise.resolve(''));
    setProgress(0, `Uploading ${file.name}…`);
    request = new XMLHttpRequest();
    request.open('POST', `/api/bic-directory/import?filename=${encodeURIComponent(file.name)}`);
    request.setRequestHeader('Content-Type', 'application/octet-stream');
    request.setRequestHeader('X-CSRF-Token', token);
    request.withCredentials = true;
    request.upload.onprogress = event => {
      if (!event.lengthComputable) return;
      const percent = Math.round((event.loaded / event.total) * 100);
      setProgress(percent, percent < 100 ? `Uploading ${file.name}… ${percent}%`
        : 'Checking the file and loading it into the database. Large files take a minute…');
    };
    request.upload.onload = () => {
      cancel.disabled = true;          // the server is loading it now: it cannot be stopped from here
      setProgress(null, 'Checking the file and loading it into the database. Large files take a minute…');
    };
    request.onload = () => {
      start.removeAttribute('aria-busy');
      progress.classList.add('d-none');
      let data = {};
      try { data = JSON.parse(request.responseText || '{}'); } catch (_) { /* not JSON */ }
      request = null;
      cancel.disabled = false;
      if (data && data.total_records != null) {
        done = true;
        showResult(data);
        start.hidden = true;
        cancel.textContent = 'Close';
        cancel.focus();
        if (typeof loadBicDirectory === 'function') loadBicDirectory(true);
        window.SwiftUI?.toast?.('The BIC directory was updated.', 'success');
        return;
      }
      drop.hidden = false;
      start.disabled = false;
      showError(typeof data.detail === 'string' ? data.detail : 'The file could not be loaded. The directory is unchanged.');
    };
    request.onerror = () => {
      start.removeAttribute('aria-busy');
      progress.classList.add('d-none');
      drop.hidden = false;
      start.disabled = false;
      request = null;
      cancel.disabled = false;
      showError('The connection to the server was lost. The directory is unchanged unless the server finished loading; refresh to check.');
    };
    request.send(file);
  }

  button.addEventListener('click', () => { reset(); dialog.showModal(); drop.focus(); });
  input.addEventListener('change', () => choose(input.files[0]));
  drop.tabIndex = 0;
  drop.addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); input.click(); } });
  for (const name of ['dragenter', 'dragover']) {
    drop.addEventListener(name, event => { event.preventDefault(); drop.classList.add('is-over'); });
  }
  for (const name of ['dragleave', 'drop']) {
    drop.addEventListener(name, () => drop.classList.remove('is-over'));
  }
  drop.addEventListener('drop', event => { event.preventDefault(); choose(event.dataTransfer.files[0]); });
  start.addEventListener('click', upload);
  cancel.addEventListener('click', () => {
    if (request) { request.abort(); request = null; }
    dialog.close();
    if (done) button.focus();
  });
  dialog.addEventListener('cancel', event => { if (request) event.preventDefault(); });   // Esc does not stop a running load
})();

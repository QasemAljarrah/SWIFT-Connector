'use strict';
// =============================================================================
// Control Center · API Connectivity → Token-secured API profile
// Three requests (token, screening, case result). Every header and body tag
// gets a fixed value or a dynamic one ({name}, {token}, {case_id} …).
// Uses the helpers defined in settings.js: $, api, send, setMsg, withBusy,
// registerSection, markSaved, refreshDirty.
// =============================================================================

const AP_REQUESTS = [
  {
    key: 'auth_request', step: 'auth', num: 1, title: 'Authentication request',
    help: 'Returns the access token. The token is kept and reused until it expires, then requested again.',
    extras: [
      { key: 'token_path', label: 'Token path in the response', placeholder: 'result.token', mono: true,
        help: 'Dotted path to the token, e.g. result.token or data.0.access_token. Leave empty if the whole response is the token.' },
      { key: 'expires_in_path', label: 'Expiry path (optional)', placeholder: 'result.expiresIn', mono: true, advanced: true,
        help: 'Path to the token lifetime in seconds, if the API returns one.' },
      { key: 'token_lifetime_seconds', label: 'Token lifetime if not returned (s)', type: 'number', min: 30, max: 86400, advanced: true },
    ],
  },
  {
    key: 'screening_request', step: 'screening', num: 2, title: 'Screening request',
    help: 'Sent once for every screened value (party names, bank names and bank countries).',
    extras: [
      { key: 'case_id_path', label: 'Case ID path in the response', placeholder: 'result.caseId', mono: true,
        help: 'Where the case ID is in the screening response. It fills {case_id} in the case result request.' },
    ],
  },
  {
    key: 'case_result_request', step: 'case_result', num: 3, title: 'Case result request', optional: true,
    help: 'Fetches the result of the case created by the screening request. Its response decides HIT or CLEAR.',
    extras: [],
  },
];

// Simple mode shows only the tags each request needs.
const SIMPLE_TAGS = {
  auth: ['username', 'password'],
  screening: ['name', 'min_score', 'token'],
  case_result: ['case_id', 'token'],
};
const AP_MODE_STORE = 'swift_authapi_editor';

let apTags = [];
let apHasPassword = false;
let apLastFocus = null;          // last text input inside a request card, for tag insertion
const apEditors = {};            // `${request}.${part}` -> editor

// ── Small DOM helper ─────────────────────────────────────────────────────────
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (value === true) node.setAttribute(key, '');
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) if (child !== null && child !== undefined) node.append(child);
  return node;
}

function tagsFor(step) { return apTags.filter(tag => tag.requests.includes(step)); }
const TAG_RE = /^\{([A-Za-z_][A-Za-z0-9_]*)(?::(number|text))?\}$/;

// ── Tag table editor (headers or body) ───────────────────────────────────────
function createTagEditor(requestKey, part, step) {
  const isHeaders = part === 'headers';
  const rows = el('div', { class: 'ap-rows' });
  const json = el('textarea', { class: 'form-control code-input', rows: '8', spellcheck: 'false', hidden: true,
                                'aria-label': `${part} as JSON` });
  const error = el('div', { class: 'form-text text-danger', hidden: true });
  json.addEventListener('focus', () => { apLastFocus = json; });
  let jsonMode = false;

  function sourceSelect(selected) {
    const select = el('select', { class: 'form-select form-select-sm ap-source', 'aria-label': 'Value source' });
    const fixed = el('optgroup', { label: 'Fixed value' });
    fixed.append(el('option', { value: 'text', text: 'Text' }));
    if (!isHeaders) {
      fixed.append(el('option', { value: 'number', text: 'Number' }));
      fixed.append(el('option', { value: 'json', text: 'JSON (object, list, true/false, null)' }));
    }
    select.append(fixed);
    const groups = {};
    for (const tag of tagsFor(step)) {
      if (!groups[tag.group]) { groups[tag.group] = el('optgroup', { label: `Dynamic · ${tag.group}` }); select.append(groups[tag.group]); }
      groups[tag.group].append(el('option', { value: `tag:${tag.tag}`, text: tag.label, title: `{${tag.tag}} · ${tag.help}` }));
    }
    select.value = selected;
    if (select.value !== selected) {
      // A tag this step does not offer (still allowed); show it as-is.
      select.append(el('option', { value: selected, text: `${selected.replace('tag:', '{')}}` }));
      select.value = selected;
    }
    return select;
  }

  function addRow(name = '', value = '') {
    let source = 'text';
    let text = '';
    let asNumber = false;
    if (typeof value === 'string') {
      const match = value.match(TAG_RE);
      if (match && apTags.some(tag => tag.tag === match[1])) { source = `tag:${match[1]}`; asNumber = match[2] === 'number'; }
      else text = value;
    } else if (typeof value === 'number' && !isHeaders) { source = 'number'; text = String(value); }
    else if (!isHeaders) { source = 'json'; text = JSON.stringify(value); }
    else text = String(value ?? '');

    const nameInput = el('input', { class: 'form-control form-control-sm font-monospace ap-name', value: name,
                                    placeholder: isHeaders ? 'Header name' : 'Tag name', spellcheck: 'false',
                                    'aria-label': isHeaders ? 'Header name' : 'Tag name' });
    const select = sourceSelect(source);
    const valueInput = el('input', { class: 'form-control form-control-sm ap-value', value: text, spellcheck: 'false',
                                     'aria-label': 'Value', placeholder: isHeaders ? 'e.g. Bearer {token}' : 'Value' });
    const numberBox = el('input', { class: 'form-check-input', type: 'checkbox', 'aria-label': 'Send as a number' });
    numberBox.checked = asNumber;
    const numberLabel = el('label', { class: 'ap-num', title: 'Send the value as a JSON number instead of text' }, numberBox, ' as number');
    const tagChip = el('code', { class: 'ap-tagchip' });
    const remove = el('button', { type: 'button', class: 'btn btn-sm ap-remove', title: 'Remove', 'aria-label': 'Remove row', text: '×' });
    const row = el('div', { class: 'ap-row' }, nameInput, select, valueInput, tagChip, isHeaders ? null : numberLabel, remove);

    function sync() {
      const dynamic = select.value.startsWith('tag:');
      valueInput.hidden = dynamic;
      tagChip.hidden = !dynamic;
      numberLabel.hidden = !dynamic;
      tagChip.textContent = dynamic ? `{${select.value.slice(4)}${numberBox.checked ? ':number' : ''}}` : '';
      valueInput.placeholder = select.value === 'number' ? '0' : select.value === 'json' ? '{"key": "value"}' : (isHeaders ? 'e.g. Bearer {token}' : 'Value');
      row.classList.toggle('dynamic', dynamic);
    }
    select.addEventListener('change', () => { sync(); refreshDirty(); });
    numberBox.addEventListener('change', sync);
    remove.addEventListener('click', () => { row.remove(); refreshDirty(); });
    valueInput.addEventListener('focus', () => { apLastFocus = valueInput; });
    row.read = () => {
      const key = nameInput.value.trim();
      if (!key) return null;
      const kind = select.value;
      if (kind.startsWith('tag:')) return [key, `{${kind.slice(4)}${numberBox.checked ? ':number' : ''}}`];
      if (kind === 'number') {
        const number = Number(valueInput.value);
        if (valueInput.value.trim() === '' || !Number.isFinite(number)) throw new Error(`"${key}" needs a number.`);
        return [key, number];
      }
      if (kind === 'json') {
        try { return [key, JSON.parse(valueInput.value)]; }
        catch (_) { throw new Error(`"${key}" is not valid JSON.`); }
      }
      return [key, valueInput.value];
    };
    sync();
    rows.append(row);
    return row;
  }

  function readTable() {
    const out = {};
    for (const row of rows.children) {
      const pair = row.read();
      if (pair) out[pair[0]] = pair[1];
    }
    return out;
  }

  function fill(value) {
    rows.replaceChildren();
    const object = value && typeof value === 'object' && !Array.isArray(value) ? value : {};
    for (const [key, nested] of Object.entries(object)) addRow(key, nested);
  }

  const toggle = el('button', { type: 'button', class: 'btn btn-link btn-sm p-0 ap-json-toggle', text: 'Edit as JSON' });
  // Switch between the table and plain JSON. Returns false (and shows why) if the JSON is invalid.
  function setJsonMode(target) {
    if (target === jsonMode) return true;
    error.hidden = true;
    try {
      if (target) {
        json.value = JSON.stringify(readTable(), null, 2);
        fitJson();
      } else {
        const parsed = JSON.parse(json.value || '{}');
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('Use a JSON object: { "tag": "value" }.');
        fill(parsed);
      }
    } catch (problem) {
      error.textContent = `${isHeaders ? 'Headers' : 'Body'}: ${problem.message}`;
      error.hidden = false;
      return false;
    }
    jsonMode = target;
    rows.hidden = jsonMode;
    add.hidden = jsonMode;
    json.hidden = !jsonMode;
    toggle.textContent = jsonMode ? 'Edit as table' : 'Edit as JSON';
    return true;
  }
  toggle.addEventListener('click', () => setJsonMode(!jsonMode));
  const fitJson = () => { json.rows = Math.min(18, Math.max(3, json.value.split(String.fromCharCode(10)).length + 1)); };
  json.addEventListener('input', fitJson);
  const add = el('button', { type: 'button', class: 'btn btn-outline-secondary btn-sm ap-add', text: isHeaders ? '+ Add header' : '+ Add tag' });
  add.addEventListener('click', () => { addRow().querySelector('.ap-name').focus(); refreshDirty(); });

  const head = el('div', { class: 'ap-editor-head' },
    el('span', { class: 'form-label mb-0' },
      el('span', { class: 'ap-adv-only', text: isHeaders ? 'Headers' : 'Body tags' }),
      el('span', { class: 'ap-simple-only', text: isHeaders ? 'Headers (JSON)' : 'Request body (JSON)' })),
    el('span', { class: 'ap-cols', 'aria-hidden': 'true' }, el('span', { text: isHeaders ? 'Name' : 'Tag' }), el('span', { text: 'Value from' }), el('span', { text: 'Value' })),
    toggle);
  const hint = el('div', { class: 'form-text ap-simple-only' });
  if (!isHeaders) {
    hint.append('Write the request exactly as your API expects it. ');
    const needs = SIMPLE_TAGS[step] || [];
    needs.forEach((tag, index) => {
      hint.append(el('code', { text: `{${tag}}` }));
      hint.append(index < needs.length - 2 ? ', ' : index === needs.length - 2 ? ' and ' : '');
    });
    hint.append(needs.length ? ' are filled in automatically for each request.' : '');
  }
  const root = el('div', { class: `ap-editor ap-${part}` }, head, rows, json, error, add, hint);

  const editor = {
    root,
    get() {
      if (jsonMode) {
        let parsed;
        try { parsed = JSON.parse(json.value || '{}'); } catch (problem) { throw new Error(`${isHeaders ? 'Headers' : 'Body'}: ${problem.message}`); }
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error(`${isHeaders ? 'Headers' : 'Body'} must be a JSON object.`);
        return parsed;
      }
      return readTable();
    },
    set(value) {
      fill(value);
      if (jsonMode) { json.value = JSON.stringify(value || {}, null, 2); fitJson(); }
    },
    setJsonMode,
    safeSnapshot() { try { return editor.get(); } catch (_) { return jsonMode ? json.value : '[invalid]'; } },
  };
  apEditors[`${requestKey}.${part}`] = editor;
  return editor;
}

// ── Request cards ────────────────────────────────────────────────────────────
function buildRequestCard(spec) {
  const id = name => `ap-${spec.key}-${name}`;
  const method = el('select', { id: id('method'), class: 'form-select' },
    ...['POST', 'GET', 'PUT', 'PATCH', 'DELETE'].map(value => el('option', { text: value })));
  const url = el('input', { id: id('url'), class: 'form-control font-monospace', type: 'text', spellcheck: 'false',
                            placeholder: spec.num === 1 ? '/BANKBI_API.Setup/Token' : '/BANKBI_API.Setup/api/…' });
  url.addEventListener('focus', () => { apLastFocus = url; });
  const format = el('select', { id: id('format'), class: 'form-select' },
    el('option', { value: 'json', text: 'JSON' }), el('option', { value: 'form', text: 'Form (x-www-form-urlencoded)' }),
    el('option', { value: 'none', text: 'No body' }));

  const headers = createTagEditor(spec.key, 'headers', spec.step);
  const body = createTagEditor(spec.key, 'body', spec.step);
  format.addEventListener('change', () => { body.root.hidden = format.value === 'none'; });

  const chips = el('div', { class: 'ap-palette' },
    el('span', { class: 'ap-palette-label', text: 'Insert a tag:' }),
    ...tagsFor(spec.step).map(tag => el('button', {
      type: 'button', class: `ap-chip${(SIMPLE_TAGS[spec.step] || []).includes(tag.tag) ? '' : ' ap-adv-only'}`,
      title: tag.help, text: `{${tag.tag}}`,
      onclick: () => insertTag(card, `{${tag.tag}}`),
    })));

  const extras = spec.extras.map(extra => {
    const input = el('input', { id: id(extra.key), class: `form-control${extra.mono ? ' font-monospace' : ''}`,
                                type: extra.type || 'text', placeholder: extra.placeholder, min: extra.min, max: extra.max,
                                spellcheck: 'false' });
    return el('div', { class: `col-md-4${extra.advanced ? ' ap-adv-only' : ''}` },
      el('label', { class: 'form-label', for: input.id, text: extra.label }), input,
      extra.help ? el('div', { class: 'form-text', text: extra.help }) : null,
      el('div', { class: 'ap-paths', id: id(`${extra.key}-paths`), hidden: true }));
  });

  let enable = null;
  if (spec.optional) {
    enable = el('input', { id: id('enabled'), class: 'form-check-input', type: 'checkbox', role: 'switch' });
    enable.addEventListener('change', () => card.classList.toggle('off', !enable.checked));
  }

  const result = el('div', { class: 'ap-result', id: id('result'), hidden: true, 'aria-live': 'polite' });
  const testButton = el('button', { type: 'button', class: 'btn btn-outline-primary btn-sm',
                                    text: spec.num === 1 ? 'Test this request' : `Test requests 1–${spec.num}` });
  testButton.addEventListener('click', event => withBusy(event.currentTarget, () => runAuthApiTest(spec.step)));

  const card = el('section', { class: 'ap-req', id: `ap-req-${spec.key}`, 'aria-labelledby': id('title') },
    el('header', { class: 'ap-req-head' },
      el('span', { class: 'ap-step', text: String(spec.num) }),
      el('div', {},
        el('h3', { id: id('title'), text: spec.title }),
        el('p', { class: 'muted mb-0', text: spec.help })),
      enable ? el('div', { class: 'form-check form-switch ms-auto' }, enable,
        el('label', { class: 'form-check-label', for: enable.id, text: 'Send this request' })) : null),
    el('div', { class: 'ap-req-body' },
      el('div', { class: 'row g-3' },
        el('div', { class: 'col-md-2' }, el('label', { class: 'form-label', for: method.id, text: 'Method' }), method),
        el('div', { class: 'col-md-7' }, el('label', { class: 'form-label', for: url.id, text: 'Path' }), url,
          el('div', { class: 'form-text', text: 'Path on the API server address above. Tags work here too, e.g. ?CASEID={case_id}.' })),
        el('div', { class: 'col-md-3' }, el('label', { class: 'form-label', for: format.id, text: 'Body format' }), format)),
      chips,
      el('div', { class: 'ap-editors' }, headers.root, body.root),
      extras.length ? el('div', { class: 'row g-3 ap-extras' }, extras) : null,
      el('div', { class: 'ap-req-foot' }, testButton), result));
  return card;
}

function insertTag(card, text) {
  const target = apLastFocus && card.contains(apLastFocus) && !apLastFocus.hidden ? apLastFocus : card.querySelector('input[id$="-url"]');
  const start = target.selectionStart ?? target.value.length;
  const end = target.selectionEnd ?? target.value.length;
  target.value = target.value.slice(0, start) + text + target.value.slice(end);
  target.focus();
  target.setSelectionRange(start + text.length, start + text.length);
  refreshDirty();
}

// ── Read and write the whole tab ─────────────────────────────────────────────
function authApiPayload({ strict = true } = {}) {
  const config = { base_url: $('ap-base-url').value.trim().replace(/\/+$/, ''), username: $('ap-username').value.trim() };
  if ($('ap-password').value) config.password = $('ap-password').value;
  for (const spec of AP_REQUESTS) {
    const id = name => `ap-${spec.key}-${name}`;
    const headers = apEditors[`${spec.key}.headers`];
    const body = apEditors[`${spec.key}.body`];
    const request = {
      method: $(id('method')).value,
      url: $(id('url')).value.trim(),
      body_format: $(id('format')).value,
      headers: strict ? headers.get() : headers.safeSnapshot(),
      body: strict ? body.get() : body.safeSnapshot(),
    };
    for (const extra of spec.extras) {
      const value = $(id(extra.key)).value.trim();
      request[extra.key] = extra.type === 'number' ? Number(value) || 0 : value;
    }
    if (spec.optional) request.enabled = $(id('enabled')).checked;
    config[spec.key] = request;
  }
  return { screening_api_mode: $('ap-enabled').checked ? 'authenticated' : 'alternative', auth_api: config };
}

function authApiSnapshot() { return JSON.stringify(authApiPayload({ strict: false })); }

function fillAuthApi(data) {
  const config = data.auth_api || {};
  apHasPassword = Boolean(config.has_password);
  $('ap-enabled').checked = data.screening_api_mode === 'authenticated';
  $('ap-username').value = config.username || '';
  // Older settings kept full URLs; show them as one server address + a path per request.
  let base = config.base_url || '';
  if (!base) {
    const first = AP_REQUESTS.map(spec => (config[spec.key] || {}).url || '').find(url => /^https?:\/\//i.test(url));
    try { if (first) base = new URL(first).origin; } catch (_) { /* leave empty */ }
  }
  $('ap-base-url').value = base;
  for (const spec of AP_REQUESTS) {
    const request = config[spec.key];
    if (request && base && typeof request.url === 'string' && request.url.toLowerCase().startsWith(base.toLowerCase() + '/')) {
      request.url = request.url.slice(base.length);
    }
  }
  $('ap-password').value = '';
  $('ap-password').placeholder = apHasPassword ? '•••••••• saved · leave blank to keep' : 'Enter password';
  for (const spec of AP_REQUESTS) {
    const request = config[spec.key] || {};
    const id = name => `ap-${spec.key}-${name}`;
    $(id('method')).value = request.method || 'POST';
    $(id('url')).value = request.url || '';
    $(id('format')).value = request.body_format || 'json';
    $(id('format')).dispatchEvent(new Event('change'));
    apEditors[`${spec.key}.headers`].set(request.headers || {});
    apEditors[`${spec.key}.body`].set(request.body || {});
    for (const extra of spec.extras) $(id(extra.key)).value = request[extra.key] ?? '';
    if (spec.optional) {
      $(id('enabled')).checked = Boolean(request.enabled);
      $(id('enabled')).dispatchEvent(new Event('change'));
    }
  }
  updateAuthApiMode();
}

function applyEditorMode(advanced, { remember = true } = {}) {
  // Simple = plain JSON per request; Advanced = tag tables with every dynamic value.
  let ok = true;
  for (const editor of Object.values(apEditors)) ok = editor.setJsonMode(!advanced) && ok;
  if (!ok) {
    $('ap-advanced').checked = !advanced;
    setMsg('authapi', 'Fix the JSON shown in red before switching editors.', 'err');
    return;
  }
  $('panel-authapi').classList.toggle('ap-simple', !advanced);
  if (remember) { try { localStorage.setItem(AP_MODE_STORE, advanced ? 'advanced' : 'simple'); } catch (_) { /* storage unavailable */ } }
}

function updateAuthApiMode() {
  const on = $('ap-enabled').checked;
  $('ap-mode-note').textContent = on
    ? 'On: all screening (manual, message and SFTP) uses these 3 requests.'
    : 'Off: screening uses the name-matching engine.';
  $('panel-authapi').classList.toggle('ap-off', !on);
}

function updateSavedModeIndicators(mode) {
  overview.authBase = $('ap-base-url').value.trim();
  setRoute(mode);
}

async function loadAuthApi() {
  const data = await api('/api/auth-api');
  apTags = data.tags || [];
  const root = $('ap-requests');
  root.replaceChildren(...AP_REQUESTS.map(buildRequestCard));
  let advanced = false;
  try { advanced = localStorage.getItem(AP_MODE_STORE) === 'advanced'; } catch (_) { /* storage unavailable */ }
  $('ap-advanced').checked = advanced;
  applyEditorMode(advanced, { remember: false });
  fillAuthApi(data);
  updateSavedModeIndicators(data.screening_api_mode);
  markSaved('authapi');
}

async function saveAuthApi() {
  setMsg('authapi', 'Saving…', 'busy');
  try {
    const payload = authApiPayload();
    const saved = await send('/api/auth-api', 'POST', payload);
    fillAuthApi(saved);
    updateSavedModeIndicators(saved.screening_api_mode);
    markSaved('authapi');
    const unknown = saved.unknown_tags || [];
    const base = saved.screening_api_mode === 'authenticated'
      ? 'Saved. The token-secured API is now the live route.'
      : 'Saved. The name-matching engine stays the live route; switch on "Make this the live route" to use this API.';
    setMsg('authapi', unknown.length ? `${base} Unknown tags are sent as typed: ${unknown.map(tag => `{${tag}}`).join(', ')}.` : base,
           unknown.length ? 'err' : 'ok');
  } catch (error) { setMsg('authapi', error.message, 'err'); throw error; }
}

// ── Test and preview ─────────────────────────────────────────────────────────
function prettyJson(value) {
  if (value === undefined) return '';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

function responsePaths(value, prefix = '', depth = 0, out = []) {
  if (typeof value === 'string') { try { value = JSON.parse(value); } catch (_) { return out; } }
  if (!value || typeof value !== 'object' || depth > 4) return out;
  const entries = Array.isArray(value) ? value.slice(0, 1).map((item, index) => [index, item]) : Object.entries(value);
  for (const [key, nested] of entries) {
    const path = prefix ? `${prefix}.${key}` : String(key);
    if (nested === null || typeof nested !== 'object') out.push(path);
    responsePaths(nested, path, depth + 1, out);
  }
  return out.slice(0, 40);
}

function showPathPicker(requestKey, extraKey, paths) {
  const box = $(`ap-${requestKey}-${extraKey}-paths`);
  if (!box) return;
  box.replaceChildren();
  box.hidden = !paths.length;
  if (!paths.length) return;
  box.append(el('span', { class: 'ap-palette-label', text: 'Pick from the response:' }));
  for (const path of paths) {
    box.append(el('button', { type: 'button', class: 'ap-chip', text: path, onclick: () => {
      $(`ap-${requestKey}-${extraKey}`).value = path;
      refreshDirty();
    } }));
  }
}

const STEP_TO_KEY = { auth: 'auth_request', screening: 'screening_request', case_result: 'case_result_request' };

function renderStep(step) {
  const key = STEP_TO_KEY[step.step];
  const box = $(`ap-${key}-result`);
  if (!box) return;
  const status = step.status_code ? `HTTP ${step.status_code}` : 'No response';
  const facts = [];
  if (step.token_preview) facts.push(`Token received: ${step.token_preview}`);
  if (step.expires_in_seconds) facts.push(`valid for ${step.expires_in_seconds}s`);
  if (step.step === 'screening' && 'case_id' in step) facts.push(step.case_id ? `Case ID: ${step.case_id}` : 'No case ID found');
  if (step.note) facts.push(step.note);
  box.replaceChildren(
    el('div', { class: 'ap-result-head' },
      el('span', { class: `cc-chip ${step.ok ? 'ok' : 'bad'}`, text: step.ok ? `Passed · ${status}` : `Failed · ${status}` }),
      el('span', { text: step.error || facts.join(' · ') })),
    step.request ? el('details', {}, el('summary', { text: 'Request sent' }), el('pre', { class: 'ap-pre', text: prettyJson(step.request) })) : null,
    step.response !== undefined ? el('details', { open: !step.ok }, el('summary', { text: 'Response' }), el('pre', { class: 'ap-pre', text: prettyJson(step.response) })) : null);
  box.hidden = false;
  if (step.step === 'auth') showPathPicker('auth_request', 'token_path', step.ok ? [] : (step.response_fields || responsePaths(step.response)));
  if (step.step === 'screening') showPathPicker('screening_request', 'case_id_path', step.case_id ? [] : responsePaths(step.response));
}

async function runAuthApiTest(step) {
  for (const key of Object.values(STEP_TO_KEY)) { const box = $(`ap-${key}-result`); if (box) box.hidden = true; }
  setMsg('authapi', 'Testing… requests are sent to the real API.', 'busy');
  try {
    const payload = authApiPayload();
    const sample = $('ap-sample').value.trim();
    const result = await send('/api/auth-api/test', 'POST', { auth_api: payload.auth_api, step, sample_value: sample || null });
    (result.steps || []).forEach(renderStep);
    const failed = (result.steps || []).find(item => !item.ok);
    setMsg('authapi', result.ok ? `All ${result.steps.length} request(s) passed. Remember to save.` : `Request ${failed ? AP_REQUESTS.findIndex(spec => spec.step === failed.step) + 1 : ''} failed: ${failed?.error || 'see the details below it.'}`,
           result.ok ? 'ok' : 'err');
    const first = (result.steps || []).find(item => !item.ok) || (result.steps || []).slice(-1)[0];
    if (first) $(`ap-req-${STEP_TO_KEY[first.step]}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) { setMsg('authapi', error.message, 'err'); }
}

async function previewAuthApi() {
  const out = $('ap-preview-out');
  try {
    const payload = authApiPayload();
    const result = await send('/api/auth-api/preview', 'POST', { auth_api: payload.auth_api, sample_value: $('ap-sample').value.trim() || null });
    out.replaceChildren(...AP_REQUESTS.map(spec => {
      const call = result.requests[spec.key];
      const skipped = spec.optional && !payload.auth_api[spec.key].enabled;
      const lines = [`${call.method} ${call.url}`, ...Object.entries(call.headers || {}).map(([k, v]) => `${k}: ${v}`)];
      if (call.body_format !== 'none' && call.body !== null) lines.push('', prettyJson(call.body));
      return el('div', { class: `ap-preview-item${skipped ? ' off' : ''}` },
        el('strong', { text: `${spec.num} · ${spec.title}${skipped ? ' (switched off)' : ''}` }),
        el('pre', { class: 'ap-pre', text: lines.join('\n') }));
    }));
    if ((result.unknown_tags || []).length) {
      out.append(el('p', { class: 'text-warning-emphasis small mb-0', text: `Unknown tags, sent as typed: ${result.unknown_tags.map(tag => `{${tag}}`).join(', ')}` }));
    }
    out.hidden = false;
  } catch (error) { setMsg('authapi', error.message, 'err'); }
}

// ── Wire up ──────────────────────────────────────────────────────────────────
// Only administrators configure the token-secured API; everyone else sees which route is live.
function setupAuthApi(me) {
  const card = $('route-authapi');
  if (!me || !me.is_admin) {
    $('panel-authapi')?.remove();
    if (card) {
      card.disabled = true;
      card.title = 'Managed by an administrator';
      const small = card.querySelector('small');
      if (small) small.textContent = 'Managed by an administrator';
    }
    const note = $('engine-auth-note');
    if (note) note.textContent = 'The live route is the token-secured API, which an administrator manages. This matcher is not called until it is switched off.';
    showApiView('engine');
    return;
  }
  registerSection('authapi', 'Token-secured API', authApiSnapshot, saveAuthApi);
  $('ap-enabled').addEventListener('change', updateAuthApiMode);
  $('ap-advanced').addEventListener('change', event => applyEditorMode(event.target.checked));
  $('authapi-save').addEventListener('click', event => withBusy(event.currentTarget, () => saveAuthApi().catch(() => {})));
  $('ap-test-all').addEventListener('click', event => withBusy(event.currentTarget, () => runAuthApiTest('case_result')));
  $('ap-preview').addEventListener('click', event => withBusy(event.currentTarget, previewAuthApi));
  loadAuthApi().catch(error => setMsg('authapi', `Could not load: ${error.message}`, 'err'));
}

if (window.SwiftAccount) setupAuthApi(window.SwiftAccount);
else document.addEventListener('swift:account', event => setupAuthApi(event.detail), { once: true });

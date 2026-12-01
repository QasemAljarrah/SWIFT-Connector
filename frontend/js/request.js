'use strict';

async function api(path, options = {}, action = 'unspecified') {
  const headers = new Headers(options.headers || {});
  headers.set('X-UI-Action', action);
  const response = await fetch(path, { credentials: 'same-origin', ...options, headers });
  let data = {};
  try { data = await response.json(); } catch (_) { /* response may be empty */ }
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
  return data;
}

function showMessage(message, text, success = false) {
  message.textContent = text;
  message.className = `alert mt-3 mb-0 ${success ? 'alert-success' : 'alert-danger'}`;
}

async function getCsrfHeader() {
  const result = await api('/api/auth/csrf');
  return { 'X-CSRF-Token': result.csrf_token };
}

const techView = () => document.documentElement.classList.contains('tech-view');
const NOT_AVAILABLE = 'Screening is not available at the moment. Please try again later or contact your administrator.';

// Plain-language labels; technical-only parameters are hidden from compliance users
// but are still sent to the screening service with their configured values.
const FIELD_LABELS = {
  name: 'Full name', minimumNameScore: 'Minimum match score (%)', customerType: 'Customer type',
  customerNumber: 'Customer number', nameNat: 'Name (national language)', country: 'Country', city: 'City',
  countryOfBirth: 'Country of birth', state: 'State / region', idNum: 'ID number', dateOfBirth: 'Date of birth',
  motherNameEnglish: "Mother's name (English)", motherNameArabic: "Mother's name (Arabic)", listType: 'List type',
  program: 'Sanctions programme', address: 'Address', branchCode: 'Branch code'
};
const TECHNICAL_FIELDS = new Set(['filteredMethod', 'format', 'channelType', 'inOutCheck', 'deltaFlag', 'customerPreOrCustomer']);
const FIELD_PLACEHOLDERS = { name: 'e.g. John Smith', dateOfBirth: 'YYYY-MM-DD', country: 'e.g. Jordan' };

const sendButton = document.getElementById('send-request-button');
const requestMessage = document.getElementById('request-message');
const fieldsHeading = document.getElementById('fields-heading');
const fieldsSubheading = document.getElementById('fields-subheading');
const fieldContainer = document.getElementById('screening-fields');
const requestPreview = document.getElementById('request-preview');
const form = document.getElementById('request-form');
const message = document.getElementById('request-message');
const responseDetails = document.getElementById('response-details');

let currentConfig = null;
let currentMode = 'alternative';
let lastResponseBody = null;
let lastScreenedName = '';

function showDetection(sortMode) {
  renderDetectionResults(document.getElementById('detection-list'), lastResponseBody, sortMode,
    { value: lastScreenedName || null, source: 'Customer screening' });
}

// Field definitions for Authenticated AML API
const primaryFieldDefinitions = [
  ['name', '', true, 'text'],
  ['minimumNameScore', '85', true, 'text'],
  ['customerNumber', '', false, 'text'],
  ['customerType', '', false, 'text'],
  ['nameNat', 'Test Not exist', false, 'text'],
  ['listType', '', false, 'text'],
  ['program', '', false, 'text'],
  ['address', '', false, 'text'],
  ['city', '', false, 'text'],
  ['state', '', false, 'text'],
  ['country', '', false, 'text'],
  ['idNum', '', false, 'text'],
  ['channelType', '2', false, 'text'],
  ['filteredMethod', '3', false, 'number'],
  ['inOutCheck', '0', false, 'number'],
  ['branchCode', '', false, 'text'],
  ['customerPreOrCustomer', '', false, 'text'],
  ['motherNameEnglish', '', false, 'text'],
  ['motherNameArabic', '', false, 'text'],
  ['countryOfBirth', '', false, 'text'],
  ['dateOfBirth', '', false, 'text'],
  ['deltaFlag', '', false, 'text']
];

// Fallback field definitions for No-Auth Matcher
const defaultAlternativeDefinitions = [
  ['name', '', true, 'text'],
  ['minimumNameScore', '50', true, 'text'],
  ['filteredMethod', '3', false, 'number'],
  ['format', 'xml', false, 'text'],
  ['customerType', '', false, 'text'],
  ['country', '', false, 'text'],
  ['city', '', false, 'text'],
  ['countryOfBirth', '', false, 'text'],
  ['state', '', false, 'text'],
  ['idNum', '', false, 'text'],
  ['dateOfBirth', '', false, 'text'],
  ['motherNameEnglish', '', false, 'text'],
  ['motherNameArabic', '', false, 'text'],
  ['listType', '', false, 'text']
];

// Start from the global score in Message rules, so customer and message screening agree.
function defaultScore(fallback) {
  const score = Number(currentConfig?.default_minimum_score);
  if (Number.isFinite(score)) return String(score);
  const parsed = parseInt(String(fallback ?? '').replace(/[^0-9]/g, ''), 10);
  return Number.isFinite(parsed) ? String(parsed) : '85';
}

function getActiveFieldDefinitions() {
  if (currentMode === 'authenticated') {
    // The Auth API body is built on the server from the Control Center tags; only the name is needed here.
    return [['name', '', true, 'text'], ['minimumNameScore', defaultScore('85'), true, 'number']];
  }
  if (currentMode === 'primary') {
    return primaryFieldDefinitions;
  }
  // For alternative mode, derive from configured template if available
  const template = currentConfig?.alternative_screening_body_template;
  if (!template || typeof template !== 'object' || Array.isArray(template)) {
    return defaultAlternativeDefinitions;
  }
  const fields = [];
  if ('name' in template) {
    fields.push(['name', template.name === '{name}' ? '' : (template.name || ''), true, 'text']);
  }
  if ('minimumNameScore' in template) {
    fields.push(['minimumNameScore', defaultScore(template.minimumNameScore), true, 'number']);
  }
  for (const [key, val] of Object.entries(template)) {
    if (key === 'name' || key === 'minimumNameScore') continue;
    const isNum = typeof val === 'number';
    fields.push([key, val === null || val === undefined ? '' : String(val), false, isNum ? 'number' : 'text']);
  }
  return fields.length ? fields : defaultAlternativeDefinitions;
}

function renderFields() {
  fieldContainer.replaceChildren();
  const defs = getActiveFieldDefinitions();
  for (const [key, initialValue, required, valueType] of defs) {
    const wrapper = document.createElement('div');
    wrapper.className = 'col-md-6 col-lg-4';
    if (TECHNICAL_FIELDS.has(key)) wrapper.dataset.tech = '';

    const label = document.createElement('label');
    label.className = 'form-label';
    label.htmlFor = `screening-${key}`;
    label.textContent = FIELD_LABELS[key] || key.replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/^./, c => c.toUpperCase());
    const technicalKey = document.createElement('code');
    technicalKey.className = 'ms-1 small';
    technicalKey.dataset.tech = '';
    technicalKey.textContent = key;
    label.append(technicalKey);
    if (required) {
      const marker = document.createElement('span');
      marker.className = 'text-danger';
      marker.textContent = ' *';
      label.append(marker);
    }

    const input = document.createElement('input');
    input.className = 'form-control';
    input.id = `screening-${key}`;
    input.name = key;
    input.value = initialValue;
    if (FIELD_PLACEHOLDERS[key]) input.placeholder = FIELD_PLACEHOLDERS[key];
    input.type = valueType === 'number' ? 'number' : 'text';
    if (valueType === 'number') input.step = '1';
    if (key === 'minimumNameScore') { input.min = '0'; input.max = '100'; }
    input.required = required;
    input.addEventListener('input', updatePreviewFromInputs);

    wrapper.append(label, input);
    fieldContainer.append(wrapper);
  }
  updatePreviewFromInputs();
}

function buildScreeningBodyFromInputs() {
  const body = {};
  const defs = getActiveFieldDefinitions();
  for (const [key, , , valueType] of defs) {
    const el = document.getElementById(`screening-${key}`);
    const value = el ? el.value : '';
    body[key] = valueType === 'number' && value !== '' ? Number(value) : value;
  }
  return body;
}

function updatePreviewFromInputs() {
  requestPreview.value = JSON.stringify(buildScreeningBodyFromInputs(), null, 2);
}

const btnReset = document.getElementById('btn-reset-fields');
if (btnReset) {
  btnReset.addEventListener('click', () => {
    renderFields();
    showMessage(requestMessage, techView() ? 'Fields reset to template defaults.' : 'Fields cleared.', true);
    setTimeout(() => {
      if (requestMessage.classList.contains('alert-success')) {
        requestMessage.className = 'alert d-none mt-3 mb-0';
      }
    }, 3000);
  });
}


// Load configuration
api('/api/config', {}, 'configuration').then(config => {
  currentConfig = config;
  if (!config.configured) {
    showMessage(message, techView() ? 'Set and save the AML configuration in Configuration first.' : NOT_AVAILABLE);
    return;
  }

  // The API method (token-protected or not) is chosen by an administrator in the Control Center.
  currentMode = config.screening_api_mode === 'authenticated' ? 'authenticated' : 'alternative';
  renderFields();
  sendButton.disabled = false;
}).catch(error => showMessage(message, techView() ? error.message : NOT_AVAILABLE));


form.addEventListener('submit', async event => {
  event.preventDefault();
  sendButton.disabled = true;

  let requestBody;
  const nameInput = document.getElementById('screening-name');
  if (nameInput && !nameInput.value.trim()) {
    showMessage(message, 'Enter the name to screen.');
    nameInput.focus();
    sendButton.disabled = false;
    return;
  }
  try {
    const rawText = requestPreview.value.trim();
    requestBody = JSON.parse(rawText || '{}');
  } catch (err) {
    showMessage(message, `Invalid Request JSON: ${err.message}`);
    sendButton.disabled = false;
    return;
  }

  try {
    const result = await api('/api/aml/send-request', {
      method: 'POST',
      headers: { ...(await getCsrfHeader()), 'Content-Type': 'application/json' },
      body: JSON.stringify({
        body: requestBody,
        api_mode: currentMode
      })
    }, 'send-request');

    showMessage(message, techView()
      ? `Response received: HTTP ${result.status_code} (${result.summary?.response_type || 'single'}).`
      : (result.success ? 'Screening complete. Review the results below.' : 'Screening could not be completed. Please try again or contact your administrator.'),
      result.success);

    lastResponseBody = result.body;
    lastScreenedName = String(requestBody?.name || '').trim();
    showDetection(document.getElementById('detection-sort').value);
    document.getElementById('detection-panel').classList.remove('d-none');
    document.getElementById('response-headers').textContent = JSON.stringify(result.headers, null, 2);
    document.getElementById('response-body').textContent = typeof result.body === 'string'
      ? result.body : JSON.stringify(result.body, null, 2);
    responseDetails.classList.remove('d-none');
  } catch (error) {
    showMessage(message, techView() ? error.message : 'Screening could not be completed. Please try again or contact your administrator.');
    responseDetails.classList.add('d-none');
  } finally {
    sendButton.disabled = false;
  }
});

document.getElementById('detection-sort').addEventListener('change', event => {
  if (lastResponseBody !== null) showDetection(event.target.value);
});

const reqLogoutBtn = document.getElementById('request-logout');
if (reqLogoutBtn) {
  reqLogoutBtn.addEventListener('click', async () => {
    try {
      await api('/api/auth/logout', { method: 'POST', headers: await getCsrfHeader() }, 'logout');
      location.assign('/login?signed_out=1');
    } catch (error) {
      showMessage(message, error.message);
    }
  });
}

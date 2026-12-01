async function api(path, options = {}, action = 'mt-screening') {
  const headers = new Headers(options.headers || {});
  headers.set('X-UI-Action', action);
  const response = await fetch(path, { credentials: 'same-origin', ...options, headers });
  let data = {};
  try { data = await response.json(); } catch (_) { /* response may be empty */ }
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
  return data;
}

async function csrfHeaders() {
  const result = await api('/api/auth/csrf');
  return { 'X-CSRF-Token': result.csrf_token };
}

const techView = () => document.documentElement.classList.contains('tech-view');
const NOT_AVAILABLE = 'Screening is not available at the moment. Please try again later or contact your administrator.';
const SCREEN_FAILED = 'The message could not be screened. Please try again or contact your administrator.';

function showMessage(text, success = false) {
  const element = document.getElementById('message');
  element.textContent = text;
  element.className = `alert mt-3 mb-0 ${success ? 'alert-success' : 'alert-danger'}`;
}

// Loaded from /api/mt-catalog: every MT type with its own screenable fields.
let mtCatalog = null;
let catalogByType = {};
const PART_TARGET = { name: 'name', account: 'customerNumber', address: 'address', full: 'name' };
let mtConfig = null;
let tagOccurrences = [];
let connected = false;
let messageTypeMatches = true;
let messageTypeError = '';
let activeMessageType = null;
let lastRequestResults = null;
let integrationConfig = null;
let bicLookupSequence = 0;
let serverFields = null;       // server's request list for MT (party fields + bank names + countries)
let serverFieldsSequence = 0;
let mxPreview = null;          // server preview when the pasted message is ISO 20022 XML
let lastFamily = 'MT';
const sendButton = document.getElementById('send-button');

function looksLikeXml(text) { return /^\s*</.test((text || '').replace(/^﻿/, '')); }

function setFormatBadge(family) {
  const badge = document.getElementById('format-badge');
  if (!badge) return;
  badge.textContent = family ? `Format: ${family === 'MX' ? 'MX · ISO 20022' : 'MT · SWIFT FIN'}` : 'Format: —';
  badge.className = `badge ms-1 ${family === 'MX' ? 'text-bg-success' : family === 'MT' ? 'text-bg-primary' : 'text-bg-light'}`;
}

// MX messages are parsed on the server so MT and MX follow one rule engine.
async function parseMxMessage(rawMessage) {
  document.getElementById('fallback-type-wrap').classList.add('d-none');
  setFormatBadge('MX');
  lastFamily = 'MX';
  try {
    mxPreview = await api('/api/messages/preview', {
      method: 'POST', headers: { ...(await csrfHeaders()), 'Content-Type': 'application/json' },
      body: JSON.stringify({ raw_message: rawMessage })
    });
  } catch (error) {
    mxPreview = null;
    activeMessageType = null;
    messageTypeMatches = false;
    messageTypeError = error.message;
    renderParsed([]);
    return;
  }
  activeMessageType = mxPreview.configured_type;
  messageTypeMatches = mxPreview.enabled;
  messageTypeError = mxPreview.enabled ? '' : `This message is ${mxPreview.detected_type}, which is not turned on in the message rules.`;
  const meta = mxPreview.metadata || {};
  const parsed = [
    { label: 'Message', value: `${meta.full_message_id || mxPreview.detected_type} · ${mxPreview.title || ''}` },
  ];
  if (meta.message_reference) parsed.push({ label: 'Reference', value: meta.message_reference });
  if (meta.uetr) parsed.push({ label: 'UETR', value: meta.uetr });
  if (meta.sender_bic || meta.receiver_bic) parsed.push({ label: 'From → To', value: `${meta.sender_bic || '?'} → ${meta.receiver_bic || '?'}` });
  for (const field of mxPreview.screening_fields || []) {
    parsed.push({ label: fieldSourceLabel(field, 'MX'), value: field.value });
  }
  renderParsed(messageTypeMatches ? parsed : []);
}

// Bank names and countries come from the BIC directory; each is its own request.
function fieldSourceLabel(field, family) {
  if (field.target === 'bank_name') return `Bank name · BIC ${field.bic_code || ''}`;
  if (field.target === 'country') return `Bank country · BIC ${field.bic_code || ''}`;
  return family === 'MX' ? `MX <${field.field_tag}> ${field.target}` : `MT ${field.field_tag}${field.option || ''}`;
}

// Ask the server for the exact request list (it adds bank names and countries from BICs).
async function loadServerFields(rawMessage) {
  const requestId = ++serverFieldsSequence;
  serverFields = null;
  if (!rawMessage.trim() || !messageTypeMatches) return;
  try {
    const preview = await api('/api/messages/preview', {
      method: 'POST', headers: { ...(await csrfHeaders()), 'Content-Type': 'application/json' },
      body: JSON.stringify({ raw_message: rawMessage, message_type: activeMessageType })
    });
    if (requestId !== serverFieldsSequence) return;
    serverFields = preview.screening_fields || [];
    updatePreview();
  } catch (_) { /* the preview falls back to the fields parsed in the browser */ }
}

function previewFields() {
  if (mxPreview) return (mxPreview.screening_fields || []).map(field => ({ ...field }));
  return serverFields ? serverFields.map(field => ({ ...field })) : buildScreeningFields();
}

function cleanLines(value) { return value.split(/\r?\n/).map(line => line.trim()).filter(Boolean); }

// A catalog tag ending in lowercase "a" (e.g. 50a) matches every letter option
// of that tag (50A, 50F, 50K); any other tag (e.g. 77B, 59) matches exactly.
function tagMatches(catalogTag, occurrenceTag) {
  if (/a$/.test(catalogTag)) return occurrenceTag.slice(0, 2) === catalogTag.slice(0, 2);
  return occurrenceTag === catalogTag;
}

// Choose which saved configuration applies to a message type found in the header:
// exact variant first (MT103STP), then its base type (MT103), then "Other".
function resolveConfiguredType(headerType, configuredTypes) {
  if (configuredTypes.includes(headerType)) return headerType;
  const base = headerType.replace(/(STP|REMIT|COV)$/, '');
  if (configuredTypes.includes(base)) return base;
  if (configuredTypes.includes('Other')) return 'Other';
  return null;
}

function minimumScoreFor(type) {
  const override = mtConfig?.types?.[type]?.minimum_score;
  return override ?? mtConfig?.minimum_score ?? 85;
}

function applyScore(body, score) {
  body.minimumNameScore = typeof body.minimumNameScore === 'number' ? score : String(score);
  return body;
}

function selectedKeysFor(type) {
  const setting = mtConfig?.types?.[type];
  return setting && setting.enabled ? setting.fields || [] : [];
}

function catalogField(type, tag) {
  return (catalogByType[type]?.fields || []).find(field => field.tag === tag);
}

// ISO 15022 fields (categories 3/5) start with a ":QUAL//" or ":QUAL/ISSR/" qualifier.
function stripQualifier(value) {
  return value.replace(/^:[A-Z0-9]{4}\/[A-Z0-9]*\//, '');
}

// Persist every original tag occurrence in message order. Keep the exact tag
// payload (including line breaks and spacing) separately from display parsing.
function extractPersistedFields(text) {
  const matches = [...text.matchAll(/^:([0-9]{2}[A-Z]?):/gm)];
  return matches.map((match, index) => {
    const start = match.index + match[0].length;
    const end = index + 1 < matches.length ? matches[index + 1].index : text.length;
    const tag = match[1].toUpperCase();
    return {
      sequence: index + 1,
      tag: tag.slice(0, 2),
      option: tag.length > 2 ? tag.slice(2) : null,
      original_value: text.slice(start, end)
    };
  });
}

function splitPartyValue(tag, value) {
  const result = {};
  const lines = cleanLines(value);
  if (!lines.length) return result;
  if (tag.endsWith('F')) {
    const accountLine = lines.find(line => line.startsWith('/'));
    if (accountLine) result.account = accountLine.replace(/^\/+/, '');
    const nameLine = lines.find(line => line.startsWith('1/'));
    if (nameLine) result.name = nameLine.slice(2).trim();
    else if (!accountLine && lines[0].startsWith('1/')) result.name = lines[0].slice(2).trim();
    const address = lines.filter(line => /^[2-4]\//.test(line)).map(line => line.slice(2).trim());
    if (address.length) result.address = address.join('\n');
  } else {
    const accountIndex = lines.findIndex(line => line.startsWith('/'));
    if (accountIndex >= 0) result.account = lines[accountIndex].replace(/^\/+/, '');
    const partyLines = lines.filter((_, index) => index !== accountIndex);
    if (partyLines.length) result.name = partyLines[0];
    if (partyLines.length > 1) result.address = partyLines.slice(1).join('\n');
  }
  return result;
}

function parseMessage(text) {
  const configuredTypes = mtConfig.message_types || [];
  const headerType = detectMessageType(text);
  const fallbackWrap = document.getElementById('fallback-type-wrap');
  const fallback = document.getElementById('fallback-message-type');
  if (headerType) {
    fallbackWrap.classList.add('d-none');
    const resolved = resolveConfiguredType(headerType, configuredTypes);
    activeMessageType = resolved;
    messageTypeMatches = Boolean(resolved);
    if (!resolved) messageTypeError = `This message is ${headerType}, which is not enabled in MT settings.`;
    else if (resolved !== headerType) messageTypeError = '';
  } else {
    fallbackWrap.classList.toggle('d-none', configuredTypes.length <= 1);
    if (!fallback.options.length || !configuredTypes.includes(fallback.value)) {
      fallback.replaceChildren(...configuredTypes.map(type => new Option(type, type)));
    }
    activeMessageType = configuredTypes.length === 1 ? configuredTypes[0] : fallback.value;
    messageTypeMatches = Boolean(activeMessageType);
    messageTypeError = messageTypeMatches ? '' : 'Select a configured message type because this message has no type header.';
  }
  if (!messageTypeMatches) {
    tagOccurrences = [];
    document.getElementById('parsed-fields').classList.add('d-none');
    return [];
  }
  messageTypeError = '';
  const allowedTags = [...new Set(selectedKeysFor(activeMessageType).map(key => key.split(':')[0]))];
  const matches = [...text.matchAll(/^:([0-9]{2}[A-Z]?):/gm)];
  const parsed = [];
  tagOccurrences = [];
  for (let index = 0; index < matches.length; index++) {
    const match = matches[index];
    const tag = match[1].toUpperCase();
    const catalogTag = allowedTags.find(candidate => tagMatches(candidate, tag));
    if (!catalogTag) continue;
    const start = match.index + match[0].length;
    const end = index + 1 < matches.length ? matches[index + 1].index : text.length;
    const value = stripQualifier(text.slice(start, end).replace(/\r/g, '').trim()).trim();
    if (!value) continue;
    const field = catalogField(activeMessageType, catalogTag);
    const parts = field?.kind === 'party' ? splitPartyValue(tag, value) : {};
    tagOccurrences.push({ tag, catalogTag, value, parts });
    parsed.push({ label: `:${tag}:`, value });
    for (const [part, partValue] of Object.entries(parts)) parsed.push({ label: `:${tag}: ${part}`, value: partValue });
  }
  return parsed;
}

function withValidationFlag(base, text) {
  const flag = (text.match(/\{119:([A-Z]+)\}/i) || text.match(/119\s*:\s*([A-Z]+)/i) || [])[1]?.toUpperCase();
  if (!flag) return base;
  if ((base === 'MT202' || base === 'MT205') && flag === 'COV') return `${base}COV`;
  if ((base === 'MT102' && flag === 'STP') || (base === 'MT103' && (flag === 'STP' || flag === 'REMIT'))) return `${base}${flag}`;
  return base;
}

function detectMessageType(text) {
  const block2 = text.match(/\{2:[IO](\d{3})/i);
  if (block2) return withValidationFlag(`MT${block2[1]}`, text);
  const plain = text.match(/^\s*(MT\d{3})\b/im);
  if (!plain) return null;
  return withValidationFlag(plain[1].toUpperCase(), text);
}

function renderParsed(parsed) {
  const list = document.getElementById('parsed-list');
  list.replaceChildren();
  for (const item of parsed) {
    const row = document.createElement('div');
    row.className = 'parsed-field';
    const label = document.createElement('strong');
    label.textContent = item.label;
    const value = document.createElement('span');
    value.textContent = item.value;
    row.append(label, value);
    list.append(row);
  }
  document.getElementById('parsed-fields').classList.toggle('d-none', parsed.length === 0);
  document.getElementById('parse-summary').textContent = !messageTypeMatches ? messageTypeError : parsed.length
    ? `${parsed.length} values parsed.` : 'No configured MT tags were found in this message.';
}

async function loadMessageBics(rawMessage) {
  const requestId = ++bicLookupSequence;
  const panel = document.getElementById('parsed-bics');
  const status = document.getElementById('bic-lookup-status');
  const list = document.getElementById('bic-lookup-list');
  panel.classList.remove('d-none');
  if (!rawMessage.trim()) {
    status.textContent = 'No message';
    list.replaceChildren();
    const empty = document.createElement('p');
    empty.className = 'small muted mb-0';
    empty.textContent = 'Paste or load a message to check its BICs.';
    list.append(empty);
    return;
  }
  status.textContent = 'Checking loaded BIC directory…';
  list.replaceChildren();
  try {
    const csrf = await csrfHeaders();
    const result = await api('/api/mt-bic-detect', {
      method: 'POST',
      headers: { ...csrf, 'Content-Type': 'application/json' },
      body: JSON.stringify({ raw_message: rawMessage })
    });
    if (requestId !== bicLookupSequence) return;
    const items = result.items || [];
    status.textContent = items.length ? 'Counterparty bank' : 'No counterparty BIC found';
    if (!items.length) {
      const empty = document.createElement('p');
      empty.className = 'small muted mb-0';
      empty.textContent = 'No 8 or 11 character BIC was found in the message.';
      list.append(empty);
      return;
    }
    for (const bic of items) {
      const row = document.createElement('div');
      row.className = `border rounded p-3 mb-2 ${bic.found ? 'border-success-subtle' : bic.lookup_status === 'unavailable' ? 'border-secondary-subtle' : 'border-warning-subtle'}`;
      const heading = document.createElement('div');
      heading.className = 'd-flex flex-wrap justify-content-between align-items-center gap-2';
      const code = document.createElement('strong');
      code.className = 'font-monospace';
      code.textContent = bic.bic_code || '';
      const badge = document.createElement('span');
      const parentBicMatch = bic.found && bic.match_type === 'bic8';
      badge.className = bic.found ? `badge ${parentBicMatch ? 'text-bg-info' : 'text-bg-success'}`
        : bic.lookup_status === 'unavailable' ? 'badge text-bg-secondary' : 'badge text-bg-warning';
      badge.textContent = bic.found ? (parentBicMatch ? 'MATCHED BY BIC8' : 'FOUND IN DIRECTORY')
        : bic.lookup_status === 'unavailable' ? 'DIRECTORY UNAVAILABLE' : 'NOT IN DIRECTORY';
      heading.append(code, badge);
      const details = document.createElement('div');
      details.className = 'small mt-2';
      if (bic.found) {
        details.textContent = `${bic.institution_name || 'Institution name unavailable'} · ${bic.country_name || bic.iso_country || 'Country not listed'}`;
      } else {
        details.textContent = bic.lookup_status === 'unavailable'
          ? 'The BIC directory could not be checked.'
          : 'No matching BIC record exists in the loaded directory.';
      }
      row.append(heading, details);
      list.append(row);
    }
  } catch (error) {
    if (requestId !== bicLookupSequence) return;
    status.textContent = 'Lookup failed';
    const message = document.createElement('p');
    message.className = 'small text-danger mb-0';
    message.textContent = `Could not check the loaded BIC directory: ${error.message}`;
    list.append(message);
  }
}

function buildBody(selectedValue = '') {
  return {
    customerNumber: '',
    customerType: '',
    name: selectedValue,
    nameNat: '',
    listType: '',
    minimumNameScore: '85',
    program: '',
    address: '',
    city: '',
    state: '',
    country: '',
    idNum: '',
    channelType: '2',
    filteredMethod: 3,
    inOutCheck: 0,
    branchCode: '',
    customerPreOrCustomer: '',
    motherNameEnglish: '',
    motherNameArabic: '',
    countryOfBirth: '',
    dateOfBirth: '',
    deltaFlag: ''
  };
}

function buildAlternativeBody(selectedValue = '') {
  const template = integrationConfig?.alternative_screening_body_template || {
    customerType: '', country: '', city: '', countryOfBirth: '', state: '', idNum: '',
    dateOfBirth: '', motherNameEnglish: '', motherNameArabic: '', name: '{name}',
    listType: '', minimumNameScore: '50', filteredMethod: 3, format: 'xml'
  };
  function replaceName(value) {
    if (Array.isArray(value)) return value.map(replaceName);
    if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([key, nested]) => [key, replaceName(nested)]));
    return typeof value === 'string' ? value.replaceAll('{name}', selectedValue) : value;
  }
  const body = replaceName(template);
  body.name = selectedValue;
  return body;
}

function buildScreeningFields() {
  const fields = [];
  if (!activeMessageType || !messageTypeMatches) return fields;
  if (mxPreview) return (mxPreview.screening_fields || []).map(field => ({ ...field }));
  for (const key of selectedKeysFor(activeMessageType)) {
    const [catalogTag, part] = key.split(':');
    for (const occurrence of tagOccurrences) {
      if (occurrence.catalogTag !== catalogTag) continue;
      const hasPartyParts = Object.keys(occurrence.parts).length > 0;
      const value = part === 'full' ? occurrence.value
        : occurrence.parts[part] || (!hasPartyParts && part === 'name' ? occurrence.value : '');
      if (!value || !value.trim()) continue;
      fields.push({ field_tag: occurrence.tag, option: occurrence.tag.length > 2 ? occurrence.tag.slice(2) : null,
        target: PART_TARGET[part] || 'name', value });
    }
  }
  return fields;
}

function updatePreview() {
  const fields = previewFields();
  const mode = integrationConfig?.screening_api_mode || 'primary';
  const makeBody = mode === 'alternative' ? buildAlternativeBody : buildBody;
  const score = minimumScoreFor(activeMessageType);
  const bankSettings = mtConfig?.types?.[activeMessageType] || {};
  const scoreLabel = document.getElementById('active-score');
  if (scoreLabel) scoreLabel.textContent = `${score}%${activeMessageType && mtConfig?.types?.[activeMessageType]?.minimum_score != null ? ` (${activeMessageType} override)` : ''}`;
  const banks = fields.filter(field => field.target === 'bank_name').length;
  const countries = fields.filter(field => field.target === 'country').length;
  const parts = [`${fields.length - banks - countries} field value${fields.length - banks - countries === 1 ? '' : 's'}`];
  if (bankSettings.detect_bic) parts.push(`${banks} bank name${banks === 1 ? '' : 's'}`);
  if (bankSettings.detect_country) parts.push(`${countries} bank countr${countries === 1 ? 'y' : 'ies'}`);
  document.getElementById('request-preview-label').textContent =
    `Review generated requests: ${fields.length} in total (${parts.join(' + ')}), each value in "name", minimumNameScore ${score}`;
  document.getElementById('body-preview').value = fields.map((field, index) => {
    const body = applyScore(makeBody(field.value), score);
    const source = fieldSourceLabel(field, mxPreview ? 'MX' : 'MT');
    return `REQUEST ${index + 1} · ${source}\n${JSON.stringify(body, null, 2)}`;
  }).join('\n\n');
}

function renderMappings() {
  const root = document.getElementById('mapping-summary');
  root.replaceChildren();
  const types = activeMessageType && messageTypeMatches ? [activeMessageType] : (mtConfig?.message_types || []);
  for (const type of types) {
    const entry = catalogByType[type];
    const keys = selectedKeysFor(type);
    const bankSettings = mtConfig?.types?.[type] || {};
    if (!keys.length && !bankSettings.detect_bic && !bankSettings.detect_country) continue;
    const item = document.createElement('div');
    item.className = 'col-12';
    const line = document.createElement('div');
    line.className = 'mapping-summary-item';
    const heading = document.createElement('strong');
    heading.textContent = `${type}${entry ? ` · ${entry.title}` : ''}`;
    const list = document.createElement('div');
    list.className = 'small muted mt-1';
    const isMx = entry?.family === 'MX';
    const fieldSummary = keys.map(key => {
      const [tag, part] = key.split(':');
      const field = catalogField(type, tag);
      return `${isMx ? `<${tag}>` : `:${tag}:`} ${field ? field.label : ''} (${mtCatalog?.part_labels?.[part] || part})`;
    }).join(' · ');
    const detectionSummary = [
      bankSettings.detect_bic ? 'Bank name from each message BIC (own request)' : '',
      bankSettings.detect_country ? 'Bank country from each message BIC (own request)' : '',
    ].filter(Boolean).join(' · ');
    list.textContent = [fieldSummary, detectionSummary].filter(Boolean).join(' · ');
    line.append(heading, list);
    item.append(line);
    root.append(item);
  }
  if (!root.children.length) root.textContent = 'No message fields are selected. Configure the MT settings first.';
}

function renderScreeningRequestResults(results, sortMode = 'score', bicDetails = []) {
  const root = document.getElementById('detection-list');
  root.replaceChildren();
  if (bicDetails.length) {
    const directory = document.createElement('section');
    directory.className = 'info-card mb-3';
    const title = document.createElement('strong');
    title.textContent = `BIC directory matches (${bicDetails.length})`;
    const list = document.createElement('ul');
    list.className = 'small mb-0 mt-2';
    for (const detail of bicDetails) {
      const item = document.createElement('li');
      item.textContent = `${detail.bic_code || detail.full_bic || ''} · ${detail.institution_name || 'Unknown bank'} · ${detail.country_name || detail.iso_country || 'Country unavailable'}${detail.city ? ` · ${detail.city}` : ''}`;
      list.append(item);
    }
    directory.append(title, list);
    root.append(directory);
  }
  if (!results?.length) {
    const note = document.createElement('p');
    note.className = 'muted mb-0';
    note.textContent = bicDetails.length
      ? 'BICs were resolved, but no screenable bank name or selected MT field was available.'
      : 'No screening requests were generated. Select MT fields or enable BIC detection in MT settings.';
    root.append(note);
    return;
  }
  for (const item of results || []) {
    // One detection per screened value; its alerts are listed one by one inside it.
    const wrap = document.createElement('div');
    wrap.className = 'alert-view mb-3';
    const source = fieldSourceLabel(item.screened_field, lastFamily);
    const bankContext = item.screened_field.target === 'country' && item.screened_field.bank_name
      ? ` (${item.screened_field.bank_name})` : '';
    const status = item.persistence?.screening_status || (item.success ? 'CLEAR' : 'ERROR');
    const note = techView()
      ? [`Request ${item.request_number}`, item.status_code ? `HTTP ${item.status_code}` : '', item.error || ''].filter(Boolean).join(' · ')
      : status === 'ERROR' ? 'This value could not be screened. Please try again or contact your administrator.' : null;
    window.ScreeningResults.renderDetection(wrap, {
      value: item.screened_field.value || '', source: `${source}${bankContext}`, status, note, sortMode,
      alerts: status === 'HIT' ? window.ScreeningResults.alertsFromBody(item.body) : [],
    });
    root.append(wrap);
  }
}

Promise.all([api('/api/mt-catalog'), api('/api/mt-config')]).then(([catalogData, config]) => {
  mtCatalog = catalogData;
  catalogByType = Object.fromEntries(catalogData.message_types.map(entry => [entry.type, entry]));
  mtConfig = config;
  const enabled = config.message_types || [];
  document.getElementById('message-type-label').textContent = enabled.length
    ? `${enabled.length} type(s): ${enabled.slice(0, 12).join(', ')}${enabled.length > 12 ? ', …' : ''}` : 'None selected';
  renderMappings();
  updatePreview();
}).catch(error => showMessage(error.message));

api('/api/config', {}, 'configuration').then(config => {
  if (!config.configured) throw new Error('Save the AML connection settings before screening an MT message.');
  integrationConfig = config;
  updatePreview();
  // The API method is chosen by an administrator in the Control Center; just enable sending.
  connected = true;
  sendButton.disabled = false;
}).catch(error => { connected = false; showMessage(techView() ? error.message : NOT_AVAILABLE); });

document.getElementById('message-file').addEventListener('change', async event => {
  const file = event.target.files?.[0];
  if (!file) return;
  document.getElementById('mt-message').value = await file.text();
  document.getElementById('parse-button').click();
});

document.getElementById('parse-button').addEventListener('click', async () => {
  if (!mtConfig) return showMessage('Message rules are still loading.');
  const rawMessage = document.getElementById('mt-message').value;
  if (looksLikeXml(rawMessage)) {
    serverFields = null;
    await parseMxMessage(rawMessage);
    loadMessageBics(rawMessage);
    renderMappings();
    updatePreview();
    return;
  }
  mxPreview = null;
  lastFamily = 'MT';
  setFormatBadge(rawMessage.trim() ? 'MT' : null);
  renderParsed(parseMessage(rawMessage));
  loadMessageBics(rawMessage);
  renderMappings();
  updatePreview();
  loadServerFields(rawMessage);
});

document.getElementById('fallback-message-type').addEventListener('change', () => {
  if (!mtConfig) return;
  const rawMessage = document.getElementById('mt-message').value;
  renderParsed(parseMessage(rawMessage));
  loadMessageBics(rawMessage);
  renderMappings();
  updatePreview();
  loadServerFields(rawMessage);
});


sendButton.addEventListener('click', async () => {
  const screeningFields = buildScreeningFields();
  if (!messageTypeMatches) return showMessage(messageTypeError || 'This message type is not turned on in the message rules.');
  const activeTypeSettings = mtConfig?.types?.[activeMessageType] || {};
  if (!screeningFields.length && !activeTypeSettings.detect_bic && !activeTypeSettings.detect_country) {
    return showMessage('No selected field has a value to screen.');
  }
  sendButton.disabled = true;
  try {
    const rawMessage = document.getElementById('mt-message').value;
    const request = mxPreview
      ? { url: '/api/aml/screen-message', body: { raw_message: rawMessage } }
      : { url: '/api/aml/screen-mt', body: {
          raw_message: rawMessage,
          message_type: activeMessageType || 'MTUNKNOWN',
          parsed_fields: extractPersistedFields(rawMessage),
          screening_fields: screeningFields
        } };
    const result = await api(request.url, {
      method: 'POST', headers: { ...(await csrfHeaders()), 'Content-Type': 'application/json' },
      body: JSON.stringify(request.body)
    }, 'send-request');
    const persistence = result.persistence;
    const resolvedBanks = result.bic_details || [];
    const outcome = { HIT: 'possible match found — review the results below', CLEAR: 'no matches found', ERROR: 'not completed' }[persistence.screening_status] || persistence.screening_status;
    showMessage(techView()
      ? `${persistence.screening_status}: sent ${result.summary.request_count} requests with minimum score ${result.summary.minimum_score}. Resolved ${resolvedBanks.length} message BIC(s). Saved message ${persistence.message_id}; result IDs ${persistence.result_ids.join(', ')}${persistence.duplicate_message ? ' (existing message)' : ''}.`
      : `Screening complete: ${outcome}. ${result.summary.request_count} value(s) checked at a minimum score of ${result.summary.minimum_score}%. Saved as message #${persistence.message_id}.`,
      result.success);
    lastRequestResults = result.results;
    renderScreeningRequestResults(lastRequestResults, document.getElementById('detection-sort').value, resolvedBanks);
    document.getElementById('detection-panel').classList.remove('d-none');
    document.getElementById('response-headers').textContent = JSON.stringify(result.results.map(item => ({
      request_number: item.request_number, screened_field: item.screened_field,
      api_mode: item.api_mode, endpoint: item.endpoint, method: item.method,
      status_code: item.status_code, headers: item.headers || {}, persistence: item.persistence
    })), null, 2);
    document.getElementById('response-body').textContent = JSON.stringify(result.results.map(item => ({
      request_number: item.request_number, request_body: item.request_body,
      body: item.body, error: item.error
    })).concat([{ bic_details: result.bic_details || [] }]), null, 2);
    document.getElementById('response-details').classList.remove('d-none');
    document.getElementById('response-details').dataset.resultUrl = `/api/mt-messages/${persistence.message_id}`;
  } catch (error) {
    showMessage(techView() ? error.message : SCREEN_FAILED);
    document.getElementById('response-details').classList.add('d-none');
  } finally { sendButton.disabled = !connected; }
});

document.getElementById('detection-sort').addEventListener('change', event => {
  if (lastRequestResults !== null) renderScreeningRequestResults(lastRequestResults, event.target.value);
});

document.getElementById('load-persisted-record').addEventListener('click', async event => {
  const url = document.getElementById('response-details').dataset.resultUrl;
  if (!url) return;
  const button = event.currentTarget;
  const output = document.getElementById('persisted-record');
  button.disabled = true;
  try {
    const record = await api(url);
    output.textContent = JSON.stringify(record, null, 2);
    output.classList.remove('d-none');
  } catch (error) {
    showMessage(error.message);
  } finally { button.disabled = false; }
});

const mtLogoutBtn = document.getElementById('logout');
if (mtLogoutBtn) {
  mtLogoutBtn.addEventListener('click', async () => {
    try {
      await api('/api/auth/logout', { method: 'POST', headers: await csrfHeaders() }, 'logout');
      location.assign('/login?signed_out=1');
    } catch (error) { showMessage(error.message); }
  });
}

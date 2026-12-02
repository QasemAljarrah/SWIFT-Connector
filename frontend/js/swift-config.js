'use strict';
// =============================================================================
// SWIFT Configuration: message rules (MT + MX) and duplicate detection.
// Uses the shared helpers in cc-core.js.
// =============================================================================

// =============================================================================
// 03 · Message rules (MT + MX)
// =============================================================================
const rules = {
  catalog: null, byType: {}, settings: {}, minimumScore: 85,
  family: 'MT', selected: { MT: null, MX: null },
  // Category shown in the list, per family: 'all', 'on' (screened only) or a category id.
  category: { MT: null, MX: null },
};
const CATEGORY_STORE = 'swift_rules_category';

const FAMILY_TEXT = {
  MT: { bicTitle: 'Screen the counterparty bank name', bicHelp: 'Looked up from its BIC.', countryHelp: 'The counterparty bank’s country.' },
  MX: { bicTitle: 'Screen every agent bank name', bicHelp: 'Looked up from each agent BIC.', countryHelp: 'The country of each agent bank.' },
};

function typeSetting(type) {
  if (!rules.settings[type]) rules.settings[type] = { enabled: false, fields: [], detect_bic: false, detect_country: false, minimum_score: null };
  return rules.settings[type];
}

function isOn(type) {
  const item = rules.settings[type];
  return Boolean(item && item.enabled && (item.fields.length || item.detect_bic || item.detect_country));
}

function cleanRules() {
  const result = {};
  for (const [type, item] of Object.entries(rules.settings)) {
    const score = item.minimum_score ?? null;
    if (item.enabled || item.fields.length || item.detect_bic || item.detect_country || score !== null) {
      result[type] = { enabled: Boolean(item.enabled), fields: [...item.fields], minimum_score: score,
        detect_bic: Boolean(item.detect_bic), detect_country: Boolean(item.detect_country) };
    }
  }
  return result;
}

function rulesSnapshot() { return JSON.stringify({ s: rules.minimumScore, t: cleanRules() }); }

function familyOf(type) { return rules.byType[type]?.family || 'MT'; }

// One tick per field: the parts screened for a ticked field are chosen here,
// so users never deal with name / account / address details.
function fieldKeys(field) {
  const parts = field.parts.includes('name') ? field.parts.filter(part => part === 'name' || part === 'address')
    : field.parts.includes('full') ? ['full'] : field.parts;
  return parts.map(part => `${field.tag}:${part}`);
}
function isFieldOn(item, field) { return field.parts.some(part => item.fields.includes(`${field.tag}:${part}`)); }
function fieldCount(type) {
  const entry = rules.byType[type];
  const item = rules.settings[type];
  return entry && item ? entry.fields.filter(field => isFieldOn(item, field)).length : 0;
}

function updateRulesSummary() {
  const on = Object.keys(rules.settings).filter(isOn);
  const mt = on.filter(type => familyOf(type) === 'MT').length;
  const mx = on.filter(type => familyOf(type) === 'MX').length;
  document.querySelector('[data-family-count="MT"]').textContent = mt;
  document.querySelector('[data-family-count="MX"]').textContent = mx;
  const fields = on.reduce((sum, type) => sum + fieldCount(type), 0);
  $('rules-summary').textContent = `${mt} MT + ${mx} MX messages screened · ${fields} fields · minimum score ${rules.minimumScore}%`;
  setTile('rules', on.length ? 'ok' : 'warn', `${mt} MT · ${mx} MX messages screened`, on.length ? `${fields} fields · minimum score ${rules.minimumScore}%` : 'No message type is screened');
}

function stateBadge(type) {
  const item = rules.settings[type];
  const badge = document.createElement('span');
  badge.className = 'cc-type-state';
  if (isOn(type)) {
    badge.classList.add('on');
    const count = fieldCount(type);
    badge.textContent = count ? `${count} field${count === 1 ? '' : 's'}` : 'bank checks';
    badge.title = [count ? `${count} field(s)` : '', item.detect_bic ? 'bank names' : '', item.minimum_score != null ? `score ${item.minimum_score}%` : ''].filter(Boolean).join(' · ');
  } else {
    badge.classList.add('off');
    badge.textContent = 'Off';
  }
  return badge;
}

function typeButton(entry) {
  const button = document.createElement('button');
  button.type = 'button';
  const active = entry.type === rules.selected[rules.family];
  const on = isOn(entry.type);
  button.className = `cc-type${active ? ' active' : ''}${on ? ' is-on' : ''}`;
  button.dataset.type = entry.type;
  button.setAttribute('role', 'option');
  button.setAttribute('aria-selected', String(active));
  button.tabIndex = active ? 0 : -1;
  const head = document.createElement('span');
  head.className = 'cc-type-head';
  const code = document.createElement('span');
  code.className = 'cc-type-code';
  code.textContent = entry.type;
  head.append(code, stateBadge(entry.type));
  const label = document.createElement('span');
  label.className = 'cc-type-title';
  label.textContent = entry.title;
  button.title = `${entry.type} · ${entry.title}`;
  button.append(head, label);
  // Keep keyboard focus on the (re-drawn) button so the arrow keys keep working after a click.
  // A click opens the type; a click on the open type closes it again.
  button.addEventListener('click', () => (active ? clearSelection(entry.type) : selectType(entry.type, true)));
  return button;
}

/** "Category 1 · Customer payments" -> "1 · Customer payments" (MX titles stay as they are). */
function catLabel(cat) { return cat.title.replace(/^Category\s+/i, ''); }
const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`;

/** Column headings, shown only by the Table design (hidden in the others). */
function tableHead(className, labels) {
  const head = document.createElement('div');
  head.className = className;
  head.setAttribute('aria-hidden', 'true');
  for (const text of labels) {
    const cell = document.createElement('span');
    cell.textContent = text;
    head.append(cell);
  }
  return head;
}

function groupTitle(text, detail = '') {
  const title = document.createElement('div');
  title.className = 'cc-type-group-title';
  title.textContent = text;
  if (detail) {
    const count = document.createElement('span');
    count.textContent = detail;
    title.append(count);
  }
  return title;
}

function familyCategories() {
  return rules.catalog.categories.filter(cat => cat.family === rules.family
    && rules.catalog.message_types.some(entry => entry.family === rules.family && entry.category === cat.id));
}
function familyTypes() { return rules.catalog.message_types.filter(entry => entry.family === rules.family); }
function categoryOf(type) { return rules.byType[type]?.category; }

function currentCategory() {
  const value = rules.category[rules.family];
  if (value === 'all' || value === 'on') return value;
  return familyCategories().some(cat => String(cat.id) === String(value)) ? String(value) : 'all';
}

function setCategory(value, remember = true) {
  rules.category[rules.family] = String(value);
  if (remember) {
    try {
      const saved = JSON.parse(localStorage.getItem(CATEGORY_STORE) || '{}');
      saved[rules.family] = String(value);
      localStorage.setItem(CATEGORY_STORE, JSON.stringify(saved));
    } catch (_) { /* storage blocked: not remembered */ }
  }
}

/** The category dropdown: every category with how many of its messages are screened. */
function renderCategorySelect() {
  const select = $('type-category');
  const types = familyTypes();
  const screened = types.filter(entry => isOn(entry.type)).length;
  const options = [['all', `All categories (${types.length})`], ['on', `Screened only (${screened})`]];
  for (const cat of familyCategories()) {
    const on = types.filter(entry => entry.category === cat.id && isOn(entry.type)).length;
    options.push([String(cat.id), `${catLabel(cat)}${on ? ` · ${on} on` : ''}`]);
  }
  select.replaceChildren(...options.map(([value, text]) => {
    const option = document.createElement('option');
    option.value = value;
    option.textContent = text;
    return option;
  }));
  select.value = currentCategory();
}

function renderTypeList() {
  renderCategorySelect();
  const root = $('type-list');
  root.replaceChildren();
  const query = $('type-search').value.trim().toLowerCase();
  const category = currentCategory();
  const types = familyTypes();
  let groups;
  if (query) {
    // Searching always looks in every category, so "103" finds MT103 whatever is selected.
    const words = query.split(/\s+/);
    const hits = types.filter(entry => words.every(word => `${entry.type} ${entry.title}`.toLowerCase().includes(word)));
    groups = familyCategories().map(cat => [catLabel(cat), hits.filter(entry => entry.category === cat.id)]);
    $('type-hint').textContent = `${plural(hits.length, 'result')} in all categories`;
  } else if (category === 'on') {
    const on = types.filter(entry => isOn(entry.type));
    groups = familyCategories().map(cat => [catLabel(cat), on.filter(entry => entry.category === cat.id)]);
    $('type-hint').textContent = on.length ? `${plural(on.length, 'message type')} screened` : '';
  } else if (category === 'all') {
    const on = types.filter(entry => isOn(entry.type));
    groups = [[`Screened`, on], ...familyCategories().map(cat => [catLabel(cat), types.filter(entry => entry.category === cat.id && !isOn(entry.type))])];
    $('type-hint').textContent = `${plural(types.length, 'message type')} · ${on.length} screened`;
  } else {
    const inCat = types.filter(entry => String(entry.category) === category);
    const on = inCat.filter(entry => isOn(entry.type)).length;
    groups = [[null, inCat]];
    $('type-hint').textContent = `${plural(inCat.length, 'message type')} · ${on} screened`;
  }
  if (groups.some(([, entries]) => entries.length)) root.append(tableHead('cc-typetable-head', ['Type', 'Name', 'Status']));
  for (const [title, entries] of groups) {
    if (!entries.length) continue;
    if (title) {
      const on = entries.filter(entry => isOn(entry.type)).length;
      root.append(groupTitle(title, title === 'Screened' ? String(entries.length) : (on ? `${on} on` : String(entries.length))));
    }
    entries.forEach(entry => root.append(typeButton(entry)));
  }
  if (!root.children.length) {
    const empty = document.createElement('div');
    empty.className = 'cc-type-empty';
    const text = document.createElement('p');
    text.textContent = query ? `No message type matches “${$('type-search').value.trim()}”.`
      : category === 'on' ? `No ${rules.family} message type is screened yet.` : 'No message type in this category.';
    empty.append(text);
    const reset = document.createElement('button');
    reset.type = 'button';
    reset.className = 'btn btn-sm btn-outline-secondary';
    reset.textContent = query ? 'Clear the search' : 'Show all categories';
    reset.addEventListener('click', () => {
      $('type-search').value = '';
      if (!query) setCategory('all');
      renderTypeList();
      $('type-search').focus();
    });
    empty.append(reset);
    root.append(empty);
  }
  $('type-search-clear').hidden = !query;
  if (!root.querySelector('.cc-type[tabindex="0"]')) root.querySelector('.cc-type')?.setAttribute('tabindex', '0');
}

/** Show the category that holds this type (unless all categories or a search are shown). */
function revealType(type) {
  const category = currentCategory();
  if ($('type-search').value.trim() || category === 'all') return;
  if (category === 'on' && isOn(type)) return;
  if (String(categoryOf(type)) !== category) setCategory(categoryOf(type));
}

// "Screened now" view: every message type that is screened, MT and MX, as a table.
function renderScreenedStrip() {
  const root = $('screened-strip');
  root.replaceChildren();
  const on = Object.keys(rules.settings).filter(isOn)
    .sort((a, b) => familyOf(a).localeCompare(familyOf(b)) || a.localeCompare(b, undefined, { numeric: true }));
  $('screened-count').textContent = String(on.length);
  if (!on.length) {
    const none = document.createElement('p');
    none.className = 'cc-screened-none';
    none.textContent = 'Nothing is screened yet. Open “Configure messages” and turn a message type on.';
    root.append(none);
    return;
  }
  const cell = (tag, text, className = '') => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    node.textContent = text;
    return node;
  };
  const table = document.createElement('table');
  table.className = 'cc-screened-table';
  table.append(cell('caption', 'Message types screened now. Select a row to change its settings.', 'visually-hidden'));
  const head = document.createElement('thead');
  const headRow = document.createElement('tr');
  for (const [label, className] of [['Type', ''], ['Name', ''], ['Format', ''], ['Fields', 'num'], ['Bank checks', ''], ['Minimum score', 'num']]) {
    const th = cell('th', label, className);
    th.scope = 'col';
    headRow.append(th);
  }
  head.append(headRow);
  const body = document.createElement('tbody');
  for (const type of on) {
    const item = rules.settings[type];
    const entry = rules.byType[type];
    const row = document.createElement('tr');
    row.tabIndex = 0;
    row.setAttribute('aria-label', `${type}: change its settings`);
    const checks = [item.detect_bic ? 'Bank names' : '', item.detect_country ? 'Bank country' : ''].filter(Boolean).join(' · ') || '—';
    const score = item.minimum_score != null ? `${item.minimum_score}% (own)` : `${rules.minimumScore}%`;
    row.append(cell('td', type, 'cc-screened-type'), cell('td', entry?.title || '—'),
      cell('td', familyOf(type) === 'MX' ? 'MX · ISO 20022' : 'MT · SWIFT FIN'),
      cell('td', String(fieldCount(type)), 'num'), cell('td', checks), cell('td', score, 'num'));
    const open = () => {
      showRulesView('configure');
      if (familyOf(type) !== rules.family) switchFamily(familyOf(type));
      revealType(type);
      selectType(type);
      $('type-editor').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    };
    row.addEventListener('click', open);
    row.addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); open(); } });
    body.append(row);
  }
  table.append(head, body);
  root.append(table);
}

// The two views of the section: configure, and the list of what is screened now.
const RULE_VIEWS = [['configure', 'view-configure', 'rules-config-view'], ['score', 'view-score', 'rules-score-view'],
  ['screened', 'view-screened', 'rules-screened-view']];
function showRulesView(view) {
  for (const [id, tab, panel] of RULE_VIEWS) {
    const on = id === view;
    $(panel).hidden = !on;
    $(tab).setAttribute('aria-selected', String(on));
    $(tab).tabIndex = on ? 0 : -1;
  }
}
for (const [id, tab] of RULE_VIEWS) $(tab).addEventListener('click', () => showRulesView(id));
document.querySelector('.cc-viewtabs').addEventListener('keydown', event => {
  if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
  const index = RULE_VIEWS.findIndex(([, tab]) => $(tab).getAttribute('aria-selected') === 'true');
  const next = RULE_VIEWS[(index + (event.key === 'ArrowRight' ? 1 : RULE_VIEWS.length - 1)) % RULE_VIEWS.length];
  showRulesView(next[0]);
  $(next[1]).focus();
  event.preventDefault();
});

/** Close the open message type: nothing selected, so no fields are shown. */
function clearSelection(type) {
  rules.selected[rules.family] = null;
  renderTypeList();
  renderEditor();
  $('type-list').querySelector(`[data-type="${CSS.escape(type)}"]`)?.focus();
}

function selectType(type, focus = false) {
  rules.selected[rules.family] = type;
  renderTypeList();
  renderEditor();
  const button = $('type-list').querySelector(`[data-type="${CSS.escape(type)}"]`);
  if (button) {
    button.scrollIntoView({ block: 'nearest' });
    if (focus) button.focus();
  }
}

function renderEditor() {
  const type = rules.selected[rules.family];
  const entry = rules.byType[type];
  $('editor-empty').hidden = Boolean(entry);
  $('editor-body').hidden = !entry;
  if (!entry) return;
  const item = rules.settings[type] || { enabled: false, fields: [], detect_bic: false, detect_country: false, minimum_score: null };
  const text = FAMILY_TEXT[entry.family];
  const category = rules.catalog.categories.find(cat => cat.id === entry.category && cat.family === entry.family);
  $('editor-family').textContent = entry.family === 'MX' ? 'MX · ISO 20022' : 'MT · SWIFT FIN';
  $('editor-family').className = `cc-family-pill${entry.family === 'MX' ? ' mx' : ''}`;
  $('editor-title').textContent = `${entry.type} · ${entry.title}`;
  $('editor-subtitle').textContent = [category ? category.title : '',
    entry.default_version ? `Default MX message · version ${entry.default_version}` : ''].filter(Boolean).join(' · ');
  $('editor-enabled').checked = Boolean(item.enabled);
  $('editor-enabled-label').textContent = item.enabled ? `Screening ${entry.type}` : `Screen ${entry.type}`;
  $('editor-off').hidden = Boolean(item.enabled);
  $('editor-off-text').textContent = `${entry.type} is not screened.`;
  $('field-rows').classList.toggle('is-off', !item.enabled);
  $('editor-bic').checked = Boolean(item.detect_bic);
  $('editor-country').checked = Boolean(item.detect_country);
  $('editor-bic-title').textContent = text.bicTitle;
  $('editor-bic-help').textContent = text.bicHelp;
  $('editor-country-help').textContent = text.countryHelp;
  renderTypeScore();
  if (item.detect_bic || item.detect_country || item.minimum_score != null) $('editor-bic').closest('details').open = true;

  const root = $('field-rows');
  root.replaceChildren(tableHead('cc-fieldtable-head', ['Screen', entry.family === 'MX' ? 'Element' : 'Tag', 'Field']));
  for (const field of entry.fields) {
    const label = document.createElement('label');
    const input = document.createElement('input');
    input.type = 'checkbox';
    input.className = 'form-check-input';
    input.checked = isFieldOn(item, field);
    input.addEventListener('change', () => toggleField(field, input.checked));
    const name = document.createElement('strong');
    name.textContent = field.label;
    const tag = document.createElement('small');
    tag.textContent = entry.family === 'MX' ? `<${field.tag}>` : `:${field.tag}:`;
    label.title = entry.family === 'MX' ? `${field.label} · …/${field.path}` : field.label;
    label.append(input, name, tag);
    root.append(label);
  }
  const count = entry.fields.filter(field => isFieldOn(item, field)).length;
  $('pick-count').textContent = `${count} of ${entry.fields.length} selected`;
}

function renderTypeScore() {
  const type = rules.selected[rules.family];
  if (!type) return;
  const override = rules.settings[type]?.minimum_score ?? null;
  $('editor-score-custom').checked = override !== null;
  $('editor-score').disabled = override === null;
  $('editor-score').value = override ?? rules.minimumScore;
  $('editor-score-help').textContent = override === null ? `Uses the global score (${rules.minimumScore}%).` : `Overrides the global ${rules.minimumScore}%.`;
}

function allKeys(type) {
  return rules.byType[type].fields.flatMap(field => field.parts.map(part => `${field.tag}:${part}`));
}
function nameFields(type) { return rules.byType[type].fields.filter(field => field.parts.includes('name')); }

function setFields(keys) {
  const type = rules.selected[rules.family];
  const item = typeSetting(type);
  const wanted = new Set(keys);
  item.fields = allKeys(type).filter(key => wanted.has(key));
  if (item.fields.length) item.enabled = true;
  if (!item.fields.length && !item.detect_bic && !item.detect_country) item.enabled = false;
  afterRulesChange(true);
}

function toggleField(field, checked) {
  const prefix = `${field.tag}:`;
  const keys = new Set(typeSetting(rules.selected[rules.family]).fields.filter(key => !key.startsWith(prefix)));
  if (checked) fieldKeys(field).forEach(key => keys.add(key));
  setFields(keys);
}

// Default MX messages (pacs.003, pacs.008, pacs.009, pacs.010, pain.001, pain.008): turn on the ones
// that are off, with their recommended fields. Types already screened keep their own choice.
function applyMxDefaults() {
  const defaults = rules.catalog.message_types.filter(entry => entry.default_version);
  const turnedOn = [];
  for (const entry of defaults) {
    if (isOn(entry.type)) continue;
    const item = typeSetting(entry.type);
    if (!item.fields.length) item.fields = nameFields(entry.type).flatMap(fieldKeys);
    item.enabled = true;
    turnedOn.push(entry.type);
  }
  afterRulesChange(true);
  $('rules-msg').textContent = turnedOn.length
    ? `Turned on ${turnedOn.join(', ')} with the recommended fields. Save to keep it.`
    : 'All default MX messages are already screened.';
}

function afterRulesChange(rerenderEditor = false) {
  renderTypeList();
  renderScreenedStrip();
  if (rerenderEditor) renderEditor();
  updateRulesSummary();
  refreshDirty();
}

$('editor-enabled').addEventListener('change', event => {
  const type = rules.selected[rules.family];
  const item = typeSetting(type);
  if (event.target.checked && !item.fields.length && !item.detect_bic) {
    const names = nameFields(type);
    item.enabled = true;
    return setFields((names.length ? names : rules.byType[type].fields).flatMap(fieldKeys));
  }
  item.enabled = event.target.checked;
  afterRulesChange(true);
});
$('editor-turn-on').addEventListener('click', () => {
  $('editor-enabled').checked = true;
  $('editor-enabled').dispatchEvent(new Event('change', { bubbles: true }));
});

for (const [id, key] of [['editor-bic', 'detect_bic'], ['editor-country', 'detect_country']]) {
  $(id).addEventListener('change', event => {
    const item = typeSetting(rules.selected[rules.family]);
    item[key] = event.target.checked;
    if (event.target.checked) item.enabled = true;
    else if (!item.fields.length && !item.detect_bic && !item.detect_country) item.enabled = false;
    afterRulesChange(true);
  });
}

$('editor-score-custom').addEventListener('change', event => {
  typeSetting(rules.selected[rules.family]).minimum_score = event.target.checked ? rules.minimumScore : null;
  renderTypeScore();
  afterRulesChange();
});
$('editor-score').addEventListener('change', event => {
  const score = clampScore(event.target.value);
  if (score !== null) typeSetting(rules.selected[rules.family]).minimum_score = score;
  renderTypeScore();
  afterRulesChange();
});

$('pick-names').addEventListener('click', () => {
  const type = rules.selected[rules.family];
  const keys = new Set(typeSetting(type).fields);
  nameFields(type).forEach(field => { if (!isFieldOn(typeSetting(type), field)) fieldKeys(field).forEach(key => keys.add(key)); });
  setFields(keys);
});
$('pick-all').addEventListener('click', () => {
  const type = rules.selected[rules.family];
  const item = typeSetting(type);
  const keys = new Set(item.fields);
  rules.byType[type].fields.forEach(field => { if (!isFieldOn(item, field)) fieldKeys(field).forEach(key => keys.add(key)); });
  setFields(keys);
});
$('pick-none').addEventListener('click', () => setFields([]));
$('mx-defaults').addEventListener('click', applyMxDefaults);

// Remove all MX settings: every MX type off, no fields, no own score; asks first, then saves.
$('mx-clear').addEventListener('click', () => {
  const on = Object.keys(rules.settings).filter(type => familyOf(type) === 'MX' && isOn(type));
  $('mx-clear-text').textContent = on.length
    ? `This turns off ${on.length} MX message type${on.length === 1 ? '' : 's'} (${on.join(', ')}) and clears their fields. MT settings are not changed. MX messages will no longer be screened.`
    : 'No MX message type is screened. Their saved fields and options are cleared. MT settings are not changed.';
  $('mx-clear-error').classList.add('d-none');
  $('mx-clear-dialog').showModal();
  $('mx-clear-cancel').focus();
});
$('mx-clear-cancel').addEventListener('click', () => $('mx-clear-dialog').close());
$('mx-clear-confirm').addEventListener('click', async event => {
  const before = structuredClone(rules.settings);
  for (const type of Object.keys(rules.settings)) {
    if (familyOf(type) === 'MX') rules.settings[type] = { enabled: false, fields: [], detect_bic: false, detect_country: false, minimum_score: null };
  }
  if (familyOf(rules.selected[rules.family] || '') === 'MX') rules.selected.MX = null;
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await saveRules();
    $('mx-clear-dialog').close();
    afterRulesChange(true);
    setMsg('rules', 'All MX settings were removed and saved.', 'ok');
  } catch (error) {
    rules.settings = before;                       // nothing saved: put the settings back
    afterRulesChange(true);
    $('mx-clear-error').textContent = error.message;
    $('mx-clear-error').classList.remove('d-none');
  } finally {
    button.disabled = false;
  }
});
function clampScore(value) {
  const number = Math.round(Number(value));
  return Number.isFinite(number) ? Math.min(100, Math.max(0, number)) : null;
}

function setGlobalScore(value) {
  const score = clampScore(value);
  if (score === null) return;
  rules.minimumScore = score;
  showScore(score);
  renderTypeScore();
  updateRulesSummary();
  refreshDirty();
}
/** Slider fill, number and a plain-language reading of the score. */
function showScore(score) {
  $('score-range').value = score;
  $('score-input').value = score;
  $('score-range').style.setProperty('--fill', `${score}%`);
  $('score-tab-value').textContent = `${score}%`;
  const [label, help] = score >= 90 ? ['Strict', 'only very close names alert']
    : score >= 80 ? ['Balanced', 'close names alert; fewer false alerts']
      : score >= 70 ? ['Broad', 'more alerts, more false positives'] : ['Very broad', 'many alerts to review'];
  const band = $('score-band');
  band.textContent = `${label} · ${help}`;
  band.dataset.band = label.toLowerCase().replace(' ', '-');
}
document.querySelectorAll('.cc-score-step').forEach(button => button.addEventListener('click',
  () => setGlobalScore(rules.minimumScore + Number(button.dataset.step))));
$('score-range').addEventListener('input', event => setGlobalScore(event.target.value));
$('score-input').addEventListener('change', event => setGlobalScore(event.target.value));

function switchFamily(family) {
  rules.family = family;
  document.querySelectorAll('[data-family]').forEach(button => button.setAttribute('aria-selected', String(button.dataset.family === family)));
  // First visit of a family: open the category of the selected message.
  if (rules.category[family] == null) setCategory(categoryOf(rules.selected[family]) ?? 'all', false);
  $('type-search').placeholder = family === 'MX' ? 'Search, e.g. pacs.008 or credit transfer' : 'Search, e.g. 103 or customer transfer';
  $('mx-defaults').hidden = family !== 'MX';
  $('mx-clear').hidden = family !== 'MX';
  renderTypeList();
  renderEditor();
}
document.querySelectorAll('[data-family]').forEach(button => button.addEventListener('click', () => switchFamily(button.dataset.family)));
$('type-search').addEventListener('input', renderTypeList);
$('type-search').addEventListener('keydown', event => {
  if (event.key === 'Escape' && event.target.value) { event.target.value = ''; renderTypeList(); }
  if (event.key === 'ArrowDown') { event.preventDefault(); $('type-list').querySelector('.cc-type')?.focus(); }
});
$('type-search-clear').addEventListener('click', () => {
  $('type-search').value = '';
  renderTypeList();
  $('type-search').focus();
});
$('type-category').addEventListener('change', event => {
  setCategory(event.target.value);
  $('type-search').value = '';
  renderTypeList();
  $('type-list').scrollTop = 0;
});
// Arrow keys move through the list; the editor follows.
$('type-list').addEventListener('keydown', event => {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
  const buttons = [...$('type-list').querySelectorAll('.cc-type')];
  if (!buttons.length) return;
  event.preventDefault();
  const index = buttons.indexOf(document.activeElement);
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
    : Math.min(buttons.length - 1, Math.max(0, index + (event.key === 'ArrowDown' ? 1 : -1)));
  selectType(buttons[next].dataset.type, true);
});

async function loadRules() {
  const [catalog, config] = await Promise.all([api('/api/mt-catalog'), api('/api/mt-config')]);
  rules.catalog = catalog;
  rules.byType = Object.fromEntries(catalog.message_types.map(entry => [entry.type, entry]));
  rules.settings = structuredClone(config.types || {});
  for (const item of Object.values(rules.settings)) item.minimum_score = item.minimum_score ?? null;
  rules.minimumScore = config.minimum_score ?? 85;
  try { Object.assign(rules.category, JSON.parse(localStorage.getItem(CATEGORY_STORE) || '{}')); } catch (_) { /* default */ }
  showScore(rules.minimumScore);
  showStorage(config.storage);
  switchFamily('MT');
  renderScreenedStrip();
  updateRulesSummary();
  markSaved('rules');
}

async function saveRules() {
  setMsg('rules', 'Saving…', 'busy');
  try {
    const types = cleanRules();
    const on = Object.keys(types).filter(type => types[type].enabled && (types[type].fields.length || types[type].detect_bic || types[type].detect_country));
    if (!on.length) throw new Error('Turn on at least one message type before saving.');
    const saved = await send('/api/mt-config', 'POST', { minimum_score: rules.minimumScore, types });
    rules.settings = structuredClone(saved.types || {});
    for (const item of Object.values(rules.settings)) item.minimum_score = item.minimum_score ?? null;
    rules.minimumScore = saved.minimum_score ?? rules.minimumScore;
    showStorage(saved.storage);
    afterRulesChange(true);
    markSaved('rules');
    setMsg('rules', `Saved: ${saved.message_types.length} message type(s) screened.`, 'ok');
  } catch (error) { setMsg('rules', error.message, 'err'); throw error; }
}

// Storage / connection status is shown only on System Configuration and the System monitor.
function showStorage() {}

// The rules section always uses the Table · data grid design (css/rules-designs.css).
$('panel-rules').dataset.design = 'table';

registerSection('rules', 'SWIFT Message Configuration', rulesSnapshot, saveRules);
$('rules-save').addEventListener('click', event => withBusy(event.currentTarget, () => saveRules().catch(() => {})));

// =============================================================================
// 05 · Duplicate checks
// =============================================================================
const DUP_TOGGLES = [
  ['field_match_enabled', 'All selected fields match', 'An earlier payment is a duplicate only when it matches on every field ticked below.'],
  ['pde_pdm_enabled', 'PDE / PDM flags', 'Sender marked the message as a possible duplicate. Flags on its own.'],
];
// Compared together (AND). Order and keys match MATCH_FIELDS in duplicate_service.py.
const DUP_FIELDS = [
  ['sender_bic', 'Sender bank (BIC)', 'First 8 characters: the bank, whatever the branch.'],
  ['receiver_bic', 'Receiver bank (BIC)', 'First 8 characters: the bank, whatever the branch.'],
  ['message_reference', 'Sender reference', 'Field :20: (MT) or MsgId (MX).'],
  ['uetr', 'UETR', 'End-to-end tracking reference.'],
  ['ordering_customer', 'Ordering customer', 'Field :50a: (MT) or Dbtr (MX).'],
  ['beneficiary', 'Beneficiary', 'Field :59a: (MT) or Cdtr (MX).'],
  ['amount', 'Amount', 'Exact amount.'],
  ['currency', 'Currency', 'ISO currency code.'],
  ['value_date', 'Value date', 'Settlement date.'],
];

function renderDupToggles() {
  const root = $('dup-toggles');
  for (const [key, title, help] of DUP_TOGGLES) {
    const label = document.createElement('label');
    label.className = 'cc-option';
    const input = document.createElement('input');
    input.type = 'checkbox';
    input.className = 'form-check-input';
    input.id = `dup-${key}`;
    const text = document.createElement('span');
    const strong = document.createElement('strong');
    strong.textContent = title;
    const small = document.createElement('small');
    small.textContent = help;
    text.append(strong, small);
    label.append(input, text);
    root.append(label);
  }
  const fields = $('dup-fields');
  for (const [key, title, help] of DUP_FIELDS) {
    const label = document.createElement('label');
    label.className = 'cc-option cc-option-sm';
    const input = document.createElement('input');
    input.type = 'checkbox';
    input.className = 'form-check-input';
    input.id = `dup-field-${key}`;
    input.dataset.field = key;
    input.setAttribute('aria-describedby', 'dup-fields-error');
    input.addEventListener('change', updateDupFields);
    const text = document.createElement('span');
    const strong = document.createElement('strong');
    strong.textContent = title;
    const small = document.createElement('small');
    small.textContent = help;
    text.append(strong, small);
    label.append(input, text);
    fields.append(label);
  }
  $('dup-field_match_enabled').addEventListener('change', updateDupFields);
}

function selectedDupFields() {
  return DUP_FIELDS.map(([key]) => key).filter(key => $(`dup-field-${key}`).checked);
}

// The field list only applies while "All selected fields match" is on; it needs at least one field.
function updateDupFields() {
  const on = $('dup-field_match_enabled').checked;
  const chosen = selectedDupFields();
  $('dup-fields-box').classList.toggle('off', !on);
  $('dup-fields').querySelectorAll('input').forEach(input => { input.disabled = !on; });
  const names = DUP_FIELDS.filter(([key]) => chosen.includes(key)).map(([, title]) => title.replace(/^(.)/, c => c.toLowerCase()));
  $('dup-fields-summary').textContent = !on ? 'Off: payments are not compared field by field.'
    : names.length ? `A payment is a duplicate when ${names.join(' AND ')} all match an earlier payment.`
    : '';
  const invalid = on && !chosen.length;
  $('dup-fields-error').classList.toggle('d-block', invalid);
  $('dup-fields').setAttribute('aria-invalid', String(invalid));
}

function dupPayload() {
  const payload = Object.fromEntries(DUP_TOGGLES.map(([key]) => [key, $(`dup-${key}`).checked]));
  payload.match_fields = selectedDupFields();
  payload.lookback_window_days = Math.min(365, Math.max(1, Number($('dup-window').value) || 30));
  payload.policy_action = $('dup-policy').value;
  return payload;
}

async function loadDuplicates() {
  const config = await api('/api/duplicate-rules');
  for (const [key] of DUP_TOGGLES) $(`dup-${key}`).checked = config[key] !== false;
  const chosen = config.match_fields || [];
  for (const [key] of DUP_FIELDS) $(`dup-field-${key}`).checked = chosen.includes(key);
  updateDupFields();
  $('dup-window').value = config.lookback_window_days || 30;
  $('dup-policy').value = config.policy_action || 'FLAG_AND_WARN';
  markSaved('duplicates');
  updateDupTile();
}

const DUP_POLICY_LABELS = { FLAG_AND_WARN: 'Flag and warn', HOLD: 'Hold for review', LOG_ONLY: 'Log only' };
function updateDupTile() {
  const payload = dupPayload();
  const on = DUP_TOGGLES.filter(([key]) => payload[key]).length;
  const fields = payload.field_match_enabled ? ` · match on ${payload.match_fields.length} field${payload.match_fields.length === 1 ? '' : 's'}` : '';
  setTile('duplicates', on ? 'ok' : 'warn', `${on} of ${DUP_TOGGLES.length} checks on${fields}`,
    `${DUP_POLICY_LABELS[payload.policy_action] || payload.policy_action} · ${payload.lookback_window_days}-day window`);
}

async function saveDuplicates() {
  setMsg('duplicates', 'Saving…', 'busy');
  try {
    const payload = dupPayload();
    if (payload.field_match_enabled && !payload.match_fields.length) {
      updateDupFields();
      $('dup-fields').querySelector('input')?.focus();
      throw new Error('Tick at least one field to match on.');
    }
    await send('/api/duplicate-rules', 'POST', payload);
    markSaved('duplicates');
    updateDupTile();
    setMsg('duplicates', 'Saved.', 'ok');
  } catch (error) { setMsg('duplicates', error.message, 'err'); throw error; }
}

renderDupToggles();
registerSection('duplicates', 'Duplicate Detection', () => JSON.stringify(dupPayload()), saveDuplicates);
$('dup-save').addEventListener('click', event => withBusy(event.currentTarget, () => saveDuplicates().catch(() => {})));

// =============================================================================
// Summary strip, tabs and initial load
// =============================================================================
async function loadSwiftSummary() {
  try {
    const data = await api('/api/system/overview');
    const warnings = (data.warnings || []);
    const box = $('swift-warnings');
    box.replaceChildren();
    for (const text of warnings) {
      const warning = document.createElement('div');
      warning.className = 'cc-warning';
      warning.textContent = text;
      const link = document.createElement('a');
      link.className = 'btn btn-sm btn-outline-secondary';
      link.href = '/system-configuration#sftp';
      link.textContent = 'Fix in System Configuration';
      warning.append(link);
      box.append(warning);
    }
  } catch (_) { /* summary is informative only */ }
}

const OPEN_MX = location.hash === '#rules-mx';
initTabs({
  store: 'swift_swiftcfg_tab',
  aliases: { 'rules-mx': 'rules', 'message-rules': 'rules', detection: 'country' },
  onHash: hash => { if (hash === '#rules-mx' && rules.catalog) switchFamily('MX'); },
});

(async function init() {
  const loaders = [['rules', loadRules], ['duplicates', loadDuplicates]];
  await Promise.all(loaders.map(([name, load]) => load().catch(error => setMsg(name, `Could not load: ${error.message}`, 'err'))));
  refreshDirty();
  if (OPEN_MX) switchFamily('MX');
  loadSwiftSummary();
})();

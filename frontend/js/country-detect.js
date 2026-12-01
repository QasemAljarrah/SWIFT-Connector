'use strict';
// =============================================================================
// SWIFT Configuration · Local Country Detection
// Settings, a live "try it" tester, extra country names and recent detections.
// Uses the shared helpers in cc-core.js.
// =============================================================================

const country = { config: null, overview: null, storage: 'file', excluded: [] };

const COUNTRY_SOURCES = {
  structured_codes: ['Country codes', ':50F: 3/IR, :77B: /BENEFRES/, MX <Ctry>'],
  iban: ['IBAN', 'Country prefix of an IBAN, checked with its check digits'],
  currency: ['Currency', 'IRR, SYP, KPW … in :32A: or Ccy'],
  country_names: ['Country names', 'Official names, aliases and nationalities'],
  cities: ['Cities', 'Cities unique to one country in the BIC directory'],
  fuzzy: ['Disguised spelling', '"I R A N", "1RAN", "AFGANISTAN"'],
};
const COUNTRY_ACTIONS = {
  HOLD: 'Hold for review',
  FLAG: 'Flag and continue',
  LOG: 'Log only',
};
const SOURCE_LABELS = {
  BIC: 'Bank BIC', STRUCTURED: 'Country code', IBAN: 'IBAN', CURRENCY: 'Currency',
  NAME: 'Country name', CITY: 'City', FUZZY: 'Disguised name',
};
const LEVEL_DEFAULT = { CRITICAL: 'HOLD', HIGH: 'FLAG', MEDIUM: 'FLAG', LOW: 'LOG' };

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// ── Settings form ───────────────────────────────────────────────────────────
function renderSourcePills() {
  const root = $('country-sources');
  root.replaceChildren();
  for (const [key, [label, help]] of Object.entries(COUNTRY_SOURCES)) {
    const pill = el('label', 'cc-source-pill');
    pill.title = help;
    const input = el('input');
    input.type = 'checkbox';
    input.dataset.source = key;
    pill.append(input, el('span', '', label));
    root.append(pill);
  }
}

function renderActions() {
  const root = $('country-actions');
  root.replaceChildren();
  const categories = country.overview?.categories || [];
  if (!categories.length) {
    root.append(el('p', 'small muted mb-0', 'No risk countries found. Add them on the High Risk Countries page.'));
    return;
  }
  for (const item of categories) {
    const row = el('div', 'cc-action-row');
    const text = el('div', 'cc-action-text');
    text.append(el('strong', '', item.category),
      el('small', 'muted', `${item.count} ${item.count === 1 ? 'country' : 'countries'}${item.levels.length ? ` · ${item.levels.join(', ').toLowerCase()}` : ''}`));
    const select = el('select', 'form-select form-select-sm');
    select.dataset.category = item.category;
    select.setAttribute('aria-label', `Action for ${item.category}`);
    for (const [value, label] of Object.entries(COUNTRY_ACTIONS)) select.append(new Option(label, value));
    const fallback = LEVEL_DEFAULT[item.levels.includes('CRITICAL') ? 'CRITICAL' : item.levels[0]] || 'FLAG';
    select.value = country.config?.actions?.[item.category] || fallback;
    select.addEventListener('change', updateActionTone);
    row.append(text, select);
    root.append(row);
  }
  updateActionTone();
}

function updateActionTone() {
  document.querySelectorAll('#country-actions select').forEach(select => { select.dataset.action = select.value; });
}

function writeCountryForm(config) {
  $('country-enabled').checked = config.enabled;
  $('country-bic').checked = config.detect_bic_country;
  $('country-all').checked = config.detect_message_countries;
  document.querySelectorAll('#country-sources [data-source]').forEach(input => { input.checked = config.sources[input.dataset.source] !== false; });
  $('country-threshold').value = config.min_confidence;
  country.excluded = [...(config.ignore_countries || [])];
  renderExcluded();
  renderActions();
  updateCountryView();
}

function readCountryForm() {
  const actions = {};
  document.querySelectorAll('#country-actions select').forEach(select => { actions[select.dataset.category] = select.value; });
  const sources = {};
  document.querySelectorAll('#country-sources [data-source]').forEach(input => { sources[input.dataset.source] = input.checked; });
  return {
    enabled: $('country-enabled').checked,
    detect_bic_country: $('country-bic').checked,
    detect_message_countries: $('country-all').checked,
    sources,
    min_confidence: Number($('country-threshold').value),
    actions,
    ignore_countries: [...country.excluded].sort(),
  };
}

const THRESHOLD_HELP = [
  [60, 'Very sensitive: a single city or currency is enough to raise a hit.'],
  [75, 'Balanced: a BIC, IBAN, country code or country name raises a hit; a city alone needs a second clue.'],
  [90, 'Strict: only strong proof (BIC, IBAN, structured code) or several clues together.'],
  [101, 'Very strict: only near-certain findings raise a hit.'],
];

function updateCountryView() {
  const on = $('country-enabled').checked;
  $('country-modes').classList.toggle('is-off', !on);
  document.querySelectorAll('#country-modes input, #country-actions select, #country-threshold, #exclude-country, #exclude-add, #exclude-list button')
    .forEach(input => { input.disabled = !on; });
  const all = $('country-all').checked;
  document.querySelectorAll('#country-sources input').forEach(input => { input.disabled = !on || !all; });
  const value = Number($('country-threshold').value);
  $('country-threshold-value').textContent = `${value}%`;
  $('country-threshold-help').textContent = THRESHOLD_HELP.find(([limit]) => value < limit)[1];
  const tone = !on ? 'off' : $('country-bic').checked || all ? 'ok' : 'warn';
  setTile('country', tone, on ? 'On' : 'Off', '');
}

['country-enabled', 'country-bic', 'country-all', 'country-threshold'].forEach(id => $(id).addEventListener('input', updateCountryView));
$('country-sources').addEventListener('change', updateCountryView);

function renderCountryStats() {
  const ov = country.overview;
  const set = (key, value) => { const node = document.querySelector(`[data-cstat="${key}"]`); if (node) node.textContent = value; };
  if (!ov) return;
  set('risk', ov.risk_countries);
  set('risk-detail', ov.categories.map(item => `${item.count} ${item.category}`).join(' · ') || 'Risk list is empty');
  set('aliases', ov.aliases.toLocaleString());
  set('aliases-detail', `${ov.custom_aliases} added by you`);
  set('cities', ov.cities.toLocaleString());
}

async function loadCountry() {
  const data = await api('/api/country-detection');
  country.config = data.config;
  country.overview = data.overview;
  country.storage = data.storage;
  if (data.error) setChip('country-chip', 'Reference data unavailable', 'bad');
  else setChip('country-chip', data.storage === 'database' ? 'Stored in PostgreSQL' : 'Local file (database unavailable)', data.storage === 'database' ? 'ok' : 'warn');
  if (data.error) setMsg('country', data.error, 'err');
  renderCountryStats();
  writeCountryForm(country.config);
  fillAliasCountries();
  markSaved('country');
}

async function saveCountry() {
  setMsg('country', 'Saving…', 'busy');
  try {
    const result = await send('/api/country-detection', 'POST', readCountryForm());
    country.config = result.config;
    country.storage = result.storage;
    setChip('country-chip', result.storage === 'database' ? 'Stored in PostgreSQL' : 'Saved to local file', result.storage === 'database' ? 'ok' : 'warn');
    markSaved('country');
    setMsg('country', 'Saved. New messages use these settings straight away.', 'ok');
  } catch (error) { setMsg('country', error.message, 'err'); throw error; }
}

registerSection('country', 'Local Country Detection', () => JSON.stringify(readCountryForm()), saveCountry);
$('country-save').addEventListener('click', event => withBusy(event.currentTarget, () => saveCountry().catch(() => {})));

// ── Try it ──────────────────────────────────────────────────────────────────
const COUNTRY_SAMPLE = `{1:F01JOBKJOAXAXXX0000000000}{2:I103MELIIRTHXXXXN}{4:
:20:SAMPLE-LCD-01
:23B:CRED
:32A:250115IRR250000000,
:50K:/JO71JOBK0010000000000131000302
OMAR KHALED
AMMAN JORDAN
:57A:BMJIIRTHXXX
:59:/IR820540102680020817909002
PARS TRADING CO
NO 12 VALI ASR AVE TEHRAN IR
:70:INVOICE 4471 GOODS VIA N0RTH KOREA
:77B:/BENEFRES/IR//
:71A:OUR
-}`;

function confidenceBar(value) {
  const bar = el('span', 'cc-conf');
  const fill = el('span');
  fill.style.width = `${value}%`;
  bar.append(fill);
  return bar;
}

function renderTestResult(report) {
  const root = $('country-test-result');
  root.replaceChildren();
  if (!report.enabled) {
    root.append(el('p', 'small muted mb-0', 'Local country detection is switched off.'));
    return;
  }
  const summary = el('div', `cc-result-head ${report.action ? `is-${report.action.toLowerCase()}` : 'is-clear'}`);
  summary.append(
    el('strong', '', report.action ? `${COUNTRY_ACTIONS[report.action]}: ${report.headline}` : 'No risk country found'),
    el('small', 'muted', `${report.countries.length} countr${report.countries.length === 1 ? 'y' : 'ies'} seen · ${report.signal_count ?? 0} clues · ${report.elapsed_ms} ms`));
  root.append(summary);
  for (const item of report.countries) {
    const card = el('details', `cc-cty${item.is_hit ? ' hit' : ''}`);
    card.open = item.is_hit;
    const head = el('summary');
    const code = el('span', 'cc-cty-code', item.iso2);
    const name = el('span', 'cc-cty-name');
    name.append(el('strong', '', item.country),
      el('small', 'muted', item.on_list ? `${item.risk_category}${item.ignored ? ' · ignored' : ''}` : 'Not on the risk list'));
    const conf = el('span', 'cc-cty-conf');
    conf.append(confidenceBar(item.confidence), el('b', '', `${item.confidence}%`));
    const action = el('span', `cc-action-pill ${item.action ? item.action.toLowerCase() : 'none'}`,
      item.action ? COUNTRY_ACTIONS[item.action] : item.on_list ? 'Below threshold' : 'Info');
    head.append(code, name, conf, action);
    const list = el('ul', 'cc-cty-signals');
    for (const signal of item.signals) {
      const li = el('li');
      li.append(el('span', 'cc-src', SOURCE_LABELS[signal.source] || signal.source),
        el('code', '', signal.field), el('span', '', signal.detail), el('em', '', `${signal.confidence}%`));
      list.append(li);
    }
    card.append(head, list);
    root.append(card);
  }
}

$('country-sample').addEventListener('click', () => { $('country-test-input').value = COUNTRY_SAMPLE; });
$('country-test').addEventListener('click', event => withBusy(event.currentTarget, async () => {
  setMsg('country-test', 'Detecting…', 'busy');
  try {
    const report = await send('/api/country-detection/test', 'POST', { raw_message: $('country-test-input').value, config: readCountryForm() });
    renderTestResult(report);
    setMsg('country-test', '', '');
  } catch (error) { setMsg('country-test', error.message, 'err'); }
}));

// ── Excluded countries ──────────────────────────────────────────────────────
// Directory names are stored in capitals ("JORDAN"); show them as "Jordan".
const niceName = name => (name && name === name.toUpperCase() ? name.toLowerCase().replace(/(^|[\s(\-'])(\p{L})/gu, (m, a, b) => a + b.toUpperCase()).replace(/\b(And|Of|The)\b/g, w => w.toLowerCase()) : name);

function countryInfo(iso2) {
  const found = (country.overview?.all_countries || []).find(item => item.iso2 === iso2)
    || (country.overview?.countries || []).find(item => item.iso2 === iso2)
    || { iso2, name: iso2, on_list: false };
  return { ...found, name: niceName(found.name) };
}

function fillExcludeCountries() {
  const select = $('exclude-country');
  const all = country.overview?.all_countries || (country.overview?.countries || []).map(item => ({ ...item, on_list: true }));
  const free = all.filter(item => !country.excluded.includes(item.iso2));
  select.replaceChildren(new Option('Choose a country…', ''));
  const group = (label, items) => {
    if (!items.length) return;
    const optgroup = document.createElement('optgroup');
    optgroup.label = label;
    for (const item of items) optgroup.append(new Option(`${niceName(item.name)} (${item.iso2})`, item.iso2));
    select.append(optgroup);
  };
  group('On the risk list', free.filter(item => item.on_list));
  group('Other countries', free.filter(item => !item.on_list));
}

function renderExcluded() {
  const list = $('exclude-list');
  list.replaceChildren();
  $('exclude-count').textContent = country.excluded.length;
  if (!country.excluded.length) {
    list.append(el('li', 'cc-exclude-empty muted small', 'No excluded countries. Every country on the risk list can raise a hit.'));
  }
  const on = $('country-enabled').checked;
  for (const iso2 of [...country.excluded].sort((a, b) => countryInfo(a).name.localeCompare(countryInfo(b).name))) {
    const info = countryInfo(iso2);
    const li = el('li');
    const text = el('div', 'cc-exclude-text');
    text.append(el('strong', '', info.name),
      el('small', 'muted', info.on_list ? `On the risk list · ${info.category || 'risk country'} · will not be flagged` : 'Not on the risk list · no effect today'));
    const remove = el('button', 'btn btn-sm btn-link text-danger', 'Remove');
    remove.type = 'button';
    remove.disabled = !on;
    remove.setAttribute('aria-label', `Remove ${info.name} from excluded countries`);
    remove.addEventListener('click', () => {
      country.excluded = country.excluded.filter(code => code !== iso2);
      renderExcluded();
      setMsg('country', `${info.name} removed from excluded countries. Save to apply.`, '');
    });
    li.append(el('span', 'cc-cty-code', iso2), text, remove);
    list.append(li);
  }
  fillExcludeCountries();
  $('exclude-country').disabled = !on;
  $('exclude-add').disabled = !on;
  refreshDirty();
}

$('exclude-add').addEventListener('click', () => {
  const iso2 = $('exclude-country').value;
  if (!iso2) { setMsg('country', 'Choose the country to exclude first.', 'err'); $('exclude-country').focus(); return; }
  if (!country.excluded.includes(iso2)) country.excluded.push(iso2);
  renderExcluded();
  setMsg('country', `${countryInfo(iso2).name} added to excluded countries. Save to apply.`, 'ok');
});
$('exclude-country').addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); $('exclude-add').click(); } });
// ── Extra names (aliases) ───────────────────────────────────────────────────
const ALIAS_TYPE_LABELS = { NAME: 'Country name', CITY: 'City', DEMONYM: 'Nationality', CODE: 'Code' };

function fillAliasCountries() {
  const select = $('alias-country');
  select.replaceChildren(new Option('Country…', ''));
  for (const item of country.overview?.countries || []) select.append(new Option(`${item.name} (${item.iso2})`, item.iso2));
}

async function loadAliases() {
  const list = $('alias-list');
  try {
    const data = await api('/api/country-detection/aliases');
    list.replaceChildren();
    if (!data.items.length) list.append(el('li', 'muted small', 'No extra names yet.'));
    for (const item of data.items) {
      const li = el('li');
      li.append(el('span', 'cc-cty-code', item.iso2), el('strong', '', item.alias), el('small', 'muted', ALIAS_TYPE_LABELS[item.alias_type] || item.alias_type));
      const remove = el('button', 'btn btn-sm btn-link text-danger ms-auto', 'Remove');
      remove.type = 'button';
      remove.addEventListener('click', () => withBusy(remove, async () => {
        try {
          await send(`/api/country-detection/aliases/${item.alias_id}`, 'DELETE');
          await Promise.all([loadAliases(), refreshOverview()]);
        } catch (error) { setMsg('alias', error.message, 'err'); }
      }));
      li.append(remove);
      list.append(li);
    }
  } catch (error) {
    list.replaceChildren(el('li', 'muted small', `Could not load extra names: ${error.message}`));
  }
}

async function refreshOverview() {
  try {
    const data = await api('/api/country-detection');
    country.overview = data.overview;
    renderCountryStats();
    renderExcluded();
  } catch (_) { /* stats are informative only */ }
}

$('alias-form').addEventListener('submit', event => {
  event.preventDefault();
  const button = event.currentTarget.querySelector('button[type="submit"]');
  withBusy(button, async () => {
    setMsg('alias', 'Saving…', 'busy');
    try {
      await send('/api/country-detection/aliases', 'POST', { iso2: $('alias-country').value, alias: $('alias-text').value, alias_type: $('alias-type').value });
      $('alias-text').value = '';
      setMsg('alias', 'Added. It is used from the next message on.', 'ok');
      await Promise.all([loadAliases(), refreshOverview()]);
    } catch (error) { setMsg('alias', error.message, 'err'); }
  });
});

// ── Recent detections ───────────────────────────────────────────────────────
async function loadRecent() {
  const body = $('country-recent');
  try {
    const data = await api('/api/country-detection/recent?limit=15');
    const stats = data.stats || {};
    const set = (key, value) => { const node = document.querySelector(`[data-cstat="${key}"]`); if (node) node.textContent = value; };
    set('detections', (stats.total ?? 0).toLocaleString());
    set('detections-detail', `${stats.held ?? 0} held · ${stats.messages ?? 0} messages · ${stats.countries ?? 0} countries`);
    body.replaceChildren();
    if (!data.items.length) {
      const row = el('tr');
      const cell = el('td', 'muted', 'No detections yet. They appear here as the gateway screens messages.');
      cell.colSpan = 6;
      row.append(cell);
      body.append(row);
      return;
    }
    for (const item of data.items) {
      const row = el('tr');
      const when = new Date(item.created_at);
      const message = el('td');
      message.append(el('strong', '', item.message_reference || `#${item.message_id ?? '–'}`), el('small', 'muted d-block', item.message_type || ''));
      const countryCell = el('td');
      countryCell.append(el('span', 'cc-cty-code', item.iso_alpha2), document.createTextNode(` ${item.country_name || ''}`),
        el('small', 'muted d-block', item.risk_category || ''));
      const conf = el('td');
      conf.append(confidenceBar(item.confidence), el('b', 'ms-2', `${item.confidence}%`));
      const sources = el('td', 'small', String(item.sources || '').split(',').filter(Boolean).map(code => SOURCE_LABELS[code] || code).join(', '));
      const action = el('td');
      action.append(el('span', `cc-action-pill ${String(item.action).toLowerCase()}`, COUNTRY_ACTIONS[item.action] || item.action));
      row.append(el('td', 'small', Number.isNaN(when.getTime()) ? '' : when.toLocaleString()), message, countryCell, conf, sources, action);
      body.append(row);
    }
  } catch (error) {
    body.replaceChildren();
    const row = el('tr');
    const cell = el('td', 'muted', `Could not load detections: ${error.message}`);
    cell.colSpan = 6;
    row.append(cell);
    body.append(row);
  }
}
$('country-recent-refresh').addEventListener('click', event => withBusy(event.currentTarget, loadRecent));

// ── Start ───────────────────────────────────────────────────────────────────
renderSourcePills();
(async function initCountry() {
  try { await loadCountry(); } catch (error) {
    setChip('country-chip', 'Unavailable', 'bad');
    setMsg('country', `Could not load: ${error.message}`, 'err');
  }
  loadAliases();
  loadRecent();
})();

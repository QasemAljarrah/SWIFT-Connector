(function () {
  const nameKeys = /^(name|customername|entityname|listname|watchlistname|matchedname|fullname)$/i;
  const scoreKeys = /(score|similarity|confidence|matchrate)/i;
  const idKeys = /(case.?id|customer.?id|record.?id|reference|list.?id)$/i;
  // Placeholder values some screening lists use for "not provided".
  const EMPTY_VALUES = new Set(['', 'none', 'null', 'nan', 'n/a', '99999']);
  const isEmpty = value => value == null || EMPTY_VALUES.has(String(value).trim().toLowerCase());
  // Plain-language names for common watch-list fields.
  const FRIENDLY = {
    sdnentry_id: 'List entry ID', firstname: 'First name', lastname: 'Last name / entity name', title: 'Title',
    akatype: 'Alias type', program: 'Sanctions programme', list: 'Watch list', list_name: 'Watch list',
    watchlist: 'Watch list', score: 'Match score', pep_status: 'PEP status', type: 'Name type', sdntype: 'Entity type',
    full_name_native: 'Name (native script)', pep_organization: 'PEP organisation', entry_name: 'Entry name',
    name: 'Name', matched_name: 'Matched name', country: 'Country', nationality: 'Nationality', dob: 'Date of birth'
  };
  // Internal matching/linking fields that mean nothing to a compliance reviewer.
  const INTERNAL = new Set(['jarowinkler', 'normalizedlevenshtein', 'sdnentry_id_child', 'linked_to_sdnentry_id',
    'details_link', 'status', 'list_id', 'id', 'cus_num']);
  function pickValue(record, pattern) {
    const entry = Object.entries(record).find(([key, value]) => pattern.test(key) && !isEmpty(value) && typeof value !== 'object');
    return entry ? String(entry[1]).trim() : null;
  }

  function decode(value) {
    if (typeof value !== 'string') return value;
    const trimmed = value.trim();
    if (trimmed.startsWith('<') && typeof DOMParser !== 'undefined') {
      const document = new DOMParser().parseFromString(trimmed, 'application/xml');
      if (!document.querySelector('parsererror') && document.documentElement) {
        function convert(node) {
          const children = [...node.children];
          if (!children.length) return node.textContent?.trim() || '';
          const result = {};
          for (const child of children) {
            const key = child.localName;
            const childValue = convert(child);
            if (key in result) result[key] = Array.isArray(result[key]) ? [...result[key], childValue] : [result[key], childValue];
            else result[key] = childValue;
          }
          return result;
        }
        return { [document.documentElement.localName]: convert(document.documentElement) };
      }
      return value;
    }
    if (!trimmed || !['{', '[', '"'].includes(trimmed[0])) return value;
    try { return JSON.parse(trimmed); } catch (_) { return value; }
  }

  function findRecords(value, depth = 0) {
    value = decode(value);
    if (depth > 6 || value == null) return null;
    if (Array.isArray(value)) return value;
    if (typeof value !== 'object') return null;
    const priority = /^(detections?|matches|screeningresults?|watchlistresults?|hits|records|results|data)$/i;
    for (const [key, nested] of Object.entries(value)) {
      if (priority.test(key)) {
        const decoded = decode(nested);
        if (Array.isArray(decoded)) return decoded;
        const child = findRecords(decoded, depth + 1);
        if (child) return child;
      }
    }
    for (const nested of Object.values(value)) {
      const child = findRecords(nested, depth + 1);
      if (child) return child;
    }
    return [value];
  }

  function getScore(record) {
    if (!record || typeof record !== 'object') return null;
    const entry = Object.entries(record).find(([key, value]) => scoreKeys.test(key) && Number.isFinite(Number(value)));
    return entry ? Number(entry[1]) : null;
  }

  function getLabel(record, index) {
    if (record && typeof record === 'object') {
      const entry = Object.entries(record).find(([key, value]) => nameKeys.test(key) && !isEmpty(value) && String(value).trim());
      if (entry) return String(entry[1]);
      const combined = [pickValue(record, /^first_?name$/i), pickValue(record, /^(last_?name|surname)$/i)].filter(Boolean).join(' ');
      if (combined) return combined;
      const other = pickValue(record, /^(entry_?name|full_?name_?native)$/i);
      if (other) return other;
      const id = Object.entries(record).find(([key, value]) => idKeys.test(key) && value != null && String(value).trim());
      if (id) return `${id[0]}: ${id[1]}`;
    }
    return `Detection ${index + 1}`;
  }

  function primitiveSummary(record) {
    if (!record || typeof record !== 'object') return String(record ?? '');
    const friendly = [
      pickValue(record, /^(list_?name|list|watch_?list(_?name)?)$/i),
      pickValue(record, /^sdn_?type$/i),
      pickValue(record, /^program(me)?$/i),
    ].filter(Boolean);
    if (friendly.length) return [...new Set(friendly)].join(' · ');
    return Object.entries(record)
      .filter(([key, value]) => !scoreKeys.test(key) && value != null && typeof value !== 'object')
      .slice(0, 2)
      .map(([key, value]) => `${key}: ${value}`)
      .join(' · ');
  }

  // "countryOfBirth" -> "Country of birth"
  function humanize(key) {
    const words = String(key).replace(/[_-]+/g, ' ').replace(/([a-z0-9])([A-Z])/g, '$1 $2').trim().toLowerCase();
    return words ? words[0].toUpperCase() + words.slice(1) : String(key);
  }

  // Plain-language list of a detection record for compliance users (no JSON).
  function readableFields(record) {
    const list = document.createElement('dl');
    list.className = 'readable-fields';
    list.dataset.nontech = '';
    const rows = [];
    const seen = new Set();
    const add = (label, value) => {
      if (isEmpty(value)) return;
      if (Array.isArray(value)) value = value.filter(v => v != null && typeof v !== 'object').join(', ');
      if (typeof value === 'object' || value === '') return;
      const signature = `${label}|${value}`;
      if (seen.has(signature)) return;
      seen.add(signature);
      rows.push([label, String(value)]);
    };
    const value = decode(record);
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      for (const [key, item] of Object.entries(value)) {
        if (INTERNAL.has(String(key).toLowerCase())) continue;
        const decoded = decode(item);
        if (decoded && typeof decoded === 'object' && !Array.isArray(decoded)) {
          for (const [childKey, child] of Object.entries(decoded)) add(`${humanize(key)} › ${humanize(childKey)}`, child);
        } else {
          add(FRIENDLY[String(key).toLowerCase()] || humanize(key), decoded);
        }
      }
    } else {
      add('Details', value);
    }
    for (const [label, text] of rows.slice(0, 40)) {
      const dt = document.createElement('dt'); dt.textContent = label;
      const dd = document.createElement('dd'); dd.textContent = text;
      list.append(dt, dd);
    }
    if (!rows.length) {
      const dd = document.createElement('dd'); dd.textContent = 'No further details were provided for this match.';
      list.append(dd);
    }
    return list;
  }

  // ── Detection view ──────────────────────────────────────────────────────────
  // One detection = one screened value. Inside it, every alert returned by the
  // screening API is listed one by one. Shared by Screen a customer, Message
  // Screening and Case Result.
  const LIST_NAMES = {
    un: 'UN Consolidated', watchlist_delta: 'Watchlist (delta)', watchlist: 'Watchlist', ofac: 'OFAC SDN', sdn: 'OFAC SDN',
    eu: 'EU Consolidated', uk: 'UK HMT', hmt: 'UK HMT', local: 'Local list', pep: 'PEP list',
  };
  const ENTITY_TYPES = { individual: 'Individual', entity: 'Organisation', vessel: 'Vessel', aircraft: 'Aircraft' };
  const NAME_TYPES = { 'a.k.a.': 'Alias (a.k.a.)', 'f.k.a.': 'Former name (f.k.a.)', 'n.k.a.': 'New name (n.k.a.)' };
  const STATUS = {
    HIT: { label: 'Potential match', tone: 'hit' }, CLEAR: { label: 'Clear', tone: 'clear' },
    ERROR: { label: 'Not completed', tone: 'error' }, PENDING: { label: 'Pending review', tone: 'hit' },
  };

  const listLabel = value => (value ? LIST_NAMES[String(value).toLowerCase()] || humanize(value) : null);
  const entityLabel = value => (value ? ENTITY_TYPES[String(value).toLowerCase()] || humanize(value) : null);
  const nameTypeLabel = value => (value ? NAME_TYPES[String(value).toLowerCase()] || value : null);

  function scoreBand(score) {
    if (score == null) return { key: 'none', label: 'No score' };
    if (score >= 90) return { key: 'critical', label: 'Strong match' };
    if (score >= 80) return { key: 'high', label: 'Likely match' };
    return { key: 'medium', label: 'Possible match' };
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  // A response with no hits still decodes to one object (e.g. just the searched name); that is not an alert.
  function isAlertRecord(record) {
    if (!record || typeof record !== 'object' || Array.isArray(record)) return record != null && !isEmpty(record);
    if (getScore(record) != null) return true;
    return Object.entries(record).some(([key, value]) => !nameKeys.test(key) && typeof value !== 'object' && !isEmpty(value));
  }

  function searchedName(body) {
    const value = decode(body);
    if (!value || typeof value !== 'object') return null;
    const root = value.results || value.result || value;
    return root && typeof root === 'object' && typeof root.name === 'string' && root.name.trim() ? root.name.trim() : null;
  }

  // One alert in a common shape, from an API record (and optional stored-detection values).
  function normalizeAlert(record, stored = {}) {
    const raw = decode(record);
    const obj = raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : {};
    const scoreValue = stored.score ?? getScore(obj);
    const clean = value => (isEmpty(value) ? null : String(value).trim());
    return {
      name: stored.name || (Object.keys(obj).length ? getLabel(obj, 0) : String(raw ?? 'Match')),
      score: scoreValue == null || scoreValue === '' || !Number.isFinite(Number(scoreValue)) ? null : Number(scoreValue),
      list: clean(stored.list) || pickValue(obj, /^(list_?name|list|watch_?list(_?name)?)$/i),
      // The record's own entry ID wins: stored watchlist_id is often the list's ID, not the entry's.
      entry: pickValue(obj, /^(sdn_?entry_?id|entry_?id|list_?entry_?id|uid)$/i) || clean(stored.entry),
      entityType: pickValue(obj, /^(sdn_?type|entity_?type)$/i),
      nameType: pickValue(obj, /^(type|aka_?type|name_?type)$/i) || clean(stored.nameType),
      program: pickValue(obj, /^program(me)?$/i),
      pep: pickValue(obj, /^pep_?status$/i),
      title: pickValue(obj, /^title$/i),
      firstName: pickValue(obj, /^first_?name$/i),
      lastName: pickValue(obj, /^(last_?name|surname)$/i),
      nativeName: pickValue(obj, /^full_?name_?native$/i),
      pepOrg: pickValue(obj, /^pep_?organi[sz]ation$/i),
      raw: record,
    };
  }

  const KNOWN = /^(sdn_?entry_?id|entry_?id|first_?name|last_?name|surname|title|aka_?type|program(me)?|list(_?id|_?name)?|score|status|pep_?status|details_?link|id|type|sdn_?type|full_?name_?native|pep_?organi[sz]ation|sdn_?entry_?id_?child|linked_?to_?sdn_?entry_?id|cus_?num|entry_?name|jarowinkler|normalizedlevenshtein|name)$/i;

  function factList(alert) {
    const list = el('dl', 'alert-facts');
    const rows = [
      ['Matched name', alert.name], ['First name', alert.firstName], ['Last / entity name', alert.lastName],
      ['Name in native script', alert.nativeName], ['Title', alert.title], ['Watch list', listLabel(alert.list)],
      ['List entry ID', alert.entry], ['Entity type', entityLabel(alert.entityType)], ['Name type', nameTypeLabel(alert.nameType)],
      ['Sanctions programme', alert.program], ['PEP status', alert.pep], ['PEP organisation', alert.pepOrg],
    ];
    const raw = decode(alert.raw);
    if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
      for (const [key, value] of Object.entries(raw)) {
        if (KNOWN.test(key) || typeof value === 'object' || isEmpty(value)) continue;
        rows.push([FRIENDLY[String(key).toLowerCase()] || humanize(key), String(value)]);
      }
    }
    for (const [label, value] of rows) {
      if (isEmpty(value)) continue;
      list.append(el('dt', '', label), el('dd', '', String(value)));
    }
    return list;
  }

  function chip(text, kind) { return el('span', `alert-chip${kind ? ` alert-chip-${kind}` : ''}`, text); }

  function alertCard(alert, number, total) {
    const band = scoreBand(alert.score);
    const card = el('details', `alert-card band-${band.key}`);
    card.dataset.list = alert.list || '';
    const head = el('summary', 'alert-head');

    const index = el('span', 'alert-index', `#${number}`);
    index.title = `Alert ${number} of ${total}`;

    const score = el('div', 'alert-score');
    score.append(el('strong', '', alert.score == null ? '—' : String(Math.round(alert.score))), el('small', '', band.label));
    const meter = el('span', 'alert-meter');
    const fill = el('span');
    fill.style.width = `${Math.max(0, Math.min(100, alert.score ?? 0))}%`;
    meter.append(fill);
    score.append(meter);

    const main = el('div', 'alert-main');
    main.append(el('span', 'alert-name', alert.name));
    const chips = el('div', 'alert-chips');
    if (alert.list) chips.append(chip(listLabel(alert.list), 'list'));
    if (alert.entityType) chips.append(chip(entityLabel(alert.entityType), 'type'));
    if (alert.nameType) chips.append(chip(nameTypeLabel(alert.nameType)));
    if (alert.program) chips.append(chip(alert.program, 'program'));
    if (alert.pep) chips.append(chip(`PEP: ${alert.pep}`, 'pep'));
    if (chips.children.length) main.append(chips);

    const side = el('div', 'alert-side');
    if (alert.entry) side.append(el('span', 'alert-entry', `Entry ${alert.entry}`));
    side.append(el('span', 'alert-toggle', 'Details'));

    head.append(index, score, main, side);
    card.append(head);

    const body = el('div', 'alert-body');
    body.append(factList(alert));
    if (alert.raw !== undefined && alert.raw !== null) {
      const raw = el('details', 'alert-raw');
      raw.dataset.tech = '';
      raw.append(el('summary', '', 'Raw response'),
        el('pre', 'response-output', typeof alert.raw === 'string' ? alert.raw : JSON.stringify(alert.raw, null, 2)));
      body.append(raw);
    }
    card.append(body);
    return card;
  }

  /**
   * Render one detection with its alerts one by one.
   * options: { value, source, status, alerts, sortMode, note, collapsible, open }
   */
  function renderDetection(container, options) {
    const alerts = [...(options.alerts || [])];
    const sortMode = options.sortMode || 'score';
    if (sortMode === 'name') alerts.sort((a, b) => a.name.localeCompare(b.name));
    else if (sortMode === 'score') alerts.sort((a, b) => (b.score ?? -Infinity) - (a.score ?? -Infinity) || a.name.localeCompare(b.name));
    const top = alerts.reduce((best, alert) => (alert.score != null && (best == null || alert.score > best) ? alert.score : best), null);
    const status = options.status || (alerts.length ? 'HIT' : 'CLEAR');
    const statusInfo = STATUS[status] || { label: humanize(status), tone: 'hit' };
    const band = alerts.length ? scoreBand(top) : { key: statusInfo.tone === 'error' ? 'error' : 'clear', label: statusInfo.label };

    const detection = el(options.collapsible ? 'details' : 'section', `detection band-${band.key}`);
    if (options.collapsible && options.open) detection.open = true;
    const header = el(options.collapsible ? 'summary' : 'header', 'detection-head');
    const title = el('div', 'detection-title');
    title.append(el('span', 'detection-eyebrow', options.source ? `Detection · ${options.source}` : 'Detection'));
    title.append(el('strong', 'detection-value', options.value ? `“${options.value}”` : 'Screened value'));
    const stats = el('div', 'detection-stats');
    const stat = (label, value, cls = '') => { const node = el('div', `detection-stat ${cls}`); node.append(el('small', '', label), el('strong', '', value)); return node; };
    stats.append(stat('Status', statusInfo.label, `tone-${statusInfo.tone}`), stat('Alerts', String(alerts.length)),
      stat('Highest score', top == null ? '—' : String(Math.round(top)), 'is-score'));
    if (alerts.length) stats.append(stat('Assessment', band.label));
    header.append(title, stats);
    detection.append(header);

    const content = el('div', 'detection-body');
    if (options.note) content.append(el('p', 'detection-note', options.note));
    if (!alerts.length) {
      content.append(el('p', 'detection-empty', status === 'ERROR'
        ? 'Screening did not complete for this value, so it has not been checked.'
        : 'No alerts. This value was not found on any watch list.'));
    } else {
      const lists = new Map();
      for (const alert of alerts) lists.set(alert.list || '', (lists.get(alert.list || '') || 0) + 1);
      const cards = el('div', 'alert-cards');
      if (lists.size > 1) {
        const filters = el('div', 'alert-filters');
        filters.setAttribute('role', 'group');
        filters.setAttribute('aria-label', 'Filter alerts by watch list');
        const entries = [['', `All alerts (${alerts.length})`], ...[...lists.entries()].map(([list, count]) => [list, `${listLabel(list) || 'Other'} (${count})`])];
        for (const [list, text] of entries) {
          const button = el('button', 'alert-filter', text);
          button.type = 'button';
          button.setAttribute('aria-pressed', String(list === ''));
          button.addEventListener('click', () => {
            filters.querySelectorAll('.alert-filter').forEach(other => other.setAttribute('aria-pressed', String(other === button)));
            cards.querySelectorAll('.alert-card').forEach(card => { card.hidden = list !== '' && card.dataset.list !== list; });
          });
          filters.append(button);
        }
        content.append(filters);
      }
      alerts.forEach((alert, index) => cards.append(alertCard(alert, index + 1, alerts.length)));
      content.append(cards);
    }
    detection.append(content);
    container.append(detection);
    return detection;
  }

  function alertsFromBody(body) {
    return (findRecords(body) || []).filter(isAlertRecord).map(record => normalizeAlert(record));
  }

  // Alerts from detections stored in PostgreSQL (Case Result).
  function alertsFromStored(detections) {
    return (detections || []).map(item => normalizeAlert(item.matching_evidence ?? {}, {
      name: item.matched_entity, score: item.match_score, list: item.watchlist_name,
      entry: item.watchlist_id, nameType: item.match_type,
    }));
  }

  // Screen a customer / Message Screening: one API response = one detection.
  function renderDetectionResults(container, body, sortMode = 'score', options = {}) {
    container.replaceChildren();
    container.classList.add('alert-view');
    renderDetection(container, {
      value: options.value ?? searchedName(body), source: options.source, status: options.status,
      alerts: alertsFromBody(body), sortMode,
    });
  }

  // Previous list view, kept for reference.
  function renderDetectionResultsClassic(container, body, sortMode = 'score') {
    const records = findRecords(body) || [];
    const items = records.map((record, index) => ({ record, index, score: getScore(record), label: getLabel(record, index) }));
    if (sortMode === 'name') items.sort((a, b) => a.label.localeCompare(b.label));
    else if (sortMode === 'score') items.sort((a, b) => (b.score ?? -Infinity) - (a.score ?? -Infinity) || a.label.localeCompare(b.label));
    container.replaceChildren();
    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'empty-results';
      empty.textContent = 'No matches were found.';
      container.append(empty);
      return;
    }
    for (const item of items) {
      const details = document.createElement('details');
      details.className = 'detection-card';
      const summary = document.createElement('summary');
      const label = document.createElement('strong');
      label.textContent = item.label;
      summary.append(label);
      const meta = document.createElement('span');
      meta.className = 'detection-meta';
      meta.textContent = [item.score == null ? '' : `Score ${item.score}`, primitiveSummary(item.record)].filter(Boolean).join('  ·  ');
      summary.append(meta);
      const pre = document.createElement('pre');
      pre.className = 'response-output detection-detail';
      pre.dataset.tech = '';
      pre.textContent = typeof item.record === 'string' ? item.record : JSON.stringify(item.record, null, 2);
      details.append(summary, pre, readableFields(item.record));
      container.append(details);
    }
  }

  window.renderDetectionResults = renderDetectionResults;
  window.ScreeningResults = { decode, findRecords, getScore, getLabel, humanize, readableFields,
    renderDetection, alertsFromBody, alertsFromStored, normalizeAlert };
})();

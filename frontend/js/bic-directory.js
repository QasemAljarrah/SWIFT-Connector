'use strict';

let currentOffset = 0;
let currentLimit = 50;
let totalRecords = 0;
let currentItems = [];
let topCountriesLoaded = false;

function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function fmt(num) {
  return Number(num || 0).toLocaleString();
}

function getFilters() {
  const branch_type = (document.querySelector('input[name="bic-branch"]:checked') || {}).value || '';
  const country = (document.getElementById('bic-country-select') || {}).value || '';
  const q = (document.getElementById('bic-search').value || '').trim();
  const limit = parseInt(document.getElementById('bic-limit').value || '50', 10);
  return { branch_type, country, q, limit };
}

function renderCard(b) {
  const isHead = b.branch_code === 'XXX';
  const branchClass = isHead ? 'bic-branch-head' : 'bic-branch-sub';
  const branchLabel = isHead ? 'Head Office' : `Branch (${esc(b.branch_code)})`;

  const rows = [];
  if (b.branch_info) rows.push(`<dt>Branch</dt><dd>${esc(b.branch_info)}</dd>`);
  if (b.physical_address) rows.push(`<dt>Address</dt><dd>${esc(b.physical_address)}</dd>`);
  if (b.location && b.location !== b.city) rows.push(`<dt>Location</dt><dd>${esc(b.location)}</dd>`);

  return `
<div class="bic-card" data-bic-id="${b.bic_id}" onclick="showBicDetail(${b.bic_id})">
  <div class="bic-card-head">
    <span class="bic-code-badge" title="SWIFT / BIC Code">${esc(b.full_bic)}</span>
    <span class="bic-branch-tag ${branchClass}">${branchLabel}</span>
  </div>
  <div class="bic-card-body">
    <h3 class="bic-inst-name" title="${esc(b.institution_name)}">${esc(b.institution_name)}</h3>
    <div class="bic-location-line">
      <span>📍 ${esc(b.city || '–')}, ${esc(b.country_name || '–')}</span>
      ${b.iso_country ? `<span class="badge text-bg-light border">${esc(b.iso_country)}</span>` : ''}
    </div>
    ${rows.length ? `<dl class="bic-detail-rows mt-1">${rows.join('')}</dl>` : ''}
  </div>
  <div class="bic-card-footer">
    <span>${b.services ? `Services: ${esc(b.services)}` : 'SWIFT Connected'}</span>
    <span class="text-primary fw-semibold">View details →</span>
  </div>
</div>`;
}

function renderGrid(items) {
  const grid = document.getElementById('bic-grid');
  if (!items.length) {
    grid.innerHTML = `
<div class="bic-empty">
  <div class="bic-empty-icon">🏛️</div>
  <p class="mb-0 fw-semibold">No bank or BIC records match the current filter.</p>
  <small class="text-muted">Try clearing the search query or selecting All Countries.</small>
</div>`;
    return;
  }
  grid.innerHTML = items.map(renderCard).join('');
}

function updatePagination(total, offset, limit) {
  const pag = document.getElementById('bic-pagination');
  const info = document.getElementById('pagination-info');
  const btnPrev = document.getElementById('btn-prev');
  const btnNext = document.getElementById('btn-next');
  const btnFirst = document.getElementById('btn-first');
  const btnLast = document.getElementById('btn-last');
  const btnPageCurrent = document.getElementById('btn-page-current');

  if (total === 0) {
    pag.hidden = true;
    return;
  }
  pag.hidden = false;

  const start = offset + 1;
  const end = Math.min(offset + limit, total);
  const page = Math.floor(offset / limit) + 1;
  const totalPages = Math.ceil(total / limit) || 1;

  info.textContent = `Showing ${fmt(start)}–${fmt(end)} of ${fmt(total)} institutions`;
  btnPageCurrent.textContent = `Page ${page} of ${fmt(totalPages)}`;

  btnFirst.disabled = offset === 0;
  btnPrev.disabled = offset === 0;
  btnNext.disabled = end >= total;
  btnLast.disabled = end >= total;
}

async function loadBicDirectory(resetPage = false) {
  const grid = document.getElementById('bic-grid');
  const status = document.getElementById('bic-status');
  const msg = document.getElementById('bic-message');

  if (resetPage) currentOffset = 0;

  const { branch_type, country, q, limit } = getFilters();
  currentLimit = limit;

  grid.innerHTML = '<div class="bic-loading">Loading institutions from SWIFTRef database…</div>';
  msg.className = 'alert d-none mb-3';
  status.textContent = 'Searching…';

  const params = new URLSearchParams({
    q,
    country,
    branch_type,
    limit: String(limit),
    offset: String(currentOffset),
  });

  try {
    const res = await fetch(`/api/bic-directory?${params}`, { credentials: 'same-origin' });
    if (res.status === 401) {
      window.location.href = '/login?reason=expired&next=' + encodeURIComponent(location.pathname);
      return;
    }
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || `HTTP ${res.status}`);
    }

    const data = await res.json();
    currentItems = data.items || [];
    totalRecords = data.total || 0;

    // Update KPIs
    if (data.kpis) {
      document.getElementById('kpi-total').textContent = fmt(data.kpis.total);
      document.getElementById('kpi-countries').textContent = fmt(data.kpis.countries);
      document.getElementById('kpi-head-offices').textContent = fmt(data.kpis.head_offices);
      document.getElementById('kpi-branches').textContent = fmt(data.kpis.branches);
    }

    // Country filter: every country in the BIC file, by name, filtered by its exact code.
    if (!topCountriesLoaded && ((data.countries && data.countries.length) || (data.top_countries && data.top_countries.length))) {
      const select = document.getElementById('bic-country-select');
      const chosen = select.value;
      select.replaceChildren(new Option(`All countries (${fmt((data.countries || data.top_countries).length)})`, ''));
      if (data.countries && data.countries.length) {
        data.countries.forEach(c => select.add(new Option(`${niceCountry(c.name || c.iso)} (${c.iso}) · ${fmt(c.count)}`, c.iso)));
      } else {
        data.top_countries.forEach(c => select.add(new Option(c, c)));
      }
      select.value = chosen;
      topCountriesLoaded = true;
    }

    renderGrid(currentItems);
    updatePagination(totalRecords, currentOffset, currentLimit);
    status.textContent = `Found ${fmt(totalRecords)} institution${totalRecords !== 1 ? 's' : ''}`;
  } catch (err) {
    grid.innerHTML = `
<div class="bic-empty">
  <div class="bic-empty-icon">⚠️</div>
  <p class="mb-0">Could not load BIC directory records from database.</p>
</div>`;
    msg.textContent = err.message;
    msg.className = 'alert alert-danger mb-3';
    status.textContent = 'Error loading records';
  }
}

// ── Detail Modal ─────────────────────────────────────────────────────────────

window.showBicDetail = function(bicId) {
  const item = currentItems.find(x => x.bic_id === bicId);
  if (!item) return;

  const modal = document.getElementById('bic-detail-modal');
  const backdrop = document.getElementById('bic-modal-backdrop');
  const body = document.getElementById('modal-bank-body');

  body.innerHTML = `
<div class="bic-modal-grid">
  <div class="bic-modal-field full">
    <div class="bic-modal-label">Institution Name</div>
    <div class="bic-modal-val" style="font-size: 17px; font-weight: 800;">${esc(item.institution_name)}</div>
  </div>

  <div class="bic-modal-field">
    <div class="bic-modal-label">Full BIC (11 Characters)</div>
    <div class="d-flex align-items-center justify-content-between gap-2">
      <span class="bic-modal-val code">${esc(item.full_bic)}</span>
      <button type="button" class="btn btn-outline-secondary btn-sm" onclick="copyText('${item.full_bic}', this)">Copy</button>
    </div>
  </div>

  <div class="bic-modal-field">
    <div class="bic-modal-label">Branch Code</div>
    <div class="bic-modal-val">${esc(item.branch_code)} ${item.branch_code === 'XXX' ? '(Head Office)' : ''}</div>
  </div>

  <div class="bic-modal-field">
    <div class="bic-modal-label">Country</div>
    <div class="bic-modal-val">🌍 ${esc(item.country_name)} ${item.iso_country ? `(${esc(item.iso_country)})` : ''}</div>
  </div>

  <div class="bic-modal-field">
    <div class="bic-modal-label">City</div>
    <div class="bic-modal-val">📍 ${esc(item.city || '–')}</div>
  </div>

  ${item.branch_info ? `
  <div class="bic-modal-field full">
    <div class="bic-modal-label">Branch Information</div>
    <div class="bic-modal-val">${esc(item.branch_info)}</div>
  </div>` : ''}

  ${item.physical_address ? `
  <div class="bic-modal-field full">
    <div class="bic-modal-label">Physical Address</div>
    <div class="bic-modal-val">${esc(item.physical_address)}</div>
  </div>` : ''}

  ${item.location ? `
  <div class="bic-modal-field full">
    <div class="bic-modal-label">Location / Postal Address</div>
    <div class="bic-modal-val">${esc(item.location)}</div>
  </div>` : ''}

  ${item.pob_number ? `
  <div class="bic-modal-field">
    <div class="bic-modal-label">P.O. Box Number</div>
    <div class="bic-modal-val">${esc(item.pob_number)}</div>
  </div>` : ''}

  ${item.pob_location ? `
  <div class="bic-modal-field">
    <div class="bic-modal-label">P.O. Box Location</div>
    <div class="bic-modal-val">${esc(item.pob_location)}</div>
  </div>` : ''}

  <div class="bic-modal-field">
    <div class="bic-modal-label">Subtype Indication</div>
    <div class="bic-modal-val">${esc(item.subtype || '–')}</div>
  </div>

  <div class="bic-modal-field">
    <div class="bic-modal-label">Value Added Services</div>
    <div class="bic-modal-val">${esc(item.services || '–')}</div>
  </div>
</div>`;

  modal.hidden = false;
  backdrop.classList.add('active');
  document.body.style.overflow = 'hidden';
};

function closeBicModal() {
  document.getElementById('bic-detail-modal').hidden = true;
  document.getElementById('bic-modal-backdrop').classList.remove('active');
  document.body.style.overflow = '';
}

// "IRAN, ISLAMIC REPUBLIC OF" -> "Iran, Islamic Republic Of" for the country list.
function niceCountry(name) {
  return String(name || '').toLowerCase().replace(/(^|[\s(,'-])(\p{L})/gu, (m, a, b) => a + b.toUpperCase());
}

// Copy: the Clipboard API works only on https / localhost; over plain http use a hidden text box.
function copyFallback(text) {
  const box = document.createElement('textarea');
  box.value = text;
  box.setAttribute('readonly', '');
  box.style.position = 'fixed';
  box.style.opacity = '0';
  document.body.appendChild(box);
  box.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (_) { ok = false; }
  box.remove();
  return ok;
}

window.copyText = async function(text, btn) {
  let ok = false;
  if (navigator.clipboard && window.isSecureContext) {
    try { await navigator.clipboard.writeText(text); ok = true; } catch (_) { ok = false; }
  }
  if (!ok) ok = copyFallback(text);
  const prev = btn.dataset.label || btn.textContent;
  btn.dataset.label = prev;
  btn.textContent = ok ? 'Copied!' : 'Copy failed';
  btn.classList.toggle('btn-success', ok);
  btn.classList.toggle('btn-outline-danger', !ok);
  btn.setAttribute('aria-live', 'polite');
  setTimeout(() => {
    btn.textContent = prev;
    btn.classList.remove('btn-success', 'btn-outline-danger');
  }, 2000);
};

// ── DOM Initialization ────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  loadBicDirectory(true);

  // Branch type tabs
  document.querySelectorAll('input[name="bic-branch"]').forEach(input => {
    input.addEventListener('change', () => loadBicDirectory(true));
  });

  // Country select
  document.getElementById('bic-country-select').addEventListener('change', () => {
    loadBicDirectory(true);
  });

  // Page limit
  document.getElementById('bic-limit').addEventListener('change', () => {
    loadBicDirectory(true);
  });

  // Search input with debounce
  let debounce;
  document.getElementById('bic-search').addEventListener('input', () => {
    clearTimeout(debounce);
    debounce = setTimeout(() => loadBicDirectory(true), 250);
  });

  // Pagination buttons
  document.getElementById('btn-first').addEventListener('click', () => {
    currentOffset = 0;
    loadBicDirectory(false);
  });

  document.getElementById('btn-prev').addEventListener('click', () => {
    currentOffset = Math.max(0, currentOffset - currentLimit);
    loadBicDirectory(false);
  });

  document.getElementById('btn-next').addEventListener('click', () => {
    if (currentOffset + currentLimit < totalRecords) {
      currentOffset += currentLimit;
      loadBicDirectory(false);
    }
  });

  document.getElementById('btn-last').addEventListener('click', () => {
    const totalPages = Math.ceil(totalRecords / currentLimit) || 1;
    currentOffset = (totalPages - 1) * currentLimit;
    loadBicDirectory(false);
  });

  // Modal triggers
  document.getElementById('modal-bank-close-btn').addEventListener('click', closeBicModal);
  document.getElementById('modal-bank-done-btn').addEventListener('click', closeBicModal);
  document.getElementById('bic-modal-backdrop').addEventListener('click', closeBicModal);

  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !document.getElementById('bic-detail-modal').hidden) {
      closeBicModal();
    }
  });
});

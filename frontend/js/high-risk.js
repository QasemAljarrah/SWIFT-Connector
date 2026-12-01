'use strict';

let allCountries = [];
let totals = {};

function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function levelBadgeClass(level) {
  return { CRITICAL: 'risk-badge-critical', HIGH: 'risk-badge-high', MEDIUM: 'risk-badge-medium' }[level] || '';
}

function renderCard(c) {
  const isBlack = c.risk_category === 'Black List';
  const catClass  = isBlack ? 'risk-card-black'  : 'risk-card-grey';
  const badgeClass = isBlack ? 'risk-badge-black' : 'risk-badge-grey';
  const codes = [c.iso_alpha2, c.iso_alpha3, c.country_code_numeric].filter(Boolean).join(' · ');

  const rows = [];
  if (c.fatf_status)      rows.push(`<dt>FATF Status</dt><dd>${esc(c.fatf_status)}</dd>`);
  if (c.action_required)  rows.push(`<dt>Action Required</dt><dd>${esc(c.action_required)}</dd>`);
  if (c.sanctions_regime) rows.push(`<dt>Sanctions</dt><dd>${sanctionsHtml(c)}</dd>`);
  const checked = c.sanctions_checked_at ? new Date(c.sanctions_checked_at) : null;
  const origin = [c.list_source ? `From ${esc(c.list_source)}` : 'Added by hand',
    checked && !Number.isNaN(checked.getTime()) ? `sanctions checked ${esc(checked.toLocaleDateString())}` : '']
    .filter(Boolean).join(' · ');

  return `
<div class="risk-card ${catClass}">
  <div class="risk-card-head">
    <span class="risk-iso">${esc(c.iso_alpha2 || '?')}</span>
    <div class="risk-name">
      <strong title="${esc(c.country_name)}">${esc(c.country_name)}</strong>
      <small>${esc(codes)}</small>
    </div>
    <div class="risk-badges">
      <span class="risk-badge ${badgeClass}">${esc(c.risk_category)}</span>
      ${c.risk_level ? `<span class="risk-badge ${levelBadgeClass(c.risk_level)}">${esc(c.risk_level)}</span>` : ''}
    </div>
  </div>
  ${rows.length ? `<div class="risk-card-body"><dl class="risk-detail">${rows.join('')}</dl></div>` : ''}
  <div class="risk-card-foot">
    <small>${origin}</small>
    <button type="button" class="btn btn-sm btn-outline-danger" data-requires="risk.manage"
      data-delete="${esc(String(c.country_id))}" data-name="${esc(c.country_name)}" data-source="${esc(c.list_source || '')}"
      aria-label="Delete ${esc(c.country_name)}">Delete</button>
  </div>
</div>`;
}

// One badge per authority (UN, OFAC, EU, UK); hover or focus shows the programmes.
function sanctionsHtml(c) {
  const programs = c.sanctions_programs || {};
  const known = ['UN', 'OFAC', 'EU', 'UK'].filter(a => (programs[a] || []).length);
  if (!known.length) return esc(c.sanctions_regime);
  return `<span class="risk-auths">${known.map(a => {
    const names = programs[a].join('; ');
    return `<span class="risk-auth" tabindex="0" title="${esc(names)}">${a}<span class="visually-hidden">: ${esc(names)}</span></span>`;
  }).join('')}</span>`;
}

// ── Delete a country ─────────────────────────────────────────────────────────
let pendingDelete = null;

function openDeleteDialog(button) {
  pendingDelete = { id: button.dataset.delete, name: button.dataset.name, button };
  document.getElementById('risk-delete-name').textContent = pendingDelete.name;
  document.getElementById('risk-delete-sync').hidden = !button.dataset.source;
  document.getElementById('risk-delete-error').classList.add('d-none');
  document.getElementById('risk-delete-dialog').showModal();
  document.getElementById('risk-delete-cancel').focus();
}

async function confirmDelete() {
  if (!pendingDelete) return;
  const confirmButton = document.getElementById('risk-delete-confirm');
  const error = document.getElementById('risk-delete-error');
  confirmButton.setAttribute('aria-busy', 'true');
  confirmButton.disabled = true;
  try {
    const res = await fetch(`/api/risk-countries/${encodeURIComponent(pendingDelete.id)}`, {
      method: 'DELETE', credentials: 'same-origin', headers: { 'X-CSRF-Token': await getCsrfToken() },
    });
    if (!res.ok && res.status !== 404) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || `HTTP ${res.status}`);
    }
    document.getElementById('risk-delete-dialog').close();
    window.SwiftUI?.toast?.(`${pendingDelete.name} was deleted from the risk list.`, 'success');
    pendingDelete = null;
    await loadCountries();
  } catch (err) {
    error.textContent = `Could not delete: ${err.message}`;
    error.classList.remove('d-none');
  } finally {
    confirmButton.removeAttribute('aria-busy');
    confirmButton.disabled = false;
  }
}

function getFilters() {
  const cat = (document.querySelector('input[name="risk-cat"]:checked') || {}).value || '';
  const q   = (document.getElementById('risk-search').value || '').trim().toLowerCase();
  return { cat, q };
}

function applyFilters() {
  const { cat, q } = getFilters();
  let filtered = allCountries;
  if (cat) filtered = filtered.filter(c => c.risk_category === cat);
  if (q) {
    filtered = filtered.filter(c =>
      (c.country_name    || '').toLowerCase().includes(q) ||
      (c.iso_alpha2      || '').toLowerCase().includes(q) ||
      (c.iso_alpha3      || '').toLowerCase().includes(q) ||
      (c.sanctions_regime|| '').toLowerCase().includes(q) ||
      (c.fatf_status     || '').toLowerCase().includes(q) ||
      (c.action_required || '').toLowerCase().includes(q)
    );
  }
  renderGrid(filtered);
}

function renderGrid(countries) {
  const grid   = document.getElementById('risk-grid');
  const status = document.getElementById('risk-status');
  if (!countries.length) {
    grid.innerHTML = `
<div class="ds-state ds-state--empty">
  <p class="ds-state__title">No countries match</p>
  <p class="ds-state__text">Try another search or choose “All”.</p>
</div>`;
    status.textContent = '';
    return;
  }
  grid.innerHTML = countries.map(renderCard).join('');
  status.textContent = `Showing ${countries.length} of ${allCountries.length} jurisdiction${allCountries.length !== 1 ? 's' : ''}`;
}

async function loadCountries() {
  const grid = document.getElementById('risk-grid');
  const msg  = document.getElementById('risk-message');
  grid.innerHTML = '<div class="ds-state" role="status"><span class="ds-spinner" aria-hidden="true"></span><p class="ds-state__text">Loading risk countries…</p></div>';
  msg.className  = 'alert d-none mb-3';

  try {
    const res  = await fetch('/api/risk-countries', { credentials: 'same-origin' });
    if (res.status === 401) {
      window.location.href = '/login?reason=expired&next=' + encodeURIComponent(location.pathname);
      return;
    }
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || `HTTP ${res.status}`);
    }
    const data = await res.json();
    allCountries = data.items || [];
    totals       = data.totals || {};

    document.getElementById('kpi-total').textContent = allCountries.length;
    document.getElementById('kpi-black').textContent = totals['Black List'] || 0;
    document.getElementById('kpi-grey').textContent  = totals['Grey List']  || 0;

    if (data.error) {
      msg.textContent = data.error;
      msg.className   = 'alert alert-warning mb-3';
    }
    applyFilters();
  } catch (err) {
    grid.innerHTML = `
<div class="ds-state ds-state--error">
  <p class="ds-state__title">Could not load risk countries</p>
  <p class="ds-state__text"><span data-tech> Make sure the database is connected and the deployment script has been run.</span><span data-nontech> Please try again later or contact your administrator.</span></p>
</div>`;
    // Technical error details are for administrators; the card above explains it in plain words.
    msg.textContent = err.message;
    msg.className   = document.documentElement.classList.contains('tech-view') ? 'alert alert-danger mb-3' : 'd-none';
  }
}

// ── Add Country Modal ─────────────────────────────────────────────────────────

function openAddModal() {
  document.getElementById('add-country-form').reset();
  setModalAlert('', '');
  document.getElementById('fc-level').value = 'HIGH';
  document.getElementById('add-country-modal').hidden = false;
  document.getElementById('add-country-backdrop').classList.add('active');
  document.body.style.overflow = 'hidden';
  document.getElementById('fc-category').focus();
}

function closeAddModal() {
  document.getElementById('add-country-modal').hidden = true;
  document.getElementById('add-country-backdrop').classList.remove('active');
  document.body.style.overflow = '';
}

function setModalAlert(message, type) {
  const el = document.getElementById('add-country-alert');
  if (!message) { el.className = 'alert d-none mb-3'; return; }
  el.textContent = message;
  el.className   = `alert alert-${type} mb-3`;
}

function setModalLoading(loading) {
  document.getElementById('modal-spinner').classList.toggle('d-none', !loading);
  document.getElementById('modal-submit-btn').disabled = loading;
  document.getElementById('modal-cancel-btn').disabled = loading;
}

async function getCsrfToken() {
  const res  = await fetch('/api/auth/csrf', { credentials: 'same-origin' });
  const data = await res.json();
  return data.csrf_token || '';
}

async function submitAddCountry(e) {
  e.preventDefault();
  const form = document.getElementById('add-country-form');

  // Basic HTML5 validation
  if (!form.checkValidity()) {
    form.classList.add('was-validated');
    return;
  }
  form.classList.remove('was-validated');
  setModalAlert('', '');
  setModalLoading(true);

  try {
    const csrf = await getCsrfToken();

    const fd = new FormData(form);
    const payload = {};
    for (const [key, val] of fd.entries()) {
      payload[key] = val.trim() || null;
    }

    // risk_category is required (non-null)
    if (!payload.risk_category) {
      setModalAlert('Please select a risk category.', 'warning');
      setModalLoading(false);
      return;
    }

    // Clean numeric code to at most 3 digits (e.g. strips + or leading zeros)
    if (payload.country_code_numeric) {
      const digits = payload.country_code_numeric.replace(/[^\d]/g, '');
      payload.country_code_numeric = digits ? digits.slice(0, 3) : payload.country_code_numeric.replace(/^\+/, '').slice(0, 3);
      if (!payload.country_code_numeric) payload.country_code_numeric = null;
    }

    // Uppercase ISO codes
    if (payload.iso_alpha2) {
      payload.iso_alpha2 = payload.iso_alpha2.toUpperCase().slice(0, 2);
    }
    if (payload.iso_alpha3) {
      payload.iso_alpha3 = payload.iso_alpha3.toUpperCase().slice(0, 3);
    }

    // Default risk level if not selected
    if (!payload.risk_level) {
      payload.risk_level = payload.risk_category === 'Black List' ? 'CRITICAL' : 'HIGH';
    }

    const res = await fetch('/api/risk-countries', {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrf,
      },
      body: JSON.stringify(payload),
    });

    if (res.status === 401) { window.location.href = '/login?reason=expired&next=' + encodeURIComponent(location.pathname); return; }

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = data.detail || data.message || `HTTP ${res.status}`;
      throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
    }

    closeAddModal();
    // Reload the grid so the new country appears immediately
    await loadCountries();

    const msg = document.getElementById('risk-message');
    msg.textContent = `Country "${payload.country_name}" was added successfully.`;
    msg.className   = 'alert alert-success mb-3';
    setTimeout(() => { if (msg.classList.contains('alert-success')) msg.className = 'alert d-none mb-3'; }, 5000);
  } catch (err) {
    setModalAlert(err.message || 'Failed to add country. Please try again.', 'danger');
  } finally {
    setModalLoading(false);
  }
}

// ── DOMContentLoaded ──────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  loadCountries();

  document.querySelectorAll('input[name="risk-cat"]').forEach(input =>
    input.addEventListener('change', applyFilters));

  let debounce;
  document.getElementById('risk-search').addEventListener('input', () => {
    clearTimeout(debounce);
    debounce = setTimeout(applyFilters, 220);
  });

  // Modal triggers
  document.getElementById('btn-add-country').addEventListener('click', openAddModal);
  document.getElementById('modal-close-btn').addEventListener('click', closeAddModal);
  document.getElementById('modal-cancel-btn').addEventListener('click', closeAddModal);
  document.getElementById('add-country-backdrop').addEventListener('click', closeAddModal);
  document.getElementById('add-country-form').addEventListener('submit', submitAddCountry);

  // Auto-set risk level when category changes
  const catSelect = document.getElementById('fc-category');
  const levelSelect = document.getElementById('fc-level');
  if (catSelect && levelSelect) {
    catSelect.addEventListener('change', () => {
      if (catSelect.value === 'Black List') {
        levelSelect.value = 'CRITICAL';
      } else if (catSelect.value === 'Grey List') {
        levelSelect.value = 'HIGH';
      }
    });
  }

  // Force uppercase for ISO codes while typing
  const alpha2Input = document.getElementById('fc-alpha2');
  if (alpha2Input) {
    alpha2Input.addEventListener('input', () => {
      alpha2Input.value = alpha2Input.value.toUpperCase();
    });
  }
  const alpha3Input = document.getElementById('fc-alpha3');
  if (alpha3Input) {
    alpha3Input.addEventListener('input', () => {
      alpha3Input.value = alpha3Input.value.toUpperCase();
    });
  }

  document.getElementById('risk-grid').addEventListener('click', event => {
    const button = event.target.closest('[data-delete]');
    if (button) openDeleteDialog(button);
  });
  document.getElementById('risk-delete-confirm').addEventListener('click', confirmDelete);
  document.getElementById('risk-delete-cancel').addEventListener('click', () => document.getElementById('risk-delete-dialog').close());

  // Close on Escape
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !document.getElementById('add-country-modal').hidden) {
      closeAddModal();
    }
  });
});

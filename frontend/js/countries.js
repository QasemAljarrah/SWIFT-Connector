'use strict';
// =============================================================================
// High Risk Countries: one page, three tabs (list, automatic updates, update log). Shows only the tabs the user may use, then opens the one in the URL.
// Loaded after cc-core.js and before the tab scripts.
// =============================================================================
// Country detection moved to SWIFT Configuration; keep old links working.
if (/^#(detection|country)$/.test(location.hash)) location.replace('/swift-configuration#country');

(async () => {
  let me = null;
  try { me = await api('/api/auth/status'); } catch (_) { /* treat as no extra rights */ }
  const admin = me?.role === 'admin';
  const granted = new Set(me?.permissions || []);
  const allowed = permission => admin || granted.has(permission);

  document.querySelectorAll('.cc-tab[data-perm]').forEach(tab => {
    if (allowed(tab.dataset.perm)) return;
    const panel = document.getElementById(tab.getAttribute('aria-controls'));
    if (panel) panel.hidden = true;
    tab.remove();
  });
  if (!allowed('risk.manage')) document.getElementById('rs-state')?.remove();

  initTabs({
    store: 'swift_countries_tab',
    aliases: { list: 'risk', countries: 'risk', 'risk-sync': 'updates', sync: 'updates', updates: 'updates', history: 'log' },
  });
})();

// After an update or import, every tab shows the new list.
window.addEventListener('risk-list-changed', () => {
  if (typeof loadCountries === 'function') loadCountries();
});

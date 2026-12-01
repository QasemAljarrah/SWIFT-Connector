// ==============================================================================
// SWIFT Screening Connector - Workspace Management
// Sidebar navigation, theme mode, signed-in account, permissions and logout
// ==============================================================================
(function () {
  'use strict';

  // ── 0. Session expiry: any 401 from the API sends the user to sign in ───────
  const nativeFetch = window.fetch.bind(window);
  let redirectingToLogin = false;
  function loginUrl(reason) {
    const next = window.location.pathname + window.location.search + window.location.hash;
    return '/login?reason=' + encodeURIComponent(reason) + '&next=' + encodeURIComponent(next);
  }
  window.fetch = async function (input, init) {
    const response = await nativeFetch(input, init);
    try {
      const url = typeof input === 'string' ? input : (input && input.url) || '';
      const path = new URL(url, window.location.origin).pathname;
      if (response.status === 401 && path.startsWith('/api/') && !path.startsWith('/api/auth/') && !redirectingToLogin) {
        redirectingToLogin = true;
        const body = await response.clone().json().catch(() => ({}));
        window.location.href = loginUrl(body.reason === 'idle' ? 'idle' : 'expired');
      }
    } catch (e) { /* never break the caller */ }
    return response;
  };

  // ── 0b. Technical vs. compliance view ────────────────────────────────────────
  // Technical panels (connections, endpoints, API types, raw JSON) are only for
  // administrators and users who may change configuration. The last known
  // choice is cached so technical users do not see the panels pop in.
  const TECH_KEY = 'swift_tech_view';
  function setTechView(on) {
    document.documentElement.classList.toggle('tech-view', Boolean(on));
    try { localStorage.setItem(TECH_KEY, on ? '1' : '0'); } catch (e) { /* storage blocked */ }
  }
  try {
    if (localStorage.getItem(TECH_KEY) === '1') document.documentElement.classList.add('tech-view');
  } catch (e) { /* storage blocked */ }
  const techView = () => document.documentElement.classList.contains('tech-view');

  // ── 1. Dark / Light Theme Management ─────────────────────────────────────────
  function applyTheme(theme) {
    if (!theme) return;
    document.documentElement.setAttribute('data-theme', theme);
    document.documentElement.setAttribute('data-bs-theme', theme);
    if (document.body) {
      document.body.setAttribute('data-theme', theme);
      document.body.setAttribute('data-bs-theme', theme);
    }
    try {
      localStorage.setItem('swift_theme', theme);
    } catch (e) {
      // ignore storage access errors (private mode)
    }

    document.querySelectorAll('[data-theme-btn]').forEach(btn => {
      const mode = btn.getAttribute('data-theme-btn');
      const isActive = mode === theme;
      btn.classList.toggle('active', isActive);
      btn.setAttribute('aria-checked', isActive ? 'true' : 'false');
    });
  }

  function initTheme() {
    let savedTheme = null;
    try {
      savedTheme = localStorage.getItem('swift_theme');
    } catch (e) {}

    if (!savedTheme) {
      savedTheme = (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light';
    }
    applyTheme(savedTheme);
  }

  function bindThemeButtons() {
    document.querySelectorAll('[data-theme-btn]').forEach(btn => {
      btn.onclick = () => {
        const mode = btn.getAttribute('data-theme-btn');
        if (mode === 'dark' || mode === 'light') {
          applyTheme(mode);
        }
      };
    });
  }

  // ── 2. Active Module / Navigation Item Highlight ────────────────────────────
  function highlightActiveNav() {
    const rawPath = (window.location.pathname || '').toLowerCase().replace(/\/$/, '') || '/';

    let canonical = rawPath;
    if (rawPath === '' || rawPath === '/' || rawPath === '/settings') {
      canonical = '/configuration';
    }

    const navButtons = document.querySelectorAll('.navbar .d-flex .btn[href], .navbar nav .btn[href]');
    let matched = false;

    navButtons.forEach(btn => {
      const href = (btn.getAttribute('href') || '').toLowerCase().replace(/\/$/, '');
      const isCurrent = (href === canonical) || (href === rawPath);

      if (isCurrent && !matched) {
        btn.classList.add('active');
        btn.setAttribute('aria-current', 'page');
        matched = true;
      } else {
        btn.classList.remove('active');
        btn.removeAttribute('aria-current');
      }
    });
  }

  // ── 3. Sidebar Collapse & Mobile Drawer ─────────────────────────────────────
  function setSidebarCollapsed(collapsed) {
    const isCollapsed = Boolean(collapsed);
    document.body.classList.toggle('sidebar-collapsed', isCollapsed);
    document.documentElement.classList.toggle('sidebar-collapsed', isCollapsed);
    try {
      localStorage.setItem('swift_sidebar_state', isCollapsed ? 'collapsed' : 'expanded');
    } catch (e) {}
  }

  function initSidebar() {
    let savedState = 'expanded';
    try {
      savedState = localStorage.getItem('swift_sidebar_state');
    } catch (e) {}

    setSidebarCollapsed(savedState === 'collapsed');

    const toggleBtn = document.getElementById('sidebar-toggle-btn');
    if (toggleBtn) {
      toggleBtn.onclick = () => {
        const isCollapsed = document.body.classList.contains('sidebar-collapsed');
        setSidebarCollapsed(!isCollapsed);
      };
    }

    const showBtn = document.getElementById('sidebar-show-btn');
    if (showBtn) {
      showBtn.onclick = () => {
        setSidebarCollapsed(false);
      };
    }

    const backdrop = document.getElementById('sidebar-backdrop');
    if (backdrop) {
      backdrop.onclick = () => {
        setSidebarCollapsed(true);
      };
    }
  }

  // ── 4. CSRF, toasts and small UI helpers (shared with users.js) ─────────────
  async function csrfToken() {
    const response = await nativeFetch('/api/auth/csrf', { credentials: 'same-origin', cache: 'no-store' });
    const data = await response.json().catch(() => ({}));
    return data.csrf_token || '';
  }

  function toast(message, kind) {
    let host = document.querySelector('.ui-toasts');
    if (!host) {
      host = document.createElement('div');
      host.className = 'ui-toasts';
      host.setAttribute('aria-live', 'polite');
      document.body.appendChild(host);
    }
    const item = document.createElement('div');
    item.className = 'ui-toast ' + (kind || 'info');
    item.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    const text = document.createElement('div');
    text.textContent = message;
    item.appendChild(text);
    host.appendChild(item);
    setTimeout(() => item.remove(), kind === 'error' ? 7000 : 4500);
  }

  function initials(name) {
    const parts = String(name || '?').trim().split(/[\s._-]+/).filter(Boolean);
    const letters = parts.length > 1 ? parts[0][0] + parts[1][0] : String(parts[0] || '?').slice(0, 2);
    return letters.toUpperCase();
  }

  function svgIcon(path, size) {
    const s = size || 16;
    return '<svg width="' + s + '" height="' + s + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' + path + '</svg>';
  }

  // ── 5. Permissions: sidebar filtering ───────────────────────────────────────
  const NAV_PERMISSIONS = {
    '/configuration': 'settings.manage',
    '/swift-configuration': 'settings.manage',
    '/system-configuration': ['settings.manage', 'sftp.operate'],
    '/mt-screening': 'screening.run',
    '/high-risk': 'risk.view',
    '/bic-directory': 'bic.view',
    '/case-result': 'cases.view',
    '/reports': 'reports.view',
    '/users': 'admin'
  };

  const USERS_ICON = '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>';

  function ensureUsersLink(nav) {
    if (nav.querySelector('a.btn[href="/users"]')) return;
    const link = document.createElement('a');
    link.className = 'btn btn-outline-secondary btn-sm';
    link.href = '/users';
    link.innerHTML = svgIcon(USERS_ICON).replace('<svg ', '<svg class="nav-btn-icon" ') + ' Users &amp; Permissions';
    const anchor = nav.querySelector('[data-logout]');
    if (anchor) nav.insertBefore(link, anchor); else nav.appendChild(link);
  }

  // Elements marked data-requires="<permission>" (including ones rendered later)
  // are hidden for users without that permission. The server enforces it too.
  function hideUnpermittedActions(me) {
    if (me.is_admin) return;
    const granted = new Set(me.permissions || []);
    const missing = ALL_ACTION_PERMISSIONS.filter(p => !granted.has(p));
    if (!missing.length) return;
    const style = document.createElement('style');
    style.textContent = missing.map(p => '[data-requires="' + p + '"]').join(',') + '{display:none !important}';
    document.head.appendChild(style);
  }
  const ALL_ACTION_PERMISSIONS = ['cases.decide', 'risk.manage', 'settings.manage', 'sftp.operate'];

  function applyPermissions(me) {
    hideUnpermittedActions(me);
    const nav = document.querySelector('.navbar .d-flex');
    if (!nav) return;
    const granted = new Set(me.permissions || []);
    if (me.is_admin) ensureUsersLink(nav);

    nav.querySelectorAll('a.btn[href]').forEach(link => {
      const href = (link.getAttribute('href') || '').replace(/\/$/, '');
      const required = NAV_PERMISSIONS[href];
      if (!required) return;
      const needs = Array.isArray(required) ? required : [required];
      const allowed = me.is_admin || (required !== 'admin' && needs.some(permission => granted.has(permission)));
      link.classList.toggle('d-none', !allowed);
    });

    // Hide a section heading when every link under it is hidden.
    const children = Array.from(nav.children);
    children.forEach((child, index) => {
      if (!child.classList.contains('sidebar-section-heading')) return;
      let visible = false;
      for (let i = index + 1; i < children.length; i++) {
        const next = children[i];
        if (next.classList.contains('sidebar-section-heading')) break;
        if (!next.classList.contains('d-none')) { visible = true; break; }
      }
      child.classList.toggle('d-none', !visible);
    });

    const brand = document.querySelector('.navbar .navbar-brand');
    if (brand) brand.setAttribute('href', '/');
  }

  // ── 6. Signed-in account card & password change ─────────────────────────────
  function renderAccountCard(me) {
    const footer = document.querySelector('.sidebar-theme-toggle');
    if (!footer || footer.querySelector('.sidebar-account')) return;
    const card = document.createElement('div');
    card.className = 'sidebar-account';
    const avatar = document.createElement('span');
    avatar.className = 'sidebar-avatar';
    avatar.textContent = initials(me.display_name || me.username);
    const text = document.createElement('div');
    text.className = 'sidebar-account-text';
    const name = document.createElement('div');
    name.className = 'sidebar-account-name';
    name.textContent = me.display_name || me.username;
    name.title = me.username;
    const role = document.createElement('div');
    role.className = 'sidebar-account-role';
    role.textContent = me.is_admin ? 'Administrator' : 'Standard user';
    text.append(name, role);
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'sidebar-account-btn';
    button.title = 'Change password';
    button.setAttribute('aria-label', 'Change password');
    button.innerHTML = svgIcon('<rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>', 15);
    button.onclick = openPasswordModal;
    card.append(avatar, text, button);
    footer.insertBefore(card, footer.firstChild);
  }

  function buildPasswordModal() {
    const overlay = document.createElement('div');
    overlay.className = 'ui-overlay';
    overlay.id = 'password-overlay';
    const modal = document.createElement('div');
    modal.className = 'ui-modal';
    modal.id = 'password-modal';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-labelledby', 'password-modal-title');
    modal.innerHTML =
      '<form id="password-form" novalidate>' +
      '<div class="ui-modal-head"><div><h2 id="password-modal-title">Change password</h2>' +
      '<p>You will be signed out on every device afterwards.</p></div>' +
      '<button type="button" class="ui-close" data-close aria-label="Close">' + svgIcon('<path d="M18 6 6 18"/><path d="m6 6 12 12"/>', 15) + '</button></div>' +
      '<div class="ui-modal-body">' +
      '<div class="alert alert-danger d-none" id="password-error" role="alert"></div>' +
      '<div class="mb-3"><label class="form-label" for="pw-current">Current password</label>' +
      '<input class="form-control" id="pw-current" type="password" autocomplete="current-password" maxlength="256" required></div>' +
      '<div class="mb-3"><label class="form-label" for="pw-new">New password</label>' +
      '<input class="form-control" id="pw-new" type="password" autocomplete="new-password" minlength="8" maxlength="256" required>' +
      '<div class="form-text">At least 8 characters, including a letter and a number.</div></div>' +
      '<div><label class="form-label" for="pw-confirm">Confirm new password</label>' +
      '<input class="form-control" id="pw-confirm" type="password" autocomplete="new-password" maxlength="256" required></div>' +
      '</div>' +
      '<div class="ui-modal-foot"><button type="button" class="btn btn-outline-secondary" data-close>Cancel</button>' +
      '<button type="submit" class="btn btn-primary" id="pw-submit">Change password</button></div>' +
      '</form>';
    document.body.append(overlay, modal);
    overlay.onclick = closePasswordModal;
    modal.querySelectorAll('[data-close]').forEach(el => { el.onclick = closePasswordModal; });
    modal.querySelector('form').addEventListener('submit', submitPasswordChange);
  }

  function openPasswordModal() {
    if (!document.getElementById('password-modal')) buildPasswordModal();
    const form = document.getElementById('password-form');
    form.reset();
    document.getElementById('password-error').classList.add('d-none');
    document.getElementById('password-overlay').classList.add('open');
    document.getElementById('password-modal').classList.add('open');
    setTimeout(() => document.getElementById('pw-current').focus(), 50);
  }

  function closePasswordModal() {
    const overlay = document.getElementById('password-overlay');
    const modal = document.getElementById('password-modal');
    if (overlay) overlay.classList.remove('open');
    if (modal) modal.classList.remove('open');
  }

  async function submitPasswordChange(event) {
    event.preventDefault();
    const error = document.getElementById('password-error');
    const fail = (msg) => { error.textContent = msg; error.classList.remove('d-none'); };
    error.classList.add('d-none');
    const current = document.getElementById('pw-current').value;
    const next = document.getElementById('pw-new').value;
    const confirm = document.getElementById('pw-confirm').value;
    if (!current || !next) return fail('Fill in every field.');
    if (next.length < 8 || !/[A-Za-z]/.test(next) || !/\d/.test(next)) {
      return fail('The new password must be at least 8 characters and contain a letter and a number.');
    }
    if (next !== confirm) return fail('The new passwords do not match.');
    const button = document.getElementById('pw-submit');
    button.disabled = true;
    try {
      const response = await nativeFetch('/api/users/me/password', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': await csrfToken() },
        body: JSON.stringify({ current_password: current, new_password: next })
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        return fail(typeof data.detail === 'string' ? data.detail : 'The password could not be changed.');
      }
      window.location.href = '/login?reason=password';
    } catch (e) {
      fail('The server could not be reached.');
    } finally {
      button.disabled = false;
    }
  }

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') closePasswordModal();
  });

  // ── 6b. Sign out after inactivity ───────────────────────────────────────────
  // Timeout values come from config/app_config.json (session.idle_timeout_minutes,
  // session.idle_warning_seconds). Activity is shared across open tabs, and a
  // light ping tells the server the user is still active (at most once a minute).
  const ACTIVITY_KEY = 'swift_last_activity';
  const PING_INTERVAL_MS = 60000;
  const idle = { timeout: 0, warning: 0, last: Date.now(), lastPing: Date.now(), open: false, signingOut: false, timer: null };

  function sharedActivity() {
    try { const value = Number(localStorage.getItem(ACTIVITY_KEY)); return Number.isFinite(value) ? value : 0; }
    catch (e) { return 0; }
  }

  function pingServer(force) {
    const now = Date.now();
    if (!force && now - idle.lastPing < PING_INTERVAL_MS) return;
    idle.lastPing = now;
    nativeFetch('/api/auth/ping', { credentials: 'same-origin', cache: 'no-store' })
      .then(response => { if (response.status === 401) signOutForInactivity(true); })
      .catch(() => { /* offline: the next activity retries */ });
  }

  function markActivity(event) {
    if (!idle.timeout || idle.signingOut) return;
    // While the warning is showing, only a deliberate click or key press counts.
    if (idle.open && event && (event.type === 'mousemove' || event.type === 'scroll' || event.type === 'wheel')) return;
    const now = Date.now();
    if (now - idle.last < 1000 && !idle.open) return;
    idle.last = now;
    try { localStorage.setItem(ACTIVITY_KEY, String(now)); } catch (e) { /* storage blocked */ }
    if (idle.open) closeIdleWarning();
    pingServer(false);
  }

  function formatRemaining(ms) {
    const total = Math.max(0, Math.ceil(ms / 1000));
    return Math.floor(total / 60) + ':' + String(total % 60).padStart(2, '0');
  }

  function buildIdleWarning() {
    const overlay = document.createElement('div');
    overlay.className = 'ui-overlay';
    overlay.id = 'idle-overlay';
    const modal = document.createElement('div');
    modal.className = 'ui-modal';
    modal.id = 'idle-modal';
    modal.setAttribute('role', 'alertdialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-labelledby', 'idle-title');
    modal.setAttribute('aria-describedby', 'idle-text');
    modal.innerHTML =
      '<div class="ui-modal-head"><div><h2 id="idle-title">Are you still there?</h2>' +
      '<p id="idle-text">For security, you will be signed out in <strong id="idle-countdown">1:00</strong> because of inactivity.</p></div></div>' +
      '<div class="ui-modal-foot" style="padding-top:16px">' +
      '<button type="button" class="btn btn-outline-secondary" id="idle-signout">Sign out now</button>' +
      '<button type="button" class="btn btn-primary" id="idle-stay">Stay signed in</button></div>';
    document.body.append(overlay, modal);
    document.getElementById('idle-stay').onclick = () => { markActivity({ type: 'click' }); pingServer(true); };
    document.getElementById('idle-signout').onclick = () => performLogout();
  }

  function openIdleWarning(remaining) {
    if (!document.getElementById('idle-modal')) buildIdleWarning();
    document.getElementById('idle-countdown').textContent = formatRemaining(remaining);
    if (!idle.open) {
      idle.open = true;
      closePasswordModal();
      document.getElementById('idle-overlay').classList.add('open');
      document.getElementById('idle-modal').classList.add('open');
      document.getElementById('idle-stay').focus();
    }
  }

  function closeIdleWarning() {
    idle.open = false;
    const overlay = document.getElementById('idle-overlay');
    const modal = document.getElementById('idle-modal');
    if (overlay) overlay.classList.remove('open');
    if (modal) modal.classList.remove('open');
  }

  async function signOutForInactivity(alreadyEnded) {
    if (idle.signingOut) return;
    idle.signingOut = true;
    clearInterval(idle.timer);
    setTechView(false);
    if (!alreadyEnded) {
      try {
        await nativeFetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin',
                                                headers: { 'X-CSRF-Token': await csrfToken() } });
      } catch (e) { /* the server also ends idle sessions on its own */ }
    }
    window.location.href = loginUrl('idle');
  }

  function checkIdle() {
    if (!idle.timeout || idle.signingOut) return;
    idle.last = Math.max(idle.last, sharedActivity());
    const remaining = idle.timeout * 1000 - (Date.now() - idle.last);
    if (remaining <= 0) { signOutForInactivity(false); return; }
    if (idle.warning && remaining <= idle.warning * 1000) openIdleWarning(remaining);
    else if (idle.open) closeIdleWarning();
  }

  function startIdleTimer(me) {
    idle.timeout = Number(me.idle_timeout_seconds) || 0;
    idle.warning = Number(me.idle_warning_seconds) || 0;
    if (!idle.timeout || idle.timer) return;
    idle.last = Date.now();  // loading this page was activity
    try { localStorage.setItem(ACTIVITY_KEY, String(idle.last)); } catch (e) { /* storage blocked */ }
    ['mousedown', 'keydown', 'touchstart', 'wheel', 'scroll', 'click'].forEach(type =>
      window.addEventListener(type, markActivity, { capture: true, passive: true }));
    let lastMove = 0;
    window.addEventListener('mousemove', (event) => {
      const now = Date.now();
      if (now - lastMove > 5000) { lastMove = now; markActivity(event); }
    }, { passive: true });
    window.addEventListener('storage', (event) => {
      if (event.key === ACTIVITY_KEY) checkIdle();  // activity in another tab
    });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) checkIdle(); });
    idle.timer = setInterval(checkIdle, 1000);
  }

  // ── 7. Load the signed-in account ───────────────────────────────────────────
  async function loadAccount() {
    try {
      const response = await nativeFetch('/api/me', { credentials: 'same-origin', cache: 'no-store' });
      if (response.status === 401) {
        window.location.href = loginUrl('expired');
        return;
      }
      if (!response.ok) return;
      const me = await response.json();
      window.SwiftAccount = me;
      setTechView(me.is_admin || (me.permissions || []).includes('settings.manage'));
      applyPermissions(me);
      renderAccountCard(me);
      highlightActiveNav();
      startIdleTimer(me);
      document.dispatchEvent(new CustomEvent('swift:account', { detail: me }));
    } catch (e) {
      // Offline: leave the navigation as rendered.
    }
  }

  function showDeniedNotice() {
    const params = new URLSearchParams(window.location.search);
    if (!params.has('denied')) return;
    toast('You do not have permission to open ' + params.get('denied') + '. Ask an administrator for access.', 'warning');
    params.delete('denied');
    const query = params.toString();
    history.replaceState(null, '', window.location.pathname + (query ? '?' + query : '') + window.location.hash);
  }

  // ── 8. Unified Global Logout ────────────────────────────────────────────────
  async function performLogout() {
    setTechView(false);
    try {
      await nativeFetch('/api/auth/logout', {
        method: 'POST',
        headers: { 'X-CSRF-Token': await csrfToken() },
        credentials: 'same-origin'
      });
    } catch (e) {
      // Continue redirect even on network/token error
    }
    window.location.href = '/login?signed_out=1';
  }

  function bindLogoutButtons() {
    const selectors = ['#logout', '#request-logout', '#case-logout', '[data-logout]'];
    selectors.forEach(sel => {
      document.querySelectorAll(sel).forEach(btn => {
        btn.onclick = (e) => {
          e.preventDefault();
          performLogout();
        };
      });
    });
  }

  // Shared helpers for page scripts.
  window.SwiftUI = { csrfToken, toast, initials, svgIcon, techView, setDesign, designControl };

  // ── 9. Run Initializers ─────────────────────────────────────────────────────
  initTheme();

  // Design styles (styles.css [data-style]): completely different looks for the whole app.
  // Status colours (clear / hold / hit) keep their meaning in every style.
  const DESIGNS = [
    ['modern', 'Modern', 'Calm blue-gray, navy sidebar'],
    ['executive', 'Executive', 'Classic bank: serif, ivory, navy and gold'],
    ['glass', 'Glass', 'Frosted panels over a soft gradient'],
    ['bento', 'Bento', 'Bold rounded tiles and cards'],
    ['command', 'Command center', 'Dark console, monospace, dense'],
    ['minimal', 'Minimal', 'Swiss: no boxes, light sidebar'],
  ];
  const DESIGN_KEY = 'swift_style';

  function currentDesign() {
    const saved = localStorage.getItem(DESIGN_KEY);
    return DESIGNS.some(([id]) => id === saved) ? saved : 'modern';
  }

  function setDesign(id) {
    if (!DESIGNS.some(([key]) => key === id)) return;
    localStorage.setItem(DESIGN_KEY, id);
    document.documentElement.setAttribute('data-style', id);
    document.querySelectorAll('select[data-design-select]').forEach(select => { select.value = id; });
    document.querySelectorAll('[data-design-help]').forEach(help => {
      help.textContent = DESIGNS.find(([key]) => key === id)[2];
    });
    document.dispatchEvent(new CustomEvent('swift:design', { detail: id }));
  }

  // A labelled <select> for any container (sidebar, page headers).
  function designControl(label = 'Design style') {
    const wrap = document.createElement('label');
    wrap.className = 'design-picker';
    const text = document.createElement('span');
    text.className = 'design-picker__label';
    text.textContent = label;
    const select = document.createElement('select');
    select.className = 'form-select form-select-sm';
    select.dataset.designSelect = '';
    for (const [id, name] of DESIGNS) select.add(new Option(name, id));
    select.addEventListener('change', () => setDesign(select.value));
    const help = document.createElement('small');
    help.className = 'design-picker__help';
    help.dataset.designHelp = '';
    wrap.append(text, select, help);
    queueMicrotask(() => setDesign(currentDesign()));
    return wrap;
  }

  function addDesignPicker() {
    const box = document.querySelector('.sidebar-theme-toggle');
    if (!box || box.querySelector('[data-design-select]')) return;
    box.append(designControl());
  }

  // Skip link: lets keyboard users jump past the sidebar to the page content.
  function addSkipLink() {
    const main = document.getElementById('main');
    if (!main || document.querySelector('.ds-skip-link')) return;
    const link = document.createElement('a');
    link.className = 'ds-skip-link';
    link.href = '#main';
    link.textContent = 'Skip to main content';
    link.addEventListener('click', (event) => { event.preventDefault(); main.focus(); });
    document.body.prepend(link);
  }

  function onReady() {
    addSkipLink();
    addDesignPicker();
    initTheme();
    bindThemeButtons();
    highlightActiveNav();
    initSidebar();
    bindLogoutButtons();
    showDeniedNotice();
    loadAccount();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', onReady);
  } else {
    onReady();
  }

  // Company logo: the light-ink version on a dark sidebar, the navy version on a light one.
  // Decided from the sidebar's real background, so it follows every design style and theme.
  function fitLogo() {
    const logo = document.querySelector('.sidebar-logo');
    if (!logo) return;
    let node = logo.parentElement, rgb = null;
    while (node && !rgb) {
      const m = getComputedStyle(node).backgroundColor.match(/[\d.]+/g);
      if (m && (m[3] === undefined || Number(m[3]) > 0.5)) rgb = m.slice(0, 3).map(Number);
      node = node.parentElement;
    }
    const lum = rgb ? (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255 : 0;
    logo.classList.toggle('on-dark', lum < 0.5);
  }
  fitLogo();
  const logoWatch = new MutationObserver(() => requestAnimationFrame(fitLogo));
  for (const node of [document.documentElement, document.body]) {
    logoWatch.observe(node, { attributes: true, attributeFilter: ['data-theme', 'data-style', 'class'] });
  }
})();

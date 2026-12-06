// SWIFT Screening Connector - sign-in page
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const params = new URLSearchParams(window.location.search);
  let csrfToken = '';

  // ── Theme ──────────────────────────────────────────────────────────────────
  function applyTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    document.documentElement.setAttribute('data-bs-theme', theme);
    try { localStorage.setItem('swift_theme', theme); } catch (e) { /* storage blocked */ }
    document.querySelectorAll('[data-theme-btn]').forEach((btn) => {
      const active = btn.dataset.themeBtn === theme;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-checked', active ? 'true' : 'false');
    });
  }
  document.querySelectorAll('[data-theme-btn]').forEach((btn) => {
    btn.addEventListener('click', () => applyTheme(btn.dataset.themeBtn));
  });
  applyTheme(document.documentElement.getAttribute('data-theme') || 'light');

  // ── Helpers ────────────────────────────────────────────────────────────────
  // Only same-site paths are accepted as a post-login destination.
  function safeNext(value) {
    if (!value || typeof value !== 'string') return null;
    if (!value.startsWith('/') || value.startsWith('//') || value.includes('\\')) return null;
    if (value.startsWith('/login') || value.startsWith('/api/')) return null;
    return value;
  }

  function show(id, text) {
    const box = $(id);
    $(id + '-text').textContent = text;
    box.classList.remove('d-none');
  }
  function hide(id) { $(id).classList.add('d-none'); }

  function setBusy(busy) {
    const button = $('login-submit');
    button.disabled = busy;
    button.innerHTML = busy
      ? '<span class="spinner" aria-hidden="true"></span><span>Signing in…</span>'
      : '<span>Sign in</span>';
  }

  async function fetchCsrf() {
    const response = await fetch('/api/auth/csrf', { credentials: 'same-origin', cache: 'no-store' });
    const data = await response.json();
    csrfToken = data.csrf_token || '';
  }

  function showNoAccess(name) {
    $('noaccess-user').textContent = name || 'this account';
    $('signin-view').classList.add('d-none');
    $('noaccess-view').classList.remove('d-none');
  }

  function goTo(landing) {
    window.location.replace(safeNext(params.get('next')) || landing || '/');
  }

  // ── Initial state ──────────────────────────────────────────────────────────
  async function init() {
    // A new sign-in starts in the non-technical view until the account is known.
    try { localStorage.removeItem('swift_tech_view'); } catch (e) { /* storage blocked */ }
    if (params.get('signed_out') === '1') show('login-info', 'You have been signed out.');
    if (params.get('reason') === 'expired') show('login-error', 'Your session has expired. Please sign in again.');
    if (params.get('reason') === 'idle') show('login-info', 'You were signed out because there was no activity for a while. Please sign in again.');
    if (params.get('reason') === 'password') show('login-info', 'Password changed. Sign in with your new password.');
    if (params.get('reason') === 'replaced') show('login-error', 'You were signed out because your account signed in on another computer. If that was not you, sign in and change your password.');
    if (params.get('reason') === 'admin') show('login-info', 'An administrator signed you out. Please sign in again.');

    try {
      const status = await (await fetch('/api/auth/status', { credentials: 'same-origin', cache: 'no-store' })).json();
      if (status.authenticated) {
        if (status.landing_page && params.get('reason') !== 'no-access') {
          goTo(status.landing_page);
          return;
        }
        if (!status.landing_page) {
          showNoAccess(status.display_name || status.username);
        }
      }
      if (status.store_degraded && status.store_degraded_reason) {
        show('degraded', status.store_degraded_reason);
      }
    } catch (e) {
      show('login-error', 'The server could not be reached. Check that the connector is running.');
    }
    try { await fetchCsrf(); } catch (e) { /* retried on submit */ }
  }

  // ── Sign in ────────────────────────────────────────────────────────────────
  async function submitLogin(username, password, retried) {
    const response = await fetch('/api/auth/login', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken, 'X-UI-Action': 'login' },
      body: JSON.stringify({ username, password })
    });
    if (response.status === 403 && !retried) {
      // CSRF cookie expired while the page was open: refresh it once.
      await fetchCsrf();
      return submitLogin(username, password, true);
    }
    let data = {};
    try { data = await response.json(); } catch (e) { /* empty body */ }
    return { response, data };
  }

  $('login-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    hide('login-error');
    hide('login-info');
    const username = $('username').value.trim();
    const password = $('password').value;
    if (!username || !password) {
      show('login-error', 'Enter your username and password.');
      (username ? $('password') : $('username')).focus();
      return;
    }
    setBusy(true);
    try {
      if (!csrfToken) await fetchCsrf();
      const { response, data } = await submitLogin(username, password, false);
      if (response.ok) {
        if (!data.landing_page) {
          showNoAccess((data.user && (data.user.display_name || data.user.username)) || username);
          return;
        }
        goTo(data.landing_page);
        return;
      }
      const detail = typeof data.detail === 'string' ? data.detail : null;
      if (response.status === 422) show('login-error', 'Enter a valid username and password.');
      else show('login-error', detail || 'Sign-in failed. Please try again.');
      $('password').value = '';
      $('password').focus();
    } catch (e) {
      show('login-error', 'The server could not be reached. Check your connection and try again.');
    } finally {
      setBusy(false);
    }
  });

  // ── Small conveniences ─────────────────────────────────────────────────────
  $('toggle-password').addEventListener('click', () => {
    const input = $('password');
    const reveal = input.type === 'password';
    input.type = reveal ? 'text' : 'password';
    $('toggle-password').setAttribute('aria-pressed', reveal ? 'true' : 'false');
    $('toggle-password').setAttribute('aria-label', reveal ? 'Hide password' : 'Show password');
    $('eye-open').classList.toggle('d-none', reveal);
    $('eye-closed').classList.toggle('d-none', !reveal);
    input.focus();
  });

  $('password').addEventListener('keyup', (event) => {
    if (event.getModifierState) $('caps-hint').classList.toggle('d-none', !event.getModifierState('CapsLock'));
  });

  $('noaccess-signout').addEventListener('click', async () => {
    try {
      if (!csrfToken) await fetchCsrf();
      await fetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': csrfToken } });
    } catch (e) { /* ignore */ }
    window.location.replace('/login?signed_out=1');
  });

  init();
})();

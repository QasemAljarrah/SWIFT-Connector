// SWIFT Screening Connector - Users & permissions
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const ui = window.SwiftUI;

  const state = {
    users: [],
    catalog: [],
    defaults: [],
    currentUserId: null,
    filter: 'all',
    search: '',
    editing: null,      // user object being edited, or null when creating
    role: 'user',
    permissions: new Set(),
    areas: [],
    presets: [],
    sessions: []
  };

  const EVENT_LABELS = {
    LOGIN_SUCCESS: 'Signed in',
    LOGIN_FAILED: 'Failed sign-in',
    LOGIN_BLOCKED: 'Blocked sign-in',
    USER_CREATED: 'User created',
    USER_UPDATED: 'User updated',
    USER_DEACTIVATED: 'User deactivated',
    PASSWORD_CHANGED: 'Password changed',
    ADMIN_SEEDED: 'Administrator created',
    SESSION_REPLACED: 'Signed in elsewhere'
  };

  // ── API ────────────────────────────────────────────────────────────────────
  async function api(path, options) {
    const opts = Object.assign({ credentials: 'same-origin', cache: 'no-store' }, options || {});
    opts.headers = Object.assign({}, opts.headers || {});
    if (opts.method && opts.method !== 'GET') {
      opts.headers['X-CSRF-Token'] = await ui.csrfToken();
      if (opts.body && typeof opts.body !== 'string') {
        opts.headers['Content-Type'] = 'application/json';
        opts.body = JSON.stringify(opts.body);
      }
    }
    const response = await fetch(path, opts);
    let data = {};
    try { data = await response.json(); } catch (e) { /* empty */ }
    if (!response.ok) {
      let message = 'Request failed (' + response.status + ').';
      if (typeof data.detail === 'string') message = data.detail;
      else if (Array.isArray(data.detail) && data.detail.length) message = validationMessage(data.detail[0]);
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function validationMessage(item) {
    const field = (item.loc || []).slice(-1)[0];
    const names = { username: 'Username', password: 'Password', email: 'Email', display_name: 'Full name' };
    if (field === 'username' && /pattern/i.test(item.type || item.msg || '')) {
      return 'Username may only contain letters, numbers, dot, dash or underscore.';
    }
    return (names[field] ? names[field] + ': ' : '') + (item.msg || 'Invalid value.');
  }

  // ── Formatting ─────────────────────────────────────────────────────────────
  function formatDate(value) {
    if (!value) return '—';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '—';
    return date.toLocaleString(undefined, { year: 'numeric', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit' });
  }

  function relative(value) {
    if (!value) return 'Never';
    const date = new Date(value);
    const seconds = (Date.now() - date.getTime()) / 1000;
    if (seconds < 60) return 'Just now';
    if (seconds < 3600) return Math.floor(seconds / 60) + ' min ago';
    if (seconds < 86400) return Math.floor(seconds / 3600) + ' h ago';
    if (seconds < 86400 * 7) return Math.floor(seconds / 86400) + ' d ago';
    return formatDate(value);
  }

  function isLocked(user) {
    return user.locked_until && new Date(user.locked_until).getTime() > Date.now();
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  // ── Users table ────────────────────────────────────────────────────────────
  function visibleUsers() {
    const term = state.search.trim().toLowerCase();
    return state.users.filter((user) => {
      if (state.filter === 'admin' && user.role !== 'admin') return false;
      if (state.filter === 'user' && user.role !== 'user') return false;
      if (state.filter === 'inactive' && user.is_active) return false;
      if (!term) return true;
      return [user.username, user.display_name, user.email].some((v) => (v || '').toLowerCase().includes(term));
    });
  }

  function renderStats() {
    $('stat-total').textContent = state.users.length;
    $('stat-admins').textContent = state.users.filter((u) => u.role === 'admin' && u.is_active).length;
    $('stat-users').textContent = state.users.filter((u) => u.role === 'user' && u.is_active).length;
    $('stat-inactive').textContent = state.users.filter((u) => !u.is_active).length;
  }

  function renderUsers() {
    renderStats();
    const body = $('user-rows');
    body.replaceChildren();
    const rows = visibleUsers();
    if (!rows.length) {
      const tr = el('tr');
      const td = el('td', 'um-empty', state.users.length ? 'No users match this filter.' : 'No users yet.');
      td.colSpan = 5;
      tr.appendChild(td);
      body.appendChild(tr);
      return;
    }
    rows.forEach((user) => {
      const tr = el('tr');
      tr.tabIndex = 0;
      tr.dataset.userId = user.user_id;
      if (state.editing && state.editing.user_id === user.user_id) tr.classList.add('selected');

      const who = el('td');
      const box = el('div', 'um-user');
      const avatar = ui.paintAvatar(el('span', 'sidebar-avatar'), user.display_name || user.username, user.username);
      const text = el('div');
      const name = el('div', 'um-user-name', user.display_name || user.username);
      if (user.user_id === state.currentUserId) {
        const you = el('span', 'text-muted fw-normal', ' (you)');
        name.appendChild(you);
      }
      const sub = el('div', 'um-user-sub', user.username + (user.email ? ' · ' + user.email : ''));
      text.append(name, sub);
      box.append(avatar, text);
      who.appendChild(box);

      const role = el('td');
      role.appendChild(el('span', 'role-badge ' + user.role, user.role === 'admin' ? 'Administrator' : 'Standard user'));

      const access = el('td', 'um-hide-sm');
      const preset = user.role === 'admin' ? null : matchingPreset(user.permissions || []);
      access.appendChild(el('span', 'um-perm-count' + (preset ? ' um-profile' : ''),
        user.role === 'admin' ? 'Full access' : preset ? preset.label : 'Custom access'));
      access.appendChild(el('span', 'um-format-badge', formatLabel(user.permissions || [])));

      const status = el('td');
      if (!user.is_active) status.appendChild(el('span', 'status-badge inactive', 'Inactive'));
      else if (isLocked(user)) status.appendChild(el('span', 'status-badge locked', 'Locked'));
      else status.appendChild(el('span', 'status-badge active', 'Active'));
      // Signed in now (one session per user): where from, and an administrator can end it.
      const online = state.sessions.find((item) => item.user_id === user.user_id);
      if (online) {
        const badge = el('span', 'um-online', 'Signed in');
        badge.title = (online.ip_address ? 'From ' + online.ip_address + '. ' : '') +
          (online.last_activity ? 'Last active ' + relative(new Date(online.last_activity * 1000).toISOString()) : '');
        status.appendChild(badge);
        if (user.user_id !== state.currentUserId) {
          const out = el('button', 'btn btn-link btn-sm um-signout', 'Sign out');
          out.type = 'button';
          out.addEventListener('click', async (event) => {
            event.stopPropagation();
            if (!window.confirm('Sign ' + (user.display_name || user.username) + ' out now?')) return;
            try {
              await api('/api/users/' + user.user_id + '/sign-out', { method: 'POST' });
              await loadUsers();
            } catch (error) { window.alert(error.message); }
          });
          status.appendChild(out);
        }
      }

      const last = el('td', 'um-hide-sm text-muted', relative(user.last_login_at));
      if (user.last_login_at) last.title = formatDate(user.last_login_at);

      tr.append(who, role, access, status, last);
      tr.addEventListener('click', () => openDrawer(user));
      tr.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); openDrawer(user); }
      });
      body.appendChild(tr);
    });
  }

  // ── Activity ───────────────────────────────────────────────────────────────
  async function loadEvents() {
    const body = $('event-rows');
    try {
      const data = await api('/api/users/events');
      const names = new Map(state.users.map((u) => [u.user_id, u.username]));
      body.replaceChildren();
      if (!data.events || !data.events.length) {
        const tr = el('tr');
        const td = el('td', 'um-empty', 'No account activity recorded yet.');
        td.colSpan = 5;
        tr.appendChild(td);
        body.appendChild(tr);
        return;
      }
      data.events.forEach((event) => {
        const tr = el('tr');
        tr.style.cursor = 'default';
        const kind = event.success ? 'active' : 'inactive';
        const label = el('span', 'status-badge ' + kind, EVENT_LABELS[event.event_type] || event.event_type);
        const eventCell = el('td');
        eventCell.appendChild(label);
        tr.append(
          el('td', 'text-muted', formatDate(event.created_at)),
          el('td', 'fw-semibold', event.username || names.get(event.user_id) || '—'),
          eventCell,
          el('td', 'um-hide-sm text-muted', event.detail || ''),
          el('td', 'um-hide-sm text-muted font-monospace', event.ip_address || '—')
        );
        body.appendChild(tr);
      });
    } catch (error) {
      body.replaceChildren();
      const tr = el('tr');
      const td = el('td', 'um-empty', 'Activity could not be loaded: ' + error.message);
      td.colSpan = 5;
      tr.appendChild(td);
      body.appendChild(tr);
    }
  }

  // ── Permission checklist ───────────────────────────────────────────────────
  // ── Access editor: profile, access by area, message formats, summary ──────
  // Areas, levels and profiles come from the server (/api/permissions), so the page and the
  // server checks always agree. state.permissions stays the single source of truth.
  const FORMATS = [['MT only', ['format.mt']], ['MX only', ['format.mx']], ['MT and MX', ['format.mt', 'format.mx']]];
  const isFormat = (perm) => perm.kind === 'format';
  const formatKeys = ['format.mt', 'format.mx'];
  function formatLabel(permissions) {
    const mt = permissions.includes('format.mt'), mx = permissions.includes('format.mx');
    return mt && !mx ? 'MT only' : mx && !mt ? 'MX only' : 'MT and MX';
  }
  const sameSet = (a, b) => a.size === b.size && [...a].every((key) => b.has(key));

  /** The profile whose permissions match exactly, or null ("Custom"). */
  function matchingPreset(permissions) {
    const granted = new Set(permissions);
    if (!granted.has('format.mt') && !granted.has('format.mx')) formatKeys.forEach((key) => granted.add(key));
    return state.presets.find((preset) => {
      const wanted = new Set(preset.permissions);
      // A profile matches whatever message formats the user has.
      formatKeys.forEach((key) => { wanted.delete(key); });
      const mine = new Set([...granted].filter((key) => !formatKeys.includes(key)));
      return sameSet(wanted, mine);
    }) || null;
  }

  /** The highest level of an area that the user fully has. */
  function areaLevel(area) {
    let current = area.levels[0][0];
    area.levels.forEach(([id, , perms]) => { if (perms.every((key) => state.permissions.has(key))) current = id; });
    return current;
  }

  function setAreaLevel(area, levelId) {
    area.levels.forEach(([, , perms]) => perms.forEach((key) => state.permissions.delete(key)));
    const level = area.levels.find(([id]) => id === levelId);
    level[2].forEach((key) => state.permissions.add(key));
    renderPermissions();
    document.querySelector(`[data-area="${area.id}"] input:checked`)?.focus();
  }

  function applyPreset(preset) {
    const formats = formatKeys.filter((key) => state.permissions.has(key));
    state.permissions = new Set(preset.permissions.filter((key) => !formatKeys.includes(key)));
    (formats.length ? formats : formatKeys).forEach((key) => state.permissions.add(key));
    renderPermissions();
    document.querySelector(`.um-preset[data-preset="${preset.id}"]`)?.focus();
  }

  function radioGroup(name, label, options, current, onChange, disabled) {
    const group = el('div', 'um-seg');
    group.setAttribute('role', 'radiogroup');
    group.setAttribute('aria-label', label);
    options.forEach(([value, text]) => {
      const option = el('label', 'um-seg-option' + (value === current ? ' checked' : '') + (disabled ? ' disabled' : ''));
      const input = el('input');
      input.type = 'radio';
      input.name = name;
      input.value = value;
      input.checked = value === current;
      input.disabled = disabled;
      input.addEventListener('change', () => onChange(value));
      option.append(input, el('span', '', text));
      group.appendChild(option);
    });
    return group;
  }

  function summaryLines(isAdmin) {
    if (isAdmin) return ['Everything in the connector, including managing users.'];
    const lines = [];
    state.areas.forEach((area) => {
      const level = areaLevel(area);
      if (level === 'none') return;
      const text = area.levels.find(([id]) => id === level)[1];
      lines.push(`${area.label}: ${text.toLowerCase()}`);
    });
    if (!lines.length) lines.push('Nothing yet: choose a profile or an access level below.');
    return lines;
  }

  function renderPermissions() {
    const host = $('permission-list');
    host.replaceChildren();
    const isAdmin = state.role === 'admin';
    $('admin-perm-note').classList.toggle('d-none', !isAdmin);
    if (!state.areas.length) return;

    // 1. Profile
    if (!isAdmin) {
      const presetBox = el('section', 'um-block');
      presetBox.appendChild(el('h4', 'um-block-title', 'Start from a profile'));
      const grid = el('div', 'um-presets');
      const current = matchingPreset([...state.permissions]);
      state.presets.forEach((preset) => {
        const card = el('button', 'um-preset' + (current && current.id === preset.id ? ' active' : ''));
        card.type = 'button';
        card.dataset.preset = preset.id;
        card.setAttribute('aria-pressed', String(Boolean(current && current.id === preset.id)));
        card.append(el('strong', '', preset.label), el('span', '', preset.description));
        card.addEventListener('click', () => applyPreset(preset));
        grid.appendChild(card);
      });
      const custom = el('div', 'um-preset um-preset-custom' + (current ? '' : ' active'));
      custom.append(el('strong', '', 'Custom'), el('span', '', current ? 'Change any area below.' : 'Set area by area below.'));
      grid.appendChild(custom);
      presetBox.appendChild(grid);
      host.appendChild(presetBox);
    }

    // 2. Access by area
    const areaBox = el('section', 'um-block');
    areaBox.appendChild(el('h4', 'um-block-title', 'Access by area'));
    const table = el('div', 'um-areas');
    state.areas.forEach((area) => {
      const row = el('div', 'um-area');
      row.dataset.area = area.id;
      const text = el('div', 'um-area-text');
      text.append(el('strong', '', area.label), el('span', '', area.description));
      const level = isAdmin ? area.levels[area.levels.length - 1][0] : areaLevel(area);
      row.append(text, radioGroup('area-' + area.id, area.label + ' access',
        area.levels.map(([id, label]) => [id, label]), level, (value) => setAreaLevel(area, value), isAdmin));
      row.classList.toggle('is-none', level === 'none');
      table.appendChild(row);
    });
    areaBox.appendChild(table);
    host.appendChild(areaBox);

    // 3. Message formats
    const formatBox = el('section', 'um-block');
    formatBox.appendChild(el('h4', 'um-block-title', 'Message formats'));
    const currentFormat = formatLabel([...state.permissions]);
    formatBox.appendChild(radioGroup('perm-format', 'Message formats', FORMATS.map(([label]) => [label, label]), currentFormat, (value) => {
      formatKeys.forEach((key) => state.permissions.delete(key));
      FORMATS.find(([label]) => label === value)[1].forEach((key) => state.permissions.add(key));
      renderPermissions();
      document.querySelector('[name="perm-format"]:checked')?.focus();
    }, false));
    host.appendChild(formatBox);

    // 4. Summary
    const summary = el('section', 'um-summary');
    summary.setAttribute('aria-live', 'polite');
    summary.appendChild(el('h4', 'um-block-title', 'This user can'));
    const list = el('ul');
    summaryLines(isAdmin).forEach((line) => list.appendChild(el('li', '', line)));
    list.appendChild(el('li', 'um-summary-format', 'Messages: ' + currentFormat));
    summary.appendChild(list);
    host.appendChild(summary);
  }

  function setRole(role) {
    state.role = role;
    document.querySelectorAll('.role-option').forEach((btn) => {
      const active = btn.dataset.role === role;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-checked', active ? 'true' : 'false');
    });
    renderPermissions();
  }

  // ── Drawer ─────────────────────────────────────────────────────────────────
  function openDrawer(user) {
    state.editing = user || null;
    const creating = !user;
    const self = user && user.user_id === state.currentUserId;
    $('form-error').classList.add('d-none');
    $('user-form').reset();

    $('drawer-title').textContent = creating ? 'New user' : (user.display_name || user.username);
    $('drawer-subtitle').textContent = creating
      ? 'Create an account and choose what it can access.'
      : '@' + user.username + (self ? ' · this is your account' : '');
    $('save-user').textContent = creating ? 'Create user' : 'Save changes';

    $('f-username').value = creating ? '' : user.username;
    $('f-username').readOnly = !creating;
    $('username-help').textContent = creating ? 'Letters, numbers, dot, dash or underscore.' : 'Usernames cannot be changed.';
    $('f-display').value = creating ? '' : (user.display_name || '');
    $('f-email').value = creating ? '' : (user.email || '');

    state.permissions = new Set(creating ? state.defaults : (user.permissions || []));
    document.querySelectorAll('.role-option').forEach((btn) => { btn.disabled = Boolean(self); });
    $('role-help').textContent = self ? 'You cannot change your own role.' : '';
    setRole(creating ? 'user' : user.role);

    $('password-title').textContent = creating ? 'Password' : 'Reset password';
    $('password-label').textContent = creating ? 'Password' : 'New password';
    $('password-help').textContent = creating
      ? 'At least 8 characters, with upper- and lower-case letters and a number. Share it with the user securely.'
      : 'Leave blank to keep the current password. Resetting also unlocks a locked account.';

    $('status-section').classList.toggle('d-none', creating);
    $('f-active').checked = creating ? true : user.is_active;
    $('f-active').disabled = Boolean(self);
    $('active-help').textContent = self
      ? 'You cannot deactivate your own account.'
      : 'Inactive accounts cannot sign in and are signed out immediately.';

    $('drawer-meta').textContent = creating ? '' : 'Created ' + formatDate(user.created_at);

    $('drawer-overlay').classList.add('open');
    $('user-drawer').classList.add('open');
    $('user-drawer').setAttribute('aria-hidden', 'false');
    renderUsers();
    setTimeout(() => (creating ? $('f-username') : $('f-display')).focus(), 60);
  }

  function closeDrawer() {
    state.editing = null;
    $('drawer-overlay').classList.remove('open');
    $('user-drawer').classList.remove('open');
    $('user-drawer').setAttribute('aria-hidden', 'true');
    renderUsers();
  }

  function formError(message) {
    const box = $('form-error');
    box.textContent = message;
    box.classList.remove('d-none');
    $('user-drawer').querySelector('.ui-drawer-body').scrollTop = 0;
  }

  async function saveUser(event) {
    event.preventDefault();
    $('form-error').classList.add('d-none');
    const creating = !state.editing;
    const username = $('f-username').value.trim();
    const displayName = $('f-display').value.trim();
    const email = $('f-email').value.trim();
    const password = $('f-password').value;
    const confirm = $('f-password2').value;

    if (creating) {
      if (username.length < 3) return formError('The username must be at least 3 characters.');
      if (!/^[A-Za-z0-9._-]+$/.test(username)) return formError('Username may only contain letters, numbers, dot, dash or underscore.');
      if (!password) return formError('Set an initial password for the new user.');
    }
    if (email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return formError('Enter a valid email address or leave it blank.');
    if (password || confirm) {
      if (password.length < 8 || !/[A-Z]/.test(password) || !/[a-z]/.test(password) || !/\d/.test(password)) {
        return formError('The password must be at least 8 characters with upper- and lower-case letters and a number.');
      }
      if (password !== confirm) return formError('The passwords do not match.');
    }
    if (state.role === 'user' && ![...state.permissions].some((key) => !formatKeys.includes(key))) {
      if (!window.confirm('This user has no permissions and will not be able to open any page. Continue?')) return;
    }

    const permissions = state.catalog.map((p) => p.key).filter((key) => state.permissions.has(key));
    const button = $('save-user');
    button.disabled = true;
    try {
      if (creating) {
        await api('/api/users', {
          method: 'POST',
          body: { username, password, display_name: displayName, email: email || null, role: state.role, permissions }
        });
        ui.toast('User “' + username + '” created.', 'success');
      } else {
        const user = state.editing;
        const self = user.user_id === state.currentUserId;
        const payload = { display_name: displayName, email };
        if (!self) {
          payload.role = state.role;
          payload.is_active = $('f-active').checked;
        }
        // Administrators: only the message formats matter, but the list is kept as chosen.
        payload.permissions = permissions;
        if (password) payload.password = password;
        await api('/api/users/' + user.user_id, { method: 'PATCH', body: payload });
        ui.toast('Changes to “' + user.username + '” saved.', 'success');
      }
      closeDrawer();
      await loadUsers();
      loadEvents();
    } catch (error) {
      formError(error.message);
    } finally {
      button.disabled = false;
    }
  }

  // ── Load ───────────────────────────────────────────────────────────────────
  async function loadUsers() {
    try { state.sessions = (await api('/api/users/sessions')).sessions || []; } catch (_) { state.sessions = []; }
    const data = await api('/api/users');
    state.users = data.users || [];
    state.currentUserId = data.current_user_id;
    const degraded = $('degraded-alert');
    if (data.degraded) {
      degraded.textContent = (data.degraded_reason || 'The user database is unavailable.') +
        ' Users cannot be created or changed until PostgreSQL is reachable.';
      degraded.classList.remove('d-none');
      $('new-user').disabled = true;
    } else {
      degraded.classList.add('d-none');
      $('new-user').disabled = false;
    }
    renderUsers();
  }

  // ── Session security (sign-out after inactivity, maximum session length) ────
  async function loadSecurity() {
    const form = $('sec-form');
    if (!form) return;
    try {
      const value = await api('/api/security-settings');
      $('sec-idle').value = value.idle_timeout_minutes;
      $('sec-warning').value = value.idle_warning_seconds;
      $('sec-max').value = value.session_max_hours;
      $('sec-updated').textContent = value.updated_at
        ? 'Changed ' + relative(value.updated_at) + (value.updated_by ? ' by ' + value.updated_by : '') : 'Default settings';
    } catch (error) {
      $('sec-msg').textContent = 'Could not load: ' + error.message;
    }
  }

  async function saveSecurity(event) {
    event.preventDefault();
    const msg = $('sec-msg');
    const body = { idle_timeout_minutes: Number($('sec-idle').value), idle_warning_seconds: Number($('sec-warning').value),
                   session_max_hours: Number($('sec-max').value) };
    $('sec-save').disabled = true;
    msg.className = 'small';
    msg.textContent = 'Saving…';
    try {
      await api('/api/security-settings', { method: 'PUT', body });
      msg.className = 'small text-success';
      msg.textContent = 'Saved. It applies to every user from their next action.';
      await loadSecurity();
    } catch (error) {
      msg.className = 'small text-danger';
      msg.textContent = error.message;
    } finally {
      $('sec-save').disabled = false;
    }
  }

  async function init() {
    if ($('sec-form')) { $('sec-form').addEventListener('submit', saveSecurity); loadSecurity(); }
    try {
      const catalog = await api('/api/permissions');
      state.catalog = catalog.permissions || [];
      state.defaults = catalog.default_user_permissions || [];
      state.areas = catalog.areas || [];
      state.presets = catalog.presets || [];
      await loadUsers();
    } catch (error) {
      const body = $('user-rows');
      body.replaceChildren();
      const tr = el('tr');
      const td = el('td', 'um-empty', 'Users could not be loaded: ' + error.message);
      td.colSpan = 5;
      tr.appendChild(td);
      body.appendChild(tr);
    }
    loadEvents();
  }

  // ── Events ─────────────────────────────────────────────────────────────────
  $('new-user').addEventListener('click', () => openDrawer(null));
  $('user-form').addEventListener('submit', saveUser);
  $('drawer-overlay').addEventListener('click', closeDrawer);
  document.querySelectorAll('[data-close-drawer]').forEach((btn) => btn.addEventListener('click', closeDrawer));
  document.querySelectorAll('.role-option').forEach((btn) => btn.addEventListener('click', () => setRole(btn.dataset.role)));
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && $('user-drawer').classList.contains('open')) closeDrawer();
  });
  $('user-search').addEventListener('input', (event) => { state.search = event.target.value; renderUsers(); });
  document.querySelectorAll('[data-filter]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.filter = btn.dataset.filter;
      document.querySelectorAll('[data-filter]').forEach((b) => {
        b.classList.toggle('active', b === btn);
        b.setAttribute('aria-selected', b === btn ? 'true' : 'false');
      });
      renderUsers();
    });
  });
  $('refresh-events').addEventListener('click', loadEvents);

  init();
})();

const { test, expect } = require('@playwright/test');
const { authenticateOwner, json, watchErrors, expectNoRawKeys, recordCall } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

// /admin/federation private network allowlist tab (PRIVATE_NETWORK_FEDERATION_DESIGN.md Section 9).

function tab(page, id) {
  return page.locator('#admin-federation-tabs [role="tab"][data-tab="' + id + '"]');
}

function panel(page, id) {
  return page.locator('#admin-federation-tabs [role="tabpanel"][data-tabpanel="' + id + '"]');
}

function matchesEntry(hostname, entries) {
  return entries.some((e) => hostname === e.host || (e.include_subdomains && hostname.endsWith('.' + e.host)));
}

async function installPrivateApi(page, opts) {
  const options = opts || {};
  const calls = [];
  const state = {
    entries: (options.entries || []).map((e) => ({ ...e })),
    blocked_events: (options.blocked_events || []).map((e) => ({ ...e })),
    max_entries: options.max_entries || 100,
    dev_allow_all_private: Boolean(options.dev_allow_all_private),
    sidecar_available: options.sidecar_available !== false,
    reauthNeeded: Boolean(options.reauth),
    patchError: options.patchError || null,
    discoverResponse: options.discoverResponse || null
  };

  if (options.reauth) {
    await page.route((u) => u.pathname === '/admin/federation', async (route) => {
      const response = await route.fetch();
      const html = await response.text();
      const pattern = /(<script id="console-bootstrap" type="application\/json">)([\s\S]*?)(<\/script>)/;
      const match = html.match(pattern);
      if (!match) throw new Error('console-bootstrap is missing on /admin/federation');
      const bootstrap = JSON.parse(match[2]);
      bootstrap.reauth = { password: true, idps: [] };
      const encoded = JSON.stringify(bootstrap).replace(/</g, '\\u003c');
      await route.fulfill({ response, body: html.replace(pattern, (_all, open, _body, close) => open + encoded + close) });
    });
  }

  await page.route((u) => u.pathname.startsWith('/api/admin/federation/private-allowlist') || u.pathname === '/api/auth/reauth', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    const method = req.method();
    recordCall(calls, req);

    if (path === '/api/auth/reauth' && method === 'POST') {
      state.reauthNeeded = false;
      return json(route, { ok: true, authenticated_at: 1800001000 });
    }

    const isMutating = method !== 'GET' && path !== '/api/admin/federation/private-allowlist/discover';
    if (isMutating && state.reauthNeeded) {
      return json(route, { error: 'reauth_required', reauth: '/api/auth/reauth' }, 401);
    }

    if (path === '/api/admin/federation/private-allowlist' && method === 'GET') {
      return json(route, {
        entries: state.entries,
        blocked_events: state.blocked_events,
        max_entries: state.max_entries,
        dev_allow_all_private: state.dev_allow_all_private,
        sidecar_available: state.sidecar_available
      });
    }

    if (path === '/api/admin/federation/private-allowlist' && method === 'POST') {
      const body = JSON.parse(req.postData() || '{}');
      const incoming = Array.isArray(body.entries) ? body.entries : [];
      const added = [];
      const existing = [];
      for (const item of incoming) {
        const host = String(item.host || '').trim().toLowerCase();
        if (/^\d+\.\d+\.\d+\.\d+$/.test(host)) {
          return json(route, { error: 'ip_literal_not_allowed' }, 400);
        }
        if (!host.includes('.') || host.includes('*') || host.includes('/')) {
          return json(route, { error: 'invalid_host' }, 400);
        }
        if (state.entries.some((e) => e.host === host)) {
          existing.push(host);
          continue;
        }
        state.entries.push({
          host,
          include_subdomains: Boolean(item.include_subdomains),
          note: String(item.note || ''),
          created_at: 1800000000,
          updated_at: 1800000000
        });
        added.push(host);
      }
      state.entries.sort((a, b) => a.host.localeCompare(b.host));
      state.blocked_events = state.blocked_events.filter((ev) => !matchesEntry(ev.host, state.entries));
      return json(route, { added, existing, entries: state.entries, blocked_events: state.blocked_events }, added.length ? 201 : 200);
    }

    if (path === '/api/admin/federation/private-allowlist/discover' && method === 'POST') {
      if (state.discoverResponse) {
        return json(route, state.discoverResponse);
      }
      const body = JSON.parse(req.postData() || '{}');
      return json(route, {
        target: body.target || 'ap.internal.example',
        seed_host: 'ap.internal.example',
        software: { name: 'mastodon', version: '4.3.0' },
        steps: [
          { step: 'host_meta', status: 'ok', host: 'ap.internal.example' },
          { step: 'webfinger', status: 'ok', host: 'ap.internal.example' },
          { step: 'nodeinfo', status: 'ok', host: 'ap.internal.example' },
          { step: 'actor', status: 'ok', host: 'ap.internal.example' }
        ],
        candidates: [
          { host: 'ap.internal.example', sources: ['seed', 'webfinger', 'actor.inbox'], ip_class: 'private', already_allowed: false, selectable: true, reason: null },
          { host: 'media.ap.internal.example', sources: ['actor.icon', 'actor.image'], ip_class: 'private', already_allowed: false, selectable: true, reason: null },
          { host: 'unresolved.internal.example', sources: ['actor.publicKey'], ip_class: 'unresolved', already_allowed: false, selectable: true, reason: 'dns_unresolved' },
          { host: 'public.example', sources: ['webfinger'], ip_class: 'public', already_allowed: false, selectable: false, reason: 'public_host' },
          { host: 'loopback.internal.example', sources: ['nodeinfo'], ip_class: 'prohibited', already_allowed: false, selectable: false, reason: 'prohibited_ip' }
        ]
      });
    }

    if (path === '/api/admin/federation/private-allowlist/blocked' && method === 'DELETE') {
      const cleared = state.blocked_events.length;
      state.blocked_events = [];
      return json(route, { cleared, blocked_events: [] });
    }

    const blockedOne = /^\/api\/admin\/federation\/private-allowlist\/blocked\/([^/]+)$/.exec(path);
    if (blockedOne && method === 'DELETE') {
      const host = decodeURIComponent(blockedOne[1]);
      const before = state.blocked_events.length;
      state.blocked_events = state.blocked_events.filter((ev) => ev.host !== host);
      return json(route, { cleared: before - state.blocked_events.length, blocked_events: state.blocked_events });
    }

    const entryOne = /^\/api\/admin\/federation\/private-allowlist\/([^/]+)$/.exec(path);
    if (entryOne && method === 'PATCH') {
      if (state.patchError) {
        const err = state.patchError;
        state.patchError = null;
        return json(route, { error: err }, 400);
      }
      const host = decodeURIComponent(entryOne[1]);
      const body = JSON.parse(req.postData() || '{}');
      const entry = state.entries.find((e) => e.host === host);
      if (!entry) return json(route, { error: 'allowlist_entry_not_found' }, 404);
      if (typeof body.include_subdomains === 'boolean') entry.include_subdomains = body.include_subdomains;
      if (typeof body.note === 'string') entry.note = body.note;
      entry.updated_at = 1800000500;
      state.blocked_events = state.blocked_events.filter((ev) => !matchesEntry(ev.host, state.entries));
      return json(route, { entry, entries: state.entries, blocked_events: state.blocked_events });
    }

    if (entryOne && method === 'DELETE') {
      const host = decodeURIComponent(entryOne[1]);
      const idx = state.entries.findIndex((e) => e.host === host);
      if (idx < 0) return json(route, { error: 'allowlist_entry_not_found' }, 404);
      state.entries.splice(idx, 1);
      return json(route, { removed: true, host, entries: state.entries, blocked_events: state.blocked_events });
    }

    return json(route, { error: 'not_found' }, 404);
  });

  return { calls, state };
}

async function assertNoNestedCards(page) {
  const nested = await page.evaluate(() => {
    const host = document.getElementById('admin-federation-private-host');
    if (!host) return ['missing host'];
    const cardSelector = '.console-subcard, .card, .pref-card, .claire-card';
    const cards = Array.from(host.querySelectorAll(cardSelector));
    const bad = [];
    for (const c of cards) {
      if (c.parentElement !== host) bad.push('non-direct card: ' + (c.id || c.className));
      const parentCard = c.parentElement ? c.parentElement.closest(cardSelector) : null;
      if (parentCard && host.contains(parentCard)) bad.push('nested card: ' + (c.id || c.className));
    }
    return bad;
  });
  expect(nested).toEqual([]);
}

test('private allowlist: manual add, validation error, live subdomain switch toggle, removal confirmation, and zero nested cards', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'fedadmin7');
  const { calls, state } = await installPrivateApi(page, { dev_allow_all_private: true });

  await page.goto('/admin/federation', { waitUntil: 'domcontentloaded' });
  await expect(tab(page, 'private')).toBeVisible();
  await tab(page, 'private').click();
  await expect(panel(page, 'private')).toBeVisible();

  const host = page.locator('#admin-federation-private-host');
  await expect(host.locator('#admin-fed-private-list-card')).toBeVisible();
  await expect(host.locator('#admin-fed-private-discover-card')).toBeVisible();
  await expect(host.locator('#admin-fed-private-blocked-card')).toHaveCount(0);
  await expect(host.locator('[data-private-dev-bypass]')).toBeVisible();
  await expect(host.locator('[data-private-empty]')).toBeVisible();
  await assertNoNestedCards(page);

  // Reject IP literal with localized error message (no raw error code).
  await host.locator('#admin-fed-private-host').fill('10.0.0.5');
  await host.locator('#admin-fed-private-add-btn').click();
  await expect(host.locator('#admin-fed-private-result')).toHaveAttribute('data-state', 'error');
  await expect(host.locator('#admin-fed-private-result')).not.toContainText('ip_literal_not_allowed');
  await expect(host.locator('#admin-fed-private-host')).toHaveValue('10.0.0.5');

  // Add valid private FQDN with default OFF include_subdomains switch.
  await expect(host.locator('#admin-fed-private-subdomains')).not.toBeChecked();
  await host.locator('#admin-fed-private-host').fill('ap.internal.example');
  await host.locator('#admin-fed-private-note').fill('Internal Mastodon');
  await host.locator('#admin-fed-private-add-btn').click();

  const row = host.locator('tr[data-private-entry-row="ap.internal.example"]');
  await expect(row).toBeVisible();
  await expect(row).toContainText('Internal Mastodon');
  await expect(host.locator('#admin-fed-private-host')).toHaveValue('');
  await expect(host.locator('#admin-fed-private-note')).toHaveValue('');
  const addCall = calls.find((c) => c.method === 'POST' && c.path === '/api/admin/federation/private-allowlist' && c.body?.entries?.[0]?.host === 'ap.internal.example');
  expect(addCall.body).toEqual({ entries: [{ host: 'ap.internal.example', include_subdomains: false, note: 'Internal Mastodon' }] });

  // Live toggle include_subdomains ON via native switch.
  const rowSwitch = row.locator('input[type="checkbox"][switch][data-private-toggle-subdomains="ap.internal.example"]');
  await expect(rowSwitch).not.toBeChecked();
  await rowSwitch.click();
  await expect(rowSwitch).toBeChecked();
  expect(calls.find((c) => c.method === 'PATCH' && c.path === '/api/admin/federation/private-allowlist/ap.internal.example')?.body).toEqual({ include_subdomains: true });

  // Failed toggle reverts switch state and displays localized error.
  state.patchError = 'own_host_not_allowed';
  await rowSwitch.click();
  await expect(rowSwitch).toBeChecked();
  await expect(host.locator('#admin-fed-private-result')).toHaveAttribute('data-state', 'error');
  await expect(host.locator('#admin-fed-private-result')).not.toContainText('own_host_not_allowed');

  // Remove with confirmation dialog: cancel sends zero DELETE, confirm deletes row.
  await row.locator('[data-private-remove="ap.internal.example"]').click();
  const dlg = page.locator('#admin-fed-private-remove-dialog');
  await expect(dlg).toBeVisible();
  await dlg.locator('.claire-dlg-foot .claire-btn.sec').click();
  await expect(dlg).toHaveCount(0);
  expect(calls.filter((c) => c.method === 'DELETE')).toHaveLength(0);

  await row.locator('[data-private-remove="ap.internal.example"]').click();
  await expect(dlg).toBeVisible();
  await dlg.locator('.claire-dlg-foot .claire-btn.danger').click();
  await expect(dlg).toHaveCount(0);
  await expect(row).toHaveCount(0);
  await expect(host.locator('[data-private-empty]')).toBeVisible();
  expect(calls.some((c) => c.method === 'DELETE' && c.path === '/api/admin/federation/private-allowlist/ap.internal.example')).toBe(true);

  await expect(page.locator('.claire-switch')).toHaveCount(0);
  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});

test('private allowlist: blocked-subdomain notices support one-click add, dismiss, clear all, and hide when empty', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'fedadmin2');
  const { calls } = await installPrivateApi(page, {
    entries: [{ host: 'ap.internal.example', include_subdomains: false, note: '', created_at: 1800000000, updated_at: 1800000000 }],
    blocked_events: [
      { host: 'media.ap.internal.example', parent_host: 'ap.internal.example', source: 'sidecar', context: 'media_proxy', count: 4, first_seen_at: 1800000050, last_seen_at: 1800000100 },
      { host: 'cdn.ap.internal.example', parent_host: 'ap.internal.example', source: 'sidecar', context: 'fetch', count: 2, first_seen_at: 1800000060, last_seen_at: 1800000090 },
      { host: 'auth.ap.internal.example', parent_host: 'ap.internal.example', source: 'sidecar', context: 'key_fetch', count: 1, first_seen_at: 1800000070, last_seen_at: 1800000080 }
    ]
  });

  await page.goto('/admin/federation', { waitUntil: 'domcontentloaded' });
  await tab(page, 'private').click();

  const host = page.locator('#admin-federation-private-host');
  const blockedCard = host.locator('#admin-fed-private-blocked-card');
  await expect(blockedCard).toBeVisible();
  await expect(blockedCard.locator('tbody tr')).toHaveCount(3);
  await assertNoNestedCards(page);

  // One-click Add adds the subdomain to allowlist and prunes it from blocked notices.
  await blockedCard.locator('[data-private-blocked-add="media.ap.internal.example"]').click();
  await expect(host.locator('tr[data-private-entry-row="media.ap.internal.example"]')).toBeVisible();
  await expect(blockedCard.locator('tr[data-private-blocked-row="media.ap.internal.example"]')).toHaveCount(0);
  await expect(blockedCard.locator('tbody tr')).toHaveCount(2);

  // Dismiss removes one notice.
  await blockedCard.locator('[data-private-blocked-dismiss="cdn.ap.internal.example"]').click();
  await expect(blockedCard.locator('tr[data-private-blocked-row="cdn.ap.internal.example"]')).toHaveCount(0);
  await expect(blockedCard.locator('tbody tr')).toHaveCount(1);
  expect(calls.some((c) => c.method === 'DELETE' && c.path === '/api/admin/federation/private-allowlist/blocked/cdn.ap.internal.example')).toBe(true);

  // Clear all removes the remaining notices and hides Card 1.
  await blockedCard.locator('[data-private-blocked-clear-all]').click();
  await expect(blockedCard).toHaveCount(0);
  expect(calls.some((c) => c.method === 'DELETE' && c.path === '/api/admin/federation/private-allowlist/blocked')).toBe(true);

  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});

test('private allowlist: Related Host Discovery renders steps and candidates, never auto-adds, and confirms selected hosts explicitly', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'fedadmin7');
  const { calls } = await installPrivateApi(page);

  await page.goto('/admin/federation', { waitUntil: 'domcontentloaded' });
  await tab(page, 'private').click();

  const host = page.locator('#admin-federation-private-host');
  await host.locator('#admin-fed-private-discover-target').fill('@alice@ap.internal.example');
  await host.locator('#admin-fed-private-discover-btn').click();

  const output = host.locator('#admin-fed-private-discover-output');
  await expect(output.locator('[data-private-discover-software]')).toContainText('mastodon 4.3.0');
  await expect(output.locator('[data-private-discover-step]')).toHaveCount(4);

  // Discovery MUST NEVER auto-add hosts to the allowlist.
  expect(calls.filter((c) => c.method === 'POST' && c.path === '/api/admin/federation/private-allowlist')).toHaveLength(0);
  await expect(host.locator('[data-private-empty]')).toBeVisible();

  // Checkbox defaults: private & selectable are pre-checked; unresolved is enabled & unchecked; public & prohibited are disabled.
  const apBox = output.locator('input[data-private-discover-check="ap.internal.example"]');
  const mediaBox = output.locator('input[data-private-discover-check="media.ap.internal.example"]');
  const unresolvedBox = output.locator('input[data-private-discover-check="unresolved.internal.example"]');
  const publicBox = output.locator('input[data-private-discover-check="public.example"]');
  const prohibitedBox = output.locator('input[data-private-discover-check="loopback.internal.example"]');
  await expect(apBox).toBeEnabled();
  await expect(apBox).toBeChecked();
  await expect(mediaBox).toBeEnabled();
  await expect(mediaBox).toBeChecked();
  await expect(unresolvedBox).toBeEnabled();
  await expect(unresolvedBox).not.toBeChecked();
  await expect(publicBox).toBeDisabled();
  await expect(publicBox).not.toBeChecked();
  await expect(prohibitedBox).toBeDisabled();
  await expect(prohibitedBox).not.toBeChecked();

  // Confirming with nothing checked shows validation error and sends no POST.
  await apBox.uncheck();
  await mediaBox.uncheck();
  await output.locator('[data-private-discover-confirm]').click();
  await expect(host.locator('#admin-fed-private-discover-result')).toHaveAttribute('data-state', 'error');
  expect(calls.filter((c) => c.method === 'POST' && c.path === '/api/admin/federation/private-allowlist')).toHaveLength(0);

  // Re-check private hosts and explicitly confirm batch add.
  await apBox.check();
  await mediaBox.check();
  await output.locator('[data-private-discover-confirm]').click();

  await expect(host.locator('tr[data-private-entry-row="ap.internal.example"]')).toBeVisible();
  await expect(host.locator('tr[data-private-entry-row="media.ap.internal.example"]')).toBeVisible();
  const postCalls = calls.filter((c) => c.method === 'POST' && c.path === '/api/admin/federation/private-allowlist');
  expect(postCalls).toHaveLength(1);
  expect(postCalls[0].body).toEqual({
    entries: [
      { host: 'ap.internal.example', include_subdomains: false, note: '' },
      { host: 'media.ap.internal.example', include_subdomains: false, note: '' }
    ]
  });

  // Newly added hosts immediately become disabled (already_allowed) in the discovery table.
  await expect(output.locator('input[data-private-discover-check="ap.internal.example"]')).toBeDisabled();
  await expect(output.locator('input[data-private-discover-check="media.ap.internal.example"]')).toBeDisabled();
  await expect(output.locator('input[data-private-discover-check="unresolved.internal.example"]')).toBeEnabled();

  await assertNoNestedCards(page);
  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});

test('private allowlist: step-up reauth retries mutation, sidecar unavailable disables discovery, English locale and 390px mobile fit', async ({ browser }) => {
  const context = await browser.newContext({ serviceWorkers: 'block', locale: 'en-US', viewport: { width: 1360, height: 900 } });
  const page = await context.newPage();
  const errors = watchErrors(page);
  await authenticateOwner(page, 'fedadmin2');
  const { calls } = await installPrivateApi(page, { reauth: true, sidecar_available: false });

  await page.goto('/admin/federation', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('html')).toHaveAttribute('lang', 'en');
  await expect(tab(page, 'private')).toContainText('Private networks');
  await tab(page, 'private').click();

  const host = page.locator('#admin-federation-private-host');
  await expect(host.locator('[data-private-sidecar-unavailable]')).toBeVisible();
  await expect(host.locator('#admin-fed-private-discover-btn')).toBeDisabled();

  // Trigger 401 reauth_required -> complete step-up dialog -> request retries automatically.
  await host.locator('#admin-fed-private-host').fill('reauth.internal.example');
  await host.locator('#admin-fed-private-add-btn').click();
  const dlg = page.locator('dialog.claire-dlg[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('#claire-stepup-pw').fill('e2e-password');
  await dlg.locator('.claire-dlg-foot .claire-btn.pri').click();
  await expect(dlg).toHaveCount(0);

  await expect(host.locator('tr[data-private-entry-row="reauth.internal.example"]')).toBeVisible();
  expect(calls.filter((c) => c.method === 'POST' && c.path === '/api/admin/federation/private-allowlist')).toHaveLength(2);
  expect(calls.filter((c) => c.path === '/api/auth/reauth')).toHaveLength(1);

  await expectNoRawKeys(page);

  // Mobile viewport (390px): zero horizontal overflow and zero nested cards.
  await page.setViewportSize({ width: 390, height: 844 });
  await assertNoNestedCards(page);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  expect(errors).toEqual([]);
  await context.close();
});

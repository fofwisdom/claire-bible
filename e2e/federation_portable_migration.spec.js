// Portable identity & server migration UI on /account/federation (FEP-ef61, FNU3c).
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, json, watchErrors, expectNoRawKeys } = require('./support/console_pages');

async function signIn(page) {
  await authenticateWithCookie(page, 'e2e-owner-token-0123456789abcdef', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
}

const ORIGIN = 'http://127.0.0.1:8766';
const DID_A = 'did:key:z6MkhaXgBZDvotDkL5257faiztiGiC2QtKLGpbnnEGta2doK';
const DID_B = 'did:key:z6MkpTHR8VNsBxYAAWHut2Geadd9jSwuBV8xRoAnwWsdvktH';

test.use({ serviceWorkers: 'block' });

test('/account/federation: portable DID metadata, gateways/aliases, step-up export download, bundle & raw import, and two-step move', async ({ page }) => {
  const errors = watchErrors(page);
  const calls = { patch: [], export: [], reauth: [], import: [], move: [], unlock: 0 };
  let authedRecently = false;
  let state = {
    portable_did: DID_A,
    compatible_id: `${ORIGIN}/.well-known/apgateway/${DID_A}/ap/actors/1`,
    actor_path: '/ap/actors/1',
    gateways: [ORIGIN, 'https://backup.example'],
    aliases: ['https://old.example/users/owner'],
    moved_to: null,
    moved_locked: false,
  };

  await page.route((u) => u.pathname === '/account/federation', async (route) => {
    const response = await route.fetch();
    const html = await response.text();
    const pattern = /(<script id="console-bootstrap" type="application\/json">)([\s\S]*?)(<\/script>)/;
    const match = html.match(pattern);
    if (!match) throw new Error('console-bootstrap is missing on /account/federation');
    const bootstrap = JSON.parse(match[2]);
    bootstrap.reauth = { password: true, idps: [] };
    const patched = JSON.stringify(bootstrap).replace(/</g, '\\u003c');
    await route.fulfill({ response, body: html.replace(pattern, (_all, open, _body, close) => open + patched + close) });
  });
  await page.route('**/api/federation/status', (route) => json(route, { handle: '@owner@claire.example', actor_id: state.compatible_id, is_actor: true, actor_state: 'active', discoverable: true, followers: { total: 2 }, pending_tasks: 0 }));
  await page.route('**/api/federation/followers**', (route) => json(route, { total: 0, items: [], next_max_id: null }));
  await page.route('**/api/account/federation/blocks**', (route) => json(route, { total: 0, items: [], next_max_id: null }));
  await page.route('**/api/auth/reauth', (route) => {
    calls.reauth.push(route.request().postDataJSON());
    authedRecently = true;
    return json(route, { ok: true });
  });
  await page.route('**/api/account/federation/portable', (route) => {
    const req = route.request();
    if (req.method() === 'GET') return json(route, state);
    if (req.method() === 'PATCH') {
      const body = req.postDataJSON();
      calls.patch.push(body);
      state = Object.assign({}, state, { gateways: body.gateways, aliases: body.aliases });
      return json(route, state);
    }
    return route.fallback();
  });
  await page.route('**/api/account/federation/portable/export', (route) => {
    if (!authedRecently) return json(route, { error: 'reauth_required', reauth: '/api/auth/reauth' }, 401);
    const body = route.request().postDataJSON();
    calls.export.push(body);
    return json(route, {
      format: 'claire-portable-v1',
      exported_at: 1730000000,
      portable_did: state.portable_did,
      actor_path: state.actor_path,
      gateways: state.gateways,
      aliases: state.aliases,
      moved_to: null,
      encrypted_key: { kdf: 'pbkdf2-sha256', salt: 'abc', iterations: 600000, iv: 'def', ciphertext: 'ghi' },
      profile: { username: 'owner', display_name: 'Owner' },
      followers: [],
      following: [],
      notes: [],
    });
  });
  await page.route('**/api/account/federation/portable/import', (route) => {
    const body = route.request().postDataJSON();
    calls.import.push(body);
    if (body.mode === 'bundle') {
      return json(route, { error: 'did_already_registered' }, 409);
    }
    state = {
      portable_did: body.portable_did,
      compatible_id: `${ORIGIN}/.well-known/apgateway/${body.portable_did}${body.actor_path}`,
      actor_path: body.actor_path,
      gateways: [ORIGIN].concat(body.previous_gateways || []),
      aliases: body.previous_actor_iri ? [body.previous_actor_iri] : [],
      moved_to: null,
    };
    return json(route, { portable: state, imported: { notes: 3, followers: 2, following: 1 } });
  });
  await page.route('**/api/account/federation/portable/move', (route) => {
    const body = route.request().postDataJSON();
    calls.move.push(body);
    state = Object.assign({}, state, {
      moved_to: body.target_actor_iri,
      moved_locked: body.lock_after_move !== false,
    });
    return json(route, { portable: state, queued: true });
  });
  await page.route('**/api/account/federation/portable/unlock', (route) => {
    if (!authedRecently) return json(route, { error: 'reauth_required', reauth: '/api/auth/reauth' }, 401);
    calls.unlock += 1;
    state = Object.assign({}, state, { moved_to: null, moved_locked: false });
    return json(route, { portable: state });
  });

  await signIn(page);
  await page.goto('/account/federation', { waitUntil: 'domcontentloaded' });

  const card = page.locator('#settings-federation-portable');
  await expect(card).toBeVisible();
  await expect(card.locator('[data-portable-field="portable_did"]')).toHaveText(DID_A);
  await expect(card.locator('[data-portable-field="compatible_id"]')).toHaveText(`${ORIGIN}/.well-known/apgateway/${DID_A}/ap/actors/1`);
  await expect(card.locator('[data-portable-field="actor_path"]')).toHaveText('/ap/actors/1');

  // Update secondary gateways & aliases.
  await card.locator('#pref-portable-gateways').fill(`${ORIGIN}\nhttps://mirror.example`);
  await card.locator('#pref-portable-aliases').fill('https://old.example/users/owner, https://other.example/@owner');
  await card.locator('[data-portable-meta-save]').click();
  await expect.poll(() => calls.patch.length).toBe(1);
  expect(calls.patch[0]).toEqual({
    gateways: [ORIGIN, 'https://mirror.example'],
    aliases: ['https://old.example/users/owner', 'https://other.example/@owner'],
  });

  // Export media bundling toggle defaults on; toggling it changes include_media payload; export requires step-up dialog.
  const mediaSwitch = card.locator('[data-portable-export-include-media]');
  await expect(mediaSwitch).toHaveAttribute('switch', '');
  await expect(mediaSwitch).toBeChecked();
  await mediaSwitch.uncheck();
  await expect(mediaSwitch).not.toBeChecked();
  await card.locator('#pref-portable-export-pass').fill('correct-horse-battery');
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    (async () => {
      await card.locator('[data-portable-export-btn]').click();
      const dlg = page.locator('dialog[data-step-up-dialog]');
      await expect(dlg).toHaveAttribute('open', '');
      await dlg.locator('input[name="password"]').fill('e2e-password');
      await dlg.locator('[data-step-up-confirm]').click();
    })(),
  ]);
  expect(download.suggestedFilename()).toBe('claire-portable-bundle.json');
  expect(calls.export).toEqual([{ passphrase: 'correct-horse-battery', include_media: false }]);
  await mediaSwitch.check();
  await expect(mediaSwitch).toBeChecked();

  // Bundle import surfaces 409 did_already_registered cleanly.
  await card.locator('[data-portable-import-file]').setInputFiles({
    name: 'bundle.json',
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify({ format: 'claire-portable-v1', portable_did: DID_A })),
  });
  await expect(card.locator('#pref-portable-import-bundle')).toHaveValue(new RegExp(DID_A));
  await card.locator('#pref-portable-import-pass').fill('correct-horse-battery');
  await card.locator('[data-portable-import-btn]').click();
  await expect(card.locator('[data-settings-result]')).toContainText('이미 이 서버에 등록되어 있습니다.');

  // Raw Fedify Collective import updates DID, path, and counts.
  await card.locator('#pref-portable-import-mode').selectOption('raw');
  await card.locator('#pref-portable-raw-did').fill(DID_B);
  await card.locator('#pref-portable-raw-key').fill('{"kty":"OKP","crv":"Ed25519","x":"aaa","d":"bbb"}');
  await card.locator('#pref-portable-raw-path').fill('/users/alice');
  await card.locator('#pref-portable-raw-gateways').fill('https://fedify.example');
  await card.locator('#pref-portable-raw-prev-actor').fill('https://fedify.example/users/alice');
  await card.locator('[data-portable-import-btn]').click();
  await expect.poll(() => calls.import.length).toBe(2);
  expect(calls.import[1]).toEqual({
    mode: 'raw',
    portable_did: DID_B,
    private_key: { kty: 'OKP', crv: 'Ed25519', x: 'aaa', d: 'bbb' },
    actor_path: '/users/alice',
    previous_gateways: ['https://fedify.example'],
    previous_actor_iri: 'https://fedify.example/users/alice',
  });
  await expect(card.locator('[data-portable-field="portable_did"]')).toHaveText(DID_B);
  await expect(card.locator('[data-portable-field="actor_path"]')).toHaveText('/users/alice');
  await expect(card.locator('[data-settings-result]')).toContainText('노트 3개');

  // Move uses two-step inline confirmation (no window.confirm), defaults lock_after_move=true, and updates moved_to + moved_locked.
  const moveLockSwitch = card.locator('[data-portable-move-lock]');
  await expect(moveLockSwitch).toHaveAttribute('switch', '');
  await expect(moveLockSwitch).toBeChecked();
  await expect(card.locator('[data-portable-unlock-wrap]')).toBeHidden();
  await card.locator('#pref-portable-move-target').fill('https://next.example/ap/actors/99');
  await card.locator('[data-portable-move-arm]').click();
  await expect(card.locator('[data-portable-move-confirm-wrap]')).toBeVisible();
  await card.locator('[data-portable-move-submit]').click();
  await expect.poll(() => calls.move).toEqual([{ target_actor_iri: 'https://next.example/ap/actors/99', lock_after_move: true }]);
  await expect(card.locator('[data-portable-field="moved_to"]')).toHaveText('https://next.example/ap/actors/99');
  await expect(card.locator('[data-portable-field="moved_locked"]')).toContainText(/잠김|Locked/);
  await expect(card.locator('[data-portable-unlock-wrap]')).toBeVisible();
  await expect(card.locator('#pref-portable-move-target')).toBeDisabled();

  // Unlock flow clears moved_to + moved_locked and re-enables move form.
  authedRecently = false;
  await card.locator('[data-portable-unlock-btn]').click();
  const unlockDlg = page.locator('dialog[data-step-up-dialog]');
  await expect(unlockDlg).toHaveAttribute('open', '');
  await unlockDlg.locator('input[name="password"]').fill('e2e-password');
  await unlockDlg.locator('[data-step-up-confirm]').click();
  await expect.poll(() => calls.unlock).toBe(1);
  await expect(card.locator('[data-portable-field="moved_to"]')).toHaveText('-');
  await expect(card.locator('[data-portable-field="moved_locked"]')).toContainText(/잠금 해제|Unlocked/);
  await expect(card.locator('[data-portable-unlock-wrap]')).toBeHidden();
  await expect(card.locator('#pref-portable-move-target')).toBeEnabled();
  await expect(card.locator('[data-settings-result]')).toContainText(/잠금을 해제|unlocked/i);

  await expectNoRawKeys(page, '.console-host');
  expect(errors).toEqual([]);
});

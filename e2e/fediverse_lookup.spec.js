// Fediverse lookup of the command palette (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU1a, FEDERATION.md Section 30) and the call of the palette with Ctrl+K.
// This file answers the federation routes itself, so that the test needs no sidecar and no remote server. The answers have the shapes of the handlers (`federation_lookup.py`); tests/test_federation_lookup.py covers the real route.
const { test, expect } = require('@playwright/test');
const { authenticateOwner, authenticateWithCookie, watchErrors, expectNoRawKeys } = require('./support/console_pages');

const NOW = Math.floor(Date.now() / 1000);
const DAN = { iri: 'https://remote.example/users/dan', name: 'Dan <script>window.__pwned = 1</script>', handle: '@dan@remote.example' };
const ACTOR_ANSWER = { kind: 'actor', actor: { iri: DAN.iri, type: 'Person', name: DAN.name, handle: DAN.handle, url: 'https://remote.example/@dan', summary: 'Maps and trains <img src=x onerror="window.__pwned = 1">', locked: true, followers: 1200, following: 34, posts: 560 }, self: false, following: null };
const POST = { id: '9', object_iri: 'https://remote.example/notes/9', url: 'https://remote.example/@dan/9', type: 'Note', author: DAN, announced_by: null, name: null, summary: null, sensitive: false, text: 'A post about a map', language: 'en', attachments: 0, in_reply_to: null, in_timeline: false, published_at: NOW - 600, updated_at: null, received_at: NOW - 500, unread: false, starred: false, favourited: false, boosted: false, bookmarked: false };
const POST_ANSWER = { kind: 'post', item_id: '9', created: true, object_iri: POST.object_iri, url: POST.url, type: 'Note', author: DAN, name: null, summary: null, sensitive: false, text: POST.text };
const COUNTS = { total: 0, unread: 0, starred: 0, mentions: 0, unread_mentions: 0, ingested: 0, published: 0 };

function json(body, status) {
  return { status: status || 200, contentType: 'application/json', body: JSON.stringify(body) };
}

// The routes that the pages of this file read. `calls.lookup` has the target of each lookup request, `calls.follow` the target of each follow request.
async function answerFederation(page, calls) {
  await page.route('**/api/federation/lookup', route => {
    const target = route.request().postDataJSON().target;
    calls.lookup.push(target);
    if (target === '@dan@remote.example' || target === DAN.iri) return route.fulfill(json(ACTOR_ANSWER));
    if (target === '@blocked@remote.example') return route.fulfill(json({ error: 'blocked_actor' }, 403));
    if (target === POST.url) return route.fulfill(json(POST_ANSWER));
    return route.fulfill(json({ error: 'not_found' }, 404));
  });
  await page.route('**/api/federation/status', route => route.fulfill(json({ handle: '@owner@claire.example', actor_id: 'https://claire.example/ap/actors/1', is_actor: true, actor_state: 'active', discoverable: true, followers: { total: 0 }, pending_tasks: 0 })));
  await page.route('**/api/federation/timeline?**', route => route.fulfill(json({ items: route.request().url().includes('author=') ? [POST] : [], next_max_id: null, counts: COUNTS })));
  await page.route('**/api/federation/timeline/*', route => route.fulfill(json({ item: Object.assign({}, POST, { render_url: '/render/remote/9?t=test' }), thread: [Object.assign({}, POST, { render_url: '/render/remote/9?t=test' })] })));
  await page.route('**/api/federation/timeline/*/context', route => route.fulfill(json({ state: 'recent', pending: false })));
  await page.route('**/render/remote/**', route => route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><html><body><p>A post about a map</p></body></html>' }));
  await page.route('**/api/federation/following?**', route => route.fulfill(json({ total: 0, limit: 1000, items: [], next_max_id: null })));
  await page.route('**/api/federation/following', route => {
    if (route.request().method() !== 'POST') return route.fallback();
    calls.follow.push(route.request().postDataJSON().target);
    return route.fulfill(json({ following: { id: '7', request: DAN.iri, actor_iri: null, actor_type: null, display_name: null, state: 'pending', created_at: NOW, updated_at: NOW }, created: true }, 202));
  });
  await page.route('**/api/federation/objects?**', route => route.fulfill(json({ total: 0, items: [], next_max_id: null })));
  await page.route('**/api/syndication/mediation', route => route.fulfill(json({ contributions: [], bridges: [], counts: { total: 0, contributions: 0, bridges: 0 }, routable_kbs: [] })));
}

test.describe('Fediverse lookup of the command palette (FNU1a)', () => {
  // A request that the service worker sends does not go through page.route().
  test.use({ serviceWorkers: 'block' });

  test('Ctrl+K opens the palette, a handle is looked up on Enter only, and the profile opens in /syndication with a follow', async ({ page }) => {
    const errors = watchErrors(page);
    const calls = { lookup: [], follow: [] };
    await page.setViewportSize({ width: 1400, height: 900 });
    await answerFederation(page, calls);
    await authenticateOwner(page, 'fedlookup1');

    // The key `/` does not open the palette. Ctrl+K opens it and closes it.
    const palette = page.locator('#cmdpalette');
    await page.locator('body').press('/');
    await expect(palette).not.toHaveAttribute('open', '');
    await page.keyboard.press('Control+k');
    await expect(palette).toHaveAttribute('open', '');
    await page.keyboard.press('Control+k');
    await expect(palette).not.toHaveAttribute('open', '');
    await page.keyboard.press('Control+k');
    const input = page.locator('#cmdpalette-input');
    const first = page.locator('#cmdpalette-opt-0');

    // A text that is not a handle and not an address has no lookup row.
    await input.fill('maps');
    await expect(page.locator('#cmdpalette .cmd-palette-row').first()).toBeVisible();
    await expect(page.locator('#cmdpalette')).not.toContainText('@dan@remote.example');

    // A handle: the lookup row is the first row. No request goes out before Enter.
    await input.fill('@gone@remote.example');
    await expect(first).toContainText('@gone@remote.example');
    expect(calls.lookup).toEqual([]);
    await page.keyboard.press('Enter');
    await expect.poll(() => calls.lookup).toEqual(['@gone@remote.example']);
    // The refusal shows in the palette, and the palette stays open.
    await expect(first).not.toContainText('@gone@remote.example');
    await expect(palette).toHaveAttribute('open', '');
    await expectNoRawKeys(page, '#cmdpalette');

    await input.fill('@dan@remote.example');
    await expect(first).toContainText('@dan@remote.example');
    await page.keyboard.press('Enter');
    // The result: the name of the actor as text, with the handle.
    await expect(first.locator('.cmd-palette-label')).toHaveText(DAN.name);
    await expect(first.locator('.cmd-palette-meta')).toContainText('@dan@remote.example');
    await expect(palette).toHaveAttribute('open', '');
    await expectNoRawKeys(page, '#cmdpalette');

    // Enter on the result opens the inline lookup panel in User Home Column 3 without navigating away.
    await page.keyboard.press('Enter');
    const lookupPanel = page.locator('#home-ap-lookup');
    await expect(lookupPanel).toBeVisible();
    await expect(lookupPanel).toContainText(DAN.name);
    await expect(lookupPanel.locator('.uh-bio')).toHaveText(ACTOR_ANSWER.actor.summary);
    await expect(lookupPanel).toContainText('1200');
    await expect(lookupPanel.locator('a[href="https://remote.example/@dan"]')).toBeVisible();
    await expectNoRawKeys(page, '#home-ap-lookup');

    // The follow uses the route of the follow list with the ID of the actor.
    await lookupPanel.locator('[data-uh-lookup-follow]').click();
    await expect.poll(() => calls.follow).toEqual([DAN.iri]);
    await expect(lookupPanel.locator('[data-uh-lookup-unfollow="7"]')).toBeVisible();
    await expect(lookupPanel.locator('[data-uh-lookup-follow]')).toHaveCount(0);

    expect(await page.evaluate(() => window.__pwned)).toBeUndefined();
    expect(errors).toEqual([]);
  });

  test('following an unlocked profile updates immediately without request jargon', async ({ page }) => {
    const errors = watchErrors(page);
    const unlockedActor = { ...ACTOR_ANSWER, actor: { ...ACTOR_ANSWER.actor, locked: false } };
    await page.setViewportSize({ width: 1400, height: 900 });
    await answerFederation(page, { lookup: [], follow: [] });
    await page.route('**/api/federation/lookup', route => route.fulfill(json(unlockedActor)));
    await page.route('**/api/federation/following', route => {
      if (route.request().method() !== 'POST') return route.fallback();
      return route.fulfill(json({ following: { id: '8', request: DAN.iri, actor_iri: null, actor_type: null, display_name: null, state: 'pending', locked: false, created_at: NOW, updated_at: NOW }, created: true }, 202));
    });
    await authenticateOwner(page, 'fedlookup1');
    await page.goto('/syndication?stage=collect&lookup=' + encodeURIComponent(DAN.iri), { waitUntil: 'domcontentloaded' });
    const profile = page.locator('#client-profile');
    await expect(profile.locator('[data-profile-follow]')).toBeVisible();
    await profile.locator('[data-profile-follow]').click();
    await expect(profile.locator('[data-profile-unfollow="8"]')).toHaveText('언팔로우', { timeout: 250 });
    await expect(page.locator('#client-profile-msg')).toHaveText('팔로우했습니다.');
    await expect(profile).not.toContainText('팔로우 요청함');
    expect(errors).toEqual([]);
  });

  test('in /syndication the address of a post opens the reader, and the address parameter of an Activity Intent opens the profile', async ({ page }) => {
    const errors = watchErrors(page);
    const calls = { lookup: [], follow: [] };
    await page.setViewportSize({ width: 1400, height: 900 });
    await answerFederation(page, calls);
    await authenticateOwner(page, 'fedlookup1');

    // The template of the Follow intent that the WebFinger document of this server gives: /syndication?intent=follow&object={object}.
    await page.goto('/syndication?intent=follow&object=' + encodeURIComponent(DAN.iri), { waitUntil: 'domcontentloaded' });
    await expect(page.locator('#client-profile')).toBeVisible();
    expect(calls.lookup).toEqual([DAN.iri]);
    expect(new URL(page.url()).searchParams.has('object')).toBe(false);
    expect(new URL(page.url()).searchParams.has('intent')).toBe(false);

    // The palette of this page gives the result to the client view without a page load.
    await page.keyboard.press('Control+k');
    await page.locator('#cmdpalette-input').fill(POST.url);
    await expect(page.locator('#cmdpalette-opt-0')).toContainText(POST.url);
    await page.keyboard.press('Enter');
    await expect(page.locator('#cmdpalette-opt-0 .cmd-palette-label')).toContainText('A post about a map');
    await page.keyboard.press('Enter');
    await expect(page.locator('#cmdpalette')).not.toHaveAttribute('open', '');
    await expect(page.locator('#client-reader .synd-thread')).toBeVisible();
    // The list stays as it was: the profile of the actor with the posts of that actor.
    await expect(page.locator('#client-profile')).toBeVisible();
    expect(calls.lookup.filter(target => target === POST.url).length).toBeGreaterThan(0);
    // With service workers blocked, the test runner puts its own script into each frame. In the sandbox frame of the reader that script fails; it is not a script of the page or of the post.
    expect(errors.filter(text => !text.includes('sandboxed'))).toEqual([]);
  });

  test('blocked_actor lookup refusal shows clearly in palette and /syndication, and profile supports Block/Unblock and Report', async ({ page }) => {
    const errors = watchErrors(page);
    const calls = { lookup: [], follow: [], block: [], unblock: [], report: [] };
    const blocks = [];
    await page.setViewportSize({ width: 1400, height: 900 });
    await answerFederation(page, calls);
    await page.route('**/api/account/federation/blocks**', route => {
      const req = route.request();
      const url = new URL(req.url());
      if (req.method() === 'GET') return route.fulfill(json({ total: blocks.length, items: blocks, next_max_id: null }));
      if (req.method() === 'POST') {
        const body = req.postDataJSON();
        calls.block.push(body);
        const item = { id: '12', request: body.target, actor_iri: DAN.iri, display_name: 'Dan', created_at: NOW };
        blocks.push(item);
        return route.fulfill(json({ block: item, created: true }, 202));
      }
      if (req.method() === 'DELETE') {
        const id = url.pathname.split('/').pop();
        calls.unblock.push(id);
        const idx = blocks.findIndex(b => b.id === id);
        if (idx >= 0) blocks.splice(idx, 1);
        return route.fulfill(json({ removed: true }));
      }
      return route.fallback();
    });
    await page.route('**/api/federation/reports', route => {
      if (route.request().method() !== 'POST') return route.fallback();
      const body = route.request().postDataJSON();
      calls.report.push(body);
      return route.fulfill(json({ report: { id: 'rep-1', target: body.target, object_iris: body.object_iris || [], status: 'queued' } }, 202));
    });
    await authenticateOwner(page, 'fedlookup1');

    // Palette lookup of a blocked actor shows blocked_actor error message.
    await page.keyboard.press('Control+k');
    await page.locator('#cmdpalette-input').fill('@blocked@remote.example');
    await page.keyboard.press('Enter');
    await expect(page.locator('#cmdpalette-opt-0')).toContainText('내가 차단한 액터입니다.');
    await expectNoRawKeys(page, '#cmdpalette');
    await page.keyboard.press('Escape');

    // Direct lookup via URL on /syndication shows blocked_actor notice cleanly.
    await page.goto('/syndication?stage=collect&lookup=' + encodeURIComponent('@blocked@remote.example'), { waitUntil: 'domcontentloaded' });
    await expect(page.locator('#client-notice')).toBeVisible();
    await expect(page.locator('#client-notice')).toContainText('내가 차단한 액터입니다.');

    // Open Dan's lookup profile, block then unblock Dan, and submit a Flag report.
    await page.keyboard.press('Control+k');
    await page.locator('#cmdpalette-input').fill('@dan@remote.example');
    await page.keyboard.press('Enter');
    await expect(page.locator('#cmdpalette-opt-0 .cmd-palette-label')).toHaveText(DAN.name);
    await page.keyboard.press('Enter');
    const profile = page.locator('#client-profile');
    await expect(profile).toBeVisible();

    await profile.locator('[data-profile-block]').click();
    await expect.poll(() => calls.block).toEqual([{ target: DAN.iri }]);
    await expect(profile.locator('[data-profile-blocked-badge]')).toBeVisible();
    await expect(profile.locator('[data-profile-unblock="12"]')).toBeVisible();

    await profile.locator('[data-profile-unblock="12"]').click();
    await expect.poll(() => calls.unblock).toEqual(['12']);
    await expect(profile.locator('[data-profile-block]')).toBeVisible();

    await profile.locator('[data-report-target]').click();
    const dlg = page.locator('#modal-federation-report');
    await expect(dlg).toHaveAttribute('open', '');
    await dlg.locator('#report-dialog-content').fill('Abusive profile');
    await dlg.locator('#btn-report-submit').click();
    await expect(dlg).not.toHaveAttribute('open', '');
    expect(calls.report).toEqual([{ target: DAN.iri, object_iris: [], content: 'Abusive profile' }]);

    await expectNoRawKeys(page, '#panel-client');
    expect(errors).toEqual([]);
  });

  test('lookup profile renders icon avatar, image banner, PropertyValue fields safely, and indexable=false badge', async ({ page }) => {
    const errors = watchErrors(page);
    const eve = { iri: 'https://remote.example/users/eve', name: 'Eve', handle: '@eve@remote.example' };
    const tinyPngBytes = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=', 'base64');
    await page.route('https://remote.example/media/**', route => route.fulfill({ status: 200, contentType: 'image/png', body: tinyPngBytes }));
    const eveAnswer = {
      kind: 'actor',
      actor: {
        iri: eve.iri,
        type: 'Person',
        name: eve.name,
        handle: eve.handle,
        url: 'https://remote.example/@eve',
        summary: 'Archivist',
        icon: 'https://remote.example/media/avatar.png',
        image: 'https://remote.example/media/banner.png',
        fields: [
          { name: 'Website', value: 'eve.example', url: 'https://eve.example/home' },
          { name: 'Matrix', value: '@eve:matrix.org', url: null },
          { name: 'Evil <img src=x onerror="window.__pwned=1">', value: 'Click <script>window.__pwned=1</script>', url: 'javascript:alert(1)' },
        ],
        indexable: false,
        locked: false,
        followers: 10,
        following: 2,
        posts: 3,
      },
      self: false,
      following: null,
    };
    await page.setViewportSize({ width: 1400, height: 900 });
    await page.route('**/api/federation/lookup', route => route.fulfill(json(eveAnswer)));
    await page.route('**/api/federation/timeline?**', route => route.fulfill(json({ items: [], next_max_id: null, counts: COUNTS })));
    await page.route('**/api/federation/follows', route => route.fulfill(json({ items: [] })));
    await page.route('**/api/account/federation/blocks**', route => route.fulfill(json({ total: 0, items: [], next_max_id: null })));
    await page.route('**/api/federation/quotes**', route => route.fulfill(json({ requests: [], authorizations: [], pending: 0 })));
    await authenticateWithCookie(page, 'e2e-owner-token-0123456789abcdef', '/');
    await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');

    await page.goto('/syndication?stage=collect&lookup=' + encodeURIComponent('@eve@remote.example'), { waitUntil: 'domcontentloaded' });
    const profile = page.locator('#client-profile');
    await expect(profile).toBeVisible();
    await expect(profile.locator('.synd-profile-banner img')).toHaveAttribute('src', 'https://remote.example/media/banner.png');
    await expect(profile.locator('.synd-profile-avatar')).toHaveAttribute('src', 'https://remote.example/media/avatar.png');
    await expect(profile.locator('[data-profile-noindex]')).toBeVisible();
    const fieldsDl = profile.locator('.synd-profile-fields');
    await expect(fieldsDl).toBeVisible();
    await expect(fieldsDl.locator('a.tt-ext-link')).toHaveCount(1);
    await expect(fieldsDl.locator('a.tt-ext-link')).toHaveAttribute('href', 'https://eve.example/home');
    await expect(fieldsDl).toContainText('@eve:matrix.org');
    await expect(fieldsDl).toContainText('Evil <img src=x onerror="window.__pwned=1">');
    expect(await page.evaluate(() => window.__pwned || 0)).toBe(0);
    await expectNoRawKeys(page, '#panel-client');
    expect(errors).toEqual([]);
  });
});

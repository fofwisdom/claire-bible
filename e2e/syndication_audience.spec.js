// Syndication-only audience selector (public / followers / direct / kb), reply visibility ceiling locking,
// timeline visibility badges & filter pills, disabled non-public Boost/Quote, and zero-leakage checks
// across User Home (/@handle), /tags/{tag}, and anonymous ActivityPub/API fetches.
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, watchErrors, expectNoRawKeys, json } = require('./support/console_pages');

test.describe('Syndication-only audience composer, timeline, and zero-leakage', () => {
  test.use({ serviceWorkers: 'block' });

  test('composes followers, direct, and kb notes, enforces reply ceilings, filters timeline, and prevents leakage', async ({ page, browser, request, baseURL }) => {
    const errors = watchErrors(page);
    const origin = new URL(baseURL).origin;
    const createdNoteIds = [];
    const suffix = String(Date.now());
    const followersTag = `FollowersLeak${suffix}`;
    const dmTag = `DmLeak${suffix}`;
    const kbTag = `KbLeak${suffix}`;
    const followersText = `#${followersTag} Secret followers only note ${suffix}`;
    const dmText = `#${dmTag} Secret direct message note ${suffix}`;
    const kbText = `#${kbTag} Secret KB only note ${suffix}`;

    await page.setViewportSize({ width: 1400, height: 900 });
    await authenticateWithCookie(page, 'e2e-owner-token-0123456789abcdef', '/');
    await expect.poll(() => page.evaluate(() => window.claireDebug && window.claireDebug.authScope)).toBe('owner');

    await page.goto('/syndication?stage=collect', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('#client-vis-filters')).toBeVisible();
    await expect(page.locator('#btn-note-new')).toBeVisible();

    const postNoteAndCaptureId = async () => {
      const [resp] = await Promise.all([
        page.waitForResponse((r) => r.url().endsWith('/api/federation/notes') && r.request().method() === 'POST'),
        page.locator('#btn-note-compose').click(),
      ]);
      expect(resp.status()).toBe(201);
      const payload = await resp.json();
      expect(payload.note && payload.note.id).toBeTruthy();
      createdNoteIds.push(String(payload.note.id));
      return payload;
    };

    try {
      // 1. Compose a followers-only note via the Syndication compose UI (persisted in real DB).
      await page.locator('#btn-note-new').click();
      const panel = page.locator('#panel-note-compose');
      await expect(panel).toBeVisible();
      await page.locator('#note-compose-visibility').selectOption('followers');
      await expect(page.locator('#note-compose-quote-policy-wrap')).toBeHidden();
      await page.locator('#note-compose-text').fill(followersText);
      const followersCreated = await postNoteAndCaptureId();
      expect(followersCreated.note.visibility).toBe('followers');
      await expect(panel).toBeHidden();

      // 2. Compose a KB-only note via the Syndication compose UI (loads GET /api/federation/kb-targets, persisted in real DB).
      await page.locator('#btn-note-new').click();
      const [kbResp] = await Promise.all([
        page.waitForResponse((r) => r.url().endsWith('/api/federation/kb-targets') && r.request().method() === 'GET'),
        page.locator('#note-compose-visibility').selectOption('kb'),
      ]);
      expect(kbResp.status()).toBe(200);
      await expect(page.locator('#note-compose-kb-wrap')).toBeVisible();
      await expect(page.locator('#note-compose-kb')).toContainText('Modern History');
      await expect(page.locator('#note-compose-kb-meta')).toContainText(/로컬|Local/);
      await expect(page.locator('#note-compose-kb-meta')).toContainText(/실제|Real/);
      await page.locator('#note-compose-text').fill(kbText);
      const kbCreated = await postNoteAndCaptureId();
      expect(kbCreated.note.visibility).toBe('kb');
      await expect(panel).toBeHidden();

      // 3. Create a real DB direct message (DM) note via API so timeline, filters, reply ceiling, and zero-leakage run against real DB rows.
      const dmApiResp = await page.request.post('/api/federation/notes', {
        headers: { Origin: origin },
        data: {
          content: dmText,
          visibility: 'direct',
          direct_recipients: ['https://remote.example/users/carol'],
        },
      });
      expect(dmApiResp.status()).toBe(201);
      const dmCreated = await dmApiResp.json();
      expect(dmCreated.note.visibility).toBe('direct');
      createdNoteIds.push(String(dmCreated.note.id));

      await page.locator('#btn-client-refresh').click();

      // 4. Verify timeline visibility badges and disabled Boost/Quote on non-public cards.
      const followersCard = page.locator('#client-list .synd-post', { hasText: followersText });
      const dmCard = page.locator('#client-list .synd-post', { hasText: dmText });
      const kbCard = page.locator('#client-list .synd-post', { hasText: kbText });
      await expect(followersCard.locator('[data-vis-badge="followers"]')).toBeVisible();
      await expect(dmCard.locator('[data-vis-badge="direct"]')).toBeVisible();
      await expect(kbCard.locator('[data-vis-badge="kb"]')).toContainText('KB: Modern History');

      for (const card of [followersCard, dmCard, kbCard]) {
        await expect(card.locator('[data-api-action="boost"]')).toBeDisabled();
        await expect(card.locator('[data-api-action="quote"]')).toBeDisabled();
        await expect(card.locator('[data-api-action="reply"]')).toBeEnabled();
        await expect(card.locator('[data-api-action="favourite"]')).toBeEnabled();
      }

      // 5. Verify timeline visibility filter pills pass ?visibility= and filter rows.
      const [dmFilterResp] = await Promise.all([
        page.waitForResponse((r) => r.url().includes('/api/federation/timeline') && r.url().includes('visibility=direct')),
        page.locator('#client-vis-filters [data-vis-filter="direct"]').click(),
      ]);
      expect(dmFilterResp.status()).toBe(200);
      await expect(dmCard).toBeVisible();
      await expect(followersCard).toHaveCount(0);
      await expect(kbCard).toHaveCount(0);

      const [kbFilterResp] = await Promise.all([
        page.waitForResponse((r) => r.url().includes('/api/federation/timeline') && r.url().includes('visibility=kb')),
        page.locator('#client-vis-filters [data-vis-filter="kb"]').click(),
      ]);
      expect(kbFilterResp.status()).toBe(200);
      await expect(kbCard).toBeVisible();
      await expect(dmCard).toHaveCount(0);

      await Promise.all([
        page.waitForResponse((r) => r.url().includes('/api/federation/timeline') && !r.url().includes('visibility=')),
        page.locator('#client-vis-filters [data-vis-filter=""]').click(),
      ]);
      await expect(followersCard).toBeVisible();
      await expect(dmCard).toBeVisible();
      await expect(kbCard).toBeVisible();

      // 6. Verify reply ceiling locking on direct, kb, and followers items.
      await dmCard.locator('[data-api-action="reply"]').click();
      await expect(panel).toBeVisible();
      await expect(page.locator('#note-compose-visibility')).toHaveValue('direct');
      await expect(page.locator('#note-compose-visibility')).toBeDisabled();
      await expect(page.locator('#note-compose-ceiling-hint')).toBeVisible();
      await panel.locator('[data-close-compose="1"]').first().click();

      await kbCard.locator('[data-api-action="reply"]').click();
      await expect(panel).toBeVisible();
      await expect(page.locator('#note-compose-visibility')).toHaveValue('kb');
      await expect(page.locator('#note-compose-visibility')).toBeDisabled();
      await expect(page.locator('#note-compose-kb')).toBeDisabled();
      await expect(page.locator('#note-compose-ceiling-hint')).toBeVisible();
      await panel.locator('[data-close-compose="1"]').first().click();

      await followersCard.locator('[data-api-action="reply"]').click();
      await expect(panel).toBeVisible();
      await expect(page.locator('#note-compose-visibility')).toHaveValue('followers');
      await expect(page.locator('#note-compose-visibility')).toBeEnabled();
      await expect(page.locator('#note-compose-visibility option[value="public"]')).toBeDisabled();
      await expect(page.locator('#note-compose-visibility option[value="kb"]')).toBeDisabled();
      await expect(page.locator('#note-compose-visibility option[value="followers"]')).toBeEnabled();
      await expect(page.locator('#note-compose-visibility option[value="direct"]')).toBeEnabled();
      await expect(page.locator('#note-compose-ceiling-hint')).toBeVisible();
      await panel.locator('[data-close-compose="1"]').first().click();

      await expectNoRawKeys(page, '#panel-client');

      // 7. Verify zero leakage on User Home (/@handle), /tags/{tag}, and anonymous API/AP fetches.
      await page.goto('/@e2eadmin/', { waitUntil: 'domcontentloaded' });
      await expect(page.locator('#home-ap-profile')).toBeVisible();
      // User Home must NOT expose non-public selectors.
      await expect(page.locator('#note-compose-visibility')).toHaveCount(0);
      await expect(page.locator('#uh-inline-note-panel select[name="visibility"]')).toHaveCount(0);
      const homeText = await page.locator('#home-ap-timeline').innerText().catch(() => '');
      expect(homeText).not.toContain(followersText);
      expect(homeText).not.toContain(dmText);
      expect(homeText).not.toContain(kbText);

      const ownerHomeTl = await page.request.get('/@e2eadmin/home-timeline?limit=40');
      expect(ownerHomeTl.status()).toBe(200);
      const ownerHomeBody = await ownerHomeTl.text();
      expect(ownerHomeBody).not.toContain(followersTag);
      expect(ownerHomeBody).not.toContain(dmTag);
      expect(ownerHomeBody).not.toContain(kbTag);

      // Anonymous context checks (zero leakage to unauthenticated callers).
      const anonCtx = await browser.newContext();
      try {
        const anonHomeTl = await anonCtx.request.get(`${origin}/@e2eadmin/home-timeline?limit=40`);
        const anonHomeText = await anonHomeTl.text();
        expect(anonHomeText).not.toContain(followersTag);
        expect(anonHomeText).not.toContain(dmTag);
        expect(anonHomeText).not.toContain(kbTag);

        for (const tag of [followersTag, dmTag, kbTag]) {
          const tagResp = await anonCtx.request.get(`${origin}/tags/${tag}`);
          const tagBody = await tagResp.text();
          expect(tagBody).not.toContain(followersText);
          expect(tagBody).not.toContain(dmText);
          expect(tagBody).not.toContain(kbText);
        }

        const anonTimeline = await anonCtx.request.get(`${origin}/api/federation/timeline`);
        expect([401, 403, 404]).toContain(anonTimeline.status());

        for (const created of [followersCreated, dmCreated, kbCreated]) {
          const objPath = `/ap/objects/${created.note.id}`;
          const apResp = await anonCtx.request.get(`${origin}${objPath}`, {
            headers: { Accept: 'application/activity+json' },
            maxRedirects: 0,
          });
          expect([401, 403, 404, 406]).toContain(apResp.status());
          const htmlResp = await anonCtx.request.get(`${origin}${objPath}`, {
            headers: { Accept: 'text/html' },
            maxRedirects: 0,
          });
          expect([401, 403, 404, 406]).toContain(htmlResp.status());
        }
      } finally {
        await anonCtx.close();
      }
    } finally {
      for (const noteId of createdNoteIds) {
        await request.delete(`/api/federation/notes/${noteId}`, {
          headers: { Cookie: 'claire_session=e2e-owner-token-0123456789abcdef', Origin: origin },
        }).catch(() => {});
      }
    }

    expect(errors).toEqual([]);
  });

  test('direct compose requires >= 1 recipient and supports @handle autocomplete', async ({ page }) => {
    const errors = watchErrors(page);
    const posted = [];
    const suggestionQueries = [];

    await page.setViewportSize({ width: 1400, height: 900 });
    await authenticateWithCookie(page, 'e2e-fedcompose-token-0123456789abc', '/');
    await expect.poll(() => page.evaluate(() => window.claireDebug && window.claireDebug.authScope)).toBe('owner');

    await page.route('**/api/federation/mention-suggestions?**', (route) => {
      const url = new URL(route.request().url());
      suggestionQueries.push(url.searchParams.get('q') || '');
      return json(route, {
        suggestions: [{ handle: '@carol@remote.example', name: 'Carol', source: 'following' }],
      });
    });
    await page.route('**/api/federation/notes', (route) => {
      const body = route.request().postDataJSON();
      posted.push(body);
      return json(route, { note: { id: '991', visibility: body.visibility }, item_id: '991' }, 201);
    });

    await page.goto('/syndication?stage=collect', { waitUntil: 'domcontentloaded' });
    await page.locator('#btn-note-new').click();
    const panel = page.locator('#panel-note-compose');
    await expect(panel).toBeVisible();

    await page.locator('#note-compose-visibility').selectOption('direct');
    await expect(page.locator('#note-compose-direct-wrap')).toBeVisible();
    await page.locator('#note-compose-text').fill('Private hello');

    // Submitting with 0 recipients must fail inline without calling POST /api/federation/notes.
    await page.locator('#btn-note-compose').click();
    await expect(page.locator('#note-compose-msg')).not.toBeEmpty();
    expect(posted).toEqual([]);

    // Type query to trigger autocomplete, pick suggestion, and submit.
    const dmInput = page.locator('#note-compose-direct-mentions .mention-field-input');
    await dmInput.fill('carol');
    const listbox = page.locator('#note-compose-direct-mentions .mention-field-list');
    await expect(listbox).toBeVisible();
    await expect(listbox.getByRole('option')).toHaveCount(1);
    await dmInput.press('Enter');
    await expect(page.locator('#note-compose-direct-mentions .mention-chip-label')).toHaveText(['@carol@remote.example']);

    await page.locator('#btn-note-compose').click();
    await expect(panel).toBeHidden();
    expect(suggestionQueries).toContain('carol');
    expect(posted).toEqual([{
      content: 'Private hello',
      visibility: 'direct',
      direct_recipients: ['@carol@remote.example'],
    }]);
    expect(errors).toEqual([]);
  });
});

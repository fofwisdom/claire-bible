// FEP-22cd publisher translation attribution badge ("원문 서버 제공 번역" / "Publisher translation")
// and Silvercord remote rendition sandboxed translation (?lang= iframe reload without parent DOM injection).
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors, expectNoRawKeys, json } = require('./support/console_pages');

const DOC_PATH = '/silvercord/23456789abcdefgh';
const DOC_OBJECT = 'https://claire.example/ap/objects/7001';
const DOC_TITLE = '테스트 문서 1 (핵심 개념)';
const REMOTE_KEY = '0123456789abcdef';
const REMOTE_BODY_IRI = 'https://b.example/ap/objects/8002/body';
const REMOTE_FRAME_PATH = `${DOC_PATH}/renditions/remote/${REMOTE_KEY}`;
const NOW = Math.floor(Date.now() / 1000);

test.describe('FEP-22cd Silvercord remote rendition translation (EN)', () => {
  test.use({ serviceWorkers: 'block', locale: 'en-US' });

  test('Silvercord remote rendition translates via sandboxed iframe ?lang=, shows Publisher translation badge, and never injects remote HTML into parent DOM', async ({ page }) => {
    await page.setViewportSize({ width: 1360, height: 900 });
    const errors = watchErrors(page);
    const translateRequests = [];

    await authenticateOwner(page, 'trsilver01');

    // Inject dc.translation and a remote rendition entry with body_iri & language.
    await page.route((u) => u.pathname === DOC_PATH, async (route) => {
      if (route.request().resourceType() !== 'document') return route.fallback();
      const res = await route.fetch();
      const text = await res.text();
      const match = text.match(/<script id="docdata" type="application\/json">([\s\S]*?)<\/script>/);
      const doc = JSON.parse(match[1]);
      doc.translation = { object: DOC_OBJECT, language: 'ko' };
      doc.silvercord.renditions = [{ template: 'standard', version: 'standard-v1', updated_at: 1800000000, primary: true, url: DOC_PATH }];
      doc.silvercord.rendition = 'standard';
      doc.silvercord.remote_renditions = [{
        key: REMOTE_KEY,
        template: 'concise',
        version: 'concise-v1',
        updated: '2027-01-15T08:05:20Z',
        account: '@bob@b.example',
        domain: 'b.example',
        origin_url: 'https://b.example/silvercord/tok/renditions/concise',
        frame_url: REMOTE_FRAME_PATH,
        opinions_url: `${REMOTE_FRAME_PATH}/opinions`,
        body_iri: REMOTE_BODY_IRI,
        language: 'ja',
        has_publisher_translations: true,
      }];
      const data = JSON.stringify(doc).replace(/</g, '\\u003c').replace(/>/g, '\\u003e').replace(/&/g, '\\u0026');
      return route.fulfill({
        status: res.status(),
        contentType: 'text/html; charset=utf-8',
        body: text.replace(match[0], () => `<script id="docdata" type="application/json">${data}</script>`),
      });
    });

    // Serve sandboxed remote rendition frame with ?lang= support.
    await page.route((u) => u.pathname === REMOTE_FRAME_PATH, (route) => {
      const url = new URL(route.request().url());
      const lang = url.searchParams.get('lang');
      const bodyHtml = lang === 'en'
        ? '<!DOCTYPE html><html lang="en"><body><p id="remote-text">Publisher translated English rendition body.</p></body></html>'
        : '<!DOCTYPE html><html lang="ja"><body><p id="remote-text">Original remote Japanese rendition body.</p></body></html>';
      return route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: bodyHtml });
    });

    // Zero external provider configured (available: false), yet publisher translation works via hasPublisher!
    await page.route((u) => u.pathname === '/api/translations/state', (route) =>
      json(route, { available: false, signed_in: true, provider: null, auto: 'off', auto_modes: ['off', 'unlisted', 'not_first'], languages: ['en'], target_language: 'en' })
    );
    await page.route((u) => u.pathname === '/api/translations', (route) => {
      const body = route.request().postDataJSON();
      if (body.mode === 'auto') {
        return json(route, { translated: false, reason: 'auto_off', source_language: 'ja', target_language: 'en' });
      }
      translateRequests.push(body);
      return json(route, {
        translated: true,
        origin: 'publisher',
        provider: null,
        source_language: 'ja',
        target_language: 'en',
        detected: false,
        cached: true,
        name: 'Remote concise title (Publisher EN)',
        summary: 'Publisher translated abstract (EN).',
        content_html: '<p>UNSAFE_PARENT_INJECTION_MARKER</p><script>window.__remoteXss = 1;</script>',
      });
    });

    await page.goto(DOC_PATH, { waitUntil: 'domcontentloaded' });

    // Switch to remote rendition.
    await page.locator('#sc-rendition-select').selectOption(`remote:${REMOTE_KEY}`);
    const iframe = page.locator('#sc-rendition-body iframe.sc-rendition-frame');
    await expect(iframe).toBeVisible();
    await expect(iframe).toHaveAttribute('src', REMOTE_FRAME_PATH);
    await expect(page.frameLocator('#sc-rendition-body iframe.sc-rendition-frame').locator('#remote-text')).toHaveText('Original remote Japanese rendition body.');

    // Translate control MUST be visible and bound to remote body_iri.
    const control = page.locator('#sc-translate .tr-control');
    await expect(page.locator('#sc-translate')).toBeVisible();
    await expect(control.locator('button')).toHaveText('Translate');

    await control.locator('button').click();
    expect(translateRequests).toEqual([{ object: REMOTE_BODY_IRI, part: 'body', mode: 'manual' }]);

    // Badge shows "Publisher translation" and iframe reloads with ?lang=en.
    await expect(control).toHaveAttribute('data-tr-origin', 'publisher');
    await expect(control.locator('.tr-origin-badge')).toHaveText('Publisher translation');
    await expect(control.locator('button')).toHaveText('Show original');
    await expect(iframe).toHaveAttribute('src', `${REMOTE_FRAME_PATH}?lang=en`);
    await expect(page.frameLocator('#sc-rendition-body iframe.sc-rendition-frame').locator('#remote-text')).toHaveText('Publisher translated English rendition body.');

    // CRITICAL SANDBOX RULE: parent DOM must never receive translated remote rendition HTML.
    await expect(page.locator('#sc-rendition-body')).not.toContainText('UNSAFE_PARENT_INJECTION_MARKER');
    expect(await page.evaluate(() => window.__remoteXss)).toBeUndefined();
    await expect(page.locator('#sc-doc-title-text')).toHaveText('Remote concise title (Publisher EN)');

    // Toggle back to original: iframe src resets to base URL without ?lang= and no second API call.
    await control.locator('button').click();
    await expect(iframe).toHaveAttribute('src', REMOTE_FRAME_PATH);
    await expect(page.frameLocator('#sc-rendition-body iframe.sc-rendition-frame').locator('#remote-text')).toHaveText('Original remote Japanese rendition body.');
    await expect(page.locator('#sc-doc-title-text')).toHaveText(DOC_TITLE);
    expect(translateRequests).toHaveLength(1);

    expect(errors.filter((e) => !e.includes('Service worker is disabled because the context is sandboxed') && !(e.includes('Blocked script execution') && e.includes('/renditions/remote/')))).toEqual([]);
  });
});

test.describe('FEP-22cd Syndication Note publisher translation badge (KO)', () => {
  test.use({ serviceWorkers: 'block', locale: 'ko-KR' });

  test('Syndication Note displays Korean publisher translation badge ("원문 서버 제공 번역") with zero external provider calls', async ({ page }) => {
    await page.setViewportSize({ width: 1400, height: 900 });
    const errors = watchErrors(page);
    const translateRequests = [];
    const noteIri = 'https://remote.example/notes/fep22cd-1';
    const item = {
      id: '701',
      object_iri: noteIri,
      url: 'https://remote.example/@alice/fep22cd-1',
      type: 'Note',
      author: { iri: 'https://remote.example/users/alice', name: 'Alice', handle: '@alice@remote.example' },
      announced_by: null,
      name: null,
      summary: null,
      sensitive: false,
      text: 'これは配信元サーバーが提供する翻訳テストです。',
      lead_mentions: [],
      language: 'ja',
      visibility: 'public',
      target_kb_iri: null,
      target_kb_label: null,
      direct_recipients: [],
      attachments: 0,
      media: [],
      poll: null,
      in_reply_to: null,
      in_timeline: true,
      published_at: NOW - 300,
      updated_at: null,
      received_at: NOW - 200,
      unread: false,
      starred: false,
      mention: false,
      filled: false,
      linked: null,
      favourited: false,
      boosted: false,
      quote: null,
      note: null,
    };

    const counts = { total: 1, unread: 0, starred: 0, mentions: 0, unread_mentions: 0, ingested: 0, published: 0 };
    await page.route('**/api/federation/timeline?**', (route) => json(route, { items: [item], next_max_id: null, counts }));
    await page.route('**/api/federation/following?**', (route) => json(route, { total: 0, limit: 1000, items: [], next_max_id: null }));
    await page.route('**/api/account/federation/blocks?**', (route) => json(route, { total: 0, items: [], next_max_id: null }));
    await page.route('**/api/federation/status', (route) => json(route, { handle: '@e2eadmin@127.0.0.1:8766', actor_id: 'https://claire.example/ap/actors/1', is_actor: true, actor_state: 'active', discoverable: true, followers: { total: 0 }, pending_tasks: 0 }));
    await page.route('**/api/federation/objects?**', (route) => json(route, { total: 0, items: [], next_max_id: null }));
    await page.route('**/api/federation/quotes', (route) => json(route, { requests: [], authorizations: [], counts: { pending: 0, approved: 0 } }));
    await page.route('**/api/translations/state', (route) => json(route, { available: true, signed_in: true, provider: null, auto: 'off', auto_modes: ['off', 'unlisted', 'not_first'], languages: ['ko'], target_language: 'ko' }));
    await page.route('**/api/translations', (route) => {
      const body = route.request().postDataJSON();
      if (body.mode === 'auto') return json(route, { translated: false, reason: 'auto_off', source_language: 'ja', target_language: 'ko' });
      translateRequests.push(body);
      return json(route, {
        translated: true,
        origin: 'publisher',
        provider: null,
        source_language: 'ja',
        target_language: 'ko',
        detected: false,
        cached: true,
        name: null,
        summary: null,
        content_html: '<p>이것은 원문 서버가 제공하는 번역 테스트입니다.</p>',
        plain_text: '이것은 원문 서버가 제공하는 번역 테스트입니다.',
        segments: [[{ text: '이것은 원문 서버가 제공하는 번역 테스트입니다.' }]],
        lead_mentions: [],
        poll_options: [],
        attachment_names: [],
      });
    });

    await authenticateOwner(page, 'trstream01');
    await page.goto('/syndication?stage=collect', { waitUntil: 'domcontentloaded' });

    const card = page.locator('#client-list .synd-post[data-item-id="701"]');
    await expect(card).toBeVisible();
    await card.locator('[data-tr-request]').click();

    expect(translateRequests).toEqual([{ object: noteIri, part: 'post', mode: 'manual' }]);
    await expect(card.locator('.synd-post-text')).toHaveText('이것은 원문 서버가 제공하는 번역 테스트입니다.');
    await expect(card.locator('.tr-control')).toHaveAttribute('data-tr-origin', 'publisher');
    await expect(card.locator('.tr-origin-badge')).toHaveText('원문 서버 제공 번역');
    await expectNoRawKeys(page, '#panel-client');
    expect(errors).toEqual([]);
  });
});

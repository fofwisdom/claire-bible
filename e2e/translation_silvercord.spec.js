// Translation controls of the Silvercord pages (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU4): the document page, its 의견 tab, and the note page.
// The spec answers the two translation routes (GET /api/translations/state, POST /api/translations): the E2E server has no translation service. The server part is in tests/test_translation.py.
// The seed document is not published, thus the spec puts the data of a published object (dc.translation) into the page data, as e2e/renditions.spec.js does for the data of a rendition.
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors, json } = require('./support/console_pages');

test.use({ serviceWorkers: 'block', locale: 'en-US' });

const DOC_PATH = '/silvercord/23456789abcdefgh';
const NOTE_PATH = '/silvercord/56789234abcdefgh';
const DOC_OBJECT = 'https://claire.example/ap/objects/7001';
const DOC_TITLE = '테스트 문서 1 (핵심 개념)';
const STATE = { available: true, signed_in: true, provider: 'deepl', auto: 'off', auto_modes: ['off', 'unlisted', 'not_first'], languages: ['en'], target_language: 'en' };

// The answer of a translation: the fields of POST /api/translations.
function translated(fields) {
  return { translated: true, provider: 'deepl', source_language: 'ko', target_language: 'en', detected: false, cached: false, name: null, summary: null, content_html: '', plain_text: '', segments: [], lead_mentions: [], poll_options: [], attachment_names: [], ...fields };
}

// Give the document page the data of a published object in `language`. `change(doc)` makes more changes to the page data.
async function givePublishedObject(page, language, change) {
  await page.route((u) => u.pathname === DOC_PATH, async (route) => {
    if (route.request().resourceType() !== 'document') return route.fallback();
    const res = await route.fetch();
    const text = await res.text();
    const match = text.match(/<script id="docdata" type="application\/json">([\s\S]*?)<\/script>/);
    const doc = JSON.parse(match[1]);
    doc.translation = { object: DOC_OBJECT, language };
    if (change) change(doc);
    const data = JSON.stringify(doc).replace(/</g, '\\u003c').replace(/>/g, '\\u003e').replace(/&/g, '\\u0026');
    return route.fulfill({ status: res.status(), contentType: 'text/html; charset=utf-8', body: text.replace(match[0], () => `<script id="docdata" type="application/json">${data}</script>`) });
  });
}

// Answer the two translation routes. `requests` gets the body of each POST; `answer(body)` makes the answer of one POST.
async function mockTranslation(page, state, requests, answer) {
  await page.route((u) => u.pathname === '/api/translations/state', (route) => json(route, state));
  await page.route((u) => u.pathname === '/api/translations', (route) => {
    const body = route.request().postDataJSON();
    // The server gives nothing to an automatic request of a reader without the automatic translation, when no translation of the object is stored.
    if (body.mode === 'auto' && state.auto === 'off') return json(route, { translated: false, reason: 'auto_off', source_language: null, target_language: state.target_language });
    requests.push(body);
    return json(route, answer(body));
  });
}

test('a reader translates a document with the button and gets the original back', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  const requests = [];
  await authenticateOwner(page, 'trsilver01');
  await givePublishedObject(page, 'ko');
  // The body of the answer has a script element: the page must clean it as it cleans the original body.
  await mockTranslation(page, STATE, requests, () => translated({ name: 'Test document 1 (core concepts)', content_html: '<h2 id="_part_1">Part 1</h2><p>The translated body of the first test document.</p><script>window.__translationScript = 1;</script>' }));

  await page.goto(DOC_PATH, { waitUntil: 'domcontentloaded' });
  const control = page.locator('#sc-translate .tr-control');
  const body = page.locator('#sc-rendition-body .doc-content');
  await expect(page.locator('#sc-doc-title-text')).toHaveText(DOC_TITLE);
  // The body element names the language of the text.
  await expect(body).toHaveAttribute('lang', 'ko');
  await expect(body).toContainText('섹션 1');
  await expect(control.locator('button')).toHaveText('Translate');
  expect(requests).toEqual([]);

  await control.locator('button').click();
  await expect(control.locator('button')).toHaveText('Show original');
  // The control has new nodes after each change: the focus of the reader stays on its button.
  await expect(control.locator('button')).toBeFocused();
  await expect(control.locator('.tr-status')).toHaveText('Translated from Korean · DeepL');
  expect(requests).toEqual([{ object: DOC_OBJECT, part: 'body', mode: 'manual' }]);
  await expect(page.locator('#sc-doc-title-text')).toHaveText('Test document 1 (core concepts)');
  await expect(page.locator('#sc-doc-title-text')).toHaveAttribute('lang', 'en');
  await expect(body).toHaveAttribute('lang', 'en');
  await expect(body.locator('h2')).toHaveText('Part 1');
  await expect(body).toContainText('The translated body of the first test document.');
  await expect(body).not.toContainText('섹션 1');
  await expect(page.locator('#sc-rendition-body script')).toHaveCount(0);
  expect(await page.evaluate(() => window.__translationScript)).toBeUndefined();

  await control.locator('button').click();
  await expect(control.locator('button')).toHaveText('Show translation');
  await expect(page.locator('#sc-doc-title-text')).toHaveText(DOC_TITLE);
  await expect(body).toHaveAttribute('lang', 'ko');
  await expect(body).toContainText('섹션 1');
  await expect(body).not.toContainText('The translated body of the first test document.');
  // The translation shows again without a second request.
  await control.locator('button').click();
  await expect(body).toContainText('The translated body of the first test document.');
  expect(requests).toHaveLength(1);
  expect(errors).toEqual([]);
});

test('the automatic translation starts for a document in a language outside the list of the reader', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  const requests = [];
  await authenticateOwner(page, 'trsilver01');
  await givePublishedObject(page, 'ko');
  await mockTranslation(page, { ...STATE, auto: 'unlisted', languages: ['en', 'fr'] }, requests, () => translated({ name: 'Automatic title', content_html: '<p>The body that came without a click.</p>' }));

  await page.goto(DOC_PATH, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#sc-rendition-body .doc-content')).toContainText('The body that came without a click.');
  await expect(page.locator('#sc-doc-title-text')).toHaveText('Automatic title');
  await expect(page.locator('#sc-translate .tr-control button')).toHaveText('Show original');
  expect(requests).toEqual([{ object: DOC_OBJECT, part: 'body', mode: 'auto' }]);
  expect(errors).toEqual([]);
});

// The body area can show a rendition of another server in a sandbox frame (e2e/renditions.spec.js). The translation is of the object of the page: its control hides for the frame, and the translation shows again with the rendition of the page.
test('the translation hides for a rendition of another server and shows again with the rendition of the page', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  const requests = [];
  const FRAME_PATH = `${DOC_PATH}/renditions/remote/0123456789abcdef`;
  await authenticateOwner(page, 'trsilver01');
  await givePublishedObject(page, 'ko', (doc) => {
    doc.silvercord.renditions = [{ template: 'standard', version: 'standard-v1', updated_at: 1800000000, primary: true, url: DOC_PATH }];
    doc.silvercord.rendition = 'standard';
    doc.silvercord.remote_renditions = [{ key: '0123456789abcdef', template: 'concise', version: 'concise-v1', updated: '2027-01-15T08:05:20Z', account: '@bob@b.example', domain: 'b.example', origin_url: 'https://b.example/silvercord/tok/renditions/concise', frame_url: FRAME_PATH, opinions_url: `${FRAME_PATH}/opinions` }];
  });
  await page.route((u) => u.pathname === FRAME_PATH, (route) => route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: '<!DOCTYPE html><html lang="ko"><body><p>remote</p></body></html>' }));
  await mockTranslation(page, STATE, requests, () => translated({ name: 'Translated title', content_html: '<p>The translated body.</p>' }));

  await page.goto(DOC_PATH, { waitUntil: 'domcontentloaded' });
  const control = page.locator('#sc-translate .tr-control');
  await control.locator('button').click();
  await expect(page.locator('#sc-rendition-body .doc-content')).toContainText('The translated body.');
  await expect(page.locator('#sc-doc-title-text')).toHaveText('Translated title');

  await page.locator('#sc-rendition-select').selectOption('remote:0123456789abcdef');
  await expect(page.locator('#sc-rendition-body iframe.sc-rendition-frame')).toBeVisible();
  await expect(page.locator('#sc-translate')).toBeHidden();
  await expect(page.locator('#sc-doc-title-text')).toHaveText(DOC_TITLE);

  await page.locator('#sc-rendition-select').selectOption(DOC_PATH);
  await expect(page.locator('#sc-rendition-body iframe')).toHaveCount(0);
  await expect(page.locator('#sc-rendition-body .doc-content')).toContainText('The translated body.');
  await expect(page.locator('#sc-doc-title-text')).toHaveText('Translated title');
  await expect(control.locator('button')).toHaveText('Show original');
  await control.locator('button').click();
  await expect(page.locator('#sc-rendition-body .doc-content')).toContainText('섹션 1');
  expect(requests).toHaveLength(1);
  // The sandbox frame stops the scripts of the test tool: these messages are not errors of the page.
  expect(errors.filter((e) => !e.includes('Service worker is disabled because the context is sandboxed') && !(e.includes('Blocked script execution') && e.includes('/renditions/remote/')))).toEqual([]);
});

test('a visitor without a session gets no translation control', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  const requests = [];
  await givePublishedObject(page, 'ko');
  await mockTranslation(page, { available: false, signed_in: false }, requests, () => ({ translated: false, reason: 'auto_off' }));
  // The page of a visitor has no mark of an account: the scripts send no request for the translation state.
  const stateRequests = [];
  page.on('request', (req) => { if (new URL(req.url()).pathname === '/api/translations/state') stateRequests.push(req.url()); });

  await page.goto(DOC_PATH, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#sc-rendition-body .doc-content')).toContainText('섹션 1');
  await expect(page.locator('#sc-translate')).toBeHidden();
  await expect(page.locator('.tr-control')).toHaveCount(0);
  // The 의견 tab has no control too.
  await page.route((u) => u.pathname === `${DOC_PATH}/opinions`, (route) => json(route, { published: true, object: DOC_OBJECT, opinions: [{ iri: 'https://remote.example/notes/1', parent: DOC_OBJECT, kind: 'reply', local: false, author: { iri: 'https://remote.example/users/dora', name: 'Dora', handle: '@dora@remote.example' }, url: null, summary: null, sensitive: false, language: 'ja', published: 1800000000, text: [[{ text: 'こんにちは' }]], frame_url: null }], counts: { replies: 1, quotes: 0, likes: 0, shares: 0 }, refresh: null, moderation: null, actions: null }));
  await page.locator('#tab-op-top').click();
  await expect(page.locator('#sc-opinions-inner article .op-post-body')).toHaveText('こんにちは');
  await expect(page.locator('.tr-control')).toHaveCount(0);
  expect(requests).toEqual([]);
  expect(stateRequests).toEqual([]);
  expect(errors).toEqual([]);
});

test('an opinion gets its translated text and content warning, and an open content warning stays open', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  const requests = [];
  const REPLY = 'https://remote.example/notes/1';
  await authenticateOwner(page, 'trsilver01');
  await mockTranslation(page, STATE, requests, () => translated({ source_language: 'ja', summary: 'Spoilers', segments: [[{ text: 'Hello, see ' }, { text: 'the paper', href: 'https://example.org/paper' }]], content_html: '<p>Hello, see <a href="https://example.org/paper">the paper</a></p>' }));
  const opinion = (iri, language, text, summary) => ({ iri, parent: DOC_OBJECT, kind: 'reply', local: false, author: { iri: 'https://remote.example/users/dora', name: 'Dora', handle: '@dora@remote.example' }, url: null, summary, sensitive: Boolean(summary), language, published: 1800000000, text: [[{ text }]], frame_url: null });
  await page.route((u) => u.pathname === `${DOC_PATH}/opinions`, (route) => json(route, { published: true, object: DOC_OBJECT, opinions: [opinion(REPLY, 'ja', 'こんにちは、論文を見てください', 'ネタバレ'), opinion('https://remote.example/notes/2', 'en', 'An English reply', null)], counts: { replies: 2, quotes: 0, likes: 0, shares: 0 }, refresh: null, moderation: null, actions: null }));

  await page.goto(DOC_PATH, { waitUntil: 'domcontentloaded' });
  await page.locator('#tab-op-top').click();
  const posts = page.locator('#sc-opinions-inner article.op-post');
  await expect(posts).toHaveCount(2);
  const first = posts.nth(0);
  // An opinion in the language of the reader has no control.
  await expect(posts.nth(1).locator('.tr-control')).toHaveCount(0);
  await expect(first.locator('details.op-cw > summary')).toHaveText('ネタバレ');
  await first.locator('details.op-cw > summary').click();
  await expect(first.locator('.op-post-body')).toHaveAttribute('lang', 'ja');
  await first.locator('.tr-control button').click();
  await expect(first.locator('.tr-control button')).toHaveText('Show original');
  await expect(first.locator('.tr-control button')).toBeFocused();
  await expect(first.locator('.tr-control .tr-status')).toHaveText('Translated from Japanese · DeepL');
  expect(requests).toEqual([{ object: REPLY, part: 'post', mode: 'manual' }]);
  await expect(first.locator('details.op-cw > summary')).toHaveText('Spoilers');
  // The content warning that the reader opened stays open.
  expect(await first.locator('details.op-cw').evaluate((el) => el.open)).toBe(true);
  await expect(first.locator('.op-post-body')).toHaveText('Hello, see the paper');
  await expect(first.locator('.op-post-body')).toHaveAttribute('lang', 'en');
  await expect(first.locator('.op-post-body a')).toHaveAttribute('href', 'https://example.org/paper');
  await expect(first.locator('.op-post-body a')).toHaveAttribute('rel', 'nofollow noopener noreferrer');

  await first.locator('.tr-control button').click();
  await expect(first.locator('.tr-control button')).toHaveText('Show translation');
  await expect(first.locator('details.op-cw > summary')).toHaveText('ネタバレ');
  await expect(first.locator('.op-post-body')).toHaveText('こんにちは、論文を見てください');
  expect(errors).toEqual([]);
});

test('the note page translates the note and gives the original back', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  const requests = [];
  await authenticateOwner(page, 'trsilver01');
  await mockTranslation(page, { ...STATE, languages: ['ko'], target_language: 'ko' }, requests, () => translated({ source_language: 'en', target_language: 'ko', content_html: '<p>Silvercord 의견을 위한 E2E 표본 노트.</p>' }));

  await page.goto(NOTE_PATH, { waitUntil: 'domcontentloaded' });
  const body = page.locator('#ni-body');
  const control = page.locator('#ni-translate .tr-control');
  await expect(body).toHaveText('E2E sample note for Silvercord opinions.');
  await expect(control.locator('button')).toHaveText('Translate');
  await control.locator('button').click();
  await expect(control.locator('button')).toHaveText('Show original');
  await expect(control.locator('button')).toBeFocused();
  expect(requests).toHaveLength(1);
  expect(requests[0]).toMatchObject({ part: 'post', mode: 'manual' });
  expect(requests[0].object).toMatch(/^https?:\/\/[^/]+\/ap\/objects\/95001$/);
  await expect(body).toHaveText('Silvercord 의견을 위한 E2E 표본 노트.');
  await expect(body).toHaveAttribute('lang', 'ko');

  await control.locator('button').click();
  await expect(control.locator('button')).toHaveText('Show translation');
  await expect(body).toHaveText('E2E sample note for Silvercord opinions.');
  expect(await body.getAttribute('lang')).toBeNull();
  expect(errors).toEqual([]);
});

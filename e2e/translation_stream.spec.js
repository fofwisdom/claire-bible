// Translation controls of a post on the User Home and on stage 1 of /syndication (static/js/translation.js, static/js/user_home_ap.js, static/js/syndication_client.js; FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU4).
// The test answers the routes of the home, of the federation client, and of the translation itself, as user_home_interactions.spec.js does, thus it needs no sidecar and no translation service. The tests of the server test the routes.
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors, expectNoRawKeys } = require('./support/console_pages');

const ORIGIN = 'http://127.0.0.1:8766';
const NOW = Math.floor(Date.now() / 1000);
const json = (body, status) => ({ status: status || 200, contentType: 'application/json', body: JSON.stringify(body) });
const STATE = { available: true, signed_in: true, provider: 'deepl', auto: 'off', auto_modes: ['off', 'unlisted', 'not_first'], languages: ['ko', 'en'], target_language: 'ko' };
const SHOW_ORIGINAL = /원문 보기|Show original/;
const TRANSLATE = /^(번역|Translate)$/;
// The answer of the server to an automatic request of a reader without the automatic translation, for a post without a stored translation: no request goes to a service.
const AUTO_OFF = { translated: false, reason: 'auto_off', source_language: null, target_language: 'ko' };

// The answer of POST /api/translations for one post.
function translation(changes) {
  return Object.assign({ translated: true, provider: 'deepl', source_language: 'ja', target_language: 'ko', detected: false, cached: false, name: null, summary: null, content_html: '', plain_text: '', segments: [], lead_mentions: [], poll_options: [], attachment_names: [] }, changes || {});
}

// --- User Home ---------------------------------------------------------------

const actor = { public_id: '900', username: 'alice', display_name: 'Alice', handle: '@alice@127.0.0.1:8766', actor_url: ORIGIN + '/ap/actors/900', profile_url: ORIGIN + '/@alice/', summary: '', activated_at: NOW - 9000, discoverable: true, manually_approves_followers: false, followers_count: 0, following_count: 0, outbox_count: 3 };
const REPLY_IRI = 'https://remote.example/notes/r1';

function post(id, changes) {
  return Object.assign({
    id: String(id), kind: 'Note', object_url: ORIGIN + '/ap/objects/' + id, title: null, summary_text: null, content_html: '<p>Post ' + id + '</p>', share_url: null, document_id: null, source_type: null, published_at: NOW - 600, updated_at: NOW - 600, edited_at: null,
    sensitive: false, cw_summary: null, language: 'en', tags: [], in_reply_to: null, reply_to: null, replies: 0, reply_preview: [], quote_policy: 'public', quote: null, likes: 0, announces: 0, quotes: 0,
  }, changes || {});
}

function homeItems() {
  return [
    post(41, { language: 'ja', content_html: '<p><a href="https://remote.example/@bob" class="u-url mention">@bob</a> こんにちは、世界</p>', replies: 1 }),
    post(42, { language: 'ko', content_html: '<p>안녕하세요</p>' }),
    post(43, { language: 'en', content_html: '<p>Hello world</p>' }),
  ];
}

const HOME_TRANSLATIONS = {
  [ORIGIN + '/ap/objects/41']: translation({ content_html: '<p>안녕, 세계</p>', plain_text: '안녕, 세계', segments: [[{ text: '안녕, 세계' }]] }),
  [REPLY_IRI]: translation({ content_html: '<p>좋은 아침입니다</p>', plain_text: '좋은 아침입니다', segments: [[{ text: '좋은 아침입니다 ' }, { text: 'example.org', href: 'https://example.org/page' }]] }),
};

async function openHome(page, options) {
  const sent = [];
  const stateRequests = [];
  const items = homeItems();
  const reply = { iri: REPLY_IRI, parent: items[0].object_url, depth: 0, kind: 'reply', local: false, origin_kind: 'remote', own_continuation: false, hideable: false, hidden: false, author: { iri: 'https://remote.example/users/dan', name: 'Dan', handle: '@dan@remote.example' }, url: REPLY_IRI, summary: null, sensitive: false, language: 'ja', published: NOW - 300, text: [[{ text: 'おはようございます' }]], lead_mentions: [], attachments: 0, frame_url: null };
  await page.route('**/home-profile', route => route.fulfill(json({ actor, viewer: { account: options.account !== false }, kb_summary: { label: 'KB', is_public: true, documents: 1, entities: 0, relations: 0, last_ingest_at: null } })));
  await page.route('**/home-timeline?**', route => route.fulfill(json({ items, total: items.length, next_max_id: null })));
  await page.route('**/api/federation/posts/states', route => route.fulfill(json({ actor: true, states: {} })));
  await page.route('**/api/account/federation/blocks?**', route => route.fulfill(json({ total: 0, items: [], next_max_id: null })));
  await page.route('**/posts/*/thread', route => route.fulfill(json({ post: items[0], ancestors: [], replies: [reply], counts: { replies: 1, quotes: 0, likes: 0, shares: 0 }, refresh: { id: 'fetch-1', status: 'done', retry: null, result_count: 1 }, moderation: null, actions: null })));
  await page.route('**/api/translations/state', route => {
    stateRequests.push(route.request().method());
    return route.fulfill(json(options.state));
  });
  // options.stored: the posts that have a stored translation on the server (another reader got it).
  const stored = options.stored || [];
  await page.route('**/api/translations', route => {
    const body = route.request().postDataJSON();
    if (body.mode === 'auto' && options.state.auto === 'off' && !stored.includes(body.object)) return route.fulfill(json(AUTO_OFF));
    sent.push(body);
    const answer = HOME_TRANSLATIONS[body.object];
    return route.fulfill(answer ? json(Object.assign({}, answer, { cached: stored.includes(body.object) })) : json({ error: 'not_found' }, 404));
  });
  await authenticateOwner(page, 'trstream01');
  await expect(page.locator('#home-ap-timeline .uh-post')).toHaveCount(3);
  return { sent, stateRequests };
}

// --- Stage 1 of /syndication --------------------------------------------------

const carol = { iri: 'https://remote.example/users/carol', name: 'Carol', handle: '@carol@remote.example' };

function streamItem(id, changes) {
  return Object.assign({
    id: String(id), object_iri: 'https://remote.example/notes/' + id, url: 'https://remote.example/@carol/' + id, type: 'Note', author: carol, announced_by: null, name: null, summary: null, sensitive: false,
    text: 'Text of post ' + id, lead_mentions: [], language: 'en', attachments: 0, media: [], poll: null, in_reply_to: null, in_timeline: true, published_at: NOW - 600 + Number(id), received_at: NOW - 500, unread: false, starred: false, mention: false, filled: false, linked: null, favourited: false, boosted: false, quote: null, note: null,
  }, changes || {});
}

async function openStream(page) {
  const sent = [];
  const japanese = streamItem(51, { language: 'ja', text: '今日は良い天気です', poll: { options: [{ title: 'はい', votes_count: 2 }, { title: 'いいえ', votes_count: 1 }], multiple: false, closed: true, closed_at: NOW - 60, voters_count: 3, own_votes: [] } });
  const korean = streamItem(52, { language: 'ko', text: '한국어 글입니다' });
  const items = [japanese, korean];
  const answer = (route, body, status) => route.fulfill(json(body, status));
  const counts = { total: items.length, unread: 0, starred: 0, mentions: 0, unread_mentions: 0, ingested: 0, published: 0 };
  await page.route('**/api/federation/timeline?**', route => answer(route, { items, next_max_id: null, counts }));
  await page.route(/\/api\/federation\/timeline\/\d+$/, route => {
    const found = items.find(x => x.id === route.request().url().split('/').pop());
    if (!found) return answer(route, { error: 'item_not_found' }, 404);
    const view = Object.assign({}, found, { render_url: '/render/remote/' + found.id + '?t=test', segments: [[{ text: found.text }]] });
    return answer(route, { item: Object.assign({}, view, { links: [] }), thread: [view] });
  });
  await page.route('**/api/federation/timeline/*/context', route => answer(route, { state: 'recent', pending: false }));
  await page.route('**/render/remote/**', route => route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><p id="body">Formatted body</p>' }));
  await page.route('**/api/federation/following?**', route => answer(route, { total: 0, limit: 1000, items: [], next_max_id: null }));
  await page.route('**/api/account/federation/blocks?**', route => answer(route, { total: 0, items: [], next_max_id: null }));
  await page.route('**/api/federation/status', route => answer(route, { handle: '@owner@claire.example', actor_id: 'https://claire.example/ap/actors/1', is_actor: true, actor_state: 'active', discoverable: true, followers: { total: 0 }, pending_tasks: 0 }));
  await page.route('**/api/federation/objects?**', route => answer(route, { total: 0, items: [], next_max_id: null }));
  await page.route('**/api/syndication/mediation', route => answer(route, { contributions: [], bridges: [], worldview_unverified: [], counts: { total: 0, contributions: 0, bridges: 0, worldview_unverified: 0 }, routable_kbs: [] }));
  await page.route('**/api/translations/state', route => answer(route, STATE));
  await page.route('**/api/translations', route => {
    const body = route.request().postDataJSON();
    if (body.mode === 'auto') return answer(route, AUTO_OFF);
    sent.push(body);
    if (body.object !== japanese.object_iri) return answer(route, { error: 'not_found' }, 404);
    return answer(route, translation({ plain_text: '오늘은 날씨가 좋습니다', content_html: '<p>오늘은 날씨가 좋습니다</p>', segments: [[{ text: '오늘은 날씨가 좋습니다 ' }, { text: 'example.org', href: 'https://example.org/page' }]], poll_options: ['예', '아니요'] }));
  });
  await authenticateOwner(page, 'trstream01');
  await page.goto('/syndication?stage=collect', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#client-list .synd-post')).toHaveCount(2);
  return { sent, japanese };
}

test.describe('translation controls of a post', () => {
  // A request that the service worker sends does not go through page.route().
  test.use({ serviceWorkers: 'block' });

  test('the reader translates a post of the User Home with the button and goes back to the original', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const { sent } = await openHome(page, { state: STATE });
    const card = id => page.locator(`#home-ap-timeline .uh-post[data-uh-post-id="${id}"]`);
    const object = ORIGIN + '/ap/objects/41';

    // A post in another language has the button in its meta line. A post in the language of the reader has no control.
    const request = card(41).locator('.uh-post-meta [data-tr-request]');
    await expect(request).toHaveText(TRANSLATE);
    await expect(card(42).locator('.tr-control')).toHaveCount(0);
    await expect(card(43).locator('[data-tr-request]')).toHaveCount(1);
    await expect(card(41).locator('.uh-post-body')).toContainText('こんにちは、世界');
    expect(sent).toEqual([]);

    // The button sends the address of the post. The click does not open the thread of the card.
    await request.click();
    await expect(card(41).locator('.uh-post-body')).toHaveText('안녕, 세계');
    await expect(card(41).locator('.uh-post-body')).toHaveAttribute('lang', 'ko');
    expect(sent).toEqual([{ object, part: 'post', mode: 'manual' }]);
    await expect(page.locator('#home-ap-thread')).toBeHidden();
    // The mention row of the original stays above the translated text. The line of the translation names the language and the service.
    await expect(card(41).locator('.mention-row')).toContainText('@bob');
    await expect(card(41).locator('.tr-control')).toHaveAttribute('data-tr-state', 'shown');
    await expect(card(41).locator('.tr-status')).toContainText('DeepL');
    const toggle = card(41).locator('[data-tr-toggle]');
    await expect(toggle).toHaveText(SHOW_ORIGINAL);
    // The control keeps the focus through the request.
    await expect(toggle).toBeFocused();

    // "Show original" brings the original text back without a request, and "Show translation" shows the stored translation again.
    await toggle.click();
    await expect(card(41).locator('.uh-post-body')).toContainText('こんにちは、世界');
    await expect(card(41).locator('.tr-control')).toHaveAttribute('data-tr-state', 'hidden');
    await card(41).locator('[data-tr-toggle]').click();
    await expect(card(41).locator('.uh-post-body')).toHaveText('안녕, 세계');
    expect(sent).toHaveLength(1);

    // The thread view: the selected post shows the same translation, and a reply has its own control. Enter on the card opens the thread as before.
    await card(41).focus();
    await page.keyboard.press('Enter');
    const thread = page.locator('#home-ap-thread');
    await expect(thread.locator('.uh-th-focus .uh-post-body')).toHaveText('안녕, 세계');
    await expect(thread.locator('.uh-th-focus [data-tr-toggle]')).toHaveText(SHOW_ORIGINAL);
    const reply = thread.locator('.uh-th-reply');
    await expect(reply.locator('.uh-post-body')).toHaveText('おはようございます');
    await reply.locator('[data-tr-request]').click();
    await expect(reply.locator('.uh-post-body')).toContainText('좋은 아침입니다');
    await expect(reply.locator('.uh-post-body a')).toHaveAttribute('href', 'https://example.org/page');
    await expect(reply.locator('[data-tr-toggle]')).toHaveText(SHOW_ORIGINAL);
    expect(sent[1]).toEqual({ object: REPLY_IRI, part: 'post', mode: 'manual' });
    await reply.locator('[data-tr-toggle]').click();
    await expect(reply.locator('.uh-post-body')).toHaveText('おはようございます');
    await expectNoRawKeys(page, '.home-b-scope');
    expect(errors).toEqual([]);
  });

  test('a reader without the automatic translation gets the translation that the server has stored for a post, without a click', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const object = ORIGIN + '/ap/objects/41';
    const { sent } = await openHome(page, { state: STATE, stored: [object] });
    const card = id => page.locator(`#home-ap-timeline .uh-post[data-uh-post-id="${id}"]`);

    // Another reader translated the Japanese post: the server gives its stored translation to the automatic request of the page.
    await expect(card(41).locator('.uh-post-body')).toHaveText('안녕, 세계');
    await expect(card(41).locator('[data-tr-toggle]')).toHaveText(SHOW_ORIGINAL);
    // English is in the list of the reader: the page sends no automatic request for it, and the button stays.
    await expect(card(43).locator('[data-tr-request]')).toHaveText(TRANSLATE);
    await expect(card(43).locator('.uh-post-body')).toHaveText('Hello world');
    expect(sent).toEqual([{ object, part: 'post', mode: 'auto' }]);
    expect(errors).toEqual([]);
  });

  test('the automatic translation of the account translates a post in a language that is not in the list, without a click', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const { sent } = await openHome(page, { state: Object.assign({}, STATE, { auto: 'unlisted' }) });
    const card = id => page.locator(`#home-ap-timeline .uh-post[data-uh-post-id="${id}"]`);

    // The Japanese post starts alone when it is in view.
    await expect(card(41).locator('.uh-post-body')).toHaveText('안녕, 세계');
    await expect(card(41).locator('[data-tr-toggle]')).toHaveText(SHOW_ORIGINAL);
    // English is in the list of the reader: the post has the button, and no request goes out for it.
    await expect(card(43).locator('[data-tr-request]')).toHaveText(TRANSLATE);
    await expect(card(43).locator('.uh-post-body')).toHaveText('Hello world');
    await expect(card(42).locator('.tr-control')).toHaveCount(0);
    expect(sent).toEqual([{ object: ORIGIN + '/ap/objects/41', part: 'post', mode: 'auto' }]);
    expect(errors).toEqual([]);
  });

  test('the reader translates a post of the /syndication stream, in the list and in the thread view', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const { sent, japanese } = await openStream(page);
    const rows = page.locator('#client-list .synd-post');
    const row = rows.nth(0);
    await expect(row.locator('.synd-post-text')).toHaveText('今日は良い天気です');
    await expect(rows.nth(1).locator('.tr-control')).toHaveCount(0);

    // The button of the row sends the address of the post, and the click does not select the row.
    await row.locator('.synd-post-meta [data-tr-request]').click();
    await expect(row.locator('.synd-post-text')).toHaveText('오늘은 날씨가 좋습니다');
    await expect(row.locator('.synd-post-text')).toHaveAttribute('lang', 'ko');
    await expect(row.locator('[data-tr-toggle]')).toHaveText(SHOW_ORIGINAL);
    expect(sent).toEqual([{ object: japanese.object_iri, part: 'post', mode: 'manual' }]);
    await expect(page).not.toHaveURL(/[?&]item=/);

    // The thread view shows the translated paragraphs and poll options as text and links; the page gets no remote HTML.
    await row.locator('.synd-post-text').click();
    const focus = page.locator('#client-reader .synd-th-focus');
    await expect(focus.locator('.synd-th-body')).toContainText('오늘은 날씨가 좋습니다');
    await expect(focus.locator('.synd-th-body a')).toHaveAttribute('href', 'https://example.org/page');
    await expect(focus.locator('.cl-poll-label')).toHaveText(['예', '아니요']);
    await expect(focus.locator('.synd-th-focus-head [data-tr-toggle]')).toHaveText(SHOW_ORIGINAL);

    // "Show original" in the thread view changes the row too: the two views show the same state of the post.
    await focus.locator('[data-tr-toggle]').click();
    await expect(focus.locator('.synd-th-body')).toHaveText('今日は良い天気です');
    await expect(focus.locator('.cl-poll-label')).toHaveText(['はい', 'いいえ']);
    await expect(row.locator('.synd-post-text')).toHaveText('今日は良い天気です');
    expect(sent).toHaveLength(1);

    // The keys of the view work as before: Escape closes the thread.
    await page.keyboard.press('Escape');
    await expect(page.locator('#client-reader .synd-thread')).toHaveCount(0);
    await expectNoRawKeys(page, '#panel-client');
    expect(errors.filter(e => !/sandboxed/.test(e))).toEqual([]);
  });

  test('a visitor without an account sees no translation control on the User Home', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const { sent, stateRequests } = await openHome(page, { account: false, state: { available: false, signed_in: false } });
    await expect(page.locator('#home-ap-timeline .uh-post-body').first()).toContainText('こんにちは、世界');
    // The page has the answer of the state route (the module gives the same answer to each caller), and it still has no control.
    await expect.poll(() => stateRequests.length).toBe(1);
    expect(await page.evaluate(() => window.ClaireTranslation.load().then(state => state.available))).toBe(false);
    await expect(page.locator('.tr-control')).toHaveCount(0);
    await expect(page.locator('[data-tr-request]')).toHaveCount(0);
    expect(sent).toEqual([]);
    expect(errors).toEqual([]);
  });
});

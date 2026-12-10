// Stage 1 of /syndication with the card and thread anatomy of the User Home (prototype docs/design/prototypes/syndication_stream_thread_prototype.html, FEDERATION.md Section 19.3).
// The test answers the federation routes itself, as federation_client.spec.js does. tests/test_e2e_federation_client.py checks the reply_to and segments fields of the real routes.
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors, expectNoRawKeys } = require('./support/console_pages');

const NOW = Math.floor(Date.now() / 1000);
const OWN_ACTOR = 'https://claire.example/ap/actors/1';
const carol = { iri: 'https://remote.example/users/carol', name: 'Carol', handle: '@carol@remote.example' };
const dave = { iri: 'https://other.example/users/dave', name: 'Dave', handle: '@dave@other.example' };
const owner = { iri: OWN_ACTOR, name: 'Owner', handle: '@owner@claire.example' };

function item(id, changes) {
  return Object.assign({
    id: String(id), object_iri: 'https://remote.example/notes/' + id, url: 'https://remote.example/@carol/' + id, type: 'Note', author: carol, announced_by: null, name: null, summary: null, sensitive: false,
    text: 'Text of post ' + id, lead_mentions: [], language: 'en', attachments: 0, in_reply_to: null, in_timeline: true, published_at: NOW - 600 + Number(id), received_at: NOW - 500, unread: true, starred: false, mention: false, filled: false, linked: null, favourited: false, boosted: false, quote: null, note: null,
  }, changes || {});
}

function fixtures() {
  const root = item(30, { author: dave, object_iri: 'https://other.example/notes/30', url: 'https://other.example/@dave/30', text: 'The first post of the conversation', in_timeline: false });
  const reply = item(31, { in_reply_to: root.object_iri, reply_to: { iri: root.object_iri, author: dave, text: 'The first post of the conversation', summary: null }, text: 'A reply with a link' });
  const own = item(32, { author: owner, object_iri: 'https://claire.example/notes/32', url: 'https://claire.example/notes/32', text: 'An own note', unread: false, note: { id: 'n32', content: 'An own note', likes: 2, announces: 1, quotes: 0, edited_at: null } });
  const warned = item(33, { summary: 'Spoiler', sensitive: true, text: '' });
  const answer = item(34, { author: dave, object_iri: 'https://other.example/notes/34', in_reply_to: reply.object_iri, text: 'An answer to the reply', in_timeline: false });
  const branch = item(35, { author: dave, object_iri: 'https://other.example/notes/35', in_reply_to: root.object_iri, text: 'Another branch', in_timeline: false });
  return { root, reply, own, warned, answer, branch };
}

async function setup(page, options) {
  const f = fixtures();
  const items = [f.warned, f.own, f.reply];
  const all = [f.root, f.reply, f.own, f.warned, f.answer, f.branch];
  const calls = { patches: [], favourites: [], deletes: [], details: [] };
  const json = (route, body, status) => route.fulfill({ status: status || 200, contentType: 'application/json', body: JSON.stringify(body) });
  const counts = () => ({ total: items.length, unread: items.filter(x => x.unread).length, starred: items.filter(x => x.starred).length, mentions: 0, unread_mentions: 0, ingested: 0, published: 0 });
  await page.route('**/api/federation/timeline?**', route => json(route, { items, next_max_id: null, counts: counts() }));
  await page.route(/\/api\/federation\/timeline\/\d+$/, route => {
    const id = route.request().url().split('/').pop();
    const found = all.find(x => x.id === id);
    if (!found) return json(route, { error: 'item_not_found' }, 404);
    if (route.request().method() === 'PATCH') {
      const change = route.request().postDataJSON();
      calls.patches.push({ id, change });
      Object.assign(found, change);
      return json(route, { item: found, counts: counts() });
    }
    calls.details.push(id);
    const segs = entry => [[{ text: entry.text }].concat(entry.id === '31' ? [{ text: ' ' }, { text: 'example.org', href: 'https://example.org/page' }] : [])];
    const view = entry => Object.assign({}, entry, { render_url: '/render/remote/' + entry.id + '?t=test', segments: segs(entry) });
    const thread = id === '33' || id === '32' ? [view(found)] : [f.root, f.reply, f.answer, f.branch].map(view);
    return json(route, { item: Object.assign(view(found), { links: [] }), thread });
  });
  await page.route('**/api/federation/timeline/*/context', route => json(route, { state: 'recent', pending: false }));
  await page.route('**/api/federation/timeline/*/favourite', route => {
    const id = route.request().url().split('/').slice(-2)[0];
    calls.favourites.push(route.request().method() + ' ' + id);
    return json(route, { favourited: route.request().method() === 'POST', boosted: false });
  });
  await page.route('**/api/federation/notes/*', route => {
    calls.deletes.push(route.request().method() + ' ' + new URL(route.request().url()).pathname);
    return json(route, { deleted: true });
  });
  await page.route('**/render/remote/**', route => route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><p id="body">Formatted body</p>' }));
  await page.route('**/api/federation/following?**', route => json(route, { total: 0, limit: 1000, items: [], next_max_id: null }));
  await page.route('**/api/account/federation/blocks?**', route => json(route, { total: 0, items: [], next_max_id: null }));
  await page.route('**/api/federation/status', route => json(route, { handle: '@owner@claire.example', actor_id: OWN_ACTOR, is_actor: true, actor_state: 'active', discoverable: true, followers: { total: 0 }, pending_tasks: 0 }));
  await page.route('**/api/federation/objects?**', route => json(route, { total: 0, items: [], next_max_id: null }));
  await page.route('**/api/syndication/mediation', route => json(route, { contributions: [], bridges: [], worldview_unverified: [], counts: { total: 0, contributions: 0, bridges: 0, worldview_unverified: 0 }, routable_kbs: [] }));
  await authenticateOwner(page, (options && options.name) || 'streamthread1');
  return { f, calls };
}

test.describe('stage 1 stream and thread view', () => {
  test.use({ serviceWorkers: 'block' });

  test('a row has the User Home card anatomy, and the thread view puts the selected post between its parents and its replies', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const { calls } = await setup(page);
    await page.goto('/syndication?stage=collect', { waitUntil: 'domcontentloaded' });

    const rows = page.locator('#client-list .synd-post');
    await expect(rows).toHaveCount(3);
    const reply = rows.filter({ hasText: 'A reply with a link' });
    // The reply line names the parent and shows its first lines. The row has the interaction bar of the User Home, the short ingest button, and the menu button.
    await expect(reply.locator('.synd-reply-line')).toContainText('@dave@other.example 님에게 답글');
    await expect(reply.locator('.synd-reply-parent')).toHaveText('The first post of the conversation');
    await expect(reply.locator('.api-bar [data-api-action]')).toHaveCount(5);
    await expect(reply.locator('[data-item-ingest]')).toHaveText('적재');
    await expect(reply.locator('[data-post-menu]')).toHaveAttribute('aria-haspopup', 'menu');
    await expect(reply.locator('.synd-unread-dot')).toHaveAttribute('aria-label', '읽음 표시');
    // An own note shows its counters in the bar.
    const own = rows.filter({ hasText: 'An own note' });
    await expect(own.locator('[data-api-action="favourite"] [data-api-count]')).toHaveText('2');
    await expect(own.locator('[data-api-action="boost"] [data-api-count]')).toHaveText('1');
    await expect(page.locator('#client-reader .synd-empty')).toContainText('단축키: j/k(이동)');

    // The thread view: the parent above with the connector line, the selected post in the middle as text paragraphs (no frame), its reply below, and the other branch closed.
    await reply.locator('.synd-post-text').click();
    await expect(page).toHaveURL(/[?&]item=31(&|$)/);
    await expect(reply).toHaveAttribute('aria-current', 'true');
    const reader = page.locator('#client-reader');
    await expect(reader.locator('.synd-th-title')).toHaveText('글타래');
    await expect(reader.locator('.synd-th-count')).toHaveText('게시물 4개');
    await expect(reader.locator('.synd-th-node.has-line')).toHaveCount(1);
    await expect(reader.locator('.synd-th-node.has-line')).toContainText('The first post of the conversation');
    const focus = reader.locator('.synd-th-focus');
    await expect(focus.locator('.synd-th-body')).toContainText('A reply with a link');
    await expect(focus.locator('.synd-th-body a')).toHaveAttribute('href', 'https://example.org/page');
    await expect(focus.locator('.synd-th-body a')).toHaveAttribute('rel', 'nofollow noopener noreferrer');
    await expect(reader.locator('iframe')).toHaveCount(0);
    await expect(focus.locator('[data-item-ingest]')).toHaveText(/지식베이스에 적재/);
    await expect(reader.locator('.synd-th-sec-head')).toContainText('답글 1');
    await expect(reader.locator('.synd-th-node[style*="--depth:0"]').filter({ hasText: 'An answer to the reply' })).toHaveCount(1);
    const others = reader.locator('details.synd-th-others');
    await expect(others).not.toHaveAttribute('open', '');
    await expect(others.locator('summary')).toHaveText('같은 대화의 다른 글 1개');
    // The formatted body opens only on request, in a sandbox frame.
    await focus.locator('[data-thread-frame]').click();
    await expect(focus.locator('iframe.synd-frame')).toHaveAttribute('sandbox', 'allow-popups allow-popups-to-escape-sandbox');
    await expect(focus.locator('[data-thread-frame]')).toHaveText(/본문 닫기/);
    await focus.locator('[data-thread-frame]').click();
    await expect(reader.locator('iframe')).toHaveCount(0);

    // A click on the parent puts it in the middle.
    await reader.locator('.synd-th-node.has-line .synd-th-body').click();
    await expect(page).toHaveURL(/[?&]item=30(&|$)/);
    await expect(reader.locator('.synd-th-focus')).toContainText('The first post of the conversation');
    await expect(reader.locator('.synd-th-node.has-line')).toHaveCount(0);

    // The like of the bar is the route of the item.
    await reply.locator('.synd-post-text').click();
    await expect(reader.locator('.synd-th-focus')).toContainText('A reply with a link');
    await reply.locator('[data-api-action="favourite"]').click();
    await expect.poll(() => calls.favourites).toContain('POST 31');
    await expect(reply.locator('[data-api-action="favourite"]')).toHaveAttribute('aria-pressed', 'true');
    await expect(reader.locator('.synd-th-focus [data-api-action="favourite"]')).toHaveAttribute('aria-pressed', 'true');

    // The reply of the bar opens the compose panel of the page.
    await reader.locator('.synd-th-focus [data-api-action="reply"]').click();
    await expect(page.locator('#panel-note-compose')).toBeVisible();
    await expect(page.locator('#panel-note-compose-title')).toHaveText('답글');
    await page.locator('#panel-note-compose [data-close-compose]').first().click();
    await expect(page.locator('#panel-note-compose')).toBeHidden();

    // Escape and "← Timeline" close the thread; the focus goes back to the row.
    await page.keyboard.press('Escape');
    await expect(reader.locator('.synd-thread')).toHaveCount(0);
    await expect(page).not.toHaveURL(/[?&]item=/);
    await expect(reply).toBeFocused();
    await expectNoRawKeys(page, '#panel-client');
    // With service workers blocked, the test runner puts its own script into the sandbox frame, and the frame stops it: that is not an error of the page.
    expect(errors.filter(e => !/sandboxed/.test(e))).toEqual([]);
  });

  test('keys move in the list and change the item, and the menu of a post has its commands', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const { calls } = await setup(page, { name: 'streamthread2' });
    await page.goto('/syndication?stage=collect', { waitUntil: 'domcontentloaded' });
    const rows = page.locator('#client-list .synd-post');
    await expect(rows).toHaveCount(3);

    // j opens the first post, j again the next one. u and s change the item.
    await page.locator('body').click({ position: { x: 5, y: 5 } });
    await page.keyboard.press('j');
    await expect(rows.nth(0)).toHaveAttribute('aria-current', 'true');
    await expect(rows.nth(0)).toBeFocused();
    await page.keyboard.press('j');
    await expect(rows.nth(1)).toHaveAttribute('aria-current', 'true');
    await expect(page.locator('#client-reader .synd-th-focus')).toContainText('An own note');
    await page.keyboard.press('u');
    await expect.poll(() => calls.patches.some(p => p.id === '32' && p.change.unread === true)).toBe(true);
    await expect(rows.nth(1)).toHaveClass(/is-unread/);
    await page.keyboard.press('s');
    await expect.poll(() => calls.patches.some(p => p.id === '32' && p.change.starred === true)).toBe(true);
    await expect(rows.nth(1).locator('[data-api-action="bookmark"]')).toHaveAttribute('aria-pressed', 'true');
    await page.keyboard.press('k');
    await expect(rows.nth(0)).toHaveAttribute('aria-current', 'true');

    // The menu of a remote post: the original, the link, the unread state, the block, and the report. The arrow keys move; Escape closes it and gives the focus back.
    const remoteMore = rows.filter({ hasText: 'A reply with a link' }).locator('[data-post-menu]');
    await remoteMore.click();
    const menu = page.locator('#client-post-menu');
    await expect(menu).toBeVisible();
    await expect(remoteMore).toHaveAttribute('aria-expanded', 'true');
    await expect(menu.locator('[role=menuitem]')).toHaveText(['원문', '링크 복사', '읽음 표시', '액터 차단', '신고']);
    await expect(menu.locator('[role=menuitem]').first()).toBeFocused();
    await page.keyboard.press('ArrowDown');
    await expect(menu.locator('[role=menuitem]').nth(1)).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(menu).toBeHidden();
    await expect(remoteMore).toBeFocused();
    // The thread stays open after the Escape of the menu.
    await expect(page.locator('#client-reader .synd-thread')).toHaveCount(1);

    // The menu of an own note: edit and delete. The delete asks again in the menu.
    const ownMore = rows.filter({ hasText: 'An own note' }).locator('[data-post-menu]');
    await ownMore.click();
    await expect(menu.locator('[data-note-edit]')).toHaveText('수정');
    await menu.locator('[data-post-delete-arm]').click();
    await expect(menu).toContainText('이 노트를 삭제할까요?');
    await expect(menu.locator('[data-note-delete-confirm]')).toBeFocused();
    await menu.locator('[data-note-delete-confirm]').click();
    await expect.poll(() => calls.deletes).toContain('DELETE /api/federation/notes/n32');
    await expect(menu).toBeHidden();
    expect(errors).toEqual([]);
  });

  test('on a narrow screen the thread replaces the list, and an address with an item opens its thread', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 390, height: 844 });
    await setup(page, { name: 'streamthread3' });
    await page.goto('/syndication?stage=collect&item=31', { waitUntil: 'domcontentloaded' });
    const reader = page.locator('#client-reader');
    await expect(reader.locator('.synd-th-focus')).toContainText('A reply with a link');
    await expect(page.locator('#client-list-pane')).toBeHidden();
    await expect(page.locator('#client-tree')).toBeHidden();
    await expect(page.locator('#client-thread-title')).toBeFocused();
    await reader.locator('[data-thread-close]').click();
    await expect(page.locator('#client-list-pane')).toBeVisible();
    await expect(page.locator('#client-reader-pane')).toBeHidden();
    await expect(page).not.toHaveURL(/[?&]item=/);
    // The list opens a thread again; the list goes out of view.
    await page.locator('#client-list .synd-post').filter({ hasText: 'An own note' }).locator('.synd-post-text').click();
    await expect(reader.locator('.synd-th-focus')).toContainText('An own note');
    await expect(page.locator('#client-list-pane')).toBeHidden();
    expect(errors).toEqual([]);
  });
});

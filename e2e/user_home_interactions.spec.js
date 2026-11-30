// Controls of a post of the timeline of the User Home: favourite, boost, quote, and bookmark (USER_HOME_ACTIVITYPUB_DESIGN.md Section 5; static/js/ap_interactions.js).
// The server of this test directory is in single mode. This file answers the routes of the home and of the federation client itself, as federation_compose.spec.js does, so that the test needs no sidecar. tests/test_post_interactions.py tests the routes.
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors } = require('./support/console_pages');

const ORIGIN = 'http://127.0.0.1:8766';
const NOW = Math.floor(Date.now() / 1000);
const actor = { public_id: '900', username: 'alice', display_name: 'Alice', handle: '@alice@127.0.0.1:8766', actor_url: ORIGIN + '/ap/actors/900', profile_url: ORIGIN + '/@alice/', summary: '', activated_at: NOW - 9000, discoverable: true, manually_approves_followers: false, followers_count: 0, following_count: 0, outbox_count: 3 };

function post(id, changes) {
  return Object.assign({
    id: String(id), kind: 'Note', object_url: ORIGIN + '/ap/objects/' + id, title: null, summary_text: null, content_html: '<p>Post ' + id + '</p>', share_url: null, document_id: null, source_type: null, published_at: NOW - 600, updated_at: NOW - 600, edited_at: null,
    sensitive: false, cw_summary: null, language: 'en', tags: [], in_reply_to: null, quote_policy: 'public', quote: null, likes: 2, announces: 0, quotes: 0,
  }, changes || {});
}

const json = (body, status) => ({ status: status || 200, contentType: 'application/json', body: JSON.stringify(body) });

async function openHome(page, states) {
  const sent = [];
  const flags = { favourited: false, boosted: false };
  const items = [post(31), post(32, { quote_policy: 'nobody' }), post(33)];
  await page.route('**/home-profile', route => route.fulfill(json({ actor, viewer: { account: states !== null }, kb_summary: { label: 'KB', is_public: true, documents: 1, entities: 0, relations: 0, last_ingest_at: null } })));
  await page.route('**/home-timeline?**', route => route.fulfill(json({ items, total: items.length, next_max_id: null })));
  await page.route('**/api/federation/posts/states', route => {
    sent.push({ method: 'POST', path: '/posts/states', body: route.request().postDataJSON() });
    return route.fulfill(states === null ? json({ error: 'not_found' }, 404) : json(states));
  });
  await page.route('**/api/federation/posts/item', route => {
    const body = route.request().postDataJSON();
    sent.push({ method: 'POST', path: '/posts/item', body });
    return route.fulfill(json({ item_id: '7' + body.object.slice(-2), favourited: false, boosted: false, starred: false, own: false }));
  });
  await page.route('**/api/federation/timeline/*', route => {
    const id = route.request().url().split('/').pop();
    sent.push({ method: route.request().method(), path: '/timeline/' + id, body: route.request().postDataJSON() });
    return route.fulfill(json({ item: { id, starred: route.request().postDataJSON().starred }, counts: {} }));
  });
  await page.route('**/api/federation/timeline/*/*', route => {
    const [id, name] = route.request().url().split('/').slice(-2);
    sent.push({ method: route.request().method(), path: `/timeline/${id}/${name}` });
    flags[name === 'favourite' ? 'favourited' : 'boosted'] = route.request().method() === 'POST';
    return route.fulfill(json(Object.assign({ item_id: id }, flags)));
  });
  await page.route('**/api/federation/notes', route => {
    sent.push({ method: 'POST', path: '/notes', body: route.request().postDataJSON() });
    return route.fulfill(json({ note: { id: '901' }, item_id: '9' }, 201));
  });
  await authenticateOwner(page, 'homeinteract');
  await expect(page.locator('#home-ap-timeline .uh-post')).toHaveCount(3);
  return sent;
}

test.describe('post controls of the User Home timeline', () => {
  // A request that the service worker sends does not go through page.route().
  test.use({ serviceWorkers: 'block' });

  test('an account of this server likes, boosts, bookmarks, and quotes a post by its address', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const own = { item_id: null, favourited: false, boosted: false, starred: false, own: true };
    const sent = await openHome(page, { actor: true, states: { [ORIGIN + '/ap/objects/33']: own } });
    const bar = id => page.locator(`.api-bar[data-api-object="${ORIGIN}/ap/objects/${id}"]`);
    const button = (id, action) => bar(id).locator(`[data-api-action="${action}"]`);
    await expect.poll(() => sent.filter(entry => entry.path === '/posts/states').length).toBeGreaterThan(0);
    expect(sent.find(entry => entry.path === '/posts/states').body.objects).toEqual([31, 32, 33].map(id => ORIGIN + '/ap/objects/' + id));

    // An own post has no favourite, boost, and quote. A post whose author permits no quote has no quote.
    await expect(button(33, 'favourite')).toBeDisabled();
    await expect(button(33, 'boost')).toBeDisabled();
    await expect(button(33, 'quote')).toBeDisabled();
    await expect(button(33, 'bookmark')).toBeEnabled();
    await expect(button(32, 'quote')).toBeDisabled();
    await expect(button(32, 'favourite')).toBeEnabled();

    // Like: the item of the address first, then the route of the item. The control is a toggle, and the count changes at once.
    await expect(button(31, 'favourite')).toHaveAttribute('aria-pressed', 'false');
    await button(31, 'favourite').click();
    await expect(button(31, 'favourite')).toHaveAttribute('aria-pressed', 'true');
    await expect(button(31, 'favourite').locator('[data-api-count]')).toHaveText('3');
    await button(31, 'boost').click();
    await expect(button(31, 'boost')).toHaveAttribute('aria-pressed', 'true');
    await expect(button(31, 'boost').locator('[data-api-count]')).toHaveText('1');
    await button(31, 'bookmark').click();
    await expect(button(31, 'bookmark')).toHaveAttribute('aria-pressed', 'true');
    await button(31, 'favourite').click();
    await expect(button(31, 'favourite')).toHaveAttribute('aria-pressed', 'false');
    await expect(button(31, 'favourite').locator('[data-api-count]')).toHaveText('2');

    // Quote: the dialog of the module sends a note with the item as quote_of.
    await button(31, 'quote').click();
    const dialog = page.locator('dialog.api-quote');
    await expect(dialog).toBeVisible();
    await dialog.locator('textarea').fill('Worth a read.');
    await dialog.locator('button[type="submit"]').click();
    await expect(dialog).toBeHidden();
    await expect(bar(31).locator('.api-msg')).not.toBeEmpty();

    expect(sent.filter(entry => entry.path !== '/posts/states')).toEqual([
      { method: 'POST', path: '/posts/item', body: { object: ORIGIN + '/ap/objects/31' } },
      { method: 'POST', path: '/timeline/731/favourite' },
      { method: 'POST', path: '/timeline/731/boost' },
      { method: 'PATCH', path: '/timeline/731', body: { starred: true } },
      { method: 'DELETE', path: '/timeline/731/favourite' },
      { method: 'POST', path: '/notes', body: { content: 'Worth a read.', quote_of: '731' } },
    ]);
    expect(errors).toEqual([]);
  });

  test('a visitor without an account gets the dialog of the remote interaction and no bookmark', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const sent = await openHome(page, null);
    const bar = page.locator(`.api-bar[data-api-object="${ORIGIN}/ap/objects/31"]`);
    await expect(bar.locator('[data-api-action="bookmark"]')).toBeHidden();
    await bar.locator('[data-api-action="boost"]').click();
    const dialog = page.locator('dialog.api-remote');
    await expect(dialog).toBeVisible();
    await expect(dialog.locator('.api-address')).toHaveText(ORIGIN + '/ap/objects/31');
    const open = dialog.locator('button[type="submit"]');
    await expect(open).toBeDisabled();
    await dialog.locator('input[name="domain"]').fill('https://mastodon.example/home');
    await expect(open).toBeEnabled();
    // The test records the address in place of a new window: the server of the visitor does not exist.
    await page.evaluate(() => { window.open = (url) => { window.__opened = url; return null; }; });
    await open.click();
    expect(await page.evaluate(() => window.__opened)).toBe('https://mastodon.example/authorize_interaction?uri=' + encodeURIComponent(ORIGIN + '/ap/objects/31'));
    await expect(dialog).toBeHidden();
    // No request of an account goes out for a visitor: the answer of the home tells that the viewer has no account.
    expect(sent).toEqual([]);
    expect(errors).toEqual([]);
  });
});

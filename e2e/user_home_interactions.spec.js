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

  test('an account of this server replies, likes, boosts, bookmarks, and quotes a post by its address', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const sent = await openHome(page, { actor: true, states: {} });
    const bar = id => page.locator(`.api-bar[data-api-object="${ORIGIN}/ap/objects/${id}"]`);
    const button = (id, action) => bar(id).locator(`[data-api-action="${action}"]`);
    await expect.poll(() => sent.filter(entry => entry.path === '/posts/states').length).toBeGreaterThan(0);
    expect(sent.find(entry => entry.path === '/posts/states').body.objects).toEqual([31, 32, 33].map(id => ORIGIN + '/ap/objects/' + id));

    // Each post has the five controls. A post whose author permits no quote has no quote.
    for (const action of ['reply', 'boost', 'favourite', 'quote', 'bookmark']) await expect(button(33, action)).toBeEnabled();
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

    // Quote and reply: inline compose panel sends a note with the item as quote_of or in_reply_to (zero modal dialogs).
    const panel = page.locator('.api-panel.api-compose');
    await button(31, 'quote').click();
    await expect(panel).toBeVisible();
    await expect(page.locator('dialog[open]')).toHaveCount(0);
    await panel.locator('textarea').fill('Worth a read.');
    await panel.locator('button[type="submit"]').click();
    await expect(panel).toBeHidden();
    await expect(bar(31).locator('.api-msg')).not.toBeEmpty();
    await button(31, 'reply').click();
    await expect(panel).toBeVisible();
    await expect(panel.locator('textarea')).toHaveValue('');
    await panel.locator('textarea').fill('I agree.');
    await panel.locator('button[type="submit"]').click();
    await expect(panel).toBeHidden();

    expect(sent.filter(entry => entry.path !== '/posts/states')).toEqual([
      { method: 'POST', path: '/posts/item', body: { object: ORIGIN + '/ap/objects/31' } },
      { method: 'POST', path: '/timeline/731/favourite' },
      { method: 'POST', path: '/timeline/731/boost' },
      { method: 'PATCH', path: '/timeline/731', body: { starred: true } },
      { method: 'DELETE', path: '/timeline/731/favourite' },
      { method: 'POST', path: '/notes', body: { content: 'Worth a read.', quote_of: '731' } },
      { method: 'POST', path: '/notes', body: { content: 'I agree.', in_reply_to: '731' } },
    ]);
    expect(errors).toEqual([]);
  });

  test('a visitor without an account gets the Activity Intents of the home server (FEP-3b86) and no bookmark', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const asked = [];
    const prefix = 'https://social.example.org';
    await page.route('**/api/federation/intents?**', route => {
      const account = new URL(route.request().url()).searchParams.get('account');
      asked.push(account);
      if (account.includes('none')) return route.fulfill(json({ error: 'account_not_found' }, 404));
      return route.fulfill(json({ account, host: 'social.example.org', intents: { Like: prefix + '/intents/like?id={object}&done={on-success}', Create: prefix + '/share{?inReplyTo,content}', Object: prefix + '/open?uri={object}' }, subscribe: prefix + '/authorize_interaction?uri={uri}' }));
    });
    const sent = await openHome(page, null);
    const object = ORIGIN + '/ap/objects/31';
    const encoded = encodeURIComponent(object);
    const bar = page.locator(`.api-bar[data-api-object="${object}"]`);
    await expect(bar.locator('[data-api-action="bookmark"]')).toBeHidden();
    // The test records the address in place of a new window: the server of the visitor does not exist.
    await page.evaluate(() => { window.__opened = []; window.open = (url) => { window.__opened.push(url); return null; }; });
    const panel = page.locator('.api-panel.api-remote');
    const open = panel.locator('button[type="submit"]');
    const act = async (action, account) => {
      await bar.locator(`[data-api-action="${action}"]`).click();
      await expect(panel).toBeVisible();
      await expect(page.locator('dialog[open]')).toHaveCount(0);
      await expect(panel.locator('.api-address')).toHaveText(object);
      if (account !== undefined) await panel.locator('input[name="account"]').fill(account);
      await open.click();
      await expect(panel).toBeHidden();
    };

    await bar.locator('[data-api-action="favourite"]').click();
    await expect(open).toBeDisabled();
    await panel.locator('button', { hasText: /닫기|Close/ }).click();
    // The like has its intent. The boost has none on this server: the Object intent opens the post. The reply is Create with inReplyTo. The quote opens the post.
    await act('favourite', '@ben@social.example.org');
    // The dialog keeps the ID of the visitor.
    await act('boost');
    await act('reply');
    await act('quote');
    // An ID without a WebFinger document, and a domain only: the fixed path of the server.
    await act('boost', '@none@other.example.org');
    await act('boost', 'https://mastodon.example.org/home');
    expect(await page.evaluate(() => window.__opened)).toEqual([
      `${prefix}/intents/like?id=${encoded}&done=${encodeURIComponent('(close)')}`,
      `${prefix}/open?uri=${encoded}`,
      `${prefix}/share?inReplyTo=${encoded}`,
      `${prefix}/open?uri=${encoded}`,
      `https://other.example.org/authorize_interaction?uri=${encoded}`,
      `https://mastodon.example.org/authorize_interaction?uri=${encoded}`,
    ]);
    expect(asked).toEqual(['@ben@social.example.org', '@ben@social.example.org', '@ben@social.example.org', '@ben@social.example.org', '@none@other.example.org']);
    // No request of an account goes out for a visitor: the answer of the home tells that the viewer has no account.
    expect(sent).toEqual([]);
    expect(errors).toEqual([]);
  });
});

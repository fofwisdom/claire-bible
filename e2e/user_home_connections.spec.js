// User Home counter buttons, Option C connections/posts-summary panel, V2 hide_collections, path URLs, and Console switch (USER_HOME_CONNECTIONS_DESIGN.md).
const { test, expect } = require('@playwright/test');
const { authenticateOwner, expectNoRawKeys, watchErrors } = require('./support/console_pages');

const ORIGIN = 'http://127.0.0.1:8766';
const NOW = Math.floor(Date.now() / 1000);

const MONTHS = [
  '2026-01', '2026-02', '2026-03', '2026-04', '2026-05', '2026-06',
  '2026-07', '2026-08', '2026-09', '2026-10', '2026-11', '2026-12',
].map((month, idx) => ({
  month,
  count: (idx % 4) + 1,
  notes: idx % 4,
  articles: 1,
}));

function makeActor(overrides) {
  return Object.assign({
    public_id: '900',
    username: 'e2eadmin',
    display_name: 'E2E Admin',
    handle: '@e2eadmin@127.0.0.1:8766',
    actor_url: ORIGIN + '/ap/actors/900',
    profile_url: ORIGIN + '/@e2eadmin/',
    summary: 'Bio',
    activated_at: NOW - 9000,
    discoverable: true,
    manually_approves_followers: false,
    hide_collections: false,
    followers_count: 2,
    following_count: 1,
    notes_count: 3,
    articles_count: 1,
    outbox_count: 4,
    last_post_at: NOW - 300,
    monthly_posts: MONTHS,
  }, overrides || {});
}

const POST_1 = {
  id: '501',
  kind: 'Note',
  object_url: ORIGIN + '/ap/objects/501',
  title: null,
  summary_text: null,
  content_html: '<p>First note</p>',
  share_url: '/silvercord/23456789abcdefgh',
  document_id: null,
  source_type: null,
  published_at: NOW - 600,
  updated_at: NOW - 600,
  edited_at: null,
  sensitive: false,
  cw_summary: null,
  language: 'ko',
  tags: [],
  in_reply_to: null,
  reply_to: null,
  replies: 0,
  reply_preview: [],
  quote_policy: 'public',
  quote: null,
  likes: 1,
  announces: 0,
  quotes: 0,
};

const POST_2 = {
  id: '502',
  kind: 'Article',
  object_url: ORIGIN + '/ap/objects/502',
  title: 'Article Title',
  summary_text: 'Article summary',
  content_html: '<p>Article summary</p>',
  share_url: '/silvercord/23456789abcdefgi',
  document_id: 'doc-1',
  source_type: 'web',
  published_at: NOW - 900,
  updated_at: NOW - 900,
  edited_at: null,
  sensitive: false,
  cw_summary: null,
  language: 'ko',
  tags: [],
  in_reply_to: null,
  reply_to: null,
  replies: 0,
  reply_preview: [],
  quote_policy: 'public',
  quote: null,
  likes: 0,
  announces: 0,
  quotes: 0,
};

const json = (body, status) => ({ status: status || 200, contentType: 'application/json', body: JSON.stringify(body) });

async function setupRoutes(page, options) {
  const opts = options || {};
  let followers = (opts.followers || [
    {
      id: '11',
      actor_iri: 'https://mastodon.example/users/haneul',
      created_at: NOW - 5000,
      name: '하늘',
      handle: '@haneul@mastodon.example',
      type: 'Person',
      host: 'mastodon.example',
      software: 'Mastodon',
      mutual: true,
      following_state: 'accepted',
    },
    {
      id: '12',
      actor_iri: 'https://forum.example/c/classics',
      created_at: NOW - 2000,
      name: '고전 읽기 모임',
      handle: '@classics@forum.example',
      type: 'Group',
      host: 'forum.example',
      software: 'Lemmy',
      mutual: false,
      following_state: null,
    },
  ]).slice();

  let following = (opts.following || [
    {
      id: '21',
      request: '@haneul@mastodon.example',
      actor_iri: 'https://mastodon.example/users/haneul',
      actor_type: 'Person',
      display_name: '하늘',
      name: '하늘',
      handle: '@haneul@mastodon.example',
      host: 'mastodon.example',
      software: 'Mastodon',
      mutual: true,
      state: 'accepted',
      created_at: NOW - 4000,
      updated_at: NOW - 3900,
    },
  ]).slice();

  const actor = makeActor(opts.actor);
  actor.followers_count = followers.length;
  actor.following_count = following.length;
  const calls = [];

  await page.route('**/home-profile', route => route.fulfill(json({
    actor,
    viewer: { account: opts.visitor ? false : true },
    kb_summary: { label: 'KB', is_public: true, documents: 1, entities: 2, relations: 1, last_ingest_at: NOW - 100 },
  })));
  await page.route('**/home-timeline?**', route => {
    const kind = new URL(route.request().url()).searchParams.get('kind') || 'all';
    calls.push({ path: '/home-timeline', kind });
    const all = [POST_1, POST_2];
    const items = kind === 'all' ? all : all.filter(p => (kind === 'note' ? p.kind === 'Note' : p.kind === 'Article'));
    return route.fulfill(json({ items, total: items.length, next_max_id: null }));
  });
  await page.route('**/api/federation/posts/states', route => route.fulfill(json({ actor: true, states: {} })));
  await page.route('**/posts/*/thread', route => route.fulfill(json({
    post: POST_1,
    ancestors: [],
    replies: [],
    counts: { replies: 0, quotes: 0, likes: 1, shares: 0 },
    refresh: { id: 'f1', status: 'done', retry: null, result_count: 0 },
    moderation: null,
    actions: null,
  })));

  await page.route('**/api/federation/followers**', route => {
    if (route.request().method() === 'DELETE') {
      const body = route.request().postDataJSON();
      calls.push({ method: 'DELETE', path: '/api/federation/followers', body });
      followers = followers.filter(f => f.actor_iri !== body.actor_iri);
      actor.followers_count = followers.length;
      return route.fulfill(json({ removed: true, followers: { total: followers.length } }));
    }
    calls.push({ method: 'GET', path: '/api/federation/followers' });
    return route.fulfill(json({ total: followers.length, items: followers, next_max_id: null }));
  });

  await page.route('**/api/federation/following**', route => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    if (method === 'POST') {
      const body = route.request().postDataJSON();
      calls.push({ method: 'POST', path: '/api/federation/following', body });
      followers.forEach(f => {
        if (f.actor_iri === body.target) f.following_state = 'pending';
      });
      return route.fulfill(json({
        following: { id: '99', request: body.target, actor_iri: body.target, actor_type: null, display_name: null, state: 'pending', created_at: NOW, updated_at: NOW },
        created: true,
      }, 202));
    }
    if (method === 'DELETE') {
      const id = url.pathname.split('/').pop();
      calls.push({ method: 'DELETE', path: '/api/federation/following/' + id });
      following = following.filter(f => String(f.id) !== String(id));
      actor.following_count = following.length;
      return route.fulfill(json({ removed: true }));
    }
    calls.push({ method: 'GET', path: '/api/federation/following', state: url.searchParams.get('state') });
    return route.fulfill(json({ total: following.length, limit: 1000, items: following, next_max_id: null }));
  });

  await page.route('**/home-followers**', route => {
    calls.push({ method: 'GET', path: '/home-followers' });
    if (actor.hide_collections) return route.fulfill(json({ error: 'collections_hidden', hidden: true }, 403));
    const publicItems = followers.map(f => ({ id: f.id, actor_iri: f.actor_iri, name: f.name, handle: f.handle, type: f.type, host: f.host, software: f.software, url: f.actor_iri }));
    return route.fulfill(json({ total: publicItems.length, items: publicItems, next_max_id: null }));
  });
  await page.route('**/home-following**', route => {
    calls.push({ method: 'GET', path: '/home-following' });
    if (actor.hide_collections) return route.fulfill(json({ error: 'collections_hidden', hidden: true }, 403));
    const publicItems = following.map(f => ({ id: f.id, actor_iri: f.actor_iri, name: f.name, handle: f.handle, type: f.actor_type, host: f.host, software: f.software, url: f.actor_iri }));
    return route.fulfill(json({ total: publicItems.length, items: publicItems, next_max_id: null }));
  });

  return { calls, actor };
}

test.describe('User Home connections, posts summary, and visibility controls', () => {
  test.use({ serviceWorkers: 'block' });

  test('owner opens followers in Option C right column, follows back (pending), removes follower with inline confirm, searches, and navigates with j/k/Esc', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const { calls } = await setupRoutes(page);
    await authenticateOwner(page, 'homeconn01');

    const stats = page.locator('#home-ap-profile [data-uh-stat]');
    await expect(stats).toHaveCount(3);
    await expect(stats.nth(0)).toContainText('게시물');
    await expect(stats.nth(1)).toContainText('팔로잉');
    await expect(stats.nth(2)).toContainText('팔로워');

    // Open followers -> right column replaces KB while timeline stays visible
    await stats.nth(2).click();
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-connections-open', '1');
    await expect(page.locator('#home-ap-connections')).toBeVisible();
    await expect(page.locator('#home-ap-timeline')).toBeVisible();
    await expect(page.locator('.home-b-kb')).toBeHidden();
    await expect(page.locator('#uh-cx-title')).toBeFocused();
    await expect.poll(() => new URL(page.url()).pathname.endsWith('/followers')).toBe(true);

    const rows = page.locator('#home-ap-connections .cx-row');
    await expect(rows).toHaveCount(2);
    await expect(rows.nth(0)).toContainText('하늘');
    await expect(rows.nth(0)).toContainText('맞팔로우');
    await expect(rows.nth(1)).toContainText('고전 읽기 모임');
    await expect(rows.nth(1)).toContainText('그룹');
    await expect(rows.nth(0).locator('a[href*="/syndication?stage=collect&lookup="]')).toBeVisible();

    // Follow back transitions asynchronously to pending ("팔로우 요청됨") without incrementing following_count
    await rows.nth(1).locator('[data-uh-cx-follow]').click();
    await expect(rows.nth(1)).toContainText('팔로우 요청됨');
    await expect(stats.nth(1).locator('strong')).toHaveText('1');

    // Search filters client-side while preserving input focus
    const search = page.locator('#uh-cx-search');
    await search.click();
    await search.fill('classics');
    await expect(rows).toHaveCount(1);
    await expect(search).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(search).toHaveValue('');
    await expect(rows).toHaveCount(2);

    // Inline two-step confirm removes follower and updates counter
    await rows.nth(1).locator('[data-uh-cx-arm]').click();
    const confirmBtn = page.locator('#home-ap-connections [data-uh-cx-confirm]');
    await expect(confirmBtn).toBeFocused();
    await confirmBtn.click();
    await expect(rows).toHaveCount(1);
    await expect(stats.nth(2).locator('strong')).toHaveText('1');

    // j moves selection inside connections rows; Esc closes panel and restores focus
    await page.locator('#uh-cx-title').focus();
    await page.keyboard.press('j');
    await expect(rows.nth(0)).toHaveAttribute('aria-current', 'true');
    await expect(rows.nth(0)).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-connections-open', '0');
    await expect(page.locator('#home-ap-connections')).toBeHidden();
    await expect(stats.nth(2)).toBeFocused();

    await expectNoRawKeys(page);
    expect(calls.some(c => c.method === 'POST' && c.path === '/api/federation/following')).toBe(true);
    expect(calls.some(c => c.method === 'DELETE' && c.path === '/api/federation/followers')).toBe(true);
    expect(errors).toEqual([]);
  });

  test('posts summary shows 12-month bar chart, filters timeline, and switches cleanly in narrow layout and browser history', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const { calls } = await setupRoutes(page);
    await authenticateOwner(page, 'homeconn02');

    await page.locator('#home-ap-profile [data-uh-stat="posts"]').click();
    await expect(page.locator('#home-ap-connections .uh-px-bars .uh-px-bar-item')).toHaveCount(12);
    await expect(page.locator('#home-ap-connections .uh-px-last')).toContainText('마지막 발행');

    // Wide screen keeps posts summary open while filtering timeline
    await page.locator('#home-ap-connections [data-uh-px-kind="note"]').click();
    await expect(page.locator('#home-ap-connections')).toBeVisible();
    await expect(page.locator('#home-ap-timeline .uh-post')).toHaveCount(1);

    // Opening thread closes connections panel
    await page.locator('#home-ap-timeline .uh-post').first().click();
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-thread-open', '1');
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-connections-open', '0');

    // Narrow layout swaps timeline for connections and unfollows via inline confirm
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('[data-uh-thread-close]').click();
    await page.locator('#home-ap-profile [data-uh-stat="following"]').click();
    await expect(page.locator('#home-ap-connections')).toBeVisible();
    await expect(page.locator('#home-ap-timeline')).toBeHidden();
    await expect(page.locator('#home-ap-connections .uh-cx-back-tl')).toBeVisible();

    await page.locator('#home-ap-connections [data-uh-cx-arm]').first().click();
    await page.locator('#home-ap-connections [data-uh-cx-confirm]').click();
    await expect(page.locator('#home-ap-connections .cx-empty')).toBeVisible();
    await expect(page.locator('#home-ap-profile [data-uh-stat="following"] strong')).toHaveText('0');

    // Browser Back closes connections panel
    await page.goBack();
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-connections-open', '0');

    await expectNoRawKeys(page);
    expect(calls.some(c => c.path === '/home-timeline' && c.kind === 'note')).toBe(true);
    expect(calls.some(c => c.method === 'DELETE' && c.path === '/api/federation/following/21')).toBe(true);
    expect(errors).toEqual([]);
  });

  test('visitor sees V2 lists when public and static lock counters when hide_collections is true', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    await page.context().clearCookies();
    const { calls } = await setupRoutes(page, { visitor: true, actor: { hide_collections: false } });
    await page.goto('/@e2eadmin/', { waitUntil: 'domcontentloaded' });
    await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('anonymous');

    await page.locator('#home-ap-profile [data-uh-stat="followers"]').click();
    const followerRows = page.locator('#home-ap-connections .cx-row');
    await expect(followerRows).toHaveCount(2);
    await expect(followerRows.first().locator('a', { hasText: '프로필' })).toHaveAttribute('href', 'https://mastodon.example/users/haneul');
    await expect(page.locator('#home-ap-connections [data-uh-cx-follow], #home-ap-connections [data-uh-cx-arm]')).toHaveCount(0);
    await expect(page.locator('#home-ap-connections .cx-foot')).toHaveCount(0);

    await page.locator('#uh-cx-tab-following').click();
    const followingRows = page.locator('#home-ap-connections .cx-row');
    await expect(followingRows).toHaveCount(1);
    await expect(followingRows.first().locator('a', { hasText: '프로필' })).toHaveAttribute('href', 'https://mastodon.example/users/haneul');
    await expect(page.locator('#home-ap-connections [data-uh-cx-follow], #home-ap-connections [data-uh-cx-arm]')).toHaveCount(0);
    await expect(page.locator('#home-ap-connections .cx-foot')).toHaveCount(0);

    expect(calls.some(c => c.path === '/home-followers')).toBe(true);
    expect(calls.some(c => c.path === '/home-following')).toBe(true);
    expect(calls.some(c => c.path.startsWith('/api/federation/'))).toBe(false);

    // Now test hidden collections for visitor
    await page.unrouteAll({ behavior: 'ignoreErrors' });
    await page.context().clearCookies();
    await setupRoutes(page, { visitor: true, actor: { hide_collections: true } });
    await page.goto('/@e2eadmin/', { waitUntil: 'domcontentloaded' });
    await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('anonymous');

    await expect(page.locator('#home-ap-profile [data-uh-stat-static="followers"]')).toBeVisible();
    await expect(page.locator('#home-ap-profile [data-uh-stat-static="following"]')).toBeVisible();
    await expect(page.locator('#home-ap-profile [data-uh-stat="followers"], #home-ap-profile [data-uh-stat="following"]')).toHaveCount(0);
    await expect(page.locator('#home-ap-profile [data-uh-stat="posts"]')).toBeVisible();

    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });

  test('console /account/federation renders native hide_collections switch and saves via PATCH /api/account/profile', async ({ page }) => {
    const errors = watchErrors(page);
    const savedPayloads = [];
    await page.route('**/api/account/profile', route => {
      if (route.request().method() === 'PATCH') {
        const body = route.request().postDataJSON();
        savedPayloads.push(body);
        return route.fulfill(json({ hide_collections: Boolean(body.hide_collections) }));
      }
      return route.fulfill(json({ hide_collections: false }));
    });
    await authenticateOwner(page, 'homeconn05');
    await page.goto('/account/federation', { waitUntil: 'domcontentloaded' });

    const toggle = page.locator('#pref-federation-hide-collections');
    await expect(toggle).toHaveAttribute('type', 'checkbox');
    await expect(toggle).toHaveAttribute('switch', '');
    await toggle.click();

    await expect.poll(() => savedPayloads.length).toBe(1);
    expect(savedPayloads[0]).toEqual({ hide_collections: true });
    await expect(page.locator('[data-federation-hide-collections] [data-settings-result]')).toHaveAttribute('data-state', 'ok');
    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });
});

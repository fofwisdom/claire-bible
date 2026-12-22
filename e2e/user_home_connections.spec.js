// User Home counter buttons, Option C connections/posts-summary panel, V2 hide_collections, path URLs, and Console switch (USER_HOME_CONNECTIONS_DESIGN.md).
const { test, expect } = require('@playwright/test');
const { authenticateOwner, expectNoRawKeys, watchErrors } = require('./support/console_pages');

const ORIGIN = 'http://127.0.0.1:8766';
const NOW = Math.floor(Date.now() / 1000);
const TINY_PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=', 'base64');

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
        if (f.actor_iri === body.target || f.handle === body.target) f.following_state = 'pending';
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

    // Open followers -> center canvas swaps timeline for connections while right KB column stays visible on wide screens
    await stats.nth(2).click();
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-connections-open', '1');
    await expect(page.locator('#home-ap-connections')).toBeVisible();
    await expect(page.locator('#home-ap-timeline')).toBeHidden();
    await expect(page.locator('.home-b-kb')).toBeVisible();
    await expect(page.locator('#uh-cx-title')).toBeFocused();
    await expect.poll(() => new URL(page.url()).pathname.endsWith('/followers')).toBe(true);

    const rows = page.locator('#home-ap-connections .cx-row');
    await expect(rows).toHaveCount(2);
    await expect(rows.nth(0)).toContainText('하늘');
    await expect(rows.nth(0)).toContainText('맞팔로우');
    await expect(rows.nth(1)).toContainText('고전 읽기 모임');
    await expect(rows.nth(1)).toContainText('그룹');
    await expect(rows.nth(0).locator('a[href*="/syndication?stage=collect&lookup="]')).toBeVisible();

    // Follow back on unlocked follower updates immediately within 250ms to "맞팔로우" and increments following_count
    const followStart = Date.now();
    await rows.nth(1).locator('[data-uh-cx-follow]').click();
    await expect(rows.nth(1)).toContainText('맞팔로우', { timeout: 250 });
    expect(Date.now() - followStart).toBeLessThan(250);
    await expect(page.locator('#home-ap-connections .uh-cx-status-msg')).toContainText('맞팔로우했습니다.');
    await expect(rows.nth(1)).not.toContainText('팔로우 요청함');
    await expect(stats.nth(1).locator('strong')).toHaveText('2');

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
    expect(calls.some(c => c.method === 'POST' && c.path === '/api/federation/following' && c.body && c.body.target === '@classics@forum.example')).toBe(true);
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

    // Clicking a kind cell inside posts summary returns to the filtered timeline in the center canvas
    await page.locator('#home-ap-connections [data-uh-px-kind="note"]').click();
    await expect(page.locator('#home-ap-connections')).toBeHidden();
    await expect(page.locator('#home-ap-timeline')).toBeVisible();
    await expect(page.locator('#home-ap-timeline .uh-post')).toHaveCount(1);

    // Opening thread opens in right column while connections remain closed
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
    await expectNoRawKeys(page, '.console-host');
    expect(errors).toEqual([]);
  });

  test('unlocked follow-back updates within 250ms without double-counting and locked follow-back polls pending to approval', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    let unlockedAccepted = false;
    let lockedApproved = false;
    let unlockedRejected = false;
    const followerList = [
      {
        id: '11',
        actor_iri: 'https://mastodon.example/users/haneul',
        created_at: NOW - 5000,
        name: '하늘',
        handle: '@haneul@mastodon.example',
        type: 'Person',
        host: 'mastodon.example',
        software: 'Mastodon',
        locked: false,
        mutual: true,
        following_state: 'accepted',
      },
      {
        id: '12',
        actor_iri: 'https://netsphere.one/users/FoW',
        created_at: NOW - 2000,
        name: 'FoW',
        handle: '@FoW@netsphere.one',
        type: 'Person',
        host: 'netsphere.one',
        software: 'Mastodon',
        locked: false,
        mutual: false,
        following_state: null,
      },
      {
        id: '13',
        actor_iri: 'https://locked.example/users/min',
        created_at: NOW - 1500,
        name: 'Min',
        handle: '@min@locked.example',
        type: 'Person',
        host: 'locked.example',
        software: 'Mastodon',
        locked: true,
        mutual: false,
        following_state: null,
      },
      {
        id: '14',
        actor_iri: 'https://reject.example/users/kim',
        created_at: NOW - 1000,
        name: 'Kim',
        handle: '@kim@reject.example',
        type: 'Person',
        host: 'reject.example',
        software: 'Mastodon',
        locked: false,
        mutual: false,
        following_state: null,
      },
    ];
    let unlockedPolls = 0;
    let lockedPolls = 0;
    let rejectPolls = 0;
    const actor = makeActor({ followers_count: 4, following_count: 1 });
    await page.route('**/api/feeds', route => route.fulfill(json({ feeds: [], folders: [], limit: 1000 })));
    await page.route('**/api/federation/status', route => route.fulfill(json({ handle: actor.handle, actor_id: actor.actor_url, is_actor: true, actor_state: 'active', discoverable: true, followers: { total: 4 }, pending_tasks: 0 })));
    await page.route('**/api/federation/timeline?limit=1', route => route.fulfill(json({ items: [], next_max_id: null, counts: { total: 0, unread: 0, unread_mentions: 0, published: 0 } })));
    await page.route('**/api/syndication/mediation', route => route.fulfill(json({ contributions: [], bridges: [], counts: { total: 0, contributions: 0, bridges: 0 }, routable_kbs: [] })));
    await page.route('**/home-profile', route => route.fulfill(json({ actor, viewer: { account: true }, kb_summary: { label: 'KB', is_public: true, documents: 1, entities: 2, relations: 1, last_ingest_at: NOW - 100 } })));
    await page.route('**/home-timeline?**', route => route.fulfill(json({ items: [POST_1], total: 1, next_max_id: null })));
    await page.route('**/api/federation/posts/states', route => route.fulfill(json({ actor: true, states: {} })));
    await page.route('**/api/federation/followers**', route => {
      if (followerList[1].following_state === 'pending') {
        unlockedPolls += 1;
        if (unlockedPolls >= 2) {
          unlockedAccepted = true;
          followerList[1].mutual = true;
          followerList[1].following_state = 'accepted';
        }
      }
      if (followerList[2].following_state === 'pending') {
        lockedPolls += 1;
        if (lockedPolls >= 2) {
          lockedApproved = true;
          followerList[2].mutual = true;
          followerList[2].following_state = 'accepted';
        }
      }
      if (followerList[3].following_state === 'pending') {
        rejectPolls += 1;
        if (rejectPolls >= 2) {
          unlockedRejected = true;
          followerList[3].following_state = 'rejected';
        }
      }
      return route.fulfill(json({ total: followerList.length, items: followerList, next_max_id: null, hydrating: false }));
    });
    await page.route('**/api/federation/following**', route => {
      if (route.request().method() === 'POST') {
        const body = route.request().postDataJSON();
        const match = followerList.find(f => f.handle === body.target || f.actor_iri === body.target);
        if (match) match.following_state = 'pending';
        return route.fulfill(json({ following: { id: '99', request: body.target, actor_iri: null, actor_type: null, display_name: null, state: 'pending', locked: Boolean(match && match.locked), created_at: NOW, updated_at: NOW }, created: true }, 202));
      }
      return route.fulfill(json({ total: 1, limit: 1, items: [], next_max_id: null }));
    });

    await authenticateOwner(page, 'homeconn03');
    const sidebarFollowingBadge = page.locator('#uh-ap-sidebar [data-uh-nav-view="following"] .uh-sb-badge');
    await expect(sidebarFollowingBadge).toHaveText('1');

    const followingStat = page.locator('#home-ap-profile [data-uh-stat="following"] strong');
    await expect(followingStat).toHaveText('1');
    await page.locator('#home-ap-profile [data-uh-stat="followers"]').click();

    const rows = page.locator('#home-ap-connections .cx-row');
    await expect(rows).toHaveCount(4);

    // 1. Unlocked follow-back updates immediately (<250ms) to 맞팔로우 and increments counter once.
    const t0 = Date.now();
    await rows.nth(1).locator('[data-uh-cx-follow]').click();
    await expect(rows.nth(1)).toContainText('맞팔로우', { timeout: 250 });
    expect(Date.now() - t0).toBeLessThan(250);
    await expect(followingStat).toHaveText('2');
    await expect(sidebarFollowingBadge).toHaveText('2');
    await expect.poll(() => unlockedAccepted, { timeout: 5000 }).toBe(true);
    await expect(followingStat).toHaveText('2');

    // 2. Locked follow-back shows 팔로우 요청함 and waits until approval before incrementing.
    await rows.nth(2).locator('[data-uh-cx-follow]').click();
    await expect(rows.nth(2)).toContainText('팔로우 요청함');
    await expect(followingStat).toHaveText('2');
    await expect.poll(() => lockedApproved, { timeout: 5000 }).toBe(true);
    await expect(rows.nth(2)).toContainText('맞팔로우', { timeout: 5000 });
    await expect(followingStat).toHaveText('3');
    await expect(sidebarFollowingBadge).toHaveText('3');

    // 3. Optimistic unlocked follow-back rolls back counter and shows error if later rejected.
    await rows.nth(3).locator('[data-uh-cx-follow]').click();
    await expect(rows.nth(3)).toContainText('맞팔로우', { timeout: 250 });
    await expect(followingStat).toHaveText('4');
    await expect.poll(() => unlockedRejected, { timeout: 5000 }).toBe(true);
    await expect(followingStat).toHaveText('3', { timeout: 5000 });
    await expect(page.locator('#home-ap-connections .uh-cx-status-msg')).toContainText('팔로우할 수 없습니다.');
    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });

  test('User Home renders avatar, header banner, rel=me fields, canonical handles, and hydrates background updates without losing search focus', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    await page.route('**/media/**', route => route.fulfill({ status: 200, contentType: 'image/png', body: TINY_PNG }));
    const actor = makeActor({
      avatar: { url: '/media/federation/ava-1.png', media_type: 'image/png', width: 400, height: 400, blurhash: null },
      header: { url: '/media/federation/hdr-1.png', media_type: 'image/png', width: 1500, height: 500, blurhash: null },
      fields: [
        { name: 'Blog', value: 'https://blog.example' },
        { name: 'Note', value: 'Hello (paren) https://mastodon.example/@e2e.' },
      ],
    });
    let followerCalls = 0;
    const initialFollowers = [
      {
        id: '11',
        actor_iri: 'https://netsphere.one/users/FoW',
        created_at: NOW - 5000,
        name: 'FoW',
        handle: '@FoW@netsphere.one',
        avatar_url: '/media/remote/fow.png',
        type: 'Person',
        host: 'netsphere.one',
        software: 'Mastodon',
        mutual: true,
        following_state: 'accepted',
      },
      {
        id: '12',
        actor_iri: 'https://mastodon.social/users/barami',
        created_at: NOW - 3000,
        name: null,
        handle: '@barami@mastodon.social',
        avatar_url: null,
        type: 'Person',
        host: 'mastodon.social',
        software: 'Mastodon',
        mutual: false,
        following_state: null,
      },
      {
        id: '13',
        actor_iri: 'https://misskey.kyu.sh/users/anu2z8jxn3uu000c',
        created_at: NOW - 1000,
        name: null,
        handle: null,
        avatar_url: null,
        type: 'Person',
        host: 'misskey.kyu.sh',
        software: 'Misskey',
        mutual: false,
        following_state: null,
      },
    ];

    await setupRoutes(page, { actor, followers: initialFollowers });
    await page.unroute('**/api/federation/followers**');
    await page.route('**/api/federation/followers**', route => {
      followerCalls += 1;
      if (followerCalls >= 2) {
        const hydrated = initialFollowers.map(item => Object.assign({}, item));
        hydrated[2] = Object.assign({}, hydrated[2], { name: 'Kyu', handle: '@kyu@misskey.kyu.sh', avatar_url: '/media/remote/kyu.png' });
        return route.fulfill(json({ total: hydrated.length, items: hydrated, next_max_id: null, hydrating: false }));
      }
      return route.fulfill(json({ total: initialFollowers.length, items: initialFollowers, next_max_id: null, hydrating: true }));
    });

    await authenticateOwner(page, 'homeconn04');

    // Profile card renders header banner, avatar image, timeline xs avatar, and rel="me" fields
    const card = page.locator('#home-ap-profile .uh-profile-card');
    await expect(card).toHaveClass(/has-banner/);
    await expect(card.locator('.uh-profile-banner img[data-uh-banner-img]')).toHaveAttribute('src', '/media/federation/hdr-1.png');
    await expect(card.locator('.uh-avatar.has-img img[data-uh-avatar-img]')).toHaveAttribute('src', '/media/federation/ava-1.png');
    await expect(page.locator('#home-ap-timeline .uh-post .uh-ava.xs img[data-uh-avatar-img]').first()).toHaveAttribute('src', '/media/federation/ava-1.png');

    const fieldsDl = card.locator('dl.uh-profile-fields');
    await expect(fieldsDl.locator('.uh-pf-row')).toHaveCount(2);
    await expect(fieldsDl.locator('a[href="https://blog.example/"]')).toHaveAttribute('rel', 'nofollow noopener noreferrer me');
    await expect(fieldsDl.locator('a[href="https://blog.example/"]')).toHaveAttribute('translate', 'no');
    await expect(fieldsDl.locator('a[href="https://mastodon.example/@e2e"]')).toHaveText('https://mastodon.example/@e2e');

    // Connections rows never show host as display name or raw opaque URL inside .uh-handle-code
    await page.locator('#home-ap-profile [data-uh-stat="followers"]').click();
    const rows = page.locator('#home-ap-connections .cx-row');
    await expect(rows).toHaveCount(3);
    await expect(rows.nth(0).locator('.uh-avatar.has-img img[data-uh-avatar-img]')).toHaveAttribute('src', '/media/remote/fow.png');
    await expect(rows.nth(1).locator('.cx-name')).toContainText('@barami');
    await expect(rows.nth(1).locator('.cx-name')).not.toContainText('mastodon.social');
    await expect(rows.nth(1).locator('.uh-handle-code')).toHaveText('@barami@mastodon.social');
    await expect(rows.nth(2).locator('.cx-name')).toContainText('알 수 없는 계정');
    await expect(rows.nth(2).locator('.cx-name')).not.toContainText('misskey.kyu.sh');
    await expect(rows.nth(2).locator('.cx-sub .uh-handle-code')).toHaveCount(0);
    await expect(rows.nth(2).locator('.cx-sub')).toContainText('misskey.kyu.sh');

    // Background hydration refresh updates row 2 while preserving #uh-cx-search focus and value
    const search = page.locator('#uh-cx-search');
    await search.click();
    await search.fill('fow');
    await expect.poll(() => followerCalls, { timeout: 6000 }).toBeGreaterThanOrEqual(2);
    await expect(search).toBeFocused();
    await expect(search).toHaveValue('fow');
    await page.keyboard.press('Escape');
    await expect(rows.nth(2).locator('.cx-name')).toContainText('Kyu');
    await expect(rows.nth(2).locator('.uh-handle-code')).toHaveText('@kyu@misskey.kyu.sh');
    await expect(rows.nth(2).locator('.uh-avatar.has-img img[data-uh-avatar-img]')).toHaveAttribute('src', '/media/remote/kyu.png');

    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });
});

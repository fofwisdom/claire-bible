// Federation moderation UI (FNU2b / FN7b): /account/federation blocked actors, /syndication remote post Block & Flag, and User Home remote thread Block & Flag.
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, json, watchErrors, expectNoRawKeys } = require('./support/console_pages');

async function signIn(page) {
  await authenticateWithCookie(page, 'e2e-owner-token-0123456789abcdef', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
}

const ORIGIN = 'http://127.0.0.1:8766';
const NOW = Math.floor(Date.now() / 1000);
const CAROL = { iri: 'https://remote.example/users/carol', name: 'Carol <script>window.__pwned = 1</script>', handle: '@carol@remote.example' };
const DAN = { iri: 'https://other.example/users/dan', name: 'Dan', handle: '@dan@other.example' };

test.use({ serviceWorkers: 'block' });

test('/account/federation: per-account blocked actors list, pagination, block, errors, and unblock', async ({ page }) => {
  const errors = watchErrors(page);
  const calls = [];
  const state = {
    blocks: [
      { id: '1', request: '@spam@evil.example', actor_iri: 'https://evil.example/users/spam', display_name: 'Spam <img src=x onerror="window.__pwned = 1">', created_at: NOW - 600 },
    ],
    older: [
      { id: '2', request: '@old@evil.example', actor_iri: 'https://evil.example/users/old', display_name: null, created_at: NOW - 3600 },
    ],
    hasMore: true,
  };

  await page.route('**/api/federation/status', (route) => json(route, { handle: '@owner@claire.example', actor_id: ORIGIN + '/ap/actors/1', is_actor: true, actor_state: 'active', discoverable: true, followers: { total: 0 }, pending_tasks: 0 }));
  await page.route('**/api/federation/followers**', (route) => json(route, { total: 0, items: [], next_max_id: null }));
  await page.route('**/api/account/federation/blocks**', (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const method = req.method();
    if (method === 'GET') {
      const maxId = url.searchParams.get('max_id');
      calls.push({ method, path: url.pathname + url.search });
      if (maxId === '1') {
        state.hasMore = false;
        return json(route, { total: state.blocks.length + state.older.length, items: state.older, next_max_id: null });
      }
      return json(route, { total: state.blocks.length + (state.hasMore ? state.older.length : 0), items: state.blocks, next_max_id: state.hasMore ? '1' : null });
    }
    if (method === 'POST') {
      const body = req.postDataJSON();
      calls.push({ method, path: url.pathname, body });
      if (body.target === '@self@claire.example') return json(route, { error: 'self_block' }, 400);
      if (body.target === '@bad@suspended.example') return json(route, { error: 'blocked_domain' }, 400);
      const added = { id: '3', request: body.target, actor_iri: 'https://remote.example/users/troll', display_name: 'Troll', created_at: NOW };
      state.blocks.unshift(added);
      return json(route, { block: added, created: true }, 202);
    }
    if (method === 'DELETE') {
      const id = url.pathname.split('/').pop();
      calls.push({ method, path: url.pathname });
      state.blocks = state.blocks.filter((b) => b.id !== id);
      state.older = state.older.filter((b) => b.id !== id);
      return json(route, { removed: true });
    }
    return route.fallback();
  });

  await signIn(page);
  await page.goto('/account/federation', { waitUntil: 'domcontentloaded' });

  const card = page.locator('#settings-federation-blocks');
  await expect(card).toBeVisible();
  const rows = card.locator('[data-blocks-tbody] tr');
  await expect(rows).toHaveCount(1);
  await expect(rows.nth(0)).toContainText('https://evil.example/users/spam');
  await expect(rows.nth(0)).toContainText('Spam <img src=x onerror="window.__pwned = 1">');
  expect(await page.evaluate(() => window.__pwned)).toBeUndefined();

  // Pagination: load more
  await card.locator('[data-blocks-more]').click();
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(1)).toContainText('https://evil.example/users/old');
  await expect(card.locator('[data-blocks-more]')).toBeHidden();

  // Error handling for self_block and blocked_domain
  const input = card.locator('#settings-federation-block-target');
  await input.fill('@self@claire.example');
  await card.locator('[data-blocks-submit]').click();
  await expect(card.locator('[data-settings-result]')).toHaveAttribute('data-state', 'error');
  await expect(card.locator('[data-settings-result]')).toContainText('내 계정은 차단할 수 없습니다.');

  await input.fill('@bad@suspended.example');
  await card.locator('[data-blocks-submit]').click();
  await expect(card.locator('[data-settings-result]')).toHaveAttribute('data-state', 'error');
  await expect(card.locator('[data-settings-result]')).toContainText('이 서버가 차단한 도메인입니다.');

  // Block valid actor
  await input.fill('@troll@remote.example');
  await card.locator('[data-blocks-submit]').click();
  await expect(card.locator('[data-settings-result]')).toHaveAttribute('data-state', 'ok');
  await expect(card.locator('[data-settings-result]')).toContainText('액터를 차단했습니다.');
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toContainText('https://remote.example/users/troll');

  // Unblock actor
  await rows.nth(0).locator('[data-block-remove="3"]').click();
  await expect(card.locator('[data-settings-result]')).toHaveAttribute('data-state', 'ok');
  await expect(card.locator('[data-settings-result]')).toContainText('차단을 해제했습니다.');
  await expect(rows).toHaveCount(1);

  await expectNoRawKeys(page, '#console-main');
  expect(calls.some((c) => c.method === 'POST' && c.body && c.body.target === '@troll@remote.example')).toBe(true);
  expect(calls.some((c) => c.method === 'DELETE' && c.path === '/api/account/federation/blocks/3')).toBe(true);
  expect(errors).toEqual([]);
});

test('/syndication: remote posts in timeline and reader support Block/Unblock and Flag report', async ({ page }) => {
  const errors = watchErrors(page);
  const calls = { block: [], unblock: [], report: [] };
  const blocks = [];
  const item = {
    id: '42',
    object_iri: 'https://remote.example/notes/42',
    url: 'https://remote.example/@carol/42',
    type: 'Note',
    author: CAROL,
    announced_by: null,
    name: null,
    summary: null,
    sensitive: false,
    text: 'Remote timeline post',
    language: 'en',
    attachments: 0,
    in_reply_to: null,
    in_timeline: true,
    published_at: NOW - 300,
    updated_at: null,
    received_at: NOW - 200,
    unread: false,
    starred: false,
    favourited: false,
    boosted: false,
    linked: null,
  };
  const COUNTS = { total: 1, unread: 0, starred: 0, mentions: 0, unread_mentions: 0, ingested: 0, published: 0 };

  await page.route('**/api/federation/timeline?**', (route) => json(route, { items: [item], next_max_id: null, counts: COUNTS }));
  await page.route('**/api/federation/timeline/42', (route) => json(route, { item: Object.assign({}, item, { render_url: '/render/remote/42?t=test' }), thread: [Object.assign({}, item, { render_url: '/render/remote/42?t=test' })] }));
  await page.route('**/api/federation/timeline/42/context', (route) => json(route, { state: 'recent', pending: false }));
  await page.route('**/render/remote/**', (route) => route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><html><body><p>Body</p></body></html>' }));
  await page.route('**/api/federation/following?**', (route) => json(route, { total: 0, items: [], next_max_id: null }));
  await page.route('**/api/federation/status', (route) => json(route, { handle: '@owner@claire.example', actor_id: ORIGIN + '/ap/actors/1', is_actor: true, actor_state: 'active', discoverable: true, followers: { total: 0 }, pending_tasks: 0 }));
  await page.route('**/api/federation/objects?**', (route) => json(route, { total: 0, items: [], next_max_id: null }));
  await page.route('**/api/federation/quotes', (route) => json(route, { requests: [], authorizations: [], counts: { pending: 0 } }));
  await page.route('**/api/syndication/mediation', (route) => json(route, { contributions: [], bridges: [], worldview_unverified: [], counts: { total: 0, contributions: 0, bridges: 0, worldview_unverified: 0 }, routable_kbs: [] }));
  await page.route('**/api/account/federation/blocks**', (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (req.method() === 'GET') return json(route, { total: blocks.length, items: blocks, next_max_id: null });
    if (req.method() === 'POST') {
      const body = req.postDataJSON();
      calls.block.push(body);
      const blk = { id: '21', request: body.target, actor_iri: CAROL.iri, display_name: 'Carol', created_at: NOW };
      blocks.push(blk);
      return json(route, { block: blk, created: true }, 202);
    }
    if (req.method() === 'DELETE') {
      const id = url.pathname.split('/').pop();
      calls.unblock.push(id);
      const idx = blocks.findIndex((b) => b.id === id);
      if (idx >= 0) blocks.splice(idx, 1);
      return json(route, { removed: true });
    }
    return route.fallback();
  });
  await page.route('**/api/federation/reports', (route) => {
    const body = route.request().postDataJSON();
    calls.report.push(body);
    if (body.content === 'own') return json(route, { error: 'own_domain' }, 400);
    return json(route, { report: { id: 'rep-42', target: body.target, object_iris: body.object_iris, status: 'queued' } }, 202);
  });

  await signIn(page);
  await page.goto('/syndication?stage=collect', { waitUntil: 'domcontentloaded' });

  const listPost = page.locator('#client-list .synd-post').first();
  await expect(listPost).toBeVisible();
  await listPost.locator('.synd-post-meta').click();

  const readerEntry = page.locator('#client-reader .synd-th-focus');
  await expect(readerEntry).toBeVisible();

  // Block from the selected post of the thread
  await readerEntry.locator('[data-actor-block]').click();
  await expect.poll(() => calls.block).toEqual([{ target: CAROL.iri }]);
  await expect(readerEntry.locator('[data-actor-unblock="21"]')).toBeVisible();

  // Unblock from the menu of the row
  await listPost.locator('[data-post-menu]').click();
  await expect(page.locator('#client-post-menu [data-actor-unblock="21"]')).toHaveText('차단 해제');
  await page.locator('#client-post-menu [data-actor-unblock="21"]').click();
  await expect.poll(() => calls.unblock).toEqual(['21']);
  await expect(page.locator('#client-post-menu')).toBeHidden();
  await expect(readerEntry.locator('[data-actor-block]')).toBeVisible();

  // Report error then success from the selected post
  await readerEntry.locator('[data-report-target]').click();
  const dlg = page.locator('#modal-federation-report');
  await expect(dlg).toHaveAttribute('open', '');
  await dlg.locator('#report-dialog-content').fill('own');
  await dlg.locator('#btn-report-submit').click();
  await expect(dlg.locator('#report-dialog-msg')).toContainText('이 서버 자체에는 연합 신고를 보낼 수 없습니다.');

  await dlg.locator('#report-dialog-content').fill('Off-topic spam');
  await dlg.locator('#btn-report-submit').click();
  await expect(dlg).not.toHaveAttribute('open', '');
  expect(calls.report.at(-1)).toEqual({ target: CAROL.iri, object_iris: [item.object_iri], content: 'Off-topic spam' });

  await expectNoRawKeys(page, '#panel-client');
  expect(errors.filter((text) => !text.includes('sandboxed'))).toEqual([]);
});

test('User Home: remote thread replies support Block/Unblock actor and Flag report', async ({ page }) => {
  const errors = watchErrors(page);
  const calls = { block: [], unblock: [], report: [] };
  const blocks = [];
  const actor = {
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
    followers_count: 1,
    following_count: 1,
    outbox_count: 1,
  };
  const post = {
    id: '502',
    kind: 'Note',
    object_url: ORIGIN + '/ap/objects/502',
    title: null,
    summary_text: null,
    content_html: '<p>Hello thread</p>',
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
    replies: 1,
    reply_preview: [],
    quote_policy: 'public',
    quote: null,
    likes: 0,
    announces: 0,
    quotes: 0,
  };
  const remoteReply = {
    iri: 'https://other.example/statuses/r1',
    parent: post.object_url,
    depth: 0,
    kind: 'reply',
    local: false,
    origin_kind: 'remote',
    own_continuation: false,
    hideable: true,
    hidden: false,
    author: DAN,
    url: 'https://other.example/statuses/r1',
    summary: null,
    sensitive: false,
    language: 'ko',
    published: NOW - 300,
    text: [[{ text: 'Remote reply text' }]],
    lead_mentions: [],
    attachments: 0,
    frame_url: null,
  };

  await page.route('**/home-profile', (route) => json(route, { actor, viewer: { account: true }, kb_summary: { label: 'KB', is_public: true, documents: 1, entities: 1, relations: 0, last_ingest_at: NOW - 100 } }));
  await page.route('**/home-timeline?**', (route) => json(route, { items: [post], total: 1, next_max_id: null }));
  await page.route('**/api/federation/posts/states', (route) => json(route, { actor: true, states: {} }));
  await page.route('**/posts/502/thread', (route) => json(route, { post, ancestors: [], replies: [remoteReply], counts: { replies: 1, quotes: 0, likes: 0, shares: 0 }, refresh: { id: 'f1', status: 'done', retry: null, result_count: 1 }, moderation: { url: '/api/federation/opinions/hide' }, actions: null }));
  await page.route('**/api/account/federation/blocks**', (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (req.method() === 'GET') return json(route, { total: blocks.length, items: blocks, next_max_id: null });
    if (req.method() === 'POST') {
      const body = req.postDataJSON();
      calls.block.push(body);
      const blk = { id: '33', request: body.target, actor_iri: DAN.iri, display_name: 'Dan', created_at: NOW };
      blocks.push(blk);
      return json(route, { block: blk, created: true }, 202);
    }
    if (req.method() === 'DELETE') {
      const id = url.pathname.split('/').pop();
      calls.unblock.push(id);
      const idx = blocks.findIndex((b) => b.id === id);
      if (idx >= 0) blocks.splice(idx, 1);
      return json(route, { removed: true });
    }
    return route.fallback();
  });
  await page.route('**/api/federation/reports', (route) => {
    const body = route.request().postDataJSON();
    calls.report.push(body);
    return json(route, { report: { id: 'rep-uh', target: body.target, object_iris: body.object_iris, status: 'queued' } }, 202);
  });

  await signIn(page);
  await page.locator('#home-ap-timeline .uh-post[data-uh-post-id="502"]').click();
  const replyNode = page.locator('#home-ap-thread .uh-th-reply').first();
  await expect(replyNode).toBeVisible();

  await replyNode.locator('[data-uh-block-actor]').click();
  await expect.poll(() => calls.block).toEqual([{ target: DAN.iri }]);
  await expect(replyNode.locator('[data-uh-unblock-actor="33"]')).toBeVisible();

  await replyNode.locator('[data-uh-unblock-actor="33"]').click();
  await expect.poll(() => calls.unblock).toEqual(['33']);
  await expect(replyNode.locator('[data-uh-block-actor]')).toBeVisible();

  await replyNode.locator('[data-uh-report-target]').click();
  const dlg = page.locator('#uh-report-dialog');
  await expect(dlg).toHaveAttribute('open', '');
  await dlg.locator('#uh-report-content').fill('Flag from user home');
  await dlg.locator('#uh-report-submit').click();
  await expect(dlg).not.toHaveAttribute('open', '');
  expect(calls.report).toEqual([{ target: DAN.iri, object_iris: [remoteReply.iri], content: 'Flag from user home' }]);

  await expectNoRawKeys(page, '#home-ap-thread');
  expect(errors).toEqual([]);
});

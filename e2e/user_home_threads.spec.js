// User Home timeline reply contexts, previews, and right-column/narrow thread panel (USER_HOME_THREADS_DESIGN.md).
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors } = require('./support/console_pages');

const ORIGIN = 'http://127.0.0.1:8766';
const NOW = Math.floor(Date.now() / 1000);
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
  outbox_count: 4,
};

const json = (body, status) => ({ status: status || 200, contentType: 'application/json', body: JSON.stringify(body) });

function makePost(id, changes) {
  return Object.assign({
    id: String(id),
    kind: 'Note',
    object_url: ORIGIN + '/ap/objects/' + id,
    title: null,
    summary_text: null,
    content_html: '<p>Post ' + id + '</p>',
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
    likes: 2,
    announces: 1,
    quotes: 0,
  }, changes || {});
}

function makeReply(iri, author, text, changes) {
  return Object.assign({
    iri,
    parent: ORIGIN + '/ap/objects/502',
    depth: 0,
    kind: 'reply',
    local: false,
    origin_kind: 'remote',
    own_continuation: false,
    hideable: true,
    hidden: false,
    author,
    url: iri,
    summary: null,
    sensitive: false,
    language: 'ko',
    published: NOW - 300,
    text: [[{ text }]],
    lead_mentions: [],
    attachments: 0,
    frame_url: null,
  }, changes || {});
}

const CAROL = { iri: 'https://mastodon.social/users/carol', name: 'Carol', handle: '@carol@mastodon.social' };
const DAN = { iri: 'https://hachyderm.io/users/dan', name: 'Dan', handle: '@dan@hachyderm.io' };
const EUN = { iri: 'https://claire.example/ap/actors/2', name: '은정', handle: '@eun@claire.example' };

const REPLY_1 = makeReply('https://hachyderm.io/statuses/r1', DAN, '첫 번째 답글입니다.');
const REPLY_2 = makeReply('https://claire.example/ap/objects/r2', EUN, '클레어 서버에서의 답글입니다.', { parent: REPLY_1.iri, depth: 1, origin_kind: 'claire' });
const REPLY_3 = makeReply('https://mastodon.social/statuses/r3', CAROL, '깊이 4 테스트 답글입니다.', { parent: REPLY_2.iri, depth: 4 });

const POST_501 = makePost(501, {
  content_html: '<p>그래프는 관계를 따라가는 질문에 강합니다.</p>',
  in_reply_to: 'https://mastodon.social/users/carol/statuses/100',
  reply_to: {
    iri: 'https://mastodon.social/users/carol/statuses/100',
    own: false,
    author: CAROL,
    text: '벡터 DB 없이 지식 그래프만으로 RAG를 하면 어떤 점이 좋을까요?',
    state: 'available',
  },
});

const POST_502 = makePost(502, {
  kind: 'Article',
  title: '지식 그래프와 생성형 AI 연구',
  summary_text: '요약 문장입니다.',
  content_html: '<p>요약 문장입니다.</p>',
  replies: 3,
  reply_preview: [REPLY_1, REPLY_2],
});

const POST_503 = makePost(503, {
  content_html: '<p>(2/2) 이어서 쓰는 노트입니다.</p>',
  in_reply_to: ORIGIN + '/ap/objects/500',
  reply_to: { iri: ORIGIN + '/ap/objects/500', own: true, state: 'available' },
  replies: 1,
  reply_preview: [makeReply('https://claire.example/ap/objects/r7', EUN, '이어진 글에 대한 답글입니다.', { origin_kind: 'claire' })],
});

const POST_504 = makePost(504, {
  content_html: '<p>삭제된 원글에 대한 답글입니다.</p>',
  in_reply_to: 'https://gone.example/statuses/99',
  reply_to: { iri: 'https://gone.example/statuses/99', own: false, state: 'unavailable' },
});

const ALL_ITEMS = [POST_501, POST_502, POST_503, POST_504];

function buildThreadPayload(postId, overrides) {
  const post = ALL_ITEMS.find(item => item.id === String(postId));
  if (!post) return null;
  let ancestors = [];
  let replies = [];
  if (post.id === '501') {
    ancestors = [{
      iri: 'https://mastodon.social/users/carol/statuses/100',
      state: 'available',
      local: false,
      origin_kind: 'remote',
      author: CAROL,
      url: 'https://mastodon.social/@carol/100',
      summary: null,
      sensitive: false,
      language: 'ko',
      published: NOW - 1200,
      text: [[{ text: '벡터 DB 없이 지식 그래프만으로 RAG를 하면 어떤 점이 좋을까요?' }]],
      lead_mentions: [],
      attachments: 0,
      frame_url: null,
    }];
  } else if (post.id === '502') {
    replies = [REPLY_1, REPLY_2, REPLY_3];
  } else if (post.id === '504') {
    ancestors = [{ iri: 'https://gone.example/statuses/99', state: 'unavailable' }];
  }
  return Object.assign({
    post,
    ancestors,
    replies,
    counts: { replies: replies.filter(r => !r.hidden).length, quotes: post.quotes, likes: post.likes, shares: post.announces },
    refresh: { id: 'fetch-1', status: 'done', retry: null, result_count: replies.length },
    moderation: { url: '/api/federation/opinions/hide' },
    actions: null,
  }, overrides || {});
}

async function setupBaseRoutes(page, threadHandler) {
  await page.route('**/home-profile', route => route.fulfill(json({
    actor,
    viewer: { account: true },
    kb_summary: { label: 'KB', is_public: true, documents: 3, entities: 10, relations: 5, last_ingest_at: NOW - 100 },
  })));
  await page.route('**/home-timeline?**', route => route.fulfill(json({ items: ALL_ITEMS, total: ALL_ITEMS.length, next_max_id: null })));
  await page.route('**/api/federation/posts/states', route => route.fulfill(json({ actor: true, states: {} })));
  await page.route('**/posts/*/thread', route => {
    const parts = new URL(route.request().url()).pathname.split('/');
    const idx = parts.indexOf('posts');
    const postId = idx !== -1 ? parts[idx + 1] : '';
    if (threadHandler) return threadHandler(route, postId);
    const payload = buildThreadPayload(postId);
    return payload ? route.fulfill(json(payload)) : route.fulfill(json({ error: 'not_found' }, 404));
  });
}

test.describe('User Home timeline replies and thread panel', () => {
  test.use({ serviceWorkers: 'block' });

  test('wide layout renders Q1=C reply contexts/previews, opens right-column thread with aria-current, and switches posts via Enter', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    await setupBaseRoutes(page);
    await authenticateOwner(page, 'homethrd01');

    const posts = page.locator('#home-ap-timeline .uh-post');
    await expect(posts).toHaveCount(4);

    // Reply contexts (available parent, self continuation, unavailable parent)
    await expect(posts.nth(0).locator('.uh-rp-context-line')).toContainText('@carol@mastodon.social 님에게 답글');
    await expect(posts.nth(0).locator('.uh-rp-parent')).toContainText('벡터 DB 없이 지식 그래프만으로');
    await expect(posts.nth(2).locator('.uh-rp-context-line.uh-self-mark')).toContainText('이어진 글');
    await expect(posts.nth(2).locator('.uh-rp-parent')).toHaveCount(0);
    await expect(posts.nth(3).locator('.uh-rp-parent.is-gone')).toContainText('원글을 볼 수 없습니다. 지워졌거나 공개 글이 아닙니다.');

    // Reply preview (2 mini rows + "답글 3개 모두 보기 →") and reply count first on interaction bar
    await expect(posts.nth(1).locator('.uh-rp-preview .uh-rp-mini')).toHaveCount(2);
    const moreBtn = posts.nth(1).locator('.uh-rp-more');
    await expect(moreBtn).toHaveText('답글 3개 모두 보기 →');
    await expect(posts.nth(1).locator('[data-api-action="reply"] [data-api-count]')).toHaveText('3');

    // Open thread via "답글 3개 모두 보기 →"
    await moreBtn.click();
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-thread-open', '1');
    await expect(page.locator('#home-ap-timeline')).toBeVisible();
    await expect(page.locator('#home-ap-thread')).toBeVisible();
    await expect(page.locator('.home-b-kb')).toBeHidden();
    await expect(posts.nth(1)).toHaveAttribute('aria-current', 'true');
    await expect(page.locator('#uh-thread-title')).toBeFocused();
    await expect.poll(() => new URL(page.url()).searchParams.get('post')).toBe('502');

    // Wide two-column geometry: thread sits to the right of timeline
    const tlBox = await page.locator('#home-ap-timeline').boundingBox();
    const thBox = await page.locator('#home-ap-thread').boundingBox();
    expect(thBox.x).toBeGreaterThan(tlBox.x + tlBox.width - 5);

    // Replies, origin labels, and depth-4 cap (3 * 22 = 66px)
    await expect(page.locator('#home-ap-thread .uh-th-reply')).toHaveCount(3);
    await expect(page.locator('#home-ap-thread')).toContainText('클레어바이블 서버');
    await expect(page.locator('#home-ap-thread')).toContainText('다른 서버');
    const padLeft = await page.locator('#home-ap-thread .uh-th-reply').nth(2).evaluate(el => getComputedStyle(el).paddingLeft);
    expect(padLeft).toBe('66px');

    // Clicking an inner interaction button does NOT switch thread
    await posts.nth(0).locator('[data-api-action="favourite"]').click();
    await expect(posts.nth(1)).toHaveAttribute('aria-current', 'true');

    // Pressing Enter on Post 501 switches thread and displays ancestor chain
    await posts.nth(0).focus();
    await page.keyboard.press('Enter');
    await expect(posts.nth(0)).toHaveAttribute('aria-current', 'true');
    await expect(posts.nth(1)).not.toHaveAttribute('aria-current', 'true');
    await expect(page.locator('#home-ap-thread .uh-th-ancestors .uh-th-node.has-line')).toHaveCount(1);
    await expect.poll(() => new URL(page.url()).searchParams.get('post')).toBe('501');

    expect(errors).toEqual([]);
  });

  test('narrow layout swaps timeline for thread, closes on Esc / Back button / browser Back with focus restore, and handles ?post= reload and 404', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 390, height: 844 });
    await setupBaseRoutes(page);
    await authenticateOwner(page, 'homethrd02');
    await page.locator('#botnav-home').click();

    const post502 = page.locator('#home-ap-timeline .uh-post[data-uh-post-id="502"]');
    await expect(post502).toBeVisible();

    // Click card body to open thread in narrow layout
    await post502.locator('.uh-article-title').click();
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-thread-open', '1');
    await expect(page.locator('#home-ap-thread')).toBeVisible();
    await expect(page.locator('#home-ap-timeline')).toBeHidden();
    await expect(page.locator('#home-mobile-tabs')).toBeHidden();
    await expect(page.locator('#uh-thread-title')).toBeFocused();

    // Esc closes thread and restores focus to originating post
    await page.keyboard.press('Escape');
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-thread-open', '0');
    await expect(page.locator('#home-ap-timeline')).toBeVisible();
    await expect(page.locator('#home-ap-thread')).toBeHidden();
    await expect(post502).toBeFocused();
    await expect.poll(() => new URL(page.url()).searchParams.get('post')).toBeNull();

    // Open again, close with "← 타임라인" button
    await post502.locator('.uh-article-title').click();
    await expect(page.locator('#uh-thread-title')).toBeFocused();
    await page.locator('[data-uh-thread-close]').click();
    await expect(page.locator('#home-ap-timeline')).toBeVisible();
    await expect(post502).toBeFocused();

    // Open again, then browser Back & Forward
    await post502.locator('.uh-article-title').click();
    await expect.poll(() => new URL(page.url()).searchParams.get('post')).toBe('502');
    await page.goBack();
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-thread-open', '0');
    await expect(post502).toBeFocused();
    await page.goForward();
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-thread-open', '1');
    await expect(page.locator('#uh-thread-title')).toBeFocused();

    // Reload with ?post=502 opens thread directly
    await page.goto('/?post=502', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-thread-open', '1');
    await expect(page.locator('#home-ap-thread')).toBeVisible();
    await expect(page.locator('#uh-thread-title')).toBeFocused();

    // Reload with ?post=999999 (404) closes thread and removes invalid query param
    await page.goto('/?post=999999', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-thread-open', '0');
    await expect(page.locator('#home-ap-timeline')).toBeVisible();
    await expect.poll(() => new URL(page.url()).searchParams.get('post')).toBeNull();

    expect(errors).toEqual([]);
  });

  test('running fetch polls every retry seconds and adds new replies without stealing focus', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    let threadCalls = 0;
    const polledReply = makeReply('https://mastodon.social/statuses/r99', CAROL, '새로 찾은 답글입니다.');
    await setupBaseRoutes(page, (route, postId) => {
      if (postId !== '502') return route.fulfill(json({ error: 'not_found' }, 404));
      threadCalls += 1;
      if (threadCalls === 1) {
        return route.fulfill(json(buildThreadPayload('502', {
          replies: [REPLY_1],
          counts: { replies: 1, quotes: 0, likes: 2, shares: 1 },
          refresh: { id: 'fetch-run', status: 'running', retry: 0.2, result_count: 1 },
        })));
      }
      return route.fulfill(json(buildThreadPayload('502', {
        replies: [REPLY_1, polledReply],
        counts: { replies: 2, quotes: 0, likes: 2, shares: 1 },
        refresh: { id: 'fetch-run', status: 'done', retry: null, result_count: 2 },
      })));
    });
    await authenticateOwner(page, 'homethrd03');

    await page.locator('#home-ap-timeline .uh-post[data-uh-post-id="502"] .uh-rp-more').click();
    const statusBanner = page.locator('#home-ap-thread .uh-th-note[role="status"]');
    await expect(statusBanner).toBeVisible();
    await expect(statusBanner).toContainText('다른 서버에서 답글을 더 찾고 있습니다');

    // Move focus to the Back button and verify polling does not steal focus
    const backBtn = page.locator('[data-uh-thread-close]');
    await backBtn.focus();
    await expect(backBtn).toBeFocused();

    await expect(page.locator('#home-ap-thread .uh-th-replies')).toContainText('새로 찾은 답글입니다.');
    await expect(statusBanner).toHaveCount(0);
    await expect(backBtn).toBeFocused();

    expect(errors).toEqual([]);
  });

  test('renders plain-text segments safely with lead_mentions and toggles sandboxed iframe on "본문 보기"', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const safeAndUnsafeReply = makeReply('https://hachyderm.io/statuses/r_safe', DAN, '', {
      lead_mentions: [{ label: '@alice@example.org', href: 'https://example.org/@alice' }],
      text: [[
        { text: '참고 ' },
        { text: '문서 링크', href: 'https://example.org/doc' },
        { text: ' 및 ' },
        { text: '차단된 링크', href: 'javascript:alert(1)' },
      ]],
      frame_url: '/@e2eadmin/posts/502/thread/opkey123',
    });
    await page.route('**/@e2eadmin/posts/502/thread/opkey123', route => route.fulfill({
      status: 200,
      contentType: 'text/html',
      body: '<!doctype html><html><body><p>Formatted remote body</p></body></html>',
    }));
    await setupBaseRoutes(page, (route, postId) => {
      if (postId !== '502') return route.fulfill(json({ error: 'not_found' }, 404));
      return route.fulfill(json(buildThreadPayload('502', {
        replies: [safeAndUnsafeReply],
        counts: { replies: 1, quotes: 0, likes: 2, shares: 1 },
      })));
    });
    await authenticateOwner(page, 'homethrd04');

    await page.locator('#home-ap-timeline .uh-post[data-uh-post-id="502"] .uh-rp-more').click();
    const replyNode = page.locator('#home-ap-thread .uh-th-reply').first();
    await expect(replyNode.locator('.mention-row .mention-chip')).toHaveText(['@alice@example.org']);
    await expect(replyNode.locator('.uh-post-body a[href="https://example.org/doc"]')).toHaveText('문서 링크');
    await expect(replyNode.locator('.uh-post-body a[href^="javascript:"]')).toHaveCount(0);
    await expect(replyNode.locator('.uh-post-body')).toContainText('차단된 링크');

    const toggleBtn = replyNode.locator('[data-uh-th-frame]');
    await expect(toggleBtn).toHaveText('본문 보기');
    await expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');
    await toggleBtn.click();

    await expect(toggleBtn).toHaveText('본문 닫기');
    await expect(toggleBtn).toHaveAttribute('aria-expanded', 'true');
    const iframe = replyNode.locator('iframe.uh-th-frame');
    await expect(iframe).toBeVisible();
    await expect(iframe).toHaveAttribute('sandbox', '');
    await expect(iframe).toHaveAttribute('title', 'Dan 님의 게시물 본문');
    await expect(iframe).toHaveAttribute('src', '/@e2eadmin/posts/502/thread/opkey123');

    await toggleBtn.click();
    await expect(toggleBtn).toHaveText('본문 보기');
    await expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');
    await expect(replyNode.locator('iframe.uh-th-frame')).toHaveCount(0);

    // Playwright injects its service-worker block script into every frame; sandbox="" blocks that script without allowing any remote script.
    const pageAndConsoleErrors = errors.filter(e => !e.includes('Service worker is disabled because the context is sandboxed') && !(e.includes('Blocked script execution') && e.includes('/posts/502/thread/opkey123')));
    expect(pageAndConsoleErrors).toEqual([]);
  });

  test('owner can hide and unhide a reply in place via POST /api/federation/opinions/hide', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const hideCalls = [];
    await page.route('**/api/federation/opinions/hide', route => {
      const body = route.request().postDataJSON();
      hideCalls.push(body);
      return route.fulfill(json({ object: body.object, opinion: body.opinion, hidden: Boolean(body.hidden) }));
    });
    await setupBaseRoutes(page);
    await authenticateOwner(page, 'homethrd05');

    await page.locator('#home-ap-timeline .uh-post[data-uh-post-id="502"] .uh-rp-more').click();
    await expect(page.locator('#home-ap-thread .uh-th-replies-head')).toContainText('숨긴 답글은 흐리게 보입니다');

    const firstReply = page.locator('#home-ap-thread .uh-th-reply').first();
    const modBtn = firstReply.locator('[data-uh-th-hide]');
    await expect(modBtn).toHaveText('숨기기');
    await modBtn.click();

    await expect(firstReply).toHaveClass(/is-hidden/);
    await expect(firstReply).toContainText('숨김 · 계정 주인에게만 보임');
    await expect(firstReply.locator('[data-uh-th-hide]')).toHaveText('다시 보이기');
    await expect(page.locator('#home-ap-thread .uh-th-replies-head')).toContainText('답글 2');

    await firstReply.locator('[data-uh-th-hide]').click();
    await expect(firstReply).not.toHaveClass(/is-hidden/);
    await expect(firstReply.locator('[data-uh-th-hide]')).toHaveText('숨기기');
    await expect(page.locator('#home-ap-thread .uh-th-replies-head')).toContainText('답글 3');

    expect(hideCalls).toEqual([
      { object: POST_502.object_url, opinion: REPLY_1.iri, hidden: true },
      { object: POST_502.object_url, opinion: REPLY_1.iri, hidden: false },
    ]);
    expect(errors).toEqual([]);
  });

  test('j and k move in the timeline and open the thread, a poll shows parents that the fetch found, and the author edits and deletes an own note', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const noteCalls = [];
    const calls501 = { n: 0 };
    const OWN_NOTE = { id: '503', content: '@carol@mastodon.social\n\n(2/2) 이어서 쓰는 노트입니다.', summary: null, language: 'ko' };
    await setupBaseRoutes(page, (route, postId) => {
      if (postId === '501') {
        calls501.n += 1;
        // The first answer has no parent yet: the fetch of the thread runs. The next answer has the parent.
        if (calls501.n === 1) return route.fulfill(json(buildThreadPayload('501', { ancestors: [], refresh: { id: 'fetch-anc', status: 'running', retry: 0.2, result_count: 0 } })));
        return route.fulfill(json(buildThreadPayload('501')));
      }
      if (postId === '503') return route.fulfill(json(buildThreadPayload('503', { actions: { item_url: '/api/federation/opinions/item', notes_url: '/api/federation/notes', post: false, author_handle: null, liked: false, states: {}, note: OWN_NOTE } })));
      const payload = buildThreadPayload(postId);
      return payload ? route.fulfill(json(payload)) : route.fulfill(json({ error: 'not_found' }, 404));
    });
    await page.route('**/api/federation/notes/*', route => {
      noteCalls.push({ method: route.request().method(), path: new URL(route.request().url()).pathname, body: route.request().postDataJSON() });
      return route.fulfill(json(route.request().method() === 'DELETE' ? { deleted: true, id: '503' } : { note: { id: '503' } }));
    });
    await authenticateOwner(page, 'homethrd06');

    const posts = page.locator('#home-ap-timeline .uh-post');
    await expect(posts).toHaveCount(4);
    // j opens the first post in the thread view; the row keeps the focus and the address changes without a new history entry.
    const historyLength = await page.evaluate(() => window.history.length);
    await page.evaluate(() => document.activeElement && document.activeElement.blur());
    await page.keyboard.press('j');
    await expect(posts.nth(0)).toHaveAttribute('aria-current', 'true');
    await expect(posts.nth(0)).toBeFocused();
    await expect.poll(() => new URL(page.url()).searchParams.get('post')).toBe('501');
    expect(await page.evaluate(() => window.history.length)).toBe(historyLength);
    // The poll of the running fetch shows the parent that the fetch found.
    await expect(page.locator('#home-ap-thread .uh-th-ancestors .uh-th-node.has-line')).toHaveCount(1);
    await expect(page.locator('#home-ap-thread .uh-th-ancestors')).toContainText('벡터 DB 없이');
    await page.keyboard.press('j');
    await expect(posts.nth(1)).toHaveAttribute('aria-current', 'true');
    await page.keyboard.press('k');
    await expect(posts.nth(0)).toHaveAttribute('aria-current', 'true');
    await page.keyboard.press('j');
    await page.keyboard.press('j');
    await expect(posts.nth(2)).toHaveAttribute('aria-current', 'true');

    // The author edits the own note in the thread: the mention is a chip, the text is plain, and the change goes to the note route.
    const focus = page.locator('#home-ap-thread .uh-th-focus');
    await focus.locator('[data-uh-note-edit]').click();
    const form = page.locator('#uh-th-edit-form');
    await expect(form).toBeVisible();
    await expect(form.locator('#uh-th-edit-mentions .mention-chip-label')).toHaveText(['@carol@mastodon.social']);
    await expect(form.locator('#uh-th-edit-text')).toHaveValue('(2/2) 이어서 쓰는 노트입니다.');
    await expect(form.locator('#uh-th-edit-text')).toBeFocused();
    await form.locator('#uh-th-edit-text').fill('Changed text');
    await form.locator('#uh-th-edit-submit').click();
    await expect.poll(() => noteCalls.length).toBe(1);
    expect(noteCalls[0]).toEqual({ method: 'PATCH', path: '/api/federation/notes/503', body: { content: '@carol@mastodon.social\n\nChanged text', summary: null } });
    await expect(form).toHaveCount(0);

    // Escape closes an open edit before it closes the thread.
    await focus.locator('[data-uh-note-edit]').click();
    await expect(page.locator('#uh-th-edit-form')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.locator('#uh-th-edit-form')).toHaveCount(0);
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-thread-open', '1');

    // The delete asks again in place; then the note goes, and the thread closes.
    await focus.locator('[data-uh-note-delete]').click();
    await expect(focus).toContainText('이 노트를 삭제할까요?');
    await expect(focus.locator('[data-uh-note-delete-confirm]')).toBeFocused();
    await focus.locator('[data-uh-note-delete-confirm]').click();
    await expect.poll(() => noteCalls.map(c => c.method + ' ' + c.path)).toEqual(['PATCH /api/federation/notes/503', 'DELETE /api/federation/notes/503']);
    await expect(page.locator('.home-b-scope')).toHaveAttribute('data-thread-open', '0');
    await expect.poll(() => new URL(page.url()).searchParams.get('post')).toBe(null);

    // An article has no edit and no delete in the thread.
    await posts.nth(1).locator('.uh-article-title').click();
    await expect(page.locator('#home-ap-thread .uh-th-focus')).toBeVisible();
    await expect(page.locator('#home-ap-thread [data-uh-note-edit], #home-ap-thread [data-uh-note-delete]')).toHaveCount(0);
    expect(errors).toEqual([]);
  });
});

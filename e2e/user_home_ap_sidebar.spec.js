// End-to-end verification of the User Home ActivityPub 3-column left sidebar, custom lists, saved views, social interaction views (DM, activity, quotes, blocks), full composer modal, visitor zero-leakage, zero-duplication contract, mobile off-canvas navigation drawer, and live backend integration.
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors, expectNoRawKeys } = require('./support/console_pages');

const NOW = Math.floor(Date.now() / 1000);

function json(body, status) {
  return { status: status || 200, contentType: 'application/json', body: JSON.stringify(body) };
}

function makeFixtures() {
  const actor = {
    username: 'e2eadmin',
    display_name: 'E2E 관리자',
    handle: '@e2eadmin@claire.example',
    actor_url: 'https://claire.example/ap/actors/1',
    summary: 'ActivityPub 소셜 홈 테스트 계정',
    discoverable: true,
    hide_collections: false,
    outbox_count: 2,
    followers_count: 3,
    following_count: 2,
    pinned_count: 1,
    featured_tags: [{ name: 'activitypub', count: 4 }, { name: 'ai', count: 2 }],
    activated_at: NOW - 86400 * 60,
    fields: [],
    avatar_url: null,
    header_url: null,
  };

  const ownPosts = [
    {
      id: '101',
      kind: 'Note',
      object_url: 'https://claire.example/ap/objects/101',
      share_url: 'https://claire.example/p/101',
      content_html: '<p>내 고정 노트 #activitypub</p>',
      content_text: '내 고정 노트 #activitypub',
      sensitive: false,
      cw_summary: null,
      language: 'ko',
      published_at: NOW - 1200,
      replies: 0,
      likes: 2,
      announces: 1,
      quotes: 0,
      quote_policy: 'public',
      pinned: true,
      pinned_at: NOW - 1000,
      visibility: 'public',
      tags: ['activitypub'],
      media: [],
      poll: null,
    },
    {
      id: '102',
      kind: 'Article',
      object_url: 'https://claire.example/ap/objects/102',
      share_url: 'https://claire.example/p/102',
      title: '발행 문서 제목',
      summary_text: '발행 문서 요약입니다.',
      source_type: 'web',
      sensitive: false,
      language: 'ko',
      published_at: NOW - 3600,
      replies: 0,
      likes: 1,
      announces: 0,
      quotes: 0,
      quote_policy: 'public',
      pinned: false,
      pinned_at: null,
      visibility: 'public',
      tags: ['ai'],
      media: [],
      poll: null,
    },
  ];

  const fedItems = [
    {
      id: '501',
      object_iri: 'https://remote.example/notes/501',
      url: 'https://remote.example/@alice/501',
      type: 'Note',
      author: { iri: 'https://remote.example/users/alice', name: 'Alice Researcher', handle: '@alice@remote.example', avatar_url: null },
      announced_by: null,
      summary: null,
      sensitive: false,
      content_html: '<p>연합 타임라인 투표 게시물입니다. #activitypub</p>',
      text: '연합 타임라인 투표 게시물입니다. #activitypub',
      language: 'ko',
      published_at: NOW - 300,
      unread: true,
      starred: false,
      is_mention: false,
      visibility: 'public',
      tags: ['activitypub'],
      media: [],
      poll: {
        options: [{ title: '찬성', votes_count: 3 }, { title: '반대', votes_count: 1 }],
        votes_count: 4,
        voters_count: 4,
        multiple: false,
        expired: false,
        expires_at: new Date(Date.now() + 3600 * 1000).toISOString(),
        own_votes: [],
      },
      favourites_count: 2,
      boosts_count: 1,
      replies_count: 0,
    },
    {
      id: '502',
      object_iri: 'https://remote.example/notes/502',
      url: 'https://remote.example/@bob/502',
      type: 'Note',
      author: { iri: 'https://remote.example/users/bob', name: 'Bob Dev', handle: '@bob@remote.example', avatar_url: null },
      announced_by: null,
      summary: null,
      sensitive: false,
      content_html: '<p>두 번째 연합 노트 #ai</p>',
      text: '두 번째 연합 노트 #ai',
      language: 'ko',
      published_at: NOW - 900,
      unread: false,
      starred: true,
      is_mention: true,
      visibility: 'unlisted',
      tags: ['ai'],
      media: [],
      poll: null,
      favourites_count: 0,
      boosts_count: 0,
      replies_count: 0,
    },
  ];

  const following = [
    { id: '11', actor_iri: 'https://remote.example/users/alice', handle: '@alice@remote.example', display_name: 'Alice Researcher', avatar_url: null, state: 'accepted', mutual: true, created_at: NOW - 5000 },
    { id: '12', actor_iri: 'https://remote.example/users/bob', handle: '@bob@remote.example', display_name: 'Bob Dev', avatar_url: null, state: 'accepted', mutual: false, created_at: NOW - 4000 },
  ];

  const pendingFollowing = [
    { id: '13', actor_iri: 'https://locked.example/users/carol', handle: '@carol@locked.example', display_name: 'Carol Locked', avatar_url: null, state: 'pending', locked: true, mutual: false, created_at: NOW - 1000 },
  ];

  return { actor, ownPosts, fedItems, following, pendingFollowing };
}

async function mockSidebarApis(page, opts) {
  const o = opts || {};
  const fx = makeFixtures();
  const calls = [];
  let nextListId = 10;
  let nextViewId = 20;
  let nextBlockId = 30;
  const lists = [];
  const listMembers = {};
  const savedViews = [];
  const blocks = [{ id: '30', request: '@spam@bad.example', actor_iri: 'https://bad.example/users/spam', display_name: 'Spam Bot', created_at: NOW - 7200 }];
  const quotes = {
    requests: [{ id: '71', state: 'pending', object: { id: '101', kind: 'note', text: '내 고정 노트' }, quoting_object: 'https://remote.example/@bob/q1', quoting_actor: '@bob@remote.example', created_at: NOW - 200 }],
    authorizations: [],
    counts: { pending: 1, approved: 0 },
  };
  const conversations = [
    {
      id: '901',
      unread: true,
      unread_count: 1,
      message_count: 2,
      accounts: [{ iri: 'https://remote.example/users/alice', handle: '@alice@remote.example', name: 'Alice Researcher', avatar_url: null }],
      last_item: { id: '901', object_iri: 'https://remote.example/notes/901', author: { iri: 'https://remote.example/users/alice', handle: '@alice@remote.example', name: 'Alice Researcher' }, text: 'DM 안녕하세요!', visibility: 'direct', published_at: NOW - 120 },
    },
  ];
  const activity = [
    { id: 'a1', type: 'favourite', created_at: NOW - 180, account: { iri: 'https://remote.example/users/alice', handle: '@alice@remote.example', name: 'Alice Researcher', avatar_url: null }, item: fx.fedItems[0] },
    { id: 'a2', type: 'follow', created_at: NOW - 600, account: { iri: 'https://remote.example/users/bob', handle: '@bob@remote.example', name: 'Bob Dev', avatar_url: null }, item: null },
  ];

  await page.route('**/@e2eadmin/home-profile**', (route) => {
    calls.push({ method: 'GET', path: '/home-profile' });
    return route.fulfill(json({
      actor: fx.actor,
      kb_summary: { label: 'E2E KB', is_public: true, documents: 4, entities: 12, relations: 18, last_ingest_at: NOW - 100 },
      viewer: { account: !o.visitor },
    }));
  });

  await page.route('**/@e2eadmin/home-timeline**', (route) => {
    const u = new URL(route.request().url());
    const kind = u.searchParams.get('kind') || 'all';
    const tag = u.searchParams.get('tag') || '';
    calls.push({ method: 'GET', path: '/home-timeline', kind, tag });
    let items = fx.ownPosts.slice();
    if (kind === 'note') items = items.filter((p) => p.kind === 'Note');
    if (kind === 'article') items = items.filter((p) => p.kind === 'Article');
    if (kind === 'pinned') items = items.filter((p) => p.pinned);
    if (kind === 'media') items = [];
    if (tag) items = items.filter((p) => (p.tags || []).includes(tag));
    return route.fulfill(json({ items, total: items.length, next_max_id: null }));
  });

  await page.route('**/api/federation/**', async (route) => {
    const req = route.request();
    const u = new URL(req.url());
    const path = u.pathname;
    const method = req.method();
    const body = method === 'GET' ? null : (req.postDataJSON ? (() => { try { return req.postDataJSON(); } catch (_) { return null; } })() : null);
    calls.push({ method, path, query: u.search, body });

    if (o.visitor) return route.fulfill(json({ error: 'not_found' }, 404));

    if (path === '/api/federation/timeline' && method === 'GET') {
      const limit = Number(u.searchParams.get('limit') || '25');
      const unread = u.searchParams.get('unread') === '1';
      const vis = u.searchParams.get('visibility') || '';
      const listId = u.searchParams.get('list_id') || '';
      const tag = u.searchParams.get('tag') || '';
      let items = fx.fedItems.slice();
      if (unread) items = items.filter((i) => i.unread);
      if (vis) items = items.filter((i) => i.visibility === vis);
      if (tag) items = items.filter((i) => (i.tags || []).includes(tag));
      if (listId) {
        const members = listMembers[listId] || [];
        items = items.filter((i) => members.includes(i.author.iri));
      }
      const buildCounts = () => ({
        total: fx.fedItems.length,
        unread: fx.fedItems.filter((i) => i.unread).length,
        starred: fx.fedItems.filter((i) => i.starred).length,
        mentions: 1,
        unread_mentions: fx.fedItems.filter((i) => i.is_mention && i.unread).length + 1,
        media: 0,
        polls: 1,
        articles: 1,
        favourited: 1,
        direct_unread: conversations.filter((c) => c.unread).length,
        pending_quotes: quotes.requests.length,
      });
      return route.fulfill(json({ items: items.slice(0, limit), next_max_id: null, counts: buildCounts() }));
    }

    if (/^\/api\/federation\/timeline\/\d+$/.test(path)) {
      const id = path.split('/')[4];
      const target = fx.fedItems.find((i) => String(i.id) === id);
      if (!target) return route.fulfill(json({ error: 'not_found' }, 404));
      if (method === 'PATCH') {
        if (body && typeof body.unread === 'boolean') target.unread = body.unread;
        if (body && typeof body.starred === 'boolean') target.starred = body.starred;
        const counts = {
          total: fx.fedItems.length,
          unread: fx.fedItems.filter((i) => i.unread).length,
          starred: fx.fedItems.filter((i) => i.starred).length,
          mentions: 1,
          unread_mentions: fx.fedItems.filter((i) => i.is_mention && i.unread).length,
          media: 0,
          polls: 1,
          articles: 1,
          favourited: 1,
          direct_unread: conversations.filter((c) => c.unread).length,
          pending_quotes: quotes.requests.length,
        };
        return route.fulfill(json({ item: target, counts }));
      }
      if (method === 'GET') {
        const replyItem = {
          id: '599',
          object_iri: 'https://remote.example/notes/599',
          url: 'https://remote.example/@bob/599',
          type: 'Note',
          author: { iri: 'https://remote.example/users/bob', name: 'Bob Dev', handle: '@bob@remote.example', avatar_url: null },
          announced_by: null,
          summary: null,
          sensitive: false,
          content_html: '<p>연합 스레드 답글 본문입니다.</p>',
          text: '연합 스레드 답글 본문입니다.',
          language: 'ko',
          published_at: NOW - 100,
          unread: false,
          starred: false,
          is_mention: false,
          visibility: 'public',
          tags: [],
          media: [],
          poll: null,
          favourites_count: 0,
          boosts_count: 0,
          replies_count: 0,
        };
        return route.fulfill(json({ item: target, thread: [target, replyItem] }));
      }
    }

    if (/^\/api\/federation\/timeline\/\d+\/context$/.test(path) && method === 'POST') {
      return route.fulfill(json({ added: 0 }));
    }

    if (/^\/api\/federation\/timeline\/\d+\/vote$/.test(path) && method === 'POST') {
      const id = path.split('/')[4];
      const target = fx.fedItems.find((i) => String(i.id) === id);
      const choice = (body && Array.isArray(body.choices) && body.choices[0]) || 0;
      if (target && target.poll) {
        target.poll.options[choice].votes_count += 1;
        target.poll.votes_count += 1;
        target.poll.voters_count += 1;
        target.poll.own_votes = [choice];
      }
      return route.fulfill(json({ poll: target ? target.poll : null }));
    }

    if (path === '/api/federation/lists' && method === 'GET') {
      const member = u.searchParams.get('member');
      const result = member
        ? lists.filter((l) => (listMembers[String(l.id)] || []).includes(member))
        : lists;
      return route.fulfill(json({ lists: result, max_lists: 50 }));
    }
    if (path === '/api/federation/lists' && method === 'POST') {
      const id = String(++nextListId);
      const created = {
        id,
        title: (body && body.title) || 'Untitled',
        replies_policy: (body && body.replies_policy) || 'list',
        exclusive: Boolean(body && body.exclusive),
        member_count: 0,
        unread_count: 0,
        created_at: NOW,
        updated_at: NOW,
      };
      lists.push(created);
      listMembers[id] = [];
      return route.fulfill(json({ list: created }, 201));
    }
    if (/^\/api\/federation\/lists\/\d+$/.test(path)) {
      const id = path.split('/').pop();
      const idx = lists.findIndex((l) => String(l.id) === id);
      if (method === 'PATCH' && idx >= 0) {
        Object.assign(lists[idx], body || {}, { updated_at: NOW });
        return route.fulfill(json({ list: lists[idx] }));
      }
      if (method === 'DELETE' && idx >= 0) {
        lists.splice(idx, 1);
        delete listMembers[id];
        return route.fulfill(json({ deleted: true, id }));
      }
      return route.fulfill(json({ error: 'list_not_found' }, 404));
    }
    if (/^\/api\/federation\/lists\/\d+\/members$/.test(path)) {
      const id = path.split('/')[4];
      const lst = lists.find((l) => String(l.id) === id);
      const cur = listMembers[id] || [];
      if (method === 'GET') {
        const rawLim = u.searchParams.get('limit');
        if (rawLim !== null) {
          const lim = Number(rawLim);
          if (!Number.isInteger(lim) || (lim !== 0 && (lim < 1 || lim > 80))) {
            return route.fulfill(json({ error: 'invalid_request' }, 400));
          }
        }
        const items = cur.map((iri) => fx.following.find((f) => f.actor_iri === iri) || { actor_iri: iri, handle: iri, display_name: iri });
        return route.fulfill(json({ list_id: id, total: items.length, items, next_offset: null }));
      }
      const iris = (body && Array.isArray(body.actor_iris)) ? body.actor_iris : [];
      if (method === 'POST') {
        iris.forEach((iri) => { if (!cur.includes(iri)) cur.push(iri); });
        listMembers[id] = cur;
        if (lst) lst.member_count = cur.length;
        return route.fulfill(json({ added: iris, member_count: cur.length }));
      }
      if (method === 'DELETE') {
        listMembers[id] = cur.filter((iri) => !iris.includes(iri));
        if (lst) lst.member_count = listMembers[id].length;
        return route.fulfill(json({ removed: iris, member_count: listMembers[id].length }));
      }
    }

    if (path === '/api/federation/saved-views' && method === 'GET') {
      return route.fulfill(json({ views: savedViews, max_views: 30 }));
    }
    if (path === '/api/federation/saved-views' && method === 'POST') {
      const kind = (body && body.view_kind) || 'filter';
      const cfg = (body && body.config && typeof body.config === 'object' && !Array.isArray(body.config)) ? body.config : null;
      if (!cfg) return route.fulfill(json({ error: 'invalid_config' }, 400));
      const keys = Object.keys(cfg);
      if (kind === 'tag') {
        if (keys.length !== 1 || keys[0] !== 'tag' || typeof cfg.tag !== 'string' || !cfg.tag.trim()) {
          return route.fulfill(json({ error: 'invalid_config' }, 400));
        }
      } else if (kind === 'actor') {
        const allowedActor = new Set(['actor_iri', 'label', 'handle']);
        if (!keys.every((k) => allowedActor.has(k)) || typeof cfg.actor_iri !== 'string' || !/^https?:\/\//.test(cfg.actor_iri)) {
          return route.fulfill(json({ error: 'invalid_config' }, 400));
        }
      } else if (kind === 'filter') {
        const allowedFilter = new Set(['kind', 'visibility', 'unread', 'starred', 'mention', 'favourited', 'boosted', 'author', 'list_id', 'tag']);
        const allowedKinds = new Set(['all', 'note', 'article', 'poll', 'media', 'reply', 'boost', 'quote']);
        const allowedVis = new Set(['public', 'unlisted', 'followers', 'direct']);
        if (!keys.length || !keys.every((k) => allowedFilter.has(k))) {
          return route.fulfill(json({ error: 'invalid_config' }, 400));
        }
        if (cfg.kind !== undefined && !allowedKinds.has(cfg.kind)) {
          return route.fulfill(json({ error: 'invalid_config' }, 400));
        }
        if (cfg.visibility !== undefined && !allowedVis.has(cfg.visibility)) {
          return route.fulfill(json({ error: 'invalid_config' }, 400));
        }
      } else {
        return route.fulfill(json({ error: 'invalid_config' }, 400));
      }
      const sv = { id: String(++nextViewId), title: body.title, view_kind: kind, config: cfg, position: savedViews.length, created_at: NOW, updated_at: NOW };
      savedViews.push(sv);
      return route.fulfill(json({ view: sv }, 201));
    }
    if (/^\/api\/federation\/saved-views\/\d+$/.test(path) && method === 'DELETE') {
      const id = path.split('/').pop();
      const idx = savedViews.findIndex((s) => String(s.id) === id);
      if (idx >= 0) savedViews.splice(idx, 1);
      return route.fulfill(json({ deleted: true, id }));
    }

    if (path === '/api/federation/conversations' && method === 'GET') {
      return route.fulfill(json({ conversations, next_max_id: null }));
    }
    if (/^\/api\/federation\/conversations\/\d+\/read$/.test(path) && method === 'POST') {
      conversations.forEach((c) => { c.unread = false; c.unread_count = 0; });
      return route.fulfill(json({ conversation: conversations[0] }));
    }

    if (path === '/api/federation/activity' && method === 'GET') {
      const types = (u.searchParams.get('types') || '').split(',').filter(Boolean);
      const items = types.length ? activity.filter((a) => types.includes(a.type)) : activity;
      return route.fulfill(json({ items, next_max_id: null }));
    }

    if (path === '/api/federation/quotes' && method === 'GET') {
      return route.fulfill(json(quotes));
    }
    if (/^\/api\/federation\/quotes\/\d+$/.test(path) && method === 'PATCH') {
      const qid = path.split('/').pop();
      const idx = quotes.requests.findIndex((q) => String(q.id) === qid);
      if (idx >= 0) {
        const moved = quotes.requests.splice(idx, 1)[0];
        moved.state = body.state;
        if (body.state === 'approved') quotes.authorizations.push(moved);
        quotes.counts.pending = quotes.requests.length;
        quotes.counts.approved = quotes.authorizations.length;
        return route.fulfill(json({ quote: moved }));
      }
      return route.fulfill(json({ error: 'quote_not_found' }, 404));
    }

    if (path === '/api/federation/following' && method === 'GET') {
      const rawLim = u.searchParams.get('limit');
      if (rawLim !== null) {
        const lim = Number(rawLim);
        if (!Number.isInteger(lim) || lim < 1 || lim > 80) {
          return route.fulfill(json({ error: 'invalid_request' }, 400));
        }
      }
      const st = u.searchParams.get('state') || 'all';
      const items = st === 'pending' ? fx.pendingFollowing : (st === 'all' ? fx.following.concat(fx.pendingFollowing) : fx.following);
      return route.fulfill(json({ total: items.length, limit: rawLim ? Number(rawLim) : 30, items, next_max_id: null, hydrating: false }));
    }

    if (path === '/api/federation/notes' && method === 'POST') {
      return route.fulfill(json({ note: { id: '205', content: (body && body.content) || '', visibility: (body && body.visibility) || 'public' } }, 201));
    }

    if (path === '/api/federation/posts/states') {
      return route.fulfill(json({ states: {} }));
    }

    return route.fulfill(json({}));
  });

  await page.route('**/api/account/federation/blocks**', async (route) => {
    const req = route.request();
    const method = req.method();
    const u = new URL(req.url());
    const body = method === 'GET' ? null : (req.postDataJSON ? (() => { try { return req.postDataJSON(); } catch (_) { return null; } })() : null);
    calls.push({ method, path: u.pathname, body });
    if (method === 'GET') return route.fulfill(json({ total: blocks.length, items: blocks, next_max_id: null }));
    if (method === 'POST') {
      const created = { id: String(++nextBlockId), request: body.target, actor_iri: body.target, display_name: body.target, created_at: NOW };
      blocks.unshift(created);
      return route.fulfill(json({ block: created, created: true }, 202));
    }
    if (method === 'DELETE') {
      const id = u.pathname.split('/').pop();
      const idx = blocks.findIndex((b) => String(b.id) === id);
      if (idx >= 0) blocks.splice(idx, 1);
      return route.fulfill(json({ removed: true }));
    }
    return route.fulfill(json({}));
  });

  return { calls, lists, savedViews, blocks, quotes };
}

test.describe('User Home ActivityPub left sidebar & social timelines', () => {
  test.use({ serviceWorkers: 'block' });

  test('owner 3-column sidebar enforces zero duplication, no feeds/ingest, slim strip, polls, filters, and saved views', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    const { calls } = await mockSidebarApis(page);
    await authenticateOwner(page, 'apsidebar01');

    // Restored-width layout: flush 220px sidebar, full-width profile (>=1100px), wide Center (>=640px) & Right KB (>=440px, no inner scroll)
    await expect(page.locator('#uh-ap-sidebar')).toBeVisible();
    await expect(page.locator('#home-ap-profile .uh-profile-card')).toBeVisible();
    await expect(page.locator('.home-b-right .home-b-kb')).toBeVisible();
    const expandedWidths = await page.evaluate(() => {
      const sb = document.getElementById('uh-sidebar-desktop-slot');
      const stage = document.getElementById('home-stage');
      const prof = document.getElementById('home-ap-profile');
      const center = document.querySelector('.home-b-center');
      const right = document.querySelector('.home-b-right');
      const rStyle = right ? getComputedStyle(right) : null;
      return {
        sidebar: sb ? Math.round(sb.getBoundingClientRect().width) : 0,
        stageTop: stage ? Math.round(stage.getBoundingClientRect().top) : 9999,
        stageLeft: stage ? Math.round(stage.getBoundingClientRect().left) : 0,
        profile: prof ? Math.round(prof.getBoundingClientRect().width) : 0,
        center: center ? Math.round(center.getBoundingClientRect().width) : 0,
        right: right ? Math.round(right.getBoundingClientRect().width) : 0,
        rightOverflowY: rStyle ? rStyle.overflowY : '',
        rightMaxBlock: rStyle ? rStyle.maxBlockSize : '',
      };
    });
    expect(expandedWidths.sidebar).toBeGreaterThanOrEqual(210);
    expect(expandedWidths.sidebar).toBeLessThanOrEqual(230);
    expect(expandedWidths.stageTop).toBeLessThan(120);
    expect(expandedWidths.stageLeft).toBeGreaterThanOrEqual(expandedWidths.sidebar - 1);
    expect(expandedWidths.profile).toBeGreaterThanOrEqual(1100);
    expect(expandedWidths.center).toBeGreaterThanOrEqual(640);
    expect(expandedWidths.right).toBeGreaterThanOrEqual(440);
    expect(expandedWidths.rightOverflowY).toBe('visible');
    expect(expandedWidths.rightMaxBlock).toBe('none');

    // 1-click collapse to 56px icon rail expands Center & Right KB further, persists in localStorage, and opens anchored flyouts with zero omitted features
    await page.locator('#uh-rail-toggle-btn').click();
    await expect(page.locator('#homewrap')).toHaveAttribute('data-sidebar-rail', '1');
    await expect(page.locator('#uh-rail-toggle-btn')).toHaveAttribute('aria-expanded', 'false');
    await expect.poll(() => page.evaluate(() => Math.round(document.getElementById('uh-sidebar-desktop-slot').getBoundingClientRect().width))).toBeLessThanOrEqual(60);
    const railWidths = await page.evaluate(() => ({
      center: Math.round(document.querySelector('.home-b-center').getBoundingClientRect().width),
      right: Math.round(document.querySelector('.home-b-right').getBoundingClientRect().width),
      pref: window.localStorage.getItem('claireHomeSidebarRail'),
    }));
    expect(railWidths.center).toBeGreaterThan(expandedWidths.center);
    expect(railWidths.right).toBeGreaterThan(expandedWidths.right);
    expect(railWidths.pref).toBe('1');
    await expect(page.locator('#uh-ap-sidebar [data-uh-action="new-list"]:visible')).toHaveCount(0);
    for (const kind of ['types', 'lists', 'views', 'actors']) {
      await page.locator(`#uh-ap-sidebar [data-uh-rail-flyout="${kind}"]`).click();
      const flyBox = await page.evaluate(() => {
        const pop = document.getElementById('uh-rail-flyout');
        const r = pop.getBoundingClientRect();
        return { open: pop.matches(':popover-open'), left: Math.round(r.left), right: Math.round(r.right), bottom: Math.round(r.bottom), vw: window.innerWidth, vh: window.innerHeight };
      });
      expect(flyBox.open, `rail flyout ${kind} must open`).toBe(true);
      expect(flyBox.left).toBeGreaterThanOrEqual(56);
      expect(flyBox.right).toBeLessThanOrEqual(flyBox.vw);
      expect(flyBox.bottom).toBeLessThanOrEqual(flyBox.vh);
      if (kind === 'lists') {
        await expect(page.locator('#uh-rail-flyout [data-uh-action="new-list"]:visible')).toHaveCount(1);
      }
      await page.keyboard.press('Escape');
    }

    // Expand back and verify 1280x800 auto-rail preserves full 2-column stage intact with working rail flyouts
    await page.locator('#uh-rail-toggle-btn').click();
    await expect(page.locator('#homewrap')).toHaveAttribute('data-sidebar-rail', '0');
    await expect(page.locator('#uh-ap-sidebar [data-uh-rail-flyout]:visible')).toHaveCount(0);
    await page.evaluate(() => window.localStorage.removeItem('claireHomeSidebarRail'));
    await page.setViewportSize({ width: 1280, height: 800 });
    await expect(page.locator('#homewrap')).toHaveAttribute('data-sidebar-rail', '1');
    await expect.poll(() => page.evaluate(() => Math.round(document.getElementById('uh-sidebar-desktop-slot').getBoundingClientRect().width))).toBeLessThanOrEqual(60);
    await expect(page.locator('.home-b-right .home-b-kb')).toBeVisible();
    await page.locator('#uh-ap-sidebar [data-uh-rail-flyout="types"]').click();
    await expect(page.locator('#uh-rail-flyout [data-uh-nav-view="facet-media"]')).toBeVisible();
    await page.keyboard.press('Escape');
    const laptopWidths = await page.evaluate(() => ({
      center: Math.round(document.querySelector('.home-b-center').getBoundingClientRect().width),
      right: Math.round(document.querySelector('.home-b-right').getBoundingClientRect().width),
    }));
    expect(laptopWidths.center).toBeGreaterThanOrEqual(640);
    expect(laptopWidths.right).toBeGreaterThanOrEqual(440);
    await page.setViewportSize({ width: 412, height: 915 });
    await page.locator('#uh-drawer-open-btn').click();
    await expect(page.locator('#uh-drawer-body [data-uh-action="new-list"]:visible')).toHaveCount(1);
    await expect(page.locator('#uh-drawer-body [data-uh-rail-flyout]:visible')).toHaveCount(0);
    await page.locator('#uh-drawer-close-btn').click();
    await page.setViewportSize({ width: 1440, height: 900 });
    await expect(page.locator('#homewrap')).toHaveAttribute('data-sidebar-rail', '0');

    // Zero retired clutter and zero duplicate buttons (including strictly one visible new-list button)
    await expect(page.locator('#uh-ap-sidebar [data-uh-action="new-list"]:visible')).toHaveCount(1);
    await expect(page.locator('#home-flow')).toHaveCount(0);
    await expect(page.locator('#uh-inline-note-panel')).toHaveCount(0);
    await expect(page.locator('#uh-new-note-btn')).toHaveCount(1);
    await expect(page.locator('#uh-ap-sidebar #uh-new-note-btn')).toBeVisible();
    await expect(page.locator('#home-ap-profile #uh-new-note-btn')).toHaveCount(0);
    await expect(page.locator('#home-ap-timeline .uh-tl-head [data-uh-kind]')).toHaveCount(0);
    await expect(page.locator('#uh-ap-sidebar a[href*="/syndication"]')).toHaveCount(0);
    await expect(page.locator('#uh-ap-sidebar a[href*="/account/"]')).toHaveCount(0);

    // Switch to Federated Home -> slim identity strip + strictly one bookmark button per card + interactive poll vote + no KB ingest buttons
    await page.locator('#uh-ap-sidebar [data-uh-nav-view="fed-home"]').click();
    await expect(page.locator('#home-ap-profile .uh-slim-strip')).toBeVisible();
    await expect(page.locator('#home-ap-profile .uh-profile-card')).toHaveCount(0);
    await expect(page.locator('#home-ap-timeline')).toContainText('연합 타임라인 투표 게시물입니다.');
    await expect(page.locator('#home-ap-timeline')).not.toContainText('KB 적재');
    const firstFedCard = page.locator('#home-ap-timeline .uh-post').first();
    await expect(firstFedCard.locator('[data-api-action="bookmark"]')).toHaveCount(1);
    await expect(firstFedCard.locator('[data-uh-toggle-star]')).toHaveCount(0);
    expect(calls.some((c) => c.path === '/api/federation/timeline' && c.query.includes('include_exclusive=0'))).toBe(true);

    // Vote on poll inside User Home card
    const poll = page.locator('#home-ap-timeline .uh-poll').first();
    await poll.locator('input[type="radio"]').first().check();
    await poll.locator('[data-uh-poll-vote]').click();
    await expect(poll.locator('.uh-poll-res')).toHaveCount(2);
    await expect(poll.locator('.uh-poll-pct').first()).toContainText('80%');

    // Click author -> author timeline + pin actor saved view (uses real actor_iri schema)
    await page.locator('#home-ap-timeline [data-uh-nav-author="https://remote.example/users/alice"]').first().click();
    await expect(page.locator('#home-ap-timeline .uh-tl-title')).toContainText('Alice Researcher');
    await page.locator('[data-uh-action="pin-actor"]').click();
    await expect(page.locator('#uh-sb-views [data-uh-nav-saved]').first()).toContainText('Alice Researcher');
    await page.locator('#uh-sb-views [data-uh-del-saved]').first().click();
    await expect(page.locator('#uh-sb-views [data-uh-nav-saved]')).toHaveCount(0);
    await page.locator('#uh-ap-sidebar [data-uh-nav-view="fed-home"]').click();

    // Orthogonal filters + Save View -> appears in sidebar -> delete view
    await page.locator('[data-uh-toggle-unread-only]').click();
    await expect(page.locator('#home-ap-timeline .uh-post')).toHaveCount(1);
    await page.locator('[data-uh-action="toggle-save-view"]').click();
    await page.locator('#uh-save-view-title').fill('안 읽은 연합 글');
    await page.locator('#uh-save-view-form button[type="submit"]').click();
    const savedRow = page.locator('#uh-sb-views [data-uh-nav-saved]').first();
    await expect(savedRow).toContainText('안 읽은 연합 글');
    await savedRow.click();
    await expect(page.locator('#home-ap-timeline .uh-tl-title')).toContainText('안 읽은 연합 글');
    await page.locator('#uh-sb-views [data-uh-del-saved]').first().click();
    await expect(page.locator('#uh-sb-views [data-uh-nav-saved]')).toHaveCount(0);

    // Click federated post -> renders into thread focus/reply slots; sidebar navigation closes thread cleanly
    await page.locator('#uh-ap-sidebar [data-uh-nav-view="fed-home"]').click();
    await page.locator('#home-ap-timeline .uh-post .uh-post-body').first().click();
    await expect(page.locator('#home-ap-thread')).toBeVisible();
    await expect(page.locator('#home-ap-thread .uh-th-focus-slot')).toContainText('연합 타임라인 투표 게시물입니다.');
    await expect(page.locator('#home-ap-thread .uh-th-replies')).toContainText('연합 스레드 답글 본문입니다.');
    await page.locator('#uh-ap-sidebar [data-uh-nav-view="fed-home"]').click();
    await expect(page.locator('#home-ap-thread')).toBeHidden();

    // Click hashtag chip -> tag timeline + pin hashtag
    await page.locator('#home-ap-timeline .uh-tag-chip', { hasText: '#activitypub' }).first().click();
    await expect(page.locator('#home-ap-timeline .uh-tl-title')).toContainText('#activitypub');
    await page.locator('[data-uh-action="pin-tag"]').click();
    await expect(page.locator('#uh-sb-views [data-uh-nav-saved]').first()).toContainText('#activitypub');

    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });

  test('AP sidebar omits badges on fed-home/own-posts and clears unread dots and badges when opening posts or DMs', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    await mockSidebarApis(page);
    await authenticateOwner(page, 'apsidebar05');

    // fed-home and own-posts omit right-side count badges and rail dots even when unread/own counts are non-zero
    const sb = page.locator('#uh-ap-sidebar');
    await expect(sb.locator('[data-uh-nav-view="fed-home"] .uh-sb-badge')).toHaveCount(0);
    await expect(sb.locator('[data-uh-nav-view="fed-home"] .uh-sb-rail-dot')).toHaveCount(0);
    await expect(sb.locator('[data-uh-nav-view="own-posts"] .uh-sb-badge')).toHaveCount(0);
    await expect(sb.locator('[data-uh-nav-view="own-posts"] .uh-sb-rail-dot')).toHaveCount(0);

    // Static total-count buttons omit rail dots, while unread/pending buttons keep rail dots until cleared
    await expect(sb.locator('[data-uh-nav-view="bookmarks"] .uh-sb-rail-dot')).toHaveCount(0);
    await expect(sb.locator('[data-uh-nav-view="following"] .uh-sb-rail-dot')).toHaveCount(0);
    await expect(sb.locator('[data-uh-nav-view="followers"] .uh-sb-rail-dot')).toHaveCount(0);
    await expect(sb.locator('[data-uh-nav-view="conversations"] .uh-sb-badge')).toHaveText('1');
    await expect(sb.locator('[data-uh-nav-view="conversations"] .uh-sb-rail-dot')).toHaveCount(1);

    // Opening an unread federated post immediately clears the unread dot on both the timeline card and the thread focus card
    await sb.locator('[data-uh-nav-view="fed-home"]').click();
    const card = page.locator('#home-ap-timeline .uh-post[data-uh-fed-id="501"]');
    await expect(card).toHaveClass(/is-unread/);
    await expect(card.locator('[data-uh-toggle-unread="501"]')).toHaveAttribute('data-uh-unread-val', '1');
    await expect(card.locator('.uh-unread-dot')).not.toHaveClass(/is-read/);

    await card.locator('.uh-post-body').click();
    await expect(page.locator('#home-ap-thread')).toBeVisible();
    const focusCard = page.locator('#home-ap-thread .uh-th-focus-slot .uh-post[data-uh-fed-id="501"]');
    await expect(card).not.toHaveClass(/is-unread/);
    await expect(card.locator('[data-uh-toggle-unread="501"]')).toHaveAttribute('data-uh-unread-val', '0');
    await expect(card.locator('.uh-unread-dot')).toHaveClass(/is-read/);
    await expect(focusCard).not.toHaveClass(/is-unread/);
    await expect(focusCard.locator('[data-uh-toggle-unread="501"]')).toHaveAttribute('data-uh-unread-val', '0');
    await expect(focusCard.locator('.uh-unread-dot')).toHaveClass(/is-read/);

    // Toggling unread from inside the thread reader syncs both the thread card and the timeline card
    await focusCard.locator('[data-uh-toggle-unread="501"]').click();
    await expect(card).toHaveClass(/is-unread/);
    await expect(card.locator('.uh-unread-dot')).not.toHaveClass(/is-read/);
    await expect(focusCard).toHaveClass(/is-unread/);
    await expect(focusCard.locator('.uh-unread-dot')).not.toHaveClass(/is-read/);

    await focusCard.locator('[data-uh-toggle-unread="501"]').click();
    await expect(card).not.toHaveClass(/is-unread/);
    await expect(card.locator('.uh-unread-dot')).toHaveClass(/is-read/);
    await expect(focusCard).not.toHaveClass(/is-unread/);
    await expect(focusCard.locator('.uh-unread-dot')).toHaveClass(/is-read/);

    // Opening an unread DM conversation clears the DM unread badge and rail dot in AP Sidebar
    await sb.locator('[data-uh-nav-view="conversations"]').click();
    await expect(page.locator('.uh-dm-row.is-unread')).toHaveCount(1);
    await page.locator('.uh-dm-row .uh-row-excerpt').first().click();
    await expect(page.locator('#home-ap-thread')).toBeVisible();
    await expect(page.locator('.uh-dm-row.is-unread')).toHaveCount(0);
    await expect(sb.locator('[data-uh-nav-view="conversations"] .uh-sb-badge')).toHaveCount(0);
    await expect(sb.locator('[data-uh-nav-view="conversations"] .uh-sb-rail-dot')).toHaveCount(0);

    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });

  test('owner creates, edits, toggles post membership, and deletes custom lists', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    await mockSidebarApis(page);
    await authenticateOwner(page, 'apsidebar02');

    // Open create list dialog
    await page.locator('#uh-new-list-btn').click();
    const dlg = page.locator('#uh-list-dialog[open]');
    await expect(dlg).toBeVisible();
    await dlg.locator('#uh-list-title-input').fill('AI 연구자');
    await dlg.locator('#uh-list-exclusive-input').check();
    await dlg.locator('input[data-member-iri="https://remote.example/users/alice"]').check();
    await dlg.locator('#uh-list-save-btn').click();
    await expect(dlg).toBeHidden();

    // List appears in sidebar and opens with banner + filtered feed
    await expect(page.locator('#uh-sb-lists')).toContainText('AI 연구자');
    await expect(page.locator('.uh-list-banner')).toContainText('홈 제외');
    await expect(page.locator('.uh-list-banner')).toContainText('멤버 1명');
    await expect(page.locator('#home-ap-timeline .uh-post')).toHaveCount(1);
    await expect(page.locator('#home-ap-timeline')).toContainText('Alice Researcher');

    // Open post overflow popover -> toggle list membership
    await page.locator('#home-ap-timeline [data-uh-post-menu]').first().click();
    const pop = page.locator('#uh-post-popover');
    await expect(pop).toBeVisible();
    await expect(pop.locator('[data-pop-list]').first()).toContainText('AI 연구자');
    await page.keyboard.press('Escape');

    // Edit & delete list
    await page.locator('[data-uh-edit-list]').click();
    await expect(dlg).toBeVisible();
    await dlg.locator('#uh-list-delete-btn').click();
    await dlg.locator('#uh-list-delete-btn').click();
    await expect(dlg).toBeHidden();
    await expect(page.locator('#uh-sb-lists')).not.toContainText('AI 연구자');

    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });

  test('owner uses DM conversations, activity feed, quote requests, blocks, pending following tab, and full composer modal', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    const { calls } = await mockSidebarApis(page);
    await authenticateOwner(page, 'apsidebar03');

    // DM Conversations + mark read + clicking row opens sticky DM thread with inline quick reply + New DM opens composer set to direct
    await page.locator('#uh-ap-sidebar [data-uh-nav-view="conversations"]').click();
    await expect(page.locator('.uh-dm-row')).toHaveCount(1);
    await page.locator('[data-uh-dm-read]').first().click();
    await expect(page.locator('[data-uh-dm-read]')).toHaveCount(0);
    await page.locator('.uh-dm-row .uh-row-excerpt').first().click();
    await expect(page.locator('#home-ap-thread')).toBeVisible();
    await expect(page.locator('#uh-th-quickreply-input')).toBeVisible();
    await page.locator('#uh-th-quickreply-input').fill('DM 빠른 답장 테스트');
    await page.locator('#uh-th-quickreply-submit').click();
    await expect(page.locator('#home-ap-thread .uh-th-replies')).toContainText('DM 빠른 답장 테스트');
    await page.locator('[data-uh-thread-close]').click();
    await expect(page.locator('#home-ap-thread')).toBeHidden();
    await page.locator('[data-uh-action="new-dm"]').click();
    const composeDlg = page.locator('dialog#panel-note-compose[open]');
    await expect(composeDlg).toBeVisible();
    await expect(composeDlg.locator('#note-compose-visibility')).toHaveValue('direct');
    await composeDlg.locator('[data-close-compose]').first().click();
    await expect(composeDlg).toBeHidden();

    // Activity feed + orthogonal filter
    await page.locator('#uh-ap-sidebar [data-uh-nav-view="activity"]').click();
    await expect(page.locator('.uh-act-row')).toHaveCount(2);
    await page.locator('[data-uh-act-filter="favourite"]').click();
    await expect(page.locator('.uh-act-row')).toHaveCount(1);

    // Quote requests + localized state badges (zero raw English pending) + approve
    await page.locator('#uh-ap-sidebar [data-uh-nav-view="quotes"]').click();
    await expect(page.locator('.uh-quote-row')).toHaveCount(1);
    await expect(page.locator('.uh-quote-row').first()).toContainText('대기');
    await expect(page.locator('.uh-quote-row').first()).not.toContainText(/\bpending\b/i);
    await page.locator('[data-uh-quote-state="approved"]').first().click();
    await expect(page.locator('#home-ap-timeline')).toContainText('승인된 인용');

    // Blocks + add & unblock
    await page.locator('#uh-ap-sidebar [data-uh-nav-view="blocks"]').click();
    await expect(page.locator('.uh-block-row')).toHaveCount(1);
    await page.locator('#uh-block-target-input').fill('@troll@bad.example');
    await page.locator('#uh-block-add-form button[type="submit"]').click();
    await expect(page.locator('.uh-block-row')).toHaveCount(2);
    await page.locator('[data-uh-unblock-id]').first().click();
    await expect(page.locator('.uh-block-row')).toHaveCount(1);

    // Following pending tab in Center Canvas while Column 3 KB stays visible
    await page.locator('#uh-ap-sidebar [data-uh-nav-view="following"]').click();
    await expect(page.locator('.home-b-right .home-b-kb')).toBeVisible();
    await page.locator('[data-uh-following-state="pending"]').click();
    await expect(page.locator('#home-ap-connections')).toContainText('Carol Locked');
    await expect(page.locator('#home-ap-connections')).toContainText('요청 중');

    // Full Compose Modal from sidebar CTA submits note with visibility & poll UI available
    await page.locator('#uh-new-note-btn').click();
    await expect(composeDlg).toBeVisible();
    await expect(composeDlg.locator('#btn-note-compose-media')).toBeVisible();
    await expect(composeDlg.locator('#btn-note-compose-poll')).toBeVisible();
    await composeDlg.locator('#note-compose-text').fill('사이드바 통합 작성 테스트');
    await composeDlg.locator('#btn-note-compose').click();
    await expect(composeDlg).toBeHidden();
    expect(calls.some((c) => c.method === 'POST' && c.path === '/api/federation/notes' && c.body && c.body.content === '사이드바 통합 작성 테스트')).toBe(true);

    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });

  test('visitor mode enforces RD11/FNU6 zero leakage, zero duplicate controls, and mobile 412px off-canvas drawer', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1400, height: 900 });
    await page.context().clearCookies();
    const { calls } = await mockSidebarApis(page, { visitor: true });
    await page.goto('/@e2eadmin/', { waitUntil: 'domcontentloaded' });
    await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('anonymous');

    // Visitor sidebar renders public timelines only; zero owner controls, zero duplicate Follow/Copy buttons
    const sb = page.locator('#uh-ap-sidebar');
    await expect(sb).toBeVisible();
    await expect(sb.locator('[data-uh-visitor-kind="all"]')).toBeVisible();
    await expect(sb.locator('[data-uh-visitor-kind="note"]')).toBeVisible();
    await expect(sb.locator('[data-uh-visitor-kind="article"]')).toBeVisible();
    await expect(sb.locator('[data-uh-visitor-kind="pinned"]')).toBeVisible();
    await expect(sb.locator('[data-uh-visitor-kind="media"]')).toBeVisible();
    await expect(sb.locator('[data-uh-visitor-kind="poll"]')).toBeVisible();
    await expect(sb.locator('[data-uh-nav-tag="activitypub"]')).toBeVisible();
    await expect(sb.getByText('공개 타임라인', { exact: true })).toHaveCount(1);

    await expect(sb.locator('#uh-new-note-btn')).toHaveCount(0);
    await expect(sb.locator('#uh-follow-btn')).toHaveCount(0);
    await expect(sb.locator('#uh-copy-handle-btn')).toHaveCount(0);
    await expect(sb.locator('[data-uh-nav-view="fed-home"]')).toHaveCount(0);
    await expect(sb.locator('[data-uh-nav-view="conversations"]')).toHaveCount(0);
    await expect(sb.locator('[data-uh-nav-view="blocks"]')).toHaveCount(0);
    await expect(page.locator('#panel-note-compose')).toHaveCount(0);
    await expect(page.locator('#home-ap-timeline .uh-tl-head [data-uh-kind]')).toHaveCount(0);

    // Filter by pinned via Visitor sidebar
    await sb.locator('[data-uh-visitor-kind="pinned"]').click();
    await expect(page.locator('#home-ap-timeline .uh-post')).toHaveCount(1);
    expect(calls.some((c) => c.path.startsWith('/api/federation/'))).toBe(false);

    // Visitor 56px icon rail opens featured hashtags flyout without leaking owner menus
    await page.locator('#uh-rail-toggle-btn').click();
    await expect(page.locator('#homewrap')).toHaveAttribute('data-sidebar-rail', '1');
    await page.locator('#uh-ap-sidebar [data-uh-rail-flyout="v-tags"]').click();
    await expect(page.locator('#uh-rail-flyout [data-uh-nav-tag="activitypub"]')).toBeVisible();
    await expect(page.locator('#uh-rail-flyout [data-uh-action="new-list"]')).toHaveCount(0);
    await page.keyboard.press('Escape');
    await page.locator('#uh-rail-toggle-btn').click();

    // Narrow 412px mobile viewport: single DOM #uh-ap-sidebar moves into #uh-ap-drawer
    await page.setViewportSize({ width: 412, height: 915 });
    await expect(page.locator('#uh-narrow-bar')).toBeVisible();
    await expect(page.locator('#home-mobile-tabs')).toBeVisible();
    await expect(page.locator('#uh-ap-sidebar')).toHaveCount(1);

    await page.locator('#uh-drawer-open-btn').click();
    await expect(page.locator('#uh-drawer-body #uh-ap-sidebar')).toBeVisible();
    await expect(page.locator('#uh-drawer-body #uh-rail-toggle-btn')).toBeHidden();
    await expect(page.locator('#uh-drawer-body [data-uh-action="new-list"]:visible')).toHaveCount(0);
    await page.locator('#uh-drawer-body [data-uh-visitor-kind="note"]').click();
    await expect(page.locator('#uh-drawer-open-btn')).toHaveAttribute('aria-expanded', 'false');
    await expect(page.locator('#home-ap-timeline .uh-post')).toHaveCount(1);

    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });

  test('live backend integration for custom lists and saved views returns zero 4xx/5xx errors without route mocks', async ({ page }) => {
    const errors = watchErrors(page);
    const failedApiCalls = [];
    page.on('response', (res) => {
      const url = res.url();
      if (url.includes('/api/federation/') && res.status() >= 400) {
        failedApiCalls.push({ status: res.status(), method: res.request().method(), url });
      }
    });

    await page.setViewportSize({ width: 1400, height: 900 });
    await authenticateOwner(page, 'apsidebar04');
    await expect(page.locator('#uh-ap-sidebar')).toBeVisible();

    // Real custom list create -> edit (loads members with limit=0 and following with limit=80) -> delete
    await page.locator('#uh-new-list-btn').click();
    const dlg = page.locator('#uh-list-dialog[open]');
    await expect(dlg).toBeVisible();
    await dlg.locator('#uh-list-title-input').fill('실제 백엔드 리스트');
    await dlg.locator('#uh-list-exclusive-input').check();
    await dlg.locator('#uh-list-save-btn').click();
    await expect(dlg).toBeHidden();
    await expect(page.locator('#uh-sb-lists')).toContainText('실제 백엔드 리스트');

    await page.locator('[data-uh-edit-list]').click();
    await expect(dlg).toBeVisible();
    await dlg.locator('#uh-list-title-input').fill('수정된 백엔드 리스트');
    await dlg.locator('#uh-list-save-btn').click();
    await expect(dlg).toBeHidden();
    await expect(page.locator('#uh-sb-lists')).toContainText('수정된 백엔드 리스트');

    await page.locator('[data-uh-edit-list]').click();
    await expect(dlg).toBeVisible();
    await dlg.locator('#uh-list-delete-btn').click();
    await dlg.locator('#uh-list-delete-btn').click();
    await expect(dlg).toBeHidden();
    await expect(page.locator('#uh-sb-lists')).not.toContainText('수정된 백엔드 리스트');

    // Real saved view on unfiltered fed-home (config: { kind: 'all' }) and filtered unread fed-home
    await page.locator('#uh-ap-sidebar [data-uh-nav-view="fed-home"]').click();
    await page.locator('[data-uh-action="toggle-save-view"]').click();
    await page.locator('#uh-save-view-title').fill('전체 연합 스트림');
    await page.locator('#uh-save-view-form button[type="submit"]').click();
    await expect(page.locator('#uh-sb-views [data-uh-nav-saved]').first()).toContainText('전체 연합 스트림');

    await page.locator('[data-uh-toggle-unread-only]').click();
    await page.locator('[data-uh-action="toggle-save-view"]').click();
    await page.locator('#uh-save-view-title').fill('미읽음 필터 뷰');
    await page.locator('#uh-save-view-form button[type="submit"]').click();
    await expect(page.locator('#uh-sb-views')).toContainText('미읽음 필터 뷰');

    while ((await page.locator('#uh-sb-views [data-uh-del-saved]').count()) > 0) {
      const before = await page.locator('#uh-sb-views [data-uh-del-saved]').count();
      await page.locator('#uh-sb-views [data-uh-del-saved]').first().click();
      await expect(page.locator('#uh-sb-views [data-uh-del-saved]')).toHaveCount(before - 1);
    }

    // Seed 14 real own notes via live POST /api/federation/notes to verify deep-scroll sticky right column & inline quick reply without mocks
    await page.evaluate(async () => {
      for (let i = 1; i <= 14; i += 1) {
        const res = await fetch('/api/federation/notes', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
          body: JSON.stringify({ content: `깊은 스크롤 검증용 라이브 노트 #${i} — 오른쪽 칼럼 sticky 글타래 리더와 스마트 하단 도킹 KB 동작을 확인하기 위한 본문입니다. 충분히 긴 문단으로 카드 높이를 확보합니다.` }),
        });
        if (!res.ok) throw new Error('Failed to seed note #' + i + ': ' + res.status);
      }
    });
    await page.locator('#uh-ap-sidebar [data-uh-nav-view="own-posts"]').click();
    await expect.poll(() => page.locator('#home-ap-timeline .uh-post').count()).toBeGreaterThanOrEqual(14);

    // Scroll deeply down .home-stage and verify smart sticky-bottom .home-b-kb stays visible in viewport with zero inner scroll
    const deepKbState = await page.evaluate(() => {
      const stage = document.getElementById('home-stage');
      stage.scrollTop = Math.min(1400, stage.scrollHeight - stage.clientHeight);
      const kb = document.querySelector('.home-b-kb');
      const r = kb.getBoundingClientRect();
      const cs = getComputedStyle(kb);
      return {
        scrollTop: Math.round(stage.scrollTop),
        kbBottom: Math.round(r.bottom),
        kbTop: Math.round(r.top),
        kbPosition: cs.position,
        kbOverflowY: cs.overflowY,
      };
    });
    expect(deepKbState.scrollTop).toBeGreaterThanOrEqual(800);
    expect(deepKbState.kbPosition).toBe('sticky');
    expect(deepKbState.kbOverflowY).toBe('visible');
    expect(deepKbState.kbBottom).toBeGreaterThan(200);
    expect(deepKbState.kbTop).toBeLessThan(900);

    // Click a deep post card -> #home-ap-thread opens sticky INSIDE viewport with zero scrollTop reset + live inline quick reply works
    const deepCard = page.locator('#home-ap-timeline .uh-post').nth(8);
    await deepCard.scrollIntoViewIfNeeded();
    await page.waitForTimeout(150);
    const scrollBeforeClick = await page.evaluate(() => Math.round(document.getElementById('home-stage').scrollTop));
    expect(scrollBeforeClick).toBeGreaterThanOrEqual(800);
    await deepCard.locator('.uh-post-body').click();
    await expect(page.locator('#home-ap-thread')).toBeVisible();
    await expect(deepCard).toHaveAttribute('aria-current', 'true');
    const threadGeom = await page.evaluate(() => {
      const stage = document.getElementById('home-stage');
      const th = document.getElementById('home-ap-thread');
      const r = th.getBoundingClientRect();
      return {
        scrollAfter: Math.round(stage.scrollTop),
        top: Math.round(r.top),
        bottom: Math.round(r.bottom),
        vh: window.innerHeight,
        position: getComputedStyle(th).position,
      };
    });
    expect(threadGeom.position).toBe('sticky');
    expect(Math.abs(threadGeom.scrollAfter - scrollBeforeClick)).toBeLessThanOrEqual(10);
    expect(threadGeom.top).toBeGreaterThanOrEqual(40);
    expect(threadGeom.top).toBeLessThanOrEqual(140);
    expect(threadGeom.bottom).toBeLessThanOrEqual(threadGeom.vh + 2);

    // Submit live inline quick reply inside sticky thread reader
    await page.locator('#uh-th-quickreply-input').fill('하단 스크롤 라이브 빠른 답글 검증');
    await page.locator('#uh-th-quickreply-submit').click();
    await expect(page.locator('#home-ap-thread .uh-th-replies')).toContainText('하단 스크롤 라이브 빠른 답글 검증');

    await expectNoRawKeys(page);
    expect(failedApiCalls, 'live /api/federation/ requests must all return 2xx').toEqual([]);
    expect(errors).toEqual([]);
  });
});

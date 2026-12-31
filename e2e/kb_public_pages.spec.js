const { test, expect } = require('@playwright/test');
const { authenticateOwner, json, watchErrors, expectNoRawKeys, kbItem, contribution, installJsonApi } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

// The public pages of public_kb.js (/themes, /themes/{number}/) and the shared KB Common Workspace Home (/kb/{number}/). The JSON answers have the shapes of api/server.py: "_collection_response" with "_kb_collection_item" (GET /kb), "themes_collection_route" (GET /themes), "_theme_view" (GET /themes/{number}/), and "_member_view" (GET /kb/{number}/members).
// The E2E server runs in single mode and its database has no shared/extra theme seeded. Thus "/kb/101/" (a shared knowledge base) and "/themes/202/" (a theme) get 404 from it. For "/themes/202/" this spec gives the HTML page of "/themes" with the bootstrap of "theme_detail"; for "/kb/101/" it gives the Common Workspace Home HTML of "/@e2eadmin/" with the pinned API base "/kb/101/" and the JSON endpoints of the workspace.

const ORIGIN = 'http://127.0.0.1:8766';
const ADMIN_BASE = '/@e2eadmin/';

// The theme 202 with a shared knowledge base of this server, a shared knowledge base of the server b.example (no number, the origin link "url", and "remote_id"), and a public personal knowledge base of an account with the reputation level "limited".
const THEME_202 = { number: '202', url: ORIGIN + '/themes/202/', label: 'Dragons · Elves', description: 'Dragons, Elves', knowledge_type: 'fictional', state: 'active', top_entities: ['Dragon', 'Elf'], shared_knowledge_bases: 1, remote_knowledge_bases: 1, visible_contributions: 3, last_activity_at: 1700000000, knowledge_bases: [
  { number: '102', label: 'Fantasy Lore', is_personal: false, knowledge_type: 'fictional', url: ORIGIN + '/kb/102/', remote: false, server: null },
  { number: null, label: 'Elf Atlas', is_personal: false, knowledge_type: 'fictional', url: 'https://b.example/kb/77/', remote: true, server: 'b.example', remote_id: 4 },
  { number: '1000099', label: 'Carol Notes', is_personal: true, knowledge_type: null, url: null, remote: false, server: null, limited: true }
] };

const THEMES = [
  { number: '202', url: ORIGIN + '/themes/202', label: 'Dragons · Elves', description: 'Dragons, Elves', knowledge_type: 'fictional', state: 'active', knowledge_bases: 2, remote_knowledge_bases: 1, top_entities: ['Dragon', 'Elf'], peer_servers: ['b.example'] },
  { number: '201', url: ORIGIN + '/themes/201', label: 'Railway · Steam', description: '', knowledge_type: 'real', state: 'active', knowledge_bases: 1, remote_knowledge_bases: 0, top_entities: ['Steam Engine'], peer_servers: [] },
  { number: '203', url: ORIGIN + '/themes/203', label: 'Canals', description: '', knowledge_type: 'real', state: 'merged', knowledge_bases: 0, remote_knowledge_bases: 0, top_entities: [], peer_servers: [] }
];

async function expectZeroOverflow(page, label) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow, `${label} horizontal overflow`).toBeLessThanOrEqual(1);
}

function collection(path, key, items) {
  return { id: ORIGIN + path, type: 'OrderedCollection', totalItems: items.length, first: ORIGIN + path + '?page=true', [key]: items };
}

// Give the HTML page of "fromPath" for the navigation to "path", with the view "view" and the reference "ref" in the bootstrap.
async function servePublicView(page, path, fromPath, view, ref) {
  await page.route((u) => u.pathname === path, async (route) => {
    const req = route.request();
    if (req.resourceType() !== 'document') return route.fallback();
    const res = await route.fetch({ url: new URL(fromPath, req.url()).toString() });
    expect(res.status()).toBe(200);
    const html = (await res.text()).replace(/"view": "[a-z_]+", "ref": ""/, '"view": "' + view + '", "ref": "' + ref + '"');
    expect(html).toContain('"view": "' + view + '", "ref": "' + ref + '"');
    return route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: html });
  });
}

// Serve the Common Workspace Home HTML of /@e2eadmin/ at /kb/101/ and answer the workspace JSON routes.
async function serveSharedKbHome(page, state, signedIn) {
  await page.route((u) => u.pathname.startsWith('/kb/101/'), async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (req.resourceType() === 'document') {
      const res = await route.fetch({ url: new URL(ADMIN_BASE + url.search, url).toString() });
      expect(res.status()).toBe(200);
      const html = (await res.text()).replace(/(<meta name="claire-api-base" content=")[^"]*(")/, '$1/kb/101/$2');
      expect(html).toContain('<meta name="claire-api-base" content="/kb/101/"');
      return route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: html });
    }
    if (url.pathname === '/kb/101/whoami') {
      return json(route, signedIn
        ? { scope: 'owner', server: { mode: 'network' }, relation: 'owner', is_admin: true, kb_kind: 'shared', kb_number: '101', kb_archived: false, kb_capabilities: ['read', 'review', 'curate', 'maintain', 'document_merge', 'remove', 'settings', 'people', 'contribute_direct'], kb_role: 'moderator' }
        : { scope: 'anonymous', server: { mode: 'network' }, relation: 'visitor', is_admin: false, kb_kind: 'shared', kb_number: '101', kb_archived: false, kb_capabilities: ['read'], kb_role: null });
    }
    if (url.pathname === '/kb/101/stats') {
      const kb = state.kbs[0];
      return json(route, { documents: kb.stats.documents, entities: kb.stats.entities, relations: kb.stats.relations, kb_id: 101, theme_label: kb.label, active_jobs: [] });
    }
    if (url.pathname === '/kb/101/documents') {
      const docs = state.contributions.map((c) => ({ id: c.document, title: c.title, source_type: 'web', fetched_at: 1700000000, hidden: c.state === 'hidden' ? 1 : 0, pinned: 0 }));
      return json(route, { documents: docs, format_status: null, kb_id: 101, theme_label: state.kbs[0].label, next_before: null, total: docs.length });
    }
    if (url.pathname === '/kb/101/graph') {
      return json(route, {
        nodes: [
          { id: 'ent-1', label: 'Railway Act', group: 'Concept', obs: 'Act', degree: 1, sources: ['copy-1'], created_at: 1700000000 },
          { id: 'ent-2', label: 'Steam Rail', group: 'Tool', obs: 'Rail', degree: 1, sources: ['copy-1', 'copy-2'], created_at: 1700000000 }
        ],
        edges: [{ id: 'e-1', from: 'ent-1', to: 'ent-2', label: 'related_to' }],
        types: ['Concept', 'Tool'],
        rel_types: ['related_to'],
        stats: { entities: 2, relations: 1, max_degree: 1 },
        kb_id: 101,
        theme_label: state.kbs[0].label
      });
    }
    return route.fallback();
  });
}

// The recent activity across servers that the root page has in its JSON element ("_recent_activity" with "knowledge_federation.recent"): the three kinds. An account that is not public has "account" null.
const RECENT = {
  recent: [
    { kind: 'curation', at: 1700000400, server: 'b.example', label: 'Elf Atlas', url: 'https://b.example/kb/77/', knowledge_base: { number: '101', label: 'Modern History', url: ORIGIN + '/kb/101/' } },
    { kind: 'accepted_contribution', at: 1700000300, server: 'b.example', label: 'Elf Atlas', url: 'https://b.example/kb/77/', account: { username: 'ben', display_name: 'Ben' } },
    { kind: 'accepted_contribution', at: 1700000200, server: 'b.example', label: 'Elf Atlas', url: 'https://b.example/kb/77/', account: null },
    { kind: 'remote_knowledge_base', at: 1700000100, server: 'b.example', label: 'Elf Atlas', url: 'https://b.example/kb/77/', knowledge_type: 'fictional' }
  ]
};

function installPublicApi(page, state) {
  return installJsonApi(page, (u) => u.pathname === '/kb' || u.pathname === '/themes' || /^\/(kb|themes)\/\d+\//.test(u.pathname), ({ path, method }) => {
    if (method !== 'GET') return null;
    if (path === '/kb') return [{ ...collection('/kb', 'knowledge_bases', state.kbs), personal_kb: null, multi_theme: true }];
    if (path === '/kb/101/') return [{ knowledge_base: state.kbs[0] }];
    if (path === '/kb/101/contributions') return [collection('/kb/101/contributions', 'contributions', state.contributions)];
    if (path === '/kb/101/members') return [collection('/kb/101/members', 'members', state.members)];
    if (path === '/kb/101/cases') return [{ cases: [], next_cursor: null }];
    if (path === '/kb/101/timeline') return [{ entries: [], next_cursor: null }];
    if (path === '/kb/101/timeline/permissions') return [{ permissions: { scribe_state: 'disabled', can_post: false, can_reply: false, can_react: false, can_upload_media: false, can_create_case: false, can_link_case_item: false, can_terminate: false } }];
    if (path === '/themes') return [collection('/themes', 'themes', THEMES)];
    if (path === '/themes/202/') return [state.theme];
    return null;
  });
}

// The view of a contribution for a reader that is not a reviewer and not the contributor ("_contribution_view" with full false): no reason, no revisions, no removal at the origin, and no offer.
function publicView(c) {
  const { origin_removed, reason, revisions, offer, contributor_reputation, ...rest } = c;
  return rest;
}

function makeState(signedIn) {
  const state = {
    kbs: [
      kbItem(101, { label: 'Modern History', description: 'History of the 19th century', role: signedIn ? 'moderator' : null, membership_state: signedIn ? 'active' : null, stats: { documents: 30, entities: 120, relations: 80 } }),
      kbItem(102, { label: 'Fantasy Lore', description: 'Dragons and elves', knowledge_type: 'fictional', join_policy: 'open', state: 'archived', membership_state: signedIn ? 'pending' : null, reembed_required: true, stats: { documents: 4, entities: 9, relations: 2 } })
    ],
    // A reviewer (the admin) gets each state with the full view; an anonymous reader gets only the visible contributions.
    contributions: [
      contribution(9001, { document: 'copy-1', title: 'Railway Act 1844', contributor: { account: '5550001', display_name: 'Bob' } }),
      // A copy of a document of the server b.example by curation (federation design Section 10.1).
      contribution(9002, { document: 'copy-2', title: 'Rail Map 1850', origin: 'curation', contributor: { account: '1000001', display_name: 'E2E Admin' }, remote: { document: 'https://b.example/kb/901/documents/rail-map', knowledge_base: 'https://b.example/kb/901/', credit: 'https://b.example/users/dora' } }),
      // A contribution that an account of the server b.example offered (unit KF4): no local contributor, the credit is its actor.
      contribution(9003, { document: 'copy-3', title: 'Station List', contributor: null, remote: { document: 'https://b.example/@erin/documents/stations', knowledge_base: null, credit: 'https://b.example/users/erin' }, offer: { actor: 'https://b.example/users/erin', server: 'b.example', with_grant: false, grant_valid: false } }),
      ...(signedIn ? [contribution(9004, { document: 'copy-4', title: 'Hidden Draft', state: 'hidden', contributor: { account: '5550001', display_name: 'Bob' } })] : [])
    ],
    members: [
      { number: '101001', account: '1000001', username: 'e2eadmin', display_name: 'E2E Admin', role: 'moderator', state: 'active', requested_at: 1700000000, decided_at: 1700000000 },
      { number: '101002', account: '5550001', username: 'bob', display_name: 'Bob', role: 'member', state: 'active', requested_at: 1700000100, decided_at: 1700000200 },
      ...(signedIn ? [{ number: '101003', account: '5550002', username: 'carol', display_name: 'Carol', role: 'member', state: 'pending', requested_at: 1700000300, decided_at: null }] : [])
    ]
  };
  if (!signedIn) state.contributions = state.contributions.map(publicView);
  // The admin (and a reviewer of a shared knowledge base of the theme) gets the follow state of this server for each remote member; another reader gets "follows" false and no follow state.
  state.theme = signedIn ? { ...THEME_202, follows: true, knowledge_bases: THEME_202.knowledge_bases.map((k) => (k.remote ? { ...k, follow: 'accepted' } : k)) } : { ...THEME_202, follows: false };
  return state;
}

test('/kb HTML redirects to /themes with zero /kb links and zero .obs-view-switch', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  const { unknown } = await installPublicApi(page, makeState(false));
  await page.goto('/kb', { waitUntil: 'domcontentloaded' });
  await expect(page).toHaveURL(/\/themes$/);
  const root = page.locator('#public-kb-root');
  await expect(root.locator('.obs-page-head h1')).toContainText('테마');
  await expect(page.locator('header.appbar .pub-appbar-nav a[href="/themes"][aria-current="page"]')).toBeVisible();
  await expect(root.locator('.obs-catalog-card')).toHaveCount(2);
  await expect(page.locator('a[href="/kb"]')).toHaveCount(0);
  await expect(page.locator('.obs-view-switch')).toHaveCount(0);
  await expect(root.locator('.claire-pubnav')).toHaveCount(0);
  await expect(page.locator('footer.about-footer')).toBeVisible();
  await expect(page.locator('footer.about-footer a[href="/reference"]')).toHaveCount(0);
  await expectNoRawKeys(page);
  expect(unknown).toEqual([]);
  expect(errors).toEqual([]);
});

test('/kb/101/ Common Workspace Home and the themes as the admin: the actions, the members, the contributions, and a theme with a knowledge base of another server', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'kbpublic2');
  const state = makeState(true);
  const { unknown } = await installPublicApi(page, state);
  await serveSharedKbHome(page, state, true);
  await servePublicView(page, '/themes/202/', '/themes', 'theme_detail', '202');

  await page.goto('/kb/101/', { waitUntil: 'domcontentloaded' });
  const home = page.locator('#homewrap');
  await expect(home).toBeVisible();
  await expect(page.locator('#public-kb-root')).toHaveCount(0);
  await expect(page.locator('#home-flow')).toBeHidden();
  await expect(page.locator('#home-kb-label')).toHaveText('Modern History');
  await expect(page.locator('#home-kb-tags .claire-tag.ok')).toHaveText('중재자');
  await expect(page.locator('#home-kb-desc')).toHaveText('History of the 19th century');
  await expect(page.locator('#home-recent-title')).toHaveText('최근 기여');
  // A moderator: direct contribution, leave, and the links to the review and document merge pages; no join or fork control.
  const manage = page.locator('#home-shared-manage');
  await expect(manage).toBeVisible();
  await expect(page.locator('#home-shared-manage-title')).toHaveText('중재자 및 관리');
  await expect(manage.locator('[data-kb-act="direct"]')).toBeVisible();
  await expect(manage.locator('[data-kb-act="leave"]')).toHaveText('탈퇴');
  await expect(manage.locator('[data-kb-act="fork"]')).toHaveCount(0);
  await expect(manage.locator('[data-kb-act="join"]')).toHaveCount(0);
  await expect(manage.locator('a[href="/syndication?stage=contribute&tab=kb_manage&kb=101"]')).toHaveText('심사와 관리');
  await expect(manage.locator('a[href="/syndication?stage=contribute&tab=kb_manage&kb=101&subtab=merge"]')).toBeVisible();
  await expect(manage).toContainText('공유 지식 베이스에는 기여로만 문서를 넣습니다.');
  // The members: @username link when present, the role of an active member, and the state of a join request.
  const members = page.locator('#home-shared-members .home-shared-member-row');
  await expect(members).toHaveCount(3);
  await expect(members.nth(0).locator('a[href="/@e2eadmin/"]')).toHaveText('E2E Admin');
  await expect(members.nth(0).locator('.claire-tag')).toHaveText('중재자');
  await expect(members.nth(2).locator('.claire-tag')).toHaveText('가입 요청');
  await expect(page.locator('#home-map')).toBeVisible();
  await expect(page.locator('#home-themes')).toBeVisible();
  await expectNoRawKeys(page, '#homewrap');

  // The themes: the active ones only, with Observatory header, peer pills, and counts (zero /kb links or view switcher).
  await page.goto('/themes', { waitUntil: 'domcontentloaded' });
  const root = page.locator('#public-kb-root');
  await expect(page.locator('header.appbar .pub-appbar-nav a[href="/themes"][aria-current="page"]')).toBeVisible();
  await expect(root.locator('.claire-pubnav')).toHaveCount(0);
  await expect(root.locator('.obs-page-head')).toBeVisible();
  await expect(root.locator('.obs-page-head .obs-metrics')).toBeVisible();
  await expect(page.locator('a[href="/kb"]')).toHaveCount(0);
  await expect(page.locator('.obs-view-switch')).toHaveCount(0);
  await expect(page.locator('footer.about-footer')).toBeVisible();
  await expect(page.locator('footer.about-footer a[href="/reference"]')).toHaveCount(0);
  const cards = root.locator('article.claire-card.obs-catalog-card');
  await expect(cards).toHaveCount(2);
  await expect(cards.nth(0).locator('h2 a[href="/themes/202/"]')).toHaveText('Dragons · Elves');
  await expect(cards.nth(0).locator('.claire-tag.fic')).toHaveText('허구');
  await expect(cards.nth(0).locator('.obs-catalog-entities')).toContainText('Dragon');
  await expect(cards.nth(0).locator('.obs-catalog-peers')).toContainText('b.example');
  await expect(cards.nth(0).locator('.claire-tags')).toHaveText('지식 베이스 2개다른 서버 1개');
  await expect(cards.nth(1).locator('.claire-tags .claire-tag')).toHaveCount(1);
  await expectZeroOverflow(page, '/themes desktop light');
  await page.locator('#hamburger-btn').click();
  await expect(page.locator('#pop-hamburger-menu #color-scheme-btn')).toBeVisible();
  await page.locator('#pop-hamburger-menu #color-scheme-btn').click();
  await expect(page.locator('html')).toHaveAttribute('data-color-scheme', 'dark');
  await expectZeroOverflow(page, '/themes desktop dark');
  await page.setViewportSize({ width: 390, height: 844 });
  await expectZeroOverflow(page, '/themes mobile dark');
  await page.locator('#hamburger-btn').click();
  await expect(page.locator('#pop-hamburger-menu #color-scheme-btn')).toBeVisible();
  await page.locator('#pop-hamburger-menu #color-scheme-btn').click();
  await expect(page.locator('html')).toHaveAttribute('data-color-scheme', 'light');
  await expectZeroOverflow(page, '/themes mobile light');
  await page.setViewportSize({ width: 1360, height: 900 });
  await root.locator('.claire-chip', { hasText: '현실' }).click();
  await expect(cards).toHaveCount(1);
  await expect(cards.nth(0)).toContainText('Railway · Steam');
  await expect(root.locator('#pub-th-create-kb')).toBeVisible();
  await expectNoRawKeys(page);

  // The theme 202: the counts, zero legacy open_reader/open_graph header buttons, the shared knowledge base of this server with its View graph link (zero fork buttons), the one of b.example with the link to its origin and its server, and the personal one with the mark "limited".
  await page.goto('/themes/202/', { waitUntil: 'domcontentloaded' });
  await expect(root.locator('h1')).toContainText('Dragons · Elves');
  await expect(root.locator('a[href="/themes/202/read"], a[href="/themes/202/graph"], a[href="/themes/202/documents"], a[href="/themes/202/entities"], a[href="/themes/202/?view=reader"], a[href="/themes/202/?view=graph"]')).toHaveCount(0);
  await expect(root.locator('.claire-page-sub').last()).toHaveText('이 서버의 공유 지식 베이스 1개, 다른 서버 1개, 기여 3건');
  await expect(root.locator('.claire-tags').first()).toHaveText('DragonElf');
  await expect(root.locator('#th-contrib-btn')).toContainText('이 테마에 기여');
  await expect(root.locator('#th-make-kb-btn')).toBeVisible();
  const shared = root.locator('section.claire-card').nth(1);
  await expect(shared.locator('tbody tr')).toHaveCount(1);
  await expect(shared.locator('a[href="/kb/102/"]')).toHaveText('Fantasy Lore');
  await expect(shared.locator('[data-fork-kb]')).toHaveCount(0);
  await expect(shared.locator('a[href="/kb/102/entities?layers=1"]')).toBeVisible();
  const remote = root.locator('#th-remote-kbs');
  await expect(remote.locator('h2')).toHaveText('다른 서버의 공유 지식 베이스');
  await expect(remote.locator('tbody tr')).toHaveCount(1);
  const origin = remote.locator('a[href="https://b.example/kb/77/"]');
  await expect(origin).toHaveText('Elf Atlas');
  await expect(origin).toHaveAttribute('target', '_blank');
  await expect(origin).toHaveAttribute('rel', 'noopener noreferrer');
  await expect(remote.locator('tbody tr td').nth(1)).toHaveText('b.example');
  // The admin sees if this server follows the remote knowledge base (KNOWLEDGE_FEDERATION_DESIGN.md Section 9.2 rule 2).
  await expect(remote.locator('thead th').nth(2)).toHaveText('이 서버의 팔로우');
  await expect(remote.locator('[data-follow-state="accepted"]')).toHaveText('팔로우 중');
  // A knowledge base of another server has no page and no action on this server.
  await expect(remote.locator('a[href^="/kb/"], [data-fork-kb]')).toHaveCount(0);
  await expect(root.locator('a.claire-tag[href="/kb/1000099/"]')).toContainText('Carol Notes');
  await expect(root.locator('a.claire-tag[href="/kb/1000099/"] .claire-tag.warn')).toHaveText('제한');
  await expectNoRawKeys(page);
  expect(unknown).toEqual([]);
  expect(errors).toEqual([]);
});

test('the public pages without a sign-in: the link to the sign-in in place of the actions, and the link to the origin of a remote knowledge base', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  const state = makeState(false);
  const { unknown } = await installPublicApi(page, state);
  await serveSharedKbHome(page, state, false);
  await servePublicView(page, '/themes/202/', '/themes', 'theme_detail', '202');

  await page.goto('/kb/101/', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#homewrap')).toBeVisible();
  await expect(page.locator('#home-flow')).toBeHidden();
  await expect(page.locator('#home-kb-label')).toHaveText('Modern History');
  await expect(page.locator('#home-shared-manage-title')).toHaveText('공유 지식 베이스 참여');
  await expect(page.locator('#home-shared-manage a.claire-btn[href="/login?next=%2Fkb%2F101%2F"]')).toHaveText('로그인하고 참여');
  await expect(page.locator('#home-shared-manage [data-kb-act]')).toHaveCount(0);
  await expect(page.locator('#home-shared-members .home-shared-member-row')).toHaveCount(2);
  await expectNoRawKeys(page, '#homewrap');

  await page.goto('/themes/202/', { waitUntil: 'domcontentloaded' });
  const root = page.locator('#public-kb-root');
  await expect(root.locator('h1')).toContainText('Dragons · Elves');
  await expect(root.locator('a[href="/themes/202/read"], a[href="/themes/202/graph"], a[href="/themes/202/documents"], a[href="/themes/202/entities"], a[href="/themes/202/?view=reader"], a[href="/themes/202/?view=graph"]')).toHaveCount(0);
  await expect(root.locator('a.claire-btn[href="/login?next=%2Fthemes%2F202%2F"]')).toHaveText('로그인하고 참여');
  await expect(root.locator('#th-contrib-btn, #th-make-kb-btn, [data-fork-kb]')).toHaveCount(0);
  await expect(root.locator('#th-remote-kbs a[href="https://b.example/kb/77/"]')).toHaveAttribute('rel', 'noopener noreferrer');
  // A reader without a role gets no follow state.
  await expect(root.locator('#th-remote-kbs thead th')).toHaveCount(2);
  await expect(root.locator('[data-follow-state]')).toHaveCount(0);
  await expectNoRawKeys(page);
  expect(unknown).toEqual([]);
  expect(errors).toEqual([]);
});

test('the part of the root page about other servers: the three kinds of the recent activity across servers, and no list of the federated servers', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  const { unknown } = await installPublicApi(page, makeState(false));
  // The E2E server is in single mode and has no root page: the page of "/themes" gets the elements of the root page that public_kb.js reads ("public_directory_route" in network mode).
  await page.route((u) => u.pathname === '/themes', async (route) => {
    const req = route.request();
    if (req.resourceType() !== 'document') return route.fallback();
    const res = await route.fetch();
    const data = JSON.stringify(RECENT).replace(/</g, '\\u003c');
    const html = (await res.text()).replace('<main id="public-kb-root"', '<script type="application/json" id="public-home-recent-data">' + data + '</script><div id="public-home-recent"></div><main id="public-kb-root"');
    expect(html).toContain('id="public-home-recent"');
    return route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: html });
  });

  await page.goto('/themes', { waitUntil: 'domcontentloaded' });
  const host = page.locator('#public-home-recent');
  await expect(host.locator('[data-federated-server]')).toHaveCount(0);
  const items = host.locator('[data-federation-recent]');
  await expect(items).toHaveCount(4);
  // A curation: the shared knowledge base of this server and the source on the other server.
  await expect(items.nth(0)).toHaveAttribute('data-federation-recent', 'curation');
  await expect(items.nth(0)).toContainText('다른 서버에서 가져온 문서:');
  await expect(items.nth(0).locator('a[href="/kb/101/"]')).toHaveText('Modern History');
  await expect(items.nth(0).locator('a[href="https://b.example/kb/77/"]')).toHaveAttribute('rel', 'noopener noreferrer');
  // An approval of another server: a public account has a link to its profile; an account that is not public is not named.
  await expect(items.nth(1)).toContainText('다른 서버가 승인한 기여:');
  await expect(items.nth(1).locator('a[href="/@ben/"]')).toHaveText('Ben');
  await expect(items.nth(2)).toHaveAttribute('data-federation-recent', 'accepted_contribution');
  await expect(items.nth(2).locator('a[href^="/@"]')).toHaveCount(0);
  await expect(items.nth(2)).not.toContainText('기여자:');
  await expect(items.nth(3)).toContainText('새 공유 지식 베이스:');
  await expect(items.nth(3)).toContainText('b.example');
  await expectNoRawKeys(page);
  expect(unknown).toEqual([]);
  expect(errors).toEqual([]);
});

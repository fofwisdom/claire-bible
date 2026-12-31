const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors, expectNoRawKeys, kbItem, contribution, installJsonApi } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

function makeSharedState(over) {
  return {
    deniedByKb101: false,
    kb101: kbItem(101, {
      label: 'Virtualization KB',
      description: 'Hypervisors and virtualization',
      knowledge_type: 'real',
      seed_entities: [{ type: 'Product', name: 'VMware ESXi', norm_name: 'vmware esxi', aliases: ['ESXi'] }],
      role: 'moderator',
      membership_state: 'active',
      stats: { documents: 12, entities: 50, relations: 24 }
    }),
    kb102: kbItem(102, {
      label: 'Storage KB',
      description: 'SAN and block storage',
      knowledge_type: 'real',
      seed_entities: [{ type: 'Product', name: 'vSAN', norm_name: 'vsan', aliases: [] }],
      role: null,
      membership_state: null,
      stats: { documents: 5, entities: 20, relations: 10 }
    }),
    personalKb: kbItem(10, {
      label: 'Personal Lab Notes',
      is_personal: true,
      is_public: false,
      account_id: 1,
      knowledge_type: null,
      stats: { documents: 15, entities: 40, relations: 22 }
    }),
    rule: null,
    blocks: [],
    autos: [],
    contributions101: [
      contribution(9101, {
        title: 'ESXi Host Hardening',
        state: 'pending',
        approved: false,
        approved_at: null,
        origin: 'auto',
        contributor: { account: '5550002', display_name: 'Alice' }
      })
    ],
    contributors101: [
      { account: '5550002', username: 'alice', display_name: 'Alice', role: 'member', auto_count: 2, last_auto_at: 1700000500, denied: false }
    ],
    denials101: [],
    log101: [],
    ...over
  };
}

function makeCandidates(state, seeds, excluded) {
  const excludedSet = new Set((excluded || []).map((x) => String(typeof x === 'object' ? x.number : x)));
  const hasEsxi = (seeds || []).some((s) => s.type === 'Product' && String(s.name).toLowerCase() === 'esxi');
  const hasVsan = (seeds || []).some((s) => s.type === 'Product' && String(s.name).toLowerCase() === 'vsan');
  const edges = [];
  const matchedKbs = [];
  const candidates = [];

  if (hasEsxi && !state.deniedByKb101) {
    const isExcl = excludedSet.has('101');
    edges.push({
      user_type: 'Product',
      user_name: 'ESXi',
      user_norm_name: 'esxi',
      kb_number: '101',
      kb_label: 'Virtualization KB',
      kb_seed_type: 'Product',
      kb_seed_name: 'VMware ESXi',
      kb_seed_norm_name: 'vmware esxi',
      match_kind: 'alias',
      excluded: isExcl
    });
    const esxiDocs = isExcl ? [] : Array.from({ length: 7 }, (_, i) => ({
      document: `doc-esxi-${i + 1}`,
      title: `ESXi Operations Note ${i + 1}`,
      kb_number: '101',
      kb_label: 'Virtualization KB',
      knowledge_type: 'real',
      mode: 'direct',
      matched_seeds: [{ type: 'Product', name: 'ESXi', norm_name: 'esxi', match_kind: 'alias' }],
      kept_statements: 3 + i,
      dropped_statements: 0
    })).filter((c) => !state.blocks.includes(c.document));
    matchedKbs.push({
      number: '101',
      label: 'Virtualization KB',
      knowledge_type: 'real',
      mode: 'direct',
      excluded: isExcl,
      candidate_count: esxiDocs.length,
      matched_seeds: [{ type: 'Product', name: 'ESXi', norm_name: 'esxi', match_kind: 'alias' }]
    });
    candidates.push(...esxiDocs);
  }

  if (hasVsan) {
    const isExcl = excludedSet.has('102');
    edges.push({
      user_type: 'Product',
      user_name: 'vSAN',
      user_norm_name: 'vsan',
      kb_number: '102',
      kb_label: 'Storage KB',
      kb_seed_type: 'Product',
      kb_seed_name: 'vSAN',
      kb_seed_norm_name: 'vsan',
      match_kind: 'exact',
      excluded: isExcl
    });
    const vsanDocs = isExcl ? [] : [
      {
        document: 'doc-vsan-1',
        title: 'vSAN Cluster Sizing',
        kb_number: '102',
        kb_label: 'Storage KB',
        knowledge_type: 'real',
        mode: 'pending',
        matched_seeds: [{ type: 'Product', name: 'vSAN', norm_name: 'vsan', match_kind: 'exact' }],
        kept_statements: 5,
        dropped_statements: 1
      }
    ].filter((c) => !state.blocks.includes(c.document));
    matchedKbs.push({
      number: '102',
      label: 'Storage KB',
      knowledge_type: 'real',
      mode: 'pending',
      excluded: isExcl,
      candidate_count: vsanDocs.length,
      matched_seeds: [{ type: 'Product', name: 'vSAN', norm_name: 'vsan', match_kind: 'exact' }]
    });
    candidates.push(...vsanDocs);
  }

  return { edges, matched_kbs: matchedKbs, candidates };
}

async function installApi(page, state) {
  const sharedPool = [
    { type: 'Product', name: 'VMware ESXi', norm_name: 'vmware esxi', aliases: ['ESXi'], source: 'shared_kb', matching_kb_count: null },
    { type: 'Product', name: 'vSphere', norm_name: 'vsphere', aliases: ['VMware vSphere'], source: 'public_kb', matching_kb_count: null },
    { type: 'Product', name: 'vSAN', norm_name: 'vsan', aliases: [], source: 'personal_kb', matching_kb_count: null }
  ];
  return installJsonApi(page, (u) => ['/kb', '/themes', '/submissions', '/api/seed-entities/search', '/api/auto-rule', '/api/auto-rule/dry-run', '/api/reputation', '/api/contributions', '/api/mutual-collaborations', '/api/contribution-blocks', '/api/kb/remote-grants'].includes(u.pathname) || /^\/kb\/\d+\//.test(u.pathname) || u.pathname.startsWith('/api/contribution-blocks/'), ({ path, method, query, body }) => {
    if (path === '/kb' && method === 'GET') {
      const list = query.get('joined') === 'true' ? [state.kb101] : [state.kb101, state.kb102];
      return [{ type: 'OrderedCollection', totalItems: list.length, knowledge_bases: list, personal_kb: state.personalKb, multi_theme: true }];
    }
    if (path === '/themes') return [{ type: 'OrderedCollection', totalItems: 0, themes: [] }];
    if (path === '/submissions') return [{ submissions: [] }];
    if (path === '/api/reputation') return [{ level: 'good', approval_rate: 0.95, decisions: 12, limits: { pending: 100, auto_documents: null } }];
    if (path === '/api/mutual-collaborations') return [{ mutual_collaborations: [] }];
    if (path === '/api/kb/remote-grants') return [{ grants: [] }];
    if (path === '/api/contribution-blocks' && method === 'GET') return [{ documents: state.blocks }];
    const blockDoc = /^\/api\/contribution-blocks\/(.+)$/.exec(path);
    if (blockDoc && method === 'PUT') {
      const id = decodeURIComponent(blockDoc[1]);
      if (!state.blocks.includes(id)) state.blocks.push(id);
      return [{ ok: true }];
    }
    if (blockDoc && method === 'DELETE') {
      const id = decodeURIComponent(blockDoc[1]);
      state.blocks = state.blocks.filter((x) => x !== id);
      return [{ ok: true }];
    }
    if (path === '/api/contributions' && method === 'GET') {
      return [{ contributions: query.get('origin') === 'auto' ? state.autos : state.autos }];
    }
    if (path === '/api/seed-entities/search' && method === 'GET') {
      const q = (query.get('q') || '').toLowerCase();
      const scope = query.get('scope') || 'personal';
      if (scope === 'shared') {
        const entities = sharedPool.filter((e) => !q || e.name.toLowerCase().includes(q) || e.aliases.some((a) => a.toLowerCase().includes(q)));
        return [{ entities }];
      }
      const personalPool = [
        { type: 'Product', name: 'ESXi', norm_name: 'esxi', aliases: ['VMware ESXi'], source: 'personal_kb', matching_kb_count: state.deniedByKb101 ? 0 : 1 },
        { type: 'Product', name: 'vSAN', norm_name: 'vsan', aliases: [], source: 'personal_kb', matching_kb_count: 1 }
      ];
      const entities = personalPool.filter((e) => !q || e.name.toLowerCase().includes(q) || e.aliases.some((a) => a.toLowerCase().includes(q)));
      return [{ entities }];
    }
    if (path === '/api/auto-rule' && method === 'GET') {
      const seeds = state.rule ? state.rule.seed_entities : [];
      const excl = state.rule ? state.rule.excluded_kbs : [];
      return [{ server_switch: true, rule: state.rule, matches: makeCandidates(state, seeds, excl) }];
    }
    if (path === '/api/auto-rule/dry-run' && method === 'POST') {
      const seeds = body.seed_entities || [];
      const excl = body.excluded_kbs || [];
      return [{ server_switch: true, remote_state: 'on', targets: [], matches: makeCandidates(state, seeds, excl) }];
    }
    if (path === '/api/auto-rule' && method === 'PUT') {
      const seeds = (body.seed_entities || []).map((s) => ({ type: s.type, name: s.name, norm_name: String(s.name).toLowerCase(), aliases: String(s.name).toLowerCase() === 'esxi' ? ['VMware ESXi'] : [] }));
      const excl = (body.excluded_kbs || []).map((n) => ({ number: String(n), label: String(n) === '101' ? 'Virtualization KB' : 'Storage KB' }));
      state.rule = { state: body.state, include_uploads: !!body.include_uploads, seed_entities: seeds, excluded_kbs: excl, memberships: false, mutual: false, themes: [], activated_at: 1700001000 };
      const matches = makeCandidates(state, seeds, body.excluded_kbs || []);
      const count = body.state === 'active' ? matches.candidates.length : 0;
      return [{ ok: true, server_switch: true, rule: state.rule, matches, contributions: count }];
    }
    if (path === '/kb/101/' && method === 'GET') return [{ knowledge_base: state.kb101 }];
    if (path === '/kb/101/graph' && method === 'GET') return [{ nodes: [], edges: [], entities: [], relations: [] }];
    if (path === '/kb/101/documents' && method === 'GET') return [{ documents: [], next_before: null, total: 0 }];
    if (path === '/kb/101/cases' && method === 'GET') return [{ cases: [], next_cursor: null }];
    if (path === '/kb/101/timeline' && method === 'GET') return [{ entries: [], next_cursor: null }];
    if (path === '/kb/101/timeline/permissions' && method === 'GET') return [{ permissions: { scribe_state: 'disabled', can_post: false, can_reply: false, can_react: false, can_upload_media: false, can_create_case: false, can_link_case_item: false, can_terminate: false } }];
    if (path === '/kb/101/' && method === 'PATCH') {
      const updatedSeeds = (body.seed_entities || []).map((s) => ({ type: s.type, name: s.name, norm_name: String(s.name).toLowerCase(), aliases: [] }));
      Object.assign(state.kb101, body, body.seed_entities ? { seed_entities: updatedSeeds } : {});
      return [{ ok: true, knowledge_base: state.kb101 }];
    }
    if (path === '/kb/101/contributions' && method === 'GET') return [{ type: 'OrderedCollection', totalItems: state.contributions101.length, contributions: state.contributions101 }];
    if (path === '/kb/101/members') return [{ type: 'OrderedCollection', totalItems: 1, members: [{ number: '101001', account: '1000001', display_name: 'E2E Admin', role: 'moderator', state: 'active' }] }];
    if (path === '/kb/101/moderation-log') return [{ type: 'OrderedCollection', totalItems: state.log101.length, log: state.log101 }];
    if (path === '/kb/101/remote-collaborators') return [{ grants: [] }];
    if (path === '/kb/101/remote-sources') return [{ sources: [], curations: [] }];
    if (path === '/kb/101/auto-denials' && method === 'GET') return [{ denials: state.denials101, contributors: state.contributors101 }];
    const denyMatch = /^\/kb\/101\/auto-denials\/(\d+)$/.exec(path);
    if (denyMatch && method === 'PUT') {
      const acc = denyMatch[1];
      state.contributors101 = state.contributors101.map((c) => (c.account === acc ? { ...c, denied: true } : c));
      if (!state.denials101.some((d) => d.account === acc)) state.denials101.push({ account: acc, username: 'alice', display_name: 'Alice', denied_at: 1700002000 });
      state.log101.unshift({ number: String(state.log101.length + 1), action: 'auto_deny', actor: { account: '1000001', display_name: 'E2E Admin' }, target: acc, reason: '', created_at: 1700002000 });
      return [{ ok: true, denied: true }];
    }
    if (denyMatch && method === 'DELETE') {
      const acc = denyMatch[1];
      state.contributors101 = state.contributors101.map((c) => (c.account === acc ? { ...c, denied: false } : c));
      state.denials101 = state.denials101.filter((d) => d.account !== acc);
      state.log101.unshift({ number: String(state.log101.length + 1), action: 'auto_allow', actor: { account: '1000001', display_name: 'E2E Admin' }, target: acc, reason: '', created_at: 1700002100 });
      return [{ ok: true, denied: false }];
    }
    return null;
  });
}

test('search-only seed picker blocks free text in /moderation/kb and /settings/kb', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'autoseed1');
  const state = makeSharedState();
  const { calls, unknown } = await installApi(page, state);

  // Moderator Stage 3 kb_manage settings tab for KB 101
  await page.goto('/syndication?stage=contribute&tab=kb_manage&kb=101', { waitUntil: 'domcontentloaded' });
  await expect(page).toHaveURL(/\/syndication\?stage=contribute&tab=kb_manage&kb=101/);
  await page.locator('#kb-manage-tabs [role="tab"][data-tab="settings"]').click();
  const modInput = page.locator('#mset-seeds-input');
  await expect(modInput).toBeVisible();
  await modInput.fill('FreeTextEntity');
  await modInput.press('Enter');
  await expect(modInput).toHaveAttribute('aria-invalid', 'true');
  await expect(page.locator('#mset-seeds-status')).toHaveAttribute('data-state', 'error');
  await expect(page.locator('#kb-manage-settings-form .console-seed-chip')).toHaveCount(1);

  await modInput.fill('vSphere');
  await expect(page.locator('#mset-seeds-listbox [role="option"]')).toHaveCount(1);
  await page.locator('#mset-seeds-listbox [role="option"]').first().click();
  await expect(page.locator('#kb-manage-settings-form .console-seed-chip')).toHaveCount(2);
  await page.locator('#kb-manage-settings-form button[type="submit"]').click();
  await expect.poll(() => calls.find((c) => c.method === 'PATCH' && c.path === '/kb/101/')?.body).toEqual({
    label: 'Virtualization KB',
    description: 'Hypervisors and virtualization',
    seed_entities: [
      { type: 'Product', name: 'VMware ESXi' },
      { type: 'Product', name: 'vSphere' }
    ],
    join_policy: 'approval'
  });

  // User /settings/kb rule tab
  await page.goto('/settings/kb?tab=rule', { waitUntil: 'domcontentloaded' });
  const userInput = page.locator('#rule-seeds-input');
  await expect(userInput).toBeVisible();
  await userInput.fill('ArbitrarySeedText');
  await userInput.press('Enter');
  await expect(userInput).toHaveAttribute('aria-invalid', 'true');
  await expect(page.locator('#rule-seeds-status')).toHaveAttribute('data-state', 'error');
  await expect(page.locator('#kb-rule-seeds-picker .console-seed-chip')).toHaveCount(0);
  await expectNoRawKeys(page);
  expect(unknown).toEqual([]);
  expect(errors).toEqual([]);
});

test('same-type alias matching renders live match graph, filters candidates, excludes KBs, and runs PUT /api/auto-rule', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'autoseed2');
  const state = makeSharedState();
  const { calls, unknown } = await installApi(page, state);

  await page.goto('/settings/kb?tab=rule', { waitUntil: 'domcontentloaded' });
  await page.locator('#rule-seeds-input').fill('ESXi');
  await expect(page.locator('#rule-seeds-listbox [role="option"]')).toHaveCount(1);
  await expect(page.locator('#rule-seeds-listbox [role="option"]').first()).toContainText('매치 KB 1개');
  await page.locator('#rule-seeds-listbox [role="option"]').first().click();

  await expect.poll(() => calls.filter((c) => c.method === 'POST' && c.path === '/api/auto-rule/dry-run').length).toBeGreaterThanOrEqual(1);
  const graph = page.locator('#kb-rule-match-graph');
  await expect(graph).toContainText('ESXi');
  await expect(graph).toContainText('Virtualization KB');
  await expect(graph.locator('.cmg-edge-alias')).toHaveCount(1);

  // Add second seed to verify node click filtering across two KBs
  await page.locator('#rule-seeds-input').fill('vSAN');
  await expect(page.locator('#rule-seeds-listbox [role="option"]')).toHaveCount(1);
  await page.locator('#rule-seeds-listbox [role="option"]').first().click();
  await expect(graph).toContainText('Storage KB');
  await expect(graph.locator('.cmg-edge-exact')).toHaveCount(1);

  const candDisc = page.locator('#kb-rule-candidates-disclosure');
  await candDisc.locator('summary').click();
  await expect(candDisc.locator('tbody tr')).toHaveCount(5);

  // Click Storage KB node in match graph to filter candidates to Storage KB only
  await graph.locator('.cmg-node-kb', { hasText: 'Storage KB' }).click();
  await expect(candDisc.locator('tbody tr')).toHaveCount(1);
  await expect(candDisc).toContainText('vSAN Cluster Sizing');
  await graph.locator('[data-cmg-clear-filter]').click();
  await expect(candDisc.locator('tbody tr')).toHaveCount(5);

  // Per-KB exclude switch updates excluded_kbs via dry-run
  await page.locator('#rule-kb-include-102').uncheck();
  await expect.poll(() => {
    const dryCalls = calls.filter((c) => c.method === 'POST' && c.path === '/api/auto-rule/dry-run');
    return dryCalls[dryCalls.length - 1]?.body?.excluded_kbs;
  }).toEqual(['102']);

  // Enable and save rule without dry-run modal
  await page.locator('#rule-active').check();
  await page.locator('#kb-rule-save').click();
  await expect(page.locator('dialog.claire-dlg[open]')).toHaveCount(0);
  await expect.poll(() => calls.find((c) => c.method === 'PUT' && c.path === '/api/auto-rule')?.body).toEqual({
    state: 'active',
    include_uploads: false,
    seed_entities: [{ type: 'Product', name: 'ESXi' }, { type: 'Product', name: 'vSAN' }],
    excluded_kbs: ['102']
  });
  await expect(page.locator('#kb-rule-state-badge')).toHaveText('켜짐');
  await expectNoRawKeys(page);
  expect(unknown).toEqual([]);
  expect(errors).toEqual([]);
});

test('collapsible candidate and history disclosures start collapsed and paginate 5 items at a time', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'autoseed3');
  const autos = Array.from({ length: 7 }, (_, i) => ({
    knowledge_base: '101',
    label: 'Virtualization KB',
    number: String(9200 + i),
    document: `auto-doc-${i + 1}`,
    title: `Auto Contributed Note ${i + 1}`,
    origin: 'auto',
    state: 'pending',
    approved: false,
    reason: '',
    contributed_at: 1700000000 + i
  }));
  const state = makeSharedState({
    autos,
    rule: {
      state: 'active',
      include_uploads: false,
      seed_entities: [{ type: 'Product', name: 'ESXi', norm_name: 'esxi', aliases: ['VMware ESXi'] }],
      excluded_kbs: [],
      memberships: false,
      mutual: false,
      themes: [],
      activated_at: 1700000000
    }
  });
  const { calls, unknown } = await installApi(page, state);

  await page.goto('/settings/kb?tab=rule', { waitUntil: 'domcontentloaded' });
  const candDisc = page.locator('#kb-rule-candidates-disclosure');
  const histDisc = page.locator('#kb-rule-history-disclosure');
  await expect(candDisc).not.toHaveAttribute('open', '');
  await expect(histDisc).not.toHaveAttribute('open', '');

  // Expand candidates: 5 shown, click 5-more -> 7 shown
  await candDisc.locator('summary').click();
  await expect(candDisc).toHaveAttribute('open', '');
  await expect(candDisc.locator('tbody tr')).toHaveCount(5);
  await expect(candDisc.locator('[data-paged-more]')).toContainText('더 보기');
  await candDisc.locator('[data-paged-more]').click();
  await expect(candDisc).toHaveAttribute('open', '');
  await expect(candDisc.locator('tbody tr')).toHaveCount(7);
  await expect(candDisc.locator('[data-paged-more]')).toHaveCount(0);

  // Block one candidate ("기여 금지")
  await candDisc.locator('[data-block-candidate="doc-esxi-1"]').click();
  await expect.poll(() => calls.some((c) => c.method === 'PUT' && c.path === '/api/contribution-blocks/doc-esxi-1')).toBe(true);
  await expect(candDisc.locator('tbody tr')).toHaveCount(6);
  await expect(page.locator('#kb-rule-blocks-host')).toContainText('doc-esxi-1');

  // Expand history: 5 shown, click 5-more -> 7 shown
  await histDisc.locator('summary').click();
  await expect(histDisc).toHaveAttribute('open', '');
  await expect(histDisc.locator('tbody tr')).toHaveCount(5);
  await expect(histDisc.locator('[data-paged-more]')).toContainText('더 보기');
  await histDisc.locator('[data-paged-more]').click();
  await expect(histDisc).toHaveAttribute('open', '');
  await expect(histDisc.locator('tbody tr')).toHaveCount(7);
  await expect(histDisc.locator('[data-paged-more]')).toHaveCount(0);
  await expectNoRawKeys(page);
  expect(unknown).toEqual([]);
  expect(errors).toEqual([]);
});

test('moderator private auto-denial blocks future auto-contributions without exposing denial status to user', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'autoseed4');
  const state = makeSharedState();
  const { calls, unknown } = await installApi(page, state);

  // Moderator denies from settings card and verifies queue quick action on origin === 'auto'
  await page.goto('/syndication?stage=contribute&tab=kb_manage&kb=101', { waitUntil: 'domcontentloaded' });
  await expect(page).toHaveURL(/\/syndication\?stage=contribute&tab=kb_manage&kb=101/);
  await expect(page.locator('[data-q-auto-deny="5550002"]')).toBeVisible();

  await page.locator('#kb-manage-tabs [role="tab"][data-tab="settings"]').click();
  const denialsCard = page.locator('#kb-auto-denials-card');
  await expect(denialsCard).toBeVisible();
  await expect(denialsCard).toContainText('비공개');
  await expect(denialsCard).toContainText('향후 자동 기여만 차단');
  await expect(denialsCard).toContainText('Alice');
  await denialsCard.locator('[data-auto-deny="5550002"]').click();
  await expect.poll(() => calls.some((c) => c.method === 'PUT' && c.path === '/kb/101/auto-denials/5550002')).toBe(true);
  await expect(denialsCard).toContainText('자동 기여 거부됨');
  await expect(denialsCard.locator('[data-auto-allow="5550002"]')).toBeVisible();

  // Check moderation log records auto_deny as translated text
  await page.locator('#kb-manage-tabs [role="tab"][data-tab="log"]').click();
  await expect(page.locator('#kb-log-host')).toContainText('자동 기여 거부');

  // User view when denied: KB 101 is silently omitted; no denial message or KB 101 leak appears
  state.deniedByKb101 = true;
  state.rule = {
    state: 'active',
    include_uploads: false,
    seed_entities: [{ type: 'Product', name: 'ESXi', norm_name: 'esxi', aliases: ['VMware ESXi'] }],
    excluded_kbs: [],
    memberships: false,
    mutual: false,
    themes: [],
    activated_at: 1700000000
  };
  await page.goto('/settings/kb?tab=rule', { waitUntil: 'domcontentloaded' });
  const rulePanel = page.locator('#settings-kb-tabs [role="tabpanel"][data-tabpanel="rule"]');
  await expect(page.locator('#kb-rule-match-graph')).not.toContainText('Virtualization KB');
  await expect(rulePanel).not.toContainText('거부');
  await expect(rulePanel).not.toContainText('차단');
  await expectNoRawKeys(page);
  expect(unknown).toEqual([]);
  expect(errors).toEqual([]);
});

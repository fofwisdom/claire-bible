const { test, expect } = require('@playwright/test');
const { authenticateWithCookie } = require('./support/console_pages');

const OWNER_TOKEN = 'e2e-owner-token-0123456789abcdef';

test.use({ serviceWorkers: 'block' });

async function openOwnerHome(page, path = '/') {
  await page.setViewportSize({ width: 1440, height: 900 });
  await authenticateWithCookie(page, OWNER_TOKEN, path);
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
}

function buildMultiUnitFixture() {
  const nodes = [];
  const edges = [];
  const types = ['Concept', 'Tool', 'Org'];
  const anchors = [];
  for (let u = 0; u < 3; u++) {
    const members = [];
    for (let k = 0; k < 10; k++) {
      const id = `wr_u${u}_n${k}`;
      members.push(id);
      nodes.push({
        id,
        label: `Cluster${u + 1} Node${k}`,
        group: types[(u + k) % types.length],
        sources: [`wr_doc_${u}_a`, `wr_doc_${u}_b`],
      });
    }
    anchors.push(members[0]);
    for (let k = 1; k < members.length; k++) {
      edges.push({
        id: `wr_e_${u}_${k}`,
        from: members[0],
        to: members[k],
        label: 'contains',
        sources: [`wr_doc_${u}_a`, `wr_doc_${u}_b`],
      });
      if (k >= 2) {
        edges.push({
          id: `wr_r_${u}_${k}`,
          from: members[k - 1],
          to: members[k],
          label: 'relates_to',
          sources: [`wr_doc_${u}_a`],
        });
      }
    }
  }
  edges.push({
    id: 'wr_br_0_1',
    from: anchors[0],
    to: anchors[1],
    label: 'integrates_with',
    sources: ['wr_doc_0_a', 'wr_doc_1_a'],
  });
  edges.push({
    id: 'wr_br_1_2',
    from: anchors[1],
    to: anchors[2],
    label: 'uses',
    sources: ['wr_doc_1_a', 'wr_doc_2_a'],
  });
  return { nodes, edges, anchors };
}

test('Document mode keeps 360px #detailpane while Entity mode separates #entity-workspace and 440-680px #entity-dock', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));

  await openOwnerHome(page, '/');

  // Legacy #listswitch and floating #trailbar are retired.
  await expect(page.locator('#listswitch')).toHaveCount(0);
  await expect(page.locator('#trailbar')).toHaveCount(0);

  // Document mode: #detailpane is 360px wide, #entity-dock is inert/hidden.
  await page.locator('#centertab-reader').click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'reader');
  await expect(page.locator('#docs')).toHaveAttribute('data-list', 'docs');
  const firstDoc = page.locator('#doclist .docitem').first();
  await expect(firstDoc).toBeVisible();
  await firstDoc.click();
  await expect(page.locator('#detailpane')).toBeVisible();
  await expect.poll(async () => page.locator('#detailpane').evaluate(el => Math.round(el.getBoundingClientRect().width))).toBe(360);
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'true');

  // Entity mode: #entity-workspace is visible, #entbody accordion is retired, #entity-dock is 440-680px wide.
  await page.locator('#centertab-graph').click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'graph');
  await expect(page.locator('#docs')).toHaveAttribute('data-list', 'entities');
  await expect(page.locator('#entity-workspace')).toBeVisible();
  await expect(page.locator('#entbody')).toHaveCount(0);

  // Ensure dock is open and verify width bounds [440, 680].
  if ((await page.locator('#entity-dock').getAttribute('aria-hidden')) === 'true') {
    await page.locator('#toggle-entity-dock-btn').click();
  }
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'false');
  const dockWidthDefault = await page.locator('#entity-dock').evaluate(el => Math.round(el.getBoundingClientRect().width));
  expect(dockWidthDefault).toBeGreaterThanOrEqual(440);
  expect(dockWidthDefault).toBeLessThanOrEqual(680);

  // Width toggle switches to wide preset (still <= 680px).
  await page.locator('#dock-width-toggle').click();
  await expect(page.locator('#dock-width-toggle')).toHaveAttribute('aria-pressed', 'true');
  const dockWidthWide = await page.locator('#entity-dock').evaluate(el => Math.round(el.getBoundingClientRect().width));
  expect(dockWidthWide).toBeGreaterThanOrEqual(dockWidthDefault);
  expect(dockWidthWide).toBeLessThanOrEqual(680);

  // Close button hides #entity-dock.
  await page.locator('#entity-dock-close').click();
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'true');

  // Document mode has #detailpane closed when returning, keeping strict separation.
  await page.locator('#centertab-reader').click();
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'true');

  expect(pageErrors).toEqual([]);
});

test('KB switch preserves active view suffix (/read, /graph, ?dock=)', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));

  await openOwnerHome(page, '/');
  const kbSelect = page.locator('#theme-select, select[data-appbar-kb-nav]').first();
  const options = await kbSelect.evaluate(sel => Array.from(sel.options).map(o => ({ value: o.value, text: o.textContent.trim() })));
  expect(options.length).toBeGreaterThanOrEqual(1);

  // Verify /read and /graph (?dock=) route preservation via kbViewPath and /entities alias.
  const preservedRead = await page.evaluate(() => {
    setCenterView('reader');
    return typeof kbViewPath === 'function' ? kbViewPath(window.__CLAIRE_CONFIG.themes[0]?.id || '', 'reader') : '';
  });
  expect(preservedRead).toMatch(/\/read$/);

  const preservedGraphOpen = await page.evaluate(() => {
    return typeof kbViewPath === 'function' ? kbViewPath(window.__CLAIRE_CONFIG.themes[0]?.id || '', 'graph', { dockOpen: true, dockView: 'witness' }) : '';
  });
  expect(preservedGraphOpen).toMatch(/\/graph\?dock=open&dockView=witness$/);

  // Client route alias /entities parses to graph view with dock preserved.
  const aliasRoute = await page.evaluate(() => parseWorkspaceRoute((typeof API_BASE !== 'undefined' ? API_BASE : '/') + 'entities', '?dock=open'));
  expect(aliasRoute.view).toBe('graph');
  expect(aliasRoute.dock).toBe('open');

  // If multiple KBs exist in the selector, switch KB from /graph?dock=open and verify suffix persists.
  if (options.length >= 2) {
    await page.goto('/graph?dock=open', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('#entity-workspace')).toBeVisible();
    const curVal = await kbSelect.inputValue();
    const otherVal = options.find(o => o.value !== curVal)?.value;
    if (otherVal) {
      await kbSelect.selectOption(otherVal);
      await expect(page).toHaveURL(/\/graph(\?|$)/);
      await expect(page.locator('#entity-workspace')).toBeVisible();
    }
  }

  expect(pageErrors).toEqual([]);
});

test('Fused Option C graph switches between star-constellation atlas, meta-graph unit_supernode, organic contours, and concentric focus', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));
  const fixture = buildMultiUnitFixture();

  await page.route(/\/api\/v1\/kbs\/[^/]+\/graph\/intelligence(?:\?.*)?$/, async route => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'unavailable' }) });
  });
  await page.route(/\/api\/v1\/kbs\/[^/]+\/graph(?:\?.*)?$/, async route => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ nodes: fixture.nodes, edges: fixture.edges, stats: { max_degree: 11 } }) });
  });

  await openOwnerHome(page, '/graph?dock=open');
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'false');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

  // 1. Default atlas mode keeps organic contours off (matching 00d13be9 star-constellation aesthetic).
  const initialState = await page.evaluate(() => ({
    mapViewMode: window.claireDebug.mapViewMode,
    lens: window.claireDebug.lens,
    hullCount: (window.claireDebug.sceneSpec?.contours || []).filter(c => c.kind === 'unit_hull').length,
  }));
  expect(initialState.mapViewMode).toBe('atlas');
  expect(initialState.lens).toBe('map');
  expect(initialState.hullCount).toBe(0);

  // 2. Toggle organic contours on -> emits organic unit_hull contours.
  await page.locator('#dock-contours-switch').click();
  await expect.poll(() => page.evaluate(() => (window.claireDebug.sceneSpec?.contours || []).filter(c => c.kind === 'unit_hull').length)).toBeGreaterThanOrEqual(2);

  // 3. Switch to meta-graph (단위 요약) -> emits unit_supernode contours with MST previews.
  await page.locator('#dock-mapmodebar [data-dock-mapmode="meta"]').click();
  await expect.poll(() => page.evaluate(() => window.claireDebug.mapViewMode)).toBe('meta');
  await expect.poll(() => page.evaluate(() => (window.claireDebug.sceneSpec?.contours || []).filter(c => c.kind === 'unit_supernode').length)).toBeGreaterThanOrEqual(2);

  // 4. Switch back to atlas, select an anchor entity, and open concentric focus (중심 연결).
  await page.locator('#dock-mapmodebar [data-dock-mapmode="atlas"]').click();
  await expect.poll(() => page.evaluate(() => window.claireDebug.mapViewMode)).toBe('atlas');
  await page.evaluate(id => window.selectEntity(id), fixture.anchors[0]);
  await expect(page.locator('#dock-focus-btn')).toBeVisible();
  await page.locator('#dock-focus-btn').click();
  await expect.poll(() => page.evaluate(() => window.claireDebug.lens)).toBe('focus');

  expect(pageErrors).toEqual([]);
});

test('Contradiction audit splits conflicts vs schema mismatches and opens minimal witness graph dock', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));

  const mockContradictions = {
    kb_number: '1',
    category: null,
    conflicts_count: 1,
    schema_mismatches_count: 1,
    schema_mismatch_rows_count: 4,
    total: 2,
    limit: 200,
    offset: 0,
    groups: [
      {
        group_id: 'contra_synth_cycle_1',
        kb_id: 1,
        category: 'conflict',
        kind: 'acyclic_cycle',
        severity: 'high',
        title: 'part_of 순환 충돌 (Alpha → Beta → Gamma → Alpha)',
        reason: '비순환 관계 part_of에서 최소 3간선 순환이 감지되었습니다.',
        resolution_hint: '원본 문서를 확인해 방향이 잘못된 간선 하나를 철회하거나 시점을 분리하세요.',
        proposition_count: 3,
        updated_at: 1734630000,
        witness: {
          nodes: [
            { id: 'c_alpha', name: 'Alpha', type: 'Concept' },
            { id: 'c_beta', name: 'Beta', type: 'Concept' },
            { id: 'c_gamma', name: 'Gamma', type: 'Concept' },
          ],
          edges: ['p_1', 'p_2', 'p_3'],
          pattern: null,
        },
        witness_nodes: ['c_alpha', 'c_beta', 'c_gamma', 'c_alpha'],
        witness_edges: ['p_1', 'p_2', 'p_3'],
        assertions: [
          {
            prop_id: 'p_1', from_id: 'c_alpha', from_label: 'Alpha', from_type: 'Concept',
            predicate: 'part_of', to_id: 'c_beta', to_label: 'Beta', to_type: 'Concept',
            origin: 'asserted', rule_id: null, valid_from: null, valid_to: null,
            role: 'cycle_edge', step_order: 0, doc_ids: ['d_1'], doc_id: 'd_1',
            doc_title: 'Synthetic Doc 1', quote: 'Alpha is part of Beta.',
          },
        ],
      },
      {
        group_id: 'contra_synth_mismatch_1',
        kb_id: 1,
        category: 'schema_mismatch',
        kind: 'disjoint_domain_range',
        severity: 'warning',
        title: 'part_of (Person → Org)',
        reason: 'Person 엔티티는 part_of의 주어로 허용되지 않습니다.',
        resolution_hint: '조직 소속 관계는 member_of 사용을 권장합니다.',
        proposition_count: 4,
        updated_at: 1734630000,
        witness: {
          nodes: [],
          edges: ['p_m1'],
          pattern: { predicate: 'part_of', source_type: 'Person', target_type: 'Org', reason_code: 'domain_violation', suggested_relation: 'member_of' },
        },
        witness_nodes: ['c_person', 'c_org'],
        witness_edges: ['p_m1'],
        assertions: [],
      },
    ],
  };

  await page.route(/\/api\/v1\/kbs\/[^/]+\/contradictions(?:\?.*)?$/, async route => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(mockContradictions) });
  });

  await openOwnerHome(page, '/graph?dock=open');
  await page.locator('#entws-tab-audit').click();
  await expect(page.locator('#entws-body')).toContainText('part_of 순환 충돌');
  await expect(page.locator('#entws-body .entws-witness-chain')).toBeVisible();

  // Check schema-mismatch sub-tab separates pattern-grouped type-rule warnings with resolution_hint.
  await page.locator('#entws-body button', { hasText: /타입 규칙 불일치/ }).first().click();
  await expect(page.locator('#entws-body')).toContainText('part_of (Person → Org)');
  await expect(page.locator('#entws-body')).toContainText('member_of');

  // Switch back to conflicts sub-tab and open minimal witness subgraph in the right-hand dock.
  await page.locator('#entws-body button', { hasText: /논리 모순/ }).first().click();
  await expect(page.locator('#entws-body')).toContainText('part_of 순환 충돌');
  await page.locator('#entws-body .entws-flat-row button', { hasText: /그래프|모순 근거/ }).first().click();
  await expect(page.locator('#dock-pane-witness')).toBeVisible();
  await expect(page.locator('#dock-pane-witness')).toContainText('Alpha is part of Beta.');
  await expect.poll(() => page.evaluate(() => window.claireDebug.lens)).toBe('contradiction');

  expect(pageErrors).toEqual([]);
});

test('Consolidated observations display mention count pill and expand variants inline', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));

  await page.route(/\/node\?/, async route => {
    const url = new URL(route.request().url());
    const id = url.searchParams.get('id') || 'ent-hub';
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        id,
        name: 'Synthetic Hub',
        type: 'Concept',
        aliases: ['HubAlias'],
        observations: ['Primary observation text.'],
        consolidated_observations: [
          {
            canonical_text: 'Primary observation text consolidated across mentions.',
            mention_count: 3,
            doc_count: 2,
            doc_ids: ['d_1', 'd_2'],
            proposition_ids: ['o_1', 'o_2', 'o_3'],
            variants: [
              { text: 'Primary observation text consolidated across mentions.', proposition_id: 'o_1', doc_ids: ['d_1'] },
              { text: 'Primary observation text across multiple mentions.', proposition_id: 'o_2', doc_ids: ['d_2'] },
              { text: 'Primary observation consolidated across mentions.', proposition_id: 'o_3', doc_ids: ['d_2'] },
            ],
          },
        ],
        consolidated_relations: [],
        neighbors: [],
        documents: [],
        contradictions: [],
      }),
    });
  });

  await openOwnerHome(page, '/graph?dock=open');
  await page.evaluate(() => {
    const first = document.querySelector('#entlist .entitem');
    if (first) first.querySelector('.entrow').click();
  });

  await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Synthetic Hub');
  await expect(page.locator('#entws-body')).toContainText('Primary observation text consolidated across mentions.');
  await expect(page.locator('#entws-body .entws-pill', { hasText: /3.*2/ }).first()).toBeVisible();

  // Inline disclosure expands variants cleanly.
  const expandBtn = page.locator('#entws-body .entws-disclosure-btn').first();
  await expect(expandBtn).toHaveAttribute('aria-expanded', 'false');
  await expandBtn.click();
  await expect(expandBtn).toHaveAttribute('aria-expanded', 'true');
  await expect(page.locator('#entws-body .entws-variant-item')).toHaveCount(3);

  expect(pageErrors).toEqual([]);
});

test('API-key-disabled state disables AI actions with aria-disabled and data-api-disabled', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));

  await page.route(/\/stats(?:\?.*)?$/, async route => {
    const res = await route.fetch();
    const data = await res.json();
    data.has_api_provider = false;
    data.extraction_modes = ['client'];
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(data) });
  });

  await openOwnerHome(page, '/graph?dock=open');
  await page.evaluate(() => {
    const first = document.querySelector('#entlist .entitem .entrow');
    if (first) first.click();
  });
  await expect(page.locator('#entws-rq-btn')).toBeDisabled();
  await expect(page.locator('#entws-rq')).toBeDisabled();

  // Switch dock to queue (선택 목록) with an item and check AI report button is disabled.
  await page.evaluate(() => {
    const firstId = window.claireDebug?.model?.nodes?.[0]?.id;
    if (firstId && window.ClaireWorkspaceGraph?.toggleTrail) window.ClaireWorkspaceGraph.toggleTrail(firstId);
  });
  await page.locator('#dock-tab-queue').click();
  await expect(page.locator('#dock-pane-queue')).toBeVisible();
  const reportBtn = page.locator('#dock-pane-queue button[data-api-disabled="1"]');
  if ((await reportBtn.count()) > 0) {
    await expect(reportBtn.first()).toBeDisabled();
    await expect(reportBtn.first()).toHaveAttribute('aria-disabled', 'true');
  }

  expect(pageErrors).toEqual([]);
});

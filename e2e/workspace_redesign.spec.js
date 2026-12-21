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
  await page.locator('#centertab-documents').click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
  await expect(page.locator('#docs')).toHaveAttribute('data-list', 'docs');
  const firstDoc = page.locator('#doclist .docitem').first();
  await expect(firstDoc).toBeVisible();
  await firstDoc.click();
  await expect(page.locator('#detailpane')).toBeVisible();
  await expect.poll(async () => page.locator('#detailpane').evaluate(el => Math.round(el.getBoundingClientRect().width))).toBe(360);
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'true');

  // Entity mode: #entity-workspace is visible, #entbody accordion is retired, #entity-dock is 440-680px wide.
  await page.locator('#centertab-entities').click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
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

  // Width toggle maximizes the dock (Maximize Pane) and a second click restores the normal width.
  await page.locator('#dock-maximize-toggle').click();
  await expect(page.locator('#dock-maximize-toggle')).toHaveAttribute('aria-pressed', 'true');
  await expect.poll(async () => page.locator('#entity-dock').evaluate(el => Math.round(el.getBoundingClientRect().width))).toBeGreaterThanOrEqual(1380);
  await page.locator('#dock-maximize-toggle').click();
  await expect(page.locator('#dock-maximize-toggle')).toHaveAttribute('aria-pressed', 'false');
  await expect.poll(async () => page.locator('#entity-dock').evaluate(el => Math.round(el.getBoundingClientRect().width))).toBeLessThanOrEqual(680);

  // Close button hides #entity-dock.
  await page.locator('#entity-dock-close').click();
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'true');

  // Document mode has #detailpane closed when returning, keeping strict separation.
  await page.locator('#centertab-documents').click();
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'true');

  expect(pageErrors).toEqual([]);
});

test('KB switch preserves active view suffix (/documents, /entities, ?dock=)', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));

  await openOwnerHome(page, '/');
  const kbSelect = page.locator('#kb-select, select[data-appbar-kb-nav]').first();
  const options = await kbSelect.evaluate(sel => Array.from(sel.options).map(o => ({ value: o.value, text: o.textContent.trim() })));
  expect(options.length).toBeGreaterThanOrEqual(1);

  // Verify /documents and /entities (?dock=) route preservation via kbViewPath.
  const preservedRead = await page.evaluate(() => {
    setCenterView('documents');
    return typeof kbViewPath === 'function' ? kbViewPath(window.__CLAIRE_CONFIG.kbs[0]?.id || '', 'documents') : '';
  });
  expect(preservedRead).toMatch(/\/documents$/);

  const preservedGraphOpen = await page.evaluate(() => {
    return typeof kbViewPath === 'function' ? kbViewPath(window.__CLAIRE_CONFIG.kbs[0]?.id || '', 'entities', { dockOpen: true, dockView: 'witness' }) : '';
  });
  expect(preservedGraphOpen).toMatch(/\/entities\?dock=open&dockView=witness$/);

  // Client route /entities parses to entities view with dock preserved.
  const aliasRoute = await page.evaluate(() => parseWorkspaceRoute((typeof API_BASE !== 'undefined' ? API_BASE : '/') + 'entities', '?dock=open'));
  expect(aliasRoute.view).toBe('entities');
  expect(aliasRoute.dock).toBe('open');

  // If multiple KBs exist in the selector, switch KB from /entities?dock=open and verify suffix persists.
  if (options.length >= 2) {
    await page.goto('/entities?dock=open', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('#entity-workspace')).toBeVisible();
    const curVal = await kbSelect.inputValue();
    const otherVal = options.find(o => o.value !== curVal)?.value;
    if (otherVal) {
      await kbSelect.selectOption(otherVal);
      await expect(page).toHaveURL(/\/entities(\?|$)/);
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

  await openOwnerHome(page, '/entities?dock=open');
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

  await openOwnerHome(page, '/entities?dock=open');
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

  await openOwnerHome(page, '/entities?dock=open');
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

  await openOwnerHome(page, '/entities?dock=open');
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
  await expect(page.locator('#dock-pane-selection')).toBeVisible();
  const reportBtn = page.locator('#dock-pane-selection button[data-api-disabled="1"]');
  if ((await reportBtn.count()) > 0) {
    await expect(reportBtn.first()).toBeDisabled();
    await expect(reportBtn.first()).toHaveAttribute('aria-disabled', 'true');
  }

  expect(pageErrors).toEqual([]);
});

async function mockMultiUnitGraph(page, fixture) {
  await page.route(/\/api\/v1\/kbs\/[^/]+\/graph\/intelligence(?:\?.*)?$/, async route => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'unavailable' }) });
  });
  await page.route(/\/api\/v1\/kbs\/[^/]+\/graph(?:\?.*)?$/, async route => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ nodes: fixture.nodes, edges: fixture.edges, stats: { max_degree: 11 } }) });
  });
}

test('Home hides #docs, #detailpane, and #entity-dock, spans full width, shows Ontology Health strip and Knowledge Map tabs, and 전체 문서 보기 opens 문서', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));
  const fixture = buildMultiUnitFixture();
  await mockMultiUnitGraph(page, fixture);
  await page.route(/\/api\/v1\/kbs\/[^/]+\/contradictions(?:\?.*)?$/, async route => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ kb_number: '1', category: null, conflicts_count: 2, schema_mismatches_count: 1, schema_mismatch_rows_count: 3, total: 3, limit: 200, offset: 0, groups: [] }),
    });
  });

  await openOwnerHome(page, '/');
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');

  // The three side panes are gone on 홈, and #homewrap uses the full desktop width.
  await expect(page.locator('#docs')).not.toBeVisible();
  await expect(page.locator('#detailpane')).not.toBeVisible();
  await expect(page.locator('#entity-dock')).not.toBeVisible();
  await expect(page.locator('#homewrap')).toBeVisible();
  const homeWidth = await page.locator('#homewrap').evaluate(el => Math.round(el.getBoundingClientRect().width));
  expect(homeWidth).toBeGreaterThanOrEqual(1200);

  // Ontology Health strip: three clickable cells that hydrate from graph intelligence and contradictions.
  const strip = page.locator('#home-health-strip');
  await expect(strip).toBeVisible();
  await expect(strip.locator('[data-home-health]')).toHaveCount(3);
  await expect(page.locator('#home-health-clusters-val')).toHaveText('3');
  await expect(page.locator('#home-health-conflicts-val')).toHaveText('2');
  await expect(page.locator('#home-health-mismatches-val')).toContainText('1');

  // Knowledge Map tabs keep the three list columns reachable.
  const tabs = page.locator('#home-map-tabs [data-home-map-tab]');
  await expect(tabs).toHaveCount(3);
  await expect(page.locator('#home-map-col-hubs')).toBeVisible();
  await tabs.nth(0).click();
  await expect(tabs.nth(0)).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('#home-map-lists')).toHaveAttribute('data-map-view', 'hubs');
  await expect(page.locator('#home-map-col-hubs')).toBeVisible();
  await expect(page.locator('#home-map-col-bridges')).not.toBeVisible();
  await tabs.nth(1).click();
  await expect(page.locator('#home-map-lists')).toHaveAttribute('data-map-view', 'bridges');
  await expect(page.locator('#home-map-col-bridges')).toBeVisible();
  await expect(page.locator('#home-map-col-hubs')).not.toBeVisible();

  // 전체 문서 보기 navigates to 문서, where #docs becomes visible.
  await page.locator('#home-recent-all-btn').click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
  await expect(page.locator('#docs')).toBeVisible();

  expect(pageErrors).toEqual([]);
});

test('Ontology Health strip conflict cell jumps to 엔티티 audit conflicts', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));
  const fixture = buildMultiUnitFixture();
  await mockMultiUnitGraph(page, fixture);
  await page.route(/\/api\/v1\/kbs\/[^/]+\/contradictions(?:\?.*)?$/, async route => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ kb_number: '1', category: null, conflicts_count: 1, schema_mismatches_count: 0, schema_mismatch_rows_count: 0, total: 1, limit: 200, offset: 0, groups: [] }),
    });
  });

  await openOwnerHome(page, '/');
  await expect(page.locator('#home-health-conflicts-val')).toHaveText('1');
  await page.locator('#home-health-conflicts-btn').click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
  await expect(page.locator('#entws-tab-audit')).toHaveAttribute('aria-selected', 'true');
  expect(pageErrors).toEqual([]);
});

test('Entity dock maximizes to the full #wrap width, restores by button or Escape, and resets on close', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));
  const fixture = buildMultiUnitFixture();
  await mockMultiUnitGraph(page, fixture);

  await openOwnerHome(page, '/entities?dock=open');
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'false');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

  const dockWidth = () => page.locator('#entity-dock').evaluate(el => Math.round(el.getBoundingClientRect().width));
  const wideBtn = page.locator('#dock-maximize-toggle');

  // Normal 3-column layout: 440-680px dock with #docs and #entity-workspace visible.
  const normalWidth = await dockWidth();
  expect(normalWidth).toBeGreaterThanOrEqual(440);
  expect(normalWidth).toBeLessThanOrEqual(680);
  await expect(page.locator('#docs')).toBeVisible();
  await expect(page.locator('#entity-workspace')).toBeVisible();
  await expect(wideBtn).toHaveAttribute('aria-pressed', 'false');

  // The maximize button is icon-only: an SVG icon and no visible text, with a clear accessible name that changes on toggle.
  const isIconOnly = () => wideBtn.evaluate(el => ({ text: (el.textContent || '').trim(), hasSvg: Boolean(el.querySelector('svg')), label: el.getAttribute('aria-label') || '', title: el.getAttribute('title') || '' }));
  const normalBtn = await isIconOnly();
  expect(normalBtn.text).toBe('');
  expect(normalBtn.hasSvg).toBe(true);
  expect(normalBtn.label).not.toBe('');
  expect(normalBtn.title).not.toBe('');
  await expect(wideBtn.locator('svg')).toBeVisible();

  // Maximize: dock fills #wrap, #docs and #entity-workspace are hidden.
  await wideBtn.click();
  await expect(wideBtn).toHaveAttribute('aria-pressed', 'true');
  const maxBtn = await isIconOnly();
  expect(maxBtn.text).toBe('');
  expect(maxBtn.hasSvg).toBe(true);
  expect(maxBtn.label).not.toBe(normalBtn.label);
  expect(maxBtn.title).not.toBe(normalBtn.title);
  await expect(wideBtn.locator('svg')).toBeVisible();
  await expect.poll(dockWidth).toBeGreaterThanOrEqual(1380);
  await expect(page.locator('#docs')).not.toBeVisible();
  await expect(page.locator('#entity-workspace')).not.toBeVisible();
  await expect(page.locator('#entity-dock')).toBeVisible();
  // The maximized dock covers the whole #wrap area: same top edge and same height, no empty row above it.
  await expect.poll(async () => page.evaluate(() => {
    const wrap = document.getElementById('wrap').getBoundingClientRect();
    const dock = document.getElementById('entity-dock').getBoundingClientRect();
    return { topGap: Math.round(dock.top - wrap.top), heightGap: Math.round(wrap.height - dock.height) };
  })).toEqual({ topGap: 0, heightGap: 0 });

  // Second click restores the normal layout.
  await wideBtn.click();
  await expect(wideBtn).toHaveAttribute('aria-pressed', 'false');
  await expect.poll(dockWidth).toBeLessThanOrEqual(680);
  expect(await dockWidth()).toBeGreaterThanOrEqual(440);
  await expect(page.locator('#docs')).toBeVisible();
  await expect(page.locator('#entity-workspace')).toBeVisible();

  // Escape restores the normal layout too.
  await wideBtn.click();
  await expect.poll(dockWidth).toBeGreaterThanOrEqual(1380);
  await page.keyboard.press('Escape');
  await expect(wideBtn).toHaveAttribute('aria-pressed', 'false');
  await expect.poll(dockWidth).toBeLessThanOrEqual(680);
  await expect(page.locator('#docs')).toBeVisible();
  await expect(page.locator('#entity-workspace')).toBeVisible();

  // Closing a maximized dock resets maximize: no empty screen, and reopening gives the normal width.
  await wideBtn.click();
  await expect.poll(dockWidth).toBeGreaterThanOrEqual(1380);
  await page.locator('#entity-dock-close').click();
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'true');
  await expect(page.locator('#docs')).toBeVisible();
  await expect(page.locator('#entity-workspace')).toBeVisible();
  await page.locator('#toggle-entity-dock-btn').click();
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'false');
  await expect(wideBtn).toHaveAttribute('aria-pressed', 'false');
  await expect.poll(dockWidth).toBeGreaterThanOrEqual(440);
  expect(await dockWidth()).toBeLessThanOrEqual(680);

  expect(pageErrors).toEqual([]);
});

function buildClusteredWithRemainderFixture({ unitCount = 4, nodesPerUnit = 16, includeRemainder = true } = {}) {
  const nodes = [];
  const edges = [];
  const types = ['Concept', 'Tool', 'Org', 'Method'];
  const anchors = [];
  const unitMembers = [];
  for (let u = 0; u < unitCount; u++) {
    const members = [];
    for (let k = 0; k < nodesPerUnit; k++) {
      const id = `sc_u${u}_n${k}`;
      members.push(id);
      nodes.push({
        id,
        label: k === 0 ? `Constellation ${u + 1}` : `Star ${u + 1}-${k}`,
        group: types[(u + k) % types.length],
        sources: [`sc_doc_${u}_a`, `sc_doc_${u}_b`],
      });
    }
    anchors.push(members[0]);
    unitMembers.push(members);
    for (let k = 1; k < members.length; k++) {
      edges.push({
        id: `sc_e_${u}_${k}`,
        from: members[0],
        to: members[k],
        label: 'contains',
        sources: [`sc_doc_${u}_a`, `sc_doc_${u}_b`],
      });
      if (k >= 2 && k % 2 === 0) {
        edges.push({
          id: `sc_r_${u}_${k}`,
          from: members[k - 1],
          to: members[k],
          label: 'relates_to',
          sources: [`sc_doc_${u}_a`],
        });
      }
    }
  }
  for (let u = 0; u < unitCount - 1; u++) {
    edges.push({
      id: `sc_br_${u}_${u + 1}`,
      from: anchors[u],
      to: anchors[u + 1],
      label: 'integrates_with',
      sources: [`sc_doc_${u}_a`, `sc_doc_${u + 1}_a`],
    });
  }
  const remainderIds = [];
  if (includeRemainder) {
    nodes.push({ id: 'sc_iso_0', label: 'Isolated A', group: 'Concept', sources: ['sc_doc_iso'] });
    nodes.push({ id: 'sc_iso_1', label: 'Isolated B', group: 'Tool', sources: ['sc_doc_iso'] });
    nodes.push({ id: 'sc_pair_0', label: 'Pair A', group: 'Concept', sources: ['sc_doc_pair'] });
    nodes.push({ id: 'sc_pair_1', label: 'Pair B', group: 'Org', sources: ['sc_doc_pair'] });
    edges.push({ id: 'sc_pair_e', from: 'sc_pair_0', to: 'sc_pair_1', label: 'links', sources: ['sc_doc_pair'] });
    remainderIds.push('sc_iso_0', 'sc_iso_1', 'sc_pair_0', 'sc_pair_1');
  }
  return { nodes, edges, anchors, unitMembers, remainderIds };
}

function buildHydratedIntelligenceMock(fixture) {
  const units = fixture.unitMembers.map((members, idx) => ({
    id: idx,
    anchor_entity_id: members[0],
    size: members.length,
    cx: (idx - 1.5) * 24000,
    cy: (idx % 2 === 0 ? -1 : 1) * 18000,
    rx: 2000,
    ry: 2000,
    modularity_share: 1 / fixture.unitMembers.length,
  }));
  const entity_metrics = {};
  fixture.unitMembers.forEach((members, uIdx) => {
    members.forEach((id, mIdx) => {
      entity_metrics[id] = {
        unit_id: uIdx,
        orbit: 'unit',
        importance: mIdx === 0 ? 1.0 : 0.35,
        pagerank_rank: mIdx === 0 ? 0.95 : 0.25,
        betweenness_rank: mIdx === 0 ? 0.85 : 0.1,
        participation: mIdx === 0 ? 0.48 : 0.0,
        // Deliberately scattered server coordinates to confirm atlas ignores them and builds true star constellations.
        x: ((uIdx * 17 + mIdx * 31) % 97 - 48) * 1100,
        y: ((uIdx * 29 + mIdx * 13) % 89 - 44) * 950,
      };
    });
  });
  fixture.remainderIds.forEach((id, idx) => {
    entity_metrics[id] = {
      unit_id: -1,
      orbit: id.startsWith('sc_pair_') ? 'pair' : 'isolated',
      importance: 0.1,
      pagerank_rank: 0.05,
      betweenness_rank: 0.0,
      participation: 0.0,
      x: (idx - 1.5) * 32000,
      y: 28000,
    };
  });
  return {
    status: 'ready',
    algo_version: 'gt-v2',
    brandes_mode: 'exact',
    content_token: 'mock-hydrated-token',
    units,
    entity_metrics,
    stats: { modularity: 0.72 },
  };
}

test('Star-constellation atlas clusters hydrated-server graphs and fits 100% of visible nodes inside the viewport', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));
  const fixture = buildClusteredWithRemainderFixture({ unitCount: 4, nodesPerUnit: 16, includeRemainder: true });
  const intelMock = buildHydratedIntelligenceMock(fixture);

  await page.route(/\/api\/v1\/kbs\/[^/]+\/graph\/intelligence(?:\?.*)?$/, async route => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(intelMock) });
  });
  await page.route(/\/api\/v1\/kbs\/[^/]+\/graph(?:\?.*)?$/, async route => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ nodes: fixture.nodes, edges: fixture.edges, stats: { max_degree: 18 } }) });
  });

  await openOwnerHome(page, '/entities?dock=open');
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'false');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);
  await page.waitForTimeout(300);

  const report = await page.evaluate(() => {
    const wg = window.ClaireWorkspaceGraph;
    const intel = wg.getIntelligence();
    const layout = wg.getLayout();
    const eng = wg.getEngine();
    const rect = document.getElementById('net').getBoundingClientRect();
    const pts = window.claireDebug.visibleNodePoints();
    const clipped = pts.filter(p => p.x < 0 || p.y < 0 || p.x > rect.width || p.y > rect.height);
    const starObj = layout && (layout._star || layout.star);
    const hasStar = Boolean(starObj && starObj.h && starObj.h.depth && starObj.h.depth.length > 0);
    let rootCount = 0;
    if (hasStar) {
      for (let i = 0; i < starObj.h.depth.length; i++) {
        if (starObj.h.depth[i] === 0) rootCount++;
      }
    }
    // Confirm star constellation clustering: children sit compactly around their roots rather than at +-50,000 scattered coords.
    const pos = eng.getPositions();
    let maxAbs = 0;
    for (const id of Object.keys(pos)) {
      maxAbs = Math.max(maxAbs, Math.abs(pos[id].x), Math.abs(pos[id].y));
    }
    return {
      hydratedFromServer: Boolean(intel && intel.hydratedFromServer),
      mapViewMode: window.claireDebug.mapViewMode,
      hasStar,
      rootCount,
      visibleCount: pts.length,
      clippedCount: clipped.length,
      maxAbsWorldCoord: maxAbs,
    };
  });

  expect(report.hydratedFromServer).toBe(true);
  expect(report.mapViewMode).toBe('atlas');
  expect(report.hasStar).toBe(true);
  expect(report.rootCount).toBeGreaterThanOrEqual(3);
  expect(report.visibleCount).toBe(fixture.nodes.length);
  expect(report.clippedCount).toBe(0);
  expect(report.maxAbsWorldCoord).toBeLessThan(10000);

  // Switch to meta and back to 별자리 전체 -> still fits 100% of visible nodes inside viewport.
  await page.locator('#dock-mapmodebar [data-dock-mapmode="meta"]').click();
  await expect.poll(() => page.evaluate(() => window.claireDebug.mapViewMode)).toBe('meta');
  await page.locator('#dock-mapmodebar [data-dock-mapmode="atlas"]').click();
  await expect.poll(() => page.evaluate(() => window.claireDebug.mapViewMode)).toBe('atlas');
  await page.waitForTimeout(500);

  const afterReturnClipped = await page.evaluate(() => {
    const rect = document.getElementById('net').getBoundingClientRect();
    const pts = window.claireDebug.visibleNodePoints();
    return {
      total: pts.length,
      clipped: pts.filter(p => p.x < 0 || p.y < 0 || p.x > rect.width || p.y > rect.height).length,
    };
  });
  expect(afterReturnClipped.total).toBe(fixture.nodes.length);
  expect(afterReturnClipped.clipped).toBe(0);

  expect(pageErrors).toEqual([]);
});

test('Meta-graph expands units cumulatively without zooming and reveals all entities when every unit is expanded', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));
  const fixture = buildClusteredWithRemainderFixture({ unitCount: 3, nodesPerUnit: 12, includeRemainder: true });
  await mockMultiUnitGraph(page, fixture);

  await openOwnerHome(page, '/entities?dock=open');
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'false');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

  await page.locator('#dock-mapmodebar [data-dock-mapmode="meta"]').click();
  await expect.poll(() => page.evaluate(() => window.claireDebug.mapViewMode)).toBe('meta');
  await page.waitForTimeout(450);

  const macroUnits = await page.evaluate(() => (window.claireDebug.units || []).filter(u => u.isMacro).map(u => u.id));
  expect(macroUnits.length).toBe(3);

  const initial = await page.evaluate(() => ({
    scale: window.claireDebug.scale,
    viewpos: window.claireDebug.viewpos,
    visibleIds: window.claireDebug.visibleNodes().map(n => n.id),
    collapsedRemainderCount: window.claireDebug.sceneSpec?.panelData?.metaSummary?.collapsedRemainderCount ?? -1,
  }));
  expect(initial.visibleIds.length).toBeLessThan(fixture.nodes.length);
  expect(initial.collapsedRemainderCount).toBe(fixture.remainderIds.length);

  const clickUnitSupernode = async (uid) => {
    const pt = await page.evaluate((targetUid) => {
      const eng = window.ClaireWorkspaceGraph.getEngine();
      const c = (eng._resolvedContours || []).find(item => item.kind === 'unit_supernode' && Number(item.unitId) === Number(targetUid));
      if (!c) return null;
      const box = document.getElementById('net').getBoundingClientRect();
      return { x: box.left + c.cx, y: box.top + c.cy };
    }, uid);
    expect(pt).not.toBeNull();
    await page.mouse.click(pt.x, pt.y);
  };

  // Click unit 1 -> expands unit 1 without moving or zooming the camera.
  await clickUnitSupernode(macroUnits[0]);
  await expect.poll(() => page.evaluate(() => window.claireDebug.expandedUnitIds.length)).toBe(1);
  await page.waitForTimeout(450);
  const afterU1 = await page.evaluate(() => ({
    scale: window.claireDebug.scale,
    viewpos: window.claireDebug.viewpos,
    expanded: window.claireDebug.expandedUnitIds,
    visibleIds: window.claireDebug.visibleNodes().map(n => n.id),
  }));
  expect(afterU1.expanded).toContain(macroUnits[0]);
  expect(afterU1.visibleIds.length).toBeGreaterThan(initial.visibleIds.length);
  expect(Math.abs(afterU1.scale - initial.scale)).toBeLessThan(1e-3);
  expect(Math.abs(afterU1.viewpos.x - initial.viewpos.x)).toBeLessThan(1.0);
  expect(Math.abs(afterU1.viewpos.y - initial.viewpos.y)).toBeLessThan(1.0);

  // Click unit 2 -> keeps unit 1 entities visible AND adds unit 2 entities, still without camera zoom/pan.
  await clickUnitSupernode(macroUnits[1]);
  await expect.poll(() => page.evaluate(() => window.claireDebug.expandedUnitIds.length)).toBe(2);
  await page.waitForTimeout(450);
  const afterU2 = await page.evaluate(() => ({
    scale: window.claireDebug.scale,
    viewpos: window.claireDebug.viewpos,
    expanded: window.claireDebug.expandedUnitIds,
    visibleIds: window.claireDebug.visibleNodes().map(n => n.id),
  }));
  expect(afterU2.expanded).toEqual(expect.arrayContaining([macroUnits[0], macroUnits[1]]));
  for (const id of afterU1.visibleIds) {
    expect(afterU2.visibleIds).toContain(id);
  }
  expect(afterU2.visibleIds.length).toBeGreaterThan(afterU1.visibleIds.length);
  expect(Math.abs(afterU2.scale - initial.scale)).toBeLessThan(1e-3);
  expect(Math.abs(afterU2.viewpos.x - initial.viewpos.x)).toBeLessThan(1.0);
  expect(Math.abs(afterU2.viewpos.y - initial.viewpos.y)).toBeLessThan(1.0);

  // Click unit 3 (all macro units expanded) -> reveals 100% of entities including isolated/pair remainder nodes!
  await clickUnitSupernode(macroUnits[2]);
  await expect.poll(() => page.evaluate(() => window.claireDebug.expandedUnitIds.length)).toBe(3);
  await page.waitForTimeout(450);
  const afterAll = await page.evaluate(() => ({
    visibleCount: window.claireDebug.visibleNodes().length,
    visibleIds: window.claireDebug.visibleNodes().map(n => n.id),
    collapsedRemainderCount: window.claireDebug.sceneSpec?.panelData?.metaSummary?.collapsedRemainderCount ?? -1,
  }));
  expect(afterAll.collapsedRemainderCount).toBe(0);
  expect(afterAll.visibleCount).toBe(fixture.nodes.length);
  for (const remId of fixture.remainderIds) {
    expect(afterAll.visibleIds).toContain(remId);
  }

  expect(pageErrors).toEqual([]);
});

test('Hovering an expanded unit with contours toggle OFF reveals its organic contour and clicking the contour zooms cleanly into that unit', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));
  const fixture = buildClusteredWithRemainderFixture({ unitCount: 3, nodesPerUnit: 12, includeRemainder: true });
  await mockMultiUnitGraph(page, fixture);

  await openOwnerHome(page, '/entities?dock=open');
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'false');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

  // Confirm contours toggle starts OFF.
  const contoursSwitch = page.locator('#dock-contours-switch');
  await expect(contoursSwitch).not.toBeChecked();

  await page.locator('#dock-mapmodebar [data-dock-mapmode="meta"]').click();
  await expect.poll(() => page.evaluate(() => window.claireDebug.mapViewMode)).toBe('meta');
  await page.waitForTimeout(400);

  const macroUnits = await page.evaluate(() => (window.claireDebug.units || []).filter(u => u.isMacro).map(u => u.id));
  expect(macroUnits.length).toBeGreaterThanOrEqual(2);
  const targetUid = macroUnits[0];

  // Expand unit 1 and unit 2 cumulatively via controller; hulls emit with hoverOnly: true.
  await page.evaluate((uids) => {
    window.ClaireWorkspaceGraph.expandUnitLocal(uids[0]);
    window.ClaireWorkspaceGraph.expandUnitLocal(uids[1]);
  }, macroUnits);
  await expect.poll(() => page.evaluate(() => window.claireDebug.expandedUnitIds.length)).toBe(2);
  await page.waitForTimeout(500);

  const hullSpecCheck = await page.evaluate((uid) => {
    const hulls = (window.claireDebug.sceneSpec?.contours || []).filter(c => c.kind === 'unit_hull');
    const target = hulls.find(c => Number(c.unitId) === Number(uid));
    return { hullCount: hulls.length, targetHoverOnly: Boolean(target && target.hoverOnly) };
  }, targetUid);
  expect(hullSpecCheck.hullCount).toBeGreaterThanOrEqual(2);
  expect(hullSpecCheck.targetHoverOnly).toBe(true);

  // Find a point strictly inside target unit's hull polygon that misses every node and edge.
  const hitPoint = await page.evaluate((uid) => {
    const eng = window.ClaireWorkspaceGraph.getEngine();
    const box = document.getElementById('net').getBoundingClientRect();
    const c = (eng._resolvedContours || []).find(item => item.kind === 'unit_hull' && Number(item.unitId) === Number(uid));
    if (!c) return null;
    const minX = Math.max(8, Math.floor(c.minX));
    const maxX = Math.min(box.width - 8, Math.ceil(c.maxX));
    const minY = Math.max(8, Math.floor(c.minY));
    const maxY = Math.min(box.height - 8, Math.ceil(c.maxY));
    for (let step = 0; step < 24; step++) {
      for (let gx = minX + 10; gx <= maxX - 10; gx += 10) {
        for (let gy = minY + 10; gy <= maxY - 10; gy += 10) {
          if (eng._hitNode(gx, gy, 10) >= 0) continue;
          if (eng._hitEdge(gx, gy, 8) != null) continue;
          const hit = eng._hitContour(gx, gy);
          if (hit && hit.kind === 'unit_hull' && Number(hit.unitId) === Number(uid)) {
            return { localX: gx, localY: gy, clientX: box.left + gx, clientY: box.top + gy };
          }
        }
      }
      break;
    }
    return null;
  }, targetUid);
  expect(hitPoint).not.toBeNull();

  // Move mouse to empty space inside #net first -> hoverOnly hull stays hidden.
  const emptyPoint = await page.evaluate(() => {
    const eng = window.ClaireWorkspaceGraph.getEngine();
    const box = document.getElementById('net').getBoundingClientRect();
    for (let gx = 12; gx < box.width - 12; gx += 20) {
      for (let gy = 12; gy < box.height - 12; gy += 20) {
        if (eng._hitNode(gx, gy, 12) >= 0) continue;
        if (eng._hitEdge(gx, gy, 10) != null) continue;
        if (eng._hitContour(gx, gy) != null) continue;
        return { clientX: box.left + gx, clientY: box.top + gy };
      }
    }
    return { clientX: box.left + 8, clientY: box.top + 8 };
  });
  await page.mouse.move(emptyPoint.clientX, emptyPoint.clientY);
  await page.waitForTimeout(150);
  const idleHover = await page.evaluate(() => {
    const eng = window.ClaireWorkspaceGraph.getEngine();
    return {
      hoverUnitId: eng._hoverUnitId,
      cursor: document.getElementById('net').style.cursor,
    };
  });
  expect(idleHover.hoverUnitId).toBeNull();

  // Hover inside expanded unit's contour area -> reveals contour and switches cursor to zoom-in.
  await page.mouse.move(hitPoint.clientX, hitPoint.clientY);
  await expect.poll(() => page.evaluate(() => window.ClaireWorkspaceGraph.getEngine()._hoverUnitId)).toBe(targetUid);
  await expect.poll(() => page.evaluate(() => document.getElementById('net').style.cursor)).toBe('zoom-in');

  const scaleBeforeClick = await page.evaluate(() => window.claireDebug.scale);

  // Click the contour area -> zooms camera cleanly into that unit.
  await page.mouse.click(hitPoint.clientX, hitPoint.clientY);
  await expect.poll(() => page.evaluate(() => window.claireDebug.scale)).toBeGreaterThan(scaleBeforeClick * 1.15);
  await page.waitForTimeout(500);

  const unitInViewport = await page.evaluate((uid) => {
    const eng = window.ClaireWorkspaceGraph.getEngine();
    const model = window.claireDebug.model;
    const box = document.getElementById('net').getBoundingClientRect();
    const rawMembers = (window.claireDebug.units || []).find(u => Number(u.id) === Number(uid))?.members || [];
    const memberIds = rawMembers.map(m => (typeof m === 'number' && model?.nodes?.[m] ? model.nodes[m].id : m));
    const pts = window.claireDebug.visibleNodePoints().filter(p => memberIds.includes(p.id));
    const clipped = pts.filter(p => p.x < -1 || p.y < -1 || p.x > box.width + 1 || p.y > box.height + 1);
    return { count: pts.length, clipped: clipped.length, scale: eng.getScale() };
  }, targetUid);
  expect(unitInViewport.count).toBeGreaterThanOrEqual(8);
  expect(unitInViewport.clipped).toBe(0);

  expect(pageErrors).toEqual([]);
});

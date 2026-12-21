// Phase 2/3 Web UI E2E suite covering layer/bridge management, canonical theme KB, TBox reconcile/contradictions/schema, and workspace graph inferred edges & proof inspector.
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');
const { buildAdocDetail, startIsolatedServer } = require('./support/isolated_harness');

test.use({ serviceWorkers: 'block' });

let srv = null;
const ctxData = {};

function buildPayload(title, bodyText, entities = [], relations = [], extra = {}) {
  return {
    schema_version: 'agent-extract-v4',
    summary: `${title} summary for Phase 2/3 E2E verification.`,
    detail: buildAdocDetail(title, bodyText),
    key_claims: [`${title} states deterministic Phase 2/3 test facts.`],
    entities,
    relations,
    model: 'gemini-3.8-flash',
    ...extra,
  };
}

test.describe.serial('Phase 2/3 Web UI E2E Workflows', () => {
  test.beforeAll(async () => {
    test.setTimeout(120_000);
    srv = await startIsolatedServer();
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const modWrite = srv.manifest.accounts.mod.oauth_write;
    const memberWrite = srv.manifest.accounts.member.oauth_write;

    // 1. Create shared KBs (two real, one fictional) and active themes.
    const realCanon = await srv.cookieRequest('POST', '/api/v1/kbs', adminCookie, { label: 'Real Canon KB', knowledge_type: 'real', is_public: true });
    expect(realCanon.status).toBe(201);
    const realAlt = await srv.cookieRequest('POST', '/api/v1/kbs', adminCookie, { label: 'Real Alt KB', knowledge_type: 'real', is_public: true });
    expect(realAlt.status).toBe(201);
    const ficCanon = await srv.cookieRequest('POST', '/api/v1/kbs', modCookie, { label: 'Fiction Lore KB', knowledge_type: 'fictional', is_public: true });
    expect(ficCanon.status).toBe(201);

    ctxData.realCanonNum = realCanon.json.knowledge_base.number;
    ctxData.realAltNum = realAlt.json.knowledge_base.number;
    ctxData.ficCanonNum = ficCanon.json.knowledge_base.number;

    const realTheme = await srv.cookieRequest('POST', '/api/admin/themes', adminCookie, { label: 'Real Tech Theme', knowledge_type: 'real' });
    expect(realTheme.status).toBe(201);
    const ficTheme = await srv.cookieRequest('POST', '/api/admin/themes', adminCookie, { label: 'Chronicle 1999', knowledge_type: 'fictional' });
    expect(ficTheme.status).toBe(201);

    ctxData.realThemeNum = realTheme.json.theme.number;
    ctxData.ficThemeNum = ficTheme.json.theme.number;

    expect((await srv.cookieRequest('PUT', `/api/admin/themes/${ctxData.realThemeNum}/knowledge-bases/${ctxData.realCanonNum}`, adminCookie, { membership: 'pinned' })).status).toBe(200);
    expect((await srv.cookieRequest('PUT', `/api/admin/themes/${ctxData.realThemeNum}/knowledge-bases/${ctxData.realAltNum}`, adminCookie, { membership: 'pinned' })).status).toBe(200);
    expect((await srv.cookieRequest('PUT', `/api/admin/themes/${ctxData.ficThemeNum}/knowledge-bases/${ctxData.ficCanonNum}`, adminCookie, { membership: 'pinned' })).status).toBe(200);

    const fetchReq = {
      post: (u, o) => fetch(u, { method: 'POST', headers: o.headers, body: JSON.stringify(o.data) }).then(async (r) => ({ status: () => r.status, json: async () => r.json() })),
      get: (u, o) => fetch(u, { headers: o.headers }).then(async (r) => ({ status: () => r.status, json: async () => r.json() })),
    };

    // 2. Populate Real Canon KB via two admin contributions (symmetry + 2-hop transitivity + 2 cross-document contradiction groups; intra-payload disjoint pairs are blocked with 422 tbox_disjoint_relation).
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const realText = 'AlphaTool integrates with BetaTool. AlphaTool is part of BetaTool. BetaTool is part of GammaTool. GammaTool is part of DeltaTool. Ada authored AlphaTool.';
    const realDoc = await srv.stageAndSubmit(fetchReq, adminWrite, {
      title: 'Real Engineering Architecture',
      text: realText,
      payload: buildPayload(
        'Real Engineering Architecture',
        realText,
        [
          { name: 'AlphaTool', type: 'Tool', worldview: 'real', aliases: [], observations: ['Primary CLI tool.'] },
          { name: 'BetaTool', type: 'Tool', worldview: 'real', aliases: [], observations: ['Core build tool.'] },
          { name: 'GammaTool', type: 'Tool', worldview: 'real', aliases: [], observations: ['Packaging runtime.'] },
          { name: 'DeltaTool', type: 'Tool', worldview: 'real', aliases: [], observations: ['Deployment daemon.'] },
          { name: 'Ada', type: 'Person', worldview: 'real', aliases: [], observations: ['Lead architect.'] },
          { name: 'Acme', type: 'Org', worldview: 'real', aliases: [], observations: ['Engineering org.'] },
        ],
        [
          { source: 'AlphaTool', target: 'BetaTool', type: 'integrates_with', worldview: 'real' },
          { source: 'AlphaTool', target: 'BetaTool', type: 'part_of', worldview: 'real' },
          { source: 'BetaTool', target: 'GammaTool', type: 'part_of', worldview: 'real' },
          { source: 'GammaTool', target: 'DeltaTool', type: 'part_of', worldview: 'real' },
          { source: 'AlphaTool', target: 'Ada', type: 'authored_by', worldview: 'real' },
        ],
      ),
    });
    expect(realDoc.submitStatus, JSON.stringify(realDoc.json)).toBe(200);
    const contribReal = await srv.cookieRequest('POST', `/api/v1/kbs/${ctxData.realCanonNum}/contributions`, adminCookie, { document_id: realDoc.documentId });
    expect(contribReal.status).toBe(201);

    const conflictText = 'AlphaTool competes with BetaTool. GammaTool competes with DeltaTool.';
    const conflictDoc = await srv.stageAndSubmit(fetchReq, adminWrite, {
      title: 'Real Competitive Analysis',
      text: conflictText,
      payload: buildPayload(
        'Real Competitive Analysis',
        conflictText,
        [
          { name: 'AlphaTool', type: 'Tool', worldview: 'real', aliases: [], observations: ['Market entrant competing with BetaTool.'] },
          { name: 'BetaTool', type: 'Tool', worldview: 'real', aliases: [], observations: ['Incumbent build tool.'] },
          { name: 'GammaTool', type: 'Tool', worldview: 'real', aliases: [], observations: ['Alternative runtime.'] },
          { name: 'DeltaTool', type: 'Tool', worldview: 'real', aliases: [], observations: ['Competing deployment daemon.'] },
        ],
        [
          { source: 'AlphaTool', target: 'BetaTool', type: 'competes_with', worldview: 'real' },
          { source: 'GammaTool', target: 'DeltaTool', type: 'competes_with', worldview: 'real' },
        ],
      ),
    });
    expect(conflictDoc.submitStatus, JSON.stringify(conflictDoc.json)).toBe(200);
    const contribConflict = await srv.cookieRequest('POST', `/api/v1/kbs/${ctxData.realCanonNum}/contributions`, adminCookie, { document_id: conflictDoc.documentId });
    expect(contribConflict.status).toBe(201);

    // Populate Real Alt KB with AlphaTool so candidate KB dropdown has entities too.
    const altText = 'AlphaTool runs cleanly in Real Alt KB.';
    const altDoc = await srv.stageAndSubmit(fetchReq, adminWrite, {
      title: 'Alt Reference Note',
      text: altText,
      payload: buildPayload('Alt Reference Note', altText, [{ name: 'AlphaTool', type: 'Tool', worldview: 'real', aliases: [], observations: ['Shared tool entry.'] }], []),
    });
    expect(altDoc.submitStatus, JSON.stringify(altDoc.json)).toBe(200);
    expect((await srv.cookieRequest('POST', `/api/v1/kbs/${ctxData.realAltNum}/contributions`, adminCookie, { document_id: altDoc.documentId })).status).toBe(201);

    // 3. Populate Fiction Lore KB with Vesper (Person), Starlight Blade (Tool), Chronicle 1999 (Tool).
    const ficText = 'Vesper wields Starlight Blade in Chronicle 1999.';
    const ficDoc = await srv.stageAndSubmit(fetchReq, modWrite, {
      title: 'Chronicle 1999 Lore',
      text: ficText,
      payload: buildPayload(
        'Chronicle 1999 Lore',
        ficText,
        [
          { name: 'Chronicle 1999', type: 'Tool', worldview: 'real', aliases: [], observations: ['Fictional tactical RPG.'] },
          { name: 'Vesper', type: 'Person', worldview: 'fictional', aliases: [], observations: ['Protagonist of Chronicle 1999.'] },
          { name: 'Starlight Blade', type: 'Tool', worldview: 'fictional', aliases: [], observations: ['Relic weapon.'] },
        ],
        [{ source: 'Vesper', target: 'Starlight Blade', type: 'uses', worldview: 'fictional' }],
      ),
    });
    expect(ficDoc.submitStatus).toBe(200);
    expect((await srv.cookieRequest('POST', `/api/v1/kbs/${ctxData.ficCanonNum}/contributions`, modCookie, { document_id: ficDoc.documentId })).status).toBe(201);

    // 4. Submit a real-world doc in member's personal KB before subscribing so bridge suggestions are detected automatically.
    const memText = 'Ada reviewed Chronicle 1999 and discussed Vesper in a real-world engineering interview.';
    const memDoc = await srv.stageAndSubmit(fetchReq, memberWrite, {
      title: 'Developer Interview on Chronicle 1999',
      text: memText,
      payload: buildPayload(
        'Developer Interview on Chronicle 1999',
        memText,
        [
          { name: 'Ada', type: 'Person', worldview: 'real', aliases: [], observations: ['Real-world engineer.'] },
          { name: 'Vesper', type: 'Person', worldview: 'fictional', aliases: [], observations: ['Character discussed in interview.'] },
          { name: 'Chronicle 1999', type: 'Tool', worldview: 'real', aliases: [], observations: ['Game covered in interview.'] },
        ],
        [{ source: 'Ada', target: 'Chronicle 1999', type: 'related_to', worldview: 'real' }],
      ),
    });
    expect(memDoc.submitStatus, JSON.stringify(memDoc.json)).toBe(200);
  });

  test.afterAll(async () => {
    if (srv) await srv.stop();
  });

  test('Workflow 1: Stage 3 themes canonical shared KB set, pill, reload persistence, and clear', async ({ page }) => {
    const errors = watchErrors(page);
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    await page.setViewportSize({ width: 1360, height: 960 });
    await authenticateWithCookie(page, adminCookie, `${srv.origin}/syndication?stage=contribute&tab=themes`, { origin: srv.origin });

    await page.locator('#admin-themes-tabs [role="tab"][data-tab="adj"]').click();
    const thBtn = page.locator(`[data-pick-th="${ctxData.realThemeNum}"]`);
    await expect(thBtn).toBeVisible();
    await expect(thBtn.locator('.claire-list-item-sub')).not.toContainText(ctxData.realThemeNum);
    await thBtn.click();

    const detailLink = page.locator(`.claire-detail-col h3 a[href="/themes/${ctxData.realThemeNum}/"]`);
    await expect(detailLink).toHaveAttribute('target', '_blank');
    await expect(detailLink).toContainText('↗');

    // Pin Real Canon KB as canonical shared KB via row menu.
    const row = page.locator('.claire-detail-col tbody tr', { hasText: 'Real Canon KB' });
    await row.locator('.claire-row-menu-btn, button[aria-haspopup="menu"]').click();
    await page.locator(`[data-menu-action="th_canonical_set"][data-menu-value="${ctxData.realCanonNum}"]`).click();
    await expect(page.locator(`[data-theme-canonical-pill="${ctxData.realCanonNum}"]`)).toBeVisible();

    const themeJson = await srv.cookieRequest('GET', '/api/admin/themes', adminCookie);
    const targetTh = themeJson.json.themes.find((t) => t.number === ctxData.realThemeNum);
    expect(targetTh.canonical_kb_number).toBe(ctxData.realCanonNum);

    // Clear canonical KB and then re-set for downstream layer resolution tests.
    await row.locator('.claire-row-menu-btn, button[aria-haspopup="menu"]').click();
    await page.locator(`[data-menu-action="th_canonical_clear"][data-menu-value="${ctxData.realCanonNum}"]`).click();
    await expect(page.locator(`[data-theme-canonical-pill="${ctxData.realCanonNum}"]`)).toHaveCount(0);

    await row.locator('.claire-row-menu-btn, button[aria-haspopup="menu"]').click();
    await page.locator(`[data-menu-action="th_canonical_set"][data-menu-value="${ctxData.realCanonNum}"]`).click();
    await expect(page.locator(`[data-theme-canonical-pill="${ctxData.realCanonNum}"]`)).toBeVisible();

    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });

  test('Workflow 2: /settings/kb#layers & Stage 3 kb_manage layers subscriptions, suggestions, manual bridges, and 422 guards', async ({ page }) => {
    const errors = watchErrors(page);
    const memberCookie = srv.manifest.accounts.member.cookie_token;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    await page.setViewportSize({ width: 1360, height: 960 });

    // Open member /settings/kb#layers directly via hash.
    await authenticateWithCookie(page, memberCookie, `${srv.origin}/settings/kb#layers`, { origin: srv.origin });
    await expect(page.locator('#settings-kb-tabs [role="tab"][data-tab="layers"]')).toHaveAttribute('aria-selected', 'true');
    const layersHost = page.locator('#settings-kb-tabs [data-tabpanel="layers"] #settings-kb-layers-host');
    await expect(layersHost).toBeVisible();

    // Card A: subscribe to Real Tech Theme, verify new-tab links, toggle auto-lexicon, change preferred KB, unsubscribe stale.
    await layersHost.locator('#layers-sub-kind').selectOption('theme');
    await expect(layersHost.locator('#layers-sub-theme-open')).toHaveAttribute('target', '_blank');
    await layersHost.locator('#layers-sub-theme').selectOption(ctxData.realThemeNum);
    await expect(layersHost.locator('#layers-sub-theme-open')).toHaveAttribute('href', `/themes/${ctxData.realThemeNum}/`);
    await expect(layersHost.locator('#layers-sub-pref-open')).toHaveAttribute('href', `/kb/${ctxData.realCanonNum}/`);
    await layersHost.locator('#layers-sub-submit').click();

    const subRow = layersHost.locator(`tr[data-layer-sub="${ctxData.realThemeNum}"]`);
    await expect(subRow).toBeVisible();
    await expect(subRow.locator(`a[href="/themes/${ctxData.realThemeNum}/"][target="_blank"]`)).toBeVisible();

    const autoSw = subRow.locator(`input[type="checkbox"][switch][data-layer-auto="${ctxData.realThemeNum}"]`);
    await autoSw.click();
    await expect(autoSw).not.toBeChecked();

    await subRow.locator(`select[data-layer-pref="${ctxData.realThemeNum}"]`).selectOption(ctxData.realAltNum);
    await expect(subRow.locator(`a[data-layer-pref-open="${ctxData.realThemeNum}"]`)).toHaveAttribute('href', `/kb/${ctxData.realAltNum}/`);

    await subRow.locator(`[data-layer-unsubscribe="${ctxData.realThemeNum}"]`).click();
    const dlg = page.locator('dialog.claire-dlg[open]');
    await expect(dlg).toBeVisible();
    await dlg.locator('input[name="layers-unsub-mode"][value="stale"]').check();
    await dlg.locator('.claire-dlg-foot button.danger').click();
    await expect(subRow).toHaveCount(0);

    // Card B: review bridge suggestions (accept Vesper with auto-subscribe, dismiss remaining if any).
    const suggCard = layersHost.locator('#layers-suggestions-card');
    const vesperSugg = suggCard.locator('tr[data-sugg-id]', { hasText: 'Vesper' }).first();
    await expect(vesperSugg).toBeVisible();
    await expect(suggCard.locator('#layers-sugg-subscribe')).toBeChecked();
    await vesperSugg.locator('[data-sugg-accept]').click();
    await expect(layersHost.locator(`tr[data-layer-sub="${ctxData.ficThemeNum}"]`)).toBeVisible();

    await suggCard.locator('[data-sugg-filter="accepted"]').click();
    await expect(suggCard.locator('tr[data-sugg-id]', { hasText: 'Vesper' }).first()).toBeVisible();

    const pendingBtn = suggCard.locator('[data-sugg-filter="pending"]');
    await pendingBtn.click();
    const extraSugg = suggCard.locator('tr[data-sugg-id]').first();
    if ((await extraSugg.count()) > 0) {
      await extraSugg.locator('[data-sugg-dismiss]').click();
      await suggCard.locator('[data-sugg-filter="dismissed"]').click();
      await expect(suggCard.locator('tr[data-sugg-id]').first()).toBeVisible();
    }

    // Card C: manual bridge 422 worldview guard + 422 homonym disjoint guard + valid bridge create/reject/delete.
    const manForm = layersHost.locator('#layers-manual-bridge-form');
    const adaVal = await manForm.locator('#layers-manual-source option', { hasText: 'Ada' }).getAttribute('value');
    await manForm.locator('#layers-manual-source').selectOption(adaVal);
    await manForm.locator('#layers-manual-target-kind').selectOption('theme');
    await manForm.locator('#layers-manual-theme').selectOption(ctxData.ficThemeNum);
    await expect(manForm.locator('#layers-manual-theme-open')).toHaveAttribute('href', `/themes/${ctxData.ficThemeNum}/`);
    await expect(manForm.locator('#layers-manual-target option', { hasText: 'Vesper' })).toHaveCount(1);

    const vVal = await manForm.locator('#layers-manual-target option', { hasText: 'Vesper' }).getAttribute('value');
    const bladeVal = await manForm.locator('#layers-manual-target option', { hasText: 'Starlight Blade' }).getAttribute('value');

    // 422 worldview mismatch (real -> fictional with canon_variant_of).
    await manForm.locator('#layers-manual-target').selectOption(vVal);
    await manForm.locator('#layers-manual-kind').selectOption('canon_variant_of');
    await manForm.locator('#layers-manual-submit').click();
    await expect(manForm.locator('#layers-manual-result')).toHaveAttribute('data-state', 'error');

    // 422 homonym disjoint blocked (Person Ada -> Tool Starlight Blade with about_work).
    await manForm.locator('#layers-manual-target').selectOption(bladeVal);
    await manForm.locator('#layers-manual-kind').selectOption('about_work');
    await manForm.locator('#layers-manual-submit').click();
    await expect(manForm.locator('#layers-manual-result')).toHaveAttribute('data-state', 'error');

    // Valid manual bridge (Person Ada -> Real Tech Theme Person Ada with same_subject_cross_layer), then reject & delete.
    await manForm.locator('#layers-manual-theme').selectOption(ctxData.realThemeNum);
    await expect(manForm.locator('#layers-manual-target option', { hasText: 'Ada' })).toHaveCount(1);
    const realAdaVal = await manForm.locator('#layers-manual-target option', { hasText: 'Ada' }).getAttribute('value');
    await manForm.locator('#layers-manual-target').selectOption(realAdaVal);
    await manForm.locator('#layers-manual-kind').selectOption('same_subject_cross_layer');
    await manForm.locator('#layers-manual-rationale').fill('Same real-world engineer');
    await manForm.locator('#layers-manual-submit').click();

    const bridgesCard = layersHost.locator('#layers-bridges-card');
    const manualRow = bridgesCard.locator('tr[data-bridge-id]', { hasText: 'Same real-world engineer' });
    await expect(manualRow).toBeVisible();
    await manualRow.locator('[data-bridge-reject]').click();
    await expect(manualRow.locator('[data-bridge-reject]')).toHaveCount(0);
    await manualRow.locator('[data-bridge-delete]').click();
    await expect(manualRow).toHaveCount(0);
    await expectNoRawKeys(page);

    // Verify shared KB moderation layers host mounts on Stage 3 kb_manage subtab=layers.
    await authenticateWithCookie(page, adminCookie, `${srv.origin}/syndication?stage=contribute&tab=kb_manage&kb=${ctxData.realCanonNum}&subtab=layers`, { origin: srv.origin });
    await expect(page.locator('#kb-manage-tabs [role="tab"][data-tab="layers"]')).toHaveAttribute('aria-selected', 'true');
    await expect(page.locator('#kb-manage-tabs [data-tabpanel="layers"] #settings-kb-manage-layers-host #layers-subscriptions-card')).toBeVisible();
    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });

  test('Workflow 3: /admin/graph TBox reconcile, contradiction temporal resolution & retract, and TBox schema viewer', async ({ page }) => {
    const errors = watchErrors(page);
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    await page.setViewportSize({ width: 1360, height: 1000 });
    await authenticateWithCookie(page, adminCookie, `${srv.origin}/admin/graph`, { origin: srv.origin });

    // Overview uses clickable KB links without raw 18-digit code elements.
    const ovRow = page.locator(`#admin-graph-overview [data-graph-kb="${ctxData.realCanonNum}"]`);
    await expect(ovRow.locator(`a[href="/kb/${ctxData.realCanonNum}/"][target="_blank"]`)).toBeVisible();
    await expect(ovRow.locator('code.pref-mono')).toHaveCount(0);

    // TBox reconcile Dry-Run and Apply.
    await page.locator('#admin-graph-tbox-kb').selectOption(ctxData.realCanonNum);
    await expect(page.locator('#admin-graph-tbox-kb-open')).toHaveAttribute('href', `/kb/${ctxData.realCanonNum}/`);
    await page.locator('#admin-graph-tbox-hops').selectOption('3');
    await page.locator('#admin-graph-tbox-dry-run').click();
    await expect(page.locator('#admin-graph-tbox-output [data-tbox-mode="dry_run"]')).toBeVisible();
    expect(Number(await page.locator('[data-tbox-kpi="symmetry"] b').innerText())).toBeGreaterThanOrEqual(0);
    expect(Number(await page.locator('[data-tbox-kpi="transitive"] b').innerText())).toBeGreaterThanOrEqual(1);
    expect(Number(await page.locator('[data-tbox-kpi="contradictions"] b').innerText())).toBeGreaterThanOrEqual(2);

    const contraCard = page.locator('#admin-graph-contradictions');
    await contraCard.evaluate((el) => el.setAttribute('data-e2e-stale', '1'));
    await page.locator('#admin-graph-tbox-apply').click();
    await expect(page.locator('#admin-graph-tbox-output [data-tbox-mode="apply"]')).toBeVisible();
    await expect(page.locator('#admin-graph-contradictions[data-e2e-stale="1"]')).toHaveCount(0);

    // Contradictions card displays both groups with evidence quotes and clickable document links.
    const groups = contraCard.locator(`tr[data-contradiction-group][data-contradiction-kb="${ctxData.realCanonNum}"]`);
    await expect(groups).toHaveCount(2);
    await expect(groups.first().locator('a[href*="/silvercord/"][target="_blank"]').first()).toBeVisible();

    // Resolve first group via non-overlapping temporal intervals and wait for DOM replacement after each overview reload.
    const firstGroupId = await groups.nth(0).getAttribute('data-contradiction-group');
    const firstGroup = contraCard.locator(`tr[data-contradiction-group="${firstGroupId}"]`);
    const g0Props = firstGroup.locator('.console-contra-prop[data-prop-id]');
    await expect(g0Props).toHaveCount(2);
    const p0Id = await g0Props.nth(0).getAttribute('data-prop-id');
    const p1Id = await g0Props.nth(1).getAttribute('data-prop-id');

    await firstGroup.locator(`input[data-prop-vf="${p0Id}"]`).fill('2020-01-01');
    await firstGroup.locator(`input[data-prop-vt="${p0Id}"]`).fill('2021-12-31');
    await contraCard.evaluate((el) => el.setAttribute('data-e2e-stale', '1'));
    await Promise.all([
      page.waitForResponse((r) => r.url().includes(`/api/admin/graph/propositions/${encodeURIComponent(p0Id)}`) && r.status() === 200),
      page.waitForResponse((r) => r.url().includes('/api/admin/graph/overview') && r.status() === 200),
      firstGroup.locator(`[data-prop-save="${p0Id}"]`).click(),
    ]);
    await expect(page.locator('#admin-graph-contradictions[data-e2e-stale="1"]')).toHaveCount(0);
    await expect(firstGroup.locator(`input[data-prop-vf="${p0Id}"]`)).toHaveValue('2020-01-01');

    await firstGroup.locator(`input[data-prop-vf="${p1Id}"]`).fill('2022-01-01');
    await firstGroup.locator(`input[data-prop-vt="${p1Id}"]`).fill('2023-12-31');
    await contraCard.evaluate((el) => el.setAttribute('data-e2e-stale', '1'));
    await Promise.all([
      page.waitForResponse((r) => r.url().includes(`/api/admin/graph/propositions/${encodeURIComponent(p1Id)}`) && r.status() === 200),
      page.waitForResponse((r) => r.url().includes('/api/admin/graph/overview') && r.status() === 200),
      firstGroup.locator(`[data-prop-save="${p1Id}"]`).click(),
    ]);
    await expect(page.locator('#admin-graph-contradictions[data-e2e-stale="1"]')).toHaveCount(0);
    await expect(contraCard.locator(`tr[data-contradiction-group][data-contradiction-kb="${ctxData.realCanonNum}"]`)).toHaveCount(1);

    // Resolve remaining group via non-destructive retract with confirmation dialog.
    const remGroup = contraCard.locator(`tr[data-contradiction-group][data-contradiction-kb="${ctxData.realCanonNum}"]`).first();
    await remGroup.locator('[data-prop-retract]').first().click();
    const dlg = page.locator('dialog.claire-dlg[open]');
    await expect(dlg).toBeVisible();
    await contraCard.evaluate((el) => el.setAttribute('data-e2e-stale', '1'));
    await dlg.locator('.claire-dlg-foot button.danger').click();
    await expect(page.locator('#admin-graph-contradictions[data-e2e-stale="1"]')).toHaveCount(0);
    await expect(contraCard.locator(`tr[data-contradiction-group][data-contradiction-kb="${ctxData.realCanonNum}"]`)).toHaveCount(0);

    // TBox Schema Viewer: 19 classes + interactive pick, then 14 relations + search.
    const schemaCard = page.locator('#admin-graph-tbox-schema');
    await expect(schemaCard.locator('[data-tbox-class]')).toHaveCount(19);
    await schemaCard.locator('[data-tbox-pick-class="Agent"]').click();
    await expect(schemaCard.locator('[data-tbox-class="Agent"]')).toHaveAttribute('data-selected', 'true');

    await schemaCard.locator('[data-tbox-schema-tab="relations"]').click();
    await expect(schemaCard.locator('#admin-graph-tbox-rel-tbody tr[data-tbox-relation]')).toHaveCount(14);
    await schemaCard.locator('#admin-graph-tbox-rel-search').fill('integrates_with');
    await expect(schemaCard.locator('#admin-graph-tbox-rel-tbody tr[data-tbox-relation]')).toHaveCount(1);
    await expect(schemaCard.locator('#admin-graph-tbox-rel-tbody tr[data-tbox-relation="integrates_with"]')).toBeVisible();

    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });

  test('Workflow 4: Workspace /entities inferred edge filter, edge proof inspector, and 2.5D layer legend links', async ({ page }) => {
    const errors = watchErrors(page);
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const memberCookie = srv.manifest.accounts.member.cookie_token;
    const memberPkbNum = srv.manifest.accounts.member.personal_kb_number;

    await page.setViewportSize({ width: 1360, height: 900 });
    await authenticateWithCookie(page, adminCookie, `${srv.origin}/kb/${ctxData.realCanonNum}/entities`, { origin: srv.origin });
    await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

    // Open collapsible filter drawer to verify inferred edge toggle and origin chips.
    await page.locator('#entws-filter-toggle').click();
    const drawer = page.locator('#entws-filter-drawer');
    await expect(drawer).toBeVisible();
    const toggle = drawer.locator('#entws-inferred-switch');
    await expect(toggle).toBeChecked();

    await drawer.locator('[data-ws-origin="symmetry"]').click();
    await expect.poll(() => page.evaluate(() => window.claireDebug?.inferredOriginFilter)).toBe('symmetry');
    const symVisibleCount = await page.evaluate(() => {
      const m = window.claireDebug?.model;
      const visibleSpecs = window.claireDebug?.visibleEdges ? window.claireDebug.visibleEdges() : [];
      return visibleSpecs
        .map((se) => m?.edgeById?.get(se.id))
        .filter((e) => e && e.inferred && (e.ruleId === 'RULE_SYMMETRY' || e.rule_id === 'RULE_SYMMETRY')).length;
    });
    expect(symVisibleCount).toBeGreaterThanOrEqual(1);

    await toggle.click();
    await expect.poll(() => page.evaluate(() => window.claireDebug?.showInferredEdges)).toBe(false);
    const hiddenWhenOff = await page.evaluate(() => {
      const m = window.claireDebug?.model;
      const visibleSpecs = window.claireDebug?.visibleEdges ? window.claireDebug.visibleEdges() : [];
      return visibleSpecs
        .map((se) => m?.edgeById?.get(se.id))
        .filter((e) => e && e.inferred).length;
    });
    expect(hiddenWhenOff).toBe(0);

    await toggle.click();
    await expect.poll(() => page.evaluate(() => window.claireDebug?.showInferredEdges)).toBe(true);

    // Click the midpoint (curve-aware) of the visible RULE_SYMMETRY edge on canvas to open Edge Proof Card.
    const edgeMid = await page.evaluate(() => {
      const m = window.claireDebug?.model;
      const visibleSpecs = window.claireDebug?.visibleEdges ? window.claireDebug.visibleEdges() : [];
      const symSpec = visibleSpecs.find((se) => {
        const e = m?.edgeById?.get(se.id);
        return e && e.inferred && (e.ruleId === 'RULE_SYMMETRY' || e.rule_id === 'RULE_SYMMETRY');
      });
      if (!symSpec) return null;
      const sym = m.edgeById.get(symSpec.id);
      const pts = window.claireDebug.visibleNodePoints();
      const a = pts.find((p) => p.id === sym.from);
      const b = pts.find((p) => p.id === sym.to);
      if (!a || !b) return null;
      let mx = (a.x + b.x) / 2;
      let my = (a.y + b.y) / 2;
      const curveOffset = symSpec.curveOffsetPx || 0;
      if (Math.abs(curveOffset) >= 0.25) {
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const len = Math.hypot(dx, dy);
        if (len > 1) {
          mx += (-dy / len) * (curveOffset * 0.5);
          my += (dx / len) * (curveOffset * 0.5);
        }
      }
      const rect = document.getElementById('net').getBoundingClientRect();
      return { x: rect.left + mx, y: rect.top + my, from: sym.from, to: sym.to };
    });
    expect(edgeMid).not.toBeNull();
    await page.mouse.click(edgeMid.x, edgeMid.y);

    const proofCard = page.locator('#dock-card-slot .edge-proof-card');
    await expect(proofCard).toBeVisible();
    await expect(proofCard.locator('.edge-proof-triple')).toBeVisible();
    await expect(proofCard.locator('.pref-pill-inferred')).toBeVisible();
    await expect(proofCard).toContainText(/대칭 추론|Symmetry/);
    await expect(proofCard.locator('#edge-proof-sources-slot .edge-proof-doc-newtab[target="_blank"]').first()).toBeVisible();
    await proofCard.locator('.edge-proof-close').click();
    await expect(proofCard).toHaveCount(0);
    await expectNoRawKeys(page);

    // Switch to member personal workspace graph and verify 2.5D Layer Legend links + Manage link.
    await authenticateWithCookie(page, memberCookie, `${srv.origin}/kb/${memberPkbNum}/entities`, { origin: srv.origin });
    await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);
    await expect(page.locator('#layer25d-btn')).toHaveAttribute('aria-pressed', 'true');
    const stack = page.locator('#layerstack');
    await expect(stack).toBeVisible();
    await expect(stack.locator(`a.layerstack-link[href="/themes/${ctxData.ficThemeNum}/"][target="_blank"]`)).toBeVisible();
    await expect(stack.locator(`a.layerstack-kb-link[href="/kb/${ctxData.ficCanonNum}/"][target="_blank"]`)).toBeVisible();
    await expect(stack.locator('a.layerstack-manage-link[href="/settings/kb#layers"][target="_blank"]')).toBeVisible();
    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });
});

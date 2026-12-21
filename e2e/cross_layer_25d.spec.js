// Phase 3 CL6 E2E: Cross-Layer Worldview Bridge & 2.5D Elevation Visualization.
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');
const { buildAdocDetail, startIsolatedServer } = require('./support/isolated_harness');

test.use({ serviceWorkers: 'block' });

const SCREENSHOT_DIR = path.join('test-results', 'cross-layer-25d');

let srv = null;

function buildPayload(title, bodyText, entities = [], relations = [], extra = {}) {
  return {
    schema_version: 'agent-extract-v4',
    summary: `${title} summary for synthetic cross-layer test.`,
    detail: buildAdocDetail(title, bodyText),
    key_claims: [`${title} records synthetic test claims.`],
    entities,
    relations,
    model: 'gemini-3.8-flash',
    ...extra,
  };
}

test.describe.serial('Phase 3 CL6: Cross-Layer Bridges & 2.5D Elevation Graph UX', () => {
  test.beforeAll(async () => {
    test.setTimeout(90_000);
    srv = await startIsolatedServer();
  });

  test.afterAll(async () => {
    if (srv) await srv.stop();
  });

  test('personal KB subscribes to fictional theme, keeps no knowledge type, renders 2.5D bridges, and dives into target layer', async ({ page, request }) => {
    const errors = watchErrors(page);
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const modWrite = srv.manifest.accounts.mod.oauth_write;
    const memberCookie = srv.manifest.accounts.member.cookie_token;
    const memberWrite = srv.manifest.accounts.member.oauth_write;

    // 1. Create a fictional shared KB ("Chronicle 1999 Wiki") and contribute lore entities + 1-hop neighbors.
    const ficKbRes = await srv.cookieRequest('POST', '/api/v1/kbs', modCookie, {
      label: 'Chronicle 1999 Wiki',
      knowledge_type: 'fictional',
      is_public: true,
    });
    expect(ficKbRes.status).toBe(201);
    const ficKbNum = ficKbRes.json.knowledge_base.number;

    const ficDocText = 'Vesper wields the Starlight Blade inside Silver Harbor in Chronicle 1999.';
    const ficDoc = await srv.stageAndSubmit(request, modWrite, {
      title: 'Chronicle 1999 Lore Compendium',
      text: ficDocText,
      payload: buildPayload(
        'Chronicle 1999 Lore Compendium',
        ficDocText,
        [
          { name: 'Chronicle 1999', type: 'Tool', worldview: 'real', aliases: ['C1999'], observations: ['Fictional tactical RPG set in Silver Harbor.'] },
          { name: 'Vesper', type: 'Person', worldview: 'fictional', aliases: ['베스퍼'], observations: ['Main protagonist of Chronicle 1999.'] },
          { name: 'Starlight Blade', type: 'Tool', worldview: 'fictional', aliases: [], observations: ['Signature relic wielded by Vesper.'] },
          { name: 'Silver Harbor', type: 'Concept', worldview: 'fictional', aliases: [], observations: ['Coastal citadel in Chronicle 1999.'] },
        ],
        [
          { source: 'Vesper', type: 'uses', worldview: 'fictional', target: 'Starlight Blade' },
          { source: 'Vesper', type: 'related_to', worldview: 'fictional', target: 'Silver Harbor' },
          { source: 'Vesper', type: 'related_to', worldview: 'real', target: 'Chronicle 1999' },
        ],
      ),
    });
    expect(ficDoc.submitStatus, JSON.stringify(ficDoc.json)).toBe(200);
    const contribRes = await request.post(`${srv.origin}/api/v1/kbs/${ficKbNum}/contributions`, {
      headers: { Authorization: `Bearer ${modWrite}`, 'Content-Type': 'application/json' },
      data: { document_id: ficDoc.documentId },
    });
    expect(contribRes.status()).toBe(201);

    // 2. Create a fictional theme ("Chronicle 1999") and pin the fictional shared KB to make the theme active.
    const themeRes = await srv.cookieRequest('POST', '/api/admin/themes', adminCookie, {
      label: 'Chronicle 1999',
      knowledge_type: 'fictional',
    });
    expect(themeRes.status).toBe(201);
    const ficThemeNum = themeRes.json.theme.number;

    const pinRes = await srv.cookieRequest('PUT', `/api/admin/themes/${ficThemeNum}/knowledge-bases/${ficKbNum}`, adminCookie, {
      membership: 'pinned',
    });
    expect(pinRes.status).toBe(200);

    // 3. Subscribe member's personal KB to the fictional theme.
    const subRes = await srv.cookieRequest('POST', '/api/v1/kbs/personal/layers', memberCookie, {
      target_theme_number: ficThemeNum,
      preferred_kb_number: ficKbNum,
      mode: 'active',
      auto_ground_ingest: true,
    });
    expect(subRes.status, subRes.text).toBe(201);

    // 4. Stage and submit a real-world interview in member's personal KB with real-world entities. Mira Sato is a real person who voices the fictional character Vesper.
    const realDocText = 'Studio Azure announced an artbook interview covering Chronicle 1999 and character Vesper with voice actor Mira Sato.';
    const realDoc = await srv.stageAndSubmit(request, memberWrite, {
      title: 'Studio Azure Producer Interview',
      text: realDocText,
      payload: buildPayload(
        'Studio Azure Producer Interview',
        realDocText,
        [
          { name: 'Studio Azure', type: 'Org', worldview: 'real', aliases: [], observations: ['Independent development studio founded in 2020.'] },
          { name: 'Chronicle 1999', type: 'Tool', worldview: 'real', aliases: [], observations: ['Commercial release produced by Studio Azure.'] },
          { name: 'Vesper', type: 'Person', worldview: 'fictional', aliases: [], observations: ['Lead character discussed in producer interview.'] },
          { name: 'Mira Sato', type: 'Person', worldview: 'real', aliases: [], observations: ['Voice actor who voices Vesper in Chronicle 1999.'] },
        ],
        [
          { source: 'Chronicle 1999', type: 'authored_by', worldview: 'real', target: 'Studio Azure' },
          { source: 'Chronicle 1999', type: 'related_to', worldview: 'real', target: 'Vesper' },
          { source: 'Mira Sato', type: 'related_to', worldview: 'real', target: 'Vesper' },
        ],
      ),
    });
    expect(realDoc.submitStatus, JSON.stringify(realDoc.json)).toBe(200);

    // Look up member personal graph entities so we can attach Mention bridges via API v1.
    const personalGraphRes = await request.get(`${srv.origin}/api/v1/kbs/personal/graph`, {
      headers: { Authorization: `Bearer ${memberWrite}` },
    });
    expect(personalGraphRes.status()).toBe(200);
    const personalGraphJson = await personalGraphRes.json();
    const entWork = personalGraphJson.entities.find((e) => e.name === 'Chronicle 1999');
    const entVesper = personalGraphJson.entities.find((e) => e.name === 'Vesper');
    const entActor = personalGraphJson.entities.find((e) => e.name === 'Mira Sato');
    expect(entWork).toBeTruthy();
    expect(entVesper).toBeTruthy();
    expect(entActor).toBeTruthy();

    const b1 = await srv.cookieRequest('POST', '/api/v1/kbs/personal/bridges', memberCookie, {
      source_entity_id: entWork.id,
      target_theme_number: ficThemeNum,
      target_name: 'Chronicle 1999',
      bridge_kind: 'about_work',
      source_document_id: realDoc.documentId,
      rationale: 'Real-world interview discusses Chronicle 1999 release.',
    });
    expect(b1.status, b1.text).toBe(201);

    // The source worldview of a bridge is the worldview of its source entity (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12). discusses_fictional needs a real source entity: the fictional entity Vesper is refused.
    const fictionalSource = await srv.cookieRequest('POST', '/api/v1/kbs/personal/bridges', memberCookie, {
      source_entity_id: entVesper.id,
      target_theme_number: ficThemeNum,
      target_name: 'Vesper',
      bridge_kind: 'discusses_fictional',
      source_document_id: realDoc.documentId,
      rationale: 'Producer interview discusses fictional protagonist Vesper.',
    });
    expect(fictionalSource.status, fictionalSource.text).toBe(422);
    expect(fictionalSource.json.error.code).toBe('bridge_kind_worldview_mismatch');

    const b2 = await srv.cookieRequest('POST', '/api/v1/kbs/personal/bridges', memberCookie, {
      source_entity_id: entActor.id,
      target_theme_number: ficThemeNum,
      target_name: 'Vesper',
      bridge_kind: 'discusses_fictional',
      source_document_id: realDoc.documentId,
      rationale: 'The voice actor Mira Sato discusses the fictional protagonist Vesper.',
    });
    expect(b2.status, b2.text).toBe(201);

    // The bridges do not give a knowledge type to the personal KB: a personal KB has none (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 4.1, rule U1).
    const pkbAfter = await request.get(`${srv.origin}/api/v1/kbs/personal`, {
      headers: { Authorization: `Bearer ${memberWrite}` },
    });
    expect(pkbAfter.status()).toBe(200);
    expect((await pkbAfter.json()).knowledge_base.effective_knowledge_type ?? null).toBeNull();

    // Verify /api/v1/kbs/personal/graph?layers=1 returns remote layer and bridges.
    const layersRes = await request.get(`${srv.origin}/api/v1/kbs/personal/graph?layers=1&max_remote_layers=3&max_remote_nodes=48`, {
      headers: { Authorization: `Bearer ${memberWrite}` },
    });
    expect(layersRes.status()).toBe(200);
    const layersJson = await layersRes.json();
    expect(Array.isArray(layersJson.layers)).toBe(true);
    expect(layersJson.layers.length).toBeGreaterThanOrEqual(1);
    expect(Array.isArray(layersJson.bridges)).toBe(true);
    expect(layersJson.bridges.length).toBe(2);

    // 5. Open member's personal KB workspace UI and switch to Graph view.
    const memberPkbNum = srv.manifest.accounts.member.personal_kb_number;
    await page.setViewportSize({ width: 1280, height: 820 });
    await authenticateWithCookie(page, memberCookie, `${srv.origin}/kb/${memberPkbNum}/`, { origin: srv.origin });
    await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
    await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

    await page.locator('#centertab-entities').click();
    await expect(page.locator('#netwrap')).toBeVisible();
    // Phase 4: when cross-layer bridges exist, 2.5D mode turns ON automatically on open unless ?layers=0.
    await expect(page.locator('#layer25d-btn')).toHaveAttribute('aria-pressed', 'true');
    await expect(page.locator('#layerstack')).toBeVisible();
    await expect.poll(() => page.evaluate(() => window.claireDebug?.elevationMode)).toBe(true);
    await expect.poll(() => page.evaluate(() => (window.claireDebug?.bridges || []).length)).toBe(2);
    await expect.poll(() => page.evaluate(() => Math.abs((window.claireDebug?.tilt || 0) - 0.58) < 0.02)).toBe(true);

    // Explicitly opening with ?layers=0 keeps 2.5D OFF, and toggling via #layer25d-btn re-enables it.
    await page.goto(`${srv.origin}/kb/${memberPkbNum}/entities?layers=0`, { waitUntil: 'domcontentloaded' });
    await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);
    await expect(page.locator('#layer25d-btn')).toHaveAttribute('aria-pressed', 'false');
    await expect(page.locator('#layerstack')).toBeHidden();

    // 6. Toggle 2.5D mode via #layer25d-btn and verify Layer Stack Legend & 2.5D render.
    await page.locator('#layer25d-btn').click();
    await expect(page.locator('#layer25d-btn')).toHaveAttribute('aria-pressed', 'true');
    await expect(page.locator('#layerstack')).toBeVisible();
    await expect.poll(() => page.evaluate(() => window.claireDebug?.elevationMode)).toBe(true);
    await expect.poll(() => page.evaluate(() => (window.claireDebug?.bridges || []).length)).toBe(2);
    await expect.poll(() => page.evaluate(() => Math.abs((window.claireDebug?.tilt || 0) - 0.58) < 0.02)).toBe(true);

    // Layer stack displays z=0 and z=-1 rows with native switch toggles.
    const switches = page.locator('#layerstack input[type="checkbox"][switch]');
    await expect(switches).toHaveCount(2);
    await expect(page.locator('#layerstack')).toContainText('z=0');
    await expect(page.locator('#layerstack')).toContainText('z=-1');
    await expect(page.locator('#layerstack')).toContainText('Chronicle 1999');

    // Capture Light theme full-window screenshot.
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'cl5_25d_light.png'), fullPage: false });

    // Switch to Dark theme and capture Dark theme full-window screenshot.
    await page.evaluate(() => {
      if (typeof window.toggleClaireColorScheme === 'function') window.toggleClaireColorScheme();
    });
    await expect(page.locator('html')).toHaveAttribute('data-color-scheme', 'dark');
    await expect.poll(() => page.evaluate(() => Boolean(window.claireDebug?.graphRenderer?.nodes))).toBe(true);
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'cl5_25d_dark.png'), fullPage: false });

    // Switch back to Light theme for interaction checks.
    await page.evaluate(() => {
      if (typeof window.toggleClaireColorScheme === 'function') window.toggleClaireColorScheme();
    });

    // 7. Test keyboard shortcuts '[' and ']' cycling layer focus, and 'L' toggle round-trip.
    await page.locator('#net').click({ position: { x: 12, y: 12 } });
    await page.keyboard.press(']');
    await expect(page.locator('#layerstack .layerstack-row.focused')).toHaveCount(1);
    await page.keyboard.press('[');
    await page.keyboard.press('l');
    await expect(page.locator('#layer25d-btn')).toHaveAttribute('aria-pressed', 'false');
    await page.keyboard.press('l');
    await expect(page.locator('#layer25d-btn')).toHaveAttribute('aria-pressed', 'true');
    await expect.poll(() => page.evaluate(() => Math.abs((window.claireDebug?.tilt || 0) - 0.58) < 0.02)).toBe(true);

    // 8. Click a remote node on the z=-1 plane and verify the read-only Cross-Layer Card & "Dive into layer".
    await expect.poll(() => page.evaluate(() => window.claireDebug.visibleNodePoints().some((p) => p.isRemote))).toBe(true);
    const remotePoint = await page.evaluate(() => {
      const pts = window.claireDebug.visibleNodePoints();
      const rem = pts.find((p) => p.isRemote && p.x > 20 && p.y > 20) || pts.find((p) => p.isRemote);
      const rect = document.getElementById('net').getBoundingClientRect();
      return rem ? { x: rect.left + rem.x, y: rect.top + rem.y, id: rem.id } : null;
    });
    expect(remotePoint).not.toBeNull();
    await page.mouse.click(remotePoint.x, remotePoint.y);

    const crossCard = page.locator('#dock-card-slot .cross-layer-card');
    await expect(crossCard).toBeVisible();
    await expect(crossCard).toContainText('Chronicle 1999');
    await expect(crossCard).toContainText(`#${ficKbNum}`);

    const diveBtn = crossCard.locator('.pref-btn-accent');
    await expect(diveBtn).toBeVisible();
    await expectNoRawKeys(page);

    // Click "Dive into layer" and verify navigation to the target shared KB page.
    await Promise.all([
      page.waitForURL(new RegExp(`/kb/${ficKbNum}/`)),
      diveBtn.click(),
    ]);
    // The shared KB page is the common workspace home (72b8fba6): the name of the KB is in #home-kb-label, and the contributed document is a row of the recent contributions.
    // Verify the target KB is loaded (KB navigation may preserve the active 엔티티 tab), then check its Home view.
    if ((await page.locator('body').getAttribute('data-center-view')) !== 'home') {
      await page.locator('#centertab-home').click();
    }
    await expect(page.locator('#home-kb-label')).toHaveText('Chronicle 1999 Wiki');
    await expect(page.locator('#home-recent-list .home-row', { hasText: 'Chronicle 1999 Lore Compendium' })).toBeVisible();
    await expectNoRawKeys(page);

    expect(errors).toEqual([]);
  });
});

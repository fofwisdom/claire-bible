const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { startIsolatedServer, buildAdocDetail } = require('./support/isolated_harness');
const { authenticateWithCookie, watchErrors, expectNoRawKeys } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

const SCREENSHOT_DIR = path.join('test-results', 'theme-and-shared-kb-workspace');

function buildPayload(title, bodyText, entities = [], relations = [], extra = {}) {
  return {
    schema_version: 'agent-extract-v4',
    summary: `${title} summary for synthetic workspace test.`,
    detail: buildAdocDetail(title, bodyText),
    key_claims: [`${title} records synthetic test claims.`],
    entities,
    relations,
    model: 'gemini-3.8-flash',
    ...extra,
  };
}

async function ensureTheme(page, targetTheme) {
  const current = await page.evaluate(() => document.documentElement.getAttribute('data-color-scheme') || 'light');
  if (current !== targetTheme) {
    await page.evaluate(() => {
      if (typeof window.toggleClaireColorScheme === 'function') window.toggleClaireColorScheme();
    });
    await expect.poll(() => page.evaluate(() => document.documentElement.getAttribute('data-color-scheme'))).toBe(targetTheme);
  }
}

test.describe.serial('Wave 2: Theme & Shared KB Workspace + Document Management', () => {
  let srv;
  let adminCookie;
  let modCookie;
  let modWrite;
  let memberCookie;
  let kbANum;
  let kbBNum;
  let themeNum;
  let docA1Id;
  let docA2Id;
  let docB1Id;

  test.beforeAll(async ({ request }) => {
    test.setTimeout(90_000);
    srv = await startIsolatedServer();
    adminCookie = srv.manifest.accounts.admin.cookie_token;
    modCookie = srv.manifest.accounts.mod.cookie_token;
    modWrite = srv.manifest.accounts.mod.oauth_write;
    memberCookie = srv.manifest.accounts.member.cookie_token;

    // 1. Create two public fictional shared KBs moderated by `mod`.
    const kbARes = await srv.cookieRequest('POST', '/api/v1/kbs', modCookie, {
      label: 'Sunlit Harbor Lore',
      knowledge_type: 'fictional',
      is_public: true,
    });
    expect(kbARes.status, JSON.stringify(kbARes.json)).toBe(201);
    kbANum = String(kbARes.json.knowledge_base.number);

    const kbBRes = await srv.cookieRequest('POST', '/api/v1/kbs', modCookie, {
      label: 'Harbor Guild Registry',
      knowledge_type: 'fictional',
      is_public: true,
    });
    expect(kbBRes.status, JSON.stringify(kbBRes.json)).toBe(201);
    kbBNum = String(kbBRes.json.knowledge_base.number);

    // 2. Stage, submit, and contribute two documents to KB A and one document to KB B.
    const docA1Text = 'Kestrel Pier rises above Aster Crest along the western breakwater.';
    const docA1 = await srv.stageAndSubmit(request, modWrite, {
      title: 'Lantern Pier Survey',
      text: docA1Text,
      payload: buildPayload(
        'Lantern Pier Survey',
        docA1Text,
        [
          { name: 'Kestrel Pier', type: 'Concept', worldview: 'fictional', aliases: [], observations: ['Western breakwater pier in Harbor Archipelago.'] },
          { name: 'Aster Crest', type: 'Person', worldview: 'fictional', aliases: [], observations: ['Harbor surveyor assigned to Kestrel Pier.'] },
        ],
        [
          { source: 'Aster Crest', type: 'related_to', worldview: 'fictional', target: 'Kestrel Pier' },
        ],
      ),
    });
    expect(docA1.submitStatus, JSON.stringify(docA1.json)).toBe(200);
    docA1Id = docA1.documentId;

    const contribA1 = await request.post(`${srv.origin}/api/v1/kbs/${kbANum}/contributions`, {
      headers: { Authorization: `Bearer ${modWrite}`, 'Content-Type': 'application/json' },
      data: { document_id: docA1Id },
    });
    expect(contribA1.status(), await contribA1.text()).toBe(201);
    const contribA1Json = await contribA1.json();
    docA1Id = contribA1Json.contribution?.document_id || docA1Id;

    const docA2Text = 'Seasonal tide schedules guide vessels past Aster Crest and the harbor channel.';
    const docA2 = await srv.stageAndSubmit(request, modWrite, {
      title: 'Tide Chart Notes',
      text: docA2Text,
      payload: buildPayload(
        'Tide Chart Notes',
        docA2Text,
        [
          { name: 'Tide Chart', type: 'Tool', worldview: 'fictional', aliases: [], observations: ['Seasonal tide schedule table for local vessels.'] },
          { name: 'Aster Crest', type: 'Person', worldview: 'fictional', aliases: [], observations: ['Maintainer of the seasonal tide schedules.'] },
        ],
        [
          { source: 'Aster Crest', type: 'uses', worldview: 'fictional', target: 'Tide Chart' },
        ],
      ),
    });
    expect(docA2.submitStatus, JSON.stringify(docA2.json)).toBe(200);
    docA2Id = docA2.documentId;

    const contribA2 = await request.post(`${srv.origin}/api/v1/kbs/${kbANum}/contributions`, {
      headers: { Authorization: `Bearer ${modWrite}`, 'Content-Type': 'application/json' },
      data: { document_id: docA2Id },
    });
    expect(contribA2.status(), await contribA2.text()).toBe(201);
    const contribA2Json = await contribA2.json();
    docA2Id = contribA2Json.contribution?.document_id || docA2Id;

    const docB1Text = 'Beacon Foundry fabricates each Solar Lantern and calibrates the Copper Beacon.';
    const docB1 = await srv.stageAndSubmit(request, modWrite, {
      title: 'Beacon Foundry Manual',
      text: docB1Text,
      payload: buildPayload(
        'Beacon Foundry Manual',
        docB1Text,
        [
          { name: 'Beacon Foundry', type: 'Org', worldview: 'fictional', aliases: [], observations: ['Workshop producing harbor signal lamps.'] },
          { name: 'Copper Beacon', type: 'Tool', worldview: 'fictional', aliases: [], observations: ['Primary coastal beacon calibrated by the foundry.'] },
          { name: 'Solar Lantern', type: 'Tool', worldview: 'fictional', aliases: [], observations: ['Portable brass signal lamp built at Beacon Foundry.'] },
        ],
        [
          { source: 'Copper Beacon', type: 'authored_by', worldview: 'fictional', target: 'Beacon Foundry' },
          { source: 'Solar Lantern', type: 'authored_by', worldview: 'fictional', target: 'Beacon Foundry' },
        ],
      ),
    });
    expect(docB1.submitStatus, JSON.stringify(docB1.json)).toBe(200);
    docB1Id = docB1.documentId;

    const contribB1 = await request.post(`${srv.origin}/api/v1/kbs/${kbBNum}/contributions`, {
      headers: { Authorization: `Bearer ${modWrite}`, 'Content-Type': 'application/json' },
      data: { document_id: docB1Id },
    });
    expect(contribB1.status(), await contribB1.text()).toBe(201);
    const contribB1Json = await contribB1.json();
    docB1Id = contribB1Json.contribution?.document_id || docB1Id;

    // 3. Create an active theme and pin both shared KBs to it.
    const themeRes = await srv.cookieRequest('POST', '/api/admin/themes', adminCookie, {
      label: 'Harbor Archipelago',
      knowledge_type: 'fictional',
    });
    expect(themeRes.status, JSON.stringify(themeRes.json)).toBe(201);
    themeNum = String(themeRes.json.theme.number);

    for (const kbNum of [kbANum, kbBNum]) {
      const pinRes = await srv.cookieRequest('PUT', `/api/admin/themes/${themeNum}/knowledge-bases/${kbNum}`, adminCookie, {
        membership: 'pinned',
      });
      expect(pinRes.status, JSON.stringify(pinRes.json)).toBe(200);
    }
  });

  test.afterAll(async () => {
    if (srv) await srv.stop();
  });

  test('theme workspace aggregates multiple shared KBs, filters by member KB, switches reader/graph views, and links to source KB', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1280, height: 820 });

    // Start on the public theme detail overview page and verify legacy reader/graph header buttons were removed.
    await authenticateWithCookie(page, memberCookie, `${srv.origin}/themes/${themeNum}/`, { origin: srv.origin });
    await expect(page.locator('#public-kb-root h1')).toContainText('Harbor Archipelago');
    await expect(page.locator(`#public-kb-root a[href="/themes/${themeNum}/read"], #public-kb-root a[href="/themes/${themeNum}/graph"], #public-kb-root a[href="/themes/${themeNum}/documents"], #public-kb-root a[href="/themes/${themeNum}/entities"], #public-kb-root a[href="/themes/${themeNum}/?view=reader"], #public-kb-root a[href="/themes/${themeNum}/?view=graph"]`)).toHaveCount(0);
    await expect(page.locator('#th-contrib-btn')).toBeVisible();
    await expect(page.locator('#th-make-kb-btn')).toBeVisible();

    // Enter Theme Reader view via the unified appbar Reader tab.
    await page.locator('#centertab-documents').click();
    await expect(page).toHaveURL(new RegExp(`/themes/${themeNum}/documents$`));

    await expect(page.locator('#shared-kb-bar [data-theme-badge="1"]')).toBeVisible();
    await expect(page.locator('#theme-overview-link')).toHaveAttribute('href', `/themes/${themeNum}/`);
    await expect(page.locator('#centertab-presentation')).toBeHidden();
    await expect(page.locator('#layer25d-btn')).toBeHidden();
    await expect(page.locator('#reportbtn')).toBeHidden();

    // Verify aggregated documents from both shared KBs appear with source KB badges and zero write buttons.
    const docItems = page.locator('#doclist .docitem');
    await expect(docItems).toHaveCount(3);
    await expect(page.locator(`#doclist [data-theme-kb-badge="${kbANum}"]`)).toHaveCount(2);
    await expect(page.locator(`#doclist [data-theme-kb-badge="${kbBNum}"]`)).toHaveCount(1);
    await expect(page.locator('#doclist .docpin-btn, #doclist .dochide-btn')).toHaveCount(0);

    // Filter documents by member KB B using the dropdown, then reset with the All chip.
    await page.locator('#theme-kb-filter').selectOption(kbBNum);
    await expect(docItems).toHaveCount(1);
    await expect(docItems.first()).toContainText('Beacon Foundry Manual');
    await expect(page.locator(`#doclist [data-theme-kb-badge="${kbBNum}"]`)).toHaveCount(1);

    await page.locator('#shared-kb-bar [data-theme-kb-chip=""]').click();
    await expect(docItems).toHaveCount(3);

    // Switch center tab to Graph view and verify entity nodes across both shared KBs.
    await page.locator('#centertab-entities').click();
    await expect(page).toHaveURL(new RegExp(`/themes/${themeNum}/entities$`));
    await expect(page.locator('#netwrap')).toBeVisible();
    await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

    await expect.poll(async () => page.evaluate(([aNum, bNum]) => {
      const nodes = window.claireDebug?.visibleNodes ? window.claireDebug.visibleNodes() : [];
      if (!nodes.length) return { a: false, b: false };
      const labelsA = nodes.filter((n) => String(n.kbNumber || n.kb_number || '') === aNum).map((n) => n.label);
      const labelsB = nodes.filter((n) => String(n.kbNumber || n.kb_number || '') === bNum).map((n) => n.label);
      return {
        a: labelsA.includes('Kestrel Pier'),
        b: labelsB.includes('Beacon Foundry'),
      };
    }, [kbANum, kbBNum])).toEqual({ a: true, b: true });

    // Filter graph by member KB A, verify only KB A entities remain, then restore All for full aggregated graph screenshots.
    await page.locator(`#shared-kb-bar [data-theme-kb-chip="${kbANum}"]`).click();
    await expect.poll(async () => page.evaluate(([aNum, bNum]) => {
      const nodes = window.claireDebug?.visibleNodes ? window.claireDebug.visibleNodes() : [];
      if (!nodes.length) return null;
      return {
        hasA: nodes.some((n) => String(n.kbNumber || n.kb_number || '') === aNum),
        hasB: nodes.some((n) => String(n.kbNumber || n.kb_number || '') === bNum),
      };
    }, [kbANum, kbBNum])).toEqual({ hasA: true, hasB: false });

    await page.locator('#shared-kb-bar [data-theme-kb-chip=""]').click();
    await expect.poll(async () => page.evaluate(([aNum, bNum]) => {
      const nodes = window.claireDebug?.visibleNodes ? window.claireDebug.visibleNodes() : [];
      if (!nodes.length) return null;
      return {
        hasA: nodes.some((n) => String(n.kbNumber || n.kb_number || '') === aNum),
        hasB: nodes.some((n) => String(n.kbNumber || n.kb_number || '') === bNum),
      };
    }, [kbANum, kbBNum])).toEqual({ hasA: true, hasB: true });
    await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);
    const resetChips = page.locator('#entchips .entchip-reset');
    if (await resetChips.isVisible()) {
      await resetChips.click();
      await expect(page.locator('#entchips')).toBeHidden();
    }
    await expectNoRawKeys(page);
    await ensureTheme(page, 'light');
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'theme_workspace_light.png') });
    await ensureTheme(page, 'dark');
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'theme_workspace_dark.png') });
    await ensureTheme(page, 'light');

    // Switch back to Reader, verify the Theme Workspace single URL (`/silvercord/{token}`, `/entity/{token}`) with Back/Forward history & direct reload, then follow link to source KB.
    const permalinkPath = () => new URL(page.url()).pathname;
    await page.locator('#centertab-documents').click();
    await expect(page).toHaveURL(new RegExp(`/themes/${themeNum}/documents$`));
    await page.locator('#doclist .docitem', { hasText: 'Lantern Pier Survey' }).click();
    await expect(page).toHaveURL(/\/silvercord\/[^/]+$/);
    await expect(page.locator('#rtitle')).toContainText('Lantern Pier Survey');
    const docA1Path = permalinkPath();
    expect(await page.evaluate(() => history.state?.docId)).toBe(docA1Id);

    await page.locator('#doclist .docitem', { hasText: 'Beacon Foundry Manual' }).click();
    await expect(page).toHaveURL(/\/silvercord\/[^/]+$/);
    await expect.poll(permalinkPath).not.toBe(docA1Path);
    await expect(page.locator('#reader')).toBeVisible();
    await expect(page.locator('#rtitle')).toContainText('Beacon Foundry Manual');
    await expect(page.locator('#reditbtn')).toBeHidden();
    await expect(page.locator('#rremovebtn')).toHaveCount(0);
    const docB1Path = permalinkPath();

    await page.goBack();
    await expect.poll(permalinkPath).toBe(docA1Path);
    await expect(page.locator('#rtitle')).toContainText('Lantern Pier Survey');

    await page.goForward();
    await expect.poll(permalinkPath).toBe(docB1Path);
    await expect(page.locator('#rtitle')).toContainText('Beacon Foundry Manual');

    // Switch to Graph, clear any active document entity filter, select two entities, and verify Back restores previous entity, /themes/{n}/graph, and previous doc.
    await page.locator('#centertab-entities').click();
    await expect(page).toHaveURL(new RegExp(`/themes/${themeNum}/entities$`));
    const resetDocFilter = page.locator('#entchips .entchip-reset');
    if (await resetDocFilter.isVisible()) {
      await resetDocFilter.click();
      await expect(page.locator('#entchips')).toBeHidden();
    }
    const entKestrelRow = page.locator('#entlist .entitem', { hasText: 'Kestrel Pier' });
    const entBeaconRow = page.locator('#entlist .entitem', { hasText: 'Beacon Foundry' });
    await expect(entKestrelRow).toBeVisible({ timeout: 15_000 });
    await expect(entBeaconRow).toBeVisible({ timeout: 15_000 });
    const entKestrelId = await entKestrelRow.getAttribute('data-ent-id');
    const entBeaconId = await entBeaconRow.getAttribute('data-ent-id');
    expect(entKestrelId).toBeTruthy();
    expect(entBeaconId).toBeTruthy();

    await entKestrelRow.locator('.entrow').click();
    await expect(page).toHaveURL(/\/entity\/[^/]+$/);
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Kestrel Pier');
    const entKestrelPath = permalinkPath();

    await entBeaconRow.locator('.entrow').click();
    await expect(page).toHaveURL(/\/entity\/[^/]+$/);
    await expect.poll(permalinkPath).not.toBe(entKestrelPath);
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Beacon Foundry');

    await page.goBack();
    await expect.poll(permalinkPath).toBe(entKestrelPath);
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Kestrel Pier');

    await page.goBack();
    await expect(page).toHaveURL(new RegExp(`/themes/${themeNum}/entities$`));

    await page.goBack();
    await expect.poll(permalinkPath).toBe(docB1Path);
    await expect(page.locator('#rtitle')).toContainText('Beacon Foundry Manual');

    // F5 on `/entity/{token}` loads the graph focused on that entity; F5 on `/silvercord/{token}` loads the unified Silvercord view with the Workspace action.
    await page.goto(`${srv.origin}${entKestrelPath}`, { waitUntil: 'domcontentloaded' });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator('#centertab-entities')).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Kestrel Pier');

    await page.goto(`${srv.origin}${docB1Path}`, { waitUntil: 'domcontentloaded' });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator('#sc-bar')).toBeVisible();
    await expect(page.locator('#sc-ws-link')).toHaveAttribute('href', `${docB1Path}/workspace`);
    await page.locator('#sc-ws-link').click();
    await expect(page.locator('#centertab-documents')).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('#rtitle')).toContainText('Beacon Foundry Manual');
    await expect(page).toHaveURL(new RegExp(`${docB1Path}$`));

    // The theme source banner links to the permalink of the document in the source KB (`/silvercord/{token}/workspace`), not to a retired `/kb/{n}/read/{doc_id}` route.
    await page.goto(`${srv.origin}/themes/${themeNum}/documents`, { waitUntil: 'domcontentloaded' });
    await page.locator('#doclist .docitem', { hasText: 'Beacon Foundry Manual' }).click();
    const sourceBanner = page.locator(`#reader .theme-source-banner[data-theme-source-kb="${kbBNum}"]`);
    await expect(sourceBanner).toBeVisible();
    const sourceLink = sourceBanner.locator('a');
    await expect(sourceLink).toHaveAttribute('href', `${docB1Path}/workspace`);
    await sourceLink.click();

    await expect(page.locator('meta[name="claire-open-item"]')).toHaveAttribute('content', `document:${docB1Id}`);
    await expect(page.locator('#reader')).toBeVisible();
    await expect(page.locator('#rtitle')).toContainText('Beacon Foundry Manual');
    await expect(page.locator('#doclist .docitem')).toHaveCount(1);
    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });

  test('shared KB workspace provides moderator parity for pin, hide/unhide, edit title, removal, persistence, and non-member isolation', async ({ browser, page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1280, height: 820 });

    // Open KB A directly as moderator and verify Common Workspace Home (#homewrap) renders without #home-flow.
    await authenticateWithCookie(page, modCookie, `${srv.origin}/kb/${kbANum}/`, { origin: srv.origin });
    await expect(page.locator('#homewrap')).toBeVisible();
    await expect(page.locator('#centertab-home')).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('#home-flow')).toBeHidden();
    await expect(page.locator('#home-kb-label')).toHaveText('Sunlit Harbor Lore');
    await expect(page.locator('#home-kb-tags .claire-tag.ok')).toHaveText('중재자');
    await expect(page.locator('#home-recent-title')).toHaveText('최근 기여');
    await expect(page.locator('#home-recent-list .home-row')).toHaveCount(2);

    const manageCard = page.locator('#home-shared-manage');
    await expect(manageCard).toBeVisible();
    await expect(page.locator('#home-shared-manage-title')).toHaveText('중재자 및 관리');
    await expect(manageCard.locator('[data-kb-act="direct"]')).toBeVisible();
    await expect(manageCard.locator('[data-kb-act="leave"]')).toBeVisible();
    await expect(manageCard.locator('[data-kb-act="fork"]')).toHaveCount(0);
    await expect(manageCard.locator(`a[href="/syndication?stage=contribute&tab=kb_manage&kb=${kbANum}"]`)).toBeVisible();

    const membersCard = page.locator('#home-shared-members');
    await expect(membersCard).toBeVisible();
    await expect(membersCard.locator('.home-shared-member-row .claire-tag', { hasText: '중재자' })).toHaveCount(1);
    await expect(page.locator('#home-map')).toBeVisible();
    await expect(page.locator('#home-themes')).toBeVisible();
    await expectNoRawKeys(page, '#homewrap');

    // Capture full-window light and dark theme screenshots of the Shared KB Common Home interface.
    await ensureTheme(page, 'light');
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'shared_kb_home_light.png') });
    await ensureTheme(page, 'dark');
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'shared_kb_home_dark.png') });
    await ensureTheme(page, 'light');

    // Switch between Reader, Graph, and Home center tabs and verify fixed path sync (/read, /graph).
    await page.locator('#centertab-documents').click();
    await expect(page).toHaveURL(new RegExp(`/kb/${kbANum}/documents$`));
    const docItems = page.locator('#doclist .docitem');
    await expect(docItems).toHaveCount(2);
    await expect.poll(() => page.evaluate(() => window.claireDebug?.canWrite)).toBe(true);

    await page.locator('#centertab-entities').click();
    await expect(page).toHaveURL(new RegExp(`/kb/${kbANum}/entities$`));
    await expect(page.locator('#netwrap')).toBeVisible();
    await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

    await page.locator('#centertab-home').click();
    await expect(page.locator('#homewrap')).toBeVisible();
    await expect(page.locator('#home-flow')).toBeHidden();

    await page.locator('#centertab-documents').click();
    await expect(page).toHaveURL(new RegExp(`/kb/${kbANum}/documents$`));

    // Verify moderator sees personal-KB-parity document management controls.
    await expect(page.locator('#doclist .docpin-btn')).toHaveCount(2);
    await expect(page.locator('#doclist .dochide-btn')).toHaveCount(2);

    // Open a document in Reader to display reader + sidebar management controls for light/dark screenshots.
    await page.locator('#doclist .docitem', { hasText: 'Lantern Pier Survey' }).click();
    await expect(page.locator('#reader')).toBeVisible();
    await expect(page.locator('#reditbtn')).toBeVisible();
    await expect(page.locator('#rremovebtn')).toBeVisible();
    await expectNoRawKeys(page);

    await ensureTheme(page, 'light');
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'shared_kb_workspace_light.png') });
    await ensureTheme(page, 'dark');
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'shared_kb_workspace_dark.png') });
    await ensureTheme(page, 'light');

    // 1. Pin "Tide Chart Notes" (moves from #doclist to #pinnedlist).
    const tideDocRow = page.locator('#doclist .docitem', { hasText: 'Tide Chart Notes' });
    await tideDocRow.locator('.docpin-btn').click();
    await expect(page.locator('#pinnedlist .docitem', { hasText: 'Tide Chart Notes' })).toBeVisible();
    await expect(page.locator('#pinnedlist .docitem .docpin-btn.pinned')).toHaveCount(1);
    await expect(docItems).toHaveCount(1);

    // 2. Edit title of pinned "Tide Chart Notes" via #reditbtn prompt.
    await page.locator('#pinnedlist .docitem', { hasText: 'Tide Chart Notes' }).click();
    await expect(page.locator('#rtitle')).toContainText('Tide Chart Notes');
    page.once('dialog', (dialog) => dialog.accept('Tide Chart Notes Revised'));
    await page.locator('#reditbtn').click();
    await expect(page.locator('#rtitle')).toContainText('Tide Chart Notes Revised');
    await expect(page.locator('#pinnedlist .docitem', { hasText: 'Tide Chart Notes Revised' })).toBeVisible();

    // 3. Hide and unhide "Lantern Pier Survey" via list hide/unhide controls.
    const lanternRow = page.locator('#doclist .docitem', { hasText: 'Lantern Pier Survey' });
    page.once('dialog', (dialog) => dialog.accept());
    await lanternRow.locator('.dochide-btn').click();
    await expect(docItems).toHaveCount(0);
    await expect(page.locator('#showhidden')).toBeVisible();

    await page.locator('#showhidden').click();
    await expect(page.locator('#hiddenlist .docitem', { hasText: 'Lantern Pier Survey' })).toBeVisible();
    await page.locator('#hiddenlist .docitem', { hasText: 'Lantern Pier Survey' }).locator('.dochide-btn.hidden-on').click();
    await expect(docItems).toHaveCount(1);
    await expect(page.locator('#doclist .docitem', { hasText: 'Lantern Pier Survey' })).toBeVisible();

    // 4. Reopen the KB workspace reader and verify pinned state + renamed title persisted on the server (reloading `/silvercord/{token}` shows the unified Silvercord view per PR-D1).
    await page.goto(`${srv.origin}/kb/${kbANum}/documents`, { waitUntil: 'domcontentloaded' });
    await expect(docItems).toHaveCount(1);
    await expect(page.locator('#pinnedlist .docitem', { hasText: 'Tide Chart Notes Revised' })).toBeVisible();
    await expect(page.locator('#pinnedlist .docitem .docpin-btn.pinned')).toHaveCount(1);

    // 5. Execute reason-coded contribution removal on "Tide Chart Notes Revised" via #rremovebtn.
    await page.locator('#pinnedlist .docitem', { hasText: 'Tide Chart Notes Revised' }).click();
    await expect(page.locator('#rtitle')).toContainText('Tide Chart Notes Revised');
    await page.locator('#rremovebtn').click();

    const dlg = page.locator('dialog.claire-dlg[open]');
    await expect(dlg).toBeVisible();
    await expectNoRawKeys(page, 'dialog.claire-dlg[open]');
    await dlg.locator('#rm-reason').selectOption('duplicate');
    await dlg.locator('.claire-dlg-foot .claire-btn.danger').click();
    await expect(dlg).toHaveCount(0);

    await expect(page.locator('#reader')).toBeHidden();
    await page.locator('#centertab-documents').click();
    await expect(page).toHaveURL(new RegExp(`/kb/${kbANum}/documents`));
    await expect(page.locator('#pinnedlist .docitem')).toHaveCount(0);
    await expect(docItems).toHaveCount(1);
    await expect(page.locator('#doclist .docitem', { hasText: 'Lantern Pier Survey' })).toBeVisible();

    // 6. Reload and confirm removal persisted.
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator('#pinnedlist .docitem')).toHaveCount(0);
    await expect(docItems).toHaveCount(1);
    await expect(page.locator('#doclist .docitem', { hasText: 'Lantern Pier Survey' })).toBeVisible();
    await expect(page.locator('#pinnedlist .docitem, #doclist .docitem', { hasText: 'Tide Chart Notes Revised' })).toHaveCount(0);
    await expectNoRawKeys(page);
    expect(errors).toEqual([]);

    // 7. Verify non-member visitor isolation on KB A in a separate context.
    const visitorCtx = await browser.newContext({ serviceWorkers: 'block', viewport: { width: 1280, height: 820 } });
    try {
      const visitorPage = await visitorCtx.newPage();
      const visitorErrors = watchErrors(visitorPage);
      await authenticateWithCookie(visitorPage, memberCookie, `${srv.origin}/kb/${kbANum}/documents`, { origin: srv.origin });

      await expect(visitorPage.locator('#doclist .docitem')).toHaveCount(1);
      await expect.poll(() => visitorPage.evaluate(() => window.claireDebug?.canWrite)).toBe(false);
      await expect(visitorPage.locator('#doclist .docpin-btn, #doclist .dochide-btn')).toHaveCount(0);

      await visitorPage.locator('#doclist .docitem', { hasText: 'Lantern Pier Survey' }).click();
      await expect(visitorPage.locator('#reader')).toBeVisible();
      await expect(visitorPage.locator('#rtitle')).toContainText('Lantern Pier Survey');
      await expect(visitorPage.locator('#reditbtn')).toBeHidden();
      await expect(visitorPage.locator('#rremovebtn')).toHaveCount(0);
      await expectNoRawKeys(visitorPage);
      expect(visitorErrors).toEqual([]);
    } finally {
      await visitorCtx.close();
    }
  });
});

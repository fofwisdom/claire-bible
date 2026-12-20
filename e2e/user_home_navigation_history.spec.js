// End-to-end Playwright test for User Home fixed paths (/read, /read/{docId}, /graph, /graph/{entityId}),
// Browser Back/Forward (popstate) history navigation, direct reload recovery, and /graph HTML-vs-JSON negotiation.
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');
const { buildAdocDetail, startIsolatedServer } = require('./support/isolated_harness');

test.use({ serviceWorkers: 'block' });

function buildPayload(title, bodyText, entities, relations = []) {
  return {
    schema_version: 'agent-extract-v4',
    summary: `${title} summary describing synthetic entities.`,
    detail: buildAdocDetail(title, bodyText),
    key_claims: [`${title} records verifiable synthetic facts.`],
    entities,
    relations,
  };
}

test.describe('User Home fixed navigation paths and browser history', () => {
  let srv = null;

  test.beforeAll(async () => {
    test.setTimeout(90_000);
    srv = await startIsolatedServer();
  });

  test.afterAll(async () => {
    if (srv) await srv.stop();
  });

  test('supports /read, /read/{docId}, /graph, /graph/{entityId}, Back/Forward popstate, reload, and /graph JSON vs HTML', async ({ page, request }) => {
    test.setTimeout(120_000);
    const errors = watchErrors(page);
    const owner = srv.manifest.accounts.admin;
    const userPrefix = `/@${owner.username}`;

    const docA = await srv.stageAndSubmit(request, owner.oauth_write, {
      title: 'Alpha Charter',
      text: 'Alpha Harbor was charted in 1840.',
      payload: buildPayload(
        'Alpha Charter',
        'Alpha Harbor was charted in 1840.',
        [{ name: 'Alpha Harbor', type: 'Place', worldview: 'real', aliases: [], observations: ['Historic harbor charted in 1840.'] }],
      ),
    });
    expect(docA.submitStatus).toBe(200);

    const docB = await srv.stageAndSubmit(request, owner.oauth_write, {
      title: 'Beta Almanac',
      text: 'Beta Lighthouse guides ships near Alpha Harbor.',
      payload: buildPayload(
        'Beta Almanac',
        'Beta Lighthouse guides ships near Alpha Harbor.',
        [
          { name: 'Beta Lighthouse', type: 'Place', worldview: 'real', aliases: [], observations: ['Coastal beacon built in 1865.'] },
          { name: 'Alpha Harbor', type: 'Place', worldview: 'real', aliases: [], observations: ['Served by Beta Lighthouse.'] },
        ],
        [{ source: 'Beta Lighthouse', target: 'Alpha Harbor', type: 'located_in', worldview: 'real' }],
      ),
    });
    expect(docB.submitStatus).toBe(200);

    const graphRes = await request.get(`${srv.origin}${userPrefix}/graph`, {
      headers: { Cookie: `claire_session=${owner.cookie_token}`, Accept: 'application/json' },
    });
    expect(graphRes.status()).toBe(200);
    expect(graphRes.headers()['content-type'] || '').toContain('application/json');
    const graphJson = await graphRes.json();
    expect(Array.isArray(graphJson.nodes)).toBe(true);
    expect(Array.isArray(graphJson.edges)).toBe(true);
    const entX = graphJson.nodes.find((n) => n.label === 'Alpha Harbor');
    const entY = graphJson.nodes.find((n) => n.label === 'Beta Lighthouse');
    expect(entX).toBeTruthy();
    expect(entY).toBeTruthy();

    await page.setViewportSize({ width: 1360, height: 860 });
    await authenticateWithCookie(page, owner.cookie_token, `${srv.origin}${userPrefix}/read`, { origin: srv.origin });
    await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
    await expect(page).toHaveURL(new RegExp(`${userPrefix}/read$`));
    await expect(page.locator('#centertab-reader')).toHaveAttribute('aria-current', 'page');

    const rowA = page.locator('#doclist .docitem', { hasText: 'Alpha Charter' });
    const rowB = page.locator('#doclist .docitem', { hasText: 'Beta Almanac' });
    await expect(rowA).toBeVisible({ timeout: 15_000 });
    await expect(rowB).toBeVisible({ timeout: 15_000 });

    await rowA.click();
    await expect(page).toHaveURL(new RegExp(`${userPrefix}/read/${encodeURIComponent(docA.documentId)}$`));
    await expect(page.locator('#rtitle')).toContainText('Alpha Charter');

    await rowB.click();
    await expect(page).toHaveURL(new RegExp(`${userPrefix}/read/${encodeURIComponent(docB.documentId)}$`));
    await expect(page.locator('#rtitle')).toContainText('Beta Almanac');

    await page.goBack();
    await expect(page).toHaveURL(new RegExp(`${userPrefix}/read/${encodeURIComponent(docA.documentId)}$`));
    await expect(page.locator('#rtitle')).toContainText('Alpha Charter');

    await page.goForward();
    await expect(page).toHaveURL(new RegExp(`${userPrefix}/read/${encodeURIComponent(docB.documentId)}$`));
    await expect(page.locator('#rtitle')).toContainText('Beta Almanac');

    await page.locator('#centertab-graph').click();
    await expect(page).toHaveURL(new RegExp(`${userPrefix}/graph$`));
    await expect(page.locator('#centertab-graph')).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('#netwrap')).toBeVisible();

    const entRowX = page.locator(`#entlist .entitem[data-ent-id="${entX.id}"] .entrow`);
    const entRowY = page.locator(`#entlist .entitem[data-ent-id="${entY.id}"] .entrow`);
    await expect(entRowX).toBeVisible({ timeout: 15_000 });
    await expect(entRowY).toBeVisible({ timeout: 15_000 });

    await entRowX.click();
    await expect(page).toHaveURL(new RegExp(`${userPrefix}/graph/${encodeURIComponent(entX.id)}$`));
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Alpha Harbor');

    await entRowY.click();
    await expect(page).toHaveURL(new RegExp(`${userPrefix}/graph/${encodeURIComponent(entY.id)}$`));
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Beta Lighthouse');

    await page.goBack();
    await expect(page).toHaveURL(new RegExp(`${userPrefix}/graph/${encodeURIComponent(entX.id)}$`));
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Alpha Harbor');

    await page.goBack();
    await expect(page).toHaveURL(new RegExp(`${userPrefix}/graph$`));

    await page.goBack();
    await expect(page).toHaveURL(new RegExp(`${userPrefix}/read/${encodeURIComponent(docB.documentId)}$`));
    await expect(page.locator('#centertab-reader')).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('#rtitle')).toContainText('Beta Almanac');

    // Direct reload on /read/{docA} restores Doc A in reader.
    await page.goto(`${srv.origin}${userPrefix}/read/${encodeURIComponent(docA.documentId)}`, { waitUntil: 'domcontentloaded' });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator('#centertab-reader')).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('#rtitle')).toContainText('Alpha Charter');

    // Direct reload on /graph/{entX} restores Entity X in graph.
    await page.goto(`${srv.origin}${userPrefix}/graph/${encodeURIComponent(entX.id)}`, { waitUntil: 'domcontentloaded' });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator('#centertab-graph')).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Alpha Harbor');

    // JSON fetch with Accept: application/json vs browser navigation HTML on /graph.
    const apiGraph = await page.evaluate(async (url) => {
      const res = await fetch(url, { headers: { Accept: 'application/json' }, credentials: 'same-origin' });
      const data = await res.json();
      return { status: res.status, hasNodes: Array.isArray(data.nodes), hasEdges: Array.isArray(data.edges) };
    }, `${userPrefix}/graph`);
    expect(apiGraph).toEqual({ status: 200, hasNodes: true, hasEdges: true });

    await expectNoRawKeys(page);
    expect(errors).toEqual([]);
  });
});

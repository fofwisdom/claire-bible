// End-to-end Playwright test for the Workspace single URL (`U7`, `PR-D1`): section paths (/documents, /entities), the permalink in the address bar
// (/silvercord/{token} for a document, /entity/{token} for an entity), Browser Back/Forward (popstate), F5 recovery, and /graph JSON vs /documents HTML-vs-JSON negotiation.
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

  test('writes /silvercord/{token} and /entity/{token} into the address bar, restores them with Back/Forward popstate and F5, and keeps /graph JSON vs HTML', async ({ page, request }) => {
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

    // The permalink of each item (`PR-D1`, `U7`): GET /document and GET /node give `address.path`.
    const authHeaders = { Cookie: `claire_session=${owner.cookie_token}`, Accept: 'application/json' };
    const docJsonA = await (await request.get(`${srv.origin}${userPrefix}/document?id=${encodeURIComponent(docA.documentId)}`, { headers: authHeaders })).json();
    const docJsonB = await (await request.get(`${srv.origin}${userPrefix}/document?id=${encodeURIComponent(docB.documentId)}`, { headers: authHeaders })).json();
    const nodeJsonX = await (await request.get(`${srv.origin}${userPrefix}/node?id=${encodeURIComponent(entX.id)}`, { headers: authHeaders })).json();
    const nodeJsonY = await (await request.get(`${srv.origin}${userPrefix}/node?id=${encodeURIComponent(entY.id)}`, { headers: authHeaders })).json();
    const pathA = docJsonA.address.path;
    const pathB = docJsonB.address.path;
    const pathX = nodeJsonX.address.path;
    const pathY = nodeJsonY.address.path;
    expect(pathA).toMatch(/^\/silvercord\/[^/]+$/);
    expect(pathB).toMatch(/^\/silvercord\/[^/]+$/);
    expect(pathX).toMatch(/^\/entity\/[^/]+$/);
    expect(pathY).toMatch(/^\/entity\/[^/]+$/);
    expect(docJsonA.address.raw_path).toBe(`${pathA}/raw`);
    expect(docJsonA.address.export_markdown_path).toBe(`${pathA}/export/markdown`);
    const exact = (p) => new RegExp(`${p.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&')}$`);
    const noRetiredItemRoute = () => expect(new URL(page.url()).pathname).not.toMatch(/\/(read|graph)\/[^/]+$/);

    await page.setViewportSize({ width: 1360, height: 860 });
    await authenticateWithCookie(page, owner.cookie_token, `${srv.origin}${userPrefix}/documents`, { origin: srv.origin });
    await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
    await expect(page).toHaveURL(new RegExp(`(?:${userPrefix}/documents|/silvercord/[^/]+)$`));
    await expect(page.locator('#centertab-documents')).toHaveAttribute('aria-current', 'page');

    const rowA = page.locator('#doclist .docitem', { hasText: 'Alpha Charter' });
    const rowB = page.locator('#doclist .docitem', { hasText: 'Beta Almanac' });
    await expect(rowA).toBeVisible({ timeout: 15_000 });
    await expect(rowB).toBeVisible({ timeout: 15_000 });

    // Opening a document writes `/silvercord/{token}` into the address bar and `docId`, `permalink`, `centerView` into `history.state`.
    await rowA.click();
    await expect(page).toHaveURL(exact(pathA));
    await expect(page.locator('#rtitle')).toContainText('Alpha Charter');
    expect(await page.evaluate(() => ({ docId: history.state?.docId, permalink: history.state?.permalink, centerView: history.state?.centerView })))
      .toEqual({ docId: docA.documentId, permalink: pathA, centerView: 'documents' });
    noRetiredItemRoute();

    await rowB.click();
    await expect(page).toHaveURL(exact(pathB));
    await expect(page.locator('#rtitle')).toContainText('Beta Almanac');

    await page.goBack();
    await expect(page).toHaveURL(exact(pathA));
    await expect(page.locator('#rtitle')).toContainText('Alpha Charter');

    await page.goForward();
    await expect(page).toHaveURL(exact(pathB));
    await expect(page.locator('#rtitle')).toContainText('Beta Almanac');

    await page.locator('#centertab-entities').click();
    await expect(page).toHaveURL(new RegExp(`${userPrefix}/entities$`));
    await expect(page.locator('#centertab-entities')).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('#netwrap')).toBeVisible();

    const entRowX = page.locator(`#entlist .entitem[data-ent-id="${entX.id}"] .entrow`);
    const entRowY = page.locator(`#entlist .entitem[data-ent-id="${entY.id}"] .entrow`);
    await expect(entRowX).toBeVisible({ timeout: 15_000 });
    await expect(entRowY).toBeVisible({ timeout: 15_000 });

    // Selecting an entity writes `/entity/{token}`; clearing the selection returns to `/{ns}/entities`.
    await entRowX.click();
    await expect(page).toHaveURL(exact(pathX));
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Alpha Harbor');
    noRetiredItemRoute();

    await entRowY.click();
    await expect(page).toHaveURL(exact(pathY));
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Beta Lighthouse');

    await page.goBack();
    await expect(page).toHaveURL(exact(pathX));
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Alpha Harbor');

    await page.goBack();
    await expect(page).toHaveURL(new RegExp(`${userPrefix}/entities$`));

    await page.goBack();
    await expect(page).toHaveURL(exact(pathB));
    await expect(page.locator('#centertab-documents')).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('#rtitle')).toContainText('Beta Almanac');

    // F5 on `/silvercord/{token}` loads the unified Silvercord view with the Workspace action; the action boots the Workspace and the address bar returns to `/silvercord/{token}`.
    await page.goto(`${srv.origin}${pathA}`, { waitUntil: 'domcontentloaded' });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator('#sc-bar')).toBeVisible();
    await expect(page.locator('#sc-ws-link')).toHaveAttribute('href', `${pathA}/workspace`);
    await page.locator('#sc-ws-link').click();
    await expect(page.locator('meta[name="claire-open-item"]')).toHaveAttribute('content', `document:${docA.documentId}`);
    await expect(page.locator('#centertab-documents')).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('#rtitle')).toContainText('Alpha Charter');
    await expect(page).toHaveURL(exact(pathA));

    // F5 on `/entity/{token}` loads the Workspace graph focused on that entity.
    await page.goto(`${srv.origin}${pathX}`, { waitUntil: 'domcontentloaded' });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator('#centertab-entities')).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Alpha Harbor');
    await expect(page).toHaveURL(exact(pathX));

    // The retired section and item routes answer 404; canonical section routes stay.
    for (const retired of [
      `${userPrefix}/read`,
      `${userPrefix}/read/${encodeURIComponent(docA.documentId)}`,
      `${userPrefix}/graph/${encodeURIComponent(entX.id)}`,
    ]) {
      const gone = await request.get(`${srv.origin}${retired}`, { headers: { Cookie: `claire_session=${owner.cookie_token}`, Accept: 'text/html' }, maxRedirects: 0 });
      expect(gone.status()).toBe(404);
    }

    // /documents serves HTML on browser Accept and JSON list on application/json Accept.
    const docsHtmlRes = await request.get(`${srv.origin}${userPrefix}/documents`, {
      headers: { Cookie: `claire_session=${owner.cookie_token}`, Accept: 'text/html' },
    });
    expect(docsHtmlRes.status()).toBe(200);
    expect(docsHtmlRes.headers()['content-type'] || '').toContain('text/html');
    const docsJsonRes = await request.get(`${srv.origin}${userPrefix}/documents`, {
      headers: { Cookie: `claire_session=${owner.cookie_token}`, Accept: 'application/json' },
    });
    expect(docsJsonRes.status()).toBe(200);
    expect(docsJsonRes.headers()['content-type'] || '').toContain('application/json');

    // /entities serves HTML 200.
    const entitiesHtmlRes = await request.get(`${srv.origin}${userPrefix}/entities`, {
      headers: { Cookie: `claire_session=${owner.cookie_token}`, Accept: 'text/html' },
    });
    expect(entitiesHtmlRes.status()).toBe(200);
    expect(entitiesHtmlRes.headers()['content-type'] || '').toContain('text/html');

    // /graph returns JSON even when requested with Accept: text/html.
    const graphHtmlAcceptRes = await request.get(`${srv.origin}${userPrefix}/graph`, {
      headers: { Cookie: `claire_session=${owner.cookie_token}`, Accept: 'text/html' },
    });
    expect(graphHtmlAcceptRes.status()).toBe(200);
    expect(graphHtmlAcceptRes.headers()['content-type'] || '').toContain('application/json');
    expect(graphHtmlAcceptRes.headers()['content-type'] || '').not.toContain('text/html');

    // JSON fetch with Accept: application/json on /graph.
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

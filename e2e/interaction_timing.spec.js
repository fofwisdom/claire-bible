// The response times of the controls, measured in the browser (docs/implementation/TELEMETRY.md Section 3.9), against the real E2E server.
// static/js/interaction_timing.js makes the records and sends them to POST /api/interaction-timing; the server writes one line for each record to the API log.
// The page is /admin/audit: the button #admin-mcp-refresh-btn of the tab "MCP calls" reads GET /api/admin/mcp/telemetry.
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateOwner, authenticateWithCookie, watchErrors } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

const API_LOG = path.join(__dirname, '..', 'data', 'e2e-logs', 'claire', 'api.log');
const TELEMETRY_PATH = '/api/admin/mcp/telemetry';
const REFRESH_LABEL = 'button#admin-mcp-refresh-btn';

// Playwright gives no body for a beacon with a Blob. Thus the page keeps the text of each beacon body, and the test reads the answers of the server from the network.
async function collectBeacons(page) {
  const statuses = [];
  page.on('response', (response) => {
    const req = response.request();
    if (req.method() !== 'POST' || new URL(req.url()).pathname !== '/api/interaction-timing') return;
    expect(req.headers()['content-type']).toBe('application/json');
    statuses.push(response.status());
  });
  await page.addInitScript(() => {
    const send = navigator.sendBeacon.bind(navigator);
    window.__beaconBodies = [];
    navigator.sendBeacon = (url, data) => {
      if (data instanceof Blob) data.text().then((text) => window.__beaconBodies.push({ url: String(url), text }));
      return send(url, data);
    };
  });
  return statuses;
}

// Send the queue of the recorder until a record of this page view matches.
async function waitForRecord(page, match) {
  let found;
  await expect.poll(async () => {
    const bodies = await page.evaluate(() => {
      window.ClaireInteractionTiming.flush();
      return window.__beaconBodies;
    });
    expect(bodies.every((body) => body.url === '/api/interaction-timing')).toBe(true);
    found = bodies.flatMap((body) => JSON.parse(body.text).records).find(match);
    return found !== undefined;
  }).toBe(true);
  return found;
}

// GET /admin/audit, then the tab "MCP calls". The page reads the calls one time at its start.
async function openMcpTab(page) {
  await page.goto('/admin/audit', { waitUntil: 'load' });
  await page.locator('#admin-audit-tabs [role="tab"][data-tab="mcp"]').click();
  await expect(page.locator('#admin-mcp-refresh-btn')).toBeVisible();
}

test('a click on a button gives a click record, and a link gives a navigation record; the server writes the log lines', async ({ page }) => {
  const errors = watchErrors(page);
  const statuses = await collectBeacons(page);
  await authenticateOwner(page, 'interact01');
  // The workspace page has the recorder in its page bundle: the load of the page gives a record with the path of the page.
  const home = await waitForRecord(page, (r) => r.kind === 'navigation' && r.control === '-');
  expect(home.page).toBe(new URL(page.url()).pathname);
  await openMcpTab(page);

  // The page load without a click of this page: the control is "-".
  const load = await waitForRecord(page, (r) => r.kind === 'navigation' && r.page === '/admin/audit');
  expect(load.control).toBe('-');
  expect(load).toMatchObject({ requests: 1, slowest_method: 'GET', slowest_path: '/admin/audit' });
  expect(load.ack_ms).toBeGreaterThan(0);
  expect(load.duration_ms).toBeGreaterThanOrEqual(load.ack_ms);

  // The click on the button: the request of the button is the slowest request, and the times are in order.
  const answered = page.waitForResponse((r) => new URL(r.url()).pathname === TELEMETRY_PATH);
  await page.locator('#admin-mcp-refresh-btn').click();
  await answered;
  const click = await waitForRecord(page, (r) => r.kind === 'click' && r.control === REFRESH_LABEL);
  expect(click).toMatchObject({ page: '/admin/audit', slowest_method: 'GET', slowest_path: TELEMETRY_PATH });
  expect(click.requests).toBeGreaterThanOrEqual(1);
  expect(click.ack_ms).toBeGreaterThan(0);
  expect(click.slowest_ms).toBeGreaterThan(0);
  expect(click.duration_ms).toBeGreaterThanOrEqual(click.ack_ms);
  expect(click.duration_ms).toBeGreaterThanOrEqual(click.slowest_ms);
  expect(click.duration_ms).toBeLessThan(10000);
  // The label has no text of the button, and the record has no query string.
  expect(JSON.stringify(click)).not.toContain('?');

  // A link of the sidebar leaves the page: the next page gives the navigation record of that click.
  await page.locator('#console-sidebar a[href="/admin/mcp"]').click();
  await page.waitForURL('**/admin/mcp');
  await page.waitForLoadState('load');
  const navigation = await waitForRecord(page, (r) => r.kind === 'navigation' && r.slowest_path === '/admin/mcp');
  expect(navigation.page).toBe('/admin/audit');
  expect(navigation.control).toMatch(/^a[.#[]/);
  expect(navigation.ack_ms).toBeGreaterThan(0);
  expect(navigation.duration_ms).toBeGreaterThanOrEqual(navigation.ack_ms);
  expect(navigation.duration_ms).toBeLessThan(10000);

  // The server accepted each beacon of the signed-in page.
  expect(statuses.length).toBeGreaterThanOrEqual(3);
  expect(statuses.every((status) => status === 200)).toBe(true);

  // The server wrote the lines with route labels. The log file is of the server that this run started.
  if (!process.env.CLAIRE_E2E_BASE_URL) {
    await expect.poll(() => {
      const lines = fs.readFileSync(API_LOG, 'utf8').split('\n').filter((line) => line.includes('[claire.web.interaction] interaction '));
      return [
        lines.some((line) => line.includes(` kind=click page=/admin/audit control=${REFRESH_LABEL} `) && line.includes(` slowest=GET:${TELEMETRY_PATH} `)),
        lines.some((line) => line.includes(' kind=navigation page=/admin/audit control=a') && line.includes(' slowest=GET:/admin/mcp ')),
      ];
    }).toEqual([true, true]);
  }
  expect(errors).toEqual([]);
});

test('a request that is slow shows the progress bar in 250 ms and hides it after the answer', async ({ page }) => {
  const errors = watchErrors(page);
  const statuses = await collectBeacons(page);
  await authenticateOwner(page, 'interact02');
  await openMcpTab(page);

  const button = page.locator('#admin-mcp-refresh-btn');
  const bar = page.locator('.claire-interaction-progress');
  await expect(bar).toBeHidden();
  await page.route((u) => u.pathname === TELEMETRY_PATH, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 600));
    await route.continue();
  });
  // The page measures the time from the click to the first frame in which the bar has a size.
  await page.evaluate(() => {
    const probe = { clickAt: null, barAt: null };
    window.__interactionProbe = probe;
    document.addEventListener('click', (event) => { if (event.target.closest('#admin-mcp-refresh-btn')) probe.clickAt = event.timeStamp; }, true);
    const tick = () => {
      const el = document.querySelector('.claire-interaction-progress');
      if (probe.clickAt !== null && el && !el.hidden && el.getBoundingClientRect().height > 0) {
        probe.barAt = performance.now();
        return;
      }
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });

  const answered = page.waitForResponse((r) => new URL(r.url()).pathname === TELEMETRY_PATH);
  await button.click();
  await expect(bar).toBeVisible();
  await expect(bar).toHaveAttribute('aria-hidden', 'true');
  await expect(button).toHaveAttribute('aria-busy', 'true');
  const probe = await page.evaluate(() => window.__interactionProbe);
  expect(probe.barAt - probe.clickAt).toBeGreaterThanOrEqual(150);
  expect(probe.barAt - probe.clickAt).toBeLessThanOrEqual(250);

  await answered;
  await expect(bar).toBeHidden();
  expect(await button.getAttribute('aria-busy')).toBeNull();
  await expect(bar).toHaveCount(1);

  // The record of the slow click: the bar is the visible change, and the time of the request is in the record.
  const click = await waitForRecord(page, (r) => r.kind === 'click' && r.control === REFRESH_LABEL);
  expect(click.ack_ms).toBeLessThanOrEqual(250);
  expect(click.slowest_ms).toBeGreaterThanOrEqual(600);
  expect(click.duration_ms).toBeGreaterThanOrEqual(click.slowest_ms);
  expect(statuses.every((status) => status === 200)).toBe(true);
  expect(errors).toEqual([]);
});

test('a click that triggers fetch() without reading the response body finishes quickly without sticking the progress bar', async ({ page }) => {
  const errors = watchErrors(page);
  const statuses = await collectBeacons(page);
  await authenticateWithCookie(page, 'e2e-owner-token-0123456789abcdef', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
  await openMcpTab(page);

  const bar = page.locator('.claire-interaction-progress');
  await expect(bar).toBeHidden();

  await page.evaluate((url) => {
    const fastBtn = document.createElement('button');
    fastBtn.id = 'test-unread-body-btn';
    fastBtn.type = 'button';
    fastBtn.textContent = 'Unread fetch';
    fastBtn.addEventListener('click', async () => {
      const r = await fetch(url);
      fastBtn.dataset.status = String(r.status);
    });
    document.body.appendChild(fastBtn);

    const slowBtn = document.createElement('button');
    slowBtn.id = 'test-slow-unread-body-btn';
    slowBtn.type = 'button';
    slowBtn.textContent = 'Slow unread fetch';
    slowBtn.addEventListener('click', async () => {
      const r = await fetch(url);
      slowBtn.dataset.status = String(r.status);
    });
    document.body.appendChild(slowBtn);
  }, TELEMETRY_PATH);

  const fastBtn = page.locator('#test-unread-body-btn');
  const fastAnswer = page.waitForResponse((r) => new URL(r.url()).pathname === TELEMETRY_PATH);
  await fastBtn.click();
  await fastAnswer;
  await expect(fastBtn).toHaveAttribute('data-status', '200');
  await expect(bar).toBeHidden();
  expect(await fastBtn.getAttribute('aria-busy')).toBeNull();

  const fastClick = await waitForRecord(page, (r) => r.kind === 'click' && r.control === 'button#test-unread-body-btn');
  expect(fastClick).toMatchObject({ page: '/admin/audit', slowest_method: 'GET', slowest_path: TELEMETRY_PATH });
  expect(fastClick.requests).toBeGreaterThanOrEqual(1);
  expect(fastClick.duration_ms).toBeGreaterThanOrEqual(fastClick.ack_ms);
  expect(fastClick.duration_ms).toBeLessThan(250);

  await page.route((u) => u.pathname === TELEMETRY_PATH, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 220));
    await route.continue();
  });

  const slowBtn = page.locator('#test-slow-unread-body-btn');
  const slowAnswer = page.waitForResponse((r) => new URL(r.url()).pathname === TELEMETRY_PATH);
  await slowBtn.click();
  await expect(bar).toBeVisible();
  await expect(slowBtn).toHaveAttribute('aria-busy', 'true');
  await slowAnswer;
  await expect(slowBtn).toHaveAttribute('data-status', '200');
  await expect(bar).toBeHidden();
  expect(await slowBtn.getAttribute('aria-busy')).toBeNull();

  const slowClick = await waitForRecord(page, (r) => r.kind === 'click' && r.control === 'button#test-slow-unread-body-btn');
  expect(slowClick.slowest_ms).toBeGreaterThanOrEqual(200);
  expect(slowClick.duration_ms).toBeGreaterThanOrEqual(slowClick.slowest_ms);
  expect(slowClick.duration_ms).toBeLessThan(1500);
  expect(statuses.every((status) => status === 200)).toBe(true);
  expect(errors).toEqual([]);
});

test('workspace docitem click and confirmMatrixView finish without 30s stall or duplicate graph/documents burst', async ({ page }) => {
  const errors = watchErrors(page);
  const statuses = await collectBeacons(page);
  await authenticateWithCookie(page, 'e2e-owner-token-0123456789abcdef', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
  const firstDoc = page.locator('#doclist .docitem').first();
  await expect(firstDoc).toBeVisible();

  const bar = page.locator('.claire-interaction-progress');
  const seenPromise = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname.endsWith('/document/seen'));
  await firstDoc.click();
  await seenPromise;
  await expect(bar).toBeHidden();
  const docClick = await waitForRecord(page, (r) => r.kind === 'click' && r.control === 'div.docitem');
  expect(docClick.duration_ms).toBeLessThan(1500);

  // Simulate returning from ingest matrix view and confirming via #matrix-confirm-btn.
  await page.evaluate(() => {
    suspendGraphForIngest();
    setCenterView('matrix', { pushHistory: false });
  });
  const confirmBtn = page.locator('#matrix-confirm-btn');
  await expect(confirmBtn).toBeVisible();

  const burst = { purge: 0, docs: 0, graph: 0 };
  page.on('request', (req) => {
    const p = new URL(req.url()).pathname;
    if (p.endsWith('/document/matrix/purge')) burst.purge += 1;
    else if (p.endsWith('/documents')) burst.docs += 1;
    else if (p.endsWith('/graph')) burst.graph += 1;
  });

  const purgePromise = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname.endsWith('/document/matrix/purge'));
  await confirmBtn.click();
  await purgePromise;
  await expect(bar).toBeHidden();
  expect(await confirmBtn.getAttribute('aria-busy')).toBeNull();
  // Triggering concurrent/burst unforced refreshGraph() calls in the same window must coalesce rather than burst.
  await page.evaluate(() => { refreshGraph(); refreshGraph(); });
  await page.waitForTimeout(300);

  expect(burst.purge).toBe(1);
  expect(burst.graph).toBeLessThanOrEqual(1);
  expect(burst.docs).toBeLessThanOrEqual(3);

  const confirmClick = await waitForRecord(page, (r) => r.kind === 'click' && r.control === 'button#matrix-confirm-btn');
  expect(confirmClick.duration_ms).toBeLessThan(1500);
  expect(statuses.every((status) => status === 200)).toBe(true);
  expect(errors).toEqual([]);
});

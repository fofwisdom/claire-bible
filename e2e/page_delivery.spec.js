const { test, expect } = require('@playwright/test');
const { watchErrors } = require('./support/console_pages');

// Page delivery (docs/implementation/GRAPH_ENGINE.md §15.2 and §15.3): the page of a request names page bundles, the server compresses the text answers, and a browser keeps a bundle without a new request.
// The service worker is blocked like in the sibling specs, thus each request goes from the page to the network or to the HTTP cache of the browser.
test.use({ serviceWorkers: 'block' });

// A public document of e2e/seed_db.py: an anonymous visitor can read it, thus the spec needs no session token.
const PUBLIC_DOC_PATH = '/silvercord/23456789abcdefgh';
const BUNDLE_PREFIX = '/static/bundle/';

test('a page names compressed page bundles, and the next view takes them from the browser cache', async ({ page }) => {
  const errors = watchErrors(page);
  const bundleAnswers = new Map();
  page.on('response', (response) => {
    const path = new URL(response.url()).pathname;
    if (path.startsWith(BUNDLE_PREFIX)) bundleAnswers.set(path, { status: response.status(), headers: response.headers() });
  });

  const first = await page.goto(PUBLIC_DOC_PATH, { waitUntil: 'load' });
  expect(first.status()).toBe(200);
  expect(first.headers()['content-encoding']).toBe('gzip');
  expect(first.headers()['vary']).toContain('Accept-Encoding');
  const html = await first.text();
  const named = [...html.matchAll(/(?:href|src)="(\/static\/bundle\/[^"]+)"/g)].map((match) => match[1]);
  expect(named.filter((path) => path.endsWith('.css')).length).toBeGreaterThan(0);
  expect(named.filter((path) => path.endsWith('.js')).length).toBeGreaterThan(0);
  // The code of the page is in the bundles: the page of the request is small.
  expect(html.length).toBeLessThan(120000);

  for (const path of named) {
    const answer = bundleAnswers.get(path);
    expect(answer, path).toBeTruthy();
    expect(answer.status, path).toBe(200);
    expect(answer.headers['cache-control'], path).toBe('public, max-age=31536000, immutable');
    expect(answer.headers['content-encoding'], path).toBe('gzip');
  }
  // The code of the bundles ran: the reader shows the document.
  await expect(page.locator('#docdata')).toBeAttached();
  await expect(page.locator('.doc-content').first()).toBeVisible();

  await page.goto(PUBLIC_DOC_PATH, { waitUntil: 'load' });
  const transfers = await page.evaluate((prefix) => performance.getEntriesByType('resource').filter((entry) => new URL(entry.name).pathname.startsWith(prefix)).map((entry) => [new URL(entry.name).pathname, entry.transferSize]), BUNDLE_PREFIX);
  expect(transfers.map((row) => row[0]).sort()).toEqual([...named].sort());
  // transferSize 0: the browser sent no request for the bundle.
  for (const [path, transferSize] of transfers) expect(transferSize, path).toBe(0);
  await expect(page.locator('.doc-content').first()).toBeVisible();
  expect(errors).toEqual([]);
});

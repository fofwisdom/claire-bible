const { test, expect } = require('@playwright/test');

// The PWA service worker (/sw.js) sends each request of the page again from its own context. page.route() does not see those requests, so a mocked answer is lost after the worker starts.
test.use({ serviceWorkers: 'block' });

// Security review 2026-12-14, XSS-JS-1: the job title and the knowledge base label of a job in another knowledge base (for example a job of another account in its public personal knowledge base, as the server sent it before the fix) go into the status banner. The banner must show them as text.
test('a job title with HTML from another knowledge base shows as text in the status banner', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', (error) => pageErrors.push(error.message));
  const hostileTitle = '<img src=x onerror="window.__claireBannerXss=1">';
  const hostileLabel = '<b id="claire-banner-label-markup">Public KB</b>';

  await page.route('**/stats', async (route) => {
    const res = await route.fetch();
    const json = await res.json();
    const now = Date.now() / 1000;
    const job = {
      job_id: 'j_other_account',
      active: true,
      kind: 'ingest',
      kb_id: 987654,
      theme_label: hostileLabel,
      title: hostileTitle,
      stage: 'extract',
      stages: ['fetch', 'extract', 'resolve', 'detail', 'done'],
      msg: 'working',
      started_at: now - 5,
      updated_at: now,
    };
    json.ingesting = false;
    json.active_jobs = [job];
    json.active_ingest = null;
    await route.fulfill({ response: res, json });
  });

  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

  const banner = page.locator('#format-warn-banner');
  const text = page.locator('#format-warn-text');
  await expect(banner).toBeVisible();
  await expect(text).toContainText(hostileTitle);
  await expect(text).toContainText(hostileLabel);
  await expect(text.locator('img, b')).toHaveCount(0);
  await expect(page.locator('#claire-banner-label-markup')).toHaveCount(0);
  expect(await page.evaluate(() => window.__claireBannerXss)).toBeUndefined();
  expect(pageErrors).toEqual([]);
});

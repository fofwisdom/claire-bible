// Public crawling and sitemap settings (#server-crawling on /admin/server and /api/admin/server/crawling) against the real E2E server.
// Reuses the seeded administrator and member accounts of e2e/seed_db.py (logretadm1 and e2e-logretmem1-token-0123456789abc).
const { test, expect } = require('@playwright/test');
const { authenticateOwner, authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

const ENDPOINT = '/api/admin/server/crawling';

test('public crawling settings: admin edits, reloads, sees live /robots.txt, hits validation error, and resets to environment defaults', async ({ page }) => {
  const errors = watchErrors(page);
  await authenticateOwner(page, 'logretadm1');
  await page.goto('/admin/server', { waitUntil: 'domcontentloaded' });
  const origin = new URL(page.url()).origin;

  const card = page.locator('#server-crawling');
  await expect(card).toBeVisible();
  await expectNoRawKeys(page, '#server-crawling');

  const sourcePill = card.locator('[data-crawling-source]');
  const policySelect = card.locator('select[name="robots_policy"]');
  const blockAiInput = card.locator('input[name="block_ai_crawlers"]');
  const sitemapEnabledInput = card.locator('input[name="sitemap_enabled"]');
  const ttlInput = card.locator('input[name="sitemap_cache_ttl"]');
  const customRulesInput = card.locator('textarea[name="custom_rules"]');
  const saveBtn = card.locator('[data-crawling-save]');
  const resetBtn = card.locator('[data-crawling-reset]');
  const result = card.locator('[data-crawling-result]');
  const preview = card.locator('[data-crawling-preview]');

  await expect(sourcePill).toHaveAttribute('data-crawling-source', 'environment');
  await expect(sourcePill).toHaveAttribute('data-tone', 'neutral');
  await expect(policySelect).toHaveValue('public');
  await expect(blockAiInput).toBeChecked();
  await expect(sitemapEnabledInput).toBeChecked();
  await expect(ttlInput).toHaveValue('900');
  await expect(customRulesInput).toHaveValue('');
  await expect(saveBtn).toHaveClass(/pref-btn-accent/);
  await expect(resetBtn).toBeDisabled();

  try {
    // Non-integer TTL reaches the server and returns 400 invalid_sitemap_cache_ttl.
    await ttlInput.fill('1.5');
    const badResponse = page.waitForResponse((r) => r.url().endsWith(ENDPOINT) && r.request().method() === 'PUT');
    await saveBtn.click();
    const bad = await badResponse;
    expect(bad.status()).toBe(400);
    expect((await bad.json()).error).toBe('invalid_sitemap_cache_ttl');
    await expect(result).toHaveAttribute('data-state', 'error');
    await expect(result).toHaveText('사이트맵 캐시 시간은 0에서 86400 사이의 정수로 입력하세요.');

    // Save DB override: toggle AI crawlers off, set custom rules, and change TTL.
    await policySelect.selectOption('public');
    await blockAiInput.uncheck();
    await expect(blockAiInput).not.toBeChecked();
    await ttlInput.fill('120');
    await customRulesInput.fill('Crawl-delay: 7\nAllow: /silvercord/');
    const saveResponse = page.waitForResponse((r) => r.url().endsWith(ENDPOINT) && r.request().method() === 'PUT');
    await saveBtn.click();
    expect((await saveResponse).status()).toBe(200);

    await expect(result).toHaveAttribute('data-state', 'ok');
    await expect(sourcePill).toHaveAttribute('data-crawling-source', 'database');
    await expect(sourcePill).toHaveAttribute('data-tone', 'ok');
    await expect(resetBtn).toBeEnabled();
    await expect(preview).toContainText('Crawl-delay: 7');
    await expect(preview).not.toContainText('User-agent: GPTBot');

    // Reload /admin/server and confirm DB override persists.
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator('#server-crawling [data-crawling-source]')).toHaveAttribute('data-crawling-source', 'database');
    await expect(page.locator('#server-crawling input[name="block_ai_crawlers"]')).not.toBeChecked();
    await expect(page.locator('#server-crawling input[name="sitemap_cache_ttl"]')).toHaveValue('120');
    await expect(page.locator('#server-crawling textarea[name="custom_rules"]')).toHaveValue('Crawl-delay: 7\nAllow: /silvercord/');
    await expect(page.locator('#server-crawling [data-crawling-reset]')).toBeEnabled();
    await expectNoRawKeys(page, '#server-crawling');

    // Live /robots.txt reflects the saved DB override.
    const robotsRes = await page.request.get('/robots.txt');
    expect(robotsRes.status()).toBe(200);
    const robotsBody = await robotsRes.text();
    expect(robotsBody).toContain('Crawl-delay: 7');
    expect(robotsBody).not.toContain('User-agent: GPTBot');

    // Switch robots_policy to disallow_all and verify fail-closed preview and /robots.txt.
    await page.locator('#server-crawling select[name="robots_policy"]').selectOption('disallow_all');
    const disallowResponse = page.waitForResponse((r) => r.url().endsWith(ENDPOINT) && r.request().method() === 'PUT');
    await page.locator('#server-crawling [data-crawling-save]').click();
    expect((await disallowResponse).status()).toBe(200);
    await expect(page.locator('#server-crawling [data-crawling-preview]')).toHaveText('User-agent: *\nDisallow: /');
    const disallowRobots = await page.request.get('/robots.txt');
    expect(disallowRobots.status()).toBe(200);
    expect(await disallowRobots.text()).toBe('User-agent: *\nDisallow: /\n');

    // Reset button deletes the DB override and restores environment defaults.
    const resetResponse = page.waitForResponse((r) => r.url().endsWith(ENDPOINT) && r.request().method() === 'DELETE');
    await page.locator('#server-crawling [data-crawling-reset]').click();
    expect((await resetResponse).status()).toBe(200);

    await expect(page.locator('#server-crawling [data-crawling-result]')).toHaveAttribute('data-state', 'ok');
    await expect(page.locator('#server-crawling [data-crawling-source]')).toHaveAttribute('data-crawling-source', 'environment');
    await expect(page.locator('#server-crawling [data-crawling-source]')).toHaveAttribute('data-tone', 'neutral');
    await expect(page.locator('#server-crawling [data-crawling-reset]')).toBeDisabled();
    await expect(page.locator('#server-crawling select[name="robots_policy"]')).toHaveValue('public');
    await expect(page.locator('#server-crawling input[name="block_ai_crawlers"]')).toBeChecked();
    await expect(page.locator('#server-crawling input[name="sitemap_cache_ttl"]')).toHaveValue('900');
    await expect(page.locator('#server-crawling textarea[name="custom_rules"]')).toHaveValue('');

    const restoredRobots = await page.request.get('/robots.txt');
    expect(restoredRobots.status()).toBe(200);
    const restoredText = await restoredRobots.text();
    expect(restoredText).toContain('User-agent: GPTBot');
    expect(restoredText).not.toContain('Crawl-delay: 7');
  } finally {
    const restore = await page.request.delete(ENDPOINT, { headers: { Origin: origin } });
    expect(restore.ok()).toBeTruthy();
  }

  expect(errors).toEqual([]);
});

test('public crawling settings: non-admin member gets 404 on /admin/server and /api/admin/server/crawling', async ({ page }) => {
  await authenticateWithCookie(page, 'e2e-logretmem1-token-0123456789abc', '/account/profile');
  await expect(page.locator('#console-section-body')).toBeVisible();

  const pageResp = await page.goto('/admin/server', { waitUntil: 'domcontentloaded' });
  expect(pageResp.status()).toBe(404);
  await expect(page.locator('#server-crawling')).toHaveCount(0);

  const origin = new URL(page.url()).origin;
  const getResp = await page.request.get(ENDPOINT);
  expect(getResp.status()).toBe(404);
  const putResp = await page.request.put(ENDPOINT, {
    data: { robots_policy: 'disallow_all', block_ai_crawlers: false, sitemap_enabled: false, sitemap_cache_ttl: 0, custom_rules: '' },
    headers: { Origin: origin },
  });
  expect(putResp.status()).toBe(404);
  const delResp = await page.request.delete(ENDPOINT, { headers: { Origin: origin } });
  expect(delResp.status()).toBe(404);
});

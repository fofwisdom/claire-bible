// The account area (/account/*) against the real E2E server (ADMIN_AND_SETTINGS_PATH_SEPARATION_DESIGN.md decision D6): retired compatibility and prototype paths return 404, the profile and security pages, and the provider and MCP pages without an account extraction mode (AED4-rev).
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

test('retired compatibility paths return 404, and the provider and MCP pages have no account extraction mode', async ({ page, request }) => {
  const errors = watchErrors(page);

  // The retired public account directory path returns 404 while /directory serves it.
  const oldDirectory = await request.get('/accounts?page=true', { maxRedirects: 0, headers: { Accept: 'application/json' } });
  expect(oldDirectory.status()).toBe(404);
  const directory = await request.get('/directory?page=true', { maxRedirects: 0, headers: { Accept: 'application/json' } });
  expect(directory.status()).toBe(200);

  await authenticateOwner(page, 'acctarea01');

  // Retired /settings/keys returns 404; /account/providers opens the provider page.
  expect((await request.get('/settings/keys', { maxRedirects: 0 })).status()).toBe(404);
  await page.goto('/account/providers', { waitUntil: 'domcontentloaded' });
  await expect(page).toHaveURL(/\/account\/providers$/);
  await expect(page.locator('body')).toHaveAttribute('data-active-area', 'account');
  await expect(page.locator('#console-sidebar a[href="/account/providers"]')).toHaveAttribute('aria-current', 'page');

  // The sidebar has the two account groups before the groups of /settings, and the AI group has the three canonical AI pages (/account/providers, /account/mcp, /account/agents).
  const groups = await page.locator('#console-sidebar .console-nav-group').evaluateAll((els) => els.map((el) => el.getAttribute('data-nav-group')));
  expect(groups.slice(0, 4)).toEqual(['workspace', 'ai', 'kb', 'syndication']);
  const aiLinks = await page.locator('#console-grp-ai a').evaluateAll((els) => els.map((el) => new URL(el.href).pathname));
  expect(aiLinks).toEqual(['/account/providers', '/account/mcp', '/account/agents']);

  // Each ingest selects its extraction mode in the ingest dialog (AED4-rev): the provider page has no mode control, and the MCP guide has two steps and no mode row.
  await expect(page.locator('#settings-extraction-mode')).toHaveCount(0);
  await expect(page.locator('#pref-account-extraction-mode')).toHaveCount(0);
  await page.goto('/account/mcp', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#pref-mcp-agent-guide')).toBeVisible();
  await expect(page.locator('#pref-mcp-extraction-mode')).toHaveCount(0);
  await expect(page.locator('#pref-mcp-agent-guide ol.pref-flow > li')).toHaveCount(2);

  // Retired /settings/account returns 404; /account/profile opens the profile page. The password form is on the security page only.
  expect((await request.get('/settings/account', { maxRedirects: 0 })).status()).toBe(404);
  await page.goto('/account/profile', { waitUntil: 'domcontentloaded' });
  await expect(page).toHaveURL(/\/account\/profile$/);
  await expect(page.locator('#settings-account-info')).toBeVisible();
  await expect(page.locator('#settings-password')).toHaveCount(0);
  await expect(page.locator('#settings-extraction-mode')).toHaveCount(0);
  await page.locator('#console-sidebar a[href="/account/security"]').click();
  await expect(page).toHaveURL(/\/account\/security$/);
  await expect(page.locator('#settings-password')).toBeVisible();
  await expect(page.locator('#settings-identities')).toBeVisible();
  await expect(page.locator('#settings-account-info')).toHaveCount(0);

  expect(errors).toEqual([]);
});

test('retired prototype MCP and WebMCP console paths return 404 and are omitted from the sidebar', async ({ page, request }) => {
  const errors = watchErrors(page);
  await authenticateOwner(page, 'acctarea02');

  await page.goto('/account/mcp', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#panel-mcp')).toBeVisible();
  await expect(page.locator('#console-sidebar a[href="/admin/mcp"]')).toHaveCount(0);
  await expect(page.locator('#console-sidebar a[href="/admin/webmcp"]')).toHaveCount(0);
  await expect(page.locator('#console-sidebar a[href="/account/webmcp"]')).toHaveCount(0);

  for (const retiredPath of ['/admin/mcp', '/admin/webmcp', '/account/webmcp']) {
    const resp = await page.request.get(retiredPath, { maxRedirects: 0 });
    expect(resp.status(), retiredPath).toBe(404);
  }
  expect((await request.get('/admin/mcp', { maxRedirects: 0 })).status()).toBe(404);

  expect(errors).toEqual([]);
});

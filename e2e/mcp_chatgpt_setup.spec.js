const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors, expectNoRawKeys } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

// A Codex plugin holds the skill only. The page gives the MCP address and the steps for the Codex settings, and no prompt that tells Codex to install files.

test('English /account/mcp gives the ChatGPT (Codex) server address with the connection steps, terminal commands, and English guide link', async ({ browser, baseURL }) => {
  const origin = new URL(baseURL).origin;
  const context = await browser.newContext({ locale: 'en-US' });
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin });
  const page = await context.newPage();
  const errors = watchErrors(page);

  await authenticateOwner(page, 'mcpchatgpt001');
  await page.goto('/account/mcp', { waitUntil: 'domcontentloaded' });

  const expectedMcpUrl = `${origin}/mcp`;
  const urlEl = page.locator('#pref-mcp-chatgpt-url');
  await expect(urlEl).toBeVisible();
  await expect(urlEl).toHaveText(expectedMcpUrl);

  const bundles = page.locator('#pref-mcp-client-bundles');
  await expect(bundles).toContainText('ChatGPT (Codex) server address');
  await expect(bundles).toContainText('install the Claire Bible plugin from the marketplace fofwisdom/claire-agents');
  await expect(bundles).toContainText('Settings -> MCP servers -> Add server');
  await expect(bundles).toContainText('Streamable HTTP');
  await expect(bundles).toContainText('Authenticate');
  await expect(page.locator('#pref-mcp-chatgpt-prompt')).toHaveCount(0);
  await expect(bundles).not.toContainText('claire-codex-v');
  await expect(bundles).not.toContainText('~/.codex/agents');

  await page.locator('#pref-mcp-copy-chatgpt-url').click();
  await expect(page.locator('#pref-toast')).toContainText('Copied to clipboard.');
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  expect(copied).toBe(expectedMcpUrl);

  await expect(page.locator('#pref-mcp-chatgpt-guide')).toHaveAttribute('href', 'https://github.com/fofwisdom/claire-agents/blob/main/docs/chatgpt.en.md');

  await page.locator('#pref-mcp-marketplace-advanced > summary').click();
  const setupEl = page.locator('#pref-mcp-chatgpt-setup');
  await expect(setupEl).toBeVisible();
  expect(await setupEl.textContent()).toBe([
    `codex mcp add claire --url "${expectedMcpUrl}"`,
    'codex mcp login claire',
  ].join('\n'));

  await expectNoRawKeys(page, '#panel-mcp');
  expect(errors).toEqual([]);
  await context.close();
});

test('Korean /account/mcp gives the localized ChatGPT (Codex) connection steps and Korean guide link', async ({ browser, baseURL }) => {
  const origin = new URL(baseURL).origin;
  const context = await browser.newContext({ locale: 'ko-KR' });
  const page = await context.newPage();
  const errors = watchErrors(page);

  await authenticateOwner(page, 'mcpchatgpt002');
  await page.goto('/account/mcp', { waitUntil: 'domcontentloaded' });

  await expect(page.locator('#pref-mcp-chatgpt-url')).toHaveText(`${origin}/mcp`);
  const bundles = page.locator('#pref-mcp-client-bundles');
  await expect(bundles).toContainText('ChatGPT (Codex) 서버 연결 주소');
  await expect(bundles).toContainText('마켓플레이스 fofwisdom/claire-agents의 Claire Bible 플러그인을 설치하세요');
  await expect(bundles).toContainText('Settings(설정) → MCP servers → Add server');
  await expect(page.locator('#pref-mcp-chatgpt-prompt')).toHaveCount(0);
  await expect(page.locator('#pref-mcp-chatgpt-guide')).toHaveAttribute('href', 'https://github.com/fofwisdom/claire-agents/blob/main/docs/chatgpt.ko.md');

  await expectNoRawKeys(page, '#panel-mcp');
  expect(errors).toEqual([]);
  await context.close();
});

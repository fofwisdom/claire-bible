const { test, expect } = require('@playwright/test');
const { authenticateWithCookie } = require('./support/console_pages');

// The text of the console (/settings/*, /moderation/*, /admin/*) comes from the catalogs (static/locales/{en,ko}.json): the server renders the section text, and the console scripts read the keys console.js.*. The label of the default theme is data of the account, thus the test reads only the controls.
test.use({ locale: 'en-US' });

test('the console shows English text for an English browser, in the server text and in the script text', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  await authenticateWithCookie(page, 'e2e-consolei18n-token-0123456789a', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');

  // Server text of a section, and the 3-tab judgement console that console_admin.js renders inside Stage 3.
  await page.goto('/syndication?stage=contribute&tab=themes', { waitUntil: 'domcontentloaded' });
  await expect(page).toHaveURL(/\/syndication\?stage=contribute&tab=themes/);
  await expect(page.locator('html')).toHaveAttribute('lang', 'en');
  // The old summary of the theme slots is gone: Stage 3 themes is the console of the theme judgement.
  await expect(page.locator('#admin-themes-summary')).toHaveCount(0);
  const themes = page.locator('#admin-themes-host');
  await expect(themes.getByRole('tab', { name: /Judgement/ })).toBeVisible();
  await expect(themes.getByRole('button', { name: 'Judge now' })).toBeVisible();

  // The provider panel (administrator area): script text with parameters.
  await page.goto('/admin/providers', { waitUntil: 'domcontentloaded' });
  const providers = page.locator('#admin-providers-host');
  await expect(providers.getByRole('heading', { level: 2, name: /What applies now/ })).toBeVisible();
  await providers.getByRole('tab', { name: 'Key · models' }).click();
  await expect(providers.getByRole('button', { name: 'Save the models' })).toBeVisible();

  // The inline catalog of a console page has the script keys only; a page that is not in the administrator area has no keys of the administrator scripts.
  await page.goto('/account/profile', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#settings-account-info h2')).toContainText('Account information');
  const keys = await page.evaluate(() => Object.keys(JSON.parse(document.getElementById('claire-i18n-catalog').textContent)));
  expect(keys.some((key) => key.startsWith('console.js.account.'))).toBe(true);
  expect(keys.filter((key) => key.startsWith('console.') && !key.startsWith('console.js.'))).toEqual([]);
  expect(keys.filter((key) => key.startsWith('console.js.admin.'))).toEqual([]);

  // /settings/kb also uses scope="console" without console.js.admin.* keys.
  await page.goto('/settings/kb', { waitUntil: 'domcontentloaded' });
  const settingsKbKeys = await page.evaluate(() => Object.keys(JSON.parse(document.getElementById('claire-i18n-catalog').textContent)));
  expect(settingsKbKeys.filter((key) => key.startsWith('console.js.admin.'))).toEqual([]);

  // Stage 3 Shared KB Manage renders in English.
  await page.goto('/syndication?stage=contribute&tab=kb_manage', { waitUntil: 'domcontentloaded' });
  await expect(page).toHaveURL(/\/syndication\?stage=contribute&tab=kb_manage/);
  await expect(page.locator('#settings-kb-manage-host')).toBeVisible();
  await expect(page.locator('[data-mediate-view="kb_manage"]')).toContainText('Shared KB Manage');

  // The preferred languages change the console to Korean: add Korean, move it before English, and save.
  await page.goto('/account/profile', { waitUntil: 'domcontentloaded' });
  const card = page.locator('#settings-languages');
  await card.locator('[data-lang-input]').fill('ko');
  await card.locator('[data-lang-add]').click();
  await Promise.all([page.waitForNavigation(), card.locator('button[type="submit"]').click()]);
  await expect(page.locator('html')).toHaveAttribute('lang', 'ko');
  await expect(page.locator('#settings-account-info h2')).toContainText('계정 정보');
  await page.goto('/syndication?stage=contribute&tab=themes', { waitUntil: 'domcontentloaded' });
  await expect(page).toHaveURL(/\/syndication\?stage=contribute&tab=themes/);
  await expect(page.locator('#admin-themes-host').getByRole('tab', { name: /판정과 임계값/ })).toBeVisible();

  // The list is a setting of the seed account, which other tests share: follow the server default language again (the E2E server has none, thus the browser decides).
  await page.goto('/account/profile', { waitUntil: 'domcontentloaded' });
  await Promise.all([page.waitForNavigation(), page.locator('#settings-languages [data-lang-follow]').click()]);
  await expect(page.locator('html')).toHaveAttribute('lang', 'en');
});

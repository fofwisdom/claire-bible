const { test, expect } = require('@playwright/test');
const { watchErrors } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

const OWNER_COOKIE_TOKEN = 'e2e-owner-token-0123456789abcdef';

async function attachOwnerCookie(page, baseURL) {
  const targetOrigin = new URL(baseURL || 'http://127.0.0.1:8766/').origin;
  await page.context().addCookies([{ name: 'claire_session', value: OWNER_COOKIE_TOKEN, url: targetOrigin }]);
}

test('authenticated app pages expose color-scheme meta, ClaireApi registry, ClaireUi.yieldToMain, and switch role', async ({ page, baseURL }) => {
  const errors = watchErrors(page);
  await attachOwnerCookie(page, baseURL);

  const routesWithUi = ['/', '/syndication', '/account/profile', '/themes'];
  for (const routePath of routesWithUi) {
    await page.goto(routePath, { waitUntil: 'domcontentloaded' });
    await expect(page.locator('meta[name="color-scheme"]')).toHaveCount(1);
    await expect(page.locator('meta[name="color-scheme"]')).toHaveAttribute('content', 'light dark');

    await expect.poll(() => page.evaluate(() => Boolean(window.ClaireApi && window.ClaireUi && typeof window.ClaireUi.yieldToMain === 'function'))).toBe(true);

    const state = await page.evaluate(async () => {
      const cs = getComputedStyle(document.documentElement).colorScheme;
      await window.ClaireUi.yieldToMain();
      return {
        colorScheme: cs,
        endpointsFrozen: Object.isFrozen(window.ClaireApi.ENDPOINTS),
        kbPathsFrozen: Object.isFrozen(window.ClaireApi.KB_PATHS),
        prioritiesFrozen: Object.isFrozen(window.ClaireApi.ENDPOINT_PRIORITIES),
        reauthUrl: window.ClaireApi.url('auth.reauth'),
        renditionsUrl: window.ClaireApi.url('v1.documentRenditions', { kb: '1', doc_id: 'd 2' }),
        seenPriority: window.ClaireApi.priorityOf('kb.documentSeen'),
        reauthPriority: window.ClaireApi.priorityOf('auth.reauth'),
      };
    });

    expect(state.colorScheme, `${routePath} computed colorScheme`).toMatch(/light|dark/);
    expect(state.endpointsFrozen, `${routePath} ENDPOINTS frozen`).toBe(true);
    expect(state.kbPathsFrozen, `${routePath} KB_PATHS frozen`).toBe(true);
    expect(state.prioritiesFrozen, `${routePath} ENDPOINT_PRIORITIES frozen`).toBe(true);
    expect(state.reauthUrl).toBe('/api/auth/reauth');
    expect(state.renditionsUrl).toBe('/api/v1/kbs/1/documents/d%202/renditions');
    expect(state.seenPriority).toBe('low');
    expect(state.reauthPriority).toBeUndefined();
  }

  await page.goto('/account/profile', { waitUntil: 'networkidle' });
  await expect(page.locator('#pref-profile-public')).toBeVisible();
  const switchReport = await page.evaluate(() => {
    const hasNativeSwitch = 'switch' in HTMLInputElement.prototype;
    const switches = Array.from(document.querySelectorAll('input[type="checkbox"][switch]'));
    return {
      hasNativeSwitch,
      count: switches.length,
      roles: switches.map((el) => el.getAttribute('role')),
    };
  });
  expect(switchReport.count).toBeGreaterThan(0);
  if (!switchReport.hasNativeSwitch) {
    for (const role of switchReport.roles) {
      expect(role).toBe('switch');
    }
  }

  expect(errors).toEqual([]);
});

test('public and auth pages expose color-scheme meta and computed colorScheme', async ({ page }) => {
  const errors = watchErrors(page);
  for (const routePath of ['/about', '/directory', '/login']) {
    await page.goto(routePath, { waitUntil: 'domcontentloaded' });
    await expect(page.locator('meta[name="color-scheme"]')).toHaveCount(1);
    await expect(page.locator('meta[name="color-scheme"]')).toHaveAttribute('content', 'light dark');
    const colorScheme = await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme);
    expect(colorScheme, `${routePath} computed colorScheme`).toMatch(/light|dark/);
  }
  expect(errors).toEqual([]);
});

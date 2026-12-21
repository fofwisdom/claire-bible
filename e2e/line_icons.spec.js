// Line icons of the pages other than the home view (HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md, HD4; static/js/icons.js).
const { test, expect } = require('@playwright/test');

// Characters that a browser shows as a color pictograph.
const EMOJI = /\p{Extended_Pictographic}️|[\u{1F000}-\u{1FAFF}]/u;

const OWNER_COOKIE_TOKEN = 'e2e-owner-token-0123456789abcdef';

test.describe('line icons', () => {
  test('the top bar and the menus of /syndication have line icons and no emoji', async ({ page, baseURL }) => {
    const targetOrigin = new URL(baseURL || 'http://127.0.0.1:8766/').origin;
    await page.context().addCookies([{ name: 'claire_session', value: OWNER_COOKIE_TOKEN, url: targetOrigin }]);
    await page.goto('/syndication', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('#panel-kb')).toBeVisible();

    // Markup with `data-icon` gets an inline SVG that uses the text color.
    const syndIcon = page.locator('#centertab-syndication svg.lineicon');
    await expect(syndIcon).toBeVisible();
    expect(await syndIcon.evaluate(el => getComputedStyle(el).stroke)).toBe(await page.locator('#centertab-syndication').evaluate(el => getComputedStyle(el).color));
    expect(await syndIcon.evaluate(el => getComputedStyle(el).fill)).toBe('none');

    // The light and dark switch inside the hamburger menu changes its icon through the `data-icon` attribute on its inner icon span.
    await page.locator('#hamburger-btn').click();
    const themeBtn = page.locator('#pop-hamburger-menu #color-scheme-btn');
    const themeIcon = themeBtn.locator('[data-icon]');
    await expect(themeBtn).toBeVisible();
    const before = await themeIcon.getAttribute('data-icon');
    expect(['moon', 'sun']).toContain(before);
    await expect(themeIcon.locator('svg.lineicon')).toHaveCount(1);
    await themeBtn.click();
    await expect(themeIcon).toHaveAttribute('data-icon', before === 'moon' ? 'sun' : 'moon');
    await expect(themeIcon.locator('svg.lineicon')).toHaveCount(1);

    // The tree that a script draws has line icons too.
    await expect(page.locator('#panel-kb .tt-tree-item svg.lineicon').first()).toBeVisible();

    await page.locator('#hamburger-btn').click();
    await expect(page.locator('#menu-pref-link svg.lineicon')).toBeVisible();
    for (const selector of ['#centertab-syndication', '#queuebtn', '#hamburger-btn', '#pop-hamburger-menu']) {
      const texts = await page.locator(selector).evaluateAll(nodes => nodes.map(node => node.textContent));
      for (const text of texts) expect(text).not.toMatch(EMOJI);
    }
  });
});

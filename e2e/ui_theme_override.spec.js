const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');

const OWNER_TOKEN = 'e2e-owner-token-0123456789abcdef';
const SCREENSHOT_DIR = process.env.CLAIRE_THEME_SCREENSHOT_DIR || '';

const PALETTES = {
  default: {
    light: {
      bg: 'rgb(255, 255, 255)', // #ffffff
      panelBg: 'rgb(246, 248, 250)', // #f6f8fa
      cardBg: 'rgb(255, 255, 255)', // #ffffff
      btnBg: 'rgb(31, 136, 61)', // #1f883d
      btnFg: 'rgb(255, 255, 255)', // #ffffff
      tlHeadBg: 'rgb(246, 248, 250)', // #f6f8fa
    },
    dark: {
      bg: 'rgb(14, 17, 22)', // #0e1116
      panelBg: 'rgb(16, 21, 28)', // #10151c
      cardBg: 'rgb(22, 27, 34)', // #161b22
      btnBg: 'rgb(35, 134, 54)', // #238636
      btnFg: 'rgb(255, 255, 255)', // #ffffff
      tlHeadBg: 'rgb(16, 21, 28)', // #10151c
    },
  },
  'warm-paper': {
    light: {
      bg: 'rgb(253, 250, 243)', // #fdfaf3
      panelBg: 'rgb(243, 237, 224)', // #f3ede0
      cardBg: 'rgb(255, 253, 248)', // #fffdf8
      btnBg: 'rgb(45, 106, 79)', // #2d6a4f
      btnFg: 'rgb(255, 255, 255)', // #ffffff
      tlHeadBg: 'rgb(243, 237, 224)', // #f3ede0
    },
    dark: {
      bg: 'rgb(28, 24, 20)', // #1c1814
      panelBg: 'rgb(22, 19, 15)', // #16130f
      cardBg: 'rgb(37, 32, 26)', // #25201a
      btnBg: 'rgb(47, 111, 82)', // #2f6f52
      btnFg: 'rgb(247, 243, 235)', // #f7f3eb
      tlHeadBg: 'rgb(22, 19, 15)', // #16130f
    },
  },
  'clean-slate': {
    light: {
      bg: 'rgb(246, 248, 250)', // #f6f8fa
      panelBg: 'rgb(246, 248, 250)', // #f6f8fa
      cardBg: 'rgb(255, 255, 255)', // #ffffff
      btnBg: 'rgb(9, 105, 218)', // #0969da
      btnFg: 'rgb(255, 255, 255)', // #ffffff
      tlHeadBg: 'rgb(255, 255, 255)', // #ffffff
    },
    dark: {
      bg: 'rgb(13, 17, 23)', // #0d1117
      panelBg: 'rgb(13, 17, 23)', // #0d1117
      cardBg: 'rgb(22, 27, 34)', // #161b22
      btnBg: 'rgb(31, 111, 235)', // #1f6feb
      btnFg: 'rgb(255, 255, 255)', // #ffffff
      tlHeadBg: 'rgb(22, 27, 34)', // #161b22
    },
  },
};

test.use({ serviceWorkers: 'block' });

function maybeScreenshotPath(name) {
  if (!SCREENSHOT_DIR) return null;
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
  return path.join(SCREENSHOT_DIR, name);
}

async function readRootColors(page) {
  return page.evaluate(() => {
    const probe = document.createElement('div');
    probe.style.display = 'none';
    probe.style.backgroundColor = 'var(--bg)';
    probe.style.color = 'var(--btn-fg)';
    probe.style.borderTopColor = 'var(--panel-bg)';
    probe.style.borderRightColor = 'var(--card-bg)';
    probe.style.borderBottomColor = 'var(--btn-bg)';
    document.body.appendChild(probe);
    const cs = getComputedStyle(probe);
    const out = {
      bg: cs.backgroundColor,
      panelBg: cs.borderTopColor,
      cardBg: cs.borderRightColor,
      btnBg: cs.borderBottomColor,
      btnFg: cs.color,
      datasetTheme: document.documentElement.dataset.theme || '',
      datasetUiTheme: document.documentElement.dataset.uiTheme || '',
      overrideHref: document.getElementById('claire-ui-theme-link')?.getAttribute('href') || '',
      metaColorScheme: document.querySelector('meta[name="color-scheme"]')?.getAttribute('content') || '',
    };
    probe.remove();
    return out;
  });
}

async function toggleThemeViaMenu(page) {
  await page.locator('#hamburger-btn').click();
  const btn = page.locator('#pop-hamburger-menu #themebtn');
  await expect(btn).toBeVisible();
  await btn.click();
  await page.keyboard.press('Escape');
}

async function openOwnerHome(page, colorScheme) {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.emulateMedia({ colorScheme });
  await page.addInitScript((scheme) => {
    window.localStorage.setItem('claireTheme', scheme);
  }, colorScheme);
  await authenticateWithCookie(page, OWNER_TOKEN, '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
  await expect(page.locator('#homewrap')).toBeVisible();
  await expect.poll(() => page.evaluate(() => document.documentElement.dataset.theme || '')).toBe(colorScheme);
  await expect.poll(() => page.evaluate(() => document.querySelector('meta[name="color-scheme"]')?.getAttribute('content') || '')).toBe(colorScheme);
}

function overrideHrefPattern(themeId) {
  return themeId === 'default' ? /^$/ : new RegExp(`^/static/css/themes/${themeId}\\.css(?:\\?v=[0-9a-f]+)?$`);
}

async function checkHomePalette(page, themeId, mode) {
  const exp = PALETTES[themeId][mode];

  const rootColors = await readRootColors(page);
  expect(rootColors.datasetUiTheme, `${themeId} ${mode} data-ui-theme`).toBe(themeId);
  expect(rootColors.overrideHref, `${themeId} ${mode} override stylesheet href`).toMatch(overrideHrefPattern(themeId));
  expect(rootColors.bg, `${themeId} ${mode} --bg`).toBe(exp.bg);
  expect(rootColors.panelBg, `${themeId} ${mode} --panel-bg`).toBe(exp.panelBg);
  expect(rootColors.cardBg, `${themeId} ${mode} --card-bg`).toBe(exp.cardBg);
  expect(rootColors.btnBg, `${themeId} ${mode} --btn-bg`).toBe(exp.btnBg);
  expect(rootColors.btnFg, `${themeId} ${mode} --btn-fg`).toBe(exp.btnFg);
  expect(rootColors.datasetTheme, `${themeId} ${mode} data-theme`).toBe(mode);
  expect(rootColors.metaColorScheme, `${themeId} ${mode} meta color-scheme`).toBe(mode);

  const homeBg = await page.locator('#homewrap').evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(homeBg, `${themeId} ${mode} #homewrap background`).toBe(exp.panelBg);

  const profileCard = page.locator('.uh-profile-card').first();
  if (await profileCard.count()) {
    const profileBg = await profileCard.evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(profileBg, `${themeId} ${mode} .uh-profile-card background`).toBe(exp.cardBg);
  }

  const newNoteBtn = page.locator('#uh-new-note-btn');
  await expect(newNoteBtn).toBeVisible();
  await expect.poll(() => newNoteBtn.evaluate((el) => getComputedStyle(el).backgroundColor), { message: `${themeId} ${mode} .uh-btn.pri background` }).toBe(exp.btnBg);
  await expect.poll(() => newNoteBtn.evaluate((el) => getComputedStyle(el).color), { message: `${themeId} ${mode} .uh-btn.pri color` }).toBe(exp.btnFg);

  const tlHead = page.locator('.uh-tl-head').first();
  await expect(tlHead).toBeVisible();
  const headBg = await tlHead.evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(headBg, `${themeId} ${mode} .uh-tl-head background`).toBe(exp.tlHeadBg);

  if (themeId === 'clean-slate') {
    const healthGrid = page.locator('.uh-health-grid').first();
    if (await healthGrid.count()) {
      const hgBg = await healthGrid.evaluate((el) => getComputedStyle(el).backgroundColor);
      expect(hgBg, `${themeId} ${mode} .uh-health-grid transparent background`).toBe('rgba(0, 0, 0, 0)');
    }
  }
}

async function verifyAnonymousLoginTheme(browser, expectedThemeId) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  const errors = watchErrors(page);
  try {
    await page.emulateMedia({ colorScheme: 'light' });
    await page.goto('/login', { waitUntil: 'load' });
    await expect(page.locator('link[rel="stylesheet"][href="/static/css/theme.css"]')).toHaveCount(1);

    const checkLogin = async (mode) => {
      const exp = PALETTES[expectedThemeId][mode];
      const colors = await readRootColors(page);
      expect(colors.datasetUiTheme, `/login ${expectedThemeId} ${mode} data-ui-theme`).toBe(expectedThemeId);
      expect(colors.overrideHref, `/login ${expectedThemeId} ${mode} override href`).toMatch(overrideHrefPattern(expectedThemeId));
      expect(colors.bg, `/login ${expectedThemeId} ${mode} --bg`).toBe(exp.bg);
      expect(colors.panelBg, `/login ${expectedThemeId} ${mode} --panel-bg`).toBe(exp.panelBg);
      expect(colors.btnBg, `/login ${expectedThemeId} ${mode} --btn-bg`).toBe(exp.btnBg);
      const bodyBg = await page.locator('body').evaluate((el) => getComputedStyle(el).backgroundColor);
      expect(bodyBg, `/login ${expectedThemeId} ${mode} body background`).toBe(exp.panelBg);
    };

    await checkLogin('light');
    await page.emulateMedia({ colorScheme: 'dark' });
    await checkLogin('dark');
    expect(errors, `console/page errors on anonymous /login (${expectedThemeId})`).toEqual([]);
  } finally {
    await ctx.close();
  }
}

test('Admin sets server default UI theme to warm-paper via /admin/server', async ({ page, browser }) => {
  const errors = watchErrors(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.emulateMedia({ colorScheme: 'light' });
  await page.addInitScript(() => {
    window.localStorage.setItem('claireTheme', 'light');
  });

  await authenticateWithCookie(page, OWNER_TOKEN, '/admin/server');
  const card = page.locator('#server-ui-theme');
  await expect(card).toBeVisible();
  const select = card.locator('[data-ui-theme-select]');
  const desc = card.locator('[data-ui-theme-desc]');
  const saveBtn = card.locator('[data-ui-theme-save]');
  const result = card.locator('[data-ui-theme-result]');
  await expect(select).toBeVisible();
  await expect(desc).toBeVisible();
  await expect(saveBtn).toBeVisible();

  await select.selectOption('warm-paper');
  await expect(desc).toContainText('paper');
  await saveBtn.click();
  await expect(result).toHaveAttribute('data-state', 'ok');
  await expect.poll(() => page.evaluate(() => document.documentElement.dataset.uiTheme || '')).toBe('warm-paper');
  await expect(page.locator('#claire-ui-theme-link')).toHaveAttribute('href', overrideHrefPattern('warm-paper'));
  await expectNoRawKeys(page, '#server-ui-theme');

  await card.scrollIntoViewIfNeeded();
  const adminShot = maybeScreenshotPath('admin-server-ui-theme.png');
  if (adminShot) {
    await page.waitForTimeout(300);
    await page.screenshot({ path: adminShot, fullPage: false });
  }

  // Verify User Home in both light and dark modes.
  await openOwnerHome(page, 'light');
  await checkHomePalette(page, 'warm-paper', 'light');
  const homeShot = maybeScreenshotPath('home-warm-paper-light.png');
  if (homeShot) {
    await page.waitForTimeout(250);
    await page.screenshot({ path: homeShot, fullPage: false });
  }

  await toggleThemeViaMenu(page);
  await expect.poll(() => page.evaluate(() => document.documentElement.dataset.theme || '')).toBe('dark');
  await checkHomePalette(page, 'warm-paper', 'dark');

  // Verify anonymous /login receives warm-paper with zero cookies.
  await verifyAnonymousLoginTheme(browser, 'warm-paper');

  // Verify /@e2eadmin/graph receives warm-paper tokens in light and dark modes.
  await page.emulateMedia({ colorScheme: 'light' });
  await page.evaluate(() => {
    window.localStorage.setItem('claireTheme', 'light');
  });
  await page.goto('/@e2eadmin/graph', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#mynetwork, canvas, #homewrap, body').first()).toBeVisible();
  await expect.poll(() => page.evaluate(() => document.documentElement.dataset.theme || '')).toBe('light');

  const graphLight = await readRootColors(page);
  expect(graphLight.datasetUiTheme, '/@e2eadmin/graph light data-ui-theme').toBe('warm-paper');
  expect(graphLight.overrideHref, '/@e2eadmin/graph light override href').toMatch(overrideHrefPattern('warm-paper'));
  expect(graphLight.bg, '/@e2eadmin/graph light --bg').toBe(PALETTES['warm-paper'].light.bg);
  expect(graphLight.panelBg, '/@e2eadmin/graph light --panel-bg').toBe(PALETTES['warm-paper'].light.panelBg);
  expect(graphLight.btnBg, '/@e2eadmin/graph light --btn-bg').toBe(PALETTES['warm-paper'].light.btnBg);

  if (await page.locator('#hamburger-btn').count()) {
    await toggleThemeViaMenu(page);
    await expect.poll(() => page.evaluate(() => document.documentElement.dataset.theme || '')).toBe('dark');
  } else {
    await page.emulateMedia({ colorScheme: 'dark' });
    await page.evaluate(() => {
      document.documentElement.dataset.theme = 'dark';
    });
  }
  const graphDark = await readRootColors(page);
  expect(graphDark.bg, '/@e2eadmin/graph dark --bg').toBe(PALETTES['warm-paper'].dark.bg);
  expect(graphDark.panelBg, '/@e2eadmin/graph dark --panel-bg').toBe(PALETTES['warm-paper'].dark.panelBg);
  expect(graphDark.btnBg, '/@e2eadmin/graph dark --btn-bg').toBe(PALETTES['warm-paper'].dark.btnBg);

  expect(errors, 'console/page errors in Test 1').toEqual([]);
});

test('User overrides personal UI theme to clean-slate via /account/profile', async ({ page, browser }) => {
  const errors = watchErrors(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.emulateMedia({ colorScheme: 'light' });
  await page.addInitScript(() => {
    window.localStorage.setItem('claireTheme', 'light');
  });

  await authenticateWithCookie(page, OWNER_TOKEN, '/account/profile');
  const card = page.locator('#settings-ui-theme');
  await expect(card).toBeVisible();
  const follow = card.locator('[data-ui-theme-follow]');
  const picker = card.locator('[data-ui-theme-picker]');
  const select = card.locator('[data-ui-theme-select]');
  const saveBtn = card.locator('[data-ui-theme-save]');
  const result = card.locator('[data-ui-theme-result]');

  await expect(follow).toBeChecked();
  await expect(picker).toBeHidden();

  await follow.uncheck();
  await expect(picker).toBeVisible();
  await select.selectOption('clean-slate');
  await saveBtn.click();
  await expect(result).toHaveAttribute('data-state', 'ok');
  await expect.poll(() => page.evaluate(() => document.documentElement.dataset.uiTheme || '')).toBe('clean-slate');
  await expect(page.locator('#claire-ui-theme-link')).toHaveAttribute('href', overrideHrefPattern('clean-slate'));
  await expectNoRawKeys(page, '#settings-ui-theme');

  await card.scrollIntoViewIfNeeded();
  const profileShot = maybeScreenshotPath('account-profile-ui-theme.png');
  if (profileShot) {
    await page.waitForTimeout(300);
    await page.screenshot({ path: profileShot, fullPage: false });
  }

  // Verify User Home renders with Clean Slate palette in light and dark modes.
  await openOwnerHome(page, 'light');
  await checkHomePalette(page, 'clean-slate', 'light');
  const homeShot = maybeScreenshotPath('home-clean-slate-light.png');
  if (homeShot) {
    await page.waitForTimeout(250);
    await page.screenshot({ path: homeShot, fullPage: false });
  }

  await toggleThemeViaMenu(page);
  await expect.poll(() => page.evaluate(() => document.documentElement.dataset.theme || '')).toBe('dark');
  await checkHomePalette(page, 'clean-slate', 'dark');

  // Anonymous /login MUST still follow the server default (warm-paper).
  await verifyAnonymousLoginTheme(browser, 'warm-paper');

  expect(errors, 'console/page errors in Test 2').toEqual([]);
});

test('User follows server default again and admin resets server default to default', async ({ page }) => {
  const errors = watchErrors(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.emulateMedia({ colorScheme: 'light' });
  await page.addInitScript(() => {
    window.localStorage.setItem('claireTheme', 'light');
  });

  // Follow server default again on /account/profile.
  await authenticateWithCookie(page, OWNER_TOKEN, '/account/profile');
  const profileCard = page.locator('#settings-ui-theme');
  await expect(profileCard).toBeVisible();
  const follow = profileCard.locator('[data-ui-theme-follow]');
  await expect(follow).not.toBeChecked();
  await follow.check();
  await expect(profileCard.locator('[data-ui-theme-picker]')).toBeHidden();
  await profileCard.locator('[data-ui-theme-save]').click();
  await expect(profileCard.locator('[data-ui-theme-result]')).toHaveAttribute('data-state', 'ok');
  await expect.poll(() => page.evaluate(() => document.documentElement.dataset.uiTheme || '')).toBe('warm-paper');
  await expectNoRawKeys(page, '#settings-ui-theme');

  // User Home returns to warm-paper.
  await openOwnerHome(page, 'light');
  await checkHomePalette(page, 'warm-paper', 'light');

  // Reset server default to default on /admin/server.
  await page.goto('/admin/server', { waitUntil: 'domcontentloaded' });
  const serverCard = page.locator('#server-ui-theme');
  await expect(serverCard).toBeVisible();
  await serverCard.locator('[data-ui-theme-select]').selectOption('default');
  await serverCard.locator('[data-ui-theme-save]').click();
  await expect(serverCard.locator('[data-ui-theme-result]')).toHaveAttribute('data-state', 'ok');
  await expect.poll(() => page.evaluate(() => document.documentElement.dataset.uiTheme || '')).toBe('default');
  await expect(page.locator('#claire-ui-theme-link')).toHaveCount(0);
  await expectNoRawKeys(page, '#server-ui-theme');

  // User Home returns to default palette and #themebtn syncs data-theme + meta color-scheme.
  await openOwnerHome(page, 'light');
  await checkHomePalette(page, 'default', 'light');

  await toggleThemeViaMenu(page);
  await expect.poll(() => page.evaluate(() => document.documentElement.dataset.theme || '')).toBe('dark');
  await expect.poll(() => page.evaluate(() => document.querySelector('meta[name="color-scheme"]')?.getAttribute('content') || '')).toBe('dark');
  await checkHomePalette(page, 'default', 'dark');

  await toggleThemeViaMenu(page);
  await expect.poll(() => page.evaluate(() => document.documentElement.dataset.theme || '')).toBe('light');
  await expect.poll(() => page.evaluate(() => document.querySelector('meta[name="color-scheme"]')?.getAttribute('content') || '')).toBe('light');

  expect(errors, 'console/page errors in Test 3').toEqual([]);
});

test('Base theme.css serves 200 with ETag/304 and no override marker; warm-paper.css serves 200', async ({ request }) => {
  const res = await request.get('/static/css/theme.css');
  expect(res.status()).toBe(200);
  const etag = res.headers()['etag'];
  expect(etag, 'theme.css ETag header').toBeTruthy();
  expect(res.headers()['cache-control'] || '').toContain('must-revalidate');

  const css = await res.text();
  expect(css).toContain('--panel-bg');
  expect(css).toContain('--btn-bg');
  expect(css).not.toContain('Active UI Theme:');

  const notModified = await request.get('/static/css/theme.css', {
    headers: { 'If-None-Match': etag },
  });
  expect(notModified.status()).toBe(304);

  const warmRes = await request.get('/static/css/themes/warm-paper.css');
  expect(warmRes.status()).toBe(200);
  const warmCss = await warmRes.text();
  expect(warmCss).toContain('--panel-bg: #f3ede0');
});

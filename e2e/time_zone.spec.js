// Times for people and the time zone of an account (TIME_AND_LOG_UNIFICATION_DESIGN.md Sections 3.6 and 3.7, units TL5 and TL6) against the real E2E server.
// The E2E server shares one database and each seeded token is a session of the administrator account. The tests run in order: the first two read a console time in two browser zones, the last one selects a zone and removes it at the end.
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });
test.describe.configure({ mode: 'serial' });

const seen = {};

// The first server-made time of /admin/accounts (the created time of the administrator account): its TR1 datetime, its text, and the text that Intl gives for the zone.
async function readConsoleTime(page, zone) {
  await page.goto('/admin/accounts', { waitUntil: 'domcontentloaded' });
  const time = page.locator('#console-section-body time[data-claire-time]').first();
  await expect(time).toHaveAttribute('datetime', /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/);
  // ClaireTime.upgrade replaced the TR1 text.
  await expect(time).not.toHaveText(/Z$/);
  return time.evaluate((el, z) => ({
    datetime: el.getAttribute('datetime'),
    text: el.textContent,
    expected: new Intl.DateTimeFormat(document.documentElement.lang, { dateStyle: 'medium', timeStyle: 'short', timeZone: z }).format(new Date(Date.parse(el.getAttribute('datetime')))),
  }), zone);
}

async function setAccountZone(page, body) {
  const r = await page.request.patch('/api/me', { data: body, headers: { Origin: new URL(page.url()).origin } });
  expect(r.ok()).toBeTruthy();
  return r.json();
}

test.describe('browser zone Asia/Seoul', () => {
  test.use({ timezoneId: 'Asia/Seoul' });
  test('a console time is the local time of Seoul', async ({ page }) => {
    const errors = watchErrors(page);
    await authenticateOwner(page, 'timezone01');
    await setAccountZone(page, { time_zone: null });
    seen.seoul = await readConsoleTime(page, 'Asia/Seoul');
    expect(seen.seoul.text).toBe(seen.seoul.expected);
    expect(errors).toEqual([]);
  });
});

test.describe('browser zone America/New_York', () => {
  test.use({ timezoneId: 'America/New_York' });
  test('the same instant has the same datetime and a different text', async ({ page }) => {
    const errors = watchErrors(page);
    await authenticateOwner(page, 'timezone02');
    seen.newYork = await readConsoleTime(page, 'America/New_York');
    expect(seen.newYork.text).toBe(seen.newYork.expected);
    expect(seen.newYork.datetime).toBe(seen.seoul.datetime);
    expect(seen.newYork.text).not.toBe(seen.seoul.text);
    expect(errors).toEqual([]);
  });

  test('the account gets the browser zone, then the person selects Asia/Seoul on the card', async ({ page }) => {
    const errors = watchErrors(page);
    // The sign-in page can report the zone of this browser itself; the test waits for that report (when there is one) before it sets a known start.
    const early = page.waitForResponse((r) => r.request().method() === 'PATCH' && new URL(r.url()).pathname === '/api/me', { timeout: 5000 }).catch(() => null);
    await authenticateOwner(page, 'timezone03');
    await early;
    try {
      // A known start: the reported zone is not the zone of this browser.
      await setAccountZone(page, { time_zone: null, time_zone_seen: 'Etc/UTC' });
      const report = page.waitForResponse((r) => r.request().method() === 'PATCH' && new URL(r.url()).pathname === '/api/me' && (r.request().postDataJSON() || {}).time_zone_seen === 'America/New_York');
      await page.goto('/account/profile', { waitUntil: 'domcontentloaded' });
      expect((await report).ok()).toBeTruthy();
      const me = await (await page.request.get('/api/me')).json();
      expect(me.time_zone_seen).toBe('America/New_York');
      expect(me.time_zone).toBeNull();
      expect(me.time_zone_effective).toBe('America/New_York');

      const card = page.locator('#settings-time-zone');
      const auto = card.locator('[data-time-zone-auto]');
      await expect(auto).toBeChecked();
      await expect(card.locator('[data-time-zone-current]')).toHaveText(/^America\/New_York \(UTC-0[45]:00\)$/);
      await expect(card.locator('[data-time-zone-picker]')).toBeHidden();
      await auto.uncheck();
      await expect(card.locator('[data-time-zone-picker]')).toBeVisible();
      await card.locator('[data-time-zone-search]').fill('seoul');
      await expect(card.locator('[data-time-zone-list] option')).toHaveText(['Asia/Seoul']);
      await expect(card.locator('[data-time-zone-list]')).toHaveValue('Asia/Seoul');
      await Promise.all([page.waitForNavigation(), card.locator('[data-time-zone-save]').click()]);
      await expect(page.locator('html')).toHaveAttribute('data-time-zone', 'Asia/Seoul');
      await expect(page.locator('#settings-time-zone [data-time-zone-auto]')).not.toBeChecked();
      await expect(page.locator('#settings-time-zone [data-time-zone-current]')).toHaveText('Asia/Seoul (UTC+09:00)');

      // A console time now shows the time of Seoul in this New York browser.
      const after = await readConsoleTime(page, 'Asia/Seoul');
      expect(after.text).toBe(after.expected);
      const newYorkText = await page.evaluate((iso) => new Intl.DateTimeFormat(document.documentElement.lang, { dateStyle: 'medium', timeStyle: 'short', timeZone: 'America/New_York' }).format(new Date(Date.parse(iso))), after.datetime);
      expect(after.text).not.toBe(newYorkText);
    } finally {
      const me = await setAccountZone(page, { time_zone: null });
      expect(me.time_zone).toBeNull();
    }
    expect(errors).toEqual([]);
  });
});

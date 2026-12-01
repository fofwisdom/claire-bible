// Log retention (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8 "Retention (TD13)", unit TL7b) against the real E2E server: the server administrator changes the value on the card #server-log-retention of /admin/server and the value stays after a reload; a value that is not a whole number of 0 or more gives the error; the run at the start of the api service removes a dated log file that is older than the value; another account does not see the card.
// e2e/seed_db.py makes the tokens, the member account, and the files of the log directory (CLAIRE_LOG_DIR of e2e/playwright.config.js).
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateOwner, authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

const ENDPOINT = '/api/admin/server/log-retention';
const LOG_DIR = path.join(__dirname, '..', 'data', 'e2e-logs', 'claire');

function utcDaysBefore(days) {
  const d = new Date(Date.now() - days * 86400000);
  return d.toISOString().slice(0, 10);
}

test('log retention: the administrator changes the value on the card, the value stays after a reload, and a wrong value gives the error', async ({ page }) => {
  const errors = watchErrors(page);
  await authenticateOwner(page, 'logretadm1');
  await page.goto('/admin/server', { waitUntil: 'domcontentloaded' });
  const card = page.locator('#server-log-retention');
  await expect(card).toBeVisible();
  const input = card.locator('input[name="log_retention_days"]');
  const save = card.locator('button[type="submit"]');
  const result = card.locator('[data-log-retention-result]');
  // The value of schema step v62, the text "0: no limit", the note about a smaller value, and the accent button.
  await expect(input).toHaveValue('92');
  await expect(card.locator('.console-field-hint')).toHaveText('0: 제한 없음');
  await expect(card).toContainText('값을 줄이면 다음 실행 때 더 오래된 파일이 지워집니다.');
  await expect(save).toHaveClass(/pref-btn-accent/);
  await expectNoRawKeys(page, '#server-log-retention');

  try {
    // A number that is not whole goes to the server and gets 400 invalid_log_retention_days.
    await input.fill('1.5');
    const badResponse = page.waitForResponse((r) => r.url().endsWith(ENDPOINT) && r.request().method() === 'PUT');
    await save.click();
    const bad = await badResponse;
    expect(bad.status()).toBe(400);
    expect((await bad.json()).error).toBe('invalid_log_retention_days');
    await expect(result).toHaveAttribute('data-state', 'error');
    await expect(result).toHaveText('0 이상의 정수를 입력하세요.');
    // A text gives the same error at the API.
    const text = await page.request.put(ENDPOINT, { data: { log_retention_days: 'abc' }, headers: { Origin: new URL(page.url()).origin } });
    expect(text.status()).toBe(400);
    expect((await text.json()).error).toBe('invalid_log_retention_days');

    await input.fill('30');
    const okResponse = page.waitForResponse((r) => r.url().endsWith(ENDPOINT) && r.request().method() === 'PUT');
    await save.click();
    expect((await okResponse).status()).toBe(200);
    await expect(result).toHaveAttribute('data-state', 'ok');
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator('#server-log-retention input[name="log_retention_days"]')).toHaveValue('30');
  } finally {
    const restore = await page.request.put(ENDPOINT, { data: { log_retention_days: 92 }, headers: { Origin: new URL(page.url()).origin } });
    expect(restore.ok()).toBeTruthy();
  }
  expect(errors).toEqual([]);
});

test('log retention: the run at the start of the api service removes the dated file that is older than the value and keeps the other files', async () => {
  test.skip(Boolean(process.env.CLAIRE_E2E_BASE_URL), 'The log directory of an external server is not on this host.');
  const old = path.join(LOG_DIR, `e2e-retention.log.${utcDaysBefore(200)}`);
  const recent = path.join(LOG_DIR, `e2e-retention.log.${utcDaysBefore(10)}`);
  const current = path.join(LOG_DIR, 'e2e-retention.log');
  await expect.poll(() => fs.existsSync(old)).toBe(false);
  expect(fs.existsSync(recent)).toBe(true);
  expect(fs.existsSync(current)).toBe(true);
});

test('log retention: another account does not see the card and cannot change the value', async ({ page }) => {
  await authenticateWithCookie(page, 'e2e-logretmem1-token-0123456789abc', '/account/profile');
  // The member is signed in: its own console page opens.
  await expect(page.locator('#console-section-body')).toBeVisible();
  const response = await page.goto('/admin/server', { waitUntil: 'domcontentloaded' });
  expect(response.status()).toBe(404);
  await expect(page.locator('#server-log-retention')).toHaveCount(0);
  const put = await page.request.put(ENDPOINT, { data: { log_retention_days: 1 }, headers: { Origin: new URL(page.url()).origin } });
  expect(put.status()).toBe(404);
});

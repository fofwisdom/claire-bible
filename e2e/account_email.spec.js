// Browser E2E tests for /account/profile email updates, /admin/accounts email edit & cutover banner, and step-up re-authentication.
const { execFileSync, spawn } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

const REPO_ROOT = path.resolve(__dirname, '..');
const SEED_SCRIPT = path.join(REPO_ROOT, 'e2e', 'seed_db.py');
const BOOTSTRAP_TOKEN = 'e2e-owner-token-0123456789abcdef';
const ADMIN_PASSWORD = 'e2e-account-email-pass-9876';

function resolvePython() {
  if (process.env.CLAIRE_E2E_PYTHON) return process.env.CLAIRE_E2E_PYTHON;
  const localVenv = path.join(REPO_ROOT, '.venv', 'bin', 'python');
  if (fs.existsSync(localVenv)) return localVenv;
  try {
    const commonDir = execFileSync('git', ['-C', REPO_ROOT, 'rev-parse', '--git-common-dir'], { encoding: 'utf8' }).trim();
    if (commonDir) {
      const mainRoot = path.resolve(REPO_ROOT, commonDir, '..');
      const mainVenv = path.join(mainRoot, '.venv', 'bin', 'python');
      if (fs.existsSync(mainVenv)) return mainVenv;
    }
  } catch {
    // Fall back to system python3 when git metadata is absent.
  }
  return 'python3';
}

const PYTHON = resolvePython();

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

let serverProc = null;
let serverEnv = null;
let tmpDir = null;
let origin = null;
const serverLogs = [];

async function startServer() {
  const port = await freePort();
  tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'claire-email-e2e-'));
  origin = `http://127.0.0.1:${port}`;
  serverEnv = {
    ...process.env,
    PYTHONPATH: process.env.PYTHONPATH ? `src:${process.env.PYTHONPATH}` : 'src',
    CLAIRE_DB_PATH: path.join(tmpDir, 'email_e2e.db'),
    CLAIRE_INJECT_PORT: String(port),
    CLAIRE_FQDN: `127.0.0.1:${port}`,
    CLAIRE_ENVIRONMENT: 'development',
    CLAIRE_ALLOW_INSECURE_HTTP: 'true',
    CLAIRE_SECRET_KEY: crypto.randomBytes(32).toString('hex'),
    CLAIRE_PLUGINS_DIR: path.join(tmpDir, 'e2e-plugins'),
    CLAIRE_IGNORE_DOTENV: '1',
  };
  execFileSync(PYTHON, [SEED_SCRIPT], { cwd: REPO_ROOT, env: serverEnv, stdio: 'pipe' });
  serverProc = spawn(PYTHON, ['-m', 'claire_bible.cli', 'serve-api'], {
    cwd: REPO_ROOT,
    env: serverEnv,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  for (const stream of [serverProc.stdout, serverProc.stderr]) {
    stream.on('data', (chunk) => {
      serverLogs.push(chunk.toString('utf8'));
      if (serverLogs.length > 200) serverLogs.shift();
    });
  }
  const deadline = Date.now() + 30_000;
  while (Date.now() < deadline) {
    if (serverProc.exitCode !== null) throw new Error(`Server exited (${serverProc.exitCode}):\n${serverLogs.join('')}`);
    const res = await fetch(`${origin}/health`).catch(() => null);
    if (res && res.status === 200) return;
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error(`Server failed to become ready:\n${serverLogs.join('')}`);
}

async function stopServer() {
  if (!serverProc || serverProc.exitCode !== null) return;
  const proc = serverProc;
  await new Promise((resolve) => {
    const timer = setTimeout(() => proc.kill('SIGKILL'), 5000);
    proc.once('exit', () => {
      clearTimeout(timer);
      resolve();
    });
    proc.kill('SIGTERM');
  });
}

function makeSessionsStale() {
  execFileSync(PYTHON, [SEED_SCRIPT, 'idp-console', 'old-sessions'], { cwd: REPO_ROOT, env: serverEnv, stdio: 'pipe' });
}

test.describe.serial('account and admin email management UI', () => {
  test.beforeAll(async () => {
    await startServer();
  });

  test.afterAll(async () => {
    await stopServer();
    if (tmpDir) fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  test('profile email update, admin email edit, cutover banner, and step-up reauth', async ({ browser }) => {
    test.setTimeout(90_000);
    const context = await browser.newContext({ baseURL: `${origin}/`, serviceWorkers: 'block', locale: 'ko-KR' });
    const page = await context.newPage();
    const errors = watchErrors(page);

    try {
      await authenticateWithCookie(page, BOOTSTRAP_TOKEN, '/', { origin });
      await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
      await page.goto('/account/profile', { waitUntil: 'domcontentloaded' });
      await expectNoRawKeys(page, '#console-main');

      const emailForm = page.locator('#settings-email');
      await expect(emailForm).toBeVisible();
      await expect(page.locator('[data-account-field="email"] [data-account-email-value]')).not.toHaveText('');

      // Invalid/reserved domain is rejected cleanly inline.
      await emailForm.locator('input[name="email"]').fill('invalid@example.com');
      const badRespPromise = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/me/email');
      await emailForm.locator('button[type="submit"]').click();
      expect((await badRespPromise).status()).toBe(400);
      await expect(emailForm.locator('[data-settings-result]')).toHaveAttribute('data-state', 'error');

      // Valid email normalizes and updates profile display + sync badge.
      await emailForm.locator('input[name="email"]').fill('Admin.Email@Claire.Test');
      const okRespPromise = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/me/email');
      await emailForm.locator('button[type="submit"]').click();
      expect((await okRespPromise).status()).toBe(200);
      await expect(emailForm.locator('[data-settings-result]')).toHaveAttribute('data-state', 'ok');
      await expect(page.locator('[data-account-field="email"] [data-account-email-value]')).toHaveText('admin.email@claire.test');
      await expect(page.locator('[data-account-field="email"] [data-account-email-sync]')).toHaveAttribute('data-account-email-sync', 'local');

      await page.reload({ waitUntil: 'domcontentloaded' });
      await expect(page.locator('[data-account-field="email"] [data-account-email-value]')).toHaveText('admin.email@claire.test');

      // /admin/accounts shows cutover banner and allows inline admin email update.
      await page.goto('/admin/accounts', { waitUntil: 'domcontentloaded' });
      await expectNoRawKeys(page, '#console-main');
      const cutoverBanner = page.locator('#admin-accounts-cutover-banner');
      await expect(cutoverBanner).toBeVisible();
      await expect(cutoverBanner).toHaveAttribute('data-cutover-pending', 'true');

      const adminEmailForm = page.locator('[data-admin-email-form]').first();
      await expect(adminEmailForm.locator('input[name="email"]')).toHaveValue('admin.email@claire.test');
      await adminEmailForm.locator('input[name="email"]').fill('admin.updated@claire.test');
      const adminSavePromise = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/admin/accounts/email');
      await adminEmailForm.locator('button[type="submit"]').click();
      expect((await adminSavePromise).status()).toBe(200);
      await expect(page.locator('[data-account-email] [data-account-email-text]').first()).toHaveText('admin.updated@claire.test');
      await expect(page.locator('#admin-accounts-result')).toHaveAttribute('data-state', 'ok');

      // Set a local password so step-up modal/dialog flows can be verified with a stale session.
      const setPwRes = await page.request.post(`${origin}/api/me/password`, {
        data: { new_password: ADMIN_PASSWORD },
        headers: { Origin: origin, 'Sec-Fetch-Site': 'same-origin' },
      });
      expect(setPwRes.status()).toBe(200);

      // Profile email step-up dialog flow.
      makeSessionsStale();
      await page.goto('/account/profile', { waitUntil: 'domcontentloaded' });
      await page.locator('#settings-email input[name="email"]').fill('admin.stepup@claire.test');
      const staleProfilePromise = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/me/email');
      await page.locator('#settings-email button[type="submit"]').click();
      expect((await staleProfilePromise).status()).toBe(401);

      const stepUpDialog = page.locator('dialog[data-step-up-dialog]');
      await expect(stepUpDialog).toBeVisible();
      await stepUpDialog.locator('input[name="password"]').fill(ADMIN_PASSWORD);
      const retryProfilePromise = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/me/email');
      await stepUpDialog.locator('[data-step-up-confirm]').click();
      expect((await retryProfilePromise).status()).toBe(200);
      await expect(page.locator('[data-account-field="email"] [data-account-email-value]')).toHaveText('admin.stepup@claire.test');

      // Admin accounts email step-up modal flow.
      makeSessionsStale();
      await page.goto('/admin/accounts', { waitUntil: 'domcontentloaded' });
      const staleAdminForm = page.locator('[data-admin-email-form]').first();
      await staleAdminForm.locator('input[name="email"]').fill('admin.final@claire.test');
      const staleAdminPromise = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/admin/accounts/email');
      await staleAdminForm.locator('button[type="submit"]').click();
      expect((await staleAdminPromise).status()).toBe(401);

      const reauthModal = page.locator('#console-reauth-modal');
      await expect(reauthModal).toBeVisible();
      await reauthModal.locator('#console-reauth-password').fill(ADMIN_PASSWORD);
      const retryAdminPromise = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/admin/accounts/email');
      await reauthModal.locator('button[type="submit"]').click();
      expect((await retryAdminPromise).status()).toBe(200);
      await expect(page.locator('[data-account-email] [data-account-email-text]').first()).toHaveText('admin.final@claire.test');

      expect(errors).toEqual([]);
    } finally {
      await context.close();
    }
  });
});

// Browser E2E test for OIDC-only direct /login redirect and Rauthy Passkey/MFA security UI.
const { execFileSync, spawn } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

const REPO_ROOT = path.resolve(__dirname, '..');
const SEED_SCRIPT = path.join(REPO_ROOT, 'e2e', 'seed_db.py');
const BOOTSTRAP_TOKEN = 'e2e-owner-token-0123456789abcdef';
const OPS_KEY_NAME = 'claire-ops';
const OPS_KEY_SECRET = 'e2e-ops-secret-0123456789';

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

let mockRauthyServer = null;
let mockRauthyOrigin = null;
let mockPasskeys = [];
let mockUserRoles = ['user'];
let mockPasswordPolicy = null;
let serverProc = null;
let serverEnv = null;
let tmpDir = null;
let origin = null;
const serverLogs = [];

async function startMockRauthy() {
  mockPasskeys = [
    { name: '1Password Mac', registered: 1700000000, last_used: 1700000500, user_verified: true },
  ];
  mockUserRoles = ['user'];
  mockRauthyServer = http.createServer((req, res) => {
    const url = new URL(req.url, mockRauthyOrigin);
    if (url.pathname === '/auth/v1/.well-known/openid-configuration' && req.method === 'GET') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        issuer: `${mockRauthyOrigin}/auth/v1`,
        authorization_endpoint: `${mockRauthyOrigin}/auth/v1/oidc/authorize`,
        token_endpoint: `${mockRauthyOrigin}/auth/v1/oidc/token`,
        jwks_uri: `${mockRauthyOrigin}/auth/v1/oidc/certs`,
        end_session_endpoint: `${mockRauthyOrigin}/auth/v1/oidc/logout`,
      }));
      return;
    }
    if (url.pathname === '/auth/v1/oidc/authorize' && req.method === 'GET') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end('<!doctype html><html><head><title>Rauthy Login</title></head><body><h1>Mock Rauthy Login</h1></body></html>');
      return;
    }
    if (req.headers.authorization !== `API-Key ${OPS_KEY_NAME}$${OPS_KEY_SECRET}`) {
      res.writeHead(401, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ error: 'unauthorized' }));
      return;
    }
    if (url.pathname === '/auth/v1/password_policy' && req.method === 'PUT') {
      const chunks = [];
      req.on('data', (chunk) => chunks.push(chunk));
      req.on('end', () => {
        mockPasswordPolicy = JSON.parse(Buffer.concat(chunks).toString('utf-8'));
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify(mockPasswordPolicy));
      });
      return;
    }
    if (url.pathname === '/auth/v1/users/rauthy-sub-1' && req.method === 'GET') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        id: 'rauthy-sub-1',
        email: 'admin@claire.test',
        given_name: 'Claire',
        family_name: 'Admin',
        language: 'en',
        roles: mockUserRoles,
        groups: ['user', 'claire-admins'],
        enabled: true,
        email_verified: true,
        webauthn_user_id: mockPasskeys.length > 0 ? 'wb-1' : null,
      }));
      return;
    }
    if (url.pathname === '/auth/v1/users/rauthy-sub-1' && req.method === 'PUT') {
      const chunks = [];
      req.on('data', (chunk) => chunks.push(chunk));
      req.on('end', () => {
        const body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf-8')) : {};
        if (Array.isArray(body.roles)) {
          mockUserRoles = body.roles.slice();
        }
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({
          id: 'rauthy-sub-1',
          email: body.email || 'admin@claire.test',
          given_name: body.given_name || 'Claire',
          family_name: body.family_name || 'Admin',
          language: body.language || 'en',
          roles: mockUserRoles,
          groups: Array.isArray(body.groups) ? body.groups : ['user', 'claire-admins'],
          enabled: true,
          email_verified: true,
        }));
      });
      return;
    }
    if (url.pathname === '/auth/v1/users/rauthy-sub-1/webauthn' && req.method === 'GET') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(mockPasskeys));
      return;
    }
    if (url.pathname.startsWith('/auth/v1/users/rauthy-sub-1/webauthn/') && req.method === 'DELETE') {
      const targetName = decodeURIComponent(url.pathname.slice('/auth/v1/users/rauthy-sub-1/webauthn/'.length));
      const next = mockPasskeys.filter((item) => item.name !== targetName);
      if (next.length === mockPasskeys.length) {
        res.writeHead(404, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: 'not_found' }));
        return;
      }
      mockPasskeys = next;
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ deleted: targetName }));
      return;
    }
    res.writeHead(404, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ error: 'not_found' }));
  });
  await new Promise((resolve) => mockRauthyServer.listen(0, '127.0.0.1', resolve));
  const { port } = mockRauthyServer.address();
  mockRauthyOrigin = `http://127.0.0.1:${port}`;
}

async function stopMockRauthy() {
  if (!mockRauthyServer) return;
  await new Promise((resolve) => mockRauthyServer.close(resolve));
  mockRauthyServer = null;
}

async function startServer() {
  const port = await freePort();
  tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'claire-rauthy-sec-e2e-'));
  origin = `http://127.0.0.1:${port}`;
  const issuer = `${mockRauthyOrigin}/auth/v1`;
  const cleanEnv = { ...process.env };
  for (const k of ['HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy']) {
    delete cleanEnv[k];
  }
  serverEnv = {
    ...cleanEnv,
    PYTHONPATH: process.env.PYTHONPATH ? `src:${process.env.PYTHONPATH}` : 'src',
    CB_DATA_DIR: tmpDir,
    CLAIRE_DB_PATH: path.join(tmpDir, 'claire.db'),
    CLAIRE_INJECT_PORT: String(port),
    CLAIRE_FQDN: `127.0.0.1:${port}`,
    CLAIRE_ENVIRONMENT: 'development',
    CLAIRE_ALLOW_INSECURE_HTTP: 'true',
    CLAIRE_SECRET_KEY: crypto.randomBytes(32).toString('hex'),
    CLAIRE_PLUGINS_DIR: path.join(tmpDir, 'e2e-plugins'),
    CLAIRE_AUTH_OIDC_ONLY: '1',
    CLAIRE_OAUTH_ISSUER: issuer,
    CLAIRE_RAUTHY_INTERNAL_URL: mockRauthyOrigin,
    CLAIRE_ADMIN_BOOTSTRAP_CLAIM: 'groups',
    CLAIRE_ADMIN_BOOTSTRAP_GROUP: 'claire-admins',
    CLAIRE_IGNORE_DOTENV: '1',
  };
  execFileSync(PYTHON, [SEED_SCRIPT], { cwd: REPO_ROOT, env: serverEnv, stdio: 'pipe' });

  const rauthyDir = path.join(tmpDir, 'auth', 'rauthy');
  fs.mkdirSync(rauthyDir, { recursive: true, mode: 0o700 });
  fs.writeFileSync(
    path.join(rauthyDir, 'admin_bootstrap.json'),
    JSON.stringify({
      api_key_name: OPS_KEY_NAME,
      api_key_secret: OPS_KEY_SECRET,
      pub_url: new URL(mockRauthyOrigin).host,
    }),
    { mode: 0o600 },
  );

  const seedRauthyScript = [
    'from pathlib import Path',
    'import os',
    'from claire.api.oidc import IdpProviderMeta',
    'from claire.store import auth_db',
    'data_dir = Path(os.environ["CB_DATA_DIR"])',
    'issuer = os.environ["CLAIRE_OAUTH_ISSUER"]',
    'auth_db.save_idp_providers(data_dir, [IdpProviderMeta(id="rauthy", type="oidc", display_name="Rauthy", client_id="claire", enabled=True, allow_signup=True, issuer=issuer, scopes=("openid", "email", "profile", "offline_access"), client_secret="mock-rauthy-secret", reauth_max_age=0, reauth_session="same")])',
    'conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))',
    'try:',
    '    auth_db.link_account_identity(conn, iss=issuer, sub="rauthy-sub-1", account_id=1, provider_id="rauthy", created_account=False)',
    '    auth_db.set_account_email(conn, 1, "admin@claire.test", source="cutover", rauthy_synced=True, allow_example_domains=True)',
    'finally:',
    '    conn.close()',
  ].join('\n');
  execFileSync(PYTHON, ['-c', seedRauthyScript], { cwd: REPO_ROOT, env: serverEnv, stdio: 'pipe' });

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

test.describe.serial('Rauthy direct login redirect and security authentication UI', () => {
  test.beforeAll(async () => {
    await startMockRauthy();
    await startServer();
  });

  test.afterAll(async () => {
    await stopServer();
    await stopMockRauthy();
    if (tmpDir) fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  test('direct /login redirect and /account/security Rauthy passkey management', async ({ browser }) => {
    test.setTimeout(90_000);
    const context = await browser.newContext({ baseURL: `${origin}/`, serviceWorkers: 'block', locale: 'ko-KR' });
    const page = await context.newPage();
    const errors = watchErrors(page);

    try {
      // 1. Direct /login skips intermediate "Rauthy로 계속하기" page and reaches Rauthy authorize endpoint.
      await page.goto('/login', { waitUntil: 'domcontentloaded' });
      await expect(page).toHaveURL(new RegExp(`^${mockRauthyOrigin.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}/auth/v1/oidc/authorize\\?`));
      await expect(page.locator('h1')).toHaveText('Mock Rauthy Login');

      // 2. Cancelled return renders /login?notice=idp_cancelled cleanly without redirecting in a loop.
      await page.goto('/login?notice=idp_cancelled', { waitUntil: 'domcontentloaded' });
      await expect(page).toHaveURL(`${origin}/login?notice=idp_cancelled`);
      await expect(page.locator('[data-login-notice="idp_cancelled"]')).toBeVisible();
      await expect(page.locator('a.idp-btn[href="/auth/oidc/rauthy/start"]')).toBeVisible();

      // 3. Authenticated user opens /account/security and manages Rauthy Passkey MFA security.
      await authenticateWithCookie(page, BOOTSTRAP_TOKEN, '/', { origin });
      await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
      await page.goto('/account/security', { waitUntil: 'domcontentloaded' });
      await expectNoRawKeys(page, '#console-main');

      const secCard = page.locator('#settings-rauthy-security');
      await expect(secCard).toBeVisible();
      const portalLink = secCard.locator('[data-rauthy-account-link]');
      await expect(portalLink).toHaveAttribute('href', `${mockRauthyOrigin}/auth/v1/account`);
      await expect(portalLink).toHaveAttribute('target', '_blank');

      await expect(secCard.locator('[data-rauthy-sec-field="mfa"] .pref-pill[data-tone="ok"]')).toBeVisible();
      await expect(secCard.locator('#rauthy-passkeys-tbody')).toContainText('1Password Mac');

      await secCard.locator('[data-rauthy-security-refresh]').click();
      await expect(secCard.locator('[data-settings-result]')).toHaveAttribute('data-state', 'ok');

      page.once('dialog', (dialog) => dialog.accept());
      await secCard.locator('[data-passkey-delete="1Password Mac"]').click();
      await expect(secCard.locator('[data-settings-result]')).toHaveAttribute('data-state', 'ok');
      await expect(secCard.locator('[data-passkey-delete]')).toHaveCount(0);
      await expect(secCard.locator('#rauthy-passkeys-tbody')).not.toContainText('1Password Mac');
      await expect(secCard.locator('[data-rauthy-sec-field="mfa"] .pref-pill[data-tone="neutral"]')).toBeVisible();

      expect(errors).toEqual([]);
    } finally {
      await context.close();
    }
  });

  test('/admin/idp Rauthy admin JIT gate opens, starts the sign-in at Rauthy, and revokes on close', async ({ browser }) => {
    test.setTimeout(90_000);
    const context = await browser.newContext({ baseURL: `${origin}/`, serviceWorkers: 'block', locale: 'ko-KR' });
    const page = await context.newPage();
    const errors = watchErrors(page);

    try {
      await authenticateWithCookie(page, BOOTSTRAP_TOKEN, '/', { origin });
      await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
      await page.goto('/admin/idp', { waitUntil: 'domcontentloaded' });
      await expectNoRawKeys(page, '#console-main');

      const gateCard = page.locator('#admin-rauthy-gate');
      await expect(gateCard).toBeVisible();
      await expect(gateCard.locator('[data-rauthy-gate-field="status"] .pref-pill[data-tone="neutral"]')).toBeVisible();
      await expect(page.locator('#admin-rauthy-gate-launch')).toBeHidden();
      await expect(page.locator('#admin-rauthy-gate-close')).toBeHidden();
      expect(mockUserRoles).not.toContain('rauthy_admin');

      const popupPromise = context.waitForEvent('page', { timeout: 5000 }).catch(() => null);
      await page.locator('#admin-rauthy-gate-open').click();
      await expect(page.locator('#admin-rauthy-gate-result')).toHaveAttribute('data-state', 'ok');
      const popup = await popupPromise;
      const escapedMock = mockRauthyOrigin.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      if (popup) {
        // The popup starts the sign-in at Rauthy (Rauthy copies the granted role into its session only at a sign-in). The callback of Claire then sends it to the gate handoff (covered with a real Rauthy in tests/test_rauthy_docker_e2e.py).
        await expect(popup).toHaveURL(new RegExp(`^${escapedMock}/auth/v1/oidc/authorize\\?.*client_id=claire.*&state=.+`));
        await popup.close().catch(() => {});
      }

      await expect(gateCard.locator('[data-rauthy-gate-field="status"] .pref-pill[data-tone="ok"]')).toBeVisible();
      const launchLink = page.locator('#admin-rauthy-gate-launch');
      await expect(launchLink).toBeVisible();
      await expect(launchLink).toHaveAttribute('href', `${mockRauthyOrigin}/auth/v1/admin`);
      await expect(page.locator('#admin-rauthy-gate-close')).toBeVisible();
      expect(mockUserRoles).toContain('rauthy_admin');

      const reloadResp = await page.reload({ waitUntil: 'domcontentloaded' });
      expect(reloadResp.status()).toBe(200);
      await expect(gateCard.locator('[data-rauthy-gate-field="status"] .pref-pill[data-tone="ok"]')).toBeVisible();
      await expect(launchLink).toBeVisible();
      await expect(launchLink).toHaveAttribute('href', `${mockRauthyOrigin}/auth/v1/admin`);
      await expect(page.locator('#admin-rauthy-gate-close')).toBeVisible();

      await page.locator('#admin-rauthy-gate-close').click();
      await expect(page.locator('#admin-rauthy-gate-result')).toHaveAttribute('data-state', 'ok');
      await expect(gateCard.locator('[data-rauthy-gate-field="status"] .pref-pill[data-tone="neutral"]')).toBeVisible();
      await expect(launchLink).toBeHidden();
      await expect(page.locator('#admin-rauthy-gate-close')).toBeHidden();
      expect(mockUserRoles).not.toContain('rauthy_admin');

      expect(errors).toEqual([]);
    } finally {
      await context.close();
    }
  });

  test('/admin/idp Rauthy password policy form shows the first-deployment default, saves a policy, and refuses a bad value', async ({ browser }) => {
    test.setTimeout(90_000);
    const context = await browser.newContext({ baseURL: `${origin}/`, serviceWorkers: 'block', locale: 'ko-KR' });
    const page = await context.newPage();
    const errors = watchErrors(page);

    try {
      await authenticateWithCookie(page, BOOTSTRAP_TOKEN, '/', { origin });
      await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
      await page.goto('/admin/idp', { waitUntil: 'domcontentloaded' });
      await expectNoRawKeys(page, '#console-main');

      // No record on this server: the form shows the first-deployment default and the notice.
      const form = page.locator('#admin-rauthy-password-policy');
      const result = page.locator('#admin-rauthy-password-policy-result');
      const field = (name) => form.locator(`input[name="${name}"]`);
      await expect(form).toBeVisible();
      await expect(page.locator('#admin-rauthy-password-policy-unrecorded')).toBeVisible();
      const defaults = { length_min: '12', length_max: '128', include_lower_case: '1', include_upper_case: '1', include_digits: '1', include_special: '1', not_recently_used: '2', valid_days: '0' };
      for (const [name, value] of Object.entries(defaults)) await expect(field(name)).toHaveValue(value);
      expect(mockPasswordPolicy).toBeNull();

      // A policy that no password can obey: Claire refuses it, and Rauthy gets no request.
      await field('length_max').fill('12');
      await field('include_digits').fill('20');
      await form.locator('button[type="submit"]').click();
      await expect(result).toHaveAttribute('data-state', 'error');
      await expect(result).toContainText('최대 길이');
      expect(mockPasswordPolicy).toBeNull();

      // The default button fills the form again; a save gives the policy to Rauthy. 0 switches a rule off.
      await page.locator('#admin-rauthy-password-policy-default').click();
      await expect(field('length_max')).toHaveValue('128');
      await field('length_min').fill('14');
      await field('include_upper_case').fill('2');
      await field('not_recently_used').fill('0');
      await field('valid_days').fill('90');
      await form.locator('button[type="submit"]').click();
      await expect(result).toHaveAttribute('data-state', 'ok');
      await expect(page.locator('#admin-rauthy-password-policy-unrecorded')).toBeHidden();
      expect(mockPasswordPolicy).toEqual({ length_min: 14, length_max: 128, include_lower_case: 1, include_upper_case: 2, include_digits: 1, include_special: 1, valid_days: 90, not_recently_used: null });

      // The saved policy shows after a reload.
      await page.reload({ waitUntil: 'domcontentloaded' });
      await expect(page.locator('#admin-rauthy-password-policy-unrecorded')).toBeHidden();
      await expect(field('length_min')).toHaveValue('14');
      await expect(field('include_upper_case')).toHaveValue('2');
      await expect(field('not_recently_used')).toHaveValue('0');
      await expect(field('valid_days')).toHaveValue('90');

      expect(errors).toEqual([]);
    } finally {
      await context.close();
    }
  });

  test('workspace logout form sends same-origin Origin and root page stays healthy', async ({ browser }) => {
    test.setTimeout(90_000);
    const context = await browser.newContext({ baseURL: `${origin}/`, serviceWorkers: 'block', locale: 'ko-KR' });
    const page = await context.newPage();
    const errors = watchErrors(page);

    try {
      await authenticateWithCookie(page, BOOTSTRAP_TOKEN, '/@e2eadmin/', { origin });
      await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');

      const rootResp = await page.goto('/', { waitUntil: 'domcontentloaded' });
      expect(rootResp.status()).toBe(200);

      const wsResp = await page.goto('/@e2eadmin/', { waitUntil: 'domcontentloaded' });
      expect(wsResp.status()).toBe(200);
      expect(wsResp.headers()['referrer-policy']).toBe('same-origin');

      await page.locator('#hamburger-btn').click();
      const logoutBtn = page.locator('#menu-logout-btn');
      await expect(logoutBtn).toBeVisible();

      const [logoutResp] = await Promise.all([
        page.waitForResponse((resp) => new URL(resp.url()).pathname === '/logout' && resp.request().method() === 'POST'),
        logoutBtn.click(),
      ]);
      expect(logoutResp.status()).toBe(303);
      expect(logoutResp.request().headers()['origin']).toBe(origin);

      // Following /logout -> /login -> plain-HTTP mock Rauthy in local E2E hits Chromium's `form-action 'self' https:` on redirect.
      const unexpectedErrors = errors.filter((msg) => !msg.includes('form-action'));
      expect(unexpectedErrors).toEqual([]);
    } finally {
      await context.close();
    }
  });
});

// E2E verification of built-in OAuth 2.1 grant listing and revocation on /account/mcp.
const { execFileSync, spawn } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, watchErrors, expectNoRawKeys } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

const REPO_ROOT = path.resolve(__dirname, '..');
function resolvePython() {
  if (process.env.CLAIRE_E2E_PYTHON) return process.env.CLAIRE_E2E_PYTHON;
  const localVenv = path.join(REPO_ROOT, '.venv', 'bin', 'python');
  if (fs.existsSync(localVenv)) return localVenv;
  try {
    const commonDir = execFileSync('git', ['-C', REPO_ROOT, 'rev-parse', '--git-common-dir'], { encoding: 'utf8' }).trim();
    if (commonDir) {
      const mainVenv = path.resolve(REPO_ROOT, commonDir, '..', '.venv', 'bin', 'python');
      if (fs.existsSync(mainVenv)) return mainVenv;
    }
  } catch {
    // Ignore git resolution errors.
  }
  return localVenv;
}
const PYTHON = resolvePython();
const SEED_SCRIPT = path.join(REPO_ROOT, 'e2e', 'seed_db.py');
const OWNER_TOKEN = 'e2e-owner-token-0123456789abcdef';
const TEST_CIMD_CLIENT_ID = 'https://claude.ai/oauth/client.json';

let serverProc = null;
let tmpDir = null;
let origin = null;
let dcrClientId = null;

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

async function startIsolatedServer() {
  const port = await freePort();
  tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'claire-mcp-grants-e2e-'));
  origin = `http://127.0.0.1:${port}`;
  const dbPath = path.join(tmpDir, 'mcp_grants.db');
  const env = {
    ...process.env,
    PYTHONPATH: process.env.PYTHONPATH ? `src:${process.env.PYTHONPATH}` : 'src',
    CLAIRE_DB_PATH: dbPath,
    CLAIRE_INJECT_PORT: String(port),
    CLAIRE_FQDN: `127.0.0.1:${port}`,
    CLAIRE_ENVIRONMENT: 'development',
    CLAIRE_ALLOW_INSECURE_HTTP: 'true',
    CLAIRE_SECRET_KEY: crypto.randomBytes(32).toString('hex'),
    CLAIRE_PLUGINS_DIR: path.join(tmpDir, 'e2e-plugins'),
  };
  execFileSync(PYTHON, [SEED_SCRIPT], { cwd: REPO_ROOT, env, stdio: 'pipe' });
  // Seed one CIMD write grant and one DCR readonly grant in claire.db.
  dcrClientId = execFileSync(
    PYTHON,
    [
      '-c',
      [
        'from claire.store import db',
        `c = db.connect(${JSON.stringify(dbPath)})`,
        `res = ${JSON.stringify(origin + '/mcp')}`,
        `db.create_oauth_token(c, ${JSON.stringify(TEST_CIMD_CLIENT_ID)}, scope='write', client_name='Claude Desktop', resource=res, account_id=1)`,
        `dcr = db.register_oauth_client(c, 'Local CLI', ['http://127.0.0.1:9999/cb'])`,
        `db.create_oauth_token(c, dcr['client_id'], scope='readonly', client_name='Local CLI', resource=res, account_id=1)`,
        'c.close()',
        "print(dcr['client_id'])",
      ].join('; '),
    ],
    { cwd: REPO_ROOT, env, encoding: 'utf8' },
  ).trim();
  const logs = [];
  serverProc = spawn(PYTHON, ['-m', 'claire_bible.cli', 'serve-api'], { cwd: REPO_ROOT, env, stdio: ['ignore', 'pipe', 'pipe'] });
  for (const stream of [serverProc.stdout, serverProc.stderr]) {
    stream.on('data', (chunk) => logs.push(chunk.toString('utf8')));
  }
  const deadline = Date.now() + 30_000;
  while (Date.now() < deadline) {
    if (serverProc.exitCode !== null) throw new Error(`Isolated server stopped (${serverProc.exitCode}):\n${logs.join('')}`);
    const res = await fetch(`${origin}/health`).catch(() => null);
    if (res && res.status === 200) return;
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error(`Isolated server did not start:\n${logs.join('')}`);
}

async function stopIsolatedServer() {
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

test.describe.serial('Built-in OAuth 2.1 grant management on /account/mcp', () => {
  test.beforeAll(async () => {
    test.setTimeout(60_000);
    await startIsolatedServer();
  });

  test.afterAll(async () => {
    await stopIsolatedServer();
    if (tmpDir) fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  test('renders OAuth grants card, revokes individual grant, and revokes all grants', async ({ browser }) => {
    const context = await browser.newContext({ baseURL: `${origin}/`, serviceWorkers: 'block', locale: 'en-US' });
    const page = await context.newPage();
    const errors = watchErrors(page);
    try {
      await authenticateWithCookie(page, OWNER_TOKEN, '/', { origin });
      await page.goto('/account/mcp', { waitUntil: 'domcontentloaded' });
      await expectNoRawKeys(page, '#console-main');

      const card = page.locator('#pref-mcp-grants-card');
      await expect(card).toBeVisible();
      // Console UI rule: no nested cards inside .console-subcard.
      expect(await card.locator('.console-subcard, .pref-card, .card').count()).toBe(0);

      const cimdRow = card.locator(`tr[data-oauth-client-id="${TEST_CIMD_CLIENT_ID}"]`);
      const dcrRow = card.locator(`tr[data-oauth-client-id="${dcrClientId}"]`);
      await expect(cimdRow).toBeVisible();
      await expect(cimdRow).toContainText('Claude Desktop');
      await expect(cimdRow).toContainText('write');
      await expect(cimdRow).toContainText(`${origin}/mcp`);
      await expect(dcrRow).toBeVisible();
      await expect(dcrRow).toContainText('Local CLI');
      await expect(dcrRow).toContainText('readonly');

      const revokeOnePromise = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/v1/me/oauth/grants' && r.request().method() === 'DELETE');
      await cimdRow.locator('[data-oauth-revoke-grant]').click();
      expect((await revokeOnePromise).status()).toBe(200);
      await expect(cimdRow).toHaveCount(0);
      await expect(dcrRow).toBeVisible();

      // Reload confirms persistence in SQLite.
      await page.reload({ waitUntil: 'domcontentloaded' });
      await expect(page.locator(`tr[data-oauth-client-id="${TEST_CIMD_CLIENT_ID}"]`)).toHaveCount(0);
      await expect(page.locator(`tr[data-oauth-client-id="${dcrClientId}"]`)).toBeVisible();

      const revokeAllBtn = page.locator('#pref-mcp-revoke-all');
      await expect(revokeAllBtn).toBeEnabled();
      const revokeAllPromise = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/v1/me/oauth/grants' && r.request().method() === 'DELETE');
      await revokeAllBtn.click();
      expect((await revokeAllPromise).status()).toBe(200);
      await expect(page.locator('#pref-mcp-grants-tbody tr[data-oauth-grant-row]')).toHaveCount(0);
      await expect(revokeAllBtn).toBeDisabled();

      await page.reload({ waitUntil: 'domcontentloaded' });
      await expect(page.locator('#pref-mcp-grants-tbody tr[data-oauth-grant-row]')).toHaveCount(0);
      expect(errors).toEqual([]);
    } finally {
      await context.close();
    }
  });

  test('clearing Allow write access on /oauth/authorize issues a readonly grant', async ({ browser }) => {
    const context = await browser.newContext({ baseURL: `${origin}/`, serviceWorkers: 'block', locale: 'en-US' });
    const page = await context.newPage();
    const errors = watchErrors(page);
    const redirectUri = `${origin}/health`;
    const verifier = 'e2e-cl6-verifier-1234567890-abcdefghijklmnopqrs';
    const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');
    try {
      const regRes = await context.request.post(`${origin}/oauth/register`, {
        data: { client_name: 'Chat Connector E2E', redirect_uris: [redirectUri] },
      });
      expect(regRes.status()).toBe(201);
      const clientId = (await regRes.json()).client_id;

      await authenticateWithCookie(page, OWNER_TOKEN, '/', { origin });
      const authUrl = `${origin}/oauth/authorize?response_type=code&client_id=${encodeURIComponent(clientId)}&redirect_uri=${encodeURIComponent(redirectUri)}&code_challenge=${encodeURIComponent(challenge)}&code_challenge_method=S256&scope=${encodeURIComponent('readonly write')}&state=e2ero`;
      await page.goto(authUrl, { waitUntil: 'domcontentloaded' });

      const checkbox = page.locator('input[type="checkbox"][name="grant_write"]');
      await expect(checkbox).toBeVisible();
      await expect(checkbox).toBeChecked();
      await checkbox.uncheck();
      await expect(checkbox).not.toBeChecked();

      await Promise.all([
        page.waitForURL((url) => url.href.startsWith(redirectUri)),
        page.locator('form button[type="submit"].primary').click(),
      ]);
      const code = new URL(page.url()).searchParams.get('code');
      expect(code).toBeTruthy();

      const tokRes = await context.request.post(`${origin}/oauth/token`, {
        form: { grant_type: 'authorization_code', code, client_id: clientId, redirect_uri: redirectUri, code_verifier: verifier },
      });
      expect(tokRes.status()).toBe(200);
      const tokJson = await tokRes.json();
      expect(tokJson.scope).toBe('readonly');

      await page.goto('/account/mcp', { waitUntil: 'domcontentloaded' });
      const row = page.locator(`tr[data-oauth-client-id="${clientId}"]`);
      await expect(row).toBeVisible();
      await expect(row).toContainText('Chat Connector E2E');
      await expect(row).toContainText('readonly');
      await expect(row).not.toContainText('write');
      await expect(page.locator('#pref-mcp-agent-guide li[data-step="1"]')).toHaveAttribute('data-ok', 'false');
      expect(errors).toEqual([]);
    } finally {
      await context.close();
    }
  });

  test('copying /login?tx= from an unauthenticated browser to a logged-in browser completes OAuth consent', async ({ browser }) => {
    const contextA = await browser.newContext({ baseURL: `${origin}/`, serviceWorkers: 'block', locale: 'en-US' });
    const contextB = await browser.newContext({ baseURL: `${origin}/`, serviceWorkers: 'block', locale: 'en-US' });
    const pageA = await contextA.newPage();
    const pageB = await contextB.newPage();
    const errorsA = watchErrors(pageA);
    const errorsB = watchErrors(pageB);
    const redirectUri = `${origin}/health`;
    const verifier = 'e2e-cross-browser-verifier-0123456789-abcdefghijklm';
    const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');
    try {
      const regRes = await contextA.request.post(`${origin}/oauth/register`, {
        data: { client_name: 'Cross Browser Desktop MCP', redirect_uris: [redirectUri] },
      });
      expect(regRes.status()).toBe(201);
      const clientId = (await regRes.json()).client_id;

      // Browser A is not logged in and receives the 303 redirect to /login?tx=<tx>.
      const authUrl = `${origin}/oauth/authorize?response_type=code&client_id=${encodeURIComponent(clientId)}&redirect_uri=${encodeURIComponent(redirectUri)}&code_challenge=${encodeURIComponent(challenge)}&code_challenge_method=S256&scope=${encodeURIComponent('readonly write')}&state=e2ecross`;
      await pageA.goto(authUrl, { waitUntil: 'domcontentloaded' });
      const copiedUrl = pageA.url();
      expect(new URL(copiedUrl).pathname).toBe('/login');
      expect(new URL(copiedUrl).searchParams.get('tx')).toBeTruthy();

      // Browser B is already logged in (fresh session) and has no oauth_tx cookie.
      await authenticateWithCookie(pageB, OWNER_TOKEN, '/', { origin });
      await pageB.goto(copiedUrl, { waitUntil: 'domcontentloaded' });

      // Browser B adopts the unbound tx and lands directly on the OAuth consent page.
      expect(new URL(pageB.url()).pathname).toBe('/oauth/authorize');
      await expect(pageB.locator('main')).toContainText('Cross Browser Desktop MCP');
      await expect(pageB.locator('input[type="checkbox"][name="grant_write"]')).toBeChecked();

      await Promise.all([
        pageB.waitForURL((url) => url.href.startsWith(redirectUri)),
        pageB.locator('form button[type="submit"].primary').click(),
      ]);
      const finalUrl = new URL(pageB.url());
      const code = finalUrl.searchParams.get('code');
      expect(code).toBeTruthy();
      expect(finalUrl.searchParams.get('state')).toBe('e2ecross');

      const tokRes = await contextA.request.post(`${origin}/oauth/token`, {
        form: { grant_type: 'authorization_code', code, client_id: clientId, redirect_uri: redirectUri, code_verifier: verifier },
      });
      expect(tokRes.status()).toBe(200);
      const tokJson = await tokRes.json();
      expect(tokJson.scope).toBe('readonly write');

      // Reloading the copied URL in Browser A after consumption reports invalid/expired.
      const consumedResp = await pageA.goto(copiedUrl, { waitUntil: 'domcontentloaded' });
      expect(consumedResp.status()).toBe(400);
      expect(errorsA).toEqual([]);
      expect(errorsB).toEqual([]);
    } finally {
      await contextA.close();
      await contextB.close();
    }
  });
});

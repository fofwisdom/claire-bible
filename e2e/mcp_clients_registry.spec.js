// E2E verification of Issue #1738 external MCP client approval and instant revocation on /account/mcp.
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
const PYTHON = process.env.CLAIRE_E2E_PYTHON || path.join(REPO_ROOT, '.venv', 'bin', 'python');
const SEED_SCRIPT = path.join(REPO_ROOT, 'e2e', 'seed_db.py');
const OWNER_TOKEN = 'e2e-owner-token-0123456789abcdef';
const TEST_CLIENT_ID = 'https://claude.ai/oauth/client.json';

let serverProc = null;
let tmpDir = null;
let origin = null;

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
  tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'claire-mcp-rs-e2e-'));
  origin = `http://127.0.0.1:${port}`;
  const dbPath = path.join(tmpDir, 'mcp_clients.db');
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
  // Seed one pending_write third-party MCP client directly in the isolated database.
  execFileSync(
    PYTHON,
    [
      '-c',
      `from claire.store import db, authorized_mcp_clients; c = db.connect(${JSON.stringify(dbPath)}); authorized_mcp_clients.record_or_check_client(c, account_id=1, client_id=${JSON.stringify(TEST_CLIENT_ID)}, display_name='Claude Desktop', requested_write=True, trusted_write=False); c.close()`,
    ],
    { cwd: REPO_ROOT, env, stdio: 'pipe' },
  );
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

test.describe.serial('Issue #1738 external MCP client registry on /account/mcp', () => {
  test.beforeAll(async () => {
    test.setTimeout(60_000);
    await startIsolatedServer();
  });

  test.afterAll(async () => {
    await stopIsolatedServer();
    if (tmpDir) fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  test('renders pending_write client, approves write scope, and revokes access immediately', async ({ browser }) => {
    const context = await browser.newContext({ baseURL: `${origin}/`, serviceWorkers: 'block', locale: 'en-US' });
    const page = await context.newPage();
    const errors = watchErrors(page);
    try {
      await authenticateWithCookie(page, OWNER_TOKEN, '/', { origin });
      await page.goto('/account/mcp', { waitUntil: 'domcontentloaded' });
      await expectNoRawKeys(page, '#console-main');

      const card = page.locator('#pref-mcp-rs-clients-card');
      await expect(card).toBeVisible();
      // Console UI rule: no nested cards inside .console-subcard.
      expect(await card.locator('.console-subcard, .pref-card, .card').count()).toBe(0);

      const row = card.locator(`tr[data-mcp-client-row="${TEST_CLIENT_ID}"]`);
      await expect(row).toBeVisible();
      await expect(row).toHaveAttribute('data-mcp-client-status', 'pending_write');
      await expect(row.locator('[data-mcp-client-scope]')).toContainText('readonly');

      const approvePromise = page.waitForResponse((r) => r.url().endsWith('/api/me/mcp/clients/approve') && r.request().method() === 'POST');
      await row.locator(`[data-mcp-client-approve="${TEST_CLIENT_ID}"]`).click();
      expect((await approvePromise).status()).toBe(200);
      await expect(row).toHaveAttribute('data-mcp-client-status', 'active');
      await expect(row.locator('[data-mcp-client-scope]')).toContainText('write');
      await expect(row.locator(`[data-mcp-client-approve="${TEST_CLIENT_ID}"]`)).toHaveCount(0);

      const revokePromise = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/me/mcp/clients' && r.request().method() === 'DELETE');
      await row.locator(`[data-mcp-client-revoke="${TEST_CLIENT_ID}"]`).click();
      expect((await revokePromise).status()).toBe(200);
      await expect(row).toHaveAttribute('data-mcp-client-status', 'revoked');
      await expect(row.locator('[data-mcp-client-scope]')).toContainText('readonly');

      // Reload confirms persistence in SQLite.
      await page.reload({ waitUntil: 'domcontentloaded' });
      await expect(page.locator(`tr[data-mcp-client-row="${TEST_CLIENT_ID}"]`)).toHaveAttribute('data-mcp-client-status', 'revoked');
      expect(errors).toEqual([]);
    } finally {
      await context.close();
    }
  });
});

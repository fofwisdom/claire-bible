// The console pages of the external IdP sign-in (EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md Sections 12.5 and 12.7) in a real browser: /admin/idp, the signup form /auth/oidc/signup, /account/security of an account that a trusted IdP entry manages, and the step-up through the IdP for an account with no password. It also covers the status check at the IdP (Section 8.2) as far as a browser sees it: the offline grant rule of a signup, and the status check card of /admin/idp.
// The status check itself runs on a scheduler (the first cycle is one minute after the start of the server) and has no route that starts it, thus the spec does not wait for a check.
// The spec runs its own server on its own data folder (the IdP entries and the network mode must not go into the data of the shared E2E server) and a mock OpenID Connect IdP (e2e/support/mock_oidc_idp.js). The accounts and the links come from the real flows through that IdP. e2e/seed_db.py writes only the network mode and the old authentication time of the sessions.
const { execFileSync, spawn } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, watchErrors, expectNoRawKeys } = require('./support/console_pages');
const { startMockIdp } = require('./support/mock_oidc_idp');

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
const BOOTSTRAP_TOKEN = 'e2e-owner-token-0123456789abcdef';
const SECRET = 'idp-console-secret-7f3a9c1e5b';
const IDP_NAME = 'Mock Campus SSO';
// The scopes of a new OpenID Connect entry in the add form. A signup needs `offline_access`.
const SCOPES = 'openid email profile offline_access';
const SCOPES_NOT_OFFLINE = 'openid email profile';
// The people of the mock IdP. The claim filter of the IdP entry accepts the group "claire-users": Bob is not in it.
const PEOPLE = {
  admin: { sub: 'sub-admin', email: 'admin@idp.test', name: 'Admin Mock', groups: ['claire-users'] },
  alice: { sub: 'sub-alice', email: 'alice@idp.test', name: 'Alice Mock', groups: ['claire-users'] },
  bob: { sub: 'sub-bob', email: 'bob@idp.test', name: 'Bob Mock', groups: ['guests'] },
};

let idp = null;
let serverProc = null;
let serverEnv = null;
let tmpDir = null;
let origin = null;
let adminState = null;
const serverLogs = [];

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

async function startServer() {
  const port = await freePort();
  tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'claire-idp-e2e-'));
  origin = `http://127.0.0.1:${port}`;
  serverEnv = { ...process.env, PYTHONPATH: process.env.PYTHONPATH ? `src:${process.env.PYTHONPATH}` : 'src', CLAIRE_DB_PATH: path.join(tmpDir, 'idp_console.db'), CLAIRE_INJECT_PORT: String(port), CLAIRE_FQDN: `127.0.0.1:${port}`, CLAIRE_ENVIRONMENT: 'development', CLAIRE_ALLOW_INSECURE_HTTP: 'true', CLAIRE_SECRET_KEY: crypto.randomBytes(32).toString('hex'), CLAIRE_PLUGINS_DIR: path.join(tmpDir, 'e2e-plugins') };
  execFileSync(PYTHON, [SEED_SCRIPT], { cwd: REPO_ROOT, env: serverEnv, stdio: 'pipe' });
  seedState('network-mode');
  serverProc = spawn(PYTHON, ['-m', 'claire_bible.cli', 'serve-api'], { cwd: REPO_ROOT, env: serverEnv, stdio: ['ignore', 'pipe', 'pipe'] });
  for (const stream of [serverProc.stdout, serverProc.stderr]) {
    stream.on('data', (chunk) => {
      serverLogs.push(chunk.toString('utf8'));
      if (serverLogs.length > 200) serverLogs.shift();
    });
  }
  const deadline = Date.now() + 30_000;
  while (Date.now() < deadline) {
    if (serverProc.exitCode !== null) throw new Error(`The server stopped (${serverProc.exitCode}):\n${serverLogs.join('')}`);
    const res = await fetch(`${origin}/health`).catch(() => null);
    if (res && res.status === 200) return;
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error(`The server did not start:\n${serverLogs.join('')}`);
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

// Write one state of the separate block of e2e/seed_db.py into the database of this spec: "network-mode" or "old-sessions".
function seedState(state) {
  execFileSync(PYTHON, [SEED_SCRIPT, 'idp-console', state], { cwd: REPO_ROOT, env: serverEnv, stdio: 'pipe' });
}

async function openPage(browser, storageState) {
  const context = await browser.newContext({ baseURL: origin + '/', serviceWorkers: 'block', locale: 'ko-KR', storageState });
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin });
  const page = await context.newPage();
  return { context, page, errors: watchErrors(page) };
}

async function expectOwner(page) {
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
}

// Do the action and give the answer of the next request with this method and path.
async function answerOf(page, method, pathname, action) {
  const answer = page.waitForResponse((r) => r.request().method() === method && new URL(r.url()).pathname === pathname);
  await action();
  return answer;
}

// Do an action of /admin/idp that sends a request with this method and path, and wait until the panel shows the result. After a save that passed, the panel reads the list and draws all its cards again; a mark on the old content tells when that is done. After a refused save, the panel keeps its content (the forms keep the typed values), so the mark stays and the helper removes it.
async function saveOf(page, method, pathname, action) {
  await page.locator('#admin-idp-host').evaluate((host) => host.firstElementChild.setAttribute('data-e2e-old', ''));
  const answer = await answerOf(page, method, pathname, action);
  if (answer.status() === 200) {
    await expect(page.locator('#admin-idp-host [data-e2e-old]')).toHaveCount(0);
  } else {
    await expect(page.locator('#admin-idp-host [data-e2e-old]')).toHaveCount(1);
    await page.locator('#admin-idp-host [data-e2e-old]').evaluate((node) => node.removeAttribute('data-e2e-old'));
  }
  return answer;
}

function entryCard(page, id) {
  return page.locator(`#admin-idp-host [data-idp-entry="${id}"]`);
}

// Fill the add form of /admin/idp and submit it. The answer is the answer of `PUT /api/admin/idp`.
async function addEntry(page, fields) {
  const form = page.locator('form[data-idp-add]');
  for (const [name, value] of Object.entries(fields)) {
    if (name === 'type' || name === 'reauth_session') await form.locator(`select[name="${name}"]`).selectOption(value);
    else await form.locator(`input[name="${name}"]`).fill(value);
  }
  return saveOf(page, 'PUT', '/api/admin/idp', () => form.locator('button[type="submit"]').click());
}

// Change one text field in the edit form of an entry card and submit it.
async function editEntry(page, id, field, value) {
  const card = entryCard(page, id);
  if (!(await card.locator('form[data-idp-edit-form]').isVisible())) await card.locator('details[data-idp-edit] > summary').click();
  await card.locator(`form[data-idp-edit-form] input[name="${field}"]`).fill(value);
  return saveOf(page, 'PUT', '/api/admin/idp', () => card.locator('form[data-idp-edit-form] button[type="submit"]').click());
}

// Change the display name in the edit form of an entry card and submit it.
function renameEntry(page, id, name) {
  return editEntry(page, id, 'display_name', name);
}

// The status check card of /admin/idp shows this number of accounts in the check, the notice "all is good", and no list of accounts.
async function expectStatusCheck(page, accounts) {
  const status = page.locator('#admin-idp-host [data-idp-status]');
  await expect(status).toHaveCount(1);
  await expect(status.locator('[data-idp-status-checked]')).toHaveText(String(accounts));
  await expect(status.locator('[data-idp-status-ok]')).toBeVisible();
  await expect(status.locator('[data-idp-status-list]')).toHaveCount(0);
}

// Click one status switch of an entry card. The answer is the answer of `PUT /api/admin/idp`.
function flipSwitch(page, id, name) {
  return saveOf(page, 'PUT', '/api/admin/idp', () => entryCard(page, id).locator(`input[data-idp-switch="${name}"]`).click());
}

async function storedEntry(context, id) {
  const res = await context.request.get('/api/admin/idp');
  expect(res.status()).toBe(200);
  const text = await res.text();
  return { text, entry: JSON.parse(text).providers.find((item) => item.id === id) };
}

// The step-up place of an account with no password: the IdP button is visible, each password part (`data-reauth-password`) is in the place and not visible, and the place shows no password field.
async function expectIdpStepUpOnly(scope, passwordParts) {
  await expect(scope.locator('[data-reauth-idp="mock"]')).toBeVisible();
  const parts = scope.locator('[data-reauth-password]');
  await expect(parts).toHaveCount(passwordParts);
  for (const part of await parts.all()) await expect(part).toBeHidden();
  await expect(scope.locator('input[type="password"]:visible')).toHaveCount(0);
}

// Click the IdP button of a step-up place: the page sends `POST /api/auth/reauth/oidc/mock/start` with its path, the IdP signs the person in again, and the same page shows the result one time.
async function stepUpThroughIdp(page, scope, pathname) {
  const before = idp.authorizations.length;
  const start = page.waitForRequest((r) => r.method() === 'POST' && new URL(r.url()).pathname === '/api/auth/reauth/oidc/mock/start');
  await scope.locator('[data-reauth-idp="mock"]').click();
  expect((await start).postDataJSON()).toEqual({ return_to: pathname });
  await expect(page.locator('#console-main [data-reauth-result="done"]')).toBeVisible();
  expect(new URL(page.url()).pathname + new URL(page.url()).search).toBe(pathname);
  // Claire asked the IdP for a new sign-in.
  expect(idp.authorizations.length).toBe(before + 1);
  expect(idp.authorizations[before]).toMatchObject({ prompt: 'login', max_age: '0' });
}

test.describe.serial('External IdP console pages', () => {
  test.beforeAll(async () => {
    test.setTimeout(90_000);
    idp = await startMockIdp(PEOPLE);
    await startServer();
  });

  test.afterAll(async () => {
    await stopServer();
    if (idp) await idp.close();
    if (tmpDir) fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  test('01. /admin/idp: add, edit, client secret, entry check, signup switches, claim filter, URLs, and removal', async ({ browser }) => {
    test.setTimeout(90_000);
    const { context, page, errors } = await openPage(browser);
    await authenticateWithCookie(page, BOOTSTRAP_TOKEN, '/@e2eadmin/', { origin });
    await expectOwner(page);
    await page.goto('/admin/idp', { waitUntil: 'domcontentloaded' });

    // The page has the add form, no entry, no prototype card, and no inline style in the client panel.
    await expect(page.locator('form[data-idp-add]')).toBeVisible();
    await expect(page.locator('#admin-idp-host [data-idp-empty]')).toBeVisible();
    await expect(page.locator('[data-prototype]')).toHaveCount(0);
    await expect(page.locator('#admin-idp-login-policy, #admin-idp-login-simulator')).toHaveCount(0);
    await expect(page.locator('#admin-idp-host [style]')).toHaveCount(0);
    await expectNoRawKeys(page, '#console-main');
    // Each parameter of the summary text has its value: the text shows no "{name}". A soft check, thus the steps after it also run.
    await expect.soft(page.locator('#admin-idp-summary')).not.toContainText(/\{[a-z_]+\}/, { timeout: 1000 });

    // An entry that the server refuses: the add form shows the error, and the server keeps no entry.
    // The step-up settings have no default: an OpenID Connect entry needs the two values, and the browser does not send the form without them.
    await expect(page.locator('form[data-idp-add] input[name="reauth_max_age"]')).toHaveValue('');
    await expect(page.locator('form[data-idp-add] select[name="reauth_session"]')).toHaveValue('');
    await expect(page.locator('form[data-idp-add] select[name="reauth_session"]')).toHaveAttribute('required', '');
    expect((await addEntry(page, { id: 'mock', display_name: 'Mock', issuer: 'ftp://idp.test', client_id: 'claire', reauth_max_age: '0', reauth_session: 'same' })).status()).toBe(400);
    await expect(page.locator('form[data-idp-add] [data-idp-result]')).toHaveAttribute('data-state', 'error');
    await expect(entryCard(page, 'mock')).toHaveCount(0);
    // The refused form keeps what the administrator typed.
    await expect(page.locator('form[data-idp-add] input[name="display_name"]')).toHaveValue('Mock');
    await expect(page.locator('form[data-idp-add] input[name="issuer"]')).toHaveValue('ftp://idp.test');

    // Add the entry of the mock IdP.
    // The form kept the step-up values of the refused try; only the issuer changes.
    expect((await addEntry(page, { id: 'mock', display_name: 'Mock', issuer: idp.issuer, client_id: 'claire' })).status()).toBe(200);
    const card = entryCard(page, 'mock');
    await expect(card.locator('[data-idp-result]')).toHaveAttribute('data-state', 'ok');
    await expect(card.locator('[data-idp-linked]')).toHaveText('0');
    await expect(page.locator('#admin-idp-host [data-idp-empty]')).toHaveCount(0);

    // The status check card: before a signup through the IdP, no account is in the check. Each parameter of its text has its value.
    await expectStatusCheck(page, 0);
    await expect(page.locator('#admin-idp-host [data-idp-status]')).not.toContainText(/\{[a-z_]+\}/);

    // The three URLs to copy into the IdP, each with a copy button.
    const urls = { callback: origin + '/auth/oidc/mock/callback', 'backchannel-logout': origin + '/auth/oidc/mock/backchannel-logout', 'post-logout-redirect': origin + '/login' };
    for (const [name, url] of Object.entries(urls)) {
      await expect(card.locator(`[data-idp-url="${name}"]`)).toHaveText(url);
      await expect(card.locator(`[data-idp-copy="${url}"]`)).toBeVisible();
    }
    await card.locator(`[data-idp-copy="${urls.callback}"]`).click();
    await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(urls.callback);

    // Edit: a new display name and the claim filter. The edit form has no field for the entry ID.
    await card.locator('details[data-idp-edit] > summary').click();
    const edit = card.locator('form[data-idp-edit-form]');
    await expect(edit.locator('input[name="id"]')).toHaveCount(0);
    // The entry got the scopes of the add form: `offline_access` is one of them.
    await expect(edit.locator('input[name="scopes"]')).toHaveValue(SCOPES);
    await edit.locator('input[name="signup_claim"]').fill('groups');
    await edit.locator('input[name="signup_claim_values"]').fill('claire-users, staff');
    expect((await renameEntry(page, 'mock', IDP_NAME)).status()).toBe(200);
    await expect(card.locator('[data-idp-result]')).toHaveAttribute('data-state', 'ok');
    await expect(card).toContainText(IDP_NAME);
    for (const part of ['groups', 'claire-users', 'staff']) await expect(card.locator('[data-idp-filter]')).toContainText(part);
    await expect(edit.locator('input[name="signup_claim"]')).toHaveValue('groups');
    await expect(edit.locator('input[name="signup_claim_values"]')).toHaveValue('claire-users, staff');

    // Client secret: write-only. After the save the value is not in the field, not in the page, and not in an answer of the server.
    const secretState = card.locator('[data-idp-secret-state]');
    const secretField = card.locator('form[data-idp-secret-form] input[name="client_secret"]');
    await expect(secretState).toHaveAttribute('data-idp-secret-state', 'missing');
    await expect(card.locator('[data-idp-secret-remove]')).toHaveCount(0);
    await secretField.fill(SECRET);
    const secretAnswer = await saveOf(page, 'PUT', '/api/admin/idp/mock/secret', () => card.locator('form[data-idp-secret-form] button[type="submit"]').click());
    expect(secretAnswer.status()).toBe(200);
    expect(await secretAnswer.text()).not.toContain(SECRET);
    await expect(secretState).toHaveAttribute('data-idp-secret-state', 'configured');
    const expectNoSecretInPage = async () => {
      await expect(secretField).toHaveValue('');
      expect(await page.content()).not.toContain(SECRET);
      expect(await page.locator('input, textarea').evaluateAll((els, secret) => els.some((el) => el.value.includes(secret)), SECRET)).toBe(false);
    };
    await expectNoSecretInPage();
    const withSecret = await storedEntry(context, 'mock');
    expect(withSecret.text).not.toContain(SECRET);
    expect(withSecret.entry.secret_configured).toBe(true);
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(secretState).toHaveAttribute('data-idp-secret-state', 'configured');
    await expectNoSecretInPage();

    // The entry check reads the discovery document and the keys of the IdP: all is good while the secret is set.
    await card.locator('[data-idp-check]').click();
    await expect(card.locator('[data-idp-check-result] [data-idp-check-state]')).toHaveAttribute('data-idp-check-state', 'good');
    await expect(card.locator('[data-idp-check-result]')).toContainText(idp.issuer + '/token');

    // Remove the secret.
    expect((await saveOf(page, 'DELETE', '/api/admin/idp/mock/secret', () => card.locator('[data-idp-secret-remove]').click())).status()).toBe(200);
    await expect(secretState).toHaveAttribute('data-idp-secret-state', 'missing');
    await expect(card.locator('[data-idp-secret-remove]')).toHaveCount(0);
    expect((await storedEntry(context, 'mock')).entry.secret_configured).toBe(false);

    // The signup switches. The trusted signup needs the signup with an invitation: it is disabled without it, and it goes off with it.
    const toggle = (name) => card.locator(`input[data-idp-switch="${name}"]`);
    // A new entry is off: the administrator turns it on after the secret and the check.
    await expect(toggle('enabled')).not.toBeChecked();
    expect((await flipSwitch(page, 'mock', 'enabled')).status()).toBe(200);
    await expect(toggle('enabled')).toBeChecked();
    await expect(toggle('allow_signup')).not.toBeChecked();
    await expect(toggle('trusted_signup')).toBeDisabled();
    for (const name of ['allow_signup', 'trusted_signup', 'allow_signup']) expect((await flipSwitch(page, 'mock', name)).status()).toBe(200);
    await expect(toggle('allow_signup')).not.toBeChecked();
    await expect(toggle('trusted_signup')).not.toBeChecked();
    await expect(toggle('trusted_signup')).toBeDisabled();
    for (const name of ['allow_signup', 'trusted_signup']) expect((await flipSwitch(page, 'mock', name)).status()).toBe(200);
    await expect(toggle('allow_signup')).toBeChecked();
    await expect(toggle('trusted_signup')).toBeChecked();
    expect((await storedEntry(context, 'mock')).entry).toMatchObject({ display_name: IDP_NAME, issuer: idp.issuer, enabled: true, allow_signup: true, trusted_signup: true, signup_claim: 'groups', signup_claim_values: ['claire-users', 'staff'], scopes: SCOPES.split(' ') });
    // The card tells the risks of this configuration as warnings: the entry is on and has no client secret now. A trusted signup with a filter has no "no filter" warning, and a signup with `offline_access` in the scopes has no "no offline access" warning.
    await expect(card.locator('[data-idp-warning="enabled_without_secret"]')).toBeVisible();
    await expect(card.locator('[data-idp-warning="trusted_no_filter"]')).toHaveCount(0);
    await expect(card.locator('[data-idp-warning="signup_without_offline_access"]')).toHaveCount(0);
    await expect(card.locator('[data-idp-reauth]')).toContainText('max_age=0');

    // A second OIDC entry with no linked account: the removal needs no confirmation.
    await expect(page.locator('form[data-idp-add] select[name="type"]')).toHaveValue('oidc');
    await expect(page.locator('form[data-idp-add] select[name="type"] option')).toHaveCount(1);
    await expect(page.locator('form[data-idp-add] input[name="reauth_max_age"]')).toBeEnabled();
    await expect(page.locator('form[data-idp-add] select[name="reauth_session"]')).toBeEnabled();
    expect((await addEntry(page, { id: 'spare', type: 'oidc', display_name: 'Spare', issuer: 'https://spare.idp.example', client_id: 'spare-client', reauth_max_age: '0', reauth_session: 'same' })).status()).toBe(200);
    const spare = entryCard(page, 'spare');
    await expect(spare).toBeVisible();
    await expect(spare.locator('[data-idp-check]')).toHaveCount(1);
    expect((await saveOf(page, 'PUT', '/api/admin/idp', () => spare.locator('[data-idp-remove]').click())).status()).toBe(200);
    await expect(spare).toHaveCount(0);
    await expect(page.locator('dialog[open]')).toHaveCount(0);
    await expect(card).toBeVisible();
    expect((await storedEntry(context, 'spare')).entry).toBeUndefined();

    await expectNoRawKeys(page, '#console-main');
    expect(errors).toEqual([]);
    adminState = await context.storageState();
    await context.close();
  });

  test('02. a save on /admin/idp with an old authentication opens the step-up dialog with the IdP button for an administrator with no password', async ({ browser }) => {
    const { context, page, errors } = await openPage(browser, adminState);

    // The administrator has no password. The administrator links the identity of the IdP on /account/security.
    idp.person = 'admin';
    await page.goto('/account/security', { waitUntil: 'domcontentloaded' });
    await page.locator('[data-identity-link="mock"]').click();
    await expect(page.locator('[data-identities-tbody] [data-identity-unlink="mock"]')).toBeVisible();
    await expect(page.locator('[data-identity-managed]')).toHaveCount(0);

    // With an old authentication, a save gets 401 and the shell dialog opens: the IdP button and no password field.
    seedState('old-sessions');
    await page.goto('/admin/idp', { waitUntil: 'domcontentloaded' });
    await expect(entryCard(page, 'mock').locator('[data-idp-linked]')).toHaveText('1');
    // The IdP did not make the account of the administrator: a link to an account that was there before is not in the status check.
    await expectStatusCheck(page, 0);
    const modal = page.locator('#console-reauth-modal');
    await expect(modal).toBeHidden();
    expect((await renameEntry(page, 'mock', IDP_NAME + ' 2')).status()).toBe(401);
    await expect(modal).toBeVisible();
    await expectIdpStepUpOnly(modal, 3);
    await expect(entryCard(page, 'mock')).not.toContainText(IDP_NAME + ' 2');

    // The IdP confirms the identity, and the page comes back. The same save then passes.
    await stepUpThroughIdp(page, modal, '/admin/idp');
    await expect(modal).toBeHidden();
    expect((await renameEntry(page, 'mock', IDP_NAME + ' 2')).status()).toBe(200);
    await expect(entryCard(page, 'mock')).toContainText(IDP_NAME + ' 2');
    expect((await renameEntry(page, 'mock', IDP_NAME)).status()).toBe(200);

    expect(errors).toEqual([]);
    // The next test changes the IdP entry as this administrator, with the authentication that the step-up made new.
    adminState = await context.storageState();
    await context.close();
  });

  test('03. the offline grant rule of a signup, trusted signup form, the status check card, /account/security of the managed account, and the step-up places of an account with no password', async ({ browser }) => {
    test.setTimeout(90_000);
    const { context, page, errors } = await openPage(browser);
    // The administrator has /admin/idp open in a second browser context.
    const admin = await openPage(browser, adminState);
    await admin.page.goto('/admin/idp', { waitUntil: 'domcontentloaded' });
    const adminCard = entryCard(admin.page, 'mock');
    const offlineWarning = adminCard.locator('[data-idp-warning="signup_without_offline_access"]');

    // The claim filter: the IdP signs Bob in, but Bob is not in the group, thus Bob gets no signup form.
    idp.person = 'bob';
    expect((await page.goto('/auth/oidc/mock/start', { waitUntil: 'domcontentloaded' })).status()).toBe(403);
    await expect(page.locator('[data-auth-message="invite_required"]')).toBeVisible();

    // The offline grant rule: the administrator removes `offline_access` from the scopes of the entry, and the card tells the risk.
    expect((await editEntry(admin.page, 'mock', 'scopes', SCOPES_NOT_OFFLINE)).status()).toBe(200);
    await expect(offlineWarning).toBeVisible();
    // Alice is in the group, but the IdP gives no offline grant for these scopes: Alice gets the failure page, not the signup form, and Claire makes no account.
    idp.person = 'alice';
    const attempt = idp.authorizations.length;
    expect((await page.goto('/auth/oidc/mock/start', { waitUntil: 'domcontentloaded' })).status()).toBe(403);
    expect(idp.authorizations.length).toBe(attempt + 1);
    expect(idp.authorizations[attempt].scope).toBe(SCOPES_NOT_OFFLINE);
    const noGrant = page.locator('[data-auth-message="offline_access_required"]');
    await expect(noGrant).toBeVisible();
    await expect(noGrant).not.toContainText('auth.idp.');
    await expect(page.locator('form[data-idp-signup-form], [data-signup-identity]')).toHaveCount(0);
    expect(new URL(page.url()).pathname).toBe('/auth/oidc/mock/callback');
    // The browser of Alice has no session and no pending signup: the signup form address does not show the form.
    await page.goto('/auth/oidc/signup', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('form[data-idp-signup-form]')).toHaveCount(0);
    expect(await page.evaluate(() => window.claireDebug?.authScope ?? null)).not.toBe('owner');
    // The administrator sees no new link and no account in the check.
    await admin.page.reload({ waitUntil: 'domcontentloaded' });
    await expect(adminCard.locator('[data-idp-linked]')).toHaveText('1');
    await expectStatusCheck(admin.page, 0);
    // The administrator puts `offline_access` back: the warning goes away.
    expect((await editEntry(admin.page, 'mock', 'scopes', SCOPES)).status()).toBe(200);
    await expect(offlineWarning).toHaveCount(0);

    // With the offline grant, the first sign-in of Alice opens the signup form, which names the IdP entry and the identity.
    await page.goto('/auth/oidc/mock/start', { waitUntil: 'domcontentloaded' });
    await expect(page).toHaveURL(/\/auth\/oidc\/signup$/);
    const form = page.locator('form[data-idp-signup-form]');
    const identity = page.locator('[data-signup-identity]');
    for (const part of [IDP_NAME, PEOPLE.alice.email]) await expect(identity).toContainText(part);
    await expect(form.locator('#display_name')).toHaveValue(PEOPLE.alice.name);
    await expect(page.locator('ul.errors')).toHaveCount(0);

    // An error of a form field (the USERNAME of another account): the same form shows the error and keeps the typed values.
    await form.locator('#username').fill('e2eadmin');
    await form.locator('#display_name').fill('Alice Typed');
    expect((await answerOf(page, 'POST', '/auth/oidc/signup', () => form.locator('button[type="submit"]').click())).status()).toBe(400);
    await expect(page).toHaveURL(/\/auth\/oidc\/signup$/);
    await expect(page.locator('ul.errors[role="alert"] li')).toHaveCount(1);
    await expect(form.locator('#username')).toHaveValue('e2eadmin');
    await expect(form.locator('#display_name')).toHaveValue('Alice Typed');
    for (const part of [IDP_NAME, PEOPLE.alice.email]) await expect(identity).toContainText(part);

    // A free USERNAME completes the signup: the trusted IdP entry now manages the account.
    await form.locator('#username').fill('aliceidp');
    await form.locator('button[type="submit"]').click();
    await expectOwner(page);

    // The signup stored the offline grant of Alice: the status check card of the administrator shows one account in the check and no list (no check ran, and no account is outside the check).
    await admin.page.reload({ waitUntil: 'domcontentloaded' });
    await expect(adminCard.locator('[data-idp-linked]')).toHaveText('2');
    await expectStatusCheck(admin.page, 1);
    await expectNoRawKeys(admin.page, '#console-main');

    // /account/security of the managed account: no password form, the note with the IdP name, and the origin link with no unlink button.
    await page.goto('/account/security', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('[data-account-managed]')).toBeVisible();
    await expect(page.locator('[data-account-managed]')).toContainText(IDP_NAME);
    await expect(page.locator('[data-settings-form="password"]')).toHaveCount(0);
    await expect(page.locator('[data-identities-tbody] [data-identity-managed="mock"]')).toBeVisible();
    await expect(page.locator('[data-identity-unlink]')).toHaveCount(0);
    // The step-up card of the page has the IdP button and no password part, and the page shows no password field.
    await expectIdpStepUpOnly(page.locator('[data-settings-reauth="none"]'), 0);
    await expect(page.locator('input[type="password"]:visible')).toHaveCount(0);
    await expectNoRawKeys(page, '#console-main');

    // The USERNAME change of /account/profile with an old authentication: the step-up dialog has the IdP button and no password field.
    seedState('old-sessions');
    await page.goto('/account/profile', { waitUntil: 'domcontentloaded' });
    const usernameForm = page.locator('[data-settings-form="username"]');
    await expect(usernameForm).toHaveAttribute('data-reauth-mode', 'idp');
    const changeUsername = async () => {
      await usernameForm.locator('input[name="username"]').fill('aliceidp2');
      return answerOf(page, 'POST', '/api/me/username', () => usernameForm.locator('button[type="submit"]').click());
    };
    expect((await changeUsername()).status()).toBe(401);
    const dialog = page.locator('dialog[data-step-up-dialog]');
    await expect(dialog).toBeVisible();
    await expectIdpStepUpOnly(dialog, 3);

    // The IdP confirms the identity, and the page comes back. The same change then passes.
    await stepUpThroughIdp(page, dialog, '/account/profile');
    expect((await changeUsername()).status()).toBe(200);
    await expect(dialog).toHaveCount(0);

    // The step-up gave a new grant, which replaced the grant of the signup: the check still has one account.
    await admin.page.reload({ waitUntil: 'domcontentloaded' });
    await expectStatusCheck(admin.page, 1);

    expect(errors).toEqual([]);
    expect(admin.errors).toEqual([]);
    await admin.context.close();
    await context.close();
  });

  test('04. proactive issuer migration via the 409 dialog preserves existing accounts without signup', async ({ browser }) => {
    test.setTimeout(90_000);
    const idp2 = await startMockIdp(PEOPLE);
    const admin = await openPage(browser, adminState);
    const alice = await openPage(browser);
    try {
      await admin.page.goto('/admin/idp', { waitUntil: 'domcontentloaded' });
      const card = entryCard(admin.page, 'mock');
      await expect(card.locator('[data-idp-linked]')).toHaveText('2');
      await expect(admin.page.locator('#admin-idp-host [data-idp-orphaned]')).toHaveCount(0);

      // Test 03 ran seedState('old-sessions'), so re-authenticate admin via the current IdP before saving.
      idp.person = 'admin';
      const modal = admin.page.locator('#console-reauth-modal');
      expect((await editEntry(admin.page, 'mock', 'issuer', idp2.issuer)).status()).toBe(401);
      await expect(modal).toBeVisible();
      await stepUpThroughIdp(admin.page, modal, '/admin/idp');
      await expect(modal).toBeHidden();

      // Change the issuer URL to the second mock IdP (same sub values, new issuer URL).
      expect((await editEntry(admin.page, 'mock', 'issuer', idp2.issuer)).status()).toBe(409);
      const dialog = admin.page.locator('dialog[open]');
      await expect(dialog).toBeVisible();
      await expect(dialog).toContainText(idp.issuer);
      await expect(dialog).toContainText(idp2.issuer);
      await expectNoRawKeys(admin.page, 'dialog[open]');
      const migrateToggle = dialog.locator('[data-idp-migrate-toggle]');
      await expect(migrateToggle).toBeVisible();
      await expect(migrateToggle).not.toBeChecked();
      await migrateToggle.check();
      await expect(migrateToggle).toBeChecked();

      const migrateRes = await saveOf(admin.page, 'PUT', '/api/admin/idp', () => dialog.locator('.claire-dlg-foot button.claire-btn.danger').click());
      expect(migrateRes.status()).toBe(200);
      expect((await migrateRes.json()).migrated_identities).toBe(2);

      await expect(dialog).toHaveCount(0);
      await expect(admin.page.locator('#admin-idp-host [data-idp-orphaned]')).toHaveCount(0);
      await expect(card).toContainText(idp2.issuer);
      await expect(card.locator('[data-idp-linked]')).toHaveText('2');
      await expect(card.locator('[data-idp-result]')).toHaveAttribute('data-state', 'ok');
      await expect(admin.page.locator('#admin-idp-host [data-idp-status-checked]')).toHaveText('0');
      await expect(admin.page.locator('#admin-idp-host [style]')).toHaveCount(0);
      await expectNoRawKeys(admin.page, '#console-main');

      // Set the client secret on the migrated entry.
      await card.locator('form[data-idp-secret-form] input[name="client_secret"]').fill(SECRET);
      expect((await saveOf(admin.page, 'PUT', '/api/admin/idp/mock/secret', () => card.locator('form[data-idp-secret-form] button[type="submit"]').click())).status()).toBe(200);

      // Alice signs in through the new issuer directly into her existing account (not signup).
      idp2.person = 'alice';
      await alice.page.goto('/auth/oidc/mock/start', { waitUntil: 'domcontentloaded' });
      await expect(alice.page).not.toHaveURL(/\/auth\/oidc\/signup$/);
      await expectOwner(alice.page);
      const meRes = await alice.context.request.get('/api/me');
      expect(meRes.status()).toBe(200);
      expect((await meRes.json()).username).toBe('aliceidp2');

      // The fresh offline grant brings Alice back into the status check.
      await admin.page.reload({ waitUntil: 'domcontentloaded' });
      await expectStatusCheck(admin.page, 1);

      expect(admin.errors).toEqual([]);
      expect(alice.errors).toEqual([]);
      adminState = await admin.context.storageState();
    } finally {
      await alice.context.close();
      await admin.context.close();
      await idp2.close();
    }
  });

  test('05. orphaned issuer card recovers already-orphaned links without signup', async ({ browser }) => {
    test.setTimeout(90_000);
    const idp3 = await startMockIdp(PEOPLE);
    const admin = await openPage(browser, adminState);
    const alice = await openPage(browser);
    try {
      await admin.page.goto('/admin/idp', { waitUntil: 'domcontentloaded' });
      const card = entryCard(admin.page, 'mock');
      const oldIssuer = (await storedEntry(admin.context, 'mock')).entry.issuer;
      await expect(card.locator('[data-idp-linked]')).toHaveText('2');

      // Change the issuer URL while leaving the migrate toggle unchecked (orphan-only confirm).
      expect((await editEntry(admin.page, 'mock', 'issuer', idp3.issuer)).status()).toBe(409);
      const orphanDlg = admin.page.locator('dialog[open]');
      await expect(orphanDlg).toBeVisible();
      await expect(orphanDlg.locator('[data-idp-migrate-toggle]')).not.toBeChecked();
      expect((await saveOf(admin.page, 'PUT', '/api/admin/idp', () => orphanDlg.locator('.claire-dlg-foot button.claire-btn.danger').click())).status()).toBe(200);

      // The orphaned-issuer card appears as a top-level subcard with no nested cards or inline styles.
      await expect(card.locator('[data-idp-linked]')).toHaveText('0');
      const orphanCard = admin.page.locator('#admin-idp-host [data-idp-orphaned]');
      await expect(orphanCard).toBeVisible();
      await expect(orphanCard.locator('.console-subcard')).toHaveCount(0);
      await expect(admin.page.locator('#admin-idp-host [style]')).toHaveCount(0);
      await expectNoRawKeys(admin.page, '#console-main');

      const orphanRow = orphanCard.locator(`[data-idp-orphan-row][data-orphan-issuer="${oldIssuer}"]`);
      await expect(orphanRow).toBeVisible();
      await orphanRow.locator('select[name="target_entry"]').selectOption('mock');
      await orphanRow.locator('[data-idp-migrate-submit]').click();

      const confirmDlg = admin.page.locator('dialog[open]');
      await expect(confirmDlg).toBeVisible();
      await expect(confirmDlg).toContainText(oldIssuer);
      await expect(confirmDlg).toContainText(idp3.issuer);
      await expectNoRawKeys(admin.page, 'dialog[open]');

      const recoverRes = await saveOf(admin.page, 'POST', '/api/admin/idp/mock/migrate-issuer', () => confirmDlg.locator('.claire-dlg-foot button.claire-btn.pri').click());
      expect(recoverRes.status()).toBe(200);
      expect(await recoverRes.json()).toMatchObject({ ok: true, provider_id: 'mock', from_issuer: oldIssuer, to_issuer: idp3.issuer, migrated_identities: 2 });

      await expect(orphanCard).toHaveCount(0);
      await expect(card.locator('[data-idp-linked]')).toHaveText('2');
      await expect(card.locator('[data-idp-result]')).toHaveAttribute('data-state', 'ok');
      await expectNoRawKeys(admin.page, '#console-main');

      // Set the client secret and verify Alice signs in through the recovered issuer without signup.
      await card.locator('form[data-idp-secret-form] input[name="client_secret"]').fill(SECRET);
      expect((await saveOf(admin.page, 'PUT', '/api/admin/idp/mock/secret', () => card.locator('form[data-idp-secret-form] button[type="submit"]').click())).status()).toBe(200);

      idp3.person = 'alice';
      await alice.page.goto('/auth/oidc/mock/start', { waitUntil: 'domcontentloaded' });
      await expect(alice.page).not.toHaveURL(/\/auth\/oidc\/signup$/);
      await expectOwner(alice.page);
      const meRes = await alice.context.request.get('/api/me');
      expect(meRes.status()).toBe(200);
      expect((await meRes.json()).username).toBe('aliceidp2');

      expect(admin.errors).toEqual([]);
      expect(alice.errors).toEqual([]);
    } finally {
      await alice.context.close();
      await admin.context.close();
      await idp3.close();
    }
  });
});

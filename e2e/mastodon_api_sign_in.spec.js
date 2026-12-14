// Sign-in of a client application of the Mastodon kind (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU5).
// The requests are those of the Flare application (observed 2026-12-13): a form-encoded registration, an authorization request without PKCE and without state, a redirect address with an own scheme, and a form-encoded token request.
// The browser part is the reason for this spec: a browser applies the CSP directive form-action to the redirect after the consent form, so the answer with the form must permit the scheme of the application.
const { test, expect } = require('@playwright/test');
const { authenticateOwner } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

const REDIRECT = 'flare://Callback/SignIn/Mastodon';
const SCOPES = 'read write follow push';

test('an application registers, the person approves in the browser, and the token reads the account and writes a post', async ({ page, request, baseURL }) => {
  const origin = new URL(baseURL).origin;
  const blocked = [];
  page.on('console', (msg) => { if (/form-action|Content Security Policy/i.test(msg.text())) blocked.push(msg.text()); });

  const registration = await request.post('/api/v1/apps', { form: { client_name: 'Flare', redirect_uris: REDIRECT, scopes: SCOPES, website: 'https://github.com/DimensionDev/Flare' } });
  expect(registration.status()).toBe(200);
  const application = await registration.json();
  expect(application.redirect_uri).toBe(REDIRECT);

  await authenticateOwner(page, 'flaresign01');
  const query = new URLSearchParams({ client_id: application.client_id, response_type: 'code', redirect_uri: REDIRECT, scope: SCOPES });
  const consent = await page.goto(`/oauth/authorize?${query}`, { waitUntil: 'domcontentloaded' });
  expect(consent.status()).toBe(200);
  expect(consent.headers()['content-security-policy']).toMatch(/form-action 'self' https: flare:/);
  // The page names the application, the audience of the token, and each scope, and it has no write choice of the MCP clients.
  await expect(page.locator('h1')).toContainText('Flare');
  await expect(page.locator('dl.meta')).toContainText(`${origin}/api/mastodon`);
  await expect(page.locator('.scope-badge')).toHaveText(SCOPES.split(' '));
  await expect(page.locator('input[name="grant_write"]')).toHaveCount(0);

  // The answer of the approval sends the browser to the address of the application. A browser has no program for that scheme in this test, so the test reads the redirect answer.
  const [approval] = await Promise.all([
    page.waitForResponse((response) => response.url() === `${origin}/oauth/authorize` && response.request().method() === 'POST'),
    page.locator('form button.primary[type="submit"]').click(),
  ]);
  expect(approval.status()).toBe(302);
  const target = new URL(approval.headers()['location']);
  expect(`${target.protocol}//${target.host}${target.pathname}`).toBe(REDIRECT);
  expect(target.searchParams.get('iss')).toBe(origin);
  const code = target.searchParams.get('code');
  expect(code).toBeTruthy();
  await page.waitForTimeout(300);
  expect(blocked, 'the browser did not refuse the redirect of the consent form').toEqual([]);

  const token = await request.post('/oauth/token', { form: { client_id: application.client_id, client_secret: application.client_secret, redirect_uri: REDIRECT, scope: SCOPES, code, grant_type: 'authorization_code' } });
  expect(token.status()).toBe(200);
  const granted = await token.json();
  expect(granted.scope).toBe(SCOPES);
  expect(granted.refresh_token).toBeUndefined();
  const auth = { Authorization: `Bearer ${granted.access_token}` };

  const me = await request.get('/api/v1/accounts/verify_credentials', { headers: auth });
  expect(me.status()).toBe(200);
  const account = await me.json();
  expect(account.acct).toBe(account.username);
  expect((await (await request.get('/api/v2/instance')).json()).version).toMatch(/^4\.3\.0 \(compatible; claire-bible /);

  // A post of the application is in the home timeline of the account, and the pages of Claire show the same note.
  const text = `Posted by the sign-in test ${Date.now()}`;
  const posted = await request.post('/api/v1/statuses', { headers: auth, form: { status: text, visibility: 'public' } });
  expect(posted.status()).toBe(200);
  const status = await posted.json();
  expect(status.account.id).toBe(account.id);
  const home = await (await request.get('/api/v1/timelines/home?limit=20', { headers: auth })).json();
  expect(home.map((entry) => entry.id)).toContain(status.id);
  const timeline = await page.request.get('/api/federation/timeline?limit=40');
  expect((await timeline.json()).items.some((item) => item.id === status.id && item.text.includes('Posted by the sign-in test'))).toBe(true);

  // The grant is in the list of the account, with an end time about one year after now (OAUTH_APPLICATION_TOKEN_TTL). After its revocation the token is not valid.
  const grants = (await (await page.request.get('/api/v1/me/oauth/grants')).json()).grants;
  const nowSeconds = Date.now() / 1000;
  expect(grants.some((grant) => grant.client_id === application.client_id && grant.resource === `${origin}/api/mastodon` && typeof grant.expires_at === 'number' && grant.expires_at > nowSeconds + 300 * 86400 && grant.expires_at < nowSeconds + 366 * 86400)).toBe(true);
  const removed = await request.delete(`/api/v1/statuses/${status.id}`, { headers: auth });
  expect(removed.status()).toBe(200);
  const revoked = await page.request.post('/api/v1/me/oauth/grants', { headers: { Origin: origin }, data: { client_id: application.client_id } });
  expect(revoked.status()).toBe(200);
  expect((await request.get('/api/v1/accounts/verify_credentials', { headers: auth })).status()).toBe(401);
});

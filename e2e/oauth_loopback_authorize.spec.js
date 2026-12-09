const crypto = require('node:crypto');
const http = require('node:http');
const { test, expect } = require('@playwright/test');
const { authenticateOwner } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

// A native client (Claude Code, Claude Desktop) registers a loopback redirect URI without a port and listens on a free port (RFC 8252 Section 7.3).
// The browser must go from the consent page to that listener, and the code must give a token.

function startCallbackListener() {
  let resolveCallback;
  const received = new Promise((resolve) => { resolveCallback = resolve; });
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://loopback');
    res.writeHead(200, { 'Content-Type': 'text/plain' });
    res.end('callback received');
    if (url.pathname === '/callback') resolveCallback(url.searchParams);
  });
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => resolve({ server, port: server.address().port, received }));
  });
}

function pkcePair() {
  const verifier = crypto.randomBytes(32).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');
  return { verifier, challenge };
}

async function authorizeThroughBrowser({ page, request, baseURL, host, ownerName }) {
  const origin = new URL(baseURL).origin;
  const registered = `http://${host}/callback`;
  const registration = await request.post('/oauth/register', { data: { client_name: `Loopback client ${host}`, redirect_uris: [registered], token_endpoint_auth_method: 'none' } });
  expect(registration.status()).toBe(201);
  const clientId = (await registration.json()).client_id;

  const listener = await startCallbackListener();
  try {
    const redirectUri = `http://${host}:${listener.port}/callback`;
    const { verifier, challenge } = pkcePair();
    const state = crypto.randomBytes(8).toString('hex');
    const query = new URLSearchParams({ response_type: 'code', client_id: clientId, redirect_uri: redirectUri, code_challenge: challenge, code_challenge_method: 'S256', scope: 'readonly write', state, resource: `${origin}/mcp` });

    await authenticateOwner(page, ownerName);
    const consent = await page.goto(`/oauth/authorize?${query}`, { waitUntil: 'domcontentloaded' });
    expect(consent.status(), 'the consent page accepts a loopback redirect URI with a free port').toBe(200);

    await page.locator('form button.primary[type="submit"]').click();
    const params = await Promise.race([
      listener.received,
      new Promise((_resolve, reject) => setTimeout(() => reject(new Error('the browser did not go to the loopback callback')), 10000)),
    ]);
    expect(params.get('state')).toBe(state);
    expect(params.get('iss')).toBe(origin);
    const code = params.get('code');
    expect(code).toBeTruthy();

    const token = await request.post('/oauth/token', { form: { grant_type: 'authorization_code', code, redirect_uri: redirectUri, client_id: clientId, code_verifier: verifier, resource: `${origin}/mcp` } });
    expect(token.status()).toBe(200);
    const body = await token.json();
    expect(body.access_token).toBeTruthy();
    expect(body.refresh_token).toBeTruthy();
  } finally {
    listener.server.close();
  }
}

test('consent sends the browser to a localhost callback on a free port and the code gives a token', async ({ page, request, baseURL }) => {
  await authorizeThroughBrowser({ page, request, baseURL, host: 'localhost', ownerName: 'oauthloop001' });
});

test('consent sends the browser to a 127.0.0.1 callback on a free port and the code gives a token', async ({ page, request, baseURL }) => {
  await authorizeThroughBrowser({ page, request, baseURL, host: '127.0.0.1', ownerName: 'oauthloop002' });
});

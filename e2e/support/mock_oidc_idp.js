// A mock OpenID Connect IdP for e2e/idp_console.spec.js: discovery document, JWKS, an authorization endpoint that signs in the person `idp.person` with no page, and a token endpoint that gives an RS256 ID token.
// The token endpoint gives the scope of the authorization request back as `scope`, and a refresh token only when that scope has `offline_access` (as Authentik does).
const crypto = require('node:crypto');
const http = require('node:http');

function b64url(value) {
  return Buffer.from(value).toString('base64url');
}

function readBody(req) {
  return new Promise((resolve) => {
    const chunks = [];
    req.on('data', (chunk) => chunks.push(chunk));
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
  });
}

// Start the IdP on a free port of 127.0.0.1. `people` maps a key to the claims of a person ({sub, email, name, groups}).
// The answer has: `issuer`, `person` (the key of the person who signs in at the next authorization request; the spec sets it), `authorizations` (the query of each authorization request), and `close()`.
async function startMockIdp(people) {
  const { publicKey, privateKey } = crypto.generateKeyPairSync('rsa', { modulusLength: 2048 });
  const jwk = { ...publicKey.export({ format: 'jwk' }), kid: 'mock-key-1', use: 'sig', alg: 'RS256' };
  const codes = new Map();
  // The refresh tokens that this IdP gave, each with its scope. A refresh gives a new one and ends the old one (as Authentik does).
  const refreshTokens = new Map();
  const idp = { issuer: '', person: null, authorizations: [], close: null };

  function signIdToken(claims) {
    const head = b64url(JSON.stringify({ alg: 'RS256', typ: 'JWT', kid: jwk.kid }));
    const body = b64url(JSON.stringify(claims));
    const signature = crypto.sign('RSA-SHA256', Buffer.from(head + '.' + body), privateKey).toString('base64url');
    return head + '.' + body + '.' + signature;
  }

  function sendJson(res, status, value) {
    res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
    res.end(JSON.stringify(value));
  }

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, idp.issuer);
    if (url.pathname === '/.well-known/openid-configuration') {
      return sendJson(res, 200, {
        issuer: idp.issuer,
        authorization_endpoint: idp.issuer + '/authorize',
        token_endpoint: idp.issuer + '/token',
        jwks_uri: idp.issuer + '/jwks',
        end_session_endpoint: idp.issuer + '/logout',
        response_types_supported: ['code'],
        subject_types_supported: ['public'],
        id_token_signing_alg_values_supported: ['RS256'],
        scopes_supported: ['openid', 'email', 'profile', 'offline_access'],
        backchannel_logout_supported: true,
        backchannel_logout_session_supported: true,
      });
    }
    if (url.pathname === '/jwks') return sendJson(res, 200, { keys: [jwk] });
    if (url.pathname === '/authorize') {
      // The person signs in with no page: the IdP goes back to the client with a code at once.
      const query = Object.fromEntries(url.searchParams);
      idp.authorizations.push(query);
      const code = crypto.randomBytes(16).toString('hex');
      codes.set(code, { person: people[idp.person], nonce: query.nonce, clientId: query.client_id, scope: query.scope || '' });
      const back = new URL(query.redirect_uri);
      back.searchParams.set('code', code);
      back.searchParams.set('state', query.state);
      res.writeHead(302, { Location: back.toString() });
      return res.end();
    }
    if (url.pathname === '/token' && req.method === 'POST') {
      const form = new URLSearchParams(await readBody(req));
      if (form.get('grant_type') === 'refresh_token') {
        // The status check of Claire (every 15 minutes, first 60 seconds after the server start): the mock IdP accepts each person, and gives a new refresh token for a known one.
        const scope = refreshTokens.get(form.get('refresh_token'));
        if (scope === undefined) return sendJson(res, 400, { error: 'invalid_grant' });
        refreshTokens.delete(form.get('refresh_token'));
        const next = crypto.randomBytes(16).toString('hex');
        refreshTokens.set(next, scope);
        return sendJson(res, 200, { access_token: crypto.randomBytes(16).toString('hex'), token_type: 'Bearer', expires_in: 300, scope, refresh_token: next });
      }
      const grant = codes.get(form.get('code'));
      codes.delete(form.get('code'));
      if (!grant || !grant.person) return sendJson(res, 400, { error: 'invalid_grant' });
      const now = Math.floor(Date.now() / 1000);
      const claims = { iss: idp.issuer, aud: grant.clientId, exp: now + 300, iat: now, auth_time: now, nonce: grant.nonce, sid: crypto.randomBytes(8).toString('hex'), email_verified: true, ...grant.person };
      const tokens = { access_token: crypto.randomBytes(16).toString('hex'), token_type: 'Bearer', expires_in: 300, scope: grant.scope, id_token: signIdToken(claims) };
      // An offline grant: the refresh token comes only with the scope `offline_access`.
      if (grant.scope.split(' ').includes('offline_access')) {
        tokens.refresh_token = crypto.randomBytes(16).toString('hex');
        refreshTokens.set(tokens.refresh_token, grant.scope);
      }
      return sendJson(res, 200, tokens);
    }
    res.writeHead(404);
    res.end();
  });

  await new Promise((resolve, reject) => {
    server.on('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  idp.issuer = 'http://127.0.0.1:' + server.address().port;
  idp.close = () => new Promise((resolve) => {
    server.closeAllConnections();
    server.close(() => resolve());
  });
  return idp;
}

module.exports = { startMockIdp };

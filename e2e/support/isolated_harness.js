// Isolated opaque-box test harness for Phase 1 & Phase 2 E2E suites.
const assert = require('node:assert/strict');
const { execFileSync, spawn } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');

const REPO_ROOT = path.resolve(__dirname, '../..');
const SEED_HELPER = path.join(REPO_ROOT, 'e2e', 'support', 'seed_worldview_tbox.py');

function resolvePythonExecutable() {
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
  } catch (_err) {
    // Fall back to system Python when git metadata is absent.
  }
  for (const candidate of ['python3', 'python']) {
    try {
      execFileSync(candidate, ['--version'], { stdio: 'ignore' });
      return candidate;
    } catch (_err) {
      // Try next Python binary name.
    }
  }
  throw new Error('Unable to locate Python executable');
}

function allocateFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const addr = srv.address();
      const port = typeof addr === 'object' && addr ? addr.port : 0;
      srv.close((err) => (err ? reject(err) : resolve(port)));
    });
  });
}

async function waitForHealth(url, proc, logs, timeoutMs = 30_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (proc.exitCode !== null) throw new Error(`Isolated serve-api exited early (${proc.exitCode}):\n${logs.join('')}`);
    try {
      const res = await fetch(url);
      if (res.status === 200) return;
    } catch (_err) {
      // Server is still booting.
    }
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error(`Timed out waiting for ${url}:\n${logs.join('')}`);
}

async function stopProcess(proc) {
  if (!proc || proc.exitCode !== null) return;
  await new Promise((resolve) => {
    const timer = setTimeout(() => {
      if (proc.exitCode === null) proc.kill('SIGKILL');
      resolve();
    }, 5000);
    proc.once('exit', () => {
      clearTimeout(timer);
      resolve();
    });
    proc.kill('SIGTERM');
  });
}

function parseMcpBody(text, contentType) {
  if ((contentType || '').includes('text/event-stream')) {
    const lines = text.split('\n').filter((l) => l.startsWith('data: ')).map((l) => l.slice(6).trim()).filter(Boolean);
    if (lines.length === 0) return null;
    return JSON.parse(lines[lines.length - 1]);
  }
  return JSON.parse(text);
}

async function startIsolatedServer(options = {}) {
  const py = resolvePythonExecutable();
  const port = await allocateFreePort();
  const candidateBase = process.env.CLAIRE_E2E_TMPDIR || process.env.TMPDIR || os.tmpdir();
  const probeSock = path.join(candidateBase, 'ce2e-XXXXXX', 'run', 'federation.sock');
  const tmpBase = Buffer.byteLength(probeSock, 'utf8') <= 100 ? candidateBase : '/tmp';
  const tmpDir = fs.mkdtempSync(path.join(tmpBase, 'ce2e-'));
  const sockPath = path.join(tmpDir, 'run', 'federation.sock');
  if (Buffer.byteLength(sockPath, 'utf8') > 107) {
    fs.rmSync(tmpDir, { recursive: true, force: true });
    throw new Error(`AF_UNIX sun_path exceeds 107 bytes: ${sockPath}`);
  }
  const dbPath = path.join(tmpDir, 'claire.db');
  const pluginsDir = path.join(tmpDir, 'e2e-plugins');
  const logsDir = path.join(tmpDir, 'e2e-logs');
  const authDir = path.join(tmpDir, 'auth');
  fs.mkdirSync(pluginsDir, { recursive: true });
  fs.mkdirSync(logsDir, { recursive: true });
  fs.mkdirSync(authDir, { recursive: true, mode: 0o700 });
  const origin = `http://127.0.0.1:${port}`;
  const baseUrl = `${origin}/`;

  const env = {
    ...process.env,
    PYTHONPATH: process.env.PYTHONPATH ? `src:.:${process.env.PYTHONPATH}` : 'src:.',
    CLAIRE_DB_PATH: dbPath,
    CLAIRE_INJECT_PORT: String(port),
    CLAIRE_FQDN: `127.0.0.1:${port}`,
    CLAIRE_PUBLIC_URL: origin,
    CLAIRE_ENVIRONMENT: 'development',
    CLAIRE_ALLOW_INSECURE_HTTP: 'true',
    CLAIRE_PROVIDER: options.provider || 'mock',
    CLAIRE_SECRET_KEY: crypto.randomBytes(32).toString('hex'),
    CLAIRE_PLUGINS_DIR: pluginsDir,
    CLAIRE_LOG_DIR: logsDir,
    CLAIRE_IGNORE_DOTENV: '1',
  };

  let manifest = null;
  const serverLogs = [];
  let serverProc = null;

  function ensureFedifyServiceKey() {
    fs.mkdirSync(authDir, { recursive: true, mode: 0o700 });
    const fedifyKeyPath = path.join(authDir, 'fedify_service.key');
    if (!fs.existsSync(fedifyKeyPath)) {
      fs.writeFileSync(fedifyKeyPath, crypto.randomBytes(32), { mode: 0o600 });
    }
    fs.chmodSync(fedifyKeyPath, 0o600);
  }

  async function spawnApi() {
    ensureFedifyServiceKey();
    serverProc = spawn(py, ['-m', 'claire_bible.cli', 'serve-api'], { cwd: REPO_ROOT, env, stdio: ['ignore', 'pipe', 'pipe'] });
    serverProc.stdout.on('data', (chunk) => {
      serverLogs.push(chunk.toString('utf8'));
      if (serverLogs.length > 200) serverLogs.shift();
    });
    serverProc.stderr.on('data', (chunk) => {
      serverLogs.push(chunk.toString('utf8'));
      if (serverLogs.length > 200) serverLogs.shift();
    });
    await waitForHealth(`${origin}/api/v1/health`, serverProc, serverLogs, 35_000);
  }

  try {
    if (options.mode === 'v65-fixture') {
      const args = [SEED_HELPER, 'build-v65-fixture', origin];
      if (options.withOrphan) args.push('--with-orphan');
      manifest = JSON.parse(execFileSync(py, args, { cwd: REPO_ROOT, env, encoding: 'utf8' }).trim());
    } else {
      manifest = JSON.parse(execFileSync(py, [SEED_HELPER, 'seed-default', origin], { cwd: REPO_ROOT, env, encoding: 'utf8' }).trim());
    }
    await spawnApi();
  } catch (err) {
    await stopProcess(serverProc);
    serverProc = null;
    if (tmpDir) fs.rmSync(tmpDir, { recursive: true, force: true });
    throw err;
  }

  async function stop({ keepTmp = false } = {}) {
    await stopProcess(serverProc);
    serverProc = null;
    if (!keepTmp && tmpDir) fs.rmSync(tmpDir, { recursive: true, force: true });
  }

  async function restart() {
    await stopProcess(serverProc);
    serverProc = null;
    await spawnApi();
  }

  function runCli(args, extraEnv = {}) {
    try {
      const stdout = execFileSync(py, ['-m', 'claire_bible.cli', ...args], { cwd: REPO_ROOT, env: { ...env, ...extraEnv }, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
      let parsed = null;
      try { parsed = JSON.parse(stdout); } catch (_err) { parsed = null; }
      return { status: 0, stdout, stderr: '', json: parsed };
    } catch (err) {
      const stdout = err.stdout ? String(err.stdout) : '';
      const stderr = err.stderr ? String(err.stderr) : '';
      let parsed = null;
      try { parsed = JSON.parse(stdout); } catch (_parseErr) { parsed = null; }
      return { status: err.status ?? 1, stdout, stderr, json: parsed };
    }
  }

  function runSeeder(args) {
    const stdout = execFileSync(py, [SEED_HELPER, ...args], { cwd: REPO_ROOT, env, encoding: 'utf8' }).trim();
    return JSON.parse(stdout);
  }

  function inspectBundleBytes(buffer) {
    const archivePath = path.join(tmpDir, `inspect-${Date.now()}-${Math.random().toString(16).slice(2)}.tar.zst`);
    fs.writeFileSync(archivePath, buffer);
    return runSeeder(['inspect-bundle', archivePath]);
  }

  async function mcpRpc(oauthToken, method, params, reqId = 1) {
    const res = await fetch(`${origin}/mcp`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${oauthToken}`, 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream' },
      body: JSON.stringify({ jsonrpc: '2.0', id: reqId, method, params }),
    });
    const text = await res.text();
    return { status: res.status, headers: Object.fromEntries(res.headers.entries()), body: parseMcpBody(text, res.headers.get('content-type') || ''), rawText: text };
  }

  async function mcpToolCall(oauthToken, name, args = {}) {
    await mcpRpc(oauthToken, 'initialize', { protocolVersion: '2025-03-26', capabilities: {}, clientInfo: { name: 'e2e-harness', version: '1.0' } }, 0);
    const res = await mcpRpc(oauthToken, 'tools/call', { name, arguments: args }, 1);
    const textContent = res.body?.result?.content?.find((c) => c.type === 'text')?.text;
    let parsed = null;
    if (textContent) {
      try { parsed = JSON.parse(textContent); } catch (_err) { parsed = { text: textContent }; }
    }
    return { status: res.status, rpc: res.body, parsed, isError: Boolean(res.body?.result?.isError || res.body?.error) };
  }

  function sendFederationInternal(method, internalPath, bodyObj = null) {
    const socketPath = path.join(tmpDir, 'run', 'federation.sock');
    const keyPath = path.join(tmpDir, 'auth', 'fedify_service.key');
    const key = fs.readFileSync(keyPath);
    const bodyBuf = bodyObj === null ? Buffer.alloc(0) : Buffer.from(JSON.stringify(bodyObj), 'utf8');
    const ts = String(Math.floor(Date.now() / 1000));
    const nonce = crypto.randomBytes(16).toString('hex');
    const bodyHash = crypto.createHash('sha256').update(bodyBuf).digest('hex');
    // Audience of the sidecar-to-Claire channel (src/claire/api/federation_internal.py AUDIENCE_FEDERATION_API).
    const sigInput = `claire-federation-api\n${method.toUpperCase()}\n${internalPath}\n${ts}\n${nonce}\n${bodyHash}`;
    const sig = crypto.createHmac('sha256', key).update(sigInput, 'utf8').digest('hex');
    return new Promise((resolve, reject) => {
      const req = http.request({ socketPath, path: internalPath, method: method.toUpperCase(), headers: { 'X-Claire-Timestamp': ts, 'X-Claire-Nonce': nonce, 'X-Claire-Signature': sig, 'Content-Type': 'application/json', 'Content-Length': String(bodyBuf.length) } }, (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => {
          const raw = Buffer.concat(chunks).toString('utf8');
          let parsed = null;
          try { parsed = JSON.parse(raw); } catch (_err) { parsed = null; }
          resolve({ status: res.statusCode, headers: res.headers, raw, json: parsed });
        });
      });
      req.on('error', reject);
      if (bodyBuf.length > 0) req.write(bodyBuf);
      req.end();
    });
  }

  async function stageClaimRead(request, oauthToken, { text, title = 'Synthetic Doc', sourceType = 'web', force = false }) {
    const headers = { Authorization: `Bearer ${oauthToken}`, 'Content-Type': 'application/json' };
    const stageRes = await request.post(`${origin}/api/v1/extraction/stage`, { headers, data: { text, title, source_type: sourceType, full_content: true, force } });
    const stageJson = await stageRes.json();
    if (stageRes.status() !== 200) return { stageStatus: stageRes.status(), stageJson };
    const docId = stageJson.document_id;
    const claimRes = await request.post(`${origin}/api/v1/extraction/sources/${docId}/claim`, { headers, data: { client_id: 'e2e-harness-client', lease_seconds: 300, force: true } });
    const claimJson = await claimRes.json();
    if (claimRes.status() !== 200) return { documentId: docId, stageStatus: stageRes.status(), stageJson, claimStatus: claimRes.status(), claimJson };
    const readRes = await request.get(`${origin}/api/v1/extraction/sources/${docId}?claim_token=${encodeURIComponent(claimJson.claim_token)}&full_content=true`, { headers });
    const readJson = await readRes.json();
    return { documentId: docId, stageStatus: stageRes.status(), stageJson, claimStatus: claimRes.status(), claimJson, readStatus: readRes.status(), readJson };
  }

  async function submitExtraction(request, oauthToken, { documentId, claimToken, expectedContentHash, payload, dryRun = false }) {
    const headers = { Authorization: `Bearer ${oauthToken}`, 'Content-Type': 'application/json' };
    const res = await request.post(`${origin}/api/v1/extraction/sources/${documentId}/submit`, { headers, data: { claim_token: claimToken, expected_content_hash: expectedContentHash, dry_run: dryRun, payload } });
    return { status: res.status(), json: await res.json() };
  }

  async function stageAndSubmit(request, oauthToken, opts) {
    const staged = await stageClaimRead(request, oauthToken, opts);
    if (staged.stageStatus !== 200 || staged.claimStatus !== 200) {
      throw new Error(`stageAndSubmit failed before submit: stageStatus=${staged.stageStatus} claimStatus=${staged.claimStatus} stageJson=${JSON.stringify(staged.stageJson)} claimJson=${JSON.stringify(staged.claimJson)}`);
    }
    const payload = typeof opts.buildPayload === 'function' ? opts.buildPayload(staged) : opts.payload;
    const submitted = await submitExtraction(request, oauthToken, { documentId: staged.documentId, claimToken: staged.claimJson.claim_token, expectedContentHash: staged.claimJson.expected_content_hash, payload, dryRun: Boolean(opts.dryRun) });
    return { ...staged, ...submitted, submitStatus: submitted.status };
  }

  async function cookieRequest(method, urlPath, cookieToken, data = undefined) {
    const upper = method.toUpperCase();
    const headers = { Cookie: `claire_session=${cookieToken}`, Origin: origin };
    const opts = { method: upper, headers };
    if (data !== undefined) {
      headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(data);
    }
    const res = await fetch(`${origin}${urlPath}`, opts);
    const text = await res.text();
    let json = null;
    try { json = JSON.parse(text); } catch (_err) { json = null; }
    return { status: res.status, headers: res.headers, text, json };
  }

  return { origin, baseUrl, tmpDir, dbPath, env, manifest, serverLogs, stop, restart, runCli, runSeeder, inspectBundleBytes, mcpRpc, mcpToolCall, sendFederationInternal, cookieRequest, stageClaimRead, submitExtraction, stageAndSubmit };
}

function assertExtraction422(res, expectedCodes) {
  assert.strictEqual(res.status, 422, `Expected HTTP 422, got ${res.status}: ${JSON.stringify(res.json)}`);
  assert.ok(res.json && typeof res.json === 'object', 'Expected JSON object on 422 response');
  if (res.json.error) {
    assert.ok(typeof res.json.error.code === 'string' && res.json.error.code.length > 0, `Missing error.code in ${JSON.stringify(res.json)}`);
    assert.ok(expectedCodes.includes(res.json.error.code), `Unexpected error.code ${res.json.error.code}; expected one of ${JSON.stringify(expectedCodes)}`);
  } else {
    assert.strictEqual(res.json.ok, false, `Expected res.json.ok === false, got ${JSON.stringify(res.json)}`);
    assert.strictEqual(res.json.committed, false, `Expected res.json.committed === false, got ${JSON.stringify(res.json)}`);
    assert.ok(Array.isArray(res.json.errors) && res.json.errors.length > 0, `Expected non-empty errors array in ${JSON.stringify(res.json)}`);
    assert.ok(res.json.errors.some((e) => e && expectedCodes.includes(e.code)), `Expected one of ${JSON.stringify(expectedCodes)} in errors: ${JSON.stringify(res.json.errors)}`);
  }
}

function buildAdocDetail(title, bodyText) {
  return `= ${title}\n\n== Overview\n\n${bodyText}`;
}

module.exports = { startIsolatedServer, buildAdocDetail, assertExtraction422, REPO_ROOT };

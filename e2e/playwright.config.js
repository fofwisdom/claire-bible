const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const { defineConfig } = require('@playwright/test');

const repoRoot = path.resolve(__dirname, '..');
const port = String(process.env.CLAIRE_E2E_PORT || process.env.CLAIRE_INJECT_PORT || '8766');
const defaultUrl = `http://127.0.0.1:${port}/`;
const baseURL = process.env.CLAIRE_E2E_BASE_URL || defaultUrl;
const dbPath = process.env.CLAIRE_DB_PATH || 'data/e2e.db';

/** Resolve Python interpreter command so git worktrees reuse an existing venv instead of building a duplicate venv. */
function resolvePythonPrefix() {
  if (process.env.CLAIRE_E2E_PYTHON) return process.env.CLAIRE_E2E_PYTHON;
  const localVenv = path.join(repoRoot, '.venv', 'bin', 'python');
  if (fs.existsSync(localVenv)) return localVenv;
  try {
    const commonDir = execFileSync('git', ['-C', repoRoot, 'rev-parse', '--git-common-dir'], { encoding: 'utf8' }).trim();
    if (commonDir) {
      const mainRoot = path.resolve(repoRoot, commonDir, '..');
      const mainVenv = path.join(mainRoot, '.venv', 'bin', 'python');
      if (fs.existsSync(mainVenv)) return mainVenv;
    }
  } catch {
    // Fall through to uv if git metadata is absent.
  }
  return 'uv run python';
}

const py = resolvePythonPrefix();
// scripts/e2e.sh gives a file for the server output. Without it, the request lines of the server fill the test output.
const serverLog = process.env.CLAIRE_E2E_SERVER_LOG;
// e2e/serve_api.py starts the same server as `claire serve-api`, with a fake Gemini Decisions engine for the sweep of the alias correction (no request goes to Google).
const serverCommand = `${py} e2e/seed_db.py && ${py} e2e/serve_api.py`;
const webServerEnv = {
  ...process.env,
  PYTHONPATH: process.env.PYTHONPATH ? `src:${process.env.PYTHONPATH}` : 'src',
  CLAIRE_DB_PATH: dbPath,
  CLAIRE_INJECT_PORT: port,
  CLAIRE_FQDN: `127.0.0.1:${port}`,
  CLAIRE_ALLOW_INSECURE_HTTP: 'true',
  CLAIRE_ENVIRONMENT: 'development',
  CLAIRE_INJECT_TOKEN: 'e2e-owner-token-0123456789abcdef',
  // The plugin folder of the E2E server: a folder of the run in the git-ignored data folder, never the plugin folder of a person (docs/implementation/INGESTION.md section 2.2). e2e/seed_db.py empties it.
  CLAIRE_PLUGINS_DIR: path.join(repoRoot, 'data', 'e2e-plugins'),
  // The log directory of the E2E server (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8): a folder of the run in the git-ignored data folder. e2e/seed_db.py empties it and puts the files of e2e/log_retention.spec.js there.
  CLAIRE_LOG_DIR: path.join(repoRoot, 'data', 'e2e-logs'),
};

module.exports = defineConfig({
  testDir: '.',
  testMatch: '**/*.spec.js',
  fullyParallel: false,
  forbidOnly: true,
  retries: 0,
  workers: 1,
  timeout: 45_000,
  // Time limit of one Playwright process. The largest spec file takes about 2 minutes.
  globalTimeout: 9 * 60_000,
  expect: { timeout: 10_000 },
  reporter: [['list']],
  outputDir: 'test-results',
  use: {
    baseURL,
    browserName: 'chromium',
    headless: true,
    locale: 'ko-KR',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    launchOptions: {
      // Avoid /dev/shm tmpfs exhaustion on low-memory hosts.
      args: ['--disable-dev-shm-usage'],
    },
  },
  webServer: process.env.CLAIRE_E2E_BASE_URL
    ? undefined
    : {
        command: serverLog ? `{ ${serverCommand}; } > ${JSON.stringify(serverLog)} 2>&1` : serverCommand,
        cwd: '..',
        url: defaultUrl,
        reuseExistingServer: false,
        timeout: 30_000,
        env: webServerEnv,
      },
});

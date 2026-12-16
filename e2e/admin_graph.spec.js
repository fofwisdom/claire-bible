// The graph maintenance /admin/graph (ALIAS_CORRECTION_DESIGN.md Sections 11 and 14) against the real E2E server, with no mock of its API.
// The engine: e2e/playwright.config.js starts the server with e2e/serve_api.py, which gives the sweep of the alias correction a fake Gemini Decisions engine (a production server starts `claire serve-api` and never runs that file). No request goes to Google.
// The data: beforeAll runs `e2e/seed_db.py admin-graph`, a separate block of the seed that only this spec calls. It adds a shared knowledge base with a C1 pair ("Broadcom" has the alias "VMware", which is the name of another entity) and one entity whose only source document is missing.
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, watchErrors, expectNoRawKeys } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

// An external server (CLAIRE_E2E_BASE_URL) is not started by e2e/serve_api.py: it has no fake engine, thus its sweep would ask Google, and its database is not on this host for the seed.
test.skip(Boolean(process.env.CLAIRE_E2E_BASE_URL), 'An external server has no fake Gemini Decisions engine (e2e/serve_api.py) and no local database for the seed.');

const REPO_ROOT = path.resolve(__dirname, '..');
const PYTHON = process.env.CLAIRE_E2E_PYTHON || path.join(REPO_ROOT, '.venv', 'bin', 'python');
const KB_NUMBER = String((1n << 56n) | 202n);
const TOKEN = 'e2e-admgraph01-token-0123456789abc';

test.beforeAll(() => {
  const env = { ...process.env, PYTHONPATH: process.env.PYTHONPATH ? `src:${process.env.PYTHONPATH}` : 'src', CLAIRE_DB_PATH: process.env.CLAIRE_DB_PATH || 'data/e2e.db' };
  execFileSync(PYTHON, [path.join(REPO_ROOT, 'e2e', 'seed_db.py'), 'admin-graph'], { cwd: REPO_ROOT, env, stdio: 'pipe' });
});

test('/admin/graph: thresholds and N, a sweep with a fake engine, apply and roll back a case, then the broken reference cleanup', async ({ page }) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 1360, height: 1000 });
  const errors = watchErrors(page);
  await authenticateWithCookie(page, TOKEN, '/admin/graph');
  await expect(page.locator('[data-nav-section="graph"][aria-current="page"]')).toBeVisible();
  const settings = page.locator('#admin-graph-ac-settings');
  await expect(settings.locator('[data-ac-setting="t_same"]')).toBeVisible();
  await expect(page.locator(`#admin-graph-overview [data-graph-kb="${KB_NUMBER}"]`)).toBeVisible();
  await expect(page.locator('#admin-graph-overview [data-graph-kb="other-personal"]')).toBeVisible();
  await expect(page.locator('#admin-graph-pair [data-graph-pair]')).toBeVisible();
  await expect(page.locator('#admin-graph-lab-link')).toHaveAttribute('href', '/laboratory/shadows');
  await expectNoRawKeys(page);

  // The thresholds have no initial value; the required streak N of each class starts at 10.
  await expect(settings.locator('[data-ac-setting="required_streak.remove"]')).toHaveValue('10');
  await settings.locator('[data-ac-setting="t_same"]').fill('0.9');
  await settings.locator('[data-ac-setting="t_keep"]').fill('0.8');
  await settings.locator('[data-ac-setting="t_drop"]').fill('0.2');
  await settings.locator('[data-ac-setting="t_c"]').fill('0.7');
  await settings.locator('[data-ac-setting="required_streak.move"]').fill('20');
  await settings.locator('#admin-graph-ac-save').click();
  await expect(page.locator('#admin-graph-ac-settings-result')).toHaveAttribute('data-state', 'ok');
  const saved = await page.evaluate(() => fetch('/api/admin/alias-correction/settings', { credentials: 'same-origin' }).then((r) => r.json()));
  expect(saved.settings).toMatchObject({ t_same: 0.9, t_keep: 0.8, t_drop: 0.2, t_c: 0.7, 'required_streak.move': 20, 'required_streak.remove': 10, 'role.move': 'propose' });

  // 지금 점검 on the shared knowledge base: the fake engine proposes the move of the alias to the entity that has it as its name.
  await page.locator('#admin-graph-ac-sweep-kb').selectOption(KB_NUMBER);
  await page.locator('#admin-graph-ac-sweep').click();
  await expect(page.locator('#admin-graph-ac-sweep-result')).toHaveAttribute('data-state', 'ok', { timeout: 30_000 });
  await expect(page.locator('#admin-graph-ac-state [data-ac-last-sweep]')).not.toHaveAttribute('data-ac-last-sweep', 'none');

  const panel = page.locator('#admin-graph-cases-host');
  const row = panel.locator('tr[data-ac-case-row]', { hasText: 'VMware' });
  await expect(row).toBeVisible();
  await row.locator('[data-ac-open]').click();
  const view = panel.locator('[data-ac-view]');
  await expect(view.locator('[data-ac-status]')).toHaveAttribute('data-ac-status', 'proposed');
  await expect(view.locator('[data-ac-aliases="ent-ac-broadcom"]')).toContainText('VMware');
  await expect(view.locator('[data-ac-exclusion]')).toHaveAttribute('data-ac-exclusion', 'off');
  await expect(view.locator('[data-ac-action]')).toHaveValue('move');
  await expect(view.locator('[data-ac-target]')).toHaveValue('ent-ac-vmware');
  await expectNoRawKeys(page);

  // 적용: the alias goes from the holder, and the alias exclusion is made.
  await view.locator('[data-ac-verdict="apply"]').click();
  await expect(view.locator('[data-ac-status]')).toHaveAttribute('data-ac-status', 'applied');
  await expect(view.locator('[data-ac-aliases="ent-ac-broadcom"]')).not.toContainText('VMware');
  await expect(view.locator('[data-ac-aliases="ent-ac-broadcom"]')).toContainText('AVGO');
  await expect(view.locator('[data-ac-exclusion]')).toHaveAttribute('data-ac-exclusion', 'on');
  await expect(view.locator('[data-ac-message="ok"]')).toBeVisible();

  // 되돌리기: the alias comes back, and the exclusion goes.
  await view.locator('[data-ac-rollback]').click();
  await expect(view.locator('[data-ac-status]')).toHaveAttribute('data-ac-status', 'rolled_back');
  await expect(view.locator('[data-ac-aliases="ent-ac-broadcom"]')).toContainText('VMware');
  await expect(view.locator('[data-ac-exclusion]')).toHaveAttribute('data-ac-exclusion', 'off');
  await expect(view.locator('[data-ac-rollback]')).toHaveCount(0);

  // 끊긴 참조 정리: the check counts and changes nothing; the cleanup asks for a confirmation and removes; a second check finds nothing.
  const refs = page.locator('#admin-graph-references');
  await refs.locator('#admin-graph-ref-kb').selectOption(KB_NUMBER);
  await refs.locator('#admin-graph-ref-check').click();
  await expect(refs.locator('[data-ref-mode]')).toHaveAttribute('data-ref-mode', 'check');
  await expect(refs.locator('[data-ref-key="ghost_entities_pruned"]')).toHaveText('1');
  await refs.locator('#admin-graph-ref-check').click();
  await expect(refs.locator('[data-ref-key="ghost_entities_pruned"]')).toHaveText('1');
  await refs.locator('#admin-graph-ref-run').click();
  const dialog = page.locator('dialog.claire-dlg[open]');
  await expect(dialog).toBeVisible();
  await dialog.locator('.claire-dlg-foot button.danger').click();
  await expect(refs.locator('[data-ref-mode]')).toHaveAttribute('data-ref-mode', 'run');
  await expect(refs.locator('[data-ref-key="ghost_entities_pruned"]')).toHaveText('1');
  await refs.locator('#admin-graph-ref-check').click();
  await expect(refs.locator('[data-ref-total]')).toHaveAttribute('data-ref-total', '0');
  await expect(page.locator(`#admin-graph-overview [data-graph-broken="${KB_NUMBER}"]`)).toHaveText('0');
  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});

test('the alias correction panel shows in one tab only: the personal tab of /settings/kb and the settings tab of Stage 3 kb_manage', async ({ page }) => {
  test.setTimeout(60_000);
  const errors = watchErrors(page);
  await authenticateWithCookie(page, TOKEN, '/settings/kb');
  const personal = page.locator('#settings-kb-alias-host');
  await expect(page.locator('#settings-kb-tabs [role="tabpanel"][data-tabpanel="personal"] #settings-kb-alias-host')).toHaveCount(1);
  await expect(personal.locator('[data-ac-list="personal"]')).toBeVisible();
  await page.locator('#settings-kb-tabs [role="tab"][data-tab="subs"]').click();
  await expect(personal).toBeHidden();
  await page.locator('#settings-kb-tabs [role="tab"][data-tab="personal"]').click();
  await expect(personal.locator('[data-ac-list="personal"]')).toBeVisible();

  await page.goto(`/syndication?stage=contribute&tab=kb_manage&kb=${KB_NUMBER}`, { waitUntil: 'domcontentloaded' });
  await expect(page).toHaveURL(new RegExp(`/syndication\\?stage=contribute&tab=kb_manage&kb=${KB_NUMBER}`));
  const shared = page.locator('#settings-kb-manage-alias-host');
  await expect(page.locator('#kb-manage-tabs [role="tabpanel"][data-tabpanel="settings"] #settings-kb-manage-alias-host')).toHaveCount(1);
  await expect(shared).toBeHidden();
  await page.locator('#kb-manage-tabs [role="tab"][data-tab="settings"]').click();
  await expect(page.locator('#kb-bundle-card')).toBeVisible();
  await expect(shared.locator('[data-ac-list="shared"]')).toBeVisible();
  await page.locator('#kb-manage-tabs [role="tab"][data-tab="queue"]').click();
  await expect(shared).toBeHidden();
  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});

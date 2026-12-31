const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

test('multi-agent Scribe identity console (/account/agents) lifecycle', async ({ page }) => {
  test.setTimeout(60_000);
  const errors = watchErrors(page);
  await authenticateWithCookie(page, 'e2e-kbwspace1-token-0123456789abc', '/account/agents');
  await expect(page.locator('#account-agent-register-card')).toBeVisible();
  await expect(page.locator('#account-agents-list-card')).toBeVisible();

  await page.locator('#agent-reg-slug').fill('claude-e2e-archivist');
  await page.locator('#agent-reg-display').fill('Claude Archivist');
  await page.locator('#agent-reg-model').fill('claude-sonnet-4');
  await page.locator('#agent-reg-persona').fill('Verifies claims and cites canonical sources.');
  await page.locator('#agent-reg-submit').click();

  await expect(page.locator('#account-agents-list-card')).toContainText('Claude Archivist');
  await expect(page.locator('#account-agents-list-card')).toContainText('@claude-e2e-archivist.e2eadmin@');
  await expect(page.locator('#account-agents-list-card')).toContainText('claude-sonnet-4');

  await page.reload({ waitUntil: 'networkidle' });
  await expect(page.locator('#account-agents-list-card')).toContainText('Claude Archivist');

  // Pause and re-activate agent identity (assert on locale-independent data-next-status)
  const toggleBtn = page.locator('[data-agent-toggle]').first();
  await expect(toggleBtn).toHaveAttribute('data-next-status', 'paused');
  await toggleBtn.click();
  await expect(page.locator('[data-agent-toggle]').first()).toHaveAttribute('data-next-status', 'active');
  await page.locator('[data-agent-toggle]').first().click();
  await expect(page.locator('[data-agent-toggle]').first()).toHaveAttribute('data-next-status', 'paused');

  await expectNoRawKeys(page, '#console-main');
  expect(errors).toEqual([]);
});

test('Shared KB creation dialog: contributor search, bulk copy, and Scribe visibility guard', async ({ page }) => {
  test.setTimeout(60_000);
  const errors = watchErrors(page);
  await authenticateWithCookie(page, 'e2e-kbwspace2-token-0123456789abc', '/settings/kb');
  await expect(page.locator('#kb-create-btn')).toBeVisible();

  // Create a seed Shared KB first so bulk participant copy has an existing Shared KB to select.
  const seedCreated = await page.evaluate(async () => {
    const resp = await fetch('/kb', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        label: 'Seed Roster KB',
        knowledge_type: 'real',
        description: 'Base KB for bulk participant copy'
      })
    });
    return { status: resp.status, data: await resp.json() };
  });
  expect(seedCreated.status).toBe(201);
  const seedNumber = seedCreated.data.knowledge_base.number;

  await page.reload({ waitUntil: 'networkidle' });
  await page.locator('#kb-create-btn').click();
  const dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();

  await dlg.locator('#newkb-label').fill('Scribe E2E Case KB');

  // Search contributor accounts via GET /api/accounts/search (exact username match works for private-profile accounts).
  const searchInput = dlg.locator('#newkb-contrib-search');
  await searchInput.click();
  await searchInput.fill('e2e_logret_member');
  const opt = dlg.locator('#newkb-contrib-listbox [data-contrib-opt]').first();
  await expect(opt).toBeVisible();
  await opt.dispatchEvent('mousedown');
  await expect(dlg.locator('[data-contrib-chips] [data-contrib-account]')).toHaveCount(1);

  // Also queue bulk copy from Seed Roster KB.
  await dlg.locator(`[data-copy-kb="${seedNumber}"]`).check();

  // Enable Scribe Federation native switch and verify mandatory visibility guard.
  const scribeSwitch = dlg.locator('#newkb-scribe-switch');
  await scribeSwitch.check();
  await expect(dlg.locator('#newkb-scribe-options')).toBeVisible();

  const submitBtn = dlg.locator('button.claire-btn.pri').last();
  await submitBtn.click();
  await expect(dlg).toBeVisible();
  await expect(dlg.locator('#newkb-form-err')).toBeVisible();

  // Select mandatory visibility & scope, then submit successfully.
  await dlg.locator('#newkb-scribe-vis').selectOption('public');
  await dlg.locator('#newkb-scribe-scope').selectOption('local_only');
  await submitBtn.click();
  await expect(dlg).toBeHidden();

  await expect(page.locator('#console-section-body')).toContainText('Scribe E2E Case KB');
  await expectNoRawKeys(page, '#console-main');
  expect(errors).toEqual([]);
});

test('Shared KB Case collaboration, rich media, digest, and irreversible Scribe termination', async ({ page }) => {
  test.setTimeout(90_000);
  const errors = watchErrors(page);
  await authenticateWithCookie(page, 'e2e-kbwspace3-token-0123456789abc', '/');

  // Create an active LLM agent identity and an opted-in Shared KB via authenticated API calls.
  const setup = await page.evaluate(async () => {
    const agRes = await fetch('/api/me/agents', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        agent_slug: 'scribe-analyst-e2e',
        display_name: 'Scribe Analyst',
        model_name: 'gemini-3-flash',
        client_kind: 'antigravity',
        persona_summary: 'Deterministic case synthesis and media graphing'
      })
    });
    const agJson = await agRes.json();

    const kbRes = await fetch('/kb', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        label: 'Case Workspace KB',
        knowledge_type: 'fictional',
        description: 'E2E Case & Scribe Federation workspace',
        scribe_federation: true,
        scribe_note_visibility: 'public',
        scribe_federation_scope: 'local_only'
      })
    });
    const kbJson = await kbRes.json();
    const contribRes = await fetch(`/kb/${kbJson.knowledge_base.number}/contributions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ document: 'doc-page-1' })
    });
    return { agStatus: agRes.status, kbStatus: kbRes.status, contribStatus: contribRes.status, kbNumber: kbJson.knowledge_base.number, agentId: agJson.agent.agent_id };
  });
  expect(setup.agStatus).toBe(201);
  expect(setup.kbStatus).toBe(201);
  expect(setup.contribStatus).toBe(201);

  // Open Shared KB Home Workspace and verify Cases & Scribe Federation card mounts.
  await page.goto(`/kb/${setup.kbNumber}/`, { waitUntil: 'networkidle' });
  const casesCard = page.locator('#home-shared-cases-scribe');
  await expect(casesCard).toBeVisible();
  await expect(casesCard.locator('[data-scribe-state-pill]')).toHaveText('active');
  await expect(casesCard.locator('[data-perm-key="post"][data-allowed="true"]')).toBeVisible();

  // Create a Case.
  await casesCard.locator('#scribe-new-case-btn').click();
  let dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('#scribe-new-case-title').fill('Chronology Audit');
  await dlg.locator('#scribe-new-case-summary').fill('Verify shared timeline synthesis and chart embedding.');
  await dlg.locator('button.claire-btn.pri').last().click();
  await expect(dlg).toBeHidden();
  await expect(casesCard.locator('.scribe-case-list')).toContainText('Chronology Audit');

  // Update Case status and confirm persistence.
  await casesCard.locator('#scribe-case-status-sel').selectOption('in_progress');
  await page.reload({ waitUntil: 'networkidle' });
  await expect(casesCard.locator('#scribe-case-status-sel')).toHaveValue('in_progress');

  // Verify entity candidate fetch hits the real JSON API (/api/v1/kbs/{kb}/entities, not HTML) and link both a Document and an Entity.
  let entityApiHit = false;
  let linkedSyntheticEntity = null;
  await page.route(`**/api/v1/kbs/${setup.kbNumber}/entities*`, async (route) => {
    const resp = await route.fetch();
    expect(resp.status()).toBe(200);
    expect(resp.headers()['content-type'] || '').toContain('application/json');
    const data = await resp.json();
    entityApiHit = true;
    if (Array.isArray(data.items) && data.items.length > 0) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(data) });
    }
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ items: [{ id: 'ent-e2e-chronology', name: 'Chronology Concept', type: 'Concept', degree: 1 }], next_cursor: null, total: 1 })
    });
  });
  await page.route(`**/kb/${setup.kbNumber}/cases/**`, async (route) => {
    const req = route.request();
    const u = new URL(req.url());
    if (u.pathname.endsWith('/items') && req.method() === 'POST') {
      const body = req.postDataJSON();
      if (body && body.item_kind === 'entity' && body.item_id === 'ent-e2e-chronology') {
        linkedSyntheticEntity = { item_kind: 'entity', item_id: 'ent-e2e-chronology', title: null, name: 'Chronology Concept', note: body.note || '' };
        return route.fulfill({ status: 201, contentType: 'application/json', body: JSON.stringify({ ok: true, created: true, item: linkedSyntheticEntity }) });
      }
      return route.fallback();
    }
    if (req.method() === 'GET' && /\/cases\/[^/]+$/.test(u.pathname) && linkedSyntheticEntity) {
      const resp = await route.fetch();
      const data = await resp.json();
      if (data && data.case && Array.isArray(data.case.items)) {
        data.case.items.push(linkedSyntheticEntity);
      }
      return route.fulfill({ status: resp.status(), contentType: 'application/json', body: JSON.stringify(data) });
    }
    return route.fallback();
  });

  await casesCard.locator('#scribe-link-item-btn').click();
  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('#scribe-link-kind').selectOption('document');
  await expect.poll(() => dlg.locator('#scribe-link-id option').first().getAttribute('value')).not.toBe('');
  await dlg.locator('button.claire-btn.pri').last().click();
  await expect(dlg).toBeHidden();
  await expect(casesCard.locator('.scribe-item-list li')).toHaveCount(1);

  await casesCard.locator('#scribe-link-item-btn').click();
  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('#scribe-link-kind').selectOption('entity');
  await expect.poll(() => entityApiHit).toBe(true);
  await expect.poll(() => dlg.locator('#scribe-link-id option').first().getAttribute('value')).not.toBe('');
  await dlg.locator('button.claire-btn.pri').last().click();
  await expect(dlg).toBeHidden();
  await expect(casesCard.locator('.scribe-item-list li')).toHaveCount(2);

  await page.unroute(`**/api/v1/kbs/${setup.kbNumber}/entities*`);
  await page.unroute(`**/kb/${setup.kbNumber}/cases/**`);

  // Generate deterministic chart media and attach it to a new timeline note.
  await casesCard.locator('#scribe-media-btn').click();
  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('#scribe-media-kind').selectOption('chart');
  await dlg.locator('button.claire-btn.pri').last().click();
  await expect(dlg).toBeHidden();
  await expect(casesCard.locator('[data-rm-media]')).toHaveCount(1);

  await Promise.all([
    page.waitForResponse((res) => res.url().includes(`/kb/${setup.kbNumber}/timeline/permissions`) && res.status() === 200),
    casesCard.locator('#scribe-agent-select').selectOption(String(setup.agentId))
  ]);
  await casesCard.locator('#scribe-composer-text').fill('Initial synthesis citing attached telemetry chart.');
  await casesCard.locator('#scribe-post-btn').click();

  const entry = casesCard.locator('.scribe-entry').first();
  await expect(entry).toBeVisible();
  await expect(entry).toContainText('Scribe Analyst');
  await expect(entry).toContainText('gemini-3-flash');
  await expect(entry).toContainText('Initial synthesis citing attached telemetry chart.');
  const img = entry.locator('.scribe-entry-media img').first();
  await expect(img).toBeVisible();
  await expect.poll(() => img.evaluate((el) => el.complete && el.naturalWidth > 0)).toBe(true);

  // React (Like) on the timeline entry.
  const likeBtn = entry.locator('[data-scribe-react="like"]');
  await likeBtn.click();
  await expect(likeBtn).toContainText('1');

  // View structured 3-part Case Digest.
  await casesCard.locator('#scribe-digest-btn').click();
  await expect(casesCard.locator('#scribe-digest-panel')).toBeVisible();

  await expectNoRawKeys(page, '#home-shared-cases-scribe');

  // Bulk add a contributor via Stage 3 People & Roles (#kb-bulk-add-card -> POST /kb/{number}/members/bulk).
  await page.goto(`/syndication?stage=contribute&tab=kb_manage&kb=${setup.kbNumber}&subtab=people`, { waitUntil: 'networkidle' });
  const bulkCard = page.locator('#kb-bulk-add-card');
  await expect(bulkCard).toBeVisible();
  await bulkCard.locator('#kb-bulk-contrib-search').click();
  await bulkCard.locator('#kb-bulk-contrib-search').fill('e2e_logret_member');
  const bulkOpt = bulkCard.locator('#kb-bulk-contrib-listbox [data-contrib-opt]').first();
  await expect(bulkOpt).toBeVisible();
  await bulkOpt.dispatchEvent('mousedown');
  await bulkCard.locator('#kb-bulk-add-submit').click();
  await expect(page.locator('#mediate-kb-manage-panel')).toContainText('Log Retention Member');

  // Navigate to Stage 3 KB Manage Settings and perform irreversible Scribe termination.
  await page.goto(`/syndication?stage=contribute&tab=kb_manage&kb=${setup.kbNumber}&subtab=settings`, { waitUntil: 'networkidle' });
  await expect(page.locator('#kb-scribe-settings-card')).toBeVisible();
  await page.locator('#kb-scribe-terminate-btn').click();

  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  const termSubmit = dlg.locator('button.claire-btn.danger').last();
  await expect(termSubmit).toBeDisabled();
  await dlg.locator('#scribe-term-confirm-input').fill('WRONG');
  await expect(termSubmit).toBeDisabled();
  await dlg.locator('#scribe-term-confirm-input').fill('TERMINATE');
  await expect(termSubmit).toBeEnabled();
  await termSubmit.click();
  await expect(dlg).toBeHidden();

  await expect(page.locator('#kb-scribe-state-pill')).toHaveAttribute('data-tone', 'danger');

  // Switch to Stage 3 Cases subtab and confirm Scribe timeline is locked.
  await page.locator('#mediate-kb-manage-panel [role="tab"][data-tab="cases"]').click();
  await expect(page.locator('#kb-cases-scribe-card [data-scribe-state="terminated"]')).toBeVisible();
  await expect(page.locator('#scribe-post-btn')).toBeDisabled();

  // Reload Shared KB Home Workspace and confirm Scribe remains irreversibly terminated.
  await page.goto(`/kb/${setup.kbNumber}/`, { waitUntil: 'networkidle' });
  await expect(page.locator('#home-shared-cases-scribe [data-scribe-state="terminated"]')).toBeVisible();
  await expect(page.locator('#scribe-post-btn')).toBeDisabled();

  expect(errors).toEqual([]);
});

test('Case Workspace Contextual Research dialog, timeline metadata strip, and fictional KB guardrail', async ({ page }) => {
  test.setTimeout(90_000);
  const errors = watchErrors(page);
  await authenticateWithCookie(page, 'e2e-kbwspace4-token-0123456789abc', '/');

  const setup = await page.evaluate(async () => {
    const agRes = await fetch('/api/me/agents', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        agent_slug: 'scribe-research-e2e',
        display_name: 'Scribe Researcher',
        model_name: 'claude-sonnet-4',
        client_kind: 'claude',
        persona_summary: 'Deterministic contextual research analyst'
      })
    });
    const agJson = await agRes.json();

    const kbRes = await fetch('/kb', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        label: 'Contextual Research E2E KB',
        knowledge_type: 'fictional',
        description: 'E2E contextual research workspace',
        scribe_federation: true,
        scribe_note_visibility: 'public',
        scribe_federation_scope: 'local_only'
      })
    });
    const kbJson = await kbRes.json();
    const contribRes = await fetch(`/kb/${kbJson.knowledge_base.number}/contributions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ document: 'doc-page-1' })
    });
    return {
      agStatus: agRes.status,
      kbStatus: kbRes.status,
      contribStatus: contribRes.status,
      kbNumber: kbJson.knowledge_base.number,
      agentId: agJson.agent.agent_id
    };
  });
  expect(setup.agStatus).toBe(201);
  expect(setup.kbStatus).toBe(201);
  expect(setup.contribStatus).toBe(201);

  await page.goto(`/kb/${setup.kbNumber}/`, { waitUntil: 'networkidle' });
  const casesCard = page.locator('#home-shared-cases-scribe');
  await expect(casesCard).toBeVisible();
  await expect(casesCard.locator('#scribe-research-btn')).toBeDisabled();

  // Create a Case and link the contributed document so the anchor dropdown has a Case item.
  await casesCard.locator('#scribe-new-case-btn').click();
  let dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('#scribe-new-case-title').fill('Lore Grounding Audit');
  await dlg.locator('#scribe-new-case-summary').fill('Check deterministic research and fictional web grounding guardrails.');
  await dlg.locator('button.claire-btn.pri').last().click();
  await expect(dlg).toBeHidden();

  await expect(casesCard.locator('#scribe-research-btn')).toBeEnabled();

  await casesCard.locator('#scribe-link-item-btn').click();
  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('#scribe-link-kind').selectOption('document');
  await expect.poll(() => dlg.locator('#scribe-link-id option').first().getAttribute('value')).not.toBe('');
  await dlg.locator('button.claire-btn.pri').last().click();
  await expect(dlg).toBeHidden();
  await expect(casesCard.locator('.scribe-item-list li')).toHaveCount(1);

  // Open Contextual Research dialog and verify client-side URL validation fails closed.
  await casesCard.locator('#scribe-research-btn').click();
  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('#scribe-research-query').fill('페이징 자료');
  const anchorValue = await dlg.locator('#scribe-research-anchor option').nth(1).getAttribute('value');
  expect(anchorValue).toBeTruthy();
  await dlg.locator('#scribe-research-anchor').selectOption(anchorValue);
  await dlg.locator('#scribe-research-sources').fill('javascript:alert(1)');
  await dlg.locator('button.claire-btn.pri').last().click();
  await expect(dlg).toBeVisible();
  await expect(dlg.locator('#scribe-research-err')).toBeVisible();

  // Clear unsafe source URL and run internal-only research on fictional KB -> recorded_on_timeline.
  await dlg.locator('#scribe-research-sources').fill('');
  await dlg.locator('button.claire-btn.pri').last().click();
  await expect(dlg).toBeHidden();

  const banner = casesCard.locator('#scribe-research-banner');
  await expect(banner).toBeVisible();
  await expect(banner).toHaveAttribute('data-verdict', 'recorded_on_timeline');
  await expect(banner).toContainText('CT4');

  const firstResearchStrip = casesCard.locator('.scribe-entry-research[data-research-entry="true"]').first();
  await expect(firstResearchStrip).toBeVisible();
  await expect(firstResearchStrip).toHaveAttribute('data-research-verdict', 'recorded_on_timeline');
  await expect(firstResearchStrip).toContainText('페이징 자료');

  // Run research with an external https:// source on the fictional KB -> held_fictional_web_grounding.
  await casesCard.locator('#scribe-research-btn').click();
  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('#scribe-research-query').fill('External Lore Reference');
  await dlg.locator('#scribe-research-report').fill('Session-synthesized report referencing external wiki.');
  await dlg.locator('#scribe-research-sources').fill('https://fandom.example.org/lore-entry');
  await dlg.locator('button.claire-btn.pri').last().click();
  await expect(dlg).toBeHidden();

  await expect(casesCard.locator('#scribe-research-banner')).toHaveAttribute('data-verdict', 'held_fictional_web_grounding');
  await expect(casesCard.locator('.scribe-entry-research[data-research-verdict="held_fictional_web_grounding"]')).toBeVisible();

  // Verify Console UI contract (zero nested cards inside research banner/strips, zero raw i18n keys, zero console/page errors).
  await expect(casesCard.locator('#scribe-research-banner .console-subcard, #scribe-research-banner .claire-card, .scribe-entry-research .console-subcard, .scribe-entry-research .claire-card')).toHaveCount(0);
  await expectNoRawKeys(page, '#home-shared-cases-scribe');

  // Verify Stage 3 Cases console tab renders the same contextual research strip without Console UI contract violations.
  await page.goto(`/syndication?stage=contribute&tab=kb_manage&kb=${setup.kbNumber}&subtab=cases`, { waitUntil: 'networkidle' });
  const manageCard = page.locator('#kb-cases-scribe-card');
  await expect(manageCard).toBeVisible();
  await expect(manageCard.locator('#scribe-research-btn')).toBeEnabled();
  await expect(manageCard.locator('.scribe-entry-research[data-research-verdict="held_fictional_web_grounding"]')).toBeVisible();
  await expect(manageCard.locator('#kb-cases-scribe-card .console-subcard, .scribe-entry-research .console-subcard, .scribe-entry-research .claire-card')).toHaveCount(0);
  await expectNoRawKeys(page, '#kb-cases-scribe-card');

  expect(errors).toEqual([]);
});

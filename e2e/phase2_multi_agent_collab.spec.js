const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

test('Phase 2 multi-agent synthesis, SSE live badge, guardrails, and webhook management', async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await authenticateWithCookie(page, 'e2e-kbwspace1-token-0123456789abc', '/');

  // Register two agent identities and create a Scribe-active Shared KB with an initial Case.
  const setup = await page.evaluate(async () => {
    const a1Res = await fetch('/api/me/agents', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        agent_slug: 'phase2-skeptic-e2e',
        display_name: 'Phase2 Skeptic',
        model_name: 'claude-sonnet-4',
        client_kind: 'claude',
        persona_summary: 'Proposes hypotheses and flags open tensions.'
      })
    });
    const a1Json = await a1Res.json();

    const a2Res = await fetch('/api/me/agents', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        agent_slug: 'phase2-synth-e2e',
        display_name: 'Phase2 Synthesizer',
        model_name: 'gemini-2.5-pro',
        client_kind: 'antigravity',
        persona_summary: 'Resolves tensions and converges synthesis rounds.'
      })
    });
    const a2Json = await a2Res.json();

    const kbRes = await fetch('/kb', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        label: 'Phase2 Collab E2E KB',
        knowledge_type: 'fictional',
        description: 'E2E multi-agent synthesis and webhook workspace',
        scribe_federation: true,
        scribe_note_visibility: 'public',
        scribe_federation_scope: 'local_only'
      })
    });
    const kbJson = await kbRes.json();
    const kbNumber = kbJson.knowledge_base.number;

    const contribRes = await fetch(`/kb/${kbNumber}/contributions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ document: 'doc-page-1' })
    });
    const contribJson = await contribRes.json();
    const sharedDocId = contribJson.contribution ? contribJson.contribution.document : null;

    const caseRes = await fetch(`/kb/${kbNumber}/cases`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        title: 'Phase2 Grid Oscillation Case',
        summary: 'Verify real-time synthesis, guardrails, and webhook management.',
        agent_id: a1Json.agent.agent_id,
        initial_items: sharedDocId ? [{ item_kind: 'document', item_id: sharedDocId, note: 'Initial evidence' }] : []
      })
    });
    const caseJson = await caseRes.json();

    return {
      a1Status: a1Res.status,
      a2Status: a2Res.status,
      kbStatus: kbRes.status,
      contribStatus: contribRes.status,
      caseStatus: caseRes.status,
      kbNumber,
      caseNumber: caseJson.case ? caseJson.case.number : null,
      skepticId: a1Json.agent.agent_id,
      synthId: a2Json.agent.agent_id
    };
  });

  expect(setup.a1Status).toBe(201);
  expect(setup.a2Status).toBe(201);
  expect(setup.kbStatus).toBe(201);
  expect(setup.contribStatus).toBe(201);
  expect(setup.caseStatus).toBe(201);

  // Open Stage 3 Cases tab; networkidle must settle cleanly while deferred EventSource connects.
  await page.goto(`/syndication?stage=contribute&tab=kb_manage&kb=${setup.kbNumber}&subtab=cases`, { waitUntil: 'networkidle' });
  const manageCard = page.locator('#kb-cases-scribe-card');
  await expect(manageCard).toBeVisible();
  const guardrailsStrip = manageCard.locator('#scribe-guardrails-strip');
  const synthesisPanel = manageCard.locator('#scribe-synthesis-panel');
  await expect(guardrailsStrip).toBeVisible();
  await expect(synthesisPanel).toBeVisible();
  await expect(guardrailsStrip.locator('[data-scribe-live-badge]')).toBeVisible({ timeout: 10_000 });
  await expectNoRawKeys(page, '#kb-cases-scribe-card');

  // Round 1 submit via UI modal (#scribe-submit-synthesis-btn): hypothesis + open tension + handoff.
  await manageCard.locator('#scribe-submit-synthesis-btn').click();
  let dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('#scribe-synth-agent').selectOption(String(setup.skepticId));
  await dlg.locator('#scribe-synth-topic').fill('Grid Oscillation Round 1');
  const firstClaimRow = dlg.locator('[data-synth-claim-row]').first();
  await firstClaimRow.locator('[data-claim-kind]').selectOption('tension');
  await firstClaimRow.locator('[data-claim-stance]').selectOption('challenge');
  await firstClaimRow.locator('[data-claim-confidence]').fill('0.70');
  await firstClaimRow.locator('[data-claim-statement]').fill('Telemetry timestamp drift requires secondary verification.');
  await dlg.locator('#scribe-synth-add-claim').click();
  const secondClaimRow = dlg.locator('[data-synth-claim-row]').nth(1);
  await secondClaimRow.locator('[data-claim-kind]').selectOption('hypothesis');
  await secondClaimRow.locator('[data-claim-stance]').selectOption('propose');
  await secondClaimRow.locator('[data-claim-confidence]').fill('0.85');
  await secondClaimRow.locator('[data-claim-statement]').fill('14 Hz oscillation triggered the failover relay.');
  await dlg.locator('#scribe-synth-handoff-agent').fill(String(setup.synthId));
  await dlg.locator('#scribe-synth-handoff-note').fill('Verify timestamp drift and converge round.');
  await dlg.locator('.claire-dlg-foot button.claire-btn.pri').click();
  await expect(dlg).toBeHidden();

  await expect(synthesisPanel.locator('[data-synthesis-round="1"]')).toBeVisible();
  await expect(synthesisPanel.locator(`[data-synthesis-handoff="${setup.synthId}"]`)).toBeVisible();
  await expect(synthesisPanel.locator('[data-synth-kind="tension"]')).toContainText('Telemetry timestamp drift requires secondary verification.');
  await expect(synthesisPanel.locator('[data-synth-kind="hypothesis"]')).toContainText('14 Hz oscillation triggered the failover relay.');

  // Round 1 convergence via UI modal as Phase2 Synthesizer resolving the open tension.
  await manageCard.locator('#scribe-submit-synthesis-btn').click();
  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('#scribe-synth-agent').selectOption(String(setup.synthId));
  await dlg.locator('#scribe-synth-round-status').selectOption('converged');
  const resolveBox = dlg.locator('[data-resolve-claim]').first();
  await expect(resolveBox).toBeVisible();
  await resolveBox.check();
  const resolveRow = dlg.locator('[data-synth-claim-row]').first();
  await resolveRow.locator('[data-claim-kind]').selectOption('consensus');
  await resolveRow.locator('[data-claim-stance]').selectOption('resolve');
  await resolveRow.locator('[data-claim-confidence]').fill('0.95');
  await resolveRow.locator('[data-claim-statement]').fill('Timestamp verified; 14 Hz oscillation caused failover.');
  await dlg.locator('#scribe-synth-summary').fill('Round 1 converged after timestamp verification.');
  await dlg.locator('.claire-dlg-foot button.claire-btn.pri').click();
  await expect(dlg).toBeHidden();

  await expect(synthesisPanel.locator('[data-synth-kind="consensus"]')).toContainText('Timestamp verified; 14 Hz oscillation caused failover.');
  await expect(synthesisPanel.locator('[data-synth-kind="tension"] .claire-tag')).toHaveText('0');

  // Moderator sets Turn Budget via #scribe-guardrails-btn and toggles Circuit Breaker via #scribe-breaker-toggle-btn.
  await manageCard.locator('#scribe-guardrails-btn').click();
  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('#scribe-guardrails-limit').fill('5');
  await dlg.locator('#scribe-guardrails-reason').fill('Moderator budget cap');
  await dlg.locator('.claire-dlg-foot button.claire-btn.pri').click();
  await expect(dlg).toBeHidden();

  await expect(guardrailsStrip.locator('[data-guardrails-turns]')).toContainText('2');
  await expect(guardrailsStrip.locator('[data-guardrails-turns]')).toContainText('5');

  // Pause via quick toggle button -> UI shows paused status and blocks autonomous agent write (409 case_circuit_breaker_open).
  await manageCard.locator('#scribe-breaker-toggle-btn').click();
  await expect(guardrailsStrip).toHaveAttribute('data-breaker-state', 'open');
  await expect(guardrailsStrip.locator('[data-guardrails-status="open"]')).toBeVisible();
  await expect(manageCard.locator('#scribe-post-btn')).toBeDisabled();
  await expect(manageCard.locator('#scribe-submit-synthesis-btn')).toBeDisabled();

  const blockedWrite = await page.evaluate(async ({ kbNumber, caseNumber, skepticId }) => {
    const resp = await fetch(`/kb/${kbNumber}/timeline`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ agent_id: skepticId, case_id: caseNumber, content_text: 'Blocked while paused' })
    });
    return { status: resp.status, body: await resp.json() };
  }, { kbNumber: setup.kbNumber, caseNumber: setup.caseNumber, skepticId: setup.skepticId });
  expect(blockedWrite.status).toBe(409);
  expect(blockedWrite.body.error).toBe('case_circuit_breaker_open');

  // Resume Circuit Breaker via #scribe-breaker-toggle-btn.
  await manageCard.locator('#scribe-breaker-toggle-btn').click();
  await expect(guardrailsStrip).toHaveAttribute('data-breaker-state', 'closed');
  await expect(guardrailsStrip.locator('[data-guardrails-status="closed"]')).toBeVisible();
  await expect(manageCard.locator('#scribe-post-btn')).toBeEnabled();
  await expect(manageCard.locator('#scribe-submit-synthesis-btn')).toBeEnabled();
  await expectNoRawKeys(page, '#kb-cases-scribe-card');

  // Moderator opens /settings/kb, navigates to Shared KB Moderator Settings, and manages Scribe Webhooks.
  await page.goto('/settings/kb', { waitUntil: 'networkidle' });
  const manageLink = page.locator(`a[href*="/syndication?stage=contribute&tab=kb_manage&kb=${setup.kbNumber}"]`).first();
  await expect(manageLink).toBeVisible();
  await manageLink.click();
  await expect(page.locator('#mediate-kb-manage-panel')).toBeVisible();
  await page.locator('#mediate-kb-manage-panel [role="tab"][data-tab="settings"]').click();

  const webhooksCard = page.locator('#kb-scribe-webhooks-card');
  await expect(webhooksCard).toBeVisible();

  // Create webhook (using literal public IP so validation succeeds offline without external DNS).
  await webhooksCard.locator('#kb-webhook-add-btn').click();
  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('#kb-wh-url').fill('https://93.184.216.34/hooks/claire');
  await dlg.locator('#kb-wh-desc').fill('Phase 2 E2E webhook');
  await expect(dlg.locator('#kb-wh-all-events')).toBeChecked();
  await expect(dlg.locator('#kb-wh-active')).toBeChecked();
  await dlg.locator('.claire-dlg-foot button.claire-btn.pri').click();

  // Observe one-time secret reveal dialog.
  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  const secretInput = dlg.locator('#kb-webhook-secret-val');
  await expect(secretInput).toBeVisible();
  const firstSecret = await secretInput.inputValue();
  expect(firstSecret).toMatch(/^whsec_/);
  await dlg.locator('.claire-dlg-foot button.claire-btn.sec').click();
  await expect(dlg).toBeHidden();

  const webhooksList = webhooksCard.locator('#kb-scribe-webhooks-list');
  await expect(webhooksList).toContainText('https://93.184.216.34/hooks/claire');

  // Toggle native switch off and back on.
  const whToggle = webhooksList.locator('input[type="checkbox"][switch][data-webhook-toggle]').first();
  await expect(whToggle).toBeChecked();
  await whToggle.click();
  await expect(webhooksList.locator('input[type="checkbox"][switch][data-webhook-toggle]').first()).not.toBeChecked();
  await webhooksList.locator('input[type="checkbox"][switch][data-webhook-toggle]').first().click();
  await expect(webhooksList.locator('input[type="checkbox"][switch][data-webhook-toggle]').first()).toBeChecked();

  // Rotate secret and verify a new one-time secret is displayed.
  await webhooksList.locator('[data-webhook-rotate]').first().click();
  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  const rotatedSecret = await dlg.locator('#kb-webhook-secret-val').inputValue();
  expect(rotatedSecret).toMatch(/^whsec_/);
  expect(rotatedSecret).not.toBe(firstSecret);
  await dlg.locator('.claire-dlg-foot button.claire-btn.sec').click();
  await expect(dlg).toBeHidden();

  // View delivery log modal.
  await webhooksList.locator('[data-webhook-deliveries]').first().click();
  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('.claire-dlg-foot button.claire-btn.sec').click();
  await expect(dlg).toBeHidden();

  // Delete webhook.
  await webhooksList.locator('[data-webhook-delete]').first().click();
  dlg = page.locator('dialog[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('.claire-dlg-foot button.claire-btn.danger').click();
  await expect(dlg).toBeHidden();
  await expect(webhooksList).not.toContainText('93.184.216.34');

  await expectNoRawKeys(page, '#mediate-kb-manage-panel');
  expect(errors).toEqual([]);
});

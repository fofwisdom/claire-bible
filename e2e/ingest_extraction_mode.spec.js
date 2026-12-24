// The extraction choice of the ingest dialog (AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md decision AED4-rev) against the real E2E server: with an API, "Ingest now with the API" is first and checked, and "Wait for the agent client" is second; without an API, the queue of the agent client is the only choice. Each ingest request sends the choice in "extraction_mode".
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors, expectNoRawKeys } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

async function openIngestDialog(page) {
  await page.locator('#addbtn').click();
  await page.locator('#pop-ingest-menu [data-ingest-cmd="ingest"]').click();
  const modal = page.locator('#modal-ingest');
  await expect(modal).toBeVisible();
  return modal;
}

async function openReingestDialog(page) {
  await page.locator('#addbtn').click();
  await page.locator('#pop-ingest-menu [data-ingest-cmd="reingest"]').click();
  const modal = page.locator('#modal-reingest');
  await expect(modal).toBeVisible();
  return modal;
}

function extractionValues(modal) {
  return modal.locator('#ingest-extraction-grid input[name="ingest-extraction"]').evaluateAll((els) => els.map((el) => el.value));
}

test('with an API the dialog shows the API first and checked, then the agent client queue, and sends each choice', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  const bodies = [];
  const reingestBodies = [];
  page.on('request', (req) => {
    const pathname = new URL(req.url()).pathname;
    if (req.method() === 'POST' && pathname.endsWith('/ingest-stream')) bodies.push(JSON.parse(req.postData() || '{}'));
    if (req.method() === 'POST' && pathname.endsWith('/reingest-stream')) reingestBodies.push(JSON.parse(req.postData() || '{}'));
  });
  await authenticateOwner(page, 'ingestmode1');

  // The administrator has the server providers of the E2E server (mock): two choices, the API first and checked.
  let modal = await openIngestDialog(page);
  await expect.poll(() => extractionValues(modal)).toEqual(['provider', 'client']);
  await expect(modal.locator('#ingextraction-provider')).toBeChecked();
  await expect(modal.locator('label[for="ingextraction-provider"]')).toHaveText('API로 바로 적재');
  await expect(modal.locator('label[for="ingextraction-client"]')).toHaveText('에이전트 클라이언트 대기');
  await expect(modal.locator('#ingest-extraction-hint')).toBeHidden();
  await expect(modal.locator('#ingamount-standard')).toHaveCount(0);
  await expect(modal.locator('#ingamount-full')).toHaveCount(0);
  const apiOnly = modal.locator('fieldset[data-api-only]');
  await expect(apiOnly).toHaveCount(1);
  await expectNoRawKeys(page);

  // The queue of the agent client: effort does not apply. The server keeps the source in the queue.
  await modal.locator('label[for="ingextraction-client"]').click();
  // Playwright's toBeDisabled ignores a fieldset: the fieldset has the attribute, and its inputs are disabled.
  for (const fieldset of await apiOnly.all()) await expect(fieldset).toHaveAttribute('disabled', '');
  await expect(modal.locator('#ingeffort-default')).toBeDisabled();
  await modal.locator('#ingin').fill('Title: Queue note\nBody: a note that waits for the agent client of the owner.');
  await modal.locator('#btn-submit-ingest').click();
  const staged = page.locator('#panel #ingest-staged');
  await expect(staged).toBeVisible();
  await expect(staged).toContainText('에이전트 클라이언트 대기 중');
  await expect(page.locator('#panel')).toContainText('원문 전체가 잡 큐에서 기다립니다.');
  expect(bodies).toHaveLength(1);
  expect(bodies[0]).toMatchObject({ extraction_mode: 'client', full_content: true, renditions: [] });
  expect(bodies[0].effort).toBeUndefined();

  // A new dialog checks the API again (the default), and the API extracts at once.
  modal = await openIngestDialog(page);
  await expect(modal.locator('#ingextraction-provider')).toBeChecked();
  for (const fieldset of await apiOnly.all()) await expect(fieldset).not.toHaveAttribute('disabled', /.*/);
  await expect(modal.locator('#ingeffort-default')).toBeEnabled();
  await modal.locator('#ingin').fill('Title: API note\nBody: a note that the API of the server extracts at once.');
  await modal.locator('#btn-submit-ingest').click();
  await expect(page.locator('#panel h2')).toContainText('적재 완료');
  await expect(page.locator('#panel #ingest-staged')).toHaveCount(0);
  expect(bodies).toHaveLength(2);
  expect(bodies[1]).toMatchObject({ extraction_mode: 'provider', full_content: true, renditions: [] });

  // The reingest dialog also omits the amount selector and submits full_content: true.
  const reingestModal = await openReingestDialog(page);
  await expect(reingestModal.locator('#reingamount-standard')).toHaveCount(0);
  await expect(reingestModal.locator('#reingamount-full')).toHaveCount(0);
  await reingestModal.locator('#reingtarget').fill('Title: API note\nBody: a note that the API of the server extracts at once.');
  await reingestModal.locator('#btn-submit-reingest').click();
  await expect.poll(() => reingestBodies.length).toBe(1);
  expect(reingestBodies[0]).toMatchObject({ full_content: true });

  expect(errors).toEqual([]);
});

test('without an API ingest buttons, syndication one-stop bar, rendition add, and palette command stay visible but disabled', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  const ingestPosts = [];
  page.on('request', (req) => {
    const pathname = new URL(req.url()).pathname;
    if (req.method() === 'POST' && (pathname.endsWith('/ingest') || pathname.endsWith('/ingest-stream') || pathname.endsWith('/renditions'))) {
      ingestPosts.push(pathname);
    }
  });
  // An account without an API: GET stats gives only the queue (provider_policy: a member without a key and without a server tier).
  await page.route((u) => u.pathname.endsWith('/stats'), async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.extraction_modes = ['client'];
    await route.fulfill({ response, json: body });
  });
  await authenticateOwner(page, 'ingestmode2');

  // Seed one document first via the API mock? No — authenticateOwner starts on '/', let's check workspace first.
  const addBtn = page.locator('#addbtn');
  await expect(addBtn).toBeVisible();
  await expect(addBtn).toBeDisabled();
  await expect(addBtn).toHaveAttribute('aria-disabled', 'true');
  await addBtn.click({ force: true });
  await expect(page.locator('#pop-ingest-menu')).toBeHidden();
  await expect(page.locator('#modal-ingest')).toBeHidden();

  // Command palette shows the ingest command visible and disabled.
  await page.locator('#palettetrigger').click();
  await expect(page.locator('#cmdpalette')).toBeVisible();
  const ingestCmd = page.locator('#cmdpalette .cmd-palette-row', { hasText: '자료 수집' });
  await expect(ingestCmd).toBeVisible();
  await expect(ingestCmd).toBeDisabled();
  await expect(ingestCmd).toHaveAttribute('aria-disabled', 'true');
  await expect(ingestCmd).toContainText('API 프로바이더 필요');
  await ingestCmd.click({ force: true });
  await expect(page.locator('#modal-ingest')).toBeHidden();
  await page.keyboard.press('Escape');
  await expect(page.locator('#cmdpalette')).toBeHidden();
  await expectNoRawKeys(page);

  // Syndication: + 적재 button and one-stop bar remain visible and disabled.
  await page.goto('/syndication', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#addbtn')).toBeVisible();
  await expect(page.locator('#addbtn')).toBeDisabled();
  await expect(page.locator('#synd-onestop-bar')).toBeVisible();
  await expect(page.locator('#synd-onestop-target')).toHaveCount(0);
  await expect(page.locator('#synd-onestop-url')).toBeVisible();
  await expect(page.locator('#synd-onestop-url')).toBeDisabled();
  await expect(page.locator('#synd-onestop-submit')).toBeVisible();
  await expect(page.locator('#synd-onestop-submit')).toBeDisabled();
  await expect(page.locator('#synd-onestop-disabled-note')).toBeVisible();
  if (await page.locator('#kb-select-control').isVisible()) {
    await expect(page.locator('#kb-select-control')).toBeEnabled();
  }
  await page.locator('#synd-onestop-submit').click({ force: true });
  await expectNoRawKeys(page);

  // Console and public pages: + 적재 remains visible and disabled once /stats syncs.
  await page.goto('/settings/reader', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#addbtn')).toBeVisible();
  await expect(page.locator('#addbtn')).toBeDisabled();
  await expectNoRawKeys(page);

  await page.goto('/themes', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#addbtn')).toBeVisible();
  await expect(page.locator('#addbtn')).toBeDisabled();
  await expectNoRawKeys(page);

  expect(ingestPosts).toEqual([]);
  expect(errors).toEqual([]);
});

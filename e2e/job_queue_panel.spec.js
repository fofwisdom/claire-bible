const { test, expect } = require('@playwright/test');
const { watchErrors, expectNoRawKeys } = require('./support/console_pages');

// The PWA service worker intercepts fetch requests outside page.route(); block it like sibling specs.
test.use({ serviceWorkers: 'block' });

// Single-use login tokens in e2e/seed_db.py rotate on /?t=...; setting the seeded owner session cookie directly avoids token collisions across specs.
const OWNER_COOKIE_TOKEN = 'e2e-owner-token-0123456789abcdef';

function createInitialQueueState() {
  const now = Math.floor(Date.now() / 1000);
  return {
    max_slots: 4,
    busy_slots: 2,
    purge_allowed: true,
    counts: { running: 2, queued: 2, staged: 1, error: 1, done: 1 },
    server_time: now,
    items: [
      {
        id: 'job_9021',
        inbox_id: 9021,
        status: 'running',
        order: null,
        title: 'vLLM PagedAttention Architecture',
        source: 'web',
        kb_id: 0,
        kb_label: 'AI Infra',
        mode: 'provider',
        stage: 'resolve',
        stage_index: 2,
        msg: 'Resolving entities against knowledge graph',
        created_at: now - 40,
        updated_at: now - 10,
        document_id: null,
        doc_url: null,
        can_retry: false,
        can_cancel: true,
        can_purge: false,
        cancel_requested: false,
        claimed_active: false,
        claimed_by: null,
        lease_expires_at: null,
      },
      {
        id: 'job_9022',
        inbox_id: 9022,
        status: 'running',
        order: null,
        title: 'Popover and Anchor Positioning Guide',
        source: 'telegram',
        kb_id: 0,
        kb_label: 'Web Platform',
        mode: 'provider',
        stage: 'extract',
        stage_index: 1,
        msg: 'Extracting claims and entities',
        created_at: now - 25,
        updated_at: now - 5,
        document_id: null,
        doc_url: null,
        can_retry: false,
        can_cancel: true,
        can_purge: false,
        cancel_requested: false,
        claimed_active: false,
        claimed_by: null,
        lease_expires_at: null,
      },
      {
        id: 'inbox_9023',
        inbox_id: 9023,
        status: 'queued',
        order: 1,
        title: 'PostgreSQL 18 Async IO Benchmark',
        source: 'web',
        kb_id: 0,
        kb_label: 'Database',
        mode: 'provider',
        stage: 'fetch',
        stage_index: 0,
        msg: 'Waiting for next free slot',
        created_at: now - 20,
        updated_at: now - 20,
        document_id: null,
        doc_url: null,
        can_retry: false,
        can_cancel: true,
        can_purge: false,
        cancel_requested: false,
        claimed_active: false,
        claimed_by: null,
        lease_expires_at: null,
      },
      {
        id: 'inbox_9024',
        inbox_id: 9024,
        status: 'queued',
        order: 2,
        title: 'Fedify ActivityPub Retry Strategy',
        source: 'feed',
        kb_id: 0,
        kb_label: 'Federation',
        mode: 'provider',
        stage: 'fetch',
        stage_index: 0,
        msg: 'Queued from feed poll',
        created_at: now - 50,
        updated_at: now - 50,
        document_id: null,
        doc_url: null,
        can_retry: false,
        can_cancel: true,
        can_purge: false,
        cancel_requested: false,
        claimed_active: false,
        claimed_by: null,
        lease_expires_at: null,
      },
      {
        id: 'inbox_9025',
        inbox_id: 9025,
        status: 'staged',
        order: null,
        title: 'Private Design Notes for Agent Plugin',
        source: 'mcp',
        kb_id: 0,
        kb_label: 'Personal KB',
        mode: 'client',
        stage: 'fetch',
        stage_index: 0,
        msg: 'Source stored and waiting for agent plugin extraction',
        created_at: now - 180,
        updated_at: now - 180,
        document_id: null,
        doc_url: null,
        can_retry: false,
        can_cancel: true,
        can_purge: false,
        cancel_requested: false,
        claimed_active: false,
        claimed_by: null,
        lease_expires_at: null,
      },
      {
        id: 'inbox_501',
        inbox_id: 501,
        status: 'error',
        order: null,
        title: 'https://media.example.org/broken-lecture.mp4',
        source: 'telegram',
        kb_id: 0,
        kb_label: 'Lecture Notes',
        mode: 'provider',
        stage: 'extract',
        stage_index: 1,
        msg: 'video_stt_failed: no captions or audio stream',
        created_at: now - 300,
        updated_at: now - 240,
        document_id: null,
        doc_url: null,
        can_retry: true,
        can_cancel: true,
        can_purge: false,
        cancel_requested: false,
        claimed_active: false,
        claimed_by: null,
        lease_expires_at: null,
      },
      {
        id: 'inbox_500',
        inbox_id: 500,
        status: 'done',
        order: null,
        title: '테스트 문서 1 (핵심 개념)',
        source: 'web',
        kb_id: 0,
        kb_label: '기본',
        mode: 'provider',
        stage: 'done',
        stage_index: 4,
        msg: 'Ingested and committed',
        created_at: now - 600,
        updated_at: now - 540,
        document_id: 'doc-1',
        doc_url: '/silvercord/23456789abcdefgh',
        can_retry: false,
        can_cancel: false,
        can_purge: true,
        cancel_requested: false,
        claimed_active: false,
        claimed_by: null,
        lease_expires_at: null,
      },
    ],
  };
}

function recomputeCounts(state) {
  state.counts = { running: 0, queued: 0, staged: 0, error: 0, done: 0 };
  state.items.forEach((it) => {
    if (Object.prototype.hasOwnProperty.call(state.counts, it.status)) {
      state.counts[it.status] += 1;
    }
  });
  state.busy_slots = state.counts.running;
}

async function installQueueRoutes(page, state, impactMap = {}) {
  const retryCalls = [];
  const cancelCalls = [];
  const jobCancelCalls = [];
  await page.route('**/api/me/job-queue', async (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(state) });
  });
  await page.route('**/api/me/job-queue/*/retry', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    const url = new URL(route.request().url());
    const match = url.pathname.match(/\/api\/me\/job-queue\/(\d+)\/retry$/);
    const inboxId = match ? Number(match[1]) : 0;
    retryCalls.push(inboxId);
    const target = state.items.find((it) => it.inbox_id === inboxId);
    if (!target) {
      return route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: 'not_found' }) });
    }
    const maxOrder = state.items.reduce((acc, it) => (it.status === 'queued' && typeof it.order === 'number' && it.order > acc ? it.order : acc), 0);
    target.status = 'queued';
    target.order = maxOrder + 1;
    target.stage = 'fetch';
    target.stage_index = 0;
    target.can_retry = false;
    target.can_cancel = true;
    target.msg = 'Re-queued for ingest';
    target.updated_at = Math.floor(Date.now() / 1000);
    recomputeCounts(state);
    return route.fulfill({ status: 202, contentType: 'application/json', body: JSON.stringify({ ok: true, inbox_id: inboxId, status: 'queued' }) });
  });
  await page.route('**/api/me/job-queue/*/cancel', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    const url = new URL(route.request().url());
    const match = url.pathname.match(/\/api\/me\/job-queue\/(\d+)\/cancel$/);
    const inboxId = match ? Number(match[1]) : 0;
    const body = route.request().postDataJSON() || {};
    cancelCalls.push({ inboxId, body });
    const target = state.items.find((it) => it.inbox_id === inboxId);
    if (!target) {
      return route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: 'not_found' }) });
    }
    if (body.dry_run) {
      const customImpact = impactMap[inboxId] || {};
      const payload = {
        dry_run: true,
        mode: target.status === 'done' ? 'document_purge' : target.status === 'staged' ? 'staged_cancel' : 'inbox_cancel',
        inbox_id: inboxId,
        document_id: target.document_id,
        purged_count: target.status === 'done' || target.status === 'staged' ? 1 : 0,
        orphan_entities_count: 0,
        shared_entities_count: 0,
        orphan_relations_count: 0,
        disk_files_count: target.status === 'done' || target.status === 'staged' ? 1 : 0,
        federation_objects_count: 0,
        claimed_active: Boolean(target.claimed_active),
        claimed_by: target.claimed_by,
        lease_expires_at: target.lease_expires_at,
        will_queue: Boolean(target.willQueue),
        tombstone: Boolean(body.tombstone),
        ...customImpact,
      };
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) });
    }
    if (target.status === 'staged' && target.claimed_active && !body.force) {
      return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ error: 'staged_claim_active', claimed_by: target.claimed_by }) });
    }
    if (target.willQueue) {
      target.status = 'queued';
      target.stage = 'cancelling';
      target.cancel_queued = true;
      target.can_cancel = false;
      target.can_retry = false;
      target.can_purge = false;
      target.msg = '';
      target.order = 1;
      let qOrd = 2;
      state.items.filter((it) => it.status === 'queued' && it.inbox_id !== inboxId).forEach((it) => { it.order = qOrd++; });
      recomputeCounts(state);
      return route.fulfill({ status: 202, contentType: 'application/json', body: JSON.stringify({ ok: true, action: 'cancel_queued', inbox_id: inboxId, document_id: target.document_id, tombstone: Boolean(body.tombstone), queued: true }) });
    }
    state.items = state.items.filter((it) => it.inbox_id !== inboxId);
    let qOrd = 1;
    state.items.filter((it) => it.status === 'queued').forEach((it) => { it.order = qOrd++; });
    recomputeCounts(state);
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, action: target.status === 'done' ? 'purged_document' : 'cancelled', inbox_id: inboxId, tombstone: Boolean(body.tombstone) }) });
  });
  await page.route('**/api/me/job-queue/jobs/*/cancel', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    const url = new URL(route.request().url());
    const match = url.pathname.match(/\/api\/me\/job-queue\/jobs\/([^/]+)\/cancel$/);
    const jobId = match ? decodeURIComponent(match[1]) : '';
    const body = route.request().postDataJSON() || {};
    jobCancelCalls.push({ jobId, body });
    const target = state.items.find((it) => it.id === jobId);
    if (!target) {
      return route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: 'not_found' }) });
    }
    target.cancel_requested = true;
    target.can_cancel = false;
    return route.fulfill({ status: 202, contentType: 'application/json', body: JSON.stringify({ ok: true, action: 'cancel_requested', job_id: jobId, tombstone: Boolean(body.tombstone) }) });
  });
  return { retryCalls, cancelCalls, jobCancelCalls };
}

async function expectUnifiedSlotMeter(pop, expectedBusy, expectedMax) {
  const meter = pop.locator('#queue-slot-meter');
  await expect(meter).toBeVisible();
  await expect(meter.locator('#queue-slot-label')).toHaveText(new RegExp(`^(?:슬롯|Slots) ${expectedBusy}\\/${expectedMax}$`));
  await expect(meter.locator('.slot-cell')).toHaveCount(expectedMax);
  await expect(meter.locator('.slot-cell.is-busy')).toHaveCount(expectedBusy);
}

async function expectZeroOverflow(page, pop, label) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow, `${label} document horizontal overflow`).toBeLessThanOrEqual(0);
  const popOverflow = await pop.evaluate((el) => el.scrollWidth - el.clientWidth);
  expect(popOverflow, `${label} popover horizontal overflow`).toBeLessThanOrEqual(0);
}

test('ingest queue panel supports Option A ledger, Option C compact persistence, retry, themes, and mobile layout', async ({ browser, baseURL }) => {
  const targetOrigin = new URL(baseURL || 'http://127.0.0.1:8766/').origin;
  const context = await browser.newContext({ serviceWorkers: 'block', locale: 'ko-KR' });
  await context.addCookies([{ name: 'claire_session', value: OWNER_COOKIE_TOKEN, url: targetOrigin }]);
  const page = await context.newPage();
  const errors = watchErrors(page);
  const state = createInitialQueueState();
  const { retryCalls } = await installQueueRoutes(page, state);

  await page.setViewportSize({ width: 1360, height: 800 });
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');

  const queueBtn = page.locator('#queuebtn');
  const pop = page.locator('#pop-queue');
  await expect(queueBtn).toBeVisible();
  await expect(page.locator('#notifybtn')).toBeVisible();
  await expect(page.locator('#queue-count')).toHaveText('5');
  await expect(page.locator('#queue-live-dot')).toBeVisible();

  // Verify #queuebtn sits to the right of #notifybtn and to the left of #hamburger-btn.
  const barOrder = await page.evaluate(() => {
    const notify = document.getElementById('notifybtn').getBoundingClientRect();
    const queue = document.getElementById('queuebtn').getBoundingClientRect();
    const menu = document.getElementById('hamburger-btn').getBoundingClientRect();
    return { notifyRight: Math.round(notify.right), queueLeft: Math.round(queue.left), queueRight: Math.round(queue.right), menuLeft: Math.round(menu.left) };
  });
  expect(barOrder.queueLeft).toBeGreaterThanOrEqual(barOrder.notifyRight);
  expect(barOrder.menuLeft).toBeGreaterThanOrEqual(barOrder.queueRight);

  // Open #pop-queue from #queuebtn and verify Option A (ledger) is the default view.
  await queueBtn.click();
  await expect(pop).toBeVisible();
  await expect.poll(() => pop.evaluate((el) => el.matches(':popover-open'))).toBe(true);
  await expect(pop).toHaveAttribute('data-queue-view', 'ledger');
  await expectUnifiedSlotMeter(pop, 2, 4);
  await expectNoRawKeys(page, '#pop-queue');
  await expect.poll(async () => {
    const b = await pop.boundingBox();
    return b ? Math.round(b.width) : 0;
  }).toBe(480);
  const boxA = await pop.boundingBox();
  expect(boxA).not.toBeNull();

  // Verify #queue-view-toggle is directly left of #queue-close-btn.
  const headLayout = await page.evaluate(() => {
    const toggle = document.getElementById('queue-view-toggle');
    const closeBtn = document.getElementById('queue-close-btn');
    const tRect = toggle.getBoundingClientRect();
    const cRect = closeBtn.getBoundingClientRect();
    return {
      isDirectPrevSibling: toggle.nextElementSibling === closeBtn,
      toggleRight: Math.round(tRect.right),
      closeLeft: Math.round(cRect.left),
      sameRow: Math.abs(tRect.top - cRect.top) < 6,
    };
  });
  expect(headLayout.isDirectPrevSibling).toBe(true);
  expect(headLayout.toggleRight).toBeLessThanOrEqual(headLayout.closeLeft);
  expect(headLayout.sameRow).toBe(true);

  // Verify Option A 5-tab tablist filtering (all, active, staged, error, done), single-row fit, #1 queued ordinal pill, <progress> bar, and retry action.
  const tablist = pop.locator('#queue-filter-bar [role="tablist"]');
  const tabs = tablist.locator('[role="tab"]');
  await expect(tabs).toHaveCount(5);
  await expect(tabs.nth(0)).toHaveText(/^(전체|All)/);
  await expect(tabs.nth(1)).toHaveText(/^(진행·대기|Active)/);
  await expect(tabs.nth(2)).toHaveText(/^(에이전트|Agent)/);
  await expect(tabs.nth(3)).toHaveText(/^(오류|Errors)/);
  await expect(tabs.nth(4)).toHaveText(/^(완료|Done)/);
  await expect(tabs.nth(3).locator('.q-tab-cnt.is-error')).toHaveCount(1);
  const tablistOverflow = await tablist.evaluate((el) => el.scrollWidth - el.clientWidth);
  expect(tablistOverflow, 'Option A 5-tab bar horizontal overflow').toBeLessThanOrEqual(0);

  await expect(pop.locator('.qa-row.st-queued .qa-order-pill').first()).toHaveText('#1');
  const firstProgress = pop.locator('.qa-row.st-running progress.q-progress').first();
  await expect(firstProgress).toHaveAttribute('max', '5');
  await expect(firstProgress).toHaveAttribute('value', '3');

  await tabs.nth(1).click();
  await expect(tabs.nth(1)).toHaveAttribute('aria-selected', 'true');
  await expect(pop.locator('.qa-row.st-running')).toHaveCount(2);
  await expect(pop.locator('.qa-row.st-queued')).toHaveCount(2);
  await expect(pop.locator('.qa-row.st-staged')).toHaveCount(0);

  await tabs.nth(2).click();
  await expect(pop.locator('.qa-row.st-staged')).toHaveCount(1);
  await expect(pop.locator('.qa-row.st-running')).toHaveCount(0);

  await tabs.nth(3).click();
  await expect(pop.locator('.qa-row.st-error')).toHaveCount(1);
  await expect(pop.locator('.qa-row.st-done')).toHaveCount(0);

  await tabs.nth(4).click();
  await expect(pop.locator('.qa-row.st-done')).toHaveCount(1);
  await expect(pop.locator('.qa-row.st-error')).toHaveCount(0);

  // Retry failed item inbox_501 from the Errors tab and verify POST /api/me/job-queue/501/retry moves it to queued #3.
  await tabs.nth(3).click();
  const retryBtn = pop.locator('.qa-row.st-error .q-btn-danger');
  await expect(retryBtn).toBeVisible();
  await retryBtn.click();
  await expect.poll(() => retryCalls.slice()).toEqual([501]);
  await tabs.nth(0).click();
  await expect(pop.locator('.qa-row.st-error')).toHaveCount(0);
  await expect(tabs.nth(3).locator('.q-tab-cnt.is-error')).toHaveCount(0);
  await expect(pop.locator('.qa-row.st-queued')).toHaveCount(3);
  await expect(pop.locator('.qa-row.st-queued .qa-order-pill').nth(2)).toHaveText('#3');

  // Check zero overflow in Light theme Option A before switching to Option C.
  await expect(page.locator('html')).toHaveAttribute('data-color-scheme', 'light');
  await expectZeroOverflow(page, pop, 'desktop light ledger');

  // Switch to Option C (compact) and verify identical width, unified slot meter, dense rows, inline expand, and persistence across reload.
  const viewToggle = page.locator('#queue-view-toggle');
  await viewToggle.click();
  await expect(pop).toHaveAttribute('data-queue-view', 'compact');
  await expect(viewToggle).toHaveAttribute('aria-pressed', 'true');
  await expect.poll(async () => {
    const b = await pop.boundingBox();
    return b ? Math.round(b.width) : 0;
  }).toBe(480);
  const boxC = await pop.boundingBox();
  expect(boxC).not.toBeNull();
  expect(Math.abs(boxA.width - boxC.width)).toBeLessThanOrEqual(1);
  await expectUnifiedSlotMeter(pop, 2, 4);
  await expect(pop.locator('.qc-chips .qc-chip-btn')).toHaveCount(6);
  await expect(pop.locator('.qc-row')).toHaveCount(7);

  const firstCompactRow = pop.locator('.qc-row .qc-row-btn').first();
  await expect(firstCompactRow).toHaveAttribute('aria-expanded', 'false');
  await firstCompactRow.click();
  await expect(firstCompactRow).toHaveAttribute('aria-expanded', 'true');
  await expect(pop.locator('.qc-row .qc-detail').first()).toBeVisible();
  await expect.poll(() => page.evaluate(() => localStorage.getItem('claireQueueViewMode'))).toBe('compact');
  await expectZeroOverflow(page, pop, 'desktop light compact');

  // Reload page and confirm Option C mode persisted from localStorage.
  await page.reload({ waitUntil: 'domcontentloaded' });
  await expect(queueBtn).toBeVisible();
  await queueBtn.click();
  await expect(pop).toBeVisible();
  await expect(pop).toHaveAttribute('data-queue-view', 'compact');
  await expect(viewToggle).toHaveAttribute('aria-pressed', 'true');
  await expectUnifiedSlotMeter(pop, 2, 4);

  // Switch to Dark theme in Option C, then back to Option A in Dark theme, and check zero overflow.
  await page.keyboard.press('Escape');
  await expect.poll(() => pop.evaluate((el) => el.matches(':popover-open'))).toBe(false);
  await page.locator('#hamburger-btn').click();
  await expect(page.locator('#pop-hamburger-menu #color-scheme-btn')).toBeVisible();
  await page.locator('#pop-hamburger-menu #color-scheme-btn').click();
  await expect(page.locator('html')).toHaveAttribute('data-color-scheme', 'dark');

  await queueBtn.click();
  await expect(pop).toBeVisible();
  await expect(pop).toHaveAttribute('data-queue-view', 'compact');
  await expectZeroOverflow(page, pop, 'desktop dark compact');

  await viewToggle.click();
  await expect(pop).toHaveAttribute('data-queue-view', 'ledger');
  await expect(viewToggle).toHaveAttribute('aria-pressed', 'false');
  await expect.poll(() => page.evaluate(() => localStorage.getItem('claireQueueViewMode'))).toBe('ledger');
  await expectZeroOverflow(page, pop, 'desktop dark ledger');

  // Close with #queue-close-btn.
  await page.locator('#queue-close-btn').click();
  await expect.poll(() => pop.evaluate((el) => el.matches(':popover-open'))).toBe(false);

  // Narrow mobile viewport (375x812) in Dark and Light themes must have zero horizontal overflow.
  await page.setViewportSize({ width: 375, height: 812 });
  await queueBtn.click();
  await expect(pop).toBeVisible();
  await expectZeroOverflow(page, pop, 'mobile dark ledger');

  await viewToggle.click();
  await expect(pop).toHaveAttribute('data-queue-view', 'compact');
  await expectZeroOverflow(page, pop, 'mobile dark compact');

  await page.keyboard.press('Escape');
  await expect.poll(() => pop.evaluate((el) => el.matches(':popover-open'))).toBe(false);
  await page.locator('#hamburger-btn').click();
  await expect(page.locator('#pop-hamburger-menu #color-scheme-btn')).toBeVisible();
  await page.locator('#pop-hamburger-menu #color-scheme-btn').click();
  await expect(page.locator('html')).toHaveAttribute('data-color-scheme', 'light');

  await queueBtn.click();
  await expect(pop).toBeVisible();
  await expectZeroOverflow(page, pop, 'mobile light compact');
  await viewToggle.click();
  await expect(pop).toHaveAttribute('data-queue-view', 'ledger');
  await expectZeroOverflow(page, pop, 'mobile light ledger');

  await context.close();
  expect(errors).toEqual([]);
});

test('ingest queue panel supports Stage 1 and Stage 2 cancel and purge flows in Option A and Option C', async ({ browser, baseURL }) => {
  const targetOrigin = new URL(baseURL || 'http://127.0.0.1:8766/').origin;
  const context = await browser.newContext({ serviceWorkers: 'block', locale: 'ko-KR' });
  await context.addCookies([{ name: 'claire_session', value: OWNER_COOKIE_TOKEN, url: targetOrigin }]);
  const page = await context.newPage();
  const errors = watchErrors(page);
  const state = createInitialQueueState();
  const stagedItem = state.items.find((it) => it.inbox_id === 9025);
  stagedItem.claimed_active = true;
  stagedItem.claimed_by = 'antigravity-agent';
  stagedItem.lease_expires_at = Math.floor(Date.now() / 1000) + 300;
  const errItem = state.items.find((it) => it.inbox_id === 501);
  errItem.document_id = 'doc-err-partial';
  errItem.willQueue = true;

  const impactMap = {
    500: {
      purged_count: 1,
      orphan_entities_count: 3,
      shared_entities_count: 2,
      orphan_relations_count: 4,
      disk_files_count: 2,
      federation_objects_count: 1,
    },
  };
  const { cancelCalls, jobCancelCalls } = await installQueueRoutes(page, state, impactMap);

  await page.setViewportSize({ width: 1360, height: 800 });
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');

  const queueBtn = page.locator('#queuebtn');
  const pop = page.locator('#pop-queue');
  const modal = page.locator('#modal-queue-cancel');
  await expect(queueBtn).toBeVisible();
  await queueBtn.click();
  await expect(pop).toBeVisible();
  await expect(pop).toHaveAttribute('data-queue-view', 'ledger');

  // 1. Cancel a queued item in Option A: dry_run=true on open, then dry_run=false, tombstone=false on confirm.
  const firstQueuedRow = pop.locator('.qa-row.st-queued').first();
  await firstQueuedRow.locator('[data-queue-action="cancel-inbox"]').click();
  await expect(modal).toBeVisible();
  await expectNoRawKeys(page, '#modal-queue-cancel');

  // #modal-queue-cancel must live outside header.appbar so header.appbar keeps zero <input> elements.
  const headerCheck = await page.evaluate(() => ({
    appbarInputs: document.querySelectorAll('header.appbar input').length,
    modalInsideAppbar: Boolean(document.querySelector('header.appbar #modal-queue-cancel')),
  }));
  expect(headerCheck.appbarInputs).toBe(0);
  expect(headerCheck.modalInsideAppbar).toBe(false);

  await expect.poll(() => cancelCalls.some((c) => c.inboxId === 9023 && c.body.dry_run === true)).toBe(true);
  const tombChk = page.locator('#queue-cancel-tombstone');
  await expect(tombChk).not.toBeChecked();
  await page.locator('#queue-cancel-confirm').click();
  await expect.poll(() => cancelCalls.some((c) => c.inboxId === 9023 && c.body.dry_run === false && c.body.tombstone === false)).toBe(true);
  await expect(modal).toBeHidden();
  await expect(pop).toBeVisible();
  await expect(pop.locator('.qa-row.st-queued')).toHaveCount(1);

  // 2. Staged item with claimed_active=true shows warning badge and locks confirm until #queue-cancel-force is checked.
  const stagedRow = pop.locator('.qa-row.st-staged').first();
  await expect(stagedRow.locator('.q-chip.is-cancelling')).toContainText(/에이전트 추출 중|Agent extracting/);
  await stagedRow.locator('[data-queue-action="cancel-staged"]').click();
  await expect(modal).toBeVisible();
  await expect.poll(() => cancelCalls.some((c) => c.inboxId === 9025 && c.body.dry_run === true)).toBe(true);
  const confirmBtn = page.locator('#queue-cancel-confirm');
  const forceChk = page.locator('#queue-cancel-force');
  await expect(page.locator('#queue-cancel-warn')).toBeVisible();
  await expect(page.locator('#queue-cancel-warn')).toContainText('antigravity-agent');
  await expect(confirmBtn).toBeDisabled();
  await forceChk.check();
  await expect(confirmBtn).toBeEnabled();
  await confirmBtn.click();
  await expect.poll(() => cancelCalls.some((c) => c.inboxId === 9025 && c.body.dry_run === false && c.body.force === true)).toBe(true);
  await expect(modal).toBeHidden();
  await expect(pop).toBeVisible();
  await expect(pop.locator('.qa-row.st-staged')).toHaveCount(0);

  // 3. Done item purge shows Dry-Run impact counts and tombstone unchecked by default.
  const doneRow = pop.locator('.qa-row.st-done').first();
  await doneRow.locator('[data-queue-action="purge-done"]').click();
  await expect(modal).toBeVisible();
  await expect.poll(() => cancelCalls.some((c) => c.inboxId === 500 && c.body.dry_run === true)).toBe(true);
  const impactCells = page.locator('#queue-cancel-impact .queue-impact-cell strong');
  await expect(impactCells).toHaveCount(5);
  await expect(impactCells.nth(0)).toHaveText('1');
  await expect(impactCells.nth(1)).toHaveText('3');
  await expect(impactCells.nth(2)).toHaveText('2');
  await expect(impactCells.nth(3)).toHaveText('4');
  await expect(impactCells.nth(4)).toHaveText('2');
  await expect(page.locator('#queue-cancel-warn')).toBeVisible();
  await expect(tombChk).not.toBeChecked();
  await tombChk.check();
  await confirmBtn.click();
  await expect.poll(() => cancelCalls.some((c) => c.inboxId === 500 && c.body.dry_run === false && c.body.tombstone === true)).toBe(true);
  await expect(modal).toBeHidden();
  await expect(pop).toBeVisible();
  await expect(pop.locator('.qa-row.st-done')).toHaveCount(0);

  // 4. Running item cancel posts to /jobs/{job_id}/cancel, shows cancelling badge, and hides cancel button.
  const firstRunningRow = pop.locator('.qa-row.st-running').first();
  await firstRunningRow.locator('[data-queue-action="cancel-running"]').click();
  await expect(modal).toBeVisible();
  await expect(tombChk).not.toBeChecked();
  await confirmBtn.click();
  await expect.poll(() => jobCancelCalls.some((c) => c.jobId === 'job_9021' && c.body.tombstone === false)).toBe(true);
  await expect(modal).toBeHidden();
  await expect(pop).toBeVisible();
  await expect(firstRunningRow.locator('.q-chip.is-cancelling')).toContainText(/중단 예약됨|Cancel requested/);
  await expect(firstRunningRow.locator('[data-queue-action="cancel-running"]')).toHaveCount(0);

  // 4b. Cancelling a document-backed error item while an active job runs shows #queue-cancel-info and returns 202 cancel_queued.
  const optionATabs = pop.locator('#queue-filter-bar [role="tab"]');
  await optionATabs.nth(3).click();
  const errRow = pop.locator('.qa-row.st-error').first();
  await errRow.locator('[data-queue-action="cancel-inbox"]').click();
  await expect(modal).toBeVisible();
  await expect.poll(() => cancelCalls.some((c) => c.inboxId === 501 && c.body.dry_run === true)).toBe(true);
  await expect(page.locator('#queue-cancel-info')).toBeVisible();
  await expect(page.locator('#queue-cancel-info')).toContainText(/대기열에 등록|queue this cancellation/);
  await expectNoRawKeys(page, '#modal-queue-cancel');
  await confirmBtn.click();
  await expect.poll(() => cancelCalls.some((c) => c.inboxId === 501 && c.body.dry_run === false)).toBe(true);
  await expect(modal).toBeHidden();
  await expect(pop).toBeVisible();
  await optionATabs.nth(0).click();
  await expect(pop.locator('.qa-row.st-queued .q-chip.is-cancelling').first()).toContainText(/취소 대기 중|Cancel queued/);
  await expectNoRawKeys(page, '#pop-queue');
  await expectZeroOverflow(page, pop, 'desktop light ledger cancel_queued');

  // 5. Switch to Option C: collapsed rows have zero action buttons and show cancelling/cancel_queued badges; expanded rows expose actions inside .qc-detail-actions.
  await page.locator('#queue-view-toggle').click();
  await expect(pop).toHaveAttribute('data-queue-view', 'compact');
  await expect(pop.locator('.qc-row .qc-row-btn [data-queue-action]')).toHaveCount(0);
  await expect(pop.locator('.qc-row.st-running .qc-title-row .q-chip.is-cancelling').first()).toContainText(/중단 예약됨|Cancel requested/);
  await expect(pop.locator('.qc-row.st-queued .qc-title-row .q-chip.is-cancelling').first()).toContainText(/취소 대기 중|Cancel queued/);
  await expectNoRawKeys(page, '#pop-queue');
  await expectZeroOverflow(page, pop, 'desktop light compact cancel_queued');

  const secondRunningBtn = pop.locator('.qc-row.st-running .qc-row-btn').nth(1);
  await secondRunningBtn.click();
  await expect(secondRunningBtn).toHaveAttribute('aria-expanded', 'true');
  const secondRunningDetailActions = pop.locator('.qc-row.st-running').nth(1).locator('.qc-detail-actions');
  await expect(secondRunningDetailActions.locator('[data-queue-action="cancel-running"]')).toBeVisible();
  await secondRunningDetailActions.locator('[data-queue-action="cancel-running"]').click();
  await expect(modal).toBeVisible();
  await confirmBtn.click();
  await expect.poll(() => jobCancelCalls.some((c) => c.jobId === 'job_9022')).toBe(true);
  await expect(modal).toBeHidden();
  await expect(pop.locator('.qc-row.st-running').nth(1).locator('.q-chip.is-cancelling')).toContainText(/중단 예약됨|Cancel requested/);

  const headerCheckAfter = await page.evaluate(() => ({
    appbarInputs: document.querySelectorAll('header.appbar input').length,
    modalInsideAppbar: Boolean(document.querySelector('header.appbar #modal-queue-cancel')),
  }));
  expect(headerCheckAfter.appbarInputs).toBe(0);
  expect(headerCheckAfter.modalInsideAppbar).toBe(false);

  await context.close();
  expect(errors).toEqual([]);
});

test('ingest queue panel renders rendition jobs, masked private items, rendition retry/cancel, and /admin/server lock health card', async ({ browser, baseURL }) => {
  const targetOrigin = new URL(baseURL || 'http://127.0.0.1:8766/').origin;
  const context = await browser.newContext({ serviceWorkers: 'block', locale: 'ko-KR' });
  await context.addCookies([{ name: 'claire_session', value: OWNER_COOKIE_TOKEN, url: targetOrigin }]);
  const page = await context.newPage();
  const errors = watchErrors(page);
  const now = Math.floor(Date.now() / 1000);
  const state = createInitialQueueState();
  state.items.forEach((it) => {
    it.is_mine = true;
    it.owner_username = 'e2eadmin';
    it.owner_display_name = 'Admin';
  });
  state.items.push(
    {
      id: 'masked:secret999',
      job_kind: 'inbox',
      redacted: true,
      is_mine: false,
      owner_username: 'bob',
      owner_display_name: 'Bob',
      inbox_id: null,
      rendition_job_id: null,
      status: 'running',
      order: null,
      title: '비공개 지식베이스 적재 진행 중',
      source: 'private',
      kb_id: null,
      kb_label: '',
      mode: 'provider',
      stage: 'extract',
      stage_index: 1,
      msg: '',
      created_at: now - 12,
      updated_at: now - 3,
      document_id: null,
      doc_url: null,
      can_retry: false,
      can_cancel: false,
      can_purge: false,
      cancel_requested: false,
      waiting_parent: false,
    },
    {
      id: 'masked:done_bob',
      job_kind: 'inbox',
      redacted: true,
      is_mine: false,
      owner_username: 'bob',
      owner_display_name: 'Bob',
      inbox_id: null,
      rendition_job_id: null,
      status: 'done',
      order: null,
      title: '비공개 지식베이스 적재 완료',
      source: 'private',
      kb_id: null,
      kb_label: '',
      mode: 'provider',
      stage: 'done',
      stage_index: 4,
      msg: '',
      created_at: now - 400,
      updated_at: now - 350,
      document_id: null,
      doc_url: null,
      can_retry: false,
      can_cancel: false,
      can_purge: false,
      cancel_requested: false,
      waiting_parent: false,
    },
    {
      id: 'inbox:bob_pub',
      job_kind: 'ingest',
      redacted: false,
      is_mine: false,
      owner_username: 'bob',
      owner_display_name: 'Bob',
      inbox_id: 9901,
      rendition_job_id: null,
      status: 'done',
      order: null,
      title: 'Bob Public Article',
      source: 'web',
      kb_id: 99,
      kb_label: 'Bob Public',
      mode: 'provider',
      stage: 'done',
      stage_index: 4,
      msg: '',
      created_at: now - 320,
      updated_at: now - 300,
      document_id: 'doc-bob-pub',
      doc_url: '/silvercord/23456789abcdefgh',
      can_retry: false,
      can_cancel: false,
      can_purge: false,
      cancel_requested: false,
      waiting_parent: false,
    },
    {
      id: 'rendition_77',
      job_kind: 'rendition',
      rendition_job_id: 77,
      is_mine: true,
      owner_username: 'e2eadmin',
      owner_display_name: 'Admin',
      template: 'concise',
      parent_inbox_id: 9023,
      status: 'queued',
      waiting_parent: true,
      order: 3,
      title: '테스트 문서 간결 정리본',
      source: 'web',
      kb_id: 0,
      kb_label: '기본',
      mode: 'provider',
      stage: 'waiting_parent',
      stage_index: 0,
      msg: '',
      created_at: now - 25,
      updated_at: now - 25,
      document_id: null,
      doc_url: null,
      can_retry: false,
      can_cancel: true,
      can_purge: false,
      cancel_requested: false,
    },
    {
      id: 'rendition_88',
      job_kind: 'rendition',
      rendition_job_id: 88,
      is_mine: true,
      owner_username: 'e2eadmin',
      owner_display_name: 'Admin',
      template: 'academic',
      parent_inbox_id: 500,
      status: 'error',
      waiting_parent: false,
      order: null,
      title: '학술 정리본 실패 문서',
      source: 'web',
      kb_id: 0,
      kb_label: '기본',
      mode: 'provider',
      stage: 'detail',
      stage_index: 3,
      msg: 'concise_timeout: upstream 504',
      created_at: now - 150,
      updated_at: now - 120,
      document_id: 'doc-1',
      doc_url: '/silvercord/23456789abcdefgh',
      can_retry: true,
      can_cancel: true,
      can_purge: false,
      cancel_requested: false,
    },
    {
      id: 'j_purge_demo',
      job_kind: 'purge',
      is_mine: true,
      owner_username: 'e2eadmin',
      owner_display_name: 'Admin',
      status: 'running',
      order: null,
      title: 'Purge Demo Document',
      source: 'web',
      kb_id: 0,
      kb_label: '기본',
      mode: 'provider',
      stage: 'purge',
      stage_index: 3,
      msg: '문서 및 그래프 정리 중…',
      created_at: now - 8,
      updated_at: now - 2,
      document_id: 'doc-purge-demo',
      doc_url: null,
      purged_document_ids: ['doc-purge-demo'],
      can_retry: false,
      can_cancel: false,
      can_purge: false,
      cancel_requested: false,
    },
    {
      id: 'j_regen_demo',
      job_kind: 'regenerate',
      is_mine: true,
      owner_username: 'e2eadmin',
      owner_display_name: 'Admin',
      status: 'done',
      order: null,
      title: 'Regen Demo Document',
      source: 'web',
      kb_id: 0,
      kb_label: '기본',
      mode: 'provider',
      stage: 'done',
      stage_index: 4,
      msg: '',
      created_at: now - 300,
      updated_at: now - 250,
      document_id: 'doc-1',
      doc_url: '/silvercord/23456789abcdefgh',
      can_retry: false,
      can_cancel: false,
      can_purge: false,
      cancel_requested: false,
    },
    {
      id: 'j_wv_demo',
      job_kind: 'worldview_judgement',
      is_mine: true,
      owner_username: 'e2eadmin',
      owner_display_name: 'Admin',
      status: 'done',
      order: null,
      title: 'Worldview Demo Document',
      source: 'web',
      kb_id: 0,
      kb_label: '기본',
      mode: 'provider',
      stage: 'done',
      stage_index: 4,
      msg: '1/1',
      created_at: now - 320,
      updated_at: now - 260,
      document_id: 'doc-1',
      doc_url: '/silvercord/23456789abcdefgh',
      can_retry: false,
      can_cancel: false,
      can_purge: false,
      cancel_requested: false,
    },
  );
  recomputeCounts(state);

  const renditionRetryCalls = [];
  const renditionCancelCalls = [];
  await page.route('**/api/me/job-queue/renditions/*/retry', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    const m = new URL(route.request().url()).pathname.match(/\/renditions\/(\d+)\/retry$/);
    const id = m ? Number(m[1]) : 0;
    renditionRetryCalls.push(id);
    const target = state.items.find((it) => it.rendition_job_id === id);
    if (!target) return route.fulfill({ status: 404 });
    target.status = 'queued';
    target.order = 4;
    target.can_retry = false;
    target.msg = 'Re-queued rendition';
    recomputeCounts(state);
    return route.fulfill({ status: 202, contentType: 'application/json', body: JSON.stringify({ ok: true, job_id: id, status: 'queued' }) });
  });
  await page.route('**/api/me/job-queue/renditions/*/cancel', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    const m = new URL(route.request().url()).pathname.match(/\/renditions\/(\d+)\/cancel$/);
    const id = m ? Number(m[1]) : 0;
    renditionCancelCalls.push(id);
    state.items = state.items.filter((it) => it.rendition_job_id !== id);
    recomputeCounts(state);
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, action: 'cancelled', job_id: id }) });
  });
  await installQueueRoutes(page, state);

  await page.setViewportSize({ width: 1360, height: 800 });
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');

  const queueBtn = page.locator('#queuebtn');
  const pop = page.locator('#pop-queue');
  await expect(queueBtn).toBeVisible();
  await queueBtn.click();
  await expect(pop).toBeVisible();

  // Masked items (running + done) render cleanly with .is-redacted, .is-other, @bob owner chip, lock chip, and ZERO actions.
  const redactedRows = pop.locator('.qa-row.is-redacted');
  await expect(redactedRows).toHaveCount(2);
  await expect(redactedRows.nth(0).locator('.qa-actions')).toHaveCount(0);
  await expect(redactedRows.nth(0).locator('.q-chip.is-redacted')).toContainText(/비공개 작업|Private job/);
  await expect(redactedRows.nth(0).locator('.q-chip.is-other')).toContainText('@bob');
  await expect(redactedRows.nth(1).locator('.q-chip.is-other')).toContainText('@bob');

  // Other user's public KB done item renders unmasked with .is-other and @bob chip, without cancel/purge actions.
  const bobPublicRow = pop.locator('.qa-row.is-other.st-done', { hasText: 'Bob Public Article' });
  await expect(bobPublicRow).toBeVisible();
  await expect(bobPublicRow.locator('.q-chip.is-other')).toContainText('@bob');
  await expect(bobPublicRow.locator('[data-queue-action]')).toHaveCount(0);

  // Own item renders with .is-mine and Mine chip.
  await expect(pop.locator('.qa-row.is-mine .q-chip.is-mine').first()).toContainText(/내 작업|Mine/);

  // Compact view & dark theme keep ownership labels cleanly visible with zero overflow.
  await page.locator('#queue-view-toggle').click();
  await expect(pop).toHaveAttribute('data-queue-view', 'compact');
  await expect(pop.locator('.qc-row.is-other').first()).toContainText('@bob');
  await expectZeroOverflow(page, pop, 'compact other/mine light');
  await page.evaluate(() => window.ClaireAppBar?.applyColorScheme?.('dark'));
  await expectZeroOverflow(page, pop, 'compact other/mine dark');
  await page.evaluate(() => window.ClaireAppBar?.applyColorScheme?.('light'));
  await page.locator('#queue-view-toggle').click();
  await expect(pop).toHaveAttribute('data-queue-view', 'ledger');

  // Non-ingest job kinds render their localized chip labels cleanly.
  await expect(pop.locator('.qa-row.st-running', { hasText: 'Purge Demo Document' })).toContainText(/문서 소각|Purge/);
  await expect(pop.locator('.qa-row.st-done', { hasText: 'Regen Demo Document' })).toContainText(/재생성|Regenerate/);
  await expect(pop.locator('.qa-row.st-done', { hasText: 'Worldview Demo Document' })).toContainText(/세계관 판정|Worldview judgement/);

  // Waiting-parent rendition item shows template chip + waiting_parent badge.
  const waitingRendRow = pop.locator('.qa-row.st-queued', { hasText: '테스트 문서 간결 정리본' });
  await expect(waitingRendRow).toBeVisible();
  await expect(waitingRendRow).toContainText(/간결|Concise/);
  await expect(waitingRendRow).toContainText(/본문 대기|Waiting parent/);

  // Cancel waiting rendition item via modal without purge controls.
  await waitingRendRow.locator('[data-queue-action="cancel-rendition"]').click();
  const modal = page.locator('#modal-queue-cancel');
  await expect(modal).toBeVisible();
  await expect(page.locator('#queue-cancel-tombstone-row')).toBeHidden();
  await expectNoRawKeys(page, '#modal-queue-cancel');
  await page.locator('#queue-cancel-confirm').click();
  await expect.poll(() => renditionCancelCalls).toContain(77);
  await expect(modal).toBeHidden();

  // Retry failed rendition item calls /renditions/88/retry.
  const failedRendRow = pop.locator('.qa-row.st-error', { hasText: '학술 정리본 실패 문서' });
  await expect(failedRendRow).toContainText(/학술|Academic/);
  await failedRendRow.locator('button', { hasText: /지금 재시도|Retry now/ }).click();
  await expect.poll(() => renditionRetryCalls).toContain(88);
  await expectNoRawKeys(page, '#pop-queue');

  // Admin Server SQLite write-lock monitoring card (#server-db-health).
  await page.goto('/admin/server', { waitUntil: 'domcontentloaded' });
  const dbHealthCard = page.locator('#server-db-health');
  await expect(dbHealthCard).toBeVisible();
  await expect(dbHealthCard.locator('[data-db-lock-status]')).toBeVisible();
  await expectNoRawKeys(page, '#server-db-health');

  await context.close();
  expect(errors).toEqual([]);
});

const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');
const { buildAdocDetail, startIsolatedServer, REPO_ROOT } = require('./support/isolated_harness');

test.use({ serviceWorkers: 'block' });

let srv = null;
const state = {};
const SCREENSHOT_DIR = path.join('test-results', 'worldview-curation-ux');

const CATALOGS = {
  en: JSON.parse(fs.readFileSync(path.join(REPO_ROOT, 'src', 'claire', 'i18n', 'locales', 'en.json'), 'utf8')),
  ko: JSON.parse(fs.readFileSync(path.join(REPO_ROOT, 'src', 'claire', 'i18n', 'locales', 'ko.json'), 'utf8')),
};

async function textOf(page) {
  const lang = String(await page.evaluate(() => document.documentElement.lang || '')).toLowerCase().startsWith('ko') ? 'ko' : 'en';
  return (key, params = {}) => {
    const text = CATALOGS[lang][key];
    expect(text, `catalog key ${key}`).toBeTruthy();
    return text.replace(/\{(\w+)\}/g, (all, name) => (Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : all));
  };
}

function payload(title, bodyText, entities, relations) {
  return {
    schema_version: 'agent-extract-v4',
    summary: `${title} summary.`,
    detail: buildAdocDetail(title, bodyText),
    key_claims: [`${title} claim.`],
    entities,
    relations,
  };
}

async function openWorkspace(page, kbNum, account = srv.manifest.accounts.admin) {
  await authenticateWithCookie(page, account.cookie_token, `${srv.origin}/kb/${kbNum}/`, { origin: srv.origin });
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBeTruthy();
}

async function createSharedKb(label, knowledgeType) {
  const res = await srv.cookieRequest('POST', '/api/v1/kbs', srv.manifest.accounts.mod.cookie_token, { label, knowledge_type: knowledgeType, is_public: true });
  expect(res.status).toBe(201);
  const kbNum = res.json.knowledge_base.number;
  expect((await srv.cookieRequest('PATCH', `/api/v1/kbs/${kbNum}`, srv.manifest.accounts.mod.cookie_token, { join_policy: 'open' })).status).toBe(200);
  expect((await srv.cookieRequest('POST', `/api/v1/kbs/${kbNum}/members`, srv.manifest.accounts.admin.cookie_token)).status).toBe(201);
  return kbNum;
}

test.describe.serial('Worldview integrity & curation UX', () => {
  test.beforeAll(async () => {
    test.setTimeout(90_000);
    srv = await startIsolatedServer();
  });

  test.afterAll(async () => {
    if (srv) await srv.stop();
  });

  test('1) mixed ingest marks mixed entity and 1-click curation persists human_curated state', async ({ page, request }) => {
    const errors = watchErrors(page);
    const owner = srv.manifest.accounts.admin;
    const doc = await srv.stageAndSubmit(request, owner.oauth_write, {
      title: 'Paris and Phantom Opera',
      text: 'Paris is the capital of France. A fictional phantom lives under the Paris Opera House.',
      payload: payload(
        'Paris and Phantom Opera',
        'Paris is the capital of France. A fictional phantom lives under the Paris Opera House.',
        [
          {
            name: 'Paris',
            type: 'Place',
            worldview: 'real',
            aliases: [],
            observations: ['Paris is the capital of France.'],
            fictional_observations: ['A fictional phantom rules the catacombs under Paris.'],
          },
          {
            name: 'Opera Phantom',
            type: 'Person',
            worldview: 'fictional',
            aliases: [],
            observations: [],
            fictional_observations: ['Opera Phantom composes music beneath the opera house.'],
          },
          {
            name: 'Palais Garnier',
            type: 'Place',
            worldview: 'fictional',
            aliases: [],
            observations: [],
            fictional_observations: ['Palais Garnier is an opera house in Paris.'],
          },
        ],
        [
          { source: 'Opera Phantom', target: 'Paris', type: 'located_in', worldview: 'fictional' },
        ],
      ),
    });
    expect(doc.submitStatus, JSON.stringify(doc.json)).toBe(200);

    const graphRes = await request.get(`${srv.origin}/api/v1/kbs/personal/graph`, {
      headers: { Authorization: `Bearer ${owner.oauth_readonly}` },
    });
    expect(graphRes.status()).toBe(200);
    const graphJson = await graphRes.json();
    const byName = Object.fromEntries(graphJson.entities.map((e) => [e.name, e]));
    expect(byName.Paris).toMatchObject({ worldview: 'real', mixed: true });
    expect(byName['Opera Phantom']).toMatchObject({ worldview: 'fictional', mixed: false });
    state.parisId = byName.Paris.id;
    state.phantomId = byName['Opera Phantom'].id;
    state.garnierId = byName['Palais Garnier'].id;

    await page.setViewportSize({ width: 1360, height: 860 });
    await openWorkspace(page, owner.personal_kb_number);
    const tr = await textOf(page);

    // Workspace graph and document views must NOT render worldview badges, toggles, or statement counts.
    await page.locator('#centertab-entities').click();
    await expect(page.locator(`#entlist .entitem[data-ent-id="${state.parisId}"]`)).toBeVisible();
    await page.evaluate((id) => window.showNodeInList(id), state.parisId);
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('Paris');
    await expect(page.locator('[data-worldview]')).toHaveCount(0);
    await expect(page.locator('[data-worldview-mark]')).toHaveCount(0);
    await expect(page.locator('[data-wv-curate-id]')).toHaveCount(0);

    await page.evaluate((id) => window.selectDoc(id), doc.documentId);
    await expect(page.locator('#panel .ctx-doc-head h2')).toContainText('Paris and Phantom Opera');
    await expect(page.locator('#ctx-doc-statements')).toHaveCount(0);
    await expect(page.locator('[data-worldview]')).toHaveCount(0);
    await expect(page.locator('[data-worldview-mark]')).toHaveCount(0);
    await expect(page.locator('[data-wv-curate-id]')).toHaveCount(0);

    // Navigate to Syndication Stage 3 -> Reality/Fiction workbench.
    await page.goto(`${srv.origin}/syndication?stage=mediate`, { waitUntil: 'domcontentloaded' });
    await expect(page.locator('#panel-mediate')).toBeVisible();
    await page.locator('[data-mediate-filter="worldview"]').click();
    await expect(page.locator('#mediate-wv-controls')).toBeVisible();

    // Mixed badge renders for Paris in left list and detail header.
    const parisBtn = page.locator(`#mediate-queue [data-mediate-wv-entity="${state.parisId}"]`);
    await expect(parisBtn).toBeVisible({ timeout: 15_000 });
    await expect(parisBtn.locator('[data-worldview="mixed"]')).toHaveText(tr('worldview.unit.mixed'));

    await parisBtn.click();
    const detail = page.locator('#mediate-detail [data-mediate-detail="worldview"]');
    await expect(detail).toBeVisible({ timeout: 15_000 });
    await expect(detail.locator('h2 [data-worldview="mixed"]')).toHaveText(tr('worldview.unit.mixed'));

    const entSeg = detail.locator(`[data-wv-curate-kind="entity"][data-wv-curate-id="${state.parisId}"]`);
    await expect(entSeg).toBeVisible();

    const obsFicSeg = detail.locator('.synd-wv-obs-list li', { has: page.locator('[data-worldview-mark="fictional"]') }).locator('[data-wv-curate-kind="proposition"]');
    await expect(obsFicSeg).toBeVisible();
    const relFicSeg = detail.locator('.synd-wv-rel-list li[data-rel="located_in"] [data-wv-curate-kind="proposition"]');
    await expect(relFicSeg).toBeVisible();

    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'curation_entity_ux.png'), fullPage: false });

    // 1-click curate the fictional observation and fictional relation to real.
    await Promise.all([
      page.waitForResponse((res) => res.url().includes('/propositions/') && res.request().method() === 'PATCH' && res.status() === 200),
      obsFicSeg.locator('[data-wv-set="real"]').click(),
    ]);
    await expect(detail.locator('.synd-wv-obs-list [data-worldview-source="human_curated"]')).toHaveCount(1);

    await Promise.all([
      page.waitForResponse((res) => res.url().includes('/propositions/') && res.request().method() === 'PATCH' && res.status() === 200),
      detail.locator('.synd-wv-rel-list li[data-rel="located_in"] [data-wv-curate-kind="proposition"] [data-wv-set="real"]').click(),
    ]);

    // Paris badge immediately refreshes from mixed to real in both left list and detail header.
    await expect(page.locator(`#mediate-queue [data-mediate-wv-entity="${state.parisId}"] [data-worldview="real"]`)).toHaveText(tr('worldview.unit.real'));
    await expect(detail.locator('h2 [data-worldview="real"]')).toHaveText(tr('worldview.unit.real'));

    // Also 1-click curate Palais Garnier entity from fictional to real and verify persistence after reload.
    await page.locator(`#mediate-queue [data-mediate-wv-entity="${state.garnierId}"]`).click();
    const garnierSeg = detail.locator(`[data-wv-curate-kind="entity"][data-wv-curate-id="${state.garnierId}"]`);
    await expect(garnierSeg).toBeVisible({ timeout: 15_000 });
    await Promise.all([
      page.waitForResponse((res) => res.url().includes(`/entities/${encodeURIComponent(state.garnierId)}/worldview`) && res.request().method() === 'PATCH' && res.status() === 200),
      garnierSeg.locator('[data-wv-set="real"]').click(),
    ]);
    await expect(detail.locator('h2 [data-worldview-source="human_curated"]')).toHaveText(tr('worldview.unit.source_human_curated'));

    await page.goto(`${srv.origin}/syndication?stage=mediate&tab=worldview`, { waitUntil: 'domcontentloaded' });
    await expect(page.locator('#panel-mediate')).toBeVisible();
    await expect(page.locator(`#mediate-queue [data-mediate-wv-entity="${state.parisId}"] [data-worldview="real"]`)).toHaveText(tr('worldview.unit.real'));
    await page.locator(`#mediate-queue [data-mediate-wv-entity="${state.garnierId}"]`).click();
    await expect(page.locator('#mediate-detail h2 [data-worldview-source="human_curated"]')).toHaveText(tr('worldview.unit.source_human_curated'));
    await expectNoRawKeys(page, '#panel-mediate');
    expect(errors).toEqual([]);
  });

  test('2) real shared KB contribution preview warns on dropped fictional statements and moderation queue handles projection + wrong_knowledge_type rejection', async ({ page, request }) => {
    const errors = watchErrors(page);
    const owner = srv.manifest.accounts.admin;
    const member = srv.manifest.accounts.member;
    state.realKb = await createSharedKb('Real Historical Archive', 'real');
    expect((await srv.cookieRequest('POST', `/api/v1/kbs/${state.realKb}/members`, member.cookie_token)).status).toBe(201);

    // Pin Real Historical Archive to an active real theme so member submissions via /submissions land in pending.
    const themeRes = await srv.cookieRequest('POST', '/api/admin/themes', owner.cookie_token, { label: 'Real Historical Theme', knowledge_type: 'real' });
    expect(themeRes.status).toBe(201);
    const themeNum = themeRes.json.theme.number;
    const pinRes = await srv.cookieRequest('PUT', `/api/admin/themes/${themeNum}/knowledge-bases/${state.realKb}`, owner.cookie_token, { membership: 'pinned' });
    expect(pinRes.status).toBe(200);

    // Admin stages a mixed document in admin's personal KB to verify the direct-KB projection preview notice UI.
    const adminMix = await srv.stageAndSubmit(request, owner.oauth_write, {
      title: 'Kyoto Preview Mixed',
      text: 'Kyoto is a historic city in Japan. Legend says a fox spirit guards the shrine.',
      payload: payload(
        'Kyoto Preview Mixed',
        'Kyoto is a historic city in Japan. Legend says a fox spirit guards the shrine.',
        [
          {
            name: 'Kyoto',
            type: 'Place',
            worldview: 'real',
            aliases: [],
            observations: ['Kyoto served as Japan imperial capital.'],
            fictional_observations: ['A mythical fox spirit guards the shrine in Kyoto.'],
          },
        ],
        [],
      ),
    });
    expect(adminMix.submitStatus).toBe(200);
    state.adminMix = adminMix.documentId;

    // Open direct contribution dialog on Real Historical Archive -> verify preview projection notice and document link.
    await page.setViewportSize({ width: 1360, height: 860 });
    await openWorkspace(page, state.realKb, owner);
    const tr = await textOf(page);
    await page.locator('#centertab-documents').click();
    await page.locator('#shared-kb-bar [data-kb-act="direct"]').click();
    const dlg = page.locator('dialog.claire-dlg[open]');
    const rowMix = dlg.locator(`label.claire-srow[data-doc-row="${state.adminMix}"]`);
    await expect(rowMix).toBeVisible();
    await expect(rowMix.locator(`[data-contrib-preview="${state.adminMix}"]`)).toHaveText(tr('kb.dlg.preview_real', { kept: 1, dropped: 1 }));
    const projNotice = rowMix.locator(`[data-projection-notice="${state.adminMix}"]`);
    await expect(projNotice).toContainText(tr('kb.dlg.preview_projection_notice', { dropped: 1 }));
    await expect(projNotice.locator('a[href*="/documents"]')).toHaveText(tr('kb.dlg.preview_open_doc'));
    await expectNoRawKeys(page);
    await dlg.locator('button[data-dlg-cancel], .claire-dlg-foot button:not([type="submit"])').first().click();

    // Non-admin member stages and submits mixed & misfiled documents via the theme -> both land in pending queue.
    const docMix = await srv.stageAndSubmit(request, member.oauth_write, {
      title: 'Kyoto Travelogue and Legend',
      text: 'Kyoto is a historic city in Japan. Legend says a fox spirit guards the shrine.',
      payload: payload(
        'Kyoto Travelogue and Legend',
        'Kyoto is a historic city in Japan. Legend says a fox spirit guards the shrine.',
        [
          {
            name: 'Kyoto',
            type: 'Place',
            worldview: 'real',
            aliases: [],
            observations: ['Kyoto served as Japan imperial capital.'],
            fictional_observations: ['A mythical fox spirit guards the shrine in Kyoto.'],
          },
        ],
        [],
      ),
    });
    expect(docMix.submitStatus).toBe(200);

    const docRej = await srv.stageAndSubmit(request, member.oauth_write, {
      title: 'Fictional Novel Misfiled',
      text: 'This document is misfiled.',
      payload: payload(
        'Fictional Novel Misfiled',
        'This document is misfiled.',
        [
          {
            name: 'Nara',
            type: 'Place',
            worldview: 'real',
            aliases: [],
            observations: ['Nara has ancient temples.'],
            fictional_observations: [],
          },
        ],
        [],
      ),
    });
    expect(docRej.submitStatus).toBe(200);

    const sub1 = await srv.cookieRequest('POST', '/submissions', member.cookie_token, { documents: [docRej.documentId], theme: themeNum });
    expect(sub1.status).toBe(201);
    const sub2 = await srv.cookieRequest('POST', '/submissions', member.cookie_token, { documents: [docMix.documentId], theme: themeNum });
    expect(sub2.status).toBe(201);

    // Switch to moderator account and open Stage 3 Shared KB Manage directly.
    const mod = srv.manifest.accounts.mod;
    await authenticateWithCookie(page, mod.cookie_token, `${srv.origin}/syndication?stage=contribute&tab=kb_manage&kb=${state.realKb}`, { origin: srv.origin });
    await expect(page).toHaveURL(new RegExp(`/syndication\\?stage=contribute&tab=kb_manage&kb=${state.realKb}`));
    await expect(page.locator('#panel-mediate')).toBeVisible();
    await expect(page.locator('#mediate-kb-manage-panel')).toBeVisible();
    await expect(page.locator('#settings-kb-manage-host .console-subcard').first()).toBeVisible();
    const modTr = await textOf(page);

    // Reject docRej with 1-click wrong_knowledge_type button.
    const rejQueueBtn = page.locator('[data-pick-pending]', { hasText: 'Fictional Novel Misfiled' });
    await expect(rejQueueBtn).toBeVisible();
    await rejQueueBtn.click();
    const rejActionBtn = page.locator('[data-q-reject-worldview]');
    await expect(rejActionBtn).toHaveText(modTr('console.js.kb.queue_reject_wrong_worldview'));
    await Promise.all([
      page.waitForResponse((res) => res.url().includes('/contributions/') && res.request().method() === 'PATCH' && res.status() === 200),
      rejActionBtn.click(),
    ]);
    await expect(page.locator('[data-pick-pending]', { hasText: 'Fictional Novel Misfiled' })).toHaveCount(0);

    // Inspect Kyoto projected contribution: verify projection warning badge + notice + contributor worldview_rejections badge.
    const mixQueueBtn = page.locator('[data-pick-pending]', { hasText: 'Kyoto Travelogue and Legend' });
    await expect(mixQueueBtn).toBeVisible();
    await expect(mixQueueBtn.locator('[data-projection-warning="1"]')).toHaveText(modTr('console.js.kb.queue_projection_badge', { kept: 1, dropped: 1 }));
    await mixQueueBtn.click();

    await expect(page.locator('[data-queue-projection-notice="1"]')).toContainText(modTr('console.js.kb.queue_projection_hint', { kept: 1, dropped: 1 }));
    await expect(page.locator('[data-q-inspect-units="1"]')).toBeVisible();
    await expect(page.locator('.claire-detail-col [data-worldview-rejections="1"]')).toHaveText(modTr('console.js.kb.queue_worldview_rejections_badge', { count: 1 }));
    await expectNoRawKeys(page);

    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'curation_moderation_ux.png'), fullPage: false });
    expect(errors).toEqual([]);
  });
});

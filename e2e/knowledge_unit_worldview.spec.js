// The worldview of knowledge units (docs/design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md): each entity and each statement is real or fictional, a real entity with a fictional statement is mixed, a contribution to a real shared knowledge base keeps only the real statements, a fictional shared knowledge base takes all statements, and a document with statements that are not judged gets the judgement action of its owner.
// One isolated server (e2e/support/isolated_harness.js) with the mock provider: the judgement of the mock provider makes each unit real.
// The owner of the documents is the server administrator: the judgement uses the provider of the server, and a member of the seed has no provider. The judgement starts in the browser (cookie session), because an OAuth token of the seed is an agent client token (403 agent_client_provider_refused). The administrator joins the shared knowledge bases of the moderator as a member, thus the workspace bar shows the direct contribution.
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');
const { buildAdocDetail, startIsolatedServer, REPO_ROOT } = require('./support/isolated_harness');

test.use({ serviceWorkers: 'block' });

let srv = null;
const state = {};

const CATALOGS = {
  en: JSON.parse(fs.readFileSync(path.join(REPO_ROOT, 'src', 'claire', 'i18n', 'locales', 'en.json'), 'utf8')),
  ko: JSON.parse(fs.readFileSync(path.join(REPO_ROOT, 'src', 'claire', 'i18n', 'locales', 'ko.json'), 'utf8')),
};

// The catalog text of a key in the language of the page (the "lang" attribute of the root element), with the "{name}" parameters filled in.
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
    summary: `${title} summary for the worldview test.`,
    detail: buildAdocDetail(title, bodyText),
    key_claims: [`${title} has statements of two worldviews.`],
    entities,
    relations,
  };
}

// Document A: a real entity with one real and one fictional statement (mixed), a fictional entity, a real entity, a real relation, and a fictional relation.
// Real statements: 2 observations and 1 relation. Fictional statements: 2 observations and 1 relation.
const LONDON_REAL = 'London is the capital of the United Kingdom.';
const LONDON_FICTIONAL = 'A consulting detective lives in London.';
const DOC_A_ENTITIES = [
  { name: 'London', type: 'Place', worldview: 'real', aliases: [], observations: [LONDON_REAL], fictional_observations: [LONDON_FICTIONAL] },
  { name: 'Sherlock Holmes', type: 'Person', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Sherlock Holmes is a consulting detective at 221B Baker Street.'] },
  { name: 'A Study in Scarlet', type: 'CreativeWork', worldview: 'real', aliases: [], observations: ['A Study in Scarlet is a novel that was published in 1887.'] },
];
const DOC_A_RELATIONS = [
  { source: 'Sherlock Holmes', target: 'A Study in Scarlet', type: 'appears_in', worldview: 'real' },
  { source: 'Sherlock Holmes', target: 'London', type: 'located_in', worldview: 'fictional' },
];

// Document B: real statements only (2 observations and 1 relation). The seeder makes its units not judged, as migration v85 leaves a document of an older server.
const DOC_B_ENTITIES = [
  { name: 'Baker Street', type: 'Place', worldview: 'real', aliases: [], observations: ['Baker Street is a street in the Marylebone district.'] },
  { name: 'Marylebone', type: 'Place', worldview: 'real', aliases: [], observations: ['Marylebone is a district in the City of Westminster.'] },
];
const DOC_B_RELATIONS = [{ source: 'Baker Street', target: 'Marylebone', type: 'located_in', worldview: 'real' }];

function bearer(token) {
  return { Authorization: `Bearer ${token}` };
}

async function getJson(request, urlPath, token) {
  const res = await request.get(`${srv.origin}${urlPath}`, { headers: bearer(token) });
  expect(res.status(), urlPath).toBe(200);
  return res.json();
}

async function statementCounts(request, docId) {
  const doc = await getJson(request, `/api/v1/kbs/personal/documents/${encodeURIComponent(docId)}`, srv.manifest.accounts.admin.oauth_readonly);
  return doc.statement_counts;
}

// The asserted propositions of a knowledge base that are not superseded (the seeder "inspect-audit" reads the database).
function activeAssertedPropositions(kbNum) {
  return srv.runSeeder(['inspect-audit', kbNum]).propositions.filter((p) => p.origin === 'asserted' && p.superseded_at === null);
}

async function createSharedKb(label, knowledgeType) {
  const res = await srv.cookieRequest('POST', '/api/v1/kbs', srv.manifest.accounts.mod.cookie_token, { label, knowledge_type: knowledgeType, is_public: true });
  expect(res.status).toBe(201);
  const kbNum = res.json.knowledge_base.number;
  expect((await srv.cookieRequest('PATCH', `/api/v1/kbs/${kbNum}`, srv.manifest.accounts.mod.cookie_token, { join_policy: 'open' })).status).toBe(200);
  expect((await srv.cookieRequest('POST', `/api/v1/kbs/${kbNum}/members`, srv.manifest.accounts.admin.cookie_token)).status).toBe(201);
  return kbNum;
}

async function openWorkspace(page, kbNum) {
  await authenticateWithCookie(page, srv.manifest.accounts.admin.cookie_token, `${srv.origin}/kb/${kbNum}/`, { origin: srv.origin });
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBeTruthy();
}

async function openDirectDialog(page, kbNum) {
  await openWorkspace(page, kbNum);
  await page.locator('#centertab-documents').click();
  const bar = page.locator('#shared-kb-bar');
  await bar.locator('[data-kb-act="direct"]').click();
  const dlg = page.locator('dialog.claire-dlg[open]');
  await expect(dlg.locator('label.claire-srow').first()).toBeVisible();
  return dlg;
}

test.describe.serial('Worldview of entities and propositions: marks, statement counts, projection, and judgement', () => {
  test.beforeAll(async () => {
    test.setTimeout(90_000);
    srv = await startIsolatedServer();
  });

  test.afterAll(async () => {
    if (srv) await srv.stop();
  });

  test('the agent payload gives each entity and statement a worldview, and a real entity with a fictional statement is mixed', async ({ request }) => {
    const owner = srv.manifest.accounts.admin;
    const docA = await srv.stageAndSubmit(request, owner.oauth_write, {
      title: 'Holmes in London',
      text: 'Source: https://example.com/worldview/holmes-london — London is a real city. Sherlock Holmes lives there in the stories.',
      payload: payload('Holmes in London', 'London is a real city. Sherlock Holmes lives there in the stories.', DOC_A_ENTITIES, DOC_A_RELATIONS),
    });
    expect(docA.submitStatus, JSON.stringify(docA.json)).toBe(200);
    state.docA = docA.documentId;

    const graph = await getJson(request, '/api/v1/kbs/personal/graph', owner.oauth_readonly);
    const byName = Object.fromEntries(graph.entities.map((e) => [e.name, e]));
    expect(byName.London).toMatchObject({ worldview: 'real', mixed: true });
    expect(byName['Sherlock Holmes']).toMatchObject({ worldview: 'fictional', mixed: false });
    expect(byName['A Study in Scarlet']).toMatchObject({ worldview: 'real', mixed: false });
    state.ids = { london: byName.London.id, holmes: byName['Sherlock Holmes'].id, study: byName['A Study in Scarlet'].id };
    const relWv = Object.fromEntries(graph.relations.map((r) => [r.type, r.worldview]));
    expect(relWv).toMatchObject({ appears_in: 'real', located_in: 'fictional' });

    // observation_worldviews has one item for each observation, in the same order.
    const london = await getJson(request, `/api/v1/kbs/personal/entities/${encodeURIComponent(state.ids.london)}`, owner.oauth_readonly);
    expect(london.observation_worldviews).toHaveLength(london.observations.length);
    const obsWv = Object.fromEntries(london.observations.map((o, i) => [o, london.observation_worldviews[i]]));
    expect(obsWv).toEqual({ [LONDON_REAL]: 'real', [LONDON_FICTIONAL]: 'fictional' });

    expect(await statementCounts(request, state.docA)).toEqual({ real: 3, fictional: 3, unjudged: 0 });
  });

  test('workspace omits worldview pills and Stage 3 worldview workbench shows entity and statement marks', async ({ page }) => {
    const errors = watchErrors(page);
    const owner = srv.manifest.accounts.admin;
    await page.setViewportSize({ width: 1280, height: 820 });
    await openWorkspace(page, owner.personal_kb_number);
    const tr = await textOf(page);
    await page.locator('#centertab-entities').click();

    // Workspace entity list, entity inspector, and document panel render zero worldview badges, toggles, or statement counts.
    await expect(page.locator(`#entlist .entitem[data-ent-id="${state.ids.london}"]`)).toBeVisible();
    await page.evaluate((id) => window.showNodeInList(id), state.ids.london);
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('London');
    await expect(page.locator('#entlist [data-worldview], #entws-body [data-worldview]')).toHaveCount(0);
    await expect(page.locator('#entws-body [data-wv-curate-id]')).toHaveCount(0);
    await expect(page.locator('#entws-body [data-worldview-mark]')).toHaveCount(0);

    await page.evaluate((id) => window.selectDoc(id), state.docA);
    await expect(page.locator('#panel .ctx-doc-head h2')).toContainText('Holmes in London');
    await expect(page.locator('#panel #ctx-doc-statements')).toHaveCount(0);
    await expect(page.locator('#ctx-judge-worldview-btn')).toHaveCount(0);
    await expectNoRawKeys(page, '#panel');

    // Stage 3 Contribution / Mediation Hub -> Reality / Fictional workbench displays all worldview classifications and statement marks.
    await page.goto(`${srv.origin}/syndication?stage=mediate`, { waitUntil: 'domcontentloaded' });
    await expect(page.locator('#panel-mediate')).toBeVisible();
    await page.locator('[data-mediate-filter="worldview"]').click();

    const row = (id) => page.locator(`#mediate-queue [data-mediate-wv-entity="${id}"]`);
    await expect(row(state.ids.london).locator('[data-worldview="mixed"]')).toHaveText(tr('worldview.unit.mixed'));
    await expect(row(state.ids.holmes).locator('[data-worldview="fictional"]')).toHaveText(tr('worldview.unit.fictional'));
    await expect(row(state.ids.study).locator('[data-worldview="real"]')).toHaveText(tr('worldview.unit.real'));

    await row(state.ids.london).click();
    const detail = page.locator('#mediate-detail [data-mediate-detail="worldview"]');
    await expect(detail).toBeVisible({ timeout: 15_000 });
    await expect(detail.locator('h2 [data-worldview="mixed"]')).toHaveAttribute('title', tr('worldview.unit.mixed_title'));
    await expect(detail.locator('.synd-wv-obs-list li')).toHaveCount(2);
    await expect(detail.locator('.synd-wv-obs-list [data-worldview-mark="fictional"]')).toHaveCount(1);
    await expect(detail.locator('.synd-wv-obs-list li', { has: page.locator('[data-worldview-mark="fictional"]') })).toContainText(LONDON_FICTIONAL);
    await expect(detail.locator('.synd-wv-obs-list li', { hasText: LONDON_REAL }).locator('[data-worldview-mark]')).toHaveCount(0);
    const fictionalRelation = detail.locator('.synd-wv-rel-list li[data-rel="located_in"]');
    await expect(fictionalRelation).toHaveCount(1);
    await expect(fictionalRelation.locator('[data-worldview-mark="fictional"]')).toHaveText(tr('worldview.statement.fictional'));
    await expectNoRawKeys(page, '#panel-mediate');
    expect(errors).toEqual([]);
  });

  test('a real shared knowledge base takes only the real statements of a document, and a fictional one takes all statements', async ({ page, request }) => {
    const errors = watchErrors(page);
    const owner = srv.manifest.accounts.admin;
    state.realKb = await createSharedKb('Real Atlas', 'real');
    state.ficKb = await createSharedKb('Detective Canon', 'fictional');

    // The direct dialog of the real shared knowledge base: the row of the document has its statement counts and the preview of the projection.
    await page.setViewportSize({ width: 1280, height: 820 });
    const dlg = await openDirectDialog(page, state.realKb);
    const tr = await textOf(page);
    const rowA = dlg.locator(`label.claire-srow[data-doc-row="${state.docA}"]`);
    await expect(rowA.locator('[data-statement-count="fictional"]')).toHaveAttribute('data-count', '3');
    const preview = rowA.locator(`[data-contrib-preview="${state.docA}"]`);
    await expect(preview).toHaveAttribute('data-preview-state', 'go');
    await expect(preview).toHaveText(tr('kb.dlg.preview_real', { kept: 3, dropped: 3 }));
    await expectNoRawKeys(page);

    // The contribution: the toast has the counts of the copy, and the dialog closes.
    await rowA.locator('input[name="doc"]').check();
    const answer = page.waitForResponse((res) => res.request().method() === 'POST' && new URL(res.url()).pathname === `/kb/${state.realKb}/contributions`);
    await dlg.locator('.claire-dlg-foot .claire-btn.pri').click();
    const res = await answer;
    expect(res.status()).toBe(201);
    expect(await res.json()).toMatchObject({ kept_statements: 3, dropped_statements: 3 });
    await expect(dlg).toHaveCount(0);
    await expect(page.locator('.claire-toast').last()).toContainText(tr('kb.dlg.contrib_counts', { kept: 3, dropped: 3 }));

    // The copy in the real shared knowledge base has only real statements. Sherlock Holmes stays because the real relation "appears_in" names it.
    await expect.poll(() => activeAssertedPropositions(state.realKb).length).toBe(3);
    expect(activeAssertedPropositions(state.realKb).map((p) => p.worldview)).toEqual(['real', 'real', 'real']);
    const realEntities = srv.runSeeder(['inspect-audit', state.realKb]).entities;
    expect(realEntities.map((e) => e.name).sort()).toEqual(['A Study in Scarlet', 'London', 'Sherlock Holmes']);
    expect(realEntities.find((e) => e.name === 'London').observations).toEqual([LONDON_REAL]);

    // The fictional shared knowledge base takes all statements with their worldviews.
    const ficRes = await request.post(`${srv.origin}/api/v1/kbs/${state.ficKb}/contributions`, { headers: { ...bearer(owner.oauth_write), 'Content-Type': 'application/json' }, data: { document_id: state.docA } });
    expect(ficRes.status()).toBe(201);
    expect(await ficRes.json()).toMatchObject({ kept_statements: 6, dropped_statements: 0 });
    await expect.poll(() => activeAssertedPropositions(state.ficKb).length).toBe(6);
    const ficWorldviews = activeAssertedPropositions(state.ficKb).map((p) => p.worldview);
    expect(ficWorldviews.filter((w) => w === 'real')).toHaveLength(3);
    expect(ficWorldviews.filter((w) => w === 'fictional')).toHaveLength(3);
    expect(errors).toEqual([]);
  });

  test('a real shared knowledge base refuses a document with statements that are not judged, and the judgement in the dialog lets it in', async ({ page, request }) => {
    const errors = watchErrors(page);
    const owner = srv.manifest.accounts.admin;
    const docB = await srv.stageAndSubmit(request, owner.oauth_write, {
      title: 'Marylebone streets',
      text: 'Source: https://example.com/worldview/marylebone — Baker Street is in Marylebone.',
      payload: payload('Marylebone streets', 'Baker Street is in Marylebone.', DOC_B_ENTITIES, DOC_B_RELATIONS),
    });
    expect(docB.submitStatus, JSON.stringify(docB.json)).toBe(200);
    state.docB = docB.documentId;
    expect(await statementCounts(request, state.docB)).toEqual({ real: 3, fictional: 0, unjudged: 0 });
    srv.runSeeder(['unjudge-document', state.docB]);
    expect(await statementCounts(request, state.docB)).toEqual({ real: 0, fictional: 0, unjudged: 3 });

    // The API refuses the document with the code of the projection.
    const refused = await request.post(`${srv.origin}/api/v1/kbs/${state.realKb}/contributions`, { headers: { ...bearer(owner.oauth_write), 'Content-Type': 'application/json' }, data: { document_id: state.docB } });
    expect(refused.status()).toBe(403);
    expect((await refused.json()).error.code).toBe('worldview_unjudged');

    // The dialog shows the refusal before the contribution.
    await page.setViewportSize({ width: 1280, height: 820 });
    const dlg = await openDirectDialog(page, state.realKb);
    const tr = await textOf(page);
    const rowB = dlg.locator(`label.claire-srow[data-doc-row="${state.docB}"]`);
    await expect(rowB.locator('[data-statement-count="unjudged"]')).toHaveAttribute('data-count', '3');
    const preview = rowB.locator(`[data-contrib-preview="${state.docB}"]`);
    await expect(preview).toHaveAttribute('data-preview-state', 'refused');
    await expect(preview).toHaveAttribute('data-preview-refusal', 'worldview_unjudged');
    await expect(preview).toHaveText(tr('kb.dlg.preview_refused', { reason: tr('kb.reason.worldview_unjudged') }));

    // The contribution is refused; the message has the action that judges the document and contributes it again.
    await rowB.locator('input[name="doc"]').check();
    await dlg.locator('.claire-dlg-foot .claire-btn.pri').click();
    const msg = dlg.locator('#claire-direct-msg');
    await expect(msg).toBeVisible();
    await expect(msg).toContainText(tr('kb.reason.worldview_unjudged'));
    const retry = msg.locator('button[data-judge-worldview-retry="1"]');
    await expect(retry).toHaveText(tr('kb.dlg.judge_and_retry'));
    await expect(msg).toContainText(tr('worldview.judge.tokens_note'));
    await expectNoRawKeys(page);

    const judged = page.waitForResponse((res) => res.request().method() === 'POST' && new URL(res.url()).pathname === `/api/v1/kbs/personal/documents/${state.docB}/worldview-judgement`);
    await retry.click();
    const judgedRes = await judged;
    expect(judgedRes.status()).toBe(200);
    expect((await judgedRes.json()).documents.map((d) => [d.document_id, d.status])).toEqual([[state.docB, 'judged']]);
    await expect(dlg).toHaveCount(0);
    await expect(page.locator('.claire-toast').last()).toContainText(tr('kb.dlg.contrib_counts', { kept: 3, dropped: 0 }));
    expect(await statementCounts(request, state.docB)).toEqual({ real: 3, fictional: 0, unjudged: 0 });
    expect(errors).toEqual([]);
  });

  test('Stage 3 worldview workbench and the settings page start the judgement of documents that are not judged', async ({ page, request }) => {
    const errors = watchErrors(page);
    srv.runSeeder(['unjudge-document', state.docB]);
    expect(await statementCounts(request, state.docB)).toEqual({ real: 0, fictional: 0, unjudged: 3 });

    // Stage 3 Contribution / Mediation Hub -> Reality / Fictional workbench: single-document judgement action with provider token note.
    await page.setViewportSize({ width: 1280, height: 820 });
    await authenticateWithCookie(page, srv.manifest.accounts.admin.cookie_token, `${srv.origin}/syndication?stage=mediate`, { origin: srv.origin });
    const tr = await textOf(page);
    await expect(page.locator('[data-stage-btn="mediate"]')).toContainText(tr('home.flow.mediate'));
    const wvTab = page.locator('[data-mediate-filter="worldview"]');
    await expect(wvTab).toContainText(tr('synd.mediate.filter_worldview'));
    await wvTab.click();

    const unjudgedBar = page.locator('#mediate-wv-unjudged-bar');
    await expect(unjudgedBar).toBeVisible({ timeout: 15_000 });
    const docRow = unjudgedBar.locator(`[data-wv-unjudged-doc="${state.docB}"]`);
    await expect(docRow).toBeVisible();
    await expect(docRow.locator('[data-statement-count="unjudged"]')).toHaveAttribute('data-count', '3');
    const judgeDocBtn = docRow.locator(`[data-wv-judge-doc="${state.docB}"]`);
    await expect(judgeDocBtn).toHaveText(tr('synd.mediate.wv.judge_doc_btn'));
    await expect(judgeDocBtn).toHaveAttribute('title', tr('worldview.judge.tokens_note'));

    await Promise.all([
      page.waitForResponse((res) => res.request().method() === 'POST' && new URL(res.url()).pathname === `/api/v1/kbs/personal/documents/${state.docB}/worldview-judgement` && res.status() === 200),
      judgeDocBtn.click(),
    ]);
    await expect(unjudgedBar).toHaveCount(0);
    expect(await statementCounts(request, state.docB)).toEqual({ real: 3, fictional: 0, unjudged: 0 });
    await expectNoRawKeys(page, '#panel-mediate');

    // The settings page of the knowledge bases: the judgement of all documents that are not judged.
    srv.runSeeder(['unjudge-document', state.docB]);
    await page.goto(`${srv.origin}/settings/kb`, { waitUntil: 'domcontentloaded' });
    const allBtn = page.locator('#kb-judge-all-btn');
    await expect(allBtn).toHaveText(tr('worldview.judge.all_button'));
    const answer = page.waitForResponse((res) => res.request().method() === 'POST' && new URL(res.url()).pathname === '/api/v1/kbs/personal/worldview-judgement');
    await allBtn.click();
    const res = await answer;
    expect(res.status()).toBe(200);
    const run = await res.json();
    expect(run.documents.find((d) => d.document_id === state.docB)).toMatchObject({ status: 'judged' });
    await expect(page.locator('#kb-judge-all-msg')).not.toHaveText('');
    await expect(page.locator('#kb-judge-all-msg')).not.toHaveText(tr('worldview.judge.running'));
    await expectNoRawKeys(page);
    expect(await statementCounts(request, state.docB)).toEqual({ real: 3, fictional: 0, unjudged: 0 });
    expect(errors).toEqual([]);
  });
});

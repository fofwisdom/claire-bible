// End-to-end Playwright test for the 3-Stage Syndication Workflow:
// Stage 1 (Interaction): In-App Link Reader (plain text, zero XSS) -> "적재하기" -> Stage 2 One-Stop Ingest auto-fill.
// Stage 2 (Ingestion & Publication): Direct KB Reference Layer (+ 직접 연결, Reverse: 1999 -> 제과 with zero themes), One-Stop Ingest, inline worldview judgement guardrail, and published stream.
// Stage 3 (Contribution / Mediation Hub): Inline contribution approval, direct-KB based_on_real bridge suggestion acceptance, and Reality/Fiction classification workbench without leaving /syndication.
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, expectNoRawKeys } = require('./support/console_pages');
const { buildAdocDetail, startIsolatedServer, REPO_ROOT } = require('./support/isolated_harness');

test.use({ serviceWorkers: 'block' });

function resolvePython() {
  if (process.env.CLAIRE_E2E_PYTHON) return process.env.CLAIRE_E2E_PYTHON;
  const venvPy = path.join(REPO_ROOT, '.venv', 'bin', 'python');
  if (fs.existsSync(venvPy)) return venvPy;
  return 'python3';
}

function buildValidPayload(title, bodyText, entities = [], extra = {}) {
  return {
    schema_version: 'agent-extract-v4',
    summary: `${title} summary describing synthetic test subjects.`,
    detail: buildAdocDetail(title, bodyText),
    key_claims: [`${title} contains verifiable synthetic test claims.`],
    entities,
    relations: [],
    model: 'gemini-3.8-flash',
    ...extra,
  };
}

function seedPendingMediationItems(srv, { pastryNum, revNum, memberDocId }) {
  const pyCode = [
    'import json, sys',
    'from claire.collaboration import contributions',
    'from claire.core import ids',
    'from claire.store import db as dbm, layer_bridges',
    'db_path, pastry_num, rev_num, member_doc_id = sys.argv[1:5]',
    'conn = dbm.connect_existing(db_path)',
    'try:',
    '    pastry_id = int(conn.execute("SELECT id FROM knowledge_bases WHERE number=?", (ids.parse_public_id(pastry_num),)).fetchone()["id"])',
    '    rev_id = int(conn.execute("SELECT id FROM knowledge_bases WHERE number=?", (ids.parse_public_id(rev_num),)).fetchone()["id"])',
    '    mem_row = conn.execute("SELECT kb_id, account_id FROM documents d JOIN knowledge_bases kb ON kb.id = d.kb_id WHERE d.id=?", (member_doc_id,)).fetchone()',
    '    contrib = contributions.contribute_direct(conn, kb_id=pastry_id, source_kb_id=int(mem_row["kb_id"]), source_document_id=member_doc_id, contributor_account_id=int(mem_row["account_id"]), approved=False, pending=True)',
    '    rev_ent = conn.execute("SELECT id FROM entities WHERE kb_id=? AND norm_name=\'sachertorte\'", (rev_id,)).fetchone()["id"]',
    '    rev_doc = conn.execute("SELECT id FROM documents WHERE kb_id=? LIMIT 1", (rev_id,)).fetchone()["id"]',
    '    pastry_ent = conn.execute("SELECT id FROM entities WHERE kb_id=? AND norm_name=\'sachertorte\'", (pastry_id,)).fetchone()["id"]',
    '    sug = layer_bridges.upsert_suggestion(conn, source_kb_id=rev_id, source_entity_id=rev_ent, source_document_id=rev_doc, target_theme_id=None, target_kb_id=pastry_id, target_entity_id=pastry_ent, target_norm_name="sachertorte", target_entity_type="Concept", proposed_bridge_kind="based_on_real", score=0.94)',
    '    conn.commit()',
    '    print(json.dumps({"contribution_number": ids.format_public_id(int(contrib["public_id"])), "suggestion_id": int(sug["id"]), "rev_kb_id": rev_id, "pastry_kb_id": pastry_id}))',
    'finally:',
    '    conn.close()',
  ].join('\n');
  const out = execFileSync(resolvePython(), ['-c', pyCode, srv.dbPath, pastryNum, revNum, memberDocId], { cwd: REPO_ROOT, env: srv.env, encoding: 'utf8' }).trim();
  return JSON.parse(out);
}

test.describe('3-Stage Syndication, Direct KB Reference Layers, and Unified Mediation Hub', () => {
  let srv = null;

  test.beforeAll(async () => {
    test.setTimeout(90_000);
    srv = await startIsolatedServer();
  });

  test.afterAll(async () => {
    if (srv) await srv.stop();
  });

  test('Stage 1 link reader -> Stage 2 direct KB layer & worldview judgement guardrail -> Stage 3 inline mediation hub', async ({ browser, request }) => {
    test.setTimeout(120_000);
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const memberCookie = srv.manifest.accounts.member.cookie_token;
    const memberWrite = srv.manifest.accounts.member.oauth_write;

    // 1. Create curated real KBs "제과" and "제빵" and fictional KB "Reverse: 1999" with ZERO themes.
    const pastryKb = await srv.cookieRequest('POST', '/api/v1/kbs', adminCookie, { label: '제과', knowledge_type: 'real', is_public: true });
    expect(pastryKb.status).toBe(201);
    const pastryNum = pastryKb.json.knowledge_base.number;

    const bakeryKb = await srv.cookieRequest('POST', '/api/v1/kbs', adminCookie, { label: '제빵', knowledge_type: 'real', is_public: true });
    expect(bakeryKb.status).toBe(201);
    const bakeryNum = bakeryKb.json.knowledge_base.number;

    const revKb = await srv.cookieRequest('POST', '/api/v1/kbs', adminCookie, { label: 'Reverse: 1999', knowledge_type: 'fictional', is_public: true });
    expect(revKb.status).toBe(201);
    const revNum = revKb.json.knowledge_base.number;

    // Open and join member to 제과.
    expect((await srv.cookieRequest('PATCH', `/api/v1/kbs/${pastryNum}`, adminCookie, { join_policy: 'open' })).status).toBe(200);
    expect((await srv.cookieRequest('POST', `/api/v1/kbs/${pastryNum}/members`, memberCookie)).status).toBe(201);

    // Seed Sachertorte into 제과 (real) and Reverse: 1999 (fictional).
    const pastrySeed = await srv.stageAndSubmit(request, adminWrite, {
      title: 'Sachertorte 1832 Origin',
      text: 'Franz Sacher created the Sachertorte in Vienna in 1832.',
      payload: buildValidPayload('Sachertorte 1832 Origin', 'Franz Sacher created the Sachertorte in Vienna in 1832.', [{ name: 'Sachertorte', type: 'Concept', worldview: 'real', aliases: ['자허토르테'], observations: ['Real Viennese chocolate cake created in 1832.'] }]),
    });
    expect(pastrySeed.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${pastryNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' }, data: { document_id: pastrySeed.documentId } })).status()).toBe(201);

    // In this story the Sachertorte is an enchanted cake: a fictional version of the real cake, thus a fictional entity (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md rule U3). A based_on_real bridge needs a fictional source entity.
    const revSeed = await srv.stageAndSubmit(request, adminWrite, {
      title: 'Reverse 1999 Vienna 1913',
      text: 'In the fictional 1913 Vienna chapter, a character shares an enchanted Sachertorte at a café.',
      payload: buildValidPayload('Reverse 1999 Vienna 1913', 'In the fictional 1913 Vienna chapter, a character shares an enchanted Sachertorte at a café.', [{ name: 'Sachertorte', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Fictional story clue referencing Viennese cake.'] }]),
    });
    expect(revSeed.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${revNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' }, data: { document_id: revSeed.documentId } })).status()).toBe(201);

    // Seed 1 document in the personal KB of the admin whose units the seeder makes not judged (as an extraction of an older server).
    // The worldview judgement uses the server provider of the account; in this harness the admin has the mock provider.
    const docStage2Unjudged = await srv.stageAndSubmit(request, adminWrite, {
      title: 'Stage2 Unjudged Vienna Cake Note',
      text: 'Historical glaze technique for Viennese apricot chocolate torte.',
      payload: buildValidPayload('Stage2 Unjudged Vienna Cake Note', 'Historical glaze technique for Viennese apricot chocolate torte.', [{ name: 'Apricot Glaze', type: 'Concept', worldview: 'real', aliases: [], observations: ['Classic pastry glaze.'] }]),
    });
    expect(docStage2Unjudged.submitStatus).toBe(200);
    srv.runSeeder(['unjudge-document', docStage2Unjudged.documentId]);

    const docStage2Multi = await srv.stageAndSubmit(request, adminWrite, {
      title: 'Stage2 Multi-KB Brioche Note',
      text: 'Brioche dough enriches Viennese pastry and bakery traditions.',
      payload: buildValidPayload('Stage2 Multi-KB Brioche Note', 'Brioche dough enriches Viennese pastry and bakery traditions.', [{ name: 'Brioche', type: 'Concept', worldview: 'real', aliases: [], observations: ['Enriched yeast bread and pastry dough.'] }]),
    });
    expect(docStage2Multi.submitStatus).toBe(200);

    const docStage2Mixed = await srv.stageAndSubmit(request, adminWrite, {
      title: 'Stage2 Mixed Sachertorte Lore Note',
      text: 'Sachertorte was created in Vienna in 1832 and appears as a magic relic in a fictional 1913 story.',
      payload: buildValidPayload('Stage2 Mixed Sachertorte Lore Note', 'Sachertorte was created in Vienna in 1832 and appears as a magic relic in a fictional 1913 story.', [
        { name: 'Sachertorte History', type: 'Concept', worldview: 'real', aliases: [], observations: ['Created in Vienna in 1832.'] },
        { name: 'Enchanted Sachertorte', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Grants visions in the 1913 chapter.'] },
      ]),
    });
    expect(docStage2Mixed.submitStatus).toBe(200);

    // Seed member's real doc + pending contribution to 제과 + pending direct-KB based_on_real bridge suggestion (Reverse: 1999 -> 제과).
    const memberRealDoc = await srv.stageAndSubmit(request, memberWrite, {
      title: 'Member Linzer Torte Record',
      text: 'Linzer torte is one of the oldest known cake recipes from Austria.',
      payload: buildValidPayload('Member Linzer Torte Record', 'Linzer torte is one of the oldest known cake recipes from Austria.', [{ name: 'Linzer Torte', type: 'Concept', worldview: 'real', aliases: [], observations: ['Austrian lattice pastry.'] }]),
    });
    expect(memberRealDoc.submitStatus).toBe(200);
    const seeded = seedPendingMediationItems(srv, { pastryNum, revNum, memberDocId: memberRealDoc.documentId });

    // Confirm zero themes exist before starting the browser journey.
    const adminThemes = await srv.cookieRequest('GET', '/api/admin/themes', adminCookie);
    expect(adminThemes.status).toBe(200);
    expect(adminThemes.json.themes || []).toEqual([]);

    const ctx = await browser.newContext({ baseURL: srv.baseUrl, serviceWorkers: 'block', locale: 'ko-KR', viewport: { width: 1500, height: 920 } });
    const page = await ctx.newPage();
    const pageErrors = [];
    page.on('pageerror', (err) => {
      if (!err.message.includes('Service worker is disabled because the context is sandboxed')) pageErrors.push(err.message);
    });

    try {
      const NOW = Math.floor(Date.now() / 1000);
      const author = { iri: 'https://remote.example/users/vienna', name: 'Vienna Historian', handle: '@vienna@remote.example' };
      const post91 = {
        id: '91',
        object_iri: 'https://remote.example/notes/91',
        url: 'https://remote.example/@vienna/91',
        type: 'Note',
        author,
        announced_by: null,
        name: 'Vienna Pastry Archive',
        summary: null,
        sensitive: false,
        text: 'Check out the 1832 Sachertorte history archive!',
        language: 'en',
        attachments: 0,
        in_reply_to: null,
        in_timeline: true,
        published_at: NOW - 120,
        updated_at: null,
        received_at: NOW - 100,
        unread: true,
        starred: false,
        mention: false,
        linked: null,
        links: [{ url: 'https://vienna.example/sachertorte', label: 'Sachertorte 1832 Archive' }],
      };
      const jsonResp = (body, status = 200) => ({ status, contentType: 'application/json', body: JSON.stringify(body) });
      await page.route('**/api/federation/timeline?**', (route) => route.fulfill(jsonResp({ items: [post91], next_max_id: null, counts: { total: 1, unread: 1, starred: 0, mentions: 0, unread_mentions: 0, ingested: 0, published: 0 } })));
      await page.route('**/api/federation/timeline/91', (route) => {
        if (route.request().method() === 'PATCH') return route.fulfill(jsonResp({ item: { ...post91, unread: false }, counts: { total: 1, unread: 0, starred: 0, mentions: 0, unread_mentions: 0, ingested: 0, published: 0 } }));
        const detail = { ...post91, render_url: '/render/remote/91?t=test' };
        return route.fulfill(jsonResp({ item: detail, thread: [detail] }));
      });
      await page.route('**/api/federation/timeline/91/context', (route) => route.fulfill(jsonResp({ state: 'recent', pending: false })));
      await page.route('**/render/remote/**', (route) => route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><html><body><p>Vienna Pastry Archive post</p></body></html>' }));
      await page.route('**/api/federation/following?**', (route) => route.fulfill(jsonResp({ total: 0, limit: 1000, items: [], next_max_id: null })));
      await page.route('**/api/federation/status', (route) => route.fulfill(jsonResp({ handle: '@admin@claire.example', actor_id: 'https://claire.example/ap/actors/1', is_actor: true, actor_state: 'active', discoverable: true, followers: { total: 0 }, pending_tasks: 0 })));
      await page.route('**/api/federation/objects?**', (route) => route.fulfill(jsonResp({ total: 0, items: [], next_max_id: null })));
      await page.route('**/api/syndication/link-preview', (route) => route.fulfill(jsonResp({
        ok: true,
        url: 'https://vienna.example/sachertorte',
        final_url: 'https://vienna.example/sachertorte',
        title: 'Sachertorte 1832 Archive',
        text: 'Franz Sacher created the Sachertorte in Vienna in 1832.',
        paragraphs: ['Franz Sacher created the Sachertorte in Vienna in 1832.', '<script>window.__pwned = 1</script>'],
        truncated: false,
      })));

      // ── (a) Stage 1: In-App Link Reader -> "적재하기" -> Stage 2 One-Stop Auto-Fill ──
      await authenticateWithCookie(page, adminCookie, '/syndication?stage=collect', { origin: srv.origin });
      await expect(page.locator('[data-stage-btn]')).toHaveCount(3);
      await expect(page.locator('[data-stage-btn="publish"]')).toHaveCount(0);
      await expect(page.locator('[data-stage-btn="mediate"]')).toContainText('3. 기여/중재');
      await expect(page.locator('#stage-mediate-counts')).toContainText('3');
      await expect(page.locator('#panel-client')).toBeVisible();
      await expect(page.locator('#kb-select-control')).toBeVisible();

      await page.locator('.synd-post').first().click();
      const previewChip = page.locator('[data-preview-url="https://vienna.example/sachertorte"]').first();
      await expect(previewChip).toBeVisible({ timeout: 15_000 });
      await previewChip.click();

      const linkDlg = page.locator('#modal-link-reader');
      await expect(linkDlg).toHaveAttribute('open', '');
      await expect(page.locator('#link-reader-body')).toContainText('Franz Sacher created the Sachertorte in Vienna in 1832.');
      await expect(page.locator('#link-reader-body')).toContainText('<script>window.__pwned = 1</script>');
      expect(await page.evaluate(() => window.__pwned)).toBeUndefined();

      await page.locator('#btn-link-reader-ingest').click();
      await expect(linkDlg).not.toHaveAttribute('open', '');
      await expect(page.locator('#panel-kb')).toBeVisible();
      await expect(page.locator('[data-stage-btn="ingest"]')).toHaveAttribute('aria-current', 'page');
      await expect(page.locator('#synd-onestop-url')).toHaveValue('https://vienna.example/sachertorte');

      // ── (b) Stage 2: Single Topbar KB Switcher (no duplicate #synd-onestop-target), Multi-Select Reader Contribution Popover & Exclusivity, Guardrail ──
      await expect(page.locator('#synd-onestop-target')).toHaveCount(0);
      await expect(page.locator('#folder-route-kbs')).toHaveCount(0);
      await expect(page.locator('#tree-route-kbs')).toHaveCount(0);
      await expect(page.locator('[data-quick-route-doc]')).toHaveCount(0);

      // Select unjudged personal doc, open reader #btn-reader-contribute-kb popover next to [data-open-publish], and trigger worldview_unjudged guardrail for 제과.
      const kbSelect = page.locator('#kb-select-control');
      await expect(kbSelect).toBeVisible();
      await expect(kbSelect.locator(`option[data-kb-number="${pastryNum}"]`)).toBeAttached({ timeout: 15_000 });
      const pastryOptVal = await kbSelect.locator(`option[data-kb-number="${pastryNum}"]`).getAttribute('value');
      const personalOptVal = await kbSelect.locator('option').first().getAttribute('value');
      expect(personalOptVal).not.toBe(pastryOptVal);
      expect(await kbSelect.locator('option').first().textContent()).not.toMatch(/\((현실|허구)\)$/);
      const unjudgedRow = page.locator(`#headlines-container [data-row-id="${docStage2Unjudged.documentId}"] [data-click-row]`);
      await expect(unjudgedRow).toBeVisible({ timeout: 15_000 });
      await unjudgedRow.click();

      const contribBtn = page.locator('#btn-reader-contribute-kb');
      await expect(contribBtn).toBeVisible();
      await expect(page.locator('#reader-content .doc-host-strip [data-open-publish]')).toBeVisible();
      const unjudgedWv = page.locator('#reader-content [data-reader-worldview="unjudged"]');
      await expect(unjudgedWv).toBeVisible();
      await expect(unjudgedWv.locator('[data-reader-worldview-kind="unjudged"]')).toHaveText('미판정');
      await expect(unjudgedWv.locator('[data-statement-counts]')).toBeVisible();
      await contribBtn.click();
      const contribPop = page.locator('#pop-contribute-kb');
      await expect(contribPop).toBeVisible();
      await expect(contribPop.locator('.synd-contrib-pop-doc-wv [data-reader-worldview="unjudged"]')).toBeVisible();

      const pastryCheck = contribPop.locator(`[data-contrib-kb-check="${pastryNum}"]`);
      await expect(pastryCheck).toBeVisible();
      await pastryCheck.check();
      const blockedRouteResp = page.waitForResponse((res) => res.url().includes(`/kb/${pastryNum}/contributions`) && res.request().method() === 'POST');
      await contribPop.locator('#btn-contribute-kb-submit').click();
      const blockedRoute = await blockedRouteResp;
      expect(blockedRoute.status()).toBe(403);
      expect((await blockedRoute.json()).error).toBe('worldview_unjudged');

      const guardrail = page.locator('#synd-route-guardrail');
      await expect(guardrail).toBeVisible();
      await expect(guardrail).toContainText('제과에 보내지 않았습니다');
      await expect(guardrail).toContainText('문서에 미판정 진술이 있습니다.');
      const guardBtn = guardrail.locator('[data-guardrail-judge-route="1"]');
      await expect(guardBtn).toBeVisible();
      await expect(guardBtn).toHaveText('세계관 판정 후 다시 보내기');
      const judgePromise = page.waitForResponse((res) => res.url().includes(`/api/v1/kbs/personal/documents/${docStage2Unjudged.documentId}/worldview-judgement`) && res.request().method() === 'POST');
      const retryRoutePromise = page.waitForResponse((res) => res.url().includes(`/kb/${pastryNum}/contributions`) && res.request().method() === 'POST');
      await guardBtn.click();
      expect((await judgePromise).status()).toBe(200);
      expect((await retryRoutePromise).status()).toBe(201);
      await expect(guardrail).toBeHidden();

      // Test real/fictional exclusivity, conflict correction gate, multi-select same-worldview submit, and already-contributed state on docStage2Multi.
      const multiRow = page.locator(`#headlines-container [data-row-id="${docStage2Multi.documentId}"] [data-click-row]`);
      await expect(multiRow).toBeVisible({ timeout: 15_000 });
      await multiRow.click();
      const multiWv = page.locator('#reader-content [data-reader-worldview="real"]');
      await expect(multiWv).toBeVisible();
      await expect(multiWv.locator('[data-reader-worldview-kind="real"]')).toHaveText('현실');
      await expect(multiWv.locator('[data-statement-counts]')).toBeVisible();
      await expect(page.locator('#reader-content .doc-ent-chip[data-entity-worldview="real"]').first()).toContainText('현실');
      await page.locator('#btn-reader-contribute-kb').click();
      await expect(contribPop).toBeVisible();
      await expect(contribPop.locator('.synd-contrib-pop-doc-wv [data-reader-worldview="real"]')).toBeVisible();

      const multiPastry = contribPop.locator(`[data-contrib-kb-check="${pastryNum}"]`);
      const multiBakery = contribPop.locator(`[data-contrib-kb-check="${bakeryNum}"]`);
      const multiRev = contribPop.locator(`[data-contrib-kb-check="${revNum}"]`);
      const lockNote = contribPop.locator('[data-contrib-lock-note]');
      const conflictAlert = contribPop.locator('[data-contrib-conflict="1"]');
      const submitBtn = contribPop.locator('#btn-contribute-kb-submit');

      // Exclusivity: checking a real KB locks fictional checkboxes and shows lock note; unchecking unlocks.
      await multiPastry.check();
      await expect(multiRev).toBeDisabled();
      await expect(multiRev).toHaveAttribute('data-worldview-locked', '1');
      await expect(lockNote).toBeVisible();
      await multiPastry.uncheck();
      await expect(multiRev).toBeEnabled();
      await expect(lockNote).toBeHidden();

      // Conflict correction gate: force-check real + fictional simultaneously -> conflict alert + disabled submit; uncheck fictional -> enabled submit.
      await multiPastry.check();
      await page.evaluate((rNum) => {
        const cb = document.querySelector(`#pop-contribute-kb [data-contrib-kb-check="${rNum}"]`);
        if (cb) {
          cb.disabled = false;
          cb.checked = true;
          cb.dispatchEvent(new Event('change', { bubbles: true }));
        }
      }, revNum);
      await expect(conflictAlert).toBeVisible();
      await expect(submitBtn).toBeDisabled();
      await multiRev.uncheck();
      await expect(conflictAlert).toBeHidden();
      await expect(submitBtn).toBeEnabled();

      // Multi-select same worldview (제과 + 제빵) and submit in one action.
      await multiBakery.check();
      const contribP1 = page.waitForResponse((res) => res.url().includes(`/kb/${pastryNum}/contributions`) && res.request().method() === 'POST');
      const contribP2 = page.waitForResponse((res) => res.url().includes(`/kb/${bakeryNum}/contributions`) && res.request().method() === 'POST');
      await submitBtn.click();
      expect((await contribP1).status()).toBe(201);
      expect((await contribP2).status()).toBe(201);
      await expect(contribPop).toBeHidden();

      // Reopening popover shows 제과 & 제빵 checked and enabled (so admin can uncheck/correct), and submit disabled until a change is made.
      await page.locator('#btn-reader-contribute-kb').click();
      await expect(contribPop).toBeVisible();
      const reopenPastry = contribPop.locator(`[data-contrib-kb-check="${pastryNum}"]`);
      const reopenBakery = contribPop.locator(`[data-contrib-kb-check="${bakeryNum}"]`);
      await expect(reopenPastry).toHaveAttribute('data-already-contributed', '1');
      await expect(reopenPastry).toBeChecked();
      await expect(reopenPastry).toBeEnabled();
      await expect(reopenBakery).toHaveAttribute('data-already-contributed', '1');
      await expect(reopenBakery).toBeChecked();
      await expect(reopenBakery).toBeEnabled();
      await expect(submitBtn).toBeDisabled();

      // Unchecking 제빵 from personal KB reader removes that contribution.
      await reopenBakery.uncheck();
      await expect(submitBtn).toBeEnabled();
      await expect(submitBtn).toContainText('해제');
      const removeBakeryResp = page.waitForResponse((res) => res.url().includes(`/kb/${bakeryNum}/contributions/`) && (res.request().method() === 'DELETE' || (res.request().method() === 'POST' && res.url().endsWith('/remove'))));
      await submitBtn.click();
      expect((await removeBakeryResp).ok()).toBe(true);
      await expect(contribPop).toBeHidden();

      // Confirm 제빵 is now unchecked while 제과 remains checked.
      await page.locator('#btn-reader-contribute-kb').click();
      await expect(contribPop).toBeVisible();
      await expect(contribPop.locator(`[data-contrib-kb-check="${bakeryNum}"]`)).not.toBeChecked();
      await expect(contribPop.locator(`[data-contrib-kb-check="${pastryNum}"]`)).toBeChecked();
      await contribPop.locator('[data-contrib-cancel="1"]').click();
      await expect(contribPop).toBeHidden();

      // Topbar KB switcher browsing: selecting 제과 shows both Sachertorte and Brioche, and #btn-reader-contribute-kb works directly inside Shared KB reader to remove Brioche.
      await kbSelect.selectOption(pastryOptVal);
      await expect(kbSelect.locator('option').first()).toHaveAttribute('value', personalOptVal);
      await expect(page.locator('#headlines-container')).toContainText('Sachertorte 1832 Origin', { timeout: 15_000 });
      await expect(page.locator('#headlines-container')).toContainText('Stage2 Multi-KB Brioche Note', { timeout: 15_000 });
      await page.locator('#headlines-container [data-click-row]', { hasText: 'Stage2 Multi-KB Brioche Note' }).click();
      const sharedContribBtn = page.locator('#btn-reader-contribute-kb');
      await expect(sharedContribBtn).toBeVisible();
      await sharedContribBtn.click();
      await expect(contribPop).toBeVisible();
      const sharedPastryChk = contribPop.locator(`[data-contrib-kb-check="${pastryNum}"]`);
      await expect(sharedPastryChk).toBeChecked();
      await expect(sharedPastryChk).toBeEnabled();
      await sharedPastryChk.uncheck();
      const removePastryResp = page.waitForResponse((res) => res.url().includes(`/kb/${pastryNum}/contributions/`) && (res.request().method() === 'DELETE' || (res.request().method() === 'POST' && res.url().endsWith('/remove'))));
      await contribPop.locator('#btn-contribute-kb-submit').click();
      expect((await removePastryResp).ok()).toBe(true);
      await expect(contribPop).toBeHidden();
      await expect(page.locator('#headlines-container')).not.toContainText('Stage2 Multi-KB Brioche Note', { timeout: 15_000 });

      await kbSelect.selectOption(personalOptVal);
      await expect(page.locator('#headlines-container')).toContainText('Stage2 Multi-KB Brioche Note', { timeout: 15_000 });

      // Mixed document (real + fictional statements) allows checking and submitting both real and fictional shared KBs simultaneously with projection notice.
      const mixedRow = page.locator(`#headlines-container [data-row-id="${docStage2Mixed.documentId}"] [data-click-row]`);
      await expect(mixedRow).toBeVisible({ timeout: 15_000 });
      await mixedRow.click();
      await expect(page.locator('#reader-content [data-reader-worldview="mixed"]')).toBeVisible();
      await page.locator('#btn-reader-contribute-kb').click();
      await expect(contribPop).toBeVisible();
      const mixedPastry = contribPop.locator(`[data-contrib-kb-check="${pastryNum}"]`);
      const mixedRev = contribPop.locator(`[data-contrib-kb-check="${revNum}"]`);
      await mixedPastry.check();
      await expect(mixedRev).toBeEnabled();
      await mixedRev.check();
      await expect(conflictAlert).toBeHidden();
      await expect(lockNote).toBeVisible();
      await expect(lockNote).toContainText('1');
      await page.screenshot({ path: '/home/fow/.gemini/antigravity/brain/67f84f56-796a-4e17-a7ac-db2ac83a26d0/syndication_mixed_contrib_popover.png', fullPage: false });
      const mixedRealResp = page.waitForResponse((res) => res.url().includes(`/kb/${pastryNum}/contributions`) && res.request().method() === 'POST');
      const mixedFicResp = page.waitForResponse((res) => res.url().includes(`/kb/${revNum}/contributions`) && res.request().method() === 'POST');
      await submitBtn.click();
      expect((await mixedRealResp).status()).toBe(201);
      expect((await mixedFicResp).status()).toBe(201);
      await expect(contribPop).toBeHidden();

      // Test Stage 2 One-Stop Ingest bar: viewing Reverse: 1999 (허구) shows #synd-onestop-share-check checked, pure-real note skips auto-contribution with confirm button, and unchecking ingests into personal KB only.
      const revOptVal = await kbSelect.locator(`option[data-kb-number="${revNum}"]`).getAttribute('value');
      await kbSelect.selectOption(revOptVal);
      const shareCheck = page.locator('#synd-onestop-share-check');
      await expect(shareCheck).toBeVisible();
      await expect(shareCheck).toBeChecked();
      await page.locator('#synd-onestop-url').fill('Vienna 1885 pastry craft reference note');
      const onestopFicPromise = page.waitForResponse((res) => res.url().includes('/api/v1/kbs/personal/ingest') && res.request().method() === 'POST');
      await page.locator('#synd-onestop-submit').click();
      const onestopFicRes = await onestopFicPromise;
      expect(onestopFicRes.status()).toBe(200);
      const onestopFicJson = await onestopFicRes.json();
      expect(onestopFicJson.contribution_error).toBe('worldview_no_fictional_statement');
      await expect(page.locator('#synd-onestop-status [data-onestop-confirm-fictional="1"]')).toBeVisible();
      await page.screenshot({ path: '/home/fow/.gemini/antigravity/brain/67f84f56-796a-4e17-a7ac-db2ac83a26d0/syndication_onestop_fictional_guardrail.png', fullPage: false });

      // Uncheck #synd-onestop-share-check and verify ingest sends no target_kb_number (personal KB only).
      await shareCheck.uncheck();
      await expect(shareCheck).not.toBeChecked();
      await page.locator('#synd-onestop-url').fill('Personal-only Vienna coffeehouse note');
      let personalOnlyReqBody = null;
      const onestopPersonalPromise = page.waitForResponse(async (res) => {
        if (res.url().includes('/api/v1/kbs/personal/ingest') && res.request().method() === 'POST') {
          personalOnlyReqBody = res.request().postDataJSON();
          return true;
        }
        return false;
      });
      await page.locator('#synd-onestop-submit').click();
      const onestopPersonalRes = await onestopPersonalPromise;
      expect(onestopPersonalRes.status()).toBe(200);
      expect(personalOnlyReqBody.target_kb_number).toBeUndefined();
      const onestopPersonalJson = await onestopPersonalRes.json();
      expect(onestopPersonalJson.contribution_number).toBeNull();
      await kbSelect.selectOption(personalOptVal);

      // Connect personal KB directly to Reverse: 1999 via Stage 2 "+ 직접 연결" modal (ZERO themes exist!).
      await page.locator('#btn-layer-connect').click();
      const layerDlg = page.locator('#modal-layer-connect');
      await expect(layerDlg).toHaveAttribute('open', '');
      await page.locator('#layer-connect-kind').selectOption('kb');
      await expect(page.locator(`#layer-connect-kb option[value="${revNum}"]`)).toBeAttached({ timeout: 15_000 });
      await page.locator('#layer-connect-kb').selectOption(revNum);
      const subPromise = page.waitForResponse((res) => res.url().includes('/api/v1/kbs/personal/layers') && res.request().method() === 'POST');
      await page.locator('#btn-layer-connect-submit').click();
      expect((await subPromise).status()).toBe(201);
      await expect(layerDlg).not.toHaveAttribute('open', '');
      await expect(page.locator('#tree-ref-layers')).toContainText('Reverse: 1999');

      // Also verify direct KB reference layer Reverse: 1999 -> 제과 (no theme needed) via console layers API.
      const revSubRes = await srv.cookieRequest('POST', `/api/v1/kbs/${revNum}/layers`, adminCookie, { target_kb_number: pastryNum, auto_ground_ingest: true });
      expect(revSubRes.status).toBe(201);
      expect(revSubRes.json.subscription.target_kind).toBe('kb');
      expect(revSubRes.json.subscription.target_kb_number).toBe(pastryNum);

      // Published stream filter inside Stage 2 opens cleanly.
      await page.locator('[data-tree-kind="virtual"][data-tree-val="published"]').click();
      await expect(page.locator('[data-stage-btn="ingest"]')).toHaveAttribute('aria-current', 'page');
      await expect(page.locator('#panel-kb')).toBeVisible();
      await expect(page.locator('[data-tree-kind="virtual"][data-tree-val="published"]')).toHaveClass(/active/);

      // ── (c) Stage 3: Unified Inline Moderation Hub (zero page hops) ──
      await page.locator('[data-stage-btn="mediate"]').click();
      await expect(page.locator('#panel-mediate')).toBeVisible();
      await expect(page.locator('#kb-select-control')).toBeVisible();
      await expectNoRawKeys(page, '#panel-mediate');
      // Workflow graph renders Reality/Fiction -> Queue -> Shared KB Manage (and admin views).
      const workflow = page.locator('.synd-mediate-workflow[role="tablist"]');
      await expect(workflow).toBeVisible();
      await expect(workflow.locator('[data-mediate-view="worldview"]')).toBeVisible();
      await expect(workflow.locator('[data-mediate-view="queue"]')).toHaveAttribute('aria-selected', 'true');
      await expect(workflow.locator('[data-mediate-view="kb_manage"]')).toBeVisible();
      // The queue sub-filter bar has 5 filters: all, contributions, bridges, unjudged, and worldview (현실/허구 구분).
      await expect(page.locator('[data-mediate-filter]')).toHaveCount(5);
      await expect(page.locator('[data-mediate-filter="unjudged"]')).toBeVisible();
      const wvFilterTab = page.locator('[data-mediate-filter="worldview"]');
      await expect(wvFilterTab).toBeVisible();

      // 1) Approve pending contribution inline.
      await page.locator('[data-mediate-filter="contributions"]').click();
      const approveBtn = page.locator(`[data-mediate-approve-kb="${pastryNum}"][data-mediate-approve-num="${seeded.contribution_number}"]`);
      await expect(approveBtn).toBeVisible({ timeout: 15_000 });
      const approvePromise = page.waitForResponse((res) => res.url().includes(`/kb/${pastryNum}/contributions/${seeded.contribution_number}`) && res.request().method() === 'PATCH');
      await approveBtn.click();
      expect((await approvePromise).status()).toBe(200);

      // 2) Accept based_on_real direct-KB bridge suggestion inline & verify persistent graph banner + direct bridge panel.
      await page.locator('[data-mediate-filter="bridges"]').click();
      const acceptBtn = page.locator(`[data-mediate-accept-kb="${revNum}"][data-mediate-accept-id="${seeded.suggestion_id}"]`);
      await expect(acceptBtn).toBeVisible({ timeout: 15_000 });
      const acceptPromise = page.waitForResponse((res) => res.url().includes(`/api/v1/kbs/${revNum}/bridge-suggestions/${seeded.suggestion_id}/accept`) && res.request().method() === 'POST');
      await acceptBtn.click();
      expect((await acceptPromise).status()).toBe(200);

      const acceptedBanner = page.locator('[data-mediate-accepted-banner="1"]');
      await expect(acceptedBanner).toBeVisible();
      const acceptedGraphHref = await acceptedBanner.locator('[data-mediate-open-accepted-graph="1"]').getAttribute('href');
      expect(acceptedGraphHref).toContain(`/kb/${revNum}/entities`);
      expect(acceptedGraphHref).toContain('layers=1');
      await page.locator('#btn-mediate-manual-toggle').click();
      await expect(page.locator('#mediate-manual-panel')).toBeVisible();
      await expect(page.locator('#mediate-manual-form')).toBeVisible();
      await expectNoRawKeys(page, '#panel-mediate');
      await page.screenshot({ path: path.join('test-results', 'phase4-bridges', 'mediation_hub_accepted_light.png'), fullPage: false });
      await page.locator('#mediate-manual-panel [data-mediate-manual-close="1"]').click();
      await expect(page.locator('#mediate-manual-panel')).toBeHidden();

      // 3) Unjudged document appears in Stage 3 count & "전체"/"미판정 문서" queue and can be judged inline.
      srv.runSeeder(['unjudge-document', docStage2Unjudged.documentId]);
      await page.locator('#btn-mediate-refresh').click();
      await expect(page.locator('#stage-mediate-counts')).toContainText('1');
      await page.locator('[data-mediate-filter="unjudged"]').click();
      const unjudgedQueueItem = page.locator(`#mediate-queue [data-mediate-key="unjudged:${docStage2Unjudged.documentId}"]`);
      await expect(unjudgedQueueItem).toBeVisible({ timeout: 15_000 });
      await unjudgedQueueItem.click();
      const inlineJudgeBtn = page.locator(`#mediate-detail [data-wv-judge-doc="${docStage2Unjudged.documentId}"]`);
      await expect(inlineJudgeBtn).toBeVisible();
      await Promise.all([
        page.waitForResponse((res) => res.url().includes(`/api/v1/kbs/personal/documents/${docStage2Unjudged.documentId}/worldview-judgement`) && res.request().method() === 'POST' && res.status() === 200),
        inlineJudgeBtn.click(),
      ]);
      await expect(page.locator('#stage-mediate-counts')).toContainText('대기 없음');

      // 4) Open embedded Shared KB Manage workflow tab without leaving /syndication.
      await workflow.locator('[data-mediate-view="kb_manage"]').click();
      await expect(page.locator('#mediate-kb-manage-panel')).toBeVisible();
      await expect(page.locator('#settings-kb-manage-host')).toBeVisible();
      await expectNoRawKeys(page, '#panel-mediate');

      // 5) Open Reality/Fiction workbench tab, verify entities load and entity detail renders cleanly.
      await workflow.locator('[data-mediate-view="worldview"]').click();
      await expect(page.locator('#mediate-wv-controls')).toBeVisible();
      const firstWvEntity = page.locator('#mediate-queue [data-mediate-wv-entity]').first();
      await expect(firstWvEntity).toBeVisible({ timeout: 15_000 });
      await firstWvEntity.click();
      const wvDetail = page.locator('#mediate-detail [data-mediate-detail="worldview"]');
      await expect(wvDetail).toBeVisible({ timeout: 15_000 });
      await expect(wvDetail.locator('h2')).toBeVisible();
      await expectNoRawKeys(page, '#panel-mediate');

      // Stayed inside /syndication throughout with zero JS errors; also verify ?stage=contribute alias.
      await expect(page).toHaveURL(/\/syndication\?stage=mediate/);
      await page.goto('/syndication?stage=contribute', { waitUntil: 'domcontentloaded' });
      await expect(page.locator('[data-stage-btn="mediate"]')).toHaveAttribute('aria-current', 'page');
      await expect(page.locator('#panel-mediate')).toBeVisible();
      await expect(page).toHaveURL(/\/syndication\?stage=contribute/);
      expect(pageErrors).toEqual([]);
    } finally {
      await ctx.close();
    }

    // Confirm backend state: the direct-KB bridge is active, and docStage2Unjudged has judged statements.
    const bridgesRes = await srv.cookieRequest('GET', `/api/v1/kbs/${revNum}/bridges`, adminCookie);
    expect(bridgesRes.status).toBe(200);
    expect((bridgesRes.json.items || []).some((b) => b.target_kind === 'kb' && b.target_kb_number === pastryNum && b.bridge_kind === 'based_on_real')).toBe(true);

    const doc2After = await srv.cookieRequest('GET', `/api/v1/kbs/personal/documents/${docStage2Unjudged.documentId}`, adminCookie);
    expect(doc2After.status).toBe(200);
    expect(doc2After.json.statement_counts).toEqual({ real: 1, fictional: 0, unjudged: 0 });
  });

  test('Phase 4: fictional KB opens with auto-2.5D ON from public real KB and supports inline opt-out', async ({ browser, request }) => {
    test.setTimeout(90_000);
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const adminWrite = srv.manifest.accounts.admin.oauth_write;

    // Create a fresh fictional KB with ZERO subscriptions and ZERO stored bridges.
    const loreKb = await srv.cookieRequest('POST', '/api/v1/kbs', adminCookie, { label: 'Phase4 Zero-Setup Fictional', knowledge_type: 'fictional', is_public: true });
    expect(loreKb.status).toBe(201);
    const loreNum = loreKb.json.knowledge_base.number;

    // The auto-reference to a public real KB starts only from a fictional entity. In this story the Sachertorte is a fictional version of the real cake (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md rule U3).
    const loreSeed = await srv.stageAndSubmit(request, adminWrite, {
      title: 'Zero Setup Sachertorte Clues',
      text: 'A detective spots a talking Sachertorte at a Vienna patisserie.',
      payload: buildValidPayload('Zero Setup Sachertorte Clues', 'A detective spots a talking Sachertorte at a Vienna patisserie.', [
        { name: 'Sachertorte', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Fictional bakery mystery clue.'] },
        { name: 'Detective', type: 'Person', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Lead investigator in Vienna.'] },
      ]),
    });
    expect(loreSeed.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${loreNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' }, data: { document_id: loreSeed.documentId } })).status()).toBe(201);

    const ctx = await browser.newContext({ baseURL: srv.baseUrl, serviceWorkers: 'block', locale: 'ko-KR', viewport: { width: 1360, height: 860 } });
    const page = await ctx.newPage();
    const pageErrors = [];
    page.on('pageerror', (err) => {
      if (!err.message.includes('Service worker is disabled because the context is sandboxed')) pageErrors.push(err.message);
    });

    try {
      // Open /kb/{loreNum}/entities WITHOUT ?layers=1: auto-2.5D turns ON automatically.
      await authenticateWithCookie(page, adminCookie, `/kb/${loreNum}/entities`, { origin: srv.origin });
      await expect(page.locator('#netwrap')).toBeVisible();
      await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);
      await expect(page.locator('#layer25d-btn')).toHaveAttribute('aria-pressed', 'true');
      await expect(page.locator('#layerstack')).toBeVisible();
      await expect.poll(() => page.evaluate(() => window.claireDebug?.elevationMode)).toBe(true);
      await expect.poll(() => page.evaluate(() => (window.claireDebug?.bridges || []).some((b) => b.origin === 'global_real_auto'))).toBe(true);

      await page.screenshot({ path: path.join('test-results', 'phase4-bridges', 'auto_25d_light.png'), fullPage: false });
      await page.evaluate(() => {
        if (typeof window.toggleClaireColorScheme === 'function') window.toggleClaireColorScheme();
      });
      await expect(page.locator('html')).toHaveAttribute('data-color-scheme', 'dark');
      await expect.poll(() => page.evaluate(() => Boolean(window.claireDebug?.graphRenderer?.nodes))).toBe(true);
      await page.screenshot({ path: path.join('test-results', 'phase4-bridges', 'auto_25d_dark.png'), fullPage: false });
      await page.evaluate(() => {
        if (typeof window.toggleClaireColorScheme === 'function') window.toggleClaireColorScheme();
      });

      // Click the remote Sachertorte node and trigger inline opt-out ("이 자동 참조 숨기기").
      await expect.poll(() => page.evaluate(() => window.claireDebug.visibleNodePoints().some((p) => p.isRemote))).toBe(true);
      const remotePoint = await page.evaluate(() => {
        const pts = window.claireDebug.visibleNodePoints();
        const rem = pts.find((p) => p.isRemote && p.x > 20 && p.y > 20) || pts.find((p) => p.isRemote);
        const rect = document.getElementById('net').getBoundingClientRect();
        return rem ? { x: rect.left + rem.x, y: rect.top + rem.y } : null;
      });
      expect(remotePoint).not.toBeNull();
      await page.mouse.click(remotePoint.x, remotePoint.y);

      const crossCard = page.locator('#dock-card-slot .cross-layer-card');
      await expect(crossCard).toBeVisible();
      const hideBtn = crossCard.locator('button[onclick*="rejectCrossLayerBridge"]');
      await expect(hideBtn).toBeVisible();
      const hidePromise = page.waitForResponse((res) => res.url().includes(`/api/v1/kbs/${loreNum}/bridges/`) && res.url().includes('reject=true') && res.request().method() === 'DELETE');
      await hideBtn.click();
      expect((await hidePromise).status()).toBe(200);
      await expect.poll(() => page.evaluate(() => (window.claireDebug?.bridges || []).some((b) => b.origin === 'global_real_auto'))).toBe(false);
      await expectNoRawKeys(page);
      expect(pageErrors).toEqual([]);
    } finally {
      await ctx.close();
    }
  });
});

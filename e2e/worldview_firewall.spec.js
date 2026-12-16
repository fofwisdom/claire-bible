// Phase 1 opaque-box E2E test suite: Worldview Isolation, Unidirectional Firewall, same_as vs based_on, and Contamination Controls (F2-F5, Tiers 1, 2, and 4).
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');
const { buildAdocDetail, assertExtraction422, startIsolatedServer } = require('./support/isolated_harness');

test.use({ serviceWorkers: 'block' });

let srv = null;

async function createSharedKb(_request, cookieToken, label, knowledgeType, extra = {}) {
  return srv.cookieRequest('POST', '/api/v1/kbs', cookieToken, { label, knowledge_type: knowledgeType, is_public: true, ...extra });
}

async function openAndJoinKb(_request, ownerCookie, memberCookie, kbNum) {
  const openRes = await srv.cookieRequest('PATCH', `/api/v1/kbs/${kbNum}`, ownerCookie, { join_policy: 'open' });
  expect(openRes.status).toBe(200);
  const joinRes = await srv.cookieRequest('POST', `/api/v1/kbs/${kbNum}/members`, memberCookie);
  expect(joinRes.status).toBe(201);
}

function buildValidPayload(title, bodyText, entities = [], relations = [], extra = {}) {
  return {
    schema_version: 'agent-extract-v4',
    summary: `${title} summary describing synthetic test subjects.`,
    detail: buildAdocDetail(title, bodyText),
    key_claims: [`${title} contains verifiable synthetic test claims.`],
    entities,
    relations,
    model: 'gemini-3.8-flash',
    ...extra,
  };
}

// PO1 (a) (EXTRACTION_PATH_PARITY_DESIGN.md Section 11.1): the agent payload has no based_on and no other agent-only content field. Send the payload as a dry run and as a commit. Each response must be HTTP 422 with schema_validation_error at exactly the given field locations, and must not commit.
async function expectRemovedFieldsRefused(request, token, staged, payload, fields) {
  expect(staged.claimStatus).toBe(200);
  for (const dryRun of [true, false]) {
    const res = await srv.submitExtraction(request, token, { documentId: staged.documentId, claimToken: staged.claimJson.claim_token, expectedContentHash: staged.claimJson.expected_content_hash, payload, dryRun });
    assertExtraction422(res, ['schema_validation_error']);
    expect(res.json.dry_run).toBe(dryRun);
    expect(res.json.committed).toBe(false);
    expect(res.json.errors.filter((e) => e.code === 'schema_validation_error').map((e) => e.field).sort()).toEqual([...fields].sort());
  }
}

function buildRemoteOffer({ activityId, actor, targetKbIri, docIri, title, entities, relations = [], knowledgeType = 'fictional', contextUrls = null, docPublished = '2026-12-01T10:00:00Z', capability = null }) {
  const ctx = contextUrls || ['https://www.w3.org/ns/activitystreams', 'https://w3id.org/claire-bible/ns/v1'];
  const docObj = {
    id: docIri,
    type: 'Article',
    name: title,
    content: `<p>${title} synthetic content.</p>`,
    attributedTo: actor,
    'claire:root': docIri,
    'claire:contentHash': 'a'.repeat(64),
    published: docPublished,
    'claire:extraction': {
      type: ['Object', 'claire:Extraction'],
      summary: `${title} extraction summary.`,
      'claire:keyClaims': [`${title} claim.`],
      'claire:entities': entities,
      'claire:relations': relations,
    },
  };
  const contribObj = { type: ['Object', 'claire:Contribution'], attributedTo: actor, context: targetKbIri, 'claire:document': docObj };
  if (knowledgeType !== null) contribObj['claire:knowledgeType'] = knowledgeType;
  const activity = { '@context': ctx, id: activityId, type: 'Offer', actor, object: contribObj, target: targetKbIri, to: [targetKbIri] };
  if (capability) activity.capability = capability;
  return activity;
}

test.describe.serial('Phase 1: Worldview Isolation, Firewall, same_as vs based_on, and Contamination Controls', () => {
  test.beforeAll(async () => {
    test.setTimeout(90_000);
    srv = await startIsolatedServer();
  });

  test.afterAll(async () => {
    if (srv) await srv.stop();
  });

  // ── Tier 1: Feature Coverage (F2-F5) ──────────────────────────────────────

  test('T1-F2-01: create fictional shared KB via POST /api/v1/kbs and verify effective_knowledge_type', async ({ request }) => {
    const created = await createSharedKb(request, srv.manifest.accounts.mod.cookie_token, 'Chronicles', 'fictional');
    expect(created.status).toBe(201);
    expect(created.json.knowledge_base.knowledge_type).toBe('fictional');
    expect(created.json.knowledge_base.effective_knowledge_type).toBe('fictional');

    const kbNum = created.json.knowledge_base.number;
    const fetched = await request.get(`${srv.origin}/api/v1/kbs/${kbNum}`, { headers: { Authorization: `Bearer ${srv.manifest.accounts.mod.oauth_readonly}` } });
    expect(fetched.status()).toBe(200);
    const fetchedJson = await fetched.json();
    expect(fetchedJson.knowledge_base.knowledge_type).toBe('fictional');
    expect(fetchedJson.knowledge_base.effective_knowledge_type).toBe('fictional');
  });

  test('T1-F2-02: fresh personal KB has knowledge_type=null and effective_knowledge_type=null across v1 and MCP kb_list', async ({ request }) => {
    const v1Res = await request.get(`${srv.origin}/api/v1/kbs/personal`, { headers: { Authorization: `Bearer ${srv.manifest.accounts.member.oauth_readonly}` } });
    expect(v1Res.status()).toBe(200);
    const v1Json = await v1Res.json();
    expect(v1Json.knowledge_base.is_personal).toBe(true);
    expect(v1Json.knowledge_base.knowledge_type ?? null).toBeNull();
    expect(v1Json.knowledge_base.effective_knowledge_type ?? null).toBeNull();

    const mcpRes = await srv.mcpToolCall(srv.manifest.accounts.member.oauth_readonly, 'kb_list', {});
    expect(mcpRes.status).toBe(200);
    const personalEntry = (mcpRes.parsed.knowledge_bases || []).find((k) => k.is_personal);
    expect(personalEntry).toBeTruthy();
    expect(personalEntry.knowledge_type ?? null).toBeNull();
    expect(personalEntry.effective_knowledge_type ?? null).toBeNull();
  });

  test('T1-F2-03: a personal document with real and fictional units gives statement counts and leaves the personal KB without a knowledge type', async ({ request }) => {
    const modWrite = srv.manifest.accounts.mod.oauth_write;
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const memberCookie = srv.manifest.accounts.member.cookie_token;

    // Seed active fictional and real themes (MIN_SIGNATURE_DOCUMENTS = 5) through the public APIs. T1-F2-04 uses these themes.
    const ficShared = await createSharedKb(request, modCookie, 'Eastern Fantasy Lore KB', 'fictional');
    expect(ficShared.status).toBe(201);
    const ficSharedNum = ficShared.json.knowledge_base.number;
    for (let i = 1; i <= 5; i += 1) {
      const sDoc = await srv.stageAndSubmit(request, modWrite, {
        title: `Eastern Fantasy Seed ${i}`,
        text: `Fictional chapter ${i} featuring 갑 at the Crystal Tower in Eastern Fantasy.`,
        payload: buildValidPayload(`Eastern Fantasy Seed ${i}`, `Fictional chapter ${i} featuring 갑 at the Crystal Tower in Eastern Fantasy.`, [
          { name: '갑', type: 'Person', worldview: 'fictional', aliases: [], observations: [], fictional_observations: [`Fictional hero chapter ${i}.`] },
          { name: 'Crystal Tower', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: [`Fictional tower chapter ${i}.`] },
          { name: 'Eastern Fantasy', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: [`Fictional realm chapter ${i}.`] },
        ]),
      });
      expect(sDoc.submitStatus).toBe(200);
      expect((await request.post(`${srv.origin}/api/v1/kbs/${ficSharedNum}/contributions`, { headers: { Authorization: `Bearer ${modWrite}`, 'Content-Type': 'application/json' }, data: { document_id: sDoc.documentId } })).status()).toBe(201);
    }

    const realShared = await createSharedKb(request, adminCookie, 'Real Optics Science KB', 'real');
    expect(realShared.status).toBe(201);
    const realSharedNum = realShared.json.knowledge_base.number;
    for (let i = 1; i <= 5; i += 1) {
      const rDoc = await srv.stageAndSubmit(request, adminWrite, {
        title: `Quantum Lattice Seed ${i}`,
        text: `Optics experiment ${i} measuring Quantum Lattice inside Optical Cavity using Photon Clock.`,
        payload: buildValidPayload(`Quantum Lattice Seed ${i}`, `Optics experiment ${i} measuring Quantum Lattice inside Optical Cavity using Photon Clock.`, [
          { name: 'Quantum Lattice', type: 'Concept', worldview: 'real', aliases: [], observations: [`Real physics experiment ${i}.`] },
          { name: 'Photon Clock', type: 'Tool', worldview: 'real', aliases: [], observations: [`Precision instrument ${i}.`] },
          { name: 'Optical Cavity', type: 'Concept', worldview: 'real', aliases: [], observations: [`Optical apparatus ${i}.`] },
        ]),
      });
      expect(rDoc.submitStatus).toBe(200);
      expect((await request.post(`${srv.origin}/api/v1/kbs/${realSharedNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' }, data: { document_id: rDoc.documentId } })).status()).toBe(201);
    }

    const judgeRes = await srv.cookieRequest('POST', '/api/admin/themes/judge', adminCookie, {});
    expect(judgeRes.status).toBe(200);

    // One real statement (about the novel) and three fictional statements (in the story).
    const token = srv.manifest.accounts.member.oauth_write;
    const bodyText = 'The novel Chronicle Gap tells how the hero 갑 guards the Crystal Tower across the Eastern Fantasy realm.';
    const res = await srv.stageAndSubmit(request, token, {
      title: 'Chronicle Gap Fictional Doc',
      text: `Source: https://example.com/novel/gap\n\n${bodyText}`,
      payload: buildValidPayload('Chronicle Gap Fictional Doc', bodyText, [
        { name: 'Chronicle Gap', type: 'CreativeWork', worldview: 'real', aliases: [], observations: ['Chronicle Gap is a novel that was published in 1990.'] },
        { name: '갑', type: 'Person', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Fictional warrior in Eastern Fantasy.'] },
        { name: 'Crystal Tower', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Fictional spire in Eastern Fantasy.'] },
        { name: 'Eastern Fantasy', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Fictional world setting.'] },
      ]),
    });
    expect(res.submitStatus).toBe(200);

    const pkbRes = await request.get(`${srv.origin}/api/v1/kbs/personal`, { headers: { Authorization: `Bearer ${token}` } });
    expect(pkbRes.status()).toBe(200);
    const pkbJson = await pkbRes.json();
    expect(pkbJson.knowledge_base.knowledge_type ?? null).toBeNull();
    expect(pkbJson.knowledge_base.effective_knowledge_type ?? null).toBeNull();

    // GET /documents gives the statement counts of the document by worldview.
    const docsRes = await srv.cookieRequest('GET', '/documents', memberCookie);
    expect(docsRes.status).toBe(200);
    const entry = (docsRes.json.documents || []).find((d) => d.id === res.documentId);
    expect(entry).toBeTruthy();
    expect(entry.statement_counts).toEqual({ real: 1, fictional: 3, unjudged: 0 });
  });

  test('T1-F2-04: a personal KB with real and fictional documents attaches to a real theme and to a fictional theme after theme judgement', async ({ request }) => {
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const memberWrite = srv.manifest.accounts.member.oauth_write;
    const themeHeaders = { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' };

    // Add 4 more fictional documents to the personal KB of the member (with the document of T1-F2-03: 5 = MIN_SIGNATURE_DOCUMENTS) for its fictional signature.
    for (let i = 2; i <= 5; i += 1) {
      const mDoc = await srv.stageAndSubmit(request, memberWrite, {
        title: `Member Fictional Lore ${i}`,
        text: `Personal chronicle ${i} of 갑 near Crystal Tower in Eastern Fantasy.`,
        payload: buildValidPayload(`Member Fictional Lore ${i}`, `Personal chronicle ${i} of 갑 near Crystal Tower in Eastern Fantasy.`, [
          { name: '갑', type: 'Person', worldview: 'fictional', aliases: [], observations: [], fictional_observations: [`Personal lore ${i}.`] },
          { name: 'Crystal Tower', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: [`Personal spire ${i}.`] },
          { name: 'Eastern Fantasy', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: [`Personal realm ${i}.`] },
        ]),
      });
      expect(mDoc.submitStatus).toBe(200);
    }

    // Add 5 real documents with the entities of the real shared KB of T1-F2-03 for the real signature of the same personal KB.
    for (let i = 1; i <= 5; i += 1) {
      const realNote = await srv.stageAndSubmit(request, memberWrite, {
        title: `Member Optics Note ${i}`,
        text: `Personal optics note ${i} about Quantum Lattice inside Optical Cavity with Photon Clock.`,
        payload: buildValidPayload(`Member Optics Note ${i}`, `Personal optics note ${i} about Quantum Lattice inside Optical Cavity with Photon Clock.`, [
          { name: 'Quantum Lattice', type: 'Concept', worldview: 'real', aliases: [], observations: [`Personal physics note ${i}.`] },
          { name: 'Photon Clock', type: 'Tool', worldview: 'real', aliases: [], observations: [`Personal instrument note ${i}.`] },
          { name: 'Optical Cavity', type: 'Concept', worldview: 'real', aliases: [], observations: [`Personal apparatus note ${i}.`] },
        ]),
      });
      expect(realNote.submitStatus).toBe(200);
    }

    const judgeRes = await request.post(`${srv.origin}/api/admin/themes/judge`, { headers: themeHeaders, data: {} });
    expect(judgeRes.status()).toBe(200);

    // A personal KB has no knowledge type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10): it can be a member of themes of the two types.
    const adminThemesRes = await request.get(`${srv.origin}/api/admin/themes`, { headers: { Cookie: `claire_session=${adminCookie}` } });
    expect(adminThemesRes.status()).toBe(200);
    const adminThemes = (await adminThemesRes.json()).themes || [];
    const memberPkbNum = srv.manifest.accounts.member.personal_kb_number;
    const attachedReal = adminThemes.filter((t) => t.knowledge_type === 'real' && (t.knowledge_bases || []).some((kb) => kb.number === memberPkbNum && !kb.excluded));
    const attachedFic = adminThemes.filter((t) => t.knowledge_type === 'fictional' && (t.knowledge_bases || []).some((kb) => kb.number === memberPkbNum && !kb.excluded));
    expect(attachedReal.length).toBeGreaterThanOrEqual(1);
    expect(attachedFic.length).toBeGreaterThanOrEqual(1);
  });

  test('T1-F2-05: a contribution of a personal document to a real shared KB copies the real statements and drops the fictional statements', async ({ request }) => {
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const memberCookie = srv.manifest.accounts.member.cookie_token;
    const realKb = await createSharedKb(request, modCookie, 'Verified History Archive', 'real');
    expect(realKb.status).toBe(201);
    const realKbNum = realKb.json.knowledge_base.number;
    await openAndJoinKb(request, modCookie, memberCookie, realKbNum);

    // Real statements: 1 observation of Archive Alpha and the relation appears_in (2). Fictional statements: 3 fictional observations and the relation uses (4).
    // Archive Keeper is fictional and stays because the real relation names it. Archive Dragon is fictional and has no real statement: it stays out.
    const memberWrite = srv.manifest.accounts.member.oauth_write;
    const fictionalAlpha = 'In the story, Archive Alpha is a library that never closes.';
    const doc = await srv.stageAndSubmit(request, memberWrite, {
      title: 'Archive Alpha Novel Record',
      text: 'Archive Alpha is a novel from 1998. In the story, the Archive Keeper guards the Archive Dragon under a library that never closes.',
      payload: buildValidPayload(
        'Archive Alpha Novel Record',
        'Archive Alpha is a novel from 1998. In the story, the Archive Keeper guards the Archive Dragon under a library that never closes.',
        [
          { name: 'Archive Alpha', type: 'CreativeWork', worldview: 'real', aliases: [], observations: ['Archive Alpha is a novel that was published in 1998.'], fictional_observations: [fictionalAlpha] },
          { name: 'Archive Keeper', type: 'Person', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['The Archive Keeper guards a dragon egg.'] },
          { name: 'Archive Dragon', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['The Archive Dragon sleeps under the library.'] },
        ],
        [
          { source: 'Archive Keeper', target: 'Archive Alpha', type: 'appears_in', worldview: 'real' },
          { source: 'Archive Keeper', target: 'Archive Dragon', type: 'uses', worldview: 'fictional' },
        ],
      ),
    });
    expect(doc.submitStatus).toBe(200);

    const contribRes = await request.post(`${srv.origin}/api/v1/kbs/${realKbNum}/contributions`, {
      headers: { Authorization: `Bearer ${memberWrite}`, 'Content-Type': 'application/json' },
      data: { document_id: doc.documentId },
    });
    expect(contribRes.status()).toBe(201);
    const contribJson = await contribRes.json();
    expect(contribJson.kept_statements).toBe(2);
    expect(contribJson.dropped_statements).toBe(4);
    if (contribJson.contribution && contribJson.contribution.state === 'pending') {
      const approveRes = await srv.cookieRequest('PATCH', `/api/v1/kbs/${realKbNum}/contributions/${contribJson.contribution.number}`, modCookie, { action: 'approve' });
      expect(approveRes.status).toBe(200);
    }

    const audit = srv.runSeeder(['inspect-audit', realKbNum]);
    const names = audit.entities.map((e) => e.name);
    expect(names).toEqual(expect.arrayContaining(['Archive Alpha', 'Archive Keeper']));
    expect(names).not.toContain('Archive Dragon');
    const alphaRow = audit.entities.find((e) => e.name === 'Archive Alpha');
    expect(alphaRow.worldview).toBe('real');
    expect(alphaRow.observations).not.toContain(fictionalAlpha);
    expect(audit.entities.find((e) => e.name === 'Archive Keeper').worldview).toBe('fictional');
  });

  test('T1-F3-01: moderator updates real shared KB to fictional via PATCH /api/v1/kbs/{kb}', async ({ request }) => {
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const adminHeaders = { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' };
    const created = await createSharedKb(request, modCookie, 'Transitionable KB', 'real');
    expect(created.status).toBe(201);
    const kbNum = created.json.knowledge_base.number;

    const themeRes = await request.post(`${srv.origin}/api/admin/themes`, { headers: adminHeaders, data: { label: 'T1-F3-01 Real Theme', knowledge_type: 'real' } });
    expect(themeRes.status()).toBe(201);
    const realThemeNum = (await themeRes.json()).theme.number;
    const pinRes = await request.put(`${srv.origin}/api/admin/themes/${realThemeNum}/knowledge-bases/${kbNum}`, { headers: adminHeaders, data: { membership: 'pinned' } });
    expect(pinRes.status()).toBe(200);
    const beforeAudit = srv.runSeeder(['inspect-audit', kbNum]);
    expect(beforeAudit.theme_links.filter((link) => link.kb_id === beforeAudit.kb_id).length).toBeGreaterThanOrEqual(1);

    const patchRes = await request.patch(`${srv.origin}/api/v1/kbs/${kbNum}`, {
      headers: { Cookie: `claire_session=${modCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { knowledge_type: 'fictional' },
    });
    expect(patchRes.status()).toBe(200);
    const patchJson = await patchRes.json();
    expect(patchJson.knowledge_base.knowledge_type).toBe('fictional');
    expect(patchJson.knowledge_base.effective_knowledge_type).toBe('fictional');

    const audit = srv.runSeeder(['inspect-audit', kbNum]);
    expect(audit.theme_links.filter((link) => link.kb_id === audit.kb_id)).toEqual([]);
  });

  test('T1-F3-02: real -> fictional direct contribution succeeds with 201 Created', async ({ request }) => {
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const ficKb = await createSharedKb(request, modCookie, 'Fictional Target KB', 'fictional');
    expect(ficKb.status).toBe(201);
    const ficKbNum = ficKb.json.knowledge_base.number;

    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const realDoc = await srv.stageAndSubmit(request, adminWrite, {
      title: 'Real Geography Fact',
      text: 'Mount Hallasan is located on Jeju Island in real geography.',
      payload: buildValidPayload('Real Geography Fact', 'Mount Hallasan is located on Jeju Island in real geography.', [{ name: 'Hallasan', type: 'Concept', worldview: 'real', aliases: [], observations: ['Real mountain on Jeju Island.'] }]),
    });
    expect(realDoc.submitStatus).toBe(200);

    const contribRes = await request.post(`${srv.origin}/api/v1/kbs/${ficKbNum}/contributions`, {
      headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' },
      data: { document_id: realDoc.documentId },
    });
    expect(contribRes.status()).toBe(201);
  });

  test('T1-F3-03: moderator of fictional KB curates document within shared fictional theme while unshared real -> fictional gets 409 and fictional -> real gets 403', async ({ request }) => {
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const adminHeaders = { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' };
    const memberWrite = srv.manifest.accounts.member.oauth_write;
    const memberPkbNum = srv.manifest.accounts.member.personal_kb_number;

    const realKb = await createSharedKb(request, adminCookie, 'Curation Source Real KB', 'real');
    const ficKb = await createSharedKb(request, adminCookie, 'Curation Target Fictional KB', 'fictional');
    expect(realKb.status).toBe(201);
    expect(ficKb.status).toBe(201);
    const realNum = realKb.json.knowledge_base.number;
    const ficNum = ficKb.json.knowledge_base.number;

    const ficThemeRes = await srv.cookieRequest('POST', '/api/admin/themes', adminCookie, { label: 'T1-F3-03 Fictional Theme', knowledge_type: 'fictional' });
    expect(ficThemeRes.status).toBe(201);
    const ficThemeNum = ficThemeRes.json.theme.number;
    expect((await srv.cookieRequest('PUT', `/api/admin/themes/${ficThemeNum}/knowledge-bases/${memberPkbNum}`, adminCookie, { membership: 'pinned' })).status).toBe(200);
    expect((await srv.cookieRequest('PUT', `/api/admin/themes/${ficThemeNum}/knowledge-bases/${ficNum}`, adminCookie, { membership: 'pinned' })).status).toBe(200);

    const memberRealDoc = await srv.stageAndSubmit(request, memberWrite, {
      title: 'Personal Real Curation Source Doc',
      text: 'Verified historical maritime signal code reference from 1988.',
      payload: buildValidPayload('Personal Real Curation Source Doc', 'Verified historical maritime signal code reference from 1988.', [{ name: 'Signal Code 1988', type: 'Concept', worldview: 'real', aliases: [], observations: ['Real maritime signaling.'] }]),
    });
    expect(memberRealDoc.submitStatus).toBe(200);

    const curateRes = await srv.cookieRequest('POST', `/kb/${ficNum}/curations`, adminCookie, { source: memberPkbNum, documents: [memberRealDoc.documentId] });
    expect(curateRes.status).toBe(201);
    const curateJson = curateRes.json;
    expect(curateJson.curations[0].contribution.origin).toBe('curation');
    const curatedDocId = curateJson.curations[0].contribution.document;
    expect(curatedDocId).toBeTruthy();

    const adminSrcDoc = await srv.stageAndSubmit(request, adminWrite, {
      title: 'Admin Real Source Doc',
      text: 'Historical maritime signal code reference.',
      payload: buildValidPayload('Admin Real Source Doc', 'Historical maritime signal code reference.', [{ name: 'Signal Code', type: 'Concept', worldview: 'real', aliases: [], observations: ['Real maritime signaling.'] }]),
    });
    expect(adminSrcDoc.submitStatus).toBe(200);
    const cRes = await request.post(`${srv.origin}/api/v1/kbs/${realNum}/contributions`, {
      headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' },
      data: { document_id: adminSrcDoc.documentId },
    });
    expect(cRes.status()).toBe(201);
    const cJson = await cRes.json();

    const unsharedRes = await srv.cookieRequest('POST', `/kb/${ficNum}/curations`, adminCookie, { source: realNum, documents: [cJson.contribution.document_id] });
    expect(unsharedRes.status).toBe(409);
    expect(unsharedRes.json.error).toBe('source_not_in_theme');

    const blockedRes = await srv.cookieRequest('POST', `/kb/${realNum}/curations`, adminCookie, { source: ficNum, documents: [curatedDocId] });
    expect(blockedRes.status).toBe(403);
    expect(blockedRes.json.error).toBe('worldview_firewall_blocked');
  });

  test('T1-F3-04: retired fork route returns 404/405 for real shared KB', async ({ request }) => {
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const realKb = await createSharedKb(request, modCookie, 'Fork Retired Real KB', 'real');
    expect(realKb.status).toBe(201);
    const realNum = realKb.json.knowledge_base.number;

    const forkRes = await request.post(`${srv.origin}/kb/${realNum}/forks`, {
      headers: { Cookie: `claire_session=${modCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { knowledge_type: 'fictional' },
    });
    expect([404, 405]).toContain(forkRes.status());
  });

  test('T1-F3-05: admin fresh-cookie step-up worldview-override transitions fictional -> real and writes dual audit', async ({ request }) => {
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const ficKb = await createSharedKb(request, modCookie, 'Misclassified Archive', 'fictional');
    expect(ficKb.status).toBe(201);
    const ficNum = ficKb.json.knowledge_base.number;

    const overrideRes = await request.post(`${srv.origin}/api/admin/kb/${ficNum}/worldview-override`, {
      headers: { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { target_worldview: 'real', reason: 'Misclassified historical archive' },
    });
    expect(overrideRes.status()).toBe(200);
    const overrideJson = await overrideRes.json();
    expect(overrideJson.knowledge_base.knowledge_type).toBe('real');
    expect(overrideJson.knowledge_base.effective_knowledge_type).toBe('real');

    const audit = srv.runSeeder(['inspect-audit', ficNum]);
    expect(audit.kb_worldview_overrides.length).toBeGreaterThanOrEqual(1);
    expect(audit.kb_worldview_overrides[0].from_worldview).toBe('fictional');
    expect(audit.kb_worldview_overrides[0].to_worldview).toBe('real');
    expect(audit.kb_worldview_overrides[0].reason).toBe('Misclassified historical archive');
    expect(audit.kb_moderation_log.some((row) => row.action === 'worldview_override')).toBe(true);
    const adminAuditRows = audit.admin_audit.filter((row) => row.action === 'kb_worldview_override');
    expect(adminAuditRows.length).toBeGreaterThanOrEqual(1);
    expect(adminAuditRows[0].detail).not.toHaveProperty('username');
  });

  test('T1-F4-01: real KB merges entities sharing same_as authority ID wd:Q999999', async ({ request }) => {
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const realKb = await createSharedKb(request, adminCookie, 'Authority Real Merge KB', 'real');
    expect(realKb.status).toBe(201);
    const realNum = realKb.json.knowledge_base.number;
    const remoteActor = 'https://peer.example/ap/actors/authority-real';
    const peerSeed = srv.runSeeder(['seed-remote-peer', 'peer.example', 'https://peer.example/ap/kb/9401', 'real', remoteActor, realNum]);
    expect(peerSeed.grant_iri).toBeTruthy();

    const offer1 = buildRemoteOffer({
      activityId: 'https://peer.example/ap/offers/t1-f4-01-a',
      actor: remoteActor,
      targetKbIri: `${srv.origin}/ap/kb/${realNum}`,
      docIri: 'https://peer.example/ap/docs/t1-f4-01-a',
      title: 'Real Figure Doc 1',
      knowledgeType: 'real',
      capability: peerSeed.grant_iri,
      entities: [{ name: 'Figure Alpha', type: 'Person', norm_name: 'figure alpha', aliases: ['Expedition Alpha'], observations: ['Led expedition one.'], sameAs: ['wd:Q999999'] }],
    });
    const offer2 = buildRemoteOffer({
      activityId: 'https://peer.example/ap/offers/t1-f4-01-b',
      actor: remoteActor,
      targetKbIri: `${srv.origin}/ap/kb/${realNum}`,
      docIri: 'https://peer.example/ap/docs/t1-f4-01-b',
      title: 'Real Figure Doc 2',
      knowledgeType: 'real',
      capability: peerSeed.grant_iri,
      entities: [{ name: 'Commander Alpha', type: 'Person', norm_name: 'commander alpha', aliases: ['Expedition Alpha'], observations: ['Published expedition logs.'], sameAs: ['wd:Q999999'] }],
    });
    const r1 = await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', { activity: offer1, signer: remoteActor, verified_by: 'http-signature', recipient: `${srv.origin}/ap/kb/${realNum}` });
    const r2 = await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', { activity: offer2, signer: remoteActor, verified_by: 'http-signature', recipient: `${srv.origin}/ap/kb/${realNum}` });
    expect(r1.status).toBe(200);
    expect(r1.json.decision).toBe('processed');
    expect(r2.status).toBe(200);
    expect(r2.json.decision).toBe('processed');

    await expect.poll(async () => {
      const cRes = await request.get(`${srv.origin}/api/v1/kbs/${realNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}` } });
      if (cRes.status() !== 200) return false;
      const items = (await cRes.json()).items || [];
      return items.length >= 2 && items.every((c) => c.state === 'visible');
    }, { timeout: 15_000 }).toBe(true);

    const graphRes = await request.get(`${srv.origin}/api/v1/kbs/${realNum}/graph`, { headers: { Authorization: `Bearer ${adminWrite}` } });
    expect(graphRes.status()).toBe(200);
    const graphJson = await graphRes.json();
    expect(graphJson.entities.length).toBe(1);
    const detailRes = await request.get(`${srv.origin}/api/v1/kbs/${realNum}/entities/${graphJson.entities[0].id}`, { headers: { Authorization: `Bearer ${adminWrite}` } });
    expect(detailRes.status()).toBe(200);
    const mergedEnt = await detailRes.json();
    expect(mergedEnt.aliases).toContain('Commander Alpha');
    expect(mergedEnt.observations).toContain('Led expedition one.');
    expect(mergedEnt.observations).toContain('Published expedition logs.');

    const audit = srv.runSeeder(['inspect-audit', realNum]);
    expect(audit.entities.length).toBe(1);
    expect(audit.entities[0].props.same_as).toEqual(['wd:Q999999']);
    expect(audit.entities[0].props.based_on).toBeUndefined();
  });

  test('T1-F4-02: extract_submit refuses based_on=[wd:Q999999] on 갑 with 422 schema_validation_error (PO1 (a)), and the personal KB keeps no same_as key', async ({ request }) => {
    const memberWrite = srv.manifest.accounts.member.oauth_write;
    const staged = await srv.stageClaimRead(request, memberWrite, { title: 'Chronicle Gap BasedOn', text: 'Source: https://example.com/fiction/gap — 갑 was modeled on historical strategist.' });
    await expectRemovedFieldsRefused(request, memberWrite, staged, buildValidPayload('Chronicle Gap BasedOn', '갑 was modeled on historical strategist.', [{ name: '갑', type: 'Person', worldview: 'fictional', aliases: [], observations: ['Fictional hero modeled on a historical figure.'], based_on: ['wd:Q999999'] }]), ['entities.0.based_on']);
    const audit = srv.runSeeder(['inspect-audit', srv.manifest.accounts.member.personal_kb_number]);
    expect(audit.entities.some((e) => e.observations.includes('Fictional hero modeled on a historical figure.'))).toBe(false);
    expect(audit.entities.filter((e) => e.props.same_as !== undefined)).toEqual([]);
  });

  test('T1-F4-03: real -> fictional contribution keeps 갑 and Historical Figure distinct without same_as merge', async ({ request }) => {
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const modWrite = srv.manifest.accounts.mod.oauth_write;
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const ficKb = await createSharedKb(request, modCookie, 'Fictional Separation KB', 'fictional');
    expect(ficKb.status).toBe(201);
    const ficNum = ficKb.json.knowledge_base.number;

    const ficDoc = await srv.stageAndSubmit(request, modWrite, {
      title: 'Fictional Gap Story',
      text: 'Source: https://example.com/fiction/gap-story — 갑 leads the phantom vanguard.',
      payload: buildValidPayload('Fictional Gap Story', '갑 leads the phantom vanguard.', [{ name: '갑', type: 'Person', worldview: 'fictional', aliases: [], observations: ['Fictional vanguard leader.'] }]),
    });
    expect(ficDoc.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${ficNum}/contributions`, { headers: { Authorization: `Bearer ${modWrite}`, 'Content-Type': 'application/json' }, data: { document_id: ficDoc.documentId } })).status()).toBe(201);

    const realDoc = await srv.stageAndSubmit(request, adminWrite, {
      title: 'Real Historical Figure Bio',
      text: 'Source: https://example.com/history/figure-bio — Historical Figure served in 1592.',
      payload: buildValidPayload('Real Historical Figure Bio', 'Historical Figure served in 1592.', [{ name: 'Historical Figure', type: 'Person', worldview: 'real', aliases: [], observations: ['Real historical figure from 1592.'] }]),
    });
    expect(realDoc.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${ficNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' }, data: { document_id: realDoc.documentId } })).status()).toBe(201);

    const graphRes = await request.get(`${srv.origin}/api/v1/kbs/${ficNum}/graph`, { headers: { Authorization: `Bearer ${modWrite}` } });
    expect(graphRes.status()).toBe(200);
    const names = (await graphRes.json()).entities.map((e) => e.name);
    expect(names).toContain('갑');
    expect(names).toContain('Historical Figure');
    const gapEnt = (await graphRes.json()).entities.find((e) => e.name === '갑');
    const histEnt = (await graphRes.json()).entities.find((e) => e.name === 'Historical Figure');
    expect(gapEnt.id).not.toBe(histEnt.id);
    const ficAudit = srv.runSeeder(['inspect-audit', ficNum]);
    expect(ficAudit.entities.filter((e) => e.props.same_as !== undefined)).toEqual([]);
  });

  test('T1-F4-04: GET /ns/v3 defines claire:basedOn and federation inbox accepts WIRE_CONTEXT_V3 Offer with basedOn', async ({ request }) => {
    const nsRes = await request.get(`${srv.origin}/ns/v3`);
    expect(nsRes.status()).toBe(200);
    expect(nsRes.headers()['content-type']).toContain('application/ld+json');
    const nsJson = await nsRes.json();
    expect(JSON.stringify(nsJson)).toContain('basedOn');

    const ficKb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Fed V3 Fictional KB', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;
    const remoteActor = 'https://peer.example/ap/actors/alice';
    srv.runSeeder(['seed-remote-peer', 'peer.example', 'https://peer.example/ap/kb/900', 'fictional', remoteActor, ficNum]);

    const offer = buildRemoteOffer({
      activityId: 'https://peer.example/ap/offers/v3-01',
      actor: remoteActor,
      targetKbIri: `${srv.origin}/ap/kb/${ficNum}`,
      docIri: 'https://peer.example/ap/docs/v3-01',
      title: 'V3 Fictional Contribution',
      contextUrls: ['https://www.w3.org/ns/activitystreams', 'https://w3id.org/claire-bible/ns/v3'],
      knowledgeType: 'fictional',
      entities: [{ name: '갑', type: 'Person', norm_name: '갑', aliases: [], observations: ['Fictional figure.'], basedOn: ['wd:Q999999'] }],
    });
    const fedRes = await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', {
      activity: offer,
      signer: remoteActor,
      verified_by: 'http-signature',
      recipient: `${srv.origin}/ap/kb/${ficNum}`,
    });
    expect(fedRes.status).toBe(200);
    expect(fedRes.json.decision).toBe('processed');
  });

  test('T1-F4-05: GET /ns/v1 and /ns/v2 remain immutable and accept legacy v1 Offer without v3 fields', async ({ request }) => {
    const v1Ns = await request.get(`${srv.origin}/ns/v1`);
    const v2Ns = await request.get(`${srv.origin}/ns/v2`);
    expect(v1Ns.status()).toBe(200);
    expect(v2Ns.status()).toBe(200);
    const v1Text = await v1Ns.text();
    const v2Text = await v2Ns.text();
    expect(v1Text).not.toContain('basedOn');
    expect(v1Text).not.toContain('validFrom');
    expect(v2Text).not.toContain('basedOn');
    expect(v2Text).not.toContain('validFrom');

    const realKb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Fed V1 Real KB', 'real');
    const realNum = realKb.json.knowledge_base.number;
    const remoteActor = 'https://peer.example/ap/actors/bob';
    srv.runSeeder(['seed-remote-peer', 'peer.example', 'https://peer.example/ap/kb/901', 'real', remoteActor, realNum]);

    const v1Offer = buildRemoteOffer({
      activityId: 'https://peer.example/ap/offers/v1-01',
      actor: remoteActor,
      targetKbIri: `${srv.origin}/ap/kb/${realNum}`,
      docIri: 'https://peer.example/ap/docs/v1-01',
      title: 'Legacy V1 Contribution',
      knowledgeType: 'real',
      entities: [{ name: 'Legacy Node', type: 'Concept', norm_name: 'legacy node', aliases: [], observations: ['V1 observation.'] }],
    });
    const fedRes = await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', {
      activity: v1Offer,
      signer: remoteActor,
      verified_by: 'http-signature',
      recipient: `${srv.origin}/ap/kb/${realNum}`,
    });
    expect(fedRes.status).toBe(200);
    expect(fedRes.json.decision).toBe('processed');
  });

  test('T1-F5-01: HTTP extraction spec and MCP extract_spec give one specification (agent-extract-v4) that requires a worldview on each entity and relation', async ({ request }) => {
    const specRes = await request.get(`${srv.origin}/api/v1/extraction/spec`);
    expect(specRes.status()).toBe(200);
    const spec = await specRes.json();
    expect(spec.schema_version).toBe('agent-extract-v4');
    expect(spec.prompt_version).toMatch(/^extract-v\d+$/);
    // The knowledge base gives no worldview to the specification: the agent judges each unit (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5).
    expect(spec.ontology).not.toHaveProperty('worldview');
    const defs = spec.json_schema.$defs || {};
    expect(defs.ClientExtractedEntity.required).toContain('worldview');
    expect(defs.ClientExtractedEntity.properties).toHaveProperty('fictional_observations');
    expect(defs.ClientExtractedRelation.required).toContain('worldview');
    expect(JSON.stringify(spec.prompts)).toContain('fictional_observations');

    const mcpSpec = await srv.mcpToolCall(srv.manifest.accounts.mod.oauth_readonly, 'extract_spec', { kb: 'personal' });
    expect(mcpSpec.status).toBe(200);
    expect(mcpSpec.parsed.schema_version).toBe('agent-extract-v4');
    expect(mcpSpec.parsed.prompt_version).toBe(spec.prompt_version);
    expect(mcpSpec.parsed.ontology).not.toHaveProperty('worldview');
  });

  test('T1-F5-03: POST /research on fictional KB holds web grounding report in preview mode (added=false)', async ({ request }) => {
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const ficKb = await createSharedKb(request, adminCookie, 'Research Guard Fictional KB', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;

    const doc = await srv.stageAndSubmit(request, adminWrite, {
      title: 'Fictional Lore Seed',
      text: 'Chronicle of Aethelgard and the Crystal Tower.',
      payload: buildValidPayload('Fictional Lore Seed', 'Chronicle of Aethelgard and the Crystal Tower.', [{ name: 'Crystal Tower', type: 'Concept', worldview: 'fictional', aliases: [], observations: ['Landmark in Aethelgard lore.'] }]),
    });
    expect(doc.submitStatus).toBe(200);
    const contribRes = await request.post(`${srv.origin}/api/v1/kbs/${ficNum}/contributions`, {
      headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' },
      data: { document_id: doc.documentId },
    });
    expect(contribRes.status()).toBe(201);
    const contribJson = await contribRes.json();

    const researchRes = await request.post(`${srv.origin}/kb/${ficNum}/research`, {
      headers: { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { query: 'Crystal Tower origin', doc_id: contribJson.contribution.document_id },
    });
    expect(researchRes.status()).toBe(200);
    const ndjsonLines = (await researchRes.text()).trim().split('\n').filter(Boolean).map((line) => JSON.parse(line));
    const lastLine = ndjsonLines[ndjsonLines.length - 1];
    expect(lastLine.done).toBe(true);
    const finalReport = lastLine.result ?? lastLine;
    expect(finalReport.added).toBe(false);
    expect(finalReport.verdict).toBe('held_fictional_web_grounding');
  });

  test('T1-F5-04: POST /support/graph-bundle exports bundle_version=7 with kb_metadata and zero secrets', async ({ request }) => {
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const ficKb = await createSharedKb(request, adminCookie, 'Bundle V7 Fictional KB', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;

    const bundleRes = await request.post(`${srv.origin}/kb/${ficNum}/support/graph-bundle`, {
      headers: { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { source_channel: 'api' },
    });
    expect(bundleRes.status()).toBe(200);
    const bundleJson = await bundleRes.json();
    expect(bundleJson.bundle_version).toBe(7);
    expect(bundleJson.knowledge_type).toBe('fictional');
    expect(bundleJson.effective_knowledge_type).toBe('fictional');
    expect(new URL(bundleJson.download_url).pathname).toMatch(/^\/support\/graph-bundle\/[A-Za-z0-9_-]{16,}$/);

    const dlPath = new URL(bundleJson.download_url, srv.origin).pathname;
    const dlRes = await request.get(`${srv.origin}${dlPath}`);
    expect(dlRes.status()).toBe(200);
    const inspected = srv.inspectBundleBytes(await dlRes.body());
    expect(inspected.manifest.bundle_version).toBe(7);
    expect(inspected.manifest.knowledge_type).toBe('fictional');
    expect(inspected.manifest.effective_knowledge_type).toBe('fictional');
    expect(inspected.tables).toContain('kb_metadata');
    expect(inspected.kb_metadata.length).toBeGreaterThanOrEqual(1);
    expect(inspected.kb_metadata[0].effective_knowledge_type).toBe('fictional');
    expect(inspected.has_secret_tables).toBe(false);
    expect(inspected.has_master_key_marker).toBe(false);
  });

  test('T1-F5-05: CLI import-graph accepts legacy v4 bundle with explicit target KB (-t) without overwriting worldview', async ({ request }) => {
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const ficKb = await createSharedKb(request, adminCookie, 'CLI Export Import Target', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;
    const v5Path = path.join(srv.tmpDir, 'cli-export-v5.tar.zst');
    const v4Path = path.join(srv.tmpDir, 'cli-export-v4.tar.zst');

    const exp = srv.runCli(['export-graph', '-t', ficNum, '-o', v5Path, '--json']);
    expect(exp.status).toBe(0);
    expect(fs.existsSync(v5Path)).toBe(true);
    srv.runSeeder(['repack-v4-bundle', v5Path, v4Path]);

    const targetKb = await createSharedKb(request, adminCookie, 'CLI Import Explicit Target', 'fictional');
    const targetNum = targetKb.json.knowledge_base.number;
    const imp = srv.runCli(['import-graph', v4Path, '-t', targetNum, '--json']);
    expect(imp.status).toBe(0);

    const checkKb = await request.get(`${srv.origin}/api/v1/kbs/${targetNum}`, { headers: { Authorization: `Bearer ${adminWrite}` } });
    expect(checkKb.status()).toBe(200);
    expect((await checkKb.json()).knowledge_base.effective_knowledge_type).toBe('fictional');
  });

  // ── Tier 2: Boundary & Negative Cases (F2-F5) ─────────────────────────────

  test('T2-F2-01: POST /api/v1/kbs rejects missing knowledge_type, mixed, or unknown extra field with 422 validation_error', async ({ request }) => {
    const headers = { Cookie: `claire_session=${srv.manifest.accounts.mod.cookie_token}`, Origin: srv.origin, 'Content-Type': 'application/json' };
    for (const badBody of [{ label: 'Missing Type' }, { label: 'Mixed Type', knowledge_type: 'mixed' }, { label: 'Extra Field', knowledge_type: 'real', extra: 1 }]) {
      const res = await request.post(`${srv.origin}/api/v1/kbs`, { headers, data: badBody });
      expect(res.status()).toBe(422);
      const body = await res.json();
      expect(body.error.code).toBe('validation_error');
    }
  });

  test('T2-F2-03: fail-closed transfer to a real shared KB refuses a not-judged document (403 worldview_unjudged) and a document without a real statement (403 worldview_no_real_statement); after the worldview judgement the document goes in', async ({ request }) => {
    // The worldview judgement uses the server provider of the account. In this harness only the admin has a provider (mock), thus the admin is the contributor.
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const realKb = await createSharedKb(request, modCookie, 'Fail Closed Real Target', 'real');
    expect(realKb.status).toBe(201);
    const realNum = realKb.json.knowledge_base.number;

    async function contribute(documentId) {
      return request.post(`${srv.origin}/api/v1/kbs/${realNum}/contributions`, {
        headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' },
        data: { document_id: documentId },
      });
    }

    // Document A: real statements, but the seeder makes its units not judged (as an extraction of an older server).
    const unjudged = await srv.stageAndSubmit(request, adminWrite, {
      title: 'Fail Closed Tide Gauge Note',
      text: 'The Fail Closed Tide Gauge measures the tide height in the harbour.',
      payload: buildValidPayload('Fail Closed Tide Gauge Note', 'The Fail Closed Tide Gauge measures the tide height in the harbour.', [{ name: 'Fail Closed Tide Gauge', type: 'Concept', worldview: 'real', aliases: [], observations: ['The gauge measures the tide height.'] }]),
    });
    expect(unjudged.submitStatus).toBe(200);
    srv.runSeeder(['unjudge-document', unjudged.documentId]);

    const unjudgedRes = await contribute(unjudged.documentId);
    expect(unjudgedRes.status()).toBe(403);
    expect((await unjudgedRes.json()).error.code).toBe('worldview_unjudged');

    // Document B: fictional statements only.
    const fictionalOnly = await srv.stageAndSubmit(request, adminWrite, {
      title: 'Fail Closed Phantom Tale',
      text: 'In the tale, the Fail Closed Phantom walks on the water of the harbour.',
      payload: buildValidPayload('Fail Closed Phantom Tale', 'In the tale, the Fail Closed Phantom walks on the water of the harbour.', [{ name: 'Fail Closed Phantom', type: 'Person', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['The phantom walks on the water.'] }]),
    });
    expect(fictionalOnly.submitStatus).toBe(200);
    const fictionalRes = await contribute(fictionalOnly.documentId);
    expect(fictionalRes.status()).toBe(403);
    expect((await fictionalRes.json()).error.code).toBe('worldview_no_real_statement');

    // The admin judges document A in the session (POST /api/v1/kbs/personal/documents/{id}/worldview-judgement). Then the transfer copies its real statement.
    const judgeRes = await srv.cookieRequest('POST', `/api/v1/kbs/personal/documents/${unjudged.documentId}/worldview-judgement`, adminCookie);
    expect(judgeRes.status).toBe(200);
    expect(judgeRes.json.documents.map((d) => [d.document_id, d.status])).toEqual([[unjudged.documentId, 'judged']]);

    const retryRes = await contribute(unjudged.documentId);
    expect(retryRes.status()).toBe(201);
    const retryJson = await retryRes.json();
    expect(retryJson.kept_statements).toBe(1);
    expect(retryJson.dropped_statements).toBe(0);
  });

  test('T2-F2-04: POST /submissions skips a real shared KB for a document without a real statement with the reason worldview_no_real_statement', async ({ request }) => {
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const adminHeaders = { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' };
    const modWrite = srv.manifest.accounts.mod.oauth_write;
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const memberCookie = srv.manifest.accounts.member.cookie_token;
    const memberWrite = srv.manifest.accounts.member.oauth_write;

    const realTargetKb = await createSharedKb(request, modCookie, 'Auto Route Real Guard KB', 'real');
    expect(realTargetKb.status).toBe(201);
    const realTargetNum = realTargetKb.json.knowledge_base.number;

    const realThemeRes = await srv.cookieRequest('POST', '/api/admin/themes', adminCookie, { label: 'T2-F2-04 Real Theme', knowledge_type: 'real' });
    expect(realThemeRes.status).toBe(201);
    const realThemeNum = realThemeRes.json.theme.number;
    expect((await srv.cookieRequest('PUT', `/api/admin/themes/${realThemeNum}/knowledge-bases/${realTargetNum}`, adminCookie, { membership: 'pinned' })).status).toBe(200);

    const doc = await srv.stageAndSubmit(request, memberWrite, {
      title: 'Fictional Auto Route Candidate',
      text: 'Fictional chronicle of 갑 at Crystal Tower in Eastern Fantasy.',
      payload: buildValidPayload('Fictional Auto Route Candidate', 'Fictional chronicle of 갑 at Crystal Tower in Eastern Fantasy.', [
        { name: '갑', type: 'Person', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Fictional protagonist.'] },
        { name: 'Crystal Tower', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Fictional citadel.'] },
        { name: 'Eastern Fantasy', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Fictional setting.'] },
      ]),
    });
    expect(doc.submitStatus).toBe(200);

    const subRes = await srv.cookieRequest('POST', '/submissions', memberCookie, { documents: [doc.documentId] });
    expect(subRes.status).toBe(201);
    const subJson = subRes.json;
    const targets = (subJson.submission?.items || []).flatMap((item) => item.targets || []);
    expect(targets.filter((t) => t.knowledge_base === realTargetNum && t.state !== 'skipped')).toEqual([]);

    const explicitRes = await srv.cookieRequest('POST', '/submissions', memberCookie, { documents: [doc.documentId], theme: realThemeNum });
    expect(explicitRes.status).toBe(201);
    const explicitJson = explicitRes.json;
    const explicitTargets = (explicitJson.submission?.items || []).flatMap((item) => item.targets || []);
    const realTargetEntry = explicitTargets.find((t) => t.knowledge_base === realTargetNum);
    expect(realTargetEntry).toBeTruthy();
    expect(realTargetEntry.state).toBe('skipped');
    // The projection for a real target keeps no statement (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9).
    expect(realTargetEntry.reason).toBe('worldview_no_real_statement');

    const realContribs = await request.get(`${srv.origin}/api/v1/kbs/${realTargetNum}/contributions`, { headers: { Authorization: `Bearer ${modWrite}` } });
    expect(realContribs.status()).toBe(200);
    expect((await realContribs.json()).items || []).toEqual([]);
  });

  test('T2-F2-05: GET /api/v1/kbs?knowledge_type=mixed returns 400 invalid_knowledge_type and MCP kb_overview without kb returns kb_required', async ({ request }) => {
    const badList = await request.get(`${srv.origin}/api/v1/kbs?knowledge_type=mixed`, { headers: { Authorization: `Bearer ${srv.manifest.accounts.mod.oauth_readonly}` } });
    expect(badList.status()).toBe(400);
    expect((await badList.json()).error.code).toBe('invalid_knowledge_type');

    const mcpRes = await srv.mcpToolCall(srv.manifest.accounts.mod.oauth_readonly, 'kb_overview', {});
    expect(mcpRes.parsed.error).toBe('kb_required');
  });

  test('T2-F3-01: non-admin KB moderator PATCH fictional -> real returns 403 worldview_firewall_blocked with details', async ({ request }) => {
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const ficKb = await createSharedKb(request, modCookie, 'Mod Blocked Fictional KB', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;

    const patchRes = await request.patch(`${srv.origin}/api/v1/kbs/${ficNum}`, {
      headers: { Cookie: `claire_session=${modCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { knowledge_type: 'real' },
    });
    expect(patchRes.status()).toBe(403);
    const body = await patchRes.json();
    expect(body.error.code).toBe('worldview_firewall_blocked');
    expect(body.error.details.source_worldview).toBe('fictional');
    expect(body.error.details.target_worldview).toBe('real');
    expect(body.error.details.operation).toBe('update_kb');
    expect(body.error.request_id).toBeTruthy();
  });

  test('T2-F3-02: admin fresh cookie PATCH fictional -> real without worldview_override/reason returns 409 worldview_override_required', async ({ request }) => {
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const ficKb = await createSharedKb(request, adminCookie, 'Admin Override Required KB', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;

    const patchRes = await request.patch(`${srv.origin}/api/v1/kbs/${ficNum}`, {
      headers: { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { knowledge_type: 'real' },
    });
    expect(patchRes.status()).toBe(409);
    expect((await patchRes.json()).error.code).toBe('worldview_override_required');
  });

  test('T2-F3-03: admin override rejects bearer (403 step_up_requires_session), stale cookie (401 reauth_required), and blank/501-char reason (422 reason_required)', async ({ request }) => {
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const staleCookie = srv.manifest.accounts.admin.stale_cookie_token;
    const ficKb = await createSharedKb(request, adminCookie, 'StepUp Validation KB', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;

    const bearerRes = await request.patch(`${srv.origin}/api/v1/kbs/${ficNum}`, {
      headers: { Authorization: `Bearer ${adminCookie}`, 'Content-Type': 'application/json' },
      data: { knowledge_type: 'real', worldview_override: true, reason: 'Valid reason' },
    });
    expect(bearerRes.status()).toBe(403);
    expect((await bearerRes.json()).error.code).toBe('step_up_requires_session');

    const staleRes = await request.patch(`${srv.origin}/api/v1/kbs/${ficNum}`, {
      headers: { Cookie: `claire_session=${staleCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { knowledge_type: 'real', worldview_override: true, reason: 'Valid reason' },
    });
    expect(staleRes.status()).toBe(401);
    expect((await staleRes.json()).error.code).toBe('reauth_required');

    for (const badReason of ['   ', 'r'.repeat(501)]) {
      const reasonRes = await request.patch(`${srv.origin}/api/v1/kbs/${ficNum}`, {
        headers: { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
        data: { knowledge_type: 'real', worldview_override: true, reason: badReason },
      });
      expect(reasonRes.status()).toBe(422);
      expect((await reasonRes.json()).error.code).toBe('reason_required');
    }
  });

  test('T2-F3-04: retired fork routes return 404/405 for fictional shared KB and personal KB', async ({ request }) => {
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const ficKb = await createSharedKb(request, modCookie, 'Unforkable Retired KB', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;

    const badFork = await request.post(`${srv.origin}/kb/${ficNum}/forks`, {
      headers: { Cookie: `claire_session=${modCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { knowledge_type: 'real' },
    });
    expect([404, 405]).toContain(badFork.status());

    const personalNum = srv.manifest.accounts.mod.personal_kb_number;
    const pkbFork = await request.post(`${srv.origin}/kb/${personalNum}/forks`, {
      headers: { Cookie: `claire_session=${modCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: {},
    });
    expect([404, 405]).toContain(pkbFork.status());
  });

  test('T2-F3-05: federation inbound fictional -> real Offer produces Reject(wrong_knowledge_type) and Update flip quarantines remote KB', async ({ request }) => {
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const realKb = await createSharedKb(request, adminCookie, 'Local Real Fed Target', 'real');
    const realNum = realKb.json.knowledge_base.number;
    const remoteActor = 'https://peer.example/ap/actors/fic-sender';
    const remoteKbIri = 'https://peer.example/ap/kb/902';
    const peerSeed = srv.runSeeder(['seed-remote-peer', 'peer.example', remoteKbIri, 'fictional', remoteActor, realNum]);
    const ficTheme = await srv.cookieRequest('POST', '/api/admin/themes', adminCookie, { label: 'T2-F3-05 Fictional Follow Theme', knowledge_type: 'fictional' });
    expect(ficTheme.status).toBe(201);
    expect((await srv.cookieRequest('PUT', `/api/admin/themes/${ficTheme.json.theme.number}/remote-knowledge-bases/${peerSeed.remote_id}`, adminCookie, { membership: 'pinned' })).status).toBe(200);

    const ficOffer = buildRemoteOffer({
      activityId: 'https://peer.example/ap/offers/fic-to-real-01',
      actor: remoteActor,
      targetKbIri: `${srv.origin}/ap/kb/${realNum}`,
      docIri: 'https://peer.example/ap/docs/fic-to-real-01',
      title: 'Fictional Offer To Real',
      knowledgeType: 'fictional',
      entities: [{ name: 'Dragon Lore', type: 'Concept', norm_name: 'dragon lore', aliases: [], observations: ['Fictional dragon.'] }],
    });
    const offerRes = await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', {
      activity: ficOffer,
      signer: remoteActor,
      verified_by: 'http-signature',
      recipient: `${srv.origin}/ap/kb/${realNum}`,
    });
    expect(offerRes.status).toBe(200);
    expect(offerRes.json.decision).toBe('processed');

    const outboxRes = await srv.sendFederationInternal('GET', '/internal/federation/v1/knowledge-outbox-tasks?limit=20');
    expect(outboxRes.status).toBe(200);
    const rejectTask = (outboxRes.json.tasks || []).find((t) => t.activity?.type === 'Reject' && t.activity?.object === 'https://peer.example/ap/offers/fic-to-real-01');
    expect(rejectTask).toBeTruthy();
    expect(rejectTask.activity['claire:reasonCode']).toBe('wrong_knowledge_type');

    const updateActivity = {
      '@context': ['https://www.w3.org/ns/activitystreams', 'https://w3id.org/claire-bible/ns/v1'],
      id: 'https://peer.example/ap/updates/kb-flip-01',
      type: 'Update',
      actor: remoteKbIri,
      object: {
        id: remoteKbIri,
        type: ['Group', 'claire:KnowledgeBase'],
        name: 'Remote Fictional Flipped Real',
        summary: 'Flipped remotely',
        url: `${remoteKbIri}/`,
        inbox: `${remoteKbIri}/inbox`,
        outbox: `${remoteKbIri}/outbox`,
        followers: `${remoteKbIri}/followers`,
        'claire:documents': `${remoteKbIri}/documents`,
        'claire:knowledgeType': 'real',
        'claire:documentCount': 1,
        'claire:entityCount': 1,
        'claire:relationCount': 0,
        'claire:acceptsAutomatic': true,
        updated: '2026-12-01T12:00:00Z',
      },
      to: [`${remoteKbIri}/followers`],
    };
    const updateRes = await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', {
      activity: updateActivity,
      signer: remoteKbIri,
      verified_by: 'http-signature',
      recipient: null,
    });
    expect(updateRes.status).toBe(200);
    expect(updateRes.json.decision).toBe('processed');
    const audit = srv.runSeeder(['inspect-audit', realNum]);
    const remoteRow = audit.remote_kbs.find((r) => r.iri === remoteKbIri);
    expect(remoteRow).toBeTruthy();
    expect(remoteRow.firewall_blocked).toBe(1);
  });

  test('T2-F4-01: extract_submit refuses >10 based_on IDs or a malformed authority ID with 422 schema_validation_error, because the agent payload has no based_on (PO1 (a))', async ({ request }) => {
    const token = srv.manifest.accounts.member.oauth_write;
    const tooManyIds = Array.from({ length: 11 }, (_, idx) => `wd:Q${900000 + idx}`);
    const staged1 = await srv.stageClaimRead(request, token, { title: 'Too Many BasedOn', text: 'Entity with 11 based_on IDs.' });
    await expectRemovedFieldsRefused(request, token, staged1, buildValidPayload('Too Many BasedOn', 'Entity with 11 based_on IDs.', [{ name: 'Overbound', type: 'Person', worldview: 'real', aliases: [], observations: ['Too many IDs.'], based_on: tooManyIds }]), ['entities.0.based_on']);

    const staged2 = await srv.stageClaimRead(request, token, { title: 'Malformed BasedOn', text: 'Entity with bad authority ID.' });
    await expectRemovedFieldsRefused(request, token, staged2, buildValidPayload('Malformed BasedOn', 'Entity with bad authority ID.', [{ name: 'BadForm', type: 'Person', worldview: 'real', aliases: [], observations: ['Bad authority ID.'], based_on: ['wikidata:123'] }]), ['entities.0.based_on']);

    const audit = srv.runSeeder(['inspect-audit', srv.manifest.accounts.member.personal_kb_number]);
    expect(audit.entities.some((e) => e.name === 'Overbound' || e.name === 'BadForm')).toBe(false);
  });

  test('T2-F4-02: extract_submit refuses based_on=[wd:Q999999] on two fictional characters with 422 schema_validation_error (PO1 (a)), and the personal KB stores no same_as key', async ({ request }) => {
    const memberWrite = srv.manifest.accounts.member.oauth_write;
    const stagedA = await srv.stageClaimRead(request, memberWrite, { title: 'Fictional Twin A', text: 'Hero 갑 modeled on wd:Q999999.' });
    await expectRemovedFieldsRefused(request, memberWrite, stagedA, buildValidPayload('Fictional Twin A', 'Hero 갑 modeled on wd:Q999999.', [{ name: 'Hero Twin Alpha', type: 'Person', worldview: 'fictional', aliases: [], observations: ['First fictional character modeled on Q999999.'], based_on: ['wd:Q999999'] }]), ['entities.0.based_on']);
    const stagedB = await srv.stageClaimRead(request, memberWrite, { title: 'Fictional Twin B', text: 'Rival 을 also modeled on wd:Q999999.' });
    await expectRemovedFieldsRefused(request, memberWrite, stagedB, buildValidPayload('Fictional Twin B', 'Rival 을 also modeled on wd:Q999999.', [{ name: 'Rival Twin Beta', type: 'Person', worldview: 'fictional', aliases: [], observations: ['Second fictional character modeled on Q999999.'], based_on: ['wd:Q999999'] }]), ['entities.0.based_on']);

    const audit = srv.runSeeder(['inspect-audit', srv.manifest.accounts.member.personal_kb_number]);
    expect(audit.entities.some((e) => e.name === 'Hero Twin Alpha' || e.name === 'Rival Twin Beta')).toBe(false);
    expect(audit.entities.filter((e) => e.props.same_as !== undefined)).toEqual([]);
  });

  test('T2-F4-03: federation refuses WIRE_CONTEXT_V3 Offer with sameAs on fictional container (fictional_same_as_forbidden)', async ({ request }) => {
    const ficKb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Fed Refuse SameAs KB', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;
    const remoteActor = 'https://peer.example/ap/actors/alice';
    srv.runSeeder(['seed-remote-peer', 'peer.example', 'https://peer.example/ap/kb/900', 'fictional', remoteActor, ficNum]);

    const badOffer = buildRemoteOffer({
      activityId: 'https://peer.example/ap/offers/fic-sameas-01',
      actor: remoteActor,
      targetKbIri: `${srv.origin}/ap/kb/${ficNum}`,
      docIri: 'https://peer.example/ap/docs/fic-sameas-01',
      title: 'Forbidden SameAs In Fictional',
      contextUrls: ['https://www.w3.org/ns/activitystreams', 'https://w3id.org/claire-bible/ns/v3'],
      knowledgeType: 'fictional',
      entities: [{ name: 'FakeHero', type: 'Person', norm_name: 'fakehero', aliases: [], observations: ['Bad sameAs.'], sameAs: ['wd:Q42'] }],
    });
    const fedRes = await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', {
      activity: badOffer,
      signer: remoteActor,
      verified_by: 'http-signature',
      recipient: `${srv.origin}/ap/kb/${ficNum}`,
    });
    expect(fedRes.status).toBe(200);
    expect(fedRes.json.decision).toBe('refused');
    expect(fedRes.json.reason).toBe('fictional_same_as_forbidden');
  });

  test('T2-F4-04: federation refuses v3 keys (basedOn/validFrom/validTo/fact) under v1 or v2 @context with unknown_field', async ({ request }) => {
    const ficKb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Fed Refuse V3 Under V1', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;
    const remoteActor = 'https://peer.example/ap/actors/alice';
    srv.runSeeder(['seed-remote-peer', 'peer.example', 'https://peer.example/ap/kb/900', 'fictional', remoteActor, ficNum]);

    for (const [idx, nsVer] of ['v1', 'v2'].entries()) {
      const badOffer = buildRemoteOffer({
        activityId: `https://peer.example/ap/offers/v1v2-leak-${idx}`,
        actor: remoteActor,
        targetKbIri: `${srv.origin}/ap/kb/${ficNum}`,
        docIri: `https://peer.example/ap/docs/v1v2-leak-${idx}`,
        title: `Leaked V3 Under ${nsVer}`,
        contextUrls: ['https://www.w3.org/ns/activitystreams', `https://w3id.org/claire-bible/ns/${nsVer}`],
        knowledgeType: 'fictional',
        entities: [{ name: 'LeakEntity', type: 'Person', norm_name: 'leakentity', aliases: [], observations: ['Bad context.'], basedOn: ['wd:Q999999'] }],
      });
      const fedRes = await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', {
        activity: badOffer,
        signer: remoteActor,
        verified_by: 'http-signature',
        recipient: `${srv.origin}/ap/kb/${ficNum}`,
      });
      expect(fedRes.status).toBe(200);
      expect(fedRes.json.decision).toBe('refused');
      expect(fedRes.json.reason).toBe('unknown_field');
    }
  });

  test('T2-F4-05: federation refuses invalid basedOn (>16 items, empty list, >100 chars, or whitespace) with invalid_field', async ({ request }) => {
    const ficKb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Fed BasedOn Bounds KB', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;
    const remoteActor = 'https://peer.example/ap/actors/alice';
    srv.runSeeder(['seed-remote-peer', 'peer.example', 'https://peer.example/ap/kb/900', 'fictional', remoteActor, ficNum]);

    const invalidCases = [
      Array.from({ length: 17 }, (_, i) => `wd:Q${100 + i}`),
      [],
      [`wd:${'9'.repeat(100)}`],
      ['wd:Q999 999'],
    ];
    for (const [idx, badBasedOn] of invalidCases.entries()) {
      const offer = buildRemoteOffer({
        activityId: `https://peer.example/ap/offers/bad-basedon-${idx}`,
        actor: remoteActor,
        targetKbIri: `${srv.origin}/ap/kb/${ficNum}`,
        docIri: `https://peer.example/ap/docs/bad-basedon-${idx}`,
        title: `Bad BasedOn ${idx}`,
        contextUrls: ['https://www.w3.org/ns/activitystreams', 'https://w3id.org/claire-bible/ns/v3'],
        knowledgeType: 'fictional',
        entities: [{ name: `Entity${idx}`, type: 'Person', norm_name: `entity${idx}`, aliases: [], observations: ['Invalid basedOn.'], basedOn: badBasedOn }],
      });
      const fedRes = await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', {
        activity: offer,
        signer: remoteActor,
        verified_by: 'http-signature',
        recipient: `${srv.origin}/ap/kb/${ficNum}`,
      });
      expect(fedRes.status).toBe(200);
      expect(fedRes.json.decision).toBe('refused');
      expect(fedRes.json.reason).toBe('invalid_field');
    }
  });

  test('T2-F5-02: submit rejects model=agent_client, model=claire_mcp_123, or extra unknown field with 422', async ({ request }) => {
    const token = srv.manifest.accounts.mod.oauth_write;
    const staged = await srv.stageClaimRead(request, token, { title: 'Model Rule Check', text: 'Checking strict model validation rules.' });
    expect(staged.stageStatus).toBe(200);

    for (const badPayload of [
      { ...buildValidPayload('Model Rule Check', 'Checking strict model validation rules.'), model: 'agent_client' },
      { ...buildValidPayload('Model Rule Check', 'Checking strict model validation rules.'), model: 'claire_mcp_123' },
      { ...buildValidPayload('Model Rule Check', 'Checking strict model validation rules.'), worldview: 'real' },
    ]) {
      const subRes = await srv.submitExtraction(request, token, { documentId: staged.documentId, claimToken: staged.claimJson.claim_token, expectedContentHash: staged.claimJson.expected_content_hash, payload: badPayload });
      expect(subRes.status).toBe(422);
    }
  });

  test('T2-F5-03: POST /research fails closed on fictional KB when judge_gate omits worldview_aligned even with high relevance/quality', async ({ request }) => {
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const ficKb = await createSharedKb(request, adminCookie, 'Fail Closed Research KB', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;

    const doc = await srv.stageAndSubmit(request, adminWrite, {
      title: 'Fictional Context Anchor',
      text: 'The Obsidian Gate stands in the fictional northern wastes.',
      payload: buildValidPayload('Fictional Context Anchor', 'The Obsidian Gate stands in the fictional northern wastes.', [{ name: 'Obsidian Gate', type: 'Concept', worldview: 'fictional', aliases: [], observations: ['Fictional gate.'] }]),
    });
    expect(doc.submitStatus).toBe(200);
    const contribRes = await request.post(`${srv.origin}/api/v1/kbs/${ficNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' }, data: { document_id: doc.documentId } });
    expect(contribRes.status()).toBe(201);
    const contribDocId = (await contribRes.json()).contribution.document_id;

    const researchRes = await request.post(`${srv.origin}/kb/${ficNum}/research`, {
      headers: { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { query: 'Obsidian Gate builders', doc_id: contribDocId },
    });
    expect(researchRes.status()).toBe(200);
    const lines = (await researchRes.text()).trim().split('\n').filter(Boolean).map((l) => JSON.parse(l));
    const lastLine = lines[lines.length - 1];
    expect(lastLine.done).toBe(true);
    const report = lastLine.result ?? lastLine;
    expect(report.relevance).toBeGreaterThanOrEqual(0.7);
    expect(report.quality).toBeGreaterThanOrEqual(0.7);
    expect(report.added).toBe(false);
    expect(report.verdict).toBe('held_fictional_web_grounding');
  });

  test('T2-F5-04: OAuth 2.1 agent client POST /api/v1/kbs/personal/ingest with extraction_mode=provider returns 403 agent_client_provider_refused', async ({ request }) => {
    const res = await request.post(`${srv.origin}/api/v1/kbs/personal/ingest`, {
      headers: { Authorization: `Bearer ${srv.manifest.accounts.mod.oauth_write}`, 'Content-Type': 'application/json' },
      data: { payload: 'https://example.com/some-url', extraction_mode: 'provider', renditions: [] },
    });
    expect(res.status()).toBe(403);
    expect((await res.json()).error.code).toBe('agent_client_provider_refused');
  });

  test('T2-F5-05: unknown bundle token returns 404 and ambiguous v4 bundle import without target KB fails cleanly', async ({ request }) => {
    const notFoundRes = await request.get(`${srv.origin}/support/graph-bundle/nonexistent_bundle_token_0123456789`);
    expect(notFoundRes.status()).toBe(404);

    // Build a v4 bundle without effective_knowledge_type and try importing without target selection into a fresh DB path.
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const realKb = await createSharedKb(request, adminCookie, 'Legacy V4 Sim Source', 'real');
    const realNum = realKb.json.knowledge_base.number;
    const archivePath = path.join(srv.tmpDir, 'v4-sim-bundle.tar.zst');
    const exp = srv.runCli(['export-graph', '-t', realNum, '-o', archivePath, '--json']);
    expect(exp.status).toBe(0);

    // Verify CLI import-graph with nonexistent target theme fails cleanly (non-zero exit code) instead of silently promoting.
    const badImport = srv.runCli(['import-graph', archivePath, '-t', '999999999999999999', '--json']);
    expect(badImport.status).not.toBe(0);
  });

  // ── Tier 4: Phase 1 Real-World End-to-End Scenarios ───────────────────────

  test('T4-01: Historical Fiction Authoring & Contamination Prevention end-to-end journey', async ({ request }) => {
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const memberCookie = srv.manifest.accounts.member.cookie_token;
    const memberWrite = srv.manifest.accounts.member.oauth_write;
    const realKb = await createSharedKb(request, modCookie, 'World History', 'real');
    const ficKb = await createSharedKb(request, memberCookie, 'Eastern Fantasy', 'fictional');
    expect(realKb.status).toBe(201);
    expect(ficKb.status).toBe(201);
    const realNum = realKb.json.knowledge_base.number;
    const ficNum = ficKb.json.knowledge_base.number;
    await openAndJoinKb(request, modCookie, memberCookie, realNum);

    const bioDoc = await srv.stageAndSubmit(request, adminWrite, {
      title: 'General Biography',
      text: 'Source: https://example.com/history/general-bio — Historical General commanded fleets.',
      payload: buildValidPayload('General Biography', 'Historical General commanded fleets.', [{ name: 'Historical General', type: 'Person', worldview: 'real', aliases: [], observations: ['Real historical admiral.'] }]),
    });
    expect(bioDoc.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${realNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' }, data: { document_id: bioDoc.documentId } })).status()).toBe(201);

    const ficDoc = await srv.stageAndSubmit(request, memberWrite, {
      title: 'Chronicle of Gap',
      text: 'Source: https://example.com/fiction/chronicle-gap — Character 갑 rides a wind dragon.',
      payload: buildValidPayload('Chronicle of Gap', 'Character 갑 rides a wind dragon.', [{ name: '갑', type: 'Person', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Fictional protagonist modeled on historical general.'] }]),
    });
    expect(ficDoc.submitStatus).toBe(200);

    // Blocked: the fictional document has no real statement for World History (real).
    const blockedRes = await request.post(`${srv.origin}/api/v1/kbs/${realNum}/contributions`, { headers: { Authorization: `Bearer ${memberWrite}`, 'Content-Type': 'application/json' }, data: { document_id: ficDoc.documentId } });
    expect(blockedRes.status()).toBe(403);
    expect((await blockedRes.json()).error.code).toBe('worldview_no_real_statement');

    // Allowed: fictional doc -> Eastern Fantasy AND real bio -> Eastern Fantasy (real -> fictional).
    expect((await request.post(`${srv.origin}/api/v1/kbs/${ficNum}/contributions`, { headers: { Authorization: `Bearer ${memberWrite}`, 'Content-Type': 'application/json' }, data: { document_id: ficDoc.documentId } })).status()).toBe(201);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${ficNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' }, data: { document_id: bioDoc.documentId } })).status()).toBe(201);

    const ficGraph = await (await request.get(`${srv.origin}/api/v1/kbs/${ficNum}/graph`, { headers: { Authorization: `Bearer ${memberWrite}` } })).json();
    const gapNode = ficGraph.entities.find((e) => e.name === '갑');
    const genNode = ficGraph.entities.find((e) => e.name === 'Historical General');
    expect(gapNode).toBeTruthy();
    expect(genNode).toBeTruthy();
    expect(gapNode.id).not.toBe(genNode.id);
    // A personal KB has no knowledge type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 4.1, rule U1).
    const pkb = await (await request.get(`${srv.origin}/api/v1/kbs/personal`, { headers: { Authorization: `Bearer ${memberWrite}` } })).json();
    expect(pkb.knowledge_base.effective_knowledge_type ?? null).toBeNull();
  });

  test('T4-02: Admin Emergency Rescue & Console Governance across Stage 3 kb_manage, oversight, and /admin/audit', async ({ browser, request }) => {
    test.setTimeout(90_000);
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;

    const folkloreKb = await createSharedKb(request, modCookie, 'Local Folklore', 'fictional');
    expect(folkloreKb.status).toBe(201);
    const kbNum = folkloreKb.json.knowledge_base.number;

    // Step 1-2: Moderator opens Stage 3 kb_manage in Playwright and attempts switching fictional -> real (blocked 403).
    const modCtx = await browser.newContext({ baseURL: srv.baseUrl, serviceWorkers: 'block', locale: 'en-US' });
    const modPage = await modCtx.newPage();
    const modErrors = watchErrors(modPage);
    try {
      await authenticateWithCookie(modPage, modCookie, `/syndication?stage=contribute&tab=kb_manage&kb=${kbNum}`, { origin: srv.origin });
      await expect(modPage.locator('#mediate-kb-manage-panel')).toBeVisible();
      await expectNoRawKeys(modPage, '#panel-mediate');
      const settingsTab = modPage.locator('#kb-manage-tabs [role="tab"][data-tab="settings"]');
      await settingsTab.click();
      const blockedResp = modPage.evaluate(async (num) => {
        const res = await fetch(`/kb/${num}/`, { method: 'PATCH', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ knowledge_type: 'real' }) });
        return { status: res.status, body: await res.json() };
      }, kbNum);
      const blocked = await blockedResp;
      expect(blocked.status).toBe(403);
      expect(blocked.body.error).toBe('worldview_firewall_blocked');
      expect(modErrors).toEqual([]);
    } finally {
      await modCtx.close();
    }

    // Step 3: Bearer attempt fails with 403 step_up_requires_session.
    const bearerAttempt = await request.patch(`${srv.origin}/api/v1/kbs/${kbNum}`, {
      headers: { Authorization: `Bearer ${adminCookie}`, 'Content-Type': 'application/json' },
      data: { knowledge_type: 'real', worldview_override: true, reason: 'Archive contains verified documentary records' },
    });
    expect(bearerAttempt.status()).toBe(403);
    expect((await bearerAttempt.json()).error.code).toBe('step_up_requires_session');

    // Admin navigates Stage 3 oversight, performs cookie-authenticated step-up override, exports v5 bundle, and inspects /admin/audit.
    const admCtx = await browser.newContext({ baseURL: srv.baseUrl, serviceWorkers: 'block', locale: 'en-US' });
    const admPage = await admCtx.newPage();
    const admErrors = watchErrors(admPage);
    try {
      await authenticateWithCookie(admPage, adminCookie, '/syndication?stage=contribute&tab=oversight', { origin: srv.origin });
      await expect(admPage.locator('#mediate-oversight-panel')).toBeVisible();
      await expectNoRawKeys(admPage, '#panel-mediate');
      expect(await admPage.locator('#mediate-oversight-panel .console-subcard .console-subcard').count()).toBe(0);

      const overrideResult = await admPage.evaluate(async (num) => {
        const res = await fetch(`/api/admin/kb/${num}/worldview-override`, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ target_worldview: 'real', reason: 'Archive contains verified documentary records' }) });
        return { status: res.status, body: await res.json() };
      }, kbNum);
      expect(overrideResult.status).toBe(200);
      expect(overrideResult.body.knowledge_base.effective_knowledge_type).toBe('real');

      await admPage.goto('/admin/audit', { waitUntil: 'domcontentloaded' });
      await expect(admPage.locator('#admin-audit-actions-card')).toBeVisible();
      await expect(admPage.locator('#admin-audit-actions-card')).toContainText('kb_worldview_override');
      await expectNoRawKeys(admPage, '#console-main');
      expect(admErrors).toEqual([]);
    } finally {
      await admCtx.close();
    }

    const bundleRes = await request.post(`${srv.origin}/kb/${kbNum}/support/graph-bundle`, {
      headers: { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { source_channel: 'api' },
    });
    expect(bundleRes.status()).toBe(200);
    const bundleJson = await bundleRes.json();
    expect(bundleJson.bundle_version).toBe(7);
    expect(bundleJson.effective_knowledge_type).toBe('real');

    const audit = srv.runSeeder(['inspect-audit', kbNum]);
    expect(audit.kb_worldview_overrides.some((r) => r.reason === 'Archive contains verified documentary records')).toBe(true);
    expect(audit.kb_moderation_log.some((r) => r.action === 'worldview_override')).toBe(true);
    const admAudit = audit.admin_audit.find((r) => r.action === 'kb_worldview_override' && r.detail?.reason === 'Archive contains verified documentary records');
    expect(admAudit).toBeTruthy();
    expect(admAudit.detail).not.toHaveProperty('username');
  });

  test('T4-03: Federated Cross-Server Exchange across v1 peer, v3 peer (basedOn + temporal), Offer Reject, and Update Quarantine', async ({ request }) => {
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const realKb = await createSharedKb(request, adminCookie, 'T403 Local Real KB', 'real');
    const ficKb = await createSharedKb(request, adminCookie, 'T403 Local Fic KB', 'fictional');
    const realNum = realKb.json.knowledge_base.number;
    const ficNum = ficKb.json.knowledge_base.number;

    const nsV1 = await request.get(`${srv.origin}/ns/v1`);
    const nsV3 = await request.get(`${srv.origin}/ns/v3`);
    expect(nsV1.status()).toBe(200);
    expect(nsV3.status()).toBe(200);

    const peerActor = 'https://peer.example/ap/actors/t403';
    const peerFicKb = 'https://peer.example/ap/kb/9403';
    const ficSeed = srv.runSeeder(['seed-remote-peer', 'peer.example', peerFicKb, 'fictional', peerActor, ficNum]);
    const realSeed = srv.runSeeder(['seed-remote-peer', 'peer.example', peerFicKb, 'fictional', peerActor, realNum]);
    const t403Theme = await srv.cookieRequest('POST', '/api/admin/themes', adminCookie, { label: 'T4-03 Fictional Follow Theme', knowledge_type: 'fictional' });
    expect(t403Theme.status).toBe(201);
    expect((await srv.cookieRequest('PUT', `/api/admin/themes/${t403Theme.json.theme.number}/remote-knowledge-bases/${realSeed.remote_id}`, adminCookie, { membership: 'pinned' })).status).toBe(200);

    // 1) Legacy v1 Offer to local real KB.
    const v1Offer = buildRemoteOffer({
      activityId: 'https://peer.example/ap/offers/t403-v1',
      actor: peerActor,
      targetKbIri: `${srv.origin}/ap/kb/${realNum}`,
      docIri: 'https://peer.example/ap/docs/t403-v1',
      title: 'T403 Legacy V1 Doc',
      knowledgeType: 'real',
      capability: realSeed.grant_iri,
      entities: [{ name: 'PeerRealNode', type: 'Concept', norm_name: 'peerrealnode', aliases: [], observations: ['Real V1 obs.'] }],
    });
    expect((await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', { activity: v1Offer, signer: peerActor, verified_by: 'http-signature', recipient: `${srv.origin}/ap/kb/${realNum}` })).json.decision).toBe('processed');

    // 2) v3 Offer to local fictional KB with claire:basedOn and validFrom/validTo.
    const v3Offer = buildRemoteOffer({
      activityId: 'https://peer.example/ap/offers/t403-v3',
      actor: peerActor,
      targetKbIri: `${srv.origin}/ap/kb/${ficNum}`,
      docIri: 'https://peer.example/ap/docs/t403-v3',
      title: 'T403 V3 Fictional Doc',
      contextUrls: ['https://www.w3.org/ns/activitystreams', 'https://w3id.org/claire-bible/ns/v3'],
      knowledgeType: 'fictional',
      capability: ficSeed.grant_iri,
      entities: [
        { name: '갑', type: 'Person', norm_name: '갑', aliases: [], observations: ['Character modeled on Q999999.'], basedOn: ['wd:Q999999'] },
        { name: 'ChronicleOrder', type: 'Concept', norm_name: 'chronicleorder', aliases: [], observations: ['Fictional guild doctrine.'] },
      ],
      relations: [{ source: '갑', target: 'ChronicleOrder', type: 'uses', validFrom: '2024-01-01', validTo: '2025-01-01', fact: 'Used during chapter 1' }],
    });
    expect((await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', { activity: v3Offer, signer: peerActor, verified_by: 'http-signature', recipient: `${srv.origin}/ap/kb/${ficNum}` })).json.decision).toBe('processed');
    await expect.poll(async () => {
      const cRes = await request.get(`${srv.origin}/api/v1/kbs/${ficNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}` } });
      if (cRes.status() !== 200) return false;
      const items = (await cRes.json()).items || [];
      return items.length >= 1 && items.every((c) => c.state === 'visible');
    }, { timeout: 15_000 }).toBe(true);

    // 3) fictional -> real Offer produces Reject(wrong_knowledge_type).
    const badOffer = buildRemoteOffer({
      activityId: 'https://peer.example/ap/offers/t403-bad',
      actor: peerActor,
      targetKbIri: `${srv.origin}/ap/kb/${realNum}`,
      docIri: 'https://peer.example/ap/docs/t403-bad',
      title: 'T403 Blocked Fictional To Real',
      knowledgeType: 'fictional',
      entities: [{ name: 'Mythical Beast', type: 'Concept', norm_name: 'mythical beast', aliases: [], observations: ['Fictional creature.'] }],
    });
    expect((await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', { activity: badOffer, signer: peerActor, verified_by: 'http-signature', recipient: `${srv.origin}/ap/kb/${realNum}` })).json.decision).toBe('processed');
    const outbox = await srv.sendFederationInternal('GET', '/internal/federation/v1/knowledge-outbox-tasks?limit=20');
    const rejectTask = (outbox.json.tasks || []).find((t) => t.activity?.type === 'Reject' && t.activity?.object === 'https://peer.example/ap/offers/t403-bad');
    expect(rejectTask).toBeTruthy();
    expect(rejectTask.activity['claire:reasonCode']).toBe('wrong_knowledge_type');

    // 4) Remote KB flips fictional -> real via Update(KnowledgeBase) -> quarantined (firewall_blocked=1).
    const flipUpdate = {
      '@context': ['https://www.w3.org/ns/activitystreams', 'https://w3id.org/claire-bible/ns/v1'],
      id: 'https://peer.example/ap/updates/t403-flip',
      type: 'Update',
      actor: peerFicKb,
      object: {
        id: peerFicKb,
        type: ['Group', 'claire:KnowledgeBase'],
        name: 'T403 Flipped Peer',
        summary: 'Attempted flip',
        url: `${peerFicKb}/`,
        inbox: `${peerFicKb}/inbox`,
        outbox: `${peerFicKb}/outbox`,
        followers: `${peerFicKb}/followers`,
        'claire:documents': `${peerFicKb}/documents`,
        'claire:knowledgeType': 'real',
        'claire:documentCount': 1,
        'claire:entityCount': 1,
        'claire:relationCount': 0,
        'claire:acceptsAutomatic': true,
        updated: '2026-12-01T14:00:00Z',
      },
      to: [`${peerFicKb}/followers`],
    };
    const flipRes = await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', { activity: flipUpdate, signer: peerFicKb, verified_by: 'http-signature', recipient: null });
    expect(flipRes.status).toBe(200);
    expect(flipRes.json.decision).toBe('processed');
    const audit = srv.runSeeder(['inspect-audit', ficNum]);
    const peerRow = audit.remote_kbs.find((r) => r.iri === peerFicKb);
    expect(peerRow.firewall_blocked).toBe(1);
    const gapRow = audit.entities.find((e) => e.name === '갑');
    expect(gapRow.props.based_on).toEqual(['wd:Q999999']);
    expect(gapRow.props.same_as).toBeUndefined();
  });

  test('T4-04: direct contribution of a not-judged personal document is refused with worldview_unjudged, the dialog judges the worldview and contributes again (201)', async ({ browser, request }) => {
    test.setTimeout(90_000);
    // The worldview judgement uses the server provider of the account. In this harness only the admin has a provider (mock), thus the admin is the contributor.
    const modCookie = srv.manifest.accounts.mod.cookie_token;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const adminRead = srv.manifest.accounts.admin.oauth_readonly;

    const realKb = await createSharedKb(request, modCookie, 'T404 Direct Judge Real KB', 'real');
    expect(realKb.status).toBe(201);
    const realNum = realKb.json.knowledge_base.number;
    // The direct contribution button shows only for a member of the shared KB.
    await openAndJoinKb(request, modCookie, adminCookie, realNum);

    // A real document whose units the seeder makes not judged (as an extraction of an older server).
    const unjudged = await srv.stageAndSubmit(request, adminWrite, {
      title: 'T404 Buoy Calibration Note',
      text: 'Real-world oceanographic buoy calibration report for 2026.',
      payload: buildValidPayload('T404 Buoy Calibration Note', 'Real-world oceanographic buoy calibration report for 2026.', [{ name: 'Buoy Array 2026', type: 'Concept', worldview: 'real', aliases: [], observations: ['Real-world calibration note.'] }]),
    });
    expect(unjudged.submitStatus).toBe(200);
    srv.runSeeder(['unjudge-document', unjudged.documentId]);

    // GET /documents gives the statement counts of the document.
    const docsRes = await srv.cookieRequest('GET', '/documents', adminCookie);
    expect(docsRes.status).toBe(200);
    const unjudgedEntry = (docsRes.json.documents || []).find((d) => d.id === unjudged.documentId);
    expect(unjudgedEntry).toBeTruthy();
    expect(unjudgedEntry.statement_counts).toEqual({ real: 0, fictional: 0, unjudged: 1 });

    // Legacy POST /kb/{number}/contributions refuses the document with 403 worldview_unjudged.
    const blockedRes = await srv.cookieRequest('POST', `/kb/${realNum}/contributions`, adminCookie, { document: unjudged.documentId });
    expect(blockedRes.status).toBe(403);
    expect(blockedRes.json.error).toBe('worldview_unjudged');

    // Browser: the direct contribution dialog shows the statement counts and the refusal preview, then the judgement button judges the document and contributes it again.
    const ctx = await browser.newContext({ baseURL: srv.baseUrl, serviceWorkers: 'block', locale: 'ko-KR' });
    const page = await ctx.newPage();
    const errors = watchErrors(page);
    try {
      await authenticateWithCookie(page, adminCookie, `/kb/${realNum}/`, { origin: srv.origin });
      const directBtn = page.locator('[data-kb-act="direct"]').first();
      await expect(directBtn).toBeVisible({ timeout: 20_000 });
      await directBtn.click();

      const dlg = page.locator('dialog.claire-dlg[open]');
      await expect(dlg).toBeVisible();
      const row = dlg.locator(`label[data-doc-row="${unjudged.documentId}"]`);
      await expect(row).toBeVisible({ timeout: 15_000 });
      await expect(row.locator('[data-statement-count="unjudged"]')).toHaveAttribute('data-count', '1');
      await expect(row.locator('[data-statement-count="unjudged"]')).toContainText('미판정');
      const preview = row.locator(`[data-contrib-preview="${unjudged.documentId}"]`);
      await expect(preview).toHaveAttribute('data-preview-state', 'refused');
      await expect(preview).toHaveAttribute('data-preview-refusal', 'worldview_unjudged');
      await row.locator(`input[name="doc"][value="${unjudged.documentId}"]`).check();

      const submitBtn = dlg.locator('.claire-dlg-foot .claire-btn.pri');
      const blockedRespPromise = page.waitForResponse((res) => res.url().includes(`/kb/${realNum}/contributions`) && res.request().method() === 'POST');
      await submitBtn.click();
      expect((await blockedRespPromise).status()).toBe(403);

      const msgBox = dlg.locator('#claire-direct-msg');
      await expect(msgBox).toBeVisible();
      await expect(msgBox).toContainText('문서에 미판정 진술이 있습니다.');
      const judgeBtn = msgBox.locator('button[data-judge-worldview-retry="1"]');
      await expect(judgeBtn).toBeVisible();
      await expect(judgeBtn).toHaveText('세계관 판정 후 다시 기여');
      await expectNoRawKeys(page, 'dialog.claire-dlg[open]');

      const judgeRespPromise = page.waitForResponse((res) => res.url().includes(`/api/v1/kbs/personal/documents/${unjudged.documentId}/worldview-judgement`) && res.request().method() === 'POST');
      const retryContribPromise = page.waitForResponse((res) => res.url().includes(`/kb/${realNum}/contributions`) && res.request().method() === 'POST');
      await judgeBtn.click();
      expect((await judgeRespPromise).status()).toBe(200);
      expect((await retryContribPromise).status()).toBe(201);
      await expect(dlg).toBeHidden({ timeout: 15_000 });
      const toast = page.locator('.claire-toast', { hasText: '기여를 보냈습니다.' }).last();
      await expect(toast).toContainText('진술 1개가 들어갔고, 허구 진술 0개는 빠졌습니다.');
      expect(errors).toEqual([]);
    } finally {
      await ctx.close();
    }

    // The document detail has the statement counts after the judgement.
    const docDetail = await request.get(`${srv.origin}/api/v1/kbs/personal/documents/${unjudged.documentId}`, { headers: { Authorization: `Bearer ${adminRead}` } });
    expect(docDetail.status()).toBe(200);
    const docDetailJson = await docDetail.json();
    expect(docDetailJson.statement_counts).toEqual({ real: 1, fictional: 0, unjudged: 0 });

    const pkbAfter = await (await request.get(`${srv.origin}/api/v1/kbs/personal`, { headers: { Authorization: `Bearer ${adminRead}` } })).json();
    expect(pkbAfter.knowledge_base.effective_knowledge_type ?? null).toBeNull();
  });

  test('T4-05: Stage 3 themes displays top-level principles card, core top_entities in list & detail, and deletes theme via #adm-th-delete dialog', async ({ browser, request }) => {
    test.setTimeout(90_000);
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const adminWrite = srv.manifest.accounts.admin.oauth_write;

    // Seed an active shared KB with 5 visible docs and distinct entities so theme judgement produces a theme with populated top_entities even when run standalone.
    const acousticsKb = await createSharedKb(request, adminCookie, 'T405 Ocean Acoustics KB', 'real');
    expect(acousticsKb.status).toBe(201);
    const acousticsNum = acousticsKb.json.knowledge_base.number;
    for (let i = 1; i <= 5; i += 1) {
      const doc = await srv.stageAndSubmit(request, adminWrite, {
        title: `Ocean Acoustics Log ${i}`,
        text: `Oceanographic acoustics run ${i} tracking Hydrophone Array and Sonar Beacon near Abyssal Trench.`,
        payload: buildValidPayload(`Ocean Acoustics Log ${i}`, `Oceanographic acoustics run ${i} tracking Hydrophone Array and Sonar Beacon near Abyssal Trench.`, [
          { name: 'Hydrophone Array', type: 'Tool', worldview: 'real', aliases: [], observations: [`Hydrophone calibration ${i}.`] },
          { name: 'Sonar Beacon', type: 'Tool', worldview: 'real', aliases: [], observations: [`Sonar telemetry ${i}.`] },
          { name: 'Abyssal Trench', type: 'Concept', worldview: 'real', aliases: [], observations: [`Deep trench measurement ${i}.`] },
        ]),
      });
      expect(doc.submitStatus).toBe(200);
      expect((await request.post(`${srv.origin}/api/v1/kbs/${acousticsNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' }, data: { document_id: doc.documentId } })).status()).toBe(201);
    }

    expect((await srv.cookieRequest('POST', '/api/admin/themes/judge', adminCookie, {})).status).toBe(200);
    const themesRes = await srv.cookieRequest('GET', '/api/admin/themes', adminCookie);
    expect(themesRes.status).toBe(200);
    const judgedTheme = (themesRes.json.themes || []).find((th) => Array.isArray(th.top_entities) && th.top_entities.includes('Hydrophone Array'));
    expect(judgedTheme).toBeTruthy();

    const ctx = await browser.newContext({ baseURL: srv.baseUrl, serviceWorkers: 'block', locale: 'en-US' });
    const page = await ctx.newPage();
    const errors = watchErrors(page);
    try {
      await authenticateWithCookie(page, adminCookie, '/syndication?stage=contribute&tab=themes', { origin: srv.origin });
      await expect(page.locator('#mediate-themes-panel')).toBeVisible();

      // 1. Principles card renders as a top-level .console-subcard with zero nested cards.
      const principlesCard = page.locator('#adm-th-principles');
      await expect(principlesCard).toBeVisible({ timeout: 15_000 });
      await expect(principlesCard.locator('ol.console-theme-principles > li')).toHaveCount(4);
      expect(await page.locator('#mediate-themes-panel .console-subcard .console-subcard, #mediate-themes-panel .claire-card .claire-card').count()).toBe(0);
      await expectNoRawKeys(page, '#panel-mediate');

      // 2. Switch to adjustment tab and verify core entities in both left list preview and right detail chips.
      await page.locator('#admin-themes-tabs [role="tab"][data-tab="adj"]').click();
      const themeItem = page.locator(`[data-pick-th="${judgedTheme.number}"]`);
      await expect(themeItem).toBeVisible({ timeout: 15_000 });
      await expect(themeItem.locator('[data-theme-top-entities-preview]')).toContainText('Hydrophone Array');
      await themeItem.click();

      const topEntitiesBox = page.locator('[data-theme-top-entities]');
      await expect(topEntitiesBox).toBeVisible();
      await expect(topEntitiesBox).toContainText('Hydrophone Array');
      await expect(topEntitiesBox).toContainText('Sonar Beacon');
      expect(await topEntitiesBox.locator('.claire-tag').count()).toBeGreaterThanOrEqual(2);
      await expectNoRawKeys(page, '#panel-mediate');

      // 3. Delete theme via #adm-th-delete confirmation dialog -> DELETE 200 -> gone after reload.
      await page.locator('#adm-th-delete').click();
      const dlg = page.locator('dialog.claire-dlg[open]');
      await expect(dlg).toBeVisible();
      await expectNoRawKeys(page, 'dialog.claire-dlg[open]');

      const delRespPromise = page.waitForResponse((res) => res.url().includes(`/api/admin/themes/${judgedTheme.number}`) && res.request().method() === 'DELETE');
      await dlg.locator('.claire-dlg-foot .claire-btn.danger').click();
      expect((await delRespPromise).status()).toBe(200);
      await expect(dlg).toBeHidden({ timeout: 15_000 });
      await expect(page.locator(`[data-pick-th="${judgedTheme.number}"]`)).toHaveCount(0);

      await page.reload({ waitUntil: 'domcontentloaded' });
      await expect(page.locator('#adm-th-principles')).toBeVisible({ timeout: 15_000 });
      await page.locator('#admin-themes-tabs [role="tab"][data-tab="adj"]').click();
      await expect(page.locator('#adm-th-create')).toBeVisible({ timeout: 15_000 });
      await expect(page.locator(`[data-pick-th="${judgedTheme.number}"]`)).toHaveCount(0);
      expect(errors).toEqual([]);
    } finally {
      await ctx.close();
    }

    // Underlying shared KB remains intact after its theme is deleted.
    const kbAfter = await request.get(`${srv.origin}/api/v1/kbs/${acousticsNum}`, { headers: { Authorization: `Bearer ${adminWrite}` } });
    expect(kbAfter.status()).toBe(200);
  });
});

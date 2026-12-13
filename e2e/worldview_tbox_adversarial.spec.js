// Cross-feature & adversarial opaque-box E2E test suite (Tier 3: T3-01..T3-08).
const crypto = require('node:crypto');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { buildAdocDetail, assertExtraction422, startIsolatedServer } = require('./support/isolated_harness');

test.use({ serviceWorkers: 'block' });

let srv = null;

async function createSharedKb(_request, cookieToken, label, knowledgeType = 'real') {
  return srv.cookieRequest('POST', '/api/v1/kbs', cookieToken, { label, knowledge_type: knowledgeType, is_public: true });
}

function buildValidPayload(title, bodyText, entities = [], relations = [], extra = {}) {
  return {
    schema_version: 'agent-extract-v4',
    summary: `${title} summary for cross-feature verification.`,
    detail: buildAdocDetail(title, bodyText),
    key_claims: [`${title} states cross-feature synthetic claims.`],
    entities,
    relations,
    model: 'gemini-3.8-flash',
    ...extra,
  };
}

function spanFor(text, quote) {
  const start = text.indexOf(quote);
  if (start < 0) throw new Error(`Quote not found: ${quote}`);
  return { quote, start, end: start + quote.length };
}

// PO1 (a) (EXTRACTION_PATH_PARITY_DESIGN.md Section 11.1): the agent payload has no relation fact, confidence, or time fields, no relation or entity evidence, no observation_metadata, and no based_on. Send the payload as a dry run and as a commit. Each response must be HTTP 422 with schema_validation_error at exactly the given field locations, and must not commit.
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

// After PO1 (a), no agent payload gives relation time bounds. A WIRE_CONTEXT_V3 Offer from a remote peer gives them with the relation keys validFrom and validTo. Seed a remote peer that has a grant for the shared knowledge base kbNum.
function seedV3Peer(kbNum, knowledgeType, remoteKbId) {
  const actor = `https://peer.example/ap/actors/adv-${remoteKbId}`;
  const seeded = srv.runSeeder(['seed-remote-peer', 'peer.example', `https://peer.example/ap/kb/${remoteKbId}`, knowledgeType, actor, kbNum]);
  expect(seeded.grant_iri).toBeTruthy();
  return { actor, grantIri: seeded.grant_iri, kbNum, knowledgeType };
}

// Send one WIRE_CONTEXT_V3 Offer with one document from the peer to its shared knowledge base. The decision must be "processed".
async function offerV3Document(peer, { slug, title, text, entities, relations }) {
  const kbIri = `${srv.origin}/ap/kb/${peer.kbNum}`;
  const docIri = `https://peer.example/ap/docs/${slug}`;
  const activity = {
    '@context': ['https://www.w3.org/ns/activitystreams', 'https://w3id.org/claire-bible/ns/v3'],
    id: `https://peer.example/ap/offers/${slug}`,
    type: 'Offer',
    actor: peer.actor,
    capability: peer.grantIri,
    object: {
      type: ['Object', 'claire:Contribution'],
      attributedTo: peer.actor,
      context: kbIri,
      'claire:knowledgeType': peer.knowledgeType,
      'claire:document': {
        id: docIri,
        type: 'Article',
        name: title,
        content: `<p>${text}</p>`,
        attributedTo: peer.actor,
        'claire:root': docIri,
        'claire:contentHash': crypto.createHash('sha256').update(slug).digest('hex'),
        published: '2026-12-01T10:00:00Z',
        'claire:extraction': {
          type: ['Object', 'claire:Extraction'],
          summary: `${title} summary.`,
          'claire:keyClaims': [`${title} claim.`],
          'claire:entities': entities.map((e) => ({ aliases: [], ...e, norm_name: e.name.toLowerCase() })),
          'claire:relations': relations,
        },
      },
    },
    target: kbIri,
    to: [kbIri],
  };
  const res = await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', { activity, signer: peer.actor, verified_by: 'http-signature', recipient: kbIri });
  expect(res.status).toBe(200);
  expect(res.json.decision).toBe('processed');
}

// Wait until the shared knowledge base has a minimum of count contributions and all of them are visible.
async function waitForVisibleContributions(request, kbNum, token, count) {
  const allVisible = async () => {
    const res = await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/contributions`, { headers: { Authorization: `Bearer ${token}` } });
    if (res.status() !== 200) return false;
    const items = (await res.json()).items || [];
    return items.length >= count && items.every((c) => c.state === 'visible');
  };
  await expect.poll(allVisible, { timeout: 15_000 }).toBe(true);
}

test.describe.serial('Tier 3: Cross-Feature Combinatorial & Adversarial Invariants', () => {
  test.beforeAll(async () => {
    test.setTimeout(90_000);
    srv = await startIsolatedServer();
  });

  test.afterAll(async () => {
    if (srv) await srv.stop();
  });

  test('T3-01: personal document without a real statement + firewall projection + non-merge across real -> fictional flow (F2+F3+F4)', async ({ request }) => {
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const memberWrite = srv.manifest.accounts.member.oauth_write;
    const memberCookie = srv.manifest.accounts.member.cookie_token;
    const modWrite = srv.manifest.accounts.mod.oauth_write;
    const modCookie = srv.manifest.accounts.mod.cookie_token;

    const realKb = await createSharedKb(request, memberCookie, 'T301 Real KB', 'real');
    const ficKb = await createSharedKb(request, memberCookie, 'T301 Fic KB', 'fictional');
    const realNum = realKb.json.knowledge_base.number;
    const ficNum = ficKb.json.knowledge_base.number;

    // Seed an active fictional theme (MIN_SIGNATURE_DOCUMENTS = 5) through the public APIs.
    const ficSeedKb = await createSharedKb(request, modCookie, 'T301 Fic Theme Seed', 'fictional');
    const ficSeedNum = ficSeedKb.json.knowledge_base.number;
    for (let i = 1; i <= 5; i += 1) {
      const sDoc = await srv.stageAndSubmit(request, modWrite, {
        title: `T301 Seed ${i}`,
        text: `Fictional episode ${i} with 갑 at Crystal Tower in Eastern Fantasy.`,
        payload: buildValidPayload(`T301 Seed ${i}`, `Fictional episode ${i} with 갑 at Crystal Tower in Eastern Fantasy.`, [
          { name: '갑', type: 'Person', worldview: 'fictional', aliases: [], observations: [], fictional_observations: [`Seed episode ${i}.`] },
          { name: 'Crystal Tower', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: [`Seed tower ${i}.`] },
          { name: 'Eastern Fantasy', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: [`Seed realm ${i}.`] },
        ]),
      });
      expect(sDoc.submitStatus).toBe(200);
      expect((await request.post(`${srv.origin}/api/v1/kbs/${ficSeedNum}/contributions`, { headers: { Authorization: `Bearer ${modWrite}`, 'Content-Type': 'application/json' }, data: { document_id: sDoc.documentId } })).status()).toBe(201);
    }
    expect((await srv.cookieRequest('POST', '/api/admin/themes/judge', adminCookie, {})).status).toBe(200);

    // Submit 2 pure real documents first. The reputation does not read the documents of the personal KB (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 11), thus the level of the member is "good".
    for (let i = 1; i <= 2; i += 1) {
      const rNote = await srv.stageAndSubmit(request, memberWrite, {
        title: `T301 Real Note ${i}`,
        text: `Pure real-world baseline log ${i} for T301 Real Facility ${i}.`,
        payload: buildValidPayload(`T301 Real Note ${i}`, `Pure real-world baseline log ${i} for T301 Real Facility ${i}.`, [
          { name: `T301 Real Facility ${i}`, type: 'Org', worldview: 'real', aliases: [], observations: [`Real baseline ${i}.`] },
        ]),
      });
      expect(rNote.submitStatus).toBe(200);
    }

    const ficDoc = await srv.stageAndSubmit(request, memberWrite, {
      title: 'T301 Fictional Gap',
      text: 'Source: https://example.com/t301/gap — 갑 commands a phantom fleet near Crystal Tower in Eastern Fantasy.',
      payload: buildValidPayload('T301 Fictional Gap', '갑 commands a phantom fleet near Crystal Tower in Eastern Fantasy.', [
        { name: '갑', type: 'Person', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Fictional commander modeled on Q999999.'] },
        { name: 'Crystal Tower', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Fictional citadel.'] },
        { name: 'Eastern Fantasy', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Fictional setting.'] },
      ]),
    });
    expect(ficDoc.submitStatus).toBe(200);

    // P -> real_kb blocked (403: the projection keeps no real statement); P -> fictional_kb allowed (201).
    const blocked = await request.post(`${srv.origin}/api/v1/kbs/${realNum}/contributions`, { headers: { Authorization: `Bearer ${memberWrite}`, 'Content-Type': 'application/json' }, data: { document_id: ficDoc.documentId } });
    expect(blocked.status()).toBe(403);
    expect((await blocked.json()).error.code).toBe('worldview_no_real_statement');

    const allowed = await request.post(`${srv.origin}/api/v1/kbs/${ficNum}/contributions`, { headers: { Authorization: `Bearer ${memberWrite}`, 'Content-Type': 'application/json' }, data: { document_id: ficDoc.documentId } });
    expect(allowed.status()).toBe(201);

    // Non-member mod lacks contribute_direct on member's fictional KB (403); admin real doc enters fictional_kb (real -> fictional, 201) without merging with 갑.
    const realDoc = await srv.stageAndSubmit(request, modWrite, {
      title: 'T301 Historical Figure Bio',
      text: 'Source: https://example.com/t301/bio — Admiral Alpha lived in 1592.',
      payload: buildValidPayload('T301 Historical Figure Bio', 'Admiral Alpha lived in 1592.', [{ name: 'Admiral Alpha', type: 'Person', worldview: 'real', aliases: [], observations: ['Historical figure.'] }]),
    });
    expect(realDoc.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${ficNum}/contributions`, { headers: { Authorization: `Bearer ${modWrite}`, 'Content-Type': 'application/json' }, data: { document_id: realDoc.documentId } })).status()).toBe(403);

    const adminRealDoc = await srv.stageAndSubmit(request, adminWrite, {
      title: 'T301 Admin Verified Real Bio',
      text: 'Source: https://example.com/t301/admin-bio — Historical Commander Alpha documented.',
      payload: buildValidPayload('T301 Admin Verified Real Bio', 'Historical Commander Alpha documented.', [{ name: 'Historical Commander Alpha', type: 'Person', worldview: 'real', aliases: [], observations: ['Verified real figure.'] }]),
    });
    expect(adminRealDoc.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${ficNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' }, data: { document_id: adminRealDoc.documentId } })).status()).toBe(201);

    const ficGraph = await (await request.get(`${srv.origin}/api/v1/kbs/${ficNum}/graph`, { headers: { Authorization: `Bearer ${memberWrite}` } })).json();
    const gapEnt = ficGraph.entities.find((e) => e.name === '갑');
    const histEnt = ficGraph.entities.find((e) => e.name === 'Historical Commander Alpha');
    expect(gapEnt).toBeTruthy();
    expect(histEnt).toBeTruthy();
    expect(gapEnt.id).not.toBe(histEnt.id);
    expect(srv.runSeeder(['inspect-audit', ficNum]).entities.filter((e) => e.props.same_as !== undefined)).toEqual([]);
  });

  test('T3-02: admin override fictional -> real switches the bundle v7 effective_knowledge_type and preserves audit (F3+F5)', async ({ request }) => {
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const kb = await createSharedKb(request, adminCookie, 'T302 Override Pipeline KB', 'fictional');
    const kbNum = kb.json.knowledge_base.number;

    const ovRes = await srv.cookieRequest('POST', `/api/admin/kb/${kbNum}/worldview-override`, adminCookie, { target_worldview: 'real', reason: 'Confirmed real-world engineering dataset' });
    expect(ovRes.status).toBe(200);
    expect(ovRes.json.knowledge_base.effective_knowledge_type).toBe('real');

    const bundleRes = await request.post(`${srv.origin}/kb/${kbNum}/support/graph-bundle`, {
      headers: { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { source_channel: 'api' },
    });
    expect(bundleRes.status()).toBe(200);
    const bundleJson = await bundleRes.json();
    expect(bundleJson.bundle_version).toBe(7);
    expect(bundleJson.effective_knowledge_type).toBe('real');

    const audit = srv.runSeeder(['inspect-audit', kbNum]);
    expect(audit.kb_worldview_overrides.some((r) => r.reason === 'Confirmed real-world engineering dataset')).toBe(true);
  });

  test('T3-03: federation WIRE_CONTEXT_V3 payload stores basedOn, UTC temporal propositions, and RULE_SYMMETRY (F4+F7+F8)', async ({ request }) => {
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const ficKb = await createSharedKb(request, adminCookie, 'T303 Fed V3 Symmetry KB', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;
    const remoteActor = 'https://peer.example/ap/actors/t303';
    const peerSeed = srv.runSeeder(['seed-remote-peer', 'peer.example', 'https://peer.example/ap/kb/9303', 'fictional', remoteActor, ficNum]);

    const v3Offer = {
      '@context': ['https://www.w3.org/ns/activitystreams', 'https://w3id.org/claire-bible/ns/v3'],
      id: 'https://peer.example/ap/offers/t303-01',
      type: 'Offer',
      actor: remoteActor,
      capability: peerSeed.grant_iri,
      object: {
        type: ['Object', 'claire:Contribution'],
        attributedTo: remoteActor,
        context: `${srv.origin}/ap/kb/${ficNum}`,
        'claire:knowledgeType': 'fictional',
        'claire:document': {
          id: 'https://peer.example/ap/docs/t303-01',
          type: 'Article',
          name: 'T303 V3 Temporal Symmetry Doc',
          content: '<p>Fictional tools ToolFedA and ToolFedB integrated.</p>',
          attributedTo: remoteActor,
          'claire:root': 'https://peer.example/ap/docs/t303-01',
          'claire:contentHash': 'b'.repeat(64),
          published: '2026-12-01T10:00:00Z',
          'claire:extraction': {
            type: ['Object', 'claire:Extraction'],
            summary: 'T303 summary.',
            'claire:keyClaims': ['ToolFedA integrates_with ToolFedB.'],
            'claire:entities': [
              { name: 'ToolFedA', type: 'Tool', norm_name: 'toolfeda', aliases: [], observations: ['Fictional artifact A.'], basedOn: ['wd:Q999999'] },
              { name: 'ToolFedB', type: 'Tool', norm_name: 'toolfedb', aliases: [], observations: ['Fictional artifact B.'] },
            ],
            'claire:relations': [
              { source: 'ToolFedA', target: 'ToolFedB', type: 'integrates_with', validFrom: '2024-02-01', validTo: '2025-02-01', fact: 'Integrated in Season 2' },
            ],
          },
        },
      },
      target: `${srv.origin}/ap/kb/${ficNum}`,
      to: [`${srv.origin}/ap/kb/${ficNum}`],
    };

    const fedRes = await srv.sendFederationInternal('POST', '/internal/federation/v1/knowledge-activities', {
      activity: v3Offer,
      signer: remoteActor,
      verified_by: 'http-signature',
      recipient: `${srv.origin}/ap/kb/${ficNum}`,
    });
    expect(fedRes.status).toBe(200);
    expect(fedRes.json.decision).toBe('processed');

    await expect.poll(async () => {
      const cRes = await request.get(`${srv.origin}/api/v1/kbs/${ficNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}` } });
      if (cRes.status() !== 200) return false;
      const items = (await cRes.json()).items || [];
      return items.length >= 1 && items.every((c) => c.state === 'visible');
    }, { timeout: 15_000 }).toBe(true);

    const audit = srv.runSeeder(['inspect-audit', ficNum]);
    const entA = audit.entities.find((e) => e.name === 'ToolFedA');
    const entB = audit.entities.find((e) => e.name === 'ToolFedB');
    expect(entA.props.based_on).toEqual(['wd:Q999999']);
    expect(entA.props.same_as).toBeUndefined();
    const assertedProp = audit.propositions.find((p) => p.subject_entity_id === entA.id && p.object_entity_id === entB.id && p.origin === 'asserted');
    expect(assertedProp.valid_from).toBe('2024-02-01T00:00:00Z');
    expect(assertedProp.valid_to).toBe('2025-02-01T00:00:00Z');
    expect(assertedProp.literal_text).toBe('Integrated in Season 2');
    const symProp = audit.propositions.find((p) => p.subject_entity_id === entB.id && p.object_entity_id === entA.id && p.rule_id === 'RULE_SYMMETRY');
    expect(symProp).toBeTruthy();
  });

  test('T3-04: Concept+Tool compatible refinement combined with implements->uses cycle aborts atomically with 422 tbox_cycle_detected (F6+F7)', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const baseDoc = await srv.stageAndSubmit(request, token, {
      title: 'T304 Uses Base',
      text: 'RefineCore uses ProtocolSpec.',
      payload: buildValidPayload(
        'T304 Uses Base',
        'RefineCore uses ProtocolSpec.',
        [
          { name: 'RefineCore', type: 'Concept', worldview: 'real', aliases: [], observations: ['Initially Concept.'] },
          { name: 'ProtocolSpec', type: 'Framework', worldview: 'real', aliases: [], observations: ['Framework spec.'] },
        ],
        [{ source: 'RefineCore', target: 'ProtocolSpec', type: 'uses', worldview: 'real' }],
      ),
    });
    expect(baseDoc.submitStatus).toBe(200);

    const staged = await srv.stageClaimRead(request, token, { title: 'T304 Refine Plus Cycle', text: 'ProtocolSpec implements RefineCore.' });
    const badRes = await srv.submitExtraction(request, token, {
      documentId: staged.documentId,
      claimToken: staged.claimJson.claim_token,
      expectedContentHash: staged.claimJson.expected_content_hash,
      payload: buildValidPayload(
        'T304 Refine Plus Cycle',
        'ProtocolSpec implements RefineCore.',
        [
          { name: 'RefineCore', type: 'Tool', worldview: 'real', aliases: [], observations: ['Refined to Tool.'] },
          { name: 'ProtocolSpec', type: 'Framework', worldview: 'real', aliases: [], observations: ['Framework spec.'] },
        ],
        [{ source: 'ProtocolSpec', target: 'RefineCore', type: 'implements', worldview: 'real' }],
      ),
    });
    assertExtraction422(badRes, ['tbox_cycle_detected']);

    const audit = srv.runSeeder(['inspect-audit', 'personal']);
    const protoEnt = audit.entities.find((e) => e.name === 'ProtocolSpec');
    const coreEnt = audit.entities.find((e) => e.name === 'RefineCore');
    expect(audit.relations.some((r) => r.source_id === protoEnt.id && r.target_id === coreEnt.id && r.type === 'implements')).toBe(false);
  });

  test('T3-05: fictional KB provisional edge dashes=true vs asserted dashes=false; the agent payload refuses observation_metadata, relation time bounds, and evidence (F5+F6+F8, PO1 (a))', async ({ request }) => {
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const ficKb = await createSharedKb(request, adminCookie, 'T305 Provisional Dashes KB', 'fictional');
    const ficNum = ficKb.json.knowledge_base.number;

    const bodyText = 'StarBlade is linked to StarForge and StarBlade uses StarAlloy.';
    const entities = [
      { name: 'StarBlade', type: 'Tool', worldview: 'fictional', aliases: [], observations: ['Mythic weapon forged in StarForge.'] },
      { name: 'StarForge', type: 'Concept', worldview: 'fictional', aliases: [], observations: ['Celestial forge.'] },
      { name: 'StarAlloy', type: 'Concept', worldview: 'fictional', aliases: [], observations: ['Rare alloy.'] },
    ];
    const relations = [
      { source: 'StarBlade', target: 'StarForge', type: 'related_to', worldview: 'fictional', proposed_type: 'mystic_bond' },
      { source: 'StarBlade', target: 'StarAlloy', type: 'uses', worldview: 'fictional' },
    ];
    const staged = await srv.stageClaimRead(request, adminWrite, { title: 'T305 Provisional Doc', text: bodyText });

    // PO1 (a): the agent payload has no observation_metadata, no relation time bounds, and no relation evidence.
    const entitiesWithRemovedFields = [{ ...entities[0], observation_metadata: [{ text: 'Mythic weapon forged in StarForge.', valid_from: '2024-01-01', evidence: [spanFor(bodyText, 'StarBlade is linked to StarForge')] }] }, entities[1], entities[2]];
    const relationsWithRemovedFields = [
      { ...relations[0], valid_from: '2024-01-01', valid_to: '2025-01-01', evidence: [spanFor(bodyText, 'StarBlade is linked to StarForge')] },
      { ...relations[1], valid_from: '2024-01-01', evidence: [spanFor(bodyText, 'StarBlade uses StarAlloy')] },
    ];
    const removedFields = ['entities.0.observation_metadata', 'relations.0.evidence', 'relations.0.valid_from', 'relations.0.valid_to', 'relations.1.evidence', 'relations.1.valid_from'];
    await expectRemovedFieldsRefused(request, adminWrite, staged, buildValidPayload('T305 Provisional Doc', bodyText, entitiesWithRemovedFields, relationsWithRemovedFields), removedFields);
    expect(srv.runSeeder(['inspect-audit', 'personal']).entities.some((e) => e.name === 'StarBlade')).toBe(false);

    // The same document without the removed fields commits.
    const doc = await srv.submitExtraction(request, adminWrite, { documentId: staged.documentId, claimToken: staged.claimJson.claim_token, expectedContentHash: staged.claimJson.expected_content_hash, payload: buildValidPayload('T305 Provisional Doc', bodyText, entities, relations) });
    expect(doc.status).toBe(200);
    expect(doc.json.committed).toBe(true);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${ficNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' }, data: { document_id: staged.documentId } })).status()).toBe(201);

    const legacyGraph = (await srv.cookieRequest('GET', `/kb/${ficNum}/graph`, adminCookie)).json;
    const bladeNode = legacyGraph.nodes.find((n) => n.label === 'StarBlade');
    const forgeNode = legacyGraph.nodes.find((n) => n.label === 'StarForge');
    const alloyNode = legacyGraph.nodes.find((n) => n.label === 'StarAlloy');
    expect(bladeNode).toBeTruthy();
    expect(forgeNode).toBeTruthy();
    expect(alloyNode).toBeTruthy();
    const provEdge = legacyGraph.edges.find((e) => e.from === bladeNode.id && e.to === forgeNode.id && e.label === 'related_to');
    const solidEdge = legacyGraph.edges.find((e) => e.from === bladeNode.id && e.to === alloyNode.id && e.label === 'uses');
    expect(provEdge).toBeTruthy();
    expect(provEdge.dashes).toBe(true);
    expect(solidEdge).toBeTruthy();
    expect(solidEdge.dashes).toBe(false);

    const detail = await (await request.get(`${srv.origin}/api/v1/kbs/${ficNum}/entities/${bladeNode.id}`, { headers: { Authorization: `Bearer ${adminWrite}` } })).json();
    const obsProp = (detail.propositions || []).find((p) => (p.literal_text || '').includes('Mythic weapon forged in StarForge.'));
    expect(obsProp).toBeTruthy();
    expect(Array.isArray(obsProp.evidence) && obsProp.evidence.length > 0).toBe(true);
  });

  test('T3-06: auto-contribution dry-run and MCP contrib_candidates offer no real target for a document without a real statement, and fictional research guard holds (F2+F3+F5)', async ({ request }) => {
    const memberWrite = srv.manifest.accounts.member.oauth_write;
    const memberCookie = srv.manifest.accounts.member.cookie_token;
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;

    const realKb = await createSharedKb(request, adminCookie, 'T306 Real Target KB', 'real');
    const ficKb = await createSharedKb(request, adminCookie, 'T306 Fic Target KB', 'fictional');
    const realNum = realKb.json.knowledge_base.number;
    const ficNum = ficKb.json.knowledge_base.number;

    const ficDoc = await srv.stageAndSubmit(request, memberWrite, {
      title: 'T306 Fictional Doc',
      text: 'Fictional dragon chronicle in T306.',
      payload: buildValidPayload('T306 Fictional Doc', 'Fictional dragon chronicle in T306.', [{ name: 'T306Dragon', type: 'Concept', worldview: 'fictional', aliases: [], observations: [], fictional_observations: ['Fictional dragon.'] }]),
    });
    expect(ficDoc.submitStatus).toBe(200);

    // MCP contrib_candidates lists each active shared KB as a target. The real target offers the fictional document only with a refusal of the firewall.
    const candRes = await srv.mcpToolCall(memberWrite, 'contrib_candidates', { kb: 'personal' });
    expect(candRes.status).toBe(200);
    const realCandidates = (candRes.parsed.targets || []).filter((t) => String(t.kb) === String(realNum)).flatMap((t) => t.documents || []);
    expect(realCandidates.filter((d) => d.document === ficDoc.documentId && !d.refusal)).toEqual([]);

    // Auto-rule dry-run never sends the document without a real statement to a real shared KB.
    const dryRunRes = await srv.cookieRequest('POST', '/api/auto-rule/dry-run', memberCookie, { state: 'active', memberships: true, mutual: false, include_uploads: false, themes: [] });
    expect(dryRunRes.status).toBe(200);
    const dryJson = dryRunRes.json;
    const realTargets = (dryJson.targets || []).filter((t) => t.knowledge_base === realNum && (t.documents || []).length > 0);
    expect(realTargets).toEqual([]);

    // Fictional research fails closed on unaligned web grounding.
    const anchorDoc = await srv.stageAndSubmit(request, adminWrite, {
      title: 'T306 Fic Anchor',
      text: 'Anchor lore in T306 fictional KB.',
      payload: buildValidPayload('T306 Fic Anchor', 'Anchor lore in T306 fictional KB.', [{ name: 'T306Anchor', type: 'Concept', worldview: 'fictional', aliases: [], observations: ['Anchor.'] }]),
    });
    expect(anchorDoc.submitStatus).toBe(200);
    const contribRes = await request.post(`${srv.origin}/api/v1/kbs/${ficNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' }, data: { document_id: anchorDoc.documentId } });
    expect(contribRes.status()).toBe(201);
    const contrib = await contribRes.json();

    const researchRes = await request.post(`${srv.origin}/kb/${ficNum}/research`, {
      headers: { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { query: 'T306Anchor lore', doc_id: contrib.contribution.document_id },
    });
    expect(researchRes.status()).toBe(200);
    const lines = (await researchRes.text()).trim().split('\n').filter(Boolean).map((l) => JSON.parse(l));
    const lastLine = lines[lines.length - 1];
    expect(lastLine.done).toBe(true);
    const report = lastLine.result ?? lastLine;
    expect(report.added).toBe(false);
    expect(report.verdict).toBe('held_fictional_web_grounding');
  });

  test('T3-07: transitive closure with temporal bounds surfaced cleanly via tbox-reconcile, graph/path?as_of, and dashes=true (F6+F7+F8)', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const kb = await createSharedKb(request, adminCookie, 'T307 Transitive Temporal KB', 'real');
    const kbNum = kb.json.knowledge_base.number;

    // PO1 (a): no agent payload gives relation time bounds or a relation confidence. A WIRE_CONTEXT_V3 Offer gives the time bounds; each relation then has confidence 1.0.
    const peer = seedV3Peer(kbNum, 'real', 9307);
    const offer = {
      slug: 't3-07',
      title: 'T307 Chain Doc',
      text: 'T307A part_of T307B and T307B part_of T307C.',
      entities: [
        { name: 'T307A', type: 'Repo', aliases: [], observations: ['Repo A.'] },
        { name: 'T307B', type: 'Framework', aliases: [], observations: ['Framework B.'] },
        { name: 'T307C', type: 'Tool', aliases: [], observations: ['Tool C.'] },
      ],
      relations: [
        { source: 'T307A', target: 'T307B', type: 'part_of', validFrom: '2024-01-01', validTo: '2025-01-01' },
        { source: 'T307B', target: 'T307C', type: 'part_of', validFrom: '2024-06-01', validTo: '2025-06-01' },
      ],
    };
    await offerV3Document(peer, offer);
    await waitForVisibleContributions(request, kbNum, token, 1);

    expect(srv.runCli(['tbox-reconcile', '--kb', kbNum, '--apply', '--json']).status).toBe(0);

    const graph = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph`, { headers: { Authorization: `Bearer ${token}` } })).json();
    const idA = graph.entities.find((e) => e.name === 'T307A').id;
    const idC = graph.entities.find((e) => e.name === 'T307C').id;
    const transEdge = graph.relations.find((r) => r.source_id === idA && r.target_id === idC && r.rule_id === 'RULE_TRANSITIVE_2HOP');
    expect(transEdge).toBeTruthy();
    expect(transEdge.inferred).toBe(true);
    // The 2-hop edge holds in the intersection [max(2024-01-01, 2024-06-01), min(2025-01-01, 2025-06-01)) of the two intervals.
    expect(transEdge.valid_from).toBe('2024-06-01T00:00:00Z');
    expect(transEdge.valid_to).toBe('2025-01-01T00:00:00Z');
    // compute_transitive_decay gives round(min(1.0, 1.0) * 0.85 ** (2 - 1), 4) = 0.85.
    const transProp = srv.runSeeder(['inspect-audit', kbNum]).propositions.find((p) => p.subject_entity_id === idA && p.object_entity_id === idC && p.rule_id === 'RULE_TRANSITIVE_2HOP');
    expect(transProp.confidence).toBeCloseTo(0.85, 4);

    const pathRes = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph/path?from_entity_id=${idA}&to_entity_id=${idC}&as_of=2024-07-01T00:00:00Z&include_inferred=true`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(pathRes.found).toBe(true);

    const legacyGraph = await (await request.get(`${srv.origin}/kb/${kbNum}/graph`, { headers: { Cookie: `claire_session=${adminCookie}` } })).json();
    expect(legacyGraph.edges.some((e) => e.from === idA && e.to === idC && e.dashes === true)).toBe(true);
  });

  test('T3-08: v5 bundle export + entity upsert + re-import preserves propositions, evidence, and effective_knowledge_type (F3+F8)', async ({ request }) => {
    const adminWrite = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const kb = await createSharedKb(request, adminCookie, 'T308 Bundle Upsert Safety', 'fictional');
    const kbNum = kb.json.knowledge_base.number;

    const text = 'Hero308 wields Relic308.';
    const doc = await srv.stageAndSubmit(request, adminWrite, {
      title: 'T308 Relic Doc',
      text,
      payload: buildValidPayload(
        'T308 Relic Doc',
        text,
        [
          { name: 'Hero308', type: 'Person', worldview: 'fictional', aliases: [], observations: ['Hero308 observation.'] },
          { name: 'Relic308', type: 'Concept', worldview: 'fictional', aliases: [], observations: ['Relic308 observation.'] },
        ],
        [{ source: 'Hero308', target: 'Relic308', type: 'uses', worldview: 'fictional' }],
      ),
    });
    expect(doc.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${kbNum}/contributions`, { headers: { Authorization: `Bearer ${adminWrite}`, 'Content-Type': 'application/json' }, data: { document_id: doc.documentId } })).status()).toBe(201);

    const bundlePath = path.join(srv.tmpDir, 't308-export.tar.zst');
    expect(srv.runCli(['export-graph', '-t', kbNum, '-o', bundlePath, '--json']).status).toBe(0);

    const beforeAudit = srv.runSeeder(['inspect-audit', kbNum]);
    const hero = beforeAudit.entities.find((e) => e.name === 'Hero308');
    const beforePropCount = beforeAudit.propositions.filter((p) => p.subject_entity_id === hero.id).length;
    expect(beforePropCount).toBeGreaterThanOrEqual(2);

    // Upsert entity alias and re-import bundle: ON CONFLICT DO UPDATE preserves propositions and evidence.
    srv.runSeeder(['upsert-entity-and-restage', kbNum, hero.id, 'Hero308Alias', beforeAudit.proposition_evidence[0].document_id, text]);
    expect(srv.runCli(['import-graph', bundlePath, '-t', kbNum, '--json']).status).toBe(0);

    const afterAudit = srv.runSeeder(['inspect-audit', kbNum]);
    expect(afterAudit.propositions.filter((p) => p.subject_entity_id === hero.id).length).toBeGreaterThanOrEqual(beforePropCount);
    expect(afterAudit.proposition_evidence.every((ev) => ev.document_id !== null)).toBe(true);

    const dlBundleRes = await request.post(`${srv.origin}/kb/${kbNum}/support/graph-bundle`, {
      headers: { Cookie: `claire_session=${adminCookie}`, Origin: srv.origin, 'Content-Type': 'application/json' },
      data: { source_channel: 'api' },
    });
    expect((await dlBundleRes.json()).effective_knowledge_type).toBe('fictional');
  });
});

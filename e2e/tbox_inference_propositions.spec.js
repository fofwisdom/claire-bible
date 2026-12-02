// Phase 2 opaque-box E2E test suite: Declarative TBox, Deterministic Rule Inference, Proposition Provenance, and Temporal Validity (F6-F8, Tiers 1, 2, and 4).
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, expectNoRawKeys, watchErrors } = require('./support/console_pages');
const { buildAdocDetail, assertExtraction422, startIsolatedServer } = require('./support/isolated_harness');

test.use({ serviceWorkers: 'block' });

let srv = null;

async function createSharedKb(_request, cookieToken, label, knowledgeType = 'real') {
  return srv.cookieRequest('POST', '/api/v1/kbs', cookieToken, { label, knowledge_type: knowledgeType, is_public: true });
}

function buildValidPayload(title, bodyText, entities = [], relations = [], extra = {}) {
  return {
    schema_version: 'agent-extract-v1',
    summary: `${title} summary describing synthetic TBox entities and relations.`,
    detail: buildAdocDetail(title, bodyText),
    key_claims: [`${title} states deterministic TBox facts.`],
    entities,
    relations,
    model: 'gemini-3.8-flash',
    ...extra,
  };
}

function spanFor(text, quote) {
  const start = text.indexOf(quote);
  if (start < 0) throw new Error(`Quote not found in text: ${quote}`);
  return { quote, start, end: start + quote.length };
}

test.describe.serial('Phase 2: Declarative TBox, Rule Inference, and Proposition Metadata', () => {
  test.beforeAll(async () => {
    test.setTimeout(90_000);
    srv = await startIsolatedServer();
  });

  test.afterAll(async () => {
    if (srv) await srv.stop();
  });

  // ── Tier 1: Feature Coverage (F6-F8) ──────────────────────────────────────

  test('T1-F6-01: GET /api/v1/extraction/spec exposes classes, class_hierarchy, relation_axioms, and tbox_version', async ({ request }) => {
    const res = await request.get(`${srv.origin}/api/v1/extraction/spec`);
    expect(res.status()).toBe(200);
    const spec = await res.json();
    expect(spec.ontology.tbox_version).toBeTruthy();
    expect(spec.ontology.classes).toBeTruthy();
    expect(spec.ontology.class_hierarchy).toBeTruthy();
    expect(spec.ontology.relation_axioms).toBeTruthy();
    expect(spec.ontology.relation_axioms.integrates_with.materialize_symmetry).toBe(true);
    expect(spec.ontology.relation_axioms.related_to.materialize_symmetry).toBe(false);
    expect(spec.ontology.relation_axioms.authored_by).toHaveProperty('exclusive_temporal');
  });

  test('T1-F6-02: subClassOf domain/range validation accepts Tool authored_by Person and Repo implements Paper', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const text = 'AlphaCLI was authored_by Dev, while CoreRepo implements SpecPaper.';
    const res = await srv.stageAndSubmit(request, token, {
      title: 'TBox Subclass Validation',
      text,
      payload: buildValidPayload(
        'TBox Subclass Validation',
        text,
        [
          { name: 'AlphaCLI', type: 'Tool', aliases: [], observations: ['CLI tool.'] },
          { name: 'Dev', type: 'Person', aliases: [], observations: ['Author.'] },
          { name: 'CoreRepo', type: 'Repo', aliases: [], observations: ['Code repository.'] },
          { name: 'SpecPaper', type: 'Paper', aliases: [], observations: ['Design specification.'] },
        ],
        [
          { source: 'AlphaCLI', target: 'Dev', type: 'authored_by' },
          { source: 'CoreRepo', target: 'SpecPaper', type: 'implements' },
        ],
      ),
    });
    expect(res.submitStatus).toBe(200);
    expect(res.json.committed).toBe(true);
  });

  test('T1-F6-03: generic Concept + specific Tool on same norm_name refines entity type to Tool with rollback prev_type', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const d1 = await srv.stageAndSubmit(request, token, {
      title: 'BetaEngine Concept Pass',
      text: 'BetaEngine is an abstract computing concept.',
      payload: buildValidPayload('BetaEngine Concept Pass', 'BetaEngine is an abstract computing concept.', [{ name: 'BetaEngine', type: 'Concept', aliases: [], observations: ['Computing concept.'] }]),
    });
    expect(d1.submitStatus).toBe(200);

    const d2 = await srv.stageAndSubmit(request, token, {
      title: 'BetaEngine Tool Pass',
      text: 'BetaEngine runs as a command line tool.',
      payload: buildValidPayload('BetaEngine Tool Pass', 'BetaEngine runs as a command line tool.', [{ name: 'BetaEngine', type: 'Tool', aliases: [], observations: ['Command line tool.'] }]),
    });
    expect(d2.submitStatus).toBe(200);

    const audit = srv.runSeeder(['inspect-audit', 'personal']);
    const refined = audit.entities.filter((e) => e.name === 'BetaEngine');
    expect(refined.length).toBe(1);
    expect(refined[0].type).toBe('Tool');

    const decRes = await request.get(`${srv.origin}/resolution/decisions`, { headers: { Cookie: `claire_session=${srv.manifest.accounts.admin.cookie_token}` } });
    expect(decRes.status()).toBe(200);
    const decJson = await decRes.json();
    const matchDec = (decJson.decisions || decJson.items || []).find((d) => d.document_id === d2.documentId && d.entity === 'BetaEngine' && d.decision === 'MERGE');
    expect(matchDec).toBeTruthy();
    expect(matchDec.target_entity_id).toBe(refined[0].id);
    expect(matchDec.rollback_payload).toBeTruthy();
    expect(matchDec.rollback_payload.prev_type).toBe('Concept');
  });

  test('T1-F6-04: valid provisional proposed_type on entity and relation commits with provisional=1 bypassing domain/range rejection', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const text = 'RuneBlade is enchanted_by Archmage.';
    const res = await srv.stageAndSubmit(request, token, {
      title: 'Provisional Type Test',
      text,
      payload: buildValidPayload(
        'Provisional Type Test',
        text,
        [
          { name: 'RuneBlade', type: 'Concept', proposed_type: 'magic_artifact', aliases: [], observations: ['Mystic artifact.'] },
          { name: 'Archmage', type: 'Person', aliases: [], observations: ['Spellcaster.'] },
        ],
        [{ source: 'RuneBlade', target: 'Archmage', type: 'related_to', proposed_type: 'enchanted_by' }],
      ),
    });
    expect(res.submitStatus).toBe(200);
    expect(res.json.committed).toBe(true);
    const audit = srv.runSeeder(['inspect-audit', 'personal']);
    const ent = audit.entities.find((e) => e.name === 'RuneBlade');
    expect(ent).toBeTruthy();
    expect(ent.provisional).toBe(1);
  });

  test('T1-F6-05: disjoint_with (Person vs Tool) prevents auto-merge on identical norm_name Mercury', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const d1 = await srv.stageAndSubmit(request, token, {
      title: 'Mercury Person',
      text: 'Mercury is a researcher.',
      payload: buildValidPayload('Mercury Person', 'Mercury is a researcher.', [{ name: 'Mercury', type: 'Person', aliases: [], observations: ['Lead researcher.'] }]),
    });
    const d2 = await srv.stageAndSubmit(request, token, {
      title: 'Mercury Tool',
      text: 'Mercury is a build compiler tool.',
      payload: buildValidPayload('Mercury Tool', 'Mercury is a build compiler tool.', [{ name: 'Mercury', type: 'Tool', aliases: [], observations: ['Build compiler tool.'] }]),
    });
    expect(d1.submitStatus).toBe(200);
    expect(d2.submitStatus).toBe(200);
    const audit = srv.runSeeder(['inspect-audit', 'personal']);
    const mercuryPerson = audit.entities.find((e) => e.name === 'Mercury' && e.type === 'Person');
    const mercuryTool = audit.entities.find((e) => e.name === 'Mercury' && e.type === 'Tool');
    expect(mercuryPerson).toBeTruthy();
    expect(mercuryTool).toBeTruthy();
    expect(mercuryPerson.id).not.toBe(mercuryTool.id);
  });

  test('T1-F7-01: RULE_SYMMETRY materializes reciprocal integrates_with edge with origin=rule_inferred, rule_id=RULE_SYMMETRY, and dashes=true', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const kb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Symmetry Graph KB', 'real');
    const kbNum = kb.json.knowledge_base.number;

    const text = 'SymA integrates_with SymB.';
    const doc = await srv.stageAndSubmit(request, token, {
      title: 'Symmetry Integration Doc',
      text,
      payload: buildValidPayload(
        'Symmetry Integration Doc',
        text,
        [
          { name: 'SymA', type: 'Tool', aliases: [], observations: ['Tool SymA.'] },
          { name: 'SymB', type: 'Tool', aliases: [], observations: ['Tool SymB.'] },
        ],
        [{ source: 'SymA', target: 'SymB', type: 'integrates_with', confidence: 0.9 }],
      ),
    });
    expect(doc.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${kbNum}/contributions`, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { document_id: doc.documentId } })).status()).toBe(201);

    const graphRes = await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph`, { headers: { Authorization: `Bearer ${token}` } });
    expect(graphRes.status()).toBe(200);
    const graphJson = await graphRes.json();
    const entA = graphJson.entities.find((e) => e.name === 'SymA');
    const entB = graphJson.entities.find((e) => e.name === 'SymB');
    const inferredEdge = graphJson.relations.find((r) => r.source_id === entB.id && r.target_id === entA.id && r.type === 'integrates_with');
    expect(inferredEdge).toBeTruthy();
    expect(inferredEdge.origin).toBe('rule_inferred');
    expect(inferredEdge.rule_id).toBe('RULE_SYMMETRY');
    expect(inferredEdge.inferred).toBe(true);

    const legacyGraph = await (await request.get(`${srv.origin}/kb/${kbNum}/graph`, { headers: { Cookie: `claire_session=${srv.manifest.accounts.admin.cookie_token}` } })).json();
    const legacyInferred = (legacyGraph.edges || []).find((e) => e.from === entB.id && e.to === entA.id);
    expect(legacyInferred).toBeTruthy();
    expect(legacyInferred.dashes).toBe(true);
  });

  test('T1-F7-02: claire tbox-reconcile --apply materializes 2-hop RULE_TRANSITIVE_2HOP with 0.85 confidence decay', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const kb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Transitive Reconcile KB', 'real');
    const kbNum = kb.json.knowledge_base.number;
    const seeded = srv.runSeeder(['seed-legacy-contradiction', kbNum, 'transitive_chain']);

    const cliRes = srv.runCli(['tbox-reconcile', '--kb', kbNum, '--apply', '--json']);
    expect(cliRes.status).toBe(0);

    const graphJson = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph`, { headers: { Authorization: `Bearer ${token}` } })).json();
    const transEdge = graphJson.relations.find((r) => r.source_id === seeded.entity_ids.x && r.target_id === seeded.entity_ids.z && r.type === 'part_of');
    expect(transEdge).toBeTruthy();
    expect(transEdge.origin).toBe('rule_inferred');
    expect(transEdge.rule_id).toBe('RULE_TRANSITIVE_2HOP');
    expect(transEdge.inferred).toBe(true);

    const audit = srv.runSeeder(['inspect-audit', kbNum]);
    const transProp = audit.propositions.find((p) => p.subject_entity_id === seeded.entity_ids.x && p.object_entity_id === seeded.entity_ids.z && p.rule_id === 'RULE_TRANSITIVE_2HOP');
    expect(transProp).toBeTruthy();
    expect(transProp.confidence).toBeCloseTo(0.68, 4);
  });

  test('T1-F7-03: mutual cites relations commit cleanly because cites.acyclic is false', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const text = 'Paper1 cites Paper2, and Paper2 also cites Paper1.';
    const res = await srv.stageAndSubmit(request, token, {
      title: 'Mutual Citations Doc',
      text,
      payload: buildValidPayload(
        'Mutual Citations Doc',
        text,
        [
          { name: 'Paper1', type: 'Paper', aliases: [], observations: ['First paper.'] },
          { name: 'Paper2', type: 'Paper', aliases: [], observations: ['Second paper.'] },
        ],
        [
          { source: 'Paper1', target: 'Paper2', type: 'cites' },
          { source: 'Paper2', target: 'Paper1', type: 'cites' },
        ],
      ),
    });
    expect(res.submitStatus).toBe(200);
    expect(res.json.committed).toBe(true);
  });

  test('T1-F7-04: neighbors and graph/path respect include_inferred=false and directed=true vs directed=false', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const kb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Query Filter Graph KB', 'real');
    const kbNum = kb.json.knowledge_base.number;

    const text = 'DirSrc integrates_with DirMid, and DirLeaf related_to DirMid.';
    const doc = await srv.stageAndSubmit(request, token, {
      title: 'Directed Filter Doc',
      text,
      payload: buildValidPayload(
        'Directed Filter Doc',
        text,
        [
          { name: 'DirSrc', type: 'Tool', aliases: [], observations: ['Source tool.'] },
          { name: 'DirMid', type: 'Tool', aliases: [], observations: ['Middle tool.'] },
          { name: 'DirLeaf', type: 'Concept', aliases: [], observations: ['Leaf concept.'] },
        ],
        [
          { source: 'DirSrc', target: 'DirMid', type: 'integrates_with' },
          { source: 'DirLeaf', target: 'DirMid', type: 'related_to' },
        ],
      ),
    });
    expect(doc.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${kbNum}/contributions`, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { document_id: doc.documentId } })).status()).toBe(201);

    const graph = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph`, { headers: { Authorization: `Bearer ${token}` } })).json();
    const idSrc = graph.entities.find((e) => e.name === 'DirSrc').id;
    const idMid = graph.entities.find((e) => e.name === 'DirMid').id;
    const idLeaf = graph.entities.find((e) => e.name === 'DirLeaf').id;

    // include_inferred=false omits RULE_SYMMETRY (DirMid -> DirSrc) when directed=true.
    const noInfDir = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/entities/${idMid}/neighbors?directed=true&include_inferred=false`, { headers: { Authorization: `Bearer ${token}` } })).json();
    const outFromMid = noInfDir.items.flatMap((it) => it.via.filter((v) => v.direction === 'out' && v.relation === 'integrates_with'));
    expect(outFromMid).toEqual([]);

    // directed=true omits DirMid -> DirLeaf (since edge is DirLeaf -> DirMid via related_to with materialize_symmetry=false).
    const pathDirected = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph/path?from_entity_id=${idMid}&to_entity_id=${idLeaf}&directed=true`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(pathDirected.found).toBe(false);

    const pathUndirected = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph/path?from_entity_id=${idSrc}&to_entity_id=${idLeaf}&directed=false&include_inferred=true`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(pathUndirected.found).toBe(true);
  });

  test('T1-F7-05: tbox-reconcile preserves disjoint relation rows (part_of vs competes_with) and tags shared contradiction_group_id', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const kb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Contradiction Tagging KB', 'real');
    const kbNum = kb.json.knowledge_base.number;
    const seeded = srv.runSeeder(['seed-legacy-contradiction', kbNum, 'disjoint_relations']);

    const cliRes = srv.runCli(['tbox-reconcile', '--kb', kbNum, '--apply', '--json']);
    expect(cliRes.status).toBe(0);

    const graphJson = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph`, { headers: { Authorization: `Bearer ${token}` } })).json();
    const rPart = graphJson.relations.find((r) => r.source_id === seeded.entity_ids.m && r.target_id === seeded.entity_ids.n && r.type === 'part_of');
    const rComp = graphJson.relations.find((r) => r.source_id === seeded.entity_ids.m && r.target_id === seeded.entity_ids.n && r.type === 'competes_with');
    expect(rPart).toBeTruthy();
    expect(rComp).toBeTruthy();
    expect(rPart.contradiction_group_id).toBeTruthy();
    expect(rComp.contradiction_group_id).toBe(rPart.contradiction_group_id);
  });

  test('T1-F8-01: extract_submit persists UTC temporal bounds, fact, recorded_at, and proposition_evidence spans', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const text = 'ToolProv was maintained by MaintainerBob during 2024 in synthetic tests.';
    const quote = 'ToolProv was maintained by MaintainerBob during 2024';
    const span = spanFor(text, quote);

    const res = await srv.stageAndSubmit(request, token, {
      title: 'Proposition Evidence Span Doc',
      text,
      payload: buildValidPayload(
        'Proposition Evidence Span Doc',
        text,
        [
          { name: 'ToolProv', type: 'Tool', aliases: [], observations: ['Provenance test tool.'] },
          { name: 'MaintainerBob', type: 'Person', aliases: [], observations: ['Synthetic maintainer.'] },
        ],
        [{ source: 'ToolProv', target: 'MaintainerBob', type: 'authored_by', fact: 'Maintained v1', valid_from: '2024-01-01', valid_to: '2025-01-01', evidence: [span] }],
      ),
    });
    expect(res.submitStatus).toBe(200);

    const audit = srv.runSeeder(['inspect-audit', 'personal']);
    const toolEnt = audit.entities.find((e) => e.name === 'ToolProv');
    const detail = await (await request.get(`${srv.origin}/api/v1/kbs/personal/entities/${toolEnt.id}`, { headers: { Authorization: `Bearer ${token}` } })).json();
    const relProp = (detail.propositions || []).find((p) => p.predicate === 'authored_by' && p.literal_text === 'Maintained v1');
    expect(relProp).toBeTruthy();
    expect(relProp.valid_from).toBe('2024-01-01T00:00:00Z');
    expect(relProp.valid_to).toBe('2025-01-01T00:00:00Z');
    expect(relProp.evidence.length).toBeGreaterThanOrEqual(1);
    expect(relProp.evidence[0].document_id).toBe(res.documentId);
    expect(relProp.evidence[0].quote).toBe(quote);
    expect(relProp.evidence[0].span_start).toBe(span.start);
    expect(relProp.evidence[0].span_end).toBe(span.end);
  });

  test('T1-F8-02: multi-span relations store distinct propositions with separate evidence while retaining max confidence', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const t1 = 'SpanX integrated with SpanY in 2022.';
    const t2 = 'SpanX integrated with SpanY again in 2024.';
    const d1 = await srv.stageAndSubmit(request, token, {
      title: 'Multi Span 2022',
      text: t1,
      payload: buildValidPayload(
        'Multi Span 2022',
        t1,
        [
          { name: 'SpanX', type: 'Tool', aliases: [], observations: ['Tool SpanX.'] },
          { name: 'SpanY', type: 'Tool', aliases: [], observations: ['Tool SpanY.'] },
        ],
        [{ source: 'SpanX', target: 'SpanY', type: 'integrates_with', confidence: 0.7, fact: 'Integration phase 1', valid_from: '2022-01-01', valid_to: '2023-01-01', evidence: [spanFor(t1, t1)] }],
      ),
    });
    const d2 = await srv.stageAndSubmit(request, token, {
      title: 'Multi Span 2024',
      text: t2,
      payload: buildValidPayload(
        'Multi Span 2024',
        t2,
        [
          { name: 'SpanX', type: 'Tool', aliases: [], observations: ['Tool SpanX.'] },
          { name: 'SpanY', type: 'Tool', aliases: [], observations: ['Tool SpanY.'] },
        ],
        [{ source: 'SpanX', target: 'SpanY', type: 'integrates_with', confidence: 0.95, fact: 'Integration phase 2', valid_from: '2024-01-01', valid_to: '2025-01-01', evidence: [spanFor(t2, t2)] }],
      ),
    });
    expect(d1.submitStatus).toBe(200);
    expect(d2.submitStatus).toBe(200);

    const audit = srv.runSeeder(['inspect-audit', 'personal']);
    const spanX = audit.entities.find((e) => e.name === 'SpanX');
    const spanY = audit.entities.find((e) => e.name === 'SpanY');
    const matchingProps = audit.propositions.filter((p) => p.subject_entity_id === spanX.id && p.object_entity_id === spanY.id && p.predicate === 'integrates_with' && p.origin === 'asserted');
    expect(matchingProps.length).toBe(2);
    const relSummary = audit.relations.find((r) => r.source_id === spanX.id && r.target_id === spanY.id && r.type === 'integrates_with');
    expect(relSummary.confidence).toBeCloseTo(0.95, 4);
  });

  test('T1-F8-03: as_of query parameter filters neighbors and graph/path to temporally active edges', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const kb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Temporal Filter KB', 'real');
    const kbNum = kb.json.knowledge_base.number;

    const d1 = await srv.stageAndSubmit(request, token, {
      title: 'Temporal Window 2023',
      text: 'FilterSrc used LegacyDep in 2023.',
      payload: buildValidPayload(
        'Temporal Window 2023',
        'FilterSrc used LegacyDep in 2023.',
        [
          { name: 'FilterSrc', type: 'Tool', aliases: [], observations: ['FilterSrc tool.'] },
          { name: 'LegacyDep', type: 'Framework', aliases: [], observations: ['2023 dependency.'] },
        ],
        [{ source: 'FilterSrc', target: 'LegacyDep', type: 'uses', valid_from: '2023-01-01', valid_to: '2024-01-01' }],
      ),
    });
    const d2 = await srv.stageAndSubmit(request, token, {
      title: 'Temporal Window 2024',
      text: 'FilterSrc uses ModernDep since mid 2024.',
      payload: buildValidPayload(
        'Temporal Window 2024',
        'FilterSrc uses ModernDep since mid 2024.',
        [
          { name: 'FilterSrc', type: 'Tool', aliases: [], observations: ['FilterSrc tool.'] },
          { name: 'ModernDep', type: 'Framework', aliases: [], observations: ['2024 dependency.'] },
        ],
        [{ source: 'FilterSrc', target: 'ModernDep', type: 'uses', valid_from: '2024-06-01' }],
      ),
    });
    expect(d1.submitStatus).toBe(200);
    expect(d2.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${kbNum}/contributions`, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { document_id: d1.documentId } })).status()).toBe(201);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${kbNum}/contributions`, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { document_id: d2.documentId } })).status()).toBe(201);

    const graph = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph`, { headers: { Authorization: `Bearer ${token}` } })).json();
    const srcId = graph.entities.find((e) => e.name === 'FilterSrc').id;
    const legId = graph.entities.find((e) => e.name === 'LegacyDep').id;
    const modId = graph.entities.find((e) => e.name === 'ModernDep').id;

    const n2023 = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/entities/${srcId}/neighbors?as_of=2023-06-15T00:00:00Z`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(n2023.items.map((i) => i.id)).toContain(legId);
    expect(n2023.items.map((i) => i.id)).not.toContain(modId);

    const n2024 = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/entities/${srcId}/neighbors?as_of=2024-07-01T00:00:00Z`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(n2024.items.map((i) => i.id)).toContain(modId);
    expect(n2024.items.map((i) => i.id)).not.toContain(legId);
  });

  test('T1-F8-04: ON CONFLICT DO UPDATE entity and document updates preserve propositions and proposition_evidence.document_id (Invariant T1)', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const text = 'SafeUpsertTool relies on SafeBaseFramework.';
    const res = await srv.stageAndSubmit(request, token, {
      title: 'Safe Upsert Original',
      text,
      payload: buildValidPayload(
        'Safe Upsert Original',
        text,
        [
          { name: 'SafeUpsertTool', type: 'Tool', aliases: [], observations: ['Original observation.'] },
          { name: 'SafeBaseFramework', type: 'Framework', aliases: [], observations: ['Original framework.'] },
        ],
        [{ source: 'SafeUpsertTool', target: 'SafeBaseFramework', type: 'uses', fact: 'Initial dependency', evidence: [spanFor(text, text)] }],
      ),
    });
    expect(res.submitStatus).toBe(200);

    const beforeAudit = srv.runSeeder(['inspect-audit', 'personal']);
    const toolEnt = beforeAudit.entities.find((e) => e.name === 'SafeUpsertTool');
    const beforeProps = beforeAudit.propositions.filter((p) => p.subject_entity_id === toolEnt.id);
    const beforeEv = beforeAudit.proposition_evidence.filter((ev) => ev.document_id === res.documentId);
    expect(beforeProps.length).toBeGreaterThanOrEqual(2);
    expect(beforeEv.length).toBeGreaterThanOrEqual(1);

    // Trigger entity upsert + document upsert via ON CONFLICT DO UPDATE.
    srv.runSeeder(['upsert-entity-and-restage', 'personal', toolEnt.id, 'SafeUpsertAlias', res.documentId, text]);

    const afterAudit = srv.runSeeder(['inspect-audit', 'personal']);
    const afterProps = afterAudit.propositions.filter((p) => p.subject_entity_id === toolEnt.id);
    const afterEv = afterAudit.proposition_evidence.filter((ev) => ev.document_id === res.documentId);
    expect(afterProps.length).toBe(beforeProps.length);
    expect(afterEv.length).toBe(beforeEv.length);
    expect(afterAudit.entities.find((e) => e.id === toolEnt.id).aliases).toContain('SafeUpsertAlias');
  });

  test('T1-F8-05: schema v65 -> v66 migration deterministically backfills observations and relations without duplicates on restart', async ({ request }) => {
    const v65Srv = await startIsolatedServer({ mode: 'v65-fixture', withOrphan: false });
    try {
      const kbNum = v65Srv.manifest.kb_number;
      const token = v65Srv.manifest.oauth_write;
      const detail1 = await (await request.get(`${v65Srv.origin}/api/v1/kbs/${kbNum}/entities/${v65Srv.manifest.entity_tool_id}`, { headers: { Authorization: `Bearer ${token}` } })).json();
      expect(detail1.propositions.length).toBeGreaterThanOrEqual(3);
      for (const prop of detail1.propositions) expect(prop.id).toMatch(/^prop_[0-9a-f]{24}$/);
      const relProp = detail1.propositions.find((p) => p.predicate === 'authored_by');
      expect(relProp).toBeTruthy();
      expect(relProp.literal_text).toBe('Alice authored ToolAlpha');
      expect(relProp.valid_from).toBe('2024-01-01T00:00:00Z');

      // Restart serve-api to prove migration idempotency (zero duplicates).
      await v65Srv.restart();
      const detail2 = await (await request.get(`${v65Srv.origin}/api/v1/kbs/${kbNum}/entities/${v65Srv.manifest.entity_tool_id}`, { headers: { Authorization: `Bearer ${token}` } })).json();
      expect(detail2.propositions.map((p) => p.id).sort()).toEqual(detail1.propositions.map((p) => p.id).sort());
    } finally {
      await v65Srv.stop();
    }
  });

  // ── Tier 2: Boundary & Negative Cases (F6-F8) ─────────────────────────────

  test('T2-F6-01: extract_submit rejects abstract classes Work, Agent, and Thing with 422', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const staged = await srv.stageClaimRead(request, token, { title: 'Abstract Class Check', text: 'Checking abstract class rejection.' });
    for (const absType of ['Work', 'Agent', 'Thing']) {
      const res = await srv.submitExtraction(request, token, {
        documentId: staged.documentId,
        claimToken: staged.claimJson.claim_token,
        expectedContentHash: staged.claimJson.expected_content_hash,
        payload: buildValidPayload('Abstract Class Check', 'Checking abstract class rejection.', [{ name: `Abs_${absType}`, type: absType, aliases: [], observations: ['Abstract node.'] }]),
      });
      assertExtraction422(res, ['unknown_entity_type', 'abstract_class_not_allowed', 'tbox_abstract_class', 'schema_validation_error', 'validation_error']);
    }
  });

  test('T2-F6-02: extract_submit rejects domain/range violations with 422 tbox_domain_violation', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const staged = await srv.stageClaimRead(request, token, { title: 'Domain Violation Check', text: 'Alice implements Hammer and authored_by Hammer.' });
    for (const badRel of [{ source: 'Alice', target: 'Hammer', type: 'implements' }, { source: 'Alice', target: 'Hammer', type: 'authored_by' }]) {
      const res = await srv.submitExtraction(request, token, {
        documentId: staged.documentId,
        claimToken: staged.claimJson.claim_token,
        expectedContentHash: staged.claimJson.expected_content_hash,
        payload: buildValidPayload(
          'Domain Violation Check',
          'Alice implements Hammer and authored_by Hammer.',
          [
            { name: 'Alice', type: 'Person', aliases: [], observations: ['Person Alice.'] },
            { name: 'Hammer', type: 'Tool', aliases: [], observations: ['Tool Hammer.'] },
          ],
          [badRel],
        ),
      });
      assertExtraction422(res, ['tbox_domain_violation']);
    }
  });

  test('T2-F6-03: extract_submit rejects invalid proposed_type patterns with 422 validation_error', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const staged = await srv.stageClaimRead(request, token, { title: 'Proposed Type Bounds', text: 'Checking proposed_type regex bounds.' });
    for (const badType of ['Invalid CamelCase!', 'a', `x_${'a'.repeat(48)}`]) {
      const res = await srv.submitExtraction(request, token, {
        documentId: staged.documentId,
        claimToken: staged.claimJson.claim_token,
        expectedContentHash: staged.claimJson.expected_content_hash,
        payload: buildValidPayload('Proposed Type Bounds', 'Checking proposed_type regex bounds.', [{ name: 'BadProp', type: 'Concept', proposed_type: badType, aliases: [], observations: ['Invalid proposed type.'] }]),
      });
      assertExtraction422(res, ['invalid_proposed_type', 'schema_validation_error', 'validation_error']);
    }
  });

  test('T2-F6-04: Org(Atlas) and Tool(Atlas) sharing exact norm_name atlas do not auto-merge due to Agent vs SoftwareArtifact disjointness', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const d1 = await srv.stageAndSubmit(request, token, {
      title: 'Atlas Org Doc',
      text: 'Atlas is an international research organization.',
      payload: buildValidPayload('Atlas Org Doc', 'Atlas is an international research organization.', [{ name: 'Atlas', type: 'Org', aliases: [], observations: ['Research organization.'] }]),
    });
    const d2 = await srv.stageAndSubmit(request, token, {
      title: 'Atlas Tool Doc',
      text: 'Atlas is a command-line deployment tool.',
      payload: buildValidPayload('Atlas Tool Doc', 'Atlas is a command-line deployment tool.', [{ name: 'Atlas', type: 'Tool', aliases: [], observations: ['Deployment tool.'] }]),
    });
    expect(d1.submitStatus).toBe(200);
    expect(d2.submitStatus).toBe(200);

    const audit = srv.runSeeder(['inspect-audit', 'personal']);
    const atlasOrg = audit.entities.find((e) => e.name === 'Atlas' && e.type === 'Org');
    const atlasTool = audit.entities.find((e) => e.name === 'Atlas' && e.type === 'Tool');
    expect(atlasOrg).toBeTruthy();
    expect(atlasTool).toBeTruthy();
    expect(atlasOrg.id).not.toBe(atlasTool.id);
  });

  test('T2-F6-05: extract_submit rejects self-loop relation and cross-KB entity_id with 422', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const modToken = srv.manifest.accounts.mod.oauth_write;
    const foreignKb = await createSharedKb(request, srv.manifest.accounts.mod.cookie_token, 'Foreign Isolation KB', 'real');
    const foreignDoc = await srv.stageAndSubmit(request, modToken, {
      title: 'Foreign Tool Doc',
      text: 'ForeignTool exists in another KB.',
      payload: buildValidPayload('Foreign Tool Doc', 'ForeignTool exists in another KB.', [{ name: 'ForeignTool', type: 'Tool', aliases: [], observations: ['Foreign tool.'] }]),
    });
    expect(foreignDoc.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${foreignKb.json.knowledge_base.number}/contributions`, { headers: { Authorization: `Bearer ${modToken}`, 'Content-Type': 'application/json' }, data: { document_id: foreignDoc.documentId } })).status()).toBe(201);
    const foreignGraph = await (await request.get(`${srv.origin}/api/v1/kbs/${foreignKb.json.knowledge_base.number}/graph`, { headers: { Authorization: `Bearer ${modToken}` } })).json();
    const foreignEntId = foreignGraph.entities[0].id;

    const staged = await srv.stageClaimRead(request, token, { title: 'Self Loop Check', text: 'SelfLoopA related to SelfLoopA.' });
    const selfLoopRes = await srv.submitExtraction(request, token, {
      documentId: staged.documentId,
      claimToken: staged.claimJson.claim_token,
      expectedContentHash: staged.claimJson.expected_content_hash,
      payload: buildValidPayload('Self Loop Check', 'SelfLoopA related to SelfLoopA.', [{ name: 'SelfLoopA', type: 'Tool', aliases: [], observations: ['Tool A.'] }], [{ source: 'SelfLoopA', target: 'SelfLoopA', type: 'integrates_with' }]),
    });
    assertExtraction422(selfLoopRes, ['relation_self_loop']);

    const crossKbRes = await srv.submitExtraction(request, token, {
      documentId: staged.documentId,
      claimToken: staged.claimJson.claim_token,
      expectedContentHash: staged.claimJson.expected_content_hash,
      payload: buildValidPayload(
        'Self Loop Check',
        'SelfLoopA uses ForeignTool.',
        [
          { name: 'SelfLoopA', type: 'Tool', aliases: [], observations: ['Tool A.'] },
          { name: 'ForeignTool', type: 'Tool', entity_id: foreignEntId, aliases: [], observations: ['Cross-KB entity ref.'] },
        ],
        [{ source: 'SelfLoopA', target: 'ForeignTool', type: 'uses' }],
      ),
    });
    assertExtraction422(crossKbRes, ['cross_kb_entity_reference']);
    const personalAudit = srv.runSeeder(['inspect-audit', 'personal']);
    expect(personalAudit.entities.some((e) => e.id === foreignEntId)).toBe(false);
  });

  test('T2-F7-01: extract_submit rejects direct and 3-hop acyclic part_of cycles with 422 tbox_cycle_detected', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const directStaged = await srv.stageClaimRead(request, token, { title: 'Direct Cycle Check', text: 'CycSelf part_of CycSelf.' });
    const directRes = await srv.submitExtraction(request, token, {
      documentId: directStaged.documentId,
      claimToken: directStaged.claimJson.claim_token,
      expectedContentHash: directStaged.claimJson.expected_content_hash,
      payload: buildValidPayload('Direct Cycle Check', 'CycSelf part_of CycSelf.', [{ name: 'CycSelf', type: 'Tool', aliases: [], observations: ['Self cycle.'] }], [{ source: 'CycSelf', target: 'CycSelf', type: 'part_of' }]),
    });
    assertExtraction422(directRes, ['tbox_cycle_detected']);

    const chainDoc = await srv.stageAndSubmit(request, token, {
      title: 'Cycle Chain Base',
      text: 'Cyc1 part_of Cyc2 and Cyc2 part_of Cyc3.',
      payload: buildValidPayload(
        'Cycle Chain Base',
        'Cyc1 part_of Cyc2 and Cyc2 part_of Cyc3.',
        [
          { name: 'Cyc1', type: 'Tool', aliases: [], observations: ['Node 1.'] },
          { name: 'Cyc2', type: 'Tool', aliases: [], observations: ['Node 2.'] },
          { name: 'Cyc3', type: 'Tool', aliases: [], observations: ['Node 3.'] },
        ],
        [
          { source: 'Cyc1', target: 'Cyc2', type: 'part_of' },
          { source: 'Cyc2', target: 'Cyc3', type: 'part_of' },
        ],
      ),
    });
    expect(chainDoc.submitStatus).toBe(200);

    const backStaged = await srv.stageClaimRead(request, token, { title: 'Cycle Back Edge', text: 'Cyc3 part_of Cyc1.' });
    const backRes = await srv.submitExtraction(request, token, {
      documentId: backStaged.documentId,
      claimToken: backStaged.claimJson.claim_token,
      expectedContentHash: backStaged.claimJson.expected_content_hash,
      payload: buildValidPayload(
        'Cycle Back Edge',
        'Cyc3 part_of Cyc1.',
        [
          { name: 'Cyc3', type: 'Tool', aliases: [], observations: ['Node 3.'] },
          { name: 'Cyc1', type: 'Tool', aliases: [], observations: ['Node 1.'] },
        ],
        [{ source: 'Cyc3', target: 'Cyc1', type: 'part_of' }],
      ),
    });
    assertExtraction422(backRes, ['tbox_cycle_detected']);
  });

  test('T2-F7-02: cross-subProperty cycle (SubA uses SubB + SubB implements SubA) rejected with 422 tbox_cycle_detected', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const base = await srv.stageAndSubmit(request, token, {
      title: 'SubProperty Uses Base',
      text: 'SubA uses SubB.',
      payload: buildValidPayload(
        'SubProperty Uses Base',
        'SubA uses SubB.',
        [
          { name: 'SubA', type: 'Tool', aliases: [], observations: ['Tool SubA.'] },
          { name: 'SubB', type: 'Framework', aliases: [], observations: ['Framework SubB.'] },
        ],
        [{ source: 'SubA', target: 'SubB', type: 'uses' }],
      ),
    });
    expect(base.submitStatus).toBe(200);

    const staged = await srv.stageClaimRead(request, token, { title: 'SubProperty Implements Cycle', text: 'SubB implements SubA.' });
    const cycRes = await srv.submitExtraction(request, token, {
      documentId: staged.documentId,
      claimToken: staged.claimJson.claim_token,
      expectedContentHash: staged.claimJson.expected_content_hash,
      payload: buildValidPayload(
        'SubProperty Implements Cycle',
        'SubB implements SubA.',
        [
          { name: 'SubB', type: 'Framework', aliases: [], observations: ['Framework SubB.'] },
          { name: 'SubA', type: 'Concept', aliases: [], observations: ['Concept SubA.'] },
        ],
        [{ source: 'SubB', target: 'SubA', type: 'implements' }],
      ),
    });
    assertExtraction422(cycRes, ['tbox_cycle_detected']);
  });

  test('T2-F7-03: RULE_TRANSITIVE enforces hop bound on 4-hop chain and skips self-loops', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const kb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Bounded Transitive KB', 'real');
    const kbNum = kb.json.knowledge_base.number;

    const text = 'HopA part_of HopB, HopB part_of HopC, HopC part_of HopD, HopD part_of HopE.';
    const doc = await srv.stageAndSubmit(request, token, {
      title: '4-Hop Chain Doc',
      text,
      payload: buildValidPayload(
        '4-Hop Chain Doc',
        text,
        [
          { name: 'HopA', type: 'Tool', aliases: [], observations: ['A'] },
          { name: 'HopB', type: 'Tool', aliases: [], observations: ['B'] },
          { name: 'HopC', type: 'Tool', aliases: [], observations: ['C'] },
          { name: 'HopD', type: 'Tool', aliases: [], observations: ['D'] },
          { name: 'HopE', type: 'Tool', aliases: [], observations: ['E'] },
        ],
        [
          { source: 'HopA', target: 'HopB', type: 'part_of', confidence: 0.9 },
          { source: 'HopB', target: 'HopC', type: 'part_of', confidence: 0.9 },
          { source: 'HopC', target: 'HopD', type: 'part_of', confidence: 0.9 },
          { source: 'HopD', target: 'HopE', type: 'part_of', confidence: 0.9 },
        ],
      ),
    });
    expect(doc.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${kbNum}/contributions`, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { document_id: doc.documentId } })).status()).toBe(201);

    const cliRes = srv.runCli(['tbox-reconcile', '--kb', kbNum, '--apply', '--json']);
    expect(cliRes.status).toBe(0);

    const audit = srv.runSeeder(['inspect-audit', kbNum]);
    const idA = audit.entities.find((e) => e.name === 'HopA').id;
    const idC = audit.entities.find((e) => e.name === 'HopC').id;
    const idE = audit.entities.find((e) => e.name === 'HopE').id;
    expect(audit.propositions.some((p) => p.subject_entity_id === idA && p.object_entity_id === idC && p.origin === 'rule_inferred')).toBe(true);
    expect(audit.propositions.some((p) => p.subject_entity_id === idA && p.object_entity_id === idE)).toBe(false);
    expect(audit.propositions.some((p) => p.subject_entity_id === p.object_entity_id)).toBe(false);
  });

  test('T2-F7-04: cross-KB inference isolation (T4) prevents transitive chaining across separate KBs with identical names', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const kb1 = await createSharedKb(request, adminCookie, 'Isolation KB 1', 'real');
    const kb2 = await createSharedKb(request, adminCookie, 'Isolation KB 2', 'real');
    const kb1Num = kb1.json.knowledge_base.number;
    const kb2Num = kb2.json.knowledge_base.number;

    const d1 = await srv.stageAndSubmit(request, token, {
      title: 'KB1 Edge',
      text: 'IsoA part_of IsoB.',
      payload: buildValidPayload('KB1 Edge', 'IsoA part_of IsoB.', [{ name: 'IsoA', type: 'Tool', aliases: [], observations: ['IsoA'] }, { name: 'IsoB', type: 'Tool', aliases: [], observations: ['IsoB'] }], [{ source: 'IsoA', target: 'IsoB', type: 'part_of' }]),
    });
    const d2 = await srv.stageAndSubmit(request, token, {
      title: 'KB2 Edge',
      text: 'IsoB part_of IsoC.',
      payload: buildValidPayload('KB2 Edge', 'IsoB part_of IsoC.', [{ name: 'IsoB', type: 'Tool', aliases: [], observations: ['IsoB'] }, { name: 'IsoC', type: 'Tool', aliases: [], observations: ['IsoC'] }], [{ source: 'IsoB', target: 'IsoC', type: 'part_of' }]),
    });
    expect(d1.submitStatus).toBe(200);
    expect(d2.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${kb1Num}/contributions`, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { document_id: d1.documentId } })).status()).toBe(201);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${kb2Num}/contributions`, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { document_id: d2.documentId } })).status()).toBe(201);

    expect(srv.runCli(['tbox-reconcile', '--apply', '--json']).status).toBe(0);
    const audit1 = srv.runSeeder(['inspect-audit', kb1Num]);
    const audit2 = srv.runSeeder(['inspect-audit', kb2Num]);
    expect(audit1.entities.some((e) => e.name === 'IsoC')).toBe(false);
    expect(audit2.entities.some((e) => e.name === 'IsoA')).toBe(false);
    expect(audit1.propositions.some((p) => p.origin === 'rule_inferred')).toBe(false);
    expect(audit2.propositions.some((p) => p.origin === 'rule_inferred')).toBe(false);
  });

  test('T2-F7-05: RULE_CONTRADICTION preserves asymmetric reciprocal part_of propositions with shared contradiction_group_id while valid authored_by control stays null', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const kb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Reciprocal Contradiction KB', 'real');
    const kbNum = kb.json.knowledge_base.number;
    const seeded = srv.runSeeder(['seed-legacy-contradiction', kbNum, 'asymmetric_reciprocal']);

    const cliRes = srv.runCli(['tbox-reconcile', '--kb', kbNum, '--apply', '--json']);
    expect(cliRes.status).toBe(0);

    const audit = srv.runSeeder(['inspect-audit', kbNum]);
    const p1 = audit.propositions.find((p) => p.id === seeded.proposition_ids[0]);
    const p2 = audit.propositions.find((p) => p.id === seeded.proposition_ids[1]);
    const ctrl1 = audit.propositions.find((p) => p.id === seeded.proposition_ids[2]);
    const ctrl2 = audit.propositions.find((p) => p.id === seeded.proposition_ids[3]);
    expect(p1).toBeTruthy();
    expect(p2).toBeTruthy();
    expect(p1.contradiction_group_id).toBeTruthy();
    expect(p2.contradiction_group_id).toBe(p1.contradiction_group_id);
    expect(ctrl1).toBeTruthy();
    expect(ctrl2).toBeTruthy();
    expect(ctrl1.contradiction_group_id ?? null).toBeNull();
    expect(ctrl2.contradiction_group_id ?? null).toBeNull();
  });

  test('T2-F8-01: extract_submit rejects inverted [valid_from > valid_to] and malformed timestamp with 422 invalid_temporal_interval', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const staged = await srv.stageClaimRead(request, token, { title: 'Bad Temporal Bounds', text: 'TempA uses TempB.' });
    for (const rel of [
      { source: 'TempA', target: 'TempB', type: 'uses', valid_from: '2025-10-01', valid_to: '2025-01-01' },
      { source: 'TempA', target: 'TempB', type: 'uses', valid_from: 'not-a-date' },
    ]) {
      const res = await srv.submitExtraction(request, token, {
        documentId: staged.documentId,
        claimToken: staged.claimJson.claim_token,
        expectedContentHash: staged.claimJson.expected_content_hash,
        payload: buildValidPayload('Bad Temporal Bounds', 'TempA uses TempB.', [{ name: 'TempA', type: 'Tool', aliases: [], observations: ['A'] }, { name: 'TempB', type: 'Framework', aliases: [], observations: ['B'] }], [rel]),
      });
      assertExtraction422(res, ['invalid_temporal_interval']);
    }
  });

  test('T2-F8-02: extract_submit rejects conflicting valid_at and valid_from aliases with 422 validation_error', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const staged = await srv.stageClaimRead(request, token, { title: 'Conflicting Temporal Aliases', text: 'AliasA uses AliasB.' });
    const res = await srv.submitExtraction(request, token, {
      documentId: staged.documentId,
      claimToken: staged.claimJson.claim_token,
      expectedContentHash: staged.claimJson.expected_content_hash,
      payload: buildValidPayload(
        'Conflicting Temporal Aliases',
        'AliasA uses AliasB.',
        [
          { name: 'AliasA', type: 'Tool', aliases: [], observations: ['A'] },
          { name: 'AliasB', type: 'Framework', aliases: [], observations: ['B'] },
        ],
        [{ source: 'AliasA', target: 'AliasB', type: 'uses', valid_at: '2024-01-01', valid_from: '2024-02-01' }],
      ),
    });
    assertExtraction422(res, ['validation_error', 'schema_validation_error', 'conflicting_temporal_fields']);
  });

  test('T2-F8-03: half-open [valid_from, valid_to) boundary includes valid_from and excludes valid_to', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const kb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Half Open Boundary KB', 'real');
    const kbNum = kb.json.knowledge_base.number;

    const doc = await srv.stageAndSubmit(request, token, {
      title: 'Half Open Doc',
      text: 'BoundA uses BoundB.',
      payload: buildValidPayload(
        'Half Open Doc',
        'BoundA uses BoundB.',
        [
          { name: 'BoundA', type: 'Tool', aliases: [], observations: ['Bound A'] },
          { name: 'BoundB', type: 'Framework', aliases: [], observations: ['Bound B'] },
        ],
        [{ source: 'BoundA', target: 'BoundB', type: 'uses', valid_from: '2024-01-01', valid_to: '2024-06-01' }],
      ),
    });
    expect(doc.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${kbNum}/contributions`, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { document_id: doc.documentId } })).status()).toBe(201);

    const graph = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph`, { headers: { Authorization: `Bearer ${token}` } })).json();
    const idA = graph.entities.find((e) => e.name === 'BoundA').id;
    const idB = graph.entities.find((e) => e.name === 'BoundB').id;

    const atStart = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/entities/${idA}/neighbors?as_of=2024-01-01T00:00:00Z`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(atStart.items.map((i) => i.id)).toContain(idB);

    const atEnd = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/entities/${idA}/neighbors?as_of=2024-06-01T00:00:00Z`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(atEnd.items.map((i) => i.id)).not.toContain(idB);
  });

  test('T2-F8-04: timezone offset 2024-06-01T02:00:00+02:00 normalizes to 2024-06-01T00:00:00Z for as_of filtering', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const kb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Timezone Norm KB', 'real');
    const kbNum = kb.json.knowledge_base.number;

    const doc = await srv.stageAndSubmit(request, token, {
      title: 'Timezone Offset Doc',
      text: 'TzSrc uses TzDst.',
      payload: buildValidPayload(
        'Timezone Offset Doc',
        'TzSrc uses TzDst.',
        [
          { name: 'TzSrc', type: 'Tool', aliases: [], observations: ['TzSrc'] },
          { name: 'TzDst', type: 'Framework', aliases: [], observations: ['TzDst'] },
        ],
        [{ source: 'TzSrc', target: 'TzDst', type: 'uses', valid_from: '2024-06-01T02:00:00+02:00' }],
      ),
    });
    expect(doc.submitStatus).toBe(200);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${kbNum}/contributions`, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { document_id: doc.documentId } })).status()).toBe(201);

    const graph = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph`, { headers: { Authorization: `Bearer ${token}` } })).json();
    const idSrc = graph.entities.find((e) => e.name === 'TzSrc').id;
    const idDst = graph.entities.find((e) => e.name === 'TzDst').id;

    const detail = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/entities/${idSrc}`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(detail.propositions.find((p) => p.predicate === 'uses').valid_from).toBe('2024-06-01T00:00:00Z');

    const beforeUtc = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/entities/${idSrc}/neighbors?as_of=2024-05-31T23:59:59Z`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(beforeUtc.items.map((i) => i.id)).not.toContain(idDst);

    const atUtc = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/entities/${idSrc}/neighbors?as_of=2024-06-01T00:00:00Z`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(atUtc.items.map((i) => i.id)).toContain(idDst);
  });

  test('T2-F8-05: v65 -> v66 migration skips legacy orphan relations safely under foreign_keys=ON while backfilling valid rows', async ({ request }) => {
    const v65OrphanSrv = await startIsolatedServer({ mode: 'v65-fixture', withOrphan: true });
    try {
      const health = await request.get(`${v65OrphanSrv.origin}/api/v1/health`);
      expect(health.status()).toBe(200);
      const detail = await (await request.get(`${v65OrphanSrv.origin}/api/v1/kbs/${v65OrphanSrv.manifest.kb_number}/entities/${v65OrphanSrv.manifest.entity_tool_id}`, { headers: { Authorization: `Bearer ${v65OrphanSrv.manifest.oauth_write}` } })).json();
      expect(detail.propositions.some((p) => p.predicate === 'authored_by')).toBe(true);
    } finally {
      await v65OrphanSrv.stop();
    }
  });

  // ── Tier 4: Phase 2 Real-World End-to-End Scenarios ───────────────────────

  test('T4-04: Software Architecture Knowledge Graph with TBox, Inference, Cycle Rejection, and /admin/graph Contradiction Triage', async ({ browser, request }) => {
    test.setTimeout(90_000);
    const token = srv.manifest.accounts.admin.oauth_write;
    const adminCookie = srv.manifest.accounts.admin.cookie_token;
    const kb = await createSharedKb(request, adminCookie, 'Software Architecture T404', 'real');
    const kbNum = kb.json.knowledge_base.number;

    const specRes = await request.get(`${srv.origin}/api/v1/extraction/spec`);
    expect(specRes.status()).toBe(200);
    expect((await specRes.json()).ontology.tbox_version).toBeTruthy();

    // Step 1: Doc 1 via MCP extract_stage -> extract_claim -> extract_read -> extract_submit.
    const doc1Text = 'EngineA integrates_with EngineB. CoreLib part_of PlatformX. Module1 part_of CoreLib.';
    const staged1 = await srv.mcpToolCall(token, 'extract_stage', { text: doc1Text, title: 'Architecture Core', full_content: true });
    expect(staged1.isError).toBe(false);
    const doc1Id = staged1.parsed.document_id;
    const claim1 = await srv.mcpToolCall(token, 'extract_claim', { document_id: doc1Id, client_id: 't404-mcp', force: true });
    expect(claim1.isError).toBe(false);
    const read1 = await srv.mcpToolCall(token, 'extract_read', { document_id: doc1Id, claim_token: claim1.parsed.claim_token, full_content: true });
    expect(read1.isError).toBe(false);

    const sub1 = await srv.mcpToolCall(token, 'extract_submit', {
      document_id: doc1Id,
      claim_token: claim1.parsed.claim_token,
      expected_content_hash: claim1.parsed.expected_content_hash,
      payload: buildValidPayload(
        'Architecture Core',
        doc1Text,
        [
          { name: 'EngineA', type: 'Tool', aliases: [], observations: ['Engine A.'] },
          { name: 'EngineB', type: 'Tool', aliases: [], observations: ['Engine B.'] },
          { name: 'CoreLib', type: 'Framework', aliases: [], observations: ['Core library.'] },
          { name: 'PlatformX', type: 'Tool', aliases: [], observations: ['Platform X.'] },
          { name: 'Module1', type: 'Repo', aliases: [], observations: ['Module 1.'] },
        ],
        [
          { source: 'EngineA', target: 'EngineB', type: 'integrates_with', confidence: 0.9 },
          { source: 'CoreLib', target: 'PlatformX', type: 'part_of', confidence: 0.8 },
          { source: 'Module1', target: 'CoreLib', type: 'part_of', confidence: 0.9 },
        ],
      ),
    });
    expect(sub1.parsed.committed).toBe(true);
    expect((await request.post(`${srv.origin}/api/v1/kbs/${kbNum}/contributions`, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { document_id: doc1Id } })).status()).toBe(201);

    // Step 2: Doc 2 attempts cycle (PlatformX part_of Module1) -> 422 tbox_cycle_detected, then removes cycle.
    const doc2Staged = await srv.stageClaimRead(request, token, { title: 'Architecture Cycle Reject', text: 'PlatformX part_of Module1.' });
    const cycAttempt = await srv.submitExtraction(request, token, {
      documentId: doc2Staged.documentId,
      claimToken: doc2Staged.claimJson.claim_token,
      expectedContentHash: doc2Staged.claimJson.expected_content_hash,
      payload: buildValidPayload(
        'Architecture Cycle Reject',
        'PlatformX part_of Module1.',
        [
          { name: 'PlatformX', type: 'Tool', aliases: [], observations: ['Platform X.'] },
          { name: 'Module1', type: 'Repo', aliases: [], observations: ['Module 1.'] },
        ],
        [{ source: 'PlatformX', target: 'Module1', type: 'part_of' }],
      ),
    });
    assertExtraction422(cycAttempt, ['tbox_cycle_detected']);

    // Step 3: Seed legacy disjoint conflict on shared KB, run claire tbox-reconcile --apply, and verify API + /admin/graph UI.
    srv.runSeeder(['seed-legacy-contradiction', kbNum, 'disjoint_relations']);
    expect(srv.runCli(['tbox-reconcile', '--kb', kbNum, '--apply', '--json']).status).toBe(0);

    const graphJson = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph`, { headers: { Authorization: `Bearer ${token}` } })).json();
    const idMod1 = graphJson.entities.find((e) => e.name === 'Module1').id;
    const idPlatX = graphJson.entities.find((e) => e.name === 'PlatformX').id;
    const idEngA = graphJson.entities.find((e) => e.name === 'EngineA').id;
    const idEngB = graphJson.entities.find((e) => e.name === 'EngineB').id;
    expect(graphJson.relations.some((r) => r.source_id === idEngB && r.target_id === idEngA && r.rule_id === 'RULE_SYMMETRY')).toBe(true);
    expect(graphJson.relations.some((r) => r.source_id === idMod1 && r.target_id === idPlatX && r.rule_id === 'RULE_TRANSITIVE_2HOP')).toBe(true);
    expect(graphJson.relations.filter((r) => r.contradiction_group_id).length).toBeGreaterThanOrEqual(2);

    const legacyGraph = await (await request.get(`${srv.origin}/kb/${kbNum}/graph`, { headers: { Cookie: `claire_session=${adminCookie}` } })).json();
    expect(legacyGraph.edges.some((e) => e.from === idMod1 && e.to === idPlatX && e.dashes === true)).toBe(true);
    expect(legacyGraph.edges.some((e) => e.from === idMod1 && e.to !== idPlatX && e.dashes === false)).toBe(true);

    const context = await browser.newContext({ baseURL: srv.baseUrl, serviceWorkers: 'block', locale: 'en-US' });
    const page = await context.newPage();
    const errors = watchErrors(page);
    try {
      await authenticateWithCookie(page, adminCookie, '/admin/graph', { origin: srv.origin });
      await expect(page.locator('#console-main')).toBeVisible();
      await expect(page.locator(`#admin-graph-overview [data-graph-kb="${kbNum}"]`)).toBeVisible();
      expect(await page.locator('#console-section-body .console-subcard .console-subcard').count()).toBe(0);
      await expectNoRawKeys(page, '#console-main');
      expect(errors).toEqual([]);
    } finally {
      await context.close();
    }
  });

  test('T4-05: Temporal Evolution & Evidence Provenance Timeline with half-open as_of and safe ON CONFLICT alias updates', async ({ request }) => {
    const token = srv.manifest.accounts.admin.oauth_write;
    const kb = await createSharedKb(request, srv.manifest.accounts.admin.cookie_token, 'Temporal Timeline T405', 'real');
    const kbNum = kb.json.knowledge_base.number;

    const text1 = 'ToolZ was derived_from BaseV1 throughout 2023.';
    const fullText1 = `Source: https://example.com/org/timeline-2023\n\n${text1}`;
    const span1 = spanFor(fullText1, text1);
    const d1 = await srv.stageAndSubmit(request, token, {
      title: 'Timeline 2023',
      text: fullText1,
      payload: buildValidPayload(
        'Timeline 2023',
        text1,
        [
          { name: 'ToolZ', type: 'Tool', aliases: [], observations: ['ToolZ 2023 release.'] },
          { name: 'BaseV1', type: 'Framework', aliases: [], observations: ['BaseV1 framework.'] },
        ],
        [{ source: 'ToolZ', target: 'BaseV1', type: 'derived_from', valid_from: '2023-01-01', valid_to: '2024-01-01', evidence: [span1] }],
      ),
    });
    expect(d1.submitStatus).toBe(200);

    const text2 = 'ToolZ is derived_from BaseV2 starting January 2024.';
    const d2 = await srv.stageAndSubmit(request, token, {
      title: 'Timeline 2024',
      text: `Source: https://example.com/org/timeline-2024\n\n${text2}`,
      payload: buildValidPayload(
        'Timeline 2024',
        text2,
        [
          { name: 'ToolZ', type: 'Tool', aliases: ['ToolZ-LTS'], observations: ['ToolZ 2024 release.'] },
          { name: 'BaseV2', type: 'Framework', aliases: [], observations: ['BaseV2 framework.'] },
        ],
        [{ source: 'ToolZ', target: 'BaseV2', type: 'derived_from', valid_from: '2024-01-01' }],
      ),
    });
    expect(d2.submitStatus).toBe(200);

    const contrib1Res = await request.post(`${srv.origin}/api/v1/kbs/${kbNum}/contributions`, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { document_id: d1.documentId } });
    expect(contrib1Res.status()).toBe(201);
    const contrib1 = await contrib1Res.json();
    expect((await request.post(`${srv.origin}/api/v1/kbs/${kbNum}/contributions`, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { document_id: d2.documentId } })).status()).toBe(201);

    const graph = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph`, { headers: { Authorization: `Bearer ${token}` } })).json();
    const toolZId = graph.entities.find((e) => e.name === 'ToolZ').id;
    const baseV1Id = graph.entities.find((e) => e.name === 'BaseV1').id;
    const baseV2Id = graph.entities.find((e) => e.name === 'BaseV2').id;

    // Verify EntityDetailResponse.propositions lists both temporal propositions and evidence provenance.
    const detail = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/entities/${toolZId}`, { headers: { Authorization: `Bearer ${token}` } })).json();
    const derivedProps = (detail.propositions || []).filter((p) => p.predicate === 'derived_from');
    expect(derivedProps.length).toBeGreaterThanOrEqual(2);

    // Half-open as_of checks.
    const mid2023 = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/entities/${toolZId}/neighbors?as_of=2023-06-01T00:00:00Z`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(mid2023.items.map((i) => i.id)).toContain(baseV1Id);
    expect(mid2023.items.map((i) => i.id)).not.toContain(baseV2Id);

    const start2024 = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/entities/${toolZId}/neighbors?as_of=2024-01-01T00:00:00Z`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(start2024.items.map((i) => i.id)).toContain(baseV2Id);
    expect(start2024.items.map((i) => i.id)).not.toContain(baseV1Id);

    const path2024 = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/graph/path?from_entity_id=${toolZId}&to_entity_id=${baseV2Id}&as_of=2024-06-01T00:00:00Z`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(path2024.found).toBe(true);

    // Alias update via ON CONFLICT DO UPDATE preserves all propositions and evidence on the shared KB document copy.
    srv.runSeeder(['upsert-entity-and-restage', kbNum, toolZId, 'ToolZ-Alias-2025', contrib1.contribution.document_id, `https://example.com/org/timeline-2023\n\n${text1}`]);
    const detailAfter = await (await request.get(`${srv.origin}/api/v1/kbs/${kbNum}/entities/${toolZId}`, { headers: { Authorization: `Bearer ${token}` } })).json();
    expect(detailAfter.propositions.length).toBe(detail.propositions.length);
    expect(detailAfter.aliases).toContain('ToolZ-Alias-2025');
    const auditAfter = srv.runSeeder(['inspect-audit', kbNum]);
    expect(auditAfter.proposition_evidence.some((ev) => ev.document_id === contrib1.contribution.document_id)).toBe(true);
  });
});

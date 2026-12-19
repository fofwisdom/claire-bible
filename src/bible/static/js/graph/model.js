/**
 * Claire Graph Engine - Canonical immutable GraphModel normalizer.
 * Unifies /api/v1/kbs/{kb}/graph, /api/v1/themes/{n}/graph, legacy /graph, and entity_link ego-star payloads.
 * Pure, zero-DOM module with zero cl_ anchor hacks.
 */
(function (global) {
  'use strict';
  const CG = (global.ClaireGraph = global.ClaireGraph || {});
  const { hash32, MAX_REMOTE_LAYERS, MAX_REMOTE_NODES } = CG;

  function isSyntheticClusterId(id) {
    return typeof id === 'string' && id.indexOf('cl_') === 0;
  }

  function detectSurfaceKind(raw, opts) {
    if (opts && opts.surfaceKind) return String(opts.surfaceKind);
    const d = raw || {};
    if (d.theme_number != null || Array.isArray(d.knowledge_bases)) return 'theme';
    if (opts && opts.isEntityLink) return 'entity_link';
    if (d.kb_number != null && String(d.kb_number) !== '' && String(d.kb_number) !== 'personal') return 'shared';
    if (opts && opts.kbNumber != null && String(opts.kbNumber) !== '' && String(opts.kbNumber) !== 'personal') return 'shared';
    const rawNodes = Array.isArray(d.nodes) ? d.nodes : (Array.isArray(d.entities) ? d.entities : []);
    if (rawNodes.length > 0 && rawNodes[0] && rawNodes[0].id === 'e0' && !Array.isArray(rawNodes[0].sources) && d.kb_number == null) {
      return 'entity_link';
    }
    return 'personal';
  }

  function buildPrimaryAdjacency(primaryCount, edges) {
    const deg = new Int32Array(primaryCount);
    const pairEdges = new Map();
    const pairSeen = new Set();
    const pairList = [];

    for (let eIdx = 0; eIdx < edges.length; eIdx++) {
      const e = edges[eIdx];
      if (e.isBridge || e.isRemoteEdge) continue;
      const u = e.fromIdx;
      const v = e.toIdx;
      if (u < 0 || v < 0 || u >= primaryCount || v >= primaryCount || u === v) continue;
      const a = u < v ? u : v;
      const b = u < v ? v : u;
      const key = a + ':' + b;
      let bucket = pairEdges.get(key);
      if (!bucket) {
        bucket = [];
        pairEdges.set(key, bucket);
      }
      bucket.push(eIdx);
      if (!pairSeen.has(key)) {
        pairSeen.add(key);
        pairList.push([a, b, eIdx]);
        deg[a]++;
        deg[b]++;
      }
    }

    const start = new Int32Array(primaryCount + 1);
    for (let i = 0; i < primaryCount; i++) start[i + 1] = start[i] + deg[i];
    const total = start[primaryCount];
    const neighbors = new Int32Array(total);
    const edgeIdx = new Int32Array(total);
    const cursor = new Int32Array(start);

    for (let k = 0; k < pairList.length; k++) {
      const a = pairList[k][0];
      const b = pairList[k][1];
      const repEdge = pairList[k][2];
      const pa = cursor[a]++;
      neighbors[pa] = b;
      edgeIdx[pa] = repEdge;
      const pb = cursor[b]++;
      neighbors[pb] = a;
      edgeIdx[pb] = repEdge;
    }

    // Sort neighbor slices by neighbor index so intersection (triadic support) is O(deg(u) + deg(v)).
    for (let i = 0; i < primaryCount; i++) {
      const s = start[i];
      const end = start[i + 1];
      if (end - s <= 1) continue;
      const pairs = [];
      for (let p = s; p < end; p++) pairs.push([neighbors[p], edgeIdx[p]]);
      pairs.sort((x, y) => x[0] - y[0]);
      for (let p = 0; p < pairs.length; p++) {
        neighbors[s + p] = pairs[p][0];
        edgeIdx[s + p] = pairs[p][1];
      }
    }

    return {
      csrAdj: { start, neighbors, edgeIdx },
      pairEdges,
      uniqueDeg: deg,
    };
  }

  function assignOuterOrbits(nodes, primaryCount, csrAdj) {
    const visited = new Uint8Array(primaryCount);
    const pairComponents = [];
    const isolated = [];
    const { start, neighbors } = csrAdj;

    for (let i = 0; i < primaryCount; i++) {
      if (visited[i]) continue;
      if (start[i] === start[i + 1]) {
        visited[i] = 1;
        isolated.push(i);
        continue;
      }
      const comp = [i];
      visited[i] = 1;
      for (let q = 0; q < comp.length; q++) {
        const u = comp[q];
        for (let k = start[u]; k < start[u + 1]; k++) {
          const v = neighbors[k];
          if (!visited[v]) {
            visited[v] = 1;
            comp.push(v);
          }
        }
      }
      if (comp.length === 2) {
        comp.sort((a, b) => hash32(nodes[a].id, 13) - hash32(nodes[b].id, 13));
        pairComponents.push(comp);
      }
    }

    pairComponents.sort((a, b) => hash32(nodes[a[0]].id, 19) - hash32(nodes[b[0]].id, 19));
    for (let idx = 0; idx < pairComponents.length; idx++) {
      const u = pairComponents[idx][0];
      const v = pairComponents[idx][1];
      nodes[u].orbitBand = 0;
      nodes[u].orbitIndex = idx;
      nodes[u].orbitSide = -1;
      nodes[v].orbitBand = 0;
      nodes[v].orbitIndex = idx;
      nodes[v].orbitSide = 1;
    }

    isolated.sort((a, b) => hash32(nodes[a].id, 23) - hash32(nodes[b].id, 23));
    for (let idx = 0; idx < isolated.length; idx++) {
      const u = isolated[idx];
      nodes[u].orbitBand = 1;
      nodes[u].orbitIndex = idx;
      nodes[u].orbitSide = 0;
    }
  }

  function normalizeGraphPayload(raw, opts) {
    const d = raw || {};
    const cfg = opts || {};
    const surfaceKind = detectSurfaceKind(d, cfg);
    const maxLayers = cfg.maxRemoteLayers != null ? Math.max(0, cfg.maxRemoteLayers | 0) : (MAX_REMOTE_LAYERS || 3);
    const maxRemoteNodes = cfg.maxRemoteNodes != null ? Math.max(1, cfg.maxRemoteNodes | 0) : (MAX_REMOTE_NODES || 48);

    const rawNodes = Array.isArray(d.nodes) ? d.nodes : (Array.isArray(d.entities) ? d.entities : []);
    const rawEdges = Array.isArray(d.edges) ? d.edges : (Array.isArray(d.relations) ? d.relations : []);

    const primaryNodes = [];
    const inlineRemoteNodes = [];
    const existingIds = new Set();

    for (let i = 0; i < rawNodes.length; i++) {
      const n = rawNodes[i];
      if (!n || n.id == null) continue;
      const id = String(n.id);
      if (!id || isSyntheticClusterId(id) || existingIds.has(id)) continue;
      existingIds.add(id);
      const z = n.layerZ != null ? +n.layerZ : (n.layer_z != null ? +n.layer_z : 0);
      const item = {
        idx: -1,
        id,
        entityId: n.entityId != null ? String(n.entityId) : (n.entity_id != null ? String(n.entity_id) : id),
        label: n.label != null ? String(n.label) : (n.name != null ? String(n.name) : id),
        group: n.group != null ? String(n.group) : (n.type != null ? String(n.type) : 'Concept'),
        sources: Array.isArray(n.sources) ? n.sources.map(String) : [],
        obs: n.obs != null ? String(n.obs) : (n.observation_preview != null ? String(n.observation_preview) : (n.summary != null ? String(n.summary) : '')),
        createdAt: n.created_at != null ? String(n.created_at) : (n.createdAt != null ? String(n.createdAt) : null),
        degree: n.degree != null ? +n.degree : 0,
        assertedDegree: 0,
        inferredDegree: 0,
        kbNumber: n.kb_number != null ? String(n.kb_number) : (n.kbNumber != null ? String(n.kbNumber) : ''),
        kbLabel: n.kb_label != null ? String(n.kb_label) : (n.kbLabel != null ? String(n.kbLabel) : ''),
        kbUrl: n.kb_url != null ? String(n.kb_url) : (n.kbUrl != null ? String(n.kbUrl) : ''),
        layerZ: Number.isFinite(z) ? z : 0,
        layerKey: n.layerKey ? String(n.layerKey) : (n.layer_key ? String(n.layer_key) : (z === 0 ? 'z:0' : 'z:' + z)),
        worldview: z !== 0 ? (n.worldview || null) : null,
        unitWorldview: (n.worldview === 'real' || n.worldview === 'fictional') ? n.worldview : null,
        worldviewSource: n.worldview_source != null ? String(n.worldview_source) : null,
        mixed: Boolean(n.mixed),
        isRemote: z !== 0,
        isRemoteAnchor: Boolean(n.isRemoteAnchor || n.is_anchor || n.isAnchor),
        themeLabel: n.themeLabel != null ? String(n.themeLabel) : (n.theme_label != null ? String(n.theme_label) : ''),
        themeNumber: n.themeNumber != null ? String(n.themeNumber) : (n.theme_number != null ? String(n.theme_number) : ''),
        orbitBand: -1,
        orbitIndex: -1,
        orbitSide: 0,
        hasContradiction: false,
        contradictionGroupIds: [],
        bridgeIndices: [],
      };
      if (item.isRemote) inlineRemoteNodes.push(item);
      else primaryNodes.push(item);
    }

    const kbNumber = cfg.kbNumber != null ? String(cfg.kbNumber) : (d.kb_number != null ? String(d.kb_number) : '');
    const themeNumber = cfg.themeNumber != null ? String(cfg.themeNumber) : (d.theme_number != null ? String(d.theme_number) : '');
    const themeLabel = cfg.themeLabel != null ? String(cfg.themeLabel) : (d.theme_label != null ? String(d.theme_label) : '');
    const primaryWorldview = cfg.primaryWorldview != null
      ? cfg.primaryWorldview
      : (d.knowledge_type === 'real' || d.knowledge_type === 'fictional' ? d.knowledge_type : null);

    const primaryLayer = {
      layerKey: 'z:0',
      z: 0,
      worldview: primaryWorldview,
      targetKind: surfaceKind === 'theme' ? 'theme' : 'kb',
      themeLabel: themeLabel || (cfg.primaryLayerLabel || 'Primary'),
      themeNumber,
      kbNumber,
      kbLabel: cfg.primaryKbLabel || '',
      isPrimary: true,
      nodeCount: primaryNodes.length,
    };

    const layers = [primaryLayer];
    const layerMap = new Map();
    layerMap.set('z:0', primaryLayer);

    // Register inline remote layers if present.
    for (let i = 0; i < inlineRemoteNodes.length; i++) {
      const rn = inlineRemoteNodes[i];
      if (!layerMap.has(rn.layerKey)) {
        const info = {
          layerKey: rn.layerKey,
          z: rn.layerZ,
          worldview: rn.worldview || (rn.layerZ < 0 ? 'fictional' : 'real'),
          targetKind: rn.themeNumber ? 'theme' : 'kb',
          themeLabel: rn.themeLabel || rn.layerKey,
          themeNumber: rn.themeNumber,
          kbNumber: rn.kbNumber,
          kbLabel: rn.kbLabel,
          isPrimary: false,
          nodeCount: 0,
        };
        layers.push(info);
        layerMap.set(rn.layerKey, info);
      }
      layerMap.get(rn.layerKey).nodeCount++;
    }

    const remoteNodes = inlineRemoteNodes.slice();
    const remoteNodeByEntityKey = new Map();
    for (let i = 0; i < remoteNodes.length; i++) {
      const rn = remoteNodes[i];
      remoteNodeByEntityKey.set(rn.layerKey + '|' + rn.entityId, rn);
    }

    const stagedRemoteEdges = [];
    const rawLayers = Array.isArray(d.layers) ? d.layers.slice(0, maxLayers) : [];
    for (let li = 0; li < rawLayers.length; li++) {
      const L = rawLayers[li];
      if (!L) continue;
      const wv = L.worldview || L.knowledge_type || 'fictional';
      const z = L.z != null ? +L.z : (L.layer_z != null ? +L.layer_z : (wv === 'fictional' ? -1 : 1));
      if (!Number.isFinite(z) || z === 0) continue;
      const tNum = L.theme_number != null ? String(L.theme_number) : (L.theme_id != null ? String(L.theme_id) : '');
      const kNum = L.target_kb_number != null ? String(L.target_kb_number)
        : (L.resolved_kb_number != null ? String(L.resolved_kb_number)
        : (L.kb_number != null ? String(L.kb_number)
        : (L.canonical_kb_number != null ? String(L.canonical_kb_number)
        : (L.resolved_kb_id != null ? String(L.resolved_kb_id) : ''))));
      const layerKey = L.layer_key ? String(L.layer_key) : ('z:' + z + ':' + (tNum || kNum || L.id || layers.length));
      const resolvedKbLabel = L.target_kb_label || L.resolved_kb_label || L.kb_label || L.canonical_kb_label || '';
      let layerInfo = layerMap.get(layerKey);
      if (!layerInfo) {
        layerInfo = {
          layerKey,
          z,
          worldview: wv,
          targetKind: L.target_kind || (tNum ? 'theme' : 'kb'),
          themeLabel: L.theme_label || L.label || resolvedKbLabel || layerKey,
          themeNumber: tNum,
          kbNumber: kNum,
          kbLabel: resolvedKbLabel,
          isPrimary: false,
          nodeCount: 0,
        };
        layers.push(layerInfo);
        layerMap.set(layerKey, layerInfo);
      }
      if (tNum) layerMap.set('theme:' + tNum, layerInfo);
      if (kNum) layerMap.set('kb:' + kNum, layerInfo);
      if (L.theme_id != null) layerMap.set('theme_id:' + L.theme_id, layerInfo);

      const lNodes = Array.isArray(L.nodes) ? L.nodes : (Array.isArray(L.entities) ? L.entities : []);
      const localToGlobalId = new Map();
      const cap = Math.min(lNodes.length, maxRemoteNodes);
      for (let j = 0; j < cap; j++) {
        const rn = lNodes[j];
        if (!rn || rn.id == null) continue;
        const rawId = String(rn.id);
        if (isSyntheticClusterId(rawId)) continue;
        const nid = existingIds.has(rawId) ? (layerKey + ':' + rawId) : rawId;
        existingIds.add(nid);
        localToGlobalId.set(rawId, nid);
        const rNode = {
          idx: -1,
          id: nid,
          entityId: rawId,
          label: rn.label != null ? String(rn.label) : (rn.name != null ? String(rn.name) : rawId),
          group: rn.group != null ? String(rn.group) : (rn.type != null ? String(rn.type) : 'Concept'),
          sources: Array.isArray(rn.sources) ? rn.sources.map(String) : [],
          obs: rn.obs != null ? String(rn.obs) : (rn.observation_preview != null ? String(rn.observation_preview) : (rn.summary != null ? String(rn.summary) : '')),
          createdAt: null,
          degree: rn.degree != null ? +rn.degree : 1,
          assertedDegree: 0,
          inferredDegree: 0,
          kbNumber: kNum,
          kbLabel: resolvedKbLabel,
          kbUrl: '',
          layerZ: z,
          layerKey,
          worldview: wv,
          unitWorldview: null,
          worldviewSource: null,
          mixed: false,
          isRemote: true,
          isRemoteAnchor: Boolean(rn.is_anchor || rn.isAnchor),
          themeLabel: layerInfo.themeLabel,
          themeNumber: tNum,
          orbitBand: -1,
          orbitIndex: -1,
          orbitSide: 0,
          hasContradiction: false,
          contradictionGroupIds: [],
          bridgeIndices: [],
        };
        remoteNodes.push(rNode);
        layerInfo.nodeCount++;
        remoteNodeByEntityKey.set(layerKey + '|' + rawId, rNode);
        if (tNum) remoteNodeByEntityKey.set('theme:' + tNum + '|' + rawId, rNode);
        if (kNum) remoteNodeByEntityKey.set('kb:' + kNum + '|' + rawId, rNode);
      }

      const lEdges = Array.isArray(L.edges) ? L.edges : (Array.isArray(L.relations) ? L.relations : []);
      for (let j = 0; j < lEdges.length; j++) {
        const re = lEdges[j];
        if (!re) continue;
        const rawF = String(re.from != null ? re.from : re.source_id);
        const rawT = String(re.to != null ? re.to : re.target_id);
        const gf = localToGlobalId.get(rawF);
        const gt = localToGlobalId.get(rawT);
        if (!gf || !gt || gf === gt) continue;
        stagedRemoteEdges.push({
          id: 'rem:' + layerKey + ':' + (re.id || (gf + '->' + gt)),
          from: gf,
          to: gt,
          label: re.label != null ? String(re.label) : (re.type != null ? String(re.type) : ''),
          isRemoteEdge: true,
          layerZ: z,
          layerKey,
        });
      }
    }

    const primaryIdSet = new Set(primaryNodes.map((n) => n.id));
    const stagedBridges = [];
    const rawBridges = Array.isArray(d.bridges) ? d.bridges : [];
    for (let bi = 0; bi < rawBridges.length; bi++) {
      const b = rawBridges[bi];
      if (!b) continue;
      const srcId = b.source_entity_id != null ? String(b.source_entity_id) : (b.from != null ? String(b.from) : '');
      if (!srcId || !primaryIdSet.has(srcId)) continue;
      const rawTgtId = String(b.resolved_target_entity_id || b.target_entity_id || b.to || b.target_norm_name || b.id || '');
      if (!rawTgtId) continue;
      const tThemeNum = b.target_theme_number != null ? String(b.target_theme_number) : (b.target_theme_id != null ? String(b.target_theme_id) : '');
      const tKbNum = b.target_kb_number != null ? String(b.target_kb_number) : (b.resolved_target_kb_number != null ? String(b.resolved_target_kb_number) : '');
      const lInfo = (b.layer_key && layerMap.get(String(b.layer_key)))
        || (tThemeNum && (layerMap.get('theme:' + tThemeNum) || layerMap.get('theme_id:' + tThemeNum)))
        || (tKbNum && layerMap.get('kb:' + tKbNum))
        || layers.find((l) => !l.isPrimary);
      if (!lInfo) continue;

      let tgtNode = remoteNodeByEntityKey.get(lInfo.layerKey + '|' + rawTgtId)
        || (tThemeNum ? remoteNodeByEntityKey.get('theme:' + tThemeNum + '|' + rawTgtId) : null)
        || (tKbNum ? remoteNodeByEntityKey.get('kb:' + tKbNum + '|' + rawTgtId) : null);

      if (!tgtNode && lInfo.nodeCount < maxRemoteNodes) {
        const nid = existingIds.has(rawTgtId) ? (lInfo.layerKey + ':' + rawTgtId) : rawTgtId;
        existingIds.add(nid);
        tgtNode = {
          idx: -1,
          id: nid,
          entityId: rawTgtId,
          label: b.target_name || b.target_norm_name || rawTgtId,
          group: b.target_entity_type || 'Concept',
          sources: [],
          obs: b.target_summary || b.summary || '',
          createdAt: null,
          degree: 1,
          assertedDegree: 0,
          inferredDegree: 0,
          kbNumber: String(b.resolved_target_kb_number || b.target_kb_number || lInfo.kbNumber || ''),
          kbLabel: lInfo.kbLabel || '',
          kbUrl: '',
          layerZ: lInfo.z,
          layerKey: lInfo.layerKey,
          worldview: b.target_worldview || lInfo.worldview,
          unitWorldview: null,
          worldviewSource: null,
          mixed: false,
          isRemote: true,
          isRemoteAnchor: true,
          themeLabel: b.target_theme_label || lInfo.themeLabel,
          themeNumber: tThemeNum || lInfo.themeNumber,
          orbitBand: -1,
          orbitIndex: -1,
          orbitSide: 0,
          hasContradiction: false,
          contradictionGroupIds: [],
          bridgeIndices: [],
        };
        remoteNodes.push(tgtNode);
        lInfo.nodeCount++;
        remoteNodeByEntityKey.set(lInfo.layerKey + '|' + rawTgtId, tgtNode);
      }
      if (!tgtNode) continue;
      tgtNode.isRemoteAnchor = true;

      const edgeId = 'bridge:' + (b.id || (srcId + '->' + tgtNode.id));
      const bridgeMeta = {
        id: edgeId,
        bridgeId: b.id != null ? String(b.id) : edgeId,
        sourceEntityId: srcId,
        sourceIdx: -1,
        targetNodeId: tgtNode.id,
        targetIdx: -1,
        targetEntityId: tgtNode.entityId || rawTgtId,
        targetName: tgtNode.label,
        targetType: tgtNode.group,
        targetZ: lInfo.z,
        layerKey: lInfo.layerKey,
        sourceWorldview: b.source_worldview || primaryLayer.worldview,
        targetWorldview: b.target_worldview || lInfo.worldview,
        themeLabel: b.target_theme_label || lInfo.themeLabel,
        themeNumber: tThemeNum || lInfo.themeNumber,
        kbNumber: String(b.resolved_target_kb_number || b.target_kb_number || lInfo.kbNumber || ''),
        kbLabel: lInfo.kbLabel || '',
        bridgeKind: b.bridge_kind || b.kind || 'about_work',
        origin: b.origin || 'manual',
        summary: b.target_summary || b.summary || tgtNode.obs || '',
        rationale: b.rationale || '',
      };
      stagedBridges.push(bridgeMeta);
    }

    // Final node array: primary z=0 first, remote z!=0 after.
    const nodes = primaryNodes.concat(remoteNodes);
    const primaryCount = primaryNodes.length;
    const remoteCount = remoteNodes.length;
    const byId = new Map();
    const indexOf = new Map();

    for (let i = 0; i < nodes.length; i++) {
      nodes[i].idx = i;
      byId.set(nodes[i].id, nodes[i]);
      indexOf.set(nodes[i].id, i);
    }

    // Normalize edges (primary + inline remote + staged layer remote + staged bridges).
    const edges = [];
    const edgeById = new Map();
    const usedEdgeIds = new Set();

    function pushEdge(rawEdge) {
      const fromId = String(rawEdge.from != null ? rawEdge.from : rawEdge.source_id);
      const toId = String(rawEdge.to != null ? rawEdge.to : rawEdge.target_id);
      if (!fromId || !toId || isSyntheticClusterId(fromId) || isSyntheticClusterId(toId)) return null;
      const fromIdx = indexOf.get(fromId);
      const toIdx = indexOf.get(toId);
      if (fromIdx == null || toIdx == null || fromIdx === toIdx) return null;

      let eid = rawEdge.id != null ? String(rawEdge.id) : (fromId + '->' + toId + ':' + (rawEdge.label || rawEdge.type || ''));
      if (isSyntheticClusterId(eid)) return null;
      if (usedEdgeIds.has(eid)) eid = eid + '#' + edges.length;
      usedEdgeIds.add(eid);

      const fromNode = nodes[fromIdx];
      const toNode = nodes[toIdx];
      const isBridge = Boolean(rawEdge.isBridge || (fromNode.isRemote !== toNode.isRemote));
      const isRemoteEdge = !isBridge && Boolean(rawEdge.isRemoteEdge || (fromNode.isRemote && toNode.isRemote));
      const isInferred = Boolean(rawEdge.inferred);
      const isProvisional = Boolean(rawEdge.provisional);
      const a = fromIdx < toIdx ? fromIdx : toIdx;
      const b = fromIdx < toIdx ? toIdx : fromIdx;

      const edge = {
        idx: edges.length,
        id: eid,
        propositionId: rawEdge.proposition_id != null ? String(rawEdge.proposition_id) : (rawEdge.propositionId != null ? String(rawEdge.propositionId) : null),
        from: fromId,
        to: toId,
        fromIdx,
        toIdx,
        pairKey: a + ':' + b,
        label: rawEdge.label != null ? String(rawEdge.label) : (rawEdge.type != null ? String(rawEdge.type) : ''),
        arrows: rawEdge.arrows || 'to',
        provisional: isProvisional,
        inferred: isInferred,
        origin: rawEdge.origin != null ? String(rawEdge.origin) : (isInferred ? 'rule_inferred' : 'asserted'),
        ruleId: rawEdge.rule_id != null ? String(rawEdge.rule_id) : (rawEdge.ruleId != null ? String(rawEdge.ruleId) : null),
        validFrom: rawEdge.valid_from != null ? String(rawEdge.valid_from) : (rawEdge.validFrom != null ? String(rawEdge.validFrom) : null),
        validTo: rawEdge.valid_to != null ? String(rawEdge.valid_to) : (rawEdge.validTo != null ? String(rawEdge.validTo) : null),
        contradictionGroupId: rawEdge.contradiction_group_id != null ? String(rawEdge.contradiction_group_id) : (rawEdge.contradictionGroupId != null ? String(rawEdge.contradictionGroupId) : null),
        sources: Array.isArray(rawEdge.sources) ? rawEdge.sources.map(String) : [],
        dashes: rawEdge.dashes != null ? rawEdge.dashes : (isBridge ? [6, 6] : (isInferred || isProvisional ? [6, 4] : false)),
        isBridge,
        isRemoteEdge,
        layerZ: isRemoteEdge ? fromNode.layerZ : 0,
        layerKey: isRemoteEdge ? fromNode.layerKey : 'z:0',
        worldview: rawEdge.worldview || null,
        worldviewDisputed: Boolean(rawEdge.worldview_disputed || rawEdge.worldviewDisputed),
        bridgeMeta: rawEdge.bridgeMeta || null,
      };
      edges.push(edge);
      edgeById.set(edge.id, edge);
      return edge;
    }

    for (let i = 0; i < rawEdges.length; i++) {
      if (rawEdges[i]) pushEdge(rawEdges[i]);
    }
    for (let i = 0; i < stagedRemoteEdges.length; i++) {
      pushEdge(stagedRemoteEdges[i]);
    }

    const bridges = [];
    for (let i = 0; i < stagedBridges.length; i++) {
      const bm = stagedBridges[i];
      const sIdx = indexOf.get(bm.sourceEntityId);
      const tIdx = indexOf.get(bm.targetNodeId);
      if (sIdx == null || tIdx == null) continue;
      bm.sourceIdx = sIdx;
      bm.targetIdx = tIdx;
      const edge = pushEdge({
        id: bm.id,
        from: bm.sourceEntityId,
        to: bm.targetNodeId,
        label: bm.bridgeKind,
        isBridge: true,
        dashes: [6, 6],
        bridgeMeta: bm,
      });
      if (edge) {
        const bIdx = bridges.length;
        bridges.push(bm);
        nodes[sIdx].bridgeIndices.push(bIdx);
        nodes[tIdx].bridgeIndices.push(bIdx);
      }
    }

    // Collect portal targets & remote intra-layer edges (including inline bridge edges).
    const portalTargets = Array.from({ length: nodes.length }, () => []);
    const remoteEdges = [];
    let assertedEdges = 0;
    let inferredEdges = 0;
    let primaryEdgeCount = 0;

    for (let i = 0; i < edges.length; i++) {
      const e = edges[i];
      if (e.isBridge) {
        const u = nodes[e.fromIdx];
        const v = nodes[e.toIdx];
        if (!u.isRemote && v.isRemote) {
          v.isRemoteAnchor = true;
          if (!portalTargets[e.toIdx].includes(e.fromIdx)) portalTargets[e.toIdx].push(e.fromIdx);
        } else if (u.isRemote && !v.isRemote) {
          u.isRemoteAnchor = true;
          if (!portalTargets[e.fromIdx].includes(e.toIdx)) portalTargets[e.fromIdx].push(e.toIdx);
        }
        continue;
      }
      if (e.isRemoteEdge) {
        remoteEdges.push([e.fromIdx, e.toIdx, i]);
        continue;
      }
      primaryEdgeCount++;
      if (e.inferred) {
        inferredEdges++;
        nodes[e.fromIdx].inferredDegree++;
        nodes[e.toIdx].inferredDegree++;
      } else {
        assertedEdges++;
        nodes[e.fromIdx].assertedDegree++;
        nodes[e.toIdx].assertedDegree++;
      }
    }

    // Build primary CSR adjacency, pairEdges, and compute accurate degrees.
    const { csrAdj, pairEdges, uniqueDeg } = buildPrimaryAdjacency(primaryCount, edges);
    let maxDegree = 0;
    for (let i = 0; i < primaryCount; i++) {
      const computedDeg = nodes[i].assertedDegree + nodes[i].inferredDegree;
      if (computedDeg > 0 || rawEdges.length > 0) nodes[i].degree = Math.max(uniqueDeg[i], computedDeg);
      if (nodes[i].degree > maxDegree) maxDegree = nodes[i].degree;
    }

    // Assign HD11 outer orbits (band 0 dyads, band 1 isolates) on primary z=0 graph.
    assignOuterOrbits(nodes, primaryCount, csrAdj);

    // Build docToNodes & nodeDocSet (primary nodes & primary edges).
    const docToNodeSets = new Map();
    const nodeDocSet = Array.from({ length: nodes.length }, () => new Set());
    function registerDoc(docId, nodeIdx) {
      if (!docId) return;
      const key = String(docId);
      nodeDocSet[nodeIdx].add(key);
      let s = docToNodeSets.get(key);
      if (!s) {
        s = new Set();
        docToNodeSets.set(key, s);
      }
      s.add(nodeIdx);
    }
    for (let i = 0; i < primaryCount; i++) {
      const srcs = nodes[i].sources;
      for (let k = 0; k < srcs.length; k++) registerDoc(srcs[k], i);
    }
    for (let i = 0; i < edges.length; i++) {
      const e = edges[i];
      if (e.isBridge || e.isRemoteEdge) continue;
      for (let k = 0; k < e.sources.length; k++) {
        registerDoc(e.sources[k], e.fromIdx);
        registerDoc(e.sources[k], e.toIdx);
      }
    }
    const docToNodes = new Map();
    for (const [docId, set] of docToNodeSets) {
      docToNodes.set(docId, Array.from(set).sort((a, b) => a - b));
    }

    // Build contradictionGroups map.
    const contradictionGroups = new Map();
    for (let i = 0; i < edges.length; i++) {
      const e = edges[i];
      if (e.isBridge || e.isRemoteEdge || !e.contradictionGroupId) continue;
      const gid = e.contradictionGroupId;
      let grp = contradictionGroups.get(gid);
      if (!grp) {
        grp = { id: gid, edgeIdxs: [], nodeSet: new Set(), predicates: new Set() };
        contradictionGroups.set(gid, grp);
      }
      grp.edgeIdxs.push(i);
      grp.nodeSet.add(e.fromIdx);
      grp.nodeSet.add(e.toIdx);
      if (e.label) grp.predicates.add(e.label);
      nodes[e.fromIdx].hasContradiction = true;
      nodes[e.toIdx].hasContradiction = true;
      if (!nodes[e.fromIdx].contradictionGroupIds.includes(gid)) nodes[e.fromIdx].contradictionGroupIds.push(gid);
      if (!nodes[e.toIdx].contradictionGroupIds.includes(gid)) nodes[e.toIdx].contradictionGroupIds.push(gid);
    }
    const normalizedContradictions = new Map();
    for (const [gid, grp] of contradictionGroups) {
      normalizedContradictions.set(gid, {
        id: gid,
        edgeIdxs: grp.edgeIdxs,
        nodeIdxs: Array.from(grp.nodeSet).sort((a, b) => a - b),
        predicates: Array.from(grp.predicates),
      });
    }

    layers.sort((a, b) => b.z - a.z);

    const model = {
      nodes,
      edges,
      byId,
      edgeById,
      indexOf,
      primaryCount,
      remoteCount,
      csrAdj,
      csrStart: csrAdj.start,
      csrNeighbors: csrAdj.neighbors,
      csrEdgeIdx: csrAdj.edgeIdx,
      docToNodes,
      nodeDocSet,
      pairEdges,
      layers,
      bridges,
      portalTargets,
      remoteEdges,
      contradictionGroups: normalizedContradictions,
      surfaceKind,
      kbNumber,
      themeNumber,
      themeLabel,
      knowledgeBases: Array.isArray(d.knowledge_bases) ? d.knowledge_bases.slice() : [],
      canEditWorldview: Boolean(d.can_edit_worldview),
      stats: {
        nodes: nodes.length,
        primaryNodes: primaryCount,
        remoteNodes: remoteCount,
        edges: edges.length,
        primaryEdges: primaryEdgeCount,
        assertedEdges,
        inferredEdges,
        maxDegree,
        documents: docToNodes.size,
        contradictionGroups: normalizedContradictions.size,
        layers: layers.length,
        bridges: bridges.length,
        knowledgeBases: Array.isArray(d.knowledge_bases) ? d.knowledge_bases.length : 0,
      },
    };
    return model;
  }

  function withUpdatedNodeLabel(model, id, name) {
    if (!model || id == null) return model;
    const key = String(id);
    const idx = model.indexOf.get(key);
    if (idx == null) return model;
    const nextNodes = model.nodes.slice();
    const updated = Object.assign({}, nextNodes[idx], { label: String(name || '') });
    nextNodes[idx] = updated;
    const nextById = new Map(model.byId);
    nextById.set(key, updated);
    return Object.assign({}, model, { nodes: nextNodes, byId: nextById });
  }

  CG.Model = {
    normalizeGraphPayload,
    normalizePayload: normalizeGraphPayload,
    withUpdatedNodeLabel,
    detectSurfaceKind,
    buildPrimaryAdjacency,
  };
  CG.normalizeGraphPayload = normalizeGraphPayload;
})(typeof window !== 'undefined' ? window : globalThis);

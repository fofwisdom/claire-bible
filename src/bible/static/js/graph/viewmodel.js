/**
 * Claire Graph Engine - Pure declarative ViewModel (SceneSpec projector).
 * Projects (GraphModel, GraphIntelligence, GraphViewState, themeTokens) -> SceneSpec across all 5 lenses
 * (map, focus, bridge, contradiction, discovery), 2.5D cross-layer portal overlay, ordered Thought Trail,
 * search emphasis without cl_ hacks, HD12 single entity-type hue, and zero-dead-end leaf/isolated escapes.
 */
(function (global) {
  'use strict';
  const CG = (global.ClaireGraph = global.ClaireGraph || {});
  const {
    clamp,
    smoothstep,
    hash32,
    hashSigned,
    mixColor,
    parseColor,
    colorForType,
    resolveThemeTokens,
    LENSES,
    SHAPE_CIRCLE,
    SHAPE_SQUARE,
  } = CG;

  // --proto violet hue for inferred edges (HD12 semantic dashed inference).
  const PROTO_LIGHT = parseColor('#7c3aed');
  const PROTO_DARK = parseColor('#a78bfa');
  const inferredEdgeColor = (theme) => (theme && theme.isDark ? PROTO_DARK : PROTO_LIGHT);

  let sceneVersionCounter = 0;

  function lbl(state, key, fallback, vars) {
    const raw = (state && state.labels && typeof state.labels[key] === 'string') ? state.labels[key] : fallback;
    if (!vars) return raw;
    return raw.replace(/\{(\w+)\}/g, (_, k) => (vars[k] != null ? String(vars[k]) : ''));
  }

  // Build deterministic MST constellation preview inside a collapsed unit_supernode (strict HD12 entity-type colors).
  function buildSupernodeConstellation(model, intel, visMembers, anchorIdx) {
    const K = clamp(Math.round(3 + Math.sqrt(visMembers.length)), 4, 9);
    const imp = intel && intel.importance ? intel.importance : null;
    const ranked = visMembers.filter((idx) => idx !== anchorIdx);
    ranked.sort((a, b) => {
      const ia = imp ? imp[a] : 0;
      const ib = imp ? imp[b] : 0;
      if (Math.abs(ib - ia) > 1e-6) return ib - ia;
      const da = model.nodes[a].degree || 0;
      const db = model.nodes[b].degree || 0;
      if (db !== da) return db - da;
      return hash32(model.nodes[a].id, 41) - hash32(model.nodes[b].id, 41);
    });

    const chosen = [anchorIdx];
    for (let i = 0; i < ranked.length && chosen.length < K; i++) chosen.push(ranked[i]);

    // Extract real world coords if available and well-spread; else deterministic golden-angle scatter.
    const sc = intel && intel.serverLayoutCoords && intel.serverLayoutCoords.valid ? intel.serverLayoutCoords : null;
    const rawPts = [];
    let validCoords = 0;
    for (let i = 0; i < chosen.length; i++) {
      const idx = chosen[i];
      const nd = model.nodes[idx];
      let wx = NaN;
      let wy = NaN;
      if (sc && sc.valid[idx] && Number.isFinite(sc.x[idx]) && Number.isFinite(sc.y[idx])) {
        wx = sc.x[idx];
        wy = sc.y[idx];
      } else if (Number.isFinite(nd.homeX) && Number.isFinite(nd.homeY)) {
        wx = nd.homeX;
        wy = nd.homeY;
      } else if (Number.isFinite(nd.x) && Number.isFinite(nd.y)) {
        wx = nd.x;
        wy = nd.y;
      }
      if (Number.isFinite(wx) && Number.isFinite(wy)) {
        rawPts.push([wx, wy]);
        validCoords++;
      } else {
        rawPts.push([NaN, NaN]);
      }
    }

    const pos = new Array(chosen.length);
    let usedReal = false;
    if (validCoords === chosen.length && chosen.length >= 2) {
      let cx = 0;
      let cy = 0;
      for (let i = 0; i < rawPts.length; i++) {
        cx += rawPts[i][0];
        cy += rawPts[i][1];
      }
      cx /= rawPts.length;
      cy /= rawPts.length;
      let maxR = 0;
      for (let i = 0; i < rawPts.length; i++) {
        const d = Math.hypot(rawPts[i][0] - cx, rawPts[i][1] - cy);
        if (d > maxR) maxR = d;
      }
      if (maxR > 1e-3) {
        usedReal = true;
        const scale = 0.72 / maxR;
        for (let i = 0; i < rawPts.length; i++) {
          pos[i] = [(rawPts[i][0] - cx) * scale, (rawPts[i][1] - cy) * scale];
        }
      }
    }

    const minSep = usedReal ? 0.24 : 0.26;
    if (!usedReal) {
      const goldenAngle = 2.399963229728653;
      const baseTheta = (hash32(model.nodes[anchorIdx].id, 17) % 628) / 100;
      pos[0] = [0, 0];
      for (let i = 1; i < chosen.length; i++) {
        const ang = baseTheta + i * goldenAngle;
        const rad = clamp(0.28 + 0.42 * Math.sqrt(i / Math.max(1, chosen.length - 1)), 0.26, 0.72);
        pos[i] = [Math.cos(ang) * rad, Math.sin(ang) * rad];
      }
    }

    // Light deterministic overlap separation inside normalized disk [-0.72, 0.72].
    for (let pass = 0; pass < 8; pass++) {
      for (let i = 0; i < pos.length; i++) {
        for (let j = i + 1; j < pos.length; j++) {
          let dx = pos[j][0] - pos[i][0];
          let dy = pos[j][1] - pos[i][1];
          let d = Math.hypot(dx, dy);
          if (d >= minSep) continue;
          if (d < 1e-4) {
            const a = ((i + 1) * 1.618 + j) % 6.283;
            dx = Math.cos(a);
            dy = Math.sin(a);
            d = 1;
          }
          const push = (minSep - d) * 0.5;
          const nx = dx / d;
          const ny = dy / d;
          pos[i][0] -= nx * push;
          pos[i][1] -= ny * push;
          pos[j][0] += nx * push;
          pos[j][1] += ny * push;
        }
      }
      for (let i = 0; i < pos.length; i++) {
        const r = Math.hypot(pos[i][0], pos[i][1]);
        if (r > 0.72) {
          pos[i][0] *= 0.72 / r;
          pos[i][1] *= 0.72 / r;
        }
      }
    }

    const previewDots = chosen.map((idx, slot) => {
      const nx = pos[slot][0];
      const ny = pos[slot][1];
      return {
        nx,
        ny,
        ang: Math.atan2(ny, nx),
        rFrac: Math.hypot(nx, ny),
        colorRgba: colorForType(model.nodes[idx].group),
        isAnchor: idx === anchorIdx,
      };
    });

    // Prim's MST constellation edges over the K stars (weight * 0.35 if real intra-unit edge exists).
    const previewEdges = [];
    const nStars = chosen.length;
    if (nStars >= 2) {
      const inTree = new Uint8Array(nStars);
      const minW = new Float64Array(nStars).fill(Infinity);
      const parent = new Int32Array(nStars).fill(-1);
      const isRealLink = new Uint8Array(nStars);
      minW[0] = 0;
      const hasEdge = (aIdx, bIdx) => {
        const pk = aIdx < bIdx ? (aIdx + ':' + bIdx) : (bIdx + ':' + aIdx);
        return model.pairEdges && model.pairEdges.has(pk);
      };
      for (let iter = 0; iter < nStars; iter++) {
        let u = -1;
        let best = Infinity;
        for (let i = 0; i < nStars; i++) {
          if (!inTree[i] && minW[i] < best) {
            best = minW[i];
            u = i;
          }
        }
        if (u < 0) break;
        inTree[u] = 1;
        if (parent[u] >= 0) {
          previewEdges.push([parent[u], u, Boolean(isRealLink[u])]);
        }
        for (let v = 0; v < nStars; v++) {
          if (inTree[v]) continue;
          const d = Math.hypot(pos[v][0] - pos[u][0], pos[v][1] - pos[u][1]);
          const real = hasEdge(chosen[u], chosen[v]);
          const w = real ? d * 0.35 : d;
          if (w < minW[v]) {
            minW[v] = w;
            parent[v] = u;
            isRealLink[v] = real ? 1 : 0;
          }
        }
      }
    }

    return { previewDots, previewEdges };
  }

  function contradictionGroupTitle(model, grp) {
    if (grp && Array.isArray(grp.assertions) && grp.assertions.length) {
      const a = grp.assertions[0];
      if (a && a.fromLabel && a.toLabel) return a.fromLabel + ' \u2194 ' + a.toLabel;
    }
    if (grp && Array.isArray(grp.nodeIdxs) && grp.nodeIdxs.length >= 2) {
      const n0 = model.nodes[grp.nodeIdxs[0]];
      const n1 = model.nodes[grp.nodeIdxs[1]];
      if (n0 && n1) return n0.label + ' \u2194 ' + n1.label;
    }
    if (grp && Array.isArray(grp.nodeIdxs) && grp.nodeIdxs.length === 1) {
      const n0 = model.nodes[grp.nodeIdxs[0]];
      if (n0) return n0.label;
    }
    return '';
  }

  function resolveLodTier(zoomScale) {
    const z = Number.isFinite(+zoomScale) ? +zoomScale : 1;
    if (z < 0.35) return 'allsky';
    if (z < 0.9) return 'constellation';
    return 'starsystem';
  }

  function createDefaultState(overrides) {
    return Object.assign(
      {
        lens: 'map',
        mapViewMode: 'atlas',
        expandedUnitIds: [],
        fitExpandedUnitId: null,
        allowMetaFit: false,
        strengthTier: 'balanced',
        minDeg: 0,
        showInferred: true,
        inferredOrigin: 'all',
        relFilter: null,
        hasRelFilter: false,
        activeDoc: null,
        searchQuery: '',
        searchMatchIds: null,
        selectedNodeId: null,
        selectedEdgeIds: null,
        hoveredNodeId: null,
        deeplinkExemptId: null,
        focusAnchorId: null,
        focusHistory: [],
        focusPage: 0,
        focusRing1Limit: 6,
        bridgeSourceId: null,
        bridgeTargetId: null,
        activePathIdx: 0,
        activeContradictionGroupId: null,
        witnessNodeIds: null,
        witnessEdgeIds: null,
        discoveryScopeUnitId: null,
        trail: [],
        elevationMode: false,
        layerVisibility: null,
        layerFocusZ: null,
        themeKbFilter: null,
        zoomScale: 1,
        viewportWidth: 1200,
        viewportHeight: 760,
        reducedMotion: false,
        showUnitContours: false,
        similarityData: null,
        similarityMap: null,
        transitionKind: 'morph',
        pivotFromId: null,
        pivotToId: null,
      },
      overrides || {}
    );
  }

  function normalizeState(raw) {
    const s = createDefaultState(raw);
    if (!LENSES.includes(s.lens)) s.lens = 'map';
    s.mapViewMode = s.mapViewMode === 'meta' ? 'meta' : 'atlas';
    if (Array.isArray(s.expandedUnitIds)) {
      const seenU = new Set();
      const cleaned = [];
      for (let i = 0; i < s.expandedUnitIds.length; i++) {
        const uid = Number(s.expandedUnitIds[i]);
        if (Number.isFinite(uid) && !seenU.has(uid)) {
          seenU.add(uid);
          cleaned.push(uid);
        }
      }
      s.expandedUnitIds = cleaned;
    } else {
      s.expandedUnitIds = [];
    }
    if (s.strengthTier !== 'all' && s.strengthTier !== 'balanced' && s.strengthTier !== 'core') s.strengthTier = 'balanced';
    s.minDeg = Math.max(0, Number(s.minDeg) || 0);
    s.focusPage = Math.max(0, s.focusPage | 0);
    s.focusRing1Limit = clamp(s.focusRing1Limit != null ? (s.focusRing1Limit | 0) : 6, 4, 8);
    s.activePathIdx = Math.max(0, s.activePathIdx | 0);
    s.trail = Array.isArray(s.trail) ? s.trail : [];
    s.focusHistory = Array.isArray(s.focusHistory) ? s.focusHistory : [];
    s.witnessNodeIds = Array.isArray(s.witnessNodeIds) ? s.witnessNodeIds.map(String) : null;
    s.witnessEdgeIds = Array.isArray(s.witnessEdgeIds) ? s.witnessEdgeIds.map(String) : null;
    return s;
  }

  function resolveNodeIdx(model, id) {
    if (id == null) return -1;
    const idx = model.indexOf.get(String(id));
    return idx != null && idx < model.primaryCount ? idx : -1;
  }

  function pickDefaultAnchorIdx(model, intel, state) {
    const candidates = [state.focusAnchorId, state.selectedNodeId, state.deeplinkExemptId];
    for (let i = 0; i < candidates.length; i++) {
      const idx = resolveNodeIdx(model, candidates[i]);
      if (idx >= 0) return idx;
    }
    if (intel && intel.units && intel.units.length && intel.units[0].anchorIdx >= 0) {
      return intel.units[0].anchorIdx;
    }
    if (!model.primaryCount) return -1;
    let best = 0;
    for (let i = 1; i < model.primaryCount; i++) {
      if (model.nodes[i].degree > model.nodes[best].degree) best = i;
    }
    return best;
  }

  // 00d13be9 crisp node radius scale (3.0 - 9.0 px).
  function nodeRadiusFor(model, intel, idx) {
    const node = model.nodes[idx];
    if (node.isRemote) return node.isRemoteAnchor ? 6.5 : 4.5;
    const d = Math.max(0, node.degree || 0);
    if (d <= 1) return 3;
    if (d === 2) return 3.5;
    return Math.min(9, 3.5 + Math.sqrt(d) * 0.55);
  }

  function edgeMatchesInferredAndRelFilter(edge, state) {
    const isInferred = Boolean(edge.inferred);
    if (!state.showInferred && isInferred) return false;
    const originMode = state.inferredOrigin || 'all';
    const ruleId = String(edge.ruleId || edge.rule_id || '');
    if (originMode === 'asserted' && isInferred) return false;
    if (originMode === 'symmetry' && (!isInferred || (ruleId !== 'RULE_SYMMETRY' && edge.origin !== 'symmetry'))) return false;
    if (originMode === 'transitivity' && (!isInferred || (!ruleId.startsWith('RULE_TRANSITIVE') && edge.origin !== 'transitivity'))) return false;
    if (state.relFilter) {
      if (state.relFilter instanceof Set) {
        if (!state.relFilter.has(edge.label)) return false;
      } else if (Array.isArray(state.relFilter)) {
        if (!state.relFilter.includes(edge.label)) return false;
      } else if (edge.label !== state.relFilter) {
        return false;
      }
    }
    return true;
  }

  function buildTrailLookup(model, trail) {
    const nodeStep = new Map();
    const edgeSteps = new Set();
    const pairSteps = new Set();
    const steps = [];
    for (let i = 0; i < trail.length; i++) {
      const item = trail[i];
      if (!item) continue;
      const id = typeof item === 'string' ? item : item.id;
      const idx = resolveNodeIdx(model, id);
      if (idx < 0) continue;
      if (!nodeStep.has(idx)) nodeStep.set(idx, steps.length + 1);
      const prevIdx = steps.length ? steps[steps.length - 1].idx : -1;
      const viaEdgeId = typeof item === 'object' && item.viaEdgeId ? String(item.viaEdgeId) : null;
      if (viaEdgeId) edgeSteps.add(viaEdgeId);
      if (prevIdx >= 0 && prevIdx !== idx) {
        const pk = prevIdx < idx ? (prevIdx + ':' + idx) : (idx + ':' + prevIdx);
        pairSteps.add(pk);
      }
      steps.push({
        step: steps.length + 1,
        idx,
        id: model.nodes[idx].id,
        label: model.nodes[idx].label,
        viaEdgeId,
        viaPredicate: typeof item === 'object' && item.viaPredicate ? String(item.viaPredicate) : '',
      });
    }
    return { nodeStep, edgeSteps, pairSteps, steps };
  }

  function computeDeadEndEscape(model, intel, anchorIdx) {
    if (anchorIdx < 0 || anchorIdx >= model.primaryCount) return null;
    const node = model.nodes[anchorIdx];
    if (node.degree > 1) return null;

    const sameDocPeers = [];
    const seen = new Set([anchorIdx]);
    const docs = model.nodeDocSet[anchorIdx];
    if (docs && docs.size) {
      for (const docId of docs) {
        const list = model.docToNodes.get(docId) || [];
        for (let k = 0; k < list.length; k++) {
          const cand = list[k];
          if (seen.has(cand)) continue;
          seen.add(cand);
          sameDocPeers.push({ idx: cand, id: model.nodes[cand].id, label: model.nodes[cand].label, docId, reason: 'shared_document' });
        }
      }
    }
    sameDocPeers.sort((a, b) => (model.nodes[b.idx].degree - model.nodes[a.idx].degree) || a.id.localeCompare(b.id));

    const sameTypePeers = [];
    if (sameDocPeers.length < 4) {
      for (let i = 0; i < model.primaryCount; i++) {
        if (seen.has(i)) continue;
        if (model.nodes[i].group === node.group) {
          sameTypePeers.push({ idx: i, id: model.nodes[i].id, label: model.nodes[i].label, reason: 'same_type' });
        }
      }
      sameTypePeers.sort((a, b) => (model.nodes[b.idx].degree - model.nodes[a.idx].degree) || a.id.localeCompare(b.id));
    }

    const twoHop = CG.Intelligence && CG.Intelligence.computeTwoHopCandidates
      ? CG.Intelligence.computeTwoHopCandidates(model, intel, anchorIdx, null, 3)
      : [];

    return {
      isLeafOrIsolated: true,
      kind: node.degree === 0 ? 'isolated' : 'leaf',
      entityId: node.id,
      sameDocPeers: sameDocPeers.slice(0, 5),
      sameTypePeers: sameTypePeers.slice(0, 4),
      twoHopSuggestions: twoHop.map((c) => ({ idx: c.targetIdx, id: c.targetId, label: c.label, score: c.score })),
    };
  }

  function makeBaseNodeSpec(model, intel, idx, theme) {
    const node = model.nodes[idx];
    const baseColor = colorForType(node.group);
    const isHub = !node.isRemote && intel && intel.isUnitHub && intel.isUnitHub[idx];
    const radius = nodeRadiusFor(model, intel, idx);
    return {
      idx,
      id: node.id,
      label: node.label,
      group: node.group,
      visible: false,
      alpha: 0,
      radius,
      shape: isHub ? SHAPE_SQUARE : SHAPE_CIRCLE,
      colorRgba: baseColor,
      ring: null,
      trailIndex: 0,
      labelPriority: 0,
      labelFontSize: 12,
      labelBold: false,
      labelMaxLines: 2,
      layerZ: node.layerZ,
      layerKey: node.layerKey,
      isRemote: node.isRemote,
      isRemoteAnchor: node.isRemoteAnchor,
      isSupernodeAnchor: false,
      supernodeUnitId: null,
      unitId: !node.isRemote && intel && intel.nodeToUnit ? intel.nodeToUnit[idx] : -1,
      pass: 0,
      themeBg: theme.bg,
    };
  }

  function makeBaseEdgeSpec(edge, theme) {
    const isInferred = Boolean(edge.inferred || edge.provisional);
    const isDashed = edge.isBridge ? [6, 6] : (isInferred ? [4, 4] : [0, 0]);
    const infCol = inferredEdgeColor(theme);
    return {
      idx: edge.idx,
      id: edge.id,
      fromIdx: edge.fromIdx,
      toIdx: edge.toIdx,
      visible: false,
      width: 0.75,
      alpha: 0,
      c0Rgba: isInferred ? infCol : theme.edgeBase,
      c1Rgba: isInferred ? infCol : theme.edgeBase,
      dashOn: isDashed[0],
      dashGap: isDashed[1],
      curveOffsetPx: 0,
      arrow: edge.arrows === 'to' || Boolean(edge.arrows),
      flowPacket: false,
      predicateLabel: '',
      isVirtualGap: false,
      isContradiction: Boolean(edge.contradictionGroupId),
      isBridge: edge.isBridge,
      isRemoteEdge: edge.isRemoteEdge,
      isUnitMetaBridge: false,
      metaBridge: null,
      layerZ: edge.layerZ,
      pass: 0,
    };
  }

  // =========================================================================
  // LENS 1: MAP (Option A - Canonical Frozen Atlas + Unit Hulls + 2.5D)
  // =========================================================================
  function projectMapScene(model, intel, state, theme, lodTier, trailInfo, nodeSpecs, edgeSpecs) {
    const n = model.primaryCount;
    const contours = [];
    const badges = [];
    const planes25D = [];
    const virtualEdges = [];

    const elevationMode = Boolean(state.elevationMode && model.bridges.length > 0);
    const layerVis = state.layerVisibility || {};
    const searchSet = new Set();
    if (state.searchMatchIds) {
      const list = state.searchMatchIds instanceof Set ? Array.from(state.searchMatchIds) : (Array.isArray(state.searchMatchIds) ? state.searchMatchIds : []);
      for (let i = 0; i < list.length; i++) {
        const idx = resolveNodeIdx(model, list[i]);
        if (idx >= 0) searchSet.add(idx);
      }
    }
    const hasSearch = searchSet.size > 0;
    const activeDocNodes = state.activeDoc && model.docToNodes.has(String(state.activeDoc))
      ? new Set(model.docToNodes.get(String(state.activeDoc)))
      : null;
    const hasActiveDoc = Boolean(activeDocNodes && activeDocNodes.size > 0);

    const selectedIdx = resolveNodeIdx(model, state.selectedNodeId);
    const hoveredIdx = resolveNodeIdx(model, state.hoveredNodeId);
    const deeplinkIdx = resolveNodeIdx(model, state.deeplinkExemptId);
    const highlightIdx = hoveredIdx >= 0 ? hoveredIdx : selectedIdx;

    // Exempt nodes that must never be hidden by minDeg or strengthTier.
    const exemptSet = new Set();
    if (selectedIdx >= 0) exemptSet.add(selectedIdx);
    if (deeplinkIdx >= 0) exemptSet.add(deeplinkIdx);
    for (const idx of trailInfo.nodeStep.keys()) exemptSet.add(idx);
    for (const idx of searchSet) exemptSet.add(idx);
    if (hasActiveDoc) {
      for (const idx of activeDocNodes) exemptSet.add(idx);
    }

    const visiblePrimary = new Uint8Array(n);
    let hiddenByFilter = 0;

    for (let i = 0; i < n; i++) {
      const node = model.nodes[i];
      if (state.themeKbFilter && node.kbNumber !== String(state.themeKbFilter)) {
        hiddenByFilter++;
        continue;
      }
      if (state.minDeg > 0 && node.degree < state.minDeg && !exemptSet.has(i)) {
        hiddenByFilter++;
        continue;
      }
      visiblePrimary[i] = 1;
    }

    // Highlight neighborhood around hovered/selected primary node.
    const neighborOfHighlight = new Set();
    if (highlightIdx >= 0) {
      neighborOfHighlight.add(highlightIdx);
      const { start, neighbors } = model.csrAdj;
      for (let k = start[highlightIdx]; k < start[highlightIdx + 1]; k++) neighborOfHighlight.add(neighbors[k]);
    }

    const crossPairSet = new Set();
    const topCrossBridgePairs = new Set();
    const macroUnitSet = new Set();
    if (intel && Array.isArray(intel.units)) {
      for (let u = 0; u < intel.units.length; u++) {
        if (intel.units[u].isMacro) macroUnitSet.add(intel.units[u].id);
      }
    }
    if (intel && intel.crossUnitEdges) {
      const perMacroPair = new Map();
      for (let k = 0; k < intel.crossUnitEdges.length; k++) {
        const ce = intel.crossUnitEdges[k];
        crossPairSet.add(ce.pairKey);
        if (topCrossBridgePairs.size < 40 && macroUnitSet.has(ce.unitU) && macroUnitSet.has(ce.unitV)) {
          const mpKey = ce.unitU < ce.unitV ? (ce.unitU + ':' + ce.unitV) : (ce.unitV + ':' + ce.unitU);
          const cnt = perMacroPair.get(mpKey) || 0;
          if (cnt < 3) {
            perMacroPair.set(mpKey, cnt + 1);
            topCrossBridgePairs.add(ce.pairKey);
          }
        }
      }
    }

    // Node styles on primary z=0.
    const tier = state.strengthTier;
    const isLargeCore = n >= 200 && tier === 'core';
    const pairStats = intel && intel.strength ? intel.strength.pairStats : null;

    // Option 3: Collapsed Thought-Unit Meta-Graph + In-Place Local Expansion.
    const macroUnitsList = (intel && Array.isArray(intel.units))
      ? intel.units.filter((u) => u.isMacro && u.anchorIdx >= 0)
      : [];
    const isMetaMode = Boolean(
      state.mapViewMode === 'meta' &&
      !hasSearch &&
      !hasActiveDoc &&
      !state.relFilter &&
      !state.hasRelFilter &&
      macroUnitsList.length > 0
    );
    const collapsedAnchorPos = isMetaMode ? {} : null;
    const activeAnchorByUnit = isMetaMode ? new Map() : null;
    const effectiveExpanded = new Set();
    let collapsedRemainderCount = 0;
    let metaBridgeCount = 0;
    const metaAnchorIds = [];
    let fitExpandedIds = [];

    if (isMetaMode) {
      const macroUnitIdSet = new Set(macroUnitsList.map((u) => u.id));
      const macroAnchorSet = new Set(macroUnitsList.map((u) => u.anchorIdx));
      for (let i = 0; i < state.expandedUnitIds.length; i++) {
        if (macroUnitIdSet.has(state.expandedUnitIds[i])) effectiveExpanded.add(state.expandedUnitIds[i]);
      }
      const autoExpandNode = (idx) => {
        if (idx < 0 || !intel.nodeToUnit) return;
        const uid = intel.nodeToUnit[idx];
        if (macroUnitIdSet.has(uid)) effectiveExpanded.add(uid);
      };
      for (const idx of trailInfo.nodeStep.keys()) autoExpandNode(idx);
      if (deeplinkIdx >= 0) autoExpandNode(deeplinkIdx);
      if (selectedIdx >= 0 && !macroAnchorSet.has(selectedIdx)) autoExpandNode(selectedIdx);
      if (elevationMode && Array.isArray(model.bridges)) {
        for (let bi = 0; bi < model.bridges.length; bi++) {
          const br = model.bridges[bi];
          if (br.sourceIdx != null && br.sourceIdx >= 0 && br.sourceIdx < n) autoExpandNode(br.sourceIdx);
          if (br.targetIdx != null && br.targetIdx >= 0 && br.targetIdx < n) autoExpandNode(br.targetIdx);
        }
      }

      const memberInMacro = new Uint8Array(n);
      const expandedMemberSet = new Set();
      const collapsedSupernodes = [];
      for (let u = 0; u < macroUnitsList.length; u++) {
        const unit = macroUnitsList[u];
        const visMembers = unit.members.filter((idx) => visiblePrimary[idx]);
        if (!visMembers.length) continue;
        for (let m = 0; m < visMembers.length; m++) memberInMacro[visMembers[m]] = 1;
        const isExpanded = effectiveExpanded.has(unit.id);
        let ux = unit.cx || 0;
        let uy = unit.cy || 0;
        if (ux === 0 && uy === 0 && intel.serverLayoutCoords && intel.serverLayoutCoords.valid) {
          const sc = intel.serverLayoutCoords;
          let sx = 0;
          let sy = 0;
          let cnt = 0;
          for (let m = 0; m < visMembers.length; m++) {
            const mIdx = visMembers[m];
            if (sc.valid[mIdx]) {
              sx += sc.x[mIdx];
              sy += sc.y[mIdx];
              cnt++;
            }
          }
          if (cnt > 0) {
            ux = sx / cnt;
            uy = sy / cnt;
          }
        }
        const activeAnchorIdx = visiblePrimary[unit.anchorIdx] ? unit.anchorIdx : visMembers[0];
        activeAnchorByUnit.set(unit.id, activeAnchorIdx);

        if (!isExpanded) {
          const orbR = clamp(56 + Math.sqrt(visMembers.length) * 20, 68, 165);
          collapsedSupernodes.push({ u, unit, visMembers, aIdx: activeAnchorIdx, ux, uy, orbR });
        } else {
          metaAnchorIds.push(model.nodes[visiblePrimary[unit.anchorIdx] ? unit.anchorIdx : visMembers[0]].id);
          const isFitTarget = state.fitExpandedUnitId != null && Number(state.fitExpandedUnitId) === unit.id;
          for (let m = 0; m < visMembers.length; m++) {
            const idx = visMembers[m];
            expandedMemberSet.add(idx);
            if (isFitTarget) fitExpandedIds.push(model.nodes[idx].id);
            const spec = nodeSpecs[idx];
            const node = model.nodes[idx];
            spec.visible = true;
            const imp = intel && intel.importance ? intel.importance[idx] : 0;
            const isHub = Boolean(intel && intel.isUnitHub && intel.isUnitHub[idx]);
            const isBridge = Boolean(intel && intel.isBridgeNode && intel.isBridgeNode[idx]);
            const isTrail = trailInfo.nodeStep.has(idx);
            const isSelected = idx === selectedIdx;
            const isHovered = idx === hoveredIdx;
            spec.trailIndex = isTrail ? trailInfo.nodeStep.get(idx) : 0;
            spec.alpha = 0.96;
            spec.pass = isSelected || isHovered || isTrail ? 1 : 0;
            if (isTrail) {
              spec.ring = { radiusOffset: 4.5, width: 2.4, colorRgba: theme.accent, alpha: 0.98, dashPeriod: 0, isTensionDouble: false, gapPx: 0 };
            } else if (node.hasContradiction && (isSelected || isHovered)) {
              spec.ring = { radiusOffset: 3.5, width: 1.7, colorRgba: theme.tensionRing, alpha: 0.88, dashPeriod: 5, isTensionDouble: true, gapPx: 2.5 };
            } else if (isSelected || isHovered) {
              spec.ring = { radiusOffset: 3.5, width: 2.2, colorRgba: theme.fg, alpha: 0.92, dashPeriod: 0, isTensionDouble: false, gapPx: 0 };
            } else if (isBridge) {
              spec.ring = { radiusOffset: 2.5, width: 1.2, colorRgba: theme.hullStrokeActive, alpha: 0.52, dashPeriod: 0, isTensionDouble: false, gapPx: 0 };
            }
            let prio = imp * 50 + (isHub ? 35 : 0) + (isBridge ? 18 : 0);
            if (isSelected || isHovered) prio = 100;
            else if (isTrail) prio = 95;
            spec.labelPriority = prio;
            spec.labelFontSize = Math.max(12, Math.round(12 + (isHub ? 2 : 0) + (isSelected || isHovered ? 1 : 0)));
            spec.labelBold = Boolean(isHub || isSelected || isHovered || isTrail);
            spec.labelMaxLines = isSelected || isHovered ? 2 : 1;
          }

          if (visMembers.length >= 2) {
            const fillFade = 1 - smoothstep((state.zoomScale - 0.7) / 0.45) * 0.65;
            const cid = 'unit_hull_' + unit.id;
            const subtext = typeof state.unitSubtextFn === 'function'
              ? state.unitSubtextFn(visMembers.length)
              : lbl(state, 'unitsMembers', '{count} entities', { count: visMembers.length });
            const badge = {
              id: 'badge_' + cid,
              contourId: cid,
              kind: 'unit_title',
              text: unit.label,
              subtext,
              unitId: unit.id,
              priority: 90,
            };
            contours.push({
              id: cid,
              kind: 'unit_hull',
              organic: true,
              hoverOnly: !state.showUnitContours,
              unitId: unit.id,
              space: 'world',
              memberIdxs: visMembers,
              padWorld: 26,
              padPx: 26,
              wx: ux,
              wy: uy,
              halfW: unit.rx || 0,
              halfH: unit.ry || 0,
              wz: 0,
              cornerR: 28,
              strokeWidth: 1.8,
              dashPeriod: 0,
              angleRad: 0,
              fillRgba: [theme.hullFillActive[0], theme.hullFillActive[1], theme.hullFillActive[2], theme.hullFillActive[3] * fillFade],
              strokeRgba: theme.hullStrokeActive,
              pass: 0,
              badge,
            });
            badges.push(badge);
          }
        }
      }

      if (collapsedSupernodes.length >= 2 && collapsedSupernodes.length <= 6 && CG.Layout && typeof CG.Layout.separateCompactMetaNodes === 'function') {
        CG.Layout.separateCompactMetaNodes(collapsedSupernodes, { gap: 96, passes: 24 });
      }
      for (let si = 0; si < collapsedSupernodes.length; si++) {
        const sn = collapsedSupernodes[si];
        const { u, unit, visMembers, aIdx, ux, uy, orbR } = sn;
        collapsedAnchorPos[aIdx] = [ux, uy];
        metaAnchorIds.push(model.nodes[aIdx].id);
        const spec = nodeSpecs[aIdx];
        spec.visible = true;
        spec.alpha = 1;
        spec.radius = clamp(9 + Math.sqrt(visMembers.length) * 1.15, 10, 18);
        spec.shape = SHAPE_SQUARE;
        spec.ring = {
          radiusOffset: 4,
          width: 1.5,
          colorRgba: theme.hullStrokeActive,
          alpha: 0.72,
          dashPeriod: 0,
          isTensionDouble: false,
          gapPx: 0,
        };
        spec.pass = 1;
        spec.isSupernodeAnchor = true;
        spec.supernodeUnitId = unit.id;
        spec.labelPriority = 0;
        spec.trailIndex = trailInfo.nodeStep.get(aIdx) || 0;

        // Build deterministic MST constellation preview inside the orb (strict HD12: entity type colors only).
        const { previewDots, previewEdges } = buildSupernodeConstellation(model, intel, visMembers, aIdx);

        const cid = 'unit_super_' + unit.id;
        const subtext = typeof state.unitSubtextFn === 'function'
          ? state.unitSubtextFn(visMembers.length)
          : lbl(state, 'unitsMembers', '{count} entities', { count: visMembers.length });
        const badge = {
          id: 'badge_' + cid,
          contourId: cid,
          kind: 'unit_supernode',
          text: unit.label,
          subtext,
          unitId: unit.id,
          previewDots,
          previewEdges,
          priority: 92 - u,
        };
        contours.push({
          id: cid,
          kind: 'unit_supernode',
          unitId: unit.id,
          space: 'world',
          memberIdxs: null,
          padPx: 0,
          wx: ux,
          wy: uy,
          halfW: orbR,
          halfH: orbR,
          wz: 0,
          cornerR: orbR,
          strokeWidth: 1.4,
          dashPeriod: 0,
          angleRad: 0,
          fillRgba: theme.hullFill,
          strokeRgba: theme.hullStroke,
          pass: 0,
          badge,
        });
        badges.push(badge);
      }

      const allMacroExpanded = macroUnitsList.length > 0 && effectiveExpanded.size >= macroUnitsList.length;
      if (allMacroExpanded) {
        for (let i = 0; i < n; i++) {
          if (!visiblePrimary[i] || memberInMacro[i]) continue;
          expandedMemberSet.add(i);
          const spec = nodeSpecs[i];
          const node = model.nodes[i];
          spec.visible = true;
          const imp = intel && intel.importance ? intel.importance[i] : 0;
          const isHub = Boolean(intel && intel.isUnitHub && intel.isUnitHub[i]);
          const isBridge = Boolean(intel && intel.isBridgeNode && intel.isBridgeNode[i]);
          const isTrail = trailInfo.nodeStep.has(i);
          const isSelected = i === selectedIdx;
          const isHovered = i === hoveredIdx;
          spec.trailIndex = isTrail ? trailInfo.nodeStep.get(i) : 0;
          spec.alpha = 0.94;
          spec.pass = isSelected || isHovered || isTrail ? 1 : 0;
          if (isTrail) {
            spec.ring = { radiusOffset: 4.5, width: 2.4, colorRgba: theme.accent, alpha: 0.98, dashPeriod: 0, isTensionDouble: false, gapPx: 0 };
          } else if (node.hasContradiction && (isSelected || isHovered)) {
            spec.ring = { radiusOffset: 3.5, width: 1.7, colorRgba: theme.tensionRing, alpha: 0.88, dashPeriod: 5, isTensionDouble: true, gapPx: 2.5 };
          } else if (isSelected || isHovered) {
            spec.ring = { radiusOffset: 3.5, width: 2.2, colorRgba: theme.fg, alpha: 0.92, dashPeriod: 0, isTensionDouble: false, gapPx: 0 };
          } else if (isBridge) {
            spec.ring = { radiusOffset: 2.5, width: 1.2, colorRgba: theme.hullStrokeActive, alpha: 0.52, dashPeriod: 0, isTensionDouble: false, gapPx: 0 };
          }
          let prio = imp * 50 + (isHub ? 35 : 0) + (isBridge ? 18 : 0);
          if (isSelected || isHovered) prio = 100;
          else if (isTrail) prio = 95;
          spec.labelPriority = prio;
          spec.labelFontSize = clamp(10.5 + (isHub ? 1.5 : 0) + (isSelected || isHovered ? 1.0 : 0), 10, 13.5);
          spec.labelBold = Boolean(isSelected || isHovered || isTrail);
          spec.labelMaxLines = isSelected || isHovered ? 2 : 1;
        }
        collapsedRemainderCount = 0;
      } else {
        for (let i = 0; i < n; i++) {
          if (visiblePrimary[i] && !memberInMacro[i]) collapsedRemainderCount++;
        }
      }

      // Render intra-unit edges for expanded units (and edges touching revealed remainder entities once all macro units are expanded).
      if (expandedMemberSet.size > 0) {
        const expandedUnitEdgeCounts = new Map();
        for (let eIdx = 0; eIdx < model.edges.length; eIdx++) {
          const e = model.edges[eIdx];
          if (e.isBridge || e.isRemoteEdge) continue;
          if (!expandedMemberSet.has(e.fromIdx) || !expandedMemberSet.has(e.toIdx)) continue;
          const uFrom = intel.nodeToUnit[e.fromIdx];
          const isRemainderEdge = allMacroExpanded && (!memberInMacro[e.fromIdx] || !memberInMacro[e.toIdx]);
          if (uFrom !== intel.nodeToUnit[e.toIdx] && !isRemainderEdge) continue;
          expandedUnitEdgeCounts.set(uFrom, (expandedUnitEdgeCounts.get(uFrom) || 0) + 1);
        }
        for (let eIdx = 0; eIdx < model.edges.length; eIdx++) {
          const e = model.edges[eIdx];
          if (e.isBridge || e.isRemoteEdge) continue;
          if (!expandedMemberSet.has(e.fromIdx) || !expandedMemberSet.has(e.toIdx)) continue;
          const uFrom = intel.nodeToUnit[e.fromIdx];
          const isRemainderEdge = allMacroExpanded && (!memberInMacro[e.fromIdx] || !memberInMacro[e.toIdx]);
          if (uFrom !== intel.nodeToUnit[e.toIdx] && !isRemainderEdge) continue;
          if (!edgeMatchesInferredAndRelFilter(e, state)) continue;
          const stat = pairStats ? pairStats.get(e.pairKey) : null;
          const isTrailEdge = trailInfo.edgeSteps.has(e.id) || trailInfo.pairSteps.has(e.pairKey);
          const touchesFocus = highlightIdx >= 0 && (e.fromIdx === highlightIdx || e.toIdx === highlightIdx);
          const unitEdgeTotal = expandedUnitEdgeCounts.get(uFrom) || 0;
          if (!isTrailEdge && !touchesFocus && unitEdgeTotal > 40) {
            if (tier === 'core' && stat && !stat.inCore) continue;
            if (tier === 'balanced' && stat && !stat.inBalanced) continue;
          }
          const spec = edgeSpecs[eIdx];
          spec.visible = true;
          const w = stat ? stat.weight : 1;
          const normW = clamp(Math.log1p(w) / Math.log1p(12), 0, 1);
          const cFromTint = mixColor(colorForType(model.nodes[e.fromIdx].group), theme.edgeBase, 0.55);
          const cFrom = colorForType(model.nodes[e.fromIdx].group);
          const cTo = colorForType(model.nodes[e.toIdx].group);
          const infCol = inferredEdgeColor(theme);
          spec.curveOffsetPx = 0;
          spec.flowPacket = !state.reducedMotion && e.fromIdx !== e.toIdx;
          if (e.inferred) {
            spec.dashOn = 4;
            spec.dashGap = 4;
          }
          if (isTrailEdge) {
            spec.width = 1.6;
            spec.c0Rgba = theme.accent;
            spec.c1Rgba = theme.accent;
            spec.alpha = 0.94;
            spec.pass = 1;
            spec.predicateLabel = e.label || '';
          } else if (touchesFocus) {
            spec.width = clamp(0.85 + normW * 0.45, 0.85, 1.3);
            spec.c0Rgba = e.inferred ? infCol : cFrom;
            spec.c1Rgba = e.inferred ? infCol : cTo;
            spec.alpha = 0.88;
            spec.pass = 1;
            spec.predicateLabel = e.label || '';
          } else {
            spec.width = clamp(0.65 + normW * 0.25, 0.65, 0.9);
            spec.alpha = e.inferred ? 0.34 : clamp(0.28 + normW * 0.14, 0.28, 0.42);
            spec.c0Rgba = e.inferred ? infCol : cFrom;
            spec.c1Rgba = e.inferred ? infCol : cTo;
          }
        }
      }

      // Render thick curved cross-unit meta-bridges (up to 12).
      const metaBridges = Array.isArray(intel.unitMetaBridges) ? intel.unitMetaBridges.slice(0, 12) : [];
      for (let k = 0; k < metaBridges.length; k++) {
        const mb = metaBridges[k];
        const aIdx = activeAnchorByUnit.has(mb.unitA) ? activeAnchorByUnit.get(mb.unitA) : mb.anchorAIdx;
        const bIdx = activeAnchorByUnit.has(mb.unitB) ? activeAnchorByUnit.get(mb.unitB) : mb.anchorBIdx;
        if (!nodeSpecs[aIdx] || !nodeSpecs[bIdx]) continue;
        if (!nodeSpecs[aIdx].visible || !nodeSpecs[bIdx].visible) continue;
        const touchesExpanded = effectiveExpanded.has(mb.unitA) || effectiveExpanded.has(mb.unitB);
        const sign = hashSigned(mb.id, 61) >= 0 ? 1 : -1;
        const c0 = colorForType(model.nodes[aIdx].group);
        const c1 = colorForType(model.nodes[bIdx].group);
        const countText = lbl(state, 'bridgeCount', '{count} links', { count: mb.edgeCount });
        virtualEdges.push({
          idx: -100 - k,
          id: mb.id,
          fromIdx: aIdx,
          toIdx: bIdx,
          visible: true,
          width: clamp(1.6 + Math.log1p(mb.edgeCount) * 1.05, 1.6, 4.4),
          alpha: touchesExpanded ? 0.84 : 0.48,
          c0Rgba: c0,
          c1Rgba: c1,
          dashOn: 0,
          dashGap: 0,
          curveOffsetPx: sign * clamp(28 + Math.log1p(mb.edgeCount) * 8, 26, 48),
          arrow: false,
          flowPacket: !state.reducedMotion,
          predicateLabel: mb.topPredicate ? (mb.topPredicate + ' \u00B7 ' + countText) : countText,
          isVirtualGap: false,
          isContradiction: false,
          isBridge: false,
          isRemoteEdge: false,
          isUnitMetaBridge: true,
          metaBridge: mb,
          layerZ: 0,
          pass: touchesExpanded ? 1 : 0,
        });
        metaBridgeCount++;
      }
    } else {
    for (let i = 0; i < n; i++) {
      if (!visiblePrimary[i]) continue;
      const spec = nodeSpecs[i];
      const node = model.nodes[i];
      spec.visible = true;
      const imp = intel && intel.importance ? intel.importance[i] : 0;
      const isHub = Boolean(intel && intel.isUnitHub && intel.isUnitHub[i]);
      const isBridge = Boolean(intel && intel.isBridgeNode && intel.isBridgeNode[i]);
      const isTrail = trailInfo.nodeStep.has(i);
      const isSearch = searchSet.has(i);
      const isActiveDoc = Boolean(hasActiveDoc && activeDocNodes.has(i));
      const isSelected = i === selectedIdx;
      const isHovered = i === hoveredIdx;
      const isOuterOrbit = (node.orbitBand != null && node.orbitBand >= 0) || Boolean(intel && intel.nodeOrbit && intel.nodeOrbit[i] !== 'unit');

      spec.trailIndex = isTrail ? trailInfo.nodeStep.get(i) : 0;
      spec.alpha = (isLargeCore && isOuterOrbit && !isSelected && !isHovered && !isTrail && !isSearch && !isActiveDoc) ? 0.3 : 0.94;
      spec.pass = 0;

      if (hasSearch) {
        if (isSearch) {
          spec.alpha = 1;
          spec.pass = 1;
          spec.ring = { radiusOffset: 4, width: 2.2, colorRgba: theme.accent, alpha: 0.95, dashPeriod: 0, isTensionDouble: false, gapPx: 0 };
        } else {
          spec.alpha = 0.16;
        }
      } else if (hasActiveDoc) {
        if (isActiveDoc) {
          spec.alpha = 1;
          spec.pass = 1;
          spec.ring = { radiusOffset: 4, width: 2.2, colorRgba: theme.accent, alpha: 0.95, dashPeriod: 0, isTensionDouble: false, gapPx: 0 };
        } else {
          spec.alpha = 0.16;
        }
      } else if (highlightIdx >= 0 && !neighborOfHighlight.has(i) && !isTrail) {
        spec.alpha = 0.24;
      }

      if (isTrail) {
        spec.alpha = 1;
        spec.pass = 1;
        spec.ring = { radiusOffset: 4.5, width: 2.0, colorRgba: theme.accent, alpha: 0.96, dashPeriod: 0, isTensionDouble: false, gapPx: 0 };
      } else if (node.hasContradiction && (isSelected || isHovered)) {
        // Tension double-rings appear on hover/selection or inside the Contradiction lens (never muddy idle star map).
        spec.alpha = 1;
        spec.pass = 1;
        spec.ring = { radiusOffset: 3.5, width: 1.5, colorRgba: theme.tensionRing, alpha: 0.88, dashPeriod: 5, isTensionDouble: true, gapPx: 2.5 };
      } else if (isSelected || isHovered) {
        spec.alpha = 1;
        spec.pass = 1;
        spec.ring = { radiusOffset: 2.8, width: 1.6, colorRgba: theme.fg, alpha: 0.92, dashPeriod: 0, isTensionDouble: false, gapPx: 0 };
      }

      // Label priority & 00d13be9 sizing (10 - 13.5 px single-line collision-gated).
      let prio = imp * 50 + (isHub ? 35 : 0) + (isBridge ? 18 : 0);
      if (isSelected || isHovered) prio = 100;
      else if (isTrail) prio = 95;
      else if (isSearch) prio = 92;
      else if (isActiveDoc) prio = 90;
      else if (highlightIdx >= 0 && neighborOfHighlight.has(i)) prio += 30;
      if (lodTier === 'allsky' && !isHub && !isSelected && !isHovered && !isTrail && !isSearch && !isActiveDoc) prio *= 0.25;

      spec.labelPriority = prio;
      spec.labelFontSize = clamp(10.5 + (isHub ? 1.5 : 0) + (isSelected || isHovered ? 1.0 : 0), 10, 13.5);
      spec.labelBold = Boolean(isSelected || isHovered || isTrail);
      spec.labelMaxLines = 1;
    }

    // Edge styles on primary z=0.
    const activeDocKey = hasActiveDoc ? String(state.activeDoc) : '';
    const topHighlightEdges = new Set();
    if (highlightIdx >= 0) {
      const inc = [];
      for (let eIdx = 0; eIdx < model.edges.length; eIdx++) {
        const e = model.edges[eIdx];
        if (e.isBridge || e.isRemoteEdge) continue;
        if (!visiblePrimary[e.fromIdx] || !visiblePrimary[e.toIdx]) continue;
        if (!edgeMatchesInferredAndRelFilter(e, state)) continue;
        if (e.fromIdx === highlightIdx || e.toIdx === highlightIdx) {
          const stat = pairStats ? pairStats.get(e.pairKey) : null;
          inc.push([eIdx, stat ? stat.weight : 1]);
        }
      }
      inc.sort((a, b) => b[1] - a[1]);
      for (let k = 0; k < Math.min(16, inc.length); k++) topHighlightEdges.add(inc[k][0]);
    }
    for (let eIdx = 0; eIdx < model.edges.length; eIdx++) {
      const e = model.edges[eIdx];
      if (e.isBridge || e.isRemoteEdge) continue;
      if (!visiblePrimary[e.fromIdx] || !visiblePrimary[e.toIdx]) continue;
      if (!edgeMatchesInferredAndRelFilter(e, state)) continue;

      const stat = pairStats ? pairStats.get(e.pairKey) : null;
      const isTrailEdge = trailInfo.edgeSteps.has(e.id) || trailInfo.pairSteps.has(e.pairKey);
      const touchesFocus = highlightIdx >= 0 && (e.fromIdx === highlightIdx || e.toIdx === highlightIdx);
      const touchesExempt = exemptSet.has(e.fromIdx) || exemptSet.has(e.toIdx);
      const touchesSearch = hasSearch && searchSet.has(e.fromIdx) && searchSet.has(e.toIdx);
      const touchesActiveDoc = hasActiveDoc && ((activeDocNodes.has(e.fromIdx) && activeDocNodes.has(e.toIdx)) || (activeDocKey && e.sources.includes(activeDocKey)));
      const isCrossUnit = crossPairSet.has(e.pairKey);
      const isTopCross = topCrossBridgePairs.has(e.pairKey);

      // Backbone strength tier filter (never drops trail, highlighted, active-doc, explicit inferred-rule filter, or tiny-graph edges).
      const explicitInferredMode = state.inferredOrigin === 'symmetry' || state.inferredOrigin === 'transitivity';
      if (!isTrailEdge && !touchesFocus && !touchesSearch && !touchesActiveDoc && !explicitInferredMode && model.primaryCount >= 30) {
        if (tier === 'core') {
          if (isCrossUnit && !isTopCross && !touchesExempt) continue;
          if (!isCrossUnit && stat && !stat.inCore && !touchesExempt) continue;
        }
        if (tier === 'balanced' && stat && !stat.inBalanced && !isTopCross && !touchesExempt) continue;
      }

      const spec = edgeSpecs[eIdx];
      spec.visible = true;
      const w = stat ? stat.weight : 1;
      const normW = clamp(Math.log1p(w) / Math.log1p(12), 0, 1);

      // 00d13be9 crisp straight gradient edges (zero gray wash, dashed --proto violet for inferred edges).
      spec.curveOffsetPx = 0;
      const cFrom = colorForType(model.nodes[e.fromIdx].group);
      const cTo = colorForType(model.nodes[e.toIdx].group);
      const infCol = inferredEdgeColor(theme);
      spec.c0Rgba = e.inferred ? infCol : cFrom;
      spec.c1Rgba = e.inferred ? infCol : cTo;
      if (e.inferred) {
        spec.dashOn = 4;
        spec.dashGap = 4;
      }
      spec.flowPacket = !state.reducedMotion && e.fromIdx !== e.toIdx;

      if (isTrailEdge) {
        spec.width = 1.6;
        spec.c0Rgba = theme.accent;
        spec.c1Rgba = theme.accent;
        spec.alpha = 0.94;
        spec.pass = 1;
        spec.predicateLabel = e.label || '';
      } else if (touchesFocus && topHighlightEdges.has(eIdx)) {
        spec.width = clamp(0.85 + normW * 0.45, 0.85, 1.3);
        spec.alpha = 0.88;
        spec.pass = 1;
        spec.predicateLabel = e.label || '';
      } else if (touchesFocus) {
        spec.width = 0.65;
        spec.alpha = 0.24;
        spec.pass = 0;
        spec.predicateLabel = '';
      } else if (isCrossUnit) {
        spec.width = isTopCross ? 0.8 : 0.6;
        spec.alpha = e.inferred ? 0.26 : (isTopCross ? 0.22 : 0.12);
      } else if (stat && stat.inCore) {
        spec.width = clamp(0.75 + normW * 0.15, 0.75, 0.9);
        spec.alpha = e.inferred ? 0.36 : clamp(0.32 + normW * 0.1, 0.32, 0.42);
      } else {
        spec.width = clamp(0.6 + normW * 0.25, 0.6, 0.85);
        spec.alpha = e.inferred ? 0.30 : clamp(0.22 + normW * 0.12, 0.22, 0.34);
      }

      if (hasSearch && !touchesSearch && !isTrailEdge) {
        spec.alpha *= 0.16;
      } else if (!hasSearch && hasActiveDoc) {
        if (touchesActiveDoc) {
          spec.pass = 1;
          spec.alpha = Math.max(spec.alpha, 0.78);
        } else if (!isTrailEdge && !touchesFocus) {
          spec.alpha *= 0.16;
        }
      } else if (highlightIdx >= 0 && !touchesFocus && !isTrailEdge) {
        spec.alpha *= 0.22;
      }
    }

    // Neutral SDF Unit Contours (HD12).
    if (state.showUnitContours && intel && Array.isArray(intel.units)) {
      // Fill fades gently as user zooms into starsystem detail.
      const fillFade = 1 - smoothstep((state.zoomScale - 0.7) / 0.45) * 0.75;
      for (let u = 0; u < intel.units.length; u++) {
        const unit = intel.units[u];
        if (!unit.isMacro) continue;
        const visMembers = unit.members.filter((idx) => visiblePrimary[idx]);
        if (visMembers.length < 2) continue;
        const isUnitActive = highlightIdx >= 0 && intel.nodeToUnit[highlightIdx] === unit.id;
        const baseFill = isUnitActive ? theme.hullFillActive : theme.hullFill;
        const baseStroke = isUnitActive ? theme.hullStrokeActive : theme.hullStroke;
        const fillRgba = [baseFill[0], baseFill[1], baseFill[2], baseFill[3] * fillFade];
        const strokeRgba = [baseStroke[0], baseStroke[1], baseStroke[2], baseStroke[3] * (isUnitActive ? 1 : 0.9)];
        const cid = 'unit_hull_' + unit.id;
        const subtext = typeof state.unitSubtextFn === 'function' ? state.unitSubtextFn(visMembers.length) : String(visMembers.length);
        const badge = {
          id: 'badge_' + cid,
          contourId: cid,
          kind: 'unit_title',
          text: unit.label,
          subtext,
          unitId: unit.id,
          priority: isUnitActive ? 90 : (60 - u),
        };
        contours.push({
          id: cid,
          kind: 'unit_hull',
          organic: true,
          unitId: unit.id,
          space: 'world',
          memberIdxs: visMembers,
          padWorld: 24,
          padPx: 26,
          wx: unit.cx || 0,
          wy: unit.cy || 0,
          halfW: unit.rx || 0,
          halfH: unit.ry || 0,
          wz: 0,
          cornerR: 28,
          strokeWidth: isUnitActive ? 1.8 : 1.2,
          dashPeriod: 0,
          angleRad: 0,
          fillRgba,
          strokeRgba,
          pass: 0,
          badge,
        });
        badges.push(badge);
      }

      // Zoom-revealable sub-units (smoothstep ramp when zoomed in).
      const subAlpha = smoothstep((state.zoomScale - 0.55) / 0.45);
      if (subAlpha > 0.05 && Array.isArray(intel.subUnits)) {
        for (let su = 0; su < intel.subUnits.length; su++) {
          const sub = intel.subUnits[su];
          const visMembers = sub.members.filter((idx) => visiblePrimary[idx]);
          if (visMembers.length < 3) continue;
          const cid = 'subunit_hull_' + sub.id;
          contours.push({
            id: cid,
            kind: 'unit_hull',
            organic: true,
            space: 'world',
            memberIdxs: visMembers,
            padWorld: 16,
            padPx: 16,
            wx: 0,
            wy: 0,
            halfW: 0,
            halfH: 0,
            wz: 0,
            cornerR: 18,
            strokeWidth: 1.0,
            dashPeriod: 5,
            angleRad: 0,
            fillRgba: [theme.hullFill[0], theme.hullFill[1], theme.hullFill[2], theme.hullFill[3] * 0.5 * subAlpha],
            strokeRgba: [theme.hullStroke[0], theme.hullStroke[1], theme.hullStroke[2], theme.hullStroke[3] * subAlpha],
            pass: 0,
            badge: { id: 'badge_' + cid, contourId: cid, kind: 'subunit_title', text: sub.label, priority: 30 },
          });
        }
      }
    }

    }

    // Search emphasis Pass-1 neutral backdrop contour (zero cl_ anchor hack).
    const searchMatchIdxs = Array.from(searchSet).sort((a, b) => a - b);
    if (searchMatchIdxs.length > 0) {
      contours.push({
        id: 'search_backdrop',
        kind: 'search_backdrop',
        organic: true,
        space: 'world',
        memberIdxs: searchMatchIdxs,
        padWorld: 28,
        padPx: 30,
        wx: 0,
        wy: 0,
        halfW: 0,
        halfH: 0,
        wz: 0,
        cornerR: 26,
        strokeWidth: 1.6,
        dashPeriod: 6,
        angleRad: 0,
        fillRgba: theme.hullFillActive,
        strokeRgba: theme.hullStrokeActive,
        pass: 1,
        badge: {
          id: 'badge_search',
          contourId: 'search_backdrop',
          kind: 'search_header',
          text: state.searchQuery
            ? lbl(state, 'searchPrefix', 'Search: {query}', { query: state.searchQuery })
            : lbl(state, 'searchMatches', '{count} matches', { count: searchMatchIdxs.length }),
          subtext: lbl(state, 'searchMatches', '{count} matches', { count: searchMatchIdxs.length }),
          priority: 96,
        },
      });
    }

    // 2.5D Cross-Layer Portal Overlay (active only in map lens).
    if (elevationMode) {
      const layerNodeBuckets = new Map();
      for (let i = model.primaryCount; i < model.nodes.length; i++) {
        const rn = model.nodes[i];
        const lVisible = layerVis[rn.layerKey] !== false;
        if (!lVisible) continue;
        const focused = state.layerFocusZ == null || state.layerFocusZ === rn.layerZ;
        const spec = nodeSpecs[i];
        spec.visible = true;
        spec.alpha = focused ? (rn.isRemoteAnchor ? 0.92 : 0.78) : 0.25;
        spec.labelPriority = rn.isRemoteAnchor ? 55 : 20;
        spec.labelFontSize = 12;
        spec.labelBold = rn.isRemoteAnchor;
        spec.pass = 0;

        let bucket = layerNodeBuckets.get(rn.layerKey);
        if (!bucket) {
          bucket = [];
          layerNodeBuckets.set(rn.layerKey, bucket);
        }
        bucket.push(i);
      }

      for (let eIdx = 0; eIdx < model.edges.length; eIdx++) {
        const e = model.edges[eIdx];
        if (!e.isBridge && !e.isRemoteEdge) continue;
        const fn = nodeSpecs[e.fromIdx];
        const tn = nodeSpecs[e.toIdx];
        if (!fn.visible || !tn.visible) continue;
        const spec = edgeSpecs[eIdx];
        spec.visible = true;
        spec.width = e.isBridge ? 1.6 : 1.0;
        spec.alpha = e.isBridge ? 0.72 : 0.45;
        spec.c0Rgba = e.isBridge ? theme.edgeBridge : theme.edgeBase;
        spec.c1Rgba = spec.c0Rgba;
        spec.dashOn = e.isBridge ? 6 : 0;
        spec.dashGap = e.isBridge ? 6 : 0;
      }

      for (let li = 0; li < model.layers.length; li++) {
        const L = model.layers[li];
        if (L.isPrimary) continue;
        const lVisible = layerVis[L.layerKey] !== false;
        const focused = state.layerFocusZ === L.z;
        const memberIdxs = layerNodeBuckets.get(L.layerKey) || [];
        const isReal = L.worldview === 'real';
        const isFic = L.worldview === 'fictional';
        const fillRgba = isReal ? theme.planeRealFill : (isFic ? theme.planeFicFill : theme.planeNeutralFill);
        const strokeRgba = isReal ? theme.planeRealStroke : (isFic ? theme.planeFicStroke : theme.planeNeutralStroke);

        planes25D.push({
          layerKey: L.layerKey,
          z: L.z,
          worldview: L.worldview,
          label: L.themeLabel || L.layerKey,
          kbNumber: L.kbNumber,
          themeNumber: L.themeNumber,
          visible: lVisible,
          focused,
          nodeIdxs: memberIdxs,
          fillRgba,
          strokeRgba,
        });

        if (lVisible && memberIdxs.length) {
          const cid = 'plane_25d_' + L.layerKey;
          const badge = {
            id: 'badge_' + cid,
            contourId: cid,
            kind: 'plane_25d_label',
            text: L.themeLabel || L.layerKey,
            subtext: 'z=' + L.z + (L.worldview ? (' · ' + L.worldview) : ''),
            z: L.z,
            priority: 70,
          };
          contours.push({
            id: cid,
            kind: 'plane_25d',
            space: 'world',
            memberIdxs,
            padPx: 34,
            wx: 0,
            wy: 0,
            halfW: 160,
            halfH: 110,
            wz: L.z,
            cornerR: 16,
            strokeWidth: focused ? 2.0 : 1.2,
            dashPeriod: 0,
            angleRad: 0,
            fillRgba,
            strokeRgba,
            pass: 0,
            badge,
          });
          badges.push(badge);
        }
      }
    }

    const deadEndEscape = computeDeadEndEscape(model, intel, selectedIdx);

    const macroMemberIds = [];
    if (!searchMatchIdxs.length && model.primaryCount >= 80 && state.allowMacroInitialFit && intel && Array.isArray(intel.units)) {
      const seenMacro = new Set();
      for (let u = 0; u < intel.units.length; u++) {
        const unit = intel.units[u];
        if (!unit.isMacro) continue;
        for (let m = 0; m < unit.members.length; m++) {
          const idx = unit.members[m];
          if (!visiblePrimary[idx] || seenMacro.has(idx)) continue;
          seenMacro.add(idx);
          macroMemberIds.push(model.nodes[idx].id);
        }
      }
    }

    const useMacroFit = !isMetaMode && macroMemberIds.length >= 4 && macroMemberIds.length < n;
    const cameraHint = searchMatchIdxs.length
      ? {
          action: 'fit',
          targetIds: searchMatchIdxs.map((idx) => model.nodes[idx].id),
          padding: 60,
          maxZoom: 1.8,
        }
      : (isMetaMode && fitExpandedIds.length
        ? {
            action: 'fit',
            targetIds: fitExpandedIds,
            padding: 68,
            maxZoom: 1.35,
          }
        : (isMetaMode && state.allowMetaFit && metaAnchorIds.length
          ? {
              action: 'fit',
              targetIds: metaAnchorIds,
              padding: clamp(Math.round(Math.min(state.viewportWidth || 1200, state.viewportHeight || 760) * 0.16), 72, 160),
              maxZoom: 0.92,
            }
          : (useMacroFit
            ? {
                action: 'fit',
                targetIds: macroMemberIds,
                padding: 48,
                maxZoom: 1.0,
                animation: false,
                keepCameraUnset: true,
              }
            : {
                action: 'none',
                targetIds: [],
                padding: 60,
                maxZoom: 1.8,
              })));

    return {
      elevationMode,
      contours,
      badges,
      planes25D,
      virtualEdges,
      hiddenByFilter,
      layoutSpec: {
        strategy: 'map',
        freezeHome: true,
        params: {
          searchMatchIdxs,
          portalEnabled: elevationMode,
          layerVisibility: layerVis,
          collapsedAnchorPos,
        },
      },
      cameraHint,
      panelData: {
        lens: 'map',
        selectedNodeId: selectedIdx >= 0 ? model.nodes[selectedIdx].id : null,
        deadEndEscape,
        trailInfo,
        searchCount: searchMatchIdxs.length,
        activeUnits: intel && intel.units ? intel.units.filter((u) => u.isMacro).length : 0,
        metaSummary: isMetaMode
          ? {
              mapViewMode: 'meta',
              expandedUnitIds: Array.from(effectiveExpanded),
              collapsedRemainderCount,
              metaBridgeCount,
            }
          : {
              mapViewMode: 'atlas',
              expandedUnitIds: [],
              collapsedRemainderCount: 0,
              metaBridgeCount: 0,
            },
      },
    };
  }

  // =========================================================================
  // LENS 2: FOCUS (Option B - Concentric Ego-Ring Top-6 + Ring 2 + Ring 3)
  // =========================================================================
  function projectFocusScene(model, intel, state, theme, trailInfo, nodeSpecs, edgeSpecs) {
    const anchorIdx = pickDefaultAnchorIdx(model, intel, state);
    const contours = [];
    const badges = [];
    const virtualEdges = [];

    if (anchorIdx < 0) {
      return {
        elevationMode: false,
        contours,
        badges,
        planes25D: [],
        virtualEdges,
        hiddenByFilter: 0,
        layoutSpec: { strategy: 'focus', freezeHome: true, params: { anchorIdx: -1, ring1Idxs: [], ring2Idxs: [], ring3Idxs: [] } },
        cameraHint: { action: 'fit', targetIds: [], padding: 60, maxZoom: 1.5 },
        panelData: { lens: 'focus', focusInfo: { empty: true }, deadEndEscape: null, trailInfo },
      };
    }

    const { start, neighbors } = model.csrAdj;
    const pairStats = intel && intel.strength ? intel.strength.pairStats : null;

    // Gather direct neighbors ranked by composite tie weight W(u,v).
    const directAll = [];
    for (let k = start[anchorIdx]; k < start[anchorIdx + 1]; k++) {
      const nb = neighbors[k];
      const pk = anchorIdx < nb ? (anchorIdx + ':' + nb) : (nb + ':' + anchorIdx);
      const stat = pairStats ? pairStats.get(pk) : null;
      const list = model.pairEdges.get(pk) || [];
      let visibleEdge = null;
      for (let j = 0; j < list.length; j++) {
        const e = model.edges[list[j]];
        if (!edgeMatchesInferredAndRelFilter(e, state)) continue;
        if (!visibleEdge || (visibleEdge.inferred && !e.inferred)) visibleEdge = e;
      }
      if (!visibleEdge && list.length) visibleEdge = model.edges[list[0]];
      directAll.push({
        idx: nb,
        weight: stat ? stat.weight : 1,
        edgeIdx: visibleEdge ? visibleEdge.idx : -1,
      });
    }
    directAll.sort((a, b) => (b.weight - a.weight) || (hash32(model.nodes[a.idx].id, 13) - hash32(model.nodes[b.idx].id, 13)));

    const pageSize = state.focusRing1Limit;
    const totalPages = Math.max(1, Math.ceil(directAll.length / pageSize));
    const page = clamp(state.focusPage, 0, totalPages - 1);
    const ring1Entries = directAll.slice(page * pageSize, (page + 1) * pageSize);
    const ring1Idxs = ring1Entries.map((x) => x.idx);
    const placedSet = new Set([anchorIdx, ...ring1Idxs]);

    // Optional read-only cosine similarity grouping for Ring 1 ordering (GT-D2).
    const ring1CosineMap = {};
    if (state.similarityData && state.similarityData.available && Array.isArray(state.similarityData.neighbor_ids)) {
      const nIds = state.similarityData.neighbor_ids;
      const tSims = state.similarityData.target_sims_milli || [];
      for (let k = 0; k < Math.min(nIds.length, tSims.length); k++) {
        ring1CosineMap[String(nIds[k])] = Number(tSims[k]) / 1000;
      }
    }

    // Ring 2 (<= 18): strongest second-hop extensions connected to Ring 1 nodes.
    const ring2Candidates = [];
    const ring2Parent = new Map();
    for (let r1 = 0; r1 < ring1Idxs.length; r1++) {
      const u = ring1Idxs[r1];
      for (let k = start[u]; k < start[u + 1]; k++) {
        const v = neighbors[k];
        if (placedSet.has(v)) continue;
        const pk = u < v ? (u + ':' + v) : (v + ':' + u);
        const stat = pairStats ? pairStats.get(pk) : null;
        const w = stat ? stat.weight : 1;
        const prev = ring2Parent.get(v);
        if (!prev || w > prev.weight) {
          ring2Parent.set(v, { idx: v, parentIdx: u, weight: w });
        }
      }
    }
    for (const item of ring2Parent.values()) ring2Candidates.push(item);
    ring2Candidates.sort((a, b) => (b.weight - a.weight) || (hash32(model.nodes[a.idx].id, 29) - hash32(model.nodes[b.idx].id, 29)));
    const ring2Slice = ring2Candidates.slice(0, 18);
    const ring2Idxs = ring2Slice.map((x) => x.idx);
    for (let i = 0; i < ring2Idxs.length; i++) placedSet.add(ring2Idxs[i]);

    // Zero-dead-end escape: if anchor is a leaf or isolated (ring1 <= 1 && ring2 == 0), pull same-document peers into Ring 2.
    const deadEndEscape = computeDeadEndEscape(model, intel, anchorIdx);
    if (ring2Idxs.length === 0 && deadEndEscape && deadEndEscape.sameDocPeers.length) {
      for (let k = 0; k < deadEndEscape.sameDocPeers.length && ring2Idxs.length < 6; k++) {
        const peerIdx = deadEndEscape.sameDocPeers[k].idx;
        if (!placedSet.has(peerIdx)) {
          placedSet.add(peerIdx);
          ring2Idxs.push(peerIdx);
        }
      }
    }

    // Ring 3 (<= 12): Adamic-Adar 2-hop candidate gaps (+ optional cosine bonus).
    const rawTwoHop = CG.Intelligence && CG.Intelligence.computeTwoHopCandidates
      ? CG.Intelligence.computeTwoHopCandidates(model, intel, anchorIdx, state.similarityData, 12)
      : [];
    const ring3Entries = [];
    for (let k = 0; k < rawTwoHop.length; k++) {
      const c = rawTwoHop[k];
      if (placedSet.has(c.targetIdx)) continue;
      placedSet.add(c.targetIdx);
      ring3Entries.push(c);
    }
    const ring3Idxs = ring3Entries.map((c) => c.targetIdx);

    // Style Anchor.
    const anchorSpec = nodeSpecs[anchorIdx];
    anchorSpec.visible = true;
    anchorSpec.alpha = 1;
    anchorSpec.radius = Math.max(anchorSpec.radius + 1.5, 9.5);
    anchorSpec.shape = SHAPE_SQUARE;
    anchorSpec.ring = { radiusOffset: 3.2, width: 1.6, colorRgba: theme.fg, alpha: 0.9, dashPeriod: 0, isTensionDouble: false, gapPx: 0 };
    anchorSpec.labelPriority = 100;
    anchorSpec.labelFontSize = 13.5;
    anchorSpec.labelBold = true;
    anchorSpec.labelMaxLines = 1;
    anchorSpec.pass = 1;
    anchorSpec.trailIndex = trailInfo.nodeStep.get(anchorIdx) || 0;

    // Style Ring 1.
    for (let i = 0; i < ring1Idxs.length; i++) {
      const idx = ring1Idxs[i];
      const spec = nodeSpecs[idx];
      spec.visible = true;
      spec.alpha = 0.98;
      spec.radius = clamp(spec.radius + 0.8, 4.5, 8.8);
      spec.labelPriority = 90 - i;
      spec.labelFontSize = 12;
      spec.labelBold = false;
      spec.labelMaxLines = 1;
      spec.pass = 1;
      spec.trailIndex = trailInfo.nodeStep.get(idx) || 0;
      if (model.nodes[idx].hasContradiction) {
        spec.ring = { radiusOffset: 3.2, width: 1.5, colorRgba: theme.tensionRing, alpha: 0.9, dashPeriod: 5, isTensionDouble: true, gapPx: 2.5 };
      }
    }

    // Style Ring 2.
    for (let i = 0; i < ring2Idxs.length; i++) {
      const idx = ring2Idxs[i];
      const spec = nodeSpecs[idx];
      spec.visible = true;
      spec.alpha = 0.88;
      spec.radius = clamp(spec.radius, 3.2, 7.2);
      spec.labelPriority = 60 - i;
      spec.labelFontSize = 11;
      spec.labelBold = false;
      spec.labelMaxLines = 1;
      spec.pass = 1;
      spec.trailIndex = trailInfo.nodeStep.get(idx) || 0;
    }

    // Style Ring 3 (2-hop candidates with dashed halo ring).
    const focusInfCol = inferredEdgeColor(theme);
    for (let i = 0; i < ring3Entries.length; i++) {
      const c = ring3Entries[i];
      const spec = nodeSpecs[c.targetIdx];
      spec.visible = true;
      spec.alpha = 0.9;
      spec.radius = clamp(spec.radius, 3.4, 7.2);
      spec.ring = { radiusOffset: 3.2, width: 1.2, colorRgba: focusInfCol, alpha: 0.75, dashPeriod: 4, isTensionDouble: false, gapPx: 0 };
      spec.labelPriority = 48 - i;
      spec.labelFontSize = 10.5;
      spec.labelBold = false;
      spec.labelMaxLines = 1;
      spec.pass = 1;

      virtualEdges.push({
        idx: -1 - i,
        id: 'vgap:' + model.nodes[anchorIdx].id + '->' + c.targetId,
        fromIdx: anchorIdx,
        toIdx: c.targetIdx,
        visible: true,
        width: 0.85,
        alpha: 0.48,
        c0Rgba: focusInfCol,
        c1Rgba: focusInfCol,
        dashOn: 4,
        dashGap: 4,
        curveOffsetPx: 0,
        arrow: false,
        flowPacket: !state.reducedMotion,
        predicateLabel: c.sharedDocCount >= 2
          ? lbl(state, 'sharedDocs', '{count} shared docs', { count: c.sharedDocCount })
          : lbl(state, 'sharedTies', '{count} shared ties', { count: c.mediators.length }),
        isVirtualGap: true,
        isContradiction: false,
        isBridge: false,
        isRemoteEdge: false,
        layerZ: 0,
        pass: 1,
      });
    }

    // Show edges connecting Anchor <-> Ring 1 (always-on predicate labels!) and Ring 1 <-> Ring 2.
    const ring1Set = new Set(ring1Idxs);
    const ring2Set = new Set(ring2Idxs);
    for (let eIdx = 0; eIdx < model.edges.length; eIdx++) {
      const e = model.edges[eIdx];
      if (e.isBridge || e.isRemoteEdge) continue;
      const u = e.fromIdx;
      const v = e.toIdx;
      const isCoreTie = (u === anchorIdx && ring1Set.has(v)) || (v === anchorIdx && ring1Set.has(u));
      const isExtTie = (ring1Set.has(u) && ring2Set.has(v)) || (ring1Set.has(v) && ring2Set.has(u));
      if (!isCoreTie && !isExtTie) continue;
      if (!edgeMatchesInferredAndRelFilter(e, state) && !isCoreTie) continue;

      const stat = pairStats ? pairStats.get(e.pairKey) : null;
      const w = stat ? stat.weight : 1;
      const spec = edgeSpecs[eIdx];
      spec.visible = true;
      spec.pass = 1;
      spec.curveOffsetPx = 0;
      spec.c0Rgba = e.inferred ? focusInfCol : colorForType(model.nodes[u].group);
      spec.c1Rgba = e.inferred ? focusInfCol : colorForType(model.nodes[v].group);
      if (e.inferred) {
        spec.dashOn = 4;
        spec.dashGap = 4;
      }
      spec.flowPacket = !state.reducedMotion && u !== v;
      if (isCoreTie) {
        spec.width = clamp(0.85 + Math.log1p(w) * 0.22, 0.85, 1.4);
        spec.alpha = 0.82;
        spec.predicateLabel = e.label || '';
      } else {
        spec.width = 0.7;
        spec.alpha = 0.44;
      }
    }

    // Ring radii (aligned with FocusLayoutStrategy).
    const r1 = Math.max(135, 24 * Math.max(4, ring1Idxs.length));
    const r2 = r1 + 115;
    const r3 = r2 + 105;

    contours.push({
      id: 'focus_backdrop',
      kind: 'focus_backdrop',
      space: 'world',
      memberIdxs: null,
      padPx: 0,
      wx: 0,
      wy: 0,
      halfW: r3 + 64,
      halfH: r3 + 64,
      wz: 0,
      cornerR: r3 + 64,
      strokeWidth: 0,
      dashPeriod: 0,
      angleRad: 0,
      fillRgba: theme.focusBackdrop,
      strokeRgba: [0, 0, 0, 0],
      pass: 0,
      badge: null,
    });

    const ringDefs = [
      { id: 'ring_guide_1', r: r1, label: lbl(state, 'ring1', 'Ring 1 · Core Ties'), count: ring1Idxs.length, show: true },
      { id: 'ring_guide_2', r: r2, label: lbl(state, 'ring2', 'Ring 2 · Extended Context'), count: ring2Idxs.length, show: ring2Idxs.length > 0 },
      { id: 'ring_guide_3', r: r3, label: lbl(state, 'ring3', 'Ring 3 · 2-Hop Candidates'), count: ring3Idxs.length, show: ring3Idxs.length > 0 },
    ];
    for (let k = 0; k < ringDefs.length; k++) {
      const rd = ringDefs[k];
      if (!rd.show) continue;
      const badge = {
        id: 'badge_' + rd.id,
        contourId: rd.id,
        kind: 'ring_header',
        text: rd.label,
        subtext: rd.count + '',
        ringIndex: k + 1,
        priority: 85 - k * 5,
      };
      contours.push({
        id: rd.id,
        kind: 'ring_guide',
        space: 'world',
        memberIdxs: null,
        padPx: 0,
        wx: 0,
        wy: 0,
        halfW: rd.r,
        halfH: rd.r,
        wz: 0,
        cornerR: rd.r,
        strokeWidth: 1.2,
        dashPeriod: 6,
        angleRad: 0,
        fillRgba: [0, 0, 0, 0],
        strokeRgba: theme.ringGuide,
        pass: 1,
        badge,
      });
      badges.push(badge);
    }

    const visibleIds = [anchorIdx, ...ring1Idxs, ...ring2Idxs, ...ring3Idxs].map((idx) => model.nodes[idx].id);

    return {
      elevationMode: false,
      contours,
      badges,
      planes25D: [],
      virtualEdges,
      hiddenByFilter: Math.max(0, model.primaryCount - visibleIds.length),
      layoutSpec: {
        strategy: 'focus',
        freezeHome: true,
        params: {
          anchorIdx,
          ring1Idxs,
          ring2Idxs,
          ring2ParentMap: Object.fromEntries(Array.from(ring2Parent.entries()).map(([k, v]) => [k, v.parentIdx])),
          ring3Idxs,
          ring3MediatorMap: Object.fromEntries(ring3Entries.map((c) => [c.targetIdx, c.mediators[0] != null ? c.mediators[0] : -1])),
          ring1CosineMap,
          ringRadii: [r1, r2, r3],
        },
      },
      cameraHint: {
        action: 'fit',
        targetIds: visibleIds,
        padding: 56,
        maxZoom: 1.6,
      },
      panelData: {
        lens: 'focus',
        focusInfo: {
          anchorId: model.nodes[anchorIdx].id,
          anchorLabel: model.nodes[anchorIdx].label,
          totalDirect: directAll.length,
          ring1Count: ring1Idxs.length,
          ring2Count: ring2Idxs.length,
          ring3Count: ring3Idxs.length,
          page,
          totalPages,
          history: state.focusHistory.slice(),
          hasCosineGrouping: Object.keys(ring1CosineMap).length > 0,
          candidates: ring3Entries,
        },
        deadEndEscape,
        trailInfo,
      },
    };
  }

  // =========================================================================
  // LENS 3: BRIDGE (Option C - Dual Anchor 3-Column Multi-Path Board)
  // =========================================================================
  function projectBridgeScene(model, intel, state, theme, trailInfo, nodeSpecs, edgeSpecs) {
    const contours = [];
    const badges = [];
    const virtualEdges = [];

    let aIdx = resolveNodeIdx(model, state.bridgeSourceId);
    let bIdx = resolveNodeIdx(model, state.bridgeTargetId);

    // Deterministic fallback pair if user enters Bridge lens without a pair selected.
    if (aIdx < 0) aIdx = pickDefaultAnchorIdx(model, intel, state);
    if (bIdx < 0 && aIdx >= 0) {
      if (intel && intel.units && intel.units.length >= 2) {
        const aUnit = intel.nodeToUnit[aIdx];
        const otherUnit = intel.units.find((u) => u.id !== aUnit && u.anchorIdx >= 0 && u.anchorIdx !== aIdx);
        if (otherUnit) bIdx = otherUnit.anchorIdx;
      }
      if (bIdx < 0) {
        for (let i = 0; i < model.primaryCount; i++) {
          if (i !== aIdx) {
            bIdx = i;
            break;
          }
        }
      }
    }

    if (aIdx < 0 || bIdx < 0 || aIdx === bIdx) {
      return {
        elevationMode: false,
        contours,
        badges,
        planes25D: [],
        virtualEdges,
        hiddenByFilter: 0,
        layoutSpec: { strategy: 'bridge', freezeHome: true, params: { bridgeSourceIdx: aIdx, bridgeTargetIdx: bIdx, leftSatIdxs: [], rightSatIdxs: [], pathLanes: [], vertical: false } },
        cameraHint: { action: 'fit', targetIds: [], padding: 60, maxZoom: 1.4 },
        panelData: { lens: 'bridge', bridgeInfo: { empty: true }, deadEndEscape: null, trailInfo },
      };
    }

    const multi = CG.Intelligence.computeMultiPaths(model, intel, aIdx, bIdx, {
      maxPaths: 3,
      maxHops: 4,
      hubPenalty: true,
      includeInferred: state.showInferred,
    });
    const activePathIdx = multi.paths.length ? clamp(state.activePathIdx, 0, multi.paths.length - 1) : 0;

    const pathNodeSet = new Set([aIdx, bIdx]);
    const pathLanes = multi.paths.map((p) => {
      const inner = p.nodeIdxs.slice(1, -1);
      for (let i = 0; i < inner.length; i++) pathNodeSet.add(inner[i]);
      return inner;
    });

    // Gather up to 8 strongest satellites for A and B (excluding path nodes).
    const pairStats = intel && intel.strength ? intel.strength.pairStats : null;
    const { start, neighbors } = model.csrAdj;
    function topSatellites(centerIdx, excludeSet) {
      const list = [];
      for (let k = start[centerIdx]; k < start[centerIdx + 1]; k++) {
        const nb = neighbors[k];
        if (excludeSet.has(nb)) continue;
        const pk = centerIdx < nb ? (centerIdx + ':' + nb) : (nb + ':' + centerIdx);
        const stat = pairStats ? pairStats.get(pk) : null;
        list.push({ idx: nb, weight: stat ? stat.weight : 1 });
      }
      list.sort((x, y) => (y.weight - x.weight) || (hash32(model.nodes[x.idx].id, 37) - hash32(model.nodes[y.idx].id, 37)));
      return list.slice(0, 8).map((x) => x.idx);
    }

    const leftSatIdxs = topSatellites(aIdx, pathNodeSet);
    const excludeForRight = new Set([...pathNodeSet, ...leftSatIdxs]);
    const rightSatIdxs = topSatellites(bIdx, excludeForRight);

    // Disconnected escape nodes placed in center column if no paths exist.
    const disconnectedCenterIdxs = [];
    if (!multi.connected) {
      const escapeSeen = new Set([aIdx, bIdx, ...leftSatIdxs, ...rightSatIdxs]);
      const addEscape = (idx) => {
        if (idx >= 0 && !escapeSeen.has(idx) && disconnectedCenterIdxs.length < 6) {
          escapeSeen.add(idx);
          disconnectedCenterIdxs.push(idx);
        }
      };
      for (let k = 0; k < multi.sharedMediators.length; k++) addEscape(multi.sharedMediators[k].idx);
      for (let k = 0; k < multi.boundaryBridges.from.length; k++) addEscape(multi.boundaryBridges.from[k].idx);
      for (let k = 0; k < multi.boundaryBridges.to.length; k++) addEscape(multi.boundaryBridges.to[k].idx);
    }

    const allVisible = new Set([aIdx, bIdx, ...pathNodeSet, ...leftSatIdxs, ...rightSatIdxs, ...disconnectedCenterIdxs]);
    const activePathNodes = multi.paths.length ? new Set(multi.paths[activePathIdx].nodeIdxs) : new Set([aIdx, bIdx]);

    for (const idx of allVisible) {
      const spec = nodeSpecs[idx];
      const isAnchor = idx === aIdx || idx === bIdx;
      const isOnActivePath = activePathNodes.has(idx);
      const isOnAnyPath = pathNodeSet.has(idx);
      spec.visible = true;
      spec.alpha = isAnchor || isOnActivePath ? 1 : (isOnAnyPath ? 0.85 : 0.72);
      spec.radius = isAnchor ? Math.max(spec.radius + 1.5, 9.5) : (isOnAnyPath ? clamp(spec.radius + 0.6, 4.5, 8.2) : clamp(spec.radius, 3.2, 6.8));
      spec.shape = isAnchor ? SHAPE_SQUARE : SHAPE_CIRCLE;
      if (isAnchor) {
        spec.ring = { radiusOffset: 3.2, width: 1.6, colorRgba: theme.fg, alpha: 0.92, dashPeriod: 0, isTensionDouble: false, gapPx: 0 };
      } else if (isOnActivePath) {
        spec.ring = { radiusOffset: 2.8, width: 1.4, colorRgba: theme.accent, alpha: 0.88, dashPeriod: 0, isTensionDouble: false, gapPx: 0 };
      }
      spec.labelPriority = isAnchor ? 100 : (isOnActivePath ? 90 : (isOnAnyPath ? 75 : 45));
      spec.labelFontSize = isAnchor ? 13 : (isOnActivePath ? 12 : 10.5);
      spec.labelBold = Boolean(isAnchor || isOnActivePath);
      spec.labelMaxLines = 1;
      spec.pass = isAnchor || isOnAnyPath ? 1 : 0;
      spec.trailIndex = trailInfo.nodeStep.get(idx) || 0;
    }

    // Highlight multi-path edges with distinct curve offsets per lane.
    const pathEdgeLane = new Map();
    for (let li = 0; li < multi.paths.length; li++) {
      const p = multi.paths[li];
      for (let k = 0; k < p.edgeIdxs.length; k++) {
        const eIdx = p.edgeIdxs[k];
        if (!pathEdgeLane.has(eIdx) || li === activePathIdx) pathEdgeLane.set(eIdx, li);
      }
    }

    const leftSet = new Set(leftSatIdxs);
    const rightSet = new Set(rightSatIdxs);

    for (let eIdx = 0; eIdx < model.edges.length; eIdx++) {
      const e = model.edges[eIdx];
      if (e.isBridge || e.isRemoteEdge) continue;
      if (!allVisible.has(e.fromIdx) || !allVisible.has(e.toIdx)) continue;
      const spec = edgeSpecs[eIdx];
      if (pathEdgeLane.has(eIdx)) {
        const lane = pathEdgeLane.get(eIdx);
        const isActiveLane = lane === activePathIdx;
        const infCol = inferredEdgeColor(theme);
        spec.visible = true;
        spec.pass = 1;
        spec.width = isActiveLane ? 1.5 : 0.9;
        spec.alpha = isActiveLane ? 0.92 : 0.52;
        spec.c0Rgba = e.inferred ? infCol : colorForType(model.nodes[e.fromIdx].group);
        spec.c1Rgba = e.inferred ? infCol : colorForType(model.nodes[e.toIdx].group);
        if (e.inferred) {
          spec.dashOn = 4;
          spec.dashGap = 4;
        }
        spec.curveOffsetPx = lane === 0 ? 0 : (lane === 1 ? -22 : 22);
        spec.flowPacket = !state.reducedMotion && isActiveLane;
        spec.predicateLabel = isActiveLane ? (e.label || '') : '';
      } else if (
        (e.fromIdx === aIdx && leftSet.has(e.toIdx)) ||
        (e.toIdx === aIdx && leftSet.has(e.fromIdx)) ||
        (e.fromIdx === bIdx && rightSet.has(e.toIdx)) ||
        (e.toIdx === bIdx && rightSet.has(e.fromIdx))
      ) {
        const infCol = inferredEdgeColor(theme);
        spec.visible = true;
        spec.pass = 0;
        spec.width = 0.75;
        spec.alpha = 0.36;
        spec.c0Rgba = e.inferred ? infCol : colorForType(model.nodes[e.fromIdx].group);
        spec.c1Rgba = e.inferred ? infCol : colorForType(model.nodes[e.toIdx].group);
        if (e.inferred) {
          spec.dashOn = 4;
          spec.dashGap = 4;
        }
        spec.flowPacket = !state.reducedMotion;
      }
    }

    // Disconnected escape virtual hint edge when sharedDocs exist.
    if (!multi.connected && multi.sharedDocs.length > 0) {
      virtualEdges.push({
        idx: -1,
        id: 'vbridge:' + multi.fromId + '->' + multi.toId,
        fromIdx: aIdx,
        toIdx: bIdx,
        visible: true,
        width: 1.8,
        alpha: 0.65,
        c0Rgba: theme.edgeInferred,
        c1Rgba: theme.edgeInferred,
        dashOn: 6,
        dashGap: 4,
        curveOffsetPx: -34,
        arrow: false,
        flowPacket: false,
        predicateLabel: lbl(state, 'sharedDocs', '{count} shared docs', { count: multi.sharedDocs.length }),
        isVirtualGap: true,
        isContradiction: false,
        isBridge: false,
        isRemoteEdge: false,
        layerZ: 0,
        pass: 1,
      });
    }

    const vertical = state.viewportWidth > 0 && state.viewportWidth < 768;
    const colSpan = vertical ? 210 : 270;
    const colW = vertical ? 230 : 120;
    const colH = vertical ? 95 : 220;
    const centerMembers = [...new Set([...pathLanes.flat(), ...disconnectedCenterIdxs])];

    const colDefs = [
      { id: 'bridge_col_left', label: model.nodes[aIdx].label, subtext: lbl(state, 'anchorA', 'Anchor A'), wx: vertical ? 0 : -colSpan, wy: vertical ? -colSpan : 0, halfW: colW, halfH: colH, members: [aIdx, ...leftSatIdxs] },
      { id: 'bridge_col_center', label: multi.connected ? lbl(state, 'bridgePaths', 'Bridge Paths ({count})', { count: multi.paths.length }) : lbl(state, 'bridgeNone', 'No Direct Path'), subtext: multi.sharedDocs.length ? lbl(state, 'sharedDocs', '{count} shared docs', { count: multi.sharedDocs.length }) : lbl(state, 'bridgeMediators', 'Mediators'), wx: 0, wy: 0, halfW: vertical ? colW : 145, halfH: colH, members: centerMembers },
      { id: 'bridge_col_right', label: model.nodes[bIdx].label, subtext: lbl(state, 'anchorB', 'Anchor B'), wx: vertical ? 0 : colSpan, wy: vertical ? colSpan : 0, halfW: colW, halfH: colH, members: [bIdx, ...rightSatIdxs] },
    ];

    for (let k = 0; k < colDefs.length; k++) {
      const cd = colDefs[k];
      const badge = { id: 'badge_' + cd.id, contourId: cd.id, kind: 'bridge_column_header', text: cd.label, subtext: cd.subtext, columnIndex: k, priority: 88 - k };
      contours.push({
        id: cd.id,
        kind: 'bridge_column',
        space: 'world',
        memberIdxs: cd.members.length ? cd.members : null,
        padPx: 28,
        wx: cd.wx,
        wy: cd.wy,
        halfW: cd.halfW,
        halfH: cd.halfH,
        wz: 0,
        cornerR: 22,
        strokeWidth: 1.3,
        dashPeriod: k === 1 && !multi.connected ? 6 : 0,
        angleRad: 0,
        fillRgba: theme.hullFill,
        strokeRgba: theme.hullStroke,
        pass: 0,
        badge,
      });
      badges.push(badge);
    }

    const visibleIds = Array.from(allVisible).map((idx) => model.nodes[idx].id);

    return {
      elevationMode: false,
      contours,
      badges,
      planes25D: [],
      virtualEdges,
      hiddenByFilter: Math.max(0, model.primaryCount - visibleIds.length),
      layoutSpec: {
        strategy: 'bridge',
        freezeHome: true,
        params: {
          bridgeSourceIdx: aIdx,
          bridgeTargetIdx: bIdx,
          leftSatIdxs,
          rightSatIdxs,
          pathLanes,
          disconnectedCenterIdxs,
          vertical,
          colSpan,
        },
      },
      cameraHint: {
        action: 'fit',
        targetIds: visibleIds,
        padding: 56,
        maxZoom: 1.5,
      },
      panelData: {
        lens: 'bridge',
        bridgeInfo: Object.assign({}, multi, { activePathIdx, vertical }),
        deadEndEscape: null,
        trailInfo,
      },
    };
  }

  // =========================================================================
  // LENS 4: CONTRADICTION (Tension Lens - Neutral Double Rings + Opposing Arcs)
  // =========================================================================
  function projectContradictionScene(model, intel, state, theme, trailInfo, nodeSpecs, edgeSpecs) {
    const contours = [];
    const badges = [];
    const cData = (intel && intel.contradictions) || CG.Intelligence.computeContradictionLensData(model, intel);
    const hasWitnessIds = Array.isArray(state.witnessNodeIds) && state.witnessNodeIds.length > 0;
    let activeGroups = state.activeContradictionGroupId
      ? cData.groups.filter((g) => g.id === String(state.activeContradictionGroupId))
      : cData.groups;

    // Explicit witness subgraph mode (minimal cycle / pair passed from Contradiction Audit tab).
    if (hasWitnessIds && !activeGroups.length) {
      const wNodeIdxs = [];
      const wNodeSet = new Set();
      for (let i = 0; i < state.witnessNodeIds.length; i++) {
        const idx = resolveNodeIdx(model, state.witnessNodeIds[i]);
        if (idx >= 0 && !wNodeSet.has(idx)) {
          wNodeSet.add(idx);
          wNodeIdxs.push(idx);
        }
      }
      const wEdgeIdSet = Array.isArray(state.witnessEdgeIds) && state.witnessEdgeIds.length
        ? new Set(state.witnessEdgeIds.map(String))
        : null;
      const wEdgeIdxs = [];
      for (let eIdx = 0; eIdx < model.edges.length; eIdx++) {
        const e = model.edges[eIdx];
        if (e.isBridge || e.isRemoteEdge) continue;
        if (wEdgeIdSet ? wEdgeIdSet.has(String(e.id)) : (wNodeSet.has(e.fromIdx) && wNodeSet.has(e.toIdx))) {
          wEdgeIdxs.push(eIdx);
        }
      }
      if (wNodeIdxs.length) {
        activeGroups = [{
          id: state.activeContradictionGroupId || 'witness_focus',
          nodeIdxs: wNodeIdxs,
          edgeIdxs: wEdgeIdxs,
          assertions: wEdgeIdxs.map((ei) => ({
            fromLabel: model.nodes[model.edges[ei].fromIdx].label,
            toLabel: model.nodes[model.edges[ei].toIdx].label,
            predicate: model.edges[ei].label || '',
          })),
        }];
      }
    }

    if (!activeGroups.length) {
      return {
        elevationMode: false,
        contours,
        badges,
        planes25D: [],
        virtualEdges: [],
        hiddenByFilter: model.primaryCount,
        layoutSpec: { strategy: 'contradiction', freezeHome: true, params: { clusters: [] } },
        cameraHint: { action: 'fit', targetIds: [], padding: 60, maxZoom: 1.4 },
        panelData: {
          lens: 'contradiction',
          contradictionInfo: { empty: true, totalGroups: cData.totalGroups, groups: cData.groups },
          deadEndEscape: null,
          trailInfo,
        },
      };
    }

    const visibleSet = new Set();
    const clusters = [];
    const displayGroups = state.activeContradictionGroupId ? activeGroups : activeGroups.slice(0, 12);
    const panelGroups = state.activeContradictionGroupId ? activeGroups : activeGroups.slice(0, 30);

    for (let gi = 0; gi < displayGroups.length; gi++) {
      const grp = displayGroups[gi];
      for (let k = 0; k < grp.nodeIdxs.length; k++) {
        const idx = grp.nodeIdxs[k];
        visibleSet.add(idx);
        const spec = nodeSpecs[idx];
        spec.visible = true;
        spec.alpha = 1;
        spec.radius = clamp(spec.radius + 1.0, 5.0, 9.2);
        // HD12: neutral high-contrast concentric double tension ring (SHAPE_TENSION_RING = 3) on conflict witness nodes.
        spec.ring = {
          radiusOffset: 3.4,
          width: 1.5,
          colorRgba: theme.tensionRing,
          alpha: 0.9,
          dashPeriod: 5,
          isTensionDouble: true,
          gapPx: 2.5,
        };
        spec.labelPriority = 92 - gi;
        spec.labelFontSize = 12;
        spec.labelBold = true;
        spec.labelMaxLines = 1;
        spec.pass = 1;
        spec.trailIndex = trailInfo.nodeStep.get(idx) || 0;
      }

      // Opposing subtle curve only when multiple edges share the exact same node pair; full c0 -> c1 endpoint gradient (NO opaque black lines).
      const pairCounts = new Map();
      for (let k = 0; k < grp.edgeIdxs.length; k++) {
        const e = model.edges[grp.edgeIdxs[k]];
        pairCounts.set(e.pairKey, (pairCounts.get(e.pairKey) || 0) + 1);
      }
      const pairSeenCount = new Map();
      const conflictInfCol = inferredEdgeColor(theme);
      for (let k = 0; k < grp.edgeIdxs.length; k++) {
        const eIdx = grp.edgeIdxs[k];
        const e = model.edges[eIdx];
        const totalForPair = pairCounts.get(e.pairKey) || 1;
        const ordinal = pairSeenCount.get(e.pairKey) || 0;
        pairSeenCount.set(e.pairKey, ordinal + 1);
        const band = Math.floor(ordinal / 2) + 1;
        const sign = ordinal % 2 === 0 ? 1 : -1;

        const spec = edgeSpecs[eIdx];
        spec.visible = true;
        spec.pass = 1;
        spec.width = 1.2;
        spec.alpha = 0.88;
        spec.c0Rgba = e.inferred ? conflictInfCol : colorForType(model.nodes[e.fromIdx].group);
        spec.c1Rgba = e.inferred ? conflictInfCol : colorForType(model.nodes[e.toIdx].group);
        if (e.inferred) {
          spec.dashOn = 4;
          spec.dashGap = 4;
        }
        spec.curveOffsetPx = totalForPair > 1 ? sign * (18 * band) : 0;
        spec.flowPacket = !state.reducedMotion && e.fromIdx !== e.toIdx;
        spec.predicateLabel = e.label || '';
        spec.isContradiction = true;
      }

      const cid = 'tension_cluster_' + grp.id;
      const badge = {
        id: 'badge_' + cid,
        contourId: cid,
        kind: 'tension_header',
        text: contradictionGroupTitle(model, grp) || lbl(state, 'contradictionTitle', 'Conflict'),
        subtext: lbl(state, 'contradictionAssertions', '{count} assertions', { count: grp.assertions.length }),
        groupId: grp.id,
        priority: 90 - gi,
      };
      contours.push({
        id: cid,
        kind: 'tension_cluster',
        organic: true,
        space: 'world',
        memberIdxs: grp.nodeIdxs.slice(),
        padWorld: 30,
        padPx: 36,
        wx: 0,
        wy: 0,
        halfW: 0,
        halfH: 0,
        wz: 0,
        cornerR: 24,
        strokeWidth: 1.6,
        dashPeriod: 6,
        angleRad: 0,
        fillRgba: theme.hullFillActive,
        strokeRgba: theme.hullStrokeActive,
        pass: 0,
        badge,
      });
      badges.push(badge);
      clusters.push({ id: grp.id, nodeIdxs: grp.nodeIdxs.slice() });
    }

    const visibleIds = Array.from(visibleSet).map((idx) => model.nodes[idx].id);

    return {
      elevationMode: false,
      contours,
      badges,
      planes25D: [],
      virtualEdges: [],
      hiddenByFilter: Math.max(0, model.primaryCount - visibleIds.length),
      layoutSpec: {
        strategy: 'contradiction',
        freezeHome: true,
        params: { clusters },
      },
      cameraHint: {
        action: 'fit',
        targetIds: visibleIds,
        padding: 64,
        maxZoom: 1.5,
      },
      panelData: {
        lens: 'contradiction',
        contradictionInfo: {
          empty: false,
          activeGroupId: state.activeContradictionGroupId,
          totalGroups: cData.totalGroups,
          groups: panelGroups,
        },
        deadEndEscape: null,
        trailInfo,
      },
    };
  }

  // =========================================================================
  // LENS 5: DISCOVERY (2-Hop Triadic Closure Gaps across Mediators)
  // =========================================================================
  function projectDiscoveryScene(model, intel, state, theme, trailInfo, nodeSpecs, edgeSpecs) {
    const contours = [];
    const badges = [];
    const virtualEdges = [];

    const disc = CG.Intelligence.computeDiscoveryLensData(model, intel, state.similarityMap, {
      scopeUnitId: state.discoveryScopeUnitId,
      maxPairs: 12,
    });

    if (!disc.candidates.length) {
      return {
        elevationMode: false,
        contours,
        badges,
        planes25D: [],
        virtualEdges,
        hiddenByFilter: model.primaryCount,
        layoutSpec: { strategy: 'discovery', freezeHome: true, params: { pairs: [] } },
        cameraHint: { action: 'fit', targetIds: [], padding: 60, maxZoom: 1.4 },
        panelData: {
          lens: 'discovery',
          discoveryInfo: Object.assign({}, disc, { empty: true }),
          deadEndEscape: null,
          trailInfo,
        },
      };
    }

    const visibleSet = new Set();
    const layoutPairs = [];

    for (let k = 0; k < disc.candidates.length; k++) {
      const c = disc.candidates[k];
      const meds = c.nonSuperhubMediators.length ? c.nonSuperhubMediators.slice(0, 2) : c.mediators.slice(0, 2);
      const groupMembers = [c.fromIdx, c.toIdx, ...meds];
      for (let m = 0; m < groupMembers.length; m++) visibleSet.add(groupMembers[m]);

      // Style endpoint pair with dashed candidate halo rings.
      const endpoints = [c.fromIdx, c.toIdx];
      for (let ei = 0; ei < endpoints.length; ei++) {
        const idx = endpoints[ei];
        const spec = nodeSpecs[idx];
        spec.visible = true;
        spec.alpha = 0.98;
        spec.radius = clamp(spec.radius + 0.8, 4.5, 8.8);
        spec.ring = { radiusOffset: 3.0, width: 1.3, colorRgba: inferredEdgeColor(theme), alpha: 0.78, dashPeriod: 4, isTensionDouble: false, gapPx: 0 };
        spec.labelPriority = 90 - k;
        spec.labelFontSize = 12;
        spec.labelBold = true;
        spec.labelMaxLines = 1;
        spec.pass = 1;
        spec.trailIndex = trailInfo.nodeStep.get(idx) || 0;
      }

      // Style mediators.
      for (let mi = 0; mi < meds.length; mi++) {
        const mIdx = meds[mi];
        const spec = nodeSpecs[mIdx];
        if (!spec.visible) {
          spec.visible = true;
          spec.alpha = 0.84;
          spec.radius = clamp(spec.radius, 3.2, 6.8);
          spec.labelPriority = 65 - k;
          spec.labelFontSize = 11;
          spec.labelBold = false;
          spec.labelMaxLines = 1;
          spec.pass = 0;
        }
      }

      // Dashed [6, 4] curved virtual gap bridge between u and v (A2).
      const gapParts = [];
      if (c.sharedDocCount >= 2) gapParts.push(lbl(state, 'discDocs', '{count} docs', { count: c.sharedDocCount }));
      if (meds.length) gapParts.push(lbl(state, 'discVia', '{count} via', { count: meds.length }));
      if (c.hasCosineBonus) gapParts.push('cos ' + c.cosine.toFixed(2));

      const discInfCol = inferredEdgeColor(theme);
      virtualEdges.push({
        idx: -1 - k,
        id: 'vdisc:' + c.fromId + '->' + c.toId,
        fromIdx: c.fromIdx,
        toIdx: c.toIdx,
        visible: true,
        width: 1.1,
        alpha: 0.76,
        c0Rgba: discInfCol,
        c1Rgba: discInfCol,
        dashOn: 4,
        dashGap: 4,
        curveOffsetPx: -18,
        arrow: false,
        flowPacket: !state.reducedMotion,
        predicateLabel: gapParts.join(' · ') || lbl(state, 'discGap', '2-hop gap'),
        isVirtualGap: true,
        isContradiction: false,
        isBridge: false,
        isRemoteEdge: false,
        layerZ: 0,
        pass: 1,
      });

      const cid = 'discovery_triad_' + k;
      contours.push({
        id: cid,
        kind: 'unit_hull',
        organic: true,
        space: 'world',
        memberIdxs: groupMembers,
        padWorld: 26,
        padPx: 26,
        wx: 0,
        wy: 0,
        halfW: 0,
        halfH: 0,
        wz: 0,
        cornerR: 22,
        strokeWidth: 1.1,
        dashPeriod: 5,
        angleRad: 0,
        fillRgba: theme.hullFill,
        strokeRgba: theme.hullStroke,
        pass: 0,
        badge: k < 6 ? { id: 'badge_' + cid, contourId: cid, kind: 'discovery_triad', text: c.fromLabel + ' / ' + c.toLabel, subtext: gapParts.join(' · '), priority: 75 - k } : null,
      });
      if (k < 6) badges.push(contours[contours.length - 1].badge);

      layoutPairs.push({ fromIdx: c.fromIdx, toIdx: c.toIdx, mediators: meds });
    }

    // Show actual mediator edges connecting endpoints to their shared mediators.
    for (let eIdx = 0; eIdx < model.edges.length; eIdx++) {
      const e = model.edges[eIdx];
      if (e.isBridge || e.isRemoteEdge) continue;
      if (!visibleSet.has(e.fromIdx) || !visibleSet.has(e.toIdx)) continue;
      const spec = edgeSpecs[eIdx];
      const discEdgeInf = inferredEdgeColor(theme);
      spec.visible = true;
      spec.pass = 0;
      spec.width = 0.75;
      spec.alpha = 0.48;
      spec.c0Rgba = e.inferred ? discEdgeInf : colorForType(model.nodes[e.fromIdx].group);
      spec.c1Rgba = e.inferred ? discEdgeInf : colorForType(model.nodes[e.toIdx].group);
      if (e.inferred) {
        spec.dashOn = 4;
        spec.dashGap = 4;
      }
      spec.flowPacket = !state.reducedMotion;
    }

    const visibleIds = Array.from(visibleSet).map((idx) => model.nodes[idx].id);

    return {
      elevationMode: false,
      contours,
      badges,
      planes25D: [],
      virtualEdges,
      hiddenByFilter: Math.max(0, model.primaryCount - visibleIds.length),
      layoutSpec: {
        strategy: 'discovery',
        freezeHome: true,
        params: { pairs: layoutPairs },
      },
      cameraHint: {
        action: 'fit',
        targetIds: visibleIds,
        padding: 60,
        maxZoom: 1.5,
      },
      panelData: {
        lens: 'discovery',
        discoveryInfo: Object.assign({}, disc, { empty: false }),
        deadEndEscape: null,
        trailInfo,
      },
    };
  }

  // --- Main Pure SceneSpec Projector ---
  function computeScene(model, intel, rawState, rawThemeTokens) {
    const state = normalizeState(rawState);
    const theme = resolveThemeTokens(rawThemeTokens);
    const lodTier = resolveLodTier(state.zoomScale);
    const trailInfo = buildTrailLookup(model, state.trail);

    const nodeSpecs = new Array(model.nodes.length);
    for (let i = 0; i < model.nodes.length; i++) nodeSpecs[i] = makeBaseNodeSpec(model, intel, i, theme);

    const edgeSpecs = new Array(model.edges.length);
    for (let i = 0; i < model.edges.length; i++) edgeSpecs[i] = makeBaseEdgeSpec(model.edges[i], theme);

    let lensResult;
    if (state.lens === 'focus') {
      lensResult = projectFocusScene(model, intel, state, theme, trailInfo, nodeSpecs, edgeSpecs);
    } else if (state.lens === 'bridge') {
      lensResult = projectBridgeScene(model, intel, state, theme, trailInfo, nodeSpecs, edgeSpecs);
    } else if (state.lens === 'contradiction') {
      lensResult = projectContradictionScene(model, intel, state, theme, trailInfo, nodeSpecs, edgeSpecs);
    } else if (state.lens === 'discovery') {
      lensResult = projectDiscoveryScene(model, intel, state, theme, trailInfo, nodeSpecs, edgeSpecs);
    } else {
      lensResult = projectMapScene(model, intel, state, theme, lodTier, trailInfo, nodeSpecs, edgeSpecs);
    }

    const allEdges = lensResult.virtualEdges && lensResult.virtualEdges.length
      ? edgeSpecs.concat(lensResult.virtualEdges)
      : edgeSpecs;

    let visibleNodes = 0;
    for (let i = 0; i < nodeSpecs.length; i++) if (nodeSpecs[i].visible) visibleNodes++;
    let visibleEdges = 0;
    for (let i = 0; i < allEdges.length; i++) if (allEdges[i].visible) visibleEdges++;

    sceneVersionCounter += 1;

    return {
      version: sceneVersionCounter,
      lens: state.lens,
      lodTier,
      elevationMode: Boolean(lensResult.elevationMode && state.lens === 'map'),
      transition: {
        kind: state.reducedMotion ? 'snap' : (state.transitionKind || 'morph'),
        durationMs: state.reducedMotion ? 0 : 360,
        pivotFromId: state.pivotFromId || null,
        pivotToId: state.pivotToId || null,
        reducedMotion: Boolean(state.reducedMotion),
      },
      nodes: nodeSpecs,
      edges: allEdges,
      contours: lensResult.contours,
      badges: lensResult.badges,
      planes25D: lensResult.planes25D,
      layoutSpec: lensResult.layoutSpec,
      panelData: lensResult.panelData,
      cameraHint: lensResult.cameraHint,
      stats: {
        visibleNodes,
        totalNodes: model.nodes.length,
        primaryNodes: model.primaryCount,
        visibleEdges,
        totalEdges: allEdges.length,
        visibleContours: lensResult.contours.length,
        hiddenByFilter: lensResult.hiddenByFilter,
        activeUnits: intel && intel.units ? intel.units.length : 0,
        trailLength: trailInfo.steps.length,
      },
    };
  }

  CG.ViewModel = {
    computeScene,
    createDefaultState,
    normalizeState,
    resolveLodTier,
  };
})(typeof window !== 'undefined' ? window : globalThis);

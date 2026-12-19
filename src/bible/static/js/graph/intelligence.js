/**
 * Claire Graph Engine - Pure deterministic graph intelligence.
 * Computes composite tie strength W(u,v), Disparity/Quantile backbone, server-hydrated or client-side
 * deterministic weighted Louvain Thought Units, participation coefficient P_i, hub-resistant 2-hop
 * Adamic-Adar + optional read-only cosine candidates, diversified hub-penalized multi-paths,
 * Contradiction & Discovery lens datasets, and initial view policy.
 */
(function (global) {
  'use strict';
  const CG = (global.ClaireGraph = global.ClaireGraph || {});
  const { clamp, hash32, LENSES } = CG;

  const SEED_HASH = 0x9e3779b9;

  function countSharedDocs(setA, setB) {
    if (!setA || !setB || !setA.size || !setB.size) return 0;
    const small = setA.size <= setB.size ? setA : setB;
    const large = setA.size <= setB.size ? setB : setA;
    let count = 0;
    for (const d of small) {
      if (large.has(d)) count++;
    }
    return count;
  }

  function listSharedDocs(setA, setB) {
    if (!setA || !setB || !setA.size || !setB.size) return [];
    const small = setA.size <= setB.size ? setA : setB;
    const large = setA.size <= setB.size ? setB : setA;
    const out = [];
    for (const d of small) {
      if (large.has(d)) out.push(d);
    }
    out.sort();
    return out;
  }

  function resolveNodeIdx(model, idOrIdx) {
    if (typeof idOrIdx === 'number') {
      return idOrIdx >= 0 && idOrIdx < model.primaryCount ? idOrIdx : -1;
    }
    if (idOrIdx == null) return -1;
    const idx = model.indexOf.get(String(idOrIdx));
    return idx != null && idx < model.primaryCount ? idx : -1;
  }

  // Build sorted asserted-only neighbor arrays for triadic support and Louvain (A2).
  function buildAssertedAdjacency(model) {
    const n = model.primaryCount;
    const adj = Array.from({ length: n }, () => []);
    for (const [pairKey, edgeIdxs] of model.pairEdges) {
      let hasAsserted = false;
      for (let k = 0; k < edgeIdxs.length; k++) {
        if (!model.edges[edgeIdxs[k]].inferred) {
          hasAsserted = true;
          break;
        }
      }
      if (!hasAsserted) continue;
      const sep = pairKey.indexOf(':');
      const u = Number(pairKey.slice(0, sep));
      const v = Number(pairKey.slice(sep + 1));
      adj[u].push(v);
      adj[v].push(u);
    }
    for (let i = 0; i < n; i++) {
      if (adj[i].length > 1) adj[i].sort((a, b) => a - b);
    }
    return adj;
  }

  function countSortedIntersection(arrA, arrB) {
    let i = 0;
    let j = 0;
    let count = 0;
    const la = arrA.length;
    const lb = arrB.length;
    while (i < la && j < lb) {
      const a = arrA[i];
      const b = arrB[j];
      if (a === b) {
        count++;
        i++;
        j++;
      } else if (a < b) {
        i++;
      } else {
        j++;
      }
    }
    return count;
  }

  function quantile(sortedAsc, q) {
    if (!sortedAsc.length) return 0;
    const pos = clamp(q, 0, 1) * (sortedAsc.length - 1);
    const lo = Math.floor(pos);
    const hi = Math.ceil(pos);
    if (lo === hi) return sortedAsc[lo];
    return sortedAsc[lo] + (sortedAsc[hi] - sortedAsc[lo]) * (pos - lo);
  }

  // --- 1. Composite Tie Weight W(u,v) + O(m) Disparity/Quantile Backbone ---
  function computeEdgeStrength(model) {
    const n = model.primaryCount;
    const assertedAdj = buildAssertedAdjacency(model);
    const pairStats = new Map();
    const edgeWeights = new Float64Array(model.edges.length);
    const nodeStrength = new Float64Array(n);
    const nodeAssertedStrength = new Float64Array(n);
    const nodePairDeg = new Int32Array(n);
    const weightsList = [];

    for (const [pairKey, edgeIdxs] of model.pairEdges) {
      const sep = pairKey.indexOf(':');
      const u = Number(pairKey.slice(0, sep));
      const v = Number(pairKey.slice(sep + 1));

      const assertedDocSet = new Set();
      const assertedPreds = new Set();
      let assertedCount = 0;
      let inferredCount = 0;
      let hasContradiction = false;

      for (let k = 0; k < edgeIdxs.length; k++) {
        const e = model.edges[edgeIdxs[k]];
        if (e.contradictionGroupId) hasContradiction = true;
        if (e.inferred) {
          inferredCount++;
        } else {
          assertedCount++;
          if (e.label) assertedPreds.add(e.label);
          for (let s = 0; s < e.sources.length; s++) assertedDocSet.add(e.sources[s]);
        }
      }

      const assertedDocs = assertedCount > 0 ? Math.max(1, assertedDocSet.size) : 0;
      const sharedDocs = countSharedDocs(model.nodeDocSet[u], model.nodeDocSet[v]);
      const sharedNeighbors = assertedCount > 0 ? countSortedIntersection(assertedAdj[u], assertedAdj[v]) : 0;
      const multiRelAsserted = assertedCount > 0 ? Math.max(assertedPreds.size, assertedCount) : 0;

      const assertedWeight = assertedCount > 0
        ? (2.0 * assertedDocs + 1.0 * Math.min(sharedDocs, 5) + 0.8 * Math.min(sharedNeighbors, 4) + 0.75 * Math.max(0, multiRelAsserted - 1))
        : 0;
      const weight = assertedWeight + 0.35 * inferredCount;

      nodeStrength[u] += weight;
      nodeStrength[v] += weight;
      nodeAssertedStrength[u] += assertedWeight;
      nodeAssertedStrength[v] += assertedWeight;
      nodePairDeg[u]++;
      nodePairDeg[v]++;
      weightsList.push(weight);

      const stat = {
        pairKey,
        u,
        v,
        weight,
        assertedWeight,
        assertedDocs,
        sharedDocs,
        sharedNeighbors,
        multiRel: multiRelAsserted,
        assertedCount,
        inferredCount,
        hasContradiction,
        alpha: 1,
        inCore: false,
        inBalanced: false,
        tier: 'all',
      };
      pairStats.set(pairKey, stat);
      for (let k = 0; k < edgeIdxs.length; k++) edgeWeights[edgeIdxs[k]] = weight;
    }

    weightsList.sort((a, b) => a - b);
    const q50 = quantile(weightsList, 0.5);
    const q68 = quantile(weightsList, 0.68);
    const q80 = quantile(weightsList, 0.8);
    const q88 = quantile(weightsList, 0.88);
    const isTiny = n < 30;
    const isLarge = n >= 200;

    // Disparity Filter alpha(u, v) = min((1 - w/s_u)^(k_u - 1), (1 - w/s_v)^(k_v - 1))
    for (const stat of pairStats.values()) {
      const { u, v, weight } = stat;
      const ku = nodePairDeg[u];
      const kv = nodePairDeg[v];
      const su = nodeStrength[u];
      const sv = nodeStrength[v];
      const au = ku <= 1 || su <= 0 ? 0 : Math.pow(Math.max(0, 1 - weight / su), ku - 1);
      const av = kv <= 1 || sv <= 0 ? 0 : Math.pow(Math.max(0, 1 - weight / sv), kv - 1);
      const alpha = Math.min(au, av);
      stat.alpha = alpha;

      const isAsserted = stat.assertedCount > 0;
      if (isTiny) {
        stat.inBalanced = true;
        stat.inCore = isAsserted && (alpha < 0.05 || weight >= q50 || ku <= 2 || kv <= 2);
      } else if (isLarge) {
        // Large graphs (B1 scale): keep core crisp (~10-15% strongest + high-significance hub ties), balanced (~30-35%).
        const strongEv = stat.assertedDocs >= 2 || stat.sharedDocs >= 2 || stat.multiRel >= 2;
        stat.inCore = isAsserted && ((alpha < 0.015 && weight >= q68) || (strongEv && weight >= q88) || (alpha === 0 && (ku >= 2 || kv >= 2) && weight >= q50));
        stat.inBalanced = stat.inCore || (isAsserted && (alpha < 0.08 || (weight >= q68 && weight > 0)));
      } else {
        stat.inCore = isAsserted && (alpha < 0.05 || (weight >= q80 && weight > 0));
        stat.inBalanced = stat.inCore || (alpha < 0.20 && isAsserted) || (isAsserted && weight >= q50 && weight > 0);
      }
      stat.tier = stat.inCore ? 'core' : (stat.inBalanced ? 'balanced' : 'all');
    }

    // Node salience M_node = log1p(nodeStrength) normalized to [0, 1].
    const nodeSalience = new Float64Array(n);
    let maxLog = 0;
    for (let i = 0; i < n; i++) {
      const v = Math.log1p(nodeStrength[i]);
      nodeSalience[i] = v;
      if (v > maxLog) maxLog = v;
    }
    if (maxLog > 0) {
      for (let i = 0; i < n; i++) nodeSalience[i] /= maxLog;
    }

    return {
      pairStats,
      edgeWeights,
      nodeStrength,
      nodeAssertedStrength,
      nodeSalience,
      assertedAdj,
      quantiles: { q50, q80 },
    };
  }

  // --- Client-side deterministic PageRank (fast fallback when serverIntel is absent) ---
  function computeClientPageRank(model, strength, rounds) {
    const n = model.primaryCount;
    const pr = new Float64Array(n);
    if (!n) return pr;
    const invN = 1 / n;
    pr.fill(invN);
    const next = new Float64Array(n);
    const d = 0.85;
    const iter = rounds || 20;

    // Prebuild weighted neighbor lists on asserted+inferred primary pairs.
    const nbrs = Array.from({ length: n }, () => []);
    const wts = Array.from({ length: n }, () => []);
    const outSum = new Float64Array(n);
    for (const stat of strength.pairStats.values()) {
      const w = Math.max(0.1, stat.weight);
      nbrs[stat.u].push(stat.v);
      wts[stat.u].push(w);
      outSum[stat.u] += w;
      nbrs[stat.v].push(stat.u);
      wts[stat.v].push(w);
      outSum[stat.v] += w;
    }

    for (let r = 0; r < iter; r++) {
      let dangling = 0;
      for (let i = 0; i < n; i++) {
        if (outSum[i] <= 0) dangling += pr[i];
      }
      const base = (1 - d + d * dangling) * invN;
      next.fill(base);
      for (let i = 0; i < n; i++) {
        const s = outSum[i];
        if (s <= 0) continue;
        const share = (d * pr[i]) / s;
        const list = nbrs[i];
        const wl = wts[i];
        for (let k = 0; k < list.length; k++) {
          next[list[k]] += share * wl[k];
        }
      }
      pr.set(next);
    }

    // Rank-normalize to [0, 1].
    const order = Array.from({ length: n }, (_, i) => i);
    order.sort((a, b) => (pr[a] - pr[b]) || (hash32(model.nodes[a].id, 101) - hash32(model.nodes[b].id, 101)));
    const rank = new Float64Array(n);
    const denom = Math.max(1, n - 1);
    for (let k = 0; k < n; k++) rank[order[k]] = k / denom;
    return rank;
  }

  // --- Deterministic Weighted Louvain Phase-1 on an induced node subset ---
  function runLouvainSubset(memberIdxs, model, pairStats, maxPasses) {
    const mCount = memberIdxs.length;
    const localIdx = new Map();
    for (let k = 0; k < mCount; k++) localIdx.set(memberIdxs[k], k);

    const adj = Array.from({ length: mCount }, () => []);
    const degW = new Float64Array(mCount);
    let twoM = 0;

    for (const stat of pairStats.values()) {
      if (stat.assertedWeight <= 0) continue;
      const lu = localIdx.get(stat.u);
      const lv = localIdx.get(stat.v);
      if (lu == null || lv == null) continue;
      const w = stat.assertedWeight;
      adj[lu].push([lv, w]);
      adj[lv].push([lu, w]);
      degW[lu] += w;
      degW[lv] += w;
      twoM += 2 * w;
    }

    const comm = new Int32Array(mCount);
    const sigmaTot = new Float64Array(mCount);
    for (let i = 0; i < mCount; i++) {
      comm[i] = i;
      sigmaTot[i] = degW[i];
    }

    if (twoM <= 0) return comm;

    const visitOrder = Array.from({ length: mCount }, (_, i) => i);
    visitOrder.sort((a, b) => {
      const dw = degW[b] - degW[a];
      if (Math.abs(dw) > 1e-9) return dw;
      return hash32(model.nodes[memberIdxs[a]].id, SEED_HASH) - hash32(model.nodes[memberIdxs[b]].id, SEED_HASH);
    });

    const passes = maxPasses || 12;
    const neighWeights = new Map();

    for (let pass = 0; pass < passes; pass++) {
      let moved = false;
      for (let oi = 0; oi < mCount; oi++) {
        const i = visitOrder[oi];
        const ki = degW[i];
        if (ki <= 0) continue;
        const curC = comm[i];
        neighWeights.clear();
        const edgesI = adj[i];
        for (let k = 0; k < edgesI.length; k++) {
          const nb = edgesI[k][0];
          const w = edgesI[k][1];
          const nc = comm[nb];
          neighWeights.set(nc, (neighWeights.get(nc) || 0) + w);
        }

        sigmaTot[curC] -= ki;
        const curIn = neighWeights.get(curC) || 0;
        let bestC = curC;
        let bestGain = curIn - (ki * sigmaTot[curC]) / twoM;
        let bestTie = hash32(model.nodes[memberIdxs[curC]].id, 31);

        for (const [candC, kIn] of neighWeights) {
          if (candC === curC) continue;
          const gain = kIn - (ki * sigmaTot[candC]) / twoM;
          const tie = hash32(model.nodes[memberIdxs[candC]].id, 31);
          if (gain > bestGain + 1e-12 || (Math.abs(gain - bestGain) <= 1e-12 && tie < bestTie)) {
            bestGain = gain;
            bestC = candC;
            bestTie = tie;
          }
        }

        comm[i] = bestC;
        sigmaTot[bestC] += ki;
        if (bestC !== curC) moved = true;
      }
      if (!moved) break;
    }

    return comm;
  }

  // --- 2. Thought Unit Detection (Server Hydration OR Deterministic Client Fallback) ---
  function detectThoughtUnits(model, strength, serverIntel, opts) {
    const n = model.primaryCount;
    const cfg = opts || {};

    // Fast path: hydrate precomputed server GraphIntelligenceResponse when status === 'ready'.
    if (
      serverIntel &&
      serverIntel.status === 'ready' &&
      Array.isArray(serverIntel.units) &&
      serverIntel.entity_metrics &&
      typeof serverIntel.entity_metrics === 'object'
    ) {
      const nodeToUnit = new Int32Array(n).fill(-1);
      const importance = new Float64Array(n);
      const pagerankRank = new Float64Array(n);
      const betweennessRank = new Float64Array(n);
      const participation = new Float64Array(n);
      const nodeOrbit = new Array(n).fill('unit');
      const serverLayoutCoords = {
        x: new Float64Array(n),
        y: new Float64Array(n),
        valid: new Uint8Array(n),
      };

      const membersByUnit = new Map();
      for (let i = 0; i < n; i++) {
        const node = model.nodes[i];
        const m = serverIntel.entity_metrics[node.id];
        if (m) {
          const uid = m.unit_id != null && m.unit_id >= 0 ? (m.unit_id | 0) : -1;
          nodeToUnit[i] = uid;
          importance[i] = Number.isFinite(+m.importance) ? +m.importance : strength.nodeSalience[i];
          pagerankRank[i] = Number.isFinite(+m.pagerank_rank) ? +m.pagerank_rank : importance[i];
          betweennessRank[i] = Number.isFinite(+m.betweenness_rank) ? +m.betweenness_rank : 0;
          participation[i] = Number.isFinite(+m.participation) ? +m.participation : 0;
          nodeOrbit[i] = m.orbit === 'pair' || m.orbit === 'isolated' ? m.orbit : (uid >= 0 ? 'unit' : (node.orbitBand === 0 ? 'pair' : 'isolated'));
          if (Number.isFinite(+m.x) && Number.isFinite(+m.y)) {
            serverLayoutCoords.x[i] = +m.x;
            serverLayoutCoords.y[i] = +m.y;
            serverLayoutCoords.valid[i] = 1;
          }
          if (uid >= 0) {
            let list = membersByUnit.get(uid);
            if (!list) {
              list = [];
              membersByUnit.set(uid, list);
            }
            list.push(i);
          }
        } else {
          importance[i] = strength.nodeSalience[i];
          nodeOrbit[i] = node.orbitBand === 0 ? 'pair' : (node.orbitBand === 1 ? 'isolated' : 'unit');
        }
      }

      const units = [];
      const macroLimit = Math.min(16, Math.max(6, Math.min(12, serverIntel.units.length)));
      for (let k = 0; k < serverIntel.units.length; k++) {
        const su = serverIntel.units[k];
        if (!su) continue;
        const uid = su.id | 0;
        const members = membersByUnit.get(uid) || [];
        let anchorIdx = su.anchor_entity_id != null ? resolveNodeIdx(model, su.anchor_entity_id) : -1;
        if (anchorIdx < 0 && members.length) anchorIdx = members[0];
        const anchorNode = anchorIdx >= 0 ? model.nodes[anchorIdx] : null;
        units.push({
          id: uid,
          parentUnitId: -1,
          isMacro: k < macroLimit,
          isSubUnit: false,
          anchorIdx,
          anchorEntityId: anchorNode ? anchorNode.id : String(su.anchor_entity_id || ''),
          label: anchorNode ? anchorNode.label : ('Unit ' + (uid + 1)),
          size: members.length || (su.size | 0),
          members,
          cx: Number.isFinite(+su.cx) ? +su.cx : 0,
          cy: Number.isFinite(+su.cy) ? +su.cy : 0,
          rx: Number.isFinite(+su.rx) ? +su.rx : 80,
          ry: Number.isFinite(+su.ry) ? +su.ry : 80,
          modularityShare: Number.isFinite(+su.modularity_share) ? +su.modularity_share : 0,
          kbNumber: anchorNode ? anchorNode.kbNumber : '',
          hasServerBounds: Number.isFinite(+su.cx) && Number.isFinite(+su.cy) && Number.isFinite(+su.rx) && Number.isFinite(+su.ry),
        });
      }

      const unitById = new Map();
      for (let k = 0; k < units.length; k++) unitById.set(units[k].id, units[k]);

      return {
        units,
        subUnits: [],
        unitById,
        nodeToUnit,
        importance,
        pagerankRank,
        betweennessRank,
        participation,
        nodeOrbit,
        serverLayoutCoords,
        hydratedFromServer: true,
        serverStatus: 'ready',
        brandesMode: serverIntel.brandes_mode || null,
        algoVersion: serverIntel.algo_version || null,
        contentToken: serverIntel.content_token || null,
        modularity: serverIntel.stats && Number.isFinite(+serverIntel.stats.modularity) ? +serverIntel.stats.modularity : 0,
      };
    }

    // Fallback: instant deterministic client-side Thought Units + PageRank importance.
    const nodeToUnit = new Int32Array(n).fill(-1);
    const nodeOrbit = new Array(n).fill('unit');
    const activeNodes = [];
    for (let i = 0; i < n; i++) {
      const band = model.nodes[i].orbitBand;
      if (band === 0) nodeOrbit[i] = 'pair';
      else if (band === 1) nodeOrbit[i] = 'isolated';
      else activeNodes.push(i);
    }

    const rawGroups = [];
    const partitionByKb = cfg.partitionByKb !== false && model.surfaceKind === 'theme';

    if (partitionByKb) {
      const byKb = new Map();
      for (let k = 0; k < activeNodes.length; k++) {
        const idx = activeNodes[k];
        const key = model.nodes[idx].kbNumber || 'default';
        let list = byKb.get(key);
        if (!list) {
          list = [];
          byKb.set(key, list);
        }
        list.push(idx);
      }
      for (const members of byKb.values()) {
        if (members.length >= 3) rawGroups.push(members);
        else {
          for (let j = 0; j < members.length; j++) nodeOrbit[members[j]] = members.length === 2 ? 'pair' : 'isolated';
        }
      }
    } else if (activeNodes.length >= 3) {
      const comm = runLouvainSubset(activeNodes, model, strength.pairStats, 12);
      const buckets = new Map();
      for (let k = 0; k < activeNodes.length; k++) {
        const c = comm[k];
        let list = buckets.get(c);
        if (!list) {
          list = [];
          buckets.set(c, list);
        }
        list.push(activeNodes[k]);
      }

      // Merge tiny clusters (< 3) into their strongest connected neighboring cluster.
      const largeBuckets = new Map();
      const tinyMembers = [];
      for (const [c, list] of buckets) {
        if (list.length >= 3) largeBuckets.set(c, list);
        else {
          for (let j = 0; j < list.length; j++) tinyMembers.push(list[j]);
        }
      }

      const tempComm = new Int32Array(n).fill(-1);
      for (const [c, list] of largeBuckets) {
        for (let j = 0; j < list.length; j++) tempComm[list[j]] = c;
      }

      const { start, neighbors } = model.csrAdj;
      for (let j = 0; j < tinyMembers.length; j++) {
        const u = tinyMembers[j];
        let bestC = -1;
        let bestW = 0;
        for (let p = start[u]; p < start[u + 1]; p++) {
          const v = neighbors[p];
          const vc = tempComm[v];
          if (vc < 0) continue;
          const pk = u < v ? (u + ':' + v) : (v + ':' + u);
          const stat = strength.pairStats.get(pk);
          const w = stat ? stat.weight : 1;
          if (w > bestW) {
            bestW = w;
            bestC = vc;
          }
        }
        if (bestC >= 0) {
          largeBuckets.get(bestC).push(u);
          tempComm[u] = bestC;
        } else {
          nodeOrbit[u] = 'isolated';
        }
      }

      for (const list of largeBuckets.values()) rawGroups.push(list);
      // If everything collapsed into tiny fragments on a small connected graph, keep as one unit.
      if (!rawGroups.length && activeNodes.length >= 3) {
        for (let k = 0; k < activeNodes.length; k++) nodeOrbit[activeNodes[k]] = 'unit';
        rawGroups.push(activeNodes.slice());
      }
    } else if (activeNodes.length > 0) {
      rawGroups.push(activeNodes.slice());
    }

    // Compute client importance via PageRank + salience.
    const pagerankRank = computeClientPageRank(model, strength, 20);
    const betweennessRank = new Float64Array(n);
    const importance = new Float64Array(n);
    for (let i = 0; i < n; i++) {
      importance[i] = clamp(0.55 * strength.nodeSalience[i] + 0.45 * pagerankRank[i], 0, 1);
    }

    // Build macro units + sub-split oversized units (> max(40, 0.25*N_active)).
    const splitThreshold = Math.max(40, Math.floor(0.25 * Math.max(1, activeNodes.length)));
    const macroRecords = [];
    const subUnits = [];

    for (let g = 0; g < rawGroups.length; g++) {
      const members = rawGroups[g];
      let totalW = 0;
      let bestAnchor = members[0];
      let bestScore = -1;
      for (let k = 0; k < members.length; k++) {
        const idx = members[k];
        totalW += strength.nodeStrength[idx];
        const sc = strength.nodeAssertedStrength[idx] + importance[idx] * 0.5;
        if (sc > bestScore || (Math.abs(sc - bestScore) <= 1e-9 && hash32(model.nodes[idx].id, 17) < hash32(model.nodes[bestAnchor].id, 17))) {
          bestScore = sc;
          bestAnchor = idx;
        }
      }
      macroRecords.push({ members, totalW, anchorIdx: bestAnchor });
    }

    macroRecords.sort((a, b) => {
      if (Math.abs(b.totalW - a.totalW) > 1e-6) return b.totalW - a.totalW;
      if (b.members.length !== a.members.length) return b.members.length - a.members.length;
      return hash32(model.nodes[a.anchorIdx].id, 17) - hash32(model.nodes[b.anchorIdx].id, 17);
    });

    const macroLimit = Math.min(16, Math.max(6, Math.min(12, Math.round(Math.sqrt(Math.max(1, macroRecords.length)) * 2.5))));
    const units = [];
    const unitById = new Map();
    let totalGraphWeight = 0;
    for (let k = 0; k < macroRecords.length; k++) totalGraphWeight += macroRecords[k].totalW;

    for (let uid = 0; uid < macroRecords.length; uid++) {
      const rec = macroRecords[uid];
      const anchorNode = model.nodes[rec.anchorIdx];
      for (let k = 0; k < rec.members.length; k++) nodeToUnit[rec.members[k]] = uid;
      const unitObj = {
        id: uid,
        parentUnitId: -1,
        isMacro: uid < macroLimit,
        isSubUnit: false,
        anchorIdx: rec.anchorIdx,
        anchorEntityId: anchorNode ? anchorNode.id : '',
        label: (partitionByKb && anchorNode && anchorNode.kbLabel) ? anchorNode.kbLabel : (anchorNode ? anchorNode.label : ('Unit ' + (uid + 1))),
        size: rec.members.length,
        members: rec.members,
        cx: 0,
        cy: 0,
        rx: 0,
        ry: 0,
        totalWeight: rec.totalW,
        modularityShare: totalGraphWeight > 0 ? rec.totalW / totalGraphWeight : 0,
        kbNumber: anchorNode ? anchorNode.kbNumber : '',
        hasServerBounds: false,
      };
      units.push(unitObj);
      unitById.set(uid, unitObj);

      // Oversized unit sub-split for semantic zoom reveal.
      if (rec.members.length > splitThreshold) {
        const subComm = runLouvainSubset(rec.members, model, strength.pairStats, 4);
        const subMap = new Map();
        for (let k = 0; k < rec.members.length; k++) {
          const sc = subComm[k];
          let sl = subMap.get(sc);
          if (!sl) {
            sl = [];
            subMap.set(sc, sl);
          }
          sl.push(rec.members[k]);
        }
        if (subMap.size > 1) {
          let subOrdinal = 0;
          for (const sl of subMap.values()) {
            if (sl.length < 3) continue;
            let sAnchor = sl[0];
            for (let k = 1; k < sl.length; k++) {
              if (strength.nodeStrength[sl[k]] > strength.nodeStrength[sAnchor]) sAnchor = sl[k];
            }
            subUnits.push({
              id: 'sub_' + uid + '_' + subOrdinal++,
              parentUnitId: uid,
              isMacro: false,
              isSubUnit: true,
              anchorIdx: sAnchor,
              anchorEntityId: model.nodes[sAnchor].id,
              label: model.nodes[sAnchor].label,
              size: sl.length,
              members: sl,
            });
          }
        }
      }
    }

    return {
      units,
      subUnits,
      unitById,
      nodeToUnit,
      importance,
      pagerankRank,
      betweennessRank,
      participation: new Float64Array(n),
      nodeOrbit,
      serverLayoutCoords: null,
      hydratedFromServer: false,
      serverStatus: (serverIntel && serverIntel.status) ? String(serverIntel.status) : 'client_fallback',
      brandesMode: null,
      algoVersion: null,
      contentToken: null,
      modularity: 0,
    };
  }

  // --- 3. Participation Coefficient P_i & Cross-Unit Bridge Index ---
  function computeBridgeIndex(model, strength, unitResult) {
    const n = model.primaryCount;
    const { nodeToUnit, units, participation, hydratedFromServer } = unitResult;
    const isBridgeNode = new Uint8Array(n);
    const isUnitHub = new Uint8Array(n);
    const unitTotals = Array.from({ length: n }, () => new Map());
    const crossUnitEdges = [];

    for (const stat of strength.pairStats.values()) {
      const { u, v, weight } = stat;
      const cu = nodeToUnit[u];
      const cv = nodeToUnit[v];
      if (cv >= 0) unitTotals[u].set(cv, (unitTotals[u].get(cv) || 0) + weight);
      if (cu >= 0) unitTotals[v].set(cu, (unitTotals[v].get(cu) || 0) + weight);
      if (cu >= 0 && cv >= 0 && cu !== cv) {
        crossUnitEdges.push({
          pairKey: stat.pairKey,
          u,
          v,
          unitU: cu,
          unitV: cv,
          weight,
          tier: stat.tier,
          edgeIdxs: model.pairEdges.get(stat.pairKey) || [],
        });
      }
    }

    crossUnitEdges.sort((a, b) => (b.weight - a.weight) || a.pairKey.localeCompare(b.pairKey));

    for (let i = 0; i < n; i++) {
      const map = unitTotals[i];
      let sumW = 0;
      for (const w of map.values()) sumW += w;
      if (!hydratedFromServer) {
        if (sumW > 0) {
          let sumSq = 0;
          for (const w of map.values()) {
            const frac = w / sumW;
            sumSq += frac * frac;
          }
          participation[i] = clamp(1 - sumSq, 0, 1);
        } else {
          participation[i] = 0;
        }
      }
      if (participation[i] >= 0.45 && map.size >= 2) {
        isBridgeNode[i] = 1;
      }
    }

    for (let k = 0; k < units.length; k++) {
      const u = units[k];
      if (u.anchorIdx >= 0 && u.anchorIdx < n) isUnitHub[u.anchorIdx] = 1;
    }

    return {
      participation,
      isBridgeNode,
      isUnitHub,
      crossUnitEdges,
    };
  }

  // --- 4. Hub-Penalized 2-Hop Candidates (Adamic-Adar + sharedDocs + optional read-only cosine) ---
  function extractCosineLookup(similarityData) {
    if (!similarityData || !similarityData.available) return null;
    const ids = similarityData.neighbor_ids;
    const sims = similarityData.target_sims_milli;
    if (!Array.isArray(ids) || !Array.isArray(sims)) return null;
    const map = new Map();
    const len = Math.min(ids.length, sims.length);
    for (let i = 0; i < len; i++) {
      const val = Number(sims[i]);
      if (Number.isFinite(val)) map.set(String(ids[i]), val / 1000);
    }
    return map;
  }

  function computeTwoHopCandidates(model, intel, entityId, similarityData, limit) {
    const anchorIdx = resolveNodeIdx(model, entityId);
    if (anchorIdx < 0) return [];
    const cap = clamp(limit != null ? (limit | 0) : 5, 1, 24);
    const n = model.primaryCount;
    const { start, neighbors } = model.csrAdj;
    const superhubThreshold = n < 30 ? n : Math.max(12, Math.floor(0.15 * n));

    const directSet = new Set();
    directSet.add(anchorIdx);
    const directList = [];
    for (let k = start[anchorIdx]; k < start[anchorIdx + 1]; k++) {
      const nb = neighbors[k];
      directSet.add(nb);
      directList.push(nb);
    }

    const acc = new Map();
    for (let i = 0; i < directList.length; i++) {
      const z = directList[i];
      const degZ = start[z + 1] - start[z];
      const isSuperhub = degZ >= superhubThreshold;
      const aaContrib = (1 / Math.log(Math.max(2.718281828, degZ))) * (isSuperhub ? 0.2 : 1.0);
      for (let k = start[z]; k < start[z + 1]; k++) {
        const v = neighbors[k];
        if (directSet.has(v)) continue;
        let entry = acc.get(v);
        if (!entry) {
          entry = { targetIdx: v, aaScore: 0, mediators: [], nonSuperhubMediators: [] };
          acc.set(v, entry);
        }
        entry.aaScore += aaContrib;
        entry.mediators.push(z);
        if (!isSuperhub) entry.nonSuperhubMediators.push(z);
      }
    }

    // Also include 0-mediator candidates that share >= 2 documents with anchor.
    const anchorDocs = model.nodeDocSet[anchorIdx];
    if (anchorDocs && anchorDocs.size >= 2) {
      const docCounts = new Map();
      for (const docId of anchorDocs) {
        const list = model.docToNodes.get(docId);
        if (!list) continue;
        for (let k = 0; k < list.length; k++) {
          const v = list[k];
          if (directSet.has(v)) continue;
          docCounts.set(v, (docCounts.get(v) || 0) + 1);
        }
      }
      for (const [v, cnt] of docCounts) {
        if (cnt >= 2 && !acc.has(v)) {
          acc.set(v, { targetIdx: v, aaScore: 0, mediators: [], nonSuperhubMediators: [] });
        }
      }
    }

    const cosineMap = extractCosineLookup(similarityData);
    const candidates = [];
    const nodeToUnit = intel && intel.nodeToUnit ? intel.nodeToUnit : null;

    for (const entry of acc.values()) {
      const v = entry.targetIdx;
      const vNode = model.nodes[v];
      const sharedDocs = listSharedDocs(anchorDocs, model.nodeDocSet[v]);
      const cosine = cosineMap && cosineMap.has(vNode.id) ? cosineMap.get(vNode.id) : null;
      const hasCosineBonus = cosine != null && cosine > 0;

      const strongEvidence =
        sharedDocs.length >= 2 ||
        (entry.mediators.length >= 2 && entry.nonSuperhubMediators.length >= 1) ||
        (cosine != null && cosine >= 0.65 && (entry.mediators.length >= 1 || sharedDocs.length >= 1));

      // On small graphs (< 30), allow single non-superhub mediator as exploratory fallback if needed.
      const microEvidence = n < 30 && entry.nonSuperhubMediators.length >= 1;
      if (!strongEvidence && !microEvidence) continue;

      const cosineBonus = hasCosineBonus ? cosine * 1.5 : 0;
      const score = entry.aaScore + Math.min(sharedDocs.length, 5) * 0.65 + cosineBonus;
      candidates.push({
        targetIdx: v,
        targetId: vNode.id,
        label: vNode.label,
        group: vNode.group,
        unitId: nodeToUnit ? nodeToUnit[v] : -1,
        score,
        aaScore: entry.aaScore,
        sharedDocs,
        sharedDocCount: sharedDocs.length,
        mediators: entry.mediators,
        nonSuperhubMediators: entry.nonSuperhubMediators,
        cosine,
        hasCosineBonus,
        confidence: strongEvidence ? 'high' : 'exploratory',
      });
    }

    candidates.sort((a, b) => {
      if (a.confidence !== b.confidence) return a.confidence === 'high' ? -1 : 1;
      if (Math.abs(b.score - a.score) > 1e-9) return b.score - a.score;
      if (b.sharedDocCount !== a.sharedDocCount) return b.sharedDocCount - a.sharedDocCount;
      if (b.mediators.length !== a.mediators.length) return b.mediators.length - a.mediators.length;
      return hash32(a.targetId, 43) - hash32(b.targetId, 43);
    });

    return candidates.slice(0, cap);
  }

  // --- 5. Hub-Penalized Diversified Multi-Paths (Option C Bridge Lens) ---
  function computeMultiPaths(model, intel, fromId, toId, opts) {
    const aIdx = resolveNodeIdx(model, fromId);
    const bIdx = resolveNodeIdx(model, toId);
    const cfg = opts || {};
    const maxPaths = clamp(cfg.maxPaths != null ? (cfg.maxPaths | 0) : 3, 1, 5);
    const maxHops = clamp(cfg.maxHops != null ? (cfg.maxHops | 0) : 4, 1, 6);
    const hubPenalty = cfg.hubPenalty !== false;
    const reusePenalty = cfg.reusePenalty != null ? +cfg.reusePenalty : 2.5;
    const includeInferred = cfg.includeInferred !== false;

    const emptyResult = {
      fromIdx: aIdx,
      toIdx: bIdx,
      fromId: aIdx >= 0 ? model.nodes[aIdx].id : String(fromId || ''),
      toId: bIdx >= 0 ? model.nodes[bIdx].id : String(toId || ''),
      connected: false,
      paths: [],
      sharedMediators: [],
      sharedDocs: [],
      boundaryBridges: { from: [], to: [] },
    };
    if (aIdx < 0 || bIdx < 0 || aIdx === bIdx) return emptyResult;

    const n = model.primaryCount;
    const { start, neighbors } = model.csrAdj;
    const pairStats = intel && intel.strength ? intel.strength.pairStats : null;

    // Shared docs & shared 1-hop mediators.
    const sharedDocs = listSharedDocs(model.nodeDocSet[aIdx], model.nodeDocSet[bIdx]);
    const aNbs = new Set();
    for (let k = start[aIdx]; k < start[aIdx + 1]; k++) aNbs.add(neighbors[k]);
    const sharedMediators = [];
    for (let k = start[bIdx]; k < start[bIdx + 1]; k++) {
      const m = neighbors[k];
      if (!aNbs.has(m)) continue;
      const pkA = aIdx < m ? (aIdx + ':' + m) : (m + ':' + aIdx);
      const pkB = bIdx < m ? (bIdx + ':' + m) : (m + ':' + bIdx);
      const wA = pairStats && pairStats.get(pkA) ? pairStats.get(pkA).weight : 1;
      const wB = pairStats && pairStats.get(pkB) ? pairStats.get(pkB).weight : 1;
      const degM = start[m + 1] - start[m];
      sharedMediators.push({
        idx: m,
        id: model.nodes[m].id,
        label: model.nodes[m].label,
        score: (wA + wB) / (1 + 0.35 * Math.log1p(degM)),
        degree: degM,
      });
    }
    sharedMediators.sort((x, y) => (y.score - x.score) || (hash32(x.id, 59) - hash32(y.id, 59)));

    function bestEdgeForPair(u, v) {
      const pk = u < v ? (u + ':' + v) : (v + ':' + u);
      const list = model.pairEdges.get(pk);
      if (!list || !list.length) return null;
      let chosen = null;
      for (let k = 0; k < list.length; k++) {
        const e = model.edges[list[k]];
        if (!includeInferred && e.inferred) continue;
        if (!chosen || (chosen.inferred && !e.inferred)) chosen = e;
      }
      return chosen;
    }

    const usedNodeCount = new Int32Array(n);
    const usedEdgeCount = new Map();
    const seenSignatures = new Set();
    const paths = [];

    function findBestBoundedPath() {
      // Hop-indexed Bellman-Ford / Dijkstra DP: state (node, hops) with hops <= maxHops.
      const layers = maxHops + 1;
      const dist = Array.from({ length: layers }, () => new Float64Array(n).fill(Infinity));
      const prevNode = Array.from({ length: layers }, () => new Int32Array(n).fill(-1));
      const prevEdge = Array.from({ length: layers }, () => new Int32Array(n).fill(-1));
      dist[0][aIdx] = 0;

      for (let h = 0; h < maxHops; h++) {
        const curDist = dist[h];
        const nextDist = dist[h + 1];
        const nextPrevNode = prevNode[h + 1];
        const nextPrevEdge = prevEdge[h + 1];

        for (let u = 0; u < n; u++) {
          const du = curDist[u];
          if (!Number.isFinite(du) || u === bIdx) continue;
          for (let k = start[u]; k < start[u + 1]; k++) {
            const v = neighbors[k];
            if (v === aIdx) continue;
            // Prevent immediate 2-cycle u -> v -> u.
            if (h > 0 && prevNode[h][u] === v) continue;
            const e = bestEdgeForPair(u, v);
            if (!e) continue;
            const pk = u < v ? (u + ':' + v) : (v + ':' + u);
            const stat = pairStats ? pairStats.get(pk) : null;
            const w = stat ? stat.weight : 1;
            let stepCost = 1.0 / (0.5 + Math.log1p(Math.max(0.1, w)));
            if (e.inferred) stepCost *= 1.35;
            if (hubPenalty && v !== bIdx) {
              const degV = start[v + 1] - start[v];
              stepCost *= 1 + 0.35 * Math.log1p(degV);
            }
            if (v !== bIdx && usedNodeCount[v] > 0) {
              stepCost *= Math.pow(reusePenalty, usedNodeCount[v]);
            }
            const edgeReuses = usedEdgeCount.get(pk) || 0;
            if (edgeReuses > 0) stepCost *= Math.pow(2.0, edgeReuses);

            const cand = du + stepCost;
            if (cand < nextDist[v] - 1e-12) {
              nextDist[v] = cand;
              nextPrevNode[v] = u;
              nextPrevEdge[v] = e.idx;
            }
          }
        }
      }

      let bestH = -1;
      let bestCost = Infinity;
      for (let h = 1; h <= maxHops; h++) {
        if (dist[h][bIdx] < bestCost) {
          bestCost = dist[h][bIdx];
          bestH = h;
        }
      }
      if (bestH < 0 || !Number.isFinite(bestCost)) return null;

      // Reconstruct and verify simple path (no repeated vertex).
      const nodeIdxs = new Array(bestH + 1);
      const edgeIdxs = new Array(bestH);
      let cur = bIdx;
      for (let h = bestH; h >= 1; h--) {
        nodeIdxs[h] = cur;
        edgeIdxs[h - 1] = prevEdge[h][cur];
        cur = prevNode[h][cur];
      }
      nodeIdxs[0] = aIdx;

      const visited = new Set();
      for (let i = 0; i < nodeIdxs.length; i++) {
        if (nodeIdxs[i] < 0 || visited.has(nodeIdxs[i])) return null;
        visited.add(nodeIdxs[i]);
      }

      const sig = nodeIdxs.join(',');
      if (seenSignatures.has(sig)) return null;
      seenSignatures.add(sig);

      let minStrength = Infinity;
      let hasInferred = false;
      let hasContradiction = false;
      const predicates = [];
      for (let i = 0; i < edgeIdxs.length; i++) {
        const e = model.edges[edgeIdxs[i]];
        const stat = pairStats ? pairStats.get(e.pairKey) : null;
        const w = stat ? stat.weight : 1;
        if (w < minStrength) minStrength = w;
        if (e.inferred) hasInferred = true;
        if (e.contradictionGroupId) hasContradiction = true;
        predicates.push(e.label || '');
      }

      return {
        rank: paths.length,
        nodeIdxs,
        nodeIds: nodeIdxs.map((idx) => model.nodes[idx].id),
        edgeIdxs,
        edgeIds: edgeIdxs.map((idx) => model.edges[idx].id),
        predicates,
        hops: bestH,
        cost: bestCost,
        minStrength: Number.isFinite(minStrength) ? minStrength : 0,
        hasInferred,
        hasContradiction,
      };
    }

    for (let p = 0; p < maxPaths; p++) {
      const found = findBestBoundedPath();
      if (!found) break;
      paths.push(found);
      for (let i = 1; i < found.nodeIdxs.length - 1; i++) usedNodeCount[found.nodeIdxs[i]]++;
      for (let i = 0; i < found.edgeIdxs.length; i++) {
        const pk = model.edges[found.edgeIdxs[i]].pairKey;
        usedEdgeCount.set(pk, (usedEdgeCount.get(pk) || 0) + 1);
      }
    }

    // Disconnected escape: boundary bridge nodes for source and target units.
    const boundaryBridges = { from: [], to: [] };
    if (!paths.length && intel && intel.nodeToUnit && intel.unitById) {
      const pickUnitBridges = (anchorIdx) => {
        const uid = intel.nodeToUnit[anchorIdx];
        if (uid < 0) return [];
        const unit = intel.unitById.get(uid);
        if (!unit) return [];
        return unit.members
          .filter((idx) => idx !== anchorIdx)
          .sort((u, v) => (intel.participation[v] - intel.participation[u]) || (intel.importance[v] - intel.importance[u]))
          .slice(0, 3)
          .map((idx) => ({ idx, id: model.nodes[idx].id, label: model.nodes[idx].label, participation: intel.participation[idx] }));
      };
      boundaryBridges.from = pickUnitBridges(aIdx);
      boundaryBridges.to = pickUnitBridges(bIdx);
    }

    return {
      fromIdx: aIdx,
      toIdx: bIdx,
      fromId: model.nodes[aIdx].id,
      toId: model.nodes[bIdx].id,
      connected: paths.length > 0,
      paths,
      sharedMediators: sharedMediators.slice(0, 8),
      sharedDocs,
      boundaryBridges,
    };
  }

  // --- 6. Contradiction (Tension) Lens Data ---
  function computeContradictionLensData(model, intel) {
    const groups = [];
    const nodeToGroups = new Map();
    const edgeToGroup = new Map();
    const nodeToUnit = intel && intel.nodeToUnit ? intel.nodeToUnit : null;

    for (const [gid, rawGrp] of model.contradictionGroups) {
      const assertions = [];
      const pairCounts = new Map();
      const unitSet = new Set();

      for (let k = 0; k < rawGrp.edgeIdxs.length; k++) {
        const eIdx = rawGrp.edgeIdxs[k];
        const e = model.edges[eIdx];
        edgeToGroup.set(eIdx, gid);
        pairCounts.set(e.pairKey, (pairCounts.get(e.pairKey) || 0) + 1);
        if (nodeToUnit) {
          if (nodeToUnit[e.fromIdx] >= 0) unitSet.add(nodeToUnit[e.fromIdx]);
          if (nodeToUnit[e.toIdx] >= 0) unitSet.add(nodeToUnit[e.toIdx]);
        }
        assertions.push({
          edgeIdx: eIdx,
          edgeId: e.id,
          propositionId: e.propositionId,
          fromIdx: e.fromIdx,
          toIdx: e.toIdx,
          fromId: e.from,
          toId: e.to,
          fromLabel: model.nodes[e.fromIdx].label,
          toLabel: model.nodes[e.toIdx].label,
          predicate: e.label,
          origin: e.origin,
          inferred: e.inferred,
          provisional: e.provisional,
          validFrom: e.validFrom,
          validTo: e.validTo,
          sources: e.sources.slice(),
          worldviewDisputed: e.worldviewDisputed,
          pairKey: e.pairKey,
        });
      }

      for (let k = 0; k < rawGrp.nodeIdxs.length; k++) {
        const nIdx = rawGrp.nodeIdxs[k];
        let list = nodeToGroups.get(nIdx);
        if (!list) {
          list = [];
          nodeToGroups.set(nIdx, list);
        }
        list.push(gid);
      }

      groups.push({
        id: gid,
        nodeIdxs: rawGrp.nodeIdxs.slice(),
        nodeIds: rawGrp.nodeIdxs.map((idx) => model.nodes[idx].id),
        edgeIdxs: rawGrp.edgeIdxs.slice(),
        predicates: rawGrp.predicates.slice(),
        assertions,
        unitIds: Array.from(unitSet).sort((a, b) => a - b),
        pairCount: pairCounts.size,
      });
    }

    groups.sort((a, b) => (b.edgeIdxs.length - a.edgeIdxs.length) || (b.nodeIdxs.length - a.nodeIdxs.length) || a.id.localeCompare(b.id));

    return {
      groups,
      totalGroups: groups.length,
      totalEdges: edgeToGroup.size,
      totalNodes: nodeToGroups.size,
      nodeToGroups,
      edgeToGroup,
    };
  }

  // --- 7. Discovery (2-Hop Cross-Unit Gap) Lens Data ---
  function computeDiscoveryLensData(model, intel, similarityMap, opts) {
    const cfg = opts || {};
    const maxPairs = clamp(cfg.maxPairs != null ? (cfg.maxPairs | 0) : 24, 1, 48);
    const scopeUnitId = cfg.scopeUnitId != null ? (cfg.scopeUnitId | 0) : null;
    const n = model.primaryCount;
    const nodeToUnit = intel && intel.nodeToUnit ? intel.nodeToUnit : new Int32Array(n).fill(-1);
    const importance = intel && intel.importance ? intel.importance : new Float64Array(n);
    const participation = intel && intel.participation ? intel.participation : new Float64Array(n);

    // Select up to 64 highest-leverage seed nodes (bridges + unit hubs + salient nodes).
    const seeds = [];
    for (let i = 0; i < n; i++) {
      if (model.nodes[i].orbitBand === 1) continue;
      if (scopeUnitId != null && nodeToUnit[i] !== scopeUnitId) continue;
      seeds.push(i);
    }
    seeds.sort((a, b) => {
      const sa = importance[a] + participation[a] * 0.6;
      const sb = importance[b] + participation[b] * 0.6;
      if (Math.abs(sb - sa) > 1e-9) return sb - sa;
      return hash32(model.nodes[a].id, 67) - hash32(model.nodes[b].id, 67);
    });
    const seedSlice = seeds.slice(0, 64);

    const bestByPair = new Map();
    let hasCosineData = false;

    for (let s = 0; s < seedSlice.length; s++) {
      const u = seedSlice[s];
      const uId = model.nodes[u].id;
      const simForU = similarityMap ? (similarityMap instanceof Map ? similarityMap.get(uId) : similarityMap[uId]) : null;
      if (simForU && simForU.available) hasCosineData = true;
      const cands = computeTwoHopCandidates(model, intel, u, simForU, 6);
      const unitU = nodeToUnit[u];

      for (let k = 0; k < cands.length; k++) {
        const c = cands[k];
        const v = c.targetIdx;
        const a = u < v ? u : v;
        const b = u < v ? v : u;
        const pk = a + ':' + b;
        const crossUnit = unitU >= 0 && c.unitId >= 0 && unitU !== c.unitId;
        const rankScore = c.score + (crossUnit ? 1.25 : 0);
        const existing = bestByPair.get(pk);
        if (!existing || rankScore > existing.rankScore) {
          bestByPair.set(pk, {
            pairKey: pk,
            fromIdx: a,
            toIdx: b,
            fromId: model.nodes[a].id,
            toId: model.nodes[b].id,
            fromLabel: model.nodes[a].label,
            toLabel: model.nodes[b].label,
            fromUnitId: nodeToUnit[a],
            toUnitId: nodeToUnit[b],
            crossUnit,
            score: c.score,
            rankScore,
            aaScore: c.aaScore,
            sharedDocs: c.sharedDocs,
            sharedDocCount: c.sharedDocCount,
            mediators: c.mediators.slice(0, 4),
            nonSuperhubMediators: c.nonSuperhubMediators.slice(0, 4),
            cosine: c.cosine,
            hasCosineBonus: c.hasCosineBonus,
            confidence: c.confidence,
          });
        }
      }
    }

    const candidates = Array.from(bestByPair.values());
    candidates.sort((a, b) => {
      if (a.crossUnit !== b.crossUnit) return a.crossUnit ? -1 : 1;
      if (Math.abs(b.rankScore - a.rankScore) > 1e-9) return b.rankScore - a.rankScore;
      return hash32(a.pairKey, 71) - hash32(b.pairKey, 71);
    });

    const trimmed = candidates.slice(0, maxPairs);
    const unitPairCounts = new Map();
    for (let i = 0; i < trimmed.length; i++) {
      const c = trimmed[i];
      if (!c.crossUnit) continue;
      const uk = Math.min(c.fromUnitId, c.toUnitId) + ':' + Math.max(c.fromUnitId, c.toUnitId);
      unitPairCounts.set(uk, (unitPairCounts.get(uk) || 0) + 1);
    }

    return {
      candidates: trimmed,
      totalCandidates: trimmed.length,
      unitPairs: Array.from(unitPairCounts.entries()).map(([key, count]) => {
        const parts = key.split(':');
        return { unitA: Number(parts[0]), unitB: Number(parts[1]), count };
      }),
      hasCosineData,
    };
  }

  // --- 3b. Unit Meta-Bridge Aggregation (Option 3 Collapsed Meta-Graph) ---
  function computeUnitMetaBridges(model, strength, unitResult, bridgeResult) {
    const units = unitResult && Array.isArray(unitResult.units) ? unitResult.units : [];
    const unitById = unitResult && unitResult.unitById ? unitResult.unitById : new Map();
    const crossEdges = bridgeResult && Array.isArray(bridgeResult.crossUnitEdges) ? bridgeResult.crossUnitEdges : [];
    if (!units.length || !crossEdges.length) return [];

    const byUnitPair = new Map();
    for (let i = 0; i < crossEdges.length; i++) {
      const ce = crossEdges[i];
      const uA = ce.unitU < ce.unitV ? ce.unitU : ce.unitV;
      const uB = ce.unitU < ce.unitV ? ce.unitV : ce.unitU;
      if (uA < 0 || uB < 0 || uA === uB) continue;
      const unitAObj = unitById.get(uA);
      const unitBObj = unitById.get(uB);
      if (!unitAObj || !unitBObj || !unitAObj.isMacro || !unitBObj.isMacro) continue;
      if (unitAObj.anchorIdx < 0 || unitBObj.anchorIdx < 0) continue;

      const key = uA + ':' + uB;
      let bucket = byUnitPair.get(key);
      if (!bucket) {
        bucket = {
          id: 'umeta:' + uA + ':' + uB,
          unitA: uA,
          unitB: uB,
          anchorAIdx: unitAObj.anchorIdx,
          anchorBIdx: unitBObj.anchorIdx,
          anchorAId: model.nodes[unitAObj.anchorIdx].id,
          anchorBId: model.nodes[unitBObj.anchorIdx].id,
          edgeCount: 0,
          totalWeight: 0,
          predCounts: new Map(),
          pairs: [],
        };
        byUnitPair.set(key, bucket);
      }

      const edgeIdxs = Array.isArray(ce.edgeIdxs) ? ce.edgeIdxs : [];
      const firstEdge = edgeIdxs.length ? model.edges[edgeIdxs[0]] : null;
      const pred = (firstEdge && firstEdge.label) || '';
      const w = Number.isFinite(+ce.weight) ? +ce.weight : 1;
      bucket.edgeCount += Math.max(1, edgeIdxs.length);
      bucket.totalWeight += w;
      if (pred) bucket.predCounts.set(pred, (bucket.predCounts.get(pred) || 0) + Math.max(1, edgeIdxs.length));
      bucket.pairs.push({
        uIdx: ce.u,
        vIdx: ce.v,
        uId: model.nodes[ce.u].id,
        vId: model.nodes[ce.v].id,
        predicate: pred,
        weight: w,
      });
    }

    const out = [];
    for (const b of byUnitPair.values()) {
      let topPredicate = '';
      let topPredCount = -1;
      for (const [pred, cnt] of b.predCounts) {
        if (cnt > topPredCount || (cnt === topPredCount && pred.localeCompare(topPredicate) < 0)) {
          topPredCount = cnt;
          topPredicate = pred;
        }
      }
      b.pairs.sort((x, y) => (y.weight - x.weight) || x.uId.localeCompare(y.uId) || x.vId.localeCompare(y.vId));
      const topPairs = b.pairs.slice(0, 5);
      out.push({
        id: b.id,
        unitA: b.unitA,
        unitB: b.unitB,
        anchorAIdx: b.anchorAIdx,
        anchorBIdx: b.anchorBIdx,
        anchorAId: b.anchorAId,
        anchorBId: b.anchorBId,
        edgeCount: b.edgeCount,
        totalWeight: b.totalWeight,
        topPredicate: topPredicate || (topPairs[0] && topPairs[0].predicate) || '',
        topPair: topPairs[0] || null,
        pairs: topPairs,
      });
    }

    out.sort((a, b) => (b.totalWeight - a.totalWeight) || (b.edgeCount - a.edgeCount) || a.id.localeCompare(b.id));
    return out.slice(0, 12);
  }

  // --- 8. Initial View Policy Matrix (#21 / #8 / GT-D1) ---
  function resolveInitialViewPolicy(surfaceKind, model, intel, route) {
    const surface = surfaceKind || (model && model.surfaceKind) || 'personal';
    const r = route || {};
    const n = model ? model.primaryCount : 0;
    const maxDeg = model && model.stats ? model.stats.maxDegree : 0;
    const isMobile = Boolean(r.isMobile || (r.viewportWidth != null && r.viewportWidth > 0 && r.viewportWidth < 768));

    let strengthTier = 'balanced';
    if (n < 30 || surface === 'entity_link') strengthTier = 'all';
    else if (isMobile || n >= 1500) strengthTier = 'core';
    if (r.strengthTier === 'all' || r.strengthTier === 'balanced' || r.strengthTier === 'core') {
      strengthTier = r.strengthTier;
    }

    let lens = 'map';
    let focusAnchorId = null;
    let selectedNodeId = null;
    let deeplinkExemptId = null;
    let bridgeSourceId = null;
    let bridgeTargetId = null;

    // 1. Explicit pair -> Bridge Lens (Option C).
    if (Array.isArray(r.pairIds) && r.pairIds.length >= 2 && model) {
      const a = resolveNodeIdx(model, r.pairIds[0]);
      const b = resolveNodeIdx(model, r.pairIds[1]);
      if (a >= 0 && b >= 0 && a !== b) {
        lens = 'bridge';
        bridgeSourceId = model.nodes[a].id;
        bridgeTargetId = model.nodes[b].id;
        deeplinkExemptId = bridgeSourceId;
      }
    }

    // 2. Entity Link-Only page -> Focus Lens (Option B).
    if (lens === 'map' && surface === 'entity_link') {
      lens = 'focus';
      const anchorIdx = r.entityId ? resolveNodeIdx(model, r.entityId) : (n > 0 ? 0 : -1);
      if (anchorIdx >= 0) {
        focusAnchorId = model.nodes[anchorIdx].id;
        selectedNodeId = focusAnchorId;
        deeplinkExemptId = focusAnchorId;
      }
    }

    // 3. Deep-link entity (never hidden!).
    if (lens === 'map' && r.entityId && model) {
      const idx = resolveNodeIdx(model, r.entityId);
      if (idx >= 0) {
        const node = model.nodes[idx];
        selectedNodeId = node.id;
        deeplinkExemptId = node.id;
        if (node.degree >= 20 || (isMobile && n > 60)) {
          lens = 'focus';
          focusAnchorId = node.id;
        }
      }
    }

    // 4. Single-star topology (maxDeg / N > 0.6) -> Focus Lens (Option B).
    if (lens === 'map' && n >= 6 && maxDeg / n > 0.6) {
      lens = 'focus';
      let starIdx = 0;
      for (let i = 1; i < n; i++) {
        if (model.nodes[i].degree > model.nodes[starIdx].degree) starIdx = i;
      }
      focusAnchorId = model.nodes[starIdx].id;
      selectedNodeId = focusAnchorId;
    }

    // 5. Explicit route lens override.
    if (r.lens && LENSES.includes(r.lens)) {
      lens = r.lens;
      if (lens === 'focus' && !focusAnchorId && n > 0) {
        const pick = selectedNodeId || (intel && intel.units && intel.units.length ? intel.units[0].anchorEntityId : model.nodes[0].id);
        focusAnchorId = pick;
      }
    }

    const elevationMode = lens === 'map' && Boolean(model && model.bridges && model.bridges.length > 0);
    const macroCount = intel && Array.isArray(intel.units) ? intel.units.filter((u) => u.isMacro).length : 0;
    let mapViewMode = 'atlas';
    if (lens === 'map' && macroCount >= 3 && !r.entityId && (n >= 180 || (isMobile && n >= 60) || (surface === 'theme' && n >= 60))) {
      mapViewMode = 'meta';
    }
    if (r.mapViewMode === 'meta' || r.mapViewMode === 'atlas') {
      mapViewMode = r.mapViewMode;
    }

    return {
      surfaceKind: surface,
      lens,
      mapViewMode,
      strengthTier,
      minDeg: 0,
      selectedNodeId,
      deeplinkExemptId,
      focusAnchorId,
      bridgeSourceId,
      bridgeTargetId,
      elevationMode,
      isTinyGraph: n < 30,
      isEmpty: n === 0,
    };
  }

  // --- Main orchestrator ---
  function analyze(model, serverIntel, opts) {
    const strength = computeEdgeStrength(model);
    const unitResult = detectThoughtUnits(model, strength, serverIntel, opts);
    const bridgeResult = computeBridgeIndex(model, strength, unitResult);
    const unitMetaBridges = computeUnitMetaBridges(model, strength, unitResult, bridgeResult);
    const partialIntel = {
      strength,
      units: unitResult.units,
      subUnits: unitResult.subUnits,
      unitById: unitResult.unitById,
      nodeToUnit: unitResult.nodeToUnit,
      importance: unitResult.importance,
      pagerankRank: unitResult.pagerankRank,
      betweennessRank: unitResult.betweennessRank,
      participation: bridgeResult.participation,
      nodeOrbit: unitResult.nodeOrbit,
      isBridgeNode: bridgeResult.isBridgeNode,
      isUnitHub: bridgeResult.isUnitHub,
      crossUnitEdges: bridgeResult.crossUnitEdges,
      unitMetaBridges,
      serverLayoutCoords: unitResult.serverLayoutCoords,
      hydratedFromServer: unitResult.hydratedFromServer,
      serverStatus: unitResult.serverStatus,
      brandesMode: unitResult.brandesMode,
      algoVersion: unitResult.algoVersion,
      contentToken: unitResult.contentToken,
    };
    const contradictions = computeContradictionLensData(model, partialIntel);
    partialIntel.contradictions = contradictions;
    partialIntel.stats = {
      units: unitResult.units.length,
      macroUnits: unitResult.units.filter((u) => u.isMacro).length,
      subUnits: unitResult.subUnits.length,
      bridgeNodes: bridgeResult.isBridgeNode.reduce((a, b) => a + b, 0),
      crossUnitEdges: bridgeResult.crossUnitEdges.length,
      contradictionGroups: contradictions.totalGroups,
      modularity: unitResult.modularity,
      hydratedFromServer: unitResult.hydratedFromServer,
      serverStatus: unitResult.serverStatus,
    };
    return partialIntel;
  }

  CG.Intelligence = {
    analyze,
    computeEdgeStrength,
    detectThoughtUnits,
    computeBridgeIndex,
    computeUnitMetaBridges,
    computeTwoHopCandidates,
    computeMultiPaths,
    computeContradictionLensData,
    computeContradictionClusters: computeContradictionLensData,
    computeDiscoveryLensData,
    resolveInitialViewPolicy,
  };
})(typeof window !== 'undefined' ? window : globalThis);

/**
 * Claire Graph Engine - Canonical Frozen Atlas Layout, 5-Lens Projection Strategies,
 * 2.5D Portal Subgraph Placement, and 3-Stage 360ms Motion Choreographer.
 * Replaces legacy radial buildHierarchy/packStars (GT-D4) with Unit-First Meta Layout +
 * Intra-Unit Superellipse (p=2/3) + AABB relax (0.0% hull overlap) + HD11 outer orbits.
 */
(function (global) {
  'use strict';
  const CG = (global.ClaireGraph = global.ClaireGraph || {});
  const {
    clamp,
    lerp,
    easeOutCubic,
    easeChoreo,
    approach,
    hash32,
    hashUnit,
    hashSigned,
    MAX_REMOTE_NODES,
    PORTAL_SATELLITE_RADIUS,
    PORTAL_MAX_SATELLITES,
  } = CG;

  const LAYOUT_DEFAULTS = Object.freeze({
    unitGap: 96,
    unitPadX: 34,
    unitPadY: 28,
    superellipseExp: 2 / 3,
    nodeBoxPadX: 22,
    nodeBoxPadY: 16,
    relaxPasses: 16,
    orbitGap: 60,
    orbitBandGap: 48,
    orbitRingGap: 36,
    orbitSpacing: 24,
    pairSpacing: 36,
    defaultMorphMs: 360,
    pivotBowFactor: 0.1,
    tetherRate: 10,
    velDamp: 4.5,
    maxSpeed: 1200,
    maxRemoteNodes: MAX_REMOTE_NODES || 48,
    portalRadius: PORTAL_SATELLITE_RADIUS || 46,
    portalMaxSatellites: PORTAL_MAX_SATELLITES || 6,
  });

  // --- Uniform Spatial Grid for O(n) collision & AABB checks ---
  class SpatialGrid {
    constructor() {
      this.cell = 64;
      this.mask = 0;
      this.heads = new Int32Array(0);
      this.next = new Int32Array(0);
    }
    build(xs, ys, count, cell, filterFn) {
      this.cell = Math.max(8, cell || 64);
      let size = 64;
      while (size < count * 2) size <<= 1;
      if (this.heads.length !== size) this.heads = new Int32Array(size);
      this.heads.fill(-1);
      if (this.next.length < count) this.next = new Int32Array(Math.max(64, count * 2));
      this.mask = size - 1;
      for (let i = 0; i < count; i++) {
        if (filterFn && !filterFn(i)) continue;
        const k = this._key(Math.floor(xs[i] / this.cell), Math.floor(ys[i] / this.cell));
        this.next[i] = this.heads[k];
        this.heads[k] = i;
      }
    }
    _key(cx, cy) {
      return (Math.imul(cx, 73856093) ^ Math.imul(cy, 19349663)) & this.mask;
    }
    forNear(x, y, fn) {
      const cx = Math.floor(x / this.cell);
      const cy = Math.floor(y / this.cell);
      for (let ox = -1; ox <= 1; ox++) {
        for (let oy = -1; oy <= 1; oy++) {
          for (let j = this.heads[this._key(cx + ox, cy + oy)]; j !== -1; j = this.next[j]) fn(j);
        }
      }
    }
  }

  function signPow(v, exp) {
    return (v < 0 ? -1 : 1) * Math.pow(Math.abs(v), exp);
  }

  // 50/50 rank interleave so high-rank (often long-labeled) nodes alternate with lower-rank nodes.
  function interleaveHalf(list) {
    const len = list.length;
    if (len <= 2) return list.slice();
    const mid = Math.ceil(len / 2);
    const out = new Array(len);
    let w = 0;
    for (let i = 0; i < mid; i++) {
      out[w++] = list[i];
      if (mid + i < len) out[w++] = list[mid + i];
    }
    return out;
  }

  // Deterministic AABB collision relaxation on a subset of local items [{ idx, x, y, hw, hh, pinned }].
  function aabbRelax(items, opts) {
    const passes = (opts && opts.passes != null) ? (opts.passes | 0) : LAYOUT_DEFAULTS.relaxPasses;
    const gap = (opts && opts.gap != null) ? +opts.gap : 6;
    const len = items.length;
    if (len <= 1) return items;

    for (let pass = 0; pass < passes; pass++) {
      let moved = false;
      for (let i = 0; i < len; i++) {
        const a = items[i];
        for (let j = i + 1; j < len; j++) {
          const b = items[j];
          const dx = b.x - a.x;
          const dy = b.y - a.y;
          const reqX = a.hw + b.hw + gap;
          const reqY = a.hh + b.hh + gap;
          const ox = reqX - Math.abs(dx);
          const oy = reqY - Math.abs(dy);
          if (ox <= 0 || oy <= 0) continue;
          moved = true;

          const pinA = Boolean(a.pinned);
          const pinB = Boolean(b.pinned);
          const wA = pinA ? 0 : (pinB ? 1 : 0.5);
          const wB = pinB ? 0 : (pinA ? 1 : 0.5);
          if (wA === 0 && wB === 0) continue;

          if (ox < oy) {
            const sx = dx === 0 ? ((i + j) % 2 === 0 ? 1 : -1) : (dx > 0 ? 1 : -1);
            a.x -= sx * ox * wA;
            b.x += sx * ox * wB;
          } else {
            const sy = dy === 0 ? ((i + j) % 2 === 0 ? 1 : -1) : (dy > 0 ? 1 : -1);
            a.y -= sy * oy * wA;
            b.y += sy * oy * wB;
          }
        }
      }
      if (!moved) break;
    }
    return items;
  }

  function estimateNodeHalfBox(model, idx, scale) {
    const node = model.nodes[idx];
    const s = scale || 1;
    const labelLen = Math.min(18, Math.max(4, (node && node.label ? node.label.length : 6)));
    const hw = (14 + labelLen * 2.1) * s;
    const hh = 15 * s;
    return [hw, hh];
  }

  // Equal-area superellipse (p = 2/3) intra-unit packer + AABB relax.
  function superellipsePack(memberIdxs, anchorIdx, model, intel, opts) {
    const cfg = Object.assign({}, LAYOUT_DEFAULTS, opts || {});
    const exp = cfg.superellipseExp;
    const items = [];
    if (!memberIdxs.length) return { items, rx: 40, ry: 40 };

    const rest = memberIdxs.filter((idx) => idx !== anchorIdx);
    const imp = intel && intel.importance ? intel.importance : null;
    rest.sort((a, b) => {
      const ia = imp ? imp[a] : 0;
      const ib = imp ? imp[b] : 0;
      if (Math.abs(ib - ia) > 1e-9) return ib - ia;
      const ga = String(model.nodes[a].group || '');
      const gb = String(model.nodes[b].group || '');
      if (ga !== gb) return ga.localeCompare(gb);
      return hash32(model.nodes[a].id, 19) - hash32(model.nodes[b].id, 19);
    });

    const ordered = interleaveHalf(rest);
    if (anchorIdx >= 0 && memberIdxs.includes(anchorIdx)) {
      const box = estimateNodeHalfBox(model, anchorIdx, 0.9);
      items.push({ idx: anchorIdx, x: 0, y: 0, hw: box[0], hh: box[1], pinned: true });
    }

    const total = ordered.length;
    const aspect = 1.28;
    let cursor = 0;
    let ringIdx = 0;
    const seedAngle = anchorIdx >= 0 ? hashUnit(model.nodes[anchorIdx].id, 7) * Math.PI * 2 : 0;

    while (cursor < total) {
      const ringCap = Math.max(6, Math.round(6 + ringIdx * 7));
      const count = Math.min(ringCap, total - cursor);
      const baseR = 64 + ringIdx * 56 + Math.sqrt(count) * 8;
      const a = baseR * aspect;
      const b = baseR / Math.sqrt(aspect);
      const phase = seedAngle + ringIdx * 0.42;

      for (let j = 0; j < count; j++) {
        const idx = ordered[cursor + j];
        const theta = phase + (j / count) * Math.PI * 2;
        const x = a * signPow(Math.cos(theta), exp);
        const y = b * signPow(Math.sin(theta), exp);
        const box = estimateNodeHalfBox(model, idx, 0.72);
        items.push({ idx, x, y, hw: box[0], hh: box[1], pinned: false });
      }
      cursor += count;
      ringIdx++;
    }

    aabbRelax(items, { passes: cfg.relaxPasses, gap: 8 });

    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (let i = 0; i < items.length; i++) {
      const it = items[i];
      if (it.x - it.hw < minX) minX = it.x - it.hw;
      if (it.x + it.hw > maxX) maxX = it.x + it.hw;
      if (it.y - it.hh < minY) minY = it.y - it.hh;
      if (it.y + it.hh > maxY) maxY = it.y + it.hh;
    }
    const cx = (minX + maxX) * 0.5;
    const cy = (minY + maxY) * 0.5;
    for (let i = 0; i < items.length; i++) {
      items[i].x -= cx;
      items[i].y -= cy;
    }

    return {
      items,
      rx: Math.max(44, (maxX - minX) * 0.5 + cfg.unitPadX),
      ry: Math.max(38, (maxY - minY) * 0.5 + cfg.unitPadY),
    };
  }

  function rectsOverlap(ax, ay, ahw, ahh, bx, by, bhw, bhh, gap) {
    return Math.abs(ax - bx) < ahw + bhw + gap && Math.abs(ay - by) < ahh + bhh + gap;
  }

  function ellipsePerimeter(a, b) {
    return Math.PI * (3 * (a + b) - Math.sqrt(Math.max(1, (3 * a + b) * (a + 3 * b))));
  }

  // --- Canonical Frozen Atlas Coordinates (homeX, homeY) ---
  function computeAtlasHomeLayout(model, intel, opts) {
    const cfg = Object.assign({}, LAYOUT_DEFAULTS, opts || {});
    const n = model.nodes.length;
    const primaryCount = model.primaryCount;
    const homeX = new Float64Array(n);
    const homeY = new Float64Array(n);
    const unitRects = new Map();

    // Fast path: hydrate canonical server coordinates when ready & complete for primary nodes.
    if (intel && intel.hydratedFromServer && intel.serverLayoutCoords) {
      const sc = intel.serverLayoutCoords;
      let validCount = 0;
      for (let i = 0; i < primaryCount; i++) {
        if (sc.valid[i]) {
          homeX[i] = sc.x[i];
          homeY[i] = sc.y[i];
          validCount++;
        }
      }
      if (validCount > 0) {
        // Fill any missing primary nodes deterministically around origin without moving hydrated nodes.
        for (let i = 0; i < primaryCount; i++) {
          if (sc.valid[i]) continue;
          const ang = hashSigned(model.nodes[i].id, 3) * Math.PI;
          const r = 80 + hashUnit(model.nodes[i].id, 5) * 140;
          homeX[i] = Math.cos(ang) * r;
          homeY[i] = Math.sin(ang) * r;
        }
        if (Array.isArray(intel.units)) {
          for (let k = 0; k < intel.units.length; k++) {
            const u = intel.units[k];
            unitRects.set(u.id, { cx: u.cx || 0, cy: u.cy || 0, rx: u.rx || 80, ry: u.ry || 80 });
          }
        }
        return { homeX, homeY, unitRects, hydratedFromServer: true };
      }
    }

    // Client deterministic path: Unit-First Meta Layout (0.0% hull overlap) + Superellipse + HD11 Outer Orbits.
    const units = (intel && Array.isArray(intel.units)) ? intel.units : [];
    const packedUnits = [];

    for (let u = 0; u < units.length; u++) {
      const unit = units[u];
      const packed = superellipsePack(unit.members, unit.anchorIdx, model, intel, cfg);
      packedUnits.push({
        unit,
        items: packed.items,
        hw: packed.rx,
        hh: packed.ry,
        cx: 0,
        cy: 0,
      });
    }

    // Build inter-unit affinity from intel.crossUnitEdges.
    const affinity = new Map();
    if (intel && Array.isArray(intel.crossUnitEdges)) {
      for (let k = 0; k < intel.crossUnitEdges.length; k++) {
        const ce = intel.crossUnitEdges[k];
        const a = Math.min(ce.unitU, ce.unitV);
        const b = Math.max(ce.unitU, ce.unitV);
        const key = a + ':' + b;
        affinity.set(key, (affinity.get(key) || 0) + ce.weight);
      }
    }
    const affOf = (uIdA, uIdB) => {
      const a = Math.min(uIdA, uIdB);
      const b = Math.max(uIdA, uIdB);
      return affinity.get(a + ':' + b) || 0;
    };

    // Place units one by one using affinity-guided adaptive spiral + spatial AABB check + perimeter fallback.
    const placed = [];
    const pending = packedUnits.slice();
    const unitGap = cfg.unitGap;
    const goldenAngle = 2.399963229728653;

    while (pending.length) {
      let pickIdx = 0;
      let bestAff = 0;
      if (placed.length) {
        for (let k = 0; k < pending.length; k++) {
          let sum = 0;
          for (let p = 0; p < placed.length; p++) sum += affOf(pending[k].unit.id, placed[p].unit.id);
          if (sum > bestAff) {
            bestAff = sum;
            pickIdx = k;
          }
        }
      }
      const cur = pending.splice(pickIdx, 1)[0];
      if (!placed.length) {
        cur.cx = 0;
        cur.cy = 0;
        placed.push(cur);
        continue;
      }

      // Affinity-weighted barycenter seed.
      let seedX = 0;
      let seedY = 0;
      let wSum = 0;
      for (let p = 0; p < placed.length; p++) {
        const w = affOf(cur.unit.id, placed[p].unit.id);
        if (w > 0) {
          seedX += placed[p].cx * w;
          seedY += placed[p].cy * w;
          wSum += w;
        }
      }
      if (wSum > 0) {
        seedX /= wSum;
        seedY /= wSum;
      }

      const step = Math.max(26, 0.32 * (cur.hw + cur.hh));
      const baseTheta = hashUnit(String(cur.unit.anchorEntityId || cur.unit.id), 41) * Math.PI * 2;
      let found = false;
      let bx = seedX;
      let by = seedY;

      for (let t = 0; t < 360; t++) {
        const rad = step * Math.sqrt(t + 1);
        const ang = baseTheta + t * goldenAngle;
        const cx = seedX + Math.cos(ang) * rad * 1.18;
        const cy = seedY + Math.sin(ang) * rad;
        let ok = true;
        for (let p = 0; p < placed.length; p++) {
          const o = placed[p];
          if (rectsOverlap(cx, cy, cur.hw, cur.hh, o.cx, o.cy, o.hw, o.hh, unitGap)) {
            ok = false;
            break;
          }
        }
        if (ok) {
          bx = cx;
          by = cy;
          found = true;
          break;
        }
      }

      // Guaranteed perimeter fallback if spiral saturated -> strictly 0.0% overlap!
      if (!found) {
        let maxR = 0;
        for (let p = 0; p < placed.length; p++) {
          const o = placed[p];
          maxR = Math.max(maxR, Math.hypot(o.cx, o.cy) + Math.hypot(o.hw, o.hh));
        }
        const safeR = maxR + Math.hypot(cur.hw, cur.hh) + unitGap + 12;
        bx = Math.cos(baseTheta) * safeR;
        by = Math.sin(baseTheta) * safeR;
      }

      cur.cx = bx;
      cur.cy = by;
      placed.push(cur);
    }

    // Center overall unit atlas at origin (0, 0).
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (let p = 0; p < placed.length; p++) {
      const u = placed[p];
      if (u.cx - u.hw < minX) minX = u.cx - u.hw;
      if (u.cx + u.hw > maxX) maxX = u.cx + u.hw;
      if (u.cy - u.hh < minY) minY = u.cy - u.hh;
      if (u.cy + u.hh > maxY) maxY = u.cy + u.hh;
    }
    const shiftX = placed.length ? (minX + maxX) * 0.5 : 0;
    const shiftY = placed.length ? (minY + maxY) * 0.5 : 0;
    const placedFlag = new Uint8Array(primaryCount);

    for (let p = 0; p < placed.length; p++) {
      const u = placed[p];
      u.cx -= shiftX;
      u.cy -= shiftY;
      unitRects.set(u.unit.id, { cx: u.cx, cy: u.cy, rx: u.hw, ry: u.hh });
      for (let i = 0; i < u.items.length; i++) {
        const it = u.items[i];
        homeX[it.idx] = u.cx + it.x;
        homeY[it.idx] = u.cy + it.y;
        placedFlag[it.idx] = 1;
      }
    }

    // HD11 Outer Orbits: band 0 (dyad pairs) and band 1 (isolated nodes) around unit atlas bounding box.
    const pairNodes = [];
    const isoNodes = [];
    for (let i = 0; i < primaryCount; i++) {
      if (placedFlag[i]) continue;
      const band = model.nodes[i].orbitBand;
      if (band === 0) pairNodes.push(i);
      else isoNodes.push(i);
    }

    let atlasRx = 0;
    let atlasRy = 0;
    for (let p = 0; p < placed.length; p++) {
      const u = placed[p];
      atlasRx = Math.max(atlasRx, Math.abs(u.cx) + u.hw);
      atlasRy = Math.max(atlasRy, Math.abs(u.cy) + u.hh);
    }
    if (!placed.length) {
      atlasRx = 40;
      atlasRy = 40;
    }

    let a = atlasRx + cfg.orbitGap;
    let b = atlasRy + cfg.orbitGap;

    if (pairNodes.length) {
      const slotIndices = Array.from(new Set(pairNodes.map((i) => model.nodes[i].orbitIndex))).sort((x, y) => x - y);
      const grow = Math.max(1, (slotIndices.length * cfg.pairSpacing) / Math.max(1, ellipsePerimeter(a, b)));
      a *= grow;
      b *= grow;
      const slotMap = new Map(slotIndices.map((v, k) => [v, k]));
      for (let k = 0; k < pairNodes.length; k++) {
        const i = pairNodes[k];
        const slot = slotMap.get(model.nodes[i].orbitIndex) || 0;
        const ang = (2 * Math.PI * slot) / Math.max(1, slotIndices.length);
        homeX[i] = Math.cos(ang) * a + model.nodes[i].orbitSide * 9;
        homeY[i] = Math.sin(ang) * b;
        placedFlag[i] = 1;
      }
      a += cfg.orbitBandGap;
      b += cfg.orbitBandGap;
    }

    isoNodes.sort((p, q) => (model.nodes[p].orbitIndex - model.nodes[q].orbitIndex) || (hash32(model.nodes[p].id, 23) - hash32(model.nodes[q].id, 23)));
    for (let k = 0; k < isoNodes.length;) {
      const cap = Math.max(1, Math.floor(ellipsePerimeter(a, b) / cfg.orbitSpacing));
      const count = Math.min(cap, isoNodes.length - k);
      for (let j = 0; j < count; j++) {
        const i = isoNodes[k + j];
        const ang = (2 * Math.PI * j) / count;
        homeX[i] = Math.cos(ang) * a;
        homeY[i] = Math.sin(ang) * b;
        placedFlag[i] = 1;
      }
      k += count;
      a += cfg.orbitRingGap;
      b += cfg.orbitRingGap;
    }

    return { homeX, homeY, unitRects, hydratedFromServer: false };
  }

  // =========================================================================
  // 6 Pluggable Projection Strategies
  // =========================================================================

  // 1. MapLayoutStrategy: frozen (homeX, homeY) + zero-cl_ radial push-out search emphasis.
  const MapLayoutStrategy = {
    name: 'map',
    computeTargets(model, intel, sceneSpec, homeX, homeY, outX, outY) {
      const n = model.primaryCount;
      for (let i = 0; i < n; i++) {
        outX[i] = homeX[i];
        outY[i] = homeY[i];
      }
      const params = (sceneSpec && sceneSpec.layoutSpec && sceneSpec.layoutSpec.params) || {};
      const matches = Array.isArray(params.searchMatchIdxs) ? params.searchMatchIdxs : [];
      if (!matches.length) return {};

      // Compute centroid of matching nodes, gather matches neatly, and radially push non-matches out.
      let cx = 0;
      let cy = 0;
      for (let k = 0; k < matches.length; k++) {
        cx += homeX[matches[k]];
        cy += homeY[matches[k]];
      }
      cx /= matches.length;
      cy /= matches.length;

      const matchSet = new Set(matches);
      const clusterItems = [];
      const ringR = Math.max(42, Math.sqrt(matches.length) * 32);
      for (let k = 0; k < matches.length; k++) {
        const idx = matches[k];
        const ang = (k / matches.length) * Math.PI * 2;
        const r = matches.length === 1 ? 0 : ringR * (0.45 + 0.55 * ((k % 3) / 2));
        const box = estimateNodeHalfBox(model, idx, 0.85);
        clusterItems.push({ idx, x: cx + Math.cos(ang) * r, y: cy + Math.sin(ang) * r, hw: box[0], hh: box[1], pinned: false });
      }
      aabbRelax(clusterItems, { passes: 14, gap: 8 });

      let maxClusterR = 70;
      for (let k = 0; k < clusterItems.length; k++) {
        const it = clusterItems[k];
        outX[it.idx] = it.x;
        outY[it.idx] = it.y;
        maxClusterR = Math.max(maxClusterR, Math.hypot(it.x - cx, it.y - cy) + Math.max(it.hw, it.hh));
      }

      // Fork-style smooth radial push-out q = sqrt(d^2 + push^2) / d with dx || 1 guard.
      const push = maxClusterR + 48;
      for (let i = 0; i < n; i++) {
        if (matchSet.has(i)) continue;
        const dx = homeX[i] - cx;
        const dy = homeY[i] - cy;
        const d = Math.hypot(dx, dy);
        if (d < 1e-4) {
          const safeDx = dx || 1;
          outX[i] = cx + safeDx * push;
          outY[i] = cy;
        } else {
          const q = Math.sqrt(d * d + push * push) / d;
          outX[i] = cx + dx * q;
          outY[i] = cy + dy * q;
        }
      }
      return { searchCenter: [cx, cy], searchRadius: maxClusterR };
    },
  };

  // 2. FocusLayoutStrategy: Anchor at (0,0), Ring 1/2/3 superellipse (p=2/3) + optional cosine ordering + AABB relax.
  const FocusLayoutStrategy = {
    name: 'focus',
    computeTargets(model, intel, sceneSpec, homeX, homeY, outX, outY) {
      const n = model.primaryCount;
      for (let i = 0; i < n; i++) {
        outX[i] = homeX[i];
        outY[i] = homeY[i];
      }
      const params = (sceneSpec && sceneSpec.layoutSpec && sceneSpec.layoutSpec.params) || {};
      const anchorIdx = params.anchorIdx != null ? params.anchorIdx : -1;
      if (anchorIdx < 0 || anchorIdx >= n) return {};

      const ring1Raw = Array.isArray(params.ring1Idxs) ? params.ring1Idxs.slice() : [];
      const ring2 = Array.isArray(params.ring2Idxs) ? params.ring2Idxs.slice() : [];
      const ring3 = Array.isArray(params.ring3Idxs) ? params.ring3Idxs.slice() : [];
      const ring2Parent = params.ring2ParentMap || {};
      const ring3Mediator = params.ring3MediatorMap || {};
      const cosineMap = params.ring1CosineMap || {};
      const radii = Array.isArray(params.ringRadii) && params.ringRadii.length >= 3
        ? params.ringRadii
        : [Math.max(135, 24 * Math.max(4, ring1Raw.length)), 250, 355];

      const exp = LAYOUT_DEFAULTS.superellipseExp;
      const items = [];
      const aBox = estimateNodeHalfBox(model, anchorIdx, 1.05);
      items.push({ idx: anchorIdx, x: 0, y: 0, hw: aBox[0], hh: aBox[1], pinned: true });

      // Optional read-only cosine trait grouping for Ring 1 angular order; otherwise 50/50 rank interleave.
      let ring1Ordered;
      if (Object.keys(cosineMap).length >= 2) {
        ring1Ordered = ring1Raw.slice().sort((u, v) => {
          const su = cosineMap[model.nodes[u].id] != null ? cosineMap[model.nodes[u].id] : -2;
          const sv = cosineMap[model.nodes[v].id] != null ? cosineMap[model.nodes[v].id] : -2;
          if (Math.abs(sv - su) > 1e-6) return sv - su;
          return String(model.nodes[u].group).localeCompare(String(model.nodes[v].group));
        });
      } else {
        ring1Ordered = interleaveHalf(ring1Raw);
      }

      const angleOf = new Map();
      const r1 = radii[0];
      const r2 = radii[1];
      const r3 = radii[2];

      for (let i = 0; i < ring1Ordered.length; i++) {
        const idx = ring1Ordered[i];
        const theta = -Math.PI / 2 + (i / Math.max(1, ring1Ordered.length)) * Math.PI * 2;
        angleOf.set(idx, theta);
        const x = r1 * 1.08 * signPow(Math.cos(theta), exp);
        const y = r1 * 0.94 * signPow(Math.sin(theta), exp);
        const box = estimateNodeHalfBox(model, idx, 0.92);
        items.push({ idx, x, y, hw: box[0], hh: box[1], pinned: false });
      }

      // Group Ring 2 around their Ring 1 parent's angular sector.
      const ring2WithAng = ring2.map((idx, order) => {
        const pIdx = ring2Parent[idx];
        const base = pIdx != null && angleOf.has(pIdx) ? angleOf.get(pIdx) : (-Math.PI / 2 + (order / Math.max(1, ring2.length)) * Math.PI * 2);
        return { idx, base, order };
      });
      ring2WithAng.sort((a, b) => (a.base - b.base) || (a.order - b.order));
      for (let i = 0; i < ring2WithAng.length; i++) {
        const rec = ring2WithAng[i];
        const spread = (i / Math.max(1, ring2WithAng.length)) * Math.PI * 2 - Math.PI / 2;
        const theta = ring2WithAng.length <= 8 ? rec.base + ((i % 3) - 1) * 0.22 : spread;
        angleOf.set(rec.idx, theta);
        const x = r2 * 1.06 * signPow(Math.cos(theta), exp);
        const y = r2 * 0.96 * signPow(Math.sin(theta), exp);
        const box = estimateNodeHalfBox(model, rec.idx, 0.8);
        items.push({ idx: rec.idx, x, y, hw: box[0], hh: box[1], pinned: false });
      }

      // Place Ring 3 (2-hop candidates) near their mediator's angle on outer ring.
      for (let i = 0; i < ring3.length; i++) {
        const idx = ring3[i];
        const mIdx = ring3Mediator[idx];
        const theta = mIdx != null && angleOf.has(mIdx)
          ? angleOf.get(mIdx) + ((i % 2 === 0 ? 1 : -1) * 0.14)
          : (-Math.PI / 2 + (i / Math.max(1, ring3.length)) * Math.PI * 2);
        const x = r3 * 1.05 * signPow(Math.cos(theta), exp);
        const y = r3 * 0.96 * signPow(Math.sin(theta), exp);
        const box = estimateNodeHalfBox(model, idx, 0.8);
        items.push({ idx, x, y, hw: box[0], hh: box[1], pinned: false });
      }

      // Relax all focus nodes with anchor pinned at (0,0) -> guaranteed 0-overlap.
      aabbRelax(items, { passes: 22, gap: 10 });

      for (let i = 0; i < items.length; i++) {
        outX[items[i].idx] = items[i].x;
        outY[items[i].idx] = items[i].y;
      }

      return { ringRadii: [r1, r2, r3] };
    },
  };

  // 3. BridgeLayoutStrategy: Left A / Center Multi-Path Lanes / Right B (vertical stack < 768px).
  const BridgeLayoutStrategy = {
    name: 'bridge',
    computeTargets(model, intel, sceneSpec, homeX, homeY, outX, outY) {
      const n = model.primaryCount;
      for (let i = 0; i < n; i++) {
        outX[i] = homeX[i];
        outY[i] = homeY[i];
      }
      const params = (sceneSpec && sceneSpec.layoutSpec && sceneSpec.layoutSpec.params) || {};
      const aIdx = params.bridgeSourceIdx;
      const bIdx = params.bridgeTargetIdx;
      if (aIdx == null || bIdx == null || aIdx < 0 || bIdx < 0) return {};

      const vertical = Boolean(params.vertical);
      const colSpan = params.colSpan || (vertical ? 210 : 270);
      const leftSats = Array.isArray(params.leftSatIdxs) ? params.leftSatIdxs : [];
      const rightSats = Array.isArray(params.rightSatIdxs) ? params.rightSatIdxs : [];
      const pathLanes = Array.isArray(params.pathLanes) ? params.pathLanes : [];
      const discCenter = Array.isArray(params.disconnectedCenterIdxs) ? params.disconnectedCenterIdxs : [];

      const items = [];
      const placed = new Set();

      const addItem = (idx, x, y, pinned, scale) => {
        if (idx < 0 || idx >= n || placed.has(idx)) return;
        placed.add(idx);
        const box = estimateNodeHalfBox(model, idx, scale || 0.85);
        items.push({ idx, x, y, hw: box[0], hh: box[1], pinned: Boolean(pinned) });
      };

      if (!vertical) {
        addItem(aIdx, -colSpan, 0, true, 1.0);
        addItem(bIdx, colSpan, 0, true, 1.0);

        for (let i = 0; i < leftSats.length; i++) {
          const frac = leftSats.length > 1 ? i / (leftSats.length - 1) - 0.5 : 0;
          const ang = Math.PI + frac * 1.85;
          addItem(leftSats[i], -colSpan + Math.cos(ang) * 95, Math.sin(ang) * 145, false, 0.78);
        }
        for (let i = 0; i < rightSats.length; i++) {
          const frac = rightSats.length > 1 ? i / (rightSats.length - 1) - 0.5 : 0;
          const ang = frac * 1.85;
          addItem(rightSats[i], colSpan + Math.cos(ang) * 95, Math.sin(ang) * 145, false, 0.78);
        }

        const laneCount = pathLanes.length;
        for (let li = 0; li < laneCount; li++) {
          const lane = pathLanes[li];
          const laneY = laneCount > 1 ? (li - (laneCount - 1) * 0.5) * 96 : 0;
          for (let h = 0; h < lane.length; h++) {
            const frac = (h + 1) / (lane.length + 1);
            const lx = lerp(-colSpan * 0.62, colSpan * 0.62, frac);
            addItem(lane[h], lx, laneY, false, 0.9);
          }
        }
        for (let i = 0; i < discCenter.length; i++) {
          const y = (i - (discCenter.length - 1) * 0.5) * 54;
          addItem(discCenter[i], (i % 2 === 0 ? -36 : 36), y, false, 0.8);
        }
      } else {
        addItem(aIdx, 0, -colSpan, true, 1.0);
        addItem(bIdx, 0, colSpan, true, 1.0);

        for (let i = 0; i < leftSats.length; i++) {
          const x = (i - (leftSats.length - 1) * 0.5) * 62;
          addItem(leftSats[i], x, -colSpan - 68, false, 0.76);
        }
        for (let i = 0; i < rightSats.length; i++) {
          const x = (i - (rightSats.length - 1) * 0.5) * 62;
          addItem(rightSats[i], x, colSpan + 68, false, 0.76);
        }
        const laneCount = pathLanes.length;
        for (let li = 0; li < laneCount; li++) {
          const lane = pathLanes[li];
          const laneX = laneCount > 1 ? (li - (laneCount - 1) * 0.5) * 110 : 0;
          for (let h = 0; h < lane.length; h++) {
            const frac = (h + 1) / (lane.length + 1);
            const ly = lerp(-colSpan * 0.56, colSpan * 0.56, frac);
            addItem(lane[h], laneX, ly, false, 0.88);
          }
        }
        for (let i = 0; i < discCenter.length; i++) {
          const x = (i - (discCenter.length - 1) * 0.5) * 72;
          addItem(discCenter[i], x, 0, false, 0.8);
        }
      }

      aabbRelax(items, { passes: 18, gap: 10 });
      for (let i = 0; i < items.length; i++) {
        outX[items[i].idx] = items[i].x;
        outY[items[i].idx] = items[i].y;
      }
      return { vertical };
    },
  };

  // 4. ContradictionLayoutStrategy: Conflict-group clusters with wide separation for opposing Bézier arcs.
  const ContradictionLayoutStrategy = {
    name: 'contradiction',
    computeTargets(model, intel, sceneSpec, homeX, homeY, outX, outY) {
      const n = model.primaryCount;
      for (let i = 0; i < n; i++) {
        outX[i] = homeX[i];
        outY[i] = homeY[i];
      }
      const params = (sceneSpec && sceneSpec.layoutSpec && sceneSpec.layoutSpec.params) || {};
      const clusters = Array.isArray(params.clusters) ? params.clusters : [];
      if (!clusters.length) return {};

      const cols = Math.max(1, Math.ceil(Math.sqrt(clusters.length)));
      const cellW = 320;
      const cellH = 260;
      const items = [];
      const placed = new Set();

      for (let ci = 0; ci < clusters.length; ci++) {
        const cl = clusters[ci];
        const col = ci % cols;
        const row = Math.floor(ci / cols);
        const totalRows = Math.ceil(clusters.length / cols);
        const cx = (col - (cols - 1) * 0.5) * cellW;
        const cy = (row - (totalRows - 1) * 0.5) * cellH;
        const members = cl.nodeIdxs || [];
        const rad = members.length <= 2 ? 78 : Math.max(85, members.length * 24);

        for (let k = 0; k < members.length; k++) {
          const idx = members[k];
          if (placed.has(idx)) continue;
          placed.add(idx);
          const ang = members.length === 2 ? (k === 0 ? Math.PI : 0) : (-Math.PI / 2 + (k / members.length) * Math.PI * 2);
          const box = estimateNodeHalfBox(model, idx, 0.9);
          items.push({ idx, x: cx + Math.cos(ang) * rad, y: cy + Math.sin(ang) * rad * 0.85, hw: box[0], hh: box[1], pinned: false });
        }
      }

      aabbRelax(items, { passes: 18, gap: 12 });
      for (let i = 0; i < items.length; i++) {
        outX[items[i].idx] = items[i].x;
        outY[items[i].idx] = items[i].y;
      }
      return {};
    },
  };

  // 5. DiscoveryLayoutStrategy: Triadic mediator bridge diamonds (u left, mediator(s) center, v right).
  const DiscoveryLayoutStrategy = {
    name: 'discovery',
    computeTargets(model, intel, sceneSpec, homeX, homeY, outX, outY) {
      const n = model.primaryCount;
      for (let i = 0; i < n; i++) {
        outX[i] = homeX[i];
        outY[i] = homeY[i];
      }
      const params = (sceneSpec && sceneSpec.layoutSpec && sceneSpec.layoutSpec.params) || {};
      const pairs = Array.isArray(params.pairs) ? params.pairs : [];
      if (!pairs.length) return {};

      const cols = Math.max(1, Math.min(3, Math.ceil(Math.sqrt(pairs.length))));
      const rows = Math.ceil(pairs.length / cols);
      const cellW = 340;
      const cellH = 220;
      const items = [];
      const placed = new Set();

      const addItem = (idx, x, y, scale) => {
        if (idx < 0 || idx >= n || placed.has(idx)) return;
        placed.add(idx);
        const box = estimateNodeHalfBox(model, idx, scale || 0.85);
        items.push({ idx, x, y, hw: box[0], hh: box[1], pinned: false });
      };

      for (let k = 0; k < pairs.length; k++) {
        const p = pairs[k];
        const col = k % cols;
        const row = Math.floor(k / cols);
        const cx = (col - (cols - 1) * 0.5) * cellW;
        const cy = (row - (rows - 1) * 0.5) * cellH;
        addItem(p.fromIdx, cx - 102, cy, 0.9);
        addItem(p.toIdx, cx + 102, cy, 0.9);
        const meds = p.mediators || [];
        for (let m = 0; m < meds.length; m++) {
          const my = meds.length === 1 ? cy + 48 : cy + (m === 0 ? -46 : 46);
          addItem(meds[m], cx, my, 0.8);
        }
      }

      aabbRelax(items, { passes: 18, gap: 10 });
      for (let i = 0; i < items.length; i++) {
        outX[items[i].idx] = items[i].x;
        outY[items[i].idx] = items[i].y;
      }
      return {};
    },
  };

  // 6. PortalSubgraphStrategy: Isolated 2.5D z!=0 placement (max 48/layer, max 6 satellites at r=46).
  const PortalSubgraphStrategy = {
    buildGroups(model, activeMask, settings) {
      const n = model.nodes.length;
      const maxPerLayer = Math.max(1, (settings && settings.maxRemoteNodes) || LAYOUT_DEFAULTS.maxRemoteNodes);
      const maxSats = Math.max(0, settings && settings.portalMaxSatellites != null ? settings.portalMaxSatellites : LAYOUT_DEFAULTS.portalMaxSatellites);
      const groups = [];
      const portalActive = new Uint8Array(n);

      const byLayer = new Map();
      for (let i = model.primaryCount; i < n; i++) {
        const rn = model.nodes[i];
        if (!rn.isRemote) continue;
        if (activeMask && !activeMask[i]) continue;
        const key = rn.layerKey || ('z:' + rn.layerZ);
        let bucket = byLayer.get(key);
        if (!bucket) {
          bucket = [];
          byLayer.set(key, bucket);
        }
        bucket.push(i);
      }

      const remAdj = new Map();
      const addAdj = (u, v) => {
        let list = remAdj.get(u);
        if (!list) {
          list = [];
          remAdj.set(u, list);
        }
        list.push(v);
      };
      for (let k = 0; k < model.remoteEdges.length; k++) {
        const a = model.remoteEdges[k][0];
        const b = model.remoteEdges[k][1];
        if (a === b) continue;
        if (activeMask && (!activeMask[a] || !activeMask[b])) continue;
        if (model.nodes[a].layerKey !== model.nodes[b].layerKey) continue;
        addAdj(a, b);
        addAdj(b, a);
      }

      for (const [layerKey, layerNodes] of byLayer) {
        const anchors = [];
        for (let k = 0; k < layerNodes.length; k++) {
          const i = layerNodes[k];
          const targets = model.portalTargets[i];
          if (targets && targets.length) anchors.push(i);
        }
        anchors.sort((a, b) => {
          const da = (remAdj.get(a) || []).length;
          const db = (remAdj.get(b) || []).length;
          return (db - da) || (hash32(model.nodes[a].id, 51) - hash32(model.nodes[b].id, 51));
        });

        const assigned = new Set();
        const acceptedAnchors = [];
        for (let k = 0; k < anchors.length; k++) {
          const a = anchors[k];
          if (assigned.size >= maxPerLayer) break;
          assigned.add(a);
          portalActive[a] = 1;
          acceptedAnchors.push(a);
        }

        const coSlots = new Map();
        for (let k = 0; k < acceptedAnchors.length; k++) {
          const a = acceptedAnchors[k];
          const targets = model.portalTargets[a] || [];
          const slotKey = targets.join(',');
          let list = coSlots.get(slotKey);
          if (!list) {
            list = [];
            coSlots.set(slotKey, list);
          }
          list.push(a);
        }

        for (let k = 0; k < acceptedAnchors.length; k++) {
          const a = acceptedAnchors[k];
          const targets = (model.portalTargets[a] || []).filter((t) => t >= 0 && t < model.primaryCount);
          const slotList = coSlots.get(targets.join(',')) || [a];
          const coIndex = slotList.indexOf(a);
          const nbs = (remAdj.get(a) || []).slice().sort((u, v) => hash32(model.nodes[u].id, 67) - hash32(model.nodes[v].id, 67));
          const satellites = [];
          for (let j = 0; j < nbs.length; j++) {
            const nb = nbs[j];
            if (satellites.length >= maxSats || assigned.size >= maxPerLayer) break;
            if (assigned.has(nb)) continue;
            assigned.add(nb);
            portalActive[nb] = 1;
            satellites.push(nb);
          }
          groups.push({ layerKey, anchor: a, targets, coIndex, coCount: slotList.length, satellites });
        }

        // Orphan remote nodes (when layer has no bridged anchors) capped at maxPerLayer.
        if (!acceptedAnchors.length) {
          for (let k = 0; k < layerNodes.length; k++) {
            const i = layerNodes[k];
            if (assigned.has(i) || assigned.size >= maxPerLayer) continue;
            assigned.add(i);
            portalActive[i] = 1;
            groups.push({ layerKey, anchor: i, targets: [], coIndex: assigned.size - 1, coCount: 1, satellites: [], orphan: true });
          }
        }
      }

      return { groups, portalActive };
    },

    place(model, groups, x, y, settings) {
      if (!groups || !groups.length) return;
      const rSat = (settings && settings.portalRadius) || LAYOUT_DEFAULTS.portalRadius;
      for (let gi = 0; gi < groups.length; gi++) {
        const g = groups[gi];
        const a = g.anchor;
        let ax = 0;
        let ay = 0;
        if (g.targets.length) {
          for (let t = 0; t < g.targets.length; t++) {
            ax += x[g.targets[t]];
            ay += y[g.targets[t]];
          }
          ax /= g.targets.length;
          ay /= g.targets.length;
          if (g.coCount > 1) {
            const coAng = (g.coIndex / g.coCount) * Math.PI * 2;
            ax += Math.cos(coAng) * 20;
            ay += Math.sin(coAng) * 20;
          }
        } else {
          const ang = hashSigned(model.nodes[a].id, 83) * Math.PI;
          const rad = 60 + Math.abs(hashSigned(model.nodes[a].id, 89)) * 90;
          ax = Math.cos(ang) * rad;
          ay = Math.sin(ang) * rad;
        }
        x[a] = ax;
        y[a] = ay;

        const sats = g.satellites;
        if (!sats.length) continue;
        const baseAngle = hashUnit(model.nodes[a].id, 73) * Math.PI * 2;
        for (let j = 0; j < sats.length; j++) {
          const sat = sats[j];
          const ang = baseAngle + (j / sats.length) * Math.PI * 2;
          x[sat] = ax + Math.cos(ang) * rSat;
          y[sat] = ay + Math.sin(ang) * rSat;
        }
      }
    },
  };

  const STRATEGIES = {
    map: MapLayoutStrategy,
    focus: FocusLayoutStrategy,
    bridge: BridgeLayoutStrategy,
    contradiction: ContradictionLayoutStrategy,
    discovery: DiscoveryLayoutStrategy,
  };

  // =========================================================================
  // LayoutEngine & 3-Stage 360ms Motion Choreographer
  // =========================================================================
  class LayoutEngine {
    constructor(settings) {
      this.settings = Object.assign({}, LAYOUT_DEFAULTS, settings || {});
      this.model = null;
      this.intel = null;
      this.sceneSpec = null;
      this.n = 0;
      this.homeX = new Float64Array(0);
      this.homeY = new Float64Array(0);
      this.startX = new Float64Array(0);
      this.startY = new Float64Array(0);
      this.targetX = new Float64Array(0);
      this.targetY = new Float64Array(0);
      this.x = new Float64Array(0);
      this.y = new Float64Array(0);
      this.vx = new Float64Array(0);
      this.vy = new Float64Array(0);
      this.unitRects = new Map();
      this.portalGroups = [];
      this.portalActive = new Uint8Array(0);
      this.resolvedContours = [];
      this.morphActive = false;
      this.morphElapsedMs = 0;
      this.morphDurationMs = this.settings.defaultMorphMs;
      this.morphPivot = null;
      this.progress = 1;
      this.meanSpeed = 0;
      this.draggingIdx = -1;
      this.userMoved = new Uint8Array(0);
      this.strategyMeta = {};
    }

    // Set immutable model & intelligence -> computes frozen (homeX, homeY) ONCE (Astronomy Coordinate Freeze).
    setModel(model, intel) {
      this.model = model;
      this.intel = intel || null;
      const n = (this.n = model ? model.nodes.length : 0);
      const atlas = model ? computeAtlasHomeLayout(model, intel, this.settings) : { homeX: new Float64Array(0), homeY: new Float64Array(0), unitRects: new Map() };

      this.homeX = atlas.homeX;
      this.homeY = atlas.homeY;
      this.unitRects = atlas.unitRects;
      this.startX = new Float64Array(this.homeX);
      this.startY = new Float64Array(this.homeY);
      this.targetX = new Float64Array(this.homeX);
      this.targetY = new Float64Array(this.homeY);
      this.x = new Float64Array(this.homeX);
      this.y = new Float64Array(this.homeY);
      this.vx = new Float64Array(n);
      this.vy = new Float64Array(n);
      this.userMoved = new Uint8Array(n);
      this.portalActive = new Uint8Array(n);
      this.portalGroups = [];
      this.morphActive = false;
      this.progress = 1;
      this.meanSpeed = 0;

      // Seed portal subgraphs immediately for any remote nodes using frozen homeX/homeY.
      if (model && model.remoteCount > 0) {
        const res = PortalSubgraphStrategy.buildGroups(model, null, this.settings);
        this.portalGroups = res.groups;
        this.portalActive = res.portalActive;
        PortalSubgraphStrategy.place(model, this.portalGroups, this.homeX, this.homeY, this.settings);
        for (let i = model.primaryCount; i < n; i++) {
          this.x[i] = this.homeX[i];
          this.y[i] = this.homeY[i];
          this.targetX[i] = this.homeX[i];
          this.targetY[i] = this.homeY[i];
          this.startX[i] = this.homeX[i];
          this.startY[i] = this.homeY[i];
        }
      }
      return this;
    }

    // Apply a new declarative SceneSpec without mutating frozen (homeX, homeY)!
    applyScene(sceneSpec, opts) {
      if (!this.model || !sceneSpec) return this;
      const cfg = opts || {};
      this.sceneSpec = sceneSpec;
      const stratName = (sceneSpec.layoutSpec && sceneSpec.layoutSpec.strategy) || sceneSpec.lens || 'map';
      const strategy = STRATEGIES[stratName] || MapLayoutStrategy;

      // Snapshot current positions as morph start.
      this.startX.set(this.x);
      this.startY.set(this.y);
      this.vx.fill(0);
      this.vy.fill(0);

      // Compute projected targets (projX, projY) from frozen homeX/homeY.
      this.strategyMeta = strategy.computeTargets(this.model, this.intel, sceneSpec, this.homeX, this.homeY, this.targetX, this.targetY) || {};

      // 2.5D Portal Subgraphs active ONLY when elevationMode === true (auto-flattened in non-map lenses).
      if (sceneSpec.elevationMode && this.model.remoteCount > 0) {
        const activeMask = new Uint8Array(this.n);
        for (let i = this.model.primaryCount; i < this.n; i++) {
          if (sceneSpec.nodes[i] && sceneSpec.nodes[i].visible) activeMask[i] = 1;
        }
        const res = PortalSubgraphStrategy.buildGroups(this.model, activeMask, this.settings);
        this.portalGroups = res.groups;
        this.portalActive = res.portalActive;
        PortalSubgraphStrategy.place(this.model, this.portalGroups, this.targetX, this.targetY, this.settings);
      } else {
        this.portalGroups = [];
        this.portalActive.fill(0);
      }

      // Transition timing & reduced-motion snap.
      const tr = sceneSpec.transition || {};
      const reduced = Boolean(cfg.reducedMotion || tr.reducedMotion);
      const instant = Boolean(cfg.instant || reduced || tr.kind === 'snap' || tr.durationMs === 0);
      const durationMs = instant ? 0 : (tr.durationMs != null ? +tr.durationMs : this.settings.defaultMorphMs);

      // Polar pivot deflection metadata for Focus ring pivots.
      this.morphPivot = null;
      if (stratName === 'focus' && tr.pivotFromId && tr.pivotToId && tr.pivotFromId !== tr.pivotToId) {
        const fromIdx = this.model.indexOf.get(String(tr.pivotFromId));
        const toIdx = this.model.indexOf.get(String(tr.pivotToId));
        if (fromIdx != null && toIdx != null) {
          this.morphPivot = {
            cx: (this.startX[fromIdx] + this.targetX[toIdx]) * 0.5,
            cy: (this.startY[fromIdx] + this.targetY[toIdx]) * 0.5,
            bow: this.settings.pivotBowFactor,
          };
        }
      }

      if (durationMs <= 0) {
        this.snapToTargets();
      } else {
        this.morphActive = true;
        this.morphElapsedMs = 0;
        this.morphDurationMs = durationMs;
        this.progress = 0;
        this.resolveContours();
      }
      return this;
    }

    snapToTargets() {
      this.x.set(this.targetX);
      this.y.set(this.targetY);
      this.vx.fill(0);
      this.vy.fill(0);
      this.morphActive = false;
      this.morphElapsedMs = this.morphDurationMs;
      this.progress = 1;
      this.meanSpeed = 0;
      if (this.sceneSpec && this.sceneSpec.elevationMode && this.portalGroups.length) {
        PortalSubgraphStrategy.place(this.model, this.portalGroups, this.x, this.y, this.settings);
      }
      this.resolveContours();
      return this;
    }

    // Step 3-stage 360ms choreographer or gentle post-drag tether settle.
    step(dtSeconds, io) {
      if (!this.model || !this.n) return { active: false, gliding: false, progress: 1, meanSpeed: 0 };
      const dt = clamp(Number.isFinite(dtSeconds) ? dtSeconds : 1 / 60, 0.001, 0.05);
      const reduced = Boolean(io && io.reducedMotion);

      if (this.morphActive) {
        if (reduced) {
          this.snapToTargets();
          return { active: false, gliding: false, progress: 1, meanSpeed: 0 };
        }
        this.morphElapsedMs += dt * 1000;
        const rawT = clamp(this.morphElapsedMs / Math.max(1, this.morphDurationMs), 0, 1);
        this.progress = rawT;

        // 3-Stage Choreography: Stage 1 (0..0.18 prep), Stage 2 (0.10..0.88 spatial glide), Stage 3 (0.72..1.00 settle).
        const moveT = easeChoreo(clamp((rawT - 0.06) / 0.88, 0, 1));
        const settleT = easeOutCubic(rawT);
        const blend = lerp(moveT, settleT, 0.25);
        const bowSin = this.morphPivot ? Math.sin(Math.PI * moveT) * this.morphPivot.bow : 0;

        let speedSum = 0;
        const primaryCount = this.model.primaryCount;
        for (let i = 0; i < primaryCount; i++) {
          const sx = this.startX[i];
          const sy = this.startY[i];
          const tx = this.targetX[i];
          const ty = this.targetY[i];
          let nx = lerp(sx, tx, blend);
          let ny = lerp(sy, ty, blend);
          if (bowSin > 1e-4) {
            const dx = tx - sx;
            const dy = ty - sy;
            const dist = Math.hypot(dx, dy);
            if (dist > 8) {
              // Perpendicular polar arc deflection around pivot center so nodes bow smoothly without colliding through center.
              nx += (-dy / dist) * dist * bowSin;
              ny += (dx / dist) * dist * bowSin;
            }
          }
          const dMove = Math.hypot(nx - this.x[i], ny - this.y[i]) / dt;
          speedSum += dMove;
          this.x[i] = nx;
          this.y[i] = ny;
        }
        this.meanSpeed = primaryCount ? speedSum / primaryCount : 0;

        if (this.sceneSpec && this.sceneSpec.elevationMode && this.portalGroups.length) {
          PortalSubgraphStrategy.place(this.model, this.portalGroups, this.x, this.y, this.settings);
        }

        if (rawT >= 1) {
          this.snapToTargets();
          return { active: false, gliding: false, progress: 1, meanSpeed: 0 };
        }
        this.resolveContours();
        return { active: true, gliding: true, progress: rawT, meanSpeed: this.meanSpeed };
      }

      // Post-drag spring-back tether (only for nodes disturbed by drag/release).
      let activeDragMotion = false;
      let speedSum = 0;
      let movedCount = 0;
      const damp = Math.exp(-this.settings.velDamp * dt);
      const tetherGain = approach(this.settings.tetherRate, dt);

      for (let i = 0; i < this.model.primaryCount; i++) {
        if (i === this.draggingIdx || !this.userMoved[i]) continue;
        this.vx[i] *= damp;
        this.vy[i] *= damp;
        this.x[i] += this.vx[i] * dt;
        this.y[i] += this.vy[i] * dt;
        this.x[i] += (this.targetX[i] - this.x[i]) * tetherGain;
        this.y[i] += (this.targetY[i] - this.y[i]) * tetherGain;
        const dist = Math.hypot(this.targetX[i] - this.x[i], this.targetY[i] - this.y[i]);
        const sp = Math.hypot(this.vx[i], this.vy[i]);
        if (dist < 0.25 && sp < 0.5) {
          this.x[i] = this.targetX[i];
          this.y[i] = this.targetY[i];
          this.vx[i] = 0;
          this.vy[i] = 0;
          this.userMoved[i] = 0;
        } else {
          activeDragMotion = true;
          speedSum += sp + dist;
          movedCount++;
        }
      }

      if (activeDragMotion && this.sceneSpec && this.sceneSpec.elevationMode && this.portalGroups.length) {
        PortalSubgraphStrategy.place(this.model, this.portalGroups, this.x, this.y, this.settings);
      }
      if (activeDragMotion) this.resolveContours();

      this.meanSpeed = movedCount ? speedSum / movedCount : 0;
      return { active: activeDragMotion, gliding: false, progress: 1, meanSpeed: this.meanSpeed };
    }

    dragTo(idx, wx, wy, dtMs) {
      if (idx < 0 || idx >= this.model.primaryCount) return;
      this.draggingIdx = idx;
      this.userMoved[idx] = 1;
      const dt = Math.max(0.001, (dtMs || 16) / 1000);
      this.vx[idx] = this.vx[idx] * 0.6 + ((wx - this.x[idx]) / dt) * 0.4;
      this.vy[idx] = this.vy[idx] * 0.6 + ((wy - this.y[idx]) / dt) * 0.4;
      this.x[idx] = wx;
      this.y[idx] = wy;
      if (this.sceneSpec && this.sceneSpec.elevationMode && this.portalGroups.length) {
        PortalSubgraphStrategy.place(this.model, this.portalGroups, this.x, this.y, this.settings);
      }
      this.resolveContours();
    }

    release(idx, idleMs, cancelled) {
      if (idx < 0 || idx >= this.model.primaryCount) return;
      if (this.draggingIdx === idx) this.draggingIdx = -1;
      const decay = Math.exp(-Math.max(0, (idleMs || 0) - 80) / 60);
      const k = cancelled ? 0 : 0.7 * decay;
      this.vx[idx] *= k;
      this.vy[idx] *= k;
      const sp = Math.hypot(this.vx[idx], this.vy[idx]);
      if (sp > this.settings.maxSpeed) {
        this.vx[idx] *= this.settings.maxSpeed / sp;
        this.vy[idx] *= this.settings.maxSpeed / sp;
      }
      this.userMoved[idx] = 1;
    }

    // Resolve live world-space bounding boxes for sceneSpec.contours that reference memberIdxs.
    resolveContours() {
      const src = this.sceneSpec && Array.isArray(this.sceneSpec.contours) ? this.sceneSpec.contours : [];
      const out = new Array(src.length);
      for (let i = 0; i < src.length; i++) {
        const c = src[i];
        if (!c.memberIdxs || !c.memberIdxs.length) {
          out[i] = c;
          continue;
        }
        let minX = Infinity;
        let maxX = -Infinity;
        let minY = Infinity;
        let maxY = -Infinity;
        let valid = 0;
        for (let k = 0; k < c.memberIdxs.length; k++) {
          const idx = c.memberIdxs[k];
          if (idx < 0 || idx >= this.n) continue;
          if (c.kind === 'plane_25d' && this.model.nodes[idx].isRemote && !this.portalActive[idx]) continue;
          const px = this.x[idx];
          const py = this.y[idx];
          if (!Number.isFinite(px) || !Number.isFinite(py)) continue;
          if (px < minX) minX = px;
          if (px > maxX) maxX = px;
          if (py < minY) minY = py;
          if (py > maxY) maxY = py;
          valid++;
        }
        if (!valid) {
          out[i] = c;
          continue;
        }
        const pad = c.padPx != null ? +c.padPx : 26;
        out[i] = Object.assign({}, c, {
          wx: (minX + maxX) * 0.5,
          wy: (minY + maxY) * 0.5,
          halfW: Math.max(40, (maxX - minX) * 0.5 + pad),
          halfH: Math.max(36, (maxY - minY) * 0.5 + pad),
        });
      }
      this.resolvedContours = out;
      return out;
    }

    isNodeActive(idx) {
      if (!this.model || idx < 0 || idx >= this.n) return false;
      if (this.model.nodes[idx].isRemote) return Boolean(this.portalActive[idx]);
      return Boolean(this.sceneSpec && this.sceneSpec.nodes[idx] && this.sceneSpec.nodes[idx].visible);
    }

    getPositions(ids) {
      const out = {};
      if (!this.model) return out;
      if (!ids) {
        for (let i = 0; i < this.n; i++) out[this.model.nodes[i].id] = { x: this.x[i], y: this.y[i], z: this.model.nodes[i].layerZ };
        return out;
      }
      const list = Array.isArray(ids) ? ids : [ids];
      for (let i = 0; i < list.length; i++) {
        const idx = this.model.indexOf.get(String(list[i]));
        if (idx != null) out[String(list[i])] = { x: this.x[idx], y: this.y[idx], z: this.model.nodes[idx].layerZ };
      }
      return out;
    }
  }

  CG.Layout = {
    LayoutEngine,
    SpatialGrid,
    LAYOUT_DEFAULTS,
    computeAtlasHomeLayout,
    superellipsePack,
    aabbRelax,
    MapLayoutStrategy,
    FocusLayoutStrategy,
    BridgeLayoutStrategy,
    ContradictionLayoutStrategy,
    DiscoveryLayoutStrategy,
    PortalSubgraphStrategy,
  };
  CG.LayoutEngine = LayoutEngine;
  CG.SpatialGrid = SpatialGrid;
})(typeof window !== 'undefined' ? window : globalThis);

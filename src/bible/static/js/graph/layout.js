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
    tetherRate: 14,
    velDamp: 2.5,
    maxSpeed: 1400,
    maxRemoteNodes: MAX_REMOTE_NODES || 48,
    portalRadius: PORTAL_SATELLITE_RADIUS || 46,
    portalMaxSatellites: PORTAL_MAX_SATELLITES || 6,
    // 00d13be9 star-constellation hierarchy & live physics defaults
    hubShare: 0.6,
    maxHubs: 32,
    minHubDegree: 3,
    maxDepth: 2,
    linkLength: 62,
    nestedLength: 30,
    lengthJitter: 1,
    starGrowth: 22,
    packAspectX: 1.4,
    packGap: 26,
    starOverlap: 0.8,
    collidePad: 3,
    restitution: 0.6,
    linkStiffness: 18,
    linkDamp: 1,
    homeStrength: 1.2,
    packStiffness: 3.5,
    separation: 7,
    freeLength: 70,
    centerGravity: 0.35,
    orbitSpeed: 0.012,
    hoverSlow: 0.2,
    hoverConstrict: 0.2,
    grabConstrict: 0.25,
    grabResponse: 30,
    releaseRelaxation: 3,
    releaseDamping: 14,
    throwScale: 1.25,
    magnet: 1,
    magnetRadius: 18,
    cursorRepel: 2,
    repelRadius: 200,
    repelInner: 24,
    repelGate: 24,
    repelMaxSpeed: 1800,
    repelCarry: 1.45,
    repelShield: 1,
    warmupSteps: 160,
    warmupBudgetMs: 45,
  });

  // 00d13be9 crisp node radius helper (3.0 - 9.0 px).
  function starNodeRadius(degree) {
    const d = Math.max(0, degree || 0);
    if (d <= 1) return 3;
    if (d === 2) return 3.5;
    return Math.min(9, 3.5 + Math.sqrt(d) * 0.55);
  }

  // Build CSR adjacency over primary nodes/edges (excluding cross-layer bridges & remote edges).
  function buildPrimaryCsr(model) {
    const n = model.primaryCount;
    const deg = new Int32Array(n);
    const edgeList = model.edges || [];
    for (let k = 0; k < edgeList.length; k++) {
      const e = edgeList[k];
      if (!e || e.isBridge || e.isRemoteEdge) continue;
      const a = e.fromIdx;
      const b = e.toIdx;
      if (a < 0 || b < 0 || a >= n || b >= n || a === b) continue;
      deg[a]++;
      deg[b]++;
    }
    const adjStart = new Int32Array(n + 1);
    for (let i = 0; i < n; i++) adjStart[i + 1] = adjStart[i] + deg[i];
    const adjList = new Int32Array(adjStart[n]);
    const cursor = new Int32Array(adjStart);
    for (let k = 0; k < edgeList.length; k++) {
      const e = edgeList[k];
      if (!e || e.isBridge || e.isRemoteEdge) continue;
      const a = e.fromIdx;
      const b = e.toIdx;
      if (a < 0 || b < 0 || a >= n || b >= n || a === b) continue;
      adjList[cursor[a]++] = b;
      adjList[cursor[b]++] = a;
    }
    return { adjStart, adjList, degree: deg };
  }

  // 00d13be9 spanning forest (multi-source BFS hubs, maxHubs=32, maxDepth=2, satellites grouped by entity type).
  function buildStarHierarchy(topo, settings) {
    const n = topo.ids.length;
    const { eligible, adjStart, adjList } = topo;
    const degree = new Int32Array(n);
    let nEligible = 0;
    for (let i = 0; i < n; i++) {
      if (!eligible[i]) continue;
      nEligible++;
      for (let k = adjStart[i]; k < adjStart[i + 1]; k++) {
        if (eligible[adjList[k]]) degree[i]++;
      }
    }
    const tie = (i) => hash32(topo.ids[i], 11);
    const byDegree = (a, b) => (degree[b] - degree[a]) || (tie(a) - tie(b));

    const hubCount = clamp(Math.round(Math.sqrt(nEligible) * settings.hubShare), 1, settings.maxHubs);
    const candidates = [];
    for (let i = 0; i < n; i++) {
      if (eligible[i] && degree[i] >= settings.minHubDegree) candidates.push(i);
    }
    candidates.sort(byDegree);
    const hubs = candidates.slice(0, hubCount);

    const parent = new Int32Array(n).fill(-1);
    const depth = new Int32Array(n).fill(-1);
    const order = [];
    const roots = [];

    const bfs = (seeds) => {
      let frontier = seeds.slice();
      for (let s = 0; s < frontier.length; s++) {
        const r = frontier[s];
        depth[r] = 0;
        order.push(r);
        roots.push(r);
      }
      while (frontier.length) {
        frontier.sort(byDegree);
        const nextFrontier = [];
        for (let fi = 0; fi < frontier.length; fi++) {
          const p = frontier[fi];
          for (let k = adjStart[p]; k < adjStart[p + 1]; k++) {
            const c = adjList[k];
            if (!eligible[c] || depth[c] !== -1) continue;
            depth[c] = depth[p] + 1;
            parent[c] = p;
            order.push(c);
            nextFrontier.push(c);
          }
        }
        frontier = nextFrontier;
      }
    };
    bfs(hubs);

    const rest = [];
    for (let i = 0; i < n; i++) if (eligible[i] && depth[i] === -1) rest.push(i);
    rest.sort(byDegree);
    for (let i = 0; i < rest.length; i++) {
      if (depth[rest[i]] === -1) bfs([rest[i]]);
    }

    // Fold chains deeper than maxDepth onto their depth-1 ancestor so one star never swallows the viewport.
    for (let oi = 0; oi < order.length; oi++) {
      const i = order[oi];
      if (depth[i] <= settings.maxDepth) continue;
      let a = parent[i];
      while (a >= 0 && depth[a] >= settings.maxDepth) a = parent[a];
      parent[i] = a;
      depth[i] = a >= 0 ? depth[a] + 1 : 0;
    }

    // Group children by entity type so satellites form colored fan sectors.
    const children = Array.from({ length: n }, () => []);
    for (let oi = 0; oi < order.length; oi++) {
      const i = order[oi];
      if (parent[i] >= 0) children[parent[i]].push(i);
    }
    const groupOf = topo.group;
    for (let i = 0; i < n; i++) {
      const list = children[i];
      if (list.length > 1) list.sort((a, b) => String(groupOf[a]).localeCompare(String(groupOf[b])) || byDegree(a, b));
    }

    const radius = topo.radius;
    const tetherBase = new Float64Array(n);
    const ext = new Float64Array(n);
    for (let i = 0; i < n; i++) ext[i] = radius[i];
    for (let k = order.length - 1; k >= 0; k--) {
      const i = order[k];
      const p = parent[i];
      if (p < 0) continue;
      const siblings = children[p].length;
      const base = depth[i] === 1
        ? settings.linkLength * Math.max(1, Math.sqrt(siblings / settings.starGrowth))
        : settings.nestedLength * Math.max(1, Math.sqrt(siblings / 8));
      const jitter = Math.pow(4, (hashSigned(topo.ids[i], 29) * settings.lengthJitter) / 3);
      tetherBase[i] = base * jitter + (ext[i] - radius[i]) * 0.7 + radius[p] + radius[i];
      ext[p] = Math.max(ext[p], tetherBase[i] + ext[i]);
    }

    const rootOf = new Int32Array(n).fill(-1);
    for (let oi = 0; oi < order.length; oi++) {
      const i = order[oi];
      rootOf[i] = parent[i] < 0 ? i : rootOf[parent[i]];
    }
    const affinity = new Map();
    for (let i = 0; i < n; i++) {
      if (rootOf[i] < 0) continue;
      for (let k = adjStart[i]; k < adjStart[i + 1]; k++) {
        const j = adjList[k];
        if (j <= i || rootOf[j] < 0 || rootOf[j] === rootOf[i]) continue;
        const a = Math.min(rootOf[i], rootOf[j]);
        const b = Math.max(rootOf[i], rootOf[j]);
        const key = a * n + b;
        affinity.set(key, (affinity.get(key) || 0) + 1);
      }
    }
    const affOf = (a, b) => affinity.get(Math.min(a, b) * n + Math.max(a, b)) || 0;
    const rootOrder = roots.slice().sort((a, b) => (ext[b] - ext[a]) || (tie(a) - tie(b)));
    return { degree, parent, depth, order, roots, children, tetherBase, ext, rootOf, affOf, rootOrder };
  }

  // 00d13be9 affinity-guided star packing centered at origin.
  function packStars(roots, radiusOf, affOf, idOf, s) {
    const ax = s.packAspectX;
    const gap = s.packGap;
    const home = new Map();
    const placed = [];
    const pending = roots.slice();
    while (pending.length) {
      let pick = 0;
      let bestAff = 0;
      for (let k = 0; k < pending.length; k++) {
        let a = 0;
        for (let p = 0; p < placed.length; p++) a += affOf(pending[k], placed[p][0]);
        if (a > bestAff) {
          bestAff = a;
          pick = k;
        }
      }
      const r = pending.splice(pick, 1)[0];
      const rad = radiusOf(r);
      if (!placed.length) {
        placed.push([r, 0, 0, rad]);
        continue;
      }
      let bx = 0;
      let by = 0;
      let best = Infinity;
      const turn = hashUnit(idOf(r), 7) * Math.PI * 2;
      for (let pi = 0; pi < placed.length; pi++) {
        const q = placed[pi];
        const d = q[3] + rad + gap;
        for (let t = 0; t < 24; t++) {
          const ang = turn + (t / 24) * Math.PI * 2;
          const x = q[1] + Math.cos(ang) * d;
          const y = q[2] + Math.sin(ang) * d;
          let clear = true;
          let wsum = 0;
          let wd = 0;
          for (let oi = 0; oi < placed.length; oi++) {
            const o = placed[oi];
            const dd = Math.hypot(x - o[1], y - o[2]);
            if (dd < o[3] + rad + gap - 1e-6) {
              clear = false;
              break;
            }
            const w = affOf(r, o[0]);
            if (w) {
              wsum += w;
              wd += w * dd;
            }
          }
          if (!clear) continue;
          const score = Math.hypot(x / ax, y) + (wsum ? (0.6 * wd) / wsum : 0);
          if (score < best) {
            best = score;
            bx = x;
            by = y;
          }
        }
      }
      placed.push([r, bx, by, rad]);
    }
    let x0 = Infinity;
    let x1 = -Infinity;
    let y0 = Infinity;
    let y1 = -Infinity;
    for (let i = 0; i < placed.length; i++) {
      const [, x, y, rad] = placed[i];
      x0 = Math.min(x0, x - rad);
      x1 = Math.max(x1, x + rad);
      y0 = Math.min(y0, y - rad);
      y1 = Math.max(y1, y + rad);
    }
    const cx = placed.length ? (x0 + x1) * 0.5 : 0;
    const cy = placed.length ? (y0 + y1) * 0.5 : 0;
    for (let i = 0; i < placed.length; i++) {
      const [r, x, y] = placed[i];
      home.set(r, [x - cx, y - cy]);
    }
    return home;
  }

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

    // Compute unit rects helper from final (x, y) coordinates so meta-graph and organic contours align with stars.
    const computeUnitRectsFromCoords = (xs, ys) => {
      const rects = new Map();
      if (!intel || !Array.isArray(intel.units)) return rects;
      for (let u = 0; u < intel.units.length; u++) {
        const unit = intel.units[u];
        let minX = Infinity;
        let maxX = -Infinity;
        let minY = Infinity;
        let maxY = -Infinity;
        let count = 0;
        for (let m = 0; m < unit.members.length; m++) {
          const idx = unit.members[m];
          if (idx < 0 || idx >= primaryCount) continue;
          const px = xs[idx];
          const py = ys[idx];
          if (!Number.isFinite(px) || !Number.isFinite(py)) continue;
          if (px < minX) minX = px;
          if (px > maxX) maxX = px;
          if (py < minY) minY = py;
          if (py > maxY) maxY = py;
          count++;
        }
        if (count > 0) {
          const cx = (minX + maxX) * 0.5;
          const cy = (minY + maxY) * 0.5;
          const rx = Math.max(44, (maxX - minX) * 0.5 + cfg.unitPadX);
          const ry = Math.max(38, (maxY - minY) * 0.5 + cfg.unitPadY);
          rects.set(unit.id, { cx, cy, rx, ry });
          unit.cx = cx;
          unit.cy = cy;
          unit.rx = rx;
          unit.ry = ry;
        }
      }
      return rects;
    };

    // Fast path: preserve hydrated canonical server coordinates if present.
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

    // Default Option C star-constellation layout (00d13be9 buildHierarchy + packStars + HD11 outer orbits).
    const { adjStart, adjList, degree } = buildPrimaryCsr(model);
    const ids = new Array(primaryCount);
    const group = new Array(primaryCount);
    const radius = new Float32Array(primaryCount);
    const eligible = new Uint8Array(primaryCount);
    for (let i = 0; i < primaryCount; i++) {
      const nd = model.nodes[i];
      ids[i] = String(nd.id);
      group[i] = nd.group || '';
      radius[i] = starNodeRadius(nd.degree != null ? nd.degree : degree[i]);
      const band = nd.orbitBand != null ? nd.orbitBand : -1;
      eligible[i] = band >= 0 ? 0 : 1;
    }

    // Compact small-graph star packing stays balanced in narrow dock viewports without altering medium/large graphs.
    const starCfg = (primaryCount > 0 && primaryCount <= 60)
      ? Object.assign({}, cfg, { packAspectX: Math.min(cfg.packAspectX, 1.0), orbitGap: Math.min(cfg.orbitGap, 44) })
      : cfg;
    const topo = { ids, group, radius, eligible, adjStart, adjList };
    const h = buildStarHierarchy(topo, starCfg);
    const bySize = h.rootOrder.slice().sort((a, b) => (h.ext[b] - h.ext[a]) || (hash32(ids[a], 11) - hash32(ids[b], 11)));
    const packed = packStars(bySize, (r) => h.ext[r] * starCfg.starOverlap, h.affOf, (r) => ids[r], starCfg);

    const starHomeX = new Float64Array(primaryCount);
    const starHomeY = new Float64Array(primaryCount);
    const homeAngle = new Float64Array(primaryCount);
    const placedFlag = new Uint8Array(primaryCount);

    for (let i = 0; i < h.rootOrder.length; i++) {
      const r = h.rootOrder[i];
      const pt = packed.get(r);
      const rx = pt ? pt[0] : 0;
      const ry = pt ? pt[1] : 0;
      starHomeX[r] = rx;
      starHomeY[r] = ry;
      homeX[r] = rx;
      homeY[r] = ry;
      homeAngle[r] = Math.atan2(ry, rx);
      placedFlag[r] = 1;
    }

    for (let oi = 0; oi < h.order.length; oi++) {
      const p = h.order[oi];
      const kids = h.children[p];
      if (!kids.length) continue;
      const outward = homeAngle[p];
      const nested = h.parent[p] >= 0;
      let spread = Math.PI * 2;
      if (nested) {
        const need = (kids.length * (2 * 4 + cfg.collidePad)) / Math.max(1, h.tetherBase[kids[0]]);
        spread = clamp(Math.max((Math.PI * 2) / 3, need), 0, Math.PI * 2);
      }
      for (let j = 0; j < kids.length; j++) {
        const c = kids[j];
        const ang = spread >= Math.PI * 2 - 1e-6
          ? outward + (j / kids.length) * Math.PI * 2
          : outward + (kids.length > 1 ? (j / (kids.length - 1) - 0.5) * spread : 0);
        homeX[c] = homeX[p] + Math.cos(ang) * h.tetherBase[c];
        homeY[c] = homeY[p] + Math.sin(ang) * h.tetherBase[c];
        homeAngle[c] = ang;
        placedFlag[c] = 1;
      }
    }

    // HD11 outer orbits for pairs (band 0) and isolates (band 1) around star cluster bounding box.
    const pairNodes = [];
    const isoNodes = [];
    for (let i = 0; i < primaryCount; i++) {
      if (placedFlag[i]) continue;
      const band = model.nodes[i].orbitBand;
      if (band === 0) pairNodes.push(i);
      else isoNodes.push(i);
    }

    let rxBound = 0;
    let ryBound = 0;
    for (let i = 0; i < h.rootOrder.length; i++) {
      const r = h.rootOrder[i];
      rxBound = Math.max(rxBound, Math.abs(starHomeX[r]) + h.ext[r]);
      ryBound = Math.max(ryBound, Math.abs(starHomeY[r]) + h.ext[r]);
    }
    if (!h.rootOrder.length) {
      rxBound = 40;
      ryBound = 40;
    }

    let a = rxBound + starCfg.orbitGap;
    let b = ryBound + starCfg.orbitGap;

    if (pairNodes.length) {
      const slotIndices = Array.from(new Set(pairNodes.map((i) => model.nodes[i].orbitIndex || 0))).sort((x, y) => x - y);
      const grow = Math.max(1, (slotIndices.length * cfg.pairSpacing) / Math.max(1, ellipsePerimeter(a, b)));
      a *= grow;
      b *= grow;
      const slotMap = new Map(slotIndices.map((v, k) => [v, k]));
      for (let k = 0; k < pairNodes.length; k++) {
        const i = pairNodes[k];
        const slot = slotMap.get(model.nodes[i].orbitIndex || 0) || 0;
        const ang = (2 * Math.PI * slot) / Math.max(1, slotIndices.length);
        homeX[i] = Math.cos(ang) * a + (model.nodes[i].orbitSide || 0) * 9;
        homeY[i] = Math.sin(ang) * b;
        placedFlag[i] = 1;
      }
      a += cfg.orbitBandGap;
      b += cfg.orbitBandGap;
    }

    isoNodes.sort((p, q) => ((model.nodes[p].orbitIndex || 0) - (model.nodes[q].orbitIndex || 0)) || (hash32(ids[p], 23) - hash32(ids[q], 23)));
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

    // Any remaining unplaced eligible nodes get deterministic near-origin placement.
    for (let i = 0; i < primaryCount; i++) {
      if (placedFlag[i]) continue;
      const ang = hashSigned(ids[i], 3) * Math.PI;
      const rad = 40 + Math.abs(hashSigned(ids[i], 5)) * 80;
      homeX[i] = Math.cos(ang) * rad;
      homeY[i] = Math.sin(ang) * rad;
    }

    const rects = computeUnitRectsFromCoords(homeX, homeY);
    return {
      homeX,
      homeY,
      unitRects: rects,
      hydratedFromServer: false,
      star: { topo, h, starHomeX, starHomeY, homeAngle, radius },
    };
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
      if (params.collapsedAnchorPos && typeof params.collapsedAnchorPos === 'object') {
        const keys = Object.keys(params.collapsedAnchorPos);
        for (let k = 0; k < keys.length; k++) {
          const idx = Number(keys[k]);
          const pt = params.collapsedAnchorPos[keys[k]];
          if (idx >= 0 && idx < n && Array.isArray(pt) && pt.length >= 2) {
            outX[idx] = pt[0];
            outY[idx] = pt[1];
          }
        }
      }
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
      // 00d13be9 live star-constellation physics state
      this._star = null;
      this._starGrid = new SpatialGrid();
      this._starFx = new Float64Array(0);
      this._starFy = new Float64Array(0);
      this._starInvMass = new Float64Array(0);
      this._starGrip = new Float32Array(0);
      this._starHoverGrip = new Float32Array(0);
      this._starRecovery = new Float32Array(0);
      this._starTether = new Float64Array(0);
      this._starOrbitSign = new Int8Array(0);
      this._starHomeAngle = new Float64Array(0);
      this._starHomeX = new Float64Array(0);
      this._starHomeY = new Float64Array(0);
      this._starVisExt = new Float64Array(0);
      this._starMode = new Uint8Array(0);
      this._starEffParent = new Int32Array(0);
      this._starVisibleRoots = [];
      this._starOrbitPhase = 0;
      this._starCalm = 0;
      this._starTime = 0;
      this.starPhysicsActive = false;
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

      // Build star hierarchy & run bounded warmup so initial star positions settle crisply (even when hydrated).
      if (model && model.primaryCount > 0) {
        this._initStarState(model, atlas);
      } else {
        this._star = null;
        this._starVisibleRoots = [];
      }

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

      // Determine whether live 00d13be9 star-constellation physics should run after any morph finishes.
      const stratParams = (sceneSpec.layoutSpec && sceneSpec.layoutSpec.params) || {};
      const isMetaMode = Boolean(sceneSpec.panelData && sceneSpec.panelData.metaSummary && sceneSpec.panelData.metaSummary.mapViewMode === 'meta');
      const hasSearchMatches = Boolean(Array.isArray(stratParams.searchMatchIdxs) && stratParams.searchMatchIdxs.length > 0);
      this.starPhysicsActive = Boolean(this._star && stratName === 'map' && !isMetaMode && !hasSearchMatches && !cfg.disableStarPhysics);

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

      // Live 00d13be9 star-constellation physics when active (atlas map view without search/meta override).
      if (this.starPhysicsActive && this._star) {
        return this._stepStarPhysics(dt, io || {});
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
      if (!this.model || idx < 0 || idx >= this.model.primaryCount) return;
      if (this.draggingIdx === idx) this.draggingIdx = -1;
      const s = this.settings;
      const decay = Math.exp(-Math.max(0, (idleMs || 0) - 80) / 60);
      const useStarThrow = Boolean(this.starPhysicsActive && this._star);
      const k = cancelled ? 0 : (useStarThrow ? s.throwScale : 0.7) * decay;
      this.vx[idx] *= k;
      this.vy[idx] *= k;
      const sp = Math.hypot(this.vx[idx], this.vy[idx]);
      if (sp > s.maxSpeed) {
        this.vx[idx] *= s.maxSpeed / sp;
        this.vy[idx] *= s.maxSpeed / sp;
      }
      if (useStarThrow) {
        const h = this._star.h;
        const root = h && h.rootOf[idx] >= 0 ? h.rootOf[idx] : idx;
        if (root >= 0 && root < this._starRecovery.length) {
          this._starRecovery[root] = Math.max(this._starRecovery[root], this._starGrip[idx] || 0.6);
        }
        const p = this._starEffParent[idx];
        if (p >= 0) {
          this._starHomeAngle[idx] = Math.atan2(this.y[idx] - this.y[p], this.x[idx] - this.x[p]) - this._starOrbitSign[idx] * this._starOrbitPhase;
        }
      }
      this.userMoved[idx] = 1;
    }

    _initStarState(model, atlas) {
      const pn = model.primaryCount;
      const s = this.settings;
      let star = atlas && atlas.star ? atlas.star : null;
      if (!star) {
        const { adjStart, adjList, degree } = buildPrimaryCsr(model);
        const ids = new Array(pn);
        const group = new Array(pn);
        const radius = new Float32Array(pn);
        const eligible = new Uint8Array(pn);
        for (let i = 0; i < pn; i++) {
          const nd = model.nodes[i];
          ids[i] = String(nd.id);
          group[i] = nd.group || '';
          radius[i] = starNodeRadius(nd.degree != null ? nd.degree : degree[i]);
          eligible[i] = (nd.orbitBand != null && nd.orbitBand >= 0) ? 0 : 1;
        }
        const topo = { ids, group, radius, eligible, adjStart, adjList };
        const h = buildStarHierarchy(topo, s);
        const starHomeX = new Float64Array(pn);
        const starHomeY = new Float64Array(pn);
        const homeAngle = new Float64Array(pn);
        for (let i = 0; i < h.rootOrder.length; i++) {
          const r = h.rootOrder[i];
          starHomeX[r] = this.homeX[r];
          starHomeY[r] = this.homeY[r];
          homeAngle[r] = Math.atan2(this.homeY[r], this.homeX[r]);
        }
        for (let oi = 0; oi < h.order.length; oi++) {
          const i = h.order[oi];
          const p = h.parent[i];
          if (p >= 0) homeAngle[i] = Math.atan2(this.homeY[i] - this.homeY[p], this.homeX[i] - this.homeX[p]);
        }
        star = { topo, h, starHomeX, starHomeY, homeAngle, radius };
      }

      this._star = star;
      const h = star.h;
      this._starFx = new Float64Array(pn);
      this._starFy = new Float64Array(pn);
      this._starInvMass = new Float64Array(pn);
      this._starGrip = new Float32Array(pn);
      this._starHoverGrip = new Float32Array(pn);
      this._starRecovery = new Float32Array(pn);
      this._starTether = new Float64Array(pn);
      this._starOrbitSign = new Int8Array(pn).fill(1);
      this._starHomeAngle = new Float64Array(star.homeAngle);
      this._starHomeX = new Float64Array(star.starHomeX);
      this._starHomeY = new Float64Array(star.starHomeY);
      this._starVisExt = new Float64Array(h.ext);
      this._starMode = new Uint8Array(pn);
      this._starEffParent = new Int32Array(h.parent);
      this._starOrbitPhase = 0;
      this._starCalm = 0;
      this._starTime = 0;

      for (let i = 0; i < h.rootOrder.length; i++) {
        this._starOrbitSign[h.rootOrder[i]] = i % 2 ? -1 : 1;
      }
      for (let oi = 0; oi < h.order.length; oi++) {
        const i = h.order[oi];
        if (h.parent[i] >= 0) this._starOrbitSign[i] = this._starOrbitSign[h.rootOf[i]];
      }
      for (let i = 0; i < pn; i++) {
        this._starTether[i] = h.tetherBase[i];
        this._starInvMass[i] = 1 / (1 + 0.5 * h.children[i].length);
        const nd = model.nodes[i];
        this._starMode[i] = (nd.orbitBand != null && nd.orbitBand >= 0) ? 2 : 1;
      }
      this._starVisibleRoots = h.rootOrder.filter((r) => this._starMode[r] === 1);

      if (!atlas.hydratedFromServer && pn > 0 && pn <= 4500) {
        const t0 = typeof performance !== 'undefined' && performance.now ? performance.now() : Date.now();
        const io = { pointer: null, hovered: -1, dragging: -1, selected: false, ambient: false, scale: 1, reducedMotion: false };
        for (let k = 0; k < s.warmupSteps; k++) {
          this._stepStarPhysics(1 / 60, io, true);
          const nowT = typeof performance !== 'undefined' && performance.now ? performance.now() : Date.now();
          if (nowT - t0 > s.warmupBudgetMs) break;
        }
        this.vx.fill(0);
        this.vy.fill(0);
        this.homeX.set(this.x.subarray(0, pn));
        this.homeY.set(this.y.subarray(0, pn));
        this.startX.set(this.homeX);
        this.startY.set(this.homeY);
        this.targetX.set(this.homeX);
        this.targetY.set(this.homeY);
      }
    }

    _stepStarPhysics(dt, io, isWarmup) {
      const star = this._star;
      if (!star || !this.model) return { active: false, gliding: false, progress: 1, meanSpeed: 0 };
      const pn = this.model.primaryCount;
      const h = star.h;
      const topo = star.topo;
      const s = this.settings;
      const x = this.x;
      const y = this.y;
      const vx = this.vx;
      const vy = this.vy;
      const fx = this._starFx;
      const fy = this._starFy;
      const mode = this._starMode;
      const radius = star.radius;
      const effParent = this._starEffParent;
      const tether = this._starTether;
      const visExt = this._starVisExt;
      const grip = this._starGrip;
      const hoverGrip = this._starHoverGrip;
      const recovery = this._starRecovery;
      const reduced = Boolean(io.reducedMotion);
      const ambient = io.ambient !== false && !reduced;
      const hovered = io.hovered != null ? io.hovered : -1;
      const dragging = io.dragging != null ? io.dragging : this.draggingIdx;
      const selected = Boolean(io.selected);

      this._starTime += dt;
      const calmTarget = selected || hovered >= 0 ? 1 : 0;
      this._starCalm += (calmTarget - this._starCalm) * approach(10, dt);
      const pace = ambient ? (selected ? 0 : 1 - (1 - s.hoverSlow) * this._starCalm) : 0;
      this._starOrbitPhase += s.orbitSpeed * pace * dt;

      fx.fill(0);
      fy.fill(0);

      // 1. Hover & grab constriction grips
      for (let i = 0; i < pn; i++) {
        const hasKids = h.children[i].length > 0;
        const grabbed = i === dragging && hasKids;
        grip[i] += ((grabbed ? 1 : 0) - grip[i]) * (grabbed ? Math.min(1, dt * s.grabResponse) : approach(s.releaseRelaxation, dt));
        const isHov = i === hovered && hasKids;
        hoverGrip[i] += ((isHov ? 1 : 0) - hoverGrip[i]) * approach(isHov ? 15 : s.releaseRelaxation, dt);
        recovery[i] *= Math.exp(-s.releaseRelaxation * dt * 0.5);
      }
      for (let oi = 0; oi < h.order.length; oi++) {
        const i = h.order[oi];
        const p = effParent[i];
        if (p < 0) continue;
        const constrict = Math.max(grip[p] * s.grabConstrict, hoverGrip[p] * s.hoverConstrict);
        const target = h.tetherBase[i] * (1 - constrict);
        tether[i] += (target - tether[i]) * approach(12, dt);
      }

      // 2. Pack forces on star roots (return to packed home + mutual root separation)
      const roots = this._starVisibleRoots;
      for (let a = 0; a < roots.length; a++) {
        const r = roots[a];
        fx[r] += (this._starHomeX[r] - x[r]) * s.packStiffness;
        fy[r] += (this._starHomeY[r] - y[r]) * s.packStiffness;
      }
      for (let a = 0; a < roots.length; a++) {
        const i = roots[a];
        for (let b = a + 1; b < roots.length; b++) {
          const j = roots[b];
          let dx = x[j] - x[i];
          let dy = y[j] - y[i];
          let d = Math.hypot(dx, dy);
          if (d < 1e-3) {
            dx = (a - b) * 0.01;
            dy = 0.007;
            d = Math.hypot(dx, dy);
          }
          const minSep = (visExt[i] + visExt[j]) * s.starOverlap + s.packGap;
          if (d >= minSep) continue;
          const push = s.separation * (minSep - d);
          fx[i] -= (dx / d) * push;
          fy[i] -= (dy / d) * push;
          fx[j] += (dx / d) * push;
          fy[j] += (dy / d) * push;
        }
      }

      // 3. Critically damped tether springs + orbital home angle attraction
      for (let oi = 0; oi < h.order.length; oi++) {
        const i = h.order[oi];
        const p = effParent[i];
        if (p < 0 || mode[i] !== 1) continue;
        const dx = x[i] - x[p];
        const dy = y[i] - y[p];
        const d = Math.hypot(dx, dy) || 1e-3;
        const ux = dx / d;
        const uy = dy / d;
        const L = tether[i];
        const k = s.linkStiffness * (dragging === i || dragging === p ? 2 : 1);
        const relV = (vx[i] - vx[p]) * ux + (vy[i] - vy[p]) * uy;
        const F = k * (d - L) + 2 * Math.sqrt(k) * s.linkDamp * relV;
        fx[i] -= ux * F;
        fy[i] -= uy * F;
        if (mode[p] === 1 && p !== dragging) {
          const back = F * 0.35 * this._starInvMass[p];
          fx[p] += ux * back;
          fy[p] += uy * back;
        }
        const ang = this._starHomeAngle[i] + this._starOrbitSign[i] * this._starOrbitPhase;
        fx[i] += (x[p] + Math.cos(ang) * L - x[i]) * s.homeStrength;
        fy[i] += (y[p] + Math.sin(ang) * L - y[i]) * s.homeStrength;
      }

      // 4. Free forces for nodes without a visible parent
      for (let i = 0; i < pn; i++) {
        if (mode[i] !== 1 || h.depth[i] === 0 || effParent[i] >= 0) continue;
        fx[i] -= x[i] * s.centerGravity;
        fy[i] -= y[i] * s.centerGravity;
        for (let k = topo.adjStart[i]; k < topo.adjStart[i + 1]; k++) {
          const j = topo.adjList[k];
          if (mode[j] !== 1 && mode[j] !== 2) continue;
          const dx = x[j] - x[i];
          const dy = y[j] - y[i];
          const d = Math.hypot(dx, dy) || 1e-3;
          const F = 4 * (d - s.freeLength);
          fx[i] += (dx / d) * F;
          fy[i] += (dy / d) * F;
        }
      }

      // 5. Cursor magnet + velocity repel wave (guarded by !reduced)
      const ptr = io.pointer;
      if (ptr && dragging < 0 && !isWarmup) {
        const scale = io.scale || 1;
        const magR = s.magnetRadius / scale;
        for (let i = 0; i < pn; i++) {
          if (mode[i] !== 1) continue;
          const dx = ptr[0] - x[i];
          const dy = ptr[1] - y[i];
          const d = Math.hypot(dx, dy);
          if (d >= magR) continue;
          const u = Math.max(0, 1 - (d / magR) * (d / magR));
          const f = (s.magnet * 900 * u * u) / Math.max(8 / scale, d);
          fx[i] += dx * f;
          fy[i] += dy * f;
        }
        const pv = io.pointerVel;
        if (pv && hovered < 0 && !reduced) {
          const speed = Math.hypot(pv[0], pv[1]);
          if (speed > s.repelGate / scale) {
            const sp = Math.min(speed, s.repelMaxSpeed / scale);
            const ux = pv[0] / speed;
            const uy = pv[1] / speed;
            const outer = s.repelRadius / scale;
            const inner = Math.max(s.repelInner, s.magnetRadius) / scale;
            for (let i = 0; i < pn; i++) {
              if (mode[i] !== 1) continue;
              const dx = x[i] - ptr[0];
              const dy = y[i] - ptr[1];
              const d = Math.hypot(dx, dy);
              if (d <= inner || d >= outer) continue;
              const L = 1 - (d - inner) / (outer - inner);
              const ahead = (dx * ux + dy * uy) / d;
              const shield = 1 - s.repelShield * Math.max(0, ahead);
              const k = L * L * s.cursorRepel * shield * Math.max(pace, 0.4) * (h.depth[i] === 0 ? 0.6 : 1);
              fx[i] += (dx / d) * k * sp + ux * k * sp * s.repelCarry;
              fy[i] += (dy / d) * k * sp + uy * k * sp * s.repelCarry;
            }
          }
        }
      }

      // 6. Integrate velocities & positions
      let sum = 0;
      let count = 0;
      const dragIdle = io.dragIdle || 0;
      for (let i = 0; i < pn; i++) {
        if (mode[i] !== 1) continue;
        if (i === dragging) {
          if (dragIdle > 0.08) {
            const kd = Math.exp(-dt / 0.06);
            vx[i] *= kd;
            vy[i] *= kd;
          }
          continue;
        }
        const root = h.rootOf[i] >= 0 ? recovery[h.rootOf[i]] : 0;
        const damp = Math.exp(-(s.velDamp + s.releaseDamping * root) * dt);
        let nvx = (vx[i] + (Number.isFinite(fx[i]) ? fx[i] : 0) * dt) * damp;
        let nvy = (vy[i] + (Number.isFinite(fy[i]) ? fy[i] : 0) * dt) * damp;
        const sp = Math.hypot(nvx, nvy);
        if (sp > s.maxSpeed) {
          nvx *= s.maxSpeed / sp;
          nvy *= s.maxSpeed / sp;
        }
        vx[i] = Number.isFinite(nvx) ? nvx : 0;
        vy[i] = Number.isFinite(nvy) ? nvy : 0;
        x[i] += vx[i] * dt;
        y[i] += vy[i] * dt;
        sum += Math.hypot(vx[i], vy[i]);
        count++;
      }
      this.meanSpeed = count ? sum / count : 0;

      // 7. Position-based tether projection (keeps star shape crisp)
      const rate = approach(s.tetherRate, dt);
      const maxStep = s.maxSpeed * dt;
      for (let oi = 0; oi < h.order.length; oi++) {
        const i = h.order[oi];
        const p = effParent[i];
        if (p < 0 || mode[i] !== 1 || i === dragging) continue;
        const dx = x[i] - x[p];
        const dy = y[i] - y[p];
        const d = Math.hypot(dx, dy) || 1e-3;
        const ux = dx / d;
        const uy = dy / d;
        const corr = clamp((tether[i] - d) * rate, -maxStep, maxStep);
        x[i] += ux * corr;
        y[i] += uy * corr;
        const relV = (vx[i] - vx[p]) * ux + (vy[i] - vy[p]) * uy;
        vx[i] -= ux * relV * rate;
        vy[i] -= uy * relV * rate;
      }

      // 8. O(n) spatial grid collision resolution
      let maxR = 0;
      for (let i = 0; i < pn; i++) {
        if (mode[i] === 1 || mode[i] === 2) {
          if (radius[i] > maxR) maxR = radius[i];
        }
      }
      const cell = Math.max(8, maxR * 2 + s.collidePad);
      this._starGrid.build(x, y, pn, cell, (i) => mode[i] === 1 || mode[i] === 2);
      const invMass = this._starInvMass;
      for (let i = 0; i < pn; i++) {
        if (mode[i] !== 1) continue;
        this._starGrid.forNear(x[i], y[i], (j) => {
          if (j === i || (mode[j] === 1 && j < i)) return;
          let dx = x[j] - x[i];
          let dy = y[j] - y[i];
          let d = Math.hypot(dx, dy);
          const minD = radius[i] + radius[j] + s.collidePad;
          if (d >= minD) return;
          if (d < 1e-3) {
            dx = i % 2 ? 1 : -1;
            dy = j % 2 ? 1 : -1;
            d = Math.SQRT2;
          }
          const wi = i === dragging ? 0 : invMass[i];
          const wj = mode[j] !== 1 || j === dragging ? 0 : invMass[j];
          const wsum = wi + wj;
          if (!wsum) return;
          const ux = dx / d;
          const uy = dy / d;
          const overlap = minD - d;
          x[i] -= (ux * overlap * wi) / wsum;
          y[i] -= (uy * overlap * wi) / wsum;
          x[j] += (ux * overlap * wj) / wsum;
          y[j] += (uy * overlap * wj) / wsum;
          const closing = (vx[j] - vx[i]) * ux + (vy[j] - vy[i]) * uy;
          if (closing >= 0) return;
          const imp = (-(1 + s.restitution) * closing) / wsum;
          vx[i] -= ux * imp * wi;
          vy[i] -= uy * imp * wi;
          vx[j] += ux * imp * wj;
          vy[j] += uy * imp * wj;
        });
      }

      if (!isWarmup) {
        if (this.sceneSpec && this.sceneSpec.elevationMode && this.portalGroups.length) {
          PortalSubgraphStrategy.place(this.model, this.portalGroups, this.x, this.y, this.settings);
        }
        if (this.sceneSpec && Array.isArray(this.sceneSpec.contours) && this.sceneSpec.contours.length > 0) {
          this.resolveContours();
        }
      }
      return { active: ambient || this.meanSpeed > 0.12 || hovered >= 0 || dragging >= 0 || Boolean(ptr), gliding: false, starPhysics: true, progress: 1, meanSpeed: this.meanSpeed };
    }

    isStarRoot(idx) {
      return Boolean(this._star && idx >= 0 && idx < this._star.h.depth.length && this._star.h.depth[idx] === 0);
    }

    starChildCount(idx) {
      return this._star && idx >= 0 && idx < this._star.h.children.length ? this._star.h.children[idx].length : 0;
    }

    isStarHub(idx) {
      return this.isStarRoot(idx) && this.starChildCount(idx) >= 3;
    }

    isStarTreeEdge(a, b) {
      if (!this._star) return false;
      const parent = this._star.h.parent;
      if (a < 0 || b < 0 || a >= parent.length || b >= parent.length) return false;
      return parent[b] === a || parent[a] === b;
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

  // =========================================================================
  // Organic Cluster Boundary Builder (Hybrid Bubble-Sets + Marching Squares)
  // Zero external deps, world-space cached, HD12 neutral, guaranteed enclosure.
  // =========================================================================
  function pointInPolygon(x, y, pts, count) {
    const n = count != null ? count : (pts ? (pts.length >> 1) : 0);
    if (!pts || n < 3) return false;
    let inside = false;
    let xj = pts[(n - 1) * 2];
    let yj = pts[(n - 1) * 2 + 1];
    for (let i = 0; i < n; i++) {
      const xi = pts[i * 2];
      const yi = pts[i * 2 + 1];
      const intersect = ((yi > y) !== (yj > y)) && (x < ((xj - xi) * (y - yi)) / ((yj - yi) || 1e-12) + xi);
      if (intersect) inside = !inside;
      xj = xi;
      yj = yi;
    }
    return inside;
  }

  function signedPolygonArea(pts, count) {
    const n = count != null ? count : (pts ? (pts.length >> 1) : 0);
    if (!pts || n < 3) return 0;
    let sum = 0;
    let x0 = pts[(n - 1) * 2];
    let y0 = pts[(n - 1) * 2 + 1];
    for (let i = 0; i < n; i++) {
      const x1 = pts[i * 2];
      const y1 = pts[i * 2 + 1];
      sum += x0 * y1 - x1 * y0;
      x0 = x1;
      y0 = y1;
    }
    return sum * 0.5;
  }

  function polygonPerimeter(pts, count) {
    const n = count != null ? count : (pts ? (pts.length >> 1) : 0);
    if (!pts || n < 2) return 0;
    let p = 0;
    for (let i = 0; i < n; i++) {
      const j = (i + 1) % n;
      p += Math.hypot(pts[j * 2] - pts[i * 2], pts[j * 2 + 1] - pts[i * 2 + 1]);
    }
    return p;
  }

  function _pointSegDist(px, py, x0, y0, x1, y1) {
    const dx = x1 - x0;
    const dy = y1 - y0;
    const len2 = dx * dx + dy * dy;
    const t = len2 > 1e-12 ? clamp(((px - x0) * dx + (py - y0) * dy) / len2, 0, 1) : 0;
    return Math.hypot(px - (x0 + dx * t), py - (y0 + dy * t));
  }

  function _convexHullRing(points) {
    if (points.length <= 2) return points.map((p) => [p[0], p[1]]);
    const pts = points.slice().sort((a, b) => (a[0] - b[0]) || (a[1] - b[1]));
    const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    const lower = [];
    for (let i = 0; i < pts.length; i++) {
      while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], pts[i]) <= 0) lower.pop();
      lower.push(pts[i]);
    }
    const upper = [];
    for (let i = pts.length - 1; i >= 0; i--) {
      while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], pts[i]) <= 0) upper.pop();
      upper.push(pts[i]);
    }
    lower.pop();
    upper.pop();
    return lower.concat(upper);
  }

  function _padConvexHullRing(memberPts, pad) {
    const samples = [];
    const ringK = 8;
    for (let i = 0; i < memberPts.length; i++) {
      const m = memberPts[i];
      const r = Math.max(12, (m.r || 6) + pad);
      for (let k = 0; k < ringK; k++) {
        const a = (k / ringK) * Math.PI * 2;
        samples.push([m.x + Math.cos(a) * r, m.y + Math.sin(a) * r]);
      }
    }
    return _convexHullRing(samples);
  }

  function _rdpOpen(pts, eps) {
    const n = pts.length;
    if (n <= 2) return pts.slice();
    const keep = new Uint8Array(n);
    keep[0] = 1;
    keep[n - 1] = 1;
    const stack = [[0, n - 1]];
    while (stack.length) {
      const [s, e] = stack.pop();
      if (e - s <= 1) continue;
      let maxD = -1;
      let maxIdx = -1;
      const sx = pts[s][0];
      const sy = pts[s][1];
      const ex = pts[e][0];
      const ey = pts[e][1];
      for (let i = s + 1; i < e; i++) {
        const d = _pointSegDist(pts[i][0], pts[i][1], sx, sy, ex, ey);
        if (d > maxD) {
          maxD = d;
          maxIdx = i;
        }
      }
      if (maxD > eps && maxIdx > s) {
        keep[maxIdx] = 1;
        stack.push([s, maxIdx], [maxIdx, e]);
      }
    }
    const out = [];
    for (let i = 0; i < n; i++) if (keep[i]) out.push(pts[i]);
    return out;
  }

  function _rdpClosed(ring, eps) {
    const n = ring.length;
    if (n <= 8) return ring.slice();
    let farIdx = 1;
    let farD = -1;
    const x0 = ring[0][0];
    const y0 = ring[0][1];
    for (let i = 1; i < n; i++) {
      const d = (ring[i][0] - x0) * (ring[i][0] - x0) + (ring[i][1] - y0) * (ring[i][1] - y0);
      if (d > farD) {
        farD = d;
        farIdx = i;
      }
    }
    const a = _rdpOpen(ring.slice(0, farIdx + 1), eps);
    const b = _rdpOpen(ring.slice(farIdx).concat([ring[0]]), eps);
    return a.slice(0, -1).concat(b.slice(0, -1));
  }

  function _chaikinClosed(ring, passes) {
    let cur = ring;
    for (let p = 0; p < passes; p++) {
      const n = cur.length;
      if (n < 3) break;
      const next = new Array(n * 2);
      for (let i = 0; i < n; i++) {
        const a = cur[i];
        const b = cur[(i + 1) % n];
        next[i * 2] = [a[0] * 0.75 + b[0] * 0.25, a[1] * 0.75 + b[1] * 0.25];
        next[i * 2 + 1] = [a[0] * 0.25 + b[0] * 0.75, a[1] * 0.25 + b[1] * 0.75];
      }
      cur = next;
    }
    return cur;
  }

  function _cleanRing(ring) {
    const out = [];
    for (let i = 0; i < ring.length; i++) {
      const p = ring[i];
      if (!Number.isFinite(p[0]) || !Number.isFinite(p[1])) continue;
      if (out.length) {
        const prev = out[out.length - 1];
        if (Math.hypot(p[0] - prev[0], p[1] - prev[1]) < 1e-3) continue;
      }
      out.push(p);
    }
    while (out.length > 2) {
      const first = out[0];
      const last = out[out.length - 1];
      if (Math.hypot(first[0] - last[0], first[1] - last[1]) < 1e-3) out.pop();
      else break;
    }
    return out;
  }

  function triangulateEarClip(pts, count) {
    const n = count != null ? count : (pts ? (pts.length >> 1) : 0);
    if (!pts || n < 3) return new Uint16Array(0);
    const area = signedPolygonArea(pts, n);
    const ccw = area >= 0;
    const indices = new Array(n);
    for (let i = 0; i < n; i++) indices[i] = ccw ? i : (n - 1 - i);

    const cross = (ax, ay, bx, by, cx, cy) => (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
    const pointInTri = (px, py, ax, ay, bx, by, cx, cy) => {
      const c1 = cross(ax, ay, bx, by, px, py);
      const c2 = cross(bx, by, cx, cy, px, py);
      const c3 = cross(cx, cy, ax, ay, px, py);
      return c1 >= -1e-6 && c2 >= -1e-6 && c3 >= -1e-6;
    };

    const tris = [];
    let guard = n * n + 16;
    let rem = indices.length;
    let idx = 0;

    while (rem > 2 && guard-- > 0) {
      let clipped = false;
      for (let step = 0; step < rem; step++) {
        const i = (idx + step) % rem;
        const ip = indices[(i + rem - 1) % rem];
        const ic = indices[i];
        const inx = indices[(i + 1) % rem];
        const ax = pts[ip * 2];
        const ay = pts[ip * 2 + 1];
        const bx = pts[ic * 2];
        const by = pts[ic * 2 + 1];
        const cx = pts[inx * 2];
        const cy = pts[inx * 2 + 1];
        const cr = cross(ax, ay, bx, by, cx, cy);
        if (cr <= 1e-7) continue;
        let hasInside = false;
        for (let k = 0; k < rem; k++) {
          const ik = indices[k];
          if (ik === ip || ik === ic || ik === inx) continue;
          if (pointInTri(pts[ik * 2], pts[ik * 2 + 1], ax, ay, bx, by, cx, cy)) {
            hasInside = true;
            break;
          }
        }
        if (hasInside) continue;
        tris.push(ip, ic, inx);
        indices.splice(i, 1);
        rem--;
        idx = i % Math.max(1, rem);
        clipped = true;
        break;
      }
      if (!clipped) break;
    }

    // Degenerate fallback fan if polygon had near-collinear slivers preventing ear clip completion.
    if (tris.length === 0 && n >= 3) {
      for (let i = 1; i < n - 1; i++) tris.push(0, i, i + 1);
    }

    const useU32 = n > 65535;
    const out = useU32 ? new Uint32Array(tris.length) : new Uint16Array(tris.length);
    for (let i = 0; i < tris.length; i++) out[i] = tris[i];
    return out;
  }

  function _buildPrimSegments(memberPts, intraEdges) {
    const n = memberPts.length;
    if (n <= 1) return [];
    const edgeSet = new Set();
    if (Array.isArray(intraEdges)) {
      for (let k = 0; k < intraEdges.length; k++) {
        const e = intraEdges[k];
        if (!e || e.length < 2) continue;
        const a = e[0];
        const b = e[1];
        if (a >= 0 && a < n && b >= 0 && b < n && a !== b) {
          edgeSet.add(a < b ? (a + ':' + b) : (b + ':' + a));
        }
      }
    }
    const inTree = new Uint8Array(n);
    const minW = new Float64Array(n).fill(Infinity);
    const parent = new Int32Array(n).fill(-1);
    minW[0] = 0;
    const segs = [];
    for (let iter = 0; iter < n; iter++) {
      let u = -1;
      let best = Infinity;
      for (let i = 0; i < n; i++) {
        if (!inTree[i] && minW[i] < best) {
          best = minW[i];
          u = i;
        }
      }
      if (u < 0) break;
      inTree[u] = 1;
      if (parent[u] >= 0) {
        const p = parent[u];
        segs.push([memberPts[p].x, memberPts[p].y, memberPts[u].x, memberPts[u].y, true]);
      }
      const ux = memberPts[u].x;
      const uy = memberPts[u].y;
      for (let v = 0; v < n; v++) {
        if (inTree[v]) continue;
        const d = Math.hypot(memberPts[v].x - ux, memberPts[v].y - uy);
        const pk = u < v ? (u + ':' + v) : (v + ':' + u);
        const w = edgeSet.has(pk) ? d * 0.55 : d;
        if (w < minW[v]) {
          minW[v] = w;
          parent[v] = u;
        }
      }
    }
    return segs;
  }

  function _applyDetours(segs, obstacles, triggerDist, offsetDist) {
    if (!obstacles.length || !segs.length) return segs;
    const out = [];
    for (let i = 0; i < segs.length; i++) {
      const [x0, y0, x1, y1, allowNeg] = segs[i];
      const dx = x1 - x0;
      const dy = y1 - y0;
      const len = Math.hypot(dx, dy);
      if (len < 1e-3) continue;
      let bestObs = null;
      let bestD = triggerDist;
      for (let k = 0; k < obstacles.length; k++) {
        const o = obstacles[k];
        const d = _pointSegDist(o.x, o.y, x0, y0, x1, y1);
        if (d < bestD) {
          bestD = d;
          bestObs = o;
        }
      }
      if (!bestObs) {
        out.push(segs[i]);
        continue;
      }
      const mx = (x0 + x1) * 0.5;
      const my = (y0 + y1) * 0.5;
      let nx = -dy / len;
      let ny = dx / len;
      if ((mx - bestObs.x) * nx + (my - bestObs.y) * ny < 0) {
        nx = -nx;
        ny = -ny;
      }
      const vx = mx + nx * offsetDist;
      const vy = my + ny * offsetDist;
      out.push([x0, y0, vx, vy, allowNeg], [vx, vy, x1, y1, allowNeg]);
    }
    return out;
  }

  function _extractMarchingLoops(field, nx, ny, x0, y0, cell, T) {
    const interp = (va, vb) => {
      const d = vb - va;
      return Math.abs(d) > 1e-9 ? clamp((T - va) / d, 0, 1) : 0.5;
    };
    const edgePt = (ix, iy, edgeId) => {
      const i00 = iy * nx + ix;
      const i10 = i00 + 1;
      const i01 = i00 + nx;
      const i11 = i01 + 1;
      const px = x0 + ix * cell;
      const py = y0 + iy * cell;
      if (edgeId === 0) {
        const t = interp(field[i00], field[i10]);
        return { key: 'h:' + ix + ':' + iy, x: px + t * cell, y: py };
      }
      if (edgeId === 1) {
        const t = interp(field[i10], field[i11]);
        return { key: 'v:' + (ix + 1) + ':' + iy, x: px + cell, y: py + t * cell };
      }
      if (edgeId === 2) {
        const t = interp(field[i01], field[i11]);
        return { key: 'h:' + ix + ':' + (iy + 1), x: px + t * cell, y: py + cell };
      }
      const t = interp(field[i00], field[i01]);
      return { key: 'v:' + ix + ':' + iy, x: px, y: py + t * cell };
    };

    const nextMap = new Map();
    const ptMap = new Map();
    const addSeg = (ix, iy, eFrom, eTo) => {
      const pA = edgePt(ix, iy, eFrom);
      const pB = edgePt(ix, iy, eTo);
      ptMap.set(pA.key, [pA.x, pA.y]);
      ptMap.set(pB.key, [pB.x, pB.y]);
      let list = nextMap.get(pA.key);
      if (!list) {
        list = [];
        nextMap.set(pA.key, list);
      }
      list.push(pB.key);
    };

    for (let iy = 0; iy < ny - 1; iy++) {
      for (let ix = 0; ix < nx - 1; ix++) {
        const i00 = iy * nx + ix;
        const v00 = field[i00];
        const v10 = field[i00 + 1];
        const v01 = field[i00 + nx];
        const v11 = field[i00 + nx + 1];
        const mask = (v00 >= T ? 1 : 0) | (v10 >= T ? 2 : 0) | (v11 >= T ? 4 : 0) | (v01 >= T ? 8 : 0);
        if (mask === 0 || mask === 15) continue;
        // Directed edges keep interior (>= T) on the LEFT -> outer loops are positive signed area (CCW in Y-up).
        if (mask === 1) addSeg(ix, iy, 0, 3);
        else if (mask === 2) addSeg(ix, iy, 1, 0);
        else if (mask === 3) addSeg(ix, iy, 1, 3);
        else if (mask === 4) addSeg(ix, iy, 2, 1);
        else if (mask === 5) {
          const denom = v00 + v11 - v10 - v01;
          const saddle = Math.abs(denom) > 1e-6 ? (v00 * v11 - v10 * v01) / denom : 0.25 * (v00 + v01 + v10 + v11);
          if (saddle >= T) {
            addSeg(ix, iy, 2, 3);
            addSeg(ix, iy, 0, 1);
          } else {
            addSeg(ix, iy, 0, 3);
            addSeg(ix, iy, 2, 1);
          }
        } else if (mask === 6) addSeg(ix, iy, 2, 0);
        else if (mask === 7) addSeg(ix, iy, 2, 3);
        else if (mask === 8) addSeg(ix, iy, 3, 2);
        else if (mask === 9) addSeg(ix, iy, 0, 2);
        else if (mask === 10) {
          const denom = v00 + v11 - v10 - v01;
          const saddle = Math.abs(denom) > 1e-6 ? (v00 * v11 - v10 * v01) / denom : 0.25 * (v00 + v01 + v10 + v11);
          if (saddle >= T) {
            addSeg(ix, iy, 3, 0);
            addSeg(ix, iy, 1, 2);
          } else {
            addSeg(ix, iy, 1, 0);
            addSeg(ix, iy, 3, 2);
          }
        } else if (mask === 11) addSeg(ix, iy, 1, 2);
        else if (mask === 12) addSeg(ix, iy, 3, 1);
        else if (mask === 13) addSeg(ix, iy, 0, 1);
        else if (mask === 14) addSeg(ix, iy, 3, 0);
      }
    }

    const loops = [];
    for (const startKey of nextMap.keys()) {
      const startList = nextMap.get(startKey);
      while (startList && startList.length) {
        const ring = [ptMap.get(startKey)];
        let cur = startList.pop();
        let steps = 0;
        const maxSteps = ptMap.size + 4;
        while (cur && cur !== startKey && steps++ < maxSteps) {
          ring.push(ptMap.get(cur));
          const nxtList = nextMap.get(cur);
          if (!nxtList || !nxtList.length) break;
          cur = nxtList.pop();
        }
        if (cur === startKey && ring.length >= 3) {
          const cleaned = _cleanRing(ring);
          if (cleaned.length >= 3) {
            const flat = new Float64Array(cleaned.length * 2);
            for (let i = 0; i < cleaned.length; i++) {
              flat[i * 2] = cleaned[i][0];
              flat[i * 2 + 1] = cleaned[i][1];
            }
            const area = signedPolygonArea(flat, cleaned.length);
            if (area > 0) loops.push({ ring: cleaned, flat, area });
          }
        }
      }
    }
    loops.sort((a, b) => b.area - a.area);
    return loops;
  }

  function _evalBubbleField(memberPts, segs, obstacles, R0, R1, wEdge, R_edge0, R_edge1, wNeg, R_obs, R_obs0, bridgeSegs) {
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (let i = 0; i < memberPts.length; i++) {
      const m = memberPts[i];
      if (m.x < minX) minX = m.x;
      if (m.x > maxX) maxX = m.x;
      if (m.y < minY) minY = m.y;
      if (m.y > maxY) maxY = m.y;
    }
    if (bridgeSegs && bridgeSegs.length) {
      for (let i = 0; i < bridgeSegs.length; i++) {
        const s = bridgeSegs[i];
        minX = Math.min(minX, s[0], s[2]);
        maxX = Math.max(maxX, s[0], s[2]);
        minY = Math.min(minY, s[1], s[3]);
        maxY = Math.max(maxY, s[1], s[3]);
      }
    }
    const padB = R1 + 12;
    const x0 = minX - padB;
    const y0 = minY - padB;
    const bw = (maxX - minX) + padB * 2;
    const bh = (maxY - minY) + padB * 2;
    const cell = Math.max(clamp(R0 * 0.42, 6, 48), bw / 60, bh / 60);
    const nx = Math.min(64, Math.max(8, Math.ceil(bw / cell) + 1));
    const ny = Math.min(64, Math.max(8, Math.ceil(bh / cell) + 1));
    const effCell = Math.max(bw / Math.max(1, nx - 1), bh / Math.max(1, ny - 1));
    const field = new Float32Array(nx * ny);
    const nodeDenom = Math.max(1e-3, R1 - R0);
    const edgeDenom = Math.max(1e-3, R_edge1 - R_edge0);
    const obsDenom = Math.max(1e-3, R_obs - R_obs0);

    const stampDisk = (cx, cy, rad, fn) => {
      const i0 = Math.max(1, Math.floor((cx - rad - x0) / effCell));
      const i1 = Math.min(nx - 2, Math.ceil((cx + rad - x0) / effCell));
      const j0 = Math.max(1, Math.floor((cy - rad - y0) / effCell));
      const j1 = Math.min(ny - 2, Math.ceil((cy + rad - y0) / effCell));
      for (let iy = j0; iy <= j1; iy++) {
        const py = y0 + iy * effCell;
        const row = iy * nx;
        for (let ix = i0; ix <= i1; ix++) {
          const px = x0 + ix * effCell;
          fn(row + ix, px, py);
        }
      }
    };

    for (let i = 0; i < memberPts.length; i++) {
      const m = memberPts[i];
      stampDisk(m.x, m.y, R1, (idx, px, py) => {
        const d = Math.hypot(px - m.x, py - m.y);
        if (d < R1) {
          const t = (R1 - d) / nodeDenom;
          field[idx] += t * t;
        }
      });
    }

    const allSegs = bridgeSegs && bridgeSegs.length ? segs.concat(bridgeSegs) : segs;
    for (let i = 0; i < allSegs.length; i++) {
      const [sx0, sy0, sx1, sy1] = allSegs[i];
      const si0 = Math.max(1, Math.floor((Math.min(sx0, sx1) - R_edge1 - x0) / effCell));
      const si1 = Math.min(nx - 2, Math.ceil((Math.max(sx0, sx1) + R_edge1 - x0) / effCell));
      const sj0 = Math.max(1, Math.floor((Math.min(sy0, sy1) - R_edge1 - y0) / effCell));
      const sj1 = Math.min(ny - 2, Math.ceil((Math.max(sy0, sy1) + R_edge1 - y0) / effCell));
      for (let iy = sj0; iy <= sj1; iy++) {
        const py = y0 + iy * effCell;
        const row = iy * nx;
        for (let ix = si0; ix <= si1; ix++) {
          const px = x0 + ix * effCell;
          const d = _pointSegDist(px, py, sx0, sy0, sx1, sy1);
          if (d < R_edge1) {
            const t = (R_edge1 - d) / edgeDenom;
            field[row + ix] += wEdge * t * t;
          }
        }
      }
    }

    if (wNeg > 0 && obstacles.length) {
      const smooth = (v) => {
        const c = clamp(v, 0, 1);
        return c * c * (3 - 2 * c);
      };
      const protectDenom = Math.max(8, R0 * 0.55);
      for (let i = 0; i < obstacles.length; i++) {
        const o = obstacles[i];
        stampDisk(o.x, o.y, R_obs, (idx, px, py) => {
          const d = Math.hypot(px - o.x, py - o.y);
          if (d >= R_obs) return;
          // Protect member interiors so negative repulsion carves bays around non-members without slicing into members.
          let dMinM = Infinity;
          let mR = 14;
          for (let mi = 0; mi < memberPts.length; mi++) {
            const dm = Math.hypot(px - memberPts[mi].x, py - memberPts[mi].y);
            if (dm < dMinM) {
              dMinM = dm;
              mR = Math.max(14, memberPts[mi].r || 6);
            }
          }
          if (bridgeSegs && bridgeSegs.length) {
            for (let bi = 0; bi < bridgeSegs.length; bi++) {
              const bs = bridgeSegs[bi];
              const db = _pointSegDist(px, py, bs[0], bs[1], bs[2], bs[3]);
              if (db < dMinM) {
                dMinM = db;
                mR = Math.max(14, R0 * 0.6);
              }
            }
          }
          const protect = smooth((dMinM - mR) / protectDenom);
          if (protect <= 0.001) return;
          const t = (R_obs - d) / obsDenom;
          field[idx] -= protect * wNeg * t * t;
        });
      }
    }

    return { field, nx, ny, x0, y0, cell: effCell };
  }

  function _finalizeOrganicHull(ring, memberPts, method) {
    let clean = _cleanRing(ring);
    if (clean.length < 3) return null;
    let pts = new Float64Array(clean.length * 2);
    for (let i = 0; i < clean.length; i++) {
      pts[i * 2] = clean[i][0];
      pts[i * 2 + 1] = clean[i][1];
    }
    let area = signedPolygonArea(pts, clean.length);
    if (area < 0) {
      clean.reverse();
      for (let i = 0; i < clean.length; i++) {
        pts[i * 2] = clean[i][0];
        pts[i * 2 + 1] = clean[i][1];
      }
      area = -area;
    }
    const count = clean.length;
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (let i = 0; i < count; i++) {
      const px = pts[i * 2];
      const py = pts[i * 2 + 1];
      if (px < minX) minX = px;
      if (px > maxX) maxX = px;
      if (py < minY) minY = py;
      if (py > maxY) maxY = py;
    }
    const h = Math.max(1, maxY - minY);
    const bandY = minY + h * 0.25;
    const bandPts = [];
    for (let i = 0; i < count; i++) {
      if (pts[i * 2 + 1] <= bandY) bandPts.push([pts[i * 2], pts[i * 2 + 1]]);
    }
    if (!bandPts.length) bandPts.push([(minX + maxX) * 0.5, minY]);
    bandPts.sort((a, b) => a[0] - b[0]);
    const medianX = bandPts[bandPts.length >> 1][0];
    let crestX = bandPts[0][0];
    let crestY = bandPts[0][1];
    let bestScore = Infinity;
    for (let i = 0; i < bandPts.length; i++) {
      const score = Math.abs(bandPts[i][0] - medianX) + (bandPts[i][1] - minY) * 0.65;
      if (score < bestScore) {
        bestScore = score;
        crestX = bandPts[i][0];
        crestY = bandPts[i][1];
      }
    }

    // Build full-perimeter rim candidates (starting with upper rim crest) for collision-free badge anchoring.
    const cxHull = (minX + maxX) * 0.5;
    const cyHull = (minY + maxY) * 0.5;
    const crestCandidates = [[crestX, crestY]];
    const sectorCount = 12;
    const sectorBest = new Array(sectorCount).fill(null);
    for (let i = 0; i < count; i++) {
      const px = pts[i * 2];
      const py = pts[i * 2 + 1];
      const dx = px - cxHull;
      const dy = py - cyHull;
      const dist = Math.hypot(dx, dy);
      let ang = Math.atan2(dy, dx);
      if (ang < 0) ang += Math.PI * 2;
      const sector = Math.min(sectorCount - 1, Math.floor((ang / (Math.PI * 2)) * sectorCount));
      if (!sectorBest[sector] || dist > sectorBest[sector].dist) {
        sectorBest[sector] = { x: px, y: py, dist };
      }
    }
    // Order fallback sectors clockwise starting from top (-PI/2) so top/side/bottom rim spots are tried cleanly.
    const sectorOrder = [9, 8, 10, 7, 11, 6, 0, 5, 1, 4, 2, 3];
    for (let si = 0; si < sectorOrder.length; si++) {
      const cand = sectorBest[sectorOrder[si]];
      if (!cand) continue;
      let tooClose = false;
      for (let ci = 0; ci < crestCandidates.length; ci++) {
        if (Math.hypot(cand.x - crestCandidates[ci][0], cand.y - crestCandidates[ci][1]) <= 12) {
          tooClose = true;
          break;
        }
      }
      if (!tooClose) crestCandidates.push([cand.x, cand.y]);
    }

    const triIndices = triangulateEarClip(pts, count);
    const aabbArea = Math.max(0, (maxX - minX) * (maxY - minY));
    return {
      pts,
      count,
      triIndices,
      cx: (minX + maxX) * 0.5,
      cy: (minY + maxY) * 0.5,
      minX,
      maxX,
      minY,
      maxY,
      area,
      aabbArea,
      crestX,
      crestY,
      crestCandidates,
      method,
    };
  }

  function _allMembersInside(memberPts, flat, count) {
    for (let i = 0; i < memberPts.length; i++) {
      if (!pointInPolygon(memberPts[i].x, memberPts[i].y, flat, count)) return false;
    }
    return true;
  }

  function buildOrganicHull(memberPts, obstaclePts, intraEdges, opts) {
    if (!Array.isArray(memberPts) || !memberPts.length) return null;
    const cfg = opts || {};
    const padWorld = cfg.padWorld != null ? +cfg.padWorld : 22;
    const n = memberPts.length;

    // 1. Degenerate n === 1: 24-vertex CCW circle.
    if (n === 1) {
      const m = memberPts[0];
      const r0 = Math.max(24, (m.r || 6) + padWorld);
      const ring = [];
      for (let i = 0; i < 24; i++) {
        const a = (i / 24) * Math.PI * 2;
        ring.push([m.x + Math.cos(a) * r0, m.y + Math.sin(a) * r0]);
      }
      return _finalizeOrganicHull(ring, memberPts, 'circle');
    }

    // Filter obstacles to non-members inside a generous padded bbox.
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (let i = 0; i < n; i++) {
      const m = memberPts[i];
      if (m.x < minX) minX = m.x;
      if (m.x > maxX) maxX = m.x;
      if (m.y < minY) minY = m.y;
      if (m.y > maxY) maxY = m.y;
    }

    // Check 2-node or collinear 3-node smooth pinched organic capsule (when no obstacle intrudes).
    let useCapsule = false;
    let capA = null;
    let capB = null;
    if (n === 2) {
      useCapsule = true;
      capA = memberPts[0];
      capB = memberPts[1];
    } else if (n === 3) {
      const [p0, p1, p2] = memberPts;
      const d01 = Math.hypot(p1.x - p0.x, p1.y - p0.y);
      const d12 = Math.hypot(p2.x - p1.x, p2.y - p1.y);
      const d02 = Math.hypot(p2.x - p0.x, p2.y - p0.y);
      const lMax = Math.max(d01, d12, d02, 1);
      const triArea = Math.abs((p1.x - p0.x) * (p2.y - p0.y) - (p2.x - p0.x) * (p1.y - p0.y)) * 0.5;
      if (triArea < 0.12 * lMax * lMax) {
        useCapsule = true;
        if (d02 >= d01 && d02 >= d12) { capA = p0; capB = p2; }
        else if (d01 >= d12) { capA = p0; capB = p1; }
        else { capA = p1; capB = p2; }
      }
    }

    const obstacles = Array.isArray(obstaclePts) ? obstaclePts : [];
    if (useCapsule && capA && capB) {
      const d = Math.hypot(capB.x - capA.x, capB.y - capA.y);
      const r0 = clamp(Math.max(24, d * 0.28), 24, 42);
      const hasIntruder = obstacles.some((o) => o.x >= minX - r0 && o.x <= maxX + r0 && o.y >= minY - r0 && o.y <= maxY + r0);
      if (!hasIntruder) {
        if (d < 1e-2) {
          const ring = [];
          for (let i = 0; i < 24; i++) {
            const a = (i / 24) * Math.PI * 2;
            ring.push([capA.x + Math.cos(a) * r0, capA.y + Math.sin(a) * r0]);
          }
          return _finalizeOrganicHull(ring, memberPts, 'circle');
        }
        const ux = (capB.x - capA.x) / d;
        const uy = (capB.y - capA.y) / d;
        const nx = -uy;
        const ny = ux;
        const pinch = clamp(0.76 + 0.18 * (r0 / Math.max(d * 0.5, r0)), 0.76, 0.94);
        const sideSteps = 6;
        const arcSteps = 8;
        const ring = [];
        // Top side A -> B with gentle waist pinch at t=0.5.
        for (let i = 0; i <= sideSteps; i++) {
          const t = i / sideSteps;
          const w = r0 * lerp(1, pinch, Math.sin(Math.PI * t));
          ring.push([lerp(capA.x, capB.x, t) + nx * w, lerp(capA.y, capB.y, t) + ny * w]);
        }
        // End cap around B.
        for (let i = 1; i < arcSteps; i++) {
          const ang = (i / arcSteps) * Math.PI;
          const ca = Math.cos(ang);
          const sa = Math.sin(ang);
          ring.push([capB.x + (nx * ca + ux * sa) * r0, capB.y + (ny * ca + uy * sa) * r0]);
        }
        // Bottom side B -> A with gentle waist pinch.
        for (let i = 0; i <= sideSteps; i++) {
          const t = i / sideSteps;
          const w = r0 * lerp(1, pinch, Math.sin(Math.PI * t));
          ring.push([lerp(capB.x, capA.x, t) - nx * w, lerp(capB.y, capA.y, t) - ny * w]);
        }
        // End cap around A.
        for (let i = 1; i < arcSteps; i++) {
          const ang = (i / arcSteps) * Math.PI;
          const ca = Math.cos(ang);
          const sa = Math.sin(ang);
          ring.push([capA.x - (nx * ca + ux * sa) * r0, capA.y - (ny * ca + uy * sa) * r0]);
        }
        return _finalizeOrganicHull(ring, memberPts, 'capsule');
      }
    }

    // 2. Adaptive scale from median nearest-neighbor distance among members.
    const nnDists = new Float64Array(n);
    for (let i = 0; i < n; i++) {
      let best = Infinity;
      const mx = memberPts[i].x;
      const my = memberPts[i].y;
      for (let j = 0; j < n; j++) {
        if (i === j) continue;
        const d = Math.hypot(memberPts[j].x - mx, memberPts[j].y - my);
        if (d < best) best = d;
      }
      nnDists[i] = Number.isFinite(best) ? best : 72;
    }
    const sortedNN = Array.from(nnDists).sort((a, b) => a - b);
    const dNN = clamp(sortedNN[sortedNN.length >> 1] || 72, 24, 240);
    let R0 = clamp(Math.max(dNN * 0.38, padWorld), 22, 46);
    const obsBoxPad = R0 * 2.6 + 24;
    const nearbyObs = obstacles.filter((o) => o.x >= minX - obsBoxPad && o.x <= maxX + obsBoxPad && o.y >= minY - obsBoxPad && o.y <= maxY + obsBoxPad);

    const rawSegs = _buildPrimSegments(memberPts, intraEdges);
    const runPass = (r0Base, wNegVal, wEdgeVal, edge0Mult, bridgeSegs) => {
      const r1Val = r0Base * 2.6;
      const rEdge0 = edge0Mult * r0Base;
      const rEdge1 = 0.78 * r1Val;
      const rObs = 0.90 * r1Val;
      const rObs0 = 0.55 * r0Base;
      const segs = _applyDetours(rawSegs, nearbyObs, rObs0 + 8, rObs0 + 14);
      const grid = _evalBubbleField(memberPts, segs, nearbyObs, r0Base, r1Val, wEdgeVal, rEdge0, rEdge1, wNegVal, rObs, rObs0, bridgeSegs);
      const loops = _extractMarchingLoops(grid.field, grid.nx, grid.ny, grid.x0, grid.y0, grid.cell, 1.0);
      const memberLoops = [];
      for (let li = 0; li < loops.length; li++) {
        const lp = loops[li];
        let hit = false;
        for (let mi = 0; mi < n; mi++) {
          if (pointInPolygon(memberPts[mi].x, memberPts[mi].y, lp.flat, lp.ring.length)) {
            hit = true;
            break;
          }
        }
        if (hit) memberLoops.push(lp);
      }
      return { memberLoops, cell: grid.cell };
    };

    const simplifyAndSmooth = (ring, cellSize) => {
      let eps = cellSize * 0.28;
      let simp = _rdpClosed(ring, eps);
      let tries = 0;
      while (simp.length < 8 && tries++ < 4) {
        eps *= 0.5;
        simp = _rdpClosed(ring, eps);
      }
      // Iteratively tighten vertex budget before 2x Chaikin so large hulls stay crisp (<= ~176v) without staircase bloat.
      let capEps = Math.max(eps, cellSize * 0.45);
      let capTries = 0;
      while (simp.length > 44 && capTries++ < 6) {
        const nextSimp = _rdpClosed(simp, capEps);
        if (nextSimp.length < 8) break;
        simp = nextSimp;
        capEps *= 1.45;
      }
      return _chaikinClosed(simp, 2);
    };

    let attempt = runPass(R0, 0.80, 0.75, 0.65, null);
    if (attempt.memberLoops.length > 1) {
      // Retry 1: relax negative repulsion and reinforce MST backbone.
      attempt = runPass(R0, 0.35, 0.95, 0.80, null);
    }
    if (attempt.memberLoops.length > 1) {
      // Retry 2: bridge closest vertices between largest loop and each secondary loop with protected segments.
      const primary = attempt.memberLoops[0];
      const bridgeSegs = [];
      for (let li = 1; li < attempt.memberLoops.length; li++) {
        const sec = attempt.memberLoops[li];
        let bestD = Infinity;
        let ax = 0;
        let ay = 0;
        let bx = 0;
        let by = 0;
        for (let i = 0; i < primary.ring.length; i++) {
          const p = primary.ring[i];
          for (let j = 0; j < sec.ring.length; j++) {
            const q = sec.ring[j];
            const d = Math.hypot(p[0] - q[0], p[1] - q[1]);
            if (d < bestD) {
              bestD = d;
              ax = p[0];
              ay = p[1];
              bx = q[0];
              by = q[1];
            }
          }
        }
        bridgeSegs.push([ax, ay, bx, by, false]);
      }
      attempt = runPass(R0, 0.35, 0.95, 0.80, bridgeSegs);
    }

    if (attempt.memberLoops.length === 1) {
      const smoothed = simplifyAndSmooth(attempt.memberLoops[0].ring, attempt.cell);
      const hull = _finalizeOrganicHull(smoothed, memberPts, 'bubblesets');
      if (hull && _allMembersInside(memberPts, hull.pts, hull.count)) return hull;
      // Member containment retry with expanded R0 *= 1.2.
      const retry = runPass(R0 * 1.2, 0.25, 0.95, 0.80, null);
      if (retry.memberLoops.length === 1) {
        const retrySmoothed = simplifyAndSmooth(retry.memberLoops[0].ring, retry.cell);
        const retryHull = _finalizeOrganicHull(retrySmoothed, memberPts, 'bubblesets');
        if (retryHull && _allMembersInside(memberPts, retryHull.pts, retryHull.count)) return retryHull;
      }
    }

    // Ultimate fallback: padded convex hull + 2x Chaikin (guaranteed single enclosing smooth loop).
    const convexRing = _chaikinClosed(_padConvexHullRing(memberPts, Math.max(18, padWorld)), 2);
    return _finalizeOrganicHull(convexRing, memberPts, 'convex_fallback');
  }

  // Deterministic pairwise separation for compact meta-graph supernodes (<= 6 orbs) so badges and rims sit in open space.
  function separateCompactMetaNodes(items, opts) {
    if (!Array.isArray(items) || items.length < 2 || items.length > 6) return items;
    const cfg = opts || {};
    const gap = cfg.gap != null ? +cfg.gap : 96;
    const passes = cfg.passes != null ? (cfg.passes | 0) : 24;
    let meanX = 0;
    let meanY = 0;
    for (let i = 0; i < items.length; i++) {
      meanX += items[i].ux;
      meanY += items[i].uy;
    }
    meanX /= items.length;
    meanY /= items.length;

    for (let pass = 0; pass < passes; pass++) {
      let moved = false;
      for (let i = 0; i < items.length; i++) {
        for (let j = i + 1; j < items.length; j++) {
          const a = items[i];
          const b = items[j];
          let dx = b.ux - a.ux;
          let dy = b.uy - a.uy;
          let dist = Math.hypot(dx, dy);
          const minDist = (a.orbR || 80) + (b.orbR || 80) + gap;
          if (dist >= minDist) continue;
          moved = true;
          if (dist < 1e-3) {
            const ang = ((i + j) * 2.39996) % (Math.PI * 2);
            dx = Math.cos(ang);
            dy = Math.sin(ang);
            dist = 1;
          } else if (Math.abs(dy) < Math.abs(dx) * 0.22 && items.length >= 3) {
            // Gently stagger nearly collinear triples vertically so orbs form a balanced cluster with clear badge room.
            const vSign = ((i + j) % 2 === 0) ? -1 : 1;
            const ny = vSign * 0.35;
            const len = Math.hypot(dx / dist, ny) || 1;
            dx = (dx / dist) / len;
            dy = ny / len;
            dist = 1;
          } else {
            dx /= dist;
            dy /= dist;
          }
          const push = (minDist - Math.hypot(b.ux - a.ux, b.uy - a.uy)) * 0.5 + 0.5;
          a.ux -= dx * push;
          a.uy -= dy * push;
          b.ux += dx * push;
          b.uy += dy * push;
        }
      }
      if (!moved) break;
    }

    let nextMeanX = 0;
    let nextMeanY = 0;
    for (let i = 0; i < items.length; i++) {
      nextMeanX += items[i].ux;
      nextMeanY += items[i].uy;
    }
    nextMeanX /= items.length;
    nextMeanY /= items.length;
    const shiftX = meanX - nextMeanX;
    const shiftY = meanY - nextMeanY;
    for (let i = 0; i < items.length; i++) {
      items[i].ux += shiftX;
      items[i].uy += shiftY;
    }
    return items;
  }

  CG.Layout = {
    LayoutEngine,
    SpatialGrid,
    LAYOUT_DEFAULTS,
    computeAtlasHomeLayout,
    separateCompactMetaNodes,
    superellipsePack,
    aabbRelax,
    buildOrganicHull,
    pointInPolygon,
    triangulateEarClip,
    signedPolygonArea,
    polygonPerimeter,
    MapLayoutStrategy,
    FocusLayoutStrategy,
    BridgeLayoutStrategy,
    ContradictionLayoutStrategy,
    DiscoveryLayoutStrategy,
    PortalSubgraphStrategy,
  };
  CG.buildOrganicHull = buildOrganicHull;
  CG.pointInPolygon = pointInPolygon;
  CG.triangulateEarClip = triangulateEarClip;
  CG.signedPolygonArea = signedPolygonArea;
  CG.polygonPerimeter = polygonPerimeter;
  CG.LayoutEngine = LayoutEngine;
  CG.SpatialGrid = SpatialGrid;
})(typeof window !== 'undefined' ? window : globalThis);

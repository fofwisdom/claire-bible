/**
 * Claire Graph Engine — 2D Canvas Overlay (labels, badges, arrowheads, 2.5D plane frames).
 *
 * Draws on canvas.claire-graph-labels above the WebGPU/Canvas2D marks canvas:
 *  - 2.5D translucent isometric plane frames and z-level badges
 *  - Unit contour title badges (lowest-density quadrant), Option B ring headers,
 *    Option C 3-column headers, Contradiction/Discovery lens headers
 *  - Curved quadratic Bezier and straight-edge tangent arrowheads
 *  - Fork-inspired adaptive multi-line label wrapping with multi-slot AABB collision avoidance
 *  - Astronomy 3-scale semantic zoom LOD (allsky / constellation / starsystem)
 *  - Motion-adaptive LOD (lite during rapid pan/zoom/glide, full redraw 120ms after idle)
 *  - Curved-midpoint edge predicate labels on trail, Ring 1, active bridges, tensions, and hover
 */
(function (global) {
  'use strict';
  const CG = global.ClaireGraph = global.ClaireGraph || {};

  const clamp = CG.clamp || ((v, lo, hi) => (v < lo ? lo : v > hi ? hi : v));
  const lerp = CG.lerp || ((a, b, t) => a + (b - a) * t);
  const parseColor = CG.parseColor || (() => [0.12, 0.14, 0.16, 1]);
  const cssColor = CG.cssColor || ((c, alpha) => {
    const a = clamp(alpha == null ? (c[3] != null ? c[3] : 1) : alpha, 0, 1);
    return 'rgba(' + Math.round((c[0] || 0) * 255) + ',' + Math.round((c[1] || 0) * 255) + ',' + Math.round((c[2] || 0) * 255) + ',' + a.toFixed(3) + ')';
  });

  const DEFAULT_FONT = "D2Coding, 'Noto Sans KR', ui-monospace, SFMono-Regular, Menlo, monospace";

  // 4-tier adaptive box sizes [maxWidthPx, maxLines] tested on a 5x2 offset grid around each node.
  const LABEL_TIERS = [
    [160, 2],
    [115, 3],
    [125, 1],
    [85, 1],
  ];

  function quadBezierPoint(x0, y0, cx, cy, x1, y1, t) {
    const mt = 1 - t;
    return {
      x: mt * mt * x0 + 2 * mt * t * cx + t * t * x1,
      y: mt * mt * y0 + 2 * mt * t * cy + t * t * y1,
    };
  }

  function quadBezierTangent(x0, y0, cx, cy, x1, y1, t) {
    const mt = 1 - t;
    const dx = 2 * mt * (cx - x0) + 2 * t * (x1 - cx);
    const dy = 2 * mt * (cy - y0) + 2 * t * (y1 - cy);
    const len = Math.hypot(dx, dy) || 1;
    return { x: dx / len, y: dy / len, len };
  }

  function resolveLodTier(scale, sceneSpec) {
    if (sceneSpec && sceneSpec.lodTier) return sceneSpec.lodTier;
    if (scale < 0.35) return 'allsky';
    if (scale < 0.9) return 'constellation';
    return 'starsystem';
  }

  // Splits text into tokens preserving separators (- / : · _) for natural wrapping.
  function tokenizeForWrap(text) {
    const raw = String(text || '').trim();
    if (!raw) return [];
    const tokens = [];
    let cur = '';
    for (let i = 0; i < raw.length; i++) {
      const ch = raw[i];
      if (ch === ' ' || ch === '\t' || ch === '\n') {
        if (cur) { tokens.push(cur); cur = ''; }
        tokens.push(' ');
      } else if (ch === '-' || ch === '/' || ch === ':' || ch === '\u00B7' || ch === '_') {
        cur += ch;
        tokens.push(cur);
        cur = '';
      } else {
        cur += ch;
      }
    }
    if (cur) tokens.push(cur);
    return tokens;
  }

  function ellipsizeLine(text, maxWidth, measureFn) {
    const ellipsis = '\u2026';
    const ellW = measureFn(ellipsis);
    if (maxWidth <= ellW) return ellipsis;
    let s = String(text || '').trimEnd();
    if (measureFn(s) <= maxWidth) return s;
    let lo = 0;
    let hi = s.length;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (measureFn(s.slice(0, mid).trimEnd() + ellipsis) <= maxWidth) lo = mid;
      else hi = mid - 1;
    }
    return s.slice(0, Math.max(1, lo)).trimEnd() + ellipsis;
  }

  /**
   * Adaptive multi-line label wrapper breaking on whitespace/separators with char-level CJK fallback
   * and last-line ellipsis. Returns { lines: string[], width: number, truncated: boolean }.
   */
  function wrapLabel(text, maxWidth, maxLines, measureFn) {
    const clean = String(text || '').replace(/\s+/g, ' ').trim();
    if (!clean) return { lines: [], width: 0, truncated: false };
    const limitLines = Math.max(1, maxLines | 0);
    const fullW = measureFn(clean);
    if (fullW <= maxWidth) {
      return { lines: [clean], width: fullW, truncated: false };
    }
    if (limitLines === 1) {
      const line = ellipsizeLine(clean, maxWidth, measureFn);
      return { lines: [line], width: measureFn(line), truncated: true };
    }

    const tokens = tokenizeForWrap(clean);
    const lines = [];
    let current = '';
    let truncated = false;

    const pushLine = lineText => {
      lines.push(lineText.trim());
    };

    for (let i = 0; i < tokens.length; i++) {
      const tok = tokens[i];
      if (tok === ' ') {
        if (!current) continue;
        if (measureFn(current + ' ') <= maxWidth) current += ' ';
        continue;
      }
      const candidate = current ? current + tok : tok;
      if (measureFn(candidate) <= maxWidth) {
        current = candidate;
        continue;
      }
      // If current line already has text, close it unless this is the last line.
      if (current.trim()) {
        if (lines.length + 1 >= limitLines) {
          const rest = (current + tokens.slice(i).join('')).trim();
          pushLine(ellipsizeLine(rest, maxWidth, measureFn));
          current = '';
          truncated = true;
          break;
        }
        pushLine(current);
        current = '';
      }
      // Single token wider than maxWidth: break on character boundary (handles CJK / long IDs).
      if (measureFn(tok) > maxWidth) {
        let rem = tok;
        while (rem.length > 0) {
          if (lines.length + 1 >= limitLines) {
            const tail = rem + tokens.slice(i + 1).join('');
            pushLine(ellipsizeLine(tail, maxWidth, measureFn));
            rem = '';
            truncated = true;
            i = tokens.length;
            break;
          }
          let lo = 1;
          let hi = rem.length;
          while (lo < hi) {
            const mid = (lo + hi + 1) >> 1;
            if (measureFn(rem.slice(0, mid)) <= maxWidth) lo = mid;
            else hi = mid - 1;
          }
          const slice = rem.slice(0, Math.max(1, lo));
          rem = rem.slice(slice.length);
          if (rem.length > 0) {
            pushLine(slice);
          } else {
            current = slice;
          }
        }
      } else {
        current = tok;
      }
    }
    if (current.trim() && lines.length < limitLines) {
      pushLine(current);
    } else if (current.trim() && lines.length >= limitLines) {
      lines[limitLines - 1] = ellipsizeLine(lines[limitLines - 1] + ' ' + current.trim(), maxWidth, measureFn);
      truncated = true;
    }

    let maxW = 0;
    for (let k = 0; k < lines.length; k++) {
      const w = measureFn(lines[k]);
      if (w > maxW) maxW = w;
    }
    return { lines, width: maxW, truncated };
  }

  class Overlay {
    constructor(canvas, options) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.options = options || {};
      this._measureCache = new Map();
      this._labelRects = [];
      this._unitBadgeRects = [];
    }

    clearCache() {
      this._measureCache.clear();
    }

    _measureText(ctx, text, font) {
      const key = font + '\u0000' + text;
      let w = this._measureCache.get(key);
      if (w === undefined) {
        w = ctx.measureText(text).width;
        if (this._measureCache.size > 6000) this._measureCache.clear();
        this._measureCache.set(key, w);
      }
      return w;
    }

    draw(state) {
      const ctx = this.ctx;
      if (!ctx || !state) return;
      const W = state.W || 0;
      const H = state.H || 0;
      const dpr = state.dpr || 1;
      if (W <= 0 || H <= 0) return;

      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      const family = state.labelFont || this.options.labelFont || DEFAULT_FONT;
      const halo = state.haloColor || '#ffffff';
      const defaultFg = state.defaultFontColor || '#1f2328';
      const scale = state.scale || 1;
      const lodTier = resolveLodTier(scale, state.sceneSpec);
      const isLite = state.lodMode === 'lite' || state.lodMode === 'gliding';
      const planeTheme = state.planeTheme || { badgeBg: '#ffffff', badgeFg: defaultFg, borderColor: [0.8, 0.84, 0.88, 1] };

      const placed = this._labelRects;
      placed.length = 0;
      this._unitBadgeRects.length = 0;
      if (state.avoidRects) {
        for (let i = 0; i < state.avoidRects.length; i++) placed.push(state.avoidRects[i]);
      }

      const overlaps = (x, y, w, h, pad) => {
        const p = pad || 0;
        if (x < 2 || y < 2 || x + w > W - 2 || y + h > H - 2) return true;
        for (let i = 0; i < placed.length; i++) {
          const r = placed[i];
          if (x - p < r[0] + r[2] && x + w + p > r[0] && y - p < r[1] + r[3] && y + h + p > r[1]) return true;
        }
        return false;
      };

      // 1. 2.5D translucent isometric plane frames and z-level badges
      if (state.projectedPlanes && state.projectedPlanes.length) {
        this._draw25DPlanes(ctx, state.projectedPlanes, planeTheme, family, W, H, placed);
      }

      // 2. Contour badges & lens headers (unit hull titles, Option B ring headers, Option C columns, Tension/Discovery headers)
      this._drawContourAndLensHeaders(ctx, state, planeTheme, family, halo, W, H, placed, overlaps);

      // 3. Curved & straight edge tangent arrowheads
      if (state.renderedEdges && state.renderedEdges.length) {
        this._drawArrowheads(ctx, state.renderedEdges, isLite, state.hoveredNodeIdx, state.hoveredEdgeId);
      }

      // 4. Node labels with Astronomy 3-scale LOD + adaptive multi-line wrapping + 5x2 multi-slot AABB avoidance
      if (state.nodes && state.nodes.length) {
        this._drawNodeLabels(ctx, state, family, halo, defaultFg, lodTier, isLite, W, H, placed, overlaps);
      }

      // 5. Edge predicate labels at curve midpoint B(0.5)
      if (state.renderedEdges && state.renderedEdges.length && (!isLite || state.hoveredEdgeId != null)) {
        this._drawEdgePredicateLabels(ctx, state, family, halo, defaultFg, lodTier, isLite, placed, overlaps);
      }
    }

    _draw25DPlanes(ctx, projectedPlanes, planeTheme, family, W, H, placed) {
      const sorted = projectedPlanes.slice().sort((a, b) => a.z - b.z);
      for (let i = 0; i < sorted.length; i++) {
        const pl = sorted[i];
        const c = pl.corners;
        if (!c || c.length < 4) continue;
        ctx.save();
        ctx.beginPath();
        for (let q = 0; q < 4; q++) {
          const prev = c[(q + 3) % 4];
          const cur = c[q];
          const next = c[(q + 1) % 4];
          const vx0 = prev.x - cur.x;
          const vy0 = prev.y - cur.y;
          const d0 = Math.hypot(vx0, vy0) || 1;
          const vx1 = next.x - cur.x;
          const vy1 = next.y - cur.y;
          const d1 = Math.hypot(vx1, vy1) || 1;
          const rad = Math.min(12, d0 * 0.25, d1 * 0.25);
          const sx0 = cur.x + (vx0 / d0) * rad;
          const sy0 = cur.y + (vy0 / d0) * rad;
          const sx1 = cur.x + (vx1 / d1) * rad;
          const sy1 = cur.y + (vy1 / d1) * rad;
          if (q === 0) ctx.moveTo(sx0, sy0);
          else ctx.lineTo(sx0, sy0);
          ctx.quadraticCurveTo(cur.x, cur.y, sx1, sy1);
        }
        ctx.closePath();
        const accent = pl.accentColor || [0.04, 0.41, 0.85, 1];
        ctx.fillStyle = cssColor(accent, pl.focused ? 0.11 : 0.06);
        ctx.fill();

        const zStr = pl.z > 0 ? '+' + pl.z : String(pl.z);
        const tag = (pl.themeLabel ? pl.themeLabel + ' \u00B7 ' : '') + (pl.worldview || 'layer') + ' (z=' + zStr + ')';
        const font = '600 10.5px ' + family;
        ctx.font = font;
        const tw = this._measureText(ctx, tag, font);
        const bw = tw + 10;
        const bh = 18;
        const onScreen = c[1].x > 4 && c[0].x < W - 4 && c[2].y > 4 && c[0].y < H - 4;
        const isLower = pl.z < 0;
        const rawBx = (isLower ? c[3].x : c[0].x) + 8;
        const rawBy = isLower ? c[3].y - bh - 8 : c[0].y + 8;
        const maxBx = Math.max(8, Math.min((isLower ? c[2].x : c[1].x) - bw - 8, W - bw - 8));
        const maxBy = Math.max(8, Math.min(c[3].y - bh - 8, H - bh - 8));
        const bx = clamp(rawBx, 8, maxBx);
        const by = clamp(rawBy, 8, maxBy);
        if (onScreen && bx + bw > 4 && bx < W - 4 && by + bh > 4 && by < H - 4) {
          ctx.globalAlpha = pl.focused ? 0.92 : 0.78;
          ctx.fillStyle = planeTheme.badgeBg || '#ffffff';
          ctx.beginPath();
          if (ctx.roundRect) ctx.roundRect(bx, by, bw, bh, 4);
          else ctx.rect(bx, by, bw, bh);
          ctx.fill();
          ctx.strokeStyle = cssColor(accent, 0.45);
          ctx.lineWidth = 1;
          ctx.stroke();
          ctx.fillStyle = cssColor(accent, 1);
          ctx.textBaseline = 'middle';
          ctx.fillText(tag, bx + 5, by + bh / 2);
          placed.push([bx, by, bw, bh]);
        }
        ctx.restore();
      }
    }

    _pickUnitBadgePosition(contour, nodes, bw, bh, W, H) {
      // Pick the lowest-density quadrant of the unit hull for uncluttered title placement.
      const cx = contour.cx;
      const cy = contour.cy;
      const hw = contour.halfW;
      const hh = contour.halfH;
      const counts = [0, 0, 0, 0]; // TL, TR, BL, BR
      if (nodes && nodes.length) {
        const minX = cx - hw;
        const maxX = cx + hw;
        const minY = cy - hh;
        const maxY = cy + hh;
        for (let i = 0; i < nodes.length; i++) {
          const nd = nodes[i];
          if (!nd || !nd.visible) continue;
          if (nd.sx < minX || nd.sx > maxX || nd.sy < minY || nd.sy > maxY) continue;
          const q = (nd.sy >= cy ? 2 : 0) + (nd.sx >= cx ? 1 : 0);
          counts[q]++;
        }
      }
      const candidates = [
        [cx - hw + 8, cy - hh + 8, counts[0]],
        [cx + hw - bw - 8, cy - hh + 8, counts[1]],
        [cx - hw + 8, cy + hh - bh - 8, counts[2]],
        [cx + hw - bw - 8, cy + hh - bh - 8, counts[3]],
      ];
      candidates.sort((a, b) => a[2] - b[2]);
      const chosen = candidates[0];
      return {
        x: clamp(chosen[0], 6, Math.max(6, W - bw - 6)),
        y: clamp(chosen[1], 6, Math.max(6, H - bh - 6)),
      };
    }

    _drawPillBadge(ctx, text, x, y, font, bg, fg, borderCol, alpha) {
      ctx.save();
      ctx.font = font;
      const tw = this._measureText(ctx, text, font);
      const bw = tw + 14;
      const bh = 22;
      ctx.globalAlpha = alpha != null ? alpha : 0.9;
      ctx.fillStyle = bg;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(x, y, bw, bh, 6);
      else ctx.rect(x, y, bw, bh);
      ctx.fill();
      if (borderCol) {
        ctx.strokeStyle = borderCol;
        ctx.lineWidth = 1;
        ctx.stroke();
      }
      ctx.fillStyle = fg;
      ctx.textBaseline = 'middle';
      ctx.fillText(text, x + 7, y + bh / 2);
      ctx.restore();
      return { bw, bh };
    }

    _drawContourAndLensHeaders(ctx, state, planeTheme, family, halo, W, H, placed, overlaps) {
      const contours = state.resolvedContours || [];
      const bg = planeTheme.badgeBg || halo || '#ffffff';
      const fg = planeTheme.badgeFg || state.defaultFontColor || '#1f2328';
      const borderFallback = cssColor(planeTheme.borderColor || [0.6, 0.64, 0.69, 1], 0.55);
      const renderedContourIds = new Set();
      const knownContourIds = new Set();

      const supernodeCircles = [];
      for (let i = 0; i < contours.length; i++) {
        const sc = contours[i];
        if (sc && sc.kind === 'unit_supernode') {
          supernodeCircles.push({ idx: i, cx: sc.cx, cy: sc.cy, r: Math.max(sc.halfW || 0, sc.halfH || 0) });
        }
      }
      const visibleNodeCircles = [];
      if (state.nodes && state.nodes.length) {
        for (let i = 0; i < state.nodes.length; i++) {
          const nd = state.nodes[i];
          if (!nd || !nd.visible || nd.alpha < 0.12 || nd.isSupernodeAnchor) continue;
          if (nd.sx < -40 || nd.sx > W + 40 || nd.sy < -20 || nd.sy > H + 20) continue;
          visibleNodeCircles.push(nd);
        }
      }
      const rectHitsCircle = (x, y, w, h, ccx, ccy, cr, pad) => {
        const r = cr + (pad || 0);
        const nearX = clamp(ccx, x, x + w);
        const nearY = clamp(ccy, y, y + h);
        return Math.hypot(ccx - nearX, ccy - nearY) < r;
      };
      const hitsOtherSupernode = (x, y, w, h, selfIdx, pad) => {
        for (let k = 0; k < supernodeCircles.length; k++) {
          const orb = supernodeCircles[k];
          if (orb.idx === selfIdx) continue;
          if (rectHitsCircle(x, y, w, h, orb.cx, orb.cy, orb.r, pad)) return true;
        }
        return false;
      };
      const hitsVisibleNode = (x, y, w, h, pad) => {
        for (let k = 0; k < visibleNodeCircles.length; k++) {
          const nd = visibleNodeCircles[k];
          if (rectHitsCircle(x, y, w, h, nd.sx, nd.sy, nd.sr || 4, pad)) return true;
        }
        return false;
      };
      const rectClipped = (x, y, w, h) => (x < 6 || y < 6 || x + w > W - 6 || y + h > H - 6);
      const pickBestRimSpot = (candidates, bw, bh, selfContourIdx, allowFallback, selfOrb) => {
        let bestSoft = null;
        let bestAny = null;
        for (let ci = 0; ci < candidates.length; ci++) {
          const cand = candidates[ci];
          const cxCand = clamp(cand.x, 8, Math.max(8, W - bw - 8));
          const cyCand = clamp(cand.y, 8, Math.max(8, H - bh - 8));
          const hitPlaced = overlaps(cxCand, cyCand, bw, bh, 4);
          const hitOrb = hitsOtherSupernode(cxCand, cyCand, bw, bh, selfContourIdx, 6);
          const hitSelf = selfOrb ? rectHitsCircle(cxCand, cyCand, bw, bh, selfOrb.cx, selfOrb.cy, selfOrb.r, 2) : false;
          const hitNode = hitsVisibleNode(cxCand, cyCand, bw, bh, 8);
          if (!hitPlaced && !hitOrb && !hitSelf && !hitNode) return { x: cxCand, y: cyCand };
          if (!hitPlaced && !hitOrb && !hitSelf && !bestSoft) bestSoft = { x: cxCand, y: cyCand };
          if (allowFallback) {
            const score = (hitPlaced ? 100 : 0) + (hitOrb ? 60 : 0) + (hitSelf ? 50 : 0) + (hitNode ? 20 : 0) + (rectClipped(cand.x, cand.y, bw, bh) ? 10 : 0) + ci * 0.01;
            if (!bestAny || score < bestAny.score) bestAny = { x: cxCand, y: cyCand, score };
          }
        }
        if (bestSoft) return bestSoft;
        return bestAny ? { x: bestAny.x, y: bestAny.y } : null;
      };

      for (let i = 0; i < contours.length; i++) {
        const c = contours[i];
        if (c && c.id) knownContourIds.add(c.id);
        const isHoverUnit = state.hoverUnitId != null && c && c.unitId != null && Number(c.unitId) === Number(state.hoverUnitId);
        if (c && c.hoverOnly && !isHoverUnit) continue;
        const badge = c.badge;
        const label = typeof badge === 'string' ? badge : (badge && (badge.title || badge.label || badge.text));
        if (!label) continue;
        const cMinX = c.minX != null ? c.minX : (c.cx - c.halfW);
        const cMaxX = c.maxX != null ? c.maxX : (c.cx + c.halfW);
        const cMinY = c.minY != null ? c.minY : (c.cy - c.halfH);
        const cMaxY = c.maxY != null ? c.maxY : (c.cy + c.halfH);
        if (cMaxX < 0 || cMinX > W || cMaxY < 0 || cMinY > H) continue;
        if (c.id) renderedContourIds.add(c.id);

        const kind = c.kind || 'unit_hull';
        const sub = typeof badge === 'object' && badge ? (badge.subtext || badge.subtitle || badge.sublabel || '') : '';
        const text = sub ? label + ' \u00B7 ' + sub : String(label);
        const fontSize = kind === 'ring_guide' ? 11.5 : 12;
        const font = '600 ' + fontSize + 'px ' + family;
        ctx.font = font;
        let displayText = text;
        let tw = this._measureText(ctx, displayText, font);
        let bw = tw + 14;
        const bh = 22;

        let bx;
        let by;
        let placedByCandidate = false;
        const isTopPriority = Boolean((isHoverUnit && kind === 'unit_hull') || (badge && badge.priority >= 90 && i === 0));
        if (kind === 'unit_supernode') {
          const dots = badge && Array.isArray(badge.previewDots) ? badge.previewDots : [];
          const pEdges = badge && Array.isArray(badge.previewEdges) ? badge.previewEdges : [];
          if (dots.length && c.halfW >= 26) {
            ctx.save();
            const hasNormCoords = dots[0] && dots[0].nx != null && dots[0].ny != null;
            if (hasNormCoords) {
              const starXY = dots.map(d => [c.cx + d.nx * c.halfW, c.cy + d.ny * c.halfW]);
              // MST constellation edges (zero wheel spokes; neutral ink opacity).
              const strokeCol = c.strokeRgba && c.strokeRgba[3] > 0.05 ? c.strokeRgba : [0.45, 0.49, 0.54, 1];
              for (let ei = 0; ei < pEdges.length; ei++) {
                const pe = pEdges[ei];
                const a = starXY[pe[0]];
                const b = starXY[pe[1]];
                if (!a || !b) continue;
                const isRealEdge = Boolean(pe[2]);
                ctx.strokeStyle = cssColor(strokeCol, isRealEdge ? 0.34 : 0.18);
                ctx.lineWidth = isRealEdge ? 1.1 : 0.85;
                ctx.beginPath();
                ctx.moveTo(a[0], a[1]);
                ctx.lineTo(b[0], b[1]);
                ctx.stroke();
              }
              // Crisp star dots colored strictly by entity type (HD12).
              for (let di = 0; di < dots.length; di++) {
                const d = dots[di];
                const pt = starXY[di];
                ctx.fillStyle = cssColor(d.colorRgba || [0.5, 0.5, 0.5, 1], d.isAnchor ? 0.94 : 0.82);
                ctx.beginPath();
                ctx.arc(pt[0], pt[1], d.isAnchor ? 3.2 : 2.4, 0, Math.PI * 2);
                ctx.fill();
              }
            } else {
              for (let di = 0; di < dots.length; di++) {
                const d = dots[di];
                const dx = Math.cos(d.ang || 0) * (c.halfW * (d.rFrac || 0.58));
                const dy = Math.sin(d.ang || 0) * (c.halfW * (d.rFrac || 0.58));
                ctx.fillStyle = cssColor(d.colorRgba || [0.5, 0.5, 0.5, 1], 0.78);
                ctx.beginPath();
                ctx.arc(c.cx + dx, c.cy + dy, 2.4, 0, Math.PI * 2);
                ctx.fill();
              }
            }
            ctx.restore();
          }
          const maxBadgeW = Math.max(180, c.halfW * 2.8);
          if (bw > maxBadgeW) {
            displayText = ellipsizeLine(text, Math.max(48, maxBadgeW - 14), s => this._measureText(ctx, s, font));
            tw = this._measureText(ctx, displayText, font);
            bw = tw + 14;
          }
          // Test candidate perimeter angles around the orb rim, preferring outward angles away from neighboring supernodes.
          let neighCount = 0;
          let neighCx = 0;
          let neighCy = 0;
          for (let oi = 0; oi < supernodeCircles.length; oi++) {
            if (supernodeCircles[oi].idx === i) continue;
            neighCx += supernodeCircles[oi].cx;
            neighCy += supernodeCircles[oi].cy;
            neighCount++;
          }
          const hasOutward = neighCount > 0;
          const outAng = hasOutward ? Math.atan2(c.cy - neighCy / neighCount, c.cx - neighCx / neighCount) : Math.PI * 0.5;
          const rimR = Math.max(c.halfW, c.halfH) + 8;
          const angleDefs = [];
          const stepCount = 12;
          for (let ai = 0; ai < stepCount; ai++) {
            const ang = (ai / stepCount) * Math.PI * 2;
            const cosA = Math.cos(ang);
            const sinA = Math.sin(ang);
            const diffOut = hasOutward ? Math.abs(Math.atan2(Math.sin(ang - outAng), Math.cos(ang - outAng))) : 0;
            // Favor bottom/top horizontal placements when outward clearance ties.
            const axisBias = (Math.abs(sinA) > 0.85 ? (sinA > 0 ? 0 : 0.25) : 0.9 + Math.abs(cosA) * 0.35);
            angleDefs.push({ ang, cosA, sinA, rank: axisBias + diffOut * 0.55 });
          }
          angleDefs.sort((a, b) => a.rank - b.rank);
          const orbCandidates = [];
          for (let ai = 0; ai < angleDefs.length; ai++) {
            const { cosA, sinA } = angleDefs[ai];
            const anchorX = c.cx + cosA * rimR;
            const anchorY = c.cy + sinA * rimR;
            orbCandidates.push({
              x: anchorX + (clamp(cosA * 1.45, -1, 1) * 0.5 - 0.5) * bw,
              y: anchorY + (clamp(sinA * 1.45, -1, 1) * 0.5 - 0.5) * bh,
            });
          }
          const chosenOrbSpot = pickBestRimSpot(orbCandidates, bw, bh, i, isTopPriority, { cx: c.cx, cy: c.cy, r: Math.max(c.halfW, c.halfH) });
          if (!chosenOrbSpot) continue;
          bx = chosenOrbSpot.x;
          by = chosenOrbSpot.y;
          placedByCandidate = true;
        } else if (kind === 'ring_guide') {
          bx = clamp(c.cx - bw / 2, 8, Math.max(8, W - bw - 8));
          by = clamp(c.cy - c.halfH - bh / 2, 8, Math.max(8, H - bh - 8));
        } else if (kind === 'bridge_column' || kind === 'tension_cluster' || kind === 'focus_backdrop') {
          const maxBadgeW = Math.max(140, Math.min(260, c.halfW * 2.1));
          if (bw > maxBadgeW) {
            displayText = ellipsizeLine(text, Math.max(40, maxBadgeW - 14), s => this._measureText(ctx, s, font));
            tw = this._measureText(ctx, displayText, font);
            bw = tw + 14;
          }
          if (c.crestX != null && c.pts && kind === 'tension_cluster') {
            const cands = Array.isArray(c.crestCandidates) && c.crestCandidates.length ? c.crestCandidates : [[c.crestX, c.crestY]];
            for (let ci = 0; ci < cands.length; ci++) {
              const cxCand = clamp(cands[ci][0] - bw / 2, 8, Math.max(8, W - bw - 8));
              const cyCand = clamp(cands[ci][1] - bh * 0.55, 8, Math.max(8, H - bh - 8));
              if (isTopPriority || !overlaps(cxCand, cyCand, bw, bh, 4)) {
                bx = cxCand;
                by = cyCand;
                placedByCandidate = true;
                break;
              }
            }
            if (!placedByCandidate) continue;
          } else {
            bx = clamp(c.cx - bw / 2, 8, Math.max(8, W - bw - 8));
            by = clamp(c.cy - c.halfH + 8, 8, Math.max(8, H - bh - 8));
          }
        } else {
          // unit_hull / discovery_triad: skip tiny off-scale hulls (< 56px screen width) unless active; place badge straddling organic rim crest.
          const isUnitActive = Boolean(badge && badge.priority >= 85);
          if (!isUnitActive && c.halfW * 2 < 56) continue;
          const isDiscovery = Boolean(badge && badge.kind === 'discovery_triad');
          const maxBadgeW = isDiscovery ? Math.max(140, Math.min(260, c.halfW * 2.1)) : Math.max(120, c.halfW * 1.9);
          if (bw > maxBadgeW) {
            displayText = ellipsizeLine(text, Math.max(40, maxBadgeW - 14), s => this._measureText(ctx, s, font));
            tw = this._measureText(ctx, displayText, font);
            bw = tw + 14;
          }
          if (c.crestX != null && c.pts) {
            const rawCands = Array.isArray(c.crestCandidates) && c.crestCandidates.length ? c.crestCandidates : [[c.crestX, c.crestY]];
            const rimCands = [];
            for (let ci = 0; ci < rawCands.length; ci++) {
              const px = rawCands[ci][0];
              const py = rawCands[ci][1];
              const vx = px - c.cx;
              const vy = py - c.cy;
              const vlen = Math.hypot(vx, vy) || 1;
              const nx = vx / vlen;
              const ny = vy / vlen;
              const ox = px + nx * 6;
              const oy = py + ny * 6;
              rimCands.push({
                x: ox + (nx * 0.35 - 0.5) * bw,
                y: oy + (ny * 0.35 - 0.5) * bh,
              });
            }
            const chosenHullSpot = pickBestRimSpot(rimCands, bw, bh, i, isTopPriority);
            if (!chosenHullSpot) continue;
            bx = chosenHullSpot.x;
            by = chosenHullSpot.y;
            placedByCandidate = true;
          } else {
            bx = clamp(c.cx - bw / 2, 8, Math.max(8, W - bw - 8));
            by = clamp(c.cy - c.halfH - bh * 0.45, 8, Math.max(8, H - bh - 8));
          }
        }

        const isDiscoveryBadge = Boolean(badge && badge.kind === 'discovery_triad');
        if (!placedByCandidate && (kind === 'unit_hull' || kind === 'unit_supernode' || kind === 'tension_cluster' || isDiscoveryBadge) && !isTopPriority && overlaps(bx, by, bw, bh, 4)) continue;
        const strokeBorder = c.strokeRgba && c.strokeRgba[3] > 0.05 ? cssColor(c.strokeRgba, Math.min(0.95, c.strokeRgba[3] + (isHoverUnit ? 0.35 : 0.25))) : borderFallback;
        const alpha = isHoverUnit && kind === 'unit_hull' ? 0.96 : (badge && badge.alpha != null ? badge.alpha : (kind === 'ring_guide' ? 0.85 : 0.92));
        this._drawPillBadge(ctx, displayText, bx, by, font, bg, fg, strokeBorder, alpha);
        placed.push([bx, by, bw, bh]);
        if ((kind === 'unit_hull' || kind === 'unit_supernode') && c.unitId != null) {
          this._unitBadgeRects.push({ x: bx, y: by, w: bw, h: bh, unitId: c.unitId, contourId: c.id, kind });
        }
      }

      // Explicit sceneSpec.badges (skip any already anchored on a rendered contour via contourId)
      const badges = (state.sceneSpec && state.sceneSpec.badges) || [];
      for (let i = 0; i < badges.length; i++) {
        const b = badges[i];
        if (!b) continue;
        if (b.contourId && (renderedContourIds.has(b.contourId) || knownContourIds.has(b.contourId))) continue;
        const label = b.title || b.label || b.text || '';
        if (!label) continue;
        const sub = b.subtext || b.subtitle || b.sublabel || '';
        const text = sub ? label + ' \u00B7 ' + sub : String(label);
        const font = '600 12px ' + family;
        ctx.font = font;
        const tw = this._measureText(ctx, text, font);
        const bw = tw + 14;
        const bh = 22;

        let sx;
        let sy;
        if (b.space === 'world' && state.projectFn) {
          const pr = state.projectFn(b.wx != null ? b.wx : (b.x || 0), b.wy != null ? b.wy : (b.y || 0), b.wz || 0);
          sx = pr.x;
          sy = pr.y;
        } else {
          sx = b.sx != null ? b.sx : (b.x != null ? b.x : W * 0.5);
          sy = b.sy != null ? b.sy : (b.y != null ? b.y : 14);
        }
        const align = b.align || 'center';
        const bx = clamp(align === 'left' ? sx : align === 'right' ? sx - bw : sx - bw / 2, 8, Math.max(8, W - bw - 8));
        const by = clamp(sy - bh / 2, 8, Math.max(8, H - bh - 8));
        if (b.avoidOverlap && overlaps(bx, by, bw, bh, 2)) continue;
        this._drawPillBadge(ctx, text, bx, by, font, bg, fg, borderFallback, b.alpha != null ? b.alpha : 0.9);
        placed.push([bx, by, bw, bh]);
      }
    }

    _drawArrowheads(ctx, renderedEdges, isLite, hoveredNodeIdx, hoveredEdgeId) {
      for (let i = 0; i < renderedEdges.length; i++) {
        const e = renderedEdges[i];
        if (!e.arrow || e.alpha < 0.35) continue;
        const isPriority = e.id === hoveredEdgeId || e.fromIdx === hoveredNodeIdx || e.toIdx === hoveredNodeIdx || e.pass > 0;
        if (isLite && !isPriority) continue;

        const dx = e.x1 - e.x0;
        const dy = e.y1 - e.y0;
        const chord = Math.hypot(dx, dy);
        const targetR = e.targetR || 4;
        if (chord < targetR + 14) continue;

        let tipX;
        let tipY;
        let ux;
        let uy;
        const backoff = targetR + 2.5;
        if (e.isCurved) {
          const approxLen = Math.hypot(e.cx - e.x0, e.cy - e.y0) + Math.hypot(e.x1 - e.cx, e.y1 - e.cy);
          const tTip = clamp(1 - backoff / Math.max(approxLen, 1), 0.55, 0.985);
          const pt = quadBezierPoint(e.x0, e.y0, e.cx, e.cy, e.x1, e.y1, tTip);
          const tan = quadBezierTangent(e.x0, e.y0, e.cx, e.cy, e.x1, e.y1, tTip);
          tipX = pt.x;
          tipY = pt.y;
          ux = tan.x;
          uy = tan.y;
        } else {
          ux = dx / chord;
          uy = dy / chord;
          tipX = e.x1 - ux * backoff;
          tipY = e.y1 - uy * backoff;
        }

        const size = e.width >= 2 ? 7 : 6;
        const halfBase = size * 0.5;
        ctx.fillStyle = cssColor(e.arrowColor || e.c1, Math.min(1, e.alpha));
        ctx.beginPath();
        ctx.moveTo(tipX, tipY);
        ctx.lineTo(tipX - ux * size - uy * halfBase, tipY - uy * size + ux * halfBase);
        ctx.lineTo(tipX - ux * size + uy * halfBase, tipY - uy * size - ux * halfBase);
        ctx.closePath();
        ctx.fill();
      }
    }

    _drawNodeLabels(ctx, state, family, halo, defaultFg, lodTier, isLite, W, H, placed, overlaps) {
      const nodes = state.nodes;
      const focusAmount = state.focusAmount || 0;
      const hoverLabelScale = state.hoverLabelScale || 1.7;
      const maxLabelsOpt = state.maxLabels || 180;
      const labelZoom = state.labelZoom != null ? +state.labelZoom : 0.8;
      const maxChars = state.labelMaxChars != null ? +state.labelMaxChars : 28;
      const detail = (state.scale || 1) >= labelZoom;

      const cands = [];
      for (let i = 0; i < nodes.length; i++) {
        const nd = nodes[i];
        if (!nd || !nd.visible || nd.alpha < 0.08 || !nd.label) continue;
        if (nd.sx < -40 || nd.sx > W + 40 || nd.sy < -20 || nd.sy > H + 20) continue;

        const isHover = !!nd.isHovered;
        const isSelected = !!nd.isSelected;
        const isTrail = (nd.trailIndex || 0) > 0;
        const isAnchor = !!nd.isAnchor;
        const isHub = !!nd.isHub;
        const isLit = !!nd.isLit;
        const isRemoteAnchor = !!nd.isRemoteAnchor;
        const isNearHover = !!nd.isNearHover;
        const basePri = nd.labelPriority != null ? +nd.labelPriority : (nd.degree || 0) * 10;

        // 00d13be9 scale < 0.8 gate: hub / selected / hovered / remoteAnchor / nearHover / trail / anchor / lit only.
        if (!detail && !isHover && !isSelected && !isTrail && !isAnchor && !isHub && !isLit && !isRemoteAnchor && !isNearHover) continue;
        if (isLite && !isHover && !isSelected && !isTrail && !isAnchor && !isHub && !isLit && !isRemoteAnchor && !isNearHover) continue;

        let pri = basePri;
        if (isRemoteAnchor) pri += 5e5;
        if (isHub) pri += 1e6;
        if (isNearHover) pri += 5e6;
        if (isLit) pri += 1e7;
        if (isTrail) pri += 4e7;
        if (isAnchor) pri += 6e7;
        if (isSelected) pri += 1e8;
        if (isHover) pri += 1e9;
        cands.push([pri, nd]);
      }

      cands.sort((a, b) => b[0] - a[0]);

      const maxLabels = isLite ? Math.min(24, maxLabelsOpt) : Math.min(maxLabelsOpt, Math.max(24, Math.round((W * H) / 6500)));

      // Node-circle collision boxes so labels never overlap node dots (except hovered node).
      const nodeCircles = [];
      for (let i = 0; i < nodes.length; i++) {
        const nd = nodes[i];
        if (!nd || !nd.visible || nd.alpha < 0.15) continue;
        if (nd.sx < -20 || nd.sx > W + 20 || nd.sy < -20 || nd.sy > H + 20) continue;
        nodeCircles.push(nd);
      }

      const hitsNodeCircle = (x, y, w, h, selfIdx) => {
        for (let k = 0; k < nodeCircles.length; k++) {
          const other = nodeCircles[k];
          if (other.idx === selfIdx) continue;
          const rad = other.sr + 2;
          if (other.sx + rad > x && other.sx - rad < x + w && other.sy + rad > y && other.sy - rad < y + h) {
            return true;
          }
        }
        return false;
      };

      ctx.textBaseline = 'middle';
      ctx.lineJoin = 'round';

      let drawn = 0;
      for (let ci = 0; ci < cands.length; ci++) {
        if (drawn >= maxLabels) break;
        const nd = cands[ci][1];
        const isHover = !!nd.isHovered;
        const isSelected = !!nd.isSelected;
        const isTrail = (nd.trailIndex || 0) > 0;
        const isHub = !!nd.isHub;

        // 00d13be9 single-line label sizing: 10 - 13.5 px (+0.5 for hub), scaled smoothly on hover.
        const fs = nd.labelFontSize != null ? +nd.labelFontSize : 12;
        const basePx = clamp(10 + (fs - 11) * 0.45, 10, 13.5) + (isHub ? 0.5 : 0);
        const px = basePx * (isHover ? lerp(1, hoverLabelScale, Math.max(focusAmount, 0.5)) : 1);
        const font = (isSelected ? '600 ' : '400 ') + px.toFixed(1) + 'px ' + family;
        ctx.font = font;

        let text = String(nd.label);
        if (maxChars > 0 && !isHover && !isSelected && text.length > maxChars) {
          text = text.slice(0, maxChars - 1).trimEnd() + '\u2026';
        }
        const tw = this._measureText(ctx, text, font);
        const bw = tw + 4;
        const bh = px + 4;
        const r = nd.sr;
        const sx = nd.sx;
        const sy = nd.sy;

        // Strict 4-cardinal AABB + node-circle collision test; skip on collision except hovered node.
        const spots = [
          [sx + r + 4, sy - bh / 2],
          [sx - r - 4 - bw, sy - bh / 2],
          [sx - bw / 2, sy - r - 3 - bh],
          [sx - bw / 2, sy + r + 3],
        ];
        let spot = null;
        for (let si = 0; si < spots.length; si++) {
          const s = spots[si];
          if (overlaps(s[0], s[1], bw, bh, 0)) continue;
          if (!isHover && hitsNodeCircle(s[0], s[1], bw, bh, nd.idx)) continue;
          spot = s;
          break;
        }
        if (!spot) {
          if (!isHover) continue;
          spot = [
            clamp(spots[0][0], 4, Math.max(4, W - bw - 4)),
            clamp(spots[0][1], 4, Math.max(4, H - bh - 4)),
          ];
        }

        placed.push([spot[0], spot[1], bw, bh]);
        drawn++;

        const fc = nd.fontColor ? parseColor(nd.fontColor) : parseColor(defaultFg);
        const a = clamp(nd.alpha * (nd.alpha < 0.5 ? 0.8 : 1), 0, 1);
        const tx = spot[0] + 2;
        const ty = spot[1] + bh / 2;
        ctx.lineWidth = 3;
        ctx.strokeStyle = halo;
        ctx.globalAlpha = a;
        ctx.strokeText(text, tx, ty);
        ctx.fillStyle = cssColor(fc, 1);
        ctx.fillText(text, tx, ty);
        ctx.globalAlpha = 1;

        if (isTrail) {
          this._drawTrailBadge(ctx, nd.trailIndex, sx - r - 2, sy - r - 2, family, defaultFg, halo);
        }
      }

      for (let i = 0; i < nodes.length; i++) {
        const nd = nodes[i];
        if (!nd || !nd.visible || !(nd.trailIndex > 0) || nd.label) continue;
        this._drawTrailBadge(ctx, nd.trailIndex, nd.sx - nd.sr - 2, nd.sy - nd.sr - 2, family, defaultFg, halo);
      }
    }

    _drawTrailBadge(ctx, stepNum, x, y, family, fg, bg) {
      const text = String(stepNum);
      const font = '700 10px ' + family;
      ctx.save();
      ctx.font = font;
      const r = 8;
      ctx.fillStyle = fg;
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = bg;
      ctx.lineWidth = 1.5;
      ctx.stroke();
      ctx.fillStyle = bg;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(text, x, y + 0.5);
      ctx.restore();
    }

    _drawEdgePredicateLabels(ctx, state, family, halo, defaultFg, lodTier, isLite, placed, overlaps) {
      const renderedEdges = state.renderedEdges;
      const hoveredEdgeId = state.hoveredEdgeId;
      const maxEdgeLabels = isLite ? 8 : (lodTier === 'allsky' ? 24 : 90);
      let drawn = 0;

      ctx.textBaseline = 'middle';
      ctx.lineJoin = 'round';

      for (let i = 0; i < renderedEdges.length; i++) {
        if (drawn >= maxEdgeLabels) break;
        const e = renderedEdges[i];
        const isHoveredEdge = hoveredEdgeId != null && e.id === hoveredEdgeId;
        const text = e.predicateLabel || (isHoveredEdge ? e.label : '');
        if (!text) continue;
        if (isLite && !isHoveredEdge) continue;

        const mid = e.isCurved
          ? quadBezierPoint(e.x0, e.y0, e.cx, e.cy, e.x1, e.y1, 0.5)
          : { x: (e.x0 + e.x1) * 0.5, y: (e.y0 + e.y1) * 0.5 };
        const px = isHoveredEdge ? 12 : 11;
        const font = (isHoveredEdge || e.isContradiction ? '600 ' : '400 ') + px + 'px ' + family;
        ctx.font = font;
        const measureFn = s => this._measureText(ctx, s, font);
        const display = ellipsizeLine(text, 140, measureFn);
        const tw = measureFn(display);
        const bw = tw + 8;
        const bh = px + 6;
        const bx = mid.x - bw / 2;
        const by = mid.y - bh / 2;

        if (!isHoveredEdge && overlaps(bx, by, bw, bh, 1)) continue;
        placed.push([bx, by, bw, bh]);
        drawn++;

        const a = isHoveredEdge ? 1 : clamp(e.alpha + 0.35, 0.45, 0.96);
        ctx.save();
        ctx.globalAlpha = a;
        if (isHoveredEdge || e.isContradiction || e.isVirtualGap) {
          ctx.fillStyle = halo;
          ctx.beginPath();
          if (ctx.roundRect) ctx.roundRect(bx, by, bw, bh, 4);
          else ctx.rect(bx, by, bw, bh);
          ctx.fill();
        }
        ctx.lineWidth = 3;
        ctx.strokeStyle = halo;
        ctx.strokeText(display, mid.x - tw / 2, mid.y);
        ctx.fillStyle = e.labelColor || defaultFg;
        ctx.fillText(display, mid.x - tw / 2, mid.y);
        ctx.restore();
      }
    }
  }

  Overlay.wrapLabel = wrapLabel;
  Overlay.quadBezierPoint = quadBezierPoint;
  Overlay.quadBezierTangent = quadBezierTangent;
  Overlay.resolveLodTier = resolveLodTier;

  CG.Overlay = Overlay;
})(typeof window !== 'undefined' ? window : globalThis);

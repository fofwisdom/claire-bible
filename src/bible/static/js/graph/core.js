/**
 * Claire Graph Engine - Core utilities (namespace, math, deterministic hashing, color helpers, Emitter, constants).
 * Pure, zero-DOM module shared across the 7-layer declarative SceneSpec pipeline.
 */
(function (global) {
  'use strict';
  const CG = (global.ClaireGraph = global.ClaireGraph || {});

  // --- Math & easing ---
  const clamp = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v);
  const lerp = (a, b, t) => a + (b - a) * t;
  const smoothstep = (t) => {
    const c = clamp(t, 0, 1);
    return c * c * (3 - 2 * c);
  };
  const easeInOutCubic = (t) => {
    const c = clamp(t, 0, 1);
    return c < 0.5 ? 4 * c * c * c : 1 - Math.pow(-2 * c + 2, 3) / 2;
  };
  const easeOutCubic = (t) => 1 - Math.pow(1 - clamp(t, 0, 1), 3);

  // Exact cubic-bezier(0.22, 1, 0.36, 1) choreography curve (zero overshoot).
  function easeChoreo(t) {
    const x = clamp(t, 0, 1);
    if (x <= 0 || x >= 1) return x;
    const x1 = 0.22;
    const y1 = 1.0;
    const x2 = 0.36;
    const y2 = 1.0;
    const cx = 3 * x1;
    const bx = 3 * (x2 - x1) - cx;
    const ax = 1 - cx - bx;
    const cy = 3 * y1;
    const by = 3 * (y2 - y1) - cy;
    const ay = 1 - cy - by;
    let u = x;
    for (let i = 0; i < 6; i++) {
      const fx = ((ax * u + bx) * u + cx) * u - x;
      const dfx = (3 * ax * u + 2 * bx) * u + cx;
      if (Math.abs(fx) < 1e-6 || Math.abs(dfx) < 1e-6) break;
      u = clamp(u - fx / dfx, 0, 1);
    }
    return clamp(((ay * u + by) * u + cy) * u, 0, 1);
  }

  // Frame-rate independent exponential damping factor.
  const approach = (rate, dt) => 1 - Math.exp(-rate * dt);

  function quadBezierPoint(x0, y0, cx, cy, x1, y1, t) {
    const mt = 1 - t;
    return [mt * mt * x0 + 2 * mt * t * cx + t * t * x1, mt * mt * y0 + 2 * mt * t * cy + t * t * y1];
  }

  function quadBezierTangent(x0, y0, cx, cy, x1, y1, t) {
    const dx = 2 * (1 - t) * (cx - x0) + 2 * t * (x1 - cx);
    const dy = 2 * (1 - t) * (cy - y0) + 2 * t * (y1 - cy);
    const len = Math.hypot(dx, dy) || 1;
    return [dx / len, dy / len];
  }

  // --- Deterministic hashing (FNV-1a + avalanche) & PRNG ---
  function hash32(str, seed) {
    let h = (2166136261 ^ (seed >>> 0)) >>> 0;
    const s = String(str);
    for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
    h = Math.imul(h ^ (h >>> 16), 2246822507);
    h = Math.imul(h ^ (h >>> 13), 3266489909);
    return (h ^ (h >>> 16)) >>> 0;
  }
  const hashUnit = (str, seed) => hash32(str, seed) / 4294967296;
  const hashSigned = (str, seed) => hashUnit(str, seed) * 2 - 1;

  function seededRng(seed) {
    let state = (seed >>> 0) || 0x9e3779b9;
    return function next() {
      state = (state + 0x6d2b79f5) >>> 0;
      let t = Math.imul(state ^ (state >>> 15), 1 | state);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  // --- Color helpers: CSS string -> straight RGBA [0..1] ---
  const colorCache = new Map();
  let probeCtx = null;

  function parseColor(input, fallback) {
    if (Array.isArray(input)) return input.length >= 4 ? input : [input[0] || 0, input[1] || 0, input[2] || 0, input[3] == null ? 1 : input[3]];
    const key = String(input || '').trim();
    if (!key) return fallback || [0.55, 0.58, 0.62, 1];
    const hit = colorCache.get(key);
    if (hit) return hit;
    let out = null;
    let m = /^#([0-9a-f]{3,8})$/i.exec(key);
    if (m) {
      let h = m[1];
      if (h.length === 3 || h.length === 4) h = h.split('').map((c) => c + c).join('');
      const n = Number.parseInt(h.slice(0, 6), 16);
      out = [(n >> 16 & 255) / 255, (n >> 8 & 255) / 255, (n & 255) / 255, h.length === 8 ? Number.parseInt(h.slice(6), 16) / 255 : 1];
    } else if ((m = /^rgba?\(([^)]+)\)$/i.exec(key))) {
      const p = m[1].split(/[\s,/]+/).filter(Boolean).map(Number.parseFloat);
      out = [p[0] / 255, p[1] / 255, p[2] / 255, p.length > 3 ? p[3] : 1];
    } else if (typeof document !== 'undefined') {
      try {
        probeCtx = probeCtx || document.createElement('canvas').getContext('2d');
        if (probeCtx) {
          probeCtx.fillStyle = '#000';
          probeCtx.fillStyle = key;
          const norm = probeCtx.fillStyle;
          if (norm && norm !== key) out = parseColor(norm, fallback);
        }
      } catch (_) {}
    }
    out = out || fallback || [0.55, 0.58, 0.62, 1];
    colorCache.set(key, out);
    return out;
  }

  const mixColor = (a, b, t) => [lerp(a[0], b[0], t), lerp(a[1], b[1], t), lerp(a[2], b[2], t), lerp(a[3], b[3], t)];

  function cssColor(c, alpha) {
    const a = clamp(alpha == null ? c[3] : alpha, 0, 1);
    return 'rgba(' + Math.round(c[0] * 255) + ',' + Math.round(c[1] * 255) + ',' + Math.round(c[2] * 255) + ',' + a.toFixed(3) + ')';
  }

  // --- Single entity-type hue palette (HD12) ---
  const TYPE_COLORS = Object.freeze({
    Tool: '#1f6feb',
    Framework: '#8957e5',
    Model: '#bf3989',
    Paper: '#bf8700',
    Article: '#1a7f37',
    Repo: '#1b7c83',
    Concept: '#cf222e',
    Person: '#bc4c00',
    Org: '#9a6700',
    Event: '#0969da',
    Place: '#6e8b00',
    CreativeWork: '#a626a4',
    Work: '#a626a4',
    PhysicalObject: '#7d5a3c',
    Note: '#6e7781',
  });

  function colorForType(group) {
    const hex = TYPE_COLORS[group] || '#6e7781';
    return parseColor(hex);
  }

  // --- Theme token defaults (neutral luminance contours & guides per HD12) ---
  function resolveThemeTokens(raw) {
    const src = raw || {};
    const isDark = Boolean(src.isDark || src.dark);
    const pick = (k, lightDef, darkDef) => parseColor(src[k] != null ? src[k] : (isDark ? darkDef : lightDef));
    return {
      isDark,
      bg: pick('bg', '#ffffff', '#0d1117'),
      fg: pick('fg', '#1f2328', '#e6edf3'),
      muted: pick('muted', '#57606a', '#8b949e'),
      accent: pick('accent', '#0969da', '#58a6ff'),
      hullFill: pick('hullFill', 'rgba(110,119,129,0.06)', 'rgba(139,148,158,0.08)'),
      hullStroke: pick('hullStroke', 'rgba(110,119,129,0.22)', 'rgba(139,148,158,0.24)'),
      hullFillActive: pick('hullFillActive', 'rgba(110,119,129,0.11)', 'rgba(139,148,158,0.14)'),
      hullStrokeActive: pick('hullStrokeActive', 'rgba(31,35,40,0.38)', 'rgba(230,237,243,0.42)'),
      ringGuide: pick('ringGuide', 'rgba(87,96,106,0.28)', 'rgba(139,148,158,0.32)'),
      focusBackdrop: pick('focusBackdrop', 'rgba(255,255,255,0.72)', 'rgba(13,17,23,0.72)'),
      tensionRing: pick('tensionRing', 'rgba(31,35,40,0.88)', 'rgba(230,237,243,0.90)'),
      edgeBase: pick('edgeBase', 'rgba(110,119,129,0.34)', 'rgba(139,148,158,0.34)'),
      edgeStrong: pick('edgeStrong', 'rgba(31,35,40,0.56)', 'rgba(230,237,243,0.56)'),
      edgeInferred: pick('edgeInferred', 'rgba(87,96,106,0.42)', 'rgba(139,148,158,0.44)'),
      edgeBridge: pick('edgeBridge', 'rgba(87,96,106,0.62)', 'rgba(201,209,217,0.62)'),
      planeRealFill: pick('planeRealFill', 'rgba(9,105,218,0.05)', 'rgba(88,166,255,0.07)'),
      planeRealStroke: pick('planeRealStroke', 'rgba(9,105,218,0.30)', 'rgba(88,166,255,0.34)'),
      planeFicFill: pick('planeFicFill', 'rgba(191,57,137,0.05)', 'rgba(247,120,186,0.07)'),
      planeFicStroke: pick('planeFicStroke', 'rgba(191,57,137,0.30)', 'rgba(247,120,186,0.34)'),
      planeNeutralFill: pick('planeNeutralFill', 'rgba(110,119,129,0.05)', 'rgba(139,148,158,0.07)'),
      planeNeutralStroke: pick('planeNeutralStroke', 'rgba(110,119,129,0.28)', 'rgba(139,148,158,0.32)'),
    };
  }

  // --- Lightweight event emitter ---
  class Emitter {
    constructor() {
      this._handlers = new Map();
    }
    on(name, fn) {
      if (!this._handlers.has(name)) this._handlers.set(name, []);
      this._handlers.get(name).push(fn);
      return this;
    }
    off(name, fn) {
      const list = this._handlers.get(name);
      if (!list) return this;
      if (!fn) this._handlers.delete(name);
      else this._handlers.set(name, list.filter((f) => f !== fn));
      return this;
    }
    emit(name, payload) {
      const list = this._handlers.get(name);
      if (!list || !list.length) return;
      for (const fn of list.slice()) {
        try {
          fn(payload);
        } catch (err) {
          if (typeof console !== 'undefined' && console.warn) console.warn('ClaireGraph handler error (' + name + '):', err);
        }
      }
    }
  }

  // --- Shared constants ---
  const ELEVATION_TILT = 0.58;
  const MAX_REMOTE_LAYERS = 3;
  const MAX_REMOTE_NODES = 48;
  const PORTAL_SATELLITE_RADIUS = 46;
  const PORTAL_MAX_SATELLITES = 6;
  const MAX_PORTAL_SATELLITES_PER_ANCHOR = 6;

  const LENSES = Object.freeze(['map', 'focus', 'bridge', 'contradiction', 'discovery']);
  const STRENGTH_TIERS = Object.freeze(['all', 'balanced', 'core']);

  const SHAPE_CIRCLE = 0;
  const SHAPE_RING = 1;
  const SHAPE_SQUARE = 2;
  const SHAPE_TENSION_RING = 3;

  Object.assign(CG, {
    clamp,
    lerp,
    smoothstep,
    easeInOutCubic,
    easeOutCubic,
    easeChoreo,
    approach,
    quadBezierPoint,
    quadBezierTangent,
    hash32,
    hashUnit,
    hashSigned,
    seededRng,
    parseColor,
    mixColor,
    cssColor,
    TYPE_COLORS,
    colorForType,
    resolveThemeTokens,
    Emitter,
    ELEVATION_TILT,
    MAX_REMOTE_LAYERS,
    MAX_REMOTE_NODES,
    PORTAL_SATELLITE_RADIUS,
    PORTAL_MAX_SATELLITES,
    MAX_PORTAL_SATELLITES_PER_ANCHOR,
    LENSES,
    STRENGTH_TIERS,
    SHAPE_CIRCLE,
    SHAPE_RING,
    SHAPE_SQUARE,
    SHAPE_TENSION_RING,
  });
})(typeof window !== 'undefined' ? window : globalThis);

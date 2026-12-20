/**
 * Claire Graph Engine — Declarative SceneSpec Engine.
 *
 * Replaces the legacy vis-network facade (zero DataSet compatibility). Mounts the 2-canvas DOM
 * stack (canvas.claire-graph-marks for WebGPU/Canvas2D + canvas.claire-graph-labels for 2D
 * Overlay), manages 2.5D projection, lens morph choreography, camera/fitAvoid/coveredWidth,
 * pointer/wheel/pinch input, curved Bezier & z=0-priority hit-testing, WebGPU -> Canvas2D
 * automatic fallback, idle 30fps throttle, hidden-tab pause, and prefers-reduced-motion support.
 */
(function (global) {
  'use strict';
  const CG = global.ClaireGraph = global.ClaireGraph || {};

  const clamp = CG.clamp || ((v, lo, hi) => (v < lo ? lo : v > hi ? hi : v));
  const lerp = CG.lerp || ((a, b, t) => a + (b - a) * t);
  const approach = CG.approach || ((rate, dt) => 1 - Math.exp(-rate * dt));
  const easeInOutCubic = CG.easeInOutCubic || (t => {
    const c = clamp(t, 0, 1);
    return c < 0.5 ? 4 * c * c * c : 1 - Math.pow(-2 * c + 2, 3) / 2;
  });
  const easeOutCubic = CG.easeOutCubic || (t => 1 - Math.pow(1 - clamp(t, 0, 1), 3));
  const easeChoreo = CG.easeChoreo || easeOutCubic;
  const parseColor = CG.parseColor || (() => [0.55, 0.58, 0.62, 1]);
  const mixColor = CG.mixColor || ((a, b, t) => [lerp(a[0], b[0], t), lerp(a[1], b[1], t), lerp(a[2], b[2], t), lerp(a[3], b[3], t)]);
  const hashUnit = CG.hashUnit || (str => {
    let h = 2166136261;
    const s = String(str || '');
    for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
    return (h >>> 0) / 4294967296;
  });

  const {
    Emitter,
    Frame,
    WebGPURenderer,
    Canvas2DRenderer,
    Overlay,
    ELEVATION_TILT,
    SHAPE_CIRCLE,
    SHAPE_RING,
    SHAPE_SQUARE,
    SHAPE_TENSION_RING,
  } = CG;

  const DEFAULT_ENGINE_OPTIONS = {
    nodes: {
      size: 5,
      font: { color: '#1f2328', size: 12 },
      color: { background: '#8b949e', border: '#d0d7de' },
    },
    edges: {
      color: { color: '#c4ccd6', highlight: '#1a7f37', opacity: 0.4 },
      width: 1,
      font: { color: '#1f2328', size: 11, strokeColor: '' },
    },
    interaction: {
      hover: true,
      dragNodes: true,
      dragView: true,
      zoomView: true,
      multiselect: false,
    },
    renderer: {
      backend: 'auto', // 'auto' | 'webgpu' | 'canvas2d'
      webgpuTimeoutMs: 2500,
      ambient: true,
      flowSpeed: 0.18,
      hoverFocus: true,
      contextAlpha: 0.42,
      hoverLabelScale: 1.7,
      labelFont: "D2Coding, 'Noto Sans KR', ui-monospace, SFMono-Regular, Menlo, monospace",
      maxLabels: 180,
      labelZoom: 0.8,
      labelMaxChars: 28,
      edgeWidthScale: 1.0,
      minZoom: 0.02,
      maxZoom: 5,
      fitMaxZoom: 1.6,
      fitAvoid: [],
      coveredWidth: 0,
      elevationMode: false,
      tiltAngle: ELEVATION_TILT || 0.58,
      layerGapPx: 120,
      layerFocus: null,
      layerVisibility: null,
      worldviewColors: { real: '#0969da', fictional: '#bf3989' },
      lodIdleDelayMs: 120,
      morphDurationMs: 360,
    },
  };

  const isPlainObject = v => Boolean(v) && typeof v === 'object' && !Array.isArray(v);
  function deepMerge(base, extra) {
    const out = Object.assign({}, base);
    if (!isPlainObject(extra)) return out;
    for (const k of Object.keys(extra)) {
      const v = extra[k];
      out[k] = isPlainObject(v) && isPlainObject(base[k]) ? deepMerge(base[k], v) : v;
    }
    return out;
  }

  const now = () => (global.performance && typeof global.performance.now === 'function' ? global.performance.now() : Date.now());

  function preferredBackend(option) {
    try {
      if (global.location && global.location.search) {
        const q = new URLSearchParams(global.location.search).get('graphBackend');
        if (q === 'webgpu' || q === 'canvas2d' || q === 'auto') return q;
      }
    } catch (_) {}
    try {
      if (global.localStorage) {
        const saved = global.localStorage.getItem('claireGraphBackend');
        if (saved === 'webgpu' || saved === 'canvas2d') return saved;
      }
    } catch (_) {}
    return option || 'auto';
  }

  function quadBezierPoint(x0, y0, cx, cy, x1, y1, t) {
    const mt = 1 - t;
    return {
      x: mt * mt * x0 + 2 * mt * t * cx + t * t * x1,
      y: mt * mt * y0 + 2 * mt * t * cy + t * t * y1,
    };
  }

  function distToSegment(px, py, x0, y0, x1, y1) {
    const dx = x1 - x0;
    const dy = y1 - y0;
    const len2 = dx * dx + dy * dy;
    const t = len2 > 0 ? clamp(((px - x0) * dx + (py - y0) * dy) / len2, 0, 1) : 0;
    return Math.hypot(x0 + dx * t - px, y0 + dy * t - py);
  }

  function distToQuadBezier(px, py, x0, y0, cx, cy, x1, y1) {
    let best = Infinity;
    let prevX = x0;
    let prevY = y0;
    const steps = 10;
    for (let s = 1; s <= steps; s++) {
      const pt = quadBezierPoint(x0, y0, cx, cy, x1, y1, s / steps);
      const d = distToSegment(px, py, prevX, prevY, pt.x, pt.y);
      if (d < best) best = d;
      prevX = pt.x;
      prevY = pt.y;
    }
    return best;
  }

  function normalizeRgba(col, fallback) {
    if (Array.isArray(col)) {
      return col.length >= 4 ? col : [col[0] || 0, col[1] || 0, col[2] || 0, 1];
    }
    if (typeof col === 'string') return parseColor(col, fallback);
    return fallback || [0.55, 0.58, 0.62, 1];
  }

  class Engine extends Emitter {
    constructor(container, options) {
      super();
      if (!container) throw new Error('ClaireGraph.Engine requires a container element');
      this.container = container;
      this.options = deepMerge(DEFAULT_ENGINE_OPTIONS, options || {});

      this.frame = new Frame();
      this.model = null;
      this.sceneSpec = null;
      this._layout = null;

      this.cam = { x: 0, y: 0, scale: 1 };
      this.camAnim = null;
      this.tilt = this.options.renderer.elevationMode ? (this.options.renderer.tiltAngle || 0.58) : 0;
      this._diveShiftZ = 0;
      this._diveAnim = null;

      this.W = 0;
      this.H = 0;
      this.dpr = 1;
      this.renderer = null;
      this.backend = null;
      this.fallbackReason = '';

      this.selectedNodes = new Set();
      this.selectedEdges = new Set();
      this.hovered = -1;
      this.hoverId = null;
      this.hoveredEdgeId = null;
      this.focusSet = null;
      this.focusAmount = 0;

      this.dragging = -1;
      this._pointers = new Map();
      this._press = null;
      this._pinch = null;
      this._panning = false;
      this._pointerScreen = null;
      this.pointerWorld = null;
      this.pointerVel = [0, 0];
      this._lastPointerT = 0;
      this._lastDragMoveT = 0;

      this._raf = 0;
      this._lastTick = 0;
      this._lastInteract = now();
      this._lastDraw = 0;
      this._cameraSet = false;
      this._autoFitPending = false;
      this._pendingFit = null;
      this._userCameraOverride = false;
      this._lastAutoFit = null;
      this._pendingSettleRefit = false;
      this._destroyed = false;
      this._stabilizedEmitted = false;

      this._lodMode = 'full';
      this._lodTimer = null;

      // Indexed scene state
      this._nodes = [];
      this._nodeIds = [];
      this._nodeIndex = new Map(); // id -> local index in _nodes
      this._modelIdxToLocal = new Map(); // sceneNode.idx -> local index in _nodes
      this._edges = [];
      this._neighbors = new Map(); // id -> Set<id>
      this._incident = new Map(); // id -> string[] edgeIds

      // Current & morphing world coordinates (parallel to _nodes)
      this._posX = new Float64Array(0);
      this._posY = new Float64Array(0);
      this._posMap = new Map(); // id -> { x, y } persisted across scene swaps
      this._morph = null;
      this._ringAnim = new Float32Array(0);

      // Per-frame screen caches for Overlay & hit-testing
      this._screen = null;
      this._renderedEdges = [];
      this._resolvedContours = [];
      this._projectedPlanes = [];
      this._avoidRects = [];
      this._layoutVersion = 0;
      this._hullCache = new Map();
      this._lastDragHullBump = 0;
      this._hoverContour = null;
      this._hoverUnitId = null;

      this._reducedMQ = global.matchMedia ? global.matchMedia('(prefers-reduced-motion: reduce)') : null;

      this._setupDom();
      this.overlay = new Overlay(this.labelCanvas, { labelFont: this.options.renderer.labelFont });
      this._bindInput();
      this._refreshTheme();
      this._initBackend();

      this._ro = global.ResizeObserver ? new ResizeObserver(() => this._measure()) : null;
      if (this._ro) this._ro.observe(container);
      this._onWindowResize = () => this._measure();
      if (global.addEventListener) global.addEventListener('resize', this._onWindowResize);
      this._onVisibility = () => {
        if (global.document && !global.document.hidden) this._wake();
      };
      if (global.document && global.document.addEventListener) {
        global.document.addEventListener('visibilitychange', this._onVisibility);
      }
      this._measure();
    }

    // --- DOM & Backend ---
    _setupDom() {
      const c = this.container;
      const cs = typeof global.getComputedStyle === 'function' ? global.getComputedStyle(c) : null;
      if (cs && cs.position === 'static') c.style.position = 'relative';
      c.style.overflow = 'hidden';
      c.style.touchAction = 'none';
      c.style.userSelect = 'none';
      c.style.webkitUserSelect = 'none';
      this.gpuCanvas = this._makeCanvas('claire-graph-marks');
      this.labelCanvas = this._makeCanvas('claire-graph-labels');
      this.labelCanvas.style.pointerEvents = 'none';
      c.appendChild(this.gpuCanvas);
      c.appendChild(this.labelCanvas);
    }

    _makeCanvas(cls) {
      const el = global.document.createElement('canvas');
      el.className = cls;
      el.setAttribute('aria-hidden', 'true');
      Object.assign(el.style, {
        position: 'absolute',
        left: '0',
        top: '0',
        width: '100%',
        height: '100%',
        display: 'block',
        touchAction: 'none',
      });
      return el;
    }

    async _initBackend() {
      const pref = preferredBackend(this.options.renderer.backend);
      const timeoutMs = this.options.renderer.webgpuTimeoutMs || 2500;
      if (pref !== 'canvas2d' && global.navigator && global.navigator.gpu) {
        let timer = null;
        try {
          const renderer = await Promise.race([
            WebGPURenderer.create(this.gpuCanvas),
            new Promise((_, reject) => {
              timer = setTimeout(() => reject(new Error('WebGPU init timeout')), timeoutMs);
            }),
          ]);
          if (timer) clearTimeout(timer);
          if (this._destroyed) {
            renderer.dispose();
            return;
          }
          renderer.onLost(err => this._fallbackToCanvas(err));
          this.renderer = renderer;
          this.backend = 'webgpu';
          this._sizeRenderer();
          this._wake();
          return;
        } catch (err) {
          if (timer) clearTimeout(timer);
          this.fallbackReason = String((err && err.message) || err);
        }
      } else if (pref === 'canvas2d') {
        this.fallbackReason = 'forced-canvas2d';
      } else {
        this.fallbackReason = 'webgpu-unavailable';
      }
      this._useCanvas2D();
    }

    _useCanvas2D() {
      if (this._destroyed) return;
      const fresh = this._makeCanvas('claire-graph-marks');
      if (this.container.replaceChild && this.gpuCanvas) {
        this.container.replaceChild(fresh, this.gpuCanvas);
      }
      this.gpuCanvas = fresh;
      this.renderer = new Canvas2DRenderer(fresh);
      this.backend = 'canvas2d';
      this._sizeRenderer();
      this._wake();
    }

    _fallbackToCanvas(err) {
      if (this.backend !== 'webgpu') return;
      this.fallbackReason = String((err && err.message) || err);
      if (global.console && global.console.warn) {
        global.console.warn('ClaireGraph.Engine: WebGPU renderer lost; switching to Canvas2D —', this.fallbackReason);
      }
      const old = this.renderer;
      this.renderer = null;
      try { old.dispose(); } catch (_) {}
      this._useCanvas2D();
    }

    _measure() {
      if (this._destroyed) return;
      const r = this.container.getBoundingClientRect ? this.container.getBoundingClientRect() : { width: this.W, height: this.H };
      const w = Math.round(r.width || 0);
      const h = Math.round(r.height || 0);
      const dpr = Math.min(global.devicePixelRatio || 1, 3);
      const changed = w !== this.W || h !== this.H || dpr !== this.dpr;
      this.W = w;
      this.H = h;
      this.dpr = dpr;
      if (changed) this._sizeRenderer();
      if (w > 0 && h > 0) {
        if (this._pendingFit) {
          const opts = this._pendingFit;
          this._pendingFit = null;
          this.fit(Object.assign({}, opts, { _isAutoFit: true }));
        } else if (
          !this._userCameraOverride &&
          this._lastAutoFit &&
          (Math.abs(w - this._lastAutoFit.w) > 24 || Math.abs(h - this._lastAutoFit.h) > 24)
        ) {
          this.fit(Object.assign({}, this._lastAutoFit.opts, { animation: false, _isAutoFit: true }));
        }
      }
      this._wake();
    }

    _sizeRenderer() {
      if (this.W <= 0 || this.H <= 0) return;
      if (this.renderer) this.renderer.resize(this.W, this.H, this.dpr);
      this.labelCanvas.width = Math.max(1, Math.round(this.W * this.dpr));
      this.labelCanvas.height = Math.max(1, Math.round(this.H * this.dpr));
    }

    // --- Theme & Reduced Motion ---
    _isReducedMotion() {
      if (this.sceneSpec && (this.sceneSpec.reducedMotion === true || (this.sceneSpec.transition && this.sceneSpec.transition.reducedMotion === true))) return true;
      return Boolean(this._reducedMQ && this._reducedMQ.matches);
    }

    _ambient() {
      return Boolean(this.options.renderer.ambient) && !this._isReducedMotion();
    }

    _effectiveElevationMode() {
      const lens = (this.sceneSpec && this.sceneSpec.lens) || 'map';
      if (lens !== 'map') return false;
      if (this.sceneSpec && typeof this.sceneSpec.elevationMode === 'boolean') {
        return this.sceneSpec.elevationMode;
      }
      return Boolean(this.options.renderer.elevationMode);
    }

    _refreshTheme() {
      const cs = typeof global.getComputedStyle === 'function' ? global.getComputedStyle(this.container) : null;
      const bg = cs && cs.backgroundColor;
      const stroke = this.options.edges.font && this.options.edges.font.strokeColor;
      this._haloColor = bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent' ? bg : (stroke || '#ffffff');
      const docEl = global.document && global.document.documentElement;
      const docCs = docEl && typeof global.getComputedStyle === 'function' ? global.getComputedStyle(docEl) : cs;
      const tok = (name, fb) => {
        if (!docCs || typeof docCs.getPropertyValue !== 'function') return fb;
        const v = docCs.getPropertyValue(name);
        return v && v.trim() ? v.trim() : fb;
      };
      this._planeTheme = {
        realColor: parseColor(tok('--accent', (this.options.renderer.worldviewColors && this.options.renderer.worldviewColors.real) || '#0969da')),
        fictionalColor: parseColor(tok('--fic', (this.options.renderer.worldviewColors && this.options.renderer.worldviewColors.fictional) || '#bf3989')),
        borderColor: parseColor(tok('--border', '#d0d7de')),
        badgeBg: tok('--card-bg', this._haloColor || '#ffffff'),
        badgeFg: tok('--fg', (this.options.nodes.font && this.options.nodes.font.color) || '#1f2328'),
      };
      this._defaultFontColor = tok('--fg', (this.options.nodes.font && this.options.nodes.font.color) || '#1f2328');
    }

    // --- Declarative Model & Scene API ---
    setModel(model) {
      this.model = model || null;
      if (this.model && CG.Layout) {
        if (typeof CG.Layout === 'function') {
          this._layout = new CG.Layout(this.model);
        } else if (typeof CG.Layout.create === 'function') {
          this._layout = CG.Layout.create(this.model);
        } else if (typeof CG.Layout.LayoutEngine === 'function') {
          this._layout = new CG.Layout.LayoutEngine(this.model);
        }
      }
      this._wake();
    }

    setScene(sceneSpec, opts) {
      opts = opts || {};
      if (opts.model) this.setModel(opts.model);
      if (opts.layout) this._layout = opts.layout;

      const prevLens = this.sceneSpec ? this.sceneSpec.lens : null;
      const prevPositions = new Map(this._posMap);
      this.sceneSpec = sceneSpec || { lens: 'map', nodes: [], edges: [], contours: [] };
      const lens = this.sceneSpec.lens || 'map';

      // Sync elevation mode if declared on sceneSpec
      if (typeof this.sceneSpec.elevationMode === 'boolean') {
        this.options.renderer.elevationMode = this.sceneSpec.elevationMode;
      }
      if (this._isReducedMotion()) {
        this.tilt = this._effectiveElevationMode() ? (this.options.renderer.tiltAngle || 0.58) : 0;
      }

      const rawNodes = Array.isArray(this.sceneSpec.nodes) ? this.sceneSpec.nodes : [];
      const rawEdges = Array.isArray(this.sceneSpec.edges) ? this.sceneSpec.edges : [];
      const n = rawNodes.length;

      const ids = new Array(n);
      const index = new Map();
      const modelIdxToLocal = new Map();
      const modelNodes = this.model && Array.isArray(this.model.nodes) ? this.model.nodes : null;
      const modelById = this.model && this.model.byId ? this.model.byId : null;

      // Optional layout projection via CG.Layout when available and layoutSpec is given
      let layoutCoords = null;
      if (!opts.positions && !this.sceneSpec.positions && this._layout && this.sceneSpec.layoutSpec) {
        if (typeof this._layout.compute === 'function') {
          layoutCoords = this._layout.compute(this.sceneSpec, this.model);
        } else if (typeof this._layout.project === 'function') {
          layoutCoords = this._layout.project(this.sceneSpec.layoutSpec, this.sceneSpec);
        } else if (typeof this._layout.applyScene === 'function') {
          layoutCoords = this._layout.applyScene(this.sceneSpec);
        }
      }

      const targetX = new Float64Array(n);
      const targetY = new Float64Array(n);
      const startX = new Float64Array(n);
      const startY = new Float64Array(n);
      const nodes = new Array(n);
      let anyMoved = false;

      const readPos = (containerObj, id, localIdx, modelIdx) => {
        if (!containerObj) return null;
        if (containerObj instanceof Map) return containerObj.get(id) || null;
        if (containerObj.x && containerObj.y && typeof containerObj.x.length === 'number') {
          const i = modelIdx != null && modelIdx < containerObj.x.length ? modelIdx : localIdx;
          if (Number.isFinite(containerObj.x[i]) && Number.isFinite(containerObj.y[i])) {
            return { x: containerObj.x[i], y: containerObj.y[i] };
          }
          return null;
        }
        const entry = containerObj[id];
        if (entry && Number.isFinite(entry.x) && Number.isFinite(entry.y)) return entry;
        return null;
      };

      for (let i = 0; i < n; i++) {
        const sn = rawNodes[i];
        const mNode = (modelNodes && sn.idx != null ? modelNodes[sn.idx] : null)
          || (modelById && sn.id != null ? (typeof modelById.get === 'function' ? modelById.get(sn.id) : modelById[sn.id]) : null);
        const id = sn.id != null ? sn.id : (mNode && mNode.id != null ? mNode.id : String(i));
        ids[i] = id;
        index.set(id, i);
        if (sn.idx != null) modelIdxToLocal.set(sn.idx, i);

        const isMapAtlas = this.sceneSpec.lens === 'map' && !(this.sceneSpec.panelData && this.sceneSpec.panelData.metaSummary && this.sceneSpec.panelData.metaSummary.mapViewMode === 'meta');
        const useStarHub = isMapAtlas && this._layout && typeof this._layout.isStarHub === 'function' && !sn.isRemote && !sn.isSupernodeAnchor;
        const resolvedIsHub = useStarHub ? this._layout.isStarHub(sn.idx != null ? sn.idx : i) : Boolean(sn.isHub || sn.shape === SHAPE_SQUARE);
        const resolvedShape = useStarHub ? (resolvedIsHub ? SHAPE_SQUARE : SHAPE_CIRCLE) : (sn.shape != null ? sn.shape : SHAPE_CIRCLE);

        const merged = {
          localIdx: i,
          idx: sn.idx != null ? sn.idx : i,
          id,
          visible: sn.visible !== false,
          alpha: sn.alpha != null ? +sn.alpha : 1,
          radius: Math.max(0.5, sn.radius != null ? +sn.radius : (mNode && mNode.size != null ? +mNode.size : this.options.nodes.size)),
          shape: resolvedShape,
          colorRgba: normalizeRgba(sn.colorRgba || sn.color || (mNode && mNode.color), parseColor(this.options.nodes.color.background)),
          ring: sn.ring || null,
          trailIndex: sn.trailIndex || 0,
          label: sn.label != null ? sn.label : (mNode && mNode.label != null ? mNode.label : ''),
          labelPriority: sn.labelPriority != null ? +sn.labelPriority : null,
          labelFontSize: sn.labelFontSize != null ? +sn.labelFontSize : 12,
          labelBold: Boolean(sn.labelBold),
          labelMaxLines: sn.labelMaxLines || 1,
          fontColor: sn.fontColor || null,
          degree: sn.degree != null ? +sn.degree : (mNode && mNode.degree != null ? +mNode.degree : 0),
          isHub: resolvedIsHub,
          isAnchor: Boolean(sn.isAnchor),
          isLit: Boolean(sn.isLit),
          isRemote: Boolean(sn.isRemote || (mNode && mNode.isRemote)),
          isRemoteAnchor: Boolean(sn.isRemoteAnchor || (mNode && mNode.isRemoteAnchor)),
          isSupernodeAnchor: Boolean(sn.isSupernodeAnchor),
          supernodeUnitId: sn.supernodeUnitId != null ? sn.supernodeUnitId : null,
          unitId: sn.unitId != null ? sn.unitId : -1,
          layerZ: sn.layerZ != null ? +sn.layerZ : (mNode && mNode.layerZ != null ? +mNode.layerZ : 0),
          layerKey: sn.layerKey || (mNode && mNode.layerKey) || '',
          worldview: sn.worldview || (mNode && mNode.worldview) || '',
          themeLabel: sn.themeLabel || (mNode && (mNode.themeLabel || mNode.kbLabel)) || '',
          pass: sn.pass || 0,
        };
        nodes[i] = merged;

        // Resolve target world position
        const pFromOpts = readPos(opts.positions, id, i, merged.idx);
        const pFromSpec = readPos(this.sceneSpec.positions, id, i, merged.idx);
        const pFromLayout = readPos(layoutCoords, id, i, merged.idx);
        let tx;
        let ty;
        if (pFromOpts) { tx = pFromOpts.x; ty = pFromOpts.y; }
        else if (pFromSpec) { tx = pFromSpec.x; ty = pFromSpec.y; }
        else if (Number.isFinite(sn.projX) && Number.isFinite(sn.projY)) { tx = sn.projX; ty = sn.projY; }
        else if (Number.isFinite(sn.x) && Number.isFinite(sn.y)) { tx = sn.x; ty = sn.y; }
        else if (pFromLayout) { tx = pFromLayout.x; ty = pFromLayout.y; }
        else if (mNode && Number.isFinite(mNode.x) && Number.isFinite(mNode.y)) { tx = mNode.x; ty = mNode.y; }
        else if (mNode && Number.isFinite(mNode.homeX) && Number.isFinite(mNode.homeY)) { tx = mNode.homeX; ty = mNode.homeY; }
        else {
          const ang = hashUnit(id, 17) * Math.PI * 2;
          const rad = 40 + hashUnit(id, 31) * 180;
          tx = Math.cos(ang) * rad;
          ty = Math.sin(ang) * rad;
        }
        targetX[i] = tx;
        targetY[i] = ty;

        const prev = prevPositions.get(id);
        if (prev && Number.isFinite(prev.x) && Number.isFinite(prev.y)) {
          startX[i] = prev.x;
          startY[i] = prev.y;
          if (Math.hypot(tx - prev.x, ty - prev.y) > 0.5) anyMoved = true;
        } else {
          startX[i] = tx;
          startY[i] = ty;
        }
      }

      // Build neighbor & incident adjacency maps from scene edges
      const neighbors = new Map();
      const incident = new Map();
      const link = (map, k, v) => {
        let s = map.get(k);
        if (!s) { s = new Set(); map.set(k, s); }
        s.add(v);
      };
      const edges = [];
      const defaultEdgeRgba = parseColor(this.options.edges.color && this.options.edges.color.color);
      for (let k = 0; k < rawEdges.length; k++) {
        const se = rawEdges[k];
        if (!se) continue;
        const fromLocal = se.fromId != null ? index.get(se.fromId) : (modelIdxToLocal.has(se.fromIdx) ? modelIdxToLocal.get(se.fromIdx) : se.fromIdx);
        const toLocal = se.toId != null ? index.get(se.toId) : (modelIdxToLocal.has(se.toIdx) ? modelIdxToLocal.get(se.toIdx) : se.toIdx);
        if (fromLocal == null || toLocal == null || fromLocal < 0 || toLocal < 0 || fromLocal >= n || toLocal >= n) continue;
        const eid = se.id != null ? se.id : ('e_' + k);
        const fromId = ids[fromLocal];
        const toId = ids[toLocal];
        link(neighbors, fromId, toId);
        link(neighbors, toId, fromId);
        link(incident, fromId, eid);
        if (toId !== fromId) link(incident, toId, eid);

        const c0 = normalizeRgba(se.c0Rgba || se.colorRgba || se.color, defaultEdgeRgba);
        const c1 = normalizeRgba(se.c1Rgba || se.colorRgba || se.color, c0);
        const dashOn = se.dashOn != null ? +se.dashOn : (se.dashes ? 6 : 0);
        const dashGap = se.dashGap != null ? +se.dashGap : (se.dashes ? 4 : (dashOn > 0 ? dashOn : 0));

        edges.push({
          idx: se.idx != null ? se.idx : k,
          id: eid,
          fromLocal,
          toLocal,
          fromId,
          toId,
          visible: se.visible !== false,
          width: se.width != null ? +se.width : this.options.edges.width,
          alpha: se.alpha != null ? +se.alpha : 0.65,
          c0Rgba: c0,
          c1Rgba: c1,
          dashOn,
          dashGap,
          curveOffsetPx: se.curveOffsetPx || 0,
          ctrlWorldX: se.ctrlWorldX != null ? +se.ctrlWorldX : null,
          ctrlWorldY: se.ctrlWorldY != null ? +se.ctrlWorldY : null,
          arrow: Boolean(se.arrow),
          flowPacket: se.flowPacket !== false,
          predicateLabel: se.predicateLabel || '',
          label: se.label || se.predicateLabel || '',
          labelColor: se.labelColor || null,
          isVirtualGap: Boolean(se.isVirtualGap),
          isContradiction: Boolean(se.isContradiction),
          isBridge: Boolean(se.isBridge),
          bridgeMeta: se.bridgeMeta || null,
          isUnitMetaBridge: Boolean(se.isUnitMetaBridge),
          metaBridge: se.metaBridge || null,
          pass: se.pass || 0,
        });
      }

      this._nodes = nodes;
      this._nodeIds = ids;
      this._nodeIndex = index;
      this._modelIdxToLocal = modelIdxToLocal;
      this._edges = edges;
      this._neighbors = neighbors;
      this._incident = incident;
      this._layoutVersion += 1;
      this._hullCache.clear();

      // Sync ring animations and selection/hover integrity
      const nextRing = new Float32Array(n);
      this._ringAnim = nextRing;
      for (const sid of [...this.selectedNodes]) {
        if (!index.has(sid)) this.selectedNodes.delete(sid);
      }
      if (this.hoverId != null) {
        this.hovered = index.has(this.hoverId) ? index.get(this.hoverId) : -1;
        if (this.hovered < 0) this.hoverId = null;
      }

      // Start morph or snap immediately
      const tr = this.sceneSpec.transition || null;
      const wantAnim = opts.animate !== false && !this._isReducedMotion() && anyMoved && prevPositions.size > 0;
      const dur = tr && tr.durationMs != null ? +tr.durationMs : this.options.renderer.morphDurationMs;

      if (wantAnim && dur > 0) {
        this._posX = startX;
        this._posY = startY;
        const pivotIdx = tr && tr.pivotToId != null && index.has(tr.pivotToId) ? index.get(tr.pivotToId) : -1;
        const usePolarBow = Boolean(tr && (tr.kind === 'focus_pivot' || (tr.pivotFromId && tr.pivotToId)));
        this._morph = {
          fromX: Float64Array.from(startX),
          fromY: Float64Array.from(startY),
          toX: targetX,
          toY: targetY,
          t0: now(),
          duration: dur,
          fromLens: prevLens,
          toLens: lens,
          usePolarBow,
          pivotX: pivotIdx >= 0 ? targetX[pivotIdx] : 0,
          pivotY: pivotIdx >= 0 ? targetY[pivotIdx] : 0,
        };
        this._enterMotionLod();
      } else {
        this._morph = null;
        this._posX = targetX;
        this._posY = targetY;
        this._syncPosMap();
        if (prevLens && prevLens !== lens) {
          this.emit('lensMorphComplete', { lens, fromLens: prevLens, durationMs: 0 });
        }
      }

      // Apply camera hint or initial auto-fit
      if (opts.fit) {
        this._userCameraOverride = false;
        this._pendingSettleRefit = true;
        const fitOpts = opts.fit === true ? {} : Object.assign({}, opts.fit);
        fitOpts._isAutoFit = true;
        this.fit(fitOpts);
      } else if (this.sceneSpec.cameraHint && !opts.preserveCamera) {
        this._userCameraOverride = false;
        this._pendingSettleRefit = false;
        this._applyCameraHint(this.sceneSpec.cameraHint);
      } else if (!this._cameraSet && n > 0) {
        this._autoFitPending = true;
        this._pendingSettleRefit = true;
      }

      if (!this._stabilizedEmitted && n > 0) {
        this._stabilizedEmitted = true;
        this.emit('stabilized', { iterations: 0, nodes: n, lens });
      }

      this._lastInteract = now();
      this._wake();
    }

    _syncPosMap() {
      this._posMap.clear();
      for (let i = 0; i < this._nodeIds.length; i++) {
        this._posMap.set(this._nodeIds[i], { x: this._posX[i], y: this._posY[i] });
      }
    }

    _applyCameraHint(hint) {
      if (!hint) return;
      const mode = hint.action || hint.mode || 'fit';
      if (mode === 'none') return;
      const targets = hint.targetIds || hint.nodeIds || hint.nodes || null;
      if (mode === 'fit') {
        if (Array.isArray(targets) && !targets.length) return;
        this.fit({
          nodes: targets,
          maxZoomLevel: hint.maxZoom,
          padding: hint.padding,
          animation: hint.animation != null ? hint.animation : { duration: 360 },
          coveredWidth: hint.coveredWidth,
          _isAutoFit: true,
        });
        if (hint.keepCameraUnset) this._cameraSet = false;
      } else if (mode === 'focus' && (hint.entityId != null || (targets && targets.length))) {
        this.focus(hint.entityId != null ? hint.entityId : targets[0], {
          scale: hint.scale,
          offset: hint.offset,
          animation: hint.animation != null ? hint.animation : { duration: 360 },
          coveredWidth: hint.coveredWidth,
        });
      } else if (mode === 'moveTo') {
        this.moveTo({
          position: { x: hint.x != null ? hint.x : this.cam.x, y: hint.y != null ? hint.y : this.cam.y },
          scale: hint.scale,
          animation: hint.animation != null ? hint.animation : { duration: 360 },
        });
      }
    }

    // --- Render Loop, LOD & Morph Updates ---
    _wake() {
      if (this._raf || this._destroyed) return;
      if (global.document && global.document.hidden) return;
      if (typeof global.requestAnimationFrame === 'function') {
        this._raf = global.requestAnimationFrame(t => this._tick(t));
      }
    }

    _enterMotionLod() {
      this._lodMode = 'lite';
      if (this._lodTimer) clearTimeout(this._lodTimer);
      const delay = this.options.renderer.lodIdleDelayMs || 120;
      this._lodTimer = setTimeout(() => {
        this._lodTimer = null;
        if (this._destroyed) return;
        this._lodMode = 'full';
        this._wake();
      }, delay);
    }

    _tick(t) {
      this._raf = 0;
      if (this._destroyed) return;
      if (global.document && global.document.hidden) return;

      const dpr = Math.min(global.devicePixelRatio || 1, 3);
      if (dpr !== this.dpr) {
        this.dpr = dpr;
        this._sizeRenderer();
      }

      const visible = this.W > 0 && this.H > 0;
      if (visible && this._autoFitPending && this._nodeIds.length > 0) {
        this._autoFitPending = false;
        this._fitNow(this._fitTarget(null), false, { _isAutoFit: true });
        this._cameraSet = false;
      }

      const ambient = this._ambient();
      const activeMotion = Boolean(this.camAnim || this._morph || this.dragging >= 0 || this._panning || this._pinch || this._diveAnim);
      const idle = (now() - this._lastInteract > 8000) && !activeMotion && this._lodMode === 'full';
      // Throttle ambient-only idle loop to ~30fps to save power.
      if (visible && idle && ambient && (t - this._lastDraw < 33)) {
        this._wake();
        return;
      }

      const dt = this._lastTick ? clamp((t - this._lastTick) / 1000, 0, 0.1) : (1 / 60);
      this._lastTick = t;

      const morphMoving = this._updateMorph();
      let physicsMoving = false;
      if (!morphMoving && this._layout && typeof this._layout.step === 'function') {
        const starActive = Boolean(this._layout.starPhysicsActive && !this._layout.morphActive);
        if (starActive || this._layout.morphActive) {
          const hoveredModelIdx = this.hovered >= 0 && this._nodes[this.hovered] ? this._nodes[this.hovered].idx : -1;
          const draggingModelIdx = this.dragging >= 0 && this._nodes[this.dragging] ? this._nodes[this.dragging].idx : -1;
          const stepRes = this._layout.step(dt, {
            pointer: this.pointerWorld,
            pointerVel: this.pointerVel,
            hovered: hoveredModelIdx,
            dragging: draggingModelIdx,
            dragIdle: this.dragging >= 0 ? Math.max(0, (now() - this._lastDragMoveT) / 1000) : 0,
            selected: this.selectedNodes.size > 0,
            ambient,
            scale: this.cam.scale || 1,
            reducedMotion: this._isReducedMotion(),
          });
          // Decay cursor velocity between pointermove events.
          const pvDecay = Math.exp(-12 * dt);
          this.pointerVel[0] *= pvDecay;
          this.pointerVel[1] *= pvDecay;
          const ln = this._nodes.length;
          const lx = this._layout.x;
          const ly = this._layout.y;
          for (let i = 0; i < ln; i++) {
            const mi = this._nodes[i].idx;
            if (mi >= 0 && mi < lx.length) {
              this._posX[i] = lx[mi];
              this._posY[i] = ly[mi];
            }
          }
          if (this.sceneSpec && Array.isArray(this.sceneSpec.contours) && this.sceneSpec.contours.length > 0) {
            this._layoutVersion += 1;
          }
          physicsMoving = Boolean(stepRes && stepRes.active);
          if (visible && this._pendingSettleRefit && !this._userCameraOverride && !physicsMoving) {
            this._pendingSettleRefit = false;
            this._fitNow(this._fitTarget(null), false, { _isAutoFit: true });
          }
        }
      }
      const camMoving = this._updateCamera();
      const tiltMoving = this._updateTilt(dt);
      const diveMoving = this._updateDive();
      const focusMoving = this._updateFocus(dt);

      if (visible && this.renderer) {
        this._draw(t / 1000);
        this._lastDraw = t;
      }

      const busy = morphMoving || physicsMoving || camMoving || tiltMoving || diveMoving || focusMoving ||
        this.dragging >= 0 || this._panning || Boolean(this._pinch);
      const hasFlow = visible && ambient && this._edges.length > 0 && (this.options.renderer.flowSpeed > 0);
      if (visible && (busy || hasFlow)) {
        this._wake();
      }
    }

    _updateMorph() {
      const m = this._morph;
      if (!m) return false;
      const rawT = clamp((now() - m.t0) / Math.max(m.duration, 1), 0, 1);
      const k = easeChoreo(rawT);
      const n = this._posX.length;
      for (let i = 0; i < n; i++) {
        const fx = m.fromX[i];
        const fy = m.fromY[i];
        const tx = m.toX[i];
        const ty = m.toY[i];
        let x = lerp(fx, tx, k);
        let y = lerp(fy, ty, k);
        if (m.usePolarBow && rawT > 0 && rawT < 1) {
          const dx = tx - fx;
          const dy = ty - fy;
          const dist = Math.hypot(dx, dy);
          if (dist > 8) {
            const bow = Math.sin(k * Math.PI) * dist * 0.1;
            const nx = -dy / dist;
            const ny = dx / dist;
            x += nx * bow;
            y += ny * bow;
          }
        }
        this._posX[i] = x;
        this._posY[i] = y;
      }
      if (rawT >= 1) {
        this._posX.set(m.toX);
        this._posY.set(m.toY);
        this._syncPosMap();
        this._morph = null;
        this._layoutVersion += 1;
        this._lodMode = 'full';
        this.emit('lensMorphComplete', { lens: m.toLens, fromLens: m.fromLens, durationMs: m.duration });
        this.emit('animationFinished', { kind: 'lensMorph' });
        return false;
      }
      return true;
    }

    _updateTilt(dt) {
      const want = this._effectiveElevationMode() ? (this.options.renderer.tiltAngle || 0.58) : 0;
      if (this._isReducedMotion()) {
        if (this.tilt !== want) this.tilt = want;
        return false;
      }
      if (Math.abs(want - this.tilt) < 0.0005) {
        this.tilt = want;
        return false;
      }
      this.tilt += (want - this.tilt) * approach(10, dt);
      return true;
    }

    _updateDive() {
      const d = this._diveAnim;
      if (!d) return false;
      const k = easeInOutCubic((now() - d.t0) / Math.max(d.duration, 1));
      this._diveShiftZ = lerp(d.from, d.to, k);
      if (k >= 1) {
        this._diveAnim = null;
        if (d.resolve) d.resolve();
        return false;
      }
      return true;
    }

    _updateFocus(dt) {
      const want = this.options.renderer.hoverFocus && this.hovered >= 0 && this.selectedNodes.size === 0 &&
        (this.dragging < 0 || this.dragging === this.hovered) ? 1 : 0;
      const prev = this.focusAmount;
      this.focusAmount += (want - this.focusAmount) * approach(want ? 9 : 6, dt);
      if (Math.abs(this.focusAmount - want) < 0.003) this.focusAmount = want;
      let ringMoving = false;
      for (let i = 0; i < this._ringAnim.length; i++) {
        const target = i === this.hovered ? 1 : 0;
        const cur = this._ringAnim[i];
        if (cur === target) continue;
        let next = cur + (target - cur) * approach(14, dt);
        if (Math.abs(next - target) < 0.01) next = target;
        this._ringAnim[i] = next;
        ringMoving = true;
      }
      return ringMoving || prev !== this.focusAmount;
    }

    // --- 2.5D Projection ---
    _project(wx, wy, wz) {
      const z = wz || 0;
      const dx = wx - this.cam.x;
      const dy = wy - this.cam.y;
      const s = this.cam.scale;
      const tilt = this.tilt;
      if (tilt === 0 && z === 0) {
        return { x: this.W / 2 + dx * s, y: this.H / 2 + dy * s, p: 1 };
      }
      const sinT = Math.sin(tilt);
      const cosT = Math.cos(tilt);
      const gap = (this.options.renderer.layerGapPx || 120) * clamp(s, 0.35, 1.5);
      const dz = z * gap * sinT;
      const p = clamp(1.0 + (dy * sinT * 0.00045) + z * 0.05, 0.72, 1.28);
      return {
        x: this.W / 2 + dx * s * p,
        y: this.H / 2 + dy * s * cosT * p - dz,
        p,
      };
    }

    _screenRadius(r) {
      const s = this.cam.scale;
      return clamp(r * Math.pow(s, 0.65), 1.4, r * 2.2);
    }

    _isLayerVisible(nd) {
      const z = nd.layerZ || 0;
      if (z === 0) return true;
      if (!this._effectiveElevationMode() && this.tilt <= 0.001) return false;
      const vis = this.options.renderer.layerVisibility;
      if (vis && nd.layerKey && vis[nd.layerKey] === false) return false;
      if (vis && vis[String(z)] === false) return false;
      return true;
    }

    _rendered(i) {
      const nd = this._nodes[i];
      return Boolean(nd && nd.visible && this._isLayerVisible(nd));
    }

    _effectiveNodeAlpha(i) {
      const nd = this._nodes[i];
      let a = nd.alpha;
      const z = nd.layerZ || 0;
      const focusZ = this.options.renderer.layerFocus;
      if (z !== 0) {
        const hoveredConn = this.hovered >= 0 && this.focusSet && this.focusSet.has(i);
        const selConn = this.selectedNodes.has(nd.id);
        if (i === this.hovered || hoveredConn || selConn) a = Math.max(a, 0.95);
        if (focusZ != null && z !== focusZ && i !== this.hovered && !hoveredConn) a *= 0.45;
        return clamp(a, 0, 1);
      }
      if (this._effectiveElevationMode() && focusZ != null && focusZ !== 0 && i !== this.hovered && !this.selectedNodes.has(nd.id)) {
        a *= 0.55;
      }
      if (this.focusAmount > 0 && this.focusSet && !this.focusSet.has(i)) {
        a *= lerp(1, this.options.renderer.contextAlpha, this.focusAmount);
      }
      return clamp(a, 0, 1);
    }

    // --- Frame Building & Drawing ---
    _getOrBuildOrganicHull(contourId, c, localMembers, wz, padWorld) {
      const worldX = this._morph ? this._morph.toX : this._posX;
      const worldY = this._morph ? this._morph.toY : this._posY;
      // Deterministic hash over sorted local member indices + IDs for O(1) cache validation.
      const sorted = localMembers.slice().sort((a, b) => a - b);
      let h = 2166136261 >>> 0;
      for (let k = 0; k < sorted.length; k++) {
        const li = sorted[k];
        h = Math.imul(h ^ li, 16777619) >>> 0;
        const id = this._nodeIds[li] || '';
        for (let ci = 0; ci < id.length; ci++) h = Math.imul(h ^ id.charCodeAt(ci), 16777619) >>> 0;
      }
      const membersHash = h >>> 0;
      const padKey = Math.round(padWorld * 10);
      const cached = this._hullCache.get(contourId);
      if (cached && cached.layoutVersion === this._layoutVersion && cached.membersHash === membersHash && cached.padKey === padKey) {
        return cached.hull;
      }

      const memberSet = new Set(sorted);
      const slotOf = new Map();
      const memberPts = new Array(sorted.length);
      let minX = Infinity;
      let maxX = -Infinity;
      let minY = Infinity;
      let maxY = -Infinity;
      for (let k = 0; k < sorted.length; k++) {
        const li = sorted[k];
        const wx = worldX[li];
        const wy = worldY[li];
        const r = this._nodes[li].radius || 6;
        slotOf.set(li, k);
        memberPts[k] = { x: wx, y: wy, r, id: this._nodeIds[li] };
        if (wx < minX) minX = wx;
        if (wx > maxX) maxX = wx;
        if (wy < minY) minY = wy;
        if (wy > maxY) maxY = wy;
      }

      // Collect non-member visible primary nodes inside generous bbox for Bubble Sets negative repulsion.
      const obstaclePts = [];
      const obsPad = 180;
      for (let li = 0; li < this._nodes.length; li++) {
        if (memberSet.has(li) || !this._rendered(li)) continue;
        const nd = this._nodes[li];
        if ((nd.layerZ || 0) !== (wz || 0)) continue;
        const wx = worldX[li];
        const wy = worldY[li];
        if (wx >= minX - obsPad && wx <= maxX + obsPad && wy >= minY - obsPad && wy <= maxY + obsPad) {
          obstaclePts.push({ x: wx, y: wy, r: nd.radius || 6 });
        }
      }

      // Gather real intra-unit edges so MST virtual backbone hugs actual graph structure.
      const intraEdges = [];
      for (let eIdx = 0; eIdx < this._edges.length; eIdx++) {
        const e = this._edges[eIdx];
        if (!e || e.isBridge || e.isVirtualGap || e.isUnitMetaBridge) continue;
        const sa = slotOf.get(e.fromLocal);
        const sb = slotOf.get(e.toLocal);
        if (sa !== undefined && sb !== undefined && sa !== sb) {
          intraEdges.push([sa, sb]);
        }
      }

      const hull = CG.buildOrganicHull(memberPts, obstaclePts, intraEdges, {
        padWorld,
        dashPeriod: c.dashPeriod || 0,
      });
      this._hullCache.set(contourId, {
        layoutVersion: this._layoutVersion,
        membersHash,
        padKey,
        hull,
      });
      return hull;
    }

    _resolveContours(sx, sy, sr, alpha, is25D) {
      const raw = (this.sceneSpec && Array.isArray(this.sceneSpec.contours)) ? this.sceneSpec.contours : [];
      const out = [];
      const s = this.cam.scale;
      const cosT = is25D ? Math.cos(this.tilt || 0) : 1;
      const canOrganic = typeof CG.buildOrganicHull === 'function';
      const morphFade = this._morph ? clamp((now() - this._morph.t0) / Math.max(1, this._morph.duration) * 1.4 - 0.35, 0.2, 1) : 1;

      for (let i = 0; i < raw.length; i++) {
        const c = raw[i];
        if (!c) continue;
        if (is25D && c.kind === 'plane_25d') continue;
        const contourId = c.id || ('contour_' + i);
        const kind = c.kind || 'unit_hull';
        const wantOrganic = canOrganic && (c.organic === true || kind === 'unit_hull' || kind === 'tension_cluster' || kind === 'search_backdrop');

        if (wantOrganic && Array.isArray(c.memberIdxs) && c.memberIdxs.length) {
          const wz = c.wz || 0;
          const localMembers = [];
          for (let m = 0; m < c.memberIdxs.length; m++) {
            const rawIdx = c.memberIdxs[m];
            const li = this._modelIdxToLocal.has(rawIdx) ? this._modelIdxToLocal.get(rawIdx) : rawIdx;
            if (li == null || li < 0 || li >= this._nodes.length || !this._rendered(li) || alpha[li] <= 0.01) continue;
            localMembers.push(li);
          }
          if (localMembers.length) {
            const padWorld = c.padWorld != null ? +c.padWorld : (c.padPx != null ? +c.padPx : 24);
            const hull = this._getOrBuildOrganicHull(contourId, c, localMembers, wz, padWorld);
            if (hull && hull.pts && hull.count >= 3) {
              const count = hull.count;
              const scrPts = new Float32Array(count * 2);
              let minX = Infinity;
              let maxX = -Infinity;
              let minY = Infinity;
              let maxY = -Infinity;
              const effZ = wz + this._diveShiftZ;
              for (let k = 0; k < count; k++) {
                const wx = hull.pts[k * 2];
                const wy = hull.pts[k * 2 + 1];
                let px;
                let py;
                if (is25D) {
                  const pr = this._project(wx, wy, effZ);
                  px = pr.x;
                  py = pr.y;
                } else {
                  px = (wx - this.cam.x) * s + this.W * 0.5;
                  py = (wy - this.cam.y) * s + this.H * 0.5;
                }
                scrPts[k * 2] = px;
                scrPts[k * 2 + 1] = py;
                if (px < minX) minX = px;
                if (px > maxX) maxX = px;
                if (py < minY) minY = py;
                if (py > maxY) maxY = py;
              }
              let perim = 0;
              for (let k = 0; k < count; k++) {
                const kn = (k + 1) % count;
                perim += Math.hypot(scrPts[kn * 2] - scrPts[k * 2], scrPts[kn * 2 + 1] - scrPts[k * 2 + 1]);
              }
              const dashPeriod = c.dashPeriod != null ? +c.dashPeriod : 0;
              const effDash = CG.computeSeamlessDash ? CG.computeSeamlessDash(perim, dashPeriod) : dashPeriod;
              const projPt = (wx, wy) => is25D ? this._project(wx, wy, effZ) : { x: (wx - this.cam.x) * s + this.W * 0.5, y: (wy - this.cam.y) * s + this.H * 0.5 };
              const crest = projPt(hull.crestX, hull.crestY);
              const crestCandidates = Array.isArray(hull.crestCandidates)
                ? hull.crestCandidates.map((pt) => {
                  const p = projPt(pt[0], pt[1]);
                  return [p.x, p.y];
                })
                : [[crest.x, crest.y]];

              let fillRgba = c.fillRgba ? normalizeRgba(c.fillRgba, [0, 0, 0, 0]) : [0, 0, 0, 0];
              let strokeRgba = c.strokeRgba ? normalizeRgba(c.strokeRgba, [0, 0, 0, 0]) : [0, 0, 0, 0];
              if (kind === 'unit_hull' && c.fadeFillOnZoom !== false && s >= 0.9 && fillRgba[3] > 0) {
                const fade = clamp(1 - (s - 0.9) / 0.7, 0.15, 1);
                fillRgba = [fillRgba[0], fillRgba[1], fillRgba[2], fillRgba[3] * fade];
              }
              if (morphFade < 0.999) {
                fillRgba = [fillRgba[0], fillRgba[1], fillRgba[2], fillRgba[3] * morphFade];
                strokeRgba = [strokeRgba[0], strokeRgba[1], strokeRgba[2], strokeRgba[3] * morphFade];
              }

              out.push({
                id: contourId,
                kind,
                isOrganic: true,
                hoverOnly: Boolean(c.hoverOnly),
                unitId: c.unitId != null ? c.unitId : (c.badge && c.badge.unitId != null ? c.badge.unitId : null),
                pts: scrPts,
                count,
                triIndices: hull.triIndices,
                minX,
                maxX,
                minY,
                maxY,
                cx: (minX + maxX) * 0.5,
                cy: (minY + maxY) * 0.5,
                halfW: Math.max(1, (maxX - minX) * 0.5),
                halfH: Math.max(1, (maxY - minY) * 0.5),
                cornerR: 0,
                crestX: crest.x,
                crestY: crest.y,
                crestCandidates,
                strokeWidth: c.strokeWidth != null ? +c.strokeWidth : 1,
                dashPeriod,
                effDash,
                angleRad: 0,
                fillRgba,
                strokeRgba,
                pass: c.pass || 0,
                badge: c.badge || null,
                area: hull.area,
                aabbArea: hull.aabbArea,
                method: hull.method,
              });
              continue;
            }
          }
          // Skip organic contour cleanly if no valid member points produced a hull.
          if (c.organic === true && !((+c.halfW) > 0 && (+c.halfH) > 0)) continue;
        }

        let cx;
        let cy;
        let halfW;
        let halfH;
        let cornerR = c.cornerR != null ? +c.cornerR : 14;

        if (Array.isArray(c.memberIdxs) && c.memberIdxs.length) {
          let minX = Infinity;
          let maxX = -Infinity;
          let minY = Infinity;
          let maxY = -Infinity;
          let count = 0;
          for (let m = 0; m < c.memberIdxs.length; m++) {
            const rawIdx = c.memberIdxs[m];
            const li = this._modelIdxToLocal.has(rawIdx) ? this._modelIdxToLocal.get(rawIdx) : rawIdx;
            if (li == null || li < 0 || li >= this._nodes.length || !this._rendered(li) || alpha[li] <= 0.01) continue;
            const r = sr[li] || 4;
            if (sx[li] - r < minX) minX = sx[li] - r;
            if (sx[li] + r > maxX) maxX = sx[li] + r;
            if (sy[li] - r < minY) minY = sy[li] - r;
            if (sy[li] + r > maxY) maxY = sy[li] + r;
            count++;
          }
          if (!count) continue;
          const pad = c.padPx != null ? +c.padPx : 24;
          cx = (minX + maxX) * 0.5;
          cy = (minY + maxY) * 0.5;
          halfW = Math.max(18, (maxX - minX) * 0.5 + pad);
          halfH = Math.max(18, (maxY - minY) * 0.5 + pad);
        } else if (c.space === 'screen') {
          cx = c.cx != null ? +c.cx : (c.x || 0);
          cy = c.cy != null ? +c.cy : (c.y || 0);
          halfW = +c.halfW || 0;
          halfH = +c.halfH || 0;
        } else if (kind === 'unit_supernode') {
          const wx = c.wx != null ? +c.wx : (c.cx || 0);
          const wy = c.wy != null ? +c.wy : (c.cy || 0);
          const wz = c.wz || 0;
          const pr = is25D ? this._project(wx, wy, wz + this._diveShiftZ) : this._project(wx, wy, 0);
          cx = pr.x;
          cy = pr.y;
          const rad = clamp((c.halfW || 84) * s * pr.p, 28, 128);
          halfW = rad;
          halfH = rad;
          cornerR = rad;
        } else {
          const wx = c.wx != null ? +c.wx : (c.cx || 0);
          const wy = c.wy != null ? +c.wy : (c.cy || 0);
          const wz = c.wz || 0;
          const pr = is25D ? this._project(wx, wy, wz + this._diveShiftZ) : this._project(wx, wy, 0);
          cx = pr.x;
          cy = pr.y;
          const isCircle = kind === 'ring_guide' || (Math.abs((c.halfW || 0) - (c.halfH || 0)) < 0.01 && Math.abs((c.cornerR || 0) - (c.halfW || 0)) < 0.01);
          halfW = (+c.halfW || 0) * s * pr.p;
          halfH = (+c.halfH || 0) * s * (isCircle ? pr.p : cosT * pr.p);
          cornerR = isCircle ? halfW : clamp(cornerR * s, 4, Math.min(halfW, halfH));
        }

        if (halfW <= 0 || halfH <= 0) continue;

        const fillRgba = c.fillRgba ? normalizeRgba(c.fillRgba, [0, 0, 0, 0]) : [0, 0, 0, 0];
        const strokeRgba = c.strokeRgba ? normalizeRgba(c.strokeRgba, [0, 0, 0, 0]) : [0, 0, 0, 0];

        out.push({
          id: contourId,
          kind,
          isOrganic: false,
          hoverOnly: Boolean(c.hoverOnly),
          unitId: c.unitId != null ? c.unitId : (c.badge && c.badge.unitId != null ? c.badge.unitId : null),
          cx,
          cy,
          halfW,
          halfH,
          cornerR: Math.min(cornerR, Math.min(halfW, halfH)),
          strokeWidth: c.strokeWidth != null ? +c.strokeWidth : 1,
          dashPeriod: c.dashPeriod != null ? +c.dashPeriod : 0,
          angleRad: c.angleRad || 0,
          fillRgba,
          strokeRgba,
          pass: c.pass || 0,
          badge: c.badge || null,
        });
      }
      return out;
    }

    _pushNodeAndRings(frame, i, sx, sy, sr, alpha, ringColour, forceCircle) {
      const x = sx[i];
      const y = sy[i];
      const r = sr[i];
      if (x < -r - 16 || x > this.W + r + 16 || y < -r - 16 || y > this.H + r + 16) return;
      const nd = this._nodes[i];
      const shape = forceCircle ? SHAPE_CIRCLE : nd.shape;
      frame.pushNode(x, y, r, shape, nd.colorRgba, alpha[i], 0, 0, 0);

      // Declarative ring / tension double-ring from SceneSpec
      if (nd.ring) {
        const rg = nd.ring;
        const ringShape = rg.isTensionDouble ? SHAPE_TENSION_RING : SHAPE_RING;
        const ringR = r + (rg.radiusOffset != null ? +rg.radiusOffset : 2.6);
        const ringCol = normalizeRgba(rg.colorRgba || rg.color, nd.colorRgba);
        const ringAlpha = rg.alpha != null ? +rg.alpha : Math.min(1, alpha[i] + 0.15);
        frame.pushNode(x, y, ringR, ringShape, ringCol, ringAlpha, rg.width || 1.5, rg.gapPx || 0, rg.dashPeriod || 0);
      }

      // Selection halo
      if (this.selectedNodes.has(nd.id) && !(nd.ring && nd.ring.isTensionDouble)) {
        frame.pushNode(x, y, r + 2.8, SHAPE_RING, ringColour, Math.min(1, alpha[i] + 0.25), 1.6, 0, 0);
      }

      // Hover & neighbor focus halo
      const ringAnim = this._ringAnim[i] || 0;
      if (ringAnim > 0.01) {
        frame.pushNode(x, y, r + 2 + ringAnim * 2.5, SHAPE_RING, nd.colorRgba, ringAnim, 1.3, 0, 0);
      } else if (this.focusAmount > 0.01 && this.focusSet && this.focusSet.has(i)) {
        frame.pushNode(x, y, r + 2.2, SHAPE_RING, ringColour, this.focusAmount * 0.85, 1.0, 0, 0);
      }
    }

    _pushEdgeToFrame(frame, e, sx, sy, sr, alpha, time, flowOn, packets, is25D) {
      const a = e.fromLocal;
      const b = e.toLocal;
      const x0 = sx[a];
      const y0 = sy[a];
      const x1 = sx[b];
      const y1 = sy[b];
      const pad = Math.abs(e.curveOffsetPx || 0) + 16;
      if ((x0 < -pad && x1 < -pad) || (x0 > this.W + pad && x1 > this.W + pad) ||
        (y0 < -pad && y1 < -pad) || (y0 > this.H + pad && y1 > this.H + pad)) {
        return;
      }

      let a0 = e.alpha * Math.min(alpha[a], alpha[b]);
      const hot = (this.hoveredEdgeId != null && e.id === this.hoveredEdgeId) ||
        (this.focusAmount > 0 && this.hovered >= 0 && (a === this.hovered || b === this.hovered));
      if (this.focusAmount > 0 && this.hovered >= 0 && a !== this.hovered && b !== this.hovered && e.pass === 0) {
        a0 *= lerp(1, this.options.renderer.contextAlpha * 0.65, this.focusAmount);
      }
      if (hot) a0 = Math.max(a0, 0.88);
      const width = Math.max(0.5, e.width * this.options.renderer.edgeWidthScale * (hot ? 1.2 : 1));
      if (a0 <= 0.004 || width <= 0) return;

      // Quadratic Bezier control point
      let cx = (x0 + x1) * 0.5;
      let cy = (y0 + y1) * 0.5;
      let isCurved = false;
      if (e.ctrlWorldX != null && e.ctrlWorldY != null) {
        const pr = this._project(e.ctrlWorldX, e.ctrlWorldY, is25D ? this._diveShiftZ : 0);
        cx = pr.x;
        cy = pr.y;
        isCurved = Math.abs(cx - (x0 + x1) * 0.5) >= 0.25 || Math.abs(cy - (y0 + y1) * 0.5) >= 0.25;
      } else if (e.curveOffsetPx && Math.abs(e.curveOffsetPx) >= 0.25) {
        const dx = x1 - x0;
        const dy = y1 - y0;
        const len = Math.hypot(dx, dy);
        if (len > 1) {
          const boundOffset = Math.sign(e.curveOffsetPx) * Math.min(Math.abs(e.curveOffsetPx), len * 0.14);
          const nx = -dy / len;
          const ny = dx / len;
          cx += nx * boundOffset;
          cy += ny * boundOffset;
          isCurved = Math.abs(boundOffset) >= 0.25;
        }
      }

      frame.pushEdge(x0, y0, x1, y1, width, e.dashOn, e.c0Rgba, a0, e.c1Rgba, a0, cx, cy, e.dashGap, 0);

      this._renderedEdges.push({
        id: e.id,
        fromIdx: a,
        toIdx: b,
        x0,
        y0,
        cx,
        cy,
        x1,
        y1,
        isCurved,
        width,
        alpha: a0,
        c0: e.c0Rgba,
        c1: e.c1Rgba,
        arrow: e.arrow,
        arrowColor: e.c1Rgba,
        targetR: sr[b] || 4,
        predicateLabel: e.predicateLabel,
        label: e.label,
        labelColor: e.labelColor,
        isContradiction: e.isContradiction,
        isVirtualGap: e.isVirtualGap,
        pass: e.pass,
      });

      if (flowOn && e.flowPacket && a !== b && a0 > 0.06) {
        const t = (time * this.options.renderer.flowSpeed + hashUnit(e.id, 41)) % 1;
        const pt = isCurved ? quadBezierPoint(x0, y0, cx, cy, x1, y1, t) : { x: lerp(x0, x1, t), y: lerp(y0, y1, t) };
        const pc = mixColor(e.c0Rgba, e.c1Rgba, t);
        packets.push(pt.x, pt.y, hot ? 1.6 : 1.15, mixColor(pc, [1, 1, 1, 1], 0.28), Math.min(1, a0 * 1.55 + 0.08));
      }
    }

    _draw(time) {
      const frame = this.frame;
      const n = this._nodes.length;
      frame.reset();
      frame.time = time || 0;
      this._renderedEdges = [];
      this._projectedPlanes = [];

      const is25D = Boolean(this._effectiveElevationMode() || this.tilt > 0.001);
      if (!this._screen || this._screen.sx.length !== n) {
        this._screen = {
          sx: new Float32Array(n),
          sy: new Float32Array(n),
          sr: new Float32Array(n),
          alpha: new Float32Array(n),
          layerZ: new Float32Array(n),
        };
      }
      const { sx, sy, sr, alpha, layerZ } = this._screen;
      alpha.fill(0);

      for (let i = 0; i < n; i++) {
        if (!this._rendered(i)) continue;
        const nd = this._nodes[i];
        const z = nd.layerZ || 0;
        layerZ[i] = z;
        if (is25D) {
          const pr = this._project(this._posX[i], this._posY[i], z + this._diveShiftZ);
          sx[i] = pr.x;
          sy[i] = pr.y;
          sr[i] = this._screenRadius(nd.radius) * clamp(pr.p, 0.8, 1.15);
        } else {
          sx[i] = (this._posX[i] - this.cam.x) * this.cam.scale + this.W / 2;
          sy[i] = (this._posY[i] - this.cam.y) * this.cam.scale + this.H / 2;
          sr[i] = this._screenRadius(nd.radius);
        }
        alpha[i] = this._effectiveNodeAlpha(i);
      }

      const resolvedContours = this._resolveContours(sx, sy, sr, alpha, is25D);
      this._resolvedContours = resolvedContours;

      const flowOn = this._ambient() && this.options.renderer.flowSpeed > 0;
      const ringColour = parseColor(this._defaultFontColor || '#1f2328');

      if (!is25D) {
        this._buildFlat2DPasses(frame, resolvedContours, sx, sy, sr, alpha, ringColour, time, flowOn);
      } else {
        this._buildElevated25DPasses(frame, resolvedContours, sx, sy, sr, alpha, layerZ, ringColour, time, flowOn);
      }

      this.renderer.draw(frame);
      this._drawOverlay(sx, sy, sr, alpha);
    }

    _pushContourToFrame(frame, c) {
      const isHoverUnit = this._hoverUnitId != null && c.unitId != null && Number(c.unitId) === Number(this._hoverUnitId);
      if (c.hoverOnly && !isHoverUnit) return;
      let fillRgba = c.fillRgba;
      let strokeRgba = c.strokeRgba;
      let strokeWidth = c.strokeWidth;
      if (c.kind === 'unit_hull' && isHoverUnit) {
        if (c.hoverOnly) {
          fillRgba = [fillRgba[0], fillRgba[1], fillRgba[2], Math.min(0.14, Math.max(0.06, (fillRgba[3] || 0.09) * 0.85))];
          strokeRgba = [strokeRgba[0], strokeRgba[1], strokeRgba[2], Math.min(0.68, Math.max(0.32, (strokeRgba[3] || 0.48) * 0.9))];
          strokeWidth = Math.max(1.2, (strokeWidth || 1.6) * 0.9);
        } else {
          fillRgba = [fillRgba[0], fillRgba[1], fillRgba[2], Math.min(0.28, (fillRgba[3] || 0.08) * 1.35)];
          strokeRgba = [strokeRgba[0], strokeRgba[1], strokeRgba[2], Math.min(0.95, (strokeRgba[3] || 0.45) * 1.25)];
          strokeWidth = (strokeWidth || 1.4) + 0.5;
        }
      }
      if (c.isOrganic && c.pts && c.count >= 3) {
        frame.pushHull(c.pts, c.count, c.triIndices, fillRgba, strokeRgba, strokeWidth, c.effDash || 0);
        return;
      }
      if (c.kind === 'unit_supernode') {
        const baseA = fillRgba[3] != null ? fillRgba[3] : 0.08;
        const outerCol = [fillRgba[0], fillRgba[1], fillRgba[2], baseA * 0.18];
        const innerCol = [fillRgba[0], fillRgba[1], fillRgba[2], baseA * 0.38];
        frame.pushContour(c.cx, c.cy, c.halfW + 18, c.halfH + 18, c.cornerR + 18, 0, 0, 0, outerCol, [0, 0, 0, 0]);
        frame.pushContour(c.cx, c.cy, c.halfW + 8, c.halfH + 8, c.cornerR + 8, 0, 0, 0, innerCol, [0, 0, 0, 0]);
      }
      frame.pushContour(c.cx, c.cy, c.halfW, c.halfH, c.cornerR, strokeWidth, c.dashPeriod, c.angleRad, fillRgba, strokeRgba);
    }

    _buildFlat2DPasses(frame, contours, sx, sy, sr, alpha, ringColour, time, flowOn) {
      const n = this._nodes.length;
      for (let passIdx = 0; passIdx <= 1; passIdx++) {
        const pass = frame.beginPass();
        for (let i = 0; i < contours.length; i++) {
          const c = contours[i];
          if ((c.pass || 0) !== passIdx) continue;
          this._pushContourToFrame(frame, c);
        }
        const packets = [];
        for (let k = 0; k < this._edges.length; k++) {
          const e = this._edges[k];
          if (!e.visible || e.isBridge || (e.pass || 0) !== passIdx) continue;
          if (!this._rendered(e.fromLocal) || !this._rendered(e.toLocal)) continue;
          this._pushEdgeToFrame(frame, e, sx, sy, sr, alpha, time, flowOn, packets, false);
        }
        for (let p = 0; p < packets.length; p += 5) {
          frame.pushNode(packets[p], packets[p + 1], packets[p + 2], SHAPE_CIRCLE, packets[p + 3], packets[p + 4], 0, 0, 0);
        }
        for (let i = 0; i < n; i++) {
          const nd = this._nodes[i];
          if (!this._rendered(i) || alpha[i] <= 0.004 || (nd.pass || 0) !== passIdx) continue;
          this._pushNodeAndRings(frame, i, sx, sy, sr, alpha, ringColour, false);
        }
        frame.endPass(pass);
      }
    }

    _buildElevated25DPasses(frame, contours, sx, sy, sr, alpha, layerZ, ringColour, time, flowOn) {
      const n = this._nodes.length;
      const pTheme = this._planeTheme || { realColor: [0.04, 0.41, 0.85, 1], fictionalColor: [0.75, 0.22, 0.54, 1], borderColor: [0.8, 0.84, 0.88, 1] };

      // Collect visible remote plane groups (z != 0) and primary nodes (z == 0)
      const planeMap = new Map();
      const primaryNodes = [];
      for (let i = 0; i < n; i++) {
        if (!this._rendered(i) || alpha[i] <= 0.004) continue;
        const z = layerZ[i];
        if (z === 0) {
          primaryNodes.push(i);
          continue;
        }
        const nd = this._nodes[i];
        const key = nd.layerKey || ('z:' + z);
        let pl = planeMap.get(key);
        if (!pl) {
          pl = {
            key,
            z,
            effZ: z + this._diveShiftZ,
            worldview: nd.worldview || (z < 0 ? 'fictional' : 'real'),
            themeLabel: nd.themeLabel || '',
            nodes: [],
            edges: [],
            minX: Infinity,
            maxX: -Infinity,
            minY: Infinity,
            maxY: -Infinity,
          };
          planeMap.set(key, pl);
        }
        pl.nodes.push(i);
        const wx = this._posX[i];
        const wy = this._posY[i];
        if (wx < pl.minX) pl.minX = wx;
        if (wx > pl.maxX) pl.maxX = wx;
        if (wy < pl.minY) pl.minY = wy;
        if (wy > pl.maxY) pl.maxY = wy;
      }

      for (const pl of planeMap.values()) {
        const cx = (pl.minX + pl.maxX) * 0.5;
        const cy = (pl.minY + pl.maxY) * 0.5;
        const halfW = Math.max(90, (pl.maxX - pl.minX) * 0.5 + 54);
        const halfH = Math.max(70, (pl.maxY - pl.minY) * 0.5 + 44);
        pl.corners = [
          this._project(cx - halfW, cy - halfH, pl.effZ),
          this._project(cx + halfW, cy - halfH, pl.effZ),
          this._project(cx + halfW, cy + halfH, pl.effZ),
          this._project(cx - halfW, cy + halfH, pl.effZ),
        ];
        pl.focused = this.options.renderer.layerFocus != null && pl.z === this.options.renderer.layerFocus;
        pl.accentColor = pl.worldview === 'fictional' ? pTheme.fictionalColor : pTheme.realColor;
        this._projectedPlanes.push(pl);
      }

      const lowerPlanes = [...planeMap.values()].filter(p => p.z < 0).sort((a, b) => a.z - b.z);
      const upperPlanes = [...planeMap.values()].filter(p => p.z > 0).sort((a, b) => a.z - b.z);

      const primaryEdges = [];
      const lowerBridges = [];
      const upperBridges = [];
      for (let k = 0; k < this._edges.length; k++) {
        const e = this._edges[k];
        if (!e.visible || !this._rendered(e.fromLocal) || !this._rendered(e.toLocal)) continue;
        const za = layerZ[e.fromLocal];
        const zb = layerZ[e.toLocal];
        if (e.isBridge || za !== zb) {
          const rz = za !== 0 ? za : zb;
          if (rz < 0) lowerBridges.push(e);
          else upperBridges.push(e);
        } else if (za === 0) {
          primaryEdges.push(e);
        } else {
          const nd = this._nodes[e.fromLocal];
          const pl = planeMap.get(nd.layerKey || ('z:' + za));
          if (pl) pl.edges.push(e);
        }
      }

      const drawRemotePlanePass = pl => {
        const pass = frame.beginPass();
        const borderCol = mixColor(pTheme.borderColor, pl.accentColor, pl.focused ? 0.65 : 0.35);
        const borderAlpha = pl.focused ? 0.55 : 0.28;
        const c = pl.corners;
        for (let q = 0; q < 4; q++) {
          const p0 = c[q];
          const p1 = c[(q + 1) % 4];
          frame.pushEdge(p0.x, p0.y, p1.x, p1.y, pl.focused ? 1.4 : 1.0, 0, borderCol, borderAlpha, borderCol, borderAlpha);
        }
        const remPackets = [];
        for (let i = 0; i < pl.edges.length; i++) {
          this._pushEdgeToFrame(frame, pl.edges[i], sx, sy, sr, alpha, time, flowOn, remPackets, true);
        }
        for (let p = 0; p < remPackets.length; p += 5) {
          frame.pushNode(remPackets[p], remPackets[p + 1], 1.0, SHAPE_CIRCLE, remPackets[p + 3], remPackets[p + 4], 0, 0, 0);
        }
        for (let i = 0; i < pl.nodes.length; i++) {
          this._pushNodeAndRings(frame, pl.nodes[i], sx, sy, sr, alpha, ringColour, true);
        }
        frame.endPass(pass);
      };

      const drawBridgePass = bridges => {
        if (!bridges.length) return;
        const pass = frame.beginPass();
        const bPackets = [];
        for (let i = 0; i < bridges.length; i++) {
          const e = bridges[i];
          const a = e.fromLocal;
          const b = e.toLocal;
          const x0 = sx[a];
          const y0 = sy[a];
          const x1 = sx[b];
          const y1 = sy[b];
          const meta = e.bridgeMeta || {};
          const srcWv = meta.sourceWorldview || (layerZ[a] < 0 ? 'fictional' : 'real');
          const tgtWv = meta.targetWorldview || (layerZ[b] < 0 ? 'fictional' : 'real');
          const c0 = srcWv === 'fictional' ? pTheme.fictionalColor : pTheme.realColor;
          const c1 = tgtWv === 'fictional' ? pTheme.fictionalColor : pTheme.realColor;
          const hot = this.selectedEdges.has(e.id) || (this.hovered >= 0 && (a === this.hovered || b === this.hovered)) ||
            this.selectedNodes.has(this._nodeIds[a]) || this.selectedNodes.has(this._nodeIds[b]);
          const a0 = hot ? 0.95 : 0.72;
          const width = hot ? 2.2 : 1.5;
          frame.pushEdge(x0, y0, x1, y1, width, 6, c0, a0, c1, a0, null, null, 6, 0);
          this._renderedEdges.push({
            id: e.id, fromIdx: a, toIdx: b, x0, y0, cx: (x0 + x1) * 0.5, cy: (y0 + y1) * 0.5, x1, y1,
            isCurved: false, width, alpha: a0, c0, c1, arrow: e.arrow, arrowColor: c1,
            targetR: sr[b] || 4, predicateLabel: e.predicateLabel, label: e.label, labelColor: e.labelColor,
            isContradiction: false, isVirtualGap: false, pass: 1,
          });
          if (flowOn && a !== b) {
            const t = (time * (this.options.renderer.flowSpeed * 1.15) + hashUnit(e.id, 41)) % 1;
            const pc = mixColor(c0, c1, t);
            bPackets.push(lerp(x0, x1, t), lerp(y0, y1, t), hot ? 2.1 : 1.6, mixColor(pc, [1, 1, 1, 1], 0.3), Math.min(1, a0 + 0.15));
          }
        }
        for (let p = 0; p < bPackets.length; p += 5) {
          frame.pushNode(bPackets[p], bPackets[p + 1], bPackets[p + 2], SHAPE_CIRCLE, bPackets[p + 3], bPackets[p + 4], 0, 0, 0);
        }
        frame.endPass(pass);
      };

      // Stage 1: Lower remote planes (z < 0, farthest to nearest)
      for (const pl of lowerPlanes) drawRemotePlanePass(pl);
      // Stage 2: Lower oblique 3D bridge beams
      drawBridgePass(lowerBridges);
      // Stage 3: Primary active plane (z = 0), Pass 0 then Pass 1
      for (let passIdx = 0; passIdx <= 1; passIdx++) {
        const priPass = frame.beginPass();
        for (let i = 0; i < contours.length; i++) {
          const c = contours[i];
          if ((c.pass || 0) !== passIdx) continue;
          this._pushContourToFrame(frame, c);
        }
        const priPackets = [];
        for (let i = 0; i < primaryEdges.length; i++) {
          const e = primaryEdges[i];
          if ((e.pass || 0) !== passIdx) continue;
          this._pushEdgeToFrame(frame, e, sx, sy, sr, alpha, time, flowOn, priPackets, true);
        }
        for (let p = 0; p < priPackets.length; p += 5) {
          frame.pushNode(priPackets[p], priPackets[p + 1], priPackets[p + 2], SHAPE_CIRCLE, priPackets[p + 3], priPackets[p + 4], 0, 0, 0);
        }
        for (let i = 0; i < primaryNodes.length; i++) {
          const idx = primaryNodes[i];
          if ((this._nodes[idx].pass || 0) !== passIdx) continue;
          this._pushNodeAndRings(frame, idx, sx, sy, sr, alpha, ringColour, false);
        }
        frame.endPass(priPass);
      }
      // Stage 4: Upper oblique 3D bridge beams
      drawBridgePass(upperBridges);
      // Stage 5: Upper remote planes (z > 0, nearest to farthest)
      for (const pl of upperPlanes) drawRemotePlanePass(pl);
    }

    _drawOverlay(sx, sy, sr, alpha) {
      this._fitInsets();
      const hoverNeighbors = this.focusAmount > 0.5 ? this.focusSet : null;
      const overlayNodes = new Array(this._nodes.length);
      for (let i = 0; i < this._nodes.length; i++) {
        const nd = this._nodes[i];
        overlayNodes[i] = {
          idx: i,
          id: nd.id,
          visible: this._rendered(i),
          sx: sx[i],
          sy: sy[i],
          sr: sr[i],
          alpha: alpha[i],
          label: nd.label,
          labelPriority: nd.labelPriority,
          labelFontSize: nd.labelFontSize,
          labelBold: nd.labelBold,
          labelMaxLines: nd.labelMaxLines,
          fontColor: nd.fontColor,
          degree: nd.degree,
          trailIndex: nd.trailIndex,
          isHovered: i === this.hovered,
          isSelected: this.selectedNodes.has(nd.id),
          isNearHover: Boolean(hoverNeighbors && hoverNeighbors.has(i)),
          isAnchor: nd.isAnchor,
          isHub: nd.isHub,
          isLit: nd.isLit,
          isRemoteAnchor: nd.isRemoteAnchor,
        };
      }
      this.overlay.draw({
        W: this.W,
        H: this.H,
        dpr: this.dpr,
        scale: this.cam.scale,
        lodMode: this._lodMode,
        sceneSpec: this.sceneSpec,
        nodes: overlayNodes,
        renderedEdges: this._renderedEdges,
        resolvedContours: this._resolvedContours,
        projectedPlanes: this._projectedPlanes,
        avoidRects: this._avoidRects,
        hoveredNodeIdx: this.hovered,
        hoveredEdgeId: this.hoveredEdgeId,
        hoverUnitId: this._hoverUnitId,
        focusAmount: this.focusAmount,
        hoverLabelScale: this.options.renderer.hoverLabelScale,
        maxLabels: this.options.renderer.maxLabels,
        labelZoom: this.options.renderer.labelZoom,
        labelMaxChars: this.options.renderer.labelMaxChars,
        labelFont: this.options.renderer.labelFont,
        haloColor: this._haloColor,
        defaultFontColor: this._defaultFontColor,
        planeTheme: this._planeTheme,
        projectFn: (wx, wy, wz) => this._project(wx, wy, wz || 0),
      });
    }

    // --- Input, Hit-Testing & Events ---
    _bindInput() {
      const el = this.container;
      this._h = {
        down: e => this._onDown(e),
        move: e => this._onMove(e),
        up: e => this._onUp(e, false),
        cancel: e => this._onUp(e, true),
        leave: e => this._onLeave(e),
        wheel: e => this._onWheel(e),
        dblclick: e => this._onDblClick(e),
      };
      el.addEventListener('pointerdown', this._h.down);
      el.addEventListener('pointermove', this._h.move);
      el.addEventListener('pointerup', this._h.up);
      el.addEventListener('pointercancel', this._h.cancel);
      el.addEventListener('pointerleave', this._h.leave);
      el.addEventListener('wheel', this._h.wheel, { passive: false });
      el.addEventListener('dblclick', this._h.dblclick);
    }

    _onDblClick(e) {
      const p = this._local(e);
      const node = this._hitNode(p.x, p.y, 8);
      if (node >= 0) {
        const nd = this._nodes[node];
        this.emit('nodeDblClick', {
          entityId: this._nodeIds[node],
          unitId: nd ? nd.supernodeUnitId : null,
          event: { srcEvent: e },
          pointer: this._pointerPayload(p),
        });
        return;
      }
      const contour = this._hitContour(p.x, p.y);
      if (contour && contour.unitId != null) {
        this.emit('unitDblClick', {
          unitId: contour.unitId,
          contourId: contour.id,
          event: { srcEvent: e },
          pointer: this._pointerPayload(p),
        });
      }
    }

    _local(e) {
      const r = this.container.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    }

    _pointerPayload(p) {
      return { DOM: { x: p.x, y: p.y }, canvas: this.DOMtoCanvas(p) };
    }

    _hitNode(x, y, slop) {
      if (!this._screen) return -1;
      const { sx, sy, sr, layerZ } = this._screen;
      const is25D = Boolean(this._effectiveElevationMode() || this.tilt > 0.001);
      let bestPrimary = -1;
      let bestPrimaryD = Infinity;
      let bestPrimaryPass = -1;
      let bestRemote = -1;
      let bestRemoteD = Infinity;
      for (let i = 0; i < this._nodes.length; i++) {
        if (!this._rendered(i) || i >= sx.length) continue;
        const d = Math.hypot(sx[i] - x, sy[i] - y) - sr[i];
        if (d > slop) continue;
        const z = layerZ ? layerZ[i] : 0;
        if (z === 0) {
          const pass = this._nodes[i].pass || 0;
          if (pass > bestPrimaryPass || (pass === bestPrimaryPass && d < bestPrimaryD)) {
            bestPrimaryPass = pass;
            bestPrimaryD = d;
            bestPrimary = i;
          }
        } else if (is25D) {
          if (d < bestRemoteD) {
            bestRemoteD = d;
            bestRemote = i;
          }
        }
      }
      return bestPrimary >= 0 ? bestPrimary : bestRemote;
    }

    _hitEdge(x, y) {
      if (!this._renderedEdges || !this._renderedEdges.length) return null;
      let best = null;
      let bestD = 6;
      for (let i = this._renderedEdges.length - 1; i >= 0; i--) {
        const e = this._renderedEdges[i];
        const d = e.isCurved
          ? distToQuadBezier(x, y, e.x0, e.y0, e.cx, e.cy, e.x1, e.y1)
          : distToSegment(x, y, e.x0, e.y0, e.x1, e.y1);
        if (d < bestD) {
          bestD = d;
          best = e.id;
        }
      }
      return best;
    }

    _updateCursor(hitN, hitE, hoverContour) {
      if (hitN >= 0 || hitE != null) {
        this.container.style.cursor = 'pointer';
      } else if (hoverContour != null) {
        this.container.style.cursor = hoverContour.kind === 'unit_hull' ? 'zoom-in' : 'pointer';
      } else {
        this.container.style.cursor = '';
      }
    }

    _hitContour(x, y) {
      if (!this._resolvedContours || !this._resolvedContours.length) return null;
      const badgeRects = this.overlay && Array.isArray(this.overlay._unitBadgeRects) ? this.overlay._unitBadgeRects : null;
      if (badgeRects && badgeRects.length) {
        for (let i = badgeRects.length - 1; i >= 0; i--) {
          const br = badgeRects[i];
          if (x >= br.x && x <= br.x + br.w && y >= br.y && y <= br.y + br.h) {
            const match = this._resolvedContours.find(c => c.id === br.contourId);
            if (match) return match;
          }
        }
      }
      for (let i = this._resolvedContours.length - 1; i >= 0; i--) {
        const c = this._resolvedContours[i];
        if (c.kind === 'ring_guide' || c.kind === 'focus_backdrop' || c.kind === 'search_backdrop') continue;
        if (c.kind === 'unit_supernode') {
          if (Math.hypot(x - c.cx, y - c.cy) <= c.halfW + 4) return c;
          continue;
        }
        if (c.pts && c.count >= 3 && typeof CG.pointInPolygon === 'function') {
          if (x < c.minX || x > c.maxX || y < c.minY || y > c.maxY) continue;
          if (CG.pointInPolygon(x, y, c.pts, c.count)) return c;
          continue;
        }
        if (Math.abs(x - c.cx) <= c.halfW && Math.abs(y - c.cy) <= c.halfH) return c;
      }
      return null;
    }

    _setHover(nodeIdx, edgeId, p, silent) {
      const prevNode = this.hovered;
      const prevId = this.hoverId;
      const prevEdge = this.hoveredEdgeId;
      if (nodeIdx === prevNode && edgeId === prevEdge) return;

      if (prevNode >= 0 && prevNode !== nodeIdx && !silent) {
        const blurPayload = { entityId: prevId, node: prevId, pointer: p ? this._pointerPayload(p) : null };
        this.emit('blur', blurPayload);
        this.emit('nodeBlur', blurPayload);
      }
      this.hovered = nodeIdx;
      this.hoverId = nodeIdx >= 0 ? this._nodeIds[nodeIdx] : null;
      this.hoveredEdgeId = nodeIdx >= 0 ? null : edgeId;

      if (nodeIdx >= 0) {
        const set = new Set([nodeIdx]);
        const nbs = this._neighbors.get(this.hoverId);
        if (nbs) {
          for (const nb of nbs) {
            const j = this._nodeIndex.get(nb);
            if (j !== undefined) set.add(j);
          }
        }
        this.focusSet = set;
        if (prevNode !== nodeIdx && !silent) {
          const hovPayload = { entityId: this.hoverId, node: this.hoverId, edgeId: null, pointer: p ? this._pointerPayload(p) : null };
          this.emit('hover', hovPayload);
          this.emit('nodeHover', hovPayload);
        }
      } else {
        this.focusSet = null;
        if (edgeId != null && edgeId !== prevEdge && !silent) {
          this.emit('hover', { entityId: null, node: null, edgeId, pointer: p ? this._pointerPayload(p) : null });
        } else if (edgeId == null && prevEdge != null && prevNode < 0 && !silent) {
          this.emit('blur', { entityId: null, node: null, edgeId: prevEdge, pointer: p ? this._pointerPayload(p) : null });
        }
      }

      if (!silent) {
        this._updateCursor(nodeIdx, edgeId, this._hoverContour);
      }
      this._wake();
    }

    _onDown(e) {
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      this._lastInteract = now();
      const p = this._local(e);
      this._pointers.set(e.pointerId, { x: p.x, y: p.y });
      try { if (this.container.setPointerCapture) this.container.setPointerCapture(e.pointerId); } catch (_) {}

      if (this._pointers.size === 2) {
        this._cancelPress(e);
        const pts = [...this._pointers.values()];
        const a = pts[0];
        const b = pts[1];
        const mid = { x: (a.x + b.x) * 0.5, y: (a.y + b.y) * 0.5 };
        this._pinch = {
          d0: Math.hypot(a.x - b.x, a.y - b.y) || 1,
          scale0: this.cam.scale,
          world: this.DOMtoCanvas(mid),
        };
        this.camAnim = null;
        this._enterMotionLod();
        return;
      }
      if (this._pointers.size > 2) return;

      const node = this._hitNode(p.x, p.y, e.pointerType === 'mouse' ? 4 : 12);
      const t = now();
      this._press = {
        id: e.pointerId,
        node,
        x0: p.x,
        y0: p.y,
        px: p.x,
        py: p.y,
        t0: t,
        lastT: t,
        moved: false,
        held: false,
        type: e.pointerType,
        offset: null,
        hold: null,
      };
      this._press.hold = setTimeout(() => {
        const press = this._press;
        if (!press || press.moved) return;
        press.held = true;
        const entityId = node >= 0 ? this._nodeIds[node] : null;
        this.emit('hold', {
          entityId,
          nodes: entityId != null ? [entityId] : [],
          edges: [],
          event: { srcEvent: e },
          pointer: this._pointerPayload(p),
        });
      }, 500);
      this._wake();
    }

    _cancelPress(e) {
      const press = this._press;
      if (!press) return;
      clearTimeout(press.hold);
      if (press.moved) this._endDrag(e, true);
      this._press = null;
    }

    _onMove(e) {
      const p = this._local(e);
      if (this._pointers.has(e.pointerId)) this._pointers.set(e.pointerId, { x: p.x, y: p.y });

      if (this._pinch && this._pointers.size >= 2) {
        this._lastInteract = now();
        const pts = [...this._pointers.values()];
        const a = pts[0];
        const b = pts[1];
        const d = Math.hypot(a.x - b.x, a.y - b.y) || 1;
        const r = this.options.renderer;
        const prevScale = this.cam.scale;
        const scale = clamp((this._pinch.scale0 * d) / this._pinch.d0, r.minZoom, r.maxZoom);
        const mid = { x: (a.x + b.x) * 0.5, y: (a.y + b.y) * 0.5 };
        this.cam.scale = scale;
        this.cam.x = this._pinch.world.x - (mid.x - this.W / 2) / scale;
        this.cam.y = this._pinch.world.y - (mid.y - this.H / 2) / scale;
        this._cameraSet = true;
        this._userCameraOverride = true;
        this._enterMotionLod();
        this.emit('zoom', { direction: scale >= prevScale ? '+' : '-', scale, pointer: mid });
        this.emit('cameraChange', { x: this.cam.x, y: this.cam.y, scale });
        this._wake();
        return;
      }

      const press = this._press;
      if (press && press.id === e.pointerId) {
        this._lastInteract = now();
        const dist = Math.hypot(p.x - press.x0, p.y - press.y0);
        if (!press.moved && dist > (press.type === 'mouse' ? 4 : 8)) this._startDrag(e, p);
        if (press.moved) {
          const t = now();
          if (this.dragging >= 0) {
            const w = this.DOMtoCanvas(p);
            const nx = w.x + press.offset[0];
            const ny = w.y + press.offset[1];
            this._posX[this.dragging] = nx;
            this._posY[this.dragging] = ny;
            this._posMap.set(this._nodeIds[this.dragging], { x: nx, y: ny });
            if (this._layout && typeof this._layout.dragTo === 'function') {
              this._layout.dragTo(this._nodes[this.dragging].idx, nx, ny, t - press.lastT);
            }
            this._lastDragMoveT = t;
            if (t - this._lastDragHullBump >= 50) {
              this._lastDragHullBump = t;
              this._layoutVersion += 1;
            }
          } else if (this._panning) {
            const ky = Math.cos(this.tilt || 0) || 1;
            this.cam.x -= (p.x - press.px) / this.cam.scale;
            this.cam.y -= (p.y - press.py) / (this.cam.scale * ky);
            press.px = p.x;
            press.py = p.y;
            this._enterMotionLod();
            this._userCameraOverride = true;
            this.emit('cameraChange', { x: this.cam.x, y: this.cam.y, scale: this.cam.scale });
          }
          press.lastT = t;
          this._wake();
        }
        return;
      }

      if (e.pointerType !== 'mouse' || this._pointers.size) return;
      this._pointerScreen = p;
      const tMove = now();
      const wMove = this.DOMtoCanvas(p);
      if (this.pointerWorld && this._lastPointerT > 0) {
        const dtS = Math.max(0.004, (tMove - this._lastPointerT) / 1000);
        const ivx = (wMove.x - this.pointerWorld[0]) / dtS;
        const ivy = (wMove.y - this.pointerWorld[1]) / dtS;
        this.pointerVel[0] = this.pointerVel[0] * 0.5 + ivx * 0.5;
        this.pointerVel[1] = this.pointerVel[1] * 0.5 + ivy * 0.5;
      } else {
        this.pointerVel[0] = 0;
        this.pointerVel[1] = 0;
      }
      this.pointerWorld = [wMove.x, wMove.y];
      this._lastPointerT = tMove;
      this._lastInteract = tMove;
      if (this.options.interaction.hover !== false) {
        const hitN = this._hitNode(p.x, p.y, 4);
        const hitE = hitN >= 0 ? null : this._hitEdge(p.x, p.y);
        const rawContour = (hitN < 0 && hitE == null) ? this._hitContour(p.x, p.y) : null;
        this._hoverContour = (rawContour && (rawContour.kind === 'unit_supernode' || rawContour.unitId != null)) ? rawContour : null;
        let nextHoverUnitId = null;
        if (hitN >= 0) {
          const nd = this._nodes[hitN];
          if (nd && !nd.isSupernodeAnchor && nd.unitId != null && nd.unitId >= 0) {
            nextHoverUnitId = nd.unitId;
          }
        } else if (this._hoverContour && this._hoverContour.kind === 'unit_hull' && this._hoverContour.unitId != null) {
          nextHoverUnitId = this._hoverContour.unitId;
        }
        const hoverUnitChanged = nextHoverUnitId !== this._hoverUnitId;
        this._hoverUnitId = nextHoverUnitId;
        this._setHover(hitN, hitE, p, false);
        if (hoverUnitChanged) this._wake();
        this._updateCursor(hitN, hitE, this._hoverContour);
      }
    }

    _startDrag(e, p) {
      const press = this._press;
      press.moved = true;
      clearTimeout(press.hold);
      const it = this.options.interaction;
      const nd = press.node >= 0 ? this._nodes[press.node] : null;
      if (nd && !nd.isRemote && it.dragNodes !== false) {
        this.dragging = press.node;
        const w = this.DOMtoCanvas(p);
        press.offset = [this._posX[press.node] - w.x, this._posY[press.node] - w.y];
        this.camAnim = null;
        this._morph = null;
        this.emit('dragStart', {
          entityId: nd.id,
          nodes: [nd.id],
          edges: [],
          event: { srcEvent: e },
          pointer: this._pointerPayload(p),
        });
      } else if (it.dragView !== false) {
        this._panning = true;
        press.px = p.x;
        press.py = p.y;
        this.camAnim = null;
        this._cameraSet = true;
        this.container.style.cursor = 'grabbing';
        this._enterMotionLod();
        this.emit('dragStart', {
          entityId: null,
          nodes: [],
          edges: [],
          event: { srcEvent: e },
          pointer: this._pointerPayload(p),
        });
      }
    }

    _endDrag(e, cancelled) {
      const p = e ? this._local(e) : { x: 0, y: 0 };
      if (this.dragging >= 0) {
        const i = this.dragging;
        const id = this._nodeIds[i];
        const modelIdx = this._nodes[i] ? this._nodes[i].idx : i;
        this.dragging = -1;
        if (this._layout && typeof this._layout.release === 'function') {
          this._layout.release(modelIdx, Math.max(0, now() - (this._lastDragMoveT || 0)), Boolean(cancelled));
        }
        this._syncPosMap();
        this._layoutVersion += 1;
        this.emit('dragEnd', {
          entityId: id,
          nodes: [id],
          edges: [],
          cancelled: Boolean(cancelled),
          position: { x: this._posX[i], y: this._posY[i] },
          event: { srcEvent: e },
          pointer: this._pointerPayload(p),
        });
      } else if (this._panning) {
        this._panning = false;
        this.container.style.cursor = '';
        this.emit('dragEnd', {
          entityId: null,
          nodes: [],
          edges: [],
          cancelled: Boolean(cancelled),
          event: { srcEvent: e },
          pointer: this._pointerPayload(p),
        });
      }
    }

    _onUp(e, cancelled) {
      this._pointers.delete(e.pointerId);
      try { if (this.container.releasePointerCapture) this.container.releasePointerCapture(e.pointerId); } catch (_) {}
      if (this._pinch) {
        if (this._pointers.size < 2) this._pinch = null;
        this._press = null;
        return;
      }
      const press = this._press;
      if (!press || press.id !== e.pointerId) return;
      clearTimeout(press.hold);
      this._lastInteract = now();
      if (press.moved) this._endDrag(e, cancelled);
      else if (!press.held && !cancelled) this._click(e);
      this._press = null;
      if (e.pointerType !== 'mouse') this._setHover(-1, null, null, false);
      this._wake();
    }

    _onLeave(e) {
      if (this._press || e.pointerType !== 'mouse') return;
      this._hoverContour = null;
      this._hoverUnitId = null;
      this.pointerWorld = null;
      this.pointerVel[0] = 0;
      this.pointerVel[1] = 0;
      this._setHover(-1, null, this._local(e), false);
      this._wake();
    }

    _click(e) {
      const p = this._local(e);
      const node = this._hitNode(p.x, p.y, e.pointerType === 'mouse' ? 4 : 12);
      const it = this.options.interaction;
      let edgeId = null;
      let contour = null;

      if (node >= 0) {
        const id = this._nodeIds[node];
        if (it.multiselect && (e.ctrlKey || e.metaKey)) {
          if (this.selectedNodes.has(id)) this.selectedNodes.delete(id);
          else this.selectedNodes.add(id);
        } else {
          this.selectedNodes = new Set([id]);
        }
        this.selectedEdges = new Set(this._incident.get(id) || []);
      } else {
        edgeId = this._hitEdge(p.x, p.y);
        if (edgeId != null) {
          this.selectedNodes = new Set();
          this.selectedEdges = new Set([edgeId]);
        } else {
          contour = this._hitContour(p.x, p.y);
          this.selectedNodes = new Set();
          this.selectedEdges = new Set();
        }
      }

      const entityId = node >= 0 ? this._nodeIds[node] : null;
      const orderedNodes = entityId == null ? [] : [entityId, ...[...this.selectedNodes].filter(id => id !== entityId)];
      const payload = {
        entityId,
        nodes: orderedNodes,
        edgeId,
        edges: [...this.selectedEdges],
        unitId: contour ? contour.unitId : null,
        contourId: contour ? contour.id : null,
        contourKind: contour ? contour.kind : null,
        shiftKey: Boolean(e.shiftKey),
        ctrlKey: Boolean(e.ctrlKey),
        metaKey: Boolean(e.metaKey),
        event: { srcEvent: e },
        pointer: this._pointerPayload(p),
      };

      this.emit('select', payload);
      this.emit('click', payload);
      if (entityId != null) {
        if (e.shiftKey) this.emit('nodeShiftClick', payload);
        else this.emit('nodeClick', payload);
      } else if (edgeId != null) {
        this.emit('edgeClick', payload);
      } else if (contour) {
        this.emit('unitClick', payload);
      } else {
        this.emit('canvasClick', payload);
      }
      this._wake();
    }

    _onWheel(e) {
      if (this.options.interaction.zoomView === false) return;
      if (e.preventDefault) e.preventDefault();
      const p = this._local(e);
      const r = this.options.renderer;
      const before = this.DOMtoCanvas(p);
      const prev = this.cam.scale;
      this.cam.scale = clamp(prev * Math.exp(-e.deltaY * 0.0015), r.minZoom, r.maxZoom);
      const after = this.DOMtoCanvas(p);
      this.cam.x += before.x - after.x;
      this.cam.y += before.y - after.y;
      this._cameraSet = true;
      this._userCameraOverride = true;
      this.camAnim = null;
      this._lastInteract = now();
      this._enterMotionLod();
      this.emit('zoom', { direction: this.cam.scale >= prev ? '+' : '-', scale: this.cam.scale, pointer: p });
      this.emit('cameraChange', { x: this.cam.x, y: this.cam.y, scale: this.cam.scale });
      this._wake();
    }

    // --- Camera, fitAvoid & coveredWidth ---
    _fitInsets(extraOpts) {
      const ins = { l: 0, r: 0, t: 0, b: 0 };
      const list = this.options.renderer.fitAvoid || [];
      this._avoidRects = [];
      if (list.length && this.container.getBoundingClientRect) {
        const c = this.container.getBoundingClientRect();
        for (const ref of list) {
          const el = typeof ref === 'string' && global.document && global.document.querySelector ? global.document.querySelector(ref) : ref;
          if (!el || !el.getBoundingClientRect) continue;
          const r = el.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0 || r.right <= c.left || r.left >= c.right || r.bottom <= c.top || r.top >= c.bottom) continue;
          this._avoidRects.push([r.left - c.left - 4, r.top - c.top - 4, r.width + 8, r.height + 8]);
          const cut = { r: c.right - r.left, l: r.right - c.left, t: r.bottom - c.top, b: c.bottom - r.top };
          const side = Object.keys(cut).reduce((p, q) => (cut[q] < cut[p] ? q : p));
          ins[side] = Math.max(ins[side], cut[side] + 8);
        }
      }
      // Drawer / side-panel coveredWidth offset (number = right drawer, or { left, right }).
      const cw = (extraOpts && extraOpts.coveredWidth != null) ? extraOpts.coveredWidth : this.options.renderer.coveredWidth;
      if (typeof cw === 'number' && cw > 0) {
        ins.r = Math.max(ins.r, cw);
      } else if (cw && typeof cw === 'object') {
        if (cw.left > 0) ins.l = Math.max(ins.l, cw.left);
        if (cw.right > 0) ins.r = Math.max(ins.r, cw.right);
      }
      const maxH = this.W * 0.55;
      const maxV = this.H * 0.45;
      ins.l = Math.min(ins.l, maxH);
      ins.r = Math.min(ins.r, maxH);
      ins.t = Math.min(ins.t, maxV);
      ins.b = Math.min(ins.b, maxV);
      return ins;
    }

    _animDuration(animation) {
      if (this._isReducedMotion()) return 0;
      if (!animation) return 0;
      if (typeof animation === 'object') return animation.duration != null ? +animation.duration : 420;
      return 420;
    }

    _cameraTo(target, animation, trackIdx) {
      this._cameraSet = true;
      const duration = this._animDuration(animation);
      if (duration <= 0 || this.W <= 0) {
        this.camAnim = null;
        Object.assign(this.cam, target);
        this.emit('cameraChange', { x: this.cam.x, y: this.cam.y, scale: this.cam.scale });
        this._wake();
        return;
      }
      this.camAnim = { from: Object.assign({}, this.cam), to: target, t0: now(), duration, track: trackIdx };
      this._enterMotionLod();
      this._wake();
    }

    _updateCamera() {
      const a = this.camAnim;
      if (!a) return false;
      const k = easeInOutCubic((now() - a.t0) / Math.max(a.duration, 1));
      if (a.track != null && a.track >= 0 && a.track < this._posX.length) {
        a.to.x = this._posX[a.track];
        a.to.y = this._posY[a.track];
      }
      const ls0 = Math.log(Math.max(a.from.scale, 1e-4));
      const ls1 = Math.log(Math.max(a.to.scale, 1e-4));
      this.cam.scale = Math.exp(lerp(ls0, ls1, k));
      this.cam.x = lerp(a.from.x, a.to.x, k);
      this.cam.y = lerp(a.from.y, a.to.y, k);
      this.emit('cameraChange', { x: this.cam.x, y: this.cam.y, scale: this.cam.scale });
      if (k >= 1) {
        this.camAnim = null;
        this._lodMode = 'full';
        this.emit('animationFinished', { kind: 'camera' });
        return false;
      }
      return true;
    }

    _fitTarget(ids) {
      const list = [];
      if (ids && ids.length) {
        for (const id of ids) {
          const i = this._nodeIndex.get(id);
          if (i !== undefined && this._rendered(i)) list.push(i);
        }
      } else {
        for (let i = 0; i < this._nodes.length; i++) {
          if (this._rendered(i) && (this._nodes[i].layerZ || 0) === 0) list.push(i);
        }
        if (!list.length) {
          for (let i = 0; i < this._nodes.length; i++) if (this._rendered(i)) list.push(i);
        }
      }
      return list;
    }

    _fitNow(list, animation, opts) {
      if (!list.length || this.W <= 0 || this.H <= 0) return;
      let x0 = Infinity;
      let y0 = Infinity;
      let x1 = -Infinity;
      let y1 = -Infinity;
      const px = this._morph ? this._morph.toX : this._posX;
      const py = this._morph ? this._morph.toY : this._posY;
      for (let k = 0; k < list.length; k++) {
        const i = list[k];
        const r = this._nodes[i].radius || 4;
        const x = px[i];
        const y = py[i];
        if (x - r < x0) x0 = x - r;
        if (x + r > x1) x1 = x + r;
        if (y - r < y0) y0 = y - r;
        if (y + r > y1) y1 = y + r;
      }
      const rend = this.options.renderer;
      const ins = this._fitInsets(opts);
      const availW = Math.max(40, this.W - ins.l - ins.r);
      const availH = Math.max(40, this.H - ins.t - ins.b);
      const isCompactGraph = list.length > 0 && list.length <= 50;
      const pad = (opts && Number.isFinite(+opts.padding))
        ? clamp(+opts.padding, 0, Math.min(availW, availH) * 0.28)
        : (isCompactGraph
            ? clamp(Math.min(availW, availH) * 0.06, 12, 34)
            : clamp(Math.min(availW, availH) * 0.08, 14, 52));
      const maxZoom = opts && opts.maxZoomLevel != null
        ? +opts.maxZoomLevel
        : (isCompactGraph ? Math.max(rend.fitMaxZoom, 2.2) : rend.fitMaxZoom);
      const minZoom = opts && opts.minZoomLevel != null ? +opts.minZoomLevel : rend.minZoom;
      const sw = Math.max(1, availW - pad * 2);
      const sh = Math.max(1, availH - pad * 2);
      const fitScale = Math.min(sw / Math.max(1, x1 - x0), sh / Math.max(1, y1 - y0));
      const effMinZoom = Math.min(minZoom, fitScale);
      const scale = clamp(fitScale, effMinZoom > 0 ? effMinZoom : 1e-4, maxZoom);
      const offX = (ins.l - ins.r) * 0.5;
      const offY = (ins.t - ins.b) * 0.5;
      if (opts && opts._isAutoFit) {
        this._lastAutoFit = { w: this.W, h: this.H, opts: Object.assign({}, opts, { _isAutoFit: true }) };
      } else {
        this._lastAutoFit = null;
        this._pendingSettleRefit = false;
      }
      this._cameraTo({ x: (x0 + x1) * 0.5 - offX / scale, y: (y0 + y1) * 0.5 - offY / scale, scale }, animation);
    }

    // --- Public API ---
    setOptions(opts) {
      if (!opts) return;
      this.options = deepMerge(this.options, opts);
      if (this.overlay && opts.renderer && opts.renderer.labelFont) {
        this.overlay.options.labelFont = opts.renderer.labelFont;
        this.overlay.clearCache();
      }
      if (opts.renderer && 'elevationMode' in opts.renderer && this._isReducedMotion()) {
        this.tilt = this._effectiveElevationMode() ? (this.options.renderer.tiltAngle || 0.58) : 0;
      }
      this._refreshTheme();
      this._wake();
    }

    fit(opts) {
      opts = opts || {};
      if (this.W <= 0 || this.H <= 0) {
        this._pendingFit = opts;
        this._cameraSet = true;
        return;
      }
      this._fitNow(this._fitTarget(opts.nodes || opts.entityIds), opts.animation, opts);
    }

    focus(entityId, opts) {
      opts = opts || {};
      this._userCameraOverride = true;
      this._pendingSettleRefit = false;
      const i = this._nodeIndex.get(entityId);
      if (i === undefined) return;
      const scale = opts.scale != null ? +opts.scale : this.cam.scale;
      const off = opts.offset || { x: 0, y: 0 };
      const ins = this._fitInsets(opts);
      const drawerOffX = (ins.l - ins.r) * 0.5;
      const totalOffX = (off.x || 0) + drawerOffX;
      const totalOffY = (off.y || 0);
      const tx = this._morph ? this._morph.toX[i] : this._posX[i];
      const ty = this._morph ? this._morph.toY[i] : this._posY[i];
      this._cameraTo(
        { x: tx - totalOffX / scale, y: ty - totalOffY / scale, scale },
        opts.animation,
        (totalOffX === 0 && totalOffY === 0) ? i : null,
      );
    }

    moveTo(opts) {
      opts = opts || {};
      if (!opts.preserveAutoFit) {
        this._userCameraOverride = true;
        this._pendingSettleRefit = false;
      }
      const pos = opts.position || { x: this.cam.x, y: this.cam.y };
      const scale = opts.scale != null ? +opts.scale : this.cam.scale;
      this._cameraTo({ x: +pos.x, y: +pos.y, scale }, opts.animation);
    }

    diveToLayer(targetZ, duration) {
      const z = +targetZ || 0;
      const dur = this._isReducedMotion() ? 0 : (duration != null ? +duration : 320);
      if (dur <= 0 || this.W <= 0) {
        this._diveAnim = null;
        this._diveShiftZ = -z;
        this._wake();
        return Promise.resolve();
      }
      return new Promise(resolve => {
        this._diveAnim = { from: this._diveShiftZ, to: -z, t0: now(), duration: dur, resolve };
        this._wake();
      });
    }

    getScale() {
      return this.cam.scale;
    }

    getViewPosition() {
      return { x: this.cam.x, y: this.cam.y };
    }

    DOMtoCanvas(pt) {
      const s = this.cam.scale || 1;
      const u = pt.x - this.W / 2;
      const v = pt.y - this.H / 2;
      const tilt = this.tilt;
      if (!tilt) {
        return { x: u / s + this.cam.x, y: v / s + this.cam.y };
      }
      const cosT = Math.cos(tilt) || 1e-4;
      const alpha = Math.sin(tilt) * 0.00045;
      const target = v / (s * cosT);
      let dy;
      if (alpha <= 1e-9) {
        dy = target;
      } else {
        const dyMin = -0.28 / alpha;
        const dyMax = 0.28 / alpha;
        if (target <= dyMin * 0.72) dy = target / 0.72;
        else if (target >= dyMax * 1.28) dy = target / 1.28;
        else dy = (-1 + Math.sqrt(Math.max(0, 1 + 4 * alpha * target))) / (2 * alpha);
      }
      const p = clamp(1.0 + dy * alpha, 0.72, 1.28);
      return { x: this.cam.x + u / (s * p), y: this.cam.y + dy };
    }

    canvasToDOM(pt) {
      const pr = this._project(pt.x, pt.y, pt.z || 0);
      return { x: pr.x, y: pr.y };
    }

    getPosition(id) {
      const i = this._nodeIndex.get(id);
      return i === undefined ? { x: 0, y: 0 } : { x: this._posX[i], y: this._posY[i] };
    }

    getPositions(ids) {
      const out = {};
      const list = ids == null ? this._nodeIds : (Array.isArray(ids) ? ids : [ids]);
      for (const id of list) {
        const i = this._nodeIndex.get(id);
        if (i !== undefined) out[id] = { x: this._posX[i], y: this._posY[i] };
      }
      return out;
    }

    setHoverEntity(id) {
      const idx = id != null && this._nodeIndex.has(id) ? this._nodeIndex.get(id) : -1;
      const nd = idx >= 0 ? this._nodes[idx] : null;
      this._hoverUnitId = (nd && !nd.isSupernodeAnchor && nd.unitId != null && nd.unitId >= 0) ? nd.unitId : null;
      this._setHover(idx, null, null, true);
    }

    setElevationMode(on) {
      this.options.renderer.elevationMode = Boolean(on);
      if (this.sceneSpec && this.sceneSpec.lens === 'map') {
        this.sceneSpec.elevationMode = Boolean(on);
      }
      if (this._isReducedMotion()) {
        this.tilt = this._effectiveElevationMode() ? (this.options.renderer.tiltAngle || 0.58) : 0;
      }
      this._wake();
    }

    setSize(w, h) {
      if (w != null && h != null) {
        const nw = Math.round(+w);
        const nh = Math.round(+h);
        const dpr = Math.min(global.devicePixelRatio || 1, 3);
        if (nw !== this.W || nh !== this.H || dpr !== this.dpr) {
          this.W = nw;
          this.H = nh;
          this.dpr = dpr;
          this._sizeRenderer();
        }
        if (this.W > 0 && this.H > 0) {
          if (this._pendingFit) {
            const pending = this._pendingFit;
            this._pendingFit = null;
            this.fit(Object.assign({}, pending, { _isAutoFit: true }));
          } else if (
            !this._userCameraOverride &&
            this._lastAutoFit &&
            (Math.abs(this.W - this._lastAutoFit.w) > 24 || Math.abs(this.H - this._lastAutoFit.h) > 24)
          ) {
            this.fit(Object.assign({}, this._lastAutoFit.opts, { animation: false, _isAutoFit: true }));
          }
        }
        this._wake();
        return;
      }
      this._measure();
    }

    redraw() {
      this._refreshTheme();
      this._lodMode = 'full';
      if (this.W > 0 && this.H > 0 && this.renderer) {
        this._draw(now() / 1000);
      } else {
        this._wake();
      }
    }

    get rendererInfo() {
      return {
        backend: this.backend,
        fallbackReason: this.fallbackReason,
        nodes: this._nodes.length,
        edges: this._edges.length,
        contours: this._resolvedContours.length,
        lens: (this.sceneSpec && this.sceneSpec.lens) || 'map',
        lodTier: Overlay.resolveLodTier(this.cam.scale, this.sceneSpec),
      };
    }

    destroy() {
      this._destroyed = true;
      if (this._raf && typeof global.cancelAnimationFrame === 'function') {
        global.cancelAnimationFrame(this._raf);
      }
      this._raf = 0;
      if (this._lodTimer) clearTimeout(this._lodTimer);
      if (this._press && this._press.hold) clearTimeout(this._press.hold);
      if (this._ro) this._ro.disconnect();
      if (global.removeEventListener) global.removeEventListener('resize', this._onWindowResize);
      if (global.document && global.document.removeEventListener) {
        global.document.removeEventListener('visibilitychange', this._onVisibility);
      }
      const el = this.container;
      if (el && el.removeEventListener && this._h) {
        el.removeEventListener('pointerdown', this._h.down);
        el.removeEventListener('pointermove', this._h.move);
        el.removeEventListener('pointerup', this._h.up);
        el.removeEventListener('pointercancel', this._h.cancel);
        el.removeEventListener('pointerleave', this._h.leave);
        el.removeEventListener('wheel', this._h.wheel);
        el.removeEventListener('dblclick', this._h.dblclick);
      }
      if (this.renderer) this.renderer.dispose();
      if (this.gpuCanvas && this.gpuCanvas.remove) this.gpuCanvas.remove();
      if (this.labelCanvas && this.labelCanvas.remove) this.labelCanvas.remove();
    }
  }

  CG.Engine = Engine;
  CG.DEFAULT_ENGINE_OPTIONS = DEFAULT_ENGINE_OPTIONS;
})(typeof window !== 'undefined' ? window : globalThis);

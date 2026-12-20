/**
 * Claire Graph Workspace Controller (GT-D1..GT-D8).
 * Manages declarative SceneSpec lifecycle: parallel graph + intelligence fetch with
 * building-state retry and instant client Louvain fallback, on-demand read-only cosine
 * similarity, 5-lens bar (#lensbar), primary strength filter (#strengthbar), floating
 * ordered Thought Trail bar (#trailbar), structured context panel rendering via safe
 * DOM APIs (replaceChildren, zero innerHTML), 2.5D cross-layer controls, Home Minimap,
 * and window.claireDebug inspection contract.
 */
(function (global) {
  'use strict';

  const ENTITY_ID_RE = /^[A-Za-z0-9_.:-]{1,128}$/;
  const MAX_TRAIL_IDS = 20;
  const MAX_TRAIL_BYTES = 512;
  const VALID_LENSES = ['map', 'focus', 'bridge', 'contradiction', 'discovery'];
  const VALID_STRENGTHS = ['all', 'balanced', 'core'];

  function CG() {
    return global.ClaireGraph || {};
  }

  function isShareRoutePath(pathname) {
    const p = String(pathname || (global.location && global.location.pathname) || '/');
    // The Workspace boots on `/entity/{token}` with the meta "claire-open-item" = "entity:{id}" (`PR-D1`): the graph view parameters (?lens=&trail=&anchor=&pair=) stay valid there. A standalone entity link page has no such meta.
    if (p.startsWith('/entity/')) {
      const meta = global.document && global.document.querySelector ? global.document.querySelector('meta[name="claire-open-item"]') : null;
      return !(meta && String(meta.content || '').startsWith('entity:'));
    }
    return p.startsWith('/p/') || p.startsWith('/silvercord/');
  }

  function utf8ByteLength(str) {
    const s = String(str || '');
    if (typeof TextEncoder === 'function') {
      return new TextEncoder().encode(s).length;
    }
    return unescape(encodeURIComponent(s)).length;
  }

  function el(tag, attrs, children) {
    const node = global.document.createElement(tag);
    if (attrs) {
      const keys = Object.keys(attrs);
      for (let i = 0; i < keys.length; i++) {
        const k = keys[i];
        const v = attrs[k];
        if (v == null || v === false) continue;
        if (k === 'className') node.className = String(v);
        else if (k === 'text') node.textContent = String(v);
        else if (k === 'style' && typeof v === 'object') Object.assign(node.style, v);
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else if (k === 'dataset' && typeof v === 'object') {
          const dKeys = Object.keys(v);
          for (let j = 0; j < dKeys.length; j++) {
            if (v[dKeys[j]] != null) node.dataset[dKeys[j]] = String(v[dKeys[j]]);
          }
        } else if (v === true) node.setAttribute(k, '');
        else node.setAttribute(k, String(v));
      }
    }
    if (children != null) {
      const list = Array.isArray(children) ? children : [children];
      for (let i = 0; i < list.length; i++) {
        const c = list[i];
        if (c == null || c === false) continue;
        if (typeof c === 'string' || typeof c === 'number') {
          node.appendChild(global.document.createTextNode(String(c)));
        } else {
          node.appendChild(c);
        }
      }
    }
    return node;
  }

  function makeIcon(name, cls) {
    const Icons = global.ClaireIcons;
    if (Icons && typeof Icons.svg === 'function') {
      const markup = Icons.svg(name, cls);
      if (markup && typeof global.DOMParser === 'function') {
        try {
          const doc = new global.DOMParser().parseFromString(markup, 'image/svg+xml');
          const svgEl = doc && doc.documentElement;
          if (svgEl && svgEl.nodeName && svgEl.nodeName.toLowerCase() === 'svg') {
            return global.document.importNode(svgEl, true);
          }
        } catch (_) {}
      }
    }
    const span = global.document.createElement('span');
    span.setAttribute('data-icon', name);
    if (cls) span.className = cls;
    if (Icons && typeof Icons.hydrate === 'function') Icons.hydrate(span);
    return span;
  }

  function readCssTokens() {
    const docEl = global.document && global.document.documentElement;
    const cs = docEl && typeof global.getComputedStyle === 'function' ? global.getComputedStyle(docEl) : null;
    const tok = (name, fb) => {
      if (!cs) return fb;
      const v = cs.getPropertyValue(name);
      return v && v.trim() ? v.trim() : fb;
    };
    const dark = docEl && docEl.getAttribute('data-theme') === 'dark';
    return {
      dark,
      bg: tok('--net-bg', dark ? '#0e1116' : '#ffffff'),
      fg: tok('--fg', dark ? '#d7dbe0' : '#1f2328'),
      muted: tok('--muted', dark ? '#8b949e' : '#656d76'),
      border: tok('--border', dark ? '#2a2f37' : '#d0d7de'),
      accent: tok('--accent', dark ? '#58a6ff' : '#0969da'),
      accent2: tok('--accent2', dark ? '#7ee787' : '#1a7f37'),
      nodeFont: tok('--graph-node-font', tok('--fg', dark ? '#d7dbe0' : '#1f2328')),
      edge: tok('--graph-edge', dark ? '#3a4250' : '#c4ccd6'),
      edgeHi: tok('--graph-edge-hi', tok('--accent2', dark ? '#7ee787' : '#1a7f37')),
      nodeBorder: tok('--graph-node-border', tok('--border', dark ? '#2a2f37' : '#d0d7de')),
      lit: tok('--graph-lit', dark ? '#ffffff' : '#0969da'),
      hullFill: tok('--hull-fill', dark ? 'rgba(139,148,158,0.09)' : 'rgba(101,109,118,0.07)'),
      hullStroke: tok('--hull-stroke', dark ? 'rgba(139,148,158,0.30)' : 'rgba(101,109,118,0.26)'),
      hullFillActive: tok('--hull-fill-active', dark ? 'rgba(88,166,255,0.15)' : 'rgba(9,105,218,0.11)'),
      hullStrokeActive: tok('--hull-stroke-active', dark ? 'rgba(88,166,255,0.55)' : 'rgba(9,105,218,0.48)'),
      ringGuide: tok('--ring-guide', dark ? 'rgba(139,148,158,0.44)' : 'rgba(101,109,118,0.38)'),
      tensionRing: tok('--tension-ring', dark ? '#e6edf3' : '#1f2328'),
      edgeInferred: tok('--proto', dark ? '#a78bfa' : '#7c3aed'),
      edgeBase: dark ? 'rgba(139,148,158,0.38)' : 'rgba(101,109,118,0.34)',
      edgeStrong: dark ? 'rgba(215,219,224,0.68)' : 'rgba(31,35,40,0.58)',
      edgeBridge: tok('--remote', dark ? '#c297ff' : '#8250df'),
      planeRealFill: dark ? 'rgba(88,166,255,0.09)' : 'rgba(9,105,218,0.06)',
      planeRealStroke: tok('--accent', dark ? '#58a6ff' : '#0969da'),
      planeFicFill: dark ? 'rgba(247,120,186,0.10)' : 'rgba(191,57,137,0.06)',
      planeFicStroke: tok('--fic', dark ? '#f778ba' : '#bf3989'),
    };
  }

  function colorForGroup(group) {
    const g = CG();
    if (g.TYPE_COLORS && g.TYPE_COLORS[group]) return g.TYPE_COLORS[group];
    return '#8b949e';
  }

  function createController() {
    let hooks = {};
    let engine = null;
    let layout = null;
    let model = null;
    let intel = null;
    let serverIntel = null;
    let sceneSpec = null;
    let viewState = null;

    let initialized = false;
    let initPromise = null;
    let stabilized = false;
    let loadSeq = 0;
    let intelRetryTimer = null;
    let intelRetryCount = 0;
    let intelBuilding = false;
    let pendingUrlParams = null;
    let urlParamsApplied = false;
    let bridgePickAwaitingSecond = false;
    let hoverPopTimer = null;
    let relFilterSet = null; // Multi-relation Set filter (adapted for ViewModel)

    // Cache read-only cosine similarity responses per "kb:entityId"
    const similarityCache = new Map();
    const similarityInFlight = new Map();

    // 2.5D state
    let elevationMode = false;
    let elevationUserOverride = null;
    const layerVisibility = {};
    let layerFocusZ = null;

    // Home minimap cache
    let miniCacheKey = '';
    let miniCoords = null;

    // Camera preservation
    let lastCamera = null;
    let lastNetSize = { w: 0, h: 0 };

    function tr(key, params) {
      if (typeof hooks.tr === 'function') return hooks.tr(key, params);
      if (global.ClaireI18n && typeof global.ClaireI18n.t === 'function') return global.ClaireI18n.t(key, params);
      return key;
    }

    function apiUrl(path) {
      return typeof hooks.apiUrl === 'function' ? hooks.apiUrl(path) : ('/' + String(path || '').replace(/^\/+/, ''));
    }

    function rootUrl(path) {
      return typeof hooks.rootUrl === 'function' ? hooks.rootUrl(path) : ('/' + String(path || '').replace(/^\/+/, ''));
    }

    function canWrite() {
      return typeof hooks.canWrite === 'function' ? Boolean(hooks.canWrite()) : false;
    }

    function isThemeWorkspace() {
      return typeof hooks.isThemeWorkspace === 'function' ? Boolean(hooks.isThemeWorkspace()) : false;
    }

    function currentKbRef() {
      if (isThemeWorkspace()) return '';
      const kbNum = typeof hooks.currentKbNumber === 'function' ? hooks.currentKbNumber() : '';
      if (kbNum) return String(kbNum);
      const scope = typeof hooks.currentAuthScope === 'function' ? hooks.currentAuthScope() : '';
      return (scope && scope !== 'anonymous' && scope !== 'unknown') ? 'personal' : '';
    }

    function isReducedMotion() {
      if (typeof hooks.getReducedMotion === 'function') return Boolean(hooks.getReducedMotion());
      return Boolean(global.matchMedia && global.matchMedia('(prefers-reduced-motion: reduce)').matches);
    }

    function isMobileOrCompact() {
      return typeof hooks.isCompactOrMobile === 'function' ? Boolean(hooks.isCompactOrMobile()) : false;
    }

    function ensureState() {
      if (!viewState) {
        const g = CG();
        viewState = g.ViewModel && typeof g.ViewModel.createDefaultState === 'function'
          ? g.ViewModel.createDefaultState({ reducedMotion: isReducedMotion() })
          : {
              lens: 'map',
              strengthTier: 'balanced',
              minDeg: 0,
              showInferred: true,
              inferredOrigin: 'all',
              relFilter: null,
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
              discoveryScopeUnitId: null,
              trail: [],
              elevationMode: false,
              layerVisibility: {},
              layerFocusZ: null,
              themeKbFilter: null,
              zoomScale: 1,
              viewportWidth: 1200,
              viewportHeight: 760,
              reducedMotion: isReducedMotion(),
              showUnitContours: false,
              mapViewMode: 'atlas',
              witnessNodeIds: null,
              witnessEdgeIds: null,
              similarityData: null,
              similarityMap: null,
              transitionKind: 'morph',
              pivotFromId: null,
              pivotToId: null,
            };
      }
      return viewState;
    }

    // --- URL Query Parsing (?trail=, ?lens=, ?anchor=, ?pair=) ---
    function parseUrlParams(pathname, search) {
      if (isShareRoutePath(pathname)) return null;
      let sp;
      try {
        sp = new URLSearchParams(search || (global.location && global.location.search) || '');
      } catch (_) {
        return null;
      }
      const parsed = {
        lens: null,
        anchor: null,
        pair: null,
        trailIds: [],
        hadInvalidTrail: false,
      };
      const rawLens = (sp.get('lens') || '').trim().toLowerCase();
      if (VALID_LENSES.includes(rawLens)) parsed.lens = rawLens;

      const rawAnchor = (sp.get('anchor') || '').trim();
      if (rawAnchor && ENTITY_ID_RE.test(rawAnchor)) parsed.anchor = rawAnchor;

      const rawPair = (sp.get('pair') || '').trim();
      if (rawPair) {
        const parts = rawPair.split(',').map(s => s.trim()).filter(Boolean);
        if (parts.length === 2 && ENTITY_ID_RE.test(parts[0]) && ENTITY_ID_RE.test(parts[1]) && parts[0] !== parts[1]) {
          parsed.pair = [parts[0], parts[1]];
        }
      }

      const rawTrail = sp.get('trail');
      if (rawTrail !== null && rawTrail !== '') {
        if (utf8ByteLength(rawTrail) > MAX_TRAIL_BYTES) {
          parsed.hadInvalidTrail = true;
        }
        const trimmedRaw = utf8ByteLength(rawTrail) > MAX_TRAIL_BYTES ? rawTrail.slice(0, MAX_TRAIL_BYTES) : rawTrail;
        const pieces = trimmedRaw.split(',');
        const seen = new Set();
        for (let i = 0; i < pieces.length; i++) {
          const id = pieces[i].trim();
          if (!id) continue;
          if (!ENTITY_ID_RE.test(id)) {
            parsed.hadInvalidTrail = true;
            continue;
          }
          if (seen.has(id)) continue;
          if (parsed.trailIds.length >= MAX_TRAIL_IDS) {
            parsed.hadInvalidTrail = true;
            break;
          }
          seen.add(id);
          parsed.trailIds.push(id);
        }
      }

      const hasAny = Boolean(parsed.lens || parsed.anchor || parsed.pair || parsed.trailIds.length || parsed.hadInvalidTrail);
      return hasAny ? parsed : null;
    }

    function applyPendingUrlParams(deeplinkNodeId) {
      if (!model) return;
      const st = ensureState();
      if (deeplinkNodeId && model.byId.has(String(deeplinkNodeId))) {
        st.deeplinkExemptId = String(deeplinkNodeId);
      }
      if (!pendingUrlParams || urlParamsApplied) return;
      urlParamsApplied = true;
      const p = pendingUrlParams;

      let omitted = Boolean(p.hadInvalidTrail);
      if (p.trailIds.length) {
        const validSteps = [];
        for (let i = 0; i < p.trailIds.length; i++) {
          const id = p.trailIds[i];
          const idx = model.indexOf.get(id);
          if (idx == null || idx >= model.primaryCount) {
            omitted = true;
            continue;
          }
          const prevId = validSteps.length ? validSteps[validSteps.length - 1].id : null;
          const link = prevId ? findConnectingEdge(prevId, id) : null;
          validSteps.push({
            id,
            viaEdgeId: link ? link.id : null,
            viaPredicate: link ? link.label : '',
          });
        }
        st.trail = validSteps;
      }

      if (p.anchor && model.byId.has(p.anchor)) {
        st.focusAnchorId = p.anchor;
        st.deeplinkExemptId = p.anchor;
        st.selectedNodeId = p.anchor;
      }
      if (p.pair && model.byId.has(p.pair[0]) && model.byId.has(p.pair[1])) {
        st.bridgeSourceId = p.pair[0];
        st.bridgeTargetId = p.pair[1];
      }
      if (p.lens) {
        st.lens = p.lens;
      } else if (p.pair && st.bridgeSourceId && st.bridgeTargetId) {
        st.lens = 'bridge';
      } else if (p.anchor && st.focusAnchorId) {
        st.lens = 'focus';
      }

      if (omitted) {
        showNotice(tr('ws.trail.url_notice'));
      }
    }

    function showNotice(text) {
      if (typeof hooks.onSetGraphNotice === 'function') {
        hooks.onSetGraphNotice(text);
        return;
      }
      const box = global.document.getElementById('graphnotice');
      if (box) {
        box.textContent = text || '';
        box.classList.toggle('on', Boolean(text));
      }
    }

    // --- Parallel Fetch: Graph + Intelligence (with building retry) ---
    function cancelIntelRetry() {
      if (intelRetryTimer) {
        clearTimeout(intelRetryTimer);
        intelRetryTimer = null;
      }
      intelRetryCount = 0;
    }

    function intelligenceUrl() {
      const api = global.ClaireApi;
      if (isThemeWorkspace()) {
        const themeNum = typeof hooks.themeWorkspaceNumber === 'function' ? hooks.themeWorkspaceNumber() : '';
        if (!themeNum) return '';
        if (api && typeof api.url === 'function' && api.ENDPOINTS && api.ENDPOINTS.v1GetThemeGraphIntelligence) {
          return rootUrl(api.url('v1GetThemeGraphIntelligence', { theme_number: themeNum }).replace(/^\/+/, ''));
        }
        return rootUrl('api/v1/themes/' + encodeURIComponent(themeNum) + '/graph/intelligence');
      }
      const kbRef = currentKbRef();
      if (!kbRef) return '';
      if (api && typeof api.url === 'function' && api.ENDPOINTS && api.ENDPOINTS.v1GetGraphIntelligence) {
        return rootUrl(api.url('v1GetGraphIntelligence', { kb: kbRef }).replace(/^\/+/, ''));
      }
      return rootUrl('api/v1/kbs/' + encodeURIComponent(kbRef) + '/graph/intelligence');
    }

    async function fetchGraphRaw() {
      if (isThemeWorkspace()) {
        const themeNum = typeof hooks.themeWorkspaceNumber === 'function' ? hooks.themeWorkspaceNumber() : '';
        const q = new URLSearchParams();
        const tkb = typeof hooks.getThemeKbFilter === 'function' ? hooks.getThemeKbFilter() : '';
        if (tkb) q.set('kb', tkb);
        if (elevationUserOverride !== false) q.set('layers', '1');
        const qs = q.toString();
        const url = rootUrl('api/v1/themes/' + encodeURIComponent(themeNum) + '/graph' + (qs ? '?' + qs : ''));
        const r = await fetch(url, { credentials: 'same-origin' });
        if (!r.ok) throw new Error('theme graph fetch HTTP ' + r.status);
        const data = await r.json();
        if (data && Array.isArray(data.knowledge_bases) && typeof hooks.onThemeMemberKbs === 'function') {
          hooks.onThemeMemberKbs(data.knowledge_bases);
        }
        return data;
      }
      const kbRef = currentKbRef();
      if (elevationUserOverride !== false && kbRef) {
        const v1Url = rootUrl('api/v1/kbs/' + encodeURIComponent(kbRef) + '/graph?layers=1&max_remote_layers=3&max_remote_nodes=48');
        try {
          const vr = await fetch(v1Url, { credentials: 'same-origin' });
          if (vr.ok) {
            const vd = await vr.json();
            if (vd && (Array.isArray(vd.entities) || Array.isArray(vd.nodes))) return vd;
          }
        } catch (_) {}
      }
      const r = await fetch(apiUrl('graph'), { credentials: 'same-origin' });
      if (!r.ok) throw new Error('graph fetch HTTP ' + r.status);
      return await r.json();
    }

    async function fetchIntelRaw() {
      const url = intelligenceUrl();
      if (!url) return null;
      try {
        const r = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
        if (!r.ok) return null;
        return await r.json();
      } catch (_) {
        return null;
      }
    }

    function scheduleIntelRetry(seq, retryAfterMs) {
      if (intelRetryCount >= 12) return;
      intelRetryCount++;
      const delay = Math.max(250, Math.min(5000, Number(retryAfterMs) || 500));
      intelRetryTimer = setTimeout(async () => {
        intelRetryTimer = null;
        if (seq !== loadSeq || !model) return;
        const fresh = await fetchIntelRaw();
        if (seq !== loadSeq || !model) return;
        if (fresh && fresh.status === 'ready') {
          serverIntel = fresh;
          intelBuilding = false;
          intel = CG().Intelligence.analyze(model, serverIntel);
          if (layout) layout.setModel(model, intel);
          miniCacheKey = '';
          const shouldRefit = Boolean(engine && !engine._userCameraOverride);
          projectAndCommit({ preserveCamera: !shouldRefit, initialFit: shouldRefit, animate: !shouldRefit });
          syncOverviewIfVisible();
          if (typeof hooks.onHomeMapChanged === 'function') hooks.onHomeMapChanged();
        } else if (fresh && fresh.status === 'building') {
          scheduleIntelRetry(seq, fresh.retry_after_ms || delay * 1.3);
        } else {
          intelBuilding = false;
          syncOverviewIfVisible();
        }
      }, delay);
    }

    // --- On-Demand Read-Only Cosine Similarity (GT-D2) ---
    function similarityUrl(entityId) {
      const kbRef = currentKbRef();
      if (!kbRef || !entityId) return '';
      const api = global.ClaireApi;
      if (api && typeof api.url === 'function' && api.ENDPOINTS && api.ENDPOINTS.v1GetEntitySimilarity) {
        return rootUrl(api.url('v1GetEntitySimilarity', { kb: kbRef, entity_id: entityId }).replace(/^\/+/, ''));
      }
      return rootUrl('api/v1/kbs/' + encodeURIComponent(kbRef) + '/entities/' + encodeURIComponent(entityId) + '/similarity');
    }

    function fetchEntitySimilarity(entityId) {
      const kbRef = currentKbRef();
      if (!kbRef || !entityId) return Promise.resolve(null);
      const cacheKey = kbRef + ':' + entityId;
      if (similarityCache.has(cacheKey)) return Promise.resolve(similarityCache.get(cacheKey));
      if (similarityInFlight.has(cacheKey)) return similarityInFlight.get(cacheKey);
      const url = similarityUrl(entityId);
      if (!url) return Promise.resolve(null);

      const p = fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
        .then(r => (r.ok ? r.json() : null))
        .then(data => {
          const val = (data && data.available === true) ? data : { available: false };
          similarityCache.set(cacheKey, val);
          return val;
        })
        .catch(() => {
          const val = { available: false };
          similarityCache.set(cacheKey, val);
          return val;
        })
        .finally(() => {
          similarityInFlight.delete(cacheKey);
        });
      similarityInFlight.set(cacheKey, p);
      return p;
    }

    function prefetchSimilarityForCurrentLens() {
      if (!model || !viewState || isThemeWorkspace()) return;
      const lens = viewState.lens;
      if (lens === 'focus') {
        const anchorId = viewState.focusAnchorId || viewState.selectedNodeId;
        if (!anchorId) return;
        const seq = loadSeq;
        fetchEntitySimilarity(anchorId).then(sim => {
          if (seq !== loadSeq || !viewState || viewState.lens !== 'focus') return;
          if (!sim || !sim.available) return;
          if ((viewState.focusAnchorId || viewState.selectedNodeId) !== anchorId) return;
          viewState.similarityData = sim;
          projectAndCommit({ preserveCamera: true, animate: true });
          syncOverviewIfVisible();
        });
      } else if (lens === 'discovery' && intel && intel.units && intel.units.length) {
        const seeds = [];
        for (let i = 0; i < intel.units.length && seeds.length < 3; i++) {
          const aIdx = intel.units[i].anchorIdx;
          if (aIdx >= 0 && model.nodes[aIdx]) seeds.push(model.nodes[aIdx].id);
        }
        if (!seeds.length) return;
        const seq = loadSeq;
        Promise.all(seeds.map(id => fetchEntitySimilarity(id).then(sim => [id, sim]))).then(pairs => {
          if (seq !== loadSeq || !viewState || viewState.lens !== 'discovery') return;
          let added = false;
          const map = Object.assign({}, viewState.similarityMap || {});
          for (let i = 0; i < pairs.length; i++) {
            const id = pairs[i][0];
            const sim = pairs[i][1];
            if (sim && sim.available) {
              map[id] = sim;
              added = true;
            }
          }
          if (added) {
            viewState.similarityMap = map;
            projectAndCommit({ preserveCamera: true, animate: true });
            syncOverviewIfVisible();
          }
        });
      }
    }

    // --- Thought Trail Helpers (GT-D6) ---
    function findConnectingEdge(fromId, toId) {
      if (!model) return null;
      const a = model.indexOf.get(String(fromId));
      const b = model.indexOf.get(String(toId));
      if (a == null || b == null || a === b) return null;
      const pk = a < b ? (a + ':' + b) : (b + ':' + a);
      const list = model.pairEdges.get(pk);
      if (!list || !list.length) return null;
      let chosen = null;
      for (let i = 0; i < list.length; i++) {
        const e = model.edges[list[i]];
        if (!e || e.isBridge || e.isRemoteEdge) continue;
        if (!chosen || (chosen.inferred && !e.inferred)) chosen = e;
      }
      return chosen;
    }

    function countSharedDocs(idA, idB) {
      if (!model) return 0;
      const a = model.indexOf.get(String(idA));
      const b = model.indexOf.get(String(idB));
      if (a == null || b == null) return 0;
      const sa = model.nodeDocSet[a];
      const sb = model.nodeDocSet[b];
      if (!sa || !sb || !sa.size || !sb.size) return 0;
      let c = 0;
      for (const d of sa) if (sb.has(d)) c++;
      return c;
    }

    function getSharedTrailDocSet() {
      const counts = new Map();
      const st = ensureState();
      if (!model || !st.trail.length) return counts;
      for (let i = 0; i < st.trail.length; i++) {
        const idx = model.indexOf.get(String(st.trail[i].id));
        if (idx == null || !model.nodeDocSet[idx]) continue;
        for (const docId of model.nodeDocSet[idx]) {
          counts.set(docId, (counts.get(docId) || 0) + 1);
        }
      }
      return counts;
    }

    function addToTrail(entityId, opts) {
      if (!model || !entityId) return false;
      const id = String(entityId);
      const idx = model.indexOf.get(id);
      if (idx == null || idx >= model.primaryCount) return false;
      const st = ensureState();
      if (st.trail.some(step => step.id === id)) {
        renderTrailBar();
        syncSynthMenuButton();
        return false;
      }
      if (st.trail.length >= MAX_TRAIL_IDS) {
        if (typeof hooks.onToast === 'function') hooks.onToast(tr('ws.trail.limit_reached'), 'warn');
        return false;
      }
      const prev = st.trail.length ? st.trail[st.trail.length - 1] : null;
      const conn = prev ? findConnectingEdge(prev.id, id) : null;
      const viaEdgeId = (opts && opts.viaEdgeId) || (conn ? conn.id : null);
      const viaPredicate = (opts && opts.viaPredicate) || (conn ? conn.label : '');
      st.trail = st.trail.concat([{ id, viaEdgeId, viaPredicate }]);
      renderTrailBar();
      syncSynthMenuButton();
      projectAndCommit({ preserveCamera: true, animate: false });
      return true;
    }

    function removeFromTrail(entityId) {
      const st = ensureState();
      const id = String(entityId || '');
      const next = st.trail.filter(step => step.id !== id);
      if (next.length === st.trail.length) return;
      // Re-resolve connecting edges between remaining consecutive steps.
      for (let i = 0; i < next.length; i++) {
        if (i === 0) {
          next[i] = { id: next[i].id, viaEdgeId: null, viaPredicate: '' };
        } else {
          const conn = findConnectingEdge(next[i - 1].id, next[i].id);
          next[i] = { id: next[i].id, viaEdgeId: conn ? conn.id : null, viaPredicate: conn ? conn.label : '' };
        }
      }
      st.trail = next;
      renderTrailBar();
      syncSynthMenuButton();
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function toggleTrail(entityId) {
      const st = ensureState();
      const id = String(entityId || '');
      if (st.trail.some(step => step.id === id)) {
        removeFromTrail(id);
      } else {
        addToTrail(id);
      }
    }

    function setTrailSequence(ids) {
      if (!model || !Array.isArray(ids)) return;
      const st = ensureState();
      const next = [];
      const seen = new Set();
      for (let i = 0; i < ids.length && next.length < MAX_TRAIL_IDS; i++) {
        const id = String(ids[i] || '');
        if (!id || seen.has(id)) continue;
        const idx = model.indexOf.get(id);
        if (idx == null || idx >= model.primaryCount) continue;
        seen.add(id);
        const prev = next.length ? next[next.length - 1] : null;
        const conn = prev ? findConnectingEdge(prev.id, id) : null;
        next.push({ id, viaEdgeId: conn ? conn.id : null, viaPredicate: conn ? conn.label : '' });
      }
      st.trail = next;
      renderTrailBar();
      syncSynthMenuButton();
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function clearTrail() {
      const st = ensureState();
      if (!st.trail.length) return;
      st.trail = [];
      renderTrailBar();
      syncSynthMenuButton();
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function buildShareableTrailUrl() {
      const st = ensureState();
      const origin = (global.location && global.location.origin) || '';
      const pathname = (global.location && global.location.pathname) || '/graph';
      const sp = new URLSearchParams();
      if (st.trail.length) {
        const kept = [];
        for (let i = 0; i < st.trail.length && kept.length < MAX_TRAIL_IDS; i++) {
          const id = st.trail[i].id;
          if (!ENTITY_ID_RE.test(id)) continue;
          const candidate = kept.concat([id]).join(',');
          if (utf8ByteLength(candidate) > MAX_TRAIL_BYTES) break;
          kept.push(id);
        }
        if (kept.length) sp.set('trail', kept.join(','));
      }
      if (st.lens && st.lens !== 'map') sp.set('lens', st.lens);
      if (st.lens === 'focus' && st.focusAnchorId && ENTITY_ID_RE.test(st.focusAnchorId)) {
        sp.set('anchor', st.focusAnchorId);
      } else if (st.lens === 'bridge' && st.bridgeSourceId && st.bridgeTargetId) {
        sp.set('pair', st.bridgeSourceId + ',' + st.bridgeTargetId);
      }
      const qs = sp.toString();
      return origin + pathname + (qs ? '?' + qs : '');
    }

    function copyTrailLink() {
      const url = buildShareableTrailUrl();
      const done = () => {
        if (typeof hooks.onToast === 'function') hooks.onToast(tr('ws.trail.link_copied'), 'ok');
        else showNotice(tr('ws.trail.link_copied'));
      };
      if (global.navigator && global.navigator.clipboard && typeof global.navigator.clipboard.writeText === 'function') {
        global.navigator.clipboard.writeText(url).then(done).catch(() => {
          if (typeof global.prompt === 'function') global.prompt(tr('ws.trail.copy_link'), url);
        });
      } else if (typeof global.prompt === 'function') {
        global.prompt(tr('ws.trail.copy_link'), url);
      }
    }

    function syncSynthMenuButton() {
      const st = ensureState();
      const count = st.trail.length;
      const sb = global.document.getElementById('synthbtn');
      if (sb) {
        const lbl = sb.querySelector('.btn-label');
        const text = tr('ws.menu.synth') + ' (' + count + ')';
        if (lbl) lbl.textContent = text;
        sb.title = text;
      }
      const legacyChips = global.document.getElementById('synthchips');
      if (legacyChips) legacyChips.replaceChildren();
    }

    function hasApiProvider() {
      if (typeof global.hasApiProvider === 'function') return Boolean(global.hasApiProvider());
      if (global.ClaireIngestDialogs && typeof global.ClaireIngestDialogs.isApiProviderAvailable === 'function') {
        return Boolean(global.ClaireIngestDialogs.isApiProviderAvailable());
      }
      return true;
    }

    let workspaceTab = 'detail';
    let dockView = 'graph';
    let auditSubTab = 'conflict';
    let contradictionsCache = { kbKey: null, loading: false, data: null, error: null, fetchedAt: 0 };
    let contradictionsReqSeq = 0;
    let activeWitnessGroup = null;
    let lastEntityDetail = null;
    let homeMiniHoverId = null;
    let homeMiniRafId = null;
    let homeMiniWrapEl = null;
    let homeMiniCanvasEl = null;
    let homeMiniLastOpts = null;
    const expandedObsIds = new Set();
    const expandedRelIds = new Set();
    const expandedPatternIds = new Set();

    function currentKbApiRef() {
      if (typeof global.currentKbNumber === 'function') {
        const n = global.currentKbNumber();
        if (n) return n;
      }
      const cfg = global.__CLAIRE_CONFIG || {};
      const m = String((global.location && global.location.pathname) || '').match(/\/kb\/([1-9]\d*)\//);
      if (m) return m[1];
      if (cfg.themeMode === 'multi' || !isThemeWorkspace()) return 'personal';
      return '';
    }

    function rootUrl(rel) {
      if (typeof global.rootUrl === 'function') return global.rootUrl(rel);
      const clean = String(rel || '').replace(/^\/+/, '');
      return '/' + clean;
    }

    function syncApiProviderState() {
      const apiOk = hasApiProvider();
      const synthBtn = global.document.getElementById('dock-synth-btn');
      if (synthBtn) {
        const st = ensureState();
        const disabled = !apiOk || !st.trail.length || !canWrite() || isThemeWorkspace();
        synthBtn.disabled = disabled;
        if (!apiOk) {
          synthBtn.setAttribute('aria-disabled', 'true');
          synthBtn.dataset.apiDisabled = '1';
          synthBtn.title = tr('ws.api.synth_no_api');
        } else {
          synthBtn.removeAttribute('aria-disabled');
          delete synthBtn.dataset.apiDisabled;
          synthBtn.title = tr('ws.trail.synthesize', { count: st.trail.length });
        }
      }
      const rqInput = global.document.getElementById('entws-rq');
      const rqBtn = global.document.getElementById('entws-rq-btn');
      [rqInput, rqBtn].forEach(node => {
        if (!node) return;
        const disabled = !apiOk || !canWrite();
        node.disabled = disabled;
        if (!apiOk) {
          node.setAttribute('aria-disabled', 'true');
          node.dataset.apiDisabled = '1';
          node.title = tr('ws.research.no_api_hint');
        } else if (!canWrite()) {
          node.setAttribute('aria-disabled', 'true');
          node.title = tr('ws.research.admin_only_hint');
        } else {
          node.removeAttribute('aria-disabled');
          delete node.dataset.apiDisabled;
          node.removeAttribute('title');
        }
      });
      const rqHint = global.document.getElementById('entws-rq-hint');
      if (rqHint) {
        rqHint.textContent = !apiOk ? tr('ws.research.no_api_hint') : (!canWrite() ? tr('ws.research.admin_only_hint') : tr('ws.research.hint'));
      }
      const qHint = global.document.getElementById('dock-queue-api-hint');
      if (qHint) qHint.hidden = apiOk;
      if (typeof global.document.getElementById === 'function') {
        const sb = global.document.getElementById('synthbtn');
        if (sb) {
          sb.disabled = !apiOk;
          if (!apiOk) { sb.setAttribute('aria-disabled', 'true'); sb.dataset.apiDisabled = '1'; sb.title = tr('ws.api.synth_no_api'); }
          else { sb.removeAttribute('aria-disabled'); delete sb.dataset.apiDisabled; }
        }
      }
    }

    async function synthesizeTrail() {
      if (!canWrite() || isThemeWorkspace()) return;
      if (!hasApiProvider()) {
        if (typeof hooks.onToast === 'function') hooks.onToast(tr('ws.api.synth_no_api'), 'warn');
        else if (typeof global.alert === 'function') global.alert(tr('ws.api.synth_no_api'));
        return;
      }
      const st = ensureState();
      if (!st.trail.length) {
        if (typeof hooks.onToast === 'function') hooks.onToast(tr('ws.synth.need_nodes'), 'warn');
        else if (typeof global.alert === 'function') global.alert(tr('ws.synth.need_nodes'));
        return;
      }
      const resultHost = global.document.getElementById('dock-synth-result') || global.document.getElementById('panel');
      if (resultHost) {
        resultHost.replaceChildren(
          el('p', { className: 'hint' }, [makeIcon('puzzle'), ' ', tr('ws.synth.running', { count: st.trail.length })])
        );
      }
      if (typeof global.openEntityDock === 'function' && hooks.getCenterView && hooks.getCenterView() === 'graph') {
        setDockView('queue');
        global.openEntityDock({ dockView: 'queue' });
      } else if (typeof hooks.onOpenDetailPane === 'function') {
        hooks.onOpenDetailPane();
      }

      const trailPayload = st.trail.map(step => ({
        id: step.id,
        via_edge_id: step.viaEdgeId || null,
        via_predicate: step.viaPredicate || null,
      }));
      const nodeIds = st.trail.map(step => step.id);

      try {
        const r = await fetch(apiUrl('synthesize'), {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
          body: JSON.stringify({ trail: trailPayload, node_ids: nodeIds }),
        });
        if (r.status === 401 || r.status === 404) {
          if (typeof hooks.onExpireWriteAccess === 'function') hooks.onExpireWriteAccess();
          if (resultHost) resultHost.replaceChildren(el('p', { className: 'hint', text: tr('ws.common.session_expired') }));
          return;
        }
        const d = await r.json().catch(() => ({ error: 'HTTP ' + r.status }));
        if (!resultHost) return;
        if (d.error || d.detail) {
          resultHost.replaceChildren(el('p', { className: 'hint', text: tr('ws.common.error_prefix') + ' ' + String(d.error || d.detail) }));
          return;
        }
        const entities = Array.isArray(d.entities) ? d.entities : [];
        const heading = el('h3', { className: 'entws-sec-title' }, [
          makeIcon('trail'),
          ' ',
          tr('ws.synth.title'),
          ' ',
          el('small', { text: tr('ws.synth.nodes', { count: entities.length }) }),
        ]);
        const answerEl = el('div', { className: 'synth', text: String(d.answer || '') });
        const targetsEl = el('p', { className: 'al', text: tr('ws.synth.targets') + ' ' + entities.join(' → ') });
        resultHost.replaceChildren(heading, answerEl, targetsEl);
      } catch (err) {
        if (resultHost) {
          resultHost.replaceChildren(el('p', { className: 'hint', text: tr('ws.common.request_failed') + ' ' + String(err) }));
        }
      }
    }

    // --- Canvas Overlays Mounted in #netwrap / #gctxrow ---
    function ensureWorkspaceControls() {
      // Modern strict-mode-separation UI hosts controls in #entity-workspace & #entity-dock; skip legacy stacked #gt-toolbar/#trailbar.
      if (global.document.getElementById('entity-dock')) {
        syncDockHeaderControls();
        renderDockQueuePane();
        return;
      }
      const netwrap = global.document.getElementById('netwrap');
      if (!netwrap) return;
      const gctxrow = global.document.getElementById('gctxrow');
      let gtToolbar = global.document.getElementById('gt-toolbar');
      if (!gtToolbar) {
        gtToolbar = el('div', {
          id: 'gt-toolbar',
          className: 'gt-toolbar',
          role: 'region',
          'aria-label': tr('ws.lens.aria'),
        });
        if (gctxrow && gctxrow.parentNode === netwrap) {
          netwrap.insertBefore(gtToolbar, gctxrow);
        } else {
          netwrap.appendChild(gtToolbar);
        }
      }
      if (!global.document.getElementById('lensbar')) {
        const lb = el('div', {
          id: 'lensbar',
          role: 'tablist',
          'aria-label': tr('ws.lens.aria'),
        });
        gtToolbar.appendChild(lb);
      }
      if (!global.document.getElementById('mapmodebar')) {
        const mb = el('div', {
          id: 'mapmodebar',
          role: 'group',
          'aria-label': tr('ws.map_mode.aria'),
        });
        gtToolbar.appendChild(mb);
      }
      if (!global.document.getElementById('strengthbar')) {
        const sb = el('div', {
          id: 'strengthbar',
          role: 'group',
          'aria-label': tr('ws.strength.aria'),
        });
        gtToolbar.appendChild(sb);
      }
      if (!global.document.getElementById('trailbar')) {
        const tb = el('div', {
          id: 'trailbar',
          role: 'region',
          'aria-label': tr('ws.trail.aria'),
        });
        netwrap.appendChild(tb);
      }
      renderLensBar();
      renderMapModeBar();
      renderStrengthBar();
      renderTrailBar();
    }

    function renderLensBar() {
      const bar = global.document.getElementById('lensbar');
      if (!bar) return;
      const st = ensureState();
      const conflictCount = intel && intel.contradictions ? intel.contradictions.totalGroups : 0;
      const defs = [
        { id: 'map', icon: 'map', label: tr('ws.lens.map'), title: tr('ws.lens.map_title') },
        { id: 'focus', icon: 'target', label: tr('ws.lens.focus'), title: tr('ws.lens.focus_title') },
        { id: 'bridge', icon: 'bridge', label: tr('ws.lens.bridge'), title: tr('ws.lens.bridge_title') },
        { id: 'contradiction', icon: 'tension', label: tr('ws.lens.contradiction'), title: tr('ws.lens.contradiction_title'), badge: conflictCount > 0 ? String(conflictCount) : null },
        { id: 'discovery', icon: 'discovery', label: tr('ws.lens.discovery'), title: tr('ws.lens.discovery_title') },
      ];
      const frag = global.document.createDocumentFragment();
      for (let i = 0; i < defs.length; i++) {
        const d = defs[i];
        const active = st.lens === d.id;
        const btn = el('button', {
          type: 'button',
          className: 'gt-lens-btn',
          role: 'tab',
          'aria-selected': active ? 'true' : 'false',
          title: d.title,
          dataset: { lens: d.id },
          onClick: () => setLens(d.id),
        }, [
          makeIcon(d.icon),
          el('span', { text: d.label }),
          d.badge ? el('span', { className: 'gt-lens-badge', text: d.badge }) : null,
        ]);
        frag.appendChild(btn);
      }
      bar.replaceChildren(frag);
    }

    function renderMapModeBar() {
      const bar = global.document.getElementById('mapmodebar');
      if (!bar) return;
      const st = ensureState();
      const macroCount = (intel && Array.isArray(intel.units)) ? intel.units.filter(u => u.isMacro).length : 0;
      bar.hidden = st.lens !== 'map' || macroCount < 2;
      if (bar.hidden) {
        bar.replaceChildren();
        return;
      }
      const mode = st.mapViewMode === 'meta' ? 'meta' : 'atlas';
      const frag = global.document.createDocumentFragment();
      const defs = [
        { id: 'meta', label: tr('ws.map_mode.meta'), title: tr('ws.map_mode.meta_title') },
        { id: 'atlas', label: tr('ws.map_mode.atlas'), title: tr('ws.map_mode.atlas_title') },
      ];
      for (let i = 0; i < defs.length; i++) {
        const d = defs[i];
        frag.appendChild(el('button', {
          type: 'button',
          className: 'gt-mapmode-btn',
          'aria-pressed': mode === d.id ? 'true' : 'false',
          title: d.title,
          dataset: { mapMode: d.id },
          text: d.label,
          onClick: () => setMapViewMode(d.id),
        }));
      }
      if (mode === 'meta' && Array.isArray(st.expandedUnitIds) && st.expandedUnitIds.length > 0) {
        frag.appendChild(el('button', {
          type: 'button',
          className: 'gt-mapmode-btn',
          dataset: { mapAction: 'collapse' },
          text: tr('ws.map_mode.collapse_all'),
          onClick: () => collapseAllUnits(),
        }));
      }
      bar.replaceChildren(frag);
    }

    function renderStrengthBar() {
      const bar = global.document.getElementById('strengthbar');
      if (!bar) return;
      const st = ensureState();
      const isCollapsedMeta = st.mapViewMode === 'meta' && !(Array.isArray(st.expandedUnitIds) && st.expandedUnitIds.length > 0);
      bar.hidden = st.lens !== 'map' || isCollapsedMeta;
      if (bar.hidden) {
        bar.replaceChildren();
        return;
      }
      const defs = [
        { id: 'all', label: tr('ws.strength.all') },
        { id: 'balanced', label: tr('ws.strength.balanced') },
        { id: 'core', label: tr('ws.strength.core') },
      ];
      const frag = global.document.createDocumentFragment();
      for (let i = 0; i < defs.length; i++) {
        const d = defs[i];
        const active = st.strengthTier === d.id;
        frag.appendChild(el('button', {
          type: 'button',
          className: 'gt-strength-btn',
          'aria-pressed': active ? 'true' : 'false',
          dataset: { strength: d.id },
          text: d.label,
          onClick: () => setStrengthTier(d.id),
        }));
      }
      bar.replaceChildren(frag);
    }

    function renderTrailBar() {
      // Floating #trailbar is retired in favor of the structured #dock-pane-queue view inside #entity-dock.
      const badge = global.document.getElementById('dock-queue-badge');
      const st = ensureState();
      const count = (st.trail || []).length;
      if (badge) {
        badge.textContent = String(count);
        badge.hidden = count === 0;
      }
      renderDockQueuePane();
      syncApiProviderState();
      const bar = global.document.getElementById('trailbar');
      if (bar) {
        bar.hidden = true;
        bar.replaceChildren();
      }
    }

    // --- Declarative Scene Projection & Engine Commit ---
    function syncLayerStackVisibility() {
      const stack = global.document.getElementById('layerstack');
      const st = ensureState();
      const show25D = Boolean(elevationMode && st.lens === 'map' && !isThemeWorkspace());
      if (stack) {
        stack.hidden = !show25D;
      }
    }

    function applyMultiRelFilter(spec) {
      if (!spec || !relFilterSet || relFilterSet.size <= 1) return;
      for (let i = 0; i < spec.edges.length; i++) {
        const es = spec.edges[i];
        if (!es || !es.visible || es.isVirtualGap || es.isBridge || es.isRemoteEdge) continue;
        const mEdge = es.idx >= 0 && model && model.edges[es.idx];
        if (mEdge && !relFilterSet.has(mEdge.label)) {
          es.visible = false;
        }
      }
    }

    function projectAndCommit(opts) {
      if (!model || !intel) return null;
      const cfg = opts || {};
      const g = CG();
      const st = ensureState();
      const netEl = global.document.getElementById('net');
      st.viewportWidth = (netEl && netEl.clientWidth) || global.innerWidth || 1200;
      st.viewportHeight = (netEl && netEl.clientHeight) || global.innerHeight || 760;
      st.zoomScale = engine ? engine.getScale() : 1;
      st.reducedMotion = isReducedMotion();
      st.elevationMode = Boolean(elevationMode && st.lens === 'map' && model.bridges.length > 0);
      st.layerVisibility = Object.assign({}, layerVisibility);
      st.layerFocusZ = layerFocusZ;
      st.relFilter = (relFilterSet && relFilterSet.size === 1) ? Array.from(relFilterSet)[0] : null;
      st.hasRelFilter = Boolean(relFilterSet && relFilterSet.size > 0);
      st.unitSubtextFn = count => tr('ws.graph.units_members', { count });
      st.labels = {
        unitsMembers: tr('ws.graph.units_members', { count: '{count}' }),
        sharedDocs: tr('ws.graph.discovery_shared_docs', { count: '{count}' }),
        sharedTies: tr('ws.graph.canvas_shared_ties', { count: '{count}' }),
        contradictionTitle: tr('ws.graph.contradiction_title'),
        contradictionAssertions: tr('ws.graph.contradiction_assertions', { count: '{count}' }),
        ring1: tr('ws.graph.canvas_ring1'),
        ring2: tr('ws.graph.canvas_ring2'),
        ring3: tr('ws.graph.canvas_ring3'),
        anchorA: tr('ws.graph.canvas_anchor_a'),
        anchorB: tr('ws.graph.canvas_anchor_b'),
        bridgePaths: tr('ws.graph.canvas_bridge_paths', { count: '{count}' }),
        bridgeNone: tr('ws.graph.canvas_bridge_none'),
        bridgeMediators: tr('ws.graph.canvas_bridge_mediators'),
        discDocs: tr('ws.graph.canvas_disc_docs', { count: '{count}' }),
        discVia: tr('ws.graph.canvas_disc_via', { count: '{count}' }),
        discGap: tr('ws.graph.canvas_disc_gap'),
        searchMatches: tr('ws.graph.canvas_search_matches', { count: '{count}' }),
        searchPrefix: tr('ws.graph.canvas_search_prefix', { query: '{query}' }),
        bridgeCount: tr('ws.map_mode.bridge_count', { count: '{count}' }),
      };
      st.allowMacroInitialFit = false;
      st.allowMetaFit = Boolean(!cfg.preserveCamera && st.lens === 'map' && st.mapViewMode === 'meta' && (cfg.initialFit || cfg.allowMetaFit || !engine || !engine._cameraSet));

      const tokens = readCssTokens();
      sceneSpec = g.ViewModel.computeScene(model, intel, st, tokens);
      applyMultiRelFilter(sceneSpec);

      if (layout) {
        layout.applyScene(sceneSpec, { instant: true });
      }

      if (engine) {
        const posBundle = layout ? { x: layout.targetX, y: layout.targetY } : null;
        const autoInitialFit = Boolean(cfg.initialFit && (!sceneSpec.cameraHint || sceneSpec.cameraHint.action === 'none'));
        if (!cfg.preserveCamera) lastCamera = null;
        engine.setScene(sceneSpec, {
          positions: posBundle,
          layout,
          animate: cfg.animate !== false && !st.reducedMotion,
          preserveCamera: Boolean(cfg.preserveCamera),
          fit: cfg.fit || autoInitialFit,
        });
        if (!cfg.preserveCamera && !engine.camAnim) rememberCamera();
      }

      // Reset one-shot pivot / expansion fit transition markers.
      st.pivotFromId = null;
      st.pivotToId = null;
      st.fitExpandedUnitId = null;
      st.allowMetaFit = false;
      st.transitionKind = 'morph';

      syncLayerStackVisibility();
      renderLensBar();
      renderMapModeBar();
      renderStrengthBar();
      renderTrailBar();
      syncDockHeaderControls();
      syncFilterDrawerControls();
      syncSynthMenuButton();
      updateGraphStatusStat();
      if (typeof hooks.onEntityListChanged === 'function') hooks.onEntityListChanged();
      return sceneSpec;
    }

    function updateGraphStatusStat() {
      const statEl = global.document.getElementById('stat');
      if (!statEl || !sceneSpec || !model) return;
      const st = ensureState();
      let shown = 0;
      for (let i = 0; i < model.primaryCount; i++) {
        if (sceneSpec.nodes[i] && sceneSpec.nodes[i].visible) shown++;
      }
      const parts = [tr('ws.graph.status_shown', { shown, total: model.primaryCount }).replace(/<\/?b>/g, '')];
      if (st.minDeg > 0 && st.lens === 'map') {
        parts.push(tr('ws.graph.status_degree', { count: st.minDeg }));
      }
      if (relFilterSet && relFilterSet.size) {
        const totalRel = typeof hooks.getAllRelTypesCount === 'function' ? hooks.getAllRelTypesCount() : relFilterSet.size;
        parts.push(tr('ws.graph.status_relations', { shown: relFilterSet.size, total: totalRel }));
      }
      if (st.searchMatchIds && st.searchMatchIds.size) {
        parts.push(tr('ws.graph.status_emphasis', { count: st.searchMatchIds.size }));
      }
      const span = el('span', { className: 'graphstat', text: parts.join(' · ') });
      statEl.replaceChildren(span);
    }

    // --- Lens & Navigation Actions ---
    function setLens(nextLens, opts) {
      if (!VALID_LENSES.includes(nextLens)) return;
      const st = ensureState();
      const prevLens = st.lens;
      const cfg = opts || {};
      bridgePickAwaitingSecond = false;
      st.lens = nextLens;
      st.transitionKind = (nextLens === 'focus' && prevLens === 'focus') ? 'focus_pivot' : 'morph';

      if (nextLens === 'focus') {
        const targetAnchor = cfg.anchorId || st.selectedNodeId || st.focusAnchorId || (model && model.nodes[0] && model.nodes[0].id) || null;
        if (targetAnchor && st.focusAnchorId && st.focusAnchorId !== targetAnchor) {
          st.pivotFromId = st.focusAnchorId;
          st.pivotToId = targetAnchor;
          st.focusHistory = st.focusHistory.filter(id => id !== st.focusAnchorId).concat([st.focusAnchorId]).slice(-12);
        }
        if (targetAnchor) {
          st.focusAnchorId = targetAnchor;
          st.deeplinkExemptId = targetAnchor;
          st.focusPage = 0;
          st.similarityData = null;
        }
      } else if (nextLens === 'bridge') {
        if (cfg.sourceId) st.bridgeSourceId = String(cfg.sourceId);
        if (cfg.targetId) st.bridgeTargetId = String(cfg.targetId);
        st.activePathIdx = 0;
        if (!st.bridgeSourceId && st.selectedNodeId) st.bridgeSourceId = st.selectedNodeId;
        if (cfg.pickSecond) {
          bridgePickAwaitingSecond = true;
          showNotice(tr('ws.graph.bridge_pick_prompt'));
        } else {
          showNotice('');
        }
      } else {
        showNotice('');
      }

      projectAndCommit({ animate: true, preserveCamera: false });
      prefetchSimilarityForCurrentLens();
      if (typeof hooks.setCenterView === 'function' && (!hooks.getCenterView || hooks.getCenterView() !== 'graph')) {
        hooks.setCenterView('graph');
      }
      if (nextLens !== 'map' || !st.selectedNodeId) {
        renderOverviewPanel();
      }
      if (nextLens !== 'map' && typeof hooks.onOpenDetailPane === 'function') {
        hooks.onOpenDetailPane();
      }
    }

    function setMapViewMode(mode) {
      const st = ensureState();
      const next = mode === 'meta' ? 'meta' : 'atlas';
      st.mapViewMode = next;
      if (next === 'meta') st.expandedUnitIds = [];
      st.fitExpandedUnitId = null;
      st.lens = 'map';
      if (next === 'atlas' && engine) {
        engine._userCameraOverride = false;
      }
      projectAndCommit({ preserveCamera: false, animate: true, allowMetaFit: next === 'meta', initialFit: next === 'atlas', fit: next === 'atlas' ? true : undefined });
      syncOverviewIfVisible();
    }

    function expandUnitLocal(unitId) {
      const st = ensureState();
      const uid = Number(unitId);
      if (!Number.isFinite(uid)) return;
      st.lens = 'map';
      st.mapViewMode = 'meta';
      const cur = Array.isArray(st.expandedUnitIds) ? st.expandedUnitIds.slice() : [];
      if (!cur.includes(uid)) {
        cur.push(uid);
      }
      st.expandedUnitIds = cur;
      st.fitExpandedUnitId = null;
      projectAndCommit({ preserveCamera: true, animate: true });
      syncOverviewIfVisible();
    }

    function collapseAllUnits() {
      const st = ensureState();
      st.expandedUnitIds = [];
      st.fitExpandedUnitId = null;
      if (st.selectedNodeId != null && model && intel && Array.isArray(intel.units)) {
        const selIdx = model.indexOf.get(st.selectedNodeId);
        if (selIdx != null && selIdx >= 0) {
          const isMacroAnchor = intel.units.some(u => u.isMacro && u.anchorIdx === selIdx);
          if (!isMacroAnchor) st.selectedNodeId = null;
        }
      }
      st.lens = 'map';
      st.mapViewMode = 'meta';
      projectAndCommit({ preserveCamera: false, animate: true, allowMetaFit: true });
      syncOverviewIfVisible();
    }

    function setStrengthTier(tier) {
      if (!VALID_STRENGTHS.includes(tier)) return;
      const st = ensureState();
      st.strengthTier = tier;
      // Frozen homeX/homeY preserved: never recompute atlas or reset camera!
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function setMinDeg(val) {
      const st = ensureState();
      st.minDeg = Math.max(0, Number(val) || 0);
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function setActiveDoc(docId) {
      const st = ensureState();
      st.activeDoc = docId || null;
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function setSearchMatches(query, ids) {
      const st = ensureState();
      st.searchQuery = String(query || '').trim();
      st.searchMatchIds = (ids && ids.length) ? new Set(ids.map(String)) : null;
      if (st.searchMatchIds && st.lens !== 'map') {
        st.lens = 'map';
      }
      projectAndCommit({ preserveCamera: !st.searchMatchIds, animate: true });
      if (engine && st.searchMatchIds && st.searchMatchIds.size) {
        const visIds = Array.from(st.searchMatchIds).filter(id => {
          const idx = model && model.indexOf.get(id);
          return idx != null && sceneSpec && sceneSpec.nodes[idx] && sceneSpec.nodes[idx].visible;
        });
        if (visIds.length === 1) {
          engine.focus(visIds[0], { scale: 1.2, animation: isReducedMotion() ? false : { duration: 360 } });
        } else if (visIds.length > 1) {
          engine.fit({ nodes: visIds, animation: isReducedMotion() ? false : { duration: 360 } });
        }
      }
    }

    function setSelectedNode(id, opts) {
      const st = ensureState();
      const nextId = id != null ? String(id) : null;
      st.selectedNodeId = nextId;
      if (nextId) st.deeplinkExemptId = nextId;
      if (engine) {
        engine.selectedNodes = nextId ? new Set([nextId]) : new Set();
      }
      projectAndCommit({ preserveCamera: !(opts && opts.fit), animate: false });
      if (opts && opts.focus && nextId && engine) {
        engine.focus(nextId, { scale: opts.scale || 1.25, animation: isReducedMotion() ? false : { duration: 360 } });
      }
    }

    function setSelectedEdges(edgeIds) {
      const st = ensureState();
      st.selectedEdgeIds = edgeIds && edgeIds.length ? new Set(edgeIds) : null;
      if (engine) engine.selectedEdges = st.selectedEdgeIds ? new Set(st.selectedEdgeIds) : new Set();
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function setShowInferred(val) {
      const st = ensureState();
      st.showInferred = Boolean(val);
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function setInferredOrigin(mode) {
      const allowed = ['all', 'asserted', 'symmetry', 'transitivity'];
      const st = ensureState();
      st.inferredOrigin = allowed.includes(mode) ? mode : 'all';
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function setRelFilter(nextSet) {
      relFilterSet = (nextSet && nextSet.size) ? new Set(nextSet) : null;
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function setThemeKbFilter(kbNum) {
      const st = ensureState();
      st.themeKbFilter = kbNum ? String(kbNum) : null;
      projectAndCommit({ preserveCamera: false, animate: true });
    }

    function setElevationMode(on, isUserOverride) {
      elevationMode = Boolean(on);
      if (isUserOverride) elevationUserOverride = elevationMode;
      if (!elevationMode) layerFocusZ = null;
      if (engine) {
        engine.setElevationMode(elevationMode);
        engine.setOptions({ renderer: { layerVisibility: Object.assign({}, layerVisibility), layerFocus: layerFocusZ } });
      }
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function setLayerVisibilityKey(key, visible) {
      if (!key || key === 'z:0') return;
      layerVisibility[key] = Boolean(visible);
      if (engine) engine.setOptions({ renderer: { layerVisibility: Object.assign({}, layerVisibility) } });
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function setLayerFocusZ(z) {
      if (z === null || layerFocusZ === z) layerFocusZ = null;
      else layerFocusZ = +z;
      if (engine) engine.setOptions({ renderer: { layerFocus: layerFocusZ } });
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function cycleLayerFocusZ(dir) {
      if (!elevationMode || !model || !model.layers.length) return;
      const zs = [...new Set(model.layers.map(l => l.z))].sort((a, b) => a - b);
      if (!zs.length) return;
      const seq = [null, ...zs];
      const curIdx = seq.indexOf(layerFocusZ);
      const nextIdx = curIdx < 0 ? 0 : (curIdx + dir + seq.length) % seq.length;
      layerFocusZ = seq[nextIdx];
      if (engine) engine.setOptions({ renderer: { layerFocus: layerFocusZ } });
      projectAndCommit({ preserveCamera: true, animate: false });
    }

    function selectAndFocusNode(id) {
      if (!id) return;
      if (typeof hooks.onNodeSelect === 'function') {
        hooks.onNodeSelect(id, { focus: true, openDetail: true });
      } else {
        setSelectedNode(id, { focus: true });
      }
    }

    function focusUnit(unitId) {
      if (!intel || !model || !engine) return;
      const unit = intel.unitById && intel.unitById.get(unitId);
      if (!unit || !unit.members.length) return;
      const ids = unit.members.map(idx => model.nodes[idx].id);
      engine.fit({ nodes: ids, animation: isReducedMotion() ? false : { duration: 360 } });
    }

    function startBridgeFrom(sourceId) {
      setLens('bridge', { sourceId, pickSecond: true });
    }

    function openBridgePair(aId, bId) {
      setLens('bridge', { sourceId: aId, targetId: bId, pickSecond: false });
    }

    // --- Context Panel Safe DOM Renderers ---
    function syncOverviewIfVisible() {
      const st = ensureState();
      const cv = typeof hooks.getCenterView === 'function' ? hooks.getCenterView() : 'graph';
      if (cv !== 'graph') return;
      if (st.lens === 'map' && st.selectedNodeId) return;
      renderOverviewPanel();
    }

    function renderOverviewPanel(targetEl) {
      const panelEl = targetEl || global.document.getElementById('panel');
      if (!panelEl) return;
      if (!model || !sceneSpec) return;
      const st = ensureState();

      if (st.lens === 'focus') {
        renderFocusPanel(panelEl);
        return;
      }
      if (st.lens === 'bridge') {
        renderBridgePanel(panelEl);
        return;
      }
      if (st.lens === 'contradiction') {
        renderContradictionPanel(panelEl);
        return;
      }
      if (st.lens === 'discovery') {
        renderDiscoveryPanel(panelEl);
        return;
      }
      renderMapOverviewPanel(panelEl);
    }

    function makeNodeRowButton(node, metaText, onClickFn, opts) {
      const cfg = opts || {};
      const row = el('button', {
        type: 'button',
        className: cfg.className || 'gt-tier-row',
        role: 'listitem',
        dataset: { entityId: node.id },
        onClick: onClickFn,
        onMouseenter: () => {
          if (engine) engine.setHoverEntity(node.id);
          if (global.ClaireLocalGraph && typeof global.ClaireLocalGraph.setEntityHoverHighlight === 'function') {
            global.ClaireLocalGraph.setEntityHoverHighlight(node.id);
          }
        },
        onMouseleave: () => {
          if (engine) engine.setHoverEntity(null);
          if (global.ClaireLocalGraph && typeof global.ClaireLocalGraph.clearEntityHoverHighlight === 'function') {
            global.ClaireLocalGraph.clearEntityHoverHighlight();
          }
        },
      }, [
        el('span', { className: 'gt-row-main' }, [
          el('span', { className: 'gt-dot', style: { background: colorForGroup(node.group) } }),
          el('span', { className: 'gt-row-label', text: node.label || node.id }),
        ]),
        metaText ? el('span', { className: 'gt-row-meta', text: metaText }) : null,
      ]);
      return row;
    }

    function renderMapOverviewPanel(panelEl) {
      const stack = el('div', { className: 'gt-panel-stack' });

      if (intelBuilding) {
        stack.appendChild(el('div', { className: 'gt-intel-banner', text: tr('ws.graph.intel_building') }));
      }

      // Topic Clusters Card (Quick Lens Shortcuts removed to avoid duplicating primary tabs)
      const metaSum = sceneSpec && sceneSpec.panelData ? sceneSpec.panelData.metaSummary : null;
      const isMetaActive = Boolean(metaSum && metaSum.mapViewMode === 'meta');
      if (isMetaActive && metaSum.collapsedRemainderCount > 0) {
        stack.appendChild(el('div', { className: 'gt-card gt-intel-banner' }, [
          el('div', { text: tr('ws.map_mode.remainder_hint', { count: metaSum.collapsedRemainderCount }) }),
          el('button', {
            type: 'button',
            className: 'ws-btn ws-btn-sm',
            text: tr('ws.map_mode.open_full_atlas'),
            onClick: () => setMapViewMode('atlas'),
          }),
        ]));
      }
      const expandedSet = new Set(isMetaActive && Array.isArray(metaSum.expandedUnitIds) ? metaSum.expandedUnitIds : []);
      const macroUnits = (intel && Array.isArray(intel.units)) ? intel.units.filter(u => u.isMacro) : [];
      if (macroUnits.length) {
        const list = el('div', { className: 'gt-unit-list', role: 'list' });
        for (let i = 0; i < Math.min(8, macroUnits.length); i++) {
          const u = macroUnits[i];
          const anchor = u.anchorIdx >= 0 ? model.nodes[u.anchorIdx] : null;
          const isExp = expandedSet.has(u.id);
          list.appendChild(el('button', {
            type: 'button',
            className: 'gt-unit-row',
            role: 'listitem',
            onClick: () => (isMetaActive ? expandUnitLocal(u.id) : focusUnit(u.id)),
          }, [
            el('span', { className: 'gt-row-main' }, [
              el('span', { className: 'gt-dot', style: { background: colorForGroup(anchor ? anchor.group : 'Concept') } }),
              el('span', { className: 'gt-row-label', text: u.label }),
            ]),
            isExp
              ? el('span', { className: 'gt-pill accent', text: tr('ws.map_mode.expanded_badge') })
              : el('span', { className: 'gt-row-meta', text: tr('ws.graph.units_members', { count: u.size }) }),
          ]));
        }
        stack.appendChild(el('section', { className: 'gt-card' }, [
          el('div', { className: 'gt-card-head' }, [
            el('h3', { className: 'gt-card-title' }, [makeIcon('map'), el('span', { text: tr('ws.graph.units_title') })]),
            el('span', { className: 'gt-card-sub', text: tr('ws.graph.units_sub', { count: macroUnits.length }) }),
          ]),
          list,
        ]));
      }

      // Cross-Unit Bridges Card
      const crossEdges = (intel && Array.isArray(intel.crossUnitEdges)) ? intel.crossUnitEdges : [];
      const bridgeRows = [];
      const seenBridgeNodes = new Set();
      for (let i = 0; i < crossEdges.length && bridgeRows.length < 6; i++) {
        const ce = crossEdges[i];
        const uIdx = ce.u != null ? ce.u : ce.fromIdx;
        const vIdx = ce.v != null ? ce.v : ce.toIdx;
        if (uIdx == null || vIdx == null) continue;
        const uNode = model.nodes[uIdx];
        const vNode = model.nodes[vIdx];
        if (!uNode || !vNode) continue;
        const pairKey = uNode.id < vNode.id ? (uNode.id + ':' + vNode.id) : (vNode.id + ':' + uNode.id);
        if (seenBridgeNodes.has(pairKey)) continue;
        seenBridgeNodes.add(pairKey);
        const firstEdgeIdx = Array.isArray(ce.edgeIdxs) && ce.edgeIdxs.length ? ce.edgeIdxs[0] : -1;
        const primaryEdge = firstEdgeIdx >= 0 ? model.edges[firstEdgeIdx] : null;
        const predLabel = ce.label || (primaryEdge && primaryEdge.label) || '↔';
        const uUnit = intel && intel.unitById && ce.unitU != null ? intel.unitById.get(ce.unitU) : null;
        const vUnit = intel && intel.unitById && ce.unitV != null ? intel.unitById.get(ce.unitV) : null;
        const unitSub = uUnit && vUnit && uUnit.id !== vUnit.id ? (uUnit.label + ' → ' + vUnit.label + ' · ' + predLabel) : predLabel;
        bridgeRows.push({ uNode, vNode, unitSub });
      }
      if (bridgeRows.length) {
        const bList = el('div', { className: 'gt-bridge-list', role: 'list' });
        for (let i = 0; i < bridgeRows.length; i++) {
          const br = bridgeRows[i];
          bList.appendChild(el('button', {
            type: 'button',
            className: 'gt-bridge-row',
            role: 'listitem',
            onClick: () => openBridgePair(br.uNode.id, br.vNode.id),
          }, [
            el('span', { className: 'gt-row-main' }, [
              el('span', { className: 'gt-dot', style: { background: colorForGroup(br.uNode.group) } }),
              el('span', { className: 'gt-row-label', text: br.uNode.label + ' ↔ ' + br.vNode.label }),
            ]),
            el('span', { className: 'gt-row-meta', text: br.unitSub }),
          ]));
        }
        stack.appendChild(el('section', { className: 'gt-card' }, [
          el('div', { className: 'gt-card-head' }, [
            el('h3', { className: 'gt-card-title' }, [makeIcon('bridge'), el('span', { text: tr('ws.graph.cross_bridges_title') })]),
            el('span', { className: 'gt-card-sub', text: tr('ws.graph.cross_bridges_sub') }),
          ]),
          bList,
        ]));
      }

      // Preserved #ctx-insights lists (hubs / bridges / recent) for continuity with HW-6
      const insightLists = getInsightLists();
      if (insightLists) {
        const insightsWrap = el('div', { className: 'ctx-insights', id: 'ctx-insights' }, [
          el('div', { className: 'ctx-insights-head' }, [
            el('h2', { className: 'ctx-sec-head', text: tr('home.map.header') }),
          ]),
        ]);
        const cols = el('div', { className: 'ctx-insights-cols' });
        const addCol = (colId, listKey, headKey, subKey, items, unitKey, valFn) => {
          if (!items.length) return;
          const rows = el('div', { className: 'home-map-col-rows ctx-insights-rows', id: 'ctx-insights-' + listKey + '-rows', role: 'list' });
          for (let i = 0; i < items.length; i++) {
            const n = items[i];
            rows.appendChild(el('button', {
              type: 'button',
              className: 'home-map-row ctx-insight-row',
              role: 'listitem',
              dataset: { homeEnt: n.id, insightEnt: n.id },
              onClick: () => selectAndFocusNode(n.id),
              onMouseenter: () => { if (engine) engine.setHoverEntity(n.id); },
              onMouseleave: () => { if (engine) engine.setHoverEntity(null); },
            }, [
              el('span', { className: 'home-map-dot', style: { background: colorForGroup(n.group) } }),
              el('span', { className: 'home-map-name', text: n.label || n.id }),
              el('span', { className: 'home-map-val', text: tr(unitKey, { count: valFn(n) }) }),
            ]));
          }
          cols.appendChild(el('div', { className: 'ctx-insights-col', id: colId, dataset: { mapList: listKey } }, [
            el('div', { className: 'home-map-col-head' }, [
              el('span', { text: tr(headKey) }),
              el('span', { className: 'home-map-col-sub', text: tr(subKey) }),
            ]),
            rows,
          ]));
        };
        addCol('ctx-insights-col-hubs', 'hubs', 'home.map.hubs', 'home.map.hubs_sub', insightLists.hubs, 'home.map.connections_unit', n => n.degree || 0);
        addCol('ctx-insights-col-bridges', 'bridges', 'home.map.bridges', 'home.map.bridges_sub', insightLists.bridges, 'home.map.docs_unit', n => (n.sources || []).length);
        addCol('ctx-insights-col-recent', 'recent', 'home.map.recent', 'home.map.recent_sub', insightLists.recent, 'home.map.connections_unit', n => n.degree || 0);
        insightsWrap.appendChild(cols);
        stack.appendChild(insightsWrap);
      }

      if (typeof hooks.renderExtraOverview === 'function') {
        hooks.renderExtraOverview(stack);
      }

      panelEl.replaceChildren(stack);
    }

    function renderFocusPanel(panelEl) {
      const pd = sceneSpec && sceneSpec.panelData;
      const fi = pd && pd.focusInfo;
      const de = pd && pd.deadEndEscape;
      const st = ensureState();
      const stack = el('div', { className: 'gt-panel-stack' });

      if (!fi || fi.empty) {
        stack.appendChild(el('p', { className: 'hint', text: tr('ws.ent.none') }));
        panelEl.replaceChildren(stack);
        return;
      }

      const headActions = el('div', { className: 'gt-card-actions' });
      if (fi.history && fi.history.length) {
        const prevId = fi.history[fi.history.length - 1];
        headActions.appendChild(el('button', {
          type: 'button',
          className: 'ws-btn ws-btn-sm',
          text: '← ' + tr('ws.graph.focus_back'),
          onClick: () => {
            st.focusHistory = st.focusHistory.slice(0, -1);
            st.pivotFromId = st.focusAnchorId;
            st.pivotToId = prevId;
            st.focusAnchorId = prevId;
            st.focusPage = 0;
            st.similarityData = null;
            st.transitionKind = 'focus_pivot';
            projectAndCommit({ animate: true });
            prefetchSimilarityForCurrentLens();
            renderFocusPanel(panelEl);
          },
        }));
      }
      headActions.appendChild(el('button', {
        type: 'button',
        className: 'ws-btn ws-btn-sm ws-btn-accent',
        onClick: () => addToTrail(fi.anchorId),
      }, [makeIcon('plus'), el('span', { text: tr('ws.trail.promote') })]));
      headActions.appendChild(el('button', {
        type: 'button',
        className: 'ws-btn ws-btn-sm',
        onClick: () => startBridgeFrom(fi.anchorId),
      }, [makeIcon('bridge'), el('span', { text: tr('ws.graph.open_bridge') })]));

      const headerCard = el('section', { className: 'gt-card' }, [
        el('div', { className: 'gt-card-head' }, [
          el('h3', { className: 'gt-card-title' }, [makeIcon('target'), el('span', { text: fi.anchorLabel })]),
          fi.hasCosineGrouping ? el('span', { className: 'gt-pill accent', text: tr('ws.graph.focus_cosine_badge') }) : null,
        ]),
        headActions,
      ]);

      if (fi.totalPages > 1) {
        headerCard.appendChild(el('div', { className: 'gt-focus-pager' }, [
          el('button', {
            type: 'button',
            className: 'ws-btn ws-btn-sm',
            disabled: fi.page <= 0,
            text: tr('ws.graph.focus_prev'),
            onClick: () => {
              st.focusPage = Math.max(0, st.focusPage - 1);
              projectAndCommit({ animate: true });
              renderFocusPanel(panelEl);
            },
          }),
          el('span', { text: tr('ws.graph.focus_page', { page: fi.page + 1, total: fi.totalPages }) }),
          el('button', {
            type: 'button',
            className: 'ws-btn ws-btn-sm',
            disabled: fi.page >= fi.totalPages - 1,
            text: tr('ws.graph.focus_next'),
            onClick: () => {
              st.focusPage = Math.min(fi.totalPages - 1, st.focusPage + 1);
              projectAndCommit({ animate: true });
              renderFocusPanel(panelEl);
            },
          }),
        ]));
      }
      stack.appendChild(headerCard);

      // Ring 1 list
      const params = (sceneSpec.layoutSpec && sceneSpec.layoutSpec.params) || {};
      const r1Idxs = Array.isArray(params.ring1Idxs) ? params.ring1Idxs : [];
      if (r1Idxs.length) {
        const list = el('div', { className: 'gt-tier-list', role: 'list' });
        for (let i = 0; i < r1Idxs.length; i++) {
          const n = model.nodes[r1Idxs[i]];
          if (!n) continue;
          const conn = findConnectingEdge(fi.anchorId, n.id);
          list.appendChild(makeNodeRowButton(n, (conn && conn.label) || String(n.degree), () => {
            setLens('focus', { anchorId: n.id });
          }));
        }
        stack.appendChild(el('section', { className: 'gt-card' }, [
          el('div', { className: 'gt-card-head' }, [
            el('h3', { className: 'gt-card-title', text: tr('ws.graph.focus_ring1', { count: r1Idxs.length, total: fi.totalDirect }) }),
          ]),
          list,
        ]));
      }

      // Ring 3 2-hop candidates
      const cands = Array.isArray(fi.candidates) ? fi.candidates : [];
      if (cands.length) {
        const list = el('div', { className: 'gt-tier-list', role: 'list' });
        for (let i = 0; i < cands.length; i++) {
          const c = cands[i];
          const n = model.nodes[c.targetIdx];
          if (!n) continue;
          const meta = c.sharedDocCount >= 2 ? tr('ws.graph.discovery_shared_docs', { count: c.sharedDocCount }) : (c.mediators.length + ' via');
          list.appendChild(makeNodeRowButton(n, meta, () => openBridgePair(fi.anchorId, n.id)));
        }
        stack.appendChild(el('section', { className: 'gt-card' }, [
          el('div', { className: 'gt-card-head' }, [
            el('h3', { className: 'gt-card-title', text: tr('ws.graph.focus_ring3', { count: cands.length }) }),
          ]),
          list,
        ]));
      }

      // Zero-Dead-End Leaf/Isolated Escape Card
      if (de && de.isLeafOrIsolated) {
        const escCard = el('section', { className: 'gt-deadend-card' }, [
          el('div', { className: 'gt-card-head' }, [
            el('h3', { className: 'gt-card-title', text: tr('ws.graph.deadend_title') }),
          ]),
        ]);
        if (de.sameDocPeers && de.sameDocPeers.length) {
          escCard.appendChild(el('div', { className: 'gt-card-sub', text: tr('ws.graph.deadend_same_doc') }));
          const peerList = el('div', { className: 'gt-tier-list', role: 'list' });
          for (let i = 0; i < de.sameDocPeers.length; i++) {
            const p = model.nodes[de.sameDocPeers[i].idx];
            if (p) peerList.appendChild(makeNodeRowButton(p, String(p.degree), () => setLens('focus', { anchorId: p.id })));
          }
          escCard.appendChild(peerList);
        }
        if (de.sameTypePeers && de.sameTypePeers.length) {
          escCard.appendChild(el('div', { className: 'gt-card-sub', text: tr('ws.graph.deadend_same_type') }));
          const typeList = el('div', { className: 'gt-tier-list', role: 'list' });
          for (let i = 0; i < de.sameTypePeers.length; i++) {
            const p = model.nodes[de.sameTypePeers[i].idx];
            if (p) typeList.appendChild(makeNodeRowButton(p, String(p.degree), () => setLens('focus', { anchorId: p.id })));
          }
          escCard.appendChild(typeList);
        }
        stack.appendChild(escCard);
      }

      panelEl.replaceChildren(stack);
    }

    function renderBridgePanel(panelEl) {
      const pd = sceneSpec && sceneSpec.panelData;
      const bi = pd && pd.bridgeInfo;
      const st = ensureState();
      const stack = el('div', { className: 'gt-panel-stack' });

      if (!bi || bi.empty) {
        stack.appendChild(el('p', { className: 'hint', text: tr('ws.graph.bridge_pick_prompt') }));
        panelEl.replaceChildren(stack);
        return;
      }

      const aNode = model.byId.get(bi.fromId);
      const bNode = model.byId.get(bi.toId);
      const headerCard = el('section', { className: 'gt-card' }, [
        el('div', { className: 'gt-card-head' }, [
          el('h3', { className: 'gt-card-title' }, [
            makeIcon('bridge'),
            el('span', { text: (aNode ? aNode.label : bi.fromId) + ' ↔ ' + (bNode ? bNode.label : bi.toId) }),
          ]),
        ]),
        el('div', { className: 'gt-card-actions' }, [
          el('button', {
            type: 'button',
            className: 'ws-btn ws-btn-sm',
            text: tr('ws.graph.bridge_swap'),
            onClick: () => openBridgePair(bi.toId, bi.fromId),
          }),
          el('button', {
            type: 'button',
            className: 'ws-btn ws-btn-sm ws-btn-accent',
            onClick: () => {
              const activePath = bi.paths && bi.paths[bi.activePathIdx];
              if (activePath && activePath.nodeIds) setTrailSequence(activePath.nodeIds);
              else setTrailSequence([bi.fromId, bi.toId]);
            },
          }, [makeIcon('trail'), el('span', { text: tr('ws.trail.send') })]),
        ]),
      ]);
      stack.appendChild(headerCard);

      if (bi.connected && bi.paths && bi.paths.length) {
        const tabs = el('div', { className: 'gt-bridge-tabs', role: 'tablist' });
        for (let i = 0; i < bi.paths.length; i++) {
          const p = bi.paths[i];
          const active = i === bi.activePathIdx;
          tabs.appendChild(el('button', {
            type: 'button',
            className: 'gt-bridge-tab' + (active ? ' active' : ''),
            role: 'tab',
            'aria-selected': active ? 'true' : 'false',
            text: tr('ws.graph.bridge_path_tab', { n: i + 1, hops: p.hops }),
            onClick: () => {
              st.activePathIdx = i;
              projectAndCommit({ preserveCamera: true, animate: false });
              renderBridgePanel(panelEl);
            },
          }));
        }
        const activeP = bi.paths[bi.activePathIdx] || bi.paths[0];
        const stepList = el('div', { className: 'gt-tier-list', role: 'list' });
        for (let k = 0; k < activeP.nodeIds.length; k++) {
          const nid = activeP.nodeIds[k];
          const n = model.byId.get(nid);
          const pred = k > 0 ? activeP.predicates[k - 1] : '';
          if (n) {
            stepList.appendChild(makeNodeRowButton(n, pred ? ('← ' + pred) : ('#' + (k + 1)), () => selectAndFocusNode(n.id)));
          }
        }
        stack.appendChild(el('section', { className: 'gt-card' }, [tabs, stepList]));
      } else {
        const discCard = el('section', { className: 'gt-deadend-card' }, [
          el('div', { className: 'gt-card-head' }, [
            el('h3', { className: 'gt-card-title', text: tr('ws.graph.bridge_disconnected') }),
          ]),
        ]);
        if (bi.sharedDocs && bi.sharedDocs.length) {
          discCard.appendChild(el('span', { className: 'gt-pill accent', text: tr('ws.graph.discovery_shared_docs', { count: bi.sharedDocs.length }) }));
        }
        if (bi.sharedMediators && bi.sharedMediators.length) {
          discCard.appendChild(el('div', { className: 'gt-card-sub', text: tr('ws.graph.bridge_shared_mediators') }));
          const mList = el('div', { className: 'gt-tier-list', role: 'list' });
          for (let i = 0; i < bi.sharedMediators.length; i++) {
            const m = model.nodes[bi.sharedMediators[i].idx];
            if (m) mList.appendChild(makeNodeRowButton(m, String(m.degree), () => setLens('focus', { anchorId: m.id })));
          }
          discCard.appendChild(mList);
        }
        const bAll = [].concat((bi.boundaryBridges && bi.boundaryBridges.from) || [], (bi.boundaryBridges && bi.boundaryBridges.to) || []);
        if (bAll.length) {
          discCard.appendChild(el('div', { className: 'gt-card-sub', text: tr('ws.graph.bridge_boundary') }));
          const bList = el('div', { className: 'gt-tier-list', role: 'list' });
          for (let i = 0; i < bAll.length; i++) {
            const bn = model.nodes[bAll[i].idx];
            if (bn) bList.appendChild(makeNodeRowButton(bn, String(bn.degree), () => setLens('focus', { anchorId: bn.id })));
          }
          discCard.appendChild(bList);
        }
        stack.appendChild(discCard);
      }

      panelEl.replaceChildren(stack);
    }

    function renderContradictionPanel(panelEl) {
      const pd = sceneSpec && sceneSpec.panelData;
      const ci = pd && pd.contradictionInfo;
      const st = ensureState();
      const stack = el('div', { className: 'gt-panel-stack' });

      const head = el('div', { className: 'gt-card-head' }, [
        el('h3', { className: 'gt-card-title' }, [makeIcon('tension'), el('span', { text: tr('ws.graph.contradiction_title') })]),
        st.activeContradictionGroupId ? el('button', {
          type: 'button',
          className: 'ws-btn ws-btn-sm',
          text: tr('ws.graph.contradiction_all'),
          onClick: () => {
            st.activeContradictionGroupId = null;
            projectAndCommit({ animate: true });
            renderContradictionPanel(panelEl);
          },
        }) : null,
      ]);
      stack.appendChild(head);

      if (!ci || ci.empty || !ci.groups || !ci.groups.length) {
        stack.appendChild(el('p', { className: 'hint', text: tr('ws.graph.contradiction_empty') }));
        panelEl.replaceChildren(stack);
        return;
      }

      if (ci.totalGroups > ci.groups.length && !st.activeContradictionGroupId) {
        stack.appendChild(el('div', { className: 'gt-card-sub', text: ci.groups.length + ' / ' + ci.totalGroups }));
      }

      for (let gi = 0; gi < ci.groups.length; gi++) {
        const grp = ci.groups[gi];
        const firstA = Array.isArray(grp.assertions) && grp.assertions[0] ? grp.assertions[0] : null;
        const grpTitle = (firstA && firstA.fromLabel && firstA.toLabel)
          ? (firstA.fromLabel + ' \u2194 ' + firstA.toLabel)
          : tr('ws.graph.contradiction_title');
        const isolateGroup = () => {
          st.activeContradictionGroupId = grp.id;
          projectAndCommit({ animate: true, preserveCamera: false });
          renderContradictionPanel(panelEl);
        };
        const card = el('section', { className: 'gt-tension-card', dataset: { contradictionGroup: grp.id } }, [
          el('div', { className: 'gt-card-head' }, [
            el('strong', { text: grpTitle, style: { cursor: 'pointer' }, onClick: isolateGroup }),
            el('span', { className: 'gt-pill tension', text: tr('ws.graph.contradiction_assertions', { count: grp.assertions.length }) }),
          ]),
        ]);
        for (let ai = 0; ai < grp.assertions.length; ai++) {
          const a = grp.assertions[ai];
          card.appendChild(el('div', { className: 'gt-assertion-row' }, [
            el('strong', { text: a.fromLabel }),
            el('span', { text: '→ ' + (a.predicate || '') + ' →' }),
            el('strong', { text: a.toLabel }),
            a.validFrom || a.validTo ? el('span', { className: 'gt-pill', text: '[' + (a.validFrom || '−∞') + ', ' + (a.validTo || '+∞') + ')' }) : null,
          ]));
        }
        card.appendChild(el('div', { className: 'gt-card-actions' }, [
          !st.activeContradictionGroupId ? el('button', {
            type: 'button',
            className: 'ws-btn ws-btn-sm',
            text: tr('ws.graph.open_contradictions'),
            onClick: isolateGroup,
          }) : null,
          el('button', {
            type: 'button',
            className: 'ws-btn ws-btn-sm ws-btn-accent',
            onClick: () => setTrailSequence(grp.nodeIds),
          }, [makeIcon('trail'), el('span', { text: tr('ws.trail.send') })]),
          grp.nodeIds && grp.nodeIds[0] ? el('button', {
            type: 'button',
            className: 'ws-btn ws-btn-sm',
            text: tr('ws.graph.open_focus'),
            onClick: () => setLens('focus', { anchorId: grp.nodeIds[0] }),
          }) : null,
        ]));
        stack.appendChild(card);
      }

      panelEl.replaceChildren(stack);
    }

    function renderDiscoveryPanel(panelEl) {
      const pd = sceneSpec && sceneSpec.panelData;
      const di = pd && pd.discoveryInfo;
      const st = ensureState();
      const stack = el('div', { className: 'gt-panel-stack' });

      const scopeSelect = el('select', {
        className: 'ingest-theme-select',
        'aria-label': tr('ws.graph.units_title'),
        onChange: (ev) => {
          const v = ev.target.value;
          st.discoveryScopeUnitId = v === '' ? null : Number(v);
          projectAndCommit({ animate: true });
          renderDiscoveryPanel(panelEl);
        },
      });
      scopeSelect.appendChild(el('option', { value: '', text: tr('ws.graph.discovery_scope_all') }));
      const macroUnits = (intel && Array.isArray(intel.units)) ? intel.units.filter(u => u.isMacro) : [];
      for (let i = 0; i < macroUnits.length; i++) {
        const u = macroUnits[i];
        const opt = el('option', { value: String(u.id), text: u.label + ' (' + u.size + ')' });
        if (st.discoveryScopeUnitId === u.id) opt.selected = true;
        scopeSelect.appendChild(opt);
      }

      stack.appendChild(el('div', { className: 'gt-card-head' }, [
        el('h3', { className: 'gt-card-title' }, [makeIcon('discovery'), el('span', { text: tr('ws.graph.discovery_title') })]),
      ]));
      if (macroUnits.length > 1) stack.appendChild(scopeSelect);

      if (!di || di.empty || !di.candidates || !di.candidates.length) {
        stack.appendChild(el('p', { className: 'hint', text: tr('ws.graph.discovery_empty') }));
        panelEl.replaceChildren(stack);
        return;
      }

      for (let k = 0; k < di.candidates.length; k++) {
        const c = di.candidates[k];
        const medNames = (c.mediators || []).slice(0, 3).map(idx => (model.nodes[idx] && model.nodes[idx].label) || '').filter(Boolean);
        const pills = el('div', { className: 'gt-card-actions' });
        if (c.sharedDocCount >= 2) pills.appendChild(el('span', { className: 'gt-pill accent', text: tr('ws.graph.discovery_shared_docs', { count: c.sharedDocCount }) }));
        if (c.hasCosineBonus && Number.isFinite(c.cosine)) pills.appendChild(el('span', { className: 'gt-pill', text: tr('ws.graph.discovery_cosine', { score: c.cosine.toFixed(2) }) }));

        const card = el('section', { className: 'gt-discovery-card' }, [
          el('strong', { text: c.fromLabel + ' ↔ ' + c.toLabel }),
          medNames.length ? el('span', { className: 'gt-card-sub', text: tr('ws.graph.discovery_via', { names: medNames.join(', ') }) }) : null,
          pills.childNodes.length ? pills : null,
          el('div', { className: 'gt-card-actions' }, [
            el('button', {
              type: 'button',
              className: 'ws-btn ws-btn-sm',
              text: tr('ws.graph.discovery_explore_bridge'),
              onClick: () => openBridgePair(c.fromId, c.toId),
            }),
            el('button', {
              type: 'button',
              className: 'ws-btn ws-btn-sm ws-btn-accent',
              onClick: () => {
                const seq = [c.fromId];
                if (c.mediators && c.mediators.length && model.nodes[c.mediators[0]]) seq.push(model.nodes[c.mediators[0]].id);
                seq.push(c.toId);
                setTrailSequence(seq);
              },
            }, [makeIcon('trail'), el('span', { text: tr('ws.trail.send') })]),
          ]),
        ]);
        stack.appendChild(card);
      }

      panelEl.replaceChildren(stack);
    }

    // --- 3-Tier Connection Guide + Contradiction Badge + Trail Evidence Prioritization (for Selected Node) ---
    function renderNodeGuideInto(hostEl, detail) {
      if (!hostEl || !detail || !detail.id || !model || !intel) return;
      const idx = model.indexOf.get(String(detail.id));
      if (idx == null || idx >= model.primaryCount) return;

      const existing = hostEl.querySelector('.gt-node-guide-root');
      if (existing) existing.remove();

      const root = el('div', { className: 'gt-node-guide-root gt-panel-stack' });
      const node = model.nodes[idx];
      const st = ensureState();
      const inTrail = st.trail.some(step => step.id === node.id);

      // Contextual action strip (duplicate add-to-queue button removed; single toggle lives in entity header)
      root.appendChild(el('div', { className: 'gt-card-actions' }, [
        el('button', {
          type: 'button',
          className: 'ws-btn ws-btn-sm',
          onClick: () => {
            setLens('focus', { anchorId: node.id });
            if (typeof global.openEntityDock === 'function') global.openEntityDock({ dockView: 'graph' });
          },
        }, [makeIcon('target'), el('span', { text: tr('ws.graph.open_focus') })]),
        el('button', {
          type: 'button',
          className: 'ws-btn ws-btn-sm',
          onClick: () => startBridgeFrom(node.id),
        }, [makeIcon('bridge'), el('span', { text: tr('ws.graph.open_bridge') })]),
      ]));

      // Contradiction group badge if present
      if (node.hasContradiction && node.contradictionGroupIds && node.contradictionGroupIds.length) {
        root.appendChild(el('div', { className: 'gt-tension-card' }, [
          el('div', { className: 'gt-card-head' }, [
            el('span', { className: 'gt-pill tension', text: tr('ws.graph.contradiction_badge', { count: node.contradictionGroupIds.length }) }),
            el('button', {
              type: 'button',
              className: 'ws-btn ws-btn-sm',
              text: tr('ws.graph.open_contradictions'),
              onClick: () => {
                st.activeContradictionGroupId = node.contradictionGroupIds[0];
                setLens('contradiction');
              },
            }),
          ]),
        ]));
      }

      // Compute 3-tier connections
      const myUnit = intel.nodeToUnit ? intel.nodeToUnit[idx] : -1;
      const { start, neighbors } = model.csrAdj;
      const pairStats = intel.strength && intel.strength.pairStats;
      const sameUnit = [];
      const crossUnit = [];

      for (let k = start[idx]; k < start[idx + 1]; k++) {
        const nbIdx = neighbors[k];
        const nbNode = model.nodes[nbIdx];
        if (!nbNode) continue;
        const pk = idx < nbIdx ? (idx + ':' + nbIdx) : (nbIdx + ':' + idx);
        const stat = pairStats ? pairStats.get(pk) : null;
        const conn = findConnectingEdge(node.id, nbNode.id);
        const entry = { node: nbNode, weight: stat ? stat.weight : 1, predicate: conn ? conn.label : '' };
        const nbUnit = intel.nodeToUnit ? intel.nodeToUnit[nbIdx] : -1;
        if (myUnit >= 0 && nbUnit === myUnit) sameUnit.push(entry);
        else crossUnit.push(entry);
      }
      sameUnit.sort((a, b) => b.weight - a.weight);
      crossUnit.sort((a, b) => b.weight - a.weight);

      const twoHop = CG().Intelligence && CG().Intelligence.computeTwoHopCandidates
        ? CG().Intelligence.computeTwoHopCandidates(model, intel, idx, st.similarityData, 5)
        : [];

      const buildTier = (titleKey, items, renderItemFn) => {
        if (!items.length) return null;
        const list = el('div', { className: 'gt-tier-list', role: 'list' });
        for (let i = 0; i < items.length; i++) list.appendChild(renderItemFn(items[i]));
        return el('section', { className: 'gt-tier-section' }, [
          el('div', { className: 'gt-tier-head' }, [
            el('span', { text: tr(titleKey) }),
            el('span', { text: String(items.length) }),
          ]),
          list,
        ]);
      };

      const t1 = buildTier('ws.graph.tier_same_unit', sameUnit.slice(0, 6), item =>
        makeNodeRowButton(item.node, item.predicate || String(item.node.degree), () => selectAndFocusNode(item.node.id))
      );
      if (t1) root.appendChild(t1);

      const t2 = buildTier('ws.graph.tier_cross_unit', crossUnit.slice(0, 6), item =>
        makeNodeRowButton(item.node, item.predicate || String(item.node.degree), () => openBridgePair(node.id, item.node.id))
      );
      if (t2) root.appendChild(t2);

      const t3 = buildTier('ws.graph.tier_two_hop', twoHop, cand => {
        const targetNode = model.nodes[cand.targetIdx];
        const meta = cand.sharedDocCount >= 2 ? tr('ws.graph.discovery_shared_docs', { count: cand.sharedDocCount }) : (cand.mediators.length + ' via');
        return makeNodeRowButton(targetNode, meta, () => openBridgePair(node.id, targetNode.id));
      });
      if (t3) root.appendChild(t3);

      // Prioritize Trail-shared Evidence Docs in #srclist if present
      const trailDocCounts = getSharedTrailDocSet();
      if (trailDocCounts.size > 0) {
        const srcListEl = hostEl.querySelector('#srclist');
        if (srcListEl) {
          const rows = Array.from(srcListEl.children);
          rows.forEach(row => {
            const docId = row.dataset && (row.dataset.docId || row.dataset.id);
            if (docId && (trailDocCounts.get(docId) || 0) >= 2 && !row.querySelector('.gt-trail-doc-badge')) {
              row.prepend(el('span', { className: 'gt-pill accent gt-trail-doc-badge', text: tr('ws.graph.trail_shared_badge') }));
            }
          });
        }
      }

      // Mount right after .nodehead if present, otherwise append
      const anchorEl = hostEl.querySelector('.nodehead');
      if (anchorEl && anchorEl.parentNode === hostEl) {
        anchorEl.insertAdjacentElement('afterend', root);
      } else {
        hostEl.appendChild(root);
      }
    }

    // --- Home Insights & Home Minimap (using ClaireGraph.Layout, zero Simulation) ---
    function getInsightLists() {
      if (!model || !model.primaryCount) return null;
      const realNodes = model.nodes.slice(0, model.primaryCount);
      const byLabel = (a, b) => String(a.label || a.id || '').localeCompare(String(b.label || b.id || ''));
      const hubs = realNodes.slice().sort((a, b) => ((b.degree || 0) - (a.degree || 0)) || byLabel(a, b)).slice(0, 5);
      const bridges = realNodes
        .filter(n => (n.sources || []).length > 0)
        .sort((a, b) => (((b.sources || []).length) - ((a.sources || []).length)) || ((b.degree || 0) - (a.degree || 0)) || byLabel(a, b))
        .slice(0, 5);
      const cutoff = (Date.now() / 1000) - 7 * 86400;
      const recent = realNodes
        .filter(n => Number(n.createdAt || 0) >= cutoff)
        .sort((a, b) => (Number(b.createdAt || 0) - Number(a.createdAt || 0)) || ((b.degree || 0) - (a.degree || 0)) || byLabel(a, b))
        .slice(0, 5);
      return { hubs, bridges, recent };
    }

    function stopHomeMiniMapLoop() {
      if (homeMiniRafId != null) {
        global.cancelAnimationFrame(homeMiniRafId);
        homeMiniRafId = null;
      }
    }

    function setHomeMiniMapHover(id) {
      const next = id == null ? null : String(id);
      if (homeMiniHoverId === next) return;
      homeMiniHoverId = next;
      if (homeMiniWrapEl && homeMiniCanvasEl && homeMiniCanvasEl.isConnected) {
        paintHomeMiniMapFrame(homeMiniWrapEl, homeMiniCanvasEl, global.performance ? global.performance.now() : Date.now());
      }
    }

    function paintHomeMiniMapFrame(wrap, canvas, ts) {
      if (!wrap || !canvas || !miniCoords || !miniCoords.points.length) return;
      const w = Math.max(120, wrap.clientWidth || 220);
      const h = Math.max(120, wrap.clientHeight || 220);
      const dpr = Math.min(2, global.devicePixelRatio || 1);
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      const ctx = canvas.getContext('2d');
      if (!ctx) return;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      const pts = miniCoords.points;
      const pad = 18;
      const hintEl = global.document.getElementById('home-minimap-hint');
      const reserve = hintEl ? Math.min(h / 2, hintEl.offsetHeight + 12) : 0;
      const drawH = Math.max(80, h - reserve);
      const spanX = miniCoords.spanX;
      const spanY = miniCoords.spanY;
      const scale = Math.min((w - pad * 2) / spanX, (drawH - pad * 2) / spanY);
      const ox = (w - spanX * scale) / 2 - miniCoords.minX * scale;
      const oy = (drawH - spanY * scale) / 2 - miniCoords.minY * scale;

      const dark = global.document.documentElement.getAttribute('data-theme') === 'dark';
      const tokens = readCssTokens();
      const count = pts.length;
      const unit = Math.max(0.75, Math.min(2.4, Math.sqrt((w * drawH) / (count * 26))));
      const hovered = homeMiniHoverId || (viewState && viewState.hoverId) || null;
      const selId = viewState && viewState.selectedNodeId;
      const activeFocusId = hovered || selId || null;
      const activeFocusIdx = activeFocusId != null && miniCoords.idxById.has(activeFocusId) ? miniCoords.idxById.get(activeFocusId) : -1;
      const neighborSet = activeFocusIdx >= 0 ? new Set() : null;
      if (neighborSet) {
        neighborSet.add(activeFocusIdx);
        for (let k = 0; k < miniCoords.ea.length; k++) {
          const ai = miniCoords.ea[k];
          const bi = miniCoords.eb[k];
          if (ai === activeFocusIdx) neighborSet.add(bi);
          else if (bi === activeFocusIdx) neighborSet.add(ai);
        }
      }

      // Draw faint background edges in one batched stroke for large graphs
      const bgAlpha = activeFocusIdx >= 0 ? 0.08 : Math.max(0.06, Math.min(0.22, 50 / Math.max(1, miniCoords.ea.length)));
      ctx.strokeStyle = dark ? ('rgba(139,148,158,' + bgAlpha + ')') : ('rgba(101,109,118,' + bgAlpha + ')');
      ctx.lineWidth = Math.max(0.45, Math.min(0.75, unit * 0.42));
      ctx.beginPath();
      for (let k = 0; k < miniCoords.ea.length; k++) {
        if (miniCoords.backboneSet.has(k)) continue;
        const pa = pts[miniCoords.ea[k]];
        const pb = pts[miniCoords.eb[k]];
        if (!pa || !pb) continue;
        ctx.moveTo(pa.x * scale + ox, pa.y * scale + oy);
        ctx.lineTo(pb.x * scale + ox, pb.y * scale + oy);
      }
      ctx.stroke();

      // Draw Option C endpoint-colored gradient backbone edges + flowing particles
      const reduced = isReducedMotion();
      const tFlow = reduced ? 0 : (ts * 0.00018);
      const drawEdges = miniCoords.backboneEdges;
      let particleCount = 0;
      for (let i = 0; i < drawEdges.length; i++) {
        const edgeIdx = drawEdges[i];
        const ai = miniCoords.ea[edgeIdx];
        const bi = miniCoords.eb[edgeIdx];
        const pa = pts[ai];
        const pb = pts[bi];
        if (!pa || !pb) continue;
        const ax = pa.x * scale + ox;
        const ay = pa.y * scale + oy;
        const bx = pb.x * scale + ox;
        const by = pb.y * scale + oy;
        const isHot = activeFocusIdx >= 0 && (ai === activeFocusIdx || bi === activeFocusIdx);
        const isDim = activeFocusIdx >= 0 && !isHot;
        const ca = colorForGroup(pa.group);
        const cb = colorForGroup(pb.group);
        const grad = ctx.createLinearGradient(ax, ay, bx, by);
        grad.addColorStop(0, ca);
        grad.addColorStop(1, cb);
        ctx.beginPath();
        ctx.moveTo(ax, ay);
        ctx.lineTo(bx, by);
        ctx.strokeStyle = grad;
        ctx.lineWidth = isHot ? 1.55 : 0.9;
        ctx.globalAlpha = isDim ? 0.12 : (isHot ? 0.92 : (dark ? 0.56 : 0.44));
        ctx.stroke();

        if (!reduced && !isDim && (particleCount < 18 || isHot)) {
          particleCount++;
          const p = (tFlow + i * 0.17) % 1;
          const fx = ax + (bx - ax) * p;
          const fy = ay + (by - ay) * p;
          ctx.beginPath();
          ctx.arc(fx, fy, isHot ? 2.1 : 1.45, 0, Math.PI * 2);
          ctx.fillStyle = p < 0.5 ? ca : cb;
          ctx.globalAlpha = isHot ? 0.95 : 0.72;
          ctx.fill();
        }
      }

      // Draw hovered node incident edges if not already in backbone
      if (activeFocusIdx >= 0) {
        for (let k = 0; k < miniCoords.ea.length; k++) {
          if (miniCoords.backboneSet.has(k)) continue;
          const ai = miniCoords.ea[k];
          const bi = miniCoords.eb[k];
          if (ai !== activeFocusIdx && bi !== activeFocusIdx) continue;
          const pa = pts[ai];
          const pb = pts[bi];
          if (!pa || !pb) continue;
          const ax = pa.x * scale + ox;
          const ay = pa.y * scale + oy;
          const bx = pb.x * scale + ox;
          const by = pb.y * scale + oy;
          const ca = colorForGroup(pa.group);
          const cb = colorForGroup(pb.group);
          const grad = ctx.createLinearGradient(ax, ay, bx, by);
          grad.addColorStop(0, ca);
          grad.addColorStop(1, cb);
          ctx.beginPath();
          ctx.moveTo(ax, ay);
          ctx.lineTo(bx, by);
          ctx.strokeStyle = grad;
          ctx.lineWidth = 1.4;
          ctx.globalAlpha = 0.85;
          ctx.stroke();
        }
      }

      // Draw nodes: SHAPE_SQUARE hubs (rounded rect), SHAPE_CIRCLE satellites
      const accent = tokens.accent;
      for (let i = 0; i < miniCoords.order.length; i++) {
        const p = miniCoords.order[i];
        const cx = p.x * scale + ox;
        const cy = p.y * scale + oy;
        const isHot = activeFocusIdx >= 0 && p.idx === activeFocusIdx;
        const isDim = neighborSet && !neighborSet.has(p.idx);
        const col = colorForGroup(p.group);
        const baseRad = p.isHub
          ? Math.max(4.5, Math.min(7.2, unit * (1.7 + Math.sqrt(p.degree) * 0.25)))
          : Math.max(2.0, Math.min(4.8, unit * (0.95 + Math.sqrt(p.degree) * 0.18)));
        const r = isHot ? baseRad + 2.0 : baseRad;
        ctx.globalAlpha = isDim ? 0.16 : (count > 600 && !p.isHub && p.degree <= 1 ? 0.58 : 1);
        ctx.fillStyle = col;
        if (p.isHub) {
          const cr = r * 0.34;
          ctx.beginPath();
          if (typeof ctx.roundRect === 'function') {
            ctx.roundRect(cx - r, cy - r, r * 2, r * 2, cr);
          } else {
            ctx.rect(cx - r, cy - r, r * 2, r * 2);
          }
          ctx.fill();
        } else {
          ctx.beginPath();
          ctx.arc(cx, cy, r, 0, Math.PI * 2);
          ctx.fill();
        }
        if (isHot || (selId && p.id === selId)) {
          ctx.beginPath();
          ctx.arc(cx, cy, r + 3.5, 0, Math.PI * 2);
          ctx.strokeStyle = isHot ? col : accent;
          ctx.lineWidth = 1.6;
          ctx.globalAlpha = 0.9;
          ctx.stroke();
        }
      }

      // Draw crisp single-line label halos for top hubs and hovered node
      ctx.globalAlpha = 1;
      ctx.font = '600 10.5px -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans KR", sans-serif';
      ctx.textBaseline = 'middle';
      const halo = tokens.bg || (dark ? '#0d1117' : '#ffffff');
      const fg = tokens.nodeFont || tokens.fg || (dark ? '#e6edf3' : '#1f2328');
      const labelIds = miniCoords.topHubIds;
      for (let i = 0; i < labelIds.length; i++) {
        const idx = labelIds[i];
        const p = pts[idx];
        if (!p || !p.label) continue;
        if (neighborSet && !neighborSet.has(idx) && idx !== activeFocusIdx) continue;
        const cx = p.x * scale + ox;
        const cy = p.y * scale + oy;
        const tx = Math.min(w - 72, cx + 10);
        ctx.lineWidth = 3;
        ctx.strokeStyle = halo;
        ctx.strokeText(p.label, tx, cy);
        ctx.fillStyle = fg;
        ctx.fillText(p.label, tx, cy);
      }
      if (activeFocusIdx >= 0 && !labelIds.includes(activeFocusIdx)) {
        const p = pts[activeFocusIdx];
        if (p && p.label) {
          const cx = p.x * scale + ox;
          const cy = p.y * scale + oy;
          const tx = Math.min(w - 72, cx + 10);
          ctx.lineWidth = 3;
          ctx.strokeStyle = halo;
          ctx.strokeText(p.label, tx, cy);
          ctx.fillStyle = fg;
          ctx.fillText(p.label, tx, cy);
        }
      }
    }

    function drawHomeMiniMap(wrapEl, canvasEl, opts) {
      const wrap = wrapEl || global.document.getElementById('home-minimap');
      const canvas = canvasEl || global.document.getElementById('home-minimap-canvas');
      if (!wrap || !canvas || !model || !model.primaryCount) {
        stopHomeMiniMapLoop();
        return;
      }
      homeMiniWrapEl = wrap;
      homeMiniCanvasEl = canvas;
      homeMiniLastOpts = opts || homeMiniLastOpts;

      const n = model.primaryCount;
      const key = String((opts && opts.themeKey) || '0') + ':' + n + ':' + model.edges.length + ':' + (intel && intel.source ? intel.source : 'c');
      if (miniCacheKey !== key || !miniCoords) {
        let hx = layout && layout.homeX;
        let hy = layout && layout.homeY;
        if ((!hx || hx.length < n) && CG().Layout && typeof CG().Layout.computeAtlasHomeLayout === 'function') {
          const atlas = CG().Layout.computeAtlasHomeLayout(model, intel);
          hx = atlas.homeX;
          hy = atlas.homeY;
        }
        if (!hx || hx.length < n) return;
        const points = new Array(n);
        const idxById = new Map();
        let minX = Infinity;
        let maxX = -Infinity;
        let minY = Infinity;
        let maxY = -Infinity;
        for (let i = 0; i < n; i++) {
          const nd = model.nodes[i];
          const px = Number.isFinite(hx[i]) ? hx[i] : 0;
          const py = Number.isFinite(hy[i]) ? hy[i] : 0;
          if (px < minX) minX = px;
          if (px > maxX) maxX = px;
          if (py < minY) minY = py;
          if (py > maxY) maxY = py;
          idxById.set(String(nd.id), i);
          points[i] = {
            idx: i,
            id: String(nd.id),
            label: nd.label || '',
            group: nd.group,
            degree: nd.degree || 0,
            x: px,
            y: py,
            isHub: false,
          };
        }
        const byDegDesc = points.slice().sort((a, b) => (b.degree - a.degree) || a.id.localeCompare(b.id));
        const hubLimit = Math.min(Math.max(3, Math.ceil(n * 0.08)), 8);
        const topHubIds = [];
        for (let i = 0; i < Math.min(hubLimit, byDegDesc.length); i++) {
          if (byDegDesc[i].degree > 0 || i < 3) {
            byDegDesc[i].isHub = true;
            if (i < 4) topHubIds.push(byDegDesc[i].idx);
          }
        }
        const ea = [];
        const eb = [];
        const scored = [];
        for (let k = 0; k < model.edges.length; k++) {
          const e = model.edges[k];
          if (e.isBridge || e.isRemoteEdge || e.fromIdx >= n || e.toIdx >= n) continue;
          const idx = ea.length;
          ea.push(e.fromIdx);
          eb.push(e.toIdx);
          const score = (points[e.fromIdx].degree || 0) + (points[e.toIdx].degree || 0);
          scored.push({ idx, score });
        }
        scored.sort((a, b) => b.score - a.score);
        const maxBackbone = Math.min(90, scored.length);
        const backboneEdges = new Array(maxBackbone);
        const backboneSet = new Set();
        for (let i = 0; i < maxBackbone; i++) {
          backboneEdges[i] = scored[i].idx;
          backboneSet.add(scored[i].idx);
        }
        const order = points.slice().sort((a, b) => (a.isHub ? 1 : 0) - (b.isHub ? 1 : 0) || (a.degree - b.degree));
        miniCoords = {
          points,
          idxById,
          ea,
          eb,
          backboneEdges,
          backboneSet,
          order,
          topHubIds,
          minX,
          maxX,
          minY,
          maxY,
          spanX: Math.max(1e-3, maxX - minX),
          spanY: Math.max(1e-3, maxY - minY),
        };
        miniCacheKey = key;
      }

      paintHomeMiniMapFrame(wrap, canvas, global.performance ? global.performance.now() : Date.now());
      stopHomeMiniMapLoop();
      if (!isReducedMotion() && global.document.body && global.document.body.dataset.centerView === 'home') {
        const tick = (ts) => {
          if (!homeMiniCanvasEl || !homeMiniCanvasEl.isConnected || !global.document.body || global.document.body.dataset.centerView !== 'home') {
            homeMiniRafId = null;
            return;
          }
          if (homeMiniWrapEl.clientWidth > 20 && homeMiniWrapEl.clientHeight > 20) {
            paintHomeMiniMapFrame(homeMiniWrapEl, homeMiniCanvasEl, ts);
          }
          homeMiniRafId = global.requestAnimationFrame(tick);
        };
        homeMiniRafId = global.requestAnimationFrame(tick);
      }
    }

    // --- Engine Event Binding ---
    function bindEngineEvents(eng) {
      eng.on('stabilized', () => {
        stabilized = true;
        if (!eng.camAnim) rememberCamera();
      });

      eng.on('animationFinished', () => {
        if (!eng.camAnim) rememberCamera();
      });

      eng.on('dragStart', () => {
        clearTimeout(hoverPopTimer);
        if (typeof hooks.onHideNodePop === 'function') hooks.onHideNodePop();
      });

      eng.on('dragEnd', () => {
        rememberCamera();
      });

      eng.on('zoom', () => {
        clearTimeout(hoverPopTimer);
        if (typeof hooks.onHideNodePop === 'function') hooks.onHideNodePop();
        rememberCamera();
        const nextTier = CG().ViewModel && CG().ViewModel.resolveLodTier ? CG().ViewModel.resolveLodTier(eng.getScale()) : null;
        if (nextTier && sceneSpec && nextTier !== sceneSpec.lodTier) {
          projectAndCommit({ preserveCamera: true, animate: false });
        }
      });

      eng.on('nodeShiftClick', payload => {
        if (!payload || !payload.entityId) return;
        if (typeof hooks.onHideNodePop === 'function') hooks.onHideNodePop();
        addToTrail(payload.entityId);
      });

      eng.on('nodeClick', payload => {
        if (!payload || !payload.entityId) return;
        const id = payload.entityId;
        const ev = payload.event && payload.event.srcEvent;
        if (ev && (ev.ctrlKey || ev.metaKey)) {
          if (typeof hooks.onHideNodePop === 'function') hooks.onHideNodePop();
          toggleTrail(id);
          return;
        }
        const st = ensureState();
        const nodeObj = model && model.byId.get(id);
        const sceneNode = (sceneSpec && Array.isArray(sceneSpec.nodes) && model && model.indexOf.has(id))
          ? sceneSpec.nodes[model.indexOf.get(id)]
          : null;
        if (st.lens === 'map' && st.mapViewMode === 'meta' && sceneNode && sceneNode.isSupernodeAnchor && sceneNode.supernodeUnitId != null) {
          if (typeof hooks.onHideNodePop === 'function') hooks.onHideNodePop();
          expandUnitLocal(sceneNode.supernodeUnitId);
          return;
        }
        if (nodeObj && nodeObj.isRemote) {
          if (typeof hooks.onHideNodePop === 'function') hooks.onHideNodePop();
          st.selectedNodeId = id;
          if (typeof hooks.onCrossLayerSelect === 'function') {
            const bList = (nodeObj.bridgeIndices || []).map(bi => model.bridges[bi]).filter(Boolean);
            hooks.onCrossLayerSelect({ node: nodeObj, bridges: bList });
          }
          return;
        }

        if (bridgePickAwaitingSecond && st.lens === 'bridge' && st.bridgeSourceId && st.bridgeSourceId !== id) {
          bridgePickAwaitingSecond = false;
          showNotice('');
          openBridgePair(st.bridgeSourceId, id);
          return;
        }

        if (st.lens === 'focus' && id !== st.focusAnchorId) {
          setLens('focus', { anchorId: id });
          return;
        }

        const isMob = isMobileOrCompact();
        let px = null;
        let py = null;
        if (ev && ev.clientX != null && ev.clientY != null) {
          px = ev.clientX;
          py = ev.clientY;
        } else if (payload.pointer && payload.pointer.DOM) {
          const netEl = global.document.getElementById('net');
          const rect = netEl ? netEl.getBoundingClientRect() : { left: 0, top: 0 };
          px = payload.pointer.DOM.x + rect.left;
          py = payload.pointer.DOM.y + rect.top;
        }
        if (typeof hooks.onNodeSelect === 'function') {
          hooks.onNodeSelect(id, { mobileTap: isMob, x: px, y: py, openDetail: !isMob });
        } else {
          setSelectedNode(id);
        }
      });

      eng.on('edgeClick', payload => {
        if (!payload || !payload.edgeId || !model) return;
        const edgeIdStr = String(payload.edgeId);
        if (edgeIdStr.startsWith('umeta:') && intel && Array.isArray(intel.unitMetaBridges)) {
          const mb = intel.unitMetaBridges.find(x => x.id === edgeIdStr);
          if (mb && mb.topPair) {
            openBridgePair(mb.topPair.uId, mb.topPair.vId);
            return;
          }
        }
        const eObj = model.edgeById.get(payload.edgeId);
        if (!eObj) return;
        if (eObj.isBridge) {
          const bMeta = model.bridges.find(b => b.id === eObj.id) || eObj.bridgeMeta;
          if (bMeta && typeof hooks.onCrossLayerSelect === 'function') {
            hooks.onCrossLayerSelect({ bridge: bMeta });
          }
          return;
        }
        if (!eObj.isRemoteEdge && typeof hooks.onEdgeSelect === 'function') {
          hooks.onEdgeSelect(eObj);
        }
      });

      eng.on('unitClick', payload => {
        if (payload && payload.unitId != null) {
          const st = ensureState();
          if (st.lens === 'map' && st.mapViewMode === 'meta') {
            const uid = Number(payload.unitId);
            const isExpandedHull = payload.contourKind === 'unit_hull' || (Array.isArray(st.expandedUnitIds) && st.expandedUnitIds.includes(uid));
            if (isExpandedHull) {
              focusUnit(uid);
            } else {
              expandUnitLocal(uid);
            }
          } else {
            focusUnit(payload.unitId);
          }
        }
      });

      eng.on('nodeDblClick', payload => {
        if (!payload || !payload.entityId) return;
        setLens('focus', { anchorId: payload.entityId });
      });

      eng.on('unitDblClick', payload => {
        if (!payload || payload.unitId == null || !intel || !intel.unitById) return;
        const unit = intel.unitById.get(payload.unitId);
        if (unit && unit.anchorEntityId) {
          setLens('focus', { anchorId: unit.anchorEntityId });
        }
      });

      eng.on('canvasClick', () => {
        if (typeof hooks.onHideNodePop === 'function') hooks.onHideNodePop();
        if (typeof hooks.onNodeDeselect === 'function') {
          hooks.onNodeDeselect();
        } else {
          setSelectedNode(null);
          renderOverviewPanel();
        }
      });

      eng.on('hover', payload => {
        if (isMobileOrCompact()) return;
        const id = payload && payload.entityId;
        clearTimeout(hoverPopTimer);
        if (!id) return;
        hoverPopTimer = setTimeout(() => {
          if (typeof hooks.onShowNodePop === 'function') hooks.onShowNodePop(id);
        }, 900);
      });

      eng.on('blur', () => {
        if (isMobileOrCompact()) return;
        clearTimeout(hoverPopTimer);
        if (typeof hooks.onHideNodePop === 'function') hooks.onHideNodePop();
      });

      eng.on('hold', () => {
        clearTimeout(hoverPopTimer);
        if (typeof hooks.onHideNodePop === 'function') hooks.onHideNodePop();
      });
    }

    // --- Core Load & Reload Lifecycle ---
    function hydrateModelAndIntel(rawGraph, rawIntel, opts) {
      const g = CG();
      const cfg = opts || {};
      const st = ensureState();
      const curThemeObj = typeof hooks.getActiveThemeMeta === 'function' ? hooks.getActiveThemeMeta() : null;
      const modelOpts = {
        kbNumber: typeof hooks.currentKbNumber === 'function' ? hooks.currentKbNumber() : '',
        themeNumber: isThemeWorkspace() && typeof hooks.themeWorkspaceNumber === 'function' ? hooks.themeWorkspaceNumber() : '',
        primaryWorldview: (curThemeObj && !curThemeObj.is_personal && (curThemeObj.knowledge_type === 'real' || curThemeObj.knowledge_type === 'fictional')) ? curThemeObj.knowledge_type : null,
        primaryLayerLabel: (curThemeObj && curThemeObj.label) || tr('ws.graph.primary_layer'),
      };

      model = g.Model.normalizeGraphPayload(rawGraph, modelOpts);

      // Sync 2.5D auto-enable if user hasn't overridden
      if (elevationUserOverride === null) {
        elevationMode = Boolean(model.bridges.length > 0 && !isThemeWorkspace());
      }
      for (let i = 0; i < model.layers.length; i++) {
        const lk = model.layers[i].layerKey;
        if (!(lk in layerVisibility)) layerVisibility[lk] = true;
      }

      if (rawIntel && rawIntel.status === 'ready') {
        serverIntel = rawIntel;
        intelBuilding = false;
      } else {
        serverIntel = null;
        intelBuilding = Boolean(rawIntel && rawIntel.status === 'building');
      }

      intel = g.Intelligence.analyze(model, serverIntel);
      if (!layout) layout = new g.Layout.LayoutEngine();
      layout.setModel(model, intel);
      miniCacheKey = '';

      // Apply initial view policy on first load / full reset (preserving deep-link target!)
      if (cfg.applyInitialPolicy) {
        const deeplinkId = cfg.deeplinkNodeId || st.deeplinkExemptId || null;
        const policy = g.Intelligence.resolveInitialViewPolicy
          ? g.Intelligence.resolveInitialViewPolicy(model.surfaceKind, model, intel, {
              entityId: deeplinkId,
              isMobile: Boolean(hooks.isCompactOrMobile && hooks.isCompactOrMobile()),
            })
          : { minDeg: 0, strengthTier: model.primaryCount < 30 ? 'all' : 'balanced', deeplinkExemptId: deeplinkId };
        st.minDeg = policy.minDeg != null ? policy.minDeg : 0;
        st.strengthTier = policy.strengthTier || (model.primaryCount < 30 ? 'all' : 'balanced');
        st.mapViewMode = policy.mapViewMode || 'atlas';
        st.expandedUnitIds = [];
        st.fitExpandedUnitId = null;
        if (policy.deeplinkExemptId || deeplinkId) {
          st.deeplinkExemptId = String(policy.deeplinkExemptId || deeplinkId);
        }
        applyPendingUrlParams(deeplinkId);
      }

      if (!model.primaryCount) stabilized = true;
      return { model, intel };
    }

    function ensureEngineMounted() {
      const g = CG();
      const netEl = global.document.getElementById('net');
      if (!netEl || !g.Engine) return null;
      if (engine) return engine;
      const tokens = readCssTokens();
      engine = new g.Engine(netEl, {
        nodes: { size: 5, font: { color: tokens.nodeFont, size: 12 } },
        edges: { color: { color: tokens.edgeBase, highlight: tokens.accent, opacity: 0.45 }, font: { color: tokens.nodeFont, size: 11, strokeColor: tokens.bg } },
        interaction: { hover: true, multiselect: false, zoomView: true },
        renderer: {
          fitAvoid: ['#degctl', '#zoomctl', '#trailbar', '#layerstack'],
          elevationMode,
          layerVisibility: Object.assign({}, layerVisibility),
          layerFocus: layerFocusZ,
        },
      });
      bindEngineEvents(engine);
      if (!netEl.clientWidth || !netEl.clientHeight) stabilized = true;
      return engine;
    }

    function init(opts) {
      const cfg = opts || {};
      if (initialized && !cfg.force) {
        if (typeof cfg.onComplete === 'function') cfg.onComplete();
        return Promise.resolve({ model, intel, sceneSpec });
      }
      if (initPromise && !cfg.force) {
        return initPromise.then(res => {
          if (typeof cfg.onComplete === 'function') cfg.onComplete();
          return res;
        });
      }

      cancelIntelRetry();
      if (!pendingUrlParams) {
        pendingUrlParams = parseUrlParams(
          global.location && global.location.pathname,
          global.location && global.location.search
        );
      }
      ensureWorkspaceControls();

      const seq = ++loadSeq;
      initPromise = Promise.all([fetchGraphRaw(), fetchIntelRaw()])
        .then(([rawGraph, rawIntel]) => {
          if (seq !== loadSeq) return { model, intel, sceneSpec };
          hydrateModelAndIntel(rawGraph, rawIntel, { applyInitialPolicy: true, deeplinkNodeId: cfg.deeplinkNodeId });
          initialized = true;
          ensureEngineMounted();
          if (engine) engine.setModel(model);
          projectAndCommit({ animate: false, initialFit: true });
          if (rawIntel && rawIntel.status === 'building') {
            scheduleIntelRetry(seq, rawIntel.retry_after_ms);
          }
          ensureContradictionsLoaded(false);
          prefetchSimilarityForCurrentLens();
          if (typeof hooks.onGraphLoaded === 'function') hooks.onGraphLoaded(model, intel, sceneSpec);
          if (typeof cfg.onComplete === 'function') cfg.onComplete();
          return { model, intel, sceneSpec };
        })
        .catch(err => {
          if (global.console && global.console.warn) global.console.warn('ClaireWorkspaceGraph init error:', err);
          if (typeof cfg.onComplete === 'function') cfg.onComplete();
          throw err;
        })
        .finally(() => {
          initPromise = null;
        });
      return initPromise;
    }

    function reload(opts) {
      const cfg = opts || {};
      cancelIntelRetry();
      const seq = ++loadSeq;
      return Promise.all([fetchGraphRaw(), fetchIntelRaw()]).then(([rawGraph, rawIntel]) => {
        if (seq !== loadSeq) return { model, intel, sceneSpec };
        const resetCam = cfg.resetCamera !== false;
        hydrateModelAndIntel(rawGraph, rawIntel, { applyInitialPolicy: Boolean(cfg.resetPolicy) });
        const nextKbRef = String(currentKbApiRef() || '');
        if (contradictionsCache.kbKey !== nextKbRef) {
          contradictionsReqSeq++;
          contradictionsCache = { kbKey: null, loading: false, data: null, error: null, fetchedAt: 0 };
          updateAuditBadge();
        }
        initialized = true;
        ensureEngineMounted();
        if (engine) engine.setModel(model);
        projectAndCommit({ animate: false, preserveCamera: !resetCam, initialFit: resetCam });
        if (rawIntel && rawIntel.status === 'building') {
          scheduleIntelRetry(seq, rawIntel.retry_after_ms);
        }
        ensureContradictionsLoaded(true);
        prefetchSimilarityForCurrentLens();
        if (typeof hooks.onGraphLoaded === 'function') hooks.onGraphLoaded(model, intel, sceneSpec);
        return { model, intel, sceneSpec };
      });
    }

    function updateNodeLabel(entityId, newLabel) {
      if (!model || !entityId || !newLabel) return;
      const g = CG();
      if (g.Model && typeof g.Model.withUpdatedNodeLabel === 'function') {
        model = g.Model.withUpdatedNodeLabel(model, entityId, newLabel);
        if (engine) engine.setModel(model);
        projectAndCommit({ preserveCamera: true, animate: false });
      }
    }

    // --- Camera & Theme Utilities ---
    function rememberCamera() {
      if (!engine) return;
      const elNet = global.document.getElementById('net');
      if (!elNet || elNet.clientWidth <= 0 || elNet.clientHeight <= 0) return;
      lastCamera = { position: engine.getViewPosition(), scale: engine.getScale() };
    }

    function relayout(force) {
      if (!engine) return;
      const elNet = global.document.getElementById('net');
      if (!elNet) return;
      const r = elNet.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) return;
      const first = lastNetSize.w <= 0 || lastNetSize.h <= 0;
      if (!force && !first && Math.abs(r.width - lastNetSize.w) < 1 && Math.abs(r.height - lastNetSize.h) < 1) return;
      lastNetSize = { w: r.width, h: r.height };
      engine.setSize(r.width, r.height);
      engine.redraw();
    }

    function relayoutPreservingCamera() {
      if (!engine) return;
      if (engine.camAnim) {
        relayout(true);
        return;
      }
      const shouldAutoRefit = Boolean(!engine._userCameraOverride && engine._lastAutoFit);
      const hadPendingFit = Boolean(engine._pendingFit);
      const saved = lastCamera;
      relayout(true);
      if (saved && !hadPendingFit && !shouldAutoRefit) {
        engine.moveTo({ position: saved.position, scale: saved.scale, animation: false, preserveAutoFit: true });
      }
      rememberCamera();
    }

    function zoomBy(dir) {
      if (!engine) return;
      const scale = Math.max(0.05, Math.min(5, engine.getScale() * (dir > 0 ? 1.25 : 1 / 1.25)));
      engine.moveTo({ scale, animation: isReducedMotion() ? false : { duration: 150 } });
    }

    function fitContext() {
      if (!engine || !model || !sceneSpec) return;
      const st = ensureState();
      let ids = [];
      if (st.trail.length >= 2) ids = st.trail.map(s => s.id);
      else if (st.selectedNodeId) ids = [st.selectedNodeId];
      else if (st.searchMatchIds && st.searchMatchIds.size) ids = Array.from(st.searchMatchIds);
      else {
        for (let i = 0; i < model.primaryCount; i++) {
          if (sceneSpec.nodes[i] && sceneSpec.nodes[i].visible) ids.push(model.nodes[i].id);
        }
      }
      if (!ids.length) resetCamera();
      else if (ids.length === 1) engine.focus(ids[0], { scale: 1.2, animation: !isReducedMotion() });
      else engine.fit({ nodes: ids, animation: !isReducedMotion() });
    }

    function resetCamera() {
      if (!engine || !model || !sceneSpec) return;
      const ids = [];
      for (let i = 0; i < model.primaryCount; i++) {
        if (sceneSpec.nodes[i] && sceneSpec.nodes[i].visible) ids.push(model.nodes[i].id);
      }
      if (ids.length) engine.fit({ nodes: ids, animation: !isReducedMotion() });
    }

    function focusNodeCamera(id, scale) {
      if (!engine || !id) return;
      engine.focus(id, { scale: scale || 1.25, animation: isReducedMotion() ? false : { duration: 360 } });
    }

    function onThemeChanged() {
      if (engine) {
        const tokens = readCssTokens();
        engine.setOptions({
          nodes: { font: { color: tokens.nodeFont } },
          edges: { color: { color: tokens.edgeBase, highlight: tokens.accent }, font: { color: tokens.nodeFont, strokeColor: tokens.bg } },
        });
        projectAndCommit({ preserveCamera: true, animate: false });
      }
    }

    function diveToLayer(targetZ, duration) {
      if (engine && typeof engine.diveToLayer === 'function') {
        return engine.diveToLayer(targetZ || 0, duration != null ? duration : 320);
      }
      return Promise.resolve();
    }

    // --- Read-Only Inspection Helpers for app.js & window.claireDebug ---
    function getVisibleNodes() {
      if (!model || !sceneSpec) return [];
      const out = [];
      for (let i = 0; i < model.nodes.length; i++) {
        if (sceneSpec.nodes[i] && sceneSpec.nodes[i].visible) out.push(model.nodes[i]);
      }
      return out;
    }

    function getVisibleEdges() {
      if (!sceneSpec) return [];
      const out = [];
      for (let i = 0; i < sceneSpec.edges.length; i++) {
        if (sceneSpec.edges[i] && sceneSpec.edges[i].visible) out.push(sceneSpec.edges[i]);
      }
      return out;
    }

    function getVisibleNodePoints() {
      if (!engine || !model || !sceneSpec) return [];
      const out = [];
      for (let i = 0; i < model.nodes.length; i++) {
        const sn = sceneSpec.nodes[i];
        if (!sn || !sn.visible) continue;
        const nd = model.nodes[i];
        const pos = engine.getPosition(nd.id);
        const dom = engine.canvasToDOM({ x: pos.x, y: pos.y, z: nd.layerZ || 0 });
        out.push({ id: nd.id, isRemote: Boolean(nd.isRemote), layerZ: nd.layerZ || 0, x: dom.x, y: dom.y });
      }
      return out;
    }

    // --- Strict Mode Separation: Center Ontology Workspace & Right-Hand #entity-dock ---
    function setShowUnitContours(enabled) {
      const st = ensureState();
      st.showUnitContours = Boolean(enabled);
      projectAndCommit({ preserveCamera: true, animate: false });
      syncDockHeaderControls();
    }

    function toggleDockFocus() {
      const st = ensureState();
      if (st.lens === 'focus') {
        st.lens = 'map';
        st.witnessNodeIds = null;
        st.witnessEdgeIds = null;
        projectAndCommit({ preserveCamera: false, animate: true });
      } else {
        const target = st.selectedNodeId || (lastEntityDetail && lastEntityDetail.id) || (model && model.nodes[0] && model.nodes[0].id);
        if (!target) return;
        setLens('focus', { anchorId: target });
      }
      syncDockHeaderControls();
    }

    function focusEntity(id) {
      if (!id) return;
      const st = ensureState();
      st.selectedNodeId = String(id);
      if (engine && typeof engine.focusNode === 'function') {
        engine.focusNode(String(id), { animate: !st.reducedMotion });
      } else if (typeof focusNodeCamera === 'function') {
        focusNodeCamera(String(id));
      }
      syncDockHeaderControls();
    }

    function syncDockHeaderControls() {
      const st = ensureState();
      const mapmodebar = global.document.getElementById('dock-mapmodebar');
      if (mapmodebar) {
        const mode = st.mapViewMode === 'meta' ? 'meta' : 'atlas';
        mapmodebar.querySelectorAll('[data-dock-mapmode]').forEach(btn => {
          btn.setAttribute('aria-pressed', btn.dataset.dockMapmode === mode ? 'true' : 'false');
        });
      }
      const contourSw = global.document.getElementById('dock-contours-switch');
      if (contourSw) {
        contourSw.checked = Boolean(st.showUnitContours);
      }
      const focusBtn = global.document.getElementById('dock-focus-btn');
      if (focusBtn) {
        const hasSel = Boolean(st.selectedNodeId || (lastEntityDetail && lastEntityDetail.id));
        focusBtn.hidden = !hasSel;
        focusBtn.setAttribute('aria-pressed', st.lens === 'focus' ? 'true' : 'false');
      }
    }

    function syncFilterDrawerControls() {
      const st = ensureState();
      const strengthGroup = global.document.getElementById('entws-strength-group');
      if (strengthGroup) {
        strengthGroup.querySelectorAll('[data-ws-strength]').forEach(btn => {
          btn.setAttribute('aria-pressed', btn.dataset.wsStrength === st.strengthTier ? 'true' : 'false');
        });
      }
      const infSw = global.document.getElementById('entws-inferred-switch');
      if (infSw) {
        infSw.checked = st.showInferred !== false;
      }
      const originChips = global.document.getElementById('entws-origin-chips');
      if (originChips) {
        const curOrigin = st.inferredOrigin || 'all';
        originChips.querySelectorAll('[data-ws-origin]').forEach(btn => {
          btn.setAttribute('aria-pressed', btn.dataset.wsOrigin === curOrigin ? 'true' : 'false');
        });
      }
      const relChips = global.document.getElementById('entws-rel-chips');
      if (relChips && model) {
        const relSet = new Set();
        for (let i = 0; i < model.edges.length; i++) {
          const e = model.edges[i];
          if (e && e.label && !e.isBridge) relSet.add(String(e.label));
        }
        const rels = Array.from(relSet).sort();
        const frag = global.document.createDocumentFragment();
        const hasActive = Boolean(relFilterSet && relFilterSet.size > 0);
        frag.appendChild(el('button', {
          type: 'button',
          className: 'ws-btn ws-btn-sm',
          'aria-pressed': !hasActive ? 'true' : 'false',
          text: tr('ws.entws.rel_all'),
          onClick: () => setRelFilter(null),
        }));
        for (let i = 0; i < rels.length; i++) {
          const rName = rels[i];
          const active = Boolean(relFilterSet && relFilterSet.has(rName));
          frag.appendChild(el('button', {
            type: 'button',
            className: 'ws-btn ws-btn-sm',
            'aria-pressed': active ? 'true' : 'false',
            text: rName,
            onClick: () => {
              const next = new Set(relFilterSet || []);
              if (next.has(rName)) next.delete(rName);
              else next.add(rName);
              setRelFilter(next.size ? Array.from(next) : null);
            },
          }));
        }
        relChips.replaceChildren(frag);
      }
    }

    function refitForDockResize(forceFit) {
      if (!engine) return;
      relayout(true);
      if (forceFit || !engine._userCameraOverride) {
        engine.fit({ animation: false });
      }
      rememberCamera();
    }

    function openAuditTab(subTab) {
      auditSubTab = subTab === 'schema_mismatch' ? 'schema_mismatch' : 'conflict';
      setWorkspaceTab('audit');
    }

    function getHealthSummary() {
      const units = (intel && Array.isArray(intel.units)) ? intel.units.filter(u => u.isMacro) : [];
      const cData = currentContradictionsData();
      const cGroups = (cData && Array.isArray(cData.groups)) ? cData.groups : [];
      const conflicts = cData
        ? Number(cData.conflicts_count != null ? cData.conflicts_count : cGroups.filter(g => g.category !== 'schema_mismatch').length)
        : (intel && intel.contradictions ? intel.contradictions.totalGroups : 0);
      const mismatchGroups = cData
        ? Number(cData.schema_mismatches_count != null ? cData.schema_mismatches_count : cGroups.filter(g => g.category === 'schema_mismatch').length)
        : 0;
      const mismatchRows = cData ? Number(cData.schema_mismatch_rows_count || 0) : 0;
      return {
        clusters: units.length,
        conflicts,
        mismatchGroups,
        mismatchRows,
        hasContradictions: Boolean(cData),
        hasIntelligence: Boolean(intel),
      };
    }

    function setWorkspaceTab(tab) {
      const valid = ['detail', 'audit', 'paths', 'candidates'];
      workspaceTab = valid.includes(tab) ? tab : 'detail';
      global.document.querySelectorAll('[data-ws-tab]').forEach(btn => {
        btn.setAttribute('aria-selected', btn.dataset.wsTab === workspaceTab ? 'true' : 'false');
      });
      if (workspaceTab === 'audit') {
        ensureContradictionsLoaded();
      }
      renderEntityWorkspace(lastEntityDetail);
    }

    function setDockView(view) {
      const valid = ['graph', 'bridge', 'witness', 'queue'];
      dockView = valid.includes(view) ? view : 'graph';
      global.document.querySelectorAll('[data-dock-view]').forEach(btn => {
        btn.setAttribute('aria-selected', btn.dataset.dockView === dockView ? 'true' : 'false');
      });
      global.document.querySelectorAll('[data-dock-pane]').forEach(pane => {
        pane.hidden = pane.dataset.dockPane !== dockView;
      });
      if (dockView === 'bridge') renderDockBridgePane();
      else if (dockView === 'witness') renderDockWitnessPane();
      else if (dockView === 'queue') renderDockQueuePane();
      else if (dockView === 'graph' && engine) {
        global.requestAnimationFrame(() => relayoutPreservingCamera());
      }
      syncApiProviderState();
    }

    function normalizeClientContradictions() {
      const ci = intel && intel.contradictions;
      const groups = (ci && Array.isArray(ci.groups)) ? ci.groups : [];
      const conflicts = groups.map(grp => ({
        group_id: String(grp.id || ''),
        category: 'conflict',
        kind: String(grp.kind || 'acyclic_cycle'),
        severity: 'high',
        title: String(grp.label || tr('ws.graph.contradiction_title')),
        reason: String(grp.reason || ''),
        resolution_hint: String(grp.resolution_hint || ''),
        proposition_count: Array.isArray(grp.assertions) ? grp.assertions.length : 0,
        witness_nodes: Array.isArray(grp.nodeIds) ? grp.nodeIds.slice() : [],
        witness_edges: Array.isArray(grp.edgeIds) ? grp.edgeIds.slice() : [],
        witness: { nodes: (grp.nodeIds || []).map(id => { const n = model && model.byId.get(id); return { id, name: n ? n.label : id, type: n ? n.group : '' }; }), edges: grp.edgeIds || [], pattern: null },
        assertions: (grp.assertions || []).map(a => {
          const fn = model && model.byId.get(a.from);
          const tn = model && model.byId.get(a.to);
          return {
            prop_id: String(a.id || ''),
            from_id: String(a.from || ''),
            from_label: fn ? fn.label : String(a.from || ''),
            from_type: fn ? fn.group : '',
            predicate: String(a.predicate || a.label || ''),
            to_id: String(a.to || ''),
            to_label: tn ? tn.label : String(a.to || ''),
            to_type: tn ? tn.group : '',
            doc_id: a.docId || null,
            doc_title: a.docTitle || '',
            quote: a.quote || '',
          };
        }),
      }));
      return {
        fallback: true,
        conflicts_count: conflicts.length,
        schema_mismatches_count: 0,
        schema_mismatch_rows_count: 0,
        groups: conflicts,
      };
    }

    function currentContradictionsData() {
      const kbRef = String(currentKbApiRef() || '');
      if (contradictionsCache.kbKey !== kbRef) return null;
      return contradictionsCache.data || null;
    }

    async function ensureContradictionsLoaded(force) {
      const kbRef = String(currentKbApiRef() || '');
      if (!kbRef) {
        contradictionsReqSeq++;
        contradictionsCache = { kbKey: '', loading: false, data: normalizeClientContradictions(), error: null, fetchedAt: Date.now() };
        updateAuditBadge();
        return;
      }
      if (!force && contradictionsCache.kbKey === kbRef && contradictionsCache.data && (Date.now() - contradictionsCache.fetchedAt < 30000)) {
        updateAuditBadge();
        return;
      }
      if (!force && contradictionsCache.loading && contradictionsCache.kbKey === kbRef) return;
      const reqSeq = ++contradictionsReqSeq;
      contradictionsCache = { kbKey: kbRef, loading: true, data: contradictionsCache.kbKey === kbRef ? contradictionsCache.data : null, error: null, fetchedAt: 0 };
      if (workspaceTab === 'audit') renderEntityWorkspace(lastEntityDetail);
      try {
        const url = rootUrl('api/v1/kbs/' + encodeURIComponent(kbRef) + '/contradictions?limit=200');
        const r = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
        if (!r.ok) throw new Error('HTTP ' + r.status);
        const d = await r.json();
        if (reqSeq !== contradictionsReqSeq || String(currentKbApiRef() || '') !== kbRef) return;
        contradictionsCache = { kbKey: kbRef, loading: false, data: d, error: null, fetchedAt: Date.now() };
      } catch (err) {
        if (reqSeq !== contradictionsReqSeq || String(currentKbApiRef() || '') !== kbRef) return;
        contradictionsCache = { kbKey: kbRef, loading: false, data: normalizeClientContradictions(), error: String(err), fetchedAt: Date.now() };
      }
      updateAuditBadge();
      if (typeof hooks.onHomeHealthChanged === 'function') hooks.onHomeHealthChanged();
      if (workspaceTab === 'audit') renderEntityWorkspace(lastEntityDetail);
      if (workspaceTab === 'detail' && (!lastEntityDetail || lastEntityDetail.error || !lastEntityDetail.id)) renderEntityWorkspace(lastEntityDetail);
    }

    function updateAuditBadge() {
      const badge = global.document.getElementById('entws-audit-badge');
      if (!badge) return;
      const d = currentContradictionsData();
      const allGroups = (d && Array.isArray(d.groups)) ? d.groups : [];
      const count = d
        ? Number(d.conflicts_count != null ? d.conflicts_count : allGroups.filter(g => g.category !== 'schema_mismatch').length)
        : (intel && intel.contradictions ? intel.contradictions.totalGroups : 0);
      badge.textContent = String(count);
      badge.hidden = count <= 0;
    }

    function openWitnessSubgraph(group) {
      if (!group) return;
      activeWitnessGroup = group;
      const st = ensureState();
      st.activeContradictionGroupId = group.group_id || group.id || null;
      st.witnessNodeIds = Array.isArray(group.witness_nodes) ? group.witness_nodes.slice() : (Array.isArray(group.nodeIds) ? group.nodeIds.slice() : null);
      st.witnessEdgeIds = Array.isArray(group.witness_edges) ? group.witness_edges.slice() : (Array.isArray(group.edgeIds) ? group.edgeIds.slice() : null);
      st.lens = 'contradiction';
      projectAndCommit({ preserveCamera: false, animate: true });
      setDockView('witness');
      if (typeof global.openEntityDock === 'function') global.openEntityDock({ dockView: 'witness' });
    }

    function selectEntityFromWorkspace(id) {
      if (!id) return;
      if (typeof global.restoreEntityDockIfMaximized === 'function') {
        global.restoreEntityDockIfMaximized();
      }
      if (typeof global.selectEntity === 'function') {
        global.selectEntity(id);
      } else {
        setSelectedNode(id);
      }
      setWorkspaceTab('detail');
    }

    function renderDockWitnessPane() {
      const pane = global.document.getElementById('dock-pane-witness');
      if (!pane) return;
      const grp = activeWitnessGroup;
      if (!grp) {
        pane.replaceChildren(el('p', { className: 'dock-empty', text: tr('ws.dock.witness_empty') }));
        return;
      }
      const frag = global.document.createDocumentFragment();
      const head = el('div', { className: 'entws-sec-head' }, [
        el('h3', { className: 'entws-sec-title', text: grp.title || tr('ws.graph.contradiction_title') }),
        el('span', { className: 'entws-pill ' + (grp.category === 'schema_mismatch' ? 'warn' : 'danger'), text: grp.kind || '' }),
      ]);
      frag.appendChild(head);
      if (grp.reason) frag.appendChild(el('p', { className: 'entws-obs-text', text: grp.reason }));
      if (grp.resolution_hint) {
        frag.appendChild(el('div', { className: 'entws-resolution-hint', text: tr('ws.entws.audit_resolution_hint') + ': ' + grp.resolution_hint }));
      }
      const chain = buildWitnessChainEl(grp);
      if (chain) frag.appendChild(chain);
      frag.appendChild(el('div', { className: 'gt-card-actions' }, [
        el('button', {
          type: 'button',
          className: 'ws-btn ws-btn-sm ws-btn-accent',
          text: tr('ws.dock.witness_show_in_graph'),
          onClick: () => {
            const st = ensureState();
            st.lens = 'contradiction';
            st.activeContradictionGroupId = grp.group_id || grp.id || null;
            st.witnessNodeIds = Array.isArray(grp.witness_nodes) ? grp.witness_nodes.slice() : null;
            st.witnessEdgeIds = Array.isArray(grp.witness_edges) ? grp.witness_edges.slice() : null;
            projectAndCommit({ preserveCamera: false, animate: true });
            setDockView('graph');
          },
        }),
      ]));
      const assertions = Array.isArray(grp.assertions) ? grp.assertions : [];
      if (assertions.length) {
        const list = el('div', { className: 'entws-row-list' });
        assertions.slice(0, 15).forEach(a => {
          list.appendChild(el('div', { className: 'entws-flat-row' }, [
            el('div', { className: 'entws-obs-text', text: (a.from_label || a.from_id) + ' → ' + (a.predicate || '') + ' → ' + (a.to_label || a.to_id) }),
            a.quote ? el('div', { className: 'entws-variant-quote', text: '"' + a.quote + '"' }) : null,
            a.doc_title ? el('div', { className: 'entws-row-meta', text: a.doc_title }) : null,
          ]));
        });
        frag.appendChild(list);
      }
      pane.replaceChildren(frag);
    }

    function renderDockBridgePane() {
      const pane = global.document.getElementById('dock-pane-bridge');
      if (!pane) return;
      const st = ensureState();
      if (!st.bridgeSourceId || !st.bridgeTargetId) {
        pane.replaceChildren(el('p', { className: 'dock-empty', text: tr('ws.dock.bridge_empty') }));
        return;
      }
      const frag = global.document.createDocumentFragment();
      const srcNode = model && model.byId.get(st.bridgeSourceId);
      const dstNode = model && model.byId.get(st.bridgeTargetId);
      frag.appendChild(el('div', { className: 'entws-sec-head' }, [
        el('h3', { className: 'entws-sec-title', text: (srcNode ? srcNode.label : st.bridgeSourceId) + ' ↔ ' + (dstNode ? dstNode.label : st.bridgeTargetId) }),
      ]));
      frag.appendChild(el('button', {
        type: 'button',
        className: 'ws-btn ws-btn-sm ws-btn-accent',
        text: tr('ws.dock.bridge_show_in_graph'),
        onClick: () => {
          setLens('bridge', { sourceId: st.bridgeSourceId, targetId: st.bridgeTargetId });
          setDockView('graph');
        },
      }));
      const bridgeInfo = sceneSpec && sceneSpec.panelData && sceneSpec.panelData.bridgeInfo;
      const paths = (bridgeInfo && Array.isArray(bridgeInfo.paths)) ? bridgeInfo.paths : [];
      if (!paths.length) {
        frag.appendChild(el('p', { className: 'dock-empty', text: tr('ws.entws.paths_empty') }));
      } else {
        const list = el('div', { className: 'entws-row-list' });
        paths.forEach((p, idx) => {
          const names = (p.nodeIds || []).map(id => { const nd = model && model.byId.get(id); return nd ? nd.label : id; });
          list.appendChild(el('div', { className: 'entws-flat-row' }, [
            el('div', { className: 'entws-obs-text', text: (idx + 1) + '. ' + names.join(' → ') }),
          ]));
        });
        frag.appendChild(list);
      }
      pane.replaceChildren(frag);
    }

    function renderDockQueuePane() {
      const pane = global.document.getElementById('dock-pane-queue');
      if (!pane) return;
      const st = ensureState();
      const steps = st.trail || [];
      const apiOk = hasApiProvider();
      const frag = global.document.createDocumentFragment();
      frag.appendChild(el('div', { className: 'entws-sec-head' }, [
        el('h3', { className: 'entws-sec-title', text: tr('ws.dock.queue_title') }),
        el('span', { className: 'entws-pill', text: String(steps.length) }),
      ]));
      if (!steps.length) {
        frag.appendChild(el('p', { className: 'dock-empty', text: tr('ws.trail.empty_hint') }));
      } else {
        const list = el('div', { className: 'entws-row-list', role: 'list' });
        steps.forEach((step, idx) => {
          const node = model && model.byId.get(step.id);
          const shared = idx > 0 ? countSharedDocs(steps[idx - 1].id, step.id) : 0;
          list.appendChild(el('div', { className: 'dock-queue-item', role: 'listitem' }, [
            el('div', { style: { minWidth: '0', flex: '1' } }, [
              el('button', {
                type: 'button',
                className: 'entws-link-btn',
                text: (idx + 1) + '. ' + (node ? node.label : step.id),
                onClick: () => selectEntityFromWorkspace(step.id),
              }),
              shared > 0 ? el('div', { className: 'entws-row-meta', text: tr('ws.trail.shared_docs', { count: shared }) }) : null,
            ]),
            el('div', { className: 'dock-queue-actions' }, [
              el('button', {
                type: 'button',
                className: 'ws-btn ws-btn-sm',
                'aria-label': tr('ws.trail.remove'),
                title: tr('ws.trail.remove'),
                text: '×',
                onClick: () => removeFromTrail(step.id),
              }),
            ]),
          ]));
        });
        frag.appendChild(list);
      }
      const actions = el('div', { className: 'gt-card-actions' });
      const synthBtn = el('button', {
        type: 'button',
        id: 'dock-synth-btn',
        className: 'ws-btn ws-btn-sm ws-btn-accent',
        disabled: !apiOk || !steps.length || !canWrite() || isThemeWorkspace(),
        'aria-disabled': !apiOk ? 'true' : null,
        text: tr('ws.trail.synthesize', { count: steps.length }),
        onClick: synthesizeTrail,
      });
      if (!apiOk) {
        synthBtn.dataset.apiDisabled = '1';
        synthBtn.title = tr('ws.api.synth_no_api');
      }
      actions.appendChild(synthBtn);
      if (steps.length) {
        actions.appendChild(el('button', {
          type: 'button',
          className: 'ws-btn ws-btn-sm',
          text: tr('ws.trail.copy_link'),
          onClick: copyTrailLink,
        }));
        actions.appendChild(el('button', {
          type: 'button',
          className: 'ws-btn ws-btn-sm',
          text: tr('ws.trail.clear'),
          onClick: clearTrail,
        }));
      }
      frag.appendChild(actions);
      const apiHint = el('div', {
        id: 'dock-queue-api-hint',
        className: 'entws-api-notice',
        text: tr('ws.dock.queue_api_disabled'),
        hidden: apiOk,
      });
      frag.appendChild(apiHint);
      frag.appendChild(el('div', { id: 'dock-synth-result' }));
      pane.replaceChildren(frag);
    }

    function buildWitnessChainEl(grp) {
      const wNodes = (grp.witness && Array.isArray(grp.witness.nodes) && grp.witness.nodes.length)
        ? grp.witness.nodes
        : (Array.isArray(grp.witness_nodes) ? grp.witness_nodes.map(id => { const n = model && model.byId.get(id); return { id, name: n ? n.label : id, type: n ? n.group : '' }; }) : []);
      if (!wNodes.length) return null;
      const byId = new Map(wNodes.map(n => [String(n.id), n]));
      const orderedIds = Array.isArray(grp.witness_nodes) && grp.witness_nodes.length ? grp.witness_nodes : wNodes.map(n => n.id);
      const preds = Array.isArray(grp.assertions) ? grp.assertions : [];
      const wrap = el('div', { className: 'entws-witness-chain' });
      orderedIds.forEach((id, idx) => {
        const info = byId.get(String(id)) || (model && model.byId.get(String(id)));
        const lbl = (info && (info.name || info.label)) || String(id);
        wrap.appendChild(el('button', {
          type: 'button',
          className: 'entws-witness-node',
          text: lbl,
          onClick: () => selectEntityFromWorkspace(String(id)),
        }));
        if (idx < orderedIds.length - 1) {
          const edge = preds[idx];
          const arrowTxt = edge && edge.predicate ? ('—' + edge.predicate + '→') : '→';
          wrap.appendChild(el('span', { className: 'entws-witness-arrow', text: arrowTxt }));
        }
      });
      return wrap;
    }

    function renderEntityWorkspace(detail) {
      const host = global.document.getElementById('entws-body');
      if (!host) return;
      if (detail !== undefined) lastEntityDetail = detail;
      syncDockHeaderControls();
      syncFilterDrawerControls();
      global.document.querySelectorAll('[data-ws-tab]').forEach(btn => {
        btn.setAttribute('aria-selected', btn.dataset.wsTab === workspaceTab ? 'true' : 'false');
      });
      if (workspaceTab === 'audit') {
        renderWorkspaceAuditTab(host);
        return;
      }
      if (workspaceTab === 'paths') {
        renderWorkspacePathsTab(host);
        return;
      }
      if (workspaceTab === 'candidates') {
        renderWorkspaceCandidatesTab(host);
        return;
      }
      if (lastEntityDetail && !lastEntityDetail.error && lastEntityDetail.id) {
        renderWorkspaceDetailTab(host, lastEntityDetail);
      } else {
        renderWorkspaceOverviewTab(host);
      }
      syncApiProviderState();
    }

    function renderWorkspaceOverviewTab(host) {
      const frag = global.document.createDocumentFragment();
      const units = (intel && Array.isArray(intel.units)) ? intel.units.filter(u => u.isMacro) : [];
      const primaryCount = model ? model.primaryCount : 0;
      const edgeCount = model ? model.edges.length : 0;
      const kbRef = String(currentKbApiRef() || '');
      const cData = currentContradictionsData();
      if (kbRef && (!cData || (Date.now() - contradictionsCache.fetchedAt >= 30000)) && !(contradictionsCache.loading && contradictionsCache.kbKey === kbRef)) {
        ensureContradictionsLoaded(false);
      }
      const cGroups = (cData && Array.isArray(cData.groups)) ? cData.groups : [];
      const conflictsCount = cData
        ? Number(cData.conflicts_count != null ? cData.conflicts_count : cGroups.filter(g => g.category !== 'schema_mismatch').length)
        : (intel && intel.contradictions ? intel.contradictions.totalGroups : 0);
      const mismatchGroups = cData
        ? Number(cData.schema_mismatches_count != null ? cData.schema_mismatches_count : cGroups.filter(g => g.category === 'schema_mismatch').length)
        : 0;
      const mismatchRows = cData ? Number(cData.schema_mismatch_rows_count || 0) : 0;
      const mismatchText = mismatchGroups > 0
        ? (mismatchRows > 0 ? (mismatchGroups + ' \u00B7 ' + mismatchRows) : String(mismatchGroups))
        : '0';

      frag.appendChild(el('div', { className: 'entws-hero' }, [
        el('div', { className: 'entws-hero-top' }, [
          el('h1', { className: 'entws-hero-title', text: tr('ws.entws.overview_title') }),
          el('div', { className: 'entws-hero-actions' }, [
            el('button', {
              type: 'button',
              className: 'ws-btn ws-btn-sm',
              text: tr('ws.entws.overview_audit_open'),
              onClick: () => setWorkspaceTab('audit'),
            }),
            !(global.document.body && global.document.body.classList.contains('entity-dock-open')) ? el('button', {
              type: 'button',
              className: 'ws-btn ws-btn-sm ws-btn-accent',
              text: tr('ws.dock.open'),
              onClick: () => { if (typeof global.openEntityDock === 'function') global.openEntityDock({ dockView: 'graph' }); },
            }) : null,
          ]),
        ]),
        el('p', { className: 'entws-meta-strip', text: tr('ws.entws.overview_select_hint') }),
      ]));

      frag.appendChild(el('div', { className: 'entws-stat-strip' }, [
        el('div', { className: 'entws-stat-box' }, [
          el('div', { className: 'entws-stat-label', text: tr('list.entities') }),
          el('div', { className: 'entws-stat-val', text: String(primaryCount) }),
        ]),
        el('div', { className: 'entws-stat-box' }, [
          el('div', { className: 'entws-stat-label', text: tr('ws.entws.rel_filter_label') }),
          el('div', { className: 'entws-stat-val', text: String(edgeCount) }),
        ]),
        el('div', { className: 'entws-stat-box' }, [
          el('div', { className: 'entws-stat-label', text: tr('ws.graph.units_title') }),
          el('div', { className: 'entws-stat-val', text: String(units.length) }),
        ]),
        el('div', { className: 'entws-stat-box' }, [
          el('div', { className: 'entws-stat-label', text: tr('ws.entws.audit_conflicts') }),
          el('div', { className: 'entws-stat-val', text: String(conflictsCount) }),
        ]),
        el('div', { className: 'entws-stat-box' }, [
          el('div', { className: 'entws-stat-label', text: tr('ws.entws.audit_mismatches') }),
          el('div', { className: 'entws-stat-val', text: mismatchText }),
        ]),
      ]));

      const lists = getInsightLists(8) || { hubs: [], bridges: [] };
      const grid = el('div', { className: 'entws-overview-grid' });
      const hubSec = el('section', { className: 'entws-section' }, [
        el('div', { className: 'entws-sec-head' }, [el('h2', { className: 'entws-sec-title', text: tr('ws.entws.overview_hubs') })]),
      ]);
      const hubList = el('div', { className: 'entws-row-list' });
      (lists.hubs || []).slice(0, 8).forEach(n => {
        hubList.appendChild(el('div', { className: 'entws-flat-row' }, [
          el('div', { className: 'entws-flat-row-top' }, [
            el('button', { type: 'button', className: 'entws-link-btn', text: n.label, onClick: () => selectEntityFromWorkspace(n.id) }),
            el('span', { className: 'entws-pill', text: n.group || '' }),
          ]),
        ]));
      });
      hubSec.appendChild(hubList);
      grid.appendChild(hubSec);

      const bridgeSec = el('section', { className: 'entws-section' }, [
        el('div', { className: 'entws-sec-head' }, [el('h2', { className: 'entws-sec-title', text: tr('ws.entws.overview_bridges') })]),
      ]);
      const bridgeList = el('div', { className: 'entws-row-list' });
      (lists.bridges || []).slice(0, 8).forEach(n => {
        bridgeList.appendChild(el('div', { className: 'entws-flat-row' }, [
          el('div', { className: 'entws-flat-row-top' }, [
            el('button', { type: 'button', className: 'entws-link-btn', text: n.label, onClick: () => selectEntityFromWorkspace(n.id) }),
            el('span', { className: 'entws-pill', text: n.group || '' }),
          ]),
        ]));
      });
      bridgeSec.appendChild(bridgeList);
      grid.appendChild(bridgeSec);
      frag.appendChild(grid);

      if (units.length) {
        const uSec = el('section', { className: 'entws-section' }, [
          el('div', { className: 'entws-sec-head' }, [
            el('h2', { className: 'entws-sec-title', text: tr('ws.graph.units_title') }),
            el('span', { className: 'entws-sec-sub', text: tr('ws.graph.units_sub', { count: units.length }) }),
          ]),
        ]);
        const uList = el('div', { className: 'entws-row-list' });
        units.slice(0, 12).forEach(u => {
          const anchor = u.anchorIdx >= 0 && model ? model.nodes[u.anchorIdx] : null;
          uList.appendChild(el('div', { className: 'entws-flat-row' }, [
            el('div', { className: 'entws-flat-row-top' }, [
              el('button', {
                type: 'button',
                className: 'entws-link-btn',
                text: u.label || (anchor ? anchor.label : ('#' + u.id)),
                onClick: () => {
                  focusUnit(u.id);
                  if (typeof global.openEntityDock === 'function') global.openEntityDock({ dockView: 'graph' });
                },
              }),
              el('span', { className: 'entws-pill', text: tr('ws.graph.units_members', { count: u.size || (u.members ? u.members.length : 0) }) }),
            ]),
          ]));
        });
        uSec.appendChild(uList);
        frag.appendChild(uSec);
      }

      host.replaceChildren(frag);
    }

    function renderWorkspaceDetailTab(host, d) {
      const st = ensureState();
      const inTrail = st.trail.some(s => s.id === d.id);
      const frag = global.document.createDocumentFragment();
      const color = colorForGroup(d.type);

      // Header
      const heroActions = el('div', { className: 'entws-hero-actions' });
      if (canWrite() && !isThemeWorkspace()) {
        heroActions.appendChild(el('button', {
          type: 'button',
          className: 'ws-btn ws-btn-sm' + (inTrail ? ' ws-btn-accent' : ''),
          'aria-pressed': inTrail ? 'true' : 'false',
          onClick: () => { toggleTrail(d.id); renderEntityWorkspace(d); },
        }, [makeIcon(inTrail ? 'check' : 'plus'), el('span', { text: inTrail ? tr('ws.trail.in_trail') : tr('ws.trail.add') })]));
      }
      heroActions.appendChild(el('button', {
        type: 'button',
        className: 'ws-btn ws-btn-sm',
        text: tr('ws.dock.focus_btn'),
        onClick: () => {
          setLens('focus', { anchorId: d.id });
          if (typeof global.openEntityDock === 'function') global.openEntityDock({ dockView: 'graph' });
        },
      }));
      heroActions.appendChild(el('button', {
        type: 'button',
        className: 'ws-btn ws-btn-sm',
        text: tr('ws.entws.tab_paths'),
        onClick: () => {
          st.bridgeSourceId = d.id;
          setWorkspaceTab('paths');
        },
      }));
      if (d.address && d.address.path && typeof global.copyEntityLink === 'function') {
        heroActions.appendChild(el('button', {
          type: 'button',
          className: 'ws-btn ws-btn-sm',
          dataset: { entityPath: d.address.path },
          onClick: function () { global.copyEntityLink(this); },
        }, [makeIcon('link'), el('span', { text: tr('ws.node.copy_link') })]));
      }

      const heroMeta = el('div', { className: 'entws-meta-strip' }, [
        el('span', { className: 'gt-dot', style: { background: color } }),
        el('span', { className: 'entws-pill', text: d.type || '' }),
        d.worldview ? el('span', { className: 'entws-pill accent', text: d.worldview }) : null,
      ]);
      if (Array.isArray(d.aliases) && d.aliases.length) {
        d.aliases.slice(0, 8).forEach(al => heroMeta.appendChild(el('span', { className: 'entws-pill', text: String(al) })));
      }

      const hero = el('div', { className: 'entws-hero' }, [
        el('div', { className: 'entws-hero-top' }, [
          el('h1', { className: 'entws-hero-title', text: d.name || d.id }),
          heroActions,
        ]),
        heroMeta,
      ]);

      // API-gated Web Research (AI) inline strip
      if (canWrite()) {
        const apiOk = hasApiProvider();
        const rqInput = el('input', {
          id: 'entws-rq',
          type: 'text',
          placeholder: tr('ws.research.placeholder'),
          disabled: !apiOk,
          onKeydown: e => { if (e.key === 'Enter' && typeof global.doResearch === 'function') { const legacy = global.document.getElementById('rq'); if (legacy) legacy.value = e.target.value; global.doResearch(); } },
        });
        const rqBtn = el('button', {
          type: 'button',
          id: 'entws-rq-btn',
          className: 'ws-btn ws-btn-sm',
          disabled: !apiOk,
          text: tr('ws.research.more'),
          onClick: () => {
            if (!hasApiProvider()) return;
            if (typeof global.doResearch === 'function') global.doResearch();
          },
        });
        hero.appendChild(el('div', { className: 'entws-research-row' }, [rqInput, rqBtn]));
        hero.appendChild(el('div', { id: 'entws-rq-hint', className: apiOk ? 'entws-meta-strip' : 'entws-api-notice', text: apiOk ? tr('ws.research.hint') : tr('ws.research.no_api_hint') }));
      }
      frag.appendChild(hero);

      // Contradiction summary banners for this entity
      const eContras = Array.isArray(d.contradictions) ? d.contradictions : [];
      if (eContras.length) {
        eContras.slice(0, 3).forEach(grp => {
          const isMismatch = grp.category === 'schema_mismatch';
          frag.appendChild(el('div', { className: 'entws-alert-banner' + (isMismatch ? ' warning' : '') }, [
            el('div', null, [
              el('strong', { text: grp.title || tr('ws.graph.contradiction_title') }),
              grp.reason ? el('div', { className: 'entws-row-meta', text: grp.reason }) : null,
            ]),
            el('button', {
              type: 'button',
              className: 'ws-btn ws-btn-sm',
              text: tr('ws.entws.audit_open_witness'),
              onClick: () => openWitnessSubgraph(grp),
            }),
          ]));
        });
      }

      // Consolidated Observations
      const consObs = Array.isArray(d.consolidated_observations)
        ? d.consolidated_observations
        : (Array.isArray(d.observations) ? d.observations.map((text, idx) => ({ canonical_text: String(text), mention_count: 1, doc_count: 0, doc_ids: [], variants: [], proposition_ids: ['obs_' + idx] })) : []);
      const obsSec = el('section', { className: 'entws-section' }, [
        el('div', { className: 'entws-sec-head' }, [
          el('h2', { className: 'entws-sec-title', text: tr('ws.entws.obs_title') }),
          el('span', { className: 'entws-sec-sub', text: String(consObs.length) }),
        ]),
      ]);
      if (!consObs.length) {
        obsSec.appendChild(el('p', { className: 'dock-empty', text: tr('ws.entws.obs_empty') }));
      } else {
        const obsList = el('div', { className: 'entws-row-list' });
        consObs.forEach((item, i) => {
          const key = String(d.id) + ':obs:' + i;
          const expanded = expandedObsIds.has(key);
          const variants = Array.isArray(item.variants) ? item.variants : [];
          const hasMore = variants.length > 1;
          const row = el('div', { className: 'entws-flat-row' }, [
            el('div', { className: 'entws-flat-row-top' }, [
              el('p', { className: 'entws-obs-text', text: String(item.canonical_text || '') }),
              el('span', { className: 'entws-pill', text: tr('ws.entws.obs_badge', { count: item.mention_count || 1, docs: item.doc_count || (item.doc_ids ? item.doc_ids.length : 0) }) }),
            ]),
          ]);
          if (hasMore) {
            row.appendChild(el('button', {
              type: 'button',
              className: 'entws-disclosure-btn',
              'aria-expanded': expanded ? 'true' : 'false',
              text: expanded ? tr('ws.entws.obs_collapse') : tr('ws.entws.obs_expand', { count: variants.length }),
              onClick: () => {
                if (expandedObsIds.has(key)) expandedObsIds.delete(key);
                else expandedObsIds.add(key);
                renderEntityWorkspace(d);
              },
            }));
            if (expanded) {
              const vWrap = el('div', { className: 'entws-variants' });
              variants.forEach(v => {
                vWrap.appendChild(el('div', { className: 'entws-variant-item', text: String(v.text || v) }));
              });
              row.appendChild(vWrap);
            }
          }
          obsList.appendChild(row);
        });
        obsSec.appendChild(obsList);
      }
      frag.appendChild(obsSec);

      // Consolidated Relations / Assertions
      const consRels = Array.isArray(d.consolidated_relations)
        ? d.consolidated_relations
        : (Array.isArray(d.neighbors) ? d.neighbors.map(nb => ({
            id: nb.id,
            name: nb.name,
            type: nb.type,
            relation: nb.rel,
            direction: nb.dir,
            evidence_count: 1,
            doc_count: 0,
            inferred: Boolean(nb.inferred),
            contradiction_group_id: nb.contradiction_group_id || null,
            contradiction_kind: nb.contradiction_kind || null,
            contradiction_category: nb.contradiction_category || null,
            quotes: [],
          })) : []);
      const relSec = el('section', { className: 'entws-section' }, [
        el('div', { className: 'entws-sec-head' }, [
          el('h2', { className: 'entws-sec-title', text: tr('ws.entws.rel_title') }),
          el('span', { className: 'entws-sec-sub', text: String(consRels.length) }),
        ]),
      ]);
      if (!consRels.length) {
        relSec.appendChild(el('p', { className: 'dock-empty', text: tr('ws.entws.rel_empty') }));
      } else {
        const relList = el('div', { className: 'entws-row-list' });
        consRels.forEach((rel, i) => {
          const key = String(d.id) + ':rel:' + i;
          const expanded = expandedRelIds.has(key);
          const dirArrow = rel.direction === 'out' ? '→' : '←';
          const meta = el('div', { className: 'entws-row-meta' }, [
            el('span', { className: 'entws-pill', text: tr('ws.entws.rel_badge', { count: rel.evidence_count || 1, docs: rel.doc_count || (rel.doc_ids ? rel.doc_ids.length : 0) }) }),
            el('span', { className: 'entws-pill ' + (rel.inferred ? 'inferred' : 'ok'), text: tr(rel.inferred ? 'ws.entws.origin_inferred' : 'ws.entws.origin_direct') }),
            rel.valid_from || rel.valid_to ? el('span', { className: 'entws-pill', text: (rel.valid_from || '…') + ' ~ ' + (rel.valid_to || '…') }) : null,
            rel.contradiction_group_id ? el('span', { className: 'entws-pill ' + (rel.contradiction_category === 'schema_mismatch' ? 'warn' : 'danger'), text: rel.contradiction_kind || tr('ws.graph.contradiction_title') }) : null,
          ]);
          const row = el('div', { className: 'entws-flat-row' }, [
            el('div', { className: 'entws-flat-row-top' }, [
              el('div', { className: 'entws-obs-text' }, [
                dirArrow + ' ',
                el('span', { className: 'entws-witness-arrow', text: String(rel.relation || '') }),
                ' ',
                el('button', { type: 'button', className: 'entws-link-btn', text: String(rel.name || rel.id), onClick: () => selectEntityFromWorkspace(rel.id) }),
                rel.type ? el('span', { className: 'entws-row-meta', text: ' (' + rel.type + ')' }) : null,
              ]),
            ]),
            meta,
          ]);
          const quotes = Array.isArray(rel.quotes) ? rel.quotes.filter(q => q && q.quote) : [];
          if (quotes.length) {
            row.appendChild(el('button', {
              type: 'button',
              className: 'entws-disclosure-btn',
              'aria-expanded': expanded ? 'true' : 'false',
              text: expanded ? tr('ws.entws.rel_quotes_collapse') : tr('ws.entws.rel_quotes_expand', { count: quotes.length }),
              onClick: () => {
                if (expandedRelIds.has(key)) expandedRelIds.delete(key);
                else expandedRelIds.add(key);
                renderEntityWorkspace(d);
              },
            }));
            if (expanded) {
              const qWrap = el('div', { className: 'entws-variants' });
              quotes.forEach(q => {
                qWrap.appendChild(el('div', { className: 'entws-variant-quote', text: '"' + q.quote + '"' + (q.doc_title ? (' — ' + q.doc_title) : '') }));
              });
              row.appendChild(qWrap);
            }
          }
          relList.appendChild(row);
        });
        relSec.appendChild(relList);
      }
      frag.appendChild(relSec);

      // Source Documents
      const docs = Array.isArray(d.documents) ? d.documents : [];
      if (docs.length) {
        const docSec = el('section', { className: 'entws-section' }, [
          el('div', { className: 'entws-sec-head' }, [
            el('h2', { className: 'entws-sec-title', text: tr('ws.node.source_docs', { count: docs.length }) }),
          ]),
        ]);
        const dList = el('div', { className: 'entws-row-list' });
        docs.slice(0, 20).forEach(dc => {
          dList.appendChild(el('div', { className: 'entws-source-item' }, [
            el('button', {
              type: 'button',
              className: 'entws-link-btn',
              text: String(dc.title || dc.id),
              onClick: () => {
                if (typeof global.openReader === 'function') global.openReader(dc.id);
                if (hooks.setCenterView) hooks.setCenterView('reader');
              },
            }),
            dc.source_type ? el('span', { className: 'entws-pill', text: String(dc.source_type) }) : null,
          ]));
        });
        docSec.appendChild(dList);
        frag.appendChild(docSec);
      }

      host.replaceChildren(frag);
    }

    function renderWorkspaceAuditTab(host) {
      const frag = global.document.createDocumentFragment();
      const kbRef = String(currentKbApiRef() || '');
      const data = currentContradictionsData();
      const allGroups = (data && Array.isArray(data.groups)) ? data.groups : [];
      const conflicts = allGroups.filter(g => g.category !== 'schema_mismatch');
      const mismatches = allGroups.filter(g => g.category === 'schema_mismatch');
      const conflictsCount = data ? Number(data.conflicts_count != null ? data.conflicts_count : conflicts.length) : 0;
      const mismatchCount = data ? Number(data.schema_mismatches_count != null ? data.schema_mismatches_count : mismatches.length) : 0;
      const mismatchRows = data ? Number(data.schema_mismatch_rows_count || 0) : 0;

      frag.appendChild(el('div', { className: 'entws-audit-subtabs', role: 'tablist' }, [
        el('button', {
          type: 'button',
          className: 'ws-btn ws-btn-sm',
          role: 'tab',
          'aria-selected': auditSubTab === 'conflict' ? 'true' : 'false',
          text: tr('ws.entws.audit_conflicts') + ' (' + conflictsCount + ')',
          onClick: () => { auditSubTab = 'conflict'; renderEntityWorkspace(lastEntityDetail); },
        }),
        el('button', {
          type: 'button',
          className: 'ws-btn ws-btn-sm',
          role: 'tab',
          'aria-selected': auditSubTab === 'schema_mismatch' ? 'true' : 'false',
          text: tr('ws.entws.audit_mismatches') + ' (' + mismatchCount + (mismatchRows > 0 ? (' · ' + mismatchRows) : '') + ')',
          onClick: () => { auditSubTab = 'schema_mismatch'; renderEntityWorkspace(lastEntityDetail); },
        }),
      ]));

      if (contradictionsCache.loading && contradictionsCache.kbKey === kbRef && !data) {
        frag.appendChild(el('p', { className: 'dock-empty', text: tr('ws.entws.audit_loading') }));
        host.replaceChildren(frag);
        return;
      }
      if (data && data.fallback) {
        frag.appendChild(el('div', { className: 'entws-inline-notice', text: tr('ws.entws.audit_fallback_note') }));
      }

      const activeList = auditSubTab === 'schema_mismatch' ? mismatches : conflicts;
      if (!activeList.length) {
        frag.appendChild(el('p', { className: 'dock-empty', text: tr(auditSubTab === 'schema_mismatch' ? 'ws.entws.audit_mismatches_empty' : 'ws.entws.audit_conflicts_empty') }));
        host.replaceChildren(frag);
        return;
      }

      const list = el('div', { className: 'entws-row-list' });
      activeList.forEach(grp => {
        const isMismatch = grp.category === 'schema_mismatch';
        const row = el('div', { className: 'entws-flat-row', dataset: { contradictionGroup: grp.group_id || '' } });
        row.appendChild(el('div', { className: 'entws-flat-row-top' }, [
          el('strong', { className: 'entws-obs-text', text: String(grp.title || tr('ws.graph.contradiction_title')) }),
          el('div', { className: 'entws-hero-actions' }, [
            el('span', { className: 'entws-pill ' + (isMismatch ? 'warn' : 'danger'), text: isMismatch ? tr('ws.entws.audit_mismatch_rows', { count: grp.proposition_count || 0 }) : String(grp.kind || '') }),
            !isMismatch ? el('button', {
              type: 'button',
              className: 'ws-btn ws-btn-sm',
              text: tr('ws.entws.audit_open_witness'),
              onClick: () => openWitnessSubgraph(grp),
            }) : null,
          ]),
        ]));
        if (grp.reason) row.appendChild(el('div', { className: 'entws-row-meta', text: grp.reason }));
        const chain = !isMismatch ? buildWitnessChainEl(grp) : null;
        if (chain) row.appendChild(chain);
        if (grp.resolution_hint) {
          row.appendChild(el('div', { className: 'entws-resolution-hint', text: tr('ws.entws.audit_resolution_hint') + ': ' + grp.resolution_hint }));
        }
        const assertions = Array.isArray(grp.assertions) ? grp.assertions : [];
        if (assertions.length) {
          const pKey = String(grp.group_id || grp.title || '');
          const expanded = expandedPatternIds.has(pKey);
          row.appendChild(el('button', {
            type: 'button',
            className: 'entws-disclosure-btn',
            'aria-expanded': expanded ? 'true' : 'false',
            text: tr('ws.entws.audit_pattern_samples', { shown: Math.min(assertions.length, grp.proposition_count || assertions.length), total: grp.proposition_count || assertions.length }),
            onClick: () => {
              if (expandedPatternIds.has(pKey)) expandedPatternIds.delete(pKey);
              else expandedPatternIds.add(pKey);
              renderEntityWorkspace(lastEntityDetail);
            },
          }));
          if (expanded) {
            const vWrap = el('div', { className: 'entws-variants' });
            assertions.slice(0, 25).forEach(a => {
              vWrap.appendChild(el('div', { className: 'entws-variant-item', text: (a.from_label || a.from_id) + ' → ' + (a.predicate || '') + ' → ' + (a.to_label || a.to_id) + (a.quote ? (' — "' + a.quote + '"') : '') }));
            });
            row.appendChild(vWrap);
          }
        }
        list.appendChild(row);
      });
      frag.appendChild(list);
      host.replaceChildren(frag);
    }

    function renderWorkspacePathsTab(host) {
      const st = ensureState();
      const frag = global.document.createDocumentFragment();
      const nodes = (model ? model.nodes.slice(0, Math.min(model.primaryCount, 200)) : []).slice().sort((a, b) => (b.degree || 0) - (a.degree || 0));
      const makeSel = (id, selectedId, onChange) => {
        const s = el('select', { id, onChange: e => onChange(e.target.value || null) });
        s.appendChild(el('option', { value: '', text: tr('ws.entws.paths_select_placeholder') }));
        nodes.forEach(n => {
          const opt = el('option', { value: n.id, text: n.label + ' (' + (n.group || '') + ')' });
          if (n.id === selectedId) opt.selected = true;
          s.appendChild(opt);
        });
        return s;
      };
      frag.appendChild(el('div', { className: 'entws-picker-row' }, [
        el('div', { className: 'entws-picker-field' }, [
          el('label', { for: 'entws-anchor-a', text: tr('ws.entws.paths_anchor_a') }),
          makeSel('entws-anchor-a', st.bridgeSourceId, val => { st.bridgeSourceId = val; renderEntityWorkspace(lastEntityDetail); }),
        ]),
        el('div', { className: 'entws-picker-field' }, [
          el('label', { for: 'entws-anchor-b', text: tr('ws.entws.paths_anchor_b') }),
          makeSel('entws-anchor-b', st.bridgeTargetId, val => { st.bridgeTargetId = val; renderEntityWorkspace(lastEntityDetail); }),
        ]),
        el('button', {
          type: 'button',
          className: 'ws-btn ws-btn-sm ws-btn-accent',
          disabled: !st.bridgeSourceId || !st.bridgeTargetId,
          text: tr('ws.entws.paths_open_dock'),
          onClick: () => {
            setLens('bridge', { sourceId: st.bridgeSourceId, targetId: st.bridgeTargetId });
            setDockView('bridge');
            if (typeof global.openEntityDock === 'function') global.openEntityDock({ dockView: 'bridge' });
          },
        }),
      ]));
      const bridgeInfo = sceneSpec && sceneSpec.panelData && sceneSpec.panelData.bridgeInfo;
      const paths = (bridgeInfo && Array.isArray(bridgeInfo.paths)) ? bridgeInfo.paths : [];
      if (!st.bridgeSourceId || !st.bridgeTargetId) {
        frag.appendChild(el('p', { className: 'dock-empty', text: tr('ws.entws.paths_pick_hint') }));
      } else if (!paths.length) {
        frag.appendChild(el('p', { className: 'dock-empty', text: tr('ws.entws.paths_empty') }));
      } else {
        const list = el('div', { className: 'entws-row-list' });
        paths.forEach((p, idx) => {
          const names = (p.nodeIds || []).map(id => { const nd = model && model.byId.get(id); return nd ? nd.label : id; });
          list.appendChild(el('div', { className: 'entws-flat-row' }, [
            el('div', { className: 'entws-flat-row-top' }, [
              el('span', { className: 'entws-obs-text', text: (idx + 1) + '. ' + names.join(' → ') }),
              canWrite() && !isThemeWorkspace() ? el('button', {
                type: 'button',
                className: 'ws-btn ws-btn-sm',
                text: tr('ws.trail.promote'),
                onClick: () => { setTrailSequence(p.nodeIds || []); setDockView('queue'); if (typeof global.openEntityDock === 'function') global.openEntityDock({ dockView: 'queue' }); },
              }) : null,
            ]),
          ]));
        });
        frag.appendChild(list);
      }
      host.replaceChildren(frag);
    }

    function renderWorkspaceCandidatesTab(host) {
      const frag = global.document.createDocumentFragment();
      frag.appendChild(el('div', { className: 'entws-sec-head' }, [
        el('h2', { className: 'entws-sec-title', text: tr('ws.entws.candidates_title') }),
      ]));
      frag.appendChild(el('p', { className: 'entws-meta-strip', text: tr('ws.entws.candidates_hint') }));
      const disc = intel && intel.discovery;
      const items = (disc && Array.isArray(disc.candidates)) ? disc.candidates.slice(0, 20) : [];
      if (!items.length) {
        frag.appendChild(el('p', { className: 'dock-empty', text: tr('ws.entws.candidates_empty') }));
      } else {
        const list = el('div', { className: 'entws-row-list' });
        items.forEach(c => {
          const a = model && model.byId.get(c.aId || c.from);
          const b = model && model.byId.get(c.bId || c.to);
          list.appendChild(el('div', { className: 'entws-flat-row' }, [
            el('div', { className: 'entws-flat-row-top' }, [
              el('div', { className: 'entws-obs-text' }, [
                el('button', { type: 'button', className: 'entws-link-btn', text: a ? a.label : String(c.aId || c.from || ''), onClick: () => selectEntityFromWorkspace(c.aId || c.from) }),
                ' ↔ ',
                el('button', { type: 'button', className: 'entws-link-btn', text: b ? b.label : String(c.bId || c.to || ''), onClick: () => selectEntityFromWorkspace(c.bId || c.to) }),
              ]),
              el('span', { className: 'entws-pill', text: tr('ws.trail.shared_docs', { count: c.sharedDocs || 0 }) }),
            ]),
          ]));
        });
        frag.appendChild(list);
      }
      host.replaceChildren(frag);
    }

    function destroy() {
      cancelIntelRetry();
      clearTimeout(hoverPopTimer);
      if (engine) {
        engine.destroy();
        engine = null;
      }
      initialized = false;
    }

    return {
      configure(nextHooks) {
        hooks = Object.assign({}, hooks, nextHooks || {});
      },
      init,
      reload,
      destroy,
      parseUrlParams,
      projectAndCommit,
      setLens,
      setMapViewMode,
      setShowUnitContours,
      getShowUnitContours: () => Boolean(ensureState().showUnitContours),
      toggleDockFocus,
      focusEntity,
      openWitnessSubgraph,
      renderEntityWorkspace,
      setWorkspaceTab,
      openAuditTab,
      getHealthSummary,
      ensureContradictionsLoaded,
      getWorkspaceTab: () => workspaceTab,
      setDockView,
      getDockView: () => dockView,
      syncApiProviderState,
      expandUnitLocal,
      collapseAllUnits,
      setStrengthTier,
      setStrengthFilter: setStrengthTier,
      setMinDeg,
      setActiveDoc,
      setSearchMatches,
      setSelectedNode,
      setSelectedEdges,
      setShowInferred,
      setInferredOrigin,
      setRelFilter,
      setThemeKbFilter,
      setElevationMode,
      setLayerVisibilityKey,
      setLayerFocusZ,
      cycleLayerFocusZ,
      diveToLayer,
      addToTrail,
      removeFromTrail,
      toggleTrail,
      setTrailSequence,
      clearTrail,
      copyTrailLink,
      buildShareableTrailUrl,
      synthesizeTrail,
      startBridgeFrom,
      openBridgePair,
      focusUnit,
      renderOverviewPanel,
      renderNodeGuideInto,
      getInsightLists,
      drawHomeMiniMap,
      setHomeMiniMapHover,
      stopHomeMiniMapLoop,
      updateNodeLabel,
      relayout,
      relayoutPreservingCamera,
      refitForDockResize,
      zoomBy,
      fitContext,
      resetCamera,
      focusNodeCamera,
      onThemeChanged,
      getModel: () => model,
      getIntelligence: () => intel,
      getSceneSpec: () => sceneSpec,
      getEngine: () => engine,
      getLayout: () => layout,
      getState: () => ensureState(),
      getMapViewMode: () => ensureState().mapViewMode || 'atlas',
      getExpandedUnitIds: () => (Array.isArray(ensureState().expandedUnitIds) ? ensureState().expandedUnitIds.slice() : []),
      getTrail: () => ensureState().trail.slice(),
      getTrailIds: () => ensureState().trail.map(s => s.id),
      getUnits: () => (intel && Array.isArray(intel.units) ? intel.units : []),
      getVisibleNodes,
      getVisibleEdges,
      getVisibleNodePoints,
      getLayerStack: () => (model && Array.isArray(model.layers) ? model.layers : []),
      getBridges: () => (model && Array.isArray(model.bridges) ? model.bridges : []),
      getElevationMode: () => elevationMode,
      getLayerVisibility: () => layerVisibility,
      getLayerFocusZ: () => layerFocusZ,
      getNodeById: (id) => (model && id != null ? model.byId.get(String(id)) || null : null),
      getEdgeById: (id) => (model && id != null ? model.edgeById.get(String(id)) || null : null),
      getPrimaryNodes: () => (model ? model.nodes.slice(0, model.primaryCount) : []),
      getPrimaryEdges: () => (model ? model.edges.filter(e => !e.isBridge && !e.isRemoteEdge) : []),
      getHoverId: () => (engine ? engine.hoverId : null),
      getSelectedNodes: () => (engine ? Array.from(engine.selectedNodes) : []),
      isInitialized: () => initialized,
      isStabilized: () => stabilized,
      setHoverEntity: (id) => { if (engine) engine.setHoverEntity(id); },
    };
  }

  global.ClaireWorkspaceGraph = createController();
  global.ClaireWorkspaceGraph.create = createController;
})(typeof window !== 'undefined' ? window : globalThis);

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
    return p.startsWith('/p/') || p.startsWith('/silvercord/') || p.startsWith('/entity/');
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
              showUnitContours: true,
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
          projectAndCommit({ preserveCamera: true, animate: true });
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

    async function synthesizeTrail() {
      if (!canWrite() || isThemeWorkspace()) return;
      const st = ensureState();
      if (!st.trail.length) {
        if (typeof hooks.onToast === 'function') hooks.onToast(tr('ws.synth.need_nodes'), 'warn');
        else if (typeof global.alert === 'function') global.alert(tr('ws.synth.need_nodes'));
        return;
      }
      const panelEl = global.document.getElementById('panel');
      if (panelEl) {
        panelEl.replaceChildren(
          el('p', { className: 'hint' }, [makeIcon('puzzle'), ' ', tr('ws.synth.running', { count: st.trail.length })])
        );
      }
      if (typeof hooks.onOpenDetailPane === 'function') hooks.onOpenDetailPane();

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
          if (panelEl) panelEl.replaceChildren(el('p', { className: 'hint', text: tr('ws.common.session_expired') }));
          return;
        }
        const d = await r.json().catch(() => ({ error: 'HTTP ' + r.status }));
        if (!panelEl) return;
        if (d.error || d.detail) {
          panelEl.replaceChildren(el('p', { className: 'hint', text: tr('ws.common.error_prefix') + ' ' + String(d.error || d.detail) }));
          return;
        }
        const entities = Array.isArray(d.entities) ? d.entities : [];
        const heading = el('h2', null, [
          makeIcon('trail'),
          ' ',
          tr('ws.synth.title'),
          ' ',
          el('small', { text: tr('ws.synth.nodes', { count: entities.length }) }),
        ]);
        const answerEl = el('div', { className: 'synth', text: String(d.answer || '') });
        const targetsEl = el('p', { className: 'al', text: tr('ws.synth.targets') + ' ' + entities.join(' → ') });
        panelEl.replaceChildren(heading, answerEl, targetsEl);
      } catch (err) {
        if (panelEl) {
          panelEl.replaceChildren(el('p', { className: 'hint', text: tr('ws.common.request_failed') + ' ' + String(err) }));
        }
      }
    }

    // --- Canvas Overlays Mounted in #netwrap / #gctxrow ---
    function ensureWorkspaceControls() {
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
      const bar = global.document.getElementById('trailbar');
      if (!bar) return;
      const st = ensureState();
      const steps = st.trail || [];
      bar.classList.toggle('is-empty', steps.length === 0);

      const frag = global.document.createDocumentFragment();
      frag.appendChild(el('div', { className: 'gt-trail-head' }, [
        makeIcon('trail'),
        el('span', { text: tr('ws.trail.title') }),
      ]));

      const stepsWrap = el('div', { className: 'gt-trail-steps', role: 'list' });
      if (!steps.length) {
        stepsWrap.appendChild(el('span', { className: 'gt-trail-empty', text: tr('ws.trail.empty_hint') }));
      } else {
        for (let i = 0; i < steps.length; i++) {
          const step = steps[i];
          const node = model && model.byId.get(step.id);
          const label = node ? node.label : step.id;
          const color = node ? colorForGroup(node.group) : '#8b949e';

          if (i > 0) {
            const prevStep = steps[i - 1];
            const sharedDocs = countSharedDocs(prevStep.id, step.id);
            const connChildren = [
              el('span', { className: 'gt-trail-conn-pred', text: step.viaPredicate ? ('→ ' + step.viaPredicate + ' →') : '→' }),
            ];
            if (sharedDocs > 0) {
              connChildren.push(el('span', { className: 'gt-trail-conn-docs', text: tr('ws.trail.shared_docs', { count: sharedDocs }) }));
            }
            stepsWrap.appendChild(el('span', { className: 'gt-trail-conn', 'aria-hidden': 'true' }, connChildren));
          }

          const chip = el('span', { className: 'gt-trail-chip', role: 'listitem', dataset: { trailId: step.id } }, [
            el('button', {
              type: 'button',
              className: 'gt-trail-chip-btn',
              onClick: () => selectAndFocusNode(step.id),
            }, [
              el('span', { className: 'gt-trail-step-num', text: String(i + 1) }),
              el('span', { className: 'gt-dot', style: { background: color } }),
              el('span', { text: label }),
            ]),
            el('button', {
              type: 'button',
              className: 'gt-trail-chip-rm',
              'aria-label': tr('ws.trail.remove'),
              title: tr('ws.trail.remove'),
              text: '×',
              onClick: () => removeFromTrail(step.id),
            }),
          ]);
          stepsWrap.appendChild(chip);
        }
      }
      frag.appendChild(stepsWrap);

      if (steps.length > 0) {
        const actions = el('div', { className: 'gt-trail-actions' });
        actions.appendChild(el('button', {
          type: 'button',
          className: 'gt-trail-btn',
          dataset: { trailAction: 'copy' },
          onClick: copyTrailLink,
        }, [makeIcon('copy'), el('span', { text: tr('ws.trail.copy_link') })]));

        if (canWrite() && !isThemeWorkspace()) {
          actions.appendChild(el('button', {
            type: 'button',
            className: 'gt-trail-btn pri',
            dataset: { trailAction: 'synthesize' },
            onClick: synthesizeTrail,
          }, [makeIcon('puzzle'), el('span', { text: tr('ws.trail.synthesize', { count: steps.length }) })]));
        }

        actions.appendChild(el('button', {
          type: 'button',
          className: 'gt-trail-btn',
          dataset: { trailAction: 'clear' },
          text: tr('ws.trail.clear'),
          onClick: clearTrail,
        }));
        frag.appendChild(actions);
      }

      bar.replaceChildren(frag);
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
      st.allowMacroInitialFit = Boolean(!cfg.preserveCamera && st.lens === 'map' && (cfg.initialFit || !engine || !engine._cameraSet));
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
      projectAndCommit({ preserveCamera: false, animate: true, allowMetaFit: next === 'meta', initialFit: next === 'atlas' });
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
        while (cur.length > 2) cur.shift();
      }
      st.expandedUnitIds = cur;
      st.fitExpandedUnitId = uid;
      projectAndCommit({ preserveCamera: false, animate: true });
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

      // Quick Lens Shortcuts Card
      const shortcutCard = el('section', { className: 'gt-card' }, [
        el('div', { className: 'gt-card-head' }, [
          el('h3', { className: 'gt-card-title' }, [makeIcon('compass'), el('span', { text: tr('ws.graph.quick_lenses') })]),
        ]),
        el('div', { className: 'gt-lens-shortcuts' }, [
          el('button', { type: 'button', className: 'gt-shortcut-btn', onClick: () => setLens('focus') }, [makeIcon('target'), el('span', { text: tr('ws.lens.focus') })]),
          el('button', { type: 'button', className: 'gt-shortcut-btn', onClick: () => setLens('bridge') }, [makeIcon('bridge'), el('span', { text: tr('ws.lens.bridge') })]),
          el('button', { type: 'button', className: 'gt-shortcut-btn', onClick: () => setLens('contradiction') }, [makeIcon('tension'), el('span', { text: tr('ws.lens.contradiction') })]),
          el('button', { type: 'button', className: 'gt-shortcut-btn', onClick: () => setLens('discovery') }, [makeIcon('discovery'), el('span', { text: tr('ws.lens.discovery') })]),
        ]),
      ]);
      stack.appendChild(shortcutCard);

      // Thought Units Card
      const metaSum = sceneSpec && sceneSpec.panelData ? sceneSpec.panelData.metaSummary : null;
      const isMetaActive = Boolean(metaSum && metaSum.mapViewMode === 'meta');
      if (isMetaActive && metaSum.collapsedRemainderCount > 0) {
        stack.appendChild(el('div', { className: 'gt-card gt-intel-banner' }, [
          el('div', { text: tr('ws.map_mode.remainder_hint', { count: metaSum.collapsedRemainderCount }) }),
          el('button', {
            type: 'button',
            className: 'pref-btn',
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
          className: 'pref-btn',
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
        className: 'pref-btn pref-btn-accent',
        onClick: () => addToTrail(fi.anchorId),
      }, [makeIcon('plus'), el('span', { text: tr('ws.trail.promote') })]));
      headActions.appendChild(el('button', {
        type: 'button',
        className: 'pref-btn',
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
            className: 'pref-btn',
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
            className: 'pref-btn',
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
            className: 'pref-btn',
            text: tr('ws.graph.bridge_swap'),
            onClick: () => openBridgePair(bi.toId, bi.fromId),
          }),
          el('button', {
            type: 'button',
            className: 'pref-btn pref-btn-accent',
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
          className: 'pref-btn',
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
            className: 'pref-btn',
            text: tr('ws.graph.open_contradictions'),
            onClick: isolateGroup,
          }) : null,
          el('button', {
            type: 'button',
            className: 'pref-btn pref-btn-accent',
            onClick: () => setTrailSequence(grp.nodeIds),
          }, [makeIcon('trail'), el('span', { text: tr('ws.trail.send') })]),
          grp.nodeIds && grp.nodeIds[0] ? el('button', {
            type: 'button',
            className: 'pref-btn',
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
              className: 'pref-btn',
              text: tr('ws.graph.discovery_explore_bridge'),
              onClick: () => openBridgePair(c.fromId, c.toId),
            }),
            el('button', {
              type: 'button',
              className: 'pref-btn pref-btn-accent',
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

      // Quick lens + trail action strip
      root.appendChild(el('div', { className: 'gt-card-actions' }, [
        el('button', {
          type: 'button',
          className: 'pref-btn' + (inTrail ? ' pref-btn-accent' : ''),
          onClick: () => {
            toggleTrail(node.id);
            renderNodeGuideInto(hostEl, detail);
          },
        }, [makeIcon(inTrail ? 'check' : 'plus'), el('span', { text: inTrail ? tr('ws.trail.in_trail') : tr('ws.trail.add') })]),
        el('button', {
          type: 'button',
          className: 'pref-btn',
          onClick: () => setLens('focus', { anchorId: node.id }),
        }, [makeIcon('target'), el('span', { text: tr('ws.graph.open_focus') })]),
        el('button', {
          type: 'button',
          className: 'pref-btn',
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
              className: 'pref-btn',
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

    function drawHomeMiniMap(wrapEl, canvasEl, opts) {
      const wrap = wrapEl || global.document.getElementById('home-minimap');
      const canvas = canvasEl || global.document.getElementById('home-minimap-canvas');
      if (!wrap || !canvas || !model || !model.primaryCount) return;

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
        for (let i = 0; i < n; i++) {
          const nd = model.nodes[i];
          points[i] = {
            id: nd.id,
            group: nd.group,
            degree: nd.degree || 0,
            x: Number.isFinite(hx[i]) ? hx[i] : 0,
            y: Number.isFinite(hy[i]) ? hy[i] : 0,
          };
        }
        const ea = [];
        const eb = [];
        for (let k = 0; k < model.edges.length; k++) {
          const e = model.edges[k];
          if (e.isBridge || e.isRemoteEdge || e.fromIdx >= n || e.toIdx >= n) continue;
          ea.push(e.fromIdx);
          eb.push(e.toIdx);
        }
        const order = points.slice().sort((a, b) => a.degree - b.degree);
        miniCoords = { points, ea, eb, order };
        miniCacheKey = key;
      }

      const w = Math.max(120, wrap.clientWidth || 220);
      const h = Math.max(120, wrap.clientHeight || 170);
      const dpr = Math.min(2, global.devicePixelRatio || 1);
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      const ctx = canvas.getContext('2d');
      if (!ctx) return;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      let minX = Infinity;
      let maxX = -Infinity;
      let minY = Infinity;
      let maxY = -Infinity;
      for (let i = 0; i < miniCoords.points.length; i++) {
        const p = miniCoords.points[i];
        if (p.x < minX) minX = p.x;
        if (p.x > maxX) maxX = p.x;
        if (p.y < minY) minY = p.y;
        if (p.y > maxY) maxY = p.y;
      }
      const pad = 12;
      const hintEl = global.document.getElementById('home-minimap-hint');
      const reserve = hintEl ? Math.min(h / 2, hintEl.offsetHeight + 10) : 0;
      const drawH = h - reserve;
      const spanX = Math.max(1e-3, maxX - minX);
      const spanY = Math.max(1e-3, maxY - minY);
      const scale = Math.min((w - pad * 2) / spanX, (drawH - pad * 2) / spanY);
      const ox = (w - spanX * scale) / 2 - minX * scale;
      const oy = (drawH - spanY * scale) / 2 - minY * scale;

      const dark = global.document.documentElement.getAttribute('data-theme') === 'dark';
      const count = miniCoords.points.length;
      const unit = Math.max(0.45, Math.min(2.2, Math.sqrt((w * drawH) / (count * 22))));
      const edgeAlpha = Math.max(0.06, Math.min(0.28, 60 / Math.max(1, miniCoords.ea.length)));
      ctx.strokeStyle = dark ? ('rgba(139,148,158,' + edgeAlpha + ')') : ('rgba(101,109,118,' + edgeAlpha + ')');
      ctx.lineWidth = Math.max(0.4, Math.min(0.8, unit * 0.5));
      ctx.beginPath();
      for (let k = 0; k < miniCoords.ea.length; k++) {
        const pa = miniCoords.points[miniCoords.ea[k]];
        const pb = miniCoords.points[miniCoords.eb[k]];
        if (!pa || !pb) continue;
        ctx.moveTo(pa.x * scale + ox, pa.y * scale + oy);
        ctx.lineTo(pb.x * scale + ox, pb.y * scale + oy);
      }
      ctx.stroke();

      const accent = readCssTokens().accent;
      const selId = viewState && viewState.selectedNodeId;
      for (let i = 0; i < miniCoords.order.length; i++) {
        const p = miniCoords.order[i];
        const cx = p.x * scale + ox;
        const cy = p.y * scale + oy;
        const rad = Math.min(6, unit * (1 + Math.sqrt(p.degree) * 0.28));
        ctx.beginPath();
        ctx.arc(cx, cy, rad, 0, Math.PI * 2);
        ctx.fillStyle = colorForGroup(p.group);
        ctx.globalAlpha = (count > 600 && p.degree <= 1) ? 0.55 : 1;
        ctx.fill();
        ctx.globalAlpha = 1;
        if (selId && p.id === selId) {
          ctx.beginPath();
          ctx.arc(cx, cy, rad + 2.5, 0, Math.PI * 2);
          ctx.strokeStyle = accent;
          ctx.lineWidth = 1.6;
          ctx.stroke();
        }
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
            expandUnitLocal(payload.unitId);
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
        nodes: { size: 5, font: { color: tokens.fg, size: 12 } },
        edges: { color: { color: tokens.edgeBase, highlight: tokens.accent, opacity: 0.45 }, font: { color: tokens.fg, size: 11, strokeColor: tokens.bg } },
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
        initialized = true;
        ensureEngineMounted();
        if (engine) engine.setModel(model);
        projectAndCommit({ animate: false, preserveCamera: !resetCam, initialFit: resetCam });
        if (rawIntel && rawIntel.status === 'building') {
          scheduleIntelRetry(seq, rawIntel.retry_after_ms);
        }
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
      const saved = lastCamera;
      relayout(true);
      if (saved) engine.moveTo({ position: saved.position, scale: saved.scale, animation: false });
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
          nodes: { font: { color: tokens.fg } },
          edges: { color: { color: tokens.edgeBase, highlight: tokens.accent }, font: { color: tokens.fg, strokeColor: tokens.bg } },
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
      expandUnitLocal,
      collapseAllUnits,
      setStrengthTier,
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
      updateNodeLabel,
      relayout,
      relayoutPreservingCamera,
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

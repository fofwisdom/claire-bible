/**
 * Claire Bible - Knowledge Graph Workspace Application
 * Controls the ClaireGraph network (static/js/graph/), search, clustering, degree filtering, tabs, and workspace state.
 */

// Catalog text (static/js/i18n.js). Without the runtime, the key shows.
const tr = (key, params) => (window.ClaireI18n ? ClaireI18n.t(key, params) : key);

// The loading watchdog and the global error handlers are in templates/index.html: they run before this bundle.

// --- WebUI Surface & Bootstrap Metadata (§6.4) ---
const _metaApiBase = (document.querySelector('meta[name="claire-api-base"]') || {}).content;
const _metaRootBase = (document.querySelector('meta[name="claire-root-base"]') || {}).content;
const _metaStorageKey = (document.querySelector('meta[name="claire-storage-key"]') || {}).content;

const API_BASE = (_metaApiBase && !_metaApiBase.startsWith('__')) ? _metaApiBase : '/';
const ROOT_BASE = (_metaRootBase && !_metaRootBase.startsWith('__')) ? _metaRootBase : '/';
const STORAGE_KEY = (_metaStorageKey && !_metaStorageKey.startsWith('__')) ? _metaStorageKey : 'anon';
// The item that this page opens. The permalink route (/silvercord/{token}) writes the meta "claire-open-item" with "document:{id}" or "entity:{id}".
const OPEN_ITEM = (function(){
  const raw = (document.querySelector('meta[name="claire-open-item"]') || {}).content || '';
  const cut = raw.indexOf(':');
  if(cut <= 0) return {kind: '', id: ''};
  return {kind: raw.slice(0, cut), id: raw.slice(cut + 1)};
})();
const THEME_WORKSPACE = (function(){
  const el = document.querySelector('meta[name="claire-theme-workspace"]');
  if(!el || !el.content) return null;
  try{
    const parsed = JSON.parse(el.content);
    return (parsed && parsed.number) ? parsed : null;
  }catch(_){
    return null;
  }
})();

function apiUrl(path) {
  const p = (path || '').startsWith('/') ? path.slice(1) : (path || '');
  return API_BASE + p;
}
window.apiUrl = apiUrl;

// One request for the callers that load the same document at the same time: the reader (openReader) and the context panel (loadDocPanel). key: the knowledge base number in a theme workspace (else '') and the document identifier. load: sends the request and gives a promise of the document. A request that is in flight gives its promise to the next caller. Nothing stays after the response settles, thus each later call reads the server again. Do not use it for a load that follows a write.
const docJsonInFlight = new Map();
function sharedDocJson(key, load){
  let req = docJsonInFlight.get(key);
  if(!req){
    req = load().finally(() => { if(docJsonInFlight.get(key) === req) docJsonInFlight.delete(key); });
    docJsonInFlight.set(key, req);
  }
  return req;
}

const graphPayloadInFlight = new Map();
const docListInFlight = new Map();
let graphInitPromise = null;
let refreshGraphInFlight = null;
let refreshGraphStartedAt = 0;
let refreshGraphQueued = false;
let lastGraphRefreshAt = 0;
let lastDocPanelGraphRefreshId = null;
let skipDocPanelMissingGraphRefresh = false;
let refreshDocsInFlight = null;
let refreshDocsStartedAt = 0;
let refreshDocsQueued = false;
const REFRESH_COOLDOWN_MS = 1000;

function sharedInFlight(map, key, load){
  let req = map.get(key);
  if(!req){
    req = load().finally(() => { if(map.get(key) === req) map.delete(key); });
    map.set(key, req);
  }
  return req;
}

function drainUnusedResponseBody(r){
  try{
    if(r && r.body && !r.bodyUsed && typeof r.body.cancel === 'function'){
      const p = r.body.cancel();
      if(p && typeof p.catch === 'function') p.catch(() => {});
    }
  }catch(_){}
}

function rootUrl(path) {
  const p = (path || '').startsWith('/') ? path.slice(1) : (path || '');
  return ROOT_BASE + p;
}

// --- Account-scoped LocalStorage (§6.4, §7.3) ---
function getAccountStorage(key) {
  try {
    const prefKey = `${STORAGE_KEY}:${key}`;
    return localStorage.getItem(prefKey);
  } catch (_) {}
  return null;
}

function setAccountStorage(key, value) {
  try {
    localStorage.setItem(`${STORAGE_KEY}:${key}`, String(value));
  } catch (_) {}
}

function removeAccountStorage(key) {
  try {
    localStorage.removeItem(`${STORAGE_KEY}:${key}`);
    localStorage.removeItem(key);
  } catch (_) {}
}

// --- Workspace State & Core Theme Configuration ---
const TYPE_COLORS = (window.ClaireLocalGraph && window.ClaireLocalGraph.TYPE_COLORS) || {Tool:'#1f6feb',Framework:'#8957e5',Model:'#bf3989',Paper:'#bf8700',Article:'#1a7f37',Repo:'#1b7c83',Concept:'#cf222e',Person:'#bc4c00',Org:'#9a6700',Event:'#0969da',Place:'#6e8b00',CreativeWork:'#a626a4',PhysicalObject:'#7d5a3c',Note:'#6e7781'};
const DIM = 0.16;
// Graph canvases read live CSS custom properties from theme.css and fall back to these defaults.
const COLOR_SCHEMES = {
  light:{nodeFont:'#1f2328', edge:'#c4ccd6', edgeHi:'#1a7f37', nodeBorder:'#d0d7de', lit:'#0969da'},
  dark: {nodeFont:'#d7dbe0', edge:'#3a4250', edgeHi:'#7ee787', nodeBorder:'#2a2f37', lit:'#ffffff'},
};
function curColorScheme(){ return document.documentElement.getAttribute('data-color-scheme')==='dark'?'dark':'light'; }
function resolveGraphTheme(scheme){
  const key = (scheme === 'dark' || scheme === 'light') ? scheme : curColorScheme();
  const base = COLOR_SCHEMES[key] || COLOR_SCHEMES.light;
  const docEl = typeof document !== 'undefined' ? document.documentElement : null;
  if(typeof getComputedStyle !== 'function' || !docEl) return Object.assign({}, base);
  const cs = getComputedStyle(docEl);
  const tok = (name, fallback) => {
    const val = cs.getPropertyValue(name).trim();
    return val || fallback;
  };
  return {
    nodeFont: tok('--graph-node-font', tok('--fg', base.nodeFont)),
    edge: tok('--graph-edge', base.edge),
    edgeHi: tok('--graph-edge-hi', tok('--accent2', base.edgeHi)),
    nodeBorder: tok('--graph-node-border', tok('--border', base.nodeBorder)),
    lit: tok('--graph-lit', base.lit),
  };
}
let activeGraphTheme = resolveGraphTheme(curColorScheme());
function T(){ return activeGraphTheme || resolveGraphTheme(curColorScheme()); }

// --- 반응형 환경 감지 & 작업영역 상태 (최상단 안전 선언) ---
const mobileMQ = window.matchMedia('(max-width:720px)');
const compactMQ = window.matchMedia('(max-width:1100px)');
const toolbarMQ = window.matchMedia('(max-width:1500px)');
const reducedMotionMQ = window.matchMedia('(prefers-reduced-motion:reduce)');
const paneNames=['docs','entities'];
function isPwaOrMobileLaunch() {
  try {
    var isCompact = !!(window.matchMedia && window.matchMedia('(max-width: 900px)').matches);
    var isStandalone = !!(
      (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
      (window.navigator && window.navigator.standalone === true)
    );
    var params = new URLSearchParams(window.location.search);
    var isPwaParam = params.get('pwa') === '1';
    return isCompact || isStandalone || isPwaParam;
  } catch (e) {
    return false;
  }
}

function requestedUrlView(search = window.location.search) {
  try {
    var v = (new URLSearchParams(search || '').get('view') || '').trim().toLowerCase();
    return (v === 'home' || v === 'documents' || v === 'entities' || v === 'presentation') ? v : '';
  } catch (_) {
    return '';
  }
}

function parseWorkspaceRoute(pathname = window.location.pathname, search = window.location.search) {
  const base = API_BASE.endsWith('/') ? API_BASE : (API_BASE + '/');
  const p = String(pathname || '/');
  const isShare = p.startsWith('/p/') || p.startsWith('/silvercord/') || p.startsWith('/entity/');
  let dockParam = '';
  let dockViewParam = '';
  if (search) {
    try {
      const spDock = new URLSearchParams(search);
      const d = (spDock.get('dock') || '').trim().toLowerCase();
      if (d === 'open' || d === 'closed' || d === 'graph') dockParam = d;
      const dv = (spDock.get('dockView') || '').trim().toLowerCase();
      if (dv === 'graph' || dv === 'bridge' || dv === 'witness' || dv === 'queue') dockViewParam = dv;
    } catch (_) {}
  }
  if (p.startsWith(base)) {
    const rel = p.slice(base.length).replace(/\/+$/, '');
    // Only the section routes exist (`PR-D1`). The item is in the permalink (`/silvercord/{token}`, `/entity/{token}`) or in `history.state`, never in `/{ns}/read/{doc_id}` or `/{ns}/graph/{entity_id}`.
    if (rel === 'documents') return { view: 'documents', docId: null, nodeId: null, dock: dockParam, dockView: dockViewParam };
    if (rel === 'entities') return { view: 'entities', docId: null, nodeId: null, dock: dockParam, dockView: dockViewParam };
  }
  const reqView = requestedUrlView(search);
  if (!reqView && !isShare && search) {
    try {
      const sp = new URLSearchParams(search);
      if (sp.has('trail') || sp.has('lens') || sp.has('anchor') || sp.has('pair')) {
        return { view: 'entities', docId: null, nodeId: null, dock: dockParam || 'open', dockView: dockViewParam || 'graph' };
      }
    } catch (_) {}
  }
  return { view: reqView, docId: null, nodeId: null, dock: dockParam, dockView: dockViewParam };
}

const INITIAL_ROUTE = parseWorkspaceRoute(window.location.pathname, window.location.search);

function shouldDefaultToDocuments(stats) {
  var urlView = parseWorkspaceRoute(window.location.pathname, window.location.search).view;
  if (urlView === 'documents') return true;
  if (urlView === 'entities' || urlView === 'home' || urlView === 'presentation') return false;
  if (/^\/@[^/]+\/(followers|following)\/?$/.test(window.location.pathname || '')) return false;
  if (/[?&](?:post|view)=/.test(window.location.search || '')) return false;
  if (OPEN_ITEM.kind === 'entity') return false;
  var hasActiveIngest = false;
  if (stats && Array.isArray(stats.jobs)) {
    hasActiveIngest = stats.jobs.some(function(j) { return j.status === 'running' || j.status === 'pending'; });
  }
  if (!hasActiveIngest && stats && Array.isArray(stats.active_jobs)) {
    hasActiveIngest = stats.active_jobs.some(function(j) { return j && (j.active || j.status === 'running' || j.status === 'pending'); });
  }
  if (!hasActiveIngest && stats && ((stats.active_ingest && stats.active_ingest.active) || stats.ingesting)) {
    hasActiveIngest = true;
  }
  if (hasActiveIngest) return false;
  return isPwaOrMobileLaunch();
}

function switchView(mode) {
  if (typeof setCenterView === 'function') {
    return setCenterView(mode);
  }
}

var initialDefaultToDocuments = shouldDefaultToDocuments(null);
// The first view is the home overview (design HD1). An explicit route or ?view= query takes precedence, followed by a narrow/installed documents default or a link to a node.
function initialCenterView(){
  var urlView = INITIAL_ROUTE.view;
  if(urlView) return urlView;
  if(initialDefaultToDocuments) return 'documents';
  if(OPEN_ITEM.kind === 'entity') return 'entities';
  return 'home';
}
let activePane='entities', detailOpen=false, centerView=initialCenterView(), drawerOpen=false;
let detailReturnFocus=null, docSearchActive=false, serverSearchResults=null;
let graphCamera = null, preservingGraphCamera = false, netBusy = false;
let isDraggingNode = false;
let lastNetSize = {w:0, h:0};
let allTypes = [], allRelTypes = [], allDocs = [];
function WG(){ return window.ClaireWorkspaceGraph || null; }
let curMinDeg = 0, activeDoc = null, highlightSet = null, selectedNodeId = null, currentNodeData = null, hoverTimer = null;
// 노드(그래프·'이 문서의 노드' 버튼)에 커서를 이만큼 올려 두면 요약 팝업을 띄운다.
const NODE_POP_DELAY_MS = 1000;
const HOME_TITLE = (window.ClaireI18n ? ClaireI18n.t('home.title') : 'Claire Bible');
if(window.ClaireI18n) ClaireI18n.applyDom();
if(centerView === 'home') document.title = HOME_TITLE;
let activeJobs = [];
let selectedJobId = null;
let lastSelectedDocId = null;
try{
  const savedLastDoc = getAccountStorage('claireLastDoc');
  if(savedLastDoc) lastSelectedDocId = savedLastDoc;
}catch(_){}

function recordSelectedDoc(id){
  if(!id) return;
  lastSelectedDocId = id;
  try{ setAccountStorage('claireLastDoc', id); }catch(_){}
}

function esc(s){return (s||'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
// 인라인 이벤트 핸들러 속성 안의 JS 인자. 브라우저가 속성값을 HTML 디코딩한 뒤 JS로 실행하므로
// esc만으로는 '가 되살아난다. JSON 문자열 리터럴로 만든 뒤 속성용으로 esc한다(따옴표 없이 사용).
function jsArg(v){return esc(JSON.stringify(String(v??'')));}
function isWebUrl(u){ return !!u && /^https?:\/\//i.test(String(u).trim()); }

// --- Knowledge base selector state and fetch helpers ---
function isMultiThemeEnabled(){
  return Boolean(window.__CLAIRE_CONFIG && window.__CLAIRE_CONFIG.kbMode === 'multi');
}

function getThemeKey(t){
  if(!t) return '0';
  if(t.is_personal || String(t.id) === '0' || t.number === '0') return '0';
  if(t.number !== null && t.number !== undefined && String(t.number).trim() !== ''){
    return String(t.number).trim();
  }
  return String(t.id ?? '0').trim();
}

let availableThemes = (function(){
  if(window.__CLAIRE_CONFIG && Array.isArray(window.__CLAIRE_CONFIG.kbs) && window.__CLAIRE_CONFIG.kbs.length){
    return window.__CLAIRE_CONFIG.kbs;
  }
  return [{id: 0, seq: 0, number: '0', label: tr("ws.bar.kb_default"), description: tr("ws.bar.kb_default_desc"), is_personal: true}];
})();

function findTheme(themeRef){
  if(!availableThemes || !availableThemes.length) return null;
  const ref = String(themeRef ?? '').trim();
  if(!ref || ref === '0'){
    return availableThemes.find(t => t.is_personal || String(t.id) === '0' || t.number === '0') || availableThemes[0];
  }
  return availableThemes.find(t => String(t.number) === ref)
    || availableThemes.find(t => String(t.id) === ref)
    || null;
}

// Design Sections 5.2 and 7: the path selects the knowledge base. API_BASE is "/kb/<number>/" when the page path pins a shared knowledge base; else it is the path of a personal knowledge base.
const KB_PIN_RE = /^\/kb\/(\d+)\/$/;
let KB_KIND = THEME_WORKSPACE ? 'theme' : (KB_PIN_RE.test(API_BASE) ? 'shared' : 'personal');
const KB_CAPS = new Set();
let KB_ARCHIVED = false;
let themeMemberKbs = (THEME_WORKSPACE && Array.isArray(THEME_WORKSPACE.shared_knowledge_bases)) ? THEME_WORKSPACE.shared_knowledge_bases : [];
let themeKbFilter = '';
function requestedLayersParam(){
  try{
    const v = (new URLSearchParams(window.location.search).get('layers') || '').trim().toLowerCase();
    if(v === '1' || v === 'true') return true;
    if(v === '0' || v === 'false') return false;
  }catch(_){}
  return null;
}
let layerMode25DUserOverride = requestedLayersParam();
let layerMode25D = (layerMode25DUserOverride === true);
let activeThemeId = (function(){
  const m = API_BASE.match(KB_PIN_RE);
  return m ? m[1] : '0';
})();
// The number of the knowledge base of this page, for routes without a namespace that need the parameter ``kb`` (design Section 5.2 rule 2).
function currentKbNumber(){
  if(typeof isThemeWorkspace === 'function' && isThemeWorkspace()) return '';
  const pinMatch = API_BASE.match(KB_PIN_RE);
  if(pinMatch && /^[1-9]\d*$/.test(pinMatch[1])) return pinMatch[1];
  const t = (typeof findTheme === 'function') ? findTheme(activeThemeId) : null;
  const n = t && t.number != null ? String(t.number) : '';
  return /^[1-9]\d*$/.test(n) ? n : '';
}
window.currentKbNumber = currentKbNumber;
// The page path of a knowledge base. A shared one: "/kb/<number>/". The personal one: this page when it is not pinned; else "/kb/<its number>/", and the server sends 308 to its own path (design Section 7).
function kbHomePath(themeKey){
  const key = String(themeKey ?? '0');
  if(key !== '0') return ROOT_BASE + 'kb/' + encodeURIComponent(key) + '/';
  if(!KB_PIN_RE.test(API_BASE)) return API_BASE;
  const personal = (typeof findTheme === 'function') ? findTheme('0') : null;
  const n = personal && personal.number != null ? String(personal.number) : '';
  return /^[1-9]\d*$/.test(n) ? ROOT_BASE + 'kb/' + encodeURIComponent(n) + '/' : ROOT_BASE;
}
function kbViewPath(themeKey, view, opts = {}){
  const base = kbHomePath(themeKey);
  const v = String(view || 'home').toLowerCase();
  if(v === 'documents'){
    return base + 'documents';
  }
  if(v === 'entities'){
    const sp = new URLSearchParams();
    const dockOpen = (opts.dockOpen !== undefined) ? Boolean(opts.dockOpen) : Boolean(typeof entityDockOpen !== 'undefined' && entityDockOpen);
    const dockView = opts.dockView || (typeof WG === 'function' && WG() && typeof WG().getDockView === 'function' ? WG().getDockView() : 'graph');
    if(dockOpen) sp.set('dock', 'open');
    else sp.set('dock', 'closed');
    if(dockView && dockView !== 'graph') sp.set('dockView', dockView);
    const qs = sp.toString();
    return base + 'entities' + (qs ? ('?' + qs) : '');
  }
  return base;
}
window.kbViewPath = kbViewPath;


async function fetchThemes(){
  if(THEME_WORKSPACE){
    renderThemeSelector();
    return;
  }
  if(!isMultiThemeEnabled()){
    // 싱글 테마 모드: 추가 네트워크 왕복(RTT) 완전 배제 (0 RTT & 0 CLS)
    renderThemeSelector();
    return;
  }
  // 멀티 모드: 서버에서 인라인된 테마가 있으면 우선 즉시 렌더링
  if(availableThemes && availableThemes.length){
    renderThemeSelector();
  }
  try{
    // The shared knowledge bases come from the collection /kb (design Section 7). The personal knowledge base of this page stays from the inline list.
    const r = await fetch(rootUrl('kb'), {headers: {Accept: 'application/json'}});
    if(!r.ok) return;
    const data = await r.json();
    const personal = (availableThemes || []).filter(t => t.is_personal);
    const shared = data.knowledge_bases || [];
    if(personal.length || shared.length){
      availableThemes = [...personal, ...shared];
      renderThemeSelector();
    }
  }catch(e){
    console.warn('Failed to fetch themes:', e);
  }
}

function renderThemeSelector(){
  const sel = document.getElementById('kb-select');
  const wrap = document.getElementById('kb-picker-wrap');
  const ctrl = document.getElementById('kb-select-wrap');
  const plainDisplay = document.getElementById('kb-plain-display');
  const plainLabel = document.getElementById('kb-plain-label');
  if(!sel) return;
  if(THEME_WORKSPACE){
    if(wrap){ wrap.style.display = 'inline-flex'; wrap.title = THEME_WORKSPACE.label || ''; }
    if(ctrl) ctrl.style.display = 'none';
    if(plainDisplay) plainDisplay.style.display = 'inline-flex';
    if(plainLabel) plainLabel.textContent = THEME_WORKSPACE.label || '';
    syncPresentationFeatureUI();
    return;
  }

  if(!availableThemes || !availableThemes.length){
    availableThemes = [{id: 0, seq: 0, number: '0', label: tr("ws.bar.kb_default"), description: tr("ws.bar.kb_default_desc"), is_personal: true}];
  }

  const current = findTheme(activeThemeId) || availableThemes[0];
  if(current){
    activeThemeId = getThemeKey(current);
  }

  // 일반 접속 시: 싱글 테마 모드이거나 테마가 1개뿐인 경우 숨김, 멀티 테마일 때 드롭다운 박스 표시
  if(wrap){
    wrap.style.display = (isMultiThemeEnabled() && availableThemes.length > 1) ? 'inline-flex' : 'none';
    wrap.title = tr("ws.bar.kb_title");
  }
  sel.title = tr("ws.bar.kb_title");
  sel.setAttribute('aria-label', tr("nav.kb_select"));
  if(ctrl) ctrl.style.display = 'inline-flex';
  if(plainDisplay) plainDisplay.style.display = 'none';

  const orderedThemes = availableThemes.slice().sort((a, b) => (a && a.is_personal ? 0 : 1) - (b && b.is_personal ? 0 : 1));
  sel.innerHTML = orderedThemes.map(t => {
    const key = getThemeKey(t);
    const label = esc(t.label);
    const lockStr = t.is_public === false ? ' ' + tr("ws.bar.private_suffix") : '';
    return `<option value="${key}" ${key === String(activeThemeId) ? 'selected' : ''}>${label}${lockStr}</option>`;
  }).join('');
  syncPresentationFeatureUI();
}

function isPresentationEnabledForActiveTheme(){
  // Presentations are temporarily sealed for redesign.
  return false;
}

function syncPresentationFeatureUI(){
  const isPresEnabled = isPresentationEnabledForActiveTheme();
  const presTab = document.getElementById('centertab-presentation');
  if(presTab){
    presTab.style.display = isPresEnabled ? 'inline-flex' : 'none';
  }
  if(typeof updatePresentationView === 'function' && typeof centerView !== 'undefined' && centerView === 'presentation'){
    updatePresentationView();
  }
}

function syncThemeSelectorUI(){
  const sel = document.getElementById('kb-select');
  const plainLabel = document.getElementById('kb-plain-label');
  if(sel){
    sel.value = String(activeThemeId);
  }
  const current = findTheme(activeThemeId);
  if(current){
    if(plainLabel) plainLabel.textContent = current.label || tr("ws.bar.kb_default");
  }
  syncPresentationFeatureUI();
}

function renderThemeOptions(selectedId){
  const themes = (availableThemes && availableThemes.length)
    ? availableThemes
    : [{id: 0, seq: 0, number: '0', label: tr("ws.bar.kb_default"), description: tr("ws.bar.kb_default_desc")}];
  const activeId = selectedId !== undefined ? String(selectedId) : String(activeThemeId);
  return themes.map(t => {
    const key = getThemeKey(t);
    const label = esc(t.label);
    const lockStr = t.is_public === false ? ' ' + tr("ws.bar.private_suffix") : '';
    return `<option value="${key}" ${key === activeId ? 'selected' : ''}>${label}${lockStr}</option>`;
  }).join('');
}

async function loadThemeDocuments(){
  // The document data starts again: the first list page (31 documents), the pinned documents, and the hidden documents.
  const main = resetDocStore();
  try{
    // fetch('documents')
    const [d] = await Promise.all([fetchDocuments(docPagerParams(main)), loadDocSideLists()]);
    if(main !== docMainPager) return;
    applyDocPage(main, d);
    rebuildAllDocs();
    renderDocs(document.getElementById('docq') ? document.getElementById('docq').value : '');
    if(activeDoc && typeof renderEnts === 'function') renderEnts();
    if(d && d.format_status){
      window.currentFormatStatus = d.format_status;
      if(typeof renderHome === 'function' && centerView === 'home') renderHome();
    }
    if(allDocs && allDocs.length > 0){
      let docFromUrl = null;
      const routeDocId = (!initialRouteDocDone && INITIAL_ROUTE.docId) ? INITIAL_ROUTE.docId : null;
      try{
        const p = OPEN_ITEM.kind === 'document' ? OPEN_ITEM.id : routeDocId;
        // A deep link to a document that is not on the first page loads the pages up to that document.
        if(p && await ensureDocLoaded(p)){ docFromUrl = p; docScrollToActive = true; }
      }catch(_){}
      if(main !== docMainPager) return;
      if(docFromUrl) renderDocs(document.getElementById('docq') ? document.getElementById('docq').value : '');
      const currentDoc = (typeof curReaderDoc !== 'undefined' && curReaderDoc) || activeDoc;
      const isReaderElementOpen = Boolean(document.getElementById('reader') && document.getElementById('reader').classList.contains('open'));
      const hasDocOpen = Boolean(currentDoc || isReaderElementOpen);
      if(docFromUrl){
        if(!currentDoc || currentDoc !== docFromUrl){
          if(routeDocId && docFromUrl === routeDocId){
            initialRouteDocDone = true;
            if(centerView === 'documents' && !hasDocOpen && typeof openReader === 'function'){
              openReader(routeDocId, false);
            }
          } else if(typeof selectDoc === 'function'){
            selectDoc(docFromUrl);
          } else if(typeof openReader === 'function'){
            openReader(docFromUrl, false);
          }
        }
      } else if(routeDocId){
        initialRouteDocDone = true;
        if(centerView === 'documents' && !hasDocOpen && typeof openReader === 'function'){
          openReader(routeDocId, false);
        }
      } else if(typeof centerView !== 'undefined' && centerView === 'documents' && !hasDocOpen){
        const firstDocId = allDocs[0].id;
        if(typeof openReader === 'function'){
          openReader(firstDocId, false);
        }
      }
    } else if(!initialRouteDocDone && INITIAL_ROUTE.docId){
      initialRouteDocDone = true;
      const currentDoc = (typeof curReaderDoc !== 'undefined' && curReaderDoc) || activeDoc;
      if(centerView === 'documents' && !currentDoc && typeof openReader === 'function'){
        openReader(INITIAL_ROUTE.docId, false);
      }
    }
  }catch(e){
    if(main !== docMainPager) return;
    resetDocStore();
    const dl = document.getElementById('doclist');
    if(dl) dl.innerHTML = (typeof doclistToolbarHtml==='function'?doclistToolbarHtml():'') + '<p class="hint" style="padding:10px">' + tr("ws.list.load_failed") + '</p>';
  }
}

async function reloadThemeData(resetCamera = true){
  const wg = WG();
  if(!wg) return;
  try{
    configureWorkspaceGraph();
    await wg.reload({ resetCamera, resetPolicy: true });
    syncGraphChromeFromController();
  }catch(e){
    console.warn('reloadThemeData failed:', e);
  }
}

async function switchKnowledgeBase(themeId){
  if(!isMultiThemeEnabled()) return;
  const ref = String(themeId ?? '').trim();
  if(!ref) return;
  const themeObj = findTheme(ref);
  const targetId = themeObj ? getThemeKey(themeObj) : ref;
  if(targetId === String(activeThemeId)) return;
  // Navigation between knowledge bases uses paths and preserves the active workspace view (home/reader/entities).
  window.location.assign(kbViewPath(targetId, centerView));
}

// --- 웹 표준 History API 기반 모바일 뒤로가기/내비게이션 관리 ---
let isPoppingHistory = false;
let lastPushedHistory = null;

function getActiveModalName(){
  if(mobileMQ.matches && typeof docDrawerOpen !== 'undefined' && docDrawerOpen){
    return 'docdrawer';
  }
  const r = document.getElementById('reader');
  const gdm = document.getElementById('graphdocmenu');
  if(mobileMQ.matches && r && r.classList.contains('open')){
    return 'reader';
  }
  if((compactMQ.matches || mobileMQ.matches) && (drawerOpen || detailOpen)){
    return 'drawer';
  }
  if(gdm && !gdm.hidden){
    return 'graphdocmenu';
  }
  return null;
}

// --- Workspace single URL (`U7`, `PR-D1`) ---
// The address bar shows the permalink of the open item: `/silvercord/{token}` for a document in the reader and `/entity/{token}` for an entity in the graph view. The path is `address.path` of GET /document and GET /node. The Workspace never writes the retired item routes `/{ns}/read/{doc_id}` and `/{ns}/graph/{entity_id}`.
// Cache of permalink paths by item ID. No key: the address is not loaded yet. Empty string: the item has no address.
const docPermalinkById = new Map();
const nodePermalinkById = new Map();
// The page that boots on `/silvercord/{token}/workspace` or `/entity/{token}` keeps its URL until the address of the open item is known.
let bootItemUrlHold = (OPEN_ITEM.kind === 'document' || OPEN_ITEM.kind === 'entity') && Boolean(OPEN_ITEM.id);
const PERMALINK_PATH_RE = /^\/(silvercord|entity)\/[^/?#]+$/;
function rememberItemAddress(kind, id, address){
  if(!id) return;
  const path = (address && typeof address.path === 'string' && PERMALINK_PATH_RE.test(address.path)) ? address.path : '';
  (kind === 'node' ? nodePermalinkById : docPermalinkById).set(String(id), path);
}
function itemPermalinkPath(kind, id){
  if(!id) return undefined;
  return (kind === 'node' ? nodePermalinkById : docPermalinkById).get(String(id));
}
// An address answer for the item that the Workspace shows now writes the permalink into the current history entry (`replaceState`, no new entry).
function syncItemAddressBar(kind, id){
  if(!id) return;
  const sid = String(id);
  if(kind === 'doc'){
    if(centerView !== 'documents' || String((typeof curReaderDoc !== 'undefined' && curReaderDoc) || activeDoc || '') !== sid) return;
  } else if(centerView !== 'entities' || String(selectedNodeId || '') !== sid){
    return;
  }
  if(String(OPEN_ITEM.id) === sid) bootItemUrlHold = false;
  replaceAppHistory({});
}
function workspaceRouteForState(st){
  if(typeof window === 'undefined') return { url: null, permalink: null };
  const p = window.location.pathname || '/';
  if(p.startsWith('/p/')) return { url: null, permalink: null };
  const onPermalinkPage = p.startsWith('/silvercord/') || p.startsWith('/entity/');
  const stItem = st.centerView === 'documents' ? st.docId : (st.centerView === 'entities' ? st.nodeId : null);
  if(bootItemUrlHold && onPermalinkPage){
    if(!stItem || String(stItem) === String(OPEN_ITEM.id)) return { url: null, permalink: null };
    bootItemUrlHold = false;
  }
  const sp = new URLSearchParams(window.location.search || '');
  sp.delete('view');
  if(st.centerView !== 'entities'){
    sp.delete('layers');
    sp.delete('trail');
    sp.delete('lens');
    sp.delete('anchor');
    sp.delete('pair');
  }
  if(st.centerView !== 'home') sp.delete('post');
  const base = API_BASE.endsWith('/') ? API_BASE : (API_BASE + '/');
  let targetPath = null;
  let permalink = null;
  let pending = false;
  let keepQuery = true;
  if(st.centerView === 'documents'){
    const known = st.docId ? itemPermalinkPath('doc', st.docId) : '';
    if(known){
      permalink = known;
      targetPath = known;
      keepQuery = false;
    } else {
      targetPath = base + 'documents';
      pending = known === undefined;
    }
  } else if(st.centerView === 'entities'){
    const known = st.nodeId ? itemPermalinkPath('node', st.nodeId) : '';
    if(known){
      permalink = known;
      targetPath = known;
    } else {
      targetPath = base + 'entities';
      pending = known === undefined;
    }
  } else if(st.centerView === 'presentation'){
    targetPath = base;
    sp.set('view', 'presentation');
  } else if(st.centerView === 'home'){
    if(/^\/@[^/]+\/(followers|following)\/?$/.test(p) || new URLSearchParams(window.location.search || '').has('post')){
      return { url: null, permalink: null };
    }
    targetPath = base;
  } else {
    return { url: null, permalink: null };
  }
  // The address of the item is not loaded yet: the current URL stays, and syncItemAddressBar() replaces it when GET /document or GET /node answers. A permalink page of another item must not stay in the address bar.
  if(pending && !onPermalinkPage) return { url: null, permalink: null };
  const qs = keepQuery ? sp.toString() : '';
  return { url: targetPath + (qs ? '?' + qs : ''), permalink };
}

function getAppHistorySnapshot(){
  return {
    centerView: centerView || 'home',
    pane: activePane || 'docs',
    modal: getActiveModalName(),
    docId: (typeof curReaderDoc !== 'undefined' && curReaderDoc) || activeDoc || null,
    nodeId: selectedNodeId || null,
  };
}

function pushAppHistory(patch = {}){
  if(isPoppingHistory) return;
  if(typeof window === 'undefined' || !window.history || typeof window.history.pushState !== 'function') return;
  const keepUrl = Boolean(patch && patch.keepUrl);
  const cleanPatch = Object.assign({}, patch);
  delete cleanPatch.keepUrl;
  const base = getAppHistorySnapshot();
  const next = Object.assign({}, base, cleanPatch);
  if(lastPushedHistory &&
     lastPushedHistory.centerView === next.centerView &&
     lastPushedHistory.pane === next.pane &&
     lastPushedHistory.modal === next.modal &&
     lastPushedHistory.docId === next.docId &&
     lastPushedHistory.nodeId === next.nodeId){
    return;
  }
  lastPushedHistory = next;
  const nextRoute = keepUrl ? { url: null, permalink: null } : workspaceRouteForState(next);
  const nextUrl = nextRoute.url;
  const entry = Object.assign({}, next, { permalink: nextRoute.permalink });
  try{
    if(nextUrl) window.history.pushState(entry, '', nextUrl);
    else window.history.pushState(entry, '');
  }catch(_){}
  if(typeof window.gtag === 'function'){
    try{
      let virtPath = '/';
      if(next.modal === 'reader' && next.docId){
        virtPath = '/doc/' + next.docId;
      } else if(next.nodeId){
        virtPath = '/node/' + next.nodeId;
      } else if(next.pane && next.pane !== 'entities'){
        virtPath = '/' + next.pane;
      }
      window.gtag('event', 'page_view', {
        page_title: document.title,
        page_location: window.location.origin + virtPath
      });
    }catch(_){}
  }
}

function replaceAppHistory(patch = {}){
  if(isPoppingHistory) return;
  if(typeof window === 'undefined' || !window.history || typeof window.history.replaceState !== 'function') return;
  const keepUrl = Boolean(patch && patch.keepUrl);
  const cleanPatch = Object.assign({}, patch);
  delete cleanPatch.keepUrl;
  const base = getAppHistorySnapshot();
  const next = Object.assign({}, base, cleanPatch);
  lastPushedHistory = next;
  const nextRoute = keepUrl ? { url: null, permalink: null } : workspaceRouteForState(next);
  const nextUrl = nextRoute.url;
  const entry = Object.assign({}, next, { permalink: nextRoute.permalink });
  try{
    if(nextUrl) window.history.replaceState(entry, '', nextUrl);
    else window.history.replaceState(entry, '');
  }catch(_){}
}

function docWithMostNodes(){
  if(!allDocs || !allDocs.length) return null;
  const counts = new Map();
  const wg = WG();
  const visNodes = wg ? wg.getVisibleNodes() : [];
  for(const n of visNodes){
    if(n.isRemote) continue;
    (n.sources||[]).forEach(docId=>{
      counts.set(docId, (counts.get(docId)||0) + 1);
    });
  }
  let bestDoc = null, maxCount = -1;
  const visibleDocs = allDocs.filter(d => d.hidden !== 1);
  const targetDocs = visibleDocs.length ? visibleDocs : allDocs;
  for(const d of targetDocs){
    const count = counts.get(d.id) || 0;
    if(count > maxCount){
      maxCount = count;
      bestDoc = d;
    }
  }
  return bestDoc ? bestDoc.id : (targetDocs[0]?.id || null);
}

function getRecentDocId(){
  let target = activeDoc || curReaderDoc || lastSelectedDocId;
  if(!target){
    try{
      const saved = getAccountStorage('claireLastDoc');
      if(saved) target = saved;
    }catch(_){}
  }
  if(target && allDocs && allDocs.length){
    const exists = allDocs.find(d => d.id === target && d.hidden !== 1);
    if(exists) return exists.id;
  }
  return null;
}
let searchDebounce = null;
let currentSearchSeq = 0, currentSearchAbort = null;
function cancelServerSearch(){
  if(currentSearchAbort){
    try{ currentSearchAbort.abort(); }catch(_){}
    currentSearchAbort = null;
  }
}
let AUTH_SCOPE='unknown'; let READONLY=true;
let IS_ADMIN=false;
let relFilter = null;
let selectedEdgeIds = new Set();
let showInferredEdges = true, inferredOriginFilter = 'all';
// --- Context panel on demand (design Section 4.5) ---
// The right pane has a width on a wide screen only when a context exists (a document, an entity, or the graph view) and the user did not close it.
let contextUserOpen = true, contextPinned = false;
try{ if(getAccountStorage('claireContextOpen') === 'false') contextUserOpen = false; }catch(_){}
function hasContext(){
  // A form or a result in the panel (ingest, regenerate, research, synthesis) is a context in each view, also in the home view.
  if(contextPinned || selectedNodeId) return true;
  if(centerView === 'home') return false;
  return Boolean(activeDoc || curReaderDoc || centerView === 'entities');
}
function isContextOpen(){ return hasContext() && contextUserOpen; }
function setContextUserOpen(open){
  contextUserOpen = Boolean(open);
  try{ setAccountStorage('claireContextOpen', contextUserOpen ? 'true' : 'false'); }catch(_){}
  if(contextUserOpen && centerView === 'entities' && !selectedNodeId && typeof renderGraphInsights === 'function'){
    renderGraphInsights();
  }
  syncWorkspaceLayout();
}
// The context panel has one close button, #detailclose in its own head. The open buttons (#rctxbtn in the reader head, #gctxbtn on the graph canvas, #botnav-context in the bottom bar of a narrow screen) only open it, and the header bar has none.
function contextOpenButton(){
  for(const id of ['rctxbtn','gctxbtn']){
    const b = document.getElementById(id);
    if(b && !b.hidden && b.getClientRects().length) return b;
  }
  return null;
}
// --- Right-hand #entity-dock state (exclusive to 엔티티 mode) ---
let entityDockOpen = Boolean(
  (INITIAL_ROUTE && (INITIAL_ROUTE.dock === 'open' || INITIAL_ROUTE.dock === 'graph' || INITIAL_ROUTE.nodeId)) ||
  (OPEN_ITEM && OPEN_ITEM.kind === 'entity') ||
  (!compactMQ.matches && !mobileMQ.matches && !(INITIAL_ROUTE && INITIAL_ROUTE.dock === 'closed'))
);
let entityDockWide = false;
try { entityDockWide = localStorage.getItem('claireEntityDockWide') === '1'; } catch (_) {}

const DOCK_ICON_MAXIMIZE_D = 'M9.5 2.5h4v4M13.5 2.5 9 7M6.5 13.5h-4v-4M2.5 13.5 7 9';
const DOCK_ICON_RESTORE_D = 'M9 7h4V3M9 7l4.5-4.5M7 9H3v4M7 9l-4.5 4.5';

function setDockWidthToggleIcon(maximized){
  const svg = document.getElementById('dock-maximize-toggle-icon');
  if(!svg) return;
  let path = svg.querySelector('path');
  if(!path){
    path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    svg.replaceChildren(path);
  }
  path.setAttribute('d', maximized ? DOCK_ICON_RESTORE_D : DOCK_ICON_MAXIMIZE_D);
}

function syncEntityDockUI(){
  const isNarrow = compactMQ.matches || mobileMQ.matches;
  const dockEl = document.getElementById('entity-dock');
  const docsEl = document.getElementById('docs');
  const entwsEl = document.getElementById('entity-workspace');
  const toggleBtn = document.getElementById('toggle-entity-dock-btn');
  const toggleLbl = document.getElementById('toggle-entity-dock-label');
  const widthBtn = document.getElementById('dock-maximize-toggle');
  const onGraph = (centerView === 'entities');
  const maximized = onGraph && entityDockOpen && entityDockWide;
  document.body.classList.toggle('entity-dock-open', onGraph && entityDockOpen);
  document.body.classList.toggle('entity-dock-closed', !onGraph || !entityDockOpen);
  document.body.classList.toggle('entity-dock-maximized', maximized);
  if(dockEl){
    const visible = onGraph && entityDockOpen;
    dockEl.setAttribute('aria-hidden', visible ? 'false' : 'true');
    dockEl.inert = !visible;
    if((isNarrow || maximized) && visible){
      dockEl.setAttribute('role', 'dialog');
      dockEl.setAttribute('aria-modal', 'true');
    } else {
      dockEl.removeAttribute('role');
      dockEl.removeAttribute('aria-modal');
    }
  }
  if(onGraph && maximized){
    if(docsEl){ docsEl.setAttribute('aria-hidden', 'true'); docsEl.inert = true; }
    if(entwsEl){ entwsEl.setAttribute('aria-hidden', 'true'); entwsEl.inert = true; }
  } else if(onGraph){
    if(entwsEl){ entwsEl.setAttribute('aria-hidden', 'false'); entwsEl.inert = false; }
  }
  if(toggleBtn){
    toggleBtn.setAttribute('aria-pressed', (onGraph && entityDockOpen) ? 'true' : 'false');
    if(toggleLbl) toggleLbl.textContent = tr((onGraph && entityDockOpen) ? 'ws.dock.close' : 'ws.dock.open');
  }
  if(widthBtn){
    const titleText = tr(entityDockWide ? 'ws.dock.restore_title' : 'ws.dock.maximize_title');
    widthBtn.setAttribute('aria-pressed', entityDockWide ? 'true' : 'false');
    widthBtn.setAttribute('title', titleText);
    widthBtn.setAttribute('aria-label', titleText);
    setDockWidthToggleIcon(entityDockWide);
  }
}

function refitGraphAfterDockResize(forceFit = true){
  const wg = WG();
  if(wg && typeof wg.refitForDockResize === 'function'){
    wg.refitForDockResize(forceFit);
    rememberGraphCamera();
  } else {
    relayoutPreservingCamera();
  }
}

function scheduleGraphRefitAfterDockResize(forceFit = true){
  refitGraphAfterDockResize(forceFit);
  requestAnimationFrame(() => {
    refitGraphAfterDockResize(forceFit);
    requestAnimationFrame(() => {
      refitGraphAfterDockResize(forceFit);
    });
  });
  setTimeout(() => {
    refitGraphAfterDockResize(forceFit);
  }, 240);
}

function restoreEntityDockIfMaximized(){
  if(!entityDockWide) return false;
  entityDockWide = false;
  try { localStorage.setItem('claireEntityDockWide', '0'); } catch (_) {}
  syncEntityDockUI();
  syncWorkspaceLayout();
  scheduleGraphRefitAfterDockResize(true);
  return true;
}

function openEntityDock(opts = {}){
  entityDockOpen = true;
  if(opts && opts.dockView){
    const wg = WG();
    if(wg && typeof wg.setDockView === 'function') wg.setDockView(opts.dockView);
  }
  syncEntityDockUI();
  syncWorkspaceLayout();
  requestAnimationFrame(() => {
    relayoutPreservingCamera();
    if(opts && opts.focusNodeId){
      const wg = WG();
      if(wg && typeof wg.focusEntity === 'function') wg.focusEntity(opts.focusNodeId);
    }
  });
}
function closeEntityDock(){
  entityDockOpen = false;
  if(entityDockWide){
    entityDockWide = false;
    try { localStorage.setItem('claireEntityDockWide', '0'); } catch (_) {}
  }
  syncEntityDockUI();
  syncWorkspaceLayout();
}
function toggleEntityDock(){
  if(entityDockOpen) closeEntityDock();
  else openEntityDock();
}
function toggleEntityDockMaximize(){
  entityDockWide = !entityDockWide;
  try { localStorage.setItem('claireEntityDockWide', entityDockWide ? '1' : '0'); } catch (_) {}
  syncEntityDockUI();
  syncWorkspaceLayout();
  scheduleGraphRefitAfterDockResize(true);
}
function toggleEntwsFilters(){
  const btn = document.getElementById('entws-filter-toggle');
  const drawer = document.getElementById('entws-filter-drawer');
  if(!btn || !drawer) return;
  const next = drawer.hidden;
  drawer.hidden = !next;
  btn.setAttribute('aria-expanded', next ? 'true' : 'false');
}
function openEntitiesWithGraphDock(){
  entityDockOpen = true;
  setCenterView('entities');
  const wg = WG();
  if(wg && typeof wg.setDockView === 'function') wg.setDockView('graph');
  syncEntityDockUI();
  syncWorkspaceLayout();
  requestAnimationFrame(() => { relayoutPreservingCamera(); });
}
window.openEntityDock = openEntityDock;
window.closeEntityDock = closeEntityDock;
window.toggleEntityDock = toggleEntityDock;
window.toggleEntityDockMaximize = toggleEntityDockMaximize;
window.restoreEntityDockIfMaximized = restoreEntityDockIfMaximized;
window.toggleEntwsFilters = toggleEntwsFilters;
window.openEntitiesWithGraphDock = openEntitiesWithGraphDock;

function openContextPanel(){
  if(centerView === 'entities'){
    openEntityDock();
    return;
  }
  const opener = document.activeElement;
  if(compactMQ.matches || mobileMQ.matches){
    if(drawerOpen || detailOpen) return;
    openDrawer();
  }else{
    if(!hasContext()) return;
    setContextUserOpen(true);
  }
  // The open button hides when the panel opens; the focus goes into the panel and not to the page body.
  if(opener && opener.hidden){
    const dc = document.getElementById('detailclose');
    if(dc) dc.focus();
  }
}
function closeContextPanel(){
  if(centerView === 'entities'){
    closeEntityDock();
    return;
  }
  if(compactMQ.matches || mobileMQ.matches){ closeDrawer(true); return; }
  const dp = document.getElementById('detailpane');
  const hadFocus = Boolean(dp && dp.contains(document.activeElement));
  setContextUserOpen(false);
  if(hadFocus){
    const target = contextOpenButton() || paneEls[activePane];
    if(target) target.focus();
  }
}
// --- List pane: always open on desktop and tablet; mobile uses the slide-over drawer (ignore legacy claireListOpen storage). ---
let listPaneOpen = true, lastListMode = null;
function toggleListPane(){
  if(mobileMQ.matches){ toggleDocDrawer(); }
}

const paneEls = {
  get docs(){ return document.getElementById('docs'); },
  get entities(){ return document.getElementById('netwrap'); }
};
const paneTabs = {
  get docs(){ return document.getElementById('tab-docs'); },
  get entities(){ return document.getElementById('tab-graph') || document.getElementById('tab-docs'); }
};

const panel = document.getElementById('panel');
function canWrite(){ return AUTH_SCOPE==='owner'; }
function canIngest(){ return AUTH_SCOPE==='owner' || AUTH_SCOPE==='write'; }
function isThemeWorkspace(){ return KB_KIND === 'theme' && Boolean(THEME_WORKSPACE); }
function isSharedWorkspace(){ return KB_KIND === 'shared'; }
function canReview(){
  if(isThemeWorkspace()) return false;
  if(isSharedWorkspace()) return !KB_ARCHIVED && canWrite() && KB_CAPS.has('review');
  return canWrite();
}
function canCurate(){
  if(isThemeWorkspace()) return false;
  if(isSharedWorkspace()) return !KB_ARCHIVED && canWrite() && KB_CAPS.has('curate');
  return canWrite();
}
function canMaintain(){
  if(isThemeWorkspace()) return false;
  if(isSharedWorkspace()) return !KB_ARCHIVED && canIngest() && KB_CAPS.has('maintain');
  return canIngest();
}
function canRemove(){
  if(isThemeWorkspace()) return false;
  if(isSharedWorkspace()) return !KB_ARCHIVED && canWrite() && KB_CAPS.has('remove');
  return canWrite();
}
function canDocumentMerge(){
  if(isThemeWorkspace()) return false;
  if(isSharedWorkspace()) return !KB_ARCHIVED && canWrite() && KB_CAPS.has('document_merge');
  return false;
}
function canDirectIngest(){
  if(isThemeWorkspace() || isSharedWorkspace()) return false;
  return canIngest();
}
function canOneStopSharedIngest(){
  return isSharedWorkspace() && !KB_ARCHIVED && canIngest() && KB_CAPS.has('contribute_direct');
}
function hasApiProvider(){
  return !(window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.isApiProviderAvailable === 'function') || window.ClaireIngestDialogs.isApiProviderAvailable();
}
window.hasApiProvider = hasApiProvider;
window.isThemeWorkspace = isThemeWorkspace;
window.isSharedWorkspace = isSharedWorkspace;
window.canReview = canReview;
window.canCurate = canCurate;
window.canMaintain = canMaintain;
window.canRemove = canRemove;
window.canDocumentMerge = canDocumentMerge;
window.canDirectIngest = canDirectIngest;
window.canOneStopSharedIngest = canOneStopSharedIngest;

// `suffixQuery` is a section of the source knowledge base ('read', 'graph'). `permalinkPath` (`address.path` of the item) takes precedence: the item routes under `/kb/{n}/` are retired (`PR-D1`). A document permalink opens the Workspace of the source knowledge base through `/silvercord/{token}/workspace`; `/entity/{token}` opens the graph of the entity.
function themeSourceKbBannerHtml(kbNumber, kbLabel, suffixQuery, permalinkPath){
  if(!isThemeWorkspace() || !kbNumber) return '';
  const hasPermalink = typeof permalinkPath === 'string' && PERMALINK_PATH_RE.test(permalinkPath);
  const href = hasPermalink ? (permalinkPath.startsWith('/silvercord/') ? permalinkPath + '/workspace' : permalinkPath) : rootUrl('kb/' + encodeURIComponent(kbNumber) + '/' + (suffixQuery || ''));
  const label = kbLabel || ('#' + kbNumber);
  return '<div class="claire-note theme-source-banner" data-theme-source-kb="' + esc(String(kbNumber)) + '">' +
    '<span>' + esc(tr('ws.theme.readonly_source_prefix')) + ' <strong>' + esc(label) + '</strong></span> ' +
    '<a class="claire-btn claire-btn-sm sec" href="' + esc(href) + '">' + esc(tr('ws.theme.open_source_kb')) + '</a>' +
    '</div>';
}
window.themeSourceKbBannerHtml = themeSourceKbBannerHtml;

function findThemeDocMeta(docId){
  if(!docId) return null;
  const fromMap = (typeof docById !== 'undefined' && docById) ? docById.get(docId) : null;
  if(fromMap && fromMap.kb_number) return fromMap;
  if(Array.isArray(allDocs)){
    const found = allDocs.find(d => d && d.id === docId && d.kb_number);
    if(found) return found;
  }
  if(typeof curReaderDocData !== 'undefined' && curReaderDocData && curReaderDocData.id === docId && curReaderDocData.kb_number){
    return curReaderDocData;
  }
  if(Array.isArray(srcDocsAll)){
    const fromSrc = srcDocsAll.find(d => d && d.id === docId && d.kb_number);
    if(fromSrc) return fromSrc;
  }
  if(currentNodeData && currentNodeData.kb_number && Array.isArray(currentNodeData.documents)){
    const hit = currentNodeData.documents.find(d => d && d.id === docId);
    if(hit) return { id: docId, kb_number: currentNodeData.kb_number, kb_label: currentNodeData.kb_label || '' };
  }
  return null;
}
window.findThemeDocMeta = findThemeDocMeta;

// 함수로 둔 이유: READONLY 는 /whoami 가 비동기로 확정하므로, 호출 시점 기준으로
// 종합 안내 줄을 넣을지 뺄지 판단해야 한다(고정 문자열이면 초기 로드 시점 값에 박제됨).
function personalKbCardHtml(){
  if(!canWrite() || isThemeWorkspace()) return '';
  return '<div class="claire-card" id="ctx-personal-kb-card" style="margin-top:12px"><div class="claire-card-head"><h3><span data-icon="folder"></span> ' + esc(tr('ws.kb.personal_kb_title')) + '</h3><a class="claire-btn claire-btn-sm" href="/settings/kb">' + esc(tr('ws.kb.personal_kb_manage')) + '</a></div></div>';
}
function defaultHint(){
  const synthLine = canWrite()
    ? '• ' + tr('ws.hint.synth') + '<br>'
    : '';
  return '<p class="hint">'+tr('ws.hint.click_node')+'<br><br>'+synthLine+
    '• '+tr('ws.hint.hover', { seconds: NODE_POP_DELAY_MS/1000 })+'<br>'+
    '• '+tr('ws.hint.source_pick')+' <b><span data-icon="book"></span></b><br>'+
    '• '+tr('ws.hint.theme')+' <b><span data-icon="moon"></span>/<span data-icon="sun"></span></b></p>' + personalKbCardHtml();
}
if(panel) panel.innerHTML = defaultHint();

// --- 노드 hover 및 모바일 탭 요약 팝업(마우스/탭 위치) — fetch 없이 모델 데이터만 쓴다 ---
// #net 위 mousemove 로 커서 좌표를 추적해 둔다.
let mouseXY={x:0,y:0};
function canShowNodePop(id){
  const isMobile = (compactMQ && compactMQ.matches) || (mobileMQ && mobileMQ.matches);
  if(document.body.classList.contains('detail-open') || document.body.classList.contains('reader-open') || document.body.classList.contains('drawer-open')) return false;
  if(isMobile && (drawerOpen || detailOpen)) return false;
  return true;
}
window.addEventListener('pointerdown', e=>{
  const np = document.getElementById('nodepop');
  if(np && np.style.display!=='none' && !np.contains(e.target) && !e.target.closest('#net')){
    hideNodePop();
  }
}, {passive:true});
const netEl = document.getElementById('net');
if(netEl) netEl.addEventListener('mousemove', e=>{ mouseXY.x=e.clientX; mouseXY.y=e.clientY; });
const nodepop = document.getElementById('nodepop');
let popReqId=null;        // 현재 팝업이 다루는 노드 id — 늦게 온 fetch 응답(stale) 무시용
let popExpandTimer=null;  // '좀 더 기다리면' 출처 문서를 펼치는 타이머
// id 의 요약 팝업을 (x,y) 위치에 띄운다. 좌표 생략 시 #net 의 커서 추적값(mouseXY) 사용
// → 그래프 hover 는 좌표 없이, 우측 '이 문서의 노드' hover 는 버튼 진입 좌표를 넘긴다.
// 1단계: 클라 데이터(이름·타입·연결수+관찰 첫 줄)로 즉시. 2단계: node fetch 로 관찰 3개.
// 3단계: 더 끌면 출처 문서 1건(제목+글)을 덧붙인다(점진적 공개, 사용자 요구).
function showNodePop(id, x, y){
  if(!canShowNodePop(id)){ hideNodePop(); return; }
  const wg = WG();
  const n = wg ? wg.getNodeById(id) : null;
  if(!n){ hideNodePop(); return; }
  popReqId=id; clearTimeout(popExpandTimer);
  const px = x==null?mouseXY.x:x, py = y==null?mouseXY.y:y;
  nodepop.dataset.x=px; nodepop.dataset.y=py;   // fetch 보강 후 재배치에 쓰려고 보관
  const c=TYPE_COLORS[n.group]||'#8b949e';
  const isMobile = (compactMQ && compactMQ.matches) || (mobileMQ && mobileMQ.matches);
  const head='<div class=phead><div><b>'+esc(n.label)+'</b> <span class=pt>'+esc(n.group||'')+'</span></div>'+
    '<button type="button" class=pclose onclick="event.stopPropagation();hideNodePop()" aria-label="' + tr("common.action.close") + '">✕</button></div>'+
    '<div class=pt><i style="background:'+c+'"></i>'+tr('ws.node.connections', { count: n.degree||0 })+'</div>';
  const foot=isMobile?'<div class=pact><button type="button" onclick="event.stopPropagation();hideNodePop();openDetailPane()">' + tr("ws.node.more_details") + '</button></div>':'';
  nodepop.innerHTML=head+(n.obs?'<div class=po>'+esc(n.obs)+'</div>':'')+foot;
  nodepop.style.display='block';
  positionPop(px, py);                  // 표시 후(폭/높이 확정) 화면 밖으로 안 나가게 배치
  const nodeKbNum = n.kbNumber || n.kb_number || '';
  if(isThemeWorkspace() && !nodeKbNum) return;
  const nodePopUrl = (isThemeWorkspace() && nodeKbNum)
    ? rootUrl('kb/' + encodeURIComponent(nodeKbNum) + '/node?id=' + encodeURIComponent(id) + '&docs=brief')
    : apiUrl('node?id=' + encodeURIComponent(id) + '&docs=brief');
  fetch(nodePopUrl).then(r=>r.json()).then(d=>{
    if(!canShowNodePop(id) || popReqId!==id || nodepop.style.display==='none' || !d || d.error) return;  // 이미 떠났거나 상세 열렸으면 무시
    const obs=(d.observations||[]).slice(0,3);   // 관찰 최대 3개(설명이 너무 적던 문제)
    const base=head + obs.map(o=>'<div class=po>'+esc((o||'').slice(0,200))+'</div>').join('');
    nodepop.innerHTML=base+foot; positionPop(+nodepop.dataset.x, +nodepop.dataset.y);
    const docs=d.documents||[];
    if(docs.length){                    // 좀 더 머물면 출처 문서 1건을 덧붙임
      popExpandTimer=setTimeout(()=>{
        if(!canShowNodePop(id) || popReqId!==id || nodepop.style.display==='none') return;
        nodepop.innerHTML=base+popSource(docs[0])+foot;
        positionPop(+nodepop.dataset.x, +nodepop.dataset.y);
      }, 1400);
    }
  }).catch(()=>{});
}
// 팝업 하단의 출처 문서 한 건 — 제목 + 요약 일부. (GET /node?docs=brief has no detail text.)
function popSource(d){
  const body=((d.summary||'').replace(/\s+/g,' ').trim());
  return '<div class=psrc><div class=ptt><span data-icon="doc"></span> '+esc(d.title||tr("home.recent.untitled"))+'</div>'+
    (body?'<div class=psb>'+esc(body.slice(0,240))+(body.length>240?'…':'')+'</div>':'')+'</div>';
}
function positionPop(x, y){
  const pad=14, pw=nodepop.offsetWidth || 280, ph=nodepop.offsetHeight || 120;
  let nx=x+pad, ny=y+pad;
  const isMobile = (compactMQ && compactMQ.matches) || (mobileMQ && mobileMQ.matches);
  if(isMobile){
    if(nx + pw > window.innerWidth - 8){
      nx = Math.max(12, window.innerWidth - pw - 12);
    }
    if(ny + ph > window.innerHeight - 56){
      ny = Math.max(50, y - pad - ph);
    }
  } else {
    if(nx+pw > window.innerWidth-4) nx=x-pad-pw;     // 오른쪽 넘치면 커서 왼쪽으로
    if(ny+ph > window.innerHeight-4) ny=y-pad-ph;    // 아래 넘치면 커서 위로
  }
  nodepop.style.left=Math.max(4,nx)+'px'; nodepop.style.top=Math.max(4,ny)+'px';
}
function hideNodePop(){
  clearTimeout(hoverTimer); hoverTimer=null;
  popReqId=null; clearTimeout(popExpandTimer); popExpandTimer=null;
  if(nodepop) nodepop.style.display='none';
}

function cssToken(name, fallback){
  if(typeof getComputedStyle !== 'function' || typeof document === 'undefined' || !document.documentElement) return fallback;
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

function inferredRuleLabel(ruleId){
  const r = String(ruleId || '');
  if(r === 'RULE_SYMMETRY') return tr('ws.graph.edge_proof_rule_symmetry');
  if(r === 'RULE_TRANSITIVE_2HOP') return tr('ws.graph.edge_proof_rule_transitive_2hop');
  if(r === 'RULE_TRANSITIVE_3HOP') return tr('ws.graph.edge_proof_rule_transitive_3hop');
  return r || tr('ws.graph.edge_proof_inferred');
}

function edgeHoverTitle(e){
  if(!e) return '';
  const base = e.label ? String(e.label) : '';
  if(!e.inferred) return base;
  const badge = tr('ws.graph.inferred_badge', { rule: inferredRuleLabel(e.rule_id || e.ruleId) });
  const parts = [];
  if(base) parts.push(base);
  parts.push(badge);
  if(e.contradiction_group_id || e.contradictionGroupId) parts.push(tr('ws.graph.edge_proof_contradiction'));
  return parts.join(' · ');
}

function syncColorSchemeBtn(){ const b=document.getElementById('color-scheme-btn');
  if(!b) return;
  const ic=b.querySelector('[data-icon]')||b;
  ic.setAttribute('data-icon', curColorScheme()==='dark'?'sun':'moon'); }
function syncColorSchemeMeta(scheme){
  const meta = document.querySelector('meta[name="color-scheme"]');
  if(!meta) return;
  meta.setAttribute('content', scheme === 'dark' ? 'dark' : scheme === 'light' ? 'light' : 'light dark');
}
function onColorSchemeChanged(next){
  const scheme = (next === 'dark' || next === 'light') ? next : curColorScheme();
  activeGraphTheme = resolveGraphTheme(scheme);
  const presFrame = document.getElementById('presentation-frame');
  if(presFrame && presFrame.contentWindow){
    try{ presFrame.contentWindow.postMessage({type: 'cb-theme-change', theme: scheme}, '*'); }catch(_){}
  }
  const wg = WG();
  if(wg) wg.onThemeChanged();
  if(typeof drawHomeMiniMap === 'function' && centerView === 'home') drawHomeMiniMap();
}
window.__CLAIRE_ON_COLOR_SCHEME_CHANGE = onColorSchemeChanged;
function toggleColorScheme(){
  if(window.ClaireAppBar && typeof window.ClaireAppBar.toggleColorScheme === 'function'){
    return window.ClaireAppBar.toggleColorScheme();
  }
  const next = curColorScheme()==='dark'?'light':'dark';
  document.documentElement.setAttribute('data-color-scheme', next);
  syncColorSchemeMeta(next);
  try{ localStorage.setItem('claireColorScheme', next); }catch(e){}
  syncColorSchemeBtn();
  onColorSchemeChanged(next);
  return next;
}

function relayout(force=false){
  const wg = WG();
  if(wg) wg.relayout(force);
}
if(window.ResizeObserver && document.getElementById('net')){
  new ResizeObserver(()=>relayout()).observe(document.getElementById('net'));
}
window.addEventListener('resize', ()=>relayout());
window.addEventListener('orientationchange', ()=>setTimeout(()=>relayout(), 300));

function graphAnimation(value=true){ return reducedMotionMQ.matches ? false : value; }
function rememberGraphCamera(){
  const wg = WG();
  const eng = wg && wg.getEngine();
  if(!eng) return;
  const el = document.getElementById('net');
  if(!el || el.clientWidth <= 0 || el.clientHeight <= 0) return;
  graphCamera = { position: eng.getViewPosition(), scale: eng.getScale() };
}
function relayoutPreservingCamera(){
  const wg = WG();
  if(wg) wg.relayoutPreservingCamera();
  rememberGraphCamera();
}
function syncWorkspaceLayout(){
  document.body.dataset.activePane=activePane;
  document.body.dataset.centerView=centerView;
  paneNames.forEach(name=>{
    const selected=name===activePane;
    const tab=paneTabs[name];
    if(tab){
      tab.setAttribute('aria-selected', selected?'true':'false');
      tab.tabIndex=selected?0:-1;
    }
    const el=paneEls[name];
    if(el){
      if(mobileMQ.matches){
        const isDocDrawerOpen = (name === 'docs' && typeof docDrawerOpen !== 'undefined' && docDrawerOpen);
        el.setAttribute('aria-hidden', (selected || isDocDrawerOpen)?'false':'true');
        el.inert=!(selected || isDocDrawerOpen);
      }else{
        el.setAttribute('aria-hidden','false');
        el.inert=false;
      }
    }
  });
  const isMobileOrCompact = compactMQ.matches || mobileMQ.matches;
  const isDrawerActive = isMobileOrCompact && (drawerOpen || detailOpen);
  document.body.classList.toggle('detail-open', isMobileOrCompact && detailOpen);
  document.body.classList.toggle('drawer-open', isDrawerActive);
  const menuBtn = document.getElementById('tab-menu');
  if(menuBtn) menuBtn.setAttribute('aria-expanded', (isMobileOrCompact && drawerOpen)?'true':'false');

  const dp = document.getElementById('detailpane');
  let detailVisible = false;
  if(dp){
    if(compactMQ.matches || mobileMQ.matches){
      dp.setAttribute('aria-hidden', isDrawerActive?'false':'true');
      dp.inert=!isDrawerActive;
      detailVisible = isDrawerActive;
    }else{
      dp.setAttribute('aria-hidden','false');
      dp.inert=false;
      detailVisible = true;
    }
  }

  // Wide screens: the context panel has a width only when it is open, and the list pane stays open.
  const wide = !isMobileOrCompact, ctxOpen = isContextOpen();
  document.body.classList.toggle('ctx-closed', wide && !ctxOpen);
  document.body.classList.remove('list-closed');
  if(dp && wide){
    dp.setAttribute('aria-hidden', ctxOpen ? 'false' : 'true');
    dp.inert = !ctxOpen;
  }
  // The open buttons of the context panel show only while the panel (the drawer on a narrow screen) is closed and a context exists. The panel closes only with #detailclose.
  const ctxShown = wide ? ctxOpen : isDrawerActive;
  ['rctxbtn','gctxbtn'].forEach(id => {
    const b = document.getElementById(id);
    if(b) b.hidden = ctxShown || !hasContext();
  });
  const onHome = (centerView === 'home');
  const docsPane = document.getElementById('docs');
  const docOpenNarrow = !onHome && mobileMQ.matches && typeof docDrawerOpen !== 'undefined' && docDrawerOpen;
  const ctxOpenNarrow = !onHome && mobileMQ.matches && isDrawerActive;
  if(docsPane){
    if(onHome){
      docsPane.setAttribute('aria-hidden', 'true');
      docsPane.inert = true;
    }else if(!mobileMQ.matches){
      docsPane.setAttribute('aria-hidden', 'false');
      docsPane.inert = false;
    }
    if(docOpenNarrow){
      docsPane.setAttribute('role', 'dialog');
      docsPane.setAttribute('aria-modal', 'true');
    }else{
      docsPane.removeAttribute('role');
      docsPane.removeAttribute('aria-modal');
    }
  }
  if(dp){
    if(onHome){
      dp.setAttribute('aria-hidden', 'true');
      dp.inert = true;
    }
    if(ctxOpenNarrow){
      dp.setAttribute('role', 'dialog');
      dp.setAttribute('aria-modal', 'true');
    }else{
      dp.removeAttribute('role');
      dp.removeAttribute('aria-modal');
    }
  }
  const cw = document.getElementById('centerwrap');
  if(cw) cw.inert = Boolean(docOpenNarrow || ctxOpenNarrow);
  ['home','documents','entities'].forEach(name => {
    const b = document.getElementById('botnav-' + name);
    if(!b) return;
    if(centerView === name) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
  const bList = document.getElementById('botnav-list');
  if(bList){
    bList.hidden = onHome;
    bList.disabled = onHome;
    bList.setAttribute('aria-expanded', docOpenNarrow ? 'true' : 'false');
  }
  const bCtx = document.getElementById('botnav-context');
  if(bCtx){
    bCtx.hidden = onHome;
    bCtx.disabled = onHome;
    bCtx.setAttribute('aria-controls', centerView === 'entities' ? 'entity-dock' : 'detailpane');
    bCtx.setAttribute('aria-expanded', centerView === 'entities' ? (entityDockOpen ? 'true' : 'false') : (ctxOpenNarrow ? 'true' : 'false'));
  }
  syncEntityDockUI();
  if(onHome){
    const wg = WG();
    if(wg && typeof wg.drawHomeMiniMap === 'function') drawHomeMiniMap();
  } else {
    const wg = WG();
    if(wg && typeof wg.stopHomeMiniMapLoop === 'function') wg.stopHomeMiniMapLoop();
  }
  if(centerView === 'entities'){
    const wg = WG();
    if(wg && typeof wg.renderEntityWorkspace === 'function') wg.renderEntityWorkspace(currentNodeData && currentNodeData.id === selectedNodeId ? currentNodeData : null);
    if(entityDockOpen){
      requestAnimationFrame(()=>{ relayoutPreservingCamera(); applyTouchMode(); });
    }
  } else if(activePane==='entities'){
    requestAnimationFrame(()=>{ relayoutPreservingCamera(); applyTouchMode(); });
  }
}
function revealWorkspace(name, focusTab=false, pushHist=true){
  hideNodePop();
  if(!paneNames.includes(name)) return;
  if(activePane==='entities' && !netBusy) rememberGraphCamera();
  if(pushHist && activePane !== name) pushAppHistory({ centerView: name === 'entities' ? 'entities' : centerView, pane: name, modal: null });
  activePane=name;
  const r=document.getElementById('reader');
  if(r && r.classList.contains('open') && typeof closeReader==='function') closeReader();
  if(name==='entities'){
    setCenterView('entities', { pushHistory: pushHist });
    if(!graphCamera && !activeDoc){
      fitGraphContext();
    }
  }
  if(name==='docs'){
    docSearchActive=false;
    const q=document.getElementById('docq');
    if(q && q.value){ q.value=''; }
    renderDocs('');
  }
  detailOpen=false;
  drawerOpen=false;
  detailReturnFocus=null;
  if(name!=='entities') closeGraphDocPicker();
  closeToolsMenu();
  syncWorkspaceLayout();
  if(focusTab && mobileMQ.matches && paneTabs[name]) paneTabs[name].focus();
}
function openDetailPane(){
  hideNodePop();
  detailReturnFocus=document.activeElement;
  detailOpen=true;
  drawerOpen=true;
  contextPinned=true;
  contextUserOpen=true;
  if((compactMQ.matches || mobileMQ.matches)) pushAppHistory({ modal: 'drawer' });
  closeGraphDocPicker();
  syncWorkspaceLayout();
}
function closeDetailPane(){
  if(typeof window !== 'undefined' && window.history && window.history.state && window.history.state.modal === 'drawer' && !isPoppingHistory){
    window.history.back();
    return;
  }
  hideNodePop();
  detailOpen=false;
  drawerOpen=false;
  syncWorkspaceLayout();
  let target=detailReturnFocus && detailReturnFocus.isConnected ? detailReturnFocus : null;
  if(!target) target=contextOpenButton() || paneEls[activePane];
  detailReturnFocus=null;
  replaceAppHistory({ modal: getActiveModalName() });
  requestAnimationFrame(()=>{ if(target) target.focus(); });
}
let pendingDrawerFocus = false, docDrawerReturnFocus = null, pendingDocDrawerFocus = false;
function openDrawer(pushHist=true){
  hideNodePop();
  let replacedModal = false;
  if(mobileMQ.matches && typeof docDrawerOpen !== 'undefined' && docDrawerOpen){
    docDrawerOpen = false;
    docDrawerReturnFocus = null;
    pendingDocDrawerFocus = false;
    document.body.classList.remove('docdrawer-open');
    if(typeof window !== 'undefined' && window.history && window.history.state && window.history.state.modal === 'docdrawer'){
      replaceAppHistory({ modal: 'drawer' });
      replacedModal = true;
    }
  }
  detailReturnFocus=document.activeElement;
  drawerOpen=true;
  detailOpen=true;
  if(pushHist && !replacedModal && (compactMQ.matches || mobileMQ.matches)) pushAppHistory({ modal: 'drawer' });
  closeGraphDocPicker();
  syncWorkspaceLayout();
  if(mobileMQ.matches){
    requestAnimationFrame(()=>{
      const dp = document.getElementById('detailpane');
      if((drawerOpen || detailOpen) && dp && !dp.contains(document.activeElement)){
        const dc = document.getElementById('detailclose') || dp;
        dc.focus();
      }
    });
  }
}
function closeDrawer(focus=false){
  const restoreFocus = (typeof focus === 'object' && focus !== null) ? focus.restoreFocus !== false : Boolean(focus);
  if(typeof window !== 'undefined' && window.history && window.history.state && window.history.state.modal === 'drawer' && !isPoppingHistory){
    pendingDrawerFocus = restoreFocus;
    window.history.back();
    return;
  }
  const shouldFocus = restoreFocus || pendingDrawerFocus;
  pendingDrawerFocus = false;
  hideNodePop();
  drawerOpen=false;
  detailOpen=false;
  syncWorkspaceLayout();
  let target=detailReturnFocus && detailReturnFocus.isConnected ? detailReturnFocus : null;
  if(!target) target=mobileMQ.matches ? (document.getElementById('botnav-context') || contextOpenButton() || paneEls[activePane]) : (contextOpenButton() || paneEls[activePane]);
  detailReturnFocus=null;
  replaceAppHistory({ modal: getActiveModalName() });
  if(shouldFocus && target) requestAnimationFrame(()=>target.focus());
}
let docDrawerOpen = false;
function openDocDrawer(pushHist=true){
  hideNodePop();
  let replacedModal = false;
  if(mobileMQ.matches && (drawerOpen || detailOpen)){
    drawerOpen = false;
    detailOpen = false;
    detailReturnFocus = null;
    pendingDrawerFocus = false;
    if(typeof window !== 'undefined' && window.history && window.history.state && window.history.state.modal === 'drawer'){
      replaceAppHistory({ modal: 'docdrawer' });
      replacedModal = true;
    }
  }
  docDrawerReturnFocus = document.activeElement;
  docDrawerOpen = true;
  document.body.classList.add('docdrawer-open');
  const docsEl = document.getElementById('docs');
  if(docsEl){
    docsEl.setAttribute('aria-hidden', 'false');
    docsEl.inert = false;
  }
  const backdrop = document.getElementById('drawerbackdrop');
  if(backdrop) backdrop.setAttribute('aria-hidden', 'false');
  closeGraphDocPicker();
  syncWorkspaceLayout();
  if(pushHist && !replacedModal && mobileMQ.matches) pushAppHistory({ modal: 'docdrawer' });
  if(mobileMQ.matches){
    requestAnimationFrame(()=>{
      if(docDrawerOpen && docsEl && !docsEl.contains(document.activeElement)){
        const f = document.querySelector('#docs #listswitch button, #docclose') || docsEl;
        f.focus();
      }
    });
  }
}
function closeDocDrawer(focus=false){
  const restoreFocus = (typeof focus === 'object' && focus !== null) ? focus.restoreFocus !== false : Boolean(focus);
  const skipHistoryBack = typeof focus === 'object' && focus !== null && focus.skipHistoryBack === true;
  if(!skipHistoryBack && typeof window !== 'undefined' && window.history && window.history.state && window.history.state.modal === 'docdrawer' && !isPoppingHistory){
    pendingDocDrawerFocus = restoreFocus;
    window.history.back();
    return;
  }
  const shouldFocus = restoreFocus || pendingDocDrawerFocus;
  pendingDocDrawerFocus = false;
  hideNodePop();
  docDrawerOpen = false;
  document.body.classList.remove('docdrawer-open');
  const docsEl = document.getElementById('docs');
  if(docsEl && mobileMQ.matches){
    docsEl.setAttribute('aria-hidden', 'true');
    if(activePane !== 'docs') docsEl.inert = true;
  }
  const backdrop = document.getElementById('drawerbackdrop');
  if(backdrop && !drawerOpen && !detailOpen) backdrop.setAttribute('aria-hidden', 'true');
  syncWorkspaceLayout();
  replaceAppHistory({ modal: getActiveModalName() });
  const target = docDrawerReturnFocus && docDrawerReturnFocus.isConnected ? docDrawerReturnFocus : (document.getElementById('botnav-list') || document.getElementById('mobile-doclist-btn'));
  docDrawerReturnFocus = null;
  if(shouldFocus && target) requestAnimationFrame(()=>target.focus());
}
function toggleDocDrawer(){
  if(docDrawerOpen) closeDocDrawer(true);
  else openDocDrawer();
}
function closeAllDrawers(){
  if(docDrawerOpen) closeDocDrawer(true);
  if(drawerOpen || detailOpen) closeDrawer(true);
}
function openGraphFromDrawer(){
  openDocGraph(activeDoc || curReaderDoc || (mobileMQ.matches ? (getRecentDocId() || docWithMostNodes()) : null));
}
function focusMobileSearch(){
  docSearchActive=true;
  const q=document.getElementById('q') || document.getElementById('docq');
  if(q){ q.value=''; onCenterSearchInput(''); q.focus(); }
}
function closeToolsMenu(focus=false){ closeDrawer(focus); }
function graphSelectableDocs(){
  const visible=allDocs.filter(dc=>dc.hidden!==1);
  return visible.filter(dc=>dc.pinned===1).concat(visible.filter(dc=>dc.pinned!==1));
}
function syncGraphDocNav(){
  const pick=document.getElementById('graphdocpick');
  if(!pick) return;
  const dc=activeDoc ? allDocs.find(item=>item.id===activeDoc) : null;
  document.getElementById('graphdoclabel').textContent=dc ? dc.title : tr("ws.graph.all");
  pick.setAttribute('aria-label',dc ? tr('ws.graph.pick_current', { title: dc.title }) : tr('ws.graph.pick_all'));
  const prev=document.getElementById('graphdocprev'), next=document.getElementById('graphdocnext');
  if(prev && next){
    const docs=graphSelectableDocs();
    const current=docs.findIndex(item=>item.id===activeDoc);
    const usable=current>=0 && docs.length>1;
    prev.disabled=!usable; next.disabled=!usable;
    if(usable){
      const prevDoc=docs[(current-1+docs.length)%docs.length];
      const nextDoc=docs[(current+1)%docs.length];
      prev.setAttribute('aria-label',tr('ws.graph.prev_doc', { title: prevDoc.title }));
      next.setAttribute('aria-label',tr('ws.graph.next_doc', { title: nextDoc.title }));
      prev.title=tr('ws.graph.prev_doc', { title: prevDoc.title });
      next.title=tr('ws.graph.next_doc', { title: nextDoc.title });
    }else{
      prev.setAttribute('aria-label',tr("ws.graph.prev"));
      next.setAttribute('aria-label',tr("ws.graph.next"));
      prev.title=tr("ws.graph.prev"); next.title=tr("ws.graph.next");
    }
  }
  const menu=document.getElementById('graphdocmenu');
  if(!menu.hidden) renderGraphDocPicker(document.getElementById('graphdocq').value);
}
// The picker shows the documents that the client knows (the loaded list pages and the pinned documents). When the list has more pages, filter text also asks the server (title or summary), thus a document after the loaded pages can be found.
let docPickTimer = null;
function queryGraphDocPicker(q, filter){
  const seq = ++docPickSeq, main = docMainPager;
  clearTimeout(docPickTimer);
  docPickTimer = setTimeout(async () => {
    try{
      const d = await fetchDocuments(new URLSearchParams({limit: String(LIST_PAGE), hidden: '0', q: q}));
      if(seq !== docPickSeq || main !== docMainPager) return;
      (d.documents || []).forEach(internDoc);
      rebuildAllDocs();
      const menu = document.getElementById('graphdocmenu'), input = document.getElementById('graphdocq');
      if(menu && !menu.hidden && input && input.value === filter) renderGraphDocPicker(filter, true);
    }catch(_){}
  }, 250);
}
function renderGraphDocPicker(filter='', fromServer=false){
  const q=filter.trim().toLowerCase();
  const docs=graphSelectableDocs().filter(dc=>
    !q || ((dc.title||'')+' '+(dc.summary||'')).toLowerCase().includes(q));
  let h='<button id="graphdocall" class="graphdocoption" data-graph-doc=""'+
    (!activeDoc?' aria-current="true"':'')+'>' + tr("ws.graph.all") + '</button>';
  h+=docs.map(dc=>'<button class="graphdocoption" data-graph-doc="'+esc(dc.id)+'"'+
      (dc.id===activeDoc?' aria-current="true"':'')+'>'+
      (dc.pinned===1?'<span data-icon="star" class="filled"></span> ':'')+esc(dc.title||tr("home.recent.untitled"))+
      (dc.source_type?'<small>'+esc(dc.source_type)+'</small>':'')+'</button>').join('');
  const morePages = docMainPager.loaded && docMainPager.next != null;
  if(!docs.length) h+='<div id="graphdocempty">'+((morePages && q && !fromServer) ? tr("ws.graph.searching") : tr("ws.graph.no_results"))+'</div>';
  else if(morePages && !q) h+='<div id="graphdocmore" class="hint">' + tr("ws.graph.older_hint") + '</div>';
  document.getElementById('graphdoclist').innerHTML=h;
  if(morePages && q && !fromServer) queryGraphDocPicker(q, filter);
}
function openGraphDocPicker(pushHist=true){
  const menu=document.getElementById('graphdocmenu'), q=document.getElementById('graphdocq');
  if(drawerOpen || detailOpen){
    closeDrawer(false, false);
  }
  q.value='';
  renderGraphDocPicker();
  menu.hidden=false;
  menu.inert=false;
  menu.setAttribute('aria-hidden','false');
  document.getElementById('graphdocpick').setAttribute('aria-expanded','true');
  if(pushHist) pushAppHistory({ modal: 'graphdocmenu' });
  requestAnimationFrame(()=>q.focus());
}
function closeGraphDocPicker(focus=true){
  if(typeof window !== 'undefined' && window.history && window.history.state && window.history.state.modal === 'graphdocmenu' && !isPoppingHistory){
    window.history.back();
    return;
  }
  const menu=document.getElementById('graphdocmenu');
  if(menu.hidden) return;
  menu.hidden=true;
  menu.inert=true;
  menu.setAttribute('aria-hidden','true');
  document.getElementById('graphdocpick').setAttribute('aria-expanded','false');
  replaceAppHistory({ modal: getActiveModalName() });
  if(focus) requestAnimationFrame(()=>document.getElementById('graphdocpick').focus());
}
function toggleGraphDocPicker(){
  const menu=document.getElementById('graphdocmenu');
  if(menu.hidden) openGraphDocPicker(); else closeGraphDocPicker(true);
}
function chooseGraphDoc(id){
  closeGraphDocPicker();
  setActiveDoc(id||null);
  requestAnimationFrame(()=>document.getElementById('graphdocpick').focus());
}
function stepGraphDoc(delta){
  const docs=graphSelectableDocs();
  const current=docs.findIndex(dc=>dc.id===activeDoc);
  if(current<0 || docs.length<2) return;
  const next=(current+delta+docs.length)%docs.length;
  chooseGraphDoc(docs[next].id);
}
const gdl = document.getElementById('graphdoclist');
if(gdl){
  gdl.addEventListener('click',e=>{
    const button=e.target.closest('[data-graph-doc]');
    if(button) chooseGraphDoc(button.dataset.graphDoc);
  });
}
syncGraphDocNav();
const wt = document.getElementById('worktabs');
if(wt){
  wt.addEventListener('click',e=>{
    const b=e.target.closest('[role=tab]'); if(b && b.dataset.pane) revealWorkspace(b.dataset.pane);
  });
  wt.addEventListener('keydown',e=>{
    const b=e.target.closest('[role=tab]'); if(!b) return;
    let i=paneNames.indexOf(b.dataset.pane);
    if(e.key==='ArrowRight') i=(i+1)%paneNames.length;
    else if(e.key==='ArrowLeft') i=(i+paneNames.length-1)%paneNames.length;
    else if(e.key==='Home') i=0;
    else if(e.key==='End') i=paneNames.length-1;
    else return;
    e.preventDefault(); revealWorkspace(paneNames[i],true);
  });
}
document.addEventListener('pointerdown',e=>{
  const bar=document.getElementById('bar');
  const pane=document.getElementById('detailpane');
  const bnav=document.getElementById('botnav')||document.getElementById('worktabs');
  if((drawerOpen||detailOpen) && pane && (!bar||!bar.contains(e.target)) && (!bnav||!bnav.contains(e.target)) && !pane.contains(e.target)) closeDrawer(false, true);
  const nav=document.getElementById('graphdocnav');
  const gdm=document.getElementById('graphdocmenu');
  if(gdm && !gdm.hidden && nav && !nav.contains(e.target)) closeGraphDocPicker(false, true);
});
// Remove entity selection and restore panel state for the active center view.
function deselectEntity(){
  if(!selectedNodeId) return;
  const shouldBackFromMobileDrawer = Boolean(
    centerView !== 'home' &&
    (compactMQ.matches || mobileMQ.matches) &&
    drawerOpen &&
    !isPoppingHistory &&
    typeof window !== 'undefined' &&
    window.history &&
    window.history.state &&
    window.history.state.modal === 'drawer' &&
    window.history.state.nodeId
  );
  selectedNodeId = null;
  currentNodeData = null;
  contextPinned = false;
  nodeLoadSeq++;
  const wg = WG();
  if(wg) wg.setSelectedNode(null);
  if(typeof closeEntityRow === 'function') closeEntityRow();
  if(centerView === 'entities'){
    if(typeof renderGraphInsights === 'function') renderGraphInsights();
    syncWorkspaceLayout();
  } else if(centerView === 'documents'){
    const returnDocId = (typeof curReaderDoc !== 'undefined' && curReaderDoc) || activeDoc;
    if(returnDocId && typeof loadDocPanel === 'function'){
      loadDocPanel(returnDocId);
    } else {
      const p = document.getElementById('panel');
      if(p && typeof defaultHint === 'function') p.innerHTML = defaultHint();
    }
    syncWorkspaceLayout();
  } else if(centerView === 'home'){
    const p = document.getElementById('panel');
    if(p && typeof defaultHint === 'function') p.innerHTML = defaultHint();
    if(compactMQ.matches || mobileMQ.matches){
      closeDrawer(true);
    } else {
      syncWorkspaceLayout();
    }
  } else {
    const p = document.getElementById('panel');
    if(p && typeof defaultHint === 'function') p.innerHTML = defaultHint();
    syncWorkspaceLayout();
  }
  if(typeof drawHomeMiniMap === 'function' && centerView === 'home') drawHomeMiniMap();
  if(shouldBackFromMobileDrawer){
    window.history.back();
  } else if(centerView !== 'home' && !isPoppingHistory){
    pushAppHistory({ centerView, pane: activePane || 'entities', modal: getActiveModalName(), nodeId: null });
  }
}
window.deselectEntity = deselectEntity;

document.addEventListener('keydown',e=>{
  if(e.key==='Escape'){
    if(document.querySelector('dialog[open]')) return;
    const nodeMenu = document.getElementById('node-manage-menu');
    if(nodeMenu && nodeMenu.style.display !== 'none'){
      closeNodeManageMenu();
      return;
    }
    const aliasCancelBtn = document.getElementById('alias-cancel-btn');
    if(aliasCancelBtn && aliasCancelBtn.style.display !== 'none'){
      cancelAliasSelectMode();
      return;
    }
    const gdm = document.getElementById('graphdocmenu');
    if(gdm && !gdm.hidden){
      closeGraphDocPicker(true, true);
      return;
    }
    if(docDrawerOpen){
      e.preventDefault();
      e.stopImmediatePropagation();
      closeDocDrawer(true);
      return;
    }
    if(centerView === 'entities' && entityDockOpen && entityDockWide){
      e.preventDefault();
      e.stopImmediatePropagation();
      restoreEntityDockIfMaximized();
      return;
    }
    if(selectedNodeId){
      e.preventDefault();
      e.stopImmediatePropagation();
      deselectEntity();
      return;
    }
    if(selectedEdgeIds.size){
      e.preventDefault();
      e.stopImmediatePropagation();
      closeEdgeProofCard();
      return;
    }
    if(drawerOpen||detailOpen){
      e.preventDefault();
      e.stopImmediatePropagation();
      closeDrawer(true, true);
      return;
    }
  }
});
function responsiveChanged(){
  closeToolsMenu();
  if(!mobileMQ.matches && docDrawerOpen) closeDocDrawer();
  syncWorkspaceLayout();
}
mobileMQ.addEventListener('change',responsiveChanged);
compactMQ.addEventListener('change',responsiveChanged);
toolbarMQ.addEventListener('change',responsiveChanged);
syncWorkspaceLayout();

// 단일-pane 그래프는 페이지 스크롤과 경쟁하지 않는다. 그래프 엔진의 포인터 입력이 양방향
// pan·핀치를 처리하도록 touch-action:none을 유지하고, 다른 pane은 inert로 입력을 받지 않는다.
function applyTouchMode(){
  document.querySelectorAll('#net, #net div, #net canvas').forEach(el=>{ el.style.touchAction='none'; });
}
function zoomBtn(dir){
  const wg = WG();
  if(wg) wg.zoomBy(dir);
}
function cameraToNodes(ids){
  const wg = WG();
  const eng = wg && wg.getEngine();
  if(!eng || !ids || !ids.length) return;
  if(ids.length===1) eng.focus(ids[0],{scale:1.2,animation:graphAnimation(true)});
  else eng.fit({nodes:ids,animation:graphAnimation(true)});
}
function fitGraphContext(){
  const wg = WG();
  if(wg) wg.fitContext();
}
function resetGraphCamera(){
  const wg = WG();
  if(wg) wg.resetCamera();
}

let graphInitialized = false;
let graphSuspended = false;
let workspaceGraphConfigured = false;

let openItemDone = false;
let initialRouteDocDone = false;

function syncGraphChromeFromController(){
  const wg = WG();
  const m = wg ? wg.getModel() : null;
  if(!m) return;
  const st = wg.getState();
  curMinDeg = st.minDeg || 0;
  layerMode25D = wg.getElevationMode();
  const btn = document.getElementById('layer25d-btn');
  if(btn) btn.setAttribute('aria-pressed', layerMode25D ? 'true' : 'false');
  const sl = document.getElementById('fslider');
  if(sl){ sl.max = (m.stats && m.stats.maxDegree) || 0; sl.value = curMinDeg; }
  const fmin = document.getElementById('fmin');
  if(fmin) fmin.textContent = curMinDeg;
  updateDegPresets();
  const primaryNodes = wg.getPrimaryNodes();
  const primaryEdges = wg.getPrimaryEdges();
  allTypes = [...new Set(primaryNodes.map(n=>n.group))].sort();
  allRelTypes = [...new Set(primaryEdges.map(e=>e.label).filter(Boolean))].sort();
  renderLegend();
  renderLayerStackLegend();
  renderEntityList();
  if(typeof renderHome === 'function' && centerView === 'home') renderHome();
}

function configureWorkspaceGraph(){
  const wg = WG();
  if(!wg || workspaceGraphConfigured) return;
  workspaceGraphConfigured = true;
  if(layerMode25DUserOverride !== null){
    wg.setElevationMode(layerMode25DUserOverride === true, true);
  }
  wg.configure({
    apiUrl,
    rootUrl,
    tr,
    isThemeWorkspace,
    themeWorkspaceNumber: () => (THEME_WORKSPACE && THEME_WORKSPACE.number) || '',
    currentKbNumber,
    currentAuthScope: () => AUTH_SCOPE,
    canWrite,
    canReview,
    canMaintain,
    getThemeKbFilter: () => themeKbFilter,
    onThemeMemberKbs: list => {
      themeMemberKbs = list;
      loadThemeWorkspaceBar();
    },
    getActiveThemeMeta: () => (typeof findTheme === 'function' ? findTheme(activeThemeId) : null),
    getActiveDoc: () => activeDoc,
    getDocById: id => docById.get(id) || null,
    getCenterView: () => centerView,
    setCenterView: (v, o) => { if(typeof setCenterView === 'function') setCenterView(v, o); },
    getAllRelTypesCount: () => allRelTypes.length,
    getReducedMotion: () => Boolean(reducedMotionMQ && reducedMotionMQ.matches),
    isCompactOrMobile: () => Boolean((compactMQ && compactMQ.matches) || (mobileMQ && mobileMQ.matches)),
    onSetGraphNotice: text => setGraphNotice(text),
    onToast: (msg, tone) => {
      if(window.ClaireUi && typeof window.ClaireUi.toast === 'function') window.ClaireUi.toast(msg, tone || 'ok');
    },
    onExpireWriteAccess: () => expireWriteAccess(),
    onOpenDetailPane: () => openDetailPane(),
    onSyncWorkspaceLayout: () => syncWorkspaceLayout(),
    onEntityListChanged: () => renderEntityList(),
    onHomeMapChanged: () => { if(typeof renderHomeMap === 'function' && centerView === 'home') renderHomeMap(); if(typeof renderHomeHealthStrip === 'function' && centerView === 'home') renderHomeHealthStrip(); },
    onHomeHealthChanged: () => { if(typeof renderHomeHealthStrip === 'function' && centerView === 'home') renderHomeHealthStrip(); },
    onShowNodePop: (id, x, y) => showNodePop(id, x, y),
    onHideNodePop: () => hideNodePop(),
    onNodeSelect: (id, opts) => {
      const cfg = opts || {};
      if(cfg.mobileTap){
        if(selectedNodeId === id && nodepop && nodepop.style.display !== 'none'){
          hideNodePop();
          openDetailPane();
        } else {
          selectedNodeId = id;
          loadNode(id, false, false);
          showNodePop(id, cfg.x, cfg.y);
        }
        return;
      }
      hideNodePop();
      selectedNodeId = id;
      loadNode(id, true, Boolean(cfg.focus));
      if(cfg.openDetail !== false) openDetailPane();
    },
    onNodeDeselect: () => {
      const hadNode = selectedNodeId !== null;
      selectedNodeId = null;
      currentNodeData = null;
      selectedEdgeIds.clear();
      contextPinned = false;
      nodeLoadSeq++;
      if(typeof closeEntityRow === 'function') closeEntityRow();
      if(hadNode) pushAppHistory({ centerView, pane: activePane || 'entities', modal: getActiveModalName(), nodeId: null });
      const w = WG();
      if(w) w.setSelectedNode(null);
      if(centerView === 'entities' && typeof renderGraphInsights === 'function') renderGraphInsights();
      syncWorkspaceLayout();
    },
    onEdgeSelect: edgeObj => {
      selectedEdgeIds = new Set([edgeObj.id]);
      openEdgeProofCard(edgeObj);
    },
    onCrossLayerSelect: opts => openCrossLayerCard(opts),
    renderExtraOverview: stackEl => {
      const html = personalKbCardHtml();
      if(!html || typeof DOMParser !== 'function') return;
      try{
        const doc = new DOMParser().parseFromString(html, 'text/html');
        Array.from(doc.body.childNodes).forEach(n => stackEl.appendChild(document.importNode(n, true)));
      }catch(_){}
    },
    onGraphLoaded: () => {
      syncGraphChromeFromController();
    },
  });
}

function initGraph(onComplete){
  if(graphInitialized){
    if(onComplete) onComplete();
    return;
  }
  if(graphInitPromise){
    if(onComplete) graphInitPromise.then(() => onComplete());
    return;
  }
  const wg = WG();
  if(!wg){
    const st = document.getElementById('stat');
    if(st) st.textContent = tr("ws.list.data_ready");
    if(onComplete) onComplete();
    return;
  }
  ensureLayer25DControls();
  ensureInferredFilterBar();
  configureWorkspaceGraph();
  const deeplinkNodeId = (OPEN_ITEM.kind === 'entity' && OPEN_ITEM.id) ? OPEN_ITEM.id : (INITIAL_ROUTE.nodeId || null);

  graphInitPromise = wg.init({ deeplinkNodeId }).then(() => {
    graphInitialized = true;
    lastGraphRefreshAt = Date.now();
    syncGraphChromeFromController();
    applyTouchMode();
    requestAnimationFrame(()=>{ relayout(); setTimeout(relayout, 300); });

    if(centerView === 'entities' && !selectedNodeId && typeof renderGraphInsights === 'function'){
      renderGraphInsights();
    } else if(centerView === 'documents' && activeDoc && !selectedNodeId){
      if(curReaderDocData && curReaderDocData.id===activeDoc){
        skipDocPanelMissingGraphRefresh = true;
        try{ renderDocPanel(curReaderDocData); }finally{ skipDocPanelMissingGraphRefresh = false; }
      } else loadDocPanel(activeDoc);
    } else if(centerView === 'documents' && curDocPanelData && activeDocCtxTab === 'links'){
      skipDocPanelMissingGraphRefresh = true;
      try{ renderDocPanel(curDocPanelData); }finally{ skipDocPanelMissingGraphRefresh = false; }
    }

    if(OPEN_ITEM.kind === 'entity' && !openItemDone){
      openItemDone = true;
      if(wg.getNodeById(OPEN_ITEM.id)) focusNode(OPEN_ITEM.id, false);
    } else if(INITIAL_ROUTE.nodeId && !openItemDone){
      openItemDone = true;
      if(centerView === 'entities' && !selectedNodeId && wg.getNodeById(INITIAL_ROUTE.nodeId)){
        loadNode(INITIAL_ROUTE.nodeId, true, true, false);
        focusOnNode(INITIAL_ROUTE.nodeId);
      }
    }
    if(onComplete) onComplete();
  }).catch(err => {
    console.warn('graph load error:', err);
    const st=document.getElementById('stat');
    if(st && st.textContent === tr('ws.list.loading')) st.textContent=tr("ws.graph.ready");
    if(onComplete) onComplete();
  }).finally(() => {
    graphInitPromise = null;
    if(refreshGraphQueued && !graphSuspended){
      refreshGraphQueued = false;
      refreshGraph({ force: true });
    }
  });
}

function suspendGraphForIngest(){
  graphSuspended = true;
  netBusy = true;
  lastGraphRefreshAt = 0;
  lastDocPanelGraphRefreshId = null;
  const netwrap = document.getElementById('netwrap');
  if(netwrap) netwrap.style.display = 'none';
}

function resumeGraphAfterIngest(){
  if(!graphSuspended) return;
  graphSuspended = false;
  netBusy = false;
  const netwrap = document.getElementById('netwrap');
  if(netwrap) netwrap.style.display = '';
  const wg = WG();
  if(!graphInitialized || !wg || !wg.isInitialized()){
    initGraph();
  } else {
    refreshGraph();
  }
}

// The stats request of the page load. Its response gives the effort options to the ingest dialogs. The first scope decision (setAccessScope) uses this request and sends no second one.
let bootStatsRequest = null;
// Initial boot stats check: never hijack Home, Graph, or completed docs into the cockpit.
if(isThemeWorkspace()){
  initGraph();
  if(shouldDefaultToDocuments(null)){
    setCenterView('documents', { pushHistory: false });
  }
} else {
  bootStatsRequest = fetch(apiUrl('stats')).then(r => r.ok ? r.json() : null);
  bootStatsRequest.then(d => {
    applyEffortSpecFromStats(d);
    if(d) activeJobs = extractActiveJobs(d);
    const view = resolveHomeView(d, activeThemeId);
    homeStats = d || homeStats;
    initGraph();
    if(shouldDefaultToDocuments(d)){
      setCenterView('documents', { pushHistory: false });
    }
    renderHome();
    if(view === 'home+banner'){
      showOtherThemeJobBanner(d);
    }
  }).catch(() => {
    initGraph();
    if(shouldDefaultToDocuments(null)){
      setCenterView('documents', { pushHistory: false });
    }
  });
}

function clearSelections(){
  highlightSet=null; selectedNodeId=null; currentNodeData=null;
  selectedEdgeIds.clear();
  contextPinned = false;
  nodeLoadSeq++;
  const q=document.getElementById('q'); if(q) q.value='';
  const wg = WG();
  if(wg){
    wg.setSearchMatches('', null);
    wg.setSelectedNode(null);
    wg.setSelectedEdges([]);
  }
  if(centerView === 'entities'){
    if(typeof renderGraphInsights === 'function') renderGraphInsights();
  } else if(centerView === 'documents' && (activeDoc || (typeof curReaderDoc !== 'undefined' && curReaderDoc))){
    loadDocPanel(activeDoc || curReaderDoc);
  } else if(panel){
    panel.innerHTML = defaultHint();
  }
  syncWorkspaceLayout();
}
document.addEventListener('keydown', e=>{
  if(handleReaderKey(e)) return;
  if(centerView === 'entities' && !e.ctrlKey && !e.metaKey && !e.altKey){
    const ae = document.activeElement;
    const tag = ae && ae.tagName ? ae.tagName.toLowerCase() : '';
    const typing = tag === 'input' || tag === 'textarea' || tag === 'select' || (ae && ae.isContentEditable);
    if(!typing){
      if(e.key === 'l' || e.key === 'L'){ e.preventDefault(); toggle25DMode(); return; }
      if(e.key === '['){ e.preventDefault(); cycleLayerFocus(-1); return; }
      if(e.key === ']'){ e.preventDefault(); cycleLayerFocus(1); return; }
    }
  }
  if(e.key!=='Escape') return;
  const nodeMenu = document.getElementById('node-manage-menu');
  if(nodeMenu && nodeMenu.style.display !== 'none'){
    closeNodeManageMenu();
    return;
  }
  const aliasCancelBtn = document.getElementById('alias-cancel-btn');
  if(aliasCancelBtn && aliasCancelBtn.style.display !== 'none'){
    cancelAliasSelectMode();
    return;
  }
  const bar=document.getElementById('bar');
  if(!document.getElementById('graphdocmenu').hidden){ closeGraphDocPicker(true, true); return; }
  if(bar.classList.contains('tools-open')){ closeToolsMenu(true, true); return; }
  if(document.body.classList.contains('detail-open')){ closeDetailPane(true); return; }
  clearSelections(); });

function toggleNodeManageMenu(e){
  if(e) e.stopPropagation();
  const menu = document.getElementById('node-manage-menu');
  const btn = document.getElementById('node-manage-btn');
  if(!menu || !btn) return;
  const isHidden = menu.style.display === 'none';
  if(isHidden){
    menu.style.display = 'block';
    btn.setAttribute('aria-expanded', 'true');
  } else {
    menu.style.display = 'none';
    btn.setAttribute('aria-expanded', 'false');
  }
}

function closeNodeManageMenu(){
  const menu = document.getElementById('node-manage-menu');
  const btn = document.getElementById('node-manage-btn');
  if(menu){
    menu.style.display = 'none';
  }
  if(btn){
    btn.setAttribute('aria-expanded', 'false');
  }
}

function startAliasSelectMode(){
  closeNodeManageMenu();
  if(!currentNodeData || !currentNodeData.aliases || !currentNodeData.aliases.length) return;
  const labelEl = document.getElementById('node-aliases-label');
  const cancelBtn = document.getElementById('alias-cancel-btn');
  const chipsEl = document.getElementById('node-alias-chips');
  if(labelEl){
    labelEl.innerHTML = '<span style="color:var(--accent);font-weight:600">' + tr("ws.node.alias_pick") + '</span>';
  }
  if(cancelBtn){
    cancelBtn.style.display = 'inline-flex';
  }
  if(chipsEl){
    chipsEl.classList.add('selecting');
    chipsEl.innerHTML = currentNodeData.aliases.map(al =>
      '<button type="button" class="node-alias-chip selectable" title="' + esc(tr('ws.node.alias_promote_title', { alias: al })) + '" onclick="promoteEntityAlias(' + jsArg(currentNodeData.id) + ',' + jsArg(al) + ')">' +
      '<span class="alias-star" aria-hidden="true">★</span> <span class="alias-text">' + esc(al) + '</span>' +
      '</button>'
    ).join('');
    const firstSelectable = chipsEl.querySelector('button.selectable');
    if(firstSelectable) firstSelectable.focus();
  }
}

function cancelAliasSelectMode(){
  if(!currentNodeData || !currentNodeData.aliases) return;
  const labelEl = document.getElementById('node-aliases-label');
  const cancelBtn = document.getElementById('alias-cancel-btn');
  const chipsEl = document.getElementById('node-alias-chips');
  if(labelEl){
    labelEl.textContent = tr('ws.node.aliases', { count: currentNodeData.aliases.length });
  }
  if(cancelBtn){
    cancelBtn.style.display = 'none';
  }
  if(chipsEl){
    chipsEl.classList.remove('selecting');
    chipsEl.innerHTML = currentNodeData.aliases.map(al =>
      '<span class="node-alias-chip"><span class="alias-text">' + esc(al) + '</span></span>'
    ).join('');
  }
}

window.addEventListener('click', function(e){
  const menu = document.getElementById('node-manage-menu');
  const btn = document.getElementById('node-manage-btn');
  if(menu && menu.style.display !== 'none'){
    if(!menu.contains(e.target) && !btn.contains(e.target)){
      closeNodeManageMenu();
    }
  }
});

function focusOnNode(id){
  const wg = WG();
  if(!wg || !id) return;
  requestAnimationFrame(()=>{
    wg.focusNodeCamera(id, 1.25);
  });
}

function currentWorldviewKbRef(detail){
  if(detail && detail.kb_number) return String(detail.kb_number);
  const kbNum = typeof currentKbNumber === 'function' ? currentKbNumber() : '';
  return kbNum || (canMaintain() ? 'personal' : '');
}
async function openWikidataExportModal(entityId){
  const detail = currentNodeData || entDetail;
  const kbRef = currentWorldviewKbRef(detail);
  if(!kbRef || !entityId || !window.ClaireUi || typeof window.ClaireUi.openDialog !== 'function') return;
  const url = rootUrl('api/v1/kbs/' + encodeURIComponent(kbRef) + '/entities/' + encodeURIComponent(entityId) + '/wikidata-export');
  const res = await window.ClaireUi.request(url);
  if(!res.ok || !res.data){
    window.ClaireUi.toast(window.ClaireUi.errorText(res), 'danger');
    return;
  }
  const qid = res.data.qid || '';
  const qs = res.data.quickstatements || '';
  const body = document.createElement('div');
  body.className = 'claire-panel-inner';
  if(qs){
    const pre = document.createElement('pre');
    pre.className = 'wv-qs-pre';
    pre.setAttribute('data-wikidata-qs-text', '1');
    pre.textContent = qs;
    body.appendChild(pre);
  } else {
    const emptyNote = document.createElement('p');
    emptyNote.className = 'claire-hint';
    emptyNote.textContent = tr('worldview.unit.wikidata_export_empty');
    body.appendChild(emptyNote);
  }
  const copyBtn = document.createElement('button');
  copyBtn.type = 'button';
  copyBtn.className = 'claire-btn pri';
  copyBtn.textContent = tr('worldview.unit.wikidata_export_copy');
  copyBtn.disabled = !qs;
  copyBtn.addEventListener('click', () => {
    if(!qs) return;
    const done = () => {
      const copiedMsg = tr('worldview.unit.wikidata_export_copied');
      window.ClaireUi.toast(copiedMsg, 'ok');
      window.ClaireUi.announce(copiedMsg);
    };
    if(navigator.clipboard && typeof navigator.clipboard.writeText === 'function'){
      navigator.clipboard.writeText(qs).then(done).catch(() => {});
    }
  });
  window.ClaireUi.openDialog({
    title: tr('worldview.unit.wikidata_export_heading', { qid }),
    icon: 'external',
    bodyEl: body,
    extraFooterButtons: qs ? [copyBtn] : [],
    cancelLabel: tr('worldview.unit.wikidata_export_close')
  });
}

let nodeLoadSeq = 0;
function loadNode(id, hidePop=true, focusCamera=true, pushHist=true){
  if(hidePop) hideNodePop();
  selectedNodeId = id;
  if(pushHist){
    pushAppHistory({
      centerView,
      pane: 'entities',
      modal: (compactMQ.matches || mobileMQ.matches) ? 'drawer' : null,
      nodeId: id,
      docId: activeDoc || (typeof curReaderDoc !== 'undefined' ? curReaderDoc : null) || null,
    });
  }
  setContextUserOpen(true);
  // Narrow screens: the selection opens the context sheet, but not from the list drawer. A row of the entity list shows its detail in the row, and the list stays open.
  if((compactMQ.matches || mobileMQ.matches) && !drawerOpen && !detailOpen && !docDrawerOpen){
    openDrawer(true);
  }
  const wg = WG();
  if(wg) wg.setSelectedNode(id);
  openEntityRow(id);
  if(focusCamera) focusOnNode(id);
  if(typeof drawHomeMiniMap === 'function' && centerView === 'home') drawHomeMiniMap();
  // Only the response of the last request is used. A late response for an earlier node must not replace the panel.
  const seq = ++nodeLoadSeq;
  const nodeObj = wg ? wg.getNodeById(id) : null;
  const themeKbNum = isThemeWorkspace() ? String((nodeObj && (nodeObj.kbNumber || nodeObj.kb_number)) || '') : '';
  const themeKbLabel = isThemeWorkspace() ? String((nodeObj && (nodeObj.kbLabel || nodeObj.kb_label)) || '') : '';
  if(isThemeWorkspace() && !themeKbNum){
    currentNodeData = null;
    panel.innerHTML = '<p class=hint>' + tr("ws.node.not_found") + '</p>';
    setEntityRowDetail(id, {error: true});
    return;
  }
  const nodeUrl = themeKbNum
    ? rootUrl('kb/' + encodeURIComponent(themeKbNum) + '/node?id=' + encodeURIComponent(id) + '&docs=brief')
    : apiUrl('node?id=' + encodeURIComponent(id) + '&docs=brief');
  fetch(nodeUrl).then(r=>r.json()).then(d=>{
    if(seq !== nodeLoadSeq) return;
    if(d && themeKbNum){
      d.kb_number = d.kb_number || themeKbNum;
      d.kb_label = d.kb_label || themeKbLabel;
      if(Array.isArray(d.documents)){
        d.documents.forEach(srcDoc => {
          if(srcDoc && !srcDoc.kb_number){
            srcDoc.kb_number = themeKbNum;
            srcDoc.kb_label = themeKbLabel;
          }
        });
      }
    }
    if(d && !d.error && d.name && selectedNodeId === id){
      document.title = d.name + ' — Claire Bible';
    }
    currentNodeData = d;
    if(d && !d.error) rememberItemAddress('node', id, d.address);
    if(centerView === 'entities' && wg && typeof wg.renderEntityWorkspace === 'function'){
      wg.renderEntityWorkspace(d);
    } else {
      renderPanel(d);
    }
    setEntityRowDetail(id, d);
    // `PR-D1`: the entity address from GET /node writes `/entity/{token}` into the address bar (`replaceState`).
    if(d && !d.error) syncItemAddressBar('node', id);
  }).catch(()=>{
    if(seq !== nodeLoadSeq) return;
    currentNodeData = null;
    if(centerView === 'entities'){
      const wsBody = document.getElementById('entws-body');
      if(wsBody){
        const p = document.createElement('p');
        p.className = 'hint';
        p.textContent = tr("ws.node.load_failed");
        wsBody.replaceChildren(p);
      }
    } else {
      panel.innerHTML='<p class=hint>' + tr("ws.node.load_failed") + '</p>';
    }
    setEntityRowDetail(id, {error:true, failed:true});
  });
}
// --- Source document rows of the node detail panel (unit LP-4) ---
let srcWindowList = null, srcDocsAll = [];
// The identifier of the summary region uses the index of the row in the rendered list. An identifier from the document identifier is not always unique after the removal of characters.
function srcRowHtml(dc, prev, index){
  const sid = 'srcsum-' + index;
  const day = dc.fetched_at ? dayOf(dc.fetched_at) : '';
  let h = '<div class="srcrow" role="listitem" data-src-id="' + esc(dc.id) + '"><div class="srchead">';
  h += '<button type="button" class="srctitle" aria-expanded="false" aria-controls="' + sid + '"><span class="srccaret" aria-hidden="true">▸</span><span class="srcname">' + esc(dc.title) + '</span>';
  h += '<span class="srcmeta">' + (day ? '<span class="srcdate">' + day + '</span>' : '') + (dc.source_type ? '<span class="srctype">' + esc(dc.source_type) + '</span>' : '') + '</span></button>';
  // The default response of GET /node has detail, and docs=brief has has_detail.
  if(dc.has_detail || dc.detail || dc.summary) h += '<button type="button" class="srcread" data-read-doc="' + esc(dc.id) + '" title="' + tr("ws.node.read_doc") + '" aria-label="' + tr("ws.node.read_doc") + '"><span data-icon="book"></span></button>';
  if(isWebUrl(dc.url)) h += '<a class="srcurl" href="' + esc(dc.url) + '" target="_blank" rel="noopener" title="' + esc(tr("ws.node.open_source_label")) + '" aria-label="' + esc(tr("ws.node.open_source_label")) + '"><span data-icon="external"></span></a>';
  h += '</div><div id="' + sid + '" class="srcbody" role="region" aria-label="' + esc(tr('ws.node.src_summary', { title: dc.title })) + '" hidden>';
  const sumLang = (dc.summary_language || dc.lang || '');
  const validSumLang = /^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*$/.test(String(sumLang)) ? String(sumLang) : '';
  h += dc.summary ? '<p class="srcsum cb-prose cb-prose-clamp" lang="' + esc(validSumLang) + '">' + esc(dc.summary) + '</p>' : '<p class="srcsum srcnone">' + tr("ws.node.no_summary") + '</p>';
  const links = [];
  if(canIngest() && dc.has_raw_file && dc.address && dc.address.raw_path) links.push('<a href="' + esc(dc.address.raw_path) + '" target=_blank rel=noopener><span data-icon="doc"></span> ' + tr("ws.node.open_raw") + '</a>');
  if(links.length) h += '<p class="src">' + links.join(' · ') + '</p>';
  return h + '</div></div>';
}
// Writes the rows into #srclist, LIST_PAGE rows at a time. The scroll container of the panel (#drawerscroll) is the observer root. All rows are closed after each call.
function mountSourceList(docs){
  if(srcWindowList){ srcWindowList.invalidate(); srcWindowList = null; }
  srcDocsAll = docs || [];
  const box = document.getElementById('srclist'); if(!box) return;
  srcWindowList = createWindowedList({container: box, root: document.getElementById('drawerscroll'), renderItem: srcRowHtml});
  srcWindowList.render(srcDocsAll, 'src:');
}
function filterSourceList(v){
  if(!srcWindowList) return;
  const q = (v||'').trim().toLowerCase();
  const items = q ? srcDocsAll.filter(dc => String(dc.title||'').toLowerCase().includes(q)) : srcDocsAll;
  srcWindowList.render(items, 'src:' + q, {empty: '<p class="hint">' + tr("ws.node.no_title_match") + '</p>'});
}
panel.addEventListener('input', e => { if(e.target && e.target.id === 'srcfilter') filterSourceList(e.target.value); });
panel.addEventListener('click', e => {
  const insight = e.target.closest('[data-insight-ent]');
  if(insight && insight.dataset.insightEnt){
    loadNode(insight.dataset.insightEnt);
    return;
  }
  const read = e.target.closest('.srcread');
  if(read){ openReader(read.dataset.readDoc); setCenterView('documents'); return; }
  const qsBtn = e.target.closest('[data-wikidata-export]');
  if(qsBtn){
    openWikidataExportModal(qsBtn.dataset.wikidataExport);
    return;
  }
  const t = e.target.closest('.srctitle'); if(!t) return;
  const body = document.getElementById(t.getAttribute('aria-controls')); if(!body) return;
  const open = body.hidden;
  body.hidden = !open;
  t.setAttribute('aria-expanded', open ? 'true' : 'false');
  const caret = t.querySelector('.srccaret'); if(caret) caret.textContent = open ? '▾' : '▸';
});
// The button of the detail panel: shows the entity list row of this node (관찰/주장 and 연결). It changes to the graph view, opens the list drawer on a small screen, opens the row, and scrolls to it.
function showNodeInList(id){
  if(activePane !== 'entities') revealWorkspace('entities');
  else if(centerView !== 'entities') setCenterView('entities');
  if((compactMQ.matches || mobileMQ.matches) && (drawerOpen || detailOpen)){
    // The detail drawer covers the list. It closes without a history step back, and its history entry stays as the entry below the list drawer.
    const st = window.history && window.history.state;
    drawerOpen = false; detailOpen = false; detailReturnFocus = null;
    syncWorkspaceLayout();
    if(st && st.modal === 'drawer') replaceAppHistory({modal: null});
  }
  if(mobileMQ.matches && !docDrawerOpen) openDocDrawer();
  if(currentNodeData && currentNodeData.id === id){
    // The panel already has the response of GET /node. There is no new request, and a response for a different node that is not complete must not write the panel.
    nodeLoadSeq++;
    openEntityRow(id);
    setEntityRowDetail(id, currentNodeData);
  } else {
    selectedNodeId = id;
    loadNode(id);
  }
  const r = entRowEl(id); if(r) r.querySelector('.entrow').focus({preventScroll: true});
}
window.showNodeInList = showNodeInList;
function renderPanel(d){
  if(!d || d.error){ currentNodeData = null; panel.innerHTML='<p class=hint>' + tr("ws.node.not_found") + '</p>'; return; }
  currentNodeData = d;
  const wg = WG();
  const inTrail = wg ? wg.getTrailIds().includes(d.id) : false;
  // Provide a back link to document context when a document is open in reader view.
  const returnDocId = (centerView === 'documents') ? ((typeof curReaderDoc !== 'undefined' && curReaderDoc) || activeDoc) : null;
  const showBackLink = Boolean(returnDocId);
  let h = showBackLink ? ('<button type="button" class="backlink" onclick="loadDocPanel(' + jsArg(returnDocId) + ', true, true)" aria-label="' + tr("ws.node.back_to_doc_label") + '">' + tr("ws.node.back_to_doc") + '</button>') : '';
  if(isThemeWorkspace() && d.kb_number){
    h += themeSourceKbBannerHtml(d.kb_number, d.kb_label, 'graph', d && d.address ? d.address.path : '');
  }
  // The node header (name, type, action buttons) stays in view while the panel scrolls.
  h+='<div class="nodehead">';
  h+='<h2>'+esc(d.name)+' <small>'+esc(d.type)+(d.provisional?' <span data-icon="warning"></span>provisional':'')+'</small></h2>';
  h+='<div class="node-actions-bar">';
  if(d.worldview === 'real' && d.wikidata_qid){
    h+='<button type="button" class="sec" id="node-wikidata-export-btn" data-wikidata-export="' + esc(d.id) + '" data-wikidata-qid="' + esc(d.wikidata_qid) + '" title="' + esc(tr("worldview.unit.wikidata_export_title")) + '"><span data-icon="external"></span> ' + esc(tr("worldview.unit.wikidata_export")) + '</button>';
  }
  // The address of the entity (/entity/{token}): copy it, and in a knowledge base that is not public, set link access.
  if(d.address && d.address.path){
    h+='<button type="button" class="sec" id="node-copy-link-btn" data-entity-path="' + esc(d.address.path) + '" onclick="copyEntityLink(this)" title="' + tr("ws.node.copy_link_title") + '"><span data-icon="link"></span> ' + tr("ws.node.copy_link") + '</button>';
    if(!d.address.kb_public && (canDirectIngest() || canCurate())){
      h+='<button type="button" class="sec' + (d.address.link_access ? ' active' : '') + '" id="node-link-access-btn" aria-pressed="' + (d.address.link_access ? 'true' : 'false') + '" data-entity-id="' + esc(d.id) + '" data-link-access="' + (d.address.link_access ? '1' : '0') + '" onclick="toggleEntityLinkAccess(this)" title="' + tr("ws.node.link_access_title") + '">' + tr(d.address.link_access ? "ws.node.link_access_on" : "ws.node.link_access_off") + '</button>';
    }
  }
  if(canWrite() && !isThemeWorkspace()){
    h+='<button type="button" class="sec" onclick="addToSelection('+jsArg(d.id)+')">'+(inTrail?tr("ws.trail.in_trail"):'<span data-icon="plus"></span> ' + tr("ws.trail.add"))+'</button>';
  }
  if(canMaintain() && d.aliases && d.aliases.length){
    h+='<div class="node-manage-dropdown">';
    h+='<button type="button" class="sec node-manage-btn" id="node-manage-btn" aria-haspopup="true" aria-expanded="false" onclick="toggleNodeManageMenu(event)"><span data-icon="settings"></span> ' + tr("ws.node.manage") + '</button>';
    h+='<div class="node-manage-menu" id="node-manage-menu" style="display:none">';
    h+='<button type="button" class="node-manage-item" id="node-manage-alias-btn" onclick="startAliasSelectMode()"><span data-icon="tag"></span> ' + tr("ws.node.primary_alias") + '</button>';
    h+='</div>';
    h+='</div>';
  }
  h+='</div></div>';
  // 관찰/주장 and 연결 are in the entity list row only. This button shows that row.
  const obsCount = (d.observations||[]).length, nbCount = (d.neighbors||[]).length;
  h+='<button type="button" class="sec node-listrow-btn" id="node-listrow-btn" onclick="showNodeInList('+jsArg(d.id)+')" title="' + tr("ws.node.show_in_list_title") + '">'+tr('ws.node.show_in_list', { count: obsCount+nbCount })+'</button>';
  if(d.aliases && d.aliases.length){
    h+='<div class="node-aliases-section" id="node-aliases-section">';
    h+='<div class="node-aliases-header">';
    h+='<span class="al-label" id="node-aliases-label">'+tr('ws.node.aliases', { count: d.aliases.length })+'</span>';
    h+='<button type="button" class="alias-cancel-btn" id="alias-cancel-btn" style="display:none" onclick="cancelAliasSelectMode()">' + tr("common.action.cancel") + '</button>';
    h+='</div>';
    h+='<div class="node-alias-chips" id="node-alias-chips">';
    d.aliases.forEach(al=>{
      h+='<span class="node-alias-chip"><span class="alias-text">'+esc(al)+'</span></span>';
    });
    h+='</div></div>';
  }
  // 맥락 조사 — API 키가 설정된 관리자만 사용 가능.
  if(canWrite()){
    const apiOk = hasApiProvider();
    const disAttr = apiOk ? '' : ' disabled aria-disabled="true" data-api-disabled="1" title="' + esc(tr('ws.research.no_api_hint')) + '"';
    h+='<h3>' + tr("ws.research.more") + '</h3>'+
      '<div class=research><input id="rq" placeholder="' + tr("ws.research.placeholder") + '" '+
      'onkeydown="if(event.key===\'Enter\')doResearch()"' + disAttr + '/>'+
      '<button id="rq-btn" onclick="doResearch()"' + disAttr + '>' + tr("ws.research.run") + '</button></div>'+
      '<p class=al>' + esc(apiOk ? tr("ws.research.hint") : tr("ws.research.no_api_hint")) + '</p>';
  }
  // Source documents: trail-shared docs prioritized, then newest first.
  const srcDocs = (d.documents||[]).slice().sort((x, y) => (y.fetched_at||0) - (x.fetched_at||0));
  if(srcDocs.length){
    h+='<h3>'+tr('ws.node.source_docs', { count: srcDocs.length })+'</h3>';
    if(srcDocs.length > LIST_PAGE) h+='<input id="srcfilter" class="srcfilter" type="search" placeholder="' + tr("ws.node.src_filter_placeholder") + '" aria-label="' + tr("ws.node.src_filter") + '" autocomplete="off"/>';
    h+='<div id="srclist" class="srclist" role="list"></div>';
  }
  const mNode = wg ? wg.getNodeById(d.id) : null;
  const mBridges = (wg && mNode && Array.isArray(mNode.bridgeIndices))
    ? mNode.bridgeIndices.map(bi => wg.getBridges()[bi]).filter(Boolean)
    : [];
  const nodeBridges = (Array.isArray(d.bridges) && d.bridges.length) ? d.bridges : mBridges;
  if(nodeBridges.length){
    h += '<h3>' + esc(tr('ws.graph.cross_layer_bridges')) + '</h3>';
    for(const b of nodeBridges){
      h += renderCrossLayerCardHtml({ bridge: b });
    }
  }
  panel.innerHTML=h;
  mountSourceList(srcDocs);
  if(wg && typeof wg.renderNodeGuideInto === 'function'){
    wg.renderNodeGuideInto(panel, d);
  }
  if(typeof window.gtag === 'function' && d && d.id){
    try{
      window.gtag('event', 'select_content', {
        content_type: 'node',
        item_id: d.id
      });
    }catch(_){}
  }
}

async function promoteEntityAlias(entityId, chosenAlias){
  if(!canMaintain() || !entityId || !chosenAlias) return;
  if(!confirm(tr('ws.node.alias_promote_confirm', { alias: chosenAlias }))) return;
  try{
    const r = await fetch(apiUrl('entity/primary-label'), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id: entityId, name: chosenAlias})
    });
    if(r.status === 401 || r.status === 403){
      expireWriteAccess();
      alert(tr("ws.common.session_expired_or_denied"));
      return;
    }
    if(!r.ok){
      const err = await r.json().catch(() => ({}));
      alert(tr("ws.node.alias_failed") + ' ' + (err.detail || err.error || ('HTTP ' + r.status)));
      return;
    }
    const updated = await r.json();
    const wg = WG();
    if(wg) wg.updateNodeLabel(entityId, updated.name);
    renderPanel(updated);
  }catch(e){
    alert(tr("ws.common.request_error") + ' ' + e);
  }
}

// --- 맥락 조사: 조사(grounding)→판정 게이트→통과 시 그래프 적재(서버) ---
// 서버가 NDJSON 스트림으로 진행 이벤트({stage,msg})를 흘리고 마지막 줄이
// {done:true, result:{...}} — 마냥 기다리지 않고 단계·rate limit 상황을 실시간 표시(피드백).
async function doResearch(){
  if(!canWrite()) return;
  if(!hasApiProvider()){
    if(window.ClaireUi && typeof window.ClaireUi.toast === 'function') window.ClaireUi.toast(tr('ws.research.no_api_hint'), 'warn');
    else alert(tr('ws.research.no_api_hint'));
    return;
  }
  const q=((document.getElementById('rq')||{}).value||'').trim();
  if(!q){ alert(tr("ws.research.need_query")); return; }
  if(!selectedNodeId && !activeDoc){ alert(tr("ws.research.need_context")); return; }
  const backId=selectedNodeId;
  panel.innerHTML='<h2><span data-icon="search"></span> '+esc(tr('ws.research.title', { query: q }))+'</h2><p class="al" id="relapsed">'+tr('ws.common.starting')+'</p><ul id="rprog"></ul>';
  openDetailPane();
  const t0=Date.now();
  const timer=setInterval(()=>{ const el=document.getElementById('relapsed');
    if(el) el.textContent=tr('ws.common.elapsed', { seconds: Math.round((Date.now()-t0)/1000) }); else clearInterval(timer); },1000);
  let result=null;
  try{
    // fetch('research'
    const r=await fetch(apiUrl('research'),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({query:q, node_id:selectedNodeId, doc_id:activeDoc})});
    if(r.status===401||r.status===404){ clearInterval(timer); expireWriteAccess();
      panel.innerHTML='<p class=hint>' + tr("ws.common.session_expired") + '</p>'; return; }
    if(!r.ok){ clearInterval(timer); let d={};
      try{ d=await r.json(); }catch(_){}
      panel.innerHTML='<p class=hint>' + tr("ws.research.failed") + ' '+esc(d.error||('HTTP '+r.status))+'</p>'; return; }
    if(!r.body) throw new Error(tr("ws.common.no_stream"));
    const reader=r.body.getReader(), dec=new TextDecoder(); let buf='';
    while(true){
      const {done,value}=await reader.read(); if(done) break;
      buf+=dec.decode(value,{stream:true});
      let i; while((i=buf.indexOf('\n'))>=0){
        const line=buf.slice(0,i).trim(); buf=buf.slice(i+1);
        if(!line) continue;
        let ev; try{ ev=JSON.parse(line); }catch(_){ continue; }
        if(ev.done){ result=ev.result; continue; }
        const ul=document.getElementById('rprog');
        if(ul){ const li=document.createElement('li'); li.className='al';
          const msg=(ev.msg||'').replace(/^[•*-]\\s*/, '');
          li.textContent=(ev.stage==='llm'?'':'')+msg;
          ul.appendChild(li); }
      }
    }
  }catch(e){ clearInterval(timer);
    panel.innerHTML='<p class=hint>' + tr("ws.common.request_failed") + ' '+esc(String(e))+'</p>'; return; }
  clearInterval(timer);
  if(!result){ panel.innerHTML='<p class=hint>' + tr("ws.common.response_cut") + '</p>'; return; }
  renderResearchResult(result, backId);
}
function renderResearchResult(d, backId){
  if(d.error){ panel.innerHTML='<p class=hint>' + tr("ws.common.error_prefix") + ' '+esc(d.error)+'</p>'; return; }
  let h='<h2><span data-icon="search"></span> '+esc(tr('ws.research.title', { query: d.query }))+(d.context_focus?' <small>'+esc(tr('ws.research.context', { focus: d.context_focus }))+'</small>':'')+'</h2>';
  h+='<p class=al>'+(d.added?'<span data-icon="check-circle"></span> ':'<span data-icon="alert"></span> ')+esc(d.verdict||'')+
    ' <span class=meter>'+tr('ws.research.relevance')+' '+(d.relevance!=null?(+d.relevance).toFixed(2):'-')+
    ' · '+tr('ws.research.quality')+' '+(d.quality!=null?(+d.quality).toFixed(2):'-')+'</span></p>';
  if(d.interpretation) h+='<p class=al>' + tr("ws.research.interpretation") + ' '+esc(d.interpretation)+'</p>';
  if(d.report) h+='<div class=synth>'+esc(d.report)+'</div>';
  if((d.sources||[]).length){ h+='<h3>' + tr("ws.research.sources") + '</h3><ul>'+d.sources.map(s=>
    (isWebUrl(s.url) ? '<li><a href="'+esc(String(s.url).trim())+'" target=_blank rel=noopener>'+esc(s.title||s.url)+'</a></li>' : '<li>'+esc(s.title||s.url)+'</li>')).join('')+'</ul>'; }
  if(d.added && d.ingest){
    h+='<p class=al>'+tr('ws.research.graph_result', { created: d.ingest.entities_created, linked: d.ingest.entities_linked, relations: d.ingest.relations_added })+'</p>';
    refreshGraph({ force: true });
  } else if(d.reason){ h+='<p class=al>' + tr("ws.research.decision") + ' '+esc(d.reason)+'</p>'; }
  if(backId) h+='<p><a href="#" onclick="loadNode('+jsArg(backId)+');return false">' + tr("ws.research.back_to_node") + '</a></p>';
  panel.innerHTML=h;
}

// --- 웹 적재: URL/텍스트를 그래프에 적재(서버 /ingest-stream, /research 와 동일 NDJSON 스트리밍) ---
// 텔레그램 DM 과 같은 통로(svc.ingest, source='web') — 관련 링크 자동 확장도 동일하게 동작.
let activeIngest = null;

function updateIngestElapsed(){
  if(!activeIngest) return;
  const el = document.getElementById('ielapsed');
  if(el){
    const elapsedSec = Math.max(0, Math.round((Date.now() - activeIngest.t0) / 1000));
    const opts = activeIngest.optionLabels || [];
    el.textContent = tr('ws.common.elapsed', { seconds: elapsedSec }) + (opts.length ? ' (' + opts.join(' · ') + ')' : '');
  }
}

function renderIngestStatus(){
  if(!activeIngest) return;
  openDetailPane();
  const existing = document.getElementById('ingest-status-view');
  if(existing){
    updateIngestElapsed();
    return;
  }
  const elapsedSec = Math.max(0, Math.round((Date.now() - activeIngest.t0) / 1000));
  const elapsedText = elapsedSec > 0
    ? tr('ws.common.elapsed', { seconds: elapsedSec }) + (activeIngest.optionLabels && activeIngest.optionLabels.length ? ' (' + activeIngest.optionLabels.join(' · ') + ')' : '')
    : activeIngest.labelText;
  let h = '<div id="ingest-status-view">';
  h += '<h2><span data-icon="plus"></span> ' + tr("ws.ingest.state") + ' <small>' + tr("ws.ingest.in_progress") + '</small></h2>';
  h += '<p class="al" id="ielapsed">' + esc(elapsedText) + '</p>';
  h += '<ul id="iprog">';
  if(activeIngest.messages){
    for(const msg of activeIngest.messages){
      h += '<li class="al">' + esc(msg) + '</li>';
    }
  }
  h += '</ul>';
  h += '</div>';
  panel.innerHTML = h;
}

let latestIngestEffortSpec = null;

function applyEffortSpecFromStats(stats){
  if(!stats) return;
  // The extraction modes of the ingest dialog (AED4-rev): the API first and checked when the account has one, then the agent plugin queue.
  if(Array.isArray(stats.extraction_modes) && window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.setExtractionModes === 'function'){
    window.ClaireIngestDialogs.setExtractionModes(stats.extraction_modes);
  }
  if(!stats.ingest_effort) return;
  latestIngestEffortSpec = stats.ingest_effort;
  if(window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.setEffortSpec === 'function'){
    window.ClaireIngestDialogs.setEffortSpec(stats.ingest_effort);
  }
}

// The effort options come from the knowledge base of the page path (design Section 5.2): no parameter selects another one.
async function refreshIngestEffortSpec(){
  if(!canIngest()) return;
  try{
    const r = await fetch(apiUrl('stats'), { cache: 'no-store' });
    if(!r.ok) return;
    const d = await r.json();
    applyEffortSpecFromStats(d);
  }catch(_){}
}

function openIngest(){
  if(!canIngest()) return;
  if(!hasApiProvider()) return;
  const isSharedOneStop = canOneStopSharedIngest();
  if(!canDirectIngest() && !isSharedOneStop) return;
  if(activeIngest && activeIngest.running){
    renderIngestStatus();
    return;
  }
  if(window.ClaireIngestDialogs){
    const targetKbNumber = isSharedOneStop ? currentKbNumber() : '';
    const kbLabel = (sharedKbCache && sharedKbCache.kb && sharedKbCache.kb.label) || targetKbNumber;
    const sharedTargetNotice = isSharedOneStop ? tr('ws.ingest.shared_onestop_notice', { label: kbLabel }) : '';
    window.ClaireIngestDialogs.openIngestDialog({ effortSpec: latestIngestEffortSpec, targetKbNumber: targetKbNumber, sharedTargetNotice: sharedTargetNotice });
    if(isSharedOneStop){
      fetch(rootUrl('stats'), { cache: 'no-store' }).then(r => r.ok ? r.json() : null).then(d => { if(d) applyEffortSpecFromStats(d); }).catch(() => {});
    } else {
      refreshIngestEffortSpec();
    }
  }
}
async function runIngest(){
  if(!canIngest()) return;
  if(!hasApiProvider()) return;
  const isSharedOneStop = canOneStopSharedIngest();
  if(!canDirectIngest() && !isSharedOneStop) return;
  if(activeIngest && activeIngest.running){
    alert(tr("ws.ingest.busy"));
    renderIngestStatus();
    return;
  }
  const ta=document.getElementById('ingin');
  const payload=((ta||{}).value||'').trim();
  if(!payload){ alert(tr("ws.ingest.need_payload")); return; }
  const extractionMode=(window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.selectedExtractionMode === 'function') ? window.ClaireIngestDialogs.selectedExtractionMode('ingest-extraction') : '';
  const renditions=(window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.selectedRenditions === 'function') ? window.ClaireIngestDialogs.selectedRenditions() : [];
  if(window.ClaireIngestDialogs) window.ClaireIngestDialogs.closeDialog('modal-ingest');
  const toClient=extractionMode==='client';
  const effortChoice=document.querySelector('input[name="ingest-effort"]:checked');
  // The queue of the agent plugin keeps the full source and calls no LLM: effort does not apply.
  const effort=(!toClient && effortChoice) ? effortChoice.value : '';
  let labelText = tr("ws.common.starting");
  const optionLabels=[];
  if(toClient) optionLabels.push(tr("ws.ingest.opt_client"));
  if(effort) optionLabels.push(tr('ws.ingest.opt_effort', { effort: effort }));
  if(renditions.length) optionLabels.push(tr('ws.ingest.opt_renditions', { list: renditions.map(function(t){ return tr('rendition.template.'+t+'.label'); }).join(', ') }));
  if(optionLabels.length){
    labelText += ' ('+optionLabels.join(' · ')+')';
  }
  activeIngest = {
    running: true,
    t0: Date.now(),
    labelText: labelText,
    optionLabels: optionLabels,
    messages: [],
    timer: null,
  };
  renderIngestStatus();
  activeIngest.timer = setInterval(() => {
    if(!activeIngest || !activeIngest.running){
      if(activeIngest && activeIngest.timer){
        clearInterval(activeIngest.timer);
        activeIngest.timer = null;
      }
      return;
    }
    updateIngestElapsed();
  }, 1000);
  let result=null;
  suspendGraphForIngest();
  if(typeof setCenterView === 'function'){
    setCenterView('matrix');
  }
  initIngestCockpitView(payload, '', 'ingest');
  if(mobileMQ.matches && typeof closeDrawer === 'function'){
    closeDrawer(false, false);
  }
  try{
    const bodyObj = {payload:payload, full_content:true, extraction_mode:extractionMode, renditions:renditions};
    if(effort) bodyObj.effort=effort;
    if(isSharedOneStop){
      const targetKbNumber = currentKbNumber();
      const v1Body = { payload: payload, full_content: true, extraction_mode: extractionMode || 'provider', renditions: Array.isArray(renditions) ? renditions : [], target_kb_number: targetKbNumber };
      if(effort) v1Body.effort = effort;
      const r = await fetch(rootUrl('api/v1/kbs/personal/ingest'), { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' }, body: JSON.stringify(v1Body) });
      if(r.status===401){
        if(activeIngest){ if(activeIngest.timer) clearInterval(activeIngest.timer); activeIngest.timer = null; activeIngest.running = false; }
        expireWriteAccess();
        exitCockpitOnError(tr("ws.common.session_expired"));
        panel.innerHTML='<p class=hint>' + tr("ws.common.session_expired") + '</p>'; return;
      }
      let d = {};
      try{ d = await r.json(); }catch(_){}
      if(!r.ok){
        if(activeIngest){ if(activeIngest.timer) clearInterval(activeIngest.timer); activeIngest.timer = null; activeIngest.running = false; }
        const errCode = (d && d.error && typeof d.error === 'object') ? (d.error.message || d.error.code) : (d.error || d.detail || ('HTTP ' + r.status));
        exitCockpitOnError(tr("ws.ingest.failed") + ' ' + errCode);
        panel.innerHTML='<p class=hint>' + tr("ws.ingest.failed") + ' '+esc(errCode)+'</p>'; return;
      }
      result = d;
    } else {
      const r=await fetch(apiUrl('ingest-stream'),{method:'POST',headers:{'Content-Type':'application/json'}, body:JSON.stringify(bodyObj)});
      if(r.status===401||r.status===404){
        if(activeIngest){
          if(activeIngest.timer) clearInterval(activeIngest.timer);
          activeIngest.timer = null;
          activeIngest.running = false;
        }
        expireWriteAccess();
        exitCockpitOnError(tr("ws.common.session_expired"));
        panel.innerHTML='<p class=hint>' + tr("ws.common.session_expired") + '</p>'; return;
      }
      if(!r.ok){
        if(activeIngest){
          if(activeIngest.timer) clearInterval(activeIngest.timer);
          activeIngest.timer = null;
          activeIngest.running = false;
        }
        let d={};
        try{ d=await r.json(); }catch(_){}
        const errMsg = d.error||d.detail||('HTTP '+r.status);
        exitCockpitOnError(tr("ws.ingest.failed") + ' ' + errMsg);
        panel.innerHTML='<p class=hint>' + tr("ws.ingest.failed") + ' '+esc(errMsg)+'</p>'; return;
      }
      if(!r.body) throw new Error(tr("ws.common.no_stream"));
      const reader=r.body.getReader(), dec=new TextDecoder(); let buf='';
      while(true){
        const {done,value}=await reader.read(); if(done) break;
        buf+=dec.decode(value,{stream:true});
        let i; while((i=buf.indexOf('\n'))>=0){
          const line=buf.slice(0,i).trim(); buf=buf.slice(i+1);
          if(!line) continue;
          let ev; try{ ev=JSON.parse(line); }catch(_){ continue; }
          if(ev.done){ result=ev.result; continue; }
          if(ev.stage === 'heartbeat'){ continue; }
          if(ev.stage === 'decision'){
            appendCockpitDecision(ev);
            continue;
          }
          const cleanMsg = (ev.msg||'').replace(/^[•*-]\s*/, '');
          if(cleanMsg){
            appendCockpitEvent(ev.stage || '', cleanMsg, ev.ts);
            if(activeIngest) activeIngest.messages.push(cleanMsg);
            const ul=document.getElementById('iprog');
            if(ul){
              const li=document.createElement('li');
              li.className='al';
              li.textContent=cleanMsg;
              ul.appendChild(li);
            }
          }
        }
      }
    }
  }catch(e){
    if(activeIngest){
      if(activeIngest.timer) clearInterval(activeIngest.timer);
      activeIngest.timer = null;
      activeIngest.running = false;
    }
    exitCockpitOnError(tr("ws.common.request_failed") + ' ' + String(e));
    panel.innerHTML='<p class=hint>' + tr("ws.common.request_failed") + ' '+esc(String(e))+'</p>'; return;
  }
  if(activeIngest){
    if(activeIngest.timer) clearInterval(activeIngest.timer);
    activeIngest.timer = null;
    activeIngest.running = false;
  }
  if(!result){
    exitCockpitOnError(tr("ws.common.response_cut"));
    panel.innerHTML='<p class=hint>' + tr("ws.common.response_cut") + '</p>'; return;
  }
  if(result.error){
    exitCockpitOnError(result.error);
    renderIngestResult(result);
    return;
  }
  if(result.staged){
    renderCockpitStagedState(result);
    renderIngestResult(result);
    return;
  }
  renderIngestResult(result);
  if(!KB_PIN_RE.test(API_BASE) && result.document_id){
    autoCompleteCockpitToDoc(result.document_id);
  } else {
    disposeCockpitView();
    resumeGraphAfterIngest();
    if(centerView === 'matrix' && typeof setCenterView === 'function'){
      setCenterView('home');
    }
  }
}
function formatRenditionStatusText(r){
  if(!r || !r.template) return '';
  const tplKey = 'rendition.template.' + r.template + '.label';
  const translatedTpl = tr(tplKey);
  const label = (translatedTpl && translatedTpl !== tplKey) ? translatedTpl : r.template;
  const st = r.state || 'queued';
  if(st === 'failed') return tr('ws.ingest.rendition_state.failed', { label: label, error: r.error || 'failed' });
  if(st === 'queued' || st === 'waiting_parent') return tr('ws.ingest.rendition_state.' + st, { label: label });
  if(st === 'made' || st === 'existing') return tr('ws.ingest.rendition_state.' + st, { label: label });
  if(st === 'missing' || st === 'skipped_refetch' || st === 'skipped_primary_failed') return tr('ws.regen.rendition_state.' + st, { label: label });
  return label + ' (' + st + ')';
}
function renderIngestResult(d){
  if(d.error){ panel.innerHTML='<h2><span data-icon="plus"></span> ' + tr("ws.ingest.title_short") + '</h2><p class=hint>' + tr("ws.common.error_prefix") + ' '+esc(d.error)+'</p>'+
    '<p class=al>' + tr("ws.ingest.kept_for_recover") + '</p>'; return; }
  // The source waits in the queue of the agent plugin (AED4-rev): the document shows after the agent plugin extracts it.
  if(d.staged){ panel.innerHTML='<h2 id="ingest-staged"><span data-icon="clock"></span> ' + tr("ws.ingest.staged") + '</h2>'+
    '<p class=al><b>'+esc(d.title||d.document_id||tr("home.recent.untitled"))+'</b></p><p class=al>' + tr("ws.ingest.staged_note") + '</p>';
    if(window.ClaireAppBar && typeof window.ClaireAppBar.refreshJobQueue === 'function') window.ClaireAppBar.refreshJobQueue();
    return; }
  let h='<h2>'+(d.duplicate?'<span data-icon="merge"></span> ' + tr("ws.ingest.duplicate"):(d.updated?'<span data-icon="restore"></span> ' + tr("ws.ingest.updated"):'<span data-icon="check-circle"></span> ' + tr("ws.ingest.done")))+'</h2>';
  h+='<p class=al><b>'+esc(d.title||d.document_id||tr("home.recent.untitled"))+'</b>'+(d.partial?' <small><span data-icon="warning"></span> ' + tr("ws.ingest.partial") + '</small>':'')+'</p>';
  const appliedOptions=[];
  if(d.effort) appliedOptions.push(esc(tr('ws.ingest.opt_effort', { effort: d.effort })));
  if(appliedOptions.length) h+='<p class=al><b>' + tr("ws.ingest.applied") + '</b> '+appliedOptions.join(' · ')+'</p>';
  if(!d.duplicate) h+='<p class=al>'+tr('ws.ingest.counts', { created: d.entities_created||0, linked: d.entities_linked||0, relations: d.relations_added||0 })+'</p>';
  if(d.detail_error) h+='<p class=al style="color:var(--warn)"><span data-icon="warning"></span> '+esc(tr('ws.ingest.standard_failed', { error: d.detail_error }))+'</p>';
  if(Array.isArray(d.renditions) && d.renditions.length){
    const rItems = d.renditions.map(r => {
      const txt = formatRenditionStatusText(r);
      const cls = r && r.state === 'failed' ? 'is-error' : (r && (r.state === 'queued' || r.state === 'waiting_parent') ? 'is-queued' : 'is-done');
      return txt ? '<span class="q-chip ' + cls + '">' + esc(txt) + '</span>' : '';
    }).filter(Boolean);
    if(rItems.length){
      const hasBgOrErr = d.renditions.some(r => r && (r.state === 'queued' || r.state === 'waiting_parent' || r.state === 'failed'));
      h += '<div class="al ws-ingest-renditions"><b>' + esc(tr('ws.ingest.renditions_status_prefix')) + '</b> ' + rItems.join(' ');
      if(hasBgOrErr){
        h += ' <button type="button" class="sec" onclick="if(window.ClaireAppBar&&window.ClaireAppBar.openJobQueue)window.ClaireAppBar.openJobQueue()">' + esc(tr('ws.ingest.open_queue')) + '</button>';
      }
      h += '</div>';
    }
  }
  if(d.summary) h+='<div class=synth>'+esc(d.summary)+'</div>';
  if(d.contribution_number){
    const stateLbl = (window.ClaireKbDialogs && typeof window.ClaireKbDialogs.stateLabel === 'function') ? window.ClaireKbDialogs.stateLabel(d.contribution_state || 'pending') : String(d.contribution_state || 'pending');
    // The counts of the firewall of the copy: the statements that went in and the fictional statements that stayed out (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9).
    const countsTxt = d.contribution_kept_statements != null ? ' ' + tr('kb.dlg.contrib_counts', { kept: Number(d.contribution_kept_statements) || 0, dropped: Number(d.contribution_dropped_statements) || 0 }) : '';
    h+='<div class="claire-note ok" style="margin-top:8px"><span data-onestop-contrib-done>'+esc(tr('ws.ingest.shared_contrib_done', { state: stateLbl }) + countsTxt)+'</span></div>';
    lastDocPanelGraphRefreshId = null;
    if(isSharedWorkspace()) refreshGraph({ force: true });
  } else if(d.contribution_error){
    // A refusal of the firewall (worldview_unjudged, worldview_no_real_statement) has its remedy in the catalog text of its code.
    const reasonMsg = (window.ClaireUi && typeof window.ClaireUi.errorText === 'function') ? window.ClaireUi.errorText({ error: d.contribution_error }) : String(d.contribution_error);
    h+='<div class="claire-note warn" style="margin-top:8px"><span>'+esc(tr('ws.ingest.shared_contrib_failed', { reason: reasonMsg }))+'</span></div>';
  }
  if(KB_PIN_RE.test(API_BASE)){
    // An ingest writes to the personal knowledge base of the account (design Section 5.2 rule 3). This page shows a shared knowledge base, thus the link goes to the personal one.
    h+='<p style="margin-top:12px"><a class="sec" href="'+esc(kbHomePath('0'))+'">'+esc(tr('ws.ingest.open_personal'))+'</a></p>';
  } else {
    if(d.document_id) h+='<p><a href="#" onclick="selectDoc('+jsArg(d.document_id)+');setCenterView(\'documents\');return false">' + tr("ws.ingest.open_doc") + '</a></p>';
    lastDocPanelGraphRefreshId = null;
    refreshGraph({ force: true });
  }
  panel.innerHTML=h;
  if(window.ClaireAppBar && typeof window.ClaireAppBar.refreshJobQueue === 'function') window.ClaireAppBar.refreshJobQueue();
}

// --- 자료 재적재 (Reingest) 및 소각 (Purge) ---
function openReingest(){
  if(!canDirectIngest() || !hasApiProvider()) return;
  if(activeIngest && activeIngest.running){
    renderIngestStatus();
    return;
  }
  const curDoc = (allDocs && allDocs.find(d => d.id === activeDoc)) || curReaderDocData;
  const defTarget = (curDoc && (curDoc.url || curDoc.canonical_url || curDoc.id || '')) || '';
  const defTitle = (curDoc && curDoc.title) ? esc(curDoc.title) : '';
  // Re-ingest acts on the knowledge base of the page path: the form has no knowledge base selector.
  if(window.ClaireIngestDialogs){
    window.ClaireIngestDialogs.openReingestDialog({
      effortSpec: latestIngestEffortSpec,
      target: defTarget,
      selectedDocLabel: defTitle ? (tr('ws.common.selected_doc') + ' <b>' + defTitle + '</b>') : ''
    });
    refreshIngestEffortSpec();
  }
}

async function runReingest(){
  if(!canDirectIngest() || !hasApiProvider()) return;
  if(activeIngest && activeIngest.running){
    alert(tr("ws.reingest.busy"));
    renderIngestStatus();
    return;
  }
  const ta=document.getElementById('reingtarget');
  const target=((ta||{}).value||'').trim();
  if(!target){ alert(tr("ws.reingest.need_target")); return; }
  if(window.ClaireIngestDialogs) window.ClaireIngestDialogs.closeDialog('modal-reingest');
  const effortChoice=document.querySelector('input[name="reingest-effort"]:checked');
  const untombstoneChk=document.getElementById('reinguntombstone');
  const untombstone=!!(untombstoneChk && untombstoneChk.checked);
  const effort=effortChoice ? effortChoice.value : '';
  let labelText = tr("ws.reingest.starting");
  const optionLabels=[];
  if(effort) optionLabels.push(tr('ws.ingest.opt_effort', { effort: effort }));
  if(untombstone) optionLabels.push(tr("ws.reingest.opt_untombstone"));
  if(optionLabels.length){
    labelText += ' ('+optionLabels.join(' · ')+')';
  }
  activeIngest = {
    running: true,
    t0: Date.now(),
    labelText: labelText,
    optionLabels: optionLabels,
    messages: [],
    timer: null,
  };
  renderIngestStatus();
  activeIngest.timer = setInterval(() => {
    if(!activeIngest || !activeIngest.running){
      if(activeIngest && activeIngest.timer){
        clearInterval(activeIngest.timer);
        activeIngest.timer = null;
      }
      return;
    }
    updateIngestElapsed();
  }, 1000);
  let result=null;
  suspendGraphForIngest();
  if(typeof setCenterView === 'function'){
    setCenterView('matrix');
  }
  initIngestCockpitView(target, '', 'reingest');
  if(mobileMQ.matches && typeof closeDrawer === 'function'){
    closeDrawer(false, false);
  }
  try{
    const bodyObj = {target:target, full_content:true, untombstone:untombstone};
    if(effort) bodyObj.effort=effort;
    const r=await fetch(apiUrl('reingest-stream'),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(bodyObj)});
    if(r.status===401||r.status===404){
      if(activeIngest){
        if(activeIngest.timer) clearInterval(activeIngest.timer);
        activeIngest.timer = null;
        activeIngest.running = false;
      }
      expireWriteAccess();
      exitCockpitOnError(tr("ws.common.session_expired"));
      panel.innerHTML='<p class=hint>' + tr("ws.common.session_expired") + '</p>'; return;
    }
    if(!r.ok){
      if(activeIngest){
        if(activeIngest.timer) clearInterval(activeIngest.timer);
        activeIngest.timer = null;
        activeIngest.running = false;
      }
      let d={};
      try{ d=await r.json(); }catch(_){}
      const errMsg = d.error||d.detail||('HTTP '+r.status);
      exitCockpitOnError(tr("ws.reingest.failed") + ' ' + errMsg);
      panel.innerHTML='<p class=hint>' + tr("ws.reingest.failed") + ' '+esc(errMsg)+'</p>'; return;
    }
    if(!r.body) throw new Error(tr("ws.common.no_stream"));
    const reader=r.body.getReader(), dec=new TextDecoder(); let buf='';
    while(true){
      const {done,value}=await reader.read(); if(done) break;
      buf+=dec.decode(value,{stream:true});
      let i; while((i=buf.indexOf('\n'))>=0){
        const line=buf.slice(0,i).trim(); buf=buf.slice(i+1);
        if(!line) continue;
        let ev; try{ ev=JSON.parse(line); }catch(_){ continue; }
        if(ev.done){ result=ev.result; continue; }
        if(ev.stage === 'heartbeat'){ continue; }
        if(ev.stage === 'decision'){
          appendCockpitDecision(ev);
          continue;
        }
        const cleanMsg = (ev.msg||'').replace(/^[•*-]\s*/, '');
        if(cleanMsg){
          appendCockpitEvent(ev.stage || '', cleanMsg, ev.ts);
          if(activeIngest) activeIngest.messages.push(cleanMsg);
          const ul=document.getElementById('iprog');
          if(ul){
            const li=document.createElement('li');
            li.textContent=cleanMsg;
            ul.appendChild(li);
            ul.scrollTop=ul.scrollHeight;
          }
        }
      }
    }
  }catch(e){
    if(activeIngest){
      if(activeIngest.timer) clearInterval(activeIngest.timer);
      activeIngest.timer = null;
      activeIngest.running = false;
    }
    exitCockpitOnError(tr("ws.reingest.stream_error") + ' ' + String(e));
    panel.innerHTML='<p class=hint>' + tr("ws.reingest.stream_error") + ' '+esc(String(e))+'</p>'; return;
  }
  if(activeIngest){
    if(activeIngest.timer) clearInterval(activeIngest.timer);
    activeIngest.timer = null;
    activeIngest.running = false;
  }
  if(!result){
    exitCockpitOnError(tr("ws.reingest.no_result"));
    panel.innerHTML='<p class=hint>' + tr("ws.reingest.no_result") + '</p>';
    return;
  }
  if(result.error){
    exitCockpitOnError(result.error);
    renderIngestResult(result);
    return;
  }
  if(result.staged){
    renderCockpitStagedState(result);
    renderIngestResult(result);
    return;
  }
  renderIngestResult(result);
  if(result.document_id){
    autoCompleteCockpitToDoc(result.document_id);
  } else {
    disposeCockpitView();
    resumeGraphAfterIngest();
    if(centerView === 'matrix' && typeof setCenterView === 'function'){
      setCenterView('home');
    }
  }
}

// --- 문서 컴포넌트 재생성 (Regenerate) ---
function openRegen(docIdOverride, compOverride){
  if(!canMaintain() || !hasApiProvider()) return;
  if(activeIngest && activeIngest.running){
    renderIngestStatus();
    return;
  }
  const curDoc = (docIdOverride && allDocs && allDocs.find(d => d.id === docIdOverride)) ||
                 (allDocs && allDocs.find(d => d.id === activeDoc)) || curReaderDocData;
  const defTarget = (docIdOverride || (curDoc && (curDoc.id || curDoc.url || '')) || '');
  const defTitle = (curDoc && curDoc.title) ? esc(curDoc.title) : '';
  // Regenerate acts on the knowledge base of the page path: the form has no knowledge base selector.
  if(window.ClaireIngestDialogs){
    window.ClaireIngestDialogs.openRegenDialog({
      effortSpec: latestIngestEffortSpec,
      target: defTarget,
      component: compOverride || 'all',
      selectedDocLabel: defTitle ? (tr('ws.common.selected_doc') + ' <b>' + defTitle + '</b>') : ''
    });
    refreshIngestEffortSpec();
  }
}

async function runRegen(isDryRun){
  if(!canMaintain() || !hasApiProvider()) return;
  if(!isDryRun && activeIngest && activeIngest.running){
    alert(tr("ws.regen.busy"));
    renderIngestStatus();
    return;
  }
  const ta = document.getElementById('regentarget');
  const target = ((ta||{}).value||'').trim();
  if(!target){ alert(tr("ws.regen.need_target")); return; }
  const compChoice = document.querySelector('input[name="regen-comp"]:checked');
  const component = compChoice ? compChoice.value : 'all';
  const renditions = (window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.selectedRegenRenditions === 'function') ? window.ClaireIngestDialogs.selectedRegenRenditions() : null;
  if(renditions !== null && !renditions.length){ window.ClaireIngestDialogs.showMsg('regen-modal-msg', tr('ws.regen.need_rendition'), true); return; }
  const effortChoice = document.querySelector('input[name="regen-effort"]:checked');
  const effort = effortChoice ? effortChoice.value : '';
  const refetchChk = document.getElementById('regenrefetch');
  const refetch = !!(refetchChk && refetchChk.checked);

  const resDiv = document.getElementById('regenresult');

  if(isDryRun){
    if(resDiv) resDiv.innerHTML = '<p class="al"><span data-icon="clock"></span> ' + tr("ws.regen.analyzing") + '</p>';
    try{
      const payload = {
        target: target,
        component: component,
        dry_run: true,
        refetch: refetch,
      };
      if(renditions !== null) payload.renditions = renditions;
      if(effort) payload.effort = effort;
      const r = await fetch(apiUrl('regenerate'), {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload),
      });
      if(r.status === 401 || r.status === 404){
        expireWriteAccess();
        if(resDiv) resDiv.innerHTML = '<p class="hint">' + tr("ws.common.session_expired") + '</p>';
        return;
      }
      const d = await r.json();
      if(!r.ok || d.error){
        if(resDiv) resDiv.innerHTML = '<p class="hint">' + tr("ws.common.dry_run_failed") + ' ' + esc(d.error || d.detail || ('HTTP ' + r.status)) + '</p>';
        return;
      }
      let h = '<div style="padding:10px;background:var(--card-bg);border:1px solid var(--border);border-radius:6px">';
      h += '<h3 style="margin:0 0 6px"><span data-icon="search"></span> ' + tr("ws.regen.dry_title") + '</h3>';
      const tgts = d.targets || [];
      h += '<p class="al">' + tr('ws.regen.dry_counts', { count: d.count || tgts.length, component: esc(component) }) + '</p>';
      if(tgts.length > 0){
        h += '<ul style="margin:6px 0;padding-left:18px;font-size:12px">';
        tgts.forEach(t => {
          const acts = (t.actions || []).join(', ');
          h += '<li><b>' + esc(t.title || t.document_id) + '</b> <small class="al">(' + esc(t.document_id) + ')</small>';
          if(acts) h += '<br><span style="color:var(--muted)">' + esc(tr('ws.regen.planned', { actions: acts })) + '</span>';
          const rPlan = (t.rendition_plan || []).filter(x => x.state !== 'planned').map(x => formatRenditionStatusText(x)).filter(Boolean);
          if(rPlan.length) h += '<br><span style="color:var(--muted)">' + esc(rPlan.join(' · ')) + '</span>';
          if(t.current_summary) h += '<br><span style="color:var(--muted)">' + tr('ws.regen.current_summary') + ' ' + esc(t.current_summary.slice(0, 100)) + (t.current_summary.length > 100 ? '…' : '') + '</span>';
          h += '</li>';
        });
        h += '</ul>';
      } else {
        h += '<p class="hint">' + tr("ws.common.no_matching_doc") + '</p>';
      }
      h += '</div>';
      if(resDiv) resDiv.innerHTML = h;
    }catch(e){
      if(resDiv) resDiv.innerHTML = '<p class="hint">' + tr("ws.common.analysis_error") + ' ' + esc(String(e)) + '</p>';
    }
    return;
  }

  // 실제 재생성 실행 (스트리밍)
  if(window.ClaireIngestDialogs) window.ClaireIngestDialogs.closeDialog('modal-regen');
  let labelText = tr("ws.regen.starting");
  const optionLabels = [];
  optionLabels.push(tr('ws.regen.opt_component', { component: component }));
  if(effort) optionLabels.push(tr('ws.ingest.opt_effort', { effort: effort }));
  if(renditions && renditions.length) optionLabels.push(tr('ws.regen.opt_renditions', { list: renditions.map(function(t){ return tr('rendition.template.'+t+'.label'); }).join(', ') }));
  if(refetch) optionLabels.push(tr("ws.regen.opt_refetch"));
  if(optionLabels.length){
    labelText += ' (' + optionLabels.join(' · ') + ')';
  }
  activeIngest = {
    running: true,
    t0: Date.now(),
    labelText: labelText,
    optionLabels: optionLabels,
    messages: [],
    timer: null,
  };
  suspendGraphForIngest();
  renderIngestStatus();
  activeIngest.timer = setInterval(updateIngestElapsed, 1000);

  const payload = {
    target: target,
    component: component,
    dry_run: false,
    refetch: refetch,
  };
  if(renditions !== null) payload.renditions = renditions;
  if(effort) payload.effort = effort;

  let result = null;
  try{
    const r = await fetch(apiUrl('regenerate-stream'), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    if(r.status === 401 || r.status === 404){
      expireWriteAccess();
      if(activeIngest){
        if(activeIngest.timer) clearInterval(activeIngest.timer);
        activeIngest.timer = null;
        activeIngest.running = false;
      }
      resumeGraphAfterIngest();
      panel.innerHTML = '<p class="hint">' + tr("ws.common.session_expired") + '</p>';
      return;
    }
    if(!r.ok){
      let d={};
      try{ d = await r.json(); }catch(_){}
      throw new Error(d.error || d.detail || ('HTTP ' + r.status));
    }
    const reader = r.body.getReader();
    const dec = new TextDecoder('utf-8');
    let buf = '';
    while(true){
      const {done, value} = await reader.read();
      if(done) break;
      buf += dec.decode(value, {stream: true});
      const lines = buf.split('\n');
      buf = lines.pop();
      for(const line of lines){
        const trimmed = line.trim();
        if(!trimmed) continue;
        let ev;
        try{ ev = JSON.parse(trimmed); }catch(_){ continue; }
        if(ev.done){
          result = ev.result;
          continue;
        }
        const cleanMsg = (ev.msg||'').replace(/^[•*-]\s*/, '');
        if(cleanMsg){
          if(typeof updateMatrixProgress === 'function') updateMatrixProgress(cleanMsg);
          if(activeIngest) activeIngest.messages.push(cleanMsg);
          const ul = document.getElementById('iprog');
          if(ul){
            const li = document.createElement('li');
            li.textContent = cleanMsg;
            ul.appendChild(li);
            ul.scrollTop = ul.scrollHeight;
          }
        }
      }
    }
  }catch(e){
    if(activeIngest){
      if(activeIngest.timer) clearInterval(activeIngest.timer);
      activeIngest.timer = null;
      activeIngest.running = false;
    }
    resumeGraphAfterIngest();
    panel.innerHTML = '<p class="hint">' + tr("ws.regen.stream_error") + ' ' + esc(String(e)) + '</p>';
    return;
  }
  if(activeIngest){
    if(activeIngest.timer) clearInterval(activeIngest.timer);
    activeIngest.timer = null;
    activeIngest.running = false;
  }
  resumeGraphAfterIngest();
  if(!result){
    panel.innerHTML = '<p class="hint">' + tr("ws.regen.no_result") + '</p>';
    return;
  }

  // 결과 화면 표시 및 지식그래프 갱신
  if(result.error){
    panel.innerHTML = '<p class="hint">' + tr("ws.regen.failed") + ' ' + esc(result.error) + '</p>';
    return;
  }
  const tgts = result.targets || [];
  // A target with an error failed: the result does not show "complete" for it.
  const failedTgts = tgts.filter(t => t.error);
  if(tgts.length > 0 && failedTgts.length === tgts.length){
    let fh = '<h2><span data-icon="alert"></span> ' + tr("ws.regen.failed_title") + '</h2><ul class="regen-errors" style="margin:6px 0;padding-left:18px;font-size:12px">';
    failedTgts.forEach(t => { fh += '<li><b>' + esc(t.title || t.document_id) + '</b><br><span class="hint">' + esc(t.error) + '</span></li>'; });
    panel.innerHTML = fh + '</ul>';
    await Promise.all([reloadThemeData(true), loadThemeDocuments()]);
    return;
  }
  let h = '<h2><span data-icon="check-circle"></span> ' + tr("ws.regen.done") + '</h2>';
  h += '<div style="padding:10px;background:var(--card-bg);border:1px solid var(--border);border-radius:6px">';
  h += '<p class="al">' + tr('ws.regen.updated_docs', { count: tgts.length - failedTgts.length }) + '</p>';
  if(failedTgts.length) h += '<p class="al">' + tr('ws.regen.partial_failed', { count: failedTgts.length }) + '</p>';
  if(tgts.length > 0){
    h += '<ul style="margin:6px 0;padding-left:18px;font-size:12px">';
    tgts.forEach(t => {
      h += '<li><b>' + esc(t.title || t.document_id) + '</b> <small class="al">(' + esc(t.document_id) + ')</small>';
      if(t.entities_created !== undefined || t.entities_linked !== undefined){
        h += '<br><span style="color:var(--muted)">' + tr('ws.ingest.counts', { created: t.entities_created||0, linked: t.entities_linked||0, relations: t.relations_added||0 }) + '</span>';
      }
      if(t.new_summary){
        h += '<br><span style="color:var(--muted)">' + tr('ws.regen.new_summary') + ' ' + esc(t.new_summary.slice(0, 120)) + (t.new_summary.length > 120 ? '…' : '') + '</span>';
      }
      if(Array.isArray(t.renditions) && t.renditions.length){
        h += '<br><span style="color:var(--muted)">' + esc(tr('ws.ingest.renditions_status_prefix')) + ' ' + esc(t.renditions.map(r => formatRenditionStatusText(r)).filter(Boolean).join(' · ')) + '</span>';
      }
      if(t.error) h += '<br><span class="hint">' + tr("ws.regen.failed") + ' ' + esc(t.error) + '</span>';
      h += '</li>';
    });
    h += '</ul>';
  }
  h += '</div>';
  panel.innerHTML = h;

  await Promise.all([
    reloadThemeData(true),
    loadThemeDocuments()
  ]);
  const affectedIds = tgts.map(t => t.document_id);
  if(activeDoc && affectedIds.includes(activeDoc)){
    openReader(activeDoc);
  }
}

async function openSharedDocRemove(docOrId){
  if(!isSharedWorkspace() || !canRemove()) return;
  const kbNumber = currentKbNumber();
  if(!kbNumber) return;
  let docId = '';
  let contribNumber = '';
  if(docOrId && typeof docOrId === 'object'){
    docId = String(docOrId.id || '');
    contribNumber = String(docOrId.contribution_number || '');
  } else if(docOrId != null){
    docId = String(docOrId);
  }
  if(!docId){
    docId = String(activeDoc || (typeof curReaderDoc !== 'undefined' && curReaderDoc) || (curReaderDocData && curReaderDocData.id) || '');
  }
  if(!docId){
    if(window.ClaireUi && typeof window.ClaireUi.toast === 'function') window.ClaireUi.toast(tr('ws.kb.select_doc_to_remove'), 'warn');
    else alert(tr('ws.kb.select_doc_to_remove'));
    return;
  }
  if(!contribNumber && curReaderDocData && curReaderDocData.id === docId && curReaderDocData.contribution_number){
    contribNumber = String(curReaderDocData.contribution_number);
  }
  if(!contribNumber){
    const cached = docById.get(docId);
    if(cached && cached.contribution_number) contribNumber = String(cached.contribution_number);
  }
  if(!contribNumber){
    try{
      const r = await fetch(rootUrl('kb/' + encodeURIComponent(kbNumber) + '/document?id=' + encodeURIComponent(docId)));
      if(r.ok){
        const dc = await r.json();
        if(dc && dc.contribution_number) contribNumber = String(dc.contribution_number);
      }
    }catch(_){}
  }
  if(!contribNumber){
    if(window.ClaireUi && typeof window.ClaireUi.toast === 'function') window.ClaireUi.toast(tr('kb.err.contribution_not_found'), 'danger');
    else alert(tr('kb.err.contribution_not_found'));
    return;
  }
  const dlgs = window.ClaireKbDialogs;
  if(!dlgs || typeof dlgs.openRemoveContributionDialog !== 'function') return;
  dlgs.openRemoveContributionDialog({
    kbNumber: kbNumber,
    contribNumber: contribNumber,
    onRemoved: async function(){
      docById.delete(docId);
      if(docMainPager && Array.isArray(docMainPager.items)){
        const before = docMainPager.items.length;
        docMainPager.items = docMainPager.items.filter(x => x.id !== docId);
        if(typeof docMainPager.total === 'number') docMainPager.total = Math.max(0, docMainPager.total - (before - docMainPager.items.length));
      }
      if(docFilterPager && Array.isArray(docFilterPager.items)){
        const beforeF = docFilterPager.items.length;
        docFilterPager.items = docFilterPager.items.filter(x => x.id !== docId);
        if(typeof docFilterPager.total === 'number') docFilterPager.total = Math.max(0, docFilterPager.total - (beforeF - docFilterPager.items.length));
      }
      rebuildAllDocs();
      const docqEl = document.getElementById('docq');
      renderDocs(docqEl ? docqEl.value : '');
      const openDocId = activeDoc || (typeof curReaderDoc !== 'undefined' ? curReaderDoc : null);
      if(curReaderDocData && curReaderDocData.id === docId) curReaderDocData = null;
      if(openDocId === docId){
        activeDoc = null;
        if(typeof curReaderDoc !== 'undefined') curReaderDoc = null;
        curReaderDocData = null;
        if(typeof curDocPanelData !== 'undefined') curDocPanelData = null;
        const rEl = document.getElementById('reader');
        if(rEl && rEl.classList.contains('open') && typeof closeReader === 'function') closeReader(false, false);
        else if(centerView === 'documents' || centerView === 'presentation') setCenterView('entities');
        if(panel) panel.innerHTML = defaultHint();
      }
      loadSharedKbBar();
      await Promise.all([reloadThemeData(true), loadThemeDocuments()]);
    }
  });
}
window.openSharedDocRemove = openSharedDocRemove;

function openPurge(){
  if(isThemeWorkspace()) return;
  if(isSharedWorkspace()){
    openSharedDocRemove(activeDoc || (typeof curReaderDoc !== 'undefined' ? curReaderDoc : null) || curReaderDocData);
    return;
  }
  if(!canRemove()){
    alert(tr("ws.purge.owner_only"));
    return;
  }
  if(KB_PIN_RE.test(API_BASE)) return;
  if(window.ClaireAppBar) window.ClaireAppBar.closePopovers();
  const host = document.getElementById('purge-modal-body') || panel;
  const dlg = document.getElementById('modal-purge');
  const openDocId = activeDoc || (typeof curReaderDoc !== 'undefined' ? curReaderDoc : null);
  const curDoc = (allDocs && openDocId && allDocs.find(d => d.id === openDocId)) || curReaderDocData;
  const defTarget = (curDoc && (curDoc.id || curDoc.url || '')) || '';
  const defTitle = (curDoc && curDoc.title) ? esc(curDoc.title) : '';
  const isMulti = isMultiThemeEnabled();

  purgeDryRunState = null;
  host.innerHTML = '<div style="margin:0 0 10px;padding:8px 10px;background:rgba(235,87,87,0.12);border:1px solid rgba(235,87,87,0.4);border-radius:6px;font-size:12px;color:var(--fg);line-height:1.45">'+
      '<span data-icon="warning"></span> <b>' + tr("ws.purge.warning_title") + '</b><br>' + tr("ws.purge.warning")+
    '</div>'+
    '<div class="ingest-form">'+
      '<div class="ingest-field">'+
        '<label class="ingest-label" for="purgetarget">' + tr("ws.purge.target") + ' <span class="ingest-help">' + tr("ws.purge.target_hint") + '</span></label>'+
        '<input type="text" id="purgetarget" class="ingest-input" value="'+esc(defTarget)+'" placeholder="' + tr("ws.purge.target_placeholder") + '">'+
        (defTitle ? '<small style="color:var(--muted);display:block;margin-top:3px">' + tr("ws.common.selected_doc") + ' <b>'+defTitle+'</b></small>' : '')+
      '</div>'+
      '<div class="ingest-field">'+
        '<label class="ingest-label" for="purgereason">' + tr("ws.purge.reason") + ' <span class="ingest-help">' + tr("ws.purge.reason_hint") + '</span></label>'+
        '<input type="text" id="purgereason" class="ingest-input" value="web_purge" placeholder="manual_purge">'+
      '</div>'+
      '<div class="ingest-field" style="margin-top:6px">'+
        '<label class="claire-dialog-check">'+
          '<input type="checkbox" id="purgetombstone"> '+
          '<span>' + tr("ws.purge.tombstone") + ' <small style="color:var(--muted)">' + tr("ws.purge.tombstone_hint") + '</small></span>'+
        '</label>'+
      '</div>'+
      '<div class="claire-dialog-foot" style="margin-top:12px">'+
        '<button type="button" data-close-dialog="modal-purge" class="sec">' + tr("common.action.cancel") + '</button>'+
        '<button type="button" class="sec" onclick="runPurgeCheck(true)"><span class="btn-icon"><span data-icon="search"></span></span> <span class="btn-label">' + tr("ws.common.dry_run") + '</span></button>'+
      '</div>'+
      '<div id="purgeresult" class="claire-dialog-result" style="margin-top:10px"></div>'+
    '</div>';
  if(dlg){ if(!dlg.open) dlg.showModal(); } else openDetailPane();
  const inp=document.getElementById('purgetarget');
  if(inp){
    inp.addEventListener('input', () => {
      purgeDryRunState = null;
      const resDiv = document.getElementById('purgeresult');
      if(resDiv) resDiv.replaceChildren();
    });
    inp.focus();
  }
  const tombInp = document.getElementById('purgetombstone');
  if(tombInp){
    tombInp.addEventListener('change', () => {
      const tombValEl = document.getElementById('purgeresult-tombstone-val');
      if(tombValEl) tombValEl.textContent = tr(tombInp.checked ? 'ws.purge.tombstone_on' : 'ws.purge.tombstone_off');
    });
  }
}

let purgeDryRunState = null;
const pendingPurgeJobs = new Map();

function applyPurgedDocumentsToWorkspace(purgedIds){
  const ids = (Array.isArray(purgedIds) ? purgedIds : []).filter(Boolean);
  const purgedSet = new Set(ids);
  if(purgedSet.size){
    ids.forEach(id => docById.delete(id));
    if(docMainPager && Array.isArray(docMainPager.items)){
      const before = docMainPager.items.length;
      docMainPager.items = docMainPager.items.filter(x => !purgedSet.has(x.id));
      if(typeof docMainPager.total === 'number') docMainPager.total = Math.max(0, docMainPager.total - (before - docMainPager.items.length));
    }
    if(docFilterPager && Array.isArray(docFilterPager.items)){
      const beforeF = docFilterPager.items.length;
      docFilterPager.items = docFilterPager.items.filter(x => !purgedSet.has(x.id));
      if(typeof docFilterPager.total === 'number') docFilterPager.total = Math.max(0, docFilterPager.total - (beforeF - docFilterPager.items.length));
    }
    rebuildAllDocs();
    const docqEl = document.getElementById('docq');
    renderDocs(docqEl ? docqEl.value : '');
  }
  const openDocId = activeDoc || (typeof curReaderDoc !== 'undefined' ? curReaderDoc : null);
  if(curReaderDocData && purgedSet.has(curReaderDocData.id)) curReaderDocData = null;
  if(openDocId && purgedSet.has(openDocId)){
    activeDoc = null;
    if(typeof curReaderDoc !== 'undefined') curReaderDoc = null;
    curReaderDocData = null;
    if(typeof curDocPanelData !== 'undefined') curDocPanelData = null;
    if(centerView === 'documents' || centerView === 'presentation'){
      enterHome({reason:'nav'});
    } else if(panel){
      panel.innerHTML = defaultHint();
    }
  }
  lastDocPanelGraphRefreshId = null;
  refreshGraph({ force: true });
  if(typeof loadHomeStats === 'function') loadHomeStats();
}

document.addEventListener('claire:job-queue-updated', (ev) => {
  if(!pendingPurgeJobs.size) return;
  const items = (ev && ev.detail && ev.detail.data && Array.isArray(ev.detail.data.items)) ? ev.detail.data.items : [];
  for(const [jobId, entry] of Array.from(pendingPurgeJobs.entries())){
    const found = items.find(it => it && it.id === jobId);
    if(found){
      if(found.status === 'running' || found.status === 'queued'){
        entry.seenInQueue = true;
      } else if(found.status === 'done'){
        pendingPurgeJobs.delete(jobId);
        const ids = (Array.isArray(found.purged_document_ids) && found.purged_document_ids.length) ? found.purged_document_ids : entry.targetIds;
        applyPurgedDocumentsToWorkspace(ids);
      } else if(found.status === 'error'){
        pendingPurgeJobs.delete(jobId);
      }
    } else if(entry.seenInQueue){
      pendingPurgeJobs.delete(jobId);
      applyPurgedDocumentsToWorkspace(entry.targetIds);
    }
  }
});

async function runPurgeCheck(isDryRun){
  if(isThemeWorkspace() || isSharedWorkspace() || !canRemove()){
    alert(tr("ws.purge.owner_only"));
    return;
  }
  if(KB_PIN_RE.test(API_BASE)) return;
  const isMulti = isMultiThemeEnabled();
  const targetInp = document.getElementById('purgetarget');
  const target = ((targetInp||{}).value||'').trim();
  if(!target){
    alert(tr("ws.purge.need_target"));
    return;
  }
  const reasonInp = document.getElementById('purgereason');
  const reason = ((reasonInp||{}).value||'').trim() || 'web_purge';
  const tombstoneChk = document.getElementById('purgetombstone');
  const tombstone = !!(tombstoneChk && tombstoneChk.checked);
  const targetThemeId = String(activeThemeId || '0');  // The page path selects the knowledge base (design Section 5.2).
  const resDiv = document.getElementById('purgeresult');

  if(!isDryRun){
    if(!purgeDryRunState || purgeDryRunState.target !== target || !purgeDryRunState.targets.length){
      if(resDiv) resDiv.innerHTML = '<p class="hint">' + tr("ws.purge.need_dry_run") + '</p>';
      return;
    }
    if(!confirm(tr("ws.purge.confirm"))){
      return;
    }
  }

  if(resDiv){
    resDiv.innerHTML = '<p class="al"><span data-icon="clock"></span> ' + tr(isDryRun ? 'ws.purge.analyzing' : 'ws.purge.running') + '</p>';
  }

  try {
    const payload = {
      target: target,
      dry_run: isDryRun,
      tombstone: tombstone,
      reason: reason,
    };
    if(!isDryRun) payload.background = true;
    const r = await fetch(apiUrl('document/purge'), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    const d = await r.json().catch(() => ({}));
    if(r.status === 401 || (r.status === 404 && !Array.isArray(d.targets))){
      expireWriteAccess();
      if(resDiv) resDiv.innerHTML = '<p class="hint">' + tr("ws.common.session_expired") + '</p>';
      return;
    }
    if(!r.ok || d.error){
      if(isDryRun) purgeDryRunState = null;
      if(resDiv) resDiv.innerHTML = '<p class="hint">' + tr("ws.purge.failed") + ' ' + esc(d.error || ('HTTP ' + r.status)) + '</p>';
      return;
    }

    if(isDryRun){
      const tgts = d.targets || [];
      purgeDryRunState = tgts.length > 0 ? { target: target, targets: tgts } : null;
      let h = '<div style="padding:10px;background:var(--card-bg);border:1px solid var(--border);border-radius:6px">';
      h += '<h3 style="margin:0 0 6px"><span data-icon="search"></span> ' + tr("ws.purge.dry_title") + '</h3>';
      h += '<p class="al">' + tr('ws.purge.dry_counts', { docs: tgts.length, files: d.disk_files_count || 0 }) + '</p>';
      h += '<p class="al">' + tr('ws.purge.tombstone_label') + ' <b id="purgeresult-tombstone-val">' + tr(tombstone ? 'ws.purge.tombstone_on' : 'ws.purge.tombstone_off') + '</b></p>';
      if(tgts.length > 0){
        h += '<ul style="margin:6px 0;padding-left:18px;font-size:12px">';
        tgts.forEach(t => {
          h += '<li><b>' + esc(t.title || t.id) + '</b> <small class="al">(' + esc(t.id) + ')</small></li>';
        });
        h += '</ul>';
        h += '<button type="button" class="readbtn" onclick="runPurgeCheck(false)" style="margin-top:8px;background:#e03131;color:#fff;border:none;padding:5px 10px;border-radius:4px;cursor:pointer">' + tr("ws.purge.confirm_run") + '</button>';
      } else {
        h += '<p class="hint">' + tr("ws.common.no_matching_doc") + '</p>';
      }
      h += '</div>';
      if(resDiv) resDiv.innerHTML = h;
    } else {
      purgeDryRunState = null;
      const dlg = document.getElementById('modal-purge');
      if(dlg && dlg.open) dlg.close();
      const purgedIds = (d.targets || []).map(t => t.id).filter(Boolean);
      if(d.queued && d.job_id){
        pendingPurgeJobs.set(String(d.job_id), { targetIds: purgedIds, seenInQueue: false });
        if(window.ClaireAppBar && typeof window.ClaireAppBar.refreshJobQueue === 'function'){
          window.ClaireAppBar.refreshJobQueue();
          window.setTimeout(() => {
            if(window.ClaireAppBar && typeof window.ClaireAppBar.refreshJobQueue === 'function'){
              window.ClaireAppBar.refreshJobQueue();
            }
          }, 400);
        }
      } else {
        applyPurgedDocumentsToWorkspace(purgedIds);
        if(window.ClaireAppBar && typeof window.ClaireAppBar.refreshJobQueue === 'function'){
          window.ClaireAppBar.refreshJobQueue();
        }
      }
    }
  } catch(e) {
    if(resDiv) resDiv.innerHTML = '<p class="hint">' + tr("ws.purge.request_error") + ' ' + esc(String(e)) + '</p>';
  }
}


// 조사로 그래프가 늘어난 뒤 새로고침 없이 신규 노드/엣지·문서목록을 반영.
// 엣지 id 는 rowid 순 enumerate(append-only)라 기존 id 는 안정 — 신규만 add.
let refreshGraphSeq = 0;
function refreshGraph(opts){
  if(graphSuspended) return Promise.resolve();
  const force = Boolean(opts && opts.force);
  if(!graphInitialized && graphInitPromise){
    if(force) refreshGraphQueued = true;
    return graphInitPromise;
  }
  if(refreshGraphInFlight){
    if(force) refreshGraphQueued = true;
    return refreshGraphInFlight;
  }
  if(!force && (Date.now() - lastGraphRefreshAt) < REFRESH_COOLDOWN_MS){
    return Promise.resolve();
  }
  const wg = WG();
  if(!wg) return Promise.resolve();
  refreshGraphStartedAt = Date.now();
  const seq = ++refreshGraphSeq;
  configureWorkspaceGraph();
  const p = wg.reload({ resetCamera: false, resetPolicy: false }).then(() => {
    if(seq !== refreshGraphSeq || graphSuspended) return;
    lastGraphRefreshAt = Date.now();
    if(selectedNodeId && !wg.getNodeById(selectedNodeId)) selectedNodeId = null;
    syncGraphChromeFromController();
    if(centerView === 'entities' && !selectedNodeId && typeof renderGraphInsights === 'function'){
      renderGraphInsights();
    } else if(centerView === 'home' && typeof renderHomeMap === 'function'){
      renderHomeMap();
    } else if(centerView === 'documents' && activeDoc && curReaderDocData && curReaderDocData.id === activeDoc){
      skipDocPanelMissingGraphRefresh = true;
      try{ renderDocPanel(curReaderDocData); }finally{ skipDocPanelMissingGraphRefresh = false; }
    }
  }).catch(err => {
    console.warn('graph refresh error:', err);
  }).finally(() => {
    if(refreshGraphInFlight === p) refreshGraphInFlight = null;
    if(refreshGraphQueued && !graphSuspended){
      refreshGraphQueued = false;
      refreshGraph({ force: true });
    }
  });
  refreshGraphInFlight = p;
  refreshDocs(opts);
  return p;
}

// 전체 리로드 없이 새 글/엔티티/관계 반영 및 적재 상태 추적 폴링
let pollTimer = null;
let currentPollInterval = 25000;
let isFastPolling = false;
let trackingIngest = false;

function scheduleNextPoll(delayMs){
  if(pollTimer) clearTimeout(pollTimer);
  pollTimer = setTimeout(pollForUpdates, delayMs !== undefined ? delayMs : currentPollInterval);
}

function startFastIngestPolling(){
  isFastPolling = true;
  trackingIngest = true;
  currentPollInterval = 1500;
  scheduleNextPoll(1500);
}

function stopFastIngestPolling(){
  isFastPolling = false;
  trackingIngest = false;
  currentPollInterval = 25000;
  scheduleNextPoll(25000);
}

function findTrackedCockpitJob(jobs){
  if(!Array.isArray(jobs) || !jobs.length) return null;
  if(cockpitState && cockpitState.jobId){
    const byJob = jobs.find(j => j && j.job_id === cockpitState.jobId);
    if(byJob) return byJob;
  }
  if(cockpitState && cockpitState.docId){
    const byDoc = jobs.find(j => j && (j.doc_id === cockpitState.docId || j.document_id === cockpitState.docId || (j.result && j.result.document_id === cockpitState.docId)));
    if(byDoc) return byDoc;
  }
  if(cockpitState && cockpitState.mode === 'active' && !cockpitState.jobId && !cockpitState.docId){
    return jobs[0] || null;
  }
  return null;
}

let lastStatsSig = null;
async function pollForUpdates(){
  if(isThemeWorkspace()) return;
  // A hidden page with no active cockpit to follow sends no request.
  const followingCockpit = (typeof centerView !== 'undefined' && centerView === 'matrix');
  if(document.hidden && !trackingIngest && !followingCockpit){ scheduleNextPoll(); return; }
  try{
    const r = await fetch(apiUrl('stats'));
    if(!r.ok){ scheduleNextPoll(); return; }
    const d = await r.json();
    activeJobs = extractActiveJobs(d);

    // Only update or auto-dispose the cockpit when the user is currently viewing it.
    // Never hijack Home, Graph, or a completed document into the cockpit.
    if(followingCockpit){
      if(typeof activeIngest !== 'undefined' && activeIngest && activeIngest.running){
        scheduleNextPoll(1500);
        return;
      }
      const trackedJob = findTrackedCockpitJob(activeJobs);
      if(trackedJob && trackedJob.active){
        syncCockpitFromJob(trackedJob);
        scheduleNextPoll(1500);
        return;
      }
      if(cockpitState && cockpitState.mode === 'staged' && cockpitState.docId){
        try{
          const dr = await fetch(apiUrl('document?id=' + encodeURIComponent(cockpitState.docId)));
          if(dr.ok){
            const dc = await dr.json();
            if(dc && !dc.error && dc.extraction_status !== 'pending'){
              lastStatsSig = [d.documents, d.entities, d.relations].join(':');
              autoCompleteCockpitToDoc(cockpitState.docId);
              return;
            }
          }
        }catch(_){}
        scheduleNextPoll(2500);
        return;
      }
      if(trackedJob && (trackedJob.stage === 'error' || trackedJob.stage === 'cancelled')){
        const errText = trackedJob.msg || (trackedJob.stage === 'cancelled' ? tr("ws.cockpit.cancelled") : tr("ws.cockpit.error"));
        exitCockpitOnError(errText);
        lastStatsSig = [d.documents, d.entities, d.relations].join(':');
        scheduleNextPoll();
        return;
      }
      const completedDocId = (trackedJob && ((trackedJob.result && trackedJob.result.document_id) || trackedJob.doc_id || trackedJob.document_id)) || (cockpitState && cockpitState.docId) || null;
      lastStatsSig = [d.documents, d.entities, d.relations].join(':');
      if(completedDocId){
        autoCompleteCockpitToDoc(completedDocId);
        return;
      }
      disposeCockpitView();
      resumeGraphAfterIngest();
      if(typeof setCenterView === 'function'){
        setCenterView('home');
      }
      scheduleNextPoll();
      return;
    }

    const sig = [d.documents, d.entities, d.relations].join(':');
    if(lastStatsSig === null){
      lastStatsSig = sig;
      scheduleNextPoll();
      return;
    }
    if(sig !== lastStatsSig){
      lastStatsSig = sig;
      if(!graphSuspended){
        refreshGraph();
      }
      if(activeDoc){
        fetch(apiUrl('document?id='+encodeURIComponent(activeDoc))).then(x=>x.json()).then(dc=>{
          if(dc && !dc.error && activeDoc===dc.id){
            curReaderDocData=dc;
            renderDocPanel(dc);
          }
        }).catch(()=>{});
      }
    }
  }catch(e){
    /* network retry */
  }
  scheduleNextPoll();
}
scheduleNextPoll(25000);

// 단일 가시 규칙: degree(스케일)=hidden, 강조 필터(문서 선택 + 검색)=비매치 dim.
// 문서/라벨검색/의미검색이 모두 같은 강조 방식을 공유한다(시각 언어 통일).
// 범례 = 노드 타입 색(비클릭) + 관계 타입 토글 칩(클릭=필터). off 표시 타입은 그래프에서 숨김.
function renderLegend(){
  const nodeleg = allTypes.map(t=>
    '<span><i style="background:'+(TYPE_COLORS[t]||'#8b949e')+'"></i>'+esc(t)+'</span>').join('');
  let rel='';
  if(allRelTypes.length){
    rel = '<span class=lgsep>' + tr("ws.graph.relations_prefix") + '</span> ' + allRelTypes.map((t,i)=>{
      const on = !relFilter || relFilter.has(t);
      return '<button type=button class="reltog'+(on?'':' off')+'" onclick="toggleRel('+i+
        ')" aria-pressed="'+(on?'true':'false')+'" title="' + tr("ws.graph.relation_toggle") + '">'+esc(t)+'</button>';
    }).join(' ');
  }
  document.getElementById('legendbar').innerHTML = nodeleg + rel;
}
function toggleRel(i){
  const t=allRelTypes[i]; if(t===undefined) return;
  if(!relFilter){ relFilter=new Set([t]); }
  else if(relFilter.has(t)){ relFilter.delete(t);
    if(relFilter.size===0) relFilter=null; }
  else { relFilter.add(t);
    if(relFilter.size===allRelTypes.length) relFilter=null; }
  renderLegend();
  const wg = WG();
  if(wg) wg.setRelFilter(relFilter);
}
function nodeLabel(id){
  const wg = WG();
  const n = wg ? wg.getNodeById(id) : null;
  return n ? n.label : id;
}

function updateDegPresets(){
  const btns = document.querySelectorAll('.deg-preset-btn');
  btns.forEach(b => {
    const d = parseInt(b.getAttribute('data-deg'), 10);
    b.classList.toggle('active', curMinDeg === d);
  });
}

function setDeg(v){
  curMinDeg = +v;
  const sl = document.getElementById('fslider');
  if(sl && +sl.value !== curMinDeg) sl.value = curMinDeg;
  const fm = document.getElementById('fmin');
  if(fm) fm.textContent = v;
  updateDegPresets();
  const wg = WG();
  if(wg) wg.setMinDeg(curMinDeg);
}

function isNodeListed(n){
  if(!n || n.isRemote) return false;
  if(n.degree < curMinDeg) return false;
  if(activeDoc && !(n.sources||[]).includes(activeDoc)) return false;
  if(highlightSet && !highlightSet.has(n.id)) return false;
  return true;
}

function togglePathMode(){
  const wg = WG();
  if(!wg) return;
  const curLens = wg.getState().lens;
  if(curLens === 'bridge'){
    wg.setLens('map');
    const b = document.getElementById('pathbtn');
    if(b) b.classList.remove('on');
  } else {
    wg.setLens('bridge', { sourceId: selectedNodeId || null, pickSecond: !selectedNodeId });
    const b = document.getElementById('pathbtn');
    if(b) b.classList.add('on');
  }
}
function setGraphNotice(text){
  const el=document.getElementById('graphnotice');
  if(!el) return;
  el.textContent=text||''; el.classList.toggle('on',!!text);
}

// --- 좌측 문서 패널(일자별 그룹) ---
function dayOf(ts){ if(!ts) return tr("ws.list.no_date");
  return ClaireTime.dayKey(ts); }
// 문서 하나의 목록 아이템 HTML — 즐겨찾기/일반/숨김 목록이 모두 공유(중복 방지).
// 클릭=문서 열기, 제목 좌측의 별표 단추는 stopPropagation으로 즐겨찾기 토글.
function docItemHtml(dc){
  const unread = dc.seen===0, watching = dc.watch===1, pinned = dc.pinned===1, hid = dc.hidden===1;
  const allowPin = canCurate(), allowHide = canReview();
  const pinBtn = allowPin
    ? '<button type="button" class="docpin-btn'+(pinned?' pinned':'')+'" title="'+(pinned?tr("ws.list.unpin"):tr("ws.list.pin"))+'" aria-label="'+(pinned?tr("ws.list.unpin"):tr("ws.list.pin"))+'" onclick="event.stopPropagation();togglePin('+jsArg(dc.id)+','+(!pinned)+')">'+'<span data-icon="star"'+(pinned?' class="filled"':'')+'></span>'+'</button>'
    : (pinned ? '<span class="docpin-icon pinned" title="' + tr("ws.list.pinned") + '"><span data-icon="star" class="filled"></span></span>' : '');
  const hideBtn = allowHide
    ? '<button type="button" class="dochide-btn'+(hid?' hidden-on':'')+'" title="'+(hid?tr("ws.list.unhide"):tr("ws.list.hide"))+'" aria-label="'+(hid?tr("ws.list.unhide"):tr("ws.list.hide"))+'" onclick="event.stopPropagation();toggleHide('+jsArg(dc.id)+','+(!hid)+')"><span data-icon="'+(hid?'eye':'eye-off')+'"></span></button>'
    : '';
  const rail = (allowPin || allowHide) ? '<span class="docitem-rail">'+pinBtn+hideBtn+'</span>' : pinBtn;
  const mergeCount = Number(dc.member_count) || 0;
  const mergeBadge = mergeCount > 1
    ? '<span class="doc-merge-badge" data-merge-badge="1" data-merge-count="' + esc(String(mergeCount)) + '">' + esc(tr("ws.doc_merge.badge", { count: mergeCount })) + '</span>'
    : '';
  const kbBadge = (isThemeWorkspace() && dc.kb_label)
    ? '<span class="doc-merge-badge theme-kb-badge" data-theme-kb-badge="' + esc(String(dc.kb_number || '')) + '">' + esc(dc.kb_label) + '</span>'
    : '';
  return '<div class="docitem'+(dc.id===activeDoc?' active':'')+(unread?' unread':'')+(hid?' hidden-doc':'')+
    '" onclick="selectDoc('+jsArg(dc.id)+')">'+
    '<div class=doctitle-line>'+
    rail+
    (watching?'<span class=wbadge title="' + tr("ws.list.watch") + '"><span data-icon="restore"></span></span>':'')+
    (unread?'<span class=ubadge title="' + tr("ws.list.unread") + '">●</span>':'')+
    '<b>'+esc(dc.title)+'</b>'+kbBadge+mergeBadge+'<span class=st>'+esc(dc.source_type||'')+'</span>'+
    '</div>'+
    (dc.summary?'<p class="cb-prose cb-prose-clamp" lang="'+esc(/^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*$/.test(String(dc.summary_language || dc.lang || '')) ? String(dc.summary_language || dc.lang) : '')+'">'+esc(dc.summary.slice(0,110))+'</p>':'')+'</div>';
}

// --- Theme workspace bar (aggregate view over a theme's active shared KBs) ---
function selectThemeKbFilter(kbNumber){
  if(!isThemeWorkspace()) return;
  const next = String(kbNumber || '').trim();
  if(next === themeKbFilter) return;
  if(activeDoc){
    const cur = docById.get(activeDoc);
    if(next && cur && String(cur.kb_number || '') !== next){
      activeDoc = null;
      if(typeof curReaderDoc !== 'undefined') curReaderDoc = null;
      curReaderDocData = null;
      highlightSet = null;
    }
  }
  themeKbFilter = next;
  loadThemeWorkspaceBar();
  loadThemeDocuments();
  if(graphInitialized) reloadThemeData(true);
  else initGraph();
}
window.selectThemeKbFilter = selectThemeKbFilter;

function loadThemeWorkspaceBar(){
  const bar = document.getElementById('shared-kb-bar');
  if(!bar) return;
  if(!isThemeWorkspace()){
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  const tw = THEME_WORKSPACE;
  const members = Array.isArray(themeMemberKbs) ? themeMemberKbs : [];
  const totalDocs = members.reduce((acc, m) => acc + (Number(m && m.documents) || 0), 0);
  const ktype = tw.knowledge_type === 'fictional' ? 'fictional' : 'real';
  const overviewHref = rootUrl('themes/' + encodeURIComponent(tw.number) + '/');
  let h = '<div class="shared-kb-bar-head">' +
    '<span class="claire-tag ' + (ktype === 'fictional' ? 'fic' : 'acc') + '" data-theme-badge="1">' + esc(tw.label || tr('ws.theme.workspace_badge')) + '</span>' +
    '<span class="claire-tag">' + esc(tr(ktype === 'fictional' ? 'kb.knowledge_type.fictional' : 'kb.knowledge_type.real')) + '</span>' +
    '<a class="claire-btn claire-btn-sm sec" id="theme-overview-link" href="' + esc(overviewHref) + '">' + esc(tr('ws.theme.back_overview')) + '</a>' +
    '</div>';
  if(members.length){
    h += '<div class="theme-kb-filter-row" style="display:flex;flex-direction:column;gap:4px">' +
      '<select id="theme-kb-filter" class="claire-select" aria-label="' + esc(tr('ws.theme.kb_filter_label')) + '">' +
      '<option value=""' + (!themeKbFilter ? ' selected' : '') + '>' + esc(tr('ws.theme.kb_filter_all', { count: totalDocs })) + '</option>' +
      members.map(m => {
        const num = String(m.kb_number || '');
        const count = Number(m.documents) || 0;
        return '<option value="' + esc(num) + '"' + (themeKbFilter === num ? ' selected' : '') + '>' + esc(tr('ws.theme.kb_filter_item', { label: m.label || ('#' + num), count: count })) + '</option>';
      }).join('') +
      '</select>' +
      '<div class="claire-tags" role="group" aria-label="' + esc(tr('ws.theme.kb_filter_label')) + '">' +
      '<button type="button" class="qc-chip-btn" data-theme-kb-chip="" aria-pressed="' + (!themeKbFilter ? 'true' : 'false') + '">' + esc(tr('ws.theme.kb_filter_all', { count: totalDocs })) + '</button>' +
      members.map(m => {
        const num = String(m.kb_number || '');
        const count = Number(m.documents) || 0;
        const active = themeKbFilter === num;
        return '<button type="button" class="qc-chip-btn" data-theme-kb-chip="' + esc(num) + '" aria-pressed="' + (active ? 'true' : 'false') + '">' + esc(tr('ws.theme.kb_filter_item', { label: m.label || ('#' + num), count: count })) + '</button>';
      }).join('') +
      '</div></div>';
  }
  bar.innerHTML = h;
  bar.hidden = false;
  if(window.ClaireUi && typeof window.ClaireUi.enhance === 'function') window.ClaireUi.enhance(bar);
  const sel = bar.querySelector('#theme-kb-filter');
  if(sel) sel.addEventListener('change', function(){ selectThemeKbFilter(sel.value); });
  bar.querySelectorAll('[data-theme-kb-chip]').forEach(btn => {
    btn.addEventListener('click', function(){ selectThemeKbFilter(btn.getAttribute('data-theme-kb-chip') || ''); });
  });
}

// --- Shared knowledge base bar and home cards (shared knowledge base design Section 10.3) ---
// The workspace of a shared knowledge base ("/kb/<number>/") shows the actions of the account on it: join or leave, direct contribution of a document of the personal knowledge base, fork, and the link to the review page. The buttons and the dialogs are those of kb_dialogs.js.
let sharedKbCache = { number: '', kb: null, members: [], loaded: false, promise: null, seq: 0 };
function currentSharedKbNumber(){
  if(isThemeWorkspace() || !isSharedWorkspace()) return '';
  const m = API_BASE.match(KB_PIN_RE);
  return m ? m[1] : '';
}
function resetSharedKbCache(){
  sharedKbCache = { number: '', kb: null, members: [], loaded: false, promise: null, seq: sharedKbCache.seq + 1 };
}
function sharedKbBarActive(){
  return !isThemeWorkspace() && KB_PIN_RE.test(API_BASE) && (AUTH_SCOPE === 'owner' || AUTH_SCOPE === 'write' || AUTH_SCOPE === 'readonly');
}
function sharedKbRoleStateTagHtml(membership, archived, dlgs){
  const roleOrState = membership.role
    ? '<span class="claire-tag ok">' + esc(tr('kb.role.' + membership.role)) + '</span>'
    : (membership.state ? '<span class="claire-tag ' + (membership.state === 'banned' ? 'danger' : 'warn') + '">' + esc(tr('kb.member_state.' + membership.state)) + '</span>' : '');
  const archTag = archived ? '<span class="claire-tag warn">' + esc(dlgs.stateLabel('archived')) + '</span>' : '';
  return roleOrState + archTag;
}
function sharedKbQuickLinksHtml(kb, membership, small){
  const ui = window.ClaireUi;
  if(!kb || !ui) return '';
  const sizeCls = small ? ' claire-btn-sm' : '';
  const idPrefix = small ? 'shared-kb-' : 'home-shared-';
  if(canDocumentMerge()){
    return '<a class="claire-btn' + sizeCls + ' sec" id="' + idPrefix + 'docmerge-link" href="' + esc(rootUrl('syndication?stage=contribute&tab=kb_manage&kb=' + encodeURIComponent(kb.number) + '&subtab=merge')) + '">' + ui.icon('merge') + ' ' + esc(tr('ws.kb.doc_merge_link')) + '</a>';
  }
  if(KB_CAPS.has('people') && !IS_ADMIN && membership.role !== 'moderator' && membership.role !== 'collaborator'){
    return '<a class="claire-btn' + sizeCls + ' sec" id="' + idPrefix + 'moderation-link" href="' + esc(rootUrl('syndication?stage=contribute&tab=kb_manage&kb=' + encodeURIComponent(kb.number))) + '">' + esc(tr('ws.kb.moderation_link')) + '</a>';
  }
  return '';
}
function fetchSharedKbBundle(force){
  const ui = window.ClaireUi;
  const number = currentSharedKbNumber();
  if(!number || !ui){
    resetSharedKbCache();
    return Promise.resolve(null);
  }
  if(!force && sharedKbCache.number === number && sharedKbCache.loaded) return Promise.resolve(sharedKbCache);
  if(!force && sharedKbCache.number === number && sharedKbCache.promise) return sharedKbCache.promise;
  const seq = ++sharedKbCache.seq;
  sharedKbCache.number = number;
  // GET /kb/{number}/ with "Accept: application/json": {"knowledge_base": {...}} with ``role`` and ``membership_state`` of the requester.
  const reqOpts = { cache: 'no-store' };
  const p = Promise.all([
    ui.request(ROOT_BASE + 'kb/' + encodeURIComponent(number) + '/', reqOpts),
    ui.request(ROOT_BASE + 'kb/' + encodeURIComponent(number) + '/members', reqOpts)
  ]).then(([kbRes, membersRes]) => {
    if(seq !== sharedKbCache.seq) return sharedKbCache;
    const kb = kbRes && kbRes.ok && kbRes.data ? kbRes.data.knowledge_base : null;
    const members = (membersRes && membersRes.ok && membersRes.data && Array.isArray(membersRes.data.members)) ? membersRes.data.members : [];
    sharedKbCache.kb = kb;
    sharedKbCache.members = members;
    sharedKbCache.loaded = Boolean(kb);
    sharedKbCache.promise = null;
    return sharedKbCache;
  }).catch(() => {
    if(seq === sharedKbCache.seq) sharedKbCache.promise = null;
    return null;
  });
  sharedKbCache.promise = p;
  return p;
}
function refreshSharedKbAll(force){
  return fetchSharedKbBundle(Boolean(force)).then(() => {
    paintSharedKbBar();
    paintSharedKbHomeCards();
  });
}
function paintSharedKbBar(){
  const bar = document.getElementById('shared-kb-bar');
  if(!bar) return;
  const dlgs = window.ClaireKbDialogs, ui = window.ClaireUi;
  const kb = sharedKbCache.kb;
  if(!sharedKbBarActive() || !dlgs || !ui || !kb || kb.is_personal){ bar.hidden = true; bar.replaceChildren(); return; }
  const membership = dlgs.membershipOf(kb);
  const archived = KB_ARCHIVED || kb.state === 'archived';
  const stateTag = sharedKbRoleStateTagHtml(membership, archived, dlgs);
  const quickLinks = sharedKbQuickLinksHtml(kb, membership, true);
  const casesBtnHtml = window.ClaireScribeTimeline
    ? '<button type="button" class="claire-btn claire-btn-sm sec" id="shared-kb-cases-link">' + ui.icon('briefcase') + ' ' + esc(tr('scribe.title')) + '</button>'
    : '';
  bar.innerHTML = '<div class="shared-kb-bar-head"><span class="claire-tag ' + (kb.knowledge_type === 'fictional' ? 'fic' : 'acc') + '">' + esc(tr('ws.kb.shared_kb_badge')) + '</span>' + stateTag + '</div>' +
    '<div class="claire-actions">' + dlgs.kbActionsHtml(kb, { isAdmin: IS_ADMIN, small: true }) + casesBtnHtml + quickLinks + '</div>' + dlgs.kbMembershipNoteHtml(kb);
  bar.hidden = false;
  if(typeof ui.enhance === 'function') ui.enhance(bar);
  const casesBtn = document.getElementById('shared-kb-cases-link');
  if(casesBtn){
    casesBtn.addEventListener('click', function(){
      if(typeof setCenterView === 'function') setCenterView('home');
      const sec = document.getElementById('home-shared-cases-scribe');
      if(sec && !sec.hidden){
        const top = sec.getBoundingClientRect().top + window.scrollY;
        window.scrollTo({ top: Math.max(0, top - 16), behavior: 'smooth' });
      }
    });
  }
  dlgs.bindKbActions(bar, kb, {
    homeHref: kbHomePath('0'),
    onChanged: function(){ refreshSharedKbAll(true); }
  });
}
function loadSharedKbBar(force){
  if(isThemeWorkspace()){ loadThemeWorkspaceBar(); return; }
  const bar = document.getElementById('shared-kb-bar');
  if(!bar) return;
  const dlgs = window.ClaireKbDialogs, ui = window.ClaireUi;
  if(!sharedKbBarActive() || !dlgs || !ui){ bar.hidden = true; bar.replaceChildren(); return; }
  const number = currentSharedKbNumber();
  if(!force && sharedKbCache.number === number && sharedKbCache.loaded){
    paintSharedKbBar();
    return;
  }
  fetchSharedKbBundle(Boolean(force)).then(() => { paintSharedKbBar(); });
}
let showHidden = false;
function toggleShowHidden(){ if(!canWrite()) return; if(!canReview()) return; showHidden=!showHidden; renderDocs(); }

function onDocqInput(v){
  docSearchActive = true;
  if(serverSearchResults && serverSearchResults.query !== (v||'').trim().toLowerCase()){
    serverSearchResults = null;
  }
  const qEl = document.getElementById('q');
  if(qEl && listMode() === 'docs' && qEl.value !== v){
    qEl.value = v;
    const qclear = document.getElementById('qclear');
    if(qclear) qclear.style.display = v ? 'flex' : 'none';
  }
  renderDocs(v);
}

function clearServerSearch(){
  serverSearchResults = null;
  cancelServerSearch();
  const dq = document.getElementById('docq');
  if(dq){ dq.value = ''; }
  const qEl = document.getElementById('q');
  if(qEl && listMode() === 'docs'){
    qEl.value = '';
    const qclear = document.getElementById('qclear');
    if(qclear) qclear.style.display = 'none';
  }
  docSearchActive = false;
  renderDocs('');
}

function highlightSearchInGraph(){
  if(!serverSearchResults || !serverSearchResults.hits) return;
  const ids = serverSearchResults.hits.map(h => h.id).filter(Boolean);
  if(!ids.length) return;
  setCenterView('entities');
  revealWorkspace('entities');
  highlightSet = new Set(ids);
  const wg = WG();
  if(wg) wg.setSearchMatches(serverSearchResults.query || '', ids);
}

function renderServerDocs(){
  if(!serverSearchResults) return;
  const res = serverSearchResults;
  const ph = document.getElementById('pinnedhead'); if(ph) ph.style.display = 'none';
  const pl = document.getElementById('pinnedlist'); if(pl) pl.replaceChildren();
  const sh = document.getElementById('showhidden'); if(sh){ sh.style.display = 'none'; sh.setAttribute('aria-expanded', 'false'); }
  const hl = document.getElementById('hiddenlist'); if(hl){ hl.replaceChildren(); hl.style.display = 'none'; }

  if(docWindowList) docWindowList.invalidate();
  const dl = document.getElementById('doclist');
  if(dl){
    let html = doclistToolbarHtml();

    if(res.answer){
      html += '<div class="search-ai-card">' +
        '<div class="search-ai-head"><span><span data-icon="info"></span></span> <b>' + tr("ws.search.ai_summary") + '</b></div>' +
        '<div class="search-ai-body">' + esc(res.answer) + '</div>' +
        '</div>';
    }

    const hitCount = (res.hits || []).length;
    html += '<div class="search-action-bar">' +
      (hitCount > 0
        ? '<button type="button" class="sec search-graph-link-btn" onclick="highlightSearchInGraph()" title="' + tr("ws.search.highlight_title") + '">' +
          '<span class="btn-icon"><span data-icon="globe"></span></span> <span class="btn-label">' + tr('ws.search.show_in_graph', { count: hitCount }) + '</span></button>'
        : '') +
      '<button type="button" class="sec search-reset-btn" onclick="clearServerSearch()" title="' + tr("ws.search.reset_title") + '">' + tr("ws.common.close_x") + '</button>' +
      '</div>';

    if(res.docs && res.docs.length){
      html += res.docs.map(docItemHtml).join('');
    } else {
      html += '<p class="hint" style="padding:24px 12px;text-align:center">' + tr("ws.search.no_match") + '</p>';
    }
    dl.innerHTML = html;
  }

  const st = document.getElementById('stat');
  if(st){
    const modeLabel = res.mode === 'hybrid' ? tr("ws.search.semantic") : tr("ws.search.fulltext");
    st.textContent = tr('ws.search.found', { mode: modeLabel, count: res.docs ? res.docs.length : 0 });
  }
  syncGraphDocNav();
}

async function doDocServerSearch(q){
  q = (q || '').trim();
  if(!q){
    clearServerSearch();
    return;
  }
  if(isThemeWorkspace()){
    onDocqInput(q);
    return;
  }
  cancelServerSearch();
  const seq = ++currentSearchSeq;
  let abortController = null;
  if(typeof AbortController !== 'undefined'){
    abortController = new AbortController();
    currentSearchAbort = abortController;
  }
  const isSemantic = hasApiProvider() && AUTH_SCOPE !== 'anonymous' && AUTH_SCOPE !== 'unknown';
  const searchMode = isSemantic ? 'hybrid' : 'fts';
  const shouldSummarize = isSemantic && canWrite();

  const statEl = document.getElementById('stat');
  if(statEl){
    statEl.textContent = isSemantic ? tr("ws.search.ai_running") : tr("ws.search.fts_running");
  }

  let r;
  try {
    const reqOpts = {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        query: q,
        summarize: shouldSummarize,
        limit: 20,
        mode: searchMode
      })
    };
    if(abortController) reqOpts.signal = abortController.signal;
    r = await fetch(apiUrl('search'), reqOpts);
  } catch(e){
    if(abortController && abortController.signal.aborted) return;
    if(seq !== currentSearchSeq) return;
    if(statEl) statEl.textContent = tr("ws.search.failed");
    return;
  }
  if(seq !== currentSearchSeq) return;
  if(r.status === 401 || r.status === 404){
    expireWriteAccess();
    if(statEl) statEl.textContent = tr("ws.common.session_expired_short");
    return;
  }
  if(r.status === 429){
    if(statEl) statEl.textContent = tr("ws.search.rate_limited_short");
    return;
  }
  let d = {};
  try { d = await r.json(); } catch(_) {}
  if(seq !== currentSearchSeq) return;
  if(!r.ok){
    if(statEl) statEl.textContent = tr('ws.search.http_error', { status: r.status });
    return;
  }

  const docScoreMap = new Map();
  const hits = d.hits || [];
  hits.forEach(h => {
    const score = Number(h.score) || 1.0;
    (h.sources || []).forEach(docId => {
      const cur = docScoreMap.get(docId) || 0;
      docScoreMap.set(docId, cur + score);
    });
  });

  // A hit can name a document that is not in the loaded pages. One request gets these documents.
  await loadDocsById([...docScoreMap.keys()]);
  if(seq !== currentSearchSeq) return;

  const matchedDocs = [];
  const queryLower = q.toLowerCase();
  if(allDocs && allDocs.length){
    allDocs.forEach(dc => {
      if(dc.hidden === 1 && !canReview()) return;
      const score = docScoreMap.get(dc.id);
      const titleMatch = (dc.title || '').toLowerCase().includes(queryLower);
      const summaryMatch = (dc.summary || '').toLowerCase().includes(queryLower);
      if(score !== undefined || titleMatch || summaryMatch){
        matchedDocs.push({
          doc: dc,
          rankScore: (score || 0) + (titleMatch ? 2.0 : 0) + (summaryMatch ? 1.0 : 0)
        });
      }
    });
    matchedDocs.sort((a, b) => b.rankScore - a.rankScore);
  }

  const resultDocs = matchedDocs.map(item => item.doc);

  serverSearchResults = {
    mode: d.mode || searchMode,
    query: queryLower,
    answer: d.answer || null,
    docs: resultDocs,
    hits: hits
  };

  renderServerDocs();
}

// --- 목록 영역(aside#docs): 보기별 목록 전환 + 31건 단위 추가 렌더링 ---
// Limits: docs/implementation/IMPLEMENTATION_STATUS.md, section 1.
const LIST_PAGE = 31;
// The entity list is ready (unit LP-3). The graph view shows it; all other views show the document list.
const ENTITY_LIST_READY = true;

// A list that renders LIST_PAGE items first and adds the next page when the sentinel at the end comes into view.
// opts.root: the scroll container, when it is not the container of the rows (default: the container).
// render(items, key, {head, empty}): the same key keeps the rendered count and the scroll position (background refresh); a new key starts from the first page.
// opts.more() and opts.loadMore() (optional, unit LP-5): the items are pages from the server. more() gives {hasMore, error, total}. When all items are rendered and hasMore is true, the sentinel stays and loadMore() gets the next page; the caller then calls render() with the same key. When error is true, a retry control replaces the sentinel, thus a failed request does not repeat.
function createWindowedList(opts){
  const container = opts.container, pageSize = opts.pageSize || LIST_PAGE, renderItem = opts.renderItem, onChange = opts.onChange || function(){};
  let items = [], count = 0, key = null, io = null;
  const hasIO = (typeof IntersectionObserver !== 'undefined');
  function body(from, to){ let h = ''; for(let i = from; i < to; i++) h += renderItem(items[i], i > 0 ? items[i-1] : null, i); return h; }
  function moreState(){ return opts.more ? (opts.more() || {}) : {}; }
  function total(){ const m = moreState(); return (typeof m.total === 'number') ? Math.max(m.total, items.length) : items.length; }
  function tail(){
    if(count < items.length) return '<div class="list-sentinel" aria-hidden="true"></div>';
    const m = moreState();
    if(m.error) return '<div class="list-more-error" role="status">' + tr("ws.list.next_failed") + ' <button type="button" class="sec list-retry">' + tr("ws.common.retry") + '</button></div>';
    if(m.hasMore) return '<div class="list-sentinel" aria-hidden="true"></div>';
    return items.length > pageSize ? '<div class="list-end">— ' + tr('ws.list.end', { count: items.length }) + ' —</div>' : '';
  }
  function onSentinel(){
    if(count < items.length) growTo(count + pageSize);
    else if(opts.loadMore && moreState().hasMore) opts.loadMore();
  }
  if(opts.loadMore) container.addEventListener('click', e => { if(e.target.closest('.list-retry')) opts.loadMore(); });
  function observe(){
    if(io){ io.disconnect(); io = null; }
    const s = container.querySelector('.list-sentinel');
    if(!s || !hasIO) return;
    // A new observer reports the current state at once. Thus the next page loads when the sentinel is still in view.
    io = new IntersectionObserver(es => { if(es.some(e => e.isIntersecting)) onSentinel(); }, {root: opts.root || container, rootMargin: '300px'});
    io.observe(s);
  }
  function growTo(n){
    const target = Math.min(items.length, n);
    const s = container.querySelector('.list-sentinel');
    if(target <= count || !s) return;
    const from = count; count = target;
    s.insertAdjacentHTML('beforebegin', body(from, count));
    if(count >= items.length) s.outerHTML = tail();
    observe();
    onChange(api);
  }
  const api = {
    render(newItems, newKey, o){
      o = o || {};
      const keep = (key !== null && newKey === key);
      // With opts.root, a different element scrolls (the container is a part of its content). Its scroll position stays.
      const top = keep ? container.scrollTop : 0;
      items = newItems || []; key = newKey;
      count = hasIO ? Math.min(items.length, keep ? Math.max(count, pageSize) : pageSize) : items.length;
      container.innerHTML = (o.head || '') + (items.length ? body(0, count) + tail() : (o.empty || ''));
      if(!opts.root) container.scrollTop = top;
      observe();
      onChange(api);
    },
    // Grows the window to the page that contains the item at this index.
    ensureVisible(index){ if(index >= count) growTo(Math.ceil((index + 1) / pageSize) * pageSize); },
    // Other code wrote the container. The next render starts from the first page.
    invalidate(){ if(io){ io.disconnect(); io = null; } key = null; items = []; count = 0; onChange(api); },
    get count(){ return count; },
    get total(){ return total(); },
    get active(){ return key !== null; }
  };
  return api;
}

// --- Document list data: keyset pages from GET /documents (unit LP-5) ---
// Contract: GET /documents in docs/implementation/API_HTTP_CONTRACT.md. Limits: docs/implementation/IMPLEMENTATION_STATUS.md, section 1.2.
// docById has one object for each document that the client knows. A pager has the documents of the list pages for one filter text, in the order of the server. allDocs is all known documents in that order; the code that reads allDocs sees the loaded pages, the pinned documents, the hidden documents, and the documents that a search or a deep link added.
const DOC_DEEP_LINK_LIMIT = 300, DOC_SEARCH_IDS_MAX = 100, DOC_FILTER_DELAY = 300;
let docFilterTimer = null;
const docById = new Map();
let docMainPager = newDocPager(''), docFilterPager = null, docListPager = null, docListTotal = 0, docScrollToActive = false, docPickSeq = 0;
// gen changes when the list of a pager starts again from a new first page. A page response for an earlier gen is ignored. pending is the promise of the load in flight.
function newDocPager(q){ return {q: q, items: [], next: null, total: 0, loaded: false, loading: false, error: false, gen: 0, pending: null}; }
function isLiveDocPager(p){ return p === docMainPager || p === docFilterPager; }
function resetDocStore(){
  docById.clear(); allDocs = [];
  docMainPager = newDocPager(''); docFilterPager = null; docListPager = null; docListTotal = 0;
  return docMainPager;
}
// The order of the server: fetched_at descending (no value is last), then id descending.
function docCmp(a, b){
  const fa = a.fetched_at, fb = b.fetched_at;
  if(fa !== fb){ if(fa == null) return 1; if(fb == null) return -1; return fb - fa; }
  return a.id < b.id ? 1 : (a.id > b.id ? -1 : 0);
}
function internDoc(d){
  const cur = docById.get(d.id);
  if(cur){ Object.assign(cur, d); return cur; }
  docById.set(d.id, d);
  return d;
}
function rebuildAllDocs(){ allDocs = [...docById.values()].sort(docCmp); if(centerView === 'home') renderHome(); }
// The list has the documents that are not hidden and not pinned. The pinned and hidden documents come from two other requests.
function docPagerParams(p){
  const sp = new URLSearchParams({limit: String(LIST_PAGE), hidden: '0', pinned: '0'});
  const kw = p.q.toLowerCase();
  if(kw === 'is:missing-detail' || kw === 'missing:detail') sp.set('detail', 'missing');
  else if(kw === 'is:mismatched' || kw === 'format:mismatch') sp.set('detail', 'mismatched');
  else if(p.q) sp.set('q', p.q);
  return sp;
}
async function fetchDocuments(sp){
  if(isThemeWorkspace()){
    const reqIds = sp.getAll('id').filter(Boolean);
    const tsp = new URLSearchParams();
    if(themeKbFilter) tsp.set('kb', themeKbFilter);
    if(reqIds.length){
      tsp.set('limit', '300');
    } else {
      if(sp.get('q')) tsp.set('q', sp.get('q'));
      if(sp.get('before')) tsp.set('before', sp.get('before'));
      if(sp.get('limit')) tsp.set('limit', sp.get('limit'));
    }
    const qs = tsp.toString();
    const key = 'theme:' + THEME_WORKSPACE.number + ':' + (themeKbFilter || '') + ':' + (reqIds.length ? ('ids:' + [...reqIds].sort().join(',')) : qs);
    return sharedInFlight(docListInFlight, key, async () => {
      const r = await fetch(rootUrl('api/v1/themes/' + encodeURIComponent(THEME_WORKSPACE.number) + '/documents' + (qs ? '?' + qs : '')));
      if(!r.ok) throw new Error('theme documents fetch failed: HTTP ' + r.status);
      const data = await r.json();
      if(data && Array.isArray(data.knowledge_bases)){
        themeMemberKbs = data.knowledge_bases;
        loadThemeWorkspaceBar();
      }
      if(reqIds.length && data && Array.isArray(data.documents)){
        const wanted = new Set(reqIds);
        return Object.assign({}, data, { documents: data.documents.filter(d => d && wanted.has(d.id)) });
      }
      return data;
    });
  }
  const url = apiUrl('documents?' + sp.toString());
  return sharedInFlight(docListInFlight, 'kb:' + url, async () => {
    const r = await fetch(url);
    if(!r.ok) throw new Error('documents fetch failed: HTTP ' + r.status);
    return r.json();
  });
}
function applyDocPage(p, d){
  const have = new Set(p.items.map(x => x.id));
  ((d && d.documents) || []).forEach(x => { if(!have.has(x.id)) p.items.push(internDoc(x)); });
  p.next = (d && d.next_before) || null;
  p.total = (d && typeof d.total === 'number') ? d.total : p.items.length;
  p.loaded = true; p.error = false;
}
// Loads the next page of a pager. A response for a pager that is not in use (the filter text or the knowledge theme changed) is ignored.
// The response of an earlier gen is ignored: a background refresh started the list again while the request was in flight.
function loadDocPage(p){
  if(p.loading || (p.loaded && p.next == null)) return p.pending || Promise.resolve();
  p.loading = true; p.error = false;
  const gen = p.gen;
  p.pending = (async () => {
    try{
      const sp = docPagerParams(p);
      if(p.loaded && p.next) sp.set('before', p.next);
      const d = await fetchDocuments(sp);
      if(isLiveDocPager(p) && gen === p.gen) applyDocPage(p, d);
    }catch(e){
      if(gen === p.gen) p.error = true;
    }
    p.loading = false; p.pending = null;
    if(isLiveDocPager(p)){ rebuildAllDocs(); renderDocs(); }
  })();
  return p.pending;
}
// The pinned documents and the hidden documents (the server gives no hidden document to an anonymous session). A maximum of 300 each.
// seq: the docRefreshSeq of the refresh that calls this function. A response that comes after a newer refresh started does not change the data.
async function loadDocSideLists(seq){
  if(isThemeWorkspace()) return;
  const main = docMainPager;
  const res = await Promise.allSettled([fetchDocuments(new URLSearchParams({pinned: '1'})), fetchDocuments(new URLSearchParams({hidden: '1'}))]);
  if(main !== docMainPager || (seq !== undefined && seq !== docRefreshSeq)) return;
  ['pinned', 'hidden'].forEach((flag, i) => {
    if(res[i].status !== 'fulfilled') return;
    const fresh = new Set();
    (res[i].value.documents || []).forEach(x => { fresh.add(x.id); internDoc(x); });
    // A document that lost the flag on the server.
    docById.forEach(x => { if(x[flag] === 1 && !fresh.has(x.id)) x[flag] = 0; });
  });
}
// Background refresh: gets the first page again and merges it by id. The later pages that the user loaded stay as they are; a change in them shows after a reload.
async function refreshDocPagerHead(p, seq){
  const d = await fetchDocuments(docPagerParams(p));
  if(!isLiveDocPager(p) || seq !== docRefreshSeq) return;
  const fresh = (d.documents || []).map(internDoc), last = fresh[fresh.length - 1];
  const freshIds = new Set(fresh.map(x => x.id)), had = new Set(p.items.map(x => x.id));
  if(d.next_before && last && had.has(last.id)){
    // The loaded documents continue after the new first page. A loaded document in the range of the first page that the server did not send is deleted, pinned, or hidden.
    if(p === docMainPager) p.items.forEach(x => { if(!freshIds.has(x.id) && docCmp(x, last) <= 0 && x.pinned !== 1 && x.hidden !== 1) docById.delete(x.id); });
    p.items = fresh.concat(p.items.filter(x => !freshIds.has(x.id) && docCmp(x, last) > 0));
    if(p.items.length === fresh.length && !p.loading) p.next = d.next_before;
  } else {
    // The first page is the full list, or the loaded documents do not join the new first page (more than one page of new documents). The list starts again from this page. A page request in flight is for the old list: the new gen makes loadDocPage() ignore its response.
    if(p === docMainPager){
      const keep = new Set(docFilterPager ? docFilterPager.items.map(x => x.id) : []);
      p.items.forEach(x => { if(!freshIds.has(x.id) && !keep.has(x.id) && x.pinned !== 1 && x.hidden !== 1) docById.delete(x.id); });
    }
    p.gen++;
    p.items = fresh; p.next = d.next_before || null;
  }
  p.total = (typeof d.total === 'number') ? d.total : p.items.length;
  p.error = false;
}
let docRefreshSeq = 0;
async function refreshDocs(opts){
  const main = docMainPager;
  // The first page did not load (an error): the background refresh sends the request again.
  if(!main.loaded){ if(main.error && !main.loading) loadDocPage(main); return; }
  const force = Boolean(opts && opts.force);
  if(refreshDocsInFlight){
    if(force && (Date.now() - refreshDocsStartedAt) >= 50) refreshDocsQueued = true;
    return refreshDocsInFlight;
  }
  refreshDocsStartedAt = Date.now();
  const seq = ++docRefreshSeq;
  const p = (async () => {
    const jobs = [refreshDocPagerHead(main, seq), loadDocSideLists(seq)];
    if(docFilterPager && docFilterPager.loaded) jobs.push(refreshDocPagerHead(docFilterPager, seq));
    await Promise.allSettled(jobs);
    if(main !== docMainPager || seq !== docRefreshSeq) return;
    rebuildAllDocs();
    const docq = document.getElementById('docq');
    renderDocs(docq ? docq.value : '');
  })().finally(() => {
    if(refreshDocsInFlight === p) refreshDocsInFlight = null;
    if(refreshDocsQueued){
      refreshDocsQueued = false;
      refreshDocs({ force: true });
    }
  });
  refreshDocsInFlight = p;
  return p;
}
// Makes a document known to the client and, when it is in the list order after the loaded pages, loads the pages up to it (one request, a maximum of DOC_DEEP_LINK_LIMIT documents). False when the server does not give the document to this session.
async function ensureDocLoaded(id){
  const main = docMainPager;
  if(main.items.some(x => x.id === id)) return true;
  let doc = docById.get(id) || null;
  if(!doc){
    const d = await fetchDocuments(new URLSearchParams([['id', id]]));
    if(main !== docMainPager) return false;
    doc = (d.documents && d.documents[0]) ? internDoc(d.documents[0]) : null;
  }
  if(!doc) return false;
  // A scroll load in flight uses the same cursor: wait for it, then hold the pager so that no scroll load starts during this request.
  while(main.pending) await main.pending;
  if(main !== docMainPager) return false;
  if(main.items.some(x => x.id === id)){ rebuildAllDocs(); return true; }
  if(doc.pinned !== 1 && doc.hidden !== 1 && main.loaded && main.next){
    const sp = docPagerParams(main);
    sp.set('limit', String(DOC_DEEP_LINK_LIMIT)); sp.set('before', main.next);
    const gen = main.gen;
    main.loading = true;
    try{
      const d = await fetchDocuments(sp);
      if(main !== docMainPager) return false;
      if(gen === main.gen) applyDocPage(main, d);
    }catch(_){
    }finally{ main.loading = false; }
  }
  rebuildAllDocs();
  return true;
}
// Gets the documents with these identifiers that the client does not know (search results). A maximum of DOC_SEARCH_IDS_MAX identifiers in one request.
async function loadDocsById(ids){
  const main = docMainPager, missing = [...new Set(ids)].filter(id => id && !docById.has(id)).slice(0, DOC_SEARCH_IDS_MAX);
  if(!missing.length) return;
  try{
    const d = await fetchDocuments(new URLSearchParams(missing.map(id => ['id', id])));
    if(main !== docMainPager) return;
    (d.documents || []).forEach(internDoc);
    rebuildAllDocs();
  }catch(_){}
}
// The pager of the list for this filter text. A new filter text makes a new pager; a response for the old pager is ignored.
function docPagerFor(q){
  if(!q) return docMainPager;
  if(!docFilterPager || docFilterPager.q !== q) docFilterPager = newDocPager(q);
  return docFilterPager;
}
// A pin or hide change in the client. A document that comes back to the list goes to its position when that position is in the loaded pages.
function docListPlace(d){
  const p = docMainPager;
  if(!d || d.pinned === 1 || d.hidden === 1 || !p.loaded || p.items.includes(d)) return;
  const lastItem = p.items[p.items.length - 1];
  if(p.next != null && lastItem && docCmp(d, lastItem) > 0) return;
  p.items.push(d); p.items.sort(docCmp); p.total += 1;
}

let docWindowList = null;
function docWindow(){
  if(docWindowList) return docWindowList;
  const dl = document.getElementById('doclist');
  if(!dl) return null;
  docWindowList = createWindowedList({
    container: dl,
    renderItem: (dc, prev) => {
      const day = dayOf(dc.fetched_at);
      return ((!prev || dayOf(prev.fetched_at) !== day) ? '<div class=dday>' + day + '</div>' : '') + docItemHtml(dc);
    },
    more: () => { const p = docListPager; return p ? {hasMore: p.next != null, error: p.error, total: docListTotal} : {}; },
    loadMore: () => { if(docListPager) loadDocPage(docListPager); },
    onChange: updateListTitle
  });
  dl.addEventListener('scroll', syncListTopBtn, {passive: true});
  return docWindowList;
}
function listMode(){
  if(!ENTITY_LIST_READY) return 'docs';
  return centerView === 'entities' ? 'entities' : 'docs';
}
function updateListTitle(){
  const el = document.getElementById('listtitle'); if(!el) return;
  const ent = listMode() === 'entities', w = ent ? entWindowList : docWindowList, name = ent ? tr("list.entities") : tr("list.documents");
  // The row with the mark 필터 밖 is not a matching entity, thus the two numbers do not include it.
  const extra = (ent && entOutId != null) ? 1 : 0;
  el.innerHTML = (w && w.active && w.total) ? name + ' <b>' + (w.count - extra) + '</b> / ' + (w.total - extra) : name;
}
// Sets the visible list for the center view. setCenterView() calls this function.
function syncListPane(){
  const docsEl = document.getElementById('docs'); if(!docsEl) return;
  const mode = listMode();
  if(lastListMode && lastListMode !== mode) resetListFilter(lastListMode);
  lastListMode = mode;
  docsEl.dataset.list = mode;
  docsEl.setAttribute('aria-label', mode === 'entities' ? tr("ws.list.entities_label") : tr("ws.list.docs_label"));
  if(mode === 'entities') renderEntityList();
  else { const wg = WG(); if(wg) wg.setHoverEntity(null); }
  updateListTitle();
  syncListTopBtn();
  if(typeof updateCenterSearchMode === 'function') updateCenterSearchMode();
}
// The list filter belongs to one list. A change of the list removes the text and the effect of the filter on the list before.
function resetListFilter(prevMode){
  const q = document.getElementById('q');
  if(!q || !q.value) return;
  q.value = '';
  const dq = document.getElementById('docq'); if(dq) dq.value = '';
  if(prevMode === 'entities'){
    if(typeof onSearchInput === 'function') onSearchInput('');
  } else {
    docSearchActive = false;
    serverSearchResults = null;
    if(typeof cancelServerSearch === 'function') cancelServerSearch();
    renderDocs('');
  }
}
// A search in the document bodies from the command palette. The result shows in the document list.
function runFullTextSearch(query){
  const v = String(query || '').trim(); if(!v) return;
  if(centerView !== 'documents' && typeof setCenterView === 'function') setCenterView('documents');
  if(mobileMQ.matches){ if(typeof openDocDrawer === 'function') openDocDrawer(); }
  const q = document.getElementById('q'); if(q) q.value = v;
  const dq = document.getElementById('docq'); if(dq) dq.value = v;
  updateCenterSearchMode();
  doDocServerSearch(v);
}
// The scroll container of the visible list.
function listScroller(){ return document.getElementById(listMode() === 'entities' ? 'entlist' : 'doclist'); }
function syncListTopBtn(){
  const btn = document.getElementById('listtopbtn'), dl = listScroller();
  if(!btn || !dl) return;
  btn.hidden = !(dl.scrollTop > dl.clientHeight * 2);
}
function scrollListTop(){
  const dl = listScroller(); if(!dl) return;
  dl.scrollTo({top: 0, behavior: reducedMotionMQ.matches ? 'auto' : 'smooth'});
  dl.focus && dl.focus({preventScroll: true});
}
window.syncListPane = syncListPane;

// --- 엔티티 목록(그래프 보기): GET /graph 의 노드 데이터로 만들고, 그래프와 같은 필터를 쓴다 ---
// Limits: docs/implementation/IMPLEMENTATION_STATUS.md, section 1.3.
const ENT_OBS_PREVIEW = 5, ENT_REL_GROUP_OPEN_MAX = 10;
let entWindowList = null, entSort = 'degree', entOpenId = null, entDetail = null, entObsAll = false, entLastSig = null, entMaxDeg = 1, entOutId = null, entScrollToId = null, entLastDetail = null, entChipsHtml = null;
// The open or closed state that the user set for each 연결 group of the open row (relation type → boolean). It is empty after the open row changes.
// The click handler of the list writes it at the time of the click on the summary (a key press on the summary also sends a click). The toggle event of a details element is not used: it comes in a later task, and a render before that task removes the element, thus the listener on the list never gets the event. The browser also sends a toggle event for each open details element that a render inserts.
const entRelOpen = new Map();
function entWindow(){
  if(entWindowList) return entWindowList;
  const el = document.getElementById('entlist');
  if(!el) return null;
  entWindowList = createWindowedList({container: el, renderItem: entItemHtml, onChange: updateListTitle});
  el.addEventListener('scroll', syncListTopBtn, {passive: true});
  el.addEventListener('click', onEntListClick);
  el.addEventListener('keydown', onEntListKeydown);
  // Only a mouse pointer sets the hover state. A tap on a touch screen must not leave the highlight on.
  el.addEventListener('pointerover', e => { if(e.pointerType !== 'mouse') return; const it = e.target.closest('.entitem'); hoverEntityNode(it ? it.dataset.entId : null); });
  el.addEventListener('pointerleave', e => { if(e.pointerType !== 'mouse') return; hoverEntityNode(null); });
  return entWindowList;
}
// Pointer on a row: the graph engine shows its hover state for the node. The camera does not move.
function hoverEntityNode(id){ const wg = WG(); if(wg) wg.setHoverEntity(id); }
function entDocCount(n){
  if(!n) return 0;
  if(Array.isArray(n.sources)) return n.sources.length;
  if(typeof n.sourceCount === 'number') return n.sourceCount;
  if(typeof n.docCount === 'number') return n.docCount;
  if(typeof n.doc_count === 'number') return n.doc_count;
  if(Array.isArray(n.docs)) return n.docs.length;
  return 0;
}
function entCmp(a, b){
  if(entSort === 'docs'){
    const dd = entDocCount(b) - entDocCount(a);
    if(dd !== 0) return dd;
    if(b.degree !== a.degree) return (b.degree || 0) - (a.degree || 0);
  } else if(entSort === 'degree'){
    if(b.degree !== a.degree) return (b.degree || 0) - (a.degree || 0);
    const dd = entDocCount(b) - entDocCount(a);
    if(dd !== 0) return dd;
  }
  return String(a.label).localeCompare(String(b.label));
}
function setEntitySort(mode){
  entSort = (mode === 'name' || mode === 'docs') ? mode : 'degree';
  document.querySelectorAll('.entsort-btn').forEach(b => { const on = b.dataset.sort === entSort; b.classList.toggle('active', on); b.setAttribute('aria-pressed', on ? 'true' : 'false'); });
  const hint = document.getElementById('entsort-hint');
  if(hint){
    hint.textContent = tr(entSort === 'docs' ? 'ws.list.sort_hint_docs' : (entSort === 'name' ? 'ws.list.sort_hint_name' : 'ws.list.sort_hint_degree'));
  }
  renderEntityList();
}
function entItemHtml(n){
  const active = (n.id === selectedNodeId), out = (n.id === entOutId), deg = n.degree || 0;
  const docs = entDocCount(n);
  const direct = (typeof n.assertedDegree === 'number') ? n.assertedDegree : deg;
  const inferred = (typeof n.inferredDegree === 'number') ? n.inferredDegree : 0;
  const neighbors = (typeof n.neighborCount === 'number') ? n.neighborCount : deg;
  const tip = tr('ws.list.ent_metric_tip', { direct: direct, inferred: inferred, neighbors: neighbors });
  const pillText = tr('ws.list.ent_metric_pill', { deg: deg, docs: docs });
  const c = TYPE_COLORS[n.group] || '#8b949e';
  let h = '<div class="entitem' + (active ? ' active' : '') + '" role="listitem" data-ent-id="' + esc(n.id) + '" onmouseenter="setEntityHoverHighlight(' + jsArg(n.id) + ')" onmouseleave="clearEntityHoverHighlight()">';
  h += '<button type="button" class="entrow" aria-pressed="' + (active ? 'true' : 'false') + '">';
  h += '<span class="entline"><i class="entdot" style="background:' + c + '"></i><span class="entname">' + esc(n.label) + '</span>';
  if(out) h += '<span class="entout" title="' + tr("ws.ent.outside_title") + '">' + tr("ws.ent.outside") + '</span>';
  h += '<small class="enttype">' + esc(n.group || '') + '</small></span>';
  h += '<span class="entmeta-row"><span class="entdeg" title="' + esc(tip) + '">' + esc(pillText) + '</span>';
  h += '<span class="entbar" aria-hidden="true"><i style="width:' + Math.round(100 * deg / entMaxDeg) + '%"></i></span></span></button>';
  return h + '</div>';
}
function entBodyHtml(n){
  const d = entDetail;
  let h = '<div class="wv-curation-row">';
  h += '<button type="button" class="sec entgo" data-ent-act="go">' + tr("ws.ent.show_in_graph") + '</button>';
  if(d && !d.error){
    if(d.worldview === 'real' && d.wikidata_qid){
      h += '<button type="button" class="sec" data-wikidata-export="' + esc(d.id) + '" data-wikidata-qid="' + esc(d.wikidata_qid) + '" title="' + esc(tr("worldview.unit.wikidata_export_title")) + '">' + esc(tr("worldview.unit.wikidata_export")) + '</button>';
    }
  }
  h += '</div>';
  if(!d) return h + '<p class="hint">' + tr("ws.list.loading") + '</p>';
  if(d.error) return h + '<p class="hint">' + (d.failed ? tr("ws.ent.load_failed") : tr("ws.node.not_found")) + '</p>';
  const obs = d.observations || [], nb = d.neighbors || [];
  h += '<h4>' + tr("ws.ent.observations") + '</h4>';
  if(!obs.length) h += '<p class="hint">' + tr("ws.ent.no_observations") + '</p>';
  else {
    const shownObs = entObsAll ? obs : obs.slice(0, ENT_OBS_PREVIEW);
    h += '<ul class="entobs">' + shownObs.map(o => '<li>' + esc(o) + '</li>').join('') + '</ul>';
    if(obs.length > shownObs.length) h += '<button type="button" class="entmore" data-ent-act="more">' + tr('ws.ent.more', { count: obs.length - shownObs.length }) + '</button>';
  }
  h += '<h4>' + tr('ws.ent.connections', { count: nb.length }) + '</h4>';
  if(!nb.length) return h + '<p class="hint">' + tr("ws.ent.no_connections") + '</p>';
  // Groups by relation type. The group with the most items is first.
  const groups = new Map();
  nb.forEach(x => { if(!groups.has(x.rel)) groups.set(x.rel, []); groups.get(x.rel).push(x); });
  [...groups.entries()].sort((a, b) => b[1].length - a[1].length || String(a[0]).localeCompare(String(b[0]))).forEach(g => {
    const relOpen = entRelOpen.has(String(g[0])) ? entRelOpen.get(String(g[0])) : g[1].length <= ENT_REL_GROUP_OPEN_MAX;
    h += '<details class="entrel" data-rel="' + esc(g[0]) + '"' + (relOpen ? ' open' : '') + '><summary><span class="rel">' + esc(g[0]) + '</span> <span class="entrel-count">' + g[1].length + '</span></summary><ul>';
    h += g[1].map(x => {
      return '<li>' + (x.dir == 'out' ? '→' : '←') + ' <a href="#" data-ent-go="' + esc(x.id) + '">' + esc(x.name) + '</a> <small>' + esc(x.type) + '</small></li>';
    }).join('') + '</ul></details>';
  });
  return h;
}
function entRowEl(id){
  const el = document.getElementById('entlist'); if(!el || id == null) return null;
  return [...el.querySelectorAll('.entitem')].find(x => x.dataset.entId === String(id)) || null;
}
function renderEntityChips(){
  const box = document.getElementById('entchips'); if(!box) return;
  const chips = [];
  if(curMinDeg > 0) chips.push(tr('ws.ent.chip_degree', { count: curMinDeg }));
  if(activeDoc){ const dc = allDocs.find(x => x.id === activeDoc); chips.push(tr('ws.ent.chip_doc', { title: (dc && dc.title) || activeDoc })); }
  if(highlightSet) chips.push(tr('ws.ent.chip_search', { count: highlightSet.size }));
  const html = chips.length ? chips.map(t => '<span class="entchip" title="' + esc(t) + '">' + esc(t) + '</span>').join('') + '<button type="button" class="entchip-reset" onclick="resetEntityFilters()" title="' + tr("ws.ent.reset_title") + '" aria-label="' + tr("ws.ent.reset_title") + '">' + tr("ws.ent.reset") + '</button>' : '';
  if(html === entChipsHtml) return;
  entChipsHtml = html;
  box.hidden = !chips.length;
  box.innerHTML = html;
}
function resetEntityFilters(){
  const box = document.getElementById('entchips');
  const hadFocus = !!(box && box.contains(document.activeElement));
  cancelServerSearch(); currentSearchSeq++; clearTimeout(searchDebounce);
  const q = document.getElementById('q'); if(q) q.value = '';
  const qclear = document.getElementById('qclear'); if(qclear) qclear.style.display = 'none';
  const wg = WG();
  if(highlightSet){ highlightSet = null; if(wg) wg.setSearchMatches('', null); }
  if(activeDoc){ activeDoc = null; if(wg) wg.setActiveDoc(null); renderDocs(); syncGraphDocNav(); }
  setDeg(0);
  if(hadFocus && !(box && box.contains(document.activeElement))){ const b = document.querySelector('.entsort-btn.active'); if(b) b.focus({preventScroll: true}); }
}
function renderEntityList(){
  const wg = WG();
  const primaryNodes = wg ? wg.getPrimaryNodes() : [];
  if(listMode() !== 'entities' || !wg || !wg.getModel()) return;
  const w = entWindow(); if(!w) return;
  if(entOpenId != null && !wg.getNodeById(entOpenId)){ entOpenId = null; entDetail = null; }
  const items = [];
  let maxDeg = 1;
  for(let i = 0; i < primaryNodes.length; i++){
    const n = primaryNodes[i];
    if(n.degree > maxDeg) maxDeg = n.degree;
    if(isNodeListed(n)) items.push(n);
  }
  entMaxDeg = maxDeg;
  items.sort(entCmp);
  const pinId = (entOpenId != null) ? entOpenId : selectedNodeId;
  const pinNode = (pinId != null) ? wg.getNodeById(pinId) : null;
  entOutId = (pinNode && !pinNode.isRemote && !isNodeListed(pinNode)) ? pinId : null;
  if(entOutId != null) items.unshift(pinNode);
  renderEntityChips();
  const key = ['ent', entSort, curMinDeg, activeDoc || '', highlightSet ? [...highlightSet].join(',') : ''].join('|');
  const sig = key + '#' + items.map(n => n.id + ':' + n.degree + ':' + n.label + ':' + n.group + ':' + (n.unitWorldview || '') + ':' + (n.mixed ? '1' : '0')).join(';') + '#' + [entOutId, entOpenId, selectedNodeId, entObsAll].join('|');
  const scrollId = entScrollToId; entScrollToId = null;
  const el = document.getElementById('entlist');
  if(sig !== entLastSig || entDetail !== entLastDetail){
    entLastSig = sig; entLastDetail = entDetail;
    const focusItem = (document.activeElement && el.contains(document.activeElement)) ? document.activeElement.closest('.entitem') : null;
    const focusId = focusItem ? focusItem.dataset.entId : null;
    w.render(items, key, {empty: '<p class="hint" style="padding:10px">' + (primaryNodes.length ? tr("ws.ent.none_filtered") : tr("ws.ent.none")) + '</p>'});
    if(entOpenId != null){ const oi = items.findIndex(n => n.id === entOpenId); if(oi >= 0) w.ensureVisible(oi); }
    if(focusId != null && !el.contains(document.activeElement)){ const r = entRowEl(focusId); if(r) r.querySelector('.entrow').focus({preventScroll: true}); }
    syncListTopBtn();
  }
  if(scrollId != null){
    const i = items.findIndex(n => n.id === scrollId);
    if(i >= 0){ w.ensureVisible(i); scrollEntRowIntoView(entRowEl(scrollId)); }
  }
}
// Scrolls only the list container, not the page. A row that is higher than the container shows from its top.
function scrollEntRowIntoView(r){
  const el = document.getElementById('entlist'); if(!el || !r) return;
  const rr = r.getBoundingClientRect(), er = el.getBoundingClientRect();
  if(rr.top < er.top) el.scrollTop -= er.top - rr.top;
  else if(rr.bottom > er.bottom) el.scrollTop += Math.min(rr.top - er.top, rr.bottom - er.bottom);
}
// loadNode() calls this function before its request: the row of the node opens (in the loading state) and the list scrolls to it.
function openEntityRow(id){
  if(entOpenId !== id){ entRelOpen.clear(); entObsAll = false; entDetail = null; }
  else if(entDetail && entDetail.id !== id) entDetail = null;
  entOpenId = id;
  entScrollToId = id;
  renderEntityList();
}
// loadNode() calls this function with the response of GET /node. An old response for a different row is ignored.
function setEntityRowDetail(id, d){
  if(entOpenId !== id) return;
  entDetail = d || {error: true};
  entScrollToId = id;
  renderEntityList();
}
// A knowledge theme change: the two lists start from the first page and no entity row is open.
function resetListWindows(){
  if(docWindowList) docWindowList.invalidate();
  if(entWindowList) entWindowList.invalidate();
  entLastSig = null; entOpenId = null; entDetail = null; entObsAll = false; entRelOpen.clear();
}
function closeEntityRow(){
  entOpenId = null; entDetail = null; entObsAll = false; entRelOpen.clear();
  renderEntityList();
}
// A click on a row or on a neighbor: one GET /node request through loadNode(). The graph selects the node and the camera moves to it.
function copyEntityLink(btn){
  const url = window.location.origin + btn.dataset.entityPath;
  const done = () => { const old = btn.innerHTML; btn.textContent = tr("ws.node.link_copied"); setTimeout(() => { btn.innerHTML = old; }, 1500); };
  if(navigator.clipboard && navigator.clipboard.writeText){ navigator.clipboard.writeText(url).then(done).catch(() => window.prompt(tr("ws.node.copy_link"), url)); }
  else { window.prompt(tr("ws.node.copy_link"), url); }
}
async function toggleEntityLinkAccess(btn){
  const id = btn.dataset.entityId, on = btn.dataset.linkAccess !== '1';
  try{
    const r = await fetch(apiUrl('entities/' + encodeURIComponent(id) + '/share'), {method: on ? 'POST' : 'DELETE', headers: {'Content-Type': 'application/json'}, body: '{}'});
    if(!r.ok) throw new Error('HTTP ' + r.status);
    if(selectedNodeId === id) loadNode(id);
  }catch(_){ alert(tr("ws.node.link_access_failed")); }
}
function selectEntity(id){
  selectedNodeId = id;
  loadNode(id);
}
function onEntListClick(e){
  const item = e.target.closest('.entitem'); if(!item) return;
  const id = item.dataset.entId;
  if(!e.target.closest('.entrow')) return;
  // Clicking an entity selects it into the center ontology inspector and focuses it in the right-hand dock if open.
  if(mobileMQ.matches && typeof closeDocDrawer === 'function') closeDocDrawer({ restoreFocus: false, skipHistoryBack: true });
  selectEntity(id);
  const wg = WG();
  if(wg && typeof wg.setWorkspaceTab === 'function') wg.setWorkspaceTab('detail');
}
// ArrowUp and ArrowDown move the focus between rows. Escape closes the open row. Enter and Space are the default button keys.
function onEntListKeydown(e){
  const el = e.currentTarget;
  if(e.key === 'ArrowDown' || e.key === 'ArrowUp'){
    const row = e.target.closest('.entrow'); if(!row) return;
    const rows = [...el.querySelectorAll('.entrow')], next = rows[rows.indexOf(row) + (e.key === 'ArrowDown' ? 1 : -1)];
    e.preventDefault();
    if(next) next.focus();
  } else if(e.key === 'Escape'){
    if(selectedNodeId != null){
      const id = selectedNodeId;
      e.preventDefault(); e.stopPropagation();
      deselectEntity();
      const r = entRowEl(id); if(r) r.querySelector('.entrow').focus({preventScroll: true});
      return;
    }
    if(entOpenId != null){
      const id = entOpenId;
      e.preventDefault(); e.stopPropagation();
      closeEntityRow();
      const r = entRowEl(id); if(r) r.querySelector('.entrow').focus({preventScroll: true});
    }
  }
}

function renderDocs(filter){
  // rawQ goes to the server as the user typed it (SQLite LIKE folds the case of ASCII letters only). q is for the local match.
  const rawQ = (filter !== undefined ? filter : (document.getElementById('docq') ? document.getElementById('docq').value : '')).trim();
  const q = rawQ.toLowerCase();
  if(serverSearchResults && serverSearchResults.query === q){
    renderServerDocs();
    return;
  }
  if(docSearchActive && q){
    cancelServerSearch();
    currentSearchSeq++;
  }
  if(docSearchActive && !q){
    const ph = document.getElementById('pinnedhead'); if(ph) ph.style.display = 'none';
    const pl = document.getElementById('pinnedlist'); if(pl) pl.replaceChildren();
    if(docWindowList) docWindowList.invalidate();
    const dl = document.getElementById('doclist'); if(dl) dl.innerHTML = doclistToolbarHtml() + '<p class="hint" style="padding:16px 12px;text-align:center"><span data-icon="search"></span> ' + tr("ws.search.need_query") + '</p>';
    const sh = document.getElementById('showhidden'); if(sh){ sh.style.display = 'none'; sh.setAttribute('aria-expanded', 'false'); }
    const hl = document.getElementById('hiddenlist'); if(hl){ hl.replaceChildren(); hl.style.display = 'none'; }
    syncGraphDocNav();
    return;
  }
  const match = dc => {
    if(!q) return true;
    if(q === 'is:missing-detail' || q === 'missing:detail'){
      return !dc.has_detail;
    }
    if(q === 'is:mismatched' || q === 'format:mismatch'){
      const targetFmt = (window.currentFormatStatus && window.currentFormatStatus.configured) || 'adoc';
      return dc.has_detail && (dc.detail_format || 'md').toLowerCase() !== targetFmt.toLowerCase();
    }
    return (dc.title+' '+(dc.summary||'')).toLowerCase().includes(q);
  };
  // The list rows are the server pages for this filter text. The first page of a new filter text is not loaded yet: the list keeps its rows until the response comes, then loadDocPage() calls this function again.
  const pager = docPagerFor(rawQ);
  if(!pager.loaded && !pager.error){
    // The first page of a filter text is requested when the typing stops (DOC_FILTER_DELAY ms), thus one key press sends no request.
    if(pager !== docMainPager){
      clearTimeout(docFilterTimer);
      docFilterTimer = setTimeout(() => { if(pager === docFilterPager) loadDocPage(pager); }, DOC_FILTER_DELAY);
    }
    syncGraphDocNav();
    return;
  }
  // 숨김(hidden)은 기본 목록·즐겨찾기 양쪽에서 제외(목록 전용 숨김, 그래프는 안 건드림).
  // The pinned and hidden documents are all in the client, thus the filter text selects them here.
  const pinned = allDocs.filter(dc=> dc.hidden!==1 && dc.pinned===1 && match(dc));
  const rest = pager.items.filter(dc=> dc.hidden!==1 && dc.pinned!==1);
  const hiddenDocs = allDocs.filter(dc=> dc.hidden===1 && match(dc));
  // The total of the server counts the documents that were not pinned and not hidden at the time of the request. A document of the loaded pages that the client pinned or hid after that is not in the list.
  docListPager = pager;
  docListTotal = (pager.next == null) ? rest.length : Math.max(rest.length, pager.total - (pager.items.length - rest.length));

  const ph = document.getElementById('pinnedhead');
  if(ph){
    ph.style.display = pinned.length ? '' : 'none';
    ph.textContent = tr('ws.list.pinned_count', { count: pinned.length });
  }
  const pl = document.getElementById('pinnedlist'); if(pl){ pl.innerHTML = pinned.map(docItemHtml).join(''); if(window.ClaireUi) window.ClaireUi.enhance(pl); }

  const dw = docWindow();
  if(dw){
    // The same search text keeps the rendered count and the scroll position. A new search text starts from the first 31 documents.
    dw.render(rest, 'docs:' + q, {head: doclistToolbarHtml(), empty: pager.error ? '<div class="list-more-error" role="status">' + tr("ws.list.docs_failed") + ' <button type="button" class="sec list-retry">' + tr("ws.common.retry") + '</button></div>' : '<p class=hint style="padding:10px">' + tr("ws.list.no_docs") + '</p>'});
    if(window.ClaireUi){ const dl = document.getElementById('doclist'); if(dl) window.ClaireUi.enhance(dl); }
    const activeIndex = activeDoc ? rest.findIndex(dc => dc.id === activeDoc) : -1;
    if(activeIndex >= 0) dw.ensureVisible(activeIndex);
    // After a deep link, the list scrolls to the row of the open document one time, when the list is in view.
    if(docScrollToActive && activeIndex >= 0){
      const dl = document.getElementById('doclist'), row = dl.querySelector('.docitem.active');
      if(row && dl.offsetParent !== null){
        docScrollToActive = false;
        const rr = row.getBoundingClientRect(), er = dl.getBoundingClientRect();
        if(rr.top < er.top || rr.bottom > er.bottom) dl.scrollTop += rr.top - er.top - Math.max(0, (er.height - rr.height) / 2);
      }
    }
    syncListTopBtn();
  }

  const sh=document.getElementById('showhidden');
  const hl=document.getElementById('hiddenlist');
  // readonly 는 숨기기/해제 버튼이 없어 이 구간이 눌러도 소용없는 관리용 UI — 아예 숨김.
  if(!canReview() || !hiddenDocs.length){
    if(sh){ sh.style.display='none'; sh.setAttribute('aria-expanded', 'false'); }
    if(hl){ hl.replaceChildren(); hl.style.display='none'; }
  }else{
    if(sh){
      sh.style.display='';
      sh.setAttribute('aria-expanded', showHidden ? 'true' : 'false');
      sh.textContent = (showHidden?'▲ ':'▼ ')+tr(showHidden ? 'ws.list.hidden_collapse' : 'ws.list.hidden_show', { count: hiddenDocs.length });
    }
    if(hl){
      const prevScroll = hl.scrollTop;
      hl.innerHTML = showHidden ? hiddenDocs.map(docItemHtml).join('') : '';
      hl.style.display = showHidden ? 'block' : 'none';
      if(showHidden && prevScroll > 0) hl.scrollTop = prevScroll;
      if(showHidden && window.ClaireUi) window.ClaireUi.enhance(hl);
    }
  }
  const st = document.getElementById('stat');
  if(st){
    if(q){
      st.textContent = tr('ws.list.found', { count: docListTotal + pinned.length });
    } else {
      const wg = WG();
      const entCount = wg ? wg.getPrimaryNodes().length : 0;
      st.innerHTML = tr('ws.list.doc_count', { count: docListTotal + pinned.length + hiddenDocs.length }) +
        (entCount ? ' (' + tr('ws.list.entity_count', { count: entCount }) + ')' : '');
    }
  }
  syncGraphDocNav();
}

function filterDocsByMissingDetail(){
  const docq = document.getElementById('docq');
  if(docq){
    docq.value = 'is:missing-detail';
  }
  if(typeof openDocDrawer === 'function') openDocDrawer();
  renderDocs('is:missing-detail');
}

function filterDocsByFormatMismatch(){
  const docq = document.getElementById('docq');
  if(docq){
    docq.value = 'is:mismatched';
  }
  if(typeof openDocDrawer === 'function') openDocDrawer();
  renderDocs('is:mismatched');
}
// 즐겨찾기/숨기기 토글 — 낙관적 갱신(즉시 반영) 후 서버 반영, 실패하면 되돌림.
async function togglePin(id, val){
  if(!canWrite()) return false;
  if(!canCurate()) return false;
  const d=allDocs.find(x=>x.id===id); if(d){ d.pinned = val?1:0; docListPlace(d); }
  renderDocs(document.getElementById('docq').value);
  try{
    const r=await fetch(apiUrl('document/pin'),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({id:id, pinned:val})});
    drainUnusedResponseBody(r);
    if(r.status===401||r.status===404) expireWriteAccess();
    if(!r.ok && d){ d.pinned = val?0:1; docListPlace(d); renderDocs(document.getElementById('docq').value); }
  }catch(e){ if(d){ d.pinned = val?0:1; docListPlace(d); renderDocs(document.getElementById('docq').value); } }
  return true;
}
function syncPanelHideState(id, val){
  if(!curDocPanelData || curDocPanelData.id !== id) return;
  curDocPanelData.hidden = val ? 1 : 0;
  const chk = document.getElementById('panelhidechk');
  const lbl = document.getElementById('panelhidelabel');
  if(chk) chk.checked = !!val;
  if(lbl) lbl.textContent = val ? tr("ws.list.hidden_done") : tr("ws.list.hide");
}
async function toggleHide(id, val){
  if(!canWrite()) return false;
  if(!canReview()) return false;
  // 숨기는 방향(val=true)만 컨펌 — 오클릭 방지(사용자 지적) + 되돌리는 방법을 그 자리에서
  // 안내(어디서 다시 꺼내는지 몰라 헤매지 않게). 숨김 해제(val=false)는 안전한 방향이라
  // 컨펌 없이 즉시. 반환값 = 실제로 적용됐는지(컨펌 취소 시 false — 호출측 버튼 갱신 판단용).
  if(val && !confirm(tr('ws.list.hide_confirm'))){
    return false;
  }
  const d=allDocs.find(x=>x.id===id); if(d){ d.hidden = val?1:0; docListPlace(d); }
  syncPanelHideState(id, val);
  renderDocs(document.getElementById('docq').value);
  try{
    const r=await fetch(apiUrl('document/hide'),{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({id:id, hidden:val})});
    drainUnusedResponseBody(r);
    if(r.status===401||r.status===404) expireWriteAccess();
    if(!r.ok){ if(d){ d.hidden = val?0:1; docListPlace(d); } syncPanelHideState(id, !val); renderDocs(document.getElementById('docq').value); }
  }catch(e){ if(d){ d.hidden = val?0:1; docListPlace(d); } syncPanelHideState(id, !val); renderDocs(document.getElementById('docq').value); }
  return true;
}
// 상세 패널의 숨기기 체크박스 — toggleHide 결과(컨펌 취소 여부)를 보고 체크박스 및 라벨 갱신.
async function panelToggleHide(id, val){
  if(!canWrite()) return;
  if(!canReview()) return;
  const ok = await toggleHide(id, val);
  const chk = document.getElementById('panelhidechk');
  const lbl = document.getElementById('panelhidelabel');
  if(!ok){
    if(chk) chk.checked = !val;
    return;
  }
  if(chk) chk.checked = !!val;
  if(lbl) lbl.textContent = val ? tr("ws.list.hidden_done") : tr("ws.list.hide");
}
// The worldview judgement of one document of the personal knowledge base (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 14): POST /api/v1/kbs/personal/documents/{id}/worldview-judgement. Only the owner starts it, because it uses provider tokens. After it, the panel reads the document again for the new statement counts, and the graph reads the new worldviews.
let docJudgeState = null; // {docId, text}: the result of the last judgement, for the document panel
async function judgeDocWorldview(docId){
  if(!docId || !canCurate() || isSharedWorkspace() || isThemeWorkspace()) return;
  if(!hasApiProvider()){
    if(window.ClaireUi && typeof window.ClaireUi.toast === 'function') window.ClaireUi.toast(tr('ws.api.worldview_no_api'), 'warn');
    return;
  }
  const ui = window.ClaireUi;
  if(!ui || typeof ui.request !== 'function') return;
  const btn = document.getElementById('ctx-judge-worldview-btn');
  if(btn){ btn.disabled = true; btn.setAttribute('aria-busy', 'true'); btn.textContent = tr('worldview.judge.running'); }
  const res = await ui.request(rootUrl('api/v1/kbs/personal/documents/' + encodeURIComponent(docId) + '/worldview-judgement'), { method: 'POST' });
  const first = (res.ok && res.data && Array.isArray(res.data.documents)) ? res.data.documents[0] : null;
  const text = ui.judgementText(res);
  docJudgeState = { docId, text };
  ui.toast(text, ui.judgementDone(first) ? 'ok' : 'warn');
  try{
    const r = await fetch(apiUrl('document?id=' + encodeURIComponent(docId)));
    const fresh = r.ok ? await r.json() : null;
    if(fresh && !fresh.error){
      [curDocPanelData, curReaderDocData].forEach(x => {
        if(!x || x.id !== docId) return;
        x.statement_counts = fresh.statement_counts;
        if(Array.isArray(fresh.nodes)) x.nodes = fresh.nodes;
      });
      const entry = Array.isArray(allDocs) ? allDocs.find(x => x && x.id === docId) : null;
      if(entry && fresh.statement_counts) entry.statement_counts = fresh.statement_counts;
    }
  }catch(_){}
  if(curDocPanelData && curDocPanelData.id === docId) renderDocPanel(curDocPanelData);
  else if(btn && btn.isConnected){ btn.disabled = false; btn.removeAttribute('aria-busy'); btn.textContent = tr('worldview.judge.button'); }
  if(typeof refreshGraph === 'function') refreshGraph({ force: true });
}
window.judgeDocWorldview = judgeDocWorldview;
function resetWorkspaceState(){
  cancelServerSearch();
  currentSearchSeq++;
  hideNodePop();
  closeDrawer();
  if(typeof docDrawerOpen !== 'undefined' && docDrawerOpen){
    closeDocDrawer(false);
    docDrawerOpen = false;
    document.body.classList.remove('docdrawer-open');
  }
  const gdm = document.getElementById('graphdocmenu');
  if(gdm && !gdm.hidden){
    closeGraphDocPicker(false, false);
  }
  closeReader(false, false);
  if(typeof closeSttReader === 'function') closeSttReader();

  docSearchActive = false;
  const dq = document.getElementById('docq');
  if(dq && dq.value){
    dq.value = '';
  }
  renderDocs('');
  const q = document.getElementById('q');
  if(q && q.value){
    q.value = '';
  }
  const qclear = document.getElementById('qclear');
  if(qclear) qclear.style.display = 'none';
  updateSearchModeUI();
  clearTimeout(searchDebounce);

  highlightSet = null;
  const wg = WG();
  if(wg){
    wg.setSearchMatches('', null);
    wg.setSelectedNode(null);
    wg.setActiveDoc(null);
    wg.setRelFilter(null);
    if(wg.getState().lens !== 'map') wg.setLens('map');
  }

  activeDoc = null;
  selectedNodeId = null;
  currentNodeData = null;
  curReaderDoc = null;
  curReaderDocData = null;

  const totalCount = wg ? wg.getPrimaryNodes().length : 0;
  let initialDeg = 0;
  if(totalCount >= 400){
    initialDeg = 5;
  } else if(totalCount >= 180){
    initialDeg = 2;
  } else if(totalCount >= 80){
    initialDeg = 1;
  } else {
    initialDeg = 0;
  }
  curMinDeg = initialDeg;
  const sl = document.getElementById('fslider');
  if(sl){
    sl.value = initialDeg;
  }
  const fm = document.getElementById('fmin');
  if(fm) fm.textContent = initialDeg;
  updateDegPresets();
  if(wg) wg.setMinDeg(initialDeg);

  // Reset relFilter and legend
  relFilter = null;
  renderLegend();

  // Reset panel hint and graph camera
  contextPinned = false;
  listOverride = null;
  if(panel) panel.innerHTML = defaultHint();
  resetGraphCamera();
  syncGraphDocNav();
}

function resolveHomeView(stats, activeThemeId){
  if(!stats) return 'home';
  const targetTheme = String((activeThemeId !== undefined && activeThemeId !== null) ? activeThemeId : '0');
  let jobs = [];
  if(Array.isArray(stats.active_jobs) && stats.active_jobs.length > 0){
    jobs = stats.active_jobs.filter(j => j && j.active);
  } else if(stats.active_ingest && stats.active_ingest.active){
    jobs = [stats.active_ingest];
  } else if(stats.ingesting){
    jobs = [{ active: true, kb_id: targetTheme }];
  }
  if(jobs.length === 0) return 'home';
  const matchesCurrent = jobs.some(j => {
    const jTheme = String((j.kb_id !== undefined && j.kb_id !== null) ? j.kb_id : '0');
    const curThemeObj = findTheme(targetTheme);
    const jThemeObj = findTheme(jTheme);
    if(curThemeObj && jThemeObj && curThemeObj === jThemeObj) return true;
    return jTheme === targetTheme;
  });
  if(matchesCurrent) return 'home';
  return 'home+banner';
}

function showOtherThemeJobBanner(stats){
  const banner = document.getElementById('format-warn-banner');
  if(!banner) return;
  const curThemeStr = String(activeThemeId || '0');
  const otherJobs = (stats && Array.isArray(stats.active_jobs) ? stats.active_jobs : (stats && stats.active_ingest ? [stats.active_ingest] : []))
    .filter(j => {
      if(!j || !j.active) return false;
      const jThemeStr = String(j.kb_id !== undefined ? j.kb_id : '0');
      const curThemeObj = findTheme(curThemeStr);
      const jThemeObj = findTheme(jThemeStr);
      if(curThemeObj && jThemeObj && curThemeObj === jThemeObj) return false;
      return jThemeStr !== curThemeStr;
    });
  if(!otherJobs.length) return;
  const job = otherJobs[0];
  const tName = job.theme_label || (tr("ws.jobs.theme_hash") + (job.kb_id || 0));
  if(typeof ClaireStatusBanner !== 'undefined' && ClaireStatusBanner && ClaireStatusBanner.show){
    ClaireStatusBanner.show('custom_notice', {
      message: tr('ws.jobs.other_theme', { theme: tName, job: job.title || tr('ws.jobs.job') })
    }, {
      level: 'info',
      icon: 'restore',
      title: tr("ws.jobs.background"),
      actionLabel: tr("ws.jobs.go_theme"),
      action: function(){
        switchKnowledgeBase(String(job.kb_id || '0'));
      }
    });
  }
}

function hideOtherThemeJobBanner(){
  if(typeof ClaireStatusBanner !== 'undefined' && ClaireStatusBanner && ClaireStatusBanner.hide){
    ClaireStatusBanner.hide();
  }
}

// True while the home entry resets the workspace. closeReader() then does not change the view to the graph, thus the view goes from the reader to the home view in one step.
let homeEntryActive = false;
async function enterHome({reason = 'brand'} = {}){
  if(isThemeWorkspace()){
    window.location.assign(rootUrl('themes/' + encodeURIComponent(THEME_WORKSPACE.number) + '/'));
    return;
  }
  homeEntryActive = true;
  try{ resetWorkspaceState(); } finally { homeEntryActive = false; }
  // The home view shows at once; switching away from the cockpit disposes its volatile state.
  // The change to the home view starts loadHomeStats(). That request starts after this entry, thus this function uses its response and sends no second stats request.
  const statsSeqBefore = homeStatsSeq;
  setCenterView('home');
  const startedStats = homeStatsSeq !== statsSeqBefore ? homeStatsRequest : null;
  document.title = HOME_TITLE;

  // URL / History: the path selects the knowledge base; replaceState without pushing
  if (window.ClaireUserHome && typeof window.ClaireUserHome.closeConnections === 'function') {
    window.ClaireUserHome.closeConnections({ history: 'none', restoreFocus: false });
  }
  if (window.ClaireUserHome && typeof window.ClaireUserHome.closeThread === 'function') {
    window.ClaireUserHome.closeThread({ history: 'none', restoreFocus: false });
  }
  if (window.ClaireUserHome && typeof window.ClaireUserHome.closeLookup === 'function') {
    window.ClaireUserHome.closeLookup(false);
  }
  replaceAppHistory({ centerView: 'home', pane: 'entities', modal: null, docId: null, nodeId: null, keepUrl: true });
  if(!isThemeWorkspace() && typeof window !== 'undefined' && window.history && typeof window.history.replaceState === 'function'){
    const homePath = kbHomePath(activeThemeId);
    if(window.location.pathname !== homePath || window.location.search || window.location.hash){
      try{ window.history.replaceState(lastPushedHistory, HOME_TITLE, homePath); }catch(_){}
    }
  }

  const brandLink = document.querySelector('a.brand');
  if(brandLink){
    brandLink.href = kbHomePath(activeThemeId);
  }

  let stats = null;
  if(startedStats){
    stats = await startedStats;
  } else {
    try{
      const r = await fetch(apiUrl('stats'), { cache: 'no-store' });
      if(r.ok) stats = await r.json();
    }catch(_){}
  }
  applyEffortSpecFromStats(stats);

  const view = resolveHomeView(stats, activeThemeId);
  homeStats = stats || homeStats;
  setCenterView('home');
  if(!graphInitialized) initGraph(); else { const wg = WG(); if(wg) wg.projectAndCommit({ preserveCamera: true, animate: false }); }
  if(view === 'home+banner') showOtherThemeJobBanner(stats); else hideOtherThemeJobBanner();
  syncWorkspaceLayout();

  if(reason === 'brand' && typeof window.gtag === 'function'){
    try{
      window.gtag('event', 'home_navigate', {
        reason: 'brand',
        kb_id: activeThemeId
      });
    }catch(_){}
  }
}

function resetHome(){
  return enterHome({reason: 'brand'});
}

function selectDoc(id){
  if(docDrawerOpen){
    closeDocDrawer(false);
    docDrawerOpen = false;
    document.body.classList.remove('docdrawer-open');
    const docsEl = document.getElementById('docs');
    if(docsEl && mobileMQ.matches){
      docsEl.setAttribute('aria-hidden', 'true');
      if(activePane !== 'docs') docsEl.inert = true;
    }
    const backdrop = document.getElementById('drawerbackdrop');
    if(backdrop && !drawerOpen && !detailOpen) backdrop.setAttribute('aria-hidden', 'true');
  }
  recordSelectedDoc(id);
  openReader(id);
}
function setActiveDoc(id){
  activeDoc = id;
  if(id){
    curReaderDoc = id;
    recordSelectedDoc(id);
  }
  selectedNodeId=null;
  renderDocs(document.getElementById('docq').value);
  const wg = WG();
  if(wg){
    wg.setSelectedNode(null);
    wg.setActiveDoc(activeDoc || null);
  }
  if(activeDoc){
    const docId=activeDoc;
    requestAnimationFrame(()=>{
      if(wg && activeDoc===docId){
        if(centerView==='entities') relayout(true);
        const ids = wg.getVisibleNodes().filter(n => !n.isRemote && (n.sources||[]).includes(docId)).map(n => n.id);
        if(!ids.length) resetGraphCamera(); else cameraToNodes(ids);
      }
    });
    if(centerView === 'documents') loadDocPanel(activeDoc);
    else if(centerView === 'entities' && !selectedNodeId && typeof renderGraphInsights === 'function') renderGraphInsights();
  } else {
    resetGraphCamera();
    if(centerView === 'entities' && !selectedNodeId && typeof renderGraphInsights === 'function') renderGraphInsights();
    else if(panel) panel.innerHTML = defaultHint();
  }
}

// 좌측 문서 선택 시 우측 패널: 문서 요약 + 상세 + '이 문서의 노드' 버튼.
async function loadDocPanel(id, focusTab = false, pushHist = false){
  selectedNodeId = null;
  currentNodeData = null;
  const wg = WG();
  if(wg) wg.setSelectedNode(null);
  if(typeof closeEntityRow === 'function') closeEntityRow();
  if(pushHist){
    pushAppHistory({ centerView: 'documents', pane: activePane || 'entities', modal: getActiveModalName(), docId: id, nodeId: null });
  }
  function restoreTabFocus(){
    if(!focusTab) return;
    requestAnimationFrame(() => {
      const tabBtn = document.getElementById('ctx-tab-' + activeDocCtxTab);
      if(tabBtn && typeof tabBtn.focus === 'function') tabBtn.focus();
    });
  }
  if(curReaderDocData && curReaderDocData.id===id){
    if(centerView === 'documents' && !selectedNodeId){
      document.title = curReaderDocData.title ? (curReaderDocData.title + ' — Claire Bible') : tr('reader.doc_title');
    }
    renderDocPanel(curReaderDocData);
    markDocumentSeen(id);
    restoreTabFocus();
    if(typeof centerView !== 'undefined' && centerView === 'presentation'){
      if(typeof updatePresentationView === 'function') updatePresentationView(id);
    }
    return;
  }
  panel.innerHTML='<p class=hint>' + tr("ws.reader.loading") + '</p>';
  let docUrl = apiUrl('document?id='+encodeURIComponent(id));
  let themeKbNum = '';
  let themeKbLabel = '';
  if(isThemeWorkspace()){
    let meta = findThemeDocMeta(id);
    if((!meta || !meta.kb_number) && typeof ensureDocLoaded === 'function'){
      try{ await ensureDocLoaded(id); }catch(_){}
      meta = findThemeDocMeta(id);
    }
    themeKbNum = (meta && meta.kb_number) ? String(meta.kb_number) : '';
    themeKbLabel = (meta && meta.kb_label) ? String(meta.kb_label) : '';
    if(!themeKbNum){
      panel.innerHTML='<p class=hint>' + tr("ws.reader.not_found") + '</p>';
      return;
    }
    docUrl = rootUrl('kb/' + encodeURIComponent(themeKbNum) + '/document?id=' + encodeURIComponent(id));
  }
  // openReader() can have the request for this document in flight: the two share it.
  sharedDocJson(themeKbNum + ':' + id, () => fetch(docUrl).then(r=>r.json())).then(dc=>{
    if(activeDoc!==id && (typeof curReaderDoc === 'undefined' || curReaderDoc !== id)) return;
    if(!dc || dc.error){ panel.innerHTML='<p class=hint>' + tr("ws.reader.not_found") + '</p>'; return; }
    if(themeKbNum){
      dc.kb_number = dc.kb_number || themeKbNum;
      dc.kb_label = dc.kb_label || themeKbLabel;
    }
    curReaderDocData=dc;
    const docInAll = allDocs && allDocs.find(d => d.id === id);
    if(docInAll && dc.has_presentation !== undefined){
      docInAll.has_presentation = dc.has_presentation;
    }
    renderDocPanel(dc);
    markDocumentSeen(id);
    restoreTabFocus();
    if(typeof centerView !== 'undefined' && centerView === 'presentation'){
      if(typeof updatePresentationView === 'function') updatePresentationView(id);
    }
  }).catch(()=>{ panel.innerHTML='<p class=hint>' + tr("ws.reader.load_failed") + '</p>'; });
}
function docNodes(docId, dc){
  const wg = WG();
  if(dc && Array.isArray(dc.nodes) && dc.nodes.length > 0){
    const out = dc.nodes.map(n => {
      const existing = wg ? wg.getNodeById(n.id) : null;
      return {
        id: n.id,
        label: n.label || n.name || n.id,
        group: n.group || n.type || 'Concept',
        degree: existing ? (existing.degree || 0) : 0,
        sources: existing ? (existing.sources || [docId]) : [docId],
        obs: n.observations || (existing ? existing.obs : []),
        unitWorldview: (n.worldview === 'real' || n.worldview === 'fictional') ? n.worldview : null,
        mixed: Boolean(n.mixed),
      };
    });
    out.sort((a,b)=> (b.degree||0)-(a.degree||0));
    return out;
  }
  const out=[];
  const primary = wg ? wg.getPrimaryNodes() : [];
  for(let i = 0; i < primary.length; i++){
    if((primary[i].sources||[]).includes(docId)) out.push(primary[i]);
  }
  out.sort((a,b)=> (b.degree||0)-(a.degree||0));
  return out;
}
const DOC_CTX_TABS = ['links', 'entities', 'source'];
let activeDocCtxTab = 'links';
let curDocPanelData = null;
const sharedDocsAttempted = new Set();

function sourceBadgeHtml(dc){
  if(!dc) return '';
  const isTrunc = !!(dc.raw_truncated || (dc.meta && dc.meta.raw_truncated));
  const origChars = Number((dc.orig_chars || (dc.meta && dc.meta.orig_chars) || dc.stt_orig_chars || (dc.meta && dc.meta.stt_orig_chars)) || 0);
  const rawChars = Number((dc.raw_chars || (dc.meta && dc.meta.raw_chars) || dc.stt_raw_chars || (dc.meta && dc.meta.stt_raw_chars)) || 0);
  const hasRawText = Boolean(rawChars > 0 || dc.has_raw_file || (dc.raw_text && String(dc.raw_text).length > 0));
  if(isTrunc){
    let label = tr('context.doc.source_kept_partial');
    if(origChars > 0 && rawChars > 0){
      label += ' (' + rawChars.toLocaleString() + ' / ' + origChars.toLocaleString() + ')';
    } else if(rawChars > 0){
      label += ' (' + rawChars.toLocaleString() + ')';
    }
    return '<span class="prov det source-badge" data-source-badge="partial">' + esc(label) + '</span>';
  }
  if(hasRawText){
    return '<span class="prov det source-badge" data-source-badge="full">' + esc(tr('context.doc.source_kept')) + '</span>';
  }
  return '';
}

function computeSharedDocs(dc){
  if(!dc || !dc.id) return [];
  const ns = docNodes(dc.id, dc);
  const counts = new Map();
  const seenEnt = new Set();
  ns.forEach(n => {
    if(!n || !n.id || seenEnt.has(n.id)) return;
    seenEnt.add(n.id);
    const wg = WG();
    const existing = wg ? wg.getNodeById(n.id) : null;
    const srcs = (existing && Array.isArray(existing.sources) && existing.sources.length) ? existing.sources : (Array.isArray(n.sources) ? n.sources : []);
    const docSet = new Set(srcs);
    docSet.forEach(otherId => {
      if(!otherId || otherId === dc.id) return;
      const d = docById.get(otherId);
      if(d && d.hidden === 1 && !showHidden) return;
      counts.set(otherId, (counts.get(otherId) || 0) + 1);
    });
  });
  return [...counts.entries()]
    .map(([id, count]) => ({ id, count, doc: docById.get(id) || null }))
    .sort((a, b) => (b.count - a.count) || String(a.id).localeCompare(String(b.id)))
    .slice(0, 5);
}

function setEntityHoverHighlight(id){
  if(window.ClaireLocalGraph && typeof window.ClaireLocalGraph.setEntityHoverHighlight === 'function'){
    window.ClaireLocalGraph.setEntityHoverHighlight(id);
  }
  const wg = WG();
  if(centerView === 'home' && wg && typeof wg.setHomeMiniMapHover === 'function'){
    wg.setHomeMiniMapHover(id);
  }
}

function clearEntityHoverHighlight(){
  if(window.ClaireLocalGraph && typeof window.ClaireLocalGraph.clearEntityHoverHighlight === 'function'){
    window.ClaireLocalGraph.clearEntityHoverHighlight();
  }
  const wg = WG();
  if(centerView === 'home' && wg && typeof wg.setHomeMiniMapHover === 'function'){
    wg.setHomeMiniMapHover(null);
  }
}
window.setEntityHoverHighlight = setEntityHoverHighlight;
window.clearEntityHoverHighlight = clearEntityHoverHighlight;

function renderLocalGraphHtml(dc){
  if(!dc) return '';
  if(!window.ClaireLocalGraph || typeof window.ClaireLocalGraph.renderSvg !== 'function') return '';
  const allDocEntities = docNodes(dc.id, dc);
  const r1 = allDocEntities.slice(0, 24);
  const r1Set = new Set(r1.map(n => n.id));
  const docEntSet = new Set(allDocEntities.map(n => n.id));

  let r2 = [];
  let r2CandidatesCount = 0;
  let graphEdges = [];
  const wg = WG();
  const primaryEdges = wg ? wg.getPrimaryEdges() : [];
  if(graphInitialized && primaryEdges.length){
    const candMap = new Map();
    for(let i = 0; i < primaryEdges.length; i++){
      const e = primaryEdges[i];
      if(r1Set.has(e.from) && !docEntSet.has(e.to)){
        if(!candMap.has(e.to)) candMap.set(e.to, { id: e.to, connectedR1: new Set() });
        candMap.get(e.to).connectedR1.add(e.from);
      }
      if(r1Set.has(e.to) && !docEntSet.has(e.from)){
        if(!candMap.has(e.from)) candMap.set(e.from, { id: e.from, connectedR1: new Set() });
        candMap.get(e.from).connectedR1.add(e.to);
      }
    }
    const candidates = Array.from(candMap.values()).map(cand => {
      const nodeInfo = wg ? wg.getNodeById(cand.id) : null;
      return {
        id: cand.id,
        connectedR1: cand.connectedR1,
        degree: (nodeInfo && nodeInfo.degree) || 0,
        label: (nodeInfo && (nodeInfo.label || nodeInfo.name)) || cand.id,
        group: (nodeInfo && nodeInfo.group) || 'Concept',
      };
    });
    candidates.sort((a, b) => ((b.degree || 0) - (a.degree || 0)) || String(a.label).localeCompare(String(b.label)));
    r2CandidatesCount = candidates.length;
    r2 = candidates.slice(0, 12);

    const renderedSet = new Set([...r1.map(n => n.id), ...r2.map(n => n.id)]);
    for(let i = 0; i < primaryEdges.length; i++){
      const e = primaryEdges[i];
      if(renderedSet.has(e.from) && renderedSet.has(e.to) && e.from !== e.to){
        graphEdges.push(e);
      }
    }
  } else if(typeof initGraph === 'function' && !graphInitialized){
    initGraph();
  }

  const unshownR1 = Math.max(0, allDocEntities.length - 24);
  const unshownR2 = Math.max(0, r2CandidatesCount - 12);
  const totalUnshown = unshownR1 + unshownR2;
  return window.ClaireLocalGraph.renderSvg({
    docTitle: dc.title || tr('home.recent.untitled'),
    r1: r1,
    r2: r2,
    edges: graphEdges,
    unshownCount: totalUnshown,
    ariaLabel: tr('context.doc.local_graph_aria'),
    unshownText: totalUnshown > 0 ? tr('context.doc.local_graph_unshown', {count: totalUnshown}) : '',
    interactiveAttrs: function(n){
      return 'onclick="selectDocEntity(' + jsArg(n.id) + ')" onkeydown="if(event.key===\'Enter\'||event.key===\' \'){event.preventDefault();selectDocEntity(' + jsArg(n.id) + ');}" onmouseenter="setEntityHoverHighlight(' + jsArg(n.id) + ')" onmouseleave="clearEntityHoverHighlight()"';
    },
  });
}

function renderDocLinksTab(dc){
  let h = '<div id="ctx-local-graph-slot">' + renderLocalGraphHtml(dc) + '</div>';
  const shared = computeSharedDocs(dc);
  h += '<section aria-labelledby="ctx-shared-heading"><div id="ctx-shared-heading" class="ctx-sec-head"><span>' + esc(tr('context.doc.shared_docs')) + '</span></div>';
  if(shared.length){
    h += '<div class="ctx-shared-list" role="list">';
    shared.forEach(item => {
      const title = (item.doc && item.doc.title) ? item.doc.title : item.id;
      const sType = (item.doc && item.doc.source_type) ? item.doc.source_type : '';
      h += '<button type="button" class="ctx-shared-row" role="listitem" data-shared-doc="' + esc(item.id) + '" onclick="selectDoc(' + jsArg(item.id) + ')">';
      h += '<span class="ctx-row-top"><span class="ctx-row-title">' + esc(title) + '</span><span class="prov det">' + esc(tr('context.doc.shared_unit', {count: item.count})) + '</span></span>';
      if(sType) h += '<span class="ctx-row-obs">' + esc(sType) + '</span>';
      h += '</button>';
    });
    h += '</div>';
  } else {
    h += '<p class="al">' + esc(tr('context.doc.no_shared')) + '</p>';
  }
  h += '</section>';
  return h;
}

function renderDocEntitiesTab(dc, ns){
  let h = '<section aria-labelledby="ctx-entities-heading"><div id="ctx-entities-heading" class="ctx-sec-head"><span>' + tr('ws.ctx.doc_nodes', { count: ns.length }) + '</span></div>';
  if(ns.length){
    h += '<div class="ctx-entity-list nodebtns" role="list">';
    ns.forEach(n => {
      const c = TYPE_COLORS[n.group] || '#8b949e';
      const firstObs = Array.isArray(n.obs) ? (n.obs[0] || '') : (n.obs || '');
      h += '<button type="button" class="ctx-entity-row nodebtn" role="listitem" data-entity-id="' + esc(n.id) + '" title="' + esc(n.group || '') + '" onmouseenter="peekNode(event,' + jsArg(n.id) + ');setEntityHoverHighlight(' + jsArg(n.id) + ')" onmouseleave="leaveNode();clearEntityHoverHighlight()" onclick="selectDocEntity(' + jsArg(n.id) + ')">';
      h += '<span class="ctx-row-top"><span class="ctx-row-title"><i class="home-map-dot" style="background:' + c + '"></i>' + esc(n.label) + ' <small style="color:var(--muted);font-weight:400">' + esc(n.group || '') + '</small></span><span class="prov det">' + esc(tr('context.doc.degree_unit', {count: n.degree || 0})) + '</span></span>';
      if(firstObs) h += '<span class="ctx-row-obs">' + esc(firstObs) + '</span>';
      h += '</button>';
    });
    h += '</div>';
  } else {
    h += '<p class="al">' + tr("ws.ctx.no_nodes") + '</p>';
  }
  h += '</section>';
  return h;
}

function renderDocSourceTab(dc, ns){
  const canAccessRaw = (typeof canIngest === 'function' ? canIngest() : false) || Boolean(dc.can_access_raw);
  const isStt = !!(dc.is_stt || (dc.meta && (dc.meta.is_stt || dc.meta.stt_applied || dc.meta.stt)));
  const presentation = dc.presentation_pdf || (dc.meta && dc.meta.presentation_pdf) || {};
  const hasPresentation = presentation.status === 'available' && isWebUrl(presentation.public_url);
  const origChars = Number((dc.orig_chars || (dc.meta && dc.meta.orig_chars) || dc.stt_orig_chars || (dc.meta && dc.meta.stt_orig_chars)) || 0);
  const rawChars = Number((dc.raw_chars || (dc.meta && dc.meta.raw_chars) || dc.stt_raw_chars || (dc.meta && dc.meta.stt_raw_chars)) || 0);
  const author = (dc.author || (dc.meta && dc.meta.author) || '').trim();
  const publishedAt = dc.published_at || (dc.meta && dc.meta.published_at) || '';

  let h = '<section aria-labelledby="ctx-src-heading"><div id="ctx-src-heading" class="ctx-sec-head"><span>' + esc(tr('context.doc.source_text')) + '</span>' + sourceBadgeHtml(dc) + '</div>';
  const links = [];
  if(isWebUrl(dc.url)) links.push('<a href="' + esc(dc.url) + '" target="_blank" rel="noopener">' + tr("ws.node.open_source") + '</a>');
  if(canAccessRaw && dc.has_raw_file && dc.address && dc.address.raw_path) links.push('<a href="' + esc(dc.address.raw_path) + '" target="_blank" rel="noopener"><span data-icon="doc"></span> ' + tr("ws.node.open_raw") + '</a>');
  if(isStt) links.push('<a href="#" class="stt-link" onclick="openSttReader();return false;">' + tr("ws.ctx.open_transcript") + '</a>');
  if(hasPresentation) links.push('<a href="' + esc(presentation.public_url) + '" target="_blank" rel="noopener">' + esc(tr('ws.node.open_presentation_pdf')) + '</a>');
  if(links.length) h += '<div class="ctx-source-links">' + links.join(' ') + '</div>';

  h += '<dl class="ctx-kv">';
  h += '<dt>' + esc(tr('context.doc.field_type')) + '</dt><dd>' + esc(dc.source_type || '—') + '</dd>';
  h += '<dt>' + esc(tr('context.doc.field_fetched')) + '</dt><dd>' + esc(dc.fetched_at ? dayOf(dc.fetched_at) : '—') + '</dd>';
  if(author) h += '<dt>' + esc(tr('context.doc.field_author')) + '</dt><dd>' + esc(author) + '</dd>';
  if(publishedAt) h += '<dt>' + esc(tr('context.doc.field_published')) + '</dt><dd>' + esc(typeof publishedAt === 'number' ? dayOf(publishedAt) : String(publishedAt)) + '</dd>';
  if(origChars > 0 || rawChars > 0){
    const charVal = (origChars > 0 && rawChars > 0 && origChars !== rawChars) ? (rawChars.toLocaleString() + ' / ' + origChars.toLocaleString()) : (rawChars || origChars).toLocaleString();
    h += '<dt>' + esc(tr('context.doc.field_chars')) + '</dt><dd>' + esc(charVal) + '</dd>';
  }
  h += '</dl>';
  if(Array.isArray(dc.extra_sources) && dc.extra_sources.length && typeof extraSourcesHtml === 'function'){
    h += '<div class="ctx-source-extra">' + extraSourcesHtml(dc) + '</div>';
  }
  h += '</section>';

  h += '<section aria-labelledby="ctx-model-heading"><div id="ctx-model-heading" class="ctx-sec-head"><span>' + esc(tr('context.doc.model_outputs')) + '</span></div>';
  h += '<dl class="ctx-kv">';
  const exModel = String(dc.extraction_model || '').trim(), exProvider = String(dc.extraction_provider || '').trim();
  const exClient = exProvider === 'agent_plugin' ? String(dc.extraction_client || '').trim() : '';
  const exParts = exProvider === 'agent_plugin' ? (exModel ? [exModel] : []) : [exProvider, exModel].filter(Boolean);
  if(exParts.length) h += '<dt>' + esc(tr('context.doc.field_model')) + '</dt><dd id="ctx-src-model">' + esc(exParts.join(' · ')) + '</dd>';
  if(exClient) h += '<dt>' + esc(tr('context.doc.field_client')) + '</dt><dd id="ctx-src-client">' + esc(exClient) + '</dd>';
  h += '<dt>' + esc(tr('context.doc.summary_status')) + '</dt><dd>' + esc(Boolean(dc.summary) ? tr('context.doc.present') : tr('context.doc.absent')) + '</dd>';
  h += '<dt>' + esc(tr('context.doc.detail_status')) + '</dt><dd>' + esc(Boolean(dc.detail || dc.detail_html) ? tr('context.doc.present') : tr('context.doc.absent')) + '</dd>';
  h += '<dt>' + esc(tr('context.doc.entity_count')) + '</dt><dd>' + esc(String(ns.length)) + '</dd>';
  h += '</dl></section>';

  const resLog = Array.isArray(dc.resolution_log) ? dc.resolution_log : (dc.meta && Array.isArray(dc.meta.resolution_log) ? dc.meta.resolution_log : []);
  h += '<section aria-labelledby="ctx-res-heading"><div id="ctx-res-heading" class="ctx-sec-head"><span>' + esc(tr('context.doc.resolution')) + '</span></div>';
  if(resLog.length){
    const grouped = new Map();
    resLog.forEach(item => {
      const st = String((item && item.stage) || '');
      let key = st, badge = st ? ('<span>' + esc(st) + '</span>') : '<span>—</span>';
      if(st === 'exact_match' || st === 'alias_match' || st === 'acronym_match'){
        key = 'rule';
        badge = '<span class="prov det">' + esc(tr('stage.rule')) + '</span>';
      } else if(st === 'high_confidence_vector'){
        key = 'vector';
        badge = '<span class="prov model">' + esc(tr('stage.vector')) + '</span>';
      } else if(st === 'borderline_llm_judge'){
        key = 'llm';
        badge = '<span class="prov model">' + esc(tr('stage.llm')) + '</span>';
      } else if(st === 'no_match'){
        key = 'new_entity';
        badge = '<span class="prov det">' + esc(tr('stage.new_entity')) + '</span>';
      }
      const cur = grouped.get(key) || { badge, count: 0 };
      cur.count += 1;
      grouped.set(key, cur);
    });
    h += '<dl class="ctx-kv">';
    grouped.forEach(g => {
      h += '<dt>' + g.badge + '</dt><dd>' + esc(String(g.count)) + '</dd>';
    });
    h += '</dl>';
  } else {
    h += '<p class="al">' + esc(tr('context.doc.no_resolution')) + '</p>';
  }
  h += '</section>';
  return h;
}

function scheduleSharedDocTitles(dc){
  if(!dc || !dc.id || activeDocCtxTab !== 'links') return;
  const shared = computeSharedDocs(dc);
  const missingIds = shared.filter(item => !item.doc && !sharedDocsAttempted.has(item.id)).map(item => item.id);
  if(!missingIds.length || typeof loadDocsById !== 'function') return;
  missingIds.forEach(id => sharedDocsAttempted.add(id));
  loadDocsById(missingIds).then(() => {
    if(activeDoc === dc.id && curDocPanelData && curDocPanelData.id === dc.id && activeDocCtxTab === 'links'){
      renderDocPanel(curDocPanelData);
    }
  });
}

function switchDocCtxTab(tab, focusTab = false){
  if(!DOC_CTX_TABS.includes(tab)) return;
  activeDocCtxTab = tab;
  if(curDocPanelData) renderDocPanel(curDocPanelData);
  if(focusTab){
    const btn = document.getElementById('ctx-tab-' + tab);
    if(btn && typeof btn.focus === 'function') btn.focus();
  }
}

function selectDocEntity(id){
  if(centerView === 'entities'){
    focusNode(id);
  } else {
    loadNode(id, true, false);
  }
}

panel.addEventListener('keydown', e => {
  const tabBtn = e.target && e.target.closest ? e.target.closest('.ctx-tab[data-ctx-tab]') : null;
  if(!tabBtn) return;
  const curTab = tabBtn.dataset.ctxTab;
  const idx = DOC_CTX_TABS.indexOf(curTab);
  if(idx === -1) return;
  let nextIdx = -1;
  if(e.key === 'ArrowRight') nextIdx = (idx + 1) % DOC_CTX_TABS.length;
  else if(e.key === 'ArrowLeft') nextIdx = (idx - 1 + DOC_CTX_TABS.length) % DOC_CTX_TABS.length;
  else if(e.key === 'Home') nextIdx = 0;
  else if(e.key === 'End') nextIdx = DOC_CTX_TABS.length - 1;
  if(nextIdx !== -1){
    e.preventDefault();
    switchDocCtxTab(DOC_CTX_TABS[nextIdx], true);
  }
});

function renderDocPanel(dc){
  curReaderDocData=dc;
  curDocPanelData=dc;
  // `PR-D1`: the document address from GET /document writes `/silvercord/{token}` into the address bar (`replaceState`).
  if(dc && dc.id && !dc.error){
    rememberItemAddress('doc', dc.id, dc.address);
    syncItemAddressBar('doc', dc.id);
  }
  const tab=DOC_CTX_TABS.includes(activeDocCtxTab)?activeDocCtxTab:'links';
  activeDocCtxTab=tab;
  let h='';
  if(isThemeWorkspace() && dc.kb_number){
    h+=themeSourceKbBannerHtml(dc.kb_number, dc.kb_label, 'read', dc.address ? dc.address.path : '');
  }
  h+='<div class="ctx-doc-head"><h2>'+esc(dc.title)+' <small>'+esc(dc.source_type||'')+'</small></h2>';
  if(canReview()){
    h+='<div class=dochide-row><label class=dochide-label>'+
      '<input type="checkbox" id="panelhidechk" '+(dc.hidden===1?'checked':'')+
      ' onchange="panelToggleHide('+jsArg(dc.id)+',this.checked)">'+
      '<span id="panelhidelabel">'+(dc.hidden===1?tr("ws.list.hidden_done"):tr("ws.list.hide"))+'</span>'+
      '</label></div>';
  }
  if(isSharedWorkspace() && (canRemove() || canDocumentMerge() || KB_CAPS.has('people'))){
    const kbNum = currentKbNumber();
    h+='<div class="claire-actions" style="margin:.4em 0">';
    if(canRemove()){
      h+='<button type="button" class="claire-btn claire-btn-sm danger" id="ctx-remove-contrib-btn" onclick="openSharedDocRemove(' + jsArg(dc.id) + ')"><span data-icon="trash"></span> ' + esc(tr('ws.kb.remove_contrib')) + '</button>';
    }
    if(kbNum && canDocumentMerge()){
      h+='<a class="claire-btn claire-btn-sm sec" href="' + esc(rootUrl('syndication?stage=contribute&tab=kb_manage&kb=' + encodeURIComponent(kbNum) + '&subtab=merge')) + '"><span data-icon="merge"></span> ' + esc(tr('ws.kb.doc_merge_link')) + '</a>';
    } else if(kbNum && KB_CAPS.has('people')){
      h+='<a class="claire-btn claire-btn-sm sec" href="' + esc(rootUrl('syndication?stage=contribute&tab=kb_manage&kb=' + encodeURIComponent(kbNum))) + '">' + esc(tr('ws.kb.moderation_link')) + '</a>';
    }
    h+='</div>';
  }
  h+='</div>';

  const tabMeta=[
    {id:'links',label:tr('context.doc.tab_links')},
    {id:'entities',label:tr('context.doc.tab_entities')},
    {id:'source',label:tr('context.doc.tab_source')}
  ];
  h+='<div class="ctx-tabs" role="tablist" aria-label="'+esc(tr('context.doc.tabs_aria'))+'">';
  tabMeta.forEach(item=>{
    const sel=item.id===tab;
    h+='<button type="button" id="ctx-tab-'+item.id+'" class="ctx-tab" role="tab" data-ctx-tab="'+item.id+'" aria-selected="'+(sel?'true':'false')+'" tabindex="'+(sel?'0':'-1')+'" aria-controls="ctx-tabpanel-doc" onclick="switchDocCtxTab('+jsArg(item.id)+')">'+esc(item.label)+'</button>';
  });
  h+='</div>';

  const ns=docNodes(dc.id, dc);
  h+='<div id="ctx-tabpanel-doc" class="ctx-tabpanel" role="tabpanel" aria-labelledby="ctx-tab-'+tab+'">';
  if(tab==='links'){
    h+=renderDocLinksTab(dc);
  } else if(tab==='entities'){
    h+=renderDocEntitiesTab(dc, ns);
  } else {
    if(typeof docMetaMessageHtml === 'function'){
      h+=docMetaMessageHtml(dc);
    }
    h+=renderDocSourceTab(dc, ns);
  }
  h+='</div>';
  panel.innerHTML=h;

  if(tab==='links') scheduleSharedDocTitles(dc);
  if(!skipDocPanelMissingGraphRefresh && dc && Array.isArray(dc.nodes) && dc.nodes.length > 0){
    const wg = WG();
    const missing = wg && wg.getModel() && dc.nodes.some(n => !wg.getNodeById(n.id));
    if(missing && !refreshGraphInFlight && !graphInitPromise && typeof refreshGraph === 'function' && lastDocPanelGraphRefreshId !== dc.id){
      lastDocPanelGraphRefreshId = dc.id;
      refreshGraph();
    }
  }
}
function focusNode(id, pushHist=true){
  selectedNodeId=id;
  loadNode(id, true, true, false);
  setCenterView('entities', { pushHistory: false });
  revealWorkspace('entities', false, false);
  if(pushHist) pushAppHistory({ centerView: 'entities', pane: 'entities', docId: activeDoc || (typeof curReaderDoc !== 'undefined' ? curReaderDoc : null) || null, nodeId: id, modal: (compactMQ.matches || mobileMQ.matches) ? 'drawer' : null });
  requestAnimationFrame(()=>{
    const wg = WG();
    if(wg){
      relayout(true);
      wg.setSelectedNode(id, { focus: true, scale: 1.3 });
    }
  });
}

// --- Thought Trail delegates ---
function toggleSynth(id){ const wg = WG(); if(wg) wg.toggleTrail(id); }
function addToSelection(id){ const wg = WG(); if(wg) wg.addToSelection(id); if(id===selectedNodeId && currentNodeData) renderPanel(currentNodeData); }

function peekNode(ev, id){
  clearTimeout(hoverTimer);
  if(!canShowNodePop(id)) return;
  const x=ev.clientX, y=ev.clientY;
  hoverTimer=setTimeout(()=>showNodePop(id, x, y), NODE_POP_DELAY_MS);
}
function leaveNode(){ clearTimeout(hoverTimer); hideNodePop(); }
// 공통 헤더 검색창 입력 핸들러 (본문/그래프/의사결정 스트림 상태에 따라 분기)
function onCenterSearchInput(v){
  const qclear = document.getElementById('qclear');
  if(qclear){
    qclear.style.display = v ? 'flex' : 'none';
  }
  const dq = document.getElementById('docq');
  if(dq && dq.value !== v){
    dq.value = v;
  }
  if(listMode() === 'entities') onSearchInput(v);
  else onDocqInput(v);
}
window.onCenterSearchInput = onCenterSearchInput;

function clearCenterSearch(){
  const q = document.getElementById('q');
  if(q){
    q.value = '';
    onCenterSearchInput('');
    q.focus();
  }
}
window.clearCenterSearch = clearCenterSearch;

function onSearchInput(v){
  cancelServerSearch();
  currentSearchSeq++;
  clearTimeout(searchDebounce);
  if(!v.trim()){ hl(''); return; }
  searchDebounce=setTimeout(()=>hl(v), 350);
}
function hl(q){
  const wg = WG();
  if(!wg || !wg.getModel()) return;
  cancelServerSearch();
  currentSearchSeq++;
  q=(q||'').trim().toLowerCase();
  if(!q){
    highlightSet=null;
    wg.setSearchMatches('', null);
    wg.resetCamera();
    return;
  }
  if(typeof window.gtag === 'function'){
    try{ window.gtag('event', 'search', { search_term: q, search_mode: 'label' }); }catch(_){}
  }
  const matches=[];
  const primary = wg.getPrimaryNodes();
  for(let i = 0; i < primary.length; i++){
    if((primary[i].label || '').toLowerCase().includes(q)) matches.push(primary[i].id);
  }
  highlightSet = new Set(matches);
  wg.setSearchMatches(q, matches);
}
const docqEl=document.getElementById('docq');
if(docqEl){
  docqEl.addEventListener('keydown',e=>{
    if(e.key!=='Enter') return;
    e.preventDefault();
    doDocServerSearch(e.target.value);
  });
}
const qEl=document.getElementById('q');
if(qEl){
  qEl.addEventListener('keydown',e=>{
    if(e.key === 'Escape'){
      e.preventDefault();
      clearCenterSearch();
      return;
    }
    if(e.key!=='Enter') return;
    e.preventDefault();
    const val = (e.target.value || '').trim();
    if(listMode() !== 'entities'){
      cancelServerSearch();
      currentSearchSeq++;
      clearTimeout(searchDebounce);
      doDocServerSearch(val);
    } else {
      cancelServerSearch();
      currentSearchSeq++;
      clearTimeout(searchDebounce);
      hl(val);
      const wg = WG();
      if(wg && val){
        const qVal = val.toLowerCase();
        const matches = wg.getPrimaryNodes().filter(n => (n.label || '').toLowerCase().includes(qVal)).map(n => n.id);
        if(matches.length === 1) loadNode(matches[0]);
      }
    }
  });
}
function doSemantic(){
  const docqVal = (document.getElementById('docq') ? document.getElementById('docq').value : '').trim();
  const qVal = (document.getElementById('q') ? document.getElementById('q').value : '').trim();
  const qv = docqVal || qVal;
  if(docqVal){
    doDocServerSearch(docqVal);
  } else {
    semanticSearch(qv);
  }
}

// --- 인증 상태 표시 ---
// 첫 페인트는 unknown/read-only이며, /whoami가 exact owner를 확인한 경우에만 쓰기 UI를
// 승격한다. 버튼 숨김과 별개로 모든 쓰기 함수도 canWrite()를 확인한다.
function updateSearchModeUI(){
  if(typeof updateCenterSearchMode === 'function' && typeof centerView !== 'undefined'){
    updateCenterSearchMode(centerView);
  }
}
function setAccessScope(scope, reason){
  AUTH_SCOPE = ['owner','write','readonly','anonymous'].includes(scope) ? scope : 'unknown';
  READONLY = !canWrite();
  document.body.dataset.authScope=AUTH_SCOPE;
  document.body.classList.toggle('ro', READONLY);
  const addBtn = document.getElementById('addbtn');
  if(addBtn) addBtn.hidden = !(canDirectIngest() || canOneStopSharedIngest());
  if(window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.syncAddButtonState === 'function') window.ClaireIngestDialogs.syncAddButtonState();
  const reingOpt = document.getElementById('ingest-opt-reingest');
  const regenOpt = document.getElementById('ingest-opt-regen');
  if(reingOpt) reingOpt.hidden = !canDirectIngest();
  if(regenOpt) regenOpt.hidden = !(canDirectIngest() || canMaintain());
  // 관리·설정 기능은 콘솔(/admin/*, /account/*, /settings/*)에 있다. 햄버거 메뉴의 콘솔 항목으로 이동한다.
  if(window.ClaireAppBar){
    const themeAuthed = isThemeWorkspace() && Boolean(THEME_WORKSPACE.is_authenticated);
    const showConsole = isThemeWorkspace() ? themeAuthed : canWrite();
    const showSynd = isThemeWorkspace() ? (themeAuthed && (THEME_WORKSPACE.scope === 'owner' || THEME_WORKSPACE.scope === 'write')) : canWrite();
    window.ClaireAppBar.setConsoleLink({
      visible: showConsole,
      href: IS_ADMIN ? '/admin' : '/account',
      label: IS_ADMIN ? tr("ws.bar.admin_console") : tr("ws.bar.my_settings"),
      icon: IS_ADMIN ? 'wrench' : 'settings'
    });
    if(typeof window.ClaireAppBar.setModerationVisible === 'function'){
      window.ClaireAppBar.setModerationVisible(showConsole);
    }
    window.ClaireAppBar.setLogoutVisible(isThemeWorkspace() ? themeAuthed : (AUTH_SCOPE === 'owner' || AUTH_SCOPE === 'write' || AUTH_SCOPE === 'readonly'));
    window.ClaireAppBar.setSyndicationVisible(showSynd);
  }
  loadSharedKbBar();
  const canPurge = canRemove();
  const synthBtn = document.getElementById('reportbtn');
  if(synthBtn) synthBtn.hidden = isThemeWorkspace() || !canWrite();
  const purgeBtn = document.getElementById('purgebtn');
  if(purgeBtn){
    purgeBtn.hidden = !canPurge;
    const pLbl = purgeBtn.querySelector('.btn-label');
    if(pLbl) pLbl.textContent = tr(isSharedWorkspace() ? 'ws.kb.remove_contrib' : 'ws.menu.purge');
    purgeBtn.title = tr(isSharedWorkspace() ? 'ws.kb.remove_contrib' : 'ws.menu.purge_title');
    purgeBtn.setAttribute('aria-label', tr(isSharedWorkspace() ? 'ws.kb.remove_contrib' : 'ws.menu.purge'));
  }
  const dangerSep = document.querySelector('#graph-section .menu-danger-sep');
  if(dangerSep) dangerSep.hidden = !canPurge;
  const reditBtn = document.getElementById('reditbtn');
  if(reditBtn){
    const allowEdit = canCurate();
    reditBtn.hidden = !allowEdit;
    reditBtn.style.display = allowEdit ? '' : 'none';
  }
  if(isThemeWorkspace()){
    const presTab = document.getElementById('centertab-presentation');
    if(presTab) presTab.style.display = 'none';
    const l25Btn = document.getElementById('layer25d-btn');
    if(l25Btn){ l25Btn.hidden = true; l25Btn.style.display = 'none'; }
    const lStack = document.getElementById('layerstack');
    if(lStack){ lStack.hidden = true; lStack.replaceChildren(); }
  } else if(layerMode25D){
    renderLayerStackLegend();
  }
  if(!canWrite()){
    showHidden=false;
    const wg = WG();
    if(wg) wg.clearTrail();
    // owner 전용 동적 UI를 네트워크 재조회보다 먼저 제거한다. 뒤늦게 도착하는
    // node/document 응답도 render 시점의 canWrite()로 다시 판정한다.
    panel.innerHTML=defaultHint();
  }
  updateSearchModeUI();
  syncManageButton();
  renderDocs();
  if(typeof renderHome === 'function' && centerView === 'home') renderHome();
  if(selectedNodeId) loadNode(selectedNodeId);
  else if(centerView === 'entities' && typeof renderGraphInsights === 'function') renderGraphInsights();
  else if(centerView === 'documents' && (activeDoc || (typeof curReaderDoc !== 'undefined' && curReaderDoc))) loadDocPanel(activeDoc || curReaderDoc);
  else if(panel) panel.innerHTML=defaultHint();
  if(typeof renderReader === 'function' && curReaderDocData && (activeDoc === curReaderDocData.id || (typeof curReaderDoc !== 'undefined' && curReaderDoc === curReaderDocData.id))){
    renderReader(curReaderDocData);
  }
  // The stats request of the page load applies the effort options from its response. Only the first scope decision uses that request. A later scope decision, or a page load request that gave no data, reads the server again.
  const bootStats = bootStatsRequest;
  bootStatsRequest = null;
  if(!isThemeWorkspace() && (canDirectIngest() || canMaintain() || canOneStopSharedIngest())){
    if(canOneStopSharedIngest()){
      fetch(rootUrl('stats'), { cache: 'no-store' }).then(r => r.ok ? r.json() : null).then(d => { if(d) applyEffortSpecFromStats(d); }).catch(() => {});
    } else if(bootStats){
      bootStats.then(d => { if(!d) refreshIngestEffortSpec(); }, () => { refreshIngestEffortSpec(); });
    } else {
      refreshIngestEffortSpec();
    }
  }
}
function expireWriteAccess(){
  IS_ADMIN = false;
  setAccessScope('unknown','expired');
}

async function synth(){
  const wg = WG();
  if(wg && typeof wg.generateReportFromSelection === 'function'){
    return wg.generateReportFromSelection();
  }
}
async function semanticSearch(q){
  q=(q||'').trim(); if(!q) return;
  if(isThemeWorkspace()){ hl(q); return; }
  cancelServerSearch();
  const seq = ++currentSearchSeq;
  let abortController = null;
  if(typeof AbortController !== 'undefined'){
    abortController = new AbortController();
    currentSearchAbort = abortController;
  }
  const isSemantic = hasApiProvider() && AUTH_SCOPE !== 'anonymous' && AUTH_SCOPE !== 'unknown';
  const searchMode = isSemantic ? 'hybrid' : 'fts';
  if(typeof window.gtag === 'function'){
    try{ window.gtag('event', 'search', { search_term: q, search_mode: searchMode }); }catch(_){}
  }
  const requestedMode = isSemantic ? tr("ws.search.ai") : tr("ws.search.fts");
  const statEl = document.getElementById('stat');
  if(statEl) statEl.textContent=tr('ws.search.in_progress', { mode: requestedMode });
  let r;
  try{
    const reqOpts = {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({query:q, summarize:false, limit:12, mode:searchMode})
    };
    if(abortController) reqOpts.signal = abortController.signal;
    r=await fetch(apiUrl('search'), reqOpts);
  }
  catch(e){
    if(abortController && abortController.signal.aborted) return;
    if(seq !== currentSearchSeq) return;
    if(statEl) statEl.textContent=tr("ws.search.failed");
    return;
  }
  if(seq !== currentSearchSeq) return;
  if(r.status===401||r.status===404){ expireWriteAccess(); if(statEl) statEl.textContent=tr("ws.common.session_expired_web"); return; }
  if(r.status===429){ if(statEl) statEl.textContent=tr("ws.search.rate_limited"); return; }
  let d={}; try{ d=await r.json(); }catch(_){}
  if(seq !== currentSearchSeq) return;
  if(!r.ok){ if(statEl) statEl.textContent=tr('ws.search.http_error', { status: r.status }); return; }
  const ids=(d.hits||[]).map(h=>h.id).filter(Boolean);
  highlightSet = new Set(ids);
  const wg = WG();
  if(wg) wg.setSearchMatches(q, ids);
  const actualMode=(d.mode==='fts'||searchMode==='fts')?tr("ws.search.fts"):tr("ws.search.ai");
  if(statEl){
    statEl.textContent=ids.length
      ? tr('ws.search.mode_count', { mode: actualMode, count: ids.length })
      : tr('ws.search.no_result', { mode: actualMode });
  }
}

// --- 고유 상태 및 안내 배너 시스템 (ClaireStatusBanner) ---
// A preset render() returns text (a string) or DOM nodes. show() never parses a string as HTML, thus data in a message stays text.
const ClaireStatusBanner = (function(){
  function bannerDocLink(doc){
    const link = document.createElement('a');
    link.href = '#';
    link.style.color = 'var(--accent)';
    link.style.textDecoration = 'underline';
    link.textContent = doc.title || doc.id;
    link.addEventListener('click', function(ev){
      ev.preventDefault();
      selectDoc(doc.id);
      setCenterView('documents');
    });
    return link;
  }
  function bannerCode(text){
    const code = document.createElement('code');
    code.textContent = text;
    return code;
  }
  const presets = {
    format_mismatch: {
      level: 'warning',
      icon: 'warning',
      title: tr("ws.banner.format_title"),
      render: function(data){
        const cfg = (data.configured || 'adoc').toUpperCase();
        const other = (data.configured === 'adoc' ? 'md' : 'adoc').toUpperCase();
        const count = data.mismatched || data.mismatched_docs || 0;
        const samples = data.mismatched_docs_sample || [];
        if (count === 1 && samples.length > 0) {
          const bold = document.createElement('b');
          bold.append(bannerDocLink(samples[0]));
          return ClaireI18n.tNodes('ws.banner.format_one', { configured: cfg, other: other, doc: bold });
        }
        return ClaireI18n.tNodes('ws.banner.format_many', { configured: cfg, count: count, other: other, command: bannerCode('./cb-manuscript app format-migrate --apply') });
      },
      actionLabel: function(data){
        const count = (data && (data.mismatched || data.mismatched_docs)) || 0;
        return count === 1 ? tr("ws.banner.open_doc") : tr("ws.banner.filter_mismatch");
      },
      action: function(data){
        const count = (data && (data.mismatched || data.mismatched_docs)) || 0;
        const samples = (data && data.mismatched_docs_sample) || [];
        if (count === 1 && samples.length > 0) {
          selectDoc(samples[0].id);
          setCenterView('documents');
        } else {
          filterDocsByFormatMismatch();
        }
      }
    },
    format_missing: {
      level: 'info',
      icon: 'info',
      title: tr("ws.banner.detail_title"),
      render: function(data){
        const count = data.missing_detail_docs || 0;
        const samples = data.missing_docs_sample || [];
        if (count === 1 && samples.length > 0) {
          const link = bannerDocLink(samples[0]);
          link.style.fontWeight = '600';
          const nodes = ClaireI18n.tNodes('ws.banner.detail_one');
          nodes.append(' ', link);
          return nodes;
        }
        return ClaireI18n.tNodes('ws.banner.detail_many', { count: count, command: bannerCode('./cb-manuscript app format-migrate --apply') });
      },
      actionLabel: function(data){
        const count = (data && data.missing_detail_docs) || 0;
        return count === 1 ? tr("ws.banner.open_doc") : tr("ws.banner.filter_missing");
      },
      action: function(data){
        const count = (data && data.missing_detail_docs) || 0;
        const samples = (data && data.missing_docs_sample) || [];
        if (count === 1 && samples.length > 0) {
          selectDoc(samples[0].id);
          setCenterView('documents');
        } else {
          filterDocsByMissingDetail();
        }
      }
    },
    format_ok: {
      level: 'success',
      icon: 'check-circle',
      title: tr("ws.banner.format_ok_title"),
      render: function(data){
        const cfg = (data.configured || 'adoc').toUpperCase();
        const total = data.total_docs || data.matching_docs || 0;
        return tr('ws.banner.format_ok', { count: total, format: cfg });
      }
    },
    readonly_mode: {
      level: 'info',
      icon: 'lock',
      title: tr("ws.banner.readonly_title"),
      render: function(){
        return tr("ws.banner.readonly");
      }
    },
    network_error: {
      level: 'error',
      icon: 'bolt',
      title: tr("ws.banner.offline_title"),
      render: function(data){
        return (data && data.message) || tr("ws.banner.offline");
      },
      actionLabel: tr("ws.banner.reload"),
      action: function(){
        if (typeof window !== 'undefined' && window.location && window.location.reload) {
          window.location.reload();
        }
      }
    },
    refresh_pending: {
      level: 'warning',
      icon: 'clock',
      title: tr("ws.banner.queued_title"),
      render: function(data){
        const count = (data && data.count) || tr('ws.banner.some');
        return tr('ws.banner.queued', { count: count });
      }
    },
    custom_notice: {
      level: 'info',
      icon: 'megaphone',
      title: tr("ws.banner.notice"),
      render: function(data){
        return (data && data.message) || '';
      }
    }
  };

  let activeStatus = null;
  let activeData = null;

  return {
    presets: presets,
    register: function(key, def){
      presets[key] = def;
    },
    show: function(presetKey, data, options){
      if(presetKey === 'format_mismatch' || presetKey === 'format_missing') return;
      const banner = document.getElementById('format-warn-banner');
      const text = document.getElementById('format-warn-text');
      const badge = document.getElementById('format-warn-badge');
      const iconEl = document.getElementById('format-warn-icon');
      const titleEl = document.getElementById('format-warn-title');
      const actBtn = document.getElementById('format-warn-actbtn');
      if(!banner || !text) return;

      const preset = presets[presetKey] || presets.custom_notice;
      const opts = Object.assign({}, preset, options || {});
      const pData = data || {};
      activeStatus = presetKey;
      activeData = pData;

      banner.className = 'status-banner banner-' + (opts.level || 'warning');
      if (iconEl) iconEl.setAttribute('data-icon', opts.icon || 'info');
      if (titleEl) titleEl.textContent = opts.title || tr("ws.banner.notice");
      if (badge && opts.title === '') badge.style.display = 'none';
      else if (badge) badge.style.display = 'inline-flex';

      const content = typeof opts.render === 'function' ? opts.render(pData) : (opts.message || '');
      text.replaceChildren(content instanceof Node ? content : String(content));

      if (actBtn) {
        const rawLabel = typeof opts.actionLabel === 'function' ? opts.actionLabel(pData) : opts.actionLabel;
        if (rawLabel && typeof opts.action === 'function') {
          actBtn.textContent = rawLabel;
          actBtn.style.display = 'inline-block';
        } else {
          actBtn.style.display = 'none';
        }
      }

      banner.style.display = 'flex';
    },
    hide: function(){
      const banner = document.getElementById('format-warn-banner');
      if (banner) banner.style.display = 'none';
      activeStatus = null;
      activeData = null;
    },
    handleAction: function(){
      if (!activeStatus) return;
      const preset = presets[activeStatus];
      const actBtn = document.getElementById('format-warn-actbtn');
      if (preset && typeof preset.action === 'function') {
        preset.action(activeData, actBtn);
      }
    },
    getStatus: function(){
      return { status: activeStatus, data: activeData };
    }
  };
})();

// documents와 /whoami를 병렬로 읽되, scope가 확정되기 전 렌더는 항상 read-only다.
syncColorSchemeBtn();   // Sync sun/moon icon to the stored color scheme (applied early in head inline script).
fetchThemes();    // 지식 관리자가 정의한 테마 목록을 조회하여 셀렉터 구성
const bootView = initialCenterView();
if(bootView !== 'home' && typeof setCenterView === 'function'){
  centerView = 'home';
  setCenterView(bootView, { pushHistory: false });
}
loadThemeDocuments();
if(isThemeWorkspace()){
  IS_ADMIN = Boolean(THEME_WORKSPACE.is_admin);
  KB_CAPS.clear();
  KB_ARCHIVED = false;
  const effectiveScope = THEME_WORKSPACE.is_authenticated ? 'readonly' : 'anonymous';
  setAccessScope(effectiveScope);
} else {
  fetch(apiUrl('whoami')).then(r=>{ if(!r.ok) throw new Error('whoami failed'); return r.json(); }).then(d=>{
    IS_ADMIN = d.is_admin === true;
    KB_CAPS.clear();
    if(Array.isArray(d.kb_capabilities)){
      d.kb_capabilities.forEach(c => { if(c) KB_CAPS.add(String(c)); });
    }
    KB_ARCHIVED = d.kb_archived === true;
    if(d.kb_kind === 'shared' || (d.kb_kind === 'personal' && !KB_PIN_RE.test(API_BASE))) KB_KIND = d.kb_kind;
    if(isSharedWorkspace()){
      const hasSharedWrite = !KB_ARCHIVED && (KB_CAPS.has('review') || KB_CAPS.has('curate') || KB_CAPS.has('maintain') || KB_CAPS.has('remove') || KB_CAPS.has('document_merge') || KB_CAPS.has('settings') || KB_CAPS.has('people'));
      const hasSharedIngest = !KB_ARCHIVED && KB_CAPS.has('contribute_direct');
      let sharedScope = d.scope === 'anonymous' ? 'anonymous' : 'readonly';
      if(sharedScope !== 'anonymous'){
        if(hasSharedWrite) sharedScope = d.scope || 'readonly';
        else if(hasSharedIngest) sharedScope = (d.scope === 'owner' || d.scope === 'write') ? 'write' : 'readonly';
      }
      setAccessScope(sharedScope);
    } else {
      var effectiveScope = (d.relation === 'visitor' || d.relation !== 'owner') ? (d.scope === 'anonymous' ? 'anonymous' : 'readonly') : (d.scope || 'readonly');
      setAccessScope(effectiveScope); // replaces setAccessScope(d.scope) with relation-checked effectiveScope
    }
  }).catch(()=>{
    IS_ADMIN = false;
    KB_CAPS.clear();
    KB_ARCHIVED = false;
    setAccessScope('unknown','failed');
  });
}

// --- 브라우저 히스토리 (뒤로가기 / 앞으로가기) 내비게이션 핸들러 ---
window.addEventListener('popstate', e => {
  isPoppingHistory = true;
  try{
    const p = window.location.pathname || '/';
    const search = window.location.search || '';
    const base = API_BASE.endsWith('/') ? API_BASE : (API_BASE + '/');
    const rel = p.startsWith(base) ? p.slice(base.length).replace(/\/+$/, '') : '';
    const isUhConn = rel === 'followers' || rel === 'following';
    const isUhPost = new URLSearchParams(search).has('post');
    const r = document.getElementById('reader');
    const gdm = document.getElementById('graphdocmenu');

    if(isUhConn || isUhPost){
      if(typeof docDrawerOpen !== 'undefined' && docDrawerOpen) closeDocDrawer(false);
      if(r && r.classList.contains('open')) closeReader(false, false);
      if(drawerOpen || detailOpen) closeDrawer(false, false);
      if(gdm && !gdm.hidden) closeGraphDocPicker(true, false);
      if(typeof setCenterView === 'function') setCenterView('home', { pushHistory: false });
      lastPushedHistory = getAppHistorySnapshot();
      return;
    }

    const route = parseWorkspaceRoute(p, search);
    const rawState = e.state || {};
    const targetView = route.view || rawState.centerView || rawState.view || 'home';
    // The URL of an entry is a section route or a permalink: the item comes from `history.state` (`PR-D1`).
    const targetDocId = route.docId || rawState.docId || null;
    const targetNodeId = route.nodeId || rawState.nodeId || null;
    const state = {
      centerView: targetView,
      pane: rawState.pane || 'entities',
      modal: rawState.modal || null,
      docId: targetDocId,
      nodeId: targetNodeId,
    };
    lastPushedHistory = state;

    // 1. 모달 닫기
    if(state.modal !== 'docdrawer' && typeof docDrawerOpen !== 'undefined' && docDrawerOpen){
      closeDocDrawer(false);
    }
    if(state.modal !== 'reader' && r && r.classList.contains('open')){
      closeReader(false, false);
    }
    if(state.modal !== 'drawer' && (drawerOpen || detailOpen)){
      closeDrawer(false, false);
    }
    if(state.modal !== 'graphdocmenu' && gdm && !gdm.hidden){
      closeGraphDocPicker(true, false);
    }

    // 2. 작업 영역(pane) 및 centerView 전환
    if(state.pane && state.pane !== activePane){
      revealWorkspace(state.pane, false, false);
    }
    if(typeof setCenterView === 'function'){
      setCenterView(targetView, { pushHistory: false });
    }

    // 3. 모달 열기
    if(state.modal === 'docdrawer'){
      if(typeof docDrawerOpen !== 'undefined' && !docDrawerOpen){
        openDocDrawer(false);
      }
    } else if(state.modal === 'reader' && state.docId){
      if(!r || !r.classList.contains('open') || curReaderDoc !== state.docId){
        openReader(state.docId, false);
      }
    } else if(state.modal === 'drawer'){
      if(!drawerOpen && !detailOpen){
        openDrawer(false);
      }
    } else if(state.modal === 'graphdocmenu'){
      if(gdm && gdm.hidden){
        openGraphDocPicker(false);
      }
    }

    // 4. centerView별 상태 복원
    if(targetView === 'documents'){
      if(state.nodeId){
        loadNode(state.nodeId, true, false, false);
      } else if(state.docId){
        if(curReaderDoc !== state.docId || activeDoc !== state.docId || selectedNodeId || !curReaderDocData || curReaderDocData.id !== state.docId){
          openReader(state.docId, false);
        } else {
          renderDocPanel(curReaderDocData);
          document.title = curReaderDocData.title ? (curReaderDocData.title + ' — Claire Bible') : tr('reader.doc_title');
        }
      } else {
        selectedNodeId = null;
        currentNodeData = null;
      }
    } else if(targetView === 'entities'){
      if(state.nodeId){
        loadNode(state.nodeId, true, true, false);
        if(typeof focusOnNode === 'function') focusOnNode(state.nodeId);
      } else {
        selectedNodeId = null;
        currentNodeData = null;
        nodeLoadSeq++;
        if(typeof closeEntityRow === 'function') closeEntityRow();
        const wg = WG();
        if(wg) wg.setSelectedNode(null);
        if(typeof renderGraphInsights === 'function') renderGraphInsights();
        syncWorkspaceLayout();
      }
    }
  }finally{
    isPoppingHistory = false;
  }
});

syncListPane();
syncManageButton();
// 초기 베이스 히스토리 엔트리 등록
replaceAppHistory({
  centerView: centerView || 'home',
  pane: activePane || 'entities',
  modal: getActiveModalName(),
  docId: INITIAL_ROUTE.docId || (typeof curReaderDoc !== 'undefined' ? curReaderDoc : null) || activeDoc || null,
  nodeId: INITIAL_ROUTE.nodeId || selectedNodeId || null,
  keepUrl: true,
});

// 읽기전용 디버그 핸들(테스트/Playwright 검증용 — closure 상태 관찰). 부작용 없음.

// --- Home view (design Section 5, units HW-1 & HW-2): facts, recent ingestion, knowledge map, maintenance ---
// Rule: a card shows only stored facts. When its source is absent, the card is hidden.
let homeStats = null, homeStatsSeq = 0, homeStatsRequest = null;
function homeEntityCount(docId){
  const wg = WG();
  const m = wg ? wg.getModel() : null;
  if(!m) return null;
  const list = m.docToNodes && m.docToNodes.get(String(docId));
  return list ? list.length : 0;
}
function drawHomeMiniMap(){
  const wg = WG();
  if(!wg) return;
  wg.drawHomeMiniMap(
    document.getElementById('home-minimap'),
    document.getElementById('home-minimap-canvas'),
    { themeKey: String(activeThemeId || '0') }
  );
}
function getGraphInsightLists(){
  const wg = WG();
  return wg ? wg.getInsightLists() : null;
}

function renderMapRowsHtml(items, unitKey, valueFn, extraClass = '', isHub = false){
  return items.map(n => {
    const color = TYPE_COLORS[n.group] || '#8b949e';
    const val = tr(unitKey, {count: valueFn(n)});
    const cls = 'home-map-row' + (extraClass ? (' ' + extraClass) : '');
    const dotCls = isHub ? 'home-map-dot hub' : 'home-map-dot';
    return '<button type="button" class="' + cls + '" role="listitem" data-home-ent="' + esc(n.id) + '" data-insight-ent="' + esc(n.id) + '" onmouseenter="setEntityHoverHighlight(' + jsArg(n.id) + ')" onmouseleave="clearEntityHoverHighlight()" onfocus="setEntityHoverHighlight(' + jsArg(n.id) + ')" onblur="clearEntityHoverHighlight()"><span class="' + dotCls + '" style="background:' + esc(color) + '"></span><span class="home-map-name">' + esc(n.label || n.id) + '</span><span class="home-map-val">' + esc(val) + '</span></button>';
  }).join('');
}
function renderHomeMapRows(el, items, unitKey, valueFn, isHub = false){
  if(!el) return;
  el.innerHTML = renderMapRowsHtml(items, unitKey, valueFn, '', isHub);
}
function renderHomeMap(){
  const card = document.getElementById('home-map'); if(!card) return;
  if(isPrivateKbVisitorHome()){
    card.hidden = true;
    const wg = WG();
    if(wg && typeof wg.stopHomeMiniMapLoop === 'function') wg.stopHomeMiniMapLoop();
    return;
  }
  const insights = getGraphInsightLists();
  if(!insights){ card.hidden = true; return; }
  card.hidden = false;
  const { hubs, bridges, recent } = insights;
  renderHomeMapRows(document.getElementById('home-map-hubs-rows'), hubs, 'home.map.connections_unit', n => n.degree || 0, true);
  renderHomeMapRows(document.getElementById('home-map-bridges-rows'), bridges, 'home.map.docs_unit', n => (n.sources || []).length, false);
  const colRecent = document.getElementById('home-map-col-recent');
  if(colRecent){
    colRecent.hidden = !recent.length;
    if(recent.length) renderHomeMapRows(document.getElementById('home-map-recent-rows'), recent, 'home.map.connections_unit', n => n.degree || 0, false);
  }
  const recentTab = document.querySelector('[data-home-map-tab="recent"]');
  if(recentTab) recentTab.hidden = !recent.length;
  drawHomeMiniMap();
}
function isPrivateKbVisitorHome(){
  if(AUTH_SCOPE === 'owner') return false;
  const theme = (typeof findTheme === 'function') ? findTheme(activeThemeId) : null;
  const sharedKb = isSharedWorkspace() ? sharedKbCache.kb : null;
  if(theme && theme.is_public === false) return true;
  if(sharedKb && sharedKb.is_public === false) return true;
  return false;
}
function renderHomeHealthStrip(){
  const strip = document.getElementById('home-health-strip');
  if(!strip) return;
  if(isPrivateKbVisitorHome()){
    strip.hidden = true;
    return;
  }
  const wg = WG();
  if(!wg || typeof wg.getHealthSummary !== 'function'){
    strip.hidden = true;
    return;
  }
  const summary = wg.getHealthSummary();
  if(!summary || !summary.hasIntelligence){
    strip.hidden = true;
    return;
  }
  if(!summary.hasContradictions && typeof wg.ensureContradictionsLoaded === 'function'){
    wg.ensureContradictionsLoaded(false);
  }
  const clustersEl = document.getElementById('home-health-clusters-val');
  const conflictsEl = document.getElementById('home-health-conflicts-val');
  const mismatchesEl = document.getElementById('home-health-mismatches-val');
  if(clustersEl){
    clustersEl.textContent = String(summary.clusters || 0);
  }
  if(conflictsEl){
    const c = Number(summary.conflicts || 0);
    conflictsEl.textContent = String(c);
    conflictsEl.classList.toggle('danger', c > 0);
  }
  if(mismatchesEl){
    const mg = Number(summary.mismatchGroups || 0);
    const mr = Number(summary.mismatchRows || 0);
    mismatchesEl.textContent = mg > 0 ? (mr > 0 ? (mg + ' · ' + mr) : String(mg)) : (summary.hasContradictions ? '0' : '—');
    mismatchesEl.classList.toggle('warn', mg > 0);
  }
  strip.hidden = false;
}

function renderGraphInsights(){
  const wg = WG();
  if(centerView !== 'entities') return;
  if(wg && typeof wg.renderEntityWorkspace === 'function'){
    wg.renderEntityWorkspace(currentNodeData && currentNodeData.id === selectedNodeId ? currentNodeData : null);
    return;
  }
}
window.renderGraphInsights = renderGraphInsights;
window.getGraphInsightLists = getGraphInsightLists;
function renderHomeMaintenance(){
  const card = document.getElementById('home-maint'), list = document.getElementById('home-maint-list');
  if(!card || !list) return;
  const fs = window.currentFormatStatus;
  if(AUTH_SCOPE !== 'owner' || !fs){
    card.hidden = true;
    list.replaceChildren();
    return;
  }
  const cmd = './cb-manuscript app format-migrate --apply';
  const items = [];
  const missing = Number(fs.missing_detail_docs || 0);
  if(missing > 0) items.push({label: tr('home.maint.missing_detail', {count: missing}), cmd: cmd});
  const mismatched = Number((fs.mismatched != null ? fs.mismatched : fs.mismatched_docs) || 0);
  if(mismatched > 0) items.push({label: tr('home.maint.mismatched', {count: mismatched}), cmd: cmd});
  if(!items.length){
    card.hidden = true;
    list.replaceChildren();
    return;
  }
  card.hidden = false;
  list.innerHTML = items.map(it =>
    '<div class="home-maint-row" role="listitem"><span class="home-row-title">' + esc(it.label) + '</span><span class="home-maint-cmdwrap"><code class="home-cmd">' + esc(it.cmd) + '</code><button type="button" class="home-copy-btn" data-home-copy="' + esc(it.cmd) + '">' + esc(tr('home.maint.copy')) + '</button></span></div>'
  ).join('');
}
let homeThemesCache = null, homeThemesRequest = null;
function renderHomeThemes(){
  const card = document.getElementById('home-themes'), list = document.getElementById('home-themes-list');
  if(!card || !list) return;
  const paint = (themes) => {
    const items = Array.isArray(themes) ? themes : [];
    card.hidden = !items.length;
    if(!items.length){ list.innerHTML = '<p class="hint">' + esc(tr('ws.kb.home_themes_empty')) + '</p>'; return; }
    list.innerHTML = '<div class="claire-tags">' + items.slice(0, 8).map(th => {
      const num = th.number;
      const cls = th.knowledge_type === 'fictional' ? 'fic' : 'acc';
      return '<a class="claire-tag ' + cls + '" href="/themes/' + encodeURIComponent(num) + '/">' + esc(th.label || ('#' + num)) + '</a>';
    }).join('') + '</div>';
  };
  if(homeThemesCache){ paint(homeThemesCache); return; }
  // GET /themes: the root of the collection has each theme in ``themes`` (design Section 7). The home card shows the active ones.
  // The home view draws again for each part of its data that arrives. The request that is in flight serves each of these draws.
  if(homeThemesRequest) return;
  homeThemesRequest = fetch('/themes', { credentials: 'same-origin', headers: { 'Accept': 'application/json' } }).then(r => r.ok ? r.json() : null).then(d => {
    homeThemesCache = ((d && d.themes) || []).filter(th => th.state === 'active');
    paint(homeThemesCache);
  }).catch(() => {}).finally(() => { homeThemesRequest = null; });
}
function hideSharedKbHomeCards(){
  const tagsEl = document.getElementById('home-kb-tags');
  if(tagsEl){ tagsEl.hidden = true; tagsEl.replaceChildren(); }
  const descEl = document.getElementById('home-kb-desc');
  if(descEl){ descEl.hidden = true; descEl.textContent = ''; }
  const manageCard = document.getElementById('home-shared-manage');
  const manageBody = document.getElementById('home-shared-manage-body');
  if(manageCard) manageCard.hidden = true;
  if(manageBody) manageBody.replaceChildren();
  const membersCard = document.getElementById('home-shared-members');
  const membersList = document.getElementById('home-shared-members-list');
  if(membersCard) membersCard.hidden = true;
  if(membersList) membersList.replaceChildren();
  const casesCard = document.getElementById('home-shared-cases-scribe');
  const casesBody = document.getElementById('home-shared-cases-body');
  if(casesCard) casesCard.hidden = true;
  if(casesBody) casesBody.replaceChildren();
}
function renderSharedManageCard(kb, dlgs, ui){
  const card = document.getElementById('home-shared-manage');
  const titleEl = document.getElementById('home-shared-manage-title');
  const bodyEl = document.getElementById('home-shared-manage-body');
  if(!card || !bodyEl) return;
  if(AUTH_SCOPE === 'unknown'){ card.hidden = true; bodyEl.replaceChildren(); return; }
  const hasManage = IS_ADMIN || KB_CAPS.has('review') || KB_CAPS.has('people') || KB_CAPS.has('settings');
  if(titleEl) titleEl.textContent = tr(hasManage ? 'home.shared.manage_title' : 'home.shared.actions_title');
  const isAuthed = AUTH_SCOPE === 'owner' || AUTH_SCOPE === 'write' || AUTH_SCOPE === 'readonly';
  let h = '';
  if(isAuthed){
    const membership = dlgs.membershipOf(kb);
    const actionsHtml = dlgs.kbActionsHtml(kb, { isAdmin: IS_ADMIN }) + sharedKbQuickLinksHtml(kb, membership, false);
    h += '<div class="claire-actions">' + actionsHtml + '</div>' + dlgs.kbMembershipNoteHtml(kb);
  } else {
    const loginHref = rootUrl('login?next=' + encodeURIComponent(window.location.pathname + window.location.search));
    h += '<div class="claire-actions"><a class="claire-btn pri" href="' + esc(loginHref) + '">' + esc(tr('kb.pub.login_to_act')) + '</a></div>';
  }
  h += '<div class="claire-note"><span>' + esc(tr('kb.pub.kb_ingest_blocked_desc')) + '</span></div>';
  bodyEl.innerHTML = h;
  card.hidden = false;
  if(typeof ui.enhance === 'function') ui.enhance(bodyEl);
  if(isAuthed){
    dlgs.bindKbActions(bodyEl, kb, {
      homeHref: kbHomePath('0'),
      onChanged: function(){ refreshSharedKbAll(true); }
    });
  }
}
function renderSharedMembersCard(members){
  const card = document.getElementById('home-shared-members');
  const titleEl = document.getElementById('home-shared-members-title');
  const listEl = document.getElementById('home-shared-members-list');
  if(!card || !listEl) return;
  if(titleEl) titleEl.textContent = tr('kb.pub.kb_members_roles');
  const rows = Array.isArray(members) ? members : [];
  if(!rows.length){
    listEl.removeAttribute('role');
    listEl.innerHTML = '<p class="claire-hint home-shared-empty">' + esc(tr('home.shared.members_empty')) + '</p>';
    card.hidden = false;
    return;
  }
  listEl.setAttribute('role', 'list');
  listEl.innerHTML = rows.map(m => {
    const nameHtml = m.username
      ? '<a class="home-shared-member-link" href="' + esc(rootUrl('@' + encodeURIComponent(m.username) + '/')) + '">' + esc(m.display_name || ('@' + m.username)) + '</a>' +
        (m.display_name && m.display_name !== m.username ? ' <span class="home-shared-member-handle">@' + esc(m.username) + '</span>' : '')
      : '<span>' + esc(m.display_name || m.account || '') + '</span>';
    const tagKey = m.state === 'active' ? ('kb.role.' + (m.role || 'member')) : ('kb.member_state.' + (m.state || 'pending'));
    const tagCls = m.state === 'banned' ? ' danger' : (m.state && m.state !== 'active' ? ' warn' : '');
    return '<div class="home-shared-member-row" role="listitem"><span class="home-shared-member-who">' + nameHtml + '</span><span class="claire-tag' + tagCls + '">' + esc(tr(tagKey)) + '</span></div>';
  }).join('');
  card.hidden = false;
}
function paintSharedKbHomeCards(){
  const dlgs = window.ClaireKbDialogs, ui = window.ClaireUi;
  const kb = sharedKbCache.kb;
  if(!isSharedWorkspace() || isThemeWorkspace() || !dlgs || !ui || !kb || kb.is_personal){
    hideSharedKbHomeCards();
    return;
  }
  const labelEl = document.getElementById('home-kb-label');
  if(labelEl && !labelEl.textContent) labelEl.textContent = (homeStats && homeStats.theme_label) || kb.label || '';
  const tagsEl = document.getElementById('home-kb-tags');
  if(tagsEl){
    const membership = dlgs.membershipOf(kb);
    const archived = KB_ARCHIVED || kb.state === 'archived';
    const policyTag = kb.join_policy ? '<span class="claire-tag">' + esc(tr('kb.join_policy.' + kb.join_policy)) + '</span>' : '';
    tagsEl.innerHTML = '<span class="claire-tag">' + esc(tr('ws.kb.shared_kb_badge')) + '</span>' +
      dlgs.knowledgeTypeTag(kb.knowledge_type) +
      policyTag +
      sharedKbRoleStateTagHtml(membership, archived, dlgs);
    tagsEl.hidden = false;
  }
  const descEl = document.getElementById('home-kb-desc');
  if(descEl){
    const desc = (kb.description || '').trim();
    descEl.textContent = desc;
    descEl.hidden = !desc;
  }
  renderSharedManageCard(kb, dlgs, ui);
  renderSharedMembersCard(sharedKbCache.members);
  renderSharedCasesScribeCard(kb, ui);
}
function renderSharedCasesScribeCard(kb, ui){
  if(!window.ClaireScribeTimeline || !kb || kb.is_personal) return;
  let card = document.getElementById('home-shared-cases-scribe');
  let bodyEl = document.getElementById('home-shared-cases-body');
  if(!card){
    const anchor = document.getElementById('home-shared-members') || document.getElementById('home-shared-manage');
    const hostParent = (anchor && anchor.parentNode) || document.querySelector('#view-home .home-cards');
    if(!hostParent) return;
    card = document.createElement('section');
    card.className = 'home-card home-span2';
    card.id = 'home-shared-cases-scribe';
    card.setAttribute('aria-labelledby', 'home-shared-cases-title');
    const hdr = document.createElement('header');
    const h2 = document.createElement('h2');
    h2.id = 'home-shared-cases-title';
    hdr.appendChild(h2);
    bodyEl = document.createElement('div');
    bodyEl.id = 'home-shared-cases-body';
    bodyEl.className = 'home-shared-cases-body';
    card.appendChild(hdr);
    card.appendChild(bodyEl);
    if(anchor && anchor.nextSibling) hostParent.insertBefore(card, anchor.nextSibling);
    else hostParent.appendChild(card);
  }
  const titleEl = document.getElementById('home-shared-cases-title');
  if(titleEl) titleEl.textContent = tr('scribe.title');
  card.hidden = false;
  if(!bodyEl) return;
  window.ClaireScribeTimeline.mount(bodyEl, {
    kbNumber: kb.number,
    kb: kb,
    wrapCard: false,
    onStateChanged: function(){ refreshSharedKbAll(true); }
  });
}
function loadSharedKbHomeCards(force){
  if(!isSharedWorkspace() || isThemeWorkspace()){
    hideSharedKbHomeCards();
    return Promise.resolve(null);
  }
  return fetchSharedKbBundle(Boolean(force)).then(data => {
    paintSharedKbHomeCards();
    return data;
  });
}
function renderSharedKbHomeCards(){
  if(!isSharedWorkspace() || isThemeWorkspace()){
    hideSharedKbHomeCards();
    return;
  }
  const number = currentSharedKbNumber();
  if(!number){
    hideSharedKbHomeCards();
    return;
  }
  if(sharedKbCache.number === number && sharedKbCache.loaded){
    paintSharedKbHomeCards();
    return;
  }
  loadSharedKbHomeCards(false);
}
function renderHome(){
  const wrap = document.getElementById('homewrap'); if(!wrap) return;
  const theme = (typeof findTheme === 'function') ? findTheme(activeThemeId) : null;
  const sharedKb = isSharedWorkspace() ? sharedKbCache.kb : null;
  const label = document.getElementById('home-kb-label');
  if(label) label.textContent = (homeStats && homeStats.theme_label) || (sharedKb && sharedKb.label) || (theme && theme.label) || '';
  const docs = (allDocs || []).filter(d => d.hidden !== 1);
  const facts = document.getElementById('home-facts');
  if(facts){
    const parts = [];
    if(homeStats && homeStats.documents != null) parts.push(tr('home.facts', {documents: homeStats.documents, entities: homeStats.entities, relations: homeStats.relations}));
    if(docs.length && docs[0].fetched_at) parts.push(tr(isSharedWorkspace() ? 'home.facts.last_contribution' : 'home.facts.last_ingest', {time: dayOf(docs[0].fetched_at)}));
    facts.textContent = parts.join(' · ');
  }
  const recentTitle = document.getElementById('home-recent-title');
  if(recentTitle){
    const recentKey = isSharedWorkspace() ? 'home.recent.title_shared' : 'home.recent.title';
    recentTitle.setAttribute('data-i18n', recentKey);
    recentTitle.textContent = tr(recentKey);
  }
  const card = document.getElementById('home-recent'), list = document.getElementById('home-recent-list');
  if(card && list){
    const rows = docs.slice(0, 5);
    card.hidden = !rows.length;
    list.innerHTML = rows.map(d => {
      const count = homeEntityCount(d.id);
      const sub = [d.fetched_at ? dayOf(d.fetched_at) : '', count == null ? '' : tr('home.recent.entities', {count: count})].filter(Boolean).join(' · ');
      return '<button type="button" class="home-row" role="listitem" data-home-doc="' + esc(d.id) + '"><span class="home-row-kind">' + esc(d.source_type || '') + '</span><span class="home-row-main"><span class="home-row-title">' + esc(d.title || tr('home.recent.untitled')) + '</span><span class="home-row-sub">' + esc(sub) + '</span></span></button>';
    }).join('');
  }
  renderHomeHealthStrip();
  renderHomeMap();
  renderHomeThemes();
  renderHomeMaintenance();
  renderSharedKbHomeCards();
  if(window.ClaireUserHome && typeof window.ClaireUserHome.refreshWorkspaceHome === 'function'){
    window.ClaireUserHome.refreshWorkspaceHome(theme);
  }
}
// Retired #home-flow stage strip: User Home now serves ActivityPub social interaction directly via the left sidebar.
function paintHomeFlow(){}
function renderHomeFlow(){}
function loadHomeStats(){
  const seq = ++homeStatsSeq;
  // homeStatsRequest: the request while it is in flight. enterHome() reads it when its own change of the view started this load.
  const req = fetch(apiUrl('stats'), {cache: 'no-store'}).then(r => r.ok ? r.json() : null).catch(() => null);
  homeStatsRequest = req;
  req.then(d => {
    if(homeStatsRequest === req) homeStatsRequest = null;
    if(seq !== homeStatsSeq || !d) return;
    homeStats = d;
    if(centerView === 'home') renderHome();
  }).catch(() => {});
}
(function(){
  const wrap = document.getElementById('homewrap');
  if(wrap) wrap.addEventListener('click', e => {
    const mapTab = e.target.closest('[data-home-map-tab]');
    if(mapTab){
      const key = mapTab.dataset.homeMapTab;
      const lists = document.getElementById('home-map-lists');
      const cur = lists ? lists.getAttribute('data-map-view') : 'all';
      const next = cur === key ? 'all' : key;
      if(lists) lists.setAttribute('data-map-view', next);
      document.querySelectorAll('[data-home-map-tab]').forEach(btn => {
        const active = btn.dataset.homeMapTab === next;
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-selected', active ? 'true' : 'false');
      });
      return;
    }
    const healthBtn = e.target.closest('[data-home-health]');
    if(healthBtn){
      const target = healthBtn.dataset.homeHealth;
      openEntitiesWithGraphDock();
      const wg = WG();
      if(target === 'conflicts' && wg && typeof wg.openAuditTab === 'function'){
        wg.openAuditTab('conflict');
      } else if(target === 'mismatches' && wg && typeof wg.openAuditTab === 'function'){
        wg.openAuditTab('schema_mismatch');
      } else if(target === 'clusters'){
        selectedNodeId = null;
        currentNodeData = null;
        if(wg && typeof wg.setSelectedNode === 'function') wg.setSelectedNode(null);
        if(wg && typeof wg.setWorkspaceTab === 'function') wg.setWorkspaceTab('detail');
      }
      return;
    }
    const docRow = e.target.closest('[data-home-doc]');
    if(docRow){ selectDoc(docRow.dataset.homeDoc); return; }
    const entRow = e.target.closest('[data-home-ent]');
    if(entRow && entRow.dataset.homeEnt){
      const id = entRow.dataset.homeEnt;
      openEntitiesWithGraphDock();
      loadNode(id, true, true);
      return;
    }
    const copyBtn = e.target.closest('[data-home-copy]');
    if(copyBtn && copyBtn.dataset.homeCopy && navigator.clipboard && navigator.clipboard.writeText){
      navigator.clipboard.writeText(copyBtn.dataset.homeCopy).catch(() => {});
    }
  });
})();

// --- Hamburger menu sync hook ---
function syncManageButton(){
  const btn = document.getElementById('hamburger-btn');
  if(btn) btn.hidden = false;
}

// The content of the panel changes when the context changes (a node, a document, or the default hint), thus the open state of the context panel follows it.
if(panel && typeof MutationObserver === 'function'){
  new MutationObserver(() => syncWorkspaceLayout()).observe(panel, {childList: true});
}

window.claireDebug = {
  get model(){ const wg = WG(); return wg ? wg.getModel() : null; },
  get sceneSpec(){ const wg = WG(); return wg ? wg.getSceneSpec() : null; },
  get lens(){ const wg = WG(); return wg ? wg.getState().lens : 'map'; },
  get mapViewMode(){ const wg = WG(); return wg ? wg.getMapViewMode() : 'atlas'; },
  get expandedUnitIds(){ const wg = WG(); return wg ? wg.getExpandedUnitIds() : []; },
  get trail(){ const wg = WG(); return wg ? wg.getTrail() : []; },
  get units(){ const wg = WG(); return wg ? wg.getUnits() : []; },
  visibleNodes(){ const wg = WG(); return wg ? wg.getVisibleNodes() : []; },
  visibleEdges(){ const wg = WG(); return wg ? wg.getVisibleEdges() : []; },
  visibleNodePoints(){ const wg = WG(); return wg ? wg.getVisibleNodePoints() : []; },
  get sel(){ const wg = WG(); return wg ? wg.getSelectedNodes() : []; },
  get hoverId(){ const wg = WG(); return wg ? wg.getHoverId() : null; },
  get highlight(){ return highlightSet ? [...highlightSet] : null; },
  get selected(){ return selectedNodeId; },
  get activeDoc(){ return activeDoc; },
  get synth(){ const wg = WG(); return wg ? wg.getTrailIds() : []; },
  get authScope(){ return AUTH_SCOPE; },
  get canWrite(){ return canWrite(); },
  get canIngest(){ return canIngest(); },
  get statusBanner(){ return ClaireStatusBanner; },
  get activeBannerStatus(){ return ClaireStatusBanner.getStatus(); },
  positions(ids){ const wg = WG(); const eng = wg && wg.getEngine(); return eng ? eng.getPositions(ids) : {}; },
  get elevationMode(){ const wg = WG(); return wg ? wg.getElevationMode() : layerMode25D; },
  get showInferredEdges(){ return showInferredEdges; },
  get inferredOriginFilter(){ return inferredOriginFilter; },
  get selectedEdges(){ return [...selectedEdgeIds]; },
  get tilt(){ const wg = WG(); const eng = wg && wg.getEngine(); return eng ? eng.tilt : 0; },
  get layerStack(){ const wg = WG(); return wg ? wg.getLayerStack() : []; },
  get bridges(){ const wg = WG(); return wg ? wg.getBridges() : []; },
  get scale(){ const wg = WG(); const eng = wg && wg.getEngine(); return eng ? eng.getScale() : null; },
  get graphRenderer(){ const wg = WG(); const eng = wg && wg.getEngine(); return eng ? eng.rendererInfo : null; },
  get viewpos(){ const wg = WG(); const eng = wg && wg.getEngine(); return eng ? eng.getViewPosition() : null; },
  get activePane(){ return activePane; },
  get detailOpen(){ return detailOpen || drawerOpen; },
  get drawerOpen(){ return drawerOpen; },
  get toolsOpen(){ return drawerOpen || detailOpen; },
  get readerOpen(){ return document.getElementById('reader').classList.contains('open'); },
  get docSearchActive(){ return docSearchActive; },
  get stabilized(){ const wg = WG(); return wg ? wg.isStabilized() : false; },
  get graphSuspended(){ return graphSuspended; },
  get graphInitialized(){ return graphInitialized; },
  get trackingIngest(){ return trackingIngest; },
  get isFastPolling(){ return isFastPolling; },
  pollForUpdates: pollForUpdates,
  get contextOpen(){ return isContextOpen(); },
  get hasContext(){ return hasContext(); },
  get listMode(){ return listMode(); },
  get centerView(){ return centerView; },
  get allDocs(){ return allDocs; },
  openContextPanel: openContextPanel,
  docWithMostNodes: docWithMostNodes,
  getRecentDocId: getRecentDocId,
  get lastSelectedDocId(){ return lastSelectedDocId; },
  get sourceBaseUrl(){ return (window.__CLAIRE_CONFIG && window.__CLAIRE_CONFIG.sourceBaseUrl) || ''; },
  get githubRepository(){ return (window.__CLAIRE_CONFIG && window.__CLAIRE_CONFIG.githubRepository) || ''; },
  get activeThemeId(){ return activeThemeId; },
  get availableThemes(){ return availableThemes; },
  get kbMode(){ return (window.__CLAIRE_CONFIG && window.__CLAIRE_CONFIG.kbMode) || ''; },
  switchKnowledgeBase: switchKnowledgeBase,
  get activeJobs(){ return activeJobs; },
  get selectedJobId(){ return selectedJobId; },
  get cockpitState(){ return cockpitState; },
  get curMinDeg(){ return curMinDeg; },
  enterHome: enterHome,
  resetWorkspaceState: resetWorkspaceState,
  resolveHomeView: resolveHomeView,
  findActiveJobForDoc: findActiveJobForDoc,
  openCockpitForDoc: openCockpitForDoc,
  disposeCockpitView: disposeCockpitView,
  initIngestCockpitView: initIngestCockpitView,
  appendCockpitEvent: appendCockpitEvent,
  appendCockpitDecision: appendCockpitDecision,
  renderCockpitStagedState: renderCockpitStagedState,
};

// ============================================================================
// --- Volatile Factual Ingest Cockpit (incomplete-document-only) ---
// ============================================================================

const STAGES = ['fetch', 'extract', 'resolve', 'detail', 'done'];
const STAGE_LABELS = {
  init: tr("ws.cockpit.st_prepare"),
  work: tr("ws.cockpit.st_prepare"),
  fetch: tr("ws.cockpit.st_fetch"),
  extract: tr("ws.cockpit.st_extract"),
  resolve: tr("ws.cockpit.st_resolve"),
  detail: tr("ws.cockpit.st_detail"),
  done: tr("ws.cockpit.st_done"),
  error: tr("ws.cockpit.st_error")
};
const STAGE_FULL_TITLES = {
  init: tr("ws.cockpit.stage1"),
  work: tr("ws.cockpit.stage1"),
  fetch: tr("ws.cockpit.stage1"),
  extract: tr("ws.cockpit.stage2"),
  resolve: tr("ws.cockpit.stage3"),
  detail: tr("ws.cockpit.stage4"),
  done: tr("ws.cockpit.stage5"),
  error: tr("ws.cockpit.stage_error")
};
const STAGE_DESCS = {
  fetch: tr("ws.cockpit.sub1"),
  extract: tr("ws.cockpit.sub2"),
  resolve: tr("ws.cockpit.sub3"),
  detail: tr("ws.cockpit.sub4"),
  done: tr("ws.cockpit.sub5")
};
const KIND_LABELS = {
  ingest: tr("ws.ingest.title_short"),
  reingest: tr("ws.menu.reingest"),
  regenerate: tr("ws.menu.regen"),
  worldview_judgement: tr("worldview.judge.job_kind")
};
const COCKPIT_MAX_EVENTS = 16;

let cockpitState = null;

function createEmptyCockpitCounts(){
  return { entities_created: 0, entities_linked: 0, relations_added: 0, cross_linked: 0 };
}

function normalizeCockpitStage(raw){
  const s = String(raw || '').toLowerCase();
  if(s === 'fetch' || s === 'extract' || s === 'resolve' || s === 'detail' || s === 'done' || s === 'error') return s;
  return 'fetch';
}

function extractActiveJobs(d){
  if(!d) return [];
  if(Array.isArray(d.active_jobs) && d.active_jobs.length > 0){
    return d.active_jobs.filter(j => j && (j.active || (j.completed_at && (Date.now()/1000 - j.completed_at < 30))));
  }
  if(d.active_ingest && (d.active_ingest.active || (d.active_ingest.completed_at && (Date.now()/1000 - d.active_ingest.completed_at < 30)))){
    const copy = Object.assign({}, d.active_ingest);
    if(!copy.job_id) copy.job_id = 'default_active_ingest';
    return [copy];
  }
  if(d.ingesting){
    return [{
      job_id: 'default_ingest',
      active: true,
      kind: 'ingest',
      kb_id: (typeof activeThemeId !== 'undefined' ? activeThemeId : 0),
      title: tr("ws.cockpit.ingest_running"),
      stage: 'extract',
      msg: tr("ws.cockpit.analysis_preparing")
    }];
  }
  return [];
}

function findActiveJobForDoc(docId){
  if(!docId || !Array.isArray(activeJobs)) return null;
  const target = String(docId);
  return activeJobs.find(j => {
    if(!j || !j.active) return false;
    if(j.doc_id && String(j.doc_id) === target) return true;
    if(j.document_id && String(j.document_id) === target) return true;
    if(j.result && j.result.document_id && String(j.result.document_id) === target) return true;
    return false;
  }) || null;
}

function formatCockpitElapsed(startedAt){
  if(!startedAt) return tr("ws.cockpit.elapsed_zero");
  const elapsedSec = Math.max(0, Math.floor((Date.now() / 1000) - startedAt));
  const mm = String(Math.floor(elapsedSec / 60)).padStart(2, '0');
  const ss = String(elapsedSec % 60).padStart(2, '0');
  return tr('ws.cockpit.elapsed', { time: mm + ':' + ss });
}

function buildDesktopStepperHtml(state){
  const stages = (state && Array.isArray(state.stages) && state.stages.length > 0) ? state.stages : STAGES;
  const curStage = normalizeCockpitStage(state && state.stage);
  const curIdx = stages.indexOf(curStage);
  const isStaged = state && state.mode === 'staged';
  const isDone = curStage === 'done';
  const isError = curStage === 'error';

  return stages.map((stg, i) => {
    let cls = 'pending';
    let icon = '○';
    if(isStaged && i === 0){
      cls = 'staged';
      icon = '◷';
    } else if(isDone || (curIdx !== -1 && i < curIdx)){
      cls = 'completed';
      icon = '✓';
    } else if(i === curIdx){
      cls = isError ? 'error' : 'current';
      icon = isError ? '✕' : '◐';
    }
    const title = STAGE_FULL_TITLES[stg] || ((i + 1) + '. ' + (STAGE_LABELS[stg] || stg));
    const desc = STAGE_DESCS[stg] || '';
    return '<div class="cockpit-step-card stepper-step ' + cls + '" data-stage="' + esc(stg) + '">'
      + '<div class="cockpit-step-top">'
      + '  <span class="step-label">' + esc(title) + '</span>'
      + '  <span class="step-dot" aria-hidden="true">' + icon + '</span>'
      + '</div>'
      + '<div class="cockpit-step-desc">' + esc(desc) + '</div>'
      + '</div>';
  }).join('');
}

function getDecisionMeta(decision){
  const code = String(decision || '').toUpperCase();
  if(code === 'MERGE') return { cls: 'is-merge', label: tr("ws.cockpit.decision_merge") };
  if(code === 'CREATE_NEW') return { cls: 'is-new', label: tr("ws.cockpit.decision_new") };
  if(code === 'CROSS_LINK') return { cls: 'is-cross_link', label: tr("ws.cockpit.decision_cross_link") };
  return { cls: 'is-reject', label: tr("ws.cockpit.decision_reject") };
}

function buildCountPillsHtml(counts){
  if(!counts) return '';
  const pills = [];
  if(counts.entities_created > 0){
    pills.push('<span class="cockpit-metric-pill">' + esc(tr('ws.cockpit.count_created', { count: counts.entities_created })) + '</span>');
  }
  if(counts.entities_linked > 0){
    pills.push('<span class="cockpit-metric-pill">' + esc(tr('ws.cockpit.count_linked', { count: counts.entities_linked })) + '</span>');
  }
  if(counts.cross_linked > 0){
    pills.push('<span class="cockpit-metric-pill">' + esc(tr('ws.cockpit.count_cross_linked', { count: counts.cross_linked })) + '</span>');
  }
  if(counts.relations_added > 0){
    pills.push('<span class="cockpit-metric-pill">' + esc(tr('ws.cockpit.count_relations', { count: counts.relations_added })) + '</span>');
  }
  return pills.join('');
}

function renderCockpitActivityLog(state){
  const stagedNotice = document.getElementById('cockpit-staged-notice');
  const logEl = document.getElementById('cockpit-activity-log');
  if(!logEl) return;
  const isStaged = !!(state && state.mode === 'staged');
  if(stagedNotice){
    stagedNotice.hidden = !isStaged;
  }
  logEl.hidden = isStaged;
  if(isStaged){
    logEl.replaceChildren();
    return;
  }
  const events = (state && Array.isArray(state.events)) ? state.events : [];
  if(!events.length){
    logEl.innerHTML = '<li class="cockpit-activity-item is-empty">' + esc(tr("ws.cockpit.activity_empty")) + '</li>';
    return;
  }
  logEl.innerHTML = events.map((ev, idx) => {
    const isLatest = idx === events.length - 1;
    const stageLbl = STAGE_LABELS[ev.stage] || ev.stage || tr("ws.cockpit.st_prepare");
    return '<li class="cockpit-activity-item' + (isLatest ? ' is-latest' : '') + '">'
      + '<span class="cockpit-activity-stage">' + esc(stageLbl) + '</span>'
      + '<span class="cockpit-activity-msg">' + esc(ev.msg || '') + '</span>'
      + '</li>';
  }).join('');
}

function renderCockpitResolutionPanel(state){
  const panelEl = document.getElementById('cockpit-resolution-panel');
  const listEl = document.getElementById('cockpit-resolution-list');
  const countsEl = document.getElementById('cockpit-resolution-counts');
  if(!panelEl || !listEl) return;
  const decisions = (state && Array.isArray(state.decisions)) ? state.decisions : [];
  if(!decisions.length){
    panelEl.hidden = true;
    listEl.replaceChildren();
    if(countsEl) countsEl.replaceChildren();
    return;
  }
  panelEl.hidden = false;
  if(countsEl){
    countsEl.innerHTML = buildCountPillsHtml(state.counts);
  }
  listEl.innerHTML = decisions.map(dec => {
    const meta = getDecisionMeta(dec.decision);
    const label = dec.candidate
      ? esc(dec.entity) + ' → ' + esc(dec.candidate)
      : esc(dec.entity);
    const scoreHtml = (typeof dec.score === 'number' && !Number.isNaN(dec.score))
      ? '<span class="cockpit-decision-score">' + dec.score.toFixed(2) + '</span>'
      : '';
    return '<li class="cockpit-resolution-row">'
      + '<span class="cockpit-decision-badge ' + meta.cls + '">' + esc(meta.label) + '</span>'
      + '<span class="cockpit-decision-text">' + label + '</span>'
      + scoreHtml
      + '</li>';
  }).join('');
}

function renderCockpitState(){
  const state = cockpitState;
  if(!state) return;
  const isStaged = state.mode === 'staged';
  const isError = state.mode === 'error' || state.stage === 'error';
  const isDone = state.stage === 'done';
  const kindTxt = KIND_LABELS[state.kind] || tr("ws.ingest.title_short");
  const themeTxt = state.themeLabel || tr("ws.bar.kb_default");
  const stages = (Array.isArray(state.stages) && state.stages.length > 0) ? state.stages : STAGES;
  const curStage = normalizeCockpitStage(state.stage);
  const curIdx = Math.max(0, stages.indexOf(curStage));
  const stepNum = Math.min(stages.length, curIdx + 1);
  const counterTxt = isStaged ? '—' : tr('ws.cockpit.stage_counter', { n: stepNum, total: stages.length });

  const statusBadge = document.getElementById('cockpit-status-badge');
  const statusText = document.getElementById('cockpit-status-text');
  if(statusBadge && statusText){
    statusBadge.className = 'cockpit-status-badge' + (isError ? ' error' : (isStaged ? ' staged' : (isDone ? ' done' : '')));
    statusText.textContent = isError
      ? tr("ws.cockpit.status_error")
      : (isStaged ? tr("ws.cockpit.staged_badge") : (isDone ? tr("ws.cockpit.done") : tr("ws.cockpit.in_progress")));
  }

  const themeBadge = document.getElementById('cockpit-theme-badge');
  if(themeBadge) themeBadge.textContent = themeTxt;

  const kindBadge = document.getElementById('cockpit-kind-badge');
  if(kindBadge) kindBadge.textContent = kindTxt + ' ' + tr("ws.cockpit.pipeline");

  const titleEl = document.getElementById('matrix-title');
  if(titleEl){
    titleEl.innerHTML = esc(tr("ws.cockpit.title")) + ' <small id="matrix-subtitle">' + esc(tr("ws.cockpit.subtitle")) + '</small>';
  }

  const docMetaEl = document.getElementById('matrix-target-doc');
  if(docMetaEl){
    docMetaEl.textContent = state.title
      ? tr('ws.cockpit.target_full', { title: state.title, theme: themeTxt, kind: kindTxt })
      : tr('ws.cockpit.target_pending');
  }

  const counterEl = document.getElementById('cockpit-stage-counter');
  if(counterEl){
    counterEl.textContent = counterTxt;
    counterEl.className = 'cockpit-stage-counter' + (isStaged ? ' staged' : (isDone ? ' done' : ''));
  }

  const elapsedEl = document.getElementById('cockpit-elapsed-time');
  if(elapsedEl){
    elapsedEl.textContent = isStaged ? tr("ws.cockpit.staged_badge") : formatCockpitElapsed(state.startedAt);
  }

  const stepperEl = document.getElementById('matrix-stepper');
  if(stepperEl) stepperEl.style.display = 'block';
  const desktopStepper = document.getElementById('cockpit-desktop-stepper');
  if(desktopStepper) desktopStepper.innerHTML = buildDesktopStepperHtml(state);

  const mobileStageEl = document.getElementById('cockpit-mobile-stage');
  if(mobileStageEl){
    const fullTitle = STAGE_FULL_TITLES[curStage] || (STAGE_LABELS[curStage] || curStage);
    mobileStageEl.textContent = isStaged
      ? tr("ws.cockpit.staged_badge")
      : (isDone ? tr('ws.cockpit.stage_done') : tr('ws.cockpit.stage_n', { n: stepNum, total: stages.length, title: fullTitle }));
  }
  const mobilePctEl = document.getElementById('cockpit-mobile-pct');
  if(mobilePctEl) mobilePctEl.textContent = counterTxt;
  const mobileFillEl = document.getElementById('cockpit-mobile-fill');
  if(mobileFillEl){
    const fillPct = isStaged ? 15 : Math.round((stepNum / stages.length) * 100);
    mobileFillEl.style.width = fillPct + '%';
  }

  const spin = document.getElementById('matrix-progress-spinner');
  if(spin){
    spin.style.display = (!isStaged && !isError && !isDone) ? 'inline-block' : 'none';
  }

  const engineEl = document.getElementById('cockpit-telemetry-engine');
  if(engineEl) engineEl.textContent = tr('ws.cockpit.kind_worker', { kind: kindTxt });

  const msgEl = document.getElementById('matrix-progress-msg');
  if(msgEl){
    msgEl.textContent = state.msg || (isStaged ? tr("ws.cockpit.staged_title") : tr("ws.cockpit.in_progress_short"));
  }

  const metricsEl = document.getElementById('cockpit-telemetry-metrics');
  if(metricsEl){
    const stageShort = isStaged ? tr("ws.cockpit.staged_badge") : (STAGE_LABELS[curStage] || curStage);
    metricsEl.innerHTML = '<span class="cockpit-metric-pill">' + esc(tr('ws.cockpit.stage')) + ' <strong>' + esc(stageShort) + '</strong></span>'
      + buildCountPillsHtml(state.counts);
  }

  renderCockpitActivityLog(state);
  renderCockpitResolutionPanel(state);

  const hintEl = document.getElementById('cockpit-autoclose-hint');
  if(hintEl) hintEl.hidden = isError;
}

function disposeCockpitView(){
  cockpitState = null;
  const logEl = document.getElementById('cockpit-activity-log');
  if(logEl){ logEl.hidden = false; logEl.replaceChildren(); }
  const stagedNotice = document.getElementById('cockpit-staged-notice');
  if(stagedNotice) stagedNotice.hidden = true;
  const resPanel = document.getElementById('cockpit-resolution-panel');
  if(resPanel) resPanel.hidden = true;
  const resList = document.getElementById('cockpit-resolution-list');
  if(resList) resList.replaceChildren();
  const resCounts = document.getElementById('cockpit-resolution-counts');
  if(resCounts) resCounts.replaceChildren();
  const metricsEl = document.getElementById('cockpit-telemetry-metrics');
  if(metricsEl) metricsEl.replaceChildren();
  const msgEl = document.getElementById('matrix-progress-msg');
  if(msgEl) msgEl.textContent = '';
  const spin = document.getElementById('matrix-progress-spinner');
  if(spin) spin.style.display = 'none';
  if(!(typeof activeIngest !== 'undefined' && activeIngest && activeIngest.running)){
    stopFastIngestPolling();
  }
}

function initIngestCockpitView(payload, themeLabel, kind){
  const cleanPayload = (payload || '').replace(/\s+/g, ' ').trim();
  const shortDesc = cleanPayload.length > 80 ? cleanPayload.slice(0, 80) + '…' : cleanPayload;
  cockpitState = {
    mode: 'stream',
    jobId: null,
    docId: null,
    title: shortDesc || tr("ws.cockpit.collect_target"),
    kind: kind || 'ingest',
    themeLabel: themeLabel || tr("ws.bar.kb_default"),
    stage: 'fetch',
    stages: STAGES.slice(),
    msg: tr("ws.cockpit.analysis_preparing"),
    startedAt: Date.now() / 1000,
    events: [],
    decisions: [],
    counts: createEmptyCockpitCounts()
  };
  renderCockpitState();
}

function appendCockpitEvent(stage, msg, ts){
  if(!cockpitState) return;
  const cleanMsg = String(msg || '').trim();
  if(!cleanMsg) return;
  const rawStage = String(stage || '').toLowerCase();
  if(rawStage === 'fetch' || rawStage === 'extract' || rawStage === 'resolve' || rawStage === 'detail' || rawStage === 'done' || rawStage === 'error'){
    cockpitState.stage = rawStage;
  }
  cockpitState.msg = cleanMsg;
  const prev = cockpitState.events[cockpitState.events.length - 1];
  if(!prev || prev.stage !== (rawStage || cockpitState.stage) || prev.msg !== cleanMsg){
    cockpitState.events.push({
      ts: (typeof ts === 'number' ? ts : Date.now() / 1000),
      stage: rawStage || cockpitState.stage,
      msg: cleanMsg
    });
    if(cockpitState.events.length > COCKPIT_MAX_EVENTS){
      cockpitState.events = cockpitState.events.slice(-COCKPIT_MAX_EVENTS);
    }
  }
  renderCockpitState();
}

function appendCockpitDecision(ev){
  if(!cockpitState || !ev) return;
  const code = String(ev.decision || '').toUpperCase();
  const scoreVal = (ev.score !== null && ev.score !== undefined && !Number.isNaN(Number(ev.score))) ? Number(ev.score) : null;
  cockpitState.decisions.push({
    ts: (typeof ev.ts === 'number' ? ev.ts : Date.now() / 1000),
    entity: String(ev.entity || ''),
    decision: code,
    candidate: ev.candidate ? String(ev.candidate) : null,
    score: scoreVal,
    reason: ev.reason ? String(ev.reason) : ''
  });
  if(code === 'CREATE_NEW') cockpitState.counts.entities_created += 1;
  else if(code === 'MERGE') cockpitState.counts.entities_linked += 1;
  else if(code === 'CROSS_LINK') cockpitState.counts.cross_linked += 1;
  if(cockpitState.stage === 'fetch' || cockpitState.stage === 'extract'){
    cockpitState.stage = 'resolve';
  }
  renderCockpitState();
}

function syncCockpitFromJob(job){
  if(!job) return;
  if(!cockpitState){
    cockpitState = {
      mode: 'active',
      jobId: job.job_id || null,
      docId: job.doc_id || job.document_id || (job.result && job.result.document_id) || null,
      title: job.title || '',
      kind: job.kind || 'ingest',
      themeLabel: job.theme_label || tr("ws.bar.kb_default"),
      stage: normalizeCockpitStage(job.stage),
      stages: (Array.isArray(job.stages) && job.stages.length > 0) ? job.stages : STAGES.slice(),
      msg: job.msg || tr("ws.cockpit.analysis_preparing"),
      startedAt: job.started_at || Date.now() / 1000,
      events: [],
      decisions: [],
      counts: createEmptyCockpitCounts()
    };
  } else {
    cockpitState.mode = 'active';
    if(job.job_id) cockpitState.jobId = job.job_id;
    const jDocId = job.doc_id || job.document_id || (job.result && job.result.document_id) || null;
    if(jDocId) cockpitState.docId = jDocId;
    if(job.title) cockpitState.title = job.title;
    if(job.kind) cockpitState.kind = job.kind;
    if(job.theme_label) cockpitState.themeLabel = job.theme_label;
    if(job.stage) cockpitState.stage = normalizeCockpitStage(job.stage);
    if(Array.isArray(job.stages) && job.stages.length > 0) cockpitState.stages = job.stages;
    if(job.msg) cockpitState.msg = job.msg;
    if(job.started_at) cockpitState.startedAt = job.started_at;
  }

  if(Array.isArray(job.events)){
    const progEvents = [];
    const decEvents = [];
    job.events.forEach(ev => {
      if(!ev) return;
      if(ev.stage === 'decision'){
        decEvents.push({
          ts: ev.ts,
          entity: String(ev.entity || ''),
          decision: String(ev.decision || '').toUpperCase(),
          candidate: ev.candidate ? String(ev.candidate) : null,
          score: (ev.score !== null && ev.score !== undefined && !Number.isNaN(Number(ev.score))) ? Number(ev.score) : null,
          reason: ev.reason ? String(ev.reason) : ''
        });
      } else if(ev.msg){
        progEvents.push({ ts: ev.ts, stage: String(ev.stage || cockpitState.stage), msg: String(ev.msg) });
      }
    });
    cockpitState.events = progEvents.slice(-COCKPIT_MAX_EVENTS);
    cockpitState.decisions = decEvents;
  }

  const nextCounts = createEmptyCockpitCounts();
  if(job.counts && typeof job.counts === 'object'){
    nextCounts.entities_created = Number(job.counts.entities_created) || 0;
    nextCounts.entities_linked = Number(job.counts.entities_linked) || 0;
    nextCounts.relations_added = Number(job.counts.relations_added) || 0;
  } else {
    cockpitState.decisions.forEach(d => {
      if(d.decision === 'CREATE_NEW') nextCounts.entities_created += 1;
      else if(d.decision === 'MERGE') nextCounts.entities_linked += 1;
    });
  }
  nextCounts.cross_linked = cockpitState.decisions.filter(d => d.decision === 'CROSS_LINK').length;
  cockpitState.counts = nextCounts;

  renderCockpitState();
}

function renderCockpitStagedState(result){
  const docId = (result && result.document_id) || (cockpitState && cockpitState.docId) || null;
  const title = (result && result.title) || (cockpitState && cockpitState.title) || docId || '';
  cockpitState = {
    mode: 'staged',
    jobId: null,
    docId: docId,
    title: title,
    kind: (cockpitState && cockpitState.kind) || 'ingest',
    themeLabel: (cockpitState && cockpitState.themeLabel) || tr("ws.bar.kb_default"),
    stage: 'fetch',
    stages: STAGES.slice(),
    msg: tr("ws.cockpit.staged_title"),
    startedAt: null,
    events: [],
    decisions: [],
    counts: createEmptyCockpitCounts()
  };
  renderCockpitState();
  startFastIngestPolling();
}

function openCockpitForDoc(docId, docData, matchedJob){
  suspendGraphForIngest();
  if(typeof setCenterView === 'function'){
    setCenterView('matrix', { pushHistory: false });
  }
  if(matchedJob && matchedJob.active){
    cockpitState = null;
    syncCockpitFromJob(matchedJob);
    if(docId && cockpitState && !cockpitState.docId) cockpitState.docId = docId;
  } else {
    cockpitState = {
      mode: 'staged',
      jobId: null,
      docId: docId || null,
      title: (docData && docData.title) || docId || '',
      kind: 'ingest',
      themeLabel: tr("ws.bar.kb_default"),
      stage: 'fetch',
      stages: STAGES.slice(),
      msg: tr("ws.cockpit.staged_title"),
      startedAt: null,
      events: [],
      decisions: [],
      counts: createEmptyCockpitCounts()
    };
    renderCockpitState();
  }
  startFastIngestPolling();
}

function autoCompleteCockpitToDoc(docId){
  disposeCockpitView();
  lastGraphRefreshAt = 0;
  lastDocPanelGraphRefreshId = null;
  resumeGraphAfterIngest();
  if(typeof refreshGraph === 'function'){
    refreshGraph({ force: true });
  }
  if(docId){
    if(typeof selectDoc === 'function'){
      selectDoc(docId);
    } else if(typeof openReader === 'function'){
      openReader(docId);
    }
  } else if(typeof setCenterView === 'function'){
    setCenterView('home');
  }
}

function exitCockpitOnError(errText){
  const failedDocId = cockpitState && cockpitState.docId;
  disposeCockpitView();
  resumeGraphAfterIngest();
  if(centerView === 'matrix' && typeof setCenterView === 'function'){
    setCenterView((activeDoc && activeDoc !== failedDocId) ? 'documents' : 'home');
  }
  if(errText && typeof ClaireStatusBanner !== 'undefined' && ClaireStatusBanner && ClaireStatusBanner.show){
    ClaireStatusBanner.show('custom_notice', { message: errText }, {
      level: 'error',
      icon: 'block',
      title: tr("ws.cockpit.status_error")
    });
  }
}

// Global Exports
window.suspendGraphForIngest = suspendGraphForIngest;
window.resumeGraphAfterIngest = resumeGraphAfterIngest;
window.initIngestCockpitView = initIngestCockpitView;
window.disposeCockpitView = disposeCockpitView;
window.openCockpitForDoc = openCockpitForDoc;
window.findActiveJobForDoc = findActiveJobForDoc;
window.appendCockpitEvent = appendCockpitEvent;
window.appendCockpitDecision = appendCockpitDecision;
window.renderCockpitStagedState = renderCockpitStagedState;
window.autoCompleteCockpitToDoc = autoCompleteCockpitToDoc;
window.openDocDrawer = openDocDrawer;
window.closeDocDrawer = closeDocDrawer;
window.toggleDocDrawer = toggleDocDrawer;
window.closeAllDrawers = closeAllDrawers;
window.openRegen = openRegen;
window.runRegen = runRegen;
window.enterHome = enterHome;
window.resetHome = resetHome;
window.resetWorkspaceState = resetWorkspaceState;
window.resolveHomeView = resolveHomeView;
window.extractActiveJobs = extractActiveJobs;
window.filterDocsByMissingDetail = filterDocsByMissingDetail;
window.filterDocsByFormatMismatch = filterDocsByFormatMismatch;
window.shouldDefaultToDocuments = shouldDefaultToDocuments;
window.isPwaOrMobileLaunch = isPwaOrMobileLaunch;
window.switchView = typeof switchView === 'function' ? switchView : setCenterView;

document.addEventListener('visibilitychange', () => {
  if(document.visibilityState === 'visible'){
    pollForUpdates();
  }
});

// Open command palette from the hamburger menu (HW-7).
function openCommandPaletteFromMenu(){
  if(window.ClaireAppBar) window.ClaireAppBar.closePopovers();
  if(window.ClaireCommandPalette) window.ClaireCommandPalette.open();
}
window.openCommandPaletteFromMenu = openCommandPaletteFromMenu;

if(window.ClaireIngestDialogs){
  window.ClaireIngestDialogs.init({
    openIngest: openIngest,
    submitIngest: runIngest,
    openReingest: openReingest,
    submitReingest: runReingest,
    openRegen: openRegen,
    submitRegen: runRegen
  });
}

if(window.ClaireCommandPalette){
  window.ClaireCommandPalette.init({
    dialogId: 'cmdpalette',
    getCommands: () => {
      const cmds = [
        {id: 'home', icon: '⌂', iconName: 'home', label: tr('nav.palette.cmd_home'), keywords: 'home overview', run: () => enterHome({reason: 'nav'})},
        {id: 'graph', icon: '›', iconName: 'graph', label: tr('nav.palette.cmd_graph'), keywords: 'graph map', run: () => setCenterView('entities')},
        {id: 'light', icon: '›', iconName: 'sun', label: tr('nav.palette.cmd_theme_light'), keywords: 'light theme', run: () => { if(curColorScheme() !== 'light') toggleColorScheme(); }},
        {id: 'dark', icon: '›', iconName: 'moon', label: tr('nav.palette.cmd_theme_dark'), keywords: 'dark theme', run: () => { if(curColorScheme() !== 'dark') toggleColorScheme(); }}
      ];
      if(canDirectIngest() || canOneStopSharedIngest()){
        const apiAvail = hasApiProvider();
        cmds.splice(2, 0, {
          id: 'ingest',
          icon: '+',
          iconName: 'plus',
          label: tr('nav.palette.cmd_ingest'),
          meta: apiAvail ? '' : tr('nav.ingest_disabled_short'),
          title: apiAvail ? '' : tr('nav.ingest_disabled_no_api'),
          disabled: !apiAvail,
          keywords: 'ingest add url text',
          run: () => openIngest()
        });
      }
      if(canRemove()){
        cmds.push({id: 'purge', icon: '!', iconName: isSharedWorkspace() ? 'trash' : 'flame', label: tr(isSharedWorkspace() ? 'ws.kb.remove_contrib' : 'ws.purge.title'), keywords: 'purge delete remove contribution 소각 삭제 제거', run: () => openPurge()});
      }
      if(window.ClaireUserHome && typeof window.ClaireUserHome.getPaletteCommands === 'function'){
        const homeCmds = window.ClaireUserHome.getPaletteCommands();
        if(Array.isArray(homeCmds) && homeCmds.length) cmds.push(...homeCmds);
      }
      return cmds;
    },
    onLookupResult: (target, data) => {
      if(window.ClaireUserHome && typeof window.ClaireUserHome.openLookupResult === 'function'){
        if(centerView !== 'home') enterHome({reason: 'nav'});
        const handled = window.ClaireUserHome.openLookupResult(target, data);
        if(handled) return;
      }
      window.location.assign('/syndication?stage=collect&lookup=' + encodeURIComponent(target));
    },
    getQueryActions: q => [{id: 'fulltext', icon: '›', iconName: 'search', label: tr('nav.palette.cmd_fulltext', {query: q}), run: () => runFullTextSearch(q)}],
    getListFilter: () => {
      const qEl = document.getElementById('q');
      return (qEl && listMode() === 'docs') ? String(qEl.value || '').trim() : '';
    },
    getCachedDocuments: query => {
      const q = String(query || '').trim().toLowerCase();
      const src = Array.isArray(allDocs) ? allDocs : [];
      if(!q) return src.slice(0, 10);
      return src.filter(d => String((d && (d.title || d.id)) || '').toLowerCase().includes(q)).slice(0, 10);
    },
    fetchDocuments: async query => {
      const sp = new URLSearchParams({limit: '10', hidden: '0'});
      const q = String(query || '').trim();
      const kw = q.toLowerCase();
      if(kw === 'is:missing-detail' || kw === 'missing:detail') sp.set('detail', 'missing');
      else if(kw === 'is:mismatched' || kw === 'format:mismatch') sp.set('detail', 'mismatched');
      else if(q) sp.set('q', q);
      const data = await fetchDocuments(sp);
      return (data && data.documents) || [];
    },
    getEntities: () => {
      const wg = WG();
      return wg ? wg.getPrimaryNodes() : [];
    },
    onSelectDocument: d => {
      if(!d || !d.id) return;
      openReader(d.id);
      setCenterView('documents');
    },
    onSelectEntity: n => {
      if(!n || !n.id) return;
      loadNode(n.id);
    }
  });
}

// --- 2.5D Elevation Layer Mode & Cross-Layer Workspace UX ---
function ensure25DStyles(){
  if(document.getElementById('claire-25d-styles')) return;
  const st = document.createElement('style');
  st.id = 'claire-25d-styles';
  st.textContent = [
    '#layer25d-btn{display:inline-flex;align-items:center;justify-content:center;padding:0;}',
    '#layer25d-btn[aria-pressed="true"]{background:var(--accent);color:#fff;border-color:var(--accent);opacity:1;}',
    '#layer25d-btn .lineicon{width:16px;height:16px;}',
    '#layerstack{position:absolute;left:14px;top:10px;z-index:5;width:min(268px,calc(100vw - 110px));background:var(--card-bg);border:1px solid var(--border);border-radius:8px;padding:8px 10px;box-shadow:0 4px 16px var(--shadow);font-size:12px;color:var(--fg);}',
    '#layerstack[hidden]{display:none!important;}',
    '.layerstack-head{display:flex;align-items:center;justify-content:space-between;gap:6px;margin-bottom:6px;padding-bottom:5px;border-bottom:1px solid var(--border);}',
    '.layerstack-title{font-weight:700;font-size:12px;display:inline-flex;align-items:center;gap:5px;}',
    '.layerstack-hint{font-size:10.5px;color:var(--muted);}',
    '.layerstack-list{display:flex;flex-direction:column;gap:5px;}',
    '.layerstack-row{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:3px 4px;border-radius:6px;border:1px solid transparent;}',
    '.layerstack-row.focused{background:var(--active);border-color:var(--accent);}',
    '.layerstack-focus-btn{flex:1;min-width:0;display:flex;align-items:center;gap:6px;background:none;border:0;padding:0;color:inherit;text-align:left;cursor:pointer;font-size:12px;}',
    '.layerstack-z{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:10.5px;font-weight:700;padding:1px 5px;border-radius:4px;background:var(--chip-bg);color:var(--sec-fg);flex:none;}',
    '.layerstack-wv{font-size:10px;font-weight:600;padding:1px 5px;border-radius:999px;flex:none;}',
    '.layerstack-wv.real{background:var(--active);color:var(--accent);}',
    '.layerstack-wv.fictional{background:var(--fic-bg);color:var(--fic);}',
    '.layerstack-label{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;}',
    '#layerstack input[type="checkbox"][switch]{appearance:none;-webkit-appearance:none;position:relative;width:2rem;height:1.1rem;border-radius:999px;background:var(--border);border:1px solid var(--border);margin:0;cursor:pointer;flex-shrink:0;transition:background-color 0.16s ease,border-color 0.16s ease;}',
    '#layerstack input[type="checkbox"][switch]::before{content:"";position:absolute;top:0.1rem;left:0.1rem;width:0.78rem;height:0.78rem;border-radius:50%;background:var(--bg);box-shadow:0 1px 2px rgba(0,0,0,0.22);transition:transform 0.16s ease;}',
    '#layerstack input[type="checkbox"][switch]:checked{background:var(--accent);border-color:var(--accent);}',
    '#layerstack input[type="checkbox"][switch]:checked::before{transform:translateX(0.9rem);}',
    '#layerstack input[type="checkbox"][switch]:disabled{opacity:0.6;cursor:default;}',
    '@media (prefers-reduced-motion: reduce){#layerstack input[type="checkbox"][switch],#layerstack input[type="checkbox"][switch]::before{transition:none;}}',
    '#panel .console-subcard.cross-layer-card{border:1px solid var(--border);border-radius:8px;padding:10px 12px;margin:8px 0;background:var(--card-bg);}',
    '#panel .cross-layer-head{display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;margin-bottom:6px;}',
    '#panel .cross-layer-title{font-weight:700;font-size:13px;display:inline-flex;align-items:center;gap:5px;margin:0;}',
    '#panel .cross-layer-pills{display:inline-flex;align-items:center;gap:4px;flex-wrap:wrap;}',
    '#panel .pref-pill{display:inline-flex;align-items:center;padding:1px 7px;border-radius:999px;font-size:10.5px;font-weight:600;border:1px solid var(--border);background:var(--chip-bg);color:var(--sec-fg);}',
    '#panel .pref-pill[data-wv="fictional"]{background:var(--fic-bg);color:var(--fic);border-color:var(--fic);}',
    '#panel .pref-pill[data-wv="real"]{background:var(--active);color:var(--accent);border-color:var(--accent);}',
    '#panel .console-kv{display:grid;grid-template-columns:auto 1fr;gap:4px 10px;margin:6px 0 10px;font-size:12px;}',
    '#panel .console-kv dt{color:var(--muted);font-weight:600;}',
    '#panel .console-kv dd{margin:0;min-width:0;overflow-wrap:anywhere;}',
    '#panel .pref-btn{display:inline-flex;align-items:center;justify-content:center;gap:5px;padding:6px 12px;border-radius:6px;border:1px solid var(--border);background:var(--sec-bg);color:var(--sec-fg);font-size:12px;font-weight:600;cursor:pointer;text-decoration:none;}',
    '#panel .pref-btn-accent{border-color:transparent;background:var(--accent);color:#fff;}',
    '#panel .pref-btn-accent:hover:not(:disabled){filter:brightness(1.06);}',
  ].join('\n');
  document.head.appendChild(st);
}

function ensureLayer25DControls(){
  ensure25DStyles();
  const zoomctl = document.getElementById('zoomctl');
  if(zoomctl && !document.getElementById('layer25d-btn')){
    const btn = document.createElement('button');
    btn.id = 'layer25d-btn';
    btn.type = 'button';
    btn.setAttribute('aria-pressed', layerMode25D ? 'true' : 'false');
    const lbl = tr('ws.graph.layers_25d_toggle');
    btn.title = lbl;
    btn.setAttribute('aria-label', lbl);
    const iconHtml = (window.ClaireIcons && window.ClaireIcons.svg('layers-25d')) || '';
    btn.innerHTML = iconHtml;
    btn.addEventListener('click', toggle25DMode);
    zoomctl.prepend(btn);
  }
  const gctxrow = document.getElementById('gctxrow');
  const netwrap = document.getElementById('netwrap');
  const stackHost = gctxrow || netwrap;
  if(stackHost && !document.getElementById('layerstack')){
    const stack = document.createElement('div');
    stack.id = 'layerstack';
    stack.hidden = !layerMode25D;
    stack.setAttribute('role', 'region');
    stack.setAttribute('aria-label', tr('ws.graph.layer_stack'));
    stackHost.appendChild(stack);
  }
}

function syncInferredFilterUI(){
  const toggle = document.getElementById('inferred-edges-toggle');
  if(toggle) toggle.checked = Boolean(showInferredEdges);
  const wsToggle = document.getElementById('entws-inferred-switch');
  if(wsToggle) wsToggle.checked = Boolean(showInferredEdges);
  document.querySelectorAll('#inferred-filter-bar [data-inferred-filter]').forEach(btn => {
    const mode = btn.getAttribute('data-inferred-filter') || 'all';
    const active = mode === inferredOriginFilter;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
  document.querySelectorAll('#entws-origin-chips [data-ws-origin]').forEach(btn => {
    const mode = btn.getAttribute('data-ws-origin') || 'all';
    const active = mode === inferredOriginFilter;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
}

function setShowInferredEdges(val){
  showInferredEdges = Boolean(val);
  syncInferredFilterUI();
  const wg = WG();
  if(wg) wg.setShowInferred(showInferredEdges);
}

function setInferredOriginFilter(mode){
  const allowed = ['all', 'asserted', 'symmetry', 'transitivity'];
  inferredOriginFilter = allowed.includes(mode) ? mode : 'all';
  syncInferredFilterUI();
  const wg = WG();
  if(wg) wg.setInferredOrigin(inferredOriginFilter);
}

function ensureInferredFilterBar(){
  if(document.getElementById('entws-filter-drawer')){
    syncInferredFilterUI();
    return;
  }
  const netwrap = document.getElementById('netwrap');
  if(!netwrap) return;
  if(document.getElementById('inferred-filter-bar')){
    syncInferredFilterUI();
    return;
  }
  const bar = document.createElement('div');
  bar.id = 'inferred-filter-bar';
  bar.className = 'inferred-filter-bar';
  bar.setAttribute('role', 'region');
  bar.setAttribute('aria-label', tr('ws.graph.inferred_toggle'));
  const modes = [
    ['all', 'ws.graph.inferred_filter_all'],
    ['asserted', 'ws.graph.inferred_filter_asserted'],
    ['symmetry', 'ws.graph.inferred_filter_symmetry'],
    ['transitivity', 'ws.graph.inferred_filter_transitivity'],
  ];
  const chipsHtml = modes.map(([mode, key]) => {
    const active = mode === inferredOriginFilter;
    return '<button type="button" class="inferred-chip' + (active ? ' active' : '') + '" data-inferred-filter="' + esc(mode) + '" aria-pressed="' + (active ? 'true' : 'false') + '">' + esc(tr(key)) + '</button>';
  }).join('');
  bar.innerHTML = '<label class="inferred-toggle-label" for="inferred-edges-toggle"><input type="checkbox" switch id="inferred-edges-toggle"' + (showInferredEdges ? ' checked' : '') + '/><span>' + esc(tr('ws.graph.inferred_toggle')) + '</span></label><div class="inferred-filter-chips" role="group" aria-label="' + esc(tr('ws.graph.inferred_toggle')) + '">' + chipsHtml + '</div>';
  const legendbar = document.getElementById('legendbar');
  if(legendbar && legendbar.parentNode === netwrap){
    legendbar.insertAdjacentElement('afterend', bar);
  } else {
    netwrap.prepend(bar);
  }
  const toggle = bar.querySelector('#inferred-edges-toggle');
  if(toggle){
    toggle.addEventListener('change', () => setShowInferredEdges(toggle.checked));
  }
  bar.querySelectorAll('[data-inferred-filter]').forEach(btn => {
    btn.addEventListener('click', () => setInferredOriginFilter(btn.getAttribute('data-inferred-filter') || 'all'));
  });
}

function canManageLayersShortcut(){
  if(isThemeWorkspace()) return false;
  if(isSharedWorkspace()){
    return !KB_ARCHIVED && (IS_ADMIN || canCurate() || KB_CAPS.has('settings') || KB_CAPS.has('review'));
  }
  return canWrite();
}

function layersManageHref(){
  if(isSharedWorkspace()){
    const kbNum = currentSharedKbNumber() || (typeof currentKbNumber === 'function' ? currentKbNumber() : '');
    return /^[1-9]\d*$/.test(String(kbNum || '')) ? rootUrl('syndication?stage=contribute&tab=kb_manage&kb=' + encodeURIComponent(kbNum) + '&subtab=layers') : '';
  }
  return rootUrl('settings/kb#layers');
}

function renderLayerStackLegend(){
  const stack = document.getElementById('layerstack');
  if(!stack) return;
  const wg = WG();
  const is25D = wg ? wg.getElevationMode() : layerMode25D;
  const curLens = wg ? wg.getState().lens : 'map';
  const show = Boolean(is25D && curLens === 'map' && !isThemeWorkspace());
  stack.hidden = !show;
  if(!show){
    stack.replaceChildren();
    return;
  }
  const stackData = wg ? wg.getLayerStack() : [];
  const visMap = wg ? wg.getLayerVisibility() : {};
  const focusZ = wg ? wg.getLayerFocusZ() : null;
  const layers = stackData.length ? stackData : [{ layerKey: 'z:0', z: 0, worldview: null, themeLabel: tr('ws.graph.primary_layer'), isPrimary: true }];
  let h = '<div class="layerstack-head"><span class="layerstack-title">' + ((window.ClaireIcons && window.ClaireIcons.svg('layers-25d')) || '') + '<span>' + esc(tr('ws.graph.layer_stack')) + '</span></span>';
  if(focusZ !== null){
    h += '<button type="button" class="reltog" onclick="setLayerFocus(null)">' + esc(tr('ws.graph.layer_all')) + '</button>';
  } else {
    h += '<span class="layerstack-hint">' + esc(tr('ws.graph.layer_focus_hint')) + '</span>';
  }
  h += '</div><div class="layerstack-list" role="list">';
  for(const L of layers){
    const zTag = L.z > 0 ? ('+' + L.z) : String(L.z);
    const wv = (L.worldview === 'fictional' || L.worldview === 'real') ? L.worldview : null;
    const wvTag = wv ? '<span class="layerstack-wv ' + wv + '">' + esc(tr(wv === 'fictional' ? 'ws.graph.worldview_fictional' : 'ws.graph.worldview_real')) + '</span>' : '';
    const focused = focusZ === L.z;
    const checked = L.isPrimary || visMap[L.layerKey] !== false;
    const hasThemeNum = !L.isPrimary && /^[1-9]\d*$/.test(String(L.themeNumber || ''));
    const hasKbNum = !L.isPrimary && /^[1-9]\d*$/.test(String(L.kbNumber || ''));
    h += '<div class="layerstack-row' + (focused ? ' focused' : '') + '" role="listitem">';
    if(L.isPrimary || (!hasThemeNum && !hasKbNum)){
      h += '<button type="button" class="layerstack-focus-btn" onclick="setLayerFocus(' + Number(L.z) + ')" aria-pressed="' + (focused ? 'true' : 'false') + '">';
      h += '<span class="layerstack-z">z=' + esc(zTag) + '</span>';
      h += wvTag;
      h += '<span class="layerstack-label">' + esc(L.themeLabel || '') + '</span>';
      h += '</button>';
    } else {
      h += '<div class="layerstack-row-main">';
      h += '<button type="button" class="layerstack-focus-pill" onclick="setLayerFocus(' + Number(L.z) + ')" aria-pressed="' + (focused ? 'true' : 'false') + '" title="' + esc(L.themeLabel || zTag) + '">';
      h += '<span class="layerstack-z">z=' + esc(zTag) + '</span>';
      h += wvTag;
      h += '</button>';
      h += '<div class="layerstack-links">';
      if(hasThemeNum){
        h += '<a class="layerstack-link" href="' + esc(rootUrl('themes/' + encodeURIComponent(L.themeNumber) + '/')) + '" target="_blank" rel="noopener noreferrer" title="' + esc(L.themeLabel || '') + '">' + esc(L.themeLabel || tr('ws.graph.cross_layer_theme')) + ' ↗</a>';
      } else {
        h += '<span class="layerstack-label">' + esc(L.themeLabel || '') + '</span>';
      }
      if(hasKbNum){
        const kbText = L.kbLabel || tr('ws.graph.cross_layer_kb');
        h += '<a class="layerstack-kb-link" href="' + esc(rootUrl('kb/' + encodeURIComponent(L.kbNumber) + '/')) + '" target="_blank" rel="noopener noreferrer" title="' + esc(kbText) + '">' + esc(kbText) + ' ↗</a>';
      }
      h += '</div>';
      h += '</div>';
    }
    h += '<input type="checkbox" switch data-layer-key="' + esc(L.layerKey) + '" aria-label="' + esc(tr('ws.graph.layer_toggle_aria', { label: L.themeLabel || zTag })) + '"' + (checked ? ' checked' : '') + (L.isPrimary ? ' disabled' : '') + '/>';
    h += '</div>';
  }
  h += '</div>';
  if(layers.length <= 1){
    h += '<p class="layerstack-hint" style="margin:6px 0 0">' + esc(tr('ws.graph.layer_stack_empty')) + '</p>';
  }
  if(canManageLayersShortcut()){
    const manageHref = layersManageHref();
    if(manageHref){
      h += '<div class="layerstack-foot"><a class="layerstack-manage-link" href="' + esc(manageHref) + '" target="_blank" rel="noopener noreferrer">' + esc(tr('ws.graph.layers_manage_link')) + '</a></div>';
    }
  }
  stack.innerHTML = h;
  stack.querySelectorAll('input[type="checkbox"][switch][data-layer-key]').forEach(sw => {
    sw.addEventListener('change', () => {
      const key = sw.getAttribute('data-layer-key');
      if(!key || key === 'z:0') return;
      if(wg) wg.setLayerVisibilityKey(key, sw.checked);
    });
  });
}

function setLayerFocus(z){
  const wg = WG();
  if(wg) wg.setLayerFocusZ(z);
  renderLayerStackLegend();
}

function cycleLayerFocus(dir){
  const wg = WG();
  if(wg) wg.cycleLayerFocusZ(dir);
  renderLayerStackLegend();
}

function toggle25DMode(){
  ensureLayer25DControls();
  const wg = WG();
  const next = !(wg ? wg.getElevationMode() : layerMode25D);
  layerMode25D = next;
  layerMode25DUserOverride = next;
  const btn = document.getElementById('layer25d-btn');
  if(btn) btn.setAttribute('aria-pressed', next ? 'true' : 'false');
  if(wg) wg.setElevationMode(next, true);
  renderLayerStackLegend();
  if(graphInitialized && next && (!wg || !wg.getBridges().length)){
    if(isThemeWorkspace()) reloadThemeData(false);
    else refreshGraph({ force: true });
  }
}

async function rejectCrossLayerBridge(bridgeId){
  if(!bridgeId || isThemeWorkspace()) return;
  const kbNum = typeof currentKbNumber === 'function' ? currentKbNumber() : '';
  const kbRef = kbNum || ((AUTH_SCOPE !== 'anonymous' && AUTH_SCOPE !== 'unknown') ? 'personal' : '');
  if(!kbRef) return;
  const url = rootUrl('api/v1/kbs/' + encodeURIComponent(kbRef) + '/bridges/' + encodeURIComponent(bridgeId) + '?reject=true');
  try{
    const res = await fetch(url, { method: 'DELETE', credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if(res.ok){
      if(window.ClaireUi && typeof window.ClaireUi.toast === 'function') window.ClaireUi.toast(tr('ws.graph.bridge_hidden_done'), 'ok');
      closeEdgeProofCard();
      refreshGraph({ force: true });
    }else if(window.ClaireUi && typeof window.ClaireUi.toast === 'function'){
      window.ClaireUi.toast(tr('ws.graph.bridge_hide_failed'), 'danger');
    }
  }catch(_){}
}
window.rejectCrossLayerBridge = rejectCrossLayerBridge;

function renderCrossLayerCardHtml(opts){
  const node = opts && opts.node;
  const bridge = (opts && opts.bridge) || (opts && Array.isArray(opts.bridges) && opts.bridges[0]) || null;
  const wv = (bridge && bridge.targetWorldview) || (node && node.worldview) || 'fictional';
  const wvLabel = tr(wv === 'fictional' ? 'ws.graph.worldview_fictional' : 'ws.graph.worldview_real');
  const title = (node && node.label) || (bridge && bridge.targetName) || tr('ws.graph.cross_layer_title');
  const themeLabel = (bridge && bridge.themeLabel) || (node && node.themeLabel) || '-';
  const kbNum = (bridge && bridge.kbNumber) || (node && node.kbNumber) || '';
  const themeNum = (bridge && bridge.themeNumber) || (node && node.themeNumber) || '';
  const targetZ = (bridge && bridge.targetZ != null) ? bridge.targetZ : (node && node.layerZ != null ? node.layerZ : -1);
  const summary = (bridge && bridge.summary) || (node && node.obs) || tr('ws.graph.cross_layer_no_summary');
  const kbBadge = kbNum ? ('#' + kbNum) : ((node && node.kbLabel) || '-');
  const originKey = (bridge && bridge.origin) ? ('ws.graph.bridge_origin.' + bridge.origin) : '';
  const originText = originKey && tr(originKey) !== originKey ? tr(originKey) : '';
  let h = '<section class="console-subcard cross-layer-card">';
  h += '<div class="cross-layer-head"><h3 class="cross-layer-title">' + ((window.ClaireIcons && window.ClaireIcons.svg('layers-25d')) || '') + '<span>' + esc(title) + '</span></h3>';
  h += '<span class="cross-layer-pills"><span class="pref-pill">' + esc(tr('ws.graph.cross_layer_readonly')) + '</span>' + (originText ? '<span class="pref-pill">' + esc(originText) + '</span>' : '') + '<span class="pref-pill" data-wv="' + esc(wv) + '">' + esc(wvLabel) + '</span></span></div>';
  h += '<dl class="console-kv">';
  h += '<dt>' + esc(tr('ws.graph.cross_layer_theme')) + '</dt><dd>' + esc(themeLabel) + '</dd>';
  h += '<dt>' + esc(tr('ws.graph.cross_layer_kb')) + '</dt><dd><span class="pref-pill">' + esc(kbBadge) + '</span></dd>';
  if(bridge && bridge.bridgeKind){
    h += '<dt>' + esc(tr('ws.graph.cross_layer_kind')) + '</dt><dd>' + esc(bridge.bridgeKind) + '</dd>';
  }
  h += '<dt>' + esc(tr('ws.graph.cross_layer_summary')) + '</dt><dd>' + esc(summary) + '</dd>';
  h += '</dl>';
  h += '<div class="console-actions"><button type="button" class="pref-btn pref-btn-accent" onclick="diveIntoLayer(' + jsArg(kbNum) + ',' + jsArg(themeNum) + ',' + Number(targetZ) + ')">' + ((window.ClaireIcons && window.ClaireIcons.svg('layers-25d')) || '') + '<span>' + esc(tr('ws.graph.dive_into_layer')) + '</span></button>';
  if(bridge && bridge.bridgeId && canManageLayersShortcut()){
    const hideKey = (bridge.origin === 'global_real_auto' || bridge.origin === 'theme_inherited') ? 'ws.graph.hide_auto_bridge' : 'ws.graph.reject_bridge';
    h += '<button type="button" class="pref-btn" onclick="rejectCrossLayerBridge(' + jsArg(bridge.bridgeId) + ')">' + esc(tr(hideKey)) + '</button>';
  }
  h += '</div></section>';
  return h;
}

function cardSlotForActiveView(){
  if(centerView === 'entities'){
    return document.getElementById('dock-card-slot');
  }
  return document.getElementById('panel');
}
function clearDockCardSlot(){
  const slot = document.getElementById('dock-card-slot');
  if(!slot) return;
  slot.replaceChildren();
  slot.hidden = true;
}

function openCrossLayerCard(opts){
  const slot = cardSlotForActiveView();
  if(!slot) return;
  currentNodeData = null;
  contextPinned = true;
  slot.innerHTML = renderCrossLayerCardHtml(opts);
  if(centerView === 'entities'){
    slot.hidden = false;
    openEntityDock();
  } else {
    openDetailPane();
  }
}

function resolveEdgeProofDocEntry(src){
  if(src && typeof src === 'object'){
    const docId = String(src.id || src.document_id || '');
    const cached = docId ? docById.get(docId) : null;
    const title = String(src.title || (cached && cached.title) || tr('home.recent.untitled'));
    const href = src.permalink_url || src.document_url || src.permalink || (src.address && src.address.path) || itemPermalinkPath('doc', docId) || '';
    return { id: docId, title, href };
  }
  const docId = String(src || '');
  const cached = docId ? docById.get(docId) : null;
  const title = (cached && cached.title) ? String(cached.title) : tr('home.recent.untitled');
  const href = (cached && cached.permalink) || (cached && cached.address && cached.address.path) || itemPermalinkPath('doc', docId) || '';
  return { id: docId, title, href };
}

function renderEdgeProofSourcesHtml(sources){
  const list = Array.isArray(sources) ? sources.filter(Boolean) : [];
  if(!list.length){
    return '<p class="hint" style="margin:2px 0 0">' + esc(tr('ws.graph.edge_proof_no_sources')) + '</p>';
  }
  return '<div class="edge-proof-sources" role="list">' + list.map(src => {
    const entry = resolveEdgeProofDocEntry(src);
    const openBtn = entry.id
      ? '<button type="button" class="edge-proof-doc-open" data-proof-doc="' + esc(entry.id) + '" onclick="openEdgeProofDoc(' + jsArg(entry.id) + ')" title="' + esc(entry.title) + '">' + esc(entry.title) + '</button>'
      : '<span class="edge-proof-doc-open">' + esc(entry.title) + '</span>';
    const newTabLink = entry.href
      ? '<a class="edge-proof-doc-newtab" href="' + esc(entry.href) + '" target="_blank" rel="noopener noreferrer" title="' + esc(entry.title) + '" aria-label="' + esc(entry.title) + '">↗</a>'
      : '';
    return '<div class="edge-proof-source-row" role="listitem">' + openBtn + newTabLink + '</div>';
  }).join('') + '</div>';
}

function renderEdgeProofCardHtml(edgeObj){
  const wg = WG();
  const srcNode = wg ? wg.getNodeById(edgeObj.from) : null;
  const tgtNode = wg ? wg.getNodeById(edgeObj.to) : null;
  const srcLabel = (srcNode && srcNode.label) || String(edgeObj.from || '');
  const tgtLabel = (tgtNode && tgtNode.label) || String(edgeObj.to || '');
  const srcColor = (srcNode && TYPE_COLORS[srcNode.group]) || '#8b949e';
  const tgtColor = (tgtNode && TYPE_COLORS[tgtNode.group]) || '#8b949e';
  const isInferred = Boolean(edgeObj.inferred);
  const originPill = isInferred
    ? '<span class="pref-pill pref-pill-inferred">' + esc(tr('ws.graph.edge_proof_inferred')) + '</span>'
    : '<span class="pref-pill pref-pill-asserted">' + esc(tr('ws.graph.edge_proof_asserted')) + '</span>';
  const conflictGroupId = edgeObj.contradictionGroupId || edgeObj.contradiction_group_id || '';
  const conflictPill = conflictGroupId
    ? '<span class="pref-pill pref-pill-contradiction" data-contradiction-group="' + esc(conflictGroupId) + '">⚠ ' + esc(tr('ws.graph.edge_proof_contradiction')) + '</span>'
    : '';
  let h = '<section class="console-subcard edge-proof-card" data-edge-id="' + esc(edgeObj.id || '') + '">';
  h += '<div class="edge-proof-head"><h3 class="edge-proof-title">' + ((window.ClaireIcons && window.ClaireIcons.svg('graph')) || '') + '<span>' + esc(tr('ws.graph.edge_proof_title')) + '</span></h3>';
  h += '<div class="edge-proof-head-actions">' + originPill + conflictPill + '<button type="button" class="edge-proof-close" onclick="closeEdgeProofCard()" aria-label="' + esc(tr('ws.graph.edge_proof_close')) + '" title="' + esc(tr('ws.graph.edge_proof_close')) + '">✕</button></div></div>';
  h += '<div class="edge-proof-triple">';
  h += '<button type="button" class="nodebtn edge-proof-node-btn" data-proof-node="' + esc(edgeObj.from) + '" onclick="focusNode(' + jsArg(edgeObj.from) + ')"><i style="background:' + esc(srcColor) + '"></i>' + esc(srcLabel) + '</button>';
  h += '<span class="edge-proof-arrow" aria-hidden="true">→</span>';
  h += '<span class="edge-proof-pred">' + esc(edgeObj.label || '') + '</span>';
  h += '<span class="edge-proof-arrow" aria-hidden="true">→</span>';
  h += '<button type="button" class="nodebtn edge-proof-node-btn" data-proof-node="' + esc(edgeObj.to) + '" onclick="focusNode(' + jsArg(edgeObj.to) + ')"><i style="background:' + esc(tgtColor) + '"></i>' + esc(tgtLabel) + '</button>';
  h += '</div>';
  h += '<dl class="console-kv">';
  if(isInferred){
    h += '<dt>' + esc(tr('ws.graph.edge_proof_rule')) + '</dt><dd><span class="pref-pill">' + esc(inferredRuleLabel(edgeObj.ruleId || edgeObj.rule_id)) + '</span></dd>';
  }
  const vfVal = edgeObj.validFrom || edgeObj.valid_from;
  const vtVal = edgeObj.validTo || edgeObj.valid_to;
  if(vfVal || vtVal){
    const vf = vfVal || '−∞';
    const vt = vtVal || '+∞';
    h += '<dt>' + esc(tr('ws.graph.edge_proof_temporal')) + '</dt><dd><code>[' + esc(vf) + ', ' + esc(vt) + ')</code></dd>';
  }
  h += '<dt>' + esc(tr('ws.graph.edge_proof_sources')) + '</dt><dd id="edge-proof-sources-slot">' + renderEdgeProofSourcesHtml(edgeObj.sources) + '</dd>';
  h += '</dl>';
  h += '</section>';
  return h;
}

function openEdgeProofCard(edgeObj){
  const slot = cardSlotForActiveView();
  if(!slot || !edgeObj) return;
  selectedNodeId = null;
  currentNodeData = null;
  nodeLoadSeq++;
  contextPinned = true;
  slot.innerHTML = renderEdgeProofCardHtml(edgeObj);
  if(centerView === 'entities'){
    slot.hidden = false;
    openEntityDock();
  } else {
    openDetailPane();
  }
  const targetEdgeId = String(edgeObj.id || '');
  const rerenderSources = () => {
    const card = slot.querySelector('.edge-proof-card');
    if(!card || card.getAttribute('data-edge-id') !== targetEdgeId) return;
    const srcSlot = document.getElementById('edge-proof-sources-slot');
    if(srcSlot) srcSlot.innerHTML = renderEdgeProofSourcesHtml(edgeObj.sources);
  };
  const sources = Array.isArray(edgeObj.sources) ? edgeObj.sources : [];
  const missingDocIds = sources.filter(s => typeof s === 'string' && s && !docById.has(s));
  const loadMissingDocs = (missingDocIds.length && typeof loadDocsById === 'function')
    ? loadDocsById(missingDocIds).then(rerenderSources).catch(() => {})
    : Promise.resolve();
  // List rows from GET /documents omit address.path, so fetch GET /document for source docs without a cached permalink.
  loadMissingDocs.then(() => {
    const missingAddrIds = [];
    const seen = new Set();
    for(const s of sources){
      const entry = resolveEdgeProofDocEntry(s);
      if(!entry.id || entry.href || seen.has(entry.id) || itemPermalinkPath('doc', entry.id) !== undefined) continue;
      seen.add(entry.id);
      missingAddrIds.push(entry.id);
    }
    if(!missingAddrIds.length) return;
    return Promise.all(missingAddrIds.map(docId => {
      let themeKbNum = '';
      let docUrl = apiUrl('document?id=' + encodeURIComponent(docId));
      if(isThemeWorkspace()){
        const meta = typeof findThemeDocMeta === 'function' ? findThemeDocMeta(docId) : null;
        themeKbNum = (meta && meta.kb_number) ? String(meta.kb_number) : '';
        if(!themeKbNum) return null;
        docUrl = rootUrl('kb/' + encodeURIComponent(themeKbNum) + '/document?id=' + encodeURIComponent(docId));
      }
      return sharedDocJson(themeKbNum + ':' + docId, () => fetch(docUrl).then(r => r.ok ? r.json() : { error: 'HTTP ' + r.status }))
        .then(dc => {
          if(dc && !dc.error) rememberItemAddress('doc', docId, dc.address);
        })
        .catch(() => {});
    })).then(rerenderSources);
  });
}

function closeEdgeProofCard(){
  selectedEdgeIds.clear();
  contextPinned = false;
  clearDockCardSlot();
  const wg = WG();
  if(wg) wg.setSelectedEdges([]);
  if(centerView === 'entities' && !selectedNodeId && typeof renderGraphInsights === 'function'){
    renderGraphInsights();
  } else if(panel && typeof defaultHint === 'function'){
    panel.innerHTML = defaultHint();
  }
  syncWorkspaceLayout();
}

function openEdgeProofDoc(docId){
  if(!docId) return;
  if(typeof selectDoc === 'function'){
    selectDoc(docId);
  } else if(typeof openReader === 'function'){
    openReader(docId);
    if(typeof setCenterView === 'function') setCenterView('documents');
  }
}

async function diveIntoLayer(kbNumber, themeNumber, targetZ){
  const wg = WG();
  if(wg){
    try{ await wg.diveToLayer(targetZ || 0, 320); }catch(_){}
  }
  let targetKey = /^[1-9]\d*$/.test(String(kbNumber || '')) ? String(kbNumber) : '';
  if(!targetKey && themeNumber && typeof findTheme === 'function'){
    const found = findTheme(themeNumber);
    if(found) targetKey = getThemeKey(found);
  }
  if(typeof window.ClaireDiveHandler === 'function'){
    window.ClaireDiveHandler({ kbNumber: targetKey, themeNumber: String(themeNumber || ''), targetZ: Number(targetZ || 0) });
    return;
  }
  if(targetKey){
    window.location.assign(kbViewPath(targetKey, centerView));
  }
}

function syncWorkspaceApiState(){
  const apiOk = hasApiProvider();
  const rq = document.getElementById('rq');
  const rqBtn = document.getElementById('rq-btn');
  [rq, rqBtn].forEach(el => {
    if(!el) return;
    el.disabled = !apiOk;
    if(!apiOk){ el.setAttribute('aria-disabled', 'true'); el.dataset.apiDisabled = '1'; el.title = tr('ws.research.no_api_hint'); }
    else { el.removeAttribute('aria-disabled'); delete el.dataset.apiDisabled; }
  });
  const wvBtn = document.getElementById('ctx-judge-worldview-btn');
  if(wvBtn){
    wvBtn.disabled = !apiOk;
    if(!apiOk){ wvBtn.setAttribute('aria-disabled', 'true'); wvBtn.dataset.apiDisabled = '1'; wvBtn.title = tr('ws.api.worldview_no_api'); }
    else { wvBtn.removeAttribute('aria-disabled'); delete wvBtn.dataset.apiDisabled; }
  }
  const wg = WG();
  if(wg && typeof wg.syncApiProviderState === 'function') wg.syncApiProviderState();
}
document.addEventListener('claire:api-provider-change', syncWorkspaceApiState);
window.syncWorkspaceApiState = syncWorkspaceApiState;

window.toggle25DMode = toggle25DMode;
window.setLayerFocus = setLayerFocus;
window.cycleLayerFocus = cycleLayerFocus;
window.diveIntoLayer = diveIntoLayer;
window.setShowInferredEdges = setShowInferredEdges;
window.setInferredOriginFilter = setInferredOriginFilter;
window.openEdgeProofCard = openEdgeProofCard;
window.closeEdgeProofCard = closeEdgeProofCard;
window.openEdgeProofDoc = openEdgeProofDoc;



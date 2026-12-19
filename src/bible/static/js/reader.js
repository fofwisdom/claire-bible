/**
 * Claire Bible - Document Reader & Modal Viewer
 * Manages document reading view, heading navigation rail, STT modal, font sizing, and sharing.
 */

// Catalog text (static/js/i18n.js). Without the runtime, the key shows. The name is not ``tr``: app.js declares ``tr`` in the same bundle.
function rtr(key, params) {
  return (typeof ClaireI18n !== 'undefined' && ClaireI18n) ? ClaireI18n.t(key, params) : key;
}

function readerApiUrl(path) {
  var cleanPath = String(path || '').replace(/^\/+/, '');
  if (typeof apiUrl === 'function') {
    return apiUrl(cleanPath);
  }
  if (typeof window !== 'undefined' && typeof window.apiUrl === 'function') {
    return window.apiUrl(cleanPath);
  }
  var meta = typeof document !== 'undefined' ? document.querySelector('meta[name="claire-api-base"]') : null;
  var base = meta ? meta.getAttribute('content') : '';
  if (base) {
    return base.replace(/\/+$/, '') + '/' + cleanPath;
  }
  return cleanPath;
}

function readerKbBase() {
  if (typeof apiUrl === 'function') return apiUrl('');
  if (typeof window !== 'undefined' && typeof window.apiUrl === 'function') return window.apiUrl('');
  var meta = typeof document !== 'undefined' ? document.querySelector('meta[name="claire-api-base"]') : null;
  var base = meta ? meta.getAttribute('content') : '';
  if (base && !base.startsWith('__')) return base;
  return '';
}

function readerApiEndpoint(key, query) {
  if (typeof window !== 'undefined' && window.ClaireApi && typeof window.ClaireApi.url === 'function') {
    return window.ClaireApi.url(key, null, query, { kbBase: readerKbBase() });
  }
  var fallbackPaths = {
    'kb.document': 'document',
    'kb.documentSeen': 'document/seen',
    'kb.documentTitle': 'document/title',
    'kb.share': 'share',
    'kb.documentPresentation': 'document/presentation',
    'kb.documentPresentationGenerate': 'document/presentation/generate'
  };
  var resolved = readerApiUrl(fallbackPaths[key] || '');
  if (query) {
    var sp = new URLSearchParams();
    Object.keys(query).forEach(function (qKey) {
      if (query[qKey] !== null && query[qKey] !== undefined) sp.set(qKey, String(query[qKey]));
    });
    var qs = sp.toString();
    if (qs) resolved += (resolved.indexOf('?') === -1 ? '?' : '&') + qs;
  }
  return resolved;
}

function setReaderTitle(titleText, sourceType) {
  var rtitleEl = document.getElementById('rtitle');
  if (!rtitleEl) return;
  rtitleEl.textContent = titleText;
  if (sourceType) {
    var metaSpan = document.createElement('span');
    metaSpan.className = 'rmeta';
    metaSpan.textContent = sourceType;
    rtitleEl.appendChild(document.createTextNode(' '));
    rtitleEl.appendChild(metaSpan);
  }
}

// 목록 설명 줄수(0/2/4) — 브라우저에 기억. 문서 많아지면 제목/설명이 height 를 너무
// 차지한다는 피드백(사용자 지적) → #docs 에 lc0/lc4 클래스로 CSS line-clamp 토글(기본 2줄).
let descLines = 0;
try{ const v=parseInt(localStorage.getItem('claireDescLines')); if(v===0||v===3||v===4||v===2) descLines=(v===0?0:3); }catch(e){}
function doclistToolbarHtml(){
  return '<div class="doclist-toolbar">'+
    '<select id="desclines" onchange="setDescLines(this.value)" title="' + rtr("ws.list.desc_lines") + '" aria-label="' + rtr("ws.list.desc_lines") + '">'+
    '<option value="0"'+(descLines===0?' selected':'')+'>' + rtr("ws.list.titles_only") + '</option>'+
    '<option value="3"'+(descLines===3?' selected':'')+'>' + rtr("ws.list.with_summary") + '</option>'+
    '</select></div>';
}
function applyDescLines(){
  const docs=document.getElementById('docs'); if(!docs) return;
  docs.classList.remove('lc0','lc3','lc4');
  if(descLines===0) docs.classList.add('lc0');
  else docs.classList.add('lc3');
  const sel=document.getElementById('desclines'); if(sel) sel.value=String(descLines===0?0:3);
}
function setDescLines(v){
  descLines = parseInt(v)===0 ? 0 : 3;
  try{ localStorage.setItem('claireDescLines', descLines); }catch(e){}
  applyDescLines();
}
applyDescLines();

// 읽기 글자 크기(A−/A+) 및 서체(고딕/명조) — ClaireDocView 와 동기화.
let readFS = 16;
try{ const v=parseInt(localStorage.getItem('claireReadFS')); if(v>=12 && v<=28) readFS=v; }catch(e){}
function applyReadFS(){
  const stageEl = document.querySelector('#rbody .doc-stage');
  const fsLabelEl = document.getElementById('rfs');
  const fontBtnEl = document.getElementById('rfontbtn');
  if(typeof ClaireDocView !== 'undefined' && ClaireDocView && typeof ClaireDocView.applyReadingPrefs === 'function'){
    const prefs = ClaireDocView.applyReadingPrefs(stageEl, { t: rtr, fsLabelEl: fsLabelEl, fontBtnEl: fontBtnEl });
    readFS = prefs.fontSize;
  }
  const r=document.getElementById('reader');
  if(r){
    r.style.setProperty('--read-fs', readFS+'px');
    r.style.setProperty('--doc-fs', readFS+'px');
  }
  if(fsLabelEl) fsLabelEl.textContent=readFS;
}
function setReadFS(delta){
  if(typeof ClaireDocView !== 'undefined' && ClaireDocView && typeof ClaireDocView.adjustReadFS === 'function'){
    readFS = ClaireDocView.adjustReadFS(delta);
  } else {
    readFS = Math.max(12, Math.min(28, readFS + delta));
    try{ localStorage.setItem('claireReadFS', readFS); }catch(e){}
  }
  applyReadFS();
  if(typeof updateReaderRail === 'function') updateReaderRail();
}
function toggleReadFont(){
  if(typeof ClaireDocView !== 'undefined' && ClaireDocView && typeof ClaireDocView.toggleReadFont === 'function'){
    ClaireDocView.toggleReadFont();
  }
  applyReadFS();
  if(typeof updateReaderRail === 'function') updateReaderRail();
}
if(typeof document !== 'undefined') applyReadFS();

// 중앙 읽기 — 좌측 문서의 '읽기' 버튼/노드 상세의 본문 보기 단추로 연다(nav 와 분리, 사용자 요구).
let curReaderDoc=null;   // 현재 읽기 팝업의 문서 id(공유 링크 생성 대상)
let curReaderDocData=null; // 현재 읽기 팝업의 문서 객체
let readerReturnFocus=null, readerReturnDocId=null;
// /p/presentation has no namespace: the parameter kb (number) selects the knowledge base (design Section 5.2 rule 2).
function readerKbQuery(){
  const n = (typeof window.currentKbNumber === 'function') ? window.currentKbNumber() : '';
  return n ? '&kb=' + encodeURIComponent(n) : '';
}
function setReaderBackgroundInert(on){
  if(mobileMQ.matches){
    const el=document.getElementById('bar'); if(el) el.inert=on;
  }
}
function readerFocusable(){
  return [...document.querySelectorAll('#reader button:not([disabled]),#reader a[href],'+
    '#reader input:not([disabled]),#reader [tabindex]:not([tabindex="-1"])')]
    .filter(el=>el.getClientRects().length>0);
}

function _scrollReaderBy(el, top, left, behavior){
  if(!el) return;
  if(typeof el.scrollBy === 'function'){
    try{ el.scrollBy({ top: top, left: left, behavior: behavior || 'auto' }); return; }catch(_){}
  }
  if(top) el.scrollTop = (el.scrollTop || 0) + top;
  if(left) el.scrollLeft = (el.scrollLeft || 0) + left;
}

function _scrollReaderTo(el, top, left, behavior){
  if(!el) return;
  if(typeof el.scrollTo === 'function'){
    try{ el.scrollTo({ top: top, left: left, behavior: behavior || 'auto' }); return; }catch(_){}
  }
  if(top !== undefined) el.scrollTop = top;
  if(left !== undefined) el.scrollLeft = left;
}

function setupReaderAccessibleBlocks(container){
  if(typeof ClaireDocView !== 'undefined' && ClaireDocView && typeof ClaireDocView.setupAccessibleBlocks === 'function'){
    ClaireDocView.setupAccessibleBlocks(container, { t: rtr });
    return;
  }
  if(!container || typeof container.querySelectorAll !== 'function') return;
  const blocks = container.querySelectorAll('table, pre, .mathblock');
  blocks.forEach(el => {
    if(!el.hasAttribute('tabindex')) el.setAttribute('tabindex', '0');
    if(!el.hasAttribute('role')) el.setAttribute('role', 'region');
    if(!el.hasAttribute('aria-label')){
      const label = el.tagName === 'TABLE' ? rtr("reader.block.table") : (el.tagName === 'PRE' ? rtr("reader.block.code") : rtr("reader.block.math"));
      el.setAttribute('aria-label', label);
    }
  });
}

function handleReaderKey(e){
  const r=document.getElementById('reader');
  if(!r) return false;

  const isMobileOpen = r.classList && r.classList.contains('open');
  const isDesktopOpen = typeof centerView !== 'undefined' && centerView === 'reader' && (typeof mobileMQ === 'undefined' || !mobileMQ.matches);
  if(!isMobileOpen && !isDesktopOpen) return false;

  const activeEl = document.activeElement;
  const isInput = activeEl && (
    activeEl.tagName === 'INPUT' ||
    activeEl.tagName === 'TEXTAREA' ||
    activeEl.tagName === 'SELECT' ||
    activeEl.isContentEditable
  );
  if(isInput) return false;

  const docsPane = document.getElementById('docs');
  if(docsPane && typeof docsPane.contains === 'function' && docsPane.contains(activeEl)) return false;
  const detailPane = document.getElementById('detailpane');
  if(detailPane && typeof detailPane.contains === 'function' && detailPane.contains(activeEl)) return false;

  if(e.key==='Escape' && isMobileOpen){
    e.preventDefault();
    closeReader(false, true);
    return true;
  }

  if(e.key==='Tab' && isMobileOpen){
    const items=readerFocusable();
    if(!items.length){ e.preventDefault(); r.querySelector('.sheet')?.focus(); return true; }
    const first=items[0], last=items[items.length-1];
    if(e.shiftKey && (activeEl===first || activeEl===r.querySelector('.sheet'))){
      e.preventDefault(); last.focus(); return true;
    }else if(!e.shiftKey && activeEl===last){
      e.preventDefault(); first.focus(); return true;
    }
    return true;
  }

  const rbody = document.getElementById('rbody');
  if(!rbody) return false;

  if(e.key === ' ' && activeEl && (activeEl.tagName === 'BUTTON' || activeEl.tagName === 'A')){
    return false;
  }

  if(e.key === ' ' || e.key === 'PageDown' || e.key === 'PageUp'){
    e.preventDefault();
    const clientH = rbody.clientHeight || (typeof window !== 'undefined' && window.innerHeight ? window.innerHeight * 0.75 : 600);
    const scrollStep = Math.max(120, Math.round(clientH * 0.85));
    const isUp = (e.key === 'PageUp' || (e.key === ' ' && e.shiftKey));
    _scrollReaderBy(rbody, isUp ? -scrollStep : scrollStep, 0, 'smooth');
    return true;
  }

  if(e.key === 'ArrowDown' || e.key === 'ArrowUp'){
    if(activeEl && activeEl !== rbody && typeof rbody.contains === 'function' && rbody.contains(activeEl) && activeEl.scrollHeight > activeEl.clientHeight){
      _scrollReaderBy(activeEl, e.key === 'ArrowDown' ? 60 : -60, 0, 'auto');
      e.preventDefault();
      return true;
    }
    e.preventDefault();
    _scrollReaderBy(rbody, e.key === 'ArrowDown' ? 60 : -60, 0, 'auto');
    return true;
  }

  if(e.key === 'ArrowLeft' || e.key === 'ArrowRight'){
    const hStep = e.key === 'ArrowRight' ? 50 : -50;
    if(activeEl && activeEl !== rbody && typeof rbody.contains === 'function' && rbody.contains(activeEl) && activeEl.scrollWidth > activeEl.clientWidth){
      _scrollReaderBy(activeEl, 0, hStep, 'auto');
      e.preventDefault();
      return true;
    }
    if(rbody.scrollWidth > rbody.clientWidth){
      _scrollReaderBy(rbody, 0, hStep, 'auto');
      e.preventDefault();
      return true;
    }
    if(typeof rbody.querySelectorAll === 'function'){
      const rbodyRect = (typeof rbody.getBoundingClientRect === 'function')
        ? rbody.getBoundingClientRect()
        : { top: 0, bottom: (typeof window !== 'undefined' && window.innerHeight) ? window.innerHeight : 800 };
      const scrollables = Array.from(rbody.querySelectorAll('table, pre, .mathblock')).filter(el => {
        if(el.scrollWidth <= el.clientWidth) return false;
        if(typeof el.getBoundingClientRect !== 'function') return true;
        const rect = el.getBoundingClientRect();
        return rect.bottom > rbodyRect.top && rect.top < rbodyRect.bottom;
      });
      if(scrollables.length > 0){
        _scrollReaderBy(scrollables[0], 0, hStep, 'auto');
        e.preventDefault();
        return true;
      }
    }
    return false;
  }

  if(e.key === 'Home' || e.key === 'End'){
    e.preventDefault();
    const targetTop = (e.key === 'Home' ? 0 : (rbody.scrollHeight || 100000));
    _scrollReaderTo(rbody, targetTop, 0, 'smooth');
    return true;
  }

  if((e.key === 'p' || e.key === 'P') && !e.ctrlKey && !e.metaKey && !e.altKey){
    e.preventDefault();
    setCenterView('presentation');
    return true;
  }

  return false;
}
const seenRequestsInFlight = new Map();
function drainUnusedReaderBody(r){
  try{
    if(r && r.body && !r.bodyUsed && typeof r.body.cancel === 'function'){
      const p = r.body.cancel();
      if(p && typeof p.catch === 'function') p.catch(() => {});
    }
  }catch(_){}
}
async function markDocumentSeen(docId){
  if(!canWrite()) return;
  if(!docId) return;
  if(typeof canReview === 'function' && !canReview()) return;
  const active = seenRequestsInFlight.get(docId);
  if(active) return active;
  const req = (async () => {
    try{
      const priority = (typeof window !== 'undefined' && window.ClaireApi && typeof window.ClaireApi.priorityOf === 'function') ? window.ClaireApi.priorityOf('kb.documentSeen') : 'low';
      const fetchOpts = {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:docId})};
      if(priority) fetchOpts.priority = priority;
      const r=await fetch(readerApiEndpoint('kb.documentSeen'),fetchOpts);
      drainUnusedReaderBody(r);
      if(r.status===401||r.status===404){ expireWriteAccess(); return; }
      if(!r.ok) return;
      const dc=allDocs && allDocs.find(d=>d.id===docId);
      if(dc && dc.seen!==1){ dc.seen=1; renderDocs(document.getElementById('docq').value); }
    }catch(_){}
  })().finally(() => {
    if(seenRequestsInFlight.get(docId) === req) seenRequestsInFlight.delete(docId);
  });
  seenRequestsInFlight.set(docId, req);
  return req;
}
// The list filter (#q) filters the list below it. Its text and its function follow the list (documents or entities), not the center view.
function updateCenterSearchMode(){
  const qEl = document.getElementById('q');
  const qclear = document.getElementById('qclear');
  if(!qEl) return;
  if(qclear) qclear.style.display = qEl.value ? 'flex' : 'none';
  const t = (key) => (window.ClaireI18n ? ClaireI18n.t(key) : key);
  const ent = (typeof listMode === 'function') && listMode() === 'entities';
  const isAuthed = (typeof AUTH_SCOPE !== 'undefined' && AUTH_SCOPE !== 'anonymous' && AUTH_SCOPE !== 'unknown');
  const key = ent ? 'list.filter.entities' : 'list.filter.documents';
  qEl.dataset.i18nPlaceholder = key;
  qEl.placeholder = t(key);
  qEl.title = t(ent ? 'list.filter.entities_tip' : (isAuthed ? 'list.filter.documents_tip_ai' : 'list.filter.documents_tip'));
}
window.updateCenterSearchMode = updateCenterSearchMode;

function setCenterView(mode, opts = {}){
  if(mode === 'graph'){
    if(typeof resumeGraphAfterIngest === 'function'){
      resumeGraphAfterIngest();
    }
  }
  const nextView = (mode==='graph' ? 'graph' : (mode==='matrix' ? 'matrix' : (mode==='presentation' ? 'presentation' : (mode==='home' ? 'home' : 'reader'))));
  if(mode === 'matrix' || mode === 'graph' || mode === 'presentation' || mode === 'reader' || mode === 'home'){
    activePane = 'graph';
    document.body.dataset.activePane = 'graph';
  }
  if(centerView === nextView){
    if(centerView === 'presentation'){
      updatePresentationView();
    }
    if(centerView === 'reader' && mobileMQ.matches){
      const docId = curReaderDoc || activeDoc || (allDocs && allDocs.length ? allDocs[0].id : null);
      if(docId && curReaderDoc !== docId && typeof openReader === 'function'){
        openReader(docId, opts.pushHistory !== false);
      }
    }
    return;
  }
  const prevView = centerView;
  centerView = nextView;
  document.body.dataset.centerView = centerView;
  if(prevView === 'matrix' && nextView !== 'matrix' && typeof disposeCockpitView === 'function'){
    disposeCockpitView();
  }
  if(opts.pushHistory !== false){
    if(typeof pushAppHistory === 'function'){
      pushAppHistory({
        centerView: centerView,
        docId: (typeof curReaderDoc !== 'undefined' && curReaderDoc) || (typeof activeDoc !== 'undefined' && activeDoc) || null,
        nodeId: (typeof selectedNodeId !== 'undefined' && selectedNodeId) || null,
      });
    }
  } else if(opts.replaceHistory === true){
    if(typeof replaceAppHistory === 'function'){
      replaceAppHistory({
        centerView: centerView,
        docId: (typeof curReaderDoc !== 'undefined' && curReaderDoc) || (typeof activeDoc !== 'undefined' && activeDoc) || null,
        nodeId: (typeof selectedNodeId !== 'undefined' && selectedNodeId) || null,
      });
    }
  }
  // The list goes back to the list of the view. A selection of the user stays only until the next change of the view.
  if(typeof listOverride !== 'undefined') listOverride = null;
  if(typeof syncListPane === 'function') syncListPane();
  updateCenterSearchMode(centerView);
  const mt = document.getElementById('menu-section-title');
  if(mt){ mt.textContent = (centerView==='graph' ? rtr("reader.menu.graph") : (centerView==='matrix' ? rtr("reader.menu.matrix") : (centerView==='presentation' ? rtr("ws.view.presentation") : rtr("ws.menu.section_title")))); }
  // The view buttons are a navigation, not a tab list: the active one has aria-current.
  ['home','reader','graph','presentation'].forEach(name => {
    const btn = document.getElementById('centertab-' + name);
    if(!btn) return;
    btn.classList.toggle('active', centerView === name);
    if(centerView === name) btn.setAttribute('aria-current', 'page'); else btn.removeAttribute('aria-current');
  });
  if(typeof syncManageButton === 'function') syncManageButton();
  if(centerView==='home'){
    document.title = typeof HOME_TITLE !== 'undefined' ? HOME_TITLE : rtr('home.title');
    if(typeof renderHome === 'function') renderHome();
    if(typeof loadHomeStats === 'function') loadHomeStats();
  } else if(centerView === 'reader'){
    if(typeof curReaderDocData !== 'undefined' && curReaderDocData && curReaderDocData.title && (!curReaderDoc || curReaderDocData.id === curReaderDoc)){
      document.title = curReaderDocData.title + ' — Claire Bible';
    } else {
      document.title = rtr('ws.view.reader') + ' — Claire Bible';
    }
  } else if(centerView === 'graph'){
    if(typeof currentNodeData !== 'undefined' && currentNodeData && typeof selectedNodeId !== 'undefined' && selectedNodeId && currentNodeData.id === selectedNodeId && currentNodeData.name){
      document.title = currentNodeData.name + ' — Claire Bible';
    } else {
      document.title = rtr('nav.graph') + ' — Claire Bible';
    }
  } else if(centerView === 'presentation'){
    document.title = rtr('ws.view.presentation') + ' — Claire Bible';
  }
  if(typeof syncWorkspaceLayout === 'function') syncWorkspaceLayout();
  // Update entity detail panel when an entity is selected and center view changes.
  if(selectedNodeId && typeof currentNodeData !== 'undefined' && currentNodeData && typeof renderPanel === 'function'){
    renderPanel(currentNodeData);
  }
  if(centerView==='reader'){
    // Show document context when returning to reader view without an entity selection.
    if(!selectedNodeId){
      const docId = (typeof curReaderDoc !== 'undefined' && curReaderDoc) || activeDoc;
      if(docId){
        if(typeof curReaderDocData !== 'undefined' && curReaderDocData && curReaderDocData.id === docId && typeof renderDocPanel === 'function'){
          renderDocPanel(curReaderDocData);
        } else if(typeof loadDocPanel === 'function'){
          loadDocPanel(docId);
        }
      } else {
        const p = document.getElementById('panel');
        if(p && typeof defaultHint === 'function') p.innerHTML = defaultHint();
      }
    }
    if(mobileMQ.matches){
      const docId = curReaderDoc || activeDoc || (allDocs && allDocs.length ? allDocs[0].id : null);
      if(docId && curReaderDoc !== docId && typeof openReader === 'function'){
        openReader(docId, false);
      }
    }
    if(typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function'){
      window.requestAnimationFrame(() => updateReaderRail());
    } else {
      updateReaderRail();
    }
  }
  if(centerView==='presentation'){
    updatePresentationView();
  }
  if(centerView==='graph'){
    graphCamera = null;
    if(!selectedNodeId && typeof renderGraphInsights === 'function'){
      renderGraphInsights();
    }
    requestAnimationFrame(()=>{
      relayout(true);
      applyTouchMode();
      if(activeDoc){
        const docId = activeDoc;
        const wg = window.ClaireWorkspaceGraph;
        const ids = wg ? wg.getVisibleNodes().filter(n => !n.isRemote && (n.sources || []).includes(docId)).map(n => n.id) : [];
        if(!ids.length) resetGraphCamera(); else cameraToNodes(ids);
      } else {
        fitGraphContext();
      }
    });
  }
}
function openDocGraph(docId){
  const targetId = docId || activeDoc || curReaderDoc || null;
  if(targetId){
    activeDoc = targetId;
    curReaderDoc = targetId;
    recordSelectedDoc(targetId);
  }
  setCenterView('graph');
  revealWorkspace('graph');
  if(targetId) setActiveDoc(targetId);
  if(mobileMQ.matches && typeof closeReader === 'function'){
    closeReader(false, false);
  }
  if(drawerOpen || detailOpen){
    if(compactMQ.matches || mobileMQ.matches) closeDrawer(false, false);
  }
}
function openReader(docId, pushHist=true){
  hideNodePop();
  if(!docId && allDocs && allDocs.length) docId = allDocs[0].id;
  if(!docId) return;
  const activeJobForDoc = (typeof findActiveJobForDoc === 'function') ? findActiveJobForDoc(docId) : null;
  if(activeJobForDoc && typeof openCockpitForDoc === 'function'){
    curReaderDoc=docId;
    activeDoc=docId;
    selectedNodeId=null;
    if(typeof contextPinned !== 'undefined') contextPinned = false;
    if(drawerOpen || detailOpen){
      if(compactMQ.matches || mobileMQ.matches) closeDrawer(false, false);
    }
    if(typeof docDrawerOpen !== 'undefined' && docDrawerOpen){
      closeDocDrawer(false);
    }
    const rEl = document.getElementById('reader');
    if(rEl) rEl.setAttribute('aria-busy', 'false');
    openCockpitForDoc(docId, null, activeJobForDoc);
    return;
  }
  curReaderDoc=docId;
  activeDoc=docId;
  recordSelectedDoc(docId);
  selectedNodeId=null;                          // 문서 모드로 전환 — 노드 inspect 해제
  if(typeof contextPinned !== 'undefined') contextPinned = false;
  readerReturnFocus=document.activeElement;
  readerReturnDocId=docId;
  const sb=document.getElementById('sharebox'); if(sb){ sb.className='sharebox'; sb.replaceChildren(); }  // 이전 공유링크 닫기
  applyReadFS();   // 저장된 글자 크기 적용
  document.getElementById('rtitle').textContent=rtr("ws.reader.loading");
  document.getElementById('rbody').replaceChildren();
  if(panel) panel.innerHTML='<p class=hint>' + rtr("ws.reader.loading") + '</p>';
  const r=document.getElementById('reader');
  r.setAttribute('aria-hidden','false');
  r.setAttribute('aria-busy','true');
  if(drawerOpen || detailOpen){
    if(compactMQ.matches || mobileMQ.matches) closeDrawer(false, false);
  }
  if(typeof docDrawerOpen !== 'undefined' && docDrawerOpen){
    closeDocDrawer(false);
  }
  if(centerView === 'presentation'){
    updatePresentationView(docId);
  } else {
    setCenterView('reader', { pushHistory: false });
  }
  if(pushHist && typeof pushAppHistory === 'function'){
    pushAppHistory({
      centerView: centerView === 'presentation' ? 'presentation' : 'reader',
      pane: 'graph',
      modal: mobileMQ.matches ? 'reader' : null,
      docId: docId,
      nodeId: null,
    });
  }
  if(typeof syncWorkspaceLayout === 'function') syncWorkspaceLayout();
  renderDocs(document.getElementById('docq') ? document.getElementById('docq').value : '');
  const wg = window.ClaireWorkspaceGraph;
  if(wg){
    wg.setSelectedNode(null);
    wg.setActiveDoc(activeDoc || null);
  }
  if(activeDoc){
    const targetDocId=activeDoc;
    requestAnimationFrame(()=>{
      if(wg && activeDoc===targetDocId){
        const ids = wg.getVisibleNodes().filter(n => !n.isRemote && (n.sources||[]).includes(targetDocId)).map(n => n.id);
        if(!ids.length) resetGraphCamera(); else cameraToNodes(ids);
      }
    });
  }
  const isTheme = typeof isThemeWorkspace === 'function' && isThemeWorkspace();
  let meta = isTheme && typeof findThemeDocMeta === 'function' ? findThemeDocMeta(docId) : null;
  const doLoadDoc = async () => {
    if(isTheme && (!meta || !meta.kb_number) && typeof ensureDocLoaded === 'function'){
      try{ await ensureDocLoaded(docId); }catch(_){}
      meta = typeof findThemeDocMeta === 'function' ? findThemeDocMeta(docId) : null;
    }
    const themeKbNum = (isTheme && meta && meta.kb_number) ? String(meta.kb_number) : '';
    const themeKbLabel = (isTheme && meta && meta.kb_label) ? String(meta.kb_label) : '';
    if(isTheme && !themeKbNum){
      document.getElementById('rbody').innerHTML='<p class=hint>' + rtr("ws.reader.not_found") + '</p>';
      r.setAttribute('aria-busy','false');
      if(activeDoc===docId && panel) panel.innerHTML='<p class=hint>' + rtr("ws.reader.not_found") + '</p>';
      return;
    }
    const loadDoc = async () => {
      const resp = isTheme
        ? await fetch((typeof rootUrl === 'function' ? rootUrl : (p => '/' + String(p || '').replace(/^\/+/, '')))('kb/' + encodeURIComponent(themeKbNum) + '/document?id=' + encodeURIComponent(docId)))
        : await fetch(readerApiEndpoint('kb.document', { id: docId }));
      return resp.json();
    };
    // The context panel (loadDocPanel) asks for the same document when the view changes to the reader: the two share one request (sharedDocJson of app.js).
    const dc = typeof sharedDocJson === 'function' ? await sharedDocJson(themeKbNum + ':' + docId, loadDoc) : await loadDoc();
    if(activeDoc !== docId && curReaderDoc !== docId) return;
    if(!dc || dc.error){
      document.getElementById('rbody').innerHTML='<p class=hint>' + rtr("ws.reader.not_found") + '</p>';
      r.setAttribute('aria-busy','false');
      if(activeDoc===docId && panel) panel.innerHTML='<p class=hint>' + rtr("ws.reader.not_found") + '</p>';
      return;
    }
    if(themeKbNum){
      dc.kb_number = dc.kb_number || themeKbNum;
      dc.kb_label = dc.kb_label || themeKbLabel;
    }
    if(dc.extraction_status === 'pending' && typeof openCockpitForDoc === 'function'){
      r.setAttribute('aria-busy','false');
      const jobAfterFetch = (typeof findActiveJobForDoc === 'function') ? findActiveJobForDoc(docId) : null;
      openCockpitForDoc(docId, dc, jobAfterFetch);
      return;
    }
    renderReader(dc);
    if(activeDoc===docId) renderDocPanel(dc);
    markDocumentSeen(docId);
  };
  doLoadDoc().catch(()=>{
    document.getElementById('rbody').innerHTML='<p class=hint>' + rtr("ws.reader.load_failed") + '</p>';
    r.setAttribute('aria-busy','false');
    if(activeDoc===docId && panel) panel.innerHTML='<p class=hint>' + rtr("ws.reader.load_failed") + '</p>';
  });
}
function docMetaHtml(dc){
  if(!dc) return '';
  const options = typeof arguments[1] === 'boolean' ? { showOrigin: arguments[1] } : (arguments[1] || {});
  const canAccessRaw = (typeof canIngest === 'function' ? canIngest() : false) || Boolean(dc.can_access_raw);
  if(typeof ClaireDocView !== 'undefined' && ClaireDocView && typeof ClaireDocView.renderDocMetaHtml === 'function'){
    return ClaireDocView.renderDocMetaHtml(dc, Object.assign({ canAccessRaw: canAccessRaw, t: rtr, sttOnclick: 'openSttReader();return false;' }, options));
  }
  const showOrigin = options.showOrigin !== false;
  const isWebUrl = u => !!u && /^https?:\/\//i.test(String(u).trim());
  const hasUrl = isWebUrl(dc.url);
  const isTrunc = !!(dc.raw_truncated || (dc.meta && dc.meta.raw_truncated));
  const isAppTrunc = isTrunc && !!(dc.appendix_truncated || (dc.meta && dc.meta.appendix_truncated));
  const isRefTrunc = isTrunc && !!(dc.references_truncated || (dc.meta && dc.meta.references_truncated));
  const isParserFallback = !!(dc.pdf_parser_fallback || (dc.meta && dc.meta.pdf_parser_fallback));
  const fallbackReason = (dc.pdf_parser_fallback_reason || (dc.meta && dc.meta.pdf_parser_fallback_reason) || rtr("reader.tag.parser_runtime_error"));
  const parserRequested = (dc.pdf_parser_requested || (dc.meta && dc.meta.pdf_parser_requested) || '');
  const parserUsed = (dc.pdf_parser_used || (dc.meta && dc.meta.pdf_parser_used) || '');
  const isEncodingFlaw = !!(dc.pdf_encoding_flaw_detected || (dc.meta && dc.meta.pdf_encoding_flaw_detected));
  const encodingFlaws = (dc.pdf_encoding_flaws || (dc.meta && dc.meta.pdf_encoding_flaws) || []);
  const isScanned = !!(dc.pdf_is_scanned || (dc.meta && dc.meta.pdf_is_scanned));
  const isStt = !!(dc.is_stt || (dc.meta && (dc.meta.is_stt || dc.meta.stt_applied || dc.meta.stt)));
  const isSttTrunc = isStt && !!(dc.stt_truncated || (dc.meta && dc.meta.stt_truncated) || isTrunc);
  const hasTranscript = !!(dc.has_transcript || (dc.meta && dc.meta.has_transcript));
  const isCc = !isStt && (hasTranscript || !!(dc.meta && (dc.meta.caption_status === 'available' || (dc.meta.transcript_source && dc.meta.transcript_source !== 'stt'))));
  const isVlm = !!(dc.vlm_transcribed || (dc.meta && dc.meta.vlm_transcribed));
  const presentation = dc.presentation_pdf || (dc.meta && dc.meta.presentation_pdf) || {};
  const hasPresentation = presentation.status === 'available' && isWebUrl(presentation.public_url);
  const origChars = (dc.orig_chars || (dc.meta && dc.meta.orig_chars) || dc.stt_orig_chars || (dc.meta && dc.meta.stt_orig_chars)) || 0;
  const rawChars = (dc.raw_chars || (dc.meta && dc.meta.raw_chars) || dc.stt_raw_chars || (dc.meta && dc.meta.stt_raw_chars)) || 0;
  const fallbackChars = (dc.raw_text ? dc.raw_text.length : 0) || (dc.detail ? dc.detail.length : 0);
  const totalChars = origChars || rawChars || fallbackChars;
  let charTip = '';
  if(origChars > 0 && rawChars > 0 && origChars !== rawChars){
    charTip = rtr('reader.char_tip_cut', { orig: origChars.toLocaleString(), raw: rawChars.toLocaleString() });
  } else if(totalChars > 0){
    charTip = rtr('reader.char_tip', { count: totalChars.toLocaleString() });
  }
  const hasRawLink = showOrigin && canAccessRaw && Boolean(dc.has_raw_file);
  const hasRawText = Boolean(rawChars > 0 || dc.has_raw_file || (dc.raw_text && String(dc.raw_text).length > 0));
  if((showOrigin && !hasUrl && !hasRawLink) && !isTrunc && !isStt && !isCc && !isParserFallback && !hasPresentation && !isEncodingFlaw && !isScanned && !isVlm && !hasRawText && !totalChars) return '';
  if(!showOrigin && !isTrunc && !isStt && !isCc && !isParserFallback && !hasPresentation && !isEncodingFlaw && !isScanned && !isVlm && !hasRawText && !totalChars) return '';
  let h='<p class=docmeta' + (charTip ? ' title="'+esc(charTip)+'"' : '') + '>';
  if(showOrigin){
    const links=[];
    if(hasUrl) links.push('<a href="'+esc(dc.url)+'" target=_blank rel=noopener>' + rtr("ws.node.open_source") + '</a>');
    if(canAccessRaw && dc.has_raw_file) links.push('<a href="/document/raw?id='+encodeURIComponent(dc.id)+'" target=_blank rel=noopener><span data-icon="doc"></span> ' + rtr("ws.node.open_raw") + '</a>');
    if(isStt) links.push('<a href="#" class="stt-link" onclick="openSttReader();return false;" title="' + rtr("reader.open_transcript_title") + '">' + rtr("ws.ctx.open_transcript") + '</a>');
    if(hasPresentation) links.push('<a href="'+esc(presentation.public_url)+'" target=_blank rel=noopener>' + esc(rtr('ws.node.open_presentation_pdf')) + '</a>');
    h+=links.length?links.join(' '):'<span></span>';
  }
  let tags=[];
  if(isParserFallback){
    const reqName = parserRequested ? (parserRequested === 'pypdfium2' ? 'PyPDFium2' : (parserRequested === 'pypdf' ? 'PyPDF' : (parserRequested === 'docling' ? 'Docling' : parserRequested))) : 'PyPDFium2';
    const usedName = parserUsed ? (parserUsed === 'pypdfium2' ? 'PyPDFium2' : (parserUsed === 'pypdf' ? 'PyPDF' : (parserUsed === 'docling' ? 'Docling' : parserUsed))) : 'PyPDF';
    const fallbackTitle = rtr('reader.tag.parser_fallback', { requested: reqName, used: usedName });
    tags.push('<span class="prov det trunc-tag parser-fallback-tag" title="'+esc(rtr('reader.tag.fallback_reason', { reason: fallbackReason }))+'"><span data-icon="warning"></span> '+esc(fallbackTitle)+'</span>');
  }
  if(isEncodingFlaw){
    const flawTxt = Array.isArray(encodingFlaws) && encodingFlaws.length ? encodingFlaws.join(', ') : rtr("reader.tag.encoding");
    tags.push('<span class="prov det trunc-tag encoding-flaw-tag" title="'+esc(rtr('reader.tag.encoding_detail', { detail: flawTxt }))+'"><span data-icon="warning"></span> ' + rtr("reader.tag.pdf_encoding") + '</span>');
  }
  if(isScanned){
    tags.push('<span class="prov det trunc-tag scanned-tag" title="' + rtr("reader.tag.scanned_tip") + '"><span data-icon="camera"></span> ' + rtr("reader.tag.scanned") + '</span>');
  }
  if(hasPresentation){
    const pdfChars = Number(presentation.raw_chars || 0);
    const pdfParser = String(presentation.parser_used || '').trim();
    const artifactState = presentation.artifact_path ? rtr("reader.tag.artifact_kept") : rtr("reader.tag.artifact_unknown");
    const bundleIcon = isStt ? '<span data-icon="mic"></span><span data-icon="doc"></span>' : '<span data-icon="captions"></span><span data-icon="doc"></span>';
    const bundleType = isStt ? 'STT×PDF' : 'CC×PDF';
    const pdfLabel = bundleIcon+' '+bundleType;
    const bundleSource = rtr(isStt ? 'reader.tag.bundle_stt' : 'reader.tag.bundle_cc');
    const metaParts = [];
    if(pdfChars > 0) metaParts.push(rtr('reader.chars', { count: pdfChars.toLocaleString() }));
    if(pdfParser) metaParts.push(pdfParser);
    if(presentation.parser_fallback) metaParts.push(rtr("reader.tag.docling_fallback"));
    const metaDetail = metaParts.length ? ' ('+metaParts.join(' · ')+')' : '';
    const tip = rtr('reader.tag.bundle_tip', { source: bundleSource })+metaDetail+' · '+artifactState;
    const tagClass = 'prov det focus-tag' + (isStt ? ' stt-tag' : '');
    tags.push('<span class="'+tagClass+'" title="'+esc(tip)+'">'+pdfLabel+'</span>');
  }
  if(isStt && !hasPresentation){
    const sttLang = (dc.stt_language || (dc.meta && dc.meta.stt_language) || '').trim();
    const tip = sttLang ? rtr('reader.tag.stt_lang', { lang: sttLang }) : rtr('reader.tag.stt');
    tags.push('<span class="prov det focus-tag stt-tag" title="'+esc(tip)+'"><span data-icon="mic"></span> STT</span>');
  }
  if(isCc && !hasPresentation){
    const capLang = (dc.caption_language || (dc.meta && dc.meta.caption_language) || '').trim();
    const tip = capLang ? rtr('reader.tag.cc_lang', { lang: capLang }) : rtr('reader.tag.cc');
    tags.push('<span class="prov det focus-tag cc-tag" title="'+esc(tip)+'"><span data-icon="captions"></span> CC</span>');
  }
  if(isVlm){
    const vlmCount = Number((dc.vlm_images_count !== undefined ? dc.vlm_images_count : (dc.meta && dc.meta.vlm_images_count)) || 0);
    const vlmModel = String((dc.vlm_model || (dc.meta && dc.meta.vlm_model)) || '').trim();
    const vlmLang = String((dc.vlm_language || (dc.meta && dc.meta.vlm_language)) || '').trim();
    let vlmLabel = rtr("reader.tag.vlm_label");
    if(vlmCount > 0) vlmLabel += ' (' + rtr('reader.tag.images', { count: vlmCount.toLocaleString() }) + ')';
    let vlmTip = vlmLang ? rtr('reader.tag.vlm_lang', { lang: vlmLang }) : rtr('reader.tag.vlm');
    if(vlmCount > 0) vlmTip += ' (' + rtr('reader.tag.images_transcribed', { count: vlmCount.toLocaleString() }) + ')';
    if(vlmModel) vlmTip += ' · ' + rtr('reader.tag.model', { model: vlmModel });
    tags.push('<span class="prov det focus-tag vlm-tag" title="'+esc(vlmTip)+'"><span data-icon="image"></span> '+esc(vlmLabel)+'</span>');
  }
  let truncTip = '';
  if(isAppTrunc && isRefTrunc) truncTip = rtr("reader.trunc.appendix_references");
  else if(isRefTrunc) truncTip = rtr("reader.trunc.references");
  else if(isAppTrunc) truncTip = rtr("reader.trunc.appendix");
  else if(isSttTrunc) truncTip = rtr("reader.trunc.stt");
  else if(isTrunc) truncTip = rtr("reader.trunc.limit");
  if(truncTip && origChars > 0 && rawChars > 0) truncTip += ' (' + rtr('reader.chars_cut', { orig: origChars.toLocaleString(), raw: rawChars.toLocaleString() }) + ')';
  const truncKind = (isAppTrunc && isRefTrunc) ? 'appendix-references' : (isRefTrunc ? 'references' : (isAppTrunc ? 'appendix' : (isSttTrunc ? 'stt' : (isTrunc ? 'limit' : ''))));
  const hasI18nT = typeof ClaireI18n !== 'undefined' && ClaireI18n && typeof ClaireI18n.t === 'function';
  if(isTrunc){
    let keptPartLabel = rtr('context.doc.source_kept_partial');
    if(origChars > 0 && rawChars > 0) keptPartLabel += ' (' + rtr('reader.chars_part', { raw: rawChars.toLocaleString(), orig: origChars.toLocaleString() }) + ')';
    else if(rawChars > 0) keptPartLabel += ' (' + rtr('reader.chars', { count: rawChars.toLocaleString() }) + ')';
    tags.push('<span class="prov det source-badge" data-source-badge="partial" data-trunc="'+esc(truncKind)+'" title="'+esc(truncTip)+'">'+esc(keptPartLabel)+'</span>');
  } else if(hasRawText){
    tags.push('<span class="prov det source-badge" data-source-badge="full">'+esc(rtr('context.doc.source_kept'))+'</span>');
  }
  const exModel = String(dc.extraction_model || '').trim(), exProvider = String(dc.extraction_provider || '').trim();
  // An agent client that sent no model name: the badge shows the name of the client.
  const exClient = exProvider === 'agent_client' && !exModel ? String(dc.extraction_client || '').trim() : '';
  const exModelLabel = exModel || (exProvider === 'agent_client' ? exClient : exProvider);
  if(exModelLabel){
    const modelTip = hasI18nT ? ClaireI18n.t(exClient ? 'context.doc.client_tip' : 'context.doc.model_tip') : '';
    tags.push('<span class="prov det model-badge" data-model-badge="'+(exClient ? 'client' : 'model')+'" title="'+esc(modelTip)+'">'+esc(exModelLabel)+'</span>');
  }
  if(tags.length) h+='<span class="docmeta-tags">'+tags.join(' ')+'</span>';
  else if(!showOrigin) return '';
  h+='</p>';
  return h;
}
const docMetaHeaderHtml = docMetaHtml;
function docBiblioHtml(dc){
  return '';
}
function getDocMetaMessages(dc){
  if(!dc) return [];
  if(typeof ClaireDocView !== 'undefined' && ClaireDocView && typeof ClaireDocView.getDocMetaMessages === 'function'){
    return ClaireDocView.getDocMetaMessages(dc, { t: rtr });
  }
  const messages = [];
  const isTrunc = !!(dc.raw_truncated || (dc.meta && dc.meta.raw_truncated));
  const isAppTrunc = isTrunc && !!(dc.appendix_truncated || (dc.meta && dc.meta.appendix_truncated));
  const isRefTrunc = isTrunc && !!(dc.references_truncated || (dc.meta && dc.meta.references_truncated));
  const isParserFallback = !!(dc.pdf_parser_fallback || (dc.meta && dc.meta.pdf_parser_fallback));
  const fallbackReason = (dc.pdf_parser_fallback_reason || (dc.meta && dc.meta.pdf_parser_fallback_reason) || rtr("reader.tag.parser_runtime_error"));
  const parserRequested = (dc.pdf_parser_requested || (dc.meta && dc.meta.pdf_parser_requested) || '');
  const parserUsed = (dc.pdf_parser_used || (dc.meta && dc.meta.pdf_parser_used) || '');
  const isEncodingFlaw = !!(dc.pdf_encoding_flaw_detected || (dc.meta && dc.meta.pdf_encoding_flaw_detected));
  const encodingFlaws = (dc.pdf_encoding_flaws || (dc.meta && dc.meta.pdf_encoding_flaws) || []);
  const isScanned = !!(dc.pdf_is_scanned || (dc.meta && dc.meta.pdf_is_scanned));
  const isStt = !!(dc.is_stt || (dc.meta && (dc.meta.is_stt || dc.meta.stt_applied || dc.meta.stt)));
  const isSttTrunc = isStt && !!(dc.stt_truncated || (dc.meta && dc.meta.stt_truncated) || isTrunc);
  const hasTranscript = !!(dc.has_transcript || (dc.meta && dc.meta.has_transcript));
  const isCc = !isStt && (hasTranscript || !!(dc.meta && (dc.meta.caption_status === 'available' || (dc.meta.transcript_source && dc.meta.transcript_source !== 'stt'))));
  const isVlm = !!(dc.vlm_transcribed || (dc.meta && dc.meta.vlm_transcribed));
  const presentation = dc.presentation_pdf || (dc.meta && dc.meta.presentation_pdf) || {};
  const isWebUrl = u => !!u && /^https?:\/\//i.test(String(u).trim());
  const hasPresentation = presentation.status === 'available' && isWebUrl(presentation.public_url);
  if(isParserFallback){
    const reqName = parserRequested ? (parserRequested === 'pypdfium2' ? 'PyPDFium2' : (parserRequested === 'pypdf' ? 'PyPDF' : (parserRequested === 'docling' ? 'Docling' : parserRequested))) : 'PyPDFium2';
    const usedName = parserUsed ? (parserUsed === 'pypdfium2' ? 'PyPDFium2' : (parserUsed === 'pypdf' ? 'PyPDF' : (parserUsed === 'docling' ? 'Docling' : parserUsed))) : 'PyPDF';
    const fallbackTitle = rtr('reader.tag.parser_fallback', { requested: reqName, used: usedName });
    messages.push(rtr('reader.tag.fallback_reason', { reason: fallbackReason }) + ' (' + fallbackTitle + ')');
  }
  if(isEncodingFlaw){
    const flawTxt = Array.isArray(encodingFlaws) && encodingFlaws.length ? encodingFlaws.join(', ') : rtr("reader.tag.encoding");
    messages.push(rtr('reader.tag.encoding_detail', { detail: flawTxt }));
  }
  if(isScanned) messages.push(rtr("reader.tag.scanned_tip"));
  if(hasPresentation){
    const pdfChars = Number(presentation.raw_chars || 0);
    const pdfParser = String(presentation.parser_used || '').trim();
    const artifactState = presentation.artifact_path ? rtr("reader.tag.artifact_kept") : rtr("reader.tag.artifact_unknown");
    const bundleSource = rtr(isStt ? 'reader.tag.bundle_stt' : 'reader.tag.bundle_cc');
    const metaParts = [];
    if(pdfChars > 0) metaParts.push(rtr('reader.chars', { count: pdfChars.toLocaleString() }));
    if(pdfParser) metaParts.push(pdfParser);
    if(presentation.parser_fallback) metaParts.push(rtr("reader.tag.docling_fallback"));
    const metaDetail = metaParts.length ? ' ('+metaParts.join(' · ')+')' : '';
    messages.push(rtr('reader.tag.bundle_tip', { source: bundleSource })+metaDetail+' · '+artifactState);
  }
  if(isStt && !hasPresentation){
    const sttLang = (dc.stt_language || (dc.meta && dc.meta.stt_language) || '').trim();
    messages.push(sttLang ? rtr('reader.tag.stt_lang', { lang: sttLang }) : rtr('reader.tag.stt'));
  }
  if(isCc && !hasPresentation){
    const capLang = (dc.caption_language || (dc.meta && dc.meta.caption_language) || '').trim();
    messages.push(capLang ? rtr('reader.tag.cc_lang', { lang: capLang }) : rtr('reader.tag.cc'));
  }
  if(isVlm){
    const vlmCount = Number((dc.vlm_images_count !== undefined ? dc.vlm_images_count : (dc.meta && dc.meta.vlm_images_count)) || 0);
    const vlmModel = String((dc.vlm_model || (dc.meta && dc.meta.vlm_model)) || '').trim();
    const vlmLang = String((dc.vlm_language || (dc.meta && dc.meta.vlm_language)) || '').trim();
    let msg = vlmLang ? rtr('reader.tag.vlm_lang', { lang: vlmLang }) : rtr('reader.tag.vlm');
    if(vlmCount > 0) msg += ' (' + rtr('reader.tag.images_transcribed', { count: vlmCount.toLocaleString() }) + ')';
    if(vlmModel) msg += ' · ' + rtr('reader.tag.model', { model: vlmModel });
    messages.push(msg);
  }
  const orig=(dc.orig_chars || (dc.meta && dc.meta.orig_chars) || dc.stt_orig_chars || (dc.meta && dc.meta.stt_orig_chars)) || 0;
  const raw=(dc.raw_chars || (dc.meta && dc.meta.raw_chars) || dc.stt_raw_chars || (dc.meta && dc.meta.stt_raw_chars)) || 0;
  let tip = '';
  if(isAppTrunc && isRefTrunc) tip = rtr("reader.trunc.appendix_references");
  else if(isRefTrunc) tip = rtr("reader.trunc.references");
  else if(isAppTrunc) tip = rtr("reader.trunc.appendix");
  else if(isSttTrunc) tip = rtr("reader.trunc.stt");
  else if(isTrunc) tip = rtr("reader.trunc.limit");
  if(tip){
    if(orig > 0 && raw > 0) tip += ' (' + rtr('reader.chars_cut', { orig: orig.toLocaleString(), raw: raw.toLocaleString() }) + ')';
    else if(raw > 0) tip += ' (' + rtr('reader.chars', { count: raw.toLocaleString() }) + ')';
    messages.push(tip);
  }
  return messages;
}
function docMetaMessageHtml(dc){
  if(!dc) return '';
  if(typeof ClaireDocView !== 'undefined' && ClaireDocView && typeof ClaireDocView.docMetaMessageHtml === 'function'){
    return ClaireDocView.docMetaMessageHtml(dc, { t: rtr });
  }
  const msgs = getDocMetaMessages(dc);
  if(!msgs.length) return '';
  return '<div class="docmeta-message-box">' + msgs.map(m => '<div>' + esc(m) + '</div>').join('') + '</div>';
}
const wsActiveRenditionByDoc = new Map();
let readerRailCtrl = null;
let readerSttCtrl = null;
let readerEntityMarksCtrl = null;

function hasApiProviderForReader(){
  return typeof hasApiProvider === 'function' ? hasApiProvider() : (!(window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.isApiProviderAvailable === 'function') || window.ClaireIngestDialogs.isApiProviderAvailable());
}

function bindReaderRegenButtons(root, docId){
  if(!root || typeof root.querySelectorAll !== 'function' || !docId) return;
  root.querySelectorAll('.doc-regen-btn[data-regen-kind]').forEach(btn => {
    btn.addEventListener('click', () => {
      if(!hasApiProviderForReader() || btn.disabled) return;
      const kind = btn.getAttribute('data-regen-kind');
      if(kind && typeof openRegen === 'function') openRegen(docId, kind);
    });
  });
}

function syncReaderApiControls(){
  const body = document.getElementById('rbody');
  if(!body) return;
  const avail = hasApiProviderForReader();
  const addBtn = body.querySelector('#ws-rendition-add-btn');
  if(addBtn){
    const addReason = rtr('reader.rendition.add_disabled_no_api');
    addBtn.disabled = !avail;
    if(!avail){
      addBtn.setAttribute('aria-disabled', 'true');
      addBtn.setAttribute('data-api-disabled', '1');
      addBtn.title = addReason;
      addBtn.setAttribute('aria-description', addReason);
    } else {
      addBtn.removeAttribute('aria-disabled');
      addBtn.removeAttribute('data-api-disabled');
      addBtn.removeAttribute('title');
      addBtn.removeAttribute('aria-description');
    }
  }
  const addOpts = body.querySelectorAll('#ws-rendition-popover [data-add-rendition]');
  addOpts.forEach(opt => {
    opt.disabled = !avail;
    if(!avail) opt.setAttribute('aria-disabled', 'true');
    else opt.removeAttribute('aria-disabled');
  });
  const regenReason = rtr('nav.ingest_disabled_no_api');
  body.querySelectorAll('.doc-regen-btn').forEach(btn => {
    btn.disabled = !avail;
    if(!avail){
      btn.setAttribute('aria-disabled', 'true');
      btn.setAttribute('data-api-disabled', '1');
      btn.title = regenReason;
      btn.setAttribute('aria-description', regenReason);
    } else {
      btn.removeAttribute('aria-disabled');
      btn.removeAttribute('data-api-disabled');
      btn.removeAttribute('title');
      btn.removeAttribute('aria-description');
    }
  });
}
if(typeof document !== 'undefined' && typeof document.addEventListener === 'function'){
  document.addEventListener('claire:api-provider-change', syncReaderApiControls);
}

function getWorkspaceRenditionView(dc){
  const renditions = (dc && Array.isArray(dc.renditions)) ? dc.renditions : [];
  const docId = (dc && dc.id) || '';
  const preferred = docId ? wsActiveRenditionByDoc.get(docId) : null;
  const activeEntry = (preferred && renditions.find(r => r && r.template === preferred)) || renditions.find(r => r && (r.is_primary || r.primary)) || renditions[0] || null;
  if(docId && activeEntry && activeEntry.template) wsActiveRenditionByDoc.set(docId, activeEntry.template);
  let viewDoc = dc;
  if(activeEntry && !activeEntry.is_primary && !activeEntry.primary){
    viewDoc = Object.assign({}, dc, {
      detail: activeEntry.detail || '',
      detail_format: activeEntry.detail_format || dc.detail_format || 'adoc',
      detail_html: activeEntry.detail_html || ''
    });
  }
  return { renditions: renditions, activeEntry: activeEntry, viewDoc: viewDoc };
}

async function addWorkspaceRendition(dc, template, addCtx){
  if(!dc || !dc.id || !template || !hasApiProviderForReader()) return;
  const allowRend = (typeof canCurate === 'function') ? canCurate() : (typeof canWrite === 'function' && canWrite());
  if(!allowRend) return;
  const kbRef = (typeof isSharedWorkspace === 'function' && isSharedWorkspace() && typeof currentKbNumber === 'function' && currentKbNumber()) ? currentKbNumber() : 'personal';
  const path = 'api/v1/kbs/' + encodeURIComponent(kbRef) + '/documents/' + encodeURIComponent(dc.id) + '/renditions';
  const url = (typeof rootUrl === 'function') ? rootUrl(path) : ('/' + path);
  const resp = await fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' }, body: JSON.stringify({ template: template }) });
  const data = await resp.json().catch(() => null);
  const item = data && data.rendition;
  if(resp.ok && item && (item.state === 'made' || item.state === 'existing')){
    wsActiveRenditionByDoc.set(dc.id, template);
    const docResp = await fetch(readerApiEndpoint('kb.document', { id: dc.id }), { credentials: 'same-origin' });
    const nextDc = await docResp.json().catch(() => null);
    if(docResp.ok && nextDc && !nextDc.error){
      if((typeof curReaderDoc !== 'undefined' && curReaderDoc === dc.id) || (typeof activeDoc !== 'undefined' && activeDoc === dc.id)){
        renderReader(nextDc);
        if(typeof activeDoc !== 'undefined' && activeDoc === dc.id && typeof renderDocPanel === 'function') renderDocPanel(nextDc);
      }
      return;
    }
    throw new Error('HTTP ' + docResp.status);
  }
  const err = (item && item.error) || (data && data.error && (data.error.message || data.error.code || data.error)) || String(resp.status);
  if(addCtx && typeof addCtx.setStatus === 'function'){
    addCtx.setStatus(rtr('reader.rendition.add_failed', { error: String(err) }), true);
  }
}

function renderReader(dc){
  if(!dc || typeof dc !== 'object') return;
  curReaderDocData=dc;
  if(dc && dc.title){
    document.title = dc.title + ' — Claire Bible';
  } else {
    document.title = rtr('reader.doc_title');
  }
  setReaderTitle(dc.title||rtr("home.recent.untitled"), dc.source_type);
  const reditBtn = document.getElementById('reditbtn');
  if(reditBtn){
    const allowTitleEdit = (typeof canCurate === 'function') ? canCurate() : (typeof canWrite === 'function' && canWrite());
    reditBtn.hidden = !allowTitleEdit;
    reditBtn.style.display = allowTitleEdit ? '' : 'none';
  }
  const rtools = document.querySelector('#reader .head .rtools');
  let rRemoveBtn = document.getElementById('rremovebtn');
  const showRemoveBtn = (typeof isSharedWorkspace === 'function' && isSharedWorkspace()) && (typeof canRemove === 'function' && canRemove());
  if(rtools && !rRemoveBtn && showRemoveBtn){
    rRemoveBtn = document.createElement('button');
    rRemoveBtn.type = 'button';
    rRemoveBtn.id = 'rremovebtn';
    rRemoveBtn.className = 'rremove app-menu-danger';
    rRemoveBtn.title = rtr('ws.kb.remove_contrib');
    rRemoveBtn.setAttribute('aria-label', rtr('ws.kb.remove_contrib'));
    rRemoveBtn.innerHTML = (window.ClaireIcons && window.ClaireIcons.svg('trash')) || '<span data-icon="trash"></span>';
    rRemoveBtn.addEventListener('click', () => {
      if(typeof openSharedDocRemove === 'function') openSharedDocRemove(curReaderDocData || curReaderDoc);
    });
    const ctxBtn = document.getElementById('rctxbtn');
    if(ctxBtn && ctxBtn.parentNode === rtools) rtools.insertBefore(rRemoveBtn, ctxBtn);
    else rtools.appendChild(rRemoveBtn);
  }
  if(rRemoveBtn){
    rRemoveBtn.hidden = !showRemoveBtn;
    rRemoveBtn.style.display = showRemoveBtn ? '' : 'none';
  }
  let h='';
  if(typeof isThemeWorkspace === 'function' && isThemeWorkspace() && dc.kb_number && typeof themeSourceKbBannerHtml === 'function'){
    h += themeSourceKbBannerHtml(dc.kb_number, dc.kb_label, 'read/' + encodeURIComponent(dc.id));
  }
  const body=document.getElementById('rbody');
  if(!body) return;
  const hasDocView = (typeof ClaireDocView !== 'undefined' && ClaireDocView && typeof ClaireDocView.renderBodyHtml === 'function');
  if(hasDocView){
    const canRegen = (typeof canMaintain === 'function') ? canMaintain() : (typeof canIngest === 'function' && canIngest());
    const canWriteRend = (typeof canCurate === 'function') ? canCurate() : (typeof canWrite === 'function' && canWrite());
    const { renditions, activeEntry, viewDoc } = getWorkspaceRenditionView(dc);
    const apiAvail = hasApiProviderForReader();
    const bodyOpts = { t: rtr, canRegen: canRegen, regenDisabled: !apiAvail, regenDisabledReason: rtr('nav.ingest_disabled_no_api') };
    // UDV1: provenance metadata & origin links
    h+=docMetaHtml(dc);
    // UDV3: Abstract callout (DQ1=A) + STT truncation banner + extra sources
    h+=ClaireDocView.renderAbstractHtml(viewDoc, bodyOpts);
    const isStt = !!(dc.is_stt || (dc.meta && (dc.meta.is_stt || dc.meta.stt_applied || dc.meta.stt)));
    const isSttTrunc = isStt && !!(dc.stt_truncated || (dc.meta && dc.meta.stt_truncated) || dc.raw_truncated || (dc.meta && dc.meta.raw_truncated));
    if(isSttTrunc){
      h+='<div class="stt-trunc-banner"><span data-icon="warning"></span> '+rtr('reader.banner.stt_trunc', { command: '<code>claire video-reprocess --doc-id '+esc(dc.id||'')+' --apply --full-content</code>' })+'</div>';
    }
    h+=extraSourcesHtml(dc);
    // UDV4 & UDV5: inline rendition bar (DQ2=A) + canonical body (no legacy 상세 heading)
    let bodyHtml = ClaireDocView.renderBodyHtml(viewDoc, bodyOpts);
    if(!dc.summary && !viewDoc.detail_html){
      bodyHtml = '<div class="doc-sec-head"><div class="doc-sec-label doc-rail-sec rsection">' + esc(rtr('reader.section.summary_detail')) + '</div></div>' + bodyHtml;
    }
    const missingRenditions = (canWriteRend && dc.can_add_renditions && Array.isArray(dc.missing_renditions)) ? dc.missing_renditions : [];
    if(renditions.length > 0){
      h+=ClaireDocView.renderRenditionSectionHtml({
        t: rtr,
        idPrefix: 'ws-',
        selectId: 'ws-rendition-select',
        addBtnId: 'ws-rendition-add-btn',
        addPopoverId: 'ws-rendition-popover',
        renditions: renditions,
        activeTemplate: activeEntry ? activeEntry.template : '',
        missingRenditions: missingRenditions,
        canAdd: canWriteRend && Boolean(dc.can_add_renditions) && missingRenditions.length > 0,
        addDisabled: !apiAvail,
        addDisabledReason: rtr('reader.rendition.add_disabled_no_api'),
        hasAddHandler: true,
        syncUrlQuery: false,
        bodyHtml: bodyHtml
      });
    } else {
      h+=bodyHtml;
    }
    body.innerHTML='<div class="doc-stage"><div class="doc-shell">'+h+'</div></div>';
    applyReadFS();
    body.scrollTop=0; body.scrollLeft=0;
    bindReaderRegenButtons(body, dc.id);
    if(renditions.length > 0){
      ClaireDocView.bindRenditionBar(body, {
        t: rtr,
        idPrefix: 'ws-',
        selectId: 'ws-rendition-select',
        addBtnId: 'ws-rendition-add-btn',
        addPopoverId: 'ws-rendition-popover',
        renditions: renditions,
        activeTemplate: activeEntry ? activeEntry.template : '',
        missingRenditions: missingRenditions,
        canAdd: canWriteRend && Boolean(dc.can_add_renditions) && missingRenditions.length > 0,
        addDisabled: !apiAvail,
        addDisabledReason: rtr('reader.rendition.add_disabled_no_api'),
        hasAddHandler: true,
        syncUrlQuery: false,
        onSelectLocal: (entry, ctx) => {
          if(!entry || !entry.template) return;
          wsActiveRenditionByDoc.set(dc.id, entry.template);
          const nextDoc = Object.assign({}, dc, {
            detail: entry.detail || '',
            detail_format: entry.detail_format || dc.detail_format || 'adoc',
            detail_html: entry.detail_html || ''
          });
          if(ctx && ctx.bodyEl){
            let nextBodyHtml = ClaireDocView.renderBodyHtml(nextDoc, bodyOpts);
            if(!dc.summary && !nextDoc.detail_html){
              nextBodyHtml = '<div class="doc-sec-head"><div class="doc-sec-label doc-rail-sec rsection">' + esc(rtr('reader.section.summary_detail')) + '</div></div>' + nextBodyHtml;
            }
            ctx.bodyEl.innerHTML = nextBodyHtml;
            ClaireDocView.enhanceDocumentBody(ctx.bodyEl, { t: rtr });
            bindReaderRegenButtons(ctx.bodyEl, dc.id);
            updateReaderRail();
            if(typeof applyEntityMarks === 'function') applyEntityMarks(dc);
          }
        },
        onAddRendition: async (template, addCtx) => {
          await addWorkspaceRendition(dc, template, addCtx);
        }
      });
    }
    ClaireDocView.enhanceDocumentBody(body, { t: rtr });
  } else {
    h+=docMetaHtml(dc);
    const isStt = !!(dc.is_stt || (dc.meta && (dc.meta.is_stt || dc.meta.stt_applied || dc.meta.stt)));
    const isSttTrunc = isStt && !!(dc.stt_truncated || (dc.meta && dc.meta.stt_truncated) || dc.raw_truncated || (dc.meta && dc.meta.raw_truncated));
    if(isSttTrunc){
      h+='<div class="stt-trunc-banner"><span data-icon="warning"></span> '+rtr('reader.banner.stt_trunc', { command: '<code>claire video-reprocess --doc-id '+esc(dc.id||'')+' --apply --full-content</code>' })+'</div>';
    }
    h+=extraSourcesHtml(dc);
    const canFallbackRegen = (typeof canMaintain === 'function') ? canMaintain() : (typeof canIngest === 'function' && canIngest());
    const fallbackDisAttr = hasApiProviderForReader() ? '' : (' disabled aria-disabled="true" data-api-disabled="1" title="'+esc(rtr('nav.ingest_disabled_no_api'))+'"');
    if(dc.summary){
      h+='<div class=rsection>' + rtr("reader.section.summary") + '</div><div class="doc-content">'+renderPlainText(dc.summary)+'</div>';
    }else if(dc.detail_html){
      h+='<div class=rsection>' + rtr("reader.section.summary") + '</div><div class="doc-content stt-trunc-banner" style="margin-top:.5em"><span data-icon="warning"></span> '+rtr('reader.banner.no_summary', { command: '<code>./cb-manuscript app regenerate '+esc(dc.id||'')+' --summary --apply</code>' })+
        (canFallbackRegen ? '<div style="margin-top:6px"><button type="button" class="sec doc-regen-btn" style="font-size:12px;padding:3px 8px;cursor:pointer"'+fallbackDisAttr+' onclick="openRegen('+jsArg(dc.id)+', \'summary\')"><span data-icon="repeat"></span> ' + rtr("reader.regen_summary") + '</button></div>' : '')+'</div>';
    }
    if(dc.detail_html){
      const cleanHtml=sanitizeDocHtml(dc.detail_html);
      h+='<div class="doc-content">'+cleanHtml+'</div>';
    }else if(dc.summary){
      h+='<div class="doc-content stt-trunc-banner" style="margin-top:.5em"><span data-icon="warning"></span> '+rtr('reader.banner.no_detail', { command: '<code>./cb-manuscript app regenerate '+esc(dc.id||'')+' --detail --apply</code>' })+
        (canFallbackRegen ? '<div style="margin-top:6px"><button type="button" class="sec doc-regen-btn" style="font-size:12px;padding:3px 8px;cursor:pointer"'+fallbackDisAttr+' onclick="openRegen('+jsArg(dc.id)+', \'detail\')"><span data-icon="repeat"></span> ' + rtr("reader.regen_detail") + '</button></div>' : '')+'</div>';
    }
    if(!dc.summary && !dc.detail_html){
      h+='<div class=rsection>' + rtr("reader.section.summary_detail") + '</div><div class="doc-content stt-trunc-banner" style="margin-top:.5em"><span data-icon="warning"></span> '+rtr('reader.banner.no_both', { command: '<code>./cb-manuscript app regenerate '+esc(dc.id||'')+' --all --apply</code>' })+
        (canFallbackRegen ? '<div style="margin-top:6px"><button type="button" class="sec doc-regen-btn" style="font-size:12px;padding:3px 8px;cursor:pointer"'+fallbackDisAttr+' onclick="openRegen('+jsArg(dc.id)+', \'all\')"><span data-icon="repeat"></span> ' + rtr("reader.regen_all") + '</button></div>' : '')+'</div>';
    }
    body.innerHTML=h; body.scrollTop=0; body.scrollLeft=0;
    applyMathRendering(body);
    setupReaderAccessibleBlocks(body);
  }
  document.getElementById('reader').setAttribute('aria-busy','false');
  updateReaderRail();
  if(typeof applyEntityMarks === 'function'){
    applyEntityMarks(dc);
  }
  if(typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function'){
    window.requestAnimationFrame(()=>{
      const act = document.activeElement;
      const inModal = act && typeof act.closest === 'function' && Boolean(act.closest('dialog, input, textarea, select'));
      if(!inModal && body && typeof body.focus === 'function'){
        try{ body.focus({preventScroll:true}); }catch(_){ body.focus(); }
      }
    });
  }
  if(typeof window.gtag === 'function' && dc && dc.id){
    try{
      window.gtag('event', 'page_view', {
        page_title: document.title,
        page_location: window.location.origin + '/doc/' + dc.id
      });
      window.gtag('event', 'select_content', {
        content_type: 'document',
        item_id: dc.id
      });
    }catch(_){}
  }
}

// --- 슬림 마름모 바 & 탄성 확장 헤딩 내비게이션 레일 제어 ---
let curRailHeadings = [];
let isRailPressing = false;
let railScrubFocusIdx = -1;

function _rClsAdd(el, c){ if(el && el.classList && el.classList.add) el.classList.add(c); else if(el && el.className!==undefined && !el.className.includes(c)) el.className = (el.className+' '+c).trim(); }
function _rClsRem(el, c){ if(el && el.classList && el.classList.remove) el.classList.remove(c); else if(el && el.className) el.className = el.className.replace(new RegExp('\b'+c+'\b','g'),'').trim(); }

function updateReaderRail(){
  const rbody = document.getElementById('rbody');
  const rail = document.getElementById('rrail');
  const track = document.getElementById('rrail-track');
  const fill = document.getElementById('rrail-fill');
  const diamonds = document.getElementById('rrail-diamonds');
  if(!rbody || !rail || !track || !fill || !diamonds) return;
  if(typeof ClaireDocView !== 'undefined' && ClaireDocView && typeof ClaireDocView.attachHeadingRail === 'function'){
    if(readerRailCtrl && readerRailCtrl._rbody === rbody && readerRailCtrl._rail === rail){
      readerRailCtrl.update();
    } else {
      readerRailCtrl = ClaireDocView.attachHeadingRail({
        scrollMode: 'container',
        contentRoot: rbody,
        scrollEl: rbody,
        railEl: rail,
        trackEl: track,
        fillEl: fill,
        diamondsEl: diamonds,
        minTotalScroll: 0,
        isActive: () => typeof centerView !== 'undefined' && centerView === 'reader'
      });
      if(readerRailCtrl){
        readerRailCtrl._rbody = rbody;
        readerRailCtrl._rail = rail;
      }
    }
    return;
  }

  const headingEls = rbody.querySelectorAll('.rsection, .doc-content h1, .doc-content h2, .doc-content h3, .doc-content h4');
  if(headingEls.length <= 1){
    _rClsRem(rail, 'visible');
    diamonds.replaceChildren();
    curRailHeadings = [];
    return;
  }

  _rClsAdd(rail, 'visible');
  curRailHeadings = Array.from(headingEls).map((el, idx) => {
    let tag = 'h2';
    if(el.classList.contains('rsection')) tag = 'rsec';
    else if(el.tagName === 'H1') tag = 'h1';
    else if(el.tagName === 'H2') tag = 'h2';
    else if(el.tagName === 'H3') tag = 'h3';
    else if(el.tagName === 'H4') tag = 'h4';

    return {
      el: el,
      tag: tag,
      title: el.innerText ? el.innerText.trim() : '',
      percent: 0,
      expandedPercent: 0
    };
  });

  function _getElTop(el){
    if(!el || !rbody) return 0;
    if(typeof el.getBoundingClientRect === 'function' && typeof rbody.getBoundingClientRect === 'function'){
      return el.getBoundingClientRect().top - rbody.getBoundingClientRect().top + (rbody.scrollTop || 0);
    }
    return (el.offsetParent === rbody) ? el.offsetTop : Math.max(0, (el.offsetTop || 0) - (rbody.offsetTop || 0));
  }

  function computeRailPositions(){
    const tScroll = rbody.scrollHeight - rbody.clientHeight;
    const count = curRailHeadings.length;
    curRailHeadings.forEach((item, idx) => {
      let ratio = 0;
      if(tScroll > 0){
        const topOffset = _getElTop(item.el);
        ratio = Math.max(0, Math.min(1, topOffset / tScroll));
      } else {
        ratio = count > 1 ? (idx / (count - 1)) : 0.5;
      }
      item.percent = ratio * 100;
      const uniform = count > 1 ? (idx / (count - 1)) * 96 + 2 : 50;
      item.expandedPercent = item.percent * 0.2 + uniform * 0.8;
    });
  }

  computeRailPositions();

  diamonds.replaceChildren();
  curRailHeadings.forEach((item, idx) => {
    const marker = document.createElement('div');
    marker.className = 'cb-diamond-marker cb-marker-' + item.tag;
    marker.style.top = item.percent + '%';
    marker.dataset.index = idx;
    marker.innerHTML = '<div class="cb-diamond-tooltip">' + esc(item.title) + '</div><div class="cb-diamond-shape"></div>';

    marker.addEventListener('click', (e) => {
      e.stopPropagation();
      rbody.scrollTo({ top: Math.max(0, _getElTop(item.el) - 12), behavior: 'smooth' });
    });

    diamonds.appendChild(marker);
  });

  function onRbodyScroll(){
    const top = rbody.scrollTop;
    const tScroll = rbody.scrollHeight - rbody.clientHeight;
    const ratio = tScroll > 0 ? top / tScroll : 0;
    const pct = Math.min(100, Math.max(0, Math.round(ratio * 100)));
    fill.style.height = pct + '%';

    let activeIdx = 0;
    const threshold = top + 80;
    for(let i = 0; i < curRailHeadings.length; i++){
      if(_getElTop(curRailHeadings[i].el) <= threshold){
        activeIdx = i;
      } else {
        break;
      }
    }

    const markers = diamonds.querySelectorAll('.cb-diamond-marker');
    markers.forEach((m, i) => {
      if(i === activeIdx){
        _rClsAdd(m, 'active');
      } else {
        _rClsRem(m, 'active');
      }
    });
  }

  rbody.onscroll = onRbodyScroll;
  onRbodyScroll();

  function startRailExpand(clientY){
    isRailPressing = true;
    _rClsAdd(rail, 'is-expanding');
    const markers = diamonds.querySelectorAll('.cb-diamond-marker');
    markers.forEach((m, idx) => {
      if(curRailHeadings[idx]){
        m.style.top = curRailHeadings[idx].expandedPercent + '%';
      }
    });
    updateScrub(clientY);
  }

  function updateScrub(clientY){
    if(!isRailPressing) return;
    const rect = track.getBoundingClientRect ? track.getBoundingClientRect() : { top: 0, height: 100 };
    const relY = clientY - rect.top;
    const ratio = Math.max(0, Math.min(1, relY / rect.height));
    const curPct = ratio * 100;

    let closestIdx = 0;
    let minDiff = 999;
    curRailHeadings.forEach((item, idx) => {
      const diff = Math.abs(item.expandedPercent - curPct);
      if(diff < minDiff){
        minDiff = diff;
        closestIdx = idx;
      }
    });
    railScrubFocusIdx = closestIdx;

    const markers = diamonds.querySelectorAll('.cb-diamond-marker');
    markers.forEach((m, idx) => {
      if(idx === railScrubFocusIdx){
        _rClsAdd(m, 'scrub-focus');
      } else {
        _rClsRem(m, 'scrub-focus');
      }
    });
  }

  function endRailExpand(){
    if(!isRailPressing) return;
    isRailPressing = false;
    _rClsRem(rail, 'is-expanding');

    if(railScrubFocusIdx >= 0 && curRailHeadings[railScrubFocusIdx]){
      rbody.scrollTo({ top: Math.max(0, _getElTop(curRailHeadings[railScrubFocusIdx].el) - 12), behavior: 'smooth' });
    }

    const markers = diamonds.querySelectorAll('.cb-diamond-marker');
    markers.forEach((m, idx) => {
      _rClsRem(m, 'scrub-focus');
      if(curRailHeadings[idx]){
        m.style.top = curRailHeadings[idx].percent + '%';
      }
    });
    railScrubFocusIdx = -1;
  }

  if(!rail._boundEvents){
    rail._boundEvents = true;
    rail.addEventListener('mousedown', (e) => {
      e.preventDefault();
      startRailExpand(e.clientY);
    });
    window.addEventListener('mousemove', (e) => {
      if(isRailPressing) updateScrub(e.clientY);
    });
    window.addEventListener('mouseup', () => {
      endRailExpand();
    });

    rail.addEventListener('touchstart', (e) => {
      if(e.touches.length > 0) startRailExpand(e.touches[0].clientY);
    }, { passive: true });
    window.addEventListener('touchmove', (e) => {
      if(isRailPressing && e.touches.length > 0) updateScrub(e.touches[0].clientY);
    }, { passive: true });
    window.addEventListener('touchend', () => {
      endRailExpand();
    });

    window.addEventListener('resize', () => {
      if(typeof centerView !== 'undefined' && centerView === 'reader') updateReaderRail();
    });
    window.addEventListener('orientationchange', () => {
      setTimeout(() => {
        if(typeof centerView !== 'undefined' && centerView === 'reader') updateReaderRail();
      }, 200);
    });
  }
}

// --- STT 전사 열기 모달 뷰어 제어 ---
function getReaderSttCtrl(){
  if(readerSttCtrl) return readerSttCtrl;
  if(typeof ClaireDocView === 'undefined' || !ClaireDocView || typeof ClaireDocView.createSttModalController !== 'function') return null;
  readerSttCtrl = ClaireDocView.createSttModalController({
    t: rtr,
    modalEl: typeof document !== 'undefined' ? document.getElementById('sttmodal') : null
  });
  return readerSttCtrl;
}

function openSttReader(docId){
  const did = docId || curReaderDoc || (curReaderDocData && curReaderDocData.id);
  if(!did && !curReaderDocData) return;
  const ctrl = getReaderSttCtrl();
  if(!ctrl) return;
  if(curReaderDocData && (!docId || curReaderDocData.id === docId) && (curReaderDocData.stt_transcript || curReaderDocData.transcript_segments)){
    ctrl.open(curReaderDocData);
  } else if(typeof isThemeWorkspace === 'function' && isThemeWorkspace()){
    const meta = (typeof findThemeDocMeta === 'function') ? findThemeDocMeta(did) : null;
    const kbNum = (meta && meta.kb_number) ? String(meta.kb_number) : '';
    if(!kbNum){ alert(rtr('reader.stt.load_failed', { error: rtr('ws.reader.not_found') })); return; }
    const docUrl = (typeof rootUrl === 'function' ? rootUrl : (p => '/' + String(p || '').replace(/^\/+/, '')))('kb/' + encodeURIComponent(kbNum) + '/document?id=' + encodeURIComponent(did));
    fetch(docUrl).then(r=>r.json()).then(dc=>{
      ctrl.open(dc);
    }).catch(e=>{
      alert(rtr('reader.stt.load_failed', { error: e }));
    });
  } else {
    fetch(readerApiEndpoint('kb.document', { id: did })).then(r=>r.json()).then(dc=>{
      ctrl.open(dc);
    }).catch(e=>{
      alert(rtr('reader.stt.load_failed', { error: e }));
    });
  }
}

function closeSttReader(){
  const ctrl = getReaderSttCtrl();
  if(ctrl) ctrl.close();
}

function renderSttLines(){
  const ctrl = getReaderSttCtrl();
  if(ctrl) ctrl.renderLines();
}

function filterSttLines(val){
  const ctrl = getReaderSttCtrl();
  if(ctrl) ctrl.filter(val);
}

function copyTimestamp(ts){
  const ctrl = getReaderSttCtrl();
  if(ctrl) ctrl.copyTimestamp(ts);
}

function copySttText(withTs){
  const ctrl = getReaderSttCtrl();
  if(ctrl) ctrl.copy(withTs);
}

// [동일 주제 출처 병합, docs/implementation/EXPANSION.md] 이 문서에 흡수된 부가 출처 목록(원문 링크 계보).
function extraSourcesHtml(dc){
  if(typeof ClaireDocView !== 'undefined' && ClaireDocView && typeof ClaireDocView.extraSourcesHtml === 'function'){
    return ClaireDocView.extraSourcesHtml(dc, { t: rtr });
  }
  const es=dc.extra_sources||[];
  if(!es.length) return '';
  return '<div class=rsection>'+rtr('reader.merged_sources', { count: es.length })+'</div><ul class=srclist>'+
    es.map(s=>(/^https?:\/\//i.test(String(s.url||'').trim())
      ? '<li><a href="'+esc(String(s.url).trim())+'" target=_blank rel=noopener>'+esc(s.title||s.url||'')+'</a></li>'
      : '<li>'+esc(s.title||s.url||'')+'</li>')).join('')+'</ul>';
}
function closeReader(focus=false){
  if(typeof window !== 'undefined' && window.history && window.history.state && window.history.state.modal === 'reader' && !isPoppingHistory){
    window.history.back();
    return;
  }
  document.title = typeof HOME_TITLE !== 'undefined' ? HOME_TITLE : rtr('home.title');
  hideNodePop();
  if(typeof clearEntityMarks === 'function'){
    clearEntityMarks();
  }
  const r=document.getElementById('reader');
  r.classList.remove('open'); r.setAttribute('aria-hidden','true'); r.setAttribute('aria-busy','false');
  document.body.classList.remove('reader-open');
  setReaderBackgroundInert(false); syncWorkspaceLayout();
  if(typeof centerView !== 'undefined' && centerView === 'reader' && typeof setCenterView === 'function' && !(typeof homeEntryActive !== 'undefined' && homeEntryActive)){
    setCenterView('graph');
  }
  const sb=document.getElementById('sharebox'); if(sb) sb.className='sharebox';
  let target=readerReturnFocus && readerReturnFocus.isConnected ? readerReturnFocus : null;
  if(!target && readerReturnDocId){
    target=[...document.querySelectorAll('[data-read-doc]')].find(el=>el.dataset.readDoc===readerReturnDocId);
  }
  if(!target) target=mobileMQ.matches ? (paneTabs[activePane] || document.getElementById('docs')) : document.getElementById('palettetrigger');
  readerReturnFocus=null; readerReturnDocId=null;
  replaceAppHistory({ modal: getActiveModalName() });
  if(focus && target) requestAnimationFrame(()=>target.focus());
  else requestAnimationFrame(()=>{ if(target) target.focus(); });
  if(typeof window.gtag === 'function'){
    try{
      window.gtag('event', 'page_view', {
        page_title: document.title,
        page_location: window.location.origin + '/'
      });
    }catch(_){}
  }
}

// --- 문서 공유 핫링크 — 세션 토큰(nginx 통과)과 별개의, 이 문서만 여는 읽기전용 링크 ---
// POST /share sets link access of the document and gives its permalink (/silvercord/{token}).
async function editDocTitle(){
  const allowTitleEdit = (typeof canCurate === 'function') ? canCurate() : canWrite();
  if(!allowTitleEdit || !curReaderDoc) return;
  const current = (curReaderDocData && curReaderDocData.title && curReaderDocData.title !== rtr('home.recent.untitled')) ? curReaderDocData.title : '';
  const newTitle = prompt(rtr("reader.new_title"), current);
  if(newTitle === null) return;
  const trimmed = newTitle.trim();
  try{
    const r = await fetch(readerApiEndpoint('kb.documentTitle'), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id: curReaderDoc, title: trimmed})
    });
    if(r.status === 401 || r.status === 404){
      expireWriteAccess();
      alert(rtr("ws.common.session_expired_or_denied"));
      return;
    }
    if(!r.ok){
      const err = await r.json().catch(()=>({}));
      alert(rtr('reader.title_failed', { reason: err.detail || err.error || ('HTTP ' + r.status) }));
      return;
    }
    const d = await r.json();
    const updatedTitle = d.title || rtr("home.recent.untitled");
    if(curReaderDocData) curReaderDocData.title = d.title;
    setReaderTitle(updatedTitle, curReaderDocData ? curReaderDocData.source_type : '');
    const dc = allDocs && allDocs.find(x => x.id === curReaderDoc);
    if(dc){
      dc.title = d.title;
      renderDocs(document.getElementById('docq') ? document.getElementById('docq').value : '');
    }
  }catch(e){
    alert(rtr('reader.title_failed', { reason: String(e) }));
  }
}
async function shareDoc(){
  if(!curReaderDoc) return;
  const sb=document.getElementById('sharebox');
  if(!sb) return;
  sb.className='sharebox on'; sb.innerHTML='<span class=pt>' + rtr("reader.share.making") + '</span>';
  try{
    const shareUrl = (typeof isThemeWorkspace === 'function' && isThemeWorkspace() && curReaderDocData && curReaderDocData.kb_number)
      ? (typeof rootUrl === 'function' ? rootUrl : (p => '/' + String(p || '').replace(/^\/+/, '')))('kb/' + encodeURIComponent(curReaderDocData.kb_number) + '/share')
      : readerApiEndpoint('kb.share');
    const r = (typeof isThemeWorkspace === 'function' && isThemeWorkspace() && curReaderDocData && curReaderDocData.kb_number)
      ? await fetch(shareUrl, {method:'POST',headers:{'Content-Type':'application/json'}, body:JSON.stringify({doc_id:curReaderDoc})})
      : await fetch(readerApiEndpoint('kb.share'),{method:'POST',headers:{'Content-Type':'application/json'}, body:JSON.stringify({doc_id:curReaderDoc})});
    if(r.status===401||r.status===404){
      if(typeof canWrite === 'function' && canWrite()){
        if(typeof expireWriteAccess === 'function') expireWriteAccess();
        sb.innerHTML='<span class=pt>' + rtr("ws.common.session_expired") + '</span>';
      } else {
        sb.innerHTML='<span class=pt>' + rtr("reader.share.unavailable") + '</span>';
      }
      return;
    }
    const d=await r.json();
    if(d.error||!d.path){ sb.innerHTML='<span class=pt>'+esc(rtr('reader.share.failed', { reason: d.error || rtr('reader.pres.unknown') }))+'</span>'; return; }
    const url=location.origin+d.path;
    let copied=false;
    try{
      if(navigator.clipboard && navigator.clipboard.writeText){
        await navigator.clipboard.writeText(url);
        copied=true;
      }
    }catch(_){}
    if(typeof window.gtag === 'function' && curReaderDoc){
      try{ window.gtag('event', 'share', { method: 'link', content_type: 'document', item_id: curReaderDoc }); }catch(_){}
    }
    sb.innerHTML='<input id="shareurl" readonly value="'+esc(url)+'" onclick="this.select()"/>'+
      '<button onclick="copyShare()">'+(copied?rtr("reader.copied"):rtr("reader.copy"))+'</button>';
  }catch(e){ sb.innerHTML='<span class=pt>'+esc(rtr('reader.share.failed', { reason: String(e) }))+'</span>'; }
}
function copyShare(){
  const i=document.getElementById('shareurl'); if(!i) return;
  i.select();
  const markCopied = () => { const b=document.querySelector('#sharebox button'); if(b) b.textContent=rtr("reader.copied"); };
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(i.value).then(markCopied).catch(()=>{
      try{ document.execCommand('copy'); markCopied(); }catch(_){}
    });
  } else {
    try{ document.execCommand('copy'); markCopied(); }catch(_){}
  }
}

function updatePresentationView(docId){
  const targetId = docId || (typeof curReaderDoc !== 'undefined' && curReaderDoc) ||
                   (typeof activeDoc !== 'undefined' && activeDoc) ||
                   (typeof allDocs !== 'undefined' && allDocs && allDocs.length ? allDocs[0].id : null);
  const wrap = document.getElementById('presentationwrap');
  const frame = document.getElementById('presentation-frame');
  const empty = document.getElementById('presentation-empty');
  const emptyTitle = document.getElementById('presentation-empty-title');
  const emptyMsg = document.getElementById('presentation-empty-msg');
  const genBtn = document.getElementById('presentation-gen-btn');
  const titleEl = document.getElementById('presentation-title');
  const toolsEl = document.getElementById('presentationtools');
  const sharebox = document.getElementById('presentation-sharebox');
  if(!wrap || !frame) return;

  if(sharebox){ sharebox.className = 'sharebox'; sharebox.replaceChildren(); }

  if(typeof isPresentationEnabledForActiveTheme === 'function' && !isPresentationEnabledForActiveTheme()){
    if(titleEl) titleEl.textContent = rtr("reader.pres.off_title");
    if(toolsEl) toolsEl.style.display = 'none';
    const coordsEl = document.getElementById('presentation-coords');
    if(coordsEl) coordsEl.textContent = '';
    frame.removeAttribute('data-doc-id');
    frame.src = 'about:blank';
    if(empty) empty.style.display = 'flex';
    if(frame) frame.style.display = 'none';
    if(emptyTitle) emptyTitle.textContent = rtr("reader.pres.off");
    if(emptyMsg) emptyMsg.textContent = rtr("reader.pres.off_msg");
    if(genBtn) genBtn.style.display = 'none';
    return;
  }

  if(!targetId){
    if(titleEl) titleEl.textContent = rtr("ws.reader.select_doc");
    if(toolsEl) toolsEl.style.display = 'none';
    const coordsEl = document.getElementById('presentation-coords');
    if(coordsEl) coordsEl.textContent = '';
    frame.removeAttribute('data-doc-id');
    frame.src = 'about:blank';
    if(empty) empty.style.display = 'flex';
    if(frame) frame.style.display = 'none';
    if(emptyTitle) emptyTitle.textContent = rtr("ws.reader.select_doc");
    if(emptyMsg) emptyMsg.textContent = rtr("reader.pres.select_msg");
    if(genBtn) genBtn.style.display = 'none';
    return;
  }

  const dc = (typeof allDocs !== 'undefined' && allDocs && allDocs.find(d => d.id === targetId)) ||
             (typeof curReaderDocData !== 'undefined' && curReaderDocData && curReaderDocData.id === targetId ? curReaderDocData : null);

  if(titleEl){
    titleEl.textContent = dc ? (dc.title || rtr("reader.untitled")) : rtr("ws.list.docs_loading");
  }

  if(dc && dc.has_presentation === false){
    if(toolsEl) toolsEl.style.display = 'none';
    const coordsEl = document.getElementById('presentation-coords');
    if(coordsEl) coordsEl.textContent = '';
    frame.removeAttribute('data-doc-id');
    frame.src = 'about:blank';
    if(empty) empty.style.display = 'flex';
    if(frame) frame.style.display = 'none';
    if(emptyTitle) emptyTitle.textContent = rtr("reader.pres.not_made");
    if(emptyMsg) emptyMsg.textContent = rtr("reader.pres.can_make");
    if(genBtn){
      const canGenPres = (typeof canMaintain === 'function') ? canMaintain() : (typeof canWrite === 'function' && canWrite());
      genBtn.style.display = canGenPres ? 'inline-block' : 'none';
      genBtn.textContent = rtr("ws.presentation.generate");
      genBtn.disabled = false;
    }
    return;
  }

  if(toolsEl){
    toolsEl.style.display = 'flex';
  }
  if(empty) empty.style.display = 'none';
  if(frame) frame.style.display = 'block';
  const targetUrl = '/p/presentation?id=' + encodeURIComponent(targetId) + readerKbQuery() + '&embed=true';
  if(frame.getAttribute('data-doc-id') !== targetId){
    frame.setAttribute('data-doc-id', targetId);
    frame.src = targetUrl;
    frame.onload = function(){
      // The deck is on another origin (usercontent host or sandbox, security review XSS-1): the workspace talks to it only with postMessage.
      postPresentationMessage(frame, {type: 'cb-theme-change', theme: document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light'});
      syncPresentationCoords();
    };
  } else {
    syncPresentationCoords();
  }
}

function postPresentationMessage(frame, message){
  if(!frame || !frame.contentWindow) return;
  try { frame.contentWindow.postMessage(message, '*'); }catch(_){}
}

function syncPresentationCoords(){
  // The HUD of the deck answers with 'cb-slidechanged' (listener below).
  postPresentationMessage(document.getElementById('presentation-frame'), {type: 'cb-command', command: 'coords'});
}

function presentationSpeaker(){
  postPresentationMessage(document.getElementById('presentation-frame'), {type: 'cb-command', command: 'speaker'});
}

function presentationOverview(){
  postPresentationMessage(document.getElementById('presentation-frame'), {type: 'cb-command', command: 'overview'});
}

function presentationDownloadPdf(){
  if(typeof canWrite === 'function' && !canWrite()){
    alert(rtr("reader.pres.pdf_owner_only"));
    return;
  }
  const targetId = (typeof curReaderDoc !== 'undefined' && curReaderDoc) ||
                   (typeof activeDoc !== 'undefined' && activeDoc);
  if(!targetId) return;

  const btn = document.getElementById('presentation-download-btn');
  if(btn) btn.disabled = true;

  let printFrame = document.getElementById('presentation-print-frame');
  if(!printFrame){
    printFrame = document.createElement('iframe');
    printFrame.id = 'presentation-print-frame';
    printFrame.style.position = 'fixed';
    printFrame.style.right = '0';
    printFrame.style.bottom = '0';
    printFrame.style.width = '0';
    printFrame.style.height = '0';
    printFrame.style.border = '0';
    printFrame.style.opacity = '0.01';
    printFrame.style.pointerEvents = 'none';
    document.body.appendChild(printFrame);
  }

  const printUrl = '/p/presentation?id=' + encodeURIComponent(targetId) + readerKbQuery() + '&print-pdf&embed=true';
  printFrame.src = printUrl;

  // The deck is on another origin: the HUD of the deck prints itself when reveal.js is ready.
  printFrame.onload = () => {
    postPresentationMessage(printFrame, {type: 'cb-command', command: 'print'});
    if(btn) btn.disabled = false;
  };
}

async function presentationShare(){
  if(typeof isPresentationEnabledForActiveTheme === 'function' && !isPresentationEnabledForActiveTheme()){
    alert(rtr("reader.pres.off_db"));
    return;
  }
  const targetId = (typeof curReaderDoc !== 'undefined' && curReaderDoc) ||
                   (typeof activeDoc !== 'undefined' && activeDoc);
  if(!targetId) return;
  const sb = document.getElementById('presentation-sharebox');
  if(!sb) return;
  sb.className = 'sharebox on';
  sb.innerHTML = '<span class="pt">' + rtr("reader.share.making") + '</span>';
  try{
    const r = await fetch(readerApiEndpoint('kb.share'), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({doc_id: targetId})
    });
    if(r.status === 401 || r.status === 404){
      if(typeof canWrite === 'function' && canWrite()){
        if(typeof expireWriteAccess === 'function') expireWriteAccess();
        sb.innerHTML = '<span class="pt">' + rtr("ws.common.session_expired") + '</span>';
      } else {
        sb.innerHTML = '<span class="pt">' + rtr("reader.share.unavailable") + '</span>';
      }
      return;
    }
    const d = await r.json();
    if(d.error || !d.path){
      sb.innerHTML = '<span class="pt">' + esc(rtr('reader.share.failed', { reason: d.error || rtr('reader.pres.unknown') })) + '</span>';
      return;
    }
    const token = d.token || (d.path.includes('s=') ? d.path.split('s=')[1] : '');
    const url = token
      ? location.origin + '/p/presentation?s=' + encodeURIComponent(token)
      : location.origin + '/p/presentation?id=' + encodeURIComponent(targetId) + readerKbQuery();
    let copied = false;
    try {
      if(navigator.clipboard && navigator.clipboard.writeText){
        await navigator.clipboard.writeText(url);
        copied = true;
      }
    }catch(_){}
    if(typeof window.gtag === 'function'){
      try{ window.gtag('event', 'share', { method: 'link', content_type: 'presentation', item_id: targetId }); }catch(_){}
    }
    sb.innerHTML = '<input id="pres-shareurl" readonly value="' + esc(url) + '" onclick="this.select()"/>' +
      '<button onclick="copyPresentationShare()">' + (copied ? rtr("reader.copied") : rtr("reader.copy")) + '</button>';
  }catch(e){
    sb.innerHTML = '<span class="pt">' + esc(rtr('reader.share.failed', { reason: String(e) })) + '</span>';
  }
}

function copyPresentationShare(){
  const i = document.getElementById('pres-shareurl');
  if(!i) return;
  i.select();
  const markCopied = () => {
    const b = document.querySelector('#presentation-sharebox button');
    if(b) b.textContent = rtr("reader.copied");
  };
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(i.value).then(markCopied).catch(()=>{
      try { document.execCommand('copy'); markCopied(); }catch(_){}
    });
  } else {
    try { document.execCommand('copy'); markCopied(); }catch(_){}
  }
}

function presentationFullscreen(){
  const wrap = document.getElementById('presentationwrap');
  if(!wrap) return;
  if(!document.fullscreenElement){
    wrap.requestFullscreen().catch(()=>{});
  } else {
    document.exitFullscreen().catch(()=>{});
  }
}

if(typeof window !== 'undefined'){
  window.addEventListener('message', function(e) {
    const presFrame = document.getElementById('presentation-frame');
    if (presFrame && e.source === presFrame.contentWindow && e.data && e.data.type === 'cb-slidechanged') {
      const coordsEl = document.getElementById('presentation-coords');
      if (coordsEl && e.data.coords) {
        coordsEl.textContent = e.data.coords;
      }
    }
  });
}

let presPollTimer = null;
let presPollTargetId = null;

function stopPresentationPolling(){
  if(presPollTimer){
    clearTimeout(presPollTimer);
    presPollTimer = null;
  }
  presPollTargetId = null;
}

function _onPresentationReady(targetId){
  if(typeof curReaderDocData !== 'undefined' && curReaderDocData && curReaderDocData.id === targetId){
    curReaderDocData.has_presentation = true;
  }
  const dc = typeof allDocs !== 'undefined' && allDocs && allDocs.find(d => d.id === targetId);
  if(dc) dc.has_presentation = true;
  const frame = document.getElementById('presentation-frame');
  // Avoid re-triggering reload if the frame already loaded this presentation
  if(frame && (frame.getAttribute('data-doc-id') !== targetId || !frame.src || frame.src === 'about:blank' || !frame.src.includes(encodeURIComponent(targetId)))){
    frame.removeAttribute('data-doc-id');
  }
  updatePresentationView(targetId);
}

async function generatePresentationForCurrentDoc(){
  const canGenPres = (typeof canMaintain === 'function') ? canMaintain() : (typeof canWrite === 'function' && canWrite());
  if(!canGenPres) return;
  if(typeof isPresentationEnabledForActiveTheme === 'function' && !isPresentationEnabledForActiveTheme()){
    alert(rtr("reader.pres.off_db"));
    return;
  }
  const targetId = (typeof curReaderDoc !== 'undefined' && curReaderDoc) ||
                   (typeof activeDoc !== 'undefined' && activeDoc);
  if(!targetId) return;
  const genBtn = document.getElementById('presentation-gen-btn');
  const emptyMsg = document.getElementById('presentation-empty-msg');
  if(genBtn){
    genBtn.disabled = true;
    genBtn.textContent = rtr("reader.pres.making");
  }
  if(emptyMsg) emptyMsg.textContent = rtr("reader.pres.requesting");

  stopPresentationPolling();

  const startTime = Date.now();

  try {
    const res = await fetch(readerApiEndpoint('kb.documentPresentationGenerate', { id: targetId, wait: 'false' }), { method: 'POST' });
    const data = await res.json().catch(() => ({}));

    if(res.status === 200 && data.status === 'ready'){
      _onPresentationReady(targetId);
      return;
    }

    if(res.status === 202 || res.status === 200){
      if(emptyMsg) emptyMsg.textContent = rtr('reader.pres.writing', { seconds: 0 });
      presPollTargetId = targetId;

      const pollStep = async () => {
        if(presPollTargetId !== targetId) return;
        const elapsed = Math.round((Date.now() - startTime) / 1000);
        if(elapsed > 120){
          stopPresentationPolling();
          if(emptyMsg) emptyMsg.textContent = rtr("reader.pres.timeout");
          if(genBtn){
            genBtn.disabled = false;
            genBtn.textContent = rtr("ws.common.retry");
          }
          return;
        }

        try {
          const pollRes = await fetch(readerApiEndpoint('kb.documentPresentation', { id: targetId }));
          if(presPollTargetId !== targetId) return;
          if(!pollRes.ok){
            presPollTimer = setTimeout(pollStep, 2500);
            return;
          }
          const pollData = await pollRes.json();
          if(presPollTargetId !== targetId) return;

          if(pollData.status === 'ready'){
            stopPresentationPolling();
            _onPresentationReady(targetId);
          } else if(pollData.status === 'failed'){
            stopPresentationPolling();
            if(emptyMsg) emptyMsg.textContent = rtr('reader.pres.failed', { reason: pollData.error_message || rtr('reader.pres.unknown') });
            if(genBtn){
              genBtn.disabled = false;
              genBtn.textContent = rtr("ws.common.retry");
            }
          } else {
            if(emptyMsg) emptyMsg.textContent = rtr('reader.pres.writing', { seconds: elapsed });
            presPollTimer = setTimeout(pollStep, 2500);
          }
        } catch(_pollErr){
          if(presPollTargetId === targetId){
            presPollTimer = setTimeout(pollStep, 2500);
          }
        }
      };

      presPollTimer = setTimeout(pollStep, 2500);
    } else {
      if(emptyMsg) emptyMsg.textContent = rtr('reader.pres.failed', { reason: data.error || rtr('reader.pres.try_later') });
      if(genBtn){
        genBtn.disabled = false;
        genBtn.textContent = rtr("ws.common.retry");
      }
    }
  } catch(e) {
    if(emptyMsg) emptyMsg.textContent = rtr('reader.pres.network_error', { error: e });
    if(genBtn){
      genBtn.disabled = false;
      genBtn.textContent = rtr("ws.common.retry");
    }
  }
}

function openDocPresentation(docId){
  const targetId = docId || (typeof curReaderDoc !== 'undefined' && curReaderDoc) ||
                (typeof curReaderDocData !== 'undefined' && curReaderDocData && curReaderDocData.id);
  if(targetId){
    curReaderDoc = targetId;
    activeDoc = targetId;
  }
  setCenterView('presentation');
  updatePresentationView(targetId);
}

// --- Reader Text Entity Marks (HW-5) ---
function isEntityMarksExcluded(){
  if(typeof window === 'undefined') return true;
  if(window.location && window.location.search && (window.location.search.includes('s=') || window.location.pathname.startsWith('/p/'))) return true;
  if(document.body && document.body.classList && document.body.classList.contains('shared-page')) return true;
  return false;
}

function getReaderEntityMarksCtrl(){
  if(readerEntityMarksCtrl) return readerEntityMarksCtrl;
  if(typeof ClaireDocView === 'undefined' || !ClaireDocView || typeof ClaireDocView.createEntityMarksController !== 'function') return null;
  readerEntityMarksCtrl = ClaireDocView.createEntityMarksController({
    t: rtr,
    getLegendEl: () => document.getElementById('rlegend'),
    isExcluded: isEntityMarksExcluded,
    respectPreference: true,
    onHoverEntity: (entityId) => {
      if(typeof window.setEntityHoverHighlight === 'function') window.setEntityHoverHighlight(entityId);
      else if(readerEntityMarksCtrl) readerEntityMarksCtrl.setHover(entityId);
    },
    onClearHover: () => {
      if(typeof window.clearEntityHoverHighlight === 'function') window.clearEntityHoverHighlight();
      else if(readerEntityMarksCtrl) readerEntityMarksCtrl.clearHover();
    },
    onClickEntity: (entityId) => {
      if(typeof selectDocEntity === 'function') selectDocEntity(entityId);
      else if(typeof loadNode === 'function') loadNode(entityId, true, false);
    }
  });
  return readerEntityMarksCtrl;
}

function clearEntityMarks(){
  const ctrl = getReaderEntityMarksCtrl();
  if(ctrl){
    ctrl.clear();
    return;
  }
  if(typeof CSS !== 'undefined' && CSS.highlights){
    CSS.highlights.delete('claire-entity');
    CSS.highlights.delete('claire-entity-hover');
  }
}

function applyEntityMarks(dc){
  const ctrl = getReaderEntityMarksCtrl();
  const body = document.getElementById('rbody');
  if(!ctrl || !body) return;
  ctrl.apply(body, dc && Array.isArray(dc.nodes) ? dc.nodes : []);
}

function setReaderEntityMarkHover(entityId){
  const ctrl = getReaderEntityMarksCtrl();
  if(ctrl) ctrl.setHover(entityId);
}

function clearReaderEntityMarkHover(){
  const ctrl = getReaderEntityMarksCtrl();
  if(ctrl) ctrl.clearHover();
}

// --- Global Export & Namespace ---
const ClaireReader = {
  applyEntityMarks,
  clearEntityMarks,
  setReaderEntityMarkHover,
  clearReaderEntityMarkHover,
  openReader,
  closeReader,
  applyReadFS,
  setReadFS,
  toggleReadFont,
  updateReaderRail,
  openSttReader,
  closeSttReader,
  renderSttLines,
  filterSttLines,
  copyTimestamp,
  copySttText,
  editDocTitle,
  shareDoc,
  copyShare,
  openDocPresentation,
  updatePresentationView,
  generatePresentationForCurrentDoc,
  presentationDownloadPdf,
  presentationPrintPdf: presentationDownloadPdf,
  docMetaHtml,
  docMetaHeaderHtml: docMetaHtml,
  docBiblioHtml,
  docMetaMessageHtml,
  getDocMetaMessages,
  renderReader,
  setCenterView,
  openDocGraph,
  applyDescLines,
  setDescLines,
  doclistToolbarHtml,
  get curReaderDoc() { return curReaderDoc; },
  get curReaderDocData() { return curReaderDocData; },
};

if (typeof window !== 'undefined') {
  window.ClaireReader = ClaireReader;
  window.openReader = openReader;
  window.closeReader = closeReader;
  window.applyReadFS = applyReadFS;
  window.setReadFS = setReadFS;
  window.toggleReadFont = toggleReadFont;
  window.updateReaderRail = updateReaderRail;
  window.openSttReader = openSttReader;
  window.closeSttReader = closeSttReader;
  window.renderSttLines = renderSttLines;
  window.filterSttLines = filterSttLines;
  window.copyTimestamp = copyTimestamp;
  window.copySttText = copySttText;
  window.editDocTitle = editDocTitle;
  window.shareDoc = shareDoc;
  window.copyShare = copyShare;
  window.openDocPresentation = openDocPresentation;
  window.updatePresentationView = updatePresentationView;
  window.generatePresentationForCurrentDoc = generatePresentationForCurrentDoc;
  window.presentationSpeaker = presentationSpeaker;
  window.presentationOverview = presentationOverview;
  window.presentationDownloadPdf = presentationDownloadPdf;
  window.presentationPrintPdf = presentationDownloadPdf;
  window.presentationShare = presentationShare;
  window.copyPresentationShare = copyPresentationShare;
  window.presentationFullscreen = presentationFullscreen;
  window.syncPresentationCoords = syncPresentationCoords;
  window.docMetaHtml = docMetaHtml;
  window.docMetaHeaderHtml = docMetaHtml;
  window.docBiblioHtml = docBiblioHtml;
  window.docMetaMessageHtml = docMetaMessageHtml;
  window.getDocMetaMessages = getDocMetaMessages;
  window.renderReader = renderReader;
  window.setCenterView = setCenterView;
  window.openDocGraph = openDocGraph;
  window.applyDescLines = applyDescLines;
  window.setDescLines = setDescLines;
  window.doclistToolbarHtml = doclistToolbarHtml;
  window.applyEntityMarks = applyEntityMarks;
  window.clearEntityMarks = clearEntityMarks;
  window.setReaderEntityMarkHover = setReaderEntityMarkHover;
  window.clearReaderEntityMarkHover = clearReaderEntityMarkHover;
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = ClaireReader;
}

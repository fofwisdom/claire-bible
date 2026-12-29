"""그래프 뷰어 데이터 변환 — vis.js nodes/edges + 고아 엣지 제외."""

from __future__ import annotations

import re
import sqlite3

from bible.web import pages as bible_pages
from claire.extract.provider import MockProvider
from claire_bible.web import pages as claire_bible_pages
from claire_bible.web.pages import (
    _SHARED_HTML,
    WORKSPACE_HTML,
    render_workspace_html,
    shared_html,
)
from claire.ontology.base import Document, Entity, Relation
from claire.store import db as dbm
from claire.store import queries as store_queries
from claire.store.queries import (
    document_detail,
    documents_list,
    graph_json,
    node_detail,
    synthesis_context,
    synthesize,
)


def _inline_config(page_html: str) -> str:
    """The inline configuration script of a linked page: the text from ``window.__CLAIRE_CONFIG = {`` to the end of that script. It must come before the page bundle that reads it."""
    start = page_html.index("window.__CLAIRE_CONFIG = {")
    assert start < page_html.index('<script src="/static/bundle/workspace.')
    return page_html[start : page_html.index("</script>", start)]


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    return conn


def test_queries_module_separation_and_reexport_compatibility():
    """Verify claire.store.queries owns all query functions and web page modules do not re-export them."""
    query_names = [
        "graph_json",
        "documents_list",
        "node_detail",
        "document_detail",
        "dedup_clusters",
        "synthesis_context",
        "synthesize",
        "theme_summary",
    ]
    for name in query_names:
        assert hasattr(store_queries, name), f"store.queries missing {name}"
        assert not hasattr(bible_pages, name), f"bible.web.pages must not re-export {name}"
        assert name not in bible_pages.__all__, f"bible.web.pages.__all__ must not contain {name}"
        assert not hasattr(claire_bible_pages, name), f"claire_bible.web.pages must not re-export {name}"
        assert name not in claire_bible_pages.__all__, f"claire_bible.web.pages.__all__ must not contain {name}"



def test_graph_json_nodes_edges():
    conn = _db()
    dbm.upsert_entity(conn, Entity(id="e1", type="Tool", name="Claude Code",
                                   observations=["CLI coding agent"], sources=["d"]))
    dbm.upsert_entity(conn, Entity(id="e2", type="Org", name="Anthropic", sources=["d"]))
    dbm.upsert_relation(conn, Relation(id="r1", type="authored_by",
                                       source_id="e1", target_id="e2", sources=["d"]))
    g = graph_json(conn)
    assert g["stats"]["entities"] == 2 and g["stats"]["relations"] == 1
    ids = {n["id"] for n in g["nodes"]}
    assert ids == {"e1", "e2"}
    n1 = next(n for n in g["nodes"] if n["id"] == "e1")
    assert n1["label"] == "Claude Code" and n1["group"] == "Tool"
    assert n1["obs"].startswith("CLI coding agent")  # hover 팝업용 관찰 첫 줄(vis 기본 title 툴팁 대체)
    assert n1["degree"] == 1  # e1-e2 연결 1개
    assert n1["sources"] == ["d"]  # 문서 기반 필터용
    e = g["edges"][0]
    assert e["from"] == "e1" and e["to"] == "e2" and e["label"] == "authored_by"
    assert "id" in e  # 필터 토글용 엣지 id


def test_graph_json_degree_centrality():
    """degree(연결 수) 계산 — 필터/스케일의 기준. 허브일수록 높다."""
    conn = _db()
    for i in range(4):
        dbm.upsert_entity(conn, Entity(id=f"e{i}", type="Tool", name=f"N{i}", sources=["d"]))
    # e0 을 허브로: e0-e1, e0-e2, e0-e3
    for i in (1, 2, 3):
        dbm.upsert_relation(conn, Relation(id=f"r{i}", type="uses",
                                           source_id="e0", target_id=f"e{i}", sources=["d"]))
    g = graph_json(conn)
    deg = {n["id"]: n["degree"] for n in g["nodes"]}
    assert deg["e0"] == 3 and deg["e1"] == 1
    assert g["stats"]["max_degree"] == 3


def test_graph_json_excludes_dangling_edges():
    """양 끝 노드가 다 있는 관계만 — 고아 엣지는 vis.js 유령 노드를 만들어 깨진다."""
    conn = _db()
    dbm.upsert_entity(conn, Entity(id="e1", type="Tool", name="A", sources=["d"]))
    # target 이 존재하지 않는 관계
    dbm.upsert_relation(conn, Relation(id="r1", type="uses",
                                       source_id="e1", target_id="ghost", sources=["d"]))
    g = graph_json(conn)
    assert g["stats"]["entities"] == 1
    assert g["edges"] == [] and g["stats"]["relations"] == 0


def test_graph_html_self_contained_markers():
    # 페이지가 graph/intelligence/documents 를 fetch 하고 선언적 SceneSpec 그래프 엔진을 인라인으로 싣는지 검증.
    assert "fetch(apiUrl('graph')" in WORKSPACE_HTML
    assert "v1GetGraphIntelligence" in WORKSPACE_HTML
    assert "fetch('documents')" in WORKSPACE_HTML
    assert "CG.Engine = Engine;" in WORKSPACE_HTML
    assert "new g.Engine(" in WORKSPACE_HTML
    assert "CG.Network" not in WORKSPACE_HTML
    assert "CG.DataSet" not in WORKSPACE_HTML
    assert "new G.Network(" not in WORKSPACE_HTML
    assert "cl_anchor" not in WORKSPACE_HTML
    assert "vis-network.min.js" not in WORKSPACE_HTML
    assert "id=\"net\"" in WORKSPACE_HTML
    assert "loadNode" in WORKSPACE_HTML and "id=\"panel\"" in WORKSPACE_HTML   # 상세 패널
    assert "id=\"docs\"" in WORKSPACE_HTML and "selectDoc" in WORKSPACE_HTML    # 좌측 문서 패널
    assert "id=\"legendbar\"" in WORKSPACE_HTML and "TYPE_COLORS" in WORKSPACE_HTML  # 색 범례
    assert "this.emit('hover'" in WORKSPACE_HTML and "this.emit('blur'" in WORKSPACE_HTML  # hover 미리보기
    assert "const NODE_POP_DELAY_MS = 1000;" in WORKSPACE_HTML              # hover 1초 뒤 요약 팝업
    assert "showNodePop(id, x, y)" in WORKSPACE_HTML
    # 첫 페인트는 fail-closed이고 /whoami가 owner를 확인한 뒤에만 쓰기 UI를 승격한다.
    assert "synthesize" in WORKSPACE_HTML                                   # 종합 POST 경로
    assert "ws.common.session_expired" in WORKSPACE_HTML                    # 만료 시 /web 재접속 안내
    assert "semanticSearch" in WORKSPACE_HTML and 'id="q"' in WORKSPACE_HTML    # 검색 입력창 및 비동기 검색
    assert "cancelServerSearch" in WORKSPACE_HTML and "currentSearchSeq" in WORKSPACE_HTML  # 비동기 검색 경쟁 방지
    assert "mode:searchMode" in WORKSPACE_HTML  # FTS / Hybrid 명시적 모드 전달
    assert 'class="appbar-palette-slot"' in WORKSPACE_HTML and 'id="palettetrigger"' in WORKSPACE_HTML and 'id="barsearch"' in WORKSPACE_HTML  # 헤더 팔레트 트리거 및 목록 필터
    # 사고 사슬(Thought Trail) + 5렌즈 + 강도 필터(구 synthSet 대체)
    assert "synthSet" not in WORKSPACE_HTML
    assert "addToSelection" in WORKSPACE_HTML and "generateReportFromSelection" in WORKSPACE_HTML
    for retired_bar in ("id: 'lensbar'", "id: 'strengthbar'", "id: 'trailbar'"):
        assert retired_bar not in WORKSPACE_HTML
    assert "const LENSES = Object.freeze(['map', 'focus', 'bridge', 'contradiction', 'discovery']);" in WORKSPACE_HTML
    assert 'id="authstate"' not in WORKSPACE_HTML and 'id="hamburger-btn"' in WORKSPACE_HTML and 'id="pop-hamburger-menu"' in WORKSPACE_HTML and "setAccessScope" in WORKSPACE_HTML
    assert 'id="dedupbtn"' not in WORKSPACE_HTML and 'openDedup' not in WORKSPACE_HTML and 'menu-danger-sep' in WORKSPACE_HTML
    assert 'id="purgebtn"' in WORKSPACE_HTML and 'onclick="openPurge()"' in WORKSPACE_HTML and 'id="modal-dedup"' not in WORKSPACE_HTML and 'id="modal-purge"' in WORKSPACE_HTML
    assert '<body class="ro ctx-closed" data-auth-scope="unknown" data-active-pane="entities" data-center-view="home">' in WORKSPACE_HTML
    assert "let AUTH_SCOPE='unknown';" in WORKSPACE_HTML
    assert "let READONLY=true;" in WORKSPACE_HTML
    assert "function canWrite(){ return AUTH_SCOPE==='owner'; }" in WORKSPACE_HTML
    assert "function canIngest(){ return AUTH_SCOPE==='owner' || AUTH_SCOPE==='write'; }" in WORKSPACE_HTML
    assert "setAccessScope(d.scope)" in WORKSPACE_HTML
    assert "updateCenterSearchMode" in WORKSPACE_HTML
    assert "ClaireAppBar.setConsoleLink" in WORKSPACE_HTML and "ws.bar.my_settings" in WORKSPACE_HTML
    assert "let READONLY=false" not in WORKSPACE_HTML
    assert "setAuth('authed')" not in WORKSPACE_HTML
    # 적재 폼은 사고 수준을 프로바이더 지원 옵션에 따라 동적 렌더링하며, 분량 선택 UI는 제거되었다.
    assert 'id="ingamount-standard"' not in WORKSPACE_HTML
    assert 'id="ingamount-full"' not in WORKSPACE_HTML
    assert 'id="reingamount-standard"' not in WORKSPACE_HTML
    assert 'id="reingamount-full"' not in WORKSPACE_HTML
    assert 'id="ingest-effort-grid" class="ingest-choice-grid effort"' in WORKSPACE_HTML
    assert 'id="reingest-effort-grid" class="ingest-choice-grid effort"' in WORKSPACE_HTML
    assert 'id="regen-effort-grid" class="ingest-choice-grid effort"' in WORKSPACE_HTML
    assert 'id="ingeffort-default" type="radio" name="ingest-effort" value="" checked' in WORKSPACE_HTML
    assert 'id="ingest-fiction-notice"' not in WORKSPACE_HTML
    assert 'id="ingfocus"' not in WORKSPACE_HTML
    assert 'id="reingfocus"' not in WORKSPACE_HTML
    assert 'id="regenfocus"' not in WORKSPACE_HTML
    assert "const bodyObj = {payload:payload, full_content:true, extraction_mode:extractionMode, renditions:renditions};" in WORKSPACE_HTML
    assert "if(effort) bodyObj.effort=effort;" in WORKSPACE_HTML
    assert "const sepIdx = rawText.search" not in WORKSPACE_HTML
    assert "줄바꿈 두 번" not in WORKSPACE_HTML
    for guarded_write in (
        "async function markDocumentSeen(docId){\n  if(!canWrite()) return;",
        "async function doResearch(){\n  if(!canWrite()) return;",
        "function openIngest(){\n  if(!canIngest()) return;",
        "async function runIngest(){\n  if(!canIngest()) return;",
        "function toggleShowHidden(){ if(!canWrite()) return;",
        "async function togglePin(id, val){\n  if(!canWrite()) return false;",
        "async function toggleHide(id, val){\n  if(!canWrite()) return false;",
        "async function panelToggleHide(id, val){\n  if(!canWrite()) return;",
        "async function generateReportFromSelection() {\n      if (!canWrite() || isThemeWorkspace()) return;",
    ):
        assert guarded_write in WORKSPACE_HTML
    assert "async function shareDoc(){\n  if(!curReaderDoc) return;" in WORKSPACE_HTML
    assert (
        "if(!canWrite()){\n"
        "    showHidden=false;\n"
        "    const wg = WG();\n"
        "    if(wg) wg.clearTrail();\n"
        "    // owner 전용 동적 UI를 네트워크 재조회보다 먼저 제거한다."
    ) in WORKSPACE_HTML
    assert len(re.findall(r"r\.status\s*===\s*401\s*\|\|\s*r\.status\s*===\s*404", WORKSPACE_HTML)) >= 9
    assert WORKSPACE_HTML.index("if(r.status===429)") < WORKSPACE_HTML.index(
        "let d={}; try{ d=await r.json(); }catch(_){}",
        WORKSPACE_HTML.index("async function semanticSearch"),
    )
    assert "opacity" in WORKSPACE_HTML and "dday" in WORKSPACE_HTML             # dim + 일자 그룹
    # 읽기는 중앙 마크다운 팝업(nav 와 분리) — 노드 패널의 출처 문서 '본문 보기' 버튼이 openReader 호출
    assert "openReader" in WORKSPACE_HTML and "id=\"reader\"" in WORKSPACE_HTML  # 중앙 읽기 뷰
    # Unit LP-4: the source document row has an icon button with this label.
    assert 'title="\' + tr("ws.node.read_doc") + \'" aria-label="\' + tr("ws.node.read_doc") + \'"><span data-icon="book"></span></button>' in WORKSPACE_HTML
    assert "📖 크게 읽기" not in WORKSPACE_HTML  # 중복되거나 모호한 '크게 읽기' 라벨 제거
    assert "setReadFS" in WORKSPACE_HTML and "claireReadFS" in WORKSPACE_HTML and "rzoom" in WORKSPACE_HTML  # 글자 크기 조절(A-/A+)
    # RD25: no Markdown renderer and no marked library; the body renders as AsciiDoc with DOMPurify.
    assert "renderMarkdown" not in WORKSPACE_HTML and "marked.min.js" not in WORKSPACE_HTML and "DOMPurify" in WORKSPACE_HTML
    assert 'class="srcread"' in WORKSPACE_HTML and "stopPropagation" in WORKSPACE_HTML   # The reader button of the node panel (.srcread) is separate from the row navigation.
    assert "<mark>" in WORKSPACE_HTML                                       # ==형광== 강조 렌더
    assert "data-color-scheme" in WORKSPACE_HTML and "toggleColorScheme" in WORKSPACE_HTML and "claireColorScheme" in WORKSPACE_HTML  # 라이트 기본+다크 토글
    assert "relayout" in WORKSPACE_HTML and "orientationchange" in WORKSPACE_HTML  # 모바일 캔버스 리사이즈
    assert 'id="worktabs"' not in WORKSPACE_HTML
    assert 'id="morebtn"' not in WORKSPACE_HTML
    assert '<div class="head">' in WORKSPACE_HTML
    assert 'class="rhead"' not in WORKSPACE_HTML
    assert "docsPane.setAttribute('role', 'dialog')" in WORKSPACE_HTML
    assert 'id="tab-detail"' not in WORKSPACE_HTML
    assert 'id="detailpane" aria-label="${t:ws.ctx.detail}"' in WORKSPACE_HTML
    assert "function revealWorkspace" in WORKSPACE_HTML and "data-active-pane" in WORKSPACE_HTML
    assert "function openDetailPane()" in WORKSPACE_HTML and "let activePane='entities', detailOpen=false" in WORKSPACE_HTML
    assert "const paneNames=['docs','entities'];" in WORKSPACE_HTML
    assert "mobileScrollTo" not in WORKSPACE_HTML and "scrollIntoView" not in WORKSPACE_HTML
    assert "const mobileMQ = window.matchMedia('(max-width:720px)')" in WORKSPACE_HTML
    assert "const compactMQ = window.matchMedia('(max-width:1100px)')" in WORKSPACE_HTML
    assert "fitGraphContext" in WORKSPACE_HTML and "resetGraphCamera" in WORKSPACE_HTML
    # 모바일 그래프의 지역 자료 전환기: 자료 탭으로 왕복하지 않고 검색/이전/다음으로
    # activeDoc을 바꾸되, 자료·그래프의 주 탭 계층과 reader 역할은 그대로 유지한다.
    assert 'id="graphdocnav" aria-label="${t:ws.graph.doc_nav}"' in WORKSPACE_HTML
    assert 'id="graphdocpick" aria-haspopup="dialog" aria-expanded="false"' in WORKSPACE_HTML
    assert 'id="graphdocmenu" role="dialog" aria-label="${t:ws.graph.doc_menu}"' in WORKSPACE_HTML
    assert 'aria-hidden="true" inert hidden' in WORKSPACE_HTML
    assert "function renderGraphDocPicker" in WORKSPACE_HTML
    assert "function stepGraphDoc" in WORKSPACE_HTML and "function setActiveDoc" in WORKSPACE_HTML
    assert "if(current<0 || docs.length<2) return;" in WORKSPACE_HTML
    assert "resolveLodTier" in WORKSPACE_HTML and "starsystem" in WORKSPACE_HTML  # 3단계 천문학 LOD (확대/선택 시 관계 라벨 공개)
    # reader는 팝업이 아니라 중앙 작업 영역의 본문 뷰로 표시된다.
    assert 'id="reader" class="workspace-pane" role="region" aria-label="${t:ws.view.documents_title}"' in WORKSPACE_HTML
    assert "handleReaderKey" in WORKSPACE_HTML and "setReaderBackgroundInert" in WORKSPACE_HTML
    assert "readerReturnFocus" in WORKSPACE_HTML and "data-read-doc" in WORKSPACE_HTML
    assert "#ffffff" in WORKSPACE_HTML and "SHAPE_TENSION_RING = 3" in WORKSPACE_HTML
    assert "eng.fit({nodes:ids,animation:graphAnimation(true)})" in WORKSPACE_HTML  # 문서 선택 → 해당 노드들로 fit
    assert "doResearch" in WORKSPACE_HTML and "fetch('research'" in WORKSPACE_HTML  # 맥락 조사
    assert "refreshGraph" in WORKSPACE_HTML                                 # 조사 후 무리로드 그래프 갱신
    assert "getReader" in WORKSPACE_HTML and "rprog" in WORKSPACE_HTML          # NDJSON 스트림 진행 표시
    assert WORKSPACE_HTML.count("if(!r.ok)") >= 2                          # 503 등 비-NDJSON 오류 처리
    assert "renderResearchResult" in WORKSPACE_HTML                         # 진행/결과 렌더 분리
    assert "search_backdrop" in WORKSPACE_HTML                              # 강조(검색) 시 cl_anchor 없이 선언적 배경 감쇠
    assert "ws.dedup.checkpoint" not in WORKSPACE_HTML
    # 모바일 탭 및 데스크톱 롤오버 요약 팝업과 상세/읽기 뷰 오픈 시 가림 방지
    assert "body.detail-open #nodepop" in WORKSPACE_HTML and "body.reader-open #nodepop" in WORKSPACE_HTML
    assert "function canShowNodePop(id)" in WORKSPACE_HTML
    assert "clearTimeout(hoverTimer); hoverTimer=null;" in WORKSPACE_HTML
    assert "showNodePop(id, x, y)" in WORKSPACE_HTML
    assert "window.addEventListener('pointerdown'" in WORKSPACE_HTML
    # aside#detailpane(우측 문맥 패널) 온디맨드 전환 및 목록 전환 검증
    assert "--detail-width:360px;" in WORKSPACE_HTML and "ctx-closed" in WORKSPACE_HTML
    # The header bar has no context button. The panel closes only with #detailclose; #rctxbtn and #gctxbtn only open it.
    assert 'id="ctxbtn"' not in WORKSPACE_HTML and 'id="gctxbtn"' in WORKSPACE_HTML and "openContextPanel" in WORKSPACE_HTML
    assert 'id="detailclose"' in WORKSPACE_HTML and "btn-label" in WORKSPACE_HTML


def test_right_menu_compact_icon_mode_markers():
    """aside#detailpane(우측 문맥 패널) 및 통합 앱바 순서, 데스크톱/태블릿 #listtoggle 제거 검증."""
    assert "--detail-width:360px;" in WORKSPACE_HTML
    assert "body.ctx-closed #detailpane" in WORKSPACE_HTML
    assert "body.list-closed #docs" in WORKSPACE_HTML
    assert "openContextPanel" in WORKSPACE_HTML and "toggleContextPanel" not in WORKSPACE_HTML
    assert "closeContextPanel" in WORKSPACE_HTML
    assert "claireContextOpen" in WORKSPACE_HTML
    assert "claireListOpen" in WORKSPACE_HTML
    assert 'id="listtoggle"' not in WORKSPACE_HTML
    nav_pos = WORKSPACE_HTML.index('class="pub-appbar-nav"')
    palette_pos = WORKSPACE_HTML.index('id="palettetrigger"')
    tabs_pos = WORKSPACE_HTML.index('id="centertab-group"')
    picker_pos = WORKSPACE_HTML.index('id="kb-picker-wrap"')
    assert nav_pos < palette_pos < tabs_pos < picker_pos
    nav_slice = WORKSPACE_HTML[nav_pos:palette_pos]
    assert nav_slice.index('href="/themes"') < nav_slice.index('href="/directory"') < nav_slice.index('href="/about"')
    assert 'href="/"' not in nav_slice


def test_right_menu_graph_section_markers():
    """햄버거 메뉴 내 그래프/문서 도구 전용 섹션 분리, 적재 드롭다운, 모달 팝업 및 우측 상단 공통 아이콘 순서 검증."""
    assert 'id="graph-section"' in WORKSPACE_HTML
    assert 'class="app-menu-sec-title" id="menu-section-title">${t:ws.menu.section_title}<' in WORKSPACE_HTML
    assert ".app-menu-sec{" in WORKSPACE_HTML
    assert ".app-menu-sep{" in WORKSPACE_HTML
    assert ".app-menu-sec-title{" in WORKSPACE_HTML
    assert 'id="addbtn"' in WORKSPACE_HTML and 'id="pop-ingest-menu"' in WORKSPACE_HTML
    assert 'id="modal-ingest"' in WORKSPACE_HTML and 'id="modal-reingest"' in WORKSPACE_HTML and 'id="modal-regen"' in WORKSPACE_HTML
    assert 'id="homelinkbtn"' not in WORKSPACE_HTML and 'id="syndlink"' not in WORKSPACE_HTML
    assert WORKSPACE_HTML.index('id="notifybtn"') < WORKSPACE_HTML.index('id="queuebtn"') < WORKSPACE_HTML.index('id="hamburger-btn"')
    assert 'data-icon="layers"' in WORKSPACE_HTML[WORKSPACE_HTML.index('id="queuebtn"'):WORKSPACE_HTML.index('id="hamburger-btn"')]
    assert WORKSPACE_HTML.index('id="pop-hamburger-menu"') < WORKSPACE_HTML.index('id="color-scheme-btn"') < WORKSPACE_HTML.index('id="menusyndlink"')
    assert 'data-icon="rss"' in WORKSPACE_HTML[WORKSPACE_HTML.index('id="menusyndlink"'):WORKSPACE_HTML.index('id="consolelinkbtn"')]
    assert 'id="moderationlinkbtn"' not in WORKSPACE_HTML
    assert 'id="centertab-entities"' in WORKSPACE_HTML
    assert 'id="centertab-documents"' in WORKSPACE_HTML
    assert 'id="centertab-syndication"' in WORKSPACE_HTML
    assert 'id="centertab-stream"' not in WORKSPACE_HTML
    assert 'id="streamtabs"' not in WORKSPACE_HTML
    assert "openDocGraph" in WORKSPACE_HTML


def test_shared_stt_modal_has_mobile_layout():
    """공유 문서 전사 모달은 좁은 화면에서 제목과 동작을 겹치지 않게 재배치한다."""
    assert "@media (max-width:600px)" in _SHARED_HTML
    assert ".sttsheet{width:100%;height:100dvh;max-height:none;border:0;border-radius:0}" in _SHARED_HTML
    assert ".stttools{grid-column:1 / -1;grid-row:2;display:grid;" in _SHARED_HTML
    assert ".sttsearchbar input{flex-basis:100%;height:44px;font-size:16px}" in _SHARED_HTML
    assert 'class="sttdoctitle" id="sttdoctitle"' in _SHARED_HTML
    assert "document.body.classList.add('stt-modal-open')" in _SHARED_HTML
    assert "document.body.classList.remove('stt-modal-open')" in _SHARED_HTML


def test_stat_location_and_center_view_right_menu_modes():
    """span#stat의 좌측 검색 옵션 하단 배치 및 중앙 화면 모드별 경로 버튼 표시 CSS 검증."""
    # 1. span#stat가 좌측 패널(aside#docs .dhead)의 docsearch-stat-row 내에 위치
    assert '<div class="docsearch-stat-row">' in WORKSPACE_HTML
    assert '<span id="stat" role="status" aria-live="polite">${t:ws.list.loading}</span>' in WORKSPACE_HTML
    stat_pos = WORKSPACE_HTML.index('id="stat"')
    docs_pos = WORKSPACE_HTML.index('id="docs"')
    pinned_pos = WORKSPACE_HTML.index('id="pinnedhead"')
    detail_pos = WORKSPACE_HTML.index('id="detailpane"')
    assert docs_pos < stat_pos < pinned_pos < detail_pos

    # 2. 중앙 화면 모드에 따른 경로 버튼 표시 CSS 분기 및 공통 탭 바 검증
    assert 'body[data-center-view="entities"] #pathbtn{display:flex!important}' in WORKSPACE_HTML
    assert 'body:not([data-center-view="entities"]) #pathbtn{display:none!important}' in WORKSPACE_HTML
    assert '.center-head-bar' in WORKSPACE_HTML
    assert '.center-tabs' in WORKSPACE_HTML
    assert '#centertab-entities' in WORKSPACE_HTML
    assert '#centertab-documents' in WORKSPACE_HTML
    assert '#centertab-stream' not in WORKSPACE_HTML
    assert '.appbar-palette-slot{display:flex;align-items:center;' in WORKSPACE_HTML
    assert 'id="netsearch"' not in WORKSPACE_HTML
    # The tools of the reader head: redit < rzoom < rshare < rctx. The context button is in the place of the old close button.
    redit_pos = WORKSPACE_HTML.index('class="redit"')
    rzoom_pos = WORKSPACE_HTML.index('class="rzoom"')
    rshare_pos = WORKSPACE_HTML.index('class="rshare"')
    rctx_pos = WORKSPACE_HTML.index('class="rctx"')
    assert redit_pos < rzoom_pos < rshare_pos < rctx_pos
    assert 'class="rclose" onclick="closeReader()"' not in WORKSPACE_HTML


def test_fslider_vertical_left_of_zoomctl():
    """그래프 뷰 내 zoomctl 좌측에 fslider가 수직 배치(#degctl)되었는지 검증."""
    # 1. #degctl이 #netwrap 내에 존재하며 #zoomctl 좌측(앞)에 위치
    assert 'id="degctl"' in WORKSPACE_HTML
    assert 'id="zoomctl"' in WORKSPACE_HTML
    netwrap_pos = WORKSPACE_HTML.index('id="netwrap"')
    degctl_pos = WORKSPACE_HTML.index('id="degctl"')
    zoomctl_pos = WORKSPACE_HTML.index('id="zoomctl"')
    reader_pos = WORKSPACE_HTML.index('id="reader"')
    detail_pos = WORKSPACE_HTML.index('id="detailpane"')
    dock_pos = WORKSPACE_HTML.index('id="entity-dock"')

    # #netwrap lives inside right-hand #entity-dock (after #reader and #detailpane), keeping #degctl before #zoomctl inside #netwrap.
    assert reader_pos < detail_pos < dock_pos < netwrap_pos < degctl_pos < zoomctl_pos

    # 2. #degctl 내에 fmin과 fslider가 포함됨
    degctl_chunk = WORKSPACE_HTML[degctl_pos:zoomctl_pos]
    assert 'id="fmin"' in degctl_chunk
    assert 'id="fslider"' in degctl_chunk
    assert 'orient="vertical"' in degctl_chunk
    assert 'setDeg(this.value)' in degctl_chunk

    # 3. 문서 전용 우측 사이드 패널(#detailpane) 내에는 fslider가 없음
    detail_chunk = WORKSPACE_HTML[detail_pos:dock_pos]
    assert 'id="fslider"' not in detail_chunk

    # 4. 수직 슬라이더 및 degctl 스타일 검증
    assert "#degctl{position:absolute;right:62px;bottom:14px;" in WORKSPACE_HTML
    assert "writing-mode:vertical-lr" in WORKSPACE_HTML
    assert "direction:rtl" in WORKSPACE_HTML
    assert "-webkit-appearance:slider-vertical" in WORKSPACE_HTML



def test_favorite_and_hide_ui_markers():
    """Verify favorite and hide controls in the left document list and right detail panel."""
    # Left panel: favorite and hide buttons in the title rail
    assert "doctitle-line" in WORKSPACE_HTML
    assert "docitem-rail" in WORKSPACE_HTML
    assert "docpin-btn" in WORKSPACE_HTML
    assert "dochide-btn" in WORKSPACE_HTML
    assert "ws.list.pinned_count" in WORKSPACE_HTML
    assert "ws.list.unhide" in WORKSPACE_HTML
    # Context panel source list: external source link icon and default titles-only mode
    assert "srcurl" in WORKSPACE_HTML
    assert "ws.node.open_source_label" in WORKSPACE_HTML
    assert "srcopen" not in WORKSPACE_HTML
    assert "let descLines = 0;" in WORKSPACE_HTML
    # Right panel: FTS-style hide checkbox
    assert "dochide-row" in WORKSPACE_HTML and "dochide-label" in WORKSPACE_HTML
    assert 'id="panelhidechk"' in WORKSPACE_HTML
    assert 'id="panelhidelabel"' in WORKSPACE_HTML
    assert "panelToggleHide" in WORKSPACE_HTML



def test_browser_dependencies_are_pinned_with_sri():
    # Self-hosted copies of DOMPurify 3.5.1 and KaTeX 0.19.1 (src/bible/static/vendor/, security review 2026-12-14, XSS-4).
    expected = (
        (
            "/static/vendor/dompurify/purify.min.js",
            "sha384-0wW2WsM7JTc/TTsxe+kNSzU+dvZH64ADzDeTAofsegjyZ0zHFqR13c2PNlRYidAV",
        ),
        (
            "/static/vendor/katex/katex.min.css",
            "sha384-WwGtaC6ywCHxA5cstpj/3+xIZvTez8dq2IcBQaXRkenHZ7FVVq1ZROtURwfbtTlG",
        ),
        (
            "/static/vendor/katex/katex.min.js",
            "sha384-a1WQdjRj162i159OYq041X6I4K8NenkrI09LlPmiHg0YOb7CR+wJOraXwK9abpnE",
        ),
        (
            "/static/vendor/katex/contrib/auto-render.min.js",
            "sha384-bjyGPfbij8/NDKJhSGZNP/khQVgtHUE5exjm4Ydllo42FwIgYsdLO2lXGmRBf5Mz",
        ),
    )
    shared_page = shared_html({"title": "x"})
    # The shared page gets its own code through the page bundles that it names.
    shared = bible_pages.inline_bundles(shared_page)
    for url, integrity in expected:
        assert url in WORKSPACE_HTML
        assert integrity in WORKSPACE_HTML
        assert url in shared_page
        assert integrity in shared_page
    assert "unpkg.com" not in WORKSPACE_HTML and "unpkg.com" not in shared_page
    # 그래프 렌더러는 외부 CDN 없이 static/js/graph/ 엔진을 번들에 인라인한다.
    assert "unpkg.com/vis-network" not in WORKSPACE_HTML
    for page in (WORKSPACE_HTML, shared):
        assert "marked.min.js" not in page
        assert "function renderPlainText(src)" in page
        assert "return window.DOMPurify?" not in page


def test_documents_list_newest_first_with_summary(_unused=None):
    conn = _db()
    dbm.insert_document(conn, Document(id="d1", url="https://x/1", title="첫 문서",
                                       raw_text=".", source_type="web", content_hash="h1"))
    dbm.insert_document(conn, Document(id="d2", url="https://x/2", title="둘째 문서",
                                       raw_text=".", source_type="youtube", content_hash="h2"))
    # fetched_at 으로 최신순 정렬되게 d2 를 더 나중으로
    conn.execute("UPDATE documents SET fetched_at=100 WHERE id='d1'")
    conn.execute("UPDATE documents SET fetched_at=200 WHERE id='d2'")
    conn.commit()
    dbm.log_extraction(conn, document_id="d1", provider="mock", model="m",
                       prompt_version="v", raw_response='{"summary":"첫 요약"}')

    docs = documents_list(conn)
    assert [d["id"] for d in docs] == ["d2", "d1"]   # 최신순
    assert docs[1]["title"] == "첫 문서" and docs[1]["summary"] == "첫 요약"
    assert docs[0]["source_type"] == "youtube"


def test_node_detail_assembles_knowledge():
    """노드 상세 = 전체 observations + 소스 문서(제목·요약) + 타입 있는 이웃."""
    conn = _db()
    # 문서 + 추출(summary 보관)
    dbm.insert_document(conn, Document(id="d1", url="https://x/1", title="MCP 소개",
                                       raw_text="...", source_type="web", content_hash="h"))
    dbm.log_extraction(conn, document_id="d1", provider="mock", model="m",
                       prompt_version="v", raw_response='{"summary":"MCP는 표준 프로토콜"}')
    dbm.upsert_entity(conn, Entity(id="e1", type="Concept", name="MCP",
                                   aliases=["Model Context Protocol"],
                                   observations=["LLM 컨텍스트 표준"], sources=["d1"]))
    dbm.upsert_entity(conn, Entity(id="e2", type="Tool", name="Claude Code", sources=["d1"]))
    dbm.upsert_relation(conn, Relation(id="r1", type="uses",
                                       source_id="e2", target_id="e1", sources=["d1"]))

    d = node_detail(conn, "e1")
    assert d["name"] == "MCP" and d["type"] == "Concept"
    assert d["aliases"] == ["Model Context Protocol"]
    assert d["observations"] == ["LLM 컨텍스트 표준"]
    # 소스 문서: 제목 + extractions 에서 꺼낸 summary
    assert len(d["documents"]) == 1
    assert d["documents"][0]["title"] == "MCP 소개"
    assert d["documents"][0]["summary"] == "MCP는 표준 프로토콜"
    # 이웃: Claude Code 가 e1 을 uses (e1 입장에선 incoming)
    assert len(d["neighbors"]) == 1
    n = d["neighbors"][0]
    assert n["name"] == "Claude Code" and n["rel"] == "uses" and n["dir"] == "in"


def test_node_detail_missing_returns_none():
    assert node_detail(_db(), "nope") is None


def test_node_detail_includes_document_detail():
    """설명(summary)과 별개로 '상세'용 detail(여러 단락)이 문서에 실린다(이슈2).

    detail 은 구조화 추출과 독립된 별도 컬럼/LLM 호출 → 백필 시 그래프(엔티티) 불변."""
    from claire.ingest.pipeline import ensure_document_detail

    conn = _db()
    doc = Document(id="d1", url="https://x/1", title="MCP 소개",
                   raw_text="원문 본문 " * 50, source_type="web", content_hash="h")
    dbm.insert_document(conn, doc)
    dbm.upsert_entity(conn, Entity(id="e1", type="Concept", name="MCP", sources=["d1"]))

    assert node_detail(conn, "e1")["documents"][0]["detail"] == ""   # 백필 전엔 빈값
    assert ensure_document_detail(conn, MockProvider(), doc, force=True) is True
    d = node_detail(conn, "e1")
    assert d["documents"][0]["detail"].startswith("[mock-detail-adoc]")
    assert dbm.counts(conn)["entities"] == 1            # 그래프는 그대로(detail 만 채움)


def test_documents_missing_detail_skips_filled():
    """백필 대상은 detail 빈 문서만 — 이미 채운 건 재호출 안 함(quota 절약)."""
    conn = _db()
    dbm.insert_document(conn, Document(id="d1", url="u1", title="A", raw_text="x",
                                       source_type="web", content_hash="h1"))
    dbm.insert_document(conn, Document(id="d2", url="u2", title="B", raw_text="y",
                                       source_type="web", content_hash="h2"))
    assert set(dbm.documents_missing_detail(conn)) == {"d1", "d2"}
    dbm.set_document_detail(conn, "d1", "이미 있음")
    assert dbm.documents_missing_detail(conn) == ["d2"]
    assert dbm.get_document_detail(conn, "d1") == "이미 있음"


def _seed_two(conn):
    dbm.insert_document(conn, Document(id="d1", url="https://x/1", title="MCP 문서",
                                       raw_text=".", source_type="web", content_hash="h"))
    dbm.log_extraction(conn, document_id="d1", provider="mock", model="m",
                       prompt_version="v", raw_response='{"summary":"MCP는 컨텍스트 표준"}')
    dbm.upsert_entity(conn, Entity(id="e1", type="Concept", name="MCP",
                                   aliases=["Model Context Protocol"],
                                   observations=["LLM 컨텍스트 표준"], sources=["d1"]))
    dbm.upsert_entity(conn, Entity(id="e2", type="Tool", name="Claude Code",
                                   observations=["CLI agent"], sources=["d1"]))
    dbm.upsert_relation(conn, Relation(id="r1", type="uses",
                                       source_id="e2", target_id="e1", sources=["d1"]))


def test_synthesis_context_assembles_knowledge():
    """종합 컨텍스트(결정론적): 선택 노드의 관찰·연결·출처요약을 모은다."""
    conn = _db()
    _seed_two(conn)
    ctx, names = synthesis_context(conn, ["e1", "e2"])
    assert names == ["MCP", "Claude Code"]
    assert "LLM 컨텍스트 표준" in ctx          # 관찰
    assert "Model Context Protocol" in ctx     # 별칭
    assert "uses" in ctx                        # 연결
    assert "MCP는 컨텍스트 표준" in ctx         # 출처요약
    # 존재하지 않는 id 는 무시
    ctx2, names2 = synthesis_context(conn, ["e1", "ghost"])
    assert names2 == ["MCP"]


def test_synthesize_routes_context_through_provider():
    """종합 경로 연결: context 가 provider.summarize_search 로 흘러가 답이 나온다(mock)."""
    conn = _db()
    _seed_two(conn)
    out = synthesize(conn, MockProvider(), ["e1", "e2"])
    assert "error" not in out
    assert out["entities"] == ["MCP", "Claude Code"]
    # mock 은 query::context 를 반환 → 컨텍스트(관찰)가 답에 포함됨
    assert "LLM 컨텍스트 표준" in out["answer"]


def test_synthesize_empty_selection():
    assert "error" in synthesize(_db(), MockProvider(), [])
    assert "error" in synthesize(_db(), MockProvider(), ["ghost"])


def test_render_graph_html_default():
    html = render_workspace_html()
    # The page of a request has the markup and the request values. The code comes through the page bundles that the page names.
    full = bible_pages.inline_bundles(html)
    assert "https://github.com/fofwisdom/claire-bible" in html
    assert "fofwisdom/claire-bible" in html
    assert '<a class="brand" href="/" id="appbar-brand"' in html
    assert 'onclick=' not in html[html.index('<a class="brand"'):html.index('</a>', html.index('<a class="brand"'))]
    assert 'title="Claire Bible home"' in html
    assert 'function resetHome()' in full
    assert 'function enterHome(' in full
    assert 'id="repolink"' in html
    assert 'id="drawermanager"' not in full
    # The request values are in the inline configuration of the page, and the getters of the bundle read them from there.
    config = _inline_config(html)
    assert "sourceBaseUrl: 'https://github.com/fofwisdom/claire-bible'," in config
    assert "githubRepository: 'fofwisdom/claire-bible'," in config
    assert "get sourceBaseUrl(){ return (window.__CLAIRE_CONFIG && window.__CLAIRE_CONFIG.sourceBaseUrl) || ''; }" in full
    assert "get githubRepository(){ return (window.__CLAIRE_CONFIG && window.__CLAIRE_CONFIG.githubRepository) || ''; }" in full
    assert "get sorcerer()" not in full
    assert "get owner()" not in full
    assert "get knowledgeManager()" not in full


def test_render_graph_html_custom_settings(tmp_path):
    from claire.core.config import Settings
    from claire.store import db as dbm

    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()

    settings = Settings(
        CLAIRE_DB_PATH=str(db_file),
        GITHUB_REPOSITORY="custom-team/my-kb",
        SOURCE_BASE_URL="https://custom.git/custom-team/my-kb",
        _env_file=None,
    )
    html = render_workspace_html(settings)
    full = bible_pages.inline_bundles(html)
    assert 'href="https://custom.git/custom-team/my-kb"' in html
    assert 'title="custom-team/my-kb (GitHub)"' in html or 'custom-team/my-kb' in html
    assert 'id="drawermanager"' not in full
    assert "Knowledge manager:" not in full
    # The request values are in the inline configuration of the page, and the getters of the bundle read them from there.
    config = _inline_config(html)
    assert "sourceBaseUrl: 'https://custom.git/custom-team/my-kb'," in config
    assert "githubRepository: 'custom-team/my-kb'," in config
    assert "get sourceBaseUrl(){ return (window.__CLAIRE_CONFIG && window.__CLAIRE_CONFIG.sourceBaseUrl) || ''; }" in full
    assert "get githubRepository(){ return (window.__CLAIRE_CONFIG && window.__CLAIRE_CONFIG.githubRepository) || ''; }" in full


def test_drawerfooter_github_icon_layout():
    """Verify #drawerfooter keeps #repolink right-aligned and excludes legacy #drawermanager."""
    html = render_workspace_html()
    # The page gets its CSS through the page bundles that it names. The footer markup is in the page of the request.
    full = bible_pages.inline_bundles(html)
    assert "#drawerfooter{margin-top:auto;padding-top:14px;border-top:1px solid var(--border);display:flex;align-items:center;justify-content:space-between;gap:8px}" in full
    assert "#drawermanager" not in full
    assert "#repolink{margin-left:auto;flex-shrink:0}" in full

    footer_idx = html.find('<div id="drawerfooter">')
    assert footer_idx != -1
    footer_end_idx = html.find('</div>', footer_idx)
    footer_html = html[footer_idx:footer_end_idx]

    assert 'id="drawermanager"' not in footer_html
    assert 'id="repolink"' in footer_html
    assert "Knowledge manager:" not in footer_html


def test_code_block_css_resets():
    """인라인 코드(.doc-content code) 스타일이 블록 코드(.doc-content pre code)에 오염되지 않도록 transparent 리셋 CSS 검증."""
    from claire_bible.web.pages import _SHARED_HTML, render_workspace_html

    main_html = bible_pages.inline_bundles(render_workspace_html())
    assert ".doc-content pre code{background:transparent;padding:0;border-radius:0;font-size:inherit;" in main_html
    assert ".doc-content pre code{background:transparent;padding:0;border-radius:0;font-size:inherit;" in _SHARED_HTML


def test_rendered_document_uses_format_neutral_class_and_justifies_top_level_paragraphs():
    """Markdown와 AsciiDoc 공통 컨테이너가 통합 .cb-prose 규칙, 언어별 들여쓰기 프로필, lang=\"\" 격리를 사용한다."""
    from claire_bible.web.pages import _SHARED_HTML, render_workspace_html

    main_html = bible_pages.inline_bundles(render_workspace_html())

    for html in (main_html, _SHARED_HTML):
        assert 'class="doc-content' in html
        assert ".cb-prose,\n.cb-prose [lang] {\n  --cb-prose-indent: 0;\n  --cb-prose-cont-indent: 0;\n  --cb-prose-hyphens: none;\n  --cb-prose-justify: inter-word;\n}" in html
        assert ".cb-prose:is(:lang(ko), :lang(ja)),\n.cb-prose :is(:lang(ko), :lang(ja)) {\n  --cb-prose-indent: 1em;\n  --cb-prose-cont-indent: 1em;\n  --cb-prose-hyphens: none;\n  hanging-punctuation: allow-end;\n}" in html
        assert ".cb-prose:is(:lang(zh), :lang(zh-Hans), :lang(zh-Hant)),\n.cb-prose :is(:lang(zh), :lang(zh-Hans), :lang(zh-Hant)) {\n  --cb-prose-indent: 2em;\n  --cb-prose-cont-indent: 2em;\n  --cb-prose-hyphens: none;\n  hanging-punctuation: allow-end;\n}" in html
        assert "--cb-prose-indent: 0;\n  --cb-prose-cont-indent: 1.5em;" in html
        assert '.cb-prose[lang=""] {\n  --cb-prose-indent: 0;\n  --cb-prose-cont-indent: 0;\n  --cb-prose-hyphens: none;\n  --cb-prose-justify: inter-word;\n}' in html
        assert ".cb-prose p {\n  text-align: justify;\n  text-align-last: start;\n  text-justify: var(--cb-prose-justify);\n  text-indent: var(--cb-prose-indent);\n  hyphens: var(--cb-prose-hyphens);\n}" in html
        assert ".cb-prose p + p {\n  text-indent: var(--cb-prose-cont-indent);\n}" in html
        assert ".cb-prose p:has(> :is(img, video, audio, picture, iframe, svg):only-child) + p,\n.cb-prose p:has(> a:only-child > :is(img, picture, svg):only-child) + p {\n  text-indent: var(--cb-prose-indent);\n}" in html
        assert ".cb-prose p:has(> :is(img, video, audio, picture, iframe, svg):only-child),\n.cb-prose p:has(> a:only-child > :is(img, picture, svg):only-child)," in html
        assert "@container cb-prose (max-inline-size: 20em) {\n  .cb-prose p {\n    text-align: start;\n  }\n}" in html
        assert ".cb-prose :is(h1, h2, h3, h4, h5, h6, .title, th, caption, figcaption, summary, .stt-trunc-banner) {\n  word-break: keep-all;\n  overflow-wrap: break-word;\n}" in html
        assert ".cb-prose :is(h1, h2, h3, h4, h5, h6, .title, caption, figcaption) {\n  text-wrap: balance;\n}" in html
        assert ".cb-prose :is(code, kbd, samp) {\n  line-break: auto;\n  overflow-wrap: anywhere;\n}" in html
        assert ".cb-prose a[href] {\n  overflow-wrap: anywhere;\n}" in html
        assert ".cb-prose a.cb-prose-url {\n  word-break: break-all;\n  hyphens: none;\n}" in html
        assert ".doc-content > p{text-align:justify" not in html
        assert 'class="md"' not in html
        assert ".md{" not in html


def test_unified_search_ui_components():
    """헤더 통합 검색창 요소 검증 및 수동 체크박스/고급 검색 패널 제거 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 수동 체크박스 및 불필요한 설정 토글 제거 검증
    assert 'id="advsearchbtn"' not in WORKSPACE_HTML
    assert 'id="advsearchpane"' not in WORKSPACE_HTML
    assert 'id="semchk"' not in WORKSPACE_HTML
    assert 'id="sem"' not in WORKSPACE_HTML
    assert 'toggleAdvSearch' not in WORKSPACE_HTML

    # 헤더 커맨드 팔레트 및 목록 필터 핵심 컴포넌트 검증
    assert 'class="appbar-palette-slot"' in WORKSPACE_HTML
    assert 'id="barsearch"' in WORKSPACE_HTML
    assert 'id="q"' in WORKSPACE_HTML
    assert 'id="palettetrigger"' in WORKSPACE_HTML  # the header has the button of the command palette; the filter is in the list pane
    assert 'id="listfilter"' in WORKSPACE_HTML
    assert 'id="qclear"' in WORKSPACE_HTML
    assert 'onCenterSearchInput' in WORKSPACE_HTML
    assert 'updateCenterSearchMode' in WORKSPACE_HTML


def test_doclist_desclines_toolbar():
    """'제목만 표시' 및 '요약 표시' 선택기가 doclist 최상단 툴바에 배치되었는지 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # doclist 안의 최상단에 .doclist-toolbar 와 id="desclines" 가 위치해야 함
    doclist_match = re.search(r'<div id="doclist">\s*<div class="doclist-toolbar">\s*<select id="desclines"', WORKSPACE_HTML)
    assert doclist_match is not None
    assert '<option value="0">${t:ws.list.titles_only}</option>' in WORKSPACE_HTML
    assert '<option value="3">${t:ws.list.with_summary}</option>' in WORKSPACE_HTML
    assert 'doclistToolbarHtml' in WORKSPACE_HTML
    assert '.doclist-toolbar{position:sticky;top:0' in WORKSPACE_HTML


def test_decision_stream_timestamp_uses_claire_time():
    """The date groups of the document list use ClaireTime (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.6): the zone of the account and the interface language, with no own date function."""
    from claire_bible.web.pages import WORKSPACE_HTML

    assert "window.ClaireTime = {" in WORKSPACE_HTML
    assert "return ClaireTime.dayKey(ts);" in WORKSPACE_HTML
    assert "formatDecisionTimestamp" not in WORKSPACE_HTML and "getBrowserTimezoneInfo" not in WORKSPACE_HTML
    assert "getHours()" not in WORKSPACE_HTML


def test_mobile_bottom_bar_graph_navigation_and_node_selection():
    """모바일 하단 바 제거, 리더 전체화면 및 선택된 문서 노드 전체 선택 기능 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. 모바일 본문 리더가 팝업이 아닌 중앙 본문 작업 영역(position:relative)에 그대로 표시 및 하단 바 제거 확인
    assert '#reader{\n      position:relative!important;' in WORKSPACE_HTML
    assert 'body[data-center-view="documents"] #reader{\n      display:flex!important;' in WORKSPACE_HTML
    assert "['bar','worktabs'].forEach" not in WORKSPACE_HTML
    assert 'z-index:55;width:min(400px,82vw);height:auto;max-height:none;' in WORKSPACE_HTML
    assert '#drawerbackdrop{display:none;position:fixed;inset:0;z-index:52;' in WORKSPACE_HTML
    assert '#worktabs{display:none!important}' in WORKSPACE_HTML
    assert '.doc-content table{border-collapse:collapse;margin:.6em 0;width:100%;max-width:100%;display:block;overflow-x:auto;box-sizing:border-box}' in WORKSPACE_HTML
    assert '.doc-content pre{background:var(--card-bg);border:1px solid var(--border);border-radius:6px;padding:.8em;overflow-x:auto;max-width:100%;box-sizing:border-box}' in WORKSPACE_HTML

    # 2. setActiveDoc 호출 시 선언적 컨트롤러로 문서 필터 및 카메라 맞춤 위임
    assert "wg.setActiveDoc(activeDoc || null);" in WORKSPACE_HTML
    assert "wg.setSelectedNode(null);" in WORKSPACE_HTML
    assert "if(!ids.length) resetGraphCamera(); else cameraToNodes(ids);" in WORKSPACE_HTML

    # 3. revealWorkspace 전환 시 열려 있는 reader 닫기 및 전체 그래프 맞춤
    assert "const r=document.getElementById('reader');\n  if(r && r.classList.contains('open') && typeof closeReader==='function') closeReader();" in WORKSPACE_HTML
    assert "if(name==='entities'){\n    setCenterView('entities', { pushHistory: pushHist });\n    if(!graphCamera && !activeDoc){\n      fitGraphContext();\n    }\n  }" in WORKSPACE_HTML
    assert "function docWithMostNodes()" in WORKSPACE_HTML
    assert "function getRecentDocId()" in WORKSPACE_HTML
    assert "function recordSelectedDoc(id)" in WORKSPACE_HTML


def test_document_detail_and_right_menu_includes_nodes():
    """document_detail이 문서의 연결된 노드를 포함하고 우측 패널에 '이 문서의 엔티티'로 렌더링되는지 검증."""
    conn = _db()
    _seed_two(conn)

    dd = document_detail(conn, "d1")
    assert dd is not None
    assert "nodes" in dd
    assert len(dd["nodes"]) == 2
    labels = [n["label"] for n in dd["nodes"]]
    assert "MCP" in labels
    assert "Claude Code" in labels

    assert "ws.ctx.doc_nodes" in WORKSPACE_HTML


def test_graph_engine_physics_and_rendering_backends():
    """선언적 SceneSpec 그래프 엔진: Unit-First 메타 레이아웃 + 3-파이프라인 WebGPU/Canvas2D 패리티 + 앱 연결 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. Option C fused layout: star-constellation buildStarHierarchy/packStars + live physics + superellipse/AABB strategies
    assert "class LayoutEngine {" in WORKSPACE_HTML
    assert "function buildStarHierarchy(" in WORKSPACE_HTML
    assert "function packStars(" in WORKSPACE_HTML
    assert "function superellipsePack(" in WORKSPACE_HTML
    assert "function aabbRelax(" in WORKSPACE_HTML
    assert "orbitSpeed: 0.012" in WORKSPACE_HTML
    assert "showUnitContours: false" in WORKSPACE_HTML
    assert "class Simulation {" not in WORKSPACE_HTML
    assert "function buildHierarchy(" not in WORKSPACE_HTML
    # 겹친 컨트롤은 카메라 맞춤·라벨 배치에서 피한다(렌즈/강도 툴바는 #gt-toolbar로 캔버스 상단에 고정 도킹)
    assert "fitAvoid: ['#degctl', '#zoomctl', '#layerstack']" in WORKSPACE_HTML
    assert "gt-toolbar" not in WORKSPACE_HTML
    assert "_fitInsets(extraOpts) {" in WORKSPACE_HTML
    assert "function getPhysicsOpts(nodeCount){" not in WORKSPACE_HTML
    assert "settleTimer" not in WORKSPACE_HTML
    assert "net.once('stabilizationIterationsDone'" not in WORKSPACE_HTML

    # 2. 렌더러 독립 프레임 버퍼(3-파이프라인) → WebGPU(WGSL) 우선, 실패·장치 손실 시 Canvas2D 폴백
    assert "const CONTOUR_STRIDE = 16;" in WORKSPACE_HTML
    assert "const EDGE_STRIDE = 20;" in WORKSPACE_HTML
    assert "const NODE_STRIDE = 12;" in WORKSPACE_HTML
    assert "const SHAPE_TENSION_RING = 3;" in WORKSPACE_HTML
    assert "class Frame {" in WORKSPACE_HTML
    assert "class WebGPURenderer {" in WORKSPACE_HTML
    assert "fn contourFragment(" in WORKSPACE_HTML and "fn edgeFragment(" in WORKSPACE_HTML and "fn nodeFragment(" in WORKSPACE_HTML
    assert "class Canvas2DRenderer {" in WORKSPACE_HTML
    assert "_fallbackToCanvas(err) {" in WORKSPACE_HTML
    assert "graphBackend" in WORKSPACE_HTML                                 # ?graphBackend=canvas2d 강제

    # 3. 노드 시각적 위계 및 밀집도 프리셋
    assert "function nodeRadiusFor(model, intel, idx) {" in WORKSPACE_HTML
    assert "function updateDegPresets(){" in WORKSPACE_HTML
    assert "class=\"deg-preset-btn\"" in WORKSPACE_HTML

    # 4. 5렌즈 + 강도 필터 + 사고 사슬 컨트롤 마커
    for lens in ("map", "focus", "bridge", "contradiction", "discovery"):
        assert f"'{lens}'" in WORKSPACE_HTML
    assert "const STRENGTH_TIERS = Object.freeze(['all', 'balanced', 'core']);" in WORKSPACE_HTML
    assert "window.ClaireWorkspaceGraph =" in WORKSPACE_HTML or "global.ClaireWorkspaceGraph =" in WORKSPACE_HTML

    # 5. hover/blur 및 모바일 탭 노드 상호작용 및 선택 상태 보존
    assert "this.emit('blur'" in WORKSPACE_HTML and "this.emit('hover'" in WORKSPACE_HTML
    assert "function canShowNodePop(id){" in WORKSPACE_HTML
    assert "showNodePop(id, cfg.x, cfg.y);" in WORKSPACE_HTML


def test_graph_engine_interaction_model():
    """선언적 엔진 상호작용: 렌즈 모프 코레오그래피·호버 포커스·감속 모션 존중·핀치/홀드 이벤트 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. 선언적 SceneSpec 전환 및 코레오그래피(구 vis 국소 물리 토글 제거)
    assert "morphDurationMs: 360" in WORKSPACE_HTML
    assert "resetLocalPhysicsNodes" not in WORKSPACE_HTML
    assert "fixed: {x: true, y: true}" not in WORKSPACE_HTML

    # 2. 호버 포커스(이웃 밖 흐리게) 및 흐름 패킷 설정
    assert "hoverFocus: true" in WORKSPACE_HTML and "contextAlpha: 0.42" in WORKSPACE_HTML
    assert "flowSpeed: 0.18" in WORKSPACE_HTML

    # 3. 감속 모션 설정이면 모프·애니메이션을 즉시 스냅한다
    assert "prefers-reduced-motion: reduce" in WORKSPACE_HTML

    # 4. 핀치 줌·길게 누르기·엔진 이벤트 이름
    assert "this._pinch" in WORKSPACE_HTML
    assert "this.emit('hold'" in WORKSPACE_HTML
    for event in ("click", "select", "hover", "blur", "dragStart", "dragEnd", "animationFinished", "stabilized", "zoom", "lensMorphComplete"):
        assert f"this.emit('{event}'" in WORKSPACE_HTML


def test_topological_structure_and_isolated_orbit_layout():
    """HD11 고립 노드/2노드 쌍 외곽 궤도 및 Unit-First Superellipse + AABB 0-겹침 배치 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. 구 applyTopologicalStructure 및 cl_anchor 제거, HD11 orbitBand 및 Unit-First 메타 배치 적용
    assert "function applyTopologicalStructure(" not in WORKSPACE_HTML
    assert "cl_anchor" not in WORKSPACE_HTML
    assert "orbitBand" in WORKSPACE_HTML
    assert "orbitBandGap: 48" in WORKSPACE_HTML
    assert "function computeAtlasHomeLayout(" in WORKSPACE_HTML

    # 2. vis 전용 엣지 스프링 튜닝은 없고 Superellipse + AABB 0% 겹침 이완을 사용
    assert "e.springConstant" not in WORKSPACE_HTML
    assert "function superellipsePack(" in WORKSPACE_HTML
    assert "function aabbRelax(" in WORKSPACE_HTML
    assert "PortalSubgraphStrategy" in WORKSPACE_HTML


def test_mobile_node_tap_popup_markers():
    """모바일 환경에서 노드 탭 시 롤오버 요약 팝업(nodepop) 지원 마커 검증."""
    # 1. CSS: @media (hover:none) 미차단, 반응형 최대폭 및 닫기/액션 버튼 스타일
    assert "@media (hover:none)" not in WORKSPACE_HTML
    assert "max-width:min(340px,calc(100vw - 24px))" in WORKSPACE_HTML
    assert "#nodepop .pclose" in WORKSPACE_HTML
    assert "#nodepop .pact" in WORKSPACE_HTML

    # 2. JS: 모바일/컴팩트 화면에서 노드 탭 시 showNodePop 및 패널 열기 분기
    assert "isCompactOrMobile: () => Boolean((compactMQ && compactMQ.matches) || (mobileMQ && mobileMQ.matches))" in WORKSPACE_HTML
    assert "showNodePop(id, cfg.x, cfg.y);" in WORKSPACE_HTML
    assert "function loadNode(id, hidePop=true, focusCamera=true, pushHist=true)" in WORKSPACE_HTML
    assert "openDetailPane()" in WORKSPACE_HTML


def test_adaptive_physics_and_visual_hierarchy_html_markers():
    """대규모 노드 밀집도 완화, 초기 뷰 정책 매트릭스 및 시각적 위계(Visual Hierarchy), 퀵 프리셋 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. 밀집도 퀵 프리셋 UI
    assert 'id="degpresets"' in WORKSPACE_HTML
    assert 'data-deg="0"' in WORKSPACE_HTML
    assert 'data-deg="1"' in WORKSPACE_HTML
    assert 'data-deg="2"' in WORKSPACE_HTML
    assert 'data-deg="5"' in WORKSPACE_HTML

    # 2. 적응형 초기 필터 및 초기 뷰 정책 매트릭스
    assert "function resolveInitialViewPolicy(" in WORKSPACE_HTML
    assert "if(totalCount >= 180)" in WORKSPACE_HTML
    assert "initialDeg = 2;" in WORKSPACE_HTML
    assert "curMinDeg = initialDeg;" in WORKSPACE_HTML

    # 3. 노드 크기 위계(00d13be9 별자리 크기 3.0~9.0px)
    assert "function nodeRadiusFor(model, intel, idx)" in WORKSPACE_HTML
    assert "Math.min(9, 3.5 + Math.sqrt(d) * 0.55)" in WORKSPACE_HTML


def test_progress_lists_no_double_bullets():
    """웹 적재(iprog) 및 조사(rprog) 진행 목록에서 불릿 중복(• •) 방지 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # li.textContent에 별도의 불릿('• ')을 중복 추가하지 않아야 함
    assert "li.textContent='• '" not in WORKSPACE_HTML
    assert "li.textContent='• '+" not in WORKSPACE_HTML
    assert "(ev.stage==='llm'?'⏳ ':'• ')" not in WORKSPACE_HTML

    # iprog 및 rprog 진행 메시지에서 선행 불릿 문자 자동 정제 및 1회 불릿 적용
    assert "document.getElementById('iprog')" in WORKSPACE_HTML
    assert "document.getElementById('rprog')" in WORKSPACE_HTML
    assert "#rprog, #iprog" in WORKSPACE_HTML


def test_reader_keyboard_navigation_markup_and_styles():
    """문서 읽기 키보드 탐색 및 포커스, 모바일 가로 스크롤 허용 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. #rbody의 tabindex 및 접근성 명시
    assert '<div class="rbody" id="rbody" tabindex="0" role="region" aria-label="${t:ws.reader.body}">' in WORKSPACE_HTML

    # 2. #rbody 및 블록 컨테이너 포커스 스타일
    assert "#reader .rbody:focus-visible{outline:1px solid var(--accent);outline-offset:-1px}" in WORKSPACE_HTML
    assert "#reader .rbody:focus:not(:focus-visible){outline:none}" in WORKSPACE_HTML
    assert ".doc-content table:focus-visible,.doc-content pre:focus-visible,.doc-content .mathblock:focus-visible" in WORKSPACE_HTML

    # 3. 데스크톱 overflow-x: hidden 유지 및 모바일 overflow-x: auto 적용, 모바일 레일 우측 여백 확보
    assert "#reader .rbody{padding:16px 42px max(28px,env(safe-area-inset-bottom)) 28px;overflow-y:auto;overflow-x:hidden" in WORKSPACE_HTML
    assert "overflow-y:auto!important;overflow-x:auto!important" in WORKSPACE_HTML
    assert "padding:8px 38px max(24px,env(safe-area-inset-bottom)) 16px!important" in WORKSPACE_HTML

    # 4. handleReaderKey 및 자동 포커스/접근성 함수 존재
    assert "function handleReaderKey(e)" in WORKSPACE_HTML
    assert "setupReaderAccessibleBlocks" in WORKSPACE_HTML
    assert "_scrollReaderBy" in WORKSPACE_HTML


def test_bibliographic_text_row_above_summary_and_docmeta_separation():
    """서지 정보는 지식 그래프의 전유물이며, 리더 및 패널, 공유 페이지에 문서 레벨 서지 행(.docbiblio)이 렌더링되지 않음을 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML, _SHARED_HTML

    # 1. 첫 행의 docmeta 에는 적재 메타데이터(초점, 파서, 절단 등)만 남고 서지 정보는 없음
    assert "function docMetaHtml(dc){" in WORKSPACE_HTML
    start = WORKSPACE_HTML.index("function docMetaHtml(dc){")
    end = WORKSPACE_HTML.index("function docBiblioHtml(dc){")
    doc_meta_fn = WORKSPACE_HTML[start:end]
    assert "서지 메타데이터" not in doc_meta_fn
    assert "author || pubAt" not in doc_meta_fn

    # 2. 리더, 패널, 공유 페이지에서 .docbiblio 행이 렌더링 파이프라인에 삽입되지 않음
    assert "h+=docBiblioHtml(dc);" not in WORKSPACE_HTML
    assert "h+=docBiblioHtml(dc);" not in _SHARED_HTML

    # 3. .docbiblio 스타일 클래스 미포함 검증
    assert ".docbiblio" not in WORKSPACE_HTML
    assert ".docbiblio" not in _SHARED_HTML


def test_open_ingest_shows_status_when_running():
    """적재가 실행 중일 때 적재 단추(openIngest)를 누르면 자료 적재 입력 폼 대신 적재 상태 화면을 표시하는지 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. openIngest() 내에 activeIngest 실행 중 상태 확인 및 renderIngestStatus() 호출 분기
    assert "if(activeIngest && activeIngest.running){\n    renderIngestStatus();\n    return;\n  }" in WORKSPACE_HTML

    # 2. renderIngestStatus() 함수 및 상태 뷰 식별자 검증
    assert "function renderIngestStatus(){" in WORKSPACE_HTML
    assert 'id="ingest-status-view"' in WORKSPACE_HTML
    assert "ws.ingest.state" in WORKSPACE_HTML
    assert '<ul id="iprog">' in WORKSPACE_HTML

    # 3. runIngest() 내 activeIngest 상태 초기화 및 실행 중 중복 호출 방지
    assert "if(activeIngest && activeIngest.running){\n    alert(tr(\"ws.ingest.busy\"));\n    renderIngestStatus();\n    return;\n  }" in WORKSPACE_HTML
    assert "activeIngest = {\n    running: true," in WORKSPACE_HTML


def test_common_header_height_and_component_synchronization():
    """3개 열 헤더(#docs .dhead, #centerhead, #detailhead)의 48px 높이 일치 및 검색창·탭 컴포넌트 34px 높이 동기화 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. 3개 열 헤더 높이가 모두 48px 및 border-bottom으로 통일되어 하단 경계선이 수평 일치함
    assert "#docs .dhead{height:48px;min-height:48px;box-sizing:border-box;" in WORKSPACE_HTML
    assert ".center-head-bar{\n    display:flex;align-items:center;justify-content:flex-start;gap:10px;\n    height:48px;min-height:48px;box-sizing:border-box;" in WORKSPACE_HTML
    assert "#detailhead{display:flex;align-items:center;justify-content:space-between;height:48px;min-height:48px;" in WORKSPACE_HTML

    # 2. 중앙 헤더 내 검색창(#barsearch)과 탭 컨트롤(.center-tabs)이 34px 높이와 6px 반경으로 상호 동기화됨
    # The rule of the palette button is in appbar.css (one application bar for all pages).
    assert ".palette-trigger{display:flex;align-items:center;position:relative;flex:1 1 130px;min-width:96px;width:100%;max-width:260px;height:34px;box-sizing:border-box;background:var(--panel-bg);border:1px solid var(--border);border-radius:6px;" in WORKSPACE_HTML
    assert ".center-tabs{display:inline-flex;align-items:center;gap:2px;height:34px;box-sizing:border-box;background:var(--sec-bg);padding:2px;border-radius:6px;" in WORKSPACE_HTML

    # 3. 우측 상세 닫기 버튼(#detailclose)도 34px 정사각 및 6px 반경으로 일치함
    assert "#detailclose{height:34px;width:34px;min-height:34px;min-width:34px;box-sizing:border-box;" in WORKSPACE_HTML


def test_matrix_confirm_button_and_redundant_close_removal():
    """Verify the volatile cockpit removes confirm/close/matrix controls and purge handlers."""
    from claire_bible.web.pages import WORKSPACE_HTML

    assert 'id="matrix-confirm-btn"' not in WORKSPACE_HTML
    assert 'id="matrix-close-btn"' not in WORKSPACE_HTML
    assert '.matrix-close-btn' not in WORKSPACE_HTML
    assert 'id="matrix-table"' not in WORKSPACE_HTML
    assert 'id="matrix-legend"' not in WORKSPACE_HTML
    assert 'id="matrix-cell-inspect-bar"' not in WORKSPACE_HTML
    assert "confirmPurgeMatrix" not in WORKSPACE_HTML
    assert "confirmMatrixView" not in WORKSPACE_HTML
    assert "renderHeatmapMatrix" not in WORKSPACE_HTML
    assert "document/matrix/purge" not in WORKSPACE_HTML
    assert "doc_matrix_confirmed_" not in WORKSPACE_HTML


def test_detailpane_title_and_duplicate_removal():
    """'메뉴 & 상세' 타이틀을 '상세 메뉴'로 변경하고, 우측 상세 패널(renderDocPanel)에서 본문 리더와 중복되는 원문 링크 및 요약 제거 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. 헤더 타이틀이 '문맥' 카탈로그 키로 변경됨
    assert '<strong data-i18n="context.title">' in WORKSPACE_HTML
    assert "<strong>메뉴 &amp; 상세</strong>" not in WORKSPACE_HTML

    # 2. renderDocPanel 에서 docmeta 아이콘 뱃지 태그 및 extraSourcesHtml(병합된 출처)가 제거되고 docMetaMessageHtml 호출
    start = WORKSPACE_HTML.index("function renderDocPanel(dc){")
    end = WORKSPACE_HTML.index("function focusNode(id, pushHist=true){")
    doc_panel_fn = WORKSPACE_HTML[start:end]

    assert "h+=docMetaMessageHtml(dc);" in doc_panel_fn
    assert "extraSourcesHtml(dc)" not in doc_panel_fn
    assert "docMetaHtml(dc" not in doc_panel_fn

    # 3. renderDocPanel 에서 요약 블록 및 요약 부재 안내 제거됨
    assert "<h3>요약</h3>" not in doc_panel_fn
    assert "synth" not in doc_panel_fn
    assert "문서에 요약/상세 내용이 없습니다." not in doc_panel_fn

    # 4. 중앙 리더(renderReader)에는 여전히 요약 및 원문 메타가 보존됨
    r_start = WORKSPACE_HTML.index("function renderReader(dc){")
    r_end = WORKSPACE_HTML.index("function updateReaderRail(){")
    reader_fn = WORKSPACE_HTML[r_start:r_end]
    assert "h+=docMetaHtml(dc);" in reader_fn
    assert "<div class=rsection>' + rtr(\"reader.section.summary\") + '</div>" in reader_fn


def test_default_graph_view_and_stream_tabs_separation():
    """최초 접속 및 로고 클릭 시 기본 화면이 전체 그래프로 복원되고, 의사결정 스트림은 본문/프레젠테이션/그래프와 별도의 박스로 분리됨을 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. 초기 body 및 기본 뷰가 home으로 설정됨
    assert '<body class="ro ctx-closed" data-auth-scope="unknown" data-active-pane="entities" data-center-view="home">' in WORKSPACE_HTML
    assert 'id="centertab-home" type="button" class="center-tab-btn" aria-current="page"' in WORKSPACE_HTML

    # 2. 로고(brand)는 루트("/")로 연결
    assert '<a class="brand" href="/" id="appbar-brand"' in WORKSPACE_HTML
    assert 'title="${t:nav.brand_home}"' in WORKSPACE_HTML

    # 3. enterHome() 및 resetHome() 호출 시 홈 뷰로 복원
    r_home_start = WORKSPACE_HTML.index("async function enterHome(")
    r_home_end = WORKSPACE_HTML.index("function selectDoc(id){")
    r_home_fn = WORKSPACE_HTML[r_home_start:r_home_end]
    assert "setCenterView('home');" in r_home_fn
    assert "document.title = HOME_TITLE;" in r_home_fn
    assert "function resetHome(){" in r_home_fn

    # 4. Verify the center navigation tabs (#centertabs) and verify that the retired Decision Stream UI is absent.
    assert '<nav id="centertabs" class="center-tabs"' in WORKSPACE_HTML
    assert '<nav id="streamtabs"' not in WORKSPACE_HTML
    assert 'id="centertab-stream"' not in WORKSPACE_HTML
    assert 'id="streamwrap"' not in WORKSPACE_HTML
    assert 'id="home-decisions"' not in WORKSPACE_HTML

    c_start = WORKSPACE_HTML.index('<nav id="centertabs"')
    c_end = WORKSPACE_HTML.index('</nav>', c_start)
    centertabs_content = WORKSPACE_HTML[c_start:c_end]

    # centertabs contains home, reader, graph, and presentation in order.
    assert 'id="centertab-home"' in centertabs_content
    assert 'id="centertab-documents"' in centertabs_content
    assert 'id="centertab-entities"' in centertabs_content
    assert 'id="centertab-presentation"' in centertabs_content
    assert 'id="centertab-syndication"' in centertabs_content
    assert centertabs_content.index('id="centertab-home"') < centertabs_content.index('id="centertab-documents"') < centertabs_content.index('id="centertab-entities"') < centertabs_content.index('id="centertab-presentation"') < centertabs_content.index('id="centertab-syndication"')
    assert 'id="centertab-stream"' not in centertabs_content


def test_docmeta_message_html_and_red_box_removal():
    """상세 메뉴에서 빨간 테두리 상자 안 내용(병합된 출처, 아이콘 뱃지 태그)이 제거되고 docmeta 롤오버 메시지가 직접 노출됨을 검증."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. getDocMetaMessages 및 docMetaMessageHtml 함수가 번들에 포함됨
    assert "function getDocMetaMessages(dc){" in WORKSPACE_HTML
    assert "function docMetaMessageHtml(dc){" in WORKSPACE_HTML
    assert "docmeta-message-box" in WORKSPACE_HTML

    # 2. renderDocPanel 내에 docMetaMessageHtml이 삽입되고 extraSourcesHtml 및 docMetaHtml 뱃지는 배제됨
    start = WORKSPACE_HTML.index("function renderDocPanel(dc){")
    end = WORKSPACE_HTML.index("function focusNode(id, pushHist=true){")
    panel_fn = WORKSPACE_HTML[start:end]

    assert "h+=docMetaMessageHtml(dc);" in panel_fn
    assert "extraSourcesHtml" not in panel_fn
    assert "docMetaHtml" not in panel_fn

    # 3. docMetaMessageHtml의 롤오버 메시지 생성 로직 검증: 원본 PDF 함께 적재, STT, CC, 부록/참고문헌 등
    fn_start = WORKSPACE_HTML.index("function getDocMetaMessages(dc){")
    fn_end = WORKSPACE_HTML.index("function renderReader(dc){")
    msg_fn = WORKSPACE_HTML[fn_start:fn_end]

    assert "reader.tag.bundle_tip" in msg_fn
    assert "reader.tag.stt" in msg_fn
    assert "reader.tag.cc" in msg_fn
    assert "reader.trunc.appendix_references" in msg_fn


def test_heatmap_matrix_mobile_and_visual_improvements():
    """Verify the concise factual cockpit markup, volatile handlers, and responsive CSS exist without heatmap table UI."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # Removed heatmap table, density bar, legend, and preview banner
    assert 'id="matrix-doc-btn"' not in WORKSPACE_HTML
    assert 'id="matrix-confirm-btn"' not in WORKSPACE_HTML
    assert 'id="matrix-cell-inspect-bar"' not in WORKSPACE_HTML
    assert 'id="matrix-table"' not in WORKSPACE_HTML
    assert 'id="matrix-legend"' not in WORKSPACE_HTML
    assert ".matrix-preview-cell" not in WORKSPACE_HTML
    assert ".matrix-density-gradient-bar" not in WORKSPACE_HTML
    assert "renderHeatmapMatrix" not in WORKSPACE_HTML
    assert "openHeatmapMatrix" not in WORKSPACE_HTML

    # Present concise factual cockpit markup and lifecycle helpers
    assert 'id="cockpit-stage-counter"' in WORKSPACE_HTML
    assert 'id="cockpit-elapsed-time"' in WORKSPACE_HTML
    assert 'id="cockpit-process-view"' in WORKSPACE_HTML
    assert 'id="cockpit-activity-panel"' in WORKSPACE_HTML
    assert 'id="cockpit-activity-log"' in WORKSPACE_HTML
    assert 'id="cockpit-staged-notice"' in WORKSPACE_HTML
    assert 'id="cockpit-resolution-panel"' in WORKSPACE_HTML
    assert 'id="cockpit-resolution-list"' in WORKSPACE_HTML
    assert 'id="cockpit-autoclose-hint"' in WORKSPACE_HTML
    assert "initIngestCockpitView" in WORKSPACE_HTML
    assert "disposeCockpitView" in WORKSPACE_HTML
    assert "openCockpitForDoc" in WORKSPACE_HTML
    assert "appendCockpitDecision" in WORKSPACE_HTML
    assert ".cockpit-process-view" in WORKSPACE_HTML
    assert ".cockpit-resolution-row" in WORKSPACE_HTML
    assert ".cockpit-decision-badge" in WORKSPACE_HTML


def test_mobile_view_improvements_and_drawer_navigation():
    """모바일 뷰 개선 설계 및 구현 5대 요구사항 검증:
    1. 센터 탭 유형 무관 한 줄 모두 포함
    2. 그래프 메뉴 본문 좌/우(이전/다음) 단추 제거
    3. 모바일 뷰 센터 탭 가장 왼쪽 본문 목록 단추 제공
    4. 본문 목록 단추 상호작용 시 왼쪽 팝업 드로어 열림
    5. 본문 보기 시 팝업이 아닌 본문 영역에 그대로 표시
    """
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. All center tab buttons stay on one line (mobile-doclist-btn, centertabs[reader, graph, presentation]), with no streamtabs.
    g_start = WORKSPACE_HTML.index('<div class="center-tab-group"')
    g_end = WORKSPACE_HTML.index('<div class="appbar-end" id="viewoptions">', g_start)
    g_tabs = WORKSPACE_HTML[g_start:g_end]
    assert 'id="mobile-doclist-btn"' in g_tabs
    assert 'id="centertab-documents"' in g_tabs
    assert 'id="centertab-entities"' in g_tabs
    assert 'id="centertab-presentation"' in g_tabs
    assert 'id="centertab-stream"' not in g_tabs
    assert 'id="streamtabs"' not in g_tabs
    # mobile-doclist-btn stays at the left end of the center tabs.
    assert g_tabs.index('id="mobile-doclist-btn"') < g_tabs.index('id="centertab-documents"') < g_tabs.index('id="centertab-entities"') < g_tabs.index('id="centertab-presentation"')
    # 모바일에서 센터 탭은 한 줄 nowrap 으로 유지
    assert "flex-wrap:nowrap;" in WORKSPACE_HTML

    # 2. 그래프 메뉴에서 미동작하던 본문 좌/우(stepGraphDoc -1/+1) 버튼 제거 확인
    assert 'id="graphdocprev"' not in WORKSPACE_HTML
    assert 'id="graphdocnext"' not in WORKSPACE_HTML
    assert 'id="graphdocpick"' in WORKSPACE_HTML

    # 3. 모바일 전용 본문 목록 버튼 스타일 (데스크톱 숨김, 모바일 표시)
    assert ".mobile-doclist-btn{display:none!important;" in WORKSPACE_HTML
    assert ".mobile-doclist-btn{\n      display:inline-flex!important;\n" in WORKSPACE_HTML

    # 4. 본문 목록 팝업 드로어 형태 (왼쪽 슬라이드, translateX) 및 닫기 버튼
    assert "body.docdrawer-open #docs" in WORKSPACE_HTML
    assert "transform:translateX(-105%)!important;" in WORKSPACE_HTML
    assert "transform:translateX(0)!important;" in WORKSPACE_HTML
    assert 'id="docclose"' in WORKSPACE_HTML
    assert "openDocDrawer" in WORKSPACE_HTML
    assert "closeDocDrawer" in WORKSPACE_HTML
    assert "toggleDocDrawer" in WORKSPACE_HTML

    # 5. 본문 보기는 팝업 모달이 아닌 중앙 작업 영역(#reader)에 그대로 표시
    assert 'role="dialog" aria-modal="true" aria-labelledby="rtitle"' not in WORKSPACE_HTML
    assert 'id="reader" class="workspace-pane" role="region" aria-label="${t:ws.view.documents_title}"' in WORKSPACE_HTML
    assert 'body[data-center-view="documents"] #reader{\n      display:flex!important;' in WORKSPACE_HTML











def test_list_pane_rename_and_windowed_document_list():
    """The list pane is named '목록', has one wrapper for the document lists and one container for the entity list, and pages the document list by 31."""
    from claire_bible.web.pages import WORKSPACE_HTML

    assert "본문 목록" not in WORKSPACE_HTML
    assert '<span class="btn-label">${t:nav.list}</span>' in WORKSPACE_HTML
    assert 'title="${t:ws.list.close}" aria-label="${t:ws.list.close}"' in WORKSPACE_HTML
    wrap_pos = WORKSPACE_HTML.index('<div id="doclistwrap">')
    ent_pos = WORKSPACE_HTML.index('<div id="entlist"')
    assert wrap_pos < WORKSPACE_HTML.index('id="pinnedhead"') < WORKSPACE_HTML.index('<div id="doclist">') < WORKSPACE_HTML.index('id="hiddenlist"') < ent_pos
    assert WORKSPACE_HTML.index('id="listtitle"') < WORKSPACE_HTML.index('id="stat"')
    assert '#docs[data-list="entities"] #doclistwrap{display:none}' in WORKSPACE_HTML
    assert '#docs:not([data-list="entities"]) #entlist{display:none}' in WORKSPACE_HTML
    assert "const LIST_PAGE = 31;" in WORKSPACE_HTML
    assert "function createWindowedList(" in WORKSPACE_HTML
    assert "if(typeof syncListPane === 'function') syncListPane();" in WORKSPACE_HTML


def test_entity_list_markup():
    """The graph view has an entity list with a sort control and filter chips. The E2E test proves that the graph and the list use one predicate."""
    from claire_bible.web.pages import WORKSPACE_HTML

    assert '<div id="entlist" role="list" aria-label="${t:ws.list.entities_label}"></div>' in WORKSPACE_HTML
    assert WORKSPACE_HTML.index('<div id="listbody">') < WORKSPACE_HTML.index('<div id="doclistwrap">') < WORKSPACE_HTML.index('<div id="enttools">') < WORKSPACE_HTML.index('<div id="entlist"') < WORKSPACE_HTML.index('id="listtopbtn"')
    assert 'data-sort="degree" aria-pressed="true" onclick="setEntitySort(\'degree\')">${t:ws.list.sort_degree}</button>' in WORKSPACE_HTML
    assert 'data-sort="name" aria-pressed="false" onclick="setEntitySort(\'name\')">${t:ws.list.sort_name}</button>' in WORKSPACE_HTML
    assert '<div id="entchips" role="status" aria-live="polite" hidden></div>' in WORKSPACE_HTML
    assert '#docs:not([data-list="entities"]) #enttools{display:none}' in WORKSPACE_HTML
    assert "'<h4>' + tr(\"ws.ent.observations\") + '</h4>'" in WORKSPACE_HTML
    assert "ws.ent.show_in_graph" in WORKSPACE_HTML
    assert "ws.ent.outside" in WORKSPACE_HTML


def test_node_detail_panel_markup_has_closed_source_rows_and_no_observation_section():
    """The node detail panel has no 관찰 · 주장 section, the heading 더 알아보기 has no emoji, and the summary of a source document is justified text."""
    from claire_bible.web.pages import WORKSPACE_HTML

    assert "관찰 · 주장" not in WORKSPACE_HTML
    assert "🔬 더 알아보기" not in WORKSPACE_HTML
    assert "'<h3>' + tr(\"ws.research.more\") + '</h3>'" in WORKSPACE_HTML
    assert "ws.node.show_in_list" in WORKSPACE_HTML
    assert "#panel .srcsum{margin:.35em 0 .2em;line-height:1.6}" in WORKSPACE_HTML
    assert "srcsum cb-prose cb-prose-clamp" in WORKSPACE_HTML
    assert "text-justify: var(--cb-prose-justify);" in WORKSPACE_HTML
    assert "overflow-wrap: break-word;" in WORKSPACE_HTML
    assert "line-break: strict;" in WORKSPACE_HTML
    assert "text-indent: 0;" in WORKSPACE_HTML
    assert "#panel .nodehead{position:sticky;top:calc(-1 * var(--drawer-pad-y));" in WORKSPACE_HTML
    assert "ws.node.no_summary" in WORKSPACE_HTML


def test_node_detail_docs_brief_omits_detail_text():
    """node_detail(docs_brief=True) gives the short source document fields. The default result keeps the full fields."""
    conn = _db()
    dbm.insert_document(conn, Document(id="d1", url="https://x/1", title="MCP 소개", raw_text="...", source_type="web", content_hash="h"))
    dbm.log_extraction(conn, document_id="d1", provider="mock", model="m", prompt_version="v", raw_response='{"summary":"MCP는 표준 프로토콜"}')
    dbm.upsert_entity(conn, Entity(id="e1", type="Concept", name="MCP", observations=["LLM 컨텍스트 표준"], sources=["d1"]))

    full = node_detail(conn, "e1")
    brief = node_detail(conn, "e1", docs_brief=True)
    assert set(full["documents"][0]) == {"id", "title", "url", "summary", "detail", "detail_format", "detail_html", "fetched_at", "lang", "summary_language", "content_language"}
    assert set(brief["documents"][0]) == {"id", "title", "url", "summary", "fetched_at", "has_detail", "source_type", "has_raw_file", "lang", "summary_language", "content_language"}
    doc = brief["documents"][0]
    assert doc["summary"] == "MCP는 표준 프로토콜" and doc["has_detail"] is False and doc["has_raw_file"] is False and doc["source_type"] == "web"
    assert {k: v for k, v in brief.items() if k != "documents"} == {k: v for k, v in full.items() if k != "documents"}
    dbm.set_document_detail(conn, "d1", "상세 본문")
    assert node_detail(conn, "e1", docs_brief=True)["documents"][0]["has_detail"] is True


def test_node_detail_docs_brief_has_raw_file_is_equal_to_document_detail():
    """has_raw_file of node_detail(docs_brief=True) is equal to has_raw_file of document_detail() for the same document: an original file in raw_inbox, an original file in the document meta, and no original file."""
    conn = _db()
    dbm.insert_document(conn, Document(id="d-inbox", url="file:///srv/a.pdf", title="inbox", raw_text="...", source_type="file", content_hash="h1"))
    dbm.insert_document(conn, Document(id="d-meta", url="https://x/2", title="meta", raw_text="...", source_type="web", content_hash="h2", meta={"original_requested_file": "/srv/b.pdf"}))
    dbm.insert_document(conn, Document(id="d-none", url="https://x/3", title="none", raw_text="...", source_type="web", content_hash="h3"))
    conn.execute("INSERT INTO raw_inbox(received_at, source, kind, payload, file_name, file_ref, document_id, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (1.0, "cli", "document", "", "a.pdf", "/srv/raw/1_a.pdf", "d-inbox", "done"))
    dbm.upsert_entity(conn, Entity(id="e1", type="Concept", name="MCP", sources=["d-inbox", "d-meta", "d-none"]))

    brief = {d["id"]: d["has_raw_file"] for d in node_detail(conn, "e1", docs_brief=True)["documents"]}
    assert brief == {"d-inbox": True, "d-meta": True, "d-none": False}
    for doc_id, expected in brief.items():
        assert store_queries.document_detail(conn, doc_id)["has_raw_file"] is expected
    assert store_queries.document_detail(conn, "d-inbox")["raw_file_name"] == "a.pdf"
    assert store_queries.document_detail(conn, "d-meta")["raw_file_name"] == "b.pdf"


def test_graph_json_includes_node_created_at():
    """graph_json() gives created_at in epoch seconds for each node."""
    conn = _db()
    ent = Entity(id="e1", type="Concept", name="MCP", created_at=1700001234.5)
    dbm.upsert_entity(conn, ent)
    data = store_queries.graph_json(conn)
    assert len(data["nodes"]) == 1
    node = data["nodes"][0]
    assert node["id"] == "e1"
    assert isinstance(node["created_at"], (int, float))
    assert abs(node["created_at"] - 1700001234.5) < 1e-6


def test_document_detail_includes_entity_aliases_and_preserves_detail():
    """Verify that document_detail gives entity aliases and keeps detail and detail_html unchanged."""
    conn = _db()
    _seed_two(conn)
    ent = Entity(
        id="ent-with-aliases",
        type="Concept",
        name="Structured Extraction",
        aliases=["Data Extraction", "Schema Extraction"],
        sources=["d1"],
    )
    dbm.upsert_entity(conn, ent)
    dbm.set_document_detail(conn, "d1", "Detailed article text for testing invariance.", format="md")

    detail_data = store_queries.document_detail(conn, "d1")
    assert detail_data is not None
    assert "nodes" in detail_data
    assert detail_data["detail"] == "Detailed article text for testing invariance."
    assert "detail_html" in detail_data
    assert "detail_format" in detail_data

    nodes_by_id = {node["id"]: node for node in detail_data["nodes"]}
    assert "ent-with-aliases" in nodes_by_id
    assert nodes_by_id["ent-with-aliases"]["aliases"] == ["Data Extraction", "Schema Extraction"]
    assert isinstance(nodes_by_id["ent-with-aliases"]["observations"], list)

    # Verify that an entity with no aliases gives an empty list
    ent_no_alias = Entity(
        id="ent-no-alias",
        type="Concept",
        name="No Alias Concept",
        aliases=[],
        sources=["d1"],
    )
    dbm.upsert_entity(conn, ent_no_alias)
    detail_data = store_queries.document_detail(conn, "d1")
    nodes_by_id = {node["id"]: node for node in detail_data["nodes"]}
    assert nodes_by_id["ent-no-alias"]["aliases"] == []
    assert nodes_by_id["e1"]["aliases"] == ["Model Context Protocol"]
    assert nodes_by_id["e2"]["aliases"] == []
    for node in detail_data["nodes"]:
        assert isinstance(node["aliases"], list)


def test_document_detail_gives_provider_and_model_of_latest_extraction():
    """document_detail() gives the provider and the model of the latest extraction row, and None for a document without a row."""
    conn = _db()
    _seed_two(conn)
    conn.execute("DELETE FROM extractions WHERE document_id='d1'")
    before = store_queries.document_detail(conn, "d1")
    assert before["extraction_provider"] is None and before["extraction_model"] is None
    conn.execute("INSERT INTO extractions(kb_id,document_id,provider,model,prompt_version,raw_response,created_at) VALUES (0,'d1','gemini','model-old','v1','{}',1.0)")
    conn.execute("INSERT INTO extractions(kb_id,document_id,provider,model,prompt_version,raw_response,created_at) VALUES (0,'d1','gemini','model-new','v1','{}',2.0)")
    conn.commit()
    after = store_queries.document_detail(conn, "d1")
    assert after["extraction_provider"] == "gemini"
    assert after["extraction_model"] == "model-new"
    assert after["detail"] == before["detail"] and after["detail_html"] == before["detail_html"]


def test_25d_elevation_graph_engine_and_workspace_ux_markers():
    """Verify CL5 2.5D elevation engine contracts, 3-pipeline ABI, and workspace UX markers in WORKSPACE_HTML."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. Zero external JS libraries and 16x16 inline currentColor icons (G1, G2).
    assert '"layers-25d":' in WORKSPACE_HTML
    for icon_name in ("map:", "bridge:", "tension:", "discovery:", "trail:"):
        assert icon_name in WORKSPACE_HTML
    assert "vis-network.min.js" not in WORKSPACE_HTML

    # 2. 3-pipeline renderer stride ABI (CONTOUR_STRIDE=16, EDGE_STRIDE=20, NODE_STRIDE=12, SHAPE_TENSION_RING=3) and pass-aware parity.
    assert "const CONTOUR_STRIDE = 16;" in WORKSPACE_HTML
    assert "const EDGE_STRIDE = 20;" in WORKSPACE_HTML
    assert "const NODE_STRIDE = 12;" in WORKSPACE_HTML
    assert "const SHAPE_TENSION_RING = 3;" in WORKSPACE_HTML
    assert "beginPass() {" in WORKSPACE_HTML
    assert "pass.draw(6, p.contourCount, 0, p.contourStart);" in WORKSPACE_HTML
    assert "pass.draw(6, p.edgeCount, 0, p.edgeStart);" in WORKSPACE_HTML
    assert "this._drawContours(ctx, frame, p.contourStart, p.contourStart + p.contourCount);" in WORKSPACE_HTML
    assert "this._drawEdges(ctx, frame, p.edgeStart, p.edgeStart + p.edgeCount);" in WORKSPACE_HTML

    # 3. Engine defaults to 2D (elevationMode: false), supports _project, DOMtoCanvas inversion, and diveToLayer.
    assert "elevationMode: false," in WORKSPACE_HTML
    assert "tiltAngle: ELEVATION_TILT || 0.58," in WORKSPACE_HTML
    assert "_project(wx, wy, wz) {" in WORKSPACE_HTML
    assert "DOMtoCanvas(pt) {" in WORKSPACE_HTML
    assert "diveToLayer(targetZ, duration) {" in WORKSPACE_HTML

    # 4. Layout keeps primary Atlas isolated and places aligned 2.5D portal subgraphs with caps.
    assert "const PortalSubgraphStrategy = {" in WORKSPACE_HTML
    assert "portalRadius: PORTAL_SATELLITE_RADIUS || 46," in WORKSPACE_HTML
    assert "portalMaxSatellites: PORTAL_MAX_SATELLITES || 6," in WORKSPACE_HTML
    assert "maxRemoteNodes: MAX_REMOTE_NODES || 48," in WORKSPACE_HTML

    # 5. Workspace UX: v1 layers=1 fetch, 2D/2.5D toggle, Layer Stack Legend with native switch, L/[/] shortcuts, and Cross-Layer Card with Dive button.
    assert "layers=1&max_remote_layers=3&max_remote_nodes=48" in WORKSPACE_HTML
    assert "btn.id = 'layer25d-btn'" in WORKSPACE_HTML
    assert "stack.id = 'layerstack'" in WORKSPACE_HTML
    assert '<input type="checkbox" switch' in WORKSPACE_HTML
    assert "e.key === 'l' || e.key === 'L'" in WORKSPACE_HTML
    assert "cycleLayerFocus(-1)" in WORKSPACE_HTML and "cycleLayerFocus(1)" in WORKSPACE_HTML
    assert "renderCrossLayerCardHtml" in WORKSPACE_HTML
    assert "diveIntoLayer" in WORKSPACE_HTML
    assert "pref-btn pref-btn-accent" in WORKSPACE_HTML
    assert "var(--error)" not in WORKSPACE_HTML
    from pathlib import Path
    app_js = (Path(__file__).resolve().parents[1] / "src" / "bible" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert "claire-switch" not in app_js


def test_graph_content_token_stability_and_invalidation_for_graph_json():
    """graph_content_token_from_conn ignores seen/pinned flags and detects entity, relation, document-hidden, and worldview mutations."""
    conn = _db()
    dbm.insert_document(
        conn,
        Document(id="d1", title="Doc 1", url="https://example.test/d1", canonical_url="https://example.test/d1", source_type="web", raw_text="body", fetched_at=1.0),
    )
    dbm.upsert_entity(conn, Entity(id="e1", type="Concept", name="Alpha", sources=["d1"]))
    dbm.upsert_entity(conn, Entity(id="e2", type="Concept", name="Beta", sources=["d1"]))
    dbm.upsert_relation(conn, Relation(id="r1", type="relates_to", source_id="e1", target_id="e2", sources=["d1"]))
    conn.commit()

    baseline = dbm.graph_content_token_from_conn(conn, 0)
    assert baseline is not None
    baseline_graph = graph_json(conn, include_hidden=False)

    dbm.set_document_seen(conn, "d1", False, kb_id=0)
    dbm.set_document_pinned(conn, "d1", True, kb_id=0)
    assert dbm.graph_content_token_from_conn(conn, 0) == baseline
    assert graph_json(conn, include_hidden=False) == baseline_graph

    assert dbm.set_document_hidden(conn, "d1", True, kb_id=0)
    after_hide = dbm.graph_content_token_from_conn(conn, 0)
    assert after_hide != baseline
    assert graph_json(conn, include_hidden=False)["nodes"] == []

    assert dbm.set_document_hidden(conn, "d1", False, kb_id=0)
    after_unhide = dbm.graph_content_token_from_conn(conn, 0)
    assert after_unhide != after_hide

    dbm.upsert_entity(conn, Entity(id="e1", type="Concept", name="Alpha", sources=["d1"], worldview="real"))
    conn.commit()
    assert dbm.graph_content_token_from_conn(conn, 0) != after_unhide


def test_constellation_atlas_and_meta_expansion_contracts():
    """Verify hydrated star-constellation layout, uncapped cumulative unit expansion, and hover-only expanded hull contracts."""
    from claire_bible.web.pages import WORKSPACE_HTML

    # 1. Atlas layout always forms star constellations even when server intelligence is hydrated.
    assert "if (intel && intel.hydratedFromServer && intel.serverLayoutCoords)" not in WORKSPACE_HTML
    assert "minZoom: 0.02," in WORKSPACE_HTML

    # 2. Uncapped cumulative expansion without zooming on expand.
    assert "while (cur.length > 2) cur.shift();" not in WORKSPACE_HTML
    assert "cleaned.length < 2" not in WORKSPACE_HTML
    assert "hoverOnly: !state.showUnitContours," in WORKSPACE_HTML

    # 3. Hover-only hull reveal, contourKind click routing, and zoom-in cursor.
    assert "this._hoverUnitId = null;" in WORKSPACE_HTML
    assert "_pushContourToFrame(frame, c)" in WORKSPACE_HTML
    assert "contourKind: contour ? contour.kind : null," in WORKSPACE_HTML
    assert "hoverContour.kind === 'unit_hull' ? 'zoom-in' : 'pointer'" in WORKSPACE_HTML



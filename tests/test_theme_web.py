from __future__ import annotations

from pathlib import Path
from starlette.testclient import TestClient

from bible.web.pages import inline_bundles
from claire.api import server
from claire.core.config import Settings
from claire_bible.web.pages import render_graph_html
from tests.single_mode import complete_admin_setup

# 테마 관리 UI는 루트 상세 메뉴에서 빠지고 콘솔이 쓰는 공유 모듈에만 있다.
MANAGE_PANELS_JS = (Path(__file__).resolve().parents[1] / "src" / "bible" / "static" / "js" / "manage_panels.js").read_text(encoding="utf-8")


def test_theme_web_ui_elements_in_template_and_graph_html(tmp_path: Path):
    s = Settings(
        db_path=str(tmp_path / "claire.db"),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="127.0.0.1",
    )
    page = render_graph_html(s)
    # The markup is in the page of the request. The page gets its CSS and JS through the page bundles that it names.
    html = inline_bundles(page)

    # 1. Header theme selector
    assert 'id="theme-picker-wrap"' in page
    assert 'id="theme-select"' in page
    assert 'id="theme-curr-icon"' not in html
    assert 'id="theme-plain-display"' in page
    assert 'id="theme-plain-icon"' not in html
    assert 'id="theme-plain-label"' in page
    assert 'onchange="switchKnowledgeTheme(this.value)"' in page

    # 2. Ingest form theme selector
    assert 'id="ingtheme"' not in html  # ingest writes only to the personal knowledge base (CT23)
    assert "renderThemeOptions" in html

    # 3. JavaScript theme management functions
    assert "async function fetchThemes()" in html
    assert "function renderThemeSelector()" in html
    assert "async function switchKnowledgeTheme(" in html
    assert "async function reloadThemeData(" in html
    assert "async function loadThemeDocuments()" in html
    assert "X-Claire-Theme" not in html  # the path selects the knowledge base (CT23)
    assert "claireKnowledgeTheme" not in html

    # 4. CSS styling
    assert ".theme-picker-wrap" in html
    assert ".theme-select-control" in html
    assert ".theme-plain-display" in html
    assert ".theme-select" in html
    assert ".ingest-theme-select" in html


def test_theme_web_root_endpoint_serves_selector(tmp_path: Path):
    s = Settings(
        db_path=str(tmp_path / "claire.db"),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="127.0.0.1",
    )
    app = server.create_app(s)
    # In single mode ``/`` gives 302 to ``/@{username}/`` after the first setup (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 2).
    username = complete_admin_setup(s.db_file)
    with TestClient(app, base_url=s.public_url) as client:
        response = client.get("/")
        assert [r.status_code for r in response.history] == [302]
        assert response.url.path == f"/@{username}/"
        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]
        assert 'id="theme-select"' in response.text
        assert 'onchange="switchKnowledgeTheme(this.value)"' in response.text
        # The page gets the function through the page bundles that it names.
        assert "async function switchKnowledgeTheme(" in inline_bundles(response.text)


def test_theme_web_single_kb_inlining_and_cls_prevention(tmp_path: Path):
    """단일 지식베이스 상태: CLS 방지(display:none 인라인) 및 0-RTT 설정 주입 검증."""
    s = Settings(
        db_path=str(tmp_path / "claire.db"),
    )
    html = render_graph_html(s)
    assert "themeMode: 'multi'" in html
    assert 'id="theme-picker-wrap" title="Select the knowledge theme (change the database)" style="display:none"' in html
    assert 'Default knowledge base' in html


def test_theme_web_multi_mode_inlining(tmp_path: Path):
    """멀티 테마 모드: 2개 이상 테마 존재 시 인라인 렌더링 및 디스플레이 활성화 검증."""
    from claire.store.knowledge_base import KnowledgeBaseManager

    s = Settings(
        db_path=str(tmp_path / "claire.db"),
    )
    tm = KnowledgeBaseManager(s)
    tm.define_kb("AI 및 로보틱스", description="인공지능 연구", knowledge_type="real")

    html = render_graph_html(s)
    assert "themeMode: 'multi'" in html
    assert 'id="theme-picker-wrap" title="Select the knowledge theme (change the database)" style="display:inline-flex"' in html
    assert 'AI 및 로보틱스' in html


def test_theme_selector_ux_and_modification_features(tmp_path: Path):
    """테마 선택기의 단일 아이콘/일련번호 미표시 및 웹 UI 테마 변경 기능 탑재 검증."""
    s = Settings(
        db_path=str(tmp_path / "claire.db"),
    )
    html = inline_bundles(render_graph_html(s))

    # 1. 헤더 선택기 옵션에 중복 아이콘(${icon}) 및 일련번호(${idStr})가 포함되지 않음 확인
    assert "function renderThemeSelector()" in html
    # renderThemeSelector 내에서 `<option value="${t.id}" ...>${label}${lockStr}</option>` 패턴으로 렌더링됨
    assert "${label}${lockStr}</option>" in html

    # 2. 테마 관리(콘솔 공유 모듈 renderThemeManager) 내에 테마 수정 UI(수정 버튼, 수정 폼) 및 전송 함수 탑재 확인
    assert "openThemeManager" not in html
    html = MANAGE_PANELS_JS
    assert "showThemeEditForm" in html
    assert "hideThemeEditForm" in html
    assert "updateThemeFromUI" in html
    assert "editthemep-label-" in html
    assert "editthemep-desc-" in html
    assert "editthemep-icon-" not in html
    assert 'id="newthemep-icon"' not in html
    assert "editthemep-pub-" in html
    assert '<span data-icon="edit"></span> ${esc(trKey("console.js.panels.themes.edit"))}' in html

    # 3. 기본 지식베이스(ID 0) 제외 추가 테마 삭제 UI(삭제 버튼 및 deleteThemeFromUI 함수) 탑재 확인
    assert "deleteThemeFromUI" in html
    assert 'alert(trKey("console.js.panels.themes.default_no_delete"))' in html
    assert '<span data-icon="trash"></span> ${esc(trKey("common.action.delete"))}' in html
    assert '<span data-icon="trash"></span> ${esc(trKey("console.js.panels.themes.delete_full"))}' in html


def test_theme_web_has_no_focus_controls(tmp_path: Path):
    """The focus is sealed (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 13.7, CT28): the UI has no control for the default focus of a knowledge base or for the focus of one document."""
    s = Settings(
        db_path=str(tmp_path / "claire.db"),
    )
    page = render_graph_html(s)
    graph_html = inline_bundles(page)

    # 1. The knowledge base manager of the console has no field and no label for the default focus.
    for marker in ('id="newthemep-focus"', "editthemep-focus-", "console.js.panels.themes.focus_prefix", "default_focus"):
        assert marker not in MANAGE_PANELS_JS, marker

    # 2. The ingest dialogs have no focus input. They show the notice for fictional material.
    assert 'id="ingfocus"' not in graph_html
    assert 'id="reingfocus"' not in graph_html
    assert 'id="regenfocus"' not in graph_html
    # The ingest dialog has no standing note about fiction (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 11).
    assert 'id="ingest-fiction-notice"' not in page
    assert 'id="btn-ingest-create-kb"' not in page


def test_theme_web_retired_icon_and_knowledge_manager_absent(tmp_path: Path):
    """Verify retired KB icon and per-KB knowledge manager UI elements are absent."""
    from claire.store.knowledge_base import KnowledgeBaseManager

    s = Settings(
        db_path=str(tmp_path / "claire.db"),
    )
    tm = KnowledgeBaseManager(s)
    tm.define_kb("일반 테마", knowledge_type="real")

    graph_html = inline_bundles(render_graph_html(s, include_private=True))
    html = MANAGE_PANELS_JS

    for marker in (
        "editthemep-sorcerer-",
        "newthemep-sorcerer",
        "editthemep-icon-",
        "newthemep-icon",
        "console.js.panels.themes.opt_manager",
        "console.js.panels.themes.opt_icon",
        "console.js.panels.themes.manager_prefix",
    ):
        assert marker not in html, marker

    for marker in ("updateDrawerManager", 'id="drawermanager"', 'id="theme-curr-icon"', 'id="theme-plain-icon"'):
        assert marker not in graph_html, marker




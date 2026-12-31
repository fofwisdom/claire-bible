# 구현 상태: 알려진 제약 · 보류 결정 · 테스트 기준선

기준일: 2026-12-31 (`claire.db` v102, `client.db` v28, `auth.db` v12) · 대상 독자: 기능을 바꾸는 에이전트 · 근거 태그: [`PROVIDERS.md`](PROVIDERS.md)와 같다(`[코드]`, `[실측]`, `[결정]`, `[미검증]`)

이 문서는 **치명적이지 않은** 구현 상태만 적는다. 버그는 아니지만 알고 시작해야 하는 제약, 소유자가 보류한 결정, 이미 실패하는 테스트가 대상이다. 작업 전에 해당 절만 읽으면 따로 분석하지 않고 착수할 수 있게 쓴다.

- **보안 문제는 적지 않는다.** 소유자에게 직접 보고한다.
- 동작 명세는 각 정본 문서에 있다. 이 문서는 그 정본에 없는 "현재 한계"만 담는다.
- 항목을 해결하면 그 커밋에서 항목을 지운다. 새 제약이 생기면 그 커밋에서 추가한다.

---

## 1. 홈 화면 `목록` (좌측 목록 창) · 문맥 패널

홈과 본문 뷰는 문서 목록, 그래프 뷰는 엔티티 목록을 기본으로 보이고 `#listswitch`로 전환한다(용어: [`GLOSSARY.md`](GLOSSARY.md) `목록`). 두 목록 모두 31개씩 보이고 스크롤하면 더 보인다. 우측 문맥 패널(`aside#detailpane`)은 선택이 있거나 그래프 뷰일 때만 열린다.

### 1.1 코드 위치

| 대상 | 위치 |
| :--- | :--- |
| 홈 화면 (개요) | `renderHome()`, `renderHomeMap()`, `drawHomeMiniMap()`, `renderHomeMaintenance()`, `loadHomeStats()`, `resolveHomeView()`, `enterHome()` (`src/bible/static/js/app.js`), `#homewrap` (`src/bible/templates/index.html`) |
| 홈 단계 띠 (HW-8) | `renderHomeFlow()`, `paintHomeFlow()` (`src/bible/static/js/app.js`), `#home-flow` (`src/bible/templates/index.html`), `.home-flow` (`src/bible/static/css/workspace.css`). owner에게만 보이고 `GET /api/feeds`, `GET /api/federation/following?limit=1`, `GET /api/federation/status`, `GET /api/federation/timeline?limit=1`, `GET /stats`의 건수를 쓴다. 실패한 경로의 건수는 보이지 않는다 |
| 목록 전환 및 접기/펼치기 | `listMode()`, `syncListPane()`, `toggleListPane()`, 저장소 키 `claireListOpen` (`src/bible/static/js/app.js`), 호출: `setCenterView()` (`src/bible/static/js/reader.js`), 구 `#listswitch`·`setListOverride()`·`#listtoggle` 퇴역 |
| 문맥 패널 (온디맨드) | `hasContext()`, `isContextOpen()`, `setContextUserOpen()`, `openContextPanel()`, `closeContextPanel()`, `contextOpenButton()`, `syncWorkspaceLayout()`, 저장소 키 `claireContextOpen` (`src/bible/static/js/app.js`), `#detailpane` · `#detailclose` (유일한 닫기) · 열기 단추 `#rctxbtn` · `#gctxbtn` · `#botnav-context` |
| 좁은 화면 하단 바·시트 (≤720px) | `openDocDrawer()`, `closeDocDrawer()`, `openDrawer()`, `closeDrawer()`, `closeAllDrawers()` (`src/bible/static/js/app.js`), `#botnav` (`src/bible/templates/index.html`, `src/bible/static/css/workspace.css`) |
| 31개 창 표시와 무한 스크롤 | `createWindowedList()`, 상수 `LIST_PAGE` |
| 문서 목록 데이터 | `docMainPager` · `docFilterPager`, `loadDocPage()`, `refreshDocs()`, `ensureDocLoaded()`, `loadDocsById()` |
| 엔티티 목록 | `renderEntityList()`, 표시 조건 `isNodeListed()` (그래프 `applyView()`와 같은 조건, [`GRAPH_ENGINE.md`](GRAPH_ENGINE.md) §10) |
| 노드 상세 패널 | `renderPanel()`, `srcRowHtml()`, `showNodeInList()`, 요청 순서 `nodeLoadSeq` |
| 문서 문맥 3탭 및 출처·대조 단계 배지 (HW-3) | `renderDocPanel()`, `renderDocLinksTab()`, `renderDocEntitiesTab()`, `renderDocSourceTab()`, `switchDocCtxTab()`, `#panel`의 `keydown` 리스너, 출처 배지는 `docMetaHtml()`, `resolutionStageBadge()` (`src/bible/static/js/app.js`), `docMetaHtml()`, `renderReader()` (`src/bible/static/js/reader.js`), `.ctx-tabs`, `.src-badge`, `.stage-*` (`src/bible/static/css/workspace.css`) |
| 로컬 그래프 (문맥 패널 연결 탭, HW-4) | `renderLocalGraphHtml()`, `setEntityHoverHighlight()`, `clearEntityHoverHighlight()` (`src/bible/static/js/app.js`), `#ctx-local-graph-slot` (`renderDocLinksTab()`), `.ctx-local-graph` (`src/bible/static/css/workspace.css`), 링 1 최대 24개, 링 2 최대 12개, 초과 시 미표시 개수 안내 |
| 리더 엔티티 마크 및 서버 별칭 (HW-5) | `document_detail()` (`src/claire/store/queries.py`의 `nodes[].aliases`), `applyEntityMarks()`, `clearEntityMarks()`, `setReaderEntityMarkHover()`, `clearReaderEntityMarkHover()` (`src/bible/static/js/reader.js`), `::highlight(claire-entity)` (`src/bible/static/css/reader.css`), `#rlegend` (`src/bible/templates/index.html`), 본문 400,000자 초과 또는 후보 300개 초과 시 마크 비활성화 |
| 그래프 인사이트 목록 및 뷰 간 엔티티 상세 (HW-6) | `renderGraphInsights()`, `getGraphInsightLists()`, `deselectEntity()` (`src/bible/static/js/app.js`), `#ctx-insights`, `.ctx-insight-row`, `.backlink` |
| 명령 팔레트 (HW-7) | `ClaireCommandPalette` (`src/bible/static/js/command_palette.js`), `<dialog id="cmdpalette">` · `#palettebtn` (`src/bible/templates/index.html`), `.cmd-palette` (`src/bible/static/css/workspace.css`), `openCommandPaletteFromMenu()` (`src/bible/static/js/app.js`) |
| 선 아이콘 공용 모듈 (HD4를 `/syndication`, `/settings`, `/admin`, 문서 리더 메타 태그, 공유 페이지, 홈 작업 영역에 적용) | `ClaireIcons.svg()`, `ClaireIcons.hydrate()` (`src/bible/static/js/icons.js`), `.lineicon` · `[data-icon]` (`src/bible/static/css/theme.css`), `icon_html()` (`src/claire/api/accounts_routes/common.py`), `ConsoleSectionSpec.icon` (`src/claire/api/accounts_routes/console.py`), 명령 팔레트의 `iconName`. 마크업은 빈 `data-icon` 요소를 쓰고 모듈이 `currentColor` 인라인 SVG로 채운다. 홈 작업 영역의 패널·메뉴·상태 배너(`app.js`, `index.html`)도 같은 규칙을 쓴다. 채운 모양은 `class="filled"`를 쓴다(즐겨찾기 별). 텔레그램 단추 이름은 범위 밖이다. `textContent`로 쓰는 상태 문구와 `<option>`은 아이콘 없이 글자만 둔다. 규칙은 [`PRINCIPLES.md`](../PRINCIPLES.md) G1. 테스트: `e2e/line_icons.spec.js`, `tests/test_ui_line_icons.py` |
| 서버 페이지 | `documents_page()` (`src/claire/store/queries.py`), 커서 `decode_documents_cursor()` (`src/claire/store/db.py`), 계약: [`API_HTTP_CONTRACT.md`](API_HTTP_CONTRACT.md) `GET /documents` |
| 테스트 | `tests/test_documents_paging.py`, `tests/test_graphview.py`, `e2e/workspace.spec.js`의 `document list with server pages`, `node detail panel and node request order`, `home view (HW-1, HW-2)`, `document context panel (HW-3)`, `command palette (HW-7)` |

### 1.2 문서 목록의 제약 [코드]

1. 즐겨찾기 목록과 숨김 목록은 각각 최대 300개다(요청 하나씩, `pinned=1`, `hidden=1`).
2. 딥링크(`?doc=`)는 요청 한 번으로 최대 300개를 더 받는다. 목록 앞 331개 밖의 문서는 리더에서 열리지만, 사용자가 그 위치까지 스크롤하기 전에는 목록에 행이 보이지 않는다.
3. 필터 문자열은 입력이 300ms 멈춘 뒤 서버로 보낸다(`DOC_FILTER_DELAY`). 서버의 `LIKE`는 ASCII 문자만 대소문자를 무시한다. 서버는 저장된 요약을 비교하고, 목록 행은 정리한 요약을 보인다. 그래서 마크업 문자에서 결과가 다를 수 있다.
4. 백그라운드 새로고침은 각 목록의 첫 페이지만 다시 받는다. 뒤 페이지의 변경(제목, 읽음 표시, 삭제)은 페이지나 지식 테마를 다시 불러와야 보인다. 그래서 `#listtitle`의 전체 수가 받은 행과 삭제 건수만큼 다를 수 있다.
5. 그래프 뷰 문서 선택기의 이전/다음은 클라이언트가 아는 문서 안에서만 움직인다.
6. 클라이언트는 식별자를 JavaScript 문자열 순서로, 서버는 SQLite 바이트 순서로 비교한다. 애플리케이션이 만드는 식별자(ASCII)에서는 두 순서가 같다.

### 1.3 엔티티 목록과 상세 패널의 제약 [코드]

1. 타입별 숨김 칩은 없다. 범례는 타입을 색으로만 보이고 타입 토글이 없다.
2. 연결 수 막대의 최대값은 클라이언트 노드 집합에서 계산한다(`stats.max_degree`와 같은 값).
3. 출처 문서 행의 출처 유형 배지는 원래 값(`web`, `file`)을 보인다. 번역은 i18n 단위 IP2-2의 범위다.
4. 출처 문서 요약은 양쪽 정렬이다. CJK 문장에서 간격이 어절 사이에만 몰리지 않도록 `.srcsum`만 `word-break:normal`이다(본문 기본값은 `keep-all`).

### 1.4 홈 화면과 문맥 패널의 제약 [코드]

1. 적재·재생성·조사·종합의 양식과 결과는 문맥 패널(`#panel`)에 그린다. 이때 `openDetailPane()`이 `contextPinned`를 켜므로 홈 뷰에서도 패널이 열린다.
2. 좁은 화면에서 엔티티를 고르면 문맥 시트가 열린다. 목록 드로어가 열려 있을 때는 열지 않는다(엔티티 목록의 행이 상세를 보인다).
3. 지식 맵의 「브리지」 목록은 문서가 0개인 엔티티를 넣지 않는다.
4. 엔티티 마크의 클릭·호버 판정은 캐럿 위치와 범위 사각형을 함께 본다. 줄 끝 여백이나 문단 옆 여백은 마크로 판정하지 않는다. 마크 후보는 엔티티 이름과 별칭뿐이고 식별자는 후보가 아니다.
5. 상단 바의 `/syndication` 링크(`#syndlink`)와 홈의 단계 띠(`#home-flow`)는 owner에게만 보인다. 띠의 세 링크는 `/syndication?stage=collect|ingest|publish`로 간다. 타임라인·안 읽음·멘션·게시 문서 수는 `/syndication` 단계 막대와 같은 값이다(FP4-5, `FEDERATION.md` 19절).
6. 좁은 화면(≤720px)에서 뷰 전환은 하단 바(`#botnav`)에 있고, 명령 팔레트 단추는 상단 바의 둘째 줄에 남는다. 목록 필터(`#q`)는 목록 서랍 안에 있다. 하단 바에는 프레젠테이션 단추가 없다.
7. 본문 상단의 태그는 모두 `.prov.det` 모양이다. 원문이 잘린 문서는 원문 배지 하나만 보이고(글자 수 포함), 잘린 이유는 배지의 툴팁과 `data-trunc`에 있다. 적재 모델 배지(`.model-badge`)는 원문 배지 오른쪽에 있고 값은 `GET /document`의 `extraction_model`이다. 모델이 없으면 에이전트 플러그인 추출은 `extraction_client`(에이전트 플러그인 이름)를, 서버 프로바이더 추출은 `extraction_provider`를 표시한다. 공유 페이지는 원문 배지가 없어 기존 절단 태그를 유지한다.

### 1.5 Application bar of all pages [code]

Current behavior: [`WEBUI.md`](WEBUI.md) §2. Design principles: [`HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md`](../design/HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md).

| Item | Position |
| :--- | :--- |
| Rules of the bar | `src/bible/static/css/appbar.css` (`.appbar`, `.bar-brand-group`, `.appbar-center`, `.appbar-end`, `.bar-icon-btn`, `.bar-ingest-btn`, `.bar-auth`, `.palette-trigger`, theme picker). `src/bible/web/pages.py` puts the file in the bundles of the workspace and of `/syndication`; the console loads it as a link. |
| Workspace | `<header id="bar" class="appbar">` (`src/bible/templates/index.html`) |
| `/syndication` | `<header id="synd-bar" class="appbar">` and the view toolbar `.synd-toolbar` (`src/bible/templates/syndication.html`, `src/bible/static/css/syndication.css`). `renderTopBar()` (`src/bible/static/js/syndication_live.js`) hides the theme picker when there is one theme. |
| Console | `<header class="appbar console-topbar">` and the script of the light and dark switch (`src/claire/api/templates/console_shell.html`), `_build_theme_selector_html()` (`src/claire/api/accounts_routes/console.py`) |
| Tests | `e2e/app_bar.spec.js` (same structure, height, and background on the three pages; the switch applies to the other pages; narrow screen). `_assert_workspace_syndication_rule()` in `tests/test_pwa_mobile_view.py`, `tests/test_pwa_restoration.py`, and `tests/test_pwa_mobile_view_adversarial_challenger1.py`. |

Limits:

1. The workspace links to `/syndication` only from the bar (`#syndlink`, for the owner) and from the stage strip. `/syndication` is not in the manifests and is not a view of the workspace.
2. `/syndication` and the console do not show the authentication state. The console link of the workspace goes to `/admin` for an administrator and to `/account` for other accounts; the link of `/syndication` goes to `/settings/reader`.
3. The text of `/syndication` is in the catalogs (`synd.*`; the knowledge base view has `synd.kb.*`, test `e2e/syndication_i18n.spec.js`). The text of the console is in the catalogs (unit IP2-2: `console.*` for the text that the server renders, `console.js.*` for the console scripts; tests `test_each_console_page_follows_the_interface_locale` and `e2e/console_i18n.spec.js`). The workspace, the share page, and the public directory are in the catalogs (unit IP2-3: `ws.*`, `reader.*`, `share.*`, `directory.*`; the server resolves the slots of the page for the locale of the request; tests `tests/test_i18n_workspace.py` and `e2e/workspace_i18n.spec.js`). Not in the catalogs: `console_syndication.js` and text that an API response supplies (for example the progress messages of the ingestion cockpit) ([`I18N_DESIGN.md`](../design/I18N_DESIGN.md)).
4. The login and setup pages, the shared document page, and the public pages have no application bar.

### 1.6 보류 결정 [결정]

| 항목 | 결정 (2026-11-13) |
| :--- | :--- |
| HD8 태블릿 폭(721–1100px) | 작업하지 않았다. 문맥 패널은 이 폭에서 서랍이다. |
| `documents`의 `(kb_id, fetched_at DESC, id DESC)` 인덱스 | 넣지 않는다. 여러 사용자의 목록을 함께 보고 쓰는 프로젝트의 상세 설계에서 스키마 변경과 함께 정한다([`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md)). 지금은 요청마다 일치 행을 정렬한다. |

---

## 2. 전역 비활성·퇴역 UI 기능 [결정]

발표(프레젠테이션) 토글은 전역으로 꺼져 있고 없어질 수 있다(E2E 테스트는 2026-11-13에 제거됨; [`PRESENTATION.md`](PRESENTATION.md)는 재설계를 위해 봉인됨). 사용자 홈(`#home-decisions`)과 작업 영역의 의사결정 스트림 UI(`#centertab-stream`, `#streamtabs`, `#streamwrap`) 및 레거시 `/dedup/*` UI(`#dedupbtn`, `#modal-dedup`)는 DM7(2026-12-05)에서 퇴역·제거되었고, 히트맵 매트릭스(`#matrixwrap`, `#matrix-table`, `documents.meta["heatmap_matrix"]`, `review_heatmaps`, `POST /document/matrix/purge`) 역시 `claire.db` v95(`src/claire/store/db.py::_migrate_v95_strip_heatmap_matrix`, [GRAPH_BUNDLE_REVIEW.md](GRAPH_BUNDLE_REVIEW.md) §3)에서 제거되었다. 의사결정 스트림 백엔드(`src/claire/extract/decision.py`, `documents.meta["resolution_log"]`, `/resolution/decisions`, `/resolution/rollback`, `review_decisions`를 내보내는 `src/claire/ops/graph_bundle_review.py::_export_decisions_and_heatmaps`)만 유지된다.

---

## 3. E2E 테스트 기준선 [실측]

2026-11-15 기준 `e2e/workspace.spec.js` 전체 실행(47개)에서 아래 테스트가 이미 실패한다. 이 실패는 다른 작업의 결과가 아니다. 새 실패만 조사한다.

| 테스트 | 상태 |
| :--- | :--- |
| `shared document page allows scrolling …` | 실패. 헤딩 마커가 5개 이상이어야 하는데 2개다. 홈 개편 전 커밋(`60fe8f87`)에서도 같은 결과다. 원인 [미검증] |
| `telegram bot ingest dynamically suspends active graph …` | 실패. 원인 [미검증] |
| `Unified Ingest Cockpit renders 5-stage horizontal milestone stepper …` | 간헐 실패 |
| `accessing Claire Bible during active ingest boots directly into heatmap …`, `provider management lives in the admin console …` | 전체 실행에서만 간헐 실패하고 단독 실행은 통과한다. 앞 테스트의 상태가 넘어오는 것으로 보인다 [미검증] |

- 모바일 테스트 5개(`mobile primary view …` 등)는 하단 바(`#botnav`) 기준으로 고쳤고 통과한다. 좁은 화면으로 시작하면 첫 화면이 본문 뷰다(`initialCenterView()`).
- 2026-11-24: `e2e/provider_settings.spec.js` replaces the old provider routing and lineage spec, and the workspace test `admin providers checks capabilities …` is gone with the capability lock of the old provider page. Each test of the new spec has its own seed token; the first test saves on the E2E server (`data/providers.json` of the repository) and restores the values.
- 간헐 실패(2026-12-11 기준, 에이전트 추출 페이로드와 무관): `e2e/worldview_firewall.spec.js` T1-F4-01과 `e2e/tbox_inference_propositions.spec.js` T1-F8-02·T1-F8-03. 연합 Offer 두 개가 한 엔티티로 병합되어야 하는데 두 개가 남는다. 단위 테스트 `tests/test_cb_manuscript_backup.py`는 긴 `TMPDIR`과 `-n auto`에서 AF_UNIX 경로 길이 때문에 실패하고 단독 실행은 통과한다.
- 시드 DB의 로그인 토큰은 한 번만 쓸 수 있다. owner 세션이 필요한 테스트는 `e2e/seed_db.py`에 자기 토큰을 둔다.
- 실행: `bash scripts/e2e.sh run [<spec>.spec.js]`. 실행은 분리된 백그라운드 세션(`setsid` 슈퍼바이저, 포트별 `data/e2e-runs/active-<포트>`로 추적)에서 돈다. 시작한 터미널이나 에이전트 세션이 끝나도 실행은 계속되고, 실행이 죽어도 세션은 남는다. git worktree에서도 메인 저장소의 `.venv`·`e2e/node_modules`를 재사용한다. `cd e2e && npx playwright test`는 쓰지 않는다.
  - 명령: `run`(시작하고 끝까지 기다림), `start`(시작만 하고 바로 돌아옴), `wait [초]`, `status`, `watch`(출력 따라가기), `tmux`(tmux 세션에서 `watch`), `stop`. 인자가 없으면 스펙 파일마다 Playwright 프로세스를 따로 띄우고, 인자가 있으면 한 프로세스에 그대로 넘긴다.
  - 제한: 전체 실행 1800초(`CLAIRE_E2E_RUN_TIMEOUT`), Playwright 프로세스 하나 600초(`CLAIRE_E2E_SPEC_TIMEOUT`)와 `globalTimeout` 9분(메모리 상한 강제는 없음). 시간 제한에 닿으면 실행을 죽이고 `status`가 이유(`timeout`)를 알린다. 전체 실행은 약 20분이다(2026-12-10, 스펙 70개, 가장 큰 `workspace.spec.js`가 약 2분 10초).
  - 결과: `data/e2e-runs/<실행 id>/`에 `specs.tsv`(스펙별 종료 코드·초·요약), `<스펙>.log`(테스트 출력), `<스펙>.server.log`(서버 출력), `supervisor.log`, `run.log`(전체 출력), `pid`, `result`를 둔다. `latest`가 마지막 실행을 가리키고 최근 10개만 남긴다.
  - 종료 코드(`run`, `wait`): 0 통과, 1 실패, 2 시간 제한·`stop`으로 중단, 3 기다린 시간 안에 끝나지 않음.
  - 배경(2026-11-17): 에이전트 세션이 Playwright를 다섯 시간 넘게 "실행 중"으로 보였다. journal 기록으로는 그동안 Playwright가 돌지 않았다(마지막 실행은 약 3.5분 만에 끝났다). 실행이 세션의 전경 명령에 묶여 있었고, 시간 제한과 세션 밖에서 볼 수 있는 상태가 없어서 멈춘 세션과 도는 테스트를 구분할 수 없었다.
  - Playwright가 `e2e/seed_db.py`로 시드 DB를 만들고 포트 8766에 서버를 띄운다(시작 제한 30초). `CLAIRE_E2E_BASE_URL`을 지정하면 외부 서버를 사용하고 자체 `webServer`는 띄우지 않는다.
- 전체 `pytest`는 모두 통과한다. 시간이 약 9분 걸리고, 임시 파일이 `/tmp/pytest-of-<user>`에 실행마다 1GB 가까이 쌓인다. `/tmp`가 작은 환경에서는 `TMPDIR`과 `--basetemp`를 다른 볼륨으로 준다(`--basetemp`는 `TMPDIR` 안에 두어야 asciidoctor 테스트가 통과한다).

---

## 4. 영역별 알려진 제약 [코드]

문서 개편(2026-11-16)에서 코드와 대조해 찾은 제약이다. 각 영역의 현재 동작은 링크한 구현 문서에 있다.

### 4.1 적재 ([`INGESTION.md`](INGESTION.md))

1. 플러그인([INGESTION.md](INGESTION.md) §2.2)의 제약: (a) `permissions.network_modules`로 직접 접속하는 모듈(`yt_dlp`, `youtube_transcript_api`)은 플러그인 호스트 목록의 검사를 받지 않는다. (b) import 검사는 정적이라 import를 숨긴 코드를 막지 못한다. (c) 다이제스트 계산과 import 사이에 파일이 바뀌면 바뀐 코드가 실행된다(컨테이너에서는 플러그인 폴더가 읽기 전용이라 호스트에서만 바꿀 수 있다). (d) `claire.naver_clip`의 미디어 스트림 호스트는 녹화된 응답(`*.pstatic.net`)에서 정했다. 실제 스트림이 다른 호스트에서 오면 호스트 검사가 막는다 [미검증]. (e) 콘솔 업로드는 없다. 설치는 플러그인 폴더에 폴더를 넣는 것이다. (f) 실행 중 새 플러그인 코드는 프로세스를 다시 시작해야 반영된다.
2. 올린 MP4·오디오 파일을 읽는 로컬 미디어 리더가 없다. 미디어 경로는 `fetch_video`(yt-dlp, 로컬 경로 [미검증])로 가고, 복합 메시지의 미디어 파일은 `fetch_file`에서 실패한다.
3. 복합 적재의 PDF 첨부는 `required=False`라서 `data/raw/attachments/`에 저장되지 않는다. `save_inbound_file`의 수신 사본만 남는다.
4. 옛 `Docling` 기본 라벨이 남아 있다: `composite.py`(`parser_requested`/`parser_used` 기본값), `src/claire/telegram/bot.py`의 PDF 대체 안내문, `reader.js`와 `reader.tag.docling_fallback` 카탈로그 키.
5. YouTube `raw_text`는 `video_max_extract_chars`가 아니라 `raw_char_budget`(20,000자)을 쓴다. 의도인지 [미검증].
6. 추출 모드(AED4-rev): 재적재·재생성 창에는 추출 모드 선택이 없고 API로만 다시 추출한다(에이전트 플러그인으로 다시 추출하려면 에이전트가 `extract_stage(document_id=…, force=True)`를 쓴다). 문서 복사(`/api/syndication/dispatch`)는 창이 없어 계정의 기본 모드를 쓴다. v45 이전의 `raw_inbox` 행은 모드가 없어 재시도 때 계정의 기본 모드를 쓴다. 대기열로 적재한 피드·타임라인 항목은 추출 전에도 `linked`를 받지만 문서는 추출 뒤에 보인다.

7. AI 프로바이더 화면(PROVIDER_SETTINGS_SIMPLIFICATION_DESIGN.md): `PATCH /providers`에는 단계 인증과 관리자 감사 기록이 없다(서버 등급은 단계 인증·감사가 있는 `/admin/server`로 옮겼다). 이미지 해석(VLM)은 서버 환경 변수 `CLAIRE_ENABLE_VLM_TRANSCRIPTION`·`CLAIRE_VLM_*`로만 켜고 끄며 화면은 상태만 보인다. `POST /providers/check`(옛 화면의 실시간 잠금 검사)는 남아 있지만 화면이 부르지 않는다. 저장 뒤 설정 캐시는 웹 프로세스에서만 비우므로 다른 프로세스(봇, 작업 루프)는 다시 시작할 때까지 옛 값을 쓸 수 있다 [미검증].

### 4.2 추출과 링크 확장 ([`EXTRACTION.md`](EXTRACTION.md), [`EXPANSION.md`](EXPANSION.md))

1. `diagnose_google_block` has no caller after the host-cli provider `AntigravityProvider` was deleted in `AE8` (2026-11-21). `evaluate_summary_verdict` also has no caller: the agent path has no summary verdict gate ([`EXTRACTION_PATH_PARITY_DESIGN.md`](../design/EXTRACTION_PATH_PARITY_DESIGN.md)).
2. `multihop_candidates`는 엣지를 만들지 않는다(2홉 누락 링크는 구상: [`MISSING_LINK_DISCOVERY_IDEAS.md`](../ideas/MISSING_LINK_DISCOVERY_IDEAS.md)). Phase 2의 선언적 TBox(지금 `tbox-v2`), 명제 저장(`SCHEMA_VERSION = 66`, `propositions`·`proposition_evidence`), 결정론적 규칙 추론(`RULE_SYMMETRY`, 유한 `RULE_TRANSITIVE`, `RULE_ACYCLIC`, `RULE_CONTRADICTION`)은 각 `kb_id` 안에서 구현되었으나(`Invariant T4`, `PRINCIPLES.md` A2), Phase 3 교차 레이어 브리지(`SCHEMA_VERSION = 71`, `src/claire/ontology/bridges.py`, `src/claire/store/layer_bridges.py`, `src/claire/collaboration/layer_lexicon.py`, `extract-v12`)는 비오염 읽기 전용 포인터와 bounded `<reference_layer_lexicon>` 그라운딩만 제공하며 **[결정] 기반 세계관(base-worldview) 교차 KB 추론 상속은 실행하지 않는다(`CB5`, `Invariant L4`).** 세계관은 엔티티와 명제 단위다([`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md), 스키마 v85–v87, `extract-v15`, `agent-extract-v4`): 문서와 개인 KB에는 세계관이 없고, 추출이 엔티티·관찰·관계마다 `real`·`fictional`을 판정하며, `real` 공유 KB 기여는 허구 진술을 뺀 투영본만 복사한다. 판정 전 문서(v85가 모든 판정을 비웠다)는 `real` 공유 KB로 기여할 수 없고(`worldview_unjudged`), 소유자가 판정(`POST /api/v1/kbs/personal/.../worldview-judgement`, `claire judge-worldview`)이나 재생성을 실행해야 한다. (`[코드]`, 테스트: `tests/test_worldview_*.py`, `tests/test_tbox_*.py`, `tests/test_cross_layer_*.py`, `tests/test_store_v66_propositions.py`, `tests/test_client_extraction_ae5.py`, `tests/test_cb_manuscript.py`.)
3. 동일 주제 출처 병합 복원은 실패한 재추출이 이미 커밋한 엔티티를 남긴다.
4. 선호 언어는 추출 요약·상세 출력 언어에 쓰이지 않는다. 출력은 항상 한국어다.
5. 추출 경로 동등화([`EXTRACTION_PATH_PARITY_DESIGN.md`](../design/EXTRACTION_PATH_PARITY_DESIGN.md))의 남은 제약:
   - (a) `src/claire/collaboration/contributions.py::build_graph_from_extraction`은 공유 저장 함수(`extraction_store.py`) 밖의 세 번째 저장 루프이고, 관계에 `props.proposed_type`을 쓴다.
   - (b) 스키마 v82가 신뢰도를 고친 관계에서 나온 `RULE_TRANSITIVE_*` 추론 엣지는 다음 추론 실행까지 옛 감쇠 값을 유지한다.
   - (c) 재추출의 dry run 게이트는 이전 실행의 엣지를 본다. 커밋은 그 엣지를 지우므로, 뒤집힌 엣지가 dry run에서만 거짓 `tbox_cycle_detected`를 낼 수 있다.
   - (d) 재추출이 `keep_entity_ids`로 남긴 엔티티는 이전 실행의 관찰을 관찰 명제 없이 유지한다.
   - (e) 에이전트 판단 요청(`J-A`): 요청 id에 질문 문장의 해시가 들어가므로, 앞 엔티티의 SAME 답이 공유 후보를 바꾸면 뒤 질문이 새 id로 다시 열린다. 후보를 공유하는 엔티티가 N개 이어지면 dry run이 약 N번까지 필요할 수 있고, 서버는 횟수를 제한하지 않는다. dry run은 시뮬레이션 동안 쓰기 잠금을 잡고 임베딩 프로바이더가 준비되어 있어야 한다(`PO8`). 임베딩 캐시 키에는 계정이 없어서, 같은 모델과 같은 프레임 글이면 다른 계정의 키로 계산한 벡터를 쓴다. 스키마 v83 단계가 실패하면 다음 `init_db`까지 dry run이 500을 낸다.
6. 엔티티·명제 단위 세계관([`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md))의 남은 제약:
   - (a) v85 이전에 적재한 문서는 모두 미판정이다. 서버는 판정을 스스로 시작하지 않는다(프로바이더 토큰을 쓰기 때문, 에이전트 결정 `AD8`). 판정 전에는 `real` 공유 KB 기여가 `worldview_unjudged`로 거부된다.
   - (b) 초기 단위 세계관 설계의 `AD9` 보류는 `claire.db` v88([`WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md`](../design/WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md), [`EXTRACTION.md`](EXTRACTION.md) §10)에서 해결되어, `maintain` 역량(`owner` 범위)으로 `PATCH /api/v1/kbs/{kb}/entities/{entity_id}/worldview`·`PATCH /api/v1/kbs/{kb}/propositions/{proposition_id}/worldview`를 통해 단위별 `human_curated` 판정을 저장할 수 있다. 다만 문서 전체 재추출 시 `worldview_source = 'human_curated'`만 보존되며, 기존 추출 json에 남지 않은 수동 관찰은 별도로 유지되지 않는다.
   - (c) 병합 롤백(`POST /resolution/rollback`)은 엔티티의 세계관을 되돌리지 않는다. 롤백 페이로드에 이전 세계관이 없어서, 롤백한 문서가 처음 판정한 세계관이 남는다.
   - (d) 연합 전송 형식에는 단위 세계관이 없다(새 JSON-LD 용어는 소유자가 호스팅해야 한다, 에이전트 결정 `AD12`). 받은 문서의 단위는 받는 공유 KB의 지식 유형을 실효 세계관으로 갖는다. `claire:knowledgeType`을 선언하지 않은 제안은 거부한다.
   - (e) 판정 품질과 `extract-v15` 프롬프트는 실제 프로바이더로 측정하지 않았다.

### 4.3 판정 기록과 그래프 ([`GRAPH_BUNDLE_REVIEW.md`](GRAPH_BUNDLE_REVIEW.md), [`GRAPH_ENGINE.md`](GRAPH_ENGINE.md))

1. 홈의 `#home-decisions` 카드와 작업 영역의 의사결정 스트림 UI(`#centertab-stream`, `#streamtabs`, `#streamwrap`)는 퇴역했고, 히트맵 매트릭스 UI 및 저장소(`#matrixwrap`, `#matrix-table`, `review_heatmaps`)도 `claire.db` v95에서 제거되었다([GRAPH_BUNDLE_REVIEW.md](GRAPH_BUNDLE_REVIEW.md) §3). 백엔드(`src/claire/extract/decision.py`, `documents.meta["resolution_log"]`, `/resolution/decisions`, `/resolution/rollback`, `review_decisions`를 내보내는 `src/claire/ops/graph_bundle_review.py::_export_decisions_and_heatmaps`)만 유지된다.
2. `POST /resolution/rollback`(owner)은 동작하지만 UI 단추는 없다. 롤백 페이로드에는 관계 재연결과 흡수 엔티티 스냅샷이 없다. 레거시 근사 중복 병합(`merge_documents`·`/dedup/*`)은 제거되었고, 스키마 `v70` 기반의 비파괴 문서 병합·분리(`src/claire/store/document_merge.py`, `claire doc-merge`, `/api/v1/kbs/{kb}/document-merges/*`, `/moderation/kb/{n}?tab=merge`, `/settings/kb?tab=personal`, `/admin/graph`)로 대체되었다.
3. 그래프 엔진 보류: 서버 측 좌표 캐시, 수천 노드에서 호버·라벨 후보의 공간 격자(GRAPH_ENGINE.md §13). 2.5D 고도 모드(`elevationMode`, `layers=1` 포털 서브그래프, Layer Stack Legend, Cross-Layer Card 및 Dive)는 구현되었으며 기본값 `elevationMode = false`를 유지한다(`GRAPH_ENGINE.md` §2.2).
4. 별칭 교정([`ALIAS_CORRECTION_DESIGN.md`](../design/ALIAS_CORRECTION_DESIGN.md), AC1–AC8, 2026-12-01)은 구현되어 있다: 적재 때 별칭 제외와 진입 검사, 적재 뒤 Detect, 일괄 점검, 자동 교정, 중복 판정, `/admin/graph`, 교정 건 패널, CLI `claire alias-correction`. 일괄 점검 스위치의 초기값은 꺼짐이고 임계값과 실행 상한에는 값이 없다. 서버 관리자가 `/admin/graph`에서 정하기 전에는 Route가 모두 `unsure`이고 자동 교정이 없다. 제약:
   - (a) 서킷 차단기, 분당 요청 한도, 일괄 점검 잠금은 프로세스마다 따로다. API 프로세스(콘솔 "지금 점검"), `refresh-loop`(예약 점검), CLI가 같은 때에 일괄 점검을 돌릴 수 있다. 교정 건의 상태는 비교 후 쓰기로 지킨다.
   - (b) 예약 일괄 점검은 `refresh-loop` 안에서만 돈다(따로 서비스가 없다). `refresh-loop`가 돌지 않으면 예약 점검도 없다. 콘솔의 점검은 API 프로세스의 스레드에서 돈다. 프로세스가 도중에 끝나면 그 일괄 점검 행은 끝난 시각 없이 남는다 [미검증].
   - (c) 계정 백업은 교정 건, 동작 기록, 별칭 제외(`kb_id`가 있는 테이블)를 담지만 질의, 판정, 일괄 점검 기록은 담지 않는다([`ACCOUNTS.md`](ACCOUNTS.md) §14.5).
   - (d) 연합 발신 페이로드는 저장된 추출(`extractions.raw_response`)을 쓴다. 따라서 별칭 제외나 진입 검사로 빠진 별칭과 옛 추출의 틀린 별칭이 다른 서버로 간다. 별칭 제외는 이 서버의 해소에서만 작동한다. (권위 식별자 송출은 `src/claire/federation/knowledge/actors.py::_wire_extraction`이 세계관별로 분리한다: `real` KB는 `sameAs`, `fictional` KB는 `/ns/v3` `basedOn`만 보내며 `fictional` KB의 `sameAs`는 금지된다.)
   - (e) 공유 지식 베이스의 협력자는 역량 `maintain`이 있어 API로 판정할 수 있지만, 패널은 `/moderation/kb/{n}`의 설정 탭(중재자와 관리자)에만 있다. 자동 교정 알림도 협력자에게 가지 않는다.
   - (f) 중복 판정은 엔티티 쌍 검토 항목만 만들고 병합하지 않는다(D5). 제외된 버전 별칭이 있어도 벡터 관문이 문서를 그 가족 엔티티로 보낼 수 있다. 다른 엔티티의 이름도 별칭도 아니고 버전 토큰도 없는 틀린 별칭은 찾지 못한다.
   - 테스트 기준선 [실측] (2026-12-01, AC7 작업 트리): `PYTHONPATH=.:src uv run pytest -n 4 tests --ignore=tests/test_presentation.py` 4335 통과, 118 건너뜀, 실패 0. E2E `admin_graph.spec.js`, `public_about.spec.js`, `public_home.spec.js`, `support_pipeline.spec.js` 8개 통과. Phase 1/2 단위·통합 회귀 스위트: `tests/test_worldview_*.py`, `tests/test_tbox_*.py`, `tests/test_store_v66_propositions.py`, `tests/test_client_extraction_ae5.py`, `tests/test_cb_manuscript.py`. git worktree에서는 `e2e/node_modules`가 없으면 Playwright가 상위 폴더의 다른 버전을 읽어 "No tests found"로 끝난다.
5. Gemini Decisions 그림자 평가([`DECISIONS_SHADOW_DESIGN.md`](../design/DECISIONS_SHADOW_DESIGN.md), DSH0–DSH7, 2026-12-07)는 구현되어 있다: 엔티티 판정의 `plain`·`context` 요청, 관계 판정 기록(`documents.meta["relation_log"]`)과 문서당 관계 요청, 검토 항목의 사전 라벨, 번들 검토 스키마 6, `/laboratory/shadows`의 카드, 한 엔티티의 판정자 호출 동시 실행. 스위치의 초기값은 꺼짐이다. 남은 제약:
   - (a) 평가 실행(설계 §11)은 스위치를 켠 뒤 14일치 데이터가 있어야 한다. 현재 역할은 그림자(shadow)뿐이다.
   - (b) 무료 등급에서는 분당 토큰 한도 때문에 요청 일부가 `http_429`로 기록될 수 있고, 연속 3회 실패 뒤 600초 동안 호출을 멈춘다. 서킷 차단기는 프로세스마다 따로다.
   - (c) 엔티티 판정자의 실패는 여전히 `judge_different`로 기록된다(Jev 설계 R7). 관계 판정 기록만 실패를 따로 남긴다.
6. **[code] `/admin/graph` contradiction view and `heal_graph` cleanup**: Active `contradiction_group_id` counts and groups are shown read-only in `#admin-graph-contradictions` (`content_kbs` scope only) on `/admin/graph` without erasing source text or raw facts (`PRINCIPLES.md` A1). When documents or relations are removed via `src/claire/store/db.py::purge_document_cascade`, `src/claire/store/db.py::rollback_document_graph_contributions`, or direct SQL `DELETE FROM documents` followed by `src/claire/store/db.py::heal_graph`, orphaned propositions whose backing relations or documents were deleted are pruned and `src/claire/store/inference.py::detect_and_tag_contradictions` refreshes surviving `contradiction_group_id` tags.

### 4.4 문서 형식과 프레젠테이션 ([`DOCUMENT_FORMAT.md`](DOCUMENT_FORMAT.md), [`PRESENTATION.md`](PRESENTATION.md))

1. 프레젠테이션 HUD와 미준비 페이지(`src/bible/slides/hud.py`, `src/bible/slides/views.py`)는 이모지 아이콘과 카탈로그 키 없는 한국어를 쓴다(G1, i18n 규칙 위반).
2. 여러 본문을 함께 내보내는 기능(PDF, EPUB, 묶음)은 설계가 없다.

### 4.5 인터페이스 언어 ([`I18N.md`](I18N.md))

1. `purge_document_cascade()`(`src/claire/store/db.py`)의 CLI 진행 줄은 한국어다(`claire purge`). ID6은 영어를 요구한다. `heal_graph()`의 진행 줄(`doctor --heal`, `audit --heal`)은 2026-12-01에 영어가 되었다.
2. `app.js`(재적재 대상 placeholder)에 고정 한국어가 있다.
3. 카탈로그 키 `cli.preflight.header`와 `resolve_cli_locale()`은 쓰이지 않는다.

### 4.6 계정, 공개 사이트, MCP ([`ACCOUNTS.md`](ACCOUNTS.md), [`PUBLIC_SITE.md`](PUBLIC_SITE.md), [`API_AND_MCP_GUIDE.md`](API_AND_MCP_GUIDE.md))

1. (끝남, 2026-11-29) `/admin/idp`의 프로토타입 카드(로그인 정책, 시뮬레이터)는 없앴다. 화면은 실제 API만 쓴다: IdP 항목 추가·편집·삭제, client secret, IdP 점검, 초대 가입과 신뢰 가입 스위치([`ACCOUNTS.md`](ACCOUNTS.md) §5.9, §10).
   - 외부 IdP 가입의 알려진 한계: `offline_access` scope를 쓰지 않는 OpenID Connect IdP(Google은 `access_type=offline`)의 항목으로는 가입할 수 없다(로그인·연결은 된다). IdP 상태 확인은 grant가 있는 계정만 본다(`/admin/idp`의 확인 밖 목록, [`ACCOUNTS.md`](ACCOUNTS.md) §10 "IdP 상태 확인").
2. `og:site_name`은 고정 문자열 "Claire Bible"이고 `CLAIRE_SITE_NAME`을 쓰지 않는다.
3. robots `Disallow` 목록에 `/admin`, `/settings`, `/api`, `/@{username}/` 경로가 없다.
4. sitemap 캐시는 문서를 숨겨도 지워지지 않고 TTL(기본 900초)을 기다린다. 한 테마의 오류와 공유 토큰 생성 중 `sqlite3.OperationalError`는 무시되어 일부만 담긴 sitemap이 정상처럼 보인다(C2).
5. `KnowledgeBaseManager.get_kb(None)`은 관리자 기본 테마가 없으면 `is_personal` 테마나 테마 0으로 대체한다.
6. MCP: `mcp_telemetry` records `client_id` attribution (`oauth:<id>` / `api:<id>` / `env:*`), and general MCP read/write tools do not enforce per-credential call rate limits, whereas agent extraction calls share per-grant sliding-hour limits across MCP, API v1, and the web API (`src/claire/api/extraction_rate_limit.py`: `120` stage, `1,200` read, `600` submit per grant; `240`/`2,400`/`1,200` per account; [EXTRACTION.md](EXTRACTION.md) §9, [TELEMETRY.md](TELEMETRY.md)). Built-in OAuth 2.1 Authorization Server routes (`/oauth/*`, `/.well-known/oauth-authorization-server`, `/device`, `/api/me/oauth/grants`, `/api/v1/me/oauth/grants`) are active under `BO1`–`BO9`; legacy Rauthy Resource Server routes and `/api/me/mcp/clients` are retired. Out of all 36 MCP tools (including Shared KB case/scribe/synthesis/event tools and `layer_list`, `bridge_list`, and `include_bridges` on `entity_get`/`graph_context`), 35 tools operate strictly on SQLite without calling any LLM or provider, while `extract_submit` calls the configured embedding provider (`embed_many`) as the sole precomputed-embedding provider exception (`AED7`, [API_AND_MCP_GUIDE.md](API_AND_MCP_GUIDE.md) §3.2).

### 4.7 운영, 텔레메트리, 데이터 ([`TELEMETRY.md`](TELEMETRY.md), [`OPERATIONS.md`](OPERATIONS.md), [`FEDERATION.md`](FEDERATION.md))

1. `telemetry.db`의 모든 연결(`connect_telemetry`)이 DDL·ALTER를 실행한다. Support Bundle 진단 조회도 읽기 전용이 아니다.
2. 텔레메트리 자동 정리는 없다. `claire telemetry --prune`만 지운다. 보관 기한 30일은 설정할 수 없다.
3. 프로바이더 텔레메트리(`provider_telemetry`)를 기록하는 코드가 없다. 유일한 기록자였던 `AntigravityProvider`는 `AE8`에서 삭제되었고(2026-11-21), 예전 행은 읽기 경로에 남는다. MCP 텔레메트리는 계속 기록된다.
4. `cb-manuscript update`는 업데이트 전 백업을 자동으로 만들지 않는다. backup v1 manifest는 `claire.db` 하나만 검증한다.
5. 데이터 저장 배치 DS-3(계정별 관리자 적재 한도)은 구현되지 않았다.
6. 연합 FP4 보류 항목: D2(계정별 발신 속도 한도), D4/RD12(외부 연결 계정), 피드 자동 적재 규칙(계정별 차단·숨김·신고 `D1`은 `FN7b`에서 구현됨, [FEDERATION.md](FEDERATION.md) 참조).
7. Support Bundle의 MCP 추적 열(`kb_id`, `document_id`, `detail`)은 2026-11-24 이후의 `extract_*` 호출에만 있다. 그 전 호출은 `extraction_trail.json`의 `mcp_calls`에 없고 `MCP_TRAIL_ABSENT`로 보인다. 계정 범위 번들은 내 계정의 노트·문서만 추적한다: 멤버가 다른 계정의 공개 문서나 공유 지식 베이스 문서의 링크를 넣으면 번들을 만들지 않는다(404 `target_not_found`).
8. 서버 서포트 번들의 만들기 경로가 둘이다: `/support/bundles` 화면이 쓰는 `POST /api/support/bundles` / 공개 API `POST /api/v1/support/bundles`와 레거시 별칭 `POST /support/bundle`(`Deprecation: true`, `Link: </api/v1/support/bundles>; rel="successor-version"`). 등록부는 서버 번들을 만든 관리자를 기록하지 않으므로 관리자 목록은 모든 서버 번들을 보인다.

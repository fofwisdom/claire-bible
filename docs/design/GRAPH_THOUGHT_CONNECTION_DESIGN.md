# 목적에 맞는 시각화를 위한 그래프 개선 설계 (`GRAPH_THOUGHT_CONNECTION_DESIGN`)

- **문서 식별자**: `DESIGN-GRAPH-THOUGHT-CONNECTION-20261219`
- **리비전**: `Rev. 6` (Option C 별자리 기본 복원·메타-그래프/유기적 윤곽선/동심원 초점 융합, `문서`/`엔티티` 모드 엄격 분리, 우측 `#entity-dock` + 중앙 온톨로지 점검 작업공간, Schema v96 논리 모순/타입 규칙 불일치 분리 원칙 반영)
- **상태**: 구현 완료 (`GT-D1`–`GT-D9` 및 Option C 융합 → 현재 구현 정본: [`../implementation/GRAPH_ENGINE.md`](../implementation/GRAPH_ENGINE.md), [`../implementation/WEBUI.md`](../implementation/WEBUI.md), [`../implementation/SCHEMA_VERSIONING.md`](../implementation/SCHEMA_VERSIONING.md), [`../implementation/openapi.yaml`](../implementation/openapi.yaml))
- **작성일 / 개정일**: 2026-12-19 (Rev. 6: 2026-12-20)
- **시각 프로토타입**: [`prototypes/graph_thought_connection_prototype.html`](prototypes/graph_thought_connection_prototype.html) (Rev. 2: 진입 표면 전환, 합성 결합도 `W(u,v)` 및 Disparity 백본, 3단계 모션 안무·시맨틱 줌, AS-IS·안 A·안 B·안 C, 사고 사슬·동심원 피벗·이중 브리지, 인터랙티브 데이터 흐름·워크플로우 청사진, 넓게/좁게, 밝게/어둡게)
- **관련 문서**: [`../implementation/GRAPH_ENGINE.md`](../implementation/GRAPH_ENGINE.md), [`../implementation/WEBUI.md`](../implementation/WEBUI.md), [`../implementation/THEMES.md`](../implementation/THEMES.md), [`../implementation/PERMALINKS.md`](../implementation/PERMALINKS.md), [`GRAPH_ENGINE_SHOPIFY_EDITIONS_ADOPTION_DESIGN.md`](GRAPH_ENGINE_SHOPIFY_EDITIONS_ADOPTION_DESIGN.md), [`HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md`](HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md), [`SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md`](SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md), [`SILVERCORD_RENDERING_DESIGN.md`](SILVERCORD_RENDERING_DESIGN.md), [`../ideas/MISSING_LINK_DISCOVERY_IDEAS.md`](../ideas/MISSING_LINK_DISCOVERY_IDEAS.md), [`../PRINCIPLES.md`](../PRINCIPLES.md)

---

## 1. 목적과 문제 정의

Claire Bible의 지식 그래프는 수천 개 엔티티를 외부 의존성 없이 한 화면에서 그리는 커스텀 WebGPU/Canvas2D 엔진을 이미 갖추고 있다. 그러나 사용자가 **"관계도가 높은 엔티티 단위로 사고를 연결하고 확장한다"**는 탐색·종합 목적을 수행하려 할 때, 현재 그래프는 **"전체 지형의 평면적 나열"**에 머물러 있어 **"어디서 시작해 어떤 의미 단위를 따라가며 생각을 이을 것인가"**에 대한 시각적·상호작용·구조적 안내가 부족하다.

### 현행 구현 진단 (코드 기준)

1. **별 무리(신장 숲) 중심 배치와 교차 엣지 억제**
   - `src/bible/static/js/graph/simulation.js`의 `buildHierarchy`는 연결 수 상위 노드를 허브로 뽑아 다중 출발 BFS로 각 노드에 단일 주 부모를 배정하고 최대 깊이 `maxDepth` (`2`)로 접어 별 무리(star)를 만든다. `packStars`는 별 사이 관계 수 `affOf`로 별의 상대 위치를 배치한다.
   - 반면 신장 숲 밖의 교차 엣지는 물리 결합에서 제외되며, `src/bible/static/js/graph/network.js`에서 `crossEdgeAlpha` (`0.2`) 배율로 크게 흐려진다. 결과적으로 서로 다른 별 무리 사이를 잇는 핵심 교차 연결과 여러 문서에 걸친 주제 간 다리(bridge) 맥락이 화면에서 묻힌다.

2. **평평한 관계 강도 표현과 실제 데이터 분포와의 괴리**
   - 서버의 `src/claire/store/queries.py::graph_json`은 이미 엣지마다 `sources`(근거 문서 목록), `inferred`, `provisional`, `contradiction_group_id`를, 노드마다 `sources`와 `degree`를 실어 보낸다.
   - 그러나 `src/bible/static/js/app.js`의 `applyView`는 대기 상태 모든 엣지에 줌 레벨 기준의 동일한 기본 굵기(`idleEdgeStyle`)와 불투명도를 적용한다. 여러 문서에서 동시 등장하고 삼각 폐쇄로 지지되는 핵심 관계와 1회성 약한 관계가 같은 무게로 그려져 핵심 골격을 가려내기 어렵다.

3. **전체 그래프 ↔ 1-hop 격리의 단절 (사고의 연속성 부재)**
   - 노드를 클릭하면(`loadNode`, `applyView`) 선택 노드와 1-hop 이웃만 남고 나머지 노드는 투명도 `0.12`, 비인접 엣지는 `0.04`로 암전된다. `toggleNodeIsolation` 역시 선택한 단일 노드의 1-hop 이웃만 남긴다.
   - 다음 노드를 클릭하면 이전 노드의 맥락이 즉시 사라지므로 `A → B → C`로 사고를 밟아가며 연결 고리를 비교하거나 종합(`synthSet`) 후보를 모으는 흐름이 끊긴다.
   - 우측 문맥 패널(`renderGraphInsights`, `renderPanel`)도 선택 전에는 단순 순위표(허브·브리지·최근 7일)를, 선택 후에는 출처 문서 목록을 우선 보여 주며, "같은 사고 단위의 핵심 연결", "타 단위 브리지", "2-hop 간접 연결 후보"를 구조화해 안내하지 않는다.

4. **절대 차수 필터(`#degctl`)의 한계, 경로별 임계 불일치 및 딥링크 숨김 결함**
   - `src/bible/templates/index.html`의 `#degctl`은 `n.degree >= curMinDeg` 기준으로 노드를 숨긴다. 절대 연결 수가 적은 소규모 하위 주제는 내부에서 3–4개 엔티티가 여러 문서에 걸쳐 강하게 결합해 있어도 `연결 ≥ 5` 필터에서 통째로 사라진다.
   - 초기 차수 임계값 자체가 진입 경로마다 어긋나 있다(`app.js` `initGraph`는 `>=800:5 / >=200:2 / >=80:1`, `reloadThemeData`는 `>=200:2 / >=80:1`, `resetWorkspaceState`는 `>=400:5 / >=180:2 / >=80:1`). 또한 `/graph/{entity_id}` 딥링크 진입 시 대상 노드의 차수가 초기 `curMinDeg` 미만이면 `focusOnNode` 이전에 화면에서 숨겨지는 결함이 있다.

5. **렌더링과 비즈니스 로직의 결합 및 비효율적 데이터 소비**
   - `src/bible/static/js/app.js`에 전송·3종 페이로드 정규화·그래프 지능(`applyTopologicalStructure`, 클라이언트 BFS `computePath`, `getGraphInsightLists`, 로컬 그래프 빌더)·시각 스타일링(`applyView`)·미니맵 토폴로지 직조(`buildHomeMiniTopo`)·UI 상태가 혼재되어 있다.
   - `src/bible/static/js/graph/network.js`는 2D/2.5D 렌더 루프 안에 `worldview`·`bridgeMeta`·`crossEdgeAlpha` 같은 도메인 의미를 직접 보유하고 있으며, `src/bible/static/js/graph/simulation.js`는 3가지 배치 정책을 단일 클래스에 고정했다.
   - `src/bible/static/js/console_layers.js`와 `src/bible/static/js/syndication_mediation.js`는 엔티티 선택 드롭다운을 채우기 위해 KB 전체 그래프(`/api/v1/kbs/{kb}/graph`)를 통째로 내려받는다.

---

1. **별자리 기본 + 온디맨드 오버레이 융합 (Option C)**: 초기 전체 지도는 서버 지능 하이드레이션(`hydratedFromServer`) 여부와 무관하게 직관적인 별자리 계층 배치(`buildStarHierarchy` + `packStars`)와 실시간 물리(궤도 드리프트·호버 반응·직선 그라디언트 엣지·단일 줄 충돌 회피 라벨)로 시작하고, `minZoom: 0.02`와 `effMinZoom = Math.min(minZoom, fitScale)`로 보이는 모든 노드의 100%를 뷰포트 안에 맞춘다. 주제 묶음(`단위 요약`)은 상한 없이 누적 펼침되고 접힌 슈퍼노드 클릭 시 카메라를 이동·줌하지 않으며, 모든 매크로 단위를 펼치면 잔여 개체까지 모두 드러난다. `윤곽선` 토글이 꺼져 있어도 펼쳐진 단위를 호버하면 유기적 윤곽선과 테두리 배지가 나타나고, 빈 윤곽선 영역 클릭 시 해당 단위로 카메라가 줌 맞춤된다. 동심원 에고 초점(`중심 연결`)은 같은 엔진 위에서 필요할 때 전환한다.
2. **문서 읽기와 엔티티 점검의 분리**: `문서` 모드는 360px 우측 문맥 사이드바를 유지하고, `엔티티` 모드는 중앙 온톨로지 점검 작업공간(개체 상세·모순/오류 점검·연결 경로 비교·추천 연결 후보)과 확장 가능한 우측 그래프 도크(`440–680px`)로 역할을 분리한다. 논리 모순(`conflict`)과 패턴별 타입 규칙 불일치(`schema_mismatch`)는 별도로 감사하고, 모순 그래프는 최소 증인 서브그래프만 표시한다.

## 2. 설계 원칙 및 불변식 (Non-Negotiable Guardrails)

본 설계의 모든 시각 표현·알고리즘·아키텍처 제안은 다음 프로젝트 원칙을 예외 없이 준수한다.

1. **단일 색상 코드 유지 (`HD12`)**: 캔버스의 색상 코드는 오직 엔티티 타입(`TYPE_COLORS`) 하나만 유지한다. 사고 단위 등고선, 결합 강도, 교차 브리지, 모순 표시는 무지개색이나 별도 색상 팔레트를 추가하지 않고 중립 테마 적응 명도 틴트, 선 굵기, 불투명도, 실선/점선, 곡률, 형태(허브 사각형·트레일 헤일로), 타이포그래피와 패널 배지로만 구분한다.
2. **사실과 추론의 시각·계산 분리 (`A2`)**: 원문/단언 명제는 실선, 규칙 추론(`inferred`)·임시 관계(`provisional`)·2-hop 탐색 후보는 점선(`[6, 4]`)으로 유지한다. 사고 단위(커뮤니티) 검출은 단언 가중치만 사용해 추론 엣지가 단위를 오병합하지 않게 한다.
3. **추측 금지·숨은 폴백 금지·결정론적 지표 (`C1`, `C2`)**: 모든 결합 강도, 사고 단위, 브리지, 2-hop, 다중 경로는 블랙박스 점수나 LLM 추측이 아니라 `src/claire/store/queries.py::graph_json`과 `src/claire/store/queries.py::node_detail`이 반환하는 결정론적 사실에서만 산출한다. 두 앵커를 임의로 추측해 안 C로 콜드스타트하지 않으며, 경로가 없으면 명시적 안내와 결정론적 탈출구(공유 문서·인접 경계)를 제시한다.
4. **외부 의존성 없음 및 렌더러 패리티 (`HD10`, `G2`, `GRAPH_ENGINE.md`)**: 외부 그래프 라이브러리, CDN 스크립트, 폴리필, `innerHTML` 문자열 조립, `var(--error)`, `color-mix(in oklch, ...)`를 쓰지 않는다. `WebGPURenderer`와 `Canvas2DRenderer` 양쪽이 동일한 `Frame` 버퍼 규격(`CONTOUR_STRIDE=16`, `EDGE_STRIDE=20`, `NODE_STRIDE=12`, `SHAPE_TENSION_RING=3`)과 2-캔버스 DOM 스택(`canvas.claire-graph-marks` + `canvas.claire-graph-labels`) 패리티를 유지하며, 라이트·다크 테마 및 `@media (forced-colors: active)`를 지원한다.
5. **아이콘·접근성 규약 (`G1`, `HD4`)**: 웹 UI에는 이모지를 쓰지 않고 `src/bible/static/js/icons.js`의 `currentColor` 기반 16×16 인라인 SVG 선 아이콘만 사용한다.
6. **공간 기억 보존 및 외곽 궤도 유지 (`P7`, `HD11`)**: 정본 지도 좌표 `(homeX, homeY)`는 `hash32` 기반 결정론적으로 계산해 필터 전환 시 동결하고, 고립 노드·2노드 쌍 외곽 궤도(`band 0`, `band 1`)는 단위 등고선으로 억지 포장하지 않고 보존한다.
7. **운영 데이터 비노출 (`B4`)**: 문서·프로토타입·테스트 어디에도 실제 운영 URL, 번들 공유 토큰, 실제 호스트명, 실제 엔티티 명칭을 기록하지 않는다. §8의 실측 결과는 `B1`–`B9`와 `Host A`/`Host B`로 완전 익명화한다.

---

## 3. 전체 그래프 표면 인벤토리(8종) 및 진입 시점별 초기 뷰 분화

단일 기본 뷰를 모든 진입점에 일괄 강제하지 않고, Claire Bible에 존재하는 모든 그래프 렌더링 표면의 데이터 구조와 사용자 의도에 맞춰 **안 A / 안 B / 안 C**의 최초 진입 조건을 명확히 분화한다.

### 3.1 전체 그래프 렌더링 표면 8종 인벤토리

| # | 표면 (Surface) | 진입 경로 및 템플릿 / 모듈 | API 및 페이로드 특성 | 핵심 사용자 의도 |
| :-: | :--- | :--- | :--- | :--- |
| **1** | **개인 KB 워크스페이스 그래프** (`KB_KIND='personal'`) | `/`, `/@{u}/`, `/@{u}/graph`, `/@{u}/graph/{entity_id}` (`src/claire/api/server.py` `graph_ui`·`workspace_view_page_route`, `src/bible/templates/index.html`, `src/bible/static/js/app.js`) | `GET /api/v1/kbs/{kbRef}/graph?layers=1&max_remote_layers=3&max_remote_nodes=48` (`src/claire/api/v1/graph.py` → `src/claire/store/queries.py::graph_json` + `src/claire/store/layer_bridges.py::query_portal_subgraph`), 레거시 `{apiBase}graph` 폴백. `entities[]`·`relations[]`(`sources[]`, `inferred`, `provisional`, `contradiction_group_id`, `worldview`), 선택적 `layers[]`·`bridges[]`. | 개인 지식 회상, 문서 간 사고 연결, `synthSet` 종합, 세계관 큐레이션 |
| **2** | **공유 KB 워크스페이스 그래프** (`KB_KIND='shared'`) | `/kb/{number}/`, `/kb/{number}/graph`, `/kb/{number}/graph/{entity_id}` (`src/bible/static/js/public_kb.js`의 테마 상세에서 `?layers=1`로 연결) | 개인 KB와 동일한 `GET /api/v1/kbs/{number}/graph` (기본 레이어에 `knowledge_type: 'real'|'fictional'` 포함). | 큐레이션된 단일 도메인 탐색, 다중 기여자 근거 검증, 기여 검토 |
| **3** | **테마 통합 그래프** (`KB_KIND='theme'`) | `/themes/{number}/graph`, `/themes/{number}/graph/{entity_id}` (`src/claire/api/server.py` `theme_page_route(force_workspace=True)`가 `<meta name="claire-theme-workspace">` 주입; `/themes/{number}/` 자체는 디렉터리 카드 화면) | `GET /api/v1/themes/{theme_number}/graph?kb=&max_nodes=600&layers=1...` (`src/claire/api/v1/kbs.py` → `src/claire/store/queries.py::theme_graph_payload` + `src/claire/store/layer_bridges.py::query_theme_portal_subgraph`). 하드 캡 `max_nodes <= 1200`, `max_edges <= 3600`. **구조 특성**: `z=0` 평면에서 멤버 KB 컴포넌트들의 **서로소 합집합(disjoint union)**이며 동일 평면 내 교차-KB 엣지가 없다. | 멤버 KB 간 거시 주제 조망, 하위 도메인 비교, 단일 멤버 KB 드릴다운(`selectThemeKbFilter`) |
| **4** | **2.5D 교차 레이어 포털 오버레이** (`?layers=1`, `L` 키) | 개인·공유·테마 워크스페이스 내부 (`bridges.length > 0` 시 자동 활성, `app.js` `syncAuto25DState`·`toggle25DMode`·`diveIntoLayer`, `simulation.js` `_buildPortalSubgraphs`, `network.js` `_drawElevated25D`) | 원격 `layers[]`(`max_remote_layers <= 5`, `max_remote_nodes <= 100`, `MAX_PORTAL_SATELLITES_PER_ANCHOR = 6`; `z < 0` fictional, `z > 0` real/personal) + `bridges[]`. | `z=0` 기본 배치를 오염시키지 않으면서(`CB9`/`CB10`) 현실-창작 또는 교차 KB/테마 참조 탐색 |
| **5** | **엔티티 링크 전용 공개 페이지** (`entity_link.html`) | `GET /entity/{token}` (호출자가 KB 읽기 권한이 없고 `link_access=1`인 경우 `src/claire/api/server.py` `entity_address_route` → `src/claire/api/templates/entity_link.html`) | 인라인 `#entity-data` JSON(`e0..` 익명 ID, `sources` 비노출). `src/claire/store/queries.py::node_detail` 기반 **1-hop 에고 스타**만을 독립 `ClaireGraph.Network`로 렌더. | 공유 링크로 받은 단일 엔티티의 즉각적 이웃 맥락 확인 |
| **6** | **엔티티 딥링크 워크스페이스 진입** (`/graph/{entity_id}`) | `/@{u}/graph/{id}`, `/kb/{n}/graph/{id}`, `/themes/{n}/graph/{id}` 및 KB 읽기 권한이 있는 `/entity/{token}` 리다이렉트 | 각 KB/테마 그래프 API + 명시적 단일 초점 앵커 `entity_id`. (현행 결함: 초기 `curMinDeg`가 딥링크 대상을 숨길 수 있음.) | 특정 개념에서 출발해 주변 핵심 관계 해부 또는 전체 지도로 확장 |
| **7** | **워크스페이스 홈 지식 지도 미니맵** (`#home-minimap-canvas`) | `src/bible/templates/index.html`, `src/bible/static/js/app.js` (`buildHomeMiniTopo`·`drawHomeMiniMap`), 모바일 트리거 `src/bible/static/js/user_home_ap.js` | 워크스페이스 `allNodes`/`allEdges`를 재사용해 독립 `ClaireGraph.Simulation`을 실행한 정적 2D Canvas 썸네일 + 상위 5 허브·브리지·최근 7일 요약. | 전체 그래프 진입 전 지식 지형의 사전 공간 기억 형성 및 진입점 |
| **8** | **문서 로컬 그래프 (리더 & Silvercord)** | 워크스페이스 리더 `#ctx-local-graph-slot` (`src/bible/static/js/local_graph.js`) 및 공유 문서 `/silvercord/{token}/graph` (`src/claire/api/server.py` `permalink_graph_route`·`_build_silvercord_graph_payload`, `src/bible/templates/share.html`, `src/bible/static/js/silvercord.js`) | 2-링 방사형 SVG(`viewBox="-160 -160 320 320"`, Ring 1 문서 내 엔티티 `<=24`, Ring 2 1-hop 외부 이웃 `<=12`). Silvercord `link_only`는 익명 ID(`e0..`) 적용. | 문서 읽기 흐름을 끊지 않고 본문 마크와 동기화된 개념 지도 확인 |

> **범위 경계 및 비-캔버스 그래프 소비자 참고**: Public Root Observatory(`src/claire/api/routes/public_observatory.py::render_observatory_stage_html`, `src/bible/static/js/public_observatory.js`)와 적재 Pipeline Flow DAG(`src/claire/api/accounts_routes/pipeline.py::_graph_card`)는 엔티티 지식 그래프가 아닌 네트워크·파이프라인 토폴로지 다이어그램이므로 본 시각화 개편 범위에서 제외한다. Admin Graph Maintenance(`/admin/graph`, `src/claire/api/accounts_routes/graph_maintenance.py::admin_graph_body`, `src/bible/static/js/console_graph.js`, `src/bible/static/js/console_alias_correction.js`) 및 REST v1/MCP(`src/claire/api/mcp_tools.py`)는 표·프로그래밍 소비자다. 반면 `src/bible/static/js/console_layers.js`와 `src/bible/static/js/syndication_mediation.js`가 엔티티 선택 드롭다운을 위해 전체 KB 그래프를 내려받는 문제는 향후 경량 엔티티 목록 API 분리로 해소한다(§7·`GT-D8`).

### 3.2 진입 표면 및 위상 체제별 초기 뷰 분화 논리

| 진입 표면 / 트리거 | 기본 최초 진입 뷰 및 초기 필터 | 분화 근거 (위상·인지·원칙) | 주요 상승(Escalation) 전환 |
| :--- | :--- | :--- | :--- |
| **개인 KB** (`/@{u}/graph`) | **안 A** + **균형 Disparity 백본** (소규모 단위 보호) | 다주제 이질적 그래프·개방형 회상 목적. `P7` 천구 공간 기억을 유지하며 소규모 고근거 노트를 보존하고 사슬 → `synthSet`으로 직결한다. | 고차수 허브 클릭 → **안 B** 토글 · 두 번째 앵커 지정 → **안 C** |
| **공유 KB** (`/kb/{n}/graph`) | **안 A** + **핵심 복합 백본** (`N >= 80` 또는 `N >= 200` 시 분위수/Disparity 핵심; 소규모는 `전체`) | 다중 기여자 합의가 형성된 단일 도메인 참조 지도. 신규 방문자에게 과밀 털실(hairball) 대신 핵심 도메인 성군과 앵커 허브를 즉시 노출한다. | 고차수 허브(`deg >= 20`) → **안 B** · "경로 비교" → **안 C** |
| **테마 통합 그래프** (`/themes/{n}/graph`) | **안 A (KB 파티션 단위 등고선 + 교차-KB 2.5D 브리지 시선 강조)** | **`C1` 콜드스타트 가드레일**: `z=0`는 멤버 KB의 서로소 합집합이므로 두 앵커를 추측해 **안 C**로 시작하면 경로가 0개이거나 임의 추측이 된다. **안 B**로 시작하면 한 KB의 한 엔티티에 갇힌다. 안 A가 모든 멤버 KB와 2.5D 브리지 시선을 한눈에 보여 준다. | 교차-KB 브리지 클릭 또는 두 멤버 KB 지정 → **안 C** · 내부 노드 집중 → **안 B** |
| **2.5D 포털 활성** (`?layers=1`) | **안 A**(`z=0` 등고선을 `_project(wx, wy, 0)`로 함께 투영) | 원격 포털 앵커가 `z=0` 주 좌표에 묶이므로 안 A에서 자연스럽게 공존한다. **안 B/C**로 진입하면 `tilt -> 0`으로 부드럽게 평탄화하고, 안 A 복귀 시 `elevationMode`를 복원한다. | 평면 전환 ↔ 포털 다이브(`diveIntoLayer`) |
| **엔티티 딥링크** (`{base}graph/{id}`) | **조건부 안 B / 안 A**: `deg(E) >= 8`(또는 대형 그래프 `>= 20`, `?lens=focus`)이면 **안 B**; 저차수(`deg(E) < 8`)이면 **안 A**(`E` 소속 단위 중심, 초기 필터 숨김 면제) | 사용자가 단일 앵커를 명시했다. 고차수 허브에 딥링크할 때 안 B로 바로 열면 98% 암전된 털실을 피하고 눈높이 Ring 1을 즉시 제시한다. 저차수 노드에서 빈 링을 방지하기 위해 안 A로 열고, 모든 딥링크 대상은 초기 필터에서 무조건 노출한다. | 안 B 상단 "전체 지도로 복귀(안 A)"로 `(homeX, homeY)` 역활공 · "비교 대상 선택" → **안 C** |
| **엔티티 링크 전용** (`entity_link.html`) | **안 B (동심원 에고 링)** | 페이로드가 전역 지도 없는 순수 1-hop 에고 스타(`e0` + 직계 이웃)다. Ring 1(단언) / Ring 2(추론·임시) 동심원 정리가 무방향 힘-배치보다 가독성이 압도적이다. | (전역 KB 권한 없음; 단일 링 내 탐색) |
| **홈 미니맵** (`#home-minimap-canvas`) | **정적 안 A 썸네일** (선택적 연한 단위 등고선) | 워크스페이스 진입 전 전체 지식 지형과 단위 구획의 사전 공간 기억을 형성한다. | 클릭 시 워크스페이스 **안 A** 진입 |
| **리더 / Silvercord 로컬 그래프** | **2-링 문서 방사형 SVG 유지 (`ClaireLocalGraph`)** — 안 A/B 시각 문법 공유 | 320px 사이드바/드로어 읽기 보조 목적. `HD3`(이중 엔진 금지) 준수하되 Ring 1/Ring 2 정렬과 선 굵기를 단순 차수 대신 복합 결합 강도(`W`)로 통일한다. | "전체 그래프에서 열기" → 엔티티 딥링크(**안 B** 또는 **안 A**) |
| **명시적 경로 / 비교** (`findPath(A, B)`) | **안 C (이중 초점 브리지 보드)** | 두 앵커가 사용자에 의해 이미 선언되었다. 허브 페널티 적용 상위 3개 다중 경로와 공유 문서를 즉시 병렬 비교한다. | "경로를 사슬로 보내기" → **안 A** · 매개 노드 클릭 → **안 B** |

#### 위상 체제(Topological Regime) 기반 자동 가드레일

실측 9개 운영 번들(§8)에서 확인된 극단적 위상 차이를 안전하게 수용하기 위해 `resolveInitialViewPolicy`는 그래프 형태에 따라 다음 가드레일을 적용한다.

- **빈 그래프 (`N = 0`, 예: `B4`)**: 등고선·렌즈·브리지 UI를 모두 비활성화하고 빈 상태 CTA만 표시한다.
- **초소형 그래프 (`N < 30` 또는 단위 `< 2`, 예: `B6`·`B7`·`B8`)**: 단위 등고선과 강도 필터를 생략해 모든 노드와 라벨을 즉시 노출한다.
- **단일 성단 지배 체제 (`maxDeg / N > 0.6`, 예: `B7`은 23노드 중 1위 허브가 18/22 이웃 지배, `Q = 0.306`)**: 다중 단위 지도가 무의미하므로 중심 허브를 기준으로 **안 B(초점 동심원)** 초기 진입 또는 원클릭 스냅을 우선한다.
- **초대형 그래프 (`N >= 200` / `800..5,000+`, 예: `B1`)**: 안 A 매크로 개관에서 **상위 6–12개(최대 16개) 매크로 사고 단위**만 1차 표시하고 줌 인 시 하위 단위를 전개한다. 안 B Ring 1은 **하드 캡 Top-K (`6–8`)**, Ring 2 `<= 18`, Ring 3 `<= 12`로 제한하고 나머지는 `+N개 더 보기`로 접는다. 안 C는 `maxHops <= 4`, 상위 3개 경로, 단위당 맥락 위성 `<= 8`로 상한을 둔다.
- **모바일 뷰포트 (`< 768px`)**: 안 C는 상(A)-중(브리지)-하(B) 수직 적층 또는 바텀 시트 경로 카드로 전환하고, 안 A 하단 사고 사슬 바는 컴팩트 필(`사슬 (N)`)로 접힌다.

---

## 4. 6개 학제 종합 설계 프레임워크

안 A·B·C가 단편적 기능 모음이 아니라 하나의 일관된 시각 언어와 인지 흐름으로 작동하도록, 6개 전문 영역의 원리를 Claire Bible의 원칙 불변식 위에 통합한다.

### 4.1 모션 디자인 (시각 연속성과 3단계 안무)

- **앵커 영속성 (Hero-Object Continuity)**: 정본 지도 좌표 `(homeX, homeY)`는 상태 내에서 불변으로 동결하고, 안 B/C의 투영 좌표는 별도 버퍼 `(projX, projY)`에 계산한다. `A → B`, `B → B'`, `A → C` 전환 시 선택된 앵커 노드는 화면에서 끊기지 않고 현재 세계 좌표에서 목표 좌표로 부드럽게 활공하며, 안 B/C 종료 시 정확히 원래 `(homeX, homeY)`로 역활공해 `P7` 공간 기억을 훼손하지 않는다.
- **3단계 전환 안무 (총 320–420 ms, 스프링 오버슈트 금지)**:
  1. **맥락 후퇴 (`0–120 ms`)**: 비참여 노드는 휴지 하한(`0.18–0.22` in B/C, `0.38–0.45` in A 호버; 주요 랜드마크 완전 암전 `0.04` 금지)으로 부드럽게 물러나며, 이동 중 글자 번짐을 막기 위해 기존 오버레이 라벨이 가장 먼저 페이드아웃된다.
  2. **공간 활공 (`60–340 ms`)**: 참여 노드가 `cubic-bezier(0.22, 1, 0.36, 1)`로 보간된다. 안 B 동심원 피벗(`u → v`)에서는 최단각 극좌표 보간에 교차 노드 `8–12%` 반경 편향을 더해 노드가 중심 앵커를 뚫지 않고 호를 그리며 비켜 간다.
  3. **의미 도착 (`260–420 ms`)**: 동심원 링 가이드, 등고선 경계, 브리지 아크가 `0 → 1`로 페이드인하고, 신규 라벨은 노드 화면 속도가 `< 15 px/s`로 감속한 뒤 등장한다.
- **사고 사슬 미세 모션**: 안 A에서 노드 `B`를 사슬에 추가할 때 `B`가 중앙 65% 뷰포트 안전 영역 밖에 있을 때만 부드럽게 카메라를 팬한다. 추가된 엣지 위에는 `220 ms` 단방향 잉크-트레이스 1회와 `240 ms` 앵커 링 펄스(`+4px → 0px`)만 그려 과잉 애니메이션을 막는다.
- **멀미 방지 및 `prefers-reduced-motion: reduce`**: 반대 방향의 카메라 줌과 방사형 노드 산개를 동시에 실행하지 않는다(전정 충돌 방지). 모션 축소 설정이 켜져 있으면 `0 ms` 좌표 스냅, `120 ms` 불투명도 크로스디졸브로 전환하고 상시 `orbitSpeed`, `flowSpeed` 패킷, 커서 반발, 잉크 트레이스를 모두 정지한다.

### 4.2 UX 철학 (인지 부하 제어, 연속 흐름 및 막다른 클릭 제로)

- **작업 기억 상한 (`4±1` / 5–7 청크 규칙)**:
  - 안 A 매크로 개관: 상위 **6–12개**(핵심 5–9) 매크로 사고 단위 등고선 + 강한 교차 브리지 골격.
  - 안 B Ring 1: **하드 캡 6–8개** 최강 직접 연결(초과분은 Ring 2 및 패널 목록으로 자연 이월).
  - 안 C 브리지 보드: **하드 캡 상위 3개** 다양화 경로.
- **탐색(Inspect)과 확정(Commit)의 분리**: 단일 클릭은 경량 탐색으로 동작하며 활성 사고 사슬이나 현재 줌을 지우지 않는다. 탐색 중에도 사고 단위 등고선은 `~0.35` 알파로 남아 사용자의 영역 위치를 보존한다. `Shift+클릭` 또는 `+ 사슬` 버튼만이 명시적 확정 커밋으로 사고 사슬에 노드를 추가한다.
- **점진적 공개 루프 (`Overview → Unit → Trail → Synthesis`)**:
  - **L0 (매크로)**: 사고 단위 등고선 + 강한 백본 골격.
  - **L1 (호버 / 단위)**: 단위 응집 요약, 내부 핵심 연결, 외부 교차 브리지 미리보기.
  - **L2 (선택 / 안 B / 안 C)**: 우측 3단 패널 — (1) 같은 단위의 핵심 연결, (2) 타 단위 교차 브리지, (3) 결정론적 2-hop 후보. 모든 카드에 `근거 문서`, `공유 문서`, `공통 이웃`, 단언/추론 배지(및 해당 시 모순 그룹 배지)를 병기한다.
  - **L3 (사슬 → 종합)**: 하단 플로팅 사고 사슬 바가 사슬 노드와 사슬 간 브리지를 계속 점등 유지하고, 우측 근거 문서 목록을 **사슬 엔티티 공유 문서 우선**으로 재정렬하며, 원클릭으로 `synthSet`에 전달한다(`GT-D6`). 안 B의 상단 빵부스러기(`A › B › C`)는 원클릭 복귀와 `사슬로 승격`을 지원한다.
- **막다른 클릭 제로 (Zero Dead-End Clicks)**:
  - 차수 1 말단 노드, 2노드 쌍, 고립 노드(`HD11`)를 클릭해도 빈 링이나 빈 패널을 보여 주지 않는다. 항상 결정론적 탈출구 두 가지를 제시한다: (a) **공유 출처 문서 동시 등장(`sharedDocs >= 1`)** 형제 엔티티, (b) **소속 단위 상위 복귀 / 이웃 경유 2-hop**.
  - 안 C에서 두 엔티티 사이에 경로가 없을 때도 빈 보드 대신 `"k-hop 이내 결정론적 경로 없음"`(`C1`/`C2`)을 명시하고, 양쪽이 함께 등장한 공유 문서나 가장 가까운 단위 경계 브리지를 안내한다.

### 4.3 천문학 성도 계층 (Star-Atlas Cartography)

- **겉보기 vs 절대 등급 (로그 현저성)**: 선형 차수(`degree`) 편향을 대체하는 로그 기반 고유 현저성을 도입한다.
  `M_node = log2(1 + degree) + 1.2 * log2(1 + node.sources.length) + 0.5 * strongEdgeCount`
  문서 6건에 반복 등장하는 4개 엔티티 소단위는 밝은 근접 쌍성처럼 빛나며 `#degctl >= 5` 같은 차수 문턱에 묻히지 않는다. 줌 인하면 국소 단위·링 이웃의 겉보기 등급이 밝아지고 원거리 허브는 은은한 항법 별표로 물러난다.
- **IAU 별자리 경계 vs 성군(Asterism)**:
  - **등고선 = IAU 경계**: 경쟁하지 않는 중립 반투명 다각형(`4–6%` 채움, `1px` 중립 테두리, 최저 밀도 사분면에 단위 제목 배지 — 라이트·다크 모두 `HD12` 준수).
  - **백본 = 성군 골격선**: 고근거·Disparity 백본 엣지만 매크로 배율에서 또렷한 구조선으로 그리고, 1문서 약결합은 은하수 배경(`0.08–0.14` 알파)으로 후퇴시킨다.
- **천구 좌표 동결 (`GRAPH_ENGINE.md` P7 보완)**: 성도에서 한계등급(`4등성 → 6등성`)을 바꾼다고 별자리 위치가 뒤섞이지 않듯, `(homeX, homeY)`는 전체 결정론적 토폴로지에서 1회 계산해 동결한다. 결합 강도 필터는 `packStars`를 재실행하지 않고 **가시성과 알파만 전환**하며, 공간 압축이 필요할 때만 명시적 `재정렬/압축` 액션으로 수행한다.
- **3단계 시맨틱 줌 & 혼잡 예산**:
  - **전천 (`scale < 0.35`)**: 매크로 사고 단위 등고선 + 단위 제목 + 묶인 교차 브리지 아크 + 최상위 허브(말단 라벨·1문서 엣지 숨김).
  - **별자리 (`0.35 <= scale < 0.90`)**: 옅은 등고선 테두리 + 단위 내 백본·보통 단언 엣지 + 우선순위 그리드 허브·브리지 라벨 + 강한 교차 브리지 곡선.
  - **항성계 (`scale >= 0.90`)**: 등고선 채움이 `0`으로 사라지며 전체 1문서 엣지, 점선 `inferred` 엣지(`A2`), 강결합 술어 라벨, 전체 노드 라벨이 해제된다.

### 4.4 데이터 사이언스 (결정론적 백본·사고 단위·브리지·2-hop·다중 경로)

추가 API 왕복이나 LLM 호출 없이 현재 `graph_json` 응답(`nodes`, `edges`)의 결정론적 사실만으로 모든 구조를 계산한다(§8 운영 번들 실측 보정 반영).

| 사실 지표 | 산출 근거 (`graph_json` 필드) | 사고 연결에서의 역할 |
| :--- | :--- | :--- |
| **직접 근거 문서 수 (`assertedDocs`)** | 단언 엣지의 `edge.sources.length` | 동일 `(u, 술어, v)` 관계의 직접 반복 검증 강도 |
| **공유 문서 수 (`sharedDocs`)** | `\|u.sources ∩ v.sources\|` | 직접 엣지가 1문서여도 두 개념이 여러 문서 맥락에 함께 등장한 실질적 공출현 강도 (운영 번들 핵심 변별자) |
| **삼각 지지 수 (`triadicSupport`)** | `\|N_asserted(u) ∩ N_asserted(v)\|` | 두 엔티티를 동시에 잇는 공통 단언 이웃 수(국소 응집·삼각 폐쇄) |
| **다중 술어 및 성격 (`multiRelAsserted`, `inferredCount`)** | 동일 쌍의 단언 다중 엣지 수, `edge.inferred`/`provisional` | 단일 문서 KB에서도 다면적 관계를 식별하고 추론 가중치를 보수적으로 제한 |

1. **합성 결정론적 결합 가중치 `W(u,v)`**:
   `W(u,v) = 2.0 * assertedDocs + 1.0 * min(sharedDocs, 5) + 0.8 * min(triadicSupport, 4) + 0.75 * max(0, multiRelAsserted - 1) + 0.35 * inferredCount`
   - 감사 가능한 등급: **핵심(Core)**(`assertedDocs >= 2` 또는 `(assertedDocs == 1 && sharedDocs >= 2)` 또는 `multiRelAsserted >= 2` 또는 Disparity 백본 `α < 0.05` / 규모 적응 상위 20%), **보통(Medium)**(단일 문서 단언), **보조(Auxiliary)**(`inferred`·`provisional` 단독).
2. **다중 스케일 백본 (Disparity Filter, `O(m)`)**:
   차수 `k_u >= 2`인 각 끝점에서 정규화 가중치 `p_u(v) = W(u,v) / Σ_{x∈N(u)} W(u,x)`와 지역 유의확률 `α_u(v) = (1 - p_u(v))^(k_u - 1)`를 산출해 `min(α_u(v), α_v(u)) < α`(`0.05` 핵심 / `0.20` 균형) 또는 Core 등급이면 백본에 유지한다. 초대형 허브의 저가중치 방사 살(spoke)만 정교하게 가지치기하면서 소규모 응집 단위와 저차수 브리지를 온전히 살린다.
3. **결정론적 사고 단위 (Seeded Weighted Louvain Phase-1 / LPA)**:
   **단언 가중치 전용**으로 실행해 `RULE_TRANSITIVE` 등 추론 엣지가 서로 다른 개념 단위를 오병합하지 못하게 한다. 노드 ID 정렬 순회 + `hash32(id, seed)` 동률 해소로 100% 재현성을 보장한다. 고립·2노드 쌍은 외곽 궤도(`HD11`)에 남기고, 활성 노드의 `25%` 또는 `40`개 노드를 초과하는 초대형 단위는 1회 하위 분할한다. 단위 대표 제목은 내부 가중 차수 1위 앵커 노드를 사용한다.
4. **교차 브리지 vs 지역 허브 판별 (참여 계수 Participation Coefficient)**:
   `P_i = 1 - Σ_c (w_{i,c} / w_i)^2`
   높은 내부 가중치와 낮은 `P_i`는 **단위 핵심 허브**로, `P_i >= 0.45`이면서 단언 교차 엣지를 가진 노드는 **교차 단위 브리지**로 분류한다. 단언 교차 Core 엣지는 `crossEdgeAlpha = 0.2` 억제에서 해제해 부드러운 곡선 아크로 표출한다.
5. **허브 저항형 2-hop 삼각 폐쇄 (Adamic-Adar + 근거 게이트)**:
   `AA(u,v) = Σ_{z ∈ N_asserted(u) ∩ N_asserted(v)} (1 / log2(1 + deg(z))) * min(W(u,z), W(z,v))`
   초대형 범용 허브 하나를 공유한다는 이유만으로 무관한 노드 쌍이 추천되는 허브 오염을 방지한다. `sharedDocs >= 2` 또는 (`|N_asserted(u) ∩ N_asserted(v)| >= 2`이면서 `sharedDocs >= 1` 우선, `AA >= τ`, 비-슈퍼허브 매개자 `deg(z) < 0.15 * N` 최소 1개 포함) 게이트를 통과한 후보 중 **상위 5개 하드 캡**만 노출하며, 정확한 매개자 명칭과 `sharedDocs`를 항상 함께 표시한다. 이는 [`../ideas/MISSING_LINK_DISCOVERY_IDEAS.md`](../ideas/MISSING_LINK_DISCOVERY_IDEAS.md)의 미구현 LLM 역생성과 달리 이미 저장된 사실만 집계하는 읽기 전용 길잡이다.
6. **안 C 슈퍼허브 붕괴 방지 다중 경로 (Hub-Penalized Yen `k=3`)**:
   엣지 비용 `cost(u,v) = (1 / (1 + W(u,v))) + λ * log2(1 + deg(v)) + (1.5 if inferred else 0)`.
   선행 경로의 내부 노드를 재사용할 때 `×2.5` 페널티를 부과해 반환되는 2–3개 경로가 하나의 초대형 허브로 붕괴하지 않고 서로 다른 개념적 다리를 드러내게 한다. 탐색은 `maxHops <= 4`, 가중치/차수 정렬 우선 또는 양방향 확장으로 밀집 허브의 예산 초과를 방지한다.

### 4.5 리테일 머천다이징 / 시각 진열 이론

- **감압 구역 (Decompression Zone) & 앵커-통로 배치**: 첫 프레임이 무질서한 털실이 아니라 6–12개의 중립 단위 간판과 사각형 앵커 허브가 배치된 정돈된 공간으로 열려 `1.5초` 이내에 지형을 파악할 수 있게 한다.
- **중립 건축 간판과 시선 동선 (`HD12` 정렬)**: 단위 등고선과 제목 간판은 무채색 건축 프레임 역할을 맡아 엔티티 타입 색상이 유일한 생생한 정보 신호로 남는다. 강한 교차 단위 브리지 아크가 구역 간 중앙 통로(concourse) 시선 동선이 된다.
- **눈높이 플래노그램 (Eye-Level Planogram)**:
  - 안 A 우측 패널: 상단 선반 = 같은 단위 핵심(3–5) → 중단 선반 = 타 단위 브리지(3–5) → 하단 선반 = 2-hop 후보(콤팩트 3–5).
  - 안 B 동심원: Ring 1 = 눈높이 최강 6–8개(술어 상시 표시) → Ring 2 = 단위 확장 및 브리지 → Ring 3 = 2-hop 교차 진열 선반.
  - 안 C 브리지 보드: 최강 단언 경로를 최상단 수평 시선선에 고정하고 대안·추론 포함 경로를 아래에 적층한다.
- **맥락형 교차 진열 & 무마찰 체크아웃 (`Trail → synthSet`)**: 대기 화면에서 불필요한 점멸 추천을 금지하고 선택 엔티티나 활성 사고 사슬 맥락에서만 2-hop·공유 문서 묶음을 제안한다. 하단 슬림 사고 사슬 바(`renderer.fitAvoid` 등록)가 탐색 바구니 역할을 맡고, 원클릭 `종합 수집에 담기`로 기존 `synthSet` 리포트 파이프라인에 무마찰 체크아웃한다.

### 4.6 렌더링과 비즈니스 로직의 분리 (시스템 아키텍처)

위 5개 학제의 계산과 모션이 `app.js`나 렌더러에 다시 뒤엉키지 않도록, 데이터 정규화(`model.js`) · 결정론적 그래프 지능(`intelligence.js`) · 순수 뷰모델(`viewmodel.js`) · 전략형 배치/모션(`layout.js`) · 3-파이프라인 WebGPU SDF + Canvas2D 패리티 렌더러 및 오버레이(`renderers.js`·`overlay.js`·`engine.js`) · 워크스페이스 컨트롤러(`workspace_controller.js`)를 엄격히 분리한다(상세 파이프라인은 §7).

---

## 5. 포크 저장소(`claire_bible`) 기술 감사: 채택 자산 vs 원칙 충돌 항목

단일 사용자·단일 DB 구조의 포크 저장소(`../claire_bible`)는 `vis-network@10.1.0` CDN 위에 Canvas2D 오버라이드, 서버 사전 계산 Barnes-Hut 배치, 4종 뷰 모드, 특성 거리 기반 에고 포커스 모드를 실험했다. 현행 `claire-bible`(멀티 KB/멀티 계정, 무의존 WebGPU/Canvas2D 패리티 엔진, 2.5D 포털)과의 비교 감사 결과, **순수 수학·배치·라벨 알고리즘만 선별 이식**하고 **원칙 충돌 요소는 전면 배제**한다.

### 5.1 채택·이식 권장 자산 (6종)

| # | 포크 자산 (모듈 개념) | 핵심 메커니즘 | `claire-bible` 적용 가치 |
| :-: | :--- | :--- | :--- |
| **1** | **결정론적 Louvain + 줌 연동 하위 그룹 전개** (`louvain.py`, `subgroups.py`, `view_modes.js`, `topic_galaxy`) | 54 LOC 고정 순서 모듈러리티 최대화, `MIN_SIZE=4` 하위 분할, 화면 반경 `130px..240px` 구간 Hermite smoothstep 하위 그룹 전개, 이전 중심점 워름-스타트 안정화. | `GT-D4` 사고 단위 생성의 직접 해법. 클라이언트 JS 이식이 가볍고(§8 실측 `9.3 ms`), 워름-스타트가 문서 추가 시 `P7` 공간 기억을 지킨다. |
| **2** | **특성 거리 에고 포커스 & 비겹침 정적 배치** (`focus_layout.js`, `focus_mode.js`) | 상위 5개 k-NN 유사 이웃 스프링 + 시드 PRNG + Superellipse(`p=2/3`) 등면적 극좌표 재배치 + 50/50 순위 분산 + AABB `relax` 패스. `pointerdown` 시점 스냅샷 저장, 페이지네이션 `STEP`, ESC 원복, 더블클릭 직후 호버 억제. | 안 B 동심원 렌즈의 겹침 제로 배치 엔진으로 업그레이드하고 기존 단순 1-hop `toggleNodeIsolation`을 대체한다. |
| **3** | **적응형 다중 줄 라벨 줄바꿈 & 충돌 회피** (`graph_render.js` `wrap`, `focus_layout.js` `SIZES`, `view_modes.js` `drawNames`) | 이진 탐색 단어/하이픈 줄바꿈 + 말줄임, `[160,2] → [115,3] → [125,1] → [85,1]` 4단계 박스 후보를 5×2 오프셋 그리드에서 기존 라벨·노드 원과 충돌 검사, 단위 제목 `[36, 18]` 2단계 길이 폴백. | 현행 `network.js::_drawOverlay`의 단일 줄 `labelMaxChars=28` 조기 절단을 해소하고 0-겹침 가독성을 확보한다. |
| **4** | **반투명 배경 패널 + 2-패스 엣지 Z-계층화 + 방사형 밀어내기** (`drawPanel`, `drawEdges`, `clusterMatches`) | 배경 엣지(`pass=false`) → 반투명 패널 → 패널 내부 엣지(`pass=true`) 순서로 분리하고, 집중 영역 밖 노드를 `q = sqrt(d^2 + push^2)/d`(`dx || 1` 가드)로 밀어낸다. | 검색 군집화(`clusterMatches`)와 안 B 집중 렌즈에서 배경 엣지가 전경 라벨을 가로지르는 시각 소음을 제거한다. |
| **5** | **복합 노드 중요도** (`importance.py`, 순수 Python 116 LOC) | PageRank + Brandes 매개 중심성 + 출처 문서 수의 순위 평균(`SHOW_FROM=0.8`). | 단순 `degree`가 놓치는 저차수·고매개 교차 단위 브리지를 식별하는 보조/서버 검증 지표로 활용 가능하다. |
| **6** | **모션 적응형 LOD & 뷰포트 완성도** (`trackCamera`/`pickDetail`, `fitFirst`, `coveredWidth`, `freeNet`, 터치 가드, 증분 캐시) | 팬/줌/애니메이션 중 교차 엣지·채움·텍스트 헤일로·화살촉을 생략하고 `120 ms` 정지 후 전체 재렌더; 헤더 정착 후 재맞춤, 드로어 폭 보정, 터치 스크롤 조상 체인 가드, `RELAYOUT_RATIO=0.25` 증분 재계산. | 대규모 그래프에서 `Canvas2DRenderer` 폴백 프레임 방어 및 모바일 뷰포트 안정성 향상(서버 캐시 도입 시 `kb_id`+필터 키 격리 전제). |

### 5.2 원칙 충돌로 원형 이식 금지 항목 (5종)

| 충돌 원칙 | 포크의 위반 지점 | `claire-bible` 대체 규약 |
| :--- | :--- | :--- |
| **`HD12` (단일 색상 코드)** | 은하 원반·제목에 무지개색 `hsla(i*137.5%360, ...)` 할당, 집중 모드 무지개 클러스터 리본(`lineWidth=40`), `similar_to` 엣지 별도 주황 팔레트. | 중립 명도 등고선·배지·리본만 사용하고, 결합 강도는 굵기·투명도·곡률·점선으로만 부호화한다. |
| **`A2`·`C1`/`C2` (사실 분리·추측 금지)** | 휴리스틱 코사인 유사도 엣지(`similar_to`, `origin='auto-similar'`)를 정본 `relations` 테이블에 영속화; `/node/similarity` 실패 시 무음 폴백(`catch -> NONE`); 임의 클러스터 수 `COUNT=14` 하드코딩. | 휴리스틱 유사도는 정본 `relations`에 절대 저장하지 않는다. `GT-D2`는 `graph_json` 결정론적 사실만 사용하며, 오류·열화 상태는 명시적으로 표출한다. |
| **`HD10`·`G2` (무의존·패리티)** | `unpkg` CDN `vis-network@10.1.0` 로드, `net.body`/`hammer` 내부 훅 의존, Canvas2D 단독 구현, `innerHTML` 조립, 금지된 `physics:false` 토글. | 순수 수학·배치 함수만 추출해 무의존 3-캔버스 스택(`WebGPURenderer` + `Canvas2DRenderer`)과 안전 DOM 빌더로 구현한다. |
| **`G1`·`HD4` (선 아이콘 전용)** | 핀·책·자물쇠·더하기·링크 등 UI 이모지 사용. | `src/bible/static/js/icons.js`의 16×16 `currentColor` 인라인 SVG 선 아이콘만 사용한다. |
| **멀티 KB·시간 축·2.5D 격리 (`T4`)** | 단일 전역 JSON 캐시(`kb_id` 미분리, `as_of` 시간 필터·`include_inferred`·`layers=1` 원격 포털 노드 미지원). | 모든 계산은 활성 필터된 KB/테마 `/graph` 페이로드 단위(클라이언트 실시간 또는 `kb_id`+필터 키 파티션 캐시)로 격리한다. |

---

## 6. 개선 제안: 세 가지 시각화·상호작용 안 (Rev. 2)

### 안 A (권장 기본 뷰): 사고 단위 지도 + 점진적 사고 사슬 (Cluster Contour Map + Thought Trail)

기존 별 무리 배치의 결정적 공간 기억을 유지하되, **Louvain 단위 정렬 계층 배치**로 등고선 겹침을 구조적으로 해소하고 "단위 파악 → 핵심 연결 따라가기 → 교차 브리지 도약 → 사슬 축적 → 종합 체크아웃"을 하나의 흐름으로 만든다.

1. **단위 정렬 등고선(Unit Hull) 및 3단계 시맨틱 줌**:
   - 단언 가중치 기반 결정론적 Louvain으로 사고 단위를 산출하고, `simulation.js`의 주 부모 배정을 **단위 내부 엣지 우선 + 단위당 1차 앵커**로 정렬한다(§8 실측: 등고선 겹침 `60.7% → 3.6%`, `setTopology` 6배 단축).
   - 대형 그래프(`N > 200`)에서는 상위 **6–12개** 매크로 단위만 1차 표시하고, 줌 인(`Constellation → Star System`)에 따라 하위 단위와 1문서/추론 엣지를 점진 전개한다.
   - 강한 단언 교차 단위 브리지(`P_i >= 0.45` 또는 Core 등급)는 `crossEdgeAlpha` 억제를 해제하고 부드러운 곡선 골격으로 띄운다.
2. **복합 강도 백본 필터 + 천구 좌표 동결**:
   - Rev. 1의 단일 `근거 ≥ 2/3` 필터를 폐기하고, 합성 `W(u,v)` + Disparity/분위수 기반 **`전체 / 균형 골격 / 핵심 골격`** 프리셋을 1차 필터로 둔다(기존 `#degctl`은 보조 토글로 유지). 필터 전환 시 `(homeX, homeY)` 좌표는 동결하고 가시성·알파만 바꾼다.
3. **우측 문맥 패널의 3단 연결 가이드 + 모순 배지**:
   - 노드 선택 시 **(1) 같은 단위의 핵심 연결**, **(2) 다른 사고 단위로 이어지는 브리지**, **(3) Adamic-Adar 2-hop 후보(상위 5개 하드 캡, 매개자·공유 문서 명시)** 순으로 카드를 나눈다.
   - 모든 카드에 `근거 문서`, `공유 문서`, `공통 이웃`, 단언/추론 배지를 표시하며, `contradiction_group_id`가 존재하는 엣지는 `HD12`를 지키기 위해 캔버스 색상 추가 대신 패널 카드의 결정론적 **모순 그룹 배지**로 드러낸다.
4. **하단 플로팅 사고 사슬 바 (Thought Trail)**:
   - `Shift+클릭` 또는 `+ 사슬`로 `A ──[관계 · 근거/공유]──▶ B ──▶ C` 경로를 누적한다. 사슬이 켜진 동안 사슬 노드와 사슬 간 브리지가 함께 점등 유지되고, 우측 근거 문서 섹션이 **사슬 공유 문서 우선**으로 재정렬된다.
   - 사슬 바는 `renderer.fitAvoid`에 등록되어 그래프 맞춤 영역을 침범하지 않으며, 원클릭 `종합 수집에 담기`로 기존 `synthSet` 파이프라인에 분리 이관한다.

### 안 B: 초점 동심원 렌즈 (Concentric Ego-Unit Lens)

고차수 허브(연결 수 50–200+), 엔티티 딥링크(`deg >= 8`), 링크 전용 페이지(`entity_link.html`), 단일 성단 지배 그래프(`maxDeg / N > 0.6`)에서 밀집 털실 없이 즉각적 해부를 제공하는 **집중 탐색 렌즈**다.

- 선택 엔티티를 중앙에 고정하고 주변 노드를 의미 거리에 따라 3개 동심원(Superellipse/AABB `relax` 무충돌 배치)으로 투영한다.
  - **Ring 1 (내부 · 눈높이 핵심 강결합, 하드 캡 Top-K `6–8`)**: 고정 임계 대신 복합 `W(u,v)` 상위 6–8개만 엄선해 엣지 위 관계 술어를 항상 표시한다(대형 허브 폭주·소규모 KB 빈 링 동시 방지).
  - **Ring 2 (중간 · 단위 확장 및 타 단위 브리지, 상한 `18`)**: 같은 단위의 나머지 강결합과 타 단위 브리지 노드를 배치하고 초과분은 `+N개` 패널 목록으로 제공한다.
  - **Ring 3 (외부 · 2-hop 연결 제안, 상한 `12`)**: Adamic-Adar 상위 2-hop 후보를 점선 가이드(`[6, 4]`)와 함께 배치한다(후보가 0이면 링 숨김).
- 링 위 노드를 클릭하면 극좌표 호 회피 보간으로 새 중심으로 피벗하며, 상단 빵부스러기(`A › B › C`)·`사슬로 승격`·`전체 지도로 복귀(안 A)`로 무손실 왕복한다.

### 안 C: 이중 초점 브리지 보드 (Dual-Anchor Unit-to-Unit Bridge View)

사용자가 두 개념(또는 두 사고 단위·두 멤버 KB) `A`와 `B`를 명시적으로 비교할 때, 기존 `src/claire/store/queries.py::graph_path`의 단일 최단 경로 대신 **다양화된 다중 연결 경로와 공유 근거**를 나란히 해부한다.

- 캔버스를 **좌측(A와 A의 단위 위성 `<= 8`) ↔ 중앙(매개 브리지·상위 3개 경로 레인) ↔ 우측(B와 B의 단위 위성 `<= 8`)** 3단 흐름으로 정렬한다(모바일 `< 768px`는 수직 적층).
- 허브 페널티 적용 Yen `k=3` 탐색(`maxHops <= 4`)으로 최강 단언 경로를 최상단 수평 시선선에 놓고 대안·추론 경로를 아래에 적층해 슈퍼허브 붕괴를 방지한다.
- 우측 문맥 패널에는 경로별 총 `W`/근거 문서 수·홉 수·추론/모순 배지, **공유 매개 엔티티**, **양쪽 공유 문서**를 함께 제시한다. 경로 카드 클릭 시 해당 경로를 선명히 강조하고 원클릭 `사슬로 보내기`로 안 A의 사고 사슬로 넘긴다. 경로가 없는 파편/단절 체제에서는 단절 사유와 공유 문서·경계 브리지를 명시한다.

### 추가 독립 렌즈 (`GT-D1` · `GT-D5` 확정 반영)

안 A(`map`), 안 B(`focus`), 안 C(`bridge`)에 더해, 실측 번들(`B1` 728건·`B3` 147건 모순, 대규모 2-hop 연결 공백)의 탐색 요구를 독립 렌즈로 격상해 **5-렌즈 하이브리드 아키텍처**를 완성한다.

- **모순/긴장 렌즈 (`contradiction`)**: `contradiction_group_id` 기반 충돌 그룹을 전용 레이아웃으로 정렬하고, `HD12` 단일 색상 코드를 유지한 채 기하학적 이중 고리(`SHAPE_TENSION_RING = 3`, 내부 실선 + 외부 점선)와 우측 패널 모순 근거 카드로 충돌 명제를 대조한다.
- **발견(2-Hop 공백) 렌즈 (`discovery`)**: Adamic-Adar + `sharedDocs` + 선택적 읽기 전용 저장 임베딩 코사인 보조 신호(`GT-D2`, `GET /api/v1/kbs/{kb}/entities/{entity_id}/similarity`)로 직접 엣지가 없는 고신뢰 2-hop 후보를 점선(`[6, 4]`, `A2`)과 매개자 랜드마크 중심으로 시각화한다.

### 비교 요약

| 항목 | 현행 (AS-IS) | 안 A (단위 지도 + 사고 사슬) | 안 B (초점 동심원 렌즈) | 안 C (이중 초점 브리지) |
| :--- | :--- | :--- | :--- | :--- |
| **핵심 목적** | 전체 지형 조감 | 단위 파악·연속 사고 연결·종합 | 고차수 허브·딥링크·단일 성단 해부 | 명시적 두 개념/단위 연결 비교 |
| **기본 진입 대상** | 전체 일괄 | 개인 KB, 공유 KB, 테마, 홈 미니맵, 저차수 딥링크 | 고차수 딥링크, `entity_link.html`, 단일 성단 KB | `findPath(A, B)`, 교차 브리지 비교 |
| **공간 기억 (`P7`)** | 필터 시 재계산 | **완전 보존** (천구 좌표 동결) | `(projX, projY)` 분리 투영 후 원복 | `(projX, projY)` 분리 투영 후 원복 |
| **교차 단위 가독성** | 낮음 (`0.2` 억제) | **높음** (강한 브리지 곡선 골격) | 중간 (Ring 2에서 노출) | **최고** (상위 3개 다양화 경로 병렬 비교) |
| **다단계 사고 유지** | 불가 (단일 1-hop) | **우수** (하단 사고 사슬 + `synthSet`) | 양호 (빵부스러기 피벗 + 사슬 승격) | 양호 (A↔B 경로 고정 + 사슬 이관) |

---

## 7. 디커플링 데이터 흐름 및 사용자 워크플로우 아키텍처 (Rev. 3 구현 기준)

`app.js`의 6계층 혼재와 구 `vis-network` 호환 계층(`DataSet`·`cl_anchor`)을 전면 퇴역하고, 외부 라이브러리 없이 `WebGPURenderer`(3-파이프라인 WGSL SDF/해석적 베지어)와 `Canvas2DRenderer` 100% 패리티를 유지하는 7계층 단방향 선언적 `SceneSpec` 아키텍처를 구현했다.

### 7.1 7계층 디커플링 데이터·렌더링 파이프라인

```mermaid
flowchart TD
    DB["SQLite Knowledge DB"]
    CACHE["3-Tier Graph Intel Cache (src/claire/store/graph_cache.py — RAM + data_dir/cache/graph_intel/*.json.zst)"]
    API["1. Store & API (queries.py, vectors.py, api/v1/graph.py, api/v1/kbs.py)"]
    MODEL["2. Canonical Graph Model — src/bible/static/js/graph/model.js"]
    INTEL["3. Pure Graph Intelligence — src/bible/static/js/graph/intelligence.js"]
    VM["4. View-Model & SceneSpec — src/bible/static/js/graph/viewmodel.js"]
    LAY["5. Unit-First Superellipse Layout & 3-Stage Motion — src/bible/static/js/graph/layout.js"]

    subgraph STACK ["6. Declarative Engine & 2-Canvas Parity Stack (renderers.js · overlay.js · engine.js)"]
        L1["canvas.claire-graph-marks (WebGPU 3-Pipeline WGSL SDF 또는 Canvas2D) — CONTOUR=16 · EDGE=20 · NODE=12"]
        L2["canvas.claire-graph-labels (2D Overlay) — 2.5D 평면 · 단위/링 배지 · 화살촉 · 다중 줄 충돌 회피 라벨"]
    end

    UI["7. Workspace Controller — src/bible/static/js/graph/workspace_controller.js & app.js"]
    SYNTH["Thought Trail 서버 검증 종합 파이프라인 (POST /synthesize + ?trail= 공유)"]

    DB --> API
    DB --> CACHE
    CACHE --> API
    API --> MODEL
    MODEL --> INTEL
    MODEL --> VM
    INTEL --> VM
    VM --> LAY
    LAY --> L1
    LAY --> L2
    VM --> UI
    UI -->|"GraphViewState 디스패치"| VM
    UI -->|"순서 있는 Thought Trail 종합"| SYNTH
```

- **계층 1 (Store, 3-Tier Cache & API)**: `src/claire/store/queries.py::graph_json`, `src/claire/store/graph_cache.py`(RAM `DbBodyCache` + `A4` 준수 `{data_dir}/cache/graph_intel/*.json.zst` 디스크 + 단일 비행 빌드, 계층화 Brandes + PageRank + 단위 우선 Superellipse 좌표), `src/claire/store/vectors.py::entity_neighbor_similarity`(읽기 전용 코사인 보조 신호, 무영속화·무LLM), `src/claire/store/queries.py::synthesis_context`(서버 검증 사고 사슬), `src/claire/store/queries.py::entities_picker_list`(경량 엔티티 목록 API)를 `/api/v1/*` 및 `POST /synthesize`로 노출한다.
- **계층 2 (Canonical Graph Model — `src/bible/static/js/graph/model.js`)**: 개인/공유 KB `/graph`, 테마 `/graph`, 레거시 `/graph`, `entity_link` 에고 스타 4종 페이로드를 단일 불변 `GraphModel`(`nodes`, `edges`, `byId`, `csrAdj`, `docToNodes`, `pairEdges`, `layers`, `bridges`, `contradictionGroups`, `HD11` `orbitBand`, `surfaceKind`)으로 정규화하며 합성 `cl_` ID를 차단한다.
- **계층 3 (Pure Graph Intelligence — `src/bible/static/js/graph/intelligence.js`)**: DOM/Canvas 의존성 0. 서버 `GraphIntelligenceResponse`(`status === 'ready'`) 하이드레이션 또는 결정론적 클라이언트 가중 Louvain·`P_i`·PageRank 즉시 계산, 복합 `W(u,v)` + Disparity/분위수 백본, Adamic-Adar + `sharedDocs` + 선택적 읽기 전용 코사인 보조, 허브 페널티 다중 경로(`k=3, maxHops=4`), 5-렌즈 분석 및 진입 정책(`resolveInitialViewPolicy`)을 제공한다.
- **계층 4 (View-Model — `src/bible/static/js/graph/viewmodel.js`)**: 명시적 `GraphViewState`(`lens: 'map'|'focus'|'bridge'|'contradiction'|'discovery'`, `strengthTier`, `minDeg`, `inferredFilter`, `relFilter`, `activeDoc`, `searchSet`, `selectedNodeId`, `focusHistory[]`, `trail[]`, `bridgePair`, `activePathIdx`, `elevationMode`)에서 순수 함수 `computeScene(model, intel, state, themeTokens)`로 선언적 `SceneSpec`을 산출한다.
- **계층 5 (Layout & Motion — `src/bible/static/js/graph/layout.js`)**: 기존 방사형 별 무리 배치(`buildHierarchy`/`packStars`)를 전면 대체했다. 서버 캐시 또는 클라이언트 Unit-First Meta Layout + Intra-Unit Superellipse(`p=2/3` + AABB `relax` → 등고선 겹침 `0.0%`) + `HD11` 외곽 궤도로 정본 `(homeX, homeY)`를 동결하고, 5-렌즈 전략 + 2.5D 격리 포털 전략 + 3단계 360ms 안무기(`prefers-reduced-motion: reduce` 즉시 스냅)를 구동한다.
- **계층 6 (Declarative Engine & 2-Canvas 3-Pipeline Parity Stack — `renderers.js` · `overlay.js` · `engine.js`)**:
  - **`canvas.claire-graph-marks` (WebGPU 또는 Canvas2D)**: 단일 렌더 패스 안의 3-파이프라인 WGSL(`contour` SDF 둥근/원형 등고선 `CONTOUR_STRIDE=16`, `edge` 해석적 2차 베지어 `sdBezier` + 3-점 Gauss-Legendre 호길이 점선 `EDGE_STRIDE=20`, `node` 4종 도형 `NODE_STRIDE=12` 및 모순 이중 고리 `SHAPE_TENSION_RING=3`)과 `Canvas2DRenderer`가 동일한 다중 패스 `Frame` 버퍼를 100% 패리티로 그린다.
  - **`canvas.claire-graph-labels` (`src/bible/static/js/graph/overlay.js`)**: 2.5D 투시 평면 프레임·`z` 배지, 최저 밀도 사분면 단위 제목, 렌즈 헤더, 곡선 접선 화살촉, 적응형 다중 줄 줄바꿈 + 4단×10슬롯 AABB 충돌 회피 라벨, 3단계 천문 LOD(`allsky`/`constellation`/`starsystem`), 모션 적응 LOD(`lite`/`full`), 사고 사슬 스텝 배지를 그린다.
  - **`src/bible/static/js/graph/engine.js`**: 구 `vis-network` `DataSet` 파사드와 `cl_` 앵커 핵을 완전 제거한 선언적 `ClaireGraph.Engine`이다. 2.5D `_project`/`DOMtoCanvas` 역변환, 5단계 Painter 패스, `z=0` 우선 + 곡선 베지어 + 등고선 히트 테스트, `fitAvoid`·`coveredWidth`, WebGPU→Canvas2D 자동 폴백을 관리한다.
- **계층 7 (UI 컨트롤러 & 적재 순서)**: `src/bible/static/js/graph/workspace_controller.js`가 5-렌즈 전환, 강도/차수 필터, `Thought Trail` 통합 관리·`?trail=` URL 동기화·`POST /synthesize` 체크아웃, 3단 우측 패널, 2.5D 제어를 담당하고 `src/bible/static/js/app.js`는 셸 라우팅과 문서 리더 연결에 집중한다. `src/bible/web/pages.py::_GRAPH_ENGINE_FILES`는 `core.js → model.js → intelligence.js → viewmodel.js → layout.js → renderers.js → overlay.js → engine.js → workspace_controller.js` 9개 모듈을 의존 순서로 적재한다.

### 7.2 사용자 탐색·연결·종합 워크플로우

```mermaid
flowchart LR
    ENTRY["진입 표면 감지 (resolveInitialViewPolicy)"]
    MA["안 A: 사고 단위 지도 (개인 · 공유 · 테마 · 저차수 딥링크)"]
    MB["안 B: 초점 동심원 렌즈 (고차수 딥링크 · 링크 전용 · 단일 성단)"]
    MC["안 C: 이중 초점 브리지 (findPath · 교차 브리지 비교)"]
    INSPECT["단일 클릭 경량 탐색 (Inspect — 3단 패널 · 모순 배지 · 등고선 유지)"]
    COMMIT["명시적 커밋 (Shift+클릭 / +사슬 / 사슬로 승격·보내기)"]
    TRAIL["하단 사고 사슬 바 (Thought Trail — 공유 문서 우선 정렬)"]
    CHECKOUT["원클릭 synthSet 체크아웃 (종합 리포트 생성)"]

    ENTRY -->|"기본 / 다중 단위"| MA
    ENTRY -->|"고차수 딥링크 / 링크 전용 / 단일 성단"| MB
    ENTRY -->|"명시적 A↔B 비교"| MC
    MA <-->|"집중 렌즈 토글 / 전체 지도로 복귀"| MB
    MA <-->|"경로 비교 / 사슬로 보내기"| MC
    MB <-->|"비교 대상 선택 / 매개자 집중"| MC
    MA --> INSPECT
    MB --> INSPECT
    MC --> INSPECT
    INSPECT --> COMMIT
    COMMIT --> TRAIL
    TRAIL -->|"추가 연결 반복"| INSPECT
    TRAIL --> CHECKOUT
```

---

## 8. 운영 규모 9개 번들 익명화 실측 검증 (`B1`–`B9`) 및 설계 보정

`B4` 원칙을 엄격히 준수해 실제 운영 그래프 번들 9종(포맷 v7, `Host A`·`Host B`, URL·토큰·실제 엔티티명 완전 익명화)을 격리 스크래치 환경에서 분석하고, 현행 `src/bible/static/js/graph/core.js` + `src/bible/static/js/graph/simulation.js`를 Node.js로 직접 실행해 알고리즘·성능·가독성 가정을 검증했다.

### 8.1 9개 운영 번들 익명화 위상·근거 프로파일

*(전 번들에서 `cross_layer_bridges = 0`, `kb_layer_subscriptions = 0`, `rel_sources_empty_pct = 0%` 확인.)*

| 번들 | 호스트 · 종류 | 엔티티 | 엣지 | 문서 | 차수 p50/p90/최대 | 고립% / 쌍% | 차수≥5 | GCC% (컴포넌트) | `edgeDocs≥2` | `sharedDocs≥2` | 삼각지지% (`SN≥1`) | 다중술어% | 추론% / 모순건수 | 단위≥3 (`Q`) | 교차% (강결합) | 2-hop `SN≥2` 평균/최대 |
| :--- | :--- | ---: | ---: | ---: | :---: | :---: | ---: | :---: | ---: | ---: | ---: | ---: | :---: | :---: | :---: | :---: |
| **B1** | Host A · 개인 | 3,636 | 5,794 | 511 | 2 / 6 / 225 | 5.6 / 2.1 | 562 (15.5%) | 78.6% (296) | **1.6%** (91) | **19.8%** | **50.9%** | 7.8% | 0.5% / 728 | 180 (`0.779`) | 12.8% (124) | 8.8 / 183 |
| **B2** | Host A · 공유(현실) | 84 | 59 | 5 | 1 / 3 / 9 | 22.6 / 7.1 | 5 (6.0%) | 23.8% (29) | **0.0%** | **0.0%** | 6.8% | 1.7% | 1.7% / 0 | 8 (`0.826`) | 3.4% (0) | 0.1 / 1 |
| **B3** | Host A · 공유(창작) | 194 | 369 | 52 | 2 / 9 / 32 | 1.0 / 1.0 | 42 (21.6%) | 93.8% (5) | **0.0%** | **28.7%** | **58.5%** | 4.9% | 0.0% / 147 | 14 (`0.566`) | 30.4% (45) | 3.3 / 30 |
| **B4** | Host B · 개인 | 0 | 0 | 0 | — | — | 0 | — | — | — | — | — | — | — | — | — |
| **B5** | Host B · 공유(현실) | 48 | 53 | 3 | 1 / 5.3 / 10 | 0.0 / 0.0 | 6 (12.5%) | 81.2% (2) | **0.0%** | **0.0%** | 0.0% | 1.9% | 1.9% / 0 | 6 (`0.676`) | 15.1% (0) | 0.4 / 4 |
| **B6** | Host B · 공유(현실) | 16 | 21 | 1 | 2 / 5.5 / 8 | 6.2 / 0.0 | 3 (18.8%) | 93.8% (2) | **0.0%** | **0.0%** | 38.1% | **31.2%** | 23.8% / 0 | 3 (`0.503`) | 9.5% (0) | 0.1 / 1 |
| **B7** | Host B · 개인 | 23 | 33 | 1 | 2 / 3 / 25 | 0.0 / 0.0 | 2 (8.7%) | 100.0% (1) | **0.0%** | **0.0%** | 30.3% | **32.0%** | 24.2% / 0 | 3 (`0.306`) | 27.3% (0) | 0.1 / 1 |
| **B8** | Host B · 개인 | 13 | 9 | 2 | 1 / 2.8 / 4 | 7.7 / 15.4 | 0 (0.0%) | 38.5% (4) | **0.0%** | **0.0%** | 0.0% | 0.0% | 0.0% / 0 | 2 (`0.593`) | 0.0% (0) | 0.0 / 0 |
| **B9** | Host B · 개인 | 125 | 183 | 12 | 2 / 7 / 14 | 1.6 / 0.0 | 23 (18.4%) | 96.0% (4) | **0.5%** (1) | **19.1%** | **35.0%** | 5.8% | 3.3% / 0 | 10 (`0.713`) | 14.2% (9) | 1.1 / 7 |

### 8.2 현행 `ClaireGraph.Simulation` 실측 벤치마크

| 번들 (필터) | 표시 노드 | 표시 루트 | `setTopology` | `warmup` | `step()` | BBox (px) | 맞춤 배율 `1440` / `390` | JS 강도 + Louvain | 현행 Top-8 등고선 겹침 (단위당 평균 루트) | 단위 정렬 실험: `setTopology` / 겹침 |
| :--- | ---: | ---: | ---: | ---: | ---: | :---: | :---: | :---: | :---: | :---: |
| **B1** (`deg≥0`) | 3,636 | 87 | **501.8 ms** | 48.3 ms | **10.42 ms** | 4081×2963 | `0.244` / `0.086` | 4.7 + 9.3 ms (**14.0 ms**) | **64.3%** (18/28, 평균 5.0 루트) | **80.2 ms** / **21.4%** (6/28, 39 루트) |
| **B1** (`deg≥5`) | 562 | 55 | 164.6 ms | 47.0 ms | 2.53 ms | 2615×1976 | `0.366` / `0.134` | 2.7 + 4.0 ms | **60.7%** (17/28, 평균 4.8 루트) | — |
| **B3** (`deg≥0`) | 194 | 9 | 1.9 ms | 45.4 ms | 0.52 ms | 1538×833 | `0.869` / `0.228` | 0.14 + 0.18 ms | **60.7%** (17/28, 평균 2.1 루트) | **10.8 ms** / **3.6%** (1/28) |
| **B9** (`deg≥0`) | 125 | 8 | 1.1 ms | 45.0 ms | 0.32 ms | 1107×852 | `0.849` / `0.316` | 0.07 + 0.10 ms | 10.7% (3/28, 평균 1.5 루트) | **5.1 ms** / **3.6%** (1/28) |
| **B2** (`deg≥0`) | 84 | 8 | 1.4 ms | 27.4 ms | 0.17 ms | 1193×1006 | `0.720` / `0.293` | 0.13 ms | 3.6% (1/28, 평균 1.0 루트) | — |
| **B5** (`deg≥0`) | 48 | 5 | 0.5 ms | 19.9 ms | 0.12 ms | 689×531 | `1.364` / `0.508` | 0.08 ms | 4.8% (1/21, 평균 1.3 루트) | — |
| **B6/B7/B8** | 13–23 | 2–3 | 0.1–0.2 ms | 4–9 ms | 0.03–0.06 ms | ~500×190 | `1.600` / `~0.69` | `< 0.05 ms` | 0–33% | — |

- **안 B 실시간 계산 비용**: `B1` 1위 허브(`deg=225`, 고유 이웃 162개)에서 링 순위 산정 + 2-hop 스캔이 **0.73 ms**.
- **안 C 실시간 계산 비용**: `B1`에서 가중치/차수 정렬 이웃 순회 기준 상위 3개 단순 경로(`maxHops=4`) 탐색이 **0.54 ms**.

### 8.3 실측으로 확정한 4대 필수 설계 보정 (Rev. 1 → Rev. 2)

1. **보정 1 — `edgeDocs >= 2` 단독 임계 실패(7/9 번들 0%)와 복합 `W(u,v)` 전환**:
   - 511개 문서가 쌓인 `B1`에서도 엣지의 **98.4%**는 `edge.sources.length == 1`(`>=2`는 1.6%, `>=3`는 0.2%)이며, 52개 문서의 `B3`를 포함한 **7/9 번들(`B2`, `B3`, `B5`, `B6`, `B7`, `B8`)에서 `edgeDocs >= 2`는 0.0%**다(`B9`는 0.5%).
   - 원인: 정확히 같은 `(u, 술어, v)` 삼중항이 여러 문서에 문자 그대로 반복되는 경우는 드물고, 실제 강한 연관성은 **`sharedDocs >= 2`**(`B1` 19.8%, `B3` 28.7%, `B9` 19.1%), **삼각 지지 `SN >= 1`**(`B1` 50.9%, `B3` 58.5%, `B9` 35.0%, `B6` 38.1%, `B7` 30.3%), **다중 술어 쌍**(`B6`/`B7` 31–32%)으로 드러난다.
   - 조치: Rev. 1의 `근거 >= 2/3` 단독 필터를 전면 폐기하고 §4.4의 복합 `W(u,v)` + Disparity/규모 적응 분위수 백본으로 교체했다.

2. **보정 2 — 미수정 `simulation.js` 위 등고선 60–64% 겹침과 단위 정렬 Louvain 해소**:
   - 현행 `buildHierarchy`는 동일 Louvain 커뮤니티를 평균 `5.0`개(`B1`)·`2.1`개(`B3`) 별 루트로 분산시켜, 기존 좌표 위에 그대로 등고선을 그리면 상위 8개 단위 경계 상자가 **64.3% (`B1`) / 60.7% (`B3`)** 겹친다.
   - 조치: 클라이언트 가중 Louvain(`B1`에서 **9.3 ms**)을 먼저 계산하고 `buildHierarchy`의 부모 배정을 단위 내부 엣지 및 단위당 1차 앵커로 정렬한다. 실험 결과 등고선 겹침이 `B3` **60.7% → 3.6%**, `B1` **64.3% → 21.4%**(1단위 1루트 강제 시 `~0%` 수렴)로 급감하고, `packStars`의 `O(R^3)` 병목(`87` 루트 → `501.8 ms`)도 **`80.2 ms` 이하로 6배 이상 단축**된다.

3. **보정 3 — 매크로 단위 상한(6–12) 및 안 B Ring 1 하드 캡 Top-K(6–8) + 2-hop 상한**:
   - `B1`은 크기 3 이상 단위가 **180개**(`Q=0.779`)에 달하므로 개관 화면에 모두 등고선을 그리면 가독성이 붕괴한다. 매크로 개관(`N > 200`)은 상위 **6–12개** 매크로 단위만 1차 표시하고 줌 인 시 하위 단위를 전개해 데스크톱 맞춤 배율도 `0.244 → >0.45`로 회복시킨다.
   - 안 B Ring 1에 고정 임계(`doc2_or_sd2`)를 쓰면 `B1` 1위 허브에서 **90개**가 Ring 1에 몰려 폭주하는 반면 `B2`/`B5`–`B8`에서는 **0개**가 된다. 따라서 **하드 캡 Top-K (`6–8`)**가 필수다.
   - 2-hop 삼각 폐쇄도 `B1` 대형 허브에서 단순 `SN >= 2`가 최대 **183개**(평균 8.8)까지 폭발하므로, `sharedDocs >= 1` 우선 게이트(평균 4.5로 절반 축소) + Adamic-Adar **상위 5개 하드 캡**을 강제한다.

4. **보정 4 — 안 C 위상 체제 한계 및 모순(`contradiction_group_id`) 결정론적 배지 표출**:
   - 안 C는 연결된 다중 단위 KB에서 매우 강력하다: `B1` 15/15 단위 쌍 연결(평균 2.33홉, 2.87경로, **슈퍼허브 붕괴 0/10**), `B3` 15/15 연결(1.40홉, 3.00경로, 교차 엣지 30.4%, 붕괴 0/10), `B9` 10/15 연결(2.0홉, 3.0경로, 붕괴 0/10). 반면 파편/단일 성단 KB(`B2` 1/15·GCC 23.8%, `B8` 0/1, `B7` 단일 허브 경유)에서는 다중 경로가 성립하지 않으므로 단절 안내 + 공유 문서/경계 브리지 대안을 필수로 제공한다. 또한 밀집 허브(`B3`) 예산 초과를 막기 위해 가중치/차수 정렬 우선 또는 양방향 탐색을 사용한다.
   - `B1`(**728건**)과 `B3`(**147건**)에 실재하는 `contradiction_group_id` 모순 엣지는 `HD12`를 훼손하지 않기 위해 캔버스에 별도 경보 색상을 추가하지 않고 우측 문맥 패널·경로 카드에 결정론적 **모순 그룹 배지**로 표출한다.

---

## 9. 시각 프로토타입 안내 (Rev. 2)

[`prototypes/graph_thought_connection_prototype.html`](prototypes/graph_thought_connection_prototype.html)은 외부 의존성 없이 브라우저에서 바로 열어 Rev. 2 설계를 인터랙티브하게 검증할 수 있는 시각 프로토타입이다(`B4` 원칙 준수: 운영 데이터를 쓰지 않고 AI 시스템·지식 인프라 주제의 합성 목업 데이터로 구성).

- **상단 전환 막대**:
  - **진입 대상 프리셋**: `개인 KB (안 A)` / `공유 KB (안 A 골격)` / `테마 (다중-KB 안 A)` / `허브·엔티티 링크 (안 B 자동 진입)` / `경로·개념 비교 (안 C 자동 진입)`으로 §3.2의 진입 분화 로직을 즉시 시연한다.
  - **수동 모드 및 표시 제어**: `AS-IS / 안 A / 안 B / 안 C`, 복합 `W(u,v)` 백본 프리셋(`전체 / 균형 골격 / 핵심 골격`), `단위 경계`, `화면 폭`(데스크톱 / 420px 모바일), `테마`(밝게 / 어둡게).
- **핵심 상호작용 검증 항목**:
  - **안 A**: 시맨틱 줌(`scale < 0.72` 전천 매크로 ↔ `scale >= 1.0` 항성계 세부 전개), 복합 `W(u,v)` 분해 칩(`근거 문서`·`공유 문서`·`공통 이웃`·`단언/추론`·`모순 그룹` 배지), `Shift+클릭`/`+ 사슬` 누적 및 원클릭 `종합 수집에 담기`, 말단 노드 클릭 시 막다른 클릭 제로 탈출구.
  - **안 B**: Ring 1 하드 캡 Top-6 눈높이 술어, Ring 2 확장/브리지, Ring 3 Adamic-Adar 2-hop 점선 가이드, 극좌표 호 회피 피벗(`A › B › C`), `사슬로 승격` 및 `전체 지도로 복귀(안 A)` 모션 역활공.
  - **안 C**: 허브 페널티 적용 상위 3개 다양화 경로 비교, 공유 매개자·공유 문서·모순 배지 확인, `사슬로 보내기`.
  - **인터랙티브 아키텍처 청사진 패널**: 워크스페이스 하단에서 7계층 파이프라인(`DB/graph_json → model.js → intelligence.js → viewmodel.js → simulation.js → 3-Canvas 스택 → Thought Trail → synthSet`) 각 단계를 클릭해 책임, §8 실측 지연 시간(`B1` 3,636노드 기준 Louvain 9.3 ms · 안 B 0.73 ms · 안 C 0.54 ms), 원칙 가드레일을 확인할 수 있다.

---

## 10. 확정된 소유자 결정 (`GT-D1`–`GT-D9`, 2026-12-19)

| ID | 질문 | 확정 결정 | 구현 요약 |
| :--- | :--- | :--- | :--- |
| **GT-D1** | 기본 그래프 뷰 및 진입 표면별 분화 | **하이브리드 표면 적응형 5-렌즈 아키텍처** | `map`(개인·공유·테마·홈 미니맵·저차수 딥링크), `focus`(고차수 딥링크·`entity_link.html`·단일 성단), `bridge`(명시적 `A↔B` 경로 비교), `contradiction`(모순/긴장 대조), `discovery`(2-hop 공백 탐색) 5개 렌즈를 `ClaireGraph.Intelligence.resolveInitialViewPolicy`로 표면·위상 체제에 맞게 진입시키고 무손실 전환한다. |
| **GT-D2** | 결합 강도 및 유사도 보조 신호 | **복합 `W(u,v)` + 읽기 전용 저장 임베딩 코사인 보조 신호** | `W(u,v)`(`assertedDocs`·`sharedDocs`·삼각 지지·다중 술어·추론 가중치)를 주 결합 지표로 사용하고, `GET /api/v1/kbs/{kb}/entities/{entity_id}/similarity`(`src/claire/store/vectors.py::entity_neighbor_similarity`)로 저장 임베딩 코사인 보조 신호를 읽기 전용으로 제공한다. **DB 영속화 0(`similar_to` 비저장), LLM/임베딩 호출 0**, 불가 시 명시적 `available: false` + `reason`(`C2`). |
| **GT-D3** | 강도 백본 필터, 차수 필터(`#degctl`) 및 좌표 안정성 | **적응형 강도/Disparity 필터 1차 + `#degctl` 보조 + `(homeX, homeY)` 동결** | `all / balanced / core` 강도·Disparity 백본을 1차 필터로, `#degctl` 차수 슬라이더를 보조 제어로 제공한다. 필터 전환 시 정본 `(homeX, homeY)` 좌표를 동결해 `P7` 공간 기억을 보존하며, 딥링크 대상 엔티티는 초기 필터 숨김에서 면제한다. |
| **GT-D4** | 사고 단위 생성, 레이아웃 전략 및 서버 캐시 | **방사형 별 배치(`buildHierarchy`/`packStars`) 전면 교체 → 단위 우선 메타 배치 + 단위 내 Superellipse(`p=2/3` + AABB `relax`) + 3계층 서버 증분 캐시** | `src/bible/static/js/graph/layout.js`와 `src/claire/store/graph_cache.py`가 Unit-First Meta Layout + Intra-Unit Superellipse(`p=2/3` + AABB `relax`)로 모든 규모의 등고선 겹침률을 **0.0%**로 해소하며 `HD11` 외곽 궤도(`pair`/`isolated`)를 보존한다. 서버 사전 계산은 `kb_id`/필터 키로 격리된 3계층 캐시(RAM `DbBodyCache` + `A4` 준수 `{data_dir}/cache/graph_intel/*.json.zst` + 단일 비행 빌드)로 제공한다. |
| **GT-D5** | 모순(`contradiction_group_id`) 및 2-hop 발견 표출 | **독립 모순/긴장 렌즈(`contradiction`) 및 발견(2-Hop 공백) 렌즈(`discovery`)** | 우측 3단 패널 카드·배지에 더해 독립 렌즈 2종을 제공한다. 모순은 `HD12`를 지켜 추가 색상 없이 `SHAPE_TENSION_RING = 3`(내부 실선 + 외부 점선 이중 고리)과 근거 카드로, 2-hop 후보는 `A2` 점선(`[6, 4]`) + 매개자·`sharedDocs`·선택적 읽기 전용 코사인 보너스로 표출한다. |
| **GT-D6** | 사고 사슬(`Thought Trail`), 종합 파이프라인 및 URL 공유 | **순서 있는 `Thought Trail`로 `synthSet` 통합·대체 + 서버 검증 `synthesis_context` + 읽기 범위 `?trail=` URL 공유** | `Thought Trail`이 구 `synthSet`을 단일 순서 개념으로 통합·대체한다. `POST /synthesize`는 구조화된 `trail` 입력을 받아 `src/claire/store/queries.py::synthesis_context`가 `active_relations`로 연속 엣지를 서버 검증(`C1`/`A2`, 클라이언트 술어 문자열 비신뢰)한 뒤 사슬 요약·공유 출처 블록을 생성한다. `?trail=` URL 공유는 기존 읽기 권한 경로에서만 동작하며(`B1`/`B3`, 최대 20 ID / 512B, 비존재/숨김 엔티티 오라클 금지, `/entity/{token}`·`/silvercord/{token}/graph` 무시). |
| **GT-D7** | 렌더링 스택 및 엔진 아키텍처 | **7계층 선언적 `SceneSpec` 엔진 + 3-파이프라인 WebGPU WGSL SDF & 100% Canvas2D 패리티 (`DataSet`·`cl_` 완전 퇴역)** | `vis-network` 호환 `DataSet` 셸과 `cl_anchor`/`cl_*` 검색 앵커 핵을 전면 제거했다. `canvas.claire-graph-marks` + `canvas.claire-graph-labels` 2-캔버스 DOM 위에서 `CONTOUR_STRIDE=16`(SDF 등고선)·`EDGE_STRIDE=20`(해석적 2차 베지어 `sdBezier` + 호길이 점선)·`NODE_STRIDE=12`(`SHAPE_TENSION_RING=3`) 3-파이프라인 WebGPU WGSL과 `Canvas2DRenderer` 100% 패리티를 구현한다. |
| **GT-D8** | 포크 패턴 채택, 노드 중요도 스케일링 및 경량 엔티티 API | **포크 순수 알고리즘 채택 + 자율 계층화 Brandes 매개 중심성·PageRank + 경량 엔티티 목록 API** | 원칙 부합 포크 패턴(결정론적 Louvain·Superellipse/AABB `relax`·다중 줄 충돌 회피 라벨·모션 LOD)만 순수 이식하고, `src/claire/store/graph_cache.py`에 자율 계층화 Brandes(`<=256` exact, `<=2500` `stratified_k256`, `>2500` `stratified_k128`, `B1` 실측 288.7ms 콜드 / 1.8ms 웜 / `Imp ρ=0.9944`) + PageRank를 구현했다. 콘솔 엔티티 선택기는 `GET /api/v1/kbs/{kb}/entities`(`entities_picker_list`)로 분리했다. |
| **GT-D9** | 대규모·모바일·테마 `map` 렌즈 초기 과밀 완화 (Option 3 + Option C 융합) | **적응형 2단계 사고 단위 메타-그래프 + 상한 없는 무줌 누적 펼침 + 호버 유기적 윤곽선 + 윤곽선 클릭 줌 (`#dock-mapmodebar`)** | `lens === 'map'`이고 매크로 사고 단위가 `3`개 이상이며 단일 엔티티 딥링크가 없을 때, `N >= 180`(데스크톱) 또는 `N >= 60`(모바일·`theme` 표면)에서 `mapViewMode = 'meta'`로 시작한다. 접힌 단위는 이중 반투명 외곽 고리를 갖는 원형 `unit_supernode` 등고선(내부 `K = clamp(round(3 + sqrt(N)), 4, 9)`개 `previewDots`와 Prim MST 성좌 `previewEdges`, `HD12` 준수)과 대표 앵커 1개로 축약하고, 매크로 단위 쌍 교차 연결은 상위 12개 `umeta:uA:uB` 가상 곡선 브리지로 묶는다. 클릭한 접힌 단위는 상한 없이 제자리에서 누적 펼침(`expandedUnitIds`, `preserveCamera: true`로 카메라 무이동)되며, 모든 매크로 단위를 펼치면 외곽/잔여 개체(`pair`/`isolated`)까지 100% 공개한다. 펼쳐진 단위는 항상 `unit_hull`(`hoverOnly: !state.showUnitContours`)을 내보내 `윤곽선` 토글이 꺼져 있어도 호버 시 부드러운 유기적 등고선(`buildOrganicHull`)과 테두리 배지를 드러내고, 빈 윤곽선 영역 클릭(`zoom-in` 커서) 시 `focusUnit`으로 해당 단위를 확대한다. `#dock-mapmodebar`가 `별자리 전체`(`atlas`, 전환 시 `_userCameraOverride = false` + 100% 뷰포트 맞춤) ↔ `단위 요약`(`meta`) 및 `윤곽선` 토글을 제공한다. |

---

## 11. 구현된 아키텍처 및 모듈 매핑

현재 동작의 상세 정본은 [`../implementation/GRAPH_ENGINE.md`](../implementation/GRAPH_ENGINE.md)와 [`../implementation/openapi.yaml`](../implementation/openapi.yaml)에 기록되어 있다.

- **클라이언트 9-모듈 선언적 `SceneSpec` 엔진 (`src/bible/static/js/graph/`)**:
  - `src/bible/static/js/graph/core.js`: 네임스페이스·수학/이징(`easeChoreo`, `quadBezierPoint`)·해시·테마 토큰·상수(`LENSES`, `STRENGTH_TIERS`, `SHAPE_TENSION_RING=3`). `DataSet` 제거.
  - `src/bible/static/js/graph/model.js`: 4종 페이로드 → 불변 `GraphModel` 정규화(`HD11` `orbitBand`, `cl_` 차단).
  - `src/bible/static/js/graph/intelligence.js`: `W(u,v)`·Disparity 백본, 서버 캐시 하이드레이션/클라이언트 Louvain·`P_i`·PageRank, Adamic-Adar + 읽기 전용 코사인 2-hop, 허브 페널티 다중 경로, 5-렌즈 분석 및 `resolveInitialViewPolicy`.
  - `src/bible/static/js/graph/viewmodel.js`: `(model, intel, state, themeTokens) -> SceneSpec` 순수 투영(5-렌즈·2.5D·Thought Trail·비-`cl_` 검색 강조).
  - `src/bible/static/js/graph/layout.js`: Option C 기본 별자리 계층 배치(`buildStarHierarchy` + `packStars`, `hydratedFromServer` 시에도 유지) + `computeUnitRectsFromCoords` 갱신 + `HD11` 외곽 궤도 + 하이브리드 Bubble-Sets/Marching Squares 유기적 등고선 빌더(`buildOrganicHull`, `pointInPolygon`, `triangulateEarClip`) + Unit-First Superellipse 전략 + 5-렌즈·2.5D 포털 전략 + 3단계 360ms 안무기.
  - `src/bible/static/js/graph/renderers.js`: `Frame`(`CONTOUR_STRIDE=16`, `EDGE_STRIDE=20`, `NODE_STRIDE=12`, `SHAPE_TENSION_RING=3`, `hulls[]`), 5-파이프라인 `WebGPURenderer`(기존 SDF/해석적 베지어 + 유기적 `hullFillPipeline`/`hullStrokePipeline`) + `Canvas2DRenderer` 100% 패리티.
  - `src/bible/static/js/graph/overlay.js`: 2.5D 평면 프레임·유기적 능선(`crestX`/`crestY`) 단위/렌즈 헤더·비호버 `hoverOnly` 배지 생략·`_unitBadgeRects` 배지 히트 영역·`unit_supernode` MST 성좌(`previewDots`/`previewEdges`)·곡선 접선 화살촉·충돌 회피 라벨·3단계 천문 LOD·모션 적응 LOD.
  - `src/bible/static/js/graph/engine.js`: 2-캔버스 DOM 선언적 `ClaireGraph.Engine`, `minZoom: 0.02` 및 `effMinZoom` 100% 맞춤, 월드 공간 `_hullCache` 캐시·`_hoverUnitId` 기반 `hoverOnly` 윤곽선 드러냄·`unit_hull` `zoom-in` 커서·노드 우선 히트 테스트·배지 포함 점-다각형 `_hitContour`·WebGPU→Canvas2D 폴백.
  - `src/bible/static/js/graph/workspace_controller.js`: `별자리 전체`/`단위 요약`/`윤곽선`/5-렌즈·강도/차수 필터·상한 없는 무줌 누적 펼침(`expandUnitLocal`)·펼친 `unit_hull` 클릭 줌(`focusUnit`)·Thought Trail/`?trail=`·모순 증인 도크·2.5D 제어 컨트롤러(`src/bible/web/pages.py::_GRAPH_ENGINE_FILES` 적재).
- **백엔드 스토어·캐시·API**:
  - `src/claire/store/graph_cache.py`: `ALGO_VERSION = "gt-v2"`, 계층화 Brandes + PageRank + Louvain + Superellipse 배치, 3계층 `A4` 준수 캐시(`DbBodyCache` + `{data_dir}/cache/graph_intel/*.json.zst` + 단일 비행).
  - `src/claire/store/vectors.py::entity_neighbor_similarity`: 읽기 전용 저장 임베딩 코사인(`numpy` 고속 경로 / 순수 Python 상한 120, `C2` 명시 사유).
  - `src/claire/store/db.py::theme_graph_content_token`: 테마 그래프 캐시 검증 토큰.
  - `src/claire/store/queries.py::synthesis_context`, `src/claire/store/queries.py::synthesize`, `src/claire/store/queries.py::entities_picker_list`: 서버 검증 `Thought Trail` 종합 및 경량 엔티티 목록 조회.
  - `src/claire/api/v1/{schemas,graph,kbs,router}.py`, `src/claire/api/security.py`, `src/claire/api/server.py`: `/api/v1/kbs/{kb}/graph/intelligence`, `/api/v1/themes/{theme_number}/graph/intelligence`, `/api/v1/kbs/{kb}/entities/{entity_id}/similarity`, `/api/v1/kbs/{kb}/entities`, `POST /synthesize`(`trail` 입력·`trail_ids` 응답).
- **워크스페이스·표면·검증**:
  - `src/bible/static/js/app.js`, `src/bible/static/js/local_graph.js`, `src/bible/static/js/icons.js`, `src/bible/templates/index.html`, `src/claire/api/templates/entity_link.html`, `src/bible/static/css/workspace.css`, `src/claire/i18n/locales/ko.json`, `src/claire/i18n/locales/en.json`.
  - 검증: `tests/test_graph_intelligence_backend.py`, `tests/test_api_v1_reference.py`, `tests/test_graphview.py`, `tests/test_graphview_runtime.py`, `tests/test_docs_consistency.py`, `e2e/workspace.spec.js`.

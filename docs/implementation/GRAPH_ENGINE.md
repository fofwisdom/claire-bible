# 그래프 엔진 구현 정본 (Graph Engine Implementation Reference)

기준 커밋: `00d13be9` 작업 트리 (2026-12-20 Option C 별자리·메타-그래프·유기적 윤곽선·동심원 초점 융합, Schema v96 모순 증인 서브그래프, 우측 `#entity-dock` 분리 반영; 처음 작성 `99f98e3`, 2026-10-31) · 대상 독자: 지식 그래프 화면과 백엔드 그래프 지능 경로를 고치거나 확장하는 에이전트 · 설계 원칙(왜 이렇게 만들었는가): [GRAPH_THOUGHT_CONNECTION_DESIGN.md](../design/GRAPH_THOUGHT_CONNECTION_DESIGN.md), [GRAPH_ENGINE_SHOPIFY_EDITIONS_ADOPTION_DESIGN.md](../design/GRAPH_ENGINE_SHOPIFY_EDITIONS_ADOPTION_DESIGN.md), [DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md](../design/DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md), [CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md](../design/CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md), 페이지 조립과 정적 자산: §10, [GRAPHVIEW_MODULARIZATION_AND_STATIC_ASSET_DESIGN.md](../design/GRAPHVIEW_MODULARIZATION_AND_STATIC_ASSET_DESIGN.md)

이 문서는 **지금 코드가 무엇을 어디서 어떻게 하는지**를 적는다. 줄 번호는 금방 바뀌므로 파일 경로와 함수·상수 이름을 기준점으로 삼는다. 찾을 때는 `grep -n "<이름>" <파일>`을 쓴다. 각 항목에는 근거를 붙였다.

- **[코드]** 기준 커밋의 소스에서 직접 확인한 사실
- **[실측]** 브라우저·Python·Node.js로 측정한 값(측정 조건을 함께 적음)
- **[결정]** 확정 정책
- **[미검증]** 확인하지 못한 것. 사실로 인용하지 않는다

---

## 0. 작업 전에 알아 둘 것

1. **[코드] 엔진은 외부 의존성이 없다.** 클라이언트 그래프 스택은 `src/bible/static/js/graph/` 아래 9개 순수 JS 모듈(`core.js` → `model.js` → `intelligence.js` → `viewmodel.js` → `layout.js` → `renderers.js` → `overlay.js` → `engine.js` → `workspace_controller.js`)로 구성되며 `src/bible/web/pages.py::_GRAPH_ENGINE_FILES` 순서로 번들링·인라인된다. CDN 스크립트를 추가하지 않는다.
2. **[코드] 구 `vis-network` `DataSet` 호환 계층과 `cl_` 앵커 핵은 퇴역했다.** 그래프 화면은 불변 `GraphModel` → 순수 `SceneSpec` → `ClaireGraph.Engine` 단방향 선언 파이프라인으로 구동된다. 검색 강조는 숨은 `cl_anchor` 노드가 아니라 `SceneSpec`의 `search_backdrop` 계층으로 처리한다.
3. **[코드] `WORKSPACE_HTML`은 모듈 import 시점에 한 번 만들어진다**(`src/bible/web/pages.py::_build_standalone_workspace_html`). JS/CSS/템플릿을 고친 뒤에는 서버를 재시작해야 화면에 반영된다.
4. **[코드] 마커·런타임 테스트가 핵심 불변식을 검사한다.** `tests/test_graphview.py`, `tests/test_graphview_runtime.py`, `tests/test_graph_intelligence_backend.py`, `tests/test_api_v1_reference.py`, `tests/test_biome_lint.py`, `tests/test_ui_line_icons.py`가 엔진 스트라이드·5-렌즈·Thought Trail·백엔드 캐시·OpenAPI 3.1·Biome/선 아이콘 규약을 검증한다.
5. **[결정] 운영 서버에 셸로 접근하거나 배포하지 않는다.** 검증은 개발 모드와 익명화된 그래프 번들로 한다(§8).
6. **[결정] 단일 색상 코드(`HD12`)와 라이트·다크 테마 추종을 유지한다.** 캔버스 색상은 엔티티 타입(`TYPE_COLORS`) 하나만 사용하며, 등고선·강도·모순 표시는 중립 명도 틴트·굵기·곡률·점선·기하 형태(`SHAPE_TENSION_RING`)로만 부호화한다.
7. **[결정] Option C 융합: 별자리 전체(`atlas`)를 기본으로 두고 물리·모드 전환을 통합한다.** 기본 전체 지도는 서버 지능 하이드레이션 여부(`hydratedFromServer`)와 무관하게 항상 `00d13be9` 별자리 계층 배치(`buildStarHierarchy` + `packStars`)와 실시간 물리(`_stepStarPhysics`: 궤도 드리프트 `0.012 rad/s`, 호버 수축, 커서 자기장/파동, 드래그 관성, 공간 충돌, `prefers-reduced-motion` 차단)로 동작하며 `minZoom: 0.02` 및 `effMinZoom = Math.min(minZoom, fitScale)`로 보이는 노드의 100%를 뷰포트 안에 맞춘다. 같은 엔진 위에서 `mapViewMode: 'meta'`(단위 요약 슈퍼노드·상한 없는 무줌 누적 펼침·호버 윤곽선·윤곽선 클릭 줌), `showUnitContours: true`(유기적 클러스터 윤곽선, 기본 `false`), `lens: 'focus'`(동심원 중심 연결)를 매끄럽게 전환한다.

---

## 1. 파일 지도

### 1.1 클라이언트 9-모듈 선언적 `SceneSpec` 엔진 (`src/bible/static/js/graph/`) [코드]

| 파일 | 역할 | 주요 기호 |
| :--- | :--- | :--- |
| `src/bible/static/js/graph/core.js` | `window.ClaireGraph` 네임스페이스, 수학·이징·베지어·FNV-1a 해시·PRNG, 색/테마 토큰, 이벤트, 2.5D·렌즈·도형 상수 (`DataSet` 없음) | `clamp`, `lerp`, `smoothstep`, `easeChoreo`, `quadBezierPoint`, `quadBezierTangent`, `hash32`, `seededRng`, `TYPE_COLORS`, `resolveThemeTokens`, `Emitter`, `LENSES`, `STRENGTH_TIERS`, `SHAPE_CIRCLE`, `SHAPE_RING`, `SHAPE_SQUARE`, `SHAPE_TENSION_RING` |
| `src/bible/static/js/graph/model.js` | KB `/graph`, 테마 `/graph`, 레거시 `/graph`, `entity_link` 에고 스타 4종 페이로드를 불변 `GraphModel`로 정규화 (`cl_` 차단, `HD11` `orbitBand` 분류) | `ClaireGraph.Model.normalizeGraphPayload`, `withUpdatedNodeLabel`, `detectSurfaceKind`, `buildPrimaryAdjacency` |
| `src/bible/static/js/graph/intelligence.js` | DOM/Canvas 무의존 순수 그래프 지능: 복합 `W(u,v)`·Disparity/분위수 백본, 서버 캐시 하이드레이션 또는 클라이언트 가중 Louvain·`P_i`·PageRank, Adamic-Adar + 읽기 전용 코사인 2-hop, 허브 페널티 다중 경로(`k=3`), 매크로 단위 메타 브리지(`unitMetaBridges`), 5-렌즈 분석, 진입 정책(`mapViewMode`) | `ClaireGraph.Intelligence.analyze`, `computeEdgeStrength`, `detectThoughtUnits`, `computeBridgeIndex`, `computeUnitMetaBridges`, `computeTwoHopCandidates`, `computeMultiPaths`, `computeContradictionLensData`, `computeDiscoveryLensData`, `resolveInitialViewPolicy` |
| `src/bible/static/js/graph/viewmodel.js` | 명시적 `GraphViewState` → 선언적 `SceneSpec` 순수 투영 (5-렌즈, 기본 `showUnitContours: false`, `mapViewMode: 'atlas' | 'meta'` `unit_supernode` MST 성좌 `previewEdges`/`umeta:` 브리지, 상한 없는 누적 `expandedUnitIds` 로컬 펼침과 전 매크로 단위 펼침 시 잔여 엔티티 전면 노출, 펼친 단위 `unit_hull`의 `hoverOnly: !state.showUnitContours`, 유기적 `organic` 다각형 등고선 메타데이터, `witnessNodeIds`/`witnessEdgeIds` 최소 모순 증인 서브그래프, 직선 그라디언트 엣지 `curveOffsetPx = 0`, `flowPacket`, 2.5D, 선택 목록 상태) | `ClaireGraph.ViewModel.computeScene`, `createDefaultState`, `normalizeState`, `resolveLodTier` |
| `src/bible/static/js/graph/layout.js` | Option C 기본 `buildStarHierarchy` + `packStars`(`maxHubs: 32`, `hubShare: 0.6`, `minHubDegree: 3`, `maxDepth: 2`, 타입별 위성 부채꼴, `starOverlap: 0.8`, `HD11` 외곽 링) + 실시간 `_stepStarPhysics`(`orbitSpeed: 0.012`, 호버 수축, 커서 자기장/파동, 드래그 관성, 공간 충돌). `intel.hydratedFromServer`가 참이어도 산재된 서버 좌표를 우회하지 않고 항상 별자리 계층 배치를 생성한 뒤 `computeUnitRectsFromCoords`로 `unitRects`/`unit.cx/cy/rx/ry`를 갱신하며, 메타/윤곽선용 하이브리드 Bubble-Sets/Marching Squares 유기적 등고선 빌더(`buildOrganicHull`), 5-렌즈 전략 + 2.5D 격리 포털 전략, 3단계 360ms 안무기 포함 | `ClaireGraph.Layout.LayoutEngine`, `SpatialGrid`, `buildStarHierarchy`, `packStars`, `isStarRoot`, `starChildCount`, `isStarHub`, `isStarTreeEdge`, `computeAtlasHomeLayout`, `computeUnitRectsFromCoords`, `superellipsePack`, `aabbRelax`, `buildOrganicHull`, `pointInPolygon`, `triangulateEarClip`, `MapLayoutStrategy`, `FocusLayoutStrategy`, `BridgeLayoutStrategy`, `ContradictionLayoutStrategy`, `DiscoveryLayoutStrategy`, `PortalSubgraphStrategy` |
| `src/bible/static/js/graph/renderers.js` | 다중 패스 `Frame` 버퍼(`hulls[]` 포함), 5-파이프라인 WebGPU(기존 WGSL SDF 등고선·해석적 2차 베지어 `sdBezier`·4종 노드 + 유기적 `hullFillPipeline`/`hullStrokePipeline`) 및 100% 패리티 `Canvas2DRenderer`(채움→외곽선 동일 순서) | `Frame`, `CONTOUR_STRIDE = 16`, `EDGE_STRIDE = 20`, `NODE_STRIDE = 12`, `SHAPE_CIRCLE = 0`, `SHAPE_RING = 1`, `SHAPE_SQUARE = 2`, `SHAPE_TENSION_RING = 3`, `computeSeamlessDash`, `GRAPH_WGSL`, `WebGPURenderer`, `Canvas2DRenderer` |
| `src/bible/static/js/graph/overlay.js` | `00d13be9` 단일 줄 충돌 회피 라벨(`10–13.5px`, 최대 `28`자, `3px` 할로, `scale < 0.8` 허브/선택/호버 제한, 4방위 AABB + 노드 원 충돌 검사), 활성 또는 호버된(`hoverUnitId`) 등고선/링 제목(비호버 `hoverOnly` 배지 생략), `_unitBadgeRects` 배지 히트 영역 기록, `unit_supernode` MST 성좌 `previewDots`/`previewEdges`, 2.5D 투시 평면·`z` 배지 | `Overlay`, `Overlay.wrapLabel`, `Overlay.quadBezierPoint`, `Overlay.quadBezierTangent`, `Overlay.resolveLodTier` |
| `src/bible/static/js/graph/engine.js` | 선언적 `SceneSpec` 엔진: 2-캔버스 DOM(`canvas.claire-graph-marks` + `canvas.claire-graph-labels`), `minZoom: 0.02` 및 `effMinZoom = Math.min(minZoom, fitScale)` 전면 맞춤, `starPhysicsActive` 시 `layout.step(dt, pointerIO)` 구동 및 `_endDrag() -> layout.release()`, `flowPacket` 연속 RAF 루프, `labelZoom: 0.8`, `labelMaxChars: 28`, `hoverLabelScale: 1.7`, 월드 공간 `_hullCache` 캐시·2D/2.5D 투영, `_hoverUnitId` 및 공용 `_pushContourToFrame`, `unit_hull` `zoom-in` 커서, 배지 포함 점-다각형 `_hitContour`, 클릭 페이로드 `contourKind`, WebGPU→Canvas2D 폴백 | `Engine`, `DEFAULT_ENGINE_OPTIONS` |
| `src/bible/static/js/graph/workspace_controller.js` | `#entity-workspace` 및 우측 `#entity-dock` 컨트롤러: `그래프`/`경로 비교`/`모순 근거`/`선택 목록` 탭, `별자리 전체`/`단위 요약` 전환(`atlas` 전환 시 `_userCameraOverride = false` + 전체 맞춤), `윤곽선` 토글(`setShowUnitContours`), 상한 없는 무줌 누적 펼침(`expandUnitLocal`, `preserveCamera: true`), 펼친 `unit_hull` 클릭 줌(`focusUnit`) 대 접힌 `unit_supernode` 클릭 펼침 분기, `중심 연결`(`toggleDockFocus`/`focusEntity`), 모순 감사 탭(`GET /api/v1/kbs/{kb}/contradictions`, `openWitnessSubgraph`), 관찰/관계 통합 뷰, API 키 기반 실행 게이트 | `ClaireWorkspaceGraph` |

### 1.2 백엔드 스토어·캐시·API·페이지 조립 [코드]

| 파일 | 역할 | 주요 기호 |
| :--- | :--- | :--- |
| `src/claire/store/graph_cache.py` | 결정론적 그래프 지능 사전 계산(복합 `W(u,v)`·Disparity·가중 Louvain·PageRank·계층화 Brandes·Unit-First Superellipse 좌표) 및 `A4` 준수 3계층 캐시 | `ALGO_VERSION`, `hash32`, `select_brandes_mode`, `compute_composite_weights`, `compute_disparity_alpha`, `compute_graph_intelligence`, `get_kb_graph_intelligence`, `get_theme_graph_intelligence`, `clear_ram_cache`, `wait_for_background_builds` |
| `src/claire/store/vectors.py` | 읽기 전용 저장 임베딩 코사인 이웃 유사도(DB 무쓰기, LLM/임베딩 호출 0, `C2` 명시적 비가용 사유) | `entity_neighbor_similarity` |
| `src/claire/store/db.py` | DB 변경 토큰 및 테마 그래프 콘텐츠 검증 토큰 | `graph_content_token`, `theme_graph_content_token`, `theme_graph_content_token_from_conn` |
| `src/claire/store/queries.py` | `/graph`·`/node`·이웃·경로·서버 검증 `Thought Trail` 종합·경량 엔티티 선택 목록 생성 | `active_relations`, `graph_json`, `node_detail`, `graph_neighbors`, `graph_path`, `synthesis_context`, `synthesize`, `entities_picker_list`, `theme_graph_payload` |
| `src/claire/store/layer_bridges.py` | `layers=1` 교차 레이어 원격 포털 서브그래프 및 테마 포털 서브그래프 | `query_portal_subgraph`, `query_theme_portal_subgraph` |
| `src/claire/api/v1/schemas.py`, `src/claire/api/v1/graph.py`, `src/claire/api/v1/kbs.py`, `src/claire/api/v1/router.py` | 공개 REST v1 그래프·지능·유사도·경량 엔티티 목록 엔드포인트 및 봉인 스키마(`Node`/`Link` 명칭 배제) | `GraphIntelligenceResponse`, `ThoughtUnitSummary`, `EntityIntelligenceItem`, `GraphIntelligenceStats`, `EntitySimilarityResponse`, `EntityPickerItem`, `EntitySummaryListResponse` |
| `src/claire/ontology/tbox.py`, `src/claire/ontology/inference.py`, `src/claire/store/inference.py`, `src/claire/store/temporal.py`, `src/claire/store/graph.py` | 선언적 TBox 계층·공리, 무상태 규칙 엔진(`RULE_SYMMETRY`/`RULE_TRANSITIVE`/`RULE_ACYCLIC`/`RULE_CONTRADICTION`), UTC 시간 구간 정규화 | `TBoxRegistry`, `ContradictionRecord`, `validate_edge_for_commit`, `detect_and_tag_contradictions`, `reconcile_kb`, `normalize_utc_instant`, `GraphStore.add_edge` |
| `src/bible/static/js/app.js`, `src/bible/static/js/local_graph.js`, `src/bible/static/js/icons.js`, `src/claire/api/templates/entity_link.html` | 워크스페이스 셸·문서 리더 연동, 2-링 문서 로컬 SVG 그래프, 16×16 `currentColor` 선 아이콘, 공개 엔티티 링크(`focus` 렌즈) | `window.claireDebug`, `ClaireLocalGraph`, `ClaireIcons` |
| `src/bible/web/pages.py`, `src/claire_bible/web/pages.py` | 순수 HTML·정적 번들 조립 및 요청/로케일 슬롯 주입 | `_GRAPH_ENGINE_FILES`, `_build_standalone_workspace_html`, `WORKSPACE_HTML`, `WORKSPACE_PAGE_HTML`, `render_workspace_page`, `render_workspace_html` |

---

## 2. 데이터 흐름 및 백엔드 계약

1. **[코드] 정본 그래프 페이로드 (`GET /api/v1/kbs/{kb}/graph`, `GET /api/v1/themes/{theme_number}/graph`)**:
   - `src/claire/store/queries.py::graph_json`은 노드(`id`, `label`, `group`, `sources`, `obs`, `degree`, `created_at`)와 엣지(`id`, `from`, `to`, `label`, `arrows`, `dashes`, `provisional`, `origin`, `rule_id`, `inferred`, `valid_from`, `valid_to`, `contradiction_group_id`) 및 `stats.max_degree`를 반환한다.
   - `src/claire/store/queries.py::active_relations`가 `superseded_at IS NULL`, `include_inferred`, `include_hidden`, 반열린 구간 `[valid_from, valid_to)` 기준 `as_of`를 적용하고 `src/claire/store/db.py::_compute_proposition_envelope`로 유효 `origin`·`rule_id`·시간 구간을 계산한다.
   - 테마 그래프(`src/claire/api/v1/kbs.py`)는 `_THEME_GRAPH_BODIES = DbBodyCache()`와 `src/claire/store/db.py::theme_graph_content_token`으로 재검증 캐싱한다.
2. **[코드] 클라이언트 7계층 단방향 흐름**:
   - API 응답 → `ClaireGraph.Model.normalizeGraphPayload` (불변 `GraphModel`) → `ClaireGraph.Intelligence.analyze` (서버 지능 하이드레이션 또는 즉각적 클라이언트 계산) → `ClaireGraph.ViewModel.computeScene` (선언적 `SceneSpec`) → `ClaireGraph.Layout.LayoutEngine` (좌표·안무) → `ClaireGraph.Engine` (`Frame` 구축 → `WebGPURenderer`/`Canvas2DRenderer` + `Overlay`).

### 2.1 선언적 TBox 규칙 추론 · 모순 탐지 · 시간 질의 [코드]

- **불변식 `Invariant T2`·`Invariant T4`**: `src/claire/ontology/inference.py`는 LLM 호출 없이 다른 `claire.*` 모듈을 import하지 않는 순수 규칙 모듈이다(`TBoxValidationError`, `TBoxDomainViolationError`, `TBoxCycleDetectedError`, `TBoxSelfLoopError`, `TBoxDisjointRelationError`, `ContradictionRecord`, `find_cycle_in_adjacency`, `tarjan_sccs`, `deterministic_contradiction_group_id`, `compute_transitive_decay`). SQLite 실행 계층인 `src/claire/store/inference.py`(`find_acyclic_path`, `check_acyclic`, `validate_edge_for_commit`, `materialize_symmetry_for_edge`, `migrate_legacy_relations`, `detect_and_tag_contradictions`, `reconcile_kb`, `reconcile_all_kbs`)는 모든 규칙을 단일 `kb_id` 파티션 안에서만 실행한다. **[결정]** 기반 세계관 교차 KB 상속은 보류 상태다.
  - **4종 결정론적 규칙 및 레거시 변환**:
  1. `RULE_SYMMETRY`: `symmetric`과 `materialize_symmetry`가 모두 참인 관계(`integrates_with`, `alternative_to`, `competes_with`)의 역방향 명제를 `origin = "rule_inferred"`, `rule_id = "RULE_SYMMETRY"`로 구체화한다(`related_to`는 읽기 시점 확장). 비임시(`not provisional`) 명제에서 역방향 `(target_type, source_type)`이 `validate_relation`을 통과하지 못하면 구체화하지 않는다.
  2. `RULE_TRANSITIVE`: `transitive=True`인 관계(`part_of`, `derived_from`)의 비-`RULE_TRANSITIVE_*` 기반 간선에 대해 유한 홉(`max_hops` 2~3, 기본 2) 추론(`RULE_TRANSITIVE_2HOP`, `RULE_TRANSITIVE_3HOP`)과 `0.85` 감쇠(`compute_transitive_decay`), 반열린 시간 구간 교집합을 계산한다. 스키마 검증(`validate_relation`)을 통과하지 못하는 비임시 기반 간선과 후보 간선은 제외하고, 동일 `(subject, object)`와 겹치는 시간 구간·유효 세계관에 서로 배타적인(`disjoint_with`) 활성 `asserted`·`cross_linked` 명제가 있으면 파생 간선을 만들지 않는다. `dry_run=False`에서는 더 이상 유효한 도출 집합에 없는 기존 활성 `RULE_TRANSITIVE_*` 명제를 `superseded_at`으로 대체하고(다른 활성 명제가 없으면 `relations` 행도 대체), `dry_run=True`에서는 `exclude_prop_ids`로 해당 행을 모순 재계산 미리보기에서 제외한다.
  3. `RULE_ACYCLIC`: `acyclic=True` 관계(`part_of`, `improves`, `derived_from`, `implements`, `authored_by`)의 `subPropertyOf` 가족 전체에서 역도달 경로를 검사해 `422 tbox_cycle_detected`로 차단한다(`uses`와 `cites`는 `acyclic=False`이며, `implements`는 `uses`에서 분리된 독립 비순환 가족이다). `validate_edge_for_commit`은 동일 페이로드(`extra_edges`) 안에서 같은 `(source_id, target_id)`와 겹치는 시간 구간에 `disjoint_with` 충돌이 있으면 `TBoxDisjointRelationError`(`422 tbox_disjoint_relation`)로 거부한다. 교차 문서 간 충돌은 기존 `A1` 정책에 따라 계속 `detect_and_tag_contradictions`에서 탐지한다.
  4. `RULE_CONTRADICTION`: Schema v96 기준 진짜 논리 모순(`category="conflict"`: `asymmetric_reciprocal`, `disjoint_relation`, `exclusive_temporal`, BFS 최단 복귀 경로 `<= 8`간선으로 중복 회전을 제거한 최소 증인 `acyclic_cycle`)과 타입 규칙 불일치(`category="schema_mismatch"`: `(predicate, source_type, target_type, reason_code)` 패턴별로 집계하고 `resolution_hint`를 붙인 `disjoint_domain_range`)를 분리해 `contradiction_groups` / `contradiction_group_members`에 영속화한다. 파생 `RULE_TRANSITIVE_*` 단축 간선은 사이클/역방향 검사에서 제외하며, `propositions.contradiction_group_id`는 하위 호환을 위해 `conflict`를 우선 유지한다.
  5. `migrate_legacy_relations` (`--migrate-legacy` / `migrate_legacy: true`): `reconcile_kb` 및 `reconcile_all_kbs`에서 명시적으로 활성화하면 활성 비임시 `part_of` 명제(`origin IN ('asserted', 'cross_linked')`, 주체 `Person` 하위 클래스, 객체 `Org` 하위 클래스)를 `member_of` 명제로 변환하고, `proposition_evidence`를 복사한 뒤 원본을 `superseded_at`으로 대체하고 `relations`를 동기화하며(`legacy_migrated` 보고), 주체가 `Person` 하위 클래스인 활성 `RULE_TRANSITIVE_*` `part_of` 명제도 대체한다. `dry_run=True`에서는 DB를 바꾸지 않고 변환 후 예상 대칭·추이·모순 수치를 계산한다.
- **질의 및 UI 노출**: `GET /api/v1/kbs/{kb}/contradictions`(`src/claire/store/queries.py::list_contradiction_groups`, `ContradictionListResponse`)가 증인 노드/간선과 출처 인용을 반환하고, `node_detail` 및 `EntityDetailResponse`는 `consolidated_observations`(정확 정규화 + 토큰 Jaccard/3-gram `>= 0.60`), `consolidated_relations`, `contradiction_summary`, `contradictions`를 제공한다. 엔티티 작업공간의 모순 감사 탭(`모순 · 오류 점검`)과 `/admin/graph` 콘솔은 원문을 삭제하지 않고(`PRINCIPLES.md` A1) 활성 그룹을 읽기 전용으로 표시한다.

### 2.2 2.5D 고도 레이어 및 교차 레이어 포털 시각화 (`CB9`, `CB10`) [코드]

- **포털 서브그래프 질의 (`src/claire/store/layer_bridges.py::query_portal_subgraph`, `src/claire/store/layer_bridges.py::query_theme_portal_subgraph`)**: `GET /api/v1/kbs/{kb}/graph` 또는 테마 그래프에 `layers=1`을 전달하면 `max_remote_layers`(`1..5`, 기본 `3`), `max_remote_nodes`(`1..100`, 기본 `48`), `MAX_PORTAL_SATELLITES_PER_ANCHOR = 6`으로 제한된 `layers`와 `bridges`를 추가한다. 창작 원격 레이어는 음수 `z`(`-1, -2, ...`), 현실·개인 원격 레이어는 양수 `z`(`+1, +2, ...`)를 받는다([`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md)). `layers=0`(기본)은 평면 페이로드를 유지한다.
- **격리 포털 배치 (`src/bible/static/js/graph/layout.js`, `PortalSubgraphStrategy`)**: 원격 `layerZ != 0` 노드는 주 평면 `z = 0` 단위 배치에 들어가지 않는다. 각 브리지 앵커는 주 평면 대응점 `(x, y)` 위에 정렬되며 최대 `6`개 1-hop 레이어 내부 위성이 반경 `46px` 결정론적 링으로 펼쳐진다.
- **2.5D 투영 및 5단계 Painter 패스 (`src/bible/static/js/graph/engine.js`, `src/bible/static/js/graph/renderers.js`)**: `elevationMode`는 기본 `false`다. 토글 시 `tilt`를 `0.0`↔`0.58 rad`로 보간한다(`prefers-reduced-motion: reduce`는 즉시 전환). 비-`map` 렌즈(`focus`, `bridge`, `contradiction`, `discovery`)로 전환하면 2.5D 평면을 자동 평탄화하고 `map` 복귀 시 복원한다. `_project(wx, wy, wz)`가 투시 단축 화면 좌표를 계산하고 `DOMtoCanvas`가 `z = 0` 평면으로 역변환하며, 히트 테스트는 `z == 0`을 `z != 0`보다 먼저 판정한다.

### 2.3 서버 그래프 지능 사전 계산 및 3계층 증분 캐시 (`src/claire/store/graph_cache.py`) [코드]

- **엔드포인트**:
  - `GET`/`HEAD /api/v1/kbs/{kb}/graph/intelligence` (`src/claire/api/v1/graph.py`)
  - `GET`/`HEAD /api/v1/themes/{theme_number}/graph/intelligence` (`src/claire/api/v1/kbs.py`)
  - 응답 스키마: `src/claire/api/v1/schemas.py::GraphIntelligenceResponse`(`status: "ready" | "building"`, `retry_after_ms`, `algo_version`, `content_token`, `brandes_mode`, `units: list[ThoughtUnitSummary]`, `entity_metrics: dict[str, EntityIntelligenceItem]`, `stats: GraphIntelligenceStats`).
- **순수 Python 3.15 알고리즘 (`ALGO_VERSION = "gt-v2"`, 스키마 변경 0)**:
  - 복합 결합 가중치 `W(u,v)`(`src/claire/store/graph_cache.py::compute_composite_weights`) 및 Disparity 백본 `α`(`src/claire/store/graph_cache.py::compute_disparity_alpha`).
  - 단언 가중치 전용 결정론적 가중 Louvain + `size > 40` 단위 1회 하위 분할 + PageRank(60라운드) + 참여 계수 `P_i`.
  - **자율 계층화 Brandes 매개 중심성 (`src/claire/store/graph_cache.py::select_brandes_mode`)**: `hash32(entity_id, 0x9E3779B9)` 및 상위 차수 허브 계층화 기반.
    - 활성 노드 `<= 256`: `exact` (정확 Brandes).
    - `257..2,500`: `stratified_k256` (상위 64 허브 + 192 해시 정렬 피벗).
    - `> 2,500`: `stratified_k128` (상위 32 허브 + 96 해시 정렬 피벗).
  - Unit-First Meta Layout + Intra-Unit Superellipse(`p = 2/3` + AABB `relax`, 등고선 겹침 `0.0%`) + `HD11` 외곽 궤도 분류(`orbit: "unit" | "pair" | "isolated"`).
- **3계층 `A4` 준수 격리 캐시 (`src/claire/store/graph_cache.py::get_kb_graph_intelligence`, `src/claire/store/graph_cache.py::get_theme_graph_intelligence`)**:
  - 캐시 키는 `kb_id`(또는 `theme_id`·멤버 KB 집합) + 필터 인자(`include_inferred`, `include_hidden`, `as_of`, `max_nodes` 등) + `ALGO_VERSION`으로 완전 격리한다.
  - **Tier 1 (RAM)**: `DbBodyCache`(`max_bytes = 48 MiB`), `db_change_token` + `graph_content_token`/`theme_graph_content_token`으로 재검증.
  - **Tier 2 (Disk, `A4` 준수)**: 정본 SQLite DB에 테이블을 추가하지 않고 `{data_dir}/cache/graph_intel/{sha256(key)[:24]}.json.zst`에 표준 라이브러리 `compression.zstd`(레벨 3) + POSIX 원자적 `tmp -> os.replace`로 저장한다. 쓰기 시 `DISK_CACHE_MAX_FILES = 256` 또는 `DISK_CACHE_MAX_BYTES = 64 MiB` 초과분을 오래된 파일부터 정리한다.
  - **Tier 3 (단일 비행 빌드)**: 키별 락으로 중복 빌드를 방지한다. `N <= 4,000`(`SYNC_BUILD_NODE_LIMIT`)은 동기 계산 후 즉시 `status: "ready"`를 반환하고, `N > 4,000`은 단일 워커 백그라운드 스레드풀에서 비동기 계산하면서 명시적 `status: "building", retry_after_ms: 500`을 반환한다(`C2`). 클라이언트는 대기 중 즉시 로컬 Louvain으로 화면을 띄우고 완료 시 하이드레이션한다.

### 2.4 읽기 전용 저장 임베딩 코사인 유사도 (`src/claire/store/vectors.py::entity_neighbor_similarity`) [코드]

- **엔드포인트**: `GET`/`HEAD /api/v1/kbs/{kb}/entities/{entity_id}/similarity` (`limit` `1..300` 기본 `120`, `include_inferred`, `as_of`), 응답 스키마 `src/claire/api/v1/schemas.py::EntitySimilarityResponse`.
- **불변식**: `readonly=True` 연결만 사용하며 **LLM/임베딩 호출 0, DB 쓰기 0, `similar_to` 엣지 영속화 0**이다.
- **격리 및 `C2` 명시적 비가용 사유**: `kb_id`, `read_kb_embedding_spaces`, `read_embed_pin`, `is_kb_active_space_eos`, `looks_like_hash_fallback`, `active_relations` 가시성을 준수한다. 벡터가 없거나 공간이 EOS 만료되었거나 해시 폴백 벡터이거나 이웃이 부족하면 무음 폴백 없이 `available: false`와 `reason` (`"no_embeddings" | "space_eos_retired" | "insufficient_neighbors" | "hash_fallback_vectors"`)을 반환한다.
- **성능 경로**: 선택적 `numpy`가 있으면 BLAS 행렬곱 고속 경로(`limit <= 300`), 없으면 순수 Python `array('f') + math.sumprod`로 상한을 `120`으로 제한하고 `truncated: true`를 명시한다. 응답은 정규화된 이웃 ID와 밀리 단위 정수 코사인(`target_sims_milli`, 상삼각 압축 `pair_sims_milli`)을 돌려준다.

### 2.5 순서 있는 사고 사슬(`Thought Trail`) 종합 및 `?trail=` 공유 [코드]

- **서버 검증 종합 (`src/claire/store/queries.py::synthesis_context`, `src/claire/store/queries.py::synthesize`, `src/claire/api/server.py`)**:
  - `POST /synthesize`는 기존 `node_ids` 호환을 유지하면서 구조화된 `trail: [{id, via_edge_id?, via_predicate?}]`(최대 32스텝, 순서 보존 중복 제거, 잘못된 입력은 `400 invalid_trail`)를 받고 응답에 `trail_ids`를 포함한다(백엔드 함수 `synthesis_context`와 파라미터 `trail_steps`는 하위 호환을 위해 유지하며, 클라이언트는 `#dock-pane-selection`의 `addToSelection()`과 `#reportbtn`의 `generateReportFromSelection()`으로 호출한다).
  - **클라이언트 술어 비신뢰 (`C1`/`A2`)**: `synthesis_context`는 클라이언트가 보낸 `via_predicate` 문자열을 그대로 신뢰하지 않고, `active_relations(conn, kb_id=..., include_hidden=...)`로 연속 `(step[i-1].id, step[i].id)` 엣지를 서버에서 직접 검증해 `[inferred]`/`[conflict]`/`[fiction]`을 표기하거나 미연결 시 `"직접 연결 없음 (사용자 선택)"`을 명시한다.
  - 개별 엔티티 블록 앞에 `== 사고 사슬 (Thought Trail)` 순서 체인과 `== 사슬 공유 출처 (Shared Trail Sources)`(사슬 내 2개 이상 엔티티가 공유하는 비숨김 문서)를 선행 구성한다.
- **읽기 범위 `?trail=` URL 공유 (`B1`/`B3`)**:
  - 형식: `?trail=id1,id2,...` (선택적 `&lens=map|focus|bridge|contradiction|discovery`, `&anchor=<id>`, `&pair=<idA>,<idB>`). 최대 **20**개 ID, 최대 **512 bytes**, ID 정규식 `^[A-Za-z0-9_:-]{1,64}$`. 술어는 URL에 넣지 않고 인가된 `GraphModel`에서 재유도한다.
  - 기존 읽기 인가 경로(`/@{u}/entities`, `/kb/{n}/entities`, `/themes/{n}/entities`; 구 HTML `/graph`는 퇴역·404, `GET /{ns}/graph`는 JSON 데이터 전용)의 순수 클라이언트 탐색 상태이며, 권한 승격·자동 `POST /synthesize`·DB 변경이 없다. 누락·숨김·타 KB ID는 존재 여부를 드러내지 않는 일반 안내와 함께 생략한다(존재 오라클 금지). 공유 토큰 경로(`/entity/{token}`, `/silvercord/{token}/graph`)는 `?trail=` 확장을 무시한다.

### 2.6 경량 엔티티 선택 목록 API [코드]

- `GET`/`HEAD /api/v1/kbs/{kb}/entities` (`src/claire/store/queries.py::entities_picker_list`, `src/claire/api/v1/schemas.py::EntitySummaryListResponse`)가 커서 페이지네이션과 검색(`q`, `entity_type`, `limit <= 200`)으로 경량 엔티티 목록을 제공해 콘솔 드롭다운이 전체 그래프 페이로드를 내려받지 않게 한다.

---

## 3. 5-렌즈 아키텍처 및 선언적 `SceneSpec` 파이프라인 [코드]

### 3.1 5개 렌즈 (`LENSES`)와 표면·위상 진입 정책

`ClaireGraph.Intelligence.resolveInitialViewPolicy`가 표면(`personal`, `shared`, `theme`, `entity_link`, `deeplink`, `minimap`)과 위상 체제에 따라 초기 렌즈와 필터를 결정한다.

| 렌즈 | 목적 | 기본 진입 조건 및 특징 |
| :--- | :--- | :--- |
| **`map`** | 사고 단위 지도 + 점진적 사고 사슬 | 개인·공유·테마 KB·홈 미니맵·저차수 딥링크 기본. Unit-First 단위 등고선, 복합 `W(u,v)` + Disparity/분위수 백본(`all`/`balanced`/`core`), 교차 단위 브리지 곡선 아크, 2.5D 포털 오버레이 지원. |
| **`focus`** | 초점 동심원 에고 렌즈 | 고차수 딥링크, 공개 `entity_link.html`, 단일 성단 지배 그래프(`maxDeg / N > 0.6`). Ring 1(하드 캡 Top-K 6–8 눈높이 술어), Ring 2(단위 확장·타 단위 브리지, 상한 18), Ring 3(2-hop 후보, 상한 12)을 Superellipse + AABB `relax`로 겹침 없이 투영하고 극좌표 호 회피 피벗과 빵부스러기를 제공한다. |
| **`bridge`** | 이중 초점 다중 경로 비교 보드 | 명시적 두 개념/단위 `A↔B` 비교(`pair`). 좌(A 위성) ↔ 중(허브 페널티 적용 다양화 상위 3개 경로, `maxHops <= 4`) ↔ 우(B 위성) 3단 배치. 경로 부재 시 단절 사유와 공유 문서·경계 브리지 탈출구를 명시한다. |
| **`contradiction`** | 모순/긴장 대조 렌즈 | `contradiction_group_id` 충돌 그룹 전용 정렬. 추가 색상 없이(`HD12`) `SHAPE_TENSION_RING = 3`(내부 실선 + 외부 점선 이중 고리)과 우측 패널 모순 근거 카드로 충돌 명제를 대조한다. |
| **`discovery`** | 발견(2-Hop 공백) 렌즈 | Adamic-Adar + `sharedDocs` + 선택적 읽기 전용 코사인 보너스로 직접 엣지가 없는 고신뢰 2-hop 후보를 매개자 랜드마크와 점선(`[6, 4]`, `A2`)으로 제시한다. |

- **위상 가드레일**: `N == 0`은 렌즈/등고선 비활성, `N < 30` 또는 단위 `< 2`는 필터 미적용 전체 노출, 딥링크 대상 엔티티는 초기 필터 숨김에서 무조건 면제한다.

### 3.1.1 적응형 2단계 사고 단위 메타-그래프 (`GT-D9`, `mapViewMode`)

`lens === 'map'`에서 초기 과밀을 줄이기 위해 `ClaireGraph.Intelligence.resolveInitialViewPolicy`가 `mapViewMode` (`'meta' | 'atlas'`)를 결정한다.

- **진입 조건**: `lens === 'map'`, 매크로 단위 `>= 3`, 단일 엔티티 딥링크(`entityId`)가 없고 `N >= 180`(데스크톱) 또는 `(isMobile && N >= 60)` 또는 `(surface === 'theme' && N >= 60)`일 때 `'meta'`로 시작한다(그 외는 `'atlas'`). 명시적 `mapViewMode` 옵션이 우선한다.
- **메타 브리지 집계 (`unitMetaBridges`)**: `ClaireGraph.Intelligence.computeUnitMetaBridges`가 매크로 단위 쌍 사이의 교차 엣지를 가중치 순으로 묶어 상위 12개의 가상 곡선 브리지(`id: 'umeta:uA:uB'`, `isUnitMetaBridge`, `metaBridge`)를 생성한다.
- **단위 슈퍼노드 & 제자리 로컬 펼침 (`expandedUnitIds`)**:
  - `src/bible/static/js/graph/viewmodel.js`는 검색·활성 문서·관계 필터가 없고 매크로 단위가 존재할 때 `'meta'` 모드로 투영한다.
  - 접힌 단위는 원형 `unit_supernode` 등고선(이중 반투명 외곽 고리, `overlay.js`의 `K = clamp(round(3 + sqrt(N)), 4, 9)`개 `previewDots` 및 Prim MST 성좌 연결선 `previewEdges`, 하단 중앙 배지 알약 `maxBadgeW = max(180, halfW * 2.8)`)과 단위 중심 좌표로 스냅된 대표 앵커(`params.collapsedAnchorPos`, `isSupernodeAnchor`, `supernodeUnitId`) 1개만 표시한다.
  - `expandedUnitIds`는 **상한 없이 누적**된다. 클릭한 단위는 이전에 펼친 단위를 접지 않고 그 자리에서 내부 멤버와 엣지를 추가 공개한다. **모든 매크로 단위**(`macroUnitsList.length > 0 && effectiveExpanded.size >= macroUnitsList.length`)가 펼쳐지면 매크로 외곽/잔여 엔티티(`pair`/`isolated` 및 소형 단위)와 그 연결선까지 모두 공개해 `collapsedRemainderCount = 0`이 된다.
  - 단일 클릭으로 접힌 `unit_supernode`를 펼칠 때(`expandUnitLocal`)는 `st.fitExpandedUnitId = null`과 `preserveCamera: true, animate: true`를 사용해 **카메라 배율과 위치를 움직이지 않는다**.
  - 펼쳐진 모든 단위는 `isMetaMode`에서 항상 `unit_hull` 등고선 스펙(`hoverOnly: !state.showUnitContours`)을 내보낸다. `윤곽선` 토글이 꺼져 있으면(`hoverOnly: true`) 평상시에는 그리지 않고, `_hoverUnitId`가 해당 단위를 가리킬 때(윤곽선 영역 또는 보이는 소속 노드 호버)만 부드러운 유기적 외곽선과 테두리 배지를 드러낸다(`_pushContourToFrame`, WebGPU/Canvas2D 패리티).
  - 사고 사슬(`trail`), 딥링크 대상, 비앵커 선택 노드, 2.5D 브리지 로컬 엔드포인트가 속한 단위는 자동으로 펼친다.
  - `panelData.metaSummary`는 현재 `mapViewMode`, `expandedUnitIds`, 접힌 소형/고립 엔티티 수(`collapsedRemainderCount`), 표시 중인 `umeta:` 브리지 수를 반환한다.
- **상호작용 및 UI (`#dock-mapmodebar`)**:
  - 우측 `#entity-dock` 안의 `#dock-mapmodebar`는 `별자리 전체`(`atlas`) ↔ `단위 요약`(`meta`) 전환과 `윤곽선` 토글(`#dock-contours-switch`)을 제공한다. `별자리 전체`로 전환하면 `_userCameraOverride = false`로 초기화하고 보이는 노드의 100%가 뷰포트 안에 들어오도록 맞춘다(`allowMacroInitialFit = false`).
  - `engine.js`는 원형 `unit_supernode` 투영·외곽 글로우·원형 및 배지 영역(`_unitBadgeRects`) 포함 `_hitContour`·`dblclick`(`nodeDblClick`, `unitDblClick`) 이벤트·클릭 페이로드 `contourKind`를 제공한다. 노드/엣지 히트 테스트가 항상 등고선 히트 테스트보다 우선한다. 빈 `unit_hull` 영역 위에서는 커서를 `zoom-in`으로 바꾼다.
  - `workspace_controller.js`는 `unitClick`에서 접힌 `unit_supernode`를 `expandUnitLocal(uid)`(무줌 누적 펼침)로, 펼쳐진 `unit_hull` 윤곽선(또는 테두리 배지) 클릭을 `focusUnit(uid)`(해당 단위로 카메라 줌 맞춤)로 분기한다.

### 3.2 `ViewModel.computeScene` → `SceneSpec` 계약 (`src/bible/static/js/graph/viewmodel.js`)

`computeScene(model, intel, state, themeTokens)`는 DOM을 건드리지 않고 다음 구조의 선언적 `SceneSpec`을 반환한다.

- `version`, `lens`, `lodTier`, `elevationMode`, `transition`
- `nodes[]`: 화면 상태(가시성, 크기, 도형 `SHAPE_*`, 테두리/고리 파라미터, 투명도, 트레일 순서, 모순 여부)
- `edges[]`: 곡률 제어점 힌트, 굵기, 실선/점선(`[6, 4]` for `inferred`/`provisional`/2-hop), 양끝 색 그라디언트, 방향 화살촉·술어 표시 플래그
- `contours[]`: 단위 등고선(`map`), 동심원 링 가이드(`focus`), 3단 구역(`bridge`), 모순/발견 그룹 구획, `search_backdrop` 검색 강조 배경
- `badges[]`, `planes25D[]`, `layoutSpec`, `panelData`(3단 우측 패널: 같은 단위 핵심 · 타 단위 브리지 · 2-hop 후보 + 모순 배지 + 막다른 클릭 제로 탈출구), `cameraHint`, `stats`.

---

## 4. 레이아웃과 3단계 모션 안무 (`src/bible/static/js/graph/layout.js`) [코드]

### 4.1 Unit-First Meta Layout + Intra-Unit Superellipse (`p=2/3` + AABB `relax`)

- **정본 좌표 동결 (`P7`) 및 Option C 별자리 우선 배치**: `computeAtlasHomeLayout`은 서버 `GraphIntelligenceResponse`가 하이드레이션되어도(`hydratedFromServer === true`) 산재된 `serverLayoutCoords`로 조기 반환하지 않고 항상 `buildStarHierarchy` + `packStars` + `HD11` 외곽 궤도(`orbit = "pair" | "isolated"`) + 제한된 웜업을 실행한다. 서버가 계산한 `intel.units`, `pagerankRank`, `betweennessRank`, `crossUnitEdges`, `twoHopCandidates`는 그대로 유지하며, 웜업 후 `computeUnitRectsFromCoords`로 `unitRects`와 `unit.cx/cy/rx/ry`를 별자리 좌표에서 갱신한다. 필터 프리셋(`all`/`balanced`/`core`)이나 `#degctl`을 바꿔도 `(homeX, homeY)`는 동결되어 공간 기억이 흔들리지 않는다.
- **단위 우선 배치**:
  1. 단언 가중치 전용 Louvain 단위(크기 `> 40`은 1회 하위 분할) 각각에 대해 `superellipsePack`(`p = 2/3`) + `aabbRelax`로 내부 노드를 겹침 없이 배치하고 단위 반경 `(rx, ry)`를 산출한다.
  2. 단위 메타 박스를 적응형 나선 스텝 + 공간 해시 격자(`SpatialGrid`) AABB 충돌 검사로 배치해 모든 단위 간 **등고선 겹침률 0.0%**를 보장한다.
  3. **바깥 궤도 (`HD11`)**: 2노드 쌍(`orbit = "pair"`)과 고립 노드(`orbit = "isolated"`)는 단위 등고선으로 묶지 않고 주 경계 상자 바깥 타원 띠에 결정론적으로 배치한다.

### 4.2 렌즈 투영과 3단계 360ms 안무

- 정본 지도 좌표 `(homeX, homeY)`와 렌즈 투영 좌표 `(projX, projY)`를 분리 유지한다.
- 5개 전략(`MapLayoutStrategy`, `FocusLayoutStrategy`, `BridgeLayoutStrategy`, `ContradictionLayoutStrategy`, `DiscoveryLayoutStrategy`) + `PortalSubgraphStrategy`가 대상 좌표를 계산한다.
- **3단계 전환 안무(360ms, 오버슈트 없음)**: (1) 맥락 후퇴·기존 라벨 페이드아웃 → (2) `easeChoreo` (`cubic-bezier(0.22, 1, 0.36, 1)`) 공간 활공(`focus` 피벗 시 중심 통과를 피하는 극좌표 호 편향 적용) → (3) 등고선·링 가이드·신규 라벨 등장.
- **`prefers-reduced-motion: reduce`**: `0ms` 즉시 좌표 스냅, 상시 흐름 패킷·미세 모션 정지.

---

## 5. 렌더링과 오버레이 (`renderers.js`, `overlay.js`) [코드]

### 5.1 다중 패스 `Frame` 버퍼 스트라이드 (`src/bible/static/js/graph/renderers.js`)

두 렌더러(`WebGPURenderer`, `Canvas2DRenderer`)는 동일한 CSS px·직선(straight) 알파 `Float32Array` 버퍼와 Painter 패스 구간(`beginPass`/`endPass` → `{contourStart/Count, edgeStart/Count, nodeStart/Count}`)을 그린다.

| 버퍼 | 상수 | 레이아웃 (float32 단위) |
| :--- | :--- | :--- |
| **등고선 (`contours`)** | `CONTOUR_STRIDE = 16` (64B) | `bounds(cx, cy, halfW, halfH)`, `params(cornerR, strokeWidth, dashPeriod, angleRad)`, `fillRGBA(4)`, `strokeRGBA(4)` |
| **엣지 (`edges`)** | `EDGE_STRIDE = 20` (80B) | `ends(x0, y0, x1, y1)`, `ctrl(cx, cy, flags, 0)`, `style(width, dashOn, dashGap, 0)`, `c0RGBA(4)`, `c1RGBA(4)` |
| **노드 (`nodes`)** | `NODE_STRIDE = 12` (48B) | `geometry(x, y, radius, shape)`, `colourRGBA(4)`, `extra(ringWidth, gapPx, dashPeriod, 0)` |

- **노드 도형 상수**: `SHAPE_CIRCLE = 0`, `SHAPE_RING = 1`(속이 빈 고리·선택적 외곽 점선), `SHAPE_SQUARE = 2`(단위 허브), `SHAPE_TENSION_RING = 3`(내부 실선 고리 + 외부 점선 고리 이중 동심원 — 추가 색상 없이 모순 표출).

### 5.2 5-파이프라인 WebGPU WGSL + 100% Canvas2D 패리티

- **`WebGPURenderer` (`GRAPH_WGSL`)**: 단일 렌더 패스 안에서 5개 파이프라인을 Painter 패스 순서(`contours` → `hulls` 채움·외곽선 → `edges` → `nodes`)대로 실행한다.
  1. `contourVertex`/`contourFragment`: 둥근 사각형/타원 SDF 등고선(`ring_guide`, `focus_backdrop`, `bridge_column`, `unit_supernode`) 채움·외곽선·선택적 점선.
  2. `edgeVertex`/`edgeFragment`: 직선 및 해석적 2차 베지어 거리장 `sdBezier` + 3-점 Gauss-Legendre 호길이 적분 `bezierArcLength` 기반 균일 점선(`[6, 4]`) 및 양끝 색 그라디언트.
  3. `nodeVertex`/`nodeFragment`: 4종 도형 SDF(`SHAPE_TENSION_RING` 포함).
  4. `hullFillVertex`/`hullFillFragment`: 유기적 다각형 등고선(`unit_hull`, `tension_cluster`, `search_backdrop`, `discovery_triad`) 귀 자르기(`triangulateEarClip`) 삼각화 채움(내부 중복 채움 0).
  5. `hullStrokeVertex`/`hullStrokeFragment`: 닫힌 다각형 AA 스트로크 리본(정점 `0`의 누적 호길이 `P` 복제, miter 클램프 `2.2` 및 `dot < 0.7` 베벨 코너, `computeSeamlessDash`로 닫힌 루프 이음새 없는 점선).
  - 화면 미분(`dpdx`/`dpdy`) 대신 유클리드 `px = 1 / dpr` 안티앨리어싱을 사용하며 `alphaMode: 'premultiplied'`로 합성한다.
- **`Canvas2DRenderer`**: `alpha: true` 컨텍스트에서 동일한 `Frame` 패스를 `roundRect`/`arc` 등고선, `_drawHulls` 닫힌 폴리라인 채움·`lineJoin='round'` 외곽선(`effDash` 적용), `quadraticCurveTo` 곡선, `setLineDash([dashOn, dashGap])`, 선형 그라디언트, 4종 노드 도형(이중 동심 `SHAPE_TENSION_RING` 포함)으로 동일하게 그린다.
- **백엔드 선택 및 폴백 (`src/bible/static/js/graph/engine.js`)**: URL `?graphBackend=canvas2d|webgpu` → `localStorage.claireGraphBackend` → `renderer.backend` (`auto`). `auto`는 WebGPU를 2.5초 제한으로 시도하고 실패 또는 장치 손실 시 새 캔버스를 만들어 `Canvas2DRenderer`로 자동 전환한다. 현재 상태는 `engine.rendererInfo` / `window.claireDebug.graphRenderer`로 확인한다.

### 5.2.1 하이브리드 유기적 등고선 알고리즘 (`buildOrganicHull`, 월드 공간 캐시)

강직한 AABB 둥근 사각형을 대체하기 위해 `src/bible/static/js/graph/layout.js::buildOrganicHull`이 `unit_hull`, `tension_cluster`, `search_backdrop`, `discovery_triad`의 외곽을 동결 월드 좌표(`homeX`/`homeY`)에서 생성한다(`HD12` 중립 잉크, `A2` 실선/점선 유지, `P7` 공간 안정성).

- **퇴화 케이스**: 1개 노드는 24정점 원(`circle`), 2개 또는 공선 3개 노드는 장애물이 침범하지 않으면 허리가 잘록한 유기적 캡슐(`capsule`, 28–32정점)을 만든다.
- **Bubble-Sets 등치선 (`n >= 3` 비공선)**: Prim MST 가상 엣지 백본(실제 내부 엣지 가중치 `0.55×`, 장애물 우회) + 컴팩트 서포트 양의 전위장 + 멤버 보호가 적용된 인접 비멤버 음의 반발장(`<= 64×64` 격자) → 점근 판별자(Asymptotic Decider) 적용 Marching Squares → 다중 성분 가드(반발 완화 재시도 → 최단 정점 브리지 → 볼록 껍질 폴백) → 닫힌 루프 RDP 단순화 + 2회 Chaikin 모서리 절단 → CCW 정규화·멤버 포함 검증 → 귀 자르기(`triangulateEarClip`) 삼각화 및 상단 능선 배지 좌표(`crestX`, `crestY`, `crestCandidates`) 사전 계산.
- **월드 공간 캐시 (`engine.js::_hullCache`)**: `(contour.id, _layoutVersion, membersHash, padWorld)`로 캐싱해 팬·줌 시 O(1) 투영만 수행한다(2D 및 2.5D `_project` 패리티).

### 5.3 2D 오버레이 (`src/bible/static/js/graph/overlay.js`)

`canvas.claire-graph-labels` 위에서 다음을 그린다.

- 2.5D 반투명 투시 평면 프레임 및 `z` 레이어 배지.
- 유기적 상단 능선(`crestX`, `crestY` 및 충돌 회피 후보 `crestCandidates`) 단위 등고선 제목(`contourId` 중복 제거), `focus` 링 헤더, `bridge` 3단 헤더, `contradiction`/`discovery` 헤더, `unit_supernode` MST 성좌 미리보기(`previewDots` + `previewEdges`).
- 곡선 접선(`quadBezierTangent`) 방향 화살촉 및 곡선 중점 `B(0.5)` 술어 라벨.
- 적응형 다중 줄 줄바꿈(`Overlay.wrapLabel`, 단어·구분자·CJK 줄바꿈 + 말줄임) + 4단 박스 후보 × 10슬롯 오프셋 그리드 AABB 충돌 회피(`_avoidRects` 및 노드 원 회피).
- **3단계 천문 LOD (`Overlay.resolveLodTier`)**: `allsky` (`scale < 0.35`, 단위 제목·핵심 허브) → `constellation` (`0.35 <= scale < 0.90`, 허브·브리지 라벨) → `starsystem` (`scale >= 0.90`, 전체 라벨·강결합 술어).
- **모션 적응 LOD**: 팬/줌/안무 중 `lite` 모드로 전환해 프레임 시간을 방어하고, `120ms` 정지 후 `full` 모드로 자동 복귀한다.
- 순서 있는 `Thought Trail` 스텝 번호 필(`1`, `2`, ...).

---

## 6. 프레임 루프 · 상호작용 · 카메라 (`src/bible/static/js/graph/engine.js`) [코드]

### 6.1 2-캔버스 DOM 및 루프

- `ClaireGraph.Engine`은 컨테이너에 `canvas.claire-graph-marks`(WebGPU/Canvas2D)와 `canvas.claire-graph-labels`(2D `Overlay`) 정확히 2개 캔버스를 마운트한다.
- 루프 순서: DPR 측정 → 안무/카메라/2.5D `tilt` 보간 → `Frame` 다중 패스 채우기(2.5D 활성 시 5단계 Painter 패스) → `renderer.draw(frame)` → `overlay.draw(...)` → 정지 커서 호버 재판정.
- **전력·유휴 절감**: 상호작용이 없고 안정화된 유휴 상태에서는 30fps로 감속하고, 탭이 숨겨지거나 컨테이너 크기가 0이면 루프를 정지한다.

### 6.2 히트 테스트 · 입력 · 카메라

- **히트 테스트**: `z == 0` 노드를 `z != 0` 원격 노드보다 우선 판정하며, **노드 및 엣지 히트 테스트가 항상 등고선 히트 테스트보다 엄격히 우선**한다. 곡선 2차 베지어 엣지 거리 판정과 배지 사각형(`_unitBadgeRects`) + AABB 조기 기각 + Ray-Casting 점-다각형(`pointInPolygon`) `_hitContour`를 지원한다. `unit_supernode` 위에서는 `pointer`, 펼쳐진 `unit_hull`의 빈 윤곽선 영역 위에서는 `zoom-in` 커서를 표시한다.
- **카메라 & 여백**: `fitAvoid` 선택자 목록과 드로어 폭 보정(`coveredWidth`)으로 사용 가능 영역과 라벨 회피 사각형(`_avoidRects`)을 계산해 `fit()`에 반영한다. 배율 범위는 `minZoom(0.02)`..`maxZoom(5)`(`fitMaxZoom = 1.6`)이며, `_fitNow`는 `effMinZoom = Math.min(minZoom, fitScale)`를 적용해 3,600+ 노드 대규모 별자리에서도 보이는 모든 노드의 100%가 뷰포트 안에 들어오도록 보장한다.
- **공개 API**: `setModel`, `setScene(sceneSpec, opts)`, `setOptions`, `fit`, `focus`, `moveTo`, `diveToLayer`, `getScale`, `getViewPosition`, `DOMtoCanvas`, `canvasToDOM`, `getPosition`, `getPositions`, `setHoverEntity`, `setElevationMode`, `setSize`, `redraw`, `destroy`, `rendererInfo`(getter), `on`/`off`.
- **이벤트**: `click`, `select`, `hover`, `blur`, `dragStart`, `dragEnd`, `hold`, `zoom`, `lensMorphComplete`, `stabilized` 및 시맨틱 이벤트(`nodeClick`, `nodeDblClick`, `nodeShiftClick`, `edgeClick`, `unitClick`, `unitDblClick`, `canvasClick`, `nodeHover`, `nodeBlur`, `cameraChange`, `animationFinished`).

---

## 7. 워크스페이스·표면 연동 [코드]

- **워크스페이스 (`src/bible/static/js/graph/workspace_controller.js`, `src/bible/static/js/app.js`)**:
  - `엔티티` 모드의 중앙 `#entity-workspace`와 우측 `#entity-dock`(`그래프`, `경로 비교`, `모순 근거`, `선택 목록` `#dock-pane-selection` 탭)에서 그래프를 제어한다. 퇴역한 `#gt-toolbar`, `#lensbar`, `#mapmodebar`, `#strengthbar`, `#trailbar`, `#synthchips`, `.list-switch`, `렌즈 바로가기` 카드는 제거되었다.
  - 그래프 도크 헤더에서 `별자리 전체`(`atlas`) ↔ `단위 요약`(`meta`), `윤곽선` 스위치(`showUnitContours`, 기본 `false`), 선택 엔티티 기준 `중심 연결`(`focus` 동심원)을 전환한다. `단위 요약`에서는 접힌 `unit_supernode` 클릭 시 카메라 이동 없이 누적 펼침되며, 모든 매크로 단위를 펼치면 잔여 엔티티까지 전면 노출된다. `윤곽선`이 꺼져 있어도 펼쳐진 단위를 호버하면 유기적 윤곽선이 나타나며 빈 윤곽선 영역 클릭 시 해당 단위로 카메라가 줌 맞춤된다.
  - 서버 `/graph/intelligence` 응답(`ready` 또는 `building` 재시도)을 `Intelligence.analyze`에 하이드레이션하고, 모순 감사 탭은 `GET /api/v1/kbs/{kb}/contradictions`를 조회해 `openWitnessSubgraph`로 최소 증인 서브그래프(`witnessNodeIds`, `witnessEdgeIds`)를 도크에 연다.
  - 선택 목록(`#dock-pane-selection`, `addToSelection()`)은 URL `?trail=`과 동기화하고, `#reportbtn`(`generateReportFromSelection()`) 실행 시 `POST /synthesize`에 순서 있는 `trail` 스텝을 전달한다(API 키가 없으면 비활성화).
  - `window.claireDebug`로 읽기 전용 상태(`model`, `sceneSpec`, `lens`, `mapViewMode`, `expandedUnitIds`, `trail`, `units`, `visibleNodePoints()`, `graphRenderer`, `scale`, `viewpos`, `stabilized`, `elevationMode`, `tilt`, `bridges`, `layerStack`, `selected`, `sel`, `curMinDeg`, `hoverId`)를 노출한다.
- **공개 엔티티 링크 (`src/claire/api/templates/entity_link.html`)**: 8개 엔진 모듈(`core.js`..`engine.js`)을 로드해 `ClaireGraph.Engine`을 `focus` 렌즈로 직접 마운트하며 `?trail=`을 무시한다(`B3`).
- **문서 로컬 그래프 (`src/bible/static/js/local_graph.js`)**: 2-링 문서 방사형 SVG를 유지하며 합성 `cl_` 검사를 제거했다.
- **아이콘 및 CSS (`src/bible/static/js/icons.js`, `src/bible/static/css/workspace.css`)**: 5-렌즈·사슬 16×16 `currentColor` 인라인 SVG 선 아이콘(`map`, `bridge`, `tension`, `discovery`, `trail`, 이모지 0)과 중립 라이트/다크 토큰(`--hull-fill`, `--hull-stroke`, `--ring-guide`, `--tension-ring`, `--trail-bg`) 및 `@media (forced-colors: active)` 폴백을 제공한다.

---

## 8. 검증 절차 및 실측 기준

### 8.1 자동 테스트 [코드]

```bash
uv run pytest -q tests/test_graph_intelligence_backend.py tests/test_api_v1_reference.py tests/test_graphview.py tests/test_graphview_runtime.py tests/test_docs_consistency.py
```

```bash
./.tools/biome lint src/bible/static/js/graph/
```

```bash
bash scripts/e2e.sh run workspace.spec.js
```

e2e는 `e2e/playwright.config.js`의 webServer가 `data/e2e.db`를 시드하고 포트 8766에서 서버를 띄운다(`reuseExistingServer: false`).

### 8.2 실제 규모 데이터로 보기 (그래프 번들) [결정]

e2e 시드 데이터는 작아서 대규모 단위 등고선·카메라·라벨 충돌 문제를 재현하지 못한다. 운영 규모 검증은 소유자에게 받은 그래프 번들 `.tar.zst`를 격리 스크래치 DB로 가져와 개발 모드 서버에서 수행한다. 번들 URL·토큰·실제 호스트명·실제 엔티티명은 문서·커밋·로그에 남기지 않는다(`B4`).

1. 받은 `.tar.zst` 압축 안의 경로를 확인한다(`manifest.json`, `graph_export.db`).
2. 별도 스크래치 DB로 가져온다(`v5` 이상은 `-t` 불필요; [`GRAPH_BUNDLE_REVIEW.md`](GRAPH_BUNDLE_REVIEW.md)).
   ```bash
   uv run python -m claire_bible.cli import-graph <번들.tar.zst> --target-db <스크래치>/snapshot.db
   ```
3. 개발 모드 서버를 띄운다.
   ```bash
   CLAIRE_DB_PATH=<스크래치>/snapshot.db CLAIRE_INJECT_PORT=8767 CLAIRE_PUBLIC_URL=http://127.0.0.1:8767/ CLAIRE_ENVIRONMENT=development uv run python -m claire_bible.cli serve-api
   ```
4. 데스크톱 1440×900과 모바일(iPhone 13)에서 라이트·다크(`localStorage.claireColorScheme = 'dark'`) 양쪽을 비교한다. 헤드리스 Chromium에서 WebGPU 테스트 시 `--enable-unsafe-webgpu --use-webgpu-adapter=swiftshader`를 쓴다.

### 8.3 익명화 위상 프로파일 실측 벤치마크 [실측]

Python 3.15 + 표준 라이브러리 `compression.zstd` 기준(`src/claire/store/graph_cache.py` 알고리즘, 익명화 운영 위상 매칭 `B1`/`B3`/`B9`/`B2`/`S5K`):

| 프로파일 (`N` / `M` / 최대차수) | Brandes 정책 | PageRank + Louvain | 계층화 Brandes | Unit-First Superellipse | 등고선 겹침률 | `zstd-3` 크기 / 웜 읽기 | 총 콜드 빌드 |
| :--- | :--- | ---: | ---: | ---: | :---: | :---: | ---: |
| **B1** (`3,636 / 5,794 / 282`) | `stratified_k128` (`Imp ρ=0.9944`, `show≥0.8 J=0.961`) | 33.5 ms | 132.6 ms | 110.9 ms (248단위) | **0.0%** | 58.6 KB / **1.8 ms** | **288.7 ms** |
| **B3** (`194 / 374 / 43`) | `exact` (`ρ=1.0000`) | 1.8 ms | 10.0 ms | 3.0 ms (15단위) | **0.0%** | 3.1 KB / **0.5 ms** | **16.1 ms** |
| **B9** (`125 / 183 / 26`) | `exact` (`ρ=1.0000`) | 0.9 ms | 3.6 ms | 1.7 ms (10단위) | **0.0%** | 2.0 KB / **0.2 ms** | **6.9 ms** |
| **B2** (`84 / 69 / 11`) | `exact` (`ρ=1.0000`) | 0.5 ms | 0.3 ms | 0.9 ms (7단위) | **0.0%** | 1.3 KB / **0.2 ms** | **2.2 ms** |
| **S5K** (`5,000 / 10,000 / 342`) | `stratified_k128` | 54.6 ms | 216.7 ms | 155.5 ms (273단위) | **0.0%** | 79.1 KB / **2.5 ms** | **445.3 ms** |

- **읽기 전용 저장 임베딩 코사인 (`dim=3072`, `float32`) [실측]**: `numpy` 고속 경로 `cap=300`에서 `8.5 ms`, 순수 Python `array('f') + math.sumprod` 경로 `cap=100`에서 `112.1 ms`(구현 상한 `120` → `<= 150 ms`).
- **클라이언트 JS (`B1`, 3,636노드) [실측]**: `W(u,v)` + 클라이언트 Louvain `14.0 ms`, `focus` 링 순위 + 2-hop 스캔 `0.73 ms`, `bridge` 상위 3경로 탐색 `0.54 ms`.

---

## 9. 알려진 한계와 변경 레시피

### 9.1 알려진 한계 및 미검증

- **[미검증] 실 GPU WebGPU 화질 대조**: 헤드리스 swiftshader 환경에서는 장치 손실로 `Canvas2DRenderer` 폴백이 관측되므로, 실 GPU 브라우저에서 WGSL 3-파이프라인과 Canvas2D 픽셀 대조가 별도로 필요하다.
- **[코드] 사용자 드래그 위치의 서버 영속화 없음**: `graph_cache.py`는 결정론적 정본 좌표를 캐시하지만, 사용자가 수동으로 끌어다 놓은 개별 좌표는 세션 간 서버에 저장하지 않는다.
- **[코드] `N > 4,000` 초대형 그래프 첫 요청**: 백그라운드 빌드가 완료될 때까지 첫 응답은 `status: "building"`을 반환하며, 클라이언트가 임시로 로컬 Louvain 좌표를 표시한 뒤 준비 완료 시 하이드레이션한다.

### 9.2 변경 레시피 [코드]

| 하려는 일 | 고칠 곳 | 함께 확인할 것 |
| :--- | :--- | :--- |
| 새 렌즈 또는 뷰 상태 추가 | `core.js` (`LENSES`), `viewmodel.js` (`computeScene`), `layout.js` (전략), `workspace_controller.js` | `HD12` 단일 색상 코드, `tests/test_graphview_runtime.py` |
| 새 노드 도형 또는 등고선/엣지 속성 추가 | `renderers.js` (`Frame` 스트라이드, `GRAPH_WGSL`, `Canvas2DRenderer` 동시 수정) | WebGPU와 Canvas2D 100% 패리티 유지 |
| 그래프 위에 새 컨트롤 추가 | `workspace_controller.js` / `engine.js` `renderer.fitAvoid` 선택자 추가 | 모바일 `_fitInsets()` 및 `_avoidRects` 라벨 회피 |
| 서버 지능 알고리즘 변경 | `src/claire/store/graph_cache.py` (`ALGO_VERSION` 범프) | `tests/test_graph_intelligence_backend.py`, 0.0% 등고선 겹침률 |
| 공개 REST v1 스키마/엔드포인트 변경 | `src/claire/api/v1/{schemas,graph,kbs,router}.py`, `src/claire/api/security.py` | `docs/implementation/openapi.yaml` 재생성(`build_v1_openapi_yaml()`), `tests/test_api_v1_reference.py`, `Node`/`Link` 스키마명 금지 |
| 새 엔진 JS 모듈 추가 | `src/bible/web/pages.py::_GRAPH_ENGINE_FILES` (의존 순서), `src/bible/templates/index.html` | `tests/test_graphview.py`, `tests/test_graphview_runtime.py`, 외부 의존성 없음 |

---

## 10. Page assembly and static assets (`src/bible/web/pages.py`, `src/claire_bible/web/pages.py`)

This section is in English.

### 10.1 Layers [code]

| Layer | Location | Content |
| :--- | :--- | :--- |
| Data queries & cache | `src/claire/store/queries.py`, `src/claire/store/graph_cache.py`, `src/claire/store/vectors.py` | `graph_json`, `documents_list`, `documents_page`, `node_detail`, `document_detail`, `dedup_clusters`, `synthesis_context`, `synthesize`, `entities_picker_list`, `theme_summary`, `get_kb_graph_intelligence`, `get_theme_graph_intelligence`, `entity_neighbor_similarity`. The API server, the MCP tools (`src/claire/api/mcp_tools.py`), and the CLI import them from here. |
| Templates | `src/bible/templates/`, `src/claire/api/templates/` | `src/bible/templates/` holds `index.html` (workspace), `share.html` (shared document), `syndication.html`, and `partials/common_*.html`. `src/claire/api/templates/` holds `console_shell.html`, `entity_link.html`, `login.html`, `setup.html`, `docs.html`, `public_kb.html`, `public_directory.html`, `partials/settings_syndication/`, and `prototype/federation_client_prototype.html`. |
| Static assets | `src/bible/static/` | `css/` (`theme.css`, `appbar.css`, `workspace.css`, `reader.css`, `syndication.css`, `reveal-claire.css`), `js/` (`app.js`, `reader.js`, `command_palette.js`, `i18n.js`, `icons.js`, `graph/`, `renderers/doc_content.js`, console and syndication scripts), `fonts/`, `icons/`, `vendor/`, `docs/`, `ns/` |
| Pure bundle assembly | `src/bible/web/pages.py` | Builds each page in a standalone form and in a linked form with page bundles (§10.2), and fills DTO slots (`render_workspace_page`, `render_shared_page`, `render_syndication_page`) with zero imports from `claire`. |
| Request page assembly and ports | `src/claire_bible/web/pages.py`, `src/claire_bible/bootstrap.py`, `src/claire/core/ports.py` | Loads database, settings, and locale data (`render_workspace_html`, `render_syndication_html`, `shared_html`) and binds them to `WebUIRendererPort`. |

Callers import the query functions directly from `src/claire/store/queries.py` [code].

### 10.2 Page bundles [code]

- At import time, `src/bible/web/pages.py` builds each of the three pages in two forms from the same template and static files:
  - the standalone form has the CSS and the JS in the page: `WORKSPACE_HTML` (`_build_standalone_workspace_html`), `_SHARED_HTML` (`_build_standalone_shared_html`), and `SYNDICATION_HTML` (`_build_standalone_syndication_html`). The tests of the page content read this form;
  - the linked form has a `<link rel="stylesheet">` and a `<script src>` to page bundles: `WORKSPACE_PAGE_HTML`, `_SHARED_PAGE_HTML`, `SYNDICATION_PAGE_HTML`. The server sends this form. `inline_bundles(page)` gives the standalone form of a linked page.
- Each builder reads a template, removes its `<link … href=/static/css/…>` and `<script src=/static/js/…>` tags, and puts the CSS and JS file contents in their place (standalone) or in page bundles (linked).
- A page bundle is one CSS text or one JS text of a page (`workspace`, `syndication`, `share`, `share-reader`). `BUNDLE_ASSETS` holds each bundle with the name `<page>.<first 20 hexadecimal digits of the SHA-256 of the content>.<css|js>`; its address is `/static/bundle/<name>`. A given address always gives the same bytes, thus the answer has `Cache-Control: public, max-age=31536000, immutable` (§10.3) and a browser gets a bundle one time for each release.
- A bundle is the same for all requests. `_bundle_address` refuses a bundle that has a translation slot or a request slot (`_REQUEST_SLOTS`): the server then does not start. The values of a request stay in the page (`window.__CLAIRE_CONFIG`, `<meta>` tags, the i18n catalog).
- `WORKSPACE_HTML` script order: config, `i18n.js`, `icons.js`, the engine modules (`_GRAPH_ENGINE_FILES`: `core.js` through `workspace_controller.js`), `doc_content.js`, `reader.js`, `command_palette.js`, `app.js`.
- The shared page and the workspace use the same file of display helpers `src/bible/static/js/renderers/doc_content.js` (plain text, sanitizer options, math). It has no AsciiDoc converter: see [`DOCUMENT_FORMAT.md`](DOCUMENT_FORMAT.md).
- `localize_page` in `src/claire_bible/web/pages.py` calls `src/bible/web/pages.py` to resolve translation slots (`${html_lang}`, `${t:key}`, `${tj:key}`) once for each locale (`lru_cache` on `_workspace_html_for`, `_syndication_html_for`, `_shared_html_for`).
- `render_workspace_html`, `render_syndication_html`, and `shared_html` in `src/claire_bible/web/pages.py` load request and database values and fill the request slots (for example `__SOURCE_BASE_URL__`, `__KBS_JSON__`, `__KB_MODE__`, `__CLAIRE_API_BASE__`, `<!-- __GA_TAG__ -->`, `<!-- __I18N_CATALOG__ -->`).
- A change in a template, CSS, or JS file of these three pages shows only after a server restart, because the bundles are built at import time.

### 10.3 Static file serving [code]

- `src/claire/api/server.py` mounts `/static/locales` on `src/claire/i18n/locales/` (`LOCALES_DIR`) before `/static` on `src/bible/static/` (resolved from `get_web_ui_renderer().static_dir`).
- The `/static` handler is `BundleStaticFiles` (`src/claire/api/static_assets.py`): the path `bundle/<name>` gives a page bundle from `get_web_ui_renderer().bundle_assets` (not a file), each other path gives a file of the static directory. A file of the static directory has an address without a version, thus its answer has no `Cache-Control`: the browser decides with `ETag` and `Last-Modified`.
- `src/claire/api/security.py` makes `GET` and `HEAD` on `/static/{path:path}` public.
- `CompressionMiddleware` (`src/claire/api/compression.py`, in `wrap_web_app` inside the access log) compresses the text answers of all routes with gzip when the client accepts it: pages, JSON, CSS, JS, SVG. A stream (an answer without `Content-Length`) and an answer smaller than 1 KB go out without a change.
- The console pages (`src/claire/api/accounts_routes/console.py`) load their scripts from `/static/js/` with `defer`; they are not inline bundles.
- The wheel includes the assets because `pyproject.toml` has `only-include = ["src/claire", "src/bible", "src/claire_bible"]`.

### 10.4 Tests [code]

- `tests/test_graphview.py`: bundle markers and HTML/CSS contract checks.
- `tests/test_graphview_runtime.py`: checks the JavaScript syntax of the static files and of the bundled pages (`WORKSPACE_HTML`, `_SHARED_HTML`) with `node --check`, runs Node.js VM runtime invariants for the engine modules, and checks the structural tags of templates and bundles. Browser behavior is tested by Playwright (`e2e/workspace.spec.js`).
- `tests/test_graph_intelligence_backend.py`: verifies deterministic graph intelligence, 0.0% hull overlap, tiered Brandes, 3-tier `A4` cache, read-only cosine similarity, Thought Trail verification, and `/api/v1/*` + `/synthesize` endpoints.
- No front-end build step exists: no npm bundler, no transpiler [decision].

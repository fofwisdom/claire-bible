# Claire Bible 프로젝트 원칙

확인 기준 커밋: `00e06cb` (2026-11-02) · 바꿀 수 있는 사람: 저장소 소유자

이 문서는 구현이 바뀌어도 유지되는 규칙만 적는다. 어기면 버그다. 현재 코드가 무엇을 어떻게 하는지는 [`implementation/`](implementation/)에, 비전과 범위는 [`GOALS.md`](GOALS.md)에 있다.

각 원칙에는 다음을 붙인다.

- **집행**: 원칙을 지키게 하는 코드나 테스트. "없음"이면 리뷰로만 지켜진다.
- **현황**: 기준 커밋에서 확인한 적용 범위와 예외. 원칙 자체가 아니라 확인 결과이므로, 코드가 바뀌면 이 줄만 고친다.

---

## A. 지식 무결성

**A1. 원문과 출처를 보존한다.** LLM이 만든 요약·추출 결과는 원문(raw text)과 출처 메타데이터를 대체하거나 덮어쓰지 않는다.
- 이유: 모델 산출물은 다시 만들 수 있지만 원문은 다시 얻지 못할 수 있다.
- 집행: `tests/test_raw.py`, `tests/test_raw_truncation_recording.py`, `tests/test_document_raw_route.py`

**A2. 결정론 로직과 모델 추론을 분리한다.** 라우팅, 중복 판별, 와이어 프로토콜, 인증, 토큰 교환은 결정론적 단위 테스트로 검증한다. 모델 추론 품질(추출, 요약, 동일체 판정)은 단위 테스트가 아닌 별도 평가 표본으로 잰다.
- 이유: 모델 출력을 단위 테스트의 기대값으로 삼으면 테스트가 깨지거나 아무것도 검증하지 못한다.
- 집행: `tests/` 단위 테스트, `tests/eval_resolution_benchmark.py`

**A3. 스키마는 비파괴적으로 진화한다.** 마이그레이션은 멱등이며 몇 번을 실행해도 같은 결과를 낸다. 버전과 lineage는 [`SCHEMA_VERSIONING.md`](implementation/SCHEMA_VERSIONING.md)를 따른다.
- 집행: `tests/test_migrate.py`, `tests/test_schema_v13.py`, `tests/test_schema_v14.py`

**A4. 관측성 데이터는 정본 지식 DB와 물리적으로 분리한다.** 텔레메트리와 진단 기록은 정본 DB에 테이블을 만들지 않는다.
- 이유: 2026-09-11에 정본 DB에 넣었던 `ingest_attempts`, `fetch_attempts`를 이 원칙 위반으로 철회했다(v12 폐기).
- 집행: `tests/test_telemetry.py`, `tests/test_migrate.py`(v12 복구)

## B. 보안

**B1. 권한은 최소로, 경계는 여러 겹으로 둔다.** 읽기와 쓰기 권한을 분리하고, 네트워크 경계(Reverse Proxy, CORS)와 애플리케이션 인증을 모두 둔다. 경계 규칙은 [`EXTERNAL_ACCESS.md`](implementation/EXTERNAL_ACCESS.md)와 [`API_HTTP_CONTRACT.md`](implementation/API_HTTP_CONTRACT.md)가 정본이다.

**B2. 사설망 요청은 기본 차단한다.** 수집기는 명시적으로 허용(`CLAIRE_ALLOW_PRIVATE_NETWORKS`, `CLAIRE_PRIVATE_NETWORK_ALLOWLIST`)되지 않은 사설 대역에 접근하지 않는다(SSRF 방지).
- 집행: `tests/test_http_security.py`

**B3. 공유 토큰은 읽기 전용이다.** 문서 공유 토큰(16자, `doc_shares.token`)은 외부에 공개될 수 있으므로 비인증 경로에서 수정·삭제 권한으로 승격하지 않는다. 토큰 4종(공유, 주입, UI 세션, 임시 스테이징)은 이름과 용도를 섞지 않는다.

**B4. 비밀값과 운영 데이터는 저장소에 두지 않는다.** 자격증명은 환경변수나 `data/` 아래 자격증명 파일로만 주입한다. 운영 DB, Vault, 백업, 세션 토큰은 커밋하지 않는다. 이슈·문서·테스트 fixture에도 실제 사용자 데이터나 운영 DB 식별자를 넣지 않는다. `sample.md`·`sample.adoc`에는 공개 문서와 합성 메모만 쓴다. 문서의 IP·도메인·포트·토큰은 예시값이나 환경변수 플레이스홀더로만 쓴다.

**B5. API와 MCP의 기능 경계와 일관성을 지킨다.** 버전드 공개 REST API(`/api/v1/*`, `src/claire/api/v1/router.py::V1_ROUTE_SPECS`)의 결정론적 `readonly`/`write` 지식·그래프·기여·추출 기능은 MCP(`/mcp`, `src/claire/api/mcp_tools.py::_MCP_TOOL_SPECS`)와 동일한 가시성·권한·온톨로지 계약을 유지하며 다음 경계에 따라 반영 또는 제외한다.
- 제외 경계: (1) `owner`/`admin` 관리 기능(`/api/v1/me/oauth/grants`, KB 수명주기·큐레이션·세계관 재정의·별칭 교정·문서 병합 판정·멤버·피드·진단 번들)은 `readonly`/`write` 상한의 MCP에서 제외한다. (2) WebUI BFF(`/api/*`, `/admin/*`, `/account/*`, `/settings/*`, `/moderation/*`)와 Mastodon API(`src/claire/api/mastodon_api/routes.py::ROUTE_KEYS`)는 API–MCP 일관성 범위 밖이다. (3) MCP 도구에서 서버 LLM 호출(서버측 적재, 세계관 판정, 벡터/하이브리드 검색)은 금지한다([`design/MCP_SUPPORT.md`](design/MCP_SUPPORT.md) Decision 3). (4) 클라이언트 추출(`extract_*`)은 `CT4`에 따라 호출자의 개인 지식베이스에서만 동작하며, 공유 KB 반영은 `contrib_submit`으로만 수행한다. (5) 유일한 비-LLM 프로바이더 호출 예외로 `extract_submit`(`src/claire/ingest/client_extraction.py::submit_client_extraction`, `src/claire/ingest/client_extraction.py::_precompute_entity_embeddings`)이 `embed_many`(`AED7`)를 호출한다.
- 집행: `tests/test_extraction_path_parity.py`, `tests/test_tbox_api_mcp_queries.py`, `tests/test_cross_layer_api_mcp.py`, `tests/test_worldview_api_mcp.py`
- 현황: [코드] `HEAD e4aa3d10` 기준 전체 `V1_ROUTE_SPECS` 대 `_MCP_TOOL_SPECS` 자동 일관성 테스트는 없으며, 결정론적 `read` 경로(`GET /api/v1/health`, `GET /api/v1/me`, `/themes*` 4종, `GET /api/v1/kbs/{kb}/graph`, `.../graph/intelligence`, `GET /api/v1/kbs/{kb}/entities`, `.../entities/{entity_id}/similarity`, `.../wikidata-export`, `.../documents/{doc_id}/{raw,export,renditions}`, `.../contributions`, `.../members`, `.../bridge-suggestions`)와 `write` 경로(`DELETE /api/v1/kbs/{kb}/contributions/{number}`, `POST .../retry`, `POST /api/v1/federation/{publish,withdraw}`), 그리고 `src/claire/api/v1/openapi.py::MCP_DESCRIPTION`의 도구 명세 지연이 미해결 격차로 남아 있다([`API_AND_MCP_GUIDE.md`](implementation/API_AND_MCP_GUIDE.md)).

## C. 추측 금지 (Zero Speculation)

**C1. 모호하면 추측하지 말고 실패한다.** 필수 인자나 문맥이 없거나 모호하면 "가장 가까운 값"으로 유추하지 않고 구체적 오류로 즉시 실패한다. 요청받지 않은 편의 기능, 임의 기본값, 데이터 보정·합성 코드를 넣지 않는다.
- 집행(테마 조회): `tests/test_theme_strict_lookup.py`

**C2. 숨은 폴백을 두지 않는다.** 외부 서비스 연동이 실패하면 빈 데이터나 mock 결과로 파이프라인을 채우지 않고 실패로 처리한다.
- 운영 환경(`CLAIRE_ENVIRONMENT=production`)에서는 설정한 LLM·STT·VLM·임베딩 프로바이더를 쓸 수 없을 때 mock이나 의사 벡터로 대체하지 않는다. 키·자격이 없거나 모델이 EOS로 만료되었거나 값이 알 수 없는 경우가 여기에 해당한다. 서비스 기동과 상태 조회는 계속되고(상태 표시는 `unavailable`), 실제 호출은 `ProviderUnavailableError`로 실패한다. 개발 환경의 mock 대체는 허용한다. 명시적으로 `mock`을 지정한 것은 폴백이 아니다.
- 호스트 CLI 프로바이더 폐기: 서버 호스트 CLI 실행(`AntigravityProvider`, `CodexProvider`)과 구식 stdio 연결 지침은 원칙·설계·구현에서 모두 폐기한다(레거시 코드 제거는 [`design/AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](design/AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) `AE8`). Antigravity·Claude·ChatGPT(Codex)는 OAuth 2.1 기반 외부 `agent_plugin`으로만 지원한다. 운영 서버 프로바이더는 HTTPS `api-key` 방식(현재 구현·설계 기준선: Google `gemini`)으로 확장·운영하며 미등록 프로바이더나 EOS 모델은 무언 폴백 없이 실패한다.
- 집행: `Settings.provider_unavailable_reason`, `extract/provider.py`·`transcript/factory.py`·`vision/factory.py`의 `Unavailable*Provider`, `tests/test_provider_unavailable.py`

**C3. 에이전트용 CLI 계약을 지킨다.** `--json` 모드에서는 다음이 성립한다.
- stdout에는 검증된 `AgentOutput` JSON만 나가고, 사람용 안내와 로그는 stderr로 간다.
- 대화형 입력을 요구하면 기다리지 않고 종료 코드 4로 실패한다.
- 종료 코드: 0 성공, 2 잘못된 인자, 4 전제조건 실패, 5 프로바이더·내부 오류.
- 모든 명령은 `--yes`/`-y`로 무인 실행할 수 있어야 한다.
- 집행: `src/claire/api/agent.py`의 `with_agent_contract`(`cli.main`이 모든 서브커맨드에 적용), `tests/test_agent_cli.py`

**C4. 출력 스키마는 봉인한다.** 에이전트에게 돌려주는 Pydantic 모델은 `ConfigDict(extra="forbid", strict=True)`로 정의해 스키마 밖 필드가 생기지 않게 한다.
- 현황: 이 설정을 쓰는 모델은 `AgentOutput` 하나다. 다른 API 응답 모델에 적용할지는 정하지 않았다.

**C5. 실행 표면을 정확히 안내한다.** 배포 호스트의 PATH에는 `claire`가 없다. 사람에게 명령을 안내할 때 `claire <cmd>`를 단독으로 쓰지 않고, `./cb-manuscript app <cmd>`(앱 one-off) 또는 `./cb-manuscript <cmd>`(호스트 수명주기)로 쓴다. 존재하지 않는 명령(`repair`, `clean-inbox` 등)을 지어내지 않는다.
- 자주 쓰는 명령(기준 커밋에서 존재 확인): `app recover-run`, `app replay-failed`, `app doctor --heal`, `app audit --heal`, `app queue status`, `app queue list inbox`, `health`(컨테이너 생존), `app health`(앱 진단)
- 명령 목록의 정본: [`COMMANDS.md`](implementation/COMMANDS.md)

## D. CLI 설계

**D1. 문서를 가리키는 인자는 하나의 리졸버로 해석한다.** 특정 문서를 대상으로 하는 명령의 첫 positional 인자는 `target`이다. 자체 SQL로 찾지 않고 `store.db.resolve_document_targets`(ID → 공유 링크·토큰 → URL·정규화 URL → 키워드 순)를 쓴다. 한 문서만 바꾸는 명령은 `resolve_single_document_target`로 여러 건 일치를 거부한다.
- 이유: 공유 링크의 `?s=`는 `canonicalize_url()`이 추적 파라미터로 지우므로, 정규화 전에 먼저 꺼내야 한다. 명령마다 따로 구현하면 이 함정이 반복된다.
- 집행: `tests/test_cli_target_resolution.py`

**D2. 옵션 하나에는 책임 하나만 준다.**
- `--apply`: dry-run이 기본인 명령에서 실제 변경을 일으키는 유일한 트리거
- `--dry-run`: 실행이 기본인 명령에서 시뮬레이션을 명시
- `--force`/`-f`: 이미 결과가 있어도 덮어쓰기. 실행 트리거로 쓰지 않는다
- `--yes`/`-y`: 확인 프롬프트만 생략. 단독으로 변경을 일으키지 않는다
- 집행: `tests/test_cli_theme.py`(`theme delete`/`theme reset`의 dry-run 기본값)

**D3. 파괴적 명령은 기본이 dry-run이다.** 일괄·파괴적 명령은 계획만 보여 주고 `--apply`가 있어야 실행한다. `purge`는 데이터 수명주기 정책(`CLAIRE_DATA_LIFECYCLE`)을 먼저 확인한다. 여러 문서가 일치하면 목록을 보여 주고 확인을 받는다. 0건이면 입력값과 힌트를 함께 보여 준다.

## E. 운영

**E1. 업데이트는 명령 하나로 끝난다.** `./cb-manuscript update`(또는 `install`) 하나로 환경변수 백필, 스키마 마이그레이션, 컨테이너 교체가 끝나야 한다.

**E2. 사용자 설정은 덮어쓰지 않는다.** 백필은 템플릿(`.env.example` 등)에 있고 사용자 파일에 없는 키만 추가한다. 이미 있는 API 키, 토큰, 포트는 그대로 둔다. 몇 번을 실행해도 결과가 같다.
- 집행: `tests/test_cb_manuscript.py`

**E3. 스키마 마이그레이션은 새 서비스 시작 전에 끝낸다.** 새 컨테이너가 요청을 받기 전에 별도 컨테이너에서 `claire migrate`를 먼저 실행한다.

**E4. 에이전트는 운영 서버에 셸로 접근하거나 배포하지 않는다.** 검증은 개발 모드와 그래프 번들로 한다. 운영 상태를 알아야 하면 소유자에게 묻는다.

## G. 웹 UI

**G1. 웹 UI의 아이콘은 한 색 선 아이콘이다. 이모지를 쓰지 않는다.** 아이콘은 [`src/bible/static/js/icons.js`](../src/bible/static/js/icons.js)의 인라인 SVG이며 획 색은 `currentColor`라서 글자색을 따른다. 마크업은 빈 요소 `<span data-icon="이름"></span>`, 스크립트는 `ClaireIcons.svg("이름")`, 콘솔 렌더러(`api/accounts_routes`)는 `icon_html("이름")`을 쓴다. 맞는 아이콘이 없으면 `icons.js`에 16×16 선 아이콘을 추가한다. `textContent`, `<option>`, 브라우저 확인창처럼 SVG를 넣을 수 없는 곳은 이모지 없이 글자만 쓴다. 아이콘만 있는 단추는 카탈로그 키로 `aria-label`을 붙인다. 화살표, ✓, ✕, ★, ☆, ▾ 같은 글자 기호는 이모지가 아니다.
- 집행: `tests/test_ui_line_icons.py`
- 현황: 예외는 발행 글 인용 템플릿 기본값, 설계 시각 프로토타입(`src/claire/api/templates/prototype/`)이다. 텔레그램 봇 메시지는 검사 범위 밖이다. 근거 설계: [`design/HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md`](design/HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md) HD4

**G2. 웹 UI는 Baseline Widely Available을 기준으로 삼고, 외부 폴리필·번들러·`node_modules`를 추가하지 않는다.** Newly/Limited 기능(`input[switch]`, `popover`, `closedby`, `scheduler.yield()`, `AbortSignal.timeout()`/`any()`, `CSS.highlights`, CSS Anchor Positioning 등)은 기능 탐지 기반 경량 폴백이나 점진 향상으로만 쓴다.
- 스위치: `input[type="checkbox"][switch]`는 순수 CSS(`src/bible/static/css/console_ui.css`)로 그리고, 미지원 브라우저에는 `role="switch"` 점진 향상(`src/bible/static/js/shared_ui.js`)만 붙인다(`input-switch-polyfill` 등 외부 패키지 추가 금지).
- 비신뢰 HTML: 서버 측 `nh3` 정제(`src/claire/api/usercontent.py`, `src/claire/accounts/user_home.py`, `src/claire/federation/notes.py`)를 우선하고, 클라이언트 DOM 조작은 `textContent`와 `replaceChildren()`을 쓴다(`innerHTML = ""`·`document.write`·`eval` 금지, 선제적 `dompurify` 추가 금지).
- 현황: `DOMPurify`는 `src/bible/static/vendor/dompurify/`에 자체 호스팅하여 `/static/vendor/`로 제공한다(외부 `unpkg` CDN 스크립트를 제거·대체한 것이며, 무요청 신규 의존성을 추가한 것이 아니다).
- 색상 및 고대비: `color-scheme`과 `@media (forced-colors: active)`(`src/bible/static/css/theme.css`)를 유지하며 레거시 `var(--error)`나 `color-mix(in oklch, ...)`를 쓰지 않는다.
- 집행: `biome.json`, `ops/lint/biome/`, `tests/test_biome_lint.py`, `tests/test_frontend_api_contract.py`, `tests/test_console_ui_contract.py`, `e2e/frontend_platform_contracts.spec.js` · 결정 기록: [`DECISIONS.md`](implementation/DECISIONS.md)

## F. 문서

**F1. 현재 상태를 말하는 문장은 검증할 수 있는 문서에만 쓴다.** 현재 구현은 `implementation/` 문서에 쓰고 확인 기준 커밋을 적는다. 근거는 `[코드]`(소스 확인), `[실측]`(측정, 조건 포함), `[결정]`(확정 정책), `[미검증]`으로 구분한다. 용어·원칙·구현 문서에는 `(소유자 결정 ...)`, `(owner decision ...)`, `(결정 YYYY-MM-DD)` 같은 의사결정 출처·날짜 괄호를 붙이지 않고 현재 상태의 정의로 적는다. 견본: [`GRAPH_ENGINE.md`](implementation/GRAPH_ENGINE.md)
- 집행: `tests/test_docs_consistency.py`(링크, 코드 경로, 환경변수 집합과 기본값)

**F2. `design/`은 의도와 이유, `implementation/`은 지금 있는 것을 말한다.** 기준은 [`AGENTS.md`](../AGENTS.md)다. 구현 상태가 바뀌면 설계 문서의 상태 줄도 함께 고치고, 구현된 아키텍처는 `implementation/`에 둔다. 구조를 바꾸는 커밋은 해당 구현 문서도 함께 고친다.

**F3. 구현 문서는 코드가 정본인 목록·시그니처·줄번호를 복제하지 않고 `경로::심볼` 포인터와 개념·불변식·함정만 기록한다.**
- 이유: 줄번호나 전체 시그니처 사본은 코드가 바뀔 때마다 어긋나며, 코드 자체와 AST가 유일한 정본(SSOT)이다.
- 규칙: Python 심볼 참조는 `` `경로.py::심볼` `` 형태를 쓰고, `docs/implementation/*.md`에는 백틱 `파일:줄번호` 참조나 `#L<줄번호>` 소스 링크를 두지 않는다.
- 집행: `tests/test_docs_consistency.py::test_symbol_pointers_resolve`, `tests/test_docs_consistency.py::test_no_hardcoded_line_numbers` · 결정 기록: [`DECISIONS.md`](implementation/DECISIONS.md)

---

## 원칙 간 충돌과 알려진 위반

새로 발견하면 여기에 적고 소유자에게 결정을 요청한다.

### 위반 3: 레거시 테마 DB 병합 실패를 삼킨다 (C2·E3)

`ThemeManager.reload()`는 `migrate_multi_db_to_single_db`의 예외를 경고 로그로만 남긴다. 그러면 `migrate`와 서비스 기동이 성공한 것처럼 진행되지만, 옛 테마 데이터 일부가 빠진다. 실패로 바꾸려면 먼저 재시도가 안전해야 한다. 지금 구조에서는 부분 실패 뒤 다시 실행하면 자동 증가 키 테이블의 행이 중복될 수 있다. [`implementation/THEMES.md`](implementation/THEMES.md) §6 참고.

해결된 항목:
- 2026-11-02 mock 폴백과 C1·C2: 운영 환경에서는 실패하도록 고쳤다 (C2 참고).
- 2026-11-02 `theme delete`/`theme reset`이 기본으로 실행되던 문제: dry-run 기본, `--apply`로 실행하도록 고쳤다 (D2·D3).
- 2026-11-02 테마 공용 작업 기록이 `/stats`·`/ingest/active`로 비공개 테마 밖에 노출되던 문제: 테마 접근 권한으로 거르도록 고쳤다 (B1).
- 2026-11-02 CLI `--theme`에 없는 테마를 주면 테마 0으로 진행하던 문제: 종료 코드 2로 실패하도록 고쳤다 (C1).
- 2026-11-02 위반 2(존재하지 않는 테마를 지정하면 테마 0에서 처리): `get_theme`의 대체 분기를 없앴다. 이제 HTTP·MCP·서비스 풀·텔레그램 모두 거부한다. 레이블 부분 일치는 CLI와 텔레그램의 사람 입력에만 남겼다 (C1). [`implementation/THEMES.md`](implementation/THEMES.md) §3 참고.

---

## 출처

이 문서는 다음에 흩어져 있던 원칙을 모은 것이다. 원문은 이력으로 남기고 이후에는 이 문서를 고친다.

- [`GOALS.md`](GOALS.md) §3 품질 및 거버넌스 원칙, §5 공개 저장소 데이터 및 보안 정책
- `design/AGENT_FIRST_CLI_AND_ZERO_SPECULATION.md`, `design/TARGET_IDENTIFIERS_AND_CLI_STANDARD.md` (지움, Git 이력에 있음)
- `design/OPERATIONAL_MIGRATION.md` §1 (옮긴 뒤 지움, Git 이력에 있음)
- `.gemini/rules/agentic-cli.md`
- [`implementation/GRAPH_ENGINE.md`](implementation/GRAPH_ENGINE.md) §0의 `[결정]` 항목 중 운영 접근 금지

# Claire Bible

> **경량 온톨로지 기반 개인·공유 지식 베이스 (Lightweight Ontology-backed Knowledge Base)**

Claire Bible은 외부 그래프 DB 클러스터나 중량 OWL/RDF 트리플 스토어 없이, 단일 정본 SQLite 데이터베이스(`data/claire.db`)와 선언적 TBox 온톨로지(`tbox-v2`: 클래스 계층, 관계 공리, 명제 단위 출처, 결정론적 추론·모순 탐지)로 동작하는 경량 온톨로지 기반 지식 베이스(Lightweight Ontology-backed KB)다.  
웹 페이지, YouTube·웹 비디오(자막/STT), X(트위터), PDF, RSS/Atom/JSON Feed·OPML 피드, 일반 텍스트를 수집해 서버 측 Gemini 프로바이더 또는 외부 AI 에이전트(MCP)로 초록, AsciiDoc 정리본, 엔티티·명제·관계·단위 세계관을 추출한다. 단일 SQLite 정본 위에서 하이브리드 검색, 선언적 별자리·단위 요약·5-렌즈 그래프 엔진, 엔티티 작업 공간(상세·모순 점검·관계 경로 비교), 멀티 계정 통합 콘솔, ActivityPub·지식 연합을 제공한다.

| 지식 그래프 (별자리 전체) | 엔티티 작업 공간 및 중심 연결 |
| :---: | :---: |
| [![지식 그래프 (별자리 전체)](docs/screenshots/graph-constellation.png)](docs/screenshots/graph-constellation.png) | [![엔티티 작업 공간 및 중심 연결](docs/screenshots/entity-workspace.png)](docs/screenshots/entity-workspace.png) |

| TBox 모순 점검 및 최소 증인 서브그래프 | 관계 경로 비교 (브리지 렌즈) |
| :---: | :---: |
| [![TBox 모순 점검 및 최소 증인 서브그래프](docs/screenshots/ontology-contradictions.png)](docs/screenshots/ontology-contradictions.png) | [![관계 경로 비교 (브리지 렌즈)](docs/screenshots/path-comparison.png)](docs/screenshots/path-comparison.png) |

---

## 핵심 파이프라인

```mermaid
flowchart LR
    A["입력 소스\n(Telegram / Web UI / Feeds / API / MCP / CLI)"] --> B["수집 (Ingest)\n(어댑터 플러그인, 스텔스 Fetcher, PDF·STT, 오염·사설망 가드)"]
    B --> C["추출 및 구조화 (Extract)\n(Gemini 또는 에이전트 주도 추출, TBox 검증·엔티티 해소·단위 세계관)"]
    C --> D["저장 및 렌더링 (Store & Render)\n(SQLite 정본, FTS5 + 임베딩, AsciiDoc AOT HTML)"]
    D --> E["검색 및 활용 (Retrieve & Interface)\n(하이브리드 검색, SceneSpec 그래프·엔티티 작업 공간, Silvercord, 콘솔·알림, API·MCP, 연합)"]
```

1. **Ingest (수집)**: 모든 입력 경로(텔레그램 봇, Web UI, 피드 폴러, REST API/MCP, CLI)가 단일 `IngestService`와 어댑터 플러그인을 거쳐 원문을 정규화·중복 판정·zstd 보관한다.
2. **Extract (구조화 추출)**: 서버 측 Gemini 또는 클라이언트 AI 에이전트가 초록, AsciiDoc 정리본(기본·간결·학술), 엔티티·명제·관계, 단위 세계관을 추출하고 TBox 공리 검증과 엔티티 해소를 수행한다.
3. **Store & Render (저장 및 렌더링)**: 지식 정본은 `data/claire.db`(`kb_id` 격리, FTS5·임베딩·사전 컴파일 `detail_html`)에, 인증·감사·키 자료는 `data/auth/auth.db`에, 알림·피드·연합 타임라인·미디어 캐시는 `data/client.db`에, Fedify 사이드카 상태는 `data/fedify/fedify.db`에 분리 영속화한다.
4. **Retrieve & Interface (검색 및 활용)**: RRF 하이브리드 검색, 선언적 `SceneSpec` 그래프 엔진과 엔티티 작업 공간, Silvercord 통합 뷰, 통합 콘솔, 텔레그램 봇, `/api/v1/*` REST API·MCP, PWA 웹 푸시 알림, ActivityPub·지식 연합으로 지식을 탐색하고 공유한다.

---

## 주요 기능

- **멀티소스 수집과 어댑터 플러그인**: 정적·동적 JS 페이지(스텔스 Fetcher 에스컬레이션), PDF(적응형 추론 및 VLM), YouTube·웹 비디오(자막/STT), RSS/Atom/JSON Feed·OPML 피드를 지원하며, 사설망·콘텐츠 가드, 격리 어댑터 플러그인(`claire.youtube`, `claire.xcom`, `claire.hoyolab`, `claire.discourse`, `claire.law_go_kr`, `claire.naver_clip` 등), 비파괴 문서 병합·분리(`document_merges`)를 제공한다.
- **선언적 TBox 온톨로지와 단위 세계관**: `tbox-v2`(추상 5·구체 14 클래스 계층, 14종 관계 공리), 명제 저장(`propositions`), 결정론적 규칙 추론(대칭·유한 추이·비순환·논리 모순 및 타입 규칙 불일치 분리 탐지)을 포함한다. 엔티티·명제 단위 현실/허구 판정과 공유 KB 투영, 다단계 엔티티 해소, 별칭 교정(`alias-correction`), 링크 확장·동일 주제 출처 병합, 교차 레이어 구독·읽기 전용 브리지를 수행한다.
- **선언적 그래프 엔진, 하이브리드 검색, AsciiDoc AOT**: 외부 의존성 없는 9-모듈 `SceneSpec` 그래프 엔진(WebGPU·Canvas2D 패리티, 별자리 전체·단위 요약·유기적 클러스터 윤곽선·동심원 중심 연결·2.5D 레이어 고도, 서버 3계층 지능 캐시, 순서 있는 사고 사슬 `Thought Trail`·`?trail=` 공유)과 엔티티 작업 공간·그래프 도크를 제공한다. SQLite FTS5(BM25, 한국어 `kiwipiepy` 형태소 분석), `gemini-embedding-001` 고정 임베딩 공간의 코사인 유사도, 그래프 이웃 확장을 RRF로 결합한다. 본문은 AsciiDoc 원문에서 사전 컴파일한 `detail_html`(KaTeX 수식·표·코드 지원)로 렌더링하며, 다중 정리본 템플릿(`standard`·`concise`·`academic`), Silvercord 고유 주소(`/silvercord/{token}`, `/entity/{token}`), AsciiDoc·Markdown 내보내기를 지원한다.
- **개인·공유 지식 베이스와 테마**: 단일 `claire.db` 내 `kb_id` 격리로 계정별 개인 지식 베이스와 협업용 공유 지식 베이스를 운영하며, 주제별 컬렉션 테마(`/themes/{number}/` 집계 워크스페이스), 기여·검토·중재(`/syndication?stage=contribute`), 양방향 시드 엔티티 기여, 평판 워크플로를 제공한다.
- **멀티 계정·보안·통합 콘솔·UI 스타일·PWA 알림**: 싱글·네트워크 모드, 초대제 가입, 로컬 비밀번호(`scrypt`) 및 표준 OIDC 외부 IdP 로그인, 4계층 RBAC(`owner`/`write`/`readonly`/`anonymous`), 내장 OAuth 2.1 인가 서버(`/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`, CIMD, RFC 7591 DCR, RFC 8707 `resource` 바인딩, RFC 8628 Device Flow, `sha256:` 불투명 토큰, `/account/mcp` 권한 부여 관리)를 지원한다. 한/영 i18n 기반 Web UI(홈 개요, 문서 리더·엔티티 마크, 엔티티 작업 공간·그래프 도크, 명령 팔레트, `/syndication`, `/directory`, `/about`, `/themes`), 플러그인형 UI 스타일(`default`·`clean-slate`·`warm-paper`, 라이트/다크 전환), DB 기반 크롤링·사이트맵 설정(`/admin/server`), `/account/*`·`/settings/*`·`/admin/*`·`/laboratory/*`·`/support/*` 통합 콘솔, 연계 요청 알림 및 PWA Web Push를 제공한다.
- **서버 프로바이더, REST API v1, 외부 AI 에이전트 MCP**: `data/providers.json` 기반 Gemini 프로바이더(관리자·멤버 BYOK·서버 등급 격리)와 클라이언트 에이전트 주도 추출을 병행하며, 적재마다 API 방식 또는 에이전트 클라이언트 대기열(`extraction_mode`)을 선택한다. 버전드 공개 REST API(`/api/v1/*`, 84개 경로, `/reference` 권한별 Scalar 레퍼런스), Streamable HTTP MCP 서버(19종 도구), `agent_clients/` 공식 플러그인(`fofwisdom/claire-agents`, Antigravity·Claude Code·ChatGPT/Codex)으로 OAuth 2.1 인증, 적재, 격리 추출, 그래프 질의를 연결한다.
- **ActivityPub 및 지식 연합**: Deno 기반 Fedify 사이드카로 계정 액터 발행, 원격 타임라인·노트·답글·부스트·인용(FEP-044f)·번역(FEP-22cd)·비공개 대상·원격 정리본·의견 교환을 처리한다. 알려진 서버 관리·중재, 서버 간 공유 지식 베이스 큐레이션·교차 기여(Knowledge Federation), 운영 환경 내장 `edge` 리버스 프록시, 격리 `media` 처리 데몬(`sidecar/media/`)을 제공한다.

---

## 시작하기 (Getting Started)

### 사전 요구사항

- **로컬 개발**: `uv`, Python 3.15 (선택: 프론트엔드 정적 검사용 Biome v2 `scripts/install_biome.sh`, Fedify 사이드카 테스트용 `deno`, E2E 테스트용 Playwright)
- **운영 배포**: Docker 및 Docker Compose (`./cb-manuscript`는 호스트 `python3` 표준 라이브러리만 사용)
- **AI 추출**: 서버 측 Gemini API 키(Web UI 또는 BYOK 설정) 또는 클라이언트 에이전트 주도 추출(MCP)

### 1. 개발 빠른 시작 (Local Development)

개발은 현재 체크아웃을 `uv`로 실행한다. Docker 개발 스택(`./cb-manuscript dev up`)은 운영 조건 확인에, `./cb-manuscript dev toolbox`는 격리 CI·테스트 실행에 사용한다. 개발 환경 전체 절차와 기여 규칙은 [DEVELOPMENT_ENVIRONMENT.md](docs/implementation/DEVELOPMENT_ENVIRONMENT.md), [DEVELOPMENT_NETWORK.md](docs/implementation/DEVELOPMENT_NETWORK.md), [CONTRIBUTING.md](CONTRIBUTING.md), [COMMANDS.md §1.1](docs/implementation/COMMANDS.md#11-개발-절차-평소-uv-운영-조건-확인-docker)을 본다.

```bash
# 1. 의존성 동기화 및 개발 설정 초기화
uv sync --extra dev --extra stealth --extra audio --extra ko
./cb-manuscript dev init

# 2. 개발 서버 (.env 위에 .env.dev를 겹치고, 데이터는 .dev/data 사용)
CLAIRE_INJECT_HOST=127.0.0.1 CLAIRE_INJECT_PORT=8766 CLAIRE_DB_PATH=.dev/data/claire.db \
  uv run --env-file .env.dev claire serve-api   # http://127.0.0.1:8766/

# 3. CI 전체 검증 (구문, Compose 설정, Biome, uv.lock, ty 타입 검사, pytest)
bash ./scripts/ci.sh
```

---

### 2. 프로덕션 설치 (Production Install)

Docker가 있는 호스트에서 다섯 단계로 설치한다. TLS는 외부 리버스 프록시가 담당한다.

```bash
# 1. 설정: .env 생성 (인수 없이 실행하면 대화형 질문으로 입력)
./cb-manuscript init --fqdn claire.example.org --site-domain example.org \
  --usercontent-fqdn usercontent.example.org --non-interactive

# 2. 점검: Docker와 설정 검사
./cb-manuscript preflight

# 3. 설치: 이미지 빌드, DB 마이그레이션, 서비스 기동 및 1회용 설정 링크 출력
./cb-manuscript install
```

4. 외부 리버스 프록시가 두 호스트(`CLAIRE_FQDN`, `CLAIRE_USERCONTENT_FQDN`)의 HTTPS 요청을 `CB_API_BIND:CB_API_PORT`(기본 `127.0.0.1:8765`)로 `Host` 헤더를 유지한 채 전달하게 구성한다([EXTERNAL_ACCESS.md](docs/implementation/EXTERNAL_ACCESS.md)).
5. `install`이 출력한 **설정 링크**(`https://<CLAIRE_FQDN>/setup/link?token=…`)를 브라우저로 열어 관리자 USERNAME과 비밀번호를 지정한다.

설정 링크는 1회용이며 1시간 뒤 만료된다. 만료 또는 분실 시 새 링크를 생성한다. 새 링크 생성 시 기존 링크는 무효화된다.

```bash
./cb-manuscript app setup-link
```

새 서버는 **네트워크 모드**(다중 계정, 초대 가입)로 시작하며 계정이 생성한 HTML을 분리 서빙하는 usercontent 호스트를 요구한다. 단일 사용자 서버는 설치 후 관리자가 `/admin/server`에서 싱글 모드로 전환한다(멤버 계정이 없을 때만 전환 가능).

설치 후 운영 명령:

```bash
./cb-manuscript update             # 최신 소스 반영, DB 마이그레이션, 서비스 재기동
./cb-manuscript status             # 서비스 상태
./cb-manuscript logs -f api        # 서비스 로그
./cb-manuscript app health         # 애플리케이션 상태 진단
./cb-manuscript backup             # 데이터 백업
./cb-manuscript app reset-password --username alice --generate  # 계정 로컬 비밀번호 재설정
```

명령 전체는 [COMMANDS.md](docs/implementation/COMMANDS.md), 운영 절차는 [OPERATIONS.md](docs/implementation/OPERATIONS.md)를 본다.

---

## 주요 CLI 명령어

운영 호스트에서는 `./cb-manuscript app <command>`, 로컬 개발 환경에서는 `uv run claire <command>` 형태로 `claire` CLI를 실행한다.

| 명령어 | 설명 |
| :--- | :--- |
| `claire ingest` | 단일 웹 페이지, 영상(자막/STT), PDF 또는 텍스트 수집 및 구조화 |
| `claire search` | 하이브리드 검색 (BM25 전문 색인 + 임베딩 유사도 + 그래프 확장) |
| `claire reprocess` | 요약, 상세, 그래프, 포맷 등 파생 데이터 일괄 재처리 |
| `claire kb` | 개인·공유 지식 베이스 파티션 관리 (`list`, `define`, `update`, `delete`, `reset`) |
| `claire theme` | 주제별 지식 베이스 컬렉션 테마 관리 (`list`, `judge`, `rename`, `pin`, `merge`) |
| `claire tbox-reconcile` | 선언적 TBox 대칭·유한 추이·모순 재조정 (기본 dry-run) |
| `claire doc-merge` | 비파괴 문서 병합 후보 점검 및 병합·분리 관리 |
| `claire alias-correction` | 엔티티 별칭 충돌 탐지 및 교정 |
| `claire audit` / `doctor` | 지식그래프·DB 무결성·오염 잔재·툼스톤 감사 및 수복 (`--heal`) |
| `claire health` / `queue` | DB·인박스·비동기 큐(`inbox`, `refresh`, `expand`) 상태 진단 및 조회 |
| `claire server check` | 네트워크 모드(`--network`, G1–G9) 및 연합(`--federation`, GF1–GF20) 준비 점검 |
| `claire export-graph` / `import-graph` | 그래프 데이터 번들(`.tar.zst`) 내보내기 및 가져오기 |
| `claire support-bundle` | RCA 및 문제 해결용 zstd 압축 Support Bundle 생성·조회·정리 |

기여(`contribute`), 피드(`feeds`), 플러그인(`plugin`), 프로바이더(`providers`), 연합·미디어 유지보수(`federation`, `media`) 등 전체 명령과 옵션은 `uv run claire --help` 및 [docs/implementation/COMMANDS.md](docs/implementation/COMMANDS.md)를 참조한다.

---

## 프로젝트 구조

```text
claire-bible/
├── src/bible/                # 순수 렌더링·UI 엔진 — AsciiDoc AOT(adoc/), 공통 크롬·번들(web/, templates/), 9-모듈 그래프 엔진(static/js/graph/), UI 스타일(static/css/styles/) [claire import 금지]
├── src/claire/               # 도메인 코어 — 적재(ingest/), 추출·온톨로지(extract/, ontology/), 확장(expand/), 검색(retrieval/), 저장(store/), 계정·협업·API(accounts/, collaboration/, api/), 알림(notifications/), 연합·피드(federation/, feeds/), 플러그인 호스트·SDK(plugin_host/, plugin_sdk/), 봇·운영(telegram/, ops/, cli.py) [bible import 금지]
├── src/claire_bible/         # 조합 루트 — 포트 연결(bootstrap.py), CLI·웹 진입점, 페이지 하이드레이션
├── plugins/                  # 서버 적재 어댑터 플러그인 (ingest_adapter/, project.lock)
├── agent_clients/            # 공식 AI 에이전트 플러그인 소스 (common/, clients/antigravity/, clients/claude/, clients/codex/)
├── sidecar/fedify/           # Deno 기반 Fedify ActivityPub 연합 사이드카
├── sidecar/media/            # 격리 미디어 처리 데몬
├── ops/                      # 호스트 운영 도구(cb_manuscript.py), edge/ 리버스 프록시, 외부 프로브
├── docs/                     # 원칙(PRINCIPLES.md), 목표(GOALS.md), 구현 정본(implementation/), 설계(design/)
├── scripts/                  # CI 게이트(ci.sh), E2E 러너(e2e.sh), Biome 설치기(install_biome.sh), 에이전트 마켓플레이스 빌더, 엔트리포인트
├── tests/                    # pytest 단위·통합·계약·문서 정합성 테스트
├── e2e/                      # Playwright 기반 브라우저 E2E 테스트
├── data/                     # 런타임 DB(claire.db, client.db, auth/auth.db, fedify/fedify.db) 및 설정
├── cb-manuscript             # 호스트 운영·배포 래퍼 스크립트
├── pyproject.toml            # 패키지 명세, 의존성 및 ty 타입 검사 설정
├── docker-compose.yml        # 프로덕션 서비스(api, bot, refresh, recover, expand, fedify, media, edge)
└── docker-compose.dev.yml    # 개발용 Docker Compose 오버레이
```

---

## 주요 문서

- [기여 가이드 (Contributing)](CONTRIBUTING.md): MIT 라이선스, 외부 PR·이슈 정책(DCO 미사용, 메인테이너 무의무·무보증, 향후 재라이선스 권한 안내) 및 개발·테스트 규약
- [개발 환경 가이드](docs/implementation/DEVELOPMENT_ENVIRONMENT.md) · [개발 네트워크](docs/implementation/DEVELOPMENT_NETWORK.md): `uv`, Biome, CI 게이트, Docker 개발 스택 및 2서버 연합 개발 네트워크(`devnet`)
- [문서 구조 안내](docs/README.md): 전체 문서 체계(`implementation/`, `design/`, `ideas/`) 및 정합성 검사 규칙
- [프로젝트 원칙](docs/PRINCIPLES.md): 구현 변경에도 유지되는 불변 원칙
- [구현 상태 및 제약](docs/implementation/IMPLEMENTATION_STATUS.md): 현재 알려진 제약, 보류 결정, 테스트 기준선
- [그래프 엔진](docs/implementation/GRAPH_ENGINE.md): 9-모듈 `SceneSpec` 엔진, 5-렌즈, 서버 3계층 지능 캐시, `Thought Trail`
- [웹 작업 공간](docs/implementation/WEBUI.md) · [UI 스타일](docs/implementation/UI_STYLES.md) · [고유 주소](docs/implementation/PERMALINKS.md): 앱 바, 엔티티 작업 공간, 플러그인형 UI 스타일, Silvercord·엔티티 주소 체계
- [CLI 명령어 레퍼런스](docs/implementation/COMMANDS.md): `cb-manuscript` 및 `claire` 전체 명령어 설명서
- [REST API 및 MCP 가이드](docs/implementation/API_AND_MCP_GUIDE.md): `/api/v1/*` HTTP API, RBAC, OAuth 2.1, MCP 및 에이전트 플러그인 연동 (`/reference` 대화형 Scalar API 레퍼런스, [OpenAPI 3.1 YAML](docs/implementation/openapi.yaml))
- [계정 및 통합 콘솔](docs/implementation/ACCOUNTS.md): 계정 수명주기, IdP, `/account/*`·`/settings/*`·`/admin/*`·`/laboratory/*`·`/support/*` 콘솔
- [ActivityPub 연합](docs/implementation/FEDERATION.md) · [지식 연합](docs/implementation/KNOWLEDGE_FEDERATION.md): Fedify 사이드카, 원격 읽기·상호작용, 서버 간 공유 지식 연합
- [알림 및 PWA 웹 푸시](docs/implementation/NOTIFICATIONS.md): 연계 요청 알림, Web Push(VAPID), 서비스 워커
- [운영 명령 경계](docs/implementation/OPERATIONS.md): 호스트 배포, 백업·복원 및 서비스 수명주기

---

## 라이선스

이 프로젝트는 [LICENSE.md](LICENSE.md)에 명시된 MIT 라이선스 조건을 따른다.

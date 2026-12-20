# Claire Bible — 공개 아키텍처 개요

기준 커밋: `e4aa3d10` (2026-12-19; `claire.db` v95, `client.db` v26, `auth.db` v12). §2 저장소 스키마 버전·추출·온톨로지, §3 중복·병합 정책, §4 인증 및 외부 접속 경계를 현재 코드와 대조했다. 나머지 절은 대조하지 않았다.

관련 문서: [GOALS.md](../GOALS.md), [sample.md](../../sample.md), [외부 접속 설계](EXTERNAL_ACCESS.md)

## 1. 처리 흐름

```text
Telegram / CLI / local API
          ↓
입력 분류와 원문 보관
          ↓
Fetcher → 정규화 → 중복 확인
          ↓
구조화 추출 → 엔티티 해소 → 관계 검증
          ↓
SQLite 정본 + FTS + vector + detail HTML
          ↓
검색 / 그래프 UI / 종합 / 공유 / 신디케이션
```

모든 진입점은 `IngestService`를 공유한다. 입력 경로마다 별도 적재 로직을 만들지 않아 동일한 정규화·중복 제거·복구 정책을 적용한다.

## 2. 주요 구성요소

### 입력과 수집

- `src/claire/telegram/`: 텔레그램 long-polling 슈퍼바이저(`supervisor.py`), 봇 핸들러(`bot.py`), 토큰 검증(`api.py`)
- `src/claire/cli.py`: 적재·검색·운영 명령 (`src/claire_bible/cli.py`가 포트 연결 후 위임)
- `src/claire/api/server.py`: 루프백 기본 로컬 API와 웹 UI (`src/claire_bible/web/app.py`가 포트 연결 후 `create_app` 위임)
- `src/claire/ingest/router.py`: URL·공유 텍스트·파일·메모 분류
- `src/claire/ingest/fetchers/`: 웹, 리다이렉트, YouTube, X, 텍스트, PDF, 영상 등 fetcher. 정본: [INGESTION.md](INGESTION.md)

Fetcher는 URL, canonical URL, 제목, 작성자, 시각, 원문, 소스 종류와 콘텐츠 해시를 포함하는 정규화된 `Document`를 반환한다. 네트워크 입력은 허용 프로토콜과 목적지 정책을 통과해야 한다.

### 렌더링과 조합 루트

- `src/bible/adoc/`: AsciiDoc AOT HTML 렌더링, Markdown 내보내기, 미디어 URL 변환 (`claire`·`claire_bible` 미참조)
- `src/bible/slides/`: 슬라이드 전처리, Asciidoctor reveal.js 컴파일, HUD, 안내 페이지
- `src/bible/web/`, `src/bible/templates/`, `src/bible/static/`: UI 크롬, 파비콘, 메타데이터, 독립 HTML 번들 및 정적 자산
- `src/claire/core/ports.py`: 도메인 코어(`claire`)가 호출하는 아웃바운드 렌더러 포트 계약 (`DocumentRendererPort`, `SlideRendererPort`, `WebUIRendererPort`)
- `src/claire_bible/`: 조합 루트(`bootstrap.py`, `cli.py`, `web/app.py`, `web/pages.py`)로 `bible`과 `claire` 데이터를 연결한다

### 추출과 온톨로지

- `src/claire/extract/`: mock·Gemini provider, 구조화 추출, 엔티티 해소, 관계 판정
- `src/claire/ontology/`: 엔티티·관계 모델과 domain/range 레지스트리

모델 출력은 닫힌 타입 집합을 우선 사용한다. 새 타입 제안은 별도 provisional 데이터로 보존하며, 관계는 저장 전에 허용 source/target 타입을 검증한다. 엔티티는 exact·alias·약어·임베딩 후보와 선택적 모델 판정을 조합해 기존 노드로 해소한다. [코드] 현재 동작의 정본: [EXTRACTION.md](EXTRACTION.md)

### 저장과 검색

- SQLite가 문서·엔티티·관계·inbox·큐의 정본이다.
- FTS5와 벡터 유사도를 RRF로 결합하고 그래프 이웃으로 검색 문맥을 확장한다.
- HTTP 검색은 owner·readonly에서 hybrid를 사용하고, 익명에서는 provider와 vector store를 참조하지 않는 FTS 전용 모드로 강제한다. 익명 summary는 항상 끄고 결과는 최대 20개로 제한한다.
- [코드] 벡터 검색은 저장된 임베딩의 brute-force cosine 검색만 구현되어 있다. `make_vector_store`는 sqlite-vec를 탐지만 하고 항상 brute-force 저장소를 쓴다.
- 단일 SQLite DB(`data/claire.db`, 스키마 v95, [SCHEMA_VERSIONING.md](SCHEMA_VERSIONING.md) 참고)에 모든 지식 베이스가 저장되며 `kb_id` 기반으로 논리적으로 격리된다. 계정·웹 인증·외부 IdP 상태는 `data/auth/auth.db`(스키마 v12), 연합 클라이언트·원격 읽기는 `client.db`(스키마 v26)에 분리 저장한다.
- 과거 지원되던 Obsidian Vault 동기화 서브시스템은 영구 제거되었으며, SQLite DB의 `raw_text` 및 사전 컴파일된 `detail_html`이 단일 정본 역할을 수행한다.

### 백그라운드 작업

- recover loop: 일시 실패를 지수 백오프로 재처리하고 영구 실패를 구분한다.
- refresh loop: 오래되거나 빈약한 문서를 원래 ID로 다시 수집한다.
- expand loop: 자동 확장 대기열의 문서에서 링크를 선별하고, 확장 게이트를 통과한 링크를 적재한다(깊이 1).

## 3. 중복과 병합 정책

1. 동일 canonical URL은 기존 문서를 갱신한다.
2. 동일 콘텐츠 해시는 중복 문서 생성을 막는다.
3. 링크 확장(`EXPANSION.md`)의 동일 주제 출처 판정(`same_subject_merge`)은 현재 `"off"`(기본값) 또는 `"shadow"`(`same_subject_shadow` 기록) 모드만 동작하며 부모 문서로 병합하지 않는다. 중복·합본 문서 병합과 분리는 비파괴 문서 병합·분리(`DM1`–`DM8`, `claire.db` v70, `src/claire/store/document_merge.py`, [DATA_LIFECYCLE.md](DATA_LIFECYCLE.md) §5)가 담당하며 원문과 멤버 문서를 보존한다.
4. 병합 실패 시 원래 문서 스냅샷으로 복원한다.
5. [코드] 수집기는 저장 원문을 `CLAIRE_RAW_CHAR_BUDGET`(PDF는 `CLAIRE_PDF_MAX_EXTRACT_CHARS`) 상한으로 자르고, 절단 사실(`raw_truncated`, `orig_chars`, `raw_chars`)을 문서 메타데이터에 기록한다. `--full-content` 요청은 자르지 않는다. 모델 입력에는 별도 상한을 적용한다. 동일 주제 출처 병합은 합친 원문을 자르지 않는다.
6. 데이터 수명주기는 `.env`(`CLAIRE_DATA_LIFECYCLE`, `CLAIRE_ALLOW_PURGE`)에서 purgeable(기본값)과 append-only를 선택할 수 있다. 폐기된 레거시/오염 문서는 툼스톤(`purged_tombstones`) 등록 및 DB·디스크·그래프 연쇄 소각(`claire purge`)으로 완전히 배제할 수 있다.
7. 원문을 절단하여 적재 및 상세(detail) 작성 시, 절단되어 내용이 유실된 섹션은 상세를 작성하지 않는다(불완전한 섹션 배제 및 환각 방지).

현재 동작은 [EXPANSION.md](EXPANSION.md)(링크 확장과 병합)와 [INGESTION.md](INGESTION.md) §7(저장 원문 상한과 모델 입력 상한)에 있다. 설계 이유는 [EXPANSION_DESIGN.md](../design/EXPANSION_DESIGN.md), [DATA_LIFECYCLE_AND_PURGE_DESIGN.md](../design/DATA_LIFECYCLE_AND_PURGE_DESIGN.md), [INGESTION_INTEGRITY_AND_POLLUTION_CONTROL_RESEARCH.md](../design/INGESTION_INTEGRITY_AND_POLLUTION_CONTROL_RESEARCH.md)에 있다.

## 4. 인증과 외부 접속

- API는 기본적으로 `127.0.0.1`에만 공개한다.
- 쓰기·모델 비용 발생 경로는 작업 범위에 따라 `owner` 세션·토큰 또는 OAuth 2.1 `write` 범위 토큰을 요구한다(`src/claire/api/security.py::ROUTE_POLICY`, `src/claire/api/oauth.py`). `write` 범위 OAuth 2.1 토큰은 `/mcp`의 `extract_submit`·`contrib_submit`과 `/api/v1/*`의 `write` 경로(개인 KB 적재·세계관 판정·기여·에이전트 추출 커밋 등)를 호출할 수 있으며(에이전트 클라이언트 토큰의 서버 측 LLM 추출 경로 호출은 `403 agent_client_provider_refused`로 차단), 계정 관리·관리자·큐레이션·파괴적 수명주기 경로는 `owner` 범위를 요구한다.
- `readonly` 토큰과 읽기 전용 세션은 쓰기 경로를 통과할 수 없다.
- 익명 읽기 허용 여부는 전역 환경변수(`CLAIRE_ANONYMOUS_READONLY`는 스키마 v48에서 퇴역)가 아니라 지식베이스별 `knowledge_bases.is_public`과 계정 `profile_public`(네트워크 모드)으로 제어한다. 비공개 지식베이스와 숨김 문서(`hidden=1`)는 익명 읽기 계층에서 제외되며 미인증·권한 부족 요청은 존재 은닉을 위해 `404`를 반환한다.
- 익명 읽기는 owner 쓰기를 비활성화하지 않는다.
- 보장 경계는 API 기동이 끝난 뒤의 익명 HTTP 요청이다. 이 요청은 영속 데이터를 변경하거나 provider 비용을 유발하지 않는다. API 시작 migration과 별도 worker, Telegram bot, CLI의 쓰기는 이 보장 범위 밖이다.
- 문서 공유 토큰은 전체 세션 토큰과 분리하고 단일 문서에만 권한을 부여한다.
- 외부 접속은 VPN 또는 인증 프록시를 우선하고, 익명 읽기를 켠 경우에도 TLS, exact Host, backend 방화벽과 검색 rate limit을 적용한다.

실제 호스트명, 계정, 포트와 공개 URL은 `.env` 또는 실행 환경에서만 설정한다.

## 5. 컨테이너 수명주기

호스트 운영 진입점은 `cb-manuscript`, 컨테이너 내부 애플리케이션 진입점은 `claire`로 분리한다. 운영 Compose와 개발 overlay는 서로 다른 project 이름·데이터 경로를 사용하며 고정 `container_name`에 의존하지 않는다.

설치는 `config → build → migrate → up → liveness`, 업데이트는 `fast-forward source → build → stop writers → migrate → up → liveness` 순서로 실행한다. 새 이미지 build 전에는 기존 서비스를 중지하지 않는다. SQLite migration은 one-off 컨테이너 하나에서만 명시적으로 수행한다.

원격 배포는 `.env.deploy`의 접속 정보로 소스를 전송한 뒤 원격의 `cb-manuscript`를 호출하는 호환 계층이다. `.env`의 runtime 설정과 SSH 설정은 섞지 않는다. 서버 백업·복원도 `cb-manuscript`가 writer 정지, 검증, component rollback 순서까지 소유한다.

## 6. 검증 전략

- `scripts/ci.sh`: 셸/Python 구문, 운영·개발 Compose, lock 파일, 타입 검사(ty), 전체 pytest 검사
- 단위 테스트: 라우팅, canonicalization, 스키마 마이그레이션, 인증과 큐 상태 전이
- 통합 테스트: 같은 `IngestService`를 통한 적재·갱신·복구
- 합성 replay: `sample.md`의 공개 입력을 로컬 API에 순차 전송
- 모델 평가: 고정된 공개 fixture로 엔티티 해소·병합·요약의 기대 조건 확인

`replay.jsonl` 같은 실행 로그는 생성물이며 버전 관리하지 않는다.

## 7. 저장소 데이터 경계

다음 항목은 공개 저장소에 포함하지 않는다.

- `.env`와 파생 환경 파일
- `data/`, `vault/`, `research/`
- 재생·배포·운영 로그
- 실제 사용자 메시지, 열람 목록과 운영 DB 식별자
- 실제 배포 계정, 주소, SSH 설정과 서비스 URL

공개 문서와 테스트에는 `example.com`, 합성 ID, 공개 표준 문서 또는 명시적인 테스트 fixture만 사용한다.

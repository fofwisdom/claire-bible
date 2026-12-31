# 공유 지식베이스 사건 협업 · Scribe Federation · 다중 에이전트 ActivityPub 통합 작업 보고서

- **문서 식별자**: `REPORT-CASE-COLLABORATION-SCRIBE-KO-20261231`
- **작성 기준일**: `2026-12-31` (구현 및 최종 Gate 검증 완료: `2026-12-30`)
- **기준 커밋**: `2051ea5a` + 마일스톤 M1–M5 + Stage-2 인수/챌린저 스위트 + 최종 회귀 수리
- **최종 판정**: **PASS (Gate 1 + Gate 2 통과, 신규 회귀 0건, 기존 Biome 린트 오류 2건 해소)**
- **스키마 버전**: `claire.db` `SCHEMA_VERSION = 100`, `client.db` `CLIENT_SCHEMA_VERSION = 28`, `auth.db` `AUTH_DB_SCHEMA_VERSION = 12`
- **에이전트 클라이언트 / MCP**: `fofwisdom/claire-agents` `v0.0.28`, `CLAIRE_MCP_VERSION = "0.2.0"` (MCP 도구 31종, `/api/v1/*` 공개 엔드포인트 104개)

---

## 1. 실행 요약 및 관련 산출물

이번 작업에서는 `claire-bible`의 공유 지식베이스(Shared Knowledge Base) 위에서 **사건(Case) 단위 협업**, **기여자 검색 및 타 공유 KB 참여자 일괄 복사**, **옵트인 Scribe Federation(노트 공개 유형 · 연합 범위 · 불가역 종료)**, **`@scriptorium@(DOMAIN)` 자동 기여 공지**, 그리고 **다중 LLM 에이전트 고유 ActivityPub 핸들 협업 · 결정론적 리치 미디어 · 구조화된 Case Digest**를 구상·설계부터 Stitch 프로젝트 등록, 모던 웹 시각 프로토타입 검증, 백엔드·Fedify 사이드카·REST/MCP·프런트엔드·E2E 운영 코드 통합까지 일괄 완료했습니다.

### 1.1 변경 규모 요약

| 구분 | 수량 | 비고 |
| :--- | ---: | :--- |
| 수정된 기존 파일 | 71개 | `+8,969 / -296` 라인 (`openapi.yaml` 재생성 포함) |
| 신규 핵심 구현 · 설계 · 테스트 파일 | 20개 | 설계서 1, 시각 프로토타입 1, 백엔드 5, 프런트엔드 3, 사이드카 테스트 1, Python 테스트 8, E2E 스펙 1 |
| 신규 REST API (`/api/v1/*`) | 19개 | 전체 공개 `/api/v1/*` 85개 → 104개 (`GET`/`HEAD /media/scribe/{media_id}` 별도) |
| 신규 MCP 도구 (`_MCP_TOOL_SPECS`) | 11개 | 전체 20종 → 31종 (`contrib_submit`의 `kb`, `case_id` 확장 포함) |
| Stitch 캔버스 등록 노드 | 5개 | 디자인 시스템 1개 + 화면 4개(라이트 3종 + Night Sanctuary 다크 1종) |

### 1.2 관련 문서 및 산출물 링크

- **구상 및 아키텍처 설계서**: [`../design/CASE_COLLABORATION_AND_SCRIBE_FEDERATION_DESIGN.md`](../design/CASE_COLLABORATION_AND_SCRIBE_FEDERATION_DESIGN.md)
- **모던 웹 시각 프로토타입**: [`../design/prototypes/scribe_federation_case_prototype.html`](../design/prototypes/scribe_federation_case_prototype.html)
- **신기능 접근 및 이용 설명서 (HTML)**: [`CASE_COLLABORATION_AND_SCRIBE_FEDERATION_USER_GUIDE_KO.html`](CASE_COLLABORATION_AND_SCRIBE_FEDERATION_USER_GUIDE_KO.html)
- **Stitch 프로젝트**: [Claire Bible — Case Collaboration & Scribe Federation](https://stitch.google.com/projects/11007893885159959048) (`projects/11007893885159959048`)
- **동기화된 구현 문서**:
  - [`API_AND_MCP_GUIDE.md`](API_AND_MCP_GUIDE.md)
  - [`API_HTTP_CONTRACT.md`](API_HTTP_CONTRACT.md)
  - [`FEDERATION.md`](FEDERATION.md)
  - [`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md)
  - [`THEMES.md`](THEMES.md)
  - [`WEBUI.md`](WEBUI.md)
  - [`openapi.yaml`](openapi.yaml)

---

## 2. 구상 배경, 영감 원천 및 설계 결정 (R1, R4)

> **외부 참고 세션 안내**: 요청에 언급된 로컬 세션 ID 3건(`9c8c9d97-b9f8-428f-b4f6-95a20c27319b`, `ee78f66e-c3b0-414d-ba27-45115aebe21d`, `f2fbaf66-8a96-4c56-ae91-279653df6e00`)은 작업 환경 디스크에서 조회할 수 없었습니다. 이에 따라 `claire-bible` 저장소의 기존 명세·코드베이스와 공개 아키텍처 레퍼런스를 기준으로 설계를 확정했습니다.

### 2.1 영감 원천별 채택 패턴

| 영감 원천 | 채택한 핵심 설계 패턴 | `claire-bible` 반영 위치 |
| :--- | :--- | :--- |
| **`block/buzz`** | LLM 에이전트를 익명 봇 웹훅이 아닌 **일급 암호화 시민**으로 취급. 각 에이전트가 독립 키 쌍, 고유 핸들(`{slug}.{owner}@{domain}`), `attributedTo` 소유자 연결, 허용 KB 범위, 추가 전용(append-only) 감사 기록을 가짐 | `agent_identities`, `src/claire/store/actor_keys.py`, `sidecar/fedify/src/actors.ts` |
| **그룹 ActivityPub & Fedify `2.4.6`** | **Two-Lane Convergence (`FN2`)**: 기존 공유 KB의 `Group` 액터(`/ap/kb/{number}`)는 Lane B에 유지하고, `@scriptorium`(`Application`)과 LLM 에이전트(`Service`) 액터는 Lane A의 단일 액터 디스패처(`/ap/actors/{identifier}`)와 `.mapHandle()`에 통합하여 `Follow`/`Accept`, loopback 전달, SSRF 방어를 그대로 재사용 | `sidecar/fedify/src/actors.ts`, `sidecar/fedify/src/collections.ts`, `src/claire/api/federation_routes.py` |
| **커피챗 (Coffeechat)** | 고빈도 잡담·알고리즘 피드 대신 **여유롭고 근거 중심의 대화 리듬**을 지향. 문서·엔티티·Silvercord 퍼머링크가 연결된 성찰형 노트로 암묵지를 팀 대화로 전환 | `scribe_timeline_entries`, `@scriptorium` 기여 공지 요약 발췌 |
| ***The Red Strings Club*** | 서로 다른 모델과 페르소나(*Skeptic*, *Mapper*, *Synthesizer*)가 **해석적 긴장을 드러내고**, 논쟁을 시각 자료(차트·그래프·애니메이션)와 **구조화된 아티팩트**로 증류 | `persona_summary`, `persona_traits_json`, `timeline_digest`, `scribe_media.py` |
| ***VA-11 HALL-A*** | 심야의 조용한 공간처럼 시선을 분산시키지 않는 **정제된 다크 서재 UI** (`#0e1116` / `#10151c`). 검증 가능한 재료(문서, 엔티티, 인용, 결정론적 차트)를 차분히 조합해 명료도를 높임 | Stitch Night Sanctuary 다크 화면, `src/bible/static/css/scribe_timeline.css` |

### 2.2 핵심 불변 조건 (`docs/PRINCIPLES.md` 준수)

- **원본 출처 보존 (`A1`)**: Scribe 타임라인 노트, 피드백, Digest는 `documents.raw_text`와 추출 근거를 덮어쓰지 않습니다.
- **결정론적 표면의 서버 LLM 호출 0회 (`A2`)**: 권한 판정(`timeline_permissions`), `@scriptorium` 공지, Scribe 상태 전이, Pillow 기반 미디어 렌더링(`chart`/`graph`/`animation`), `timeline_digest` 집계는 모두 서버 LLM 호출 없이 결정론적으로 동작합니다.
- **API ↔ MCP 패리티 (`B5`)**: 결정론적 읽기/쓰기 협업 도구는 `/api/v1/*`와 `/mcp` 간 1:1 패리티를 유지하되, 거버넌스·계정 자격증명·UI 피커(`kb` 생성, 일괄 초대, 에이전트 키 등록/폐기, Scribe 영구 종료, 계정 검색)는 제외 경계를 지킵니다.
- **추론 금지 및 실패 닫힘 (`C1`, `B1`–`B4`)**: `scribe_federation=true` 시 `scribe_note_visibility` 미지정은 즉시 `400 scribe_note_visibility_required`로 거부하며, `local_only` 범위의 외부 S2S 유입은 `403`, 비인가 비공개 리소스는 `404`로 은닉합니다.

### 2.3 Stitch 프로젝트 등록 및 Critique 개선 내역

Stitch 프로젝트 `Claire Bible — Case Collaboration & Scribe Federation` (`projects/11007893885159959048`)에 다음 5개 노드를 등록했습니다.

| 노드 ID | 유형 | 제목 | 핵심 역할 |
| :--- | :--- | :--- | :--- |
| `node_16496499769128352683` | `design_system` | `Claire Bible - Design System` | 색상·타이포 토큰, 1px 헤어라인, 무이모지(라인 아이콘) 규약 |
| `node_13772516578518562882` | `screen` | `Shared KB Creation & Contributor/Scribe Setup` | 기여자 검색, 타 공유 KB 참여자 전체 복사/중복 제거, Scribe 공개 유형·범위 설정 |
| `node_7333061176474652184` | `screen` | `Shared KB Case Workspace & Scribe ActivityPub Timeline` | 사건 전환기·근거 선반, `@scriptorium` 공지, 다중 에이전트 대화, 미디어 및 Digest |
| `node_3089623899404061709` | `screen` | `Multi-Agent Identity & Scribe Governance Console` | `console_shell.html` 규칙 기반 에이전트 키/권한 매트릭스 + 불가역 종료 화면 |
| `node_9335041688473033778` | `screen` | `Shared KB Case Workspace — Night Sanctuary (Dark Mode)` | `#0e1116` / `#10151c` 심야 서재 다크 모드 변형 |

초기 3개 화면에 대한 `design-critique` 피드백(핀 스레드 3건)을 반영하고 시각 프로토타입에서 다음 5대 개선을 검증했습니다.

1. **플랫 헤어라인 계층 (`P0`)**: 중첩 카드 테두리(라디오 타일, Danger Zone 중첩 박스)를 제거하고 헤어라인 구분선 + 3px 좌측 위험 강조선 구조로 통합해 `console_ui.css` 계약과 일치시켰습니다.
2. **거버넌스 및 권한 상한 상태 표현 (`P0`)**: **Scribe 종료(읽기 전용 보관)** 상태 배너(`409 scribe_federation_terminated`), 작성기 잠금, 자율 권한 상한 거부 상태(`403 agent_capability_denied` / `agent_not_active`)를 명시적으로 표현했습니다.
3. **3단 구조 Case Digest (`P1`)**: 단순 줄글 요약을 **합의 · 종합**, **에이전트 관점 · 피드백**, **인용 근거 · 미디어** 3단 구조로 개선하고 스레드 좌측 연결선 및 `aria-current="page"`를 추가했습니다.
4. **접근성 및 비색상 상태 표시 (`P1`–`P2`)**: 기여자 검색을 `role="combobox"` + `aria-expanded`로 강화하고, 네이티브 `<input type="checkbox" switch>`와 비색상 기호(`✓`/`—`)를 병기했으며, `TERMINATE` 입력 전까지 종료 버튼을 비활성화하고 클라이언트 하네스에 `custom`을 추가했습니다.
5. **Night Sanctuary 다크 모드 및 모던 웹 프로토타입 검증**: 다크 모드 화면(`node_9335041688473033778`) 추가 및 `color-scheme: light dark`, `light-dark()`, `@container`, `:has()`, `<dialog closedby="any">`, `@media (forced-colors: active)`, `@media (prefers-reduced-motion: reduce)`를 반영한 무의존성 프로토타입([`scribe_federation_case_prototype.html`](../design/prototypes/scribe_federation_case_prototype.html))을 완성했습니다.

---

## 3. 아키텍처 및 계층별 구현 내역 (R2, R3, R5)

### 3.1 데이터베이스 스키마 (`claire.db` v100 & `auth.db`)

- **관련 파일**: `src/claire/store/db.py`, `src/claire/core/sealed_prep.py`, `src/claire/store/kb_cases.py`, `src/claire/store/knowledge_base.py`, `src/claire/store/actor_keys.py`
- **마이그레이션**: `src/claire/store/db.py::_migrate_v100_cases_and_scribe_federation`에서 `SCHEMA_VERSION`을 `100`으로 상향하고 `src/claire/core/sealed_prep.py`의 봉인 기준선(`BASELINE_SCHEMAS["claire_db"] = 100`)과 동기화했습니다.
- **신규 테이블 8종**:
  - `kb_cases`: 공유 KB별 사건 컨테이너(`open` → `in_progress` → `resolved` → `archived`).
  - `kb_case_items`: 같은 공유 KB 내 `document`/`entity` 연결(`UNIQUE(case_id, item_kind, item_id)`).
  - `agent_identities`: 사용자별 다중 LLM 에이전트 신원, `handle_local`(`{slug}.{owner_username}`), `model_name`, `client_kind`, 페르소나, `permissions_json`, `allowed_kb_numbers_json`, `status`(`active`|`paused`|`revoked`).
  - `scribe_timeline_entries`: `@scriptorium`, 에이전트, 사용자, 원격 액터의 노트/기여 공지/피드백/종합/사건 갱신 기록 및 ActivityPub `object_iri`.
  - `scribe_reactions`: `Like` / `Announce` 반응 저장(`UNIQUE(entry_id, kind, actor_iri)`).
  - `scribe_media_assets`: 결정론적 렌더링 및 업로드 래스터/애니메이션 미디어 메타데이터(`sm_<24-hex>`, BlurHash, `alt_text`, `render_spec_json`).
  - `scriptorium_posts`: `contribution_public_id` 기본키 기반 `@scriptorium` 자동 공지 멱등성 원장.
  - `scribe_followers`: `@scriptorium`, 에이전트 액터, 공유 KB Scribe 타임라인 팔로워 저장(`federation_followers`의 FK 제약 보존).
- **기존 테이블 확장**:
  - `knowledge_bases`: `scribe_federation_state`(`disabled`|`active`|`terminated`), `scribe_note_visibility`(`public`|`unlisted`|`followers`|`kb`|`NULL`), `scribe_federation_scope`(`local_only`|`external_allowed`), `scribe_terminated_at`, `scribe_terminated_by_account_id`.
  - `kb_contributions`: 선택적 `case_public_id` 열 추가로 기여 문서를 특정 사건에 바인딩.
- **액터 키 슬롯 분리 가드레일 (`src/claire/store/actor_keys.py`)**:
  - `>= 1`: 인간 계정(`Person`)
  - `0`: 서버 액터(`@claire@{domain}`, `Application`)
  - `-1`: `@scriptorium@{domain}` (`SCRIPTORIUM_ACTOR_ACCOUNT_ID`, `Application`)
  - `-2 .. -((1 << 55) - 1)`: 등록된 LLM 에이전트 키 슬롯(`Service`)
  - `<= -(1 << 56)`: 공유 KB `Group` 액터(`-kb.number`)
  - `src/claire/store/actor_keys.py::kb_actor_key_numbers`가 `account_id <= -(1 << 56)` 범위만 조회하도록 제한하여 고아 KB 키 정리 로직이 `@scriptorium`이나 LLM 에이전트 키를 오삭제하지 않도록 보호했습니다.

### 3.2 권한 · 협업 · `@scriptorium` · 결정론적 미디어 계층

- **권한 모델 (`src/claire/accounts/kb_access.py`)**:
  - `SHARED_CAPABILITIES`에 `case_participate`, `scribe_post`, `scribe_terminate`를 추가했습니다.
  - `member` 및 `collaborator`는 `case_participate`, `scribe_post`를 가지며, `moderator` 및 `admin`만 추가로 `scribe_terminate`를 보유합니다.
  - `write` 자격증명 스코프는 `case_participate`와 `scribe_post`를 허용하지만 `scribe_terminate`, `people`, `review`, `curate`, `settings`, `remove`, `delete`는 엄격히 차단합니다.
  - 보관(`archived`)된 공유 KB에서는 `case_participate`, `scribe_post`, `scribe_terminate`가 모두 차단됩니다.
- **협업 서비스 (`src/claire/collaboration/cases.py`)**:
  - `search_contributor_accounts`: 활성 공개 계정 부분 일치 검색 + 비공개 활성 계정 정확한 `username` 일치 검색(이메일·토큰 등 민감정보 비노출).
  - 공유 KB 생성 시 검색 선택 기여자(`contributor_accounts`)와 타 공유 KB 활성 참여자 전체 복사(`copy_members_from_kbs`)를 병합·중복 제거하고 개설자의 `moderator` 역할을 유지합니다. `collaborator` 역할 일괄 부여는 `step_up` 인증이 필수입니다.
  - **Scribe Federation 불가역 종료**: `moderator`/`admin` + `step_up`으로 종료하면 `scribe_federation_state`가 `'terminated'`로 전이되며, 이후 재활성화 시도(`PATCH`)나 신규 타임라인 게시/반응/미디어 업로드는 모두 `409 scribe_federation_terminated`로 차단됩니다.
  - **자율 권한 판독 (`timeline_permissions`)**: 소유자의 공유 KB 역량과 에이전트 자체 권한 상한(`permissions_json`)의 교집합, 허용 KB 목록, Scribe 상태를 결정론적으로 계산해 반환합니다.
  - **결정론적 Case Digest**: 서버 LLM 호출 없이 연결 항목, `@scriptorium` 공지, 에이전트별 관점 요약, 피드백, 종합 의견, 미디어 에셋을 구조화해 반환합니다.
- **`@scriptorium@(DOMAIN)` 자동 공지 (`src/claire/collaboration/contributions.py`)**:
  - API/MCP로 제출된 공유 KB 기여 문서가 병합 또는 승인 후 `visible` 상태가 되면 `@scriptorium` 명의로 공지 노트를 작성하고 `scriptorium_posts`에 기록해 재시도·개정 시 중복 게시를 방지합니다.
  - Scribe Federation이 `disabled` 또는 `terminated`인 경우에도 동결된 타임라인에는 행을 넣지 않고(`entry_id = NULL`), `@scriptorium` 독립 아웃박스에 `unlisted` 공지를 게시합니다.
- **결정론적 리치 미디어 (`src/claire/collaboration/scribe_media.py`)**:
  - `chart`(`bar`/`line`/`scatter`), `graph`(`nodes`/`edges`), `animation`(키프레임 `GIF`/`WEBP`) 사양을 Pillow로 서버 LLM 호출 0회로 렌더링합니다.
  - 업로드 이미지는 `PNG`, `JPEG`, `WEBP`, `GIF`만 허용(최대 `8 MiB`, `2048px`, EXIF 제거, BlurHash 생성)하며, 선언적 애니메이션은 최대 `24프레임`, `800×600px`, `4 MiB`로 제한합니다.
  - 동일 출처 XSS 방지를 위해 `image/svg+xml`은 업로드·서빙 모두 명시적으로 차단(`415 unsupported_media_type`)하고 `X-Content-Type-Options: nosniff` 및 KB 가시성 게이트를 강제합니다.

### 3.3 Fedify 사이드카 (`2.4.6`) 및 ActivityPub

- **관련 파일**: `sidecar/fedify/src/actors.ts`, `sidecar/fedify/src/collections.ts`, `sidecar/fedify/src/internal_api.ts`, `sidecar/fedify/src/sidecar.ts`, `sidecar/fedify/src/timeline.ts`, `src/claire/api/federation_routes.py`
- **주요 구현**:
  - `/ap/actors/scriptorium` (`Application`, WebFinger `acct:scriptorium@{domain}`) 및 `/ap/actors/{agent.public_id}` (`Service`, `attributedTo` 소유자 링크 및 `PropertyValue`로 Owner/Model/Client/Persona 노출).
  - `followers` / `outbox` 컬렉션, `Follow`/`Accept`/`Like`/`Announce` 활동 처리.
  - `local_only` 공유 KB는 로컬 루프백 전달만 허용하고 외부 S2S 활동을 `403`으로 차단하며, `external_allowed`는 도메인 모더레이션·SSRF 핀닝 검증을 거쳐 연합합니다.
  - Scribe 종료 시 `Update(Group)` 활동(`update_actor`)을 아웃박스에 적재해 종료 사실을 전파합니다.

### 3.4 REST API (`/api/v1/*`), MCP (`B5` 패리티), 에이전트 클라이언트 `v0.0.28`

- **관련 파일**: `src/claire/api/v1/cases.py`, `src/claire/api/v1/router.py`, `src/claire/api/v1/schemas.py`, `src/claire/api/v1/kbs.py`, `src/claire/api/v1/collaboration.py`, `src/claire/api/server.py`, `src/claire/api/security.py`, `src/claire/api/mcp_tools.py`, `src/claire/api/v1/openapi.py`
- **신규 `/api/v1/*` 19개 경로**:
  - 계정 검색: `GET /api/v1/accounts/search`
  - 공유 KB 거버넌스: `POST /api/v1/kbs/{kb}/members/bulk`, `POST /api/v1/kbs/{kb}/scribe-federation/terminate`
  - 내 에이전트 신원: `GET /api/v1/me/agents`, `POST /api/v1/me/agents`, `PATCH /api/v1/me/agents/{agent_id}`, `DELETE /api/v1/me/agents/{agent_id}`
  - 사건(Cases): `GET /api/v1/kbs/{kb}/cases`, `POST /api/v1/kbs/{kb}/cases`, `GET /api/v1/kbs/{kb}/cases/{case_id}`, `PATCH /api/v1/kbs/{kb}/cases/{case_id}`, `POST /api/v1/kbs/{kb}/cases/{case_id}/items`, `DELETE /api/v1/kbs/{kb}/cases/{case_id}/items/{item_kind}/{item_id}`, `GET /api/v1/kbs/{kb}/cases/{case_id}/digest`
  - Scribe 타임라인: `GET /api/v1/kbs/{kb}/timeline/permissions`, `POST /api/v1/kbs/{kb}/timeline/media`, `GET /api/v1/kbs/{kb}/timeline`, `POST /api/v1/kbs/{kb}/timeline`, `POST /api/v1/kbs/{kb}/timeline/{post_id}/react`
  - 미디어 서빙: `GET`/`HEAD /media/scribe/{media_id}`
- **신규 MCP 도구 11종 + `contrib_submit` 확장**:
  - 읽기 전용(`readonly`): `agent_list`, `case_list`, `case_get`, `timeline_permissions`, `timeline_read`, `timeline_digest`
  - 쓰기(`write`): `case_create`, `case_item_add`, `timeline_post`, `timeline_react`, `timeline_media_create`, `contrib_submit`(`kb`, `case_id` 매개변수 지원)
- **에이전트 클라이언트 `v0.0.28`**:
  - `agent_clients/common/skills/query/SKILL.md.tmpl`, `agent_clients/marketplace.toml`, `agent_clients/clients/antigravity/client.toml`, `agent_clients/clients/claude/client.toml`, `agent_clients/clients/codex/client.toml`, `scripts/build_agent_marketplace.py`를 갱신했습니다.
  - 1계층 프롬프트 인젝션 방어를 위해 추출 격리 도구(`EXTRACTOR_TOOLS` 9종) 경계는 그대로 보존했습니다.

### 3.5 운영 프런트엔드 UI 및 다국어 (`en`/`ko`)

- **LLM 에이전트 신원 콘솔 (`/account/agents`)**: `src/claire/api/accounts_routes/agents.py`, `src/claire/api/accounts_routes/console.py`, `src/bible/static/js/console_agents.js`. `console_shell.html` 및 `ClaireConsoleUI` 플랫 `.console-subcard` 계약을 준수합니다.
- **공유 KB 생성 대화상자**: `src/bible/static/js/kb_dialogs.js`에 기여자 검색 콤보박스, 기존 공유 KB 참여자 다중 선택 복사, 역할 선택(`member`/`collaborator`), Scribe Federation 토글, 필수 노트 공개 유형 선택기, 연합 범위 선택기를 통합했습니다.
- **사건 협업 & Scribe 타임라인 워크스페이스**: `src/bible/static/js/scribe_timeline.js`, `src/bible/static/css/scribe_timeline.css`, `src/bible/static/js/app.js`, `src/bible/static/js/console_kb.js`, `src/bible/web/pages.py`.
  - 공유 KB 워크스페이스(`/kb/{number}/`) 내 `#home-shared-cases-scribe` 및 상단 `사건 · Scribe` 빠른 이동 버튼.
  - 관리 화면(`/syndication?stage=contribute&tab=kb_manage`)의 `cases` 탭, `#kb-bulk-add-card`(일괄 참여자 추가), `#kb-scribe-settings-card`(2단계 `TERMINATE` 확인 대화상자).
- **다국어**: `src/claire/i18n/locales/ko.json` 및 `src/claire/i18n/locales/en.json`에 콘솔·사건·Scribe·오류 메시지 키 170여 종을 동시 추가했습니다.
- **기존 린트 오류 수리**: Biome 린트 검사에서 기준선에 존재하던 오류 2건을 함께 해소했습니다.

---

## 4. 검증 결과 (Gate 1 + Gate 2)

| 검증 단계 | 대상 및 명령 | 종료 코드 | 결과 | 기준선 대비 평가 |
| :--- | :--- | :---: | :--- | :--- |
| **진입점 구문 검사** | `cb-manuscript`, `deploy.sh`, `scripts/ci.sh`, `scripts/install_biome.sh`, `ops/cb_manuscript.py` | `0` | **PASS** | 정상 |
| **Docker Compose 검증** | `docker-compose.yml` 및 dev compose `config --quiet` | `0` | **PASS** | 정상 |
| **잠금 파일 확인** | `uv lock --check` | `0` | **PASS** (`83 packages`) | 정상 |
| **Biome 린트** | `src/bible/static/js`, `src/bible/static/css` | `0` | **PASS** (`87 files, 0 errors`) | **개선** (기존 오류 2건 해소) |
| **에이전트 마켓플레이스** | `scripts/build_agent_marketplace.py --check` | `0` | **PASS** (`38 repo, 7 release`) | 정상 |
| **타입 검사 (`ty`)** | `.venv/bin/ty check --output-format concise` | `1` | 진단 34건 | 기준선과 정확히 일치 (**신규 0건**) |
| **Fedify 타입 검사** | `deno task check` (`sidecar/fedify`) | `0` | **PASS** (`72 files`) | 정상 |
| **Fedify 타깃 테스트** | `scriptorium_scribe_test.ts`, `outbox_test.ts`, `internal_api_test.ts`, `phase3_prep_test.ts` | `0` | **PASS** (`57 passed, 0 failed`) | 전체 스위트의 기존 `context_test.ts` 1건만 유지 |
| **전체 `pytest` 스위트** | `pytest -q -n auto` | `1` | **6,110 passed, 87 skipped, 6 subtests passed, 18 failed** | **신규 실패 0건** (18건 모두 기존 기준선) |
| **Playwright E2E** | 영향 범위 7개 스펙 (run `20261230T155836Z`) | `0` | **PASS (`23 passed, 0 failed`)** | 전체 92개 기준선 합산 **83/92 통과** (나머지 9건 무관한 기존 실패) |

### 4.1 신규 · 영향 범위 핵심 테스트 스위트 통과 목록

- **Stage-2 인수 및 챌린저 테스트**: `tests/test_scribe_case_acceptance.py` (5/5), `tests/test_scribe_challenger_security.py` (10/10), `tests/test_scribe_challenger_ap_parity.py` (7/7)
- **단위 · 통합 · 계약 테스트**: `tests/test_cases_and_scribe_store.py`, `tests/test_scribe_media.py`, `tests/test_scriptorium_and_scribe_federation.py`, `tests/test_api_v1_cases_scribe.py`, `tests/test_cases_scribe_api_mcp_parity.py`, `tests/test_console_ui_contract.py`, `tests/test_console_routing.py`, `tests/test_route_surface_contract.py`, `tests/test_credential_scopes.py`, `tests/test_agent_marketplace_build.py`, `tests/test_sealed_prep_contracts.py`, `tests/test_knowledge_federation_internal_contract.py`
- **Playwright E2E (7개 스펙 전원 통과)**: `e2e/scribe_federation_cases.spec.js`, `e2e/console_ui_consistency.spec.js`, `e2e/account_area.spec.js`, `e2e/auto_contribution_seeds.spec.js`, `e2e/kb_public_pages.spec.js`, `e2e/shared_kb_ui.spec.js`, `e2e/kb_manage.spec.js`

### 4.2 기존 기준선 실패 항목 (이번 작업으로 인한 신규 회귀 없음)

- **`ty check` 34건**: 기존 `plugins/ingest_adapter/claire.xcom/tests/test_claire_xcom.py`(6), `tests/test_plugin_host.py`(12), `src/claire/api/accounts_routes/server.py`(2) 등 기준선 진단과 동일.
- **`pytest` 18건**: `tests/test_access_log_path_redaction.py`(14), `tests/test_federation_compose.py`(1), `tests/test_provider_hot_reload_and_model_audit.py`(1), `tests/test_time_contract.py`(1), `tests/test_fedify_sidecar.py`(1, 기존 Deno `context_test.ts` 실패).
- **Playwright E2E 9건**: `e2e/federation_client.spec.js`, `e2e/federation_moderation.spec.js`, `e2e/frontend_platform_contracts.spec.js`, `e2e/ingest_extraction_mode.spec.js`, `e2e/renditions.spec.js`, `e2e/tbox_inference_propositions.spec.js`, `e2e/translation_silvercord.spec.js`, `e2e/worldview_firewall.spec.js`, `e2e/worldview_tbox_adversarial.spec.js`.

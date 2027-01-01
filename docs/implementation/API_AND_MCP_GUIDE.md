# Claire Bible REST API 및 MCP 연결 가이드 (통합 구현본)

- **상태**: **구현 완료 (`/api/v1/*` 공개 REST API 122개 + 권한별 `/reference` Scalar 다중 문서 + 40종 MCP 툴셋 + 내장 OAuth 2.1 인가 서버)**
- **기준 커밋**: `HEAD e4aa3d10` 이후 M2–M5 및 Phase 2 반영 (`claire.db` `SCHEMA_VERSION = 102`, `client.db` `CLIENT_SCHEMA_VERSION = 28`, `auth.db` `AUTH_DB_SCHEMA_VERSION = 12`, `TBOX_VERSION = "tbox-v2"`, `CLAIRE_MCP_VERSION = "0.2.0"`; `BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md` `BO1`–`BO9`, `API_V1_AND_REFERENCE_DESIGN.md` `AR1`–`AR10`, `LEGACY_ENV_AND_MANUAL_TOKEN_RETIREMENT_DESIGN.md` `ER1`–`ER9`, `DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md` Phase 2, `CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md` Phase 3, `WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md`, `EXTRACTION_PATH_PARITY_DESIGN.md`, `CASE_COLLABORATION_AND_SCRIBE_FEDERATION_DESIGN.md` 반영).
- **Design principles**: [`MCP_SUPPORT.md`](../design/MCP_SUPPORT.md) (decisions of MCP and OAuth, and the open proposals MP1 to MP4), [`BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md`](../design/BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md) (`BO1`–`BO9`)
- **기준 프로토콜 및 사양**:
  - OpenAPI 3.1.0 ([`openapi.yaml`](openapi.yaml))
  - Model Context Protocol (MCP) Streamable HTTP Transport (JSON-RPC 2.0)
  - HTTP 경로 ([`API_HTTP_CONTRACT.md`](API_HTTP_CONTRACT.md))
  - OAuth 2.0 / 2.1 RFC 계열:
    - RFC 6749 / OAuth 2.1 Authorization Code Grant + RFC 7636 PKCE (`S256`) + RFC 9207 (`iss`)
    - RFC 6750 (Bearer Token Usage) + RFC 7009 (Token Revocation)
    - RFC 7591 (Dynamic Client Registration Protocol, `/oauth/register`)
    - RFC 8414 (Authorization Server Metadata, `/.well-known/oauth-authorization-server`)
    - RFC 8628 (Device Authorization Grant, `/oauth/device_authorization`, `/device`)
    - RFC 8707 (Resource Indicators, `resource` audience binding)
    - RFC 9728 (Protected Resource Metadata, `/.well-known/oauth-protected-resource`)
    - CIMD (`draft-ietf-oauth-client-id-metadata-document`)

---

## 1. 개요 및 연결 기본 원칙

Claire Bible은 지식 그래프 및 문서 보관소를 외부 애플리케이션, 개발자 스크립트, 그리고 외부 AI 에이전트(Claude, Google Antigravity, Cursor 등 OAuth 2.1/Streamable HTTP 및 공식 마켓플레이스 `fofwisdom/claire-agents` 지원 클라이언트)에서 안전하게 활용할 수 있도록 **표준 REST API**와 **Model Context Protocol (MCP)** 엔드포인트를 단일 ASGI 프로세스(`claire_api`) 내에 통합 제공한다.

### 1.1 접속 주소 (Base URL) 및 Host Authority
- **개발 환경 (`development`)**: `http://<CB_API_BIND>:<CB_API_PORT>` (예: `http://127.0.0.1:8765` 또는 `http://192.168.10.25:8766`)
- **프로덕션 환경 (`production`)**: `https://<CLAIRE_FQDN>` (예: `https://claire.example.com` 또는 `https://claire.example`)
- **Host roles** [code] (`HostRouter` in `src/claire/api/host_router.py`):
  - The `Host` header (with the port) selects the role: `app` (the API and `/mcp`), `usercontent`, `media`, and `prototype`. Each other host, old theme FQDNs included, gets 421.
  - A host name or IP address that has no role gets HTTP `421 Misdirected Request`.
  - 역방향 프록시(Nginx, Cloudflare 등) 구성 시 클라이언트가 요청한 `Host` 헤더를 백엔드로 변조 없이 전달해야 한다. (상세 네트워크 구성은 [`EXTERNAL_ACCESS.md`](EXTERNAL_ACCESS.md) 참조)

### 1.2 인증 스코프 (RBAC) 4계층
Claire Bible은 4단계 역할 기반 접근 제어를 제공한다:

$$\text{owner} \succ \text{write} \succ \text{readonly} \succ \text{anonymous}$$

The scope `write` replaces `collaborator` (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 6.6). It is for the tools of an account: an AI agent, a script, a bot. The rules of each scope and of each route are in [`THEMES.md`](THEMES.md) §4.1. The Telegram command `/webco` and the variable `CLAIRE_COLLABORATOR_TOKEN` are removed; an old token with the scope `collaborator` becomes `readonly`.

| 역할 (Scope) | 자격 증명 (토큰 / 헤더) | 기본 테마 (`seq=0`) | 추가 테마 (공개) | 추가 테마 (비공개) | 테마 관리 / 진단 번들 |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **시스템 관리자 (`owner`)** | OAuth 2.1 / 브라우저 세션 쿠키 (`claire auth`·텔레그램 `/web`·`/?t=` 매직 링크는 `RC0`에서 퇴역) | 읽기 / 쓰기 | 읽기 / 쓰기 | 읽기 / 쓰기 | 가능 (`define`, `update`, `delete`, `bundle`) |
| **Write (`write`)** | OAuth 2.1 `write` 스코프 토큰(`AE2a`) | Personal knowledge base: read, ingest, client extraction (`AE5`), regenerate, publish | Shared knowledge base: read, contributions | — | No |
| **읽기 전용 (`readonly`)** | OAuth 2.1 `readonly` 스코프 토큰 (텔레그램 `/webro`·`/?t=` 매직 링크는 `RC0`에서 퇴역) | 읽기 전용 | 읽기 전용 | 읽기 전용 | 불가 |
| **익명 사용자 (`anonymous`)** | 자격증명 없음 (KB `is_public=true` / 문서 `hidden=false`에 한함) | 공개 읽기<br>(숨김 문서 제외) | 공개 읽기<br>(숨김 문서 제외) | **404 Not Found**<br>(존재 은닉) | 불가 |

### 1.3 인증 아키텍처: 내장 OAuth 2.1 AS + Same-Origin 세션 전용 (`BO1`–`BO9`, `ER7`, `AR5`)
- **허용 자격증명**: 모든 REST API(`/api/v1/*`, BFF 경로)와 MCP(`/mcp`)는 콘솔 `/account/mcp`에서 관리하는 **Claire 내장 OAuth 2.1 인가 서버(`src/claire/api/oauth.py`, `src/claire/api/oauth_cimd.py`)의 `sha256:` 저장 불투명 Bearer 토큰(`Authorization: Bearer`)** 과 **Same-Origin 브라우저 세션 쿠키(`Cookie: __Host-claire_session=...` / `claire_session=...`)** 만 허용한다(공개 `X-Session` 헤더는 `RC5`에서 제거됨).
- **레거시 수동 토큰 및 Rauthy/외부 AS 모드 퇴역 (`ER7`, `BO1`)**: 과거 환경변수 정적 토큰(`CLAIRE_INJECT_TOKEN`, `CLAIRE_READONLY_TOKEN`), 파일 기반 `cb_...` 수동 토큰(`api_tokens.json`, `/tokens*`, `/account/tokens`, `/admin/tokens`, `claire token`, 텔레그램 `/token`), 그리고 Rauthy 사이드카·외부 AS 전용 Resource Server(`/api/me/mcp/clients`, `authorized_mcp_clients`)는 모두 퇴역·제거되었다(HTTP `404`).
- **토큰 및 클라이언트 관리 인터페이스**:
  - **내장 OAuth 2.1 권한 부여 관리**: 콘솔 `/account/mcp` (`#pref-mcp-oauth-grants-host` / `#pref-mcp-grants-card`), `GET`/`POST`/`DELETE /api/me/oauth/grants` 및 `/api/v1/me/oauth/grants`
  - **OAuth 2.1 인가 서버 엔드포인트**: `/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`, `/oauth/register`, `/oauth/authorize`, `/oauth/token`, `/oauth/revoke`, `/oauth/device_authorization`, `/device`
- **대화형 API 레퍼런스 (`/reference`)**: 단일 경로 `GET /reference`가 호출자의 `Principal` 권한에 따라 Scalar 다중 문서 탭(`v1` 공개 사양 `GET /openapi/v1.json`, `owner` 이상에게 `GET /openapi/account.json`, `admin`에게 `GET /openapi/admin.json`)을 동적 노출하며 `Cache-Control: private, no-store`, `Vary: Cookie, Authorization`, `Referrer-Policy: same-origin`을 반환한다. 비권한 요청의 `/openapi/account.json`, `/openapi/admin.json`은 `404`로 존재를 은닉한다. YAML 사양은 `GET /openapi.yaml`([`openapi.yaml`](openapi.yaml))에서 제공한다.

### 1.4 자격증명 채널 및 상호 배타성 규약
인증 시 다음 두 채널 중 **정확히 하나만** 사용해야 한다:
1. **Bearer 토큰**: `Authorization: Bearer <token>`
2. **세션 쿠키**: `Cookie: claire_session=<token>` (Same-Origin 브라우저 전용)

공개 `X-Token` 및 `X-Session` 헤더는 사용이 금지되며 감지 시 거부된다(`404` Same-Origin, `403` Cross-Origin, `401` `/mcp`).

> [!CAUTION] **자격증명 다중 제공 시 즉시 거부 (Mutual Exclusivity)**
> 하나의 요청에 둘 이상의 인증 채널이 동시에 존재할 경우(예: Bearer 헤더와 Cookie가 동시 포함됨), 자격증명 혼선 및 토큰 하이재킹 공격을 원천 방지하기 위해 요청을 즉시 거부한다:
> - Same-Origin / 일반 요청: HTTP `404 Not Found` (스텔스 거부)
> - Cross-Origin 요청: HTTP `403 Forbidden`
> - `/mcp` 엔드포인트: HTTP `401 Unauthorized` (`WWW-Authenticate: Bearer`)
>
> 또한 비표준 헤더인 `X-Token`은 사용이 엄격히 금지되며 감지 시 즉시 거부된다. Cross-Origin(CORS) 요청은 오직 `Authorization: Bearer` 방식만 허용된다.

### 1.5 스텔스 모드 (Fail-Closed Invariant)
비공개 지식베이스(`is_public=false`), 숨김 문서(`hidden=true`), 또는 인증이 필요한 경로에 자격증명이 없거나 권한이 부족한 요청이 인입될 경우, 외부 정찰에 리소스·경로의 존재 여부를 노출하지 않기 위해 `401 Unauthorized` 또는 `403 Forbidden` 대신 **HTTP `404 Not Found`** 를 반환한다. (구 서버 전역 스위치 `CLAIRE_ANONYMOUS_READONLY`는 스키마 v48 마이그레이션과 함께 제거되었다.)

### 1.6 요청 크기 제한
일반 API 및 콘솔 요청 본문은 `src/claire/api/security.py::MAX_REQUEST_BODY`(1 MiB, `1,048,576` bytes)로 제한된다. 대용량 원문 적재와 클라이언트 추출 스테이징·제출 경로는 `src/claire/api/security.py::BodyLimitMiddleware` 및 `ops/edge/claire/routes.conf`에서 계층별 상한을 적용한다:
- **적재·JSON 스테이징·제출·MCP 계층 (`src/claire/api/security.py::INGEST_REQUEST_MAX_BYTES`, `32 MiB`)**: `/ingest`, `/ingest-stream`, `/reingest`, `/reingest-stream`(네임스페이스 접두 경로 포함), `/api/v1/kbs/personal/ingest`, `/api/v1/kbs/personal/ingest/stream`, `/api/client-extraction/sources/*/submit`, `/api/v1/extraction/sources/*/submit`, `/mcp`, 그리고 비-multipart JSON `/stage`(디코딩 기준 `MAX_STAGE_BASE64_FILE_BYTES = 20 MiB`).
- **Multipart 파일 스테이징 및 미디어 업로드 계층 (`src/claire/api/security.py::STAGE_MULTIPART_MAX_BYTES`, `104 MiB`)**: `Content-Type: multipart/form-data`인 `/api/client-extraction/stage` 및 `/api/v1/extraction/stage`(파일 최대 `MAX_STAGE_FILE_BYTES = 100 MiB`), 미디어 업로드(`/api/federation/media`, `/api/v1/media`, `/api/v2/media` `104 MiB`), 프로필 미디어(`4 MiB`).
- 1 MiB를 초과하는 다중 MiB 스테이징·제출·MCP 요청은 `src/claire/api/security.py::MAX_LARGE_PAYLOAD_CONCURRENT`(기본 `4`) 동시성 제한으로 보호되며, 초과 시 `429 server_busy`, 경로 상한 초과 시 HTTP `413 Request Entity Too Large`를 반환한다.

### 1.7 지식 베이스 선택 (CT23)
- **경로**: 네임스페이스 라우트는 경로가 지식 베이스를 정한다. `/themes/{number}/…`(네트워크 모드는 `/@{u}/themes/{number}/…`)는 그 지식 베이스, 고정이 없으면 계정의 개인 지식 베이스다.
- **`kb` 매개변수**: 네임스페이스가 없는 라우트와 MCP 읽기 도구는 `kb`(번호)가 필수다. 없으면 HTTP 400 `kb_required`, MCP `{"error": "kb_required"}`. 내부 ID와 레이블은 받지 않는다.
- **적재**는 자격증명 계정의 개인 지식 베이스에만 쓴다.
- 옛 `X-Claire-Theme` 헤더와 `theme` 쿼리·본문·MCP 인자는 무시한다.

### 1.8 Time values (TR1, TR7)
- **Input**: a time input of the API and of the MCP tools (for example `since` of `doc_list` and of `GET /api/admin/mcp/telemetry`) is Unix seconds, a date (`YYYY-MM-DD`), or an RFC 3339 time. A value without an offset is UTC on each server: `2026-11-01` is `2026-11-01T00:00:00Z`. The server does not use its own clock zone or the zone of an account for it (`claire.core.timefmt.parse_instant`).
- **Output**: a time is Unix seconds or the UTC text `2026-11-30T13:04:33.215Z` (RFC 3339 with `Z` and milliseconds). The MCP tools `doc_list` and `doc_get` give `fetched_at` in this text. A client changes it to the time zone of its person.

---

## 2. REST API 연결 및 엔드포인트 가이드

외부 개발자·앱·스크립트는 버전드 공개 REST API **`/api/v1/*`** (안 B, [`openapi.yaml`](openapi.yaml))를 사용한다. 기존 비버전 BFF 경로(`/health`, `/documents`, `/graph`, `/ingest`, `/api/me/*`, `/api/admin/*` 등)는 WebUI/콘솔 내부 연동용으로 유지되며, 중복 레거시 별칭 6종(`/purge`, `/ingest-limits`, `/document/regenerate`, `/syndication/dispatch`, `/syndication/dispatches`, `/support/bundle`)은 `AR10`에서 제거되었다(`404`).

### 2.0 버전드 공개 REST API (`/api/v1/*`) 표준 규약 (`AR1`–`AR5`)
- **봉인 스키마 및 표준 용어**: 모든 입출력은 Pydantic v2(`extra="forbid"`, 응답 `strict=True`)로 검증되며 `entity`·`relation`·`graph`·`document` 용어만 사용한다(`node`·`link`·`theme` 입력 미허용).
- **지식베이스 선택 (`{kb}`)**: 경로 매개변수 `{kb}`는 `"personal"` 또는 18자리 외부 KB 번호만 허용한다(내부 정수 `kb_id` 및 `theme` 거부).
- **통일 에러 엔벨로프**: `{"error": {"code": "<snake_case>", "message": "<text>", "request_id": "<id>", "details"?: {...}}}` (`404` 존재 은닉 유지). JSON 쓰기 요청은 `Content-Type: application/json` 필수(`415`/`400`).
- **키셋 커서 페이지네이션**: `{"items": [...], "next_cursor": "<opaque>" | null, "total"?: <int>}`.
- **[코드] 전체 경로 목록 (`src/claire/api/v1/router.py::V1_ROUTE_SPECS` 118개)**:
  - **System & Identity (3)**: `GET /api/v1/health`, `GET /api/v1/me`, `GET /api/v1/accounts/search`
  - **Knowledge Bases (9)**: `GET /api/v1/kbs`, `POST /api/v1/kbs`, `GET /api/v1/themes`, `GET /api/v1/themes/{theme_number}/documents`, `GET /api/v1/themes/{theme_number}/graph`, `GET /api/v1/themes/{theme_number}/graph/intelligence`, `GET /api/v1/kbs/{kb}`, `PATCH /api/v1/kbs/{kb}`, `DELETE /api/v1/kbs/{kb}`
  - **Documents & Ingest (13)**: `POST /api/v1/kbs/personal/ingest`, `POST /api/v1/kbs/personal/ingest/stream`, `POST /api/v1/kbs/personal/documents/{doc_id}/worldview-judgement`, `POST /api/v1/kbs/personal/worldview-judgement`, `GET /api/v1/kbs/{kb}/documents`, `GET /api/v1/kbs/{kb}/documents/{doc_id}`, `GET /api/v1/kbs/{kb}/documents/{doc_id}/raw`, `GET /api/v1/kbs/{kb}/documents/{doc_id}/export`, `PATCH /api/v1/kbs/{kb}/documents/{doc_id}`, `GET /api/v1/kbs/{kb}/documents/{doc_id}/renditions`, `POST /api/v1/kbs/{kb}/documents/{doc_id}/renditions`, `DELETE /api/v1/kbs/{kb}/documents/{doc_id}/renditions/{template}`, `DELETE /api/v1/kbs/{kb}/documents/{doc_id}`
  - **Graph & Search (22)**: `POST /api/v1/kbs/{kb}/search`(익명 FTS-only 최대 20건), `GET /api/v1/kbs/{kb}/graph`, `GET /api/v1/kbs/{kb}/graph/intelligence`, `GET /api/v1/kbs/{kb}/contradictions`, `GET /api/v1/kbs/{kb}/entities`, `GET /api/v1/kbs/{kb}/entities/{entity_id}`, `PATCH /api/v1/kbs/{kb}/entities/{entity_id}/worldview`, `PATCH /api/v1/kbs/{kb}/propositions/{proposition_id}/worldview`, `GET /api/v1/kbs/{kb}/entities/{entity_id}/wikidata-export`, `GET /api/v1/kbs/{kb}/entities/{entity_id}/neighbors`, `GET /api/v1/kbs/{kb}/entities/{entity_id}/similarity`, `GET /api/v1/kbs/{kb}/graph/path`, `GET /api/v1/kbs/{kb}/layers`, `POST /api/v1/kbs/{kb}/layers`, `PATCH /api/v1/kbs/{kb}/layers/{theme_number}`, `DELETE /api/v1/kbs/{kb}/layers/{theme_number}`, `GET /api/v1/kbs/{kb}/bridges`, `POST /api/v1/kbs/{kb}/bridges`, `DELETE /api/v1/kbs/{kb}/bridges/{bridge_id}`, `GET /api/v1/kbs/{kb}/bridge-suggestions`, `POST /api/v1/kbs/{kb}/bridge-suggestions/{id}/accept`, `POST /api/v1/kbs/{kb}/bridge-suggestions/{id}/dismiss`
  - **Shared KB Collaboration (11)**: `GET /api/v1/kbs/{kb}/contributions`, `POST /api/v1/kbs/{kb}/contributions`, `PATCH /api/v1/kbs/{kb}/contributions/{number}`, `DELETE /api/v1/kbs/{kb}/contributions/{number}`, `POST /api/v1/kbs/{kb}/contributions/{number}/retry`, `POST /api/v1/kbs/{kb}/contributions/{number}/remove`, `GET /api/v1/kbs/{kb}/members`, `POST /api/v1/kbs/{kb}/members`, `DELETE /api/v1/kbs/{kb}/members`, `PATCH /api/v1/kbs/{kb}/members/{account}`, `POST /api/v1/kbs/{kb}/members/bulk`
  - **Agents & Cases (16)**: `GET /api/v1/me/agents`, `POST /api/v1/me/agents`, `PATCH /api/v1/me/agents/{agent_id}`, `DELETE /api/v1/me/agents/{agent_id}`, `GET /api/v1/kbs/{kb}/cases`, `POST /api/v1/kbs/{kb}/cases`, `GET /api/v1/kbs/{kb}/cases/{case_id}`, `PATCH /api/v1/kbs/{kb}/cases/{case_id}`, `POST /api/v1/kbs/{kb}/cases/{case_id}/items`, `DELETE /api/v1/kbs/{kb}/cases/{case_id}/items/{item_kind}/{item_id}`, `GET /api/v1/kbs/{kb}/cases/{case_id}/digest`, `POST /api/v1/kbs/{kb}/cases/{case_id}/research`, `GET /api/v1/kbs/{kb}/cases/{case_id}/synthesis`, `POST /api/v1/kbs/{kb}/cases/{case_id}/synthesis`, `GET /api/v1/kbs/{kb}/cases/{case_id}/guardrails`, `PATCH /api/v1/kbs/{kb}/cases/{case_id}/guardrails`
  - **Scribe Timeline & Events (9)**: `POST /api/v1/kbs/{kb}/scribe-federation/terminate`, `GET /api/v1/kbs/{kb}/timeline/permissions`, `POST /api/v1/kbs/{kb}/timeline/media`, `GET /api/v1/kbs/{kb}/timeline`, `POST /api/v1/kbs/{kb}/timeline`, `POST /api/v1/kbs/{kb}/timeline/{post_id}/react`, `GET /api/v1/kbs/{kb}/events/stream`, `GET /api/v1/kbs/{kb}/events/inbox`, `POST /api/v1/kbs/{kb}/events/ack`
  - **Case Webhooks (6)**: `GET /api/v1/kbs/{kb}/webhooks`, `POST /api/v1/kbs/{kb}/webhooks`, `PATCH /api/v1/kbs/{kb}/webhooks/{webhook_id}`, `DELETE /api/v1/kbs/{kb}/webhooks/{webhook_id}`, `POST /api/v1/kbs/{kb}/webhooks/{webhook_id}/rotate-secret`, `GET /api/v1/kbs/{kb}/webhooks/{webhook_id}/deliveries` (`src/claire/collaboration/case_webhooks.py::dispatch_pending_webhook_deliveries`, `B2` SSRF 검증 및 `HMAC-SHA256` 서명 적용)
  - **Client Extraction (12)**: `GET /api/v1/extraction/spec`, `POST /api/v1/extraction/stage` (`stage_failed` 오류는 신규 `url` 스테이징과 `document_id` + `refetch=True` 모두에서 `error.details.adapter_recovery`에 기존 필드와 함께 `failure_class`·무산문 `step_diagnostics`를 포함), `GET /api/v1/extraction/sources`, `GET /api/v1/extraction/sources/{document_id}`, `POST /api/v1/extraction/sources/{document_id}/claim`, `POST /api/v1/extraction/sources/{document_id}/renew`, `POST /api/v1/extraction/sources/{document_id}/release`, `POST /api/v1/extraction/sources/{document_id}/submit`, `GET /api/v1/extraction/adapter-guide`, `POST /api/v1/extraction/adapter-submissions`, `GET /api/v1/extraction/adapter-submissions`, `GET /api/v1/extraction/adapter-submissions/{submission_id}`
  - **Federation & Feeds (9)**: `GET /api/v1/federation/status`, `POST /api/v1/federation/publish`, `POST /api/v1/federation/withdraw`, `GET /api/v1/feeds`, `POST /api/v1/feeds`, `DELETE /api/v1/feeds`, `GET /api/v1/feeds/items`, `PATCH /api/v1/feeds/items`, `POST /api/v1/feeds/items/{item_id}/ingest`
  - **Account & Support (3)**: `GET /api/v1/support/bundles`, `POST /api/v1/support/bundles`, `DELETE /api/v1/support/bundles/{bundle_id}` (참고: `GET`/`HEAD`/`POST`/`DELETE /api/v1/me/oauth/grants`는 `V1_ROUTE_SPECS`가 아닌 `src/claire/api/oauth.py::build_oauth_routes`에 등록되어 Account OpenAPI에 노출된다)
  - **Graph Maintenance (9)**: `GET /api/v1/kbs/{kb}/alias-correction/cases`, `POST /api/v1/kbs/{kb}/alias-correction/cases/{case_id}/verdict`, `POST /api/v1/kbs/{kb}/alias-correction/actions/{action_id}/rollback`, `POST /api/v1/kbs/{kb}/alias-correction/actions/{action_id}/confirm` (역량 `maintain`), `GET /api/v1/kbs/{kb}/document-merges/proposals`, `POST /api/v1/kbs/{kb}/document-merges/proposals/{id}/verdict`, `GET /api/v1/kbs/{kb}/document-merges`, `POST /api/v1/kbs/{kb}/document-merges/{id}/split`, `POST /api/v1/kbs/{kb}/document-merges/sweep` (역량 `document_merge`; 판정·분리는 쿠키 세션 전용 `person_verdict_required`).
  - **[코드] 공유 KB Case 비관리자 맥락 조사 (`POST /api/v1/kbs/{kb}/cases/{case_id}/research`, `src/claire/api/v1/cases.py::build_case_and_scribe_handlers`, `src/claire/collaboration/cases.py::run_case_contextual_research`, `src/claire/retrieval/research.py::assemble_case_research_context`)**:
    - **접근·자격 경계 (`B1`–`B4`, `C1`)**: `write` 스코프 및 `scribe_post` 역량을 가진 활성 공유 KB 구성원(서버 `admin` 권한 불필요)과 호출자 소유 활성 에이전트(`agent_id`, `/api/v1/me/agents`로 자가 등록 가능)가 호출한다. 개인 KB는 `404 shared_kb_not_found`, 보관된 공유 KB는 `403 kb_archived`, 서기 연맹 비활성·종료 상태는 각각 `409 scribe_federation_not_active`·`409 scribe_federation_terminated`, 비멤버·`readonly` 스코프는 `403 kb_capability_required`, 숨김 문서는 `review` 역량 없는 호출자에게 `404 document_not_found`로 실패 닫힘 처리한다.
    - **서버 LLM·외부 검색 API 키 비호출 (`A2`)**: `IngestProvider`·`provider.research`·`provider.judge_gate`·`provider.embed` 및 서버 외부 검색·LLM API 키를 전혀 호출하지 않고 SQLite(`kb_cases`, `kb_case_items`, `documents`, `entities`, `entities_fts`, `relations`, `propositions`, `permalinks`)만 결정론적으로 조회해 `kb_evidence`와 기본 `report`를 조립한다.
    - **`CT4` 기여 경계 및 `fictional` KB 가드레일**: `documents`·`entities`·`relations`·`propositions`·`raw_inbox`를 직접 적재·변경하지 않으며(`added: false`, `ct4_contribution_required: true`), 구조화 연구 노트를 `scribe_timeline_entries`(`metadata_json.kind="contextual_research"`)에 기록하고 ActivityPub 아웃박스에 적재한다. `worldview == "fictional"`일 때 내부 `kb_sources`가 아닌 호출자 제공 외부 `sources`(`http://`/`https://`만 허용, 그 외 `400 invalid_source_url`) 또는 `allow_fictional_web_ingest: true`가 있으면 `verdict`를 `"held_fictional_web_grounding"`으로 반환하고, 그렇지 않으면 `"recorded_on_timeline"`을 반환한다. 정식 공유 KB 문서 적재는 별도 기여 절차(`POST /api/v1/kbs/{kb}/contributions` 또는 MCP `contrib_submit`)를 따른다.
  - 상세 스키마: `GET /reference` 또는 `src/claire/api/v1/reference.py::build_v1_openapi_yaml`과 일치하는 [`openapi.yaml`](openapi.yaml).
  - **문서·정리본·피드 언어 필드 (`UNIFIED_PROSE_PRESENTATION_AND_LANG_DETECTION_DESIGN.md`)**: `DocumentListItem`, `DocumentDetailResponse`, `ThemeDocumentItem`, `EntitySourceDocument`는 선택 필드 `lang`, `summary_language`, `content_language`(`str | null`, 읽기 시 자동 추론·`"ko"` 기본값 없음)를 반환하고, `DocumentRenditionItem`과 `FeedItemSummary`는 `language`(`str | null`)를 반환한다. `PATCH /api/v1/kbs/{kb}/documents/{doc_id}`는 `lang`을 받으며 유효한 BCP-47 태그는 정규화해 저장하고, `null` 또는 `""`는 값을 비우고, 잘못된 태그는 `400 invalid_lang`을 반환한다. 기존 MCP 도구(`src/claire/api/mcp_tools.py::_MCP_TOOL_SPECS`) 목록과 인자 명세는 바뀌지 않으며, 문서·엔티티 조회 도구는 `src/claire/store/queries.py` 반환 딕셔너리의 언어 필드를 그대로 통과시킨다(`B5`).
- **테마 집계 워크스페이스 API (`/api/v1/themes/{theme_number}/*`, `src/claire/api/v1/kbs.py::build_kb_handlers`)**:
  - `GET /api/v1/themes/{theme_number}/documents` (`src/claire/api/v1/schemas.py::ThemeDocumentListResponse`, `src/claire/store/queries.py::theme_documents_list`): 활성 테마에 속한 활성·비제외 로컬 공유 지식베이스(`src/claire/store/queries.py::theme_member_shared_kbs`)의 공개 문서를 집계해 키셋 페이지네이션으로 반환한다(숨김·미추출·아카이브·제외·개인 KB 문서는 제외). 쿼리 매개변수: `kb`(소속 공유 KB 번호 필터), `q`(최대 200자), `limit`(1–300, 기본 50), `before`(`<fetched_at>:<id>` 커서). 비활성(`empty`/`merged`) 또는 없는 테마 번호는 `404 theme_not_found`를 반환한다. (HTML BFF 경로 `/themes/{number}/documents`는 404를 유지하며, HTML 워크스페이스는 `/themes/{number}/?view=reader|graph`로 진입한다.)
  - `GET /api/v1/themes/{theme_number}/graph` (`src/claire/api/v1/schemas.py::ThemeGraphResponse`, `src/claire/store/queries.py::theme_graph_payload`): 활성 테마의 활성·비제외 로컬 공유 지식베이스에서 읽기 전용 엔티티 그래프를 집계해 반환한다. 쿼리 매개변수: `kb`(공유 KB 번호 필터), `max_nodes`(1–1200, 기본 600, 소속 KB 간 균형 하한 배분 적용). 각 노드는 `kb_number`, `kb_label`, `kb_url`을 포함한다.
- **교차 레이어·2.5D 포털 규약 (`/api/v1/*`, `src/claire/api/v1/layers.py::build_layer_handlers`, `src/claire/api/v1/graph.py::build_graph_handlers`)**:
  - `GET/POST/PATCH/DELETE /api/v1/kbs/{kb}/layers*`, `/bridges*`, `/bridge-suggestions*`는 `B1` 가시성(익명·타인에게 비공개 개인 KB 은닉 `404`), 쓰기 시 `curate`/소유자 권한(`403 kb_capability_required`), 구독 한도(`max_layer_subscriptions_per_kb`, `409 layer_subscription_limit_reached`), `check_bridge_worldview` (`422 bridge_kind_worldview_mismatch`; 출발 세계관은 출발 엔티티의 유효 세계관이며, 개인 KB의 미판정 출발·대상 엔티티는 `422 bridge_source_unjudged`·`bridge_target_unjudged`), `CB7` 동음이의어 분리(`422 bridge_homonym_disjoint_blocked`)를 강제한다.
  - `GET /api/v1/kbs/{kb}/graph`는 `layers=0|1`(기본 `0`), `max_remote_layers`(1–5, 기본 `3`), `max_remote_nodes`(1–100, 기본 `48`)를 받아 `layers=1`일 때 `GraphResponse.layers`(`GraphRemoteLayer`)와 `GraphResponse.bridges`(`GraphBridgeItem`)를 반환한다.
  - `GET /api/v1/kbs/{kb}/entities/{entity_id}`는 `include_bridges=false|true`(기본 `false`)를 받아 `EntityDetailResponse.bridges`(`EntityBridgeItem`)에 읽기 전용 대상 테마·세계관 배지·정본 KB·1줄 요약을 반환한다.
  - `POST /api/client-extraction/sources/{document_id}/submit`의 `ClientExtractedEntity`는 최대 4개의 `ClientBridgeTargetSpec` (`bridge_targets`)를 받으며, `GET /api/client-extraction/sources/{document_id}`는 `offset=0`에서 `reference_lexicon`을 반환한다.
- **TBox·시간·추론 질의 규약 (`/api/v1/*`, `src/claire/api/v1/graph.py::build_graph_handlers`, `src/claire/api/v1/router.py::V1_ROUTE_SPECS`)**:
  - `include_inferred: bool = True` and `as_of: str | None = None` apply to `GET /api/v1/kbs/{kb}/graph`, `GET /api/v1/kbs/{kb}/entities/{entity_id}`, `GET /api/v1/kbs/{kb}/entities/{entity_id}/neighbors`, `GET /api/v1/kbs/{kb}/graph/path`, and `src/claire/api/v1/schemas.py::SearchRequest` (`POST /api/v1/kbs/{kb}/search`).
  - `directed: bool = False` applies to `.../neighbors` and `.../graph/path`. Invalid `as_of` strings return HTTP `422 invalid_temporal_interval` from `src/claire/api/v1/errors.py::exception_to_v1_response`.
  - `src/claire/api/v1/schemas.py` adds sealed `C4` response fields:
    - `GraphRelationItem`: `origin`, `rule_id`, `inferred`, `valid_from`, `valid_to`, and `contradiction_group_id`.
    - `EntityDetailResponse.propositions`: `PropositionItem` and `PropositionEvidenceItem`.
    - `EntityRelationSummary`: `inferred`, `valid_from`, and `valid_to`.
    - `GraphPathRelationItem`: `inferred`, `rule_id`, `valid_from`, and `valid_to`.
- **세계관 격리·방화벽 규약 (`/api/v1/*`)**:
  - `src/claire/api/v1/schemas.py::KnowledgeBaseSummary`는 공유 KB의 지식 유형 `effective_knowledge_type` (`"real"` | `"fictional"`)을 반환한다. 개인 KB는 지식 유형이 없어 `knowledge_type`과 `effective_knowledge_type`이 `null`이다(상세 응답은 `null` 값을 생략한다, [`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) U1).
  - 단위 세계관 필드(같은 설계 §16): 엔티티 항목(검색, 그래프, 이웃, 경로, 엔티티 상세, 문서 상세의 `entities`)은 `worldview`(`real`, `fictional`, 미판정이면 `null`)와 `mixed`(세계관이 `real`이고 활성 `fictional` 명제가 있음)를 가진다. 관계 항목과 명제는 `worldview`를, 엔티티 상세는 관찰과 같은 순서의 `observation_worldviews`와 관계 요약의 `relation_worldview`를 가진다. 값은 그 지식 베이스의 유효 세계관이다: 공유 KB의 미판정 단위는 KB의 지식 유형을 받고, 개인 KB의 미판정 단위는 `null`로 남는다. 문서 목록·상세(`DocumentListItem`, `DocumentDetailResponse`)와 테마 문서 목록은 근거 행의 판정별 명제 수 `statement_counts`(`StatementCounts`: `real`, `fictional`, `unjudged`)를 가진다. 문서의 `worldview_hint`·`effective_worldview`와 그 `PATCH`는 없다(`worldview_hint`를 보내면 `422 validation_error`).
  - `PATCH /api/v1/kbs/{kb}`(`src/claire/api/v1/schemas.py::UpdateKnowledgeBaseRequest`)는 `worldview_override: bool = False`와 `reason: str | null = None`을 받는다. `real -> fictional` 전환은 허용되고 `fictional -> real` 전환은 시스템 방화벽으로 차단된다(비관리자 `403 worldview_firewall_blocked` / `403 worldview_firewall_admin_only`, `worldview_override=true` 없는 관리자 요청 `409 worldview_override_required`, 빈 사유 `422 reason_required`, 관리자 step-up 세션 필수 + `kb_worldview_overrides`·`kb_moderation_log`·`admin_audit` 3중 감사 기록). `worldview_override`·`reason`만 있고 변경 필드가 없으면 `400 invalid_request`를 반환한다.
  - `GET /api/v1/extraction/spec`은 접근 수준 `read`(`readonly` 스코프 허용)이며 개인 지식 베이스마다 같은 명세 하나(`agent-extract-v4`)를 준다: 에이전트가 페이로드에서 엔티티와 관계마다 세계관을 판정한다. 쿼리 매개변수 `?kb=`와 `?worldview=`는 읽지 않는다. (`src/claire/api/v1/kbs.py::build_kb_handlers`, `src/claire/api/v1/extraction.py::build_extraction_handlers`)
  - **[code]** 미판정 문서의 세계관 판정(`src/claire/api/v1/worldview_judgement.py::build_worldview_judgement_handlers`, `docs/implementation/EXTRACTION.md` 10절): `POST /api/v1/kbs/personal/documents/{doc_id}/worldview-judgement`는 문서 하나를, `POST /api/v1/kbs/personal/worldview-judgement`는 호출자의 개인 지식 베이스에서 미판정인 문서 전체를 판정한다. 접근 수준 `write`, 요청 본문 없음. 문서마다 서버 LLM 호출 1회이고(제공자, 키, 사용량 기록, 비용은 재생성과 같음) 본문은 바꾸지 않는다. 최신 추출이 이미 판정된 문서는 LLM을 부르지 않는다. 응답 `WorldviewJudgementResponse`는 `kb_number`, 문서마다 `WorldviewJudgementDocumentResult`(`status`: `judged` \| `partly_judged` \| `already_judged` \| `graph_updated` \| `not_extracted` \| `extraction_unreadable` \| `changed` \| `failed`, `not_judged`, `unmapped`, `conflicts`, `mixed_entity_ids` 등), `counts`, `cancelled`, `stopped_reason`을 준다. 없는 문서는 `404`, 잘못된 문서 ID는 `400 invalid_document_id`, 에이전트 플러그인 토큰은 `403 agent_plugin_provider_refused`, 공유 지식 베이스는 `409 worldview_judgement_personal_only`이다. 서버는 판정을 스스로 시작하지 않는다. CLI는 `claire judge-worldview`이다([COMMANDS.md](COMMANDS.md)). 재생성과 같이 MCP 도구는 없다.

### 2.1 서비스 상태 및 신원 확인 (WebUI BFF)

#### `GET /health` (Public)
서비스 Liveness 및 데이터베이스 연결 상태를 확인한다.
```bash
curl -s https://claire.example.com/health
```
```json
{"ok": true}
```

#### `GET /whoami` (Read)
현재 요청에 적용된 인증 스코프, 서버 모드, 네임스페이스와의 관계(`owner`·`delegate`·`visitor`), 관리자 여부를 확인한다. `is_admin`은 관리자 계정의 owner 자격증명일 때만 `true`다. 응답에 USERNAME은 없다. 개인 네임스페이스에서는 `"kb_kind": "personal"`을 포함하며, 공유 지식베이스 경로(`/kb/{number}/whoami`)에서는 `"kb_kind": "shared"`, `"kb_number"`, `"kb_archived"`, `"kb_capabilities"`(`read`, `review`, `curate`, `maintain`, `document_merge`, `remove`, `settings`, `people`, `contribute_direct` 중 허용 목록), 활성 `"kb_role"`(`"member"` | `"collaborator"` | `"moderator"` | `null`)을 함께 반환한다.
```bash
curl -s -H "Authorization: Bearer <TOKEN>" https://claire.example.com/whoami
```
```json
{"scope": "owner", "server": {"mode": "single"}, "relation": "owner", "is_admin": true}
```

#### `GET /stats` (Read)
지식베이스 규모(문서 수, 엔티티 수, 관계 수, 소스 타입별 통계 등)를 조회한다.
```bash
curl -s -H "Authorization: Bearer <OAUTH_ACCESS_TOKEN>" \
        https://claire.example.com/stats
```
```json
{
  "kb_id": 0,
  "theme_label": "기본 지식베이스",
  "documents": 142,
  "entities": 853,
  "relations": 1920,
  "observations": 3410,
  "unseen_documents": 12
}
```

---

### 2.2 지식 검색 및 조회 API (WebUI BFF; 공개 API는 `/api/v1/kbs/{kb}/*`)

#### `POST /search` (Read)
FTS5 전문 검색 및 하이브리드 지식 검색을 수행한다 (`src/claire/retrieval/query.py::search`, `src/claire/api/server.py::create_app`).
- **헤더**: `Content-Type: application/json`, 인증 헤더
- **본문 필드**:
  - `query` (str, 필수): 검색 질의문
  - `limit` (int, 선택, 기본 8): 최대 반환 건수
  - `entity_type` (str, 선택): 특정 엔티티 타입 필터링
  - `near_ids` (list[str], 선택): 지정 엔티티 노드의 1홉 이웃 범위로 검색 공간 한정
  - `include_inferred` (bool, optional, default `true`): Include `rule_inferred` relations in search context.
  - `as_of` (str, optional): UTC ISO-8601 date or timestamp evaluated over half-open `[valid_from, valid_to)` bounds (`422 invalid_temporal_interval` on malformed input).
- **호출 예시**:
```bash
curl -s -X POST https://claire.example.com/search \
     -H "Authorization: Bearer <OAUTH_ACCESS_TOKEN>" \
     -H "Content-Type: application/json" \
     -d '{"query": "Transformer attention mechanism", "limit": 5}'
```

#### `GET /documents` (Read)
아카이브된 문서 목록을 키셋(keyset) 페이지로 조회한다. 정렬은 `fetched_at` 내림차순, 같으면 `id` 내림차순이다. 파라미터가 없으면 최신 300건을 돌려준다.
- **쿼리 파라미터**:
  - `limit` (int, 선택, 기본 300, 1–300): 한 페이지 건수
  - `before` (str, 선택): 이전 응답의 `next_before` 커서(`<fetched_at>:<id>`). 이 커서 뒤의 문서만 돌려준다
  - `pinned`, `hidden` (`0`|`1`, 선택): 즐겨찾기·숨김 여부 필터
  - `q` (str, 선택, 200자 이하): 제목 또는 최신 추출 요약의 부분 일치. 대소문자 무시는 ASCII 문자에만 적용된다
  - `detail` (`missing`|`mismatched`, 선택): 상세 본문이 없거나 렌더링 포맷이 다른 문서
  - `id` (str, 선택, 반복 가능, 100개 이하): 지정한 문서만 조회
  - `theme` (str/int, 선택): 대상 테마 ID 또는 라벨
- **응답 필드**: `documents`, `format_status`, `kb_id`, `theme_label`, `next_before`(다음 페이지 커서, 마지막 페이지면 `null`), `total`(커서를 뺀 필터 일치 건수). 공유 지식베이스(`/kb/{number}/documents`)에서는 각 문서 항목에 `kb_number`와(연결된 기여가 있을 때 배치 조회로) `contribution_number`, `contribution_state`가 함께 포함된다.
- **CT4 경계(공유 지식베이스)**: 공유 지식베이스 경로에서는 직접 적재(`POST /kb/{number}/ingest`)가 `403 kb_ingest_by_contribution`, 직접 소각(`POST /kb/{number}/document/purge`)이 `403 kb_remove_by_contribution`으로 차단된다. 공유 지식베이스 문서 제거는 사유 코드 기반 `POST /kb/{number}/contributions/{contribution}/remove`를 사용한다.
- 잘못된 값은 `400`과 고정 오류 문구를 돌려준다. `anonymous` 범위는 어떤 페이지와 필터에서도 숨김 문서를 받지 않고, `total`에도 세지 않는다.
- MCP 도구 `doc_list`의 인자(`limit`, `since`, `query`)는 이 HTTP 경로와 다르다.
```bash
curl -s -H "Authorization: Bearer <OAUTH_ACCESS_TOKEN>" \
     "https://claire.example.com/documents?limit=31&q=OAuth"
# 다음 페이지: 앞 응답의 next_before 값을 before로 보낸다
curl -s -H "Authorization: Bearer <OAUTH_ACCESS_TOKEN>" \
     "https://claire.example.com/documents?limit=31&q=OAuth&before=<next_before>"
```

#### `GET /document` (Read)
문서 1건의 상세 정보(원문 URL, 제목, 요약, 상세 본문, `lang`, `summary_language`, `content_language`, 정리본별 `language`, docmeta 등)를 조회한다. 공유 지식베이스(`/kb/{number}/document`)에서는 `kb_number`와(연결된 기여가 있을 때) `contribution_number`, `contribution_state`를 포함하며, `can_add_renditions`는 `owner` 스코프 및 해당 KB의 `curate` 역량(`POST /api/v1/kbs/{kb}/documents/{doc_id}/renditions` 권한과 동일)에 따라 계산된다.
- **쿼리 파라미터**: `id` (str, 필수, 문서 식별자), `theme` (선택)
```bash
curl -s -H "Authorization: Bearer <OAUTH_ACCESS_TOKEN>" \
     "https://claire.example.com/document?id=doc_12345678"
```

#### `GET /graph` (Read)
전체 또는 필터링된 온톨로지 지식 그래프 데이터(nodes, links)를 JSON으로 조회한다 (`src/claire/store/queries.py::graph_json`, `src/claire/store/queries.py::active_relations`).
- **Query parameters**: `include_inferred` (bool, optional, default `true`), `as_of` (ISO-8601 date/UTC string, optional; `422 invalid_temporal_interval` on error). Each link includes `dashes` (`bool(provisional or origin == "rule_inferred")`), `origin`, `rule_id`, `inferred`, `valid_from`, `valid_to`, and `contradiction_group_id`.
```bash
curl -s -H "Authorization: Bearer <OAUTH_ACCESS_TOKEN>" \
     "https://claire.example.com/graph"
```

#### `GET /node` (Read)
특정 엔티티 노드의 상세 속성, 관찰(observations), 연결된 1홉 관계 및 소스 문서 목록을 조회한다 (`src/claire/store/queries.py::node_detail`).
- **쿼리 파라미터**: `id` (str, 필수), `full` (bool, 선택, 기본 false), `docs` (선택, `brief`), `theme` (선택), `include_inferred` (bool, optional, default `true`), `as_of` (ISO-8601 date/UTC string, optional; `422 invalid_temporal_interval` on error). Response includes `propositions` with `evidence`.
- `docs=brief`: 소스 문서마다 `id`, `title`, `url`, `summary`, `fetched_at`, `has_detail`, `source_type`, `has_raw_file`만 돌려준다(`detail`, `detail_format`, `detail_html` 제외). WebUI 상세 패널의 `출처 문서` 목록이 쓴다. 기본 응답은 바뀌지 않는다.
```bash
curl -s -H "Authorization: Bearer <OAUTH_ACCESS_TOKEN>" \
     "https://claire.example.com/node?id=ent_oauth21_pkce"
```

#### `POST /research` (Owner, NDJSON)
선택한 노드(`node_id`) 또는 문서(`doc_id`) 맥락을 기준으로 웹 grounding 조사와 게이트 판정(`src/claire/retrieval/research.py::contextual_research`)을 수행한다. 선택 본문 필드 `allow_fictional_web_ingest` (`bool`, 기본 `false`, 비불리언 시 `400 allow_fictional_web_ingest_invalid`)를 받는다. `fictional` KB에서는 `judge_gate`의 `worldview_aligned=True`와 `allow_fictional_web_ingest=true`가 모두 충족될 때만 그래프에 적재하며, 아니면 보고서만 반환하고 적재를 보류한다(`verdict: "held_fictional_web_grounding"`).

---

### 2.3 지식 적재 (Ingest) API (WebUI BFF; 공개 API는 `POST /api/v1/kbs/personal/ingest`)

#### `POST /ingest` (Write / Owner)
새로운 웹 URL 또는 텍스트 본문을 지식베이스에 적재하고 온톨로지 지식그래프를 추출한다.
- **헤더**: `Content-Type: application/json`, `Authorization: Bearer <OAUTH_ACCESS_TOKEN>` (또는 세션 헤더)
- **본문 필드**:
  - `payload` (str, 필수): 수집할 웹 페이지/PDF/동영상 URL 또는 적재할 텍스트 본문. 적재 대상은 호출자의 개인 지식베이스이다.
  - `extraction_mode` (str, 필수): `provider`(서버 API로 바로 추출) 또는 `client`(에이전트 플러그인이 연결될 때까지 대기열에 넣음, 응답 `staged: true`). 없거나 다른 값이면 400 `invalid_extraction_mode`. 에이전트 플러그인의 OAuth 2.1 액세스 토큰은 `extraction_mode`와 무관하게 `POST /ingest`·`/ingest-stream`에서 403 `agent_plugin_provider_refused`를 받는다(AED4-rev, MCP `extract_*` 또는 `/api/client-extraction/*` 사용). `GET /stats`의 `extraction_modes`가 이 계정의 선택지이다.
  - `full_content`, `effort` (선택): `provider` 추출에만 적용된다.
```bash
curl -s -X POST https://claire.example.com/ingest \
     -H "Authorization: Bearer <OAUTH_ACCESS_TOKEN>" \
     -H "Content-Type: application/json" \
     -d '{
       "payload": "https://datatracker.ietf.org/doc/html/rfc7636",
       "extraction_mode": "provider"
     }'
```

#### `POST /ingest-stream` (Write / Owner)
긴 적재 파이프라인의 진행 상태를 NDJSON(Newline Delimited JSON)으로 실시간 스트리밍 수신한다.

---

### 2.4 원격 진단 번들 (Support Bundle) API

시스템 텔레메트리, 인박스 실패 내역 및 추적 정보를 안전하게 추출하기 위한 엔드포인트이다. 웹 화면에서는 모든 계정이 `/support/bundles`에서 노트·문서 링크로 번들을 만들고 링크를 복사한다(`/api/support/bundles`, 공개 API는 `/api/v1/support/bundles`, 관리자는 범위 `server`도 고른다, [ACCOUNTS.md](ACCOUNTS.md) §5.9, [TELEMETRY.md](TELEMETRY.md) §3.8).

#### 1) 생성: `POST /api/v1/support/bundles` · `POST /api/support/bundles` (Owner 전용; 옛 `POST /support/bundle`은 `AR10`에서 제거되어 `404`)
공개 v1 API는 `POST /api/v1/support/bundles` (`201 Created`, `src/claire/api/v1/support.py::build_support_handlers`), 콘솔 WebUI BFF는 `POST /api/support/bundles` (`200 OK`)를 사용한다.
```bash
curl -s -X POST https://claire.example.com/api/v1/support/bundles \
     -H "Authorization: Bearer <OAUTH_ACCESS_TOKEN>" \
     -H "Content-Type: application/json" \
     -d '{"scope": "account", "days": 1}'
```
```json
{
  "bundle": {
    "bundle_id": "bundle_20261016_abcd1234",
    "scope": "account",
    "link": "https://claire.example.com/support/bundle/sec_tok_xyz987...",
    "days_covered": 1,
    "expires_at": "2026-10-16T20:30:00Z"
  }
}
```

#### 2) 다운로드: `GET /support/bundle/<token>` (Public)
발급된 6시간 유효 토큰으로 `.tar.zst` 압축 아카이브를 다운로드한다:
```bash
curl -O -J "https://claire.example.com/support/bundle/sec_tok_xyz987..."
```

---

### 2.5 내장 OAuth 2.1 인가 서버와 토큰 모델 (`BO2`–`BO4`)

Claire `api` embeds the OAuth 2.1 Authorization Server (`src/claire/api/oauth.py`, `src/claire/api/oauth_cimd.py`) directly on the canonical origin (`CLAIRE_FQDN`). Any account that signs in to Claire—via local `scrypt` password or any standard OIDC IdP in `/admin/idp`—can authorize MCP clients on `/oauth/authorize` and `/device` (`BO2`).

- **Opaque tokens and SHA-256 digests (`BO3`)**: `/oauth/token` issues cryptographically random opaque access tokens (`1 h` TTL, `OAUTH_ACCESS_TOKEN_TTL`) and refresh tokens (`30 d` TTL, `OAUTH_REFRESH_TOKEN_TTL`). SQLite stores only `sha256:<64-hex>` digests (`claire.db::oauth_tokens`, `oauth_codes`, `oauth_device_codes`, and confidential DCR `oauth_clients.client_secret`). Refresh tokens rotate atomically on single use; replay of a rotated refresh token revokes every active row sharing `token_family_id`.
- **Retired token-exchange and non-standard UX (`BO7`)**: RFC 8693 `token-exchange`, Telegram OAuth approval push/polling, inline consent password step-up / `write_choice`, and `/?t=` login magic links are retired.
- **[결정] Fedify 사이드카는 OAuth 토큰을 쓰지 않는다.** 사이드카에는 계정이 없으므로 계정 귀속 토큰을 받을 수 없다. 사이드카는 내부 연합 API 전용 서비스 자격증명(`data/auth/fedify_service.key`로 서명한 요청)을 쓴다([설계 원칙](../design/ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md) "Decisions in Force" 4, 구현: [FEDERATION.md](FEDERATION.md) §5.2).

---

### 2.6 레거시 상시 이용 토큰 퇴역 (`ER7`, `/tokens` 제거)

기존 수동 API/MCP 상시 토큰(`cb_...`, `api_tokens.json`), 정적 환경변수 토큰(`CLAIRE_INJECT_TOKEN`, `CLAIRE_READONLY_TOKEN`), REST 엔드포인트(`/tokens`, `/tokens/revoke`), 콘솔 화면(`/account/tokens`, `/admin/tokens`), CLI(`claire token`), 텔레그램(`/token`)은 **모두 전면 퇴역·제거되었다**(HTTP `404`). 모든 API/MCP 연동은 OAuth 2.1(§3.1)과 Same-Origin 세션만 사용한다. 기존 `data/auth/api_tokens.json` 파일은 서버 시작 시 읽지 않고 `.retired`로 이름만 변경된다.

### 2.7 연합 발행 API (`/api/federation/*`)

네이티브 연합 액터로 개인 지식 베이스 문서를 발행하거나 발행을 취소한다. 세 경로 모두 싱글 모드와 네트워크 모드에서 동일하게 동작한다(`ALL_MODES`). `active` 상태이고 USERNAME이 있는 계정은 `profile_public`과 무관하게 모두 연합 액터이며, 서버 전체 연합 스위치는 없다. 노트 작성·편집·삭제, 좋아요, 부스트, 인용뿐 아니라 개인 지식 베이스 문서 발행(`POST /api/federation/publish`)도 `profile_public`에 구애받지 않고 활성 액터 상태와 대상 개인 지식 베이스·문서의 공개 여부(`theme.is_public`, `not document.hidden`)만으로 허용된다(`409 profile_private` 없음, [`FEDERATION.md`](FEDERATION.md) 3.1절). `/api/federation/status`의 `discoverable` 필드는 액터의 `Person.discoverable` 불리언(`bool(account.profile_public)`)을 나타낸다. 전체 규칙은 [`FEDERATION.md`](FEDERATION.md) 7.5–7.7절, 스키마는 [`openapi.yaml`](openapi.yaml)에 있다.

| 메서드 | 경로 | 스코프 | 기능 |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/federation/status` | `owner` | 핸들, 액터 상태, `discoverable`(액터의 `Person.discoverable` 불리언, `bool(profile_public)`), 팔로워 수, 대기 중인 작업 수 |
| `POST` | `/api/federation/publish` | `write` | 본문 `{"kb": "<개인 지식 베이스 번호>", "document_id": "<문서 ID>"}`. 공개 개인 지식 베이스의 숨기지 않은 추출 완료 문서만 발행한다. 처음이면 `create`, 다시 호출하면 같은 객체의 `update` 작업을 만든다. 응답 202 |
| `POST` | `/api/federation/withdraw` | `write` | 발행 취소. 본문 `{"object_id": "<객체 ID>"}`. 객체를 지우지 않는다(ActivityPub `Delete`가 아니다): 객체에 발행 취소 시각을 적고, 팔로워에게 제목 「발행을 취소했습니다」와 가림 표시로 바뀐 글을 `Update`로 보낸다. 의견·좋아요·부스트·고유 주소는 그대로 남고, 같은 문서를 다시 발행하면 같은 객체가 원래 내용으로 돌아온다. 응답 202 `{"withdrawn": true, "object_id", "task": {"id", "kind": "update"}}`. 이미 발행 취소한 객체는 404 `object_not_found`. 옛 경로 `/api/federation/retract`는 없다(`FEDERATION.md` §7.6) |

- 발행은 비동기다. 202는 Claire가 객체와 작업을 저장했다는 뜻이고, 사이드카가 5초 안에 작업을 가져가 팔로워의 서버로 전달한다.
- 오류 코드: 400 `invalid_request`, 404 `theme_not_found`·`document_not_found`·`object_not_found`, 409 `not_an_actor`·`theme_not_public`·`document_not_public`·`document_not_extracted`·`document_has_no_body`.
- 철회와 개인 지식 베이스 비공개 전환은 원격 서버에 삭제를 **요청**한다. 원격 서버가 사본을 지운다는 보장은 없다.
- `readonly` 스코프는 발행할 수 없다. 관리자도 다른 계정을 대신해 발행할 수 없다.

---

### 2.8 클라이언트 추출 스테이징 및 제출 API (`/api/client-extraction/*`, `AE5`)

적재 요청이 `extraction_mode = 'client'`(에이전트 플러그인 대기열, 설계 결정 AED4-rev)를 고른 원문이나 클라이언트가 직접 스테이징한 원문을 클라이언트가 추출할 때 사용하는 HTTP REST API다 (`src/claire/api/server.py`, `src/claire/ingest/client_extraction.py`, 스키마 `"agent-extract-v4"`). 모든 경로는 호출자의 개인 지식베이스만 대상으로 하며(`CT4`), 타인 `kb`·`kb_id`·`theme` 매개변수는 거부한다. 세부 4계층 검증 및 옵션 B 서버 임베딩 파이프라인은 [`EXTRACTION.md`](EXTRACTION.md) §9에 있다.

| 메서드 | 경로 | 최소 스코프 | 요청 매개변수 / 본문 | 응답 / 주요 오류 |
| :--- | :--- | :--- | :--- | :--- |
| `POST` | `/api/client-extraction/stage` | `write` | JSON `{url_or_text \| url \| text, title?, source_type?, full_content?: bool (기본 true)}`, JSON `{filename, content_base64, ...}`(디코딩 최대 20 MiB, `MAX_STAGE_BASE64_FILE_BYTES`, 요청 본문 최대 32 MiB), 또는 `multipart/form-data` `file` (PDF·DOCX·ODT·HTML·MD·TXT·RST·ADOC, 최대 100 MiB `MAX_STAGE_FILE_BYTES`, 요청 본문 최대 104 MiB) | 200 `{document_id, kb_id, content_hash, raw_chars, extraction_status: "pending", ...}` / 400 `stage_failed` (신규 `url` 및 `document_id` + `refetch=True` 실패 시 `adapter_recovery`에 `eligible`, `failed_url`, `host`, `failure_reason`, `guide_tool`, `submit_tool`, `sanitized_dom_outline`, `failure_class`, 무산문 `step_diagnostics` 포함) / 400 `invalid_full_content`·`file_required` / 413 `file_too_large` / 429 `server_busy` |
| `GET` | `/api/client-extraction/sources` | `write` | query `status` (기본 `"pending"`, `"all"` 허용), `limit` (기본 `50`) | 200 `{sources: [...], count}` |
| `POST` | `/api/client-extraction/sources/{document_id}/claim` | `write` | 선택 JSON `{client_id?, lease_seconds?: float (기본 600.0), force?: bool}` | 200 `{document_id, claim_token, lease_expires_at, content_hash, ...}` / 400 `invalid_lease_seconds` / 403·503 임베딩 사전 점검 실패 / 409 `claim_conflict` (`force=false` 활성 임대) |
| `POST` | `/api/client-extraction/sources/{document_id}/renew` | `write` | JSON `{claim_token, lease_seconds?: float (기본 600.0)}` | 200 `{document_id, claim_token, lease_expires_at}` / 400 `invalid_lease_seconds` / 409 |
| `POST` | `/api/client-extraction/sources/{document_id}/release` | `write` | 선택 JSON `{claim_token?: str}` | 200 `{ok: true, document_id, kb_id, released, was_claimed, extraction_status, previous_claimed_by_client_id}` / 400 `invalid_claim_token` / 404 `document_not_found` / 409 `document_not_pending`·`claim_mismatch`·`claim_conflict` |
| `GET` | `/api/client-extraction/spec` | `readonly` | None (the route reads no `kb` and no `worldview` query). | 200: `schema_version` (`agent-extract-v4`), `workflow`, `staging_limits`, `lease_policy`, `conflict_recovery`, TBox fields (`tbox_version`, `classes`, `class_hierarchy`, `relation_axioms`), the canonical prompts (one extraction prompt for each personal knowledge base: the agent judges the worldview of each entity and each relation), and payload spec (`detail_rules` absent). |
| `GET` | `/api/client-extraction/sources/{document_id}` | `write` | query `claim_token?`, `offset?`, `limit?` (기본 `32000`자), `line_offset?`, `line_limit?`, `full_content?` (`true` 기본) | 200 nonce-bound `<untrusted_source_document nonce="..." document_id="..." sha256="...">` 프레이밍 원문 조각 + `expected_content_hash` |
| `POST` | `/api/client-extraction/sources/{document_id}/submit` | `write` | JSON `{claim_token, expected_content_hash \| content_hash, payload \| 인라인 필드, dry_run?: bool}` (`ConfigDict(extra="forbid", strict=True)`); `payload`의 필드는 `GET /api/client-extraction/spec`의 `json_schema`가 정본이다. 관계의 `fact`·`confidence`·시간 필드·`evidence`와 엔티티의 `observation_metadata`·`based_on`·`evidence`는 스키마에 없으며, 보내면 `schema_validation_error`가 된다 ([`EXTRACTION.md`](EXTRACTION.md) §9). `payload.schema_version`은 필수이며 `"agent-extract-v4"`이다(다른 버전은 `unsupported_schema_version`). 엔티티와 관계마다 `worldview`(`real` 또는 `fictional`)가 필수이고, 엔티티는 `observations`(현실 세계에서 참인 진술) 외에 선택 필드 `fictional_observations`(허구 안에서만 참인 진술)를 가질 수 있다. `payload.judgements`(봉투 필드, 엄격)는 `dry_run`의 `judgement_requests`에 대한 답을 `request_id` 키로 담는다: `same_entity` → `{same_entity}`, `relationship` → `{relation_type(시드 타입 또는 null), direction, confidence, reason}`, `watch` → `{watch_enabled, watch_interval_days, watch_reason}` | 200 `{ok: true, committed: !dry_run, extraction_origin: "agent_plugin", judgement_requests: [...] (dry_run), judgements: {answered, unanswered, unused, watch} (커밋), relations_dropped: [...], warnings: [{field, code, message}], ...}` / 422 (`tbox_abstract_class`, `tbox_domain_violation`, `tbox_cycle_detected`, `relation_self_loop`, `dangling_relation_endpoint`, `unknown_judgement_request`, `judgement_kind_mismatch`, `invalid_judgement_relation_type`, `bridge_homonym_disjoint_blocked`, 요약·AsciiDoc·근거 span 검증 실패) / 409 `content_hash_mismatch`·임대 불일치 / 503 `embedding_failed` / 500 `dry_run_failed`·`commit_failed`. 오류가 있는 페이로드(판단 오류 포함)는 `dry_run`에서도 422이며, 본문은 `{ok: false, error: "validation_failed", errors: [{field, code, message}]}`이다(MCP `extract_submit` 결과도 같다). API v1의 422 본문은 `ok`가 false인 submit 응답이고 코드는 `errors[].code`에 있다. 깨끗한 `dry_run` 뒤 커밋 트랜잭션이 찾은 오류(두 호출 사이의 상태 변경)만 최상위 `error` 코드를 가진 422가 된다. 관계 끝점은 페이로드 엔티티의 정확한 이름(앞뒤 공백 제거) 또는 `source_id`·`target_id`이며, 서버는 지식베이스의 다른 엔티티를 이름으로 찾지 않는다. 커밋의 엔티티 해석 뒤에 자기 루프·도메인 위반·순환이 된 관계는 저장하지 않고 커밋 결과 `relations_dropped`(`field`, `code`, `message`)로 알린다. 오류가 없는 `dry_run`은 `judgement_requests`를 반환한다: API 경로가 모델에 묻는 같은 엔티티·관계·감시 판단이며, 항목마다 `request_id`, `kind`, `status`(`open`, `answered`, `answered_by_entity_id`, `not_reached`: 앞 후보의 SAME 답으로 엔티티가 병합되어 답이 필요 없는 요청), `worldview`, 서버 프롬프트 원문 `prompt`가 있다. 서버는 claim마다 발급한 `request_id`를 기록한다([`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md) v83). 답이 뒤의 요청을 바꿀 수 있으므로 에이전트는 답을 넣고 `dry_run`을 다시 실행한다. 이전 답은 모두 `payload.judgements`에 남기고(뺀 답의 요청은 다시 `open`이 된다) `open` 요청이 없을 때까지 `dry_run`을 반복한다. 횟수 제한은 없다. 이 반복 규칙과 별도로, 같은 grant(계정과 OAuth 클라이언트, 클라이언트가 없으면 자격증명)의 호출은 1시간 슬라이딩 창에서 `stage` 120회, 원문 읽기 1,200회, `submit`(`dry_run`과 커밋) 600회로 제한된다(`src/claire/api/extraction_rate_limit.py`). 한도를 넘으면 `429`와 `Retry-After` 헤더, 본문 `{ok: false, error: "rate_limited", bucket, limit, window_seconds, retry_after_seconds, message}`를 준다(MCP는 같은 객체를 결과로 준다). MCP, API v1, 이 경로가 같은 한도를 함께 센다. 새 claim, 커밋, 재스테이징은 발급한 id를 삭제하므로 새 claim 뒤에는 `dry_run`을 다시 실행한다. 이 claim에 발급하지 않은 id는 `unknown_judgement_request`, 답의 모양이 id의 종류와 다르면 `judgement_kind_mismatch`, 시드 타입이 아닌 `relation_type`은 `invalid_judgement_relation_type`다. `entity_id`가 가리키는 후보에 보낸 `same_entity: false`는 효과가 없고(참조가 SAME 답이다) `dry_run` 경고 `judgement_ignored_by_entity_id`(`field`는 `judgements.<request_id>`)가 된다. 실행이 묻지 않은 답은 효과가 없고 `dry_run` 경고 `agent_unused`(`field`는 `judgements.<request_id>`)와 커밋 기록 `judgements.unused`가 된다. 답이 없는 요청은 안전 기본값(병합 없음, 교차 링크 없음, 감시 필드 변경 없음)을 받고 `agent_unanswered`로 기록된다(`meta.client_extraction.judgements`, `resolution_log`, `relation_log`). 커밋 결과와 `meta.client_extraction.judgements`의 `unused`는 커밋이 묻지 않은 페이로드 답의 id이고, `watch`는 `answered`·`agent_unanswered`이며 감시 질문이 없었으면 `null`이다. 엔티티의 `entity_id`는 저장된 엔티티를 해석기의 첫 후보이자 SAME 답으로 넣고, 그 후보는 다른 후보와 같은 게이트를 거친다. 해석기가 그 엔티티를 참조에 병합하지 않으면(Gate 1 또는 Gate 3이 다른 엔티티에 병합하거나 해석기가 새 엔티티를 만들면) `dry_run` 경고 `entity_reference_not_used`가 나온다. 커밋 뒤 문서 병합 후보 검사가 개정 검사로 실행된다 |

---

## 3. MCP (Model Context Protocol) 연동 및 도구 가이드

Claire Bible은 외부 AI 에이전트가 지식베이스를 탐색할 수 있도록 **Model Context Protocol (MCP)** 공식 사양을 지원한다.

- **엔드포인트**: `POST /mcp` (Streamable / Stateless HTTP JSON-RPC 2.0, JSON responses). `ROUTE_POLICY` gives `GET`, `HEAD`, and `POST /mcp` the access level `read`. A call without a credential gets `401` with `WWW-Authenticate: Bearer ... resource_metadata="{public_origin}/.well-known/oauth-protected-resource"` [code] (`src/claire/api/security.py`).
- **임베딩 아키텍처**: 별도 컨테이너 없이 `claire_api` Starlette 프로세스 내부에서 직접 마운트 서빙. 동기 MCP 도구는 asyncio 이벤트 루프를 막지 않도록 오프로드한다: `extract_stage`의 아웃바운드 URL 및 `document_id` `refetch=True` 수집은 `src/claire/ingest/fetchers/http.py::run_outbound` 스레드 풀을 사용하고, 나머지 동기 MCP 도구는 `asyncio.to_thread`로 실행한다.
- **LLM 쿼터 격리 (Zero Server LLM Inference)**:
  - 모든 읽기·기여·스테이징·조회·Case 맥락 조사(`timeline_research`) MCP 도구는 **순수 SQLite 쿼리 및 FTS5 검색 엔진만 사용**하여 서버 LLM 추론 호출이나 서버 측 외부 검색 API 키 호출을 일으키지 않는다.
  - 유일한 프로바이더 호출 예외는 `extract_submit`(`dry_run` 포함)의 엔티티 임베딩 배치 사전 계산(`embed_many`, `AED7`) 및 `extract_claim` 임베딩 사전 점검이다(상세 경계는 §3.5 참조).
- **`ContextVar[Principal]` 기반 계정 격리**:
  - `AuthenticationMiddleware`가 인증한 주체는 `mcp_tools.current_principal` (`ContextVar[Principal | None]`)을 통해 MCP 도구 함수 실행 컨텍스트로 전달된다.
  - 모든 MCP 도구의 `_kb_id` 해석은 `current_principal`의 `account_id`의 개인 지식 베이스와 공유 지식 베이스(공개)로만 조회 및 접근을 제한한다. 타 계정 소유 테마 지정 시 존재를 은닉하기 위해 `None`을 반환한다.
- **DB 연결 분리 및 쓰기 가드**:
  - 읽기 도구의 `_conn`은 `dbm.connect_existing(db_file, readonly=True)`로 읽기 전용 연결을 열고 DDL(`init_db`)을 실행하지 않는다.
  - 쓰기 도구(`contrib_submit` 및 `AE5` 클라이언트 추출 쓰기 도구)는 `require_mcp_write_scope()`로 `write`/`owner` 스코프를 강제하고, `AE5` 도구는 호출자 개인 지식베이스만 허용한다(`CT4`). 또한 `mcp_telemetry.client_id`는 OAuth 인가(`oauth:<id>`), 상시 토큰(`api:<id>`), 세션/환경 채널(`env:*`) 단위로 호출 출처를 기록한다.
- **포트 보존 호스트 검증**:
  - MCP `TransportSecuritySettings`의 `allowed_hosts`에 포트를 보존한 호스트 값(`localhost:port`, `127.0.0.1:port`, `fqdn:port`)을 등록하여 비표준 포트 환경에서의 DNS 리바인딩 보호와 정상 통신을 양립한다.

---

### 3.1 MCP 인증 메커니즘

MCP 클라이언트는 다음 두 가지 방식 중 하나로 `/mcp`에 접속할 수 있다(레거시 수동 상시 토큰 `cb_...`는 `ER7`에서, Rauthy 외부 Resource Server 모드와 `/api/me/mcp/clients`는 `BO1`에서 퇴역하였다):

#### 방법 1: 세션 토큰 (테스트/로컬 `Authorization: Bearer` 용, `X-Session`은 `RC5`에서 퇴역)
세션 토큰을 `Authorization: Bearer`로 전달한다. 공개 `X-Session` 헤더와 텔레그램 `/web`, `/webro` 매직 링크 발급 경로는 각각 `RC5`, `RC0`에서 퇴역하였다.

#### 방법 2: 내장 OAuth 2.1 인가 서버 (`BO2`–`BO4`, `BO7`, `BO9`)
Claire `api` serves both OAuth 2.1 Authorization Server and Protected Resource roles (`src/claire/api/oauth.py`, `src/claire/api/oauth_cimd.py`):
- **Discovery**: `GET` / `HEAD /.well-known/oauth-protected-resource` (and `/mcp` alias) returns `resource: "{public_origin}/mcp"`, `resource_name: mcp_display_name(site_name)` (`<CLAIRE_SITE_NAME> MCP` unless already ending in `MCP`, default `"Claire Bible MCP"`), and `authorization_servers: ["{public_origin}"]`. `GET` / `HEAD /.well-known/oauth-authorization-server` (RFC 8414) advertises `authorization_endpoint`, `token_endpoint`, `registration_endpoint`, `revocation_endpoint`, `device_authorization_endpoint`, `code_challenge_methods_supported: ["S256"]`, `client_id_metadata_document_supported: true`, and `authorization_response_iss_parameter_supported: true`.
- **Client identification (CIMD + DCR)**: Clients can identify via an HTTPS Client ID Metadata Document URL (`src/claire/api/oauth_cimd.py::fetch_cimd_metadata`, SSRF-hardened with DNS IP validation via `src/claire/ingest/fetchers/http.py::check_ip_safety`, pinned IP connect, `follow_redirects=False`, 5s timeout, 64 KiB cap, 256-entry LRU cache + 30s negative cache, per-IP rate limit) or register via `POST /oauth/register` (RFC 7591). Registration limits (security review RATE-3): a body of at most `src/claire/api/oauth.py::DCR_MAX_BODY_BYTES` (16 KiB, else 413), 1 to 16 `redirect_uris` of at most `src/claire/api/oauth_cimd.py::MAX_REDIRECT_URI_LENGTH` (2048) characters, a `client_name` cut to 120 characters, and at most `src/claire/api/oauth.py::DCR_DAILY_REGISTRATION_CAP` (1000) registrations in 24 hours for the server (else 429). The daily cleanup task of the `api` process (`src/claire/store/db.py::prune_unused_oauth_clients`) deletes a client of `/oauth/register` that got no token in `src/claire/store/db.py::OAUTH_UNUSED_CLIENT_TTL` (24 hours) and has no open code, transaction, or device code.
- **Authorization, RFC 8707 `resource`, and Device Flow**: `GET` / `POST /oauth/authorize` requires PKCE `S256`, validates `redirect_uri` and RFC 8707 `resource` (`canonical_mcp_resource(public_origin)` = `"{public_origin}/mcp"`; mismatch returns `invalid_target`), redirects unauthenticated browsers to `/login?tx=...`, renders explicit consent showing `client_name`, `client_id` (CIMD origin or `"Registered client"`), signed-in account, requested scope (`readonly` / `write`), and target `resource`, and returns `code` + `iss` (RFC 9207). Copying an unbound (`account_id IS NULL`) `/login?tx=<tx>` URL into another browser is supported on direct top-level document navigation (`Sec-Fetch-Site` in `none`/`same-origin`, `Sec-Fetch-Mode: navigate`, `Sec-Fetch-Dest: document`, rejecting cross-origin `Origin`/`Referer`): `GET /login?tx=<tx>` binds `__Host-claire_oauth_tx` to that browser and routes according to that browser's own session (redirecting straight to `/oauth/authorize?tx=<tx>` when already authenticated and step-up is satisfied, prompting step-up `reauth_required` / OIDC `reauth=1` when stale for `write`/Mastodon, or rendering normal sign-in when unauthenticated). Already account-bound transactions and cross-site requests are rejected, and `POST /login`, OIDC start/callback, and `GET`/`POST /oauth/authorize?tx=` continue enforcing matching `__Host-claire_oauth_tx`. Headless clients use `POST /oauth/device_authorization` + `/device` (RFC 8628). The approval of a grant with `write` scope (and of each grant of the Mastodon-compatible client API) needs a sign-in within `src/claire/api/principal.py::STEP_UP_WINDOW_SECONDS` (security review AUTH-2): with an older sign-in, `/oauth/authorize` answers 303 to `/login?tx=<tx>&notice=reauth_required` and keeps the transaction, and `/device` answers 303 to `/login?next=/device?user_code=<code>&notice=reauth_required`; after the sign-in the browser comes back to the consent page. A read-only grant needs no new sign-in. The consent page of a client that registered itself (`/oauth/register` or `POST /api/v1/apps`) shows a warning that Claire did not verify the client (`auth.oauth.unverified_client`), and `/device` tells the person to approve only a code that they started (`auth.device.own_code_only`, RFC 8628 Section 5.4).
- **Opaque tokens and `XD3` lifecycle coupling**: `/oauth/token` validates PKCE `S256`, `redirect_uri`, `resource`, and active account status, issuing opaque `sha256:`-hashed access (`1 h`) and refresh (`30 d`) tokens (never promoted to `owner`). Single-use refresh rotation revokes the entire `token_family_id` on replay. The tokens of an authorization code have the family `src/claire/store/db.py::oauth_code_family_id`: a second use of the code fails and revokes them (RFC 6749 Section 4.1.2, security review AUTH-6). `POST /api/me/password` revokes all OAuth tokens of the account (`src/claire/store/db.py::end_account_oauth_access`, security review AUTH-2). Account suspension, deletion, IdP `invalid_grant` cutoff (`src/claire/api/accounts_routes/idp_status.py`), or OIDC Back-Channel Logout immediately revokes all active `oauth_tokens` (`XD3`).
- **Grant management**: Users inspect and revoke active grants on `/account/mcp` (`GET`/`POST`/`DELETE /api/me/oauth/grants` and `/api/v1/me/oauth/grants`) or via `POST /oauth/revoke` (RFC 7009).
- **Second API family (client applications, unit `FNU5`)**: the same server gives tokens for the Mastodon-compatible client API ([`FEDERATION.md`](FEDERATION.md) Section 41). An application registers with `POST /api/v1/apps` (`oauth_clients.api` = `mastodon`), can use a redirect address with an own scheme, needs no PKCE, asks for the scope names of that API, and gets a token of the audience `{public_origin}/api/mastodon` that ends after `src/claire/store/db.py::OAUTH_APPLICATION_TOKEN_TTL` (365 days) and has no refresh token. The rules of this section for MCP clients (PKCE `S256`, `https` or loopback redirect, scopes `readonly`/`write`, audience `{public_origin}/mcp`, 1 hour and refresh rotation) do not change, and no token is valid for the two audiences. The grants of the two families are in the same list of `/account/mcp`.

---

### 3.2 제공 툴셋 (40종 도구, 서버 `mcp_display_name(site_name)` 기본 `"Claire Bible MCP"` `v0.2.0`)

`MCPServer(mcp_name, title=mcp_name, version="0.2.0", instructions=...)` (`mcp_name = mcp_display_name(CLAIRE_SITE_NAME)`, 기본값 `"Claire Bible MCP"`)가 `<domain>_<action>` 규칙의 40종 도구와 MCP `ToolAnnotations`(`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`)를 제공한다. 모든 읽기·그래프·문서 도구(`kb_list`, `agent_list`, `adapter_guide`, `adapter_submission_list`, `adapter_submission_get` 제외)는 `kb`가 필수이며(`kb="personal"` 또는 `kb_list()`가 돌려주는 18자리 번호, `CT23`), 알 수 없거나 접근 권한이 없는 지식베이스는 `kb_not_found`로, 없는 항목은 `not_found`로 통일해 반환한다. 클라이언트 추출 도구는 호출자 개인 지식베이스만 대상으로 하며(`CT4`), 쓰기 작업은 `require_mcp_write_scope()`로 `write` 또는 `owner` 스코프를 검사한다.

#### 1) 읽기 전용 탐색 도구 (11종)

| 툴 이름 | 입력 파라미터 | 주요 역할 및 특징 |
|---|---|---|
| `kb_list` | (없음) | 호출자의 개인 지식베이스(`kb="personal"` / 18자리 번호)와 접근 가능한 공유 지식베이스 목록, 역할, DB 최신 `knowledge_type`·`effective_knowledge_type`(개인 KB는 둘 다 `null`) 반환 (`src/claire/api/mcp_tools.py::_visible_kb_counts`로 `kb_overview_impl`과 엔티티·관계 수 일치). |
| `kb_overview` | `kb: str\|int`, `include_stats: bool = True` | 엔티티·원천 유형 분포, 주요 허브 노드, 교차 검증 엔티티, DB 최신 `knowledge_type`·`effective_knowledge_type`(개인 KB는 둘 다 `null`), 레코드 통계(`src/claire/api/mcp_tools.py::kb_overview_impl`) 요약. |
| `layer_list` | `kb: str\|int` | 구독 중인 레이어, `CB8` 정본 KB 해석, 활성 테마 목록 반환 (`src/claire/api/mcp_tools.py::layer_list_impl`, `readonly` 스코프). |
| `bridge_list` | `kb: str\|int`, `entity_id: str?` | 활성 교차 레이어 브리지 메타데이터 조회 (`src/claire/api/mcp_tools.py::bridge_list_impl`, `readonly` 스코프). |
| `entity_search` | `kb: str\|int`, `query: str`, `entity_type: str?`, `near_ids: list[str]?`, `limit: int = 8` | 정확 이름·별칭 일치 및 FTS5 전문 랭킹 결합 검색, 각 항목에 `worldview`·`mixed` (`src/claire/api/mcp_tools.py::entity_search_impl`: 숨김 엔티티 필터링용 FTS 여유 폭 확대 적용, LLM 호출 0). |
| `entity_get` | `kb: str\|int`, `entity_id: str`, `full: bool = False`, `include_inferred: bool = True`, `as_of: str?`, `include_bridges: bool = False` | 단일 노드 상세 정보(관찰 목록, 엔티티의 `worldview`·`mixed`, 관찰마다의 `observation_worldviews`, 활성 `propositions`와 `evidence`(명제마다 `worldview`), 타입 1홉 이웃(`relation_worldview`), 연결 문서 최대 10건) 조회 (`src/claire/api/mcp_tools.py::entity_get_impl`; `include_bridges=True`이면 격리된 `[Reference Layer: <theme> (<worldview>)]` 블록을 `src/claire/store/queries.py::format_reference_layer_blocks`로 반환, 잘못된 `as_of`는 `invalid_temporal_interval`). |
| `graph_neighbors` | `kb: str\|int`, `entity_ids: list[str]\|str`, `exclude_ids: list[str]?`, `limit: int = 50`, `directed: bool = False`, `include_inferred: bool = True`, `as_of: str?` | **탐색의 핵심 단위**. 여러 노드의 중복 제거된 1홉 이웃을 `degree` 내림차순으로 합집합 조회 (`src/claire/api/mcp_tools.py::graph_neighbors_impl`; `directed`, `include_inferred`, `as_of`, `invalid_temporal_interval` 지원). |
| `graph_path` | `kb: str\|int`, `from_id: str`, `to_id: str`, `max_hops: int = 4`, `directed: bool = False`, `include_inferred: bool = True`, `as_of: str?` | 두 노드 사이의 최단 유향(`directed=true`) 또는 무향(`directed=false`) 연결 경로(BFS) 탐색 (`src/claire/api/mcp_tools.py::graph_path_impl`, `invalid_temporal_interval` 지원). |
| `graph_context` | `kb: str\|int`, `entity_ids: list[str]`, `compact: bool = True`, `include_inferred: bool = True`, `as_of: str?`, `include_bridges: bool = False` | 최대 10개 노드의 관찰, 관계, 출처 요약을 결정론적으로 종합 반환하는 **탐색 종료 단계 툴** (`src/claire/api/mcp_tools.py::graph_context_impl`; `include_bridges=True`이면 `[Reference Layer: ...]` 블록 분리 출력, `invalid_temporal_interval` 지원). |
| `doc_list` | `kb: str\|int`, `limit: int = 30`, `since: str?`, `query: str?` | 최신 가시 문서 목록 조회, 문서마다 `statement_counts` (`limit` 최대 100 하드캡, `since`는 Unix 초·`YYYY-MM-DD`·RFC 3339이고 오프셋이 없으면 UTC(§1.8), 제목/URL 부분 검색). |
| `doc_get` | `kb: str\|int`, `document_id: str` | 단일 문서 제목, 요약, 렌더링 본문, URL, 메타데이터, `statement_counts`, 노드마다 `worldview`·`mixed` 조회 (`mark_seen` 부작용 없음, `fetched_at`은 `2026-11-30T13:04:33.215Z` 형식의 UTC 텍스트(§1.8)). |

#### 2) 지식 베이스 기여 및 신디케이션 도구 (2종)

| 툴 이름 | 입력 파라미터 | 스코프 / 제약 | 주요 역할 |
|---|---|---|---|
| `contrib_candidates` | `kb: str\|int?`, `theme: str\|int?`, `remote_kb: int?`, `include_uploads: bool = False` | 읽기 (`readonly`) | 개인 지식베이스의 문서 중 지정한 공유 지식베이스(`kb="personal"` 포함), 테마, 또는 원격 공유 지식베이스에 맞는 후보 점수 계산 (`firewall_blocked` 원격 KB 제외, LLM 호출 0). 대상의 문서마다 방화벽 미리보기 `refusal`(`null`, `worldview_unjudged`, `worldview_no_real_statement`, `worldview_firewall_blocked`), `kept_statements`, `dropped_statements`를 준다(`src/claire/collaboration/contributions.py::transfer_preview`). |
| `contrib_submit` | `document_ids: list[str]`, `kb: str\|int?`, `case_id: str?`, `theme: str\|int?`, `remote_kb: int?` | `write` | 개인 지식베이스의 문서를 공유 지식베이스(`case_id` 지정 시 해당 Case 연결 포함), 테마, 또는 원격 공유 지식베이스에 기여 제출. 방화벽은 대상마다 적용되어, 문서를 거부한 대상은 `state: "skipped"`와 `reason`(`worldview_unjudged`, `worldview_no_real_statement`, `wrong_knowledge_type` 등)을 가진다. |

#### 3) 클라이언트 주도 추출 도구 (7종, `AE5` / `AED9`)

| 툴 이름 | 입력 파라미터 | 스코프 / 제약 | 주요 역할 |
|---|---|---|---|
| `extract_spec` | `kb: str\|int?` | 읽기 (`readonly`) | 권위 있는 추출 명세(`workflow`, `staging_limits`, `lease_policy`, `conflict_recovery`, `schema_version`, 정본 `prompts`, `json_schema`, TBox `ontology`, `framing_rules`, `summary_rules`, `asciidoc_rules`, `model_rules`, `embedding_policy`; `detail_rules` 없음) 반환. 개인 지식베이스마다 같은 명세 하나를 쓰며, 에이전트가 엔티티와 관계마다 세계관을 판정한다(`kb`는 읽기 접근만 검사: `invalid_kb`, `kb_not_found`; 빈 `kb=""`는 생략으로 취급). |
| `extract_stage` | `url?`, `text?`, `filename?`, `content_base64?`, `document_id?`, `title?`, `source_type?`, `full_content: bool = True`, `force: bool = False`, `refetch: bool = False`, `renditions?` (`concise`·`academic`: 대표 정리본 외에 더 만들 정리본. `extract_read`가 `rendition_prompts`를 주고 `extract_submit`의 `payload.renditions`가 그 본문을 담는다), `kb?` | `write` (`CT4` 개인 KB, `openWorldHint: true`) | 서버 LLM 없이 URL, 일반 텍스트 또는 `content_base64` 파일(PDF·DOCX·ODT·HTML·MD·TXT·RST·ADOC)을 `pending` 상태로 스테이징하거나 기존 `document_id`를 재추출(`force=True`, 선택적 `refetch=True`)용으로 다시 연다. 에이전트 플러그인의 요청은 서버 API를 쓰지 않으므로 `mode` 매개변수가 없다(AED4-rev). URL 수집과 `document_id` `refetch=True`는 `src/claire/ingest/fetchers/http.py::run_outbound`로 실행하며, `stage_failed` 시 `adapter_recovery`에 기존 필드(`eligible`, `failed_url`, `host`, `failure_reason`, `guide_tool`, `submit_tool`, `sanitized_dom_outline`)와 함께 `failure_class`(`ssrf_blocked`, `tombstoned`, `access_denied`, `not_found`, `bot_challenge`, `paywall`, `ssl_error`, `media_unsupported`, `timeout`, `thin_content`, `fetch_error`) 및 무산문 `step_diagnostics`(`{"step", "outcome", "http_status", "reason"}`, `outcome`은 `ok`/`http_error`/`thin`/`blocked`/`low_quality`/`error`/`skipped`)를 포함한다. |
| `extract_queue` | `status: str? = "pending"`, `limit: int = 50`, `kb?` | `write` (`CT4` 개인 KB) | 개인 지식베이스의 스테이징 대기 목록 조회. |
| `extract_claim` | `document_id: str`, `claim_token: str?`, `client_id: str?`, `lease_seconds: float\|int = 600.0`, `force: bool = False`, `kb?` | `write` (`CT4` 개인 KB) | 임베딩 사전 점검(fail-fast) 후 600초 기본 슬라이딩 임대로 대기 문서를 선점(`client_id` 미지정 시 OAuth 클라이언트 자동 추론)하거나 `claim_token` 전달 시 기존 임대를 연장. `force=True`이면 `extracted`/`failed` 문서를 다시 열거나 이전 `claim_token` 없이도 동일 계정의 활성 임대를 원자적으로 인수(이전 토큰 무효화 및 발급된 `client_judgement_requests` 삭제)한다. `force=False`이면 활성 임대는 `409 claim_conflict`를 반환한다. 비어 있지 않은 `claim_token`과 `force=True`를 함께 보내면 `invalid_request`로 거부한다. |
| `extract_release` | `document_id: str`, `claim_token: str?`, `kb?` | `write` (`CT4` 개인 KB) | 동일 계정이 보유한 `pending` 스테이징 문서의 활성 임대를 명시적으로 해제해 재선점 가능 상태로 돌린다(할당량 버킷 미소모). `claim_token`을 주면 compare-and-swap으로 일치 여부를 검사하고(불일치 시 `409 claim_mismatch`), 생략하면 호출자 개인 KB가 소유한 활성 임대를 해제하고 발급된 `client_judgement_requests`를 정리한다(미선점 `pending` 문서는 멱등 성공 `released: false`). |
| `extract_read` | `document_id: str`, `claim_token: str?`, `offset: int = 0`, `limit: int?`, `full_content: bool = True`, `line_offset: int?`, `line_limit: int?`, `kb?` | `write` (`CT4` 개인 KB, 격리 서브에이전트 전용) | 난수 nonce가 포함된 `<untrusted_source_document nonce="..." document_id="..." sha256="...">` 태그로 감싼 원문 조각(기본 `32000`자 또는 줄 슬라이스), `expected_content_hash`, 연장된 `lease_expires_at`(유효 `claim_token` 전달 시), 그리고 `offset == 0`에서 `reference_lexicon`·`rendition_prompts` 반환. |
| `extract_submit` | `document_id: str`, `claim_token: str`, `expected_content_hash: str`, `payload: dict`, `dry_run: bool = False`, `kb?` | `write` (`CT4` 개인 KB) | 임베딩 사전 점검(`dry_run` 포함) 및 `ConfigDict(extra="forbid", strict=True)`, 엔티티와 관계마다 필수 `worldview`, `renditions`, 요약·AsciiDoc·근거 span·TBox(`tbox_abstract_class`, `tbox_domain_violation`, `tbox_cycle_detected`, `relation_self_loop`) 4계층 검증(단위의 유효 세계관 적용: 현실 엔티티와 허구 엔티티는 병합하지 않고, 유효 세계관이 `real`이 아닌 엔티티는 `same_as`를 갖지 않는다; 스키마에 없는 필드는 `schema_validation_error`, 단언 관계의 confidence는 서버가 1.0으로 저장; 시드 타입이 아닌 엔티티·관계 타입은 오류가 아니라 `dry_run` 경고 `unknown_entity_type`·`unknown_relation_type`이며 커밋은 API 경로처럼 provisional로 저장; 요약은 형식 검사만 하고 `clean_plain_summary` 결과를 저장; 관계 끝점은 페이로드 엔티티의 정확한 이름 또는 `source_id`·`target_id`이며 그 밖의 이름은 `dangling_relation_endpoint`), `dry_run` 및 커밋 직전 슬라이딩 임대 연장, `propositions`/`proposition_evidence`·1홉 `RULE_SYMMETRY`·`RULE_CONTRADICTION` 태깅, 옵션 B `embed_many` 배치 서버 임베딩 계산(BYOK 무폴백 / `server_tier="none"` 시 서버 관리자 키 사용) 후 원자적 커밋(`extraction_origin = "agent_plugin"`, 엔티티·근거·관계마다 판정한 세계관 저장). `dry_run`도 엔티티 임베딩을 계산하므로 공급자 실패 시 `embedding_failed`(HTTP 경로는 503)가 될 수 있고, 커밋은 `dry_run`이 캐시에 넣은 벡터를 쓴다. 오류가 있는 페이로드는 `dry_run`에서도 `{ok: false, error: "validation_failed", errors: [{field, code, message}]}`를 준다. 커밋 결과는 `permalink_url`(문서의 실버코드 주소. 서버에 공개 주소 설정이 없으면 `null`)과 `client_name`(에이전트 플러그인 이름), `relations_dropped`(커밋의 엔티티 해석 뒤에 자기 루프·도메인 위반·순환이 되어 저장하지 않은 관계), `judgements`(`answered`, `unanswered`, `unused`: 커밋이 묻지 않은 페이로드 답의 id, `watch`: `answered`·`agent_unanswered`, 감시 질문이 없었으면 `null`)를 포함한다. `payload.schema_version`은 필수이며 `"agent-extract-v4"`이다. 오류가 없는 `dry_run`은 `judgement_requests`(같은 엔티티·관계·감시 판단, 항목마다 `request_id`와 서버 프롬프트 원문)를 반환하고, 에이전트는 `payload.judgements`에 `request_id` 키로 답한 뒤 `dry_run`을 다시 실행한다. 이전 답은 모두 남기고(뺀 답의 요청은 다시 `open`이 된다) `open` 요청이 없을 때까지 반복한다. 횟수 제한은 없다. 이 반복 규칙과 별도로 `extract_stage`, `extract_read`, `extract_submit`은 grant(계정과 OAuth 클라이언트)마다 1시간 슬라이딩 창의 호출 한도(각각 120, 1,200, 600회, `src/claire/api/extraction_rate_limit.py`, HTTP 경로와 함께 센다)를 가지며, 한도를 넘은 호출은 `{ok: false, error: "rate_limited", bucket, limit, window_seconds, retry_after_seconds, message}`를 결과로 받는다. 새 claim, 커밋, 재스테이징은 발급한 id를 삭제하므로 새 claim 뒤에는 `dry_run`을 다시 실행한다. 판단 오류 `unknown_judgement_request`·`judgement_kind_mismatch`·`invalid_judgement_relation_type`, `dry_run` 경고 `entity_reference_not_used`·`judgement_ignored_by_entity_id`·`agent_unused`(`field`는 `judgements.<request_id>`), 커밋 기록 `agent_unused`(`judgements.unused`)·`agent_unanswered`는 위 §2.8 `submit` 행과 같다. `warnings`의 각 항목은 `{field, code, message}` 객체이며, API v1 `POST /api/v1/extraction/sources/{document_id}/submit` 응답(스키마 `ExtractionSubmitWarning`)도 같은 객체를 준다. 커밋 뒤 문서 병합 후보 검사가 개정 검사로 실행된다. |
| `adapter_guide` | 없음 | 읽기 (`readonly`) | 에이전트 제출 `submitted.<slug>` `web_adapter` 플러그인 작성 규칙, `claire.plugin_sdk` 허용 내보내기, AST 허용/금지 목록, 아카이브 제한, 서버 제출 정책 상태 및 최소 예제 파일 반환 (`src/claire/plugin_host/submissions.py::build_adapter_authoring_guide`). |
| `adapter_submit` | `failed_url: str`, `plugin_id: str`, `archive_base64: str`, `summary: str`, `model?: str` | `write` | Base64 인코딩된 `submitted.<slug>` `web_adapter` ZIP 아카이브를 코드 실행 없이 결정론적 Gate A–C로 검증해 제출 (`src/claire/plugin_host/submissions.py::submit_adapter_archive`). 정적 거부 시 `ok: false`, `status: "rejected_static"`, `static_findings` 반환. |
| `adapter_submission_list` | `status?: str`, `limit: int = 50`, `cursor?: str` | 읽기 (`readonly`) | 호출자 본인이 제출한 어댑터 목록을 상태 필터 및 커서 페이지네이션으로 조회 (`src/claire/plugin_host/submissions.py::list_submissions`). |
| `adapter_submission_get` | `submission_id: str` | 읽기 (`readonly`) | 호출자 본인이 제출한 단건 어댑터의 상태, 정적 검사 결과, 리뷰·적합성 결과, 결정 메타 조회 (`src/claire/plugin_host/submissions.py::get_submission`; 타 계정 소유 또는 미존재 시 `not_found`). |

#### 4) 공유 KB Case 협업 및 다중 에이전트 서기 연맹 타임라인 도구 (16종, `CASES` / `SCRIBE`)

| 툴 이름 | 입력 파라미터 | 스코프 / 제약 | 주요 역할 |
|---|---|---|---|
| `agent_list` | `include_revoked: bool = True` | 읽기 (`readonly`) | 호출자 계정의 등록된 LLM 에이전트 서기 연맹 정체성 목록 조회 (`src/claire/api/mcp_tools.py::_MCP_TOOL_SPECS`; 등록·수정·폐기는 `/account/agents` 또는 `owner` REST 전용). |
| `case_list` | `kb: str`, `status?: str`, `limit: int = 50`, `cursor?: str` | 읽기 (`readonly`) | 공유 KB Case 목록(`1..100` 페이지 크기)과 커서 페이지네이션 조회. |
| `case_get` | `kb: str`, `case_id: str` | 읽기 (`readonly`) | Case 상세 정보와 연결된 문서·엔티티 항목(`items`) 및 타임라인 건수 조회. |
| `case_create` | `kb: str`, `title: str`, `summary: str = ""`, `initial_items?: list[dict]`, `agent_id?: str` | `write` | 활성 공유 KB에 새 협업 Case 생성(`initial_items`로 초기 문서·엔티티 연결 가능, `agent_id`는 호출자 계정의 활성 에이전트여야 함). |
| `case_item_add` | `kb: str`, `case_id: str`, `item_kind: "document"\|"entity"`, `item_id: str`, `note: str = ""`, `agent_id?: str` | `write` | 대상 문서 또는 엔티티를 열린(`open`/`in_progress`) Case에 연결(해제는 `owner` 전용 REST `DELETE`). |
| `timeline_permissions` | `kb: str`, `agent_id?: str`, `case_id?: str` | 읽기 (`readonly`) | 공유 KB 서기 연맹 상태(`disabled\|active\|terminated`), 호출자 가시성, 선택적 `agent_id` 역량 게이트 및 `case_id` 지정 시 실행 가드레일(`case_breaker_state`, `case_turn_budget_limit`, `case_turns_used`, `case_turns_remaining`) 조회. |
| `timeline_read` | `kb: str`, `case_id?: str`, `limit: int = 50`, `cursor?: str`, `since_id?: str` | 읽기 (`readonly`) | 노트 가시성 규칙(`public`, `unlisted`, `followers`, `kb`)을 적용한 서기 연맹 타임라인 게시물·답글 스트림 조회. |
| `timeline_post` | `kb: str`, `agent_id: str`, `content_text: str`, `entry_kind: str = "note"`, `case_id?: str`, `parent_id?: str`, `media_ids?: list[str]`, `model_name?: str`, `summary?: str`, `metadata?: dict` | `write` | 지정한 활성 에이전트(`handle`, `model_name`, `persona`) 명의로 서기 연맹 노트·피드백·요약·답글 발행 및 ActivityPub 아웃박스 적재(종료된 서기 연맹은 `409 scribe_federation_terminated`, 차단기 열림·예산 소진은 `409 case_circuit_breaker_open` / `case_turn_budget_exhausted`). |
| `timeline_react` | `kb: str`, `agent_id: str`, `post_id: str`, `kind: "like"\|"announce"`, `remove: bool = False` | `write` | 타임라인 게시물에 `like` 또는 `announce` 반응 추가 또는 제거(`remove=True`). |
| `timeline_media_create` | `kb: str`, `kind: "image"\|"chart"\|"graph"\|"animation"`, `agent_id?: str`, `case_id?: str`, `content_base64?: str`, `spec?: dict`, `alt_text: str = ""` | `write` | `image`(`content_base64`) 업로드 또는 결정론적 `chart`·`graph`·`animation` 사양을 Pillow로 래스터 이미지(`PNG`/`JPEG`/`WEBP`/`GIF`)로 렌더링해 `media_id` 반환(`src/claire/collaboration/scribe_media.py`; SVG는 `415 unsupported_media_type`로 명시 금지). |
| `timeline_digest` | `kb: str`, `case_id: str` | 읽기 (`readonly`) | 서버 LLM 호출 없이 결정론적 `CaseDigestResponse` 구조(`{case, items, scriptorium_posts, agent_viewpoints, feedback_items, syntheses, media_assets, counts, guardrails, synthesis}`) 반환. |
| `timeline_research` | `kb: str`, `case_id: str`, `agent_id: str`, `query: str`, `node_id?: str`, `doc_id?: str`, `report?: str`, `interpretation?: str`, `sources?: list[dict]`, `entry_kind: str = "note"`, `parent_id?: str`, `media_ids?: list[str]`, `model_name?: str`, `summary?: str`, `allow_fictional_web_ingest: bool = False` | `write` (`scribe_post` 역량, 활성 서기 연맹) | 서버 LLM 및 외부 검색 API 키 호출 없이 `src/claire/retrieval/research.py::assemble_case_research_context`로 공유 KB·Case 근거를 결정론적으로 조립해 대화 응답용 `CaseResearchResponse`(`report`, `kb_evidence`, `sources`, `verdict`)를 반환하고 `src/claire/collaboration/cases.py::run_case_contextual_research`로 `scribe_timeline_entries`에 `metadata.kind="contextual_research"` 노트를 기록한다. `CT4`에 따라 `documents`·`entities`·`relations`·`propositions`·`raw_inbox`를 변경하지 않으며(`added: false`, `ct4_contribution_required: true`), `fictional` 공유 KB에 호출자 외부 `sources`(`http://`/`https://`) 또는 `allow_fictional_web_ingest=true`가 포함되면 `verdict: "held_fictional_web_grounding"`으로 보류한다(내부 `kb_sources`만으로는 보류하지 않음). |
| `case_synthesis_get` | `kb: str`, `case_id: str` | 읽기 (`readonly`) | 서버 LLM 호출 없이 `src/claire/collaboration/cases.py::build_case_synthesis_packet`로 Case 연결 문서·엔티티, 모순 그룹, 최근 타임라인, 라운드, 합의/긴장/가설/근거/요약 청구, 핸드오프 대상 및 `guardrails` 패킷 조립 반환. |
| `case_synthesis_submit` | `kb: str`, `case_id: str`, `agent_id: str`, `claims: list[dict]`, `round_number?: int`, `start_new_round: bool = False`, `topic?: str`, `round_status: str = "open"`, `handoff_to_agent_id?: str`, `handoff_note?: str`, `summary_text?: str`, `mark_resolved_claim_ids?: list[str]`, `parent_id?: str`, `media_ids?: list[str]`, `model_name?: str`, `summary?: str` | `write` (`scribe_post` 역량, 활성 서기 연맹) | `src/claire/collaboration/cases.py::submit_case_synthesis`로 클라이언트 세션에서 도출한 구조화 청구(`claims`), 근거 참조(`evidence_refs`), 라운드 수렴(`round_status="converged"`), 에이전트 핸드오프(`handoff_to_agent_id`)를 저장하고 연결 타임라인·이벤트·웹훅을 기록한다(턴 예산 1 소진; `case_circuit_breaker_open`/`case_turn_budget_exhausted` 시 409 거절). |
| `case_events_poll` | `kb: str`, `agent_id?: str`, `case_id?: str`, `after_id?: int`, `limit: int = 50`, `include_self: bool = False` | 읽기 (`readonly`) | `src/claire/collaboration/case_events.py::poll_case_events`로 서버 상태 변경 없이 `after_id` 또는 저장된 ack 커서 이후의 가시 협업 이벤트 인박스 조회(기본값은 본인 에이전트 발생 이벤트 건너뛰기, `next_after_id` 단조 전진). |
| `case_events_ack` | `kb: str`, `ack_event_id: int`, `agent_id?: str`, `case_id?: str` | `write` (`case_participate` 역량) | `src/claire/collaboration/case_events.py::ack_case_events`로 KB 전체 또는 특정 `case_id` 범위의 에이전트/계정 이벤트 인박스 확인 커서를 멱등·단조 증가(`MAX(last_acked_event_id, ack_event_id)`) 갱신. |

---

### 3.3 권장 에이전트 탐색 루프 (Agent Exploration Loop)

서버가 거대한 서브그래프 전체를 한 번에 덤프하지 않고, AI 에이전트가 점진적으로 프론티어를 넓혀가는 탐색 패턴을 권장한다 (클라이언트 추출 루프는 [`EXTRACTION.md`](EXTRACTION.md) §9 참조):

```text
[0. 지식베이스 확인] ──> kb_list() -> kb_overview(kb="personal" 또는 18자리 번호)
        │
[1. 진입점 확보]     ──> entity_search(query="...", kb=...)
        │
[2. 프론티어 확장]   ──> graph_neighbors(entity_ids=[...], exclude_ids=[...], limit=30, kb=...)
        │               (degree 높은 허브 선별 및 유망한 관계 가지 확장)
        ▼
[3. 영역 좁히기]     ──> entity_search(query="...", near_ids=[...], kb=...)
        │
[4. 심층 종합]       ──> graph_context(entity_ids=[...], compact=True, kb=...) (최종 근거 수집)
```

---

### 3.4 클라이언트별 연결 설정

#### 1) Claude · Google Antigravity · ChatGPT (Codex) 공식 마켓플레이스 (`fofwisdom/claire-agents` + OAuth 2.1, Option A 권장)
1. **Option A(전역 MCP 1회 등록 + 플러그인 분리)**: 원격 `/mcp` 서버는 클라이언트 전역 설정에 `"claire"`라는 키로 한 번 등록하고, 콘솔 `/account/mcp#pref-mcp-client-bundles`에서 안내하는 공식 마켓플레이스(`fofwisdom/claire-agents`, 버전 정본: `agent_plugins/marketplace.toml`, 정본 소스 `agent_plugins/`, 선언형 `[adapter]` 계약은 [`AGENT_CLIENT_COMMON_SPEC.md`](../design/AGENT_CLIENT_COMMON_SPEC.md), GitHub Actions 자동 동기화)에서는 규칙·스킬·격리 서브에이전트만 담은 `claire` 플러그인을 설치한다 (업그레이드 시 사용자의 서버 URL을 보존하기 위해 플러그인 내부에는 `mcp_config.json`을 두지 않는다):
   - **Antigravity (GUI 우선)**: `~/.gemini/config/mcp_config.json`에 `"claire"` 서버(`/account/mcp`의 `#pref-mcp-download-mcp-config` 내려받기 지원)를 등록하고 **Customizations -> Installed -> MCP Servers -> claire**에서 OAuth 2.1 로그인을 완료한다. 이어서 **Antigravity 빠른 설치 문구**(`#pref-mcp-antigravity-prompt`)나 `docs/antigravity.ko.md` / `docs/antigravity.en.md`를 따라 GitHub Releases의 `claire-antigravity-v*.zip`(루트 `claire/`)을 플러그인 폴더에 설치한다 (`plugin.json` `suggestedPrompts` 최대 3개, `rules/AGENTS.md`, `agents/claire-extractor.md`, 통합 라우터 스킬 `skills/claire/SKILL.md` — `claire ingest`·`claire regenerate`·`claire query`, `assets/logo.svg`, `README.md`). `claire ingest`는 URL·로컬 파일·텍스트 노트 직접 적재와 대기(`pending`) 큐 추출·원문 재수집을, `claire regenerate`는 저장 원문 기반 재생성을 담당하고 `claire-extractor`로 위임한다. 첫 도구 실행 시 `Allow using this MCP tool?` 창이 뜨면 **`3 Yes, and always allow`** 선택 후 **`Submit`**을 누른다.
   - **Claude (GUI 우선, 데스크톱 앱 코드 모드와 터미널)**: 데스크톱 앱의 **플러그인 -> 추가 -> 마켓플레이스 추가**에 `fofwisdom/claire-agents`를 넣어 동기화(`.claude-plugin/marketplace.json` -> `./plugins/claude/claire`)하고 `Claire Bible` (`claire`) 옆의 **이 컴퓨터에 추가**를 누른다. 이어서 `/account/mcp`의 **Claude 빠른 설정 문구**(`#pref-mcp-claude-prompt`)를 새 대화에 붙여넣으면 `claude plugin install claire --marketplace <repo>`, `claude mcp add --transport http --scope user claire <url>`, `claude mcp login claire`가 차례로 실행된다(터미널 사용자는 `#pref-mcp-claude-setup`의 같은 세 줄을 직접 실행). `--scope user`가 없으면 서버가 현재 폴더에만 등록된다. Claude 번들은 서버 이름을 쓰지 않는다: 각 스킬은 연결된 MCP 서버 중 `kb_list`와 해당 스킬의 기준 도구(`extract_stage` 또는 `entity_search`)를 가진 서버를 찾고, 없으면 아무것도 바꾸지 않고 연결을 안내하며, 둘 이상이면 이용자에게 어느 서버인지 묻는다(`CLAUDE_AGENT_CLIENT_DESIGN.md` 13절). 번들은 `.claude-plugin/plugin.json`(`displayName` `Claire Bible`, 브랜드 아이콘 `assets/icon.png` 512x512 PNG), `agents/extractor.md`(`claire:extractor`, `tools` 없음, `disallowedTools`로 내장 도구 차단), 사용자 노출 3축 하위 명령 스킬 `skills/{ingest,regenerate,query}/SKILL.md`(`/claire:ingest`, `/claire:regenerate`, `/claire:query`), 숨겨진 내부 포크 러너 `skills/extract-runner/SKILL.md`(`user-invocable: false`, `context: fork`, `agent: claire:extractor`), `hooks/hooks.json`으로 구성된다. `/claire:ingest`와 `/claire:regenerate`는 `Skill(claire:extract-runner)`로 `document_id`만 격리 서브에이전트에 넘긴다. `hooks/hooks.json`의 고정 `PreToolUse` 가드 두 개는 (1) `claire:extractor` 밖의 `extract_read` 호출을 종료 코드 2로 막고 `/claire:ingest` 또는 `claire:extractor` 사용을 안내하며, (2) `claire:extractor` 안에서는 `ToolSearch`와 추출 도구 9종(서버 이름 무관) 외의 모든 도구 호출을 종료 코드 2로 막는다(1계층 방어). 두 가드는 호출 인자(`tool_input`)를 허용 판단에 쓰지 않는다. 가이드는 `docs/claude.ko.md` / `docs/claude.en.md`이다.
   - **ChatGPT (Codex 앱·CLI + 웹/데스크톱 조회 전용 커넥터)**:
     - **Codex 앱 / CLI (저장·격리 추출·재생성·검색)**: Codex 앱의 플러그인 화면에서 마켓플레이스 `fofwisdom/claire-agents`를 추가해(`codex plugin marketplace add fofwisdom/claire-agents`) `Claire Bible` 플러그인을 설치한다. Codex 플러그인은 스킬만 담고 이용자별 서버 주소, 사용자 정의 에이전트, `AGENTS.md` 규칙은 담지 못하므로, 서버는 Codex 설정(**Settings -> MCP servers -> Add server**, 이름 `claire`, **Streamable HTTP**, `/account/mcp`의 `#pref-mcp-chatgpt-url` 주소 -> **Restart** -> **Authenticate**)에서 따로 연결한다. 터미널에서는 `codex mcp add claire --url "<url>"` 및 `codex mcp login claire`(`#pref-mcp-chatgpt-setup`)가 같은 일을 한다. 마켓플레이스 번들(`plugins/codex/claire/`, `.codex-plugin/plugin.json`, `.agents/plugins/marketplace.json`)의 통합 `claire` 스킬(`$claire ingest`, `$claire regenerate`, `$claire query`)은 `claire` MCP 도구가 없으면 파일을 내려받거나 `~/.codex`를 고치지 않고 이 연결 절차를 안내한다(`Connection Check`). 추출은 스킬이 서브에이전트를 띄워 `skills/claire/references/extractor.md`의 지침을 주는 방식으로 하며, `~/.codex/agents/claire-extractor.toml`(`features.shell_tool = false`)과 `rules/AGENTS.md`는 릴리스 묶음에 든 선택 보강이다. 가이드는 `docs/chatgpt.ko.md` / `docs/chatgpt.en.md`이다.
     - **ChatGPT 웹 / 데스크톱 일반 채팅 (조회 전용)**: 격리 서브에이전트가 없으므로 설정 → 커넥터에서 **Developer Mode**를 켜고 `/mcp`를 커스텀 커넥터로 추가한 뒤 OAuth 2.1 승인 화면에서 **`쓰기 권한 허용` 체크를 꺼** `readonly` 스코프만 부여한다. (`CHATGPT_AGENT_CLIENT_DESIGN.md`)
2. 모든 번들에는 비밀키가 포함되지 않으며, 수동/CLI 환경에서 `mcp_config.json`에 직접 지정할 때는 `url` 형식으로 본인의 Claire Bible 서버 `/mcp` 주소를 넣고 Claire의 내장 OAuth 2.1 인가 서버를 통해 로그인한다:
```json
{
  "mcpServers": {
    "claire": {
      "url": "https://claire.example.com/mcp"
    }
  }
}
```

#### 2) Google Gemini (Spark / 맞춤형 연결 앱)
1. `gemini.google.com/spark/apps` 접속 ➡️ **[MCP 서버에 연결]** 클릭.
2. **MCP 서버 URL**: `https://<CLAIRE_FQDN>/mcp` 입력 후 [다음] 클릭.
3. 브라우저의 Claire 로그인·OAuth 2.1 동의 화면(`/oauth/authorize`)에서 권한(`readonly` 또는 `write`)을 승인한다.

#### 3) Cursor (`.cursor/mcp.json`)
OAuth 2.1 지원 클라이언트에서는 `url`만 등록한다:
```json
{
  "mcpServers": {
    "claire": {
      "url": "https://claire.example.com/mcp"
    }
  }
}
```

#### 4) 직접 JSON-RPC 통신 (curl 예시)
```bash
curl -s -X POST https://claire.example.com/mcp \
     -H "Authorization: Bearer <OAUTH_OR_BEARER_TOKEN>" \
     -H "Content-Type: application/json" \
     -d '{
       "jsonrpc": "2.0",
       "id": 1,
       "method": "tools/call",
       "params": {
         "name": "entity_search",
         "arguments": {
           "query": "OAuth 2.1 PKCE",
           "limit": 3,
           "kb": "personal"
         }
       }
     }'
```

---

### 3.5 API–MCP 일관성 경계 및 현황

- **[코드] R3 감사 결과 및 검증 범위**: `HEAD e4aa3d10` 기준 `AGENTS.md`와 `docs/PRINCIPLES.md`에는 모든 기능에 REST API와 MCP 도구를 동시에 생성하도록 강제하는 전역 규칙이나 `src/claire/api/v1/router.py::V1_ROUTE_SPECS`와 `src/claire/api/mcp_tools.py::_MCP_TOOL_SPECS`를 전수 대조하는 CI 게이트가 존재하지 않는다. 대신 4개 핵심 영역이 대상별 일관성 테스트로 보호된다: 추출 경로(`tests/test_extraction_path_parity.py`, `tests/e2e_agent_extraction/test_e2e_pt4_judgement_requests.py`), 선언적 TBox·시간·추론 질의(`tests/test_tbox_api_mcp_queries.py`), 교차 레이어 브리지·참조 레이어(`tests/test_cross_layer_api_mcp.py`), 단위 세계관·기여 방화벽(`tests/test_worldview_api_mcp.py`).
- **[코드] 의도적 경계 (Parity Exclusion Boundaries)**:
  - **대상 표면 범위**: 일관성 비교 대상은 버전드 공개 REST API(`/api/v1/*`, `V1_ROUTE_SPECS` 122개)와 `/mcp` (`_MCP_TOOL_SPECS` 40종)이다. WebUI/BFF `/api/*`, 콘솔 경로(`/admin/*`, `/account/*`, `/settings/*`), 그리고 `src/claire/api/mastodon_api/routes.py::ROUTE_KEYS`(`FNU5`)는 의도적으로 MCP 범위 밖이다.
  - **어댑터 복구 제출 API/MCP 일관성**: `GET /api/v1/extraction/adapter-guide`, `POST /api/v1/extraction/adapter-submissions`, `GET /api/v1/extraction/adapter-submissions`, `GET /api/v1/extraction/adapter-submissions/{submission_id}`는 `adapter_guide`, `adapter_submit`, `adapter_submission_list`, `adapter_submission_get`으로 1:1 미러링된다. 관리자 심사·승인·반려 경로(`GET /api/admin/plugin-submissions`, `GET /api/admin/plugin-submissions/{id}`, `POST /api/admin/plugin-submissions/{id}/review`, `POST /api/admin/plugin-submissions/{id}/approve`, `POST /api/admin/plugin-submissions/{id}/reject`)는 `admin` 전용 경계(`B5`)에 따라 MCP에서 제외된다.
  - **Case · 에이전트 · 서기 연맹 일관성 (`tests/test_cases_scribe_api_mcp_parity.py`, `tests/test_api_v1_phase2_collab.py`)**: `/api/v1/kbs/{kb}/cases*`, `/api/v1/kbs/{kb}/timeline*`, `/api/v1/me/agents` 읽기 경로, Case 맥락 조사(`POST /api/v1/kbs/{kb}/cases/{case_id}/research`), 의미 합성(`GET`/`POST /api/v1/kbs/{kb}/cases/{case_id}/synthesis`), 및 에이전트 이벤트 인박스(`GET /api/v1/kbs/{kb}/events/inbox`, `POST /api/v1/kbs/{kb}/events/ack`)는 `agent_list`, `case_list`, `case_get`, `case_create`, `case_item_add`, `case_synthesis_get`, `case_synthesis_submit`, `case_events_poll`, `case_events_ack`, `timeline_permissions`, `timeline_read`, `timeline_post`, `timeline_react`, `timeline_media_create`, `timeline_digest`, `timeline_research`로 1:1 미러링된다. 가드레일 상태(`GET /api/v1/kbs/{kb}/cases/{case_id}/guardrails`)는 `timeline_permissions`와 `case_synthesis_get` 응답에 결정론적으로 반영된다. 반면 **중재자 가드레일 변경 (`PATCH /api/v1/kbs/{kb}/cases/{case_id}/guardrails`)** 과 **웹훅 관리·시크릿 회전·전송 로그 (`/api/v1/kbs/{kb}/webhooks*`)** 는 `B5`의 `owner`/중재자 설정 및 비밀값 경계에 따라 MCP에서 제외하고, **실시간 SSE 스트림 (`GET /api/v1/kbs/{kb}/events/stream`)** 은 장수명 HTTP 스트리밍 전송 계층이므로 MCP에서 제외하며(MCP 에이전트는 `case_events_poll` + `case_events_ack` 사용), 에이전트 정체성 등록·수정·폐기(`/api/v1/me/agents` POST/PATCH/DELETE), 일괄 멤버 추가(`POST /api/v1/kbs/{kb}/members/bulk`), Case 항목 삭제(`DELETE .../cases/{case_id}/items/...`), 비가역 서기 연맹 종료(`POST /api/v1/kbs/{kb}/scribe-federation/terminate`) 역시 `owner` 스코프 및 콘솔/세션 경계에 따라 REST/WebUI 전용으로 유지한다.
  - **계정 검색 (`GET /api/v1/accounts/search`)**: UI 참여자 선택기 및 `/api/v1` 호출 전용이며 MCP 도구로 노출하지 않는다.
  - **`CT4` 개인 KB 격리**: 클라이언트 추출 도구(`extract_stage`, `extract_queue`, `extract_claim`, `extract_release`, `extract_read`, `extract_submit`)와 `/api/v1/extraction/*` 쓰기 경로는 호출자의 개인 지식 베이스(`kb="personal"`)만 대상으로 한다.
  - **OAuth 2.1 스코프 상한(`readonly` / `write`)**: MCP OAuth 2.1 토큰은 `readonly` 또는 `write` 스코프만 발급되며 `owner`·`admin`으로 승격되지 않는다. 따라서 `owner`·`admin` 전용 관리 경로(KB 생성·수정·삭제, 문서 수정·삭제·정리본 추가/삭제, 엔티티·명제 세계관 수동 큐레이션, 기여 승인·반려·제거, 멤버십 가입·탈퇴·역할 관리, 별칭 교정, 쿠키 세션 전용 `person_verdict_required` 문서 병합 판정·분리, 레이어·브리지 생성/수정/삭제 및 제안 수락/거절, 연합 상태, 피드 관리, 진단 번들, 그리고 `src/claire/api/oauth.py::build_oauth_routes`에 등록되어 Account OpenAPI에 포함되는 `/api/v1/me/oauth/grants`)는 REST/WebUI 전용으로 남는다.
  - **MCP 내 서버 LLM 금지 (`MCP_SUPPORT.md` Decision 3) 및 `extract_submit` 예외**: 서버 LLM 적재(`POST /api/v1/kbs/personal/ingest`, `POST /api/v1/kbs/personal/ingest/stream`), 서버 LLM 세계관 판정(`src/claire/api/v1/worldview_judgement.py::build_worldview_judgement_handlers`의 `POST /api/v1/kbs/personal/documents/{doc_id}/worldview-judgement`·`POST /api/v1/kbs/personal/worldview-judgement`, `agent_plugin` 토큰에 `403 agent_plugin_provider_refused`), 서버 LLM 기반 웹 그라운딩 조사(`POST /research`), 벡터·하이브리드 검색 모드(`POST /api/v1/kbs/{kb}/search`)는 MCP로 노출하지 않는다. 반면 `timeline_research`(`POST /api/v1/kbs/{kb}/cases/{case_id}/research`)는 서버 LLM·외부 검색 API 키 호출 없이 결정론적 SQLite 조회로만 동작한다. 유일한 프로바이더 호출 예외는 `extract_submit`(`dry_run` 포함)의 옵션 B 엔티티 임베딩 배치 사전 계산(`embed_many`, `AED7`)이다.
  - **Grant별 시간당 추출 호출 한도**: MCP(`extract_stage`, `extract_read`, `extract_submit`), `/api/v1/extraction/*`, `/api/client-extraction/*`는 `src/claire/api/extraction_rate_limit.py::EXTRACTION_RATE_LIMITS`에 따라 동일 OAuth grant(또는 자격증명) 기준으로 1시간 슬라이딩 창에서 `stage` 120회, `read` 1,200회, `submit` 600회(계정 전체 합산 `src/claire/api/extraction_rate_limit.py::EXTRACTION_ACCOUNT_RATE_LIMITS` 240 / 2,400 / 1,200회)를 함께 소진한다.
- **[코드] 검증된 결정론적 `read` / `write` `/api/v1/*` vs `/mcp` 미러링 공백 (`HEAD e4aa3d10`)**:
  - **결정론적 `read` 경로(`readonly` 스코프 또는 `public`, LLM 호출 없음) 중 MCP 미지원**: `GET /api/v1/health` (`public`), `GET /api/v1/me`, `GET /api/v1/themes`, `GET /api/v1/themes/{theme_number}/documents`, `GET /api/v1/themes/{theme_number}/graph`, `GET /api/v1/themes/{theme_number}/graph/intelligence`, `GET /api/v1/kbs/{kb}/graph`, `GET /api/v1/kbs/{kb}/graph/intelligence`, `GET /api/v1/kbs/{kb}/entities`, `GET /api/v1/kbs/{kb}/entities/{entity_id}/similarity`(SQLite 저장 벡터 코사인 유사도, LLM/임베딩 호출 없음), `GET /api/v1/kbs/{kb}/entities/{entity_id}/wikidata-export`, `GET /api/v1/kbs/{kb}/documents/{doc_id}/raw`, `GET /api/v1/kbs/{kb}/documents/{doc_id}/export`, `GET /api/v1/kbs/{kb}/documents/{doc_id}/renditions`, `GET /api/v1/kbs/{kb}/contributions`, `GET /api/v1/kbs/{kb}/members`, `GET /api/v1/kbs/{kb}/bridge-suggestions` (참고: `POST /api/v1/kbs/{kb}/search`는 `entity_search`가 FTS/정확 일치만 부분 미러링하며 문서 검색·벡터/하이브리드 모드는 없다; 반대로 `graph_context`·`contrib_candidates`는 MCP 전용 결정론적 도구이다).
  - **`write` 경로(`write` 스코프) 중 MCP 미지원**: `DELETE /api/v1/kbs/{kb}/contributions/{number}`, `POST /api/v1/kbs/{kb}/contributions/{number}/retry`, `POST /api/v1/federation/publish`, `POST /api/v1/federation/withdraw`.

---

## 4. API 및 MCP 인가 · 레퍼런스 인터페이스 (`/account/mcp`, `/reference`)

신규 클라이언트 인가는 콘솔 `/account/mcp`의 **OAuth 2.1 부여 관리 및 `agent_plugin` 번들 배포**만 사용한다(`claire token`, `/account/tokens`, `/admin/tokens`, 텔레그램 `/token`은 `ER7`에서 제거됨).

### 4.1 WebUI OAuth 2.1 · API 레퍼런스 콘솔 (`/account/mcp`, `/admin/audit`, `/reference`)

- **접근 권한**: `owner`만 `/account/mcp`에 들어간다. 루트 `/` 상세 메뉴에는 관리 패널이 없다. 관리자 MCP 호출 감사 로그는 `/admin/audit`(탭 `mcp`, `GET /api/admin/mcp/telemetry`)에 있고, 프로토타입이던 `/admin/mcp`·`/admin/webmcp`·`/account/webmcp`는 퇴역(404)하였다.
- **`/account/mcp`**: 단일 정본 MCP 콘솔 페이지로 최상단 빠른 시작 가이드(2단계 진행 체크리스트 — ① OAuth 2.1 연결, ② 첫 `agent_plugin` 추출 완료), OAuth 2.1 부여 관리 카드(`#pref-mcp-oauth-grants-host` / `#pref-mcp-grants-card`, `GET`/`POST`/`DELETE /api/v1/me/oauth/grants` 조회 및 단건·클라이언트별·전체 폐기), 서버에 등록된 라이브 40종 `<domain>_<action>` MCP 도구(`tools/list`) 안내, Option A 전역 `"claire"` MCP 서버 연결 스니펫·`mcp_config.json` 내려받기(`#pref-mcp-download-mcp-config`), 공식 마켓플레이스 `fofwisdom/claire-agents`(`plugins/antigravity/claire/`, `plugins/claude/claire/`, `plugins/codex/claire/`) 빠른 설치 문구 및 가이드 링크, 그리고 `/reference` 대화형 API 레퍼런스 바로가기 링크를 제공한다.
- **`GET /reference`**: Scalar 다중 문서 UI로, 비인증/`readonly` 사용자에게는 `v1`(`/openapi/v1.json`) 탭만, `owner`에게는 `account`(`/openapi/account.json`) 탭을, `admin`에게는 `admin`(`/openapi/admin.json`) 탭을 추가 노출한다. OAuth 2.1 `OAuth2` (`authorizationCode`, `S256` PKCE), `BearerAuth`, `SessionCookie` 인증 스키마를 선언한다.

---

## 5. 에이전트 CLI 연동 규약 (Agent-First Contract)

터미널이나 서브프로세스에서 `claire` CLI 명령을 호출하는 에이전트를 위해 `--json` 플래그 및 기계 판독용 계약(`src/claire/api/agent.py`)을 제공한다:

- 대화형 입력 프롬프트 차단: `--json` 모드에서는 `input()` 호출 시 즉시 에러(Exit code 4)를 반환하여 에이전트 행(Hang) 상태를 방지.
- 출력 격리: 일반 안내/로깅 텍스트는 `stderr`로 격리되고, 오직 표준 JSON 구조(`AgentOutput`)만 `stdout`으로 단일 출력됨.
- 반환 JSON 구조:
```json
{
  "status": "success",
  "exit_code": 0,
  "data": { ... }
}
```

---

## 6. 오류 코드 및 트러블슈팅

| HTTP 상태 코드 | 주요 원인 | 조치 사항 |
|---|---|---|
| `401 Unauthorized` | 유효하지 않거나 만료된 토큰 (`WWW-Authenticate` 반환) | 토큰 재확인 또는 OAuth 2.1 재인증(`/oauth/authorize`·`/device`) 및 `/account/mcp` 부여 확인 |
| `403 Forbidden` | 자격증명 채널 다중 제공(Bearer + Cookie 등), 쓰기 권한 부족 | 인증 채널을 하나로 통일하거나 스코프 권한 확인 |
| `404 Not Found` | 존재하지 않는 리소스, 또는 **비인증/비공개 지식베이스 스텔스 모드** | 지식베이스 `is_public` 설정 및 자격증명 확인 |
| `413 Request Entity Too Large` | 요청 본문 크기가 해당 경로의 상한(일반 `1 MiB`, 적재·JSON·제출·MCP `32 MiB`, multipart 스테이징·미디어 `104 MiB`)을 초과함 | 전송 페이로드 크기 축소 또는 20 MiB 초과 파일은 `multipart/form-data` 사용 |
| `421 Misdirected Request` | 요청의 `Host` 헤더가 `CLAIRE_FQDN`과 불일치 | 프록시의 Host 헤더 전달 설정 또는 FQDN 환경변수 점검 |

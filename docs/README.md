# Documentation Root Guide (`docs/`)

Claire Bible 프로젝트의 모든 아키텍처 설계, 구현 명세, 운영 문서는 **문서 정본(`docs/`)** 하위에서 통합 관리합니다.

---

## 디렉터리 개요

```text
docs/
├── README.md                   # 문서 전체 구조 안내 (본 문서)
├── PRINCIPLES.md               # 프로젝트 원칙 정본 (구현이 바뀌어도 유지되는 규칙)
├── GOALS.md                    # 최상위 비전, 범위 및 로드맵 정본
├── FAVICON.md                  # 파비콘 3D 기하학 그래픽 디자인 명세
├── design/                     # [설계] 의도와 이유: 구현을 마치지 않은 아키텍처, 구현을 마친 작업의 설계 원칙 (현재 상태는 말하지 않음)
│   │   # 미구현 또는 일부 구현 (상태 줄에 구현된 부분과 구현 문서 링크)
│   ├── AGENT_EXTRACTION_WORKFLOW_AND_LEASE_RECOVERY_DESIGN.md  # 에이전트 추출 계약(`extract_spec`·MCP `instructions`) 단일 진실 원천(R1), `agent_clients/common/` 템플릿 중복 제거(R2), 동일 계정 임대 복구(`force=True` 인계·`extract_release`, R3), Swarm 구현 인수인계(`T1`–`T5`), 미구현
│   ├── CLAUDE_AGENT_CLIENT_DESIGN.md      # Claude용 claire 플러그인 실동작: CL0–CL8 구현(v0.4.0 공통 사양 진화는 AGENT_CLIENT_COMMON_SPEC.md → API_AND_MCP_GUIDE.md §3.4, EXTERNAL_ACCESS.md), CL9(업로드 링크) 미구현, CL10(Cowork·claude.ai) 설계 없음, 결정 CD1–CD4 확정
│   ├── DATA_STORE_LAYOUT_DESIGN.md        # RD27 구현(client.db), DS-3 미구현
│   ├── DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md  # 발행 문서의 정리본(기본·간결·학술)·Claire 서버 간 정리본 교환과 +1·초록만 연합·인용 항상 허용·다른 서버 의견 끌어오기·팔로우 후 최근 글 채우기·/silvercord/{token}/renditions/{template}·게시→발행 용어, Rev. 12(O8 보류; `FN5`·`FN6`·`FN7c` 부분 개정), 구현: 템플릿 문안(→ EXTRACTION.md §2.2)과 요약→초록(→ GLOSSARY.md §1.3), attributionDomains는 구상(ideas/ATTRIBUTION_DOMAINS_IDEAS.md)
│   ├── DECISIONS_SHADOW_DESIGN.md         # Gemini Decisions shadow: 엔티티 판정(plain·context)과 관계 판정, 관계 판정 기록, 모든 계정의 작업, DS1–DS11·DSH0–DSH7 구현(→ GRAPH_BUNDLE_REVIEW.md §2.5·§5.6·§6.2), 평가 실행은 14일 뒤
│   ├── EMBEDDING_MODEL_CHANGE_DESIGN.md   # 임베딩 모델 고정(EMD1: gemini-embedding-001, 서버 관리자 선택 제거, EMW1–EMW7 구현 2026-12-07), 임베딩 사용처 U1–U7과 gemini-embedding-2 영향, 모델 변경 검토 단계 R0–R7(미착수)
│   ├── EXPANSION_DESIGN.md
│   ├── EXTRACTION_PATH_PARITY_DESIGN.md  # API 경로와 에이전트 클라이언트 경로의 추출 정책 일치: 실측 비교(2026-12-11)·조사 기록·워크플로우/데이터 그래프·차이 D1–D10·경위·공용 스키마/저장 함수/동등성 테스트(PX1–PX6)·서브에이전트 구현/감사/검증 프로토콜, 소유자 결정 PO1–PO7 확정(2026-12-11, §11.1), 구현 중(Phase A–C PP1–PP7, 진행 기록 §14)
│   ├── FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md  # Fedify 2.4.6 기준 ActivityPub 수렴 설계 (`FN1`–`FN10`, 미구현 Phase 0–2·보류 Phase 3): 표준 AP(Lane A) vs 지식 연합(Lane B) 분리, 큐 누수 수정·분리 SQLite 큐·네이티브 Tombstone·OTel 관측(`FN4`)·객체 컬렉션 `?cursor=`(`FN5`)·WebFinger/NodeInfo/FEP-8fcf(`FN6`)·프로필/미디어/Flag/Block/답글 포워딩/Poll(`FN7`), `@fedify/relay` 제외(`FN8`)
│   ├── FEDERATION_REMOTE_READING_DESIGN.md  # FP4 구현 완료(`FN3`·`FN6`·`FN7` 부분 개정), 남은 계획 D2·D4(RD12 보류)·피드 자동 적재·아이디어 I1–I3, 시각 프로토타입은 design/prototypes/federation_client_prototype.html, 수집 원문 보기는 구상(ideas/SOURCE_TEXT_VIEW_IDEAS.md)
│   ├── FEDERATED_SERVER_MANAGEMENT_DESIGN.md  # 알려진 서버를 모든 ActivityPub 서버로 넓힘·가용성(failing/unavailable)·서버 중재(none/limit/suspend)·퍼지, 소유자 결정 SD1–SD6(2026-12-08), FS1–FS7 구현(→ implementation/FEDERATION.md §29), `FN4`·`FN7b` 부분 개정
│   ├── FEDERATION_GO_LIVE_DESIGN.md       # 운영 서버 연합 가동: GL1–GL3 구현(→ implementation/FEDERATION.md §7.2·§10.1), GL4(L0–L6)는 소유자 단계, 결정 GD1–GD7 확정(→ §3.1·§7.1·§8.1)
│   ├── CONSOLE_LAYOUT_DESIGN.md           # 설정 및 관리 콘솔의 배치·탐색 초안 (CL 규칙, CQ 질문), 작업 기준 시각 프로토타입은 design/prototypes/console_modern_prototype.html
│   ├── INGEST_ADAPTER_PLUGIN_DESIGN.md    # 적재 어댑터 플러그인화(프로젝트 플러그인 폴더·플러그인 폴더 분리·매니페스트·리비전·추종 커밋·겹침 배타 선택·관리자 켜기/끄기), PL0–PL4 구현
│   ├── JEV_SHADOW_EVALUATION_DESIGN.md    # Jev shadow 전용(필터·하이브리드 제거), 정기 평가의 엔티티 쌍 검토 백엔드 구현(→ GRAPH_BUNDLE_REVIEW.md §5.5), 이용자 판정 프런트엔드·R7 미구현, 평가 결과 JEV_EVALUATION.md
│   ├── KNOWLEDGE_FEDERATION_DESIGN.md     # 서버 간 지식 연합, KF0–KF6 구현, 남은 일 KA1–KA5, 루트 페이지 최근 활동 형태는 design/prototypes/recent_activity_prototypes.html 평가 대기(KD15)
│   ├── MULTI_ACCOUNT_NAMESPACE_AND_SINGLE_FQDN_DESIGN.md  # P0–P7 구현, 남은 계획은 폐기(2026-11-19): /explore 통합 뷰는 /directory·/themes로, 계정 간 발행 본문은 기여로 대체
│   ├── PERMALINK_UNIFICATION_DESIGN.md    # 문서·노트의 고유 주소 /silvercord/{주소 토큰}(ActivityPub 종류 전용), 엔티티 주소 /entity/{주소 토큰}, 용어 규칙(엔티티·노드·그래프·관계), Rev. 6 재설계 구현 완료(2026-12-20, `PR-D1`–`PR-D6`: 단일 주소 `U7` 복원·`U8` 표현 하위 경로·레거시 웹 경로 제거·A3 일괄 백필 폐기·노트 뷰 보완·식별자 2계층 유지, `PU1`–`PU5` 구현 완료 및 호스트 전용 devnet Mastodon 확인 대기; 현재 상태 → implementation/PERMALINKS.md)
│   ├── PUBLIC_DOMAIN_BLOCK_LIST_DESIGN.md  # [폐기/대체됨] 구 `federation_domain_blocks` 기반 공개 차단 목록 제안 — `FEDERATED_SERVER_MANAGEMENT_DESIGN.md`(`SD6`) 및 `FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`(`FN7b`)로 대체됨
│   ├── RAUTHY_AUTH_CUTOVER_DESIGN.md      # [폐기/대체됨] 구 Rauthy 사이드카 전환 설계 — `BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md` (`BO1`–`BO9`)로 완전 대체 및 퇴역
│   ├── SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md  # 공유 지식베이스·컬렉션 테마 초안 (CT 결정), 작업 기준 시각 프로토타입은 design/prototypes/console_modern_prototype.html (지식 연합·콘솔 배치 설계와 공용)
│   ├── UNIFIED_PROSE_PRESENTATION_AND_LANG_DETECTION_DESIGN.md  # 통합 산문 조판(`.cb-prose`·Card B 한글 줄바꿈/양끝 정렬)·언어별 들여쓰기/하이픈·콘텐츠 `lang` 격리/전파·결정론적 비-LLM 언어 자동 판별(`py3langid`) 및 Swarm 구현 인수인계(`M1`–`M4`), 미구현
│   │   # 구현 완료: 설계 원칙만 (상태 줄의 링크가 현재 동작)
│   ├── API_V1_AND_REFERENCE_DESIGN.md     # AR1–AR10 (버전드 공개 REST API /api/v1/*, 권한별 /reference Scalar 탭, /openapi/{v1,account,admin}.json, BFF 모듈화·레거시 별칭 Deprecation) → API_AND_MCP_GUIDE.md, API_HTTP_CONTRACT.md, openapi.yaml
│   ├── ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md  # FP1–FP3(결정 GD4–GD7 반영, `FN1`–`FN10` 개정) → implementation/FEDERATION.md
│   ├── ADMIN_AND_SETTINGS_PATH_SEPARATION_DESIGN.md  # → ACCOUNTS.md
│   ├── AGENT_CLIENT_COMMON_SPEC.md        # 에이전트 클라이언트 공통 사양 v0.4.0 (2축 스킬 claire:ingest/claire:query, [adapter] 계약, 4계층 보안, 빌드 게이트) → API_AND_MCP_GUIDE.md §3.4, EXTERNAL_ACCESS.md, EXTRACTION.md §9, GLOSSARY.md, INGESTION.md
│   ├── AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md  # AED1–AED10, AED11 1단계(Tracks A–D 구현 완료; AED11 2단계 멀티모달 벡터는 후속 설계 범위) → PROVIDERS.md, EXTRACTION.md, INGESTION.md, ACCOUNTS.md, API_AND_MCP_GUIDE.md, API_HTTP_CONTRACT.md, EXTERNAL_ACCESS.md, SCHEMA_VERSIONING.md, COMMANDS.md, GLOSSARY.md
│   ├── ALIAS_CORRECTION_DESIGN.md         # 별칭 교정·진입 검사·그래프 정비 콘솔 AC1–AC8 → EXTRACTION.md §4.7, GRAPH_BUNDLE_REVIEW.md, ACCOUNTS.md §5.9, COMMANDS.md §3.20
│   ├── ASCIIDOC_ENHANCEMENT_DESIGN.md     # → DOCUMENT_FORMAT.md
│   ├── BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md  # BO1–BO9 (내장 MCP OAuth 2.1 인가 서버·CIMD·DCR·RFC 8707·Device Flow·sha256: 토큰·순수 OIDC 정리·Rauthy 퇴역 및 무잠금 복구) → ACCOUNTS.md, API_AND_MCP_GUIDE.md, API_HTTP_CONTRACT.md, COMMANDS.md, OPERATIONS.md, ENVIRONMENT_VARIABLES.md, EXTERNAL_ACCESS.md, SCHEMA_VERSIONING.md, TELEMETRY.md
│   ├── CROSS_TYPE_ENTITY_RESOLUTION_AND_VLM_LOCALIZATION_DESIGN.md  # → EXTRACTION.md
│   ├── DATA_LIFECYCLE_AND_PURGE_DESIGN.md  # → DATA_LIFECYCLE.md
│   ├── DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md  # → GRAPH_BUNDLE_REVIEW.md, 가역 병합·UI 롤백은 구상(ideas/REVERSIBLE_MERGE_IDEAS.md)
│   ├── FOCUS_STANDARDIZATION_AND_PURGE_DESIGN.md  # → DATA_LIFECYCLE.md
│   ├── GRAPH_BUNDLE_REVIEW_EVIDENCE_DESIGN.md  # → GRAPH_BUNDLE_REVIEW.md
│   ├── GRAPH_ENGINE_SHOPIFY_EDITIONS_ADOPTION_DESIGN.md  # → GRAPH_ENGINE.md
│   ├── GRAPH_THOUGHT_CONNECTION_DESIGN.md  # GT-D1–GT-D8 구현 완료 (5-렌즈 하이브리드 시각화, 복합 W(u,v)·읽기 전용 코사인, 단위 우선 Superellipse 배치·3계층 서버 캐시, 사고 사슬·?trail=, 7계층 SceneSpec·3-파이프라인 WebGPU/Canvas2D 패리티, 계층화 Brandes·PageRank) → implementation/GRAPH_ENGINE.md
│   ├── GRAPHVIEW_MODULARIZATION_AND_STATIC_ASSET_DESIGN.md  # → GRAPH_ENGINE.md
│   ├── FETCHER_CONTRIBUTION_AND_ONPREMISE_NETWORK_DESIGN.md  # → INGESTION.md
│   ├── HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md  # HD1–HD14 → WEBUI.md
│   ├── I18N_DESIGN.md                     # ID1–ID6 → I18N.md
│   ├── INITIAL_FULL_INGESTION_AND_EFFORT_DESIGN.md  # → INGESTION.md
│   ├── KNOWLEDGE_GRAPH_LINKING_AND_CALIBRATION_DESIGN.md  # → EXTRACTION.md, 2홉 누락 링크는 구상(ideas/MISSING_LINK_DISCOVERY_IDEAS.md)
│   ├── LEGACY_ENV_AND_MANUAL_TOKEN_RETIREMENT_DESIGN.md  # ER1–ER9 (스키마 v48 개인 KB 가시성 이전, Tier 1–3 레거시 환경변수 정리, 수동 토큰 전면 퇴역) → ENVIRONMENT_VARIABLES.md, API_AND_MCP_GUIDE.md, API_HTTP_CONTRACT.md, SCHEMA_VERSIONING.md
│   ├── INGESTION_INTEGRITY_AND_POLLUTION_CONTROL_RESEARCH.md  # 원문 보존·관측성 원칙 → INGESTION.md
│   ├── LLM_PRESENTATION_AUTHORING_AND_COMPOSITION_DESIGN.md  # → PRESENTATION.md
│   ├── MARKDOWN_RETIREMENT_DESIGN.md      # RD22–RD25 → DOCUMENT_FORMAT.md
│   ├── MCP_SUPPORT.md                     # → API_AND_MCP_GUIDE.md, 미구현 제안 MP1–MP4
│   ├── MULTI_PROVIDER_DESIGN.md           # → PROVIDERS.md
│   ├── MULTI_THEME_ARCHITECTURE_DESIGN.md  # → THEMES.md
│   ├── PDF_INGESTION_AND_ADAPTIVE_EFFORT_DESIGN.md  # → INGESTION.md
│   ├── PER_ACCOUNT_FEATURES_DESIGN.md     # PA1–PA4 → ACCOUNTS.md
│   ├── PWA_NOTIFICATION_DESIGN.md         # 연계 요청 알림과 웹 푸시 PN1–PN6 → NOTIFICATIONS.md
│   ├── PUBLIC_SITE_CRAWLING_AND_INDEXING_DESIGN.md  # → PUBLIC_SITE.md, 남은 색인 항목은 구상(ideas/PUBLIC_SITE_INDEXING_IDEAS.md)
│   ├── PREFERRED_LANGUAGES_DESIGN.md      # → EXTRACTION.md
│   ├── PUBLISH_VIEW_AND_PREVIEW_DESIGN.md # PV0–PV7, PVA1–PVA7 (발행 뷰·미리보기·발행 취소 withdraw) → FEDERATION.md
│   ├── QUALITY_GUARDRAILS_AND_SUMMARY_INTEGRITY_DESIGN.md  # → PROVIDERS.md, EXTRACTION.md
│   ├── SILVERCORD_RENDERING_DESIGN.md     # SQ1–SQ5 (S1–S3, 통합 /silvercord/{token} 뷰·꺼내보는 로컬 그래프·모바일 본문/의견 전환·비공개 링크 범위 격리·ActivityPub 의견 시각 프로토타입) → PERMALINKS.md, WEBUI.md, PUBLIC_SITE.md
│   ├── TABLE_INGESTION_DESIGN.md          # → INGESTION.md
│   ├── TELEGRAM_ATTACHMENT_LINK_COMPOSITE_INGESTION_DESIGN.md  # → INGESTION.md
│   ├── USER_HOME_ACTIVITYPUB_DESIGN.md    # Proposal B·PI1–PI11 (`FN6`·`FN7` 개정) → FEDERATION.md, WEBUI.md
│   ├── USER_HOME_CONNECTIONS_DESIGN.md    # 제안: 팔로워·팔로잉·게시물 단추 (UC-D1–UC-D5 결정 대기, 시각 프로토타입)
│   ├── USER_HOME_THREADS_DESIGN.md        # UHT-1–UHT-4 (`FN5`·`FN7` 개정) → FEDERATION.md
│   ├── VIDEO_AUDIO_TRANSCRIPTION_AND_INGESTION_DESIGN.md  # → INGESTION.md
│   ├── VIDEO_PRESENTATION_BUNDLE_INGESTION_DESIGN.md  # → INGESTION.md
│   └── ZSTD_COMPRESSION_MIGRATION_DESIGN.md  # → DATA_LIFECYCLE.md
├── implementation/             # [구현] 지금 있는 것: 구현을 마친 아키텍처, 용어 정의, 에이전트용 CLI 명령어 설명서
│   ├── ACCOUNTS.md             # 계정·로그인·자격증명·초대·외부 IdP·통합 콘솔·계정별 기능(봇·번들·백업) 구현 정본
│   ├── API_AND_MCP_GUIDE.md    # REST API 및 MCP 연결·인증·도구 활용 종합 가이드
│   ├── API_HTTP_CONTRACT.md    # HTTP API 경로와 동작
│   ├── COMMANDS.md             # 에이전트용 CLI 명령어 설명서 (전체 명령어 레퍼런스)
│   ├── DATA_LIFECYCLE.md       # 원문 zstd 아티팩트, 소각·툼스톤·감사, 초점(focus) 저장
│   ├── DECISIONS.md            # 확정 아키텍처·플랫폼 결정 및 기각 대안 (Biome v2, Baseline 정책, ClaireApi, SSOT 포인터)
│   ├── DEVELOPMENT_ENVIRONMENT.md # Contributor development environment: uv, Biome, CI gate, Docker stack, and devnet usage
│   ├── DEVELOPMENT_NETWORK.md  # Two-server development network (claire-devnet, TLS, DNS, access proxy, tests)
│   ├── DOCUMENT_FORMAT.md      # 문서 본문 형식(AsciiDoc)·AOT 렌더링·Markdown 내보내기
│   ├── ENVIRONMENT_VARIABLES.md # 환경변수 설정 및 Pydantic 검증 매뉴얼
│   ├── EXTERNAL_ACCESS.md      # 웹 접속, reverse proxy, 포트, 인증/CORS 경계 명세
│   ├── EXTRACTION.md           # 추출·엔티티 해소·온톨로지·임베딩·문서 간 링크
│   ├── FEDERATION.md           # Fedify 사이드카 연합 구현 정본 (FP1–FP4: 내부 연합 API, 탐색, 팔로워, 발행, 연합 클라이언트, 원격 읽기, 피드; FS1–FS7: 알려진 서버·가용성·서버 중재·퍼지, 계약 1.29)
│   ├── GLOSSARY.md             # 용어 정의: 지식 코어 데이터 모델 및 시스템 표준 용어집
│   ├── GRAPH_BUNDLE_REVIEW.md  # 그래프 번들, 해소 판정 기록·히트맵·판단 기록 스트림, 검토 증거, Jev shadow 평가, 엔티티 쌍 검토(사람 판정·사전 라벨·정기 평가 보고서), 별칭 교정의 검토 증거
│   ├── GRAPH_ENGINE.md         # 지식 그래프 엔진(배치·렌더·상호작용·카메라)과 페이지 조립·정적 자산
│   ├── I18N.md                 # 인터페이스 언어: 카탈로그, 언어 결정 순서, 번역 범위, 검색 토크나이저
│   ├── JEV_EVALUATION.md       # Jev 평가 절차의 실행 결과 (라벨, 정밀도·재현율, 관문, 역할)
│   ├── IMPLEMENTATION_STATUS.md # 치명적이지 않은 구현 상태(알려진 제약, 보류 결정, 테스트 기준선)
│   ├── INGESTION.md            # 적재: 라우터·fetcher·사설망 가드·PDF 파서·예산·표·영상 CC/STT·VMware 발표자료·복합 적재
│   ├── KNOWLEDGE_FEDERATION.md # 공유 지식 연합(KF0–KF6): 어휘, JSON-LD 컨텍스트, 와이어 계약, 알려진 서버, KB 액터·큐레이션·교차 기여·준비 검사
│   ├── EXPANSION.md         # 링크 확장과 동일 주제 출처 병합
│   ├── NOTIFICATIONS.md        # 연계 요청 알림: 알림 종류와 이벤트, 웹 푸시 발송, 종 목록, /account/notifications, 서비스 워커
│   ├── OPERATIONS.md           # cb-manuscript 호스트 운영 명령, 서비스 수명주기 가이드
│   ├── PLAN.md                 # 공개 아키텍처와 파이프라인 처리 흐름
│   ├── PERMALINKS.md           # 고유 주소(/silvercord/, ActivityPub 종류 전용)와 엔티티 주소(/entity/): 주소 대장(permalinks), 옛 링크 308, 링크 공개, 설계 단계별 구현 상태
│   ├── PRESENTATION.md         # 프레젠테이션 저작·컴파일·뷰어·테마별 스위치
│   ├── PROVIDERS.md            # LLM·STT·VLM 프로바이더 선택, 설정 우선순위, 운영 환경 실패 동작 구현 정본
│   ├── PUBLIC_SITE.md          # 공개 사이트: robots.txt·sitemap.xml·공유 페이지 메타데이터·GA4 태그
│   ├── RENDITIONS_HANDOFF.md   # 정리본·+1·의견·팔로우 후 채우기(E0–E10) 인수인계: 에이전트 결정 AD1–, 설계와 달라진 점과 이유, 커밋·버전·테스트, 남은 항목
│   ├── RESPONSE_TIME.md        # 응답 시간: 250 ms 목표, 측정 수단(접근 기록·상호작용 기록·request-latency), DB 변경 토큰과 캐시, 압축, 페이지 묶음, 측정값
│   ├── SCHEMA_VERSIONING.md    # SQLite 스키마 버전과 마이그레이션
│   ├── TELEMETRY.md            # 텔레메트리 DB, Support Bundle 생성·보관·파기
│   ├── THEMES.md               # 멀티 테마(단일 DB 파티셔닝) 저장·조회·라우팅·접근 경계 구현 정본
│   ├── WEBUI.md                # 웹 작업 공간: 앱 바, 홈 개요, 문맥 패널, 리더, 검색, 명령 팔레트, 적재 콕핏
│   └── openapi.yaml            # 기계 판독용 OpenAPI 3.1.0 API 사양서
└── screenshots/                # README 및 UI 설명용 스크린샷 이미지 자산 (11종)
```

---

## 분류 및 참조 가이드

0. **[`PRINCIPLES.md`](PRINCIPLES.md)** & **[`CONTRIBUTING.md`](../CONTRIBUTING.md)**
   - [`PRINCIPLES.md`](PRINCIPLES.md)에는 구현이 바뀌어도 유지되는 규칙만 둔다. 어기면 버그다. 원칙 간 충돌과 알려진 위반도 여기에 적는다.
   - [`CONTRIBUTING.md`](../CONTRIBUTING.md)에는 라이선스·외부 참여 정책(DCO 미사용, 메인테이너 무의무·무보증, 향후 공개 라이선스 전환 권한 안내)과 개발·테스트·언어·용어 규칙을 둔다. 개발 환경 실행 절차는 [`DEVELOPMENT_ENVIRONMENT.md`](implementation/DEVELOPMENT_ENVIRONMENT.md)와 [`DEVELOPMENT_NETWORK.md`](implementation/DEVELOPMENT_NETWORK.md)를 본다.

1. **[`docs/implementation/`](implementation/)**
   - 현재 실행 코드와 정확히 일치하는 기능 명세, 와이어 프로토콜, 스키마 및 운영 문서 집합입니다.
   - HTTP 경로는 [`API_HTTP_CONTRACT.md`](implementation/API_HTTP_CONTRACT.md), 인증 채널과 거부 규칙은 [`API_AND_MCP_GUIDE.md`](implementation/API_AND_MCP_GUIDE.md) §1, 기계 판독용 OpenAPI 사양은 [`openapi.yaml`](implementation/openapi.yaml)을 따릅니다.
   - SQLite DB 스키마 버전 및 마이그레이션 규칙은 [`SCHEMA_VERSIONING.md`](implementation/SCHEMA_VERSIONING.md), OAuth 2.1 인증·토큰 흐름은 [`API_AND_MCP_GUIDE.md`](implementation/API_AND_MCP_GUIDE.md) §2.5에 있습니다.
   - Fedify 사이드카 연합(ActivityPub 탐색, 내부 연합 API, 액터 키, 준비 검사, reverse proxy 규칙)은 [`FEDERATION.md`](implementation/FEDERATION.md)에 정의되어 있습니다.
   - 지식 모델 표준 용어 및 코드 매핑은 [`GLOSSARY.md`](implementation/GLOSSARY.md), 공개 파이프라인 아키텍처는 [`PLAN.md`](implementation/PLAN.md), 확정된 플랫폼·도구·프론트엔드 결정은 [`DECISIONS.md`](implementation/DECISIONS.md)를 참조합니다.
   - 새로 설계하고 구현한 내용은 코드와 같은 커밋에서 이 디렉터리의 해당 문서에 기록합니다. 작업 전에 알아야 할 치명적이지 않은 제약, 보류 결정, 이미 실패하는 테스트는 [`IMPLEMENTATION_STATUS.md`](implementation/IMPLEMENTATION_STATUS.md)에 둡니다. 보안 문제는 문서에 적지 않습니다.

2. **[`docs/design/`](design/)**
   - 의도와 이유를 담습니다. 구현을 마치지 않은 아키텍처와 구현을 마친 작업의 설계 원칙만 둡니다([`AGENTS.md`](../AGENTS.md)).
   - 문서 머리의 상태 줄이 종류를 알려 줍니다. 구현된 부분은 상태 줄이 가리키는 `implementation/` 문서가 현재 동작의 정본입니다.

## 문서 정합성 검사

`tests/test_docs_consistency.py`가 `README.md`, `docs/*.md`, `docs/implementation/*.md`를 검사합니다. 검사 항목은 상대 링크(`tests/test_docs_consistency.py::test_relative_links_resolve`), 본문에 적힌 `src/`·`tests/`·`ops/`·`scripts/`·`e2e/` 경로(`tests/test_docs_consistency.py::test_code_paths_exist`), Python AST 심볼 포인터 `경로.py::심볼`(`tests/test_docs_consistency.py::test_symbol_pointers_resolve`), `docs/implementation/*.md`의 하드코딩 줄번호 금지(`tests/test_docs_consistency.py::test_no_hardcoded_line_numbers`), 그리고 `ENVIRONMENT_VARIABLES.md`와 `src/claire/core/config.py::Settings`의 변수 집합·기본값입니다. `design/`은 검사하지 않습니다.

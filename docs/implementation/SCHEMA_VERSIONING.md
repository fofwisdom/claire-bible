# SQLite 스키마 버전

이 문서는 SQLite 정본 DB의 schema version과 마이그레이션을 적는다. 코드는 `meta.schema_version`과 `meta.schema_lineage`(고정 값 `claire-bible/common`)를 함께 호환성 판단에 쓴다.

- **[결정] 스키마 확장은 조율하고, 쓰이지 않는 영역은 순차 소각한다** (소유자, 2026-11-02). 아래 "이후 스키마 변경 규칙"을 따른다.

## Version 표

v13은 사용자 기능을 더하지 않은 version이다. v9의 테이블, 컬럼과 인덱스를 최소 schema로 다시 선언하고 `schema_lineage=claire-bible/common`을 추가했다. 그 밖의 컬럼과 테이블은 최소 schema와 이름 또는 의미가 충돌하지 않으면 보존한다.

| version | 상태 | 마이그레이션 처리 |
|---|---|---|
| 1–9 | 초기 이력 | 멱등 마이그레이션 후 v15로 전환 |
| 10–11 | 이전 이력 | 부가 schema를 보존하며 v15로 전환 가능 |
| 12 | 철회된 Support Bundle schema | 자동 전환 금지; 정확한 복구 절차로 먼저 v11 복원 후 전환 |
| 13 | 직전 version | `schema_lineage=claire-bible/common` 기준 단일 DB 및 `kb_id` 파티셔닝으로 승격 |
| 14 | 직전 version | 단일 SQLite DB 통합, 테마 파티셔닝(`kb_id`), 다중 사용자/신디케이션 지원, 볼트 서브시스템 영구 제거. 멱등 마이그레이션 후 v15로 전환 |
| 15 | 직전 version | 계정(`accounts`), 퇴역 USERNAME, 서버 설정, 테마·자격증명의 계정 귀속 |
| 16 | 직전 version (아래 "v16" 절) | 테마 번호(`number`), `visibility_epoch`, 임베딩 열, 레거시 호스트(`legacy_hosts`, v75에서 제거) |
| 17 | 직전 version (아래 "v17" 절) | 연합 팔로워(`federation_followers`), 툼스톤(`federation_tombstones`), 도메인 차단(`federation_domain_blocks`, v76에서 `federation_domain_moderation`으로 전환) |
| 18 | 직전 version (아래 "v18" 절) | 연합 발행 객체(`federation_objects`), 트랜잭션 아웃박스(`federation_outbox`) |
| 19 | 직전 version (아래 "v19" 절) | 계정 인터페이스 언어(`accounts.locale`, v46에서 제거) |
| 20 | 직전 version (아래 "v20" 절) | 쓰이지 않는 `syndication_*` 테이블 제거, `syndication_dispatches` 재구성 |
| 21 | 직전 version (아래 "v21" 절) | 계정 피드 구독(`feed_subscriptions`)과 피드 항목(`feed_items`) |
| 22 | 직전 version (아래 "v22" 절) | 피드 테이블을 `client.db`로 이동 |
| 23 | 직전 version (아래 "v23" 절) | `federation_objects.content_digest` |
| 24 | 직전 version (아래 "v24" 절) | `federation_objects.quote_policy` (v49에서 제거) |
| 25 | 직전 version (아래 "v25" 절) | `instance_settings`를 `server_settings`로 이름 변경 |
| 26 | 직전 version (아래 "v26" 절) | 계정 엔티티 언어(`accounts.entity_language`) |
| 27 | 직전 version (아래 "v27" 절) | 테마를 지식 베이스로 이름 변경(`knowledge_bases`, `kb_id`, `is_personal`) |
| 28 | 직전 version (아래 "v28" 절) | 공유 지식 베이스, 협업 테이블, 테마 컬렉션(`themes`), 기존 추가 테마의 공유 지식 베이스 변환 |
| 29 | 직전 version (아래 "v29 to v31" 절) | 지식 연합 테이블(`kf_*`; `kf_known_servers`는 v76에서 `federation_known_servers`로 이름 변경) |
| 30 | 직전 version (아래 "v29 to v31" 절) | 원격 지식 베이스(`kf_remote_knowledge_bases`, `theme_remote_knowledge_bases`) |
| 31 | 직전 version (아래 "v29 to v31" 절) | 원격 출처의 기여 열(`kb_contributions`), 지식 베이스 액터 |
| 32 | 직전 version (아래 "v32" 절) | 기여 제안과 권한 부여(`kf_outbound_offers`, `kf_inbound_offers`, `kf_grants`, `kf_received_grants`) |
| 33 | 직전 version (아래 "v33" 절) | 지식 연합 한도(`kf_inbox_journal` 할당 열, `kf_outbox_activities`, `kb_contributions.remote_updated_at`) |
| 34 | 직전 version (아래 "v34" 절) | `kf_outbound_offers.automatic` |
| 35 | 직전 version (아래 "v35" 절) | 링크 확장 원천 이름(`raw_inbox.source`), 동일 주제 출처 병합의 shadow 기록(`same_subject_shadow`) |
| 36 | 직전 version (아래 "v36" 절) | shadow 기록의 사람 판정 열(`same_subject_shadow.verdict*`) |
| 37 | 직전 version (아래 "v37" 절) | 개인 지식베이스 출처 공개(`accounts.personal_source_public`) |
| 38 | 직전 version (아래 "v38" 절) | 엔티티 쌍 검토(`pair_review_items`, `pair_review_verdicts`)와 옛 shadow 기록의 1회 채움 |
| 39 | 직전 version (아래 "v39" 절) | 임베딩 공간 레지스트리(`embedding_spaces`), KB별 활성/목표 공간(`active_space_id`, `target_space_id`), 다중 공간 벡터 PK(`embeddings(owner_id, kb_id, space_id)`) |
| 40 | 직전 version (아래 "v40" 절) | OAuth 2.1 스코프·회전·TX·Device Grant(`oauth_*`) 및 클라이언트 추출 스테이징(`accounts.extraction_mode`(v45에서 제거), `documents` 스테이징 열) |
| 41 | 직전 version (아래 "v41" 절) | USERNAME 대소문자 보존·비구별 인덱스, 7일 보호 이름 변경 |
| 42 | 직전 version | `accounts.summary` (코드 `_migrate_v42_account_summary`) |
| 43 | 직전 version (아래 "v43" 절) | 고유 주소 대장 `permalinks`, `doc_shares` 이관 후 테이블 제거 |
| 44 | 직전 version (아래 "v44" 절) | USERNAME 없는 계정을 `setup_required` 상태로만 허용하는 트리거 |
| 45 | 직전 version (아래 "v45" 절) | 계정 추출 모드 `accounts.extraction_mode` 제거, 요청의 추출 모드 `raw_inbox.extraction_mode` |
| 46 | 직전 version (아래 "v46" 절) | 선호 언어: `accounts.preferred_languages`, 서버 기본 언어 `server_settings.default_languages`, `accounts.locale` 제거 |
| 47 | 직전 version (아래 "v47" 절) | 실험실 측정 기록 `lab_runs` |
| 48 | 직전 version (아래 "v48" 절) | `CLAIRE_ANONYMOUS_READONLY` 퇴역: 개인 지식베이스 `knowledge_bases.is_public` 이관 |
| 49–62 | 직전 version (아래 각 절. v59는 절이 없다) | 발행 문서 인용, 정리본과 +1(v50–v57), 문서 출처 키, IdP 세션 최대 수명, 정리본 작업 `rendition_jobs`(v59), MCP 클라이언트, 계정 시간대, 로그 보관 기간 |
| 63 | 직전 version (아래 "v63" 절) | 별칭 교정: 교정 건, 질의, 판정, 동작 기록, 별칭 제외, 일괄 점검 테이블과 서버 설정 |
| 64 | 직전 version (아래 "v64" 절) | 내장 OAuth 2.1 RFC 8707 `resource`·`client_name` 열 추가, 비해시(`sha256:` 미보유) 레거시 OAuth 토큰/코드/대기 요청 정리 |
| 65 | 직전 version (아래 "v65" 절) | 세계관 격리: `knowledge_bases.effective_knowledge_type`·`worldview_updated_at`, `documents.worldview_hint`, `kf_remote_knowledge_bases.firewall_blocked`, `kb_worldview_overrides` |
| 66 | 직전 version (아래 "v66" 절) | 선언적 TBox·명제 테이블(`propositions`, `proposition_evidence`), `relations` 시간·출처 투영 열, 안전 업서트(`ON CONFLICT DO UPDATE`) |
| 67 | 직전 version (아래 "v67" 절) | 발행 취소 시각 `federation_objects.withdrawn_at` |
| 68 | 직전 version (아래 "v68" 절) | v14 이전 승격 DB의 `relations(kb_id, type, source_id, target_id)` 고유 인덱스 `idx_relations_kb_triple` 보장 |
| 69 | 직전 version (아래 "v69" 절) | 개인 지식 베이스의 저장된 이름과 설명(`knowledge_bases.label`, `description`)을 비움: 둘 다 UI 텍스트 |
| 70 | 직전 version (아래 "v70" 절) | 문서 병합·분리 테이블(`document_merge_candidates`, `document_merge_proposals`, `document_merge_verdicts`, `document_merges`, `document_merge_members`, `document_merge_exclusions`), 캐시 `document_merge_state`, LSH 밴드 색인 `document_minhash_bands`, 점검 실행 `document_merge_runs` |
| 71 | 직전 version (아래 "v71" 절) | 교차 레이어 세계관 브리지(`themes.canonical_kb_id`, `kb_layer_subscriptions`, `cross_layer_bridges`, `cross_layer_bridge_suggestions`, `server_settings.max_layer_subscriptions_per_kb`) |
| 72 | 직전 version (아래 "v72" 절) | Gemini Decisions 그림자 평가: `server_settings['decisions_shadow.enabled']`, `pair_review_items.decisions_noul_context` |
| 73 | 직전 version (아래 "v73" 절) | 직접 KB 참조 계층(`kb_layer_subscriptions.target_kb_id`, `cross_layer_bridges.target_kb_id`, nullable `target_theme_id`, 부분 고유·`COALESCE` 인덱스) |
| 74 | 직전 version (아래 "v74" 절) | 공개 현실 지식 전역 자동 투영(`idx_entities_norm_kb`), 테마 공유 참조 테이블(`theme_layer_subscriptions`, `theme_layer_bridges`), `<74` 이전 브리지·구독·`canonical_kb_id` 1회 초기화 |
| 75 | 직전 version (아래 "v75" 절) | 레거시 호스트 308 리다이렉트와 일몰 시계 제거: `legacy_hosts` 테이블, `server_settings.legacy_host_policy` 삭제 |
| 76 | 직전 version (아래 "v76" 절) | 연합 서버 관리: 알려진 서버 `federation_known_servers`(`kf_known_servers` 이름 변경, 접촉·전달 상태 열), 도메인 중재 규칙 `federation_domain_moderation`(`federation_domain_blocks` 전환), 서버 퍼지 기록 `federation_server_purges` |
| 77–81 | 직전 version (절은 [`FEDERATION.md`](FEDERATION.md)에 있다) | 연합 신고(v77), 프로필 미디어(v78), 이식 가능한 신원 열(v79), `federation_profile_media.digest_multibase`(v80), `federation_outbox`의 `move` 종류(v81) |
| 82 | 직전 version (아래 "v82" 절) | 에이전트 경로만 출처인 단언 관계의 `confidence` 0.9를 1.0으로 변경(미러 명제와 대칭 엣지 포함). 테이블과 열은 바뀌지 않는다 |
| 83 | 직전 version (아래 "v83" 절) | 에이전트 플러그인 claim마다 서버가 발급한 판단 요청 id 기록(`client_judgement_requests`) |
| 84 | 직전 version (아래 "v84" 절) | OAuth 클라이언트의 API 계열(`oauth_clients.api`)과 Mastodon 호환 클라이언트 API 애플리케이션의 `website`·`scopes` 열 |
| 85 | 직전 version (아래 "v85" 절) | 엔티티·명제 단위의 세계관: `entities`·`propositions`·`proposition_evidence`·`relations`의 `worldview` 열, `documents.worldview_hint` 삭제, 개인 지식 베이스의 `effective_knowledge_type` = NULL |
| 86 | 직전 version (아래 "v86" 절) | `account_reputation`에서 `fiction_share`·`fiction_like_documents`·`campaign_day` 삭제, `server_settings`의 `reputation_fiction_share_limited`·`reputation_fiction_share_low` 삭제 |
| 87 | 직전 version (아래 "v87" 절) | `kb_signatures`의 키를 `(kb_id, knowledge_type)`으로 변경(개인 지식 베이스는 지식 유형마다 시그니처를 가질 수 있다). 공유 지식 베이스의 행은 남고 개인 지식 베이스의 행은 지운다 |
| 88 | 직전 version (아래 "v88" 절) | 단위 세계관 출처(`worldview_source`)·판정 충돌(`worldview_disputed`) 열을 추가하고, 기존 충돌 명제를 백필한다 |
| 89 | 직전 version (아래 "v89" 절) | `auth_sessions`의 세션 토큰과 `nonce`를 `sha256:` 다이제스트로 바꾸고, 끝이 없던 Mastodon 호환 클라이언트 API 토큰에 끝 시각을 준다. 테이블과 열은 바뀌지 않는다 |
| 90 | 직전 version (아래 "v90" 절) | 양방향 시드 엔티티 자동 기여 테이블(`kb_auto_rule_seeds`, `kb_auto_rule_excluded_kbs`, `kb_auto_contribution_denials`) 및 업그레이드 1회 초기화 |
| 91 | 직전 version (아래 "v91" 절) | 계정 공개 컬렉션 표시 설정(`accounts.hide_collections`) |
| 92 | 직전 version (아래 "v92" 절) | 원격 정리본 FEP-22cd 번역(`remote_renditions.language`, `remote_renditions.translations_manifest_json`, `remote_rendition_translations`) |
| 93 | 직전 version (아래 "v93" 절) | 공개 크롤링 및 사이트맵 기본 설정 시딩(`server_settings.public_crawling`) |
| 94 | 직전 version (아래 "v94" 절) | 이전된 계정의 읽기 전용 잠금(`accounts.moved_locked`) |
| 95 | 직전 version (아래 "v95" 절) | `documents.meta`에서 `"heatmap_matrix"` 키 제거(`resolution_log` 및 다른 키 보존, 테이블 삭제 없음) |
| 96 | 직전 version (아래 "v96" 절) | 모순 감사 그룹 및 구성원 테이블(`contradiction_groups`, `contradiction_group_members`)과 `kb_id` 인덱스 추가 |
| 97 | 직전 version (아래 "v97" 절) | (이력) 계정 UI 스타일 초기 이름(`accounts.ui_theme`)과 서버 기본값(`server_settings.default_ui_theme`); v98에서 `ui_style`로 이관 |
| 98 | 직전 version (아래 "v98" 절) | 계정 UI 스타일 설정(`accounts.ui_style`)과 서버 기본 UI 스타일(`server_settings.default_ui_style`) 및 v97 설정 이관 |
| 99 | 직전 version (아래 "v99" 절) | 본문·초록·정리본 언어 열(`documents.summary_lang`, `documents.detail_lang`, `document_renditions.language`, NULL 허용, 백필 없음) |
| 100 | 직전 version (아래 "v100" 절) | 공유 KB Case 협업 및 다중 에이전트 서기 연맹(`knowledge_bases.{scribe_federation_state, scribe_note_visibility, scribe_federation_scope, scribe_terminated_at, scribe_terminated_by_account_id}`, `kb_contributions.case_public_id`, `kb_cases`, `kb_case_items`, `agent_identities`, `scribe_timeline_entries`, `scribe_reactions`, `scribe_media_assets`, `scriptorium_posts`, `scribe_followers`) |
| 101 | 직전 version (아래 "v101" 절) | 에이전트 플러그인 용어 통일(`extractions.provider`, `extractions.raw_response`, `documents.meta`의 `agent_client` → `agent_plugin` 멱등 이관) |
| 102 | 현재 version (아래 "v102" 절) | 다중 에이전트 실시간 종합 라운드/주장(`case_synthesis_rounds`, `case_synthesis_claims`), 실행 가드레일(`kb_cases.{breaker_state, breaker_reason, breaker_updated_at, breaker_updated_by_account_id, turn_budget_limit, turns_used}`), 사건 이벤트 스트림·인박스·웹훅(`case_events`, `case_event_cursors`, `case_webhooks`, `case_webhook_deliveries`) |
| 103 이상 | 미래 version | 현재 코드가 변경하지 않고 거부 |

v12는 정본 DB에 진단 테이블을 추가해 관측성 저장소 분리 원칙(PRINCIPLES A4)을 위반했던 version이므로 영구 폐기한다(`RETIRED_SCHEMA_VERSIONS`).

### Retired v12 recovery

Basis: commit d15ae8e0 (2026-11-16).

- **[code]** `init_db` in `src/claire/store/db.py` recovers a v12 database itself, before the normal migration (`_restore_local_support_v12_to_v11`). There is no separate procedure.
- **[code]** In one `BEGIN IMMEDIATE` transaction it checks the version again and the exact column signature of `ingest_attempts` and `fetch_attempts` (`_LOCAL_SUPPORT_V12_COLUMNS`). If the signature is different, it rolls back and fails. It does not guess.
- **[code]** It writes all rows of the two tables as JSONL plus `manifest.json` (row counts, bytes, SHA-256) to `data/raw/migrations/support-diagnostics-v12-to-v11-<UTC time>-<path hash>-<random>/` (`_export_local_support_v12`). The directory has mode `0700`, the files `0600`. It syncs the files and the directories to disk. If an export step fails, it removes the incomplete directory.
- **[code]** Only after the export, it drops the two tables and their indexes and sets `meta.schema_version` to 11. Then the same `init_db` call migrates the database to the current version and writes `schema_lineage`.
- **[decision]** v12 stays reserved. The recovery target is always v11.

## v14 (단일 데이터베이스 및 테마 파티셔닝)

v14는 물리적으로 분리되어 있던 멀티 데이터베이스(`themes/*/claire.db`)를 단일 정본 SQLite 데이터베이스(`data/claire.db`)로 통합하고, 논리적 테마 격리를 `kb_id` 컬럼과 복합 인덱스로 완비한 버전이다. 또한 외부 연동 및 테마 간 교차 적재를 위한 신디케이션(Syndication) 인프라를 구축하고, 옵시디언 볼트(Obsidian Vault) 마크다운 투영 서브시스템을 영구 제거하였다.

1. **단일 DB 통합 및 `kb_id` 파티셔닝**:
   - `documents`, `entities`, `relations`, `embeddings`, `raw_inbox`, `extractions`, `proposals`, `jobs`, `refresh_queue`, `expand_queue`, `document_snapshots`, `document_presentations`, `doc_shares`, `purged_tombstones`에 `kb_id INTEGER NOT NULL DEFAULT 0` 컬럼 추가.
   - `(kb_id, ...)` 복합 인덱스를 전면 배치하여 테마 간 데이터 누수를 물리적으로 방지하고 쿼리 성능 보장.
   - 서버 시작 시 `KnowledgeBaseManager.reload()`가 기존의 `themes/*/claire.db` 파일을 자동 감지하여 `data/claire.db`로 병합 마이그레이션하고, 완료된 파일은 `claire.db.migrated`로 보존.
2. **다중 사용자 및 테마 거버넌스 인프라**:
   - `users`: 사용자 계정, 역할, 쿼터.
   - `themes`: 테마 메타데이터, 도메인 FQDN, 공개/협업자 권한 설정.
   - `theme_members`: 테마별 사용자 멤버십 및 권한.
3. **신디케이션(Syndication) 인프라**:
   - `syndication_accounts`, `syndication_targets`, `syndication_items`, `syndication_dispatches`. v20에서 `syndication_dispatches`만 남았다(아래 "v20" 절).
   - 테마 간 교차 적재 및 외부 프로토콜(ActivityPub, AT Protocol 등) 송수신 큐 지원.
4. **옵시디언 볼트(Obsidian Vault) 서브시스템 영구 제거**:
   - 로컬 파일시스템 볼트 마크다운 동기화 로직 전면 삭제.
   - SQLite DB 본문(`raw_text`, `detail_html`)만을 단일 정본으로 유지.

## v14 불변 규칙

- `schema_version=14`와 `schema_lineage=claire-bible/common`의 의미를 재작성하지 않는다.
- version은 같지만 lineage가 없거나 다른 DB를 호환 대상으로 간주하지 않는다.
- 미래 version과 알 수 없는 폐기 version을 현재 코드가 추측해 변경하지 않는다.
- 별도 SQLite 저장소와 archive·registry 포맷은 각자의 namespace와 version을 사용한다. 보조 저장소의 version 변경은 지식 DB version 증가를 뜻하지 않는다.

## v15 (계정, P1)

확인 기준: P1 계정 코어 커밋(`d5e8fb4` 다음) (2026-11-02). 근거 표기는 [PRINCIPLES.md](../PRINCIPLES.md) F1을 따른다. 설계: [MULTI_ACCOUNT_NAMESPACE_AND_SINGLE_FQDN_DESIGN.md](../design/MULTI_ACCOUNT_NAMESPACE_AND_SINGLE_FQDN_DESIGN.md) §13.1. 계정 동작은 [ACCOUNTS.md](ACCOUNTS.md)에 있다.

- **[코드] 버전 상수**: `src/claire/store/db.py`의 `SCHEMA_VERSION = 15`, lineage는 `claire-bible/common` 그대로다. `_validate_migration_source`는 저장된 version이 15보다 크면 변경 없이 거부한다.
- **[코드] 추가 객체**(`_migrate_v15_accounts`, 모두 `IF NOT EXISTS`·`_ensure_column`으로 멱등)
  - 테이블 `accounts`, `username_tombstones`, `server_settings`
  - 인덱스 `idx_accounts_single_admin`(관리자 한 명), `idx_knowledge_bases_account_personal`(계정마다 기본 테마 하나)
  - 트리거 `accounts_username_immutable`(설정된 USERNAME 변경 거부)
  - 열 `themes.account_id`, `auth_sessions.account_id`, `auth_sessions.authenticated_at`, `oauth_codes.account_id`, `oauth_tokens.account_id`, `oauth_auth_requests.account_id`
- **[코드] 데이터 이관**(멱등): `server_settings.id_salt`가 없을 때만 만든다. 관리자 행(`id=1`, `role=admin`, `status=setup_required`, `username=NULL`)이 없을 때만 만들고, `public_id`는 고정 상수 `ADMIN_LEGACY_PUBLIC_ID_UNIX_MS`로 계산해 다시 실행해도 같다. `account_id`가 NULL인 테마와 자격증명 행을 1로 채운다. `id=1` 행이 관리자가 아니면 실패한다. v14의 `users` 테이블은 그대로 두고 쓰지 않는다.
- **[코드] 기본 테마 중복이면 실패**: v15 블록의 첫 단계(`_check_single_default_theme_per_account`)가 한 계정(NULL은 1로 봄)에 `is_personal=1` 테마가 둘 이상인지 본다. 있으면 어느 쪽이 기본인지 추측하지 않고 `RuntimeError`(계정과 `themes.id` 목록 포함)를 낸다. 이 검사는 v15 객체를 만들기 전에 실행되고 `init_db`는 `schema_version`을 쓰기 전에 멈추므로, v14 DB에서는 v15 테이블·열·행을 하나도 쓰지 않고 `schema_version=14`가 남는다(`tests/test_schema_v15.py`의 `test_multiple_default_themes_fail_migration_without_changes`). `is_personal=1`을 계정마다 하나로 고친 뒤 다시 실행한다.
- **[코드] 보조 파일**: `data/themes.json` 항목과 `data/auth/api_tokens.json` 항목에 `account_id`가 없으면 관리자(1)로 읽는다. 값이 정수가 아니면 테마는 `ValueError`, API 토큰은 그 항목을 무시한다.

## v16 (테마 번호와 레거시 호스트, P2)

확인 기준: P2 멀티 서브에이전트 통합 (2026-11-03). 설계: [MULTI_ACCOUNT_NAMESPACE_AND_SINGLE_FQDN_DESIGN.md](../design/MULTI_ACCOUNT_NAMESPACE_AND_SINGLE_FQDN_DESIGN.md) §7.2, §13.2.

- **[코드] 버전 상수**: v16 도입 당시 `src/claire/store/db.py`의 `SCHEMA_VERSION`은 16이었다(현재 값은 아래 "v17" 절). lineage는 `claire-bible/common` 그대로다.
- **[코드] 추가 객체**(`_migrate_v16_theme_numbers`, 모두 `IF NOT EXISTS`·`_ensure_column`으로 멱등):
  - 테이블 `legacy_hosts`: `(host TEXT PRIMARY KEY, kb_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE, activated_at REAL, sunset_at REAL, indefinitely INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL)`
  - 인덱스 `idx_legacy_hosts_kb_id`
  - 열 `themes.number`(INTEGER UNIQUE), `themes.visibility_epoch`(INTEGER NOT NULL DEFAULT 1), `themes.embed_provider`(TEXT NOT NULL DEFAULT ''), `themes.embed_model`(TEXT NOT NULL DEFAULT '')
- **[코드] 테마 번호 백필**: `themes.number`가 비어 있는 행을 `timestamp_id("themes", salt, unix_ms)`로 채운다. `created_at=0`이거나 비어 있는 레거시 행은 `ADMIN_LEGACY_PUBLIC_ID_UNIX_MS`로 하한을 고정하여 모든 이관 번호가 `>= 2^56`이 되도록 보장한다(A3).
- **[코드] 레거시 호스트 이관**: v16은 기존 `themes.fqdn` 값이 있는 행을 `legacy_hosts` 테이블로 복사했고, 서버 정책 `server_settings.legacy_host_policy`를 두었다. v75가 둘 다 지웠다. 지금 v16 단계는 `legacy_hosts`를 만들지 않고 복사하지 않는다.

## v17 (연합 팔로워, 툼스톤, 도메인 차단, Fedify 사이드카 FP2-1)

확인 기준: FP2-1 구현 (2026-11-11). 현재 동작: [FEDERATION.md](FEDERATION.md) §5.6.

- **[코드] 버전 상수**: v17 도입 당시 `SCHEMA_VERSION`은 17이었다(현재 값은 아래 "v18" 절). lineage는 `claire-bible/common` 그대로다.
- **[코드] 추가 객체**(`_migrate_v17_federation`, 모두 `IF NOT EXISTS`로 멱등. 테이블만 더하고 기존 행은 바꾸지 않는다, A3):
  - 테이블 `federation_followers`: `(public_id INTEGER UNIQUE NOT NULL, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, actor_iri TEXT NOT NULL, inbox_iri TEXT NOT NULL, shared_inbox_iri TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY (account_id, actor_iri))`. `public_id`는 시간 정렬 번호(`claire.core.ids`)이고 컬렉션 커서다.
  - 인덱스 `idx_federation_followers_actor`(`actor_iri`): 원격 액터의 `Delete`·`Update`가 계정과 무관하게 행을 찾는다. 옛 설계 초안에는 없던 인덱스다.
  - 테이블 `federation_tombstones`: `(public_id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('actor', 'object')), gone_at REAL NOT NULL)`. USERNAME이 없고(K4) `accounts` 외래 키도 없다. 퍼지 뒤에도 행이 남아야 하기 때문이다.
  - 테이블 `federation_domain_blocks`: `(domain TEXT PRIMARY KEY, created_at REAL NOT NULL, created_by INTEGER NOT NULL REFERENCES accounts(id), note TEXT NOT NULL DEFAULT '')`. `domain`은 소문자 ASCII(punycode)다. v76부터 v17 단계는 이 테이블을 만들지 않는다. v76 단계가 `federation_domain_moderation`을 만들고 기존 행을 옮긴다(아래 "v76" 절).
- **[코드] 저장소 함수**: `src/claire/store/federation.py`. 팔로워 저장(`upsert_follower`, 키는 `(account_id, actor_iri)`), 삭제, 원격 액터 단위 삭제·인박스 갱신, 개수, 커서 페이지(`max_id`·`min_id`·`since_id`), 툼스톤 기록·조회, 도메인 정규화·차단·해제·목록·판정(`blocking_domain`, 차단은 하위 도메인에도 적용), 차단 목록 ETag. v76부터 차단·해제·목록 함수와 차단 목록 ETag 대신 중재 규칙 함수와 `server_rules_etag`가 있다(아래 "v76" 절). 이 모듈의 함수는 커밋하지 않는다.
- **[코드] 설계와 다른 점**: 옛 설계 초안은 `federation_objects`와 `federation_outbox`도 version 17에 적었다. 이 두 테이블은 FP3-1에서 그 코드와 함께 v18로 더했다(쓰이지 않는 스키마를 먼저 만들지 않는다).
- **[테스트]** `tests/test_schema_v17.py`.

## v18 (연합 발행 객체와 아웃박스, Fedify 사이드카 FP3-1)

확인 기준: FP3-1 구현 (2026-11-11). 현재 동작: [FEDERATION.md](FEDERATION.md) §7.6.

- **[코드] 버전 상수**: v18 도입 당시 `src/claire/store/db.py`의 `SCHEMA_VERSION`은 18이었다(현재 값은 아래 "v19" 절). lineage는 `claire-bible/common` 그대로다.
- **[코드] 추가 객체**(`_migrate_v18_federation_publishing`, 모두 `IF NOT EXISTS`로 멱등. 테이블만 더한다, A3):
  - 테이블 `federation_objects`: `(public_id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, kb_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE, document_id TEXT NOT NULL, published_by_account_id INTEGER NOT NULL REFERENCES accounts(id), published_at REAL NOT NULL, updated_at REAL NOT NULL, UNIQUE (kb_id, document_id))`. `public_id`는 시간 정렬 번호이고 객체 ID이자 아웃박스 컬렉션 커서다.
  - 인덱스 `idx_federation_objects_account`(`account_id, public_id`). 옛 설계 초안에는 없던 인덱스다.
  - 테이블 `federation_outbox`: `(id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('create', 'update', 'delete', 'update_actor', 'delete_actor')), object_public_id INTEGER, status TEXT NOT NULL CHECK (status IN ('pending', 'handed_off', 'rejected')), lease_until REAL, error_code TEXT, created_at REAL NOT NULL, handed_off_at REAL)`. `account_id`에는 기본값도 외래 키도 없다(설계 §8.3 항목 5, 퍼지 뒤에도 `delete_actor` 작업이 남아야 한다).
  - 인덱스 `idx_federation_outbox_ready`(`status, id`).
- **[코드] 저장소 함수**: `src/claire/store/federation.py`의 `publish_document`, `retract_object`, `add_outbox_task`, `lease_outbox_tasks`, `ack_outbox_task`, `count_pending_tasks`, `list_objects`, `count_objects`. 커밋은 호출자가 한다. 객체 행과 작업 행은 한 트랜잭션에 쓴다.
- **[테스트]** `tests/test_federation_publish.py`. `tests/test_kb_id_explicit.py`가 `federation_objects` 질의의 `kb_id` 명시를 검사한다.

## v19 (계정 인터페이스 언어, i18n IP1-2)

확인 기준: IP1-2 구현 (2026-11-12). 현재 동작: [I18N.md](I18N.md).

- **[코드] 버전 상수**: v19 도입 당시 `src/claire/store/db.py`의 `SCHEMA_VERSION`은 19였다(현재 값은 아래 "v20" 절). lineage는 `claire-bible/common` 그대로다.
- **[코드] 추가 객체**(`_migrate_v19_account_locale`, `_ensure_column`으로 멱등. NULL 허용 열 하나만 더한다, A3):
  - 열 `accounts.locale`: `TEXT CHECK (locale IS NULL OR locale IN ('en', 'ko'))`. NULL은 자동 협상(쿠키 → `Accept-Language` → `CLAIRE_LANG` → `en`)이다. 기존 계정과 새 계정의 기본값은 NULL이다.
- **[코드] 데이터 이관**: 없다.
- **[코드] 저장소 함수**: `src/claire/store/accounts.py`의 `AccountStore.update_locale`. `None`과 `""`는 NULL을 쓰고, `en`·`ko`가 아닌 값은 쓰기 전에 `ValueError("invalid_locale")`를 낸다.
- **[테스트]** `tests/test_i18n_api.py`.

## v20 (`syndication_*` 정리, 원격 읽기 P5)

확인 기준: P5 구현 (2026-11-13). 설계: [FEDERATION_REMOTE_READING_DESIGN.md](../design/FEDERATION_REMOTE_READING_DESIGN.md) §4.3. 결정: 운영 서버는 하나이고 그 서버에서 신디케이션 기능을 쓴 적이 없다(소유자, 2026-11-13).

- **[코드] 버전 상수**: v20 도입 당시 `src/claire/store/db.py`의 `SCHEMA_VERSION`은 20이었다(현재 값은 아래 "v21" 절). lineage는 `claire-bible/common` 그대로다.
- **[코드] 제거 객체**(`_migrate_v20_syndication_cleanup`, 멱등):
  - 테이블 `syndication_items`, `syndication_targets`, `syndication_accounts`와 인덱스 `idx_synd_items_kb_collected`, `idx_synd_items_kb_canon`, `idx_synd_items_kb_doc`. 새 DB의 `SCHEMA`에도 없다.
  - 저장소 함수 `create_syndication_account`, `get_syndication_account`, `list_syndication_accounts`, `save_syndication_account_token`, `load_syndication_account_token`. 테마 삭제(`store/knowledge_base.py`)와 계정 퍼지(`store/accounts.py`)의 정리 목록에서도 `syndication_items`를 뺐다.
- **[코드] 재구성**: `syndication_dispatches`에서 `item_id`·`account_id` 열을 뺀다. 새 테이블을 만들고 모든 행을 같은 ID와 값으로 복사한 뒤 바꿔 넣는다(A3). 인덱스 `idx_synd_dispatches_kb`는 다시 만든다. 퍼지 없이 삭제된 테마의 행도 복사하도록 재구성 동안만 외래 키 검사를 끈다. `POST /syndication/dispatch`와 `GET /syndication/dispatches`의 동작은 같다. 목록 응답의 행에는 늘 NULL이던 `item_id`·`account_id` 키가 더 없다.
- **[코드] 안전 규칙**: 서버 운영자는 DB를 직접 관리하지 않는다고 본다. 그래서 마이그레이션은 시작을 멈추지 않고 행도 지우지 않는다. 제거할 세 테이블 중 행이 있는 테이블은 지우지 않고 `<이름>_retired_v20`으로 이름만 바꾸어 남기며, 경고 로그에 테이블 이름과 행 수를 적는다(`_retire_v20_filled_tables`). 테마 삭제와 계정 퍼지는 이 테이블의 행도 `kb_id`로 지운다(`V20_RETIRED_SYNDICATION_TABLES`). 빈 테이블은 지운다.
- **[코드] 설계와 다른 점**: 설계는 version 20을 FP4-2 전체(이 정리와 `federation_following` 등)에 적었다. 코드에서는 이 정리만 version 20이다.
- **[테스트]** `tests/test_schema_v20.py`.

## v21 (계정 피드, 원격 읽기 FP4-F1)

확인 기준: FP4-F1 구현 (2026-11-13). 설계: [FEDERATION_REMOTE_READING_DESIGN.md](../design/FEDERATION_REMOTE_READING_DESIGN.md) §1.3 규칙 7, §14 피드 단위 표(RD13, RD15). 동작은 [FEDERATION.md](FEDERATION.md) §15에 있다.

- **[코드] 버전 상수**: `src/claire/store/db.py`의 `SCHEMA_VERSION = 21`, lineage는 `claire-bible/common` 그대로다. `_validate_migration_source`는 저장된 version이 21보다 크면 변경 없이 거부한다.
- **[코드] 추가 객체**(`_migrate_v21_account_feeds`, 모두 `IF NOT EXISTS`로 멱등. 테이블만 더하고 기존 행은 바꾸지 않는다, A3):
  - 테이블 `feed_subscriptions`: `(id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, url TEXT NOT NULL, site_url TEXT, title TEXT NOT NULL DEFAULT '', folder TEXT NOT NULL DEFAULT '', format TEXT CHECK (format IS NULL OR format IN ('rss', 'atom', 'json')), etag TEXT, last_modified TEXT, websub_hub TEXT, websub_topic TEXT, last_polled_at REAL, last_success_at REAL, next_poll_at REAL, last_status INTEGER, last_error TEXT, failure_count INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL, UNIQUE (account_id, url))`. `folder`는 한 단계이고 빈 문자열은 폴더 없음이다. `format`은 첫 성공 폴링 전에는 NULL이다.
  - 인덱스 `idx_feed_subscriptions_next_poll`(`next_poll_at`): 스케줄러가 폴링할 피드를 찾는다.
  - 테이블 `feed_items`: `(id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, feed_id INTEGER NOT NULL REFERENCES feed_subscriptions(id) ON DELETE CASCADE, item_key TEXT NOT NULL, url TEXT, title TEXT NOT NULL DEFAULT '', author TEXT, summary TEXT, content TEXT, categories TEXT NOT NULL DEFAULT '[]', published_at REAL, modified_at REAL, fetched_at REAL NOT NULL, unread INTEGER NOT NULL DEFAULT 1 CHECK (unread IN (0, 1)), starred INTEGER NOT NULL DEFAULT 0 CHECK (starred IN (0, 1)), linked_kb_id INTEGER, linked_doc_id TEXT, UNIQUE (feed_id, item_key))`. `categories`는 원문 태그의 JSON 배열이다. `linked_kb_id`·`linked_doc_id`에는 외래 키가 없다. 적재된 문서는 공유 자산이고 피드 자료를 지워도 문서는 지우지 않는다(설계 §10 규칙 5).
  - 인덱스 `idx_feed_items_account`(`account_id, id`): 항목 목록의 커서 페이지.
- **[코드] 데이터 이관**: 없다.
- **[코드] 저장소 함수**: `src/claire/store/feeds.py`. 모든 함수가 호출자 계정을 질의에 넣는다. 계정 퍼지(`AccountStore.purge`)는 `delete_account_feed_data`로 그 계정의 두 테이블 행을 지운다. 계정 행은 퍼지 뒤에도 남으므로 `ON DELETE CASCADE`에 기대지 않는다.
- **[코드] 설계와 다른 점**: 설계 §7.1은 FP4의 테이블을 version 22에 적었다. 피드 단위가 먼저 시작해서(소유자, 2026-11-13) 피드 테이블은 version 21이다. 설계에는 열 목록이 없었다.
- **[테스트]** v21의 생성 테스트는 v22에서 지웠다. 이동은 `tests/test_client_db.py`가 검사한다.

## v22 (피드 테이블을 `client.db`로 이동, RD27)

확인 기준: FP4-2와 DS-1 구현 (2026-11-13). 설계: [DATA_STORE_LAYOUT_DESIGN.md](../design/DATA_STORE_LAYOUT_DESIGN.md) §3.2.

- **[코드] 버전 상수**: `SCHEMA_VERSION = 22`.
- **[코드] 이관**(`_migrate_v22_move_feed_tables`, 멱등): `claire.db`에 피드 테이블이 있으면, 행을 같은 ID로 `claire.db` 옆의 `client.db`에 복사하고, 모든 ID가 들어갔는지 확인한 뒤에만 두 테이블과 인덱스를 지운다. 복사가 끝나지 않으면(오류, 또는 파일 없는 메모리 DB에 행이 있는 경우) 테이블을 두고 다음 기동에서 다시 시도한다. 행은 잃지 않는다. 운영자가 할 일은 없다.
- **[코드]** `_migrate_v21_account_feeds`는 이제 아무것도 만들지 않는다. 새 DB의 `claire.db`에는 피드 테이블이 없다.
- **[테스트]** `tests/test_client_db.py`. 다른 테스트는 버전 번호 대신 `dbm.SCHEMA_VERSION`과 비교한다(DS-2).

## v23 (발행 문서의 내용 다이제스트, FP4-P1)

확인 기준: FP4-P1 잔여 구현 (2026-11-15). 설계: [FEDERATION_REMOTE_READING_DESIGN.md](../design/FEDERATION_REMOTE_READING_DESIGN.md) §5.5 규칙 5, 7.

- **[코드] 버전 상수**: `SCHEMA_VERSION = 23`.
- **[코드] 이관**(`_migrate_v23_object_content_digest`, 멱등): `federation_objects`에 `content_digest TEXT` 열을 더한다. 값은 팔로워가 마지막으로 받은 요약(없으면 제목)과 공유 토큰의 SHA-256이다. 이전 버전의 행은 NULL이며, 첫 비교에서 값만 채우고 `Update`를 보내지 않는다(규칙 7).
- **[테스트]** `tests/test_federation_publish.py`.

## v24 (발행 문서의 인용 정책, FP4-9Q)

확인 기준: FP4-9Q 구현 (2026-11-15). 설계: [FEDERATION_REMOTE_READING_DESIGN.md](../design/FEDERATION_REMOTE_READING_DESIGN.md) §5.4 규칙 6, §7.1.

- **[코드] 버전 상수**: v24 도입 당시 `SCHEMA_VERSION`은 24였다(현재 값은 아래 "v25" 절).
- **[코드] 이관**(`_migrate_v24_object_quote_policy`, 멱등): `federation_objects`에 `quote_policy TEXT NOT NULL DEFAULT 'manual'` 열을 더한다. `CHECK`는 `public`, `followers`, `manual`, `nobody`만 허용한다. 이전 버전의 행은 기본값 `manual`을 받는다. 이관은 기동 때 스스로 끝나며 운영자가 할 일은 없다.
- **[코드] 위치 근거**: 정책 변경과 `update` 작업(`federation_outbox`)이 `claire.db`의 한 트랜잭션에 있어야 하므로 이 열은 `client.db`가 아니라 `claire.db`에 둔다(`store.federation.set_object_quote_policy`).
- **[테스트]** `tests/test_federation_quotes.py`.

### 별도 저장소: `client.db` (`claire.db` 옆)

- **[코드]** 계정의 소통 데이터(피드, 팔로잉, 받은 게시물, 클라이언트 아웃박스)는 `claire.db`와 같은 폴더의 `client.db`에 있다(`src/claire/store/client_db.py`). 자체 `client_meta.schema_version`을 쓰며 현재 값은 `src/claire/store/client_db.py::CLIENT_SCHEMA_VERSION` (`28`), lineage는 `claire-client`다. 이 번호는 `claire.db` version과 무관하다.
  - **v1 (FP4-2)**: `feed_subscriptions`, `feed_items`(v21과 같은 열, `account_id`는 외래키 없는 값), `federation_following`, `federation_account_settings`(v8에서 제거), `federation_client_outbox`(설계 §5.2의 클라이언트 작업 종류, `target_iri`, `ref_id`).
  - **v2 (FP4-4)**: `federation_timeline_items`(계정이 받은 원격 게시물, 키 `(account_id, object_iri)`, 설계 §7.1). 테이블 추가만 한다.
  - **v3 (FP4-7)**: `federation_media_cache`(원격 미디어 캐시 기록, 키 `url_hash`, 설계 §7.2). 계정 열이 없고 모든 계정이 함께 쓴다. 테이블 추가만 하며, 이관은 기동 때 스스로 끝난다.
  - **v4 (FP4-8)**: `federation_object_reactions`(자기 객체에 대한 원격 `Like`·`Announce` 기록, 키 `(object_public_id, kind, actor_iri)`, 객체 소유 계정 `account_id`), `federation_auto_replies`(비공개 메시지 자동 안내 기록, 키 `(account_id, sender_iri)`, 내용은 저장하지 않음). 설계 §7.1. 테이블 추가만 하며, 이관은 기동 때 스스로 끝난다.
  - **v5 (FP4-9)**: `federation_notes`(계정이 쓴 노트, 키 `public_id`, 게시 문서와 같은 번호 공간, 설계 §5.4·§7.1)와 인덱스 `idx_federation_notes_account`. 삭제한 노트는 행을 두고 `deleted_at`만 채운다(객체 경로 410). 인용 열(`quote_of_iri`, `quote_state`, `quote_policy`)은 FP4-9Q에서 `ALTER TABLE ... ADD COLUMN`으로 더한다. 테이블 추가만 하며, 이관은 기동 때 스스로 끝난다.
  - **v6 (FP4-9Q)**: `federation_notes`에 인용 열 `quote_of_iri`, `quote_author_iri`, `quote_state`(`pending`, `approved`, `refused`, `revoked` 또는 NULL), `quote_authorization_iri`, `quote_policy`(기본값 `public`)를 `ALTER TABLE ... ADD COLUMN`으로 더한다(열이 없을 때만, 재구성 없음). v5의 행은 인용이 없고 정책은 `public`이다. 새 테이블 `federation_quote_authorizations`(자기 객체에 대한 원격 인용 요청과 그 결과, 키 `id`, 유일 `(object_public_id, quoting_object_iri)`, 객체 소유 계정 `account_id`, 요청 활동 ID `request_iri`)와 인덱스 `idx_federation_quote_authorizations_account`. 설계 §5.4 규칙 5·6, §6.6 규칙 5, §7.1. 이관은 기동 때 스스로 끝나며, 모르는 테이블과 행은 그대로 둔다. 테스트: `tests/test_federation_quotes.py`.
  - **v7 (CT-0)**: 열 `linked_theme_id`를 값과 함께 `linked_kb_id`로 바꾼다(`_migrate_v7_linked_kb_id`, `ALTER TABLE ... RENAME COLUMN`). 다른 단계가 새 이름을 쓰므로 이 단계를 맨 먼저 실행한다. 멱등이다. 테스트: `tests/test_schema_v27.py`.
  - **v8 (2026-11-18)**: `federation_account_settings`를 지운다(`_migrate_v8_drop_account_settings`). 받은 게시물 보존 기간은 서버 관리자의 고유 권한이므로 계정 값이 없고, 보존 실행은 모든 계정에 서버 값을 쓴다. 지운 계정 값의 개수를 경고 로그로 남긴다. 멱등이다. 테스트: `tests/test_client_db.py`.
  - **v9 (PN1, 2026-11-22)**: 알림과 웹 푸시 테이블 `notifications`(부분 유일 인덱스 `idx_notifications_group`: 읽지 않은 행의 `(account_id, kind, group_key)`), `push_subscriptions`(유일 `endpoint`), `push_queue`(키 `(notification_id, subscription_id)`), `notification_push_off`(키 `(account_id, kind)`), `notification_scan_seen`(키 `(scope, item_id)`)을 더한다(`_migrate_v9`). 테이블 추가만 하며, 이관은 기동 때 스스로 끝난다. 계정 퍼지가 앞의 네 테이블에서 그 계정 행을 지운다([NOTIFICATIONS.md](NOTIFICATIONS.md) §3). 테스트: `tests/test_notifications.py`.
  - **v10 (E6, 2026-11-26)**: 자기 객체의 `replies` 컬렉션이 답글 대상으로 읽는 인덱스 두 개: `idx_federation_timeline_reply`(`federation_timeline_items.in_reply_to_iri`), `idx_federation_notes_reply`(`federation_notes.in_reply_to_iri`). 테이블은 바뀌지 않는다([FEDERATION.md](FEDERATION.md) §4.5).
  - **v11 (E7a, 2026-11-26)**: 의견 테이블 `federation_opinion_fetches`(객체 하나에 가져오기 한 행, 사이드카의 대기열과 페이지의 새로 고침 상태)와 `federation_opinions`(키 `(object_iri, opinion_iri)`, 계정이 아니라 서버의 행), 인덱스 `idx_federation_opinions_parent`. 테이블 추가만 한다(`_migrate_v11`, `federation_opinions.ensure_schema`). [FEDERATION.md](FEDERATION.md) §4.7.
  - **v12 (E7e, 2026-11-26)**: `federation_opinions`에 열 `attachments_json`(기본값 `'[]'`)을 더한다(`_migrate_v12`, `federation_opinions.add_attachments_column`, 멱등). 의견 하나의 서식과 첨부를 보이는 프레임이 읽는다. 있던 행은 빈 목록을 가진다. [FEDERATION.md](FEDERATION.md) §4.7.
  - **v13 (E10, 2026-11-26)**: 팔로우 뒤 최근 글 채우기의 테이블 `federation_fills`(계정과 액터마다 한 행, 사이드카의 대기열)와 인덱스 두 개, `federation_timeline_items`의 열 `filled`(기본값 0)를 더한다(`_migrate_v13`, `federation_fills.ensure_schema`, `add_filled_column`, 멱등). [FEDERATION.md](FEDERATION.md) §17.1.
  - **v21 (FNU4, 2026-12-13)**: 번역 테이블 두 개를 더한다(`_migrate_v21`, `src/claire/store/translations.py::ensure_schema`, 멱등, 테이블 추가만 한다). `translation_usage`(계정이 UTC 하루에 서비스로 보낸 요청 수와 글자 수, 키 `(day, account_id, provider)`, 90일 뒤 삭제), `translation_account_settings`(계정의 자동 번역 `off`·`unlisted`·`not_first`, 키 `account_id`). 계정 퍼지는 그 계정의 사용 기록과 설정을 지운다. 이 버전에 있던 `translation_cache`는 더 만들지 않는다(v23이 대체). [FEDERATION.md](FEDERATION.md) §40. 테스트: `tests/test_translation.py`.
  - **v22 (FNU5, 2026-12-13)**: Mastodon 호환 클라이언트 API의 테이블 두 개를 더한다(`_migrate_v22`, `src/claire/store/mastodon_api.py::ensure_schema`, 멱등, 테이블 추가만 한다). `mastodon_api_actors`(그 API가 계정 `id`로 쓰는 번호, 그 번호를 받은 이 서버 계정, 액터 주소의 짝. 액터의 내용은 담지 않는다. 번호는 받은 계정에만 유효하고 다시 쓰지 않는다. 계정 열이 없는 첫 형태는 FNU5 작업일의 개발 DB에만 있었고, 이 단계가 지운다. 다른 열을 가진 같은 이름의 테이블은 `mastodon_api_actors_retired_v22`로 이름을 바꿔 남긴다), `mastodon_api_markers`(클라이언트 애플리케이션이 저장한 타임라인 읽은 위치, 키 `(account_id, timeline)`). 계정 퍼지는 그 계정의 번호와 읽은 위치를, 서버 퍼지는 그 서버 액터의 번호를 지운다. [FEDERATION.md](FEDERATION.md) §41. 테스트: `tests/test_mastodon_api.py`.
  - **v23 (FNU4)**: 저장 번역 테이블 `stored_translations`를 더하고 v21의 `translation_cache`를 지운다(`_migrate_v23`, `src/claire/store/translations.py::ensure_stored_schema`, 멱등). 키는 `(object_iri, part, target_language)`이고, 원문 텍스트들의 해시 `source_hash`, 원문 언어, 서비스, 번역문 `texts_json`을 가진다. 원문과 계정은 담지 않는다. 기한이 없으며, 객체가 이 서버에서 사라질 때 함께 지운다([FEDERATION.md](FEDERATION.md) §40.5의 4). `translation_cache`는 발행되지 않은 개발 판에만 있었고 객체 주소가 없는 답이라 옮길 수 없으므로 지운다(독자는 새 번역을 받는다). 테스트: `tests/test_translation.py`.
  - **v24**: 원격 액터 프로필 캐시 테이블 `federation_remote_actors`를 더한다(`src/claire/store/client_db.py::_migrate_v24`, `src/claire/store/federation_actors.py::ensure_schema`, 멱등).
  - **v25 (FNU6, 2026-12-16)**: 신디케이션 비공개 수신 범위(`followers`, `direct`, `kb`)와 FEP-22cd 번역 스키마를 더한다(`src/claire/store/client_db.py::_migrate_v25`, 멱등). `federation_notes`에 `visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public','followers','direct','kb'))`, `target_kb_id INTEGER`, `target_kb_iri TEXT`, `direct_recipients_json TEXT NOT NULL DEFAULT '[]'`를 추가하고, `federation_timeline_items`에 `visibility`, `target_kb_iri`, `direct_recipients_json`과 인덱스 `idx_federation_timeline_visibility (account_id, visibility, id DESC)`·`idx_federation_timeline_kb (account_id, target_kb_iri, id DESC)`를 추가한다. 번역은 `stored_translations.source_updated_at REAL`을 추가하고, 계정 격리 수동 번역 테이블 `private_translations (account_id, object_iri, part, target_language, source_hash, source_language, provider, texts_json, characters, created_at, last_used_at, PRIMARY KEY (account_id, object_iri, part, target_language))`와 수신 원격 번역 테이블 `remote_object_translations (scope_key, object_iri, target_language, origin CHECK (origin IN ('fep22cd','langmap')), source_updated, translator_iri, name, summary, content_html, poll_options_json, attachment_names_json, updated_at, PRIMARY KEY (scope_key, object_iri, target_language))`를 만든다. 계정 퍼지(`src/claire/store/client_db.py::purge_account`)와 서버 퍼지(`src/claire/federation/server_purge.py`)가 비공개·범위별 번역 행을 함께 지운다. 테스트: `tests/test_client_db.py`, `tests/test_syndication_audience_leaks.py`, `tests/test_fep22cd_translations.py`.
  - **v26 (FNU7, 2026-12-17)**: `unlisted` 공개 범위, 고정 노트, 해시링크 게이트웨이 예비 목록, 원격 액터 게이트웨이 캐시를 더한다(`src/claire/store/client_db.py::_migrate_v26`, 멱등; 새 DB 테이블 정의도 일치). `federation_notes`를 재구성해 `visibility` `CHECK`를 `('public','unlisted','followers','direct','kb')`로 넓히고 `pinned_at REAL` 열과 인덱스 `idx_federation_notes_pinned`(`src/claire/store/client_db.py::_ensure_note_indexes`, `src/claire/store/federation_notes.py::set_note_pinned`, `src/claire/store/federation_notes.py::list_pinned_notes`)를 추가한다. `federation_timeline_items`도 재구성해 `visibility` `CHECK`에 `'unlisted'`를 포함하고 `src/claire/store/client_db.py::_ensure_timeline_indexes`로 인덱스를 유지한다. 또한 `federation_media_cache.fallback_gateways_json TEXT NOT NULL DEFAULT '[]'`(`src/claire/store/federation_media.py::MediaEntry`)과 `federation_remote_actors.gateways_json TEXT NOT NULL DEFAULT '[]'`(`src/claire/store/federation_actors.py::RemoteActor`)를 추가한다. 테스트: `tests/test_client_db.py`, `tests/test_schema_v94_fnu7.py`.
- **[코드]** 파일을 건너는 트랜잭션은 없다. 계정 퍼지는 `client.db`의 그 계정 행을 따로 지우고 커밋한다(`purge_account_of_claire_db`).
- **[코드]** 저장된 값이 `CLIENT_SCHEMA_VERSION`보다 크면 `RuntimeError`(다운그레이드 거부). `claire migrate`와 서비스 기동이 파일을 만들거나 맞춘다. `cb-manuscript backup`은 `claire.db`·`auth.db`처럼 스냅샷으로 복사한다.

### 별도 저장소: `data/auth/auth.db`

- **[코드]** 계정 비밀과 제어 평면은 지식 DB와 분리된 `data/auth/auth.db`에 있다(`src/claire/store/auth_db.py`). 자체 `meta.schema_version`을 쓰며 현재 값은 `src/claire/store/auth_db.py::AUTH_DB_SCHEMA_VERSION` (`12`)이다. 이 번호는 위 지식 DB version과 무관하다("v14 불변 규칙"의 보조 저장소 규칙).
  - **v1 (P1/P3)**: 계정 자격증명(`auth_secrets`), 초대(`invitations`, `invitation_redemptions`), 사용량(`account_usage`), 로그인 스로틀(`login_throttle`), 단기 OIDC 상태(`oidc_states`).
  - **v2 (P4)**: `account_usage`에 UTC 일 적재 집행용 `daily_day`·`daily_ingests` 열 추가(설계 §10.3, §13.3).
  - **v3 (P5)**: `oidc_states`에 계정 연결용 `account_id` 열 추가, 외부 IdP 계정 연결 테이블 `account_identities` 연동(설계 §12, §13.3).
  - **v4 (유저 단위 기능)**: 계정별 텔레그램 봇 `account_telegram_bots`와 계정 백업 주기 `account_backup_policies` 테이블 추가.
  - **v5 (Fedify 사이드카 FP1-2)**: 연합 액터 키 테이블 `actor_keys` 추가. 기본 키는 `(account_id, alg)`이고 `account_id` 0은 서버 액터다. `alg`는 `rsa2048`·`ed25519`만 받는다. 개인 키는 `SecretService`가 AAD `actor_key|{account_id}|{alg}`로 암호화한다(`src/claire/store/actor_keys.py`, [FEDERATION.md](FEDERATION.md) §6, `tests/test_actor_keys.py`). 설계 문서는 이 변경을 "auth.db version 4"라고 적었지만, 설계 작성 뒤에 v4가 먼저 쓰여서 코드에서는 v5다.
  - **v6 (key decryption audit, 2026-11-19)**: adds the table `provider_key_decryptions` (primary key `account_id, provider, fingerprint, process, purpose, minute`; `count`, `first_at`, `last_at`) and the index on `last_at`. `CREATE TABLE IF NOT EXISTS` makes it in an older file; no data changes. See [ACCOUNTS.md](ACCOUNTS.md) §5.8.
  - **v7 (PWA notifications PN1, 2026-11-22)**: adds the table `server_key_pairs` (primary key `name`; `public_key`, `private_ciphertext`, `private_nonce`, `key_version`, `created_at`): key pairs of the server that are not actor keys. The row `webpush_vapid` is the VAPID pair of Web Push; `SecretService` encrypts the private key with the additional data `server_key|webpush_vapid`, and the first use makes the row (`store/notifications.py`, [NOTIFICATIONS.md](NOTIFICATIONS.md) §3). `CREATE TABLE IF NOT EXISTS` makes it in an older file; no data changes.
  - **v8 (external IdP completion, 2026-11-28)**: adds the column `account_identities.created_account` (1: the IdP signup that created the account made this link) and the tables `idp_client_secrets` (client secret of an IdP entry, encrypted), `idp_sessions` (IdP session record of a browser session: `session_nonce`, `sid`, ID token), `idp_account_grants` (refresh token of an account created through an IdP, encrypted), and `idp_logout_jti` (replay check of logout tokens). `_migrate_v8_identity_created_account` adds the column and, only in that upgrade, sets the flag on the earliest link of each account that has a `completed` redemption with method `oidc` or `oidc:<entry id>`. The other tables come from `CREATE TABLE IF NOT EXISTS`. The table `idp_pending_signups` (`key`, encrypted payload, `expires_at`; an addition at implementation, not in the design) keeps the tokens of an IdP sign-in (ID token, session ID, and the grant for the status check) for the 10 minutes between the callback and the submit of the signup form, because they are too large for the signup cookie. `idp_account_grants` also holds the state of the status check (`last_check_at`, `last_check_result`, `suspended_by_idp_at`). The `meta` key `idp_grant_upgrade_done` marks that the one-time start step of XA17 ran (it ends the browser sessions of accounts that an IdP signup created and that have no grant); the step needs no operator action. `connect_auth_db` prunes the expired rows of `idp_sessions`, `idp_logout_jti`, and `idp_pending_signups`. See [ACCOUNTS.md](ACCOUNTS.md) §8 and [EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md](../design/EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md) Section 12.1.
  - **v9 (isolated account emails, 2026-11-30)**: `src/claire/store/auth_db.py::_migrate_v9_account_emails` creates `account_emails (account_id INTEGER PRIMARY KEY, email TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'self_update', rauthy_synced INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL)` idempotently inside `src/claire/store/auth_db.py::init_auth_db`. Exports `src/claire/store/auth_db.py::AccountEmailRecord`, `src/claire/store/auth_db.py::EmailValidationError`, `src/claire/store/auth_db.py::normalize_and_validate_email`, `src/claire/store/auth_db.py::get_account_email`, `src/claire/store/auth_db.py::list_account_emails`, `src/claire/store/auth_db.py::set_account_email`, and `src/claire/store/auth_db.py::delete_account_email`. Account purge helpers delete `account_emails` rows alongside sign-in credentials. `account_emails.rauthy_synced` remains in the schema as an inert `0` column after Rauthy retirement (`BO1`, `BO6`). See [`ACCOUNTS.md`](ACCOUNTS.md) §8.
  - **v10 (retired Rauthy admin gates table & retirement convergence, 2026-12-01)**: `src/claire/store/auth_db.py::_migrate_v10_rauthy_admin_gates` creates `rauthy_admin_gates` idempotently so existing databases retain the table non-destructively (`PRINCIPLES.md` A3). Rauthy runtime gates are retired (`BO1`): during `claire migrate`, `src/claire/store/auth_db.py::retire_rauthy_auth_state` removes any `"rauthy"` entry from `idp_providers.json`, deletes `provider_id = 'rauthy'` rows from `account_identities`, `idp_client_secrets`, `idp_sessions`, and `idp_account_grants`, marks open `rauthy_admin_gates` rows revoked (`handoff_hash = NULL`, `gate_hash = NULL`), resets `account_emails.rauthy_synced = 0`, and issues a 24-character recovery password (`admin_audit` action `migration.rauthy_retire.recovery_password`) for any active account lacking both a local password and a non-Rauthy OIDC identity (`BO8`).
  - **v11 (FNU3a portable identity)**: `src/claire/store/auth_db.py::_migrate_v11_portable_actor_keys` builds `actor_keys` again so that its `alg` check accepts `portable_ed25519`. Each row stays.
  - **v12 (session nonce digests, security review AUTH-4, 2026-12-14)**: `src/claire/store/auth_db.py::_migrate_v12_session_nonce_digests` replaces each `session_nonce` of `idp_sessions` and `rauthy_admin_gates` that has no `sha256:` prefix with `src/claire/store/auth_db.py::session_nonce_digest` of its value (the same function as `src/claire/store/db.py::hash_session_token`). Before claire.db v89 the nonce of a browser session was its token, so these rows held live tokens; after both steps each IdP session still finds its browser session. It runs at each start, changes only rows without the prefix, and needs no operator action. A database error rolls back the step, writes a warning, and the start continues; the next start tries again.
- **[코드]** 저장된 값이 `AUTH_DB_SCHEMA_VERSION`보다 크면 다운그레이드로 보고 `RuntimeError`, 1보다 작거나 정수가 아니면 `RuntimeError`다. lineage 표식은 없다.
- **[코드]** `claire migrate`가 지식 DB보다 먼저 auth.db를 만들거나 맞추고, 서비스 기동도 같은 일을 한다.
- **[코드]** 예전 연합 스위치 `server_settings.federation`(Fedify 사이드카 FP1-3)은 기존 `server_settings` 테이블의 키 하나라서 claire.db 버전을 올리지 않았다. 2026-11-22에 스위치를 없앴다(연합은 끌 수 없는 고유 기능). 스키마는 바뀌지 않았고, 남아 있는 `federation` 행은 읽지 않는다([FEDERATION.md](FEDERATION.md) §7.1).

## 운영 경계

스키마 전환은 서비스 기동 전에 명시적인 migration 경로에서 수행한다. health, liveness와 진단 조회는 읽기 전용 연결을 사용하며 DB, registry 또는 schema 객체를 생성·수정하지 않는다. 이전 version은 migration 전까지 비정상 또는 비호환 상태로 보고한다.

- **[code]** Exception: `connect_telemetry` runs `CREATE ... IF NOT EXISTS` and an `ALTER TABLE` on each connection, also when the Support Bundle only reads telemetry. See [`TELEMETRY.md`](TELEMETRY.md) §2.

마이그레이션은 다음 규칙을 따른다.

1. source version, lineage와 필수 객체 서명을 쓰기 전에 확인한다.
2. 삭제 또는 의미 변경이 필요한 데이터는 검증 가능한 형식으로 먼저 보존한다.
3. 마이그레이션 중간 실패가 부분 schema를 남기지 않도록 명시적 transaction을 사용한다.
4. version과 lineage는 목표 schema 적용과 검증이 끝난 뒤 기록한다.
5. 적용 후 version, lineage, 객체 서명과 데이터 무결성을 다시 검사한다.
6. 알 수 없는 source는 원본을 변경하지 않고 fail-closed한다.

## 이후 스키마 변경 규칙

1. **[결정]** 새 테이블·열은 기능 설계(모델 정의)에서 필요성과 소유 기능을 먼저 정하고, 문서·멱등 마이그레이션·이전 version 데이터 보존 테스트를 함께 제출한다. 무분별한 확장을 막기 위해서다.
2. **[결정]** 더 이상 쓰이지 않는 스키마 영역은 순차 소각한다. 소각도 새 version으로 하며, 삭제할 데이터가 있으면 운영 경계 2번대로 먼저 보존한다. 예: v14 `users` 테이블은 v15부터 쓰지 않는다(소각 후보).
3. 같은 version의 의미를 바꾸지 않는다. 이미 배포된 잘못된 version은 폐기하고 새 번호를 사용한다.
4. 새 version은 같은 커밋에서 위 version 표, 앞 version 절의 버전 상수 줄, 새 version 절을 함께 고친다. 다른 문서는 현재 번호를 적지 않고 이 표를 가리킨다. 공개 저장소(`origin`)에 올라간 version에 객체를 더하는 것도 3번의 의미 변경이다.

The retired v12 recovery is described above. Other stores have their own versions and do not share this version number: the telemetry database (no version marker now, see [`TELEMETRY.md`](TELEMETRY.md) §2), the Support Bundle archive (format 3) and sidecar registry (format 1), and the `cb-manuscript` backup archive (`BACKUP_FORMAT_VERSION` 1 in `ops/cb_manuscript.py`).

## v25 (서버 설정 테이블 이름, 용어 "서버")

확인 기준: 용어 정리 (2026-11-16). Claire 설치 하나를 Mastodon 문서처럼 "서버"라고 부른다("인스턴스"를 쓰지 않는다).

- **[코드] 버전 상수**: v25 도입 당시 `SCHEMA_VERSION`은 25였다(현재 값은 아래 "v26" 절).
- **[코드] 이관**(`_migrate_v25_server_settings`, 멱등): `instance_settings` 테이블을 행과 함께 `server_settings`로 이름만 바꾼다. 이 단계는 v15 단계보다 먼저 실행한다. v15 단계가 `server_settings`를 만들고 `id_salt`를 읽기 때문이다. 순서가 바뀌면 빈 테이블과 새 `id_salt`가 생겨 공개 ID가 바뀐다.
- **[코드] 안전 규칙**: 두 테이블이 함께 있으면(예상하지 않는 상태) `server_settings`에 없는 행만 복사한다. 옛 테이블의 모든 행이 같은 값으로 `server_settings`에 있을 때만 옛 테이블을 지운다. 아니면 옛 테이블을 `instance_settings_retired_v25`로 이름만 바꾸어 남기고 경고 로그를 쓴다. 기동은 멈추지 않고 행도 잃지 않는다. 운영자가 할 일은 없다.
- **[테스트]** `tests/test_schema_v25.py`.

## v26 (계정 엔티티 언어)

확인 기준: 엔티티 언어 구현 (2026-11-16).

- **[코드] 버전 상수**: v26 도입 당시 `SCHEMA_VERSION`은 26이었다(현재 값은 아래 "v27" 절).
- **[코드] 추가 객체**(`_migrate_v26_account_entity_language`, `_ensure_column`으로 멱등. NULL 허용 열 하나만 더한다, A3):
  - 열 `accounts.entity_language`: `TEXT`. NULL은 "설정 안 함"이며 응답은 저장된 대표 레이블을 그대로 싣는다. 기존 계정과 새 계정의 값은 NULL이다. 인터페이스 언어(`accounts.locale`)와 관계가 없다.
- **[코드] 데이터 이관**: 없다. `entities.name`과 `entities.aliases`는 바뀌지 않는다.
- **[코드] 저장소 함수**: `AccountStore.update_entity_language`. `None`과 `""`는 NULL을 쓰고, `en`·`ko`·`ja`·`zh`(`src/claire/ontology/label_language.py`의 `ENTITY_LANGUAGES`)가 아닌 값은 쓰기 전에 `ValueError("invalid_entity_language")`를 낸다. 열에 CHECK를 두지 않아 언어를 더할 때 이관이 필요 없다.
- **[테스트]** `tests/test_entity_language.py`.

## v27 (지식 베이스 이름, CT-0)

확인 기준: 공유 지식 베이스 설계 단위 CT-0 (2026-11-17). 설계: [`SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md`](../design/SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md) §5.1, §12.1. 이름만 바꾸고 동작은 바꾸지 않는다.

- **[코드] 버전 상수**: v27 도입 당시 `SCHEMA_VERSION`은 27이었다(현재 값은 아래 "v28" 절).
- **[코드] 이관**(`_migrate_v27_kb_names`, 멱등, 한 트랜잭션): 테이블 `themes` → `knowledge_bases`, 열 `is_default` → `is_personal`, 모든 테이블의 열 `theme_id` → `kb_id`, `syndication_dispatches.target_theme_id` → `target_kb_id`. `ALTER TABLE ... RENAME`이라 행과 다른 테이블의 외래키가 그대로 따라간다. 이름에 `theme`이 있는 인덱스는 지우고, `SCHEMA`와 뒤 단계가 새 이름(`idx_knowledge_bases_*`, `idx_<table>_kb_*`, `idx_knowledge_bases_account_personal`)으로 다시 만든다.
- **[코드] 순서**: `init_db`는 저장된 버전이 27보다 작을 때만 이 단계를 `SCHEMA`보다 먼저 실행한다. 순서가 바뀌면 `SCHEMA`가 옛 `themes` 옆에 빈 `knowledge_bases`를 만든다. 버전 28은 컬렉션용 새 `themes` 테이블을 가지므로, 27 이상에서는 이 단계를 실행하지 않는다.
- **[코드] 파일 재작성**: 같은 단계가 `claire.db` 옆의 작업 상태 파일(`active_ingest.json`, `active_jobs/*.json`)의 키 `theme_id`를 한 번 `kb_id`로 바꾼다. 읽을 수 없는 파일은 그대로 두고 경고 로그를 쓴다.
- **[코드] `data/themes.json` 퇴역**: 쓰기 가능한 첫 적재(`KnowledgeBaseManager.reload`)가 파일에만 있는 항목을 예전처럼 DB에 넣고(`account_id`가 없으면 관리자), 파일을 `themes.json.retired`로 바꾼다. 그 뒤 어떤 코드도 이 파일을 읽거나 쓰지 않는다. 읽을 수 없는 파일은 그대로 두고 기동은 계속한다.
- **[코드] 다른 형식**: 계정 백업 형식 2(스냅샷도 새 이름. 형식 1은 복원 때 꺼낸 사본에 같은 이름 바꾸기를 한다, `_upgrade_v1_snapshots`), 그래프 번들 형식 3(manifest 키 `kb_id`. 1과 2는 `theme_id`로 읽는다), 번들 sidecar 형식 2(형식 1의 `theme_id`도 읽는다). `client.db` v7은 위 절.
- **[코드] 코드 이름**: `store/knowledge_base.py`, `KnowledgeBaseManager`, `KnowledgeBaseInfo`, `KnowledgeBaseNotFound`, `get_kb_manager`, 메서드 `get_kb`·`list_kbs`·`define_kb`·`update_kb`·`delete_kb`·`reset_kb`·`personal_kb_for` 등. 응답 JSON의 키도 `kb_id`·`is_personal`이다. 내부 설정 `CLAIRE_THEME_ID`는 `CLAIRE_KB_ID`다.
- **[테스트]** `tests/test_schema_v27.py`.

## v28 (공유 지식 베이스와 테마, CT-1)

확인 기준: 공유 지식 베이스 설계 단위 CT-1의 스키마 부분 (2026-11-17). 설계: [`SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md`](../design/SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md) §5.4, §11.2, §11.4.

- **[코드] 버전 상수**: v28 도입 당시 `SCHEMA_VERSION`은 28이었다(현재 값은 아래 "v29 to v31" 절).
- **[코드] 스키마 단계**(`_migrate_v28_shared_kb_schema`, 멱등, 기동마다 실행): `knowledge_bases`에 `created_by_account_id`, `join_policy`(기본 `approval`), `state`(기본 `active`), `archived_at`, `knowledge_type`(CHECK `real`·`fictional`, 개인 지식 베이스는 NULL), `seed_entities`(기본 `[]`), `forked_from_kb_id`, `forked_at`을 더한다. 협업 테이블(`kb_memberships`, `kb_contributions`, `kb_contribution_revisions`, `kb_submissions`, `kb_submission_items`, `kb_auto_rules`, `kb_auto_rule_themes`, `kb_contribution_blocks`, `kb_mutual_collaborations`, `kb_moderation_log`, `account_reputation`)과 테마 테이블(`themes`(컬렉션), `theme_knowledge_bases`, `kb_signatures`, `kb_document_matches`)을 만든다.
- **[코드] 퇴역 테이블**: 읽는 코드가 없는 v14 테이블 `theme_members`와 `users`는 행이 없으면 지우고, 행이 있으면 `<name>_retired_v28`로 이름만 바꾸고 경고 로그를 쓴다. 기동은 멈추지 않는다.
- **[코드] 저장소 경계**: `store/kb_collab.py`만 협업 테이블을, `store/themes.py`만 테마 테이블을 읽고 쓴다. `kb_collab.kind_violations`는 개인·공유 두 종류에 맞지 않는 `knowledge_bases` 행을 찾는다.
- **[코드] 번호(§5.4)**: `ids.insert_with_timestamp_id`의 `is_taken`으로, 테마 번호는 지식 베이스 번호를, 지식 베이스 번호는 테마 번호를 피해 다음 `seq`로 넘어간다.
- **[코드] 변환**(`_migrate_v28_convert_knowledge_bases`, 설계 §12.2, 기동마다 옛 모양으로 남은 행에 실행): 개인이 아니고 소유자가 있는 지식 베이스마다 savepoint 하나로 공유 지식 베이스로 바꾼다. `created_by_account_id = 옛 소유자`, `account_id = NULL`, `is_public = 1`, `join_policy = 'approval'`, `state = 'active'`, `knowledge_type = 'real'`. **비공개였던 추가 테마도 공개가 된다(CT5·CT6).** 옛 소유자의 계정 상태가 `active`·`suspended`이거나 첫 설정 전 관리자(`setup_required`)이면 `moderator` 멤버십을 넣고, 아니면 넣지 않는다(관리자가 중재). 문서마다 기여 한 건(`origin 'migration'`, 크레딧은 옛 소유자, 루트 없음, `hidden=1`이면 `hidden` 아니면 `visible`, `approved_at` = 이관 시각). 그 문서들의 `watch_enabled = 0`, `refresh_queue`·`expand_queue`의 그 지식 베이스 행 삭제(CT10). 이미 있는 멤버십·기여는 다시 넣지 않는다.
- **[코드] 실패한 변환**: savepoint가 실패한 행은 그대로 남고 경고 로그를 쓴다. 그 행은 두 종류(§11.2 표)에 맞지 않으므로 `KnowledgeBaseManager`가 서비스하지 않는다(모든 라우트 404, `unavailable_kbs()`가 사유와 함께 돌려준다). 다음 기동이 다시 시도한다. 기동은 멈추지 않는다.
- **[코드] Credential scopes (CT-2, design Sections 6.6 and 11.3)**: `_migrate_v28_credential_scopes` runs at each start and is idempotent. It deletes the rows of `auth_sessions` with the scope `collaborator` and drops the column `knowledge_bases.is_collaborator_accessible`. The valid scopes are `owner`, `write`, and `readonly` (`store.accounts.SESSION_SCOPES`, `store.token_store.TOKEN_SCOPES`). `auth.db` has no scope column, so its version does not change. `data/auth/api_tokens.json`: `TokenStore.load` changes each token with the scope `collaborator` to `readonly`, adds `scope_notice: "collaborator_to_readonly"`, and writes the file; `GET /tokens` gives these tokens once in `scope_notices` (`take_scope_notices`). `CLAIRE_COLLABORATOR_TOKEN` is not read.
- **[코드] Owner step of version 15 and shared knowledge bases**: `_migrate_v15_accounts` gives the admin as the owner only to rows without an owner and without a knowledge type. A shared knowledge base has no owner by design; without this condition each start would give it to the admin, and the conversion of version 28 would replace its founder and its knowledge type (`tests/test_shared_kb.py`).
- **[코드] Contribution merge jobs (CT-4)**: no new table. A merge job is a row of `jobs` with `source_type = 'contribution_merge'`, the payload `{"contribution": <public ID>, "revision": <id of kb_contribution_revisions>?}`, and the states `pending`, `running`, `done`, `error`. `purge_document_cascade` sets the contribution of a purged copy to `removed`. Details: [`THEMES.md`](THEMES.md) §4.8.
- **[코드]** 공유 KB 감독 화면(`/moderation/oversight`, 옛 `/admin/kb`는 308 호환 리디렉트)이 활성 중재자 부재·재임베딩 필요·병합 실패 경고를 표시한다(`console_admin.js` `#admin-kb-host`).
- **[테스트]** `tests/test_schema_v28.py`, `tests/test_shared_kb.py`.

## v29 to v31 (federation of shared knowledge, units KF1 to KF3)

- **[코드] 버전 상수**: v31 도입 당시 `SCHEMA_VERSION`은 31이었다(현재 값은 아래 "v32" 절).
- **[코드]** The steps `_migrate_v29_knowledge_federation`, `_migrate_v30_remote_knowledge_bases`, `_migrate_v31_contribution_remote_columns`, and `_migrate_v31_knowledge_base_actors` run at each start and are idempotent. They make the tables `kf_*` and `theme_remote_knowledge_bases` when they are not there, and v31 adds the columns of a remote source to `kb_contributions`. From v76 the step v29 does not make `kf_known_servers`: the step v76 makes `federation_known_servers` (see "v76" below). They change no row. A table with one of these names and another form becomes `<name>_retired_v<version>`; the start continues. The tables and columns are in [`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Sections 10.2, 11.3, and 12.3.
- **[테스트]** `tests/test_knowledge_federation_stores.py`, `tests/test_knowledge_federation_remote.py`, `tests/test_knowledge_federation_kf3.py`.

## v32 (federation of shared knowledge, unit KF4)

- **[코드] 버전 상수**: v32 도입 당시 `SCHEMA_VERSION`은 32였다(현재 값은 아래 "v33" 절).
- **[코드]** The step `_migrate_v32_offers_and_grants` runs at each start and is idempotent. It makes the tables `kf_outbound_offers`, `kf_inbound_offers` (module `federation.knowledge.offers`), `kf_grants`, and `kf_received_grants` (module `federation.knowledge.grants`) with their indexes when they are not there. It changes no row. A table with one of these names and another form becomes `<name>_retired_v32` with its rows; the start continues. The tables are in [`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Section 13.3.
- **[테스트]** `tests/test_knowledge_federation_kf4.py` (`test_migration_v32_makes_the_tables_and_keeps_a_table_of_another_form`), `tests/test_knowledge_federation_stores.py`.

## v33 (federation of shared knowledge, limits of the security review)

- **[코드] 버전 상수**: v33 도입 당시 `SCHEMA_VERSION`은 33이었다(현재 값은 아래 "v34" 절).
- **[코드]** The step `_migrate_v33_knowledge_federation_limits` runs at each start, after the steps v29 to v32, and is idempotent. The start continues for each state of the data.
  - `kf_inbox_journal` gets the columns `quota_domain` (the registrable domain of the signer) and `payload_bytes`, and the index `idx_kf_inbox_journal_quota` (`journal.ensure_quota_columns`). An old row has NULL and does not count in the quota of 24 hours.
  - `kf_outbox`: the new table `kf_outbox_activities` (`activity_iri`, `payload`) keeps the activity JSON one time for each activity. A `kf_outbox` of version 31 to 32 has the column `payload` (one copy for each recipient): the step copies each activity one time to `kf_outbox_activities`, then drops the column (`outbox.move_payloads`). No activity is lost.
  - `kb_contributions.remote_updated_at` (the time of the version of the origin that a copy has) is in `kb_collab.REMOTE_COLUMNS`; the step v31 and this step add it when it is not there. An old copy has NULL: its next revision is applied.
  - The tables and the columns are in [`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Section 14.
- **[테스트]** `tests/test_knowledge_federation_security.py` (`test_the_outbox_keeps_one_copy_of_an_activity_for_its_recipients_and_the_migration_moves_old_copies`), `tests/test_knowledge_federation_stores.py`.

## v34 (federation of shared knowledge, unit KF5)

- **[코드] 버전 상수**: v34 도입 당시 `SCHEMA_VERSION`은 34였다(현재 값은 아래 "v35" 절).
- **[코드]** The step `_migrate_v34_automatic_offers` runs at each start, before the step v32, and is idempotent. It adds the column `automatic` (`INTEGER NOT NULL DEFAULT 0`) to a `kf_outbound_offers` of version 32 or 33 (`offers.ensure_automatic_column`), so that the step v32 finds each column that the code reads and keeps the table. An old row gets 0 (an offer of a submission). When the table is not there, the step v32 makes it with the column. No other row changes; the start continues for each state of the data. The table is in [`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Sections 13.3 and 15.3.
- **[테스트]** `tests/test_knowledge_federation_kf5.py` (`test_migration_v34_adds_the_column_and_keeps_the_rows_of_version_33`).

## v35 (link expansion terms and shadow records of the same-subject source merge)

- **[코드] 버전 상수**: v35 도입 당시 `SCHEMA_VERSION`은 35였다(현재 값은 아래 "v36" 절).
- **[코드]** The step `_migrate_v35_expansion_source_names` runs at each start and is idempotent. In `raw_inbox.source`, `onehop:<parent id>` becomes `expand:<parent id>`, and `telegram-expand` becomes `expand-proposal` (terms: [`GLOSSARY.md`](GLOSSARY.md)). No other row changes.
- **[코드]** The schema script makes the table `same_subject_shadow` and its index `idx_same_subject_shadow_kb`. Automatic expansion writes a row in the mode `same_subject_merge = "shadow"` ([`EXPANSION.md`](EXPANSION.md) §3.1).
- **[이력]** Commit `91e39495` (2026-11-18) made v35 without the verdict columns. Commit `c2b92bbb` (the same day) added them to this table and kept the number 35. The two commits are in the public repository (`origin`), so two forms of v35 are possible, against rule 3. Version 36 corrects this: the verdict columns belong to v36, and the step v36 gives each form of v35 the same form.
- **[코드]** `telemetry.db` (not versioned): `connect_telemetry` changes the call type `judge_research` to `judge_gate` at each connection (`_migrate_gate_call_type`).
- **[테스트]** `tests/test_schema_v35.py`.

## v36 (human verdict of the shadow records)

- **[코드] 버전 상수**: v36 도입 당시 `SCHEMA_VERSION`은 36이었다(현재 값은 아래 "v37" 절).
- **[코드]** The step `_migrate_v36_shadow_verdict_columns` runs at each start, after the step v35, and is idempotent (`_ensure_column`). It adds the columns `verdict` (`same`, `different`, or NULL), `verdict_note`, `verdict_at`, and `verdict_by` (the account of the verdict) to `same_subject_shadow` when they are not there. The rows of v35 stay and get NULL (not judged). No other row changes; the start continues for each state of the data. The schema script makes a new table with the columns. The WebUI (`PUT /api/admin/expansion/shadow/{record_id}/verdict`) writes the verdict ([`EXPANSION.md`](EXPANSION.md) §3.1).
- **[테스트]** `tests/test_schema_v36.py` (`test_a_v35_database_gets_the_verdict_columns_and_keeps_its_records`).

## v37 (sources of a personal knowledge base for other readers)

- **[코드] 버전 상수**: v37 도입 당시 `SCHEMA_VERSION`은 37이었다(현재 값은 아래 "v38" 절).
- **[코드]** The step `_migrate_v37_personal_source_public` runs at each start, after the step v36, and is idempotent (`_ensure_column`). It adds `accounts.personal_source_public` (`INTEGER NOT NULL DEFAULT 1`, 0 or 1). Each account of v36 and each new account gets 1: each reader sees the sources, as before v37. With 0 only the account sees them. No other row changes. The rule of the responses is in [`ACCOUNTS.md`](ACCOUNTS.md) ("출처 공개").
- **[테스트]** `tests/test_schema_v37.py`.

## v38 (entity pair review)

- **[코드] 버전 상수**: v38 도입 당시 `SCHEMA_VERSION`은 38이었다(현재 값은 아래 "v39" 절).
- **[코드]** The schema script makes `pair_review_items` (one row for each queued pair of a Jev shadow decision: knowledge base, document, decision index and time, candidate, reasons, snapshots of the two entities, outcome, Jev score and model, pre-label, rule version; unique on document, index, time, and candidate; deleted with its document and its knowledge base) and `pair_review_verdicts` (one verdict for each item and account: `same`, `different`, or `unsure`, note, blind flag, rule version; deleted with its item and, by the account data cleanup, with its account). The step `_migrate_v38_pair_review_backfill` runs at each start, after the step v37: once (mark `meta.pair_review_backfill_v38`) it makes items from the shadow records that exist in `documents.meta` (`snapshot_source='current'`). No other row changes. Rules: [GRAPH_BUNDLE_REVIEW.md](GRAPH_BUNDLE_REVIEW.md) §5.5.
- **[테스트]** `tests/test_schema_v38.py`.

## v39 (임베딩 공간 레지스트리 및 다중 공간 EOS 전환, AE6b)

확인 기준: Track B (`AE6a`–`AE6d`) 구현 (2026-11-21). 설계: [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](../design/AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) §7.3 (`AED7`, `AED10`, `AED11`).

- **[코드] 버전 상수**: `SCHEMA_VERSION = 39`.
- **[코드] 추가·변경 객체**(`_migrate_v39_embedding_spaces`, 멱등):
  - 테이블 `embedding_spaces(space_id PRIMARY KEY, provider, model, dim, prompt_format_version, normalized, eos_date, status)`. 초기 시드로 `google:gemini-embedding-001:3072:v1_param`(`eos_date='2028-05-14'`)과 `google:gemini-embedding-2:3072:v2_prompt`(`dim=3072`, `prompt_format_version='v2_prompt'`)를 등록한다.
  - 열 `knowledge_bases.active_space_id` (`TEXT`), `knowledge_bases.target_space_id` (`TEXT`).
  - 테이블 `embeddings`: `space_id TEXT NOT NULL DEFAULT ''` 열을 추가하고 기본 키를 `(owner_id, kb_id, space_id)`로 재구성하며 인덱스 `idx_embeddings_kb_space(kb_id, space_id)`를 생성한다.
- **[코드] 데이터 이관**: v38 이하 DB의 기존 `embeddings` 행은 `(knowledge_bases.embed_provider, embeddings.model, embeddings.dim)` 기준으로 표준 `space_id`를 계산해 재적재하며(레거시 `'claire'`·빈 모델 행은 `space_id=''`), `embed_model`이 설정된 KB의 `active_space_id`를 채운다.
- **[테스트]** `tests/test_schema_v39.py`, `tests/test_embedding_pin.py`.

## v40 (OAuth 2.1 인증·Device Grant 및 클라이언트 주도 추출 스테이징, AE2a/AE2b/AE4)

확인 기준: Track C (`AE2a`, `AE2b`, `AE3`) 및 Track D (`AE4`) 구현 (2026-11-21). 설계: [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](../design/AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) §5.1 (`AED4`), §6.3–§6.6 (`AED5`).

- **[코드] 버전 상수**: `SCHEMA_VERSION = 40`.
- **[코드] 추가·변경 객체**(`_migrate_v40_oauth_v21`, 멱등):
  - 열 `oauth_codes.granted_scope` (`TEXT DEFAULT 'readonly'`).
  - 열 `oauth_tokens.granted_scope`, `token_family_id`, `refresh_expires_at`, `rotated_at`, `revoked_at`, `last_used_at` 및 인덱스 `idx_oauth_tokens_family(token_family_id)`.
  - 테이블 `oauth_pending_requests(tx_id PRIMARY KEY, client_id, client_name, redirect_uri, code_challenge, code_challenge_method, scope, state, account_id, created_at, expires_at, consumed_at)`.
  - 테이블 `oauth_device_codes(device_code PRIMARY KEY, user_code UNIQUE, client_id, client_name, scope, status, account_id, interval, last_poll_at, created_at, expires_at)` 및 인덱스 `idx_oauth_device_codes_user(user_code)`.
- **[코드] 추가·변경 객체**(`_migrate_v40_client_staging`, 멱등):
  - 열 `accounts.extraction_mode` (`TEXT NOT NULL DEFAULT 'provider' CHECK (extraction_mode IN ('provider', 'client'))`). v45부터 이 단계는 이 열을 만들지 않고, v45 단계가 이 열을 제거한다.
  - 열 `documents.content_hash`, `documents.extraction_status` (`TEXT NOT NULL DEFAULT 'extracted' CHECK (extraction_status IN ('pending', 'extracted', 'failed'))`), `documents.claim_token`, `documents.lease_expires_at`, `documents.claimed_by_client_id`, `documents.raw_chars` 및 인덱스 `idx_documents_kb_extraction_status(kb_id, extraction_status)`.
- **[코드] 데이터 이관**: v39 이하의 기존 `oauth_codes`·`oauth_tokens` 행은 `granted_scope`가 비어 있을 때 `scope`로 백필하고, `token_family_id`가 없는 기존 토큰은 고유 패밀리 ID를 부여한다. 기존 `accounts.extraction_mode`가 비어 있거나 허용 값 밖인 행은 `'provider'`로, 기존 `documents.extraction_status`가 비어 있거나 허용 값 밖인 행은 `'extracted'`로 정규화한다.
- **[테스트]** `tests/test_schema_v40.py`, `tests/test_oauth_flow.py`, `tests/test_client_staging_ae4.py`.

## v41 (USERNAME 대소문자 보존·비구별 인덱스 및 7일 보호 이름 변경)

확인 기준: 계정 관리 개선 구현 (2026-11-21).

- **[코드] 버전 상수**: `SCHEMA_VERSION = 41`.
- **[코드] 추가·변경 객체**(`_migrate_v41_username_case_and_rename`, 멱등):
  - 트리거 `accounts_username_immutable` 제거 및 트리거 `accounts_username_not_null` 생성(`OLD.username IS NOT NULL AND NEW.username IS NULL`만 `ABORT`).
  - 유니크 인덱스 `idx_accounts_username_ci ON accounts(lower(username)) WHERE username IS NOT NULL` 생성.
  - 테이블 `username_tombstones`에 열 `reusable_after REAL` 추가 및 인덱스 `idx_username_tombstones_lower ON username_tombstones(lower(username))` 생성.
- **[테스트]** `tests/test_schema_v41.py`.

## v43 (permalink registry)

Design: [`PERMALINK_UNIFICATION_DESIGN.md`](../design/PERMALINK_UNIFICATION_DESIGN.md) Section 7. Current behavior: [`PERMALINKS.md`](PERMALINKS.md).

- **[code]** New table `permalinks` (`src/claire/store/permalinks.py`): `token` (primary key), `kind` (`document`, `note`, `entity`), `kb_id`, `account_id`, `target`, `identity`, `link_access`, `alias_of`, `gone_at`, `created_at`. Unique index on (`kind`, `target`) for rows without `alias_of`.
- **[code]** `_migrate_v43_permalinks` runs at each start and is idempotent. For each document with valid rows in `doc_shares`, the newest valid token becomes the address token with `link_access` 1, and the older valid tokens become alias rows. Each other document and each entity gets a new token with `link_access` 0. Then the step removes the table `doc_shares` (`DROP TABLE IF EXISTS`).
- **[code]** `doc_shares` is not in the schema now, and no code reads or writes it. The import of an old theme database file (`migrate_multi_db_to_single_db`) reads the `doc_shares` table of that file and puts its tokens into `permalinks` (`permalinks.adopt_share_tokens`).
- **[code]** A review of the 106 tables that the code declares (2026-11-23) found no other table without a read and a write in the code.

## v44 (an account has a USERNAME)

- **[decision]** An account without a USERNAME must not exist, except the administrator row before the setup. The production database had no such row on 2026-11-23 (read-only query).
- **[code]** `_migrate_v44_username_required` makes two triggers on `accounts`: `accounts_username_required_insert` (before insert) and `accounts_username_required_update` (before update). Each refuses a row whose `username` is NULL and whose `status` is not `setup_required`, with the error `username required`. The trigger `accounts_username_not_null` of v41 stops the removal of a USERNAME.
- **[code]** The step runs at each start, is idempotent, and does not read or change a row. A row that broke the rule before the step stays; an update of that row is refused until it has a USERNAME.

## v45 (the extraction mode of each ingest request)

Design: [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](../design/AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) decision `AED4-rev`. Current behavior: [`INGESTION.md`](INGESTION.md) §1 step 6.

- **[decision]** The agent plugin and the API are both usable; each ingest request selects its extraction mode. The account setting of v40 has no function.
- **[code]** `_migrate_v45_retire_account_extraction_mode` drops the column `accounts.extraction_mode` (`ALTER TABLE ... DROP COLUMN`; the stored values are not used again) and adds the column `raw_inbox.extraction_mode` (`TEXT`, `NULL` or `'provider'` or `'client'`). The step runs at each start and is idempotent.
- **[code]** `log_inbox` writes the mode of the request. A retry (`recover-loop`, `replay-failed`, manual retry) takes the same mode; a row from before v45 has NULL and takes the default mode of the account.
- **[test]** `tests/test_schema_v45.py`, `tests/test_client_staging_ae4.py`.

## v46 (preferred languages)

Design: [`ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md`](../design/ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md).

- **[code]** `_migrate_v46_preferred_languages` (runs at each start, idempotent): adds `accounts.preferred_languages` (`TEXT`, NULL: the account follows the server default language); one time (marker `server_settings.languages_v46`) it writes `server_settings.default_languages` from `CLAIRE_PREFERRED_LANGUAGES` (else `ko` for a database from before v46; a new database gets no row unless the variable is set), then `en`; an account with `accounts.locale` gets an own list (that locale, then the server default language) when it differs from the server default language; then the step drops `accounts.locale`. The step v19 no longer adds `accounts.locale`.
- **[test]** `tests/test_i18n_api.py` (`test_v45_database_migrates_the_locale_to_the_preferred_languages_and_the_migration_is_idempotent`, `test_new_database_has_no_server_default_language_unless_the_variable_is_set`).

## v47 (laboratory runs)

Design: [`LABORATORY_DESIGN.md`](../design/LABORATORY_DESIGN.md) LB2.

- **[code]** `_migrate_v47_lab_runs` creates `lab_runs` (`id` TEXT primary key, `kind`, `status` `running`/`done`/`failed`, `created_at`, `finished_at`, `created_by`, `params` JSON, `result` JSON, `error`) and the index `idx_lab_runs_created`. Idempotent; it runs at each start. No row of another table changes.
- **[test]** `tests/test_laboratory.py`.

## v48 (retire `CLAIRE_ANONYMOUS_READONLY` into KB visibility)

Design: [`LEGACY_ENV_AND_MANUAL_TOKEN_RETIREMENT_DESIGN.md`](../design/LEGACY_ENV_AND_MANUAL_TOKEN_RETIREMENT_DESIGN.md) decisions `ER1`–`ER3`, §3.

- **[code]** `_migrate_v48_anonymous_readonly` (runs once per DB via marker `server_settings.anonymous_readonly_v48`, idempotent): reads `CLAIRE_ANONYMOUS_READONLY` from process environment and `.env`/`.env.dev` (precedence: process env > `.env.dev` > `.env`). When `"0"`, updates personal KBs (`UPDATE knowledge_bases SET is_public = 0, visibility_epoch = visibility_epoch + 1 WHERE is_personal = 1 AND is_public != 0`) while keeping shared KBs (`is_personal = 0`) public (`is_public = 1`) with a warning if present, and comments out active `CLAIRE_ANONYMOUS_READONLY=` lines in writable `.env`/`.env.dev` files (else logs a deprecation warning). When `"1"` or absent, leaves KB rows unchanged and comments out the variable.
- **[test]** `tests/test_schema_v48.py`.

## v49 (a published document is always quotable)

Basis: phase E1 of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Section 5.7 (2026-11-26).

- **[code]** `SCHEMA_VERSION` is 49. `_migrate_v49_document_quotes_always_permitted` (`src/claire/store/db.py`) runs at each start and does its work only while `federation_objects.quote_policy` exists. The step of v24 that added the column does not exist now.
- **[code]** Before the drop: each object whose policy was not `public` gets `updated_at` of the run and one `update` task in `federation_outbox`, so that the followers get the object with the new `canQuote`. Each row of `federation_quote_authorizations` in `client.db` that is `pending` or `refused` and whose `object_public_id` is a published document becomes `approved` with its `quote_authorize` task. A `revoked` row and a request for a note do not change. Then the step drops the column.
- **[code]** `store.federation.DOCUMENT_QUOTE_POLICY` (`public`) is the policy of each published document. The policy is not data.
- **[test]** `tests/test_federation_quotes.py` (`test_version_49_drops_the_document_quote_policy_and_approves_document_requests`).

## v50 (renditions of a document)

Basis: phase E3a of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Sections 5.1 and 6 (2026-11-26).

- **[code]** `SCHEMA_VERSION` is 50. `_migrate_v50_document_renditions` (`src/claire/store/db.py`) runs at each start and makes `document_renditions`: (`document_id`, `template`) is the key, with `kb_id`, `template_version`, `detail`, `detail_html`, `model_lineage` (JSON: `provider`, `model`), `created_at`, `updated_at`. The rows go away with the document and with the knowledge base (foreign keys with `ON DELETE CASCADE`, and the lists of the account and knowledge base deletion).
- **[code]** The body of the 대표 정리본 (template `standard`) stays in `documents.detail`; its row has no body. The rows of `concise` and `academic` have their bodies.
- **[code] [decision]** When the step makes the table, each AsciiDoc body that exists gets a row `standard` with the version `pre-template` (a pre-template body is recorded as the `standard` rendition). Later starts add no such row; each body run writes its row (`document_renditions.record_primary`).
- **[code]** `_recompile_stale_detail_html` renders the bodies of the renditions again too.
- **[test]** `tests/test_document_renditions.py`.

## v51 (the source key of a document)

Basis: phase E4a of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Section 5.3 rules 4 to 6 (2026-11-26).

- **[code]** `SCHEMA_VERSION` is 51. `_migrate_v51_document_source_keys` (`src/claire/store/db.py`) runs at each start and adds `documents.source_key` (SHA-256 of the source identifier, 64 lowercase hexadecimal characters) and `documents.source_id_version` (the version of the rules, now 1), with the index `idx_documents_source_key`.
- **[code]** When the step adds the columns, it computes the key of each document from its address (`ingest.source_key.source_key_of`: a DOI, then arXiv, then the normalized web address). A document without an `http` or `https` address and a copy of a remote document (`source_type` `remote`) get no key. Later starts change nothing; `insert_document` writes the key of each new document, and a copy of a document (`contributions.copy_document`) copies it.
- **[test]** `tests/test_source_key.py`.

## v52 (rendition objects)

Basis: phase E4b of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Section 5.5 (2026-11-26).

- **[code]** `SCHEMA_VERSION` is 52. `_migrate_v52_rendition_objects` (`src/claire/store/db.py`) runs at each start and makes `federation_rendition_objects`: `public_id` (the number of the object), `parent_public_id` (the document object, `ON DELETE CASCADE`), `template`, `created_at`, `updated_at`, `UNIQUE (parent_public_id, template)`.
- **[code] [decision]** A separate table and not rows of `federation_objects`: that table has `UNIQUE (kb_id, document_id)`, and SQLite changes a constraint only with a copy of the table. The number space of the objects is one (`/ap/objects/{public_id}`).
- **[code]** When the step makes the table, each published document gets the objects of its renditions (`federation.sync_rendition_objects`). Later, the publication and each change of a rendition keep the rows ([FEDERATION.md](FEDERATION.md) §4.6).
- **[test]** `tests/test_federation_rendition_objects.py`.

## v53 (the readers of a rendition body)

Basis: phase E5a of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Section 5.4 rule 4 (2026-11-26).

- **[code]** `SCHEMA_VERSION` is 53. `_migrate_v53_body_readers` (`src/claire/store/db.py`) runs at each start and makes `federation_body_readers`: (`object_public_id`, `server_actor_iri`) is the key, with `first_read_at`, `last_read_at`, and, after the object is gone, `gone_at`, `template`, and `account_id` (partial index on `gone_at`).
- **[code]** The body route writes a row for each read; the knowledge outbox sends one `Delete` to the readers of a gone object and removes its rows ([FEDERATION.md](FEDERATION.md) §4.6).
- **[test]** `tests/test_federation_rendition_objects.py` (`test_the_readers_of_a_body_get_one_delete_when_the_rendition_is_gone`).

## v54 (the cache of the renditions of other servers)

Basis: phase E5b of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Section 5.4 rules 3 to 6 (2026-11-26).

- **[code]** `SCHEMA_VERSION` is 54. `_migrate_v54_remote_renditions` calls `federation.remote_renditions.ensure_schema`, which makes `remote_renditions` (one row for each rendition of another server: its address, domain, source key, template, account, title, page address, body address, the hash that the object names, the hash and the content of the stored body, `fetched_at`, `expires_at`) and `remote_rendition_indexes` (the last request of the source index of one server for one key and its result).
- **[code] [decision]** The cache is in `claire.db`: it is of the server and not of an account, and its reads are rows of `kf_remote_reads` in the same file.
- **[test]** `tests/test_remote_renditions.py`.

## v55 (+1 marks of renditions)

Basis: phase E9a of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Section 5.12 (2026-11-26).

- **[code]** `SCHEMA_VERSION` is 55. `_migrate_v55_plus_ones` calls `store.plus_ones.ensure_schema`, which makes `rendition_plus_ones`: (`object_public_id`, `actor_iri`) is the key, with `actor_host`, `activity_iri`, and `created_at`, and an index on (`actor_host`, `created_at`) for the hourly limit of a domain.
- **[code]** The counts of an object come from the rows; a gone object loses its rows (`federation._readers_gone`).
- **[test]** `tests/test_plus_ones.py`.

## v56 (+1 marks of the accounts of this server)

Basis: phase E9b of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Section 5.12 (2026-11-26).

- **[code]** `SCHEMA_VERSION` is 56. `_migrate_v56_account_plus_ones` calls `federation.plus_one_marks.ensure_schema`, which makes `account_plus_ones`: (`account_id`, `rendition_iri`) is the key, with `author_iri`, `activity_iri`, and `created_at`. The step also adds `plus_total` and `plus_score` to `remote_renditions` (the counts of the origin).
- **[code] [decision]** The marks are in `claire.db`: the mark and the outbox task of its activity (`kf_outbox`) change in one transaction.
- **[test]** `tests/test_plus_one_marks.py`.

## v57 (+1 undo tracking and toggle rate-limit log)

Basis: lifecycle and rate-limit hardening for `+1` marks (2026-11-26).

- **[code]** `SCHEMA_VERSION` is 57. `_migrate_v57_plus_one_tracking` calls `store.plus_ones.ensure_schema` and `federation.plus_one_marks.ensure_schema`.
- **[code]** Adds nullable `undone_at REAL` column to `account_plus_ones` when absent so remote `+1` undos update the optimistic score immediately after a cache refresh without dropping the undo timestamp.
- **[code]** Adds table `plus_one_rate_log (id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, key TEXT NOT NULL, created_at REAL NOT NULL)` and index `idx_plus_one_rate_log` on `(scope, key, created_at)` to count `+1` mark creations across toggles even after a mark is undone.
- **[test]** `tests/test_plus_ones.py`, `tests/test_plus_one_marks.py`.

## v58 (maximum age of a session from an IdP sign-in)

Basis: [`EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md`](../design/EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md) Section 12.1 (XD3, XA5).

- **[code]** `SCHEMA_VERSION` is 58. `_migrate_v58_session_max_expires` adds the nullable column `auth_sessions.max_expires_at REAL` when absent. It runs at each start and changes no row.
- **[code]** `NULL` means no maximum (each session that existed before, and each session from a password sign-in). `accounts.create_account_session(max_age_seconds=...)` sets `max_expires_at = now + max_age_seconds` and the first `expires_at = min(now + SESSION_TTL, max_expires_at)`. The sliding renewal in `accounts.validate_session_binding` and `db.validate_session_scope` writes `min(now + SESSION_TTL, max_expires_at)`. The two functions also refuse a session whose `max_expires_at` is in the past, whatever `expires_at` says, and legacy `db.exchange_session_token` does not take a session that has a maximum (HTTP `GET /?t=` sign-in link exchange was retired in `RC0`). So the session ends at its maximum age.
- **[code] [decision]** Only the maximum age is in `claire.db`, because the session check reads only `claire.db`. The IdP side of the session (`sid`, `sub`, ID token) is in auth.db `idp_sessions` (design choice XA7): external identity data stays out of `claire.db`, graph bundles, and support bundles.
- **[test]** `tests/test_schema_v58.py`.

## v60 (`authorized_mcp_clients` — now inert after `BO1`)

Basis: [`RAUTHY_AUTH_CUTOVER_DESIGN.md`](../design/RAUTHY_AUTH_CUTOVER_DESIGN.md) Section 4.3, unit `RC1` (retired by [`BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md`](../design/BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md) `BO1`).

- **[code]** `src/claire/store/db.py::_migrate_v60_authorized_mcp_clients` creates `authorized_mcp_clients (account_id, client_id, display_name, approved_max_scope, status, first_seen_at, last_seen_at, revoked_at, PRIMARY KEY (account_id, client_id))` and index `idx_authorized_mcp_clients_account_status` idempotently.
- **[code]** Since `BO1` and `SCHEMA_VERSION = 64`, `authorized_mcp_clients` is kept untouched as an inert table (no `DROP TABLE`, preserving non-destructive upgrade safety per `PRINCIPLES.md` A3). Active MCP OAuth 2.1 grants live in `oauth_clients` and `oauth_tokens`.

## v61 (time zone of an account)

Basis: [`TIME_AND_LOG_UNIFICATION_DESIGN.md`](../design/TIME_AND_LOG_UNIFICATION_DESIGN.md) Section 3.7, unit TL6 (2026-12-01).

- **[code]** `SCHEMA_VERSION` became 61 with this step (it is 64 since v64). `_migrate_v61_account_time_zone` adds the nullable columns `accounts.time_zone TEXT` and `accounts.time_zone_seen TEXT` when absent. It runs at each start and changes no row.
- **[code]** `time_zone` is the IANA name that the person selected (`NULL`: automatic). `time_zone_seen` is the IANA name that a browser of the account reported last (`NULL`: no report). The store writes only names that `claire.core.timefmt.valid_zone_name` accepts.
- **[test]** `tests/test_account_time_zone.py`.

## v62 (retention of the log files)

Basis: [`TIME_AND_LOG_UNIFICATION_DESIGN.md`](../design/TIME_AND_LOG_UNIFICATION_DESIGN.md) Section 3.8 "Retention (TD13)", unit TL7b (2026-12-01).

- **[code]** `SCHEMA_VERSION` became 62 with this step (it is 64 since v64). `_migrate_v62_log_retention_days` writes the server setting `server_settings.log_retention_days` with the value `92` when the key is absent (`INSERT OR IGNORE`). A stored value stays. It runs at each start and changes no other row. v61 (the time zone of an account) is a separate step.
- **[code]** The value is a whole number, 0 or more; `0` means no limit. `src/claire/ops/log_retention.py` reads and writes it (`read_log_retention_days`, `write_log_retention_days`). The code does not use a default: when the row is absent or not valid, the removal task removes nothing and writes a warning.
- **[test]** `tests/test_log_retention.py`.

## v63 (alias correction)

Basis: [`ALIAS_CORRECTION_DESIGN.md`](../design/ALIAS_CORRECTION_DESIGN.md) Sections 9, 11.3, 12.1, and 15, units AC1, AC2, and AC8 (2026-12-01).

- **[code]** `SCHEMA_VERSION` became 63 with this step (it is 64 since v64). The schema script makes `alias_correction_cases` (one suspect alias of one entity; `alias_present` 1 for an alias on the entity, 0 for an alias that the admission check refused; one open case for each `(kb_id, entity_id, norm_alias)` by the partial unique index `idx_alias_correction_cases_open` on the statuses `open`, `asked`, `proposed`, and `engine_error:<type>`), `alias_correction_queries`, `alias_correction_verdicts` (one for each case and account), `alias_correction_actions` (the log: `remove_alias`, `move_alias`, `exclude_alias`, `admit_alias`, with `before` and `after` as JSON), `alias_exclusions` (primary key `(kb_id, entity_id, norm_alias)`), and `alias_correction_sweeps`. Each table with `kb_id` is deleted with its knowledge base (`ON DELETE CASCADE`); queries, verdicts, and actions are deleted with their case.
- **[code]** At v63, `alias_exclusions` avoided a foreign key to `entities` because `upsert_entity` then used `INSERT OR REPLACE`. In SQLite, `REPLACE` deletes and inserts, which fires `ON DELETE CASCADE`. The trigger `alias_correction_entity_deleted` (`AFTER DELETE ON entities`) removes the exclusions of a deleted entity and marks its open cases `stale`. Its conditions start with `kb_id = OLD.kb_id` to use the primary key of `alias_exclusions` and an index of `alias_correction_cases`. The v63 step creates the trigger, and recreates it if the stored text differs. As of v66 (`Invariant T1`), `src/claire/store/db.py::upsert_entity` uses `INSERT ... ON CONFLICT(id) DO UPDATE SET`. Thus re-upserts keep delete triggers and cascades inactive, while real deletes still fire `alias_correction_entity_deleted`.
- **[code]** `_migrate_v63_alias_correction` writes the initial server settings when a key is absent (`INSERT OR IGNORE`): `alias_correction.sweep_enabled` `0`, `alias_correction.sweep_interval_hours` `24`, `alias_correction.role.remove` and `alias_correction.role.move` `propose`, `alias_correction.required_streak.remove` and `alias_correction.required_streak.move` `10`. The thresholds (`t_same`, `t_keep`, `t_drop`, `t_c`) and the run caps (`run_cap.remove`, `run_cap.move`) get no value. A stored value stays. It runs at each start and changes no other row.
- **[code]** Indexes: `idx_alias_correction_cases_entity` `(kb_id, entity_id, norm_alias)`, `idx_alias_correction_cases_status` `(kb_id, status)`, `idx_alias_correction_queries_case`, `idx_alias_correction_verdicts_account`, `idx_alias_correction_actions_case`, `idx_alias_correction_actions_kb` `(kb_id, applied_at)`, `idx_alias_exclusions_entity`. `alias_correction_queries.sweep_id` is set to NULL when its sweep row is deleted. The admission check at ingest reads `entities` with the existing index `idx_entities_kb_norm` `(kb_id, norm_name)`; v63 adds no index to `entities`.
- **[code]** The data cleanup of a removed account (`_gc_account_disk_artifacts`) removes its rows of `alias_correction_verdicts`, next to `pair_review_verdicts`. `src/claire/store/alias_correction.py` reads and writes the rows and the settings (`read_settings` gives None for an absent key; a value out of its range raises `InvalidAliasCorrectionSetting`).
- **[test]** `tests/test_alias_correction_store.py`, `tests/test_alias_correction_resolver.py`, `tests/test_alias_correction_core.py`.

## v64 (built-in OAuth 2.1 `resource` binding and `sha256:` token/code digests)

Basis: [`BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md`](../design/BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md) Section 3.2, decision `BO3` (2026-12-01).

- **[code]** At v64, `src/claire/store/db.py::SCHEMA_VERSION` was `64` (now `67`; see "v67" below). `src/claire/store/db.py::_migrate_v64_oauth_resource_and_hash` runs idempotently on startup:
  - Adds `resource TEXT` to `oauth_codes`, `oauth_pending_requests`, `oauth_tokens`, and `oauth_device_codes`, and adds `client_name TEXT` to `oauth_codes` and `oauth_tokens`.
  - Deletes legacy unhashed rows (`NOT LIKE 'sha256:%'` or `NULL`) from `oauth_codes`, `oauth_pending_requests`, and `oauth_device_codes`.
  - Revokes any legacy `oauth_tokens` rows lacking `sha256:` prefixes on `token` or `refresh_token` (`revoked_at = COALESCE(revoked_at, now)`) so zero plaintext OAuth secrets remain valid in SQLite.
  - Keeps `authorized_mcp_clients` untouched as an inert table (`PRINCIPLES.md` A3).
- **[code]** Graph-bundle exports (`src/claire/ops/graph_bundle.py`) exclude OAuth and session tables (`oauth_clients`, `oauth_codes`, `oauth_tokens`, `oauth_pending_requests`, `oauth_device_codes`, `auth_sessions`).
- **[test]** `tests/test_schema_v64_oauth.py`, `tests/test_rauthy_retirement_migration.py`.

## v65 (worldview isolation, firewall, and remote quarantine)

Basis: [`WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md`](../design/WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md) Section 6 (2026-12-01).

- **[code]** At v65, `src/claire/store/db.py::SCHEMA_VERSION` was `65` (now `67`; see "v67" below). `src/claire/store/db.py::_migrate_v65_worldview_isolation` runs idempotently on startup (`PRINCIPLES.md` A3):
  - Adds `effective_knowledge_type TEXT CHECK (effective_knowledge_type IN ('real', 'fictional'))` and `worldview_updated_at REAL` to `knowledge_bases`.
  - Adds `worldview_hint TEXT CHECK (worldview_hint IN ('real', 'fictional', 'mixed'))` to `documents`.
  - Adds `firewall_blocked INTEGER NOT NULL DEFAULT 0` to `kf_remote_knowledge_bases`. `src/claire/federation/knowledge/remote_kbs.py::TABLES` stays at its v30 15-column signature. This lets `init_db` keep live v64 rows before v65 adds `firewall_blocked`.
  - Creates `kb_worldview_overrides (id, kb_id, actor_account_id, operation, from_worldview, to_worldview, source_kb_id, document_id, reason, created_at)` (`ON DELETE CASCADE` on `kb_id`, `CHECK (length(trim(reason)) BETWEEN 1 AND 500)`). Also creates index `idx_kb_worldview_overrides_kb(kb_id, id)`.
- **[code]** Backfill when `effective_knowledge_type IS NULL`: shared KBs get `knowledge_type`. Personal KBs get `'fictional'` if any visible document has `worldview_hint IN ('fictional', 'mixed')` or a `fictional` `kb_document_matches` row at or above `0.5`. Else personal KBs get `'real'`. `src/claire/store/db.py::_migrate_v28_convert_knowledge_bases` also sets `effective_knowledge_type` and `worldview_updated_at` on converted KBs.
- **[code]** `src/claire/collaboration/worldview.py` and `src/claire/store/kb_collab.py` read and update `effective_knowledge_type`, `worldview_updated_at`, and `kb_worldview_overrides`.
- **[code] Since v85** the step does not add `documents.worldview_hint`, and its backfill gives `effective_knowledge_type` only to a shared KB (its `knowledge_type`). A personal KB keeps `NULL`. See "v85".
- **[test]** `tests/test_worldview_core.py`, `tests/test_migrate.py`.

## v66 (declarative TBox propositions, evidence, and safe upserts)

Basis: [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](../design/DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) Section 5 (`2026-12-02`, `337c0b39` working tree).

- **[code]** At v66, `src/claire/store/db.py::SCHEMA_VERSION` was `66` (now `67`; see "v67" below). `src/claire/store/db.py::_migrate_v66_tbox_propositions` runs idempotently on startup (`PRINCIPLES.md` A3). It adds no telemetry tables to `claire.db` (`PRINCIPLES.md` A4).
- **[code]** Valid proposition origins are `src/claire/store/db.py::PROPOSITION_ORIGINS` (`asserted`, `rule_inferred`, `cross_linked`). `src/claire/store/db.py::deterministic_proposition_id` builds deterministic `"prop_" + sha256[:24]` IDs over the natural key.
- **[code]** New tables, indexes, and triggers:
  - Table `propositions` (`id`, `kb_id`, `subject_entity_id`, `predicate`, `object_entity_id`, `literal_text`, `origin`, `rule_id`, `provisional`, `confidence`, `valid_from`, `valid_to`, `recorded_at`, `superseded_at`, `contradiction_group_id`). Foreign keys use `ON DELETE CASCADE` on `knowledge_bases` and `entities`.
  - Indexes on `propositions`: `idx_propositions_natural_key` (unique over `COALESCE`-normalized nullable columns), `idx_propositions_kb_subj`, `idx_propositions_kb_obj`, `idx_propositions_kb_pred`, and partial `idx_propositions_contradiction`.
  - Table `proposition_evidence` (`id`, `proposition_id`, `kb_id`, `document_id`, `extraction_id`, `quote`, `span_start`, `span_end`, `recorded_at`). Foreign keys use `ON DELETE CASCADE` on `propositions` and `knowledge_bases`, and `ON DELETE SET NULL` on `documents` and `extractions`.
  - Indexes on `proposition_evidence`: `idx_proposition_evidence_dedup` (unique over `COALESCE`-normalized columns), `idx_proposition_evidence_prop`, and `idx_proposition_evidence_doc`.
  - `BEFORE DELETE` triggers `src/claire/store/db.py::PROPOSITION_EVIDENCE_DOCUMENT_DELETE_TRIGGER` and `src/claire/store/db.py::PROPOSITION_EVIDENCE_EXTRACTION_DELETE_TRIGGER` remove duplicate evidence rows before `ON DELETE SET NULL` fires.
  - Projection columns added to `relations` when absent: `origin`, `rule_id`, `valid_from`, `valid_to`, `recorded_at`, and `superseded_at`, plus `idx_relations_kb_origin`.
- **[code]** Non-destructive orphan-safe backfill: `_migrate_v66_tbox_propositions` joins `relations` against `knowledge_bases` and `entities` (`INNER JOIN`) to skip legacy orphan rows. It sanitizes temporal bounds with `src/claire/store/temporal.py::try_normalize_utc_instant` and backfills `r.sources` into `proposition_evidence`. It skips bare fallback rows when evidence exists. It also copies `entities.observations` into observation propositions (`predicate = 'observation'`, `object_entity_id = NULL`) with `INSERT OR IGNORE`. `entities.observations` stays intact.
- **[code]** Safe upserts (`Invariant T1`): `src/claire/store/db.py::upsert_entity`, `src/claire/store/db.py::insert_document`, and `src/claire/ops/graph_bundle.py::import_graph_bundle` (`PRAGMA foreign_keys = ON`) use `INSERT ... ON CONFLICT(id) DO UPDATE SET`. They do not use `INSERT OR REPLACE`, so updates do not trigger `ON DELETE CASCADE` or `ON DELETE SET NULL` on `propositions` and `proposition_evidence`.
- **[code]** Proposition and cleanup helpers in `src/claire/store/db.py`:
  - `upsert_relation` uses `_merge_temporal_summary`, active-proposition envelope sync, and `rel.id` collision guards.
  - Other proposition helpers: `upsert_proposition`, `add_proposition_evidence`, `list_entity_propositions`, `list_kb_propositions`, `supersede_proposition`, and `set_proposition_contradiction_group`.
  - Cleanup helpers `_cleanup_document_proposition_evidence` and `_prune_invalidated_rule_inferred` run inside `reset_graph`, `merge_documents`, `rollback_document_graph_contributions`, `purge_document_cascade`, and `heal_graph`. `rollback_document_graph_contributions` (with `prune_orphans=True`), `purge_document_cascade`, and `heal_graph` also prune orphaned non-observation propositions whose relations or documents were deleted and refresh `src/claire/store/inference.py::detect_and_tag_contradictions` for affected knowledge bases.
- **[test]** `tests/test_store_v66_propositions.py`, `tests/test_migrate.py`, `tests/test_knowledge_federation_kf3.py`.

## v67 (withdraw of a publication)

Basis: [`PUBLISH_VIEW_AND_PREVIEW_DESIGN.md`](../design/PUBLISH_VIEW_AND_PREVIEW_DESIGN.md) PV7.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `67` (now `68`; see "v68" below). `src/claire/store/db.py::_migrate_v67_object_withdrawn_at` adds the nullable column `federation_objects.withdrawn_at REAL` when it is absent. It runs at each start and changes no row: each object from before this version is published (`NULL`). The operator does nothing.
- **[code]** `withdrawn_at` is the time of the withdraw of a published object (the 발행 취소 of the owner), or `NULL` for an object that is published now. `src/claire/store/federation.py::withdraw_object` sets it, `publish_document` clears it, and `FederationObject.withdrawn_at` has it. A withdrawn object keeps its row, its rendition objects, its +1 marks, and its opinions; `list_objects` and `count_objects` leave it out. `retract_object` (the privacy triggers) deletes the row as before ([`FEDERATION.md`](FEDERATION.md) Sections 4.4, 7.6, and 8.5).
- **[code]** Columns of `federation_objects` now: `public_id`, `account_id`, `kb_id`, `document_id`, `published_by_account_id`, `published_at`, `updated_at`, `content_digest` (v23), `withdrawn_at` (v67).
- **[test]** `tests/test_federation_withdraw.py` (`test_v66_database_gets_the_column_and_keeps_its_objects`).

## v68 (unique index on `relations` for upgraded pre-v14 databases)

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `68` (now `69`; see "v69" below). `src/claire/store/db.py::_migrate_v68_relations_unique_index` runs idempotently on startup (`PRINCIPLES.md` A3).
- **[code]** Databases created before schema v14 defined `relations` with `UNIQUE(type, source_id, target_id)` and received `kb_id` via `ALTER TABLE` without a unique constraint on `(kb_id, type, source_id, target_id)`. Because v66 changed `src/claire/store/db.py::upsert_relation` from `INSERT OR IGNORE` to `INSERT ... ON CONFLICT(kb_id, type, source_id, target_id) DO NOTHING`, upgraded pre-v14 databases raised `sqlite3.OperationalError: ON CONFLICT clause does not match any PRIMARY KEY or UNIQUE constraint`. `_migrate_v68_relations_unique_index` inspects `PRAGMA index_list` / `PRAGMA index_info` via `_has_unique_index_on` and creates `idx_relations_kb_triple` on `relations(kb_id, type, source_id, target_id)` when absent. Fresh v14+ databases already have the table-level `UNIQUE(kb_id, type, source_id, target_id)` constraint, so no redundant index is added.
- **[test]** `tests/test_schema_v68_relations_unique.py`.

## v69 (no stored name and description for a personal knowledge base)

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `69` (now `70`; see "v70" below). `src/claire/store/db.py::_migrate_v69_personal_kb_label` runs idempotently at each start: it sets `label` and `description` to `''` for each row with `is_personal=1`. The operator does nothing.
- **[code]** The name of a personal knowledge base is interface text (catalog key `kb.personal.label`) and does not change. Before this version the rows had the Korean name of the first versions (theme 0), "General" (each member signup), or a name that the owner gave. The step clears each of them; a shared knowledge base keeps its name. The description of a personal knowledge base is interface text too (catalog key `kb.personal.description`), and the step clears it the same way. Details: [`THEMES.md`](THEMES.md) Section 4 (the two kinds of knowledge bases).
- **[test]** `tests/test_personal_kb_label.py`.

## v70 (document merge, split, LSH band index, and sweep runs)

Basis: [`DOCUMENT_MERGE_AND_SPLIT_DESIGN.md`](../design/DOCUMENT_MERGE_AND_SPLIT_DESIGN.md) Section 18 (`2026-12-05`).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `70` (now `71`; see "v71" below). `src/claire/store/db.py::_migrate_v70_document_merge` calls `src/claire/store/document_merge.py::ensure_schema` idempotently on startup (`PRINCIPLES.md` A3). The migration creates empty tables and indexes; LSH bands are populated on ingest/sync or via `src/claire/extract/document_merge.py::backfill_minhash_bands`. The operator does nothing.
- **[code]** Tables and indexes added by `src/claire/store/document_merge.py::SCHEMA`:
  - `document_merge_candidates` (`id`, `kb_id`, `set_key`, `member_ids`, `signals`, `parent_proposal_id`, `status` in `'open'|'judged'|'closed'`, `close_reason`, `created_at`, `updated_at`), with unique partial index `idx_doc_merge_candidates_open_set` on `(kb_id, set_key) WHERE status = 'open'`, plus `idx_doc_merge_candidates_kb_status` and `idx_doc_merge_candidates_parent`.
  - `document_merge_proposals` (`id`, `kb_id`, `candidate_id`, `kind` in `'duplicate'|'compilation'|'split'`, `member_ids`, `member_content_hashes`, `"order"`, `title`, `merge_id`, `judgement`, `directional_relation`, `provider`, `model`, `prompt_version`, `status` in `'open'|'applied'|'rejected'|'invalid'|'expired'`, `created_at`, `decided_at`), with `idx_doc_merge_proposals_kb_status` and `idx_doc_merge_proposals_candidate`.
  - `document_merge_verdicts` (`proposal_id`, `account_id`, `verdict` in `'apply'|'reject'|'unsure'`, `note` up to 500 characters, `created_at`), `PRIMARY KEY (proposal_id, account_id)` and `idx_doc_merge_verdicts_account`.
  - `document_merges` (`id`, `kb_id`, `kind` in `'duplicate'|'compilation'`, `proposal_id`, `representative_document_id`, `compiled_document_id`, `applied_at`, `applied_by`, `split_at`, `split_by`, `split_reason` in `'person'|'proposal'|'member_purged'|'superseded'`, `supersedes`), with `idx_doc_merges_kb_open`, `idx_doc_merges_rep`, `idx_doc_merges_compiled`, and `idx_doc_merges_supersedes`.
  - `document_merge_members` (`merge_id`, `document_id`, `position`, `content_hash_at_apply`), `PRIMARY KEY (merge_id, document_id)` and `idx_doc_merge_members_doc`.
  - `document_merge_exclusions` (`id`, `kb_id`, `set_key`, `member_ids`, `content_hashes`, `source` in `'reject'|'split'`, `created_at`), with `idx_doc_merge_exclusions_kb_set`.
  - `document_merge_state` (`document_id PRIMARY KEY`, `kb_id`, `merge_id`, `role` in `'representative'|'copy'|'compiled'|'part'|'retired'`), with `idx_doc_merge_state_kb_role` and `idx_doc_merge_state_merge`. Deterministic cache rebuilt exclusively from `document_merges` and `document_merge_members` by `src/claire/store/document_merge.py::rebuild_document_merge_state` (`M2`, `M3`).
  - `document_minhash_bands` (`kb_id`, `band_index`, `band_hash`, `document_id`), `PRIMARY KEY (kb_id, band_index, band_hash, document_id)`, with `idx_doc_minhash_bands_lookup` and `idx_doc_minhash_bands_doc`.
  - `document_merge_runs` (`id`, `trigger` in `'schedule'|'admin'|'cli'|'api'|'manual'`, `kb_scope`, `status` in `'running'|'done'|'error'|'cooldown'`, `consecutive_errors`, `cooldown_until`, `started_at`, `finished_at`), with `idx_doc_merge_runs_started`.
- **[code]** Diagnostic separation (`PRINCIPLES.md` A4) and synthetic `compilation` type: invalid/failed LLM judgement diagnostics, token counts, and latency metrics are stored in `telemetry.db` (`src/claire/store/telemetry.py::record_document_merge_telemetry`), never in `claire.db`. Synthetic `source_type='compilation'` (`src/claire/ingest/source_types.py`) is excluded from raw-text hash mismatch and `raw_char_budget` truncation audits in `src/claire/store/db.py`, and logical quota counting (`src/claire/accounts/server_tier.py::check_document_quota`) excludes `copy`, `part`, and `retired` rows in `document_merge_state`.
- **[test]** `tests/test_document_merge_store.py`, `tests/test_migrate.py`.

## v71 (cross-layer worldview bridges, theme canonical layers, and layer subscriptions)

Basis: [`CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md`](../design/CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md) Section 5 (`2026-12-06`).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` is `71`. `src/claire/store/db.py::_migrate_v71_cross_layer_bridges` runs idempotently on startup (`PRINCIPLES.md` A3):
  - Adds nullable `canonical_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL` to `themes` when absent (`_ensure_column`).
  - Creates `kb_layer_subscriptions` (`id`, `kb_id`, `target_theme_id`, `preferred_kb_id`, `mode` in `'active'|'paused'|'stale'`, `auto_ground_ingest` in `0|1`, `created_by_account_id`, `created_at`, `updated_at`, `UNIQUE(kb_id, target_theme_id)`) with indexes `idx_kb_layer_subscriptions_kb` and `idx_kb_layer_subscriptions_theme`.
  - Creates `cross_layer_bridges` (`id`, `source_kb_id`, `source_entity_id`, `source_document_id`, `target_theme_id`, `resolved_target_kb_id`, `resolved_target_entity_id`, `target_norm_name`, `target_entity_type`, `bridge_kind`, `origin`, `status`, `confidence`, `rationale`, `created_at`, `updated_at`) with unique index `idx_cross_layer_bridges_unique` over `(source_kb_id, source_entity_id, target_theme_id, COALESCE(resolved_target_entity_id, target_norm_name), bridge_kind)` and lookup indexes `idx_cross_layer_bridges_source`, `idx_cross_layer_bridges_theme`, and `idx_cross_layer_bridges_doc`.
  - Creates `cross_layer_bridge_suggestions` (`id`, `source_kb_id`, `source_entity_id`, `source_document_id`, `target_theme_id`, `target_kb_id`, `target_entity_id`, `target_norm_name`, `target_entity_type`, `proposed_bridge_kind`, `score`, `status` in `'pending'|'accepted'|'dismissed'`, `created_at`, `updated_at`) with unique index `idx_cross_layer_suggestions_unique` and `idx_cross_layer_suggestions_kb_status`.
  - Inserts default `server_settings['max_layer_subscriptions_per_kb'] = '12'` via `INSERT OR IGNORE` (preserving custom operator values).
- **[code]** Preserves `src/claire/federation/knowledge/remote_kbs.py::TABLES` at the v30 15-column tuple.
- **[code]** Cleanup hooks: `src/claire/store/db.py::purge_document_cascade` deletes matching `cross_layer_bridge_suggestions` and marks surviving bridges with purged `source_document_id` as `'stale'`; `src/claire/store/db.py::heal_graph` deletes bridges referencing missing entities or missing `target_theme_id` and marks bridges `'stale'` when `resolved_target_entity_id` is absent in `resolved_target_kb_id`; `src/claire/store/knowledge_base.py::KnowledgeBaseManager.delete_kb` cleans v71 tables in both `purge=True` and `purge=False`; `src/claire/extract/decision.py::rollback_resolution` deletes `ingest_grounded` bridges created solely by the rolled-back `source_document_id`.
- **[test]** `tests/test_cross_layer_bridges_core.py`, `tests/test_migrate.py`.

## v72 (Gemini Decisions shadow)

Basis: [`DECISIONS_SHADOW_DESIGN.md`](../design/DECISIONS_SHADOW_DESIGN.md) DS5 and Section 3.3 (`2026-12-07`).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `72` (now `73`; see "v73" below). `src/claire/store/db.py::_migrate_v72_decisions_shadow` runs idempotently on startup (`PRINCIPLES.md` A3):
  - Adds the nullable column `decisions_noul_context REAL` to `pair_review_items` when absent (`_ensure_column`).
  - Inserts `server_settings['decisions_shadow.enabled'] = '0'` with `INSERT OR IGNORE` (a value that the administrator set stays).
- **[code]** No data changes. `documents.meta` gets the keys `relation_log` and `relation_shadow` and the decision field `decisions_shadow` only at a new ingest ([`GRAPH_BUNDLE_REVIEW.md`](GRAPH_BUNDLE_REVIEW.md) §2.5, §5.6).
- **[test]** `tests/test_decisions_shadow.py`, `tests/test_laboratory.py`.

## v73 (direct KB reference layers)

Basis: [`CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md`](../design/CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md) (`CB1` direct-KB extension, `2026-12-07`).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` is `73`. `src/claire/store/db.py::_migrate_v73_direct_kb_reference_layers` runs idempotently on startup (`PRINCIPLES.md` A3) while preserving all existing v71/v72 theme-anchored rows:
  - Rebuilds `kb_layer_subscriptions` with nullable `target_theme_id INTEGER REFERENCES themes(id) ON DELETE CASCADE`, nullable `target_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE CASCADE`, `CHECK ((target_theme_id IS NOT NULL AND target_kb_id IS NULL) OR (target_theme_id IS NULL AND target_kb_id IS NOT NULL))`, `UNIQUE(kb_id, target_theme_id)`, and partial unique indexes `idx_kb_layer_subscriptions_unique_theme` and `idx_kb_layer_subscriptions_unique_kb`.
  - Rebuilds `cross_layer_bridges` with nullable `target_theme_id`, nullable `target_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE CASCADE`, `CHECK (target_theme_id IS NOT NULL OR target_kb_id IS NOT NULL)`, and unique index `idx_cross_layer_bridges_unique` using `COALESCE(target_theme_id, 0), COALESCE(target_kb_id, 0)`.
  - Rebuilds `cross_layer_bridge_suggestions` with nullable `target_theme_id` (`target_kb_id` stays `NOT NULL`) and unique index `idx_cross_layer_suggestions_unique` using `COALESCE(target_theme_id, 0), target_kb_id`.
- **[code]** Keeps `src/claire/federation/knowledge/remote_kbs.py::TABLES` unchanged at the v30 15-column tuple.
- **[code]** `src/claire/store/layer_bridges.py` resolves direct-KB subscriptions directly to `target_kb_id` (`resolve_subscription_target`), rejects self-subscription (`422 self_layer_subscription`) and self-bridge (`422 self_layer_bridge`), enforces `CB4` via `check_bridge_worldview`, and enforces `B1` personal KB isolation.
- **[test]** `tests/test_cross_layer_bridges_core.py`, `tests/test_cross_layer_api_mcp.py`, `tests/test_cross_layer_ingest_lexicon.py`.

## v74 (global public real auto-reference, theme-shared zero-duplication bridges, and 1-time reset)

Basis: [`CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md`](../design/CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `74` (now `75`; see "v75" below). `src/claire/store/db.py::_migrate_v74_global_real_and_theme_bridges` runs idempotently on startup (`PRINCIPLES.md` A3):
  - **One-time production bridge reset**: strictly when `stored_schema_version(conn) < 74`, clears pre-existing rows in `cross_layer_bridge_suggestions`, `cross_layer_bridges`, and `kb_layer_subscriptions`, and resets `themes.canonical_kb_id = NULL` while preserving all `documents`, `entities`, `relations`, `propositions`, `extractions`, `contributions`, `knowledge_bases`, and `themes` rows (`PRINCIPLES.md` A1).
  - Adds index `idx_entities_norm_kb` on `entities(norm_name, kb_id)` for fast query-time Tier 1 global public real matching (`global_real_auto`).
  - Creates `theme_layer_subscriptions` (`source_theme_id`, `target_theme_id`, `target_kb_id`, `preferred_kb_id`, `mode`, `auto_ground_ingest`, `created_by_account_id`, `created_at`, `updated_at`) and `theme_layer_bridges` (`id`, `source_theme_id`, `source_norm_name`, `source_entity_type`, `target_theme_id`, `target_kb_id`, `resolved_target_kb_id`, `resolved_target_entity_id`, `target_norm_name`, `target_entity_type`, `bridge_kind`, `origin`, `status`, `confidence`, `rationale`, `created_at`, `updated_at`) so theme-scoped bridges store one row per theme without duplicating across member KBs (`theme_inherited`).
- **[code]** Cleanup hooks in `src/claire/store/layer_bridges.py::on_theme_deleted_or_merged_theme_layers`, `src/claire/store/themes.py::delete_theme`, `src/claire/store/themes.py::merge_themes`, and `src/claire/store/knowledge_base.py::KnowledgeBaseManager.delete_kb` cascade or re-anchor `theme_layer_subscriptions` and `theme_layer_bridges` on theme/KB lifecycle transitions.
- **[test]** `tests/test_cross_layer_bridges_core.py`, `tests/test_cross_layer_api_mcp.py`, `tests/test_cross_layer_ingest_lexicon.py`, `tests/test_migrate.py`.

## v75 (removal of the legacy host redirect and its sunset clock)

Basis: removal of the sunset clock, because the old theme FQDN services do not exist any more. Without the sunset clock the redirect would not end, so the redirect is removed with it.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `75` (now `76`; see "v76" below). `src/claire/store/db.py::_migrate_v75_retire_legacy_hosts` runs idempotently on startup (`PRINCIPLES.md` A3):
  - Drops the v16 table `legacy_hosts` (`DROP TABLE IF EXISTS`).
  - Deletes the row `server_settings['legacy_host_policy']`.
  - Keeps the column `knowledge_bases.fqdn`, the source of the old host names (A3).
- **[code]** The v16 step no longer makes `legacy_hosts`, and `backfill_theme_numbers` no longer copies `knowledge_bases.fqdn`.
- **[code]** `HostRouter` has no `legacy` role: an old theme FQDN is a host without a role and gets `421` ([`EXTERNAL_ACCESS.md`](EXTERNAL_ACCESS.md)). The card "Sunset clock of legacy hosts" on `/admin/server`, the fields `legacy_host_policy` and `legacy_hosts` of `GET /api/admin/server`, the route `POST /api/admin/server/legacy-hosts/sunset`, the start of the sunset clock at the change to network mode, and the field `legacy_hosts` of the knowledge base settings view are removed.
- **[test]** `tests/test_schema_v16.py`, `tests/test_theme_fqdn.py`, `tests/test_host_roles.py`, `tests/test_single_mode_redirects.py`, `e2e/console_layout.spec.js`.

## v76 (federated servers: known servers, moderation rules, purge records)

Basis: [`FEDERATED_SERVER_MANAGEMENT_DESIGN.md`](../design/FEDERATED_SERVER_MANAGEMENT_DESIGN.md) Sections 6.3, 6.5, 8.2, and 14.2, unit FS1.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` is `76`. `src/claire/store/db.py::_migrate_v76_federated_servers` runs idempotently at each start (`PRINCIPLES.md` A3), keeps each row, and needs no operator action:
  - **Known servers.** The v29 table `kf_known_servers` gets the name `federation_known_servers` with all its rows (`ALTER TABLE ... RENAME TO`). Before the change of the name, each row gets `verified_at = created_at`: the code before this version made a row only from a verified contact or an admin entry. A database with none of the two tables gets an empty `federation_known_servers`. `src/claire/federation/known_servers.py` owns the table (`SCHEMA`, `ensure_schema`); the module moved from the package `claire.federation.knowledge`.
  - **New columns of `federation_known_servers`** (`NEW_COLUMNS_V76`): `verified_at REAL`, `last_rejected_at REAL`, `last_rejected_reason TEXT`, `rejected_count INTEGER NOT NULL DEFAULT 0`, `user_count INTEGER`, `delivery_last_success_at REAL`, `delivery_last_failure_at REAL`, `delivery_last_error TEXT`, `delivery_failing_since REAL`, `delivery_failure_days INTEGER NOT NULL DEFAULT 0`, `delivery_last_failure_day TEXT` (`YYYY-MM-DD`, UTC), `delivery_unavailable_at REAL`, `delivery_restarted_at REAL`, `delivery_restarted_by TEXT` (`admin:{account_id}` or `inbound`), `read_requested_at REAL`. The columns of v29 stay: `domain` (primary key), `source`, `added_by`, `created_at`, `last_contact_at`, `server_actor_iri`, `software_name`, `software_version`, `shared_kb_count`, `last_read_at`, `read_lease_until`, `error_count`, `last_error`, `last_error_at`.
  - **Moderation rules.** New table `federation_domain_moderation`: `(domain TEXT PRIMARY KEY, severity TEXT NOT NULL CHECK (severity IN ('none', 'limit', 'suspend')), reject_media INTEGER NOT NULL DEFAULT 0, reject_reports INTEGER NOT NULL DEFAULT 0, obfuscate INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '', public_comment TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, created_by INTEGER NOT NULL REFERENCES accounts(id), updated_at REAL NOT NULL, updated_by INTEGER NOT NULL)`. Each row of the v17 table `federation_domain_blocks` becomes a rule with `severity = 'suspend'`, `updated_at = created_at`, and `updated_by = created_by`, and keeps its effect. Then the step drops `federation_domain_blocks`, because no code reads it after this step.
  - **Purge records.** New table `federation_server_purges (domain TEXT PRIMARY KEY, purged_at REAL NOT NULL)`: the purges of known servers of the last day, for the sidecar.
  - **A table that is not as expected** is not deleted: it gets the name `<name>_retired_v76` (or `_retired_v76_<n>`), the log gets a warning, and the start continues. This applies to a `federation_known_servers` without the columns of v29, to a `kf_known_servers` next to a `federation_known_servers` that has a row of the same domain with other values (the rows of other domains move first), and to a `federation_domain_blocks` with other columns than those of v17 (with more columns, its rows become rules first).
  - More than one process can run the step at the same time: a table that another process moved between the check and the change is not an error.
- **[code]** The steps v17 and v29 no longer make `federation_domain_blocks` and `kf_known_servers`. The step v29 still gives a `kf_known_servers` of another form the name `kf_known_servers_retired_v29`.
- **[code] Known servers from the data that exists** (design Section 6.3 item 3). This is not a part of the migration step, because the step does not know the host of this server, and this server gets no row of itself. `src/claire/federation/known_servers.py::backfill_existing_data` runs at the start of the `api` process (`src/claire/api/server.py::create_app`, after `add_default_server`), one time for each `claire.db`: the key `federation_known_servers_backfill_done` of `meta` records it. It makes a row with the source `existing_data` for each host in `federation_followers.actor_iri`, `kf_kb_followers.domain`, `kf_follows.domain`, and `kf_remote_knowledge_bases.domain` of `claire.db`, and in `federation_following.actor_iri` and `federation_timeline_items.author_iri` of `client.db`. `created_at` and `verified_at` are the oldest time of the rows of that host. A row that exists does not change. An error of this step does not stop the start; the next start does the step again.
- **[code] Store functions.** `src/claire/federation/known_servers.py`: `note_contact` (in place of `note_server`), `note_rejected`, `record_delivery_results`, `restart_delivery`, `availability`, `unavailable_domains`, `is_claire`, `claire_servers`, `lease_reads`, `request_read`, `record_read`, `record_read_error`. `src/claire/store/federation.py`: `ModerationRule`, `moderation_rule`, `get_moderation_rule`, `blocking_domain` (a rule with `suspend`), `limiting_domain`, `rejects_media`, `rejects_reports`, `set_moderation_rule`, `remove_moderation_rule`, `list_moderation_rules`, `obfuscated_domain`, `server_rules`, `server_rules_etag`, `record_server_purge`, `recent_server_purges`; `add_domain_block`, `remove_domain_block`, `list_domain_blocks`, and `domain_blocks_etag` are removed, and so are `note_server` and `touch_contact` of the old module. `src/claire/federation/moderation.py`: `limit_hides`. The internal route `GET /domain-blocks` became `GET /server-rules` (contract 1.29, [`FEDERATION.md`](FEDERATION.md) Section 29.8).
- **[code]** `client.db` does not change (version 14).
- **[test]** `tests/test_federated_servers_store.py` (`test_a_version_75_database_keeps_its_rows_and_the_hosts_of_its_data_become_known_servers`, `test_a_table_that_is_not_as_expected_is_kept_under_another_name_and_the_start_continues`, `test_the_start_after_the_upgrade_shows_the_servers_of_the_existing_data_to_the_admin`), `tests/test_knowledge_federation_stores.py`, `tests/test_schema_v17.py`.

## v82 (confidence of the relations that only the agent path stored)

Basis: [`EXTRACTION_PATH_PARITY_DESIGN.md`](../design/EXTRACTION_PATH_PARITY_DESIGN.md) Section 9.6 (`PX6`), unit `PP5`. Versions 77 to 81 have their sections in [`FEDERATION.md`](FEDERATION.md).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `82` (now `83`; see "v83" below). `src/claire/store/db.py::_migrate_v82_agent_relation_confidence` runs idempotently at each `init_db` call (server start, ingest service, and CLI commands open the database through `init_db`) (`PRINCIPLES.md` A3) and needs no operator action. It changes no table and no column; it changes only the value `confidence` of these rows from `0.9` to `1.0`:
  - **Relations.** A `relations` row with `origin = 'asserted'`, `confidence = 0.9`, and `sources` that is a JSON list with one or more entries, where each entry is the ID of a document with `documents.meta.extraction_origin = 'agent_plugin'` (`_v82_agent_only_sources`).
  - **Mirrored propositions.** The `propositions` rows with `origin = 'asserted'` and `confidence = 0.9` of the same knowledge base, subject, predicate, and object as such a relation. An asserted proposition of the same edge with another confidence (for example `0.6`) stays.
  - **Symmetric edges.** Only for a relation type that the TBox materializes as symmetric (`symmetric` and `materialize_symmetry`), and only when the source is not the target (`materialize_symmetry_for_edge` makes no symmetric edge for a self-loop). The step looks for the `relations` row in the opposite direction with `origin = 'rule_inferred'`, `rule_id = 'RULE_SYMMETRY'`, and `confidence = 0.9`:
    - When such a row matches, the row and the `propositions` rows in the opposite direction with `origin = 'rule_inferred'`, `rule_id = 'RULE_SYMMETRY'`, and `confidence = 0.9` change only when the `sources` of the row pass the same source check. When the check fails, the row and these propositions stay.
    - When no such row matches (the row in the opposite direction is not there, is asserted or `cross_linked`, has another `rule_id`, or has another confidence), the `propositions` rows in the opposite direction with `origin = 'rule_inferred'`, `rule_id = 'RULE_SYMMETRY'`, and `confidence = 0.9` change without a source check, because only the symmetry rule of the agent relation writes them.
  - The proposition updates do not look at `superseded_at`: a superseded proposition that matches these conditions also changes.
- **[code]** All other rows stay: a relation with another confidence (for example `0.6`), a relation with a source that is not an agent-path document (also a source without a document row), a relation with no source, a relation with another origin, and a row whose `sources` or whose document `meta` is not the expected JSON.
- **[code]** An error in the step does not stop `init_db`: a savepoint puts back the rows of the step, the log gets a warning, and the next `init_db` call does the step again.
- **[test]** `tests/test_schema_v82_agent_relation_confidence.py`.

## v83 (issued judgement request ids of an agent plugin claim)

Basis: [`EXTRACTION_PATH_PARITY_DESIGN.md`](../design/EXTRACTION_PATH_PARITY_DESIGN.md) Section 11.1, unit `PP3`. The dry run of `extract_submit` issues judgement requests; the commit refuses an answer with an id that the server never issued for the claim (`422 unknown_judgement_request`).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `83` (now `84`; see "v84" below). `src/claire/store/db.py::_migrate_v83_client_judgement_requests` runs idempotently at each `init_db` call (`PRINCIPLES.md` A3) and needs no operator action. It makes the table `client_judgement_requests (document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE, claim_token TEXT NOT NULL, request_id TEXT NOT NULL, kind TEXT NOT NULL, issued_at REAL NOT NULL, kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE, PRIMARY KEY (document_id, claim_token, request_id))`. The primary key is also the index for the lookup of the ids of one claim. `kind` is one of `CLIENT_JUDGEMENT_REQUEST_KINDS` (`same_entity`, `relationship`, `watch`); the helper checks it, the table has no `CHECK`. `kb_id` is the knowledge base of the document: the account restore (`account_backup._restore_theme`) deletes and restores each table with a `kb_id` column under `PRAGMA foreign_keys=OFF`, thus it also deletes the rows of the documents that it deletes, and its `foreign_key_check` finds no row without its document.
  - **The first form of the table** (the columns of v83 without `kb_id`; it was only on development databases before the account restore audit of `PP3`): the step copies each row whose document exists, with the `kb_id` of the document, into the new table and deletes the old table. A row without its document is a row that the cascade deletes; the log gets their number. While it copies, the old table has the name `client_judgement_requests_v83_first_form` (or `_v83_first_form_<n>` when that name is in use).
  - **A table that is not as expected** is not deleted: a `client_judgement_requests` with other columns gets the name `client_judgement_requests_retired_v83` (or `_retired_v83_<n>`), the log gets a warning, and the step makes a new table.
  - An error in the step does not stop `init_db`: a savepoint puts back the changes of the step, the log gets a warning, and the next `init_db` call does the step again.
- **[code] Helpers** (no commit; the caller owns the transaction): `record_client_judgement_requests(conn, document_id, claim_token, requests, *, now=None) -> int` (`INSERT OR IGNORE` of `(request_id, kind)` pairs, only while `claim_token` is `documents.claim_token`: each insert is one `INSERT ... SELECT ... FROM documents WHERE id=? AND claim_token=?` statement that also takes `kb_id` from the document row; returns the number of new rows), `issued_client_judgement_requests(conn, document_id, claim_token) -> dict[str, str]` (`{request_id: kind}`), `delete_client_judgement_requests(conn, document_id) -> int`.
- **[code] End of a claim.** A document has at most one claim at a time. The rows of a document go when its claim ends: `mark_document_extraction_status(..., clear_claim=True)` and `update_document_content(..., clear_claim=True)` when they change the row, `claim_staged_document` when a new claim starts (an expired lease or a re-extraction), the commit of `submit_client_extraction` (in its transaction), the restage of `restage_existing_source` from the stored text, and the deletion of the document (`ON DELETE CASCADE`). The rows of a lease that expired and that no client claimed again stay until one of these events; no lookup uses them, because the commit checks the claim first.
- **[test]** `tests/test_schema_v83_client_judgement_requests.py`; `tests/test_account_features.py::test_restore_deletes_the_issued_judgement_ids_of_a_document_made_after_the_backup`.

## v84 (API family of an OAuth client)

Basis: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU5` (sign-in of the Flare application). The built-in OAuth server gives tokens for two API families: the MCP resource (`mcp`) and the Mastodon-compatible client API (`mastodon`). Current state: [`FEDERATION.md`](FEDERATION.md) Section 41.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `84` (now `87`; see "v85" to "v87" below). `src/claire/store/db.py::_migrate_v84_oauth_client_api` runs idempotently at each `init_db` call (`PRINCIPLES.md` A3) and needs no operator action. It adds three columns to `oauth_clients`: `api TEXT NOT NULL DEFAULT 'mcp'` (`src/claire/store/db.py::OAUTH_CLIENT_APIS`), `website TEXT`, and `scopes TEXT`. Each row that exists is a client of `/oauth/register` and gets `api` = `mcp`. No row and no other column changes.
- **[code] No change of `oauth_codes` and `oauth_tokens`.** The audience of a code and of a token is the column `resource` of v64: `{origin}/mcp`, or `{origin}/api/mastodon` (`src/claire/api/mastodon_api/scopes.py::api_resource`). The columns `scope` and `granted_scope` of a token of the second audience have the scope names of that API. Such a token has `expires_at` = `src/claire/store/db.py::OAUTH_NO_EXPIRY` and no `refresh_token` (`src/claire/store/db.py::create_oauth_application_token`). A code of an application without PKCE has an empty `code_challenge`.
- **[code] Helpers**: `src/claire/store/db.py::register_oauth_application`, `src/claire/store/db.py::read_oauth_access_token`.
- **[test]** `tests/test_mastodon_api.py::test_schema_steps_of_the_unit`.

## v85 (worldview of entities and propositions)

Basis: [`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) Sections 4, 6, and 15, unit `UW1`. Only an entity and a proposition have a worldview (`real`, `fictional`, or not judged). A document and a personal knowledge base have none.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `85` (now `87`; see "v86" and "v87" below). `src/claire/store/db.py::_migrate_v85_unit_worldview` runs idempotently at each `init_db` call (`PRINCIPLES.md` A3) and needs no operator action:
  - **Worldview columns.** `entities`, `propositions`, `proposition_evidence`, and `relations` get `worldview TEXT CHECK (worldview IN ('real', 'fictional'))`. `NULL` is "not judged". Each row that exists is not judged after the step. The value `mixed` is refused by the check.
  - **No worldview of a document.** The step drops `documents.worldview_hint` with all its values (`real`, `fictional`, `mixed`). An index of `documents`, a view, or a trigger whose SQL names the column stops `DROP COLUMN`, thus the step drops each such object first and writes a warning to the log. When the drop fails with a database error, the column stays, the log gets a warning, and the next `init_db` call tries again; the start continues.
  - **No worldview of a personal knowledge base.** `knowledge_bases.effective_knowledge_type` becomes `NULL` for each personal knowledge base (`is_personal = 1`): the promotion to `fictional` of v65 is undone. A shared knowledge base keeps its value (equal to `knowledge_type`).
  - **Kept tables.** `kb_worldview_overrides` stays: its only writer is the administrator override of the knowledge type of a shared knowledge base (`KnowledgeBaseManager.update_kb`), which stays. The document worldview had no audit row, thus design Section 15 step 4 removes no row. `kb_document_matches` stays: it serves the routing of a document to themes.
- **[code]** The step v65 changed with this version (see the note in "v65"). A new database gets the four columns from `SCHEMA` and has no `documents.worldview_hint`, thus a new database and a migrated database have the same columns.
- **[code] Store functions** (`src/claire/store/db.py`; no other value than `'real'`, `'fictional'`, or `None` is accepted, else `ValueError`):
  - `upsert_entity` writes `Entity.worldview`. On conflict the row keeps its worldview when it has one (`COALESCE(entities.worldview, excluded.worldview)`): the first judgement of an entity stays (U8).
  - `add_proposition_evidence(..., worldview=None)` writes the judgement of the document of the row (U6). An evidence row that exists and is not judged takes the given value; a judged row keeps its value.
  - `sync_proposition_worldview(conn, proposition_ids, *, commit=False)` computes `propositions.worldview` from the evidence rows (U7: `real` when one row is `real`, else `fictional` when one row is `fictional`, else `NULL`) and `relations.worldview` of the triple from its active propositions with the same precedence. A proposition without an evidence row and a `rule_inferred` proposition keep their value. `add_proposition_evidence`, `upsert_proposition`, `upsert_relation`, and `_cleanup_document_proposition_evidence` (the removal or the regeneration of a document) call it. After the cleanup, a proposition that stays without an evidence row and that is not `rule_inferred` is not judged.
  - `upsert_proposition(..., worldview=None)`: the direct value of a proposition without an evidence row (while it is not judged), or the value of the inference rule for a `rule_inferred` proposition. The worldview is not a part of the proposition ID.
  - `upsert_relation(..., worldview=None)` gives the judgement of the call to the evidence rows that it adds (origin `asserted` or `cross_linked`) or to the proposition (origin `rule_inferred`). `_sync_relation_from_active_propositions` also syncs `relations.worldview`.
  - `Entity.worldview` and `Relation.worldview` (`src/claire/ontology/base.py`) are `str | None`.
  - Removed: `set_document_worldview_hint`, and the column `worldview_hint` of `documents_timeline` (in `db.py` and `queries.py`) and of `document_detail`.
- **[code] Inference** (`src/claire/store/inference.py`, design Section 8): a symmetric proposition takes the summary worldview of the asserted and cross-linked propositions that it mirrors; a transitive proposition is `fictional` when one premise is `fictional`, not judged when no premise is `fictional` and one is not judged, else `real` (`src/claire/ontology/inference.py::transitive_worldview`); `reconcile_kb` gives the current value to the inferred propositions that exist. `detect_and_tag_contradictions` compares only propositions with the same effective worldview (U9: a not-judged proposition of a shared knowledge base has the knowledge type; in a personal knowledge base it is compared only with not-judged propositions).
- **[code]** `src/claire/collaboration/worldview.py` gives the API of the worldview: `kb_knowledge_type` (`None` for a personal knowledge base), `effective_unit_worldview` (U9), `merged_entity_worldview` (I1: `real` and `fictional` raise `ValueError`), `entity_is_mixed` and `mixed_entity_ids` (U5, derived), `document_statement_counts`, `project_extraction_for_real`, `stamp_unjudged_units`, `check_shared_transfer`, and the administrator override helpers.
- **[test]** `tests/test_schema_v86_unit_worldview.py`, `tests/test_worldview_core.py`.

## v86 (reputation without the fiction share)

Basis: [`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) Section 11, units `UW1` and `UW3`. The level of an account reads only the approval rate; the campaign is removed.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `86` (now `87`; see "v87" below). `src/claire/store/db.py::_migrate_v86_reputation_without_fiction` runs idempotently at each `init_db` call (`PRINCIPLES.md` A3) and needs no operator action:
  - `account_reputation` loses `fiction_share`, `fiction_like_documents`, and `campaign_day` (the day of the last standing message of the campaign). SQLite builds the table again for each `DROP COLUMN`: each row and each other column stays. The drop has the same error rule as the drop of v85.
  - `server_settings` loses the rows `reputation_fiction_share_limited` and `reputation_fiction_share_low`. The other reputation settings stay.
- **[code]** The v28 DDL of `account_reputation` is now `(account_id, level, approval_rate, decisions, computed_at)`, and the step v28 no longer adds `campaign_day`. `src/claire/store/kb_collab.py::save_reputation` writes these five columns.
- **[test]** `tests/test_schema_v86_unit_worldview.py` (a version 84 database with the fiction columns, `campaign_day`, and the two settings; a second start changes nothing; a new database has the same columns).

## v87 (a signature for each knowledge type)

Basis: [`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) Section 10, unit `UW3`. A personal knowledge base can be a member of themes of the two knowledge types: the `real` judgement reads its units that are not `fictional`, and the `fictional` judgement reads its `fictional` units. Thus it can have one signature of each type. The key of `kb_signatures` with two columns is an agent choice; the design does not name a schema. Current state of the themes: [`THEMES.md`](THEMES.md) Section 4.9.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `87` (now `88`; see "v88" below). `src/claire/store/db.py::_migrate_v87_signature_per_knowledge_type` runs at each `init_db` call (`PRINCIPLES.md` A3), changes data only while `kb_signatures` has the old key `kb_id`, and needs no operator action:
  - `kb_signatures` is built again with the key `(kb_id, knowledge_type)` and `CHECK (knowledge_type IN ('real', 'fictional'))`. A signature is a cache that each theme judgement run computes again. The rows of the shared knowledge bases stay. The rows of the personal knowledge bases go (the old model computed them from the worldview of the whole knowledge base), and so do rows of a knowledge base that does not exist and rows with another knowledge type value.
  - Each computed membership of a personal knowledge base in a `fictional` theme goes (`theme_knowledge_bases` with `pinned = 0` and `excluded = 0`): the old model made it from the worldview of the whole knowledge base, and after v85 no unit of a personal knowledge base is judged. A pinned or an excluded row stays. A computed membership in a `real` theme stays until the next run computes it again (shared knowledge base design Section 8.2 rule 6).
  - The row `theme_judgement_last_run` of `server_settings` goes, thus the next service cycle starts a theme judgement run (`run_theme_judgement_if_due`), which computes the signatures of the personal knowledge bases.
  - The three changes are one savepoint. When a database error occurs, nothing changes, the log gets a warning, the start continues, and the next `init_db` call tries again. Until then the theme judgement run fails at the write of a signature (`ON CONFLICT(kb_id, knowledge_type)` needs the new key).
- **[code]** The v28 DDL of `kb_signatures` has the new key, thus a new database and a migrated database have the same table. `src/claire/store/themes.py::save_signature` writes one row for each knowledge base and knowledge type; `delete_signature` deletes each row of a knowledge base; `load_signatures` gives one row for each knowledge base and knowledge type (a caller that keys the rows by `kb_id` reads a shared knowledge base, which has one row).
- **[test]** `tests/test_schema_v87_signature_per_knowledge_type.py` (a version 86 database with signature rows of a shared and a personal knowledge base and computed and pinned memberships; a second start changes nothing; a new database has the same table).

## v88 (worldview provenance and dispute tracking)

Basis: [`WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md`](../design/WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md). Adds provenance (`worldview_source`) and cross-document dispute flags (`worldview_disputed`) so human curation persists cleanly across re-extractions and surfaces conflicts for review.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `88` (now `89`; see "v89" below). `src/claire/store/db.py::_migrate_v88_worldview_curation_and_dispute` runs idempotently at each `init_db` call (`PRINCIPLES.md` A3):
  - Adds `worldview_source TEXT CHECK (worldview_source IN ('extracted', 'llm_judged', 'human_curated'))` to `entities`, `propositions`, and `proposition_evidence`.
  - Adds `worldview_disputed INTEGER NOT NULL DEFAULT 0` to `propositions` and backfills `worldview_disputed = 1` where active evidence rows disagree (`real` vs `fictional`) and `COALESCE(worldview_source, '') != 'human_curated'`.
  - `src/claire/store/db.py::sync_proposition_worldview` sets `worldview_disputed` and computes `worldview_source` (`human_curated` > `extracted` > `llm_judged`), preserving `human_curated` decisions on `entities`, `propositions`, and `proposition_evidence`.
- **[code]** `src/claire/collaboration/worldview.py::set_entity_worldview` and `src/claire/collaboration/worldview.py::set_proposition_worldview` persist `worldview_source = 'human_curated'`, clear `worldview_disputed = 0` on curated propositions, strip `wd:Q...` identifiers on `fictional` curation (`I2`), refresh relation worldviews, and revalidate cross-layer bridges (`layer_bridges.on_worldview_changed`).
- **[test]** `tests/test_worldview_api_mcp.py`.

## v89 (digests of session tokens and the end of the tokens of the Mastodon-compatible client API)

Basis: security review of 2026-12-14, items AUTH-4 (a session token was stored in clear text and a password session had no absolute end) and AUTH-2 (a token of the Mastodon-compatible client API had no end). No table and no column changes.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` is `89`. `src/claire/store/db.py::_migrate_v89_session_token_digests` runs idempotently at each `init_db` call (`PRINCIPLES.md` A3) and needs no operator action:
  - `src/claire/store/db.py::hash_stored_session_tokens`: each `auth_sessions.session_token` and `nonce` without the prefix `sha256:` becomes `src/claire/store/db.py::hash_session_token` of its value (`sha256:` and the SHA-256 hex digest). A browser keeps its cookie: the session check hashes the cookie value, so each session stays valid. A `session_token` that is `NULL` stays `NULL`.
  - A session row without `created_at` gets the time of the step, so the absolute maximum age (`src/claire/store/db.py::SESSION_ABSOLUTE_MAX_AGE`, 30 days) counts from the upgrade for such a row.
  - Each `oauth_tokens` row with `expires_at` = `src/claire/store/db.py::OAUTH_NO_EXPIRY` (a token of the Mastodon-compatible client API before v89) gets `created_at + OAUTH_APPLICATION_TOKEN_TTL` (365 days).
  - The changes are one savepoint. A database error rolls back the step, writes a warning, and the start continues; the next `init_db` call tries again.
- **[code]** The writers and readers use the digest: `src/claire/store/accounts.py::create_account_session` (the `nonce` of a new row is the digest of its token), `src/claire/store/accounts.py::validate_session_binding`, `src/claire/store/accounts.py::mark_session_authenticated`, `src/claire/store/accounts.py::session_nonce`, `src/claire/store/accounts.py::delete_session`, `src/claire/store/accounts.py::revoke_other_sessions`, `src/claire/store/db.py::create_session`, `src/claire/store/db.py::exchange_session_token`, and `src/claire/store/db.py::validate_session_scope`. The audit identifier of a session (`src/claire/store/db.py::session_credential_id`) is the first 16 hex characters of the digest of the original nonce, the same value as before v89, so `push_subscriptions.session_ref` (client.db) stays valid. auth.db v12 changes `idp_sessions.session_nonce` with the same function (section "별도 저장소: `data/auth/auth.db`").
- **[code]** The absolute maximum age: `src/claire/store/accounts.py::validate_session_binding` and `src/claire/store/db.py::validate_session_scope` refuse a session older than `created_at + SESSION_ABSOLUTE_MAX_AGE`, and their sliding renewal does not go past that time. A row without `created_at` is refused. The maximum age of a session from an IdP sign-in (v58) stays.
- **[code]** Graph bundles do not export `auth_sessions` (v64, `src/claire/ops/graph_bundle.py`). The support bundle reads only `nonce` to count live push subscriptions (`src/claire/ops/support_bundle_notifications.py`).
- **[test]** `tests/test_session_token_digest.py`, `tests/test_oauth_hardening.py`.

## v90 (bilateral seed auto-contribution, excluded KBs, and moderator auto-denials)

Basis: bilateral seed-entity auto-contribution redesign. Replaces legacy string-only `seed_entities` and cosine `seed_match_threshold` with canonical structured seed entities (`{"type", "name", "norm_name", "aliases"}`) resolved from the entity pool in DB, user seed selections, per-KB exclusions, and moderator private auto-contribution denials.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` is `90`. `src/claire/store/db.py::_migrate_v90_bilateral_seed_auto_contribution` runs idempotently at each `init_db` call (`PRINCIPLES.md` A3):
  - Creates `kb_auto_rule_seeds (account_id, entity_type, entity_name, norm_name, aliases, PRIMARY KEY (account_id, entity_type, norm_name))` with cascade delete from `kb_auto_rules(account_id)`.
  - Creates `kb_auto_rule_excluded_kbs (account_id, kb_id, created_at, PRIMARY KEY (account_id, kb_id))` with cascade deletes from `kb_auto_rules(account_id)` and `knowledge_bases(id)`.
  - Creates `kb_auto_contribution_denials (kb_id, account_id, denied_by_account_id, created_at, PRIMARY KEY (kb_id, account_id))` with cascade deletes from `knowledge_bases(id)` and `accounts(id)` and index `idx_kb_auto_contribution_denials_account(account_id)`.
  - When upgrading an existing database (`existing_ver is not None and existing_ver < 90`), clears legacy string `knowledge_bases.seed_entities = '[]'`, pauses existing rules (`kb_auto_rules.state = 'paused'`), and removes `server_settings.key = 'seed_match_threshold'`.
- **[test]** `tests/test_auto_contribution.py`, `tests/test_schema_v28.py`.

## v91 (`accounts.hide_collections`)

Basis: [`USER_HOME_CONNECTIONS_DESIGN.md`](../design/USER_HOME_CONNECTIONS_DESIGN.md) `UC-D2`. Replaces unconditional `RD9` collection hiding with per-account `accounts.hide_collections` (`0` = visible, `1` = `totalItems`-only).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `91` (now `92`; see "v92" below). `src/claire/store/db.py::_migrate_v91_hide_collections` runs idempotently on `init_db` (`PRINCIPLES.md` A3) and adds `accounts.hide_collections INTEGER NOT NULL DEFAULT 0`.

## v92 (FEP-22cd remote rendition translations)

Basis: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU6` (`2026-12-16`). Stores language metadata, FEP-22cd translation manifests, and probed `claire:RenditionBodyTranslation` copies for cached remote renditions.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `92` (now `93`; see "v93" below). `src/claire/store/db.py::_migrate_v92_fep22cd_remote_renditions` invokes `src/claire/federation/remote_renditions.py::ensure_schema` idempotently on `init_db` (`PRINCIPLES.md` A3):
  - Adds `language TEXT` and `translations_manifest_json TEXT NOT NULL DEFAULT '[]'` to `remote_renditions`.
  - Creates `remote_rendition_translations (iri, target_language, body_hash, source_updated, translator_iri, name, summary, body_html, fetched_at, PRIMARY KEY (iri, target_language))` and trigger `remote_renditions_delete_translations` (`AFTER DELETE ON remote_renditions`) so cached translations are deleted whenever the parent `remote_renditions` row is removed (and invalidated in `src/claire/federation/remote_renditions.py::record_result` / `src/claire/federation/remote_renditions.py::get_translation` when `body_hash` changes).
- **[test]** `tests/test_schema_v92_fep22cd.py`, `tests/test_remote_renditions.py`, `tests/test_fep22cd_translations.py`.

## v93 (server_settings.public_crawling)

Basis: retirement of the four public crawling environment variables (`CLAIRE_ROBOTS_POLICY`, `CLAIRE_BLOCK_AI_CRAWLERS`, `CLAIRE_SITEMAP_ENABLED`, `CLAIRE_SITEMAP_CACHE_TTL`; [`ENVIRONMENT_VARIABLES.md`](ENVIRONMENT_VARIABLES.md) §2.12.1) so `claire.db` `server_settings.public_crawling` is the sole runtime authority ([`PUBLIC_SITE.md`](PUBLIC_SITE.md) §3–§4).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `93` (now `94`; see "v94" below). `src/claire/store/db.py::_migrate_v93_public_crawling_settings` runs idempotently at each `init_db` call (`PRINCIPLES.md` A3):
  - When `server_settings` exists, runs `INSERT OR IGNORE INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, NULL)` with `key = 'public_crawling'` and `src/claire/store/public_crawling.py::INITIAL_CONFIG` (`robots_policy="public"`, `block_ai_crawlers=True`, `sitemap_enabled=True`, `sitemap_cache_ttl=900`, `custom_rules=""`).
  - Never reads environment variables (`CLAIRE_ROBOTS_POLICY` etc.) and preserves any existing `public_crawling` row untouched.
- **[code]** `src/claire/store/public_crawling.py::load_public_crawling_config` returns `None` when the DB file is absent, `server_settings` is missing, the `public_crawling` row is absent, or the stored JSON/fields fail validation (no env fallback), causing `/robots.txt` to return `User-agent: *\nDisallow: /\n`, `/sitemap.xml` to return `404`, and `/admin/server` `#server-crawling` to display `[data-crawling-unset]`.
- **[test]** `tests/test_public_crawling_settings.py`, `tests/test_crawling_and_sitemap.py`, `e2e/public_crawling.spec.js`.

## v94 (read-only lock of a moved portable account)

Basis: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU7` (`2026-12-17`). Current state: [`FEDERATION.md`](FEDERATION.md) §43.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `94` (now `95`; see "v95" below). `src/claire/store/db.py::_migrate_v94_moved_locked` runs idempotently at each `init_db` call (`PRINCIPLES.md` A3) and adds `accounts.moved_locked INTEGER NOT NULL DEFAULT 0` when absent (`0` = unlocked, `1` = read-only lock after outbound `Move`). Existing accounts keep `0`.
- **[code]** `src/claire/store/accounts.py::Account`, `src/claire/store/accounts.py::AccountStore`, and `src/claire/store/accounts.py::AccountStore.set_portable_identity` persist `moved_locked` alongside `moved_to_iri`. `src/claire/federation/portable_migration.py::initiate_move` sets `moved_locked` (default `True` via `lock_after_move`), and `src/claire/federation/portable_migration.py::unlock_moved_account` clears both `moved_locked` and `moved_to_iri` via step-up authenticated `POST /api/account/federation/portable/unlock`.
- **[test]** `tests/test_schema_v94_fnu7.py`, `tests/test_federation_portable_migration.py`.

## v95 (strip `heatmap_matrix` from `documents.meta`)

Basis: removal of the Heatmap Matrix feature and its owner confirmation/purge lifecycle ([`GRAPH_BUNDLE_REVIEW.md`](GRAPH_BUNDLE_REVIEW.md) §3, [`WEBUI.md`](WEBUI.md) §8).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `95` (now `96`; see "v96" below). `src/claire/store/db.py::_migrate_v95_strip_heatmap_matrix` runs idempotently at each `init_db` call (`PRINCIPLES.md` A3) and needs no operator action:
  - When `documents` exists, selects rows matching `WHERE meta LIKE '%"heatmap_matrix"%'`, parses JSON `meta`, removes `"heatmap_matrix"`, and writes back `documents.meta` while preserving `resolution_log` and all other keys.
  - Drops no tables and changes no columns.
- **[test]** `tests/test_schema_v95_strip_heatmap_matrix.py`, `tests/test_schema_v94_fnu7.py`.

## v96 (`contradiction_groups` and `contradiction_group_members`)

Basis: separation of logical conflicts (`conflict`: `asymmetric_reciprocal`, `disjoint_relation`, `exclusive_temporal`, minimal-witness `acyclic_cycle`) from pattern-grouped type-rule mismatches (`schema_mismatch`: `disjoint_domain_range`), with persisted witness chains and resolution hints for the Contradiction Audit workspace (`GET /api/v1/kbs/{kb}/contradictions`).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `96` (now `97`; see "v97" below). `src/claire/store/db.py::_migrate_v96_contradiction_groups` runs idempotently on every `init_db` call (`PRINCIPLES.md` A3) and adds:
  - Table `contradiction_groups (group_id TEXT PRIMARY KEY, kb_id INTEGER NOT NULL, category TEXT NOT NULL CHECK (category IN ('conflict', 'schema_mismatch')), kind TEXT NOT NULL, severity TEXT NOT NULL, title TEXT NOT NULL, reason TEXT NOT NULL, witness_json TEXT NOT NULL, resolution_hint TEXT NOT NULL, proposition_count INTEGER NOT NULL, updated_at REAL NOT NULL)` and index `idx_contradiction_groups_kb(kb_id, category, kind)`.
  - Table `contradiction_group_members (group_id TEXT NOT NULL, proposition_id TEXT NOT NULL, kb_id INTEGER NOT NULL, role TEXT NOT NULL DEFAULT '', step_order INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (group_id, proposition_id))` and indexes `idx_contradiction_group_members_kb(kb_id, group_id)` and `idx_contradiction_group_members_prop(kb_id, proposition_id)`.
- **[code]** `src/claire/store/db.py::replace_kb_contradiction_groups` replaces persisted groups atomically for a single `kb_id` when `src/claire/store/inference.py::detect_and_tag_contradictions` runs (respecting `dry_run` and clearing stale rows for that `kb_id`). `propositions.contradiction_group_id` remains populated for backward compatibility, preferring `conflict` over `schema_mismatch`.
- **[test]** `tests/test_tbox_inference_ingest.py`, `tests/test_tbox_api_mcp_queries.py`, `tests/test_tbox_resolver.py`, `tests/test_schema_v95_strip_heatmap_matrix.py`.

## v97 (historical: `accounts.ui_theme` and `server_settings.default_ui_theme`)

Basis: moving UI style selection from environment variables to Web UI controls (server administrator default on `/admin/server` and per-user selection on `/account/profile`). Replaced in v98 by `accounts.ui_style` and `server_settings.default_ui_style` ([`UI_STYLES.md`](UI_STYLES.md)).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `97` (now `98`; see "v98" below). `src/claire/store/db.py::_migrate_v97_account_ui_theme` remains idempotent in the migration chain on every `init_db` call (`PRINCIPLES.md` A3) and adds historical `accounts.ui_theme TEXT` via `_ensure_column` (`NULL` means follow the server default). Existing accounts keep `NULL`.
- **[code]** Historically, the server default was stored in `server_settings` under key `default_ui_theme`; v98 copies that value to `default_ui_style`.

## v98 (`accounts.ui_style` and `server_settings.default_ui_style`)

Basis: renaming the pluggable CSS override feature from "UI Theme Pack" to "UI Style" to avoid confusion with domain `theme` (knowledge-base group) and `colorScheme` (`light`/`dark`) ([`UI_STYLES.md`](UI_STYLES.md)).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `98` (now `99`; see "v99" below). `src/claire/store/db.py::_migrate_v98_account_ui_style` runs idempotently on every `init_db` call (`PRINCIPLES.md` A3):
  - Adds `accounts.ui_style TEXT` via `_ensure_column` (`NULL` means follow the server default).
  - When legacy column `accounts.ui_theme` exists, copies values with `UPDATE accounts SET ui_style = ui_theme WHERE ui_style IS NULL AND ui_theme IS NOT NULL`.
  - When `server_settings` exists and key `default_ui_style` is absent while `default_ui_theme` exists, copies `value`, `updated_at`, and `updated_by` to `default_ui_style`.
- **[code]** The server default UI style is stored in `server_settings` under key `default_ui_style` (`src/claire/accounts/ui_style_prefs.py::SERVER_UI_STYLE_KEY`). When the key is absent or invalid, resolution falls back to `"default"`.
- **[code]** `src/claire/store/accounts.py::Account.ui_style` and `src/claire/store/accounts.py::AccountStore.update_ui_style` persist `accounts.ui_style`. `src/claire/accounts/ui_style_prefs.py::resolve_effective_ui_style` resolves the active UI style for signed-in and anonymous requests.
- **[test]** `tests/test_ui_styles.py`, `tests/test_ui_style_web_routes.py`, `tests/test_sealed_prep_contracts.py`.

## v99 (Prose language columns: `documents.summary_lang`, `documents.detail_lang`, `document_renditions.language`)

Basis: [`UNIFIED_PROSE_PRESENTATION_AND_LANG_DETECTION_DESIGN.md`](../design/UNIFIED_PROSE_PRESENTATION_AND_LANG_DETECTION_DESIGN.md) §3.2 (`D3`). Stores independently detected or resolved BCP-47 language tags for document summaries, primary rendered details, and additional renditions without backfilling existing rows.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` was `99` (now `100`; see "v100" below). `src/claire/store/db.py::_migrate_v99_prose_language_columns` runs idempotently on every `init_db` call (`PRINCIPLES.md` A3) and adds nullable columns via `_ensure_column`:
  - `documents.summary_lang TEXT`
  - `documents.detail_lang TEXT`
  - `document_renditions.language TEXT`
- **[code]** Zero backfill: existing rows with `NULL` language columns remain `NULL`; read queries (`src/claire/store/queries.py::_doc_language_fields`) never call `detect_language` and never guess `"ko"`.
- **[code]** Mechanical zero-LLM language detection (`src/claire/translation/detect.py::detect_language`, `py3langid>=0.4.0`) populates these columns on new ingest, client extraction, summary backfill, `regenerate_components`, and `store_additional` calls.
- **[test]** `tests/test_language_detect.py`, `tests/test_lang_propagation_and_no_backfill.py`.

## `client.db` v27 (Curated Lists, Saved Social Views, and Timeline Hashtags)

Basis: User Home ActivityPub sidebar revamp ([`FEDERATION.md`](FEDERATION.md) §44). `claire.db` stays at v98; only `client.db` increments from v26 to v27.

- **[code]** `src/claire/store/client_db.py::CLIENT_SCHEMA_VERSION` was `27` (now `28`; see "`client.db` v28" below). `src/claire/store/client_db.py::_migrate_v27` runs idempotently at each `init_client_db` call (`PRINCIPLES.md` A3):
  - Calls `src/claire/store/federation_lists.py::ensure_schema` to create `federation_lists`, `federation_list_members`, and `federation_saved_views` with account indexes.
  - Adds `federation_timeline_items.tags_json TEXT NOT NULL DEFAULT '[]'` when absent and backfills existing rows from `federation_notes.tags_json` and `src/claire/store/federation_client.py::extract_html_hashtags`.
- **[code]** `src/claire/store/client_db.py::purge_account` deletes rows from `federation_list_members`, `federation_lists`, and `federation_saved_views` for the purged account. `src/claire/federation/server_purge.py::suspend_cleanup` and `src/claire/federation/server_purge.py::purge_server` remove matching remote actor memberships and actor saved views.
- **[test]** `tests/test_federation_lists.py`, `tests/test_client_db.py`, `tests/test_sealed_prep_contracts.py`.

## `client.db` v28 (`feed_items.language`)

Basis: [`UNIFIED_PROSE_PRESENTATION_AND_LANG_DETECTION_DESIGN.md`](../design/UNIFIED_PROSE_PRESENTATION_AND_LANG_DETECTION_DESIGN.md) §3.2 (`D3`).

- **[code]** `src/claire/store/client_db.py::CLIENT_SCHEMA_VERSION` is `28`. `src/claire/store/client_db.py::_migrate_v28` runs idempotently at each `init_client_db` call (`PRINCIPLES.md` A3) and adds nullable `feed_items.language TEXT` with zero backfill (existing rows remain `NULL`).
- **[code]** `src/claire/feeds/parse.py::FeedItem` parses explicit RSS/Atom/JSON Feed language tags, and `src/claire/store/feeds.py::store_items` resolves and stores `language` via `src/claire/translation/detect.py::resolve_content_language` (`"language"` is included in `src/claire/store/feeds.py::ITEM_COLUMNS`).
- **[test]** `tests/test_language_detect.py`, `tests/test_lang_propagation_and_no_backfill.py`.

## v100 (Shared KB Cases, Multi-Agent Scribe Identities, and Scribe Federation)

Basis: [`CASE_COLLABORATION_AND_SCRIBE_FEDERATION_DESIGN.md`](../design/CASE_COLLABORATION_AND_SCRIBE_FEDERATION_DESIGN.md). Stores account agent identities, per-Shared-KB opt-in Scribe Federation configuration and irreversible termination timestamps, collaborative cases and linked items, and ActivityPub Scribe timeline posts, rich media assets, and reactions.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` is `100`. `src/claire/store/db.py::_migrate_v100_cases_and_scribe_federation` runs idempotently on every `init_db` call (`PRINCIPLES.md` A3):
  - Adds Shared KB Scribe Federation columns on `knowledge_bases` via `_ensure_column`: `scribe_federation_state` (`TEXT NOT NULL DEFAULT 'disabled' CHECK (scribe_federation_state IN ('disabled', 'active', 'terminated'))`), `scribe_note_visibility` (`TEXT CHECK (scribe_note_visibility IS NULL OR scribe_note_visibility IN ('public', 'unlisted', 'followers', 'kb'))`), `scribe_federation_scope` (`TEXT NOT NULL DEFAULT 'local_only' CHECK (scribe_federation_scope IN ('local_only', 'external_allowed'))`), `scribe_terminated_at` (`REAL`), and `scribe_terminated_by_account_id` (`INTEGER REFERENCES accounts(id) ON DELETE SET NULL`).
  - Adds `kb_contributions.case_public_id` (`INTEGER`) and index `idx_kb_contributions_case`.
  - Creates tables `kb_cases`, `kb_case_items`, `agent_identities`, `scribe_timeline_entries`, `scribe_reactions`, `scribe_media_assets`, `scriptorium_posts`, and `scribe_followers` with their indexes (`idx_kb_cases_kb`, `idx_kb_case_items_case`, `idx_agent_identities_owner`, `idx_scribe_timeline_kb_case`, `idx_scribe_reactions_entry`, `idx_scribe_media_kb_case`, `idx_scriptorium_posts_kb`, `idx_scriptorium_posts_object`, `idx_scribe_followers_actor`).
  - Preserves existing Shared KBs in `'disabled'` state (`scribe_terminated_at IS NULL`) without enabling Scribe Federation automatically.
- **[code]** `src/claire/store/kb_cases.py` implements case/item/agent/timeline storage helpers (`create_case`, `list_cases`, `update_case`, `add_case_item`, `create_agent_identity`, `resolve_agent_for_owner`), and `src/claire/store/actor_keys.py` manages instance-wide `@scriptorium` (`SCRIPTORIUM_ACTOR_ACCOUNT_ID = -1`, `ensure_scriptorium_actor_keys`) and per-agent (`ensure_agent_actor_keys`) ActivityPub keypairs.
- **[test]** `tests/test_cases_and_scribe_store.py`, `tests/test_api_v1_cases_scribe.py`, `tests/test_cases_scribe_api_mcp_parity.py`, `tests/test_scriptorium_and_scribe_federation.py`.

## v101 (에이전트 플러그인 용어 통일: `agent_client` → `agent_plugin`)

기존 `agent_client` 저장값을 `agent_plugin`으로 통일하는 멱등 데이터 마이그레이션이다(`PRINCIPLES.md` A3).

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION`은 v101을 거쳐 v102로 올라갔다. `src/claire/store/db.py::_migrate_v101_agent_plugin_terminology` runs idempotently on every `init_db` call:
  - Updates `extractions.provider` from `'agent_client'` to `'agent_plugin'`.
  - Updates JSON fields `extraction_origin` and `provider` in `extractions.raw_response` from `'agent_client'` to `'agent_plugin'`.
  - Updates JSON fields `extraction_origin` and `lineage.provider` in `documents.meta` from `'agent_client'` to `'agent_plugin'`.
- **[code]** `src/claire/store/db.py::_migrate_v82_agent_relation_confidence` accepts both `'agent_plugin'` and legacy `'agent_client'` (`_V82_AGENT_EXTRACTION_ORIGINS`), and `src/claire/ingest/client_extraction.py` rejects both values as `model` names while writing `'agent_plugin'`.
- **[test]** `tests/test_schema_v101_agent_plugin_migration.py`, `tests/test_sealed_prep_contracts.py`.

## v102 (실시간 다중 에이전트 종합, 실행 가드레일, 이벤트 전달·웹훅)

Basis: Phase 2 multi-agent synthesis rounds, turn-budget/circuit-breaker guardrails, and SSE/inbox/HMAC-webhook case event delivery.

- **[code]** `src/claire/store/db.py::SCHEMA_VERSION` is `102`. `src/claire/store/db.py::_migrate_v102_realtime_collab_synthesis_and_guardrails` runs idempotently on every `init_db` call (`PRINCIPLES.md` A3):
  - Adds execution guardrail columns on `kb_cases` via `_ensure_column`: `breaker_state` (`TEXT NOT NULL DEFAULT 'closed' CHECK (breaker_state IN ('closed', 'open'))`), `breaker_reason` (`TEXT NOT NULL DEFAULT ''`), `breaker_updated_at` (`REAL`), `breaker_updated_by_account_id` (`INTEGER REFERENCES accounts(id) ON DELETE SET NULL`), `turn_budget_limit` (`INTEGER`), and `turns_used` (`INTEGER NOT NULL DEFAULT 0`).
  - Creates tables `case_synthesis_rounds`, `case_synthesis_claims`, `case_events`, `case_event_cursors`, `case_webhooks`, and `case_webhook_deliveries` with their indexes (`idx_case_synthesis_rounds_case`, `idx_case_synthesis_claims_case`, `idx_case_events_kb_id`, `idx_case_events_case_id`, `idx_case_webhooks_kb`, `idx_case_webhook_deliveries_due`, `idx_case_webhook_deliveries_wh`).
- **[code]** `src/claire/store/kb_cases.py` manages synthesis rounds/claims (`create_synthesis_round`, `create_synthesis_claim`), event retention pruning (`CASE_EVENTS_MAX_PER_KB` newest rows per KB excluding active pending/retrying webhook deliveries; 200 newest deliveries per webhook), cursor advances (`ack_case_event_cursor`), and encrypted webhook secrets (`create_case_webhook`, `get_case_webhook_secret_material` via `AES-256-GCM`). `src/claire/store/accounts.py::AccountStore.purge` calls `src/claire/store/kb_cases.py::revoke_agents_for_purged_account` to revoke agents of purged accounts.
- **[test]** `tests/test_schema_v102_collab_synthesis.py`, `tests/test_case_synthesis_service.py`, `tests/test_case_events_delivery.py`, `tests/test_case_webhooks_ssrf.py`, `tests/test_api_v1_phase2_collab.py`.


# 계정 구현 정본 (Accounts Implementation Reference)

확인 기준: 커밋 `e4aa3d10` (2026-12-19; `claire.db` v95, `client.db` v26, `auth.db` v12) 및 통합 콘솔(`/admin/*`·`/settings/*`, `/account/*`, `/moderation/*`) 구현 기준 · 대상 독자: 계정·로그인·자격증명·초대 코드·API 키·관리/설정/중재 화면을 고치거나 확장하는 에이전트 · 설계 배경: [MULTI_ACCOUNT_NAMESPACE_AND_SINGLE_FQDN_DESIGN.md](../design/MULTI_ACCOUNT_NAMESPACE_AND_SINGLE_FQDN_DESIGN.md) §8, §11, §13 (Rev. 2.3), [ADMIN_AND_SETTINGS_PATH_SEPARATION_DESIGN.md](../design/ADMIN_AND_SETTINGS_PATH_SEPARATION_DESIGN.md) (D1–D5), [PER_ACCOUNT_FEATURES_DESIGN.md](../design/PER_ACCOUNT_FEATURES_DESIGN.md) (PA1–PA4), [FEDERATION_GO_LIVE_DESIGN.md](../design/FEDERATION_GO_LIVE_DESIGN.md) §12 (GD4–GD8)

이 문서는 **지금 코드가 무엇을 어디서 어떻게 하는지**를 적는다. 범위는 설계의 P1(싱글 모드 계정 코어), P3(초대 파이프라인, 계정 수명주기, 퇴역 USERNAME 정보 초기화 및 디스크 정리) 및 P4(본인 API 키 관리 `/api/me/provider-keys`)와, 관리자·본인·중재 화면을 `/admin/*`·`/account/*`·`/settings/*`·`/moderation/*`로 나눈 통합 콘솔(§5.9), 계정별 기능(텔레그램 봇, 번들, 백업, §14)이다. 근거 표기는 [PRINCIPLES.md](../PRINCIPLES.md) F1을 따른다.

- **[코드]** 기준 작업 트리의 소스에서 직접 확인한 사실
- **[결정]** 확정 정책
- **[미검증]** 확인하지 못한 것. 사실로 인용하지 않는다

---

## 0. 작업 전에 알아 둘 것

1. **[코드] 계정은 두 DB에 걸친다.** 계정 행과 자격증명의 계정 귀속은 `data/claire.db`(계정 스키마는 v15에서 도입)에, 비밀번호 해시·로그인 실패 기록·감사 기록은 `data/auth/auth.db`에 있다. 두 DB를 한 트랜잭션으로 묶지 않는다. 쓰기 순서는 §5.1에 있다.
2. **[코드] 관리자는 `accounts.id = 1` 하나다.** 상수는 `src/claire/store/db.py`의 `ADMIN_ACCOUNT_ID`이고 `src/claire/store/accounts.py`가 다시 내보낸다. `idx_accounts_single_admin`이 `role='admin'` 행을 하나로 제한한다.
3. **[코드] P1의 기존 자격증명 발급 경로는 모두 관리자 계정으로 기록한다.** `create_session`, `create_oauth_code`, `create_oauth_token`, `approve_oauth_auth_request`(모두 `src/claire/store/db.py`)의 기본값이 `ADMIN_ACCOUNT_ID`다. 수동 상시 토큰 저장소(`api_tokens.json`)는 퇴역하여 `prepare_auth_db` 시 `api_tokens.json.retired`로 보관된다.
4. **[결정] 운영 서버에 접근하지 않는다.** 검증은 개발 모드와 단위 테스트로 한다.

## 1. 파일 지도

| 파일 | 역할 | 주요 기호 |
| :--- | :--- | :--- |
| `src/claire/store/db.py` | v15·v41 스키마와 이관, 기존 자격증명 발급 함수의 계정 기록 | `_migrate_v15_accounts`, `_migrate_v41_username_case_and_rename`, `_check_single_default_theme_per_account`, `_ensure_id_salt`, `ADMIN_ACCOUNT_ID`, `ADMIN_LEGACY_PUBLIC_ID_UNIX_MS` |
| `src/claire/store/accounts.py` | 계정 조회·설정 완료·USERNAME 변경, 수명주기 전이, 세션 발급·검증, 퇴역 이름 정보 초기화, 서버 설정 | `AccountStore`, `Account`, `UsernameChangeResult`, `USERNAME_RENAME_HOLD_SECONDS`, `CredentialBinding`, `CREDENTIAL_ACCEPTING_STATUSES`, `MEMBER_INVITES_SETTING_KEY`, `usernames_by_ids`, `member_invites_enabled`, `set_member_invites_enabled`, `create_account_session`, `validate_session_binding`, `validate_oauth_binding`, `suspend_account`, `resume_account`, `schedule_account_deletion`, `cancel_account_deletion`, `purge_account`, `preview_release_username`, `release_username`, `is_username_unique_violation` |
| `src/claire/store/auth_db.py` | auth.db 스키마(v12), 이메일 검증·저장, scrypt 비밀번호, 초대 영속화, 실패 제한, 감사 기록, Rauthy 퇴역 수렴 | `AUTH_DB_SCHEMA_VERSION`, `AccountEmailRecord`, `EmailValidationError`, `normalize_and_validate_email`, `get_account_email`, `list_account_emails`, `set_account_email`, `delete_account_email`, `retire_rauthy_auth_state`, `connect_auth_db`, `check_password_policy`, `set_password`, `verify_password`, `begin_login_attempt`, `settle_login_success`, `check_login_throttle`, `record_login_failure`, `record_admin_audit`, `SCRYPT_MAX_CONCURRENCY` |
| `src/claire/api/oauth.py`, `src/claire/api/oauth_cimd.py` | 내장 OAuth 2.1 인가 서버(RFC 9728/8414/7591/8707/9207/7009/8628), SSRF 방어 CIMD 메타데이터 조회, `/api/me/oauth/grants` | `build_oauth_routes`, `canonical_mcp_resource`, `normalize_and_validate_resource`, `fetch_cimd_metadata` |
| `src/claire/store/secrets.py` | AES-256-GCM 마스터 키 비밀 서비스 및 HMAC 파생 | `SecretService`, `CLAIRE_SECRET_KEY` |
| `src/claire/store/provider_keys.py` | 멤버 BYOK API 키 암호화 저장소, 시험 호출 검증 | `ProviderKeyMeta`, `ActiveKey`, `put_key`, `load_active_key`, `verify_key`, `delete_key` |
| `src/claire/accounts/username_policy.py` | DB 없이 판정하는 USERNAME 규칙 | `validate_username`, `normalize_username`, `RESERVED_USERNAMES`, `server_reserved_labels`, `UsernameRejected` |
| `src/claire/accounts/kb_access.py` | KB 역할·역량 기반 접근 판정(`personal`·`shared` 경계, `document_merge` 등) | `Actor`, `decide`, `shared_capabilities`, `personal_capability`, `SHARED_CAPABILITIES`, `PERSONAL_CAPABILITIES`, `ROUTE_CAPABILITIES` |
| `src/claire/laboratory/runs.py` | `/laboratory/*` 실행 기록(`lab_runs`, 스키마 v47) 저장·조회·정리 | `RunInProgress`, `LabRun`, `start`, `finish`, `fail`, `get`, `recent`, `delete` |
| `src/claire/accounts/invites.py` | Crockford Base32 8자리 초대 코드 생성, 정규화, 매개변수 유효성 검증 | `InvitationInfo`, `normalize_invite_code`, `validate_invite_code_syntax`, `generate_invite_code`, `validate_invite_params`, `InviteError` |
| `src/claire/core/ids.py` | 시간 정렬 64비트 번호 | `timestamp_id`, `legacy_timestamp_id`, `insert_with_timestamp_id`, `format_public_id`, `parse_public_id` |
| `src/claire/api/principal.py` | 요청 주체 | `Principal`, `ANONYMOUS`, `request_principal`, `has_recent_auth`, `STEP_UP_WINDOW_SECONDS` |
| `src/claire/api/security.py` | 자격증명 검증과 `Principal` 배정, 라우트 접근 규칙, 실패 제한용 클라이언트 IP | `ROUTE_POLICY`, `AuthenticationMiddleware`, `_Credential`, `_bind_account`, `client_ip`, `parse_trusted_proxies` |
| `src/claire/api/oidc.py` | 표준 OIDC 코어 클라이언트, PKCE S256 및 JWK 서명 검증 | `OidcClient`(`refresh` 포함), `generate_pkce_pair`, `verify_pkce`, `ExternalIdentity`, `OidcUnsupportedAlgorithmError`, `OidcInvalidGrantError` |
| `src/claire/api/accounts_routes/` | 계정 라우트(`setup.py`, `login.py`, `admin.py`, `me.py`, `invites.py`, `keys.py`, `server.py`, `idp.py`, IdP 상태 확인 `idp_status.py`), 통합 콘솔(`console.py`, `console_syndication_panels.py`)과 공용 헬퍼(`common.py`) | `build_account_routes`, `prepare_auth_db`, `require_recent_auth`, `same_origin`, `console.routes`, `SETTINGS_ACCOUNT_NOTICE_TEXT`, `build_syndication_section` |
| `src/claire/api/templates/` | `setup.html`, `login.html`, `auth_message.html`(외부 IdP 흐름의 실패 페이지, §10), `idp_signup.html`(IdP 가입 양식 `/auth/oidc/signup`, §10), `console_shell.html`(`/admin/*`·`/account/*`·`/settings/*`·`/moderation/*` 공용 셸), `partials/settings_syndication/*.html`(`/settings/*` 신디케이션 섹션과 `/account/mcp`·`/account/webmcp` 본문) | `$이름` 자리채움(`common.render_template`) |
| `src/bible/static/js/console_account.js` | `/account/profile`의 USERNAME·이메일·표시 이름·프로필 공개 스위치·언어, `/account/security`의 본인 확인·비밀번호·외부 신원, `/account/providers`의 추출 모드·개인 키 양식 (`GET /me`는 `/account/profile`로 가는 302) | `PATCH /api/me`, `POST /api/auth/reauth`, `POST /api/me/password`, `POST /api/me/username`, `POST /api/me/email` 호출 |
| `src/bible/static/js/console_invites.js` | `/account/invites` 화면 컨트롤러(초대 발급, 목록/더 보기, 가입 링크 복사 및 fallback, 즉시 폐기). `/admin/*` 링크·`console_admin.js`·`console.js.admin.*` 없음 | `/api/invites` 호출 |
| `src/bible/static/js/console_admin.js` | `/admin/*` 및 `/moderation/{oversight,themes}` 화면 컨트롤러와 단계 인증 모달. 관리자 섹션 응답에만 싣는다 | `/api/admin/*`, `/api/admin/accounts/email`, `/api/auth/reauth` 호출 |
| `src/bible/static/js/console_kb.js` | `/settings/kb` 및 `/moderation/kb`·`/moderation/kb/{kb_number}` 화면 컨트롤러 | `/kb*`, `/submissions*`, `/api/auto-rule*`, `/api/reputation`, `/api/mutual-collaborations*` 호출 |
| `src/bible/static/js/console_syndication.js` | `/settings/{reader,feeds,tags,rules,opml}`와 `/account/{mcp,webmcp}` 화면 | localStorage 키 `claire_synd_prefs_v2:<storage-key>:t<테마 참조>` |
| `src/bible/static/js/manage_panels.js` | 콘솔(`/admin/*`, `/account/*`, `/settings/*`, `/moderation/*`)이 쓰는 관리 패널. 루트 `/`에는 싣지 않는다 | `window.ClaireManagePanels`(`renderProviderManager`, `renderLimitManager`, `renderThemeManager`) |

## 2. 계정 모델과 상태

**[코드]** 테이블 정의는 `_migrate_v15_accounts`와 `_migrate_v41_username_case_and_rename`에 있다. 열은 설계 §13.1과 같다: `id`, `public_id`(UNIQUE), `username`(NULL 허용, `idx_accounts_username_ci`로 대소문자 비구별 UNIQUE), `role`(`admin`·`member` CHECK), `status`, `display_name`, `profile_public`, `created_at`, `activated_at`, `delete_after`, `updated_at`. v19(`_migrate_v19_account_locale`)가 `locale`(`en`·`ko`·NULL CHECK, NULL은 자동 협상)을 더했다.

| 항목 | 현재 동작 | 근거 |
| :--- | :--- | :--- |
| 상태 값 | `setup_required`, `active`, `suspended`, `deleting`, `purged`를 타입(`AccountStatus`)으로 정의한다. DB는 `status`에 CHECK를 두지 않는다 | [코드] `src/claire/store/accounts.py` |
| 상태 전이 | ① `setup_required → active`: 최초 관리자 설정 완료 시(`complete_setup`)<br>② `active ↔ suspended`: 관리자의 정지 및 재개. 정지 시 세션·API 토큰·OAuth 토큰이 즉시 거부된다. IdP 가입으로 만든 계정은 IdP 상태 확인도 정지하고(`account.suspend_idp`), 그 정지는 그 사람이 IdP로 다시 로그인하면 풀린다(`account.resume_idp`, §10 "IdP 상태 확인"). 관리자가 한 정지는 IdP 로그인으로 풀리지 않는다<br>③ `active / suspended → deleting`: 계정 삭제 예약(`delete_after` 유예 시각 설정)<br>④ `deleting → active`: 삭제 예약 취소(`cancel_account_deletion`)<br>⑤ `deleting / suspended → purged`: 계정 영구 소각(`purge_account`). DB 행 cascade 삭제 및 참조 카운트 0 디스크 산출물 GC. USERNAME은 `username_tombstones`에 퇴역 기록 | [코드] `AccountStore`, `tests/test_username_release.py` |
| 자격증명을 받는 상태 | `setup_required`, `active`(`CREDENTIAL_ACCEPTING_STATUSES`). 그 밖의 상태(`suspended`, `deleting`, `purged`)이거나 계정 행이 없으면 자격증명을 "없는 자격증명"과 똑같이 다루어 접근을 즉시 차단하고 토큰 갱신을 거부한다 | [코드] `_bind_account`, `tests/test_principal.py`, `tests/test_token_oauth_mcp_isolation.py` |
| USERNAME 변경과 NULL 방지 | v41(`_migrate_v41_username_case_and_rename`)부터 `accounts_username_immutable`을 제거하고 `accounts_username_not_null` 트리거(`OLD.username IS NOT NULL AND NEW.username IS NULL`만 `ABORT`)와 대소문자 비구별 유니크 인덱스 `idx_accounts_username_ci`를 쓴다. 활성 계정은 `POST /api/me/username`(단계 인증 필수)로 USERNAME을 바꿀 수 있다 | [코드] `tests/test_schema_v15.py`, `tests/test_schema_v41.py`, `tests/test_account_store.py` |
| 표시 이름 | 64자 이하, 유니코드 범주 `Cc`·`Cf`·`Zl`·`Zp` 문자 거부, 앞뒤 공백을 자르지 않는다 | [코드] `common.validate_display_name` |
| `public_id` | 관리자 행은 `legacy_timestamp_id("accounts", unix_ms=ADMIN_LEGACY_PUBLIC_ID_UNIX_MS, row_id=1)`. 상수는 2026-11-02T00:00Z의 밀리초다. JSON에서는 10진 문자열이다 | [코드] [결정] 설계 §16.3 (c) |
| `id_salt` | `server_settings.id_salt`(32바이트 hex)가 없을 때만 만든다. 길이가 다르거나 hex가 아니면 이관이 실패한다 | [코드] `_ensure_id_salt` |
| v14 `users` | 그대로 두고 쓰지 않는다 | [코드] `tests/test_schema_v15.py` |

### 2.1 Server mode and the configuration of a new server

- **[code] Storage**: `server_settings.mode` in `claire.db` (`AccountStore.server_mode`). A database with no row is a single mode server.
- **[code] [decision] A new server starts in network mode**: the run of `claire migrate` that makes the database file writes `mode = network` and the server tier `none` (`src/claire/accounts/new_server.py::configure_new_server`, `src/claire/cli.py::cmd_migrate`; `cb-manuscript install` runs it). Both values are stored rows, thus `/admin/server` shows them and the readiness checks G1–G9 pass after the administrator setup. A database that was there keeps its mode: a server from before this rule stays in single mode.
- **[code] Requirement**: network mode in production needs the usercontent host (N5, check G4). `claire migrate` makes no database for a new production server without `CLAIRE_USERCONTENT_FQDN` (exit code 1); `cb-manuscript preflight` and `install` give the same refusal before the image build. A database that this process did not make is not checked.
- **[code] Change after the deployment**: the server administrator changes the mode on `/admin/server` (`POST /api/admin/server/mode`, recent authentication). To single mode: no member account in the status `invited`, `active`, or `suspended`. To network mode: all readiness checks pass.
- **[code]** A new database that a different entry makes (`dbm.init_db` without `claire migrate`, for example `uv run claire serve-api` on an empty development folder, or a test) has no mode row and is in single mode.
- Tests: `tests/test_new_server_mode.py`, `tests/test_cb_manuscript.py`.

## 3. USERNAME 규칙

**[코드]** `validate_username`(`src/claire/accounts/username_policy.py`)이 아래 순서로 판정하고, 입력한 대소문자를 보존한 이름을 반환하거나 `UsernameRejected(reason)`를 낸다. DB·조회·로그인·유일성·예약어 검사는 ASCII 소문자 정규화 값으로 대소문자 구별 없이 처리한다.

1. **정규화**: 비ASCII가 하나라도 있으면 소문자 변환 **전에** `syntax`로 거부한다(`"K".lower() == "k"` 같은 접힘 방지). 비교용으로 `lower()`를 계산하며 공백을 자르지 않는다. DB에는 사용자가 입력한 원문 대소문자 표기를 저장하고, `/@{username}/...` 라우팅도 대소문자만 다른 요청을 리디렉트하지 않고 `200 OK`로 직접 응답한다(끝 슬래시 누락만 308).
2. **문법**: 원문에 대해 `^[A-Za-z][A-Za-z0-9_]{2,29}$`를 `fullmatch`로 검사하고, `__`이 있거나 `_`로 끝나면 `syntax`.
3. **예약 이름**: 소문자 정규화 값이 `RESERVED_USERNAMES`(설계 §8.1-2 목록에 콘솔·기능 경로용 `settings`, `moderation`, `account`, `directory`(2026-11-22), `syndication`, `prototype`, `clients`와 연합·인증용 이름 21개를 더한 것, `tests/test_username_policy.py`가 정확히 비교)와 일치하면 `reserved`. `settings`, `moderation`, `syndication`, `prototype`, `clients`는 루트 고유 기능 경로(`/settings/*`, `/moderation/*`, `/syndication`, 옛 `/prototype/syndication`, 예비 `clients` 경로)와 겹치지 않게 하려고 유지 예약한다(콘솔 설계 D1, `AED3-rev`). 연합·인증용 이름은 `inbox`, `outbox`, `actor`, `actors`, `ap`, `fedify`, `federation`, `nodeinfo`, `oauth`, `auth`, `followers`, `following`, `shared_inbox`, `sharedinbox`, `webfinger`, `idp`, `oidc`, `openid`, `activitypub`, `wellknown`, `well_known`이다. 연합 프로토콜 끝점 이름을 핸들로 사칭하지 못하게 하려고 예약한다(§13).
4. **예약 조각**: 소문자 정규화 값을 `_`와 숫자로 나눈 조각 중 하나가 예약 이름이거나 `admin`으로 시작하면 `reserved`. `admin1`, `Kim_Admin`은 막히고 `Badminton`은 통과한다. [결정] 이 규칙은 관리자 사칭 피싱을 막기 위해 유지한다(설계 §16.3 (a)).
5. **서버 예약**: 소문자 정규화 값이 호스트 이름의 모든 DNS 라벨과 정확히 일치하면 `reserved`. `claire.example.com`이면 `claire`, `example`, `com`이다. 라벨을 모으는 호스트는 공개 URL authority, `fqdn`, `effective_fqdn`, `site_domain` 설정값이다(`common.server_hosts`). 포트는 뗀다.

- **[코드]** `retired`(`username_tombstones`에 있고 `released_at IS NULL`이며 `reusable_after IS NULL OR reusable_after > now`)와 `taken`(다른 계정이 대소문자 무관하게 사용)은 `AccountStore`, `/setup`, `/invite/{code}`, `/auth/oidc/signup`, `POST /api/me/username`이 판정한다. 만료된 이름 변경 보호(`reusable_after <= now`)는 다음 가입·이름 변경 시 자동 해제된다.
- **[코드]** 사유 코드는 `/setup` 화면에만 보인다. 익명으로 이름 사용 가능 여부를 묻는 API는 없다.

## 4. Principal과 자격증명 귀속

**[코드]** `AuthenticationMiddleware`가 요청마다 `request.state`에 `Principal` 하나를 둔다. 새 코드는 `request_principal(request)`을 쓴다. 미들웨어를 거치지 않은 요청에서 부르면 익명으로 대체하지 않고 `PrincipalMissing`을 낸다. `request_auth_scope`는 호환용으로 남아 있다.

`Principal` 필드: `account_id`(None = 익명), `server_role`, `scope`(`owner`·`write`·`readonly`·`anonymous`), `channel`(`cookie`·`bearer`·`none`), `credential_id`(감사용, 토큰 값이 아님), `authenticated_at`. 설계 §8.3과 달리 `authenticated_at`이 있다(설계 Rev. 2.2에 반영). 공개 `X-Session` 헤더 채널은 `RC5`에서 제거되었다(`/mcp`에서는 401 `invalid_token`, cross-origin은 403, same-origin은 404).

| 자격증명 | 저장 위치 | `account_id` 결정 | `credential_id` | `authenticated_at` |
| :--- | :--- | :--- | :--- | :--- |
| OAuth 2.1 액세스 토큰 (`BO2`–`BO3`) | `claire.db::oauth_tokens` (`sha256:` 다이제스트, `resource` 바인딩) | 행 값(`account_id`). NULL·비활성·폐기 시 거부 | 토큰 SHA-256 hex 앞 16자 | None |
| 세션(쿠키·Bearer로 보낸 세션 토큰) | `auth_sessions.account_id`, `authenticated_at` (토큰은 `sha256:` 다이제스트만, v89) | 행 값. NULL이면 거부 | 원래 `nonce`의 SHA-256 hex 앞 16자(토큰 회전에도 유지, `src/claire/store/db.py::session_credential_id`) | cookie 채널에서만 행 값. Bearer로 보낸 세션은 None |
| 내부 봇 유닉스 소켓 (`T1`, `RC5`) | `data/auth/bot_service.key` (HMAC) + `data/run/bot.sock` | 요청 본문 명시 `account_id` (`status == 'active'` + 권한 매트릭스) | — | — |

- **[코드] 검증 순서(Bearer)**: OAuth 토큰 → 세션 토큰(cross-origin이 아닐 때). 그다음 계정 행을 읽고 상태를 확인한다(`_bind_account`). 수동 정적 토큰(`api_tokens.json` 및 환경변수)은 퇴역했다.
- **[코드] 익명**: 자격증명 없이 `read` 규칙 라우트에 익명 대체가 일어나면 `ANONYMOUS`.
- **[코드] [결정] public 라우트**: 자격증명을 검증하지 않고 `ANONYMOUS`를 둔다. 정적 자산 요청마다 DB를 열지 않기 위해서다(설계 §16.3 (e)). 그래서 계정을 알아야 하는 화면(`/setup`, `GET /`)은 public이 아닌 규칙이고, `/login`·`/logout` 핸들러는 쿠키 값을 검증 없이 읽기만 한다(`common.cookie_session_token`).
- **[코드] v15 이관**은 `account_id`가 NULL인 `themes`, `auth_sessions`, `oauth_codes`, `oauth_tokens`, `oauth_auth_requests` 행을 1로 채운다. `authenticated_at`은 채우지 않는다.
- **[코드] 테마 소유**: `KnowledgeBaseInfo.account_id`. `themes.json` 항목에 키가 없으면 1, 값이 정수가 아니면 `ValueError`(`src/claire/store/knowledge_base.py`의 `_owner_account_id`).

## 5. 라우트 동작

접근 규칙은 `src/claire/api/security.py`의 `ROUTE_POLICY`에 있다. `owner` 규칙을 통과하지 못한 요청은 기존 거부 규칙대로 404다([API_AND_MCP_GUIDE.md](API_AND_MCP_GUIDE.md) §1.5). 쿠키 채널의 `POST`·`PUT`·`PATCH`·`DELETE`는 미들웨어가 동일 origin(`Origin` 헤더)을 요구하고 아니면 403이다(`_STATE_CHANGING_METHODS`). HEAD는 GET 경로에 함께 등록된다.

- **[코드] 양식 화면의 `Referrer-Policy`**: `common.render_template`로 만든 화면(`/setup`, `/login`, `console_shell.html`로 그리는 `/admin/*`·`/account/*`·`/settings/*`·`/moderation/*`)은 `Referrer-Policy: same-origin`과 `Cache-Control: no-store`이다(`FORM_PAGE_REFERRER_POLICY`). 다른 응답은 전역 `no-referrer` 그대로다. 전역 값이면 Chromium이 양식 제출(navigate 모드 POST)에 `Origin: null`을 싣고 `CORSPolicyMiddleware`가 403으로 막는다. `Origin: null` 거부는 그대로다. `fetch()`(cors 모드)는 정책과 관계없이 실제 origin을 싣는다.
- **[코드] 세션 쿠키는 응답마다 하나**: 미들웨어는 쿠키 채널 응답에 세션 쿠키를 다시 붙여 만료를 늘리지만, 핸들러가 이미 `claire_session`을 설정하거나 지웠으면(`/setup` 확정) 붙이지 않는다(`_sets_session_cookie`).

### 5.1 `/setup` (최초 관리자 설정)

- **[코드] 열리는 조건**(`setup.setup_pending`): 주체가 계정 1, `server_role=admin`, `scope=owner`, 채널 `cookie`이고, 계정 상태가 `setup_required`. 그 밖(미인증, bearer, 이미 `active`)은 GET·POST 모두 404다.
- **[코드] [결정] One-time setup link**: a new server has no credential (the administrator account has no USERNAME and no password), thus the session for the condition above comes only from the setup link. `src/claire/accounts/setup_link.py`, `setup.exchange_setup_link`, `src/claire/cli.py::cmd_setup_link`.
  - **Make**: `claire setup-link` (host: `./cb-manuscript app setup-link`; `./cb-manuscript install` runs it and prints the link). The link is `<public origin>/setup/link?token=<token>`. The command makes a link only while the account status is `setup_required`.
  - **Token**: 32 random bytes from `secrets` (256 bits, 43 URL-safe characters). A person cannot guess it, thus the route has no attempt limit. The server keeps only the SHA-256 digest and the expiry time in `data/auth/setup_link.json` (mode 0600); the token is shown one time, in the output of the command.
  - **Validity**: one link at a time (a new link replaces the stored digest), one hour (`SETUP_LINK_TTL_SECONDS`), one use. The removal of the file is the use: when two requests come with the same token, only the request that removes the file gets a session.
  - **Use**: `GET /setup/link?token=…` is a `public` route. A valid token gives 303 `Location: /setup`, `Cache-Control: no-store`, and a new owner session cookie of account 1 with a fixed maximum age of one hour (`SETUP_SESSION_MAX_AGE_SECONDS`); the completion of `/setup` replaces that session. Each other request gets 404 with no cookie: wrong, used, replaced, or expired token, and a valid token after the setup is complete (that request still uses the link). `HEAD` gets 404 and does not use the link, so that a link check does not stop it.
  - **After the setup**: `perform_setup` removes the stored digest. The token is in the query string, not in the path: the edge writes no access log, and the log format of the reverse proxy example has no query string ([EXTERNAL_ACCESS.md](EXTERNAL_ACCESS.md)).
  - Tests: `tests/test_setup_flow.py` (link from the CLI to the completed setup; wrong, replaced, and expired tokens; the stored file), `tests/test_cb_manuscript.py` (output of `install`).
- **[코드] `GET /`**: 위 조건이면 `/setup`으로 302(`Cache-Control: no-store`). Bearer는 보내지 않는다. In single mode each other request to `/` before the setup gets the page "setup not complete" (503); after the setup `/` gives 302 to `/@{username}/` (KNOWLEDGE_FEDERATION_DESIGN.md Section 15, [KNOWLEDGE_FEDERATION.md](KNOWLEDGE_FEDERATION.md) §10.8).
- **[코드] 입력**: `username`, `display_name`, `password`, `password_confirm`, `ack`(form). 문자열이 아닌 값이면 400.
- **[코드] [결정] 확인 문구**: "USERNAME은 바꿀 수 없다", "네트워크 모드에서는 `/@USERNAME`으로 공개된다"를 같은 화면에 적고, `ack=1` 필수 체크박스로 받는다. 별도 확정 화면을 두지 않는 것은 비밀번호를 브라우저로 되돌려 보내지 않기 위해서다(설계 §16.3 (d)).
- **[코드] 처리 순서**(`perform_setup`): 모든 입력 검사(USERNAME 규칙·퇴역·중복, 표시 이름, 비밀번호 정책·확인, 체크박스) → claire.db `complete_setup`(조건부 UPDATE 한 번, 동시 요청 중 하나만 성공) → auth.db `set_password` → 확정 전 세션을 지우고 새 owner 세션 발급(세션 고정 방지) → 감사 기록 `account.setup`.
- **[코드] 응답**: 검사 실패는 400과 사유 목록이 있는 화면. 동시 확정에서 졌으면 404. 성공은 303 `Location: /`와 새 세션 쿠키.
- **[코드] 비밀번호 저장만 실패한 경우**: 확정을 되돌리지 않는다. 303 `Location: /account/security?notice=password_not_saved`. 계정은 `active`이고 비밀번호가 없어 로그인만 막힌다. `/account/security`에서 단계 인증만으로 비밀번호를 설정한다.
- **[코드]** USERNAME을 정하는 CLI는 없다.

### 5.2 `/login`, `/logout`

- **[코드] `GET /login`**: public. 로그인 화면(`autocomplete="username"` / `autocorrect="off"` / `autocomplete="current-password"`). OAuth 인가 흐름에서 진입할 때 `?oauth_tx=` / `?tx=` 및 `oauth_tx` 쿠키를 보존한다.
- **[코드] `GET /login?notice=`**: 허용 목록 `LOGIN_NOTICE_KEYS`의 이름(`idp_cancelled`: 외부 IdP에서 취소함, §10. `reauth_required`: OAuth 동의 화면이나 `/device`가 최근 로그인을 요구해 보냄, `tx`가 있어도 그린다)만 안내문(`data-login-notice`)을 그린다. 목록에 없는 값은 아무것도 그리지 않는다.
- **[코드] `POST /login`**: public. 핸들러가 동일 origin을 확인한다(`common.same_origin`): `Sec-Fetch-Site`가 있으면 `same-origin` 또는 일치하는 `Origin`과의 `none`이어야 하고(`same-site`·`cross-site` 거부), `Origin`이 있으면 같은 origin이어야 하며, 둘 다 없으면 403.
- **[코드] 처리 순서**(`perform_login`): 정규화 → 실패 제한 확인과 시도 기록(`begin_login_attempt`, 한 트랜잭션) → 계정 조회 → 상태가 `active`인지 → 비밀번호 검증 → 성공이면 `settle_login_success` → 새 owner 세션(브라우저가 보낸 기존 세션은 지운다).
- **[코드] 응답**: 성공 303 `Location: /`(네트워크 모드는 `/@{username}/`; 유효한 OAuth 트랜잭션이 있으면 `/oauth/authorize?tx=<tx_id>`)와 새 세션 쿠키. 실패 401, 같은 문구 하나. 계정 없음, `setup_required`, 정지, 비밀번호 행 없음을 구분하지 않고, 이때도 `verify_password(None, ...)`이 같은 비용의 더미 scrypt를 계산한다. 실패 제한 중이면 429와 `Retry-After`(초). 양식 값이 문자열이 아니면 400.
- **[코드] IdP가 관리하는 계정 (XI11, XD4)**: 신뢰 IdP 가입이 만든 계정(`created_account = 1` 연결)은 그 연결의 issuer를 맡는 IdP 항목이 `trusted_signup`인 동안 IdP로만 로그인한다(`auth_db.managing_idp_entry`). `POST /login`은 비밀번호가 맞은 뒤에 이 계정이면 세션 없이 401과 "이 계정은 {IdP}(으)로 로그인합니다" 문구(`auth.login.managed_by_idp`)를 낸다. 비밀번호가 틀리면 다른 계정과 같은 실패 문구 하나다(계정 열거 없음). 상세는 §10.
- **[코드] `POST /logout`**: public, 동일 origin 필수. 쿠키의 세션 행 하나를 지운 뒤 `Clear-Site-Data: "cookies", "storage", "cache"` 헤더와 함께 303 `Location: /login`. 세션이 외부 IdP 로그인에서 왔고(auth.db `idp_sessions`에 행이 있고) 그 IdP 항목의 discovery에 `end_session_endpoint`가 있으면 `Location`은 그 endpoint다(RP-initiated logout, §10): `id_token_hint`(그 로그인의 ID 토큰), `post_logout_redirect_uri={origin}/login`, `client_id`를 붙인다. Claire 세션을 먼저 지우고 그 뒤에 `idp_sessions` 행을 지운다. endpoint는 인쇄 가능한 ASCII의 `http(s)` URL일 때만 쓴다. endpoint가 없거나 discovery를 읽지 못하면 보통의 `/login`이다.
- **[코드] 세션 쿠키**: 이름 `claire_session`, `HttpOnly`, `SameSite=Lax`, `Path=/`, `Max-Age`는 `SESSION_TTL`(7일), `Secure`는 `CLAIRE_ENVIRONMENT=production`일 때만.
- **[코드] 세션 저장과 절대 수명 (claire.db v89, 보안 검토 AUTH-4)**: `auth_sessions.session_token`과 `nonce`에는 토큰의 `sha256:` 다이제스트(`src/claire/store/db.py::hash_session_token`)만 있고, 조회는 요청 토큰의 다이제스트로 한다. 슬라이딩 연장은 `created_at + SESSION_ABSOLUTE_MAX_AGE`(30일)를 넘지 않고, 그보다 오래된 세션은 `expires_at`과 관계없이 거부한다(`src/claire/store/db.py::session_within_absolute_age`). IdP 세션의 12시간 최대 수명(§10)은 그대로다. auth.db `idp_sessions.session_nonce`도 같은 다이제스트다(auth.db v12).

### 5.3 단계 인증과 `/api/auth/reauth`

- **[코드] OAuth 승인 (보안 검토 AUTH-2)**: `/oauth/authorize`에서 `write` 범위나 Mastodon 호환 클라이언트 API 애플리케이션을 승인하는 것, `/device`에서 `write` 범위를 승인하는 것도 이 창 안의 로그인이 필요하다. 창 밖이면 JSON 401 대신 303으로 `/login?tx=…&notice=reauth_required`(또는 `/login?next=/device?user_code=…&notice=reauth_required`)에 보내고, 다시 로그인하면 동의 화면으로 돌아온다(`src/claire/api/oauth.py::_approval_needs_step_up`).
- **[코드] 창**: `STEP_UP_WINDOW_SECONDS = 900`(15분). `has_recent_auth`는 채널이 `cookie`이고 `0 ≤ now − authenticated_at ≤ 900`일 때만 True다. `authenticated_at`이 미래면 False.
- **[코드] `authenticated_at`을 기록하는 시점**: 로그인·`/setup` 확정(`create_account_session`), 세션 발급(`create_session`), 비밀번호 또는 IdP 재인증 성공(`mark_session_authenticated`) (`claire auth`·텔레그램 `/web`/`/webro`·HTTP `/?t=` 매직 링크 교환은 `RC0`에서 퇴역).
- **[코드] 적용 대상**: `require_recent_auth`를 호출하는 경로는 `me.py`(`POST /api/me/password`, `POST /api/me/username`, `POST /api/me/email`), `keys.py`(BYOK 키 변경), `admin.py`(계정 수명주기·계정 이메일 설정 `POST /api/admin/accounts/email`·퇴역 USERNAME 정리), `server.py`(모드 전환 등 서버 변경), `idp.py`(외부 신원 연결 시작·해제, IdP 항목 목록을 바꾸는 `PUT /api/admin/idp`: §10), `federation.py`(`PUT /api/admin/federation/reading` 등), `federation_servers.py`(`/api/admin/federation/servers` 아래의 모든 변경: 서버 추가, 중재 규칙, 전달 재개, 읽기 요청, 퍼지), `federation_migration.py`(`POST /api/account/federation/portable/export`, `POST /api/account/federation/portable/import`, `POST /api/account/federation/portable/move`)다. `me.py`의 `PATCH /api/me`는 `require_recent_auth`를 호출하지 않으므로 `profile_public`을 어느 방향으로 바꾸든 최근 단계 인증이 필요하지 않다([FEDERATION_GO_LIVE_DESIGN.md](../design/FEDERATION_GO_LIVE_DESIGN.md) 결정 GD6, §5.5). 정확한 동작 목록은 각 파일의 호출 위치가 기준이다.

응답 규약(`common.require_recent_auth`, `login.reauth_post`, `me.me_password`):

| 상황 | 상태 | 본문 `error` | 비고 |
| :--- | :--- | :--- | :--- |
| 세션 채널이 아님(bearer) | 403 | `step_up_requires_session` | bearer 토큰은 사람이 다시 인증할 수 없다 |
| 세션이지만 15분 안에 인증하지 않음 | 401 | `reauth_required` | 본문 `reauth: "/api/auth/reauth"`, `WWW-Authenticate: Session realm="claire", error="reauth_required"` |
| 재인증·비밀번호 변경에서 비밀번호 틀림 | 403 | `invalid_password` | 실패 제한에 센다 |
| 재인증·비밀번호 변경 대상 계정을 신뢰 IdP 항목이 관리함(XD4) | 409 | `password_managed_by_idp` | `/api/auth/reauth`, `/api/me/password`. 단계 인증은 IdP로 한다 |
| 재인증 대상 계정에 비밀번호가 없음 | 409 | `password_not_set` | `/api/auth/reauth`. 연결된 `oidc` IdP가 있으면 아래 IdP 단계 인증을 쓴다 |
| 비밀번호 변경 대상 계정이 `active`가 아님 | 409 | `account_not_active` | `/api/me/password` |
| 실패 제한 중 | 429 | `too_many_attempts` | `Retry-After`(초) |
| 본문 형식 오류 | 400 | `invalid_request` | `/api/auth/reauth`는 키가 정확히 `password` 하나여야 한다 |

- **[코드] `POST /api/auth/reauth`**: 규칙 `owner`. 본문 `{"password": "..."}`. 성공 200 `{"ok": true, "authenticated_at": <epoch 초>}`. 세션 행이 사라졌으면 403 `step_up_requires_session`.
- **[코드] IdP를 통한 단계 인증 (XI6, 완성 설계 §12.3)**: 비밀번호가 없는 계정도 연결된 IdP에서 다시 로그인해 단계 인증을 통과한다(`type="oidc"` 표준 OIDC 항목만 지원, `BO5`).
  - 항목 설정(XI14, 완성 설계 §8.2 XM4·XM5): IdP 제품마다 재인증 동작이 달라서 `oidc` 항목이 두 값을 가진다. `reauth_max_age`는 단계 인증 요청의 `max_age`(Keycloak 0, Authentik 1: Authentik은 0을 무시한다), `reauth_session`은 IdP가 재인증 때 세션을 유지하면 `same`(Keycloak), 새 세션을 만들고 옛 세션에 logout token을 보내면 `new`(Authentik)다. 기본값이 없고 관리자가 준다. 버전 3 이전의 파일은 0과 `same`(그때의 동작)으로 읽는다. 값이 없는 항목으로는 단계 인증을 하지 않는다(시작은 400 `reauth_not_supported`, 부트스트랩의 `idps`에 없음).
  - `POST /api/auth/reauth/oidc/{id}/start`: 규칙 `owner`, 쿠키 세션만(콜백이 브라우저 쿠키의 세션을 갱신하거나 새 세션 쿠키를 주므로 bearer는 403 `step_up_requires_session`). 본문 `{"return_to": "<경로>"}`. `return_to`는 `/account/`, `/admin/`, `/settings/`, `/moderation/`, `/laboratory/`, `/support/` 아래의 같은 origin 경로(query 포함)만 받고 다른 값은 `/account/security`가 된다(`reauth_return_path`: 인쇄 가능한 ASCII만, `#`·`\\`·`|` 없음, percent-encoding을 푼 뒤의 `.`·`..` 구간 없음). IdP 항목이 없거나 꺼져 있으면 404, `oidc`가 아니면 400 `reauth_not_supported`, 계정에 그 항목의 issuer로 된 연결이 없으면 409 `identity_not_linked`, IdP에 닿지 못하면 502 `idp_unavailable`. 성공하면 `oidc_states`에 목적 `reauth`와 세션 계정 ID를 저장하고, `return_to`를 state 키에 묶어 쿠키 `claire_oidc_next`에 넣고, 인가 요청에 `prompt=login`과 `max_age=<항목의 reauth_max_age>`를 붙여 `{"authorization_url": ...}`을 낸다.
  - 콜백(목적 `reauth`)의 조건: 확인된 `(iss, sub)`의 연결이 state의 계정 것이다(아니면 403 `reauth_identity_mismatch`). `auth_time`이 유한한 수이고, state를 만든 시각에서 60초(`REAUTH_AUTH_TIME_LEEWAY`)를 뺀 값보다 이르지 않고, 지금보다 60초 넘게 미래가 아니다(아니면 403 `reauth_not_fresh`: IdP가 다시 로그인시키지 않았다). 계정이 `active`다(아니면 403 `account_not_active`). `reauth_session`이 `same`이면 브라우저의 세션 쿠키가 같은 계정의 owner 세션이어야 하고(아니면 403 `step_up_requires_session`) `mark_session_authenticated`로 그 세션을 갱신한다. `new`이면 이 인증으로 그 계정의 새 owner 세션을 만든다(로그인과 같은 `_issue_idp_session`: 최대 수명 12시간, 새 `sid`의 `idp_sessions` 행, 쿠키의 옛 세션과 그 `idp_sessions` 행은 지움). 콜백 시점에 항목의 단계 인증 설정이 없으면 400 `reauth_not_supported`다(콜백이 방식을 고르지 않는다). ID 토큰에 `sid`가 없는 IdP에서는 옛 `sid`의 logout token(`sub` 포함)이 콜백보다 늦게 오면 XM11 규칙이 새 세션도 끝낸다(Keycloak과 Authentik은 항상 `sid`를 준다). IdP가 옛 `sid`에 보낸 logout token은 미루지 않고 바로 적용하므로 단계 인증을 시작한 세션은 콜백 전에 이미 지워져 있을 수 있다. 콜백은 state의 계정과 그 브라우저의 state 쿠키에 묶여 있다. 그 뒤 `303 <return_to>?reauth=done`. IdP에서 취소하면 `303 <return_to>?reauth=cancelled`. 실패는 §10의 실패 페이지이고 다음 단계는 `return_to`다(세션이 맞지 않는 실패와 state가 유효하지 않은 실패는 `/login`).
  - 콘솔: 공통 부트스트랩(`_render_console_section`)의 `reauth`가 `{"password": <비밀번호 행이 있는가>, "idps": [{"id", "display_name"}]}`(`common.reauth_options`: 켜진 `oidc` 항목 가운데 계정의 연결 issuer를 맡는 것)를 준다. `ClaireConsoleUI.mountReauth`(`console_ui.js`)가 모든 단계 인증 화면의 `[data-reauth-idps]` 자리에 IdP마다 버튼(`data-reauth-idp`) 하나를 그리고, 비밀번호가 없으면 `[data-reauth-password]` 요소(비밀번호 칸·설명·제출 버튼)를 숨긴다. 비밀번호도 IdP도 없으면 다시 로그인하라는 안내(`data-reauth-none`)를 그린다. 자리가 있는 화면: 셸의 `console-reauth-modal`, `/account/security`·`/account/providers`의 재인증 카드(`_settings_reauth_form_html`), 기능 화면의 재인증 카드(`features._reauth_html`), USERNAME 변경의 `openStepUpDialog`(`console_account.js`), `ClaireUi.request`의 단계 인증 대화상자(`shared_ui.js`의 `stepUp`: `console_kb.js`가 쓴다), `/admin/server`의 모드 전환·서버 등급 재인증 양식(`server.py`). 숨긴 요소는 `console_ui.css`의 `[data-reauth-password][hidden], [data-reauth-idps][hidden] { display: none; }`로 실제로 보이지 않는다. 재인증 카드의 안내문은 비밀번호가 없고 IdP가 있으면 "IdP 버튼으로 확인하라"(`console.reauth.idp_hint`)다. USERNAME 양식의 `data-reauth-mode`는 `password`·`idp`·`session`(둘 다 없음)이고 `session`이 아니면 대화상자를 연다. 버튼은 지금 콘솔 경로를 `return_to`로 보내고 IdP로 이동한다. 돌아온 페이지는 `reauth=done`·`reauth=cancelled`를 한 번 안내문(`data-reauth-result`)으로 보이고 주소에서 지운다. IdP를 다녀오면 페이지를 새로 읽으므로 사람은 하려던 작업을 다시 한다.

### 5.4 `/admin/accounts`, `/api/admin/accounts`, `/api/admin/accounts/email`, `/api/admin/usernames/*`

- **[코드]** 규칙 `_system("admin")`. 미들웨어가 `scope=owner`이면서 `server_role=admin`인 자격증명만 통과시키고 나머지는 404다. 핸들러도 `admin.is_admin`으로 한 번 더 확인한다. 접두 경로(`/@{username}/admin/...`)는 404(N5).
- **[코드] `GET /api/admin/accounts`**: `{"accounts": [{public_id(문자열), username, status, role, created_at, activated_at, theme_count, email, has_idp_identity, delete_after?}]}`, `id` 오름차순 (`src/claire/api/accounts_routes/admin.py::list_account_summaries`).
- **[코드] `POST /api/admin/accounts/email`**: 규칙 `_system("admin", "none")`, 관리자 단계 인증(`require_recent_auth`)과 `same_origin` 필수. 본문은 `{"account_id": int, "email": str}` 또는 `{"public_id": int|str, "email": str}`. 대상 계정이 존재하고 `purged`·`deleting`이 아닌지 확인한 뒤, `src/claire/store/auth_db.py::normalize_and_validate_email`로 이메일을 검증한다. 성공 시 `src/claire/store/auth_db.py::set_account_email(..., source="admin_update", rauthy_synced=False)`를 저장하고 `admin_audit` (`account.email_update`)를 기록한 뒤 `{"ok": true, "account_id", "email"}`를 반환한다.
- **[코드] `GET`·`HEAD /api/admin/accounts/signup-trace`**: 관리자 전용(`_system("admin")`). 모든 계정의 가입 기원(`initial_setup` | `invite` | `idp`(신뢰 IdP 가입, §10) | `direct`), 발급자(`invited_by`), 사용한 초대 코드(`invite_code`, `invite_public_id`, `invite_note`), 가입 방식(`signup_method`: `local` | `oidc`, IdP 가입이면 `signup_idp_entry`에 IdP 항목 ID), 가입 시각(`joined_at`), 루트부터 본인까지의 전체 다단계 경로(`path`), 깊이(`depth`), 직접/누적 초대 인원(`invitee_count`, `descendant_count`), 계층 트리(`roots`)와 평탄 목록(`accounts`), 요약 통계(`summary`)를 반환한다(`Cache-Control: no-store`). 중간 발급자가 소각(`purged`)되어도 `username_tombstones`에서 `retired_username`을 보강해 전체 경로를 끊기지 않고 유지한다.
- **[코드] `GET /admin/accounts`**: 통합 콘솔 셸(§5.9) 안의 관리 화면. 관리자 계정 카드 및 멤버 계정 목록에 계정 이메일(`email`)·IdP 연결 상태·단계 인증 기반 이메일 편집 폼(`POST /api/admin/accounts/email`), 전체 가입 경로 추적 트리(`#admin-signup-trace-section`, `#admin-signup-trace-filter`, `#admin-signup-trace-tree`), 퇴역 USERNAME 관리 패널, 사용자별 DB 격리 패널과 맨 아래 `/account/invites`·`/admin/server#server-invites-policy` 이동 링크 카드(`#admin-invites-section`)를 제공한다. 다른 계정의 콘텐츠 본문을 읽거나 가장 로그인하는 API는 두지 않는다(K5, D5).
- **[코드] `PATCH /api/admin/accounts`**: 관리자 단계 인증(`require_recent_auth`, 최근 15분 내 인증) 필수.
  - 계정 정지(`suspend`), 재개(`resume`), 삭제 예약(`delete`), 삭제 예약 취소(`cancel_delete`), 즉시 소각(`purge`), 비밀번호 재설정 링크 발급(`reset_password_link`)을 수행한다.
  - 정지·삭제 시 해당 계정의 활성 세션과 토큰이 즉시 차단/무효화된다.
- **[코드] `GET /api/admin/usernames/retired`**: 활성 퇴역·이름 변경 보호 상태(`released_at IS NULL AND (reusable_after IS NULL OR reusable_after > now)`)인 USERNAME 목록(`username`, `account_id`, `was_public`, `retired_at`, `reusable_after`, `reason`)을 반환한다.
- **[코드] `POST /api/admin/usernames/release`**: 관리자 단계 인증 필수. 퇴역 USERNAME 정보 초기화(미리보기 및 실행, §5.7).

### 5.5 `/me`, `/api/me`, `/api/me/password`, `/api/me/username`, `/api/me/email`

- **[코드]** 모두 규칙 `_any("owner")`. `write`·`readonly` 자격증명은 404다.
- **[코드] `POST /api/me/email`**: 규칙 `_any("owner", "none")`. `require_recent_auth`(§5.3)와 `same_origin` 필수(미충족 시 `401 reauth_required` / `403 step_up_requires_session` 또는 `403`). 본문은 JSON `{"email": str}`. `src/claire/api/accounts_routes/me.py::perform_self_email_update`가 `src/claire/store/auth_db.py::normalize_and_validate_email`로 구문·길이·ASCII·예약 도메인(`EmailValidationError`)을 검사한 뒤, `src/claire/store/auth_db.py::set_account_email(..., source="self_update", rauthy_synced=False)`와 `admin_audit(..., action="account.email_update")`를 기록하고 `{"ok": true, "email", "account": me_payload(...)}`를 반환한다. `/account/profile` 화면(`src/bible/static/js/console_account.js`)은 현재 이메일과 단계 인증 연동 이메일 수정 폼을 제공한다.
- **[코드] `POST /api/me/username`**: 규칙 `_any("owner", "none")`. `require_recent_auth`(§5.3)를 통과한 세션만 허용한다(아니면 401 `reauth_required` / 403 `step_up_requires_session`). 본문은 정확히 `{"username": str}`만 받는다.
  - 유효성·예약어·퇴역·중복(대소문자 무관)에 걸리면 400 `username_rejected` (`reason`, `message`)를 반환한다. 활성 계정이 아니면 409 `account_not_active`다.
  - **대소문자만 변경**: 퇴역 기록이나 보호 기간을 남기지 않고 저장 표기만 갱신한다.
  - **다른 이름으로 변경**: 이전 이름(소문자)을 `username_tombstones`에 7일(`USERNAME_RENAME_HOLD_SECONDS`, `reusable_after = now + 7d`) 동안 잠근다. `profile_public` 값과 무관하게 보호 기간 7일 동안 이전 주소 `/@{old}/`는 항상 `410 Gone`을 반환하며(`was_public` 410·404 분기 없음), 7일 뒤 자동 만료되면 `404`가 된다.
  - **연합 동기화**: 연합 액터인 계정(`active`이고 USERNAME이 있는 계정. 프로필 공개 여부와 무관하다, [FEDERATION.md](FEDERATION.md) §3)이면 같은 트랜잭션에 `update_actor` 아웃박스 작업을 넣어 사이드카가 바뀐 `preferredUsername`과 `profile_url`을 포함한 `Update(Person)`을 전송한다(액터 URI `/ap/actors/{public_id}`는 불변).
  - **감사 기록**: 변경이 발생하면 `admin_audit`에 `action="account.username_change"`, `detail={"case_only", "federation_update_queued"}`를 남긴다(K4에 따라 USERNAME 문자열은 기록하지 않음).
  - **응답(200)**: `{"ok": true, "changed", "username", "previous_username", "case_only", "retired_until", "federation_update_queued", "home_url", "account"}`.
- **[코드] `GET`·`HEAD /me`**: 화면을 그리지 않는 호환용 302다(콘솔 설계 D4). `Location: /account/profile`(항상 루트 경로, USERNAME 없음), `Cache-Control: no-store`, `Referrer-Policy: same-origin`. 규칙이 `_any`라 옛 `/@{username}/me` 북마크도 같은 302를 받는다. 쿼리(`?notice=` 포함)는 넘기지 않는다. 계정 화면은 `/account/profile`(§5.9)다.
- **[코드] `GET /api/me`**: `src/claire/api/accounts_routes/me.py::me_payload`. `{public_id, username, display_name, email, role, scope, status, has_password, profile_public, preferred_languages, languages, effective_locale, entity_language, personal_source_public, time_zone, time_zone_seen, time_zone_effective, summary}`. `email`은 `auth.db::account_emails`에서 읽은 값(없으면 `null`)이다. `profile_public`은 `0` 또는 `1`이다. `/account/profile`이 이 값을 화면으로 보인다. `locale`은 계정에 저장한 인터페이스 언어(`en`, `ko`, 자동이면 `null`)이고 `effective_locale`은 이 요청에 적용된 언어(`en` 또는 `ko`)다. 계정에는 추출 모드가 없다: 적재 요청마다 추출 모드를 고른다([INGESTION.md](INGESTION.md) §1 6단계).
- **[코드] `PATCH /api/me`**: 본문은 비어 있지 않아야 하고 키는 `display_name`, `summary`, `profile_public`, `locale`, `entity_language`, `personal_source_public`만 받는다(아니면 400 `invalid_request`; v45부터 `extraction_mode`도 400 `invalid_request`). `display_name`이 규칙에 맞지 않으면 400 `invalid_display_name`. `profile_public`은 `0`, `1`, `true`, `false`만 받고 그 밖의 값은 400 `invalid_profile_public`이다. 성공하면 `GET /api/me`와 같은 본문을 돌려준다. `profile_public` 변경은 세션과 무기명(bearer) 자격증명 모두에서 단계 인증 없이 양방향으로 허용된다([FEDERATION_GO_LIVE_DESIGN.md](../design/FEDERATION_GO_LIVE_DESIGN.md)). `active` 상태이고 USERNAME이 있는 계정은 `profile_public`과 무관하게 연합 액터이며, `AccountStore.update_profile_public`은 값이 바뀔 때 같은 트랜잭션에 `update_actor` 작업을 넣어 사이드카가 갱신된 `discoverable` 필드를 담은 `Update(Person)`을 보내게 한다. `profile_public`은 공개 계정 디렉터리(`/directory`) 노출, `Person.discoverable`, 검색 색인 허용(네트워크 모드에서 `profile_public = 0`이면 `/@{username}/` 및 HTML `/@{username}/kb`에 `noindex, nofollow` 메타·헤더를 붙이고 `/sitemap.xml`에서 개인 지식 베이스를 제외)만 제어하며 규칙 N1(404 존재 은닉)은 적용하지 않는다. 개인 지식 베이스 작업 공간·하위 경로의 가시성과 네이티브 KB `Article` 발행은 `theme.is_public`(`not document.hidden`)과 활성 액터 상태만 따르며, 노트·좋아요·부스트·인용 및 지식 연합 제안·기여자 표시는 `profile_public`과 무관하게 동작한다([FEDERATION.md](FEDERATION.md) §3.1·§8.1, `tests/test_federation_profile_switch.py`). 핸들러와 `/account/profile`의 스위치는 싱글 모드와 네트워크 모드 모두에서 동일하게 동작한다(§5.9).
- **[코드] 출처 공개 (`accounts.personal_source_public`, `claire.db` v37)**: 계정이 아닌 독자(공개 개인 지식 베이스의 방문자, 다른 계정, 익명)가 개인 지식베이스 문서의 출처('원문 열기')를 보는지 정한다. 기본값과 v37 이관 값은 1(공개)이다. 0이면 계정만 출처를 본다. `PATCH /api/me`의 `personal_source_public`이 `true`·`false`만 받고, 그 밖의 값은 모든 쓰기보다 먼저 400 `invalid_personal_source_public`이다. 단계 인증을 요구하지 않는다. `/account/profile`의 `#pref-personal-source-public`이 두 모드 모두에서 이 값을 바꾼다.
  - **적용되는 응답**(`server.py`의 `_hides_sources`·`_apply_source_rule`, `queries.documents_with_hidden_source`·`hide_document_source`): 개인 지식베이스의 `GET /documents`, `GET /document`, `GET /document/export`, `GET /node`의 `documents[]`. 숨길 때 `url`은 `null`, `extra_sources`는 빈 목록이 되고, 이름에 `url`이 있는 다른 키(`meta.effective_url`, `presentation_pdf.public_url` 등)는 모든 단계에서 빠진다. 본문은 그대로다.
  - **기여**: 공유 지식베이스에 기여해 보이는(`kb_contributions.state` = `visible`) 문서는 그 문서가 출처나 루트인 경우 설정과 상관없이 출처를 보인다(기여가 출처를 공개했다). 공유 지식베이스의 사본은 항상 출처를 보인다.
  - **범위 밖**: 계정 자신의 요청, 공유 링크 페이지(`/p`, 계정이 문서 하나를 직접 공유한다), MCP 도구(개인 지식베이스는 그 계정만 읽는다). 집행: `tests/test_e2e_personal_source_public.py`, `tests/test_schema_v37.py`.
- **[코드] 엔티티 언어 (`accounts.entity_language`, `claire.db` v26)**: 계정이 보는 엔티티 이름의 언어다. 인터페이스 언어와 따로 정한다(인터페이스는 한국어, 엔티티 이름은 영어처럼). 저장된 대표 레이블(`entities.name`)은 바꾸지 않고 응답을 만들 때만 적용하므로, 같은 지식베이스를 계정마다 다른 언어의 이름으로 본다.
  - **값**: `en`, `ko`, `ja`, `zh`, 또는 NULL(설정 안 함). `PATCH /api/me`의 `entity_language`가 받고(`null`·`""`는 NULL), 그 밖의 값은 모든 쓰기보다 먼저 400 `invalid_entity_language`다. 단계 인증을 요구하지 않는다. `/account/profile`의 `#pref-account-entity-language`가 이 값을 바꾼다.
  - **선택 규칙**(`src/claire/ontology/label_language.py`의 `display_label`·`display_names`): 대표 레이블이 그 언어면 대표 레이블, 아니면 저장 순서로 처음 나오는 그 언어의 별칭, 그런 별칭이 없으면 대표 레이블이다. 언어는 이름의 문자로만 판정한다: `ko`는 한글이 있는 이름, `ja`는 가나가 있거나 한글 없이 한자가 있는 이름, `zh`는 가나·한글 없이 한자가 있는 이름, `en`은 글자가 모두 라틴 문자인 이름. NULL이면 항상 대표 레이블이다(다른 설정으로 대신하지 않는다).
  - **적용되는 응답**: `GET /graph`의 `nodes[].label`, `GET /node`의 `name`·`aliases`·`neighbors[].name`, `GET /document`의 `nodes[].label`·`aliases`, `POST /search`의 `hits[].name`, `POST /entity/primary-label`의 응답. 이름이 별칭으로 바뀐 항목의 `aliases`는 저장된 대표 레이블을 첫 항목으로 싣는다. 값은 `Principal.entity_language`로 전달되며, 계정의 API 토큰(환경변수 토큰 포함)에도 같은 값이 적용된다. 익명 방문자, 공유 링크 페이지(`/p`), MCP 도구, 텔레그램 봇, CLI는 저장된 대표 레이블을 쓴다.
  - **대표 레이블 전환과의 관계**: `POST /entity/primary-label`은 지금처럼 저장된 대표 레이블을 바꾼다. 그 언어의 별칭이 여럿일 때 자동 선택이 맞지 않으면 원하는 별칭을 대표 레이블로 전환하면 된다. 집행: `tests/test_entity_language.py`.
- **[code] Time zone of an account** ([TIME_AND_LOG_UNIFICATION_DESIGN.md](../design/TIME_AND_LOG_UNIFICATION_DESIGN.md) Section 3.7, unit TL6, schema v61, 2026-12-01):
  - **Data**: `accounts.time_zone` (the IANA name that the person selected; NULL: automatic) and `accounts.time_zone_seen` (the IANA name that a browser of the account reported last). The zone of the account is `time_zone`, else `time_zone_seen`, else none (`claire.core.timefmt.account_zone`). `AccountStore.update_time_zone` and `update_time_zone_seen` write only names that `timefmt.valid_zone_name` accepts; a report does not change `updated_at`.
  - **`GET /api/me`**: `time_zone`, `time_zone_seen`, and `time_zone_effective` (the zone that applies, or null). **`PATCH /api/me`**: `time_zone` is a name or null (a name that `zoneinfo` refuses gives 400 `invalid_time_zone` before all writes); `time_zone_seen` is a name, and an invalid value is ignored.
  - **Pages**: `I18nMiddleware` puts the zone of the principal into a context value (`api/time_zone_context.py`). `render_template` and the workspace, syndication, and shared page renderers add `data-time-zone` (only when a zone is selected) and `data-time-zone-seen` (empty when none) to the `<html>` tag of a signed-in person. A public route has an anonymous principal and gets no attribute. `ClaireTime` (`time.js`) formats in `data-time-zone`, else in the browser zone, and sends `PATCH /api/me {"time_zone_seen": <browser zone>}` one time when the browser zone is different from `data-time-zone-seen`.
  - **Card `#settings-translation`** on `/account/profile` (`src/claire/api/accounts_routes/console.py::_settings_translation_html`, `console_account.js`): the automatic translation of the account (`off`, `unlisted`, `not_first`; `PUT /api/translations/preference`), the target language (the first preferred language), and the translation service of the server ([FEDERATION.md](FEDERATION.md) Section 40.3). The card of a member names no `/admin/*` path.
  - **Card `#settings-time-zone`** on `/account/profile` (`console._settings_time_zone_html`, `console_time_zone.js`): the switch "Automatic" (`data-time-zone-auto`), the zone that applies now with its offset (`data-time-zone-current`), and with the switch off a search field (`data-time-zone-search`) over `Intl.supportedValuesOf("timeZone")` with a list (`data-time-zone-list`). The button `.pref-btn-accent` (`data-time-zone-save`) sends `{"time_zone": <name> | null}` and loads the page again.
- **[코드] 인터페이스 언어**([I18N.md](I18N.md). 모든 웹 화면이 번역된다. 번역 범위와 남은 고정 문자열은 I18N.md §5–§6):
  - **선호 언어**([ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md](../design/ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md), v46, 2026-11-24): 계정마다 순서 있는 언어 목록 `accounts.preferred_languages`(NULL이면 서버 기본 언어를 따른다)과 서버 기본 언어 `server_settings.default_languages`(관리자가 `/admin/server`에서 고른다. 고르지 않을 수 있다). `accounts.languages.normalize_languages`가 태그를 소문자로 바꾸고 빈 항목과 중복을 빼며, `en`이 없으면 끝에 붙인다(`en`은 앞으로 옮길 수 있다). 최대 10개. `Account.locale`은 적용되는 목록(자기 목록, 아니면 서버 기본 언어)에서 화면이 지원하는 첫 언어다.
  - **해소 순서**: `I18nMiddleware`(`src/claire/api/i18n_middleware.py`)가 요청마다 `Principal.locale`(= 선호 언어의 첫 지원 언어) → 쿠키 `claire_locale` → `Accept-Language`(RFC 9110 q값) → `CLAIRE_LANG` → `en` 순서로 정한다. 계정에 자기 목록이 없고 서버 기본 언어도 없으면 `Principal.locale`이 없어 쿠키부터 적용된다. 미들웨어는 HTML 응답에만 `Content-Language`를 붙인다.
  - **`PATCH /api/me`의 `preferred_languages`**: 문자열 배열 또는 `null`(서버 기본 언어 따르기). 잘못된 태그, 배열이 아닌 값, 11개 이상은 모든 쓰기보다 먼저 400 `invalid_languages`다. 서버 기본 언어와 같은 목록은 `null`로 저장한다. 단계 인증을 요구하지 않는다. 응답은 쿠키 `claire_locale`을 새 화면 언어로 쓰고(없으면 지우고) `effective_locale`을 바꾼 뒤의 값으로 낸다. 예전 필드 `locale`은 알 수 없는 필드(400 `invalid_request`)다.
  - **`PUT /api/admin/server/languages`**: 관리자 전용(`_system("admin")`, 동일 origin), 본문 `{"languages": [...] | null}`(`null`은 선택 해제), `admin_audit` `server.languages.update`. 단계 인증은 없다.
  - **`POST /api/locale`**: 규칙 `_system("public")`, 핸들러가 동일 origin만 받는다(아니면 403). 본문은 `{"locale": "en" | "ko" | null | ""}`뿐이다(다른 키는 400 `invalid_request`, 다른 값은 400 `invalid_locale`). 쿠키를 쓰거나 지우고 200 `{"locale", "effective_locale"}`를 낸다. 자격증명을 받는 계정의 owner 세션이면 그 언어를 선호 언어의 맨 앞으로 옮긴다(`update_locale_for_session`; `null`은 쿠키만 지운다).
  - **`POST /api/locale`의 양식 변형**: `Content-Type: application/x-www-form-urlencoded`이면 필드는 `locale`과 `next`뿐이고, `next`는 `/login` 또는 `/setup`이어야 한다(아니면 400 `invalid_request`). 성공하면 303 `Location: <next>`, `Cache-Control: no-store`와 쿠키를 낸다. 설계에는 없는 변형이다. `/login`과 `/setup`은 자격증명 격리를 위해 스크립트를 싣지 않으므로(`tests/test_login_flow.py`, `tests/test_setup_flow.py`), 이 두 화면의 언어 전환은 자바스크립트 없는 양식이다.
  - **템플릿**(`common.render_template`): 모든 템플릿이 `$html_lang`(적용된 언어), `$i18n_bootstrap_html`(인라인 카탈로그 `<script id="claire-i18n-catalog" type="application/json">`와 `/static/js/i18n.js`. 인라인 카탈로그에는 서버만 그리는 `auth.`, `bot.`, `cli.`, `notify.` 키가 없다), `$locale_switch_html`(`/login`·`/setup`의 언어 전환 양식, 그 밖의 템플릿은 빈 문자열)을 받는다. 템플릿 파일의 `${t:카탈로그.키}` 자리는 `string.Template` 치환 전에 HTML 이스케이프한 번역문으로 바뀌고, `text` 값이 `{name}` 매개변수가 된다(설계 §6.2의 `$t_<key>` 표기 대신 쓴다. 키에 점이 있어 `string.Template` 식별자가 될 수 없다).
  - **인증 화면**: `login.html`, `setup.html`은 `<html lang="$html_lang">`과 `auth.*` 카탈로그 키를 쓴다. 로그인 실패·제한 문구와 `/setup` 거부 문구(`setup.USERNAME_REASON_KEYS` 등), `POST /api/me/password`의 400 `password_rejected` `message`(`setup.password_reason_text`)도 적용된 언어로 낸다. 사유 코드(`reason`)는 바뀌지 않는다.
  - **콘솔**: `console_shell.html`이 `<html lang="$html_lang">`, 인라인 카탈로그, `i18n.js`(defer 아님, 콘솔 스크립트보다 먼저)를 싣는다. `console-bootstrap` JSON에 `preferred_languages`(자기 목록 또는 null), `languages`(적용되는 목록), `effective_locale`이 있다. `/account/profile`의 카드 `#settings-languages`(상태 `data-languages-state`: `own`, `server`, `none`)와 `/admin/server`의 카드 `#server-languages`가 같은 편집기(`console_ui.console_language_list`, `console_languages.js`: 추가, 위·아래, 빼기, 저장, 이름은 `Intl.DisplayNames`)를 쓴다. 계정 목록을 저장하면 화면을 다시 읽는다.
  - **브라우저 런타임**(`src/bible/static/js/i18n.js`): `window.ClaireI18n`의 `t(key, params)`, `tn(baseKey, count, params)`, `applyDom(root)`(`data-i18n`, `data-i18n-title`, `data-i18n-placeholder`, `data-i18n-aria-label`), `setLocale(locale)`(`POST /api/locale`), `reload()`, `getLocale()`. 치환 규칙은 파이썬과 같다(`{name}`, 없는 키는 키 그대로).
  - **Telegram bot and push notifications** (unit IP3-1, design §7, 2026-11-15): `telegram.bot.build_app` registers each handler through a locale wrapper. For each update, `resolve_update_locale` selects the locale in this order: the `accounts.locale` of the bot owner account (the administrator account for the server bot, the member account for an account bot), the `language_code` of the Telegram user when it is a supported locale, `CLAIRE_LANG`, then `en`. The handler runs in `use_locale(...)`, thus replies, button labels, callback notices and progress labels come from the catalog keys `bot.*`. The command menu (`set_my_commands`) is set for the default scope and for each supported Telegram language. `ops.notify.push_locale` gives the locale of a push: the `accounts.locale` of the target account, `CLAIRE_LANG`, then `en`. The approval button of `src/claire/ops/notify.py` uses the keys `notify.*` (OAuth client approval push `POST /oauth/authorize/telegram-push` was retired in `RC0`). Text that other modules make is not localized in this unit: the ingest report summary (`telegram_summary`), the search result (`telegram_text`), `/status` (`build_status_text`), the pipeline progress steps, and the OAuth consent page.
  - **[테스트]** `tests/test_i18n_api.py`, `tests/test_i18n_resolver.py`, `tests/test_i18n_catalog.py`, `tests/test_i18n_browser.py`(실제 Chromium), `tests/test_i18n_bot.py`.
- **[코드] `POST /api/me/password`**: 단계 인증 → 본문 `{current_password?, new_password}` → 비밀번호가 이미 있으면 실패 제한 확인과 현재 비밀번호 검증, 없으면 생략 → 정책 검사(실패 400 `password_rejected`, `reason`, `message`) → 저장 → 이 세션을 뺀 그 계정의 모든 승인 세션 삭제 → 그 계정의 모든 OAuth 토큰 취소와 교환하지 않은 인가 코드·기기 코드·대기 중 인가 요청 삭제(`src/claire/store/db.py::end_account_oauth_access`, 보안 검토 AUTH-2) → 감사 기록. 성공 200 `{"ok": true, "other_sessions_revoked": n, "oauth_tokens_revoked": m}`.

### 5.6 초대 파이프라인 (Invitation Pipeline)

**[코드]** `src/claire/accounts/invites.py`, `src/claire/api/accounts_routes/invites.py`, `src/claire/store/auth_db.py`, `src/claire/store/accounts.py`.

- **네트워크 모드 전용**: 싱글 모드에서는 `/invite/{code}`, `/api/invites` 모든 접근 시 404를 반환한다.
- **코드 형식 및 엔트로피**:
  - 8자리 Crockford Base32(`0-9`, `A-Z` 중 혼동 문자 `I`, `L`, `O`, `U`를 제외한 32문자). 40비트 엔트로피.
  - 대소문자 무시, 공백 및 하이픈 제거, `O→0`, `I/L→1` 자동 정규화(`normalize_invite_code`).
  - 유효성 패턴: `^[0-9A-HJKMNP-TV-Z]{8}$` (`validate_invite_code_syntax`).
- **생성 매개변수 제약 (`validate_invite_params`)**:
  - `max_uses`: 1~5회 필수 (`MIN_MAX_USES=1`, `MAX_MAX_USES=5`).
  - `expires_in`: 30분 ~ 30일 필수 (`MIN_EXPIRATION_SECONDS=1800`, `MAX_EXPIRATION_SECONDS=2592000`).
  - `reserved_username`: `max_uses=1`일 때만 특정 USERNAME 사전 예약 허용.
- **원자적 차감 트랜잭션**:
  1. `auth.db` 조건부 UPDATE 트랜잭션:
     ```sql
     UPDATE invitations SET uses_count = uses_count + 1
     WHERE id = :id AND revoked_at IS NULL AND expires_at > :now AND uses_count < max_uses;
     ```
     영향받은 행이 1개인지 원자적으로 확인 후 `invitation_redemptions(status='pending')` 기록. 동시 다중 요청 시에도 조건부 UPDATE에 의해 정확히 잔여 횟수만큼만 성공한다. `POST /invite/{code}`와 `POST /auth/oidc/signup`(`src/claire/api/accounts_routes/idp.py`) 모두 `auth_db.redeem_invitation_atomic`을 호출하며, `POST /invite/{code}`는 차감 직전의 동시 비활성화·만료·소진 경합에서 발생하는 `InviteInactiveError`(`410 invitation_{reason}`)와 `InviteNotFoundError`(`404`)를 잡아 500이 나지 않게 처리한다.
  2. `claire.db`에 신규 계정(`role='member'`, `status='active'`) 및 기본 테마(`is_personal=1`) 생성.
  3. `invitation_redemptions`를 `completed`로 전환하고 `account_id` 기록. 2단계 실패 시 `uses_count`를 롤백하고 `failed` 마킹.
- **GET/HEAD 무부작용 (Safe Links & Robots Policy)**:
  - 메신저 링크 미리보기 봇이나 정찰 요청의 `GET /invite/{code}` 또는 `HEAD /invite/{code}`는 일절 `uses_count`를 차감하거나 실패 카운트를 올리지 않는다 (No side-effects).
  - 응답 헤더에 `X-Robots-Tag: noindex, nofollow`, `Cache-Control: no-store`를 부착하고, HTML 응답에는 `Referrer-Policy: same-origin`(`FORM_PAGE_REFERRER_POLICY`)을 붙여 양식 POST가 `Origin: null`로 전송되지 않게 하며, 화면 내 외부 링크에 `rel="noreferrer noopener"`를 강제하여 초대 URL이 외부로 유출되지 않게 방어한다.
- **저장 보안**:
  - 색인용 HMAC: 마스터 키에서 파생된 HMAC(`code_hmac`)으로 색인하여 DB만 유출되더라도 40비트 코드를 오프라인 전수 조사할 수 없다.
  - 암호문 보존: 발급자와 관리자가 발급 링크를 다시 확인할 수 있도록 비밀 서비스(`SecretService`)의 AES-256-GCM 암호문(`code_ciphertext`, `code_nonce`, AAD `invitation|{public_id}`)을 함께 보관하며, `create_invitation`은 `ids.insert_with_timestamp_id`로 같은 밀리초 `public_id` 충돌 시 후보 번호별 AAD로 암호화해 재시도한다.
- **오용 방지 및 속도 제한**:
  - 미존재 코드 조회가 동일 IP(`security.client_ip`) 기준 분당 10회를 초과하면 429 Too Many Requests 지연을 적용한다.
  - 미존재 코드는 404 Not Found, 만료·소진·비활성 코드는 410 Gone과 사유(`expired`, `exhausted`, `revoked`)를 반환한다.
- **경로 및 권한**:
  - `GET /invite/{code}`: public. 가입 화면(HTML 또는 `?json=1` / `Accept: application/json`).
  - `POST /invite/{code}`: public. 동일 origin 필수. 로컬 가입 제출 (USERNAME, 표시 이름, 비밀번호). 브라우저 HTML 양식 제출(`not is_json_request and not _wants_json`)에서 입력 검증에 실패하면 raw JSON 대신 `.errors` 목록이 포함된 가입 양식을 `400`으로 다시 렌더링하고, 비활성/취소 코드는 `_render_inactive_html`을 `410`으로 렌더링한다.
  - `GET`·`HEAD /api/invites`: `_any("owner", "none", modes=NETWORK_ONLY)`. `owner` 범위 계정(관리자 및 멤버) 허용(비owner 및 싱글 모드는 404). 관리자는 전체 목록(`created_by=None`), 비관리자는 본인이 발급한 초대(`created_by == principal.account_id`, `auth_db.list_invitations(..., created_by=...)`)만 조회한다. 기본 응답은 `OrderedCollection`(`totalItems`, `first`, `member_invites_enabled`, `can_issue`), `?page=true`는 `OrderedCollectionPage`(`orderedItems`, `member_invites_enabled`, `can_issue`)를 반환하며 `Cache-Control: no-store`를 설정한다. 각 항목은 `id`, `public_id`, `code`, `code_masked`, `url`(`{public_origin}/invite/{code}`), `status`(`active`|`revoked`|`expired`|`exhausted`), `uses_count`, `max_uses`, `created_by`, `issuer_username`(`AccountStore.account_refs_by_ids`로 소각 계정의 `retired_username` 폴백 포함), `created_at`, `expires_at`, `revoked_at`, `revoked_by`, `reserved_username`, `note`(`None`이면 `""`), `redeemed_account_ids`, `joined_users`(`public_id`, `username`, `retired_username`, `display_name`, `status`, `method`, `joined_at` 순서대로 해당 코드로 가입 완료한 모든 이용자), `is_mine`, `can_revoke`를 포함한다.
  - `POST /api/invites`: `_any("owner", "none", modes=NETWORK_ONLY)`. 쿠키 채널 same-origin 필수. 관리자는 항상 발급 가능하며, 비관리자 멤버는 `server_settings.member_invites_enabled`가 켜진 경우에만 발급할 수 있다(꺼져 있으면 `403 invite_issuance_disabled`). `note`가 `None`이면 `""`로 정규화한다. 성공 시 `201`(`public_id`, `code`, `url`, `max_uses`, `uses_count`, `expires_at`, `created_at`, `reserved_username`, `note`, `status`, `created_by`, `is_mine`, `can_revoke`, `joined_users`, `Cache-Control: no-store`)과 `admin_audit` `create_invitation`을 기록한다.
  - `PATCH /api/invites`: `_any("owner", "none", modes=NETWORK_ONLY)`. 쿠키 채널 same-origin 필수. 본문 `{"code" | "public_id" | "id": ..., "action"?: "revoke"}`(`action`이 `"revoke"`가 아니면 `400 invalid_action`). 잔여 횟수(`uses_count < max_uses`)가 남아 있어도 활성 초대를 즉시 비활성화한다. 관리자는 모든 초대를, 비관리자는 본인 발급 초대만 비활성화할 수 있으며 타인 초대나 미존재/기비활성 초대는 `404 invitation_not_found`를 반환한다. 성공 시 `200 {"revoked": true, "id", "public_id", "status": "revoked"}` (`Cache-Control: no-store`)와 `admin_audit` `revoke_invitation`을 기록한다.
  - **비관리자 초대 발급 허용 설정 (`server_settings.member_invites_enabled`)**: `claire.db` `server_settings` 키 `member_invites_enabled` (`"1"` = 허용, `"0"` = 비허용, 행 없음 = 기본값 `False`/비허용, 알 수 없는 값이면 `RuntimeError`; `AccountStore.member_invites_enabled`, `AccountStore.set_member_invites_enabled`). 관리자는 `GET /api/admin/server`로 현재 값을 조회하고 `POST /api/admin/server/invites`(`_system("admin", "none")`, `ALL_MODES`, `same_origin` + `require_recent_auth`, 본문 `{"member_invites_enabled": bool}`)로 변경하며 `admin_audit` `server.invites.update`를 기록한다.

### 5.7 퇴역 USERNAME 정보 초기화 및 디스크 정리 (Username Release & Disk GC)

**[코드]** `src/claire/store/accounts.py`, `src/claire/api/accounts_routes/admin.py`.

- **퇴역·이름 변경 보호 상태 (`username_tombstones`)**:
  - 계정이 영구 소각(`purged`)되면 USERNAME이 `username_tombstones`에 `reusable_after = NULL`로 등록되고 `released_at`은 `NULL`로 유지된다(관리자가 해제하기 전까지 영구 잠금).
  - 계정이 `POST /api/me/username`으로 다른 USERNAME으로 바꾸면 이전 이름(소문자)이 `reusable_after = retired_at + 7일`로 잠기며, 7일이 지나면 자동으로 만료되어 재사용할 수 있다. 관리자는 만료 전에도 `POST /api/admin/usernames/release`로 조기 해제할 수 있다.
  - 보호·퇴역 기간 동안 해당 이름은 다른 계정의 신규 가입·이름 변경에서 `UsernameRejected("retired")`로 거부된다.
  - 해제되지 않고(`released_at IS NULL`) 보호 기간이 만료되지 않은 퇴역·이름 변경 보호 기록이면 `profile_public`과 무관하게 `/@{name}/` 접근 시 항상 410 Gone을 응답하고(`was_public` 410·404 분기 없음), 해제되었거나 보호 기간이 만료되었으면 404 Not Found를 응답한다.
- **디스크 가비지 컬렉션 (Disk GC)**:
  - 계정이 `purged`될 때 DB 외래 키 cascade 삭제에 더해, 다른 계정이나 테마에서 더 이상 참조하지 않는 디스크 산출물(참조 카운트 확인 뒤 아티팩트 `data/raw/artifacts/`, 파일 `data/raw/files/`, 이미지 `data/images/`, 프레젠테이션 컴파일 HTML·캐시, 그래프 번들 아카이브)을 안전하게 삭제한다.
  - 연합 액터였던 계정은 소각할 때 액터 tombstone(410)을 남기고, 팔로워가 있으면 `Delete(Person)` 작업을 만든다. 사이드카가 응답하지 않으면 소각 요청은 409 `federation_sidecar_unavailable`로 대기하며, `skip_federated_delete: true`로 건너뛸 수 있다([`FEDERATION.md`](FEDERATION.md) 8.5절).
- **정보 초기화 API (`POST /api/admin/usernames/release`)**:
  - **단계 인증 필수**: 관리자 세션이면서 최근 15분 이내 인증(`require_recent_auth`)된 경우에만 실행 가능하다.
  - **미리보기 기본 (`apply=false`, 기본값)**:
    삭제 대상 잔여 항목(410 표식 여부, `reason`: `"rename"` | `"purge"`, `reusable_after`, 초대 테이블의 예약 잔여, 그리고 소각 계정인 경우 잔여 자격증명 등)을 집계하여 미리보기 데이터를 반환하며, 실제 변경은 수행하지 않는다.
  - **실행 (`apply=true`)**:
    `username_tombstones`에 `released_at`과 `released_by`를 기록해 410 표식을 해제하며(`was_public` 분기는 사용하지 않음), 초대 테이블의 `reserved_username`(대소문자 무관) 예약 잔여를 해제한다. 대상 계정이 `purged`(또는 미존재)인 경우에만 관련 세션·자격증명과 `status='purged'` accounts 행을 정리하며, 이름 변경으로 보호된 활성 계정의 세션·자격증명·계정 행은 건드리지 않는다.
- **재가입 시 격리**:
  - 정보 초기화 후 해당 USERNAME으로 신규 가입하는 사용자는 완전히 새로운 `account_id`와 `public_id`를 발급받으며, 이전 계정의 데이터나 권한이 새 계정으로 승계되지 않는다.
- **CLI 명령**:
  `./cb-manuscript app account release-username <name>`은 dry-run이 기본이고 `--apply`로 실행한다.

### 5.8 본인 API 키 관리 (`/api/me/provider-keys`, `/api/me/provider-keys/verify`)

**[코드]** `src/claire/store/provider_keys.py`, `src/claire/api/accounts_routes/keys.py`. 설계 §11.2, §11.3 (P4 L4-b).

- **[decision] Personal key of the server administrator.** The server administrator can register a personal key on `/account/providers`. The personal key pays for the jobs of the administrator account. The server providers (`data/providers.json`) pay for the server jobs.
- **[code] Modes and principals**:
  - Rule `owner` in the two modes (`ROUTE_POLICY` has no mode limit for these routes). `account_id` is necessary.
  - The server administrator (`server_role == "admin"`, `scope == "owner"`) uses the routes in single mode and in network mode (`_is_owner_admin`).
  - A member (`_is_member`: `server_role == "member"`, `scope == "owner"`) uses the routes only in network mode (`is_network_mode`). In single mode a member gets 404.
  - All other principals (anonymous, `write`, `readonly`) get 404.
- **쓰기 전용 API 키 및 키 미노출 원칙 (Write-only Secrets, §11.2, §11.3, D8)**:
  - 등록 시 전달받은 `api_key`는 요청 본문에서 읽자마자 `register_secret`으로 등록되어 메모리 내 등록 이후의 모든 로그와 예외 출력(`SecretScrubFilter`, `scrub_text`, `scrub_exception`)에서 마스킹된다.
  - 마스터 키(`CLAIRE_SECRET_KEY` 또는 `data/auth/master.key`)에서 용도별로 파생된 암호화 키를 사용해 AES-256-GCM(`provider_keys.put_key`, AAD: `account_id|provider|key_id`)으로 암호화하여 `auth.db`의 `provider_keys` 테이블에 보관한다.
  - 평문 API 키는 저장된 이후 어떤 API·CLI·로그·번들(`support_bundle`, `graph_bundle`)에서도 절대 조회·반환·복사할 수 없다 (쓰기 전용).
  - 메타데이터 및 화면에는 파생 HMAC의 앞 8자리 `fingerprint`만 표시되며, 키의 시작 또는 끝 부분 등 일부 문자도 전혀 보여주지 않는다(D8).
- **엔드포인트 명세**:
  - `GET /api/me/provider-keys`: 등록된 키 메타데이터 목록 반환 (`{"keys": [{provider, fingerprint, status, created_at, last_verified_at, last_used_at}]}`). `Cache-Control: no-store`.
  - `PUT /api/me/provider-keys`: 키 등록 및 교체.
    - 단계 인증(`require_recent_auth`, 최근 15분 이내 인증) 필수.
    - 본문: `{"provider": "gemini", "api_key": "..."}` (`provider`는 `MEMBER_KEY_PROVIDERS`인 `"gemini"`만 지원).
    - 저장 전 `provider_keys.verify_key`로 실제 외부 시험 호출을 수행하여 유효성을 검증한다.
    - 시험 호출에서 키가 거부(401/403 등)되면 저장하지 않고 422 `key_verification_failed`와 에러 메시지(스크러빙 완료)를 반환한다.
    - 일시적 네트워크 장애 등으로 판정 불가 시 저장하지 않고 503 `key_verification_unavailable`을 반환한다.
    - 검증 성공 시 AES-256-GCM 암호문으로 저장하고 상태를 `active`로 설정하며, 감사 기록 `account.provider_key_put`을 남긴다. 응답은 `{"key": <meta>}`.
  - `POST /api/me/provider-keys/verify`: 저장된 키 재검증.
    - 본문: `{"provider": "gemini"}`.
    - 저장된 암호문을 복호화하여 시험 호출을 다시 수행하고 상태를 갱신한다.
    - 시험 호출 성공 시 `status="active"`, 실패(거부) 시 `status="rejected"`, `last_verified_at` 갱신.
    - 키 복호화 실패 시 409 `key_unreadable`.
    - 키가 존재하지 않으면 404 `key_not_found`.
    - 일시 장애로 판정 불가 시 상태와 `last_verified_at`을 변경하지 않고 503 `key_verification_unavailable` (상태 불변).
    - 응답: `{"ok": bool, "message": str, "key": <meta>}`.
  - `PATCH /api/me/provider-keys`: 키 없이 모델 선호만 바꾼다. 본문 `{provider, model?, effort?, feature_models?}`(검증은 `PUT`과 같다). `model`/`effort`가 있으면 키의 모델을 바꾸고(빈 모델은 서버 기본값), `feature_models`가 있으면 기능별 모델을 바꾼다. 키가 없으면 404 `key_not_found`. 키를 복호화하지 않고 단계 인증도 요구하지 않는다. 응답: `{"ok": true, "model_prefs": {...}}`.
  - `DELETE /api/me/provider-keys`: 등록된 키 삭제.
    - 단계 인증(`require_recent_auth`) 필수.
    - 쿼리 매개변수: `?provider=gemini` (미지정 시 해당 계정의 모든 키 삭제).
    - 삭제 성공 시 감사 기록 `account.provider_key_delete`를 남기며, 삭제 후에는 서버 등급 범위에서만 LLM 작업을 수행한다(관리자 계정은 서버 프로바이더로 돌아간다). 응답: `{"ok": true, "deleted": n}`.
- **[decision] Keys in the Telegram bot.** A personal key must work in the Telegram bot process. Thus a key has no browser seal.
- **[code] Encryption of a key** (`provider_keys.put_key`, `src/claire/store/secrets.py`):
  - Each key (member and server administrator) is encrypted with the server master key only (AES-256-GCM, `key_version` 1, AAD `account_id|provider|key_id`). Each process with the master key can decrypt it: the API, the Telegram bot process (`src/claire/telegram/bot.py` runs `IngestService` in its own process), and a restarted server. `PUT` sets no seal cookie.
  - A key stored with the old split-key seal (`key_version` 201) is encrypted again with the master key only at its first decryption with the seal (`_decrypt_and_unseal`: a job after a web request with the seal cookie, `POST /api/me/provider-keys/verify`, or `GET /api/me/provider-keys` with the cookie, `unseal_keys`). Before that, it fails with `ProviderKeyRejected` in a process without the seal.
- **[decision] Key decryption audit.** Each decryption of a personal key is recorded. The records are kept 31 days.
- **[code] Key decryption audit** (`provider_keys.record_decryption`, auth.db table `provider_key_decryptions`):
  - `load_active_key` and `load_key` take a required `purpose` and record each successful decryption before they return the key. If the record cannot be written, the key is not returned. `unseal_keys` records `unseal`.
  - A row counts the decryptions of one key in one UTC minute by one process for one purpose. Process: the name that `cli._set_plugin_process` sets (`api`, `bot`; the worker loops refuse personal keys and do not decrypt), else `other`. Purpose: `request` (the provider context of the account for a request, a Telegram bot message, or a page view), `verify`, `unseal`.
  - [code] A request that needs the ingest service of the knowledge base (an ingest, a search with an answer, `/stats`) prepares the provider context, and that decrypts the key. The service pool keeps the prepared context of an account (`IngestServicePool.get_service`, `_provider_context_state` in `src/claire/ingest/service.py`) while these are the same: the change token of `claire.db`, the provider settings, and the key rows of the account in `auth.db`. Thus one decryption and one record serve the requests that follow, until a commit to `claire.db`, a settings change, a key change, or a restart. A route that only reads the knowledge base (`/`, `/documents`, `/graph`, `/kb`) uses `_get_theme_settings` and prepares no provider context (2026-12-12; before that, each such page view gave one decryption).
  - Rows with `last_at` older than 31 days (`DECRYPTION_AUDIT_DAYS`) are deleted at each record and at each `connect_auth_db`.
  - `/account/providers` shows the 200 newest rows of the account only (`data-key-audit`).
- **[code] Background jobs do not use a personal key.** The worker loops (`recover-loop`, `refresh-loop`, `expand-loop`) call `refuse_personal_keys_in_this_process` at start. A job of an account with a registered key (member or server administrator) then fails with `ProviderNotAllowed`; it does not change to the server tier or the server providers (C2). Reason: the owner did not decide that jobs without a request of the account spend the key of the account. The key card of `/account/providers` says this (`console.settings.keys.card_hint`).
- **폴백 없음 (Fail-closed, Principle C2)**:
  - 등록한 키가 거부(`rejected`)되거나 할당량이 소진되면 해당 계정의 LLM 작업은 실패(`ProviderKeyRejected`)하며, 서버 등급이나 서버 프로바이더·관리자 CLI로 자동 전환/폴백하지 않는다. 이 규칙은 관리자의 개인 키에도 같다.
- **WebUI `/account/providers` 연동**:
  - [code] `/account/providers` (design [`PROVIDER_SETTINGS_SIMPLIFICATION_DESIGN.md`](../design/PROVIDER_SETTINGS_SIMPLIFICATION_DESIGN.md) PS7) starts with the card "What applies to my jobs" (`#settings-effective`, `data-effective-source`: `byok`, `key_problem`, `server`, `tier`, `none`, `blocked`). `describe_account_providers` (`src/claire/accounts/provider_view.py`) builds it from the key metadata, the model preferences, the server tier, and the current `providers.json` with the resolvers of the jobs (`byok_context`, `tier_context`, `settings_for_context`, `_resolve_slot_spec`); it decrypts no key. It also includes `embed_source` (`"byok" | "server" | "key_problem" | "blocked" | "unavailable"`) and `embed_available` (`bool`) so accounts with `server_tier="none"` and no personal key accurately show server-admin-key embedding availability while rejected BYOK keys show strict C2 unavailability. Rows: the text features (one row when they share a model), web research, the embedding model and key source of the personal knowledge base, STT, VLM, the other features, and the ingest choices; each with the AI and where it comes from, or the reason that it does not work. Then the limits that apply (`data-effective-limits`: `applied` with today's ingests, documents, storage, the monthly tokens only for the server tier, the concurrency only for a key; `exempt` for the server administrator with the usage of the account).
  - [code] One key card (`#settings-keys`, `data-settings-form="provider-key"`, `data-keys-mode="byok"`): the state of the key (provider, status, fingerprint), a new key, the model, and the buttons save, check again, and delete (`name="action"`). The result is in `[data-settings-result]` next to the buttons. "Save" sends `PUT` with a new key, or `PATCH` (model only) without one. After a change the page reads `/account/providers` again and replaces the two cards. The server administrator gets the link to `/admin/providers` (`data-keys-server-providers`) in the hint of the card. The decryption audit is a closed `<details>` (`#settings-keys-audit`). 싱글 모드의 비관리자는 적용 현황과 `/admin` 링크 없는 안내만 받는다.

### 5.9 통합 콘솔 (`/admin/*`, `/account/*`, `/settings/*`, `/moderation/*`)

**[코드]** `src/claire/api/accounts_routes/console.py`(라우트·섹션 정의·셸 렌더링), `admin.py`·`server.py`·`idp.py`(`/admin/accounts`·`/admin/server`·`/admin/idp`), `console_syndication_panels.py`(`/settings/*` 신디케이션 섹션과 `/account/mcp`·`/account/webmcp` 본문). 설계: [ADMIN_AND_SETTINGS_PATH_SEPARATION_DESIGN.md](../design/ADMIN_AND_SETTINGS_PATH_SEPARATION_DESIGN.md).

- **경로 분리는 권한 경계다.** 관리자 화면은 `/admin/*`, 지식 활동 중재·판정 화면은 `/moderation/*`, 본인 계정 화면은 `/account/*`, 지식 베이스별 설정은 `/settings/*`이고, 모두 같은 셸 `console_shell.html`로 그린다. 모든 경로는 `ROUTE_POLICY`에 `GET`·`HEAD` 항목으로 있고 모든 모드(`ALL_MODES`)에서 열린다.
- **`/admin`, `/admin/*`**: 규칙 `_system("admin")`. 관리자(`scope=owner`, `server_role=admin`)가 아니면 미들웨어와 핸들러 모두 404다. 403을 내지 않고, 비관리자에게는 302·308도 내지 않는다(B1, N5).

| 경로 | 동작 |
| :--- | :--- |
| `/admin` | 302 `/admin/server`. `?kb=`가 있으면 관리자 소유 테마인지 먼저 검사하고 아니면 404 |
| `/admin/server` | 모드 전환, G1–G9 준비 검사, 서버 등급(제공 API·모델·최대 effort는 읽기 전용 요약 및 `/admin/providers#prov-tier-model-form` 링크로 안내하고, 허용 기능·자원 한도를 `PATCH /api/admin/server-tier`로 편집), 비관리자 초대 발급 허용 토글(`#server-invites-policy` · `#admin-member-invites-toggle`, `GET /api/admin/server`, `POST /api/admin/server/invites`), 로그 보관 기간(`#server-log-retention`: 숫자 칸, "0: 제한 없음", 값을 줄이면 다음 실행 때 더 오래된 파일이 지워진다는 안내, `.pref-btn-accent` 저장 버튼. `PUT /api/admin/server/log-retention`, 본문 `{"log_retention_days": <0 이상의 정수>}`, 아니면 400 `invalid_log_retention_days`, 동일 origin과 단계 인증, `server_log_retention.js`. [TELEMETRY.md](TELEMETRY.md) §3.6 "Retention of the log files"), 공개 크롤링 및 사이트맵 설정(`#server-crawling`: 미설정/오류 안내 `[data-crawling-unset]` 및 공개 KB 없음 안내 `[data-crawling-no-public]`, `robots_policy`·`block_ai_crawlers`·`sitemap_enabled`·`sitemap_cache_ttl`(0–86400)·`custom_rules`(최대 8192자), 저장/`/robots.txt` 열기 버튼 및 실시간 `robots.txt` 미리보기 `#server-crawling-preview`. `GET`·`HEAD`·`PUT /api/admin/server/crawling`, `PUT`은 동일 origin + 단계 인증, `server_crawling.js`, `store/public_crawling.py`. [PUBLIC_SITE.md](PUBLIC_SITE.md) §3–§4) (`server.py`, `console_admin.js`) |
| `/admin/accounts` | §5.4 (`admin.py`) |
| `/admin/idp` | IdP 항목: 추가·편집·삭제, client secret, IdP 점검, 초대 가입·신뢰 가입 (`idp.py`, `console_admin.js`의 `initIdpSection`, §10) |
| `/admin/providers` | 서버 작업의 AI: 지금 적용 중인 설정, Google AI Studio 키, 모델(캐시 상태·수동 새로고침 포함), 멤버 기본 AI/서버 등급 모델(`#prov-tier-model-form`, `PATCH /api/admin/server-tier`), 음성 전사(고정 프로바이더, 모델 선택, 켬/끔·언어), 고급 설정. 폼마다 따로 저장하고 결과를 버튼 옆에 보인다(`manage_panels.js`, [PROVIDERS.md](PROVIDERS.md) §5A) |
| `/admin/limits` | 서버 적재 제한·슬라이싱 예산(`/limits`) |
| `/admin/plugins` | 유형별 탭 메뉴(`ingest_adapter`, `agent_client`, `ui_style`): 적재 어댑터 폴더·새 적재 플러그인 자동 활성화 스위치(`#admin-plugins-auto-enable`, 첫 배포 기본값 켜짐)·상태·버전·겹침 그룹·켜기/끄기(추가 인증 없음), 에이전트 클라이언트 마켓플레이스 번들 목록, UI 스타일 팩 목록 및 서버 기본값 선택 (`plugins.py`, `GET`·`PUT`·`DELETE /api/admin/plugins`, [INGESTION.md](INGESTION.md) §2.2) |
| `/admin/audit` | 서버 감사 기록. `/admin/federation`과 같은 탭 부품(`console_ui.console_tabs`, `#admin-audit-tabs`)으로 두 탭을 둔다: 관리자 작업(`admin` 탭, `auth.db`의 `admin_audit` 최신 100행을 서버가 그린다. 기록에는 계정 번호만 있으므로 화면은 계정의 현재 USERNAME을 함께 보이고, 없는 계정은 `#번호 (계정 없음)`), MCP 호출(`mcp` 탭, `mcp_telemetry` 표, `GET /api/admin/mcp/telemetry`) (`console_audit_panels.py`, `console_admin.js`의 `initAuditSection`) |
| `/admin/mcp` | RBAC·MCP 권한 비교표. MCP 호출 감사 표는 `/admin/audit`에, 서버 서포트 번들은 `/support/bundles`에 있다 |
| `/admin/webmcp` | WebMCP 서버 정책만 둔다: 페이지 도구 등록 전역 허용 스위치(`#admin-webmcp-enabled`, 프로토타입). 계정별 WebMCP 설정은 `/account/webmcp`에 있다 |
| `/admin/backups` | 계정 백업 복원(운영자 전용). `GET /api/admin/account-backups`, `POST /api/admin/account-backups/restore` |
| `/admin/federation` | 연합 상태(연합은 끌 수 없는 고유 기능이라 스위치가 없다), 준비 검사, 서버 읽기 설정, 탭 "알려진 서버"(알려진 서버·가용성·중재 규칙·퍼지; 도메인 차단은 중재 규칙 `suspend`), 수신 저널([FEDERATION.md](FEDERATION.md) §7, §29) |
| `/admin/storage` | 새 미디어의 저장소(로컬 또는 S3 호환), 연결 시험, 마지막 이관 결과([FEDERATION.md](FEDERATION.md) §20, [OPERATIONS.md](OPERATIONS.md)) |
| `/admin/translation` | 번역 서비스(DeepL, Google Cloud Translation Basic, Azure Translator, LibreTranslate 가운데 하나), API 키(암호화 저장, 다시 보여 주지 않음), LibreTranslate 주소, Azure 리전, 계정마다 하루 글자 수, 서비스 시험, 사용량(`translation.py`, `GET`·`PUT /api/admin/translation`, `POST /api/admin/translation/test`, [FEDERATION.md](FEDERATION.md) §40) |
| `/admin/graph` | 그래프 정비(사이드바 그룹 `admin_system`, `src/claire/api/accounts_routes/graph_maintenance.py::admin_graph_body`, `src/claire/api/accounts_routes/graph_maintenance.py::routes`, `src/claire/api/alias_correction_view.py::kb_counts`, `src/claire/api/alias_correction_view.py::kb_contradictions`, `src/bible/static/js/console_graph.js`, `src/bible/static/js/console_alias_correction.js`, 설계 [ALIAS_CORRECTION_DESIGN.md](../design/ALIAS_CORRECTION_DESIGN.md) §11, [DOCUMENT_MERGE_AND_SPLIT_DESIGN.md](../design/DOCUMENT_MERGE_AND_SPLIT_DESIGN.md), [DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md](../design/DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md)). 카드: 개요(`#admin-graph-overview`: 관리자가 `maintain`을 가진 지식 베이스마다 엔티티·관계·끊긴 참조·분류별 열린 교정 건·활성 모순 건수(`contradictions`)·최근 7일 자동 교정, 다른 계정의 개인 지식 베이스는 `contradictions`를 포함한 합계 한 줄의 수만), TBox 재계산(`#admin-graph-tbox-reconcile`, `POST /api/admin/graph/tbox/reconcile`: 2-hop/3-hop 전이 추론, 선택적 구버전 `part_of (Person -> Org)` → `member_of` 변환 토글 `migrate_legacy`(기본 `false`, 감사 로그에 `migrate_legacy`·`legacy_migrated` 기록 및 응답 `legacy_migrated` KPI 표시), 모순 재계산), TBox 스키마 브라우저(`#admin-graph-tbox-schema`, `GET /api/admin/graph/tbox/schema`: 클래스 계층 트리 및 관계 공리 검색), 모순 목록(`#admin-graph-contradictions`, `.console-subcard`: `content_kbs` 범위에서만 활성 `contradiction_group_id` 그룹을 읽기 전용으로 표시하며 `PATCH /api/admin/graph/propositions/{prop_id}` 연동 포함, 타 계정 개인 KB 내용은 노출하지 않음), 끊긴 참조 정리(`#admin-graph-references`, 점검 `dry_run`·정리, 지식 베이스 하나 또는 전체), 별칭 교정(`#admin-graph-ac-settings`, `#admin-graph-ac-state`, `#admin-graph-ac-report`: 일괄 점검 스위치·주기, 임계값 `t_same`·`t_keep`·`t_drop`·`t_c`, 동작 분류마다 역할·연속 확인 건수·실행 상한; 상태와 "지금 점검"; 교정 건 목록과 교정 건 보기; 보고), 엔티티 쌍 검토 현황(`#admin-graph-pair`, 읽기 전용), 문서 병합 및 분리(`#admin-graph-doc-merge`, `/api/admin/graph/document-merge/{settings,sweep,report,proposals}`, 전역 sweep 스위치·신호 임계값·자동 sweep 실행; KB별 제안·병합 제어는 `/settings/kb` 및 `/moderation/kb/{kb_number}`의 `src/bible/static/js/console_document_merge.js`; 레거시 `/dedup/scan`·`/dedup/merge`는 `DM7`에서 퇴역), `/laboratory/shadows` 링크(`#admin-graph-lab`). 다른 계정의 개인 지식 베이스 내용은 보이지 않는다 |
| `/admin/kb` | 호환 308 → `/moderation/oversight` (관리자 전용, 검증한 `?kb=` 유지; 비관리자는 리디렉트 전에 404) |
| `/admin/themes` | 호환 308 → `/moderation/themes` (관리자 전용, 검증한 `?kb=` 유지; 비관리자는 리디렉트 전에 404) |

- **그래프 정비와 별칭 교정 API** (`graph_maintenance.py`, `api/v1/alias_correction.py`; 응답은 `Cache-Control: no-store`; 계약은 [API_HTTP_CONTRACT.md](API_HTTP_CONTRACT.md) §2.2):
  - `/api/admin/graph/*`, `/api/admin/alias-correction/*`: 규칙 `_system("admin")`, 비관리자 404. 쓰기(`POST`, `PUT`)는 동일 origin이 아니면 403 `forbidden`이다. 단계 인증은 없다. 지식 베이스 범위(`kb`)는 `all` 또는 관리자가 `maintain`을 가진 지식 베이스의 번호다. 다른 계정의 개인 지식 베이스 번호는 404다(`all`의 결과는 수만 준다).
  - `/api/v1/kbs/{kb}/alias-correction/*`: 역량 `maintain`(개인 지식 베이스는 소유자, 공유 지식 베이스는 협력자·중재자·서버 관리자), 범위 `owner`. 화면은 `/settings/kb`의 개인 지식 베이스 탭과 `/moderation/kb/{n}`의 설정 탭이다.
  - 자동 교정 알림(`alias_correction_auto`)은 개인 지식 베이스의 소유자, 공유 지식 베이스의 중재자와 서버 관리자에게 간다([NOTIFICATIONS.md](NOTIFICATIONS.md) §4).
- **`GET`·`HEAD /api/admin/mcp/telemetry`**: 규칙 `_system("admin")`, 비관리자 404. 쿼리 `limit`(기본 50, 1–200 정수. 밖이거나 정수가 아니면 400 `invalid_limit`), `status`, `tool_name`, `since`(Unix 초 또는 ISO 8601 시각. 오프셋이 없으면 UTC(TR7). 비었거나 해석하지 못하면 400 `invalid_since`, C1). `store.telemetry.query_mcp_telemetry`로 `data/telemetry.db`를 최근 것부터 읽고 `{"records": [{id, timestamp, client_id, call_type, tool_name, duration_ms, status, error_code, error_message, response_bytes, kb_id, document_id, detail}], "count": n}`을 돌려준다(`kb_id`·`document_id`·`detail`은 추출 도구 호출의 추적 열, [TELEMETRY.md](TELEMETRY.md) §2). DB 파일이 없으면 빈 목록이다.
- **프로토타입 표식**: `/admin/*` 안에서 실제 서버 설정에 닿지 않는 요소는 서버가 표식 `<span class="proto-badge" data-prototype="…" data-prototype-kind="…">`(`common.prototype_badge`)과 무엇을 하지 않는지 적은 안내문 `.proto-note`(`common.prototype_note`)를 그린다. 종류는 `prototype`(프로토타입), `simulation`(시뮬레이션), `client_only`(브라우저에만 저장), `static`(정적 안내)이다. `/account/*`, `/settings/*`, `/moderation/kb` 응답에는 표식이 없다.
  - `/admin/accounts`: `admin-accounts-byok-switch`(prototype, '멤버 BYOK 외부 키 허용' 스위치는 켜짐 고정이고 서버 등급에 해당 설정이 없다), `admin-accounts-isolation-table`(static, 격리 구조 설명표). 같은 카드의 통계 숫자와 한도 값은 실제 값이다.
  - `/admin/mcp`: `admin-mcp-rbac-table`(static, 판정 칸까지 고정 문구).
  - `/admin/webmcp`: `admin-webmcp-global-switch`(client_only, `localStorage["claire_admin_webmcp_enabled"]`에만 기억하고 `Permissions-Policy` 헤더나 서버 설정을 바꾸지 않는다).
- **`/moderation`, `/moderation/*`**: 별도의 중재 콘솔 영역으로 사이드바(`moderation`, "지식 활동 중재")와 상단 콘솔 제목을 `/account/*`·`/settings/*`·`/admin/*`("설정 및 관리 콘솔")에서 분리했다. 공유 지식 베이스 중재 콘솔(`/moderation/kb`)은 모든 `owner`에게 열리고, 서버 감독(`/moderation/oversight`)·테마 판정(`/moderation/themes`) 섹션은 관리자 전용이다. 햄버거 메뉴(`#pop-hamburger-menu`) 하단 공통 섹션의 `#moderationlinkbtn`(`href="/moderation"`)으로 연다. 접두 경로(`/@{username}/moderation/*`, `/kb/{n}/moderation/*`)는 404다.

| 경로 | 규칙 | 사이드바 그룹 | 동작 |
| :--- | :--- | :--- | :--- |
| `/moderation` | `_system("owner")` | — | `?kb=`가 본인 테마면 302 `/moderation/kb?kb=…`, 유효한 공유 지식 베이스 번호면 302 `/moderation/kb/{number}`, 그 외 유효하지 않으면 404. `?kb=`가 없으면 302 `/moderation/kb`. owner가 아니면 404 |
| `/moderation/kb` | `_system("owner")` | `moderation` (지식 활동 중재) | 공유 지식 베이스 검토·큐레이션·중재 콘솔(`#settings-kb-manage-host`, `area="moderation"`, `section="kb_manage"`, `console_kb.js`). `?kb=`에 공유 KB 번호가 오면 해당 KB를 부트스트랩한다. `/account/*`·`/settings/*`·`/admin/*` 사이드바 링크가 없으며 비관리자 응답에는 관리자 마크업·`/admin/*`·`/moderation/{oversight,themes}` 링크와 `console_admin.js`·`console.js.admin.*` 카탈로그 키가 없다 |
| `/moderation/kb/{kb_number}` | `_system("owner")` | `moderation` (지식 활동 중재) | 특정 공유 지식 베이스의 검토·큐레이션·중재 콘솔(`#settings-kb-manage-host`, `area="moderation"`, `section="kb_manage"`, 부트스트랩 `kb_number`). 중재자와 관리자의 설정 탭에 데이터 번들과 별칭 교정 패널(`#settings-kb-manage-alias-host`, 그 지식 베이스의 교정 건, `?tab=settings&case=<id>`가 교정 건을 연다)이 있다. 협력자도 역량 `maintain`이 있지만 이 탭이 없어 API로만 판정한다. 개인 KB 번호이거나 없는 번호면 404 |
| `/moderation/oversight` | `_system("admin")` | `moderation` (관리자만 표시) | 관리자 공유 지식 베이스 감독 콘솔(`#admin-kb-host`, `area="moderation"`, `section="kb"`, `console_admin.js`, `console_admin` 카탈로그). 비관리자와 익명은 404 |
| `/moderation/themes` | `_system("admin")` | `moderation` (관리자만 표시) | 관리자 테마 판정·조정·결정 일치도·평판 콘솔(`#admin-themes-host`, `area="moderation"`, `section="themes"`, `console_admin.js`, `console_admin` 카탈로그; `/api/admin/themes`·`/api/admin/reputations` 조회). 비관리자와 익명은 404 |

- **`/account`, `/account/*`**: 호출자 본인 계정의 화면이다. 규칙 `_system("owner")`. owner 범위의 계정 자격증명만 통과하고 `write`·`readonly`·익명은 404다. 정본 URL은 두 모드 모두 루트 경로이고, 접두 경로(`/@{username}/account/*`, `/kb/{n}/account/*`)는 404(N5)다. 셸의 `area`는 `account`다. 사이드바 그룹은 `workspace`(내 계정 · 워크스페이스)와 `ai`(내 계정 · AI 연동) 둘이고, `/settings/*` 그룹보다 앞에 온다.

| 경로 | 사이드바 그룹 | 동작 |
| :--- | :--- | :--- |
| `/account` | — | 302 `/account/profile` |
| `/account/profile` | `workspace` | 다른 사람에게 보이는 계정 정보: 계정 정보 카드(`#settings-account-info`), USERNAME 변경 양식(`#settings-username`), 표시 이름, 프로필 공개 스위치(`#pref-profile-public`; 두 서버 모드 모두에 표시하며, 바꾸면 `PATCH /api/me`에 `{profile_public: 0|1}`을 바로 보낸다. `data-step-up` 속성이 없고 재인증 대화상자를 열지 않으며, 안내 문단 `data-federation-hint`가 붙는다. [FEDERATION.md](FEDERATION.md) §8.1), 출처 공개 스위치, 인터페이스 언어·엔티티 언어, 사용량(`#settings-quota`). `/api/me`, `/api/me/username`을 쓴다 |
| `/account/security` | `workspace` | 본인 확인(`#settings-account-reauth`), 비밀번호 설정·변경(`#settings-password`, 현재 상태 `data-account-field="password"`), 외부 신원 연결(`#settings-identities`), 계정 수명주기 안내(`#settings-account-lifecycle`). `/api/me/password`, `/api/auth/reauth`, `/api/me/identities*`를 쓴다. 데이터 내보내기(데이터 번들)는 `/support/bundles`에 있다. `?notice=` 안내문을 이 화면이 그린다 |
| `/account/invites` | `workspace` | 모든 `owner` 계정(관리자 및 멤버)용 초대 코드 관리 화면(`console_invites.js`, `ALL_MODES`). 싱글 모드 또는 `member_invites_enabled=False`인 비관리자에게는 `#invites-issue-section`에 안내문만 표시하고, 발급 가능 시 생성 양식(`#invites-create-form`: 선택형 사용 횟수 `1`/`3`/`5`, 선택형 만기 `30분`/`1시간`/`6시간`/`1일`/`7일`, 메모; `reserved_username` 입력은 UI에 두지 않음)을 표시한다. 상태 배너(`#invites-result`) 아래 맨 끝 카드로 `#invites-list-section`을 배치하며 코드별 상태 배지, 사용 횟수, 만기일, 가입 이용자 목록, 가입 링크 복사(`[data-invite-copy]`), 활성 코드 즉시 폐기(`[data-invite-revoke]`)를 제공한다. 비관리자는 본인 발급 코드만 조회·폐기하고 관리자는 전체를 관리하며, 비관리자 응답에는 `/admin/*`·`console_admin.js`·`console.js.admin.*`이 없다 |
| `/account/federation` | `workspace` | 내 핸들, 액터 ID와 액터 상태, 탐색 허용(`discoverable`) 상태, 팔로워 수·목록과 팔로워 제거([FEDERATION.md](FEDERATION.md) §7.5) |
| `/account/telegram` | `workspace` | 내 텔레그램 봇 등록(토큰은 쓰기 전용)·허용 사용자·켜기/끄기·상태. `/api/me/telegram`을 쓴다 |
| `/account/notifications` | `workspace` | 연계 요청 알림: 이 기기의 웹 푸시 켜기·끄기, 테스트 알림, 기기 목록, 종류별 스위치. `/api/me/push*`를 쓴다([NOTIFICATIONS.md](NOTIFICATIONS.md) §6) |
| `/account/bundles` | — | 호환 308 → `/support/bundles` (옛 `/settings/bundles`도 같은 곳으로 간다) |
| `/account/backups` | `workspace` | 계정 백업 만들기·내려받기·삭제, 자동 백업 주기·보존 개수. `/api/me/backups*`를 쓴다(§14) |
| `/account/providers` | `ai` | 내 계정의 AI 작업에 무엇이 적용되는지 보여 주는 화면: 적용 현황(기능별 모델·출처·한도), 개인 키 카드 하나(저장·다시 확인·삭제), 접힌 복호화 기록(§5.8 WebUI). 추출 모드 선택기는 없다: 적재 창이 적재마다 고른다(AED4-rev, [WEBUI.md](WEBUI.md)). 옛 경로는 `/settings/keys`다 |
| `/account/mcp` | `ai` (선택 테마의 예시 표시) | `/account/mcp` 상단의 빠른 시작 가이드(`#pref-mcp-agent-guide`, `<ol class="pref-flow">` 2단계 녹색 `data-ok="true"` / 붉은색 `data-ok="false"` 진행 상태 표시: ① 내장 OAuth 2.1 인가 연결 → ② 첫 `agent_client` 추출 커밋, 추출 수와 대기 수 표시), 공식 GitHub 마켓플레이스(`#pref-mcp-client-bundles`, `fofwisdom/claire-agents` 또는 `CLAIRE_AGENT_MARKETPLACE_REPO` · Git URL · GitHub Releases 안내), OAuth 2.1 부여 관리 카드(`#pref-mcp-oauth-grants-host` / `#pref-mcp-grants-card`, `ClaireConsoleUI` 기반 `.console-subcard` + `.pref-btn-danger`, `/api/me/oauth/grants` 조회 및 단건·클라이언트별·전체 폐기) |
| `/account/webmcp` | `ai` (선택 테마) | 이용자용 WebMCP 페이지 도구 설정과 시뮬레이터(제안 단계, 브라우저에만 저장). 서버 정책은 `/admin/webmcp`에 있다 |
| `/account/tokens` | — | 퇴역·제거됨 (`404 Not Found`; OAuth 2.1 부여 관리는 `/account/mcp` 사용) |

- **`/support/bundles`** (영역 `support`, 사이드바 그룹 `support` "지원", 규칙 `_system("owner")`): 계정과 관리자 화면에 흩어져 있던 번들(`/account/bundles`의 서포트·데이터 번들, `/account/security`의 테마 번들 내보내기, `/admin/mcp`의 서버 서포트 번들)을 한 화면에 모은다. 모든 역할(관리자, 멤버)이 쓴다.
  - 서포트 번들 카드(`#support-bundles-card`): 노트·문서 링크(`target`, 선택), 수집 기간(1–30일), 관리자에게만 범위 선택(`scope`: `account` 내 계정, `server` 서버 전체). 멤버의 양식에는 `scope=account` 숨은 값만 있다. 링크가 내 계정의 노트나 문서가 아니면 404 `target_not_found`로 번들을 만들지 않는다([TELEMETRY.md](TELEMETRY.md) §3.8).
  - 데이터 번들 카드(`#data-bundles-card`): 본인 개인 지식 베이스와 중재자 권한(`settings`)을 가진 공유 지식 베이스(현실·허구)를 골라 데이터 번들을 만든다(`/api/me/data-bundles`). 서버 관리자는 서버의 모든 지식 베이스(모든 개인·공유 지식 베이스)의 데이터 번들을 만들고 서버 전체 활성 데이터 번들 목록을 조회·삭제한다.
  - 번들을 만들면 그 링크(토큰 주소 `/support/bundle/…`, `/support/graph-bundle/…`)를 읽기 전용 칸(`[data-bundle-link]`)과 "링크 복사" 버튼으로 바로 보인다. 목록의 각 행도 같은 링크의 "링크 복사"와 삭제만 있다. 내려받기 버튼과 계정 내려받기 경로는 없다. 링크는 로그인 없이 열린다.
  - 관리자 목록에는 내 계정 번들과 서버 번들이 범위 열과 함께 있다. 멤버 응답에는 `/admin/*` 링크와 `console_admin.js`가 없다.
- **`/laboratory/*`** (area and sidebar group `laboratory`, administrator only: rule `_system("admin")`, 404 for other callers; `src/claire/api/accounts_routes/laboratory.py`, `src/bible/static/js/laboratory.js`, design [LABORATORY_DESIGN.md](../design/LABORATORY_DESIGN.md)): `/laboratory` gives 302 to `/laboratory/measurements`. The pages get `console_admin.js` and the administrator catalog keys.
  - `/laboratory/measurements`: card `#lab-stt-hints` (measurement M0, `laboratory/stt_hints.py`): a video address and hint languages (the preferred languages of the administrator account are filled in); the run downloads the audio with yt-dlp (at most 300 seconds, refused before the download), transcribes it two times with the server key (`language_codes` `[]` and the hints), and keeps for each variant the characters, lines, time, the shares of the writing systems, a part of the text, and the agreement of the two texts (`difflib` without timestamps). One run at a time (409 `run_in_progress`); without a server key 409 `no_api_key`. Card `#lab-runs`: the last 20 records (`lab_runs`, schema v47), each in a `<details>` with a delete button. API: `POST /api/admin/laboratory/stt-hints` (202), `GET /api/admin/laboratory/runs`, `GET`/`DELETE /api/admin/laboratory/runs/{run_id}`. A run that stays "running" for an hour shows as failed (`interrupted`).
  - `/laboratory/shadows`: card `#lab-jev` (switch, key, address of Jev with `PATCH /providers`, the counts of `pair_review.report`; moved from `/admin/providers`), card `#lab-decisions` (the switch of the Gemini Decisions shadow with `PUT /api/admin/laboratory/decisions-shadow`, the state of the server Gemini key, the counts of review pairs with a pre-label and of documents with a relation judgement record, and the text about the data that goes to Google for the jobs of all accounts; [GRAPH_BUNDLE_REVIEW.md](GRAPH_BUNDLE_REVIEW.md) §5.6), card `#lab-merge` (the mode `off`/`shadow` of the same-subject source merge with `PATCH /limits`; moved from `/admin/limits`), the review card `#admin-expansion-review-host` (moved from `/admin/limits`), and card `#lab-embedding` (the active and the shadow embedding space of each knowledge base, read only; the commands `claire re-embed --target-space`, `--calibrate`, `--cutover` do the work).
- **`/support/pipeline`** (area `support`, sidebar group `support`, rule `_system("owner")`): the steps of one document and the AI of each step for the account, and the order of captions and transcription of a video. A member sees the AI of the jobs of the account; only the administrator sees Jev, the model lineage of recent documents of all accounts, and the removed fallbacks. A member response has no `/admin/*` link. Details: [PROVIDERS.md](PROVIDERS.md) §5A. `/account/providers` links to the video order from the card `#settings-effective` (`[data-effective-stt-order]`).
- **옛 `/settings/*` 계정 경로의 호환 308** (`LEGACY_SETTINGS_ACCOUNT_REDIRECTS`): `/settings/account` → `/account/profile`, `/settings/keys` → `/account/providers`, `/settings/{invites,federation,telegram,notifications,backups,mcp,webmcp,tokens}` → `/account/<같은 이름>`, `/settings/bundles`와 `/account/bundles` → `/support/bundles`. owner가 아니면 리디렉트 전에 404다. 쿼리는 그대로 넘기고 대상 화면이 검증한다.
- **`/settings`, `/settings/*`**: 지식 베이스별 설정이다(공유 지식, 신디케이션). 규칙 `_system("owner")`(콘솔 설계 D1). owner 범위의 계정 자격증명만 통과하고 `write`·`readonly`·익명은 404다. 정본 URL은 두 모드 모두 루트 경로이고, 접두 경로(`/@{username}/settings/*`, `/themes/{n}/settings/*`)는 404(N5)다.

| 경로 | 사이드바 그룹 | 동작 |
| :--- | :--- | :--- |
| `/settings` | — | 302 `/settings/reader`. 검증한 `?kb=`를 붙인다 |
| `/settings/kb` | `kb` 지식 베이스 | 개인 지식 베이스, 제출, 자동 기여 규칙, 본인 평판, 멤버십, 상호 협업(`#settings-kb-host`, `console_kb.js`). 개인 지식 베이스 탭에 별칭 교정 패널(`#settings-kb-alias-host`, `console_alias_correction.js`: 내 개인 지식 베이스의 교정 건과 자동 교정, `?tab=personal&case=<id>`가 교정 건을 연다. 설정은 `/admin/graph`에만 있다)이 있다. 슬롯 수 표시는 없다(서버 등급의 `max_themes`는 폐지, CT-3) |
| `/settings/kb/manage` | — (호환 308) | 호환 308 → `/moderation/kb` (검증한 `?kb=` 유지) |
| `/settings/kb/{kb_number}` | — (호환 308) | 호환 308 → `/moderation/kb/{kb_number}` (공유 KB 번호만 허용, 개인 KB·없는 번호는 404, 검증한 `?kb=` 유지) |
| `/settings/themes` | — (호환 308) | 폐지된 경로. 관리자는 308 `/moderation/themes`(검증한 `?kb=` 유지), 그 외 owner 계정은 308 `/settings/kb` |
| `/settings/{reader,feeds,tags,rules,opml}` | `syndication` 신디케이션 · 리더 (테마별) | 신디케이션 설정. 옛 `/syndication/preferences` 탭 |

- **호환 308 리디렉트**: 폐지된 `/settings/themes`는 308로 응답하며 관리자는 `/moderation/themes`(검증한 `?kb=` 유지), 그 외 owner 계정은 `/settings/kb`로 간다. (`/account/tokens`·`/admin/tokens`는 `ER7`에서 제거되어 404다.)
- **`?kb=` 검증 (C1)**: 모든 `/admin/*`·`/account/*`·`/settings/*`·`/moderation/*` 화면과 세 색인 경로(`/admin`, `/settings`, `/moderation`) 및 `?kb=`를 다시 붙이는 308 호환 리디렉트는 `?kb=`가 있으면 `KnowledgeBaseManager.get_kb_by_reference(번호)`와 계정 검사로 검증한다. 빈 값, 없는 KB, 다른 계정 KB는 404이고 기본 KB로 바꾸지 않는다. 단, 중재 경로(`/moderation`, `/moderation/*`)에서는 유효한 공유 지식 베이스 번호도 허용한다(`/moderation?kb=<공유KB>`는 `/moderation/kb/{number}`로 302 리디렉트, `/moderation/kb?kb=<공유KB>`는 해당 공유 KB를 부트스트랩). 쿼리가 없으면 호출자의 기본 KB를 쓴다. KB 선택 상자 `#console-kb-select`는 `/settings/*` 신디케이션 섹션과 `/account/mcp`·`/account/webmcp`에만 나온다. 모르는 섹션 경로는 404다.
- **`/account/security?notice=`**: 허용 목록 `SETTINGS_ACCOUNT_NOTICE_TEXT`의 `password_not_saved`(`/setup`, §5.1), `identity_linked`, `already_linked`, `idp_cancelled`(`/auth/oidc/{id}/callback`의 계정 연결, §10)만 안내문(`data-account-notice`)을 그린다. 목록에 없는 값은 아무것도 그리지 않는다.
- **관리자 마크업 제거**: 비관리자 응답 HTML(`/account/*`, `/settings/*`, `/moderation/kb`)에는 `/admin/*`·`/moderation/oversight`·`/moderation/themes` 사이드바 링크도 관리자 섹션 마크업도 없다(CSS로 숨기지 않는다). `console_admin.js`와 `console_admin` 인라인 i18n 카탈로그(`console.js.admin.*`)는 `/admin/*`과 관리자 전용 중재 섹션(`/moderation/oversight`, `/moderation/themes`) 응답에만 싣는다(`common.render_template`이 `active_area == "admin" or bool(admin_scripts_html)`로 판정).
- **콘솔 셸 레이아웃과 내비게이션 (`console_shell.html`, `console_shell.js`, `command_palette.js`)**:
  - 문서 본체(`html`, `body`)가 자연 스크롤을 쓰며(`overflow: visible`), 데스크톱(`> 860px`) 사이드바 `.console-sidebar`는 상단바 아래에 `position: sticky`로 고정한다.
  - `_build_sidebar_html`은 `area`에 따라 설정·관리 콘솔(`/account/*`, `/settings/*`, `/admin/*`: `workspace`·`ai`·`kb`·`syndication` 및 관리자용 `admin_server`·`admin_system`, 중재 링크 없음)과 중재 콘솔(`/moderation/*`: `moderation` 그룹만) 사이드바를 분리하고, 각 그룹을 접이식 아코디언(`.console-nav-group`, `button[data-nav-group-toggle]`, `ul.console-nav-list`)으로 렌더링한다. `console_shell.js`는 접힘 상태를 계정별 `sessionStorage`에 저장하되 현재 섹션(`a[aria-current="page"]`)을 포함한 그룹은 항상 펼쳐 둔다.
  - 공통 상단바(`src/bible/web/chrome.py`, `src/bible/templates/partials/common_appbar.html`, `appbar.js`)의 `.appbar-center` 버튼 `#palettetrigger`와 단축키 `Ctrl+K`는 `ClaireCommandPalette`(`command_palette.js`, `<dialog id="cmdpalette" closedby="any">`)를 연다. 팔레트는 서버가 사이드바에 내려준 섹션 링크와 현재 페이지 제목(`#console-section-body h2, h3`)만 색인하므로 비관리자 HTML에 `/admin/*`·`/moderation/oversight`·`/moderation/themes` 항목이 절대 노출되지 않는다.
  - 좁은 화면(`<= 860px`)에서는 `.console-mob-bar`를 통해 `<dialog id="console-nav-drawer" closedby="any">` 오프캔버스 드로어를 연다. `console_shell.js`는 `#console-sidebar-inner` 단일 노드를 뷰포트에 맞춰 사이드바와 드로어 사이로 이동해 중복 ID/링크를 만들지 않는다.
  - 본문 `#console-section-body`는 `@container cmain` 기반 Split Setting Row(`.is-split`, 왼쪽 제목·설명 / 오른쪽 조작부), 우측 Sticky 목차(`#console-toc`, 제목 3개 이상일 때 표시), Subgrid KPI 카드(`.pref-stat-row`), `@container` 반응형 스택 테이블(`td[data-label]`), 크로스브라우저 토글 스위치(`input[type="checkbox"][switch]`), 크로스 문서 `@view-transition { navigation: auto; }`를 점진적으로 적용한다. 설계: [CONSOLE_LAYOUT_DESIGN.md](../design/CONSOLE_LAYOUT_DESIGN.md).
- **셸 링크**: 싱글 모드에서는 셸의 그래프·신디케이션 링크가 `/`, `/syndication`이다. `/` gives 302 to `/@{username}/` of the admin (rule S9 is withdrawn, KNOWLEDGE_FEDERATION_DESIGN.md Section 15). 네트워크 모드이고 USERNAME이 있으면 그래프 링크만 `/@{username}/`이고 고유 기능 경로인 신디케이션 링크는 항상 `/syndication`이다. 상단바 오른쪽 끝 공통 아이콘 순서는 오른쪽부터 햄버거(`#hamburger-btn`), 신디케이션(`#syndlink`), 유저 홈(`#homelinkbtn`)이며 햄버거 메뉴(`#pop-hamburger-menu`) 하단 공통 섹션은 위에서 아래로 신디케이션(`#menusyndlink`), 중재(`#moderationlinkbtn`), 관리(`#consolelinkbtn`), 로그아웃(`#menu-logout-form`, `/logout`) 순(아래에서부터 로그아웃/관리/중재/신디케이션)으로 둔다.
- **부트스트랩 JSON**: 셸의 `<script type="application/json">`에는 `area`, `section`, `path`, `mode`, `is_admin`, `theme`과 섹션별 값이 들어간다. `<`, `>`, `&`는 `<`, `>`, `&`으로 이스케이프한다.
- **루트 `/` 진입점**: 상세 메뉴에는 '관리 및 설정' 패널이 없다(프로바이더·적재 제한·테마 관리·API · MCP 토큰은 콘솔에서만 다룬다. 콘솔 설계 D2의 드로어 빠른 패널은 폐지). 상단바의 인증 상태 배지(`#authstate`)와 상단 바깥 로그아웃 단추는 두지 않고, 햄버거 메뉴(`#pop-hamburger-menu`) 안의 `#consolelinkbtn`이 owner에게만 보인다. `GET /whoami`의 `is_admin`이 참이면 `wrench`(`/admin`, 이름 '관리자 콘솔'), 아니면 `settings`(`/account`, 이름 '내 설정')이다. 협업자·읽기 전용·익명에게는 보이지 않는다.

### 5.10 옛 `/syndication/preferences` 호환 302

**[코드]** `server.py:syndication_preferences_ui_route`. 규칙 `_system("owner")`(루트에서만 받으며 접두 경로 `/@{username}/syndication/preferences` 등은 404. owner가 아니면 404, 위치 헤더 없음).

1. `?kb=`가 있으면 먼저 엄격히 해석한다(`_get_theme_ctx`). 없거나 접근할 수 없으면 404.
2. `?tab=`을 아래 표로 바꾼다. 빈 값, 대소문자가 다른 값, 모르는 값은 404다. `?tab=`이 없으면 `reader`와 같다.
3. `/settings/*`와 `/account/{mcp,webmcp}` 대상에는 검증한 테마의 공개 참조를 `?kb=`로 붙인다. `/admin/*`와 `/account/profile` 대상에는 `?kb=`를 붙이지 않는다.
4. 응답은 302, `Cache-Control: no-store`, `Referrer-Policy: same-origin`. 위치는 항상 루트 경로다(접두 아래 요청도 `/@{username}`을 붙이지 않는다).

| `?tab=` | 관리자 | 그 밖의 owner |
| :--- | :--- | :--- |
| 없음, `reader` | `/settings/reader` | `/settings/reader` |
| `feeds`, `tags`, `rules`, `opml` | `/settings/<같은 이름>` | `/settings/<같은 이름>` |
| `accounts`, `outbound` | 404 | 404 (연결 계정 모델의 화면 `/settings/connections`, `/settings/outbound`는 2026-11-26에 없앴다) |
| `mcp`, `webmcp` | `/account/<같은 이름>` | `/account/<같은 이름>` |
| `idp` | `/admin/idp` | `/account/profile` |
| `userdb` | `/admin/accounts` | `/account/profile` |
| 그 밖 | 404 | 404 |

### 5.11 공개 계정 디렉터리 (`/directory`) 및 프로필 경로

확인 기준: 2026-11-22 작업 트리 기준(설계: [KNOWLEDGE_FEDERATION_DESIGN.md](../design/KNOWLEDGE_FEDERATION_DESIGN.md) §8.3 규칙 2, [FEDERATION_GO_LIVE_DESIGN.md](../design/FEDERATION_GO_LIVE_DESIGN.md) §12).

- **[코드]** `GET`·`HEAD /directory`는 `_system("public", "none")` 규칙으로 싱글 모드와 네트워크 모드 모두에서 열린다. 옛 경로 `/explore/accounts`와 `/explore/federation`은 제거되어 두 모드 모두 리디렉트 없이 404를 반환한다.
- **[코드]** `public_directory_route`(`src/claire/api/server.py`)는 공개 색인(`SqlitePublicIndexStore`, `src/claire/store/public_index.py`)만 읽는다. `profile_public = 1`이고 `status = 'active'`인 계정과 그 공개 지식 베이스(`is_public = 1`), 숨기지 않은 문서 수만 나열하며 비공개 프로필 계정은 싣지 않는다. 싱글 모드에서는 관리자 프로필이 공개일 때 관리자만 나열한다. 조회는 `src/claire/api/collections.py`의 컬렉션 매개변수(`max_id`, `min_id`, `since_id`, `limit`)를 쓴다.
- **[코드]** `collections.wants_html`이 응답 형식을 고른다. `Sec-Fetch-Dest`가 `document`이거나 그 헤더 없이 첫 `Accept` 항목이 `text/html`이면 HTML(`src/claire/api/templates/public_directory.html`)을 돌려주고, 그 외에는 JSON을 돌려준다. 문자열 키는 서버 전용 `directory.*`다.
- **[코드]** `/themes`와 `/kb`의 공개 메뉴(`public_kb.js`, `publicNavHtml`)는 두 모드 모두 `/directory`로 연결한다.
- **[코드]** 네트워크 모드에서 접두 없는 `GET /`(`workspace_ui`)은 테마 목록, 서버 간 최근 활동([KNOWLEDGE_FEDERATION.md](KNOWLEDGE_FEDERATION.md) §11.6), `/directory` 링크와 함께 첫 공개 계정들을 보여 주는 루트 페이지다. 최근 활동에 실리는 본 서버 계정 이름은 `profile_public`과 무관하게 `active` 상태이고 USERNAME이 있는 계정을 모두 포함한다. 예외로 `pwa=1`이면 로그인한 `active` 계정의 `/@{username}/`로 302(없으면 익명 읽기 허용 시 `/@{admin}/`, 아니면 `/login`으로 302)하고, `doc`·`node`·`theme` 쿼리가 있으면 같은 쿼리를 유지해 `/@{admin}/`로 308한다. 싱글 모드에서는 `/`가 `/@{admin}/`로 302 리디렉트한다(루트 페이지 없음).
- **[코드] 계정 프로필(`/@{username}/`), 개인 지식 베이스 접근 경계, 검색 색인(규칙 N1 미적용)**:
  - 네트워크 모드에서 `/@{username}/…` 네임스페이스는 `profile_public`과 무관하게 `active` 상태이고 USERNAME이 있는 모든 계정에서 해석된다(싱글 모드는 활성 관리자 USERNAME만 해석한다).
  - 개인 지식 베이스의 하위 경로(`/@{username}/graph`, `/@{username}/documents` 등), `/kb/{개인 번호}/…`의 308 리디렉트, `GET /@{username}/kb`의 `personal_kb` 가시성은 오직 `theme.is_public`(또는 소유자)만으로 판정한다(멤버 가입 시 기본 개인 지식 베이스의 `is_public` 기본값은 `0`이다).
  - 네트워크 모드에서 소유자가 아닌 방문자가 `active` 상태이고 USERNAME이 있는 계정의 `GET` 또는 `HEAD /@{username}/`을 요청하면, 개인 지식 베이스가 `is_public = 1`일 때는 개인 지식 베이스 작업 공간을 렌더링하고, `is_public = 0`일 때는 기본 프로필 안내 페이지(`private_profile.html`, HTTP 200, `Cache-Control: no-store`)를 돌려준다. 이 페이지는 계정의 표시 이름, `@username@{host}` 핸들, 개인 지식 베이스가 비공개라는 안내를 표시하며 `<link rel="alternate" type="application/activity+json" href="{origin}/ap/actors/{public_id}">` 태그 및 같은 `Link` 응답 헤더를 내려 액터의 `Person.url`이 404로 끊어지지 않게 한다. 개인 지식 베이스가 `is_public = 0`인 경우 그 밖의 개인 지식 베이스 하위 경로·메서드(`/@{username}/graph`, `/@{username}/documents`, 쓰기·API 경로)와 `/kb/{개인 번호}/` 리디렉트는 소유자가 아닌 요청에 404를 반환한다.
  - 네트워크 모드에서 `profile_public = 0`인 계정은 HTML 프로필·지식 베이스 페이지(`GET`·`HEAD /@{username}/` 및 HTML `GET /@{username}/kb`)에 `<meta name="robots" content="noindex, nofollow"/>`와 `X-Robots-Tag: noindex, nofollow` 헤더를 붙이며, `/sitemap.xml`에서도 해당 계정의 개인 지식 베이스를 제외한다.
  - 싱글 모드에서 관리자의 `/@{username}/` 응답에도 `rel="alternate"` 링크 태그와 `Link` 응답 헤더가 붙는다.


## 6. 비밀번호

- **[코드] 해시**: `hashlib.scrypt`, n=2¹⁵, r=8, p=1, dklen=64, 솔트 16바이트, `maxmem` 64MiB. 프로세스 안의 동시 계산은 `SCRYPT_MAX_CONCURRENCY = 4`개로 제한한다(세마포어, 계산 하나 32MiB → 최고 128MiB). 없는 계정의 더미 계산도 같은 세마포어를 거친다. 매개변수는 행의 `params`(JSON)에 저장하고 검증은 저장된 값으로 한다. 비교는 `hmac.compare_digest`. `algo`가 `scrypt`가 아니면 `RuntimeError`.
- **[코드] [결정] 정책**(`check_password_policy`, 새로 설정할 때만): ① ASCII 0x21–0x7E 밖의 문자(공백·비ASCII·제어문자)가 있으면 `invalid_characters` ② 12자 미만이면 `too_short` ③ USERNAME을 대소문자 무시로 포함하면 `contains_username`(설계 §16.3 (b)). 저장된 해시 검증에는 적용하지 않는다.

## 7. 실패 제한

**[코드]** `src/claire/store/auth_db.py`. 로그인, 재인증, 비밀번호 변경(현재 비밀번호 확인)이 같은 함수를 쓴다.

| 항목 | 값·동작 |
| :--- | :--- |
| 키 | `(username, IP)`, `(IP)`, `(username)` 세 개. 모두 SHA-256으로 줄여 저장하고 USERNAME 원문을 남기지 않는다. 계정이 없는 이름도 똑같이 센다. 재인증·비밀번호 변경은 USERNAME이 없으면 `#account:<id>`를 이름 자리에 쓴다 |
| IP | `common.client_ip` → `security.client_ip`. 기본은 피어 주소(`request.client.host`). 바로 앞 피어가 `CLAIRE_TRUSTED_PROXIES`(와 `CLAIRE_CLOUDFLARE_IPS_ONLY=1`이면 Cloudflare 대역)에 있을 때만 `X-Forwarded-For`를 오른쪽부터 읽는다([EXTERNAL_ACCESS.md](EXTERNAL_ACCESS.md)). 키에는 주소 묶음(`rate_limit_address_group`)을 쓴다: IPv4는 주소 그대로, IPv6는 /64 망(가입자 하나가 보통 /64 하나를 받는다), IPv4-mapped IPv6는 IPv4 주소. 초대 코드 제한과 `/oauth/register`·`/oauth/device_authorization`·`/api/v1/apps`의 한도도 같은 묶음을 쓴다 |
| 무료 실패 | 창(`THROTTLE_WINDOW_SECONDS` = 900초) 안에서 `(username, IP)`·`(IP)` 키는 5회(`THROTTLE_FREE_FAILURES`), `(username)` 키는 20회(`THROTTLE_USER_FREE_FAILURES`)까지 지연 없음 |
| 지연 | 무료 실패 다음 실패부터 1초, 이후 실패마다 두 배. 상한은 키마다 다르다: `(username, IP)` 900초(`THROTTLE_MAX_DELAY_SECONDS`), `(IP)` 30초(`THROTTLE_IP_MAX_DELAY_SECONDS`), `(username)` 30초(`THROTTLE_USER_MAX_DELAY_SECONDS`). 고정 잠금은 없다 |
| 상한의 근거 | `(username, IP)`는 한 클라이언트가 한 이름을 추측하는 키라 긴 상한이 다른 사용자를 막지 않는다. 단, `CLAIRE_TRUSTED_PROXIES`가 빈 reverse proxy 뒤에서는 그 이름으로 로그인하는 모든 클라이언트가 이 키를 나눠 쓴다. 이 경우 `./cb-manuscript preflight`가 경고한다. `(IP)`는 여러 클라이언트가 나눠 쓸 수 있다(`CLAIRE_TRUSTED_PROXIES`가 빈 reverse proxy 뒤, NAT, 모바일망). 상한이 900초이면 익명 사용자가 요청 몇십 건으로 서버 전체의 비밀번호 로그인을 15분씩 막는다(보안 검토 RATE-1). 30초 상한이면 한 주소에서 여러 이름을 추측하는 속도는 상한에 닿은 뒤 30초에 1회 정도이고, 같은 주소의 다른 사용자는 한 번에 최대 30초만 기다린다. `(username)`은 여러 주소에서 한 이름을 추측하는 공격을 늦춘다(보안 검토 AUTH-1a): 창 안 20회 뒤에는 30초에 1회 정도(하루 약 2,900회)다. 무료 20회는 정상 사용자의 오타가 닿지 않을 만큼 크고, 30초 상한은 이름을 아는 공격자가 그 계정을 오래 막지 못할 만큼 짧다 |
| 판정 | 세 키 중 하나라도 `retry_after`가 미래면 거부한다. 거부한 시도는 실패로 세지 않는다 |
| 원자성 | `begin_login_attempt`가 비밀번호 검증 **전에** `BEGIN IMMEDIATE` 한 트랜잭션에서 판정하고, 허용이면 이 시도를 실패로 미리 센다. 확인과 기록 사이 틈이 없으므로 동시 요청 중 검증에 닿는 수는 무료 5회 + 첫 지연을 만드는 1회 = 6을 넘지 않는다 |
| 창 리셋 | `now − window_start ≥ 900`이고, **지연이 붙은 키는 `retry_after` 뒤로도 창 길이(900초)만큼 조용해야** 새로 센다(`_window_expired`). `window_start`만 보면 누적 대기가 창보다 길어 상한 전에 매번 초기화되기 때문이다 |
| 성공 | `settle_login_success`: `(username, IP)` 키를 지우고, `(IP)`·`(username)` 키에서는 미리 센 이 시도 하나만 되돌린다(성공은 실패가 아니다). 그 IP나 그 이름의 다른 실패는 남아 여러 이름 대입과 여러 주소 대입을 계속 센다. 되돌린 뒤 무료 범위면 `retry_after`도 지운다 |
| 정리 | 서비스 기동 시 `prepare_auth_db`가 `prune_login_throttle`을 부른다. 지우는 조건은 창 리셋 조건과 같다 |

근거 테스트: `tests/test_auth_db.py`(`test_blocked_key_needs_a_quiet_window_after_its_wait` 등), `tests/test_login_flow.py`.

## 8. auth.db

- **[코드] 위치**: `<data_dir>/auth/auth.db`(`auth_db_path`). `data_dir`는 `db_file`의 부모 디렉터리이므로 기본은 `data/auth/auth.db`이고, `api_tokens.json`과 같은 디렉터리다.
- **[코드] 분리 이유**(모듈 설명): graph bundle·support bundle·내보내기에 비밀이 섞이지 않게 하고, 지식 DB 장애가 로그인으로 번지지 않게 한다. support bundle이 이 파일을 실제로 제외하는지 확인하는 테스트는 없다 [미검증].
- **[코드] 파일 권한**: 디렉터리를 0700으로 만들고(이미 있으면 POSIX에서 chmod), 파일은 SQLite가 열기 전에 0600으로 먼저 만든다(이미 있으면 chmod 0600). 디렉터리 chmod는 같은 디렉터리의 `api_tokens.json` 접근에도 적용된다. WAL·SHM 파일 권한은 [미검증].
- **[코드] 스키마**: 설계 §13.3의 테이블 전부와 `meta`를 `CREATE TABLE IF NOT EXISTS`로 만든다. P1이 다루는 테이블은 `account_passwords`, `login_throttle`, `admin_audit`다. P3에서 `invitations`, `invitation_redemptions`, `username_tombstones`, P4에서 `provider_keys`, `account_usage`(v2)가 활성화되었다.
- **[코드] 버전**: `meta.schema_version`은 `AUTH_DB_SCHEMA_VERSION = 12`이며 (v6: 키 복호화 감사 `provider_key_decryptions`, §5.8. v7: `server_key_pairs`. v8: 외부 IdP 완성, 아래. v9: 계정 이메일 격리 저장소 `account_emails`, 아래. v10: 불활성 `rauthy_admin_gates` 보존 및 `retire_rauthy_auth_state` 수렴. v11: `actor_keys` `portable_ed25519` 허용. v12: `idp_sessions`·`rauthy_admin_gates` `session_nonce` SHA-256 다이제스트 전환) claire.db의 버전과 별개다. v2(P4)에서 `account_usage`에 UTC 일 적재 집행용 `daily_day`·`daily_ingests` 열이 추가되었고, v3(P5)에서 `oidc_states`에 계정 연결용 `account_id` 열이 추가되었다. v4(유저 단위 기능)에서 `account_telegram_bots`와 `account_backup_policies` 테이블이, v5(Fedify 사이드카 FP1-2)에서 연합 액터 키 테이블 `actor_keys`가 추가되었다(`src/claire/store/actor_keys.py`, [FEDERATION.md](FEDERATION.md) §6). 설계 문서는 `actor_keys`를 "auth.db version 4"라고 적었지만 코드에서는 5다. 저장된 값이 `AUTH_DB_SCHEMA_VERSION`보다 크면 `RuntimeError`(다운그레이드 거부), 1보다 작거나 정수가 아니면 `RuntimeError`. [SCHEMA_VERSIONING.md](SCHEMA_VERSIONING.md) 참고.
- **[코드] v8 (외부 IdP 완성, 2026-11-28)**: `account_identities.created_account`(1: 계정을 만든 IdP 가입이 이 연결을 만들었다. 완성 설계 XA1)와 테이블 `idp_client_secrets`, `idp_sessions`, `idp_account_grants`, `idp_logout_jti`를 더한다([EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md](../design/EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md) §12.1). 이관은 스스로 끝난다: 열을 더하는 그 한 번만, 방식이 `oidc` 또는 `oidc:<항목 ID>`인 `completed` 차감이 있는 계정마다 가장 이른 연결에 `created_account = 1`을 넣는다(`_migrate_v8_identity_created_account`). `connect_auth_db`는 `oidc_states`와 같이 `idp_sessions`·`idp_logout_jti`의 만료 행도 지운다(`prune_expired_idp_rows`). 새 테이블을 쓰는 기능은 작업 단위 XI9(비밀), XI10(세션), XI13(grant)이 넣는다. 구현하면서 설계에 없는 테이블 `idp_pending_signups`(`key`, 암호문, `expires_at`)를 더했다: IdP 로그인의 토큰(ID 토큰, `sid`)을 콜백과 가입 양식 제출 사이 10분 동안 암호화해 서버에 둔다(AAD `claire:idp_pending_signup:<key>`). 가입 쿠키에 넣기에는 크고, 서버 밖으로 나가면 안 되기 때문이다. 가입 토큰의 `pending`이 그 키다. 만료 행은 `prune_expired_idp_rows`가 지운다.
- **[코드] v9 (계정 이메일 격리 저장소 `account_emails`, 2026-11-30)**: `src/claire/store/auth_db.py::_migrate_v9_account_emails`가 `account_emails (account_id INTEGER PRIMARY KEY, email TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'self_update', rauthy_synced INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL)` 테이블을 멱등 생성한다. `src/claire/store/auth_db.py::normalize_and_validate_email`은 공백 제거·소문자 정규화·254자 이하·단일 `@`·ASCII 전용·도메인 점 포함을 검사하고, `allow_reserved_invalid=True`가 아닌 한 RFC 2606 예약 도메인(`.invalid`, `.example`, `example.com`, `example.org`, `example.net`, `localhost`, `.localhost`)을 거부한다(`src/claire/store/auth_db.py::EmailValidationError`). `<username>@<fqdn>` 형태의 합성 이메일 생성은 금지되며, `account_emails.rauthy_synced`는 Rauthy 퇴역(`BO1`, `BO6`) 이후 불활성 `0` 열로만 유지된다.
- **[코드] v10 (`rauthy_admin_gates` 보존 및 `retire_rauthy_auth_state` 수렴, 2026-12-01)**: `src/claire/store/auth_db.py::_migrate_v10_rauthy_admin_gates`가 기존 DB 호환을 위해 `rauthy_admin_gates` 테이블을 비파괴(`PRINCIPLES.md` A3)로 유지한다. `claire migrate`는 `src/claire/store/auth_db.py::retire_rauthy_auth_state`를 멱등 실행하여 `idp_providers.json`의 `"rauthy"` 항목, `auth.db`의 `provider_id='rauthy'` 행, 열린 `rauthy_admin_gates`를 정리하고, 로컬 비밀번호와 비-Rauthy OIDC 연결이 모두 없는 활성 계정에 24자 복구 비밀번호를 자동 발급한다(`BO8`).
- **[코드] purge와 auth.db (XI2)**: 계정 purge(`admin.py`)는 `store.purge` 바로 뒤에, 실패할 수 있는 파일 작업보다 먼저 `src/claire/store/auth_db.py::delete_account_sign_in_rows`로 그 계정의 `account_identities`, `account_passwords`, `account_emails`, `idp_sessions`, `idp_account_grants` 행과 그 계정이 시작한 `oidc_states` 행을 지운다. 그래서 같은 IdP 신원으로 다시 가입할 수 있고 `(iss, sub)`·이메일이 남지 않는다. 연결 콜백은 계정이 `active`가 아니면 연결을 쓰지 않는다(403 `account_not_active`). 서비스 기동(`create_app`)은 `clean_purged_account_sign_in_rows`로 purge된 계정의 같은 행을 지운다(예전 버전의 purge나 두 DB 사이에서 멈춘 purge를 끝낸다. 운영자 조치가 필요 없다). purge된 계정은 claire.db에서 상태가 `purged`인 계정, 또는 `username_tombstones`에 행이 있고 `accounts`에 행이 없는 계정이다(USERNAME 해제가 purge된 행을 지운다. `accounts.id`는 `AUTOINCREMENT`라서 그 ID를 뒤의 계정이 받지 않는다). 이 단계의 DB 오류는 경고만 남기고 기동을 멈추지 않는다.
- **[코드] 준비 시점**: `claire migrate`가 claire.db보다 먼저 만들고 `auth_db schema_version=<AUTH_DB_SCHEMA_VERSION>`(지금 12)을 출력한다. 이어서 내부 서비스 키 `data/auth/fedify_service.key`, `data/auth/media_service.key`, `data/auth/bot_service.key`(각 32바이트, 0600)가 없으면 만든다([FEDERATION.md](FEDERATION.md) §5.2). 서비스 기동(`create_app`)도 `prepare_auth_db`로 만들고 정리한다. 라우트는 `mode=rw`로 열어 파일이 없으면 만들지 않고 실패한다(`common.open_auth_db`). 백업(`cb-manuscript backup`)은 이 내부 서비스 키 파일들을 아카이브에서 제외한다.

## 9. 감사 기록

- **[코드] 원칙**: `admin_audit`는 계정을 `actor_account_id`·`target_account_id`로만 기록한다. `record_admin_audit`는 `detail`의 어느 깊이에든 키 `username`(대소문자 무시)이 있으면 `ValueError`를 낸다(설계 K4). 토큰 값은 넣지 않고 `credential_id`만 넣는다.
- **[코드] 기록하는 동작**

| `action` | 언제 | `detail` |
| :--- | :--- | :--- |
| `cli.setup_link` | `claire setup-link` made a setup link (actor 0) | `source`, `expires_at` |
| `account.setup_link` | `GET /setup/link` gave the session of `/setup` | — |
| `account.setup` | `/setup` 확정 | `channel`, `credential_id`, `password_saved` |
| `account.username_change` | `/api/me/username` 변경 | `case_only`, `federation_update_queued` |
| `account.email_update` | `POST /api/me/email` 또는 `POST /api/admin/accounts/email` 성공 | `source` |
| `migration.rauthy_retire.recovery_password` | `retire_rauthy_auth_state`가 복구 비밀번호 발급 (`BO8`) | `reason` |
| `cli.reset_password` | `claire reset-password` 성공 (`BO8`) | `source`, `generated`, `kept_sessions`, `revoked_sessions`, `revoked_oauth_tokens` |
| `account.password_change` | `/api/me/password` 성공 | `other_sessions_revoked`, `oauth_tokens_revoked` |
| `account.provider_key_put` | `PUT /api/me/provider-keys` 성공 | `provider` |
| `account.provider_key_delete` | `DELETE /api/me/provider-keys` 성공 | `provider`, `deleted` |
| `identity.link` | `GET /auth/oidc/{id}/callback` 신원 연결 확정 | `iss`, `provider` |
| `identity.unlink` | `DELETE /api/me/identities/oidc/{id}` 성공 | `iss`, `provider` |
| `idp.update` | `PUT /api/admin/idp` 성공 | `count`, `orphaned` |
| `identity.signup` | `POST /auth/oidc/signup` 성공(행위자·대상 모두 새 계정) | `provider`, `invitation` |
| `idp.secret_set`, `idp.secret_clear` | `PUT`·`DELETE /api/admin/idp/{id}/secret` 성공 | `provider` |
| `idp.backchannel_logout` | `POST /auth/oidc/{id}/backchannel-logout`가 logout token을 받아들임(행위자·대상 모두 그 계정. 세션도 연결도 없으면 기록 없음) | `provider`, `by`(`sid` \| `sub`), `sessions`, `oauth_revoked`(항상 false: logout token은 OAuth 토큰을 폐기하지 않는다) |
| `account.suspend_idp` | IdP 상태 확인이 계정을 정지함(IdP가 grant를 거부. 행위자·대상 모두 그 계정) | `provider`, `trigger`(`scheduler` \| `logout_token`) |
| `account.resume_idp` | 상태 확인이 정지한 계정이 IdP 로그인으로 돌아옴(행위자·대상 모두 그 계정) | `provider` |
| `create_invitation` | `POST /api/invites` 성공 | `public_id`, `max_uses` |
| `revoke_invitation` | `PATCH /api/invites` 성공 | `public_id` |
| `server.invites.update` | `POST /api/admin/server/invites` 성공 | `member_invites_enabled` |
| `server.log_retention.update` | `PUT /api/admin/server/log-retention` 성공 | `old`(앞 값, 없거나 틀리면 null), `new` |
| `server.crawling.update` | `PUT /api/admin/server/crawling` 성공 | `old`(앞 저장 설정 객체, 없거나 틀리면 null), `new`(저장된 설정 객체) |
| `graph_reference_cleanup` | `POST /api/admin/graph/references/cleanup` 성공 | `kb`(번호 또는 `all`), `counts`(`heal_graph` 결과) |
| `alias_correction_settings` | `PUT /api/admin/alias-correction/settings` 성공 | `changed`(설정 이름), `values` |
| `alias_correction_sweep` | `POST /api/admin/alias-correction/sweep`이 일괄 점검을 시작함 | `kb`(번호 또는 `all`) |

- **[코드]** 로그인 성공·실패, 로그아웃, 재인증은 감사 기록에 남기지 않는다. 로그인 실패는 `login_throttle`에만 남는다.
- **[코드]** 조회는 `list_admin_audit`(최근 것부터)이며, 이를 노출하는 HTTP 경로는 없다.

## 10. 외부 IdP 및 OIDC 연동 (P5)

- **[코드] IdP 항목 메타데이터**: `data/auth/idp_providers.json` (권한 `0600`, 원자적 교체 쓰기, 파일 버전 3. 버전 2가 `trusted_signup`, `signup_claim`, `signup_claim_values`를, 버전 3이 `oidc` 항목의 `reauth_max_age`, `reauth_session`을 더했다. 버전 1 파일은 신뢰 가입이 꺼져 있고 필터가 없는 것으로 읽는다. 단계 인증 설정의 읽기 규칙: 버전 3 이전 파일에서 두 값이 모두 없는 `oidc` 항목은 0과 `same`(그때의 동작)이고, 값이 적혀 있으면 버전과 관계없이 그 값을 읽는다. 두 값이 함께 유효하지 않으면 그 항목의 단계 인증을 끄고 경고를 남긴다. `version`이 없으면 버전 1이고, 정수가 아닌 `version`은 버전 3의 규칙으로 읽는다). 읽기(`load_idp_providers`)는 예외를 내지 않고, 파일이 말하는 것보다 항목을 더 열지 않는다: 스위치는 JSON `true`일 때만 켜진 것이고, `trusted_signup`은 `allow_signup`이 참일 때만 참이며, 가입 필터를 읽을 수 없는 항목(클레임 이름이 문자열이 아님, 값 목록이 문자열 목록이 아님 등)은 필터 없음이 아니라 신뢰 가입 꺼짐으로 읽는다. 형식이 틀린 파일·항목은 쓰지 않고 프로세스마다 한 번 경고를 남긴다(손으로 고친 파일이 기동이나 로그인 페이지를 멈추지 않는다). client secret은 이 파일에 절대 넣지 않는다.
- **[코드] client secret (XI9)**: auth.db `idp_client_secrets`에 `SecretService`로 암호화해 둔다(AAD `claire:idp_client_secret:<항목 ID>`). 지원 번들·그래프 번들·로그에 넣지 않는다. `PUT /api/admin/idp/{id}/secret`(본문은 정확히 `{"client_secret": "<문자열>"}`: 비어 있지 않고 4096자 이하, 제어 문자 없음, 아니면 400 `invalid_client_secret`)과 `DELETE /api/admin/idp/{id}/secret`은 관리자 전용이고 단계 인증이 필요하다. 항목이 없으면 404. 응답은 `{"ok": true, "secret_configured": <bool>}`이고 어떤 응답도 값을 돌려주지 않는다(쓰기 전용). `secret_configured`와 토큰 교환에 쓰는 값은 `load_idp_providers`가 auth.db에서 읽는다. 저장된 secret은 같은 IdP에만 남는다: `PUT /api/admin/idp`가 목록에서 뺀 항목, 그 ID로 새로 생긴 항목, `issuer`(맡는 issuer)나 `type`이 바뀐 항목의 secret은 지운다(한 IdP의 secret을 다른 IdP의 토큰 endpoint로 보내지 않는다. 관리자가 다시 설정한다). secret 경로와 목록 저장은 같은 잠금(`_IDP_SAVE_LOCK`)을 쓴다. 값은 앞뒤 공백을 떼고 저장한다. 저장된 것이 없을 때의 `DELETE`는 200이고 감사 기록을 남기지 않는다. auth.db나 마스터 키를 읽지 못하면 secret 없음으로 보고 경고만 남긴다(로그인 페이지의 IdP 목록은 계속 나온다). secret이 바뀌면 그 항목의 OIDC 클라이언트 객체를 새로 만든다. 환경변수 `CLAIRE_OIDC_<ID>_CLIENT_SECRET`과 `/run/secrets/claire_oidc_<id>_client_secret` 파일은 기동 때의 1회 가져오기(`import_idp_client_secrets_once`, `meta` 키 `idp_secret_import_done`. 기동 단계 `import_idp_client_secrets`는 어떤 예외도 경고로 남기고 기동을 멈추지 않는다)만 읽는다([ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md)): 저장된 secret이 없는 항목만 가져오고, 그 뒤에는 읽지 않으며, 변수가 남아 있으면 기동마다 경고를 남긴다(XA10).
- **[코드] 표준 OIDC 코어**: `src/claire/api/oidc.py` (`GitHubAdapter` 및 `hosted_domain` / `hd` 검사는 `BO5`에서 제거; 레거시 `idp_providers.json`의 `"hosted_domain"` 필드는 무시하고 `type="github"` 항목은 경고 로그 후 건너뛴다).
  - `OidcClient`: `/.well-known/openid-configuration` 탐색(24시간 캐시, 문서의 `issuer`가 설정한 issuer와 다르면 `OidcDiscoveryError`: 끝의 `/`는 무시), JWKS 키 캐싱 및 `kid` 불일치 시 1회 강제 리프레시, PKCE S256, ID 토큰의 RS256/ES256 서명 검증(`cryptography`), 클레임(`iss`, `aud`, `azp`, `exp`, `iat`, `nonce`, `tid`) 유효성 검증. `ExternalIdentity`는 `sid`, `auth_time`, 검증된 ID 토큰의 클레임 전체(`claims`)를 준다. `email_verified`는 JSON 불리언 `true`일 때만 참이다. `create_authorization_url`의 `extra_params`가 `prompt`·`max_age` 같은 요청 인자를 더한다.
  - 클라이언트 객체는 IdP 항목마다 하나다(`idp.get_auth_client`, 캐시 키: 항목 내용과 client secret의 해시). 그래서 discovery와 JWKS 캐시가 요청 사이에 남는다. 항목이나 secret이 바뀌면 새 객체를 만든다. 토큰 교환이나 토큰 검증이 실패하면 그 항목의 객체를 버려서(`forget_auth_client`) 다음 요청이 discovery를 다시 읽는다(IdP가 endpoint를 바꾼 경우). `create_authorization_url`의 `extra_params`는 `state`·`nonce` 같은 프로토콜 인자를 바꿀 수 없다(`ValueError`).
- **[코드] 상태 교환 및 재생 방지**: `oidc_states` 테이블에 10분 만료로 `key`, `state`, `nonce`, `code_verifier`, `purpose`, `invitation_id`, `account_id`를 보관하며, `consume_oidc_state`로 1회 조회 즉시 원자적으로 삭제한다.
- **[코드] 초대에 묶인 IdP 가입 (XI5)**: 초대 페이지 `/invite/{code}`는 `enabled`이고 `allow_signup`인 IdP 항목마다 버튼(`data-invite-idp`, `/auth/oidc/{id}/start?invite={code}`)을 그린다. 콜백은 초대를 미리 차감하지 않고 유효성만 확인한 뒤 10분 만료의 암호화된 가입 토큰(AES-GCM, AAD `claire:signup_token`: `invitation_id`, IdP 항목, `iss`, `sub`, 이메일, 표시 이름)을 HttpOnly 쿠키 `claire_oidc_signup`(`Path=/auth/oidc/signup`, `SameSite=Lax`, 10분)에 넣고 `303 /auth/oidc/signup`으로 보낸다. 토큰은 URL에 없으므로 브라우저 기록과 접근 로그에 남지 않는다(결함 XF11). `GET`·`HEAD`·`POST /auth/oidc/signup`은 public, 네트워크 모드 전용이고 `POST`는 본문 형식과 관계없이 동일 origin을 확인한다. 양식(`src/claire/api/templates/idp_signup.html`)은 IdP 항목 이름과 신원(이메일, 없으면 이름 클레임, 없으면 `sub`)을 보이고(`data-signup-identity`: 어느 신원의 가입인지 사람이 본다) USERNAME과 표시 이름을 받는다(초대가 USERNAME을 예약했으면 그 값으로 고정하고 예약 안내를 보인다). IdP가 전달한 `email`이 `src/claire/store/auth_db.py::normalize_and_validate_email`을 통과하면 가입 완료 시 `account_emails`에 `source="oidc_signup"`, `rauthy_synced=False`로 저장하며, IdP가 유효한 이메일을 주지 않은 경우 `idp_signup.html`이 필수 `email` 입력 칸을 그려 `POST /auth/oidc/signup`에서 유효한 이메일 입력을 강제한다. IdP의 이름 클레임은 `validate_display_name`을 통과할 때만 표시 이름 칸에 미리 채운다. 빈 표시 이름을 클레임으로 되돌리지 않는다. 신원에 이미 계정이 있으면(같은 양식을 두 번 제출한 경우 포함) 양식 검사보다 먼저 409를 낸다. 양식 칸의 오류(USERNAME 규칙·예약·퇴역·사용 중, 표시 이름, 이메일 오류, 예약 USERNAME 불일치)는 브라우저에 같은 양식을 오류 문구와 입력값과 함께 400으로 다시 보이고, JSON 클라이언트에는 `{"error": <코드>}`를 낸다(XI4). 양식으로 고칠 수 없는 실패(토큰 만료 `invalid_or_expired_signup_token`, 초대 비활성 410, 신원이 이미 연결됨 409)는 XI4의 페이지를 내고 가입 쿠키를 지운다. 토큰 만료의 다음 단계는 그 토큰의 초대 페이지 `/invite/{code}`다(만료된 토큰도 이 서버가 만든 것이면 초대를 읽는다, `decode_signup_token`). JSON 본문을 보낸 클라이언트는 `Accept` 헤더가 없어도 모든 응답을 JSON으로 받는다. 성공하면 최종 트랜잭션에서 `redeem_invitation_atomic`으로 초대를 차감하고 계정을 만든 뒤 연결을 쓰고(아래 XI3), `account_emails`를 저장하고, owner 세션을 발급하고 가입 쿠키를 지운다. 옛 `/invite/complete`는 별칭 없이 없앴다(404).
- **[코드] 실패 응답 (XI4)**: `/auth/oidc/{id}/start`, `/auth/oidc/{id}/callback`, `/auth/oidc/signup`의 실패는 `idp_failure`가 만든다(존재를 숨기는 404 `Not Found`는 예외다: 모르는 IdP 항목, 싱글 모드, 틀린 초대 코드). 브라우저에는 지역화한 HTML 페이지(`templates/auth_message.html`, `data-auth-message="<코드>"`, 다음 단계 링크 하나, 스크립트 없음)를, JSON을 요청한 클라이언트(`Accept: application/json` 또는 `?json=1`)에는 `{"error": <코드>}`(초대 비활성은 `reason`, `invite_required`는 `message`도)를 낸다. IdP가 준 오류 문구와 토큰 검증 예외 문구는 로그(`claire.api.idp`)에만 남고 응답에는 없다. 로그에는 `log_text`(길이 제한, `repr`)로 넣어서 줄바꿈으로 가짜 로그 줄을 만들 수 없다. 다음 단계 링크(`next_step`, 기본값 없는 필수 인자)는 흐름을 시작한 곳이다: 로그인은 `/login`, 연결은 `/account/security`, 초대 가입은 `/invite/{code}`. state를 읽기 전의 실패와 가입을 끝낼 수 없는 실패(신원에 이미 계정이 있음, 초대 비활성)는 `/login`이다. 세 시작 경로는 `_begin_authorization`을 함께 쓴다: 인가 URL을 먼저 만들고 그 뒤에 state를 저장하므로, IdP에 닿지 못한 시작은 state 행을 남기지 않는다.

  | 상황 | 응답 |
  | :--- | :--- |
  | IdP가 `error=access_denied`를 돌려줌(사람이 취소했거나 IdP가 거부) | 303 `<다음 단계>?notice=idp_cancelled` (`/login`, `/account/security`, `/invite/{code}`가 허용 목록의 안내문을 그린다). JSON 클라이언트는 400 `idp_cancelled` |
  | IdP가 다른 `error=`를 돌려줌 | 400 `idp_error` |
  | state 쿠키·`state`·`code`가 없음, state가 만료·불일치, IdP 항목 불일치, state에 계정·초대 묶음이 없음 | 400 `invalid_callback_parameters`, `invalid_oidc_state`, `provider_mismatch`, `missing_account_binding`, `missing_invitation_binding`, `unsupported_purpose` |
  | ID 토큰 알고리즘이 RS256·ES256이 아님(서명 키가 없는 Authentik의 HS256, 결함 XF8) | 400 `unsupported_id_token_algorithm`: "IdP에서 서명 키를 선택하라"는 관리자 안내 포함 (`OidcUnsupportedAlgorithmError`) |
  | 토큰 교환·ID 토큰 검증 실패(예상하지 못한 예외 포함) | 400 `oidc_verification_failed` |
  | discovery·JWKS를 읽지 못함(시작과 콜백 모두. 연결 시작 `POST /api/me/identities/oidc/{id}/start`는 JSON) | 502 `idp_unavailable` |
  | 초대 코드 시도 제한 | 429 `too_many_attempts`와 `Retry-After` |
  | 연결: 신원이 다른 계정에 연결됨 | 409 `identity_already_linked` |
  | 로그인: 연결 없는 신원 | 403 `invite_required` |
  | 로그인·연결: 계정이 `active`가 아님 | 403 `account_not_active` |
  | 가입: 신원에 이미 계정이 있음 | 409 `identity_already_linked` |
  | 가입: 초대가 만료·소진·폐기됨, 이 IdP 항목이 가입을 허용하지 않음 | 410 `invitation_<사유>`, 403 `signup_disabled_for_provider` |
- **[코드] 신뢰 IdP 가입 (XI8)**: IdP 항목의 `trusted_signup`이 참이면(기본은 거짓), 그 IdP가 인증한 사람은 첫 로그인에서 초대 없이 가입한다. 콜백(목적 `login`)이 연결 없는 신원을 받았을 때 네트워크 모드이고 항목이 `trusted_signup`·`allow_signup`이며 클레임 필터가 맞으면(`signup_claim_matches`) 초대 없는 가입 토큰(`invitation_id` null)을 쿠키에 넣고 `303 /auth/oidc/signup`으로 보낸다. 그렇지 않으면 403 `invite_required`가 그대로다. 필터(XA4): `signup_claim`이 없으면 그 IdP가 인증한 모든 사람이고, 있으면 검증된 ID 토큰의 그 클레임(문자열 또는 문자열 목록)에 `signup_claim_values`의 값이 하나라도 있어야 한다. 필터는 가입 때만 보고, 클레임은 ID 토큰에서만 읽는다. 양식 제출 때 그 항목이 여전히 켜져 있고 가입(초대 없는 토큰이면 신뢰 가입)을 허용하는지, 그리고 맡는 issuer·스위치·클레임 필터가 콜백 때와 같은지 다시 확인한다(가입 토큰의 `entry`가 콜백 때의 `signup_entry_digest`다. 다르면 초대 없는 토큰은 403 `invite_required`, 초대 토큰은 403 `signup_disabled_for_provider`). 필터 없는 신뢰 항목이나 공개 IdP는 누구나 가입할 수 있다는 뜻이므로 관리자가 판단한다. 가입 추적의 기원 `idp`는 그 계정이 지금 관리자여도 그대로다. 감사 기록 쓰기가 실패해도 가입은 끝난다(로그만 남긴다). 가입은 `redeem_invitation_atomic` 없이 XI3의 같은 함수로 계정을 만들고 연결을 `created_account=1`로 쓴다. 두 가입 경로 모두 감사 기록 `identity.signup`(`provider`, `invitation`: 초대 사용 여부)을 남긴다. 가입 추적(§5.4)은 초대 차감이 없고 `created_account=1` 연결이 있는 계정을 기원 `idp`, `signup_method` `oidc`, `signup_idp_entry` 그 항목 ID로 보인다(XA12).
- **[코드] `/admin/idp` 화면 (XI12, XI14, `BO5`)**: 프로토타입 카드가 없다. 표준 OIDC(`type="oidc"`)만 지원하며 `tenant_id`를 포함한다(`github` 및 `hosted_domain` 입력은 제거됨). 항목 카드는 경고(`data-idp-warning`)와 단계 인증 설정(`data-idp-reauth`)을 보이고, 추가·편집 양식에 `reauth_max_age`·`reauth_session` 칸이 있다(기본값 없음). 서버는 요약 카드와 클라이언트 패널 호스트(`admin-idp-host`, `console_host`)만 그리고, `console_admin.js`의 `initIdpSection`이 부트스트랩 `idp_providers`로 호스트 안에 IdP 항목마다 카드 하나(`data-idp-entry="<ID>"`)와 추가 양식 카드(`data-idp-add`)를 `ClaireConsoleUI`로 그린다(인라인 style 없음). 항목 카드: 스위치 셋(`data-idp-switch="enabled|allow_signup|trusted_signup"`. 신뢰 가입은 초대 가입이 켜져 있을 때만 켤 수 있고, 초대 가입을 끄면 함께 꺼진다), issuer·client ID·scope·가입 필터·연결된 계정 수, 복사 버튼이 있는 URL 셋(콜백, back-channel logout, post-logout redirect), 쓰기 전용 secret 칸(`data-idp-secret-form`: 값은 요청 전에 지우고 다시 보이지 않는다. 상태 표시 `data-idp-secret-state`)과 삭제 버튼, IdP 점검(`data-idp-check` → `data-idp-check-result`), 모든 필드의 편집 양식(`data-idp-edit-form`. 항목 ID는 바꿀 수 없다), 항목 삭제(`data-idp-remove`). 저장은 모두 목록 전체를 `PUT /api/admin/idp`로 보내고, 401에는 단계 인증 대화상자를, 409 `idp_entry_has_links`에는 확인 대화상자를 띄운 뒤 다시 보낸다. 항목 검사 오류는 코드의 문구(`console.js.admin.idp.error.<코드>`)와 그 항목 ID로 보인다. 저장 뒤에는 `GET /api/admin/idp`로 다시 읽어 그린다(열어 둔 편집 양식과 포커스를 유지한다. 목록을 읽지 못하면 "저장은 됐지만 새 목록을 읽지 못했다"고 알린다). 저장이 거부되거나 네트워크 오류가 나면 카드를 다시 그리지 않아 입력한 값이 남고, 스위치만 저장된 상태로 되돌린다. 저장은 한 번에 하나만 한다(`aria-busy`: 진행 중의 다른 변경은 시작하지 않는다). 추가 양식으로 만든 새 항목은 꺼진 상태(`enabled: false`, 가입 스위치도 꺼짐)다: secret을 설정하고 점검한 뒤 켠다. 스위치는 항목 이름이 든 접근성 이름과 ID(`idp-<ID>-<스위치>`)를 가진다.
- **[코드] IdP 점검 (`POST /api/admin/idp/{id}/check`, XI12)**: 관리자 전용. `check_idp_entry`가 캐시 없이 요청당 10초 제한으로 discovery 문서와 JWKS를 읽어 알려 준다: `discovery`(`reachable`, `error`), `issuer`(`configured`, `document`, `match`), `endpoints`(`authorization_endpoint`, `token_endpoint`, `jwks_uri`, `end_session_endpoint`), `backchannel_logout_supported`, `backchannel_logout_session_supported`, `signing_algorithms`(`supported`, Claire가 받는 `accepted`: RS256·ES256), `offline_access_listed`, `jwks`(`reachable`, `error`, `key_types`), `secret_configured`. 두 요청은 각각 요청 전체에 10초 제한이 있고, redirect를 따라가지 않고, 본문을 1 MB까지만 읽는다. discovery 문서의 `jwks_uri`는 `https`(개발 환경에서만 `http`), 호스트 있음, 사용자 정보 없음이어야 요청한다(아니면 `jwks.error`가 `not_https`). 오류 값: `unreachable`, `http_<상태>`, `not_json`, `timeout`, `too_large`, `invalid_url`, `no_jwks_uri`, `not_https`. IdP의 오류 문구는 응답에 넣지 않는다. 응답은 `Cache-Control: no-store`다.
- **[코드] `GET /api/admin/idp`**: 항목마다 저장 필드와 `secret_configured`, `linked_accounts`(그 항목의 issuer로 된 연결이 있는 계정 수), IdP에 복사해 넣을 URL 셋(`callback_url`, `backchannel_logout_url`, `post_logout_redirect_url`), `warnings`를 준다(`idp_entry_payload`).
- **[코드] 항목 경고 (XI14)**: 위험하거나 계정이 잠기는 설정도 저장을 막지 않고 경고로 알린다(`idp_entry_warnings`, 카드의 `data-idp-warning="<코드>"`). `trusted_no_filter`(필터 없는 신뢰 가입: 그 IdP의 모든 사람이 가입), `trusted_disabled`(꺼진 신뢰 항목: 그 항목으로만 로그인하는 계정이 로그인하지 못한다), `issuer_shared`(같은 issuer의 항목이 또 있다: 연결과 신뢰 가입을 함께 쓴다), `signup_without_offline_access`(가입이 켜져 있는데 scope에 `offline_access`가 없다), `enabled_without_secret`. `/admin/idp`의 부트스트랩 `idp_providers`도 같다.
- **[코드] 신뢰 IdP에서 온 계정의 비밀번호 규칙 (XI11, XA1–XA3)**: `auth_db.managing_idp_entry(conn, data_dir, account_id)`는 계정에 `created_account = 1` 연결이 있고 그 연결의 issuer를 맡는 IdP 항목이 지금 `trusted_signup`이면 그 항목을 준다. `/setup`이나 로컬 가입으로 만든 계정은 신뢰 항목을 나중에 연결해도 해당하지 않는다(XA1: 관리자는 IdP가 멈춰도 비밀번호로 로그인한다). 규칙은 사용 시점에 적용하고 저장된 비밀번호 행은 지우지 않으므로, 관리자가 신뢰를 끄면 규칙이 끝난다(XA2). 관리되는 계정에 대해:
  - `POST /login`: 비밀번호가 맞아도 세션 없이 401과 IdP 이름 문구(§5.2).
  - `POST /api/auth/reauth`, `POST /api/me/password`: 409 `password_managed_by_idp` (내장 OAuth AS `/oauth/authorize`·`/device`는 Claire 세션 쿠키를 공유한다).
  - IdP 항목 파일이 있는데 읽을 수 없으면, IdP 가입이 만든 계정은 관리되는 것으로 본다(파일이 깨졌다고 저장된 비밀번호가 쓸 수 있게 되지 않는다).
  - `GET /api/me/identities`: 항목마다 `managed`(그 계정의 기원 연결이면 true). `DELETE /api/me/identities/oidc/{id}`: 기원 연결이면 409 `identity_managed_by_idp`(XA3: 해제하면 IdP의 통제가 끝나고 비밀번호가 다시 쓸 수 있게 된다). 해제에 성공하면 감사 기록 `identity.unlink`(`iss`, `provider`)를 남긴다.
  - 콘솔: `auth_db.usable_password`(비밀번호가 있고 관리되지 않음)가 "비밀번호를 쓸 수 있는가"의 기준이다(부트스트랩 `reauth.password`, 재인증 카드, USERNAME 변경의 `data-reauth-mode`). `/account/security`는 비밀번호 양식 대신 안내(`data-account-managed`: "이 계정은 {IdP}(으)로 로그인합니다")를 그리고, 기원 연결에는 해제 버튼 대신 "이 계정의 로그인 수단"(`data-identity-managed`)을 보인다.
- **[코드] 세션 종료 (XI10)**:
  - **최대 수명 (XA5)**: IdP 로그인(가입 직후 세션 포함)이 만든 owner 세션은 `IDP_SESSION_MAX_AGE_SECONDS = 43200`(12시간)의 고정 최대 수명을 가진다(claire.db v58 `auth_sessions.max_expires_at`, [SCHEMA_VERSIONING.md](SCHEMA_VERSIONING.md) v58). 슬라이딩 연장은 그 시각을 넘지 않고, 세션 검사(`validate_session_binding`, `validate_session_scope`)는 `expires_at`과 관계없이 최대 수명이 지난 세션을 거부한다. 레거시 `db.exchange_session_token` 역시 최대 수명이 있는 세션을 받지 않는다(HTTP `GET /?t=` 로그인 링크 교환은 `RC0`에서 퇴역). 지나면 IdP로 다시 로그인한다(IdP 세션이 살아 있으면 묻지 않는다).
  - **IdP 세션 기록 (XA7)**: `_issue_idp_session`이 세션을 만들면서 auth.db `idp_sessions`에 `session_nonce`(claire.db `auth_sessions.nonce`), 계정, IdP 항목, `iss`, `sub`, `sid`, ID 토큰, 만료 시각을 적는다. 외부 신원 데이터는 claire.db·그래프 번들·지원 번들에 넣지 않는다.
  - **Back-channel logout** (`POST /auth/oidc/{id}/backchannel-logout`, public, 두 모드): IdP 서버가 form 필드 `logout_token`을 보낸다. 쿠키와 `Origin`이 필요 없다. 성공은 빈 본문의 200, 받아들이지 않은 토큰과 처리 실패는 `400 {"error": "invalid_request"}`이고 둘 다 `Cache-Control: no-store`다(핸들러에 닿기 전의 미들웨어 응답은 그대로다: 본문이 1 MB를 넘으면 413, `Host`가 공개 호스트가 아니면 421). 거부한 토큰은 info 로그만 남긴다. 캐시에 없는 `kid`의 토큰이 JWKS를 다시 읽게 하는 일은 IdP 항목마다 60초에 한 번이다(`JWKS_FORCED_REFRESH_INTERVAL`). 검사(`OidcClient.verify_logout_token`, OpenID Connect Back-Channel Logout 1.0): IdP 항목의 JWKS로 서명 확인(RS256·ES256), `iss`가 issuer와 같음, `aud`에 client ID, `iat`가 있고 서버 시각과 5분(+60초 여유) 안, `exp`가 있으면 지나지 않음, `events`에 `http://schemas.openid.net/event/backchannel-logout` 키, `nonce` 없음, `sid` 또는 `sub` 있음, `jti` 있음. `jti`는 `idp_logout_jti`에 적어 같은 issuer의 같은 `jti`를 두 번 받지 않는다. `oidc` 항목만 받는다.
  - **logout token의 효과 (수정된 XA6)**: `sid`가 있으면 그 IdP 항목과 `sid`로 기록된 Claire 세션을 지우고, 같은 `sub`의 세션 가운데 `sid` 기록이 없는 것도 지운다(어느 세션인지 불확실하면 끝낸다, XM11). `sid`가 없으면 그 IdP 항목 로그인에서 온 세션 가운데 그 `sub`의 것과 `(iss, sub)`로 연결된 계정의 것을 모두 지운다(연결을 해제한 뒤에도 그 신원의 세션을 찾는다). 처리는 auth.db 한 트랜잭션이다(`apply_logout_token`): `jti`를 적고, claire.db의 세션을 먼저 지우고, 그 뒤에 `idp_sessions` 행을 지운다. claire.db가 실패하면 트랜잭션을 되돌려 400을 내므로 IdP가 같은 토큰을 다시 보낼 수 있다. 비밀번호 로그인 세션과 OAuth 토큰은 그대로다(logout은 제거가 아니다). 감사 기록의 `oauth_revoked`는 항상 false다. 다만 logout은 제거의 신호일 수 있으므로, IdP에 200을 답한 뒤(응답의 background task: IdP가 확인을 기다리지 않는다) 2초(`IDP_LOGOUT_CHECK_DELAY_SECONDS`)를 기다리고 그 logout의 계정마다 아래 "IdP 상태 확인"을 바로 한 번 실행한다(grant가 없는 계정은 건너뛴다). 그 확인이 계정을 정지하면 감사 기록 `account.suspend_idp`의 `trigger`가 `logout_token`이고 `AccountStore.suspend`가 활성 OAuth 토큰(`oauth_tokens`)도 즉시 폐기한다(`XD3`). 확인의 오류는 logout의 결과를 바꾸지 않는다. IdP는 자기 작업을 끝내기 전에 logout token을 보낼 수 있어서(Keycloak의 "모든 세션 로그아웃"에서 실측) 이 확인의 결과는 IdP의 시점에 달려 있다. 보장은 15분 주기의 확인이다.
  - **RP-initiated logout (XA8)**: §5.2의 `POST /logout`.
- **[코드] IdP 상태 확인 (XI13, XA13–XA17)**: IdP가 사람을 제거하거나 정지하면, IdP 가입으로 만든 계정(기원 연결 `created_account = 1`)의 모든 Claire 서비스가 멈춘다. 코드는 `accounts_routes/idp_status.py`다.
  - **grant 저장 (XA13, XA14)**: 콜백은 토큰 응답에서 offline grant(`offline_grant_token`)를 고른다: `refresh_token`이 있고 응답의 `scope`에 `offline_access`가 있어야 한다. 응답에 `scope`가 없으면 요청한 scope(IdP 항목의 `scopes`)로 본다(RFC 6749 §5.1). Keycloak은 `offline_access` 없이도 브라우저 세션에 묶인 refresh token을 주므로 토큰만으로는 판단하지 않는다(XM6). 가입(초대·신뢰 모두)은 grant를 가입 토큰과 함께 서버에 두었다가(`idp_pending_signups`) 계정을 만든 뒤 auth.db `idp_account_grants`에 암호화해 넣는다(AAD `claire:idp_account_grant:<계정 ID>`). 그 계정이 기원 연결로 로그인하거나 IdP 단계 인증을 할 때마다 새 grant로 바꾼다. 다른 계정(비밀번호·초대로 만들고 IdP를 나중에 연결한 계정)은 grant를 저장하지 않는다.
  - **offline grant 없는 가입 거부 (XA14)**: `oidc` 항목의 가입에서 offline grant가 없으면 콜백이 403 `offline_access_required` 페이지(관리자 안내 포함)를 내고 아무것도 만들지 않는다. 가입 양식 제출도 다시 확인한다(보관한 grant가 없으면 403 `offline_access_required`; 계정도 초대 차감도 없음). scope에 `offline_access`가 없는 가입 항목은 저장되지만 `/admin/idp`에 경고 `signup_without_offline_access`가 보인다. `offline_access` scope를 쓰지 않는 IdP의 `oidc` 항목은 로그인·연결에는 쓸 수 있지만 가입에는 쓸 수 없다.
  - **스케줄러 (XA13)**: API 프로세스 lifespan의 `idp_status.run_scheduler`가 기동 60초 뒤에 첫 실행을 하고 15분마다(`IDP_ACCOUNT_CHECK_INTERVAL_SECONDS = 900`) grant가 있는 계정을 하나씩 확인한다(`run_cycle` → `check_account`). `active`가 아닌 계정은 건너뛴다. `oidc`는 token endpoint에 `grant_type=refresh_token`을 보내고(`OidcClient.refresh`), 응답의 새 refresh token을 다른 일보다 먼저 저장한다(Authentik의 refresh token은 한 번만 쓸 수 있다, XM3). 계정 하나의 확인은 프로세스 안에서 한 번에 하나만 돈다(계정별 `asyncio.Lock`: 스케줄러와 logout token 직후 확인이 같은 토큰을 동시에 쓰지 않는다. API는 프로세스 하나로 돈다). 확인은 grant를 받은 IdP 항목(`grant_entry`: grant의 `provider_id`가 그 issuer를 아직 맡으면 그 항목, 없으면 그 issuer를 맡는 첫 항목)의 client로 보낸다. 같은 issuer를 맡는 두 항목은 client가 다를 수 있고, IdP는 다른 client가 보낸 refresh token을 거부하기 때문이다. IdP 요청과 새 토큰 저장은 프로세스 종료(task 취소)에도 끊기지 않는 한 단계다(`asyncio.shield`). 새 토큰 저장이 DB 오류로 실패하면 두 번 더 시도한다. 한 주기에서 어느 항목의 IdP가 답하지 않으면(`error:network`·`error:timeout`·`error:discovery`) 그 항목의 나머지 계정은 다음 주기로 미룬다(계정마다 같은 timeout을 기다리지 않는다). 주기마다 만료된 `idp_pending_signups`·`idp_sessions`·`idp_logout_jti` 행도 지운다.
  - **결과**: `ok` — 변화 없음. `invalid_grant`(`400`·`401`의 `error = invalid_grant`) — IdP가 지금 그 사람을 받아들이지 않는다: 바로 정지한다(Keycloak의 "모든 세션 로그아웃"도 offline token을 무효로 만들어 이 결과가 된다, XM2). 그 밖의 실패(`error:<코드>`: `network`, `timeout`, `http_503`, `invalid_client`, `discovery`, `no_idp_entry`, `grant_unreadable` 등)는 그 사람에 대해 알려 주는 것이 없으므로 계정을 바꾸지 않고 다음 실행에서 다시 한다. 결과와 시각은 `idp_account_grants.last_check_result`·`last_check_at`에 남는다.
  - **정지 (XA15)**: 먼저 `idp_account_grants.suspended_by_idp_at`을 적고(표시 없이 정지된 계정은 IdP 로그인으로 돌아올 수 없기 때문이다), `AccountStore.suspend`(세션·OAuth 토큰·코드·대기 중 인가 요청 삭제. 로그인·API·MCP·Telegram 봇·백업·알림·연합 actor는 `active` 계정이 필요하다)를 하고, 감사 기록 `account.suspend_idp`를 남긴다. 관리자 계정과 `active`가 아닌 계정은 바꾸지 않는다.
  - **복귀 (XA16)**: `suspended_by_idp_at`이 있는 정지 계정의 기원 신원이 IdP 로그인에 성공하면 콜백이 새 grant를 저장하고, 계정을 재개하고(`account.resume_idp`), 표시를 지우고, 로그인시킨다(재개 전에 새 grant를 넣으므로 상태 확인이 거부된 옛 grant를 `active` 계정에 쓰는 일이 없다). 기원 연결이 아닌 다른 연결로 로그인하면 재개하지 않는다. `oidc` 항목인데 그 로그인에 offline grant가 없으면 재개하지 않고 `offline_access_required` 페이지를 낸다(재개해도 다음 확인이 다시 정지하기 때문이다). 관리자가 한 정지에는 표시가 없으므로 그대로 403 `account_not_active`다. 관리자가 `/api/admin/accounts`로 재개하거나 정지하면 표시를 지운다. 상태 확인이 정지한 계정에 관리자가 "정지"를 하면 200이고 그 정지는 관리자의 정지가 된다(IdP 로그인으로 풀리지 않는다).
  - **grant의 수명**: 기원 연결을 해제하면(`unlink_account_identity`) grant 행도 지운다. purge는 다른 로그인 행과 함께 지운다(§8).
  - **업그레이드 단계 (XA17)**: 기동 단계 `end_sessions_of_accounts_without_grant`가 IdP 가입으로 만들었지만 grant가 없는 계정의 브라우저 세션을 auth.db마다 한 번 지운다(`meta` 키 `idp_grant_upgrade_done`). 다음 IdP 로그인이 grant를 저장한다. 운영자 작업이 없고, 오류가 나도 기동을 막지 않는다(다음 기동에 다시 한다). 그 계정의 OAuth 토큰은 그대로다.
  - **`/admin/idp`의 상태 카드**: `GET /api/admin/idp`의 `status_check`(부트스트랩 `idp_status_check`, `status_report`)가 `interval_seconds`, `checked_accounts`(grant가 있는 `active` 계정 수)와 세 목록을 준다. `outside_check`는 IdP 가입으로 만들었지만 grant가 없는 `active` 계정(확인 밖: IdP에서 제거해도 멈추지 않는다), `failures`는 마지막 확인이 `error:*`인 `active` 계정(`result`, `at`), `suspended_by_idp`는 확인이 정지한 계정(`at`)이다. 항목은 `public_id`, `username`, `status`, `entry`다. 콘솔은 카드 `data-idp-status`에 확인 대상 수(`data-idp-status-checked`)와 목록(`data-idp-status-list="<이름>"`)을 그리고, 목록이 모두 비면 안내(`data-idp-status-ok`)를 보인다. IdP 항목도 IdP 계정도 없는 서버에는 카드가 없다.
  - **운영에서 알아 둘 점**: ① IdP 항목의 `client_id`를 IdP의 다른 client로 바꾸면 IdP가 옛 client의 refresh token을 거부하므로, 다음 주기에 그 항목으로 만든 계정이 모두 정지된다(각자 IdP로 다시 로그인하면 돌아온다). client secret만 틀리면 `invalid_client`라서 계정은 바뀌지 않는다. ② 목록에서 뺀 IdP 항목의 계정은 `error:no_idp_entry`로 `failures`에 남고 계속 동작한다. ③ 신뢰 항목이 아닌 항목으로 만든 계정은 비밀번호를 정하고 기원 연결을 해제할 수 있고(XA3), 그러면 상태 확인 밖으로 나간다.
- **[코드] 계정 생성 함수 하나 (XI3)**: 로컬 초대 가입(`invites.py`)과 IdP 가입(`idp.py`)은 `store.accounts.create_member_account`(계정 행과 개인 KB 행을 claire.db 한 트랜잭션으로 만들고 커밋)를 함께 쓴다. IdP 가입은 claire.db 커밋이 끝난 뒤에 auth.db에 연결을 쓰고(`link_account_identity(..., created_account=True)`), 연결 쓰기가 실패하면(충돌 `IdentityAlreadyLinkedError` 포함) `discard_new_member_account`로 방금 만든 계정 행과 개인 KB 행만 지운다(`create_member_account`가 돌려준 `NewMemberAccount`의 계정 ID·KB ID·생성 시각으로 정확히 지정하고, 두 행이 그대로 있지 않으면 아무것도 지우지 않고 `RuntimeError`). 계정을 만들기 전에도 신원이 이미 연결됐는지 확인하므로, 보통의 충돌은 계정을 만들지 않는다. 이 삭제가 실패하면 첫 오류가 응답을 정하고(충돌이면 409), 로그인 수단이 없는 그 계정의 ID를 `claire.api.idp` 로그에 error로 남긴다. 초대 횟수는 `redeem_invitation_atomic`의 보상이 되돌린다. 불변식: claire.db가 커밋하지 않은 계정 ID를 가리키는 연결은 없다. `accounts.id`는 `AUTOINCREMENT`라서 지운 행의 ID를 뒤의 계정이 받지 않는다. 차감 기록의 방식은 `oidc:<IdP 항목 ID>`다(예전 행은 `oidc`). API(`/api/invites`의 `joined_users[].method`, 가입 추적의 `signup_method`)는 `split_redemption_method`로 나눈 종류(`local` | `oidc`)를 내고, IdP 항목 ID는 `idp_entry`·`signup_idp_entry`로 따로 낸다. 프로세스가 계정 커밋과 연결 기록 사이에서 죽으면 로그인 수단이 없는 계정이 남는다. 관리자는 `/admin/accounts`에서 그 USERNAME의 계정을 purge하고, 같은 USERNAME을 다시 쓰게 하려면 퇴역 USERNAME을 해제한다(§5.7). `link_account_identity`의 `created_account`는 기본값이 없는 필수 인자다. 차감 기록은 `pending`으로 남고 `prune_stale_redemptions`가 10분 뒤에 횟수를 되돌린다.
- **[코드] 미연결 신원 로그인 방어**: 초대 없이 IdP로 로그인하려는 시도 중 미연결 신원은 가입을 자동 생성하지 않고 403 `invite_required` 페이지("초대가 필요합니다")를 반환한다 (§12-5).
- **[코드] 인증된 계정 연결**: `POST /api/me/identities/oidc/{id}/start`는 `owner` 권한 및 단계 인증(`require_recent_auth`)을 통과해야 시작할 수 있다. 연결 해제(`DELETE /api/me/identities/oidc/{id}`) 시 유일한 인증 수단(비밀번호 없음 + 마지막 신원)인 경우 해제를 거부한다.
- **[코드] IdP 항목 저장 (`PUT /api/admin/idp`, 작업 단위 XI1)**: 관리자 전용이며 단계 인증(`require_recent_auth`)이 필요하다. 본문은 `{"providers": [...], "confirm_orphans": <bool>}`이고 목록 전체를 바꾼다. `parse_idp_entries`가 항목마다 검사하고, 오류가 하나라도 있으면 아무것도 바꾸지 않고 `400 {"error": <코드>, "index": <항목 순번>}`을 낸다.

  | 필드 | 규칙 | 오류 코드 |
  | :--- | :--- | :--- |
  | `id` | `^[a-z0-9][a-z0-9-]{0,31}$`, 목록 안에서 유일 | `invalid_idp_id`, `duplicate_idp_id` |
  | `type` | `oidc` (`BO5`에서 `github` 제거) | `invalid_idp_type` |
  | `display_name` | 1–64자, `validate_display_name` 규칙, 공백만으로는 안 됨 | `invalid_display_name` |
  | `client_id` | 비어 있지 않고 255자 이하 | `invalid_client_id` |
  | `issuer` | 사용자 정보·query·fragment·공백·제어 문자가 없는 512자 이하의 절대 `https` URL(`http`는 `CLAIRE_ENVIRONMENT=development`에서만), 포트는 유효한 숫자 | `invalid_issuer` |
  | `scopes` | 공백 없는 문자열의 목록 (`openid` 필수) | `invalid_scopes` |
  | `enabled`, `allow_signup`, `trusted_signup` | JSON 불리언. `trusted_signup`은 `allow_signup`이 참일 때만 | `invalid_flags` |
  | `signup_claim`, `signup_claim_values` | 둘 다 null(값 목록은 빈 목록도 됨), 또는 공백 없는 1–64자 클레임 이름과 비어 있지 않은 255자 이하 문자열 1–20개. 클레임 이름은 ID 토큰의 최상위 키 하나다(중첩 클레임은 IdP에서 평평한 클레임으로 내보내야 한다) | `invalid_signup_claim` |
  | `tenant_id` | null 또는 문자열 (`hosted_domain`은 `BO5`에서 제거) | `invalid_request` |
  | `reauth_max_age`, `reauth_session` | 0–300의 정수와 `same` 또는 `new`(기본값 없음, 관리자가 준다) | `invalid_reauth` |

  로그인은 연결을 `(iss, sub)`로 찾는다. 그래서 고아 검사(`orphaned_idp_entries`)는 issuer 기준이다: 옛 목록의 항목이 맡던 issuer(끝의 `/`를 뺀 `issuer`)에 연결이 있고 새 목록에 그 issuer를 맡는 항목이 없으면 고아다. 항목을 빼거나 그 `issuer`를 바꾸면 생기고, issuer가 같은 채로 항목 ID만 바꾸면 생기지 않는다. 고아가 생기는 요청은 `confirm_orphans: true`가 없으면 `409 {"error": "idp_entry_has_links", "linked_accounts": <고아 연결이 있는 계정 수>, "entries": [{"id", "change": "removed"|"issuer", "linked_accounts"}]}`을 내고 아무것도 바꾸지 않는다. 검사와 파일 쓰기는 프로세스 안에서 잠금 하나(`_IDP_SAVE_LOCK`)로 묶는다. 본문 자체의 오류(`providers`가 목록이 아님, `confirm_orphans`가 불리언이 아님)는 `index` 없는 `400 invalid_request`다. 모르는 키는 무시한다. 콘솔(`console_admin.js`의 `saveList`)은 401 `reauth_required`에 단계 인증 대화상자를, 이 409에 확인 대화상자를 띄운 뒤 다시 보낸다. 감사 기록 `idp.update`의 `detail`은 `count`와 `orphaned`(확인하고 바꾼 항목 ID 목록)다.
- **[설정 절차] Keycloak과 Authentik (실측한 설정, `tests/idp_stack/`의 realm·blueprint와 같다)**: Claire에서는 `/admin/idp`에서 IdP 항목을 추가하고(issuer, client ID, scope), client secret을 설정하고, 항목 카드의 URL 셋을 IdP에 복사해 넣고, "IdP 점검"으로 확인한다.
  - **Keycloak 26.x** (issuer `https://{host}/realms/{realm}`): 클라이언트를 confidential(Client authentication 켬), Standard flow만, PKCE `S256` 필수로 만든다. Valid redirect URIs에 콜백 URL, Valid post logout redirect URIs에 post-logout redirect URI, Backchannel logout URL에 back-channel logout URL을 넣고 "Backchannel logout session required"를 켠다(logout token에 `sid`가 들어간다. 끄면 `sub`만 온다). 가입 필터를 쓰려면 클라이언트에 Group Membership mapper를 더한다(Token Claim Name `groups`, Full group path 끔, Add to ID token 켬). 그룹이 없는 사용자는 `groups` 클레임 자체가 없다. `realm_access.roles` 같은 중첩 클레임은 필터가 읽지 못한다.
  - **Authentik 2026.x** (issuer `https://{host}/application/o/{slug}/`): OAuth2/OpenID provider를 confidential로 만들고 **Signing Key를 선택한다**(없으면 HS256으로 서명해서 Claire가 거부한다). Subject mode는 바뀌지 않는 값(`Based on the User's hashed ID` 또는 UUID)으로 둔다. Redirect URIs에 콜백 URL과 post-logout redirect URI(형식 logout)를 넣고, Logout URI에 back-channel logout URL, Logout Method를 Back-channel로 둔다. Scope mapping에 `openid`, `email`, `profile`을 넣는다(`groups`는 profile scope가 준다). Authentik의 `email_verified`는 기본 `false`다(Claire는 이 값을 판단에 쓰지 않는다).
  - **Back-channel logout과 WAF·CDN**: IdP 서버가 브라우저 없이 `POST https://{CLAIRE_FQDN}/auth/oidc/{id}/backchannel-logout`를 보낸다(form 필드 `logout_token`, 쿠키·`Origin` 없음, `Host`는 설정한 URL의 호스트). Claire 앞의 WAF나 CDN에서 이 경로의 브라우저 확인(챌린지, 봇 차단)을 꺼야 한다. IdP 서버에서 Claire의 공개 호스트 이름으로 가는 경로가 있어야 하고, Claire 서버에서도 IdP의 issuer 호스트(토큰 endpoint, JWKS)로 가는 경로가 있어야 한다.
  - **단계 인증 설정 (XI14)**: Keycloak은 `reauth_max_age` 0, `reauth_session` `same`. Authentik은 `reauth_max_age` 1, `reauth_session` `new`.
  - **알려진 한계 (실측, 설계 문서 §5.1·§8.2)**: Keycloak은 IdP 브라우저 세션이 없는 상태에서 `offline_access`를 요청한 로그인에 브라우저 세션을 남기지 않는다. 그래서 그 뒤의 로그인은 SSO가 되지 않고, 사용자 로그아웃에 logout token이 오지 않는다(XM1). Authentik은 RP-initiated logout 뒤에도 자기 브라우저 세션을 유지한다(XM7). 세션 최대 수명 12시간과 위의 "IdP 상태 확인"이 보장이다. Keycloak 관리자의 "모든 세션 로그아웃"은 offline token도 무효로 만들므로 상태 확인이 그 계정을 정지한다. 그 사람은 IdP로 다시 로그인하면 돌아온다(XM2).
  - **offline access (가입에 필수, "IdP 상태 확인")**: 가입을 허용하는 `oidc` 항목은 scope에 `offline_access`를 넣는다. 없으면 가입이 `offline_access_required`로 거부된다. Keycloak은 클라이언트의 optional client scope에 `offline_access`를 두고 사용자가 `offline_access` 역할(기본 역할에 있음)을 가진다. Authentik은 provider의 scope mapping에 `offline_access`를 넣는다.
- **[테스트 스택] 실제 IdP 개발 스택 (XI7)**: `tests/idp_stack.py`가 Docker로 실제 Keycloak과 Authentik을 띄우고(realm·blueprint를 실행마다 생성: 클라이언트 `claire`, PKCE S256, 그룹 `claire-users`, 사용자 `alice`·`bob`, `offline_access`, back-channel logout URL), 브라우저 없는 로그인 드라이버와 관리 작업(사용자 비활성화·활성화·삭제, 세션 종료)을 준다. 고정한 이미지(2026-11-29): `quay.io/keycloak/keycloak:26.8.2`, `ghcr.io/goauthentik/server:2026.8.7`, `postgres:16-alpine`(상수 `KEYCLOAK_IMAGE`·`AUTHENTIK_IMAGE`·`POSTGRES_IMAGE`, 환경변수 `CB_IDP_KEYCLOAK_IMAGE` 등으로 바꾼다). `tests/test_idp_stack_selfcheck.py`(32건, `CB_IDP_TEST=1`과 Docker가 있을 때만 실행, 약 5분)는 Claire 코드 없이 두 IdP의 동작을 측정해 단언한다. 측정한 사실과 설계 전제와 다른 점은 [EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md](../design/EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md) §5.1·§5.2에 있다. 컨테이너에서 호스트의 서버에 닿으려면 서버가 `0.0.0.0`(또는 게이트웨이 주소)에서 들어야 한다(`127.0.0.1`만으로는 닿지 않는다). IdP의 back-channel POST는 설정한 logout URL의 호스트를 `Host`로 보낸다. Claire는 자기 공개 호스트 이름에만 답하므로(다른 `Host`는 421) IdP에 넣는 세 URL은 Claire의 공개 origin으로 만든 것이어야 한다(`GET /api/admin/idp`가 주는 값). 개발에서 컨테이너와 브라우저가 함께 쓰는 공개 origin은 `http://<docker0 게이트웨이 IPv4>:<포트>`다(`host.docker.internal`은 개발용 공개 URL로 쓸 수 없다). `tests/test_idp_docker.py`(14건, 같은 조건, 약 3분)는 실제 `serve-api` 프로세스를 두 IdP에 연결해 신뢰 가입과 grant, 상태 확인(비활성화 → 정지, 활성화 뒤 재로그인 → 복귀, 삭제 → 정지), back-channel logout, 제거 신호인 logout token 뒤의 즉시 정지, IdP 단계 인증(Keycloak 0·`same`, Authentik 1·`new`), Claire 로그아웃의 end-session 이동, IdP 점검을 확인한다.
- **[결함·완성 설계]** 2026-11-28 코드 대조로 확인한 결함(XF1–XF13), 공백(XG1–XG6), Keycloak·Authentik 호환 표, 설계 항목(XD1–XD4)과 작업 단위(XI1–XI13)는 [EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md](../design/EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md)에 있다. 구현된 작업 단위: XI1–XI14(XI7은 개발 스택과 실측. XM1–XM13 항목은 설계 문서 §8.2).
- **[코드] 내장 OAuth 2.1 인가 서버와 Rauthy 퇴역 (`BO1`–`BO9`)**: Rauthy 사이드카, `CLAIRE_AUTH_OIDC_ONLY`, Rauthy admin gate(`_claire_gate/*`), Rauthy 비밀번호 정책(`/api/admin/rauthy-password-policy`)은 모두 퇴역·제거되었다. 로컬 `scrypt` 비밀번호와 표준 OIDC 외부 IdP 계정은 하나의 세션 계층(`__Host-claire_session`)을 공유하며, `src/claire/api/oauth.py`와 `src/claire/api/oauth_cimd.py`가 내장 OAuth 2.1 인가 서버(CIMD, DCR, PKCE `S256`, RFC 8707 `resource`, RFC 8628 Device Flow, `sha256:` 불투명 토큰, `/api/me/oauth/grants`)를 제공한다([API_AND_MCP_GUIDE.md](API_AND_MCP_GUIDE.md) §2.5, §3.1).

## 11. Syndication 병합 기반 (P6)

- **[코드] 루트 고유 기능 경로 및 프로토타입 분리 (G8, N5)**: `/syndication`(현재 구현된 실데이터 기반 리더·지식베이스 적재 워크스페이스)은 루트 전용 `_system("read")` 라우트이며, 옛 `/prototype/syndication`은 지웠다(RD20, 404; 정적 프로토타입은 `prototype` 역할 호스트, [EXTERNAL_ACCESS.md](EXTERNAL_ACCESS.md)). `/syndication/preferences`는 `_system("owner")`의 호환 302다(§5.10). 비인증 요청은 차단되며 Gate G8이 충족된다. 유저네임 하단 경로(`/@{username}/syndication`)나 테마 접두 경로(`/themes/{number}/syndication`)는 404 Not Found를 반환하며(N5), `@username`은 루트 프로필/워크스페이스(`/@{username}/`) 및 기능 내 타 유저 호출 용도로만 사용한다.
- **[코드] 발행 주체 귀속**: `POST /api/syndication/dispatch`(`_system("write")`)는 호출자의 `Principal.account_id`를 판별하여 `syndication_dispatches.dispatched_by_account_id`에 영구 기록한다(단일 모드는 관리자 1). 기존 `dispatched_by_user_id` 열은 하위 호환을 위해 보존된다.
- **[코드] 연결 계정 테이블 제거**: 쓰이지 않던 `syndication_accounts`(토큰 암호화 함수 포함), `syndication_targets`, `syndication_items`는 `claire.db` v20에서 제거했다([SCHEMA_VERSIONING.md](SCHEMA_VERSIONING.md) "v20" 절).
- **[코드] 계정 격리**: 타 계정 소유의 테마에는 권한 없이 발행할 수 없다.
- **[코드] 설정 화면 이전**: 옛 `/syndication/preferences` 화면(`syndication_preferences.html`)은 지웠다. 리더 설정 패널은 `/settings/{reader,feeds,tags,rules,opml}`와 `/account/{mcp,webmcp}`(§5.9)로, `panel-idp`·`panel-userdb`는 관리자에게 `/admin/idp`·`/admin/accounts`, 멤버에게 `/account/profile`로 옮겼다. `/syndication` 화면의 설정 링크(`data-settings-path`)는 `/settings/*`를 가리키고 `?kb=<참조>`를 붙인다. 리더는 콘솔과 같은 localStorage 키 `claire_synd_prefs_v2:<storage-key>:t<테마 참조>`를 쓰고, 옛 키 `claireSyndicationPrefs_v2`는 읽지도 옮기지도 않는다(C1).
- **[코드] 본문 렌더링 보안 (K10, S1)**: 연합 게시물 및 수집 본문은 XSS 위험을 방지하기 위해 DOMPurify 살균 및 safe parsing을 거쳐 안전하게 렌더링된다.

## 12. 테스트

`tests/test_schema_v15.py`, `tests/test_schema_v64_oauth.py`(스키마 v64 `resource`·`sha256:` 다이제스트 이관), `tests/test_rauthy_retirement_migration.py`(Rauthy 퇴역 수렴·Cases A–D 무잠금 검증), `tests/test_cli_reset_password.py`(`claire reset-password`), `tests/test_account_store.py`, `tests/test_auth_db.py`, `tests/test_ids.py`, `tests/test_username_policy.py`, `tests/test_principal.py`, `tests/test_setup_flow.py`, `tests/test_login_flow.py`, `tests/test_account_routes.py`, `tests/test_api_security.py`, `tests/test_account_forms_browser.py`, `tests/test_invite_flow.py`, `tests/test_username_release.py`, `tests/test_me_keys.py`, `tests/test_secret_write_only.py`, `tests/test_oauth_flow.py`(내장 OAuth 2.1 계약), `tests/test_builtin_oauth21.py`(내장 OAuth 2.1 AS·DCR·PKCE·RFC 8707·Device Flow·토큰 패밀리 재사용 폐기·`XD3`), `tests/test_oauth_cimd.py`(SSRF 방어 CIMD 검증·캐시), `tests/test_oidc_core.py`(OIDC discovery, JWKS, PKCE, RS256/ES256 토큰 검증), `tests/test_oidc_flow.py`(가짜 IdP로 로그인·연결·초대 가입·신뢰 가입·IdP 단계 인증·세션 종료·비밀번호 규칙·관리자 IdP 관리·secret·점검, purge의 auth.db 정리, IdP 상태 확인: `invalid_grant` 정지(`XD3` OAuth 폐기 포함)와 복귀·네트워크 오류·관리자 정지 유지·offline grant 없는 가입 거부·업그레이드 단계·logout token 직후 확인), `tests/test_schema_v58.py`(세션 최대 수명), `tests/test_idp_stack_selfcheck.py`(실제 Keycloak·Authentik 실측, `CB_IDP_TEST=1`), `tests/test_idp_docker.py`(실제 Keycloak·Authentik에 연결한 Claire 서버, `CB_IDP_TEST=1`), `e2e/idp_console.spec.js`(브라우저 E2E: `/admin/idp`, 관리되는 계정의 `/account/security`, 비밀번호 없는 계정의 IdP 단계 인증, `/auth/oidc/signup` 양식. 스펙 안의 모의 OIDC IdP `e2e/support/mock_oidc_idp.js`와 자체 서버를 쓴다. `scripts/e2e.sh run idp_console.spec.js`), `tests/test_syndication_dispatch_account.py`(발행 주체 계정 귀속 및 권한 검증), `tests/test_e2e_syndication_namespace.py`(P6 단일/네트워크 모드 Syndication E2E 통합 검증), `tests/test_console_routing.py`·`tests/test_admin_server.py`·`tests/test_settings_account.py`·`tests/test_settings_syndication.py`(통합 콘솔 경로·권한·섹션), `tests/test_syndication_route.py`(옛 `/syndication/preferences` 302 표), `e2e/test_admin_and_settings_console_e2e.py`(콘솔 HTTP E2E, `uv run pytest -p tests.conftest e2e/test_admin_and_settings_console_e2e.py`로 실행), `e2e/account_area.spec.js`(`/account/*` 영역, 옛 `/settings/*`·`/accounts` 경로의 308, 추출 모드 이동, `/admin/webmcp` 브라우저 E2E).

## 13. Fedify 사이드카 연합

연합 구현의 정본은 [FEDERATION.md](FEDERATION.md)다. 여기에는 계정 쪽에서 연계되는 사항만 적는다.

- **[결정]** 연합 설계 배경은 [ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md](../design/ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md)와 [FEDERATION_GO_LIVE_DESIGN.md](../design/FEDERATION_GO_LIVE_DESIGN.md)에 있다. 연합 스위치 없이 모든 활성 계정이 액터로 동작하며, `profile_public` 변경에는 단계 인증이 없고 ActivityPub 기본 정책(모델 1)을 따른다. 연결 계정(클라이언트) 방식은 보류 상태다([FEDERATION_REMOTE_READING_DESIGN.md](../design/FEDERATION_REMOTE_READING_DESIGN.md)).
- **[코드] 구현 범위**: FP1–FP4(탐색, 팔로워, 문서 발행, 연합 클라이언트·원격 읽기·노트·반응·인용·피드)까지 구현되었다([FEDERATION.md](FEDERATION.md) §1). Claire의 공개 리스너는 `/.well-known/webfinger`, `/.well-known/nodeinfo`, `/ap/*`를 등록하지 않으므로 이 경로가 Claire에 닿으면 404다. 운영 환경에서는 `edge` 서비스가, 개발 환경에서는 리버스 프록시 또는 직접 사이드카 포트가 이 경로를 사이드카로 보낸다([EXTERNAL_ACCESS.md](EXTERNAL_ACCESS.md)).
- **[코드] 연합에는 스위치가 없다**: 연합은 서버의 고유 기능이고 끌 수 없다. 서버 설정 `federation`은 없으며, 예전 버전이 `server_settings`에 남긴 `federation` 행은 읽지 않는다. `AccountStore`에 그 값을 읽거나 쓰는 메서드가 없고 `POST /api/admin/federation`도 없다. 관리자는 `GET /api/admin/federation`(`src/claire/api/accounts_routes/federation.py`)으로 준비 검사와 사이드카 상태만 읽는다. 준비 검사는 관문이 아니라 상태 보고다. 콘솔 섹션은 `/admin/federation`이다(§5.9, [FEDERATION.md](FEDERATION.md) §7).
- **[코드] 액터 조건과 `profile_public` 범위**: 계정 `status`가 `active`이고 USERNAME이 있는 계정은 서버 모드나 `profile_public`과 무관하게 모두 연합 액터다. 비공개 프로필 계정도 다른 서버가 탐색·팔로우할 수 있고 `Person.discoverable`만 `bool(profile_public)`을 따르며, 노트·좋아요·부스트·인용(노트 및 공개 KB 문서), 네이티브 KB `Article` 발행·객체·아웃박스, 지식 연합 제안·기여자 표시는 모두 `profile_public`과 무관하게 동작한다([FEDERATION.md](FEDERATION.md) §3.1; KB 문서는 `theme.is_public`과 `not document.hidden`만 요구). `profile_public`은 공개 계정 디렉터리(`/directory`) 노출, `Person.discoverable`, 검색 색인(`noindex, nofollow` 및 네트워크 모드 `/sitemap.xml` 제외)만 제어하며 규칙 N1에 의한 존재 은닉은 적용하지 않는다. 액터인 계정의 `GET`·`HEAD /@{username}/`(싱글 모드의 관리자 `/@{username}/` 포함)에는 `rel="alternate"` 링크와 `Link` 헤더가 붙으며([FEDERATION.md](FEDERATION.md) §3, §8.2), 개인 지식 베이스 `is_public = 0`일 때 비소유자의 `GET`·`HEAD /@{username}/`은 200 기본 프로필 안내 페이지(`private_profile.html`)를 돌려주고 하위 개인 지식 베이스 경로는 404로 숨긴다(§5.11).
- **[코드] `profile_public` 단계 인증**: 없다. §5.5.
- **[코드] 액터 키와 계정 소각(purge)**: 액터 키는 `auth.db`의 `actor_keys`에 암호화해 보관한다(§8). 계정 소각 시 `AccountStore.purge`가 `federation_store.purge_account_federation`과 `client_db.purge_account_of_claire_db`를 호출해 액터 툼스톤을 남기고 클라이언트 자료를 지운다. 팔로워가 있으면 `delete_actor` 작업이 확인 응답될 때까지 팔로워와 키를 유지했다가 응답 뒤 지우며, 대기 중인 `delete_actor` 작업이 없으면 팔로워와 `actor_keys`(`actor_keys.delete_actor_keys`)를 즉시 삭제한다([FEDERATION.md](FEDERATION.md) §8.5).
- **[코드] 모드 전환**: 연합은 `network` → `single` 전환의 조건이 아니다([FEDERATION.md](FEDERATION.md) §8.3).
- **[코드] 근거 테스트**: `tests/test_federation_profile_switch.py`, `tests/test_federation_routes.py`, `tests/test_federation_readiness.py`, `tests/test_actor_keys.py`.

## 14. Per-account features: Telegram bot, bundles, backup

기준 커밋: `d15ae8e0` (2026-11-16); bundles: `/support/bundles` (2026-11-24). Each account owner configures these features in the console (`/account/telegram`, `/support/bundles`, `/account/backups`, §5.9). The operator restores account backups in `/admin/backups`. Design background (PA1 to PA4): [PER_ACCOUNT_FEATURES_DESIGN.md](../design/PER_ACCOUNT_FEATURES_DESIGN.md).

### 14.1 Files

| File | Role |
| :--- | :--- |
| `src/claire/api/accounts_routes/features.py` | JSON routes, console section bodies, `purge_account_features` |
| `src/claire/store/telegram_bots.py` | Store of account bots in auth.db |
| `src/claire/telegram/supervisor.py` | `BotSupervisor`, `run_supervisor`, `run_bot`: one process (`claire bot`) runs all bots |
| `src/claire/telegram/bot.py` | `build_app(settings, profile=...)` builds one bot |
| `src/claire/ops/account_support_bundle.py` | `create_account_support_bundle` |
| `src/claire/ops/account_backup.py` | Account backup, schedule (`run_due_backups`), restore |

### 14.2 Storage

- **[코드]** auth.db v4 has two tables (`src/claire/store/auth_db.py`, §8):
  - `account_telegram_bots`: one row for each account (`account_id` primary key). `bot_id` is `UNIQUE`, thus two accounts cannot register the same bot. The token is encrypted with AES-256-GCM. The AAD is `telegram|account_id|key_id`, thus a ciphertext moved to another row does not decrypt. `status` is `pending`, `running`, `error`, or `disabled`, and `last_error` holds the last runner error.
  - `account_backup_policies`: `schedule` (`off`, `daily`, `weekly`, default `off`), `keep` (1 to 10, default 3), and the result of the last scheduled run (`last_run_at`, `last_status`, `last_error`).
- **[코드]** `data/telemetry.db` `support_bundles` has the column `account_id` (`_migrate_support_bundles_account_id` in `src/claire/store/telemetry.py`). NULL is a server bundle of the administrator.
- **[코드]** The graph bundle registry records `account_id`, the owner of the theme (`src/claire/ops/graph_bundle.py`). For a shared knowledge base it records the moderator or the admin that made the bundle ([`GRAPH_BUNDLE_REVIEW.md`](GRAPH_BUNDLE_REVIEW.md) Section 6.3).
- **[코드]** Account backups are files in `data/account_backups/<account_id>/` (`<backup_id>.tar.zst` and a JSON record). The server backup (`./cb-manuscript backup`) includes this directory in the `data` component ([OPERATIONS.md](OPERATIONS.md)).

### 14.3 Telegram bot

- **[코드]** `BotSupervisor` reads the wanted bots every 15 seconds (`POLL_INTERVAL_SECONDS`): the server bot when `TELEGRAM_BOT_TOKEN` is set (it runs as the administrator account), and each enabled account bot of an `active` account. It starts new bots, stops removed or disabled bots, and restarts a bot when its settings change. A bot that fails to start is not started again for 120 seconds (`RETRY_BACKOFF_SECONDS`) while its settings stay the same. It writes `running` or `error` to auth.db. Thus the console can show a state that is up to 15 seconds old.
- **[코드]** An account bot uses only the themes of its account (`AccountThemeScope`).
- **[코드]** The allowed user list (Telegram user IDs) of an account bot must not be empty (at most 20, `MAX_ALLOWED_USERS`). Only the server bot accepts an empty list (old behavior).
- **[코드]** A bot whose account is not the administrator account refuses the commands in `ADMIN_ONLY_COMMANDS` (`/status`; `/web`, `/webro`, `/token` retired) and `ADMIN_ONLY_CALLBACK_PREFIXES` (now empty after retiring `oauth_appr:`, `oauth_deny:` in `RC0`). Its `/support` makes an account-scope bundle (§14.4). Its command menu does not show the refused commands.
- **[코드]** The token is a write-only secret. API responses contain only metadata: `bot_id`, `bot_username`, `fingerprint`, allowed users, `enabled`, `status`, `last_error`. Only the runner reads the plain token (`load_enabled_bots`). Registration is refused when the same bot is already registered for another account or as the server bot (`TelegramBotConflict`).
- **[코드]** The Compose service `bot` always runs (`docker-compose.yml`). When no bot is configured, it waits.

### 14.4 Account support bundle

- **[코드]** `create_account_support_bundle` puts in: an account summary without secrets, the owned themes and counts, the job queue summary and failed items of owned themes, provider telemetry of owned documents, an optional tracked note or document of the account with its trail ([TELEMETRY.md](TELEMETRY.md) §3.8; a link to an item of another account is refused), and the build identity.
- **[코드]** It does not put in: host, mount, or storage diagnostics, configuration values, log files, OAuth records, MCP records other than the calls of the tracked document, data of other accounts, document or note bodies, or secrets.
- **[코드]** An account can have 5 active bundles (`MAX_ACTIVE_ACCOUNT_BUNDLES`). A bundle expires after 6 hours (`SUPPORT_BUNDLE_TTL_SECONDS` in `src/claire/ops/support_bundle.py`). The administrator makes a server bundle on the same page (`scope` `server`); `POST /support/bundle` stays for the Telegram delegation.

### 14.5 Account backup and restore

- **[코드]** A backup contains `manifest.json` (format version, account public ID, schema version and lineage of the knowledge DB, theme list and row counts, SHA-256 of each member file) and one SQLite snapshot for each owned theme (`themes/<kb_id>.db`). A snapshot has the theme row, the rows of that theme in each table with a `kb_id` column, and the `entities_fts` rows of the theme entities. One read transaction reads all themes, thus the snapshots agree with each other.
- **[코드]** A backup does not contain auth.db, `master.key`, rows of other accounts, or files in `data/raw` and `data/images`. Document text is in the DB.
- **[코드]** A theme snapshot has each table with a `kb_id` column. Thus it has the alias correction cases, actions, and exclusions of the knowledge base, but not the queries, the verdicts, and the sweeps (these tables have no `kb_id`).
- **[코드]** A manual backup is refused less than 60 seconds after the last backup (`MANUAL_BACKUP_COOLDOWN_SECONDS`). After each backup, the backups above `keep` are deleted, oldest first (`prune_account_backups`).
- **[코드]** The API process runs `run_due_backups` every 10 minutes (`ACCOUNT_BACKUP_SCHEDULER_INTERVAL` in `src/claire/api/server.py`). The first run is one minute after start.
- **[코드]** Restore (`restore_account_backup`, operator only, step-up required):
  1. Extracts the archive safely and checks the manifest. A backup from another schema lineage, or with a schema version newer than the server, is refused.
  2. Makes a checkpoint of the knowledge DB in `data/checkpoints/`.
  3. Replaces the rows of each theme in the backup in one transaction. It refuses and changes nothing (409 `restore_conflict`) when a theme now belongs to another account, a primary key collides with a row outside the theme, or a foreign key check fails.
  4. Themes made after the backup stay as they are. An audit record is written.

### 14.6 Routes

All paths are in `ROUTE_POLICY`. `_any("owner")` uses the account of the credential and ignores the prefix. A bundle or backup of another account is handled as not found (404).

| Path | Methods | Rule |
| :--- | :--- | :--- |
| `/api/me/telegram` | GET, HEAD, PUT, PATCH, DELETE | `_any("owner")` |
| `/api/support/bundles` | GET, HEAD, POST | `_any("owner")`; `scope` is required (`account`, or `server` for the administrator only: other accounts get 404) |
| `/api/support/bundles/{bundle_id}` | DELETE | `_any("owner")`; a bundle of the account, or a server bundle for the administrator |
| `/api/me/data-bundles` | GET, HEAD, POST, DELETE | `_any("owner")` |
| `/api/me/backups` | GET, HEAD, POST, DELETE | `_any("owner")` |
| `/api/me/backups/download` | GET, HEAD | `_any("owner")` |
| `/api/me/backups/policy` | PUT | `_any("owner")` |
| `/api/admin/account-backups` | GET, HEAD | `_system("admin")` |
| `/api/admin/account-backups/restore` | POST | `_system("admin")` |
| `/account/telegram`, `/account/backups`, `/support/bundles`, `/support/pipeline` | GET, HEAD | `_system("owner")` |
| `/api/admin/server/languages` | PUT | `_system("admin")`, server default language (v46) |
| `/api/admin/server/log-retention` | PUT | `_system("admin")`, retention of the log files (v62), step-up |
| `/api/admin/server/crawling` | GET, HEAD, PUT | `_system("admin")`, DB-backed public crawling and sitemap settings (`server_settings.public_crawling`, seeded in v93; fail-closed when absent or invalid), step-up on PUT |
| `/laboratory`, `/laboratory/measurements`, `/laboratory/shadows`, `/api/admin/laboratory/runs`, `/api/admin/laboratory/runs/{run_id}` | GET, HEAD | `_system("admin")` |
| `/api/admin/laboratory/runs/{run_id}` | DELETE | `_system("admin")` |
| `/api/admin/laboratory/stt-hints` | POST | `_system("admin")` |
| `/api/admin/laboratory/decisions-shadow` | GET, HEAD, PUT | `_system("admin")`; `PUT` takes `{"enabled": bool}` and writes `admin_audit` `decisions_shadow_settings` |
| `/account/bundles` | GET, HEAD | `_system("owner")`, 308 to `/support/bundles` |
| `/admin/backups` | GET, HEAD | `_system("admin")` |

- **[코드]** Step-up authentication (§5.3) is necessary for: bot register and replace (`PUT`), a change of allowed users (`PATCH` with `allowed_user_ids`), bot delete, backup delete, and restore.
- **[코드]** An account purge (§5.7) also deletes the bot row, the backup policy, the backup files, and the account support bundles of the account (`purge_account_features`, called from `admin.py`). It also deletes the links, the password, and the IdP records of the account in auth.db (`auth_db.delete_account_sign_in_rows`, §8).

### 14.7 Tests

`tests/test_account_features.py` (bot store, encryption and AAD, API isolation and step-up, support bundle scope, data bundle lifecycle, backup policy and schedule, restore and conflict, purge, runner), `tests/test_bot.py::test_member_account_bot_is_scoped_to_its_account`, `tests/test_e2e_account_features.py` (E2E: a member configures each feature in the WebUI and the operator restores a backup).

# Claire Bible 환경변수 매뉴얼 (`ENVIRONMENT_VARIABLES.md`)

이 문서는 Claire Bible의 모든 환경변수 설정, `.env` 파일 계층 구조, 우선순위 규칙, Pydantic 기반 유효성 검증 체계, 보안 경계 및 운영 모범 사례를 종합적으로 설명하는 공식 매뉴얼이다.

---

## 1. 환경 설정 아키텍처 개요

Claire Bible은 **3개 계층의 격리된 설정 파일 체계**와 **엄격한 Pydantic Settings 유효성 검증**을 통해 운영 안정성과 보안성을 보장한다.

```mermaid
graph TD
    subgraph Host_Deployment [배포 제어 계층]
        DeployEnv[".env.deploy (배포 전용)"] --> DeployScript["deploy.sh / cb-manuscript deploy"]
    end

    subgraph Host_Compose [호스트 및 Compose 계층]
        DotEnv[".env (프로덕션 기본)"] --> CBManuscript["cb-manuscript / docker-compose.yml"]
        DevEnv[".env.dev (개발 오버레이)"] -.->|development 선택 시 오버레이| CBManuscript
    end

    subgraph App_Container [컨테이너 / 런타임 계층]
        CBManuscript -->|env_file 주입| AppEnv["Pydantic Settings (src/claire/core/config.py)"]
        AppEnv --> CoreAPI["API Server (serve-api)"]
        AppEnv --> Bot["Telegram Bot (bot)"]
        AppEnv --> Workers["Background Loops (refresh/recover/expand)"]
        AppEnv --> CLI["CLI Tool (claire)"]
    end

    style DeployEnv fill:#fef3c7,stroke:#f59e0b,stroke-width:2px
    style DotEnv fill:#dbeafe,stroke:#3b82f6,stroke-width:2px
    style DevEnv fill:#e0e7ff,stroke:#6366f1,stroke-width:2px
    style AppEnv fill:#d1fae5,stroke:#10b981,stroke-width:2px
```

### 1.1 설정 파일 계층 구조

| 파일명 | 역할 및 적용 환경 | 주요 용도 | 비고 |
| :--- | :--- | :--- | :--- |
| [`.env`](../../.env.example) | **프로덕션 기본 설정** (`CLAIRE_ENVIRONMENT=production`) | Compose 호스트 포트/경로, 컨테이너 런타임, 시크릿, API 보안, LLM 설정 | `0600` 권한 필수, Git 커밋 금지 |
| [`.env.dev`](../../.env.dev.example) | **개발 환경 오버레이** (`CLAIRE_ENVIRONMENT=development`) | 개발 포트(`8766`), mock 프로바이더 고정, 격리된 데이터 경로(`./.dev/`) | `.env` 뒤에 로드되어 값 오버라이드 |
| [`.env.deploy`](../../.env.deploy.example) | **원격 배포 제어** (호스트 전용) | SSH 원격 대상, 배포 경로, rsync/update 동작 제어 | 앱 컨테이너 내부로 절대 유입되지 않음 |

### 1.2 설정 로딩 및 우선순위 규칙

1. **소스 우선순위** (`Settings.settings_customise_sources`): 생성자 인자 → `data/ingest_limits.json` → `data/providers.json` → 프로세스 환경변수 → `.env` 파일. 즉 두 JSON 파일이 관리하는 키는 export된 환경변수보다도 우선한다. 그 밖의 키는 프로세스 환경변수가 `.env`보다 우선한다.
2. **개발 환경 파일 오버레이**: `CLAIRE_ENVIRONMENT=development` 선택 시 `.env`를 먼저 읽고, `.env.dev`의 설정이 뒤이어 로드되어 덮어쓴다.
3. **셸 Sourcing 금지 (`treated as data`)**: `cb-manuscript`와 `deploy.sh`는 `.env` 파일을 셸 스크립트로 `source`하지 않으며, 자체 파서를 통해 안전하게 키-값 데이터로만 읽어 전달한다.
4. **자동 마이그레이션 및 백필**: `./cb-manuscript init`, `install`, `update` 실행 시 신규 추가된 환경변수가 `.env.example` 및 `.env.dev.example`로부터 기존 사용자 설정을 훼손하지 않고 파일 끝에 자동으로 백필된다 ([OPERATIONS.md](OPERATIONS.md), 원칙 [PRINCIPLES.md](../PRINCIPLES.md) E1–E3 참조).
5. **WebUI 프로바이더 관리 우선 및 자동 마이그레이션 (`data/providers.json`)**: LLM 및 하이퍼스케일러 프로바이더 설정(Gemini, Jev, STT 등)은 WebUI에서 브라우저를 통해 직관적으로 관리되며 `data/providers.json`에 안전하게 영속화된다. 런타임 설정 해석 시 `providers.json`의 값이 `.env` 파일보다 우선 적용되며, 기존 `.env` 및 `.env.dev`의 프로바이더 설정은 기동 시 자동으로 `providers.json`으로 이전된 후 `.env` 내에서 주석 처리(`# VAR=val`)된다.
6. **WebUI 상황 별 적재 제한 관리 및 환경변수 선언 종료 (`data/ingest_limits.json`)**: 상황 별 적재 제한 및 슬라이싱 예산 설정(원문 글자 수 상한, PDF 추출 및 논문 판정 기준, 슬라이싱 전략, 임베딩/확장/리서치 예산, 미디어 용량 상한 등)은 WebUI 상세 메뉴의 단독 기능인 **📏 적재 제한**에서 직관적으로 관리되며 `data/ingest_limits.json`에 안전하게 영속화된다. 런타임 설정 해석 시 `ingest_limits.json`이 환경변수 파일보다 우선 적용되며, 기존 `.env` 및 `.env.dev`의 적재 제한 설정은 기동 시 자동으로 `ingest_limits.json`으로 이전된 후 주석 처리되어 환경변수에서의 선언 사용이 공식 종료된다. 파일이 이미 있으면 파일에 없는 키(나중 버전에서 추가된 키)만 이전한다. 설정 소스는 값을 별칭(`CLAIRE_*`) 이름으로 넘기므로 export된 환경변수보다 우선한다. `recover-loop`, `refresh-loop`, `expand-loop`는 주기마다 이 파일을 다시 읽으므로, WebUI 변경은 재시작 없이 적용된다. `bot`(텔레그램)은 시작 시점의 값을 쓴다.

---

## 2. 환경변수 상세 레퍼런스

### 2.1 런타임 환경 식별

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_ENVIRONMENT` | `production` (dev: `development`) | `production`, `development` | **[필수]** 실행 환경 selector. `.env`는 반드시 `production`, `.env.dev`는 반드시 `development`여야 한다. 불일치 시 기동이 차단된다. |

The project has no time zone setting: `TZ` is not a setting of the env file. Each Compose file gives each service the fixed text `TZ: "UTC"`, and `cb-manuscript` does not write `TZ`. An old `TZ=` line of an existing env file stays, but it has no effect, because `environment` of Compose has priority over `env_file` ([`TIME_AND_LOG_UNIFICATION_DESIGN.md`](../design/TIME_AND_LOG_UNIFICATION_DESIGN.md) Section 3.1).

---

### 2.2 호스트 및 Docker Compose 오케스트레이션 (`CB_*`)

이 변수들은 `docker-compose.yml`, `docker-compose.dev.yml` 및 `cb-manuscript`가 호스트 레벨에서 컨테이너를 빌드하고 실행할 때 사용된다.

| 환경변수명 | 기본값 (prod / dev) | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CB_PROJECT_NAME` | `claire-bible` / `claire-bible-dev` | 영소문자, 숫자, `-`, `_` | Docker Compose 프로젝트 이름 (컨테이너/네트워크 접두어로 사용). |
| `CB_IMAGE` | `claire-bible` | 문자열 | Docker 이미지 레포지토리 이름. |
| `CB_IMAGE_TAG` | `local` / `dev` | 문자열 (Git SHA 등) | Docker 이미지 태그. 프로덕션 배포 시 불변 Git SHA를 지정하여 동일 이미지 재현성을 확보한다. |
| `CLAIRE_BUILD_COMMIT` | `cb-manuscript`가 자동 계산 | 40자리 Git SHA 또는 `unknown` | Compose build argument와 컨테이너 환경에 동일하게 주입되는 소스 리비전. Support Bundle의 `manifest.json` 및 `diagnostics/build.json`, OCI revision label에 기록된다. 직접 `docker compose`를 실행해 값을 주입하지 않으면 `unknown`일 수 있다.[^support-build-env] |
| `CLAIRE_IMAGE_TAG` | `CB_IMAGE_TAG`에서 자동 파생 | 문자열 | 실행 이미지 태그의 컨테이너 내부 진단용 사본. 사용자가 별도로 설정하지 않는다.[^support-build-env] |
| `CB_ENV_FILE` | `.env` | 파일 경로 | 프로덕션 환경변수 파일 경로. |
| `CB_DEV_ENV_FILE` | `.env.dev` | 파일 경로 | 개발 환경 오버레이 파일 경로. |
| `CB_DATA_DIR` | `./data` / `./.dev/data` | 호스트 디렉터리 경로 | SQLite DB, raw 아티팩트, 이미지 등이 저장되는 호스트 데이터 마운트 경로 (`/app/data`). |
| `CB_PLUGINS_DIR` | `./var/plugins` / `./.dev/var/plugins` | 호스트 디렉터리 경로 | 서버 관리자가 플러그인을 설치하는 플러그인 폴더. 컨테이너에 읽기 전용으로 마운트된다(`/app/var/plugins`). `cb-manuscript`가 한 번 해석하고, 데이터·백업·프로젝트 플러그인 폴더와 같거나 겹치면 거부하며, 없으면 만든다. 백업 구성 요소 `plugins`. |
| `CB_LOG_DIR` | `./var/log` / `./.dev/var/log` (template value, no default in code) | Host directory path | The log directory of the server, outside the data directory. `cb-manuscript` resolves it once and refuses it when it is the same as, contains, or is in the data directory, the plugin folder, the backups directory, or the project plugin folder. Without the key, `cb-manuscript` stops; `update` adds it from the template. `cb-manuscript` makes the directory and the subdirectories `claire`, `fedify`, and `edge` (mode `0750`, matching `src/claire/core/log_paths.py::LOG_SUBDIRS`). The Claire services mount it at `/app/logs` (`CLAIRE_LOG_DIR`); `fedify` and `edge` mount their subdirectory at `/logs`. Backup component `logs` only with `backup --with-logs`. [OPERATIONS.md](OPERATIONS.md) (Log directory). |
| `CB_BIN_DIR` | `~/.local/bin` | 호스트 디렉터리 경로 | 호스트의 선택 도구 바이너리(예: `ffmpeg`)를 컨테이너 내부 `/host-bin`에 읽기 전용으로 마운트하기 위한 경로. |
| `CB_API_BIND` | `127.0.0.1` | 단일 IPv4 주소 | Docker가 호스트에 퍼블리시할 바인딩 IP. **`0.0.0.0` 또는 호스트명은 허용되지 않는다.** 로컬 또는 고정 LAN IPv4를 지정한다. |
| `CB_API_PORT` | `8765` / `8766` | 정수 (`1~65535`) | 호스트에 노출할 공개 HTTP 진입 포트 번호(운영에서는 `edge`가, 개발에서는 `api`가 이 포트를 연다). |
| `CB_WAIT_TIMEOUT` | `120` | 정수 (초 단위, `1~86400`) | 컨테이너 수명주기 명령(기동/재시작) 시 서비스 헬스체크 통과 대기 최대 시간. |
| `CB_FEDIFY_PORT` | 미사용 / `8791` | 정수 (`1~65535`) | 개발 환경(`docker-compose.dev.yml`) 전용. 사이드카(`fedify` 서비스, 컨테이너 포트 `8790`)를 `CB_API_BIND`에 퍼블리시하는 호스트 포트다(`.env.dev.example` 기본값 `8791`). 개발 환경에서 `CB_API_PORT`나 역할 호스트 포트와 같으면 `cb-manuscript`가 거부한다. 운영 환경(`docker-compose.yml`)에서는 `edge`가 내부 `fedify:8790`으로 직접 라우팅하므로 `fedify`가 호스트 포트를 열지 않으며 이 변수는 쓰이지 않는다([EXTERNAL_ACCESS.md](EXTERNAL_ACCESS.md)). |
| `CB_FEDIFY_IMAGE` | `claire-bible-fedify` | 문자열 | 사이드카 이미지 이름. 태그는 `CB_IMAGE_TAG`를 쓴다. |
| `CB_EDGE_IMAGE` | `claire-bible-edge` | 문자열 | Production `edge` container image name (`CB_IMAGE_TAG` tag, built from `ops/edge/`). Routes federation paths on `CLAIRE_FQDN` to `fedify:8790` and all other requests to Claire `api` over `data/run/edge.sock`. |

Retired `CB_RAUTHY*` variables (`CB_RAUTHY_IMAGE`, `CB_RAUTHY_TAG`, `CB_RAUTHY_SUBDOMAIN`, `CB_RAUTHY_PUB_URL`, `CB_RAUTHY_PORT`, `CB_RAUTHY_EPHEMERAL_SCOPES`) and `CLAIRE_EDGE_AUTH_HOST` / `CLAIRE_EDGE_CF_ONLY` are removed (`BO1`, `BO8`). Existing `.env` files that still contain `CB_RAUTHY*` keys are left unchanged and trigger only an informational notice (`ops/cb_manuscript.py::_notice_retired_rauthy_env`).

#### 2.2.1 Fedify 사이드카 컨테이너 (`CLAIRE_FEDIFY_*`)

이 변수들은 `fedify` 컨테이너 안의 Deno 프로세스(`sidecar/fedify/src/main.ts`)만 읽는다. `Settings`에는 없고 Python 애플리케이션은 읽지 않는다. `docker-compose.yml`이 아래 기본값과 같은 값을 고정해 넣으며, `fedify` 서비스에는 `env_file`이 없어서 `.env`에 적어도 컨테이너에 전달되지 않는다. 이미지의 Deno 권한 플래그(`--allow-read`, `--allow-write`, `--allow-env`)가 기본 경로에 맞춰져 있으므로 경로를 바꾸려면 플래그도 함께 바꿔야 한다. 상세는 [FEDERATION.md](FEDERATION.md) §9.2, §9.3을 본다.

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_FEDIFY_SOCKET` | `/data/run/federation.sock` | 컨테이너 내부 경로 | Claire 내부 연합 API의 Unix 소켓 경로. |
| `CLAIRE_FEDIFY_SERVICE_KEY_FILE` | `/data/auth/fedify_service.key` | 컨테이너 내부 경로 | 내부 연합 API 요청 서명에 쓰는 서비스 키 파일(32바이트). `claire migrate`가 호스트의 `data/auth/fedify_service.key`로 만든다. |
| `CLAIRE_FEDIFY_DB` | `/data/fedify/fedify.db` | 컨테이너 내부 경로 | 사이드카 DB(Fedify 캐시와 메시지 큐). 사이드카가 권한 0600으로 만든다. |
| `CLAIRE_FEDIFY_LOG_FILE` | `/logs/fedify.log` (Compose) | Path in the container | The log file of the sidecar (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8). Compose mounts `<CB_LOG_DIR>/fedify` at `/logs`. Not set: the sidecar writes one `WARNING` line and writes no log file. |
| `CLAIRE_FEDIFY_HOST` | `0.0.0.0` | IP 주소 | 사이드카 HTTP 리스너 주소(컨테이너 내부). |
| `CLAIRE_FEDIFY_PORT` | `8790` | 정수 | 사이드카 HTTP 리스너 포트(컨테이너 내부). 개발 환경의 호스트 포트는 `CB_FEDIFY_PORT`(`8791`)이고, 운영 환경에서는 호스트 포트를 열지 않고 `edge`가 `fedify:8790`으로 연결한다. |
| `CLAIRE_FEDIFY_DEBUG` | `""` (off) | `"1"` or unset | Enables development-only `@fedify/debugger` (`/__debug__`) and `@fedify/fedify/otel` (`FedifySpanExporter` + `BasicTracerProvider`) on the Fedify sidecar. Off by default and omitted from production `Dockerfile` `--allow-env` (checked via `Deno.permissions.querySync`). |

**`CLAIRE_FEDIFY_URL` (`api` 서비스).** 위 표와 반대 방향의 변수다. Claire가 사이드카에 조회를 요청하는 주소이며 `docker-compose.yml`이 `api` 서비스에 `http://fedify:8790`으로 넣는다. 서비스 키로 서명한 `GET /internal/webfinger`(방문자 홈 서버의 Activity Intents)와 `GET /internal/lookup`(연합우주 조회)에 쓴다(`federation_internal.sidecar_endpoint`). 값이나 서비스 키 파일이 없으면 연합우주 조회는 503 `lookup_unavailable`로 답하고, 다른 경로로 대신 읽지 않는다.

#### 2.2.2 미디어 처리 데몬 (`CLAIRE_MEDIA_*`, Wave 4 / FNU2c-2)

Python `api` 서비스는 동영상·오디오 트랜스코딩을 격리된 standalone FFmpeg 데몬(`sidecar/media/`)으로 위임한다.

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_MEDIA_DAEMON_URL` | `""` (Compose: `http://media:8792`) | HTTP URL | Standalone media processing daemon endpoint (`src/claire/federation/media_daemon.py`). When unset or unreachable, video and audio uploads fail closed with `503 media_processor_unavailable`. |
| `CLAIRE_MEDIA_KEY_FILE` | `""` (fallback: `<CLAIRE_DATA_DIR>/auth/media_service.key`) | Path | 32-byte HMAC-SHA256 key file of the media channel, used to sign requests (`x-claire-timestamp`, `x-claire-nonce`, `x-claire-signature`, audience `claire-media-daemon`) to the media daemon. `claire migrate` makes `media_service.key`; it is not the key of the internal federation API. |
| `CLAIRE_MEDIA_STAGING_DIR` | `""` (fallback: `<CLAIRE_DATA_DIR>/media_staging`) | Directory path | Shared transient job directory where `api` writes input bytes and reads processed video, audio, and JPEG poster outputs before storing them in `MediaStore`. |

---

### 2.3 백그라운드 워커 스케줄링 (`CB_*`)

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CB_REFRESH_INTERVAL` | `3600` | 정수 (초) | `refresh-loop` 워커의 주기 재확인 실행 간격 (기본 1시간). |
| `CB_REFRESH_BATCH` | `5` | 정수 | `refresh-loop` 1회 실행당 확인할 최대 watch 문서 수. |
| `CB_RECOVER_INTERVAL` | `600` | 정수 (초) | `recover-loop` 워커의 실패 문서 복구 재시도 루프 주기 (기본 10분). |
| `CB_RECOVER_BATCH` | `5` | 정수 | `recover-loop` 1회 실행당 재처리할 최대 실패 문서 수. |
| `CB_RECOVER_MAX_ATTEMPTS` | `5` | 정수 | 실패 문서에 대한 최대 복구 시도 횟수 (초과 시 영구 실패 처리). |
| `CB_RECOVER_BASE_DELAY` | `300` | 정수 (초) | 지수 백오프 복구 지연 기본 시간 (초). |
| `CB_EXPAND_INTERVAL` | `900` | 정수 (초) | `expand-loop` 워커의 자동 확장 큐 처리 주기 (기본 15분). |
| `CB_EXPAND_BATCH` | `3` | 정수 | `expand-loop` 1회 실행당 처리할 최대 확장 후보 수. |

---

### 2.4 시크릿 및 접근 제어 (Secrets & Access Control)

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `GEMINI_API_KEY` | `""` | 문자열 (AI Studio 키) | Google Gemini API 키 (선택). WebUI(Drawer > ⚙️ 프로바이더 설정) 및 `data/providers.json` 관리 권장. Gemini를 쓰도록 설정했는데 이 값이 없으면 `CLAIRE_ENVIRONMENT=development`에서는 `mock`으로 대체하고, `production`에서는 대체하지 않고 호출 시 실패한다(`ProviderUnavailableError`). |
| `TELEGRAM_BOT_TOKEN` | `""` | 문자열 (`123456:ABC-DEF...`) | Telegram `@BotFather`에서 발급받은 봇 토큰 (**텔레그램 봇 구동 시에만 필수**). 비워두면 봇 프로필이 비활성화되며 Web API 및 CLI는 정상 구동된다. |
| `TELEGRAM_ALLOWED_USERS` | `""` | 쉼표 구분 정수 ID 목록 | 텔레그램 봇 사용이 허용된 Telegram User ID 목록 (선택, 예: `12345678,87654321`). 비워두면 모든 사용자가 접근 가능하므로 주의가 필요하다. |
| `TELEGRAM_OWNER_CHAT_ID` | `0` | 정수 (Telegram Chat ID) | 서비스 오류 및 운영 경보(Alert)를 수신할 소유자 Chat ID. `0`이면 `TELEGRAM_ALLOWED_USERS`의 첫 번째 ID로 자동 폴백된다. |

---

### 2.5 LLM 프로바이더 및 추론 모델 (`CLAIRE_PROVIDER`, `CLAIRE_GEMINI_*`)

> [!NOTE]
> LLM 및 하이퍼스케일러 프로바이더 설정은 이제 웹 UI(Drawer > **⚙️ 프로바이더 설정**)에서 직관적으로 관리되며 `data/providers.json`에 저장된다. 기동 시 `.env`의 기존 설정은 자동으로 마이그레이션된 후 `.env`에서 주석 처리된다.

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_PROVIDER` | `mock` | `mock`, `gemini` | 지식 그래프 추출, 요약, 판정에 사용할 메인 LLM 프로바이더. 키가 없거나 알 수 없는 값(폐기된 `antigravity`, `codex` 포함)이면 `CLAIRE_ENVIRONMENT=development`에서는 `mock`으로 대체하고, `production`에서는 대체하지 않고 호출 시 실패한다(`ProviderUnavailableError`). 상태 표시에는 `unavailable`로 나온다. 명시적으로 `mock`을 지정하면 운영 환경에서도 그대로 쓴다. ([MULTI_PROVIDER_DESIGN.md](../design/MULTI_PROVIDER_DESIGN.md) 참조) |
| `CLAIRE_GEMINI_EFFORT` | `medium` | `low`, `medium`, `high` | Gemini 모델 추론 사고 레벨 (Reasoning Effort). |
| `CLAIRE_EMBED_TASK_TYPE` | `SEMANTIC_SIMILARITY` | 문자열 | 호출자가 task_type을 지정하지 않을 때 쓰는 임베딩 task_type (`RETRIEVAL_DOCUMENT`, `RETRIEVAL_QUERY`, `SEMANTIC_SIMILARITY` 등). 적재 파이프라인과 `re-embed`의 온톨로지 프레임 임베딩은 `RETRIEVAL_DOCUMENT`를 직접 지정하므로 이 값의 영향을 받지 않는다. |
| `CLAIRE_GEMINI_MIN_INTERVAL` | `4.0` | 부동소수점 (초) | Gemini API 호출 간 최소 대기 간격 (무료 티어 Rate Limit 보호용). |
| `CLAIRE_GEMINI_MAX_RETRIES` | `5` | 정수 | Gemini API 429/5xx 에러 발생 시 최대 재시도 횟수. |

---

### 2.6 폐기된 호스트 CLI 변수 (`CLAIRE_AGY_*`, `CLAIRE_CODEX_*`)

**[결정·코드]** 호스트 CLI 프로바이더(Antigravity `agy`, Codex)는 폐기되었다([`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](../design/AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) `AED8`, 작업 단위 `AE8`). `Settings`에는 이 변수들의 필드가 없다. 예전 `.env`나 환경에 남은 값은 읽지 않고 무시하며, `providers.json` 이전도 이 변수들을 읽지 않는다. 기동은 멈추지 않는다.

---

### 2.7 비디오 및 오디오 음성 전사 (STT Pipeline)

비디오 적재는 이 설정과 무관하게 선호 언어의 발행자 CC를 먼저 탐색·다운로드한다. 아래 변수는 유효한 CC가 없을 때의 오디오 STT 폴백을 제어한다.[^video-caption-settings]

VMware Explore 숫자형 영상 상세 페이지가 Presentation PDF를 명시적으로 제공하면 PDF 원본과 추출 텍스트를 같은 영상 문서에 함께 보존한다. 광고된 PDF의 획득·검증·저장에 실패하면 자막만 부분 적재하지 않는다.[^video-presentation-settings]

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_ENABLE_VIDEO_TRANSCRIPTION` | `1` (`true`) | `0`, `1`, `true`, `false` | 자막이 없는 비디오/오디오 웹 문서 적재 시 ffmpeg/yt-dlp 및 Gemini STT 파이프라인 활성화 여부. ([INGESTION.md](INGESTION.md) §9 참조) |
| `CLAIRE_STT_LANGUAGE` | `auto` | `auto` 또는 언어 태그 하나 (예: `ja`) | `providers.json`이 없을 때의 STT 언어(한 번 이전된 뒤에는 `/admin/providers`가 정한다). `auto`는 작업 계정의 선호 언어를 힌트(`language_codes`)로 보내고, 언어 태그 하나는 그 언어만 보낸다. 예전 값 `ko`는 자동 판별을 뜻했으므로 이전할 때 `auto`가 된다([ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md](../design/ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md) P2). |
| `CLAIRE_STT_TIMEOUT` | `600.0` | 부동소수점 (초) | STT 호출 제한 시간. |
| `CLAIRE_STT_CUSTOM_VOCABULARY` | *(빈 목록)* | 쉼표 또는 줄바꿈 구분 문자열 | STT 프롬프트에 추가할 사용자 지정 용어 목록 (예: `vSAN,vCenter,Tanzu`). |
| `CLAIRE_VIDEO_CHUNK_DURATION_SEC` | `240` | 정수 (초) | 단일 오디오 분할 청크 길이. `gemini-3.5-transcribe`는 10K TPM 한도 때문에 240초 이하, `gemini-transcribe-live-1`은 Live API 연결이 10분에 끊기므로 540초 이하로 줄여 쓴다. |
| `CLAIRE_VIDEO_CACHE_TTL_SEC` | `259200` | 정수 (초) | 비디오 오디오 스트림 처리/적재 실패 시 로컬 보존 기간 (기본 3일 = 259,200초). 재적재 시 원격 다운로드를 건너뛰고 캐시 재사용. |
| `CLAIRE_VIDEO_MAX_DURATION_SEC` | `14400` | 양의 정수 (초) | STT용 yt-dlp 미디어 다운로드의 최대 재생 시간 (기본 4시간). 메타데이터의 재생 시간이 이보다 길거나 라이브 스트림이면 다운로드와 STT를 하지 않고 `stt_error`를 남긴다. 메타데이터와 발행자 CC는 그대로 수집한다 ([INGESTION.md](INGESTION.md) §9.1). |
| `CLAIRE_VIDEO_MAX_DOWNLOAD_BYTES` | `1073741824` | 양의 정수 (bytes) | STT용 yt-dlp 미디어 다운로드 파일 1개의 최대 크기 (기본 1 GiB). yt-dlp `max_filesize`와 다운로드 진행 중 누적 바이트를 모두 검사한다. |
| `CLAIRE_PRESENTATION_PDF_MAX_BYTES` | `67108864` | 양의 정수 (bytes) | 지원되는 영상 상세 페이지에서 내려받는 Presentation PDF 원본 1개의 최대 크기. 기본값은 64 MiB이며 `Content-Length`와 실제 스트림 누적 크기를 모두 검사한다.[^video-presentation-settings] |
| `CLAIRE_FFMPEG_BIN` | `ffmpeg` | 실행 파일명 또는 경로 | 오디오 추출 및 다운샘플링에 사용할 `ffmpeg` 바이너리 경로. |
| `CLAIRE_YTDLP_EXTRACTOR_ARGS` | `generic:impersonate` | 문자열 | yt-dlp 브라우저 핑거프린트 위장 인자. |
| `CLAIRE_ENABLE_VLM_TRANSCRIPTION` | `1` (`true`) | `0`, `1`, `true`, `false` | 본문이 부족한 웹 문서의 이미지·인포그래픽을 VLM으로 전사할지 여부. `0`이면 VLM 프로바이더가 `mock`으로 고정된다. |
| `CLAIRE_VLM_PROVIDER` | `gemini` | `gemini`(`google`), `mock` | VLM 전사 프로바이더. `GEMINI_API_KEY`가 없거나 알 수 없는 값이면 `CLAIRE_ENVIRONMENT=development`에서는 `mock`으로 대체하고, `production`에서는 대체하지 않고 호출 시 실패한다(`ProviderUnavailableError`) (`Settings.effective_vlm_provider`). |
| `CLAIRE_VLM_MODEL` | `""` | 문자열 | VLM 전사 모델명. 비어 있으면 프로바이더 기본 모델을 쓴다. |

---

### 2.8 저장소, 렌더링 포맷 및 데이터 수명주기

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_APP_ROOT` | 컨테이너: `/app`; 네이티브: 소스 루트 또는 현재 작업 디렉터리 | 절대 디렉터리 경로 | `CLAIRE_DB_PATH`·`CLAIRE_PLUGINS_DIR` 같은 상대 런타임 경로의 기준점. Dockerfile과 Compose가 `/app`으로 고정하며 사용자가 `.env`에 설정하지 않는다. 설치된 wheel의 `site-packages` 경로를 데이터 루트로 오인하지 않게 하는 운영 불변식이다. |
| `CLAIRE_DB_PATH` | `data/claire.db` | 상대/절대 파일 경로 | SQLite 데이터베이스 파일 경로 (컨테이너 내부 기준). 상대경로는 `CLAIRE_APP_ROOT` 아래에서 해석된다. |
| `CLAIRE_PLUGINS_DIR` | `var/plugins` | 상대/절대 디렉터리 경로 | 서버 관리자가 플러그인을 설치하는 플러그인 폴더. 데이터 폴더와 분리된다. 상대경로는 `CLAIRE_APP_ROOT` 아래에서 해석된다. 이미지는 기본값(`/app/var/plugins`, 읽기 전용 마운트)을 쓴다. 프로젝트 플러그인 폴더는 `<app root>/plugins`로 고정이다 ([`INGESTION.md`](INGESTION.md) §2). |
| `CLAIRE_LOG_DIR` | `""` | Absolute or relative directory path | The log directory (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8). Compose sets `/app/logs`. The Python services write `claire/` and the Support Bundle reads `claire/`, `fedify/`, and `edge/` (`src/claire/core/log_paths.py::LOG_SUBDIRS`). A relative path is under `CLAIRE_APP_ROOT`. Not set: the process writes no log file, and `claire preflight` and the Support Bundle report it. |
| `CLAIRE_DATA_LIFECYCLE` | `purgeable` | `append-only`, `purgeable` | **데이터 수명주기 정책**. 기본값 `purgeable`에서는 오염 데이터 소각(`claire purge`)이 허용된다. `append-only`(무손실 보존 모드)로 설정하면 파괴적 소각 명령이 정책상 차단된다. |
| `CLAIRE_ALLOW_PURGE` | `1` (`true`) | `0`, `1`, `true`, `false` | 명시적 데이터 소각 허용 플래그. 기본값 `1`(허용). `0`으로 설정하고 `CLAIRE_DATA_LIFECYCLE=append-only`로 두면 소각 명령이 차단된다. ([DATA_LIFECYCLE.md](DATA_LIFECYCLE.md) §2 참조) |
| `CLAIRE_KB_ID` | `0` | 정수 | **[내부]** 현재 요청·작업의 지식 베이스 번호(v27 전 이름 `CLAIRE_THEME_ID`). 테마 라우팅이 테마별 `Settings` 사본에 채우며(`KnowledgeBaseManager._settings_for_theme_info`) 사용자가 `.env`에 설정하지 않는다. |
| *(환경변수 아님)* 텔레메트리 보관 기한 | `30` | 코드 상수 | `src/claire/store/telemetry.py`의 `DEFAULT_TELEMETRY_RETENTION_DAYS`. Support Bundle 생성 시 지정 가능한 최대 기간(`days`) 상한이다. `CLAIRE_TELEMETRY_RETENTION_DAYS`라는 환경변수는 `Settings`에 없으므로 설정해도 적용되지 않는다. ([TELEMETRY.md](TELEMETRY.md) §2 참조) |

---

### 2.9 링크 확장 및 주기 재확인 정책

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_EXPAND_MAX` | `5` | 정수 | 1개 문서 적재 시 링크 확장으로 탐색/적재할 최대 링크 수. |
| `CLAIRE_AUTO_EXPAND` | `1` (`true`) | `0`, `1`, `true`, `false` | 자동 확장 사용 여부. `0`이면 확장 대기열에 넣지 않고 확장 제안(텔레그램 버튼)으로 후보만 보인다. ([EXPANSION.md](EXPANSION.md) §1 참조) |
| `CLAIRE_SAME_SUBJECT_MERGE` | `off` | `off`, `shadow` | 동일 주제 출처 병합 모드. `data/ingest_limits.json`의 `same_subject_merge`가 정본이고 이 이름은 설정 별칭일 뿐이다(파일이 환경변수보다 우선). `shadow`는 판정만 기록하고 병합하지 않는다. 병합하는 값은 없다. ([EXPANSION.md](EXPANSION.md) §3.1) |
| `CLAIRE_WATCH_INTERVAL_DAYS` | `1.0` | 부동소수점 (일 단위, 0보다 큼) | watch(주기 갱신) 등록 문서의 기본 재확인 주기. 개별 문서에 `watch_interval`이 지정된 경우 개별 설정이 우선한다. |

이 세 변수는 `data/ingest_limits.json`의 `expand_max`, `auto_expand`, `watch_interval_days`로 이전된다. 서버 관리자는 `/admin/limits`의 **링크 확장 및 주기 재확인** 구역에서 설정한다(§2.10 참조). 같은 구역의 `same_subject_merge`(동일 주제 출처 병합, `off` 기본 또는 `shadow`)는 환경변수가 없고 이 파일에만 있다([EXPANSION.md](EXPANSION.md) §3.1).

---

### 2.9.1 웹 수집기(Fetcher) 및 온프레미스 사설망 보안 정책

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_ALLOW_PRIVATE_NETWORKS` | `0` (`false`) | `0`, `1`, `true`, `false` | **온프레미스 사설망 스크래핑 허용 플래그**. `1`(`true`)로 설정하면 수집기(`SafeHttpClient`)가 사내 인트라넷 RFC 1918 사설망(`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), `100.64.0.0/10`, `fc00::/7` 주소에 접근할 수 있다. Loopback(`127.0.0.0/8`, `::1`)은 이 값으로 열리지 않는다. `CLAIRE_PRIVATE_NETWORK_ALLOWLIST`에 명시한 항목만 Loopback을 허용한다. **클라우드 메타데이터(IMDS `169.254.169.254`, `169.254.0.0/16`, `fd00:ec2::254`, `100.100.100.200`) 및 링크로컬/멀티캐스트는 어떤 환경에서도, 화이트리스트에 있어도 절대 차단(Strictly Denied)된다.** IPv4-mapped IPv6(`::ffff:a.b.c.d`)는 IPv4 주소로 검사한다. ([INGESTION.md](INGESTION.md) §4 참조) |
| `CLAIRE_PRIVATE_NETWORK_ALLOWLIST` | `""` | 쉼표 구분 CIDR / 도메인 | **사설망 접근 세부 화이트리스트**. 사설망 전체를 허용하지 않고 특정 대역이나 도메인만 선별적으로 수집하도록 허용한다 (예: `10.0.0.0/8,192.168.1.0/24,*.corp.internal,wiki.local`). |

---

### 2.9.2 벡터 임베딩 및 지식 링킹 캘리브레이션 (Vector Calibration & Graph Linking)

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_SIM_TIER_AUTO_MERGE` | `0.93` | 부동소수점 (`0.0~1.0`) | **Tier 1 자동 병합 임계값**. 이 점수 이상의 코사인 유사도를 가진 기존 엔티티는 LLM 질의 없이 즉시 동일체로 병합된다. ([EXTRACTION.md](EXTRACTION.md) §4.5 참조) |
| `CLAIRE_SIM_TIER_BORDERLINE` | `0.72` | 부동소수점 (`0.0~1.0`) | **Tier 2 동일체 경계선 판정 하한**. `CLAIRE_SIM_TIER_AUTO_MERGE` 미만부터 이 점수까지의 후보는 LLM 동일체 판정기(`judge_same_entity`)를 통해 병합 여부를 결정한다. |
| `CLAIRE_SIM_TIER_RELATIONAL` | `0.70` | 부동소수점 (`0.0~1.0`) | **Tier 3 직접 관계 형성 후보 하한**. 동일체가 아닌 독립 엔티티로 생성하되 문서 간 직접 엣지 링킹(`relational_candidates`) 후보군으로 보존한다. |
| `CLAIRE_SIM_TIER_MULTIHOP` | `0.55` | 부동소수점 (`0.0~1.0`) | **Tier 4 다단계/미싱링크 후보 하한**. 잠재적 매개 개념(Bridge Node) 및 삼각 폐쇄 발굴을 위한 간접 관계 후보군(`multihop_candidates`)으로 보존한다. |
| `CLAIRE_VECTOR_ADAPTIVE_CENTERING` | `1` (`true`) | `0`, `1`, `true`, `false` | **적응형 중심화(Adaptive Centering) 활성화 여부**. 전체 벡터의 중심점(Centroid)을 감산하여 공통 도메인 어휘로 인한 허브니스(Hubness) 편향을 억제하고 코사인 분별력을 극대화한다. 엔티티 해소와 `link-relations`에만 적용되고 하이브리드 검색에는 적용되지 않는다. |
| `CLAIRE_ENABLE_RELATION_LINKING` | `1` (`true`) | `0`, `1`, `true`, `false` | **Phase 2 전역 횡단 관계 자동 수립 활성화 여부**. 인제스트 파이프라인에서 추출된 엔티티의 `relational_candidates`를 기반으로 문서 경계를 넘는 횡단형 관계(Edge)를 자동 형성한다. |
| `CLAIRE_MAX_RELATION_JUDGES_PER_ENTITY` | `3` | 정수 | **엔티티당 최대 관계 판정 질의 상한**. 과도한 LLM 비용/지연을 억제하기 위해 단일 엔티티에서 평가할 최대 후보 쌍 수를 제한한다. |
| `CLAIRE_MAX_RELATION_JUDGES_PER_DOC` | `10` | 정수 | **문서당 최대 관계 판정 질의 상한**. 단일 문서 인제스트 시 평가할 전체 횡단 후보 쌍의 총합 상한이다. |

---

### 2.9.3 TypeSafe AI Jev 엔티티 해소 shadow 평가 (도입 검토용 System 1 Engine)

TypeSafe AI Jev는 서버 관리자 계정의 작업(서버 자격 증명이든 관리자 개인 키든)에서 플래그와 API 키가 모두 있을 때만 호출된다. 판정 권한은 없고(shadow 전용, 소유자 결정 2026-11-20) 결과 확률은 판정 기록(`documents.meta.resolution_log`)에만 남는다. 예전 `jev.mode`·`filter_threshold`·`auto_merge_threshold` 값은 효과가 없다([GRAPH_BUNDLE_REVIEW.md](GRAPH_BUNDLE_REVIEW.md) §5). 히트맵은 모드와 무관하게 `fallback_vector`다. 켜면 엔티티 이름·타입·별칭·관측문 요약이 `api.typesafe.ai`(미국)로 전송된다. ([JEV_SHADOW_EVALUATION_DESIGN.md](../design/JEV_SHADOW_EVALUATION_DESIGN.md) 참조)

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_ENABLE_JEV` | `0` (`false`) | `0`, `1`, `true`, `false` | Jev shadow 평가 활성화 플래그 (판정 불관여). |
| `CLAIRE_JEV_API_KEY` | `""` | 문자열 | TypeSafe AI 플랫폼 API 키 (`null` 또는 빈 문자열이면 shadow 비활성). |
| `CLAIRE_JEV_BASE_URL` | `https://api.typesafe.ai/v1` | 유효한 URL | Jev API 기본 URL (`POST {base}/systemone`). |
| `CLAIRE_JEV_TIMEOUT` | `15.0` | 부동소수점 (초) | Jev 호출 타임아웃. shadow 결과 수거 대기에도 적용된다. 연속 3회 실패하면 600초간 호출을 건너뛴다. |

---

### 2.10 상황 별 적재 제한 및 텍스트 슬라이싱 예산 (Situational Ingest Limits & Slicing)

> [!NOTE]
> 상황 별 적재 제한 및 슬라이싱 예산 설정은 이제 WebUI(Drawer > **상세 메뉴** > **📏 적재 제한**)에서 단독 기능으로 관리되며 `data/ingest_limits.json`에 영구 저장된다. 환경변수에서의 선언은 사용이 공식 종료되었으며, 기동 시 기존 `.env` 및 `.env.dev`의 설정은 자동으로 `ingest_limits.json`으로 마이그레이션된 후 주석 처리된다.

| 환경변수명 (레거시/마이그레이션 대상) | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_RAW_CHAR_BUDGET` | `20000` | 정수 (글자 수) | 원문 텍스트 수집 기본 보관 상한 (웹, 텍스트 파일, X, 유튜브 등). |
| `CLAIRE_PDF_MAX_EXTRACT_CHARS` | `50000` | 정수 (글자 수) | PDF 파싱 시 스트림에서 추출할 최대 텍스트 분량. ([INGESTION.md](INGESTION.md) §7.1 참조) |
| `CLAIRE_PDF_PAPER_THRESHOLD_CHARS` | `15000` | 정수 (글자 수) | 학술 논문 PDF 판정 및 고성능 추론(high effort) 적용 기준 글자 수. |
| `CLAIRE_PDF_EXCLUDE_APPENDIX` | `true` | `true`, `false`, `1`, `0` | 학술 논문 PDF 적재 시 부록(Appendix/Supplementary) 자동 제외 여부. |
| `CLAIRE_PDF_EXCLUDE_REFERENCES` | `true` | `true`, `false`, `1`, `0` | 학술 논문 PDF 적재 시 참고문헌(References/Bibliography) 자동 제외 여부. |
| `CLAIRE_PDF_PAPER_EFFORT` | `high` | `low`, `medium`, `high` | 15,000자 이상 학술 논문 PDF 지식 추출 시 적용할 추론 레벨. |
| `CLAIRE_PDF_DEFAULT_EFFORT` | `""` | `low`, `medium`, `high`, `""` | 15,000자 미만 또는 일반 PDF 적재 시 기본 추론 레벨 (비어있으면 프로바이더 기본값 사용). |
| `CLAIRE_PDF_CLASSIFIER_EFFORT` | `low` | `low`, `medium`, `high` | 무료/저비용 어댑터 기반 1차 논문 분류 시 사용할 추론 레벨. |
| `CLAIRE_EXTRACT_CHAR_BUDGET` | `20000` | 정수 (글자 수) | 단일 문서 KG 추출 LLM 프롬프트에 투입할 본문 최대 글자 수. |
| `CLAIRE_MERGED_EXTRACT_CHAR_BUDGET` | `0` | 정수 (글자 수) | 병합 문서 KG 추출 투입 본문 상한. `0` 지정 시 `CLAIRE_EXTRACT_CHAR_BUDGET * 2`로 자동 계산된다. |
| `CLAIRE_SLICING_STRATEGY` | `table-exemption` | `table-exemption`, `strict` | 본문 슬라이싱 전략 (`table-exemption`: 본문 절단 시 테이블 구조 온전 보존, `strict`: 단순 길이 절단). ([INGESTION.md](INGESTION.md) §8.2 참조) |
| `CLAIRE_EMBED_CHAR_BUDGET` | `8000` | 정수 (글자 수) | 임베딩 벡터 생성 시 투입할 본문 슬라이싱 상한. |
| `CLAIRE_VIDEO_MAX_EXTRACT_CHARS` | `200000` | 정수 (글자 수) | 비디오 전사 텍스트 추출 상한. |
| `CLAIRE_VLM_MAX_IMAGES` | `20` | 정수 | 문서 하나에서 VLM으로 전사할 최대 이미지 수. |

---

### 2.11 언어 (선호 언어는 데이터베이스에 있다)

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_LANG` | `""` | `en`, `ko`, 또는 빈 값 | **방문자 화면 언어**(WebUI, 텔레그램 봇). 로그인하지 않은 방문자, 그리고 자기 선호 언어 목록이 없고 서버 기본 언어도 선택되지 않은 계정에서 쿠키와 `Accept-Language` 다음에 쓴다. 비어 있으면 `en`이다. 그 밖의 값은 시작할 때 `ValidationError`로 거부한다. 서버 기본 언어(`/admin/server`)와는 다른 설정이다. CLI는 번역하지 않는다(ID6). ([I18N.md](I18N.md)) |

---

### 2.12 웹 서비스, 인증 및 보안 경계 (Web API, Auth, Security)

> [!IMPORTANT] 웹 서비스의 보안 경계와 인증 토큰은 [EXTERNAL_ACCESS.md](EXTERNAL_ACCESS.md) 설계 명세를 엄격히 준수한다.

| 환경변수명 | 기본값 (prod / dev) | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_INJECT_HOST` | `127.0.0.1` | IPv4 주소 | API 서버 바인딩 호스트 (컨테이너 내부는 `0.0.0.0`으로 고정). |
| `CLAIRE_INJECT_PORT` | `8765` / `8766` | 정수 (`1~65535`) | API 서버 내부 포트 번호. |
| `CLAIRE_FQDN` | `""` | 도메인 호스트명 (예: `claire.example.com`) | **[필수]** 공개 FQDN 호스트명. Host 헤더 검증, Same-Origin 판정, 고유 주소(`/silvercord/...`) 및 `Settings.public_url` 구성에 사용된다. |
| `CLAIRE_SITE_DOMAIN` | `""` | 등록 도메인 (예: `example.com`) | 운영 환경의 등록 도메인. app(`CLAIRE_FQDN`)을 포함한 모든 역할 호스트는 이 값과 같거나 그 서브도메인이어야 한다. 공개 접미사 목록으로 추정하지 않는다. app 외 역할 호스트를 두지 않는 설치와 `development`에서는 비워도 된다. |
| `CLAIRE_USERCONTENT_FQDN` | `""` | 호스트명 (운영 예: `usercontent.example.com`, 개발 예: `127.0.0.1:8767`) | 계정이 만든 HTML을 그리는 usercontent 역할 호스트. 쿠키를 읽지도 쓰지도 않는다. 개발에서는 app과 같은 IPv4의 다른 포트다. 네트워크 모드 운영 환경에서는 필수다. A new server starts in network mode ([ACCOUNTS.md](ACCOUNTS.md) §2.1), thus `./cb-manuscript preflight`, `install`, and `claire migrate` stop a new production server that has no value here; a server that has a database is not checked. P2에서는 모든 경로가 404다. |
| `CLAIRE_MEDIA_FQDN` | `""` | 호스트명 (운영 예: `media.example.com`, 개발 예: `127.0.0.1:8768`) | 캐시 미디어를 내보내는 media 역할 호스트(선택). 쿠키를 읽지도 쓰지도 않는다. P2에서는 모든 경로가 404다. |
| `CLAIRE_SECRET_KEY` | `""` | 64자리 16진수 또는 32바이트 키 | 자격 비밀, 계정 API 키 및 초대 코드 암호화에 사용하는 AES-256-GCM 마스터 키. 64자리 16진수 문자열 또는 32바이트 이상 키를 사용한다. 미지정 시 `data/auth/master.key`(권한 `0600`)를 자동 생성하여 사용한다. |
| `CLAIRE_CORS_ALLOWED_ORIGINS` | `""` | 쉼표 구분 Origin URL 목록 | Cross-Origin 브라우저 API 호출을 허용할 exact Origin 목록 (예: `https://app.example.com`). 비어있으면 Same-Origin 요청만 허용된다. |
| `CLAIRE_AGENT_MARKETPLACE_REPO` | `fofwisdom/claire-agents` | `owner/repo` | 에이전트 전용 GitHub 마켓플레이스 저장소 식별자. `/account/mcp` 안내 카드의 기본 저장소(`fofwisdom/claire-agents`)를 포크 운영자가 바꿀 때 사용한다. 잘못된 형식이면 기본값으로 폴백한다. |
| `CLAIRE_CLOUDFLARE_IPS_ONLY` | `0` (`false`) | `0`, `1`, `true`, `false` | Cloudflare 공인 IP 대역에서 온 접속만 허용한다 (사설 IP는 영향 없음). |
| `CLAIRE_TRUSTED_PROXIES` | `""` | 쉼표 구분 CIDR 목록 (예: `192.168.10.1/32,10.0.0.0/8`) | 로그인 실패 제한에 쓸 클라이언트 IP 판정에서 `X-Forwarded-For`를 믿을 바로 앞 프록시 대역. 바로 앞 피어가 이 목록(과 `CLAIRE_CLOUDFLARE_IPS_ONLY=1`이면 Cloudflare 대역)에 있을 때만 헤더를 오른쪽부터 읽어 신뢰하지 않는 첫 주소를 쓴다. 비면 헤더를 읽지 않고 피어 주소를 쓴다. 잘못된 CIDR이면 기동이 실패한다. 접근 로그의 IP 표기와 Host·scheme 판정에는 쓰지 않는다. production에서 비면 `./cb-manuscript preflight`가 경고한다(edge 뒤에서는 모든 클라이언트가 외부 reverse proxy 주소 하나를 나눠 쓴다). [EXTERNAL_ACCESS.md](EXTERNAL_ACCESS.md) 참고. |
| `CLAIRE_EDGE_LISTENER` | `0` (`false`, 운영 Compose `1`) | 정확히 `0` 또는 `1` | `1`이면 `api` 프로세스가 `data/run/edge.sock`(권한 0660)에 edge 리스너를 열고, 그 리스너로 온 요청의 피어 주소를 `X-Claire-Edge-Peer` 헤더(edge가 본 주소)에서 읽는다. 헤더가 없거나 주소가 아니면 400이다. `.env`에 적는 값이 아니다: 운영 `docker-compose.yml`이 `api` 서비스에 `1`을, 개발 `docker-compose.dev.yml`이 `0`을 넣는다. [FEDERATION.md](FEDERATION.md) §10.1 |
| `CLAIRE_GA_MEASUREMENT_ID` | `""` | 문자열 (예: `G-XXXXXXXXXX`) | Google Analytics 4 측정 ID. 테마 문맥이 없는 메인 화면과 모든 모드의 공유 문서 페이지(`/p`)가 쓴다. 테마 문맥이 있는 화면은 그 테마의 ID만 쓰고, 이 값으로 폴백하지 않는다([PUBLIC_SITE.md](PUBLIC_SITE.md) §6). 비워두면 GA 스크립트가 로드되지 않으며 외부 통신을 차단하는 엄격한 CSP 정책이 유지된다. |
| `CLAIRE_OIDC_<ID>_CLIENT_SECRET` | `""` | Secret string | **[One-time import only] Client Secret for a standard OIDC IdP entry (`type="oidc"`).** Maps to the uppercase IdP entry ID with hyphens replaced by underscores (for example `CLAIRE_OIDC_KEYCLOAK_CLIENT_SECRET`). Client secrets are encrypted into `auth.db::idp_client_secrets` via `SecretService` and managed in `/admin/idp` (`PUT` / `DELETE /api/admin/idp/{id}/secret`). This variable and Docker Secret `/run/secrets/claire_oidc_<id>_client_secret` are read once on the first startup after upgrade for entries without a stored secret, then `idp_secret_import_done` is written to `auth.db::meta`. Subsequent startups skip re-import so admin-deleted secrets do not return; if the variable remains set, startup logs one warning line without the secret value. Remove the variable after import. ([ACCOUNTS.md](ACCOUNTS.md) §10) |

Retired Rauthy cutover keys (`CLAIRE_OAUTH_ISSUER`, `CLAIRE_OAUTH_JWKS_URI`, `CLAIRE_OAUTH_REQUIRE_AT_JWT_TYP`, `CLAIRE_OAUTH_TRUSTED_WRITE_CLIENTS`, `CLAIRE_OAUTH_SERVICE_ACCOUNTS`, `CLAIRE_AUTH_OIDC_ONLY`, `CLAIRE_ADMIN_BOOTSTRAP_CLAIM`, `CLAIRE_ADMIN_BOOTSTRAP_GROUP`) are removed from `src/claire/core/config.py::Settings` (`BO1`, `BO8`). `Settings` uses `extra="ignore"` so legacy `.env` entries remain tolerated without failing startup or mutating `.env`.

---

### 2.12.1 공개 사이트 크롤링 및 사이트 메타데이터

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `CLAIRE_ROBOTS_POLICY` | `public` | `public`, `disallow_all` | `/robots.txt` 정책. `disallow_all`이거나 공개 지식베이스가 없으면 전체 차단(`Disallow: /`)을 응답한다. 옛 테마 호스트는 앱에 오기 전에 308으로 리디렉트된다. |
| `CLAIRE_BLOCK_AI_CRAWLERS` | `1` (`true`) | `0`, `1`, `true`, `false` | `public` 정책일 때 AI 학습·스크래핑 봇(GPTBot, ClaudeBot 등)을 `robots.txt`에서 차단할지 여부. |
| `CLAIRE_SITEMAP_ENABLED` | `1` (`true`) | `0`, `1`, `true`, `false` | `/sitemap.xml` 동적 생성 여부. 공개 지식베이스가 없으면 이 값과 관계없이 비활성(404)이다. |
| `CLAIRE_SITEMAP_CACHE_TTL` | `900` | 정수 (초) | 사이트맵 인메모리 캐시 TTL. |
| `CLAIRE_SITE_NAME` | `Claire Bible` | 문자열 | 구조화 데이터 등에 쓰는 사이트 이름. |

---

### 2.13 소스 코드 저장소 메타데이터

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `GITHUB_REPOSITORY` | `fofwisdom/claire-bible` | `소유자/저장소` | 애플리케이션 원본 소스 코드 저장소 식별자. |
| `SOURCE_BASE_URL` | `""` | URL 문자열 | 소스 코드 링크 베이스 URL. 비어있으면 `https://github.com/$GITHUB_REPOSITORY`로 자동 해석된다. |

---

### 2.14 원격 배포 제어 (`.env.deploy`)

이 변수들은 `deploy.sh` 및 `cb-manuscript deploy`가 로컬 개발 머신에서 원격 서버로 배포할 때 사용하며, 원격 컨테이너 내부로는 절대 주입되지 않는다.

| 환경변수명 | 기본값 | 허용 값 / 타입 | 설명 |
| :--- | :--- | :--- | :--- |
| `DEPLOY_REMOTE` | `""` | `user@hostname` | **[필수]** 배포 대상 원격 서버 SSH 접속 주소. |
| `DEPLOY_PORT` | `22` | 정수 (`1~65535`) | 원격 SSH 접속 포트 번호. |
| `DEPLOY_PATH` | `""` | 원격 디렉터리 경로 | **[필수]** 배포 대상 서버의 프로젝트 디렉터리 절대 경로 (예: `/srv/private/claire`). |
| `DEPLOY_ENV_SYNC` | `if-missing` | `if-missing`, `force` | 원격 `.env` 동기화 정책 (`if-missing`: 원격 파일이 없을 때만 복사, `force`: 로컬 `.env`로 강제 덮어쓰기). |
| `DEPLOY_ACTION` | `update` | `update`, `install`, `restart` | 배포 완료 후 원격 서버에서 실행할 `cb-manuscript` 액션. |
| `SKIP_CI` | `0` | `0`, `1` | 배포 전 로컬 CI 테스트(`pytest`, lint 등) 통과 여부 검증 건너뛰기 플래그. |

---

## 3. 보안 및 운영 모범 사례

### 3.1 파일 권한 설정
환경변수 파일에는 API 키와 Bearer 토큰 등 민감한 시크릿이 포함되어 있으므로 타 사용자 접근을 차단해야 한다.

```bash
chmod 0600 .env .env.dev .env.deploy
```

### 3.2 안전한 토큰 생성 (`cb-manuscript init`)
새로운 환경을 구성할 때 직접 토큰을 입력하지 않고 초기화 명령을 사용하면 안전한 32자리 무작위 토큰이 자동 생성된다.

```bash
# 프로덕션 .env 초기화 (토큰 자동 생성)
./cb-manuscript init

# 개발 .env.dev 초기화
./cb-manuscript --dev init
```

### 3.3 Reverse Proxy 및 네트워크 바인딩
- **`CB_API_BIND` 보안**: Docker 데몬이 모든 인터페이스(`0.0.0.0`)에 포트를 노출하지 않도록 기본값인 `127.0.0.1` 또는 신뢰할 수 있는 LAN 내부 고정 IP를 지정해야 한다.
- **`CLAIRE_FQDN` 일치**: Nginx, Caddy, Cloudflare Tunnel 등의 Reverse Proxy 뒤에 배포할 때는 사용자가 브라우저 주소창에 입력하는 실제 FQDN 호스트명(`claire.example.com`)을 반드시 `CLAIRE_FQDN`에 설정해야 정상적인 Host 헤더 검증과 공유 링크 동작이 가능하다.

### 3.4 데이터 수명주기 보호
데이터 소각(`claire purge`) 명령을 방지하고 엄격한 무손실 보존 모드를 적용하려면 `CLAIRE_DATA_LIFECYCLE=append-only`와 `CLAIRE_ALLOW_PURGE=0`을 명시해야 한다. 기본값은 `CLAIRE_DATA_LIFECYCLE=purgeable` 및 `CLAIRE_ALLOW_PURGE=1`로 설정되어 있어 기본 상태에서 소각 명령이 허용된다.

---

## 4. 환경별 설정 예제

### 4.1 프로덕션 환경 (`.env`) 권장 설정

```ini
# --- 런타임 및 환경 ---
CLAIRE_ENVIRONMENT=production

# --- Compose 오케스트레이션 ---
CB_PROJECT_NAME=claire-bible
CB_IMAGE=claire-bible
CB_IMAGE_TAG=local
CB_DATA_DIR=./data
CB_PLUGINS_DIR=./var/plugins
CB_LOG_DIR=./var/log
CB_API_BIND=127.0.0.1
CB_API_PORT=8765
CB_WAIT_TIMEOUT=120

# --- 시크릿 및 접근 제어 ---
GEMINI_API_KEY=AIzaSy...
TELEGRAM_BOT_TOKEN=123456789:ABCdefGhIJKlmNoPQRstuVWXyz
TELEGRAM_ALLOWED_USERS=12345678
TELEGRAM_OWNER_CHAT_ID=12345678

# --- LLM 프로바이더 ---
CLAIRE_PROVIDER=gemini
CLAIRE_GEMINI_EFFORT=medium

# --- 웹 서비스 및 보안 ---
CLAIRE_FQDN=claire.example.com

# --- 저장소 및 수명주기 ---
CLAIRE_DATA_LIFECYCLE=purgeable
CLAIRE_ALLOW_PURGE=1
```

### 4.2 개발 환경 (`.env.dev`) 권장 설정

```ini
# --- 런타임 및 환경 ---
CLAIRE_ENVIRONMENT=development
CB_PROJECT_NAME=claire-bible-dev
CB_IMAGE_TAG=dev
CB_DATA_DIR=./.dev/data
CB_PLUGINS_DIR=./.dev/var/plugins
CB_API_BIND=127.0.0.1
CB_API_PORT=8766

# --- 개발 격리 (비용 발생 방지) ---
CLAIRE_PROVIDER=mock
GEMINI_API_KEY=
TELEGRAM_BOT_TOKEN=

# --- 웹 서비스 ---
CLAIRE_FQDN=127.0.0.1:8766
```

---

## 5. 관련 문서 링크

- [COMMANDS.md](COMMANDS.md): 전체 CLI 명령어 및 `cb-manuscript` / `claire` 실행 레퍼런스
- [OPERATIONS.md](OPERATIONS.md): 호스트 운영 및 서비스 수명주기 관리 가이드
- [EXTERNAL_ACCESS.md](EXTERNAL_ACCESS.md): 웹 접속, Reverse Proxy, 포트 및 인증/CORS 경계 명세
- [FEDERATION.md](FEDERATION.md): Fedify 사이드카 연합(FP1) 구현 정본
- [OPERATIONS.md](OPERATIONS.md): 환경변수 백필과 스키마 마이그레이션 운영

---

## 6. 참고문헌

[^video-caption-settings]: Claire Bible 구현 근거: [`src/claire/ingest/fetchers/captions.py`](../../src/claire/ingest/fetchers/captions.py), [`src/claire/ingest/fetchers/video.py`](../../src/claire/ingest/fetchers/video.py), [`tests/test_video_captions.py`](../../tests/test_video_captions.py) (2026-09-04 확인).
[^video-presentation-settings]: Claire Bible 구현 근거: [`src/claire/core/config.py`](../../src/claire/core/config.py), [`src/claire/ingest/fetchers/presentation.py`](../../src/claire/ingest/fetchers/presentation.py), [`plugins/ingest_adapter/claire.vmware_explore/adapter.py`](../../plugins/ingest_adapter/claire.vmware_explore/adapter.py), [`src/claire/ingest/pipeline.py`](../../src/claire/ingest/pipeline.py), [`src/claire/store/raw.py`](../../src/claire/store/raw.py), [`tests/test_video_presentation.py`](../../tests/test_video_presentation.py) (2026-09-04 확인). 설계 근거: [VIDEO_PRESENTATION_BUNDLE_INGESTION_DESIGN.md](../design/VIDEO_PRESENTATION_BUNDLE_INGESTION_DESIGN.md).
[^support-build-env]: Claire Bible 구현 근거: [`Dockerfile`](../../Dockerfile), [`docker-compose.yml`](../../docker-compose.yml), [`ops/cb_manuscript.py`](../../ops/cb_manuscript.py), [`src/claire/ops/support_bundle.py`](../../src/claire/ops/support_bundle.py) (2026-09-11 확인).

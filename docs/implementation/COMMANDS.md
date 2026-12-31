# Claire Bible 전체 CLI 명령어 레퍼런스 (`COMMANDS.md`)

이 문서는 Claire Bible의 호스트 운영 도구인 **`cb-manuscript`**와 애플리케이션 핵심 CLI인 **`claire`**의 전체 명령어, 옵션, 동작 방식, 그리고 현재 구현 상태 및 제약사항을 상세히 기술한다(기준 커밋: `HEAD e4aa3d10`, `claire.db` v95, `client.db` v26, `auth.db` v12).

---

## 목차
1. [명령어 계층 및 실행 표면](#1-명령어-계층-및-실행-표면)
   * [1.1 개발 절차 (평소 uv, 운영 조건 확인 docker)](#11-개발-절차-평소-uv-운영-조건-확인-docker)
2. [호스트 운영 명령어 (`cb-manuscript`)](#2-호스트-운영-명령어-cb-manuscript)
   * [2.1 수명주기 및 환경 관리](#21-수명주기-및-환경-관리)
   * [2.2 인프라 사전 점검 (`preflight`)](#22-인프라-사전-점검-preflight)
   * [2.3 백업, 복원 및 원격 관리](#23-백업-복원-및-원격-관리)
   * [2.4 컨테이너 및 서비스 제어 (Compose Passthrough)](#24-컨테이너-및-서비스-제어-compose-passthrough)
3. [애플리케이션 CLI 명령어 (`claire` / `app`)](#3-애플리케이션-cli-명령어-claire--app)
   * [3.1 시스템 상태 및 지식그래프 진단/정리](#31-시스템-상태-및-지식그래프-진단정리)
   * [`queue` 큐 대시보드](#queue-큐-대시보드)
   * [3.2 수집 및 적재 (Ingest)](#32-수집-및-적재-ingest)
   * [3.3 검색 및 질의 (Search)](#33-검색-및-질의-search)
   * [3.4 재생성, 백필, 포맷 마이그레이션 및 복구](#34-재생성-백필-포맷-마이그레이션-및-복구)
   * [작업 진행률 및 중단 보고](#작업-진행률-및-중단-보고)
   * [3.5 자동 확장 (Expand)](#35-자동-확장-expand)
   * [3.6 문서 병합 및 정규화 (Document Merge & Canon)](#36-문서-병합-및-정규화-document-merge--canon)
   * [3.7 감시 및 문서 관리 (Watch & Doc)](#37-감시-및-문서-관리-watch--doc)
   * [3.8 데이터 수명주기 및 오염 소각 (Lifecycle & Purge)](#38-데이터-수명주기-및-오염-소각-lifecycle--purge)
   * [3.9 관측성 및 문제 해결 (Observability, Telemetry & Support Bundle)](#39-관측성-및-문제-해결-observability-telemetry--support-bundle)
   * [3.10 지식 테마 관리 및 다중 DB 격리 (Theme Management)](#310-지식-테마-관리-및-다중-db-격리-theme-management)
   * [3.11 프레젠테이션 관리 및 렌더링 (`presentation`)](#311-프레젠테이션-관리-및-렌더링-presentation)
   * [3.12 LLM 프로바이더 관리 (`providers`)](#312-llm-프로바이더-관리-providers)
   * [3.13 HoYoWiki 스크래퍼 및 지식 수집 (`plugin run claire.hoyolab wiki-crawl`)](#313-hoyowiki-스크래퍼-및-지식-수집-plugin-run-clairehoyolab-wiki-crawl)
   * [3.14 음성 전사(STT) 진단 및 메타데이터 백필 (`stt-scan`, `stt-backfill`)](#314-음성-전사stt-진단-및-메타데이터-백필-stt-scan-stt-backfill)
   * [3.15 원문 아티팩트 압축 포맷 마이그레이션 (`artifact-migrate`)](#315-원문-아티팩트-압축-포맷-마이그레이션-artifact-migrate)
   * [3.16 지식그래프 엔티티 대표 레이블 관리 (`entity`)](#316-지식그래프-엔티티-대표-레이블-관리-entity)
   * [3.17 계정 퇴역 이름 초기화 (`release-username`)](#317-계정-퇴역-이름-초기화-release-username)
   * [3.18 그래프 번들 (`export-graph`, `import-graph`)](#318-그래프-번들-export-graph-import-graph)
   * [3.19 플러그인 (`plugin`)](#319-플러그인-plugin)
   * [3.20 별칭 교정 (`alias-correction`)](#320-별칭-교정-alias-correction)
   * [3.21 TBox 규칙 재조정 (`tbox-reconcile`)](#321-tbox-규칙-재조정-tbox-reconcile)
4. [미구현(Unimplemented) / 부분 구현 옵션 및 상태 명세](#4-미구현unimplemented--부분-구현-옵션-및-상태-명세)
5. [참고문헌](#5-참고문헌)

---

## 1. 명령어 계층 및 실행 표면

| 실행 환경 | 명령어 표면 | 대상 및 역할 |
| :--- | :--- | :--- |
| **호스트 (Host OS)** | `./cb-manuscript <command>` | 배포 환경, Docker Compose 오케스트레이션, 인프라 사전점검(`preflight`), 백업/복원, 컨테이너 생존 확인(`health`) |
| **호스트 (One-off 임시 컨테이너)** | `./cb-manuscript app <command>` | 배포된 DB/볼륨을 공유하는 `claire` 애플리케이션 작업 실행 (`doctor`, `health`, `recover-run`, `format-migrate`, `regenerate` 등) |
| **로컬 가상환경 (Local Dev)** | `uv run claire <command>` | 소스코드 개발, 로컬 SQLite/Mock 기반 단위 작업 및 테스트 |
| **컨테이너 내부 (Inside Container)** | `claire <command>` | 서비스 상주 데몬(API 서버, 텔레그램 봇, 큐 루프 등) |

> [!IMPORTANT]
> **호스트 환경에서의 실행 표면 엄수 및 에이전트 커맨드 인식 규약**
> 1. **호스트 OS에는 `claire` 바이너리가 직접 존재하지 않습니다**:
>    - 배포 서버(`root@host:~#` 등)의 셸 PATH에는 `claire` 바이너리가 등록되어 있지 않습니다. 호스트 터미널에서 `claire <cmd>`를 직접 입력하면 `command not found` 오류가 발생합니다.
>    - 배포 환경의 모든 앱 one-off 작업은 반드시 **`./cb-manuscript app <command>`** (예: `./cb-manuscript app recover-run`, `./cb-manuscript app doctor --heal`)로 실행해야 합니다.
>    - AI 에이전트는 운영자에게 명령어를 안내할 때 반드시 호스트 배포 표면인 **`./cb-manuscript app <cmd>`** 또는 최상위 운영 표면인 **`./cb-manuscript <cmd>`**를 제공해야 하며, `claire <cmd>`를 단독 추천해서는 안 됩니다.
> 2. **`health` 명령어의 이중 경로 구분**:
>    - `./cb-manuscript health`: 실행 중인 API 컨테이너의 읽기 전용 liveness 확인 (`claire liveness`). `degraded` 상태(인박스 에러 누적)여도 비정상 종료하지 않습니다.
>    - `./cb-manuscript app health`: 임시 컨테이너에서 DB, 비동기 큐, 인박스를 전수 진단하는 전체 애플리케이션 health (`claire health`). 누적 에러/실패 항목이 존재하면 `degraded: true` 및 종료 코드 `1`을 반환합니다.
> 3. **존재하지 않는 명령어 추측 금지 (Zero Speculation)**:
>    - `claire repair`, `cb-manuscript repair`, `cb-manuscript app repair` 등 **`repair`라는 명령어는 존재하지 않습니다**.
>    - **지식그래프 끊긴 참조 정리**: `./cb-manuscript app doctor --heal` 또는 `./cb-manuscript app audit --heal`
>    - **인박스 에러/실패 항목 복구**: `./cb-manuscript app recover-run` (지수 백오프 도래분 재시도) 또는 `./cb-manuscript app replay-failed` (실패 항목 전량 강제 재적재)
>    - **큐 상태 조회**: `./cb-manuscript app queue status` 또는 `./cb-manuscript app queue list inbox`
>    - `cb-manuscript` 최상위 명령어에는 `recover-run`이 없으므로, `./cb-manuscript recover-run`은 `invalid choice`로 차단되며 반드시 `app`을 붙여야 합니다.

### 1.1 개발 절차 (평소 uv, 운영 조건 확인 docker)

평소 개발은 현재 checkout을 uv로 직접 실행한다. docker 개발 스택(`./cb-manuscript dev …`)은 운영과 같은 조건(이미지 빌드, 컨테이너 사용자, Compose 포트 연결)을 확인할 때만 쓴다. docker 개발 스택은 소스를 마운트하지 않으므로 코드 변경은 이미지를 다시 빌드해야 반영된다(`pull_policy: build`라 `up`마다 빌드한다). 개발 환경 전체 안내와 기여 규칙은 [`DEVELOPMENT_ENVIRONMENT.md`](DEVELOPMENT_ENVIRONMENT.md) 및 [`CONTRIBUTING.md`](../../CONTRIBUTING.md)를 본다.

**설정 로딩.** 애플리케이션(`Settings`)은 저장소 루트의 `.env` 하나만 dotenv로 읽고, 프로세스 환경변수가 그 값보다 우선한다. `.env.dev`는 애플리케이션이 직접 읽지 않는다(`cb-manuscript`와 Compose가 `.env` 뒤에 겹쳐 쓴다). uv에서 같은 겹침을 만들려면 `uv run --env-file .env.dev`로 `.env.dev` 값을 프로세스 환경변수로 넣는다. 우선순위는 셸에서 직접 준 변수 > `.env.dev` > `.env`다. Compose가 컨테이너에 따로 넣는 `CLAIRE_INJECT_HOST`·`CLAIRE_INJECT_PORT`와 데이터 경로(`CB_DATA_DIR` → `/app/data`)는 셸에서 직접 준다. `.env`(운영 템플릿)는 `CLAIRE_DB_PATH=data/claire.db`를 두므로 `CLAIRE_DB_PATH`를 빼면 저장소 `data/`의 DB를 쓰게 된다.

1. 의존성과 개발 설정
   ```bash
   uv sync --extra dev --extra stealth --extra audio --extra ko
   ./cb-manuscript dev init    # .env·.env.dev가 없을 때 한 번(§2.1 init)
   ```
   - Python 버전은 3.15.2다. `Dockerfile`의 `FROM python:3.15.2-slim`이 기준이고, `pyproject.toml`은 `requires-python = ">=3.15"`이며, `scripts/ci.sh`와 GitHub 워크플로도 같은 버전을 쓴다. 호스트에 이 버전이 없으면 uv가 내려받는다(uv 0.13.9에서 확인. 0.12.20은 3.15.2를 모른다). `cb-manuscript`만 호스트의 `python3`(표준 라이브러리만)로 돈다.
   - 타입 검사는 ty다(`dev` extra, `pyproject.toml`의 `[tool.ty]`). `uv run ty check`로 돌리고, `scripts/ci.sh`의 4단계가 같은 검사를 한다. `ty-baseline.json`은 검사를 도입한 시점(2026-11-22, ty 0.0.107)의 진단 2,414건을 기록한 파일이며, 이 파일에 없는 진단이 하나라도 나오면 검사가 실패한다. 진단을 고쳤거나 ty를 올려 결과가 달라졌으면 이미지와 같은 extra를 설치한 환경에서 `uv run ty check --update-baseline`으로 파일을 다시 쓴다. 기준선 기능은 ty의 미리보기 기능이라 파일 형식이 릴리스마다 바뀔 수 있다.
   - `uv sync`는 지정하지 않은 extra를 지운다. 이미지와 같은 extra(`stealth`·`audio`·`ko`)를 함께 주어야 전체 테스트(`PYTHONPATH=. uv run --extra dev pytest -q`)가 scrapling·kiwipiepy·numpy를 찾는다. `--extra dev`만 주면 그 테스트들이 `ModuleNotFoundError`로 실패한다.
2. 개발 서버 (`.env.dev`의 `CB_API_BIND`·`CB_API_PORT`·`CB_DATA_DIR`과 같은 값을 준다)
   ```bash
   CLAIRE_INJECT_HOST=127.0.0.1 CLAIRE_INJECT_PORT=8766 CLAIRE_DB_PATH=.dev/data/claire.db \
     uv run --env-file .env.dev claire serve-api
   ```
   - `CLAIRE_FQDN`(`.env.dev`, 기본 `127.0.0.1:8766`)의 포트와 `CLAIRE_INJECT_PORT`가 같아야 브라우저 `Host`가 app으로 판정된다.
   - docker 개발 스택과 같은 데이터 디렉터리와 포트를 쓰므로 둘을 함께 띄우지 않는다(`./cb-manuscript dev down`).
3. 역할 호스트 포트(설계 §5.1). `.env.dev`에 `CLAIRE_USERCONTENT_FQDN=127.0.0.1:8767`(선택 `CLAIRE_MEDIA_FQDN=127.0.0.1:8768`)이 있고 그 IPv4가 `CLAIRE_INJECT_HOST`와 같으면, uv 실행은 같은 프로세스에서 그 포트도 연다(`src/claire/api/dev_listeners.py`). 컨테이너는 `CLAIRE_INJECT_HOST=0.0.0.0`이라 추가로 열지 않고, 개발 Compose가 `CB_USERCONTENT_PORT`·`CB_MEDIA_PORT`·`8769`와 사이드카 포트 `CB_FEDIFY_PORT`(`8791`)를 직접 호스트 포트로 연결한다(`edge` 제외). 정적 프로토타입(RD20)은 설정 없이 app IPv4의 고정 포트 8769에서 열린다(`http://127.0.0.1:8769/`, uv 실행과 개발 Compose 모두). 운영 환경은 항상 `edge`가 단일 `CB_API_PORT` 하나만 연다(`api`·`fedify`는 호스트 포트를 열지 않는다). 확인:
   ```bash
   # 시작 메시지: Claire ASGI 웹 서비스 시작: http://127.0.0.1:8766 (listen=127.0.0.1:8766, 127.0.0.1:8767, env=development)
   curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8766/health    # 200
   curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8767/any/path  # 404 (P2의 usercontent 하위 앱은 비어 있다)
   ```
4. 운영과 같은 조건 확인은 docker 개발 스택으로 한다: `./cb-manuscript dev up`, `./cb-manuscript dev health`, `./cb-manuscript dev logs -f api`, `./cb-manuscript dev down`(§2.4).
5. Two servers with real sidecars, TLS, and DNS (the development network): `./cb-manuscript dev devnet up --servers a,b`, `./cb-manuscript dev devnet check`, `./cb-manuscript dev devnet test`, `./cb-manuscript dev devnet down`. [`DEVELOPMENT_NETWORK.md`](DEVELOPMENT_NETWORK.md) has the rules and the tests.

---

## 2. 호스트 운영 명령어 (`cb-manuscript`)

### 2.1 수명주기 및 환경 관리

#### `init`
환경 설정 파일(`.env`, `.env.dev`)을 템플릿(`.env.example`, `.env.dev.example`)으로부터 안전하게 생성하고 초기화한다 (`ops/cb_manuscript.py::command_init`, `ops/cb_manuscript.py::sync_environment_files`).
* **사용법**:
  ```bash
  ./cb-manuscript init [--fqdn <host>] [--site-domain <domain>] [--usercontent-fqdn <host>] [--media-fqdn <host>] [--api-bind <ipv4>] [--cloudflare-ips-only {0|1}] [--non-interactive]
  ./cb-manuscript dev init
  ```
* **옵션 및 대화형 입력**:
  * 프로덕션 대화형 TTY 실행 시 `CLAIRE_FQDN`, `CLAIRE_SITE_DOMAIN`, `CLAIRE_USERCONTENT_FQDN`, `CLAIRE_MEDIA_FQDN`, `CB_API_BIND`, `CLAIRE_CLOUDFLARE_IPS_ONLY`를 프롬프트로 입력받을 수 있다. 비대화형/자동화 파이프라인에서는 위 플래그와 `--non-interactive`를 사용한다.
  * `--usercontent-fqdn` (`CLAIRE_USERCONTENT_FQDN`): a new production server needs it, because a new server starts in network mode ([ACCOUNTS.md](ACCOUNTS.md) §2.1). It also needs `--site-domain`. `--media-fqdn` (`CLAIRE_MEDIA_FQDN`) is optional. In the prompts, `-` gives a role no host.
* **동작**: 기존 파일이 있을 경우 기존 값을 보존하면서 누락된 신규 변수만 백필하고 `.env`/`.env.dev`를 `0600` 권한으로 저장하며 `data/`, `certs/`, `~/.local/bin`을 준비한다.

#### `install`
최초 배포 파이프라인을 실행한다 (`ops/cb_manuscript.py::command_install`).
* **사용법**: `./cb-manuscript install`
* **실행 순서**:
  1. Sync missing env keys (`ops/cb_manuscript.py::sync_environment_files`), run `preflight` checks, and prepare `~/.local/bin`, `certs/`, and `data/`/`logs/` mounts. A new production server (no database file) without `CLAIRE_USERCONTENT_FQDN` stops here, before the image build (`ops/cb_manuscript.py::_require_new_server_hosts`; `preflight` has the same check).
  2. Build Docker images (`docker compose build`), migrate databases (`claire migrate`, including `src/claire/store/auth_db.py::retire_rauthy_auth_state`), and start the 7-service Compose stack (`api`, `bot`, `refresh`, `recover`, `expand`, `fedify`, `edge`).
  3. Make the one-time setup link of the first administrator in a one-off container (`claire setup-link --json`, `ops/cb_manuscript.py::_make_setup_link`) and print the Web URL and the setup link (`ops/cb_manuscript.py::_print_install_summary`), plus the external reverse proxy checklist in production. The operator opens the link in a browser and finishes the administrator setup on `/setup`. On a server where the setup is complete, `install` prints `Setup: complete` and makes no link. When the link command fails, `install` prints the cause and the command `./cb-manuscript app setup-link`, and its exit code stays 0.

*(Legacy `auth-bootstrap`, `auth-cutover`, and `auth-sync` host subcommands and `claire internal-auth-*` subcommands were retired with Rauthy under `BO1`.)*

#### `update`
Git 저장소 최신 커밋을 가져와 이미지를 다시 빌드하고, 실행 중인 적재(ingest) 작업을 보호하며 서비스를 안전하게 재기동한다 (`ops/cb_manuscript.py::command_update`).
* **사용법**: `./cb-manuscript update [--no-fetch] [--wait-ingest [--wait-ingest-timeout <sec>] | --force-restart] [--yes | -y]`
* **옵션**:
  * `--no-fetch`: 원격 git fetch 생략(로컬 변경사항만으로 빌드 및 재기동).
  * `--wait-ingest`: 서비스 중지 전 `<CB_DATA_DIR>/active_jobs/*.json` 및 `active_ingest.json`에 활성 적재 작업이 있으면 완료될 때까지 대기 후 재기동.
  * `--wait-ingest-timeout <sec>`: `--wait-ingest` 최대 대기 시간(초, 기본값 `900`). 초과 시 컨테이너를 중지하지 않고 오류로 중단.
  * `--force-restart`: 활성 적재 작업이 있어도 대기나 확인 없이 즉시 서비스 재기동 진행.
  * `--yes`, `-y`: 대화형 프롬프트 비활성화. 활성 적재 작업이 있을 때 `--wait-ingest` 또는 `--force-restart`가 없으면 컨테이너를 강제 종료하지 않고 안전하게 중단.
* **Non-mutating env & Rauthy retirement transition**: Existing `.env` files are never overwritten during `update` (`PRINCIPLES.md` E2); retired `CB_RAUTHY*`, `CLAIRE_OAUTH_*`, `CLAIRE_ADMIN_BOOTSTRAP_*`, and `CLAIRE_AUTH_OIDC_ONLY` keys produce an informational notice (`ops/cb_manuscript.py::_notice_retired_rauthy_env`). After `claire liveness` passes, `update` prints a human-readable summary (`ops/cb_manuscript.py::_print_update_summary`) with elapsed time, revision change, web URL, deduplicated store status (`claire.db`, `auth.db`, `client.db`), and a final `Notices` block containing any retired or backfilled env keys. Operators can clean retired keys explicitly with `./cb-manuscript env prune-retired [--dry-run] [--comment]`. `ops/cb_manuscript.py::_stop_current_project` stops any orphaned `rauthy` container by project label before `claire migrate`, `retire_rauthy_auth_state` converges `auth.db` and `idp_providers.json` (printing one-time 24-character recovery passwords for active accounts lacking local/OIDC credentials), and `docker compose up -d --remove-orphans --wait` removes the stopped `rauthy` container while keeping `data/rauthy/` and `data/auth/rauthy/` untouched on disk.
* **활성 적재 보호(Pre-restart Guard)**: Docker 이미지 빌드 직후, 컨테이너 중지 직전에 활성 적재 상태 파일(갱신 1800초 초과 stale 항목 및 `active != true` 제외, `job_id` 기준 중복 제거)을 검사한다. 활성 작업이 있고 정책 플래그가 없으면 대화형 TTY에서는 대기(`w`)·즉시 재기동(`f`)·중단(`a`, 기본값)을 묻고, 비대화형 실행이나 `--yes`에서는 `--wait-ingest` 또는 `--force-restart` 사용을 안내하며 비정상 종료 코드(`2`)로 안전 중단한다.

#### `version`
래퍼 스크립트 및 패키징된 Claire Bible 소스코드의 버전을 출력한다.
* **사용법**: `./cb-manuscript version`

---

### 2.2 인프라 사전 점검 (`preflight`)

#### `preflight`
*(구 `doctor`에서 변경)* 배포 환경, Docker 데몬, Compose 문법, 네트워크 바인딩, 디렉터리 권한, 보안 설정을 사전 검증한다 (`ops/cb_manuscript.py::command_preflight`).
* **사용법**: `./cb-manuscript preflight`
* **검증 항목**:
  * `.env` / `.env.dev` 문법 및 `CLAIRE_ENVIRONMENT` 일치 여부
  * 프로덕션 환경에서 자리표시자 `CLAIRE_FQDN=claire.example.com` 거부
  * `CB_API_BIND` IPv4 유효성 및 `CB_API_PORT` 충돌 여부
  * `CLAIRE_TRUSTED_PROXIES` CIDR 구문 검증 및 퇴역 Rauthy 환경변수 안내(`_notice_retired_rauthy_env`). 프로덕션에서 `CLAIRE_TRUSTED_PROXIES`가 비면 경고를 출력한다(`_trusted_proxies_notice`; preflight를 멈추지 않고 `.env`를 바꾸지 않는다)
  * `CLAIRE_FQDN`과 역할 호스트(`usercontent`, `media`, `prototype`) 일관성 및 개발환경 `CB_FEDIFY_PORT` 충돌 여부
  * `data/` 디렉터리 권한(`0700`) 및 활성 LLM 프로바이더 출력

---

### 2.3 백업, 복원 및 원격 관리

#### `backup`
데이터베이스, Vault 마크다운, 환경 설정을 아카이브로 내보낸다.
* **사용법**: `./cb-manuscript backup [--format {directory,archive}] [--component {data,plugins}] [--with-logs] [--replace | --force | -f]`
* **옵션**:
  * `--format`: `directory` (default) or `archive` (`.tar.gz`). The name is a UTC stamp: `backups/cb-YYYYMMDDTHHMMSSZ` (for example `cb-20261130T130433Z`).
  * `--component`: `data` or `plugins` (repeatable; default: both).
  * `--with-logs`: also back up the log directory (`CB_LOG_DIR`) as the separate component `logs`. Without this option, a backup has no logs. No automatic backup of the logs exists.
  * `--replace`, `--force`, `-f`: 동일 ID의 기존 백업 덮어쓰기.
* **보안 및 WAL 무결성 지침**:
  * **auth.db 온라인 WAL 스냅샷**: `data/auth/auth.db`는 활성 서비스 중 라이브 WAL 손상이나 불일치를 방지하기 위해 파일 단순 복사가 아닌 SQLite 온라인 백업 API(`sqlite3.Connection.backup`)를 호출하여 일관된 스냅샷으로 스테이징된 뒤 아카이브에 포함된다.
  * **master.key 제외 및 보존 지침**: `data/auth/master.key`는 마스터 암호화 키 누출 방지를 위해 백업 매니페스트 및 아카이브 페이로드에서 **반드시 제외**된다. 백업 완료 시 마스터 키(또는 `CLAIRE_SECRET_KEY`)를 별도의 안전한 오프사이트(offsite) 위치에 격리 보관하라는 안내문이 출력된다:
    ```text
    NOTICE: data/auth/master.key is excluded from the backup archive.
    Store the master key (or CLAIRE_SECRET_KEY) separately in a secure offsite location.
    ```
  * **연합(Fedify 사이드카)·내부 서비스 키 파일**: `data/run/`, `data/fedify/`, `data/auth/fedify_service.key`, `data/auth/media_service.key`, `data/auth/bot_service.key`는 backup에서 제외된다. restore 뒤 `claire migrate`가 새 서비스 키를 만든다([`OPERATIONS.md`](OPERATIONS.md) 「Fedify 사이드카(연합) 운영」).

#### `restore`
백업 아카이브로부터 데이터와 설정을 복원한다.
* **사용법**: `./cb-manuscript restore <source> [--component {data,plugins,logs}] [--yes | -y]`
* **옵션**:
  * `source`: 백업 디렉터리 또는 아카이브 파일 경로. The old ID forms (`cb-YYYYMMDD-HHMMSS`, `cb-YYYYMMDD`) and the new form (`cb-YYYYMMDDTHHMMSSZ`) are accepted.
  * `--component`: 복원 대상 컴포넌트 (default: each component of the backup). The restore of `logs` puts back each log file that the log directory does not have; a current file with the same name stays.
  * `--yes`, `-y`: 덮어쓰기 경고 확인 프롬프트 생략.
* **보안 검증 및 master.key 보존**:
  * 백업 아카이브에 `master.key`가 포함되어 있을 경우 복원을 즉시 거부(`ManuscriptError`)한다.
  * 호스트에 기존 `data/auth/master.key`가 존재할 경우, 컴포넌트 교체(Swap) 중 이를 임시 스테이징으로 안전하게 복사·보존하여 복원 완료 후에도 `0600` 권한으로 유지한다.

#### `remote`
원격 호스트에 SSH로 접속하여 배포 수명주기 명령을 실행한다 (`ops/cb_manuscript.py::command_remote`). 대상 호스트와 경로는 `.env.deploy`의 `DEPLOY_REMOTE`·`DEPLOY_PATH`에서 읽으므로 `<host>` 위치 인자는 받지 않는다.
* **사용법**: `./cb-manuscript remote install` 또는 `./cb-manuscript remote update`

---

### 2.4 컨테이너 및 서비스 제어 (Compose Passthrough)

| 명령 | 사용법 및 설명 | 주요 옵션 |
| :--- | :--- | :--- |
| `up` | `./cb-manuscript up` (기본: `-d --wait` 안전 기동) | `--build`, `--no-deps`, `[service...]` |
| `down` | `./cb-manuscript down` (컨테이너 정지 및 정리) | `-v` (볼륨 삭제 주의), `--remove-orphans` |
| `restart` | `./cb-manuscript restart [service...]` (서비스 재시작) | `[service...]` |
| `status` | `./cb-manuscript status` (`docker compose ps` 컨테이너 상태) | — |
| `logs` | `./cb-manuscript logs [-f] [--tail N] [service...]` (로그 확인). `cb-manuscript` adds `--timestamps` when the arguments do not have `--timestamps` or `-t`: each line starts with the UTC time of the Docker record (`2026-11-30T13:36:43.367824847Z`). | `-f` (follow), `--tail <N>` |
| `shell` | `./cb-manuscript shell [service] [cmd...]` (컨테이너 셸 진입) | 기본 서비스: `api` |
| `health` | `./cb-manuscript health` (컨테이너 내부 HTTP liveness 확인) | — |
| `env prune-retired` | `./cb-manuscript env prune-retired` (remove or comment out retired Rauthy/OIDC-cutover variables in `.env` / `.env.dev`) | `--dry-run`, `--comment` |
| `app` | `./cb-manuscript app <claire_cmd...>` (One-off 앱 명령 실행) | `--advanced` (안전 가드 우회) |
| `compose` | `./cb-manuscript compose <docker_compose_args...>` | Compose 인자 직접 전달 |

---

## 3. 애플리케이션 CLI 명령어 (`claire` / `app`)

`claire`는 Python 패키지 내부 엔트리포인트이며, 로컬에서는 `uv run claire <cmd>`, 배포 환경에서는 `./cb-manuscript app <cmd>`로 실행한다.

**`target` 해석** (`store.db.resolve_document_targets`, [PRINCIPLES.md](../PRINCIPLES.md) D1): (1) 정확한 문서 ID, (2) URL 정규화 전에 꺼낸 `?s=` 공유 토큰 또는 16자 토큰, (3) URL(`https://`가 없으면 붙인다)과 정규화 URL, (4) 제목·URL·ID 부분 일치(최신순, 최대 50건). 문서 하나만 바꾸는 명령은 `resolve_single_document_target`을 써서 여러 건 일치를 오류로 거부한다. 단, ID나 토큰으로 일치한 것이 정확히 하나면 그것을 쓴다.

**Times in the output and in the input** (TIME_AND_LOG_UNIFICATION_DESIGN U4, U6): a time in the text output of `claire` is the UTC text `2026-11-30T13:04:33.215Z` (RFC 3339 with `Z` and milliseconds). Where it helps, the output adds a duration in plain English (`5 minutes ago`, `expires in 5 hours`). `--json` output gives this text or Unix seconds. A time input (`--since`) is Unix seconds, or an ISO 8601 date or time. An input without an offset is UTC on each server: `--since 2026-11-01` is `2026-11-01T00:00:00Z`.

### 3.1 시스템 상태 및 지식그래프 진단/정리

| 명령 | 호스트 실행 (`./cb-manuscript app`) | 로컬 가상환경 (`uv run claire`) | 설명 |
| :--- | :--- | :--- | :--- |
| `audit` | `./cb-manuscript app audit [<target>] [--check {all,graph,residuals}] [--heal] [--json]` | `uv run claire audit [...]` | **[통합 감사]** 지식그래프 무결성, 오염 잔재, 툼스톤 위반 전수 점검. `--heal`은 끊긴 참조 정리 |
| `doctor` | `./cb-manuscript app doctor [--heal \| --apply] [--yes] [--json]` | `uv run claire doctor [...]` | 지식그래프 무결성(고아 노드/엣지, FTS 불일치) 진단. `--heal`은 끊긴 참조 정리 (`audit --check graph`의 별칭) |
| `tbox-reconcile` | `./cb-manuscript app tbox-reconcile [--kb <kb>] [--max-hops {2\|3}] [--migrate-legacy] [--json]` / `./cb-manuscript app --advanced tbox-reconcile --apply [--kb <kb>] [--max-hops {2\|3}] [--migrate-legacy] [--yes] [--json]` | `uv run claire tbox-reconcile [...]` | 선언적 TBox 대칭(`RULE_SYMMETRY`)·유한 추이(`RULE_TRANSITIVE`) 추론, 구버전 `part_of (Person -> Org)` → `member_of` 변환(`--migrate-legacy`), 모순 태깅(`RULE_CONTRADICTION`) 실행. 기본은 읽기 전용 dry-run이며 호스트 `--apply`는 `--advanced` 필요(§3.21) |
| `preflight` | `./cb-manuscript app preflight` | `uv run claire preflight` | 파이썬 환경, 설정값, Gemini API Key, sqlite-vec 모듈, DB 연결 사전 점검. Notes (not start blockers): a `TZ` value other than `UTC` in the process environment or in the env file has no effect and can be removed; when `CLAIRE_LOG_DIR` is not set, the process writes no log file |
| `health` | `./cb-manuscript app health` | `uv run claire health` | DB, 큐(Queue), Inbox 상태를 담은 건강 진단 JSON 출력. 누적 에러 시 `degraded: true` 반환 (주의: 호스트 컨테이너 생존 확인은 `./cb-manuscript health`) |
| `liveness` | `./cb-manuscript app liveness` | `uv run claire liveness` | Read-only schema check per unique physical knowledge DB file (`claire.db`) plus `auth.db` and `client.db` store status (Degraded 시 비정상 종료 안 함) |
| `status` | `./cb-manuscript app status` | `uv run claire status` | 운영 상태, DB 테이블 카운트, 프로바이더 설정 전체 출력 |
| `queue` | `./cb-manuscript app queue status` / `... queue list <inbox\|refresh\|expand>` | `uv run claire queue status` | 비동기 큐 상태 분포와 대기·오류 항목 조회 |
| `stats` | `./cb-manuscript app stats [-t <theme>]` | `uv run claire stats [...]` | 지식그래프 노드(엔티티) 및 엣지(관계) 카운트 출력 (멀티 테마 지원) |
| `repo` | `./cb-manuscript app repo` | `uv run claire repo` | Git 소스 저장소 정보 및 원격 URL 출력 |
| `server check` | `./cb-manuscript app server check {--network \| --federation} [--json]` | `uv run claire server check {--network \| --federation} [--json]` | 서버 준비 검사. `--network`는 네트워크 모드 검사 G1–G9, `--federation`은 연합 검사 GF1–GF20을 실행한다([FEDERATION.md](FEDERATION.md) §7.2). 둘 중 하나는 반드시 주어야 하고 함께 줄 수 없다. 모든 필수 검사가 통과할 때만 종료 코드 `0`(경고 수준인 GF17–GF20은 종료 코드를 바꾸지 않는다) |
| `federation requeue` | `./cb-manuscript app federation requeue [--max-age-hours <N>] [--apply] [--json]` | `uv run claire federation requeue [...]` | 사이드카 DB(`data/fedify/fedify.db`)를 잃은 뒤의 복구. 최근 N시간(기본 72) 안에 사이드카로 넘어간(`handed_off`) 연합 작업을 `pending`으로 되돌려 다시 전달하게 한다. `--apply`가 없으면 개수만 센다([`FEDERATION.md`](FEDERATION.md) §7.4) |
| `federation prune` | `./cb-manuscript app federation prune [--apply] [--json]` | `uv run claire federation prune [...]` | 연합 클라이언트의 보존 기간 실행과 미디어 캐시 정리. 먼저 계정 보존 기간(계정 값과 서버 값 중 작은 값)을 넘긴 타임라인 항목을 지운다(별표·적재된 항목, 남는 항목의 부모, 자기 노트는 남긴다). 그다음 관리자 설정 `media_evict_days`(기본 30일) 동안 접근이 없는 항목과 어떤 타임라인 항목도 쓰지 않는 항목을 미디어 저장소의 파일과 함께 지운다. `api` 프로세스가 하루에 한 번 같은 일을 한다. `--apply`가 없으면 개수만 센다([`FEDERATION.md`](FEDERATION.md) §21.4) |
| `feeds poll` | `./cb-manuscript app feeds poll [--account <ID>] [--feed <ID>] [--force] [--limit <N>] [--json]` | `uv run claire feeds poll [...]` | 계정 피드(RSS·Atom·JSON Feed)를 지금 폴링한다. 기본은 `api` 프로세스의 스케줄러처럼 폴링 시각이 된 피드만(최대 `--limit`, 기본 100) 조건부 `GET`으로 읽는다. `--force`는 시각 전이거나 백오프 중인 피드도 읽는다. 실패(429·5xx 등)는 백오프를 둔다([`FEDERATION.md`](FEDERATION.md) §15) |
| `media migrate` | `./cb-manuscript app media migrate --to object-storage [--apply] [--dry-run] [--delete-source] [--json]` | `uv run claire media migrate [...]` | 로컬 미디어(`data/media`, `data/images`)를 오브젝트 스토리지 버킷으로 복사한다. 파일마다 올리고 다시 읽어 SHA-256을 비교하며, 같은 해시로 이미 있는 파일은 건너뛰므로 다시 실행할 수 있다. 기본은 dry-run이고 `--apply`가 실제로 복사한다. `--delete-source`는 모든 파일이 통과한 뒤에만 로컬 파일을 지우고, media 호스트(`CLAIRE_MEDIA_FQDN`)가 없으면 거부한다([`OPERATIONS.md`](OPERATIONS.md) "미디어 저장소") |
| `migrate` | *(배포 시 install/update 단계에서 자동 실행)* | `uv run claire migrate` | 등록된 모든 활성 지식 베이스 DB를 현재 스키마 버전으로 초기화/업그레이드하고 버전과 `schema_lineage`를 검증 |

A run of `migrate` that makes the database file makes a new server: it writes network mode and the server tier `none` and prints `migrate: new server: mode=network server_tier=none` (`src/claire/accounts/new_server.py`, [ACCOUNTS.md](ACCOUNTS.md) §2.1). In production such a run needs `CLAIRE_USERCONTENT_FQDN`; without it `migrate` makes no database and ends with exit code `1`. A database that is there keeps its mode.

`migrate` runs once per unique physical knowledge database file (`src/claire/ops/health.py::_group_targets_by_db_path`), always in multi-KB mode (`CLAIRE_MULTI_THEME` is retired), and prints one summary line per physical DB file with its KB count (`kbs=<N>`) and any schema version transition. 한 DB가 실패해도 나머지를 계속 점검하며, 하나라도 실패하면 최종 종료 코드는 `1`이다. `health`와 `liveness`는 DB를 생성하거나 마이그레이션하지 않고 읽기 전용 연결과 스키마 버전·계보를 검사한다(`liveness`는 물리 DB 단위로 중복 없이 점검하고 `auth.db`, `client.db` 상태를 `stores`에 포함한다). v12는 진단 행을 보존해 v11로 철회한 뒤 같은 실행에서 v13으로 승격한다. 손상된 `themes.json`도 기본 레지스트리로 덮어쓰지 않고 실패로 보고한다.[^multi-theme-operations]

Before the knowledge database, `migrate` initializes or upgrades `data/auth/auth.db` and prints `auth_db schema_version=<AUTH_DB_SCHEMA_VERSION>` (currently `12`, preserving `account_emails`, inert `rauthy_admin_gates`, portable actor keys, and hashed session nonces per `PRINCIPLES.md` A3). On error, it stops with exit code `1` before touching the knowledge database. It then initializes `client.db`, creates or fixes `0600` permissions on `data/auth/fedify_service.key`, the media daemon key `data/auth/media_service.key`, and the internal bot service key (stopping with `migrate: internal service key error` and exit code `1` on invalid 32-byte key files; see [`FEDERATION.md`](FEDERATION.md) §5.2), migrates the knowledge database(s), and runs `src/claire/store/auth_db.py::retire_rauthy_auth_state` idempotently (`BO8`). If `retire_rauthy_auth_state` issues one-time 24-character recovery passwords for active accounts that lack both a local password and a non-Rauthy OIDC identity, `migrate` prints them once on stdout. The legacy `auth-bootstrap`, `auth-cutover`, `internal-auth-*` commands, and legacy Rauthy ops helpers are retired (`BO1`). Verification: `src/claire/cli.py::cmd_migrate`, `tests/test_login_flow.py::test_migrate_initializes_auth_db`, `tests/test_federation_internal.py::test_migrate_makes_the_service_key`, `tests/test_rauthy_retirement_migration.py`.

`server check`는 지식 DB를 읽기 전용으로 열고 데이터를 바꾸지 않는다. DB를 열 수 없으면 종료 코드 `1`이다. 기본 출력은 검사마다 `<ID> PASS|FAIL <이름>: <설명>` 한 줄과 마지막 요약 줄(`network readiness: PASS` 또는 `federation readiness: FAIL` 형태)이다. `--json`은 `{"check": "network"|"federation", "items": [{"id", "name", "passed", "detail"}], "passed": bool}`을 출력한다. 관리자 API(`POST /api/admin/server/mode`, `GET /api/admin/federation`)가 같은 검사 함수를 쓴다. 연합 준비 검사는 관문이 아니라 상태 보고다(연합에는 스위치가 없다). `--federation`의 GF7은 이 명령을 실행한 프로세스에서 공개 origin으로 HTTP 요청을 한 번 보낸다. 검사 항목은 [`FEDERATION.md`](FEDERATION.md) §7.2에 있다. 확인 기준: `src/claire/cli.py`의 `cmd_server`, `tests/test_federation_readiness.py`.

v15로 올릴 때 한 계정에 기본 테마(`is_personal=1`)가 둘 이상이면 `migrate`(따라서 `update`)가 아무것도 쓰지 않고 실패하며, 오류에 계정과 `themes.id` 목록이 나온다. 어느 테마를 기본으로 둘지 정해 나머지의 `is_personal`를 0으로 고친 뒤(`data/themes.json`과 `knowledge_bases` 테이블) `./cb-manuscript update`를 다시 실행한다([`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md) v15 절).

#### `doctor`
지식그래프(Knowledge Graph) 및 SQLite DB의 참조 무결성을 정밀 진단하고, `--heal`로 끊긴 참조 정리(Broken Reference Cleanup, `heal_graph`)를 한다. 서버 관리자 콘솔 `/admin/graph`의 카드 "끊긴 참조 정리"도 같은 함수로 점검(`dry_run`)하고 정리한다.
* **사용법**:
  ```bash
  ./cb-manuscript app doctor          # 기본: Dry-run 진단 보고서 출력
  ./cb-manuscript app doctor --heal   # 끊긴 참조 정리 실행
  ./cb-manuscript app doctor --apply  # 끊긴 참조 정리 실행 (동일)
  ./cb-manuscript app doctor --heal -y # 확인 없이 끊긴 참조 정리
  ./cb-manuscript app doctor --json   # 기계 판독용 JSON 출력
  ```
* **옵션**:
  * `--heal`, `--apply`: 고아 관계 삭제, 출처 정제, FTS 색인 재구축 등 끊긴 참조 정리 적용.
  * `--yes`, `-y`: 확인 프롬프트 생략.
  * `--json`: 진단 결과를 JSON 포맷으로 출력.
* **진단/정리 범위**:
  1. **고아 관계 (Dangling Relations)**: 연결 대상 엔티티가 없는 엣지 탐지/삭제.
  2. **유효하지 않은 출처 참조 (Stale Sources)**: 삭제된 문서를 가리키는 `sources` JSON 필터링.
  3. **유령/고아 엔티티 (Ghost Entities)**: 유효 문서 출처 및 연결 관계가 0개인 고아 노드 회수.
  4. **고아 임베딩 (Orphan Embeddings)**: 엔티티가 삭제된 벡터 데이터 정리.
  5. **FTS 전문 색인 불일치 (FTS Desync)**: 실존 엔티티 기준 `entities_fts` 재색인.
  6. **오염 요약 마크업 탐지**: AsciiDoc 문법이 섞인 요약 탐지 및 `regenerate` 안내.

#### `queue` 큐 대시보드
`queue`는 `raw_inbox`, `refresh_queue`, `expand_queue`의 상태 분포와 처리 대기·오류 항목을 한 번에 조회한다.[^queue-implementation]

* **사용법**:
  ```bash
  ./cb-manuscript app queue status          # 세 큐의 집계 및 대기·오류 항목
  ./cb-manuscript app queue list inbox      # raw_inbox만 조회
  ./cb-manuscript app queue list refresh    # refresh_queue만 조회
  ./cb-manuscript app queue list expand     # expand_queue만 조회
  ./cb-manuscript app queue list inbox --limit 50
  ```
* **출력 범위**:
  * `inbox`는 상태별 건수, 즉시 재시도 가능한 `error` 항목 수, 최근 `error`·`failed` 항목을 표시한다.
  * `refresh`와 `expand`는 상태별 건수와 `pending`·`error` 항목을 표시한다. `refresh`는 URL과 사유를, `expand`는 문서 ID를 포함한다.
  * `list`에는 `inbox`, `refresh`, `expand` 중 하나가 필수다. 누락하면 종료 코드 `2`를 반환한다. `--name`은 위치 인수와 같은 역할을 하는 호환 별칭이다.
  * `--json`은 현재 세 큐 모두의 상태별 건수만 출력하며, `list`의 상세 행이나 큐 필터를 JSON에 반영하지 않는다.

> [!CAUTION] 텍스트 대시보드는 `raw_inbox` 페이로드와 `refresh_queue` URL의 앞부분을 표시한다. 터미널 로그를 외부로 전달하거나 공유 저장소에 보관하지 않는다.[^queue-implementation]

---

### 3.2 수집 및 적재 (Ingest)

#### `ingest <payload>`
URL, 일반 텍스트, 또는 로컬 파일로부터 문서를 수집하고 지식그래프를 구축한다.
* **사용법**: `claire ingest "https://example.com/article" [-t <theme>] [--full | --standard] [--effort <level>] [--expand | --no-expand] [--format adoc] [--extraction-mode {provider,client}] [--rendition {concise,academic}]`
* **주요 옵션**:
  * `-t <theme>`, `--theme <theme>`: 적재 대상 테마 지정 (테마 ID, 일련번호, 또는 레이블 이름 지원). 미지정 시 기본 지식베이스(ID 0)에 적재.
  * `--full`, `--full-content`, `--no-truncate` / `--standard`, `--truncate`: 원문 길이 무절단 수집(기본 `--full`) 또는 설정된 길이 제한 절단 수집(`--standard`).
  * `--effort <level>`, `-e <level>`: LLM 추론 노력 수준 지정 (`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`; 활성 프로바이더 지원 범위 검증).
  * `--expand` / `--no-expand`: 본문에서 추출된 외부 링크 URL들을 링크 확장 큐(`expand_queue`)에 등록하거나 제외.
  * `--format adoc`: 상세 detail 렌더링 포맷 지정 (`adoc`만 지원, RD23).
  * `--extraction-mode {provider,client}`: 이 적재의 추출 모드(AED4-rev). `provider`는 서버 프로바이더로 즉시 추출하고, `client`는 원문을 에이전트 클라이언트 대기열에 넣는다(`(mode=client-staging)` 출력). 미지정 시 API(서버 프로바이더)가 있으면 `provider`, 없으면 `client`.
  * `--rendition {concise,academic}`: 대표 정리본(기본) 외에 이 정리본도 만든다. 여러 개는 옵션을 되풀이한다. 정리본마다 모델 호출이 한 번 는다. `provider`는 바로 만들고(`RENDITION concise: made`), `client`는 에이전트 클라이언트 작업에 넣는다(`RENDITIONS: queued for the agent client`).

#### `reingest <target>`
기존 문서 또는 URL을 다시 수집하여 엔티티, 관계, 임베딩, 요약, 상세(detail)를 완전히 재적재한다.
* **사용법**: `claire reingest <target> [--doc-id <ID>] [--url <URL>] [-t <theme>] [--full-content] [--effort <level>] [--extraction-mode {provider,client}] [--untombstone] [--apply] [--dry-run] [--yes] [--json]`
* **주요 옵션**:
  * `target`: 재적재 대상 문서 ID, URL, 공유 링크(`/p?s=token`), 검색어, 또는 신규 적재 페이로드.
  * `-t <theme>`, `--theme <theme>`: 대상 테마 지정 (ID, 시퀀스, 또는 레이블).
  * `--full`, `--full-content`: 원문 길이 제한 없이 전체 무절단 수집.
  * `--effort <level>`: LLM 사고/추론 레벨 지정 (`none`, `minimal`, `low`, `medium`, `high`, `max`).
  * `--extraction-mode {provider,client}`: `provider`는 서버 프로바이더로 다시 추출하고, `client`는 원문을 다시 수집해 에이전트 클라이언트 대기열에 넣는다(URL 없는 기존 문서는 `provider`로만 다시 추출). 미지정 시 `ingest`와 같은 기본값.
  * `--untombstone`: 대상 문서가 이전에 소각(Purge)되어 툼스톤이 등록된 경우, 툼스톤을 원자적으로 해제하고 재적재 허용.
  * `--apply`: 실제 재적재 실행 (기본값: Dry-Run 진단 리포트 출력).
  * `--dry-run`: 변경 없이 시뮬레이션 진단만 출력 (기본값).
  * `-y`, `--yes`: 비대화형 환경에서 확인 프롬프트 생략.
  * `--json`: 결과를 JSON 형식으로 출력.

---

### 3.3 검색 및 질의 (Search)

#### `search <query>`
FTS5 전문 검색과 벡터 임베딩 코사인 유사도를 결합한 하이브리드 검색을 수행하고, LLM을 통해 인용 출처가 포함된 종합 답변을 생성한다. `src/claire/cli.py::cmd_search`는 대상 KB의 `kb_id`를 `src/claire/retrieval/query.py::search`에 전달해 `fictional` 공유 KB에서 `[WORLDVIEW: fictional]` 컨텍스트 프레이밍과 허구 세계관 요약 프롬프트를 적용한다. 개인 KB의 컨텍스트에는 KB 전체에 대한 줄이 없고, `fictional` 엔티티·관찰·관계마다 `[fiction]` 표시가 붙으며, 요약 프롬프트는 표시된 진술이 허구 안에서만 참이라고 알린다.
* **사용법**: `claire search "검색 질의어" [--no-summary] [--limit 8]`
* **주요 옵션**:
  * `--no-summary`: LLM 종합 요약을 건너뛰고 랭킹된 원본 매칭 엔티티/문서 스니펫만 빠르게 반환.
  * `--limit <N>`: 검색 결과 상위 노출 개수 (기본값: 8).

---

### 3.4 재생성, 백필, 포맷 마이그레이션 및 복구

| 명령 | 호스트 실행 (`./cb-manuscript app`) | 로컬 가상환경 (`uv run claire`) | 설명 |
| :--- | :--- | :--- | :--- |
| `reprocess` | `./cb-manuscript app reprocess [<target>] [-c {all,summary,detail,graph,format}] [-s {all,missing,corrupted,tables}] [--apply] [--json]` | `uv run claire reprocess [...]` | **[통합 재처리]** 요약, 상세, 그래프, 포맷 등 파생 데이터 일괄 갱신 엔진 |
| `regenerate` | `./cb-manuscript app regenerate [<target>] [--kb <ref> \| -t <theme>] [--tables] [--contradictions] [--shared-kb-sources <kb>] [--model <name>] [--exclude-model <name>] [--since <ts>] [--all-themes] [--summary] [--detail] [--graph] [--graph-only] [--reset-graph] [--all] [--apply] [--force] [--yes] [--effort <level>]` | `uv run claire regenerate [...]` | 특정 문서 또는 표(Table)·모순/스키마 불일치·공유 KB 기여 원본·모델·기간 조건 문서 컴포넌트(요약/상세/그래프) 선택적 LLM 재생성, `--graph-only` 그래프 전용 재추출, `--reset-graph` 대상 KB 전체 그래프 초기화 재구축 (기본: dry-run, 실행: `--apply`) |
| `judge-worldview` | `./cb-manuscript app judge-worldview <doc_id> \| --all --kb <ref> \| --list --kb <ref> [--json]` | `uv run claire judge-worldview [...]` | **[code]** 개인 지식 베이스에서 세계관(현실/허구)이 미판정인 문서의 저장된 추출을 판정한다. 문서마다 서버 LLM 호출 1회, 본문 변경 없음 (`--list`: 대상 목록만, 호출 없음) |
| `summary-regenerate`| `./cb-manuscript app summary-regenerate [<target>] [--tables] [--apply] [--force] [--effort <level>]` | `uv run claire summary-regenerate [...]` | `reprocess -c summary`의 단축 Alias |
| `format-migrate` | `./cb-manuscript app format-migrate [--format adoc] [--apply] [--yes] [--json]` | `uv run claire format-migrate [...]` | 문서 렌더링 포맷 진단 및 일괄 변환 (기본: dry-run, 실행: `--apply`) |
| `format-status` | `./cb-manuscript app format-status [--format adoc] [--json]` | `uv run claire format-status [...]` | 문서 detail이 AsciiDoc인지, 아닌지, 누락인지 통계 출력. `--format`은 `adoc`만 받는다 |
| `truncation-status` | `./cb-manuscript app truncation-status [<target>] [--json]` | `uv run claire truncation-status [...]` | 원문 절단(20k 슬라이싱) 및 메타데이터 누락 문서 진단 리포트 (단축: `truncation-scan`) |
| `truncation-backfill` | `./cb-manuscript app truncation-backfill [<target>] [--apply] [--mark-refresh] [--force] [--yes] [--json]` | `uv run claire truncation-backfill [...]` | 메타데이터 누락 절단 문서에 `raw_truncated` 소급 기록 (기본: dry-run, 실행: `--apply`, 단축: `backfill-truncation`) |
| `stt-scan` | `./cb-manuscript app stt-scan [<target>] [--doc-id <ID>] [--json]` | `uv run claire stt-scan [...]` | 오디오/비디오 문서 음성 전사(STT) 상태, 절단 여부 및 detail 작성 상태 정밀 진단 (단축: `scan-stt`) |
| `stt-backfill` | `./cb-manuscript app stt-backfill [<target>] [--doc-id <ID>] [--apply] [--dry-run] [--force] [--json]` | `uv run claire stt-backfill [...]` | 과거 음성/영상 문서의 `is_stt` 메타데이터 및 `stt` 태그 소급 적용 (기본: dry-run, 실행: `--apply`, 단축: `backfill-stt`) |
| `artifact-migrate` | `./cb-manuscript app artifact-migrate [--level N] [--stop-on-error] [--apply] [--dry-run] [--json]` | `uv run claire artifact-migrate [...]` | 구형 gzip(`.txt.gz`) 원문 아티팩트를 zstandard(`.txt.zst`)로 무손실 일괄 변환 (기본: dry-run, 실행: `--apply`) |
| `backfill-detail` | `./cb-manuscript app backfill-detail [--tables] [--format adoc] [--limit N] [--force]` | `uv run claire backfill-detail [...]` | 상세(detail) 렌더링이 누락되었거나 표가 포함된 문서 일괄 생성 (`reprocess -c detail -s missing`의 별칭) |
| `backfill-summary` | `./cb-manuscript app backfill-summary [--limit N]` | `uv run claire backfill-summary [...]` | 요약이 누락된 기존 문서의 요약 일괄 생성 (`reprocess -c summary -s missing`의 별칭) |
| `backfill-images` | `./cb-manuscript app backfill-images [--limit N]` | `uv run claire backfill-images [...]` | 문서 내 참조된 이미지 에셋 추출 및 다운로드 백필 |
| `recompile-html` | `./cb-manuscript app recompile-html [<target>] [-t <theme>] [--all]` | `uv run claire recompile-html [...]` | 저장된 상세(detail)로부터 `detail_html` AOT 사전 컴파일 갱신 (멀티 테마 및 단건 대상 지원) |
| `reextract` | `./cb-manuscript app --advanced reextract [--tables] [--no-rebuild] [--limit N]` | `uv run claire reextract [...]` | 저장된 `raw_text`로부터 지식그래프 전체(또는 표 포함 문서)를 재추출 (파괴적 명령으로 호스트에서 `--advanced` 필요) |
| `re-embed` | `./cb-manuscript app re-embed [--target-space <id|model>] [--mode sync\|batch] [--calibrate] [--cutover] [--no-cutover] [--limit N] [--dry-run]` | `uv run claire re-embed [...]` | 엔티티 일괄 재임베딩(고정 모델 `gemini-embedding-001`, `3072d`), v39 그림자 백필(`--target-space`), Batch API 실행(`--mode batch`), 4계층 임계값 교정(`--calibrate`), 원자 전환(`--cutover`) (`reembed` 별칭 지원) |
| `link-relations` | `./cb-manuscript app link-relations [--limit N] [--min-score F] [--dry-run]` | `uv run claire link-relations [...]` | 기존 지식 그래프 내의 엔티티 간 벡터 유사도를 기반으로 횡단 관계(Edge)를 자동 발굴·수립 (기본: apply, 시뮬레이션: `--dry-run`) |
| `recover-run` | `./cb-manuscript app recover-run [--limit N] [--max-attempts N]` | `uv run claire recover-run [...]` | **[에러 인박스 자동복구]** 재시도 기한(next_retry_at)이 도래한 실패 항목 지수 백오프 1회 재처리 |
| `replay-failed` | `./cb-manuscript app replay-failed [--limit N] [--include-failed]` | `uv run claire replay-failed [...]` | **[실패 인박스 강제 재적재]** `raw_inbox`의 에러/실패 항목을 즉시 수동 강제 재적재 |
| `recover-loop` | *(Compose 서비스로 실행)* | `uv run claire recover-loop [...]` | 모든 활성 테마의 에러 복구 큐를 전역 batch 한도 안에서 순환 처리하는 자동 데몬 |
| `refresh-mark` | `./cb-manuscript app refresh-mark [--older-than-days N]` | `uv run claire refresh-mark [...]` | 구버전/빈약 문서를 갱신 큐(`refresh_queue`)에 마킹 |
| `refresh-run` | `./cb-manuscript app refresh-run [--limit N]` | `uv run claire refresh-run [...]` | 갱신 큐 1회 배치 처리 |
| `refresh-loop` | *(Compose 서비스로 실행)* | `uv run claire refresh-loop [...]` | 모든 활성 테마의 watch·갱신 큐를 순환 처리하는 상주 데몬 |

#### `regenerate`
특정 문서의 컴포넌트(요약, 상세 detail, 그래프 노드/엣지)를 LLM을 통해 선택적으로 재생성하고 DB를 갱신한다. (`doc-regenerate`, `regenerate-doc`, `regen` 호환 별칭 지원)
* **사용법**:
  ```bash
  ./cb-manuscript app regenerate <target> --summary              # Dry-run 진단 (기본)
  ./cb-manuscript app regenerate <target> --summary --apply      # 실제 LLM 호출 및 DB 갱신
  ./cb-manuscript app regenerate <target> --detail --apply       # 상세(detail) 재생성 및 DB 갱신
  ./cb-manuscript app doc-regenerate --doc-id <id> --component detail --apply # 호환 별칭 및 컴포넌트 지정
  ./cb-manuscript app regenerate <target> --summary --apply --effort high # 추론 레벨 지정
  ./cb-manuscript app regenerate --corrupted --summary           # 오염된 요약 일괄 스캔
  ./cb-manuscript app regenerate --tables --all                  # 표 포함 문서 일괄 진단 (Dry-run)
  ./cb-manuscript app regenerate --tables --all --apply          # 표 포함 문서 요약/상세/그래프 일괄 재생성
  ./cb-manuscript app regenerate --kb personal --contradictions --graph-only          # 활성 모순·스키마 불일치 근거 문서만 진단 (Dry-run)
  ./cb-manuscript app regenerate --all-themes --shared-kb-sources <18-digit-kb-number> --contradictions --graph-only # 공유 KB 모순을 일으키는 개인 KB 원본 문서 진단 (Dry-run)
  ./cb-manuscript app regenerate --all-themes --model gemini-4-hydrogen-medium --since 2026-11-25T13:53:44+09:00 --all # 특정 모델/시점 이후 전체 개인 KB 감사 (Dry-run)
  ./cb-manuscript app regenerate <target> --all --apply          # 특정 문서 전체 재생성
  ./cb-manuscript app regenerate --kb <18-digit-kb-number> --graph-only --reset-graph           # 공유 KB 그래프 전용 초기화 재구축 미리보기 (Dry-run)
  ./cb-manuscript app regenerate --kb <18-digit-kb-number> --graph-only --reset-graph --apply --yes
  ./cb-manuscript app --advanced tbox-reconcile --kb <18-digit-kb-number> --apply --yes         # 재구축 뒤 결정론적 TBox 대칭·추이·모순 재조정
  ```
* **옵션**:
  * `target`: 문서 ID, 공유 토큰(예: `dzr73zpxh2bah4vp`), 또는 공유 URL (`https://.../p?s=token`).
  * `--token <token>`: 명시적 공유 토큰 지정.
  * `--doc-id <id>`: 명시적 문서 ID 지정.
  * `--kb <ref>`: 대상 지식베이스 지정 (`"personal"`, 18자리 외부 KB 번호, 내부 ID, 또는 레이블). `--theme`/`-t`와 함께 줄 수 없다 (`src/claire/cli.py::get_effective_settings`, `src/claire/store/knowledge_base.py::KnowledgeBaseManager.resolve_cli_kb`).
  * `-t, --theme <ref>`: 대상 지식베이스 지정. `src/claire/store/knowledge_base.py::KnowledgeBaseManager.resolve_cli_kb` 및 `src/claire/store/knowledge_base.py::KnowledgeBaseManager.get_kb`를 통해 18자리 외부 KB 번호도 함께 허용한다(부분 레이블 일치는 `--reset-graph`가 아닐 때만 허용, 모호한 레이블은 거부).
  * `-c, --component {all,summary,detail,graph,graph-only,format}`: 재생성 대상 컴포넌트 명시적 지정 (`detail` 지정 시 `--detail`, `graph-only` 지정 시 `--graph-only`와 동일).
  * `--summary`: 요약(summary) 재생성 (기본 대상). 지식그래프 노드/엣지는 100% 보존.
  * `--detail`: 상세(detail) 렌더링 텍스트 재생성.
  * `--renditions`: **[code]** 본문을 다시 만드는 요청(`--detail`, `--graph`, `--all`, `--refetch`)에서 대표 정리본과 함께 문서에 있는 추가 정리본(`concise`, `academic`)도 다시 만든다. 본문을 다시 만들지 않는 요청에 주면 오류(종료 코드 1). `--refetch`는 추가 정리본을 지우므로 결과에 `skipped_refetch`로 나온다. 템플릿을 하나씩 고르는 선택은 웹 대화상자와 HTTP `renditions` 필드에 있다(`src/claire/ingest/service.py::regenerate_components(renditions=...)`).
  * `--graph`: 엔티티와 관계 재추출 및 지식그래프 갱신. 문서의 기존 그래프 기여는 LLM 추출이 성공한 뒤에만 되돌린다(`extract_resolve_store`의 `before_store`). 추출이 실패하면 기존 그래프가 남고, 대상 결과에 `error`가 있다. `src/claire/store/db.py::rollback_document_graph_contributions`, `src/claire/store/db.py::purge_document_cascade`, `src/claire/store/db.py::heal_graph`는 `src/claire/store/db.py::_cleanup_document_proposition_evidence` 및 `src/claire/store/db.py::_prune_invalidated_rule_inferred`로 해당 문서의 명제 근거와 무효화된 `rule_inferred` 명제를 함께 정리한다.
  * `--graph-only` (`-c graph-only`): **[code]** 저장된 `extractions` 요약, `documents.detail`/`detail_html`, `document_renditions`, `model_lineage`의 `summarize`/`render_detail` 단계를 그대로 보존한 채 엔티티·관계·임베딩·명제만 재추출한다(`src/claire/ingest/pipeline.py::extract_resolve_store(..., graph_only=True)`). `--summary`, `--detail`, `--all`, `--renditions`, `--refetch`, `--refetch-full`과 함께 지정하면 실행 전에 오류로 거부한다.
  * `--reset-graph`: **[code]** 대상 KB의 그래프 파생 데이터를 초기화한 뒤 추출 완료 문서를 오래된 순으로 전량 재구축한다(`src/claire/ingest/service.py::IngestService.regenerate_components`).
    * **Dry-run 미리보기 (`reset_scope`)**: `--apply` 없이 실행하면 `src/claire/store/db.py::inspect_graph_reset_scope`로 삭제·보존 건수(`entities`, `relations`, `embeddings`, `propositions`, `proposition_evidence`, `proposals`, `outbound_bridges_preserved`/`ingest`, `inbound_bridges`, `extractions_preserved`, `renditions_preserved`)를 계산해 출력한다.
    * **자동 SQLite 체크포인트**: `--apply` 시 초기화 전에 `src/claire/store/db.py::checkpoint_database`로 `data/backups/pre_reset_graph_kb<id>_<ts>.db`에 단일 파일 스냅샷을 먼저 만든다. `--graph-only --reset-graph`는 `src/claire/store/db.py::reset_graph_only`로 그래프 파생 테이블과 `documents.meta["resolution_log"]`만 지우고 요약·상세·정리본·퍼머링크를 남긴다. 또한 `src/claire/store/layer_bridges.py::snapshot_preserved_outbound_bridges`·`restore_preserved_outbound_bridges`로 수동·수락된 송신 브리지를 복원하고 `rebind_inbound_bridges_for_target_kb`로 수신 브리지를 새 엔티티에 다시 연결한다. 출력 `Outbound bridges` 줄은 `restored`, `unmatched`, `refused`(새 추출의 세계관 규칙이 거부해 복원하지 않은 브리지) 수를 보여 준다.
    * **Fail-closed 가드 (`C1`)**: 명시적 `--kb` 또는 `-t/--theme`가 필수이며 `--reset-graph` 실행에서는 레이블 부분 일치를 끄고 정확 일치만 허용한다(`strict_kb_match=True`). `--all-themes`, 단건/부분 필터(`target`, `--token`, `--doc-id`, `--corrupted`, `--missing`, `--tables`, `--contradictions`, `--shared-kb-sources`, `--model`, `--exclude-model`, `--since`), 또는 컴포넌트 미지정(`--graph-only`/`--graph`/`--all` 중 하나 필요)은 실행 전 종료 코드 `1`로 차단한다. `--reset-graph --apply`는 비대화형(non-TTY) 환경에서 `--yes`가 없으면 즉시 거부하고, 대화형 TTY에서도 `y/N` 확인을 요구한다. 배치 중 개별 문서가 실패해도 나머지 문서를 계속 재구축하고 최종 종료 코드 `1`을 반환한다.
  * `--all`: 요약, 상세, 그래프 전체 동시 재생성.
  * `--corrupted`: AsciiDoc/마크업 문법 잔존으로 오염된 요약을 가진 문서를 전체 DB에서 자동 탐지.
  * `--tables`, `--has-tables`: 마크다운(`|...|`), AsciiDoc(`|===`), HTML(`<table>`) 표가 포함된 문서를 전체 DB에서 자동 탐지하여 일괄 대상으로 지정.
  * `--contradictions`: **[code]** 활성 TBox 모순(`contradiction_groups` / `contradiction_group_members` 또는 `propositions.contradiction_group_id IS NOT NULL`)과 스키마 불일치의 근거 문서를 자동 스캔해 대상으로 지정한다(`src/claire/ingest/service.py::IngestService.regenerate_components(only_contradictions=True)`).
  * `--shared-kb-sources <kb>`: **[code]** 지정한 공유 KB(18자리 번호, 내부 ID, 또는 레이블)에 기여된 비동결 활성(`state IN ('visible', 'hidden')`, `updates_frozen = 0`) 항목의 개인 KB 원본 문서를 대상으로 지정한다(`shared_kb_id`). `--contradictions`와 함께 주면 공유 KB 복사본이 활성 모순이나 스키마 불일치를 뒷받침하는 원본 문서만 선택한다. 공유 KB가 아닌 KB를 주면 종료 코드 `1`로 거부한다.
  * `--model <name>`: 최신 추출 또는 `model_lineage` 기록에 지정된 모델명이 포함된 문서만 대상으로 필터링.
  * `--exclude-model <name>`: 지정된 모델명과 다른 모델로 추출되었거나 `model_lineage`가 혼재된 문서만 대상으로 필터링.
  * `--since <ts>`: 지정된 시각(ISO-8601 또는 Unix epoch 초) 이후에 추출·수집된 문서만 대상으로 필터링. A value without an offset is UTC.
  * `--all-themes`: 모든 개인 지식베이스(공유 지식베이스 제외)를 순회하며 일괄 감사 및 재생성 (`-t/--theme` 미지정 시).
  * `--refetch`: 환경변수(`CLAIRE_RAW_CHAR_BUDGET`)의 수집 길이 제한을 적용하여 원본 URL에서 최신 문서 재스크랩 후 재생성.
  * `--refetch-full`: 환경변수 길이 제한 없이 원본 URL에서 원문 전체 길이를 수집 후 재생성.
  * `--apply`: 실제 LLM 호출 및 DB 덮어쓰기 실행 (미지정 시 기본 dry-run).
  * `--force`, `-f`: 기존 컴포넌트가 이미 유효하더라도 강제 재생성/덮어쓰기.
  * `--dry-run`: 대상 문서 정보 및 계획만 출력하고 DB 변경 없음 (기본값).
  * `--effort <level>`: Gemini 사고/추론 레벨 오버라이드 (`minimal`, `low`, `medium`, `high` 중 모델이 지원하는 값). Gemini interactions API에는 토큰 budget이 없으므로 `none`과 정수 값은 호출 전에 오류이다.
  * `--format adoc`: 상세 detail 렌더링 포맷 지정.

#### `judge-worldview`
**[code]** 개인 지식 베이스에서 세계관이 미판정인 문서를 판정한다(`docs/design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md` 14절, `docs/implementation/EXTRACTION.md` 10절). 문서의 최신 추출에서 세계관이 없는 엔티티와 관계만 서버 LLM에 한 번 보내고, 판정한 내용을 새 `extractions` 행(`worldview-judge-v1`)으로 저장한 뒤 이 문서의 그래프 행(엔티티, 이 문서의 명제 근거, 명제, 관계)에 세계관을 쓴다. 본문은 바꾸지 않는다. 최신 추출이 이미 모두 판정된 문서는 LLM을 부르지 않는다. 서버가 스스로 시작하지 않는다. 제공자, 키, 사용량 기록, 비용은 재생성과 같다(`src/claire/ingest/service.py::IngestService.judge_worldviews`, `src/claire/ingest/worldview_judgement.py::judge_document`).
* **사용법**:
  ```bash
  ./cb-manuscript app judge-worldview <doc_id>                 # 문서 하나 판정
  ./cb-manuscript app judge-worldview --list --kb personal     # 미판정 문서 목록 (LLM 호출 없음)
  ./cb-manuscript app judge-worldview --all --kb personal      # 미판정 문서 전체 판정
  ```
* **옵션**:
  * `doc_id`: 판정할 문서 ID. `--kb`가 없으면 문서 ID로 지식 베이스를 찾는다.
  * `--all`: 지식 베이스의 미판정 문서를 모두 판정한다. `--kb`가 필요하다.
  * `--list`: 미판정 문서 ID만 출력하고 LLM을 부르지 않는다. `--kb`가 필요하다.
  * `--kb <ref>`: 개인 지식 베이스 (`"personal"`, 18자리 외부 KB 번호, 내부 ID, 또는 레이블). 공유 지식 베이스는 `worldview_judgement_personal_only`로 거부한다.
  * `--json`: 결과를 JSON으로 출력한다 (문서마다 `status`, `not_judged`, `unmapped`, `conflicts`, `mixed_entity_ids`, 그리고 `counts`).
* **문서 상태**: `judged`, `partly_judged`(답이 없거나 틀린 단위는 미판정으로 남고 `not_judged`에 나온다), `already_judged`, `graph_updated`(추출은 판정되었고 그래프 행만 채움), `not_extracted`, `extraction_unreadable`, `changed`(판정 중 다른 추출이 저장됨), `failed`.
* **종료 코드**: `failed` 또는 `changed` 문서가 있거나 제공자 정책이 실행을 멈추면 `1`, 그 밖에는 `0`.

#### `summary-regenerate`
`regenerate --summary`의 단축 Alias이다.
* **사용법**: `./cb-manuscript app summary-regenerate <target> [--refetch | --refetch-full] [--apply] [--effort <level>]`

#### `format-migrate`
전체 문서의 detail 상세 렌더링 포맷(Markdown ↔ AsciiDoc) 현황을 점검하고 일괄 변환한다.
* **사용법**:
  ```bash
  ./cb-manuscript app format-migrate          # 변환 현황 진단 (Dry-run)
  ./cb-manuscript app format-migrate --apply  # 미적용 문서 일괄 백필 변환
  ./cb-manuscript app format-migrate --apply -y
  ```
* **옵션**:
  * `--format adoc`: 목표 포맷 지정 (미지정 시 .env의 `CLAIRE_RENDER_FORMAT` 사용).
  * `--apply`: 미변환 문서에 대해 LLM detail 렌더링을 실행하여 일괄 적용.
  * `--dry-run`: 대상 문서 통계만 보고 (기본값).
  * `--yes`, `-y`: 확인 프롬프트 생략.
  * `--json`: 진단 통계를 JSON 포맷으로 출력.

#### `truncation-status` (단축: `truncation-scan`)
데이터베이스 내 문서들의 원문 20,000자 슬라이싱 여부 및 `raw_truncated` 메타데이터 누락 상태를 스캔하고 상세 리포트를 출력한다.
* **사용법**:
  ```bash
  ./cb-manuscript app truncation-status                   # 전체 문서 절단 진단 리포트
  ./cb-manuscript app truncation-status <target>          # 특정 문서 단건 진단
  ./cb-manuscript app truncation-status --json            # JSON 포맷 출력
  ```
* **판정 기준**:
  * `content_hash` 불일치: 수집 당시 원문 전체로 계산된 해시 $\neq$ DB에 적재된 `raw_text` 해시.
  * 20,000자 상한 도달: 표(Table)를 제외한 산문(Prose) 글자 수가 정확히 20,000자에 도달.

#### `truncation-backfill` (단축: `backfill-truncation`)
과거에 슬라이싱되었으나 메타데이터가 누락된 문서의 `documents.meta`에 `raw_truncated: true`, `raw_chars: <len>`를 소급 기록한다.
* **사용법**:
  ```bash
  ./cb-manuscript app truncation-backfill                 # Dry-run 진단 (기본)
  ./cb-manuscript app truncation-backfill --apply         # 실제 DB 메타데이터 소급 갱신
  ./cb-manuscript app truncation-backfill --apply --mark-refresh # 소급 갱신 + 원본 재수집(refresh) 큐 등록
  ./cb-manuscript app truncation-backfill <target> --apply # 특정 문서 단건 소급
  ```
* **옵션**:
  * `--apply`: 실제 DB `documents.meta` 갱신을 적용 (미지정 시 기본 dry-run).
  * `--mark-refresh`: 검출한 절단 문서를 원문 온전 재수집을 위해 `refresh_queue`에 자동 등록.
  * `--force`: 이미 `raw_truncated` 플래그가 있는 문서까지 포함하여 전체 재평가 및 갱신.
  * `--yes`, `-y`: 대화형 확인 프롬프트 생략.
  * `--json`: 결과를 JSON 포맷으로 출력.

#### `backfill-detail`
가독 상세(`detail`)가 누락된 문서 또는 표(`--tables`)가 포함된 문서를 선별하여 상세를 일괄 생성/재생성한다 (지식그래프 불변, 비파괴).
* **사용법**:
  ```bash
  ./cb-manuscript app backfill-detail                     # detail 누락 문서만 생성
  ./cb-manuscript app backfill-detail --force             # 전체 문서 detail 강제 재생성
  ./cb-manuscript app backfill-detail --tables            # 표 포함 문서만 선별하여 detail 재생성
  ```
* **옵션**:
  * `--tables`, `--has-tables`: 원문/상세에 표(Markdown, AsciiDoc, HTML)가 포함된 문서만 선별하여 재생성.
  * `--force`, `-f`: 기존에 detail이 있더라도 강제로 재생성.
  * `--format adoc`: 생성할 상세 포맷 지정.
  * `--limit <N>`: 처리할 최대 문서 개수.

#### `recompile-html`
저장된 상세(`detail`) 본문으로부터 최신 AOT HTML 렌더러를 통해 `detail_html`을 사전 컴파일하여 데이터베이스를 갱신한다 (LLM API 호출 없음).
다중 지식 베이스 모드가 항상 활성화되어(`CLAIRE_MULTI_THEME` 퇴역) 기본적으로 등록된 모든 활성 지식 베이스를 순회하며 컴파일한다. 특정 테마나 단건 문서를 지정하여 컴파일할 수도 있다.
* **사용법**:
  ```bash
  ./cb-manuscript app recompile-html                      # 모든 테마 DB의 문서 detail_html 일괄 재컴파일
  ./cb-manuscript app recompile-html -t 2                 # 특정 테마(Theme 2) DB만 재컴파일
  ./cb-manuscript app recompile-html <target>             # 특정 문서(ID, URL, 공유 URL) 단건 재컴파일
  ```
* **옵션**:
  * `target`: 문서 ID, 웹 URL, 또는 공유 URL (`https://.../p?s=token`). 지정 시 해당 문서가 속한 테마를 자동 감지하여 단건 갱신.
  * `-t, --theme <theme>`: 작업 대상 테마 ID, 일련번호, 또는 레이블 지정.
  * `--all`: 모든 활성 테마에 걸쳐 전체 문서 재컴파일.

#### `reextract`
저장된 `raw_text`로부터 전체(또는 표 포함) 문서의 지식그래프(엔티티, 관계, 요약, 상세)를 백지 상태에서 재추출·재구축한다.
* **사용법**:
  ```bash
  ./cb-manuscript app --advanced reextract                # 전체 그래프 초기화 및 재추출
  ./cb-manuscript app --advanced reextract --tables       # 표 포함 문서만 선별 재추출
  ./cb-manuscript app --advanced reextract --no-rebuild   # 그래프를 비우지 않고 누적 병합
  ```
* **옵션**:
  * `--tables`, `--has-tables`: 표가 포함된 문서만 선별하여 재추출.
  * `--no-rebuild`: 그래프 초기화(reset_graph) 없이 기존 그래프에 누적 추출. (`reset_graph` 및 `purge_document_cascade`는 `propositions`·`proposition_evidence`와 무효화된 `rule_inferred` 명제도 함께 정리한다.)

#### `re-embed`
저장된 지식그래프 엔티티의 벡터 임베딩을 서버의 고정 임베딩 모델(`gemini-embedding-001`, `3072d`)과 온톨로지 구조화 프레임(`format_entity_frame`)으로 재계산하거나, EOS 마이그레이션을 위한 그림자 백필(`--target-space`, `--mode batch`), 임계값 교정(`--calibrate`), 무중단 원자 전환(`--cutover`)을 실행한다. (`reembed` 별칭 지원, [EXTRACTION.md](EXTRACTION.md) §6 및 [PROVIDERS.md](PROVIDERS.md) §4.2 참조) `--target-space`와 `--cutover`는 후속 모델 변경 검토([`EMBEDDING_MODEL_CHANGE_DESIGN.md`](../design/EMBEDDING_MODEL_CHANGE_DESIGN.md) §7)의 도구이며 운영 절차가 아니다.
* **사용법**:
  ```bash
  ./cb-manuscript app re-embed --dry-run          # 대상 노드 수와 계획만 출력 (DB 변경 없음)
  ./cb-manuscript app re-embed                    # 고정 모델로 전량 재임베딩 (replace_theme_embeddings)
  ./cb-manuscript app re-embed --target-space google:gemini-embedding-2:3072:v2_prompt --mode batch  # Gemini Batch API 그림자 백필
  ./cb-manuscript app re-embed --calibrate        # 4계층 임계값(0.93/0.72/0.70/0.55) 분포 검증
  ./cb-manuscript app re-embed --cutover          # target_space_id를 active_space_id로 원자 전환
  ```
* **옵션**:
  * `--dry-run`: 대상 노드 수와 계획만 출력하고 DB 변경 없음.
  * `--limit <N>`: 재계산할 최대 엔티티 수 제한.
  * `--target-space <space_id|model>`: 기존 `active_space_id`를 유지한 채 그림자 백필할 대상 공간 또는 모델.
  * `--mode {sync,batch}`: 실행 모드(`sync`: 단건 순차 호출, `batch`: Gemini Batch API 비동기 일괄 처리).
  * `--calibrate`: 활성/목표 공간의 코사인 유사도 분포와 4계층 티어 통계 출력.
  * `--cutover` / `--no-cutover`: 목표 공간을 `active_space_id`로 원자 승격하거나 전환을 보류.

#### `link-relations`
기존에 축적된 지식베이스 전체 엔티티의 벡터 임베딩을 분석하여, 아직 연결되지 않은 엔티티 쌍 중 유사도 `[min_score, 0.93)` 대역에 위치한 후보군을 발굴하고 LLM 관계 판정기(`judge_relationship`)를 통해 전역 횡단 엣지(Edge)를 일괄 수립한다. `src/claire/cli.py::cmd_link_relations`는 쌍마다 두 엔티티의 유효 세계관(`src/claire/collaboration/worldview.py::effective_unit_worldview`)으로 `src/claire/ingest/extraction_store.py::judge_pair_worldview`가 정한 `worldview`를 `judge_relationship`에 전달한다. ([EXTRACTION.md](EXTRACTION.md) §6 참조)
* **사용법**:
  ```bash
  ./cb-manuscript app link-relations --dry-run             # 횡단 관계 판정 시뮬레이션 (DB 변경 없음)
  ./cb-manuscript app link-relations                       # 실제 지식 그래프 엣지 일괄 수립
  ./cb-manuscript app link-relations --limit 20 --min-score 0.75
  ```
* **옵션**:
  * `--dry-run`: 실제 DB에 엣지를 저장하지 않고 판정 결과만 출력.
  * `--limit <N>`: 평가할 최대 후보 쌍 수 제한 (기본값: 50).
  * `--min-score <F>`: 후보군으로 고려할 최소 코사인 유사도 하한 (기본값: `CLAIRE_SIM_TIER_RELATIONAL` 0.70).
  * `--theme <name>`: 특정 테마의 격리된 데이터베이스를 대상으로 실행.

#### `video-reprocess` (단축: `reprocess-video`)
기존에 자막 없이 적재되었거나 전사가 누락된 비디오 문서를 다시 수집한다. 발행자가 선호 언어 CC를 제공하면 해당 자막을 내려받아 보존하고, 유효한 CC가 없을 때만 오디오와 STT 경로를 실행한다. VMware Explore 상세 페이지가 Presentation PDF를 제공하면 검증된 원본 PDF와 추출 텍스트를 같은 영상 문서에 함께 갱신한다. STT 처리 실패 시 사흘(3일)간 로컬 캐시(`data/cache/video/`)에 보존된 미디어를 재다운로드 없이 재사용한다.[^video-caption-implementation][^video-presentation-implementation]
* **사용법**:
  ```bash
  ./cb-manuscript app video-reprocess --doc-id <doc_id>          # Dry-run 진단 (기본)
  ./cb-manuscript app video-reprocess --doc-id <doc_id> --apply  # 실제 자막 재수집 및 지식 갱신
  ./cb-manuscript app video-reprocess <target_url> --apply       # URL 기반 자막 수집 및 적재
  ./cb-manuscript app video-reprocess <target> --apply --effort high --format adoc # 옵션 지정
  ```
* **옵션**:
  * `target`: 대상 비디오 URL 또는 문서 ID / 공유 URL.
  * `--doc-id <ID>`: 특정 문서 ID (예: `doc_b19da8da2980`).
  * `--apply`: 실제 CC/미디어 재다운로드, 필요한 경우의 STT, 지식베이스 갱신을 실행 (미지정 시 기본 dry-run).
  * `--force`, `-f`: 기존 전사문이 있더라도 강제 덮어쓰기.
  * `--effort {low,medium,high}`: LLM 요약/상세 생성 추론 레벨 오버라이드.
  * `--format adoc`: 가독 상세(detail) 렌더링 포맷.
  * `--json`: 결과를 JSON 포맷으로 출력.
* **동작 특징**:
  * **CC 우선**: 선호 언어, 언어 태그 정확도, 수동/자동 구분, 전송 형식을 기준으로 후보를 정렬한다. 유효한 WebVTT를 확보하면 오디오 다운로드와 STT를 생략한다.[^video-caption-implementation]
  * **실패의 복구 가능성**: 광고된 선호 언어 CC의 다운로드가 모두 실패하면 STT로 숨기지 않고 오류로 반환한다. 자막 URL의 서명·쿼리 토큰은 문서 메타데이터와 오류 문자열에 저장하지 않는다.[^video-caption-implementation]
  * **Presentation 번들 원자성**: VMware Explore가 명시한 Presentation PDF는 허용 호스트·공개 IP·리다이렉트·크기·MIME·PDF 매직을 검증하고 기존 PDF 파서로 추출한다. 광고된 PDF의 다운로드·추출·원본 저장이 실패하면 CC/STT만 성공한 것으로 적재하지 않는다.[^video-presentation-implementation]
  * **원본 및 버전 보존**: PDF 원본은 `data/raw/attachments/<document_id>/presentation/<sha256>.pdf`에 저장하며, 새 버전은 기존 파일을 삭제하지 않고 `presentation_history`와 함께 추가한다.[^video-presentation-implementation]
  * **3일 미디어 캐시 재사용**: 유효한 CC가 없고 이전 STT 수집이 실패했을 때 `data/cache/video/`에 저장된 오디오 미디어가 있으면 외부 미디어 다운로드를 생략하고 STT를 진행한다.
  * **실시간 단계별 진행률 스트리밍**: `[원문 전체 재수집]`, 필요한 경우의 `[오디오 다운로드/변환]`, `[STT 청크 전사]`, `[LLM 요약 및 지식 그래프 추출]` 단계가 터미널에 출력된다.
  * **전사 무결성 검증**: CC 획득 또는 STT가 실패하거나 `has_transcript`가 `False`인 경우 오류 원인을 `stderr`에 출력하고 종료 코드 `1`을 반환한다.

#### `recover-run`
수신 및 비동기 인박스(`raw_inbox`)에서 처리 도중 에러가 발생한 항목(`status='error'`) 중, 재시도 대기 시간(지수 백오프, `next_retry_at`)이 도래한 항목을 1회 재처리한다.
시스템 진단(`health`)에서 누적된 실패로 인해 `degraded: true` 상태가 되었을 때 이를 정상 상태로 복구하는 주 표준 명령이다.
* **사용법**:
  ```bash
  ./cb-manuscript app recover-run              # 도래한 에러 항목 전체 1회 순차 복구
  ./cb-manuscript app recover-run --limit 10   # 최대 10건만 선별 복구
  ./cb-manuscript app recover-run --max-attempts 5 # 최대 시도 횟수 지정 (기본 5회)
  ```
* **옵션**:
  * `--limit <N>`: 1회 실행에서 처리할 최대 도래 항목 수 (0 = 도래분 전량, 기본값: 0).
  * `--max-attempts <N>`: 최대 재시도 허용 상한 (기본값: 5). 이 상한에 도달한 항목은 `status='failed'`(영구 실패)로 전환되며 텔레그램 관리자 알림이 발송된다.
  * `--base-delay <sec>`: 지수 백오프 기본 지연 시간 초 (기본값: 300초).
* **동작 특징**:
  * 재시도 도래 항목이 0건이면 `재적재 대상(도래분) 없음.`을 출력하고 즉시 정상 종료(Exit 0)한다.
  * 복구 대상이 있을 경우 배치 진행률 추적기가 활성화되어 각 항목의 처리 상태와 남은 시간을 실시간 스트리밍한다.
  * 영구 실패(`status='failed'`)로 고정된 항목은 `recover-run`의 자동 대상에서 제외되므로, 영구 실패 항목까지 강제 재시도하려면 `replay-failed --include-failed`를 사용한다.

#### `replay-failed`
`raw_inbox`에서 `status='error'`(또는 옵션 지정 시 `failed`) 상태인 인박스 항목을 지수 백오프 대기 시간과 무관하게 즉시 수동으로 강제 재적재한다.
* **사용법**:
  ```bash
  ./cb-manuscript app replay-failed                      # error 상태 항목 전량 즉시 재적재
  ./cb-manuscript app replay-failed --limit 5            # 최대 5건 즉시 재적재
  ./cb-manuscript app replay-failed --include-failed     # 영구 실패(failed) 상태 항목까지 포함하여 강제 재적재
  ```
* **옵션**:
  * `--limit <N>`: 재적재할 최대 항목 수 (기본값: 0 = 전체).
  * `--include-failed`: 시도 횟수 초과로 영구 실패(`status='failed'`) 처리된 항목까지 포함하여 강제 재적재.
* **`recover-run`과의 차이점 및 주의사항**:
  * `recover-run`: 백오프 스케줄(`next_retry_at`)을 준수하여 API Rate Limit을 방어하며 점진적으로 자동 복구.
  * `replay-failed`: 스케줄을 무시하고 즉시 강제 실행(수동 긴급 복구).
  * **중요**: `repair`라는 명령어는 존재하지 않습니다. 인박스 실패 복구 시에는 반드시 `recover-run` 또는 `replay-failed`를 사용해야 하며, 지식그래프 끊긴 참조 정리에는 `doctor --heal`을 사용합니다.

#### 작업 진행률 및 중단 보고
다음의 **1회 실행 배치 명령**은 진행률 추적기를 사용한다: `regenerate --apply`, `reextract`, `backfill-detail`, `backfill-summary`, `format-migrate --apply`, `recover-run`, `refresh-run`, `expand-run`.[^progress-implementation]

* **정상 진행 출력**: 시작 시 전체 대상 수를 표시하고, 각 항목마다 `[현재/전체]`, 백분율, 대상 ID와 제목을 출력한다. 두 번째 항목부터는 완료 항목의 평균 시간으로 잔여 시간을 추정한다. 가능한 파이프라인에서는 구조화 추출, detail 렌더링, 엔티티 해소·동일체 판정, 관계 적재의 현재 단계를 함께 출력한다.[^progress-implementation]
* **`Ctrl+C` 처리**: 현재 문서·제목·URL·단계, 완료/잔여 수, 경과 시간과 재개 명령을 포함한 중단 보고서를 출력하고 해당 CLI 명령은 종료 코드 `130`을 반환한다. 보고서의 데이터 보존 문구는 이미 완료된 항목을 대상으로 한다.[^progress-implementation]
* **오류 경계**: 배치 본문에서 발생한 일반 예외도 중단 보고서를 먼저 출력하지만 예외 자체는 다시 전파된다. 따라서 오류를 종료 코드로 변환하거나 후속 처리를 재시도하지 않는다.[^progress-implementation]
* **적용 제외**: `replay-failed`와 `recover-loop`·`refresh-loop`·`expand-loop`에는 이 항목별 추적기가 연결되어 있지 않다. 이 경로들은 기존의 결과 요약 또는 주기 로그만 출력한다.[^progress-implementation]

---

### 3.5 자동 확장 (Expand)

* `claire expand-run [--limit N]`: 자동 확장 큐(`expand_queue`)에 대기 중인 문서의 링크를 선별하여 확장 게이트를 통과한 링크를 1회 적재.
* `claire expand-shadow list [-t THEME] [--limit N] [--pending] [--json]`: 동일 주제 출처 병합의 섀도 기록(`same_subject_shadow`)을 부모·자식 제목과 함께 최신순으로 보여 준다. `--pending`은 사람 판정이 없는 기록만 보인다.
* `claire pair-review list [-t THEME] [--limit N] [--json]`: 엔티티 쌍 검토 대기열(`pair_review_items`)의 항목을 최신순으로 보여 준다: 두 엔티티 이름, 대기열 이유, 파이프라인 결과, Jev 점수, 사전 라벨, 판정 수, 합의. 읽기 전용이다.
* `claire pair-review report [-t THEME] [--json]`: 정기 평가 보고서. Jev(모델 버전별, 임계값 0.5·0.7·0.9), LLM 판정, 사전 라벨을 사람 판정의 합의와 비교한다. 관문 결과를 보일 뿐 역할을 바꾸지 않는다. 별칭 교정의 중복 판정 항목(사유 `alias_collision`)은 Jev 수치에 넣지 않고 한 줄로 따로 보인다. 판정은 사람이 API로 단다([GRAPH_BUNDLE_REVIEW.md](GRAPH_BUNDLE_REVIEW.md) §5.5).
* `claire expand-shadow report [-t THEME] [--json]`: 모델 판정과 사람 판정(서버 관리자가 WebUI `/admin/limits`에서 단다. CLI에는 판정 명령이 없다)을 비교해 TP·FP·FN·TN, 정밀도, 재현율, 정확도를 보인다. 분모가 0인 값은 null("no data")이다 ([EXPANSION.md](EXPANSION.md) §3.1).
* `claire expand-loop [--interval N] [--batch N]`: 모든 활성 테마의 링크 확장을 전역 batch 한도 안에서 순환 처리하는 데몬 루프. 확장 알림은 적재 결과와 링크를 테마별로 묶는다. 세 상주 루프는 매 cycle 레지스트리를 다시 읽어 신규·삭제 테마를 반영하고, 한 테마의 오류를 다른 테마 처리와 격리한다.[^multi-theme-operations]

---

### 3.6 문서 병합 및 정규화 (Document Merge & Canon)

* `claire doc-merge` (`src/claire/cli.py::cmd_doc_merge`, host: `./cb-manuscript app doc-merge ...`): Read-only inspection and LLM sweep commands for Document Merge and Split ([`DOCUMENT_MERGE_AND_SPLIT_DESIGN.md`](../design/DOCUMENT_MERGE_AND_SPLIT_DESIGN.md) Section 10.5). Verdicts and splits are person-only in the WebUI (`access="owner"`, cookie session); no CLI subcommand gives a verdict or splits a merge. All subcommands follow the `--json` (`AgentOutput`, `PRINCIPLES.md` C3) and `--yes`/`-y` contracts:
  * `claire doc-merge candidates [-t <theme>] [--status {open|judged|closed|all}] [--detect] [--limit <N>] [--yes] [--json]`: List deterministic merge candidates for one knowledge base (`-t`) or all knowledge bases (`--status` default `open`, `--limit` default `50`, `0` = all). Pass `--detect` to run deterministic candidate detection (`src/claire/extract/document_merge.py::detect_candidates_for_kb`) before listing.
  * `claire doc-merge sweep [-t <theme> | --all] [--dry-run] [--limit <N>] [--yes] [--json]`: Evaluate open merge candidates with the server LLM provider (`src/claire/extract/document_merge_sweep.py::run_sweep`, trigger `cli`). `--dry-run` counts open candidates and estimated model calls without calling the provider or modifying the database. `--limit` caps model calls (`>= 1`).
  * `claire doc-merge proposals [-t <theme>] [--status {open|applied|rejected|invalid|expired}] [--kind {duplicate|compilation|split}] [--limit <N>] [--yes] [--json]`: List merge and split proposals (`--limit` default `50`, `0` = all).
  * `claire doc-merge merges [-t <theme>] [--state {open|split}] [--limit <N>] [--yes] [--json]`: List open or split document merges (`--limit` default `50`, `0` = all).
* `claire recanonicalize [--apply] [--dry-run]`: URL 정규화 규칙(ArXiv 버전 번호 통일 등)을 기존 문서에 재계산하여 일괄 갱신 (기본: dry-run, 실행: `--apply`).

---

### 3.7 감시 및 문서 관리 (Watch & Doc)

* `claire watch [--list | <target> --on/--off --interval-days N]`: 주기적 재수집 대상 문서 목록 조회 및 주기 설정. `target`으로 문서 ID, 일반 URL, 공유 URL(`/p?s=token`)을 스마트 인식.
* `claire doc <target> [--pin | --unpin] [--hide | --unhide] [--seen | --unseen] [--json]`: 문서의 주요 상태 플래그(상단 고정, 공개 목록 숨김, 읽음 처리)를 수동 토글/갱신. 출력(`--json`의 `statement_counts`)은 근거 행의 판정별 명제 수(`real`, `fictional`, `unjudged`)를 보여 준다.
* `claire doc-title <target> "<new_title>"`: 특정 문서의 제목을 수동 수정하고 MinHash 서명 재계산. `target`으로 문서 ID, 일반 URL, 공유 URL 지원.
* `claire share <target> [--json]`: 특정 문서의 링크 공개를 켜고 고유 주소(`/silvercord/token`)와 주소 토큰을 출력. 문서의 주소 토큰은 하나이며 다시 실행해도 같다([`PERMALINKS.md`](PERMALINKS.md)).
* `claire auth`: (`RC0`에서 퇴역) CLI 매직 로그인 링크·세션 발급 명령은 제거되었다.
* `claire setup-link [--json]` (`src/claire/cli.py::cmd_setup_link`, host: `./cb-manuscript app setup-link`): Makes the one-time setup link of the first administrator, `https://<CLAIRE_FQDN>/setup/link?token=<token>`, and prints `setup_link=` and `expires_at=` (UTC). The link opens `/setup` one time and is valid for one hour; a new link stops the link before it. The token has 256 random bits and the server keeps only its SHA-256 digest (`data/auth/setup_link.json`, mode 0600), thus the command cannot show a link again. When the administrator setup is complete, the command makes no link and says so (exit code 0; `--json` gives `setup_required: false`). Each new link writes an `admin_audit` record (`cli.setup_link`). Details: [ACCOUNTS.md](ACCOUNTS.md) §5.1.
* `claire reset-password --username <name> [--generate | --password-stdin] [--keep-sessions] [--json]` (`src/claire/cli.py::cmd_reset_password`, host: `./cb-manuscript app reset-password ...`): Sets a new local `scrypt` password for an active or recoverable account (checking `validate_new_password`), revokes active `auth_sessions` and `oauth_tokens` unless `--keep-sessions` is passed, and writes an `admin_audit` record (`cli.reset_password`). With `--generate`, generates and prints a 24-character policy-compliant random password once.
* `claire idp-migrate-issuer {--list-orphans | --from-issuer <URL> --to-entry <ID> [--dry-run | --apply]} [--json]` (`src/claire/cli.py::cmd_idp_migrate_issuer`, host read-only: `./cb-manuscript app idp-migrate-issuer --list-orphans` or `./cb-manuscript app idp-migrate-issuer --from-issuer <OLD> --to-entry <ID> --dry-run`; host apply: `./cb-manuscript app --advanced idp-migrate-issuer --from-issuer <OLD> --to-entry <ID> --apply`): Lists orphaned IdP issuer URLs in `auth.db` and configured OIDC entries from `idp_providers.json`, or migrates linked account identities from an old issuer URL to a configured OIDC entry when the IdP keeps the same user `sub` values. Default mode is `--dry-run`. On `--apply`, aborts atomically on subject conflicts (`issuer_migration_conflict`), deletes stale active `idp_account_grants` (while updating `suspended_by_idp_at IS NOT NULL` grants to the new issuer), deletes matching `auth_sessions` and `idp_sessions` so users sign in again, and writes an `admin_audit` record (`idp.issuer_migrate` with `via: "cli"`). Details: [ACCOUNTS.md](ACCOUNTS.md) §10.
* `claire token`: (`ER7`·`BO1`에서 퇴역) 파일 기반 수동 토큰 CLI(`claire token [list|create|revoke]`, `data/auth/api_tokens.json`, `CLAIRE_MANUAL_TOKENS_RETIRED`)는 제거되었다. 신규 클라이언트는 웹 콘솔 `/account/mcp`의 OAuth 2.1 인가를 사용한다.
* `claire serve-api`: Starlette + Uvicorn 기반 웹 인터페이스 및 REST API 서비스 실행.
* `claire bot`: Telegram Long-polling 봇 서비스 실행.

---

### 3.8 데이터 수명주기 및 오염 소각 (Lifecycle & Purge)

* `claire purge <target> [-t <theme>] [--doc-id <ID>] [--token <token>] [--url <URL>] [--canonical-url <URL>] [--pattern <str>] [--reason <str>] [--no-tombstone] [--untombstone] [--apply] [--dry-run] [--yes] [--json]`:
  * **스마트 타깃 자동 판별**: `target` 하나로 문서 ID(SHA256/UUID), 공유 링크(`/p?s=token`), 일반 원본 URL, 정규화된 canonical URL, 프로토콜 누락 도메인(`domain.com/...`), 제목 키워드를 4단계 우선순위로 자동 판별.
  * **수명주기 게이트**: `CLAIRE_DATA_LIFECYCLE=purgeable`이거나 `CLAIRE_ALLOW_PURGE`가 참이면 허용한다. 둘 다 아닐 때만 차단한다(종료 코드 1, HTTP 403).
  * **원자적 소각**: 툼스톤(`purged_tombstones`) 등록 ➔ DB 테이블 연쇄 Hard Delete ➔ 로컬 파일시스템 아티팩트(`raw/artifacts`, `raw/attachments`, `images`) Unlink ➔ `heal_graph` 수복(출처 소멸 고아 엔티티·관계 연쇄 소각) ➔ `VACUUM` 압축을 일괄 수행. 발행된 연합 객체도 같은 트랜잭션에서 회수(툼스톤과 Delete 작업)하고, 소각 전 문서의 그래프 기여를 되돌린다.[^video-presentation-implementation] 현재 동작: [DATA_LIFECYCLE.md](DATA_LIFECYCLE.md) §2–§3.
  * **툼스톤 등록 제어 (`--no-tombstone`)**: 기본값은 소각 시 `purged_tombstones`에 지문을 등록하여 동일 URL/해시의 영구 재유입을 차단한다. 테스트 목적 또는 포맷/옵션을 변경하여 즉시 재수집(re-ingest)하려는 경우 `--no-tombstone` 옵션을 지정하면 툼스톤 등록을 건너뛰어 향후 재수집이 가능하다.
  * **툼스톤 해제 (`--untombstone`)**: 등록된 툼스톤 지문을 해제(삭제)하여 차단된 문서의 재수집 및 재적재를 복원 (`claire untombstone <target>`과 동일).
  * **공유 링크 소각 경고**: 공유 링크로 식별된 경우 단순 링크 무효화가 아닌 원본 문서 전체 파괴임을 Dry-Run에 명시적 경고.
  * 기본 실행은 Dry-Run으로 영향 범위를 사전 출력하며, `--apply` 지정 시 실제 소각 실행 (대화형 `[y/N]` 확인 또는 `--yes`/`-y`로 무인 실행).
* `claire untombstone <target> [-t <theme>] [--doc-id <ID>] [--url <URL>] [--canonical-url <URL>] [--pattern <str>] [--json]`:
  * **툼스톤 해제 및 인박스 복원**: 소각 시 등록된 툼스톤 지문을 원자적으로 삭제하고, 차단되어 `raw_inbox`에서 `error` 상태로 멈춘 수집 큐 항목을 즉시 `pending` 상태로 복원하여 자동/수동 재적재(`replay-failed`)를 가능하게 복원.
* `claire audit [<target>] [--pattern <str>] [--check] [--heal] [-t <theme>] [--json]`:
  * 관계 sources, 이미지 파일, 툼스톤 위반(id·canonical URL·content hash가 일치하는 문서) 수도 보고한다.
  * 특정 키워드, URL, ID, 또는 툼스톤 대상이 DB(문서/인박스/추출/스냅샷), 로컬 디스크 파일, 엔티티 sources에 1건이라도 남아있는지 전수 검사하고 Freelist 미회수 용량을 보고.

---

### 3.9 관측성 및 문제 해결 (Observability, Telemetry & Support Bundle)

* `claire telemetry [--limit N] [--failed] [--doc <ID>] [--provider <name>] [--stats] [--prune <days>] [--json]`:
  * **물리적 스토리지 격리**: 정본 지식 DB(`claire.db`)와의 쓰기 락 충돌을 100% 방지하기 위해 완전히 독립된 `data/telemetry.db`(WAL 모드)를 사용.[^telemetry-implementation] `AE8` 이후 `provider_telemetry`의 활성 기록기는 없으며 기존 기록 조회와 `--prune` 정리(`provider_telemetry` 및 `mcp_telemetry` 동시 정리, [`TELEMETRY.md`](TELEMETRY.md) §2)를 유지한다.
  * **Google 정책/가이드라인 차단 진단**: `RECITATION`, `SAFETY`, `RATE_LIMIT_429`, `QUOTA_EXCEEDED`, `MAX_TOKENS`, `INVALID_SCHEMA`, `TIMEOUT`, `ENV_MISSING` 코드를 정밀 자동 분류.
  * **요약 품질 판정**: `REAL_LLM`(정상), `RAW_SLICE_200`(200자 방어 슬라이싱 폴백), `MOCK_PREFIX`(`[mock]` 접두어), `EMPTY` 감지.
  * **옵션**:
    * `--limit N`: 조회 레코드 수 (기본값: 30).
    * `--failed`: 실패, 차단, 또는 저품질 폴백된 호출만 필터링.
    * `--doc <ID>`: 특정 문서 ID의 호출 이력만 필터링.
    * `--provider <name>`: 특정 프로바이더명으로 필터링.
    * `--stats`: 총 호출 수, 성공률, p50/p95 레이턴시, 차단 사유별 통계 요약 출력.
    * `--prune <DAYS>`: 지정 일수(예: 14일, 30일)를 초과한 구 텔레메트리 레코드 즉시 정리.
    * `--json`: 기계 판독용 JSON 포맷 출력.

* `claire support-bundle [--days N] [--target <target>] [--list] [--purge] [--json]`:
  * **RCA 전용 zstd 압축 아카이브**: 시스템 진단, 마스킹된 설정, 저장소 경로·mount·파일 identity, 테마별 read-only health, 텔레메트리, 인박스 실패 내역, 활성 공유 링크 인덱스, 프로바이더 로그를 format v3 `.tar.zst`로 패키징.[^telemetry-implementation]
  * **요청 기반 strict 타깃 역추적**: `target`으로 공유 링크(`/p?s=token`), 공유 토큰, URL, 문서 ID를 입력받는다. 복수 후보는 첫 문서로 임의 선택하지 않고 `ambiguous`, 미관측 대상은 `not_observed`, 문서 생성 전 실패 URL은 `failed_inbox`로 기록한다.
  * **인박스 이력**: `tracked_document/`에 URL·문서에 연결된 전체 `raw_inbox` 행을 포함한다. 관측성 데이터는 정본 `claire.db`에 신규 테이블을 추가하지 않는다.[^telemetry-implementation]
  * **빌드 식별**: `manifest.json`과 `diagnostics/build.json`에 이미지 빌드 시 주입된 Git commit, 패키지 버전, DB 스키마 버전과 `schema_lineage` 및 이미지 태그를 기록한다.
  * **다운로드 내구성**: `telemetry.db`의 레코드와 원문 토큰을 포함하지 않는 권한 `0600` SHA-256 sidecar를 함께 기록한다. DB 레코드가 유실되거나 읽기 실패해도 사용자가 가진 토큰과 sidecar가 일치하면 유효기간 안의 파일을 제공한다. 생성 직후 같은 조회·경로 검증에 실패하면 URL을 반환하지 않는다.
  * **6시간 자동 파기**: 번들 생성 시 6시간 유효한 보안 다운로드 토큰(`GET /support/bundle/{token}`)을 발급하며, 생성 6시간 경과 시 디스크 및 DB에서 자동 파기 (`410 Gone`).
  * **옵션**:
    * `--days N`: 수집 대상 기간 (기본값: 1일). 텔레메트리 보관 기한(30일, 코드 상수)을 초과할 수 없음.
    * `--target <target>`: 추적 대상 공유 링크, 토큰, URL 또는 문서 ID 지정. 문서가 없어도 일치하는 실패 인박스나 `not_observed` 진단 상태를 포함한 번들을 생성한다.
    * `--list`: 현재 유효한(미만료) Support Bundle 목록 및 토큰 조회.
    * `--purge`: 6시간을 초과한 만료 번들 즉시 수동 파기.
    * `--json`: 번들 메타데이터를 JSON 포맷으로 출력.

* `claire request-latency [--days N] [--budget-ms <ms>] [--json]`:
  * **Summary of response times**: Reads the API log files of the log directory (`<CLAIRE_LOG_DIR>/claire/api.log` and the dated files `api.log.<YYYY-MM-DD>` of the period; a `.gz` file is not read) and prints a summary of the HTTP response times (access lines of the logger `claire.api.access`) and of the browser interaction times (lines of the logger `claire.web.interaction`). The summary groups the requests by method and route label, which has no user name, number, or token (`src/claire/cli.py::cmd_request_latency`, `src/claire/ops/request_latency.py`, [`TELEMETRY.md`](TELEMETRY.md) §3.9).
  * **Text output**: the totals (requests, bursts, interactions), the routes with requests over the budget (when no request is over the budget: the 15 routes with the highest p95), the routes that occur more than one time in one burst of requests, and the controls with interactions over the budget.
  * **Limits**: the time of a request covers the API process only (not the edge, the network, or the browser), and the command reads only the log files that still exist.
  * **Exit codes**: `0` with a summary. `2` when `CLAIRE_LOG_DIR` is not set (the server writes no log file) or an option value is not valid. `1` when the log directory has no API log file.
  * **Options**:
    * `--days N`: the days of log lines to read (default: 1, minimum: 1).
    * `--budget-ms <ms>`: the budget in milliseconds; a time above it is over budget (default: 250).
    * `--json`: the full summary in JSON format (the content of the Support Bundle member `diagnostics/request_latency.json`).

* `claire security-audit [--hours N] [--fail-on-alert] [--notify] [--json]`:
  * **Read-only security posture and anomaly check**: Inspects runtime settings (`CLAIRE_TRUSTED_PROXIES`, `CLAIRE_ALLOW_PRIVATE_NETWORKS`), key file permissions under `data/auth/`, read-only `claire.db` state (plugin `auto_enable_new`, expired OAuth transient rows, active `write` grants), read-only `auth.db` state (stale `oidc_states`, active `login_throttle`), and dated API access logs (`<CLAIRE_LOG_DIR>/claire/api.log*`) for automated probing bursts (`src/claire/cli.py::cmd_security_audit`, `src/claire/ops/security_audit.py::run_security_audit`).
  * **No database writes**: Does not create tables in `claire.db` or modify records.
  * **Exit codes**: `0` for `ok`/`warn` (and `alert` unless `--fail-on-alert` is set); `1` when `--fail-on-alert` is set and `status` is `alert`; `2` when an option value is invalid.
  * **Options**:
    * `--hours N`: hours of API access logs to scan (default: 24, minimum: 1).
    * `--fail-on-alert`: exit with status `1` when `status` is `alert`.
    * `--notify`: send a Telegram alert through `src/claire/ops/notify.py::notify_owner` when `status` is `warn` or `alert`.
    * `--json`: output the full report in JSON format.

* `Telegram 봇: /support bundle [<일수>] [<대상>]`, `/support bundle list`, `/support bundle purge`:
  * **원격 진단 번들 발급**: 텔레그램 채팅창에서 `/support bundle` 명령으로 즉시 최근 1일(또는 지정 일수, 대상 문서)의 zstd 진단 번들을 생성하고 6시간 다운로드 링크를 회신받음. 관리자 봇은 `data/run/bot.sock` 유닉스 소켓이 열려 있으면 HMAC 서명(`data/auth/bot_service.key`)으로 내부 API(`POST /internal/bot/v1/support/bundle`)에 위임하고, 없으면 같은 프로세스에서 만든다. 멤버 봇은 계정 범위 번들을 만든다([TELEMETRY.md](TELEMETRY.md)).[^telemetry-implementation]
  * **인라인 원터치 액션 (`sb:{doc_id}`)**: 보관 문서의 공유 링크(`/p?s=token`) 또는 문서 ID를 봇에 전송하면 나타나는 스마트 액션 메뉴에 `[📦 Support Bundle 생성]` 버튼이 제공되어 원클릭으로 특정 문서 추적 번들 생성 가능.
  * **문서 첨부 전송**: 봇은 6시간 다운로드 URL 회신과 함께 생성된 `.tar.zst` 파일을 텔레그램 문서로 채팅방에 직접 첨부 전송(best-effort).

---

### 3.10 지식 테마 관리 및 단일 DB 테마 파티셔닝 (Theme Management)

`claire kb` 명령군은(v27 전 이름 `claire theme`; `claire theme`은 테마 컬렉션에 쓴다) 단일 SQLite 데이터베이스(`data/claire.db`) 내의 `knowledge_bases` 테이블 및 `themes.json` 레지스트리를 통해 지식 테마를 생성, 변경, 조회, 리셋, 삭제/소각(`--purge`)하는 관리자 CLI 도구이다.[^theme-implementation]

| 명령 | 사용법 | 설명 |
| :--- | :--- | :--- |
| `kb list` | `claire kb list [--json]` | 등록된 테마 목록, 활성화 상태, 공개 여부 및 통계(문서/엔티티/관계) 조회 |
| `kb define` | `claire kb define --label <L> --type {real\|fictional} [--desc <D>] [--public\|--private] [--presentation\|--no-presentation] [--json]` | 신규 테마를 등록하고 단일 DB 내 `knowledge_bases` 테이블 및 테마 파티션을 프로비저닝 |
| `kb update` | `claire kb update <id_or_label> [--label <L>] [--desc <D>] [--public\|--private] [--presentation\|--no-presentation] [--json]` | 기존 테마의 레이블, 설명, 공개 여부, 프레젠테이션 사용 여부 수정 |
| `kb reset` | `claire kb reset <id> [--apply] [-y\|--yes] [--json]` | 테마 ID와 경로(`/themes/<number>/`)를 보존하고 해당 테마의 내부 데이터(문서, 지식 노드, 관계 등)만 삭제. 기본은 dry-run, `--apply`로 실행 |
| `kb delete` | `claire kb delete <id> [--purge] [--apply] [--yes] [--json]` | 테마 레지스트리에서 삭제. `--purge` 지정 시 테마 데이터 전체(`kb_id` 기준) 영구 소각. 기본은 dry-run, `--apply`로 실행 (기본 테마 `0`은 삭제 불가) |

#### `claire kb list`
* **사용법**: `claire kb list [--json]` (또는 `claire kb` 단독 실행 시 기본 동작)
* **출력 항목**:
  * Sequence ID, 레이블(Label), 설명(Description)
  * 공개 여부 (Public / Private), 협력자 접근 허용 여부 (Collab O/X)
  * 문서/엔티티/관계 통계 및 파티션 테마 ID
* **`--json`**: 기계 가독형 JSON 배열로 출력.

#### `claire kb define`
* **사용법**: `claire kb define --label <L> --type {real|fictional} [--desc <D>] [--public|--private] [--json]`
* **주요 옵션**:
  * `--label`, `-l` *(필수)*: 테마 명칭 (예: `기계학습`, `재정/회계`). 기존 테마 레이블과 중복 불가.
  * `--desc`, `--description`: 테마 설명 (웹 UI 테마 선택 팝오버 및 텔레그램 안내에 노출).
  * `--public` / `--private`: 테마 공개 여부 (기본값: `--public`). `--private` 시 비인증(Anonymous) 사용자의 웹/API 열람이 차단되며(404 Not Found), 세션 토큰 소유자만 접근 가능하다.
* **프로비저닝**: 단일 DB(`data/claire.db`)의 `knowledge_bases` 테이블 및 `themes.json` 레지스트리에 테마가 등록되며 `kb_id` 파티션이 준비된다.

#### `claire kb update`
* **사용법**: `claire kb update <id_or_label> [--label <L>] [--desc <D>] [--public|--private] [--json]`
* **주요 옵션**:
  * `id`: 대상 테마의 ID, 시퀀스 번호, 또는 레이블.
  * `--private`: The option `--collaborator` is removed (unit CT-2). A shared knowledge base is always public; `--private` applies to the personal knowledge base.
  * 기본 테마 `0`(Default Theme)의 경우 공개 여부는 변경 가능하다.

#### `claire kb reset`
* **사용법**: `claire kb reset <id> [--apply] [-y|--yes] [--json]`
* **기본은 dry-run**: `--apply` 없이 실행하면 삭제될 문서·엔티티·관계 수만 보고하고 아무것도 바꾸지 않는다. `-y`만으로는 실행되지 않는다. `--json`이면 `{"ok": true, "plan": {"dry_run": true, "data_to_delete": {...}}}`를 출력한다.
* **보존되는 것**: 테마 ID, 순번, 명칭, 설명, 권한 설정, 생성일, 경로(`/themes/<number>/`). `updated_at`만 갱신된다.
* **삭제되는 것** (`KnowledgeBaseManager.reset_kb`):
  1. `reset_graph(conn, kb_id=id)`로 해당 테마의 지식 그래프(엔티티, 관계, 임베딩, FTS)를 비운다.
  2. `kb_id` 조건으로 `documents`, `document_snapshots`, `document_presentations`, `raw_inbox`, `extractions`, `proposals`, `jobs`, `refresh_queue`, `expand_queue`, `purged_tombstones`, `syndication_dispatches` 행을 삭제한다.
* **확인**: `--apply` 시 대화형 터미널에서는 `[y/N]` 확인을 받는다. 비대화형 환경에서 `--yes`가 없으면 종료 코드 2로 거부한다.
* **`--json`** (`--apply`와 함께): 삭제한 문서·엔티티·관계 수를 JSON으로 출력.

#### `claire kb delete`
* **사용법**: `claire kb delete <id> [--purge] [--apply] [--yes] [--json]`
* **주요 옵션**:
  * `id`: 삭제할 테마의 ID, 시퀀스 번호 또는 레이블.
  * `--purge`: 레지스트리 제거와 함께 해당 `kb_id`의 데이터를 `theme reset`과 같은 범위로 영구 소각한다.
  * `--apply`: 실제 삭제. 없으면 dry-run으로 계획(소각 예정 건수 포함)만 출력한다.
  * `--yes`, `-y`: `--purge --apply`의 확인 프롬프트 생략. 단독으로는 삭제하지 않는다.
* **안전 장치**:
  * 기본 테마 `0`은 dry-run 단계에서부터 거부되고 종료 코드 1을 반환한다(`CLAIRE_MULTI_THEME`은 퇴역했으며 다중 지식 베이스 모드가 항상 활성 상태다).
  * `--purge`가 없으면 레지스트리에서만 제거되고 데이터 행은 남는다.
  * `--purge --apply`를 비대화형 환경에서 `--yes` 없이 실행하면 종료 코드 2로 거부한다.

---

#### `claire theme` (themes)

A theme is a collection of knowledge bases with one subject (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 8). The command reads and writes `data/claire.db` directly. The number of a theme is the number in `/themes/<number>/`.

| Command | Usage | Description |
| :--- | :--- | :--- |
| `theme list` | `claire theme list [--json]` | Each theme: number, knowledge type, state, count of knowledge bases, label. `claire theme` alone does the same. |
| `theme judge` | `claire theme judge` | Run the subject judgement now: signatures, themes, memberships. Admin adjustments stay. |
| `theme rename` | `claire theme rename <theme> <label>` | Set the label and lock it. The judgement does not change a locked label. |
| `theme unlock` | `claire theme unlock <theme>` | Remove the lock. The next judgement sets the label. |
| `theme pin` | `claire theme pin <theme> <kb>` | Pin a knowledge base to the theme. The knowledge types must be the same. |
| `theme exclude` | `claire theme exclude <theme> <kb>` | Keep a knowledge base out of the theme. |
| `theme free` | `claire theme free <theme> <kb>` | Remove the pin or the exclusion. The judgement decides the membership again. |
| `theme merge` | `claire theme merge <theme> --into <theme>` | Merge a theme into another theme of the same knowledge type. |

`<kb>` is a knowledge base number, ID, or label. An unknown theme or knowledge base gives exit code 1 and a message on stderr.

#### `claire contribute` (contributions)

The command contributes documents of the personal knowledge base of the admin account to themes and to shared knowledge bases (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 8.6, 9.1, 9.2, 9.9). It reads and writes `data/claire.db` directly and runs the merge jobs of the new contributions before it ends. The admin account needs no approval. A sub-command is necessary: `claire contribute` alone is a syntax error (exit code 2).

| Command | Usage | Description |
| :--- | :--- | :--- |
| `contribute submit` | `claire contribute submit <document>... [--theme <theme>] [--json]` | Contribute documents to the shared knowledge bases of a theme. Without `--theme`, the theme match of each document selects the theme. The output gives each target with its state. An item without a theme has the code `no_theme` and no target. |
| `contribute direct` | `claire contribute direct <kb> <document> [--json]` | Contribute one document directly to one shared knowledge base. |
| `contribute list` | `claire contribute list [--origin <origin>] [--json]` | Each contribution of the admin account, the newest first: number, state, origin, approval, shared knowledge base, source document, title. `<origin>` is one of `direct`, `bulk`, `auto`, `curation`, `fork`, `migration`. |
| `contribute withdraw` | `claire contribute withdraw <contribution>` | Withdraw a contribution that is not approved. The copy is deleted from the shared knowledge base. |
| `contribute reputation` | `claire contribute reputation [--json]` | Compute and show the reputation: level, approval rate, and limits. |
| `contribute rule show` | `claire contribute rule show [--json]` | The automatic rule of the admin account and the switch of the server. |
| `contribute rule set` | `claire contribute rule set --state <active\|paused> [--seed <TYPE:NAME>...] [--exclude <kb>...] --memberships <on\|off> --mutual <on\|off> --uploads <on\|off> (--theme <theme>... \| --no-themes) [--apply] [--json]` | Set the automatic rule (`--seed` and `--exclude` are repeatable). `--state` is required; without `--apply` the command is a dry run: it prints the documents that the rule sends now to each target and changes nothing. With `--apply` it sets the rule and runs it. |
| `contribute blocks` | `claire contribute blocks [--json]` | The documents with the flag "never contribute". |
| `contribute block` | `claire contribute block <document> [--json]` | Set the flag "never contribute" of a document. The automatic rule does not send the document. |
| `contribute unblock` | `claire contribute unblock <document> [--json]` | Remove the flag "never contribute" of a document. |

`<document>` is a document ID in the personal knowledge base. `<theme>` is a theme number, and the theme must be active. `<kb>` is the number of a shared knowledge base. `<contribution>` is a contribution number from `claire contribute list`. An unknown reference or a refused contribution (for example a duplicate) gives exit code 1 and a message on stderr.

The states of a target of `contribute submit`: `visible` (merged), `pending` (waits for a decision), `merging`, `failed`, and `skipped` with a reason (`contribution_duplicate`, `contribution_tombstoned`, `document_not_extracted`, `pending_limit`).

### 3.11 프레젠테이션 관리 및 렌더링 (`presentation`)

`claire presentation` 명령군은 Asciidoctor reveal.js 기반의 HTML 슬라이드 쇼 프레젠테이션을 LLM으로 자동 저작(compose)하고, 컴파일(compile)하며, 진단 및 상태를 관리하는 엔진이다. `doctor`를 뺀 모든 하위 명령은 `-t/--theme-id`를 받고, `recompile`과 `doctor`를 뺀 하위 명령은 `--doc-id`도 받는다. CLI는 테마별 프레젠테이션 스위치를 검사하지 않는다. 원고 수정 명령(`edit-adoc`)은 없다: `PUT /document/presentation/adoc`을 쓴다. 현재 동작: [PRESENTATION.md](PRESENTATION.md).

| 명령 | 사용법 | 설명 |
| :--- | :--- | :--- |
| `presentation compose` | `claire presentation compose <target> [--focus <F>] [--slide-budget <N>] [--theme <T>] [--transition <TR>] [--no-compile] [--json]` | 문서 본문(detail)으로부터 AsciiDoc reveal.js 프레젠테이션 원고 저작 및 자동 컴파일 |
| `presentation compile` | `claire presentation compile <target> [--theme <T>] [--transition <TR>] [--force] [--json]` | 이미 저작된 AsciiDoc 프레젠테이션 원고를 reveal.js HTML 슬라이드로 컴파일 |
| `presentation show-adoc` | `claire presentation show-adoc <target> [--json]` | 특정 문서에 저작된 프레젠테이션 AsciiDoc 소스 코드 조회 (단축: `view-adoc`) |
| `presentation generate` | `claire presentation generate <target> [--all] [--limit <N>] [--theme <T>] [--transition <TR>] [--force] [--focus <F>] [--slide-budget <N>] [--json]` | 단건 또는 전체 문서에 대해 저작과 컴파일을 일괄 수행 (단축: `render`) |
| `presentation status` | `claire presentation status <target> [--json]` | 문서 프레젠테이션 생성 여부, 장표 수, 파일 크기, 컴파일 시간, 뷰어 URL 조회 |
| `presentation recompile` | `claire presentation recompile [--all] [--theme <T>] [--limit <N>] [--json]` | 기존에 저작된 모든 프레젠테이션을 새 스타일/테마로 강제 일괄 재컴파일 |
| `presentation doctor` | `claire presentation doctor [--json]` | 호스트 환경의 Asciidoctor reveal.js 컴파일러 실행 파일 및 가용성 진단 |

* **테마 (`--theme`)**: 자유 문자열이다. 동봉된 reveal.js 테마 CSS는 `beige`, `black`, `blood`, `league`, `moon`, `night` (기본값), `serif`, `simple`, `sky`, `solarized`, `white`다.
* **지원 슬라이드 전환 효과 (`--transition`)**: `none`, `fade`, `slide` (기본값), `convex`, `concave`, `zoom`.

---

### 3.12 LLM 프로바이더 관리 (`providers`)

`claire providers` 명령군은 WebUI 및 CLI에서 일관되게 관리되는 `data/providers.json` 레지스트리를 검사하고 환경변수로부터의 마이그레이션을 수행한다.

| 명령 | 사용법 | 설명 |
| :--- | :--- | :--- |
| `providers list` | `claire providers list` | 등록된 프로바이더 목록, 활성 프로바이더, 유효 STT 프로바이더 및 설정값 조회 (기본 동작) |
| `providers migrate` | `claire providers migrate` | `.env`의 레거시 프로바이더 환경변수를 `data/providers.json`으로 마이그레이션하고 `.env` 항목 주석 처리 |

---

### 3.13 HoYoWiki 스크래퍼 및 지식 수집 (`plugin run claire.hoyolab wiki-crawl`)

프로젝트 플러그인 `claire.hoyolab`의 명령이다(옛 `claire hoyowiki`). HoYoLAB 공식 게임 백과사전(wiki.hoyolab.com)의 정형 데이터와 상세 설명문을 크롤링하고 수집한다. 플러그인이 켜져 있지 않으면 종료 코드 4.

* **사용법**:
  ```bash
  claire plugin run claire.hoyolab wiki-crawl --list-menus -g genshin              # 원신 카테고리/메뉴 트리 및 ID 조회
  claire plugin run claire.hoyolab wiki-crawl --search "라이덴" -g genshin          # 키워드로 항목 검색
  claire plugin run claire.hoyolab wiki-crawl -e 1234 -g genshin                   # 특정 entry_id 단건 수집
  claire plugin run claire.hoyolab wiki-crawl -u "https://wiki.hoyolab.com/..."    # URL 기반 단건 수집
  claire plugin run claire.hoyolab wiki-crawl -u "https://..." --ingest            # 수집 즉시 지식베이스에 직접 적재
  claire plugin run claire.hoyolab wiki-crawl -g genshin -m "캐릭터" -l 20 -o ./wiki_data # 카테고리 일괄 수집 및 AsciiDoc 저장
  ```
  배포 호스트: `./cb-manuscript app plugin run claire.hoyolab wiki-crawl …`
* **옵션**:
  * `-g, --game`: 게임 식별자 (`genshin`, `hsr`, `zzz`, `honkai3rd`, `tot`, `all`, 기본값: `genshin`).
  * `-m, --menu`: 메뉴 카테고리 이름 또는 숫자 ID.
  * `-s, --search`: 키워드 검색.
  * `-e, --entry-id`: 단건 entry_id.
  * `-u, --url`: 단건 URL.
  * `-l, --limit`: 최대 수집 개수.
  * `-d, --delay`: 요청 간 지연 시간(초, 기본값: 0.5초).
  * `--lang`: 문서 언어 코드 (`ko-kr`, `en-us`, `ja-jp`, `zh-cn`).
  * `--list-menus`: 선택한 게임의 사용 가능한 메뉴 트리 출력.
  * `--ingest`: 수집된 엔트리를 지식베이스로 즉시 적재. `-t, --theme`로 테마를 고른다.
  * `-o, --output-dir`: 각 항목의 AsciiDoc 본문을 `.adoc` 파일로 저장할 디렉터리.
  * `--json`: 결과를 JSON 포맷으로 출력.

---

### 3.14 음성 전사(STT) 진단 및 메타데이터 백필 (`stt-scan`, `stt-backfill`)

오디오 및 비디오 미디어 문서의 STT(Speech-to-Text) 전사 상태를 점검하고, 누락된 메타데이터를 소급 적용한다.

#### `stt-scan` (단축: `scan-stt`)
데이터베이스 내 음성/비디오 문서들의 음성 전사 완료 여부, 전사 텍스트 길이, 절단 상태, detail 작성 여부를 정밀 스캔한다.
* **사용법**:
  ```bash
  claire stt-scan                  # 전체 미디어 문서 STT 진단 리포트
  claire stt-scan <target>         # 특정 문서 단건 STT 상태 진단
  claire stt-scan --json           # 진단 리포트 JSON 출력
  ```

#### `stt-backfill` (단축: `backfill-stt`)
과거에 전사되었으나 `is_stt` 메타데이터 또는 `stt` 태그가 누락된 역사적 문서의 `documents.meta`에 플래그를 소급 기록한다.
* **사용법**:
  ```bash
  claire stt-backfill              # 백필 대상 스캔 (기본: Dry-run)
  claire stt-backfill --apply      # 실제 DB 메타데이터 소급 갱신
  claire stt-backfill --apply -f   # 이미 마킹된 문서를 포함하여 전체 강제 재평가
  ```
* **옵션**:
  * `target`, `--doc-id`: 대상 문서 지정.
  * `--apply`: 실제 DB `documents.meta` 소급 적용 (미지정 시 기본 dry-run).
  * `--dry-run`: 대상 문서 통계만 출력하고 DB 변경 없음 (기본값).
  * `--force`: 기존에 이미 `is_stt`가 기록된 문서까지 강제로 재평가.
  * `--json`: 결과를 JSON 포맷으로 출력.

---

### 3.15 원문 아티팩트 압축 포맷 마이그레이션 (`artifact-migrate`)

`data/raw/artifacts/` 디렉터리에 보관된 레거시 gzip(`.txt.gz`) 원문 아티팩트를 성능과 압축률이 우수한 zstandard(`.txt.zst`) 포맷으로 무손실 일괄 변환한다.
* **사용법**:
  ```bash
  claire artifact-migrate          # 변환 대상 gzip 아티팩트 스캔 (기본: Dry-run)
  claire artifact-migrate --apply  # 실제 zstd 변환 실행 및 기존 gzip 정리
  claire artifact-migrate --apply --level 5 # zstd 압축 레벨 지정
  ```
* **옵션**:
  * `--apply`: 실제 zstandard 압축 및 기존 gzip 파일 삭제 적용 (미지정 시 기본 dry-run).
  * `--dry-run`: 변환 계획과 대상 파일 목록만 출력 (기본값).
  * `--level <1-22>`: zstandard 압축 레벨 (기본값: 3).
  * `--stop-on-error`: 변환 중 단 한 건이라도 오류 발생 시 즉시 중단.
  * `--json`: 마이그레이션 결과를 JSON 포맷으로 출력.

---

### 3.16 지식그래프 엔티티 대표 레이블 관리 (`entity`)

지식그래프 내 엔티티의 여러 별칭(Aliases) 중 가장 적절한 표준 명칭을 대표 이름(Primary Label / `name`)으로 승격·전환하는 명령군이다. DB의 엔티티 테이블 대표 레이블을 안전하게 갱신한다.

| 명령 | 사용법 | 설명 |
| :--- | :--- | :--- |
| `entity select-label` | `claire entity select-label <target> --to <alias> [--apply] [--dry-run] [-t <theme>] [--json]` | 특정 엔티티의 기존 별칭 중 하나를 대표 레이블로 전환 (단축: `promote`) |
| `entity batch-labels` | `claire entity batch-labels --rules <file.json> [--apply] [--dry-run] [-t <theme>] [--json]` | JSON 매핑 규칙 파일 기반 다수 엔티티 대표 레이블 일괄 전환 (단축: `batch`) |

#### `entity select-label` (단축: `promote`)
* **사용법**:
  ```bash
  claire entity select-label "클레어" --to "Claire"          # Dry-run 미리보기 (기본)
  claire entity select-label "클레어" --to "Claire" --apply  # 실제 DB 대표 레이블 전환
  ```
* **옵션**:
  * `target`: 대상 엔티티 ID, 정확한 명칭, 또는 기존 별칭.
  * `--to, --label, -l` *(필수)*: 새 대표 레이블로 승격할 기존 별칭 (엔티티의 `aliases` 배열에 반드시 존재해야 함).
  * `--apply`: 실제 DB 갱신 적용 (미지정 시 기본 dry-run).
  * `--dry-run`: 변경 미리보기만 출력 (기본값).
  * `-t, --theme`: 대상 테마 ID, 일련번호 또는 레이블.
  * `--json`: 결과를 JSON 포맷으로 출력.

#### `entity batch-labels` (단축: `batch`)
* **사용법**:
  ```bash
  claire entity batch-labels --rules rules.json          # Dry-run 미리보기 (기본)
  claire entity batch-labels --rules rules.json --apply  # 일괄 전환 적용
  ```
* **규칙 파일 포맷 (`rules.json`)**:
  ```json
  {
    "mappings": {
      "Google Antigravity": "Antigravity",
      "ent_8f92a10c": "Claire Bible"
    }
  }
  ```
* **옵션**:
  * `--rules, -r` *(필수)*: `{target: chosen_alias}` 매핑을 담은 JSON 파일 경로.
  * `--apply`: 실제 일괄 전환 실행.
  * `--dry-run`: 전환 계획만 출력 (기본값).
  * `-t, --theme`: 대상 테마 지정.
  * `--json`: 결과를 JSON 포맷으로 출력.

---

### 3.17 계정 퇴역 이름 초기화 (`release-username`)

**[code]** `HEAD e4aa3d10` 기준 `src/claire/cli.py` 및 `ops/cb_manuscript.py`에는 `account release-username` CLI 서브커맨드가 구현되어 있지 않으며, 관리자 HTTP API(`POST /api/admin/usernames/release`, `src/claire/api/accounts_routes/admin.py::ADMIN_USERNAMES_RELEASE_PATH`)만 구현되어 있다. 이 API는 소각(`purged`)된 계정의 퇴역한 USERNAME(`username_tombstones`에 존재)에 대해 410 Gone 표식을 해제하고 잔여 참조를 초기화하여 재사용 가능하도록 설정한다(`src/claire/store/accounts.py::preview_release_username`, `src/claire/store/accounts.py::release_username`).

* **설계 예정 CLI(미구현)** (`MULTI_ACCOUNT_NAMESPACE_AND_SINGLE_FQDN_DESIGN.md`):
  ```text
  # Not implemented in src/claire/cli.py at HEAD e4aa3d10; use POST /api/admin/usernames/release
  ./cb-manuscript app account release-username <name> [--apply]
  ```
* **동작 및 원칙 (`src/claire/store/accounts.py`)**:
  * **미리보기 기본 (Dry-Run by Default)**: `preview_release_username`은 410 Gone 마커(`was_public=1`), 초대 테이블의 예약 잔여(`reserved_username`), 자격증명 정리 대상 등 삭제 대상 잔여 항목 미리보기만 반환한다.
  * **실행 (`release_username`)**: 실제 실행 시 `username_tombstones`에 `released_at`, `released_by`가 기록되고 실제 초기화 트랜잭션이 커밋된다.
  * **보안 및 영향**:
    * 과거 외부에 공개된 `/@{name}` 링크나 멘션이 존재할 경우, 이름 초기화 후 신규 가입한 다른 사용자 계정으로 연결될 수 있으므로 신중한 적용이 요구된다.
    * 초기화 후 동일한 이름으로 새로 가입한 사용자는 완전히 새로운 `account_id`와 `public_id`를 발급받으며 과거 계정의 데이터나 권한에 접근할 수 없다.

---

### 3.18 그래프 번들 (`export-graph`, `import-graph`)

* `./cb-manuscript app export-graph [-t <theme>] [-o <path>] [--json]` (로컬 개발: `uv run claire export-graph ...`): 엔티티·관계·정제된 문서 메타와 검토 증거(`review_*`), KB 세계관 메타데이터(`kb_metadata` 테이블 및 `manifest.json`의 `knowledge_type`/`effective_knowledge_type`; 개인 지식 베이스는 지식 유형이 없어 NULL), 교차 레이어 구독·브리지(`kb_layer_subscriptions`, `cross_layer_bridges`; `created_by_account_id`·토큰 미포함), 각 엔티티·명제의 세계관(`entities`·`relations`·`propositions`·`proposition_evidence`의 `worldview`: `real`, `fictional`, 미판정이면 NULL; format `v7` = `src/claire/ops/graph_bundle.py::GRAPH_BUNDLE_FORMAT_VERSION`)를 `.tar.zst` 번들로 만든다. 벡터와 비밀값은 넣지 않는다.
* `./cb-manuscript app import-graph <bundle> [-t <theme>] [--target-db <path>] [--json]` (로컬 개발: `uv run claire import-graph ...`, `src/claire/cli.py::cmd_import_graph`, `src/claire/ops/graph_bundle.py::import_graph_bundle`): 그래프 테이블만 가져온다(`review_*`·`contributions` 제외). `-t` 기본값은 `None`이다: `v5`–`v7` 번들은 `-t` 없이 가져올 수 있고(`v1`–`v6` 하위 호환 유지; `v6` 이하 번들의 단위는 미판정), `kb_metadata`가 없는 `v1`–`v4` 번들은 기존 대상 KB를 가리키는 `-t`가 필수다(실패 시 fail-closed). `-t`는 `src/claire/cli.py::_resolve_graph_bundle_kb`로 공개 KB 번호(`>= 2^56`), 내부 ID, 레이블을 해석한다. 쓰기 전에 KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md 9절의 방화벽(`_import_worldview_plan`)을 적용한다: 공유→공유는 `check_shared_transfer`(`fictional -> real` 차단), `real` 대상은 미판정 단위가 있으면 `worldview_unjudged`로 거부하고 허구 명제·관계·근거 행과 남는 명제가 가리키지 않는 허구 엔티티를 버리며(현실 명제가 하나도 남지 않으면 `worldview_no_real_statement`), 개인 대상은 공유 원본이 선언한 지식 유형을 미판정 단위에 준다(결과에 `dropped_statements`). 대상에서 엔티티의 유효 세계관이 `fictional`이면 `entities.props["same_as"]`를 `based_on`으로 정규화하며(`_normalize_fictional_entity_props`), `check_bridge_worldview`를 위반하는 `cross_layer_bridges` 행을 제거한다. `import_graph_bundle`은 `PRAGMA foreign_keys = ON`을 설정하고 `entities`, `relations`, `documents`에 `ON CONFLICT(id) DO UPDATE SET`(`Invariant T1`)을 사용해 기존 `propositions`·`proposition_evidence` 행이 재가져오기 중 보존된다.
* 현재 동작: [GRAPH_BUNDLE_REVIEW.md](GRAPH_BUNDLE_REVIEW.md) §6.

### 3.19 플러그인 (`plugin`)

적재 어댑터(`ingest_adapter`) 플러그인의 상태 조회, 켜기·끄기, 기여자용 점검. 현재 동작: [INGESTION.md](INGESTION.md) §2.2. 모든 하위 명령은 `--json`(`AgentOutput`)을 받는다.

- **실행 표면 (`PRINCIPLES.md` `C5`)**: 서버 상태를 다루는 명령(`list`, `show`, `enable`, `disable`, `run`)은 배포 호스트에서 `./cb-manuscript app plugin <subcommand> ...`, 로컬 개발 체크아웃에서 `uv run claire plugin <subcommand> ...`로 실행한다. 소스 트리를 다루는 저작 명령(`check`, `lock`, `new`)은 로컬 개발 체크아웃에서 `uv run claire plugin <subcommand> ...`로 실행한다.

| 명령 | 설명 |
| :--- | :--- |
| `./cb-manuscript app plugin list` / `uv run claire plugin list` | 두 폴더(프로젝트 플러그인 폴더, 플러그인 폴더)의 모든 플러그인과 상태, 버전(`r<리비전> @ <추종 커밋 8자>`), 알 수 없는 폴더 |
| `./cb-manuscript app plugin show <id>` / `uv run claire plugin show <id>` | 매니페스트, 다이제스트, 레코드, 겹침 그룹 |
| `./cb-manuscript app plugin enable <id> --digest <sha256:…> [--replace <id> …]` / `uv run claire plugin enable ...` | 호스트 운영자 경로. 콘솔과 같은 검사(다이제스트 일치, 겹침 그룹의 켜진 플러그인을 `--replace`에 정확히 나열)와 감사 기록. 거부되면 종료 코드 4(인자 누락 2) |
| `./cb-manuscript app plugin disable <id>` / `uv run claire plugin disable <id>` | 끄기 |
| `./cb-manuscript app plugin auto-enable {on\|off}` / `uv run claire plugin auto-enable {on\|off}` | 새 적재 플러그인(유효하고 겹침이 없는 `new` 플러그인) 자동 활성화 설정 |
| `uv run claire plugin check [<folder>]` | 기여자용(로컬 체크아웃): 매니페스트, 다이제스트, lock, 프로젝트 플러그인과의 겹침(프로젝트 플러그인만 실패), AST import 검사(`bible*`·`claire_bible*` 차단 포함), 추종 커밋이 `HEAD`의 조상인지, `register(ctx)`와 `[[provides]]` 일치. 서버 상태는 쓰지 않는다 |
| `uv run claire plugin lock` | 기여자용(로컬 체크아웃): `plugins/project.lock`을 쓴다. `HEAD`의 lock과 다이제스트가 다르면 리비전이 `HEAD`보다 커야 한다(아니면 종료 코드 4) |
| `uv run claire plugin new <id> --type ingest_adapter` | 기여자용(로컬 체크아웃): `plugins/ingest_adapter/_template`을 복사한다. `claire.` id는 프로젝트 플러그인 폴더로, 그 밖은 플러그인 폴더로. 추종 커밋은 실행 중인 코어의 커밋. 컨테이너에서는 플러그인 폴더가 읽기 전용이라 종료 코드 4 |
| `./cb-manuscript app plugin run <id> <command> [arguments]` / `uv run claire plugin run ...` | 켜진 플러그인의 명령. 켜지지 않았으면 종료 코드 4 |

### 3.20 별칭 교정 (`alias-correction`)

다른 것을 가리킬 수 있는 별칭(교정 건)을 찾고, 서버 일괄 점검으로 Gemini Decisions(`gemini-decision-1`)에 묻고, 별칭을 제거·이전·제외·인정한다. 설계: [ALIAS_CORRECTION_DESIGN.md](../design/ALIAS_CORRECTION_DESIGN.md). 적재 때의 규칙(별칭 제외, 진입 검사): [EXTRACTION.md](EXTRACTION.md) §4.7. 화면: `/admin/graph`의 카드 "별칭 교정"([ACCOUNTS.md](ACCOUNTS.md) §5.9). `sweep`만 모델을 부른다. CLI는 서버 관리자 계정으로 동작한다. 모든 하위 명령은 `--json`을 받는다. 오류는 `[error] …`를 stderr에 쓰고 종료 코드 `1`이다(진행 중인 일괄 점검, 범위 밖 설정값, 잠긴 DB 포함).

- **실행 표면 (`PRINCIPLES.md` `C5`)**: 배포 호스트에서는 `./cb-manuscript app alias-correction <subcommand> ...`, 로컬 개발 체크아웃에서는 `uv run claire alias-correction <subcommand> ...`로 실행한다.

| 명령 | 설명 |
| :--- | :--- |
| `./cb-manuscript app alias-correction scan [-t <kb>] [--record] [--json]` | Detect만 실행하고 지식 베이스마다 분류별(`name_collision`, `shared_alias`, `version_alias`) 의심 별칭 수를 출력한다. `-t`가 없으면 모든 지식 베이스. 기본은 세기만 한다. `--record`는 새 의심 별칭마다 열린 교정 건을 만든다. 모델 호출도 그래프 변경도 없다 |
| `./cb-manuscript app alias-correction sweep (-t <kb> \| --all) [--limit <N>] [--json]` | 일괄 점검 한 번(트리거 `cli`): Detect가 새 교정 건을 기록하고, 답이 없는 열린 교정 건마다 서버 Gemini 키로 요청 하나를 보내고, Route가 제안을 만든다. 역할 `auto`인 동작 분류는 연속 확인 건수가 유지되는 동안 바로 적용한다. 분당 100건 이하, 같은 점검 안에서 재시도 없음. `--limit`(1 이상)은 요청 수 상한. 키가 없으면 각 교정 건이 `engine_error:no_key`가 되고 요청을 보내지 않는다. 같은 프로세스에서 다른 일괄 점검이 돌면 거부한다 |
| `./cb-manuscript app alias-correction list [-t <kb>] [--status <S>] [--class <C>] [--limit <N>] [--json]` | 교정 건을 최신순으로 보여 준다. `--limit` 기본 50, `0`은 전부 |
| `./cb-manuscript app alias-correction show <case> [--json]` | 교정 건 하나: 별칭(진입 검사가 거른 것이면 표시), 보유 엔티티, 다른 엔티티, 동작, 판정 |
| `./cb-manuscript app alias-correction apply <case> --action {remove,move,exclude,admit} [--to <entity>] [--json]` | 열린 교정 건에 동작을 적용한다: 별칭 제거, 별칭 이전(`--to` 필수), 별칭 제외와 별칭 인정(진입 검사가 거른 별칭, `alias_present = 0`). 한 트랜잭션에서 바꾸고 검증한다. 검증에 실패하면 되돌리고 종료 코드 `1` |
| `./cb-manuscript app alias-correction reject <case> [--json]` | 교정 건을 거부로 닫는다. 별칭은 바뀌지 않는다 |
| `./cb-manuscript app alias-correction rollback <action> [--json]` | 동작 하나를 되돌린다: 별칭을 복원하고 그 별칭 제외를 지운다. 지운 별칭은 엔티티에 남은 출처가 준 것일 때만 돌아온다 |
| `./cb-manuscript app alias-correction confirm <action> [--json]` | 다른 행위자의 동작(자동 교정)에 판정 `confirm`(정답 라벨)을 기록한다. 자기 동작은 확인할 수 없다 |
| `./cb-manuscript app alias-correction report [--json]` | 동작 분류와 모델마다 연속 확인 건수, 필요 수, 라벨, 정답·오답, 정밀도와 95% Wilson 하한; 제안 수, 엔진 상태 수, 토큰, 마지막 일괄 점검 |

예약 일괄 점검: `claire refresh-loop`가 주기마다 `alias_correction.sweep_enabled`가 켜져 있고 마지막 전체 점검이 `sweep_interval_hours`보다 오래되었으면 모든 지식 베이스를 점검한다(트리거 `schedule`). 오류는 `[refresh] Alias correction sweep error: …` 한 줄이고 루프는 계속된다.

### 3.21 TBox 규칙 재조정 (`tbox-reconcile`)

**[코드]** `src/claire/cli.py::cmd_tbox_reconcile` runs deterministic TBox reconciliation (`src/claire/store/inference.py::reconcile_kb`, `src/claire/store/inference.py::reconcile_all_kbs`) with zero LLM calls (`Invariant T2`, `PRINCIPLES.md` A2). Each run processes every KB strictly inside its own `kb_id` partition (`Invariant T4`).

* **실행 표면 (`[코드]`, `PRINCIPLES.md` C5, `ops/cb_manuscript.py::APP_ONE_OFF_COMMANDS`, `ops/cb_manuscript.py::_app_guard_reason`)**:
  ```bash
  ./cb-manuscript app tbox-reconcile [--kb <kb>] [--max-hops {2|3}] [--migrate-legacy] [--json]
  ./cb-manuscript app --advanced tbox-reconcile --apply [--kb <kb>] [--max-hops {2|3}] [--migrate-legacy] [--yes] [--json]
  uv run claire tbox-reconcile [--kb <kb>] [--apply | --dry-run] [--max-hops {2|3}] [--migrate-legacy] [--yes] [--json]
  ```
  - **[code]** On the host, `_app_guard_reason` blocks `tbox-reconcile --apply` as a maintenance command that modifies persistent data. Thus, `--apply` requires `./cb-manuscript app --advanced tbox-reconcile --apply ...`. Dry-run runs without `--advanced`, and when run through `./cb-manuscript app` it prints the exact `./cb-manuscript app --advanced tbox-reconcile ... --apply` command.
* **동작 및 옵션 (`[코드]`)**:
  - **Default dry-run (`--dry-run`)**: **[code]** Opens the existing database read-only (`src/claire/store/db.py::connect_existing(..., readonly=True)`) and checks `src/claire/store/db.py::require_current_schema` (fails if missing or not at current `SCHEMA_VERSION` = `97` / `SCHEMA_LINEAGE`). Writes nothing.
  - **`--apply`**: **[code]** Uses `needs_init` gating so multi-KB databases already at current `SCHEMA_VERSION` (`97`) and `SCHEMA_LINEAGE` do not re-run `init_db` across unrelated KBs. The command backfills unmirrored relation propositions, optionally consolidates legacy duplicate entities and migrates legacy `part_of (Person -> Org)` propositions to `member_of`, adds missing 1-hop `RULE_SYMMETRY` and bounded `RULE_TRANSITIVE` edges, prunes stale `RULE_TRANSITIVE_*` rows, and tags or clears `contradiction_group_id` with `RULE_CONTRADICTION`.
  - **`--kb <kb>`**: **[code]** Accepts `"personal"`, an external 18-digit KB number, an internal ID, or an exact label. Omit `--kb` to scan all KBs independently.
  - **`--max-hops {2|3}`**: **[code]** Sets the transitivity hop limit (`2` default, `3` max).
  - **`--migrate-legacy`**: **[code]** Runs deterministic `src/claire/store/inference.py::migrate_legacy_duplicate_entities` and `src/claire/store/inference.py::migrate_legacy_relations` before symmetry, transitivity, and contradiction checks. `migrate_legacy_duplicate_entities` consolidates legacy `Tool`/`Concept` duplicate entities into compatible `tbox-v2` concrete-class entities when they share a non-excluded `canonical_punct_norm` surface key, have compatible worldviews, pass hard invariants, and keep all active non-provisional relations valid. `migrate_legacy_relations` converts active non-provisional `part_of` propositions with `origin IN ('asserted', 'cross_linked')`, subject subclass of `Person`, and object subclass of `Org` into `member_of` propositions, copies `proposition_evidence`, marks original rows superseded, updates `relations`, and supersedes active `RULE_TRANSITIVE_*` `part_of` propositions whose subject is a `Person` subclass. Dry-run previews post-migration counts without writing to the database.
  - **`--yes`, `-y` / `--json`**: **[code]** Skips interactive prompts. With `--json`, prints `AgentOutput` wrapping `src/claire/ontology/inference.py::ReconcileSummary` (`backfilled_propositions`, `legacy_migrated`, `entities_merged`, `symmetry_added`, `transitive_added`, `contradictions_found`, `propositions_tagged`, `conflicts_cleared`, and `per_kb` `src/claire/ontology/inference.py::KBReconcileReport` items, each including `entities_merged`). Text output includes `migrated=<n>` and `entities_merged=<n>`.

---

## 4. 미구현(Unimplemented) / 부분 구현 옵션 및 상태 명세

시스템 운영 및 개발 시 혼선을 방지하기 위해 현재 코드베이스의 **부분 구현, 예약된 옵션, 또는 기능적 제약사항**을 명시한다.

### 4.1 `claire search`
* **`--no-summary` (완전 구현)**: LLM 추론 비용과 응답 지연을 방지하기 위해 사용되며, FTS 및 벡터 검색 결과의 원시 텍스트 청크만 즉시 출력한다.
* **다국어 교차 검색 (부분 지원)**: 영어/한국어 혼용 질의는 엔티티 `norm_name` 및 Gemini 임베딩 모델(고정 `gemini-embedding-001`, 2028-05-14 EOS)의 다국어 투영 공간을 통해 처리되나, 한자/일본어 등 CJK 확장 언어에 대한 형태소 분절은 FTS5 단순 토크나이저에 의존한다.

### 4.2 `claire regenerate` 및 `CLAIRE_GEMINI_EFFORT`
* **`--effort` 지원 범위 (조건부 적용)**:
  * Gemini 호출은 interactions API를 쓴다. 사고 수준은 `generation_config.thinking_level`(소문자 `minimal`, `low`, `medium`, `high`)로 보낸다. 이 API에는 `thinking_config`와 토큰 budget이 없다(서버가 400 `Unknown parameter 'thinking_config'`로 거부한다). 모델이 지원하지 않는 수준, `none`, 정수 budget은 호출 전에 `ValueError`이다.
  * Thinking을 지원하지 않는 구형 모델이나 Mock Provider에서는 `--effort` 인자가 주어져도 API 에러를 내지 않고 조용히 무시(Graceful fallback)된다.
* **`--detail` 재생성 후 그래프 동기화 (순차 수복 필요)**:
  * `regenerate --summary`는 `extractions.raw_response`의 요약만 교체하므로 그래프 무결성에 영향이 없다.
  * `regenerate --detail`은 상세 렌더링 텍스트를 새로 작성하지만, 본문 변경에 따른 새로운 엔티티/관계의 자동 재추출은 수행하지 않는다. 본문 내용 변경에 따른 전체 그래프 갱신이 필요할 경우 `reextract`를 실행해야 한다.

### 4.3 `claire doctor` (끊긴 참조 정리) vs `claire doc-merge` / `reextract`
* **결정론적 끊긴 참조 정리 (`doctor --heal`)**: 고아 관계 제거, 출처 배열 정제, 고아 엔티티 삭제, FTS 재구축 등 SQL/규칙 기반 정리는 100% 완전 자동 지원된다.
* **문서 병합과 엔티티 통합**: 문서 간 중복·합본 통합은 `claire doc-merge` 및 웹 콘솔의 비파괴 문서 병합·분리 파이프라인(`document_merges`)에서 사람 판정으로 수행한다(구 `dedup-scan`·`dedup-merge`는 제거됨). 표기가 약간 다른 동일 인물/엔티티(예: `Antigravity`와 `Google Antigravity`)의 의미론적 병합은 `doctor --heal`의 범위가 아니며 재추출(`reextract`) 파이프라인에서 수행된다. 별칭 교정(§3.20)은 두 엔티티를 중복으로 판정해 엔티티 쌍 검토 항목을 만들 뿐 병합하지 않는다.

### 4.4 `sqlite-vec` 벡터 확장 모듈
* `sqlite-vec` 바이너리 확장이 호스트 환경에서 로드 가능한 경우(`probe_sqlite_vec` OK) 네이티브 벡터 인덱스를 사용한다.
* 확장을 로드할 수 없는 아키텍처나 배포판에서는 순수 파이썬 Brute-force 코사인 유사도 연산으로 자동 폴백(Fallback)되며, 기능은 100% 동일하게 동작하나 엔티티 수만 건 이상 시 속도 저하가 발생할 수 있다.

### 4.5 `claire backfill-images`
* 문서 내 포함된 이미지 URL을 파싱하여 로컬 볼륨으로 다운로드한다. 외부 이미지 호스트가 접근 차단(Hotlinking 방지) 또는 404인 경우 다운로드가 스킵되며, 원본 URL 링크 형태로 유지된다.

---

## 5. 참고문헌

[^queue-implementation]: Claire Bible 구현 근거: [`src/claire/cli.py`](../../src/claire/cli.py), [`src/claire/ops/status.py`](../../src/claire/ops/status.py), [`ops/cb_manuscript.py`](../../ops/cb_manuscript.py) (2026-08-27 확인).
[^progress-implementation]: Claire Bible 구현 근거: [`src/claire/core/progress.py`](../../src/claire/core/progress.py), [`src/claire/cli.py`](../../src/claire/cli.py), [`src/claire/ingest/service.py`](../../src/claire/ingest/service.py), [`src/claire/ingest/pipeline.py`](../../src/claire/ingest/pipeline.py) (2026-08-27 확인).
[^video-caption-implementation]: Claire Bible 구현 근거: [`src/claire/ingest/fetchers/captions.py`](../../src/claire/ingest/fetchers/captions.py), [`src/claire/ingest/fetchers/video.py`](../../src/claire/ingest/fetchers/video.py), [`tests/test_video_captions.py`](../../tests/test_video_captions.py) (2026-09-04 확인).
[^video-presentation-implementation]: Claire Bible 구현 근거: [`src/claire/ingest/fetchers/presentation.py`](../../src/claire/ingest/fetchers/presentation.py), [`plugins/ingest_adapter/claire.vmware_explore/adapter.py`](../../plugins/ingest_adapter/claire.vmware_explore/adapter.py), [`src/claire/ingest/fetchers/pdf.py`](../../src/claire/ingest/fetchers/pdf.py), [`src/claire/ingest/pipeline.py`](../../src/claire/ingest/pipeline.py), [`src/claire/store/raw.py`](../../src/claire/store/raw.py), [`tests/test_video_presentation.py`](../../tests/test_video_presentation.py) (2026-09-04 확인). 설계 근거: [VIDEO_PRESENTATION_BUNDLE_INGESTION_DESIGN.md](../design/VIDEO_PRESENTATION_BUNDLE_INGESTION_DESIGN.md).
[^telemetry-implementation]: Claire Bible 구현 근거: [`src/claire/store/telemetry.py`](../../src/claire/store/telemetry.py), [`src/claire/store/db.py`](../../src/claire/store/db.py), [`src/claire/ops/support_bundle.py`](../../src/claire/ops/support_bundle.py), [`src/claire/telegram/bot.py`](../../src/claire/telegram/bot.py), [`src/claire/cli.py`](../../src/claire/cli.py), [`ops/cb_manuscript.py`](../../ops/cb_manuscript.py), [`tests/test_migrate.py`](../../tests/test_migrate.py), [`tests/test_telemetry.py`](../../tests/test_telemetry.py), [`tests/test_support_bundle.py`](../../tests/test_support_bundle.py), [`tests/test_bot.py`](../../tests/test_bot.py) (2026-09-11 확인).
[^theme-implementation]: Claire Bible 구현 근거: [`src/claire/store/knowledge_base.py`](../../src/claire/store/knowledge_base.py), [`src/claire/cli.py`](../../src/claire/cli.py), [`src/claire/api/server.py`](../../src/claire/api/server.py), [`src/claire/telegram/bot.py`](../../src/claire/telegram/bot.py), [`tests/test_cli_theme.py`](../../tests/test_cli_theme.py), [`tests/test_theme_manager.py`](../../tests/test_theme_manager.py), [`tests/test_theme_api.py`](../../tests/test_theme_api.py), [`tests/test_theme_web.py`](../../tests/test_theme_web.py) (2026-09-10 확인). 설계 근거: [MULTI_THEME_ARCHITECTURE_DESIGN.md](../design/MULTI_THEME_ARCHITECTURE_DESIGN.md).
[^multi-theme-operations]: Claire Bible 멀티 테마 운영 data-plane 구현 근거: [`src/claire/store/knowledge_base.py`](../../src/claire/store/knowledge_base.py), [`src/claire/ops/health.py`](../../src/claire/ops/health.py), [`src/claire/cli.py`](../../src/claire/cli.py), [`tests/test_theme_manager.py`](../../tests/test_theme_manager.py), [`tests/test_health.py`](../../tests/test_health.py), [`tests/test_migrate.py`](../../tests/test_migrate.py), [`tests/test_multi_theme_workers.py`](../../tests/test_multi_theme_workers.py) (2026-09-11 확인).

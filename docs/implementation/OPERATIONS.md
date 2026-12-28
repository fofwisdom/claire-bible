# 운영 명령 경계

배포된 Claire Bible 서버는 `cb-manuscript`를 호스트 운영 진입점으로 사용한다. 애플리케이션 CLI인 `claire`는 유지하되 실행 환경에 따라 다음 표면을 구분한다.

| 명령 표면 | 용도 | 실행 환경 |
|---|---|---|
| `./cb-manuscript <command>` | 설정, 설치·업데이트, 컨테이너 수명주기 | 배포 호스트 |
| `./cb-manuscript app <command>` | 배포 설정·데이터를 사용하는 앱 one-off 작업 | 임시 `api` 컨테이너 |
| `uv run claire <command>` | 현재 checkout의 로컬 개발·테스트 | 호스트 가상환경 |
| `claire <command>` | 서비스 프로세스와 앱 기능의 내부 진입점 | 컨테이너 내부 |

## 호스트 운영

다음 작업은 `cb-manuscript` 최상위 명령으로 수행한다.

```bash
./cb-manuscript init
./cb-manuscript preflight
./cb-manuscript install
./cb-manuscript update
./cb-manuscript up
./cb-manuscript down
./cb-manuscript restart
./cb-manuscript backup
./cb-manuscript restore backups/cb-YYYYMMDDTHHMMSSZ --yes
./cb-manuscript status
./cb-manuscript logs -f api
./cb-manuscript health
```

이 계층은 `CLAIRE_ENVIRONMENT`, env overlay, Compose project, 서비스 profile, 업데이트 잠금과 migration 순서를 일관되게 적용한다. 배포 서버를 직접 `docker compose`나 호스트의 `uv run claire`로 관리하지 않는다.

`cb-manuscript`는 문서화된 프로세스 환경 우선순위를 적용해 `CB_DATA_DIR`를 한 번 해석한 뒤, 검증된 절대경로를 모든 Compose 호출에 전달한다. 따라서 bot, API, worker와 one-off 컨테이너가 상대경로를 각자 다시 해석하거나 서로 다른 Support Bundle 저장소를 마운트할 수 없다.

컨테이너 내부의 상대 `CLAIRE_DB_PATH=data/claire.db`는 반드시 `CLAIRE_APP_ROOT=/app` 아래에서 해석한다. 애플리케이션은 wheel로 `/app/.venv/.../site-packages`에 설치되므로 모듈의 `__file__` 상위 디렉터리를 런타임 루트로 사용할 수 없다. Dockerfile과 Compose가 이 값을 함께 고정하며, 결과 DB는 bind mount인 `/app/data/claire.db`여야 한다. Support Bundle의 `diagnostics/storage.json`에서 `data_dir`의 enclosing mount가 `/app/data`인지 확인한다.

- **[code] Process user of the containers**: the processes run as the host user that runs `cb-manuscript` (`CB_UID:CB_GID`; a root host user gives 1000; `.env` can set both). The Claire image has the user and the group `claire` with the ID 1000. `scripts/docker-entrypoint.sh` gives that user and that group the ID of the host user when the ID is not in the container, then starts the command through `gosu`. A host user with an ID other than 1000 thus needs no setting. A command of this step that fails stops the start with its message. `fedify` and `edge` run with `user: CB_UID:CB_GID` directly. Tests: `tests/test_container_mounts.py`.

### 멀티 테마 단일 DB 통합 및 서비스 시작 자동 마이그레이션

Schema v14부터 모든 지식 테마는 단일 데이터베이스 파일(`data/claire.db`)에 통합 관리되며, 각 테마의 데이터는 `kb_id` 컬럼으로 완전 격리된다. 이전 버전의 분리형 테마 DB 파일(`data/themes/*/claire.db`)이 디스크에 남아 있는 경우, 서비스 시작 시 `KnowledgeBaseManager.reload()`가 이를 자동으로 감지하여 단일 DB로 병합 마이그레이션을 수행하고 원본 파일은 `claire.db.migrated`로 안전하게 백업 및 이름 변경한다.

`CLAIRE_ENVIRONMENT`는 exact `development` 또는 `production` 값이 필수다. bare 명령의 선택은 프로세스 값을 먼저 보지만 파일의 역할을 재해석하지는 않는다. `.env`는 `production`, `.env.dev`는 `development`를 선언해야 한다. development가 선택되면 `.env` 다음에 `.env.dev`와 `docker-compose.dev.yml`을 적용한다. public URL(`CLAIRE_FQDN` 기반)과 CORS는 선택된 env 파일의 값이 사전 검사와 컨테이너 실행에 똑같이 사용된다. (과거 `CLAIRE_ANONYMOUS_READONLY`는 `claire.db` v48에서 개인 지식베이스 `knowledge_bases.is_public`으로 이관·퇴역되었다.)

```bash
CLAIRE_ENVIRONMENT=development ./cb-manuscript up
CLAIRE_ENVIRONMENT=production ./cb-manuscript up
```

`./cb-manuscript dev <command>`는 development의 기존 호환 별칭이다. 프로세스 `CLAIRE_ENVIRONMENT=production`과 함께 사용하면 추측하지 않고 실패한다. Docker development는 현재 checkout에서 직접 실행하는 `uv run claire <command>`와 다른 환경이며, 별도의 project·데이터 경로를 사용한다.

### 기존 env 파일 마이그레이션 및 자동 백필

이 구조를 적용하기 전부터 `.env` 또는 `.env.dev`가 있더라도, `./cb-manuscript update` 또는 `./cb-manuscript install`, `./cb-manuscript init` 실행 시 누락된 신규 환경변수(예: `CB_LOG_DIR`, `CLAIRE_FQDN` 등)가 `.env.example` / `.env.dev.example`로부터 자동으로 안전하게 백필된다 (원칙: [`PRINCIPLES.md`](../PRINCIPLES.md) E1–E3).

이 과정은 기존 secret과 사용자가 설정한 값을 절대 덮어쓰지 않으며, 누락된 selector를 `.env=production`, `.env.dev=development`로 보충한다. The project has no time zone setting: `cb-manuscript` does not write `TZ`, and each container gets the fixed text `TZ: "UTC"` from the Compose files. An old `TZ=` line of an env file stays (principle E2), but it has no effect: `environment` of Compose has priority over `env_file` ([`TIME_AND_LOG_UNIFICATION_DESIGN.md`](../design/TIME_AND_LOG_UNIFICATION_DESIGN.md) Section 3.1). production `.env`에서는 `CLAIRE_FQDN`에 실제 외부 hostname(자리표시자 `claire.example.com` 금지)을 설정해야 `preflight`를 통과한다. CORS가 필요 없으면 `CLAIRE_CORS_ALLOWED_ORIGINS`는 생략하거나 빈 값으로 둔다.

`CB_API_BIND`는 Docker host가 게시할 정확한 IPv4 주소다. `0.0.0.0`, multicast, hostname과 IPv6는 사전 검사에서 거부한다. loopback은 안전한 초기값으로 허용하지만 다른 LAN 호스트에서 접근하려면 실제 고정 LAN IPv4로 변경해야 한다.

- development의 `CLAIRE_FQDN`은 `<CB_API_BIND>:<CB_API_PORT>`(또는 `.test` 개발 호스트명)와 authority가 같아야 한다.
- production은 `CLAIRE_FQDN`의 bare hostname(예: `claire.example.com`)을 기준으로 `https://<CLAIRE_FQDN>/`가 도출된다. TLS는 Claire Bible이 아닌 외부 reverse proxy가 종료한다.
- `CLAIRE_CORS_ALLOWED_ORIGINS`는 path와 wildcard가 없는 origin의 쉼표 목록이다. production에서는 `https` origin만 허용하며 빈 값은 same-origin 전용이다.
- 개인 지식베이스의 비인증 공개 여부는 웹/API 계층에서 `knowledge_bases.is_public`(v48)으로 제어하며, 숨김 문서(`hidden=1`) 및 비공개 KB는 익명 계층에서 404로 은닉된다.

Backfill and convergence details:

- **[code]** `ops/cb_manuscript.py::sync_environment_files` runs for `.env` with `.env.example`, and for `.env.dev` with `.env.dev.example` (or `.env.example` when the dev template is missing). `init`, `install`, and `update` call it.
- **[code]** `_sync_missing_env_keys` (`ops/cb_manuscript.py`) adds only keys that are not in the target file, copies the comment block above each key from the template, appends at the end of the file, and writes atomically with mode `0600`.
- **[code]** After the backfill, `ops/cb_manuscript.py::_ensure_environment_selector` ensures `CLAIRE_ENVIRONMENT` without mutating user secrets or existing `.env` entries.
- **[code]** `update` runs the backfill before its first Compose call, because the Compose files of a new revision can need a new key (`CB_LOG_DIR`).
- **[code]** Legacy Rauthy env tolerance (`ops/cb_manuscript.py::_notice_retired_rauthy_env`, `ops/cb_manuscript.py::_format_retired_env_notices`, `ops/cb_manuscript.py::RETIRED_RAUTHY_ENV_PREFIXES`, `ops/cb_manuscript.py::RETIRED_RAUTHY_ENV_EXACT`): `preflight` and `update` ignore retired `CB_RAUTHY*`, `CLAIRE_OAUTH_*`, `CLAIRE_ADMIN_BOOTSTRAP_*`, and `CLAIRE_AUTH_OIDC_ONLY` keys in `.env` and `.env.dev` without modifying the files. On `update`, all notices (retired env variables and backfilled env keys) are collected and printed again in a final `Notices` block after the post-update summary (`ops/cb_manuscript.py::_print_update_summary`), which also shows the revision change, web URL, and a deduplicated per-store database summary (`claire.db`, `auth.db`, `client.db`). Operators can remove or comment out retired keys explicitly with `./cb-manuscript env prune-retired` (`--dry-run`, `--comment`, `ops/cb_manuscript.py::command_env_prune_retired`).
- **[code]** Zero-lockout Rauthy retirement transition (`ops/cb_manuscript.py::_stop_current_project`, `ops/cb_manuscript.py::_transition`, `ops/cb_manuscript.py::_resume_after_failed_transition`, `src/claire/store/auth_db.py::retire_rauthy_auth_state`):
  - The Compose stack runs 7 production services (`api`, `bot`, `refresh`, `recover`, `expand`, `fedify`, `edge`) with Rauthy removed (`BO1`).
  - `_stop_current_project` queries containers by `com.docker.compose.project=<project>` label in addition to Compose services so an orphaned `rauthy` container stops cleanly before `claire migrate`. If migration fails, `_resume_after_failed_transition` restarts the previously stopped containers.
  - Inside `claire migrate`, `retire_rauthy_auth_state` idempotently removes `"rauthy"` from `data/auth/idp_providers.json`, clears `provider_id='rauthy'` rows from `auth.db`, revokes open `rauthy_admin_gates` rows, preserves `account_emails` and non-Rauthy OIDC links, and auto-generates a 24-character recovery password (printed once during `update`) for any active account lacking both a local password and another external OIDC identity (`BO8`). Existing `data/rauthy/` and `data/auth/rauthy/` directories stay untouched on disk as a cold archive.
  - A new server starts in network mode: the first `claire migrate` writes the mode ([ACCOUNTS.md](ACCOUNTS.md) §2.1), and a new production server needs `CLAIRE_USERCONTENT_FQDN`. The reverse proxy checklist of `_print_install_summary` lists the app host and each role host.
  - On fresh `ops/cb_manuscript.py::command_install`, `_print_install_summary` prints the one-time setup link of the first administrator. The operator opens the link in a browser and finishes the administrator setup on `/setup`. The link operates one time and is valid for one hour; `./cb-manuscript app setup-link` makes a new link ([ACCOUNTS.md](ACCOUNTS.md) §5.1).

`./cb-manuscript preflight` prints and verifies `CLAIRE_FQDN`, role hosts, `CLAIRE_TRUSTED_PROXIES` CIDRs, Docker Compose syntax, and `data/` permissions. In production it prints a warning when `CLAIRE_TRUSTED_PROXIES` is empty: behind the edge, all clients then share the address of the external reverse proxy for the sign-in failure limit and the other IP-keyed limits ([EXTERNAL_ACCESS.md](EXTERNAL_ACCESS.md)). The warning does not stop preflight and does not change `.env`.

### Log directory (`CB_LOG_DIR`)

All logs of the server are in one directory outside the data directory ([`TIME_AND_LOG_UNIFICATION_DESIGN.md`](../design/TIME_AND_LOG_UNIFICATION_DESIGN.md) Section 3.8). The env file gives the path: `CB_LOG_DIR=./var/log` in `.env.example`, `CB_LOG_DIR=./.dev/var/log` in `.env.dev.example`. The path has no default: without it, `cb-manuscript` stops and tells the operator to run `./cb-manuscript update`. `resolve_storage` resolves it with `CB_DATA_DIR` and `CB_PLUGINS_DIR`; it must not be the same as, or contain, or be in the data directory, the plugin folder, the backups directory, or the project plugin folder. Compose gets the absolute path.

| Subdirectory | Writer | Mount |
| :--- | :--- | :--- |
| `claire/` | Python services | The Claire services (`bot`, `api`, `refresh`, `recover`, `expand`) mount the whole directory at `/app/logs` and get `CLAIRE_LOG_DIR=/app/logs`. |
| `fedify/` | Fedify sidecar | `<log>/fedify` at `/logs`; the sidecar gets `CLAIRE_FEDIFY_LOG_FILE=/logs/fedify.log`. |
| `edge/` | nginx | `<log>/edge` at `/logs`. `ops/edge/nginx.conf` has a second `error_log /logs/error.log warn;`. The edge image has `/docker-entrypoint.d/40-claire-edge-log-day.sh`: each 60 seconds it compares the UTC date, and after 00:00 UTC it renames `error.log` to `error.log.<YYYY-MM-DD>` and runs `nginx -s reopen` (the user of the services, no root rights). At the start it gives an `error.log` of an earlier day the date of its modification time. |

- **[code]** `ops/cb_manuscript.py::_prepare_log_mounts` makes the directory and the three subdirectories listed in `src/claire/core/log_paths.py::LOG_SUBDIRS` (`claire`, `fedify`, `edge`; mode `0750`, owner `CB_UID:CB_GID` when `cb-manuscript` runs as root). `up`, `install`, `update`, and `restore` call it before Compose. Each mount has `create_host_path: false`.
- **[code]** Existing servers: `update` adds `CB_LOG_DIR` from the template, makes the directories while the services are stopped, and moves each file of `<CB_DATA_DIR>/logs/` to `<CB_LOG_DIR>/claire/` when the target does not have that name (`_move_old_log_files`). It then removes the empty `<CB_DATA_DIR>/logs/`. A file that has the same name as a file of the target stays in `<CB_DATA_DIR>/logs/`, and `update` tells its name. A second run gives the same result. The operator does nothing.
- `./cb-manuscript logs` adds `--timestamps` when the arguments do not have `--timestamps` or `-t`: each line then has the UTC time of the Docker record (`2026-11-30T13:36:43.367824847Z`), also the lines of a program that writes no time or no offset.

### Docker resource cleanup (`cb-manuscript clean`)

`ops/cb_manuscript.py::command_clean` removes only resources of the current Compose project (`runtime.project`, `CB_PROJECT_NAME`). Other projects on the same Docker host keep their containers, images, and caches.

- Legacy containers of exact names (`LEGACY_CONTAINERS`) and stopped containers of the project (`docker compose rm -f`).
- `clean`: `docker image prune -f --filter label=com.docker.compose.project=<project>` (dangling images of the project). `clean --all`: the same command with `-a` (all unused images of the project). Compose puts this label on each image that it builds. A dangling image from a rebuild keeps the label.
- Pulled base images (for example `python`, `nginx`, `denoland/deno`) have no project label and stay.
- Superseded build cache records of the project (`_clean_build_cache`). Each `update` builds new versions of the changed steps (`COPY src/`, `uv pip install`, `uv sync` after a lock change, and the steps after them). The old versions stay in the BuildKit cache, and the disk becomes full. The default builder shares one cache with all projects of the host, and `docker builder prune` has no project filter. Thus the command selects records one by one (`superseded_build_cache_records`):
  - The list comes from `docker system df -v --format '{{json .BuildCache}}'`: ID, parent, description, creation time, last use, in use, size.
  - A record belongs to the project when each record of its chain is a step (`RUN`, `COPY`, `ADD`, `WORKDIR`) or a `FROM` image of a Dockerfile of the repository (`git ls-files -- '*Dockerfile'`, `parse_dockerfile_steps`). The description of a step is `[stage n/m] COPY …` or `mount / from exec /bin/sh -c …`; the command removes the stage label before the comparison. A record without a description is a base image layer and does not decide.
  - A record is superseded when a newer record of the same step on the same parent exists, and no build used the record or one of its descendants after the newer record was made. BuildKit does not always update the last use of a parent on a cache hit, thus the last use is the latest time in the subtree.
  - The targets are the superseded records and their descendants. A record that is in use, that is not a project record, or that has a child that stays, stays. The latest record of each step stays, thus the next build uses the cache as before.
  - `docker builder prune` accepts one `id` filter for each call and does not remove a parent that has a child, or a record that backs an image. Thus the command makes one call for each record, children before parents, and then reads the list again to count the removed records. `--dry-run` prints the number and size of the targets.
  - Measurement on the production server (2026-12-10, before the first run): 175 records (8.64 GB), 115 targets (4.66 GB); one record of each of the 30 steps stays, also the ffmpeg build steps of `sidecar/media`, which the last update did not use.
- `update` does not run this cleanup. The operator runs `clean`.

### 개인 지식베이스 공개 설정 및 롤백

익명 공개 읽기 제어는 환경변수가 아니라 각 개인 지식베이스의 `knowledge_bases.is_public` 컬럼으로 관리한다([`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md) v48). 인증 전용으로 운영하려면 개인 KB의 공개 설정을 비공개(`is_public=0`)로 전환한다. reverse proxy의 `/search` per-IP 제한과 backend 방화벽은 별도로 유지한다.

### 업데이트 전 활성 적재 보호 (`cb-manuscript update`)

장시간 실행되는 비디오 STT 전사나 PDF 적재 도중 배포가 컨테이너를 중지(`stop_grace_period: 20s` 후 SIGKILL)하지 않도록, `cb-manuscript update`는 Docker 이미지 빌드 직후이자 기존 컨테이너 중지 직전에 데이터 디렉터리(`<CB_DATA_DIR>/active_jobs/*.json` 및 `active_ingest.json`)의 활성 적재 상태를 검사한다 (`ops/cb_manuscript.py`의 `list_active_ingests`·`_guard_active_ingests_before_restart`).

- `active`가 `true`이고 마지막 갱신(`updated_at`, 없으면 `started_at`)으로부터 1800초 이내인 작업만 활성으로 간주하며, 깨진 JSON·`active != true`·stale 항목은 무시하고 `job_id` 기준으로 중복을 제거한다.
- 활성 작업이 감지되면 각 작업의 제목/페이로드, 단계(`stage`), 상태 메시지(`msg`), 경과 시간을 출력한다.
- `--wait-ingest`를 주면 활성 작업이 끝날 때까지 `--wait-ingest-timeout`(기본 900초) 동안 진행 상태를 출력하며 대기한 뒤 재기동한다. 제한 시간을 넘기면 컨테이너를 건드리지 않고 종료 코드 `2`로 중단한다.
- `--force-restart`를 주면 활성 작업이 있어도 즉시 서비스 교체를 진행한다.
- 두 옵션 없이 활성 작업이 감지되면, 대화형 TTY에서는 대기(`w`), 즉시 재기동(`f`), 중단(`a`, 기본값)을 선택받고, 비대화형 stdin(`deploy.sh` SSH 실행 포함)이나 `--yes`/`-y`에서는 작업 강제 종료를 막기 위해 `--wait-ingest` 또는 `--force-restart` 안내와 함께 종료 코드 `2`로 안전하게 중단한다.

### 비디오 음성 전사 (STT) 운영 및 환경변수

웹 비디오(VMware Explore/Brightcove, YouTube 등)의 음성 전사(STT) 기능은 컨테이너에 내장된 `ffmpeg`와 `yt-dlp` 및 STT 프로바이더(`gemini`, 서버 관리자가 고른 음성 전사 모델)를 통해 동작한다.

* **`CLAIRE_ENABLE_VIDEO_TRANSCRIPTION=1` (기본값: 활성)**:
  * 비디오 URL 적재 시 내장 자막이 없으면 오디오 스트림을 추출하여 STT로 타임스탬프 자막을 생성한다.
  * `0`으로 설정 시 무거운 오디오 다운로드/STT를 건너뛰고 비디오 페이지의 메타데이터만 수집하여 경량 문서로 적재한다.
* **`CLAIRE_STT_PROVIDER=gemini` (또는 `STT_PROVIDER=gemini`)**:
  * `gemini`: Google GenAI SDK 기반 STT. 현재 프로덕션에 반영 가능한 유일한 외부 STT 프로바이더이다 (`GEMINI_API_KEY` 필요).
  * *참고: 다른 값(알 수 없는 프로바이더)을 설정하면 개발 환경에서는 `mock`으로 대체되고 운영 환경에서는 전사 시 실패한다.*
* **STT 모델**: 환경 변수가 없다. 서버 관리자가 `/admin/providers`의 음성 전사 탭(`providers.json`의 `stt.model`)에서 `gemini-transcribe-live-1`, `gemini-transcribe-1`, `gemini-3.5-transcribe` 중 하나를 고른다. 비우면 `gemini-transcribe-live-1`을 쓴다. 목록에 없는 값이 저장되어 있으면 STT는 준비되지 않은 상태로 표시되고 전사는 실패한다. 모델별 동작은 [INGESTION.md](INGESTION.md) §9.3에 있다.
* **`CLAIRE_VIDEO_CHUNK_DURATION_SEC=240`**:
  * `gemini-3.5-transcribe`: 분당 10K 입력 토큰(TPM) 한도를 준수하기 위해 단일 청크를 240초(4분, 약 6,000 토큰) 이하로 제한하고, 청크 간 최소 62초 페이싱을 적용한다.
  * `gemini-transcribe-live-1`: 청크 하나가 Live API 연결 하나이고, 연결은 10분에 끊기므로 청크를 540초 이하로 제한한다. 오디오를 실제 재생 속도로 보내며 연결은 동시에 3개까지 연다.
  * 429 응답 발생 시 API 응답 헤더의 `retryDelay`를 파싱하여 해당 시간 대기 후 최대 5회 자동 재시도.
* **`CLAIRE_VIDEO_CACHE_TTL_SEC=259200` (사흘 = 3일 보존)**:
  * 다운로드 후 STT 실패 시 대용량 오디오 미디어를 `data/cache/video/`에 3일간 자동 보존.
  * 재처리(`video-reprocess`) 실행 시 원격 다운로드를 생략하고 로컬 캐시를 즉시 재사용.
  * 1KB 미만의 손상/더미 파일은 자동 삭제되며, 캐시 STT 실패 시에도 손상 캐시를 즉시 삭제하고 원격 재다운로드로 자동 폴백.
* **비디오 재전사 실행 경로**:
  1. **CLI 실행**:
     ```bash
     ./cb-manuscript app video-reprocess --doc-id <doc_id> --apply
     ```
     터미널에서 단계별 진행 상황(`[원문 전체 재수집]`, `[오디오 변환]`, `[STT 청크 N/M 전사]`, `[LLM 요약 및 본문 렌더링]`)이 실시간 스트리밍 출력된다.
  2. **텔레그램 봇 실행**:
     - 텔레그램 봇 채팅방에 문서 공유 링크(`https://.../p?s=...`) 또는 `doc_id` 전송 후 **`[ 🌐 전체 원문 재수집 (전체 길이) ]`** 버튼 클릭.
     - 또는 `doc_id --refetch-full` 한 줄 메시지 전송으로 즉시 원스톱 백그라운드 재전사 실행.

## 배포된 앱의 one-off 명령

배포된 서버와 같은 설정·데이터로 앱 명령을 한 번 실행할 때 `cb-manuscript app`을 사용한다.

```bash
./cb-manuscript app doctor
./cb-manuscript app status
./cb-manuscript app stats
./cb-manuscript app security-audit --hours 24
./cb-manuscript app search "키워드"
./cb-manuscript app health
./cb-manuscript app queue status
./cb-manuscript app recover-run
./cb-manuscript app replay-failed
./cb-manuscript app --help
```

`app`에서 실행이 허용된 앱 명령은 인수와 종료 코드를 그대로 전달한다. `bot`, `serve-api`, `*-loop`처럼 계속 실행되는 서비스는 `app`으로 중복 기동하지 않고 Compose 수명주기에 맡긴다. 설치·업데이트·migration처럼 서비스 정지 순서가 필요한 작업도 해당 `cb-manuscript` 최상위 흐름을 사용한다.

모든 `app` 실행은 서버 잠금을 획득하므로 `install`, `update`, `up`, `down`, `restart`와 동시에 진행되지 않는다. 다음 작업은 일반 one-off가 아니므로 기본 차단된다.

- lifecycle: `migrate`
- Compose 관리 서비스: `bot`, `serve-api`, `recover-loop`, `refresh-loop`, `expand-loop`
- 파괴적·영속 유지보수: `reextract`, `dedup-merge --apply`, 적용 모드의 `recanonicalize`

구현 조사나 긴급 복구처럼 raw 앱 명령이 반드시 필요하면 명령 바로 뒤에 `--advanced`를 명시할 수 있다.

```bash
./cb-manuscript app --advanced <claire-command> [args...]
```

이는 차단만 해제하는 전문가용 탈출구다. 서버 잠금은 유지하지만 이미 실행 중인 서비스를 중지하지 않으며, migration 순서, 데이터 백업 또는 복구 가능성을 보장하지 않는다. 서버 백업·복원은 최상위 `backup`, `restore`만 사용한다.

## health의 두 의미

```bash
./cb-manuscript health
./cb-manuscript app health
```

- `cb-manuscript health`는 실행 중인 `api` 컨테이너에서 `claire liveness`를 호출한다. Read-only checks run once per unique physical knowledge database file (`claire.db`, reporting `kb_count` and `kb_ids`) and inspect `auth.db` and `client.db` when those files exist (never creating missing files). 출력에 `degraded` 진단이 있더라도 liveness 성공 여부에는 반영하지 않는다.
- `cb-manuscript app health`는 임시 컨테이너에서 전체 애플리케이션 health를 계산한다. 활성 테마별 DB·큐·inbox 진단과 전체 합계를 출력하며, 어느 DB라도 실패하거나 전체 합계가 `degraded`이면 종료 코드 1을 반환한다.[^multi-theme-operations]

따라서 배포 직후와 감시용 생존 확인에는 전자를, 누적 실패와 사람의 조치가 필요한 상태 진단에는 후자를 사용한다.

## 인박스 실패 복구 및 큐 운영 (`queue`, `recover-run`, `replay-failed`)

애플리케이션 상태 진단(`./cb-manuscript app health`)에서 `degraded: true`가 반환되는 주된 원인은 비동기 수신 인박스(`raw_inbox`)에 실패 항목(`error` 또는 `failed`)이 누적되었기 때문이다. 이를 점검하고 복구하는 표준 절차는 다음과 같다:

1. **큐 상태 점검**:
   ```bash
   ./cb-manuscript app queue status          # 세 큐(inbox, refresh, expand)의 상태 분포 및 오류 목록
   ./cb-manuscript app queue list inbox      # 수신 인박스 실패/에러 항목 상세 목록 조회
   ```
2. **실패 항목 복구**:
   - **자동 복구 도래분 처리 (`recover-run`)**: 지수 백오프(`next_retry_at`) 대기 시간이 지난 에러 항목을 순차적으로 1회 재처리한다.
     ```bash
     ./cb-manuscript app recover-run
     ```
   - **즉시 전량 재적재 (`replay-failed`)**: 백오프 대기 시간과 무관하게 실패 항목을 즉시 수동으로 재적재한다.
     ```bash
     ./cb-manuscript app replay-failed
     ./cb-manuscript app replay-failed --include-failed # 영구 실패 항목까지 포함
     ```
3. **복구 후 정상 상태 재확인**:
   ```bash
   ./cb-manuscript app health
   ```
   실패 항목이 정상 처리되면 `degraded: false`와 함께 종료 코드 0으로 복귀한다.

> [!CAUTION]
> **존재하지 않는 `repair` 커맨드와 실행 표면 주의**
> - `repair`라는 CLI 명령은 존재하지 않습니다. 인박스 실패 항목 처리는 **`./cb-manuscript app recover-run`** 또는 **`./cb-manuscript app replay-failed`**를 사용해야 하며, 지식그래프 참조 무결성 수복은 **`./cb-manuscript app doctor --heal`**을 사용합니다.
> - 호스트 OS에는 `claire` 바이너리가 직접 설치되어 있지 않으므로, 반드시 접두어 **`./cb-manuscript app`**을 붙여 실행해야 합니다 (`./cb-manuscript recover-run`은 유효하지 않은 최상위 명령어로 거부됩니다).

Telegram의 Support Bundle 생성은 Compose 내부 owner 인증 API로 위임한다. 공개 다운로드를 제공하는 API 프로세스가 아카이브 생성과 다운로드 레지스트리 검증을 함께 소유하며, 생성 직후 동일 조회 경로로 파일을 확인하지 못하면 URL을 반환하지 않는다. Docker 밖에서 내부 API URL이 없는 로컬 개발·CLI 실행만 같은 프로세스에서 직접 생성한다.

멀티 테마 모드의 설치·업데이트에서 실행되는 `claire migrate`는 활성 테마마다 `init_db`와 스키마 검증을 실행한다. v14부터 대상 파일은 모두 단일 DB(`data/claire.db`)다. 개별 실패는 모아서 출력하고, 하나라도 실패하면 서비스 기동 전 단계가 종료 코드 `1`로 중단된다. 단, 레거시 테마 DB 병합(`migrate_multi_db_to_single_db`)이 실패하면 경고 로그만 남고 `migrate`는 성공할 수 있다([THEMES.md](THEMES.md) §6). 스키마 버전과 `schema_lineage=claire-bible/common`을 함께 검증한다(현재 버전: [SCHEMA_VERSIONING.md](SCHEMA_VERSIONING.md)의 version 표). 폐기된 v12는 진단 데이터를 보존해 v11로 철회한 뒤 현재 버전으로 승격하며, 알 수 없는 v12 서명이나 외부 계보는 변경하지 않고 실패한다. `cb-manuscript backup`은 DB 버전과 계보를 manifest에 기록하며, `restore`는 미래 버전·외부 계보·계보 없는 현재 버전 백업을 서비스 중지 전에 거부한다. `recover-loop`, `refresh-loop`, `expand-loop`는 Compose singleton 구성을 유지하면서 매 cycle 활성 테마를 다시 읽고, 전역 batch 한도 안에서 시작 테마를 회전시킨다. 삭제된 테마 서비스 캐시는 제거되고 새 테마는 다음 cycle부터 편입되며, 한 테마의 큐 오류는 다른 테마 처리를 중단시키지 않는다. 자동 확장 적재 알림도 결과와 링크를 테마별로 구분한다.[^multi-theme-operations]

## 고급 Compose 탈출구

일반 운영 명령이 제공하지 않는 Compose 기능이 필요할 때만 다음 탈출구를 사용한다.

```bash
./cb-manuscript compose -- ps
./cb-manuscript compose -- config
```

이 경로도 올바른 env 파일과 Compose project를 선택하지만, `install`·`update`가 보장하는 작업 순서까지 대신 적용하지는 않는다. 서비스 기동·중지와 migration은 가능하면 전용 최상위 명령을 사용한다.

원격 `remote install/update`는 production 전용이다. `dev remote` 또는 프로세스 `CLAIRE_ENVIRONMENT=development`는 원격 접속 전에 실패하며, 허용된 배포는 로컬 `deploy.sh`와 원격 `cb-manuscript` 모두에 production 값을 명시적으로 전달한다. 기본 `DEPLOY_ENV_SYNC=if-missing`은 기존 원격 `.env`를 유지하므로 코드 update만으로 anonymous readonly가 켜지지 않는다. 원격 파일을 직접 수정하거나 `always` 동기화를 명시한 뒤 원격 `preflight` 출력으로 유효값을 확인한다.

## Fedify 사이드카(연합) 운영

연합 구현의 정본은 [FEDERATION.md](FEDERATION.md)다. FP1–FP4(탐색, 팔로워, 문서 발행, 연합 클라이언트·원격 읽기·노트·반응·인용·피드)까지 구현되어 있다([FEDERATION.md](FEDERATION.md) §1).

### 시작과 중지

1. 연합은 서버의 고유 기능이라 켜고 끄는 스위치가 없다. `fedify` 서비스는 다른 서비스와 함께 뜬다. 운영 환경에서는 `edge` 서비스가 항상 함께 떠서 단일 포트 `CB_API_BIND:CB_API_PORT`를 열고 `api`·`fedify`는 호스트 포트를 열지 않는다(예전 env 파일에 남아 있는 `CB_FEDERATION`·`CB_EDGE` 값은 읽지 않는다). 개발 스택(`docker-compose.dev.yml`)에서는 `edge` 없이 `CB_FEDIFY_PORT`(기본 `8791`)를 호스트에 열며, 이 포트는 `CB_API_PORT`나 역할 호스트 포트와 같을 수 없다.
2. `./cb-manuscript update`(새 서버는 `install`)를 실행한다. `cb-manuscript`는 기동과 마이그레이션 전에 `data/run/`(0770)과 `data/fedify/`(0700)를 만든다.
3. 서비스 키 `data/auth/fedify_service.key`는 `claire migrate`(`install`·`update`의 한 단계)가 만든다. 이 파일이 없으면 Compose가 `fedify` 컨테이너를 시작하지 못한다(`create_host_path: false`). 그래서 마이그레이션을 한 번도 하지 않은 데이터 디렉터리에서 `./cb-manuscript up`만 실행하면 실패한다.
4. 운영 환경에서는 `edge`가 네 연합 경로를 내부에서 분기하므로 외부 reverse proxy는 모든 요청을 `CB_API_BIND:CB_API_PORT` 단일 upstream으로만 보내면 된다([EXTERNAL_ACCESS.md](EXTERNAL_ACCESS.md)의 「edge 서비스와 Fedify 사이드카 경로」).
5. 준비 검사를 실행한다.

```bash
./cb-manuscript app server check --federation --json
```

6. 준비 검사는 관문이 아니라 상태 보고다. 통과하면 다른 서버가 이 서버의 액터에 닿을 수 있고, 따로 켜는 단계는 없다. 콘솔 화면 `/admin/federation`은 GF1–GF20 준비 검사, 사이드카 하트비트, 차단 도메인 목록을 보여 준다. 실패한 검사는 누가 응답했는지(사이드카, Claire, CDN, 중간 장비, 응답 없음)와 고칠 곳을 알려 준다([FEDERATION.md](FEDERATION.md) §7.2.1). 제품별 대응은 [EXTERNAL_ACCESS.md](EXTERNAL_ACCESS.md)의 「연합 준비 검사 실패 대응」에 있다.

프로필을 비공개로 바꾸면(`profile_public = 0`) 액터의 `discoverable`이 `false`로 갱신되고(`Update(Person)`) 공개 디렉터리(`/directory`) 노출, 네트워크 모드 `/sitemap.xml`의 개인 지식 베이스 포함, 검색 색인 허용(HTML `/@{username}/`·`/@{username}/kb`에 `noindex, nofollow` 부착)만 꺼지며, `/@{username}/` 해석·개인 지식 베이스 공개 여부(`is_public`이 별도 제어)·KB 문서 발행·지식 연합 제안·기여자 표시와 액터 자체는 멈추지 않는다([FEDERATION.md](FEDERATION.md) §3.1). 계정 하나의 연합을 멈추려면 계정을 정지하거나 삭제 예약을 시작해야 하며(액터 경로 404, §8.4), 서버 전체의 연합을 끄는 방법은 없다.

### 파일

| 경로 | 만드는 주체 | 내용 |
| :--- | :--- | :--- |
| `data/run/federation.sock` | `api` 프로세스 (기동할 때마다) | 내부 연합 API의 Unix 소켓, 권한 0660. 정상 종료 때 지우고, 남아 있던 소켓 파일은 다음 기동 때 교체한다 |
| `data/run/federation_heartbeat.json` | `api` 프로세스 | 사이드카가 마지막으로 보낸 heartbeat와 받은 시각. GF2·GF6이 읽는다. 120초보다 오래되면 검사 실패 |
| `data/auth/fedify_service.key` | `claire migrate` | 내부 연합 API 서명용 서비스 키, 32바이트, 권한 0600. `fedify` 컨테이너에는 이 파일 하나만 읽기 전용으로 마운트된다 |
| `data/auth/media_service.key` | `claire migrate` (`install`·`update`의 한 단계이므로 이전 버전 서버에도 자동으로 생긴다) | 미디어 데몬 요청 서명용 키, 32바이트, 권한 0600. `media` 컨테이너에는 이 파일 하나만 읽기 전용으로 마운트되며, 이 키로는 내부 연합 API에 서명할 수 없다 |
| `data/fedify/fedify.db` (`-wal`, `-shm`) | 사이드카 | Fedify 캐시와 메시지 큐, 권한 0600. Claire는 이 파일을 읽지 않는다 |
| `data/auth/auth.db`의 `actor_keys` | `api` 프로세스 (사이드카가 키를 처음 요청할 때) | 액터 키. 개인 키는 `master.key`로 암호화되어 있다 |
| `data/auth/master.key` | The first process that needs it (`SecretService`), when `CLAIRE_SECRET_KEY` is empty. `claire migrate` does not make it | 32 bytes, mode 0600. The api and the workers can start at the same time on a new data folder: the new key goes to a temporary file, and a hard link puts it at the path only when no file is there; a process that loses reads the key of the winner (fix of 2026-11-26: before it, two processes could each write a key, and then the actor keys of one of them could not be decrypted, GF12 `actor_keys_decrypt_failed`). |

서비스 키를 바꾸려면 파일을 지우고 `claire migrate`를 다시 실행한 뒤 `api`와 `fedify`를 재시작한다. 두 프로세스 모두 키를 메모리에 들고 있어서 재시작 전에는 새 키를 쓰지 않는다.

### 백업과 번들에서의 취급

코드에서 확인한 현재 동작이다. 연합 파일을 위한 전용 규칙은 없다.

- **서버 `backup`의 `data` component**: 제외 목록에 `run`, `fedify`, `auth/fedify_service.key`, `auth/media_service.key`가 들어 있다. 따라서 소켓과 하트비트 파일, `data/fedify/fedify.db`(대기 중인 전달의 개인 키가 들어 있는 비밀 저장소), 서비스 키는 backup에 들어가지 않는다. restore 뒤에는 `claire migrate`가 새 서비스 키를 만들고, `cb-manuscript`가 `data/run/`과 `data/fedify/`를 다시 만들며, 사이드카는 빈 DB로 시작한다. 큐에서 기다리던 전달은 사라진다.
- **사이드카 DB 유실 뒤 복구**: `data/fedify/fedify.db`가 없어지면 대기 중이던 전달이 사라진다. `./cb-manuscript app federation requeue --max-age-hours 72`로 대상 작업 수를 확인하고, `--apply`를 붙여 다시 전달하게 한다. 같은 활동 ID로 다시 보내므로 이미 받은 원격 서버에는 중복 객체가 생기지 않는다. 자동으로 실행되지 않는다([FEDERATION.md](FEDERATION.md) §7.4).
- **소켓 파일**: `data/run/`이 제외 목록에 있으므로 남아 있는 `federation.sock`은 backup을 막지 않는다.
- **Support Bundle**: 저장소 진단은 `data/` 아래에서 `auth`, `fedify`, `run` 디렉터리를 건너뛴다. 그래서 `fedify.db`와 서비스 키는 이 진단에 나오지 않는다.
- **계정 백업**(`data/account_backups/`): `auth.db`를 담지 않으므로 액터 키가 들어가지 않는다.

## 미디어 저장소 (로컬 · 오브젝트 스토리지)

설계: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) §9.1.1–§9.3 (FP4-1). 구현: `src/claire/store/media.py`, `src/claire/store/media_storage.py`, `src/claire/api/accounts_routes/storage.py`.

- **기본값은 로컬 저장소**이고 설정이 필요 없다. 미디어는 `data/media`와 `data/images`에 있고 데이터 디렉터리 백업에 들어간다.
- **S3 호환 오브젝트 스토리지**는 선택이다. 시험과 문서의 기준 서버는 Garage다. 쓰는 연산은 `PutObject`, `GetObject`(`Range`), `HeadObject`, `DeleteObject`이고 경로 방식 주소(`{endpoint}/{bucket}/{key}`)와 SigV4를 쓴다. 다른 S3 호환 서버는 이 연산을 주면 동작하지만 시험하지 않았다.
- **버킷과 키는 운영자가 스토리지 서버에서 먼저 만든다.** Claire는 버킷을 만들지 않는다.
- **설정 위치**: 관리자 콘솔 `/admin/storage`(방식, 엔드포인트, 버킷, 리전, 액세스 키, 시크릿 키, 선택 공개 URL 기준 주소). 시크릿 키는 암호화해 저장하고 다시 보여 주지 않는다. 저장소를 정하는 환경 변수는 없다. 이전 판의 `CLAIRE_MEDIA_S3_*`는 관리자 설정을 한 번도 저장하지 않은 설치에서 기동 때 한 번 관리자 설정으로 옮겨지고, 그 뒤에는 읽지 않으므로 지워도 된다.
- **적용 시점**: 설정 변경은 `api` 프로세스를 다음에 시작할 때 적용된다. 스토리지 서버에 닿지 못해도 프로세스는 시작한다.
- **연결 시험**: 콘솔의 "연결 시험"은 시험 객체 하나를 쓰고, 바이트 범위로 읽고, 메타데이터를 조회하고, 지운 뒤 처음 실패한 연산을 알려 준다. 방식이 로컬이어도 저장된 필드로 시험할 수 있으므로, 전환 전에 먼저 시험한다.
- **읽기 순서**: 오브젝트 스토리지를 쓰는 동안 버킷에 없는 키는 로컬 저장소에서 읽는다. 그래서 이관이 끝나기 전에도 미디어가 빠지지 않는다. 스토리지 서버에 닿지 못할 때 로컬에도 없는 키는 media 호스트가 503으로 답한다.
- **객체 키**는 `[A-Za-z0-9/_.-]`만 쓴다(`remote/{url_hash}`, `images/{doc_id}_{i}{ext}`). 다른 문자가 있는 키는 요청을 보내기 전에 거부한다.

이관 순서:

```bash
claire media migrate --to object-storage            # 모의 실행: 올릴 파일 수만 센다
claire media migrate --to object-storage --apply    # 복사: 올리고, 다시 읽어 SHA-256을 비교한다
claire media migrate --to object-storage --apply --delete-source   # 모두 통과한 뒤 로컬 파일 삭제
```

- 명령은 다시 실행할 수 있다. 같은 해시로 버킷에 있는 파일은 건너뛴다. 콘솔 `/admin/storage`는 `--apply`로 실행한 마지막 결과를 보여 주고, 이관을 시작하지는 않는다.
- `--delete-source`는 media 호스트(`CLAIRE_MEDIA_FQDN`)가 없으면 거부한다. media 호스트가 없으면 앱 경로 `/image`가 로컬 디스크만 읽기 때문이다.
- **백업**: 데이터 디렉터리 백업(`./cb-manuscript backup`)은 버킷을 복사하지 않는다. 버킷은 스토리지 서버의 방법으로 따로 백업한다.
- **되돌리기**: 방식을 로컬로 되돌릴 수 있다. 버킷의 미디어는 그대로 남고, 로컬에 없는 파일은 더 이상 읽히지 않으므로 `--delete-source`를 쓴 뒤에는 되돌리기 전에 버킷의 객체를 `data/media`·`data/images`로 내려받아야 한다.
- **현재 한계**: 적재 과정이 받는 문서 이미지는 방식과 무관하게 계속 `data/images`에 쓴다. 오브젝트 스토리지를 쓰는 동안에는 이관 명령을 다시 실행해 버킷으로 옮긴다. 공개 URL 기준 주소는 저장만 하고, 공개 테마 미디어를 그 주소로 직접 내보내는 동작은 아직 없다.

## 백업과 복원

```bash
# data 폴더 산출물
./cb-manuscript backup

# 단일 archive 파일
./cb-manuscript backup --format archive

# component 선택
./cb-manuscript backup --component data

# The log directory (CB_LOG_DIR) as the separate component logs
./cb-manuscript backup --with-logs

# 파일 또는 폴더 자동 판별
./cb-manuscript restore backups/cb-20261130T130433Z --yes
./cb-manuscript restore backups/cb-20261130T130433Z.tar.gz --component data --yes
```

The name of a new backup is a UTC stamp with the zone mark: `backups/cb-YYYYMMDDTHHMMSSZ/` or `backups/cb-YYYYMMDDTHHMMSSZ.tar.gz` (`ops/cb_manuscript.py::_backup_id`, `_utc_file_stamp`). The `created_at` of the manifest is a TR1 text (`2026-11-30T13:04:33.215Z`). 초 단위 ID마다 파일과 폴더를 하나의 slot으로 간주한다. `BACKUP_ID_RE` also accepts the old forms `cb-YYYYMMDD-HHMMSS` (clock of the host, no zone mark) and `cb-YYYYMMDD` for the restore of existing backups; a new backup does not use them. 기존 backup이 있으면 중단하며, 명시적인 `--replace`만 검증된 새 산출물로 교체한다. 자동 prune이나 보존 개수 정책은 두지 않는다.

기본 component는 `data`다. (과거 호환 옵션인 `vault`는 서브시스템 영구 제거로 인해 비활성화됨). component `plugins`는 서버 관리자의 플러그인 폴더(`CB_PLUGINS_DIR`, 기본 `./var/plugins`)다. 데이터만 복원하면 켜 둔 플러그인이 `removed`가 되므로 함께 백업한다([INGESTION.md](INGESTION.md) §2.2). `data`의 기존 `backups`, `offsite-backups`, 내부 `checkpoints`는 재귀 backup에서 제외한다. `.env`는 secret과 호스트 경로가 섞여 있으므로 v1 산출물에 포함하지 않는다. 재해 복구 전에 대상 호스트의 `.env`를 별도로 준비해야 한다.

A backup does not include the log directory (`CB_LOG_DIR`). The option `--with-logs` adds it as the separate component `logs`; `--component` takes only `data` and `plugins`. No automatic backup of the logs exists. The restore of a backup with `logs` puts back each log file that the log directory does not have; a current file with the same name stays as it is, because it has the lines that were written after the backup (`_restore_log_files`). `restore --component logs` restores only the logs.

backup은 현재 project와 exact-name legacy writer를 모두 중지하고 SQLite를 일관된 단일 파일로 snapshot한 뒤 전체 파일을 복사한다. manifest는 component, source revision, DB schema, 파일 크기와 SHA-256을 기록한다. hash는 우발적 손상·단순 변조 탐지이며 서명이나 악의적 재작성 방지는 아니다. When `ops/cb_manuscript.py::command_restore` reads a pre-retirement backup archive that contains a legacy `rauthy` component, it prints an informational notice, ignores the `rauthy` snapshot, and runs `claire migrate` (`retire_rauthy_auth_state`) so the restored server converges cleanly without Rauthy (`BO8`).

restore는 archive traversal, link·특수 파일, manifest 밖의 파일, hash·DB 오류, profile/project 불일치를 writer 정지 전에 거부한다. 승인된 component는 같은 filesystem의 sibling staging에서 준비하고 기존 경로와 교체한다. data 복원에는 현재 이미지의 migration을 적용한다. writer 재개와 liveness까지 실패하면 component 교체를 역순으로 rollback하고 이전 실행 상태만 재개한다. rollback 자체가 실패하면 writer를 중지하고 `.cb-manuscript/restore-transaction.json`을 남겨 수동 복구 경로를 보존한다.

`backups/`는 Git, Docker build context와 원격 `rsync --delete`에서 모두 제외한다. 운영 backup을 컨테이너 내부 `claire` 명령으로 만들거나 복원하지 않는다.

## 계정 백업과 계정 기능

계정 소유자는 WebUI에서 자기 계정의 텔레그램 봇(`/account/telegram`), 서포트·데이터 번들(`/support/bundles`, 관리자는 같은 화면에서 서버 서포트 번들도 만든다), 계정 백업과 자동 백업 주기(`/account/backups`)를 관리한다. 계정 백업은 `data/account_backups/<account_id>/`에 저장되며 서버 `backup`의 `data` component에 포함된다. 계정 백업 복원은 운영자만 `/admin/backups`에서 한다. 복원 전에 지식 DB checkpoint를 `data/checkpoints/`에 만든다. 서버 전체 백업·복원은 계속 `backup`, `restore`를 쓴다.

`bot` 서비스는 이제 항상 실행된다. `TELEGRAM_BOT_TOKEN`(서버 봇, 관리자 계정)과 계정이 등록한 봇을 함께 돌리고, 등록된 봇이 없으면 대기한다. 현재 동작은 [ACCOUNTS.md](ACCOUNTS.md) §14, 설계 원칙은 [PER_ACCOUNT_FEATURES_DESIGN.md](../design/PER_ACCOUNT_FEATURES_DESIGN.md)에 있다.

## 참고문헌

[^multi-theme-operations]: Claire Bible 멀티 테마 운영 data-plane 구현 근거: [`src/claire/store/knowledge_base.py`](../../src/claire/store/knowledge_base.py), [`src/claire/ops/health.py`](../../src/claire/ops/health.py), [`src/claire/cli.py`](../../src/claire/cli.py), [`tests/test_health.py`](../../tests/test_health.py), [`tests/test_migrate.py`](../../tests/test_migrate.py), [`tests/test_multi_theme_workers.py`](../../tests/test_multi_theme_workers.py) (2026-09-11 확인).

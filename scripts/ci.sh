#!/usr/bin/env bash
# Claire Bible CI — 배포/커밋 전 자동 검증. deploy.sh 가 배포 전 게이트로 호출하고,
# 수동으로도 `bash ./scripts/ci.sh` 로 돌린다.
#
# 다섯 가지를 본다:
#  1) 운영 셸/Python 진입점의 기본 구문
#  2) 운영·개발 Compose 모델
#  3) uv.lock 이 pyproject 와 동기인가 — 컨테이너는 `uv sync --frozen` 으로 lock 기준
#     설치하므로, deps 를 pyproject 에만 추가하고 lock 을 안 하면 "로컬은 통과인데
#     컨테이너는 무한재시작" 사고가 난다(실제 겪음). 이 검사가 그걸 미리 잡는다.
#  4) 타입 검사(ty) — ty-baseline.json 에 없는 새 진단이 있으면 실패한다.
#  5) 전체 테스트.
set -euo pipefail
cd "$(dirname "$0")/.."
pytest_skip=()

# Temporary files of the tests go to a directory on disk, not to /tmp. On many hosts /tmp is a small tmpfs in RAM, and the test runs fill it (pytest keeps the directories of earlier runs). When /tmp is full, SQLite fails and the failures look like code errors. Each run gets a new directory, and the run deletes it at exit.
# The path must stay short: some tests open a Unix socket in their temporary directory, and a socket path has a limit of 108 bytes (AF_UNIX path too long). /var/tmp is on disk and has a short path.
ci_tmp="$(mktemp -d /var/tmp/cbci.XXXXXX)"
trap 'rm -rf "${ci_tmp:?}"' EXIT
export TMPDIR="$ci_tmp"

echo "[ci] 1/5 진입점 구문 검사"
bash -n cb-manuscript deploy.sh scripts/ci.sh scripts/install_biome.sh
python3 -m py_compile ops/cb_manuscript.py
# The Dockerfile gives the Python version of the container image (FROM python:X.Y.Z-slim). The syntax check and the tests below use exactly this version, not the Python of the host: a different Python can accept syntax that the image rejects, and the api container then restarts without end.
image_python="$(sed -nE 's/^FROM python:([0-9]+\.[0-9]+(\.[0-9]+)?).*/\1/p' Dockerfile | head -n 1)"
[ -n "$image_python" ] || { echo "CI Error: no Python version in the FROM line of Dockerfile"; exit 1; }
uv run --no-project --python "$image_python" python -I -c '
import pathlib, sys
errors = 0
for root in ("src", "ops", "scripts"):
    for path in sorted(pathlib.Path(root).rglob("*.py")):
        try:
            compile(path.read_text(encoding="utf-8"), str(path), "exec")
        except SyntaxError as exc:
            errors += 1
            print(f"CI Error: Python {sys.version.split()[0]} syntax: {path}:{exc.lineno}: {exc.msg}")
sys.exit(1 if errors else 0)
'

echo "[ci] 2/5 Compose 운영·개발 설정 및 볼륨 무결성 검사"
CB_ENV_FILE=.env.example CB_EDGE_APP_HOST=claire.example.com \
  docker compose --env-file .env.example -f docker-compose.yml config --quiet
CB_ENV_FILE=.env.example CB_DEV_ENV_FILE=.env.dev.example \
  docker compose --env-file .env.example --env-file .env.dev.example \
    -f docker-compose.yml -f docker-compose.dev.yml config --quiet

# Volume specification assertions: /host-bin and /extra-certs must be present; Ubuntu system paths must not regress
grep -q '/host-bin:ro' docker-compose.yml || { echo "CI Error: /host-bin:ro volume missing in docker-compose.yml"; exit 1; }
grep -q '/host-bin:ro' docker-compose.dev.yml || { echo "CI Error: /host-bin:ro volume missing in docker-compose.dev.yml"; exit 1; }
grep -q '/extra-certs:ro' docker-compose.yml || { echo "CI Error: /extra-certs:ro volume missing in docker-compose.yml"; exit 1; }
grep -q '/extra-certs:ro' docker-compose.dev.yml || { echo "CI Error: /extra-certs:ro volume missing in docker-compose.dev.yml"; exit 1; }
# The project has no time zone setting (docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.1): no Compose file reads TZ from the environment. Each service has the fixed text TZ: "UTC".
tz_compose_files="$(grep -l '\${TZ' docker-compose*.yml ops/dev/devnet/*.yml 2>/dev/null || true)"
if [ -n "$tz_compose_files" ]; then
  echo "CI Error: a Compose file reads \${TZ: $tz_compose_files. Use TZ: \"UTC\"."
  exit 1
fi
if grep -Eq '^[[:space:]]*-[[:space:]]*/etc/(ssl/certs|ca-certificates|localtime)' docker-compose.yml docker-compose.dev.yml; then
  echo "CI Error: Host Ubuntu system paths must not be mounted in docker-compose files"
  exit 1
fi

# Fedify sidecar mount assertions: the service has no profile (it starts with the other services), mounts the service key file, and does not mount data/auth as a directory, the complete data directory, or the Claire database.
for compose_file in docker-compose.yml docker-compose.dev.yml; do
  fedify_block="$(awk '/^  fedify:[[:space:]]*$/ {found=1; next} found && /^  [^[:space:]#]/ {found=0} found' "$compose_file")"
  [ -n "$fedify_block" ] || { echo "CI Error: service fedify missing in $compose_file"; exit 1; }
  grep -q 'auth/fedify_service\.key' <<<"$fedify_block" || { echo "CI Error: fedify must mount the service key file in $compose_file"; exit 1; }
  if grep -Eq 'claire\.db|/app/data|/auth/?"?[[:space:]]*$|/auth/?:|(CB_DATA_DIR[^}]*\}|/data)/?"?[[:space:]]*$' <<<"$fedify_block"; then
    echo "CI Error: fedify must not mount data/auth as a directory, the data directory, or claire.db in $compose_file"
    exit 1
  fi
done
prod_services="$(CB_ENV_FILE=.env.example CB_EDGE_APP_HOST=claire.example.com docker compose --env-file .env.example -f docker-compose.yml config --services)"
if ! grep -qx fedify <<<"$prod_services"; then
  echo "CI Error: service fedify must start with the other services (federation has no switch)"
  exit 1
fi
if ! grep -qx edge <<<"$prod_services"; then
  echo "CI Error: service edge must start with the other services in production"
  exit 1
fi
dev_services="$(CB_ENV_FILE=.env.example CB_DEV_ENV_FILE=.env.dev.example docker compose --env-file .env.example --env-file .env.dev.example -f docker-compose.yml -f docker-compose.dev.yml config --services)"
if grep -qx edge <<<"$dev_services"; then
  echo "CI Error: service edge must not start in development"
  exit 1
fi

# Sidecar tests run only when deno is installed. tests/test_fedify_sidecar.py has the same condition.
if command -v deno >/dev/null 2>&1; then
  echo "[ci] 2/5 Fedify sidecar tests (deno task test)"
  (cd sidecar/fedify && deno cache --frozen src/main.ts && deno task test)
  # pytest runs the same Deno tests in this test. They passed above, so pytest does not run them again.
  pytest_skip=(--deselect tests/test_fedify_sidecar.py::test_sidecar_deno_tests_pass)
else
  echo "[ci] 2/5 Fedify sidecar tests skipped: deno is not installed"
fi

biome_bin=""
if command -v biome >/dev/null 2>&1; then
  biome_bin="biome"
elif [ -x "./.tools/biome" ]; then
  biome_bin="./.tools/biome"
fi
if [ -n "$biome_bin" ]; then
  echo "[ci] 2/5 프론트엔드 정적 린트 (Biome)"
  "$biome_bin" lint src/bible/static/js src/bible/static/css
elif [ "${CB_REQUIRE_BIOME:-0}" = "1" ]; then
  echo "CI Error: biome is required (CB_REQUIRE_BIOME=1). Install with: bash scripts/install_biome.sh"
  exit 1
else
  echo "[ci] 2/5 프론트엔드 정적 린트 skipped: biome is not installed (run: bash scripts/install_biome.sh)"
fi

echo "[ci] 3/5 uv.lock 일관성 검사 (pyproject 와 동기인지)"
uv lock --check

# The type check and the tests use the Python version and the extras of the container image (Dockerfile: FROM python:X.Y.Z-slim, uv sync --extra stealth --extra audio --extra ko). Some modules exist only with these extras (curl-cffi, patchright, numpy from kiwipiepy). --exact removes packages that the lock file does not have, so a package that was installed by hand cannot make a test pass. A local .venv with a different Python hides errors that only the Python of the image has.
ci_env=(uv run --exact --python "$image_python" --extra dev --extra stealth --extra audio --extra ko)

echo "[ci] 4/5 타입 검사 (ty)"
# ty reads its configuration from pyproject.toml ([tool.ty]). ty-baseline.json records the diagnostics that existed when the check started; a diagnostic that is not in the file fails this step. The result depends on the installed packages, so write the file again only in this environment: "${ci_env[@]}" ty check --update-baseline
"${ci_env[@]}" ty check --output-format concise

echo "[ci] 5/5 테스트"
# Fast feedback: the tests run in parallel on all CPUs (pytest-xdist), the tests that failed in the last run go first (--ff), and the run stops after 10 failures (--maxfail). A test that runs longer than 180 seconds fails with its stack (--timeout), so a test that hangs cannot stop the run without end. One cause (for example a full disk) often fails many tests, and a full run then only adds time. --basetemp keeps the directory path short (see TMPDIR above). The 10 slowest tests are shown at the end.
PYTHONPATH=. "${ci_env[@]}" pytest -q -n auto --ff --maxfail=10 --timeout=180 --basetemp="$ci_tmp/p" --durations=10 "${pytest_skip[@]}"

echo "[ci] ✅ 통과"

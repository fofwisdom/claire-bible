"""Static and integration contract tests for Docker Compose mounts and container isolation.

These tests ensure that:
1. Optional host tools (/host-bin) stay connected read-only, and no host CLI credentials are mounted.
2. Custom CA certificate mounting (/extra-certs) is strictly preserved.
3. Host-specific Ubuntu system paths (/etc/ssl/certs, /etc/localtime, etc.) do NOT regress.
4. Dockerfile environment (PATH with /host-bin, gosu installation) is strictly enforced.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_docker_compose_mounts_host_bin():
    """Verify /host-bin:ro is mounted in both production and development Compose configs."""
    prod_compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    dev_compose = (REPO_ROOT / "docker-compose.dev.yml").read_text(encoding="utf-8")

    assert "/host-bin:ro" in prod_compose, "docker-compose.yml must mount host binaries at /host-bin:ro"
    assert "/host-bin:ro" in dev_compose, "docker-compose.dev.yml must mount host binaries at /host-bin:ro"


def test_docker_compose_mounts_no_host_cli_credentials():
    """The host-cli providers are retired (AED8): the containers get no login directory of a host CLI."""
    prod_compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    dev_compose = (REPO_ROOT / "docker-compose.dev.yml").read_text(encoding="utf-8")
    entrypoint = (REPO_ROOT / "scripts" / "docker-entrypoint.sh").read_text(encoding="utf-8")

    for text in ("/root/.gemini", "/root/.codex", "CB_GEMINI_DIR", "CB_CODEX_DIR"):
        assert text not in prod_compose, f"docker-compose.yml must not mount {text}"
        assert text not in dev_compose, f"docker-compose.dev.yml must not mount {text}"
        assert text not in entrypoint


def test_docker_compose_mounts_custom_ca():
    """Verify /extra-certs:ro is mounted for custom/private CA trust injection."""
    prod_compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    dev_compose = (REPO_ROOT / "docker-compose.dev.yml").read_text(encoding="utf-8")

    assert "/extra-certs:ro" in prod_compose, "docker-compose.yml must mount custom certs at /extra-certs:ro"
    assert "/extra-certs:ro" in dev_compose, "docker-compose.dev.yml must mount custom certs at /extra-certs:ro"


def test_docker_compose_no_ubuntu_system_mounts():
    """Ensure host Ubuntu system paths are NOT mounted (preventing certificate shadowing)."""
    prod_compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    dev_compose = (REPO_ROOT / "docker-compose.dev.yml").read_text(encoding="utf-8")

    forbidden_patterns = [
        r"- /etc/ssl/certs",
        r"- /etc/ca-certificates",
        r"- /usr/local/share/ca-certificates",
        r"- /etc/localtime",
    ]

    for pat in forbidden_patterns:
        assert not re.search(pat, prod_compose), f"docker-compose.yml must not mount host system path matching {pat}"
        assert not re.search(pat, dev_compose), f"docker-compose.dev.yml must not mount host system path matching {pat}"


def test_dockerfile_path_contains_host_bin():
    """Verify Dockerfile PATH places /host-bin after $PATH so host tools do not hide image tools."""
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    match = re.search(r'PATH="([^"]*)"', dockerfile)
    assert match is not None, "Dockerfile must define PATH"
    entries = match.group(1).split(":")
    assert "/app/.venv/bin" in entries
    assert "$PATH" in entries
    assert "/host-bin" in entries
    assert entries.index("$PATH") < entries.index("/host-bin"), "Dockerfile PATH must place /host-bin after $PATH"


def test_dockerfile_installs_gosu():
    """Verify Dockerfile installs gosu for privilege drop."""
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "gosu" in dockerfile, "Dockerfile must install gosu package"


def test_docker_entrypoint_privilege_drop():
    """Verify entrypoint script includes CA update and gosu privilege drop."""
    entrypoint = (REPO_ROOT / "scripts" / "docker-entrypoint.sh").read_text(encoding="utf-8")
    assert "update-ca-certificates" in entrypoint, "docker-entrypoint.sh must update CA certificates"
    assert "gosu" in entrypoint, "docker-entrypoint.sh must use gosu for privilege drop"
    assert "CB_UID" in entrypoint, "docker-entrypoint.sh must support CB_UID"
    assert "CB_GID" in entrypoint, "docker-entrypoint.sh must support CB_GID"


def test_ci_script_volume_assertions():
    """Verify scripts/ci.sh validates /host-bin:ro, /extra-certs:ro and bans host Ubuntu paths."""
    ci_script = (REPO_ROOT / "scripts" / "ci.sh").read_text(encoding="utf-8")
    assert "grep -q '/host-bin:ro' docker-compose.yml" in ci_script
    assert "grep -q '/host-bin:ro' docker-compose.dev.yml" in ci_script
    assert "grep -q '/extra-certs:ro' docker-compose.yml" in ci_script
    assert "grep -q '/extra-certs:ro' docker-compose.dev.yml" in ci_script
    assert "Host Ubuntu system paths must not be mounted" in ci_script


def test_preflight_does_not_check_host_cli_binaries(tmp_path):
    """The host-cli providers are retired (AED8). An old CLAIRE_PROVIDER=antigravity does not make the preflight look for agy or for a /host-bin mount."""
    import subprocess
    from unittest.mock import patch

    import ops.cb_manuscript as cb

    env_content = (
        "CLAIRE_ENVIRONMENT=production\n"
        "CB_API_BIND=127.0.0.1\n"
        "CB_LOG_DIR=./var/log\n"
        "CLAIRE_FQDN=localhost\n"
        "CLAIRE_PROVIDER=antigravity\n"
        "CLAIRE_AGY_BIN=nonexistent_agy\n"
        "CLAIRE_INJECT_TOKEN=" + "a" * 32 + "\n"
    )
    (tmp_path / ".env").write_text(env_content, encoding="utf-8")
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    (tmp_path / "certs").mkdir()
    (tmp_path / "vault").mkdir()
    (tmp_path / "data").mkdir()
    # A server that has a database: the check of a new server (usercontent host) does not apply.
    (tmp_path / "data" / "claire.db").write_bytes(b"")

    runtime = cb.load_runtime(cb.Layout(tmp_path))
    with patch.object(cb.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)):
        assert cb.command_preflight(runtime) == 0


_ENTRYPOINT_SHIMS = {
    # A small account database in two files, with the format of /etc/passwd and /etc/group.
    "getent": '''#!/usr/bin/env bash
file="$FAKE_DB/$1"
awk -F: -v key="$2" '$1 == key || $3 == key { print; found = 1 } END { exit found ? 0 : 2 }' "$file"
''',
    "groupmod": '''#!/usr/bin/env bash
echo "groupmod $*" >> "$FAKE_DB/calls"
[ "$1" = "-g" ] || exit 2
awk -F: -v OFS=: -v gid="$2" -v name="$3" '$1 == name { $3 = gid } { print }' "$FAKE_DB/group" > "$FAKE_DB/group.new" && mv "$FAKE_DB/group.new" "$FAKE_DB/group"
''',
    "usermod": '''#!/usr/bin/env bash
echo "usermod $*" >> "$FAKE_DB/calls"
[ "$1" = "-u" ] && [ "$3" = "-g" ] || exit 2
awk -F: -v OFS=: -v uid="$2" -v gid="$4" -v name="$5" '$1 == name { $3 = uid; $4 = gid } { print }' "$FAKE_DB/passwd" > "$FAKE_DB/passwd.new" && mv "$FAKE_DB/passwd.new" "$FAKE_DB/passwd"
''',
    # The image always has the name `claire`: a second account with that name cannot be made.
    "groupadd": '#!/usr/bin/env bash\necho "groupadd $*" >> "$FAKE_DB/calls"\nexit 9\n',
    "useradd": '#!/usr/bin/env bash\necho "useradd $*" >> "$FAKE_DB/calls"\nexit 9\n',
    "mkdir": '#!/usr/bin/env bash\nfor arg in "$@"; do [ -n "$arg" ] || { echo "mkdir: cannot create directory \'\'" >&2; exit 1; }; done\n',
    "chown": "#!/usr/bin/env bash\nexit 0\n",
    "gosu": '#!/usr/bin/env bash\necho "gosu $* HOME=$HOME"\n',
}


def _run_entrypoint(tmp_path: Path, uid: str, gid: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run scripts/docker-entrypoint.sh with fake account commands. The account database has the user and the group `claire` with the ID 1000, as the image has."""
    shims = tmp_path / "bin"
    shims.mkdir()
    for name, body in _ENTRYPOINT_SHIMS.items():
        path = shims / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
    fake_db = tmp_path / "db"
    fake_db.mkdir()
    (fake_db / "passwd").write_text("root:x:0:0:root:/root:/bin/bash\nwww-data:x:33:33:www-data:/var/www:/usr/sbin/nologin\nclaire:x:1000:1000::/home/claire:/bin/bash\n", encoding="utf-8")
    (fake_db / "group").write_text("root:x:0:\nwww-data:x:33:\nclaire:x:1000:\n", encoding="utf-8")
    (fake_db / "calls").write_text("", encoding="utf-8")
    env = {"PATH": f"{shims}:{os.environ['PATH']}", "FAKE_DB": str(fake_db), "CB_UID": uid, "CB_GID": gid}
    result = subprocess.run(["bash", str(REPO_ROOT / "scripts" / "docker-entrypoint.sh"), "claire", "migrate"], env=env, capture_output=True, text=True, timeout=30)
    return result, (fake_db / "calls").read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(
    ("uid", "gid", "calls"),
    [
        # The host user of the image default: no account change.
        ("1000", "1000", []),
        # A host user with a different ID (the first production deployment, 2026-12-07): the account `claire` gets that ID.
        ("1001", "1001", ["groupmod -g 1001 claire", "usermod -u 1001 -g 1001 claire"]),
        ("1001", "1000", ["usermod -u 1001 -g 1000 claire"]),
        ("1000", "1001", ["groupmod -g 1001 claire"]),
    ],
)
def test_docker_entrypoint_starts_the_command_for_each_host_user_id(tmp_path, uid, gid, calls):
    result, made = _run_entrypoint(tmp_path, uid, gid)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"gosu {uid}:{gid} claire migrate HOME=/home/claire"
    assert made == calls


def test_docker_entrypoint_uses_the_home_of_an_account_that_has_the_host_user_id(tmp_path):
    result, made = _run_entrypoint(tmp_path, "33", "33")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "gosu 33:33 claire migrate HOME=/var/www"
    assert made == []

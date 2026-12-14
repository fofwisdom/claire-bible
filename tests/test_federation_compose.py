"""Contract tests for the deployment wiring of the Fedify sidecar (federation design, Sections 4.2 and 6.1).

The static tests read the Compose files, the sidecar Dockerfile, and the license table. The Compose model tests call `docker compose config` and are skipped when Docker is not installed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SIDECAR_DIR = REPO_ROOT / "sidecar" / "fedify"
DOCKER = shutil.which("docker")
PERMITTED_LICENSES = re.compile(r"^(MIT|Apache-2\.0|ISC|BSD-[23]-Clause|0BSD)$")


def _fedify_block(name: str) -> str:
    """Return the lines of the service `fedify` in one Compose file, without the comments above the service key."""
    lines: list[str] = []
    found = False
    for line in (REPO_ROOT / name).read_text(encoding="utf-8").splitlines():
        if re.fullmatch(r"  fedify:\s*", line):
            found = True
            continue
        if found and re.match(r"  [^\s#]", line):
            break
        if found:
            lines.append(line)
    assert lines, f"{name} must define the service fedify"
    return "\n".join(lines)


def _compose_model(*, dev: bool) -> dict:
    argv = [DOCKER, "compose", "--project-directory", str(REPO_ROOT), "--env-file", str(REPO_ROOT / ".env.example")]
    env = {**os.environ, "CB_ENV_FILE": ".env.example"}
    for key in ("CB_DATA_DIR", "CB_UID", "CB_GID", "CB_API_BIND", "CB_API_PORT", "CB_FEDIFY_PORT", "CB_IMAGE_TAG", "CB_PROJECT_NAME", "CLAIRE_ENVIRONMENT"):
        env.pop(key, None)
    if dev:
        argv += ["--env-file", str(REPO_ROOT / ".env.dev.example")]
        env["CB_DEV_ENV_FILE"] = ".env.dev.example"
    argv += ["-f", str(REPO_ROOT / "docker-compose.yml")]
    if dev:
        argv += ["-f", str(REPO_ROOT / "docker-compose.dev.yml")]
    argv += ["config", "--format", "json"]
    result = subprocess.run(argv, cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-4000:]
    return json.loads(result.stdout)


@pytest.mark.parametrize("name", ["docker-compose.yml", "docker-compose.dev.yml"])
def test_fedify_service_text_has_only_the_permitted_mounts(name):
    block = _fedify_block(name)
    sources = re.findall(r'source:\s*"?([^"\n]+)"?', block)
    # The fourth mount is the fedify subdirectory of the log directory (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8).
    assert len(sources) == 4
    assert [source.rsplit("}", 1)[-1] for source in sources] == ["/run", "/fedify", "/auth/fedify_service.key", "/fedify"]
    assert sources[3].startswith("${CB_LOG_DIR:?")
    assert block.count("create_host_path: false") == 4
    assert "read_only: true" in block
    for forbidden in ("claire.db", "/app/data", "/app/vault", "env_file", ".gemini", ".codex", "/host-bin"):
        assert forbidden not in block


def test_fedify_service_text_has_no_profile_and_the_claire_user():
    block = _fedify_block("docker-compose.yml")
    # Federation has no switch: the service starts with the other services.
    assert "profiles:" not in block
    assert 'user: "${CB_UID:-1000}:${CB_GID:-1000}"' in block
    assert "context: sidecar/fedify" in block
    assert "condition: service_healthy" in block


def test_sidecar_dockerfile_keeps_the_frozen_cache_and_the_limited_permissions():
    dockerfile = (SIDECAR_DIR / "Dockerfile").read_text(encoding="utf-8")
    command = next(line for line in dockerfile.splitlines() if line.startswith("CMD "))
    for flag in ('"--frozen"', '"--cached-only"', '"--allow-read=/data,/app"', '"--allow-write=/data/fedify,/data/run/federation.sock"'):
        assert flag in command
    assert '"--allow-all"' not in command and '"-A"' not in command
    assert '"--allow-write"' not in command and '"--allow-read"' not in command and '"--allow-env"' not in command
    assert "THIRD_PARTY_LICENSES.md" in dockerfile
    assert "/app/licenses" in dockerfile
    # The process does not run as the image user: all users must be able to read the module cache.
    assert 'chmod -R a+rX "$DENO_DIR" /app' in dockerfile


def test_license_table_lists_each_locked_dependency_with_a_permitted_license():
    lock = json.loads((SIDECAR_DIR / "deno.lock").read_text(encoding="utf-8"))
    locked: set[tuple[str, str]] = set()
    for key in lock["jsr"]:
        name, version = key.rsplit("@", 1)
        locked.add((name, version))
    for key in lock["npm"]:
        match = re.fullmatch(r"(@?[^@]+)@([^_]+)(?:_.*)?", key)
        assert match, key
        locked.add((match.group(1), match.group(2)))

    listed: dict[tuple[str, str], str] = {}
    for line in (SIDECAR_DIR / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("| `") and len(cells) >= 3:
            listed[(cells[0].strip("`"), cells[1])] = cells[2]

    assert set(listed) == locked
    not_permitted = {key: value for key, value in listed.items() if not PERMITTED_LICENSES.fullmatch(value)}
    assert not not_permitted


@pytest.mark.skipif(DOCKER is None, reason="docker is not installed")
@pytest.mark.parametrize("dev", [False, True])
def test_compose_model_starts_fedify_with_the_other_services(dev):
    model = _compose_model(dev=dev)
    assert "fedify" in model["services"] and "profiles" not in model["services"]["fedify"]
    assert "api" in model["services"]


@pytest.mark.skipif(DOCKER is None, reason="docker is not installed")
@pytest.mark.parametrize(("dev", "data_dir", "host_port"), [(False, "data", None), (True, ".dev/data", "8791")])
def test_compose_model_mounts_only_socket_directory_database_directory_and_key_file(dev, data_dir, host_port):
    model = _compose_model(dev=dev)
    fedify = model["services"]["fedify"]
    data = REPO_ROOT / data_dir
    log = REPO_ROOT / (".dev/var/log" if dev else "var/log")

    mounts = {volume["target"]: volume for volume in fedify["volumes"]}
    assert {target: volume["source"] for target, volume in mounts.items()} == {
        "/data/run": str(data / "run"),
        "/data/fedify": str(data / "fedify"),
        "/data/auth/fedify_service.key": str(data / "auth" / "fedify_service.key"),
        "/logs": str(log / "fedify"),
    }
    assert all(volume["type"] == "bind" and volume["bind"]["create_host_path"] is False for volume in mounts.values())
    assert mounts["/data/auth/fedify_service.key"]["read_only"] is True

    assert fedify["user"] == "1000:1000"
    assert "env_file" not in fedify
    assert set(fedify["environment"]) == {"TZ", "CLAIRE_FEDIFY_SOCKET", "CLAIRE_FEDIFY_SERVICE_KEY_FILE", "CLAIRE_FEDIFY_DB", "CLAIRE_FEDIFY_HOST", "CLAIRE_FEDIFY_PORT", "CLAIRE_FEDIFY_LOG_FILE"}
    assert fedify["environment"]["TZ"] == "UTC"
    assert fedify["environment"]["CLAIRE_FEDIFY_LOG_FILE"] == "/logs/fedify.log"
    assert fedify["build"]["context"] == str(SIDECAR_DIR)
    expected_ports = [("127.0.0.1", host_port, 8790)] if host_port else []
    assert [(port["host_ip"], str(port["published"]), port["target"]) for port in fedify.get("ports", [])] == expected_ports
    assert fedify["depends_on"]["api"]["condition"] == "service_healthy"


@pytest.mark.skipif(DOCKER is None, reason="docker is not installed")
def test_compose_model_of_the_development_network_keeps_the_mount_rule_and_has_no_route_out_for_the_sidecar(tmp_path):
    """The overlay of a server of the development network (ops/dev/devnet/compose.server.yml) with the environment of ``./cb-manuscript dev devnet up``: the sidecar keeps the mounts of FEDERATION.md Section 9.1 and gets only the certificate of the private authority; the sidecar has no route out; no service has a host port."""
    from ops import devnet

    assert DOCKER is not None
    net = devnet.Devnet(REPO_ROOT)
    net.run_dir = tmp_path / "devnet"
    env = net._server_env("a")
    net.run_dir.mkdir()
    (net.run_dir / "a.env").write_text("CLAIRE_FQDN=a.claire.test\n", encoding="utf-8")
    assert DOCKER is not None
    result = subprocess.run([DOCKER, "compose", "-f", str(REPO_ROOT / "docker-compose.yml"), "-f", str(net.ops / "compose.server.yml"), "--profile", "bot", "config", "--format", "json"], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-4000:]
    model = json.loads(result.stdout)
    fedify = model["services"]["fedify"]
    data = net.run_dir / "a" / "data"
    mounts = {volume["target"]: volume for volume in fedify["volumes"]}
    assert {target: volume["source"] for target, volume in mounts.items()} == {
        "/data/run": str(data / "run"),
        "/data/fedify": str(data / "fedify"),
        "/data/auth/fedify_service.key": str(data / "auth" / "fedify_service.key"),
        "/tls/ca.crt": str(net.run_dir / "tls" / "ca" / "ca.crt"),
        "/logs": str(net.run_dir / "a" / "log" / "fedify"),
    }
    assert mounts["/data/auth/fedify_service.key"]["read_only"] is True and mounts["/tls/ca.crt"]["read_only"] is True
    assert "env_file" not in fedify and fedify["environment"]["DENO_CERT"] == "/tls/ca.crt"
    # The sidecar is only on internal networks; the Claire services have the route out.
    assert set(fedify["networks"]) == {"default", "edge"}
    assert model["networks"]["default"]["internal"] is True and model["networks"]["edge"]["name"] == "claire-devnet-edge"
    assert set(model["services"]["api"]["networks"]) == {"default", "edge", "out"}
    assert model["services"]["edge"]["networks"]["edge"]["aliases"] == ["a-edge"]
    assert all(not service.get("ports") for service in model["services"].values())
    assert model["services"]["bot"]["profiles"] == ["bot"]


@pytest.mark.skipif(DOCKER is None, reason="docker is not installed")
def test_compose_model_of_the_core_devnet_wires_the_access_proxy(tmp_path):
    """The core Compose file of the development network (ops/dev/devnet/compose.core.yml) exposes the HTTP CONNECT proxy only on loopback."""
    from ops import devnet

    assert DOCKER is not None
    net = devnet.Devnet(REPO_ROOT)
    net.run_dir = tmp_path / "devnet"
    env = net._base_env()
    result = subprocess.run([DOCKER, "compose", "-f", str(net.ops / "compose.core.yml"), "config", "--format", "json"], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-4000:]
    model = json.loads(result.stdout)
    access = model["services"]["access"]
    assert access["image"] == f"claire-bible:{devnet.IMAGE_TAG}"
    assert access["dns"] == [f"{devnet.EDGE_PREFIX}.3"]
    assert str(access["mem_limit"]) == "67108864"
    assert set(access["networks"]) == {"edge"}
    assert [(port["host_ip"], str(port["published"]), port["target"]) for port in access.get("ports", [])] == [("127.0.0.1", devnet.ACCESS_PORT, 8888)]
    mounts = {volume["target"]: volume for volume in access["volumes"]}
    assert mounts["/devnet/access_proxy.py"]["source"] == str(net.ops / "access_proxy.py")
    assert mounts["/devnet/access_proxy.py"]["read_only"] is True


MEDIA_SIDECAR_DIR = REPO_ROOT / "sidecar" / "media"
PERMITTED_MEDIA_LICENSES = re.compile(r"^(LGPL-2\.1-or-later|BSD-2-Clause|Zlib|PSF-2\.0)$")


def _service_block(name: str, service: str) -> str:
    """Return the lines of one named service in a Compose file, without preceding comments."""
    lines: list[str] = []
    found = False
    for line in (REPO_ROOT / name).read_text(encoding="utf-8").splitlines():
        if re.fullmatch(rf"  {re.escape(service)}:\s*", line):
            found = True
            continue
        if found and re.match(r"  [^\s#]", line) or (found and re.match(r"^[^\s#]", line)):
            break
        if found:
            lines.append(line)
    assert lines, f"{name} must define the service {service}"
    return "\n".join(lines)


@pytest.mark.parametrize("name", ["docker-compose.yml", "docker-compose.dev.yml"])
def test_media_service_text_has_only_permitted_mounts_and_no_env_file(name):
    block = _service_block(name, "media")
    sources = re.findall(r'source:\s*"?([^"\n]+)"?', block)
    assert [source.rsplit("}", 1)[-1] for source in sources] == ["/media_staging", "/auth/media_service.key", "/media"]
    assert sources[2].startswith("${CB_LOG_DIR:?")
    assert block.count("create_host_path: false") == 3
    assert "read_only: true" in block
    for forbidden in ("claire.db", "/app/data", "/app/vault", "env_file", "ports:", ".gemini", ".codex", "/host-bin", "fedify_service.key", "bot_service.key"):
        assert forbidden not in block


def test_media_dockerfile_uses_lgpl_ffmpeg_and_openh264_without_gpl():
    dockerfile = (MEDIA_SIDECAR_DIR / "Dockerfile").read_text(encoding="utf-8")
    instructions = "\n".join(line for line in dockerfile.splitlines() if not line.lstrip().startswith("#"))
    for required in ("--disable-version3", "--disable-gpl", "--disable-nonfree", "--disable-network", "--disable-autodetect", "--enable-libopenh264", "THIRD_PARTY_LICENSES.md", "/app/licenses"):
        assert required in instructions
    for forbidden in ("--enable-lgpl", "--enable-version3", "--enable-gpl", "--enable-nonfree", "libx264", "x264", "apt-get install -y --no-install-recommends ffmpeg"):
        assert forbidden not in instructions


def test_media_license_table_permits_only_lgpl_and_permissive_components():
    listed: dict[str, str] = {}
    for line in (MEDIA_SIDECAR_DIR / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("| `") and len(cells) >= 3:
            listed[cells[0].strip("`")] = cells[2]
    assert set(listed) == {"FFmpeg", "OpenH264", "zlib", "Python"}
    assert all(PERMITTED_MEDIA_LICENSES.fullmatch(lic) for lic in listed.values())


@pytest.mark.skipif(DOCKER is None, reason="docker is not installed")
@pytest.mark.parametrize(("dev", "data_dir"), [(False, "data"), (True, ".dev/data")])
def test_compose_model_hardens_media_daemon_and_isolates_network(dev, data_dir):
    model = _compose_model(dev=dev)
    assert "media" in model["services"] and "profiles" not in model["services"]["media"]
    media = model["services"]["media"]
    api = model["services"]["api"]
    data = REPO_ROOT / data_dir
    log = REPO_ROOT / (".dev/var/log" if dev else "var/log")

    mounts = {volume["target"]: volume for volume in media["volumes"]}
    assert {target: volume["source"] for target, volume in mounts.items()} == {
        "/staging": str(data / "media_staging"),
        "/data/auth/media_service.key": str(data / "auth" / "media_service.key"),
        "/logs": str(log / "media"),
    }
    assert all(volume["type"] == "bind" and volume["bind"]["create_host_path"] is False for volume in mounts.values())
    assert mounts["/data/auth/media_service.key"]["read_only"] is True

    assert media["user"] == "1000:1000"
    assert "env_file" not in media
    assert not media.get("ports")
    assert media["read_only"] is True
    assert set(media["tmpfs"]) == {"/tmp", "/var/tmp"}
    assert media["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in media["security_opt"]
    assert media["mem_limit"] and media["cpus"] and media["pids_limit"]
    assert set(media["networks"]) == {"media_internal"}
    assert model["networks"]["media_internal"]["internal"] is True
    assert media["environment"]["CLAIRE_MEDIA_KEY_FILE"] == "/data/auth/media_service.key"
    assert media["environment"]["CLAIRE_MEDIA_LOG_FILE"] == "/logs/media.log"
    assert media["depends_on"]["api"]["condition"] == "service_healthy"
    assert api["environment"]["CLAIRE_MEDIA_DAEMON_URL"] == "http://media:8792"
    assert api["environment"]["CLAIRE_MEDIA_STAGING_DIR"] == "/app/data/media_staging"
    assert api["environment"]["CLAIRE_MEDIA_KEY_FILE"] == "/app/data/auth/media_service.key"


@pytest.mark.skipif(DOCKER is None, reason="docker is not installed")
def test_compose_model_of_devnet_keeps_media_on_internal_default_network_only(tmp_path):
    from ops import devnet

    net = devnet.Devnet(REPO_ROOT)
    net.run_dir = tmp_path / "devnet"
    env = net._server_env("a")
    net.run_dir.mkdir()
    (net.run_dir / "a.env").write_text("CLAIRE_FQDN=a.claire.test\n", encoding="utf-8")
    assert DOCKER is not None
    result = subprocess.run([DOCKER, "compose", "-f", str(REPO_ROOT / "docker-compose.yml"), "-f", str(net.ops / "compose.server.yml"), "--profile", "bot", "config", "--format", "json"], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-4000:]
    model = json.loads(result.stdout)
    media = model["services"]["media"]
    assert set(media["networks"]) == {"default"}
    assert model["networks"]["default"]["internal"] is True
    assert not media.get("ports")

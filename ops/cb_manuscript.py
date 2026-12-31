#!/usr/bin/env python3
"""One entry point for Claire's local and remote container operations.

The wrapper intentionally treats dotenv files as data.  It never sources them,
and every external command is passed to ``subprocess`` as an argv sequence.
"""

from __future__ import annotations

import argparse
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence, cast
from urllib.parse import quote, urlsplit


VERSION = "0.2.0"
DEFAULT_PROJECT = "claire-bible"
DEFAULT_DEV_PROJECT = "claire-bible-dev"
DEFAULT_WAIT_TIMEOUT = 120
ACTIVE_INGEST_STALE_TIMEOUT_SEC = 1800.0
DEFAULT_WAIT_INGEST_TIMEOUT = 900
DEFAULT_WAIT_INGEST_POLL_INTERVAL = 5.0
ENVIRONMENT_KEY = "CLAIRE_ENVIRONMENT"
SITE_DOMAIN_KEY = "CLAIRE_SITE_DOMAIN"
# Fedify sidecar (federation design, Section 4.2): the development host port of the sidecar. The sidecar is a service of each installation: federation has no switch (FEDERATION_GO_LIVE_DESIGN.md decision GD4).
FEDIFY_PORT_KEY = "CB_FEDIFY_PORT"
DEFAULT_FEDIFY_PORT = 8791
# Edge service (docs/implementation/FEDERATION.md Section 10.1): the variables that give the edge the web and ActivityPub handle hosts in production.
EDGE_APP_HOST_KEY = "CB_EDGE_APP_HOST"
EDGE_HANDLE_HOST_KEY = "CB_EDGE_HANDLE_HOST"
RETIRED_RAUTHY_ENV_PREFIXES = ("CB_RAUTHY", "CLAIRE_OAUTH_", "CLAIRE_ADMIN_BOOTSTRAP_")
RETIRED_RAUTHY_ENV_EXACT = frozenset({"CLAIRE_AUTH_OIDC_ONLY"})
# Optional role hosts besides app (design §5.1): (role, host setting, development host port).
ROLE_HOST_SETTINGS = (
    ("usercontent", "CLAIRE_USERCONTENT_FQDN", "CB_USERCONTENT_PORT"),
    ("media", "CLAIRE_MEDIA_FQDN", "CB_MEDIA_PORT"),
)
USERCONTENT_HOST_KEY = "CLAIRE_USERCONTENT_FQDN"
MEDIA_HOST_KEY = "CLAIRE_MEDIA_FQDN"
DEVELOPMENT = "development"
PRODUCTION = "production"
ENVIRONMENTS = frozenset((DEVELOPMENT, PRODUCTION))
BACKUP_FORMAT_VERSION = 1
# The components that a backup can have, in their fixed order. `backup` includes data and plugins; the option --with-logs adds logs (docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8, TD10).
BACKUP_COMPONENTS = ("data", "plugins", "logs")
BACKUP_STANDARD_COMPONENTS = ("data", "plugins")
BACKUP_ARCHIVE_SUFFIX = ".tar.gz"
# The old form cb-20261130-220351 (clock of the host, no zone) and the new form cb-20261130T130433Z (UTC).
BACKUP_ID_RE = re.compile(r"^cb-[0-9]{8}(?:-[0-9]{6}|T[0-9]{6}Z)?$")
# The log directory (docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8). LOG_SUBDIRS is the same list as claire.core.log_paths.LOG_SUBDIRS: this file cannot import claire.
LOG_DIR_KEY = "CB_LOG_DIR"
LOG_SUBDIRS = ("claire", "fedify", "edge", "media")
LOG_DIR_MODE = 0o750
PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DNS_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
LEGACY_CONTAINERS = (
    "claire_bot",
    "claire_api",
    "claire_refresh",
    "claire_recover",
    "claire_expand",
    "claire_backup",
)
LOCKED_PASSTHROUGH_COMMANDS = {
    "up",
    "down",
    "restart",
    "shell",
    "app",
    "compose",
}
PASSTHROUGH_COMMANDS = {
    "up",
    "down",
    "restart",
    "status",
    "logs",
    "shell",
    "app",
    "compose",
}
PASSTHROUGH_HELP = {
    "up": "Start Compose services",
    "down": "Stop and remove Compose services",
    "restart": "Restart Compose services",
    "status": "Display Compose services status",
    "logs": "Display Compose services logs",
    "shell": "Execute shell command in a running service",
    "app": "Run one-off claire command in deployment environment (--advanced bypasses guards)",
    "compose": "Pass advanced arguments directly to Docker Compose",
}
APP_ADVANCED_OPTION = "--advanced"
EXECUTION_SURFACE_KEY = "CLAIRE_EXECUTION_SURFACE"
SURFACE_HOST_APP = "cb-manuscript-app"
SURFACE_DEV_APP = "cb-manuscript-dev-app"
APP_ONE_OFF_COMMANDS = {
    "preflight",
    "doctor",
    "health",
    "liveness",
    "status",
    "stats",
    "replay-failed",
    "recover-run",
    "refresh-mark",
    "refresh-run",
    "expand-run",
    "expand-shadow",
    "pair-review",
    "alias-correction",
    "ingest",
    "search",
    "backfill-detail",
    "backfill-summary",
    "backfill-images",
    "watch",
    "doc-merge",
    "recanonicalize",
    "tbox-reconcile",
    "doc-title",
    "link-relations",
    "entity",
    "kb",
    "theme",
    "contribute",
    "repo",
    "format-status",
    "format-migrate",
    "artifact-migrate",
    "recompile-html",
    "regenerate",
    "doc-regenerate",
    "regenerate-doc",
    "regen",
    "summary-regenerate",
    "judge-worldview",
    "reingest",
    "purge",
    "untombstone",
    "audit",
    "queue",
    "truncation-status",
    "truncation-scan",
    "truncation-backfill",
    "backfill-truncation",
    "plugin",
    "stt-scan",
    "scan-stt",
    "stt-backfill",
    "backfill-stt",
    "video-reprocess",
    "reprocess-video",
    "re-embed",
    "reembed",
    "telemetry",
    "request-latency",
    "security-audit",
    "support-bundle",
    "providers",
    "doc",
    "share",
    "reprocess",
    "presentation",
    "export-graph",
    "import-graph",
    "server",
    "federation",
    "feeds",
    "media",
    "reset-password",
    "setup-link",
    "idp-migrate-issuer",
}
APP_GUARDED_COMMANDS = {
    "migrate": "Schema lifecycle command owned by install/update",
    "bot": "Persistent service owned by Compose",
    "serve-api": "Persistent service owned by Compose",
    "recover-loop": "Persistent service owned by Compose",
    "refresh-loop": "Persistent service owned by Compose",
    "expand-loop": "Persistent service owned by Compose",
    "reextract": "Destructive maintenance command that rebuilds the graph",
}


class ManuscriptError(RuntimeError):
    """Expected operator-facing error."""

    def __init__(self, message: str, exit_code: int = 2):
        super().__init__(message)
        self.exit_code = exit_code


class CommandError(ManuscriptError):
    """An external command returned a failure code."""

    def __init__(self, argv: Sequence[str], returncode: int):
        self.argv = tuple(argv)
        self.returncode = returncode
        super().__init__(
            f"Command failed (exit {returncode}): {_display_argv(argv)}",
            exit_code=returncode or 1,
        )


def _display_argv(argv: Sequence[str]) -> str:
    """Render argv for diagnostics without invoking a shell."""

    return " ".join(str(part) for part in argv)


@dataclass(frozen=True)
class Layout:
    root: Path

    @property
    def env(self) -> Path:
        return self.root / ".env"

    @property
    def dev_env(self) -> Path:
        return self.root / ".env.dev"

    @property
    def env_example(self) -> Path:
        return self.root / ".env.example"

    @property
    def dev_env_example(self) -> Path:
        return self.root / ".env.dev.example"

    @property
    def compose(self) -> Path:
        for name in ("docker-compose.yml", "compose.yaml", "compose.yml"):
            candidate = self.root / name
            if candidate.is_file():
                return candidate
        return self.root / "docker-compose.yml"

    @property
    def dev_compose(self) -> Path:
        for name in (
            "docker-compose.dev.yml",
            "compose.dev.yaml",
            "compose.dev.yml",
        ):
            candidate = self.root / name
            if candidate.is_file():
                return candidate
        return self.root / "docker-compose.dev.yml"

    @property
    def deploy_script(self) -> Path:
        return self.root / "deploy.sh"

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def backups(self) -> Path:
        return self.root / "backups"

    @property
    def certs(self) -> Path:
        return self.root / "certs"

    @property
    def state_dir(self) -> Path:
        return self.root / ".cb-manuscript"

    @property
    def production_state(self) -> Path:
        return self.state_dir / "production.json"

    @property
    def development_state(self) -> Path:
        return self.state_dir / "development.json"

    def state_for(self, *, dev: bool) -> Path:
        return self.development_state if dev else self.production_state


@dataclass(frozen=True)
class Runtime:
    layout: Layout
    environment: str
    values: Mapping[str, str]
    project: str
    wait_timeout: int
    bot_enabled: bool
    # The edge service: the authority of the public origin in production, or an empty string in development.
    edge_app_host: str = ""
    # The ActivityPub handle host (CLAIRE_SITE_DOMAIN or edge_app_host) in production, or an empty string in development.
    edge_handle_host: str = ""

    @property
    def edge_enabled(self) -> bool:
        return bool(self.edge_app_host)

    @property
    def dev(self) -> bool:
        return self.environment == DEVELOPMENT

    @property
    def env_files(self) -> tuple[Path, ...]:
        if self.dev:
            return (self.layout.env, self.layout.dev_env)
        return (self.layout.env,)

    @property
    def compose_files(self) -> tuple[Path, ...]:
        if self.dev:
            return (self.layout.compose, self.layout.dev_compose)
        return (self.layout.compose,)

    def compose_argv(self, *args: str, all_profiles: bool = False) -> list[str]:
        argv = [
            "docker",
            "compose",
            "--project-directory",
            str(self.layout.root),
            "-p",
            self.project,
        ]
        for env_file in self.env_files:
            argv.extend(("--env-file", str(env_file)))
        for compose_file in self.compose_files:
            argv.extend(("-f", str(compose_file)))
        if all_profiles:
            argv.extend(("--profile", "*"))
        else:
            if self.bot_enabled:
                argv.extend(("--profile", "bot"))
        argv.extend(args)
        return argv

    def compose_environment(self) -> dict[str, str]:
        env = os.environ.copy()
        # The security boundary values are passed into the actual container by service env_file.
        # Prevent host process values of the same name from interfering with Compose interpolation.
        env.pop("CLAIRE_FQDN", None)
        env.pop(SITE_DOMAIN_KEY, None)
        for _role, host_key, _port_key in ROLE_HOST_SETTINGS:
            env.pop(host_key, None)
        env.pop("CLAIRE_CLOUDFLARE_IPS_ONLY", None)
        env.pop("CLAIRE_CORS_ALLOWED_ORIGINS", None)
        env[ENVIRONMENT_KEY] = self.environment
        env["CB_ENV_FILE"] = str(self.layout.env.resolve())
        # The edge gets only the web/handle hosts of the server, not the env file.
        if self.edge_enabled:
            env[EDGE_APP_HOST_KEY] = self.edge_app_host
            env[EDGE_HANDLE_HOST_KEY] = self.edge_handle_host or self.edge_app_host
        else:
            env.pop(EDGE_APP_HOST_KEY, None)
            env.pop(EDGE_HANDLE_HOST_KEY, None)
        if self.dev:
            env["CB_DEV_ENV_FILE"] = str(self.layout.dev_env.resolve())
        else:
            env.pop("CB_DEV_ENV_FILE", None)

        # Resolve persistence mounts once, using the same documented process-env
        # precedence as preflight/backup/restore, and pass the canonical paths to
        # every Compose invocation.  This prevents Compose from independently
        # re-resolving relative paths or inheriting a different value between the
        # bundle-producing bot and the bundle-serving API.
        storage = resolve_storage(self)
        env["CB_DATA_DIR"] = str(storage.data)
        env["CB_PLUGINS_DIR"] = str(storage.plugins)

        env["CB_LOG_DIR"] = str(storage.logs)

        env["CB_BIN_DIR"] = env.get("CB_BIN_DIR", "").strip() or str(Path.home() / ".local" / "bin")

        host_uid = str(os.getuid()) if hasattr(os, "getuid") else "1000"
        host_gid = str(os.getgid()) if hasattr(os, "getgid") else "1000"
        target_uid = host_uid if host_uid != "0" else "1000"
        target_gid = host_gid if host_gid != "0" else "1000"
        env["CB_UID"] = _effective(self.values, "CB_UID").strip() or target_uid
        env["CB_GID"] = _effective(self.values, "CB_GID").strip() or target_gid

        cached_rev = _cached_or_embedded_revision(self.layout)
        if cached_rev and not env.get("CLAIRE_BUILD_COMMIT", "").strip():
            env["CLAIRE_BUILD_COMMIT"] = cached_rev
        return env


def run_command(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    capture: bool = False,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run argv directly while inheriting the terminal unless capture is needed."""

    command = [str(part) for part in argv]
    kwargs: dict[str, object] = {
        "cwd": str(cwd),
        "env": None if env is None else dict(env),
        "check": False,
    }
    if capture:
        kwargs.update(
            {
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
            }
        )
    try:
        result = subprocess.run(command, **kwargs)
    except FileNotFoundError as exc:
        raise ManuscriptError(f"Command not found: {command[0]}", 127) from exc
    if check and result.returncode:
        raise CommandError(command, result.returncode)
    return result


def run_compose(
    runtime: Runtime,
    args: Sequence[str],
    *,
    all_profiles: bool = False,
    capture: bool = False,
    check: bool = True,
    build_revision: str | None = None,
) -> subprocess.CompletedProcess[str]:
    compose_env = runtime.compose_environment()
    if build_revision:
        compose_env["CLAIRE_BUILD_COMMIT"] = build_revision
    return run_command(
        runtime.compose_argv(*args, all_profiles=all_profiles),
        cwd=runtime.layout.root,
        env=compose_env,
        capture=capture,
        check=check,
    )


def _dotenv_value(raw: str, path: Path, lineno: int) -> str:
    value = raw.strip()
    if not value:
        return ""
    if value[0] not in {"'", '"'}:
        return re.sub(r"\s+#.*$", "", value).strip()

    quote = value[0]
    escaped = False
    closing = -1
    for index, char in enumerate(value[1:], start=1):
        if quote == '"' and char == "\\" and not escaped:
            escaped = True
            continue
        if char == quote and not escaped:
            closing = index
            break
        escaped = False
    if closing < 0:
        raise ManuscriptError(f"{path}:{lineno}: unclosed quote")
    suffix = value[closing + 1 :].strip()
    if suffix and not suffix.startswith("#"):
        raise ManuscriptError(f"{path}:{lineno}: unexpected characters after quote")
    return value[1:closing]


def read_dotenv(path: Path) -> dict[str, str]:
    """Read a conservative dotenv subset without evaluating any content."""

    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ManuscriptError(
            f"File not found: {path}. Run `./cb-manuscript init` first."
        ) from exc
    except OSError as exc:
        raise ManuscriptError(f"Cannot read file {path}: {exc}") from exc

    values: dict[str, str] = {}
    for lineno, original in enumerate(text.splitlines(), start=1):
        line = original.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise ManuscriptError(f"{path}:{lineno}: not in KEY=VALUE format")
        key, raw = line.split("=", 1)
        key = key.strip()
        if not KEY_RE.fullmatch(key):
            raise ManuscriptError(f"{path}:{lineno}: invalid environment variable name")
        values[key] = _dotenv_value(raw, path, lineno)
    return values


def _effective(values: Mapping[str, str], key: str) -> str:
    if key in os.environ:
        return os.environ[key]
    return values.get(key, "")


def _parse_environment(raw: str, *, source: str) -> str:
    value = raw
    if value not in ENVIRONMENTS:
        expected = " or ".join(sorted(ENVIRONMENTS))
        if value:
            raise ManuscriptError(
                f"Invalid {ENVIRONMENT_KEY}={value!r} in {source}. "
                f"Expected one of: {expected}."
            )
        raise ManuscriptError(
            f"{ENVIRONMENT_KEY} is required in {source}. "
            f"Expected one of: {expected}."
        )
    return value


def _resolve_environment(
    layout: Layout,
    base_values: Mapping[str, str],
    *,
    legacy_dev: bool,
) -> tuple[str, dict[str, str]]:
    process_value = os.environ.get(ENVIRONMENT_KEY)
    if process_value is not None:
        environment = _parse_environment(
            process_value,
            source="process environment",
        )
        if legacy_dev and environment != DEVELOPMENT:
            raise ManuscriptError(
                f"`dev` alias is reserved for {ENVIRONMENT_KEY}={DEVELOPMENT}. "
                f"Cannot be used with {environment!r} in process environment."
            )
    elif legacy_dev:
        environment = DEVELOPMENT
    else:
        environment = _parse_environment(
            base_values.get(ENVIRONMENT_KEY, ""),
            source=str(layout.env),
        )

    values = dict(base_values)
    if environment == DEVELOPMENT:
        development_values = read_dotenv(layout.dev_env)
        values.update(development_values)
        declared_raw = development_values.get(ENVIRONMENT_KEY, "")
        declared = _parse_environment(
            declared_raw,
            source=str(layout.dev_env),
        )
        if declared != DEVELOPMENT:
            raise ManuscriptError(
                f"{layout.dev_env} {ENVIRONMENT_KEY} must be {DEVELOPMENT!r}."
            )
    else:
        declared_raw = base_values.get(ENVIRONMENT_KEY, "")
        if declared_raw:
            declared = _parse_environment(
                declared_raw,
                source=str(layout.env),
            )
            if declared != PRODUCTION:
                raise ManuscriptError(
                    f"{layout.env} {ENVIRONMENT_KEY} must be {PRODUCTION!r}."
                )

    effective = _parse_environment(
        _effective(values, ENVIRONMENT_KEY),
        source="effective configuration",
    )
    if effective != environment:
        raise ManuscriptError(
            f"Selected environment {environment!r} conflicts with effective "
            f"{ENVIRONMENT_KEY} {effective!r}."
        )
    return environment, values


def _parse_port(values: Mapping[str, str]) -> int:
    port = _effective(values, "CB_API_PORT").strip() or "8765"
    try:
        parsed_port = int(port)
    except ValueError as exc:
        raise ManuscriptError("CB_API_PORT must be an integer.") from exc
    if not 1 <= parsed_port <= 65535:
        raise ManuscriptError("CB_API_PORT must be in range 1-65535.")
    return parsed_port


def _validate_api_bind(values: Mapping[str, str]) -> str:
    raw = _effective(values, "CB_API_BIND").strip()
    if not raw:
        raise ManuscriptError("CB_API_BIND requires an IPv4 address for host publishing.")
    try:
        address = ipaddress.ip_address(raw)
    except ValueError as exc:
        raise ManuscriptError(
            "CB_API_BIND must be a single IPv4 address, not a hostname."
        ) from exc
    if not isinstance(address, ipaddress.IPv4Address):
        raise ManuscriptError("CB_API_BIND must be an IPv4 address.")
    if address.is_unspecified or address.is_multicast:
        raise ManuscriptError(
            "CB_API_BIND cannot be 0.0.0.0 or a multicast address."
        )
    return str(address)


def _validate_dns_hostname(hostname: str, *, field: str) -> None:
    if not hostname or hostname.endswith(".") or "*" in hostname:
        raise ManuscriptError(f"{field} requires an exact DNS hostname.")
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise ManuscriptError(f"{field} requires a DNS hostname, not an IP address.")
    if len(hostname) > 253 or any(
        not DNS_LABEL_RE.fullmatch(label) for label in hostname.split(".")
    ):
        raise ManuscriptError(f"Invalid DNS hostname format for {field}.")


def _split_url(raw: str, *, field: str):
    if not raw:
        raise ManuscriptError(f"{field} is required.")
    if "*" in raw:
        raise ManuscriptError(f"{field} cannot contain wildcards.")
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        raise ManuscriptError(f"Invalid format for {field}.") from exc
    if (
        not parsed.scheme
        or not parsed.netloc
        or parsed.netloc.endswith(":")
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ManuscriptError(f"Invalid format for {field}.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ManuscriptError(f"Invalid port format for {field}.") from exc
    if port is not None and port < 1:
        raise ManuscriptError(f"{field} port must be in range 1-65535.")
    return parsed


def _validate_public_url(
    values: Mapping[str, str],
    *,
    environment: str,
    bind: str,
    port: int,
) -> None:
    # This value enters the container via Compose service env_file. Process env is not
    # passed to container, so validate the effective file value directly here as well.
    raw_fqdn = values.get("CLAIRE_FQDN", "")
    if not raw_fqdn:
        raise ManuscriptError("CLAIRE_FQDN is required.")
    if raw_fqdn != raw_fqdn.strip():
        raise ManuscriptError("CLAIRE_FQDN cannot have leading or trailing whitespace.")
    raw = raw_fqdn.strip()
    if "://" in raw:
        raw = raw.split("://", 1)[1]
    raw = raw.rstrip("/")
    if environment == DEVELOPMENT:
        expected_authority = f"{bind}:{port}"
        if raw != expected_authority and raw != bind:
            raise ManuscriptError(
                f"CLAIRE_FQDN in development must be {expected_authority}"
            )
        return
    _validate_dns_hostname(raw.split(":")[0], field="CLAIRE_FQDN")


def _parse_role_port(values: Mapping[str, str], key: str) -> int | None:
    # Host port values are Compose interpolation inputs, so process env wins like CB_API_PORT.
    raw = _effective(values, key).strip()
    if not raw:
        return None
    try:
        parsed = int(raw)
    except ValueError as exc:
        raise ManuscriptError(f"{key} must be an integer.") from exc
    if not 1 <= parsed <= 65535:
        raise ManuscriptError(f"{key} must be in range 1-65535.")
    return parsed


def _role_host_value(values: Mapping[str, str], key: str) -> str:
    # Like CLAIRE_FQDN, role hosts reach the container through env_file, so validate
    # the effective file value. Empty means the role is not configured.
    raw = values.get(key, "")
    if raw != raw.strip():
        raise ManuscriptError(f"{key} cannot have leading or trailing whitespace.")
    if "://" in raw or "/" in raw:
        raise ManuscriptError(
            f"{key} must be a bare host (production) or IPv4:port (development), "
            "without a scheme or path."
        )
    return raw.lower()


def _app_hostname(values: Mapping[str, str]) -> str:
    raw = values.get("CLAIRE_FQDN", "").strip()
    if not raw:
        return ""
    raw = raw.split("://", 1)[-1].rstrip("/")
    return raw.split(":", 1)[0].lower()


def _validate_role_hosts(
    values: Mapping[str, str],
    *,
    environment: str,
    bind: str,
    port: int,
) -> None:
    """Check role hosts ahead of the app's HostRoles.from_settings (design §5.1).

    development: each role host is ``CB_API_BIND:<its CB_*_PORT>`` and every port differs.
    production: role hosts need CLAIRE_SITE_DOMAIN; every host is that domain or a
    subdomain of it, role hosts differ, and none is a parent domain of the app host.
    """

    hosts = {
        host_key: _role_host_value(values, host_key)
        for _role, host_key, _port_key in ROLE_HOST_SETTINGS
    }

    if environment == DEVELOPMENT:
        used_ports = {port: "CB_API_PORT"}
        for _role, host_key, port_key in ROLE_HOST_SETTINGS:
            role_port = _parse_role_port(values, port_key)
            if role_port is not None:
                if role_port in used_ports:
                    raise ManuscriptError(
                        f"{port_key} ({role_port}) must differ from {used_ports[role_port]}."
                    )
                used_ports[role_port] = port_key
            host = hosts[host_key]
            if not host:
                continue
            if role_port is None:
                raise ManuscriptError(
                    f"{host_key} in development requires {port_key}, the host port "
                    "docker-compose.dev.yml wires to the api container."
                )
            expected = f"{bind}:{role_port}"
            if host != expected:
                raise ManuscriptError(
                    f"{host_key} in development must be {expected} "
                    f"(CB_API_BIND:{port_key})."
                )
        return

    configured = {key: host for key, host in hosts.items() if host}
    for key, host in configured.items():
        _validate_dns_hostname(host, field=key)

    site_raw = values.get(SITE_DOMAIN_KEY, "")
    if site_raw != site_raw.strip():
        raise ManuscriptError(
            f"{SITE_DOMAIN_KEY} cannot have leading or trailing whitespace."
        )
    site = site_raw.lower()
    if site:
        _validate_dns_hostname(site, field=SITE_DOMAIN_KEY)
    if not configured and not site:
        return
    if not site:
        raise ManuscriptError(
            f"{SITE_DOMAIN_KEY} is required in production when "
            f"{' or '.join(configured)} is set. Specify the registrable domain "
            "(e.g. example.com); it is not inferred from the Public Suffix List."
        )

    app = _app_hostname(values)
    for key, host in {"CLAIRE_FQDN": app, **configured}.items():
        if host != site and not host.endswith(f".{site}"):
            raise ManuscriptError(
                f"{key} ({host}) must be {site} or one of its subdomains "
                f"({SITE_DOMAIN_KEY})."
            )

    seen = {app: "CLAIRE_FQDN"}
    for key, host in configured.items():
        if host in seen:
            raise ManuscriptError(
                f"{key} ({host}) must differ from {seen[host]}; role hosts must be distinct."
            )
        seen[host] = key
        if app.endswith(f".{host}"):
            raise ManuscriptError(
                f"{key} ({host}) cannot be a parent domain of the app host "
                f"CLAIRE_FQDN ({app})."
            )


def _validate_cors_origins(
    values: Mapping[str, str],
    *,
    environment: str,
) -> None:
    # Similar to CLAIRE_FQDN, validate the actual container value passed from env_file.
    # Whitespace between items is allowed identically to the application.
    raw = values.get("CLAIRE_CORS_ALLOWED_ORIGINS", "").strip()
    if not raw:
        return
    seen: set[str] = set()
    for origin in (item.strip() for item in raw.split(",")):
        if not origin:
            raise ManuscriptError(
                "CLAIRE_CORS_ALLOWED_ORIGINS cannot contain empty origins."
            )
        if origin in seen:
            raise ManuscriptError(
                f"Duplicate origin in CLAIRE_CORS_ALLOWED_ORIGINS: {origin}"
            )
        parsed = _split_url(origin, field="CLAIRE_CORS_ALLOWED_ORIGINS")
        if parsed.path:
            raise ManuscriptError(
                "CLAIRE_CORS_ALLOWED_ORIGINS cannot include paths."
            )
        if parsed.scheme not in {"http", "https"}:
            raise ManuscriptError(
                "CLAIRE_CORS_ALLOWED_ORIGINS only allows http or https origins."
            )
        if environment == PRODUCTION and parsed.scheme != "https":
            raise ManuscriptError(
                "CLAIRE_CORS_ALLOWED_ORIGINS in production only allows https."
            )
        hostname = parsed.hostname
        if not hostname:
            raise ManuscriptError(
                "CLAIRE_CORS_ALLOWED_ORIGINS requires a hostname."
            )
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            _validate_dns_hostname(
                hostname,
                field="CLAIRE_CORS_ALLOWED_ORIGINS",
            )
        seen.add(origin)


def _validate_fedify_port(values: Mapping[str, str], *, environment: str, port: int) -> None:
    """In development, the host port of the Fedify sidecar must be different from the other host ports."""

    if environment != DEVELOPMENT:
        return
    # The host port is a Compose input, so the process environment wins, the same as CB_API_PORT.
    fedify_port = _parse_role_port(values, FEDIFY_PORT_KEY) or DEFAULT_FEDIFY_PORT
    used = {"CB_API_PORT": port}
    for _role, _host_key, port_key in ROLE_HOST_SETTINGS:
        role_port = _parse_role_port(values, port_key)
        if role_port is not None:
            used[port_key] = role_port
    for key, value in used.items():
        if value == fedify_port:
            raise ManuscriptError(
                f"{FEDIFY_PORT_KEY} ({fedify_port}) must be different from {key}."
            )


def _validate_edge(values: Mapping[str, str], *, environment: str) -> str:
    """Return the lowercase authority of the public origin for the edge service in production, or an empty string in development."""

    if environment == DEVELOPMENT:
        return ""
    fqdn = values.get("CLAIRE_FQDN", "").strip()
    if not fqdn:
        raise ManuscriptError("Edge service requires CLAIRE_FQDN.")
    authority = fqdn.split("://", 1)[1] if "://" in fqdn else fqdn
    authority = authority.rstrip("/").lower()
    if not authority:
        raise ManuscriptError("Edge service requires CLAIRE_FQDN.")
    return authority


def _edge_handle_host(values: Mapping[str, str], *, edge_app_host: str) -> str:
    """Return the ActivityPub handle host (CLAIRE_SITE_DOMAIN, else edge_app_host) for the edge service."""

    if not edge_app_host:
        return ""
    site = values.get(SITE_DOMAIN_KEY, "").strip().lower()
    return site or edge_app_host


def _truthy_flag(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _normalized_claire_authority(values: Mapping[str, str], *, dev: bool) -> str:
    raw = _effective(values, "CLAIRE_FQDN").strip()
    if raw:
        if "://" in raw:
            raw = raw.split("://", 1)[1]
        return raw.rstrip("/").lower()
    bind = _effective(values, "CB_API_BIND").strip() or "127.0.0.1"
    port = _effective(values, "CB_API_PORT").strip() or ("8766" if dev else "8765")
    return f"{bind}:{port}"


def _target_uid_gid(runtime: Runtime) -> tuple[int, int]:
    host_uid = os.getuid() if hasattr(os, "getuid") else 1000
    host_gid = os.getgid() if hasattr(os, "getgid") else 1000
    default_uid = host_uid if host_uid != 0 else 1000
    default_gid = host_gid if host_gid != 0 else 1000
    raw_uid = _effective(runtime.values, "CB_UID").strip()
    raw_gid = _effective(runtime.values, "CB_GID").strip()
    try:
        uid = int(raw_uid) if raw_uid else default_uid
        gid = int(raw_gid) if raw_gid else default_gid
    except ValueError as exc:
        raise ManuscriptError("CB_UID and CB_GID must be integers.") from exc
    return uid, gid


def _align_host_ownership(runtime: Runtime, paths: Sequence[Path]) -> None:
    if not (hasattr(os, "geteuid") and os.geteuid() == 0 and hasattr(os, "chown")):
        return
    uid, gid = _target_uid_gid(runtime)
    for path in paths:
        if path.exists() and not path.is_symlink():
            os.chown(path, uid, gid)


def _prepare_federation_mounts(runtime: Runtime) -> None:
    """Make the host directories that the `fedify` and `media` containers mount.

    Compose does not make these paths (`create_host_path: false`), because Docker makes a missing path as root. The service key file is not made here: `claire migrate` makes it.
    """

    data = resolve_storage(runtime).data
    created: list[Path] = []
    for name, mode in (("run", 0o770), ("fedify", 0o700), ("media_staging", 0o770)):
        path = data / name
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ManuscriptError(f"Federation mount source must be a directory: {path}")
        try:
            path.mkdir(mode=mode, parents=True, exist_ok=True)
            created.append(path)
        except OSError as exc:
            raise ManuscriptError(
                f"Cannot make the federation directory {path}: {exc}"
            ) from exc
    _align_host_ownership(runtime, created)


def _prepare_log_mounts(runtime: Runtime) -> Path:
    """Make the log directory (CB_LOG_DIR) and its subdirectories, and move the log files of an earlier version from <data>/logs/ to <log>/claire/.

    Compose does not make these paths (`create_host_path: false`). A new directory gets mode 0750 and the owner of the services (CB_UID, CB_GID). docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8
    """

    storage = resolve_storage(runtime)
    made: list[Path] = []
    for path in (storage.logs, *(storage.logs / name for name in LOG_SUBDIRS)):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ManuscriptError(f"Log mount source must be a directory: {path}")
        if path.is_dir():
            continue
        try:
            path.mkdir(mode=LOG_DIR_MODE, parents=True)
            os.chmod(path, LOG_DIR_MODE)
        except OSError as exc:
            raise ManuscriptError(f"Cannot make the log directory {path}: {exc}") from exc
        made.append(path)
    _align_host_ownership(runtime, made)
    _move_old_log_files(storage.data / "logs", storage.logs / "claire")
    return storage.logs


def _move_old_log_files(source: Path, target: Path) -> tuple[list[str], list[str]]:
    """Move each file of `source` to `target` when `target` does not have that name, then remove `source` when it is empty.

    Returns (moved names, kept names). A second run gives the same result: the kept files stay in `source`.
    """

    if source.is_symlink() or not source.is_dir():
        return [], []
    moved: list[str] = []
    kept: list[str] = []
    for item in sorted(source.iterdir(), key=lambda entry: entry.name):
        if item.is_symlink() or not item.is_file():
            kept.append(item.name)
            continue
        destination = target / item.name
        if _path_exists(destination):
            kept.append(item.name)
            continue
        try:
            shutil.move(str(item), str(destination))
        except OSError as exc:
            raise ManuscriptError(f"Cannot move the log file {item} to {destination}: {exc}") from exc
        moved.append(item.name)
    if moved:
        print(f"cb-manuscript: Moved {len(moved)} log file(s) from {source} to {target}.")
    if kept:
        print(f"cb-manuscript: Kept {len(kept)} item(s) in {source}: {target} has the same name, or the item is not a regular file: {', '.join(kept)}", file=sys.stderr)
        return moved, kept
    try:
        source.rmdir()
    except OSError as exc:
        raise ManuscriptError(f"Cannot remove the empty directory {source}: {exc}") from exc
    return moved, kept


def load_runtime(layout: Layout, *, legacy_dev: bool = False) -> Runtime:
    base_values = read_dotenv(layout.env)
    environment, values = _resolve_environment(
        layout,
        base_values,
        legacy_dev=legacy_dev,
    )
    dev = environment == DEVELOPMENT

    project = _effective(values, "CB_PROJECT_NAME").strip()
    if not project:
        project = DEFAULT_DEV_PROJECT if dev else DEFAULT_PROJECT
    if not PROJECT_RE.fullmatch(project):
        raise ManuscriptError(
            "CB_PROJECT_NAME must use only lowercase alphanumeric characters, '-', and '_', "
            "and start with a lowercase letter or digit."
        )

    timeout_text = _effective(values, "CB_WAIT_TIMEOUT").strip()
    if not timeout_text:
        timeout_text = str(DEFAULT_WAIT_TIMEOUT)
    try:
        wait_timeout = int(timeout_text)
    except ValueError as exc:
        raise ManuscriptError("CB_WAIT_TIMEOUT must be an integer in seconds.") from exc
    if not 1 <= wait_timeout <= 86400:
        raise ManuscriptError("CB_WAIT_TIMEOUT must be in range 1-86400.")

    parsed_port = _parse_port(values)
    api_bind = _validate_api_bind(values)
    _validate_public_url(
        values,
        environment=environment,
        bind=api_bind,
        port=parsed_port,
    )
    _validate_role_hosts(
        values,
        environment=environment,
        bind=api_bind,
        port=parsed_port,
    )
    _validate_cors_origins(values, environment=environment)

    bot_enabled = bool(_effective(values, "TELEGRAM_BOT_TOKEN").strip())
    _validate_fedify_port(values, environment=environment, port=parsed_port)
    edge_app_host = _validate_edge(values, environment=environment)
    edge_handle_host = _edge_handle_host(values, edge_app_host=edge_app_host)
    return Runtime(
        layout=layout,
        environment=environment,
        values=values,
        project=project,
        wait_timeout=wait_timeout,
        bot_enabled=bot_enabled,
        edge_app_host=edge_app_host,
        edge_handle_host=edge_handle_host,
    )


def _get_provider_from_providers_json(runtime: Runtime) -> str:
    data_dir_str = runtime.values.get("CB_DATA_DIR", "./data").strip()
    data_dir = (runtime.layout.root / data_dir_str).resolve()
    providers_file = data_dir / "providers.json"
    if providers_file.is_file():
        try:
            raw = json.loads(providers_file.read_text(encoding="utf-8"))
            return str(raw.get("active_provider") or "").strip().lower()
        except Exception:
            pass
    return ""


def config_preflight(runtime: Runtime) -> None:
    for path in (*runtime.env_files, *runtime.compose_files):
        if not path.is_file():
            raise ManuscriptError(f"Required file not found: {path}")
    run_compose(runtime, ("config", "--quiet"))


def _atomic_write(path: Path, content: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary_path, mode)
        os.replace(temporary_path, path)
        try:
            directory_fd = os.open(path.parent, os.O_RDONLY)
        except OSError:
            directory_fd = -1
        if directory_fd >= 0:
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def _copy_once(source: Path, target: Path) -> bool:
    if target.exists():
        os.chmod(target, 0o600)
        return False
    if not source.is_file():
        raise ManuscriptError(f"Environment template file not found: {source}")
    _atomic_write(target, source.read_text(encoding="utf-8"), mode=0o600)
    return True


def _ensure_environment_selector(path: Path, expected: str) -> bool:
    """Safely backfill canonical environment selector into existing env file."""

    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    matches: list[tuple[int, str]] = []

    for index, original in enumerate(lines):
        candidate = original.strip()
        if not candidate or candidate.startswith("#"):
            continue
        if candidate.startswith("export "):
            candidate = candidate[7:].lstrip()
        if "=" not in candidate:
            continue
        key, raw = candidate.split("=", 1)
        if key.strip() == ENVIRONMENT_KEY:
            matches.append((index, _dotenv_value(raw, path, index + 1)))

    if len(matches) > 1:
        raise ManuscriptError(f"Duplicate {ENVIRONMENT_KEY} in {path}.")
    if matches:
        index, value = matches[0]
        if value == expected:
            os.chmod(path, 0o600)
            return False
        if value:
            raise ManuscriptError(
                f"{path} {ENVIRONMENT_KEY} must be {expected!r}."
            )
        newline = "\n" if lines[index].endswith("\n") else ""
        lines[index] = f"{ENVIRONMENT_KEY}={expected}{newline}"
    else:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f"{ENVIRONMENT_KEY}={expected}\n")

    _atomic_write(path, "".join(lines), mode=0o600)
    return True


def _sync_missing_env_keys(target_path: Path, template_path: Path) -> list[str]:
    """Safely backfill missing environment variables from template into target env file."""

    if not target_path.is_file() or not template_path.is_file():
        return []

    target_values = read_dotenv(target_path)
    template_text = template_path.read_text(encoding="utf-8")

    blocks: list[tuple[list[str], str, str]] = []
    current_comments: list[str] = []
    for line in template_text.splitlines(keepends=True):
        candidate = line.strip()
        if not candidate:
            current_comments = []
            continue
        if candidate.startswith("#"):
            current_comments.append(line)
            continue
        if candidate.startswith("export "):
            candidate = candidate[7:].lstrip()
        if "=" not in candidate:
            current_comments = []
            continue
        key, _raw = candidate.split("=", 1)
        k = key.strip()
        if k and k not in target_values:
            blocks.append((current_comments, k, line))
        current_comments = []

    if not blocks:
        return []

    target_text = target_path.read_text(encoding="utf-8")
    lines = target_text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"

    missing_keys: list[str] = []
    for comments, key, line in blocks:
        missing_keys.append(key)
        lines.extend(comments)
        lines.append(line)

    _atomic_write(target_path, "".join(lines), mode=0o600)
    return missing_keys


def _sync_environment_files_and_report(layout: Layout) -> dict[str, list[str]]:
    changes = sync_environment_files(layout)
    if changes.get("env"):
        print(f"cb-manuscript: Backfilled environment variables into .env: {', '.join(changes['env'])}")
    if changes.get("dev_env"):
        print(f"cb-manuscript: Backfilled environment variables into .env.dev: {', '.join(changes['dev_env'])}")
    return changes


def sync_environment_files(layout: Layout) -> dict[str, list[str]]:
    """Synchronize both .env and .env.dev with templates and ensure canonical settings."""

    changes: dict[str, list[str]] = {"env": [], "dev_env": []}

    if layout.env.is_file() and layout.env_example.is_file():
        added = _sync_missing_env_keys(layout.env, layout.env_example)
        if added:
            changes["env"].extend(added)
        if _ensure_environment_selector(layout.env, PRODUCTION):
            if ENVIRONMENT_KEY not in changes["env"]:
                changes["env"].append(ENVIRONMENT_KEY)

    dev_example = (
        layout.dev_env_example
        if layout.dev_env_example.is_file()
        else layout.env_example
    )
    if layout.dev_env.is_file() and dev_example.is_file():
        added_dev = _sync_missing_env_keys(layout.dev_env, dev_example)
        if added_dev:
            changes["dev_env"].extend(added_dev)
        if _ensure_environment_selector(layout.dev_env, DEVELOPMENT):
            if ENVIRONMENT_KEY not in changes["dev_env"]:
                changes["dev_env"].append(ENVIRONMENT_KEY)

    return changes


def _normalize_init_boolean(raw: str, *, field: str) -> str:
    cleaned = raw.strip().lower()
    if cleaned in {"1", "true", "yes", "on", "y"}:
        return "1"
    if cleaned in {"0", "false", "no", "off", "n"}:
        return "0"
    raise ManuscriptError(f"{field} must be 0/1 or true/false (got {raw!r}).")


def _normalize_init_fqdn(raw: str) -> str:
    cleaned = raw.strip()
    if "://" in cleaned:
        cleaned = cleaned.split("://", 1)[1]
    cleaned = cleaned.rstrip("/").lower()
    _validate_dns_hostname(cleaned, field="CLAIRE_FQDN")
    return cleaned


def _normalize_init_role_host(raw: str, *, field: str) -> str:
    """A role host from `init`: an empty value stays empty (the role has no host), each other value must be a DNS hostname."""
    cleaned = raw.strip().lower()
    if cleaned:
        _validate_dns_hostname(cleaned, field=field)
    return cleaned


def command_init(
    layout: Layout,
    *,
    dev: bool = False,
    fqdn: str | None = None,
    site_domain: str | None = None,
    usercontent_fqdn: str | None = None,
    media_fqdn: str | None = None,
    api_bind: str | None = None,
    cloudflare_ips_only: str | None = None,
    non_interactive: bool = False,
    input_func: Callable[[str], str] | None = None,
) -> int:
    created_env = _copy_once(layout.env_example, layout.env)
    dev_source = (
        layout.dev_env_example
        if layout.dev_env_example.is_file()
        else layout.env_example
    )
    created_dev_env = _copy_once(dev_source, layout.dev_env)
    changes = sync_environment_files(layout)

    current_env = read_dotenv(layout.env)
    updates: dict[str, str] = {}

    if fqdn is not None:
        updates["CLAIRE_FQDN"] = _normalize_init_fqdn(fqdn)
    if site_domain is not None:
        cleaned_site = site_domain.strip().lower()
        if cleaned_site:
            _validate_dns_hostname(cleaned_site, field=SITE_DOMAIN_KEY)
        updates[SITE_DOMAIN_KEY] = cleaned_site
    for role_host_key, role_host_value in ((USERCONTENT_HOST_KEY, usercontent_fqdn), (MEDIA_HOST_KEY, media_fqdn)):
        if role_host_value is not None:
            updates[role_host_key] = _normalize_init_role_host(role_host_value, field=role_host_key)
    if api_bind is not None:
        updates["CB_API_BIND"] = _validate_api_bind({"CB_API_BIND": api_bind})
    if cloudflare_ips_only is not None:
        updates["CLAIRE_CLOUDFLARE_IPS_ONLY"] = _normalize_init_boolean(cloudflare_ips_only, field="CLAIRE_CLOUDFLARE_IPS_ONLY")

    interactive = (not non_interactive) and (not dev) and _is_interactive_stdin()
    if interactive:
        _input = input_func or input
        if "CLAIRE_FQDN" not in updates:
            current_fqdn = current_env.get("CLAIRE_FQDN", "claire.example.com").strip() or "claire.example.com"
            while True:
                raw_fqdn = _input(f"Public domain FQDN (CLAIRE_FQDN) [{current_fqdn}]: ").strip() or current_fqdn
                try:
                    updates["CLAIRE_FQDN"] = _normalize_init_fqdn(raw_fqdn)
                    break
                except ManuscriptError as exc:
                    print(f"cb-manuscript: {exc}")
        if SITE_DOMAIN_KEY not in updates:
            current_site = current_env.get(SITE_DOMAIN_KEY, "").strip()
            while True:
                raw_site = _input(f"Registrable site & ActivityPub handle domain (CLAIRE_SITE_DOMAIN, optional, '-' to clear) [{current_site}]: ").strip()
                if raw_site == "-":
                    updates[SITE_DOMAIN_KEY] = ""
                    break
                candidate_site = current_site if raw_site == "" else raw_site.lower()
                if not candidate_site:
                    updates[SITE_DOMAIN_KEY] = ""
                    break
                try:
                    _validate_dns_hostname(candidate_site, field=SITE_DOMAIN_KEY)
                    updates[SITE_DOMAIN_KEY] = candidate_site
                    break
                except ManuscriptError as exc:
                    print(f"cb-manuscript: {exc}")
        # A new server starts in network mode, and network mode needs the usercontent host (NEW_SERVER_HOST_NOTICE). '-' gives no host, for a server that is in single mode.
        for role_host_key, prompt_text in (
            (USERCONTENT_HOST_KEY, "Host of the HTML that accounts make (CLAIRE_USERCONTENT_FQDN, necessary for a new server, '-' for none)"),
            (MEDIA_HOST_KEY, "Host of cached media (CLAIRE_MEDIA_FQDN, optional, '-' for none)"),
        ):
            if role_host_key in updates:
                continue
            current_role_host = current_env.get(role_host_key, "").strip()
            while True:
                raw_role_host = _input(f"{prompt_text} [{current_role_host}]: ").strip()
                try:
                    updates[role_host_key] = "" if raw_role_host == "-" else _normalize_init_role_host(raw_role_host or current_role_host, field=role_host_key)
                    break
                except ManuscriptError as exc:
                    print(f"cb-manuscript: {exc}")
        if "CB_API_BIND" not in updates:
            current_bind = current_env.get("CB_API_BIND", "127.0.0.1").strip() or "127.0.0.1"
            while True:
                raw_bind = _input(f"Edge host bind IPv4 (CB_API_BIND) [{current_bind}]: ").strip() or current_bind
                try:
                    updates["CB_API_BIND"] = _validate_api_bind({"CB_API_BIND": raw_bind})
                    break
                except ManuscriptError as exc:
                    print(f"cb-manuscript: {exc}")
        if "CLAIRE_CLOUDFLARE_IPS_ONLY" not in updates:
            current_cf = _truthy_flag(current_env.get("CLAIRE_CLOUDFLARE_IPS_ONLY", "0"))
            prompt_hint = "Y/n" if current_cf else "y/N"
            while True:
                raw_cf = _input(f"Restrict public access to Cloudflare IPs only? [{prompt_hint}]: ").strip()
                if not raw_cf:
                    updates["CLAIRE_CLOUDFLARE_IPS_ONLY"] = "1" if current_cf else "0"
                    break
                try:
                    updates["CLAIRE_CLOUDFLARE_IPS_ONLY"] = _normalize_init_boolean(raw_cf, field="CLAIRE_CLOUDFLARE_IPS_ONLY")
                    break
                except ManuscriptError as exc:
                    print(f"cb-manuscript: {exc}")

    if updates:
        _upsert_dotenv_values(layout.env, updates)

    layout.data.mkdir(parents=True, exist_ok=True)
    layout.certs.mkdir(parents=True, exist_ok=True)
    (Path.home() / ".local" / "bin").mkdir(parents=True, exist_ok=True)

    print(f".env: {'created' if created_env else 'kept'}")
    print(f".env.dev: {'created' if created_dev_env else 'kept'}")
    print(
        f"{ENVIRONMENT_KEY}: "
        f"{'populated' if ENVIRONMENT_KEY in changes['env'] or ENVIRONMENT_KEY in changes['dev_env'] else 'kept'}"
    )
    if updates:
        print(f".env updated: {', '.join(sorted(updates))}")
    print("data/, certs/: ready")
    return 0


class ServerLock(AbstractContextManager["ServerLock"]):
    def __init__(self, runtime: Runtime):
        runtime.layout.state_dir.mkdir(parents=True, exist_ok=True)
        self.path = runtime.layout.state_dir / f"{runtime.project}.lock"
        self._stream = None

    def __enter__(self) -> "ServerLock":
        self._stream = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(self._stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._stream.close()
            self._stream = None
            raise ManuscriptError(
                f"Another cb-manuscript operation is in progress: {self.path}", 73
            ) from exc
        self._stream.seek(0)
        self._stream.truncate()
        self._stream.write(f"pid={os.getpid()}\n")
        self._stream.flush()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:  # noqa: ANN001
        if self._stream is not None:
            fcntl.flock(self._stream.fileno(), fcntl.LOCK_UN)
            self._stream.close()
            self._stream = None


class BackupNamespaceLock(AbstractContextManager["BackupNamespaceLock"]):
    """Serialize the shared daily backup name across production and dev profiles."""

    def __init__(self, layout: Layout):
        layout.state_dir.mkdir(parents=True, exist_ok=True)
        self.path = layout.state_dir / "backups.lock"
        self._stream = None

    def __enter__(self) -> "BackupNamespaceLock":
        self._stream = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(self._stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._stream.close()
            self._stream = None
            raise ManuscriptError(
                f"Another backup/restore operation is in progress: {self.path}", 73
            ) from exc
        self._stream.seek(0)
        self._stream.truncate()
        self._stream.write(f"pid={os.getpid()}\n")
        self._stream.flush()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:  # noqa: ANN001
        if self._stream is not None:
            fcntl.flock(self._stream.fileno(), fcntl.LOCK_UN)
            self._stream.close()
            self._stream = None


@dataclass(frozen=True)
class StorageLayout:
    data: Path
    database_relative: Path
    # The plugin folder of the server administrator (CB_PLUGINS_DIR, mounted read-only at /app/var/plugins). docs/implementation/INGESTION.md section 2.2
    plugins: Path
    # The log directory (CB_LOG_DIR): one subdirectory for each writer (LOG_SUBDIRS). docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8
    logs: Path

    @property
    def database(self) -> Path:
        return self.data / self.database_relative

    def component(self, name: str) -> Path:
        if name == "data":
            return self.data
        if name == "plugins":
            return self.plugins
        if name == "logs":
            return self.logs
        raise ManuscriptError(f"Unsupported backup component: {name}")


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _configured_host_path(runtime: Runtime, key: str, default: str) -> Path:
    raw = _effective(runtime.values, key).strip() or default
    if "\x00" in raw:
        raise ManuscriptError(f"{key} cannot contain NUL characters.")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        if not (raw.startswith("./") or raw.startswith("../")):
            raise ManuscriptError(
                f"{key}={raw!r} is not a valid host bind path. "
                "Use an absolute path or a relative path starting with ./ or ../."
            )
        candidate = runtime.layout.root / candidate
    if candidate.is_symlink():
        raise ManuscriptError(f"{key} top-level path cannot be a symlink: {candidate}")
    return candidate.resolve()


def _database_relative_path(runtime: Runtime) -> Path:
    raw = _effective(runtime.values, "CLAIRE_DB_PATH").strip() or "data/claire.db"
    if "\x00" in raw or "\\" in raw:
        raise ManuscriptError("Invalid CLAIRE_DB_PATH format.")
    source = PurePosixPath(raw)
    if any(part in {"", ".", ".."} for part in source.parts):
        raise ManuscriptError(
            "CLAIRE_DB_PATH must be a normalized path under /app/data."
        )
    if source.is_absolute():
        container_path = source
    else:
        container_path = PurePosixPath("/app") / source
    try:
        relative = container_path.relative_to(PurePosixPath("/app/data"))
    except ValueError as exc:
        raise ManuscriptError(
            "CLAIRE_DB_PATH must be under /app/data in container to be backed up."
        ) from exc
    if not relative.parts:
        raise ManuscriptError("CLAIRE_DB_PATH must be a file path.")
    return Path(*relative.parts)


def resolve_storage(runtime: Runtime) -> StorageLayout:
    data_default = "./.dev/data" if runtime.dev else "./data"
    data = _configured_host_path(runtime, "CB_DATA_DIR", data_default)
    backup_root = runtime.layout.backups.resolve()
    repository = runtime.layout.root.resolve()
    home = Path.home().resolve()

    if data in {Path("/"), repository, home} or len(data.parts) < 3:
        raise ManuscriptError(f"CB_DATA_DIR points to an overly broad path: {data}")
    if _is_within(data, backup_root) or _is_within(backup_root, data):
        raise ManuscriptError(
            f"CB_DATA_DIR and backups directory contain each other and cannot be backed up: {data}"
        )
    plugins_default = "./.dev/var/plugins" if runtime.dev else "./var/plugins"
    plugins = _configured_host_path(runtime, "CB_PLUGINS_DIR", plugins_default)
    project_plugins = (repository / "plugins").resolve()
    if plugins in {Path("/"), repository, home} or len(plugins.parts) < 3:
        raise ManuscriptError(f"CB_PLUGINS_DIR points to an overly broad path: {plugins}")
    for name, other in (("CB_DATA_DIR", data), ("the backups directory", backup_root), ("the project plugin folder", project_plugins)):
        if plugins == other or _is_within(plugins, other) or _is_within(other, plugins):
            raise ManuscriptError(f"CB_PLUGINS_DIR and {name} cannot be identical or nested: {plugins}")
    plugins.mkdir(parents=True, exist_ok=True)
    # The log directory has no default path: the env file gives it (the templates have it, and `update` adds it to an existing env file).
    if not _effective(runtime.values, LOG_DIR_KEY).strip():
        raise ManuscriptError(f"{LOG_DIR_KEY} is required in the env file. Run `./cb-manuscript update` (or `./cb-manuscript init`) to add it from the template.")
    logs = _configured_host_path(runtime, LOG_DIR_KEY, "")
    if logs in {Path("/"), repository, home} or len(logs.parts) < 3:
        raise ManuscriptError(f"{LOG_DIR_KEY} points to an overly broad path: {logs}")
    for name, other in (("CB_DATA_DIR", data), ("CB_PLUGINS_DIR", plugins), ("the backups directory", backup_root), ("the project plugin folder", project_plugins)):
        if logs == other or _is_within(logs, other) or _is_within(other, logs):
            raise ManuscriptError(f"{LOG_DIR_KEY} and {name} cannot be identical or nested: {logs}")
    return StorageLayout(
        data=data,
        database_relative=_database_relative_path(runtime),
        plugins=plugins,
        logs=logs,
    )


def _captured_stdout(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout or ""


def _captured_stderr(result: subprocess.CompletedProcess[str]) -> str:
    return result.stderr or ""


def _read_state(path: Path) -> dict[str, object] | None:
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManuscriptError(f"Cannot read state file: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ManuscriptError(f"Invalid state file format: {path}")
    return value


def _write_embedded_build_commit(layout: Layout, revision: str) -> None:
    """빌드 리비전을 src/claire/BUILD_COMMIT 파일로 기록하여 컨테이너 이미지로 전달한다."""
    try:
        commit_file = layout.root / "src" / "claire" / "BUILD_COMMIT"
        if commit_file.parent.is_dir():
            commit_file.write_text(revision.strip() + "\n", encoding="utf-8")
    except Exception:
        pass


def _cached_or_embedded_revision(layout: Layout) -> str | None:
    # 1. 프로세스 환경변수 우선
    env_commit = os.environ.get("CLAIRE_BUILD_COMMIT", "").strip()
    if env_commit and env_commit.lower() not in {"unknown", "null", "none"}:
        return env_commit

    # 2. 소스 트리에 임베딩된 빌드 커밋 파일 확인
    candidate_files = (
        layout.root / ".git_commit",
        layout.root / "BUILD_COMMIT",
        layout.root / "src" / "claire" / "BUILD_COMMIT",
    )
    for candidate in candidate_files:
        try:
            if candidate.is_file():
                val = candidate.read_text(encoding="utf-8").strip()
                if val and val.lower() not in {"unknown", "null", "none"}:
                    return val
        except Exception:
            pass

    # 3. 이전 배포 상태 기록 확인
    for dev in (False, True):
        try:
            state = _read_state(layout.state_for(dev=dev))
            if state and isinstance(state.get("source_revision"), str):
                prev = str(state["source_revision"]).strip()
                if prev and prev.lower() not in {"unknown", "null", "none"}:
                    return prev
        except Exception:
            pass
    return None


def _source_revision(layout: Layout) -> str | None:
    # 1. An explicit process override has priority.
    env_commit = os.environ.get("CLAIRE_BUILD_COMMIT", "").strip()
    if env_commit and env_commit.lower() not in {"unknown", "null", "none"}:
        return env_commit

    # 2. A Git checkout gives the current HEAD. The embedded BUILD_COMMIT file of a previous build must not hide a new pull.
    try:
        revision = run_command(
            ("git", "rev-parse", "HEAD"),
            cwd=layout.root,
            capture=True,
            check=False,
        )
        value = _captured_stdout(revision).strip()
        if revision.returncode == 0 and value:
            return value
    except ManuscriptError as exc:
        if exc.exit_code != 127:
            raise

    # 3. A source tree without Git uses the embedded file or the previous state.
    return _cached_or_embedded_revision(layout)


def _profile_state(runtime: Runtime) -> dict[str, object] | None:
    return _read_state(runtime.layout.state_for(dev=runtime.dev))


def _require_stable_project(runtime: Runtime, state: Mapping[str, object]) -> None:
    previous = state.get("project")
    if isinstance(previous, str) and previous and previous != runtime.project:
        state_path = runtime.layout.state_for(dev=runtime.dev)
        raise ManuscriptError(
            f"CB_PROJECT_NAME was changed from {previous!r} to {runtime.project!r}. "
            "Aborting to prevent duplicate stacks. Run `cb-manuscript down` with the previous "
            f"name, verify the transition, and remove {state_path}."
        )


def _record_success(
    runtime: Runtime, *, action: str, previous_revision: str | None
) -> None:
    image = _effective(runtime.values, "CB_IMAGE").strip() or "claire-bible"
    tag = _effective(runtime.values, "CB_IMAGE_TAG").strip() or "local"
    state = {
        "schema_version": 1,
        "cli_version": VERSION,
        "action": action,
        "profile": runtime.environment,
        "project": runtime.project,
        "image": f"{image}:{tag}",
        "source_revision": _source_revision(runtime.layout),
        "previous_source_revision": previous_revision,
        "updated_at": _utc_text(time.time()),
    }
    _atomic_write(
        runtime.layout.state_for(dev=runtime.dev),
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        mode=0o600,
    )


def update_source(layout: Layout) -> None:
    status = run_command(
        ("git", "status", "--porcelain", "--untracked-files=normal"),
        cwd=layout.root,
        capture=True,
    )
    if _captured_stdout(status).strip():
        raise ManuscriptError(
            "Working tree is not clean. Aborting update. Commit or stash your changes."
        )

    upstream = run_command(
        (
            "git",
            "rev-parse",
            "--abbrev-ref",
            "--symbolic-full-name",
            "@{upstream}",
        ),
        cwd=layout.root,
        capture=True,
        check=False,
    )
    if upstream.returncode or not _captured_stdout(upstream).strip():
        raise ManuscriptError("Current branch has no upstream to update from.")
    run_command(("git", "pull", "--ff-only"), cwd=layout.root)


def stop_legacy_containers(layout: Layout) -> list[str]:
    """Stop, but never remove, exact-name containers from the legacy stack."""

    stopped: list[str] = []
    try:
        for name in LEGACY_CONTAINERS:
            found = run_command(
                ("docker", "ps", "-q", "--filter", f"name=^/{name}$"),
                cwd=layout.root,
                capture=True,
            )
            if not _captured_stdout(found).strip():
                continue
            run_command(("docker", "stop", name), cwd=layout.root)
            stopped.append(name)
    except BaseException:
        for name in stopped:
            run_command(("docker", "start", name), cwd=layout.root, check=False)
        raise
    return stopped


def _resume_after_failed_transition(
    runtime: Runtime,
    *,
    project_stopped: Sequence[str],
    legacy_stopped: Sequence[str],
) -> None:
    if project_stopped:
        run_command(
            ("docker", "start", *project_stopped),
            cwd=runtime.layout.root,
            check=False,
        )
    for name in legacy_stopped:
        run_command(("docker", "start", name), cwd=runtime.layout.root, check=False)


def _stop_current_project(runtime: Runtime) -> tuple[str, ...]:
    running = run_compose(
        runtime,
        ("ps", "-q"),
        all_profiles=True,
        capture=True,
    )
    compose_ids = _captured_stdout(running).split()
    labeled = run_command(
        ("docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={runtime.project}"),
        cwd=runtime.layout.root,
        capture=True,
    )
    labeled_ids = _captured_stdout(labeled).split()
    container_ids = tuple(dict.fromkeys([*compose_ids, *labeled_ids]))
    if not container_ids:
        return ()
    orphan_ids = [cid for cid in labeled_ids if cid not in set(compose_ids)]
    try:
        if compose_ids:
            run_compose(runtime, ("stop",), all_profiles=True)
        if orphan_ids:
            run_command(("docker", "stop", *orphan_ids), cwd=runtime.layout.root)
    except BaseException:
        run_command(
            ("docker", "start", *container_ids),
            cwd=runtime.layout.root,
            check=False,
        )
        raise
    return container_ids


@dataclass(frozen=True)
class QuiescedContainers:
    project: tuple[str, ...]
    legacy: tuple[str, ...]


def _quiesce_writers(runtime: Runtime) -> QuiescedContainers:
    project = _stop_current_project(runtime)
    try:
        legacy = tuple(stop_legacy_containers(runtime.layout))
    except BaseException:
        _resume_after_failed_transition(
            runtime,
            project_stopped=project,
            legacy_stopped=(),
        )
        raise
    return QuiescedContainers(project=project, legacy=legacy)


def _resume_writers(
    runtime: Runtime, containers: QuiescedContainers
) -> list[str]:
    failures: list[str] = []
    if containers.project:
        result = run_command(
            ("docker", "start", *containers.project),
            cwd=runtime.layout.root,
            capture=True,
            check=False,
        )
        if result.returncode:
            failures.append("Compose project containers")
    for name in containers.legacy:
        result = run_command(
            ("docker", "start", name),
            cwd=runtime.layout.root,
            capture=True,
            check=False,
        )
        if result.returncode:
            failures.append(name)
    return failures


def _stop_captured_writers(
    runtime: Runtime, containers: QuiescedContainers
) -> None:
    if containers.project:
        run_command(
            ("docker", "stop", *containers.project),
            cwd=runtime.layout.root,
            check=False,
        )
    for name in containers.legacy:
        run_command(
            ("docker", "stop", name),
            cwd=runtime.layout.root,
            check=False,
        )


@contextmanager
def _writers_stopped(runtime: Runtime) -> Iterator[QuiescedContainers]:
    containers = _quiesce_writers(runtime)
    try:
        yield containers
    except BaseException:
        failures = _resume_writers(runtime, containers)
        if failures:
            print(
                "cb-manuscript: Failed to resume writers after error: "
                + ", ".join(failures),
                file=sys.stderr,
            )
        raise
    else:
        failures = _resume_writers(runtime, containers)
        if failures:
            raise ManuscriptError(
                "Backup was created, but failed to resume writers: "
                + ", ".join(failures)
            )


def _lstat(path: Path) -> os.stat_result:
    try:
        return path.lstat()
    except FileNotFoundError as exc:
        raise ManuscriptError(f"Path does not exist: {path}") from exc
    except OSError as exc:
        raise ManuscriptError(f"Cannot inspect path: {path}: {exc}") from exc


def _assert_regular_directory(path: Path, *, label: str) -> None:
    mode = _lstat(path).st_mode
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        raise ManuscriptError(f"{label} must be a regular directory, not a symlink: {path}")


def _assert_regular_file(path: Path, *, label: str) -> None:
    mode = _lstat(path).st_mode
    if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
        raise ManuscriptError(f"{label} must be a regular file, not a symlink: {path}")


def _remove_path(path: Path) -> None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return
    if stat.S_ISDIR(mode) and not stat.S_ISLNK(mode):
        shutil.rmtree(path)
    else:
        path.unlink()


def _copy_path_safely(
    source: Path,
    destination: Path,
    *,
    relative: Path = Path(),
    excluded: frozenset[Path] = frozenset(),
) -> None:
    for skipped in excluded:
        if relative == skipped or _is_within(relative, skipped):
            return

    source_stat = _lstat(source)
    mode = source_stat.st_mode
    if stat.S_ISLNK(mode):
        raise ManuscriptError(f"Symlink found in backup source: {source}")
    if stat.S_ISREG(mode):
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination, follow_symlinks=False)
        return
    if not stat.S_ISDIR(mode):
        raise ManuscriptError(f"Special file found in backup source: {source}")

    destination.mkdir(parents=True, exist_ok=True)
    os.chmod(destination, stat.S_IMODE(mode))
    try:
        children = sorted(source.iterdir(), key=lambda item: item.name)
    except OSError as exc:
        raise ManuscriptError(f"Cannot read directory: {source}: {exc}") from exc
    for child in children:
        child_relative = relative / child.name
        _copy_path_safely(
            child,
            destination / child.name,
            relative=child_relative,
            excluded=excluded,
        )


def _sqlite_uri(path: Path) -> str:
    return "file:" + quote(str(path), safe="/") + "?mode=ro"


_SQLITE_META_TABLES = frozenset({"meta", "client_meta"})


def _validate_sqlite_database(
    path: Path,
    *,
    meta_table: str = "meta",
) -> dict[str, object]:
    if meta_table not in _SQLITE_META_TABLES:
        raise ValueError(f"Unsupported SQLite metadata table: {meta_table}")
    _assert_regular_file(path, label="SQLite DB")
    try:
        conn = sqlite3.connect(_sqlite_uri(path), uri=True, timeout=5.0)
        try:
            quick_rows = [str(row[0]) for row in conn.execute("PRAGMA quick_check")]
            if quick_rows != ["ok"]:
                raise ManuscriptError(
                    f"SQLite quick_check failed: {path}: {quick_rows[:5]}"
                )
            foreign_keys = conn.execute("PRAGMA foreign_key_check").fetchmany(10)
            if foreign_keys:
                raise ManuscriptError(
                    f"SQLite foreign_key_check failed: {path}: "
                    f"{foreign_keys[:5]}"
                )
            row = conn.execute(
                f"SELECT value FROM {meta_table} WHERE key='schema_version'"
            ).fetchone()
            if row is None:
                raise ManuscriptError(
                    f"SQLite schema_version not found: {path}"
                )
            try:
                schema_version = int(row[0])
            except (TypeError, ValueError) as exc:
                raise ManuscriptError(
                    f"Invalid SQLite schema_version: {path}: {row[0]!r}"
                ) from exc
            lineage_row = conn.execute(
                f"SELECT value FROM {meta_table} WHERE key='schema_lineage'"
            ).fetchone()
            schema_lineage = (
                str(lineage_row[0]) if lineage_row is not None else None
            )
        finally:
            conn.close()
    except ManuscriptError:
        raise
    except sqlite3.Error as exc:
        raise ManuscriptError(f"Cannot validate SQLite database: {path}: {exc}") from exc
    return {
        "path": "",
        "schema_version": schema_version,
        "schema_lineage": schema_lineage,
        "quick_check": "ok",
        "foreign_key_check": "ok",
    }


def _snapshot_database(
    source: Path,
    destination: Path,
    *,
    meta_table: str = "meta",
) -> dict[str, object]:
    source_stat = _lstat(source)
    if stat.S_ISLNK(source_stat.st_mode) or not stat.S_ISREG(source_stat.st_mode):
        raise ManuscriptError(f"SQLite database is not a regular file: {source}")
    _validate_sqlite_database(source, meta_table=meta_table)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise ManuscriptError(f"SQLite snapshot destination already exists: {destination}")
    source_conn = None
    destination_conn = None
    try:
        source_conn = sqlite3.connect(_sqlite_uri(source), uri=True, timeout=5.0)
        destination_conn = sqlite3.connect(str(destination))
        source_conn.backup(destination_conn)
        mode = destination_conn.execute("PRAGMA journal_mode=DELETE").fetchone()
        if mode is None or str(mode[0]).lower() != "delete":
            raise ManuscriptError(
                "Failed to create SQLite snapshot in single-file DELETE journal mode."
            )
    except sqlite3.Error as exc:
        _remove_path(destination)
        raise ManuscriptError(f"Failed to create SQLite snapshot: {exc}") from exc
    finally:
        if destination_conn is not None:
            destination_conn.close()
        if source_conn is not None:
            source_conn.close()
    _remove_path(Path(str(destination) + "-wal"))
    _remove_path(Path(str(destination) + "-shm"))
    os.chmod(destination, stat.S_IMODE(source_stat.st_mode))
    return _validate_sqlite_database(destination, meta_table=meta_table)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError as exc:
        raise ManuscriptError(f"Cannot compute hash for file: {path}: {exc}") from exc
    return digest.hexdigest()


def _scan_payload(payload: Path) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []

    def visit(path: Path) -> None:
        path_stat = _lstat(path)
        relative = path.relative_to(payload).as_posix()
        mode = path_stat.st_mode
        if stat.S_ISLNK(mode):
            raise ManuscriptError(f"Symlink found in backup payload: {relative}")
        if stat.S_ISDIR(mode):
            entries.append(
                {
                    "path": relative,
                    "type": "directory",
                    "mode": f"{stat.S_IMODE(mode):04o}",
                }
            )
            for child in sorted(path.iterdir(), key=lambda item: item.name):
                visit(child)
            return
        if stat.S_ISREG(mode):
            entries.append(
                {
                    "path": relative,
                    "type": "file",
                    "size": path_stat.st_size,
                    "mode": f"{stat.S_IMODE(mode):04o}",
                    "sha256": _sha256(path),
                }
            )
            return
        raise ManuscriptError(f"Special file found in backup payload: {relative}")

    _assert_regular_directory(payload, label="backup payload")
    for child in sorted(payload.iterdir(), key=lambda item: item.name):
        visit(child)
    return entries


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_text(ts: float) -> str:
    """TR1 text of Unix seconds: ``2026-11-30T13:04:33.215Z``. The same result as claire.core.timefmt.utc_text (this file cannot import claire)."""
    dt = datetime.fromtimestamp(float(ts), tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _utc_file_stamp(ts: float) -> str:
    """UTC stamp for file and directory names: ``20261130T130433Z``. The same result as claire.core.timefmt.utc_file_stamp."""
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _backup_id() -> str:
    return "cb-" + _utc_file_stamp(_utc_now().timestamp())


def _current_schema_version(layout: Layout) -> int:
    path = layout.root / "src" / "claire" / "store" / "db.py"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManuscriptError(f"Cannot read current DB schema version: {path}") from exc
    match = re.search(r"(?m)^SCHEMA_VERSION\s*=\s*([0-9]+)\s*$", text)
    if match is None:
        raise ManuscriptError(f"Current DB schema version not found: {path}")
    return int(match.group(1))


def _current_schema_lineage(layout: Layout) -> str:
    path = layout.root / "src" / "claire" / "store" / "db.py"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManuscriptError(f"Cannot read current DB schema lineage: {path}") from exc
    match = re.search(
        r'(?m)^SCHEMA_LINEAGE\s*=\s*["\']([^"\']+)["\']\s*$',
        text,
    )
    if match is None:
        raise ManuscriptError(f"Current DB schema lineage not found: {path}")
    return match.group(1)


def _backup_paths(layout: Layout, backup_id: str) -> tuple[Path, Path]:
    return (
        layout.backups / backup_id,
        layout.backups / f"{backup_id}{BACKUP_ARCHIVE_SUFFIX}",
    )


def _path_exists(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _validate_backup_manifest(root: Path) -> dict[str, object]:
    _assert_regular_directory(root, label="backup")
    top_level = {child.name for child in root.iterdir()}
    if top_level != {"manifest.json", "payload"}:
        raise ManuscriptError(
            "Backup root must contain only manifest.json and payload."
        )

    manifest_path = root / "manifest.json"
    _assert_regular_file(manifest_path, label="backup manifest")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManuscriptError(f"Cannot read backup manifest: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ManuscriptError("Backup manifest must be a JSON object.")
    if manifest.get("format_version") != BACKUP_FORMAT_VERSION:
        raise ManuscriptError(
            f"Unsupported backup format_version: "
            f"{manifest.get('format_version')!r}"
        )
    backup_id = manifest.get("id")
    if not isinstance(backup_id, str) or not BACKUP_ID_RE.fullmatch(backup_id):
        raise ManuscriptError(f"Invalid backup id format: {backup_id!r}")
    for key in ("created_at", "profile", "project", "cb_manuscript_version"):
        if not isinstance(manifest.get(key), str) or not manifest[key]:
            raise ManuscriptError(f"Invalid {key} value in backup manifest.")

    allowed_manifest_components = (*BACKUP_COMPONENTS, "rauthy")
    raw_components = manifest.get("components")
    if (
        not isinstance(raw_components, list)
        or not raw_components
        or any(component not in allowed_manifest_components for component in raw_components)
        or len(set(raw_components)) != len(raw_components)
    ):
        raise ManuscriptError("Invalid components value in backup manifest.")
    components = tuple(raw_components)
    if tuple(component for component in allowed_manifest_components if component in components) != components:
        raise ManuscriptError("Invalid components order in backup manifest.")

    raw_entries = manifest.get("entries")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ManuscriptError("No entries found in backup manifest.")
    expected: dict[str, dict[str, object]] = {}
    for value in raw_entries:
        if not isinstance(value, dict):
            raise ManuscriptError("Invalid backup manifest entry format.")
        raw_path = value.get("path")
        entry_type = value.get("type")
        entry_mode = value.get("mode")
        if not isinstance(raw_path, str) or not raw_path:
            raise ManuscriptError("Invalid backup manifest entry path.")
        logical = PurePosixPath(raw_path)
        if (
            logical.is_absolute()
            or any(part in {"", ".", ".."} for part in logical.parts)
            or logical.as_posix() != raw_path
            or logical.parts[0] not in components
        ):
            raise ManuscriptError(f"Unsafe backup entry path: {raw_path!r}")
        if raw_path in expected:
            raise ManuscriptError(f"Duplicate backup entry path: {raw_path}")
        if (
            entry_type not in {"file", "directory"}
            or not isinstance(entry_mode, str)
            or re.fullmatch(r"[0-7]{4}", entry_mode) is None
        ):
            raise ManuscriptError(f"Invalid backup entry metadata: {raw_path}")
        required = {"path", "type", "mode"}
        if entry_type == "file":
            required.update(("size", "sha256"))
            size = value.get("size")
            digest = value.get("sha256")
            if (
                not isinstance(size, int)
                or isinstance(size, bool)
                or size < 0
                or not isinstance(digest, str)
                or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            ):
                raise ManuscriptError(
                    f"Invalid backup file metadata: {raw_path}"
                )
        if set(value) != required:
            raise ManuscriptError(
                f"Unknown field in backup entry: {raw_path}"
            )
        if raw_path == "data/auth/master.key" or raw_path.endswith("/master.key") or raw_path == "master.key":
            raise ManuscriptError(f"Backup manifest must not contain master.key: {raw_path}")
        expected[raw_path] = value

    payload = root / "payload"
    actual_entries = _scan_payload(payload)
    actual = {entry["path"]: entry for entry in actual_entries}
    for actual_path in actual:
        if actual_path == "data/auth/master.key" or actual_path.endswith("/master.key") or actual_path == "master.key":
            raise ManuscriptError(f"Backup payload must not contain master.key: {actual_path}")
    if expected != actual:
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        changed = sorted(
            path
            for path in set(expected) & set(actual)
            if expected[path] != actual[path]
        )
        raise ManuscriptError(
            "Backup payload integrity verification failed"
            f" (missing={missing[:3]}, extra={extra[:3]}, changed={changed[:3]})."
        )
    for component in components:
        entry = expected.get(component)
        if entry is None or entry.get("type") != "directory":
            raise ManuscriptError(f"Missing backup component: {component}")

    file_entries = [entry for entry in actual_entries if entry["type"] == "file"]
    totals = manifest.get("totals")
    expected_totals = {
        "files": len(file_entries),
        "bytes": sum(int(entry["size"]) for entry in file_entries),
    }
    if totals != expected_totals:
        raise ManuscriptError("Backup manifest totals do not match payload.")

    database = manifest.get("database")
    if "data" in components:
        if not isinstance(database, dict):
            raise ManuscriptError("Data backup is missing database metadata.")
        database_path = database.get("path")
        if not isinstance(database_path, str):
            raise ManuscriptError("Invalid database path metadata.")
        logical_database = PurePosixPath(database_path)
        if (
            logical_database.is_absolute()
            or not logical_database.parts
            or logical_database.parts[0] != "data"
            or any(part in {"", ".", ".."} for part in logical_database.parts)
        ):
            raise ManuscriptError("Unsafe database path metadata.")
        report = _validate_sqlite_database(
            payload / Path(*logical_database.parts)
        )
        if (
            database.get("quick_check") != "ok"
            or database.get("foreign_key_check") != "ok"
            or database.get("schema_version") != report["schema_version"]
            or database.get("schema_lineage") != report["schema_lineage"]
            or frozenset(database) not in {
                frozenset(
                    {"path", "schema_version", "quick_check", "foreign_key_check"}
                ),
                frozenset(
                    {
                        "path",
                        "schema_version",
                        "schema_lineage",
                        "quick_check",
                        "foreign_key_check",
                    }
                ),
            }
        ):
            raise ManuscriptError("Database metadata does not match actual database.")
    elif database is not None:
        raise ManuscriptError("Backup without data component contains database metadata.")

    return manifest


def _build_backup_staging(
    runtime: Runtime,
    storage: StorageLayout,
    components: tuple[str, ...],
    staging: Path,
    backup_id: str,
) -> dict[str, object]:
    staging.mkdir(mode=0o700)
    payload = staging / "payload"
    payload.mkdir(mode=0o700)
    database_report: dict[str, object] | None = None

    for component in components:
        source = storage.component(component)
        _assert_regular_directory(source, label=f"{component} source")
        excluded: frozenset[Path] = frozenset()
        if component == "data":
            database = storage.database_relative
            excluded = frozenset(
                {
                    Path("backups"),
                    Path("offsite-backups"),
                    Path("checkpoints"),
                    database,
                    Path(str(database) + "-wal"),
                    Path(str(database) + "-shm"),
                    # client.db next to claire.db (DATA_STORE_LAYOUT_DESIGN.md, RD27): a snapshot below, not a copy of a live file.
                    database.parent / "client.db",
                    database.parent / "client.db-wal",
                    database.parent / "client.db-shm",
                    Path("auth/master.key"),
                    Path("auth/rauthy"),
                    Path("auth/auth.db"),
                    Path("auth/auth.db-wal"),
                    Path("auth/auth.db-shm"),
                    # Fedify sidecar runtime tree, media staging tree, and legacy Rauthy cold archive trees.
                    Path("run"),
                    Path("fedify"),
                    Path("media_staging"),
                    Path("rauthy"),
                    Path("auth/fedify_service.key"),
                    Path("auth/media_service.key"),
                    Path("auth/bot_service.key"),
                    # Disposable HuggingFace/Docling hub model caches contain symlinks, and graph-intel caches are rebuildable.
                    Path("cache"),
                }
            )
        _copy_path_safely(
            source,
            payload / component,
            excluded=excluded,
        )
        if component == "data":
            database_report = _snapshot_database(
                storage.database,
                payload / "data" / storage.database_relative,
            )
            database_report["path"] = (
                PurePosixPath("data")
                .joinpath(*storage.database_relative.parts)
                .as_posix()
            )
            client_db_path = storage.database.parent / "client.db"
            if client_db_path.exists():
                _snapshot_database(
                    client_db_path,
                    payload / "data" / storage.database_relative.parent / "client.db",
                    meta_table="client_meta",
                )
            auth_db_path = storage.data / "auth" / "auth.db"
            if auth_db_path.exists():
                _snapshot_database(
                    auth_db_path,
                    payload / "data" / "auth" / "auth.db",
                    meta_table="meta",
                )

    entries = _scan_payload(payload)
    files = [entry for entry in entries if entry["type"] == "file"]
    manifest: dict[str, object] = {
        "format_version": BACKUP_FORMAT_VERSION,
        "id": backup_id,
        "kind": "manual",
        "created_at": _utc_text(_utc_now().timestamp()),
        "profile": "development" if runtime.dev else "production",
        "project": runtime.project,
        "cb_manuscript_version": VERSION,
        "source_revision": _source_revision(runtime.layout),
        "components": list(components),
        "database": database_report,
        "entries": entries,
        "totals": {
            "files": len(files),
            "bytes": sum(int(entry["size"]) for entry in files),
        },
    }
    _atomic_write(
        staging / "manifest.json",
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        mode=0o600,
    )
    _validate_backup_manifest(staging)
    return manifest


def _create_backup_archive(source: Path, destination: Path) -> None:
    if _path_exists(destination):
        raise ManuscriptError(f"Archive staging file already exists: {destination}")
    try:
        with tarfile.open(destination, mode="w:gz") as archive:
            archive.dereference = True
            archive.add(source / "manifest.json", arcname="manifest.json")
            archive.add(source / "payload", arcname="payload")
        os.chmod(destination, 0o600)
        with destination.open("rb") as stream:
            os.fsync(stream.fileno())
    except (OSError, tarfile.TarError) as exc:
        _remove_path(destination)
        raise ManuscriptError(f"Failed to create backup archive: {exc}") from exc


def _safe_extract_archive(source: Path, destination: Path) -> None:
    _assert_regular_file(source, label="backup archive")
    try:
        with tarfile.open(source, mode="r:*") as archive:
            members = archive.getmembers()
            normalized: set[str] = set()
            for member in members:
                raw = member.name.rstrip("/")
                logical = PurePosixPath(raw)
                if (
                    not raw
                    or logical.is_absolute()
                    or any(part in {"", ".", ".."} for part in logical.parts)
                    or logical.as_posix() != raw
                    or raw in normalized
                    or logical.parts[0] not in {"manifest.json", "payload"}
                ):
                    raise ManuscriptError(
                        f"Unsafe or duplicate archive member: {member.name!r}"
                    )
                if not (member.isdir() or member.isfile()):
                    raise ManuscriptError(
                        f"Links and special files are not allowed in archive: {member.name}"
                    )
                normalized.add(raw)

            for member in members:
                raw = member.name.rstrip("/")
                target = destination / Path(*PurePosixPath(raw).parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    os.chmod(target, member.mode & 0o7777)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                source_stream = archive.extractfile(member)
                if source_stream is None:
                    raise ManuscriptError(
                        f"Cannot read archive member: {member.name}"
                    )
                with source_stream, target.open("xb") as output:
                    shutil.copyfileobj(source_stream, output, length=1024 * 1024)
                os.chmod(target, member.mode & 0o7777)
    except ManuscriptError:
        raise
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise ManuscriptError(f"Cannot read backup archive: {exc}") from exc


@contextmanager
def _materialized_backup(
    source: Path,
    *,
    temporary_parent: Path | None = None,
) -> Iterator[tuple[Path, dict[str, object]]]:
    source_stat = _lstat(source)
    if stat.S_ISLNK(source_stat.st_mode):
        raise ManuscriptError(f"Backup source cannot be a symlink: {source}")
    if temporary_parent is not None:
        temporary_parent.mkdir(parents=True, exist_ok=True)
        os.chmod(temporary_parent, 0o700)
    with tempfile.TemporaryDirectory(
        prefix="cb-manuscript-restore-",
        dir=temporary_parent,
    ) as temporary:
        materialized = Path(temporary) / "backup"
        if stat.S_ISDIR(source_stat.st_mode):
            _copy_path_safely(source, materialized)
        elif stat.S_ISREG(source_stat.st_mode):
            materialized.mkdir(mode=0o700)
            _safe_extract_archive(source, materialized)
        else:
            raise ManuscriptError(
                f"Backup source must be a regular file or directory: {source}"
            )
        manifest = _validate_backup_manifest(materialized)
        yield materialized, manifest


def _publish_backup(
    new_artifact: Path,
    target: Path,
    *,
    conflicting_paths: Sequence[Path],
    replace: bool,
) -> None:
    existing = [path for path in conflicting_paths if _path_exists(path)]
    if existing and not replace:
        raise ManuscriptError(
            "Backup already exists: "
            + ", ".join(str(path) for path in existing)
            + ". Specify --replace to overwrite."
        )
    for path in existing:
        mode = _lstat(path).st_mode
        if stat.S_ISLNK(mode) or not (
            stat.S_ISDIR(mode) or stat.S_ISREG(mode)
        ):
            raise ManuscriptError(f"Existing backup format is unsafe: {path}")

    token = secrets.token_hex(8)
    moved: list[tuple[Path, Path]] = []
    published = False
    try:
        for path in existing:
            old = path.parent / f".{path.name}.replace-{token}"
            os.replace(path, old)
            moved.append((path, old))
        os.replace(new_artifact, target)
        published = True
        directory_fd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException:
        if published:
            _remove_path(target)
        for original, old in reversed(moved):
            if _path_exists(old):
                os.replace(old, original)
        raise
    for _original, old in moved:
        _remove_path(old)


def _selected_components(raw: Sequence[str] | None, *, with_logs: bool = False) -> tuple[str, ...]:
    selected = set(raw or BACKUP_STANDARD_COMPONENTS)
    if not selected or not selected.issubset(BACKUP_STANDARD_COMPONENTS):
        raise ManuscriptError("Backup component must be data or plugins. Use --with-logs to add the log directory.")
    if with_logs:
        selected.add("logs")
    return tuple(component for component in BACKUP_COMPONENTS if component in selected)


def command_backup(
    runtime: Runtime,
    *,
    output_format: str,
    raw_components: Sequence[str] | None,
    replace: bool,
    with_logs: bool = False,
) -> int:
    components = _selected_components(raw_components, with_logs=with_logs)
    with BackupNamespaceLock(runtime.layout), ServerLock(runtime):
        config_preflight(runtime)
        storage = resolve_storage(runtime)
        runtime.layout.backups.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(runtime.layout.backups, 0o700)
        backup_id = _backup_id()
        directory_target, archive_target = _backup_paths(runtime.layout, backup_id)
        target = (
            directory_target if output_format == "directory" else archive_target
        )
        conflicts = (directory_target, archive_target)
        existing = [path for path in conflicts if _path_exists(path)]
        if existing and not replace:
            raise ManuscriptError(
                "Backup already exists: "
                + ", ".join(str(path) for path in existing)
                + ". Specify --replace to overwrite."
            )

        for component in components:
            _assert_regular_directory(
                storage.component(component),
                label=f"{component} source",
            )
        if "data" in components:
            _validate_sqlite_database(storage.database)
            client_db_path = storage.database.parent / "client.db"
            if client_db_path.exists():
                _validate_sqlite_database(client_db_path, meta_table="client_meta")
            auth_db_path = storage.data / "auth" / "auth.db"
            if auth_db_path.exists():
                _validate_sqlite_database(auth_db_path, meta_table="meta")

        token = secrets.token_hex(8)
        staging = runtime.layout.backups / f".{backup_id}.staging-{token}"
        archive_staging = (
            runtime.layout.backups / f".{backup_id}.archive-{token}.tmp"
        )
        try:
            with _writers_stopped(runtime):
                _build_backup_staging(
                    runtime,
                    storage,
                    components,
                    staging,
                    backup_id,
                )
                if output_format == "archive":
                    _create_backup_archive(staging, archive_staging)
                    with _materialized_backup(
                        archive_staging,
                        temporary_parent=runtime.layout.state_dir,
                    ):
                        pass
                    new_artifact = archive_staging
                else:
                    new_artifact = staging
                _publish_backup(
                    new_artifact,
                    target,
                    conflicting_paths=conflicts,
                    replace=replace,
                )
        finally:
            _remove_path(staging)
            _remove_path(archive_staging)

    print(f"Backup completed: {target}")
    print(f"  id={backup_id} · format={output_format} · components={','.join(components)}")
    if "data" in components:
        print("  NOTICE: data/auth/master.key is excluded from the backup archive.")
        print("  Store the master key (or CLAIRE_SECRET_KEY) separately in a secure offsite location.")
    return 0


def _verify_component_copy(
    root: Path,
    component: str,
    manifest: Mapping[str, object],
) -> None:
    expected_entries = manifest.get("entries")
    if not isinstance(expected_entries, list):
        raise ManuscriptError("Invalid backup manifest entries.")
    expected = {
        str(entry["path"]): entry
        for entry in expected_entries
        if isinstance(entry, dict)
        and isinstance(entry.get("path"), str)
        and (
            entry["path"] == component
            or str(entry["path"]).startswith(component + "/")
        )
    }
    actual: dict[str, dict[str, object]] = {}

    def visit(path: Path, logical: PurePosixPath) -> None:
        path_stat = _lstat(path)
        mode = path_stat.st_mode
        key = logical.as_posix()
        if stat.S_ISLNK(mode):
            raise ManuscriptError(f"Symlink found in restore staging: {key}")
        if stat.S_ISDIR(mode):
            actual[key] = {
                "path": key,
                "type": "directory",
                "mode": f"{stat.S_IMODE(mode):04o}",
            }
            for child in sorted(path.iterdir(), key=lambda item: item.name):
                visit(child, logical / child.name)
            return
        if stat.S_ISREG(mode):
            actual[key] = {
                "path": key,
                "type": "file",
                "size": path_stat.st_size,
                "mode": f"{stat.S_IMODE(mode):04o}",
                "sha256": _sha256(path),
            }
            return
        raise ManuscriptError(f"Special file found in restore staging: {key}")

    visit(root, PurePosixPath(component))
    if expected != actual:
        raise ManuscriptError(
            f"{component} restore staging does not match backup manifest."
        )


@dataclass
class RestoreSwap:
    component: str
    target: Path
    staging: Path
    rollback: Path
    had_original: bool = False
    installed: bool = False


def _prepare_restore_swaps(
    materialized: Path,
    manifest: Mapping[str, object],
    storage: StorageLayout,
    components: tuple[str, ...],
) -> list[RestoreSwap]:
    token = secrets.token_hex(8)
    swaps: list[RestoreSwap] = []
    try:
        for component in components:
            target = storage.component(component)
            target.parent.mkdir(parents=True, exist_ok=True)
            staging = target.parent / f".{target.name}.cb-restore-new-{token}"
            rollback = target.parent / f".{target.name}.cb-restore-old-{token}"
            if _path_exists(staging) or _path_exists(rollback):
                raise ManuscriptError("Restore staging path conflict occurred.")
            _copy_path_safely(
                materialized / "payload" / component,
                staging,
            )
            _verify_component_copy(staging, component, manifest)
            if component == "data":
                existing_key = target / "auth" / "master.key"
                if existing_key.is_file() and not stat.S_ISLNK(existing_key.stat().st_mode):
                    staging_auth = staging / "auth"
                    staging_auth.mkdir(mode=0o700, parents=True, exist_ok=True)
                    try:
                        os.chmod(staging_auth, 0o700)
                    except OSError:
                        pass
                    dest_key = staging_auth / "master.key"
                    shutil.copy2(existing_key, dest_key)
                    try:
                        os.chmod(dest_key, 0o600)
                    except OSError:
                        pass
            swaps.append(
                RestoreSwap(
                    component=component,
                    target=target,
                    staging=staging,
                    rollback=rollback,
                )
            )
    except BaseException:
        for swap in swaps:
            _remove_path(swap.staging)
            _remove_path(swap.rollback)
        raise
    return swaps


def _write_restore_journal(
    runtime: Runtime,
    manifest: Mapping[str, object],
    swaps: Sequence[RestoreSwap],
    phase: str,
) -> Path:
    journal = runtime.layout.state_dir / "restore-transaction.json"
    content = {
        "format_version": 1,
        "backup_id": manifest.get("id"),
        "profile": "development" if runtime.dev else "production",
        "project": runtime.project,
        "phase": phase,
        "updated_at": _utc_text(_utc_now().timestamp()),
        "components": [
            {
                "name": swap.component,
                "target": str(swap.target),
                "staging": str(swap.staging),
                "rollback": str(swap.rollback),
                "had_original": swap.had_original,
                "installed": swap.installed,
            }
            for swap in swaps
        ],
    }
    _atomic_write(
        journal,
        json.dumps(content, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        mode=0o600,
    )
    return journal


def _apply_restore_swaps(swaps: Sequence[RestoreSwap]) -> None:
    for swap in swaps:
        if _path_exists(swap.target):
            _assert_regular_directory(
                swap.target,
                label=f"{swap.component} restore target",
            )
            os.replace(swap.target, swap.rollback)
            swap.had_original = True
        try:
            os.replace(swap.staging, swap.target)
            swap.installed = True
        except BaseException:
            if swap.had_original and _path_exists(swap.rollback):
                os.replace(swap.rollback, swap.target)
                swap.had_original = False
            raise


def _rollback_restore_swaps(swaps: Sequence[RestoreSwap]) -> list[str]:
    failures: list[str] = []
    for swap in reversed(swaps):
        try:
            if swap.installed and _path_exists(swap.target):
                _remove_path(swap.target)
                swap.installed = False
            if swap.had_original and _path_exists(swap.rollback):
                os.replace(swap.rollback, swap.target)
                swap.had_original = False
        except BaseException as exc:  # noqa: BLE001 - preserve every recovery path
            failures.append(f"{swap.component}: {exc}")
    return failures


def _remove_restore_rollback(runtime: Runtime, path: Path) -> None:
    try:
        _remove_path(path)
        return
    except PermissionError:
        pass
    _assert_regular_directory(path, label="restore rollback")
    image = _effective(runtime.values, "CB_IMAGE").strip() or "claire-bible"
    tag = _effective(runtime.values, "CB_IMAGE_TAG").strip() or "local"
    cleanup_code = (
        "import os,shutil;"
        "[(shutil.rmtree(e.path) if e.is_dir(follow_symlinks=False) "
        "else os.unlink(e.path)) for e in os.scandir('/cb-discard')]"
    )
    result = run_command(
        (
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--mount",
            f"type=bind,source={path},target=/cb-discard",
            f"{image}:{tag}",
            "python",
            "-c",
            cleanup_code,
        ),
        cwd=runtime.layout.root,
        capture=True,
        check=False,
    )
    if result.returncode:
        raise ManuscriptError(
            f"Failed to clean up root-owned restore rollback content: {path}"
        )
    try:
        path.rmdir()
    except OSError as exc:
        raise ManuscriptError(f"Cannot remove restore rollback path: {path}") from exc


def _wait_for_restored_liveness(runtime: Runtime) -> bool:
    for attempt in range(5):
        result = run_compose(
            runtime,
            ("exec", "-T", "api", "claire", "liveness"),
            check=False,
        )
        if result.returncode == 0:
            return True
        if attempt < 4:
            time.sleep(1)
    return False


def _inspect_backup_summary(path: Path) -> dict[str, object] | None:
    try:
        if path.is_dir():
            manifest_path = path / "manifest.json"
            if manifest_path.is_file():
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        elif path.is_file() and path.name.endswith(BACKUP_ARCHIVE_SUFFIX):
            with tarfile.open(path, mode="r:*") as archive:
                for member in archive.getmembers():
                    if member.name.rstrip("/") in {"manifest.json", "./manifest.json"}:
                        stream = archive.extractfile(member)
                        if stream is not None:
                            data = json.loads(stream.read().decode("utf-8"))
                            if isinstance(data, dict):
                                return data
    except Exception:
        pass
    return None


def _list_available_backups(layout: Layout) -> list[dict[str, object]]:
    backups_dir = layout.backups
    if not backups_dir.is_dir():
        return []

    results: list[dict[str, object]] = []
    for item in backups_dir.iterdir():
        if item.name.startswith("."):
            continue
        is_archive = item.is_file() and item.name.endswith(BACKUP_ARCHIVE_SUFFIX)
        is_dir = item.is_dir()
        if not (is_archive or is_dir):
            continue

        stat_info = _lstat(item)
        manifest = _inspect_backup_summary(item)

        backup_id = ""
        created_at = ""
        components: list[str] = []
        profile = ""
        project = ""

        if manifest:
            backup_id = str(manifest.get("id") or item.name)
            created_at = str(manifest.get("created_at") or "")
            raw_comps = manifest.get("components")
            if isinstance(raw_comps, list):
                components = [str(c) for c in raw_comps]
            profile = str(manifest.get("profile") or "")
            project = str(manifest.get("project") or "")
        else:
            backup_id = (
                item.name[: -len(BACKUP_ARCHIVE_SUFFIX)]
                if is_archive
                else item.name
            )
            created_at = _utc_text(stat_info.st_mtime)

        results.append(
            {
                "path": item,
                "name": item.name,
                "id": backup_id,
                "format": "archive" if is_archive else "directory",
                "created_at": created_at,
                "components": components,
                "profile": profile,
                "project": project,
                "mtime": stat_info.st_mtime,
            }
        )

    results.sort(
        key=lambda b: (str(b["created_at"]), str(b["id"]), float(b["mtime"])),
        reverse=True,
    )
    return results


def _select_backup_interactively(
    runtime: Runtime,
    *,
    confirmed: bool,
    input_func: Callable[[str], str] | None = None,
) -> tuple[Path, bool]:
    _input = input_func or input
    backups = _list_available_backups(runtime.layout)
    if not backups:
        raise ManuscriptError(f"No backups found in {runtime.layout.backups}")

    print("Available backups:")
    for idx, b in enumerate(backups, 1):
        info_parts = [str(b["format"])]
        if b["created_at"]:
            info_parts.append(str(b["created_at"]))
        if b["components"]:
            info_parts.append(f"components: {','.join(b['components'])}")
        if b["profile"]:
            info_parts.append(f"profile: {b['profile']}")
        print(f"  [{idx}] {b['name']} ({' · '.join(info_parts)})")

    while True:
        try:
            choice = _input(
                f"Select backup number to restore (1-{len(backups)}) or 'q' to cancel: "
            ).strip()
        except EOFError as exc:
            raise ManuscriptError(
                "Backup source path is required in non-interactive mode. "
                "Specify path: ./cb-manuscript restore <path> --yes"
            ) from exc
        except KeyboardInterrupt:
            print()
            raise ManuscriptError("Restore cancelled.")

        if choice.lower() in {"q", "quit", "cancel"}:
            raise ManuscriptError("Restore cancelled.")
        if not choice.isdigit():
            print(
                f"Invalid selection: {choice!r}. Please enter a number between 1 and {len(backups)}."
            )
            continue
        index = int(choice)
        if not (1 <= index <= len(backups)):
            print(
                f"Invalid number: {index}. Please enter a number between 1 and {len(backups)}."
            )
            continue

        selected = backups[index - 1]
        selected_path = cast(Path, selected["path"])
        break

    if not confirmed:
        try:
            answer = _input(
                f"Selected backup: {selected_path.name}\n"
                "Restore will replace current data. Proceed? [y/N]: "
            ).strip().lower()
        except EOFError as exc:
            raise ManuscriptError(
                "Confirmation is required in non-interactive mode. "
                "Specify --yes to confirm: ./cb-manuscript restore <path> --yes"
            ) from exc
        except KeyboardInterrupt:
            print()
            raise ManuscriptError("Restore cancelled.")
        if answer not in {"y", "yes"}:
            raise ManuscriptError("Restore cancelled by user.")
        confirmed = True

    return selected_path, confirmed


def _resolve_backup_source(layout: Layout, raw: str) -> Path:
    if not raw or "\x00" in raw:
        raise ManuscriptError("Backup file or directory path is required for restore.")
    source = Path(raw).expanduser()
    if not source.is_absolute():
        source = layout.root / source
    return source.absolute()


def _restore_components(
    raw: Sequence[str] | None,
    manifest: Mapping[str, object],
) -> tuple[str, ...]:
    available_value = manifest.get("components")
    if not isinstance(available_value, list):
        raise ManuscriptError("Invalid backup manifest components.")
    available = set(available_value)
    if raw:
        selected = set(raw)
        if not selected.issubset(available):
            raise ManuscriptError(
                "Requested restore component not found in backup: "
                + ", ".join(sorted(selected - available))
            )
    else:
        selected = {component for component in available if component in BACKUP_COMPONENTS}
    if not selected:
        raise ManuscriptError("No supported restore components found in backup.")
    return tuple(component for component in BACKUP_COMPONENTS if component in selected)


def _restore_log_files(runtime: Runtime, materialized: Path, manifest: Mapping[str, object], storage: StorageLayout) -> tuple[int, int]:
    """Put back the log files of a backup (component logs).

    Each file that the log directory does not have is copied back. A file with the same name stays as it is: the current file has the newer lines, and a restore must not remove the logs that were written after the backup. Returns (restored, kept).
    """

    _prepare_log_mounts(runtime)
    source = materialized / "payload" / "logs"
    _assert_regular_directory(source, label="logs backup component")
    _verify_component_copy(source, "logs", manifest)
    restored = 0
    kept = 0
    made: list[Path] = []
    for directory, subdirectories, files in os.walk(source):
        relative = Path(directory).relative_to(source)
        target_dir = storage.logs / relative
        for name in sorted(subdirectories):
            target_sub = target_dir / name
            if target_sub.is_symlink() or (target_sub.exists() and not target_sub.is_dir()):
                raise ManuscriptError(f"Log restore target must be a directory: {target_sub}")
            if not target_sub.exists():
                target_sub.mkdir(mode=LOG_DIR_MODE)
                os.chmod(target_sub, LOG_DIR_MODE)
                made.append(target_sub)
        for name in sorted(files):
            target = target_dir / name
            if _path_exists(target):
                kept += 1
                continue
            shutil.copy2(Path(directory) / name, target)
            made.append(target)
            restored += 1
    _align_host_ownership(runtime, made)
    print(f"cb-manuscript: Restored {restored} log file(s) to {storage.logs}; kept {kept} current file(s) with the same name.")
    return restored, kept


def command_restore(
    runtime: Runtime,
    *,
    raw_source: str | None,
    raw_components: Sequence[str] | None,
    confirmed: bool,
    input_func: Callable[[str], str] | None = None,
) -> int:
    if raw_source is None:
        source, confirmed = _select_backup_interactively(
            runtime, confirmed=confirmed, input_func=input_func
        )
    else:
        if not confirmed:
            raise ManuscriptError(
                "Restore will replace current data. Specify --yes to confirm."
            )
        source = _resolve_backup_source(runtime.layout, raw_source)
    with BackupNamespaceLock(runtime.layout), ServerLock(runtime):
        config_preflight(runtime)
        storage = resolve_storage(runtime)
        resolved_source = source.resolve(strict=False)
        for component in BACKUP_COMPONENTS:
            target = storage.component(component)
            if _is_within(resolved_source, target):
                raise ManuscriptError(
                    f"Restore source is inside {component} target and cannot be used."
                )

        with _materialized_backup(
            source,
            temporary_parent=runtime.layout.state_dir,
        ) as (materialized, manifest):
            backup_entries = manifest.get("entries")
            if isinstance(backup_entries, list):
                for entry in backup_entries:
                    if isinstance(entry, dict):
                        entry_path = str(entry.get("path", ""))
                        if (
                            entry_path == "data/auth/master.key"
                            or entry_path.endswith("/master.key")
                            or entry_path == "master.key"
                        ):
                            raise ManuscriptError(f"Backup archive must not contain master.key: {entry_path}")
            if (materialized / "payload" / "data" / "auth" / "master.key").exists():
                raise ManuscriptError("Backup archive must not contain master.key.")
            expected_profile = "development" if runtime.dev else "production"
            if manifest.get("profile") != expected_profile:
                raise ManuscriptError(
                    f"Backup profile does not match current profile: "
                    f"{manifest.get('profile')!r} != {expected_profile!r}"
                )
            if manifest.get("project") != runtime.project:
                raise ManuscriptError(
                    f"Backup project does not match current project: "
                    f"{manifest.get('project')!r} != {runtime.project!r}"
                )
            raw_manifest_components = manifest.get("components")
            if manifest.get("rauthy") is not None or (isinstance(raw_manifest_components, list) and "rauthy" in raw_manifest_components):
                print("cb-manuscript: Notice: ignoring legacy Rauthy component in backup archive; `claire migrate` will converge auth state.")
            components = _restore_components(raw_components, manifest)
            database = manifest.get("database")
            if "data" in components:
                if not isinstance(database, dict):
                    raise ManuscriptError("Data backup is missing database metadata.")
                expected_database = (
                    PurePosixPath("data")
                    .joinpath(*storage.database_relative.parts)
                    .as_posix()
                )
                if database.get("path") != expected_database:
                    raise ManuscriptError(
                        "Backup DB path differs from current CLAIRE_DB_PATH: "
                        f"{database.get('path')!r} != {expected_database!r}"
                    )
                schema_version = database.get("schema_version")
                schema_lineage = database.get("schema_lineage")
                current_schema_version = _current_schema_version(runtime.layout)
                current_schema_lineage = _current_schema_lineage(runtime.layout)
                if (
                    not isinstance(schema_version, int)
                    or isinstance(schema_version, bool)
                    or schema_version > current_schema_version
                ):
                    raise ManuscriptError(
                        "Cannot restore DB schema backup newer than current code."
                    )
                if schema_lineage not in {None, current_schema_lineage}:
                    raise ManuscriptError(
                        "Cannot restore DB backup from a different schema lineage."
                    )
                if (
                    schema_version == current_schema_version
                    and schema_lineage != current_schema_lineage
                ):
                    raise ManuscriptError(
                        "Cannot restore current-version DB backup without its schema lineage."
                    )

            # The data and the plugins replace the current directories. The logs are added to the current log directory (_restore_log_files).
            swaps = _prepare_restore_swaps(
                materialized,
                manifest,
                storage,
                tuple(component for component in components if component != "logs"),
            )
            containers: QuiescedContainers | None = None
            journal: Path | None = None
            resume_attempted = False
            try:
                containers = _quiesce_writers(runtime)
                journal = _write_restore_journal(
                    runtime,
                    manifest,
                    swaps,
                    "prepared",
                )
                _apply_restore_swaps(swaps)
                _write_restore_journal(runtime, manifest, swaps, "swapped")

                if "data" in components:
                    _migrate(runtime)
                    _validate_sqlite_database(storage.database)
                    client_db_path = storage.database.parent / "client.db"
                    if client_db_path.exists():
                        _validate_sqlite_database(client_db_path, meta_table="client_meta")
                    auth_db_path = storage.data / "auth" / "auth.db"
                    if auth_db_path.exists():
                        _validate_sqlite_database(auth_db_path, meta_table="meta")
                _write_restore_journal(runtime, manifest, swaps, "validated")

                resume_attempted = True
                resume_failures = _resume_writers(runtime, containers)
                if resume_failures:
                    raise ManuscriptError(
                        "Failed to resume writers after restore: "
                        + ", ".join(resume_failures)
                    )
                if containers.project and not _wait_for_restored_liveness(runtime):
                    raise ManuscriptError("Liveness check failed after restore.")
            except BaseException:
                if containers is not None and resume_attempted:
                    _stop_captured_writers(runtime, containers)
                rollback_failures = _rollback_restore_swaps(swaps)
                if rollback_failures:
                    if journal is not None:
                        _write_restore_journal(
                            runtime,
                            manifest,
                            swaps,
                            "rollback-failed",
                        )
                    raise ManuscriptError(
                        "Restore rollback failed. Keeping writers stopped. "
                        f"{journal}: "
                        + "; ".join(rollback_failures)
                    )
                if containers is not None:
                    resume_failures = _resume_writers(runtime, containers)
                    if resume_failures:
                        if journal is not None:
                            _write_restore_journal(
                                runtime,
                                manifest,
                                swaps,
                                "rollback-restart-failed",
                            )
                        raise ManuscriptError(
                            "Restored existing data, but failed to resume writers: "
                            + ", ".join(resume_failures)
                        )
                if journal is not None:
                    _remove_path(journal)
                raise
            else:
                for swap in swaps:
                    try:
                        _remove_restore_rollback(runtime, swap.rollback)
                    except (OSError, ManuscriptError) as exc:
                        print(
                            f"cb-manuscript: Failed to clean up old restore rollback path: "
                            f"{swap.rollback}: {exc}",
                            file=sys.stderr,
                        )
                if journal is not None:
                    _remove_path(journal)
            finally:
                for swap in swaps:
                    _remove_path(swap.staging)
            if "logs" in components:
                _restore_log_files(runtime, materialized, manifest, storage)

    print(
        f"Restore completed: {source} · components={','.join(components)}"
    )
    return 0


def _migrate(runtime: Runtime) -> None:
    # The directories come before the migration: the entrypoint of the migration container sets the owner of the data tree to CB_UID:CB_GID. A restore replaces the data tree, and a backup does not contain these directories.
    _prepare_federation_mounts(runtime)
    _prepare_log_mounts(runtime)
    run_compose(
        runtime,
        (
            "run",
            "--rm",
            "--no-deps",
            "api",
            "claire",
            "migrate",
        ),
    )


def _parse_liveness_json(stdout: str) -> dict[str, Any] | None:
    """Parse JSON object from `claire liveness` stdout, or return None if unavailable."""
    text = stdout.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            parsed = json.loads(text[start : end + 1])
        except ValueError:
            return None
    return parsed if isinstance(parsed, dict) else None


def _format_elapsed(seconds: float) -> str:
    total = max(0, round(seconds))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _stores_from_liveness(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    stores = report.get("stores")
    if isinstance(stores, list) and stores:
        return [dict(item) for item in stores if isinstance(item, Mapping)]
    raw_databases = report.get("databases")
    if not isinstance(raw_databases, list):
        return []
    grouped: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for entry in raw_databases:
        if not isinstance(entry, Mapping):
            continue
        db_path = str(entry.get("db_path") or "")
        key = db_path or f"__idx_{len(order)}"
        kb_increment = int(entry.get("kb_count") or 1)
        if key not in grouped:
            order.append(key)
            grouped[key] = {
                "name": Path(db_path).name if db_path else "claire.db",
                "db_path": db_path,
                "present": True,
                "ok": bool(entry.get("ok", True)),
                "schema_version": entry.get("schema_version"),
                "expected_schema_version": report.get("expected_schema_version"),
                "schema_lineage": entry.get("schema_lineage"),
                "expected_schema_lineage": report.get("expected_schema_lineage"),
                "kb_count": kb_increment,
                "db": str(entry.get("db") or ("ok" if entry.get("ok", True) else "error")),
            }
        else:
            grouped[key]["kb_count"] += kb_increment
            if not entry.get("ok", True):
                grouped[key]["ok"] = False
                grouped[key]["db"] = str(entry.get("db") or grouped[key]["db"])
    return [grouped[key] for key in order]


def _format_liveness_summary(report: Mapping[str, Any] | None) -> list[str]:
    if report is None:
        return ["  Databases: OK"]
    overall_ok = bool(report.get("ok", True))
    lines = [f"  Databases: {'OK' if overall_ok else 'ERROR'}"]
    stores = _stores_from_liveness(report)
    if not stores:
        detail = str(report.get("db") or "").strip()
        if not overall_ok and detail:
            lines.append(f"    - {detail}")
        return lines
    for store in stores:
        name = str(store.get("name") or Path(str(store.get("db_path") or "db")).name)
        ok = bool(store.get("ok", True))
        present = store.get("present", True)
        if not ok:
            detail = str(store.get("db") or "error")
            lines.append(f"    - {name:<11} ERROR ({detail})")
            continue
        if present is False:
            expected_ver = store.get("expected_schema_version")
            suffix = f" (expected v{expected_ver})" if expected_ver is not None else ""
            lines.append(f"    - {name:<11} not initialized{suffix}")
            continue
        ver = store.get("schema_version")
        ver_text = f"v{ver}" if ver is not None else "ok"
        extras: list[str] = []
        lineage = store.get("schema_lineage")
        kb_count = store.get("kb_count")
        if kb_count is not None:
            if lineage:
                extras.append(str(lineage))
            kb_word = "KB" if int(kb_count) == 1 else "KBs"
            extras.append(f"{int(kb_count)} {kb_word}")
        meta = f" ({', '.join(extras)})" if extras else ""
        lines.append(f"    - {name:<11} {ver_text}{meta}")
    return lines


def _activate_and_check(runtime: Runtime) -> dict[str, Any] | None:
    run_compose(
        runtime,
        (
            "up",
            "-d",
            "--remove-orphans",
            "--wait",
            "--wait-timeout",
            str(runtime.wait_timeout),
        ),
    )
    liveness_proc = run_compose(
        runtime,
        (
            "exec",
            "-T",
            "api",
            "claire",
            "liveness",
        ),
        capture=True,
        check=False,
    )
    stdout = _captured_stdout(liveness_proc)
    stderr = _captured_stderr(liveness_proc)
    report = _parse_liveness_json(stdout)
    if liveness_proc.returncode != 0:
        if report is not None:
            for line in _format_liveness_summary(report):
                print(line, file=sys.stderr)
        else:
            detail = stderr.strip() or stdout.strip()
            if detail:
                print(detail, file=sys.stderr)
        raise ManuscriptError(
            f"Liveness check failed with exit code {liveness_proc.returncode}.",
            exit_code=liveness_proc.returncode or 1,
        )
    return report


def _transition(runtime: Runtime) -> dict[str, Any] | None:
    project_stopped = _stop_current_project(runtime)
    legacy_stopped: list[str] = []
    try:
        legacy_stopped = stop_legacy_containers(runtime.layout)
        _migrate(runtime)
    except BaseException:
        # No replacement has occurred yet: resume exactly what was running.
        _resume_after_failed_transition(
            runtime,
            project_stopped=project_stopped,
            legacy_stopped=legacy_stopped,
        )
        raise

    try:
        return _activate_and_check(runtime)
    except BaseException:
        print(
            "cb-manuscript: Failed to start/verify new stack. "
            "Failed state preserved; inspect with `./cb-manuscript status` and "
            "`./cb-manuscript logs`.",
            file=sys.stderr,
        )
        raise


def _default_public_url(runtime: Runtime) -> str:
    authority = _normalized_claire_authority(runtime.values, dev=runtime.dev)
    scheme = "http" if runtime.dev else "https"
    return f"{scheme}://{authority}"


def _is_retired_rauthy_env_key(key: str) -> bool:
    return key in RETIRED_RAUTHY_ENV_EXACT or key.startswith(RETIRED_RAUTHY_ENV_PREFIXES)


def _retired_rauthy_env_keys(values: Mapping[str, str]) -> list[str]:
    return sorted(key for key in values if _is_retired_rauthy_env_key(key))


def _retired_rauthy_env_by_file(runtime: Runtime) -> list[tuple[Path, list[str]]]:
    """Collect retired Rauthy/OIDC-cutover keys grouped by existing env file."""
    grouped: list[tuple[Path, list[str]]] = []
    seen_keys: set[str] = set()
    for env_file in runtime.env_files:
        if not env_file.is_file():
            continue
        file_keys = _retired_rauthy_env_keys(read_dotenv(env_file))
        if file_keys:
            grouped.append((env_file, file_keys))
            seen_keys.update(file_keys)
    remaining = sorted(key for key in _retired_rauthy_env_keys(runtime.values) if key not in seen_keys)
    if remaining and runtime.env_files:
        grouped.append((runtime.env_files[-1], remaining))
    return grouped


def _prune_retired_env_command(runtime: Runtime) -> str:
    return "./cb-manuscript dev env prune-retired" if runtime.dev else "./cb-manuscript env prune-retired"


def _format_retired_env_notices(runtime: Runtime) -> list[str]:
    """Build actionable notice messages for retired env keys."""
    prune_cmd = _prune_retired_env_command(runtime)
    notices: list[str] = []
    for env_file, keys in _retired_rauthy_env_by_file(runtime):
        notices.append(
            f"ignoring retired Rauthy/OIDC-cutover variable(s) in {env_file.name} (file left unchanged): {', '.join(keys)}. "
            f"These keys are no longer used and can be safely removed (or run `{prune_cmd}`)."
        )
    return notices


def _notice_retired_rauthy_env(runtime: Runtime) -> list[str]:
    notices = _format_retired_env_notices(runtime)
    for notice in notices:
        print(f"cb-manuscript: Notice: {notice}")
    return notices


def prune_retired_env_file(path: Path, *, dry_run: bool = False, comment: bool = False) -> list[str]:
    """Remove or comment out retired Rauthy/OIDC-cutover variables from a dotenv file."""
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    matched: set[str] = set()
    updated_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            updated_lines.append(line)
            continue
        prefix = "export " if stripped.startswith("export ") else ""
        candidate = stripped[7:].lstrip() if prefix else stripped
        if "=" not in candidate:
            updated_lines.append(line)
            continue
        key, _rest = candidate.split("=", 1)
        clean_key = key.strip()
        if _is_retired_rauthy_env_key(clean_key):
            matched.add(clean_key)
            if comment:
                updated_lines.append(f"# [retired] {line}")
            continue
        updated_lines.append(line)
    found = sorted(matched)
    if found and not dry_run:
        _atomic_write(path, "".join(updated_lines), mode=0o600)
    return found


def command_env_prune_retired(runtime: Runtime, *, dry_run: bool = False, comment: bool = False) -> int:
    """Remove or comment out retired Rauthy/OIDC-cutover variables in active env files."""
    existing_files = [env_file for env_file in runtime.env_files if env_file.is_file()]
    any_found = False
    for env_file in existing_files:
        keys = prune_retired_env_file(env_file, dry_run=dry_run, comment=comment)
        if not keys:
            continue
        any_found = True
        if dry_run:
            verb = "Would comment out" if comment else "Would remove"
            print(f"cb-manuscript: [dry-run] {verb} retired variable(s) in {env_file.name}: {', '.join(keys)}")
        else:
            verb = "Commented out" if comment else "Removed"
            print(f"cb-manuscript: {verb} retired variable(s) in {env_file.name}: {', '.join(keys)}")
    if not any_found:
        names = ", ".join(env_file.name for env_file in runtime.env_files)
        print(f"cb-manuscript: No retired Rauthy/OIDC-cutover variables found in {names}.")
    return 0


SETUP_LINK_COMMAND = "./cb-manuscript app setup-link"


def _require_new_server_hosts(runtime: Runtime) -> None:
    """Stop before the build when a new production server has no usercontent host.

    A new server starts in network mode (`claire migrate` writes the mode when it makes the database), and network mode in production needs the usercontent host. `claire migrate` does the same check; this check gives the message before the image build. A server that has a database is not checked: its mode is in the database, and single mode needs no usercontent host.
    """
    if runtime.dev or resolve_storage(runtime).database.exists():
        return
    if not _role_host_value(runtime.values, USERCONTENT_HOST_KEY):
        raise ManuscriptError(
            f"A new server starts in network mode, and network mode needs {USERCONTENT_HOST_KEY} "
            f"(the host of the HTML that accounts make) and {SITE_DOMAIN_KEY}. "
            "Set them in .env or run `./cb-manuscript init --site-domain <domain> --usercontent-fqdn <host>`."
        )


def _make_setup_link(runtime: Runtime) -> dict[str, Any]:
    """Run `claire setup-link --json` in a one-off container and return its data.

    The result has `setup_required` (bool). When it is true, the result also has `url` (the one-time setup link of the first administrator) and `expires_at`. When the command fails, the result has only `error`.
    """
    result = run_compose(
        runtime,
        ("run", "--rm", "--no-deps", "api", "claire", "setup-link", "--json"),
        capture=True,
        check=False,
    )
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip().startswith("{")]
    try:
        parsed = json.loads(lines[-1]) if lines else None
    except ValueError:
        parsed = None
    data = parsed.get("data") if isinstance(parsed, dict) else None
    if result.returncode != 0 or not isinstance(data, dict) or not isinstance(data.get("setup_required"), bool):
        error = parsed.get("error") if isinstance(parsed, dict) else None
        return {"error": str(error or (result.stderr or "").strip() or f"exit code {result.returncode}")}
    if data["setup_required"] and not (isinstance(data.get("url"), str) and data["url"]):
        return {"error": "the command gave no link"}
    return data


def _print_install_summary(
    runtime: Runtime,
    *,
    public_url: str,
    setup_link: Mapping[str, Any],
    liveness: Mapping[str, Any] | None = None,
    notices: Sequence[str] = (),
) -> None:
    bind = _effective(runtime.values, "CB_API_BIND").strip() or "127.0.0.1"
    port = _parse_port(runtime.values)
    cf_only = _truthy_flag(_effective(runtime.values, "CLAIRE_CLOUDFLARE_IPS_ONLY"))

    print("Claire Bible services started:")
    print(f"  Web URL:    {public_url}")
    if liveness is not None:
        for line in _format_liveness_summary(liveness):
            print(line)
    if "error" in setup_link:
        print(f"  Setup link: not made ({setup_link['error']}). Make it with: {SETUP_LINK_COMMAND}")
    elif setup_link.get("setup_required"):
        print(f"  Setup link: {setup_link['url']}")
        print(f"              Open this link in a browser to set the first administrator. It operates one time and stops at {setup_link.get('expires_at') or 'its time limit'}.")
        print(f"              New link: {SETUP_LINK_COMMAND}")
    else:
        print("  Setup:      complete (the administrator account is set)")
    if not runtime.dev:
        print("External Reverse Proxy Checklist:")
        hosts = [runtime.edge_app_host, *(host for _role, host_key, _port_key in ROLE_HOST_SETTINGS if (host := _role_host_value(runtime.values, host_key)))]
        print(f"  1. Forward {', '.join(hosts)} over HTTPS (443) to {bind}:{port} with Host preserved.")
        if cf_only:
            print("  2. CLAIRE_CLOUDFLARE_IPS_ONLY=1 is enabled: ensure traffic arrives through Cloudflare or a private proxy IP.")
    if notices:
        print("")
        print(f"Notices ({len(notices)}):")
        for notice in notices:
            print(f"  - {notice}")


def command_install(runtime: Runtime) -> int:
    with ServerLock(runtime):
        (Path.home() / ".local" / "bin").mkdir(parents=True, exist_ok=True)
        runtime.layout.certs.mkdir(parents=True, exist_ok=True)
        env_changes = sync_environment_files(runtime.layout)
        if env_changes.get("env"):
            print(
                f"cb-manuscript: Backfilled environment variables into .env: {', '.join(env_changes['env'])}"
            )
        if env_changes.get("dev_env"):
            print(
                f"cb-manuscript: Backfilled environment variables into .env.dev: {', '.join(env_changes['dev_env'])}"
            )
        runtime = load_runtime(runtime.layout, legacy_dev=runtime.dev)
        config_preflight(runtime)
        _require_new_server_hosts(runtime)
        previous_state = _profile_state(runtime) or {}
        _require_stable_project(runtime, previous_state)
        previous_revision = previous_state.get("source_revision")
        if not isinstance(previous_revision, str):
            previous_revision = None
        build_rev = _source_revision(runtime.layout)
        if build_rev:
            _write_embedded_build_commit(runtime.layout, build_rev)
        run_compose(
            runtime,
            ("build",),
            build_revision=build_rev,
        )
        liveness = _transition(runtime)
        notices = _format_retired_env_notices(runtime)
        _print_install_summary(
            runtime,
            public_url=_default_public_url(runtime),
            setup_link=_make_setup_link(runtime),
            liveness=liveness,
            notices=notices,
        )

        _record_success(
            runtime,
            action="install",
            previous_revision=previous_revision,
        )
    return 0


UPDATE_PREVIOUS_REVISION_ENV = "CB_MANUSCRIPT_UPDATE_PREVIOUS_REVISION"
UPDATE_STARTED_AT_ENV = "CB_MANUSCRIPT_UPDATE_STARTED_AT"
UPDATE_BACKFILLED_ENV = "CB_MANUSCRIPT_UPDATE_BACKFILLED_ENV"


def _coerce_active_timestamp(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    ts = float(value)
    if ts <= 0:
        return None
    return ts


def _active_ingest_timestamp(job: Mapping[str, Any]) -> float | None:
    return _coerce_active_timestamp(job.get("updated_at")) or _coerce_active_timestamp(job.get("started_at"))


def _read_active_ingest_file(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8")
        if not text.strip():
            return None
        data = json.loads(text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def list_active_ingests(data_dir: Path, *, now: float | None = None, stale_timeout_sec: float = ACTIVE_INGEST_STALE_TIMEOUT_SEC) -> list[dict[str, Any]]:
    """Return non-stale active ingest jobs from active_jobs/*.json and active_ingest.json."""

    current_now = time.time() if now is None else float(now)
    by_id: dict[str, dict[str, Any]] = {}
    inactive_ids: dict[str, float] = {}
    anonymous: list[dict[str, Any]] = []

    jobs_dir = data_dir / "active_jobs"
    if jobs_dir.is_dir():
        try:
            job_files = sorted(jobs_dir.glob("*.json"), key=lambda item: item.name)
        except OSError:
            job_files = []
        for path in job_files:
            entry = _read_active_ingest_file(path)
            if entry is None:
                continue
            raw_job_id = entry.get("job_id")
            job_id = raw_job_id.strip() if isinstance(raw_job_id, str) else ""
            ts = _active_ingest_timestamp(entry)
            if entry.get("active") is not True:
                if job_id:
                    inactive_ids[job_id] = max(inactive_ids.get(job_id, 0.0), ts or 0.0)
                continue
            if ts is None or (current_now - ts) > stale_timeout_sec:
                continue
            if job_id:
                existing = by_id.get(job_id)
                if existing is None or ts > (_active_ingest_timestamp(existing) or 0.0):
                    by_id[job_id] = entry
            else:
                anonymous.append(entry)

    single = _read_active_ingest_file(data_dir / "active_ingest.json")
    if single is not None and single.get("active") is True:
        ts = _active_ingest_timestamp(single)
        if ts is not None and (current_now - ts) <= stale_timeout_sec:
            raw_job_id = single.get("job_id")
            job_id = raw_job_id.strip() if isinstance(raw_job_id, str) else ""
            if job_id:
                if job_id in inactive_ids and inactive_ids[job_id] >= ts:
                    pass
                else:
                    existing = by_id.get(job_id)
                    if existing is None or ts > (_active_ingest_timestamp(existing) or 0.0):
                        by_id[job_id] = single
            else:
                anonymous.append(single)

    results = [*by_id.values(), *anonymous]
    results.sort(key=lambda item: (_coerce_active_timestamp(item.get("started_at")) or _active_ingest_timestamp(item) or 0.0, str(item.get("job_id") or "")))
    return results


def _compact_single_line(value: object, *, max_len: int) -> str:
    if not isinstance(value, str):
        return ""
    text = re.sub(r"\s+", " ", value).strip()
    if len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text


def _format_elapsed_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h{minutes:02d}m{secs:02d}s"
    if minutes:
        return f"{minutes}m{secs:02d}s"
    return f"{secs}s"


def _format_active_ingest_line(job: Mapping[str, Any], *, now: float) -> str:
    job_id = _compact_single_line(job.get("job_id"), max_len=32)
    title = _compact_single_line(job.get("title"), max_len=100)
    payload = _compact_single_line(job.get("payload"), max_len=100)
    if title and payload and payload != title and not payload.startswith(title.rstrip("…")):
        label = f"{title} ({payload})"
    else:
        label = title or payload or "(untitled)"
    stage = _compact_single_line(job.get("stage"), max_len=40) or "unknown"
    msg = _compact_single_line(job.get("msg"), max_len=140)
    started = _coerce_active_timestamp(job.get("started_at")) or _active_ingest_timestamp(job) or now
    elapsed = _format_elapsed_duration(now - started)
    prefix = f"[{job_id}] " if job_id else ""
    parts = [f"{prefix}{label}", f"stage={stage}", f"elapsed={elapsed}"]
    if msg:
        parts.append(f"msg={msg}")
    return "  - " + " | ".join(parts)


def _print_active_ingests(jobs: Sequence[Mapping[str, Any]], *, now: float | None = None) -> None:
    current_now = time.time() if now is None else float(now)
    print(f"cb-manuscript: Active ingest job(s) detected ({len(jobs)}):", flush=True)
    for job in jobs:
        print(_format_active_ingest_line(job, now=current_now), flush=True)


def _is_interactive_stdin() -> bool:
    try:
        return bool(sys.stdin and sys.stdin.isatty())
    except Exception:
        return False


def _wait_for_active_ingests(data_dir: Path, *, timeout_sec: int, poll_interval: float | None = None, sleep_func: Callable[[float], None] | None = None, monotonic_func: Callable[[], float] | None = None, now_func: Callable[[], float] | None = None) -> None:
    _poll_interval = DEFAULT_WAIT_INGEST_POLL_INTERVAL if poll_interval is None else poll_interval
    _sleep = time.sleep if sleep_func is None else sleep_func
    _monotonic = time.monotonic if monotonic_func is None else monotonic_func
    _now = time.time if now_func is None else now_func

    start = _monotonic()
    deadline = start + timeout_sec
    print(f"cb-manuscript: Waiting for active ingest(s) to finish (timeout: {timeout_sec}s)...", flush=True)
    last_signature: tuple[tuple[str, str, str], ...] | None = None
    last_report = start
    while True:
        remaining = deadline - _monotonic()
        if remaining <= 0:
            current_now = _now()
            jobs = list_active_ingests(data_dir, now=current_now)
            if not jobs:
                print(f"cb-manuscript: All active ingests finished after {_format_elapsed_duration(_monotonic() - start)}. Continuing update.", flush=True)
                return
            _print_active_ingests(jobs, now=current_now)
            raise ManuscriptError(f"Timed out after {timeout_sec}s waiting for {len(jobs)} active ingest job(s) to finish. Re-run with a larger --wait-ingest-timeout or pass --force-restart to restart immediately.")
        _sleep(min(_poll_interval, remaining))
        current_now = _now()
        jobs = list_active_ingests(data_dir, now=current_now)
        if not jobs:
            print(f"cb-manuscript: All active ingests finished after {_format_elapsed_duration(_monotonic() - start)}. Continuing update.", flush=True)
            return
        now_mono = _monotonic()
        signature = tuple((str(j.get("job_id") or ""), str(j.get("stage") or ""), str(j.get("msg") or "")) for j in jobs)
        if last_signature is None or signature != last_signature or (now_mono - last_report) >= 15.0:
            print(f"cb-manuscript: Still waiting ({len(jobs)} active, waited {_format_elapsed_duration(now_mono - start)} / {timeout_sec}s):", flush=True)
            for job in jobs:
                print(_format_active_ingest_line(job, now=current_now), flush=True)
            last_signature = signature
            last_report = now_mono


def _guard_active_ingests_before_restart(runtime: Runtime, *, wait_ingest: bool, wait_ingest_timeout: int, force_restart: bool, yes: bool, input_func: Callable[[str], str] | None = None, is_tty: bool | None = None, poll_interval: float | None = None, sleep_func: Callable[[float], None] | None = None, monotonic_func: Callable[[], float] | None = None, now_func: Callable[[], float] | None = None) -> None:
    data_dir = resolve_storage(runtime).data
    _now = time.time if now_func is None else now_func
    current_now = _now()
    jobs = list_active_ingests(data_dir, now=current_now)
    if not jobs:
        return

    _print_active_ingests(jobs, now=current_now)
    if force_restart:
        print("cb-manuscript: --force-restart specified; proceeding with service restart despite active ingest(s).", flush=True)
        return
    if wait_ingest:
        _wait_for_active_ingests(data_dir, timeout_sec=wait_ingest_timeout, poll_interval=poll_interval, sleep_func=sleep_func, monotonic_func=monotonic_func, now_func=_now)
        return

    interactive = _is_interactive_stdin() if is_tty is None else is_tty
    if yes or not interactive:
        raise ManuscriptError(f"Aborting update because {len(jobs)} active ingest job(s) are running in {data_dir}. Pass --wait-ingest to wait for completion or --force-restart to restart immediately.")

    _input = input_func or input
    while True:
        try:
            choice = _input("Active ingest(s) are running. [w]ait for completion, [f]orce restart now, or [a]bort [a]: ").strip().lower()
        except EOFError as exc:
            raise ManuscriptError(f"Aborting update because {len(jobs)} active ingest job(s) are running in {data_dir}. Pass --wait-ingest to wait for completion or --force-restart to restart immediately.") from exc
        if choice in {"", "a", "abort", "q", "quit", "n", "no"}:
            raise ManuscriptError("Update aborted by operator while active ingest(s) are running. Re-run with --wait-ingest or --force-restart.")
        if choice in {"w", "wait"}:
            _wait_for_active_ingests(data_dir, timeout_sec=wait_ingest_timeout, poll_interval=poll_interval, sleep_func=sleep_func, monotonic_func=monotonic_func, now_func=_now)
            return
        if choice in {"f", "force"}:
            print("cb-manuscript: Operator chose force restart; proceeding despite active ingest(s).", flush=True)
            return
        print("Invalid choice. Enter 'w' (wait), 'f' (force restart), or 'a' (abort).", flush=True)


def _collect_backfill_notices(changes: Mapping[str, Sequence[str]]) -> list[str]:
    notices: list[str] = []
    if changes.get("env"):
        notices.append(f"Backfilled environment variables into .env: {', '.join(changes['env'])}")
    if changes.get("dev_env"):
        notices.append(f"Backfilled environment variables into .env.dev: {', '.join(changes['dev_env'])}")
    return notices


def _reexec_update(
    runtime: Runtime,
    *,
    previous_revision: str | None,
    wait_ingest: bool = False,
    wait_ingest_timeout: int = DEFAULT_WAIT_INGEST_TIMEOUT,
    force_restart: bool = False,
    yes: bool = False,
    started_at: float | None = None,
    backfill_notices: Sequence[str] = (),
) -> None:
    """Replace this process with the pulled manuscript code to complete the update.

    The target is the Python module, not the `cb-manuscript` Bash wrapper. The Python interpreter cannot run the wrapper.
    """
    argv = [sys.executable, str(Path(__file__).resolve())]
    if runtime.dev:
        argv.append("dev")
    argv.extend(["update", "--no-fetch"])
    if wait_ingest:
        argv.append("--wait-ingest")
    if wait_ingest_timeout != DEFAULT_WAIT_INGEST_TIMEOUT:
        argv.extend(["--wait-ingest-timeout", str(wait_ingest_timeout)])
    if force_restart:
        argv.append("--force-restart")
    if yes:
        argv.append("--yes")
    env = dict(os.environ)
    if previous_revision:
        env[UPDATE_PREVIOUS_REVISION_ENV] = previous_revision
    if started_at is not None:
        env[UPDATE_STARTED_AT_ENV] = f"{started_at:.3f}"
    if backfill_notices:
        env[UPDATE_BACKFILLED_ENV] = json.dumps(list(backfill_notices), ensure_ascii=False)
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(sys.executable, argv, env)


def _format_revision_change(previous_revision: str | None, current_revision: str | None) -> str:
    prev_short = previous_revision[:7] if previous_revision else ""
    curr_short = current_revision[:7] if current_revision else ""
    if prev_short and curr_short:
        if prev_short == curr_short:
            return f"{curr_short} (unchanged)"
        return f"{prev_short} -> {curr_short}"
    return curr_short or prev_short or "unknown"


def _print_update_summary(
    runtime: Runtime,
    *,
    previous_revision: str | None,
    current_revision: str | None,
    elapsed_sec: float,
    liveness: Mapping[str, Any] | None,
    notices: Sequence[str],
) -> None:
    print(f"Claire Bible update completed ({_format_elapsed(elapsed_sec)}):")
    print(f"  Revision:  {_format_revision_change(previous_revision, current_revision)}")
    print(f"  Web URL:   {_default_public_url(runtime)}")
    for line in _format_liveness_summary(liveness):
        print(line)
    if notices:
        print("")
        print(f"Notices ({len(notices)}):")
        for notice in notices:
            print(f"  - {notice}")


def command_update(runtime: Runtime, *, no_fetch: bool, wait_ingest: bool = False, wait_ingest_timeout: int = DEFAULT_WAIT_INGEST_TIMEOUT, force_restart: bool = False, yes: bool = False) -> int:
    if wait_ingest and force_restart:
        raise ManuscriptError("--wait-ingest and --force-restart cannot be used together.")
    if wait_ingest_timeout < 1:
        raise ManuscriptError("--wait-ingest-timeout must be at least 1 second.")

    started_at = time.time()
    collected_notices: list[str] = []
    if no_fetch:
        raw_started = os.environ.pop(UPDATE_STARTED_AT_ENV, "").strip()
        if raw_started:
            try:
                started_at = float(raw_started)
            except ValueError:
                pass
        raw_backfilled = os.environ.pop(UPDATE_BACKFILLED_ENV, "").strip()
        if raw_backfilled:
            try:
                parsed_backfilled = json.loads(raw_backfilled)
                if isinstance(parsed_backfilled, list):
                    collected_notices.extend(str(item) for item in parsed_backfilled if str(item).strip())
            except ValueError:
                pass

    with ServerLock(runtime) as lock:
        # The env files get the new keys of the templates before the first Compose call: the Compose files of this revision can need a new key (for example CB_LOG_DIR).
        pre_changes = _sync_environment_files_and_report(runtime.layout)
        collected_notices.extend(_collect_backfill_notices(pre_changes))
        runtime = load_runtime(runtime.layout, legacy_dev=runtime.dev)
        config_preflight(runtime)
        previous_state = _profile_state(runtime) or {}
        _require_stable_project(runtime, previous_state)
        previous_revision = _source_revision(runtime.layout)
        if no_fetch:
            # A re-executed update gives the revision from before the pull.
            previous_revision = os.environ.pop(UPDATE_PREVIOUS_REVISION_ENV, "").strip() or previous_revision
        else:
            update_source(runtime.layout)
            new_rev = _source_revision(runtime.layout)
            if new_rev and new_rev != previous_revision:
                print(
                    f"cb-manuscript: Source updated ({previous_revision[:7] if previous_revision else 'unknown'} -> {new_rev[:7]}). "
                    "Re-executing update with updated manuscript..."
                )
                lock.__exit__(None, None, None)
                _reexec_update(
                    runtime,
                    previous_revision=previous_revision,
                    wait_ingest=wait_ingest,
                    wait_ingest_timeout=wait_ingest_timeout,
                    force_restart=force_restart,
                    yes=yes,
                    started_at=started_at,
                    backfill_notices=collected_notices,
                )

        post_changes = _sync_environment_files_and_report(runtime.layout)
        collected_notices.extend(_collect_backfill_notices(post_changes))
        runtime = load_runtime(runtime.layout, legacy_dev=runtime.dev)
        retired_notices = _notice_retired_rauthy_env(runtime)
        collected_notices.extend(retired_notices)
        config_preflight(runtime)

        # Existing containers continue serving throughout fetch and build.
        build_rev = _source_revision(runtime.layout)
        if build_rev:
            _write_embedded_build_commit(runtime.layout, build_rev)
        run_compose(
            runtime,
            ("build",),
            build_revision=build_rev,
        )
        _guard_active_ingests_before_restart(runtime, wait_ingest=wait_ingest, wait_ingest_timeout=wait_ingest_timeout, force_restart=force_restart, yes=yes)
        liveness = _transition(runtime)
        current_revision = _source_revision(runtime.layout)
        _record_success(
            runtime,
            action="update",
            previous_revision=previous_revision,
        )
        deduped_notices = list(dict.fromkeys(collected_notices))
        _print_update_summary(
            runtime,
            previous_revision=previous_revision,
            current_revision=current_revision,
            elapsed_sec=max(0.0, time.time() - started_at),
            liveness=liveness,
            notices=deduped_notices,
        )
    return 0


def _validate_trusted_proxies(raw: str) -> None:
    if not raw.strip():
        return
    for item in raw.split(","):
        cidr = item.strip()
        if not cidr:
            raise ManuscriptError(f"CLAIRE_TRUSTED_PROXIES has an empty entry: {raw!r}")
        try:
            ipaddress.ip_network(cidr, strict=True)
        except ValueError as exc:
            raise ManuscriptError(f"CLAIRE_TRUSTED_PROXIES has an invalid CIDR: {cidr!r}") from exc


def _trusted_proxies_notice(runtime: Runtime) -> str | None:
    """The report of preflight when production has no CLAIRE_TRUSTED_PROXIES. It does not change the configuration (readiness checks report)."""
    if runtime.dev or runtime.values.get("CLAIRE_TRUSTED_PROXIES", "").strip() or _truthy_flag(_effective(runtime.values, "CLAIRE_CLOUDFLARE_IPS_ONLY")):
        return None
    return (
        "CLAIRE_TRUSTED_PROXIES is empty. Behind the edge service, Claire then sees the address of the external reverse proxy for each client. "
        "All clients share one address for the sign-in failure limit, the invitation code limit, and the limits of /oauth/register, /oauth/device_authorization, and /api/v1/apps. "
        "One client can then slow the sign-in of all clients. "
        "Set the reverse proxy so that it sends the client address in X-Forwarded-For, and set CLAIRE_TRUSTED_PROXIES to the address of the reverse proxy (see docs/implementation/EXTERNAL_ACCESS.md)."
    )


def _warn_security_posture(runtime: Runtime) -> list[str]:
    """Return non-blocking production security posture warnings for preflight."""
    warnings: list[str] = []
    if not runtime.dev and _truthy_flag(_effective(runtime.values, "CLAIRE_ALLOW_PRIVATE_NETWORKS")):
        warnings.append(
            "CLAIRE_ALLOW_PRIVATE_NETWORKS is enabled in production. This relaxes SSRF private-network blocking. "
            "Disable it unless required, or narrow targets with CLAIRE_PRIVATE_NETWORK_ALLOWLIST."
        )
    return warnings


def command_preflight(runtime: Runtime) -> int:
    run_command(("docker", "--version"), cwd=runtime.layout.root)
    run_command(("docker", "compose", "version"), cwd=runtime.layout.root)
    run_command(
        ("docker", "info", "--format", "{{.ServerVersion}}"),
        cwd=runtime.layout.root,
    )
    run_command(("git", "--version"), cwd=runtime.layout.root)
    config_preflight(runtime)
    if not runtime.dev and _app_hostname(runtime.values) == "claire.example.com":
        raise ManuscriptError(
            "CLAIRE_FQDN is still set to the placeholder 'claire.example.com'. "
            "Set your real domain in .env or run `./cb-manuscript init`."
        )
    _validate_trusted_proxies(runtime.values.get("CLAIRE_TRUSTED_PROXIES", ""))
    _require_new_server_hosts(runtime)
    _notice_retired_rauthy_env(runtime)
    trusted_proxies_notice = _trusted_proxies_notice(runtime)
    if trusted_proxies_notice is not None:
        print(f"cb-manuscript: Warning: {trusted_proxies_notice}")
    for warning in _warn_security_posture(runtime):
        print(f"cb-manuscript: Warning: {warning}")

    print(f"root: {runtime.layout.root}")
    print(f"profile: {runtime.environment}")
    print(f"project: {runtime.project}")
    print(f"edge service: {'enabled' if runtime.edge_enabled else 'disabled'}")
    role_hosts = ", ".join(
        f"{role}={runtime.values.get(host_key, '').strip() or '(unset)'}"
        for role, host_key, _port_key in ROLE_HOST_SETTINGS
    )
    print(f"role hosts: {role_hosts}")
    raw_provider = _effective(runtime.values, "CLAIRE_PROVIDER").strip().lower()
    if not raw_provider:
        raw_provider = _get_provider_from_providers_json(runtime)
    print(f"provider: {raw_provider or 'mock'}")

    print("preflight: OK")
    return 0


def command_health(runtime: Runtime) -> int:
    result = run_compose(
        runtime,
        (
            "exec",
            "-T",
            "api",
            "claire",
            "liveness",
        ),
        check=False,
    )
    return result.returncode


def command_remote(layout: Layout, action: str) -> int:
    if not layout.deploy_script.is_file():
        raise ManuscriptError(f"Remote deployment script not found: {layout.deploy_script}")
    env = os.environ.copy()
    env[ENVIRONMENT_KEY] = PRODUCTION
    env["DEPLOY_ACTION"] = action
    result = run_command(
        ("bash", str(layout.deploy_script)),
        cwd=layout.root,
        env=env,
        check=False,
    )
    return result.returncode


def command_version(layout: Layout) -> int:
    print(f"cb-manuscript {VERSION}")
    revision = run_command(
        ("git", "rev-parse", "--short", "HEAD"),
        cwd=layout.root,
        capture=True,
        check=False,
    )
    if revision.returncode == 0 and _captured_stdout(revision).strip():
        print(f"source {_captured_stdout(revision).strip()}")
    for dev in (False, True):
        state = _read_state(layout.state_for(dev=dev))
        if state:
            print(
                "deployed "
                f"{state.get('source_revision') or 'unknown'} "
                f"({state.get('profile') or 'unknown'}, "
                f"{state.get('updated_at') or 'unknown'})"
            )
    return 0


def _upsert_dotenv_values(path: Path, updates: Mapping[str, str]) -> None:
    """Update or append key=value entries in a dotenv file while keeping comments and order."""

    lines = path.read_text(encoding="utf-8").splitlines(keepends=True) if path.is_file() else []
    seen: set[str] = set()
    updated_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            updated_lines.append(line)
            continue
        prefix = "export " if stripped.startswith("export ") else ""
        candidate = stripped[7:].lstrip() if prefix else stripped
        if "=" not in candidate:
            updated_lines.append(line)
            continue
        key, _rest = candidate.split("=", 1)
        clean_key = key.strip()
        if clean_key in updates:
            seen.add(clean_key)
            updated_lines.append(f"{prefix}{clean_key}={updates[clean_key]}\n")
        else:
            updated_lines.append(line)

    if updated_lines and not updated_lines[-1].endswith("\n"):
        updated_lines[-1] += "\n"
    for key, value in updates.items():
        if key not in seen:
            updated_lines.append(f"{key}={value}\n")
    _atomic_write(path, "".join(updated_lines), mode=0o600)


# Build cache cleanup (`clean`). The default builder keeps one BuildKit cache for all builds of the Docker host, and `docker builder prune` has no project filter.
# Thus `clean` selects records one by one: a record of this project that a newer record of the same step replaced, and that no build used after the replacement.
BUILD_CACHE_EXEC_PREFIX = "mount / from exec /bin/sh -c "
BUILD_CACHE_PULLED_PREFIX = "pulled from "
BUILD_CACHE_FILE_KEYWORDS = frozenset({"COPY", "ADD", "WORKDIR"})
_BUILD_CACHE_LABEL_RE = re.compile(r"^\[[^\]]*\]\s*")
_DOCKER_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\.(\d+))? ([+-]\d{4})")
_DOCKER_SIZE_RE = re.compile(r"^([\d.]+)\s*([kKMGT]?B)$")
_DOCKER_SIZE_UNITS = {"B": 1, "kB": 1000, "KB": 1000, "MB": 1000**2, "GB": 1000**3, "TB": 1000**4}


@dataclass(frozen=True)
class DockerfileSteps:
    """The build steps of the project's Dockerfiles in the form of BuildKit record descriptions."""

    steps: frozenset[str]
    images: frozenset[str]


@dataclass(frozen=True)
class BuildCacheRecord:
    id: str
    parents: tuple[str, ...]
    description: str
    cache_type: str
    in_use: bool
    created_at: datetime
    last_used_at: datetime | None
    size: int


def _normalize_space(text: str) -> str:
    return " ".join(text.split())


def _image_reference(ref: str) -> str:
    """Return the reference as BuildKit writes it in `pulled from <reference>@<digest>`."""

    name = ref.split("@", 1)[0]
    first = name.split("/", 1)[0]
    if "/" not in name:
        name = f"docker.io/library/{name}"
    elif "." not in first and ":" not in first and first != "localhost":
        name = f"docker.io/{name}"
    if ":" not in name.rsplit("/", 1)[-1]:
        name = f"{name}:latest"
    return name


def _build_cache_step_key(description: str) -> str:
    """Return the step text of a record description without the stage label `[stage n/m]`."""

    text = _normalize_space(_BUILD_CACHE_LABEL_RE.sub("", description, count=1))
    keyword, _, rest = text.partition(" ")
    if keyword.upper() in BUILD_CACHE_FILE_KEYWORDS:
        return f"{keyword.upper()} {rest}".strip()
    return text


def parse_dockerfile_steps(texts: Iterable[str]) -> DockerfileSteps:
    steps: set[str] = set()
    images: set[str] = set()
    for text in texts:
        logical: list[str] = []
        current = ""
        for raw in text.splitlines():
            line = raw.strip()
            if line.startswith("#") or (not line and not current):
                continue
            if line.endswith("\\"):
                current += line[:-1] + " "
                continue
            logical.append(current + line)
            current = ""
        if current:
            logical.append(current)
        stage_names: set[str] = set()
        for line in logical:
            word, _, rest = line.partition(" ")
            keyword = word.upper()
            if keyword == "FROM":
                tokens = [token for token in rest.split() if not token.startswith("--")]
                if not tokens:
                    continue
                ref = tokens[0]
                if "$" not in ref and ref.lower() not in stage_names and ref != "scratch":
                    images.add(_image_reference(ref))
                if len(tokens) >= 3 and tokens[1].upper() == "AS":
                    stage_names.add(tokens[2].lower())
            elif keyword == "RUN":
                # Only the shell form gives the description `mount / from exec /bin/sh -c <command>`.
                if not rest.lstrip().startswith(("[", "--")) and "<<" not in rest:
                    steps.add(_normalize_space(BUILD_CACHE_EXEC_PREFIX + rest))
            elif keyword in BUILD_CACHE_FILE_KEYWORDS:
                steps.add(_normalize_space(f"{keyword} {rest}"))
    return DockerfileSteps(steps=frozenset(steps), images=frozenset(images))


def _parse_docker_time(text: str) -> datetime | None:
    match = _DOCKER_TIME_RE.match(text.strip())
    if not match:
        return None
    fraction = (match.group(2) or "0")[:6].ljust(6, "0")
    return datetime.strptime(f"{match.group(1)}.{fraction} {match.group(3)}", "%Y-%m-%d %H:%M:%S.%f %z")


def _parse_docker_size(text: str) -> int:
    match = _DOCKER_SIZE_RE.match(text.strip())
    if not match:
        return 0
    return int(float(match.group(1)) * _DOCKER_SIZE_UNITS[match.group(2)])


def _format_bytes(size: int) -> str:
    for unit, factor in (("GB", 1000**3), ("MB", 1000**2), ("kB", 1000)):
        if size >= factor:
            return f"{size / factor:.2f} {unit}"
    return f"{size} B"


def parse_build_cache_records(payload: str) -> list[BuildCacheRecord]:
    """Parse the output of `docker system df -v --format '{{json .BuildCache}}'`. Raise ValueError when the output is not a list of records."""

    data = json.loads(payload or "null")
    if data is None:
        return []
    if not isinstance(data, list):
        raise ValueError("build cache output is not a list")
    records: list[BuildCacheRecord] = []
    for item in data:
        if not isinstance(item, dict) or not item.get("ID"):
            raise ValueError("build cache record has no ID")
        created_at = _parse_docker_time(str(item.get("CreatedAt", "")))
        if created_at is None:
            raise ValueError(f"build cache record {item['ID']} has no creation time")
        parent_text = str(item.get("Parent") or "")
        records.append(
            BuildCacheRecord(
                id=str(item["ID"]),
                parents=tuple(sorted(part.strip() for part in parent_text.split(",") if part.strip())),
                description=str(item.get("Description") or ""),
                cache_type=str(item.get("CacheType") or ""),
                in_use=str(item.get("InUse", "")).lower() == "true",
                created_at=created_at,
                last_used_at=_parse_docker_time(str(item.get("LastUsedAt") or "")),
                size=_parse_docker_size(str(item.get("Size") or "")),
            )
        )
    return records


def superseded_build_cache_records(records: Sequence[BuildCacheRecord], steps: DockerfileSteps) -> list[BuildCacheRecord]:
    """Return the records to remove, leaves first.

    A record belongs to the project when each record of its chain is a step or a FROM image of the project's Dockerfiles. A record without a description is a base image layer and does not decide.
    A record is superseded when a newer record of the same step on the same parent exists and no build used the record or its descendants after the newer record was made. BuildKit does not always update the last use of a parent on a cache hit, thus the last use is the latest time in the subtree.
    The result contains the superseded records and their descendants. A record stays when one of its children stays, because BuildKit does not remove a parent that has a child.
    """

    by_id = {record.id: record for record in records}
    children: dict[str, list[str]] = {}
    for record in records:
        for parent in record.parents:
            children.setdefault(parent, []).append(record.id)

    project_memo: dict[str, bool] = {}

    def is_project(record_id: str) -> bool:
        if record_id in project_memo:
            return project_memo[record_id]
        record = by_id.get(record_id)
        if record is None:
            result = False
        else:
            description = record.description
            if not description:
                own = True
            elif description.startswith(BUILD_CACHE_PULLED_PREFIX):
                own = _image_reference(description[len(BUILD_CACHE_PULLED_PREFIX) :].strip()) in steps.images
            else:
                own = _build_cache_step_key(description) in steps.steps
            result = own and all(is_project(parent) for parent in record.parents)
        project_memo[record_id] = result
        return result

    use_memo: dict[str, datetime] = {}

    def latest_use(record_id: str) -> datetime:
        if record_id not in use_memo:
            record = by_id[record_id]
            times = [record.created_at] + ([record.last_used_at] if record.last_used_at else [])
            times.extend(latest_use(child) for child in children.get(record_id, ()))
            use_memo[record_id] = max(times)
        return use_memo[record_id]

    groups: dict[tuple[tuple[str, ...], str], list[BuildCacheRecord]] = {}
    for record in records:
        if record.cache_type != "regular" or not record.description or record.description.startswith(BUILD_CACHE_PULLED_PREFIX):
            continue
        if is_project(record.id):
            groups.setdefault((record.parents, _build_cache_step_key(record.description)), []).append(record)

    superseded: set[str] = set()
    for versions in groups.values():
        versions.sort(key=lambda record: record.created_at)
        for older, newer in zip(versions, versions[1:]):
            if latest_use(older.id) <= newer.created_at:
                superseded.add(older.id)

    candidates: set[str] = set()
    stack = list(superseded)
    while stack:
        record_id = stack.pop()
        if record_id not in candidates:
            candidates.add(record_id)
            stack.extend(children.get(record_id, ()))

    removable_memo: dict[str, bool] = {}

    def removable(record_id: str) -> bool:
        if record_id not in removable_memo:
            record = by_id[record_id]
            removable_memo[record_id] = (
                record_id in candidates
                and record.cache_type == "regular"
                and not record.in_use
                and is_project(record_id)
                and all(removable(child) for child in children.get(record_id, ()))
            )
        return removable_memo[record_id]

    ordered: list[BuildCacheRecord] = []
    visited: set[str] = set()

    def visit(record_id: str) -> None:
        if record_id in visited:
            return
        visited.add(record_id)
        for child in children.get(record_id, ()):
            visit(child)
        if removable(record_id):
            ordered.append(by_id[record_id])

    for record_id in sorted(superseded, key=lambda item: by_id[item].created_at):
        visit(record_id)
    return ordered


def _project_dockerfile_texts(root: Path) -> list[str]:
    listing = run_command(("git", "ls-files", "-z", "--", "*Dockerfile"), cwd=root, capture=True, check=False)
    if listing.returncode:
        return []
    texts: list[str] = []
    for name in _captured_stdout(listing).split("\0"):
        if name and (root / name).is_file():
            texts.append((root / name).read_text(encoding="utf-8", errors="replace"))
    return texts


def _read_build_cache_records(root: Path) -> list[BuildCacheRecord] | None:
    listing = run_command(("docker", "system", "df", "-v", "--format", "{{json .BuildCache}}"), cwd=root, capture=True, check=False)
    if listing.returncode:
        return None
    try:
        return parse_build_cache_records(_captured_stdout(listing).strip())
    except ValueError:
        return None


def _clean_build_cache(root: Path, *, dry_run: bool) -> None:
    texts = _project_dockerfile_texts(root)
    if not texts:
        print("Build cache: not pruned. `git ls-files` found no Dockerfile of this project.")
        return
    records = _read_build_cache_records(root)
    if records is None:
        print("Build cache: not pruned. Docker did not give a readable list of build cache records.")
        return
    targets = superseded_build_cache_records(records, parse_dockerfile_steps(texts))
    if not targets:
        print("Build cache: no superseded records of this project.")
        return
    total = _format_bytes(sum(record.size for record in targets))
    if dry_run:
        print(f"  [dry-run] would remove {len(targets)} superseded build cache records of this project ({total})")
        return
    print(f"Removing {len(targets)} superseded build cache records of this project ({total}), one Docker call for each record...")
    for record in targets:
        run_command(("docker", "builder", "prune", "-f", "--filter", f"id={record.id}"), cwd=root, capture=True, check=False)
    after = _read_build_cache_records(root)
    if after is None:
        print("Build cache: Docker did not give the list after the prune. The number of removed records is not known.")
        return
    remaining = {record.id for record in after} & {record.id for record in targets}
    print(f"Build cache: removed {len(targets) - len(remaining)} of {len(targets)} records.")


def command_clean(
    runtime: Runtime,
    *,
    dry_run: bool = False,
    all_images: bool = False,
    legacy_only: bool = False,
) -> int:
    print("cb-manuscript clean: scanning for unused Docker resources...")

    # 1. Check legacy containers
    legacy_found: list[str] = []
    for name in LEGACY_CONTAINERS:
        check_proc = run_command(
            ("docker", "ps", "-a", "-q", "--filter", f"name=^/{name}$"),
            cwd=runtime.layout.root,
            capture=True,
            check=False,
        )
        if _captured_stdout(check_proc).strip():
            legacy_found.append(name)

    if legacy_found:
        print(f"Legacy containers found: {', '.join(legacy_found)}")
        if not dry_run:
            for name in legacy_found:
                run_command(
                    ("docker", "rm", "-f", name),
                    cwd=runtime.layout.root,
                    check=False,
                )
            print(f"Legacy containers removed: {', '.join(legacy_found)}")
        else:
            print("  [dry-run] would remove legacy containers")
    else:
        print("Legacy containers: none found")

    if legacy_only:
        print("cb-manuscript clean: legacy container cleanup completed.")
        return 0

    # 2. Check stopped compose containers for current project
    if not dry_run:
        rm_res = run_compose(runtime, ("rm", "-f"), check=False, capture=True)
        cleaned = _captured_stdout(rm_res).strip()
        if cleaned:
            print(f"Removed stopped project containers:\n{cleaned}")
        else:
            print("Stopped project containers: none")
    else:
        ps_res = run_compose(
            runtime,
            ("ps", "-a", "--status", "exited", "-q"),
            check=False,
            capture=True,
        )
        exited = _captured_stdout(ps_res).split()
        if exited:
            print(f"Stopped project containers: {len(exited)} container(s) found to remove")
        else:
            print("Stopped project containers: none")

    # 3. Clean dangling or unused images of this Compose project only.
    # Compose puts the project label on each image that it builds. A dangling image that a rebuild left keeps the label. Images of other projects and pulled base images do not have this label.
    project_filter = ("--filter", f"label=com.docker.compose.project={runtime.project}")
    if all_images:
        prune_argv = ("docker", "image", "prune", "-a", "-f", *project_filter)
        print(f"Pruning all unused Docker images of project {runtime.project} (--all)...")
    else:
        prune_argv = ("docker", "image", "prune", "-f", *project_filter)
        print(f"Pruning dangling Docker images of project {runtime.project}...")
    if not dry_run:
        run_command(prune_argv, cwd=runtime.layout.root, check=False)
    else:
        print(f"  [dry-run] would run {' '.join(prune_argv)}")

    # 4. Remove the superseded build cache records of this project. The cache of each current build step stays.
    _clean_build_cache(runtime.layout.root, dry_run=dry_run)

    print("cb-manuscript clean: cleanup completed successfully.")
    return 0


def _app_guard_reason(args: Sequence[str]) -> str | None:
    if not args or args[0] in {"-h", "--help"}:
        return None
    command = args[0]
    if command.startswith("-"):
        return "claire global option unclassified in cb-manuscript safety policy"
    if command in APP_GUARDED_COMMANDS:
        return APP_GUARDED_COMMANDS[command]
    applies = any(
        token.startswith("--")
        and len(token) > 2
        and "--apply".startswith(token)
        for token in args[1:]
    )
    if command in {"recanonicalize", "tbox-reconcile", "idp-migrate-issuer"} and applies:
        return "maintenance command that modifies persistent data"
    if command in APP_ONE_OFF_COMMANDS:
        return None
    return "unclassified app command in cb-manuscript safety policy"


def _prepare_app_args(args: Sequence[str], *, dev: bool = False) -> tuple[str, ...]:
    prefix = "./cb-manuscript dev app" if dev else "./cb-manuscript app"
    top_prefix = "./cb-manuscript dev" if dev else "./cb-manuscript"
    remaining = list(args)
    advanced = bool(remaining[:1] == [APP_ADVANCED_OPTION])
    if advanced:
        remaining.pop(0)
    if remaining[:1] == ["--"]:
        remaining.pop(0)
    if not remaining:
        raise ManuscriptError(
            f"A claire command is required after app. "
            f"See `{prefix} --help` for available commands."
        )

    reason = _app_guard_reason(remaining)
    if reason and not advanced:
        command = _display_argv(remaining)
        if remaining[0] == "migrate":
            raise ManuscriptError(
                f"`{prefix} {command}` is blocked by default: {reason}. "
                f"Run `{top_prefix} update` (or `{top_prefix} install`) to apply schema migrations, or use `{prefix} {APP_ADVANCED_OPTION} {command}` to bypass safety guards."
            )
        raise ManuscriptError(
            f"`{prefix} {command}` is blocked by default: {reason}. "
            f"To run directly without safety guards, use `{prefix} {APP_ADVANCED_OPTION} {command}`."
        )
    if advanced:
        detail = f": {reason}" if reason else ""
        print(
            "cb-manuscript: warning: app --advanced does not guarantee service quiescence, "
            f"migration ordering, backup, or recoverability{detail}",
            file=sys.stderr,
        )
    return tuple(remaining)


def _logs_compose_args(args: Sequence[str]) -> tuple[str, ...]:
    """Arguments of `docker compose logs`. Each line gets the Docker record time (UTC with `Z`): a program that writes no time, or no offset, then has one (docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.4)."""

    options = list(args)
    if "--" in options:
        options = options[: options.index("--")]
    if "--timestamps" in options or "-t" in options:
        return ("logs", *args)
    return ("logs", "--timestamps", *args)


def dispatch_passthrough(
    runtime: Runtime, command: str, args: Sequence[str]
) -> int:
    if command == "up":
        _prepare_federation_mounts(runtime)
        _prepare_log_mounts(runtime)
        if args:
            compose_args = ("up", *args)
        else:
            compose_args = (
                "up",
                "-d",
                "--wait",
                "--wait-timeout",
                str(runtime.wait_timeout),
            )
    elif command == "down":
        compose_args = ("down", *args)
    elif command == "restart":
        compose_args = ("restart", *args)
    elif command == "status":
        compose_args = ("ps", *args)
    elif command == "logs":
        compose_args = _logs_compose_args(args)
    elif command == "compose":
        compose_args = tuple(args[1:]) if args and args[0] == "--" else tuple(args)
        if not compose_args:
            raise ManuscriptError("Docker Compose arguments required after compose.")
    elif command == "app":
        app_args = _prepare_app_args(args, dev=runtime.dev)
        surface = SURFACE_DEV_APP if runtime.dev else SURFACE_HOST_APP
        compose_args = (
            "run",
            "--rm",
            "--no-deps",
            "-e",
            f"{EXECUTION_SURFACE_KEY}={surface}",
            "api",
            "claire",
            *app_args,
        )
    elif command == "shell":
        remaining = list(args)
        service = "api"
        if remaining and remaining[0] != "--":
            service = remaining.pop(0)
        if remaining[:1] == ["--"]:
            remaining.pop(0)
        shell_command = remaining or ["bash"]
        compose_args = ("exec", service, *shell_command)
    else:  # pragma: no cover - guarded by PASSTHROUGH_COMMANDS
        raise ManuscriptError(f"Unknown command: {command}")

    result = run_compose(
        runtime,
        compose_args,
        all_profiles=command == "down",
        check=False,
    )
    return result.returncode


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cb-manuscript",
        description=(
            f"Claire container management tool.\n"
            f"Environment is selected via {ENVIRONMENT_KEY} ({DEVELOPMENT}/{PRODUCTION}); `dev` is a convenience alias."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  ./cb-manuscript init            # Initialize configuration and directories\n"
            "  ./cb-manuscript preflight       # Pre-flight check configuration and environment\n"
            "  ./cb-manuscript install         # Build, migrate, start, and healthcheck\n"
            "  ./cb-manuscript update          # Update source, rebuild, and restart\n"
            "  ./cb-manuscript status          # Check container status\n"
            "  ./cb-manuscript logs -f api     # View real-time logs for api service\n"
            "  ./cb-manuscript shell           # Interactive shell in api container\n"
            "  ./cb-manuscript health          # Check API liveness\n"
            "  ./cb-manuscript app doctor      # Diagnose knowledge graph & DB integrity\n"
            "  ./cb-manuscript app health      # Diagnose full application health\n"
            "  ./cb-manuscript dev <command>   # Run in development environment"
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. init
    init_cmd = subparsers.add_parser(
        "init",
        help="Initialize .env/.env.dev and data directory",
        description=(
            "Create .env and .env.dev environment files and initialize the data/ directory.\n\n"
            "Actions:\n"
            "  - Copy templates from .env.example and .env.dev.example (preserves existing files)\n"
            "  - Configure domain, host bind IP, and Cloudflare IP filter\n"
            "  - Create data/ and certs/ directories"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  ./cb-manuscript init          # Initialize production configuration\n"
            "  ./cb-manuscript init --fqdn claire.example.org --site-domain example.org --usercontent-fqdn usercontent.example.org --non-interactive\n"
            "  ./cb-manuscript dev init      # Initialize development configuration"
        ),
    )
    init_cmd.add_argument("--fqdn", default=None, help="Public domain hostname (CLAIRE_FQDN).")
    init_cmd.add_argument("--site-domain", default=None, help="Registrable site domain and ActivityPub handle domain (CLAIRE_SITE_DOMAIN).")
    init_cmd.add_argument("--usercontent-fqdn", default=None, help="Host of the HTML that accounts make (CLAIRE_USERCONTENT_FQDN). A new production server needs it: the server starts in network mode.")
    init_cmd.add_argument("--media-fqdn", default=None, help="Optional host of cached media (CLAIRE_MEDIA_FQDN).")
    init_cmd.add_argument("--api-bind", default=None, help="Edge host IPv4 bind address (CB_API_BIND).")
    init_cmd.add_argument("--cloudflare-ips-only", nargs="?", const="1", default=None, help="Set CLAIRE_CLOUDFLARE_IPS_ONLY (1/0 or true/false).")
    init_cmd.add_argument("--non-interactive", action="store_true", help="Skip interactive TTY prompts.")

    # 2. preflight
    subparsers.add_parser(
        "preflight",
        help="Check configuration and Docker Compose preflight",
        description=(
            "Pre-flight check deployment configuration, Docker Compose validity, network, and security constraints.\n\n"
            "Checks:\n"
            "  - Environment files (.env / .env.dev) existence and syntax\n"
            "  - CB_API_BIND (IPv4), CB_API_PORT, and CLAIRE_FQDN consistency (rejects placeholder in production)\n"
            "  - Role hosts CLAIRE_USERCONTENT_FQDN / CLAIRE_MEDIA_FQDN\n"
            "  - CLAIRE_TRUSTED_PROXIES CIDRs (a warning in production when it is empty)\n"
            "  - Fedify sidecar host port CB_FEDIFY_PORT in development\n"
            "  - Edge service public authority in production (from CLAIRE_FQDN)\n"
            "  - Docker compose config syntax and legacy container conflicts\n"
            "  - data/ directory permissions (0700)"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  ./cb-manuscript preflight        # Check production configuration\n"
            "  ./cb-manuscript dev preflight    # Check development configuration"
        ),
    )

    # 3. install
    subparsers.add_parser(
        "install",
        help="Build images, migrate database, start services, and verify health",
        description=(
            "Execute initial installation and service startup; finish admin setup through web /setup.\n\n"
            "Steps:\n"
            "  1. Pre-flight check (preflight)\n"
            "  2. Build Docker images (docker compose build)\n"
            "  3. Migrate database (claire migrate)\n"
            "  4. Start Compose service stack (up -d --wait)\n"
            "  5. API healthcheck (health)"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  ./cb-manuscript install       # Initial production install and start\n"
            "  ./cb-manuscript dev install   # Initial development install and start"
        ),
    )

    # 4. update
    update = subparsers.add_parser(
        "update",
        help="Fast-forward update and safely restart services",
        description=(
            "Fast-forward pull Git source, rebuild images, check active ingests, and restart services in a safe order.\n\n"
            "Steps:\n"
            "  1. Check Git working tree and fast-forward pull (skipped if --no-fetch is given)\n"
            "  2. Rebuild Docker images\n"
            "  3. Check for active ingest jobs before stopping running services\n"
            "  4. Safely stop services and migrate DB\n"
            "  5. Restart Compose services (up -d --wait)\n"
            "  6. API healthcheck"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  ./cb-manuscript update                       # git pull, rebuild, and restart\n"
            "  ./cb-manuscript update --no-fetch            # Redeploy current code without git fetch\n"
            "  ./cb-manuscript update --wait-ingest         # Wait for active ingests before restart\n"
            "  ./cb-manuscript update --force-restart       # Restart immediately despite active ingests"
        ),
    )
    update.add_argument("--no-fetch", action="store_true", help="Skip git pull (fetch) and redeploy using local source")
    ingest_policy = update.add_mutually_exclusive_group()
    ingest_policy.add_argument("--wait-ingest", action="store_true", help="Wait for active ingest jobs to finish before restarting services")
    ingest_policy.add_argument("--force-restart", action="store_true", help="Proceed with service restart immediately even if active ingest jobs are running")
    update.add_argument("--wait-ingest-timeout", type=int, default=DEFAULT_WAIT_INGEST_TIMEOUT, help=f"Maximum seconds to wait for active ingests with --wait-ingest (default: {DEFAULT_WAIT_INGEST_TIMEOUT})")
    update.add_argument("--yes", "-y", action="store_true", dest="yes", help="Disable interactive prompts; abort if active ingests exist unless --wait-ingest or --force-restart is specified")

    # 5. backup
    backup = subparsers.add_parser(
        "backup",
        help="Backup data/plugins to a verifiable directory or archive",
        description=(
            "Backup data directory (DB, etc.) and plugin folder (CB_PLUGINS_DIR).\n"
            "Automatically computes checksums and metadata (manifest.json) to verify integrity."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  ./cb-manuscript backup                               # Default directory backup (backups/cb-YYYYMMDDTHHMMSSZ/, UTC)\n"
            "  ./cb-manuscript backup --format archive              # Compressed archive backup (.tar.gz)\n"
            "  ./cb-manuscript backup --component data              # Backup only data component\n"
            "  ./cb-manuscript backup --with-logs                   # Also back up the log directory (CB_LOG_DIR) as the component logs\n"
            "  ./cb-manuscript backup --replace                     # Overwrite existing backup if ID conflicts"
        ),
    )
    backup.add_argument(
        "--format",
        choices=("directory", "archive"),
        default="directory",
        help="Backup format: directory=backups/cb-YYYYMMDDTHHMMSSZ/, archive=.tar.gz (default: directory)",
    )
    backup.add_argument(
        "--component",
        choices=BACKUP_STANDARD_COMPONENTS,
        action="append",
        help="Components to backup (data, plugins; repeatable; default: data and plugins)",
    )
    backup.add_argument(
        "--with-logs",
        action="store_true",
        dest="with_logs",
        help="Also back up the log directory (CB_LOG_DIR) as a separate component (logs). A backup has no logs without this option.",
    )
    backup.add_argument(
        "--replace",
        "--force",
        "-f",
        action="store_true",
        dest="replace",
        help="Replace existing backup if present",
    )

    # 6. restore
    restore = subparsers.add_parser(
        "restore",
        help="Verify and restore data from backup directory or archive",
        description=(
            "Verify integrity of backup directory or archive (.tar.gz) and restore data.\n"
            "When source path is omitted, displays available backups for interactive number selection.\n"
            "Stopping services prior to restore is recommended for safety."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  ./cb-manuscript restore                                # Interactive backup selection from list\n"
            "  ./cb-manuscript restore backups/cb-20260820-193000 --yes # Direct restore with confirmation\n"
            "  ./cb-manuscript restore backups/cb-20260820-193000.tar.gz --component data -y"
        ),
    )
    restore.add_argument(
        "source",
        nargs="?",
        default=None,
        help="Path to backup directory or .tar.gz archive to restore (optional; prompts from list if omitted)",
    )
    restore.add_argument(
        "--component",
        choices=BACKUP_COMPONENTS,
        action="append",
        help="Components to restore (data, plugins, logs; repeatable; default: all from backup). The restore of logs puts back each log file that the log directory does not have.",
    )
    restore.add_argument(
        "--yes",
        "-y",
        action="store_true",
        dest="yes",
        help="Explicitly confirm replacement of current selected components without prompt",
    )

    # 7. health
    subparsers.add_parser(
        "health",
        help="Check liveness of running API",
        description=(
            "Check response from running API container HTTP liveness endpoint (GET /health).\n\n"
            "Note: For detailed application health (degraded, DB stats, etc.), use './cb-manuscript app health'."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  ./cb-manuscript health        # Check production API liveness\n"
            "  ./cb-manuscript dev health    # Check development API liveness"
        ),
    )

    # 8. version
    subparsers.add_parser(
        "version",
        help="Display wrapper and source versions",
        description="Display cb-manuscript wrapper version and packaged claire version.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # 9. clean
    clean = subparsers.add_parser(
        "clean",
        help="Remove stopped containers, legacy containers, unused images, and superseded build cache of this project",
        description=(
            "Remove stopped and legacy containers, unused images, and superseded build cache records of this Compose project to reclaim disk space.\n"
            "The command does not touch containers, images, or caches of other projects on the Docker host.\n\n"
            "Actions:\n"
            "  - Stop and remove legacy containers (claire_bot, claire_api, etc.)\n"
            "  - Remove stopped/exited Compose containers of this project\n"
            "  - Prune dangling images of this project (or all unused images of this project with --all)\n"
            "  - Remove superseded build cache records of this project\n\n"
            "The selector for images is the label com.docker.compose.project=<project>. Compose puts this label on the images that it builds.\n"
            "Pulled base images stay.\n\n"
            "The default builder keeps one build cache for all projects of the Docker host. Thus the command removes a build cache record only when:\n"
            "  - each step of its chain is a step or a FROM image of a Dockerfile of this repository (`git ls-files`), and\n"
            "  - a newer record of the same step replaced it, and no build used it after the replacement.\n"
            "The latest record of each step stays, thus the next build uses the cache as before."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  ./cb-manuscript clean                # Remove legacy and stopped containers, dangling images, superseded build cache\n"
            "  ./cb-manuscript clean --dry-run      # Preview cleanup actions without deleting\n"
            "  ./cb-manuscript clean --all          # Also prune all unused images of this project\n"
            "  ./cb-manuscript clean --legacy-only  # Clean only legacy named containers\n"
            "  ./cb-manuscript dev clean            # Clean development containers and images"
        ),
    )
    clean.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview actions without removing containers or images",
    )
    clean.add_argument(
        "--all",
        "-a",
        dest="all_images",
        action="store_true",
        help="Prune all unused images of this project, not only dangling ones",
    )
    clean.add_argument(
        "--legacy-only",
        action="store_true",
        help="Remove only legacy named containers (claire_bot, claire_api, etc.)",
    )

    # 9. up
    subparsers.add_parser(
        "up",
        help=PASSTHROUGH_HELP["up"],
        description=(
            "Start Docker Compose services.\n"
            "Running without arguments starts safely in background (-d --wait --wait-timeout <timeout>).\n"
            "Passing additional arguments forwards them to docker compose up.\n"
            "The Fedify sidecar (service fedify) starts with the other services. Its service key comes from `update` or `install`.\n"
            "In production, the edge service (service edge) starts with the other services and publishes the host port CB_API_PORT."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Key Compose options and arguments:\n"
            "  -d, --detach          Run containers in background\n"
            "  --build               Build images before starting containers\n"
            "  --no-deps             Do not start linked services\n"
            "  [service ...]         Specific service names to start (e.g. api, bot)\n\n"
            "Examples:\n"
            "  ./cb-manuscript up                    # Default safe startup (-d --wait)\n"
            "  ./cb-manuscript up --build            # Rebuild images and start\n"
            "  ./cb-manuscript up -d api             # Start only api service in background"
        ),
    )

    # 10. down
    subparsers.add_parser(
        "down",
        help=PASSTHROUGH_HELP["down"],
        description=(
            "Stop running Docker Compose services and remove containers.\n"
            "Runs docker compose --profile * down across all profiles (including bot)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Key Compose options:\n"
            "  -v, --volumes         Remove named volumes (Caution: persistent data may be deleted)\n"
            "  --remove-orphans      Remove orphan containers not defined in Compose file\n"
            "  -t, --timeout sec     Shutdown timeout in seconds\n\n"
            "Examples:\n"
            "  ./cb-manuscript down                  # Safely stop and remove all services\n"
            "  ./cb-manuscript down --remove-orphans # Remove including orphan containers"
        ),
    )

    # 11. restart
    subparsers.add_parser(
        "restart",
        help=PASSTHROUGH_HELP["restart"],
        description="Restart running Docker Compose services (docker compose restart).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Arguments:\n"
            "  [service ...]         Service names to restart (restarts all services if omitted)\n\n"
            "Examples:\n"
            "  ./cb-manuscript restart               # Restart all services\n"
            "  ./cb-manuscript restart api           # Restart only api service\n"
            "  ./cb-manuscript restart bot           # Restart only bot service"
        ),
    )

    # 12. status
    subparsers.add_parser(
        "status",
        help=PASSTHROUGH_HELP["status"],
        description="Display running status of Docker Compose containers (docker compose ps).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Key Compose options:\n"
            "  -a, --all             Show all containers including stopped ones\n"
            "  --format format       Output format (table, json, etc.)\n"
            "  --status status       Filter by status (running, exited, paused, etc.)\n"
            "  [service ...]         Specific service names to query (e.g. api, bot)\n\n"
            "Examples:\n"
            "  ./cb-manuscript status                # Running services status\n"
            "  ./cb-manuscript status -a             # Full status including stopped containers\n"
            "  ./cb-manuscript status --format json  # Output in JSON format"
        ),
    )

    # 13. logs
    subparsers.add_parser(
        "logs",
        help=PASSTHROUGH_HELP["logs"],
        description=(
            "Display logs of Docker Compose services (docker compose logs).\n\n"
            "Target services:\n"
            "  api                   API web server container\n"
            "  bot                   Telegram bot runner (server bot and per-account bots)"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Key Compose options and arguments:\n"
            "  -f, --follow          Stream logs in real time\n"
            "  --tail lines          Number of lines to show from end of logs (default: all)\n"
            "  --since time          Filter logs since timestamp (e.g. 10m, 2026-08-18T10:00:00)\n"
            "  -t, --timestamps      Show log timestamps\n"
            "  [service ...]         Services to view logs for (e.g. api, bot)\n\n"
            "Examples:\n"
            "  ./cb-manuscript logs                  # View all service logs\n"
            "  ./cb-manuscript logs api              # View api service logs\n"
            "  ./cb-manuscript logs -f api           # Stream api logs in real time\n"
            "  ./cb-manuscript logs --tail 100 api   # View last 100 lines of api service logs"
        ),
    )

    # 14. shell
    subparsers.add_parser(
        "shell",
        help=PASSTHROUGH_HELP["shell"],
        description=(
            "Run a shell or command inside a running service container (docker compose exec).\n"
            "Default service is api, and default command is bash."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Syntax:\n"
            "  ./cb-manuscript shell [service] [-- command ...]\n\n"
            "Examples:\n"
            "  ./cb-manuscript shell                 # Interactive bash shell in api container\n"
            "  ./cb-manuscript shell bot             # Interactive bash shell in bot container\n"
            "  ./cb-manuscript shell api -- python3  # Run python3 REPL in api container\n"
            "  ./cb-manuscript shell api -- env      # Inspect environment variables in api container"
        ),
    )

    # 15. app
    subparsers.add_parser(
        "app",
        help=PASSTHROUGH_HELP["app"],
        description=(
            "Run a claire one-off command inside the api container with current environment (.env) and volume mounts (data) (docker compose run --rm --no-deps api claire ...).\n\n"
            "Safety Policy:\n"
            "  - One-off query and maintenance commands can be run by default.\n"
            "  - Service lifecycle commands (migrate, bot, serve-api, reextract, etc.) are blocked by default for safety.\n"
            "  - Use --advanced flag to run blocked commands."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Allowed Commands (one-off):\n"
            "  health, doctor, status, stats, search, ingest, refresh-run, recover-run, ...\n\n"
            "Guarded Commands (blocked by default):\n"
            "  migrate, bot, serve-api, recover-loop, refresh-loop, expand-loop, reextract\n\n"
            "Options:\n"
            "  --advanced            Bypass safety guards to execute guarded commands\n\n"
            "Examples:\n"
            "  ./cb-manuscript app health            # Check detailed application health\n"
            "  ./cb-manuscript app doctor            # Run app-level diagnostics\n"
            "  ./cb-manuscript app search \"query\"     # Run CLI search\n"
            "  ./cb-manuscript app --help            # Display claire CLI help\n"
            "  ./cb-manuscript app --advanced migrate # Bypass safety guards to run migration"
        ),
    )

    # 16. compose
    subparsers.add_parser(
        "compose",
        help=PASSTHROUGH_HELP["compose"],
        description=(
            "Advanced escape hatch to pass arbitrary arguments directly to Docker Compose with cb-manuscript environment settings (.env, project name, etc.) injected."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Syntax:\n"
            "  ./cb-manuscript compose [--] <args ...>\n\n"
            "Examples:\n"
            "  ./cb-manuscript compose ps\n"
            "  ./cb-manuscript compose config\n"
            "  ./cb-manuscript compose top\n"
            "  ./cb-manuscript compose -- exec api env"
        ),
    )

    # 17. remote
    remote = subparsers.add_parser(
        "remote",
        help="Remote execution via deploy.sh",
        description="Connect to SSH remote host via deploy.sh and execute deployment commands (production only).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  ./cb-manuscript remote install\n"
            "  ./cb-manuscript remote update"
        ),
    )
    remote_subparsers = remote.add_subparsers(dest="remote_action", required=True)
    remote_subparsers.add_parser(
        "install",
        help="Run cb-manuscript install on remote host",
        description="Connect to SSH remote host and perform initial installation (install).",
    )
    remote_subparsers.add_parser(
        "update",
        help="Run cb-manuscript update on remote host",
        description="Connect to SSH remote host and perform update.",
    )

    # 18. env
    env_cmd = subparsers.add_parser(
        "env",
        help="Manage environment files (.env / .env.dev)",
        description="Inspect and maintain environment files (.env / .env.dev).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  ./cb-manuscript env prune-retired --dry-run\n"
            "  ./cb-manuscript env prune-retired\n"
            "  ./cb-manuscript dev env prune-retired --comment"
        ),
    )
    env_subparsers = env_cmd.add_subparsers(dest="env_action", required=True)
    prune_retired = env_subparsers.add_parser(
        "prune-retired",
        help="Remove or comment out retired Rauthy/OIDC-cutover variables from env files",
        description="Remove or comment out retired Rauthy/OIDC-cutover keys (CB_RAUTHY*, CLAIRE_OAUTH_*, CLAIRE_ADMIN_BOOTSTRAP_*, CLAIRE_AUTH_OIDC_ONLY) while keeping comments and other keys unchanged.",
    )
    prune_retired.add_argument("--dry-run", action="store_true", help="Report retired variables without modifying env files")
    prune_retired.add_argument("--comment", action="store_true", help="Comment out retired lines with '# [retired] ' instead of deleting them")
    return parser


def _split_dev_prefix(argv: Sequence[str]) -> tuple[bool, list[str]]:
    args = list(argv)
    if args[:1] == ["dev"]:
        return True, args[1:]
    return False, args


def _validate_remote_environment(layout: Layout, *, legacy_dev: bool) -> None:
    if legacy_dev:
        raise ManuscriptError("remote install/update can only be executed in production environment.")
    process_value = os.environ.get(ENVIRONMENT_KEY)
    if process_value is not None:
        environment = _parse_environment(process_value, source="process environment")
    else:
        values = read_dotenv(layout.env)
        environment = _parse_environment(
            values.get(ENVIRONMENT_KEY, ""),
            source=str(layout.env),
        )
    if environment != PRODUCTION:
        raise ManuscriptError(
            f"remote install/update is reserved for {ENVIRONMENT_KEY}={PRODUCTION}."
        )


def main(argv: Sequence[str] | None = None, *, root: Path | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    dev, args = _split_dev_prefix(raw)
    layout = Layout((root or Path(__file__).resolve().parents[1]).resolve())

    # The development network (docs/design/CONTRIBUTOR_DEVELOPMENT_ENVIRONMENT_DESIGN.md): its own commands and its own run folder, not the env file of the checkout.
    if dev and args[:1] == ["devnet"]:
        import importlib

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        return importlib.import_module("devnet").main(layout.root, args[1:])

    # The contributor toolbox container (docs/design/CONTRIBUTOR_DEVELOPMENT_ENVIRONMENT_DESIGN.md DE1): runs checks without reading .env or .env.dev.
    if dev and args[:1] == ["toolbox"]:
        import importlib

        if __package__ == "ops":
            return importlib.import_module("ops.toolbox").main(layout.root, args[1:])
        ops_dir = str(Path(__file__).resolve().parent)
        if ops_dir not in sys.path:
            sys.path.insert(0, ops_dir)
        return importlib.import_module("toolbox").main(layout.root, args[1:])

    try:
        if args and args[0] in PASSTHROUGH_COMMANDS:
            if args[0] != "app" and args[1:] in (["--help"], ["-h"]):
                build_parser().parse_args([args[0], "--help"])
                return 0
            runtime = load_runtime(layout, legacy_dev=dev)
            if args[0] in LOCKED_PASSTHROUGH_COMMANDS:
                with ServerLock(runtime):
                    return dispatch_passthrough(runtime, args[0], args[1:])
            return dispatch_passthrough(runtime, args[0], args[1:])

        if args[:1] == ["remote"] and len(args) >= 2:
            _validate_remote_environment(layout, legacy_dev=dev)
            action = args[1]
            if action not in {"install", "update"}:
                build_parser().error("remote action must be install or update")
            if len(args) != 2:
                raise ManuscriptError("remote install/update does not accept additional arguments.")
            return command_remote(layout, action)

        parsed = build_parser().parse_args(args)
        if parsed.command == "init":
            return command_init(
                layout,
                dev=dev,
                fqdn=parsed.fqdn,
                site_domain=parsed.site_domain,
                usercontent_fqdn=parsed.usercontent_fqdn,
                media_fqdn=parsed.media_fqdn,
                api_bind=parsed.api_bind,
                cloudflare_ips_only=parsed.cloudflare_ips_only,
                non_interactive=parsed.non_interactive,
            )
        if parsed.command == "version":
            return command_version(layout)

        runtime = load_runtime(layout, legacy_dev=dev)
        if parsed.command == "preflight":
            return command_preflight(runtime)
        if parsed.command == "install":
            return command_install(runtime)
        if parsed.command == "update":
            return command_update(runtime, no_fetch=parsed.no_fetch, wait_ingest=parsed.wait_ingest, wait_ingest_timeout=parsed.wait_ingest_timeout, force_restart=parsed.force_restart, yes=parsed.yes)
        if parsed.command == "backup":
            return command_backup(
                runtime,
                output_format=parsed.format,
                raw_components=parsed.component,
                replace=parsed.replace,
                with_logs=parsed.with_logs,
            )
        if parsed.command == "restore":
            return command_restore(
                runtime,
                raw_source=parsed.source,
                raw_components=parsed.component,
                confirmed=parsed.yes,
            )
        if parsed.command == "health":
            return command_health(runtime)
        if parsed.command == "clean":
            with ServerLock(runtime):
                return command_clean(
                    runtime,
                    dry_run=parsed.dry_run,
                    all_images=parsed.all_images,
                    legacy_only=parsed.legacy_only,
                )
        if parsed.command == "env":
            if parsed.env_action == "prune-retired":
                return command_env_prune_retired(
                    runtime,
                    dry_run=parsed.dry_run,
                    comment=parsed.comment,
                )
        raise ManuscriptError(f"Unknown command: {parsed.command}")
    except SystemExit as exc:
        if argv is None:
            raise
        return int(exc.code or 0)
    except ManuscriptError as exc:
        print(f"cb-manuscript: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

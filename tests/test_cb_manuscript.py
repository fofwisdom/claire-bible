"""cb-manuscript orchestration tests; no Docker, Git, or network is used."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from claire import cli as claire_cli
from ops import cb_manuscript as cb


@pytest.fixture(autouse=True)
def _clear_environment_selector(monkeypatch):
    monkeypatch.delenv("CLAIRE_ENVIRONMENT", raising=False)
    monkeypatch.delenv("CB_DATA_DIR", raising=False)
    monkeypatch.delenv("CB_PLUGINS_DIR", raising=False)
    monkeypatch.delenv("CB_LOG_DIR", raising=False)


def _write_layout(
    root: Path,
    *,
    dev: bool = True,
    token: str = "",
    owner_token: str = "owner-" + ("x" * 32),
    readonly_token: str = "",
) -> None:
    (root / ".env.example").write_text(
        "\n".join(
            (
                "CLAIRE_ENVIRONMENT=production",
                "CB_PROJECT_NAME=claire-bible",
                "CB_WAIT_TIMEOUT=45",
                "CB_API_BIND=127.0.0.1",
                "CB_API_PORT=8765",
                "CB_LOG_DIR=./var/log",
                "CLAIRE_FQDN=claire.example.com",
                # A new production server starts in network mode and needs the usercontent host.
                "CLAIRE_SITE_DOMAIN=example.com",
                "CLAIRE_USERCONTENT_FQDN=usercontent.example.com",
                "CLAIRE_CORS_ALLOWED_ORIGINS=",
                f"CLAIRE_READONLY_TOKEN={readonly_token}",
                f"CLAIRE_INJECT_TOKEN={owner_token}",
                "GEMINI_API_KEY=",
                f"TELEGRAM_BOT_TOKEN={token}",
                "",
            )
        ),
        encoding="utf-8",
    )
    (root / ".env.dev.example").write_text(
        "\n".join(
            (
                "CLAIRE_ENVIRONMENT=development",
                "CB_PROJECT_NAME=claire-bible-dev",
                "CB_WAIT_TIMEOUT=15",
                "CB_API_BIND=127.0.0.1",
                "CB_API_PORT=8766",
                "CB_LOG_DIR=./.dev/var/log",
                "CLAIRE_FQDN=127.0.0.1:8766",
                "CLAIRE_SITE_DOMAIN=",
                "CLAIRE_USERCONTENT_FQDN=",
                "CLAIRE_CORS_ALLOWED_ORIGINS=",
                f"CLAIRE_READONLY_TOKEN={readonly_token}",
                f"CLAIRE_INJECT_TOKEN={owner_token}",
                f"TELEGRAM_BOT_TOKEN={token}",
                "",
            )
        ),
        encoding="utf-8",
    )
    (root / ".env").write_text(
        (root / ".env.example").read_text(encoding="utf-8"), encoding="utf-8"
    )
    if dev:
        (root / ".env.dev").write_text(
            (root / ".env.dev.example").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    (root / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    if dev:
        (root / "docker-compose.dev.yml").write_text(
            "services: {}\n", encoding="utf-8"
        )
    (root / "deploy.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    (root / "deploy.sh").chmod(0o755)


def _completed(
    argv: list[str] | tuple[str, ...],
    returncode: int = 0,
    *,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


def _fake_success(argv, **_kwargs):
    return _completed(argv)


def _commands(mock_run) -> list[list[str]]:
    return [call.args[0] for call in mock_run.call_args_list]


def test_app_policy_classifies_every_claire_command():
    parser = claire_cli.build_parser()
    command_action = next(
        action for action in parser._actions if action.dest == "cmd"
    )
    assert set(command_action.choices) == (
        cb.APP_ONE_OFF_COMMANDS | set(cb.APP_GUARDED_COMMANDS)
    )


def test_init_is_atomic_idempotent_and_does_not_replace_user_secrets(tmp_path):
    _write_layout(tmp_path, owner_token="")
    (tmp_path / ".env").unlink()
    (tmp_path / ".env.dev").unlink()

    assert cb.main(["init"], root=tmp_path) == 0

    prod = (tmp_path / ".env").read_text(encoding="utf-8")
    dev = (tmp_path / ".env.dev").read_text(encoding="utf-8")
    assert "CLAIRE_ENVIRONMENT=production" in prod
    assert "CLAIRE_ENVIRONMENT=development" in dev
    assert "GEMINI_API_KEY=" in prod
    assert "TELEGRAM_BOT_TOKEN=" in prod
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / ".env.dev").stat().st_mode) == 0o600
    assert (tmp_path / "data").is_dir()

    prod = prod.replace("GEMINI_API_KEY=", "GEMINI_API_KEY=user-gemini-key")
    (tmp_path / ".env").write_text(prod, encoding="utf-8")
    assert cb.main(["init"], root=tmp_path) == 0
    assert "GEMINI_API_KEY=user-gemini-key" in (tmp_path / ".env").read_text(encoding="utf-8")


def test_init_migrates_missing_environment_selectors_without_replacing_secrets(
    tmp_path,
):
    _write_layout(tmp_path, owner_token="")
    prod_path = tmp_path / ".env"
    dev_path = tmp_path / ".env.dev"
    prod = prod_path.read_text(encoding="utf-8").replace(
        "CLAIRE_ENVIRONMENT=production\n",
        "",
    )
    prod = prod.replace(
        "CLAIRE_INJECT_TOKEN=",
        "CLAIRE_INJECT_TOKEN=existing-prod-" + ("p" * 32),
    )
    dev = dev_path.read_text(encoding="utf-8").replace(
        "CLAIRE_ENVIRONMENT=development\n",
        "",
    )
    dev = dev.replace(
        "CLAIRE_INJECT_TOKEN=\n",
        "CLAIRE_INJECT_TOKEN=existing-dev-" + ("d" * 32) + "\n",
    )
    prod_path.write_text(prod, encoding="utf-8")
    dev_path.write_text(dev, encoding="utf-8")

    with patch.object(cb.secrets, "token_urlsafe") as generate:
        assert cb.main(["init"], root=tmp_path) == 0

    generate.assert_not_called()
    migrated_prod = prod_path.read_text(encoding="utf-8")
    migrated_dev = dev_path.read_text(encoding="utf-8")
    assert migrated_prod.count("CLAIRE_ENVIRONMENT=production") == 1
    assert migrated_dev.count("CLAIRE_ENVIRONMENT=development") == 1
    assert "CLAIRE_INJECT_TOKEN=existing-prod-" + ("p" * 32) in migrated_prod
    assert "CLAIRE_INJECT_TOKEN=existing-dev-" + ("d" * 32) in migrated_dev


def test_init_fills_missing_env_setting_and_preserves_explicit_value(
    tmp_path,
):
    _write_layout(tmp_path)
    prod_path = tmp_path / ".env"
    dev_path = tmp_path / ".env.dev"
    prod_path.write_text(
        prod_path.read_text(encoding="utf-8").replace(
            "CB_WAIT_TIMEOUT=45\n",
            "",
        ),
        encoding="utf-8",
    )
    dev_path.write_text(
        dev_path.read_text(encoding="utf-8").replace(
            "CB_WAIT_TIMEOUT=15",
            "CB_WAIT_TIMEOUT=30",
        ),
        encoding="utf-8",
    )

    assert cb.main(["init"], root=tmp_path) == 0
    assert cb.main(["init"], root=tmp_path) == 0

    prod = prod_path.read_text(encoding="utf-8")
    dev = dev_path.read_text(encoding="utf-8")
    assert prod.count("CB_WAIT_TIMEOUT=45") == 1
    assert "CB_WAIT_TIMEOUT=30" in dev
    assert dev.count("CB_WAIT_TIMEOUT=") == 1


def test_init_preserves_blank_readonly_token_by_default_and_allows_explicit_token(
    tmp_path,
):
    _write_layout(tmp_path)
    assert cb.main(["init"], root=tmp_path) == 0

    prod_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "CLAIRE_READONLY_TOKEN=" in prod_text
    assert "CLAIRE_READONLY_TOKEN=\n" in prod_text

    explicit_readonly = "readonly-" + ("r" * 32)
    (tmp_path / ".env").write_text(
        prod_text.replace(
            "CLAIRE_READONLY_TOKEN=",
            f"CLAIRE_READONLY_TOKEN={explicit_readonly}",
        ),
        encoding="utf-8",
    )
    assert cb.main(["init"], root=tmp_path) == 0
    assert f"CLAIRE_READONLY_TOKEN={explicit_readonly}" in (
        tmp_path / ".env"
    ).read_text(encoding="utf-8")


def test_init_does_not_write_tz_and_keeps_an_old_tz_line(tmp_path, monkeypatch):
    # The project has no time zone setting (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.1). An old line of the operator stays (principle E2); Compose gives TZ=UTC.
    monkeypatch.setenv("TZ", "Asia/Seoul")
    _write_layout(tmp_path)
    dev_text = (tmp_path / ".env.dev").read_text(encoding="utf-8")
    (tmp_path / ".env.dev").write_text(f"{dev_text}TZ=Asia/Seoul\n", encoding="utf-8")

    assert cb.main(["init"], root=tmp_path) == 0

    assert "TZ=" not in (tmp_path / ".env").read_text(encoding="utf-8")
    assert (tmp_path / ".env.dev").read_text(encoding="utf-8").count("TZ=Asia/Seoul") == 1


def test_compose_environment_gives_the_log_directory_and_no_time_zone(tmp_path, monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    _write_layout(tmp_path, dev=False)
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    (tmp_path / ".env").write_text(f"{env_text}TZ=Asia/Seoul\n", encoding="utf-8")
    runtime = cb.load_runtime(cb.Layout(tmp_path))

    env = runtime.compose_environment()

    assert "TZ" not in env
    assert env["CB_LOG_DIR"] == str((tmp_path / "var" / "log").resolve())


def test_utc_text_and_file_stamp_are_the_forms_of_claire_timefmt():
    # ops/cb_manuscript.py cannot import claire: its two functions must give the same text as claire.core.timefmt.
    from claire.core import timefmt

    for ts in (0.0, 1764507873.2159, 1798761599.9999):
        assert cb._utc_text(ts) == timefmt.utc_text(ts)
        assert cb._utc_file_stamp(ts) == timefmt.utc_file_stamp(ts)
    assert cb._utc_text(1764507873.2159) == "2025-11-30T13:04:33.215Z"


def test_log_directory_is_required_and_must_not_overlap_the_data_directory(tmp_path):
    _write_layout(tmp_path, dev=False)
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    (tmp_path / ".env").write_text(env_text.replace("CB_LOG_DIR=./var/log\n", ""), encoding="utf-8")
    with pytest.raises(cb.ManuscriptError, match="CB_LOG_DIR is required"):
        cb.resolve_storage(cb.load_runtime(cb.Layout(tmp_path)))

    (tmp_path / ".env").write_text(env_text.replace("CB_LOG_DIR=./var/log", "CB_LOG_DIR=./data/logs"), encoding="utf-8")
    with pytest.raises(cb.ManuscriptError, match="CB_LOG_DIR and CB_DATA_DIR"):
        cb.resolve_storage(cb.load_runtime(cb.Layout(tmp_path)))


def test_update_moves_the_old_log_files_and_two_runs_give_the_same_result(tmp_path, monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    _write_layout(tmp_path, dev=False)
    # An env file of an earlier version: no CB_LOG_DIR; the template has it.
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    (tmp_path / ".env").write_text(env_text.replace("CB_LOG_DIR=./var/log\n", ""), encoding="utf-8")
    old_logs = tmp_path / "data" / "logs"
    old_logs.mkdir(parents=True)
    (old_logs / "api.log").write_text("old api line\n", encoding="utf-8")
    (old_logs / "refresh-loop.log").write_text("old loop line\n", encoding="utf-8")
    (old_logs / "telegram.log").write_text("old telegram line\n", encoding="utf-8")
    new_claire = tmp_path / "var" / "log" / "claire"
    new_claire.mkdir(parents=True)
    # The target has this name already: the old file stays, and data/logs stays with it.
    (new_claire / "telegram.log").write_text("new telegram line\n", encoding="utf-8")

    def fake(argv, **_kwargs):
        if argv[:2] == ["docker", "compose"] and argv[-2:] == ["ps", "-q"]:
            return _completed(argv, stdout="project-container\n")
        if argv[:3] == ["docker", "ps", "-q"]:
            return _completed(argv, stdout="")
        return _completed(argv)

    def state() -> dict[str, object]:
        return {
            "env": (tmp_path / ".env").read_text(encoding="utf-8"),
            "old": sorted(path.name for path in old_logs.iterdir()) if old_logs.exists() else None,
            "new": {path.relative_to(tmp_path / "var" / "log").as_posix(): path.read_text(encoding="utf-8") if path.is_file() else "<dir>" for path in sorted((tmp_path / "var" / "log").rglob("*"))},
        }

    with patch.object(cb.subprocess, "run", side_effect=fake):
        assert cb.main(["update", "--no-fetch"], root=tmp_path) == 0
    first = state()
    with patch.object(cb.subprocess, "run", side_effect=fake):
        assert cb.main(["update", "--no-fetch"], root=tmp_path) == 0

    assert state() == first
    env_text = str(first["env"])
    assert env_text.count("CB_LOG_DIR=./var/log") == 1
    assert "TZ=" not in env_text
    assert first["old"] == ["telegram.log"]
    assert first["new"] == {
        "claire": "<dir>",
        "claire/api.log": "old api line\n",
        "claire/refresh-loop.log": "old loop line\n",
        "claire/telegram.log": "new telegram line\n",
        "edge": "<dir>",
        "fedify": "<dir>",
        "media": "<dir>",
    }
    for name in ("edge", "fedify", "media"):
        assert stat.S_IMODE((tmp_path / "var" / "log" / name).stat().st_mode) == 0o750

    # When the target has none of the names, data/logs is empty after the move and goes away.
    (new_claire / "telegram.log").unlink()
    with patch.object(cb.subprocess, "run", side_effect=fake):
        assert cb.main(["update", "--no-fetch"], root=tmp_path) == 0
    assert not old_logs.exists()
    assert (new_claire / "telegram.log").read_text(encoding="utf-8") == "old telegram line\n"


def test_compose_environment_canonicalizes_effective_storage_mounts(
    tmp_path, monkeypatch
):
    _write_layout(tmp_path, dev=False)
    process_data = tmp_path / "process-data"
    process_plugins = tmp_path / "process-plugins"
    monkeypatch.setenv("CB_DATA_DIR", str(process_data))
    monkeypatch.setenv("CB_PLUGINS_DIR", str(process_plugins))

    runtime = cb.load_runtime(cb.Layout(tmp_path))
    env = runtime.compose_environment()

    assert env["CB_DATA_DIR"] == str(process_data.resolve())
    assert env["CB_PLUGINS_DIR"] == str(process_plugins.resolve())
    storage = cb.resolve_storage(runtime)
    assert Path(env["CB_DATA_DIR"]) == storage.data
    assert Path(env["CB_PLUGINS_DIR"]) == storage.plugins


def test_dockerfile_keeps_dynamic_identity_after_dependency_layers():
    dockerfile = (
        Path(__file__).resolve().parents[1] / "Dockerfile"
    ).read_text(encoding="utf-8")

    dependency_layer = dockerfile.index("uv sync --locked")
    source_layer = dockerfile.index("COPY src/")
    identity_layer = dockerfile.index('ARG CLAIRE_BUILD_COMMIT="unknown"')

    assert dependency_layer < source_layer < identity_layer
    assert "--no-install-project" in dockerfile
    assert dockerfile.count("ARG CLAIRE_BUILD_COMMIT") == 1
    assert "CLAIRE_APP_ROOT=/app" in dockerfile

    compose = (
        Path(__file__).resolve().parents[1] / "docker-compose.yml"
    ).read_text(encoding="utf-8")
    assert 'CLAIRE_APP_ROOT: "/app"' in compose


def test_dotenv_is_parsed_as_data_not_executed(tmp_path):
    _write_layout(tmp_path, dev=False)
    marker = tmp_path / "executed"
    with (tmp_path / ".env").open("a", encoding="utf-8") as stream:
        stream.write(f"UNRELATED=$(touch {marker})\n")

    runtime = cb.load_runtime(cb.Layout(tmp_path))

    assert runtime.values["UNRELATED"] == f"$(touch {marker})"
    assert not marker.exists()


def test_dev_prefix_uses_overlay_stable_project_and_compose_environment(
    tmp_path, monkeypatch
):
    _write_layout(tmp_path, token="telegram-secret")
    monkeypatch.delenv("CB_PROJECT_NAME", raising=False)
    monkeypatch.delenv("CB_WAIT_TIMEOUT", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["dev", "status"], root=tmp_path) == 0

    call = run.call_args
    argv = call.args[0]
    assert argv[:2] == ["docker", "compose"]
    assert argv[argv.index("-p") + 1] == "claire-bible-dev"
    assert str(tmp_path / "docker-compose.dev.yml") in argv
    assert argv[argv.index("--profile") + 1] == "bot"
    assert argv[-1] == "ps"
    env = call.kwargs["env"]
    assert env["CLAIRE_ENVIRONMENT"] == "development"
    assert env["CB_ENV_FILE"] == str((tmp_path / ".env").resolve())
    assert env["CB_DEV_ENV_FILE"] == str((tmp_path / ".env.dev").resolve())
    assert env["CB_DATA_DIR"] == str((tmp_path / ".dev/data").resolve())
    assert env["CB_PLUGINS_DIR"] == str((tmp_path / ".dev/var/plugins").resolve())


def test_process_environment_selects_development_without_legacy_prefix(
    tmp_path, monkeypatch
):
    _write_layout(tmp_path)
    monkeypatch.setenv("CLAIRE_ENVIRONMENT", "development")

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["status"], root=tmp_path) == 0

    argv = run.call_args.args[0]
    assert str(tmp_path / "docker-compose.dev.yml") in argv
    assert argv[argv.index("-p") + 1] == "claire-bible-dev"
    assert run.call_args.kwargs["env"]["CLAIRE_ENVIRONMENT"] == "development"


def test_process_web_values_do_not_override_container_env_files(
    tmp_path, monkeypatch
):
    _write_layout(tmp_path, dev=False)
    monkeypatch.setenv("CLAIRE_FQDN", "wrong.example.com")
    monkeypatch.setenv("CLAIRE_CORS_ALLOWED_ORIGINS", "https://bad_host")

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["status"], root=tmp_path) == 0

    env = run.call_args.kwargs["env"]
    assert "CLAIRE_FQDN" not in env
    assert "CLAIRE_CORS_ALLOWED_ORIGINS" not in env


def test_environment_is_required_without_process_or_legacy_alias(
    tmp_path, monkeypatch
):
    _write_layout(tmp_path, dev=False)
    monkeypatch.delenv("CLAIRE_ENVIRONMENT", raising=False)
    env_path = tmp_path / ".env"
    env_path.write_text(
        env_path.read_text(encoding="utf-8").replace(
            "CLAIRE_ENVIRONMENT=production\n", ""
        ),
        encoding="utf-8",
    )

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["status"], root=tmp_path) == 2

    run.assert_not_called()


@pytest.mark.parametrize("value", ("prod", "Development", " production "))
def test_environment_requires_exact_supported_value(
    tmp_path, monkeypatch, value
):
    _write_layout(tmp_path, dev=False)
    monkeypatch.setenv("CLAIRE_ENVIRONMENT", value)

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["status"], root=tmp_path) == 2

    run.assert_not_called()


def test_legacy_dev_alias_rejects_process_production(tmp_path, monkeypatch):
    _write_layout(tmp_path)
    monkeypatch.setenv("CLAIRE_ENVIRONMENT", "production")

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["dev", "status"], root=tmp_path) == 2

    run.assert_not_called()


def test_development_overlay_must_declare_development(tmp_path, monkeypatch):
    _write_layout(tmp_path)
    monkeypatch.delenv("CLAIRE_ENVIRONMENT", raising=False)
    dev_path = tmp_path / ".env.dev"
    dev_path.write_text(
        dev_path.read_text(encoding="utf-8").replace(
            "CLAIRE_ENVIRONMENT=development",
            "CLAIRE_ENVIRONMENT=production",
        ),
        encoding="utf-8",
    )

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["dev", "status"], root=tmp_path) == 2

    run.assert_not_called()


@pytest.mark.parametrize(
    "bind",
    ("0.0.0.0", "224.0.0.1", "claire.internal", "::1"),
)
def test_api_bind_requires_concrete_ipv4(tmp_path, monkeypatch, bind):
    _write_layout(tmp_path, dev=False)
    monkeypatch.delenv("CLAIRE_ENVIRONMENT", raising=False)
    env_path = tmp_path / ".env"
    env_path.write_text(
        env_path.read_text(encoding="utf-8").replace(
            "CB_API_BIND=127.0.0.1",
            f"CB_API_BIND={bind}",
        ),
        encoding="utf-8",
    )

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["status"], root=tmp_path) == 2

    run.assert_not_called()


@pytest.mark.parametrize(
    "fqdn",
    (
        "user@claire.example.com",
        "127.0.0.1",
        "claire.example.com/subpath",
        "*.example.com",
        "claire.example.com?next=/graph",
    ),
)
def test_production_fqdn_requires_bare_dns_hostname(
    tmp_path, monkeypatch, fqdn
):
    _write_layout(tmp_path, dev=False)
    monkeypatch.delenv("CLAIRE_ENVIRONMENT", raising=False)
    env_path = tmp_path / ".env"
    env_path.write_text(
        env_path.read_text(encoding="utf-8").replace(
            "CLAIRE_FQDN=claire.example.com",
            f"CLAIRE_FQDN={fqdn}",
        ),
        encoding="utf-8",
    )

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["status"], root=tmp_path) == 2

    run.assert_not_called()


def test_fqdn_rejects_quoted_outer_whitespace(tmp_path, monkeypatch):
    _write_layout(tmp_path, dev=False)
    monkeypatch.delenv("CLAIRE_ENVIRONMENT", raising=False)
    env_path = tmp_path / ".env"
    env_path.write_text(
        env_path.read_text(encoding="utf-8").replace(
            "CLAIRE_FQDN=claire.example.com",
            'CLAIRE_FQDN=" claire.example.com"',
        ),
        encoding="utf-8",
    )

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["status"], root=tmp_path) == 2

    run.assert_not_called()


def test_development_fqdn_must_match_published_authority(
    tmp_path, monkeypatch
):
    _write_layout(tmp_path)
    monkeypatch.delenv("CLAIRE_ENVIRONMENT", raising=False)
    dev_path = tmp_path / ".env.dev"
    dev_path.write_text(
        dev_path.read_text(encoding="utf-8").replace(
            "CLAIRE_FQDN=127.0.0.1:8766",
            "CLAIRE_FQDN=127.0.0.1:9999",
        ),
        encoding="utf-8",
    )

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["dev", "status"], root=tmp_path) == 2

    run.assert_not_called()


@pytest.mark.parametrize(
    "origins",
    (
        "*",
        "https://*.example.com",
        "https://ui.example.com/path",
        "http://ui.example.com",
        "https://bad_host",
        "https://ui.example.com,https://ui.example.com",
    ),
)
def test_production_cors_origins_are_exact_https_origins(
    tmp_path, monkeypatch, origins
):
    _write_layout(tmp_path, dev=False)
    monkeypatch.delenv("CLAIRE_ENVIRONMENT", raising=False)
    env_path = tmp_path / ".env"
    env_path.write_text(
        env_path.read_text(encoding="utf-8").replace(
            "CLAIRE_CORS_ALLOWED_ORIGINS=",
            f"CLAIRE_CORS_ALLOWED_ORIGINS={origins}",
        ),
        encoding="utf-8",
    )

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["status"], root=tmp_path) == 2

    run.assert_not_called()


def test_empty_telegram_token_does_not_enable_bot_profile(tmp_path, monkeypatch):
    _write_layout(tmp_path, token="")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["status"], root=tmp_path) == 0

    assert "--profile" not in run.call_args.args[0]


def test_the_sidecar_needs_no_compose_profile(tmp_path, monkeypatch):
    """Federation has no switch (FEDERATION_GO_LIVE_DESIGN.md decision GD4): the service fedify starts with the other services."""
    _write_layout(tmp_path, dev=False, token="telegram-secret")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["status"], root=tmp_path) == 0

    argv = run.call_args.args[0]
    assert [argv[i + 1] for i, part in enumerate(argv) if part == "--profile"] == ["bot"]
    assert argv[-1] == "ps"


@pytest.mark.parametrize("value", ["0", "1", "yes"])
def test_a_value_of_the_old_switch_in_the_env_file_is_not_read(tmp_path, monkeypatch, value):
    _write_layout(tmp_path, dev=False)
    with (tmp_path / ".env").open("a", encoding="utf-8") as stream:
        stream.write(f"CB_FEDERATION={value}\n")
    monkeypatch.delenv("CB_FEDERATION", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["up"], root=tmp_path) == 0

    assert "--profile" not in run.call_args.args[0]
    assert (tmp_path / "data" / "fedify").is_dir() and (tmp_path / "data" / "run").is_dir()


def test_down_uses_all_profiles(tmp_path, monkeypatch):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["down"], root=tmp_path) == 0

    argv = run.call_args.args[0]
    assert [argv[i + 1] for i, part in enumerate(argv) if part == "--profile"] == ["*"]


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        (("CB_FEDIFY_PORT=8766",), "CB_FEDIFY_PORT .* must be different from CB_API_PORT"),
        (("CB_FEDIFY_PORT=70000",), "CB_FEDIFY_PORT must be in range"),
        (("CB_FEDIFY_PORT=abc",), "CB_FEDIFY_PORT must be an integer"),
    ],
)
def test_sidecar_port_is_validated_before_a_subprocess(tmp_path, monkeypatch, lines, message):
    _write_layout(tmp_path, dev=True)
    with (tmp_path / ".env.dev").open("a", encoding="utf-8") as stream:
        stream.write("\n".join((*lines, "")))
    monkeypatch.delenv("CB_FEDIFY_PORT", raising=False)

    with pytest.raises(cb.ManuscriptError, match=message):
        cb.load_runtime(cb.Layout(tmp_path), legacy_dev=True)


def test_production_ignores_legacy_fedify_port_and_edge_switch_in_env(tmp_path, monkeypatch):
    _write_layout(tmp_path, dev=False)
    with (tmp_path / ".env").open("a", encoding="utf-8") as stream:
        stream.write("CB_FEDIFY_PORT=8765\nCB_EDGE=0\n")
    monkeypatch.delenv("CB_FEDIFY_PORT", raising=False)
    monkeypatch.delenv("CB_EDGE", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)

    runtime = cb.load_runtime(cb.Layout(tmp_path))
    assert runtime.edge_enabled is True
    assert runtime.edge_app_host == "claire.example.com"
    assert runtime.edge_handle_host == "example.com"
    assert runtime.compose_files == (runtime.layout.compose,)
    assert runtime.compose_environment()["CB_EDGE_APP_HOST"] == "claire.example.com"
    assert runtime.compose_environment()["CB_EDGE_HANDLE_HOST"] == "example.com"

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["up"], root=tmp_path) == 0

    assert "--profile" not in run.call_args.args[0]


def test_development_disables_edge_and_uses_dev_compose(tmp_path, monkeypatch):
    _write_layout(tmp_path, dev=True)
    monkeypatch.setenv("CB_EDGE_APP_HOST", "stale.example.com")

    runtime = cb.load_runtime(cb.Layout(tmp_path), legacy_dev=True)
    assert runtime.edge_enabled is False
    assert runtime.edge_app_host == ""
    assert runtime.compose_files == (runtime.layout.compose, runtime.layout.dev_compose)
    assert "CB_EDGE_APP_HOST" not in runtime.compose_environment()
    assert "CB_EDGE_HANDLE_HOST" not in runtime.compose_environment()


def test_up_makes_the_mount_directories_of_the_sidecar_before_compose(tmp_path, monkeypatch):
    _write_layout(tmp_path, dev=False)
    seen: dict[str, bool] = {}

    def fake(argv, **_kwargs):
        seen["fedify"] = (tmp_path / "data" / "fedify").is_dir()
        seen["run"] = (tmp_path / "data" / "run").is_dir()
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake):
        assert cb.main(["up"], root=tmp_path) == 0

    assert seen == {"fedify": True, "run": True}
    assert stat.S_IMODE((tmp_path / "data" / "fedify").stat().st_mode) & 0o077 == 0
    # The service key file is made by `claire migrate`, not by cb-manuscript.
    assert not (tmp_path / "data" / "auth" / "fedify_service.key").exists()


def test_install_makes_the_directories_of_the_sidecar_before_migration_and_needs_no_profile(tmp_path, monkeypatch):
    _write_layout(tmp_path, dev=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    directories_at_migration: list[bool] = []

    def fake(argv, **_kwargs):
        if argv[-2:] == ["claire", "migrate"]:
            directories_at_migration.append((tmp_path / "data" / "fedify").is_dir() and (tmp_path / "data" / "run").is_dir())
        return _completed(argv)

    with (
        patch.object(cb, "_source_revision", return_value="a" * 40),
        patch.object(cb.subprocess, "run", side_effect=fake) as run,
    ):
        assert cb.main(["install"], root=tmp_path) == 0

    assert directories_at_migration == [True]
    commands = _commands(run)
    build = next(cmd for cmd in commands if cmd[-1:] == ["build"])
    up = next(cmd for cmd in commands if cmd[:2] == ["docker", "compose"] and "up" in cmd[-7:])
    for command in (build, up):
        assert "--profile" not in command


def test_passthrough_preserves_arguments_tty_and_exit_code(tmp_path):
    _write_layout(tmp_path, dev=False)

    def fail(argv, **kwargs):
        assert "stdout" not in kwargs
        assert "stderr" not in kwargs
        return _completed(argv, 37)

    with patch.object(cb.subprocess, "run", side_effect=fail) as run:
        rc = cb.main(["logs", "-f", "--tail", "25", "api"], root=tmp_path)

    assert rc == 37
    # `logs` adds --timestamps: the Docker record time (UTC, `Z`) is on each line.
    assert run.call_args.args[0][-6:] == ["logs", "--timestamps", "-f", "--tail", "25", "api"]


@pytest.mark.parametrize(
    ("args", "expected"),
    (
        ((), ("logs", "--timestamps")),
        (("api",), ("logs", "--timestamps", "api")),
        (("-t", "api"), ("logs", "-t", "api")),
        (("--timestamps", "-f"), ("logs", "--timestamps", "-f")),
    ),
)
def test_logs_adds_timestamps_when_the_arguments_do_not_have_it(tmp_path, args, expected):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["logs", *args], root=tmp_path) == 0

    argv = run.call_args.args[0]
    assert tuple(argv[argv.index("logs"):]) == expected


def test_shell_and_app_keep_interactive_stdio(tmp_path):
    _write_layout(tmp_path, dev=False)
    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["shell"], root=tmp_path) == 0
        assert cb.main(
            ["app", "search", "topic", "--no-summary"],
            root=tmp_path,
        ) == 0

    shell_call, app_call = run.call_args_list
    assert shell_call.args[0][-3:] == ["exec", "api", "bash"]
    assert app_call.args[0][-10:] == [
        "run",
        "--rm",
        "--no-deps",
        "-e",
        "CLAIRE_EXECUTION_SURFACE=cb-manuscript-app",
        "api",
        "claire",
        "search",
        "topic",
        "--no-summary",
    ]
    for call in (shell_call, app_call):
        assert "stdout" not in call.kwargs
        assert "stdin" not in call.kwargs
    assert (tmp_path / ".cb-manuscript" / "claire-bible.lock").is_file()


@pytest.mark.parametrize(
    "app_args",
    (
        ("--help",),
        ("status", "--help"),
    ),
)
def test_app_help_is_forwarded_to_claire(tmp_path, app_args):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["app", *app_args], root=tmp_path) == 0

    assert run.call_args.args[0][-7 - len(app_args) :] == [
        "run",
        "--rm",
        "--no-deps",
        "-e",
        "CLAIRE_EXECUTION_SURFACE=cb-manuscript-app",
        "api",
        "claire",
        *app_args,
    ]


@pytest.mark.parametrize(
    "app_args",
    (
        ("migrate",),
        ("bot",),
        ("serve-api",),
        ("recover-loop",),
        ("refresh-loop",),
        ("expand-loop",),
        ("reextract",),
        ("recanonicalize", "--apply"),
        ("tbox-reconcile", "--apply"),
        ("idp-migrate-issuer", "--from-issuer", "https://old.example", "--to-entry", "main", "--apply"),
    ),
)
def test_app_rejects_managed_or_unsafe_commands_by_default(
    tmp_path, capsys, app_args
):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["app", *app_args], root=tmp_path) == 2

    run.assert_not_called()
    error = capsys.readouterr().err
    command_text = " ".join(app_args)
    assert f"./cb-manuscript app {command_text}" in error
    assert f"./cb-manuscript app --advanced {command_text}" in error
    if app_args[0] == "migrate":
        assert "./cb-manuscript update" in error
        assert "./cb-manuscript install" in error


def test_dev_app_sets_dev_execution_surface_and_prefixes_errors(tmp_path, capsys):
    _write_layout(tmp_path, dev=True)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["dev", "app", "status"], root=tmp_path) == 0

    assert run.call_args.args[0][-8:] == [
        "run",
        "--rm",
        "--no-deps",
        "-e",
        "CLAIRE_EXECUTION_SURFACE=cb-manuscript-dev-app",
        "api",
        "claire",
        "status",
    ]

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["dev", "app", "migrate"], root=tmp_path) == 2

    run.assert_not_called()
    error = capsys.readouterr().err
    assert "./cb-manuscript dev app migrate" in error
    assert "./cb-manuscript dev update" in error
    assert "./cb-manuscript dev app --advanced migrate" in error

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["dev", "app", "tbox-reconcile", "--apply"], root=tmp_path) == 2

    run.assert_not_called()
    error = capsys.readouterr().err
    assert "./cb-manuscript dev app --advanced tbox-reconcile --apply" in error


@pytest.mark.parametrize(
    "app_args",
    (
        ("migrate",),
        ("serve-api",),
        ("reextract", "--limit", "2"),
        ("recanonicalize", "--apply"),
        ("tbox-reconcile", "--apply"),
        ("idp-migrate-issuer", "--from-issuer", "https://old.example", "--to-entry", "main", "--apply"),
    ),
)
def test_app_advanced_override_runs_managed_or_unsafe_commands(
    tmp_path, capsys, app_args
):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["app", "--advanced", *app_args], root=tmp_path) == 0

    command = run.call_args.args[0]
    assert "--advanced" not in command
    assert command[-len(app_args) :] == list(app_args)
    assert "does not guarantee" in capsys.readouterr().err


def test_app_unknown_command_requires_advanced_override(tmp_path, capsys):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["app", "future-command"], root=tmp_path) == 2
    run.assert_not_called()
    assert "unclassified app command" in capsys.readouterr().err

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(
            ["app", "--advanced", "future-command"],
            root=tmp_path,
        ) == 0
    assert run.call_args.args[0][-2:] == ["claire", "future-command"]
    assert "does not guarantee" in capsys.readouterr().err


def test_app_advanced_always_warns_even_for_allowed_command(tmp_path, capsys):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success):
        assert cb.main(["app", "--advanced", "status"], root=tmp_path) == 0

    assert "does not guarantee" in capsys.readouterr().err


@pytest.mark.parametrize("argv", (("app",), ("app", "--advanced")))
def test_app_requires_a_claire_command(tmp_path, argv):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(list(argv), root=tmp_path) == 2

    run.assert_not_called()


def test_app_delimiters_are_supported(tmp_path, capsys):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["app", "--", "--help"], root=tmp_path) == 0
        assert cb.main(
            ["app", "--advanced", "--", "migrate"],
            root=tmp_path,
        ) == 0

    help_call, migrate_call = run.call_args_list
    assert help_call.args[0][-2:] == ["claire", "--help"]
    assert migrate_call.args[0][-2:] == ["claire", "migrate"]
    assert "does not guarantee" in capsys.readouterr().err


def test_app_returns_child_exit_code(tmp_path):
    _write_layout(tmp_path, dev=False)

    def fail(argv, **_kwargs):
        return _completed(argv, returncode=29)

    with patch.object(cb.subprocess, "run", side_effect=fail):
        assert cb.main(["app", "status"], root=tmp_path) == 29


def test_app_rejects_lock_contention_before_subprocess(tmp_path):
    _write_layout(tmp_path, dev=False)
    runtime = cb.load_runtime(cb.Layout(tmp_path))

    with cb.ServerLock(runtime), patch.object(cb.subprocess, "run") as run:
        assert cb.main(["app", "status"], root=tmp_path) == 73

    run.assert_not_called()


def test_app_allows_doc_merge_without_advanced_override(tmp_path):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(
            ["app", "doc-merge", "sweep", "--dry-run", "--json"],
            root=tmp_path,
        ) == 0

    assert run.call_args.args[0][-5:] == [
        "doc-merge",
        "sweep",
        "--dry-run",
        "--json",
    ] or run.call_args.args[0][-4:] == [
        "doc-merge",
        "sweep",
        "--dry-run",
        "--json",
    ]


def test_app_allows_recanonicalize_dry_run_without_advanced_override(tmp_path):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(
            ["app", "recanonicalize", "--dry-run"],
            root=tmp_path,
        ) == 0

    assert run.call_args.args[0][-2:] == ["recanonicalize", "--dry-run"]


def test_app_allows_tbox_reconcile_dry_run_without_advanced_override(tmp_path):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["app", "tbox-reconcile", "--kb", "personal", "--json"], root=tmp_path) == 0

    assert run.call_args.args[0][-4:] == ["tbox-reconcile", "--kb", "personal", "--json"]


def test_app_allows_idp_migrate_issuer_read_only_modes_without_advanced_override(tmp_path):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["app", "idp-migrate-issuer", "--list-orphans", "--json"], root=tmp_path) == 0
    assert run.call_args.args[0][-3:] == ["idp-migrate-issuer", "--list-orphans", "--json"]

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(
            ["app", "idp-migrate-issuer", "--from-issuer", "https://old.example", "--to-entry", "main", "--dry-run"],
            root=tmp_path,
        ) == 0
    assert run.call_args.args[0][-6:] == [
        "idp-migrate-issuer",
        "--from-issuer",
        "https://old.example",
        "--to-entry",
        "main",
        "--dry-run",
    ]


def test_install_orders_build_legacy_stop_migrate_up_and_health(tmp_path):
    _write_layout(tmp_path, dev=False)

    def fake(argv, **_kwargs):
        if argv[:3] == ["docker", "ps", "-q"]:
            name_filter = argv[-1]
            found = "legacy-id\n" if name_filter == "name=^/claire_api$" else ""
            return _completed(argv, stdout=found)
        return _completed(argv)

    revision = "a" * 40
    with (
        patch.object(cb, "_source_revision", return_value=revision),
        patch.object(cb.subprocess, "run", side_effect=fake) as run,
    ):
        assert cb.main(["install"], root=tmp_path) == 0

    commands = _commands(run)
    build_index = next(i for i, cmd in enumerate(commands) if cmd[-1:] == ["build"])
    legacy_index = commands.index(["docker", "stop", "claire_api"])
    migrate_index = next(
        i for i, cmd in enumerate(commands) if cmd[-6:] == [
            "run",
            "--rm",
            "--no-deps",
            "api",
            "claire",
            "migrate",
        ]
    )
    up_index = next(i for i, cmd in enumerate(commands) if "up" in cmd[-7:])
    health_index = next(i for i, cmd in enumerate(commands) if cmd[-5:] == [
        "exec",
        "-T",
        "api",
        "claire",
        "liveness",
    ])
    assert build_index < legacy_index < migrate_index < up_index < health_index
    assert (
        run.call_args_list[build_index].kwargs["env"]["CLAIRE_BUILD_COMMIT"]
        == revision
    )
    up = commands[up_index]
    assert up[up.index("--wait-timeout") + 1] == "45"


def test_install_rerun_stops_current_project_before_migration(tmp_path):
    _write_layout(tmp_path, dev=False)

    def fake(argv, **_kwargs):
        if argv[:2] == ["docker", "compose"] and argv[-2:] == ["ps", "-q"]:
            return _completed(argv, stdout="existing-api\n")
        if argv[:3] == ["docker", "ps", "-q"]:
            return _completed(argv, stdout="")
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake) as run:
        assert cb.main(["install"], root=tmp_path) == 0

    commands = _commands(run)
    stop_index = next(i for i, cmd in enumerate(commands) if cmd[-1:] == ["stop"])
    migrate_index = next(i for i, cmd in enumerate(commands) if cmd[-2:] == [
        "claire",
        "migrate",
    ])
    assert stop_index < migrate_index
    project_stop = commands[stop_index]
    assert project_stop[project_stop.index("--profile") + 1] == "*"


def test_migration_failure_resumes_only_previously_running_containers(tmp_path):
    _write_layout(tmp_path, dev=False)

    def fake(argv, **_kwargs):
        if argv[:2] == ["docker", "compose"] and argv[-2:] == ["ps", "-q"]:
            return _completed(argv, stdout="existing-api\n")
        if argv[:3] == ["docker", "ps", "-q"]:
            stdout = "legacy-id\n" if argv[-1] == "name=^/claire_api$" else ""
            return _completed(argv, stdout=stdout)
        if argv[-2:] == ["claire", "migrate"]:
            return _completed(argv, returncode=17)
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake) as run:
        assert cb.main(["install"], root=tmp_path) == 17

    commands = _commands(run)
    assert ["docker", "start", "existing-api"] in commands
    assert ["docker", "start", "claire_api"] in commands
    assert not any("up" in command for command in commands)
    assert not (tmp_path / ".cb-manuscript" / "production.json").exists()


def test_project_stop_failure_restarts_exact_previous_containers(tmp_path):
    _write_layout(tmp_path, dev=False)

    def fake(argv, **_kwargs):
        if argv[:2] == ["docker", "compose"] and argv[-2:] == ["ps", "-q"]:
            return _completed(argv, stdout="project-api\nproject-worker\n")
        if argv[:2] == ["docker", "compose"] and argv[-1:] == ["stop"]:
            return _completed(argv, returncode=19)
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake) as run:
        assert cb.main(["install"], root=tmp_path) == 19

    commands = _commands(run)
    assert ["docker", "start", "project-api", "project-worker"] in commands
    assert not any(command[-2:] == ["claire", "migrate"] for command in commands)


def test_partial_legacy_stop_failure_resumes_legacy_and_project(tmp_path):
    _write_layout(tmp_path, dev=False)

    def fake(argv, **_kwargs):
        if argv[:2] == ["docker", "compose"] and argv[-2:] == ["ps", "-q"]:
            return _completed(argv, stdout="project-api\n")
        if argv[:3] == ["docker", "ps", "-q"]:
            if argv[-1] in {
                "name=^/claire_api$",
                "name=^/claire_refresh$",
            }:
                return _completed(argv, stdout="legacy-id\n")
            return _completed(argv, stdout="")
        if argv == ["docker", "stop", "claire_refresh"]:
            return _completed(argv, returncode=20)
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake) as run:
        assert cb.main(["install"], root=tmp_path) == 20

    commands = _commands(run)
    assert ["docker", "start", "claire_api"] in commands
    assert ["docker", "start", "project-api"] in commands
    assert not any(command[-2:] == ["claire", "migrate"] for command in commands)


def test_activation_failure_preserves_failed_state_without_starting_legacy(
    tmp_path,
):
    _write_layout(tmp_path, dev=False)

    def fake(argv, **_kwargs):
        if argv[:2] == ["docker", "compose"] and argv[-2:] == ["ps", "-q"]:
            return _completed(argv, stdout="existing-api\n")
        if argv[:3] == ["docker", "ps", "-q"]:
            stdout = "legacy-id\n" if argv[-1] == "name=^/claire_api$" else ""
            return _completed(argv, stdout=stdout)
        if "up" in argv:
            return _completed(argv, returncode=18)
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake) as run:
        assert cb.main(["install"], root=tmp_path) == 18

    commands = _commands(run)
    assert not any(command[:2] == ["docker", "start"] for command in commands)
    assert ["docker", "start", "claire_api"] not in commands
    assert not (tmp_path / ".cb-manuscript" / "production.json").exists()


def test_success_records_secret_free_deployment_state(tmp_path):
    _write_layout(tmp_path, dev=False, token="do-not-record")

    def fake(argv, **_kwargs):
        if argv[:3] == ["git", "rev-parse", "HEAD"]:
            return _completed(argv, stdout="a" * 40 + "\n")
        if argv[:3] == ["docker", "ps", "-q"]:
            return _completed(argv, stdout="")
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake):
        assert cb.main(["install"], root=tmp_path) == 0

    state_path = tmp_path / ".cb-manuscript" / "production.json"
    state_text = state_path.read_text(encoding="utf-8")
    assert stat.S_IMODE(state_path.stat().st_mode) == 0o600
    assert "do-not-record" not in state_text
    assert '"action": "install"' in state_text
    assert '"source_revision": "' + ("a" * 40) + '"' in state_text


def test_production_and_development_keep_separate_state(tmp_path):
    _write_layout(tmp_path)

    def fake(argv, **_kwargs):
        if argv[:3] == ["docker", "ps", "-q"]:
            return _completed(argv, stdout="")
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake):
        assert cb.main(["install"], root=tmp_path) == 0
        assert cb.main(["dev", "install"], root=tmp_path) == 0

    state_dir = tmp_path / ".cb-manuscript"
    prod = (state_dir / "production.json").read_text(encoding="utf-8")
    dev = (state_dir / "development.json").read_text(encoding="utf-8")
    assert '"profile": "production"' in prod
    assert '"project": "claire-bible"' in prod
    assert '"profile": "development"' in dev
    assert '"project": "claire-bible-dev"' in dev


def test_project_name_change_is_rejected_before_build(tmp_path):
    _write_layout(tmp_path, dev=False)

    def fake(argv, **_kwargs):
        if argv[:3] == ["docker", "ps", "-q"]:
            return _completed(argv, stdout="")
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake):
        assert cb.main(["install"], root=tmp_path) == 0

    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    (tmp_path / ".env").write_text(
        env_text.replace(
            "CB_PROJECT_NAME=claire-bible",
            "CB_PROJECT_NAME=renamed-project",
        ),
        encoding="utf-8",
    )
    with patch.object(cb.subprocess, "run", side_effect=fake) as run:
        assert cb.main(["install"], root=tmp_path) == 2

    commands = _commands(run)
    assert any(command[-2:] == ["config", "--quiet"] for command in commands)
    assert not any(command[-1:] == ["build"] for command in commands)


def test_update_build_failure_does_not_stop_existing_stack(tmp_path):
    _write_layout(tmp_path, dev=False)

    def fake(argv, **_kwargs):
        if argv[:2] == ["git", "status"]:
            return _completed(argv, stdout="")
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _completed(argv, stdout="origin/main\n")
        if argv[-1:] == ["build"]:
            return _completed(argv, returncode=9)
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake) as run:
        assert cb.main(["update"], root=tmp_path) == 9

    commands = _commands(run)
    assert ["git", "pull", "--ff-only"] in commands
    assert not any(cmd[-1:] == ["stop"] for cmd in commands if cmd[:2] == ["docker", "compose"])
    assert not any(cmd[:2] == ["docker", "stop"] for cmd in commands)


def test_update_reexecutes_python_module_after_source_change(tmp_path, monkeypatch):
    _write_layout(tmp_path, dev=False)
    monkeypatch.delenv("CLAIRE_BUILD_COMMIT", raising=False)
    pulled = []

    def fake(argv, **_kwargs):
        if argv[:2] == ["git", "status"]:
            return _completed(argv, stdout="")
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _completed(argv, stdout="origin/main\n")
        if argv == ["git", "pull", "--ff-only"]:
            pulled.append(True)
        if argv == ["git", "rev-parse", "HEAD"]:
            return _completed(argv, stdout=("b" * 40 if pulled else "a" * 40) + "\n")
        return _completed(argv)

    class Reexec(Exception):
        pass

    calls = []

    def fake_execve(path, argv, env):
        calls.append((path, argv, env))
        raise Reexec

    monkeypatch.setattr(cb.os, "execve", fake_execve)
    with patch.object(cb.subprocess, "run", side_effect=fake) as run:
        with pytest.raises(Reexec):
            cb.main(["update"], root=tmp_path)

    (path, argv, env), = calls
    assert path == sys.executable
    assert argv == [sys.executable, str(Path(cb.__file__).resolve()), "update", "--no-fetch"]
    assert env[cb.UPDATE_PREVIOUS_REVISION_ENV] == "a" * 40
    assert not any(command[-1:] == ["build"] for command in _commands(run))
    # The interpreter must be able to run the re-execution target. The Bash wrapper is not a permitted target.
    probe = subprocess.run([*argv[:2], "update", "--help"], capture_output=True, text=True, check=False)
    assert probe.returncode == 0, probe.stderr


def test_reexecuted_update_records_revision_from_before_pull(tmp_path, monkeypatch):
    _write_layout(tmp_path, dev=False)
    monkeypatch.delenv("CLAIRE_BUILD_COMMIT", raising=False)
    monkeypatch.setenv(cb.UPDATE_PREVIOUS_REVISION_ENV, "a" * 40)

    def fake(argv, **_kwargs):
        if argv[:2] == ["docker", "compose"] and argv[-2:] == ["ps", "-q"]:
            return _completed(argv, stdout="project-container\n")
        if argv[:3] == ["docker", "ps", "-q"]:
            return _completed(argv, stdout="")
        if argv == ["git", "rev-parse", "HEAD"]:
            return _completed(argv, stdout="b" * 40 + "\n")
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake):
        assert cb.main(["update", "--no-fetch"], root=tmp_path) == 0

    state = json.loads(cb.Layout(tmp_path).state_for(dev=False).read_text(encoding="utf-8"))
    assert state["source_revision"] == "b" * 40
    assert state["previous_source_revision"] == "a" * 40
    assert cb.UPDATE_PREVIOUS_REVISION_ENV not in os.environ


def test_update_no_fetch_skips_git_and_stops_project_after_build(tmp_path):
    _write_layout(tmp_path, dev=False)

    def fake(argv, **_kwargs):
        if argv[:2] == ["docker", "compose"] and argv[-2:] == ["ps", "-q"]:
            return _completed(argv, stdout="project-container\n")
        if argv[:3] == ["docker", "ps", "-q"]:
            return _completed(argv, stdout="")
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake) as run:
        assert cb.main(["update", "--no-fetch"], root=tmp_path) == 0

    commands = _commands(run)
    assert ["git", "pull", "--ff-only"] not in commands
    assert not any(
        command[:2] == ["git", "status"]
        or command[:3] == ["git", "rev-parse", "--abbrev-ref"]
        for command in commands
    )
    build_index = next(i for i, cmd in enumerate(commands) if cmd[-1:] == ["build"])
    stop_index = next(i for i, cmd in enumerate(commands) if cmd[-1:] == ["stop"])
    assert build_index < stop_index


def test_update_backfills_missing_env_variables_and_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Seoul")
    _write_layout(tmp_path, dev=False)

    # Simulate template getting a new variable in upstream
    example_text = (tmp_path / ".env.example").read_text(encoding="utf-8")
    example_text += "\n# Upstream added new setting\nNEW_FEATURE_FLAG=1\n"
    (tmp_path / ".env.example").write_text(example_text, encoding="utf-8")

    # Target .env does not have NEW_FEATURE_FLAG
    assert "NEW_FEATURE_FLAG" not in (tmp_path / ".env").read_text(encoding="utf-8")

    def fake(argv, **_kwargs):
        if argv[:2] == ["docker", "compose"] and argv[-2:] == ["ps", "-q"]:
            return _completed(argv, stdout="project-container\n")
        if argv[:3] == ["docker", "ps", "-q"]:
            return _completed(argv, stdout="")
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake):
        # 1st update execution
        assert cb.main(["update", "--no-fetch"], root=tmp_path) == 0

    updated_env = (tmp_path / ".env").read_text(encoding="utf-8")
    # The update does not write TZ (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.1), also when the process has TZ.
    assert "TZ=" not in updated_env
    assert "NEW_FEATURE_FLAG=1" in updated_env
    assert "CLAIRE_ENVIRONMENT=production" in updated_env

    # 2nd update execution (Idempotency test)
    with patch.object(cb.subprocess, "run", side_effect=fake):
        assert cb.main(["update", "--no-fetch"], root=tmp_path) == 0

    reupdated_env = (tmp_path / ".env").read_text(encoding="utf-8")
    assert reupdated_env == updated_env
    assert reupdated_env.count("NEW_FEATURE_FLAG=1") == 1


def test_update_rejects_dirty_tree_before_pull_build_or_stop(tmp_path):
    _write_layout(tmp_path, dev=False)

    def fake(argv, **_kwargs):
        if argv[:2] == ["git", "status"]:
            return _completed(argv, stdout=" M src/claire/cli.py\n")
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake) as run:
        assert cb.main(["update"], root=tmp_path) == 2

    commands = _commands(run)
    assert ["git", "pull", "--ff-only"] not in commands
    assert not any(cmd[-1:] in (["build"], ["stop"]) for cmd in commands)


def test_update_requires_upstream(tmp_path):
    _write_layout(tmp_path, dev=False)

    def fake(argv, **_kwargs):
        if argv[:2] == ["git", "status"]:
            return _completed(argv, stdout="")
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _completed(argv, returncode=1, stderr="no upstream")
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake) as run:
        assert cb.main(["update"], root=tmp_path) == 2

    assert ["git", "pull", "--ff-only"] not in _commands(run)


def test_remote_actions_delegate_to_deploy_script_with_action_env(tmp_path):
    _write_layout(tmp_path, dev=False)
    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["remote", "update"], root=tmp_path) == 0

    call = run.call_args
    assert call.args[0] == ["bash", str(tmp_path / "deploy.sh")]
    assert call.kwargs["env"]["DEPLOY_ACTION"] == "update"
    assert call.kwargs["env"]["CLAIRE_ENVIRONMENT"] == "production"


@pytest.mark.parametrize(
    "argv,environment",
    (
        (["dev", "remote", "update"], None),
        (["remote", "update"], "development"),
    ),
)
def test_remote_rejects_development_selection(
    tmp_path, monkeypatch, argv, environment
):
    _write_layout(tmp_path)
    if environment is None:
        monkeypatch.delenv("CLAIRE_ENVIRONMENT", raising=False)
    else:
        monkeypatch.setenv("CLAIRE_ENVIRONMENT", environment)

    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(argv, root=tmp_path) == 2

    run.assert_not_called()


def test_remote_rejects_unused_extra_arguments(tmp_path):
    _write_layout(tmp_path, dev=False)
    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["remote", "update", "--skip-ci"], root=tmp_path) == 2
    run.assert_not_called()


def test_health_returns_liveness_exit_code_and_uses_noninteractive_exec(tmp_path):
    _write_layout(tmp_path, dev=False)

    def fake(argv, **_kwargs):
        return _completed(argv, returncode=8)

    with patch.object(cb.subprocess, "run", side_effect=fake) as run:
        assert cb.main(["health"], root=tmp_path) == 8

    assert run.call_args.args[0][-5:] == [
        "exec",
        "-T",
        "api",
        "claire",
        "liveness",
    ]


def test_preflight_succeeds_without_anonymous_readonly_line(tmp_path, capsys):
    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    env_path.write_text(
        env_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com"),
        encoding="utf-8",
    )

    with patch.object(cb.subprocess, "run", side_effect=_fake_success):
        assert cb.main(["preflight"], root=tmp_path) == 0

    output = capsys.readouterr().out
    assert "anonymous readonly:" not in output
    assert "bot profile:" not in output
    assert "rauthy host:" not in output
    assert "profile: production" in output


@pytest.mark.parametrize("trusted", ("", "192.168.10.5/32"))
def test_preflight_reports_empty_trusted_proxies_in_production_without_a_change(tmp_path, capsys, trusted):
    """Security review RATE-1: behind the edge, an empty CLAIRE_TRUSTED_PROXIES makes all clients share one address for the sign-in limit. Preflight reports it and does not change the env file."""
    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    text = env_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com")
    text = "".join(line for line in text.splitlines(keepends=True) if not line.startswith("CLAIRE_TRUSTED_PROXIES="))
    env_path.write_text(text + f"CLAIRE_TRUSTED_PROXIES={trusted}\n", encoding="utf-8")
    before = env_path.read_bytes()

    with patch.object(cb.subprocess, "run", side_effect=_fake_success):
        assert cb.main(["preflight"], root=tmp_path) == 0

    output = capsys.readouterr().out
    warned = "cb-manuscript: Warning: CLAIRE_TRUSTED_PROXIES is empty." in output
    assert warned is (trusted == "")
    assert "preflight: OK" in output
    assert env_path.read_bytes() == before


def test_preflight_suppresses_empty_trusted_proxies_warning_when_cloudflare_ips_only_is_true(tmp_path, capsys):
    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    text = env_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com")
    env_path.write_text(text + "CLAIRE_TRUSTED_PROXIES=\nCLAIRE_CLOUDFLARE_IPS_ONLY=true\n", encoding="utf-8")

    with patch.object(cb.subprocess, "run", side_effect=_fake_success):
        assert cb.main(["preflight"], root=tmp_path) == 0

    output = capsys.readouterr().out
    assert "CLAIRE_TRUSTED_PROXIES is empty" not in output
    assert "preflight: OK" in output


def test_preflight_warns_when_allow_private_networks_enabled_in_production(tmp_path, capsys):
    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    text = env_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com")
    env_path.write_text(text + "CLAIRE_TRUSTED_PROXIES=192.168.10.5/32\nCLAIRE_ALLOW_PRIVATE_NETWORKS=1\n", encoding="utf-8")

    with patch.object(cb.subprocess, "run", side_effect=_fake_success):
        assert cb.main(["preflight"], root=tmp_path) == 0

    output = capsys.readouterr().out
    assert "CLAIRE_ALLOW_PRIVATE_NETWORKS is enabled in production" in output
    assert "preflight: OK" in output


def test_dev_preflight_does_not_report_empty_trusted_proxies(tmp_path, capsys):
    _write_layout(tmp_path)
    prod_path = tmp_path / ".env"
    prod_path.write_text(prod_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com"), encoding="utf-8")
    with patch.object(cb.subprocess, "run", side_effect=_fake_success):
        assert cb.main(["dev", "preflight"], root=tmp_path) == 0
    assert "CLAIRE_TRUSTED_PROXIES is empty" not in capsys.readouterr().out


@pytest.mark.parametrize("argv,env_file", ((["preflight"], ".env"), (["dev", "preflight"], ".env.dev")))
def test_preflight_does_not_stop_on_a_retired_provider_name(tmp_path, capsys, argv, env_file):
    """The host-cli providers are retired (AED8). An old CLAIRE_PROVIDER=codex in the environment file does not stop the preflight."""
    _write_layout(tmp_path)
    prod_path = tmp_path / ".env"
    prod_path.write_text(
        prod_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com"),
        encoding="utf-8",
    )
    with (tmp_path / env_file).open("a", encoding="utf-8") as stream:
        stream.write("CLAIRE_PROVIDER=codex\n")

    with patch.object(cb.subprocess, "run", side_effect=_fake_success):
        assert cb.main(argv, root=tmp_path) == 0

    assert "native-only" not in capsys.readouterr().err


def test_invalid_project_name_fails_before_subprocess(tmp_path, monkeypatch):
    _write_layout(tmp_path, dev=False)
    monkeypatch.setenv("CB_PROJECT_NAME", "../../wrong")
    with patch.object(cb.subprocess, "run") as run:
        assert cb.main(["status"], root=tmp_path) == 2
    run.assert_not_called()


def test_compose_passthrough_is_exact_after_common_prefix(tmp_path):
    _write_layout(tmp_path, dev=False)
    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["compose", "--", "config", "--services"], root=tmp_path) == 0
    assert run.call_args.args[0][-2:] == ["config", "--services"]


def test_up_without_arguments_is_detached_waiting_and_locked(tmp_path):
    _write_layout(tmp_path, dev=False)
    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        assert cb.main(["up"], root=tmp_path) == 0

    assert run.call_args.args[0][-5:] == [
        "up",
        "-d",
        "--wait",
        "--wait-timeout",
        "45",
    ]
    assert (tmp_path / ".cb-manuscript" / "claire-bible.lock").is_file()


@pytest.mark.parametrize("flag", ("--help", "-h"))
@pytest.mark.parametrize(
    "command, expected_keywords",
    (
        ("logs", ("api", "bot", "--tail", "-f", "--follow")),
        ("status", ("docker compose ps", "-a", "--all", "--format")),
        ("up", ("-d", "--detach", "--build", "api")),
        ("down", ("--profile * down", "-v", "--volumes", "--remove-orphans")),
        ("restart", ("restart", "api", "bot")),
        ("shell", ("exec", "api", "bash")),
        ("compose", ("Docker Compose", "escape hatch")),
    ),
)
def test_passthrough_help_flags_intercept_and_show_guide(
    tmp_path, capsys, command, flag, expected_keywords
):
    with patch.object(cb.subprocess, "run") as run:
        assert cb.main([command, flag], root=tmp_path) == 0

    run.assert_not_called()
    output = capsys.readouterr().out
    for keyword in expected_keywords:
        assert keyword in output


def test_all_subparsers_have_rich_descriptions():
    parser = cb.build_parser()
    subparsers_action = next(
        action
        for action in parser._actions
        if isinstance(action, cb.argparse._SubParsersAction)
    )
    for name, subparser in subparsers_action.choices.items():
        assert subparser.description, f"{name} subparser is missing a description"


def test_top_level_rejected_domain_commands(tmp_path):
    _write_layout(tmp_path, dev=False)
    for cmd in ["doctor", "format-migrate", "regenerate", "summary-regenerate"]:
        code = cb.main([cmd], root=tmp_path)
        assert code == 2


def test_app_doctor_dispatches_to_claire_in_container(tmp_path):
    _write_layout(tmp_path, dev=False)
    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        code = cb.main(["app", "doctor", "--heal", "-y"], root=tmp_path)
        assert code == 0

    commands = _commands(run)
    assert len(commands) == 1
    cmd = commands[0]
    assert cmd[-4:] == ["claire", "doctor", "--heal", "-y"]


def test_app_format_migrate_dispatches_to_claire_in_container(tmp_path):
    _write_layout(tmp_path, dev=False)
    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        code = cb.main(["app", "format-migrate", "--apply", "--yes"], root=tmp_path)
        assert code == 0

    commands = _commands(run)
    assert len(commands) == 1
    cmd = commands[0]
    assert cmd[-4:] == ["claire", "format-migrate", "--apply", "--yes"]


def test_app_regenerate_dispatches_to_claire_in_container(tmp_path):
    _write_layout(tmp_path, dev=False)
    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        code = cb.main(
            ["app", "regenerate", "dzr73zpxh2bah4vp", "--summary", "--apply", "--effort", "high"],
            root=tmp_path,
        )
        assert code == 0

    commands = _commands(run)
    assert len(commands) == 1
    cmd = commands[0]
    assert cmd[-7:] == [
        "claire",
        "regenerate",
        "dzr73zpxh2bah4vp",
        "--summary",
        "--apply",
        "--effort",
        "high",
    ]


def test_app_doc_regenerate_dispatches_to_claire_in_container(tmp_path):
    _write_layout(tmp_path, dev=False)
    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        code = cb.main(
            ["app", "doc-regenerate", "--doc-id", "doc_744b2a294efc", "--component", "detail", "--apply"],
            root=tmp_path,
        )
        assert code == 0

    commands = _commands(run)
    assert len(commands) == 1
    cmd = commands[0]
    assert cmd[-7:] == [
        "claire",
        "doc-regenerate",
        "--doc-id",
        "doc_744b2a294efc",
        "--component",
        "detail",
        "--apply",
    ]


def test_clean_removes_legacy_stopped_containers_and_prunes_images(tmp_path):
    _write_layout(tmp_path, dev=False)

    def side_effect(argv, **_kwargs):
        cmd = list(argv)
        # Mock finding a legacy container
        if cmd[:5] == ["docker", "ps", "-a", "-q", "--filter"] and "name=^/claire_bot$" in cmd[5]:
            return _completed(cmd, stdout="c123456\n")
        return _completed(cmd)

    with patch.object(cb.subprocess, "run", side_effect=side_effect) as run:
        code = cb.main(["clean"], root=tmp_path)
        assert code == 0

    commands = _commands(run)
    # Check legacy removal
    assert ["docker", "rm", "-f", "claire_bot"] in commands
    # Check compose rm
    compose_rm = [c for c in commands if "rm" in c and "-f" in c and "docker" in c]
    assert len(compose_rm) >= 1
    # Check that the image prune selects only images of this project
    assert ["docker", "image", "prune", "-f", "--filter", "label=com.docker.compose.project=claire-bible"] in commands
    assert not any(cmd[:3] == ["docker", "builder", "prune"] for cmd in commands)


def test_clean_dry_run_does_not_mutate(tmp_path):
    _write_layout(tmp_path, dev=False)

    def side_effect(argv, **_kwargs):
        cmd = list(argv)
        if cmd[:5] == ["docker", "ps", "-a", "-q", "--filter"] and "name=^/claire_bot$" in cmd[5]:
            return _completed(cmd, stdout="c123456\n")
        return _completed(cmd)

    with patch.object(cb.subprocess, "run", side_effect=side_effect) as run:
        code = cb.main(["clean", "--dry-run"], root=tmp_path)
        assert code == 0

    commands = _commands(run)
    # Ensure no destructive rm or prune was called
    for cmd in commands:
        assert "rm" not in cmd
        assert "prune" not in cmd


def test_clean_all_prunes_only_project_images(tmp_path):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        code = cb.main(["clean", "--all"], root=tmp_path)
        assert code == 0

    commands = _commands(run)
    prunes = [cmd for cmd in commands if "prune" in cmd]
    # The image prune has the project label. The layout has no Dockerfile, thus no build cache record is a target.
    assert prunes == [["docker", "image", "prune", "-a", "-f", "--filter", "label=com.docker.compose.project=claire-bible"]]


def test_dev_clean_uses_dev_project_label(tmp_path):
    _write_layout(tmp_path, dev=True)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        code = cb.main(["dev", "clean", "--all"], root=tmp_path)
        assert code == 0

    prunes = [cmd for cmd in _commands(run) if "prune" in cmd]
    assert prunes == [["docker", "image", "prune", "-a", "-f", "--filter", "label=com.docker.compose.project=claire-bible-dev"]]


def test_clean_rejects_removed_builder_option(tmp_path):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        code = cb.main(["clean", "--builder"], root=tmp_path)

    assert code != 0
    assert not any("prune" in cmd for cmd in _commands(run))


def _build_cache_item(record_id, parent, description, created, last_used, size="10MB", in_use="false"):
    return {
        "ID": record_id,
        "Parent": parent,
        "Description": description,
        "CacheType": "regular",
        "InUse": in_use,
        "CreatedAt": f"2026-12-{created} +0000 UTC",
        "LastUsedAt": f"2026-12-{last_used} +0000 UTC",
        "Size": size,
    }


def _build_cache_host(tmp_path, before, after, *, df_returncode=0):
    """Write a Dockerfile in the layout and return a fake subprocess.run for git and the build cache commands."""

    (tmp_path / "Dockerfile").write_text("FROM python:3.15.2-slim\nWORKDIR /app\nCOPY src/ ./src/\nRUN make \\\n    && make install\n", encoding="utf-8")
    listings = [before, after]

    def side_effect(argv, **_kwargs):
        cmd = list(argv)
        if cmd[:2] == ["git", "ls-files"]:
            return _completed(cmd, stdout="Dockerfile\0")
        if cmd[:3] == ["docker", "system", "df"]:
            return _completed(cmd, returncode=df_returncode, stdout=json.dumps(listings.pop(0)) if listings else "[]")
        return _completed(cmd)

    return side_effect


_BUILD_CACHE_BEFORE = [
    _build_cache_item("base", "", "", "01 00:00:00", "01 00:00:00"),
    _build_cache_item("wd", "base", "[ 2/4] WORKDIR /app", "01 00:00:01", "01 00:00:01"),
    _build_cache_item("src1", "wd", "[ 3/4] COPY src/ ./src/", "01 01:00:00", "01 01:00:05", "40MB"),
    _build_cache_item("make1", "src1", "mount / from exec /bin/sh -c make     && make install", "01 01:00:01", "01 01:00:05", "41MB"),
    _build_cache_item("src2", "wd", "[api 3/4] COPY src/ ./src/", "02 01:00:00", "02 01:00:05", "42MB"),
    _build_cache_item("make2", "src2", "mount / from exec /bin/sh -c make     && make install", "02 01:00:01", "02 01:00:05", "43MB"),
]


def test_clean_removes_superseded_build_cache_records_leaves_first(tmp_path, capsys):
    _write_layout(tmp_path, dev=False)
    after = [item for item in _BUILD_CACHE_BEFORE if item["ID"] not in {"src1", "make1"}]

    with patch.object(cb.subprocess, "run", side_effect=_build_cache_host(tmp_path, _BUILD_CACHE_BEFORE, after)) as run:
        code = cb.main(["clean"], root=tmp_path)
        assert code == 0

    builder = [cmd for cmd in _commands(run) if cmd[:3] == ["docker", "builder", "prune"]]
    # One call for each record, the child before its parent. The latest version of each step stays.
    assert builder == [
        ["docker", "builder", "prune", "-f", "--filter", "id=make1"],
        ["docker", "builder", "prune", "-f", "--filter", "id=src1"],
    ]
    out = capsys.readouterr().out
    assert "Removing 2 superseded build cache records of this project (81.00 MB)" in out
    assert "Build cache: removed 2 of 2 records." in out


def test_clean_dry_run_lists_build_cache_targets_without_prune(tmp_path, capsys):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_build_cache_host(tmp_path, _BUILD_CACHE_BEFORE, _BUILD_CACHE_BEFORE)) as run:
        code = cb.main(["clean", "--dry-run"], root=tmp_path)
        assert code == 0

    assert not any("prune" in cmd for cmd in _commands(run))
    assert "[dry-run] would remove 2 superseded build cache records of this project (81.00 MB)" in capsys.readouterr().out


def test_clean_keeps_build_cache_when_docker_gives_no_list(tmp_path, capsys):
    _write_layout(tmp_path, dev=False)

    with patch.object(cb.subprocess, "run", side_effect=_build_cache_host(tmp_path, _BUILD_CACHE_BEFORE, _BUILD_CACHE_BEFORE, df_returncode=1)) as run:
        code = cb.main(["clean"], root=tmp_path)
        assert code == 0

    assert not any(cmd[:3] == ["docker", "builder", "prune"] for cmd in _commands(run))
    assert "Build cache: not pruned. Docker did not give a readable list" in capsys.readouterr().out


def test_clean_legacy_only_skips_compose_and_images(tmp_path):
    _write_layout(tmp_path, dev=False)

    def side_effect(argv, **_kwargs):
        cmd = list(argv)
        if cmd[:5] == ["docker", "ps", "-a", "-q", "--filter"] and "name=^/claire_bot$" in cmd[5]:
            return _completed(cmd, stdout="c123456\n")
        return _completed(cmd)

    with patch.object(cb.subprocess, "run", side_effect=side_effect) as run:
        code = cb.main(["clean", "--legacy-only"], root=tmp_path)
        assert code == 0

    commands = _commands(run)
    assert ["docker", "rm", "-f", "claire_bot"] in commands
    # Should not prune images or run compose rm
    assert not any("prune" in cmd for cmd in commands)


def test_source_revision_detects_embedded_file_and_env(tmp_path, monkeypatch):
    _write_layout(tmp_path, dev=False)
    layout = cb.Layout(tmp_path)

    # 1. 파일에 임베딩된 커밋 감지
    commit_file = tmp_path / "src" / "claire" / "BUILD_COMMIT"
    commit_file.parent.mkdir(parents=True, exist_ok=True)
    commit_file.write_text("11223344556677889900aabbccddeeff11223344\n", encoding="utf-8")

    assert cb._source_revision(layout) == "11223344556677889900aabbccddeeff11223344"
    assert cb._cached_or_embedded_revision(layout) == "11223344556677889900aabbccddeeff11223344"

    # 2. 프로세스 환경변수가 파일보다 우선
    monkeypatch.setenv("CLAIRE_BUILD_COMMIT", "aabbccddeeff00112233445566778899aabbccdd")
    assert cb._source_revision(layout) == "aabbccddeeff00112233445566778899aabbccdd"
    assert cb._cached_or_embedded_revision(layout) == "aabbccddeeff00112233445566778899aabbccdd"


def test_source_revision_prefers_git_head_over_stale_embedded_file(tmp_path, monkeypatch):
    """A BUILD_COMMIT file from a previous build must not hide the HEAD after `git pull`."""
    monkeypatch.delenv("CLAIRE_BUILD_COMMIT", raising=False)
    _write_layout(tmp_path, dev=False)
    layout = cb.Layout(tmp_path)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run([*git, "-C", str(tmp_path), "commit", "-q", "--allow-empty", "-m", "c"], check=True)
    head = subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    commit_file = tmp_path / "src" / "claire" / "BUILD_COMMIT"
    commit_file.parent.mkdir(parents=True, exist_ok=True)
    commit_file.write_text("3f67e14fcc35b67e780434ea31a39bd6f487266f\n", encoding="utf-8")

    assert cb._source_revision(layout) == head


def test_plugin_folder_is_separate_and_made_when_absent(tmp_path, monkeypatch):
    """CB_PLUGINS_DIR (docs/implementation/INGESTION.md section 2.2): default ./var/plugins, made when absent, never equal to or nested with the data folder, the backups, or the project plugin folder."""
    _write_layout(tmp_path, dev=False)
    runtime = cb.load_runtime(cb.Layout(tmp_path))
    storage = cb.resolve_storage(runtime)
    assert storage.plugins == (tmp_path / "var" / "plugins").resolve()
    assert storage.plugins.is_dir()
    assert storage.component("plugins") == storage.plugins
    assert runtime.compose_environment()["CB_PLUGINS_DIR"] == str(storage.plugins)
    assert "plugins" in cb.BACKUP_COMPONENTS

    for bad in (tmp_path / "data" / "plugins", tmp_path / "plugins" / "x"):
        monkeypatch.setenv("CB_PLUGINS_DIR", str(bad))
        with pytest.raises(cb.ManuscriptError, match="CB_PLUGINS_DIR"):
            cb.resolve_storage(cb.load_runtime(cb.Layout(tmp_path)))


def test_cb_manuscript_uses_only_python_stdlib():
    import ast

    source = Path(cb.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    for mod in imported:
        assert not (mod == "claire" or mod.startswith("claire.")), mod
    probe = subprocess.run([sys.executable, "-I", "-S", "-c", f"import pathlib; compile(pathlib.Path({str(cb.__file__)!r}).read_text(), 'cb_manuscript.py', 'exec')"], capture_output=True, text=True, check=False)
    assert probe.returncode == 0, probe.stderr


def test_compose_environment_edge_wiring_excludes_retired_rauthy_keys(tmp_path, monkeypatch):
    for key in ("CLAIRE_FQDN", "CB_API_BIND", "CLAIRE_CLOUDFLARE_IPS_ONLY"):
        monkeypatch.delenv(key, raising=False)

    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    env_path.write_text(env_path.read_text(encoding="utf-8") + "CB_RAUTHY=0\nCLAIRE_CLOUDFLARE_IPS_ONLY=1\nCLAIRE_SITE_DOMAIN=example.com\n", encoding="utf-8")
    runtime = cb.load_runtime(cb.Layout(tmp_path))
    compose_env = runtime.compose_environment()
    assert compose_env["CB_EDGE_APP_HOST"] == "claire.example.com"
    assert compose_env["CB_EDGE_HANDLE_HOST"] == "example.com"
    assert "CLAIRE_EDGE_AUTH_HOST" not in compose_env
    assert "CLAIRE_EDGE_CF_ONLY" not in compose_env


def test_app_policy_registers_reset_password_and_removes_internal_auth():
    assert "reset-password" in cb.APP_ONE_OFF_COMMANDS
    assert "setup-link" in cb.APP_ONE_OFF_COMMANDS
    assert "security-audit" in cb.APP_ONE_OFF_COMMANDS
    for cmd in ("internal-auth-bootstrap", "internal-auth-cutover", "internal-auth-status", "internal-auth-sync"):
        assert cmd not in cb.APP_GUARDED_COMMANDS


def test_init_supports_noninteractive_flags_and_interactive_tty_prompts(tmp_path):
    _write_layout(tmp_path, owner_token="")
    (tmp_path / ".env").unlink()
    (tmp_path / ".env.dev").unlink()

    rc = cb.main(
        ["init", "--fqdn", "https://kb.example.org/", "--site-domain", "example.org", "--usercontent-fqdn", "Usercontent.example.org", "--media-fqdn", "media.example.org", "--api-bind", "192.168.1.50", "--cloudflare-ips-only", "--non-interactive"],
        root=tmp_path,
    )
    assert rc == 0
    env_values = cb.read_dotenv(tmp_path / ".env")
    assert env_values["CLAIRE_FQDN"] == "kb.example.org"
    assert env_values["CLAIRE_SITE_DOMAIN"] == "example.org"
    assert env_values["CLAIRE_USERCONTENT_FQDN"] == "usercontent.example.org"
    assert env_values["CLAIRE_MEDIA_FQDN"] == "media.example.org"
    assert env_values["CB_API_BIND"] == "192.168.1.50"
    assert env_values["CLAIRE_CLOUDFLARE_IPS_ONLY"] == "1"
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600

    # Interactive TTY mode prompts and writes updated values with 0600 permissions ('-' clears site_domain and a role host; an empty answer keeps the value).
    answers = iter(["wiki.example.net", "-", "", "-", "127.0.0.1", "n"])
    with patch.object(cb, "_is_interactive_stdin", return_value=True):
        rc2 = cb.command_init(cb.Layout(tmp_path), input_func=lambda _prompt: next(answers))
    assert rc2 == 0
    env_values2 = cb.read_dotenv(tmp_path / ".env")
    assert env_values2["CLAIRE_FQDN"] == "wiki.example.net"
    assert env_values2["CLAIRE_SITE_DOMAIN"] == ""
    assert env_values2["CLAIRE_USERCONTENT_FQDN"] == "usercontent.example.org"
    assert env_values2["CLAIRE_MEDIA_FQDN"] == ""
    assert env_values2["CB_API_BIND"] == "127.0.0.1"
    assert env_values2["CLAIRE_CLOUDFLARE_IPS_ONLY"] == "0"
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600


@pytest.mark.parametrize(
    ("extra_lines", "message"),
    (
        (("CLAIRE_FQDN=claire.example.com",), "placeholder 'claire.example.com'"),
        (("CLAIRE_FQDN=kb.example.com", "CLAIRE_TRUSTED_PROXIES=10.0.0.1/8"), "CLAIRE_TRUSTED_PROXIES has an invalid CIDR"),
    ),
)
def test_preflight_validates_placeholder_fqdn_and_trusted_proxies(tmp_path, extra_lines, message):
    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    base_lines = [line for line in env_path.read_text(encoding="utf-8").splitlines() if not line.startswith("CLAIRE_FQDN=")]
    env_path.write_text("\n".join([*base_lines, *extra_lines, ""]), encoding="utf-8")

    with patch.object(cb.subprocess, "run", side_effect=_fake_success):
        rc = cb.main(["preflight"], root=tmp_path)
    assert rc == 2


def test_preflight_and_update_tolerate_retired_rauthy_env_keys_without_mutating_dotenv(tmp_path, capsys):
    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    legacy_block = (
        "CB_RAUTHY_SUBDOMAIN=auth\n"
        "CLAIRE_AUTH_OIDC_ONLY=1\n"
        "CLAIRE_OAUTH_ISSUER=http://auth.kb.example.org/auth/v1\n"
        "CLAIRE_ADMIN_BOOTSTRAP_CLAIM=groups\n"
        "CLAIRE_ADMIN_BOOTSTRAP_GROUP=claire-admins\n"
    )
    original_env = env_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com") + legacy_block
    env_path.write_text(original_env, encoding="utf-8")

    with patch.object(cb.subprocess, "run", side_effect=_fake_success):
        assert cb.main(["preflight"], root=tmp_path) == 0
    preflight_out = capsys.readouterr().out
    assert "ignoring retired Rauthy/OIDC-cutover variable(s)" in preflight_out
    assert "CLAIRE_AUTH_OIDC_ONLY" in preflight_out
    assert env_path.read_text(encoding="utf-8") == original_env

    with patch.object(cb.subprocess, "run", side_effect=_fake_success):
        assert cb.main(["update", "--no-fetch"], root=tmp_path) == 0
    update_out = capsys.readouterr().out
    assert "ignoring retired Rauthy/OIDC-cutover variable(s)" in update_out
    assert "./cb-manuscript env prune-retired" in update_out
    assert "Claire Bible update completed" in update_out
    assert "Notices (1):" in update_out
    assert update_out.index("Notices (1):") > update_out.index("Claire Bible update completed")
    assert env_path.read_text(encoding="utf-8") == original_env


def _install_with_setup_link_output(tmp_path, stdout: str, returncode: int = 0):
    """Run `install` with a fake Docker. The one-off `claire setup-link --json` run gives `stdout`."""
    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    original_env = env_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com")
    env_path.write_text(original_env, encoding="utf-8")

    def fake_run(argv, **_kwargs):
        if list(argv)[-3:] == ["claire", "setup-link", "--json"]:
            return _completed(argv, returncode=returncode, stdout=stdout)
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake_run) as run:
        rc = cb.main(["install"], root=tmp_path)
    assert env_path.read_text(encoding="utf-8") == original_env
    return rc, _commands(run)


def test_install_starts_stack_and_prints_the_one_time_setup_link(tmp_path, capsys):
    link = "https://kb.example.com/setup/link?token=Zm9vYmFyYmF6cXV4Zm9vYmFyYmF6cXV4Zm9vYmFyYmF6cXV4"
    stdout = json.dumps({"status": "success", "exit_code": 0, "data": {"ok": True, "setup_required": True, "url": link, "expires_at": "2026-12-07T07:00:00.000Z"}})
    rc, commands = _install_with_setup_link_output(tmp_path, stdout)
    assert rc == 0
    assert (tmp_path / "certs").is_dir()
    assert not any("internal-auth-bootstrap" in cmd for cmd in commands)
    assert any(cmd[-2:] == ["claire", "migrate"] for cmd in commands)
    assert any("up" in cmd and "--remove-orphans" in cmd for cmd in commands)
    # The link is made after the stack is up, in a one-off container that starts no other service.
    link_index = next(i for i, cmd in enumerate(commands) if cmd[-3:] == ["claire", "setup-link", "--json"])
    assert link_index > next(i for i, cmd in enumerate(commands) if "up" in cmd and "--remove-orphans" in cmd)
    assert {"run", "--rm", "--no-deps", "api"} <= set(commands[link_index])
    out = capsys.readouterr().out
    assert f"Setup link: {link}" in out
    assert "2026-12-07T07:00:00.000Z" in out
    assert "./cb-manuscript app setup-link" in out


def test_install_on_a_server_with_complete_setup_prints_no_link(tmp_path, capsys):
    stdout = json.dumps({"status": "success", "exit_code": 0, "data": {"ok": True, "setup_required": False}})
    rc, _commands_run = _install_with_setup_link_output(tmp_path, stdout)
    assert rc == 0
    out = capsys.readouterr().out
    assert "Setup:      complete" in out
    assert "/setup/link" not in out


def test_install_reports_a_setup_link_failure_with_the_command_to_make_it(tmp_path, capsys):
    stdout = json.dumps({"status": "error", "exit_code": 5, "error": "OperationalError: unable to open database file"})
    rc, _commands_run = _install_with_setup_link_output(tmp_path, stdout, returncode=5)
    assert rc == 0
    out = capsys.readouterr().out
    assert "Setup link: not made (OperationalError: unable to open database file)" in out
    assert "./cb-manuscript app setup-link" in out


def test_transition_quiesces_and_resumes_orphan_rauthy_container(tmp_path):
    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    env_path.write_text(env_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com"), encoding="utf-8")
    runtime = cb.load_runtime(cb.Layout(tmp_path))

    # 1. Migration succeeds: orphan rauthy is stopped before migrate and removed by up --remove-orphans.
    def fake_ok(argv, **_kwargs):
        if argv[:2] == ["docker", "compose"] and "ps" in argv and "-q" in argv:
            return _completed(argv, stdout="api-1\n")
        if argv[:3] == ["docker", "ps", "-q"] and f"label=com.docker.compose.project={runtime.project}" in argv:
            return _completed(argv, stdout="api-1\nrauthy-orphan-1\n")
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake_ok) as run_ok:
        cb._transition(runtime)
    cmds_ok = _commands(run_ok)
    stop_orphan_idx = cmds_ok.index(["docker", "stop", "rauthy-orphan-1"])
    migrate_idx = next(i for i, c in enumerate(cmds_ok) if c[-2:] == ["claire", "migrate"])
    up_idx = next(i for i, c in enumerate(cmds_ok) if "up" in c and "--remove-orphans" in c)
    assert stop_orphan_idx < migrate_idx < up_idx

    # 2. Migration fails: both compose and orphan rauthy containers are restarted.
    def fake_fail(argv, **_kwargs):
        if argv[:2] == ["docker", "compose"] and "ps" in argv and "-q" in argv:
            return _completed(argv, stdout="api-1\n")
        if argv[:3] == ["docker", "ps", "-q"] and f"label=com.docker.compose.project={runtime.project}" in argv:
            return _completed(argv, stdout="api-1\nrauthy-orphan-1\n")
        if argv[-2:] == ["claire", "migrate"]:
            return _completed(argv, returncode=1)
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake_fail) as run_fail:
        with pytest.raises(cb.CommandError):
            cb._transition(runtime)
    cmds_fail = _commands(run_fail)
    assert ["docker", "start", "api-1", "rauthy-orphan-1"] in cmds_fail


def test_restore_ignores_legacy_rauthy_backup_metadata_with_notice(tmp_path, capsys):
    _write_layout(tmp_path, dev=False)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(data_dir / "claire.db"))
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '64')")
    conn.execute("INSERT INTO meta (key, value) VALUES ('schema_lineage', 'claire-main')")
    conn.commit()
    conn.close()
    (tmp_path / "var" / "plugins").mkdir(parents=True, exist_ok=True)
    schema_file = tmp_path / "src" / "claire" / "store" / "db.py"
    schema_file.parent.mkdir(parents=True, exist_ok=True)
    schema_file.write_text("SCHEMA_VERSION = 64\nSCHEMA_LINEAGE = 'claire-main'\n", encoding="utf-8")

    # Build a legacy backup directory containing manifest["rauthy"] metadata.
    backup_dir = tmp_path / "backups" / "cb-20261130T120000Z"
    payload = backup_dir / "payload"
    (payload / "data" / "rauthy").mkdir(parents=True)
    (payload / "plugins").mkdir(parents=True)
    shutil.copy2(data_dir / "claire.db", payload / "data" / "claire.db")
    hiqlite = payload / "data" / "rauthy" / "hiqlite-backup.sqlite"
    hiqlite.write_bytes(b"legacy-hiqlite-bytes")
    entries = cb._scan_payload(payload)
    files = [e for e in entries if e["type"] == "file"]
    manifest = {
        "format_version": cb.BACKUP_FORMAT_VERSION,
        "id": "cb-20261130T120000Z",
        "kind": "manual",
        "created_at": "2026-11-30T12:00:00.000Z",
        "profile": "production",
        "project": "claire-bible",
        "cb_manuscript_version": cb.VERSION,
        "components": ["data", "plugins"],
        "database": {
            "path": "data/claire.db",
            "schema_version": 64,
            "schema_lineage": "claire-main",
            "quick_check": "ok",
            "foreign_key_check": "ok",
        },
        "rauthy": {
            "snapshot": "rauthy/hiqlite-backup.sqlite",
            "sha256": cb._sha256(hiqlite),
            "bytes": hiqlite.stat().st_size,
        },
        "entries": entries,
        "totals": {"files": len(files), "bytes": sum(e["size"] for e in files if isinstance(e["size"], int))},
    }
    (backup_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        rc = cb.main(["restore", str(backup_dir), "--yes"], root=tmp_path)
    assert rc == 0
    assert "ignoring legacy Rauthy component in backup archive" in capsys.readouterr().out
    commands = _commands(run)
    assert any(cmd[-2:] == ["claire", "migrate"] for cmd in commands)
    assert not any("rauthy" in part for cmd in commands for part in cmd)




# --- A new server starts in network mode (owner decision 2026-12-07) ---


def _production_layout_without_usercontent_host(tmp_path):
    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    text = env_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com").replace("CLAIRE_USERCONTENT_FQDN=usercontent.example.com", "CLAIRE_USERCONTENT_FQDN=")
    env_path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("command", ["preflight", "install"])
def test_new_production_server_without_usercontent_host_stops_before_the_build(tmp_path, capsys, command):
    _production_layout_without_usercontent_host(tmp_path)
    with patch.object(cb.subprocess, "run", side_effect=_fake_success) as run:
        rc = cb.main([command], root=tmp_path)
    assert rc == 2
    assert "A new server starts in network mode" in capsys.readouterr().err
    assert not any("build" in cmd or "migrate" in cmd for cmd in _commands(run))


@pytest.mark.parametrize("command", ["preflight", "install"])
def test_server_with_a_database_needs_no_usercontent_host(tmp_path, command):
    """The mode of a server that has a database is in the database: single mode needs no usercontent host."""
    _production_layout_without_usercontent_host(tmp_path)
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "claire.db").write_bytes(b"")
    with patch.object(cb.subprocess, "run", side_effect=_fake_success):
        assert cb.main([command], root=tmp_path) == 0


def test_install_lists_each_host_for_the_reverse_proxy(tmp_path, capsys):
    stdout = json.dumps({"status": "success", "exit_code": 0, "data": {"ok": True, "setup_required": False}})
    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    env_path.write_text(env_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com") + "CLAIRE_MEDIA_FQDN=media.example.com\n", encoding="utf-8")

    def fake_run(argv, **_kwargs):
        if list(argv)[-3:] == ["claire", "setup-link", "--json"]:
            return _completed(argv, stdout=stdout)
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake_run):
        assert cb.main(["install"], root=tmp_path) == 0
    assert "Forward kb.example.com, usercontent.example.com, media.example.com over HTTPS (443) to 127.0.0.1:8765" in capsys.readouterr().out


def test_env_prune_retired_removes_and_comments_dotenv_preserving_comments_and_mode(tmp_path, capsys):
    _write_layout(tmp_path, dev=True)
    env_path = tmp_path / ".env"
    dev_env_path = tmp_path / ".env.dev"
    base_env = env_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com")
    env_with_retired = (
        base_env
        + "# Keep this comment\n"
        + "CB_RAUTHY_SUBDOMAIN=auth\n"
        + "export CLAIRE_AUTH_OIDC_ONLY=1\n"
        + "CLAIRE_OAUTH_ISSUER=https://auth.example.com\n"
        + "CLAIRE_ADMIN_BOOTSTRAP_CLAIM=groups\n"
    )
    env_path.write_text(env_with_retired, encoding="utf-8")
    os.chmod(env_path, 0o600)

    # Dry run does not mutate .env.
    assert cb.main(["env", "prune-retired", "--dry-run"], root=tmp_path) == 0
    dry_out = capsys.readouterr().out
    assert "[dry-run] Would remove retired variable(s) in .env" in dry_out
    assert "CB_RAUTHY_SUBDOMAIN" in dry_out
    assert env_path.read_text(encoding="utf-8") == env_with_retired

    # Comment mode rewrites lines in .env.dev without deleting them.
    dev_original = dev_env_path.read_text(encoding="utf-8")
    dev_env_path.write_text(dev_original + "CB_RAUTHY_PORT=8888\n", encoding="utf-8")
    assert cb.main(["dev", "env", "prune-retired", "--comment"], root=tmp_path) == 0
    comment_out = capsys.readouterr().out
    assert "Commented out retired variable(s) in .env" in comment_out
    assert "Commented out retired variable(s) in .env.dev" in comment_out
    assert "# [retired] CB_RAUTHY_PORT=8888" in dev_env_path.read_text(encoding="utf-8")
    assert "# [retired] CB_RAUTHY_SUBDOMAIN=auth" in env_path.read_text(encoding="utf-8")

    # Default remove mode deletes retired keys from fresh file while keeping comments, other keys, and 0600 mode.
    env_path.write_text(env_with_retired, encoding="utf-8")
    os.chmod(env_path, 0o600)
    assert cb.main(["env", "prune-retired"], root=tmp_path) == 0
    remove_out = capsys.readouterr().out
    assert "Removed retired variable(s) in .env" in remove_out
    pruned_text = env_path.read_text(encoding="utf-8")
    assert "# Keep this comment" in pruned_text
    assert "CLAIRE_FQDN=kb.example.com" in pruned_text
    assert "CB_RAUTHY_SUBDOMAIN" not in pruned_text
    assert "CLAIRE_AUTH_OIDC_ONLY" not in pruned_text
    assert "CLAIRE_OAUTH_ISSUER" not in pruned_text
    assert "CLAIRE_ADMIN_BOOTSTRAP_CLAIM" not in pruned_text
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600

    # Clean run reports no retired keys found.
    assert cb.main(["env", "prune-retired"], root=tmp_path) == 0
    assert "No retired Rauthy/OIDC-cutover variables found in .env." in capsys.readouterr().out


@pytest.mark.parametrize(
    "liveness_payload,expected_lines",
    [
        (
            {
                "ok": True,
                "expected_schema_version": 75,
                "expected_schema_lineage": "claire-bible/common",
                "stores": [
                    {"name": "claire.db", "db_path": "/app/data/claire.db", "present": True, "ok": True, "schema_version": 75, "schema_lineage": "claire-bible/common", "kb_count": 6, "db": "ok"},
                    {"name": "auth.db", "db_path": "/app/data/auth/auth.db", "present": True, "ok": True, "schema_version": 10, "expected_schema_version": 10, "db": "ok"},
                    {"name": "client.db", "db_path": "/app/data/client.db", "present": True, "ok": True, "schema_version": 14, "expected_schema_version": 14, "db": "ok"},
                ],
            },
            ("claire.db   v75 (claire-bible/common, 6 KBs)", "auth.db     v10", "client.db   v14"),
        ),
        (
            {
                "ok": True,
                "expected_schema_version": 75,
                "expected_schema_lineage": "claire-bible/common",
                "databases": [
                    {"kb_id": 0, "db_path": "/app/data/claire.db", "ok": True, "schema_version": 75, "schema_lineage": "claire-bible/common", "db": "ok"},
                    {"kb_id": 1, "db_path": "/app/data/claire.db", "ok": True, "schema_version": 75, "schema_lineage": "claire-bible/common", "db": "ok"},
                ],
            },
            ("claire.db   v75 (claire-bible/common, 2 KBs)",),
        ),
    ],
)
def test_update_summarizes_liveness_stores_without_dumping_raw_json(tmp_path, capsys, liveness_payload, expected_lines):
    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    env_path.write_text(env_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com"), encoding="utf-8")

    def fake_run(argv, **_kwargs):
        if argv[-2:] == ["claire", "liveness"]:
            return _completed(argv, stdout=json.dumps(liveness_payload))
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake_run):
        assert cb.main(["update", "--no-fetch"], root=tmp_path) == 0

    out = capsys.readouterr().out
    assert '"expected_schema_version"' not in out
    assert "Claire Bible update completed" in out
    assert "Web URL:   https://kb.example.com" in out
    assert "Databases: OK" in out
    for expected in expected_lines:
        assert expected in out


def test_update_prints_liveness_error_summary_to_stderr_when_check_fails(tmp_path, capsys):
    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    env_path.write_text(env_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com"), encoding="utf-8")
    payload = {
        "ok": False,
        "stores": [
            {"name": "claire.db", "db_path": "/app/data/claire.db", "present": True, "ok": False, "db": "error: schema_version mismatch: actual=74, expected=75"},
            {"name": "auth.db", "db_path": "/app/data/auth/auth.db", "present": True, "ok": True, "schema_version": 10, "db": "ok"},
        ],
    }

    def fake_run(argv, **_kwargs):
        if argv[-2:] == ["claire", "liveness"]:
            return _completed(argv, returncode=1, stdout=json.dumps(payload))
        return _completed(argv)

    with patch.object(cb.subprocess, "run", side_effect=fake_run):
        rc = cb.main(["update", "--no-fetch"], root=tmp_path)

    assert rc == 1
    captured = capsys.readouterr()
    assert "Databases: ERROR" in captured.err
    assert "claire.db   ERROR (error: schema_version mismatch: actual=74, expected=75)" in captured.err
    assert "Liveness check failed with exit code 1." in captured.err


def test_e2e_update_and_env_prune_retired_with_real_migrate_and_liveness(tmp_path, monkeypatch, capsys):
    """E2E: update runs real claire migrate + liveness against real SQLite stores, summarizes concisely, then env prune-retired clears the final notice."""
    from contextlib import redirect_stdout
    import io
    from claire.core.config import Settings
    from claire.store import auth_db, client_db, db as dbm
    from claire.store.knowledge_base import KnowledgeBaseManager

    _write_layout(tmp_path, dev=False)
    env_path = tmp_path / ".env"
    base_env = env_path.read_text(encoding="utf-8").replace("CLAIRE_FQDN=claire.example.com", "CLAIRE_FQDN=kb.example.com")
    env_path.write_text(
        base_env + "CB_RAUTHY_SUBDOMAIN=auth\nCLAIRE_AUTH_OIDC_ONLY=1\nCLAIRE_OAUTH_ISSUER=http://auth.kb.example.com/auth/v1\n",
        encoding="utf-8",
    )

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "claire.db"
    settings = Settings(
        db_path=str(db_file),
        provider="mock",
        usercontent_fqdn="usercontent.example.com",
    )

    conn = dbm.connect(settings.db_file)
    dbm.init_db(conn)
    conn.close()
    kb_manager = KnowledgeBaseManager(settings)
    kb_manager.define_kb("Second KB", knowledge_type="real")

    monkeypatch.setattr(claire_cli, "get_settings", lambda: settings)

    def fake_docker_boundary(argv, **_kwargs):
        cmd = [str(part) for part in argv]
        if cmd[-2:] == ["claire", "migrate"]:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = claire_cli.main(["migrate"])
            return _completed(cmd, returncode=rc, stdout=buf.getvalue())
        if cmd[-2:] == ["claire", "liveness"]:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = claire_cli.main(["liveness"])
            return _completed(cmd, returncode=rc, stdout=buf.getvalue())
        return _completed(cmd)

    with patch.object(cb.subprocess, "run", side_effect=fake_docker_boundary):
        assert cb.main(["update", "--no-fetch"], root=tmp_path) == 0

    first_out = capsys.readouterr().out
    assert '"expected_schema_version"' not in first_out
    assert "Claire Bible update completed" in first_out
    assert f"claire.db   v{dbm.SCHEMA_VERSION} ({dbm.SCHEMA_LINEAGE}, 2 KBs)" in first_out
    assert f"auth.db     v{auth_db.AUTH_DB_SCHEMA_VERSION}" in first_out
    assert f"client.db   v{client_db.CLIENT_SCHEMA_VERSION}" in first_out
    assert "Notices (1):" in first_out
    assert "CB_RAUTHY_SUBDOMAIN, CLAIRE_AUTH_OIDC_ONLY, CLAIRE_OAUTH_ISSUER" in first_out
    assert "./cb-manuscript env prune-retired" in first_out
    assert first_out.index("Notices (1):") > first_out.index("Claire Bible update completed")

    # Dry-run keeps retired keys; real prune removes them.
    assert cb.main(["env", "prune-retired", "--dry-run"], root=tmp_path) == 0
    assert "CB_RAUTHY_SUBDOMAIN" in env_path.read_text(encoding="utf-8")
    capsys.readouterr()

    assert cb.main(["env", "prune-retired"], root=tmp_path) == 0
    assert "Removed retired variable(s) in .env" in capsys.readouterr().out
    assert "CB_RAUTHY_SUBDOMAIN" not in env_path.read_text(encoding="utf-8")

    with patch.object(cb.subprocess, "run", side_effect=fake_docker_boundary):
        assert cb.main(["update", "--no-fetch"], root=tmp_path) == 0

    second_out = capsys.readouterr().out
    assert "Claire Bible update completed" in second_out
    assert "Notices" not in second_out

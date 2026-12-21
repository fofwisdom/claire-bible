"""Full-server backup/restore contracts for ``cb-manuscript``.

The filesystem, hashing, archive, and rollback paths are real.  Only Docker
processes are replaced so these tests need neither a daemon nor a running
Claire stack.
"""

from __future__ import annotations

import json
import re
import subprocess
import tarfile
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path, PurePosixPath
from unittest.mock import patch

import pytest

from claire.ontology.base import Document
from claire.store import db as dbm
from ops import cb_manuscript as cb

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
_REAL_SUBPROCESS_RUN = subprocess.run


def _completed(
    argv: list[str] | tuple[str, ...],
    returncode: int = 0,
    *,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


class DockerHarness:
    """Record Docker calls and emulate the small lifecycle surface under test."""

    def __init__(
        self,
        *,
        running: tuple[str, ...] = (),
        migrate_returncode: int = 0,
        liveness_returncode: int = 0,
    ) -> None:
        self.running = running
        self.migrate_returncode = migrate_returncode
        self.liveness_returncode = liveness_returncode
        self.commands: list[list[str]] = []

    def __call__(self, argv, **kwargs):
        command = [str(part) for part in argv]
        if not command or command[0] != "docker":
            return _REAL_SUBPROCESS_RUN(command, **kwargs)

        self.commands.append(command)
        if command[:3] == ["docker", "ps", "-q"]:
            # No exact-name legacy containers are running in unit tests.
            return _completed(command, stdout="")
        if (
            command[:2] == ["docker", "compose"]
            and "ps" in command
            and "-q" in command
        ):
            stdout = "".join(f"{container}\n" for container in self.running)
            return _completed(command, stdout=stdout)
        if command[-2:] == ["claire", "migrate"]:
            return _completed(command, returncode=self.migrate_returncode)
        if command[-2:] == ["claire", "liveness"]:
            return _completed(command, returncode=self.liveness_returncode)
        return _completed(command)


@contextmanager
def _docker(harness: DockerHarness):
    with patch.object(cb.subprocess, "run", side_effect=harness):
        yield harness


def _write_layout(
    root: Path,
    *,
    dev: bool = True,
    prod_data: str = "./data",
    prod_plugins: str = "./var/plugins",
    dev_data: str = "./.dev/data",
    dev_plugins: str = "./.dev/var/plugins",
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    prod = "\n".join(
        (
            "CLAIRE_ENVIRONMENT=production",
            "CB_PROJECT_NAME=claire-bible",
            "CB_WAIT_TIMEOUT=45",
            "CB_API_BIND=127.0.0.1",
            "CB_API_PORT=8765",
            f"CB_DATA_DIR={prod_data}",
            f"CB_PLUGINS_DIR={prod_plugins}",
            "CB_LOG_DIR=./var/log",
            "CLAIRE_DB_PATH=data/claire.db",
            "CLAIRE_INJECT_TOKEN=test-only-" + ("s" * 32),
            "CLAIRE_FQDN=claire.example.com",
            "CLAIRE_CORS_ALLOWED_ORIGINS=",
            "TELEGRAM_BOT_TOKEN=",
            "",
        )
    )
    development = "\n".join(
        (
            "CLAIRE_ENVIRONMENT=development",
            "CB_PROJECT_NAME=claire-bible-dev",
            "CB_WAIT_TIMEOUT=15",
            "CB_API_BIND=127.0.0.1",
            "CB_API_PORT=8766",
            f"CB_DATA_DIR={dev_data}",
            f"CB_PLUGINS_DIR={dev_plugins}",
            "CB_LOG_DIR=./.dev/var/log",
            "CLAIRE_FQDN=127.0.0.1:8766",
            "CLAIRE_CORS_ALLOWED_ORIGINS=",
            "",
        )
    )
    (root / ".env.example").write_text(prod, encoding="utf-8")
    (root / ".env").write_text(prod, encoding="utf-8")
    schema_source = root / "src" / "claire" / "store" / "db.py"
    schema_source.parent.mkdir(parents=True, exist_ok=True)
    schema_source.write_text(
        f"SCHEMA_VERSION = {dbm.SCHEMA_VERSION}\n"
        f"SCHEMA_LINEAGE = {dbm.SCHEMA_LINEAGE!r}\n",
        encoding="utf-8",
    )
    (root / "docker-compose.yml").write_text(
        "services:\n  api:\n    image: test\n", encoding="utf-8"
    )
    if dev:
        (root / ".env.dev.example").write_text(development, encoding="utf-8")
        (root / ".env.dev").write_text(development, encoding="utf-8")
        (root / "docker-compose.dev.yml").write_text(
            "services:\n  api: {}\n", encoding="utf-8"
        )


def _resolved_storage(root: Path, value: str) -> Path:
    candidate = Path(value)
    return candidate if candidate.is_absolute() else root / candidate


def _seed_storage(root: Path, *, data: str = "./data", plugins: str = "./var/plugins") -> None:
    data_path = _resolved_storage(root, data)
    plugins_path = _resolved_storage(root, plugins)
    (data_path / "raw" / "files").mkdir(parents=True, exist_ok=True)
    (data_path / "raw" / "files" / "source.txt").write_text(
        "source-original", encoding="utf-8"
    )
    (data_path / "marker.txt").write_text("data-original", encoding="utf-8")
    plugins_path.mkdir(parents=True, exist_ok=True)
    (plugins_path / "plugin.txt").write_text("plugins-original", encoding="utf-8")

    conn = dbm.connect(data_path / "claire.db")
    dbm.init_db(conn)
    dbm.insert_document(
        conn,
        Document(
            id="backup-contract",
            source_type="text",
            raw_text="restorable",
            content_hash="backup-contract-hash",
        ),
    )
    conn.close()


def _visible_artifacts(root: Path) -> list[Path]:
    backup_root = root / "backups"
    if not backup_root.is_dir():
        return []
    return sorted(
        path
        for path in backup_root.iterdir()
        if path.name.startswith("cb-") and not path.name.startswith(".")
    )


def _artifact_id(path: Path) -> str:
    if path.name.endswith(".tar.gz"):
        return path.name[: -len(".tar.gz")]
    return path.name


def _read_manifest(artifact: Path) -> dict[str, object]:
    if artifact.is_dir():
        value = json.loads((artifact / "manifest.json").read_text(encoding="utf-8"))
    else:
        with tarfile.open(artifact, "r:*") as archive:
            manifest_member = next(
                (
                    member
                    for member in archive.getmembers()
                    if PurePosixPath(member.name).as_posix().removeprefix("./")
                    == "manifest.json"
                ),
                None,
            )
            assert manifest_member is not None
            stream = archive.extractfile(manifest_member)
            assert stream is not None
            value = json.loads(stream.read().decode("utf-8"))
    assert isinstance(value, dict)
    return value


def _manifest_components(manifest: dict[str, object]) -> set[str]:
    components = manifest["components"]
    assert isinstance(components, list)
    assert all(isinstance(component, str) for component in components)
    return set(components)


def _payload_file(artifact: Path, suffix: str) -> Path:
    assert artifact.is_dir()
    manifest = _read_manifest(artifact)
    entries = manifest["entries"]
    assert isinstance(entries, list)
    matching = [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and entry.get("type") == "file"
        and isinstance(entry.get("path"), str)
        and str(entry["path"]).endswith(suffix)
    ]
    assert len(matching) == 1
    relative = Path(str(matching[0]["path"]))
    candidates = (artifact / "payload" / relative, artifact / relative)
    return next(candidate for candidate in candidates if candidate.is_file())


def _has_compose_action(commands: list[list[str]], action: str) -> bool:
    return any(
        command[:2] == ["docker", "compose"] and action in command
        for command in commands
    )


def _first_compose_action(commands: list[list[str]], action: str) -> int:
    return next(
        index
        for index, command in enumerate(commands)
        if command[:2] == ["docker", "compose"] and action in command
    )


def _make_archive_from_directory(
    source: Path,
    destination: Path,
    *,
    traversal: bool = False,
    symlink: bool = False,
) -> None:
    with tarfile.open(destination, "w:gz") as archive:
        for path in sorted(source.rglob("*")):
            archive.add(
                path,
                arcname=path.relative_to(source).as_posix(),
                recursive=False,
            )
        if traversal:
            member = tarfile.TarInfo("../outside-created-by-restore")
            payload = b"must-not-escape"
            member.size = len(payload)
            archive.addfile(member, BytesIO(payload))
        if symlink:
            member = tarfile.TarInfo("payload/data/escape-link")
            member.type = tarfile.SYMTYPE
            member.linkname = "../../outside-created-by-restore"
            archive.addfile(member)


@pytest.mark.parametrize(
    ("backup_format", "expected_kind"),
    (("directory", "directory"), ("archive", "file")),
)
def test_directory_and_archive_round_trip(
    tmp_path: Path, backup_format: str, expected_kind: str
) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)

    backup_stack = DockerHarness(running=("api-id", "worker-id"))
    with _docker(backup_stack):
        assert (
            cb.main(["backup", "--format", backup_format], root=root)
            == 0
        )

    artifacts = _visible_artifacts(root)
    assert len(artifacts) == 1
    artifact = artifacts[0]
    assert artifact.name.startswith("cb-")
    assert artifact.is_dir() if expected_kind == "directory" else artifact.is_file()
    assert artifact.name.endswith(".tar.gz") == (backup_format == "archive")
    manifest = _read_manifest(artifact)
    assert manifest["id"] == _artifact_id(artifact)
    assert manifest["profile"] == "production"
    assert manifest["project"] == "claire-bible"
    assert _manifest_components(manifest) == {"data", "plugins"}
    assert manifest["database"]["schema_version"] == dbm.SCHEMA_VERSION
    assert manifest["database"]["schema_lineage"] == dbm.SCHEMA_LINEAGE
    assert "test-only-secret" not in json.dumps(manifest, ensure_ascii=False)

    artifact_bytes = artifact.read_bytes() if artifact.is_file() else None
    (root / "data" / "marker.txt").write_text("data-mutated", encoding="utf-8")
    (root / "data" / "stale.txt").write_text("remove-me", encoding="utf-8")
    (root / "var" / "plugins" / "plugin.txt").write_text("plugins-mutated", encoding="utf-8")

    restore_stack = DockerHarness(running=("api-id", "worker-id"))
    with _docker(restore_stack):
        assert cb.main(["restore", str(artifact), "--yes"], root=root) == 0

    assert (root / "data" / "marker.txt").read_text(encoding="utf-8") == "data-original"
    assert not (root / "data" / "stale.txt").exists()
    assert (root / "var" / "plugins" / "plugin.txt").read_text(encoding="utf-8") == "plugins-original"
    conn = dbm.connect(root / "data" / "claire.db")
    try:
        restored = dbm.get_document(conn, "backup-contract", kb_id=dbm.ANY_KB)
    finally:
        conn.close()
    assert restored is not None and restored.raw_text == "restorable"
    assert artifact.exists()
    if artifact_bytes is not None:
        assert artifact.read_bytes() == artifact_bytes


def test_backup_leaves_out_the_fedify_sidecar_files_and_restore_makes_the_directories_again(tmp_path: Path) -> None:
    """The socket directory has special files, the sidecar database is a secret store, and `claire migrate` makes a new service key (federation design Section 7 item 5)."""
    import socket

    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)
    data = root / "data"
    for name in ("run", "fedify", "auth"):
        (data / name).mkdir(exist_ok=True)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    edge_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(str(data / "run" / "federation.sock"))
        edge_listener.bind(str(data / "run" / "edge.sock"))
        (data / "run" / "federation_heartbeat.json").write_text("{}", encoding="utf-8")
        (data / "fedify" / "fedify.db").write_bytes(b"queue-with-private-keys")
        (data / "fedify" / "fedify.db-wal").write_bytes(b"wal")
        (data / "auth" / "fedify_service.key").write_bytes(b"k" * 32)
        (data / "auth" / "media_service.key").write_bytes(b"m" * 32)
        (data / "auth" / "bot_service.key").write_bytes(b"b" * 32)

        with _docker(DockerHarness(running=("api-id",))):
            assert cb.main(["backup", "--format", "directory"], root=root) == 0
    finally:
        edge_listener.close()
        listener.close()

    artifact = _visible_artifacts(root)[0]
    names = [path.relative_to(artifact).as_posix() for path in artifact.rglob("*")]
    assert any(name.endswith("data/marker.txt") for name in names)
    for forbidden in ("federation.sock", "edge.sock", "federation_heartbeat.json", "fedify.db", "fedify_service.key", "media_service.key", "bot_service.key", "/run", "/fedify"):
        assert not any(name.endswith(forbidden) for name in names), forbidden
    assert "fedify" not in json.dumps(_read_manifest(artifact))

    # A restore replaces the data tree. The mount directories of the sidecar must exist again before the stack starts.
    with _docker(DockerHarness(running=("api-id",))):
        assert cb.main(["restore", str(artifact), "--yes"], root=root) == 0
    assert (data / "run").is_dir() and (data / "fedify").is_dir()
    assert not (data / "fedify" / "fedify.db").exists()


def test_backup_and_restore_component_selection(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)

    with _docker(DockerHarness()):
        assert (
            cb.main(
                ["backup", "--format", "directory", "--component", "data"],
                root=root,
            )
            == 0
        )

    artifact = _visible_artifacts(root)[0]
    manifest = _read_manifest(artifact)
    assert _manifest_components(manifest) == {"data"}
    assert not (artifact / "payload" / "plugins").exists()
    assert not any(
        str(entry.get("path", "")).startswith("plugins/")
        for entry in manifest["entries"]
        if isinstance(entry, dict)
    )

    (root / "data" / "marker.txt").write_text("data-mutated", encoding="utf-8")
    (root / "var" / "plugins" / "plugin.txt").write_text("plugins-must-stay", encoding="utf-8")
    with _docker(DockerHarness()):
        assert (
            cb.main(
                ["restore", str(artifact), "--component", "data", "--yes"],
                root=root,
            )
            == 0
        )

    assert (root / "data" / "marker.txt").read_text(encoding="utf-8") == "data-original"
    assert (root / "var" / "plugins" / "plugin.txt").read_text(encoding="utf-8") == "plugins-must-stay"


def test_backup_rejects_config_component_in_v1(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)

    harness = DockerHarness()
    with _docker(harness):
        assert cb.main(["backup", "--component", "config"], root=root) == 2

    assert not _visible_artifacts(root)
    assert not _has_compose_action(harness.commands, "stop")


def test_same_date_collision_is_rejected_and_replace_switches_format(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)

    with patch.object(cb, "_backup_id", return_value="cb-20260821-120000"):
        with _docker(DockerHarness()):
            assert cb.main(["backup", "--format", "directory"], root=root) == 0
        original = _visible_artifacts(root)[0]
        original_manifest = (original / "manifest.json").read_bytes()

        collision = DockerHarness(running=("api-id",))
        with _docker(collision):
            assert cb.main(["backup", "--format", "archive"], root=root) == 2
        assert original.is_dir()
        assert (original / "manifest.json").read_bytes() == original_manifest
        assert not _has_compose_action(collision.commands, "stop")

        with _docker(DockerHarness()):
            assert (
                cb.main(["backup", "--format", "archive", "--replace"], root=root)
                == 0
            )
        artifacts = _visible_artifacts(root)
        assert len(artifacts) == 1
        assert artifacts[0].is_file()
        assert artifacts[0].name == f"{_artifact_id(original)}.tar.gz"


def test_hash_tamper_is_rejected_before_service_stop(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)

    with _docker(DockerHarness()):
        assert cb.main(["backup", "--format", "directory"], root=root) == 0
    artifact = _visible_artifacts(root)[0]
    _payload_file(artifact, "marker.txt").write_text("tampered", encoding="utf-8")
    (root / "data" / "marker.txt").write_text("live-current", encoding="utf-8")

    restore = DockerHarness(running=("api-id",))
    with _docker(restore):
        assert cb.main(["restore", str(artifact), "--yes"], root=root) != 0

    assert not _has_compose_action(restore.commands, "stop")
    assert (root / "data" / "marker.txt").read_text(encoding="utf-8") == "live-current"


@pytest.mark.parametrize("malicious_kind", ("traversal", "symlink"))
def test_archive_traversal_and_symlink_are_rejected_before_stop(
    tmp_path: Path, malicious_kind: str
) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)
    with _docker(DockerHarness()):
        assert cb.main(["backup", "--format", "directory"], root=root) == 0
    directory = _visible_artifacts(root)[0]

    malicious = tmp_path / f"malicious-{malicious_kind}.tar.gz"
    _make_archive_from_directory(
        directory,
        malicious,
        traversal=malicious_kind == "traversal",
        symlink=malicious_kind == "symlink",
    )
    outside = tmp_path / "outside-created-by-restore"
    restore = DockerHarness(running=("api-id",))
    with _docker(restore):
        assert cb.main(["restore", str(malicious), "--yes"], root=root) != 0

    assert not outside.exists()
    assert not _has_compose_action(restore.commands, "stop")


def test_directory_symlink_is_rejected_before_stop(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)
    with _docker(DockerHarness()):
        assert cb.main(["backup", "--format", "directory"], root=root) == 0
    artifact = _visible_artifacts(root)[0]
    outside = tmp_path / "outside"
    outside.write_text("outside", encoding="utf-8")
    (artifact / "payload" / "data" / "escape-link").symlink_to(outside)

    restore = DockerHarness(running=("api-id",))
    with _docker(restore):
        assert cb.main(["restore", str(artifact), "--yes"], root=root) != 0

    assert outside.read_text(encoding="utf-8") == "outside"
    assert not _has_compose_action(restore.commands, "stop")


def test_backup_stops_before_capture_and_restarts_exact_running_containers(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)
    harness = DockerHarness(running=("api-id", "refresh-id"))

    with _docker(harness):
        assert cb.main(["backup"], root=root) == 0

    ps_index = _first_compose_action(harness.commands, "ps")
    stop_index = _first_compose_action(harness.commands, "stop")
    restart_index = harness.commands.index(
        ["docker", "start", "api-id", "refresh-id"]
    )
    assert ps_index < stop_index < restart_index
    stop_command = harness.commands[stop_index]
    assert stop_command[stop_command.index("--profile") + 1] == "*"
    assert _visible_artifacts(root)


def test_restore_migration_failure_rolls_back_live_tree_and_restarts(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)
    with _docker(DockerHarness()):
        assert cb.main(["backup", "--format", "directory"], root=root) == 0
    artifact = _visible_artifacts(root)[0]

    (root / "data" / "marker.txt").write_text(
        "pre-restore-current", encoding="utf-8"
    )
    (root / "data" / "current-only.txt").write_text(
        "must-survive-rollback", encoding="utf-8"
    )
    (root / "var" / "plugins" / "plugin.txt").write_text(
        "pre-restore-plugins", encoding="utf-8"
    )

    restore = DockerHarness(
        running=("api-id", "refresh-id"),
        migrate_returncode=17,
    )
    with _docker(restore):
        assert cb.main(["restore", str(artifact), "--yes"], root=root) == 17

    assert (
        root / "data" / "marker.txt"
    ).read_text(encoding="utf-8") == "pre-restore-current"
    assert (
        root / "data" / "current-only.txt"
    ).read_text(encoding="utf-8") == "must-survive-rollback"
    assert (
        root / "var" / "plugins" / "plugin.txt"
    ).read_text(encoding="utf-8") == "pre-restore-plugins"
    assert ["docker", "start", "api-id", "refresh-id"] in restore.commands


def test_restore_liveness_failure_rolls_back_after_stopping_restored_stack(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)
    with _docker(DockerHarness()):
        assert cb.main(["backup"], root=root) == 0
    artifact = _visible_artifacts(root)[0]

    (root / "data" / "marker.txt").write_text(
        "pre-restore-current", encoding="utf-8"
    )
    restore = DockerHarness(
        running=("api-id", "refresh-id"),
        liveness_returncode=23,
    )
    with _docker(restore), patch.object(cb.time, "sleep"):
        assert cb.main(["restore", str(artifact), "--yes"], root=root) == 2

    assert (
        root / "data" / "marker.txt"
    ).read_text(encoding="utf-8") == "pre-restore-current"
    assert ["docker", "stop", "api-id", "refresh-id"] in restore.commands
    assert restore.commands.count(
        ["docker", "start", "api-id", "refresh-id"]
    ) == 2


def test_prod_and_dev_profile_mismatch_is_rejected_before_stop(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    _write_layout(root)
    _seed_storage(root, data="./.dev/data", plugins="./.dev/var/plugins")

    with _docker(DockerHarness()):
        assert cb.main(["dev", "backup"], root=root) == 0
    artifact = _visible_artifacts(root)[0]
    assert _read_manifest(artifact)["profile"] == "development"

    restore = DockerHarness(running=("prod-api",))
    with _docker(restore):
        assert cb.main(["restore", str(artifact), "--yes"], root=root) == 2
    assert not _has_compose_action(restore.commands, "stop")


def test_foreign_schema_lineage_is_rejected_before_stop(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)
    conn = dbm.connect(root / "data" / "claire.db")
    conn.execute(
        "UPDATE meta SET value='unrelated/root' WHERE key='schema_lineage'"
    )
    conn.commit()
    conn.close()

    with _docker(DockerHarness()):
        assert cb.main(["backup", "--format", "directory"], root=root) == 0

    artifact = _visible_artifacts(root)[0]
    assert _read_manifest(artifact)["database"]["schema_lineage"] == "unrelated/root"
    restore = DockerHarness(running=("api-id",))
    with _docker(restore):
        assert cb.main(["restore", str(artifact), "--yes"], root=root) == 2

    assert not _has_compose_action(restore.commands, "stop")


def test_relative_storage_path_overrides_are_round_tripped(tmp_path: Path) -> None:
    root = tmp_path / "project"
    data = "./state/prod-data"
    plugins = "./state/prod-plugins"
    _write_layout(root, dev=False, prod_data=data, prod_plugins=plugins)
    _seed_storage(root, data=data, plugins=plugins)

    with _docker(DockerHarness()):
        assert cb.main(["backup"], root=root) == 0
    artifact = _visible_artifacts(root)[0]
    data_path = _resolved_storage(root, data)
    plugins_path = _resolved_storage(root, plugins)
    (data_path / "marker.txt").write_text("mutated", encoding="utf-8")
    (plugins_path / "plugin.txt").write_text("mutated", encoding="utf-8")

    with _docker(DockerHarness()):
        assert cb.main(["restore", str(artifact), "--yes"], root=root) == 0
    assert (data_path / "marker.txt").read_text(encoding="utf-8") == "data-original"
    assert (plugins_path / "plugin.txt").read_text(encoding="utf-8") == "plugins-original"
    assert not (root / "data").exists()
    assert not (root / "var" / "plugins").exists()


def test_backup_paths_are_excluded_from_source_build_and_remote_delete() -> None:
    gitignore = (REPOSITORY_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "/backups/" in {
        line.strip() for line in gitignore.splitlines() if line.strip()
    }

    dockerignore = (REPOSITORY_ROOT / ".dockerignore").read_text(encoding="utf-8")
    docker_entries = {
        line.strip().strip("/").lstrip("/")
        for line in dockerignore.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert "backups" in docker_entries

    deploy = (REPOSITORY_ROOT / "deploy.sh").read_text(encoding="utf-8")
    assert re.search(
        r"--exclude[ =]+[\"']/?backups/?[\"']",
        deploy,
    )


def test_backup_timestamp_id_format(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)

    with _docker(DockerHarness()):
        assert cb.main(["backup"], root=root) == 0

    artifacts = _visible_artifacts(root)
    assert len(artifacts) == 1
    artifact = artifacts[0]
    # The backup ID is a UTC stamp with the zone mark (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.5).
    assert re.fullmatch(r"cb-[0-9]{8}T[0-9]{6}Z", artifact.name)
    manifest = _read_manifest(artifact)
    assert manifest["id"] == artifact.name
    assert re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z", str(manifest["created_at"]))


@pytest.mark.parametrize(
    ("backup_id", "valid"),
    (
        ("cb-20261130-220351", True),
        ("cb-20261130", True),
        ("cb-20261130T130433Z", True),
        ("cb-20261130T130433", False),
        ("cb-20261130-130433Z", False),
        ("cb-2026113T130433Z", False),
    ),
)
def test_backup_id_accepts_the_old_form_and_the_new_utc_form(backup_id: str, valid: bool) -> None:
    assert bool(cb.BACKUP_ID_RE.fullmatch(backup_id)) is valid


@pytest.mark.parametrize("backup_format", ("directory", "archive"))
def test_backup_has_the_logs_only_with_the_option_and_restore_puts_them_back(tmp_path: Path, backup_format: str) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)
    logs = root / "var" / "log"
    for name in ("claire", "fedify", "edge"):
        (logs / name).mkdir(parents=True, exist_ok=True)
    (logs / "claire" / "api.log").write_text("api before the backup\n", encoding="utf-8")
    (logs / "claire" / "api.log.2026-11-29").write_text("api of 2026-11-29\n", encoding="utf-8")
    (logs / "edge" / "error.log.2026-11-29").write_text("edge of 2026-11-29\n", encoding="utf-8")

    with _docker(DockerHarness()), patch.object(cb, "_backup_id", return_value="cb-20261130T130433Z"):
        assert cb.main(["backup", "--format", backup_format], root=root) == 0
    with _docker(DockerHarness()), patch.object(cb, "_backup_id", return_value="cb-20261130T130500Z"):
        assert cb.main(["backup", "--format", backup_format, "--with-logs"], root=root) == 0

    without_logs, with_logs = _visible_artifacts(root)
    assert _manifest_components(_read_manifest(without_logs)) == {"data", "plugins"}
    assert _manifest_components(_read_manifest(with_logs)) == {"data", "plugins", "logs"}
    entries_without = _read_manifest(without_logs)["entries"]
    entries_with = _read_manifest(with_logs)["entries"]
    assert isinstance(entries_without, list) and isinstance(entries_with, list)
    assert not any(str(entry["path"]).startswith("logs") for entry in entries_without)
    assert {entry["path"] for entry in entries_with if entry["type"] == "file" and str(entry["path"]).startswith("logs/")} == {"logs/claire/api.log", "logs/claire/api.log.2026-11-29", "logs/edge/error.log.2026-11-29"}

    # After the backup: the current file has new lines, and two dated files are lost.
    (logs / "claire" / "api.log").write_text("api after the backup\n", encoding="utf-8")
    (logs / "claire" / "api.log.2026-11-29").unlink()
    (logs / "edge" / "error.log.2026-11-29").unlink()
    (logs / "claire" / "api.log.2026-11-30").write_text("api of 2026-11-30\n", encoding="utf-8")

    # A backup without logs does not touch the log directory.
    with _docker(DockerHarness()):
        assert cb.main(["restore", str(without_logs), "--yes"], root=root) == 0
    assert not (logs / "claire" / "api.log.2026-11-29").exists()

    with _docker(DockerHarness()):
        assert cb.main(["restore", str(with_logs), "--yes"], root=root) == 0
    assert (logs / "claire" / "api.log.2026-11-29").read_text(encoding="utf-8") == "api of 2026-11-29\n"
    assert (logs / "edge" / "error.log.2026-11-29").read_text(encoding="utf-8") == "edge of 2026-11-29\n"
    # The current file and the files written after the backup stay.
    assert (logs / "claire" / "api.log").read_text(encoding="utf-8") == "api after the backup\n"
    assert (logs / "claire" / "api.log.2026-11-30").read_text(encoding="utf-8") == "api of 2026-11-30\n"
    assert (root / "data" / "marker.txt").read_text(encoding="utf-8") == "data-original"


def test_backup_component_option_does_not_take_logs(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    assert cb.main(["backup", "--component", "logs"], root=root) == 2


def test_restore_accepts_a_backup_with_the_old_id_form(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)
    with _docker(DockerHarness()), patch.object(cb, "_backup_id", return_value="cb-20261130-220351"):
        assert cb.main(["backup"], root=root) == 0
    (root / "data" / "marker.txt").write_text("changed", encoding="utf-8")

    with _docker(DockerHarness()):
        assert cb.main(["restore", "backups/cb-20261130-220351", "--yes"], root=root) == 0

    assert (root / "data" / "marker.txt").read_text(encoding="utf-8") == "data-original"


def test_consecutive_backups_create_distinct_snapshots(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)

    dt1 = datetime(2026, 8, 20, 10, 0, 0, tzinfo=timezone.utc)
    dt2 = datetime(2026, 8, 20, 10, 5, 0, tzinfo=timezone.utc)

    with _docker(DockerHarness()), patch.object(cb, "_utc_now", return_value=dt1):
        assert cb.main(["backup"], root=root) == 0

    (root / "data" / "marker.txt").write_text("data-updated-v2", encoding="utf-8")

    with _docker(DockerHarness()), patch.object(cb, "_utc_now", return_value=dt2):
        assert cb.main(["backup", "--format", "archive"], root=root) == 0

    artifacts = _visible_artifacts(root)
    assert len(artifacts) == 2
    assert artifacts[0].name == "cb-20260820T100000Z"
    assert artifacts[0].is_dir()
    assert artifacts[1].name == "cb-20260820T100500Z.tar.gz"
    assert artifacts[1].is_file()


def test_restore_interactive_selection(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)

    dt1 = datetime(2026, 8, 20, 10, 0, 0, tzinfo=timezone.utc)
    dt2 = datetime(2026, 8, 20, 10, 5, 0, tzinfo=timezone.utc)

    with _docker(DockerHarness()), patch.object(cb, "_utc_now", return_value=dt1):
        assert cb.main(["backup"], root=root) == 0

    (root / "data" / "marker.txt").write_text("v2-data", encoding="utf-8")
    with _docker(DockerHarness()), patch.object(cb, "_utc_now", return_value=dt2):
        assert cb.main(["backup"], root=root) == 0

    (root / "data" / "marker.txt").write_text("v3-mutated", encoding="utf-8")

    # Available backups are ordered newest first: [1] 10:05:00, [2] 10:00:00
    # Select [2] (the original one where marker is 'data-original') and confirm with 'y'
    inputs = iter(["2", "y"])
    with _docker(DockerHarness()), patch("builtins.input", side_effect=inputs):
        assert cb.main(["restore"], root=root) == 0

    assert (root / "data" / "marker.txt").read_text(encoding="utf-8") == "data-original"


def test_restore_interactive_with_yes_flag(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)

    with _docker(DockerHarness()):
        assert cb.main(["backup"], root=root) == 0

    (root / "data" / "marker.txt").write_text("mutated", encoding="utf-8")

    # With --yes flag, only selection number is needed (confirmation prompt is skipped)
    inputs = iter(["1"])
    with _docker(DockerHarness()), patch("builtins.input", side_effect=inputs):
        assert cb.main(["restore", "--yes"], root=root) == 0

    assert (root / "data" / "marker.txt").read_text(encoding="utf-8") == "data-original"


def test_restore_interactive_cancel_inputs(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)

    with _docker(DockerHarness()):
        assert cb.main(["backup"], root=root) == 0

    # User cancels at selection
    with _docker(DockerHarness()), patch("builtins.input", side_effect=iter(["q"])):
        assert cb.main(["restore"], root=root) == 2

    # User cancels at confirmation
    with _docker(DockerHarness()), patch("builtins.input", side_effect=iter(["1", "n"])):
        assert cb.main(["restore"], root=root) == 2


def test_restore_interactive_no_backups_error(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)

    with _docker(DockerHarness()):
        assert cb.main(["restore"], root=root) == 2


def test_restore_non_interactive_without_source_fails(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)

    with _docker(DockerHarness()):
        assert cb.main(["backup"], root=root) == 0

    runtime = cb.load_runtime(cb.Layout(root))
    # When input raises EOFError (non-interactive / closed stdin)
    with patch("builtins.input", side_effect=EOFError):
        with pytest.raises(cb.ManuscriptError, match="Backup source path is required"):
            cb.command_restore(
                runtime,
                raw_source=None,
                raw_components=None,
                confirmed=True,
            )


def test_backup_skips_symlinks_under_data_cache_and_rejects_outside_cache(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)
    external_target = tmp_path / "external.bin"
    external_target.write_text("external", encoding="utf-8")

    # Symlinks inside data/cache (for example HuggingFace/Docling hub caches) must be skipped.
    cache_link_dir = root / "data" / "cache" / "huggingface" / "hub"
    cache_link_dir.mkdir(parents=True, exist_ok=True)
    (cache_link_dir / "model-link.bin").symlink_to(external_target)

    with _docker(DockerHarness()):
        assert cb.main(["backup"], root=root) == 0

    artifacts = _visible_artifacts(root)
    assert len(artifacts) == 1
    manifest = _read_manifest(artifacts[0])
    entries = manifest["entries"]
    assert isinstance(entries, list)
    assert all(
        not str(entry["path"]).startswith("data/cache")
        for entry in entries
    )

    # Symlinks outside data/cache must still fail closed.
    outside_link = root / "data" / "raw" / "files" / "escape-link.txt"
    outside_link.symlink_to(external_target)
    runtime = cb.load_runtime(cb.Layout(root))
    with _docker(DockerHarness()):
        with pytest.raises(cb.ManuscriptError, match=r"Symlink found in backup source:"):
            cb.command_backup(
                runtime,
                output_format="tar.gz",
                raw_components=["data"],
                replace=True,
            )


def test_backup_and_restore_include_client_db_and_auth_db(tmp_path: Path) -> None:
    from claire.store import auth_db, client_db

    root = tmp_path / "project"
    _write_layout(root, dev=False)
    _seed_storage(root)

    client_path = root / "data" / "client.db"
    client_conn = client_db.connect_client_db(client_path)
    try:
        client_conn.execute(
            "INSERT INTO client_meta (key, value) VALUES ('backup_marker', 'client-original')"
        )
        client_conn.commit()
    finally:
        client_conn.close()

    auth_path = root / "data" / "auth" / "auth.db"
    auth_conn = auth_db.connect_auth_db(auth_path)
    try:
        auth_conn.execute(
            "INSERT INTO meta (key, value) VALUES ('backup_marker', 'auth-original')"
        )
        auth_conn.commit()
    finally:
        auth_conn.close()

    with _docker(DockerHarness(running=("api-id", "worker-id"))):
        assert cb.main(["backup", "--format", "directory"], root=root) == 0

    artifacts = _visible_artifacts(root)
    assert len(artifacts) == 1
    manifest = _read_manifest(artifacts[0])
    entries = manifest["entries"]
    assert isinstance(entries, list)
    entry_paths = {
        str(entry["path"])
        for entry in entries
        if isinstance(entry, dict) and entry.get("type") == "file"
    }
    assert "data/client.db" in entry_paths
    assert "data/auth/auth.db" in entry_paths

    client_snapshot = _payload_file(artifacts[0], "data/client.db")
    auth_snapshot = _payload_file(artifacts[0], "data/auth/auth.db")
    assert cb._validate_sqlite_database(client_snapshot, meta_table="client_meta")["schema_version"] == client_db.CLIENT_SCHEMA_VERSION
    assert cb._validate_sqlite_database(auth_snapshot, meta_table="meta")["schema_version"] == auth_db.AUTH_DB_SCHEMA_VERSION

    client_path.unlink()
    auth_path.unlink()
    (root / "data" / "marker.txt").write_text("data-changed", encoding="utf-8")

    with _docker(DockerHarness(running=("api-id", "worker-id"))):
        assert cb.main(["restore", str(artifacts[0]), "--yes"], root=root) == 0

    assert (root / "data" / "marker.txt").read_text(encoding="utf-8") == "data-original"
    restored_client = client_db.connect_client_existing(client_path, readonly=True)
    try:
        assert restored_client.execute("SELECT value FROM client_meta WHERE key='backup_marker'").fetchone()[0] == "client-original"
        assert restored_client.execute("SELECT value FROM client_meta WHERE key='schema_version'").fetchone()[0] == str(client_db.CLIENT_SCHEMA_VERSION)
    finally:
        restored_client.close()

    restored_auth = auth_db.connect_auth_db(auth_path)
    try:
        assert restored_auth.execute("SELECT value FROM meta WHERE key='backup_marker'").fetchone()[0] == "auth-original"
        assert restored_auth.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(auth_db.AUTH_DB_SCHEMA_VERSION)
    finally:
        restored_auth.close()



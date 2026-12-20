"""End-to-end test of the sealed preparation scaffolds.

A clean process boots the real databases and the real ASGI app. No scaffold or registry module may load as a side effect, and the schema versions must stay at the baseline. Then a sealed operation fails closed and leaves the databases unchanged.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest

from claire.core.account_ingest_limit_prep import AccountIngestLimitService
from claire.core.sealed_prep import BASELINE_SCHEMAS, SealedPreparationError
from claire.ops.sealed_registry import EXPECTED_PREPARED_ITEMS, list_sealed_preparations
from claire.federation.fedify_phase3_prep import FedifyPhase3ContractService
from claire.store import auth_db, client_db
from claire.store import db as dbm
from claire.store.permalinks_prep import LegacyLinkMigrationPlanner

ROOT = Path(__file__).resolve().parents[1]

BOOT_SCRIPT = textwrap.dedent(
    """
    import json
    import sys
    from dataclasses import dataclass
    from pathlib import Path
    from types import SimpleNamespace

    import claire_bible.bootstrap
    from claire.api import server
    from claire.store import auth_db, client_db
    from claire.store import db as dbm

    claire_bible.bootstrap.configure(force=True)


    @dataclass
    class BootSettings:
        db_file: Path
        data_dir: Path
        environment: str = "development"
        public_url: str = "http://127.0.0.1:8765"
        cors_allowed_origins: str = ""
        fqdn: str = "127.0.0.1:8765"
        multi_theme: bool = True
        telemetry_retention_days: int = 30
        allow_private_networks: bool = False
        private_network_allowlist: str = ""


    data_dir = Path(sys.argv[1])
    settings = BootSettings(db_file=data_dir / "claire.db", data_dir=data_dir)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))

    claire = dbm.connect(settings.db_file)
    try:
        claire_version = dbm.stored_schema_version(claire)
    finally:
        claire.close()
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        client_version = client_db.stored_client_version(client)
    finally:
        client.close()
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    try:
        auth_version = int(auth.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
    finally:
        auth.close()
    loaded = sorted(name for name in sys.modules if name.endswith("_prep") or name.endswith("sealed_registry"))
    print(json.dumps({"app_created": app is not None, "claire": claire_version, "client": client_version, "auth": auth_version, "loaded": loaded}))
    """
)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_boot_does_not_load_sealed_modules_and_keeps_schema_versions(tmp_path: Path) -> None:
    env = {key: value for key, value in os.environ.items() if not key.startswith(("CLAIRE_", "CB_"))}
    env.update({"PYTHONPATH": str(ROOT / "src") + os.pathsep + str(ROOT), "CLAIRE_SECRET_KEY": "44" * 32, "CLAIRE_IGNORE_DOTENV": "1"})
    result = subprocess.run([sys.executable, "-c", BOOT_SCRIPT, str(tmp_path)], capture_output=True, text=True, env=env, cwd=tmp_path, timeout=180, check=False)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report["app_created"] is True
    assert report["loaded"] == []
    assert (report["claire"], report["client"], report["auth"]) == (BASELINE_SCHEMAS["claire_db"], BASELINE_SCHEMAS["client_db"], BASELINE_SCHEMAS["auth_db"])


def test_sealed_operations_fail_closed_without_changing_the_databases(tmp_path: Path) -> None:
    claire_path = tmp_path / "claire.db"
    conn = dbm.connect(claire_path)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    client_path = client_db.client_db_path(claire_path)
    client = client_db.connect_client_db(client_path)
    client.close()
    auth_path = auth_db.auth_db_path(tmp_path)
    auth = auth_db.connect_auth_db(auth_path)
    auth.close()

    paths = (claire_path, client_path, auth_path)
    before_files = sorted(path.name for path in tmp_path.rglob("*") if path.is_file())
    before_digests = {path: _digest(path) for path in paths}

    specs = list_sealed_preparations()
    assert len(specs) == 8
    assert {spec.item_number for spec in specs} == EXPECTED_PREPARED_ITEMS
    assert all(spec.sealed and spec.baseline_commit == "e4aa3d10" for spec in specs)

    operations: tuple[tuple[Callable[[], object], str], ...] = (
        (lambda: AccountIngestLimitService().get_account_policy(1), "PREP-3-DATA-STORE-DS3-ACCOUNT-LIMIT"),
        (lambda: AccountIngestLimitService().check_ingest_allowance(1, extraction_mode="client"), "PREP-3-DATA-STORE-DS3-ACCOUNT-LIMIT"),
        (lambda: FedifyPhase3ContractService().list_liked_collection(actor_public_id="x"), "PREP-5-FEDIFY-PHASE3-FN8"),
        (lambda: LegacyLinkMigrationPlanner().inventory_legacy_builders(), "PREP-1-PERMALINKS-A2-A3"),
    )
    for operation, feature_id in operations:
        with pytest.raises(SealedPreparationError) as exc_info:
            operation()
        assert exc_info.value.feature_id == feature_id

    assert sorted(path.name for path in tmp_path.rglob("*") if path.is_file()) == before_files
    assert {path: _digest(path) for path in paths} == before_digests

    reopened = dbm.connect(claire_path)
    try:
        assert dbm.stored_schema_version(reopened) == BASELINE_SCHEMAS["claire_db"]
    finally:
        reopened.close()

"""Support Bundle 생성, zstd 압축, 공유 링크 문서 추적, 6시간 자동 파기 및 API/CLI 테스트."""

from __future__ import annotations

import hashlib
import io
import json
import re
import sqlite3
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from compression import zstd
from starlette.testclient import TestClient

from claire.api import server
from claire.cli import build_parser
from claire.ontology.base import Document, Entity, Relation
from claire.store import db as dbm
from claire.store.telemetry import (
    DEFAULT_TELEMETRY_RETENTION_DAYS,
    connect_telemetry,
    record_telemetry,
)
from claire.ops.support_bundle import (
    DEFAULT_SUPPORT_BUNDLE_DAYS,
    SUPPORT_BUNDLE_TTL_SECONDS,
    SupportBundleInfo,
    create_support_bundle,
    get_support_bundle,
    list_active_support_bundles,
    max_support_bundle_days,
    purge_expired_bundles,
    sanitize_sensitive_data,
    support_bundle_period_options,
    validate_bundle_days,
)
from tests.auth_helpers import bearer_headers


@dataclass
class StubSettings:
    db_file: Path
    data_dir: Path
    environment: str = "development"
    public_url: str = "http://127.0.0.1:8765"
    cors_allowed_origins: str = ""
    telemetry_retention_days: int = 30
    inject_host: str = "127.0.0.1"
    inject_port: int = 8765
    provider: str = "mock"
    log_dir: Path | None = None

    @property
    def effective_provider(self) -> str:
        return "mock"

    def model_dump(self) -> dict[str, Any]:
        return {
            "environment": self.environment,
            "public_url": self.public_url,
            "telemetry_retention_days": self.telemetry_retention_days,
            "secret_api_key": "super_secret_12345",
        }


def _seed_db(db_path: Path) -> None:
    conn = dbm.connect(db_path)
    dbm.init_db(conn)
    doc = Document(
        id="doc_test_123",
        url="https://example.com/ai/article",
        canonical_url="https://example.com/ai/article",
        title="AI Evaluation Article",
        raw_text="Detailed analysis of AI benchmarks and evaluation methodologies.",
        summary="A summary of AI benchmarks.",
        source_type="web",
        content_hash="hash_ai_123",
    )
    dbm.insert_document(conn, doc)

    # Seed Knowledge Graph entities and relation linked to doc_test_123
    e1 = Entity(
        id="ent_ai_bench",
        type="Concept",
        name="AI Benchmark",
        sources=["doc_test_123"],
    )
    e2 = Entity(
        id="ent_eval_method",
        type="Concept",
        name="Evaluation Methodology",
        sources=["doc_test_123"],
    )
    dbm.upsert_entity(conn, e1)
    dbm.upsert_entity(conn, e2)

    rel = Relation(
        id="rel_bench_eval",
        type="relates_to",
        source_id="ent_ai_bench",
        target_id="ent_eval_method",
        sources=["doc_test_123"],
    )
    dbm.upsert_relation(conn, rel)

    dbm.log_proposal(
        conn,
        kind="entity_type",
        proposed="BenchmarkSuite",
        context="AI Evaluation Suite context",
        document_id="doc_test_123",
    )

    now = time.time()
    conn.execute(
        """
        INSERT INTO raw_inbox (received_at, source, kind, payload, document_id, status, attempts, error)
        VALUES (?, 'test', 'url', ?, ?, 'done', 0, NULL)
        """,
        (now, doc.url, doc.id),
    )
    conn.execute(
        """
        INSERT INTO raw_inbox (received_at, source, kind, payload, document_id, status, attempts, error)
        VALUES (?, 'test', 'url', 'https://example.com/failed', 'doc_err_999', 'error', 3, 'Timeout fetching page')
        """,
        (now,),
    )
    conn.commit()
    conn.close()


def _seed_telemetry(data_dir: Path) -> None:
    record_telemetry(
        data_dir,
        document_id="doc_test_123",
        provider="antigravity",
        model="gemini-3.7-flash",
        call_type="extract_json",
        exit_code=0,
        duration_ms=450,
        status="SUCCESS",
        google_block_reason="NONE",
        summary_verdict="REAL_LLM",
    )
    record_telemetry(
        data_dir,
        document_id="doc_err_999",
        provider="antigravity",
        model="gemini-3.7-flash",
        call_type="extract_json",
        exit_code=1,
        duration_ms=120,
        status="BLOCKED",
        google_block_reason="RECITATION",
        summary_verdict="RAW_SLICE_200",
        error_message="Recitation check triggered",
    )


def test_support_bundle_default_days_and_retention_boundary():
    assert DEFAULT_SUPPORT_BUNDLE_DAYS == 1
    assert max_support_bundle_days(None) == DEFAULT_TELEMETRY_RETENTION_DAYS
    assert support_bundle_period_options(30) == (1, 3, 7, 14, 30)
    assert support_bundle_period_options(14) == (1, 3, 7, 14)
    assert support_bundle_period_options(10) == (1, 3, 7, 10)
    assert support_bundle_period_options(1) == (1,)
    assert validate_bundle_days(1) == 1
    assert validate_bundle_days(14, max_retention_days=14) == 14
    assert validate_bundle_days(30, max_retention_days=30) == 30

    with pytest.raises(ValueError, match="cannot exceed telemetry retention limit"):
        validate_bundle_days(31, max_retention_days=30)

    with pytest.raises(ValueError, match="at least 1"):
        validate_bundle_days(0)

    with pytest.raises(ValueError, match="at least 1"):
        validate_bundle_days(-5)


def test_support_bundle_sensitive_data_sanitization():
    raw = {
        "inject_token": "secret_token_val",
        "api_key": "my_gemini_key",
        "password": "db_password",
        "nested": {
            "auth_bearer": "Bearer eyJhbGciOi...",
            "normal_field": "public_data",
        },
        "items": ["safe_string", "Bearer secret_jwt_token_here"],
        "author": "이보미 선임연구위원",
        "authors": ["이보미", "홍길동"],
        "authority": "KIF",
        "key_claims": ["세그먼트 개편 필요성", "일본 금융시장 시사점"],
        "tokens": 4200,
        "prompt_tokens": 3000,
        "completion_tokens": 1200,
        "title": "코스닥시장 세그먼트 개편",
    }
    sanitized = sanitize_sensitive_data(raw)
    assert sanitized["inject_token"] == "***REDACTED***"
    assert sanitized["api_key"] == "***REDACTED***"
    assert sanitized["password"] == "***REDACTED***"
    assert sanitized["nested"]["auth_bearer"] == "***REDACTED***"
    assert sanitized["nested"]["normal_field"] == "public_data"
    assert sanitized["items"][0] == "safe_string"
    assert sanitized["items"][1] == "Bearer ***REDACTED***"
    # Document and telemetry safe keys must NOT be redacted
    assert sanitized["author"] == "이보미 선임연구위원"
    assert sanitized["authors"] == ["이보미", "홍길동"]
    assert sanitized["authority"] == "KIF"
    assert sanitized["key_claims"] == ["세그먼트 개편 필요성", "일본 금융시장 시사점"]
    assert sanitized["tokens"] == 4200
    assert sanitized["prompt_tokens"] == 3000
    assert sanitized["completion_tokens"] == 1200
    assert sanitized["title"] == "코스닥시장 세그먼트 개편"


def test_support_bundle_creation_and_zstd_archive(tmp_path: Path):
    s = StubSettings(db_file=tmp_path / "claire.db", data_dir=tmp_path, log_dir=tmp_path / "var-log")
    _seed_db(s.db_file)
    _seed_telemetry(s.data_dir)

    logs_dir = tmp_path / "var-log" / "claire"
    logs_dir.mkdir(parents=True, exist_ok=True)
    (logs_dir / "telegram.log").write_text("2026-09-10T12:00:00.000Z INFO  [claire.telegram] Telegram bot started\n")
    (logs_dir / "worker.log").write_text("2026-09-10T12:00:00.000Z INFO  [claire.worker] worker run ok\n")

    # 기본 1일 번들 생성
    info = create_support_bundle(s, days=1)
    assert info.days_covered == 1
    assert info.filepath.is_file()
    assert info.filepath.suffix == ".zst"
    assert info.size_bytes > 0
    assert info.expires_at - info.created_at == SUPPORT_BUNDLE_TTL_SECONDS
    assert info.download_url.endswith(f"/support/bundle/{info.token}")
    assert info.token.startswith("sb3_")
    api_info = SupportBundleInfo.from_dict(info.to_dict())
    assert api_info.bundle_id == info.bundle_id
    assert api_info.token == info.token
    assert api_info.filepath == info.filepath
    # The TR1 text has milliseconds.
    assert api_info.created_at == pytest.approx(info.created_at, abs=1e-3)
    assert api_info.expires_at == pytest.approx(info.expires_at, abs=1e-3)

    # zstd 압축 해제 및 tar 파일 내용 검증
    decompressed_data = zstd.decompress(info.filepath.read_bytes())
    tar = tarfile.open(fileobj=io.BytesIO(decompressed_data), mode="r:")
    names = tar.getnames()

    # 필수 파일 존재 검증
    assert any(n.endswith("manifest.json") for n in names)
    assert any(n.endswith("diagnostics/system.json") for n in names)
    assert any(n.endswith("diagnostics/config_sanitized.json") for n in names)
    assert any(n.endswith("diagnostics/storage.json") for n in names)
    assert any(n.endswith("telemetry/telemetry_records.jsonl") for n in names)
    assert any(n.endswith("telemetry/telemetry_stats.json") for n in names)
    assert any(n.endswith("pipeline/health.json") for n in names)
    assert any(n.endswith("pipeline/inbox_summary.json") for n in names)
    assert any(n.endswith("pipeline/failed_items.json") for n in names)
    assert any(n.endswith("pipeline/shares_index.json") for n in names)
    assert any(n.endswith("pipeline/db_integrity.json") for n in names)
    assert any(n.endswith("pipeline/active_ingest.json") for n in names)
    assert any(n.endswith("logs/claire/telegram.log") for n in names)
    assert any(n.endswith("logs/claire/worker.log") for n in names)

    # Manifest 내용 파싱
    manifest_name = [n for n in names if n.endswith("manifest.json")][0]
    manifest_data = json.loads(tar.extractfile(manifest_name).read().decode("utf-8"))
    assert manifest_data["bundle_id"] == info.bundle_id
    assert manifest_data["bundle_format_version"] == 3
    assert manifest_data["ttl_hours"] == 6.0
    assert manifest_data["days_covered"] == 1
    assert "token" not in manifest_data
    assert "build" in manifest_data
    assert "active_ingest" in manifest_data
    assert manifest_data["active_ingest"]["active"] is False
    assert manifest_data["build"]["schema_version"] == dbm.SCHEMA_VERSION
    assert manifest_data["build"]["schema_lineage"] == dbm.SCHEMA_LINEAGE
    # Each time text of the manifest is the TR1 text (UTC with "Z" and milliseconds).
    for key in ("created_at", "expires_at", "cutoff_timestamp"):
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", manifest_data[key]), key
    assert info.to_dict()["expires_at"].endswith("Z")

    # Sanitized config 검증
    config_name = [n for n in names if n.endswith("config_sanitized.json")][0]
    config_data = json.loads(tar.extractfile(config_name).read().decode("utf-8"))
    assert config_data["secret_api_key"] == "***REDACTED***"

    # Storage 진단은 실제 해석 경로, 파일 identity, DB 후보를 내용 없이 기록한다.
    storage_name = [n for n in names if n.endswith("diagnostics/storage.json")][0]
    storage_data = json.loads(tar.extractfile(storage_name).read().decode("utf-8"))
    configured_db = storage_data["paths"]["configured_db"]
    assert configured_db["exists"] is True
    assert configured_db["resolved_path"] == str(s.db_file.resolve())
    assert configured_db["device"] is not None
    assert configured_db["inode"] is not None
    assert any(
        candidate.get("resolved_path") == str(s.db_file.resolve())
        and candidate.get("sqlite", {}).get("counts", {}).get("documents") == 1
        for candidate in storage_data["storage_candidates"]
    )

    # 다운로드 sidecar에는 원문 토큰이 없고 소유자만 읽을 수 있다.
    token_hash = hashlib.sha256(info.token.encode("utf-8")).hexdigest()
    sidecar = s.data_dir / "support_bundles" / ".registry" / f"{token_hash}.json"
    assert sidecar.is_file()
    assert info.token not in sidecar.read_text(encoding="utf-8")
    assert sidecar.stat().st_mode & 0o777 == 0o600

    # Telemetry records 검증
    records_name = [n for n in names if n.endswith("telemetry_records.jsonl")][0]
    rec_lines = tar.extractfile(records_name).read().decode("utf-8").strip().splitlines()
    assert len(rec_lines) >= 2


def test_support_bundle_share_link_tracking(tmp_path: Path):
    s = StubSettings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    _seed_db(s.db_file)
    _seed_telemetry(s.data_dir)

    # 공유 링크 토큰 생성
    conn = dbm.connect(s.db_file)
    share_token = dbm.create_doc_share(conn, "doc_test_123")
    conn.close()
    assert share_token and len(share_token) == 16

    # 1. 공유 링크 URL로 번들 생성 (/p?s=token)
    share_url = f"https://example.com/p?s={share_token}"
    info = create_support_bundle(s, days=1, target=share_url)
    assert info.target_doc_id == "doc_test_123"
    assert info.target_matched_by == "share_token"

    # 번들 아카이브 내 tracked_document 검증
    decompressed_data = zstd.decompress(info.filepath.read_bytes())
    tar = tarfile.open(fileobj=io.BytesIO(decompressed_data), mode="r:")
    names = tar.getnames()

    assert any(n.endswith("tracked_document/target_resolution.json") for n in names)
    assert any(n.endswith("tracked_document/document_detail.json") for n in names)
    assert any(n.endswith("tracked_document/extractions.json") for n in names)
    assert any(n.endswith("tracked_document/graph_fragment.json") for n in names)
    assert any(n.endswith("tracked_document/inbox_record.json") for n in names)
    assert any(n.endswith("tracked_document/telemetry_history.jsonl") for n in names)

    res_name = [n for n in names if n.endswith("tracked_document/target_resolution.json")][0]
    res_data = json.loads(tar.extractfile(res_name).read().decode("utf-8"))
    assert res_data["document_id"] == "doc_test_123"
    assert res_data["matched_by"] == "share_token"
    assert res_data["is_from_share_token"] is True
    assert "latest_summary" in res_data

    doc_detail_name = [n for n in names if n.endswith("tracked_document/document_detail.json")][0]
    doc_detail_data = json.loads(tar.extractfile(doc_detail_name).read().decode("utf-8"))
    assert "extractions" in doc_detail_data
    assert "latest_summary" in doc_detail_data
    assert "graph_stats" in doc_detail_data
    assert doc_detail_data["graph_stats"]["entities_count"] == 2
    assert doc_detail_data["graph_stats"]["relations_count"] == 1
    assert doc_detail_data["graph_stats"]["proposals_count"] == 1

    graph_name = [n for n in names if n.endswith("tracked_document/graph_fragment.json")][0]
    graph_data = json.loads(tar.extractfile(graph_name).read().decode("utf-8"))
    assert graph_data["document_id"] == "doc_test_123"
    assert graph_data["entities_count"] == 2
    assert graph_data["relations_count"] == 1
    assert graph_data["proposals_count"] == 1
    assert any(e["id"] == "ent_ai_bench" for e in graph_data["entities"])
    assert any(r["id"] == "rel_bench_eval" for r in graph_data["relations"])
    assert any(p["proposed"] == "BenchmarkSuite" for p in graph_data["proposals"])

    # 2. shares_index.json에 생성된 공유 링크가 인덱싱되어 있는지 확인
    shares_name = [n for n in names if n.endswith("pipeline/shares_index.json")][0]
    shares_data = json.loads(tar.extractfile(shares_name).read().decode("utf-8"))
    tracked_share = next(item for item in shares_data if item["document_id"] == "doc_test_123")
    assert tracked_share["token"] == "***REDACTED***"
    assert len(tracked_share["token_sha256"]) == 64


def test_support_bundle_remains_downloadable_when_db_registration_fails(
    tmp_path: Path, monkeypatch
):
    s = StubSettings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    _seed_db(s.db_file)

    def fail_registration(*_args, **_kwargs):
        raise sqlite3.OperationalError("telemetry registry unavailable")

    monkeypatch.setattr(
        "claire.ops.support_bundle.register_support_bundle", fail_registration
    )
    info = create_support_bundle(s)

    record = get_support_bundle(s.data_dir, info.token)
    assert record is not None
    assert record["bundle_id"] == info.bundle_id
    assert Path(record["filepath"]).is_file()


def test_support_bundle_does_not_return_unverified_download(
    tmp_path: Path, monkeypatch
):
    s = StubSettings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    _seed_db(s.db_file)
    monkeypatch.setattr("claire.ops.support_bundle.get_support_bundle", lambda *_a, **_k: None)

    with pytest.raises(RuntimeError, match="failed verification"):
        create_support_bundle(s)

    assert not list((tmp_path / "support_bundles").glob("*.tar.zst"))


def test_support_bundle_tracks_failed_url_without_document(tmp_path: Path):
    s = StubSettings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    failed_url = "https://example.com/entry/3287?token=private"
    inbox_id = dbm.log_inbox(conn, source="test", payload=failed_url, kind="url")
    dbm.update_inbox(conn, inbox_id, status="error", error="blocked by challenge")
    conn.close()

    info = create_support_bundle(s, target=failed_url)
    assert info.target_doc_id is None
    assert info.target_matched_by == "raw_inbox"
    assert info.target_resolution_status == "failed_inbox"

    data = zstd.decompress(info.filepath.read_bytes())
    tar = tarfile.open(fileobj=io.BytesIO(data), mode="r:")
    files = {name: tar.extractfile(name).read() for name in tar.getnames() if tar.getmember(name).isfile()}
    resolution_name = next(name for name in files if name.endswith("target_resolution.json"))
    resolution = json.loads(files[resolution_name])
    assert resolution["resolution_status"] == "failed_inbox"
    assert resolution["requested_target"].endswith("token=***REDACTED***")
    inbox_name = next(name for name in files if name.endswith("inbox_records.jsonl"))
    inbox_rows = [json.loads(line) for line in files[inbox_name].decode().splitlines()]
    assert [row["id"] for row in inbox_rows] == [inbox_id]
    assert inbox_rows[0]["error"] == "blocked by challenge"
    manifest_name = next(name for name in files if name.endswith("manifest.json"))
    manifest = json.loads(files[manifest_name])
    assert manifest["target"]["requested_target"].endswith("token=***REDACTED***")


def test_support_bundle_uses_embedded_build_commit(tmp_path: Path, monkeypatch):
    s = StubSettings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    _seed_db(s.db_file)
    revision = "a" * 40
    monkeypatch.setenv("CLAIRE_BUILD_COMMIT", revision)

    info = create_support_bundle(s)
    data = zstd.decompress(info.filepath.read_bytes())
    tar = tarfile.open(fileobj=io.BytesIO(data), mode="r:")
    manifest_name = next(name for name in tar.getnames() if name.endswith("manifest.json"))
    manifest = json.loads(tar.extractfile(manifest_name).read())
    assert manifest["git_commit"] == revision
    assert manifest["build"]["revision_source"] == "build_arg"


def test_support_bundle_does_not_select_first_ambiguous_url(tmp_path: Path):
    s = StubSettings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    url = "https://example.com/entry/shared"
    for doc_id in ("doc_a", "doc_b"):
        dbm.insert_document(
            conn,
            Document(
                id=doc_id,
                url=url,
                canonical_url=url,
                title=doc_id,
                raw_text="본문 " * 200,
                content_hash=f"hash_{doc_id}",
            ),
        )
    conn.close()

    info = create_support_bundle(s, target=url)
    assert info.target_doc_id is None
    assert info.target_resolution_status == "ambiguous"


def test_support_bundle_auto_purge_after_6_hours(tmp_path: Path):
    s = StubSettings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    _seed_db(s.db_file)

    now = time.time()
    info = create_support_bundle(s, days=1, now_epoch=now)
    assert info.filepath.is_file()
    sidecar = (
        s.data_dir
        / "support_bundles"
        / ".registry"
        / f"{hashlib.sha256(info.token.encode('utf-8')).hexdigest()}.json"
    )
    assert sidecar.is_file()

    # 현재 시점에서는 활성 상태로 조회됨
    active = list_active_support_bundles(s.data_dir, now_epoch=now)
    assert len(active) == 1
    assert active[0]["bundle_id"] == info.bundle_id

    bundle = get_support_bundle(s.data_dir, info.token, now_epoch=now)
    assert bundle is not None

    # 5시간 59분 경과: 아직 만료되지 않음
    almost_expired = now + (SUPPORT_BUNDLE_TTL_SECONDS - 60)
    assert get_support_bundle(s.data_dir, info.token, now_epoch=almost_expired) is not None
    assert info.filepath.is_file()

    # 6시간 1초 경과: 만료 시점 도달
    expired_time = now + SUPPORT_BUNDLE_TTL_SECONDS + 1
    # get_support_bundle 호출 시 만료를 감지하고 파일을 자동 파기함
    purged_bundle = get_support_bundle(s.data_dir, info.token, now_epoch=expired_time)
    assert purged_bundle is None
    assert not info.filepath.is_file()
    assert not sidecar.exists()

    # active 목록에서도 제거됨
    active_after = list_active_support_bundles(s.data_dir, now_epoch=expired_time)
    assert len(active_after) == 0

    # purge_expired_bundles 직접 호출 테스트
    info2 = create_support_bundle(s, days=1, now_epoch=now)
    assert info2.filepath.is_file()
    purged_count = purge_expired_bundles(s.data_dir, now_epoch=now + SUPPORT_BUNDLE_TTL_SECONDS + 10)
    assert purged_count >= 1
    assert not info2.filepath.is_file()


def test_support_bundle_api_endpoints(tmp_path: Path):
    s = StubSettings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    _seed_db(s.db_file)
    _seed_telemetry(s.data_dir)
    owner_headers = bearer_headers(s.db_file, account_id=1, scope="owner")

    app = server.create_app(s)
    with TestClient(app, base_url=s.public_url) as client:
        # 1. Retired POST /support/bundle returns 404; /api/support/bundles without auth also returns 404
        assert client.post("/support/bundle", json={"days": 1}).status_code == 404
        assert client.post("/support/bundle", headers=owner_headers, json={"days": 1}).status_code == 404
        assert client.post("/api/support/bundles", json={"scope": "server", "days": 1}).status_code == 404

        # 2. 정상 생성 POST /api/support/bundles (Owner 헤더)
        res = client.post("/api/support/bundles", headers=owner_headers, json={"scope": "server", "days": 1})
        assert res.status_code == 200, res.text
        data = res.json()["bundle"]
        assert "bundle_id" in data
        assert "link" in data
        token = str(data["link"]).rsplit("/", 1)[-1]

        # telemetry.db의 단일 레코드가 유실되어도 SHA-256 sidecar로 다운로드한다.
        telemetry_conn = connect_telemetry(s.data_dir / "telemetry.db")
        telemetry_conn.execute(
            "DELETE FROM support_bundles WHERE bundle_id = ?", (data["bundle_id"],)
        )
        telemetry_conn.commit()
        telemetry_conn.close()

        # 3. 보관 기한 초과 days 요청 -> 400 Bad Request
        res = client.post("/api/support/bundles", headers=owner_headers, json={"scope": "server", "days": 40})
        assert res.status_code == 400
        assert res.json()["error"] == "invalid_days"

        # 4. GET /support/bundle/{token} 정상 다운로드 (Public/Token 기반)
        res = client.get(f"/support/bundle/{token}")
        assert res.status_code == 200
        assert res.headers["content-type"] == "application/zstd"
        assert "attachment; filename=" in res.headers["content-disposition"]
        assert len(res.content) > 0

        # 5. 잘못된 토큰 -> 404
        res = client.get("/support/bundle/non_existent_token_123456789")
        assert res.status_code == 404

        # 6. 토큰 누락 -> 404
        res = client.get("/support/bundle")
        assert res.status_code == 404


def test_support_bundle_cli(tmp_path: Path, monkeypatch, capsys):
    db_file = tmp_path / "claire.db"
    _seed_db(db_file)
    _seed_telemetry(tmp_path)

    monkeypatch.setenv("CLAIRE_DB_PATH", str(db_file))
    monkeypatch.setenv("CLAIRE_DATA_DIR", str(tmp_path))

    parser = build_parser()

    # 1. 번들 생성 CLI
    args = parser.parse_args(["support-bundle", "--days", "1"])
    ret = args.func(args)
    assert ret == 0
    out = capsys.readouterr().out
    assert "Support bundle is ready" in out
    assert "(zstd)" in out

    # 2. 번들 목록 조회 CLI
    args_list = parser.parse_args(["support-bundle", "--list"])
    ret = args_list.func(args_list)
    assert ret == 0
    out_list = capsys.readouterr().out
    assert "Bundle ID" in out_list

    # 3. 보관 기한 초과 CLI (days=35) -> 에러 코드 2
    args_invalid = parser.parse_args(["support-bundle", "--days", "35"])
    ret = args_invalid.func(args_invalid)
    assert ret == 2
    err_out = capsys.readouterr().err
    assert "cannot exceed telemetry retention limit" in err_out

    # 4. 파기 CLI
    args_purge = parser.parse_args(["support-bundle", "--purge"])
    ret = args_purge.func(args_purge)
    assert ret == 0
    out_purge = capsys.readouterr().out
    assert "are deleted" in out_purge


def test_support_bundle_mcp_artifacts(tmp_path: Path):
    """Support Bundle에 MCP 팩트 엔지니어링 아티팩트(mcp.json, oauth_summary.json, mcp_records, mcp_stats)가 정상 수집되는지 검증."""
    from claire.store.telemetry import record_mcp_telemetry

    db_file = tmp_path / "claire.db"
    _seed_db(db_file)
    _seed_telemetry(tmp_path)

    # 1. OAuth 클라이언트 및 토큰 데이터 시딩
    conn = dbm.connect_existing(db_file)
    try:
        conn.execute(
            """
            INSERT INTO oauth_clients (client_id, client_secret, client_name, redirect_uris, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            ("claire_mcp_client_1", "super_secret_client_key", "Gemini Test Client", '["https://gemini.google.com/callback"]', time.time()),
        )
        conn.execute(
            """
            INSERT INTO oauth_tokens (token, refresh_token, client_id, scope, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("secret_bearer_token_xyz_999", "secret_refresh_token_abc_111", "claire_mcp_client_1", "readonly", time.time(), time.time() + 3600),
        )
        conn.execute(
            """
            INSERT INTO oauth_auth_requests (nonce, client_id, redirect_uri, code_challenge, code_challenge_method, scope, approved, code, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("secret_nonce_xyz_777", "claire_mcp_client_1", "https://gemini.google.com/callback", "chall", "S256", "readonly", 0, None, time.time(), time.time() + 600),
        )
        conn.commit()
    finally:
        conn.close()

    # 2. MCP 텔레메트리 시딩
    record_mcp_telemetry(
        tmp_path,
        client_id="claire_mcp_client_1",
        call_type="tool_call",
        tool_name="search",
        duration_ms=15,
        status="SUCCESS",
        response_bytes=1024,
    )
    record_mcp_telemetry(
        tmp_path,
        client_id="claire_mcp_client_1",
        call_type="tool_call",
        tool_name="neighbors",
        duration_ms=35,
        status="SUCCESS",
        response_bytes=2048,
    )
    record_mcp_telemetry(
        tmp_path,
        client_id="unknown",
        call_type="http_mcp",
        tool_name=None,
        duration_ms=2,
        status="UNAUTHORIZED",
        error_code=401,
        error_message="HTTP 401",
        response_bytes=45,
    )

    # 3. 더미 api.log 파일 생성
    logs_dir = tmp_path / "var-log" / "claire"
    logs_dir.mkdir(parents=True, exist_ok=True)
    api_log = logs_dir / "api.log"
    api_log.write_text("2026-09-22T23:00:00.000Z INFO  [claire.api] POST /mcp 200\n", encoding="utf-8")

    settings = StubSettings(db_file=db_file, data_dir=tmp_path, log_dir=tmp_path / "var-log")
    bundle_info = create_support_bundle(settings, days=1)

    # 4. 생성된 아카이브 검증
    archive_path = Path(bundle_info.filepath)
    assert archive_path.is_file()

    decompressed_data = zstd.decompress(archive_path.read_bytes())
    tar = tarfile.open(fileobj=io.BytesIO(decompressed_data), mode="r:")
    names = tar.getnames()
    root = f"support_bundle_{bundle_info.bundle_id[-8:]}"

    assert f"{root}/diagnostics/mcp.json" in names
    assert f"{root}/pipeline/oauth_summary.json" in names
    assert f"{root}/logs/claire/api.log" in names
    assert f"{root}/telemetry/mcp_records.jsonl" in names
    assert f"{root}/telemetry/mcp_stats.json" in names

    def _read_json(name: str) -> dict:
        f = tar.extractfile(name)
        assert f is not None
        return json.loads(f.read().decode("utf-8"))

    # 5. diagnostics/mcp.json 내용 검증
    mcp_diag = _read_json(f"{root}/diagnostics/mcp.json")
    assert mcp_diag["mcp_runtime"]["transport"] == "streamable_http"
    assert mcp_diag["mcp_runtime"]["endpoint_path"] == "/mcp"
    assert mcp_diag["oauth_config"]["authorization_servers"] == ["http://127.0.0.1:8765"]
    assert mcp_diag["oauth_config"]["authorization_server_metadata"] == "http://127.0.0.1:8765/.well-known/oauth-authorization-server"
    assert len(mcp_diag["tools_registered"]) == 36
    tool_names = {t["name"] for t in mcp_diag["tools_registered"]}
    assert {"case_synthesis_get", "case_synthesis_submit", "case_events_poll", "case_events_ack"} <= tool_names
    assert {"contrib_candidates", "contrib_submit"} <= tool_names
    assert {"extract_stage", "extract_queue", "extract_claim", "extract_release", "extract_spec", "extract_read", "extract_submit"} <= tool_names
    assert {"kb_list", "kb_overview", "entity_search", "graph_neighbors"} <= tool_names

    # 6. pipeline/oauth_summary.json 내용 검증 (토큰 원문 절대 미포함, SHA-256 앞 8자리 확인)
    oauth_sum = _read_json(f"{root}/pipeline/oauth_summary.json")
    assert oauth_sum["summary"]["total_registered_clients"] == 1
    assert oauth_sum["summary"]["active_tokens_count"] == 1
    assert oauth_sum["summary"]["expired_tokens_count"] == 0
    assert oauth_sum["clients"][0]["client_name"] == "Gemini Test Client"

    expected_sha_prefix = hashlib.sha256("secret_bearer_token_xyz_999".encode("utf-8")).hexdigest()[:8]
    assert oauth_sum["token_inventory"][0]["token_sha256_prefix"] == expected_sha_prefix
    assert oauth_sum["summary"]["revoked_tokens_count"] == 0

    assert "auth_requests" in oauth_sum
    assert len(oauth_sum["auth_requests"]) == 1
    assert oauth_sum["auth_requests"][0]["client_id"] == "claire_mcp_client_1"
    assert oauth_sum["auth_requests"][0]["approved"] is False
    expected_nonce_sha = hashlib.sha256("secret_nonce_xyz_777".encode("utf-8")).hexdigest()[:8]
    assert oauth_sum["auth_requests"][0]["nonce_sha256_prefix"] == expected_nonce_sha

    # 원문 비밀 자격증명이 노출되지 않았는지 확인
    dumped_oauth_json = json.dumps(oauth_sum)
    assert "secret_bearer_token_xyz_999" not in dumped_oauth_json
    assert "super_secret_client_key" not in dumped_oauth_json
    assert "secret_refresh_token_abc_111" not in dumped_oauth_json
    assert "secret_nonce_xyz_777" not in dumped_oauth_json

    # 7. pipeline/db_integrity.json의 counts에 OAuth 테이블 포함 확인
    db_integ = _read_json(f"{root}/pipeline/db_integrity.json")
    counts = db_integ["counts"]
    assert "oauth_clients" in counts
    assert "oauth_tokens" in counts
    assert counts["oauth_clients"] >= 1
    assert counts["oauth_tokens"] >= 1

    # 8. telemetry/mcp_stats.json 내용 검증
    mcp_stats = _read_json(f"{root}/telemetry/mcp_stats.json")
    assert mcp_stats["total_calls"] == 3
    assert mcp_stats["success_calls"] == 2
    assert mcp_stats["failed_calls"] == 1
    assert mcp_stats["calls_by_tool"]["search"] == 1
    assert mcp_stats["calls_by_tool"]["neighbors"] == 1
    assert mcp_stats["errors_by_type"]["UNAUTHORIZED"] == 1

    # 9. telemetry/mcp_records.jsonl 내용 검증
    f_rec = tar.extractfile(f"{root}/telemetry/mcp_records.jsonl")
    assert f_rec is not None
    found_lines = f_rec.read().decode("utf-8").splitlines()
    assert len(found_lines) == 3


def test_support_bundle_includes_active_ingest_snapshot(tmp_path: Path):
    from claire.ingest.active import set_active_ingest, update_active_ingest

    s = StubSettings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    _seed_db(s.db_file)

    set_active_ingest(
        s.data_dir,
        payload="https://example.com/test-article",
        title="Active Running Ingestion",
    )
    update_active_ingest(
        s.data_dir,
        stage="extract_ontology",
        msg="Extracting entities and relations...",
        counts={"entities_created": 7, "entities_linked": 2, "relations_added": 1},
    )

    info = create_support_bundle(s)
    decompressed = zstd.decompress(info.filepath.read_bytes())
    tar = tarfile.open(fileobj=io.BytesIO(decompressed), mode="r:")
    names = tar.getnames()

    active_name = next(n for n in names if n.endswith("pipeline/active_ingest.json"))
    active_data = json.loads(tar.extractfile(active_name).read().decode("utf-8"))
    assert active_data["active"] is True
    assert active_data["stage"] == "extract_ontology"
    assert active_data["title"] == "Active Running Ingestion"
    assert active_data["msg"] == "Extracting entities and relations..."
    assert "heatmap_matrix" not in active_data
    assert active_data["counts"] == {"entities_created": 7, "entities_linked": 2, "relations_added": 1}
    assert active_data["file_present"] is True

    manifest_name = next(n for n in names if n.endswith("manifest.json"))
    manifest = json.loads(tar.extractfile(manifest_name).read().decode("utf-8"))
    assert manifest["active_ingest"]["active"] is True
    assert manifest["active_ingest"]["stage"] == "extract_ontology"
    assert manifest["active_ingest"]["file_present"] is True


def test_support_bundle_uses_embedded_build_commit_file(tmp_path: Path, monkeypatch):
    import subprocess as sp

    s = StubSettings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    _seed_db(s.db_file)

    monkeypatch.delenv("CLAIRE_BUILD_COMMIT", raising=False)

    def mock_run(cmd, *args, **kwargs):
        return sp.CompletedProcess(cmd, returncode=127, stdout="", stderr="git: command not found")

    monkeypatch.setattr(sp, "run", mock_run)

    # ROOT에 .git_commit 파일 임베딩
    commit_hash = "c0ffee1234567890abcdef1234567890abcdef12"
    (tmp_path / ".git_commit").write_text(commit_hash + "\n", encoding="utf-8")
    monkeypatch.setattr("claire.ops.support_bundle.ROOT", tmp_path)

    info = create_support_bundle(s)
    decompressed = zstd.decompress(info.filepath.read_bytes())
    tar = tarfile.open(fileobj=io.BytesIO(decompressed), mode="r:")
    names = tar.getnames()

    manifest_name = next(n for n in names if n.endswith("manifest.json"))
    manifest = json.loads(tar.extractfile(manifest_name).read().decode("utf-8"))
    assert manifest["git_commit"] == commit_hash
    assert manifest["build"]["revision_source"] == "embedded"

    build_name = next(n for n in names if n.endswith("diagnostics/build.json"))
    build_data = json.loads(tar.extractfile(build_name).read().decode("utf-8"))
    assert build_data["git_commit"] == commit_hash
    assert build_data["revision_source"] == "embedded"


def test_support_bundle_no_false_positive_for_multitheme_database(tmp_path: Path):
    s = StubSettings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    _seed_db(s.db_file)

    theme1_dir = tmp_path / "themes" / "1"
    theme1_dir.mkdir(parents=True, exist_ok=True)
    theme1_db = theme1_dir / "claire.db"
    _seed_db(theme1_db)

    # The knowledge base rows of claire.db name both files (themes.json is retired, v27).
    conn = dbm.connect(s.db_file)
    conn.execute("UPDATE knowledge_bases SET db_path=? WHERE id=0", (str(s.db_file),))
    conn.execute("INSERT OR REPLACE INTO knowledge_bases (id, seq, label, db_path, is_personal, is_public, knowledge_type, created_by_account_id, created_at, updated_at, account_id) VALUES (1, 1, 'Theme 1', ?, 0, 1, 'real', 1, 1, 1, NULL)", (str(theme1_db),))
    conn.commit()
    conn.close()

    info = create_support_bundle(s)
    decompressed = zstd.decompress(info.filepath.read_bytes())
    tar = tarfile.open(fileobj=io.BytesIO(decompressed), mode="r:")
    names = tar.getnames()

    warn_name = next(n for n in names if n.endswith("diagnostics/collector_warnings.json"))
    warnings = json.loads(tar.extractfile(warn_name).read().decode("utf-8"))
    warning_codes = [w["code"] for w in warnings]
    assert "ALTERNATE_NONEMPTY_DATABASE_FOUND" not in warning_codes



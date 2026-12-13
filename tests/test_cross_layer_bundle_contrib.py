"""Unit and integration tests for CL4 Graph Bundle v6 and contribution bridge guards."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import tarfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from compression import zstd

from claire.collaboration import contributions
from claire.collaboration.worldview import WorldviewFirewallError
from claire.core.config import Settings
from claire.extract.provider import MockProvider
from claire.federation import known_servers
from claire.federation.knowledge import offers, remote_kbs, vocabulary
from claire.ontology.base import Document, Entity
from claire.ops.graph_bundle import GRAPH_BUNDLE_FORMAT_VERSION, create_graph_bundle, import_graph_bundle
from claire.store import db as dbm
from claire.store import kb_collab, layer_bridges
from claire.store import themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import reset_secret_service
from tests.knowledge_federation_servers import KfWorld


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="http://127.0.0.1:8765",
    )


@contextmanager
def _temp_dir(base: Path, name: str):
    path = base / name
    path.mkdir(parents=True, exist_ok=True)
    yield path


def _extract_bundle(archive_path: Path, out_dir: Path) -> tuple[dict[str, Any], Path, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=zstd.ZstdFile(archive_path, "rb"), mode="r|") as tar_in:
        tar_in.extractall(path=out_dir, filter="data")
    manifest_file = next(out_dir.rglob("manifest.json"))
    db_file = next(out_dir.rglob("graph_export.db"))
    manifest_text = manifest_file.read_text(encoding="utf-8")
    return json.loads(manifest_text), db_file, manifest_text


def _repack_bundle_from_export_db(src_bundle: Path, dst_bundle: Path, mutate_fn: Any, *, bundle_version: int) -> None:
    with tarfile.open(fileobj=zstd.ZstdFile(src_bundle, "rb"), mode="r|") as tar_in:
        members: list[tuple[str, bytes]] = []
        for member in tar_in:
            extracted = tar_in.extractfile(member)
            if extracted is not None:
                members.append((member.name, extracted.read()))
    manifest_name = ""
    db_name = ""
    manifest_obj: dict[str, Any] = {}
    db_bytes = b""
    for name, raw in members:
        if name.endswith("manifest.json"):
            manifest_name = name
            manifest_obj = json.loads(raw.decode("utf-8"))
        elif name.endswith("graph_export.db"):
            db_name = name
            db_bytes = raw
    export_db = dst_bundle.parent / f"{dst_bundle.stem}.tmp.db"
    export_db.write_bytes(db_bytes)
    exp_conn = sqlite3.connect(str(export_db))
    exp_conn.row_factory = sqlite3.Row
    try:
        mutate_fn(exp_conn)
        exp_conn.commit()
    finally:
        exp_conn.close()
    new_db_bytes = export_db.read_bytes()
    export_db.unlink(missing_ok=True)
    manifest_obj["bundle_version"] = bundle_version
    manifest_obj["graph_export_sha256"] = hashlib.sha256(new_db_bytes).hexdigest()
    new_manifest_bytes = json.dumps(manifest_obj, indent=2, ensure_ascii=False).encode("utf-8")
    with open(dst_bundle, "wb") as f_out:
        with zstd.ZstdFile(f_out, "wb", level=3) as zw:
            with tarfile.open(fileobj=zw, mode="w|") as tar_out:
                for arcname, payload in ((manifest_name, new_manifest_bytes), (db_name, new_db_bytes)):
                    ti = tarfile.TarInfo(name=arcname)
                    ti.size = len(payload)
                    ti.mode = 0o644
                    tar_out.addfile(ti, io.BytesIO(payload))


def _insert_account(conn: sqlite3.Connection, account_id: int, username: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) VALUES (?, ?, ?, 'member', 'active', ?, 1, 1.0, 1.0)",
        (account_id, 9000 + account_id, username, username.title()),
    )


def test_graph_bundle_v7_round_trip_and_b4_manifest_privacy(tmp_path: Path) -> None:
    """Export and import bundles of format 7 while keeping manifest.json and export DB free of account IDs and tokens. The worldview of the source entity of a bridge goes with the bundle, thus the bridge stays (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9)."""
    assert GRAPH_BUNDLE_FORMAT_VERSION == 7
    src_settings = _make_settings(tmp_path / "src")
    km = KnowledgeBaseManager(src_settings)
    fic_kb = km.define_kb("Chronicle 1999 Lore", account_id=1, is_personal=False, knowledge_type="fictional")
    conn = dbm.connect(src_settings.db_file)
    try:
        dbm.init_db(conn)
        _insert_account(conn, 42, "curator")
        t_fic = themes_store.create_theme(conn, label="Chronicle 1999", knowledge_type="fictional")
        themes_store.add_theme_member(conn, theme_id=int(t_fic["id"]), kb_id=fic_kb.id, source="admin")
        themes_store.update_theme(conn, int(t_fic["id"]), state="active")

        now = time.time()
        dbm.insert_document(conn, Document(id="doc_fic_1", url="https://example.com/fic/vesper", title="Vesper Canon", raw_text="Vesper lore", source_type="web", fetched_at=now), kb_id=fic_kb.id)
        dbm.upsert_entity(conn, Entity(id="ent_fic_vesper", type="Concept", name="Vesper", aliases=["갑"], observations=["Chronicle 1999 character"], sources=["doc_fic_1"]), kb_id=fic_kb.id, commit=False)

        dbm.insert_document(conn, Document(id="doc_real_1", url="https://example.com/interview/chronicle", title="Studio Azure Interview", raw_text="Producer interview on Chronicle 1999 and Vesper.", source_type="web", fetched_at=now), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="ent_real_vesper", type="Concept", name="Vesper", observations=["Discussed in interview"], sources=["doc_real_1"], worldview="real"), kb_id=0, commit=False)

        layer_bridges.create_subscription(conn, kb_id=0, target_theme_id=int(t_fic["id"]), preferred_kb_id=fic_kb.id, mode="active", auto_ground_ingest=True, created_by_account_id=42, now=now)
        layer_bridges.upsert_bridge(
            conn,
            source_kb_id=0,
            source_entity_id="ent_real_vesper",
            source_document_id="doc_real_1",
            target_theme_id=int(t_fic["id"]),
            resolved_target_kb_id=fic_kb.id,
            resolved_target_entity_id="ent_fic_vesper",
            target_norm_name="vesper",
            target_entity_type="Concept",
            bridge_kind="discusses_fictional",
            origin="ingest_grounded",
            status="active",
            confidence=0.92,
            rationale="Interview discusses Vesper from Chronicle 1999",
            bridge_id="brg_roundtrip_1",
            now=now,
        )
        conn.commit()
    finally:
        conn.close()

    info = create_graph_bundle(src_settings, kb_id=0, account_id=42)
    assert info.bundle_version == 7
    # A personal knowledge base has no knowledge type.
    assert info.effective_knowledge_type is None

    manifest, export_db, manifest_text = _extract_bundle(info.filepath, tmp_path / "extracted_v7")
    assert manifest["bundle_version"] == 7
    assert "created_by_account_id" not in manifest_text
    assert "account_id" not in manifest_text
    assert "gb3_" not in manifest_text
    assert "sb3_" not in manifest_text
    assert info.token not in manifest_text

    exp_conn = sqlite3.connect(str(export_db))
    exp_conn.row_factory = sqlite3.Row
    try:
        sub_cols = {str(r[1]) for r in exp_conn.execute("PRAGMA table_info(kb_layer_subscriptions)").fetchall()}
        assert "created_by_account_id" not in sub_cols
        exp_subs = exp_conn.execute("SELECT * FROM kb_layer_subscriptions").fetchall()
        assert len(exp_subs) == 1
        assert exp_subs[0]["target_theme_label"] == "Chronicle 1999"
        assert exp_subs[0]["target_theme_knowledge_type"] == "fictional"
        exp_bridges = exp_conn.execute("SELECT * FROM cross_layer_bridges").fetchall()
        assert len(exp_bridges) == 1
        assert exp_bridges[0]["id"] == "brg_roundtrip_1"
        assert exp_bridges[0]["bridge_kind"] == "discusses_fictional"
        assert exp_conn.execute("SELECT worldview FROM entities WHERE id='ent_real_vesper'").fetchone()[0] == "real"
    finally:
        exp_conn.close()

    fresh_db = tmp_path / "fresh_v7_import.db"
    imp_res = import_graph_bundle(fresh_db, info.filepath)
    assert imp_res["bundle_version"] == 7
    assert imp_res["subscriptions_count"] == 1
    assert imp_res["bridges_count"] == 1
    assert imp_res["bridges_scrubbed"] == 0

    dst_conn = dbm.connect_existing(fresh_db, readonly=True)
    try:
        assert dst_conn.execute("SELECT worldview FROM entities WHERE id='ent_real_vesper' AND kb_id=0").fetchone()[0] == "real"
        subs = layer_bridges.list_subscriptions(dst_conn, 0)
        assert len(subs) == 1
        assert subs[0]["created_by_account_id"] is None
        assert subs[0]["mode"] == "active"
        assert subs[0]["auto_ground_ingest"] == 1
        bridges = layer_bridges.list_bridges(dst_conn, source_kb_id=0)
        assert len(bridges) == 1
        assert bridges[0]["id"] == "brg_roundtrip_1"
        assert bridges[0]["bridge_kind"] == "discusses_fictional"
        assert bridges[0]["status"] == "active"
        assert bridges[0]["origin"] == "ingest_grounded"
        assert bridges[0]["target_norm_name"] == "vesper"
    finally:
        dst_conn.close()


def test_graph_bundle_v5_backward_compatible_import(tmp_path: Path) -> None:
    """Import a v5 bundle that omits v71 subscription and bridge tables."""
    src_settings = _make_settings(tmp_path / "src_v5")
    conn = dbm.connect(src_settings.db_file)
    try:
        dbm.init_db(conn)
        dbm.insert_document(conn, Document(id="doc_v5_1", url="https://example.com/studio-azure", title="Studio Azure Profile", raw_text="Studio Azure builds tools.", source_type="web", fetched_at=10.0), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="ent_v5_studio", type="Org", name="Studio Azure", observations=["Game studio"], sources=["doc_v5_1"]), kb_id=0, commit=False)
        conn.commit()
    finally:
        conn.close()

    v7_info = create_graph_bundle(src_settings, kb_id=0)
    v5_bundle = tmp_path / "compat_v5.tar.zst"

    def _drop_v6_and_v7_parts(exp_conn: sqlite3.Connection) -> None:
        exp_conn.execute("DROP TABLE IF EXISTS kb_layer_subscriptions")
        exp_conn.execute("DROP TABLE IF EXISTS cross_layer_bridges")
        for table in ("entities", "relations", "propositions", "proposition_evidence"):
            exp_conn.execute(f"ALTER TABLE {table} DROP COLUMN worldview")

    _repack_bundle_from_export_db(v7_info.filepath, v5_bundle, _drop_v6_and_v7_parts, bundle_version=5)

    fresh_db = tmp_path / "target_v5.db"
    res = import_graph_bundle(fresh_db, v5_bundle)
    assert res["bundle_version"] == 5
    assert res["entities_count"] == 1
    assert res["documents_count"] == 1
    assert res["subscriptions_count"] == 0
    assert res["bridges_count"] == 0
    assert res["bridges_scrubbed"] == 0

    chk = dbm.connect_existing(fresh_db, readonly=True)
    try:
        ent = dbm.get_entity(chk, "ent_v5_studio", kb_id=0)
        assert ent is not None and ent.name == "Studio Azure"
        # A bundle of format 5 has no worldview of a unit: the entity stays not judged in the personal target.
        assert chk.execute("SELECT worldview FROM entities WHERE id='ent_v5_studio' AND kb_id=0").fetchone()[0] is None
        assert chk.execute("SELECT COUNT(*) FROM kb_layer_subscriptions").fetchone()[0] == 0
        assert chk.execute("SELECT COUNT(*) FROM cross_layer_bridges").fetchone()[0] == 0
    finally:
        chk.close()


def test_graph_bundle_import_scrubs_invalid_fictional_to_real_same_subject_bridge(tmp_path: Path) -> None:
    """Scrub invalid fictional -> real same_subject_cross_layer rows while keeping valid based_on_real bridges."""
    src_settings = _make_settings(tmp_path / "src_scrub")
    conn = dbm.connect(src_settings.db_file)
    try:
        dbm.init_db(conn)
        km = KnowledgeBaseManager(src_settings)
        fic_kb = km.define_kb("Chronicle 1999 Fic", account_id=1, is_personal=False, knowledge_type="fictional")
        t_real = themes_store.create_theme(conn, label="Real History", knowledge_type="real")
        themes_store.update_theme(conn, int(t_real["id"]), state="active")

        now = time.time()
        dbm.insert_document(conn, Document(id="doc_fic_scrub", url="https://example.com/fic/doc", title="Chronicle Lore", raw_text="Vesper in lore.", source_type="web", fetched_at=now), kb_id=fic_kb.id)
        dbm.upsert_entity(conn, Entity(id="ent_fic_1", type="Person", name="Vesper", observations=["Fictional figure"], sources=["doc_fic_scrub"]), kb_id=fic_kb.id, commit=False)
        kb_collab.add_contribution(conn, kb_id=fic_kb.id, document_id="doc_fic_scrub", origin="direct", state="visible", contributor_account_id=1, approved_at=now, now=now)
        layer_bridges.upsert_bridge(
            conn,
            source_kb_id=fic_kb.id,
            source_entity_id="ent_fic_1",
            source_document_id="doc_fic_scrub",
            target_theme_id=int(t_real["id"]),
            target_norm_name="historical_figure",
            target_entity_type="Person",
            bridge_kind="based_on_real",
            origin="manual",
            status="active",
            bridge_id="brg_valid_based_on",
            now=now,
        )
        conn.commit()
    finally:
        conn.close()

    clean_info = create_graph_bundle(src_settings, kb_id=fic_kb.id)
    tampered_bundle = tmp_path / "tampered_v6.tar.zst"

    def _inject_invalid_bridge(exp_conn: sqlite3.Connection) -> None:
        exp_conn.execute(
            """
            INSERT INTO cross_layer_bridges (
                id, source_kb_id, source_entity_id, source_document_id, target_theme_id,
                target_theme_number, target_theme_label, target_theme_knowledge_type,
                resolved_target_kb_id, resolved_target_entity_id, target_norm_name, target_entity_type,
                bridge_kind, origin, status, confidence, rationale, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "brg_invalid_same_subj",
                fic_kb.id,
                "ent_fic_1",
                "doc_fic_scrub",
                int(t_real["id"]),
                int(t_real["number"]),
                "Real History",
                "real",
                None,
                None,
                "historical_figure",
                "Person",
                "same_subject_cross_layer",
                "manual",
                "active",
                1.0,
                "Invalid fictional -> real identity bridge",
                1.0,
                1.0,
            ),
        )

    _repack_bundle_from_export_db(clean_info.filepath, tampered_bundle, _inject_invalid_bridge, bundle_version=6)

    target_db = tmp_path / "scrubbed_target.db"
    res = import_graph_bundle(target_db, tampered_bundle)
    assert res["bridges_count"] == 1
    assert res["bridges_scrubbed"] == 1

    dst_conn = dbm.connect_existing(target_db, readonly=True)
    try:
        bridges = layer_bridges.list_bridges(dst_conn, source_kb_id=fic_kb.id)
        assert [b["id"] for b in bridges] == ["brg_valid_based_on"]
        assert bridges[0]["bridge_kind"] == "based_on_real"
        assert dst_conn.execute("SELECT 1 FROM cross_layer_bridges WHERE id='brg_invalid_same_subj'").fetchone() is None
    finally:
        dst_conn.close()


def test_contributions_and_outbound_offer_strip_personal_cross_layer_bridges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify personal-to-shared contributions and outbound federation Offers strip personal cross_layer_bridges (CB4, L3)."""
    for key in list(__import__("os").environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "66" * 32)
    reset_secret_service()

    world_a = KfWorld(tmp_path / "a", "https://a.example")
    try:
        shared_real = world_a.client.post("/kb", json={"label": "Real Industry", "knowledge_type": "real"}, headers=world_a.headers("ann")).json()["knowledge_base"]
        shared_real_id = int(shared_real["id"])

        def _seed_and_contribute(conn: sqlite3.Connection) -> dict[str, Any]:
            personal_id = int(conn.execute("SELECT id FROM knowledge_bases WHERE is_personal=1 AND account_id=3").fetchone()[0])
            t_fic = themes_store.create_theme(conn, label="Chronicle 1999", knowledge_type="fictional")
            t_real = themes_store.create_theme(conn, label="Industry Interviews", knowledge_type="real")
            themes_store.add_theme_member(conn, theme_id=int(t_real["id"]), kb_id=shared_real_id, source="admin")
            themes_store.update_theme(conn, int(t_fic["id"]), state="active")
            themes_store.update_theme(conn, int(t_real["id"]), state="active")

            raw_extraction = {
                "summary": "Studio Azure discussed Chronicle 1999 in a real interview.",
                "key_claims": ["Studio Azure produced Chronicle 1999."],
                "entities": [
                    {
                        "name": "Studio Azure",
                        "type": "Org",
                        "worldview": "real",
                        "aliases": [],
                        "observations": ["Animation studio."],
                        "bridge_targets": [
                            {"bridge_kind": "about_work", "target_theme_number": int(t_fic["number"]), "target_entity_id": "ent_fic_work"},
                        ],
                    },
                    {
                        "name": "Chronicle 1999",
                        "type": "Work",
                        "worldview": "real",
                        "aliases": [],
                        "observations": ["Mentioned in interview."],
                        "bridge_targets": [
                            {"bridge_kind": "discusses_fictional", "target_theme_number": int(t_fic["number"]), "target_entity_id": "ent_fic_work"},
                        ],
                    },
                ],
                "relations": [{"source": "Studio Azure", "target": "Chronicle 1999", "type": "related_to", "worldview": "real"}],
                "cross_layer_bridges": [{"id": "brg_raw_leak", "bridge_kind": "about_work"}],
            }
            doc_id = "doc_personal_real_1"
            meta = {"cross_layer_bridges": ["brg_meta_leak"], "bridge_targets": ["ent_fic_work"], "focus": "strip_me"}
            conn.execute(
                "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, source_type, content_hash, partial, meta, detail_format, seen, watch_enabled, pinned, hidden, fetched_at) "
                "VALUES (?, ?, 'https://example.com/interview', 'https://example.com/interview', 'Studio Azure Interview', 'Studio Azure discussed Chronicle 1999.', 'web', ?, 0, ?, 'adoc', 1, 0, 0, 0, ?)",
                (doc_id, personal_id, "aa" * 32, json.dumps(meta), world_a.now),
            )
            conn.execute(
                "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, 'mock', 'mock', 'extract-v11', ?, ?)",
                (personal_id, doc_id, json.dumps(raw_extraction), world_a.now),
            )
            dbm.upsert_entity(conn, Entity(id="ent_p_studio", type="Org", name="Studio Azure", observations=["Animation studio."], sources=[doc_id], worldview="real"), kb_id=personal_id, commit=False)
            dbm.upsert_entity(conn, Entity(id="ent_p_work", type="Work", name="Chronicle 1999", observations=["Mentioned in interview."], sources=[doc_id], worldview="real"), kb_id=personal_id, commit=False)
            layer_bridges.upsert_bridge(
                conn,
                source_kb_id=personal_id,
                source_entity_id="ent_p_work",
                source_document_id=doc_id,
                target_theme_id=int(t_fic["id"]),
                target_norm_name="chronicle 1999",
                target_entity_type="Work",
                bridge_kind="about_work",
                origin="ingest_grounded",
                bridge_id="brg_personal_1",
                now=world_a.now,
            )

            # 1. Local personal-to-shared contribution strips personal bridges from copied doc/extraction and shared KB table.
            contrib = contributions.contribute_direct(
                conn,
                kb_id=shared_real_id,
                source_kb_id=personal_id,
                source_document_id=doc_id,
                contributor_account_id=3,
                approved=True,
                now=world_a.now,
            )
            conn.commit()
            merge_res = contributions.run_merge_job(conn, MockProvider(), world_a.settings, contribution=int(contrib["public_id"]))
            assert merge_res.state == "visible"

            copied_doc_id = str(contrib["document_id"])
            copied_doc = conn.execute("SELECT meta FROM documents WHERE id=? AND kb_id=?", (copied_doc_id, shared_real_id)).fetchone()
            copied_ext = conn.execute("SELECT raw_response FROM extractions WHERE document_id=? AND kb_id=?", (copied_doc_id, shared_real_id)).fetchone()
            shared_bridges = layer_bridges.list_bridges(conn, source_kb_id=shared_real_id)

            # 2. Outbound federation Offer (claire:Contribution) via submit_to_themes strips personal bridges (CB4, L3).
            known_servers.note_contact(conn, "b.example", source="admin", added_by=1, now=world_a.now)
            remote_iri = "https://b.example/ap/kb/1"
            conn.execute(
                "INSERT INTO kf_remote_knowledge_bases (id, iri, domain, url, label, description, knowledge_type, document_count, entity_count, relation_count, payload, first_seen_at, seen_at, changed_at, firewall_blocked) "
                "VALUES (55, ?, 'b.example', 'https://b.example/kb/1/', 'Remote Real KB', '', 'real', 0, 0, 0, '{}', ?, ?, ?, 0)",
                (remote_iri, world_a.now, world_a.now, world_a.now),
            )
            themes_store.set_admin_remote_member(conn, theme_id=int(t_real["id"]), remote_kb_id=55, pinned=True, excluded=False)

            doc_remote_id = "doc_personal_real_2"
            conn.execute(
                "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, source_type, content_hash, partial, meta, detail_format, seen, watch_enabled, pinned, hidden, fetched_at) "
                "VALUES (?, ?, 'https://example.com/interview-2', 'https://example.com/interview-2', 'Studio Azure Interview 2', 'Studio Azure discussed Chronicle 1999.', 'web', ?, 0, ?, 'adoc', 1, 0, 0, 0, ?)",
                (doc_remote_id, personal_id, "bb" * 32, json.dumps(meta), world_a.now),
            )
            conn.execute(
                "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, 'mock', 'mock', 'extract-v11', ?, ?)",
                (personal_id, doc_remote_id, json.dumps(raw_extraction), world_a.now),
            )
            dbm.upsert_entity(conn, Entity(id="ent_p_work_2", type="Work", name="Chronicle 1999", observations=["Mentioned in interview."], sources=[doc_remote_id], worldview="real"), kb_id=personal_id, commit=False)
            layer_bridges.upsert_bridge(
                conn,
                source_kb_id=personal_id,
                source_entity_id="ent_p_work_2",
                source_document_id=doc_remote_id,
                target_theme_id=int(t_fic["id"]),
                target_norm_name="chronicle 1999",
                target_entity_type="Work",
                bridge_kind="about_work",
                origin="ingest_grounded",
                bridge_id="brg_personal_2",
                now=world_a.now,
            )
            contributions.submit_to_themes(
                conn,
                account_id=3,
                is_admin=False,
                personal_kb_id=personal_id,
                documents=[doc_remote_id],
                theme_id=int(t_real["id"]),
                origin=world_a.origin,
                now=world_a.now,
            )

            # 3. A personal document with only fictional statements gives no real statement: the projection for the real shared KB refuses it (CB4, L3; KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9).
            fic_doc_id = "doc_personal_fic_1"
            conn.execute(
                "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, source_type, content_hash, partial, detail_format, seen, watch_enabled, pinned, hidden, fetched_at) "
                "VALUES (?, ?, 'https://example.com/fic-work', 'https://example.com/fic-work', 'Chronicle 1999 Chapter 1', 'Fictional lore.', 'web', ?, 0, 'adoc', 1, 0, 0, 0, ?)",
                (fic_doc_id, personal_id, "cc" * 32, world_a.now),
            )
            conn.execute(
                "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, 'mock', 'mock', 'extract-v11', ?, ?)",
                (personal_id, fic_doc_id, json.dumps({"summary": "Lore.", "key_claims": [], "entities": [{"name": "Vesper", "type": "Person", "worldview": "fictional", "aliases": [], "observations": [], "fictional_observations": ["Lore."]}], "relations": []}), world_a.now),
            )
            conn.commit()
            with pytest.raises(contributions.ContributionError) as fw_err:
                contributions.contribute_direct(conn, kb_id=shared_real_id, source_kb_id=personal_id, source_document_id=fic_doc_id, contributor_account_id=3, approved=True, now=world_a.now)
            assert fw_err.value.code == "worldview_no_real_statement"

            return {
                "copied_meta": json.loads(copied_doc["meta"]),
                "copied_raw": json.loads(copied_ext["raw_response"]),
                "shared_bridges": shared_bridges,
                "personal_bridges": layer_bridges.list_bridges(conn, source_kb_id=personal_id),
            }

        res = world_a.db(_seed_and_contribute)
        assert "cross_layer_bridges" not in res["copied_meta"]
        assert "bridge_targets" not in res["copied_meta"]
        assert "cross_layer_bridges" not in res["copied_raw"]
        assert "bridge_targets" not in res["copied_raw"]
        assert all("bridge_targets" not in ent and "cross_layer_bridges" not in ent for ent in res["copied_raw"]["entities"])
        assert res["shared_bridges"] == []
        assert len(res["personal_bridges"]) == 2

        outbox_tasks = [t for t in world_a.internal("GET", "/knowledge-outbox-tasks?limit=10").json()["tasks"] if t["kind"] == "offer_contribution"]
        assert len(outbox_tasks) == 1
        offer_activity = outbox_tasks[0]["activity"]
        assert offer_activity["type"] == "Offer"
        assert vocabulary.CONTRIBUTION in offer_activity["object"]["type"]
        offer_json = json.dumps(offer_activity, ensure_ascii=False)
        assert "cross_layer_bridges" not in offer_json
        assert "bridge_targets" not in offer_json
        assert "brg_personal_2" not in offer_json
        assert vocabulary.validate_activity(offer_activity) == "offer_contribution"

        # strip_cross_layer_bridges cleans arbitrary nested Offer/claire:Contribution payloads directly.
        dirty_offer = {
            **offer_activity,
            "cross_layer_bridges": ["brg_1"],
            "object": {
                **offer_activity["object"],
                "cross_layer_bridges": ["brg_2"],
                vocabulary.DOCUMENT: {
                    **offer_activity["object"][vocabulary.DOCUMENT],
                    "bridge_targets": ["t1"],
                    vocabulary.EXTRACTION_OF: {
                        **offer_activity["object"][vocabulary.DOCUMENT][vocabulary.EXTRACTION_OF],
                        vocabulary.ENTITIES: [
                            {**ent, "bridge_targets": [{"bridge_kind": "about_work"}]}
                            for ent in offer_activity["object"][vocabulary.DOCUMENT][vocabulary.EXTRACTION_OF][vocabulary.ENTITIES]
                        ],
                    },
                },
            },
        }
        cleaned_offer = contributions.strip_cross_layer_bridges(dirty_offer)
        cleaned_json = json.dumps(cleaned_offer, ensure_ascii=False)
        assert "cross_layer_bridges" not in cleaned_json
        assert "bridge_targets" not in cleaned_json
        assert vocabulary.validate_activity(cleaned_offer) == "offer_contribution"
    finally:
        world_a.close()
        reset_secret_service()

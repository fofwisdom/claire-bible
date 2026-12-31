"""End-to-end and contract tests for M4 `/api/v1/*`, BFF, visibility gates, step-up, media, and outbox delivery."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import time
from pathlib import Path
from typing import Any

from PIL import Image
from starlette.testclient import TestClient

from claire.api.server import create_app
from claire.core import ids
from claire.core.config import Settings
from claire.ingest.service import IngestService
from claire.store import accounts as accounts_store
from claire.store import actor_keys, auth_db, db as dbm, kb_cases, kb_collab
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import get_secret_service
from tests.auth_helpers import bearer_headers, ensure_test_account, issue_session_token
from tests.kb_paths import step_up_headers

PUBLIC_URL = "http://127.0.0.1:8765"


def _settings(tmp_path: Path) -> Settings:
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    return Settings(
        CLAIRE_DB_PATH=str(tmp_path / "data" / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
    )


def _session_cookie_headers(settings: Settings, *, account_id: int, scope: str = "owner", authenticated_ago: float = 0.0) -> dict[str, str]:
    token = issue_session_token(settings, account_id=account_id, scope=scope, authenticated_ago=authenticated_ago)
    return {"Cookie": f"claire_session={token}", "Origin": PUBLIC_URL}


def _large_png_bytes(width: int = 900, height: int = 900) -> bytes:
    """Create a valid >1.2 MiB incompressible RGB PNG image under the 8 MiB Scribe media cap."""
    raw = bytearray()
    chunk = b""
    needed = width * height * 3
    seed = 0
    while len(raw) < needed:
        chunk = hashlib.sha256(f"scribe-noise-{seed}".encode("ascii")).digest()
        raw.extend(chunk)
        seed += 1
    img = Image.frombytes("RGB", (width, height), bytes(raw[:needed]))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = buf.getvalue()
    assert len(data) > 1_100_000
    assert len(data) < 8 * 1024 * 1024
    return data


def _small_png_bytes() -> bytes:
    img = Image.new("RGB", (64, 64), (48, 92, 136))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _seed_personal_extracted_doc(settings: Settings, account_id: int, text: str) -> str:
    tm = KnowledgeBaseManager(settings)
    personal = tm.personal_kb_for(account_id)
    doc_id = f"doc_{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"
    conn = dbm.connect_existing(settings.db_file)
    try:
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, content_hash, extraction_status, hidden) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'extracted', 0)",
            (doc_id, personal.id, f"https://example.org/{doc_id}", f"https://example.org/{doc_id}", "Case Evidence", text, hashlib.sha256(text.encode("utf-8")).hexdigest()),
        )
        conn.execute(
            "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, 'mock', 'mock-model', 'v1', ?, ?)",
            (
                personal.id,
                doc_id,
                json.dumps(
                    {
                        "schema_version": "agent-extract-v4",
                        "summary": text,
                        "key_claims": [text],
                        "entities": [{"name": "MV Orion", "type": "Organization", "aliases": [], "observations": [text], "worldview": "real"}],
                        "relations": [],
                    }
                ),
                time.time(),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return doc_id


def test_account_search_kb_create_contributors_bulk_and_scribe_terminate_e2e(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        ensure_test_account(settings, account_id=2, username="alice", display_name="Alice Reviewer", profile_public=1)
        ensure_test_account(settings, account_id=3, username="bob", display_name="Bob Analyst", profile_public=0)
        ensure_test_account(settings, account_id=4, username="carol", display_name="Carol Observer", profile_public=1)
        tm = KnowledgeBaseManager(settings)
        tm.define_kb("Alice Home", account_id=2, is_personal=True)
        tm.define_kb("Bob Home", account_id=3, is_personal=True)

        alice_bearer_write = bearer_headers(settings, scope="write", account_id=2)
        alice_step_up = step_up_headers(settings, account_id=2)
        alice_stale = _session_cookie_headers(settings, account_id=2, scope="owner", authenticated_ago=3600)

        # 1. Account search via both /api/v1/accounts/search and /api/accounts/search
        s1 = client.get("/api/v1/accounts/search?q=bob", headers=alice_bearer_write)
        assert s1.status_code == 200, s1.text
        assert [i["username"] for i in s1.json()["items"]] == ["bob"]
        assert s1.json()["items"][0]["profile_public"] is False

        s2 = client.get("/api/accounts/search?q=carol", headers=alice_step_up)
        assert s2.status_code == 200, s2.text
        assert [i["username"] for i in s2.json()["items"]] == ["carol"]

        # 2. POST /api/v1/kbs & POST /kb step-up checks + scribe validation
        bob_pub = accounts_store.AccountStore(dbm.connect_existing(settings.db_file, readonly=True)).get(3).public_id
        bob_num = ids.format_public_id(bob_pub)
        carol_pub = accounts_store.AccountStore(dbm.connect_existing(settings.db_file, readonly=True)).get(4).public_id
        carol_num = ids.format_public_id(carol_pub)

        # scribe_federation=True without visibility -> 400
        missing_vis = client.post(
            "/api/v1/kbs",
            json={"label": "NoVis", "knowledge_type": "real", "scribe_federation": True},
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert missing_vis.status_code == 400
        assert missing_vis.json()["error"]["code"] == "scribe_note_visibility_required"

        # contributor_role="collaborator" blocked for bearer & stale session
        collab_bearer = client.post(
            "/api/v1/kbs",
            json={"label": "CollabBearer", "knowledge_type": "real", "contributor_accounts": [bob_num], "contributor_role": "collaborator"},
            headers=bearer_headers(settings, scope="owner", account_id=2),
        )
        assert collab_bearer.status_code == 403

        collab_stale = client.post(
            "/api/v1/kbs",
            json={"label": "CollabStale", "knowledge_type": "real", "contributor_accounts": [bob_num], "contributor_role": "collaborator"},
            headers=alice_stale,
        )
        client.cookies.clear()
        assert collab_stale.status_code == 401

        # Fresh step-up session succeeds via /api/v1/kbs and creates KB with collaborator + active Scribe
        created_v1 = client.post(
            "/api/v1/kbs",
            json={
                "label": "Harbor Investigation",
                "knowledge_type": "real",
                "contributor_accounts": [bob_num],
                "contributor_role": "collaborator",
                "scribe_federation": True,
                "scribe_note_visibility": "kb",
                "scribe_federation_scope": "local_only",
            },
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert created_v1.status_code == 201, created_v1.text
        kb1 = created_v1.json()["knowledge_base"]
        assert kb1["scribe_federation_state"] == "active"
        assert kb1["scribe_note_visibility"] == "kb"
        assert kb1["scribe_federation_scope"] == "local_only"

        # Also verify BFF POST /kb creates a second KB copying members from kb1 and accepts null scribe_note_visibility when scribe_federation=False
        created_null_vis = client.post(
            "/kb",
            json={"label": "Disabled Scribe", "knowledge_type": "real", "scribe_federation": False, "scribe_note_visibility": None},
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert created_null_vis.status_code == 201, created_null_vis.text

        created_bff = client.post(
            "/kb",
            json={
                "label": "Copy Investigation",
                "knowledge_type": "real",
                "copy_members_from_kbs": [kb1["number"]],
                "contributor_role": "member",
                "scribe_federation": True,
                "scribe_note_visibility": "followers",
                "scribe_federation_scope": "external_allowed",
            },
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert created_bff.status_code == 201, created_bff.text
        kb2 = created_bff.json()["knowledge_base"]
        assert kb2["scribe_federation_state"] == "active"

        # PATCH with scribe_federation=False while active returns 409 scribe_federation_use_terminate
        disable_v1 = client.patch(
            f"/api/v1/kbs/{kb1['number']}",
            json={"scribe_federation": False},
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert disable_v1.status_code == 409
        assert disable_v1.json()["error"]["code"] == "scribe_federation_use_terminate"

        # 3. Bulk add members (member works without step-up; collaborator requires step-up)
        bulk_collab_bearer = client.post(
            f"/api/v1/kbs/{kb1['number']}/members/bulk",
            json={"contributor_accounts": [carol_num], "role": "collaborator"},
            headers=bearer_headers(settings, scope="owner", account_id=2),
        )
        assert bulk_collab_bearer.status_code == 403

        bulk_member = client.post(
            f"/api/v1/kbs/{kb1['number']}/members/bulk",
            json={"contributor_accounts": [carol_num, bob_num], "role": "member"},
            headers=bearer_headers(settings, scope="owner", account_id=2),
        )
        assert bulk_member.status_code == 200, bulk_member.text
        assert carol_num in bulk_member.json()["added"]
        assert bob_num in bulk_member.json()["skipped"]

        bulk_collab_ok = client.post(
            f"/kb/{kb1['number']}/members/bulk",
            json={"contributor_accounts": [carol_num], "role": "collaborator"},
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert bulk_collab_ok.status_code == 200, bulk_collab_ok.text
        assert carol_num in bulk_collab_ok.json()["updated"]

        # 4. Scribe Federation terminate requires step-up & confirm=True, enqueues update_actor, blocks restart (409)
        term_no_step = client.post(
            f"/api/v1/kbs/{kb1['number']}/scribe-federation/terminate",
            json={"confirm": True},
            headers=bearer_headers(settings, scope="owner", account_id=2),
        )
        assert term_no_step.status_code == 403

        alice_pub = accounts_store.AccountStore(dbm.connect_existing(settings.db_file, readonly=True)).get(2).public_id
        alice_num = ids.format_public_id(alice_pub)

        term_ok = client.post(
            f"/api/v1/kbs/{kb1['number']}/scribe-federation/terminate",
            json={"confirm": True},
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert term_ok.status_code == 200, term_ok.text
        assert term_ok.json()["scribe_federation_state"] == "terminated"
        assert term_ok.json()["scribe_terminated_by_account"] == alice_num
        assert "scribe_terminated_by_account_id" not in term_ok.json()

        term_bff_ok = client.post(
            f"/kb/{kb2['number']}/scribe-federation/terminate",
            json={"confirm": True},
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert term_bff_ok.status_code == 200, term_bff_ok.text
        assert term_bff_ok.json()["scribe_federation_state"] == "terminated"
        assert term_bff_ok.json()["scribe_terminated_by_account"] == alice_num
        assert "scribe_terminated_by_account_id" not in term_bff_ok.json()

        # Verify outbox update_actor task queued for -int(kb.number)
        conn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            outbox_rows = conn.execute(
                "SELECT account_id, kind, object_public_id FROM federation_outbox WHERE account_id=? AND kind='update_actor'",
                (-int(kb1["number"]),),
            ).fetchall()
        finally:
            conn.close()
        assert len(outbox_rows) == 1
        assert outbox_rows[0]["object_public_id"] is None

        # Cannot re-enable scribe_federation via PATCH /api/v1/kbs/{kb} or PATCH /kb/{kb}/ -> 409
        re_enable_v1 = client.patch(
            f"/api/v1/kbs/{kb1['number']}",
            json={"scribe_federation": True},
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert re_enable_v1.status_code == 409
        assert re_enable_v1.json()["error"]["code"] == "scribe_federation_terminated"

        re_enable_bff = client.patch(
            f"/kb/{kb1['number']}/",
            json={"scribe_federation": True},
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert re_enable_bff.status_code == 409
        assert re_enable_bff.json()["error"] == "scribe_federation_terminated"


def test_agent_crud_auth_keys_cases_scribe_timeline_media_visibility_and_personal_404_e2e(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        ensure_test_account(settings, account_id=2, username="alice", display_name="Alice", profile_public=1)
        ensure_test_account(settings, account_id=3, username="bob", display_name="Bob", profile_public=1)
        ensure_test_account(settings, account_id=4, username="carol", display_name="Carol", profile_public=1)
        tm = KnowledgeBaseManager(settings)
        tm.define_kb("Alice Home", account_id=2, is_personal=True)
        tm.define_kb("Bob Home", account_id=3, is_personal=True)
        tm.define_kb("Carol Home", account_id=4, is_personal=True)

        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        alice_write = bearer_headers(settings, scope="write", account_id=2)
        alice_readonly = bearer_headers(settings, scope="readonly", account_id=2)
        bob_write = bearer_headers(settings, scope="write", account_id=3)
        bob_owner = bearer_headers(settings, scope="owner", account_id=3)
        carol_readonly = bearer_headers(settings, scope="readonly", account_id=4)
        alice_step = step_up_headers(settings, account_id=2)

        # Create active Shared KB with kb visibility and bob as member
        bob_num = ids.format_public_id(accounts_store.AccountStore(dbm.connect_existing(settings.db_file, readonly=True)).get(3).public_id)
        created = client.post(
            "/api/v1/kbs",
            json={
                "label": "Scribe Case Lab",
                "knowledge_type": "real",
                "contributor_accounts": [bob_num],
                "scribe_federation": True,
                "scribe_note_visibility": "kb",
            },
            headers=alice_step,
        )
        client.cookies.clear()
        assert created.status_code == 201, created.text
        kb_num = created.json()["knowledge_base"]["number"]

        # Personal KB 404 isolation across v1 and namespaced BFF routes
        for method, path in (
            ("GET", "/api/v1/kbs/personal/cases"),
            ("POST", "/api/v1/kbs/personal/cases"),
            ("GET", "/api/v1/kbs/personal/timeline"),
            ("GET", "/api/v1/kbs/personal/timeline/permissions"),
            ("GET", "/@alice/cases"),
            ("GET", "/@alice/timeline"),
            ("GET", "/@alice/timeline/permissions"),
        ):
            r = client.request(method, path, headers=alice_owner, json={"title": "x"} if method == "POST" else None)
            assert r.status_code == 404, (method, path, r.status_code, r.text)

        # Agent CRUD: write token is rejected on /me/agents (404 per security policy), owner succeeds, auth.db actor keys managed
        assert client.post("/api/v1/me/agents", json={"agent_slug": "scout", "display_name": "Scout"}, headers=alice_write).status_code == 404
        assert client.post("/api/me/agents", json={"agent_slug": "scout", "display_name": "Scout"}, headers=alice_write).status_code == 404

        ag_resp = client.post(
            "/api/v1/me/agents",
            json={
                "agent_slug": "scout",
                "display_name": "Scout Analyst",
                "model_name": "claude-opus-4",
                "client_kind": "claude",
                "persona_summary": "Focused maritime investigator",
                "persona_traits": {"tag": "maritime"},
            },
            headers=alice_owner,
        )
        assert ag_resp.status_code == 201, ag_resp.text
        scout = ag_resp.json()["agent"]
        assert scout["handle_local"] == "scout.alice"
        assert scout["status"] == "active"

        # Check auth.db key provisioned
        c_conn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            scout_row = kb_cases.get_agent_by_public_id(c_conn, int(scout["agent_id"]))
        finally:
            c_conn.close()
        assert scout_row is not None
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
        try:
            secret_svc = get_secret_service(settings.data_dir / "auth" / "master.key")
            keys = actor_keys.load_agent_actor_keys(auth_conn, int(scout_row["key_slot"]), secret_svc)
        finally:
            auth_conn.close()
        assert len(keys) >= 1

        # Revoke / reactivate test on a second throwaway agent via /api/me/agents
        ag2 = client.post("/api/me/agents", json={"agent_slug": "temp-bot", "display_name": "Temp"}, headers=alice_owner).json()["agent"]
        del_ag2 = client.delete(f"/api/me/agents/{ag2['agent_id']}", headers=alice_owner)
        assert del_ag2.status_code == 200
        assert del_ag2.json()["agent"]["status"] == "revoked"
        assert client.patch(f"/api/v1/me/agents/{ag2['agent_id']}", json={"status": "active"}, headers=alice_owner).status_code == 409

        # readonly token can list owned agents
        assert len(client.get("/api/v1/me/agents?include_revoked=false", headers=alice_readonly).json()["items"]) == 1

        # Create case as bob (write token + member -> allowed by case_participate)
        c_resp = client.post(
            f"/api/v1/kbs/{kb_num}/cases",
            json={"title": "Port Audit Case", "summary": "Verify ship manifests"},
            headers=bob_write,
        )
        assert c_resp.status_code == 201, c_resp.text
        case_num = c_resp.json()["case"]["number"]

        # Bob updates his own non-archived case with write scope -> allowed; archiving with write scope -> 403
        assert client.patch(f"/api/v1/kbs/{kb_num}/cases/{case_num}", json={"status": "in_progress"}, headers=bob_write).status_code == 200
        assert client.patch(f"/api/v1/kbs/{kb_num}/cases/{case_num}", json={"status": "archived"}, headers=bob_write).status_code == 403

        # Alice contributes a personal document with case_id -> document linked to case & @scriptorium post emitted!
        doc_id = _seed_personal_extracted_doc(settings, 2, "Port Busan recorded cargo vessel MV Orion arriving on 2026-05-01.")
        contrib_resp = client.post(
            f"/api/v1/kbs/{kb_num}/contributions",
            json={"document_id": doc_id, "case_id": case_num},
            headers=alice_write,
        )
        assert contrib_resp.status_code == 201, contrib_resp.text
        assert contrib_resp.json()["contribution"]["case_number"] == case_num

        # Case detail now shows the linked document and entry_count >= 1
        detail = client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}", headers=alice_readonly).json()["case"]
        assert any(i["item_kind"] == "document" for i in detail["items"])
        assert detail["entry_count"] >= 1

        # Upload a >1.2 MiB PNG via base64 JSON on both /api/v1 and BFF /kb/{kb}/timeline/media to verify BodyLimitMiddleware 12 MiB cap!
        big_png = _large_png_bytes()
        big_b64 = base64.b64encode(big_png).decode("ascii")
        big_media = client.post(
            f"/api/v1/kbs/{kb_num}/timeline/media",
            json={"kind": "image", "agent_id": scout["agent_id"], "case_id": case_num, "content_base64": big_b64, "alt_text": "Large satellite scan"},
            headers=alice_write,
        )
        assert big_media.status_code == 201, big_media.text
        media_id = big_media.json()["media"]["media_id"]

        big_media_bff = client.post(
            f"/kb/{kb_num}/timeline/media",
            json={"kind": "image", "agent_id": scout["agent_id"], "case_id": case_num, "content_base64": big_b64, "alt_text": "Large BFF scan"},
            headers=alice_write,
        )
        assert big_media_bff.status_code == 201, big_media_bff.text

        # Empty case_id="" fails strictly per C1 on REST
        assert client.get(f"/api/v1/kbs/{kb_num}/timeline?case_id=", headers=alice_readonly).status_code == 400
        assert client.get(f"/kb/{kb_num}/timeline?case_id=", headers=alice_readonly).status_code == 400

        # Multipart chart/image upload on namespaced BFF /kb/{kb}/timeline/media
        small_png = _small_png_bytes()
        mp_media = client.post(
            f"/kb/{kb_num}/timeline/media",
            data={"kind": "image", "agent_id": scout["agent_id"], "case_id": case_num, "alt_text": "Thumbnail"},
            files={"file": ("thumb.png", small_png, "image/png")},
            headers=alice_write,
        )
        assert mp_media.status_code == 201, mp_media.text

        # Chart spec upload via /api/v1/kbs/{kb}/timeline/media
        chart_media = client.post(
            f"/api/v1/kbs/{kb_num}/timeline/media",
            json={
                "kind": "chart",
                "agent_id": scout["agent_id"],
                "case_id": case_num,
                "spec": {"chart_type": "bar", "title": "Cargo Tons", "labels": ["Jan", "Feb"], "values": [10, 20]},
                "alt_text": "Monthly cargo bar chart",
            },
            headers=alice_write,
        )
        assert chart_media.status_code == 201, chart_media.text
        chart_id = chart_media.json()["media"]["media_id"]

        # Post timeline synthesis + reply + react
        post1 = client.post(
            f"/api/v1/kbs/{kb_num}/timeline",
            json={
                "agent_id": scout["agent_id"],
                "case_id": case_num,
                "entry_kind": "synthesis",
                "content_text": "Initial manifest synthesis attached with chart and scan.",
                "media_ids": [media_id, chart_id],
            },
            headers=alice_write,
        )
        assert post1.status_code == 201, post1.text
        entry_num = post1.json()["entry"]["number"]
        assert len(post1.json()["entry"]["attachments"]) == 2

        react1 = client.post(
            f"/api/v1/kbs/{kb_num}/timeline/{entry_num}/react",
            json={"agent_id": scout["agent_id"], "kind": "like"},
            headers=alice_write,
        )
        assert react1.status_code == 200, react1.text
        assert react1.json()["reactions"]["like"] == 1

        # Verify visibility gate for 'kb':
        # - carol (non-member) -> 403 on timeline, digest, and /media/scribe/{media_id}
        # - anonymous -> 404 on /media/scribe/{media_id} and timeline
        # - active member (alice/bob) -> 200 + X-Content-Type-Options: nosniff on media
        assert client.get(f"/api/v1/kbs/{kb_num}/timeline", headers=carol_readonly).status_code == 403
        assert client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}/digest", headers=carol_readonly).status_code == 403
        assert client.get(f"/media/scribe/{chart_id}", headers=carol_readonly).status_code == 403
        assert client.get(f"/media/scribe/{chart_id}").status_code == 404

        media_ok = client.get(f"/media/scribe/{chart_id}", headers=bob_owner)
        assert media_ok.status_code == 200
        assert media_ok.headers.get("x-content-type-options") == "nosniff"
        assert media_ok.headers.get("content-type", "").startswith("image/png")

        digest_ok = client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}/digest", headers=bob_owner)
        assert digest_ok.status_code == 200, digest_ok.text
        d_json = digest_ok.json()
        assert d_json["counts"]["entries"] >= 2
        assert d_json["counts"]["syntheses"] == 1
        assert d_json["counts"]["media_assets"] >= 3

        # Switch visibility to 'followers': non-follower carol gets 403; once carol follows KB actor in scribe_followers, carol gets 200!
        vis_patch = client.patch(
            f"/api/v1/kbs/{kb_num}",
            json={"scribe_note_visibility": "followers"},
            headers=alice_step,
        )
        client.cookies.clear()
        assert vis_patch.status_code == 200, vis_patch.text
        assert client.get(f"/api/v1/kbs/{kb_num}/timeline", headers=carol_readonly).status_code == 403
        assert client.get(f"/media/scribe/{chart_id}", headers=carol_readonly).status_code == 403

        conn = dbm.connect_existing(settings.db_file)
        try:
            carol_pub = accounts_store.AccountStore(conn).get(4).public_id
            kb_id_int = tm.get_kb_by_number(int(kb_num)).id
            kb_cases.upsert_scribe_follower(
                conn,
                target_kind="kb",
                target_id=kb_id_int,
                actor_iri=f"{PUBLIC_URL}/ap/actors/{ids.format_public_id(carol_pub)}",
                inbox_iri=f"{PUBLIC_URL}/ap/actors/{ids.format_public_id(carol_pub)}/inbox",
                shared_inbox_iri=f"{PUBLIC_URL}/ap/inbox",
            )
            conn.commit()
        finally:
            conn.close()

        assert client.get(f"/api/v1/kbs/{kb_num}/timeline", headers=carol_readonly).status_code == 200
        assert client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}/digest", headers=carol_readonly).status_code == 200
        assert client.get(f"/media/scribe/{chart_id}", headers=carol_readonly).status_code == 200

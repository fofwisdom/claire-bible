"""Tests for Wave 3 (FNU2c-1) and Wave 4 (FNU2c-2) federation media pipelines."""

from __future__ import annotations

import io
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pillow_heif
import pytest
from PIL import Image
from starlette.testclient import TestClient

from claire.api import federation_routes, server
from claire.api.accounts_routes import federation_lookup
from claire.api.federation_internal import AUDIENCE_FEDERATION_API, AUDIENCE_MEDIA_DAEMON, INTERNAL_PREFIX, NONCE_HEADER, SIGNATURE_HEADER, TIMESTAMP_HEADER, create_internal_federation_app, ensure_service_key, load_service_key, media_service_key_path, service_key_path, sign_request, signed_headers
from claire.federation import media_daemon, media_images, media_proxy, portable
from claire.store import accounts as accounts_store
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation_actors as actors_store
from claire.store import federation_media as media_records
from claire.store import federation_media_uploads as uploads_store
from claire.store import federation_profile_media as profile_media_store
from claire.store.media import get_media_store
from tests.test_federation_console import ALPHA_PUBLIC_ID, PUBLIC_URL, _Client, _db, _isolate, _prepare, _session  # noqa: F401

PROFILE_PATH = "/api/account/profile"
MEDIA_PATH = "/api/federation/media"
NOTES_PATH = "/api/federation/notes"
TIMELINE_PATH = "/api/federation/timeline"
LOOKUP_PATH = "/api/federation/lookup"
NOW = 1800002000.0


class _Sidecar:
    """Signed caller for the internal federation API."""

    def __init__(self, settings: Any) -> None:
        ensure_service_key(service_key_path(settings.data_dir))
        self.key = load_service_key(service_key_path(settings.data_dir))
        self.client = TestClient(create_internal_federation_app(settings, routes=federation_routes.federation_internal_routes(settings)))

    def call(self, method: str, path: str, body: dict[str, Any] | None = None):
        target = f"{INTERNAL_PREFIX}{path}"
        content = b"" if body is None else json.dumps(body).encode()
        ts = str(int(time.time()))
        return self.client.request(method, target, content=content, headers=signed_headers(self.key, method, target, content, audience=AUDIENCE_FEDERATION_API, now=float(ts)))


def _make_image_bytes(fmt: str, size: tuple[int, int] = (64, 48), color: tuple[int, int, int] = (40, 120, 200), *, exif_orientation: int | None = None) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    if exif_orientation is not None and fmt == "JPEG":
        exif = Image.Exif()
        exif[274] = exif_orientation
        exif[305] = "SecretCameraTool"
        img.save(buf, format=fmt, exif=exif.tobytes())
    else:
        img.save(buf, format=fmt)
    return buf.getvalue()


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    settings, alpha, beta = _prepare(tmp_path)
    _db(settings, lambda conn: conn.execute("UPDATE accounts SET profile_public=1 WHERE id IN (?, ?)", (alpha, beta)))
    monkeypatch.setenv("CLAIRE_FEDIFY_URL", "http://sidecar.local")
    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        yield SimpleNamespace(client=_Client(tc), raw=tc, sidecar=_Sidecar(settings), settings=settings, alpha=alpha, beta=beta, alpha_session=_session(settings, alpha))


def test_process_uploaded_image_strips_exif_resizes_and_computes_blurhash(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pillow pipeline accepts PNG/JPEG/WEBP/GIF, strips EXIF, enforces dimensions/bytes, and emits BlurHash."""
    raw_jpg = _make_image_bytes("JPEG", size=(800, 600), exif_orientation=6)
    avatar = media_images.process_uploaded_image(raw_jpg, purpose="avatar")
    assert avatar.media_type == "image/jpeg"
    assert max(avatar.width, avatar.height) <= 400
    assert avatar.width < avatar.height  # EXIF orientation 6 transposed 800x600 -> portrait
    assert len(avatar.blurhash) >= 20
    with Image.open(io.BytesIO(avatar.body)) as cleaned:
        assert len(cleaned.getexif()) == 0

    header = media_images.process_uploaded_image(_make_image_bytes("PNG", size=(2400, 1200)), purpose="header")
    assert header.media_type == "image/png"
    assert header.width <= 1500 and header.height <= 500

    for fmt, mime in (("WEBP", "image/webp"), ("GIF", "image/gif")):
        out = media_images.process_uploaded_image(_make_image_bytes(fmt, size=(120, 80)), purpose="note")
        assert out.media_type == mime and (out.width, out.height) == (120, 80)

    bmp = io.BytesIO()
    Image.new("RGB", (32, 32), (10, 20, 30)).save(bmp, format="BMP")
    with pytest.raises(media_images.ImageValidationError) as exc_fmt:
        media_images.process_uploaded_image(bmp.getvalue(), purpose="note")
    assert exc_fmt.value.code == "unsupported_media_type"

    with pytest.raises(media_images.ImageValidationError) as exc_bad:
        media_images.process_uploaded_image(b"not an image", purpose="note")
    assert exc_bad.value.code == "invalid_image"

    monkeypatch.setattr(media_images, "AVATAR_MAX_BYTES", 100)
    with pytest.raises(media_images.ImageValidationError) as exc_big:
        media_images.process_uploaded_image(raw_jpg, purpose="avatar")
    assert exc_big.value.code == "file_too_large"


def test_schema_v78_and_v17_migrations_and_account_purge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """claire.db v78 and client.db v17 migrate idempotently and clean stored media on account purge."""
    main_path = tmp_path / "claire.db"
    client_path = tmp_path / "client.db"

    with monkeypatch.context() as m:
        m.setattr(dbm, "SCHEMA_VERSION", 77)
        m.setattr(dbm, "_migrate_v78_profile_media", lambda conn: None)
        conn = dbm.connect(main_path)
        dbm.init_db(conn)
        conn.close()

    for _ in range(2):
        conn = dbm.connect(main_path)
        try:
            dbm.init_db(conn)
            assert dbm.require_current_schema(conn) == dbm.SCHEMA_VERSION >= 78
            assert {"avatar_media_key", "header_media_key", "profile_fields_json", "indexable"} <= dbm._column_names(conn, "accounts")
            assert "federation_profile_media" in {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()

    with monkeypatch.context() as m:
        m.setattr(client_db, "CLIENT_SCHEMA_VERSION", 16)
        m.setattr(client_db, "_migrate_v17", lambda conn: None)
        client = client_db.connect_client_db(client_path)
        client.close()

    for _ in range(2):
        client = client_db.connect_client_db(client_path)
        try:
            assert client_db.stored_client_version(client) == client_db.CLIENT_SCHEMA_VERSION >= 17
            note_cols = {str(r[1]) for r in client.execute("PRAGMA table_info(federation_notes)")}
            assert "attachments_json" in note_cols
            assert "federation_media_uploads" in {str(r[0]) for r in client.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            client.close()

    # Verify AccountStore.purge removes profile and upload media files from disk.
    settings, alpha, _beta = _prepare(tmp_path / "purge")
    media_dir = settings.data_dir / "media"
    (media_dir / "federation" / "profile").mkdir(parents=True, exist_ok=True)
    (media_dir / "federation" / "uploads").mkdir(parents=True, exist_ok=True)
    avatar_file = media_dir / "federation" / "profile" / "a.png"
    upload_file = media_dir / "federation" / "uploads" / "u.png"
    avatar_file.write_bytes(b"img")
    upload_file.write_bytes(b"img")
    conn = dbm.connect_existing(settings.db_file)
    client = client_db.connect_client_db(client_db.client_db_path(settings.db_file))
    try:
        profile_media_store.set_profile_media(conn, account_id=alpha, slot="avatar", store_key="federation/profile/a.png", media_type="image/png", byte_size=3, width=10, height=10, blurhash="L00000", now=NOW)
        uploads_store.create_ready_image_upload(client, account_id=alpha, store_key="federation/uploads/u.png", media_type="image/png", byte_size=3, width=10, height=10, blurhash="L00000", alt_text="", focal_point=None, now=NOW)
        client.commit()
        conn.commit()
        client.close()
        accounts_store.AccountStore(conn).purge(alpha, data_dir=settings.data_dir, now=NOW + 1.0, skip_federated_delete=True)
        assert not avatar_file.exists()
        assert not upload_file.exists()
    finally:
        conn.close()


def test_e2e_profile_media_fields_and_indexable(env) -> None:
    """Avatar/header uploads, PropertyValue fields, and indexable persist, surface on ActorRecord, and serve publicly."""
    c, sc, raw = env.client, env.sidecar, env.raw
    initial = c.request("GET", PROFILE_PATH, session=env.alpha_session)
    assert initial.status_code == 200
    assert initial.json()["indexable"] is True and initial.json()["fields"] == []

    # Upload avatar and header.
    av_res = raw.post(f"{PROFILE_PATH}/avatar", headers={"Cookie": f"claire_session={env.alpha_session}", "Origin": PUBLIC_URL}, files={"file": ("avatar.png", _make_image_bytes("PNG", (600, 600)), "image/png")})
    assert av_res.status_code == 200
    av_meta = av_res.json()["avatar"]
    assert av_meta["width"] == 400 and av_meta["height"] == 400 and av_meta["blurhash"]

    hd_res = raw.post(f"{PROFILE_PATH}/header", headers={"Cookie": f"claire_session={env.alpha_session}", "Origin": PUBLIC_URL}, files={"file": ("header.webp", _make_image_bytes("WEBP", (2000, 1000)), "image/webp")})
    assert hd_res.status_code == 200
    hd_meta = hd_res.json()["header"]
    assert hd_meta["width"] <= 1500 and hd_meta["height"] <= 500

    # Update fields and indexable.
    too_many = [{"name": f"k{i}", "value": "v"} for i in range(5)]
    assert c.request("PATCH", PROFILE_PATH, session=env.alpha_session, json={"fields": too_many}).json()["error"] == "too_many_fields"
    patched = c.request("PATCH", PROFILE_PATH, session=env.alpha_session, json={"fields": [{"name": "Website", "value": "https://claire.example"}], "indexable": False})
    assert patched.status_code == 200
    assert patched.json()["indexable"] is False and patched.json()["fields"] == [{"name": "Website", "value": "https://claire.example"}]

    # ActorRecord and public media endpoint reflect all updates.
    actor_rec = sc.call("GET", f"/actors/{ALPHA_PUBLIC_ID}").json()
    assert actor_rec["icon"]["url"] == av_meta["url"]
    assert actor_rec["image"]["url"] == hd_meta["url"]
    assert actor_rec["fields"] == [{"name": "Website", "value": "https://claire.example"}]
    assert actor_rec["indexable"] is False

    av_path = av_meta["url"].replace(PUBLIC_URL, "")
    pub = raw.get(av_path)
    assert pub.status_code == 200 and pub.headers["content-type"].startswith("image/png")
    assert "sandbox" in pub.headers["content-security-policy"]

    # Outbox update_actor tasks were queued.
    tasks = sc.call("GET", "/outbox-tasks?limit=10").json()["tasks"]
    assert any(t["kind"] == "update_actor" for t in tasks)

    # Delete avatar removes record and stops serving.
    deleted = c.request("DELETE", f"{PROFILE_PATH}/avatar", session=env.alpha_session)
    assert deleted.status_code == 200 and deleted.json()["avatar"] is None
    assert raw.get(av_path).status_code == 404


def test_e2e_note_image_uploads_timeline_and_lookup(env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Note images upload synchronously, attach to notes, emit on NoteRecord/timeline, and surface in lookup."""
    c, sc, raw = env.client, env.sidecar, env.raw
    headers = {"Cookie": f"claire_session={env.alpha_session}", "Origin": PUBLIC_URL}

    media_ids: list[str] = []
    media_urls: list[str] = []
    for idx in range(5):
        up = raw.post(MEDIA_PATH, headers=headers, files={"file": (f"img{idx}.png", _make_image_bytes("PNG", (120, 90)), "image/png")}, data={"alt_text": f"Alt {idx}", "focal_point": "0.25,-0.5"})
        assert up.status_code == 201
        m = up.json()["media"]
        assert (m["kind"], m["status"], m["width"], m["height"], m["focal_point"]) == ("image", "ready", 120, 90, [0.25, -0.5])
        media_ids.append(m["id"])
        media_urls.append(m["url"])

    # Draft image is private to owner until attached to a note.
    draft_path = media_urls[0].replace(PUBLIC_URL, "")
    raw.cookies.clear()
    assert raw.get(draft_path).status_code == 404
    assert raw.get(draft_path, headers={"Cookie": f"claire_session={env.alpha_session}"}).status_code == 200
    raw.cookies.clear()

    # Update alt_text via PATCH.
    patched_m = c.request("PATCH", f"{MEDIA_PATH}/{media_ids[0]}", session=env.alpha_session, json={"alt_text": "Updated chart", "focal_point": [0.0, 0.5]})
    assert patched_m.status_code == 200 and patched_m.json()["media"]["alt_text"] == "Updated chart"

    # Rejects > 4 attachments on a note.
    too_many = c.request("POST", NOTES_PATH, session=env.alpha_session, json={"content": "too many", "media_ids": media_ids})
    assert too_many.status_code == 400 and too_many.json()["error"] == "too_many_attachments"

    # Attach 2 images and mark sensitive.
    created = c.request("POST", NOTES_PATH, session=env.alpha_session, json={"content": "With pictures", "media_ids": media_ids[:2], "media_alts": {media_ids[1]: "Second override"}, "sensitive": True})
    assert created.status_code == 201
    note = created.json()["note"]
    assert note["sensitive"] is True and len(note["media"]) == 2
    assert note["media"][0]["alt_text"] == "Updated chart" and note["media"][1]["alt_text"] == "Second override"

    # Now publicly fetchable on /media/federation/{id}.
    assert raw.get(draft_path).status_code == 200

    # NoteRecord (Contract 1.33) exposes attachments + sensitive to the sidecar.
    rec = sc.call("GET", f"/notes/{note['id']}").json()
    assert rec["sensitive"] is True and len(rec["attachments"]) == 2
    assert rec["attachments"][0]["url"] == media_urls[0] and rec["attachments"][0]["blurhash"]

    # Timeline API preserves integer attachments count and adds media list.
    tl_item = c.request("GET", TIMELINE_PATH, session=env.alpha_session).json()["items"][0]
    assert tl_item["attachments"] == 2 and len(tl_item["media"]) == 2 and tl_item["media"][0]["url"] == media_urls[0]

    # Lookup returns enriched actor fields (icon, image, fields, indexable) and post media.
    def _fake_lookup(target: str, actor_public_id: str, *, sidecar_url: str, service_key: bytes, now: float | None = None):
        if "notes/" in target:
            obj = federation_routes.TimelineObject(
                object_iri="https://remote.example/notes/888",
                url="https://remote.example/notes/888",
                type="Note",
                author=federation_routes.TimelineActor(iri="https://remote.example/users/dan", name="Dan", handle="@dan@remote.example"),
                name=None,
                summary=None,
                sensitive=False,
                content_html="<p>Chart</p>",
                language="en",
                published_at=NOW,
                updated_at=None,
                attachments=[federation_routes.TimelineAttachment(url="https://remote.example/media/1.png", media_type="image/png", name="Chart", width=400, height=300, blurhash="L6PZfSi_.AyE_3t7t7R**0o#DgR4")],
                context=None,
                in_reply_to=None,
                quote=None,
                quote_authorized=None,
            )
            return federation_lookup.LookupAnswer(result="object", reason=None, actor=None, object=obj)
        actor = federation_lookup.LookupActor(
            iri="https://remote.example/users/dan",
            type="Person",
            name="Dan",
            handle="@dan@remote.example",
            url="https://remote.example/@dan",
            summary_html="<p>Hi</p>",
            locked=False,
            followers=1,
            following=2,
            posts=3,
            icon="https://remote.example/media/avatar.png",
            image=None,
            fields=[federation_lookup.LookupActorField(name="Site", value_html='<a href="https://dan.example">dan.example</a>')],
            indexable=False,
        )
        return federation_lookup.LookupAnswer(result="actor", reason=None, actor=actor, object=None)

    monkeypatch.setattr(federation_lookup, "fetch_lookup", _fake_lookup)
    actor_res = c.request("POST", LOOKUP_PATH, session=env.alpha_session, json={"target": "@dan@remote.example"}).json()
    assert actor_res["actor"]["icon"].startswith("/media/remote/") and actor_res["actor"]["indexable"] is False
    assert actor_res["actor"]["fields"] == [{"name": "Site", "value": "dan.example", "url": "https://dan.example"}]

    post_res = c.request("POST", LOOKUP_PATH, session=env.alpha_session, json={"target": "https://remote.example/notes/888"}).json()
    assert len(post_res["media"]) == 1 and post_res["media"][0]["blurhash"] == "L6PZfSi_.AyE_3t7t7R**0o#DgR4"
    assert post_res["media"][0]["url"].startswith("/media/remote/")

    # Delete note removes attached media rows and stops serving.
    assert c.request("DELETE", f"{NOTES_PATH}/{note['id']}", session=env.alpha_session).status_code == 200
    assert raw.get(draft_path).status_code == 404


def test_media_daemon_validation_and_staging_interface(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Validate media_daemon kind inference, size/format bounds, HMAC signing, and staging cleanup."""
    assert media_daemon.infer_media_kind("clip.mp4", "application/octet-stream") == "video"
    assert media_daemon.infer_media_kind("song.opus", None) == "audio"
    assert media_daemon.infer_media_kind("pic.webp", "image/webp") == "image"
    assert media_daemon.infer_media_kind("doc.pdf", "application/pdf") is None

    assert media_daemon.validate_av_upload_input(b"mp4bytes", kind="video", filename="clip.MOV", content_type="video/quicktime") == "input.mov"
    assert media_daemon.validate_av_upload_input(b"audiobytes", kind="audio", filename=None, content_type="audio/mp4") == "input.m4a"
    with pytest.raises(media_daemon.MediaJobError) as too_big:
        media_daemon.validate_av_upload_input(b"x" * (media_daemon.AUDIO_MAX_BYTES + 1), kind="audio", filename="a.mp3", content_type="audio/mpeg")
    assert too_big.value.code == "file_too_large"
    with pytest.raises(media_daemon.MediaJobError) as bad_ext:
        media_daemon.validate_av_upload_input(b"data", kind="video", filename="evil.exe", content_type="video/mp4")
    assert bad_ext.value.code == "unsupported_media_type"

    key_file = tmp_path / "media.key"
    ensure_service_key(key_file)
    staging = tmp_path / "staging"
    monkeypatch.setenv("CLAIRE_MEDIA_DAEMON_URL", "http://media.internal:8792")
    monkeypatch.setenv("CLAIRE_MEDIA_KEY_FILE", str(key_file))
    monkeypatch.setenv("CLAIRE_MEDIA_STAGING_DIR", str(staging))
    cfg = media_daemon.media_daemon_config(tmp_path)

    captured: list[tuple[str, str, dict[str, str], bytes]] = []

    class _FakeResp:
        def __init__(self, code: int, body: dict[str, Any]):
            self.status_code = code
            self.content = json.dumps(body).encode("utf-8")

        def json(self) -> dict[str, Any]:
            return json.loads(self.content)

    class _FakeHttpxClient:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "_FakeHttpxClient":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def request(self, method: str, url: str, content: bytes | None = None, headers: dict[str, str] | None = None) -> _FakeResp:
            body = content or b""
            captured.append((method, url, headers or {}, body))
            if method == "POST":
                return _FakeResp(202, {"job_id": "fm_test1234", "status": "queued"})
            return _FakeResp(200, {"job_id": "fm_test1234", "status": "ready"})

    monkeypatch.setattr(media_daemon.httpx, "Client", _FakeHttpxClient)
    media_daemon.submit_job(cfg, job_id="fm_test1234", kind="video", raw_bytes=b"video-bytes", input_name="input.mp4")
    assert (staging / "fm_test1234" / "input.mp4").read_bytes() == b"video-bytes"
    method, url, hdrs, raw_body = captured[0]
    assert method == "POST" and url == "http://media.internal:8792/jobs"
    assert hdrs[SIGNATURE_HEADER] == sign_request(cfg.key, "POST", "/jobs", hdrs[TIMESTAMP_HEADER], raw_body, audience=AUDIENCE_MEDIA_DAEMON, nonce=hdrs[NONCE_HEADER])
    assert media_daemon.get_job(cfg, "fm_test1234")["status"] == "ready"
    media_daemon.cleanup_staging(cfg, "fm_test1234")
    assert not (staging / "fm_test1234").exists()


def test_e2e_async_video_audio_media_lifecycle(env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Video and audio uploads queue via the media daemon, poll to ready/failed, enforce note mutual exclusion, emit Contract 1.34 attachments, and clean up posters on delete."""
    c, sc, raw = env.client, env.sidecar, env.raw
    headers = {"Cookie": f"claire_session={env.alpha_session}", "Origin": PUBLIC_URL}

    # Missing CLAIRE_MEDIA_DAEMON_URL returns 503 media_processor_unavailable without storing a row.
    monkeypatch.delenv("CLAIRE_MEDIA_DAEMON_URL", raising=False)
    unavail = raw.post(MEDIA_PATH, headers=headers, files={"file": ("clip.mp4", b"raw-mp4", "video/mp4")})
    assert unavail.status_code == 503 and unavail.json()["error"] == "media_processor_unavailable"

    # Configure daemon URL and reusable staging/key.
    staging = env.settings.data_dir / "media_staging"
    key_path = media_service_key_path(env.settings.data_dir)
    ensure_service_key(key_path)
    monkeypatch.setenv("CLAIRE_MEDIA_DAEMON_URL", "http://media.local:8792")
    monkeypatch.setenv("CLAIRE_MEDIA_KEY_FILE", str(key_path))
    monkeypatch.setenv("CLAIRE_MEDIA_STAGING_DIR", str(staging))

    jobs_state: dict[str, list[dict[str, Any]]] = {}
    poster_jpeg = _make_image_bytes("JPEG", (160, 90), (20, 140, 80))

    def _fake_submit(cfg: media_daemon.MediaDaemonConfig, *, job_id: str, kind: str, raw_bytes: bytes, input_name: str) -> dict[str, Any]:
        job_dir = cfg.staging_dir / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / input_name).write_bytes(raw_bytes)
        if kind == "video":
            (job_dir / "output.mp4").write_bytes(b"ftypmp42-transcoded-video")
            (job_dir / "poster.jpg").write_bytes(poster_jpeg)
            jobs_state[job_id] = [
                {"job_id": job_id, "status": "processing", "output_name": None, "poster_name": None, "media_type": None, "byte_size": None, "width": None, "height": None, "duration": None, "error": None},
                {"job_id": job_id, "status": "ready", "output_name": "output.mp4", "poster_name": "poster.jpg", "media_type": "video/mp4", "byte_size": 25, "width": 1280, "height": 720, "duration": 12.5, "error": None},
            ]
        elif b"corrupt" in raw_bytes:
            jobs_state[job_id] = [{"job_id": job_id, "status": "failed", "output_name": None, "poster_name": None, "media_type": None, "byte_size": None, "width": None, "height": None, "duration": None, "error": "transcode_failed"}]
        else:
            (job_dir / "output.mp3").write_bytes(b"ID3-audio-payload")
            jobs_state[job_id] = [{"job_id": job_id, "status": "ready", "output_name": "output.mp3", "poster_name": None, "media_type": "audio/mpeg", "byte_size": 17, "width": None, "height": None, "duration": 4.2, "error": None}]
        return {"job_id": job_id, "status": "queued"}

    def _fake_get(cfg: media_daemon.MediaDaemonConfig, job_id: str) -> dict[str, Any]:
        seq = jobs_state[job_id]
        return seq.pop(0) if len(seq) > 1 else seq[0]

    deleted_jobs: list[str] = []
    monkeypatch.setattr("claire.api.accounts_routes.federation_profile.submit_job", _fake_submit)
    monkeypatch.setattr("claire.api.accounts_routes.federation_profile.get_job", _fake_get)
    monkeypatch.setattr("claire.api.accounts_routes.federation_profile.delete_job", lambda _cfg, jid: deleted_jobs.append(jid))

    # Upload video -> 202 queued.
    up_v = raw.post(MEDIA_PATH, headers=headers, files={"file": ("clip.mov", b"quicktime-bytes", "video/quicktime")}, data={"alt_text": "Demo clip"})
    assert up_v.status_code == 202
    vid = up_v.json()["media"]
    vid_id = vid["id"]
    assert (vid["kind"], vid["status"], vid["poster_url"], vid["duration"], vid["error"]) == ("video", "queued", None, None, None)

    # Cannot attach before ready.
    not_ready = c.request("POST", NOTES_PATH, session=env.alpha_session, json={"content": "Early", "media_ids": [vid_id]})
    assert not_ready.status_code == 400 and not_ready.json()["error"] == "media_not_ready"

    # Poll 1 -> processing, Poll 2 -> ready with poster_url + BlurHash.
    p1 = c.request("GET", f"{MEDIA_PATH}/{vid_id}", session=env.alpha_session)
    assert p1.status_code == 200 and p1.json()["media"]["status"] == "processing"
    p2 = c.request("GET", f"{MEDIA_PATH}/{vid_id}", session=env.alpha_session)
    assert p2.status_code == 200
    v_ready = p2.json()["media"]
    assert (v_ready["status"], v_ready["media_type"], v_ready["width"], v_ready["height"], v_ready["duration"]) == ("ready", "video/mp4", 1280, 720, 12.5)
    assert v_ready["poster_url"] == f"{PUBLIC_URL}/media/federation/{vid_id}/poster"
    assert v_ready["blurhash"]
    assert vid_id in deleted_jobs and not (staging / vid_id).exists()

    # Draft video & poster are private to owner before note attachment.
    vid_path = v_ready["url"].replace(PUBLIC_URL, "")
    poster_path = v_ready["poster_url"].replace(PUBLIC_URL, "")
    raw.cookies.clear()
    assert raw.get(vid_path).status_code == 404 and raw.get(poster_path).status_code == 404
    assert raw.get(poster_path, headers={"Cookie": f"claire_session={env.alpha_session}"}).status_code == 200
    raw.cookies.clear()

    # Upload still image and failed audio.
    up_img = raw.post(MEDIA_PATH, headers=headers, files={"file": ("still.png", _make_image_bytes("PNG", (64, 64)), "image/png")})
    assert up_img.status_code == 201
    img_id = up_img.json()["media"]["id"]

    up_bad = raw.post(MEDIA_PATH, headers=headers, files={"file": ("bad.mp3", b"corrupt-audio", "audio/mpeg")})
    assert up_bad.status_code == 202
    bad_poll = c.request("GET", f"{MEDIA_PATH}/{up_bad.json()['media']['id']}", session=env.alpha_session).json()["media"]
    assert bad_poll["status"] == "failed" and bad_poll["error"] == "transcode_failed"

    # Mutual exclusion: cannot mix image + video, and cannot attach 2 videos.
    mixed = c.request("POST", NOTES_PATH, session=env.alpha_session, json={"content": "Mixed", "media_ids": [img_id, vid_id]})
    assert mixed.status_code == 400 and mixed.json()["error"] == "mixed_media_kinds"

    up_v2 = raw.post(MEDIA_PATH, headers=headers, files={"file": ("clip2.mp4", b"mp4-2", "video/mp4")})
    vid2_id = up_v2.json()["media"]["id"]
    c.request("GET", f"{MEDIA_PATH}/{vid2_id}", session=env.alpha_session)
    c.request("GET", f"{MEDIA_PATH}/{vid2_id}", session=env.alpha_session)
    two_vids = c.request("POST", NOTES_PATH, session=env.alpha_session, json={"content": "Two", "media_ids": [vid_id, vid2_id]})
    assert two_vids.status_code == 400 and two_vids.json()["error"] == "too_many_attachments"

    # Attach 1 video -> NoteRecord (1.34) + Timeline + public poster URL.
    created_v = c.request("POST", NOTES_PATH, session=env.alpha_session, json={"content": "Video post", "media_ids": [vid_id]})
    assert created_v.status_code == 201
    note_v = created_v.json()["note"]
    assert note_v["media"][0]["kind"] == "video" and note_v["media"][0]["poster_url"] == v_ready["poster_url"] and note_v["media"][0]["duration"] == 12.5
    raw.cookies.clear()
    poster_get = raw.get(poster_path)
    assert poster_get.status_code == 200 and poster_get.headers["content-type"] == "image/jpeg"

    rec_v = sc.call("GET", f"/notes/{note_v['id']}").json()
    assert rec_v["attachments"][0]["kind"] == "video"
    assert rec_v["attachments"][0]["poster_url"] == v_ready["poster_url"]
    assert rec_v["attachments"][0]["duration"] == 12.5
    assert rec_v["attachments"][0]["blurhash"] == v_ready["blurhash"]

    tl_v = c.request("GET", TIMELINE_PATH, session=env.alpha_session).json()["items"][0]
    assert tl_v["attachments"] == 1 and tl_v["media"][0]["kind"] == "video" and tl_v["media"][0]["poster_url"] == v_ready["poster_url"] and tl_v["media"][0]["duration"] == 12.5

    # Audio upload -> ready -> note.
    up_aud = raw.post(MEDIA_PATH, headers=headers, files={"file": ("voice.mp3", b"valid-audio", "audio/mpeg")})
    assert up_aud.status_code == 202
    aud_ready = c.request("GET", f"{MEDIA_PATH}/{up_aud.json()['media']['id']}", session=env.alpha_session).json()["media"]
    assert (aud_ready["kind"], aud_ready["status"], aud_ready["media_type"], aud_ready["poster_url"], aud_ready["duration"]) == ("audio", "ready", "audio/mpeg", None, 4.2)
    created_a = c.request("POST", NOTES_PATH, session=env.alpha_session, json={"content": "Audio post", "media_ids": [aud_ready["id"]]})
    assert created_a.status_code == 201 and created_a.json()["note"]["media"][0]["kind"] == "audio"

    # Lookup proxies both remote video url and poster_url.
    def _fake_lookup(target: str, actor_public_id: str, *, sidecar_url: str, service_key: bytes, now: float | None = None):
        obj = federation_routes.TimelineObject(
            object_iri="https://remote.example/notes/999",
            url="https://remote.example/notes/999",
            type="Note",
            author=federation_routes.TimelineActor(iri="https://remote.example/users/dan", name="Dan", handle="@dan@remote.example"),
            name=None,
            summary=None,
            sensitive=False,
            content_html="<p>Remote video</p>",
            language="en",
            published_at=NOW,
            updated_at=None,
            attachments=[federation_routes.TimelineAttachment(url="https://remote.example/media/v.mp4", kind="video", media_type="video/mp4", name="Clip", width=1280, height=720, blurhash="L6PZfSi_.AyE_3t7t7R**0o#DgR4", poster_url="https://remote.example/media/p.jpg", duration=8.5)],
            context=None,
            in_reply_to=None,
            quote=None,
            quote_authorized=None,
        )
        return federation_lookup.LookupAnswer(result="object", reason=None, actor=None, object=obj)

    monkeypatch.setattr(federation_lookup, "fetch_lookup", _fake_lookup)
    post_res = c.request("POST", LOOKUP_PATH, session=env.alpha_session, json={"target": "https://remote.example/notes/999"}).json()
    assert post_res["media"][0]["kind"] == "video" and post_res["media"][0]["duration"] == 8.5
    assert post_res["media"][0]["url"].startswith("/media/remote/") and post_res["media"][0]["poster_url"].startswith("/media/remote/")

    # Deleting video note removes both video blob and poster blob.
    assert c.request("DELETE", f"{NOTES_PATH}/{note_v['id']}", session=env.alpha_session).status_code == 200
    assert raw.get(vid_path).status_code == 404 and raw.get(poster_path).status_code == 404


def _make_heic_bytes(size: tuple[int, int] = (80, 60), *, alpha: bool = False, exif_orientation: int | None = None) -> bytes:
    mode = "RGBA" if alpha else "RGB"
    color: tuple[int, ...] = (40, 120, 200, 180) if alpha else (40, 120, 200)
    img = Image.new(mode, size, color)
    heif_file = pillow_heif.from_pillow(img)
    buf = io.BytesIO()
    if exif_orientation is not None:
        exif = Image.Exif()
        exif[274] = exif_orientation
        exif[305] = "SecretPhoneTool"
        heif_file.save(buf, exif=exif.tobytes())
    else:
        heif_file.save(buf)
    return buf.getvalue()


def test_process_uploaded_image_converts_avif_and_heic_inputs() -> None:
    """AVIF and HEIC/HEIF inputs decode via Pillow/pillow-heif, strip EXIF, preserve alpha as PNG or save opaque as JPEG, and emit BlurHash."""
    avif_rgb = _make_image_bytes("AVIF", size=(120, 80))
    out_avif_rgb = media_images.process_uploaded_image(avif_rgb, purpose="note")
    assert (out_avif_rgb.media_type, out_avif_rgb.extension, out_avif_rgb.width, out_avif_rgb.height) == ("image/jpeg", ".jpg", 120, 80)
    assert len(out_avif_rgb.blurhash) >= 20

    avif_rgba_buf = io.BytesIO()
    Image.new("RGBA", (90, 60), (20, 160, 80, 140)).save(avif_rgba_buf, format="AVIF")
    out_avif_rgba = media_images.process_uploaded_image(avif_rgba_buf.getvalue(), purpose="note")
    assert (out_avif_rgba.media_type, out_avif_rgba.extension) == ("image/png", ".png")
    with Image.open(io.BytesIO(out_avif_rgba.body)) as cleaned:
        assert "A" in cleaned.getbands()

    heic_rgb = _make_heic_bytes(size=(80, 60), exif_orientation=6)
    out_heic_rgb = media_images.process_uploaded_image(heic_rgb, purpose="note")
    assert (out_heic_rgb.media_type, out_heic_rgb.extension) == ("image/jpeg", ".jpg")
    assert out_heic_rgb.width < out_heic_rgb.height
    with Image.open(io.BytesIO(out_heic_rgb.body)) as cleaned:
        assert len(cleaned.getexif()) == 0

    heic_rgba = _make_heic_bytes(size=(70, 50), alpha=True)
    out_heic_rgba = media_images.process_uploaded_image(heic_rgba, purpose="note")
    assert (out_heic_rgba.media_type, out_heic_rgba.extension) == ("image/png", ".png")
    with Image.open(io.BytesIO(out_heic_rgba.body)) as cleaned:
        assert "A" in cleaned.getbands()

    assert media_daemon.infer_media_kind("photo.heic", "application/octet-stream") == "image"
    assert media_daemon.infer_media_kind("photo.avif", None) == "image"


def test_avif_and_heic_uploads_across_note_and_profile_routes(env: Any) -> None:
    """POST /api/federation/media and profile avatar/header routes accept AVIF and HEIC inputs and serve universal outputs."""
    c, raw = env.client, env.raw
    headers = {"Origin": PUBLIC_URL, "Cookie": f"claire_session={env.alpha_session}"}

    heic_up = raw.post(MEDIA_PATH, headers=headers, files={"file": ("camera.heic", _make_heic_bytes((80, 60), exif_orientation=6), "application/octet-stream")})
    assert heic_up.status_code == 201
    heic_media = heic_up.json()["media"]
    assert (heic_media["kind"], heic_media["status"], heic_media["media_type"]) == ("image", "ready", "image/jpeg")
    assert heic_media["width"] < heic_media["height"] and len(heic_media["blurhash"]) >= 20

    avif_rgba_buf = io.BytesIO()
    Image.new("RGBA", (64, 48), (10, 90, 210, 128)).save(avif_rgba_buf, format="AVIF")
    avif_up = raw.post(MEDIA_PATH, headers=headers, files={"file": ("graphic.avif", avif_rgba_buf.getvalue(), "image/avif")})
    assert avif_up.status_code == 201
    assert avif_up.json()["media"]["media_type"] == "image/png"

    av_res = raw.post(f"{PROFILE_PATH}/avatar", headers=headers, files={"file": ("avatar.avif", _make_image_bytes("AVIF", (600, 600)), "image/avif")})
    assert av_res.status_code == 200
    avatar = av_res.json()["avatar"]
    assert avatar["media_type"] == "image/jpeg" and max(avatar["width"], avatar["height"]) <= 400

    hd_res = raw.post(f"{PROFILE_PATH}/header", headers=headers, files={"file": ("banner.heic", _make_heic_bytes((1800, 600)), "application/octet-stream")})
    assert hd_res.status_code == 200
    hdr = hd_res.json()["header"]
    assert hdr["media_type"] == "image/jpeg" and hdr["width"] <= 1500 and hdr["height"] <= 500

    created_note = c.request("POST", NOTES_PATH, session=env.alpha_session, json={"content": "HEIC photo", "media_ids": [heic_media["id"]]})
    assert created_note.status_code == 201 and created_note.json()["note"]["media"][0]["media_type"] == "image/jpeg"

    raw.cookies.clear()
    fetched = raw.get(hdr["url"].replace(PUBLIC_URL, ""))
    assert fetched.status_code == 200 and fetched.headers["content-type"] == "image/jpeg"
    fetched_note_img = raw.get(heic_media["url"].replace(PUBLIC_URL, ""))
    assert fetched_note_img.status_code == 200 and fetched_note_img.headers["content-type"] == "image/jpeg"


def test_e2e_hashlink_media_digests_and_streaming(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Profile avatar, note image, and async video/poster emit SHA-256 multibase digests and stream via /hashlink/{digest} when public."""
    c, sc, raw = env.client, env.sidecar, env.raw
    headers = {"Cookie": f"claire_session={env.alpha_session}", "Origin": PUBLIC_URL}

    # 1. Avatar upload populates ActorMedia.digest_multibase and streams via GET/HEAD/Range.
    av_res = raw.post(f"{PROFILE_PATH}/avatar", headers=headers, files={"file": ("avatar.png", _make_image_bytes("PNG", (64, 64), (12, 80, 160)), "image/png")})
    assert av_res.status_code == 200
    actor_doc = sc.call("GET", f"/actors/{ALPHA_PUBLIC_ID}").json()
    av_digest = actor_doc["icon"]["digest_multibase"]
    assert av_digest and portable.is_valid_sha256_multibase(av_digest)
    av_get = sc.call("GET", f"/hashlink/{av_digest}")
    assert av_get.status_code == 200 and av_get.headers["content-type"] == "image/png"
    assert portable.sha256_multibase(av_get.content) == av_digest
    av_head = sc.call("HEAD", f"/hashlink/{av_digest}")
    assert av_head.status_code == 200 and av_head.headers["content-length"] == str(len(av_get.content)) and av_head.content == b""

    target_range = f"{INTERNAL_PREFIX}/hashlink/{av_digest}"
    ranged = sc.client.request("GET", target_range, headers={**signed_headers(sc.key, "GET", target_range, b"", audience=AUDIENCE_FEDERATION_API), "Range": "bytes=0-15"})
    assert ranged.status_code == 206 and ranged.headers["content-range"] == f"bytes 0-15/{len(av_get.content)}" and ranged.content == av_get.content[:16]
    bad_range = sc.client.request("GET", target_range, headers={**signed_headers(sc.key, "GET", target_range, b"", audience=AUDIENCE_FEDERATION_API), "Range": "bytes=999999-1000000"})
    assert bad_range.status_code == 416

    # 2. Unattached note image stays private (404 on /hashlink/{digest}); attaching exposes it; deleting hides it again.
    up_img = raw.post(MEDIA_PATH, headers=headers, files={"file": ("photo.png", _make_image_bytes("PNG", (80, 60), (200, 40, 20)), "image/png")})
    assert up_img.status_code == 201
    img_id = up_img.json()["media"]["id"]
    img_bytes = raw.get(up_img.json()["media"]["url"].replace(PUBLIC_URL, ""), headers={"Cookie": f"claire_session={env.alpha_session}"}).content
    img_digest = portable.sha256_multibase(img_bytes)
    assert sc.call("GET", f"/hashlink/{img_digest}").status_code == 404

    created = c.request("POST", NOTES_PATH, session=env.alpha_session, json={"content": "With hashlink image", "media_ids": [img_id]})
    assert created.status_code == 201
    note_id = created.json()["note"]["id"]
    note_rec = sc.call("GET", f"/notes/{note_id}").json()
    assert note_rec["attachments"][0]["digest_multibase"] == img_digest
    assert note_rec["attachments"][0]["poster_digest_multibase"] is None
    img_hl = sc.call("GET", f"/hashlink/{img_digest}")
    assert img_hl.status_code == 200 and img_hl.headers["content-type"] == "image/png" and img_hl.content == img_bytes

    assert c.request("DELETE", f"{NOTES_PATH}/{note_id}", session=env.alpha_session).status_code == 200
    assert sc.call("GET", f"/hashlink/{img_digest}").status_code == 404

    # 3. Video + poster completion populates both digest_multibase and poster_digest_multibase and serves both when attached.
    staging = env.settings.data_dir / "media_staging"
    key_path = media_service_key_path(env.settings.data_dir)
    ensure_service_key(key_path)
    monkeypatch.setenv("CLAIRE_MEDIA_DAEMON_URL", "http://media.local:8792")
    monkeypatch.setenv("CLAIRE_MEDIA_KEY_FILE", str(key_path))
    monkeypatch.setenv("CLAIRE_MEDIA_STAGING_DIR", str(staging))
    video_bytes = b"ftypmp42-hashlink-video"
    poster_jpeg = _make_image_bytes("JPEG", (120, 80), (15, 130, 90))
    monkeypatch.setattr("claire.api.accounts_routes.federation_profile.submit_job", lambda cfg, *, job_id, kind, raw_bytes, input_name: (cfg.staging_dir / job_id).mkdir(parents=True, exist_ok=True) or (cfg.staging_dir / job_id / "out.mp4").write_bytes(video_bytes) and (cfg.staging_dir / job_id / "poster.jpg").write_bytes(poster_jpeg) and {"job_id": job_id, "status": "queued"})
    monkeypatch.setattr("claire.api.accounts_routes.federation_profile.get_job", lambda _cfg, job_id: {"job_id": job_id, "status": "ready", "output_name": "out.mp4", "poster_name": "poster.jpg", "media_type": "video/mp4", "byte_size": len(video_bytes), "width": 120, "height": 80, "duration": 3.0, "error": None})
    monkeypatch.setattr("claire.api.accounts_routes.federation_profile.delete_job", lambda _cfg, _jid: None)

    up_vid = raw.post(MEDIA_PATH, headers=headers, files={"file": ("clip.mp4", b"raw-video", "video/mp4")})
    assert up_vid.status_code == 202
    vid_id = up_vid.json()["media"]["id"]
    assert c.request("GET", f"{MEDIA_PATH}/{vid_id}", session=env.alpha_session).json()["media"]["status"] == "ready"
    vid_note = c.request("POST", NOTES_PATH, session=env.alpha_session, json={"content": "Video hashlink", "media_ids": [vid_id]})
    assert vid_note.status_code == 201
    vid_rec = sc.call("GET", f"/notes/{vid_note.json()['note']['id']}").json()
    vid_digest = portable.sha256_multibase(video_bytes)
    poster_digest = portable.sha256_multibase(poster_jpeg)
    assert vid_rec["attachments"][0]["digest_multibase"] == vid_digest
    assert vid_rec["attachments"][0]["poster_digest_multibase"] == poster_digest
    assert sc.call("GET", f"/hashlink/{vid_digest}").content == video_bytes
    poster_hl = sc.call("GET", f"/hashlink/{poster_digest}")
    assert poster_hl.status_code == 200 and poster_hl.headers["content-type"] == "image/jpeg" and poster_hl.content == poster_jpeg
    assert sc.call("GET", "/hashlink/not-a-valid-digest").status_code == 404
    assert sc.call("GET", f"/hashlink/{portable.sha256_multibase(b'missing')}").status_code == 404


def test_orphan_hashes_keeps_remote_actor_icon_and_image_urls(tmp_path: Path) -> None:
    """Verify federation_media.orphan_hashes preserves media referenced by cached remote actor icon_url and image_url."""
    cpath = tmp_path / "client.db"
    conn = client_db.connect_client_db(cpath)
    try:
        icon_url = "https://remote.example/media/avatar.png"
        image_url = "https://remote.example/media/banner.png"
        unused_url = "https://remote.example/media/unused.png"
        media_records.register_urls(conn, [icon_url, image_url, unused_url], now=NOW)
        actors_store.upsert_remote_actor(
            conn,
            "https://remote.example/users/carol",
            icon_url=icon_url,
            image_url=image_url,
            full_fetch=True,
            now=NOW,
        )
        conn.commit()
        assert media_records.orphan_hashes(conn) == [media_records.url_hash(unused_url)]
    finally:
        conn.close()


def test_remote_media_fallback_public_vs_owner_tokens(env: Any) -> None:
    """Verify /media/remote/{url_hash} allows account_id=0 public tokens without a session while rejecting anonymous or mismatched owner tokens."""
    import asyncio

    raw = env.raw
    remote_url = "https://remote.example/media/avatar-public.png"
    url_hash = media_records.url_hash(remote_url)
    img_bytes = _make_image_bytes("PNG", (32, 32), (10, 100, 200))

    cpath = client_db.client_db_path(env.settings.db_file)
    conn = client_db.connect_client_db(cpath)
    try:
        media_records.register_urls(conn, [remote_url], now=NOW)
        media_records.set_result(conn, url_hash, state="stored", media_type="image/png", byte_size=len(img_bytes), now=NOW)
        conn.commit()
    finally:
        conn.close()

    asyncio.run(get_media_store(env.settings).put(media_records.store_key(url_hash), img_bytes, "image/png"))
    sec_svc = getattr(env.settings, "secret_service", None)
    public_tok = media_proxy.create_media_token(0, url_hash, secret_service=sec_svc)
    alpha_tok = media_proxy.create_media_token(env.alpha, url_hash, secret_service=sec_svc)
    beta_session = _session(env.settings, env.beta)

    raw.cookies.clear()
    # Public capability token (account_id=0) succeeds anonymously on GET and HEAD.
    pub_get = raw.get(f"/media/remote/{url_hash}?t={public_tok}")
    assert pub_get.status_code == 200 and pub_get.content == img_bytes
    pub_head = raw.head(f"/media/remote/{url_hash}?t={public_tok}")
    assert pub_head.status_code == 200

    # Missing token fails closed.
    assert raw.get(f"/media/remote/{url_hash}").status_code == 404
    # Owner-scoped token (token_acct > 0) fails anonymously or with a mismatched session, succeeds with matching owner session.
    assert raw.get(f"/media/remote/{url_hash}?t={alpha_tok}").status_code == 404
    assert raw.get(f"/media/remote/{url_hash}?t={alpha_tok}", headers={"Cookie": f"claire_session={beta_session}"}).status_code == 404
    assert raw.get(f"/media/remote/{url_hash}?t={alpha_tok}", headers={"Cookie": f"claire_session={env.alpha_session}"}).status_code == 200

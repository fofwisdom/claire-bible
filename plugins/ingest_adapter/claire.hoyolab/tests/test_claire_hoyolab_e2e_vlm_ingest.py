"""End-to-End (E2E) test for HoYoLAB article ingestion with VLM image transcription."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from claire.core.config import Settings
from claire.ingest.service import IngestService
from claire.store import db as dbm

from tests.js_i18n import js_i18n_prelude
from claire.plugin_sdk.testing import load_plugin

FOLDER = Path(__file__).resolve().parents[1]
MOD = "claire_plugins.ingest_adapter.claire_hoyolab.hoyolab"


@pytest.fixture(autouse=True)
def plugin(monkeypatch):
    loaded = load_plugin(FOLDER)
    loaded.install(monkeypatch)
    return loaded


def test_e2e_hoyolab_article_vlm_ingestion(tmp_path: Path):
    """E2E test verifying complete pipeline: classification, HoYoLAB fetch, VLM transcription, and vault export."""
    db_file = tmp_path / "claire_e2e.db"

    settings = Settings(
        db_path=str(db_file),
        provider="mock",
        environment="development",
        # The preferred languages of the job (a new database has no server default language).
        preferred_languages="ko",
        enable_vlm_transcription=True,
    )

    article_url = "https://www.hoyolab.com/article/46898605"
    mock_post_payload = {
        "post": {
            "post_id": "46898605",
            "subject": "[동방의 흙모래] 가디언 정보",
            "content": "",
            "structured_content": json.dumps([
                {"insert": "Record of answers.\n"},
                {"insert": {"image": "https://upload-os-bbs.hoyolab.com/upload/community/card1.jpg"}},
                {"insert": {"image": "https://upload-os-bbs.hoyolab.com/upload/community/card2.jpg"}},
            ]),
            "created_at": 1727500000,
        },
        "user": {"nickname": "Honkai: Star Rail"},
        "topics": [{"name": "Honkai: Star Rail"}],
        "image_list": [
            {"url": "https://upload-os-bbs.hoyolab.com/upload/community/card1.jpg", "width": 900, "height": 1200},
            {"url": "https://upload-os-bbs.hoyolab.com/upload/community/card2.jpg", "width": 900, "height": 1200},
        ],
    }

    mock_client = MagicMock()
    mock_client.get_post.return_value = mock_post_payload

    with patch(f"{MOD}.HoYoLabClient", return_value=mock_client), patch(
        "claire.core.config.get_settings", return_value=settings
    ):
        service = IngestService(settings=settings)
        report = service.ingest(article_url, source="e2e-test")

        mock_client.get_post.assert_called_once_with("46898605", lang="ko-kr")

        # 1. Pipeline execution status
        assert report.error is None
        assert report.source_type == "hoyolab"
        assert report.document_id is not None
        assert report.title == "[동방의 흙모래] 가디언 정보"
        assert report.vlm_transcribed is True
        assert report.vlm_images_count == 2
        assert report.vlm_language == "ko"
        assert "🖼️ 이미지 전사(VLM) (2장) [ko]" in report.telegram_summary()

        # 2. Database persistence verification
        conn = dbm.connect(str(db_file))
        try:
            doc = dbm.get_document(conn, report.document_id, kb_id=dbm.ANY_KB)
            assert doc is not None
            assert doc.source_type == "hoyolab"
            assert doc.canonical_url == "https://hoyolab.com/article/46898605"
            assert "Infographic & Image Transcription" in doc.raw_text
            assert "Card 1" in doc.raw_text
            assert "Card 2" in doc.raw_text
            assert doc.meta.get("vlm_transcribed") is True
            assert doc.meta.get("vlm_images_count") == 2
            assert doc.meta.get("vlm_language") == "ko"

            # 2-1. Docmeta presentation contract & UI verification
            from claire.store.queries import document_detail
            from bible.web.pages import inline_bundles
            from claire_bible.web.pages import WORKSPACE_HTML, shared_html

            detail = document_detail(conn, report.document_id)
            assert detail is not None
            assert detail["vlm_transcribed"] is True
            assert detail["vlm_language"] == "ko"
            # The server sends the linked form of the page; the standalone form has the content of its page bundles (doc_view.js) in the page.
            rendered_page = inline_bundles(shared_html(detail))
            assert ".vlm-tag" in rendered_page
            assert 'iconHtml("image") + " "' in rendered_page and "reader.tag.vlm_label" in rendered_page
            assert '"vlm_language": "ko"' in rendered_page

            import subprocess

            start = WORKSPACE_HTML.index("function docMetaHtml(dc){")
            end = WORKSPACE_HTML.index("function renderReader(dc){")
            fn = WORKSPACE_HTML[start:end]
            js = f"""
            function esc(s){{ return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }}
            {fn}
            const d = {json.dumps(detail)};
            console.log(docMetaHtml(d));
            """
            res = subprocess.run(["node", "-e", js_i18n_prelude() + js], capture_output=True, text=True, check=True)
            assert '<span data-icon="image"></span> Image transcription (2 images)' in res.stdout
            assert "vlm-tag" in res.stdout
            assert "Document written with image transcription (VLM: ko)" in res.stdout

            # Entities and relationships created
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM entities")
            entity_count = cur.fetchone()[0]
            assert entity_count > 0
        finally:
            conn.close()




def test_e2e_hoyolab_vlm_ingest_merges_with_existing_entities(tmp_path: Path):
    """E2E test verifying VLM-extracted entities merge into existing graph entities without isolation."""
    from claire.ontology.base import Entity
    from claire.extract.provider import ExtractedEntity, ExtractionResult

    db_file = tmp_path / "claire_lore_e2e.db"

    # Pre-seed existing entities with Person type in knowledge base
    conn = dbm.connect(str(db_file))
    try:
        dbm.init_db(conn)
        e_trailblazer = Entity(
            id="ent_trailblazer_001",
            type="Person",
            name="개척자",
            aliases=["Trailblazer"],
            observations=["은하열차의 개척자"],
            sources=["doc_intro"],
        )
        e_aha = Entity(
            id="ent_aha_001",
            type="Person",
            name="Aha",
            aliases=["환락의 에이언즈"],
            observations=["환락의 에이언즈"],
            sources=["doc_intro"],
        )
        dbm.upsert_entity(conn, e_trailblazer)
        dbm.upsert_entity(conn, e_aha)
        conn.commit()
    finally:
        conn.close()

    # Settings follow preferred_languages without dedicated vlm_language
    settings = Settings(
        db_path=str(db_file),
        provider="mock",
        environment="development",
        preferred_languages="ko",
        enable_vlm_transcription=True,
    )

    article_url = "https://www.hoyolab.com/article/46898605"
    mock_post_payload = {
        "post": {
            "post_id": "46898605",
            "subject": "아하의 대답",
            "content": "",
            "structured_content": json.dumps([
                {"insert": "Record of Aha answers.\n"},
                {"insert": {"image": "https://upload-os-bbs.hoyolab.com/upload/community/card_aha.jpg"}},
            ]),
            "created_at": 1727500000,
        },
        "user": {"nickname": "Honkai: Star Rail"},
        "topics": [{"name": "Honkai: Star Rail"}],
        "image_list": [
            {"url": "https://upload-os-bbs.hoyolab.com/upload/community/card_aha.jpg", "width": 900, "height": 1200},
        ],
    }

    mock_client = MagicMock()
    mock_client.get_post.return_value = mock_post_payload

    # Mock extraction result simulating LLM extracting Concept types
    mock_extraction = ExtractionResult(
        entities=[
            ExtractedEntity(
                name="개척자",
                type="Concept",
                aliases=["Trailblazer"],
                observations=["아하에게 아키비리에 대해 질문한 개척자"],
            ),
            ExtractedEntity(
                name="아하",
                type="Concept",
                aliases=["Aha", "환락의 에이언즈"],
                observations=["환월 게임을 통해 탐식을 해체한 환락의 에이언즈"],
            ),
        ],
        relations=[],
    )

    with patch(f"{MOD}.HoYoLabClient", return_value=mock_client), \
         patch("claire.extract.provider.MockProvider.extract", return_value=mock_extraction), \
         patch("claire.core.config.get_settings", return_value=settings):
        service = IngestService(settings=settings)
        report = service.ingest(article_url, source="e2e-lore-test")

        # 1. Pipeline execution status
        assert report.error is None
        assert report.document_id is not None
        assert report.vlm_transcribed is True
        assert report.vlm_language == "ko"

        # 2. Key resolution verification: entities MUST be linked, not created afresh
        assert report.entities_linked == 2
        assert report.entities_created == 0
        assert "개척자" in report.linked_entity_names
        assert "Aha" in report.linked_entity_names or "아하" in report.linked_entity_names

        # 3. Database integrity verification: no duplicate nodes created
        conn = dbm.connect(str(db_file))
        try:
            # 개척자 node is unique and merged
            tb_nodes = dbm.find_entities_by_name_or_alias(conn, "개척자", kb_id=dbm.ANY_KB)
            assert len(tb_nodes) == 1
            assert tb_nodes[0].id == "ent_trailblazer_001"
            assert report.document_id in tb_nodes[0].sources
            assert "아하에게 아키비리에 대해 질문한 개척자" in tb_nodes[0].observations

            # Aha node is unique and merged via alias match
            aha_nodes = dbm.find_entities_by_name_or_alias(conn, "aha", kb_id=dbm.ANY_KB)
            assert len(aha_nodes) == 1
            assert aha_nodes[0].id == "ent_aha_001"
            assert report.document_id in aha_nodes[0].sources
            assert "아하" in aha_nodes[0].aliases
            assert "환월 게임을 통해 탐식을 해체한 환락의 에이언즈" in aha_nodes[0].observations

            # Total entities in DB must still be exactly 2
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM entities")
            assert cur.fetchone()[0] == 2
        finally:
            conn.close()

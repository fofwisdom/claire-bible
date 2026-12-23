"""Unit tests for deterministic mechanical language detection and M1 store/schema contracts."""

from __future__ import annotations

import concurrent.futures
import sqlite3
from pathlib import Path

import pytest

from claire.feeds.parse import parse_feed
from claire.store import client_db, db as dbm, document_renditions as renditions_store, feeds as feeds_store
from claire.store.queries import document_detail, documents_list, node_detail, theme_documents_list
from claire.ontology.base import Document
from claire.translation.detect import (
    _ARABIC_IDENT,
    _CYRILLIC_IDENT,
    _DEVANAGARI_IDENT,
    _LATIN_IDENT,
    _SIMP_ONLY,
    _TRAD_ONLY,
    detect_language,
    normalize_bcp47,
    resolve_content_language,
    strip_for_language_detection,
)


def test_py3langid_label_subsets_and_disjoint_han_sets() -> None:
    assert "no" in _LATIN_IDENT.labels
    assert "nb" not in _LATIN_IDENT.labels
    for ident in (_LATIN_IDENT, _CYRILLIC_IDENT, _ARABIC_IDENT, _DEVANAGARI_IDENT):
        assert len(ident.labels) > 0
    assert _SIMP_ONLY.isdisjoint(_TRAD_ONLY)
    assert len(_SIMP_ONLY) > 100
    assert len(_TRAD_ONLY) > 100


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("안녕하세요. 오늘은 맑은 날씨입니다.", "ko"),
        ("This is a straightforward English paragraph discussing software architecture.", "en"),
        ("今日はいい天気ですね。公園を散歩しました。", "ja"),
        ("我们在图书馆阅读历史书籍，研究现代经济发展问题。", "zh-Hans"),
        ("我們在圖書館閱讀歷史書籍，研究現代經濟發展問題。", "zh-Hant"),
        ("你好世界，今天天气。", "zh"),
        ("山川日月風雨", "zh"),
        ("Bonjour tout le monde, comment allez-vous aujourd'hui ? Nous discutons de la typographie.", "fr"),
        ("Guten Tag zusammen, wir sprechen heute über die Gestaltung von Webseiten und Typografie.", "de"),
        ("Hola a todos, hoy estamos analizando el diseño de sistemas distribuidos y arquitectura.", "es"),
        ("Olá a todos, não sabemos se você também está estudando a arquitetura dos sistemas distribuídos.", "pt"),
        ("Ciao a tutti, oggi parliamo della progettazione dei sistemi informatici moderni.", "it"),
        ("Hallo allemaal, vandaag bespreken wij het ontwerp van moderne softwaresystemen.", "nl"),
        ("God dag alle sammen, i dag diskuterer vi utforming av moderne programvare og språk.", "no"),
    ],
)
def test_detect_language_primary_and_european(text: str, expected: str) -> None:
    assert detect_language(text) == expected


def test_detect_language_mixed_script_and_quoted_foreign_token() -> None:
    assert detect_language("TypeScript의 Discriminated Union과 Exhaustiveness Check를 쓰는 이유") == "ko"
    assert detect_language("The Korean greeting 안녕하세요 is formal and polite in everyday speech.") == "en"
    assert detect_language("ReactのHooksとTypeScriptを使って安全なコンポーネントを設計する") == "ja"


def test_strip_and_detect_markup_code_math_social_noise() -> None:
    adoc = """
= 한국어 문서 제목
:author: tester
// english comment line that should be ignored

[source,python]
----
def compute_value(items):
    return sum(item.value for item in items if item.active)
----

stem:[E = mc^2]

이 문서는 코드 블록과 수식 블록을 제외하고 한국어 본문으로 판별되어야 합니다. `inline_english_identifier`
"""
    assert detect_language(adoc, format="adoc") == "ko"

    html_text = """
<article>
  <pre><code>function renderPage(props) { return props.title + " hello world"; }</code></pre>
  <math><mi>x</mi><mo>+</mo><mi>y</mi></math>
  <p>이 문서는 HTML 코드 블록을 제거한 뒤 한국어로 인식됩니다.</p>
</article>
"""
    assert detect_language(html_text, format="html") == "ko"

    pure_noise = "https://example.com/path @alice@mastodon.social #Release2026 12345 !!! 😊"
    assert strip_for_language_detection(pure_noise) == "12345 !!! 😊"
    assert detect_language(pure_noise) is None
    assert detect_language("<pre><code>const x = 1;</code></pre>", format="html") is None


@pytest.mark.parametrize("snippet", ["", "   ", "OK", "README", "Test API", "Bonjour", "2026 !!", "123456"])
def test_detect_language_short_and_indeterminate_returns_none(snippet: str) -> None:
    assert detect_language(snippet) is None


def test_normalize_bcp47_and_resolve_content_language() -> None:
    assert normalize_bcp47("KO") == "ko"
    assert normalize_bcp47("zh-hans") == "zh-Hans"
    assert normalize_bcp47("zh_hant_tw") == "zh-Hant-TW"
    assert normalize_bcp47("und") is None
    assert normalize_bcp47("mul") is None
    assert normalize_bcp47("zxx") is None
    assert normalize_bcp47("not a tag!") is None
    assert resolve_content_language("zh-hans", "This is an English sentence for override test.") == "zh-Hans"
    assert resolve_content_language("und", "This is an English sentence without a valid explicit tag.") == "en"
    assert resolve_content_language(None, "OK") is None


def test_detect_language_thread_safety_and_determinism() -> None:
    samples = [
        ("This is a complete English sentence about distributed systems.", "en"),
        ("TypeScript의 Discriminated Union과 Exhaustiveness Check를 쓰는 이유", "ko"),
        ("Bonjour tout le monde, nous parlons de la détection déterministe.", "fr"),
        ("我们在图书馆阅读历史书籍，研究现代经济发展问题。", "zh-Hans"),
        ("我們在圖書館閱讀歷史書籍，研究現代經濟發展問題。", "zh-Hant"),
        ("今日はいい天気ですね。公園を散歩しました。", "ja"),
        ("Guten Tag zusammen, wir sprechen heute über die Gestaltung von Webseiten.", "de"),
        ("OK", None),
    ]
    tasks = samples * 20
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda pair: detect_language(pair[0]), tasks))
    assert results == [expected for _, expected in tasks]


def test_v99_v28_migrations_zero_backfill_and_store_queries(tmp_path: Path) -> None:
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        assert dbm.SCHEMA_VERSION == 99

        # Pre-existing unlabelled row stays NULL after idempotent re-init.
        conn.execute(
            "INSERT INTO documents (id, kb_id, title, raw_text, source_type, content_hash, lang, summary_lang, detail_lang, detail, detail_format, detail_html, fetched_at, extraction_status) "
            "VALUES ('d_unlabelled', 0, 'Unlabelled', '한국어 원문입니다.', 'text', 'h1', NULL, NULL, NULL, '한국어 본문입니다.', 'adoc', '<p>한국어 본문입니다.</p>', 100.0, 'extracted')"
        )
        conn.execute(
            "INSERT INTO document_renditions (document_id, kb_id, template, template_version, detail, detail_html, model_lineage, created_at, updated_at, language) "
            "VALUES ('d_unlabelled', 0, 'concise', '1', '간결한 한국어 요약본입니다.', '<p>간결한 한국어 요약본입니다.</p>', '{}', 100.0, 100.0, NULL)"
        )
        conn.commit()
        dbm.init_db(conn)

        row = conn.execute("SELECT lang, summary_lang, detail_lang FROM documents WHERE id='d_unlabelled'").fetchone()
        assert (row[0], row[1], row[2]) == (None, None, None)
        rrow = conn.execute("SELECT language FROM document_renditions WHERE document_id='d_unlabelled' AND template='concise'").fetchone()
        assert rrow[0] is None

        detail_unlabelled = document_detail(conn, "d_unlabelled", kb_id=0)
        assert detail_unlabelled is not None
        assert detail_unlabelled["lang"] is None
        assert detail_unlabelled["summary_language"] is None
        assert detail_unlabelled["content_language"] is None

        # Cross-lingual document: English source, Korean summary & primary detail, English concise rendition.
        doc = Document(
            id="d_xling",
            url="https://example.com/en-post",
            canonical_url="https://example.com/en-post",
            title="English Architecture Post",
            author="Author",
            published_at=None,
            fetched_at=200.0,
            raw_text="This is a long English source article explaining software systems and reliability.",
            source_type="web",
            content_hash="h2",
            lang="en",
            partial=False,
            meta={},
        )
        dbm.insert_document(conn, doc, kb_id=0)
        dbm.log_extraction(conn, document_id="d_xling", provider="mock", model="m", prompt_version="v1", raw_response='{"summary": "소프트웨어 시스템의 신뢰성을 설명하는 한국어 요약입니다."}', kb_id=0)
        dbm.set_document_summary_lang(conn, "d_xling", "ko", kb_id=0)
        dbm.set_document_detail(conn, "d_xling", "= 제목\n\n소프트웨어 시스템의 신뢰성을 상세히 설명하는 한국어 본문입니다.", format="adoc", kb_id=0)
        renditions_store.store_additional(conn, "d_xling", 0, template="concise", detail="= Summary\n\nA concise English rendition describing software reliability.", lineage={"provider": "mock", "model": "m"})
        conn.commit()

        d = document_detail(conn, "d_xling", kb_id=0)
        assert d is not None
        assert d["lang"] == "en"
        assert d["summary_language"] == "ko"
        assert d["content_language"] == "ko"

        docs = documents_list(conn, kb_id=0)
        xling_item = next(item for item in docs if item["id"] == "d_xling")
        assert (xling_item["lang"], xling_item["summary_language"], xling_item["content_language"]) == ("en", "ko", "ko")

        rend = renditions_store.get_rendition(conn, "d_xling", 0, "concise")
        assert rend is not None
        assert rend.language == "en"
    finally:
        conn.close()

    # Client DB v28 + feed parsing/storage.
    cdb = client_db.connect_client_db(tmp_path / "client.db")
    try:
        assert client_db.CLIENT_SCHEMA_VERSION == 28
        feed, _ = feeds_store.add_feed(cdb, 1, "https://example.com/feed.xml", now=100.0)
        # Pre-existing NULL language feed row stays NULL after re-init.
        cdb.execute(
            "INSERT INTO feed_items (account_id, feed_id, item_key, title, summary, language, fetched_at) VALUES (1, ?, 'old-1', 'Old Post', 'English summary here without tag.', NULL, 100.0)",
            (feed["id"],),
        )
        cdb.commit()
        client_db.init_client_db(cdb)
        old_row = cdb.execute("SELECT language FROM feed_items WHERE item_key='old-1'").fetchone()
        assert old_row[0] is None

        rss_bytes = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Feed</title><language>fr</language>
<item><guid>i1</guid><title>Article</title><description>Bonjour tout le monde.</description></item>
<item xml:lang="en"><guid>i2</guid><title>Note</title><description>Hello world article content here.</description></item>
</channel></rss>"""
        parsed = parse_feed(rss_bytes)
        assert parsed.items[0].language == "fr"
        assert parsed.items[1].language == "en"
        feeds_store.store_items(cdb, account_id=1, feed_id=feed["id"], items=list(parsed.items), now=200.0)
        stored = {row["item_key"]: row["language"] for row in feeds_store.list_items(cdb, 1, limit=10)}
        assert stored["i1"] == "fr"
        assert stored["i2"] == "en"
        assert stored["old-1"] is None
    finally:
        cdb.close()


def test_node_detail_brief_and_full_and_theme_documents_list_include_lang_fields(tmp_path: Path) -> None:
    db_file = tmp_path / "node.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        conn.execute(
            "INSERT INTO documents (id, kb_id, title, raw_text, source_type, content_hash, lang, summary_lang, detail_lang, detail, detail_format, detail_html, fetched_at, extraction_status) "
            "VALUES ('d1', 0, 'Doc', 'This is an English source document.', 'text', 'h1', 'en', 'ko', 'ko', '한국어 본문입니다.', 'adoc', '<p>한국어 본문입니다.</p>', 100.0, 'extracted')"
        )
        conn.execute(
            "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional) "
            "VALUES ('e1', 0, 'Concept', 'Alpha', 'alpha', '[]', '{}', '[]', '[\"d1\"]', 0)"
        )
        conn.commit()
        brief = node_detail(conn, "e1", kb_id=0, docs_brief=True)
        full = node_detail(conn, "e1", kb_id=0, docs_brief=False)
        assert brief is not None and full is not None
        for doc_dict in (brief["documents"][0], full["documents"][0]):
            assert doc_dict["lang"] == "en"
            assert doc_dict["summary_language"] == "ko"
            assert doc_dict["content_language"] == "ko"

        # theme_documents_list returns empty list safely without error when no theme exists, and schema matches.
        res = theme_documents_list(conn, 999999)
        assert res["documents"] == []
    finally:
        conn.close()

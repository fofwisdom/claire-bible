import tempfile
import shutil
from pathlib import Path
import pytest

from claire.core.config import Settings
from claire.store.knowledge_base import KnowledgeBaseManager, KnowledgeBaseInfo, KnowledgeBaseNotFound


@pytest.fixture
def temp_theme_env(tmp_path):
    data_dir = tmp_path / "data"
    vault_dir = tmp_path / "vault"
    data_dir.mkdir(parents=True)
    vault_dir.mkdir(parents=True)

    db_path = str(data_dir / "claire.db")
    vault_path = str(vault_dir)

    settings = Settings(
        CLAIRE_DB_PATH=db_path,
        CLAIRE_PROVIDER="mock",
    )
    manager = KnowledgeBaseManager(base_settings=settings)
    yield manager, data_dir, vault_dir


def test_theme_manager_always_multi_kb_supports_lifecycle(tmp_path):
    """다중 지식베이스가 항상 활성화되어 생성·수정·삭제가 동작하는지 검증."""
    data_dir = tmp_path / "always_multi_data"
    data_dir.mkdir(parents=True)

    settings = Settings(
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
    )
    manager = KnowledgeBaseManager(base_settings=settings)
    themes = manager.list_kbs()
    assert len(themes) == 1
    assert themes[0].id == 0
    assert themes[0].label == "Default knowledge base"
    assert themes[0].sorcerer == ""
    assert themes[0].presentation_enabled is False

    assert not (data_dir / "themes.json").exists()

    created = manager.define_kb("새 테마", knowledge_type="real")
    assert created.id == 1
    updated = manager.update_kb(created.id, label="수정")
    assert updated.label == "수정"
    manager.delete_kb(created.id)
    assert [t.id for t in manager.list_kbs()] == [0]


def test_active_theme_settings_are_sorted_and_only_override_storage(temp_theme_env):
    manager, _, _ = temp_theme_env
    manager.define_kb("첫 번째", knowledge_type="real")
    manager.define_kb("두 번째", knowledge_type="real")

    active = manager.active_kb_settings(manager.settings)

    assert [theme.id for theme, _ in active] == [0, 1, 2]
    for theme, themed in active:
        assert themed.db_path == theme.db_path
        assert themed.provider == manager.settings.provider


def test_corrupt_legacy_registry_stays_and_start_continues(temp_theme_env):
    manager, data_dir, _ = temp_theme_env
    original = "{not-json"
    legacy = manager.settings.data_dir / "themes.json"
    legacy.write_text(original, encoding="utf-8")

    manager.reload()

    assert legacy.read_text(encoding="utf-8") == original
    assert 0 in {t.id for t in manager.list_kbs()}


def test_legacy_registry_entries_are_inserted_once_and_the_file_is_retired(temp_theme_env):
    import json as _json

    manager, data_dir, _ = temp_theme_env
    legacy = manager.settings.data_dir / "themes.json"
    legacy.write_text(_json.dumps({"next_seq": 9, "themes": [{"id": 7, "seq": 7, "label": "only in the file", "is_default": False}]}), encoding="utf-8")

    manager.reload()

    assert not legacy.exists()
    assert (manager.settings.data_dir / "themes.json.retired").is_file()
    kb = manager.get_kb(7)
    # The entry of the old shape (the admin as owner) is converted to a shared knowledge base that the admin made (version 28).
    assert kb.label == "only in the file" and kb.account_id is None and kb.created_by_account_id == 1 and kb.is_shared


def test_default_theme_initialization(temp_theme_env):
    manager, data_dir, _ = temp_theme_env
    themes = manager.list_kbs()
    assert len(themes) == 1
    t0 = themes[0]
    assert t0.id == 0
    assert t0.seq == 0
    assert t0.is_personal is True
    assert t0.label == "Default knowledge base"
    assert "claire.db" in t0.db_path


def test_define_new_theme_uses_sequence(temp_theme_env):
    manager, data_dir, vault_dir = temp_theme_env
    t1 = manager.define_kb("기술 및 AI", description="테크 연구", icon="💻", knowledge_type="real")
    assert t1.id == 1
    assert t1.seq == 1
    assert t1.label == "기술 및 AI"
    assert t1.is_personal is False
    # 단일 DB 아키텍처에서는 db_path 가 통합 claire.db 를 가리킴
    assert "claire.db" in t1.db_path.replace("\\", "/")

    # 두 번째 테마 정의 시 seq 2 발급
    t2 = manager.define_kb("철학 및 인문학", icon="🏛️", knowledge_type="real")
    assert t2.id == 2
    assert t2.seq == 2
    assert "claire.db" in t2.db_path.replace("\\", "/")


def test_update_theme_label_does_not_change_folder(temp_theme_env):
    manager, _, _ = temp_theme_env
    t1 = manager.define_kb("초기 레이블", icon="📁", knowledge_type="real")
    orig_db_path = t1.db_path

    # 레이블 및 아이콘 수정
    updated = manager.update_kb(1, label="수정된 새 레이블", icon="🤖")
    assert updated.label == "수정된 새 레이블"
    assert updated.icon == "🤖"
    # 물리 폴더 경로는 절대 변경되지 않아야 함
    assert updated.db_path == orig_db_path

    # get_kb 으로 조회 시에도 레이블로 찾을 수 있음
    found_by_label = manager.get_kb("수정된 새 레이블")
    assert found_by_label.id == 1
    found_by_id = manager.get_kb(1)
    assert found_by_id.label == "수정된 새 레이블"


def test_cannot_delete_default_theme(temp_theme_env):
    manager, _, _ = temp_theme_env
    # 1. 숫자 0으로 삭제 시도 -> ValueError 차단
    with pytest.raises(ValueError, match="기본 테마.*삭제할 수 없습니다"):
        manager.delete_kb(0)

    # 2. 문자열 "0"으로 삭제 시도 -> ValueError 차단
    with pytest.raises(ValueError, match="기본 테마.*삭제할 수 없습니다"):
        manager.delete_kb("0")

    # 3. 레이블 이름(활성 locale의 UI 텍스트 "Default knowledge base")으로 삭제 시도 -> ValueError 차단
    with pytest.raises(ValueError, match="기본 테마.*삭제할 수 없습니다"):
        manager.delete_kb("Default knowledge base")


def test_delete_and_purge_custom_theme(temp_theme_env):
    manager, _, _ = temp_theme_env
    t1 = manager.define_kb("임시 테마", knowledge_type="real")
    assert manager.get_kb(t1.id).id == t1.id

    # 테마 이름(레이블)으로 삭제 및 소각(purge)
    deleted = manager.delete_kb("임시 테마", purge=True)
    assert deleted.id == 1
    assert deleted.label == "임시 테마"
    assert len(manager.list_kbs()) == 1

    # 삭제된 ID 조회는 기본 테마 0으로 대신하지 않고 KnowledgeBaseNotFound
    with pytest.raises(KnowledgeBaseNotFound):
        manager.get_kb(t1.id)

    # 존재하지 않는 테마 삭제 시도 시 KeyError
    with pytest.raises(KeyError):
        manager.delete_kb("존재하지않는테마")



def test_theme_update_all_options_and_by_label(temp_theme_env):
    """테마 생성 시 제공되는 모든 옵션(label, description, icon, is_public)에 대한 변경 및 레이블 검색 수정 검증."""
    manager, _, _ = temp_theme_env
    t1 = manager.define_kb("초기 테마", description="초기 설명", icon="📁", is_public=True, knowledge_type="real")
    assert t1.id == 1

    # 1. 모든 옵션을 한 번에 변경
    updated = manager.update_kb(
        1,
        label="완전 개편 테마",
        description="완전 개편 설명",
        icon="🚀",
    )
    assert updated.label == "완전 개편 테마"
    assert updated.description == "완전 개편 설명"
    assert updated.icon == "🚀"
    assert updated.is_public is True  # a shared knowledge base is always public (CT5)

    # 2. 레이블(이름)을 인자로 넘겨서 수정 가능한지 검증
    by_name = manager.update_kb("완전 개편 테마", description="이름으로 찾아서 바꾼 설명", icon="⚡")
    assert by_name.id == 1
    assert by_name.description == "이름으로 찾아서 바꾼 설명"
    assert by_name.icon == "⚡"

    # 3. 기본 테마(0)의 메타데이터 수정 가능 여부 검증. 개인 지식 베이스의 이름은 UI 텍스트이고 바뀌지 않는다(2026-12-04).
    with pytest.raises(ValueError, match="kb_shared_only"):
        manager.update_kb(0, label="마스터 지식베이스")
    with pytest.raises(ValueError, match="kb_shared_only"):
        manager.update_kb(0, description="수정된 기본 설명")
    t0_updated = manager.update_kb(0, icon="📖")
    assert t0_updated.id == 0
    assert t0_updated.label == "Default knowledge base"
    assert t0_updated.description == "General collected material and base knowledge"
    assert t0_updated.icon == "📖"


def test_resolve_share_token_cross_theme_fallback(temp_theme_env):
    """공유 토큰이 테마 0에 오배정되었으나 실제 문서는 테마 1에 존재하는 레거시 상황에서 자동 수복(self-heal) 검증."""
    from claire.ontology.base import Document
    from claire.store import db as dbm

    manager, data_dir, vault_dir = temp_theme_env
    t1 = manager.define_kb("보조 지식베이스", knowledge_type="real")
    assert t1.id == 1

    t0_settings = manager.get_settings_for_kb(0)
    t1_settings = manager.get_settings_for_kb(1)

    # 1. 테마 0 DB 초기화 및 오배정된 토큰만 발급 (문서는 미삽입)
    conn0 = dbm.connect(t0_settings.db_file)
    dbm.init_db(conn0)
    tok = dbm.create_doc_share(conn0, "doc_cross_test")
    conn0.close()

    # 2. 테마 1 DB 초기화 및 실제 문서 삽입
    conn1 = dbm.connect(t1_settings.db_file)
    dbm.init_db(conn1)
    doc = Document(
        id="doc_cross_test",
        url="https://example.com/cross",
        canonical_url="https://example.com/cross",
        title="Cross Theme Document",
        raw_text="Cross theme content text",
        summary="Cross theme summary",
        source_type="web",
        content_hash="hash_cross_1",
    )
    dbm.insert_document(conn1, doc, kb_id=1)
    conn1.close()

    # 3. resolve_share_token 호출 시 테마 1로 자동 해소 및 세부 정보 반환 검증
    res = manager.resolve_share_token(tok)
    assert res is not None
    kb_id, doc_id, doc_dict = res
    assert kb_id == 1
    assert doc_id == "doc_cross_test"
    assert doc_dict["title"] == "Cross Theme Document"


def test_resolve_share_token_single_mode_fallback(tmp_path):
    """싱글 테마 모드에서 토큰은 있으나 document_detail이 없는 경우 fallback 동작 검증."""
    from claire.store import db as dbm

    data_dir = tmp_path / "single_data"
    data_dir.mkdir()
    settings = Settings(
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
    )
    manager = KnowledgeBaseManager(base_settings=settings)

    conn0 = dbm.connect(settings.db_file)
    dbm.init_db(conn0)
    conn0.execute("INSERT INTO permalinks (token, kind, kb_id, target, link_access, created_at) VALUES (?, 'document', 0, ?, 1, 1)", ("single_tok", "doc_missing"))
    conn0.commit()
    conn0.close()

    # 대상 문서가 없으면 None
    assert manager.resolve_share_token("single_tok") is None


def test_theme_reset_preserves_id_and_cleans_data(temp_theme_env):
    """테마 고유 ID/URI/메타데이터를 영구 보존하면서 내부 데이터만 100% 클린 리셋하는지 검증."""
    from claire.ontology.base import Document, Entity, Relation
    from claire.store import db as dbm

    manager, data_dir, vault_dir = temp_theme_env

    # 1. 새 테마 생성
    theme = manager.define_kb("Honkai", icon="🌑", description="붕괴 시리즈", knowledge_type="real")
    tid = theme.id
    assert tid == 1
    t_settings = manager.get_settings_for_kb(tid)

    # 2. 테마 1 DB 및 Vault에 데이터 삽입
    conn = dbm.connect(t_settings.db_file)
    dbm.init_db(conn)

    doc = Document(id="doc_robin", title="Robin Character", raw_text="Robin content", source_type="text")
    dbm.insert_document(conn, doc, kb_id=tid)
    ent = Entity(id="ent_robin", type="Person", name="Robin", sources=["doc_robin"])
    dbm.upsert_entity(conn, ent, kb_id=tid)
    rel = Relation(id="rel_1", type="related_to", source_id="ent_robin", target_id="ent_robin", sources=["doc_robin"])
    dbm.upsert_relation(conn, rel, kb_id=tid)
    conn.commit()
    conn.close()

    # 3. reset_kb 실행
    stats = manager.reset_kb(tid)
    assert stats["kb_id"] == 1
    assert stats["theme_label"] == "Honkai"
    assert stats["deleted_documents"] == 1
    assert stats["deleted_entities"] == 1
    assert stats["deleted_relations"] == 1
    assert stats["db_cleared"] is True

    # 4. 검증: 메타데이터 및 고유 ID/URI 보존 확인
    manager.reload()
    reloaded_theme = manager.get_kb(tid)
    assert reloaded_theme.id == 1
    assert reloaded_theme.seq == 1
    assert reloaded_theme.label == "Honkai"
    assert reloaded_theme.icon == "🌑"
    assert reloaded_theme.description == "붕괴 시리즈"

    # 5. 검증: DB 및 볼트 데이터 100% 클린 리셋 확인
    conn2 = dbm.connect(t_settings.db_file)
    assert conn2.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
    assert conn2.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 0
    assert conn2.execute("SELECT COUNT(*) FROM relations").fetchone()[0] == 0
    assert conn2.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 0
    assert conn2.execute("SELECT COUNT(*) FROM raw_inbox").fetchone()[0] == 0
    conn2.close()

    # 6. 다음 테마 생성 시 ID 시퀀스가 건너뛰지 않고 정상 발급되는지 검증
    next_theme = manager.define_kb("Zenless", icon="⚡", knowledge_type="real")
    assert next_theme.id == 2


def test_theme_knowledge_manager_metadata_and_settings_override(temp_theme_env):
    """테마별 지식 관리자(sorcerer/knowledge_manager) 메타데이터 저장 및 설정 오버라이드 검증."""
    manager, _, _ = temp_theme_env

    # 1. 지식 관리자 지정하여 테마 생성
    t1 = manager.define_kb("AI 아키텍처", sorcerer="alice_architect", knowledge_type="real")
    assert t1.sorcerer == "alice_architect"
    assert t1.knowledge_manager == "alice_architect"
    assert t1.to_dict()["sorcerer"] == "alice_architect"
    assert t1.to_dict()["knowledge_manager"] == "alice_architect"

    # 2. active_kb_settings에서는 DB 행과 독립적으로 저장소 설정을 반환하며 테마별 sorcerer는 KB 메타데이터에 보관됨
    active = manager.active_kb_settings(manager.settings)
    by_id = {t.id: t for t, _ in active}
    assert by_id[0].sorcerer == ""
    assert by_id[t1.id].sorcerer == "alice_architect"

    # 3. 테마 수정으로 지식 관리자 변경
    t1_updated = manager.update_kb(t1.id, sorcerer="bob_curator")
    assert t1_updated.sorcerer == "bob_curator"
    assert t1_updated.knowledge_manager == "bob_curator"

    # 4. knowledge_manager 별칭으로 수정 가능 확인
    t1_updated2 = manager.update_kb(t1.id, knowledge_manager="carol_lead")
    assert t1_updated2.sorcerer == "carol_lead"

    # 5. 레지스트리 재로딩 후에도 영속성 유지 검증
    manager.reload()
    reloaded = manager.get_kb(t1.id)
    assert reloaded.sorcerer == "carol_lead"
    assert reloaded.knowledge_manager == "carol_lead"


def test_theme_manager_auto_migration_on_startup(tmp_path):
    """Verify that KnowledgeBaseManager automatically runs migrate_multi_db_to_single_db on init."""
    from claire.store import db as dbm

    data_dir = tmp_path / "data"
    themes_dir = data_dir / "themes" / "1"
    themes_dir.mkdir(parents=True)
    src_db = themes_dir / "claire.db"

    # Populate legacy theme db
    s_conn = dbm.connect(src_db)
    dbm.init_db(s_conn)
    dbm.insert_document(
        s_conn,
        dbm.Document(id="doc-legacy-1", title="Legacy Doc 1", url="https://legacy.org/1"),
        kb_id=0,
    )
    dbm.upsert_entity(
        s_conn,
        dbm.Entity(id="ent-legacy-1", type="Concept", name="Legacy Concept", observations=["Note 1"]),
        kb_id=0,
    )
    dbm.log_inbox(s_conn, source="test", user_id=1, kind="text", payload="legacy inbox payload", kb_id=0)
    s_conn.close()

    settings = Settings(
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
    )

    # Initialize KnowledgeBaseManager, which should trigger reload() and auto-migration
    manager = KnowledgeBaseManager(base_settings=settings)

    # Verify that the legacy db was migrated and renamed
    assert not src_db.exists()
    assert (themes_dir / "claire.db.migrated").exists()

    # Verify data in unified claire.db
    u_conn = dbm.connect(data_dir / "claire.db")
    doc = dbm.get_document_row(u_conn, "doc-legacy-1", kb_id=1)
    assert doc is not None
    assert doc["title"] == "Legacy Doc 1"

    ent = dbm.get_entity(u_conn, "ent-legacy-1", kb_id=1)
    assert ent is not None
    assert ent.name == "Legacy Concept"

    inbox_counts = dbm.inbox_status_counts(u_conn, kb_id=1)
    assert inbox_counts.get("received", 0) == 1

    u_conn.close()






def test_writable_reload_prepares_the_db_once_and_then_reads_new_rows(temp_theme_env, monkeypatch):
    """A later writable reload of a prepared DB file runs no migration (init_db), and it still reads the rows that another manager wrote."""
    from claire.store import db as dbm

    manager, _, _ = temp_theme_env
    calls = []
    real_init_db = dbm.init_db
    monkeypatch.setattr(dbm, "init_db", lambda conn: (calls.append(1), real_init_db(conn))[1])

    other = KnowledgeBaseManager(base_settings=manager.settings)
    created = other.define_kb("written by another manager", knowledge_type="real")
    for _ in range(5):
        assert manager.get_kb(created.id).label == "written by another manager"

    assert calls == []


def test_writable_reload_prepares_a_replaced_db_file_again(temp_theme_env):
    """A prepared DB file that is replaced by an empty file gets the schema and the default row again on the next reload."""
    import sqlite3

    manager, _, _ = temp_theme_env
    db_file = Path(manager.settings.db_file)
    for suffix in ("", "-wal", "-shm"):
        db_file.with_name(db_file.name + suffix).unlink(missing_ok=True)
    sqlite3.connect(db_file).close()

    manager.reload()

    assert [t.id for t in manager.list_kbs()] == [0]

"""The name and the description of a personal knowledge base are interface text and do not change (owner decisions 2026-12-04 and 2026-12-05).

Interfaces under test: ``KnowledgeBaseManager`` (read, update, and create), ``create_member_account`` (the signup row), and the claire.db migration v69 (``init_db``) that clears the stored names of personal knowledge bases.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from claire.core.config import Settings
from claire.i18n import use_locale
from claire.store import db as dbm
from claire.store.accounts import create_member_account
from claire.store.knowledge_base import KnowledgeBaseManager


@pytest.fixture
def env(tmp_path: Path) -> tuple[KnowledgeBaseManager, Path]:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_file = data_dir / "claire.db"
    manager = KnowledgeBaseManager(base_settings=Settings(CLAIRE_DB_PATH=str(db_file), CLAIRE_PROVIDER="mock"))
    manager.list_kbs()
    return manager, db_file


def _stored_label(db_file: Path, kb_id: int) -> str:
    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        return str(conn.execute("SELECT label FROM knowledge_bases WHERE id=?", (kb_id,)).fetchone()[0])
    finally:
        conn.close()


def _stored_description(db_file: Path, kb_id: int) -> str:
    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        return str(conn.execute("SELECT description FROM knowledge_bases WHERE id=?", (kb_id,)).fetchone()[0])
    finally:
        conn.close()


def test_the_name_of_a_personal_kb_follows_the_locale_and_the_column_stays_empty(env: tuple[KnowledgeBaseManager, Path]) -> None:
    manager, db_file = env
    kb = manager.get_kb(0)
    with use_locale("en"):
        assert kb.label == "Default knowledge base"
        assert kb.to_dict()["label"] == "Default knowledge base"
    with use_locale("ko"):
        assert kb.label == "기본 지식베이스"
        assert kb.to_dict()["label"] == "기본 지식베이스"
    with use_locale("en"):
        assert kb.description == "General collected material and base knowledge"
    with use_locale("ko"):
        assert kb.description == "일반 수집 자료 및 기본 지식"
    assert kb.stored_label == "" and kb.stored_description == ""
    assert _stored_label(db_file, 0) == ""
    assert _stored_description(db_file, 0) == ""


def test_an_update_refuses_a_name_for_a_personal_kb_and_keeps_the_other_settings(env: tuple[KnowledgeBaseManager, Path]) -> None:
    manager, db_file = env
    with pytest.raises(ValueError, match="kb_shared_only"):
        manager.update_kb(0, label="My own name")
    with pytest.raises(ValueError, match="kb_shared_only"):
        manager.update_kb(0, description="My own description")
    updated = manager.update_kb(0, presentation_enabled=True)
    assert updated.presentation_enabled is True
    assert _stored_label(db_file, 0) == "" and _stored_description(db_file, 0) == ""
    with use_locale("en"):
        assert manager.get_kb(0).label == "Default knowledge base"


def test_a_shared_kb_keeps_its_own_name(env: tuple[KnowledgeBaseManager, Path]) -> None:
    manager, db_file = env
    shared = manager.define_kb("Railway Archive", knowledge_type="real")
    with use_locale("en"):
        assert manager.get_kb(shared.id).label == "Railway Archive"
    renamed = manager.update_kb(shared.id, label="Rail Records", description="Railway records")
    assert (renamed.label, renamed.description) == ("Rail Records", "Railway records")
    assert _stored_label(db_file, shared.id) == "Rail Records"


def test_a_new_member_account_stores_no_name_and_shows_the_interface_text(env: tuple[KnowledgeBaseManager, Path]) -> None:
    manager, db_file = env
    conn = dbm.connect(db_file)
    try:
        made = create_member_account(conn, username="alice", display_name="Alice", db_path=db_file)
    finally:
        conn.close()
    assert _stored_label(db_file, made.kb_id) == ""
    with use_locale("en"):
        assert manager.get_kb(made.kb_id).label == "Default knowledge base"
    with use_locale("ko"):
        assert manager.get_kb(made.kb_id).label == "기본 지식베이스"


def test_the_start_migration_clears_the_old_names_of_personal_kbs_and_keeps_shared_names(env: tuple[KnowledgeBaseManager, Path]) -> None:
    manager, db_file = env
    shared = manager.define_kb("Railway Archive", knowledge_type="real")
    conn = dbm.connect(db_file)
    try:
        made = create_member_account(conn, username="bob", display_name="Bob", db_path=db_file)
        # The rows of a server before version 69: the Korean name of the first version, "General" of a member signup, and a name that the owner gave.
        conn.execute("UPDATE knowledge_bases SET label='나의 지식', description='일반 수집 자료 및 기본 지식' WHERE id=0")
        conn.execute("UPDATE knowledge_bases SET label='General' WHERE id=?", (made.kb_id,))
        conn.execute("UPDATE meta SET value='68' WHERE key='schema_version'")
        conn.commit()
        dbm.init_db(conn)
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 69
    finally:
        conn.close()
    assert _stored_label(db_file, 0) == "" and _stored_description(db_file, 0) == ""
    assert _stored_label(db_file, made.kb_id) == ""
    assert _stored_label(db_file, shared.id) == "Railway Archive"

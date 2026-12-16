"""The DB change token (``store.db.db_change_token``) and the two row caches that compare it: ``KnowledgeBaseManager.reload`` and ``SqliteNamespaceDirectory``.

Each test uses real SQLite files in ``tmp_path``: the token is a contract with SQLite (``PRAGMA data_version`` of a connection that stays open) and with the file system (device and inode).
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from claire.api.namespace import SqliteNamespaceDirectory
from claire.core.config import Settings
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager


def _close_all_watches() -> None:
    with dbm._change_watch_lock:
        for key in list(dbm._change_watches):
            dbm._close_change_watch(key)


@pytest.fixture(autouse=True)
def _no_watch_from_another_test() -> Iterator[None]:
    """The change watches live in the process. Each test starts and ends without a watch."""
    _close_all_watches()
    yield
    _close_all_watches()


def _make_db(path: Path) -> Path:
    conn = dbm.connect(path)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS t (x INTEGER)")
        conn.commit()
    finally:
        conn.close()
    return path


def _write(path: Path, value: int = 1) -> None:
    conn = dbm.connect(path)
    try:
        conn.execute("INSERT INTO t (x) VALUES (?)", (value,))
        conn.commit()
    finally:
        conn.close()


# --- db_change_token ---------------------------------------------------------------


def test_token_is_the_same_while_no_connection_commits_a_change(tmp_path: Path) -> None:
    db_file = _make_db(tmp_path / "a.db")

    first = dbm.db_change_token(db_file)
    assert first is not None
    assert dbm.db_change_token(db_file) == first
    assert dbm.db_change_token(str(db_file)) == first

    # A read and an empty transaction of another connection are not a change.
    conn = dbm.connect(db_file)
    try:
        conn.execute("SELECT COUNT(*) FROM t").fetchone()
        conn.execute("BEGIN IMMEDIATE")
        conn.commit()
    finally:
        conn.close()
    reader = dbm.connect_existing(db_file, readonly=True)
    try:
        reader.execute("SELECT COUNT(*) FROM t").fetchone()
    finally:
        reader.close()
    assert dbm.db_change_token(db_file) == first


def test_token_changes_after_another_connection_commits(tmp_path: Path) -> None:
    db_file = _make_db(tmp_path / "a.db")
    first = dbm.db_change_token(db_file)

    _write(db_file)
    second = dbm.db_change_token(db_file)
    assert second is not None and second != first
    assert dbm.db_change_token(db_file) == second

    # A connection that stays open (the other pattern of the server) and commits two times.
    conn = dbm.connect(db_file)
    try:
        conn.execute("INSERT INTO t (x) VALUES (2)")
        # Not committed: other connections do not see the row, and the token is the same.
        assert dbm.db_change_token(db_file) == second
        conn.commit()
        third = dbm.db_change_token(db_file)
        assert third != second
        conn.execute("UPDATE t SET x = x + 1")
        conn.commit()
        assert dbm.db_change_token(db_file) != third
    finally:
        conn.close()


def test_token_changes_for_a_commit_of_another_process_form_of_connection(tmp_path: Path) -> None:
    """A plain ``sqlite3`` connection without the product settings (as another process or a tool opens the file) is also a change."""
    db_file = _make_db(tmp_path / "a.db")
    first = dbm.db_change_token(db_file)

    conn = sqlite3.connect(db_file)
    try:
        conn.execute("INSERT INTO t (x) VALUES (7)")
        conn.commit()
    finally:
        conn.close()

    assert dbm.db_change_token(db_file) != first


def test_token_changes_in_rollback_journal_mode(tmp_path: Path) -> None:
    """A DB file that is not in WAL mode (a file that a tool made) gives the same contract."""
    db_file = tmp_path / "plain.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.commit()
    try:
        first = dbm.db_change_token(db_file)
        assert first is not None and dbm.db_change_token(db_file) == first
        conn.execute("INSERT INTO t (x) VALUES (1)")
        conn.commit()
        assert dbm.db_change_token(db_file) != first
    finally:
        conn.close()


def test_token_is_none_for_an_absent_file_and_starts_when_the_file_appears(tmp_path: Path) -> None:
    db_file = tmp_path / "later.db"

    assert dbm.db_change_token(db_file) is None
    assert dbm.db_change_token(db_file) is None
    assert str(db_file) not in dbm._change_watches
    # The call did not make the file.
    assert not db_file.exists()

    _make_db(db_file)
    first = dbm.db_change_token(db_file)
    assert first is not None
    _write(db_file)
    assert dbm.db_change_token(db_file) != first


def test_token_is_none_for_a_path_that_is_not_a_database(tmp_path: Path) -> None:
    not_a_db = tmp_path / "text.db"
    not_a_db.write_text("this is not a database file, it is some text\n" * 40, encoding="utf-8")

    assert dbm.db_change_token(not_a_db) is None
    assert str(not_a_db) not in dbm._change_watches
    assert dbm.db_change_token(tmp_path / "missing-dir" / "x.db") is None


def test_token_is_new_when_another_file_takes_the_place_of_the_file(tmp_path: Path) -> None:
    db_file = _make_db(tmp_path / "a.db")
    _write(db_file)
    before = dbm.db_change_token(db_file)
    assert before is not None

    # A restore: another database file, with the same number of commits, takes the path.
    other = _make_db(tmp_path / "restore.db")
    _write(other)
    os.replace(other, db_file)
    for suffix in ("-wal", "-shm"):
        db_file.with_name(db_file.name + suffix).unlink(missing_ok=True)

    after = dbm.db_change_token(db_file)
    assert after is not None and after != before
    assert after[:2] != before[:2]
    # The watch is on the new file: a commit to it changes the token.
    _write(db_file)
    assert dbm.db_change_token(db_file) != after


def test_token_is_new_when_the_file_is_deleted_and_made_again(tmp_path: Path) -> None:
    db_file = _make_db(tmp_path / "a.db")
    before = dbm.db_change_token(db_file)

    for suffix in ("", "-wal", "-shm"):
        db_file.with_name(db_file.name + suffix).unlink(missing_ok=True)
    # The watch has the deleted file open, thus the new file cannot get its inode.
    _make_db(db_file)

    after = dbm.db_change_token(db_file)
    assert after is not None and after != before


def test_deleted_file_closes_its_watch_and_later_calls_work(tmp_path: Path) -> None:
    db_file = _make_db(tmp_path / "a.db")
    assert dbm.db_change_token(db_file) is not None
    watch_conn = dbm._change_watches[str(db_file)][2]

    for suffix in ("", "-wal", "-shm"):
        db_file.with_name(db_file.name + suffix).unlink(missing_ok=True)

    assert dbm.db_change_token(db_file) is None
    assert str(db_file) not in dbm._change_watches
    with pytest.raises(sqlite3.ProgrammingError):
        watch_conn.execute("PRAGMA data_version")


def test_watch_table_stays_at_its_limit_and_closes_the_oldest_watch(tmp_path: Path) -> None:
    limit = dbm._CHANGE_WATCH_LIMIT
    files = [_make_db(tmp_path / f"db{i}.db") for i in range(limit + 3)]

    first_token = dbm.db_change_token(files[0])
    assert first_token is not None
    first_conn = dbm._change_watches[str(files[0])][2]
    for db_file in files[1:]:
        assert dbm.db_change_token(db_file) is not None
        assert len(dbm._change_watches) <= limit

    assert len(dbm._change_watches) == limit
    assert str(files[0]) not in dbm._change_watches
    # The watch that left the table is closed: no file descriptor stays open.
    with pytest.raises(sqlite3.ProgrammingError):
        first_conn.execute("PRAGMA data_version")

    # A later call for the same file opens a new watch and works as before.
    again = dbm.db_change_token(files[0])
    assert again is not None and again[:2] == first_token[:2]
    assert len(dbm._change_watches) == limit
    _write(files[0])
    assert dbm.db_change_token(files[0]) != again


def test_commit_while_the_watch_of_the_file_is_closed_gives_another_token(tmp_path: Path) -> None:
    """The contract of the token: a cache reads the DB again when a later token is different. A commit must change the token also when the watch of the file left the table (more than ``_CHANGE_WATCH_LIMIT`` files in use) between the two calls."""
    db_file = _make_db(tmp_path / "main.db")
    before = dbm.db_change_token(db_file)
    assert before is not None

    for i in range(dbm._CHANGE_WATCH_LIMIT):
        dbm.db_change_token(_make_db(tmp_path / f"other{i}.db"))
    assert str(db_file) not in dbm._change_watches

    _write(db_file)

    assert dbm.db_change_token(db_file) != before


def test_watch_does_not_stop_a_checkpoint_of_the_main_connections(tmp_path: Path) -> None:
    """The watch has no open read transaction between two calls: a writer can move all WAL frames to the DB file and truncate the ``-wal`` file."""
    db_file = _make_db(tmp_path / "a.db")
    assert dbm.db_change_token(db_file) is not None

    conn = dbm.connect(db_file)
    try:
        for value in range(50):
            conn.execute("INSERT INTO t (x) VALUES (?)", (value,))
        conn.commit()
        assert dbm.db_change_token(db_file) is not None
        busy, _log_frames, _checkpointed = tuple(conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
    finally:
        conn.close()

    assert busy == 0
    assert db_file.with_name(db_file.name + "-wal").stat().st_size == 0
    # The data is in the DB file itself.
    check = sqlite3.connect(f"file:{db_file}?mode=ro&immutable=1", uri=True)
    try:
        assert check.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 50
    finally:
        check.close()


def test_token_calls_from_many_threads_with_a_writer(tmp_path: Path) -> None:
    db_file = _make_db(tmp_path / "a.db")
    errors: list[BaseException] = []
    seen: list[set] = [set() for _ in range(6)]
    stop = threading.Event()

    def poll(index: int) -> None:
        try:
            while not stop.is_set():
                token = dbm.db_change_token(db_file)
                assert token is not None
                seen[index].add(token)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=poll, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    try:
        for value in range(40):
            _write(db_file, value)
            time.sleep(0.002)
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=30)

    assert errors == []
    assert all(len(tokens) > 1 for tokens in seen)
    assert len(dbm._change_watches) == 1


# --- KnowledgeBaseManager ----------------------------------------------------------


def _settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(_env_file=None, CLAIRE_DB_PATH=str(data_dir / "claire.db"), CLAIRE_PROVIDER="mock")


def _count_loads(monkeypatch: pytest.MonkeyPatch, manager: KnowledgeBaseManager) -> list[int]:
    """Count the calls of ``_load`` (a read of the tables) of one manager."""
    calls: list[int] = []
    real = manager._load

    def spy(db_file: Path) -> None:
        calls.append(1)
        real(db_file)

    monkeypatch.setattr(manager, "_load", spy)
    return calls


def test_manager_reload_reads_the_tables_only_after_a_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path)
    manager = KnowledgeBaseManager(settings)
    # The first loads prepare the DB file (a write), thus the token changes one time more.
    manager.reload()
    manager.reload()
    calls = _count_loads(monkeypatch, manager)

    for _ in range(5):
        manager.reload()
        assert [kb.id for kb in manager.list_kbs()] == [0]
        assert manager.get_kb(0).id == 0
        manager.get_settings_for_kb(0, settings)
    assert calls == []

    # Another connection adds a row (here: a second manager, as another process does).
    created = KnowledgeBaseManager(settings).define_kb("written by another connection", knowledge_type="real")

    assert manager.get_kb(created.id).label == "written by another connection"
    assert len(calls) == 1
    for _ in range(5):
        assert manager.get_kb_by_number(int(created.number or 0)).id == created.id
    assert len(calls) == 1


def test_manager_sees_a_direct_sql_change_of_a_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path)
    manager = KnowledgeBaseManager(settings)
    created = manager.define_kb("old label", knowledge_type="real")
    assert manager.get_kb(created.id).label == "old label"
    calls = _count_loads(monkeypatch, manager)
    assert manager.get_kb(created.id).label == "old label"
    assert calls == []

    conn = sqlite3.connect(settings.db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET label = ? WHERE id = ?", ("new label", created.id))
        conn.commit()
    finally:
        conn.close()

    assert manager.get_kb(created.id).label == "new label"
    assert len(calls) == 1

    # A deleted row is gone at the next read.
    conn = sqlite3.connect(settings.db_file)
    try:
        conn.execute("DELETE FROM knowledge_bases WHERE id = ?", (created.id,))
        conn.commit()
    finally:
        conn.close()
    assert [kb.id for kb in manager.list_kbs()] == [0]


def test_manager_own_writes_are_visible_at_the_next_read(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    manager = KnowledgeBaseManager(settings)

    created = manager.define_kb("one", knowledge_type="real")
    assert [kb.id for kb in manager.list_kbs()] == [0, created.id]
    manager.update_kb(created.id, label="two")
    assert manager.get_kb(created.id).label == "two"
    manager.delete_kb(created.id)
    assert [kb.id for kb in manager.list_kbs()] == [0]


def test_read_only_manager_sees_a_row_of_a_writable_manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path)
    writer = KnowledgeBaseManager(settings)
    reader = KnowledgeBaseManager(settings, writable=False)
    reader.reload()
    calls = _count_loads(monkeypatch, reader)
    assert [kb.id for kb in reader.list_kbs()] == [0]
    assert calls == []

    created = writer.define_kb("for the reader", knowledge_type="real")

    assert [kb.id for kb in reader.list_kbs()] == [0, created.id]
    assert len(calls) == 1


def test_manager_reads_again_when_the_db_file_is_replaced(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    manager = KnowledgeBaseManager(settings)
    manager.define_kb("only in the old file", knowledge_type="real")
    assert len(manager.list_kbs()) == 2

    db_file = Path(settings.db_file)
    for suffix in ("", "-wal", "-shm"):
        db_file.with_name(db_file.name + suffix).unlink(missing_ok=True)
    sqlite3.connect(db_file).close()

    assert [kb.id for kb in manager.list_kbs()] == [0]


# --- SqliteNamespaceDirectory ------------------------------------------------------


def _account_db(tmp_path: Path) -> Path:
    db_file = tmp_path / "data" / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        now = time.time()
        conn.execute(
            "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, ?, ?, 'member', 'active', ?, 0, ?, ?, ?)",
            (2, (1 << 57) + 2, "alice", "Alice", now, now, now),
        )
        conn.commit()
    finally:
        conn.close()
    return db_file


def _count_directory_loads(monkeypatch: pytest.MonkeyPatch, directory: SqliteNamespaceDirectory) -> list[int]:
    calls: list[int] = []
    real = directory._load

    def spy():
        calls.append(1)
        return real()

    monkeypatch.setattr(directory, "_load", spy)
    return calls


def test_directory_sees_a_new_username_at_the_next_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = _account_db(tmp_path)
    directory = SqliteNamespaceDirectory(db_file)
    calls = _count_directory_loads(monkeypatch, directory)

    alice = directory.account_by_username("alice")
    assert alice is not None and alice.id == 2
    assert len(calls) == 1
    for _ in range(5):
        assert directory.account_by_username("ALICE") is not None
        assert directory.account(2).username == "alice"
        assert directory.mode() == "single"
        assert directory.account_by_username("alicia") is None
    assert len(calls) == 1

    conn = dbm.connect(db_file)
    try:
        conn.execute("UPDATE accounts SET username = 'alicia' WHERE id = 2")
        conn.commit()
    finally:
        conn.close()

    renamed = directory.account_by_username("alicia")
    assert renamed is not None and renamed.id == 2
    assert directory.account_by_username("alice") is None
    assert directory.account(2).username == "alicia"
    assert len(calls) == 2


def test_directory_sees_a_mode_change_and_a_new_account(tmp_path: Path) -> None:
    db_file = _account_db(tmp_path)
    directory = SqliteNamespaceDirectory(db_file)
    assert directory.mode() == "single"
    assert directory.account_by_username("bob") is None

    conn = dbm.connect(db_file)
    try:
        now = time.time()
        conn.execute(
            "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES ('mode', 'network', ?, 1) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (now,),
        )
        conn.execute(
            "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, ?, ?, 'member', 'active', ?, 0, ?, ?, ?)",
            (3, (1 << 57) + 3, "bob", "Bob", now, now, now),
        )
        conn.commit()
    finally:
        conn.close()

    assert directory.mode() == "network"
    bob = directory.account_by_username("bob")
    assert bob is not None and bob.id == 3


def test_directory_invalidate_reads_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = _account_db(tmp_path)
    directory = SqliteNamespaceDirectory(db_file)
    calls = _count_directory_loads(monkeypatch, directory)
    directory.mode()
    directory.mode()
    assert len(calls) == 1

    directory.invalidate()
    directory.mode()
    directory.mode()
    assert len(calls) == 2


def test_directory_of_a_file_that_appears_later(tmp_path: Path) -> None:
    db_file = tmp_path / "data" / "claire.db"
    directory = SqliteNamespaceDirectory(db_file)
    assert directory.mode() == "single"
    assert directory.account_by_username("alice") is None

    _account_db(tmp_path)

    alice = directory.account_by_username("alice")
    assert alice is not None and alice.id == 2


def test_directory_without_a_db_file_reads_one_time(monkeypatch: pytest.MonkeyPatch) -> None:
    directory = SqliteNamespaceDirectory(None)
    calls = _count_directory_loads(monkeypatch, directory)

    for _ in range(3):
        assert directory.mode() == "single"
        assert directory.account_by_username("alice") is None
    assert len(calls) == 1


# --- graph_content_token -----------------------------------------------------------


def _setup_graph_db(tmp_path: Path) -> tuple[Path, int, int]:
    from claire.ontology.base import Document, Entity, Relation
    from claire.store import accounts as accounts_store

    db_file = tmp_path / "data" / "claire.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="adminuser", display_name="Admin")
        alice = store.create_member(username="alice", display_name="Alice")
        settings = Settings(_env_file=None, CLAIRE_DB_PATH=str(db_file), CLAIRE_PROVIDER="mock")
        manager = KnowledgeBaseManager(settings)
        kb_a = manager.define_kb("", is_personal=True, is_public=True, account_id=alice.id)
        kb_b = manager.define_kb("Real Reference", is_personal=False, is_public=True, knowledge_type="real")
        dbm.insert_document(
            conn,
            Document(id="doc_1", title="Doc 1", url="https://example.test/1", canonical_url="https://example.test/1", source_type="web", raw_text="alpha", fetched_at=10.0),
            kb_id=kb_a.id,
        )
        dbm.upsert_entity(conn, Entity(id="ent_1", name="Alpha", type="Concept", observations=["obs"], sources=["doc_1"], worldview="fictional"), kb_id=kb_a.id)
        dbm.upsert_entity(conn, Entity(id="ent_2", name="Beta", type="Concept", observations=["obs2"], sources=["doc_1"], worldview="fictional"), kb_id=kb_a.id)
        dbm.upsert_relation(conn, Relation(id="rel_1", type="relates_to", source_id="ent_1", target_id="ent_2", sources=["doc_1"]), kb_id=kb_a.id)
        dbm.insert_document(
            conn,
            Document(id="doc_b1", title="Doc B1", url="https://example.test/b1", canonical_url="https://example.test/b1", source_type="web", raw_text="beta", fetched_at=10.0),
            kb_id=kb_b.id,
        )
        dbm.upsert_entity(conn, Entity(id="ent_b1", name="Alpha", type="Concept", observations=["real obs"], sources=["doc_b1"]), kb_id=kb_b.id)
        conn.commit()
        return db_file, kb_a.id, kb_b.id
    finally:
        conn.close()


def test_graph_content_token_returns_none_for_missing_or_invalid_db(tmp_path: Path) -> None:
    assert dbm.graph_content_token(tmp_path / "missing.db", 0) is None
    bad = tmp_path / "bad.db"
    bad.write_text("not a sqlite database\n", encoding="utf-8")
    assert dbm.graph_content_token(bad, 0) is None


def test_graph_content_token_ignores_seen_pinned_and_oauth_last_used_at(tmp_path: Path) -> None:
    db_file, kb_a_id, _ = _setup_graph_db(tmp_path)
    change_before = dbm.db_change_token(db_file)
    token_plain = dbm.graph_content_token(db_file, kb_a_id, include_layers=False)
    token_layers = dbm.graph_content_token(db_file, kb_a_id, include_layers=True)
    assert token_plain is not None and token_layers is not None and token_plain != token_layers

    conn = dbm.connect_existing(db_file)
    try:
        dbm.set_document_seen(conn, "doc_1", False, kb_id=kb_a_id)
        dbm.set_document_pinned(conn, "doc_1", True, kb_id=kb_a_id)
        now = time.time()
        conn.execute(
            "INSERT INTO oauth_tokens (token, client_id, scope, granted_scope, created_at, expires_at, last_used_at) VALUES (?, ?, 'readonly', 'readonly', ?, ?, ?)",
            ("sha256:tok1", "cli1", now, now + 3600.0, now),
        )
        conn.execute("UPDATE oauth_tokens SET last_used_at = ? WHERE token = ?", (now + 5.0, "sha256:tok1"))
        conn.commit()
    finally:
        conn.close()

    assert dbm.db_change_token(db_file) != change_before
    assert dbm.graph_content_token(db_file, kb_a_id, include_layers=False) == token_plain
    assert dbm.graph_content_token(db_file, kb_a_id, include_layers=True) == token_layers


def test_graph_content_token_changes_on_all_graph_affecting_mutations(tmp_path: Path) -> None:
    from claire.collaboration import worldview as worldview_mod
    from claire.ontology.base import Entity
    from claire.store import layer_bridges

    db_file, kb_a_id, kb_b_id = _setup_graph_db(tmp_path)

    def _tok(layers: bool = False) -> str | None:
        return dbm.graph_content_token(db_file, kb_a_id, include_layers=layers)

    # 1. Entity mutation.
    t0 = _tok()
    conn = dbm.connect_existing(db_file)
    try:
        conn.execute("UPDATE entities SET name = 'Alpha Renamed' WHERE id = 'ent_1' AND kb_id = ?", (kb_a_id,))
        conn.commit()
    finally:
        conn.close()
    t1 = _tok()
    assert t1 != t0

    # 2. Relation mutation.
    conn = dbm.connect_existing(db_file)
    try:
        conn.execute("UPDATE relations SET type = 'part_of' WHERE id = 'rel_1' AND kb_id = ?", (kb_a_id,))
        conn.commit()
    finally:
        conn.close()
    t2 = _tok()
    assert t2 != t1

    # 3. Proposition mutation and entity worldview mutation.
    conn = dbm.connect_existing(db_file)
    try:
        worldview_mod.set_entity_worldview(conn, kb_id=kb_a_id, entity_id="ent_1", worldview="real")
        conn.commit()
    finally:
        conn.close()
    t3 = _tok()
    assert t3 != t2

    conn = dbm.connect_existing(db_file)
    try:
        conn.execute(
            "INSERT INTO propositions (id, kb_id, subject_entity_id, predicate, object_entity_id, origin, recorded_at, worldview) VALUES ('prop_1', ?, 'ent_1', 'related', 'ent_2', 'asserted', 1.0, 'fictional')",
            (kb_a_id,),
        )
        conn.commit()
    finally:
        conn.close()
    t4 = _tok()
    assert t4 != t3

    # 4. Document hidden and extraction_status mutations.
    conn = dbm.connect_existing(db_file)
    try:
        assert dbm.set_document_hidden(conn, "doc_1", True, kb_id=kb_a_id)
    finally:
        conn.close()
    t5 = _tok()
    assert t5 != t4

    conn = dbm.connect_existing(db_file)
    try:
        conn.execute("UPDATE documents SET extraction_status = 'pending' WHERE id = 'doc_1' AND kb_id = ?", (kb_a_id,))
        conn.commit()
    finally:
        conn.close()
    t6 = _tok()
    assert t6 != t5

    # 5. KB worldview/label mutation.
    conn = dbm.connect_existing(db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET label = 'Updated KB' WHERE id = ?", (kb_a_id,))
        conn.commit()
    finally:
        conn.close()
    t7 = _tok()
    assert t7 != t6

    # 6. Cross-KB target mutation does not affect include_layers=False, but invalidates include_layers=True.
    t_plain_before = _tok(layers=False)
    t_layers_before = _tok(layers=True)
    conn = dbm.connect_existing(db_file)
    try:
        dbm.upsert_entity(conn, Entity(id="ent_b2", name="Gamma", type="Concept", observations=["gamma"], sources=["doc_b1"]), kb_id=kb_b_id)
        conn.commit()
    finally:
        conn.close()
    assert _tok(layers=False) == t_plain_before
    t_layers_after_target = _tok(layers=True)
    assert t_layers_after_target != t_layers_before

    # 7. Cross-layer bridge mutation invalidates include_layers=True.
    conn = dbm.connect_existing(db_file)
    try:
        layer_bridges.upsert_bridge(
            conn,
            source_kb_id=kb_a_id,
            source_entity_id="ent_2",
            target_kb_id=kb_b_id,
            resolved_target_kb_id=kb_b_id,
            resolved_target_entity_id="ent_b1",
            target_norm_name="alpha",
            target_entity_type="Concept",
            bridge_kind="based_on_real",
        )
        conn.commit()
    finally:
        conn.close()
    assert _tok(layers=True) != t_layers_after_target

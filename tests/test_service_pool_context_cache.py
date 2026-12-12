"""``IngestServicePool.get_service`` gives the cached service while the provider context state of the account is the same (``ingest.service._provider_context_state``), and resolves the context again after each change of that state.

The state is a contract between four parts: the DB change token of ``claire.db`` (``store.db.db_change_token``), the provider fields of the settings, the key rows of ``auth.db`` (``store.provider_keys.key_rows_state``), and the pool. The tests use real SQLite files in ``tmp_path``. No call leaves the process: ``genai.Client`` is a double and the server provider is ``mock``.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from claire.accounts import server_tier
from claire.accounts.provider_policy import ProviderNotAllowed, ServerTier
from claire.core.config import Settings
from claire.core.secret_scrub import _reset_for_tests
from claire.extract.provider import UnavailableProvider
from claire.ingest import service as service_mod
from claire.ingest.service import IngestServicePool, _provider_context_state
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store import provider_keys
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.provider_keys import ActiveKey
from claire.store.secrets import reset_secret_service

SERVER_KEY = "AIzaSERVERserverSERVERserverSERVER0001"
MEMBER_KEY = "AIzaMEMBERmemberMEMBERmemberMEMBER0002"
MEMBER_KEY_2 = "AIzaMEMBERmemberMEMBERmemberMEMBER0003"
OTHER_KEY = "AIzaOTHERotherOTHERotherOTHERother00004"
TEST_MASTER_KEY_HEX = "22" * 32


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """No variable of the host, no file of the repository: the working directory is ``tmp_path`` and the master key comes from the environment."""
    for name in list(os.environ):
        if name.startswith(("CLAIRE_", "GEMINI_", "STT_")) or name == "CB_DATA_DIR":
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAIRE_IGNORE_DOTENV", "1")
    monkeypatch.setenv("CLAIRE_SECRET_KEY", TEST_MASTER_KEY_HEX)
    monkeypatch.chdir(tmp_path)
    _reset_for_tests()
    reset_secret_service()
    server_tier._ACTIVE_SLOTS.clear()
    yield
    _reset_for_tests()
    reset_secret_service()
    server_tier._ACTIVE_SLOTS.clear()


class _FakeClient:
    created: list[str | None] = []

    def __init__(self, api_key: str | None = None, **_kwargs: Any) -> None:
        self.api_key = api_key
        _FakeClient.created.append(api_key)
        self.interactions = MagicMock()
        self.models = MagicMock()
        self.files = MagicMock()


@pytest.fixture(autouse=True)
def fake_genai(monkeypatch: pytest.MonkeyPatch) -> type[_FakeClient]:
    import google.genai as genai

    _FakeClient.created = []
    monkeypatch.setattr(genai, "Client", _FakeClient)
    return _FakeClient


@dataclass
class _World:
    settings: Settings
    db_file: Path
    data_dir: Path
    auth_path: Path
    manager: KnowledgeBaseManager
    admin_id: int
    member_id: int
    other_id: int
    admin_kb: int
    member_kb: int
    other_kb: int
    shared_kb: int


@pytest.fixture
def world(tmp_path: Path) -> _World:
    """``claire.db`` with the administrator and two members, a personal knowledge base for each, one shared knowledge base, and an ``auth.db`` without a key."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_file = data_dir / "claire.db"
    settings = Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(db_file),
        environment="development",
        provider="mock",
        gemini_api_key=SERVER_KEY,
        gemini_min_interval=0.0,
        gemini_max_retries=0,
        auto_expand=False,
    )
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    manager = KnowledgeBaseManager(settings)
    conn = dbm.connect_existing(db_file)
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="adminuser", display_name="Admin")
        admin = store.admin()
        member = store.create_member(username="member", display_name="Member")
        other = store.create_member(username="other", display_name="Other")
        store.set_setting("mode", "network", updated_by=admin.id)
        conn.commit()
    finally:
        conn.close()
    admin_kb = manager.personal_kb_for(admin.id)
    member_kb = manager.define_kb("", is_personal=True, is_public=False, account_id=member.id)
    other_kb = manager.define_kb("", is_personal=True, is_public=False, account_id=other.id)
    shared_kb = manager.define_kb("Shared", knowledge_type="real", account_id=member.id)
    auth_path = auth_db.auth_db_path(data_dir)
    auth_db.connect_auth_db(auth_path).close()
    return _World(settings, db_file, data_dir, auth_path, manager, admin.id, member.id, other.id, admin_kb.id, member_kb.id, other_kb.id, shared_kb.id)


@pytest.fixture
def member_keys(monkeypatch: pytest.MonkeyPatch) -> dict[int, ActiveKey]:
    """The active key of each account (a double of ``store.provider_keys``, as in ``tests/test_provider_policy_ingest.py``). No entry: no key, thus the server tier."""
    keys: dict[int, ActiveKey] = {}

    def load_active_key(conn: Any, *, account_id: int, purpose: str, secret_service: Any = None) -> ActiveKey | None:
        del conn, purpose, secret_service
        return keys.get(int(account_id))

    def has_key(conn: Any, *, account_id: int) -> bool:
        del conn
        return int(account_id) in keys

    def key_rows_state(conn: Any, *, account_id: int) -> tuple:
        del conn
        key = keys.get(int(account_id))
        return () if key is None else ((key.provider, key.fingerprint),)

    monkeypatch.setattr(provider_keys, "load_active_key", load_active_key)
    monkeypatch.setattr(provider_keys, "has_key", has_key)
    monkeypatch.setattr(provider_keys, "key_rows_state", key_rows_state)
    return keys


@pytest.fixture
def resolutions(monkeypatch: pytest.MonkeyPatch) -> list[int | None]:
    """The account of each call of ``resolve_service_context`` (one provider resolution: the reads of ``claire.db`` and ``auth.db``, and the decryption of the personal key)."""
    calls: list[int | None] = []
    real = service_mod.resolve_service_context

    def spy(settings: Any, account_id: int | None):
        calls.append(account_id)
        return real(settings, account_id)

    monkeypatch.setattr(service_mod, "resolve_service_context", spy)
    return calls


def _byok(fingerprint: str, key: str) -> ActiveKey:
    return ActiveKey(provider="gemini", fingerprint=fingerprint, api_key=key)


def _pool(world: _World) -> IngestServicePool:
    return IngestServicePool(world.settings, theme_manager=world.manager)


def _settle(pool: IngestServicePool, *kb_ids: int) -> None:
    """The first calls after the fixture: the knowledge base manager and the pool read the state that the fixture wrote."""
    for kb_id in kb_ids:
        pool.get_service(kb_id)


# --- same state: same service, no new resolution -----------------------------------


def test_repeated_calls_give_the_same_service_without_a_new_resolution(world: _World, member_keys: dict[int, ActiveKey], resolutions: list[int | None]) -> None:
    member_keys[world.member_id] = _byok("fp000001", MEMBER_KEY)
    pool = _pool(world)

    first = pool.get_service(world.member_kb)
    assert first.provider_context.source == "byok" and first.provider_context.account_id == world.member_id
    assert first.s.gemini_api_key == MEMBER_KEY
    assert resolutions == [world.member_id]

    for _ in range(5):
        assert pool.get_service(world.member_kb) is first
    assert resolutions == [world.member_id]

    # The knowledge base of the administrator (no personal key): the server credentials, also one resolution.
    admin_first = pool.get_service(world.admin_kb)
    assert admin_first.provider_context.is_admin
    for _ in range(5):
        assert pool.get_service(world.admin_kb) is admin_first
    assert resolutions == [world.member_id, world.admin_id]


def test_each_account_keeps_its_own_service(world: _World, member_keys: dict[int, ActiveKey], resolutions: list[int | None]) -> None:
    member_keys[world.member_id] = _byok("fp000001", MEMBER_KEY)
    member_keys[world.other_id] = _byok("fp000002", OTHER_KEY)
    pool = _pool(world)

    a = pool.get_service(world.member_kb)
    b = pool.get_service(world.other_kb)
    for _ in range(3):
        assert pool.get_service(world.member_kb) is a
        assert pool.get_service(world.other_kb) is b

    assert a.s.gemini_api_key == MEMBER_KEY and b.s.gemini_api_key == OTHER_KEY
    assert a.provider is not b.provider
    assert resolutions == [world.member_id, world.other_id]


def test_shared_knowledge_base_gives_each_acting_account_its_own_context(world: _World, member_keys: dict[int, ActiveKey], resolutions: list[int | None]) -> None:
    member_keys[world.member_id] = _byok("fp000001", MEMBER_KEY)
    member_keys[world.other_id] = _byok("fp000002", OTHER_KEY)
    pool = _pool(world)

    for _ in range(3):
        as_member = pool.get_service(world.shared_kb, acting_account_id=world.member_id)
        assert as_member.provider_context.account_id == world.member_id and as_member.s.gemini_api_key == MEMBER_KEY
        as_other = pool.get_service(world.shared_kb, acting_account_id=world.other_id)
        assert as_other.provider_context.account_id == world.other_id and as_other.s.gemini_api_key == OTHER_KEY

    # The same acting account two times in sequence: the second call needs no resolution.
    count = len(resolutions)
    assert pool.get_service(world.shared_kb, acting_account_id=world.other_id) is as_other
    assert len(resolutions) == count


# --- a change of the state: a new resolution ---------------------------------------


def test_key_row_change_gives_a_new_resolution(world: _World, member_keys: dict[int, ActiveKey], resolutions: list[int | None]) -> None:
    member_keys[world.member_id] = _byok("fp000001", MEMBER_KEY)
    pool = _pool(world)
    first = pool.get_service(world.member_kb)
    assert pool.get_service(world.member_kb) is first
    assert len(resolutions) == 1

    # The account replaces its key.
    member_keys[world.member_id] = _byok("fp000009", MEMBER_KEY_2)
    rotated = pool.get_service(world.member_kb)
    assert rotated is not first and rotated.provider is not first.provider
    assert rotated.provider_context.credential_key == "byok:fp000009"
    assert rotated.s.gemini_api_key == MEMBER_KEY_2
    assert len(resolutions) == 2
    assert pool.get_service(world.member_kb) is rotated
    assert len(resolutions) == 2

    # The account deletes its key: the server tier (none) applies, never the server key.
    del member_keys[world.member_id]
    without_key = pool.get_service(world.member_kb)
    assert without_key is not rotated
    assert without_key.provider_context.source == "none"
    assert isinstance(without_key.provider, UnavailableProvider)
    assert without_key.s.gemini_api_key == ""
    assert len(resolutions) == 3
    assert MEMBER_KEY_2 not in repr(without_key.s.gemini_api_key)


def test_provider_settings_change_gives_a_new_resolution(world: _World, member_keys: dict[int, ActiveKey], resolutions: list[int | None]) -> None:
    conn = dbm.connect(world.db_file)
    try:
        server_tier.save_server_tier(conn, ServerTier(provider="gemini", model="tier-model", monthly_tokens=1000, max_effort="low"), updated_by=world.admin_id)
    finally:
        conn.close()
    pool = _pool(world)
    first = pool.get_service(world.member_kb)
    assert first.provider_context.source == "tier" and first.s.gemini_api_key == SERVER_KEY
    assert pool.get_service(world.member_kb) is first
    count = len(resolutions)

    # The administrator page saves a new server key and gives the new settings to the pool.
    new_key = "AIzaSERVERserverSERVERserverSERVER0099"
    pool.clear(world.settings.model_copy(update={"gemini_api_key": new_key}))
    after_clear = pool.get_service(world.member_kb)
    assert after_clear is not first
    assert after_clear.s.gemini_api_key == new_key
    assert len(resolutions) == count + 1
    assert pool.get_service(world.member_kb) is after_clear
    assert len(resolutions) == count + 1


def test_provider_fields_of_the_settings_are_part_of_the_state(world: _World, member_keys: dict[int, ActiveKey]) -> None:
    base = world.manager.get_settings_for_kb(world.member_kb, world.settings)
    state = _provider_context_state(base, world.member_id)
    assert state is not None
    assert _provider_context_state(base, world.member_id) == state

    for update in (
        {"provider": "gemini"},
        {"gemini_model": "another-model"},
        {"gemini_effort": "high"},
        {"gemini_api_key": "AIzaSERVERserverSERVERserverSERVER0098"},
        {"feature_routing": {"detail": {"provider": "gemini", "model": "m", "effort": "low"}}},
    ):
        changed = base.model_copy(update=update)
        assert _provider_context_state(changed, world.member_id) != state, update

    # The server key of the tier (``settings_for_context`` sets it on the copy of a member context; it is not a field).
    with_server_key = base.model_copy()
    with_server_key.server_gemini_api_key = "AIzaSERVERserverSERVERserverSERVER0097"
    assert _provider_context_state(with_server_key, world.member_id) != state

    # The account is part of the state only through its key rows: the pool keeps the account next to the state.
    assert _provider_context_state(base, None) != state
    # No key text is in the state.
    assert SERVER_KEY not in repr(state)


def test_account_status_change_in_claire_db_gives_a_new_resolution(world: _World, member_keys: dict[int, ActiveKey], resolutions: list[int | None]) -> None:
    member_keys[world.member_id] = _byok("fp000001", MEMBER_KEY)
    pool = _pool(world)
    first = pool.get_service(world.member_kb)
    assert first.provider_error is None
    assert pool.get_service(world.member_kb) is first
    count = len(resolutions)

    conn = dbm.connect(world.db_file)
    try:
        conn.execute("UPDATE accounts SET status = 'suspended' WHERE id = ?", (world.member_id,))
        conn.commit()
    finally:
        conn.close()

    blocked = pool.get_service(world.member_kb)
    assert blocked is not first
    assert isinstance(blocked.provider_error, ProviderNotAllowed)
    assert blocked.provider_context.provider == "none"
    assert blocked.s.gemini_api_key == ""
    assert len(resolutions) == count + 1


def test_server_tier_change_in_claire_db_gives_a_new_resolution(world: _World, member_keys: dict[int, ActiveKey], resolutions: list[int | None]) -> None:
    pool = _pool(world)
    first = pool.get_service(world.member_kb)
    assert first.provider_context.source == "none"
    assert pool.get_service(world.member_kb) is first
    count = len(resolutions)

    conn = dbm.connect(world.db_file)
    try:
        server_tier.save_server_tier(conn, ServerTier(provider="gemini", model="tier-model", monthly_tokens=1000, max_effort="low"), updated_by=world.admin_id)
    finally:
        conn.close()

    with_tier = pool.get_service(world.member_kb)
    assert with_tier is not first
    assert with_tier.provider_context.source == "tier" and with_tier.provider_context.model == "tier-model"
    assert len(resolutions) == count + 1


def test_remove_service_and_clear_drop_the_state(world: _World, member_keys: dict[int, ActiveKey], resolutions: list[int | None]) -> None:
    member_keys[world.member_id] = _byok("fp000001", MEMBER_KEY)
    pool = _pool(world)
    first = pool.get_service(world.member_kb)
    assert pool.get_service(world.member_kb) is first
    assert len(resolutions) == 1

    pool.remove_service(world.member_kb)
    second = pool.get_service(world.member_kb)
    assert second is not first
    assert len(resolutions) == 2

    pool.clear()
    third = pool.get_service(world.member_kb)
    assert third is not second
    assert len(resolutions) == 3


def test_state_is_none_when_the_function_cannot_tell(world: _World, tmp_path: Path) -> None:
    base = world.manager.get_settings_for_kb(world.member_kb, world.settings)

    absent = base.model_copy(update={"db_path": str(tmp_path / "absent" / "claire.db")})
    assert _provider_context_state(absent, world.member_id) is None
    assert _provider_context_state(absent, None) is None

    # An ``auth.db`` that is not a database: the function cannot read the key rows.
    world.auth_path.write_bytes(b"this is not a database file" * 100)
    assert _provider_context_state(base, world.member_id) is None


# --- the real key rows and the real decryption record ------------------------------


def _decryption_count(world: _World, account_id: int) -> int:
    conn = auth_db.connect_auth_db(world.auth_path)
    try:
        return sum(row.count for row in provider_keys.list_key_decryptions(conn, account_id=account_id, limit=100))
    finally:
        conn.close()


def test_real_key_rows_one_decryption_and_one_record_for_each_state(world: _World, resolutions: list[int | None]) -> None:
    """With the real ``auth.db`` rows: each resolution decrypts the key one time and writes one record (no decryption without a record); a call that gets the cached service decrypts nothing."""
    conn = auth_db.connect_auth_db(world.auth_path)
    try:
        provider_keys.put_key(conn, account_id=world.member_id, provider="gemini", api_key=MEMBER_KEY, status="active")
    finally:
        conn.close()
    pool = _pool(world)

    first = pool.get_service(world.member_kb)
    assert first.provider_context.source == "byok" and first.s.gemini_api_key == MEMBER_KEY
    for _ in range(4):
        assert pool.get_service(world.member_kb) is first
    assert resolutions == [world.member_id]
    assert _decryption_count(world, world.member_id) == 1

    # A read of the key rows by the state function leaves no ``-wal`` or ``-shm`` file next to ``auth.db``.
    leftovers = sorted(p.name for p in world.auth_path.parent.iterdir() if p.name.startswith(world.auth_path.name + "-"))
    assert leftovers == []

    # The account replaces its key (a real row with a new id, nonce, and fingerprint).
    conn = auth_db.connect_auth_db(world.auth_path)
    try:
        provider_keys.put_key(conn, account_id=world.member_id, provider="gemini", api_key=MEMBER_KEY_2, status="active")
    finally:
        conn.close()
    rotated = pool.get_service(world.member_kb)
    assert rotated is not first and rotated.s.gemini_api_key == MEMBER_KEY_2
    assert pool.get_service(world.member_kb) is rotated
    assert len(resolutions) == 2
    assert _decryption_count(world, world.member_id) == 2

    # The key becomes rejected: the next call gives a service that refuses the work, and it does not use the old key.
    conn = auth_db.connect_auth_db(world.auth_path)
    try:
        provider_keys.set_key_status(conn, account_id=world.member_id, provider="gemini", status="rejected")
    finally:
        conn.close()
    rejected = pool.get_service(world.member_kb)
    assert rejected is not rotated
    assert rejected.provider_error is not None and rejected.provider_error.code == "provider_key_rejected"
    assert rejected.s.gemini_api_key == ""
    assert _decryption_count(world, world.member_id) == 2

    # The model preferences of the key change: a new context with the new model.
    conn = auth_db.connect_auth_db(world.auth_path)
    try:
        provider_keys.set_key_status(conn, account_id=world.member_id, provider="gemini", status="active")
        assert provider_keys.set_key_model_prefs(conn, account_id=world.member_id, provider="gemini", model_prefs={"model": "own-model"})
    finally:
        conn.close()
    with_prefs = pool.get_service(world.member_kb)
    assert with_prefs.provider_context.model == "own-model"
    assert pool.get_service(world.member_kb) is with_prefs

    # The account deletes its key.
    conn = auth_db.connect_auth_db(world.auth_path)
    try:
        assert provider_keys.delete_key(conn, account_id=world.member_id) == 1
    finally:
        conn.close()
    without_key = pool.get_service(world.member_kb)
    assert without_key.provider_context.source == "none"
    assert without_key.s.gemini_api_key == ""


def test_real_key_rows_state_changes_with_each_stored_change(world: _World) -> None:
    def state() -> tuple:
        conn = sqlite3.connect(world.auth_path)
        try:
            return provider_keys.key_rows_state(conn, account_id=world.member_id)
        finally:
            conn.close()

    assert state() == ()
    conn = auth_db.connect_auth_db(world.auth_path)
    try:
        provider_keys.put_key(conn, account_id=world.member_id, provider="gemini", api_key=MEMBER_KEY, status="unverified")
        seen = [state()]
        provider_keys.set_key_status(conn, account_id=world.member_id, provider="gemini", status="active", verified_at=1.0)
        seen.append(state())
        provider_keys.set_key_model_prefs(conn, account_id=world.member_id, provider="gemini", model_prefs={"model": "own-model"})
        seen.append(state())
        # The same key text stored again is a new row (a new id and a new nonce).
        provider_keys.put_key(conn, account_id=world.member_id, provider="gemini", api_key=MEMBER_KEY, status="active")
        seen.append(state())
        # The use time of the key is not part of the provider context.
        provider_keys.touch_last_used(conn, account_id=world.member_id, provider="gemini")
        assert state() == seen[-1]
        # A key of another account is not part of the state.
        provider_keys.put_key(conn, account_id=world.other_id, provider="gemini", api_key=OTHER_KEY, status="active")
        assert state() == seen[-1]
        provider_keys.delete_key(conn, account_id=world.member_id)
        seen.append(state())
    finally:
        conn.close()

    assert len(set(seen)) == len(seen)
    assert seen[-1] == ()
    # No key text and no ciphertext is in the state.
    assert MEMBER_KEY not in repr(seen)

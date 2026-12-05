"""Unit tests for document merge access control and notification contracts."""

from __future__ import annotations

from pathlib import Path

import pytest

from claire import notifications
from claire.accounts import kb_access
from claire.store import client_db
from claire.store import db as dbm
from claire.store import notifications as store


def _init_dbs(tmp_path: Path) -> Path:
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        for account_id, username, role, status in (
            (1, "admin", "admin", "active"),
            (2, "mod", "member", "active"),
            (3, "inactive_user", "member", "suspended"),
        ):
            conn.execute(
                "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, 1.0, 1.0) ON CONFLICT(id) DO UPDATE SET username=excluded.username, role=excluded.role, status=excluded.status, display_name=excluded.display_name",
                (account_id, (1 << 57) + account_id, username, role, status, username),
            )
        conn.commit()
    finally:
        conn.close()
    client_conn = client_db.connect_client_db(client_db.client_db_path(db_file))
    client_conn.close()
    return db_file


def test_document_merge_capability_membership() -> None:
    """Verify capability sets include document_merge and map it to personal settings."""
    assert "document_merge" in kb_access.SHARED_CAPABILITIES
    assert "document_merge" in kb_access.ROUTE_CAPABILITIES
    assert "document_merge" in kb_access.ARCHIVED_BLOCKED
    assert kb_access.personal_capability("document_merge") == "settings"


@pytest.mark.parametrize(
    ("actor", "archived", "expected"),
    [
        (kb_access.Actor(account_id=None, scope=None), False, "not_found"),
        (kb_access.Actor(account_id=5, scope="owner"), False, "forbidden"),
        (kb_access.Actor(account_id=5, scope="owner", membership=("member", "pending")), False, "forbidden"),
        (kb_access.Actor(account_id=5, scope="owner", membership=("member", "banned")), False, "forbidden"),
        (kb_access.Actor(account_id=5, scope="owner", membership=("member", "active")), False, "forbidden"),
        (kb_access.Actor(account_id=5, scope="owner", membership=("collaborator", "active")), False, "forbidden"),
        (kb_access.Actor(account_id=5, scope="owner", membership=("moderator", "active")), False, "allow"),
        (kb_access.Actor(account_id=1, scope="owner", is_admin=True), False, "allow"),
        (kb_access.Actor(account_id=5, scope="write", membership=("moderator", "active")), False, "forbidden"),
        (kb_access.Actor(account_id=5, scope="readonly", membership=("moderator", "active")), False, "forbidden"),
        (kb_access.Actor(account_id=1, scope="write", is_admin=True), False, "forbidden"),
        (kb_access.Actor(account_id=1, scope="readonly", is_admin=True), False, "forbidden"),
        (kb_access.Actor(account_id=5, scope="owner", membership=("collaborator", "active")), True, "forbidden"),
        (kb_access.Actor(account_id=5, scope="owner", membership=("moderator", "active")), True, "forbidden"),
        (kb_access.Actor(account_id=1, scope="owner", is_admin=True), True, "forbidden"),
    ],
)
def test_document_merge_shared_kb_access(actor: kb_access.Actor, archived: bool, expected: kb_access.Decision) -> None:
    """Verify shared KB access rules for document_merge across roles, scopes, and archive state."""
    decision = kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="document_merge", actor=actor, archived=archived)
    assert decision == expected


def test_collaborator_excludes_document_merge() -> None:
    """Verify active collaborators do not receive document_merge capability."""
    collaborator = kb_access.Actor(account_id=5, scope="owner", membership=("collaborator", "active"))
    assert "document_merge" not in kb_access.shared_capabilities(collaborator)


@pytest.mark.parametrize(
    ("actor", "is_public", "expected"),
    [
        (kb_access.Actor(account_id=2, scope="owner"), True, "allow"),
        (kb_access.Actor(account_id=2, scope="owner"), False, "allow"),
        (kb_access.Actor(account_id=2, scope="write"), True, "forbidden"),
        (kb_access.Actor(account_id=2, scope="write"), False, "forbidden"),
        (kb_access.Actor(account_id=2, scope="readonly"), True, "forbidden"),
        (kb_access.Actor(account_id=2, scope="readonly"), False, "forbidden"),
        (kb_access.Actor(account_id=2, scope=None), True, "forbidden"),
        (kb_access.Actor(account_id=3, scope="owner"), True, "forbidden"),
        (kb_access.Actor(account_id=3, scope="owner"), False, "not_found"),
        (kb_access.Actor(account_id=1, scope="owner", is_admin=True), True, "forbidden"),
        (kb_access.Actor(account_id=1, scope="owner", is_admin=True), False, "not_found"),
        (kb_access.Actor(account_id=None, scope=None), True, "not_found"),
        (kb_access.Actor(account_id=None, scope=None), False, "not_found"),
    ],
)
def test_document_merge_personal_kb_access(actor: kb_access.Actor, is_public: bool, expected: kb_access.Decision) -> None:
    """Verify personal KB access maps document_merge to settings with owner scope only."""
    cap = kb_access.personal_capability("document_merge")
    decision = kb_access.decide(is_personal=True, owner_account_id=2, is_public=is_public, capability=cap, actor=actor)
    assert decision == expected


def test_personal_kb_rejects_unmapped_document_merge_capability() -> None:
    """Verify decide rejects raw shared capability names on personal KBs."""
    owner = kb_access.Actor(account_id=2, scope="owner")
    with pytest.raises(ValueError):
        kb_access.decide(is_personal=True, owner_account_id=2, is_public=True, capability="document_merge", actor=owner)


def test_document_merge_notification_kinds_and_clean_params() -> None:
    """Verify document merge notification kinds and parameter cleaning rules."""
    assert notifications.KINDS["document_merge_proposed"] == notifications.Kind("document_merge_proposed", "platform", "request")
    assert notifications.KINDS["document_merge_changed"] == notifications.Kind("document_merge_changed", "platform", "notice", ("applied", "split", "member_purged"))

    cleaned = notifications._clean_params({"kb": "  Cities\x00\n ", "count": 2, "empty": None, "long": "a" * 150})
    assert cleaned == {"kb": "Cities", "count": 2, "long": "a" * (notifications.PARAM_MAX_LENGTH - 1) + "…"}

    with pytest.raises(TypeError):
        notifications._clean_params({"flag": True})


def test_document_merge_notification_emit_validation_and_storage(tmp_path: Path) -> None:
    """Verify target/variant validation and client.db persistence for document merge notifications."""
    db_file = _init_dbs(tmp_path)

    for bad_target in ("https://evil.example/x", "//evil.example/x", "moderation/kb/1", "/moderation\\kb"):
        with pytest.raises(ValueError):
            notifications._emit(db_file, kind="document_merge_proposed", account_ids=[1], target=bad_target, params={"kb": "Cities"}, group=None, actor_account_id=None, events=1, now=10.0)
        assert notifications.emit(db_file, kind="document_merge_proposed", account_ids=[1], target=bad_target, params={"kb": "Cities"}) == []

    for bad_params in (None, {}, {"variant": "rejected"}):
        with pytest.raises(ValueError):
            notifications._emit(db_file, kind="document_merge_changed", account_ids=[1], target="/moderation/kb/1?tab=merge&merge=5", params=bad_params, group=None, actor_account_id=None, events=1, now=10.0)
        assert notifications.emit(db_file, kind="document_merge_changed", account_ids=[1], target="/moderation/kb/1?tab=merge&merge=5", params=bad_params) == []

    proposed_ids = notifications.emit(db_file, kind="document_merge_proposed", account_ids=[1, 2, 3, None], actor_account_id=2, target="/moderation/kb/1?tab=merge&proposal=7", params={"kb": "Cities\x00"}, group="merge:kb:1", now=20.0)
    assert len(proposed_ids) == 1

    for variant in ("applied", "split", "member_purged"):
        changed_ids = notifications.emit(db_file, kind="document_merge_changed", account_ids=[1, 2], actor_account_id=1, target="/moderation/kb/1?tab=merge&merge=7", params={"variant": variant, "kb": "Cities"}, now=30.0)
        assert len(changed_ids) == 1

    conn = client_db.connect_client_existing(client_db.client_db_path(db_file), readonly=True)
    try:
        admin_rows = store.list_notifications(conn, 1, limit=20)
        mod_rows = store.list_notifications(conn, 2, limit=20)
        inactive_rows = store.list_notifications(conn, 3, limit=20)
    finally:
        conn.close()

    assert [(row.kind, row.target_path, row.params) for row in admin_rows] == [("document_merge_proposed", "/moderation/kb/1?tab=merge&proposal=7", {"kb": "Cities"})]
    assert [(row.kind, row.params["variant"]) for row in mod_rows] == [("document_merge_changed", "member_purged"), ("document_merge_changed", "split"), ("document_merge_changed", "applied")]
    assert inactive_rows == []
